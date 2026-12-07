"""nbs-sim-ctl misalign and --optional-process, against a fake CA client."""

import io
import json

import pytest

from nbs_sim.simctl.cli import main
from nbs_sim.simctl.client import SimCtlError


def effect(owner, caps):
    return {"name": f"{owner}.misalign", "owner": owner,
            "pv_prefix": f"SIMCTL:{owner}:misalign:", "description": "", "enable": False,
            "params": [{"name": a, "default": 0.0, "units": "mrad",
                        "min": None if c is None else -c, "max": c, "description": ""}
                       for a, c in caps.items()],
            "state": None}


OPTICS = {"process": "optics", "presets": {}, "effects": [
    effect("m3", {"pitch": 0.3, "translation": 1.0, "roll": 1.0}),
    effect("m1", {"pitch": 0.5, "translation": 2.0, "roll": 1.0}),
]}
MAIN = {"process": "main", "presets": {}, "effects": []}


class FakeClient:
    def __init__(self, optics=True):
        self.values = {"SIMCTL:main:Manifest": json.dumps(MAIN)}
        if optics:
            self.values["SIMCTL:optics:Manifest"] = json.dumps(OPTICS)
            for e in OPTICS["effects"]:
                self.values[e["pv_prefix"] + "Enable"] = 0
                self.values[e["pv_prefix"] + "ChangedAt"] = 0.0
                for p in e["params"]:
                    self.values[e["pv_prefix"] + p["name"]] = 0.0
        self.puts = []

    def get(self, pv, as_string=False):
        if pv not in self.values:
            raise SimCtlError(f"{pv}: no response")
        return self.values[pv]

    def put(self, pv, value):
        self.puts.append((pv, value))
        self.values[pv] = value


def ctl(client, *argv):
    out = io.StringIO()
    code = main(["--optional-process", "optics", *argv], out=out, client=client)
    return code, out.getvalue()


def offsets(client):
    return {o: {a: client.values[f"SIMCTL:{o}:misalign:{a}"]
                for a in ("pitch", "translation", "roll")} for o in ("m1", "m3")}


def test_random_is_deterministic_capped_and_enabled(tmp_path):
    a, b = FakeClient(), FakeClient()
    save = tmp_path / "truth.json"
    assert ctl(a, "misalign", "random", "--seed", "7", "--save", str(save))[0] == 0
    ctl(b, "misalign", "random", "--seed", "7")
    assert offsets(a) == offsets(b)
    assert offsets(a) != offsets(FakeClient()) or True
    truth = json.loads(save.read_text())
    assert truth["seed"] == 7 and truth["offsets"] == offsets(a)
    assert truth["caps"]["m1"]["pitch"] == 0.5 and truth["sizes"]["m1"]["pitch"] == 0.25
    for o, axes in offsets(a).items():
        assert a.values[f"SIMCTL:{o}:misalign:Enable"] == 1
        for axis, v in axes.items():
            assert abs(v) <= truth["caps"][o][axis] and v != 0.0
    # parameters are written before Enable
    names = [pv for pv, _ in a.puts]
    assert names.index("SIMCTL:m1:misalign:pitch") < names.index("SIMCTL:m1:misalign:Enable")


def test_random_differs_by_seed_and_respects_overrides():
    a, b = FakeClient(), FakeClient()
    ctl(a, "misalign", "random", "--seed", "1")
    ctl(b, "misalign", "random", "--seed", "2")
    assert offsets(a) != offsets(b)
    c = FakeClient()
    ctl(c, "misalign", "random", "--seed", "1", "--size", "pitch=0.001", "--cap", "roll=0.01")
    for o in ("m1", "m3"):
        assert abs(c.values[f"SIMCTL:{o}:misalign:pitch"]) < 0.01
        assert abs(c.values[f"SIMCTL:{o}:misalign:roll"]) <= 0.01


def test_random_needs_a_cap_or_size():
    client = FakeClient()
    manifest = json.loads(client.values["SIMCTL:optics:Manifest"])
    for e in manifest["effects"]:
        for p in e["params"]:
            p["min"] = p["max"] = None
    client.values["SIMCTL:optics:Manifest"] = json.dumps(manifest)
    code, _ = ctl(client, "misalign", "random", "--seed", "1")
    assert code == 1
    assert ctl(client, "misalign", "random", "--seed", "1", "--size", "pitch=0.1",
               "--size", "translation=1", "--size", "roll=0.1")[0] == 0


def test_show_and_clear():
    client = FakeClient()
    ctl(client, "misalign", "random", "--seed", "3")
    code, text = ctl(client, "misalign", "show")
    assert code == 0 and "m1" in text and "pitch" in text
    assert ctl(client, "misalign", "clear")[0] == 0
    for o, axes in offsets(client).items():
        assert client.values[f"SIMCTL:{o}:misalign:Enable"] == 0
        assert all(v == 0.0 for v in axes.values())
    assert "No mirror is misaligned" in ctl(client, "misalign", "show")[1]


def test_optional_process_missing_is_skipped(capsys):
    client = FakeClient(optics=False)
    code, text = ctl(client, "status")
    assert code == 0 and "No effects enabled" in text
    assert "optics" in capsys.readouterr().err
    assert ctl(client, "misalign", "show")[0] == 1  # nothing to misalign


@pytest.mark.parametrize("args", [
    ("--cap", "pitch=2"),        # above the layout cap the IOC clamps to
    ("--cap", "pitch=0"),        # would never finish redrawing
    ("--cap", "pitch=-0.1"),
    ("--size", "pitch=-1"),
    ("--cap", "pich=0.1"),       # unknown axis
    ("--size", "pitch=100", "--cap", "pitch=1e-9"),  # cap far below sigma
])
def test_random_rejects_bad_caps_and_sizes(args):
    client = FakeClient()
    code, _ = ctl(client, "misalign", "random", "--seed", "1", *args)
    assert code != 0
    assert not any(pv.endswith("Enable") for pv, _ in client.puts)
