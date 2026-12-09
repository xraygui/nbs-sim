"""
Simulated mirror devices for SST-1.
"""

from caproto import ChannelType
from caproto.server import PVGroup, pvproperty, SubGroup
from .motors import DelayedFakePositioner, FakePositioner
import asyncio


LINEAR_UNITS = "mm"
ANGULAR_UNITS = "mrad"


def _axis_class(base, name, sp_suffix, units):
    """A mirror axis with float setpoint/readback PVs in ``units``.

    Redefining ``setpoint`` drops the base class's startup hook and putter
    (caproto attaches them to the pvproperty object), so they're re-attached
    here: without them the setpoint was an integer PV and moves went
    nowhere.
    """
    delayed = issubclass(base, DelayedFakePositioner)

    class Axis(base):
        setpoint = pvproperty(name=sp_suffix, value=0.0, precision=4, units=units)
        readback = pvproperty(
            name="}Mtr_MON", value=0.0, read_only=True, precision=4, units=units
        )

        @setpoint.startup
        async def setpoint(self, instance, async_lib):
            await instance.write(float(self.initial_value))
            await self.readback.write(float(self.initial_value))

        @setpoint.putter
        async def setpoint(self, instance, value):
            if delayed:
                return self._store_setpoint(value)
            return await FakePositioner.setpoint.pvspec.put(self, instance, value)

    Axis.__name__ = Axis.__qualname__ = name
    Axis.__doc__ = f"Mirror axis in {units} ({base.__name__})."
    return Axis


AXES = ("x", "y", "z", "roll", "pitch", "yaw")


def set_start_positions(group, positions, names, what):
    """Start each named subgroup of ``group`` at ``positions[name]``.

    The positions come from sim_conf.toml [devices], e.g. ``mir1 = {
    positions = { pitch = 0.0, x = 1.0 } }``, so a sim mirror (or slit) can
    start where the beamline's sits when aligned. Axes not named start at 0.
    """
    unknown = set(positions or {}) - set(names)
    if unknown:
        raise ValueError(f"{group.prefix}: no {what} {', '.join(sorted(unknown))} "
                         f"(the {what}s are {', '.join(names)})")
    for name, value in (positions or {}).items():
        getattr(group, name).initial_value = float(value)


MirrorAxis = _axis_class(FakePositioner, "MirrorAxis", "}Mtr_SP", LINEAR_UNITS)
MirrorAngleAxis = _axis_class(
    FakePositioner, "MirrorAngleAxis", "}Mtr_SP", ANGULAR_UNITS
)
FMBMirrorAxis = _axis_class(
    DelayedFakePositioner, "FMBMirrorAxis", "}Mtr_POS_SP", LINEAR_UNITS
)
FMBMirrorAngleAxis = _axis_class(
    DelayedFakePositioner, "FMBMirrorAngleAxis", "}Mtr_POS_SP", ANGULAR_UNITS
)


class HexapodMirror(PVGroup):
    """
    Simulation of a hexapod mirror with 6 degrees of freedom.
    """

    x = SubGroup(MirrorAxis, prefix="X")
    y = SubGroup(MirrorAxis, prefix="Y")
    z = SubGroup(MirrorAxis, prefix="Z")
    roll = SubGroup(MirrorAngleAxis, prefix="R")
    pitch = SubGroup(MirrorAngleAxis, prefix="P")
    yaw = SubGroup(MirrorAngleAxis, prefix="Yaw")

    def __init__(self, prefix, *, parent=None, positions=None, **kwargs):
        super().__init__(prefix, parent=parent)
        set_start_positions(self, positions, AXES, "axis")


class FMBHexapodMirror(PVGroup):
    """
    Simulation of an FMB hexapod mirror with 6 degrees of freedom.
    """

    # Status PVs
    busy = pvproperty(value=0, name="}BUSY_STS", dtype=ChannelType.LONG)
    move_cmd = pvproperty(value=0, name="}MOVE_CMD.PROC", dtype=ChannelType.LONG)
    stop_cmd = pvproperty(value=0, name="}STOP_CMD.PROC", dtype=ChannelType.LONG)

    # Axis components
    x = SubGroup(FMBMirrorAxis, prefix="-Ax:X")
    y = SubGroup(FMBMirrorAxis, prefix="-Ax:Y")
    z = SubGroup(FMBMirrorAxis, prefix="-Ax:Z")
    roll = SubGroup(FMBMirrorAngleAxis, prefix="-Ax:R")
    pitch = SubGroup(FMBMirrorAngleAxis, prefix="-Ax:P")
    yaw = SubGroup(FMBMirrorAngleAxis, prefix="-Ax:Yaw")

    def __init__(self, prefix, *, parent=None, positions=None, **kwargs):
        super().__init__(prefix, parent=parent)
        set_start_positions(self, positions, AXES, "axis")
        self._busy_task = None

    @move_cmd.putter
    async def move_cmd(self, instance, value):
        """Process a move command by moving all axes."""
        if value == 1:
            # A previous move's waiter must not clear BUSY_STS for this one:
            # stop it before the new motions cancel the old ones
            if self._busy_task is not None and not self._busy_task.done():
                self._busy_task.cancel()
                try:
                    await self._busy_task
                except asyncio.CancelledError:
                    pass
            await self.busy.write(1)
            # start_motion returns each axis's move task: BUSY_STS stays 1
            # until they all land (sst_base's axes are done on BUSY_STS 0).
            # Wait in the background, so the MOVE_CMD put returns at once.
            axes = [self.x, self.y, self.z, self.roll, self.pitch, self.yaw]
            moves = [await axis.start_motion() for axis in axes]
            self._busy_task = asyncio.ensure_future(self._clear_busy_after(moves))
        return value

    async def _clear_busy_after(self, moves):
        try:
            await asyncio.gather(*moves, return_exceptions=True)
        except asyncio.CancelledError:
            return  # a newer move owns BUSY_STS now
        await self.busy.write(0)

    @stop_cmd.putter
    async def stop_cmd(self, instance, value):
        """Process a stop command by canceling all moves."""
        if value == 1:
            axes = [self.x, self.y, self.z, self.roll, self.pitch, self.yaw]
            for axis in axes:
                if axis._move_task is not None:
                    axis._move_task.cancel()
            await self.busy.write(0)
        return value
