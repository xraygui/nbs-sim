"""Small layouts for the optics unit tests."""

import copy
from pathlib import Path

from nbs_sim.beam_map.mapfile import load_map, parse_map
from nbs_sim.optics.engine import OpticsEngine
from nbs_sim.optics.layout import parse_layout

EXAMPLE = Path(__file__).parents[2] / "examples" / "claude-optics"

# One straight path: src -> a -> b -> c -> d -> e
CHAIN = parse_map({
    "map": {"name": "chain", "prefix": "T:"},
    "nodes": {
        "src": {}, "a": {"upstream": "src"}, "b": {"upstream": "a"},
        "c": {"upstream": "b"}, "d": {"upstream": "c"}, "e": {"upstream": "d"},
        "side": {"upstream": "b"},
    },
})

SOURCE = {
    "node": "src", "s": 0.0, "undulator_length_m": 2.0,
    "energy": {"value": 500.0},
    "sigma_e": {"x_mm": 0.10, "xp_mrad": 0.02, "y_mm": 0.01, "yp_mrad": 0.005},
}


def layout(elements, backend="linear", n=4000, **optics):
    data = {
        "optics": {"backend": backend, "n_particles": n, **optics},
        "source": copy.deepcopy(SOURCE),
        "element": copy.deepcopy(elements),
    }
    return parse_layout(data, CHAIN)


def engine(elements, backend="linear", n=4000, **optics):
    return OpticsEngine(layout(elements, backend, n, **optics))


def pv(name):
    return {"pv": name}


def example_map():
    return load_map(str(EXAMPLE / "beam_map.toml"))
