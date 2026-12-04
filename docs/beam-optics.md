# Beam optics in the sim

The optics IOC (`nbs-optics-ioc`, `nbs_sim.optics`) traces the beam through a beamline's optics and serves where the beam is, how big it is, and how much of it the slits and mirrors pass. It runs as its own process, apart from the beam map IOC, which never imports it. This implements Steps A and B of `docs/plans/beam-positioning-plan.md`. It has two tracing backends: a numpy linear model, and xrt ray tracing used as a library. The background and measurements are in `docs/xrt-optics-feasibility.md`.

## Turning it on

Put a `beam_optics.sim.toml` beside `beam_map.toml` and run the optics IOC. The map path is used to check the layout's nodes, and `--layout FILE` names another layout:

```bash
nbs-optics-ioc --map examples/claude-optics/beam_map.toml
python -m nbs_sim.optics.engine --map examples/claude-optics/beam_map.toml \
    --layout examples/claude-optics/beam_optics.sim.toml [--backend xrt]
```

The beam map IOC picks up the geometric clipping only through its sim overlay, which reads the optics IOC's per-node `Transmission` like any other input. A node's `transmission` may be a list of inputs, which multiply:

```toml
# beam_map.sim.toml
[nodes.m3]
transmission = { pv = "NBS_OPTICS:m3:Transmission" }

[nodes.mono]
# includes the exit slit's ramp: an attenuator element in the layout
transmission = { pv = "NBS_OPTICS:mono:Transmission" }
```

Without the optics IOC these PVs are disconnected, which sim mode ignores. Outside sim mode the map IOC reads no overlay at all, so real operations neither run nor see any optics.

For the xrt backend, install the extra (`pip install nbs-sim[xrt]`) and set `[optics] backend = "xrt"`. xrt then runs in a worker process that the optics IOC spawns. Its own EPICS server (`DynamicBeamline`) is not used.

## Layout file

`examples/claude-optics/beam_optics.sim.toml` is a complete example. The schema is in the docstring of `src/nbs_sim/optics/layout.py`.

- `[optics]`: `version = 1`, `backend` (`linear` or `xrt`), `n_particles` (4000), `seed` (1), `update_period_s` (0.1), `profile_bins` (`[nx, ny]`, 64 x 64), `worker` and `prefix` (`NBS_OPTICS:`).
  - `worker` is `auto` (a process for xrt, inline for linear), `inline` or `process`.
- `[source]`: `node`, `s`, `undulator_length_m`, `energy` (an input in eV), `sigma_e = { x_mm, xp_mrad, y_mm, yp_mrad }` and `bandwidth_rel`.
  - The photon size `sqrt(2 lambda L) / 4 pi` and divergence `sqrt(lambda / 2 L)` combine in quadrature with the electron beam, so the beam's size changes with energy.
- `[[element]]`: `name` (no `.`, `:` or spaces), `node` (a map node), `type`, `s` (m), and the type's keys:
  - `mirror`: `plane` (`x` or `y`), `side` (+1 or -1), `theta_mrad`, `length_mm`, `width_mm`, and the inputs `pitch`, `translation`, `roll`, `focal_x_m` and `focal_y_m`. With either focal length set, xrt uses a toroid. `misalign_cap = { pitch, translation, roll }` (motor units, only for inputs the mirror has) limits the mirror's misalign offsets (see "Mirror misalignment and scoring").
  - `slit`: the inputs `top`, `bottom`, `inboard` and `outboard`, as blade edges in beam-frame mm. A missing blade is open.
  - `aperture`: `shape` (`rect` or `ellipse`), `half_x_mm` and `half_y_mm`.
  - `attenuator`: the input `transmission` (required), clipped to [0, 1], a uniform factor on every ray's weight. A disconnected PV counts as 1 unless `default` says otherwise. Use it for any transmission the sim fakes outside the optics (the exit slit's ramp, the multimesh meshes), so the rays, and every camera and manipulator reading them, carry it.
  - `screen`: `inserted` (a map condition), `extent_mm = [xmin, xmax, ymin, ymax]`, `bins` and `blur_mm`.
  - `marker`: an observation point, for example the sample.
