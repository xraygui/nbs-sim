"""The map IOC with an enum-name condition, over CA (isolated ports)."""

from caproto import ChannelType
from optics_ca import HERE, spawn, wait_for

MAP = """
[map]
name = "t"
prefix = "ENUMT:"
[beam]
on_when = [ { pv = "NBS_SIM:Real-I", gt = 400 }, { pv = "SR-OPS{}Mode-Sts", eq = "Operations"} ]
[nodes.a]
"""


def test_beam_follows_ring_mode_name(tmp_path, ca):
    path = tmp_path / "beam_map.toml"
    path.write_text(MAP)
    procs = [spawn([str(HERE / "fake_enum_inputs.py")]),
             spawn(["-m", "nbs_sim.beam_map.ioc", "--sim", "--map", str(path)])]
    try:
        exp, mode = ca.get_pvs("ENUMT:a:BeamExpected", "SR-OPS{}Mode-Sts", timeout=5)
        assert wait_for(lambda: exp.read(timeout=1).data[0] == 1, timeout=30)
        mode.write(["Failure"], wait=True, timeout=3, data_type=ChannelType.STRING)
        assert wait_for(lambda: exp.read(timeout=1).data[0] == 0)
        reason, = ca.get_pvs("ENUMT:a:Reason", timeout=5)
        text = bytes(reason.read(timeout=1).data).rstrip(b"\0").decode()
        assert text == "beam off: SR-OPS{}Mode-Sts = Failure"
        mode.write(["Operations"], wait=True, timeout=3, data_type=ChannelType.STRING)
        assert wait_for(lambda: exp.read(timeout=1).data[0] == 1)
    finally:
        for p in procs:
            p.terminate()
            p.wait(10)
