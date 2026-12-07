"""eq/ne on strings: enum state names, such as the ring mode."""

import pytest

from nbs_sim.beam_map.mapfile import MapError, parse_condition, parse_map, string_key
from nbs_sim.beam_map.status import compute_status

MODE = "SR-OPS{}Mode-Sts"
MAP = {
    "map": {"name": "t", "prefix": "T:"},
    "beam": {"on_when": [{"pv": "I", "gt": 400}, {"pv": MODE, "eq": "Operations"}]},
    "nodes": {"a": {}, "b": {"upstream": "a",
                             "blocked_when": {"pv": MODE, "ne": "Operations"}}},
}


def test_parse_string_condition():
    c = parse_condition({"pv": MODE, "eq": "Operations"})
    assert c.is_string and c.key == string_key(MODE)
    assert c.holds("Operations") and c.holds(" Operations ") and not c.holds("Failure")
    assert c.text("Failure") == f"{MODE} = Failure"
    assert c.describe() == f"{MODE} = 'Operations'"
    assert not parse_condition({"pv": MODE, "ne": "Operations"}).holds("Operations")


@pytest.mark.parametrize("op", ["gt", "lt", "ge", "le"])
def test_strings_only_with_eq_ne(op):
    with pytest.raises(MapError, match="only eq and ne"):
        parse_condition({"pv": MODE, op: "Operations"})


def test_input_keys_keep_numeric_and_string_apart():
    bmap = parse_map(MAP)
    assert bmap.input_pvs() == {"I", string_key(MODE)}


def test_status_follows_mode_name():
    bmap = parse_map(MAP)
    on = {"I": 450.0, string_key(MODE): "Operations"}
    off = {"I": 450.0, string_key(MODE): "Failure"}
    assert compute_status(bmap, on)["b"].beam_expected
    st = compute_status(bmap, off)
    assert not st["a"].beam_expected
    assert st["a"].reason == f"beam off: {MODE} = Failure"
    assert st["b"].blocking
    # sim mode ignores a disconnected mode PV; outside sim it fails safe
    assert compute_status(bmap, {"I": 450.0}, sim=True)["b"].beam_expected
    assert not compute_status(bmap, {"I": 450.0})["b"].beam_expected
