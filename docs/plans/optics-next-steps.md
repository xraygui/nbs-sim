# Optics next steps: E (effects), C (screens and cameras), F (mono dispersion)

Written 2026-11-30, after Steps A, B and D were done on `t/xrt-optics` (nbs-sim and claude-pods). Order agreed with Jamie: **E, then C, then F.** This replaces those parts of `docs/plans/beam-positioning-plan.md`, which predates the decisions below.

## Where things stand (read first)

- **Reference doc:** `docs/beam-optics.md`, especially its Decisions list. The feasibility study is in `docs/xrt-optics-feasibility.md`.
- **Optics IOC:** `nbs-optics-ioc` (`nbs_sim.optics.ioc`), a separate process and its own claude-pods pod (`optics-ioc`).
  - The beam map IOC never imports optics. It picks up clipping only through the sim overlay: node `transmission` lists, e.g. `NBS_OPTICS:m3:Transmission`.
  - Real operations run the map IOC with no optics at all.
- **Backends:**
  - `linear`: numpy, used as the oracle in tests.
  - `xrt`: xrt 2.0 as a library, in a spawned worker. xrt's own `DynamicBeamline` is not used.
  - Signs are tested in all four mirror orientations. Roll is right-handed about the downstream axis; the xrt backend passes −ρ.
- **Engine shape:**
  - `resolve(layout, values)` turns input values into per-element state tuples.
  - The backend's `compute(sstate, states)` and `collect()` produce an `OpticsResult`: `nodes`, `transmission`, `profiles`, `elements` and `rays`.
  - The xrt backend re-traces from the first element whose state tuple changed.
- **Step D, the beam at the sample:**
  - A marker with `rays = true` publishes `NBS_OPTICS:<marker>:Rays`: flat 5-tuples x, x′, y, y′, w in the beam frame, with w as a fraction of the source.
  - The sim manipulator (`beam_rays`, `beam_frame`, `bar_spectrum` in `sim_conf`) traces them with `nbs_sim.beam_on_sample` onto the bar and sample rectangles.
  - sc is the mixture of what the rays hit; i1 is the miss fraction.
  - `Sim:Fractions`, `Sim:Overlap` and `Sim:SampleID` refresh every 0.2 s. Detector reads compute hits on demand.
  - Rays travel +y in manipulator coordinates, the only direction consistent with `SampleMap.locate`'s facing rule.
- **claude-pods layout** (`startup/beam_optics.sim.toml`, xrt):
  - Effective source 0.363 mm × 0.20 mrad.
  - Toroidal M1 (1 m long, f 10.12 m) at 25 m images the source at **42 m** (marker `int_focus` on node `gv_mono`, 0.58 mm FWHM).
  - Toroidal M3 at 45 m (f 2.187 / 2.155 m) puts a **~1 mm FWHM waist at the sample** (50 m).
  - `fs1` and `fs_es` are screen elements with no devices yet, on nodes `m1` and `es_chamber`. claude-pods' `beam_map.toml` has no screen nodes.
  - Steering at the sample: M1 pitch about 0.41 mm per 0.01 mrad; M3 pitch 0.5 mm per 0.05 mrad.
- **Sim effects API** (`nbs_sim.effects`, `SIMCTL:` PVs, `nbs-sim-ctl`, `nbs-sim-scenario`) is integrated; see `docs/sim-control.md`. The e2e harness (claude-pods `t/e2e-harness`) uses scenario packs.
- **Testing:**
  - Full suite: claude-pods qs env plus the caproto `no_macros` fork on `PYTHONPATH` (`pip install --no-deps --target <dir> git+https://github.com/cjtitus/caproto.git@no_macros`).
  - xrt tests: the worktree's `.venv-xrt`, which has xrt, softioc, the caproto fork, pytest and nbs-bl 0.3.4 installed `--no-deps`.
  - IOC tests use CA ports 28064/28065 on loopback.
  - The test dirs have no `__init__`, so keep test module names unique.
- **Live pods:**
  - Take `claude-pods/.pods-lock` and check `qserver status` is idle before any restart or fault (memory note `pods-check-queue-before-disrupting`).
  - Record each deploy in `~/work/xraygui/STAGE`.
  - The main checkouts sit on `t/xrt-optics`, because Jamie's uncommitted ring-mode `on_when` edit needs the enum-name conditions.
  - The queueserver and GUI were started before the mirror axes became float PVs; restart them before plan-level mirror tests.

## Step E: optics effects

**Goal:** scriptable optics faults for alignment tests and e2e scenarios, e.g. "notice the beam drifting and re-steer".