- **Inputs** are `{ pv, scale, sign, nominal, default }`, giving the value `sign * scale * (raw - nominal)`, or a fixed `{ value }`. `default` stands in while the PV is unknown. Without one, a mirror input counts as 0 (nominal), a blade as open and the energy as 500 eV.

**Validation.** Every node must be in the map, and element names must be unique. `s` must increase strictly from the source. Each element's node must be the previous element's node or downstream of it, so the elements follow one path of the map. Unknown keys are errors.

## Conventions

The beam frame is z downstream, y up and x outboard. All of it follows the nominal beam, which is always at x = x' = y = y' = 0. Units are s in m, positions in mm and angles in mrad.

A mirror deflects in `plane` toward `side`, by twice its grazing angle. The outgoing frame is the incoming one rotated with the beam. In that frame, on the deflection-plane coordinate u (the other plane is v):

| Input | Effect |
| --- | --- |
| (any mirror) | image inversion: u -> -u, u' -> -u' |
| pitch Δ (+ = larger grazing angle) | u' += side * 2Δ |
| translation d (+ = toward the beam) | u += side * 2d cos θ |
| roll ρ (+ = right-handed about the downstream axis) | v' += side * 2ρ sin θ for plane x, and -side * 2ρ sin θ for plane y |
| focal lengths f_u, f_v (thin lens) | u' -= (u - side * d) / f_u, v' -= v / f_v |
| length L | lost unless \|u_in - side * d\| <= (L/2) sin θ |
| width W | lost unless \|v\| <= W/2 |

These are the linear backend's maps. Every sign and magnitude in the table is tested against xrt's ray tracing (`tests/optics/test_xrt.py`), for both planes and both sides.

## PVs

The optics IOC serves these under its prefix (`NBS_OPTICS:` by default). All are read-only.

| PV | Meaning |
| --- | --- |
| `N:CenX`, `N:CenY` | beam centroid at the exit of node N's last element, mm |
| `N:AngX`, `N:AngY` | centroid angle, mrad |
| `N:SigX`, `N:SigY` | RMS size, mm |
| `N:DivX`, `N:DivY` | RMS divergence, mrad |
| `N:Transmission` | node N's geometric clipping, 0 to 1. The map's overlay multiplies it into the map's own `Transmission` and `Flux` |
| `<screen>:Profile` | ny * nx float waveform, row-major, row 0 at ymin. It sums to the fraction of the source weight on the screen, and is zeros while the screen is out |
| `<screen>:ProfileShape`, `:ProfileExtent`, `:Inserted` | `[ny, nx]`, `[xmin, xmax, ymin, ymax]` (mm), Off/On |
| `Backend`, `ComputeTime` | `linear` or `xrt`; the last computation's time in ms |

Moments and Transmission exist only for nodes with layout elements. As with `SIMCTL:`, they are diagnostics for scoring and debugging, kept out of the agent's view (devices.toml and the KB). A camera would show `Profile` times the screen node's map `Flux`.

## How it runs

- The optics IOC watches the layout's input PVs. An input change only marks the beam dirty.
- A loop recomputes the beam at most every `update_period_s` and writes only the PVs that changed. A profile is rewritten only when its bytes change.
- The linear backend runs inline, in under 3 ms for the example. The xrt backend runs in a spawned worker process, so tracing never blocks CA. The optics IOC sends a snapshot of input values and awaits the result. A dead or hung worker (no answer in 10 s) is restarted on the next update, and the error is logged.
- The xrt backend caches each element's outgoing rays and re-traces from the first element whose resolved inputs changed. It re-traces from the source when the energy changes.

