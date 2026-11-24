"""Simulated signals for beamline devices."""

from caproto.server import (
    PVGroup,
    pvproperty,
)
from caproto import ChannelEnum, ChannelType
import numpy as np
import time

from ..effects import Effect, Param

class Signal(PVGroup):
    value = pvproperty(value=0.0, dtype=float, doc="Signal value", name="")

    def __init__(self, prefix, *, value=0.0, parent=None, **kwargs):
        super().__init__(prefix, parent=parent)
        self.initial_value = value

    @value.startup
    async def value(self, instance, async_lib):
        await instance.write(value=self.initial_value)

class ConstantSignal(PVGroup):
    """Simulated signal that outputs a constant value with a period of 0.1 seconds

    Parameters
    ----------
    value : float
        The constant value to output
    """

    value = pvproperty(value=0.0, dtype=float, doc="Constant value", name="")

    def __init__(self, prefix, *, value=0.0, parent=None, **kwargs):
        super().__init__(prefix, parent=parent)
        self._value = value

    @value.scan(period=0.1)
    async def value(self, instance, async_lib):
        await instance.write(value=self._value)

    @value.putter
    async def value(self, instance, value):
        self._value = value


class SineSignal(PVGroup):
    """Simulated signal that outputs a sine wave.

    Parameters
    ----------
    period : float
        Period of oscillation in seconds
    amplitude : float
        Peak amplitude of oscillation
    offset : float
        DC offset of the signal
    phase : float
        Phase offset in radians
    """

    value = pvproperty(value=0.0, dtype=float, doc="Sine wave value", name="")

    def __init__(
        self,
        prefix,
        *,
        period=1.0,
        amplitude=1.0,
        offset=0.0,
        phase=0.0,
        parent=None,
        **kwargs
    ):
        super().__init__(prefix, parent=parent)
        self.period = period
        self.amplitude = amplitude
        self.offset = offset
        self.phase = phase
        self._t0 = time.time()

    @value.scan(period=0.1)
    async def value(self, instance, async_lib):
        t = time.time() - self._t0
        value = (
            self.amplitude * np.sin(2 * np.pi * t / self.period + self.phase)
            + self.offset
        )
        await instance.write(value=value)


class NoiseSignal(PVGroup):
    """Simulated signal that outputs Gaussian noise around a mean value.

    Parameters
    ----------
    mean : float
        Mean value of the noise
    std : float
        Standard deviation of the noise
    """

    value = pvproperty(value=0.0, dtype=float, doc="Noisy value", name="")

    def __init__(self, prefix, *, mean=0.0, std=1.0, parent=None, **kwargs):
        super().__init__(prefix, parent=parent)
        self.mean = mean
        self.std = std

    @value.scan(period=0.1)
    async def value(self, instance, async_lib):
        value = self.mean + self.std * np.random.randn()
        await instance.write(value=value)


class RingCurrent(PVGroup):
    current = pvproperty(
        value=0, dtype=float, read_only=True, doc="Ring Current", name=""
    )

    def __init__(self, prefix, parent=None, **kwargs):
        super().__init__(prefix, parent=parent)

    @current.scan(period=0.1)
    async def current(self, instance, async_lib):
        value = self.parent.current_func()
        await instance.write(value=value)


# NSLS-II operating modes, spelled as nbs-agents' beamline-assistant skill
# spells them. Only Operations, Unscheduled Ops and Decay Mode Ops mean beam
# for users.
RING_MODES = (
    "Operations",
    "Unscheduled Ops",
    "Decay Mode Ops",
    "Beamline Studies",
    "Setup",
    "Accel Studies",
    "Failure",
    "Maintenance",
    "Shutdown",
)


