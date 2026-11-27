"""A ring current and an enum ring mode PV, for test_map_enum_ioc."""

from caproto import ChannelDouble, ChannelEnum
from caproto.server import run

pvdb = {
    "NBS_SIM:Real-I": ChannelDouble(value=450.0),
    "SR-OPS{}Mode-Sts": ChannelEnum(
        value="Operations", enum_strings=["Operations", "Setup", "Failure"]),
}

if __name__ == "__main__":
    run(pvdb)
