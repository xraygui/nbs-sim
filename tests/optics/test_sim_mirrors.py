"""Sim hexapod mirror axes: float positions with units, and moves that land."""

import time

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


def test_fmb_busy_until_the_move_lands(mirror_ioc, ca):
    # sst_base's FMB mirror axes are done when BUSY_STS is 0: it must stay 1
    # until the axes arrive (found live: scans read the camera mid-move)
    sp, mon, move, busy = ca.get_pvs(f"{M1}-Ax:P}}Mtr_POS_SP", f"{M1}-Ax:P}}Mtr_MON",
                                     f"{M1}}}MOVE_CMD.PROC", f"{M1}}}BUSY_STS", timeout=5)
    assert wait_for(lambda: mon.read(timeout=1).data[0] == 0.0)
    sp.write([0.8], wait=True, timeout=3)
    move.write([1], wait=False)
    assert wait_for(lambda: busy.read(timeout=1).data[0] == 1, timeout=2)
    seen = []
    end = time.monotonic() + 15
    while time.monotonic() < end:
        b, m = busy.read(timeout=1).data[0], mon.read(timeout=1).data[0]
        seen.append((b, m))
        if b == 0:
            break
        time.sleep(0.02)
    assert seen[-1][0] == 0
    assert seen[-1][1] == pytest.approx(0.8)  # not done before it arrived
    assert any(b == 1 and abs(m - 0.8) > 0.1 for b, m in seen)  # busy while moving


def test_fmb_busy_survives_a_new_move_mid_move(mirror_ioc, ca):
    # A second MOVE_CMD while moving: the first move's completion must not
    # clear BUSY_STS for the second
    sp, mon, move, busy = ca.get_pvs(f"{M1}-Ax:P}}Mtr_POS_SP", f"{M1}-Ax:P}}Mtr_MON",
                                     f"{M1}}}MOVE_CMD.PROC", f"{M1}}}BUSY_STS", timeout=5)
    assert wait_for(lambda: mon.read(timeout=1).data[0] == 0.0)
    sp.write([0.5], wait=True, timeout=3)
    move.write([1], wait=False)
    assert wait_for(lambda: busy.read(timeout=1).data[0] == 1, timeout=2)
    time.sleep(0.15)
    sp.write([-0.6], wait=True, timeout=3)
    move.write([1], wait=False)
    end = time.monotonic() + 15
    while time.monotonic() < end:
        b, m = busy.read(timeout=1).data[0], mon.read(timeout=1).data[0]
        if b == 0:
            break
        time.sleep(0.02)
    assert m == pytest.approx(-0.6)


def test_mirror_and_slits_start_where_sim_conf_says(mirror_ioc, ca):
    """positions= (sim_conf.toml [devices]) sets where axes and blades start,
    so the sim can start at the beamline's aligned values; user_limits= lets
    the bottom and inboard blades sit below 0."""
    p, x, y, top, bot, inb, outb, llm = ca.get_pvs(
        "TEST:{Mir:M4-Ax:P}Mtr_MON", "TEST:{Mir:M4-Ax:X}Mtr_MON", "TEST:{Mir:M4-Ax:Y}Mtr_MON",
        "TEST:{Slt:01-Ax:T}Mtr.RBV", "TEST:{Slt:01-Ax:B}Mtr.RBV", "TEST:{Slt:01-Ax:I}Mtr.RBV",
        "TEST:{Slt:01-Ax:O}Mtr.RBV", "TEST:{Slt:01-Ax:B}Mtr.LLM", timeout=5)
    for pv, want in ((p, 2.504), (x, 27.4), (y, 0.0), (top, 5), (bot, -5), (inb, -4), (outb, 4),
                     (llm, -15)):
        assert wait_for(lambda: pv.read(timeout=1).data[0] == pytest.approx(want)), (pv, want)


@pytest.mark.parametrize("make", [
    lambda: FMBHexapodMirror(M1, positions={"tilt": 1}),
    lambda: HexapodMirror(M1, positions={"pitch": 1, "Roll": 2}),
])
def test_unknown_mirror_axis_is_refused(make):
    with pytest.raises(ValueError, match="axis"):
        make()


def test_unknown_slit_blade_is_refused():
    from nbs_sim.devices.slits import QuadSlits, QuadSlitsLimitFactory
    with pytest.raises(ValueError, match="blade"):
        QuadSlits("TEST:{Slt:02-Ax:", positions={"left": 1})
    with pytest.raises(ValueError, match="user_limits"):
        QuadSlitsLimitFactory("TEST:{Slt:03-Ax:", user_limits=[1, 2, 3])
