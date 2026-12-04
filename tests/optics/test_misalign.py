"""Mirror misalignment offsets in the engine, and misalign_cap in the layout."""

import pytest
from optics_helpers import engine, layout, pv

from nbs_sim.optics.engine import misalign_key
from nbs_sim.optics.layout import LayoutError


def mirror(**kw):
    m = {"name": "m", "node": "a", "type": "mirror", "s": 10.0, "theta_mrad": 26.0,
         "pitch": pv("P"), "translation": pv("T"), "roll": pv("R")}
    m.update(kw)
    return m


def marker(s=15.0):
    return {"name": "k", "node": "b", "type": "marker", "s": s, "rays": True}


def off(**axes):
    return {misalign_key("m", a): v for a, v in axes.items()}


@pytest.mark.parametrize("values", [{}, {"P": 0.1, "T": 0.3, "R": 0.5}])
def test_offsets_absent_bit_identical(values):
    e = engine([mirror(), marker()])
    a = e.compute(values)
    b = engine([mirror(), marker()]).compute({**values, **off(pitch=0.0, translation=0.0, roll=0.0)})
    assert a.nodes == b.nodes and a.transmission == b.transmission
    assert (a.rays["k"] == b.rays["k"]).all()


@pytest.mark.parametrize("axis, pvname", [("pitch", "P"), ("translation", "T"), ("roll", "R")])
def test_offset_equals_moving_the_motor(axis, pvname):
    """An offset o with the motor at 0 is the motor at -o without one; the
    motor at o with the offset is perfectly aligned."""
    e = engine([mirror(), marker()])
    assert e.compute(off(**{axis: 0.2})).nodes == e.compute({pvname: -0.2}).nodes
    assert e.compute({pvname: 0.2, **off(**{axis: 0.2})}).nodes == e.compute({}).nodes


def test_optimum_at_nominal_plus_offset_with_scale_sign():
    m = mirror(pitch={"pv": "P", "nominal": 0.3, "scale": 2.0, "sign": -1})
    e = engine([m, marker()])
    aligned = e.compute({"P": 0.3}).nodes
    assert e.compute({"P": 0.3 + 0.05, **off(pitch=0.05)}).nodes["b"].cen_x == pytest.approx(
        aligned["b"].cen_x, abs=1e-12)
    assert e.compute({"P": 0.3, **off(pitch=0.05)}).nodes["b"].cen_x != pytest.approx(
        aligned["b"].cen_x, abs=1e-6)


def test_offset_shifts_default():
    """A disconnected motor reads its default; the offset still applies."""
    m = mirror(pitch={"pv": "P", "default": 0.1})
    e = engine([m, marker()])
    assert e.compute(off(pitch=0.1)).nodes == e.compute({"P": 0.0}).nodes


def test_misalign_cap_parse():
    lay = layout([mirror(misalign_cap={"pitch": 0.5, "roll": 1}), marker()])
    m = lay.elements[0]
    assert m.misalign_cap == {"pitch": 0.5, "roll": 1.0}
    assert lay.misalign_axes() == {"m": ("pitch", "translation", "roll")}
    no_roll = layout([mirror(roll=None) if False else
                      {k: v for k, v in mirror().items() if k != "roll"}, marker()])
    assert no_roll.misalign_axes() == {"m": ("pitch", "translation")}


@pytest.mark.parametrize("elements, msg", [
    ([mirror(misalign_cap={"yaw": 1})], "misalign_cap"),
    ([mirror(misalign_cap={"pitch": 0})], "positive"),
    ([{k: v for k, v in mirror(misalign_cap={"roll": 1}).items() if k != "roll"}], "no roll input"),
    ([{"name": "k", "node": "a", "type": "marker", "s": 1, "misalign_cap": {"pitch": 1}}], "unknown key"),
])
def test_misalign_cap_invalid(elements, msg):
    with pytest.raises(LayoutError, match=msg):
        layout(elements)
