"""nbs-sim-optics-score: the live beam against the perfectly aligned one."""

import warnings

import pytest
from optics_helpers import engine, layout, pv

from nbs_sim.optics.engine import misalign_key
from nbs_sim.optics.score import score

MIRROR = {"name": "m", "node": "a", "type": "mirror", "s": 10.0, "theta_mrad": 26.0,
          "pitch": pv("P"), "translation": pv("T"), "roll": pv("R")}
ATT = {"name": "att", "node": "b", "type": "attenuator", "s": 12.0, "transmission": pv("A")}
APERTURE = {"name": "ap", "node": "b", "type": "aperture", "s": 13.0,
            "half_x_mm": 3.0, "half_y_mm": 3.0}
SAMPLE = {"name": "k", "node": "c", "type": "marker", "s": 15.0}
ELEMENTS = [MIRROR, ATT, APERTURE, SAMPLE]


def off(**axes):
    return {misalign_key("m", a): v for a, v in axes.items()}


def run(values, offsets):
    lay = layout(ELEMENTS)
    return score(lay, values, offsets, engine=engine(ELEMENTS))


def test_motor_at_the_offset_scores_perfect():
    r = run({"P": 0.05, "T": -0.2, "R": 0.3, "A": 0.3},
            off(pitch=0.05, translation=-0.2, roll=0.3))
    assert r["beam_at_sample"] is True and r["at"] == "c"
    assert r["flux_ratio"] == 1.0
    assert r["centre_mm"] == [0.0, 0.0]
    assert r["size_ratio"] == [1.0, 1.0]
    assert r["motor_minus_offset"]["m"] == pytest.approx(
        {"pitch": 0.0, "translation": 0.0, "roll": 0.0}, abs=1e-12)
    assert r["held"] == {"att": 0.3}


def test_misaligned_centre_matches_the_engine():
    e = engine(ELEMENTS)
    shifted = e.compute({"P": -0.05, "A": 1.0}).nodes["c"]
    aligned = e.compute({"A": 1.0}).nodes["c"]
    r = run({"P": 0.0, "A": 1.0}, off(pitch=0.05))
    assert r["centre_mm"][0] == pytest.approx(shifted.cen_x - aligned.cen_x, abs=1e-12)
    assert r["motor_minus_offset"]["m"]["pitch"] == pytest.approx(-0.05)
    assert r["offsets"] == {"m": {"pitch": 0.05}}


def test_no_beam_at_sample():
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        r = run({"P": 0.0}, off(pitch=5.0))  # 50 mm off at the aperture
    assert r["beam_at_sample"] is False
    assert r["flux_ratio"] == 0.0
    assert r["centre_mm"] is None and r["size_ratio"] is None


def test_attenuator_does_not_change_the_score():
    a = run({"A": 0.05}, off(pitch=0.02))
    b = run({"A": 1.0}, off(pitch=0.02))
    assert a["flux_ratio"] == b["flux_ratio"] and a["centre_mm"] == b["centre_mm"]
