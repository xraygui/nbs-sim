"""
``nbs-sim-camera``: serve simulated screen-camera frames to areaDetector.

Each camera is a stock synApps ``pvaDriverApp`` IOC (one container per
camera) whose pvaDriver subscribes to an NTNDArray PV served here with p4p.
Its plugins (Stats, ROI, Image, HDF5...) then work on the real frame, so
bluesky sees a plain areaDetector.

pvaDriver stops its monitor when ``Acquire`` drops to 0, and a restarted
monitor does not redeliver the current value. So frames are posted on the
trigger: when ``cam1:Acquire_RBV`` rises to 1, wait ``AcquireTime``, render
the screen's rays (``render.render``) and post. In Multiple mode post
``NumImages`` frames, in Continuous mode keep posting every
``max(AcquireTime, AcquirePeriod)`` while ``Acquire_RBV`` stays 1.

A frame is dark (dark level and noise only) while the screen is not
visible (``visible_when``; unknown counts as not visible) or the beam map
says the path to the screen is blocked (``path_clear_pv``; unknown counts
as clear). ``current_pv`` scales by ring current over ``ref_current_ma``.

pvaDriver's ``PvName`` record is processed at IOC boot with no saved value,
so the driver starts with an empty PV name and stays disconnected until
``PvName`` is written. The bridge writes each camera's ``cam1:PvName`` on
start (retrying until the IOC is up) and again whenever
``cam1:PvConnection_RBV`` stays Down, e.g. after the camera IOC restarts.

pvaDriver hands its first Acquire after a (re)connect the value queued when
its monitor connected, at once. So the served value starts as a dark frame,
and before each ``PvName`` write (which makes pvaDriver connect) the bridge
posts a fresh render, waiting briefly for the camera's inputs first. Once
pvaDriver is connected, and only if the camera is idle in Single mode, the
bridge spends that stale delivery on one throwaway acquisition (it writes
``cam1:Acquire``), so every later Acquire waits for a properly exposed
frame.

Bar cameras (``kind = "bar"``) show the sample bar seen by a fixed sample
camera instead (``bar.render_bar``): the scene is built once from the
camera's ``sim_conf`` and each frame is rendered at the latest manipulator
readbacks (``motor_pvs``). They are not scaled by ring current. A frame is
dark while any readback is unknown, or if the scene could not be built (the
error is logged; the other cameras keep working).

Config: a TOML file of ``[[camera]]`` tables. ``kind`` is ``"screen"``
(the default: keys are ``render.CameraSpec`` fields) or ``"bar"`` (keys are
``bar.BarCameraSpec`` fields; a relative ``sim_conf`` is relative to the
TOML file).
"""

from __future__ import annotations

import argparse
import logging
import threading
import time
from os.path import dirname, isabs, join

import numpy as np

from ..beam_on_sample import Rays
from .bar import BarCameraSpec, BarScene, render_bar
from .render import CameraSpec, add_noise, render

try:
    import tomllib
except ModuleNotFoundError:  # pragma: no cover
    import tomli as tomllib

log = logging.getLogger(__name__)

SINGLE, MULTIPLE, CONTINUOUS = 0, 1, 2
MIN_WAIT_S = 0.05


def load_cameras(path):
    """A spec per ``[[camera]]`` table of a TOML file: ``CameraSpec`` for
    ``kind = "screen"`` (the default), ``BarCameraSpec`` for ``"bar"``."""
    with open(path, "rb") as f:
        data = tomllib.load(f)
    specs = []
    for table in data.get("camera", []):
        table = dict(table)
        kind = table.pop("kind", "screen")
        if kind == "screen":
            if "centre_mm" in table:
                table["centre_mm"] = tuple(float(v) for v in table["centre_mm"])
            specs.append(CameraSpec(**table))
        elif kind == "bar":
            if "aim_mm" in table:
                table["aim_mm"] = tuple(float(v) for v in table["aim_mm"])
            conf = table.get("sim_conf")
            if conf and not isabs(conf):
                table["sim_conf"] = join(dirname(str(path)), conf)
            specs.append(BarCameraSpec(**table))
        else:
            raise ValueError(f"camera {table.get('name')!r}: unknown kind {kind!r}")
    return specs


