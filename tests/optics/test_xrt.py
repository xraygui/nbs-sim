"""The linear maps against xrt's ray tracing (needs xrt; skipped without)."""

import math

import numpy as np
import pytest
from optics_helpers import EXAMPLE, engine, example_map, pv

pytest.importorskip("xrt")

from nbs_sim.optics.engine import OpticsEngine  # noqa: E402
from nbs_sim.optics.layout import load_layout  # noqa: E402

N = 8000


def mirror(**kw):
    m = {"name": "m", "node": "a", "type": "mirror", "s": 10.0, "theta_mrad": 26.0,
         "pitch": pv("P"), "translation": pv("T"), "roll": pv("R")}
    m.update(kw)
    return m


def marker(s=15.0):
    return {"name": "k", "node": "b", "type": "marker", "s": s}


def shift(e, values, node="b"):
    a, b = e.compute(values).nodes[node], e.compute({}).nodes[node]
    return a.cen_x - b.cen_x, a.cen_y - b.cen_y


def both(elements):
    return engine(elements, "linear", N), engine(elements, "xrt", N)


CASES = [
    ("pitch x+", dict(plane="x", side=1), {"P": 0.2}),
    ("pitch x-", dict(plane="x", side=-1), {"P": 0.2}),
    ("pitch y+", dict(plane="y", side=1), {"P": 0.2}),
    ("pitch y-", dict(plane="y", side=-1), {"P": -0.3}),
    ("translation x+", dict(plane="x", side=1), {"T": 1.0}),
    ("translation y-", dict(plane="y", side=-1), {"T": 0.7}),
    ("roll x+", dict(plane="x", side=1), {"R": 2.0}),
    ("roll x-", dict(plane="x", side=-1), {"R": 2.0}),
    ("roll y+", dict(plane="y", side=1), {"R": 2.0}),
    ("roll y-", dict(plane="y", side=-1), {"R": 2.0}),
]


@pytest.mark.parametrize("name, kw, values", CASES, ids=[c[0] for c in CASES])
def test_flat_mirror_matches_xrt(name, kw, values):
    lin, xrt = both([mirror(**kw), marker()])
    sl, sx = shift(lin, values), shift(xrt, values)
    for a, b in zip(sl, sx):
        assert a == pytest.approx(b, rel=0.02, abs=0.003), (sl, sx)
    assert max(map(abs, sx)) > 0.05  # the case actually moves the beam


@pytest.mark.parametrize("values", [{"P": 0.05}, {"T": 0.5}, {"T": -0.5}])
def test_focusing_mirror_matches_xrt(values):
    f = 1 / (1 / 10 + 1 / 5)
    lin, xrt = both([mirror(focal_x_m=f, focal_y_m=f), marker(s=15.0)])
    sl, sx = shift(lin, values), shift(xrt, values)
    assert sl[0] == pytest.approx(sx[0], rel=0.05, abs=0.003), (sl, sx)


def test_mirror_length_clipping_matches_xrt():
    lin, xrt = both([mirror(length_mm=20.0), marker()])
    assert lin.compute({}).transmission["a"] == pytest.approx(
        xrt.compute({}).transmission["a"], abs=0.02)
    # translation moves the footprint along the mirror
    assert lin.compute({"T": 0.1}).transmission["a"] == pytest.approx(
        xrt.compute({"T": 0.1}).transmission["a"], abs=0.03)


def test_slit_matches_xrt():
    els = [{"name": "sl", "node": "a", "type": "slit", "s": 20.0,
            "inboard": pv("I"), "outboard": pv("O")}, marker(s=25.0)]
    lin, xrt = both(els)
    for v in ({"I": -0.5, "O": 0.5}, {"I": 0.0, "O": 1.0}):
        assert lin.compute(v).transmission["a"] == pytest.approx(
            xrt.compute(v).transmission["a"], abs=0.02)


def test_incremental_equals_full_retrace():
    els = [mirror(), {"name": "m2", "node": "b", "type": "mirror", "s": 20.0,
                      "theta_mrad": 20.0, "pitch": pv("P2")}, marker(s=30.0) | {"node": "c"}]
    e = engine(els, "xrt", 2000)
    e.compute({})
    inc = e.compute({"P2": 0.1})  # re-traces from m2 only
    fresh = engine(els, "xrt", 2000).compute({"P2": 0.1})
    assert inc.nodes == fresh.nodes


def test_example_layout_xrt_vs_linear():
    lay = load_layout(str(EXAMPLE / "beam_optics.sim.toml"), example_map())
    import dataclasses

    lin = OpticsEngine(lay)
    xrt = OpticsEngine(dataclasses.replace(lay, backend="xrt"))
    v = {"XF:07IDA-OP{Mir:M1-Ax:P}Mtr_MON": 0.02}
    a, b = lin.compute(v), xrt.compute(v)
    assert a.nodes["fs1"].cen_x == pytest.approx(b.nodes["fs1"].cen_x, abs=0.03)
    assert a.transmission["m3"] == pytest.approx(b.transmission["m3"], abs=0.02)
    # xrt's toroid has aberrations; the thin lens doesn't
    assert b.nodes["es_chamber"].sig_x > a.nodes["es_chamber"].sig_x
    assert np.isfinite(b.nodes["es_chamber"].sig_y)


def att(s=12.0, node="b"):
    return {"name": "att", "node": node, "type": "attenuator", "s": s,
            "transmission": pv("A")}


def test_attenuator_matches_linear():
    els = [mirror(), att(), marker(s=15.0) | {"node": "c", "rays": True}]
    lin, xrt = both(els)
    for v in ({"A": 0.3}, {"A": 0.0}, {"A": 1.0}):
        rl, rx = lin.compute(v), xrt.compute(v)
        assert rl.transmission["b"] == pytest.approx(rx.transmission["b"])
        assert rl.nodes["c"].weight == pytest.approx(rx.nodes["c"].weight, abs=0.02)
        assert rx.rays["k"][4].sum() == pytest.approx(rx.nodes["c"].weight)


def test_attenuator_incremental():
    els = [mirror(), att(), marker(s=15.0) | {"node": "c"}]
    e = engine(els, "xrt", 2000)
    for v in ({}, {"A": 0.5}, {"A": 0.5, "P": 0.05}, {"A": 1.0, "P": 0.05}):
        inc = e.compute(v)
        fresh = engine(els, "xrt", 2000).compute(v)
        assert inc.nodes == fresh.nodes, v
        assert inc.transmission == fresh.transmission, v
