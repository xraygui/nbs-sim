"""Serve the claude xrt layout with xrt's own DynamicBeamline (softIOC).

Isolated CA ports only, e.g.:
    EPICS_CA_SERVER_PORT=28064 EPICS_CA_REPEATER_PORT=28065 \
        .venv-xrt/bin/python examples/xrt-optics/serve_dynamic.py --seconds 60
"""
import argparse
import sys
import time
import warnings
from pathlib import Path

warnings.filterwarnings("ignore")
sys.path.insert(0, str(Path(__file__).parent))

from claude_xrt import ClaudeXrt  # noqa: E402
from xrt.backends.raycing.epics import DynamicBeamline  # noqa: E402

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--nrays", type=int, default=4000)
    ap.add_argument("--prefix", default="XRTCLAUDE")
    ap.add_argument("--seconds", type=float, default=60)
    a = ap.parse_args()
    model = ClaudeXrt(nrays=a.nrays)
    model.set(fs1_in=True)
    model.propagate()  # records bl.flowU for the layout
    layout = model.bl.export_to_json()
    dbl = DynamicBeamline(layout=layout, epicsPrefix=a.prefix)
    names = sorted(r for r in dbl.epicsInterface.pv_records)
    print("RECORDS", len(names), flush=True)
    for n in names:
        print("PV", f"{a.prefix}:{n}", flush=True)
    t_end = time.time() + a.seconds
    while time.time() < t_end:
        time.sleep(0.5)
    dbl.close()
