# Sim control: effects, `nbs-sim-ctl` and scenarios

nbs-sim devices have named **effects**: behaviours such as a beam dump, a
vacuum leak or a stalled motor that can be switched on and off, and tuned,
while the sim runs. Each effect has Channel Access PVs under `SIMCTL:`. A
`sim_effects.toml` sets the starting state, `nbs-sim-ctl` changes effects by
hand, and `nbs-sim-scenario` plays a timed script of changes. Both tools write
an injection log, so a scorecard can measure how fast an operator (or an
agent) noticed each fault.

This file is the reference for names and formats. The plan it implements is
`docs/plans/sim-control-plan.md`; deviations from it are listed under
[Decisions](#decisions).

## Effects

An effect's full name is `<owner>.<effect>`. The owner is the device key from
devices.toml/sim_conf.toml (`es_pressure`, `psh7`), `beam` for the beamline
itself, or `<device>.<subgroup>` for an effect on part of a device (the
manipulator's motors: `manipulator.x.stall`). An effect has:

- `enable`: on or off. Off means the device behaves as if the effect didn't
  exist.
- Zero or more **parameters**: name, default, units, description, optional
  min and max. They can be changed whether or not the effect is on.
- An optional **state**: one number saying what the effect is doing now.

New faults default to off. Effects that wrap behaviour that was already always
on (sample charging) default to on with neutral parameters.

### Catalogue

| Effect | Owner | Params | State | What it does |
| --- | --- | --- | --- | --- |
| `beam.dump` | Beamline (main process only) | `refill_after_s` (s, 0 = stay dumped), `refill_ramp_s` (s, default 30) | ring current, mA | Ring current goes to 0. In sync with `SIM:beam_available` both ways. When the dump ends, the current ramps linearly from 0 back to its normal value over `refill_ramp_s` (0: at once). |
| `<ring_status>.mode` | `RingStatus` (main process) | `mode` (index into its `modes`) | mode index the PV reads | The ring status PV (the device's prefix, e.g. `SR-OPS{}Mode-Sts`) reads `modes[mode]` instead of its default mode. Whatever this effect says, the PV reads `failure` ("Failure") while `beam.dump` is on or `SIM:beam_available` is 0, and `setup` ("Setup") while the ring refills after it. |
| `<gauge>.leak` | `VacuumGauge` | `pressure` (Torr, default 1e-5), `ramp_s` (s, 0 = step) | reading, Torr | Gauge reads `pressure`, at once or on a log-linear ramp from the base. Interlocked gate valves trip as usual. `P:Sim-SP` still works. |
| `manipulator.charging` | `ManipulatorBase` with a `sample_file` | `scale` (default 1) | | Default **on**. Scales every sample's charging baseline; off means no baseline. |
| `<shutter>.stuck` | `SSTShutter`, `InterlockedGateValve` | `error` (0/1, default 1) | | Open and close commands (and a gate valve's interlock) are ignored; with `error` 1, `Err-Sts` reads 1. |
| `<detector>.frozen` | detectors from `make_intensity_class` | | | The reading stops updating and holds its last value. |
| `<detector>.offset` | detectors from `make_intensity_class` | `value` (signal units) | | Added to the signal before noise, like a dark current. |
| `<motor>.stall` | every `FakeMotor` (and subclasses) | `fraction` (0-1, default 0), `hang` (0/1) | | Each move stops after `fraction` of the distance. With `hang` 0 the move ends there (DMOV=1, RBV short of VAL, no retry); with `hang` 1 the motor keeps reporting moving until STOP, a new target, or the stall is disabled (then the move resumes). Switched on mid-move, the motor stalls where it is. |
| `<motor>.encoder_offset` | every `FakeMotor` | `offset` (EGU) | true position, EGU | Silent loss of encoder position: the readback stays put while the true position is `readback - offset`. Sim physics (manipulator, slits) uses the true position. |

Motors inside a device are named by their subgroup:
`manipulator.x.stall`, `manipulator.r.encoder_offset`.

### PVs

All served by the process that owns the effect; no PV name contains `.`
(EPICS reads it as a field), so the owner's dots become `:`.

| PV | Type | Meaning |
| --- | --- | --- |
| `SIMCTL:<owner>:<effect>:Enable` | int 0/1, writable | on or off |
| `SIMCTL:<owner>:<effect>:<param>` | double, writable | one per parameter; writes are clamped to min and max |
| `SIMCTL:<owner>:<effect>:State` | double, read-only | only if the effect has a state |
| `SIMCTL:<owner>:<effect>:ChangedAt` | double, read-only | Unix time of the last change to Enable or a parameter |
| `SIMCTL:<process>:Manifest` | char array (≤ 65536 bytes), read-only | JSON: every effect this process owns, and the effects file's presets |
| `SIMCTL:<process>:Seed` | int, writable | writing reseeds the process's random number generators |

`<process>` is `main` for plain `nbs-sim`, else the `--process` name.

Manifest:

```json
{"process": "main",
 "effects": [
  {"name": "es_pressure.leak", "owner": "es_pressure", "pv_prefix": "SIMCTL:es_pressure:leak:",
   "description": "Gauge reads a high pressure, as a vacuum leak",
   "enable": false,
   "params": [{"name": "pressure", "default": 1e-05, "units": "Torr", "min": 0, "max": null,
               "description": "Pressure read while leaking"}, ...],
   "state": {"units": "Torr", "description": "Current reading"}}],
 "presets": {"clean": {}, "leaky-endstation": {"es_pressure.leak": {"enable": true, "pressure": 5e-06}}}}
```

`enable` in the manifest is the default, not the live value; read
`...:Enable` for that.

## Effects file and presets

An optional `sim_effects.toml` in the startup dir sets starting states (see
`examples/sim_effects.toml`). Order, last wins: code defaults, the chosen
preset, `[effects]`. The preset is `--effects-preset NAME` (or
`NBS_SIM_EFFECTS_PRESET`), else the file's own `preset`. `--effects FILE`
reads another file instead.

```toml
preset = "clean"

[presets.clean]                # nothing on beyond the defaults

[presets.leaky-endstation]
"es_pressure.leak" = { enable = true, pressure = 5e-6 }

[effects]                      # overrides on top of the preset, key by key
"beam.dump" = { enable = false }
```

An effect no device in this process owns gets a warning listing the known
names (it may belong to another process). A bad parameter name or value for
a known effect stops the sim at startup.

## `nbs-sim-ctl`

```text
nbs-sim-ctl list [--json]                       # effects of all processes, from their manifests
nbs-sim-ctl status                              # enabled effects with parameters and state
nbs-sim-ctl get es_pressure.leak                # enable, params, state of one effect
nbs-sim-ctl enable es_pressure.leak [pressure=5e-6]
nbs-sim-ctl disable es_pressure.leak
nbs-sim-ctl set es_pressure.leak pressure=2e-6
nbs-sim-ctl seed 42
nbs-sim-ctl misalign random --seed 7 [--size pitch=0.1] [--cap roll=0.5] [--save truth.json]
nbs-sim-ctl misalign show
nbs-sim-ctl misalign clear
```

It talks to `main`, plus `--process NAME` (repeatable) or the `_process`
values in `--startup-dir DIR`. `--optional-process NAME` adds a process only
if its manifest answers (a warning otherwise), e.g. the optics IOC's
`optics`, which claude-pods' `simctl` task always passes.

`misalign` drives the optics IOC's `<mirror>.misalign` effects (see
`docs/beam-optics.md`, "Mirror misalignment and scoring"): `random` draws
one Gaussian offset per mirror axis from the seed, in effect-name then axis
order, redrawn while beyond the cap (the parameter's max, from the layout's
`misalign_cap`, or a tighter `--cap`: the IOC clamps writes to the layout
cap, so a larger `--cap` is refused); sigma is `--size` or half the cap.
Caps and sizes must be positive and name a known axis. It writes the
parameters, then `Enable`, and `--save` writes `{seed, offsets, caps,
sizes}` as JSON. `clear` disables every misalign effect and zeroes it. Names are resolved through the manifests; an
unknown name lists the known ones. Errors name the PV and process. Writes go
to the injection log with `--log FILE` or `NBS_SIM_INJECTION_LOG`.

## Scenarios: `nbs-sim-scenario`

```text
nbs-sim-scenario validate FILE
nbs-sim-scenario run FILE [--log PATH] [--dry-run] [--time-scale X]
```

`validate` checks the file, then checks its effects, parameters, preset and
PVs against the running sims. `run` validates, then plays it. `--time-scale
10` runs 10 times faster; `--dry-run` logs the steps without waiting or
writing. The time scale also divides effect parameters in seconds (a
leak's `ramp_s`, a dump's `refill_after_s`), so the faults inside the sim
speed up too; the log's `values` keep the scenario's numbers and its `pvs`
the scaled ones written.

```toml
[scenario]
name = "dump-and-leak"
description = "Beam dump at 10 s, refill at 20 s, endstation leak when the sample is rotated"
processes = ["main"]
seed = 42                 # optional: written to SIMCTL:<process>:Seed at start
preset = "clean"          # optional: applied at start
restore = true            # optional: on exit, Ctrl-C or failure, disable what the scenario enabled

[[step]]
at = "10s"                # since start; plain seconds or "90s", "15m", "1h30m"
set = { "beam.dump" = { enable = true } }

[[step]]
after = "10s"             # since the previous step fired
set = { "beam.dump" = { enable = false } }

[[step]]
when = { pv = "NBS_SIM:manipulator:SampTh}Mtr.RBV", gt = 40 }   # beam map condition syntax
timeout = "5m"            # optional: log a timeout and go on to the next step
set = { "es_pressure.leak" = { enable = true, pressure = 5e-6 } }
put = { "NBS_SIM:psh7:Cmd:Cls-Cmd" = 1 }                         # optional raw PV writes
```

Steps run in order. Each has exactly one trigger (`at`, `after` or `when`)
and may have `set` and `put`; `set` is applied before `put`, and within
an effect the parameters are written before `Enable`. An `at` already more
than 0.5 s in the past fires at once and is logged as `late`. A `when` that
times out skips its step's actions. A failed write aborts the scenario.

A step with neither `set` nor `put` only waits (logged as `wait`). The
scenario ends when its last step fires, and `restore` then switches off what
it turned on, so end with a wait when a fault should play out first:

```toml
[[step]]
at = "1m"
set = { "beam.dump" = { enable = true, refill_after_s = 180 } }

[[step]]                  # the dump switches itself off after 180 s
when = { pv = "SIMCTL:beam:dump:Enable", eq = 0 }
```

`examples/scenarios/dump-and-leak.toml` runs against the test fixture sim:

```bash
nbs-sim --startup-dir tests/simctl/startup &
nbs-sim-scenario run examples/scenarios/dump-and-leak.toml --time-scale 20 --log out.jsonl
```

## Injection log

JSON Lines, one object per event, from both tools:

```json
{"t": "2026-11-21T17:40:03.123Z", "t_rel": 10.002, "source": "scenario", "scenario": "dump-and-leak",
 "step": 1, "event": "set", "effect": "beam.dump", "values": {"enable": 1},
 "pvs": {"SIMCTL:beam:dump:Enable": 1}, "ok": true, "error": null}
```

`event` is one of `start`, `set`, `put`, `wait`, `late`, `timeout`,
`restore`, `end` or `abort`. `t_rel` is real seconds since the scenario started (null from the
CLI). `step` is 0 for the seed and preset at start. A scorecard joins this
log with the agent's own log by `t`.

## Adding an effect to a device

Create the `Effect` in `__init__`, list it in `self.sim_effects`, and read it
where the device computes its values. `createIOCDevice` registers it under
the device key; effects on subgroups are found too. From `VacuumGauge`:

```python
from nbs_sim.effects import Effect, Param

class VacuumGauge(PVGroup):
    def __init__(self, prefix, base=1e-8, jitter=0.05, parent=None, **kwargs):
        super().__init__(prefix, parent=parent)
        ...
        self.leak = Effect(
            "leak", "Gauge reads a high pressure, as a vacuum leak",
            params=[Param("pressure", 1e-5, "Torr", "Pressure read while leaking", min=0)],
            state_units="Torr", state_description="Current reading",
            on_change=self._leak_changed,   # optional: called after any change
        )
        self.sim_effects = [self.leak]

    def target(self):
        if not self.leak.enabled:
            return float(self.base.value)
        return self.leak.get("pressure")

    @pressure.scan(period=1.0)
    async def pressure(self, instance, async_lib):
        value = self.reading()
        await instance.write(value=value)
        await self.leak.set_state(value)
```

Prefer reading `effect.enabled` and `effect.get(param)` where the device
computes; use `on_change` (a function or coroutine taking `(effect,
changed)`) only for things that must happen at the moment of change, such as
starting a timer. Effects set from the effects file call `on_change` when the
server starts. A device with an `rng` attribute (a `numpy.random.Generator`)
gets a new one, derived from the seed and its name, on every Seed write: use
it for noise so seeded scenarios repeat.

## Decisions

Choices the plan left open, and deviations from it:

1. **Subgroup owners.** Effects on a device's subgroups (the manipulator's
   motors) have owner `<device>.<subgroup>`, so names have more than one dot
   (`manipulator.x.stall`, PVs `SIMCTL:manipulator:x:stall:...`). The effect
   name is after the last dot.
2. **Motor faults** (added at Jamie's request): `<motor>.stall` and
   `<motor>.encoder_offset` on every `FakeMotor`. The plan's "detector reads
   0" was not added. Physics in the sim process uses
   `FakeMotor.true_position()`; anything reading motor PVs over CA (the beam
   map IOC's conditions and physics inputs) sees the reported readback.
   `encoder_offset`'s state is the true position, if a consumer needs it.
3. **`stuck` gate valves** ignore their interlock too: a stuck valve doesn't
   close when the gauge trips.
4. **Presets over CA.** The manifest has a `presets` key with the effects
   file's presets, and a scenario's `preset` is resolved from the manifests
   of its processes, so the runner needs no startup dir. Applying a preset
   resets every effect of those processes to its default, then applies the
   preset. A preset no sim knows is a validation error.
5. **Restore** disables the effects that the scenario's steps or preset
   switched on from off and that are still on; it doesn't restore
   parameters, and doesn't touch effects that were already on.
6. **Repeatable runs.** Devices keep their own `numpy` generators (`rng`),
   reseeded from `(seed, crc32(owner))`; a Seed write also seeds the global
   `numpy.random` and restarts the ring current's 300 s sawtooth. Two runs
   with the same seed see the same noise draws; readings still differ by the
   few milliseconds of scan phase between runs (about 1e-5 relative for i0).
   The Seed PV reads 0 until written.
7. **Leak ramp** runs from `P:Sim-SP` and starts when the leak is enabled;
   changing `ramp_s` mid-ramp rescales it, keeping that start. A disabled
   `manipulator.charging` doesn't accumulate dose either.
8. **Timing details.** `beam.dump`'s state updates every 0.5 s and a gauge's
   every 1 s. `t_rel` is real (not scaled) seconds; the `start` event records
   `time_scale` and `dry_run`. In a dry run `when` steps are not evaluated.
9. **`--effects-preset` without an effects file** is an error.
   `nbs-sim-ctl --process NAME` adds to `main` rather than replacing it.
10. **Manifest size.** The manifest is compact JSON and must fit in 65536
    bytes, or the sim won't start. Each sim motor adds about 1 KB (its two
    effects); the claude-pods profile is about 14 KB and the largest profile
    checked (rsoxs) about 44 KB. C-based CA clients need
    `EPICS_CA_MAX_ARRAY_BYTES` raised above the manifest's size to read it;
    the caproto-based tools here don't.
11. **Rewriting a value is not a change.** Writing `Enable` or a parameter
    with the value it already has doesn't call `on_change` or touch
    `ChangedAt`, so re-enabling a leak keeps its ramp and re-enabling a dump
    keeps its refill timer. A scenario's restore only switches off effects
    that were off before the scenario switched them on.
12. **`beam.dump` lives in the main process only**; extra processes still
    serve their own `Manifest` and `Seed`.
13. **caproto.** The manipulator's PV names contain `}`, which stock caproto
    1.3.0 can't expand; the sim containers install
    `git+https://github.com/cjtitus/caproto.git@no_macros`. Tests that build
    a manipulator skip on stock caproto; run them with the fork on
    `PYTHONPATH`.
