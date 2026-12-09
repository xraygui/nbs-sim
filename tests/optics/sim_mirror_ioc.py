"""Serve one sim FMB hexapod mirror (M1 PVs), a plain hexapod mirror, plain
FakePositioners, a Wiener channel, and a mirror and quad slits with starting positions, for test_sim_mirrors. Startup hooks run when served,
which is where a broken putter shows up."""

from caproto.server import PVGroup, SubGroup, run

from nbs_sim.devices.mirrors import FMBHexapodMirror, HexapodMirror
from nbs_sim.devices.motors import FakePositioner
from nbs_sim.devices.slits import FMBOQuadSlits
from nbs_sim.devices.wiener_ps import WienerPSChannel


class Extra(PVGroup):
    plain = SubGroup(FakePositioner, prefix="TEST:plain")
    mode = SubGroup(FakePositioner, prefix="TEST:Phs:Mode", value=2)  # as SSTEPU
    hexapod = SubGroup(HexapodMirror, prefix="TEST:hex:")
    wiener = SubGroup(WienerPSChannel, prefix="TEST:HV:u300}", low_limit=0,
                      high_limit=3000)


if __name__ == "__main__":
    db = dict(FMBHexapodMirror("XF:07IDA-OP{Mir:M1").pvdb)
    # starting positions, as sim_conf.toml [devices] gives them
    db.update(FMBHexapodMirror("TEST:{Mir:M4", positions={"pitch": 2.504, "x": 27.4}).pvdb)
    db.update(FMBOQuadSlits("TEST:{Slt:01-Ax:", positions={"top": 5, "bottom": -5, "inboard": -4,
                                                           "outboard": 4},
                            user_limits=[-15, 15]).pvdb)
    db.update(Extra("").pvdb)
    run(db)
