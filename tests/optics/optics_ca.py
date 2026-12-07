import os
import subprocess
import sys
import time
from pathlib import Path

# Isolated CA ports on loopback, as in tests/beam_map (plan: 28064/28065).
CA_ENV = {
    "EPICS_CA_AUTO_ADDR_LIST": "NO",
    "EPICS_CA_ADDR_LIST": "127.255.255.255",
    "EPICS_CAS_BEACON_ADDR_LIST": "127.255.255.255",
    "EPICS_CA_SERVER_PORT": "28064",
    "EPICS_CA_REPEATER_PORT": "28065",
}
os.environ.update(CA_ENV)

HERE = Path(__file__).parent
SRC = HERE.parents[1] / "src"
EXAMPLE = HERE.parents[1] / "examples" / "claude-optics"


def spawn(args, extra_env=None):
    env = dict(os.environ)
    # keep any PYTHONPATH (e.g. the caproto no_macros fork, which PVGroups
    # with '}' in PV names need)
    env["PYTHONPATH"] = os.pathsep.join(
        [str(SRC)] + [p for p in [os.environ.get("PYTHONPATH")] if p])
    env.pop("NBS_SIM_MODE", None)
    env.update(extra_env or {})
    return subprocess.Popen([sys.executable, *args], env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


class Procs:
    def __init__(self):
        self.all = []

    def start_inputs(self):
        self.all.append(spawn([str(HERE / "fake_claude_inputs.py")]))

    def start_optics_ioc(self, *extra):
        self.all.append(spawn(["-m", "nbs_sim.optics.ioc", "--map",
                               str(EXAMPLE / "beam_map.toml"), *extra]))

    def start_map_ioc(self, *extra):
        self.all.append(spawn(["-m", "nbs_sim.beam_map.ioc", "--sim", "--map",
                               str(EXAMPLE / "beam_map.toml"), *extra]))

    def stop_all(self):
        for p in self.all:
            if p.poll() is None:
                p.terminate()
                try:
                    p.wait(10)
                except subprocess.TimeoutExpired:
                    p.kill()


def wait_for(fn, timeout=15.0):
    end = time.monotonic() + timeout
    while True:
        try:
            value = fn()
        except Exception:
            value = None
        if value or time.monotonic() > end:
            return value
        time.sleep(0.1)
