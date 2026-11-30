"""The ray-traced multimesh ladder and the ref detector it feeds."""

import asyncio
import json

import numpy as np
import pytest

from nbs_sim.beam_on_sample import Rays
from nbs_sim.beamline import Beamline
from nbs_sim.devices.detectors import GenericDetector
from nbs_sim.devices.manipulator import MultiMesh, RayMultiMesh
from nbs_sim.refspectra import write_reference_set
from nbs_sim.sdk import FixedBeam

EMPTY = {"devices": {}, "groups": {}, "roles": {}}


@pytest.fixture(scope="module")
def refdir(tmp_path_factory):
    d = tmp_path_factory.mktemp("refs")
    write_reference_set(d)
    return d


def make(refdir, motor=56.2, rays=True):
    mm = RayMultiMesh("T:", reference_file="references.csv", beam_rays="T:Rays")
    mm.load_reference(str(refdir))
    bl = Beamline(config=EMPTY, prefix="SIM:")
    bl.reference_sampleholder = mm
    mm.x.true_position = lambda: motor
    if rays:
        r = Rays.gaussian(n=20000, sig_x=0.3, sig_y=0.3, seed=5)
        r.seq = 1
        mm._rays = r
    return bl, mm


def max_slope(f, lo, hi):
    e = np.arange(lo, hi, 0.02)
    y = np.array([f(x) for x in e])
    return e[np.argmax(np.gradient(y, e))]


def test_multimesh_class_unchanged():
    # The ucal profile's sim MultiMesh: a plain motor, nothing else
    assert sorted(MultiMesh("T:").pvdb) == ["T:MMesh}Mtr"]


def test_ref_reads_tin_n_edge(refdir):
    bl, mm = make(refdir, 56.2)
    assert abs(max_slope(lambda e: bl.reference_yield(e, 0), 395, 405) - 399.4) < 0.2


def test_ref_photodiode_flat_and_blank_zero(refdir):
    bl, _ = make(refdir, 151.0)
    assert bl.reference_yield(400.0, 0) == pytest.approx(1.0, rel=1e-3)
    assert bl.reference_yield(700.0, 0) == pytest.approx(1.0, rel=1e-3)
    bl, _ = make(refdir, 133.5)
    assert bl.reference_yield(400.0, 0) == 0.0


def test_pencil_beam_without_rays(refdir):
    bl, mm = make(refdir, 18.0, rays=False)  # on C, before any bundle arrives
    h = mm.ladder_hits()
    assert h.fractions == {"0": 1.0}
    assert h.transmission == pytest.approx(0.8)


def test_hits_cached_per_position_and_bundle(refdir):
    _, mm = make(refdir, 56.2)
    assert mm.ladder_hits() is mm.ladder_hits()


def test_transmission_and_fractions_json(refdir):
    _, mm = make(refdir, 5.0)
    asyncio.run(mm.update_beam_pvs())
    assert mm.transmission.value == pytest.approx(0.0)
    assert json.loads(bytes(mm.fractions.value).decode() if not isinstance(mm.fractions.value, str) else mm.fractions.value) == {"Phosphor": pytest.approx(1.0, abs=1e-3)}
    assert mm.sample_id.value == "Phosphor"
    assert mm.phosphor_count.value > 19000
    flat = np.asarray(mm.phosphor_rays.value)
    assert len(flat) == 5 * mm.phosphor_count.value

    mm.x.true_position = lambda: 56.2
    asyncio.run(mm.update_beam_pvs())
    assert mm.transmission.value == pytest.approx(0.8)
    assert mm.sample_id.value == "TiN"
    assert mm.phosphor_count.value == 0


def test_no_reference_holder_keeps_all_ref():
    bl = Beamline(config=EMPTY, prefix="SIM:")
    assert bl.reference_yield(300.0, 0) is None


def ref_detector(bl):
    det = GenericDetector("T:ref:", kind="ref", parent=bl)
    det._beam_source = FixedBeam(flux=1.0, energy=420.0)
    return det


def test_ref_detector_uses_the_ladder(refdir):
    bl, mm = make(refdir, 133.5)  # blank: no reference signal
    det = ref_detector(bl)
    assert det.kind_signal() == 0.0
    mm.x.true_position = lambda: 56.2
    assert det.kind_signal() > 0.0


def test_ref_detector_without_ladder_unchanged():
    bl = Beamline(config=EMPTY, prefix="SIM:")
    det = ref_detector(bl)
    assert det.kind_signal() == pytest.approx(float(bl.refspl(420.0)))


def test_initial_position_and_limits(refdir):
    # Starting at 0 would put half the beam on the frame (review I4)
    mm = RayMultiMesh("T:", reference_file="references.csv", initial_position=133.5)
    assert mm.x.initial_value == 133.5
    assert mm.x.defaults["user_limits"] == (0.0, 160.0)
