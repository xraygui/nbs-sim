"""Serve the pvaDriver cam1: PVs the camera bridge reads, plus rays and
screen/path PVs and manipulator readbacks (Manip:X/Y/Z/R, for bar cameras),
as TCAM:, for test_camera_bridge. PvNamePuts counts writes to cam1:PvName."""

import numpy as np
from caproto import ChannelType
from caproto.server import PVGroup, pvproperty, run

from nbs_sim.beam_on_sample import Rays


def flat_rays():
    g = Rays.gaussian(n=4000, sig_x=0.05, sig_y=0.05, cen_x=0.2, seed=4)
    return np.column_stack([g.x, g.xp, g.y, g.yp, g.w]).ravel().tolist()


class FakeCam(PVGroup):
    acquire_rbv = pvproperty(value=0, dtype=int, name="cam1:Acquire_RBV")
    acquire_time = pvproperty(value=0.2, dtype=float, name="cam1:AcquireTime_RBV")
    acquire_period = pvproperty(value=0.0, dtype=float, name="cam1:AcquirePeriod_RBV")
    image_mode = pvproperty(value=0, dtype=int, name="cam1:ImageMode_RBV")
    num_images = pvproperty(value=1, dtype=int, name="cam1:NumImages_RBV")
    pv_name = pvproperty(value="", dtype=ChannelType.CHAR, max_length=256,
                         name="cam1:PvName")
    pv_name_puts = pvproperty(value=0, dtype=int, name="PvNamePuts")
    pv_connection = pvproperty(value=1, dtype=int, name="cam1:PvConnection_RBV")
    # Writes to Acquire are only counted (Acquire_RBV is driven by the tests)
    acquire = pvproperty(value=0, dtype=int, name="cam1:Acquire")
    acquire_puts = pvproperty(value=0, dtype=int, name="AcquirePuts")

    @acquire.putter
    async def acquire(self, instance, value):
        await self.acquire_puts.write(self.acquire_puts.value + 1)
        return value
    rays = pvproperty(value=flat_rays(), dtype=float, max_length=5 * 4000, name="Rays")
    in_sts = pvproperty(value=1, dtype=int, name="In-Sts")
    path_clear = pvproperty(value=1, dtype=int, name="PathClear")
    # at r = 90, y = -12.25 puts the bar face in the sample plane; z = 280 brings it into view
    manip_x = pvproperty(value=0.0, dtype=float, name="Manip:X")
    manip_y = pvproperty(value=-12.25, dtype=float, name="Manip:Y")
    manip_z = pvproperty(value=280.0, dtype=float, name="Manip:Z")
    manip_r = pvproperty(value=90.0, dtype=float, name="Manip:R")

    @pv_name.putter
    async def pv_name(self, instance, value):
        await self.pv_name_puts.write(self.pv_name_puts.value + 1)
        return value


if __name__ == "__main__":
    run(FakeCam("TCAM:").pvdb)
