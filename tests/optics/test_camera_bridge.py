"""The camera bridge: frames over PVA on each trigger (isolated CA/PVA ports)."""

import threading
import time

import numpy as np
import pytest
from optics_ca import HERE, spawn, wait_for

p4p = pytest.importorskip("p4p")
from p4p.client.thread import Context as PVAContext  # noqa: E402

from nbs_sim.camera.bridge import CameraBridge, load_cameras  # noqa: E402
from nbs_sim.camera.render import CameraSpec  # noqa: E402

PVA_SERVER = {"EPICS_PVAS_SERVER_PORT": "28075", "EPICS_PVAS_BROADCAST_PORT": "28076",
              "EPICS_PVAS_INTF_ADDR_LIST": "127.0.0.1"}
PVA_CLIENT = {"EPICS_PVA_ADDR_LIST": "127.0.0.1:28076", "EPICS_PVA_AUTO_ADDR_LIST": "NO",
              "EPICS_PVA_BROADCAST_PORT": "28076"}
IMAGE = "TCAM:Image"
DARK, READ = 50.0, 3.0


def spec(**kw):
    base = dict(name="t", cam_prefix="TCAM:cam1:", image_pv=IMAGE, rays_pv="TCAM:Rays",
                visible_when={"pv": "TCAM:In-Sts", "eq": 1}, path_clear_pv="TCAM:PathClear",
                pixel_mm=0.01, blur_mm=0.0, counts_per_unit=1e8, dark=DARK,
                read_noise=READ, shot_noise=False)
    base.update(kw)
    return CameraSpec(**base)


class Frames:
    """Frames from a PVA monitor, with arrival times."""

    def __init__(self, ctx, name):
        self.items = []
        self.lock = threading.Lock()
        self.sub = ctx.monitor(name, self._cb, notify_disconnect=True)

    def _cb(self, value):
        if isinstance(value, Exception):
            return
        with self.lock:
            self.items.append((time.monotonic(), np.asarray(value)))

    def count(self):
        with self.lock:
            return len(self.items)

    def since(self, n):
        with self.lock:
            return self.items[n:]


@pytest.fixture
def fake():
    proc = spawn([str(HERE / "fake_cam_ioc.py")])
    yield proc
    proc.terminate()
    proc.wait(10)


@pytest.fixture
def pvs(ca, fake):
    names = ["Acquire_RBV", "AcquireTime_RBV", "AcquirePeriod_RBV", "ImageMode_RBV",
             "NumImages_RBV", "PvConnection_RBV", "AcquirePuts_"]
    got = ca.get_pvs(*[f"TCAM:cam1:{n}" for n in names if not n.endswith("_")],
                     "TCAM:AcquirePuts", "TCAM:In-Sts", "TCAM:PvNamePuts", timeout=10)
    for pv in got:
        pv.wait_for_connection(timeout=60)
    return dict(zip([n for n in names if not n.endswith("_")] + ["AcquirePuts", "In-Sts", "PvNamePuts"], got))


def run_bridge(s):
    bridge = CameraBridge([s], pva_conf=PVA_SERVER)
    bridge.start()
    return bridge


@pytest.fixture
def pva():
    ctx = PVAContext("pva", conf=PVA_CLIENT, useenv=False)
    yield ctx
    ctx.close()


def settle(frames, timeout=10):
    """Wait for the monitor's first (current) value, then return the count."""
    assert wait_for(lambda: frames.count() >= 1, timeout=timeout)
    time.sleep(0.3)
    return frames.count()


def trigger(pvs):
    pvs["Acquire_RBV"].write([0], wait=True)
    t0 = time.monotonic()
    pvs["Acquire_RBV"].write([1], wait=True)
    return t0


def centroid_col(img):
    s = img.astype(float) - DARK
    s[s < 0] = 0
    return (s * np.indices(s.shape)[1]).sum() / s.sum()


def test_trigger_posts_one_frame_after_exposure(pvs, pva):
    bridge = run_bridge(spec())
    try:
        frames = Frames(pva, IMAGE)
        n0 = settle(frames)
        t0 = trigger(pvs)
        assert wait_for(lambda: frames.count() > n0, timeout=3)
        time.sleep(0.5)
        new = frames.since(n0)
        assert len(new) == 1
        dt = new[0][0] - t0
        assert 0.15 <= dt <= 0.6, dt
        img = new[0][1]
        assert img.shape == (480, 640)
        assert centroid_col(img) == pytest.approx(319.5 + 20, abs=1.0)
    finally:
        bridge.stop()


