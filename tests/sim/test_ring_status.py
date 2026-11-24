import asyncio

import pytest

from nbs_sim.beamline import Beamline
from nbs_sim.devices.signals import RING_MODES, RingStatus
from nbs_sim.load import createIOCDevice

PV = "SR-OPS{}Mode-Sts"


def make(**kwargs):
    ioc = Beamline(config={"devices": {}, "groups": {}, "roles": {}}, prefix="SIM:")
    info = {"_target": "nbs_sim.devices.signals.RingStatus", "prefix": PV, **kwargs}
    dev = createIOCDevice("ring_status", info, parent=ioc)
    # Devices are loaded with the beamline; this one comes after, so serve
    # its effect PVs as configure_effects would
    ioc.pvdb.update(ioc.effects.pvdb())
    return ioc, dev


def test_serves_the_prefix_as_an_enum():
    ioc, dev = make()
    assert isinstance(dev, RingStatus)
    pv = ioc.pvdb[PV]
    assert pv.enum_strings == RING_MODES
    assert pv.value == "Operations"
    assert "SIMCTL:ring_status:mode:Enable" in ioc.pvdb
    assert "ring_status.mode" in ioc.effects.effects


def test_beam_dump_reads_failure_and_refill_restores():
    ioc, dev = make()

    async def run():
        await dev.update()
        assert dev.status.value == "Operations"
        await ioc.dump.set(enable=True)
        await dev.update()
        assert dev.status.value == "Failure"
        assert dev.mode_effect.state == RING_MODES.index("Failure")
        await ioc.dump.set(enable=False, refill_ramp_s=0)
        await dev.update()
        assert dev.status.value == "Operations"
        # SIM:beam_available = 0 is the same dump
        await ioc.beam_available.write(0)
        await dev.update()
        assert dev.status.value == "Failure"

    asyncio.run(run())


def test_mode_effect_and_dump_wins():
    ioc, dev = make()

    async def run():
        await dev.mode_effect.set(enable=True, mode=RING_MODES.index("Maintenance"))
        assert dev.status.value == "Maintenance"
        await ioc.dump.set(enable=True)
        await dev.update()
        assert dev.status.value == "Failure"
        await ioc.dump.set(enable=False, refill_ramp_s=0)
        await dev.update()
        assert dev.status.value == "Maintenance"
        await dev.mode_effect.set(enable=False)
        assert dev.status.value == "Operations"

    asyncio.run(run())


def test_custom_modes():
    modes = ["Operations", "Unscheduled Ops", "Setup", "Failure", "Shutdown"]
    ioc, dev = make(modes=modes, mode="Unscheduled Ops")
    assert ioc.pvdb[PV].enum_strings == tuple(modes)
    assert dev.current_mode() == "Unscheduled Ops"
    with pytest.raises(ValueError, match="Bogus"):
        make(modes=modes, failure="Bogus")
    with pytest.raises(ValueError, match="Setup"):
        make(modes=["Operations", "Failure"])


def test_modes_are_the_nsls2_modes():
    # As nbs-agents' beamline-assistant skill spells them
    assert RING_MODES == (
        "Operations", "Unscheduled Ops", "Decay Mode Ops", "Beamline Studies",
        "Setup", "Accel Studies", "Failure", "Maintenance", "Shutdown",
    )


def test_refill_ramps_the_current_and_reads_setup():
    ioc, dev = make()

    async def run():
        await ioc.dump.set(enable=True)
        await dev.update()
        assert dev.status.value == "Failure"
        await ioc.dump.set(enable=False, refill_ramp_s=0.4)
        await asyncio.sleep(0.1)
        await dev.update()
        assert dev.status.value == "Setup"
        assert ioc.refilling()
        frac = ioc.refill_fraction()
        assert 0.1 < frac < 0.6
        assert 0 < ioc.current_func() < 0.6 * 500
        await asyncio.sleep(0.4)
        await dev.update()
        assert dev.status.value == "Operations"
        assert not ioc.refilling() and ioc.current_func() >= 450

    asyncio.run(run())


def test_dump_during_refill_reads_failure_and_starts_over():
    ioc, dev = make()

    async def run():
        await ioc.dump.set(enable=True, refill_ramp_s=0.4)
        await ioc.dump.set(enable=False)
        await asyncio.sleep(0.3)
        await ioc.dump.set(enable=True)
        await dev.update()
        assert dev.status.value == "Failure" and ioc.current_func() == 0.0
        await ioc.dump.set(enable=False)
        await asyncio.sleep(0.1)
        await dev.update()
        assert dev.status.value == "Setup" and ioc.refill_fraction() < 0.6

    asyncio.run(run())


def test_refill_reads_setup_whatever_the_mode_effect_says():
    ioc, dev = make()

    async def run():
        await dev.mode_effect.set(enable=True, mode=RING_MODES.index("Maintenance"))
        await ioc.dump.set(enable=True, refill_ramp_s=0.3)
        await ioc.dump.set(enable=False)
        await dev.update()
        assert dev.status.value == "Setup"
        await asyncio.sleep(0.35)
        await dev.update()
        assert dev.status.value == "Maintenance"

    asyncio.run(run())