**Measured on grettir** (claude example, 4000 particles, the IOC plus its worker, measured before the split when the engine still ran inside the map IOC, M1 pitch written at 10 Hz for 30 s, as during a continuous scan):

| Backend | Idle | Scanning at 10 Hz |
| --- | --- | --- |
| linear | 0.3% of a core | 7.9% |
| xrt | 0.4% | 16.3% |

## Live trial (claude-pods, 2026-11-27)

This first trial ran before the split, with the optics still inside the map IOC (xrt installed by `map-ioc-start.sh`), and with sim and map-ioc in `--dev`. M1 and M3 moved through their FMB `MOVE_CMD`, as staff would:

| Step | Spot at fs1 | M3 transmission | Sample spot (x / σx / σy) | Sample flux ÷ source |
| --- | --- | --- | --- | --- |
| baseline | -0.024 mm | 0.995 | -0.014 mm / 18.6 µm / 6.1 µm | 0.249 |
| M1 pitch +0.05 mrad | +0.476 | 0.913 | -0.302 / 23.0 / 12.0 | 0.228 |
| M1 pitch +0.10 mrad | +0.976 | 0.480 | -0.593 / 22.6 / 18.1 | 0.120 |
| M3 pitch +0.05 mrad | unchanged | 0.995 | +0.486 / 18.6 / 6.5 | 0.249 |
| back to 0 | identical to baseline | | | |

- Steering off-centre on the toroid grows the focus, an xrt aberration the linear model lacks.
- i0 normalised to ring current followed the clipping (0.248 -> 0.121 -> 0.251).
- CPU of the map IOC plus the xrt worker, in the container: 4.7% of a core idle, 21.3% during a 30 s M1 pitch scan (278 moves).

**After the split (2026-11-30)**, with optics-ioc and map-ioc as separate pods, the results were the same. M1 at +0.10 mrad gave `NBS_OPTICS:m3:Transmission` 0.480, the map's `m3:Transmission` 0.480 (through the overlay), and sample flux and i0 at 0.49 of baseline. The map-ioc container has no xrt.

## Decisions

Deviations from the plan, and choices it left open:

1. **Two backends.** The linear backend is the default and the dependency-free fallback. Its maps are tested against xrt, which takes the place of the plan's exact 2D reflection helper as the reference.
2. **xrt is a library, not an IOC.** nbs-sim builds the xrt `BeamLine` from the layout and serves the plan's PVs with caproto. xrt's `DynamicBeamline` exposes xrt's own element parameters, not beam moments or motor PVs, and it would bring EPICS base (pythonSoftIOC) into the sim.
3. **A separate optics IOC** (Jamie, 2026-11-30). The map IOC also runs in real operations, so it carries no optics code. The optics IOC lives in nbs-sim, as `nbs_sim.optics`, with its own console script and pod. Optics imports only the map file parser; the map IOC never imports optics. Clipping reaches the map's flux through the sim overlay (transmission lists). xrt tracing runs in a worker process that the optics IOC owns.
4. **The optics trace geometry only.** Shutters, screens and branch selection block the beam through the map's own status and Flux, not in the optics. Moments therefore show where the beam would be even while a shutter is shut, and Flux says whether there is any. A screen's `inserted` condition only gates its Profile and Inserted PVs; its node's `blocked_when` does the blocking.
5. **One path.** Elements must follow one path of the map. Branched layouts (an element on each branch after M3) are not supported yet.
6. **Moments only for nodes with elements.** The plan also proposed drifting the beam to nodes without elements; that's left out.
7. **Signs that the plan left to the reference test:**
   - Focusing mirror: the lens centre moves by side * d with translation d, so translating a focusing mirror adds a kick of -side * d / f.
   - Mirror length: the clipping window moves by side * d.
   - Roll: positive roll is right-handed about the downstream axis. xrt's own roll is the opposite, because its frame (x, beam, up) swaps two axes, so the xrt backend passes -ρ.
