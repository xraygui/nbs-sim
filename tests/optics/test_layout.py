import pytest
from optics_helpers import CHAIN, EXAMPLE, SOURCE, example_map, layout

from nbs_sim.optics.layout import LayoutError, default_layout, load_layout, parse_layout


def test_example_layout_loads():
    lay = load_layout(str(EXAMPLE / "beam_optics.sim.toml"), example_map())
    assert [e.name for e in lay.elements] == [
        "fe_slits", "m1", "fs1", "mono_aperture", "eslit", "m3", "fs_es", "sample"]
    assert lay.nodes() == ["fe_slits", "m1", "fs1", "mono", "m3", "fs_es", "es_chamber"]
    assert "XF:07IDA-OP{Mir:M1-Ax:P}Mtr_MON" in lay.input_pvs()
    assert "NBS_SIM:fs1:In-Sts" in lay.input_pvs()
    assert lay.backend == "linear" and not lay.use_process()
    # every overlay transmission on an optics node comes from the optics IOC
    from nbs_sim.beam_map.mapfile import default_overlay, load_map
    from nbs_sim.optics.layout import overlay_bypasses

    m = str(EXAMPLE / "beam_map.toml")
    assert overlay_bypasses(lay, load_map(m, default_overlay(m))) == []


def test_default_layout_beside_map(tmp_path):
    m = tmp_path / "beam_map.toml"
    m.write_text("")
    assert default_layout(str(m)) is None
    (tmp_path / "beam_optics.sim.toml").write_text("")
    assert default_layout(str(m)) == str(tmp_path / "beam_optics.sim.toml")


def test_live_input_sign_scale_nominal_default():
    lay = layout([{"name": "m", "node": "a", "type": "mirror", "s": 1,
                   "theta_mrad": 10, "pitch": {"pv": "P", "scale": 2, "sign": -1,
                                               "nominal": 3, "default": 7}}])
    pitch = lay.elements[0].pitch
    assert pitch.read({"P": 4.0}) == -2.0
    assert pitch.read({}) == 7
    assert pitch.read({"P": float("nan")}) == 7


@pytest.mark.parametrize("elements, msg", [
    ([{"name": "x", "node": "nope", "type": "marker", "s": 1}], "not a node"),
    ([{"name": "x", "node": "a", "type": "marker", "s": 1, "bogus": 1}], "unknown key"),
    ([{"name": "x", "node": "a", "type": "lens", "s": 1}], "type must be"),
    ([{"name": "x", "node": "a", "type": "marker", "s": 1},
      {"name": "x", "node": "b", "type": "marker", "s": 2}], "duplicate"),
    ([{"name": "x", "node": "a", "type": "marker", "s": 0}], "greater than"),
    ([{"name": "x:y", "node": "a", "type": "marker", "s": 1}], "can't contain"),
    ([{"name": "m", "node": "a", "type": "mirror", "s": 1, "theta_mrad": 5,
       "plane": "z"}], "plane"),
    ([{"name": "m", "node": "a", "type": "mirror", "s": 1}], "theta_mrad"),
    ([{"name": "t", "node": "a", "type": "attenuator", "s": 1}], "needs transmission"),
    ([{"name": "t", "node": "a", "type": "attenuator", "s": 1,
       "transmission": 0.5, "half_x_mm": 1}], "unknown key"),
    # 'side' branches off b; 'c' is not downstream of it
    ([{"name": "p", "node": "side", "type": "marker", "s": 1},
      {"name": "q", "node": "c", "type": "marker", "s": 2}], "downstream"),
    # elements out of path order
    ([{"name": "p", "node": "c", "type": "marker", "s": 1},
      {"name": "q", "node": "a", "type": "marker", "s": 2}], "downstream"),
])
def test_invalid_layouts(elements, msg):
    with pytest.raises(LayoutError, match=msg):
        layout(elements)


def test_bad_backend_and_input():
    with pytest.raises(LayoutError, match="backend"):
        parse_layout({"optics": {"backend": "magic"}, "source": SOURCE}, CHAIN)
    with pytest.raises(LayoutError, match="either pv or value"):
        layout([{"name": "s", "node": "a", "type": "slit", "s": 1, "top": {"scale": 1}}])


def test_overlay_bypasses():
    import copy

    from nbs_sim.beam_map.mapfile import parse_overlay
    from nbs_sim.optics.layout import overlay_bypasses

    lay = layout([{"name": "p", "node": "a", "type": "marker", "s": 1},
                  {"name": "q", "node": "b", "type": "marker", "s": 2}])
    bmap = copy.deepcopy(CHAIN)
    assert overlay_bypasses(lay, bmap) == []  # no overlay
    parse_overlay(bmap, {"nodes": {
        "a": {"transmission": [{"pv": "NBS_OPTICS:a:Transmission"},
                               {"pv": "NBS_SIM:x:transmission"}]},
        "b": {"transmission": {"value": 0.5}},
        "side": {"transmission": {"pv": "NBS_SIM:y"}},
    }})
    msgs = overlay_bypasses(lay, bmap)
    assert len(msgs) == 2
    assert "a" in msgs[0] and "NBS_SIM:x:transmission" in msgs[0]
    assert msgs[1].startswith("b")
    assert overlay_bypasses(lay, bmap, prefix="NBS_SIM:")[0].startswith("a")


def test_ioc_dirty_only_on_change():
    """A sim PV rewritten with the same value (RayMultiMesh's 0.2 s scan)
    must not trigger a re-compute."""
    from types import SimpleNamespace

    from nbs_sim.optics.ioc import OpticsIOC

    ioc = OpticsIOC(layout([{"name": "t", "node": "a", "type": "attenuator", "s": 1,
                             "transmission": {"pv": "T"}}]))
    ev = lambda v: SimpleNamespace(data=[v])  # noqa: E731
    for data, dirty in [(ev(0.5), True), (ev(0.5), False), (ev(0.8), True),
                        (ev(float("nan")), True), (ev(float("nan")), False),
                        ("disconnected", True), ("disconnected", False),
                        (ev(0.8), True)]:
        ioc.dirty = False
        ioc.handle("T", data)
        assert ioc.dirty is dirty, (data, dirty)
    ioc.runner.close()
