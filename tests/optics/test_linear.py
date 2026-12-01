"""The plan's Step A physics checks, on the linear backend."""

import math
import time

import numpy as np
import pytest
from optics_helpers import engine, pv

from nbs_sim.optics.engine import source_sigmas

SX, SXP, SY, SYP = source_sigmas(500.0, 2.0, (0.10, 0.02, 0.01, 0.005))


def mirror(**kw):
    m = {"name": "m", "node": "a", "type": "mirror", "s": 10.0, "theta_mrad": 26.0,
         "pitch": pv("P"), "translation": pv("T"), "roll": pv("R")}
    m.update(kw)
    return m


def screen(s=15.0, node="b", name="scr", **kw):
    return {"name": name, "node": node, "type": "screen", "s": s,
            "extent_mm": [-5, 5, -5, 5], **kw}


def test_drift_size_from_waist():
    e = engine([{"name": "k", "node": "a", "type": "marker", "s": 20.0}])
    m = e.compute({}).nodes["a"]
    assert m.sig_x == pytest.approx(math.hypot(SX, 20 * SXP), rel=0.02)
    assert m.sig_y == pytest.approx(math.hypot(SY, 20 * SYP), rel=0.02)
    assert m.cen_x == pytest.approx(0, abs=1e-12)  # antithetic source


@pytest.mark.parametrize("plane, side", [("x", 1), ("x", -1), ("y", 1), ("y", -1)])
def test_pitch_moves_spot_two_delta_distance(plane, side):
    e = engine([mirror(plane=plane, side=side), screen()])
    m = e.compute({"P": 0.1}).nodes["b"]
    cen, other = (m.cen_x, m.cen_y) if plane == "x" else (m.cen_y, m.cen_x)
    assert cen == pytest.approx(side * 2 * 0.1 * 5.0, rel=0.01)
    assert other == pytest.approx(0, abs=1e-9)


def test_translation_shifts_spot():
    e = engine([mirror(), screen()])
    m = e.compute({"T": 0.5}).nodes["b"]
    assert m.cen_x == pytest.approx(2 * 0.5 * math.cos(0.026), rel=0.01)


def test_roll_steers_other_plane():
    e = engine([mirror(), screen()])
    m = e.compute({"R": 1.0}).nodes["b"]
    assert m.cen_y == pytest.approx(2 * 1.0 * math.sin(0.026) * 5.0, rel=0.01)


def test_slit_blade_scan_is_erf():
    e = engine([{"name": "sl", "node": "a", "type": "slit", "s": 20.0,
                 "outboard": pv("O")}], n=20000)
    sig = math.hypot(SX, 20 * SXP)
    for edge in (-1.0, -0.5, 0.0, 0.3, 0.8, 1.5):
        t = e.compute({"O": edge}).transmission["a"]
        assert t == pytest.approx(0.5 * (1 + math.erf(edge / (math.sqrt(2) * sig))), abs=0.02)


def test_symmetric_gap_transmission():
    e = engine([{"name": "sl", "node": "a", "type": "slit", "s": 20.0,
                 "inboard": pv("I"), "outboard": pv("O")}], n=20000)
    sig = math.hypot(SX, 20 * SXP)
    t = e.compute({"I": -0.4, "O": 0.4}).transmission["a"]
    assert t == pytest.approx(math.erf(0.4 / (math.sqrt(2) * sig)), abs=0.02)


def test_slit_clips_divergence_downstream():
    els = [{"name": "sl", "node": "a", "type": "slit", "s": 10.0,
            "inboard": pv("I"), "outboard": pv("O")},
           {"name": "far", "node": "b", "type": "marker", "s": 40.0}]
    e = engine(els)
    open_ = e.compute({"I": -10, "O": 10}).nodes["b"]
    shut = e.compute({"I": -0.05, "O": 0.05}).nodes["b"]
    assert shut.div_x < 0.8 * open_.div_x
    assert shut.sig_x < 0.8 * open_.sig_x


def test_thin_lens_focus_at_image_distance():
    p, q = 10.0, 2.0
    f = 1 / (1 / p + 1 / q)
    els = [mirror(focal_x_m=f, focal_y_m=f)]
    for i, dz in enumerate((-0.4, -0.2, 0.0, 0.2, 0.4)):
        els.append({"name": f"k{i}", "node": "b", "type": "marker", "s": p + q + dz})
    res = engine(els).compute({})
    sizes = [res.elements[f"k{i}"].sig_x for i in range(5)]
    assert int(np.argmin(sizes)) == 2
    assert sizes[2] == pytest.approx(SX * q / p, rel=0.05)


def test_focal_length_moves_waist():
    els = [mirror(focal_x_m=pv("F"))] + [
        {"name": f"k{i}", "node": "b", "type": "marker", "s": 10.0 + z}
        for i, z in enumerate((1.5, 2.0, 2.5, 3.0))]
    e = engine(els)
    def waist(f):
        r = e.compute({"F": f})
        return int(np.argmin([r.elements[f"k{i}"].sig_x for i in range(4)]))
    assert waist(1 / (1 / 10 + 1 / 2.0)) == 1
    assert waist(1 / (1 / 10 + 1 / 3.0)) == 3