class _Monitors:
    """Latest values of CA PVs, by name (None until connected and updated)."""

    def __init__(self, ctx):
        self.ctx = ctx
        self.values = {}
        self.subs = []
        self.callbacks = {}
        self._cbs = []
        self.lock = threading.Lock()

    def watch(self, name, callback=None):
        if name in self.values:
            if callback is not None:
                self.callbacks.setdefault(name, []).append(callback)
            return
        self.values[name] = None
        if callback is not None:
            self.callbacks.setdefault(name, []).append(callback)
        def on_connection(pv, state, name=name):
            # caproto sends nothing on a disconnect: forget the value, so an
            # unknown state isn't the last known one
            if state != "connected":
                with self.lock:
                    self.values[name] = None

        self._cbs.append(on_connection)
        (pv,) = self.ctx.get_pvs(name, timeout=2.0,
                                 connection_state_callback=on_connection)
        sub = pv.subscribe()

        def cb(sub, response, name=name):
            data = response.data
            with self.lock:
                self.values[name] = data
            for fn in self.callbacks.get(name, []):
                try:
                    fn(data)
                except Exception:
                    log.exception("callback for %s failed", name)

        # caproto holds subscription callbacks weakly: keep them alive here
        self._cbs.append(cb)
        sub.add_callback(cb)
        self.subs.append(sub)

    def get(self, name):
        with self.lock:
            return self.values.get(name)

    def scalar(self, name, default=None):
        v = self.get(name)
        if v is None or len(v) == 0:
            return default
        return v[0]

    def clear(self):
        for sub in self.subs:
            try:
                sub.clear()
            except Exception:
                pass
        self.subs = []


class _Camera:
    """pvaDriver handling shared by every camera (Acquire, PvConnection, the
    fresh frame on connect). Subclasses are the frame sources: they give
    ``dark_frame``, ``input_pvs`` (watched; the frame depends on them) and
    ``frame``."""

    def __init__(self, spec, mon, pv, stop):
        self.spec = spec
        self.mon = mon
        self.pv = pv
        self.stop = stop
        self.busy = threading.Lock()
        self.prev_acquire = 0
        self.rng = np.random.default_rng()
        p = spec.cam_prefix
        self.acquire_pv = p + "Acquire_RBV"
        self.connection_pv = p + "PvConnection_RBV"
        self.prev_connection = None
        for name in ("AcquireTime_RBV", "AcquirePeriod_RBV", "ImageMode_RBV",
                     "NumImages_RBV"):
            mon.watch(p + name)
        for name in self.input_pvs():
            mon.watch(name)
        mon.watch(self.acquire_pv, self._acquire_changed)
        mon.watch(self.connection_pv, self._connection_changed)

    # ---- state ------------------------------------------------------------
    def _cam(self, name, default):
        v = self.mon.scalar(self.spec.cam_prefix + name, default)
        return default if v is None else v

    def acquiring(self):
        return bool(self.mon.scalar(self.acquire_pv, 0))

    # ---- frame source (subclasses) -------------------------------------------
    @staticmethod
    def dark_frame(spec):
        """A frame with no signal: the PV's initial value."""
        raise NotImplementedError

    def input_pvs(self):
        """The CA PVs the frame depends on."""
        raise NotImplementedError

    def frame(self, exposure):
        raise NotImplementedError

    def inputs_known(self):
        """Whether every PV the frame depends on has a value."""
        return all(self.mon.get(n) is not None for n in self.input_pvs())

    # ---- pvaDriver ----------------------------------------------------------
    def connected(self):
        """pvaDriver's PvConnection_RBV: True Up, False Down, None unknown."""
        v = self.mon.scalar(self.connection_pv)
        return None if v is None else bool(v)

    def _connection_changed(self, data):
        value = int(data[0]) if len(data) else 0
        up = value == 1 and self.prev_connection == 0
        self.prev_connection = value
        if up and not self.stop.is_set() and not self.acquiring():
            threading.Thread(target=self._post_current, daemon=True,
                             name=f"camera-{self.spec.name}-fresh").start()

    def _post_current(self):
        try:
            self.pv.post(self.frame(float(self._cam("AcquireTime_RBV", 0.0))))
        except Exception:
            log.exception("camera %s: posting a fresh frame failed", self.spec.name)

    def _acquire_changed(self, data):
        value = int(data[0]) if len(data) else 0
        rising = value == 1 and self.prev_acquire != 1
        self.prev_acquire = value
        if rising and not self.stop.is_set() and self.busy.acquire(blocking=False):
            threading.Thread(target=self._acquire, daemon=True,
                             name=f"camera-{self.spec.name}").start()

    def _acquire(self):
        try:
            mode = int(self._cam("ImageMode_RBV", SINGLE))
            n = 1 if mode == SINGLE else int(self._cam("NumImages_RBV", 1))
            posted = 0
            while not self.stop.is_set():
                exposure = float(self._cam("AcquireTime_RBV", 0.0))
                # pvaDriver restarts its monitor on Acquire: a frame posted
                # before that is lost, so never post sooner than MIN_WAIT_S
                wait = max(exposure, MIN_WAIT_S) if posted == 0 else max(
                    exposure, float(self._cam("AcquirePeriod_RBV", 0.0)), MIN_WAIT_S)
                if self.stop.wait(wait):
                    return
                if posted > 0 and not self.acquiring():
                    return
                self.pv.post(self.frame(exposure))
                posted += 1
                if mode != CONTINUOUS and posted >= n:
                    return
                if not self.acquiring():
                    return
        except Exception:
            log.exception("camera %s: acquisition failed", self.spec.name)
        finally:
            self.busy.release()


