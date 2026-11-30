"""Synthetic reference spectra for the multimesh ladder."""

import csv

import numpy as np
import pytest

from nbs_sim.refspectra import LADDER, MATERIALS, main, spectrum, write_reference_set


def max_slope(material, lo, hi):
    e = np.arange(lo, hi, 0.01)
    y = spectrum(material, e)
    return e[np.argmax(np.gradient(y, e))]


def test_calibration_edges():
    # The values agents calibrate against (claude-pods KB energy-reference)
    assert abs(max_slope("C", 280, 290) - 284.3) < 0.2
    assert abs(max_slope("TiN", 395, 405) - 399.4) < 0.2
    assert abs(max_slope("CrFeCoNi", 525, 535) - 530.3) < 0.2


def test_hopg_is_sharper_than_c():
    e = np.arange(283, 295, 0.01)
    h, c = spectrum("HOPG", e), spectrum("C", e)
    assert e[np.argmax(h)] == pytest.approx(285.4, abs=0.1)
    assert h.max() > 1.5 * c.max()
    assert not np.allclose(h, c)


def test_hopg_sigma_exciton():
    e = np.arange(289, 294, 0.01)
    h = spectrum("HOPG", e)
    assert e[np.argmax(h)] == pytest.approx(291.6, abs=0.1)


def test_contamination_is_small():
    jump = spectrum("V", np.array([300.0]))[0] - spectrum("V", np.array([280.0]))[0]
    assert 0 < jump < 0.1


def test_metal_l_edges_present():
    # CrFeCoNi: each L3 edge raises the yield
    for e3 in (574.1, 706.8, 778.1, 852.7):
        lo = spectrum("CrFeCoNi", np.array([e3 - 3]))[0]
        hi = spectrum("CrFeCoNi", np.array([e3 + 3]))[0]
        assert hi > lo + 0.3, e3


def test_materials_cover_the_meshes():
    meshes = {name for _, name, _, _, kind in LADDER if kind == "mesh"}
    assert meshes == set(MATERIALS)


def test_write_reference_set(tmp_path):
    ref = write_reference_set(tmp_path)
    with open(ref) as f:
        rows = list(csv.DictReader(f))
    assert [r["name"] for r in rows][:3] == ["C", "HOPG", "CaF2"]
    trans = {r["name"]: float(r["transmission"]) for r in rows}
    assert trans["Phosphor"] == 0
    assert trans["Photodiode"] == 0
    assert trans["Blank"] == 1
    assert trans["TiN"] == pytest.approx(0.8)
    assert {r["name"]: r["spectrum"] for r in rows}["Blank"] == ""
    hopg = np.loadtxt(tmp_path / "spectra" / "HOPG.csv", delimiter=",", skiprows=1)
    assert hopg[0, 0] == pytest.approx(150.0)
    assert hopg[-1, 0] == pytest.approx(1000.0)


def test_cli(tmp_path):
    main([str(tmp_path / "refs")])
    assert (tmp_path / "refs" / "references.csv").exists()


@pytest.mark.parametrize("material,lo,hi,target", [
    ("C", 280, 290, 284.3), ("TiN", 395, 405, 399.4), ("CrFeCoNi", 525, 535, 530.3)])
@pytest.mark.parametrize("fwhm", [0.5, 1.0, 1.5])
def test_calibration_edges_hold_under_mono_broadening(material, lo, hi, target, fwhm):
    # The live mono resolution at 400 eV is ~1.4 eV FWHM: a white line too
    # close to the edge dragged TiN's max slope to 399.65 (live trial)
    from scipy.interpolate import UnivariateSpline

    from nbs_sim.samples import gaussian_average

    grid = np.arange(150, 1000, 0.05)
    spl = UnivariateSpline(grid, spectrum(material, grid), s=0, ext=3)
    e = np.arange(lo, hi, 0.02)
    y = np.array([gaussian_average(spl, x, fwhm) for x in e])
    assert abs(e[np.argmax(np.gradient(y, e))] - target) < 0.1