8. **xrt geometry.** Each beam segment between mirrors has its own straight frame, and the traced rays are rotated after each mirror. xrt traces the source (a `GeometricSource` with the linear model's sizes, shone once per energy with the layout seed, so results are deterministic) and the mirrors (`OE` or `ToroidMirror`, with no material, so reflectivity is 1). Slits, apertures, attenuators, screens and markers are exact plane crossings computed in nbs-sim. An attenuator's factor travels with the rays (not as a mask), so changing it re-traces only from that element.
9. **Mirror additions to the schema:** `side` and `width_mm`. Inputs gained `default`. `[optics]` gained `backend`, `worker` and `prefix`.
10. **Every transmission goes through the trace** (Jamie, 2026-12-01; design `docs/plans/2026-12-01-optics-attenuators-design.md`). Anything with a transmission that isn't otherwise an optical element is an `attenuator` element reading its sim PV, so the ray weights carry it and cameras see it. On nodes with optics elements the overlay lists only `NBS_OPTICS:<node>:Transmission`; the optics IOC warns at startup about any other transmission input there (counted by the map's flux but missed by the rays). Blocking (shutters, valves, branches) stays the map's status. Before this, the exit slit's ramp sat in the overlay and mesh_cam never dimmed when it closed.
11. **Cameras are real areaDetector IOCs fed by the sim** (Jamie, 2026-11-30; design `docs/plans/2026-11-30-cameras-multimesh-design.md`). A stock `prjemian/synapps` container runs `pvaDriverApp` per camera; `nbs-sim-camera` renders frames from ray PVs and serves them over PV Access with p4p. Stats, the live image and HDF5 files all come from the same rendered frame. The Peaks bridge was rejected: Stats would come from a Gaussian, not the clipped spot.
12. **The camera bridge posts on the trigger.** pvaDriver's monitor stops while `Acquire` is 0 and doesn't redeliver on restart, so the bridge posts a frame `AcquireTime` after `cam1:Acquire_RBV` rises. pvaDriver boots with an empty PV name (its `PvName` record is PINI), so the bridge writes `PvName` on start and whenever `PvConnection_RBV` stays Down, and posts a fresh frame when it comes Up (the first Acquire after a connect gets the current value at once).
13. **The reference ladder is a second sim manipulator** (`RayMultiMesh`, role `reference_sampleholder`), traced with its own 1-D geometry (`nbs_sim.ladder`), not the bar's. `ref` reads the mixture of what the beam hits; `MultiMesh` (ucal) is unchanged. Spectra are synthetic (`nbs_sim.refspectra`), HOPG distinct from C, ready for measured data.

## Example placeholders

`examples/claude-optics` holds the claude map from claude-pods with the plan's A.5 additions (fe_slits, fs1, fs_es), the claude overlay, and the A.7 layout. These numbers in it are invented and marked PLACEHOLDER:
- element distances
- undulator length and electron beam sizes
- grazing angles, mirror lengths and widths
- M3's focal lengths

The sim hexapods serve X/Y/Z in mm and R/P/Yaw in mrad, with EGU set on the PVs, so every mirror input uses scale 1 with `units` noted in the layout. Which M3 axis is normal to its surface (Y is assumed) is open; the claude beamline has no physical counterpart.

## The beam at the sample (plan Step D)

The beam at the sample is a ray bundle, not moments, so it isn't treated as a Gaussian.

**Optics side.** A screen or marker with `rays = true` gets `<name>:Rays` and `:RaysCount` from the optics IOC. `Rays` holds every surviving ray at that plane as 5-tuples: x and x′, y and y′ in the local beam frame (mm, mrad), and a weight as a fraction of the source weight. So the weights sum to the transmission up to there. The claude example's `sample` marker publishes them.

**Manipulator side.** `nbs_sim.beam_on_sample` traces each ray from that plane to the first surface it meets: a sample's rectangle (raised by its thickness), or a face or end of the bar. It uses the same geometry and misalignment model as `SampleMap`, and gives:
- the fraction of the beam on each sample, on the bare bar (`bar`) and missing the bar
- where each sample's rays land

