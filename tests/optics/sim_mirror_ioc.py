"""Serve one sim FMB hexapod mirror (M1 PVs), for test_sim_mirrors."""

from caproto.server import run

from nbs_sim.devices.mirrors import FMBHexapodMirror

if __name__ == "__main__":
    run(FMBHexapodMirror("XF:07IDA-OP{Mir:M1").pvdb)
