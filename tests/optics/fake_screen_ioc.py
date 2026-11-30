"""Serve rays and a screen In-Sts as TSCR:, apart from the fake camera, so a
test can kill it (test_camera_bridge)."""

from caproto.server import PVGroup, pvproperty, run

from fake_cam_ioc import flat_rays


class FakeScreen(PVGroup):
    rays = pvproperty(value=flat_rays(), dtype=float, max_length=5 * 4000, name="Rays")
    in_sts = pvproperty(value=1, dtype=int, name="In-Sts")


if __name__ == "__main__":
    run(FakeScreen("TSCR:").pvdb)
