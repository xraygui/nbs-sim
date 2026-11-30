"""nbs-optics-ioc and the beam map IOC together, over CA (isolated ports).

The optics IOC serves NBS_OPTICS:*; the map IOC knows nothing of optics and
picks up the clipping through the example's sim overlay.
"""

import importlib.util

import numpy as np
import pytest
from caproto import ChannelType
from optics_ca import EXAMPLE, wait_for

O, P = "NBS_OPTICS:", "NBS_MAP:"
M1P = "XF:07IDA-OP{Mir:M1-Ax:P}Mtr_MON"
FE_O = "XF:07IDA-OP{Slt:FE-Ax:O}Mtr.RBV"
FE_I = "XF:07IDA-OP{Slt:FE-Ax:I}Mtr.RBV"
FS1 = "NBS_SIM:fs1:In-Sts"


def read(ca, name, whole=False):
    (pv,) = ca.get_pvs(name, timeout=1)
    resp = pv.read(timeout=2)
    if resp.data_type == ChannelType.CHAR:
        return bytes(resp.data).rstrip(b"\0").decode()
    if resp.data_type in (ChannelType.ENUM, ChannelType.STRING):
        v = resp.data[0]
        return v.decode() if isinstance(v, bytes) else v
    return np.asarray(resp.data) if whole else float(resp.data[0])


def write(ca, name, value):
    (pv,) = ca.get_pvs(name, timeout=1)
    pv.write([value], wait=True, timeout=2)


def near(ca, name, target, tol):
    return lambda: abs(read(ca, name) - target) <= tol


def start(procs, ca, *optics_args, map_ioc=True):
    procs.start_inputs()
    procs.start_optics_ioc(*optics_args)
    if map_ioc:
        procs.start_map_ioc()
    assert wait_for(near(ca, O + "fs1:CenX", 0.0, 0.08), timeout=60)


def test_pitch_moves_fs1_spot(procs, ca):
    start(procs, ca, map_ioc=False)
    assert read(ca, O + "Backend") == "linear"
    write(ca, M1P, 0.1)
    assert wait_for(near(ca, O + "fs1:CenX", 1.0, 0.02))
    assert read(ca, O + "fs1:SigX") == pytest.approx(0.96, rel=0.05)
    assert read(ca, O + "ComputeTime") > 0


def test_map_flux_follows_optics_through_overlay(procs, ca):
    start(procs, ca)
    assert wait_for(lambda: read(ca, P + "es_chamber:Flux") > 0, timeout=30)
    flux0 = read(ca, P + "es_chamber:Flux")
    write(ca, FE_O, 0.0)
    assert wait_for(near(ca, O + "fe_slits:Transmission", 0.5, 0.03))
    assert wait_for(near(ca, P + "fe_slits:Transmission", 0.5, 0.03))
    assert wait_for(lambda: read(ca, P + "es_chamber:Flux") < 0.6 * flux0)
    write(ca, FE_I, -0.2)
    assert wait_for(lambda: read(ca, P + "fe_slits:Transmission") < 0.2)


def test_map_ioc_has_no_optics_pvs(procs, ca):
    procs.start_inputs()
    procs.start_map_ioc()
    assert wait_for(lambda: read(ca, P + "mono:Flux") > 0, timeout=30)
    # without the optics IOC, sim mode ignores the overlay's NBS_OPTICS inputs
    assert read(ca, P + "fe_slits:Transmission") == 1.0
    with pytest.raises(Exception):
        read(ca, P + "fs1:CenX")


def test_inserting_screen(procs, ca):
    start(procs, ca)
    assert read(ca, O + "fs1:Inserted") == 0
    write(ca, FS1, 1)
    assert wait_for(lambda: read(ca, O + "fs1:Inserted") == 1)
    assert wait_for(lambda: read(ca, O + "fs1:Profile", whole=True).sum() > 0.5)
    assert list(read(ca, O + "fs1:ProfileShape", whole=True)) == [64, 64]
    # the map blocks downstream of the screen itself
    assert wait_for(lambda: read(ca, P + "mono:Flux") == 0)
    assert "fs1" in read(ca, P + "mono:Reason")


@pytest.mark.skipif(importlib.util.find_spec("xrt") is None, reason="needs xrt")
def test_xrt_backend_in_worker(procs, ca, tmp_path):
    text = (EXAMPLE / "beam_optics.sim.toml").read_text()
    layout = tmp_path / "beam_optics.sim.toml"
    layout.write_text(text.replace('backend = "linear"', 'backend = "xrt"'))
    start(procs, ca, "--layout", str(layout), map_ioc=False)
    assert read(ca, O + "Backend") == "xrt"
    write(ca, M1P, 0.1)
    assert wait_for(near(ca, O + "fs1:CenX", 1.0, 0.08))
    assert read(ca, O + "es_chamber:SigX") > 0.015  # toroid aberrations


def test_rays_at_the_sample(procs, ca):
    start(procs, ca, map_ioc=False)
    assert wait_for(lambda: read(ca, O + "sample:RaysCount") > 3000)
    n = int(read(ca, O + "sample:RaysCount"))
    flat = read(ca, O + "sample:Rays", whole=True)
    assert len(flat) == 5 * n
    rays = flat.reshape(n, 5)
    assert 0.9 < rays[:, 4].sum() <= 1.0  # weight reaching the sample
    write(ca, M1P, 0.1)  # M3 clips about half: fewer, lighter rays
    assert wait_for(lambda: read(ca, O + "sample:RaysCount") < 0.7 * n)
