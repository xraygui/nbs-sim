# nbs-sim sim control: implementation plan

Nov 21, 2026 · @Jamie

## Summary

Build a uniform way to switch simulated effects on and off, and to drive them over time, in nbs-sim: the caproto-based EPICS simulator for NSLS-II "NBS" beamlines. Effects are named behaviours of sim devices, such as a beam dump, a vacuum leak, sample charging or (later) mirror contamination. Each effect gets Channel Access (CA) PVs under a `SIMCTL:` prefix. A config file chooses which start on, and a CLI and a scenario runner change them while the sim runs. The point is testing AI agents and plans that operate a beamline. A script or a "chaos" agent injects faults on a schedule, and an injection log lets a scorecard measure how fast the operator noticed.

**How to use this document.** It is written to be executed without access to the original authors. Read the Codebase context section first, then the Design contract, which is the part other work depends on: keep names and formats exactly as given unless they conflict with the code, and record any deviation in the docs. Do the Steps in order; each ends with tests and a done-when. A companion plan, *nbs-sim beam positioning*, builds on this one and uses its `Effect` API.

**Scope.** nbs-sim only (Python, caproto). No changes to bluesky, ophyd or real-beamline code. No live beamline or running pods are touched: all testing uses local processes on isolated CA ports.

## Codebase context

Repository: `github.com/xraygui/nbs-sim`, branch `develop` at `2ef955f` (or later). Read `docs/sim-overhaul-plan.md` and `docs/sim-overhaul-handoff.md` in the repo first: they describe the beam map IOC, the SDK and the plugin system this builds on.

