"""The sim in/out Screen over CA (isolated ports)."""

import time

from optics_ca import HERE, spawn, wait_for

S = "TSCREEN:"


def read(pv):
    return int(pv.read(timeout=2).data[0])


def test_insert_and_retract(ca):
    proc = spawn([str(HERE / "screen_ioc.py")])
    try:
        cmd_in, cmd_out, in_sts, pos_sts = ca.get_pvs(
            S + "Cmd:In-Cmd", S + "Cmd:Out-Cmd", S + "In-Sts", S + "Pos-Sts", timeout=10)
        for pv in (cmd_in, cmd_out, in_sts, pos_sts):
            pv.wait_for_connection(timeout=60)
        assert (read(in_sts), read(pos_sts)) == (0, 0)  # starts out

        cmd_in.write([1], wait=False)
        assert wait_for(lambda: read(pos_sts) == 2, timeout=0.5)  # moving
        assert read(in_sts) == 0
        assert wait_for(lambda: read(pos_sts) == 1 and read(in_sts) == 1, timeout=2)

        cmd_out.write([1], wait=False)
        assert wait_for(lambda: read(pos_sts) == 2, timeout=0.5)
        assert wait_for(lambda: read(pos_sts) == 0 and read(in_sts) == 0, timeout=2)
    finally:
        proc.terminate()
        proc.wait(10)


def test_command_while_moving_retargets(ca):
    proc = spawn([str(HERE / "screen_ioc.py")])
    try:
        cmd_in, cmd_out, in_sts, pos_sts = ca.get_pvs(
            S + "Cmd:In-Cmd", S + "Cmd:Out-Cmd", S + "In-Sts", S + "Pos-Sts", timeout=10)
        for pv in (cmd_in, cmd_out, in_sts, pos_sts):
            pv.wait_for_connection(timeout=60)
        cmd_in.write([1], wait=False)
        assert wait_for(lambda: read(pos_sts) == 2, timeout=0.5)
        cmd_out.write([1], wait=False)  # reverse before it arrives
        time.sleep(0.8)
        assert (read(pos_sts), read(in_sts)) == (0, 0)
    finally:
        proc.terminate()
        proc.wait(10)


def test_in_cmd_zero_retracts(ca):
    # So a plain ophyd EpicsSignal (read In-Sts, write Cmd:In-Cmd) drives it
    proc = spawn([str(HERE / "screen_ioc.py")])
    try:
        cmd_in, in_sts, pos_sts = ca.get_pvs(
            S + "Cmd:In-Cmd", S + "In-Sts", S + "Pos-Sts", timeout=10)
        for pv in (cmd_in, in_sts, pos_sts):
            pv.wait_for_connection(timeout=60)
        cmd_in.write([1], wait=False)
        assert wait_for(lambda: read(in_sts) == 1, timeout=2)
        cmd_in.write([0], wait=False)
        assert wait_for(lambda: read(pos_sts) == 2, timeout=0.5)
        assert wait_for(lambda: read(pos_sts) == 0 and read(in_sts) == 0, timeout=2)
    finally:
        proc.terminate()
        proc.wait(10)
