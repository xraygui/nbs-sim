"""SRS570 sim: the amplifier sensitivity the IOC starts with comes from sim_conf."""

import asyncio

import pytest

from nbs_sim.devices.srs570 import SRSADCFactory


def make(**kwargs):
    return SRSADCFactory("SIM:ADC:", srs_prefix="SIM:SR570:", kind="sc", **kwargs)


def run_startup(det):
    """Run the value PV's startup hook, as the IOC does when it starts."""
    prop = type(det).value
    asyncio.run(prop.pvspec.startup(det, det.value, None))


def test_default_sensitivity_unchanged():
    det = make()
    run_startup(det)
    assert det.srs570.gain_num.value == "1"
    assert det.srs570.gain_unit.value == "pA/V"


def test_sens_settings_applied_at_startup():
    det = make(sens_num=2, sens_unit="uA/V")
    run_startup(det)
    assert det.srs570.gain_num.value == "2"
    assert det.srs570.gain_unit.value == "uA/V"


def test_bad_sensitivity_rejected():
    with pytest.raises(ValueError, match="sens_unit"):
        make(sens_unit="kA/V")
    with pytest.raises(ValueError, match="sens_num"):
        make(sens_num=3)


def test_updates_fast_enough_for_short_dwells():
    """sst-base's ADC averages the Volt updates that arrive during an exposure
    (it waits at most twice the exposure); a 0.1 s dwell must see several."""
    assert type(make()).period <= 0.05
