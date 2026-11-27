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


def test_plain_positioners_move(mirror_ioc, ca):
    # DelayedFakePositioner used to replace FakePositioner's putter (caproto
    # attaches putters to the pvproperty object), so plain positioners stored
    # setpoints and never moved.
    sp, rb, msp, mrb, hsp, hmon = ca.get_pvs(
        "TEST:plain-SP", "TEST:plain-RB", "TEST:Phs:Mode-SP", "TEST:Phs:Mode-RB",
        "TEST:hex:P}Mtr_SP", "TEST:hex:P}Mtr_MON", timeout=5)
    assert wait_for(lambda: mrb.read(timeout=1).data[0] == 2)
    sp.write([2], wait=True, timeout=3)
    msp.write([3], wait=True, timeout=3)
    hsp.write([0.25], wait=True, timeout=3)
    assert wait_for(lambda: rb.read(timeout=1).data[0] == 2, timeout=10)
    assert wait_for(lambda: mrb.read(timeout=1).data[0] == 3, timeout=10)
    assert wait_for(lambda: hmon.read(timeout=1).data[0] == pytest.approx(0.25),
                    timeout=10)


def test_wiener_channel_ramps(mirror_ioc, ca):
    sp, sense = ca.get_pvs("TEST:HV:u300}V-Set", "TEST:HV:u300}V-Sense", timeout=5)
    assert wait_for(lambda: sense.read(timeout=1).data[0] == 0.0)
    sp.write([1.0], wait=True, timeout=3)
    assert wait_for(lambda: sense.read(timeout=1).data[0] == pytest.approx(1.0),
                    timeout=10)


def test_fmb_axis_waits_for_move_cmd(mirror_ioc, ca):
    sp, mon = ca.get_pvs(f"{M1}-Ax:X}}Mtr_POS_SP", f"{M1}-Ax:X}}Mtr_MON", timeout=5)
    assert wait_for(lambda: mon.read(timeout=1).data[0] == 0.0)
    sp.write([0.5], wait=True, timeout=3)
    import time

    time.sleep(1.0)
    assert mon.read(timeout=1).data[0] == 0.0
