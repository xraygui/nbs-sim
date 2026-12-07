"""Plan Step D's done-when: an M3 pitch change moves the manipulator's
edge-scan centre by the amount the optics predicts (optics rays ->
beam_on_sample), on the claude example layout."""

import dataclasses
import importlib.util
from pathlib import Path

import numpy as np
import pytest
from test_beam_on_sample import DATA, motor_for

from nbs_sim.beam_map.mapfile import load_map
from nbs_sim.beam_on_sample import BeamTarget, Rays
from nbs_sim.optics.engine import OpticsEngine
from nbs_sim.optics.layout import load_layout
from nbs_sim.samples import SampleMap

EXAMPLE = Path(__file__).parents[2] / "examples" / "claude-optics"
M3P = "XF:07ID1-OP{Mir:M3ABC-Ax:P}Mtr_MON"


def rays_for(engine, values):
    a = engine.compute(values).rays["sample"]
    return Rays(a[0], a[1], a[2], a[3], a[4])


def edge_centre(target, smap, rays, axis):
    """Half-height point of a scan across sample A's +edge (at 5 mm from its
    centre) along sample axis ``axis`` (0: u, 1: v)."""
    pos = np.linspace(4.0, 6.0, 81)
    frac = []
    for p in pos:
        uv = (p, 0.0) if axis == 0 else (0.0, p)
        frac.append(target.hits(rays, motor_for(smap, "A", *uv)).fractions.get("A", 0.0))
    frac = np.array(frac)
    return float(np.interp(0.5, frac[::-1], pos[::-1]))  # falling edge


BACKENDS = ["linear"] + (["xrt"] if importlib.util.find_spec("xrt") else [])


@pytest.mark.parametrize("backend", BACKENDS)
def test_m3_pitch_moves_the_edge_scan(backend):
    layout = load_layout(str(EXAMPLE / "beam_optics.sim.toml"),
                         load_map(str(EXAMPLE / "beam_map.toml")))
    engine = OpticsEngine(dataclasses.replace(layout, backend=backend))
    smap = SampleMap(str(DATA))
    target = BeamTarget.from_sample_map(smap)
    r0 = rays_for(engine, {})
    r1 = rays_for(engine, {M3P: 0.05})
    shift = float(np.average(r1.x, weights=r1.w) - np.average(r0.x, weights=r0.w))
    assert shift == pytest.approx(0.5, abs=0.03)  # 2 x 0.05 mrad x 5 m
    # beam x (outboard) lands along one sample axis: find which, then the
    # edge must move by the beam shift there
    moved = [abs(edge_centre(target, smap, r1, ax) - edge_centre(target, smap, r0, ax))
             for ax in (0, 1)]
    assert max(moved) == pytest.approx(0.5, abs=0.03)
    assert min(moved) == pytest.approx(0.0, abs=0.03)
