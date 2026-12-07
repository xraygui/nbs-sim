"""The optics IOC's misalign effects over CA (isolated ports)."""

import json

from optics_ca import wait_for
from test_optics_ioc import O, near, read, start, write

M = "SIMCTL:m1:misalign:"


def test_misalign_effect_moves_and_restores_the_beam(procs, ca):
    start(procs, ca, map_ioc=False)
    manifest = json.loads(read(ca, "SIMCTL:optics:Manifest"))
    assert manifest["process"] == "optics"
    entry = {e["name"]: e for e in manifest["effects"]}["m1.misalign"]
    assert [p["name"] for p in entry["params"]] == ["pitch", "translation", "roll"]
    base = read(ca, O + "fs1:CenX")
    # a parameter alone does nothing while the effect is off
    write(ca, M + "pitch", 0.05)
    assert not wait_for(lambda: abs(read(ca, O + "fs1:CenX") - base) > 0.05, timeout=1.5)
    # on: the mirror sits 0.05 mrad off, like the motor reading -0.05
    # (2 x 0.05 mrad x 5 m to fs1 = 0.5 mm, toward -x)
    write(ca, M + "Enable", 1)
    assert wait_for(near(ca, O + "fs1:CenX", base - 0.5, 0.05), timeout=10)
    write(ca, M + "Enable", 0)
    assert wait_for(near(ca, O + "fs1:CenX", base, 1e-9), timeout=10)


def test_score_cli_over_ca(procs, ca, capsys):
    from optics_ca import EXAMPLE
    from test_optics_ioc import M1P

    from nbs_sim.optics.score import main

    start(procs, ca, map_ioc=False)
    write(ca, M + "pitch", 0.05)
    write(ca, M + "Enable", 1)
    args = ["--map", str(EXAMPLE / "beam_map.toml"), "--json"]
    assert main(args) == 0
    r = json.loads(capsys.readouterr().out)
    assert r["offsets"] == {"m1": {"pitch": 0.05, "translation": 0.0, "roll": 0.0}}
    assert r["beam_at_sample"] and abs(r["centre_mm"][0]) > 0.1  # ~0.28 mm here
    assert r["motor_minus_offset"]["m1"]["pitch"] == -0.05
    # moving the motor to the offset aligns the beam perfectly
    write(ca, M1P, 0.05)
    assert wait_for(lambda: abs(read(ca, M1P) - 0.05) < 1e-9, timeout=5)
    assert main(args) == 0
    r = json.loads(capsys.readouterr().out)
    assert r["flux_ratio"] == 1.0 and r["centre_mm"] == [0.0, 0.0]
    write(ca, M + "Enable", 0)
    write(ca, M1P, 0.0)