def test_no_frame_while_idle(pvs, pva):
    bridge = run_bridge(spec())
    try:
        frames = Frames(pva, IMAGE)
        n0 = settle(frames)
        time.sleep(1.0)
        assert frames.count() == n0
    finally:
        bridge.stop()


def test_continuous_posts_repeatedly(pvs, pva):
    bridge = run_bridge(spec())
    try:
        frames = Frames(pva, IMAGE)
        n0 = settle(frames)
        pvs["AcquireTime_RBV"].write([0.05], wait=True)
        pvs["AcquirePeriod_RBV"].write([0.1], wait=True)
        pvs["ImageMode_RBV"].write([2], wait=True)
        trigger(pvs)
        time.sleep(0.65)
        pvs["Acquire_RBV"].write([0], wait=True)
        assert frames.count() - n0 >= 4
        time.sleep(0.4)
        n1 = frames.count()
        time.sleep(0.5)
        assert frames.count() == n1  # stops with Acquire
    finally:
        bridge.stop()


def test_invisible_gives_dark_frame(pvs, pva):
    bridge = run_bridge(spec())
    try:
        frames = Frames(pva, IMAGE)
        n0 = settle(frames)
        pvs["In-Sts"].write([0], wait=True)
        time.sleep(0.3)
        trigger(pvs)
        assert wait_for(lambda: frames.count() > n0, timeout=3)
        img = frames.since(n0)[0][1]
        assert img.max() <= DARK + 6 * READ
    finally:
        bridge.stop()


def test_no_rays_still_answers_trigger(pvs, pva):
    bridge = run_bridge(spec(rays_pv="TCAM:NoSuchRays"))
    try:
        frames = Frames(pva, IMAGE)
        n0 = settle(frames)
        trigger(pvs)
        assert wait_for(lambda: frames.count() > n0, timeout=3)
        assert frames.since(n0)[0][1].max() <= DARK + 6 * READ
    finally:
        bridge.stop()


def test_pvname_written_on_start(pvs, ca):
    bridge = run_bridge(spec())
    try:
        assert wait_for(lambda: pvs["PvNamePuts"].read().data[0] >= 1, timeout=10)
        (name,) = ca.get_pvs("TCAM:cam1:PvName", timeout=5)
        data = bytes(name.read(timeout=2).data).rstrip(b"\0").decode()
        assert data == IMAGE
    finally:
        bridge.stop()


def test_load_cameras(tmp_path):
    p = tmp_path / "cameras.toml"
    p.write_text('[[camera]]\nname = "fs1"\ncam_prefix = "A:cam1:"\nimage_pv = "A:Image"\n'
                 'rays_pv = "A:Rays"\nvisible_when = { pv = "A:In-Sts", eq = 1 }\n'
                 'centre_mm = [0.1, 0.2]\npixel_mm = 0.02\n')
    (c,) = load_cameras(p)
    assert c.name == "fs1"
    assert c.visible_when == {"pv": "A:In-Sts", "eq": 1}
    assert c.centre_mm == (0.1, 0.2)
    assert c.pixel_mm == 0.02


def test_pvname_rewritten_when_driver_disconnects(pvs):
    # pvaDriver boots with an empty PV name (PvName is PINI): a camera IOC that
    # restarts after the bridge needs PvName written again
    bridge = run_bridge(spec())
    try:
        assert wait_for(lambda: pvs["PvNamePuts"].read().data[0] >= 1, timeout=10)
        n = pvs["PvNamePuts"].read().data[0]
        pvs["PvConnection_RBV"].write([0], wait=True)
        assert wait_for(lambda: pvs["PvNamePuts"].read().data[0] > n, timeout=15)
    finally:
        bridge.stop()


def test_fresh_frame_posted_on_reconnect(pvs, pva):
    # pvaDriver hands the PV's current value to the first Acquire after a
    # connect: keep it current
    bridge = run_bridge(spec())
    try:
        frames = Frames(pva, IMAGE)
        n0 = settle(frames)
        pvs["PvConnection_RBV"].write([0], wait=True)
        time.sleep(0.3)
        pvs["PvConnection_RBV"].write([1], wait=True)
        assert wait_for(lambda: frames.count() > n0, timeout=3)
        assert centroid_col(frames.since(n0)[-1][1]) == pytest.approx(319.5 + 20, abs=1.0)
    finally:
        bridge.stop()


