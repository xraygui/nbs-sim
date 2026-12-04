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
