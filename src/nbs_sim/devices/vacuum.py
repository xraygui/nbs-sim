"""
Vacuum gauges and gate valves interlocked to them.

No pressure dynamics: a gauge reads its base pressure with a few percent of
jitter. The ``leak`` effect, or writing the base (``P:Sim-SP``), stands in for
a vacuum fault, and an interlocked gate valve closes when its gauge reads
above the trip level.
"""

import time

import numpy as np
from caproto.server import PVGroup, pvproperty

from ..effects import Effect, Param
from .shutters import SSTShutter


class VacuumGauge(PVGroup):
    """
    Gauge reading a fixed base pressure in Torr.

    Its ``leak`` effect makes it read a higher pressure, at once or on a
    log-linear ramp.

    Parameters
    ----------
    prefix : str
        PV prefix.
    base : float
        Normal pressure in Torr.
    jitter : float
        Relative scatter of each reading.
    """

    pressure = pvproperty(value=1e-8, dtype=float, read_only=True, name="P:Raw-I", units="Torr", precision=3)
    base = pvproperty(value=1e-8, dtype=float, name="P:Sim-SP", units="Torr", precision=3,
                      doc="Sim only: the pressure the gauge reads; raise it to fake a vacuum fault")

    def __init__(self, prefix, base=1e-8, jitter=0.05, parent=None, **kwargs):
        super().__init__(prefix, parent=parent)
        self._jitter = jitter
        self.base._data["value"] = float(base)
        self.pressure._data["value"] = float(base)
        self.rng = np.random.default_rng()
        self.leak = Effect(
            "leak",
            "Gauge reads a high pressure, as a vacuum leak",
            params=[
                Param("pressure", 1e-5, "Torr", "Pressure read while leaking", min=0),
                Param("ramp_s", 0, "s", "Time to rise log-linearly from the base "
                      "pressure; 0 is a step", min=0),
            ],
            state_units="Torr",
            state_description="Current reading",
            on_change=self._leak_changed,
        )
        self.sim_effects = [self.leak]
        self._leak_start = None

    def _leak_changed(self, effect, changed):
        if "enable" in changed:
            self._leak_start = time.monotonic() if effect.enabled else None

    def target(self):
        """The pressure the gauge reads before jitter."""
        base = float(self.base.value)
        if not self.leak.enabled:
            return base
        leak = self.leak.get("pressure")
        ramp = self.leak.get("ramp_s")
        if ramp <= 0 or self._leak_start is None:
            return leak
        frac = min((time.monotonic() - self._leak_start) / ramp, 1.0)
        lo, hi = np.log(max(base, 1e-15)), np.log(max(leak, 1e-15))
        return float(np.exp(lo + (hi - lo) * frac))

    def reading(self):
        """The current reading, as the scan writes it."""
        target = self.target()
        return max(target * (1 + self._jitter * self.rng.standard_normal()), 0.0)

    @pressure.scan(period=1.0)
    async def pressure(self, instance, async_lib):
        value = self.reading()
        await instance.write(value=value)
        await self.leak.set_state(value)


class InterlockedGateValve(SSTShutter):
    """
    Gate valve that the EPS closes while a gauge reads above ``trip_above``.

    It stays closed after the pressure recovers until someone opens it, and an
    open command is ignored while the gauge is still above the trip level.

    Parameters
    ----------
    prefix : str
        PV prefix.
    gauge : str
        Device key of the gauge, looked up on the parent beamline.
    trip_above : float
        Trip pressure in Torr.
    """

    interlock = pvproperty(value=0, dtype=int, read_only=True, name="Intlk-Sts",
                           doc="1 while the gauge is above the trip level")
    # Redefined, not decorated, so SSTShutter's own open command is unchanged
    opn = pvproperty(value=0, dtype=int, name="Cmd:Opn-Cmd")

    def __init__(self, prefix, gauge=None, trip_above=1e-6, parent=None, **kwargs):
        super().__init__(prefix, parent=parent, **kwargs)
        self._gauge = gauge
        self._trip_above = float(trip_above)

    def tripped(self):
        """Whether the gauge reads above the trip level now."""
        if self._gauge is None or self.parent is None:
            return False
        gauge = getattr(self.parent, "devices", {}).get(self._gauge)
        if gauge is None:
            return False
        return float(gauge.pressure.value) > self._trip_above

    @interlock.scan(period=0.5)
    async def interlock(self, instance, async_lib):
        await self.check_interlock()

    async def check_interlock(self):
        """Close the valve while the gauge is above the trip level."""
        tripped = self.tripped()
        # A stuck valve doesn't close even for the interlock
        if tripped and self.state.value != self._closeval and not self.stuck.enabled:
            await self.state.write(value=self._closeval)
            await self.transmission.write(value=0)
        if int(tripped) != self.interlock.value:
            await self.interlock.write(value=int(tripped))

    @opn.startup
    async def opn(self, instance, async_lib):
        await self.state.write(value=self._openval)
        await self.transmission.write(value=1)

    @opn.putter
    async def opn(self, instance, value):
        if self.tripped() or self.stuck.enabled:
            return
        await self.state.write(value=self._openval)
        await self.transmission.write(value=1)
