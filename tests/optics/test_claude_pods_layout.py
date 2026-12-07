"""claude-pods' optics layout (beside this checkout): misalign caps and
steering. Skipped without a claude-pods checkout next to nbs-sim."""

import dataclasses
import itertools
from pathlib import Path

import pytest

from nbs_sim.beam_map.mapfile import load_map
from nbs_sim.optics.engine import OpticsEngine, misalign_key
from nbs_sim.optics.layout import load_layout

PODS = Path(__file__).parents[2].parent / "claude-pods" / "startup"
pytestmark = pytest.mark.skipif(not (PODS / "beam_optics.sim.toml").exists(),
                                reason="no claude-pods checkout beside nbs-sim")
FS1_HALF = (12.8, 9.6)  # fs1_cam field of view, mm


def engine():
    lay = load_layout(str(PODS / "beam_optics.sim.toml"), load_map(str(PODS / "beam_map.toml")))
    return lay, OpticsEngine(dataclasses.replace(lay, backend="linear", worker="inline"))


def test_m1_caps_keep_the_beam_on_fs1():
    lay, e = engine()
    caps = {el.name: el.misalign_cap for el in lay.elements}["m1"]
    assert set(caps) == {"pitch", "translation", "roll"}
    for signs in itertools.product((-1, 1), repeat=3):
        offs = {misalign_key("m1", a): s * caps[a] for a, s in zip(sorted(caps), signs)}
        m = e.compute(offs).elements["fs1"]
        assert abs(m.cen_x) < FS1_HALF[0] and abs(m.cen_y) < FS1_HALF[1], (offs, m)


def test_m3_steers_vertically_and_m1_horizontally():
    lay, e = engine()
    base = e.compute({}).nodes["es_chamber"]
    m3 = e.compute({misalign_key("m3", "pitch"): 0.1}).nodes["es_chamber"]
    m1 = e.compute({misalign_key("m1", "pitch"): 0.02}).nodes["es_chamber"]
    assert abs(m3.cen_y - base.cen_y) > 0.5 and abs(m3.cen_x - base.cen_x) < 1e-6
    assert abs(m1.cen_x - base.cen_x) > 0.3 and abs(m1.cen_y - base.cen_y) < 1e-6