**Where:** the optics IOC gets its own `EffectRegistry(process="optics")`, serving `SIMCTL:optics:Manifest` and `SIMCTL:optics:Seed`. Follow how the sim's registries are built in sim-control (Step 1 of `docs/plans/sim-control-plan.md` and `docs/sim-control.md`).

**Mechanism:** effects modify the *resolved* state before the backend sees it. Add hooks in `engine.resolve()`, or a wrapper, so both backends get faults for free.
- Mirror effects add to that element's `dpitch`.
- Source effects add a centroid offset. The source currently has no offset input: add `(dx, dxp, dy, dyp)` to the source state tuple. In the linear backend, add them to the particles. In the xrt backend, add them to the shone beam's positions and directions after the shine, without re-shining.
- Time-dependent effects (drift, jitter) need the IOC loop to mark the beam dirty periodically while they're on. Add a `tick()` that returns True when something changed.

| Effect | Parameters (defaults) | Behaviour | State reported |
| --- | --- | --- | --- |
| `<mirror>.thermal_drift` | `max_urad` 20, `tau_s` 600, `ref_current_ma` 400 | Pitch offset relaxes toward `max_urad · I / ref` while beam is on, back toward 0 when off, with time constant `tau_s`. I is the ring current (`NBS_SIM:Real-I`; add it as an optics input when the effect exists) | offset, µrad |
| `source.orbit_step` | `dx_mm`, `dy_mm`, `dxp_mrad`, `dyp_mrad` (0) | Fixed source centroid offset while enabled | none |
| `source.orbit_jitter` | `sigma_x_mm`, `sigma_y_mm` 0.005, `period_s` 1 | Seeded random centroid offset, redrawn every period (use `SIMCTL:optics:Seed`) | current dx, mm |
| `<mirror>.pitch_backlash` | `width_urad` 5 | Effective pitch follows the readback only outside a deadband; a reversal at first does nothing | effective − readback, µrad |
| `<screen>.burn` | `depth` 0.5, `x_mm`, `y_mm`, `radius_mm` 0.3 | Multiplies the screen profile by `1 − depth·exp(−r²/2R²)`. Later the camera bridge scales its image the same way | none |

**Rules:** with every effect off, output must be bit-identical to now; test it. Each effect gets an engine unit test on both backends where relevant. Add one CA integration test that toggles an effect through `nbs-sim-ctl` (or the `SIMCTL:` PVs) against a spawned optics IOC.

**Scenario:** `examples/scenarios/m1-drift.toml` turns on `m1.thermal_drift` at 10 s and steps the orbit at 60 s, run with `--time-scale 20`. The injection log and the `NBS_OPTICS:m1:CenX` (fs1) history must agree. Also add claude-pods `scenarios/` entries and, if Jamie agrees, an e2e pack: "beam drifting: notice it in i0 or sc and re-steer M1".

**Done when:** the effects are listed in `nbs-sim-ctl list`, the off-state is identical, and the scenario passes offline. Then a live check: lock, idle check, restart optics-ioc.

## Step C: screens, cameras and slits at the intermediate focus

> **Status (2026-11-30):** part 1 (screens, cameras via pvaDriver, the multimesh reference ladder) is built on `t/optics-cameras`: see `docs/plans/2026-11-30-cameras-multimesh-design.md` and `beam-optics.md`. The 42 m slit and apertures are deferred.

**Screen device** (`nbs_sim.devices.screens.Screen`, modelled on `SSTShutter`):
- PVs `Cmd:In-Cmd`, `Cmd:Out-Cmd`, `In-Sts` (1 = in) and `Pos-Sts` (0 out, 1 in, 2 moving), with `move_time` (default 2 s). Register it in the `nbs_sim.devices` entry point.
- **claude-pods:**
  - Add nodes `fs1` (upstream `m1`, `blocked_when In-Sts eq 1`) and `fs_es` (upstream `gv_es`) to `beam_map.toml`, and move the layout's screen elements onto them. This touches `beam_map.toml`, where Jamie has an uncommitted edit: ask him to commit it first.
  - Add `devices.toml` entries (an `ophyd.EpicsSignal` on `In-Sts`, `write_pv` `Cmd:In-Cmd`, until nbs-bl has a screen class) and `sim_conf` devices.
  - The layout's `inserted` condition and the map's `blocked_when` read the same PV.

