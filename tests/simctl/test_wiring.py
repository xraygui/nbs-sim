"""The effect registry in a Beamline, and the knobs moved onto effects."""

import asyncio
import logging
import time

import pytest

from nbs_sim.beamline import Beamline

from .conftest import needs_no_macros

GAUGE = {"_target": "nbs_sim.devices.vacuum.VacuumGauge", "prefix": "T:es_pressure:",
         "base": 1e-8, "_group": "vacuum"}


def make_ioc(settings=None, **config):
    return Beamline(config=dict(config), prefix="SIM:", effects_settings=settings)


def test_settings_apply_and_simctl_pvs_are_served():
    ioc = make_ioc({"es_pressure.leak": {"enable": True, "pressure": 2e-6}},
                   es_pressure=GAUGE)
    gauge = ioc.devices["es_pressure"]
    assert gauge.leak.enabled and gauge.leak.get("pressure") == 2e-6
    assert "SIMCTL:main:Manifest" in ioc.pvdb
    assert "SIMCTL:main:Seed" in ioc.pvdb
    assert "SIMCTL:es_pressure:leak:Enable" in ioc.pvdb
    assert "SIMCTL:beam:dump:Enable" in ioc.pvdb
    assert all("." not in pv for pv in ioc.pvdb if pv.startswith("SIMCTL:"))


def test_unknown_effect_warns(caplog):
    with caplog.at_level(logging.WARNING):
        make_ioc({"mir1.carbon": {"enable": True}}, es_pressure=GAUGE)
    assert "mir1.carbon" in caplog.text
    assert "es_pressure.leak" in caplog.text


def test_bad_parameter_raises():
    with pytest.raises(ValueError, match="presure"):
        make_ioc({"es_pressure.leak": {"presure": 1e-6}}, es_pressure=GAUGE)


def test_no_settings_changes_nothing():
    ioc = make_ioc(es_pressure=GAUGE)
    assert not ioc.dump.enabled
    assert ioc.beam_available.value == 1
    assert not ioc.devices["es_pressure"].leak.enabled


def test_extra_process_has_no_beam_effects():
    ioc = Beamline(config={}, prefix="SIM:", process="slow")
    assert "beam.dump" not in ioc.effects.names()
    assert "SIMCTL:slow:Manifest" in ioc.pvdb


# beam.dump

def test_dump_effect_empties_the_ring_and_tracks_beam_available():
    ioc = make_ioc()

    async def run():
        await ioc.dump.set(enable=True)
        assert ioc.current_func() == 0.0
        assert ioc.beam_available.value == 0
        await ioc.dump.set(enable=False)
        assert ioc.current_func() > 0
        assert ioc.beam_available.value == 1

    asyncio.run(run())


def test_beam_available_writes_toggle_the_dump():
    ioc = make_ioc()

    async def run():
        await ioc.beam_available.write(0)
        assert ioc.dump.enabled and ioc.current_func() == 0.0
        await ioc.beam_available.write(1)
        assert not ioc.dump.enabled and ioc.current_func() > 0

    asyncio.run(run())


def test_dump_refills_after_the_delay():
    ioc = make_ioc()

    async def run():
        await ioc.dump.set(enable=True, refill_after_s=0.2)
        assert ioc.current_func() == 0.0
        await asyncio.sleep(0.4)
        assert not ioc.dump.enabled
        assert ioc.beam_available.value == 1 and ioc.current_func() > 0

    asyncio.run(run())


def test_dump_from_settings_syncs_at_startup():
    ioc = make_ioc({"beam.dump": {"enable": True}})
    assert ioc.current_func() == 0.0
    asyncio.run(ioc.effects.startup())
    assert ioc.beam_available.value == 0


# <gauge>.leak

def test_leak_step_and_disable():
    ioc = make_ioc(es_pressure=GAUGE)
    gauge = ioc.devices["es_pressure"]

    async def run():
        await gauge.leak.set(enable=True, pressure=5e-6)
        assert gauge.target() == 5e-6
        assert 4e-6 < gauge.reading() < 6e-6
        await gauge.leak.set(enable=False)
        assert gauge.target() == 1e-8

    asyncio.run(run())


def test_leak_ramp_is_log_linear():
    ioc = make_ioc(es_pressure=GAUGE)
    gauge = ioc.devices["es_pressure"]

    async def run():
        await gauge.leak.set(enable=True, pressure=1e-4, ramp_s=100)

    asyncio.run(run())
    gauge._leak_start = time.monotonic() - 50
    assert gauge.target() == pytest.approx(1e-6, rel=1e-3)
    gauge._leak_start = time.monotonic() - 500
    assert gauge.target() == pytest.approx(1e-4)


def test_sim_sp_still_works():
    ioc = make_ioc(es_pressure=GAUGE)
    gauge = ioc.devices["es_pressure"]
    asyncio.run(gauge.base.write(3e-7))
    assert gauge.target() == 3e-7


# manipulator.charging



@needs_no_macros
def test_charging_effect_scales_and_disables():
    from nbs_sim.devices.manipulator import Manipulator

    manip = Manipulator("T:m:", sample_file="x.csv")
    assert manip.charging_effect.enabled
    assert manip.charging_scale() == 1.0
    asyncio.run(manip.charging_effect.set(scale=0.5))
    assert manip.charging_scale() == 0.5
    asyncio.run(manip.charging_effect.set(enable=False))
    assert manip.charging_scale() == 0.0
    assert Manipulator("T:n:").charging_effect is None


@needs_no_macros
def test_charging_disabled_removes_the_baseline():
    class Map:
        def spectrum(self, *args):
            return 1.0

        def charging_baseline(self, *args):
            return 0.25

        def locate(self, *pos):
            return ("s1", 0.0, 0.0)

    from nbs_sim.devices.manipulator import Manipulator

    ioc = make_ioc()
    manip = Manipulator("T:m:", sample_file="x.csv")
    manip.sample_map = Map()
    manip.locate_sample = lambda: ("s1", 0.0, 0.0)
    ioc.primary_manipulator = manip
    assert ioc.sample_yield(280, fwhm=0) == 1.25
    asyncio.run(manip.charging_effect.set(scale=2))
    assert ioc.sample_yield(280, fwhm=0) == 1.5
    asyncio.run(manip.charging_effect.set(enable=False))
    assert ioc.sample_yield(280, fwhm=0) == 1.0


def test_re_enabling_a_leak_keeps_its_ramp():
    ioc = make_ioc(es_pressure=GAUGE)
    gauge = ioc.devices["es_pressure"]
    asyncio.run(gauge.leak.set(enable=True, ramp_s=100))
    gauge._leak_start = time.monotonic() - 500
    asyncio.run(gauge.leak.set(enable=True, pressure=2e-5))
    assert gauge.target() == pytest.approx(2e-5)


def test_re_enabling_a_dump_keeps_its_refill_timer():
    ioc = make_ioc()

    async def run():
        await ioc.dump.set(enable=True, refill_after_s=0.3)
        task = ioc._refill_task
        await asyncio.sleep(0.1)
        await ioc.dump.set(enable=True)
        assert ioc._refill_task is task
        await asyncio.sleep(0.35)
        assert not ioc.dump.enabled

    asyncio.run(run())
