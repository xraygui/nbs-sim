"""The map IOC with an optics layout, over CA on isolated ports."""

import importlib.util

import numpy as np
import pytest
from caproto import ChannelType
from optics_ca import EXAMPLE, wait_for

P = "NBS_MAP:"
M1P = "XF:07IDA-OP{Mir:M1-Ax:P}Mtr_MON"
FE_O = "XF:07IDA-OP{Slt:FE-Ax:O}Mtr.RBV"
FE_I = "XF:07IDA-OP{Slt:FE-Ax:I}Mtr.RBV"
FS1 = "NBS_SIM:fs1:In-Sts"


def read(ca, name, whole=False):
    (pv,) = ca.get_pvs(name, timeout=1)
    resp = pv.read(timeout=2)
    if resp.data_type in (ChannelType.CHAR,):
        return bytes(resp.data).rstrip(b"\0").decode()
    if resp.data_type == ChannelType.ENUM:
        return resp.data[0]
    return np.asarray(resp.data) if whole else float(resp.data[0])


def write(ca, name, value):
    (pv,) = ca.get_pvs(name, timeout=1)
    pv.write([value], wait=True, timeout=2)


def near(ca, name, target, tol):
    return lambda: abs(read(ca, name) - target) <= tol


def start(procs, ca, *extra):
    procs.start_inputs()
    procs.start_map_ioc(*extra)
    assert wait_for(near(ca, P + "fs1:CenX", 0.0, 0.05), timeout=30)


def test_pitch_moves_fs1_spot(procs, ca):
    start(procs, ca)
    write(ca, M1P, 0.1)
    assert wait_for(near(ca, P + "fs1:CenX", 1.0, 0.02))
    assert read(ca, P + "fs1:SigX") == pytest.approx(0.96, rel=0.05)


def test_blades_clip_transmission_and_flux(procs, ca):
    start(procs, ca)
    flux0 = read(ca, P + "es_chamber:Flux")
    assert flux0 > 0
    write(ca, FE_O, 0.0)
    assert wait_for(lambda: read(ca, P + "fe_slits:Transmission") < 0.55)
    t = read(ca, P + "fe_slits:Transmission")
    assert t == pytest.approx(0.5, abs=0.03)
    # Flux at the sample follows the clipping of every node upstream
    assert wait_for(lambda: read(ca, P + "es_chamber:Flux") < 0.6 * flux0)
    write(ca, FE_I, -0.2)
    assert wait_for(lambda: read(ca, P + "fe_slits:Transmission") < 0.2)


def test_inserting_screen(procs, ca):
    start(procs, ca)
    assert read(ca, P + "fs1:Inserted") == 0
    write(ca, FS1, 1)
    assert wait_for(lambda: read(ca, P + "fs1:Inserted") == 1)
    assert wait_for(lambda: read(ca, P + "fs1:Profile", whole=True).sum() > 0.5)
    shape = read(ca, P + "fs1:ProfileShape", whole=True)
    assert list(shape) == [64, 64]
    assert wait_for(lambda: read(ca, P + "mono:Flux") == 0)
    assert "fs1" in read(ca, P + "mono:Reason")


def test_no_optics_flag(procs, ca):
    procs.start_inputs()
    procs.start_map_ioc("--no-optics")
    assert wait_for(lambda: read(ca, P + "mono:Flux") > 0, timeout=30)
    with pytest.raises(Exception):
        read(ca, P + "fs1:CenX")


@pytest.mark.skipif(importlib.util.find_spec("xrt") is None, reason="needs xrt")
def test_xrt_backend_in_worker(procs, ca, tmp_path):
    text = (EXAMPLE / "beam_optics.sim.toml").read_text()
    layout = tmp_path / "beam_optics.sim.toml"
    layout.write_text(text.replace('backend = "linear"', 'backend = "xrt"'))
    procs.start_inputs()
    procs.start_map_ioc("--optics", str(layout))
    assert wait_for(near(ca, P + "fs1:CenX", 0.0, 0.08), timeout=60)
    write(ca, M1P, 0.1)
    assert wait_for(near(ca, P + "fs1:CenX", 1.0, 0.08))
    # xrt's toroid focus is larger than the thin lens's 11 um
    assert read(ca, P + "es_chamber:SigX") > 0.015