class _ScreenCamera(_Camera):
    """A screen camera: the screen's rays (``render.render``)."""

    @staticmethod
    def dark_frame(spec):
        return render(None, spec, 0.0)

    def input_pvs(self):
        s = self.spec
        names = [s.rays_pv, s.path_clear_pv, s.current_pv,
                 (s.visible_when or {}).get("pv")]
        return [n for n in names if n]

    def scale(self):
        s = self.spec
        if s.visible_when:
            v = self.mon.scalar(s.visible_when["pv"])
            if v is None or v != s.visible_when.get("eq", 1):
                return 0.0
        if s.path_clear_pv:
            v = self.mon.scalar(s.path_clear_pv)
            if v is not None and not v:
                return 0.0
        if s.current_pv:
            v = self.mon.scalar(s.current_pv)
            if v is not None:
                return max(float(v), 0.0) / s.ref_current_ma
        return 1.0

    def rays(self):
        data = self.mon.get(self.spec.rays_pv)
        if data is None or len(data) < 5:
            return None
        return Rays.from_flat(data)

    def frame(self, exposure):
        return render(self.rays(), self.spec, exposure, self.scale(), self.rng)


class _BarCamera(_Camera):
    """A sample camera: the bar at the manipulator readbacks
    (``bar.render_bar``). Dark while a readback is unknown or without a
    scene."""

    AXES = ("x", "y", "z", "r")

    def __init__(self, spec, mon, pv, stop):
        self.scene = None
        try:
            self.scene = BarScene.from_sim_conf(spec.sim_conf, spec.device)
        except Exception:
            log.exception("camera %s: no bar scene from %r (serving dark frames)",
                          spec.name, spec.sim_conf)
        missing = [a for a in self.AXES if not spec.motor_pvs.get(a)]
        if missing:
            log.error("camera %s: no motor_pvs for %s (serving dark frames)",
                      spec.name, ", ".join(missing))
        super().__init__(spec, mon, pv, stop)

    @staticmethod
    def dark_frame(spec, rng=None):
        return add_noise(np.zeros((spec.ny, spec.nx)), spec, rng)

    def input_pvs(self):
        return [n for n in (self.spec.motor_pvs.get(a) for a in self.AXES) if n]

    def motor(self):
        """(x, y, z, r) readbacks, or None if any is unknown."""
        values = [self.mon.scalar(self.spec.motor_pvs.get(a)) if self.spec.motor_pvs.get(a)
                  else None for a in self.AXES]
        if any(v is None for v in values):
            return None
        return tuple(float(v) for v in values)

    def frame(self, exposure):
        motor = self.motor()
        if self.scene is None or motor is None:
            return self.dark_frame(self.spec, self.rng)
        return render_bar(self.scene, motor, self.spec, exposure, self.rng)


def _camera_class(spec):
    return _BarCamera if isinstance(spec, BarCameraSpec) else _ScreenCamera


