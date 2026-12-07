"""A writable rays PV (flat 5-tuples), for test_manip_rays_ioc."""

from caproto import ChannelDouble
from caproto.server import run

if __name__ == "__main__":
    run({"TRAYS:Rays": ChannelDouble(value=[0.0] * 5, max_length=50000)})
