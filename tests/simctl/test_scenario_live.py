"""nbs-sim-scenario against the fixture sim, over CA on isolated ports."""

import io
import json
import threading
import time
from pathlib import Path

from nbs_sim.simctl.scenario import main

EXAMPLE = Path(__file__).parents[2] / "examples" / "scenarios" / "dump-and-leak.toml"


def test_validate_example(fixture_sim):
    out = io.StringIO()
    assert main(["validate", str(EXAMPLE)], out=out, client=fixture_sim) == 0
    assert "OK (5 steps)" in out.getvalue()


def test_run_example_fast(fixture_sim, tmp_path):
    seen = {"current": [], "pressure": []}
    stop = threading.Event()

    def watch():
        from nbs_sim.simctl.client import CAClient

        client = CAClient()
        while not stop.is_set():
            seen["current"].append(client.get("T_SIM:Real-I"))
            seen["pressure"].append(client.get("T_SIM:es_pressure:P:Raw-I"))
            time.sleep(0.05)

    watcher = threading.Thread(target=watch)
    watcher.start()
    log = tmp_path / "out.jsonl"
    try:
        code = main(["run", str(EXAMPLE), "--time-scale", "20", "--log", str(log)],
                    out=io.StringIO(), client=fixture_sim)
    finally:
        stop.set()
        watcher.join()
    assert code == 0
    current = seen["current"]
    first_zero = current.index(0.0)
    assert current[0] > 0 and any(c > 0 for c in current[first_zero:])
    assert max(seen["pressure"]) >= 4e-6  # 5e-6 with a few percent jitter
    events = [json.loads(line) for line in log.read_text().splitlines()]
    kinds = [e["event"] for e in events]
    assert kinds[0] == "start" and "end" in kinds
    sets = [(e["step"], e["effect"], e["values"]) for e in events
            if e["event"] == "set" and e["step"]]
    assert sets == [(1, "beam.dump", {"enable": 1}), (2, "beam.dump", {"enable": 0}),
                    (4, "es_pressure.leak", {"enable": 1, "pressure": 5e-6})]
    assert kinds[-1] == "restore" and events[-1]["effect"] == "es_pressure.leak"
    assert all(e["scenario"] == "dump-and-leak" and e["source"] == "scenario"
               for e in events)
    # Restore left every effect off
    for name in ("beam:dump", "es_pressure:leak", "psh7:stuck", "i0:frozen", "i0:offset"):
        assert fixture_sim.get(f"SIMCTL:{name}:Enable") == 0
    assert fixture_sim.get("SIMCTL:main:Seed") == 42


def test_preset_from_the_sims_effects_file(fixture_sim, tmp_path):
    scenario = tmp_path / "leaky.toml"
    scenario.write_text(
        '[scenario]\nname = "leaky"\npreset = "leaky-endstation"\nrestore = true\n'
        '[[step]]\nat = 0\nput = { "T_SIM:psh7:Cmd:Opn-Cmd" = 1 }\n'
    )
    assert main(["run", str(scenario)], out=io.StringIO(), client=fixture_sim) == 0
    assert fixture_sim.get("SIMCTL:es_pressure:leak:Enable") == 0
    assert fixture_sim.get("SIMCTL:es_pressure:leak:pressure") == 5e-6