**Camera.** Pick one approach and confirm it with Jamie:
1. **adsim Peaks bridge** (`nbs-sim-adsim-bridge`), as in the original plan. It drives a real simDetector (`prjemian/synapps`, as HAXPES runs) in Peaks mode from the screen's moments:
   - `PeakStartX/Y` from the centroid, `PeakWidthX/Y` from σ, `Gain` from flux × exposure (clipped), `Noise` a fixed floor.
   - `Gain` = 0 with the screen out, no beam, or the spot off the sensor. It never writes `Acquire` or plugin settings.
   - Read ADSimDetector's `simDetector.cpp` (`computePeaksArray`) first, to match how Gain, GainX/Y, PeakWidth and PeakVariation combine and whether width is σ or FWHM.
   - Limit: a single Gaussian spot.
   - claude-pods needs an adsim container added.
2. **A real image from the rays** (now possible): give screens `rays = true` too, and have the camera build its image from the ray bundle or the screen `Profile`. Clipped and non-Gaussian spots, slit edges and burns all come out right.
   - It needs a driver that takes external frames: pvaDriver (publish an NTNDArray via p4p) or ADURL (write image files). (Corrected 2026-11-30: both `pvaDriverApp` and `URLDriverApp` are built in the stock prjemian image, with all common plugins, so no custom image is needed.)
   - It fits better with realistic slit tests.

Either way, bluesky stays plain areaDetector, and Stats is what plans use. Open question from the original plan: whether agents get PNG images through `nbs-cli` or only Stats.

**Beam-defining slit at the intermediate focus** (needed for realistic slit tests; Jamie's motivation for the ~1 mm waist):
- Add a four-blade sim slit device (an existing `FMBOQuadSlits` or `QuadSlits` sim class, or a new one) near 42 m.
- Add a `slit` element at `s = 42` (on node `gv_mono`, or a new map node) driven by its blade readbacks, and route its transmission through the overlay list.
- Closing it then trims the source image that M3 projects onto the sample: a sharper, smaller spot and less flux. That's the test Jamie wants.
- The rays already carry the geometry, so no new physics is needed.

**Also worth adding** (Jamie noticed nothing clips downstream of M3): `aperture` elements for beam pipes at flanges and bellows (e.g. ±10–20 mm), and an i0 mesh frame aperture at the es_chamber entrance. Optionally add a `pipe` element type (a bore from `s1` to `s2`, checked at N points) to both backends.

**Done when:**
- Inserting fs1 blocks downstream (map Reason names it) and its Profile, Stats or camera image show the spot.
- Moving M1 pitch moves the camera spot by the predicted pixels.
- Closing the 42 m slit shrinks the sample spot and the flux, as predicted.

## Step F: mono dispersion and geometric bandwidth (optional)

- **Grating element:** flat-mirror terms in its plane (vertical for the claude mono) plus `u' += D·δ` (layout key `dispersion_mrad`).
  - With xrt, prefer a real xrt grating (`VLSLaminarGrating`/`BlazedGrating`) over the fitted D.
  - The source then needs a real bandwidth: `bandwidth_rel` in the layout. xrt's source would need `distE="normal"` instead of lines, and the linear backend's δ column must be used.
- **Exit slit:** a `slit` element at the intermediate focus (42 m in claude-pods), driven by the `eslit` gap (µm → mm, centred at 0). It coincides with the beam-defining slit of Step C; decide with Jamie whether one device plays both roles.
- **Bandwidth at the mono:** `2.355 · E · rms(δ of survivors)`, behind `[optics] bandwidth_from_optics = false` (default). `ExitSlit`'s formula stays in charge until Jamie switches it.
  - With the flag on, remove the overlay's eslit transmission and bandwidth inputs to avoid double counting. The optics IOC would publish `<node>:Bandwidth` for the overlay to read.
- **Tests:**
  - Bandwidth grows linearly with gap above a floor set by source size.
  - A calibration constant matches `ExitSlit` at 50 µm and 285 eV.
  - Energy changes re-trace from the source; it's already incremental for the other elements.

## Open items to raise with Jamie

- Commit his `beam_map.toml` ring-mode edit (needed before Step C's map nodes).
- The camera route: Peaks bridge vs. a real image from the rays.
- An aluminium/oxide `bar_spectrum` CSV for the sim manipulator (it falls back to the generic all_edges spectrum).
- Rebuilding the sim image with xrt and an nbs-sim that has `nbs-optics-ioc`, so optics-ioc and map-ioc stop needing `--dev` and the pip install at start.
- Integration of `t/xrt-optics` (nbs-sim, claude-pods) into agent-dev, which needs his OK.
- Whether `beam_map` should move out of nbs-sim for real operations (nbs-bl or its own package). It's separate from optics.
