import pytest
from caproto.server.server import expand_macros


def _stock_caproto():
    try:
        expand_macros("a}b", {})
    except ValueError:
        return True
    return False


# Devices whose PV names have braces (the manipulator's "SampX}Mtr") need the
# caproto fork the sim runs on: git+https://github.com/cjtitus/caproto.git@no_macros
needs_no_macros = pytest.mark.skipif(
    _stock_caproto(), reason="needs the caproto no_macros fork (PV names with braces)"
)


import os
import subprocess
import sys
import time
from pathlib import Path

# Isolated CA ports for this package's sim, on loopback only (as in
# tests/beam_map/conftest.py, but its own port pair).
CA_ENV = {
    "EPICS_CA_AUTO_ADDR_LIST": "NO",
    "EPICS_CA_ADDR_LIST": "127.255.255.255",
    "EPICS_CAS_BEACON_ADDR_LIST": "127.255.255.255",
    "EPICS_CA_SERVER_PORT": "27064",
    "EPICS_CA_REPEATER_PORT": "27065",
}
HERE = Path(__file__).parent
STARTUP = HERE / "startup"
SRC = HERE.parents[1] / "src"


def sim_env(extra=None):
    env = dict(os.environ)
    env.update(CA_ENV)
    path = [str(SRC)] + [p for p in env.get("PYTHONPATH", "").split(os.pathsep) if p]
    env["PYTHONPATH"] = os.pathsep.join(path)
    env.update(extra or {})
    return env


@pytest.fixture(scope="module")
def ca_env():
    """Point this process's CA clients at the isolated ports."""
    saved = {k: os.environ.get(k) for k in CA_ENV}
    os.environ.update(CA_ENV)
    yield
    for key, value in saved.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value


@pytest.fixture(scope="module")
def fixture_sim(ca_env, tmp_path_factory):
    """The fixture startup dir running as ``nbs-sim`` on the isolated ports."""
    log = tmp_path_factory.mktemp("sim") / "sim.log"
    with open(log, "w") as out:
        proc = subprocess.Popen(
            [sys.executable, "-m", "nbs_sim.beamline", "--startup-dir", str(STARTUP)],
            env=sim_env(), stdout=out, stderr=subprocess.STDOUT,
        )
    from nbs_sim.simctl.client import CAClient

    client = CAClient(timeout=2.0)
    end = time.monotonic() + 20
    while True:
        try:
            client.get("SIMCTL:main:Manifest")
            break
        except Exception:
            if proc.poll() is not None or time.monotonic() > end:
                proc.terminate()
                raise RuntimeError(f"Fixture sim didn't start; see {log}")
            time.sleep(0.2)
    yield client
    proc.terminate()
    proc.wait(5)


def wait_for(fn, timeout=10.0):
    """Poll fn until it returns truthy; return its last value."""
    end = time.monotonic() + timeout
    while True:
        try:
            value = fn()
        except Exception:
            value = None
        if value or time.monotonic() > end:
            return value
        time.sleep(0.1)
