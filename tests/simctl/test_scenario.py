"""The scenario parser and runner, with a fake clock and CA client."""

import io
import json

import pytest

from nbs_sim.simctl.client import Catalog, SimCtlError
from nbs_sim.simctl.log import InjectionLog
from nbs_sim.simctl.scenario import Aborted, Runner, Scenario, ScenarioError, validate

MANIFEST = {
    "process": "main",
    "effects": [
        {"name": "beam.dump", "owner": "beam", "pv_prefix": "SIMCTL:beam:dump:",
         "description": "", "enable": False, "state": None,
         "params": [{"name": "refill_after_s", "default": 0, "units": "s",
                     "min": 0, "max": None, "description": ""}]},
        {"name": "es_pressure.leak", "owner": "es_pressure",
         "pv_prefix": "SIMCTL:es_pressure:leak:", "description": "", "enable": False,
         "state": None,
         "params": [{"name": "pressure", "default": 1e-5, "units": "Torr",
                     "min": 0, "max": None, "description": ""}]},
        {"name": "manipulator.charging", "owner": "manipulator",
         "pv_prefix": "SIMCTL:manipulator:charging:", "description": "",
         "enable": True, "state": None, "params": []},
    ],
    "presets": {"clean": {}, "leaky": {"es_pressure.leak": {"enable": True,
                                                            "pressure": 5e-6}}},
}


class FakeClock:
    def __init__(self):
        self.t = 1000.0
        self.hooks = []

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += max(s, 1e-3)
        for hook in self.hooks:
            hook(self.t)


class FakeClient:
    def __init__(self, clock):
        self.clock = clock
        self.values = {"SIMCTL:main:Manifest": json.dumps(MANIFEST)}
        self.puts = []

    def get(self, pv):
        if pv not in self.values:
            raise SimCtlError(f"{pv}: no response")
        return self.values[pv]

    def put(self, pv, value):
        self.puts.append((round(self.clock() - 1000.0, 3), pv, value))
        self.values[pv] = value


def setup(text, **kwargs):
    import tomllib

    clock = FakeClock()
    client = FakeClient(clock)
    scenario = Scenario.from_toml(tomllib.loads(text))
    log = InjectionLog(None, "scenario", scenario.name)
    runner = Runner(scenario, Catalog(client), log, clock=clock, sleep=clock.sleep,
                    out=io.StringIO(), **kwargs)
    events = []
    real_event = runner.event

    def event(name, **fields):
        record = real_event(name, **fields)
        events.append(record)
        return record

    runner.event = event
    return runner, client, clock, events


BASIC = """
[scenario]
name = "dump-and-leak"
restore = true

[[step]]
at = "10s"
set = { "beam.dump" = { enable = true } }

[[step]]
after = "10s"
set = { "beam.dump" = { enable = false } }

[[step]]
when = { pv = "T:rot", gt = 40 }
timeout = "1m"
set = { "es_pressure.leak" = { enable = true, pressure = 5e-6 } }
put = { "T:shutter:Cls" = 1 }
"""


def test_steps_fire_in_order_at_their_times():
    runner, client, clock, events = setup(BASIC)
    client.values["T:rot"] = 0
    clock.hooks.append(lambda t: client.values.update({"T:rot": 45}) if t >= 1030 else None)
    assert runner.run() == "end"
    assert [(t, pv, v) for t, pv, v in client.puts] == [
        (10.0, "SIMCTL:beam:dump:Enable", 1),
        (20.0, "SIMCTL:beam:dump:Enable", 0),
        (pytest.approx(30.0, abs=0.11), "SIMCTL:es_pressure:leak:pressure", 5e-6),
        (pytest.approx(30.0, abs=0.11), "SIMCTL:es_pressure:leak:Enable", 1),
        (pytest.approx(30.0, abs=0.11), "T:shutter:Cls", 1),
        # restore
        (pytest.approx(30.0, abs=0.11), "SIMCTL:es_pressure:leak:Enable", 0),
    ]
    assert [e["event"] for e in events] == [
        "start", "set", "set", "set", "put", "end", "restore"]
    assert [e["step"] for e in events[1:5]] == [1, 2, 3, 3]
    assert events[1]["t_rel"] == 10.0 and events[1]["effect"] == "beam.dump"
    assert events[1]["values"] == {"enable": 1}


