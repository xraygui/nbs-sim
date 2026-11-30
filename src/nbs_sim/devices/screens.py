import asyncio

from caproto.server import PVGroup, pvproperty

OUT, IN, MOVING = 0, 1, 2


class Screen(PVGroup):
    """
    A diagnostic screen on an in/out actuator.

    Writing 1 to ``Cmd:In-Cmd`` (insert), 0 to ``Cmd:In-Cmd`` or anything to
    ``Cmd:Out-Cmd`` (retract) starts a move of
    ``move_time`` seconds: ``Pos-Sts`` reads 2 while moving, then 1 (in) or
    0 (out), and ``In-Sts`` reads 1 only once the screen is fully in. A
    command while moving retargets the move. The screen starts out.

    The beam map blocks downstream on ``In-Sts``, and the optics layout's
    screen element reads the same PV as its ``inserted`` condition.
    """

    in_cmd = pvproperty(value=0, dtype=int, name="Cmd:In-Cmd")
    out_cmd = pvproperty(value=0, dtype=int, name="Cmd:Out-Cmd")
    in_sts = pvproperty(value=0, dtype=int, read_only=True, name="In-Sts")
    pos_sts = pvproperty(value=OUT, dtype=int, read_only=True, name="Pos-Sts")

    def __init__(self, prefix, move_time=2.0, parent=None, **kwargs):
        super().__init__(prefix, parent=parent)
        self.move_time = float(move_time)
        self._move = None

    def _start_move(self, target):
        if self._move is not None and not self._move.done():
            self._move.cancel()
        self._move = asyncio.get_running_loop().create_task(self._run_move(target))

    async def _run_move(self, target):
        await self.pos_sts.write(MOVING)
        if self.in_sts.value != 0:
            await self.in_sts.write(0)
        await asyncio.sleep(self.move_time)
        await self.pos_sts.write(target)
        await self.in_sts.write(1 if target == IN else 0)

    @in_cmd.putter
    async def in_cmd(self, instance, value):
        # 1 inserts, 0 retracts: a plain EpicsSignal (read In-Sts, write
        # Cmd:In-Cmd) can drive the screen
        self._start_move(IN if value else OUT)
        return value

    @out_cmd.putter
    async def out_cmd(self, instance, value):
        self._start_move(OUT)
        return value
