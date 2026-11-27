"""Writable input PVs for examples/claude-optics, for the optics IOC tests."""

from caproto import ChannelDouble, ChannelInteger
from caproto.server import run

D, I = ChannelDouble, ChannelInteger
pvdb = {
    # beam map conditions (all open, branch_es selected)
    "NBS_SIM:Real-I": D(value=400.0),
    "NBS_SIM:fe_shutter:Pos-Sts": I(value=0),
    "NBS_SIM:fs1:In-Sts": I(value=0),
    "NBS_SIM:gv_mono:Pos-Sts": I(value=0),
    "XF:07ID1-OP{Mir:M3ABC-Ax:X}Mtr_MON": D(value=0.0),
    "NBS_SIM:psh7:Pos-Sts": I(value=0),
    "NBS_SIM:gv_es:Pos-Sts": I(value=0),
    "NBS_SIM:fs_es:In-Sts": I(value=0),
    # sim overlay
    "NBS_SIM:eslit:transmission": D(value=1.0),
    "XF:07ID1-OP{Mono:PGM1-Ax::ENERGY_MON": D(value=500.0),
    "NBS_SIM:eslit:Resolution": D(value=0.1),
    # optics layout
    "XF:07IDA-OP{Mir:M1-Ax:P}Mtr_MON": D(value=0.0),
    "XF:07IDA-OP{Mir:M1-Ax:X}Mtr_MON": D(value=0.0),
    "XF:07IDA-OP{Mir:M1-Ax:R}Mtr_MON": D(value=0.0),
    "XF:07ID1-OP{Mir:M3ABC-Ax:P}Mtr_MON": D(value=0.0),
    "XF:07ID1-OP{Mir:M3ABC-Ax:Y}Mtr_MON": D(value=0.0),
    "XF:07IDA-OP{Slt:FE-Ax:T}Mtr.RBV": D(value=5.0),
    "XF:07IDA-OP{Slt:FE-Ax:B}Mtr.RBV": D(value=-5.0),
    "XF:07IDA-OP{Slt:FE-Ax:I}Mtr.RBV": D(value=-5.0),
    "XF:07IDA-OP{Slt:FE-Ax:O}Mtr.RBV": D(value=5.0),
}

if __name__ == "__main__":
    run(pvdb)