def test_time_scale_divides_waits():
    runner, client, clock, events = setup(BASIC, time_scale=10)
    client.values["T:rot"] = 45
    runner.run()
    assert [t for t, _, _ in client.puts[:2]] == [1.0, 2.0]


def test_time_scale_scales_parameters_in_seconds():
    runner, client, clock, events = setup('''
[scenario]
name = "fast"
[[step]]
at = 0
set = { "beam.dump" = { enable = true, refill_after_s = 120 } }
''', time_scale=20)
    runner.run()
    assert client.values["SIMCTL:beam:dump:refill_after_s"] == 6.0
    logged = [e for e in events if e["event"] == "set"][0]
    assert logged["values"] == {"enable": 1, "refill_after_s": 120}
    assert logged["pvs"]["SIMCTL:beam:dump:refill_after_s"] == 6.0


def test_a_step_can_just_wait():
    runner, client, clock, events = setup('''
[scenario]
name = "wait"
restore = true
[[step]]
at = 0
set = { "beam.dump" = { enable = true } }
[[step]]
when = { pv = "SIMCTL:beam:dump:Enable", eq = 0 }
''')
    clock.hooks.append(
        lambda t: client.values.update({"SIMCTL:beam:dump:Enable": 0}) if t >= 1180 else None)
    runner.run()
    assert [e["event"] for e in events] == ["start", "set", "wait", "end"]
    wait = [e for e in events if e["event"] == "wait"][0]
    assert wait["t_rel"] == pytest.approx(180, abs=0.11) and wait["step"] == 2


def test_late_at_fires_at_once():
    runner, client, clock, events = setup("""
[scenario]
name = "late"
[[step]]
when = { pv = "T:x", eq = 1 }
set = { "beam.dump" = { enable = true } }
[[step]]
at = "1s"
set = { "beam.dump" = { enable = false } }
""")
    client.values["T:x"] = 0
    clock.hooks.append(lambda t: client.values.update({"T:x": 1}) if t >= 1003 else None)
    runner.run()
    late = [e for e in events if e["event"] == "late"]
    assert len(late) == 1 and late[0]["step"] == 2
    assert late[0]["values"]["late_s"] == pytest.approx(2.0, abs=0.11)
    assert [e["event"] for e in events] == ["start", "set", "late", "set", "end"]


def test_timeout_skips_the_step_and_goes_on():
    runner, client, clock, events = setup("""
[scenario]
name = "timeout"
[[step]]
when = { pv = "T:x", gt = 5 }
timeout = "5s"
set = { "beam.dump" = { enable = true } }
[[step]]
after = "1s"
put = { "T:y" = 2 }
""")
    client.values["T:x"] = 0
    runner.run()
    assert [e["event"] for e in events] == ["start", "timeout", "put", "end"]
    assert client.puts == [(pytest.approx(6.0, abs=0.11), "T:y", 2)]


def test_abort_restores_what_was_enabled():
    runner, client, clock, events = setup(BASIC)

    def interrupt(t):
        if t >= 1015:
            raise Aborted()

    clock.hooks.append(interrupt)
    assert runner.run() == "abort"
    assert [e["event"] for e in events] == ["start", "set", "abort", "restore"]
    assert client.puts[-1][1:] == ("SIMCTL:beam:dump:Enable", 0)


def test_failed_write_aborts_and_restores():
    runner, client, clock, events = setup(BASIC)
    client.values["T:rot"] = 45
    real_put = client.put

    def put(pv, value):
        if pv == "T:shutter:Cls":
            raise SimCtlError("T:shutter:Cls: no response")
        real_put(pv, value)

    client.put = put
    assert runner.run() == "abort"
    abort = [e for e in events if e["event"] == "abort"][0]
    assert "T:shutter:Cls" in abort["error"]
    assert client.values["SIMCTL:es_pressure:leak:Enable"] == 0


