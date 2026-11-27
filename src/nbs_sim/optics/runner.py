"""
Run the optics engine for an IOC, inline or in a worker process.

With ``layout.use_process()`` (the xrt backend, by default) the engine lives
in a spawned child process, so ray tracing never blocks the IOC's event
loop. The IOC sends a snapshot of input values and awaits the result; a dead
worker is restarted on the next call.
"""

from __future__ import annotations

import asyncio
import logging
import multiprocessing as mp

log = logging.getLogger(__name__)

STARTUP_TIMEOUT_S = 60.0  # first call: importing xrt and building the beamline
CALL_TIMEOUT_S = 10.0


def _worker(layout, conn):
    from .engine import OpticsEngine

    try:
        engine = OpticsEngine(layout)
    except Exception as e:  # report, then exit
        conn.send(("error", f"{type(e).__name__}: {e}"))
        return
    conn.send(("ready", None))
    while True:
        try:
            values = conn.recv()
        except EOFError:
            return
        if values is None:
            return
        try:
            conn.send(("ok", engine.compute(values)))
        except Exception as e:
            conn.send(("error", f"{type(e).__name__}: {e}"))


class OpticsRunner:
    def __init__(self, layout, process=None):
        self.layout = layout
        self.process = layout.use_process() if process is None else process
        self._engine = None
        self._proc = None
        self._conn = None

    # ---- inline ---------------------------------------------------------
    def _inline(self, values):
        if self._engine is None:
            from .engine import OpticsEngine

            self._engine = OpticsEngine(self.layout)
        return self._engine.compute(values)

    # ---- worker process -------------------------------------------------
    def _start(self):
        ctx = mp.get_context("spawn")
        parent, child = ctx.Pipe()
        self._proc = ctx.Process(target=_worker, args=(self.layout, child),
                                 name="nbs-optics-worker", daemon=True)
        self._proc.start()
        child.close()
        self._conn = parent
        if not parent.poll(STARTUP_TIMEOUT_S):
            raise RuntimeError("optics worker did not start")
        kind, msg = parent.recv()
        if kind != "ready":
            raise RuntimeError(f"optics worker failed to start: {msg}")
        log.info("Optics worker started (pid %s, %s backend)", self._proc.pid,
                 self.layout.backend)

    def _roundtrip(self, values):
        if self._proc is None or not self._proc.is_alive():
            if self._proc is not None:
                log.warning("Optics worker died (exit %s); restarting",
                            self._proc.exitcode)
            self._start()
        self._conn.send(values)
        if not self._conn.poll(CALL_TIMEOUT_S):
            self._kill()
            raise RuntimeError("optics worker timed out")
        kind, res = self._conn.recv()
        if kind != "ok":
            raise RuntimeError(res)
        return res

    def _kill(self):
        if self._proc is not None:
            self._proc.kill()
            self._proc.join(5)
        self._proc = None

    # ---- API ------------------------------------------------------------
    def compute_sync(self, values):
        return self._roundtrip(values) if self.process else self._inline(values)

    async def compute(self, values):
        """The OpticsResult for ``values``, or None after an error (logged)."""
        try:
            if not self.process:
                return self._inline(values)
            loop = asyncio.get_running_loop()
            return await loop.run_in_executor(None, self._roundtrip, dict(values))
        except Exception:
            log.exception("Optics computation failed")
            return None

    def close(self):
        if self._proc is not None and self._proc.is_alive():
            try:
                self._conn.send(None)
                self._proc.join(5)
            except (BrokenPipeError, OSError):
                pass
            if self._proc.is_alive():
                self._kill()
        self._proc = None