def test_disconnect_forgets_values(pvs, pva):
    # The screen's IOC goes away: unknown state is dark, not the last image (review I5)
    screen = spawn([str(HERE / "fake_screen_ioc.py")])
    bridge = run_bridge(spec(rays_pv="TSCR:Rays", visible_when={"pv": "TSCR:In-Sts", "eq": 1}))
    try:
        frames = Frames(pva, IMAGE)
        # let the bridge see the screen and finish its first PvName announce
        assert wait_for(lambda: bridge.mon.get("TSCR:Rays") is not None
                        and bridge.mon.get("TSCR:In-Sts") is not None, timeout=15)
        assert wait_for(lambda: pvs["PvNamePuts"].read().data[0] >= 1, timeout=15)
        n0 = settle(frames)
        trigger(pvs)
        assert wait_for(lambda: frames.count() > n0, timeout=3)
        assert frames.since(n0)[-1][1].max() > DARK + 100  # beam while connected
        screen.terminate()
        screen.wait(10)
        assert wait_for(lambda: bridge.mon.get("TSCR:In-Sts") is None, timeout=15)
        n1 = frames.count()
        trigger(pvs)
        assert wait_for(lambda: frames.count() > n1, timeout=3)
        assert frames.since(n1)[-1][1].max() <= DARK + 6 * READ
    finally:
        bridge.stop()
        if screen.poll() is None:
            screen.terminate()


def test_zero_exposure_still_waits(pvs, pva):
    # pvaDriver restarts its monitor on Acquire: a frame posted at once can
    # arrive before it and be lost (review)
    bridge = run_bridge(spec())
    try:
        frames = Frames(pva, IMAGE)
        n0 = settle(frames)
        pvs["AcquireTime_RBV"].write([0.0], wait=True)
        time.sleep(0.2)
        t0 = trigger(pvs)
        assert wait_for(lambda: frames.count() > n0, timeout=3)
        assert frames.since(n0)[0][0] - t0 >= 0.04
    finally:
        bridge.stop()


def test_initial_value_is_a_dark_frame(pvs, pva):
    # pvaDriver hands its first Acquire after a connect the value queued at
    # connect time: never an all-zero image (found in the live trial)
    bridge = run_bridge(spec())
    try:
        frames = Frames(pva, IMAGE)
        assert wait_for(lambda: frames.count() >= 1, timeout=10)
        assert frames.since(0)[0][1].mean() >= DARK - 5
    finally:
        bridge.stop()


def test_fresh_frame_before_pvname(pvs, pva, ca):
    # The value at connect time must be current: post a render, then write
    # PvName (which makes pvaDriver connect)
    (rays,) = ca.get_pvs("TCAM:Rays", timeout=5)
    rays.wait_for_connection(timeout=30)
    frames = Frames(pva, IMAGE)
    bridge = run_bridge(spec())
    try:
        assert wait_for(lambda: pvs["PvNamePuts"].read().data[0] >= 1, timeout=10)
        assert wait_for(lambda: frames.count() >= 1, timeout=5)
        latest = frames.since(0)[-1][1]
        assert centroid_col(latest) == pytest.approx(319.5 + 20, abs=1.0)
    finally:
        bridge.stop()


def test_flush_after_connect(pvs):
    # The first Acquire after a connect gets the value from connect time at
    # once (live: mesh_cam's first shot showed the ladder's old position), so
    # the bridge spends it on one throwaway acquisition while idle in Single
    bridge = run_bridge(spec())
    try:
        assert wait_for(lambda: pvs["AcquirePuts"].read().data[0] >= 1, timeout=15)
    finally:
        bridge.stop()


def test_no_flush_unless_idle_single(pvs):
    pvs["ImageMode_RBV"].write([2], wait=True)  # Continuous: leave it alone
    bridge = run_bridge(spec())
    try:
        assert wait_for(lambda: pvs["PvNamePuts"].read().data[0] >= 1, timeout=15)
        time.sleep(3)
        assert pvs["AcquirePuts"].read().data[0] == 0
    finally:
        bridge.stop()