**How the sim runs.** `nbs-sim --startup-dir DIR` (`src/nbs_sim/beamline.py:main`) reads `DIR/devices.toml` (the beamline's real device list) and `DIR/sim_conf.toml` (`[loaders]` maps real classes to sim classes, and `[devices]` gives per-device sim options). It merges them with `nbs_core.autoconf.generate_device_config` and builds every device with `nbs_sim.load.createIOCDevice(key, info, parent=beamline)`. Each sim device is a caproto `PVGroup`. Its PVs are merged into `beamline.pvdb`, and one caproto server serves them all. `--process NAME` runs only the devices with `_process = NAME`, as an extra process. The main process also serves the beamline's own PVs.

**Pieces this plan touches:**

| File | What is there now |
| --- | --- |
| `src/nbs_sim/beamline.py` | `Beamline(BeamlineModel, PVGroup)`: holds devices, `pvdb`, `beam_available` PV (write 0 to dump the beam), `current_func()` (sawtooth ring current, 0 when dumped), `intensity_func()`, sample helpers. `main()` is the CLI. |
| `src/nbs_sim/load.py` | `createIOCDevice`: resolves `_target`, drops `_`-prefixed keys, calls `cls(prefix, parent=parent, **info)`, merges `device.pvdb` into `parent.pvdb`, sets `device.beam_node` from `_node`. |
| `src/nbs_sim/devices/vacuum.py` | `VacuumGauge` with `P:Raw-I` (reading) and `P:Sim-SP` (sim-only base pressure: raise it to fake a leak); `InterlockedGateValve` closes when its gauge is above `trip_above`. |
| `src/nbs_sim/devices/signals.py` | `RingCurrent` serves `parent.current_func()` every 0.1 s. |
| `src/nbs_sim/devices/detectors.py` | Detector kinds i0, sc, ref, i1; `_noise_factor()` uses the sample's `noise` column (per-sample counting-noise multiplier). |
| `src/nbs_sim/samples.py`, `devices/manipulator.py` | `SampleMap`, `ChargingModel` (per-spot charging baseline for samples with a `charging` column), manipulator `Sim:SampleID` and `Sim:Overlap` PVs. |
| `src/nbs_sim/beam_map/` | The beam map IOC (`nbs-map-ioc`). `mapfile.py` has the TOML condition syntax `{ pv = "...", gt = 1 }` (ops `eq ne lt le gt ge`, or `between = [lo, hi]`) as `Condition` with `.holds(x)`; reuse it for scenario triggers. `ioc.py` shows how to build a pvdb directly from caproto `Channel*` objects with read-only access, and a `Char` channel for long strings. |
| `tests/` | pytest. `tests/sim/test_vacuum.py` builds a `Beamline` and devices in-process with no CA; `tests/beam_map/conftest.py` spawns IOCs as subprocesses on isolated CA ports (copy its `CA_ENV` and `_spawn`). |

**Today's ad-hoc fault knobs** (to migrate onto effects, keeping the old PVs working): `SIM:beam_available` (0 = beam dumped), `<gauge>:P:Sim-SP` (fake leak), and closing the front-end shutter to stand in for a dump.

**PV naming gotcha.** EPICS clients split a PV name at its first `.` into record and field (`rec.VAL`). Never put `.` in a PV name. Effect names use dots in config and the CLI (`mir1.carbon`), but `:` in PVs (`SIMCTL:mir1:carbon:Enable`).

## Environment, branch and working rules

**Setup.**

```bash
git clone https://github.com/xraygui/nbs-sim.git && cd nbs-sim
git switch -c t/sim-control origin/develop
pixi install -e test          # or: pip install -e ".[dev]" in a Python 3.11+ venv
pixi run -e test test         # baseline: all existing tests must pass before you start
```

nbs-sim depends on `caproto`, `numpy`, `scipy`, `nbs-core` and `nbs-bl` (all on PyPI; the lock pins caproto 1.3.0 and nbs-bl 0.3.0). Earlier work ran the tests against a caproto fork, branch `no_macros`, because stock caproto mishandles PV names containing `{` in some paths. If baseline tests fail on such names, ask Jamie for the fork (see open items) and run with `PYTHONPATH=<fork>:src`.

**CA isolation.** Any test or manual check that starts an IOC must use isolated ports and loopback only, so it can never see or disturb a real or running sim IOC:

```bash
export EPICS_CA_AUTO_ADDR_LIST=NO EPICS_CA_ADDR_LIST=127.255.255.255 \
       EPICS_CAS_BEACON_ADDR_LIST=127.255.255.255 \
       EPICS_CA_SERVER_PORT=26064 EPICS_CA_REPEATER_PORT=26065
```

New test packages pick their own port pair (for example `tests/simctl/` on 27064/27065), as `tests/beam_map/conftest.py` does.

**Rules.**

- Work only on branch `t/sim-control`, based on `develop`. Commit in small steps with clear messages; end each message with `Task: sim-control`. Don't add a `Claude-Session:` trailer.
- Never push to `develop` or `master`, and never force-push, reset or amend shared branches. Push `t/sim-control` only if Jamie has said to. Otherwise hand over a `git bundle` or the branch.
- Don't run anything against real beamlines or Jamie's running pods. No `podman`/`docker` commands are needed.
- Keep old behaviour unless an effect is switched: with no effects file, the sim must behave exactly as on `develop`, and all existing tests keep passing.
- Sim device code may import caproto, numpy, scipy and `nbs_sim`, never ophyd or bluesky.
- When a choice isn't settled here, pick the simplest option that keeps the contract, and note it in `docs/sim-control.md` under "Decisions".

## Design contract

Other plans and tools depend on these names and formats. Copy this section into `docs/sim-control.md` in the repo as the reference.

### Effects

An **effect** is a named, documented behaviour owned by one sim device (or by the beamline itself). Its full name is `<owner>.<effect>`, where `<owner>` is the device key from devices.toml/sim\_conf.toml (for example `es_pressure`, `psh7`, `manipulator`), or `beam` for the `Beamline`. An effect has:

- `enable`: on or off. Off must mean the device behaves exactly as it would without the effect.
- Zero or more **parameters**, each with a name (lower snake case), default, units, description and optional min and max. They can be changed at any time, enabled or not.
- An optional **state**: one number that says what the effect is doing now, with units (for example the current carbon thickness in nm).

**Default state = what `develop` does today.** New faults default to off. Effects that wrap behaviour that is already always on (sample charging) default to on with neutral parameters.

### PVs

All effect PVs live under `SIMCTL:`, are served by the process that owns the effect, and never contain `.`:

| PV | Type | Meaning |
| --- | --- | --- |
| `SIMCTL:<owner>:<effect>:Enable` | int 0/1, writable | on or off |
| `SIMCTL:<owner>:<effect>:<param>` | double, writable | one per parameter; writes are clamped to min and max |
| `SIMCTL:<owner>:<effect>:State` | double, read-only | only if the effect declares a state |
| `SIMCTL:<owner>:<effect>:ChangedAt` | double, read-only | Unix time of the last change to Enable or a parameter |
| `SIMCTL:<process>:Manifest` | char array (up to 65536 bytes), read-only | JSON listing every effect this process owns |
| `SIMCTL:<process>:Seed` | int, writable | writing reseeds the process's random number generators, for repeatable scenarios |

`<process>` is `main` for plain `nbs-sim` and the `--process` name otherwise. Manifest JSON:

```json
{"process": "main", "effects": [
  {"name": "es_pressure.leak", "owner": "es_pressure", "pv_prefix": "SIMCTL:es_pressure:leak:",
   "description": "Gauge reads a fixed high pressure, as a vacuum leak",
   "enable": false,
   "params": [{"name": "pressure", "default": 1e-5, "units": "Torr", "min": 0, "max": null,
               "description": "Pressure read while leaking"}],
   "state": {"units": "Torr", "description": "Current reading"}}
]}
```

### Effects file and presets

An optional `sim_effects.toml` in the startup dir sets starting states. It is a separate file, so `sim_conf.toml` parsing is untouched. Order of application, last wins: code defaults, then the chosen preset, then `[effects]`, then the CLI flags `--effects-preset NAME` (or env `NBS_SIM_EFFECTS_PRESET`) and `--effects FILE` (another path).

```toml
preset = "clean"

[presets.clean]                # nothing on beyond the defaults

[presets.composition-run2]
"manipulator.charging" = { enable = true, scale = 1.0 }

[presets.leaky-endstation]
"es_pressure.leak" = { enable = true, pressure = 5e-6 }

[effects]                      # overrides on top of the preset
"beam.dump" = { enable = false }
```

An effect name that no device in this process owns gets a warning listing the known names, not an error, since it may belong to another process. A bad parameter name or value for a known effect is an error at startup.

### CLI: `nbs-sim-ctl`

A console script talking CA only:

```text
nbs-sim-ctl list [--json]                       # effects of all processes, from their manifests
nbs-sim-ctl status                              # enabled effects with parameters and state
nbs-sim-ctl get es_pressure.leak                # enable, params, state of one effect
nbs-sim-ctl enable es_pressure.leak [pressure=5e-6]
nbs-sim-ctl disable es_pressure.leak
nbs-sim-ctl set es_pressure.leak pressure=2e-6
nbs-sim-ctl seed 42
```

Processes: `main` by default, more with `--process NAME` (repeatable) or `--startup-dir DIR` (reads the `_process` values in `DIR/sim_conf.toml`). Every write goes to the injection log when `--log FILE` or `NBS_SIM_INJECTION_LOG` is set. Errors name the PV and the process.

### Scenario file and runner: `nbs-sim-scenario`

`nbs-sim-scenario validate FILE` checks a scenario against the live manifests. `nbs-sim-scenario run FILE [--log PATH] [--dry-run] [--time-scale X]` plays it. `--time-scale 10` runs 10 times faster, for tests.

```toml
[scenario]
name = "dump-and-leak"
description = "Beam dump at 10 s, refill at 20 s, endstation leak when the sample is rotated"
processes = ["main"]
seed = 42                 # optional: written to SIMCTL:<process>:Seed at start
preset = "clean"          # optional: applied at start
restore = true            # optional: on exit or Ctrl-C, disable what the scenario enabled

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

Steps run in order. Each has exactly one trigger (`at`, `after` or `when`) and at least one of `set` or `put`. An `at` already in the past fires at once and is logged as late.

### Injection log

JSON Lines, one object per event, written by both the runner and the CLI:

```json
{"t": "2026-11-21T17:40:03.123Z", "t_rel": 10.002, "source": "scenario", "scenario": "dump-and-leak",
 "step": 1, "event": "set", "effect": "beam.dump", "values": {"enable": 1},
 "pvs": {"SIMCTL:beam:dump:Enable": 1}, "ok": true, "error": null}
```

`event` is one of `start`, `set`, `put`, `late`, `timeout`, `restore`, `end` or `abort`. `t_rel` is seconds since the scenario started (null from the CLI). A scorecard joins this log with the agent's own log by time.

## Step-by-step implementation

Commit after each step with its tests passing, and run the whole suite each time.

### Step 1. The effect core: `src/nbs_sim/effects.py`

Pure library code with no device changes.

- `Param(name, default, units="", description="", min=None, max=None)`.
- `Effect(name, description, params=(), state_units=None, state_description="", default_enable=False, on_change=None)`. Attributes and methods:
  - `owner` and `full_name` (`owner.name`), set on registration.
  - `enabled` (bool) and `get(param)` (float), reading the live channel values.
  - `async set(enable=None, **params)`, for in-process changes (writes the channels).
  - `async set_state(x)`.
  - `on_change(effect, changed: dict)`, an optional coroutine called after any change from CA or in-process.
  - `describe()` returns the manifest entry.
- Channels: build them as caproto `ChannelInteger` and `ChannelDouble` objects directly, as `beam_map/ioc.py` does. Clamp parameter writes in an overridden `verify_value`, update `ChangedAt` and call `on_change`. Move the `_ReadOnly` channel classes from `beam_map/ioc.py` to a small shared `src/nbs_sim/channels.py` and import them from both.
- `EffectRegistry(process="main")`:
  - `register(owner, effect)` raises on a duplicate full name or a name containing `.` or `:`.
  - `collect(device_key, device)` registers every `Effect` in `device.sim_effects` (a list the device fills in `__init__`; absent means none).
  - `apply(settings: dict)`.
  - `names()`.
  - `pvdb()` returns all effect channels plus `SIMCTL:<process>:Manifest` and `:Seed`.
  - `add_reseed(callback)`, for devices with their own `numpy.random.Generator`. A Seed write also calls `numpy.random.seed`.
- `load_effects_file(path, preset=None) -> dict[str, dict]` resolves preset and `[effects]` into one settings dict. `parse_duration("1h30m") -> 5400.0` lives here too, for the runner.

Tests, in `tests/simctl/test_effects.py` (no CA needed; use `asyncio.run`, as `tests/sim/test_vacuum.py` does):

- Clamping, `ChangedAt` and `on_change`.
- Manifest JSON round trip.
- No `.` in any PV name.
- Duplicate names are rejected.
- Preset then `[effects]` precedence.
- Duration parsing.

### Step 2. Wire the registry into nbs-sim

- `Beamline.__init__` (`beamline.py`) creates `self.effects = EffectRegistry(process or "main")` before `loadFromConfig`. After `configure_beamline()` it registers the beamline's own effects (Step 3), applies the settings and does `self.pvdb.update(self.effects.pvdb())`. It also gains a constructor argument `effects_settings=None`.
- `createIOCDevice` (`load.py`) calls `parent.effects.collect(device_key, device)` after building the device, when the parent has `effects`.
- `main()` gains `--effects FILE` and `--effects-preset NAME` (env `NBS_SIM_EFFECTS_PRESET`). By default it reads `<startup-dir>/sim_effects.toml` if present, and passes the result to `Beamline`.
- Unknown effect names: log a warning listing `effects.names()`. Bad parameters: raise `ValueError` at startup.

Tests: build a `Beamline` in-process with a `VacuumGauge`, as in `test_vacuum.py`, plus a tmp `sim_effects.toml`. Check that settings apply, an unknown name warns (`caplog`), a bad parameter raises, and the `SIMCTL:main:Manifest` PV is in `pvdb`. All existing tests still pass with no effects file.

### Step 3. Move the existing knobs onto effects (behaviour unchanged by default)

- **`beam.dump`** (owner `beam`, registered by `Beamline`):
  - Parameter `refill_after_s` (default 0, meaning stay dumped until disabled). State: ring current in mA.
  - `current_func()` returns 0 while it is enabled.
  - Keep `SIM:beam_available` working in both directions: writing 0 enables `beam.dump`, writing 1 disables it, and toggling the effect writes `beam_available`.
  - With `refill_after_s > 0`, a task disables the effect after that many seconds.
- **`<gauge>.leak`** (`VacuumGauge`):
  - Parameters `pressure` (Torr, default 1e-5, min 0) and `ramp_s` (default 0: a step; otherwise a log-linear ramp from the base to `pressure`). State: the current reading.
  - Disabling returns to the base pressure. `P:Sim-SP` keeps working unchanged.
- **`manipulator.charging`** (`ManipulatorBase`, only when it has a `sample_file`):
  - Default enabled. Parameter `scale` (default 1) multiplies every sample's `charging` strength.
  - Disabled means a baseline of 0. Thread it through `SampleMap.charging_baseline`.

Tests:

- A dump through the effect zeroes `current_func()` and sets `beam_available` to 0, and the reverse works.
- Refill timing works (patch the clock or use a short time).
- Leak step and ramp work.
- Charging disabled removes the baseline from `Beamline.sample_yield`.
- `tests/sim/test_beam_available.py` and `test_vacuum.py` pass untouched.

### Step 4. First new faults (all default off)

- **`<shutter>.stuck`** (`SSTShutter`, and through it `InterlockedGateValve`): while enabled, open and close commands are ignored. Parameter `error` (0 or 1, default 1): with 1, `Err-Sts` reads 1 while stuck.
- **`<detector>.frozen`** (the `Intensity` class from `make_intensity_class` in `devices/detectors.py`): the value stops updating and holds its last reading.
- **`<detector>.offset`**: parameter `value` (signal units, default 0), added before noise, like a dark current.

Tests: each in-process, in the style of `test_vacuum.py`.

### Step 5. The CLI: `nbs-sim-ctl`

- Code in `src/nbs_sim/simctl/cli.py` (argparse), registered in `pyproject.toml` `[project.scripts]` as `nbs-sim-ctl = "nbs_sim.simctl.cli:main"`. Use `caproto.threading.client.Context` with a 2 s timeout.
- Resolve `owner.effect` names through the manifests (never build PV names blindly). An unknown name errors with the list of known ones.
- Shared logger in `src/nbs_sim/simctl/log.py` (`InjectionLog(path)`, `.event(**fields)`), used by the CLI and the runner.
- **Integration test fixture** `tests/simctl/startup/` (see the fixture below). A conftest spawns `python -m nbs_sim.beamline --startup-dir tests/simctl/startup` on ports 27064/27065, like `tests/beam_map/conftest.py`. Tests: `list`, `enable`/`set`/`disable` of `es_pressure.leak` reflected in `T_SIM:es_pressure:P:Raw-I`, and log lines written.

```toml
# tests/simctl/startup/devices.toml
[psh7]
_target = "nbs_bl.devices.EPS_Shutter"
_group = "shutters"
prefix = "T_SIM:psh7:"
name = "psh7"
shutter_type = "PH"
openval = 0
closeval = 1

[es_pressure]
_target = "ophyd.EpicsSignalRO"
_group = "vacuum"
prefix = "T_SIM:es_pressure:P:Raw-I"
name = "es_pressure"

[i0]
_target = "nbs_bl.devices.ophScalar"
_group = "detectors"
prefix = "T_SIM:i0:"
name = "i0"

[ring_current]
_target = "ophyd.EpicsSignalRO"
_group = "signals"
prefix = "T_SIM:Real-I"
name = "ring_current"
```

```toml
# tests/simctl/startup/sim_conf.toml
[loaders]
"ophScalar" = "nbs_sim.devices.detectors.GenericDetector"
"EPS_Shutter" = "nbs_sim.devices.shutters.SSTShutter"

[devices]
i0 = { kind = "i0" }
ring_current = { _target = "nbs_sim.devices.signals.RingCurrent" }
es_pressure = { _target = "nbs_sim.devices.vacuum.VacuumGauge", prefix = "T_SIM:es_pressure:", base = 1e-8 }
```

These mirror the claude-pods profile's files, which run in production today. If `generate_device_config` needs something they lack, compare with that profile's files, reproduced in the appendix of the beam positioning plan.

### Step 6. The scenario runner: `nbs-sim-scenario`

- Code in `src/nbs_sim/simctl/scenario.py`, with console script `nbs-sim-scenario = "nbs_sim.simctl.scenario:main"`. Subcommands `validate` and `run`.
- Split it into a pure parser and validator (`Scenario.from_toml(data)` checks one trigger per step, known keys and durations) and an executor that takes an injectable clock and CA client: `get(pv)`, `put(pv, value)` and `wait_for(condition, timeout)`.
- Make the map condition parser public: rename `beam_map.mapfile._condition` to `parse_condition`, keeping the old name as an alias, and use it for `when`.
- `--time-scale` divides every wait. `restore = true` disables, on `end`, `abort` (SIGINT/SIGTERM) or failure, every effect the scenario enabled.
- Example `examples/scenarios/dump-and-leak.toml`: the scenario from the contract, but with the `when` step on `T_SIM:` PVs so it runs against the test fixture.

Tests:

- Unit tests with a fake clock and a fake client: ordering, `after` timing, `late`, `timeout`, and `restore` on abort.
- Integration test: run the example at `--time-scale 20` against the fixture sim. Check that `T_SIM:Real-I` went to 0 and came back, the gauge read at least 5e-6, and the log holds `start`, the `set` events in order, and `end`.

### Step 7. Docs and examples

- `docs/sim-control.md`: the design contract (above), a "how to add an effect to a device" example of about 15 lines (use `VacuumGauge.leak`), and the Decisions list.
- `examples/sim_effects.toml` with the three presets above.
- A README section linking to both.

## Acceptance and open items

**Done when all of these hold** on branch `t/sim-control`:

- [ ] With no `sim_effects.toml`, every test that passes on `develop` passes, and the sim serves the same PVs plus only `SIMCTL:` ones.
- [ ] `nbs-sim-ctl list` against the fixture sim shows `beam.dump`, `es_pressure.leak`, `psh7.stuck`, `i0.frozen` and `i0.offset`, with parameters and units.
- [ ] Writing `SIM:beam_available` and toggling `beam.dump` stay in sync in both directions.
- [ ] `nbs-sim-scenario run examples/scenarios/dump-and-leak.toml --time-scale 20 --log out.jsonl` finishes, and `out.jsonl` holds `start`, each `set` in order, and `end`. With `restore = true`, every effect is off afterwards.
- [ ] The same scenario with the same `seed` gives the same detector readings at the same scenario times (within the CA update rate).
- [ ] `docs/sim-control.md`, the examples and the README section exist. Every deviation from this plan is listed under Decisions.
- [ ] Hand-over note: the commit list, how to run the tests, and anything left undone.

**Out of scope here** (later work builds on this): optics effects such as mirror carbon, undulator detuning and beam drift (see *nbs-sim beam positioning*); serving `SIMCTL:` on a separate CA port; any bluesky or agent-side integration.

**Open items for Jamie** (the implementer should ask, not guess):

- [ ] The URL of the caproto `no_macros` fork, if the baseline tests need it.
- [ ] Whether the agent may push `t/sim-control` to `github.com/xraygui/nbs-sim`, or should hand over a bundle.
- [ ] Any more effects wanted in Step 4 (for example a motor that stalls, or a detector that reads 0).
