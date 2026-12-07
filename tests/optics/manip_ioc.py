"""Serve a sim manipulator (fixture samples) reading rays from a PV, for
test_manip_rays_ioc."""

import sys
from pathlib import Path

from caproto.server import run

from nbs_sim.devices.manipulator import Manipulator

DATA = Path(__file__).parents[1] / "sim" / "data" / "bar_samples.csv"

if __name__ == "__main__":
    m = Manipulator("TMANIP:", sample_file=str(DATA), beam_rays=sys.argv[1])
    m.load_sample_map(str(DATA.parent))
    run(m.pvdb)
