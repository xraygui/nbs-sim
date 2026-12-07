"""nbs-sim-ctl against the fixture sim, over CA on isolated ports."""

import io
import json
import subprocess
import sys

from nbs_sim.simctl.cli import main

from .conftest import sim_env, wait_for

GAUGE = "T_SIM:es_pressure:P:Raw-I"


def ctl(client, *argv):
    out = io.StringIO()
    code = main(list(argv), out=out, client=client)
    return code, out.getvalue()


def test_list_shows_every_fixture_effect(fixture_sim):
    code, text = ctl(fixture_sim, "list", "--json")
    assert code == 0
    (manifest,) = json.loads(text)["processes"]
    effects = {e["name"]: e for e in manifest["effects"]}
    assert {"beam.dump", "es_pressure.leak", "psh7.stuck", "i0.frozen",
            "i0.offset"} <= set(effects)
    params = {p["name"]: p for p in effects["es_pressure.leak"]["params"]}
    assert params["pressure"]["units"] == "Torr"
    code, text = ctl(fixture_sim, "list")
    assert "es_pressure.leak" in text and "pressure=1e-05 Torr" in text


def test_enable_set_disable_leak_with_log(fixture_sim, tmp_path):
    log = tmp_path / "inject.jsonl"
    code, text = ctl(fixture_sim, "--log", str(log), "enable", "es_pressure.leak",
                     "pressure=5e-6")
    assert code == 0 and "es_pressure.leak: on" in text
    assert wait_for(lambda: fixture_sim.get(GAUGE) > 3e-6, timeout=5)
    ctl(fixture_sim, "--log", str(log), "set", "es_pressure.leak", "pressure=2e-6")
    assert wait_for(lambda: 1e-6 < fixture_sim.get(GAUGE) < 3e-6, timeout=5)
    code, text = ctl(fixture_sim, "status")
    assert "es_pressure.leak: on  pressure=2e-06 Torr" in text
    ctl(fixture_sim, "--log", str(log), "disable", "es_pressure.leak")
    assert wait_for(lambda: fixture_sim.get(GAUGE) < 1e-7, timeout=5)
    events = [json.loads(line) for line in log.read_text().splitlines()]
    assert [e["values"] for e in events] == [
        {"enable": 1, "pressure": 5e-6}, {"pressure": 2e-6}, {"enable": 0}]
    first = events[0]
    assert first["source"] == "cli" and first["event"] == "set" and first["ok"]
    assert first["effect"] == "es_pressure.leak" and first["t_rel"] is None
    assert first["pvs"] == {"SIMCTL:es_pressure:leak:pressure": 5e-6,
                            "SIMCTL:es_pressure:leak:Enable": 1}
    assert first["t"].endswith("Z")


def test_beam_available_and_dump_stay_in_sync(fixture_sim):
    fixture_sim.put("SIM:beam_available", 0)
    assert wait_for(lambda: fixture_sim.get("SIMCTL:beam:dump:Enable") == 1)
    assert wait_for(lambda: fixture_sim.get("T_SIM:Real-I") == 0.0)
    ctl(fixture_sim, "disable", "beam.dump")
    assert wait_for(lambda: fixture_sim.get("SIM:beam_available") == 1)
    assert wait_for(lambda: fixture_sim.get("T_SIM:Real-I") > 0)
    ctl(fixture_sim, "enable", "beam.dump")
    assert wait_for(lambda: fixture_sim.get("SIM:beam_available") == 0)
    ctl(fixture_sim, "disable", "beam.dump")
    assert wait_for(lambda: fixture_sim.get("SIM:beam_available") == 1)


def test_get_and_errors(fixture_sim, capsys):
    code, text = ctl(fixture_sim, "get", "psh7.stuck")
    assert code == 0 and text.startswith("psh7.stuck: off  error=1")
    code, _ = ctl(fixture_sim, "enable", "psh7.stuk")
    err = capsys.readouterr().err
    assert code == 1 and "psh7.stuck" in err and "known" in err
    code, _ = ctl(fixture_sim, "set", "psh7.stuck", "eror=0")
    assert code == 1 and "unknown parameter" in capsys.readouterr().err
    code, _ = ctl(fixture_sim, "--process", "nope", "list")
    err = capsys.readouterr().err
    assert code == 1 and "SIMCTL:nope:Manifest" in err and "nope" in err


def test_console_script_runs(fixture_sim):
    result = subprocess.run(
        [sys.executable, "-m", "nbs_sim.simctl.cli", "seed", "7"],
        env=sim_env(), capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert fixture_sim.get("SIMCTL:main:Seed") == 7