class RingStatus(PVGroup):
    """
    The storage ring's operating mode, an enum PV such as NSLS-II's
    ``SR-OPS{}Mode-Sts``. The PV name is the device's prefix, from the
    profile's devices.toml.

    It reads ``failure`` ("Failure") while the beam is dumped (the
    ``beam.dump`` effect or ``SIM:beam_available`` = 0), ``setup``
    ("Setup") while the ring current ramps back up after a dump
    (``beam.dump``'s ``refill_ramp_s``), and otherwise ``mode``. Its ``mode`` effect, while enabled, reads its ``mode``
    parameter (an index into ``modes``) instead, to script maintenance
    days or studies without a dump. Belongs in the main sim process, which
    owns the beam dump.

    Parameters
    ----------
    modes : list of str
        The enum strings, in the real PV's order.
    mode : str
        The mode with beam and no effect.
    failure : str
        The mode during a beam dump.
    setup : str
        The mode while the ring refills after a dump.
    """

    status = pvproperty(
        name="",
        value=RING_MODES[0],
        enum_strings=list(RING_MODES),
        dtype=ChannelType.ENUM,
        read_only=True,
        doc="Ring operating mode",
    )

    def __init__(self, prefix, *, modes=RING_MODES, mode="Operations",
                 failure="Failure", setup="Setup", parent=None, **kwargs):
        super().__init__(prefix, parent=parent)
        modes = [str(m) for m in modes]
        for name in (mode, failure, setup):
            if name not in modes:
                raise ValueError(f"RingStatus: {name!r} is not one of {modes}")
        self.modes = modes
        self.default_mode = mode
        self.failure_mode = failure
        self.setup_mode = setup
        self.status._data["enum_strings"] = ChannelEnum._validate_enum_strings(modes)
        self.status._data["value"] = mode
        listing = ", ".join(f"{i} {m}" for i, m in enumerate(modes))
        self.mode_effect = Effect(
            "mode",
            f"The ring reports another mode (a beam dump still reads {failure}, "
            f"and the refill after it {setup})",
            params=[Param("mode", modes.index(mode), "", listing,
                          min=0, max=len(modes) - 1)],
            state_units="",
            state_description=f"The mode the PV reads: {listing}",
            on_change=self._mode_changed,
        )
        self.sim_effects = [self.mode_effect]

    def current_mode(self):
        dumped = getattr(self.parent, "dumped", None)
        if dumped is not None and dumped():
            return self.failure_mode
        refilling = getattr(self.parent, "refilling", None)
        if refilling is not None and refilling():
            return self.setup_mode
        if self.mode_effect.enabled:
            return self.modes[int(round(self.mode_effect.get("mode")))]
        return self.default_mode

    async def update(self):
        mode = self.current_mode()
        if self.status.value != mode:
            await self.status.write(value=mode)
        index = self.modes.index(mode)
        if self.mode_effect.state != index:
            await self.mode_effect.set_state(index)

    async def _mode_changed(self, effect, changed):
        await self.update()

    @status.scan(period=0.1)
    async def status(self, instance, async_lib):
        await self.update()


class ModeControl(PVGroup):
    """Simulated beamline mode control.

    Provides an enum PV for switching between Soft and Tender modes.
    """

    mode = pvproperty(
        name="",
        record="mbbo",
        value="Tender",
        enum_strings=["Soft", "Tender", "None"],
        dtype=ChannelType.ENUM,
        doc="Beamline Mode",
    )

    def __init__(self, prefix, parent=None, **kwargs):
        super().__init__(prefix, parent=parent)


class EndstationControl(PVGroup):
    """Simulated beamline mode control.

    Provides an enum PV for switching between Soft and Tender modes.
    """

    mode = pvproperty(
        name="",
        record="mbbo",
        value="NEXAFS",
        enum_strings=["NEXAFS", "HAXPES", "RSOXS", "VPEEM"],
        dtype=ChannelType.ENUM,
        doc="Endstation Mode",
    )

    def __init__(self, prefix, parent=None, value="NEXAFS", **kwargs):
        super().__init__(prefix, parent=parent)
        self.initial_value = value

    @mode.startup
    async def mode(self, instance, async_lib):
        await instance.write(self.initial_value)
