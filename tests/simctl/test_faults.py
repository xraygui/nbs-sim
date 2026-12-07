"""Step 4 faults: shutter.stuck, detector frozen/offset, motor stall and
encoder_offset."""

import asyncio
import types

import numpy as np

from nbs_sim.devices.detectors import make_intensity_class
from nbs_sim.devices.motors import FakeMotor
from nbs_sim.devices.shutters import SSTShutter
from nbs_sim.effects import EffectRegistry
from nbs_sim.load import createIOCDevice

from .conftest import needs_no_macros
from .test_wiring import GAUGE, make_ioc

ASYNC_LIB = types.SimpleNamespace(library=asyncio)


# shutter.stuck

def test_stuck_shutter_ignores_commands_and_flags_an_error():
    shutter = SSTShutter("T:psh7:", delay=0)

    async def run():
        await shutter.opn.write(1)
        assert shutter.state.value == 0
        await shutter.stuck.set(enable=True)
        assert shutter.error.value == 1
        await shutter.cls.write(1)
        assert shutter.state.value == 0
        await shutter.stuck.set(error=0)
        assert shutter.error.value == 0
        await shutter.stuck.set(enable=False)
        await shutter.cls.write(1)
        assert shutter.state.value == 1 and shutter.error.value == 0

    asyncio.run(run())


def test_stuck_gate_valve_ignores_the_interlock():
    ioc = make_ioc(es_pressure=GAUGE)
    valve = createIOCDevice(
        "gv_es",
        {"_target": "nbs_sim.devices.vacuum.InterlockedGateValve", "prefix": "T:gv_es:",
         "gauge": "es_pressure", "trip_above": 1e-6, "openval": 0, "closeval": 1},
        parent=ioc,
    )
    ioc.devices["gv_es"] = valve
    gauge = ioc.devices["es_pressure"]
    assert "gv_es.stuck" in ioc.effects.names()

    async def run():
        await valve.stuck.set(enable=True)
        await gauge.pressure.write(value=2e-6)
        await valve.check_interlock()
        assert valve.state.value == 0 and valve.interlock.value == 1
        await valve.stuck.set(enable=False)
        await valve.check_interlock()
        assert valve.state.value == 1

    asyncio.run(run())


# detector frozen and offset

class Flat(make_intensity_class("I")):
    async def _read(self):
        return 10.0


def test_frozen_detector_holds_its_value():
    det = Flat("T:i0:", noise="gaussian")
    det.sigma = 0

    async def run():
        await det.update()
        assert det.value.value == 10.0
        await det.frozen.set(enable=True)
        det._read = lambda: _coro(99.0)
        await det.update()
        assert det.value.value == 10.0
        await det.frozen.set(enable=False)
        await det.update()
        assert det.value.value == 99.0

    asyncio.run(run())


async def _coro(x):
    return x


def test_offset_is_added_before_noise():
    det = Flat("T:i0:", noise="gaussian")
    det.sigma = 0

    async def run():
        await det.offset.set(enable=True, value=2.5)
        await det.update()
        assert det.value.value == 12.5
        await det.offset.set(enable=False)
        await det.update()
        assert det.value.value == 10.0

    asyncio.run(run())


def test_seed_makes_detector_noise_repeatable():
    det = Flat("T:i0:", noise="poisson")
    reg = EffectRegistry()
    reg.collect("i0", det)
    assert reg.names() == ["i0.frozen", "i0.offset"]

    def draws():
        return [det._add_noise(10.0) for _ in range(20)]

    reg.reseed(42)
    first = draws()
    reg.reseed(42)
    assert draws() == first
    reg.reseed(43)
    assert draws() != first


# motor stall and encoder_offset

def make_motor():
    motor = FakeMotor("T:m1:", velocity=20.0, acceleration=0.0, tick_rate_hz=100.0)
    return motor


async def start(motor):
    await motor.motor.write(0.0)
    task = asyncio.ensure_future(motor.motor.startup(motor.motor, ASYNC_LIB))
    await asyncio.sleep(0.05)
    return task


