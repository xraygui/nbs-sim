"""The sim manipulator taking a ray bundle over CA (isolated ports)."""

import json

import numpy as np
from caproto import ChannelType
from optics_ca import HERE, spawn, wait_for

from nbs_sim.beam_on_sample import Rays

M = "TMANIP:"


def fractions(ca):
    (pv,) = ca.get_pvs(M + "Sim:Fractions", timeout=2)
    resp = pv.read(timeout=2)
    assert resp.data_type == ChannelType.CHAR  # not cut at 40 characters
    return json.loads(bytes(resp.data).rstrip(b"\0").decode() or "{}")


def test_manipulator_follows_the_rays_pv(ca):
    procs = [spawn([str(HERE / "fake_rays.py")]),
             spawn([str(HERE / "manip_ioc.py"), "TRAYS:Rays"])]
    try:
        rays_pv, x, y, z, r = ca.get_pvs(
            "TRAYS:Rays", M + "SampX}Mtr", M + "SampY}Mtr", M + "SampZ}Mtr",
            M + "SampTh}Mtr", timeout=10)
        for pv in (rays_pv, x, y, z, r):
            pv.wait_for_connection(timeout=60)
        for ax in ("SampY", "SampZ", "SampTh"):  # fast moves for the test
            (velo,) = ca.get_pvs(f"{M}{ax}}}Mtr.VELO", timeout=10)
            velo.write([1000.0], wait=True, timeout=5)
        # put A's centre (side 1: motor (0, -12.25, 269) at r = 90) in the beam
        for pv, v in ((y, -12.25), (z, 269.0), (r, 90.0)):
            pv.write([v], wait=False, timeout=2)
        g = Rays.gaussian(n=2000, sig_x=0.2, sig_y=0.2)
        flat = np.column_stack([g.x, g.xp, g.y, g.yp, g.w]).ravel()
        rays_pv.write(flat.tolist(), wait=True, timeout=5)
        assert wait_for(lambda: fractions(ca).get("A", 0) > 0.99, timeout=60)
        # beam 6 mm outboard (+x): off A, still on the bar
        g2 = Rays.gaussian(n=2000, sig_x=0.2, sig_y=0.2, cen_x=6.0)
        rays_pv.write(np.column_stack([g2.x, g2.xp, g2.y, g2.yp, g2.w]).ravel().tolist(),
                      wait=True, timeout=5)
        assert wait_for(lambda: fractions(ca) == {"bar": 1.0}, timeout=10)
    finally:
        for p in procs:
            p.terminate()
            p.wait(10)
