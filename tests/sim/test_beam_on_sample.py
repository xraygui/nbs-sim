"""Rays from the optics landing on the sample bar (nbs_sim.beam_on_sample)."""

import math
import time
from pathlib import Path

import numpy as np
import pytest
from scipy.special import erf

from nbs_sim.beam_on_sample import BAR, BeamTarget, Rays, global_matrix, parse_beam_frame
from nbs_sim.samples import SampleMap

DATA = Path(__file__).parent / "data" / "bar_samples.csv"


@pytest.fixture(scope="module")
def smap():
    return SampleMap(str(DATA))


@pytest.fixture(scope="module")
def target(smap):
    return BeamTarget.from_sample_map(smap)


def motor_for(smap, sid, u=0.0, v=0.0, r=None):
    """Motor (x, y, z, r) putting point (u, v) of sample ``sid`` in the beam
    at normal incidence (or at ``r``)."""
    s = smap.samples[sid]
    if r is None:
        r = (s["grazing"] + 90) % 360
    g = global_matrix(s["frame"]) @ np.array([u, v, 0.0, 1.0])
    c, sn = math.cos(math.radians(r)), math.sin(math.radians(r))
    return (c * g[0] - sn * g[1], sn * g[0] + c * g[1], g[2], r)


def tiny():
    return Rays.gaussian(n=200, sig_x=1e-3, sig_y=1e-3)


@pytest.mark.parametrize("sid, u, v", [("A", 0, 0), ("A", 3, -4), ("B", -4, 2), ("C", 0, 0)])
def test_nominal_ray_agrees_with_locate(smap, target, sid, u, v):
    m = motor_for(smap, sid, u, v)
    assert smap.locate(*m)[0] == sid
    h = target.hits(tiny(), m)
    assert h.fractions == {sid: pytest.approx(1.0)}
    assert h.centroids[sid] == pytest.approx((u, v), abs=0.01)


def test_edge_scan_is_erf(smap, target):
    # sample A spans u in [-5, 5]; scan its edge at u = +5 with a 0.4 mm beam
    sig = 0.4
    rays = Rays.gaussian(n=20000, sig_x=sig, sig_y=sig, seed=3)
    for u in (4.0, 4.6, 5.0, 5.3, 6.0):
        frac = target.hits(rays, motor_for(smap, "A", u, 0)).fractions.get("A", 0)
        assert frac == pytest.approx(0.5 * (1 + erf((5 - u) / (math.sqrt(2) * sig))), abs=0.02)


def test_mixture_across_sample_boundary(smap, target):
    # A and B meet at v = 5 on A (v = -5 on B); a 1 mm beam centred there
    h = target.hits(Rays.gaussian(n=20000, sig_x=1.0, sig_y=1.0, seed=4),
                    motor_for(smap, "A", 0, 5))
    assert h.fractions["A"] == pytest.approx(0.5, abs=0.03)
    assert h.fractions["B"] == pytest.approx(0.5, abs=0.03)
    assert h.miss == pytest.approx(0.0, abs=1e-9)


def test_bar_around_a_sample(smap, target):
    # off the sample's side edge but still on the face: bare bar
    h = target.hits(tiny(), motor_for(smap, "A", -6.5, 0))
    assert h.fractions == {BAR: pytest.approx(1.0)}


def test_beam_past_the_bar_misses(smap, target):
    # beyond the face's far edge (u = 7.25 - 12.25 ... ): the face is 24.5 wide
    # and A's centre sits at u = 12.25 on it, so u = 13 from A's centre is off
    h = target.hits(tiny(), motor_for(smap, "A", 13.0, 0))
    assert h.miss == pytest.approx(1.0)
    assert h.hit == pytest.approx(0.0)


def test_back_facing_sample_is_not_hit(smap, target):
    s = smap.samples["A"]
    m = motor_for(smap, "A", 0, 0, r=(s["grazing"] + 270) % 360)
    assert smap.locate(*m) is None
    assert "A" not in target.hits(tiny(), m).fractions


def test_spot_grows_away_from_focus(smap, target):
    rays = Rays.gaussian(n=8000, sig_x=0.01, sig_y=0.01, div_x=5.0, div_y=5.0, seed=5)
    m0 = motor_for(smap, "A", 0, 0)
    spreads = []
    for dy in (0.0, 1.0, 2.0):  # move the sample along the beam (motor y)
        m = (m0[0], m0[1] + dy, m0[2], m0[3])
        which, sxy = target.trace(rays, m)
        on = which == 1 + target.ids.index("A")
        spreads.append(float(np.std(sxy[on, 1])))
    assert spreads[0] < spreads[1] < spreads[2]
    # 5 mrad divergence over 2 mm adds 10 um in quadrature to the 10 um waist
    assert spreads[2] == pytest.approx(math.hypot(0.01, 5e-3 * 2.0), rel=0.1)


def test_beam_frame_offsets_move_the_hit(smap):
    m = motor_for(smap, "A", 0, 0)
    up = Rays.gaussian(n=200, sig_x=1e-3, sig_y=1e-3, cen_y=1.0)  # beam 1 mm up
    out = Rays.gaussian(n=200, sig_x=1e-3, sig_y=1e-3, cen_x=1.0)  # 1 mm outboard
    t = BeamTarget.from_sample_map(smap, beam_frame={"x": "+x", "y": "-z"})
    du = np.subtract(t.hits(up, m).centroids["A"], (0, 0))
    dx = np.subtract(t.hits(out, m).centroids["A"], (0, 0))
    # each moves the spot 1 mm on the sample, along different sample axes
    assert np.linalg.norm(du) == pytest.approx(1.0, abs=0.01)
    assert np.linalg.norm(dx) == pytest.approx(1.0, abs=0.01)
    assert abs(np.dot(du, dx)) < 1e-3
    flipped = BeamTarget.from_sample_map(smap, beam_frame={"x": "-x", "y": "-z"})
    assert np.subtract(flipped.hits(out, m).centroids["A"], (0, 0)) == pytest.approx(-dx, abs=0.01)


def test_parse_beam_frame():
    assert parse_beam_frame({"x": "+x", "y": "-z"}) == ((0, 1.0), (2, -1.0))
    with pytest.raises(ValueError):
        parse_beam_frame({"x": "y", "y": "z"})
    with pytest.raises(ValueError):
        parse_beam_frame({"x": "z", "y": "-z"})


def test_misaligned_bar_agrees_with_locate():
    mis = {"x": 0.7, "angle": 1.5, "tilt_x": 0.3}
    smap = SampleMap(str(DATA), misalignment=mis)
    target = BeamTarget.from_sample_map(smap)
    ideal = SampleMap(str(DATA))
    for u, v in ((0, 0), (2, 3)):
        x, y, z, r = motor_for(ideal, "A", u, v)
        # move along the beam until locate finds the misaligned surface
        found = None
        for dy in np.linspace(-2, 2, 401):
            loc = smap.locate(x, y + dy, z, r)
            if loc is not None and (found is None or abs(dy) < abs(found[0])):
                found = (dy, loc)
        assert found is not None
        dy, loc = found
        h = target.hits(tiny(), (x, y + dy, z, r))
        assert h.dominant_sample() == loc[0]
        assert h.centroids[loc[0]] == pytest.approx(loc[1:], abs=0.05)


def test_speed(smap, target):
    rays = Rays.gaussian(n=4000, sig_x=0.5, sig_y=0.5)
    m = motor_for(smap, "A", 0, 0)
    target.hits(rays, m)
    t0 = time.perf_counter()
    for _ in range(20):
        target.hits(rays, m)
    assert (time.perf_counter() - t0) / 20 < 0.02
