"""The sim manipulator with the optics' ray bundle: mixtures, bar, misses."""

import math

import numpy as np
import pytest
from test_beam_on_sample import DATA, motor_for

from nbs_sim.beam_on_sample import BAR, Rays
from nbs_sim.beamline import Beamline
from nbs_sim.devices.manipulator import Manipulator

EMPTY = {"devices": {}, "groups": {}, "roles": {}}
E = 300.0  # fixture spectra: A = 2, B = 5, bar = 7, flat


def make(bar=True):
    manip = Manipulator("T:", sample_file=str(DATA), beam_rays="T:Rays",
                        bar_spectrum="spectra/bar.csv" if bar else None)
    manip.load_sample_map(str(DATA.parent))
    bl = Beamline(config=EMPTY, prefix="SIM:")
    bl.primary_manipulator = manip
    return bl, manip


def place(manip, sid, u=0.0, v=0.0, r=None):
    m = motor_for(manip.sample_map, sid, u, v, r)
    manip.motor_position = lambda: m
    return m


def beam(sig=0.3, n=20000, seed=7):
    r = Rays.gaussian(n=n, sig_x=sig, sig_y=sig, seed=seed)
    r.seq = seed
    return r


def test_without_rays_behaves_as_before():
    bl, manip = make()
    place(manip, "A")
    assert manip.beam_hits() is None
    assert manip.current_sample() == "A"
    assert bl.sample_yield(E, fwhm=0) == pytest.approx(2.0)


def test_on_one_sample():
    bl, manip = make()
    place(manip, "A")
    manip._rays = beam()
    assert manip.current_sample() == "A"
    assert bl.sample_yield(E, fwhm=0) == pytest.approx(2.0, rel=1e-3)
    assert bl.distance_func(transmission=True) == pytest.approx(0.0)
    assert bl.distance_func() == pytest.approx(1.0)


def test_mixture_at_the_boundary():
    bl, manip = make()
    place(manip, "A", 0, 5)  # A meets B at v = 5
    manip._rays = beam(sig=1.0)
    f = manip.beam_hits().fractions
    assert f["A"] == pytest.approx(0.5, abs=0.03)
    assert bl.sample_yield(E, fwhm=0) == pytest.approx(0.5 * 2 + 0.5 * 5, abs=0.1)


def test_bar_spectrum_and_default():
    bl, manip = make()
    place(manip, "A", -6.5, 0)  # on the bare bar beside A
    manip._rays = beam(sig=0.2)
    assert manip.beam_hits().fractions == {BAR: pytest.approx(1.0)}
    assert bl.sample_yield(E, fwhm=0) == pytest.approx(7.0)
    bl2, manip2 = make(bar=False)  # no bar_spectrum: the beamline's yspl
    place(manip2, "A", -6.5, 0)
    manip2._rays = beam(sig=0.2)
    assert bl2.sample_yield(E, fwhm=0) == pytest.approx(float(bl2.yspl(E)))


def test_edge_of_the_bar_splits_bar_and_miss():
    bl, manip = make()
    place(manip, "A", 12.25, 0)  # the face's far edge, 12.25 mm from A's centre
    manip._rays = beam(sig=0.5)
    h = manip.beam_hits()
    assert h.miss == pytest.approx(0.5, abs=0.03)
    assert bl.distance_func(transmission=True) == pytest.approx(h.miss)
    assert bl.sample_yield(E, fwhm=0) == pytest.approx(7.0 * h.hit, rel=1e-3)


def test_hits_follow_motor_moves_and_new_rays():
    bl, manip = make()
    place(manip, "A")
    manip._rays = beam()
    assert manip.current_sample() == "A"
    place(manip, "B")
    assert manip.current_sample() == "B"  # cache keyed on motor position
    shifted = Rays.gaussian(n=2000, sig_x=0.1, sig_y=0.1, cen_y=-8.0)
    shifted.seq = 99  # a new bundle from the optics, beam moved 8 mm down
    manip._rays = shifted
    assert manip.current_sample() != "B" or manip.beam_hits().fractions["B"] < 1


def test_charging_uses_each_samples_hit_centroid(tmp_path):
    csv = DATA.read_text().replace("A, sample_a, 1, 7.25, 15, 17.25, 25, spectra/A.csv, 1.0, 1, 0",
                                   "A, sample_a, 1, 7.25, 15, 17.25, 25, spectra/A.csv, 1.0, 1, 1")
    (tmp_path / "spectra").mkdir()
    for f in ("A.csv", "B.csv", "bar.csv"):
        (tmp_path / "spectra" / f).write_text((DATA.parent / "spectra" / f).read_text())
    path = tmp_path / "s.csv"
    path.write_text(csv)
    manip = Manipulator("T:", sample_file=str(path), beam_rays="T:Rays",
                        charging={"first_amplitude": 2.0, "first_tau": 1e-6})
    manip.load_sample_map(str(tmp_path))
    bl = Beamline(config=EMPTY, prefix="SIM:")
    bl.primary_manipulator = manip
    place(manip, "A")
    manip._rays = beam()
    first = bl.sample_yield(E, fwhm=0)
    assert first > 2.0  # the charging baseline adds to A's yield
