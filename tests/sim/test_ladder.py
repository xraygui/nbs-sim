"""The multimesh ladder as a target for the optics ray bundle."""

import numpy as np
import pytest

from nbs_sim.beam_on_sample import Rays
from nbs_sim.ladder import Ladder
from nbs_sim.refspectra import write_reference_set


@pytest.fixture(scope="module")
def ladder(tmp_path_factory):
    return Ladder.from_csv(str(write_reference_set(tmp_path_factory.mktemp("refs"))))


@pytest.fixture(scope="module")
def beam():
    return Rays.gaussian(n=20000, sig_x=0.3, sig_y=0.3, seed=3)


def test_centre_of_mesh(ladder, beam):  # TiN ("3") spans 54.2-58.2
    h = ladder.hits(beam, 56.2)
    assert h.fractions == {"3": pytest.approx(1.0)}
    assert h.transmission == pytest.approx(0.8)
    assert h.dominant() == "3"
    assert h.phosphor is None


def test_phosphor_blocks_and_reports_rays(ladder, beam):
    h = ladder.hits(beam, 5.0)
    assert h.transmission == pytest.approx(0.0)
    assert h.phosphor.total == pytest.approx(1.0, rel=0.02)
    assert abs(np.average(h.phosphor.y, weights=h.phosphor.w)) < 0.05


def test_phosphor_rays_are_centred_on_the_phosphor(ladder, beam):
    # motor 5.5: the beam sits 0.5 mm above the phosphor centre (u = 5.5)
    h = ladder.hits(beam, 5.5)
    assert np.average(h.phosphor.y, weights=h.phosphor.w) == pytest.approx(0.5, abs=0.05)


def test_off_the_ladder(ladder, beam):
    h = ladder.hits(beam, 300.0)
    assert h.transmission == pytest.approx(1.0)
    assert h.fractions == {}


def test_frame_blocks(ladder, beam):
    h = ladder.hits(beam, 45.0)  # between CaF2 and TiN, on the plate
    assert h.transmission == pytest.approx(0.0)
    assert h.fractions == {}


def test_partial_mesh_partial_frame(ladder, beam):
    # beam centred on the C hole's upper edge (u = 20): half through the mesh
    h = ladder.hits(beam, 20.0)
    assert h.fractions["0"] == pytest.approx(0.5, abs=0.03)
    assert h.transmission == pytest.approx(0.4, abs=0.03)


def test_transmission_is_smooth_across_an_edge(ladder, beam):
    t = [ladder.hits(beam, m).transmission for m in np.arange(19.0, 21.01, 0.1)]
    assert np.all(np.diff(t) <= 1e-9)
    assert max(abs(np.diff(t))) < 0.15


def test_yield_mixture_and_photodiode(ladder):
    assert ladder.yield_({"8": 1.0}, 500.0, 0) == pytest.approx(1.0)
    assert ladder.yield_({"7": 1.0}, 500.0, 0) == 0.0
    tin = ladder.yield_({"3": 1.0}, 420.0, 0)
    assert ladder.yield_({"3": 0.5}, 420.0, 0) == pytest.approx(0.5 * tin)


def test_yield_follows_the_spectrum(ladder):
    e = np.arange(395, 405, 0.02)
    y = np.array([ladder.yield_({"3": 1.0}, x, 0) for x in e])
    assert abs(e[np.argmax(np.gradient(y, e))] - 399.4) < 0.2


def test_position_name(ladder):
    assert ladder.position_name("6") == "CrFeCoNi"


def test_phosphor_rays_keep_source_weights(ladder):
    # Weights are fractions of the source, as the optics IOC publishes them, so
    # upstream losses dim the phosphor camera (review I6)
    half = Rays.gaussian(n=20000, sig_x=0.3, sig_y=0.3, seed=3)
    half.w = half.w * 0.5
    h = ladder.hits(half, 5.0)
    assert h.phosphor.total == pytest.approx(0.5, rel=0.02)
    assert h.fractions["9"] == pytest.approx(1.0, rel=0.02)