def test_dry_run_writes_nothing():
    runner, client, clock, events = setup(BASIC, dry_run=True)
    runner.run()
    assert client.puts == []
    assert [e["event"] for e in events] == ["start", "set", "set", "set", "put",
                                            "end", "restore"]


def test_seed_and_preset_at_start():
    runner, client, clock, events = setup("""
[scenario]
name = "preset"
seed = 42
preset = "leaky"
restore = true
[[step]]
at = 0
set = { "beam.dump" = { enable = true } }
""")
    runner.run()
    puts = {pv: v for _, pv, v in client.puts[:6]}
    assert client.puts[0][1:] == ("SIMCTL:main:Seed", 42)
    # Every effect back to its default, then the preset
    assert puts["SIMCTL:beam:dump:Enable"] == 0
    assert puts["SIMCTL:manipulator:charging:Enable"] == 1
    assert puts["SIMCTL:es_pressure:leak:Enable"] == 1
    assert puts["SIMCTL:es_pressure:leak:pressure"] == 5e-6
    logged = [e["effect"] for e in events if e["event"] == "set"]
    assert logged == ["es_pressure.leak", "beam.dump"]
    restored = [e["effect"] for e in events if e["event"] == "restore"]
    assert restored == ["es_pressure.leak", "beam.dump"]


def test_validate_against_manifest():
    runner, client, clock, events = setup("""
[scenario]
name = "bad"
preset = "nope"
[[step]]
at = 0
set = { "beam.dumpp" = { enable = true }, "es_pressure.leak" = { presure = 1 } }
put = { "T:missing" = 1 }
""")
    problems = validate(runner.scenario, runner.catalog, client)
    text = "\n".join(problems)
    assert "beam.dumpp" in text and "presure" in text
    assert "preset 'nope'" in text and "T:missing" in text


@pytest.mark.parametrize("step, message", [
    ('at = 1\nafter = 2\nput = { "a" = 1 }', "exactly one"),
    ('at = "1x"\nput = { "a" = 1 }', "Bad duration"),
    ('at = 1\ntimeout = 3\nput = { "a" = 1 }', "timeout only"),
    ('at = 1\nput = { "a" = 1 }\nfoo = 1', "unknown keys"),
    ('when = { pv = "a", gt = 1, lt = 2 }\nput = { "a" = 1 }', "exactly one comparison"),
    ('at = 1\nset = { "dump" = { enable = true } }', "<owner>.<effect>"),
    ('at = 1\nset = { "beam.dump" = { enable = 3 } }', "enable"),
])
def test_parse_errors(step, message):
    import tomllib

    with pytest.raises(ScenarioError, match=message):
        Scenario.from_toml(tomllib.loads(f'[scenario]\nname = "x"\n[[step]]\n{step}\n'))


def test_restore_leaves_effects_that_were_already_on():
    runner, client, clock, events = setup("""
[scenario]
name = "default-on"
restore = true
[[step]]
at = 0
set = { "manipulator.charging" = { enable = true }, "beam.dump" = { enable = true } }
""")
    client.values["SIMCTL:manipulator:charging:Enable"] = 1
    client.values["SIMCTL:beam:dump:Enable"] = 0
    runner.run()
    assert client.values["SIMCTL:manipulator:charging:Enable"] == 1
    assert client.values["SIMCTL:beam:dump:Enable"] == 0
    assert [e["effect"] for e in events if e["event"] == "restore"] == ["beam.dump"]


def test_an_interrupted_enable_is_still_restored():
    runner, client, clock, events = setup(BASIC)
    real_put = client.put

    def put(pv, value):
        real_put(pv, value)
        if pv == "SIMCTL:beam:dump:Enable" and value == 1:
            raise Aborted()

    client.put = put
    assert runner.run() == "abort"
    assert client.values["SIMCTL:beam:dump:Enable"] == 0
