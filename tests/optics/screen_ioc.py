"""Serve a sim Screen (move_time 0.3 s) as TSCREEN:, for test_screen_ioc."""

from caproto.server import run

from nbs_sim.devices.screens import Screen

if __name__ == "__main__":
    s = Screen("TSCREEN:", move_time=0.3)
    run(s.pvdb)