def test_mirror_length_clips_like_aperture():
    L = 20.0  # mm; half-aperture at the mirror = 10 * sin(26 mrad) = 0.26 mm
    e = engine([mirror(length_mm=L), screen()], n=20000)
    t = e.compute({}).transmission["a"]
    sig = math.hypot(SX, 10 * SXP)
    assert t == pytest.approx(math.erf(0.5 * L * math.sin(0.026) / (math.sqrt(2) * sig)), abs=0.02)


def test_profile_sum_and_centroid():
    e = engine([mirror(), screen(blur_mm=0.0)])
    r = e.compute({"P": 0.05})
    prof, m = r.profiles["scr"], r.nodes["b"]
    assert prof.data.shape == (64, 64)
    assert prof.data.sum() == pytest.approx(m.weight, rel=1e-3)
    xs = np.linspace(-5, 5, 65)
    xc = 0.5 * (xs[1:] + xs[:-1])
    cen = float((prof.data.sum(axis=0) * xc).sum() / prof.data.sum())
    assert cen == pytest.approx(m.cen_x, abs=10 / 64)
    assert prof.inserted


def test_screen_inserted_flag():
    e = engine([screen(s=5.0, node="a", inserted={"pv": "IN", "eq": 1})])
    assert not e.compute({}).profiles["scr"].inserted
    assert e.compute({"IN": 1}).profiles["scr"].inserted


def test_deterministic():
    e = engine([mirror(), screen()])
    a, b = e.compute({"P": 0.02}), e.compute({"P": 0.02})
    assert np.array_equal(a.profiles["scr"].data, b.profiles["scr"].data)
    assert a.nodes == b.nodes


def test_disconnected_inputs_use_nominal():
    e = engine([mirror(), screen()])
    assert e.compute({"P": None}).nodes == e.compute({}).nodes


def test_speed_ten_elements():
    els = [{"name": f"k{i}", "node": "a", "type": "marker", "s": 1.0 + i} for i in range(8)]
    els += [mirror(s=20.0, node="b"), screen(s=25.0, node="c")]
    e = engine(els)
    e.compute({})
    t0 = time.perf_counter()
    for _ in range(10):
        e.compute({"P": 0.01})
    assert (time.perf_counter() - t0) / 10 < 0.02  # plan target 5 ms; loose for CI


# ---- attenuators ----------------------------------------------------------


def att(s=10.0, node="a", name="att", **kw):
    return {"name": name, "node": node, "type": "attenuator", "s": s,
            "transmission": pv("T"), **kw}


def ray_marker(s=15.0, node="b"):
    return {"name": "k", "node": node, "type": "marker", "s": s, "rays": True}


def test_attenuator_scales_weight_downstream():
    e = engine([att(), ray_marker()])
    full, res = e.compute({"T": 1.0}), e.compute({"T": 0.25})
    assert res.transmission["a"] == pytest.approx(0.25)
    assert res.transmission["b"] == pytest.approx(1.0)
    assert res.nodes["b"].weight == pytest.approx(0.25)
    assert res.rays["k"][4].sum() == pytest.approx(0.25)
    assert res.nodes["b"].sig_x == pytest.approx(full.nodes["b"].sig_x)
    assert res.nodes["b"].sig_y == pytest.approx(full.nodes["b"].sig_y)


@pytest.mark.parametrize("values", [{"T": 1.0}, {}])
def test_attenuator_identity_is_bit_identical(values):
    plain = engine([{"name": "att", "node": "a", "type": "marker", "s": 10.0},
                    ray_marker()]).compute({})
    res = engine([att(), ray_marker()]).compute(values)
    assert res.nodes == plain.nodes
    assert res.transmission == plain.transmission
    assert np.array_equal(res.rays["k"], plain.rays["k"])


@pytest.mark.parametrize("value, expected", [
    (1.7, 1.0), (-1.0, 0.0), (float("nan"), 1.0), (None, 1.0)])
def test_attenuator_clips_and_defaults(value, expected):
    values = {} if value is None else {"T": value}
    res = engine([att(), ray_marker()]).compute(values)
    assert res.transmission["a"] == pytest.approx(expected)


def test_attenuator_default_overrides():
    res = engine([att(transmission={"pv": "T", "default": 0.3}),
                  ray_marker()]).compute({})
    assert res.transmission["a"] == pytest.approx(0.3)


def test_attenuator_zero():
    import warnings

    with warnings.catch_warnings():
        warnings.simplefilter("error")
        res = engine([att(), ray_marker()]).compute({"T": 0.0})
    assert res.transmission["a"] == 0.0
    assert res.nodes["b"].weight == 0.0
    assert res.rays["k"].shape == (5, 0)


def test_attenuator_shares_node():
    ap = {"name": "ap", "node": "a", "type": "aperture", "s": 5.0,
          "half_x_mm": 0.1, "half_y_mm": 100.0}
    alone = engine([ap, ray_marker()]).compute({}).transmission["a"]
    both_ = engine([ap, att(), ray_marker()]).compute({"T": 0.5}).transmission["a"]
    assert 0 < alone < 1
    assert both_ == pytest.approx(alone * 0.5)