class CameraBridge:
    """Serve ``specs`` (``CameraSpec``/``BarCameraSpec`` list) over PVA; ``pva_conf`` is the
    p4p server configuration (None: from the environment)."""

    def __init__(self, specs, pva_conf=None):
        self.specs = list(specs)
        self.pva_conf = pva_conf
        self.stop_event = threading.Event()
        self.server = None
        self.ctx = None
        self.mon = None
        self.cameras = []

    def start(self):
        from caproto.threading.client import Context
        from p4p.nt import NTNDArray
        from p4p.server import Server
        from p4p.server.thread import SharedPV

        self.ctx = Context()
        self.mon = _Monitors(self.ctx)
        providers = {}
        for spec in self.specs:
            cls = _camera_class(spec)
            # A dark frame, not zeros: pvaDriver may hand the value it finds
            # at connect time to its first Acquire
            pv = SharedPV(nt=NTNDArray(), initial=cls.dark_frame(spec))
            providers[spec.image_pv] = pv
            self.cameras.append(cls(spec, self.mon, pv, self.stop_event))
        if self.pva_conf is None:
            self.server = Server(providers=[providers])
        else:
            self.server = Server(providers=[providers], conf=self.pva_conf, useenv=False)
        for cam in self.cameras:
            threading.Thread(target=self._supervise, args=(cam,), daemon=True,
                             name=f"announce-{cam.spec.name}").start()
        log.info("Serving %s", ", ".join(s.image_pv for s in self.specs))

    DOWN_GRACE_S = 3.0      # PvConnection Down this long: write PvName again
    REANNOUNCE_S = 10.0     # at most this often
    CONNECT_WAIT_S = 10.0   # wait this long for pvaDriver to connect before flushing
    INPUTS_WAIT_S = 5.0     # wait this long for a camera's inputs before its first PvName

    def _announce(self, spec):
        """Write cam1:PvName so pvaDriver (re)connects to the bridge now.
        True if the write went through."""
        payload = list(spec.image_pv.encode()) + [0]
        try:
            (pv,) = self.ctx.get_pvs(spec.cam_prefix + "PvName", timeout=2.0)
            pv.wait_for_connection(timeout=5.0)
            pv.write(payload, wait=True, timeout=5.0)
        except Exception:
            return False
        log.info("%s: %sPvName = %s", spec.name, spec.cam_prefix, spec.image_pv)
        return True

    def _flush(self, cam):
        """After a connect, pvaDriver's first Acquire gets the value from
        connect time at once: spend it on a throwaway acquisition, if the
        camera is idle in Single mode (otherwise leave the camera alone)."""
        end = time.monotonic() + self.CONNECT_WAIT_S
        while cam.connected() is not True:
            if time.monotonic() > end or self.stop_event.wait(0.2):
                return
        if cam.acquiring() or int(cam._cam("ImageMode_RBV", -1)) != SINGLE:
            return
        try:
            (pv,) = self.ctx.get_pvs(cam.spec.cam_prefix + "Acquire", timeout=2.0)
            pv.wait_for_connection(timeout=5.0)
            pv.write([1], wait=False)
            log.info("%s: flushed the connect-time frame", cam.spec.name)
        except Exception:
            log.warning("%s: could not flush the connect-time frame", cam.spec.name)

    def _supervise(self, cam):
        """Write PvName on start (retrying until the IOC is up), then again
        whenever pvaDriver stays disconnected."""
        # Let the camera's inputs arrive, so the frame posted before the first
        # PvName write (the value pvaDriver finds at connect) is current
        end = time.monotonic() + self.INPUTS_WAIT_S
        while not cam.inputs_known() and time.monotonic() < end:
            if self.stop_event.wait(0.1):
                return
        while not self.stop_event.is_set():
            cam._post_current()
            if self._announce(cam.spec):
                self._flush(cam)
                break
            if self.stop_event.wait(2.0):
                return
        last = time.monotonic()
        down_since = None
        while not self.stop_event.wait(1.0):
            if cam.connected() is False:
                now = time.monotonic()
                down_since = down_since or now
                if now - down_since >= self.DOWN_GRACE_S and now - last >= self.REANNOUNCE_S:
                    cam._post_current()
                    if self._announce(cam.spec):
                        last = now
                        self._flush(cam)
            else:
                down_since = None

    def stop(self):
        self.stop_event.set()
        if self.mon is not None:
            self.mon.clear()
        if self.server is not None:
            self.server.stop()
            self.server = None
        if self.ctx is not None:
            try:
                self.ctx.disconnect()
            except Exception:
                pass


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Serve simulated camera frames to areaDetector pvaDriver IOCs")
    parser.add_argument("--config", required=True, help="TOML file of [[camera]] tables")
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO)
    bridge = CameraBridge(load_cameras(args.config))
    bridge.start()
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        pass
    finally:
        bridge.stop()


if __name__ == "__main__":
    main()
