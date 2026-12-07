import asyncio
import json

import pytest

from nbs_sim.effects import (
    Effect,
    EffectRegistry,
    Param,
    load_effects_file,
    parse_duration,
)


def leak():
    return Effect(
        "leak",
        "Gauge reads a high pressure",
        params=[Param("pressure", 1e-5, "Torr", "Pressure while leaking", min=0),
                Param("ramp_s", 0, "s", min=0, max=3600)],
        state_units="Torr",
    )


def registry(*effects, owner="es_pressure"):
    reg = EffectRegistry()
    for effect in effects:
        reg.register(owner, effect)
    return reg


def test_writes_are_clamped_and_stamp_changed_at():
    effect = leak()
    registry(effect)
    calls = []
    effect.on_change = lambda e, changed: calls.append(changed)

    async def run():
        await effect.param_channels["pressure"].write(-3.0)
        assert effect.get("pressure") == 0.0
        await effect.param_channels["ramp_s"].write(1e6)
        assert effect.get("ramp_s") == 3600
        assert effect.changed_at.value > 0
        await effect.enable_channel.write(5)
        assert effect.enabled and effect.enable_channel.value == 1

    asyncio.run(run())
    assert calls == [{"pressure": 0.0}, {"ramp_s": 3600.0}, {"enable": 1}]


def test_in_process_set_calls_on_change_once():
    effect = leak()
    registry(effect)
    calls = []

    async def on_change(e, changed):
        calls.append(changed)

    effect.on_change = on_change
    asyncio.run(effect.set(enable=True, pressure=2e-6))
    assert calls == [{"enable": 1, "pressure": 2e-6}]
    assert effect.enabled and effect.get("pressure") == 2e-6


def test_on_change_errors_dont_break_the_write(caplog):
    effect = leak()
    registry(effect)

    def boom(e, changed):
        raise RuntimeError("boom")

    effect.on_change = boom
    asyncio.run(effect.set(enable=True))
    assert effect.enabled
    assert "boom" in caplog.text


def test_manifest_round_trip_and_pv_names():
    effect = leak()
    reg = registry(effect)
    reg.register("manipulator.x", Effect("stall"))
    pvdb = reg.pvdb()
    assert all("." not in pv for pv in pvdb)
    assert "SIMCTL:es_pressure:leak:Enable" in pvdb
    assert "SIMCTL:es_pressure:leak:pressure" in pvdb
    assert "SIMCTL:es_pressure:leak:State" in pvdb
    assert "SIMCTL:manipulator:x:stall:Enable" in pvdb
    assert "SIMCTL:manipulator:x:stall:State" not in pvdb
    manifest = json.loads(pvdb["SIMCTL:main:Manifest"].value)
    assert manifest["process"] == "main"
    entry = {e["name"]: e for e in manifest["effects"]}["es_pressure.leak"]
    assert entry["pv_prefix"] == "SIMCTL:es_pressure:leak:"
    assert entry["enable"] is False
    assert entry["params"][0] == {"name": "pressure", "default": 1e-5, "units": "Torr",
                                  "min": 0, "max": None,
                                  "description": "Pressure while leaking"}
    assert entry["state"]["units"] == "Torr"
    assert json.loads(json.dumps(manifest)) == manifest


def test_bad_and_duplicate_names_are_rejected():
    with pytest.raises(ValueError):
        Effect("a.b")
    with pytest.raises(ValueError):
        Effect("a:b")
    reg = registry(leak())
    with pytest.raises(ValueError):
        reg.register("es_pressure", leak())
    with pytest.raises(ValueError):
        reg.register("es:pressure", Effect("x"))


def test_collect_finds_subgroup_effects():
    class Motor:
        def __init__(self):
            self.sim_effects = [Effect("stall")]

    class Device:
        def __init__(self):
            self.sim_effects = [Effect("charging", default_enable=True)]
            self.groups = {"x": Motor(), "y": Motor()}

    reg = EffectRegistry()
    reg.collect("manipulator", Device())
    assert reg.names() == ["manipulator.charging", "manipulator.x.stall",
                           "manipulator.y.stall"]


def test_apply_presets_then_fires_on_startup(caplog):
    effect = leak()
    reg = registry(effect)
    calls = []
    effect.on_change = lambda e, changed: calls.append(changed)
    unknown = reg.apply({"es_pressure.leak": {"enable": True, "pressure": 3e-6},
                         "beam.dump": {"enable": True}})
    assert unknown == ["beam.dump"]
    assert "es_pressure.leak" in caplog.text  # the warning lists known effects
    assert effect.enabled and effect.get("pressure") == 3e-6
    assert calls == []
    asyncio.run(reg.startup())
    assert calls == [{"enable": 1, "pressure": 3e-6}]


def test_apply_rejects_bad_parameters():
    reg = registry(leak())
    with pytest.raises(ValueError, match="unknown parameter"):
        reg.apply({"es_pressure.leak": {"presure": 1}})
    with pytest.raises(ValueError, match="number"):
        reg.apply({"es_pressure.leak": {"pressure": "high"}})
    with pytest.raises(ValueError, match="enable"):
        reg.apply({"es_pressure.leak": {"enable": 2}})


def test_seed_reseeds_callbacks():
    reg = registry(leak())
    seen = []
    reg.add_reseed(seen.append)
    pvdb = reg.pvdb()
    asyncio.run(pvdb["SIMCTL:main:Seed"].write(42))
    assert seen == [42]


def test_preset_then_effects_precedence(tmp_path):
    path = tmp_path / "sim_effects.toml"
    path.write_text(
        'preset = "leaky"\n'
        "[presets.clean]\n"
        "[presets.leaky]\n"
        '"es_pressure.leak" = { enable = true, pressure = 5e-6 }\n'
        '"beam.dump" = { enable = true }\n'
        "[effects]\n"
        '"es_pressure.leak" = { pressure = 1e-6 }\n'
        '"beam.dump" = { enable = false }\n'
    )
    assert load_effects_file(path) == {
        "es_pressure.leak": {"enable": True, "pressure": 1e-6},
        "beam.dump": {"enable": False},
    }
    assert load_effects_file(path, preset="clean") == {
        "es_pressure.leak": {"pressure": 1e-6},
        "beam.dump": {"enable": False},
    }
    with pytest.raises(ValueError, match="no preset"):
        load_effects_file(path, preset="nope")


@pytest.mark.parametrize("text, seconds", [
    (5, 5.0), ("5", 5.0), ("90s", 90.0), ("15m", 900.0), ("1h30m", 5400.0),
    ("1.5s", 1.5), ("2m 3s", 123.0),
])
def test_parse_duration(text, seconds):
    assert parse_duration(text) == seconds


@pytest.mark.parametrize("text", ["", "5x", "m", "-3", "1h foo", True, "nan", "inf",
                                  float("inf")])
def test_parse_duration_rejects(text):
    with pytest.raises(ValueError):
        parse_duration(text)


def test_rewriting_the_same_value_is_not_a_change():
    effect = leak()
    registry(effect)
    calls = []
    effect.on_change = lambda e, changed: calls.append(changed)

    async def run():
        await effect.set(enable=True)
        await effect.enable_channel.write(1)
        await effect.set(enable=True, pressure=2e-5)

    asyncio.run(run())
    assert calls == [{"enable": 1}, {"pressure": 2e-5}]
