"""Serve one sim FMB hexapod mirror (M1 PVs), a plain hexapod mirror and a
plain FakePositioner, for test_sim_mirrors. Startup hooks run when served,
which is where a broken putter shows up."""

from caproto.server import PVGroup, SubGroup, run

from nbs_sim.devices.mirrors import FMBHexapodMirror, HexapodMirror
from nbs_sim.devices.motors import FakePositioner


class Extra(PVGroup):
    plain = SubGroup(FakePositioner, prefix="TEST:plain")
    hexapod = SubGroup(HexapodMirror, prefix="TEST:hex:")


if __name__ == "__main__":
    db = dict(FMBHexapodMirror("XF:07IDA-OP{Mir:M1").pvdb)
    db.update(Extra("").pvdb)
    run(db)
