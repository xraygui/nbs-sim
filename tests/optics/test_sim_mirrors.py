"""Sim hexapod mirror axes: float positions with units, and moves that land."""

import pytest
from optics_ca import HERE, spawn, wait_for

from nbs_sim.devices.mirrors import FMBHexapodMirror, HexapodMirror

M1 = "XF:07IDA-OP{Mir:M1"


@pytest.mark.parametrize("cls, ax, sp", [(FMBHexapodMirror, "-Ax:", "}Mtr_POS_SP"),
                                         (HexapodMirror, "", "}Mtr_SP")])
def test_axis_pvs_are_float_with_units(cls, ax, sp):
    db = cls(M1).pvdb
    for axis, units in (("X", "mm"), ("Y", "mm"), ("Z", "mm"),
                        ("R", "mrad"), ("P", "mrad"), ("Yaw", "mrad")):
        for name in (f"{M1}{ax}{axis}{sp}", f"{M1}{ax}{axis}}}Mtr_MON"):
            ch = db[name]
            assert isinstance(ch.value, float), name
            assert ch.units == units, name


@pytest.fixture
def mirror_ioc():
    p = spawn([str(HERE / "sim_mirror_ioc.py")])
    yield
    p.terminate()
    p.wait(10)


def test_fmb_pitch_move_lands(mirror_ioc, ca):
    sp, mon, move = ca.get_pvs(f"{M1}-Ax:P}}Mtr_POS_SP", f"{M1}-Ax:P}}Mtr_MON",
                               f"{M1}}}MOVE_CMD.PROC", timeout=5)
    assert wait_for(lambda: mon.read(timeout=1).data[0] == 0.0)
    sp.write([0.137], wait=True, timeout=3)
    assert sp.read(timeout=2).data[0] == pytest.approx(0.137)
    move.write([1], wait=False)
    assert wait_for(lambda: abs(mon.read(timeout=1).data[0] - 0.137) < 1e-9, timeout=10)


def test_plain_positioners_start_and_take_setpoints(mirror_ioc, ca):
    # A plain FakePositioner shares DelayedFakePositioner's putter (caproto
    # attaches it to the base pvproperty); the IOC must start and accept it.
    sp, rb, hp = ca.get_pvs("TEST:plain-SP", "TEST:plain-RB", "TEST:hex:P}Mtr_SP",
                            timeout=5)
    assert wait_for(lambda: rb.read(timeout=1).data[0] == 0)
    sp.write([2], wait=True, timeout=3)
    hp.write([0.25], wait=True, timeout=3)
    assert hp.read(timeout=2).data[0] == pytest.approx(0.25)
