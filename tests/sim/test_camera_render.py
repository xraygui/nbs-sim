"""Camera frames rendered from ray bundles."""

import numpy as np
import pytest

from nbs_sim.beam_on_sample import Rays
from nbs_sim.camera.render import CameraSpec, render


def spec(**kw):
    base = dict(name="t", cam_prefix="T:cam1:", image_pv="T:Image", rays_pv="T:Rays",
                shot_noise=False, read_noise=0.0, blur_mm=0.0)
    base.update(kw)
    return CameraSpec(**base)


def beam(cx=0.0, cy=0.0, sig=0.1):
    return Rays.gaussian(n=20000, sig_x=sig, sig_y=sig, cen_x=cx, cen_y=cy, seed=2)


def centroid(img, dark):
    s = img.astype(float) - dark
    s[s < 0] = 0
    rows, cols = np.indices(s.shape)
    return (s * cols).sum() / s.sum(), (s * rows).sum() / s.sum()


def test_frame_shape_and_dtype():
    img = render(beam(), spec(), 0.1)
    assert img.shape == (480, 640)
    assert img.dtype == np.uint16


def test_centroid_follows_offset():
    s = spec()
    col, row = centroid(render(beam(cx=0.5), s, 0.1), s.dark)
    assert col == pytest.approx(319.5 + 50, abs=0.5)  # 0.5 mm / 0.01 mm per px
    assert row == pytest.approx(239.5, abs=0.5)


def test_beam_up_is_image_up():
    s = spec()
    _, row = centroid(render(beam(cy=0.5), s, 0.1), s.dark)
    assert row == pytest.approx(239.5 - 50, abs=0.5)


def test_exposure_scales_counts():
    s = spec(counts_per_unit=1e7)
    a = render(beam(), s, 0.1).astype(float).sum() - s.dark * 640 * 480
    b = render(beam(), s, 0.2).astype(float).sum() - s.dark * 640 * 480
    assert b == pytest.approx(2 * a, rel=0.01)


def test_scale_multiplies_counts():
    s = spec(counts_per_unit=1e7)
    a = render(beam(), s, 0.1).astype(float).sum() - s.dark * 640 * 480
    b = render(beam(), s, 0.1, scale=0.5).astype(float).sum() - s.dark * 640 * 480
    assert b == pytest.approx(0.5 * a, rel=0.01)


def test_saturation_clips():
    img = render(beam(sig=0.01), spec(counts_per_unit=1e9), 1.0)
    assert img.max() == 65535


def test_none_rays_dark_frame():
    s = spec()
    img = render(None, s, 0.1)
    assert np.all(img == int(s.dark))


def test_flip_x():
    s = spec(flip_x=True)
    col, _ = centroid(render(beam(cx=0.5), s, 0.1), s.dark)
    assert col == pytest.approx(319.5 - 50, abs=0.5)


def test_centre_mm_shifts_the_view():
    s = spec(centre_mm=(0.5, 0.0))
    col, _ = centroid(render(beam(cx=0.5), s, 0.1), s.dark)
    assert col == pytest.approx(319.5, abs=0.5)


def test_blur_widens_the_spot():
    sharp = render(beam(sig=0.02), spec(counts_per_unit=1e5), 0.1).astype(float)
    blurred = render(beam(sig=0.02), spec(counts_per_unit=1e5, blur_mm=0.05), 0.1).astype(float)
    assert blurred.max() < sharp.max()


def test_noise_is_seeded():
    s = spec(shot_noise=True, read_noise=3.0)
    a = render(beam(), s, 0.1, rng=np.random.default_rng(1))
    b = render(beam(), s, 0.1, rng=np.random.default_rng(1))
    assert np.array_equal(a, b)
    assert a.std() > 0
