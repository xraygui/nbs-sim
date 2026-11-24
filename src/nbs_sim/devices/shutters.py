import asyncio
from caproto.server import PVGroup, pvproperty

from ..effects import Effect, Param


class SSTShutter(PVGroup):
    """
    Shutter with open and close commands.

    Its ``stuck`` effect ignores the commands (and, for an interlocked gate
    valve, the interlock), optionally with ``Err-Sts`` set.
    """

    state = pvproperty(
        value=0,
        dtype=int,
        read_only=True,
        name="Pos-Sts")
    cls = pvproperty(
        value=0,
        dtype=int,
        name="Cmd:Cls-Cmd")
    opn = pvproperty(
        value=0,
        dtype=int,
        name="Cmd:Opn-Cmd")
    error = pvproperty(
        value=0,
        dtype=int,
        name="Err-Sts")
    transmission = pvproperty(value=0, dtype=float, read_only=True)

    def __init__(self, prefix, delay=0.5, openval=0, closeval=1, parent=None, **kwargs):
        super().__init__(prefix, parent=parent)
        self._delay = delay
        self._openval = openval
        self._closeval = closeval
        self.stuck = Effect(
            "stuck",
            "Open and close commands are ignored",
            params=[Param("error", 1, "", "1: Err-Sts reads 1 while stuck",
                          min=0, max=1)],
            on_change=self._stuck_changed,
        )
        self.sim_effects = [self.stuck]

    async def _stuck_changed(self, effect, changed):
        error = int(effect.enabled and bool(effect.get("error")))
        if self.error.value != error:
            await self.error.write(value=error)

    @opn.startup
    async def opn(self, instance, async_lib):
        await self.state.write(value=self._openval)
        await self.transmission.write(value=1)

    @cls.putter
    async def cls(self, instance, value):
        if self.stuck.enabled:
            return value
        await asyncio.sleep(self._delay)
        await self.state.write(value=self._closeval)
        await self.transmission.write(value=0)

    @opn.putter
    async def opn(self, instance, value):
        if self.stuck.enabled:
            return value
        await asyncio.sleep(self._delay)
        await self.state.write(value=self._openval)
        await self.transmission.write(value=1)

class RSoXSShutter(PVGroup):
    state = pvproperty(
        value=0,
        dtype=int,
        read_only=True,
        name="")
    transmission = pvproperty(value=0, dtype=float, read_only=True)

    @state.putter
    async def state(self, instance, value):
        if value == 0:
            await self.transmission.write(value=0)
        elif value == 1:
            await self.transmission.write(value=1)
        return value