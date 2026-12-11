import numpy as np
from scipy.interpolate import UnivariateSpline

from nbs_sim.devices.slits import ExitSlit
from nbs_sim.samples import gaussian_average


def make_slit(gap):
    slit = ExitSlit("TEST:eslit:", dispersion=0.002, ref_energy=285.0, floor=0.02, saturation_gap=200.0)
    slit.gap = lambda: gap
    return slit


def test_resolution_scales_with_gap_and_energy_squared():
    assert np.isclose(make_slit(50).resolution(285.0), np.hypot(0.1, 0.02))
    assert np.isclose(make_slit(100).resolution(285.0), np.hypot(0.2, 0.02))
    assert np.isclose(make_slit(50).resolution(570.0), np.hypot(0.4, 0.02))
    assert np.isclose(make_slit(0).resolution(285.0), 0.02)


def test_transmission_saturates():
    assert make_slit(100)._transmission() == 0.5
    assert make_slit(400)._transmission() == 1.0


def test_gaussian_average_broadens_a_peak():
    x = np.linspace(280, 290, 2001)
    peak = UnivariateSpline(x, np.exp(-0.5 * ((x - 285) / 0.05) ** 2), s=0, ext=3)
    sharp = gaussian_average(peak, 285.0, 0.0)
    broad = gaussian_average(peak, 285.0, 0.5)
    assert np.isclose(sharp, 1.0, atol=1e-3)
    # A 0.5 eV FWHM Gaussian on a 0.118 eV FWHM peak keeps about a fifth of its height
    assert 0.15 < broad < 0.3


# Per-grating resolution (NEXAFS slit C, fitted to the 2025 HOPG exciton at
# 291.6 eV): dE = dispersion[grating] * hypot(gap, image) * (E / ref)^2
GRATINGS = {"1200l/mm": {"dispersion": 8.1}, "250l/mm": {"dispersion": 14.7}}


class _Value:
    def __init__(self, value):
        self.value = value


class _Beamline:
    """Stands in for the sim beamline: energy.mono.gratingx.readback"""

    def __init__(self, grating):
        self.energy = type("E", (), {})()
        self.energy.mono = type("M", (), {})()
        self.energy.mono.gratingx = type("G", (), {})()
        self.energy.mono.gratingx.readback = _Value(grating)


def make_grating_slit(position, grating):
    slit = ExitSlit(
        "TEST:eslit:", ref_energy=291.6, image=0.035, gratings=GRATINGS,
        gap_scale=-0.5, saturation_gap=0.1,
    )
    slit._beamline = _Beamline(grating)
    slit.true_position = lambda: position
    return slit


def test_gap_scale_maps_the_motor_to_the_gap():
    # Real slit C: the motor reads -2 x gap
    slit = make_grating_slit(-0.05, "1200l/mm")
    assert np.isclose(slit.gap(), 0.025)
    assert np.isclose(make_grating_slit(0.05, "1200l/mm").gap(), 0.0)
    assert np.isclose(slit._transmission(), 0.25)


def test_resolution_follows_the_grating():
    # Reference beam FWHM at 291.6 eV: 1200 0.31 eV at 0.015 mm, 0.35 at
    # 0.025 mm; 250 0.53-0.54 eV at 0.010 mm
    assert np.isclose(make_grating_slit(-0.03, "1200l/mm").resolution(291.6), 0.31, atol=0.01)
    assert np.isclose(make_grating_slit(-0.05, "1200l/mm").resolution(291.6), 0.35, atol=0.01)
    assert np.isclose(make_grating_slit(-0.02, "250l/mm").resolution(291.6), 0.535, atol=0.01)


def test_grating_resolution_scales_with_energy_squared():
    slit = make_grating_slit(-0.05, "1200l/mm")
    assert np.isclose(slit.resolution(583.2), 4 * slit.resolution(291.6))


def test_unknown_grating_falls_back_to_dispersion_and_floor():
    slit = ExitSlit("TEST:eslit:", dispersion=2.0, ref_energy=285.0, floor=0.02,
                    gratings=GRATINGS, image=0.035)
    slit._beamline = _Beamline("THREE")
    slit.true_position = lambda: 0.05
    assert np.isclose(slit.resolution(285.0), np.hypot(0.1, 0.02))
    no_beamline = ExitSlit("TEST:eslit:", dispersion=2.0, ref_energy=285.0, floor=0.02,
                           gratings=GRATINGS, image=0.035)
    no_beamline.true_position = lambda: 0.05
    assert np.isclose(no_beamline.resolution(285.0), np.hypot(0.1, 0.02))