Configure it with `sim_conf.toml` keys on the manipulator:

| Key | Meaning |
| --- | --- |
| `beam_rays` | the rays PV, e.g. `"NBS_OPTICS:sample:Rays"` |
| `beam_frame` | beam x (outboard) and y (up) onto manipulator axes; default `{ x = "+x", y = "-z" }` |
| `bar_spectrum` | `energy,yield` CSV for the bare bar (aluminium and its oxide); default: the sim's generic `all_edges` spectrum |

With the bundle:
- **sc** = flux × Σ fraction × yield, over each sample (with its charging baseline at that sample's hit centroid) and the bare bar.
- **i1 and `transmission`** = the fraction that misses the bar.
- **`Sim:Overlap`** = the fraction that hits. **`Sim:SampleID`** = the sample with the largest share.
- **`Sim:Fractions`** gives the whole mixture as JSON.
- Hits are computed when a detector reads, cached per (motor position, bundle). An alignment scan therefore sees each move at once, in about 3 ms for 4000 rays and 13 samples. An energy scan re-traces the optics once per step and republishes the bundle.
- Without the bundle (no optics IOC, or `beam_rays` unset), the manipulator behaves as before: a 1 mm beam at the motor origin.

**Behaviour changes with the bundle:**
- The sample counts as hit wherever it is along the beam. The old 0.2 mm depth tolerance no longer applies; focus instead comes from the rays' divergence.
- Edge scans have the beam's real shape and size. In nbs-sim's `examples/claude-optics` that's the 19 × 6 µm xrt focus. The claude-pods layout has a ~1 mm FWHM spot with its waist at the sample, like the real endstation. It uses two-stage focusing:
- M1 images an effective source (0.363 mm × 0.20 mrad) at an intermediate focus at 42 m, where an exit slit would go.
- M3's focal lengths were solved for the waist, not the image, at 50 m.
- A source this dominated by size makes the two planes differ.

Live: 1.02 × 1.00 mm at the sample, 10–90% edge width 1.11 mm, and about {sample: 0.52, bar: 0.48} with the beam on an edge.
- `Sim:Fractions`, `Sim:Overlap` and `Sim:SampleID` refresh on the manipulator's 0.2 s scan. Detector reads (sc, i1) compute the hits on demand, so they never lag a move. A client scanning with the PVs themselves should wait at least 0.2 s per point.

**Direction of travel.** Rays travel +y in nbs-bl manipulator coordinates. That's the only direction consistent with `SampleMap.locate`'s facing rule (0 < r − grazing < 180) given its −r point rotation. The device descriptions' "beam along −y" therefore names the axis, not the direction.

Tests: `tests/sim/test_beam_on_sample.py` (geometry against `locate`, edge-scan erf, mixtures, misses, back faces, focus, misalignment) and `tests/sim/test_manipulator_rays.py` (mixture yield, bar spectrum, i1, cache, charging). `tests/sim/test_step_d.py` is the plan's done-when, on both backends: +0.05 mrad of M3 pitch moves the edge-scan centre by 0.50 mm.

## Enum-name conditions (beam map)

Map conditions (and a screen's `inserted`) accept a string with `eq` or `ne`, for example `{ pv = "SR-OPS{}Mode-Sts", eq = "Operations" }`. The map IOC monitors such PVs as strings, so an enum compares by state name. The value is kept under `Condition.key` (the PV name plus ` (string)`), apart from any numeric use of the same PV. Scenario `when` steps read string conditions the same way.

## Sim mirror fix

The sim hexapod axes (`nbs_sim.devices.mirrors`) used to be integer PVs with no units. Their `setpoint` redefinition also dropped the base class's putter and startup hook, so a pitch write was truncated and `MOVE_CMD` left every axis at 0. The axes are now float PVs (precision 4) with EGU set, the putters are re-attached, and moves land (`tests/optics/test_sim_mirrors.py`).

Also pre-existing, and fixed: `DelayedFakePositioner` decorated `FakePositioner.setpoint.putter`. caproto's `putter` replaces the putter on that pvproperty object, so every plain `FakePositioner` (the undulator phase mode in `energy.py`, the non-FMB `HexapodMirror`) stored setpoints and never moved. `DelayedFakePositioner` now has its own `setpoint`. `WienerPSChannel` defines its own setpoint and was never affected.

## Testing

```bash
# full suite (xrt tests skip without xrt); claude-pods qs env + caproto no_macros fork
PYTHONPATH=<fork>:src ../claude-pods/.pixi/envs/qs/bin/python -m pytest tests -q -p no:cacheprovider
# with xrt: a venv with xrt, pytest and the caproto fork
PYTHONPATH=src .venv-xrt/bin/python -m pytest tests/optics tests/beam_map -q -p no:cacheprovider
```

The IOC tests use CA ports 28064/28065 on loopback.

## Screens, cameras and the multimesh ladder (Step C, part 1)

- **Screens.** `nbs_sim.devices.screens.Screen`: `Cmd:In-Cmd` (1 in, 0 out), `Cmd:Out-Cmd`, `In-Sts`, `Pos-Sts` (2 while moving, `move_time` 2 s). The beam map blocks on `In-Sts`; the layout's screen element reads the same PV as `inserted` and publishes `rays = true` (the optics never block at a screen, so the camera bridge gates on `visible_when`).
- **Cameras.** `nbs-sim-camera --config cameras.toml` (`nbs_sim.camera`): `[[camera]]` tables of `render.CameraSpec` (cam prefix, served image PV, rays PV, `visible_when`, `path_clear_pv`, `current_pv`, sensor and phosphor parameters). Frames: ray weights histogrammed onto the sensor (beam-up is image-up), blurred, times `counts_per_unit` x exposure x scale, plus dark, shot and read noise, 16 bit. Dark while the screen is out (unknown counts as out) or the map says the path is blocked. The pvaDriver IOC needs `EPICS_CA_MAX_ARRAY_BYTES` for its image waveform.
- **Multimesh ladder.** `nbs-sim-refspectra OUTDIR` writes the ladder table (ucal's positions; mesh 0.8, blank 1, photodiode and phosphor 0) and synthetic spectra. `RayMultiMesh(reference_file=..., beam_rays=...)` traces a marker's rays onto it: `transmission` for the overlay, `Sim:Overlap/SampleID/Fractions`, and `Phosphor:Rays` (phosphor frame) for the camera. The sim beamline's `ref` reads `Beamline.reference_yield` (photodiode: flat flux); without a ray-traced ladder it keeps `all_ref`. The ladder moves along beam y: a ray at beam y lands at `motor + y`.
- **Tests.** `tests/sim/test_refspectra.py`, `test_ladder.py`, `test_multimesh_rays.py`, `test_camera_render.py`; `tests/optics/test_screen_ioc.py`, `test_camera_bridge.py` (fake cam IOC, PVA on 28075/28076). The container-level test is claude-pods `tests/test_camera_pod.py` (opt-in, podman).

### Live trial (claude-pods, 2026-11-30)

`--dev` pods: sim, map-ioc, optics-ioc, cameras (`cam-fs1`, `cam-mesh`), camera-bridge, queueserver. Checks:

- fs1 in: `NBS_MAP:es_chamber:Reason` = `fs1 blocked: NBS_SIM:fs1:In-Sts = 1`, i0 0; out: Reason empty, fs1_cam dark (exactly the dark level).
- M1 pitch +0.01 mrad: fs1_cam Stats centroid moved 2.51 px for 2.50 px predicted (optics CenX / 0.04 mm). Needed a Stats `CentroidThreshold` above the dark level and a wider fs1 view (the beam has sigma ~3.5 mm at fs1).
- Ladder on TiN: transmission 0.800, i0 0.81 of the blank value. On the phosphor: transmission 0, Reason `multimesh blocked`, i0 0, mesh_cam spot FWHM 1.04 x 0.96 mm (the ~1 mm waist).
- `n_xas` moved the ladder to TiN (`reference_sample` N) and ref/i0's N K max slope read 399.45 eV (KB 399.4) at the live 1.42 eV mono resolution, after moving the synthetic white lines 3 eV above the step (first run read 399.65).
- PVA discovery between pods works by broadcast; the queueserver profile loads with the cameras and the ladder.
- Found and fixed live: the fs1 sim Screen's prefix; pvaDriver's first Acquire after a connect returns the connect-time value (the bridge posts a fresh frame before PvName and flushes once when idle in Single mode); a dark, not zero, initial frame.
- Not exercised live: a scan suspending on the phosphor (the map side was checked), and HDF5 through the queueserver (covered by claude-pods `tests/test_camera_pod.py` against the same container).

## Mirror misalignment and scoring

Design: `docs/plans/2026-12-04-optics-misalignment-design.md` (Jamie, 2026-12-04). Alignment code needs a beamline that is genuinely misaligned, judged by the beam it produces.

- **Effects.** The optics IOC serves its own sim effects (`EffectRegistry(process="optics")`: `SIMCTL:optics:Manifest` and `Seed`): one `<mirror>.misalign` per mirror with `pitch`/`translation`/`roll` inputs. Parameters are offsets in motor units, limited to ±`misalign_cap`. Enabled, the mirror sits off by them: the IOC adds them to the values under `misalign_key(mirror, axis)` and `engine.resolve` subtracts `sign * scale * offset` from the input, so the best motor reading is `nominal + offset`. Readbacks stay honest. Any change marks the beam dirty; with no offsets the output is bit-identical.
- **Drawing them.** `nbs-sim-ctl misalign random --seed N` (`docs/sim-control.md`). claude-pods' caps keep the beam on fs1_cam with M1's motors at 0 (worst cap corner 7.9 mm off-centre, `tests/optics/test_claude_pods_layout.py`); a draw may lose the beam at the sample.
- **Scoring.** `nbs-sim-optics-score --map M [--layout L] [--at NODE] [--json]` (`nbs_sim.optics.score`) reads the inputs and enabled offsets over CA and runs the engine twice on the same layout: live (readings plus offsets) and ideal (mirror inputs at nominal, no offsets), every attenuator held at 1 (their live values are reported under `held`). At the sample (the last node, or `--at`) it reports `beam_at_sample`, `flux_ratio` (live/ideal weight), `centre_mm` (live - ideal), `size_ratio`, and for information `motor_minus_offset` per axis. A perfectly aligned beam scores exactly 1 / 0 mm. With no beam at the sample: `beam_at_sample` false, `flux_ratio` 0, the rest null. Run it where the backend is (claude-pods: `pixi run -e pods optics-score`, in the optics-ioc container), by whatever drives a test, never by the code under test.
- **claude-pods geometry** (same thread): M1 deflects horizontally, M3 vertically (up); no branches. xrt waist unchanged: 50.0 m, 1.02 x 0.99 mm FWHM.
- **Not hidden:** the offsets are readable on `SIMCTL:` PVs; an e2e harness must keep them from the agent under test.

## Not done yet

These are plan Steps C (rest), E and F:
- the 42 m beam-defining slit and beam-pipe apertures (deferred by Jamie)
- GUI models for the ladder and the cameras; camera images in Tiled
- more optics effects (`m1.thermal_drift`, orbit, backlash, burn); `<mirror>.misalign` exists
- grating dispersion

Also open: beam pipes and detector apertures (e.g. the i0 mesh frame) as `aperture` elements, and per-sample inhomogeneity (a yield map over the hit coordinates).