async def move(motor, target, timeout=2.0):
    fields = motor.motor.field_inst
    await motor.motor.write(target)
    await asyncio.sleep(0.05)
    end = asyncio.get_running_loop().time() + timeout
    while fields.done_moving_to_value.value != 1:
        if asyncio.get_running_loop().time() > end:
            return False
        await asyncio.sleep(0.01)
    return True


def rbv(motor):
    return motor.motor.field_inst.user_readback_value.value


def test_motor_moves_normally_without_effects():
    motor = make_motor()

    async def run():
        task = await start(motor)
        assert await move(motor, 2.0)
        assert rbv(motor) == 2.0
        task.cancel()

    asyncio.run(run())


def test_stall_ends_the_move_short_and_does_not_retry():
    motor = make_motor()

    async def run():
        task = await start(motor)
        await motor.stall_effect.set(enable=True, fraction=0.5)
        assert await move(motor, 2.0)
        assert 0.9 <= rbv(motor) <= 1.1
        await asyncio.sleep(0.2)
        assert 0.9 <= rbv(motor) <= 1.1
        assert motor.motor.value == 2.0
        # A new target moves again, and stalls again
        assert await move(motor, 3.0)
        assert 1.9 <= rbv(motor) <= 2.1
        task.cancel()

    asyncio.run(run())


def test_hung_stall_reports_moving_until_stopped():
    motor = make_motor()
    fields = motor.motor.field_inst

    async def run():
        task = await start(motor)
        await motor.stall_effect.set(enable=True, fraction=0, hang=1)
        assert not await move(motor, 2.0, timeout=0.3)
        assert fields.motor_is_moving.value == 1 and rbv(motor) == 0.0
        await fields.stop.write(1)
        await asyncio.sleep(0.1)
        assert fields.done_moving_to_value.value == 1
        assert motor.motor.value == 0.0
        await asyncio.sleep(0.2)
        assert fields.done_moving_to_value.value == 1
        task.cancel()

    asyncio.run(run())


def test_hung_stall_resumes_when_disabled():
    motor = make_motor()
    fields = motor.motor.field_inst

    async def run():
        task = await start(motor)
        await motor.stall_effect.set(enable=True, fraction=0.5, hang=1)
        assert not await move(motor, 2.0, timeout=0.3)
        await motor.stall_effect.set(enable=False)
        await asyncio.sleep(0.3)
        assert fields.done_moving_to_value.value == 1 and rbv(motor) == 2.0
        task.cancel()

    asyncio.run(run())


def test_encoder_offset_is_silent_and_moves_the_true_position():
    motor = make_motor()

    async def run():
        task = await start(motor)
        assert await move(motor, 2.0)
        await motor.encoder_effect.set(enable=True, offset=0.5)
        assert rbv(motor) == 2.0
        assert motor.true_position() == 1.5
        assert motor.encoder_effect.state == 1.5
        assert await move(motor, 3.0)
        assert rbv(motor) == 3.0 and motor.true_position() == 2.5
        await asyncio.sleep(0.05)
        assert motor.encoder_effect.state == 2.5
        await motor.encoder_effect.set(enable=False)
        assert motor.true_position() == 3.0
        task.cancel()

    asyncio.run(run())


@needs_no_macros
def test_manipulator_physics_uses_the_true_position():
    from nbs_sim.devices.manipulator import Manipulator

    manip = Manipulator("T:manip:")
    ioc = make_ioc()
    ioc.effects.collect("manipulator", manip)
    assert "manipulator.x.encoder_offset" in ioc.effects.names()
    assert "manipulator.r.stall" in ioc.effects.names()
    before = manip.motor_position()
    asyncio.run(manip.x.encoder_effect.set(enable=True, offset=1.5))
    assert manip.motor_position()[0] == before[0] - 1.5
    assert manip.x.motor.field_inst.user_readback_value.value == before[0]
