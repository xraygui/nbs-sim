# nbs-sim beam positioning: linear optics, slits, screens and cameras

Nov 16, 2026 · @Jamie

## Summary

The proposal is to track a few thousand macro-particles through linear transfer matrices: drifts, mirror deflections and kicks, thin-lens focusing and hard apertures. That gives beam position, size, divergence and slit clipping exactly at every element, and screen images come out as histograms. It is not ray tracing: no surface intersections, figure errors or diffraction. A layout file describes the beamline. The engine runs in the beam map IOC, next to the flux physics it extends, and serves beam PVs per node. A camera sim turns the beam at a screen into an image.

This plan is meant to be implemented by an agent working independently. It depends on [nbs-sim sim control: implementation plan](https://claude.ai/artifact/EUuNuo6AW6cuxh2mfpfRxf) only for Step E (effects). Steps A to D can start first. Background design: [nbs-sim next physics](https://claude.ai/artifact/RNmAwYHCM41oWDYuSjVV2J).

**Recommended first slice:** source, drifts, flat mirrors with pitch, one set of slits and one screen with a camera. Done when an agent can find the beam on the screen and center it by steering M1 pitch, and a slit blade scan in i0 gives the expected erf edge at the beam's position and width. Everything else builds on that slice.

## For the implementer

**How to use this document.** Read Codebase context and Conventions first. The sections Model, Layout file, Screens and cameras, and How it connects are the design; treat their names, PVs and formats as the contract. Then do the Implementation steps in order, each ending with tests and a done-when. Where the design leaves a choice open, pick the simplest option that meets the steps' tests, and record it in `docs/beam-optics.md` under "Decisions". The appendix has the claude-pods profile files, which you can't get otherwise, and a full proposed layout for it.

**What nbs-sim is.** A caproto-based EPICS simulator for NSLS-II "NBS" beamlines (repository `github.com/xraygui/nbs-sim`, branch `develop`, at `2ef955f` or later). Read `docs/sim-overhaul-plan.md` and `docs/sim-overhaul-handoff.md` in the repo before starting. A profile's startup dir holds `devices.toml` (real devices), `sim_conf.toml` (sim classes and options), `beam_map.toml` (the beamline's node tree and blocking conditions) and `beam_map.sim.toml` (sim-only physics inputs). Two processes matter here:

- `nbs-sim --startup-dir DIR` serves the simulated devices' PVs.
- `nbs-map-ioc --map DIR/beam_map.toml` (with `NBS_SIM_MODE=1`, or `--sim`) watches device PVs and serves the per-node status and physics PVs. The optics engine goes into this one.

**Code this plan builds on:**

| File | What is there now | What this plan does with it |
| --- | --- | --- |
| `src/nbs_sim/beam_map/mapfile.py` | Parses `beam_map.toml` into `BeamMap` (nodes with `upstream`, `blocked_when`, `selected_when`; `ancestors(name)`; `input_pvs()`) and the overlay into `Physics`. `Condition`, `Input` dataclasses. `default_overlay(path)` finds `beam_map.sim.toml`. | Add `default_optics(path)` for `beam_optics.sim.toml`. Reuse `Input` for live element inputs. |
| `src/nbs_sim/beam_map/physics.py` | `compute_physics(bmap, status, values, sim)` gives `{node: NodePhysics(transmission, flux, energy, bandwidth)}` and the source flux. Flux at a node = source x the own transmissions of its ancestors. | Accept an optional `extra_transmission: dict[node, float]` from the optics engine, multiplied into each node's own transmission. |
| `src/nbs_sim/beam_map/ioc.py` | `MapIOC`: builds a pvdb of read-only caproto channels; `monitor()` subscribes to every `input_pvs()` PV into `self.values`; `update()` recomputes on every change and writes only the changed PVs. `main()` parses `--map`, `--sim`, `--sim-overlay`. | Hold an optional `OpticsEngine`: add its input PVs to the monitored set, recompute it at most every 0.1 s when inputs changed (a dirty flag and a periodic task, not on every CA event), and serve its PVs. Add `--optics FILE`. |
| `src/nbs_sim/sdk.py` | `BeamInput(map_prefix, node)` subscribes to `{prefix}{node}:Flux/Energy/Bandwidth`. `SampleInput` and `SampleTable` for the sample. | Add an optional fields list so devices can also read `CenX`, `SigX` and so on (Step D). |
| `src/nbs_sim/devices/mirrors.py` | `FMBHexapodMirror`: axes X, Y, Z, R (roll), P (pitch), Yaw; readbacks at `<prefix>-Ax:<axis>}Mtr_MON`. | Unchanged; the layout reads their readback PVs. |
| `src/nbs_sim/devices/slits.py` | `QuadSlits` and `FMBOQuadSlits`: blade motors `T}Mtr`, `B}Mtr`, `I}Mtr`, `O}Mtr` (motor records; readback field `.RBV`), plus a linear `transmission` PV. `ExitSlit` (the mono exit slit). | Unchanged; the layout reads blade readbacks, and geometric clipping replaces the linear transmission where a layout covers the node. |
| `src/nbs_sim/devices/shutters.py` | `SSTShutter`: `Pos-Sts`, `Cmd:Opn-Cmd`, `Cmd:Cls-Cmd`, `transmission`. | Pattern for the new `Screen` device. |
| `src/nbs_sim/devices/manipulator.py` | `distance_to_beam()` assumes the beam at the motor origin; overlap = `norm_erf(-distance, 1)` (a 1 mm wide beam). | Step D: use the real beam position and size. |
| `tests/beam_map/conftest.py` | Spawns IOCs as subprocesses on isolated CA ports; `fake_inputs.py` serves writable input PVs. | Pattern for the integration tests. |

## Environment, branch and working rules

These are the same as in the sim control plan; repeated here so this document stands alone.

```bash
git clone https://github.com/xraygui/nbs-sim.git && cd nbs-sim
git switch -c t/beam-optics origin/develop     # or from t/sim-control once that exists, for Step E
pixi install -e test && pixi run -e test test  # baseline must pass first
```

- **Dependencies.** `caproto`, `numpy`, `scipy`, `nbs-core` and `nbs-bl` from PyPI. Earlier work used a caproto fork, branch `no_macros`, for PV names with `{`. If the baseline fails on such names, ask Jamie for it and run with `PYTHONPATH=<fork>:src`. The engine itself (`nbs_sim.optics`) must import only numpy and the standard library, so it can be tested and reused anywhere.
- **CA isolation.** Every test or manual run that starts an IOC uses loopback and its own ports: `EPICS_CA_AUTO_ADDR_LIST=NO`, `EPICS_CA_ADDR_LIST=127.255.255.255`, `EPICS_CAS_BEACON_ADDR_LIST=127.255.255.255`, and a port pair unused by other test packages (for example `tests/optics/` on 28064/28065).
- **Branch and commits.** Work on `t/beam-optics` only. Use small commits ending with `Task: beam-optics`, and no `Claude-Session:` trailer. Never push to `develop` or `master`, never force-push, and push the task branch only if Jamie says so (otherwise hand over a `git bundle`).
- **Safety.** Don't touch real beamlines, Jamie's running pods or any container (`podman`/`docker`). Use local processes only.
- **No silent behaviour change.** Without a `beam_optics.sim.toml`, the map IOC and nbs-sim must behave exactly as on `develop`, and every existing test must pass.
- **xrt** (the ray-tracing package) is optional and only for the one-off validation in Step A. Don't add it as a dependency.

## Fidelity target

The fidelity target is the set of alignment workflows the sim must support, not a level of physics. Each workflow below becomes a scenario test. If the sim gets that workflow right, it is accurate enough.

| Workflow | What the sim must reproduce |
| --- | --- |
| Find the beam on a screen and center it with mirror pitch | Spot moves by 2 x pitch change x distance; it leaves the screen (or the camera's view) when far off |
| Center slits on the beam with blade scans | i0 vs blade position is an erf at the beam centroid, its width set by the beam size at the slit |
| Size the beam with slits; trade flux for size | Transmission and downstream spot size both shrink as slits close; divergence clipping shows downstream |
| Find the focus (mirror bend or sample z) | Spot size at a screen or sample has a minimum where the focus lands; moves with the focal length |
| Put the sample where the beam is | Manipulator overlap and edge scans follow the true beam position and size, not a fixed origin |
| Diagnose a drift | A slow pitch drift (heat load) moves the spot and lowers flux through downstream slits in a consistent way |
| Pick the branch | M3 x selects which branch gets beam, and a misset M3 steers it off downstream screens |

Which of these you actually run, and in what order, decides the phases (first open question).

## Model: linear optics with macro-particles

Each particle carries (x, x', y, y', δ) in the local beam frame: offsets in mm, angles in mrad, and δ the relative photon energy offset. Particles also carry a weight. Elements act through transfer matrices, kicks and cuts. Transmission at a node is the surviving weight over the source weight, so flux and position come from one calculation.

**Why particles rather than beam moments.** A sigma-matrix (second-moment) model is faster, but slits make the beam non-Gaussian. A clipped beam's image on a downstream screen, with sharp edges and clipped divergence, is exactly what slit workflows look at. Particles get that right with no special cases. About 4000 to 10000 particles through about 20 elements is a few milliseconds of numpy per update, well under the sim's 10 Hz.

**Stable numbers.** The source particle set is drawn once (quasi-random, fixed seed) and re-transported each update. Outputs then change only when inputs change, so transmission doesn't flicker. Counting noise stays the detectors' job, as now.

**Element physics** (small angles; θ is the grazing angle):

| Element | Effect on particles | Live inputs (PVs) |
| --- | --- | --- |
| Source (undulator) | Gaussian in x, x', y, y': electron beam sizes combined with the photon's sqrt(2λL)/4π and sqrt(λ/2L), so size and divergence depend on energy; centroid offsets for orbit | energy; orbit offsets (effects) |
| Drift, length L | x += L x', y += L y' | none |
| Flat mirror | deflection plane: x' += 2 Δpitch; normal translation d gives x += 2d cos θ; roll ρ gives y' += 2ρ sin θ; mirror length clips at ±(length/2) sin θ | pitch, normal translation, roll |
| Focusing mirror (toroid, ellipse) | flat-mirror terms, plus a thin lens per plane: x' -= (x - Δ)/f, so an off-centre beam is also steered by Δ/f | as above, plus bender (sets f) |
| Slits or aperture | particles outside the blades are removed | four blade positions, or gap and centre |
| Grating mono (later phase) | flat-mirror terms for its pitch, plus dispersion x' += D δ in the dispersive plane, so the exit slit selects a band | energy setpoint, grating, pitch |
| Screen | histograms (x, y) when inserted; inserted also blocks downstream | in/out |
| Sample | surviving particles hitting the sample's rectangle (with its footprint at angle) give overlap and position on the sample | manipulator x, y, z, r |

Left out on purpose: surface figure and slope errors, diffraction at narrow slits, coherence, polarization and heat-bump distortion. Any of them can come in later as an effect if a workflow needs it.

**Checking it.** xrt is already installed on grettir (`~/.xrt`). For one layout, compare the engine's spot positions and sizes with an xrt trace of the same geometry, as a one-off validation and a regression fixture.

### Conventions the code must use

- **Units.** Distance along the beam `s` is in m. Transverse positions are in mm and angles in mrad, so a drift is exactly `x += L * xp`. Photon energy is in eV, and δ = ΔE/E is dimensionless. Layout inputs carry `scale` (and `units` for docs) to convert motor readbacks to these.
- **Frame.** At every point the local frame follows the nominal (design) beam: `z` downstream, `y` vertical up, and `x` horizontal, positive outboard (away from the storage ring, as at NSLS-II). The nominal beam is always x = x' = y = y' = 0.
- **Deflecting elements** (mirrors, and later the grating) have `plane = "x"` or `"y"`, the plane they deflect in, and the nominal axis turns by 2θ in that plane. The outgoing frame is the incoming one rotated with the beam, not mirrored. In that rotated frame a flat mirror acts on the deflection-plane coordinates as:
  - Image inversion: `u -> -u`, `u' -> -u'` (u is x or y).
  - Pitch: `u' += 2 * dpitch`, where `dpitch = sign * scale * (readback - nominal)` in mrad. Positive means a larger grazing angle, which turns the beam further.
  - Translation `d` (mm) along the surface normal, toward the beam: `u += 2 * d * cos(theta)`.
  - Roll `rho` (mrad, about the mirror's long axis): `v' += 2 * rho * sin(theta)` in the other plane.
  - Mirror length L\_m: particles whose hit point along the surface is beyond `±L_m/2` are lost, which is an aperture of half-width `(L_m/2) * sin(theta)` in u, measured at the mirror.
- **Focusing elements** add, after the flat-mirror terms, a thin lens per plane: `u' -= (u - c_u) / f_u`, with f in m, where `c_u` is the beam offset relative to the mirror's optical centre caused by its translation. The exact sign of `c_u` comes from Step A's reference test, not from this text.
- **Reference tests decide signs.** Step A includes an exact 2D ray-reflection helper (a line reflected off a tilted, shifted line or circle) used only in tests. Every linear formula above must match it to 1% for pitch up to 5 mrad and translation up to 2 mm. If a formula here disagrees with the exact helper, the helper wins: fix the code and record it under Decisions.
- **Motor directions.** Real motor directions vary, so every live input has `sign` and `scale` in the layout. Defaults are `sign = 1`, `scale = 1`.

## Architecture

*(Diagram in the online version: three inputs (motor, energy and effect PVs) feed one engine in the map IOC, which serves three consumers: beam map flux, detectors and the manipulator, and screens and cameras.)*

The engine reads live motor, energy and effect PVs, tracks the beam through the layout and serves beam PVs per node. Devices in any process read them over CA, as in the existing beam map design.

## Layout file and the PVs it serves

A sim-only `beam_optics.sim.toml` sits beside `beam_map.toml` and `beam_map.sim.toml`, and the same sim-mode switch turns it on. It adds geometry to existing map nodes, and its elements name the node they belong to. Topology (branches, upstream links, blocking) stays in the map, so there is still one source of truth for the tree. Distances are along the nominal beam in metres. Values below are placeholders for the fictional beamline.

The schema is defined in Step A (Implementation steps), and appendix A.7 has a complete example for the claude beamline. The short version: an `[optics]` table, a `[source]` table, and a list of `[[element]]` tables with `name`, `node`, `type` (`mirror`, `slit`, `aperture`, `screen`, `marker`, later `grating`), `s` and the type's keys. Live inputs are `{ pv, scale, sign, nominal }`.

The engine checks that every element's node exists and that `s` increases down each branch. An element pointing at a missing node is an error, which also addresses the plan's overlay-drift risk.

**PVs per node** (beside the existing status and physics PVs; all read-only):

| PV | Meaning |
| --- | --- |
| `N:CenX`, `N:CenY` | weighted beam centroid at the node, mm |
| `N:AngX`, `N:AngY` | centroid angle, mrad |
| `N:SigX`, `N:SigY` | RMS size, mm |
| `N:DivX`, `N:DivY` | RMS divergence, mrad |
| `N:Transmission` | now includes clipping by this node's apertures |
| `<screen>:Profile`, `<screen>:ProfileShape` | a coarse intensity map over the screen's field (for example 128 x 128 float waveform) for camera sims |

Nodes and elements are not one-to-one. A node with several elements reports the beam leaving its last element. Screens get their own PVs because cameras need the 2D map, not moments.

## Screens and cameras

A screen is a beamline element: inserting it puts the beam's profile on its PVs and blocks the beam downstream. The camera is a separate sim device that images that profile. This split mirrors the real hardware, and it means camera faults (wrong exposure, saturation, a camera that's off) are independent of beam faults.

**Screen device** (nbs-sim, small): an in/out actuator with `In-Sts`, like the shutters. The map gains `blocked_when` on the screen's node so status, Reason and flux all agree when a screen is in. The engine serves `<screen>:Profile` while it is in.

**Camera sim** (new; nbs-sim's `PCOEdgeCam` and `GreatEyesCam` are configuration stubs with no images):

- It reads the screen profile over CA and maps it to its pixels with a calibration: pixel size, magnification, rotation, offset and field of view. Then it adds the phosphor's response (scale and a little blur), dark level, read noise and shot noise, and clips at the bit depth. Exposure time and gain behave as expected: too short is dark, too long saturates.
- It also computes stats (total, centroid, sigma), like an areaDetector Stats plugin, because alignment plans mostly use those rather than images.
- **Interface: a decision.** One option is enough of the areaDetector PV set (`cam1:`, `image1:ArrayData`, `Stats1:`) for ophyd's AreaDetector classes to work unchanged. That means real-hardware plans run as they are, but areaDetector's PV surface is large. The other option, like peak-ioc, is a small caproto IOC with a matching small ophyd class in nbs-bl. Superseded: the pods already run real areaDetector cameras, so the sim should drive those (next paragraph).

**Using the existing adsim containers (checked 2026-11-21).** HAXPES runs cameras from `docker.io/prjemian/synapps:latest` (`compose/adsim`, `/root/bin/adsim.sh`, for example `bpm16` at `XF:07ID-BI{BPM:16}`). That is synApps 6.2.1 with areaDetector 3.11 and simDetector, with Stats, ROI, HDF5, TIFF, StdArrays and PVA-output plugins loaded. Sources: the [ADSimDetector docs](https://areadetector.github.io/areaDetector/ADSimDetector/simDetector.html) and the image's [adsim notes](https://github.com/prjemian/epics-docker/blob/main/docs/adsim.md).

- **simDetector can't take an external image.** It only draws internal patterns: LinearRamp, Peaks, Sine, Offset&Noise.
- **Peaks mode can draw one Gaussian spot**, though. Its controls are `SimMode=Peaks`, `PeakStartX/Y`, `PeakWidthX/Y`, `PeakNumX/Y=1`, `GainX/Y`, `Offset` and `Noise`. A small bridge can write these from the optics engine's beam at the screen: centroid and sigma converted to pixels, and gain from flux and exposure. Everything downstream (Stats, ROI, HDF5, ophyd's AreaDetector classes, the real plans) runs unchanged. The limits: start and width are integer pixels, the spot is always Gaussian (no clipped edges, no rotation), and there is one spot only.
- **For real images**, areaDetector has two drivers that accept external frames. [pvaDriver](https://areadetector.github.io/areaDetector/pvaDriver/pvaDriver.html) monitors an NTNDArray PV, so the camera sim would publish frames over PV Access, for example with p4p. [ADURL](https://areadetector.github.io/areaDetector/ADURL/ADURL.html) reads an image file or URL every `AcquirePeriod`, so the sim would write PNG or TIFF files to a shared volume. The prjemian image lists both as "TODO", so neither is likely built in. This route needs a small custom image (not yet confirmed by looking inside the container).

Recommendation: start with the Peaks bridge, since it needs no new images and covers spot finding and centering. Add a pvaDriver camera when a workflow needs clipped or non-Gaussian spots (slit images, a burned screen). Either way, the bluesky side stays plain areaDetector.

**Agents and images.** Stats suit plans. An agent can also be given the image as a PNG through an `nbs-cli` command, so "look at the screen" is a real step for it, the way staff do it.

## How it connects to the rest of the plan

The optics engine slots into existing pieces rather than beside them. Without a `beam_optics.sim.toml` file, nothing changes.

- **Flux physics (Phase 1).** Geometric clipping becomes part of each node's `Transmission`. The slit devices' linear opening-to-transmission ramp (`BaseQuadSlits`, `Slit`) is then unused for nodes the layout covers. The energy-dependent factors from the next-physics plan (grating curves, undulator detuning, carbon) still multiply in, so the two plans compose.
- **Sample model (Phase 2).** Today the manipulator assumes a beam 1 mm wide at the motor origin (`norm_erf(distance, 1)`). With the engine, overlap and spot position come from the beam's real position and size at the sample. A drifting beam then moves edge-scan results, which is what staff see.
- **Mono resolution.** Once the grating element has dispersion, the exit slit selects a band geometrically, so bandwidth emerges from the same model. It would replace `ExitSlit`'s resolution formula, but only in a late phase, after the next-physics curves have been in use.
- **Sim control effects.** Natural effects for alignment testing: `m1.thermal_drift` (pitch drifting with heat load: ring current times beam on time), `source.orbit_jitter` and `source.orbit_step`, `<mirror>.pitch_backlash`, `<screen>.burn` (a dim spot), `<camera>.off`. They use the `SIMCTL:` convention, so scenarios can trigger them.
- **Beam map and agents.** The new per-node PVs are diagnostics in the sim, but they have no real counterpart. They stay out of the agent's view (devices.toml and KB) like `SIMCTL:`, and the agent has to use screens, slits and detectors like staff do. They are for scoring and debugging.

## Implementation steps

Do the steps in order. Commit after each step with its tests passing, and run the whole suite each time. Steps A to D need nothing from the sim control work. Step E needs its `Effect` API (Step 1 of the sim control plan) merged into your branch, or rebased onto it. Step F is optional.

The claude-pods profile has no public remote, so you can't change it. Build the test beamline inside nbs-sim instead, as `examples/claude-optics/`: copy the four startup files from the appendix, apply the additions listed there, and use that directory in integration tests and manual runs. Jamie ports it to claude-pods afterwards.

### Step A. The engine core: `src/nbs_sim/optics/`

Pure numpy, with no caproto and no CA. Everything here runs in unit tests.

- **`layout.py`.** Parse `beam_optics.sim.toml` (schema below) into frozen dataclasses: `Layout`, `SourceSpec`, `ElementSpec` (one class with a `type` field, or one per type). Reuse `nbs_sim.beam_map.mapfile.Input` for live inputs, adding the optional `sign` (default 1) and `nominal` (default 0) keys. Validate the layout against a `BeamMap`. Every element's `node` must exist. Along every path from the source node to a leaf, `s` must increase strictly. `plane` must be `"x"` or `"y"`. Unknown keys are errors. `Layout.input_pvs()` lists every PV it reads.
- **`source.py`.** `make_unit_particles(n, seed)` draws an `(n, 5)` array of standard normals once (`numpy.random.default_rng(seed)`; optionally an antithetic pair so the means are exactly 0). `scale_source(unit, spec, energy_ev, offsets)` returns particles in mm/mrad. The photon terms use `lambda_m = 1.23984e-6 / energy_ev`, `sigma_r = sqrt(2 * lambda_m * L) / (4 * pi)` (m, then times 1e3 for mm) and `sigma_rp = sqrt(lambda_m / (2 * L))` (rad, then times 1e3 for mrad). Each plane combines in quadrature with the electron beam: `sigma = hypot(sigma_e, sigma_r)`. δ has RMS `bandwidth_rel` (default 0; Step F uses it). Weights all start at 1.
- **`elements.py`.** One function per element type, `apply(particles, weights, spec, inputs) -> (particles, weights)`. They must use exactly the formulas in Conventions. A lost particle gets weight 0 but stays in the array, so arrays keep a fixed shape. Types:
  - `mirror`: flat terms, plus a thin lens when `focal_x_m` or `focal_y_m` is set.
  - `slit`: four blade edges; keep particles with `bottom <= y <= top` and `inboard <= x <= outboard` (x positive outboard). A missing blade is open.
  - `aperture`: fixed rectangle or ellipse.
  - `screen`: when inserted, histogram then stop everything.
  - `marker`: a named observation point, for example the sample.
  - `grating`: Step F only.
- **`engine.py`.** `OpticsEngine(layout, bmap)`:
  - `compute(values: dict[pv, float], status) -> OpticsResult`. `values` holds the latest input PV values, and `status` holds the map's per-node Blocking/PathClear.
  - Drift between consecutive elements by `s` difference.
  - Follow the selected branch only. The selection comes from the map's own `selected_when` evaluation; reuse the function the IOC uses, so don't re-implement it.
  - Record moments at the exit of each node's last element: weighted mean and RMS of x, x', y, y', and the surviving weight. A node with no elements gets the beam drifted to the `s` of its next element downstream, or else carried unchanged.
  - `OpticsResult` has `nodes: {node: Moments(cen_x, cen_y, ang_x, ang_y, sig_x, sig_y, div_x, div_y, weight)}`, `transmission: {node: weight_out / weight_in}` (1.0 for a node with no elements) and `profiles: {screen: Profile(array, shape, extent)}`.
  - Moments of a node with no surviving weight are NaN, never an exception.
- **`profile.py`.** `histogram(particles, weights, extent_mm, bins)` returns a float32 `(ny, nx)` array normalised so it sums to the node's flux fraction. It can also add a Gaussian blur of `blur_mm`.
- **Schema** of `beam_optics.sim.toml` (the appendix has a complete example):
  - `[optics]`: `version = 1`, `n_particles` (default 4000), `seed` (default 1), `update_period_s` (default 0.1), `profile_bins` (default `[64, 64]`).
  - `[source]`: `node`, `s`, `undulator_length_m`, `energy` (an Input in eV), `sigma_e = { x_mm, xp_mrad, y_mm, yp_mrad }`, `bandwidth_rel`.
  - `[[element]]` tables with `name` (unique; used in PV names, so no `.` or `:`), `node`, `type`, `s`, and the type's keys:
    - mirror: `plane`, `theta_mrad`, `length_mm`, `pitch`, `translation`, `roll` (Inputs, each optional), `focal_x_m`, `focal_y_m`.
    - slit: `top`, `bottom`, `inboard`, `outboard`, each an Input giving the edge in beam-frame mm after `sign`, `scale` and `nominal`.
    - aperture: `shape`, `half_x_mm`, `half_y_mm`.
    - screen: `inserted` (a beam map condition, as in `blocked_when`), `extent_mm = [xmin, xmax, ymin, ymax]`, optional `bins`, `blur_mm`.
    - marker: no extra keys.

Tests in `tests/optics/` (unit tests, no CA):

- Drift: from a waist, `sig_x(L) = sqrt(sig0^2 + (L * div0)^2)`, within 2% at n = 4000.
- Pitch: a pitch change Δ (mrad) on a mirror at distance D (m) upstream of a screen moves the centroid by `2 * Δ * D` mm, sign per Conventions, within 1%.
- Translation and roll: centroid shifts match Conventions within 1%.
- Exact reflection check: `tests/optics/exact.py` reflects single rays off a tilted, shifted line (flat) or circle (cylinder of radius R = 2f/sin θ, used for the lens term) in 2D. It expresses the result in the rotated outgoing frame. The engine's single-particle result must match within 1% for pitch up to 5 mrad and translation up to 2 mm. Fix the formulas, not the test, and record any sign change under Decisions in `docs/beam-optics.md`.
- Slit: transmission vs one blade position follows `0.5 * (1 + erf((edge - cen) / (sqrt(2) * sig)))`, within 0.02 absolute. Closing both blades of a plane symmetrically gives the expected gap transmission.
- Divergence clipping: a slit at s1 reduces `div` measured downstream, and the spot at a far screen shrinks.
- Thin lens: a point-to-point layout (source distance p, image distance q, `1/f = 1/p + 1/q`) gives a minimum `sig` at q, within 5%. Sweeping f moves the waist.
- Mirror length: a mirror shorter than the beam footprint clips it, with transmission as for an aperture of `(L_m / 2) * sin(theta)`.
- Profile: the sum equals the surviving weight fraction, and the centroid of the histogram equals `cen` within one bin.
- Determinism: two `compute` calls with the same inputs give identical arrays.
- Speed: a 10-element layout with n = 4000 computes in under 5 ms on a laptop core (`pytest -k speed`, marked so it can be skipped on slow CI).
- Validation, optional: if `xrt` imports, run `tests/optics/test_xrt.py` against the appendix layout, simplified to flat mirrors and one slit. Store the xrt centroids and sizes as a JSON fixture so CI doesn't need xrt.

**Done when** the tests pass and `python -m nbs_sim.optics.engine --layout examples/claude-optics/beam_optics.sim.toml --map examples/claude-optics/beam_map.toml` prints a per-node table of moments and transmission for nominal inputs.

### Step B. Serve it from the map IOC

- `mapfile.default_optics(path)` returns `beam_optics.sim.toml` beside the map, if present. `ioc.main()` gains `--optics FILE` and `--no-optics`. By default it loads `default_optics` only in sim mode, as the overlay does.
- `MapIOC` holds an optional `OpticsEngine`:
  - Add `layout.input_pvs()` to the subscribed set.
  - Set a dirty flag on any optics input change instead of recomputing per CA event.
  - A periodic task every `update_period_s` recomputes when dirty, then runs the existing `update()`.
  - Status still updates on every change, as today: optics only adds PVs.
- `physics.compute_physics(..., extra_transmission=None)` multiplies `extra_transmission[node]` into each node's own transmission, so Flux everywhere downstream includes clipping. With `None`, results are bit-identical to develop (test it).
- New read-only PVs per node: `{prefix}{node}:CenX`, `:CenY`, `:AngX`, `:AngY`, `:SigX`, `:SigY`, `:DivX`, `:DivY` (doubles, with EGU set), only for nodes on a path the layout covers.
- Per screen element: `{prefix}{screen}:Profile` (float array, length ny\*nx, row-major, y up), `:ProfileShape` (int array `[ny, nx]`), `:ProfileExtent` (doubles `[xmin, xmax, ymin, ymax]` in mm), and `:Inserted` (0/1).
- Follow the existing `update()` rule and write only the values that changed. Write profiles only when the hash of the array changes.
- Double counting: if the overlay gives a node a `transmission` that comes from a slit device's linear ramp, and the layout also clips at that node, warn at startup. Document that the overlay entry should be removed. (The claude example keeps `nodes.mono.transmission` from the exit slit, because the layout doesn't model the exit slit until Step F.)

Tests in `tests/optics/test_ioc.py`, on CA ports 28064/28065, copying `tests/beam_map/conftest.py`:

- Serve fake writable inputs (mirror pitch, blade readbacks, energy, screen in) with the existing `fake_inputs.py` pattern, and spawn `nbs-map-ioc --sim --map examples/claude-optics/beam_map.toml`.
- Moving the fake M1 pitch moves `fs1:CenX` by the expected amount.
- Closing a fake blade lowers `fe_slits:Transmission` and `es_chamber:Flux` consistently.
- Inserting `fs1` makes `fs1:Inserted` 1, `fs1:Profile` non-zero, `mono:Flux` 0 and `mono:Reason` name `fs1`.
- Without a layout file, the existing beam map tests pass unchanged.

**Done when** those tests pass, and a manual run of `nbs-sim --startup-dir examples/claude-optics` plus `nbs-map-ioc --sim --map examples/claude-optics/beam_map.toml` shows the new PVs with `caproto-get` (CA env from Environment).

### Step C. Screens and the camera bridge

- **Screen sim device** in `src/nbs_sim/devices/screens.py`, built on the `SSTShutter` pattern. PVs `Cmd:In-Cmd`, `Cmd:Out-Cmd`, `In-Sts` (1 = in) and `Pos-Sts` (0 out, 1 in, 2 moving), with a configurable `move_time` (default 2 s). Register it in the `nbs_sim.devices` entry point.
  - The layout's `inserted` condition and the map's `blocked_when` both read `In-Sts`.
  - Control side, for the example: map a control class in `[loaders]` (use `ophyd.EpicsSignal` on `In-Sts` with write PV `Cmd:In-Cmd` until nbs-bl has a screen class; see open items).
- **Bridge** `src/nbs_sim/optics/adsim_bridge.py`, console script `nbs-sim-adsim-bridge`. It drives a real simDetector (areaDetector 3.11, as in the HAXPES `prjemian/synapps` container) to show the beam at one screen.
  - Config is a TOML table per camera (appendix): `camera` (name), `screen`, `map_prefix`, `cam_prefix` (for example `XF:07ID-BI{BPM:16}cam1:`), `pixel_mm`, `magnification`, `center_px = [cx, cy]`, `flip_x`, `flip_y`, `counts_per_flux` and `max_counts` (default 4095).
  - It subscribes to `{screen}:Inserted`, `:CenX`, `:CenY`, `:SigX`, `:SigY` (of the screen's node, measured at the screen), the screen's flux, and the camera's `AcquireTime`.
  - On startup it writes `SimMode` = Peaks, `PeakNumX` = `PeakNumY` = 1, `PeakStepX` = `PeakStepY` = 0 and `Offset` = 0.
  - On each change it writes the following, with `px = cen_mm * magnification / pixel_mm`, rounded, plus centre and flips:
    - `PeakStartX/Y` from the centroid.
    - `PeakWidthX/Y` = max(1, round(sig\_mm \* magnification / pixel\_mm)).
    - `Gain` from `counts_per_flux * flux * AcquireTime`, clipped at `max_counts`.
    - `Noise` as a small fixed floor.
  - Screen out, no beam, or the spot more than 3 sigma outside the sensor all give `Gain` = 0, so the image shows only noise.
  - It never writes `Acquire` or plugin settings: plans and staff own those.
- **Verify against the real driver before relying on it.** Read `computePeaksArray` (or its equivalent) in ADSimDetector's `simDetector.cpp` at the version in the container. Check how `Gain`, `GainX/GainY`, `PeakWidth` and `PeakVariation` combine, and whether width is sigma or FWHM. Set the bridge's conversions to match, and note it under Decisions. You can't run containers, so leave the live check against `bpm16` (including its real `cam1:` prefix) as a hand-over item for Jamie.
- Tests: a fake caproto IOC serving the simDetector Peaks PVs (`tests/optics/fake_simdetector.py`), the map IOC with the example layout, and the bridge. Moving fake M1 pitch moves `PeakStartX` by the expected pixel count. Withdrawing the screen sets `Gain` to 0. Doubling `AcquireTime` doubles `Gain` until clipping.
- Out of scope here: a pvaDriver/ADURL camera for clipped or non-Gaussian spots. Note it in the docs as the next camera step.

**Done when** the bridge tests pass and `docs/beam-optics.md` has a "camera bridge" section with a sample config.

### Step D. The beam at the sample

- `sdk.BeamInput(map_prefix, node, fields=("Flux", "Energy", "Bandwidth"))` gains an optional `fields` argument. Asking for `CenX`, `CenY`, `SigX`, `SigY` subscribes to those too. A missing PV leaves the value `None`, with no error.
- In `devices/manipulator.py`, when the beam input has `SigX` and `SigY`, overlap and spot position use the real beam. Overlap is `0.5 * (erf((edge_hi - cen) / (sqrt(2) * sig)) - erf((edge_lo - cen) / (sqrt(2) * sig)))` per axis, with the sample's footprint at angle r. It replaces `norm_erf(-distance, 1)`.
  - The mapping from beam frame to manipulator frame is a config key on the manipulator in `sim_conf.toml`, for example `beam_frame = { x = "x", z = "-y" }` (manipulator x along beam x, +z down, so z = -y). Check it against the axis comments in claude-pods `devices.toml` (appendix), not by guessing.
  - Without those fields, keep today's behaviour exactly.
- The layout's `marker` element at the sample `s` (on node `es_chamber`) provides the moments.
- Charging and noise (Run 2) stay as they are. Charging spots follow the true beam position, since spot identity uses the sample coordinates the beam hits.
- Tests (in-process, like `tests/sim/test_vacuum.py`, with a fake `BeamInput`): an edge scan's half-height point moves with `CenX`, and its 10 to 90% width scales with `SigX`. Old tests pass unchanged with no fields.

**Done when** an integration test shows that an M3 pitch change moves the manipulator's edge-scan centre by the amount the optics predicts.

### Step E. Effects (needs the sim control `Effect` API)

The map IOC gets its own `EffectRegistry(process="map")`. It serves `SIMCTL:map:Manifest` and `SIMCTL:map:Seed` and registers the effects below, owned by layout element names. With every effect off, the output must be identical to Step D's. Each effect is unit-tested in the engine, and one integration test toggles an effect through `nbs-sim-ctl`.

| Effect | Parameters (units) | Behaviour | State |
| --- | --- | --- | --- |
| `m1.thermal_drift` (any mirror) | `max_urad` (default 20), `tau_s` (600), `ref_current_ma` (400) | Pitch offset relaxes toward `max_urad * I / ref_current_ma` while beam is on, and toward 0 when off, with time constant `tau_s`, where I is the ring current read from the `[beam] flux` input | offset, µrad |
| `source.orbit_step` | `dx_mm`, `dy_mm`, `dxp_mrad`, `dyp_mrad` (0) | Adds a fixed centroid offset at the source while enabled | none |
| `source.orbit_jitter` | `sigma_x_mm`, `sigma_y_mm` (0.005), `period_s` (1) | Redraws a random centroid offset every `period_s` from the seeded generator | current dx, mm |
| `<mirror>.pitch_backlash` | `width_urad` (5) | The effective pitch follows the readback only once the readback leaves a deadband of `width_urad` around it, so reversing direction gives no motion at first | effective minus readback, µrad |
| `<screen>.burn` | `depth` (0.5), `x_mm`, `y_mm`, `radius_mm` (0.3) | Multiplies the profile by `1 - depth * exp(-r^2 / 2 radius^2)`. With the Peaks bridge, it scales Gain by the burn factor at the centroid | none |
| `<camera>.off` | none | Registered by the bridge (process `adsim_bridge`): Gain 0 while enabled | none |

**Done when** the example scenario `examples/scenarios/m1-drift.toml` (enable `m1.thermal_drift` at 10 s, step the orbit at 60 s) runs at `--time-scale 20` against the example sim. The log and the `fs1:CenX` history agree.

### Step F (optional). Mono dispersion and geometric bandwidth

- A `grating` element applies flat-mirror terms in its plane (y for the claude mono), plus `u' += D * delta` with `D` in mrad per unit δ (layout key `dispersion_mrad`). The exit slit becomes a `slit` element with `top`/`bottom` from the `eslit` gap (µm to mm, centred at 0).
- `Bandwidth` at the mono node becomes `2.355 * E * rms(delta of survivors)`. This is behind a layout flag `[optics] bandwidth_from_optics = false` (default), so `ExitSlit`'s formula stays in charge until Jamie switches it.
- When the flag is on, remove `nodes.mono.transmission` from the overlay to avoid counting the exit slit twice (Step B warns).
- Tests: bandwidth grows linearly with gap above the floor set by source size, and a calibration constant makes it match `ExitSlit` at 50 µm, 285 eV.

### Docs and hand-over

- `docs/beam-optics.md`: Conventions, the layout schema with the example, the PV list, the camera bridge, effects, and a Decisions list for every deviation from this plan.
- A hand-over note covering:
  - The commit list.
  - How to run the tests.
  - What Jamie must check live: bridge against `bpm16`, cam prefix, Peaks semantics.
  - What to port to claude-pods: the `examples/claude-optics/` diffs.
  - Anything left undone.

## Risks and open questions

**Risks.**

- **Plausible but wrong.** A linear model can look convincing while getting signs or scales wrong: which way a pitch moves the spot, or how much a slit clips. The xrt comparison and a staff review of the claude-pods layout catch most of this.
- **Sign conventions.** Motor directions, camera image orientation and beam frame axes must agree with what real devices and plans assume. One conventions table in the layout docs, with tests, avoids silent flips.
- **Map IOC load.** Particle tracking at 10 Hz plus screen profiles adds CPU and CA traffic to the IOC that also serves beam status. Mitigations: recompute only when an input changes, coarse profiles, and a separate process if needed (which revisits deferred Phase 1b).
- **Camera interface scope.** An areaDetector subset can grow without end. Pin it to what the actual SST camera ophyd classes use.

**Open questions for you.**

- [ ] Which alignment workflows first? The fidelity table is a guess; your top two or three set Phase C's done-when.
- [ ] Which camera and screen ophyd classes the bluesky side uses at SST. This is partly answered: HAXPES runs areaDetector simDetector containers, so the camera side is plain areaDetector. A screen in/out class for nbs-bl is still open.
- [ ] Is it fine for the fictional claude beamline to gain front-end slits, two screens and cameras, and focusing mirror benders?
- [ ] Real-ish SST geometry (distances, grazing angles, focal lengths) as a starting point, or invented values?
- [ ] Should an agent see camera images (PNG through nbs-cli), or only stats, in the first trials? Also, for the implementer: the URL of the caproto `no_macros` fork, if the baseline tests need it; whether `t/beam-optics` may be pushed to github.com/xraygui/nbs-sim or should come back as a bundle; and the live checks Jamie does on grettir after hand-over (the bridge against `bpm16`, its real `cam1:` prefix, and the Peaks gain and width semantics).

## Appendix: the claude beamline files

The fictional "claude" beamline lives in claude-pods, which has no public remote. These are its startup files as of 2026-11-21, copied as they are apart from shortened comments and `_desc` strings. Copy them to `examples/claude-optics/` in nbs-sim, then apply the additions in A.5 to A.7. `samples/sim_truth.csv` is not reproduced: drop the `sample_file` key in the example, or make a two-row CSV with columns as in `src/nbs_sim/samples.py`.

### A.1 `beam_map.toml`

```toml
# Beam map of the simulated "claude" beamline, for the beam map IOC.
# Node keys: upstream, desc, blocked_when, selected_when. A condition is
# { pv = "...", <op> = value } with op one of eq ne lt le gt ge, or
# between = [lo, hi] (inclusive). A list of blocked_when conditions blocks if
# any holds; a list of selected_when conditions selects only if all hold.

[map]
name = "claude"
prefix = "NBS_MAP:"
desc = "Simulated soft X-ray NEXAFS beamline with one endstation"

[beam]
on_when = { pv = "NBS_SIM:Real-I", gt = 1 }

[nodes.front_end]
desc = "Front-end photon shutter, controlled by the facility."
blocked_when = { pv = "NBS_SIM:fe_shutter:Pos-Sts", ne = 0 }

[nodes.m1]
upstream = "front_end"
desc = "M1 deflecting mirror."

[nodes.mono]
upstream = "m1"
desc = "Monochromator."

[nodes.gv_mono]
upstream = "mono"
desc = "Gate valve after the mono, closed by the EPS above 1e-8 Torr."
blocked_when = { pv = "NBS_SIM:gv_mono:Pos-Sts", ne = 0 }

[nodes.m3]
upstream = "gv_mono"
desc = "M3 mirror. Its X position picks which branch gets beam."

[nodes.branch_es]
upstream = "m3"
desc = "Branch to the claude endstation."
selected_when = { pv = "XF:07ID1-OP{Mir:M3ABC-Ax:X}Mtr_MON", between = [-1, 1] }

[nodes.branch_other]
upstream = "m3"
desc = "Branch B, to another endstation; not simulated."
selected_when = { pv = "XF:07ID1-OP{Mir:M3ABC-Ax:X}Mtr_MON", between = [5, 15] }

[nodes.psh7]
upstream = "branch_es"
desc = "Endstation photon shutter, staff controlled."
blocked_when = { pv = "NBS_SIM:psh7:Pos-Sts", ne = 0 }

[nodes.gv_es]
upstream = "psh7"
desc = "Gate valve in front of the endstation chamber, closed by the EPS above 1e-6 Torr."
blocked_when = { pv = "NBS_SIM:gv_es:Pos-Sts", ne = 0 }

[nodes.es_chamber]
upstream = "gv_es"
desc = "Endstation chamber with the i0 and sample current detectors."
```

### A.2 `beam_map.sim.toml`

```toml
# Sim overlay: physics inputs from which the map IOC serves Transmission,
# Flux, Energy and Bandwidth for every node. Read only in sim mode.
# An input is { pv = "...", scale = 1.0 } or a fixed { value = ... }.

[beam]
flux = { pv = "NBS_SIM:Real-I" }   # sim ring current (mA); 0 after a dump

[nodes.mono]
transmission = { pv = "NBS_SIM:eslit:transmission" }
energy = { pv = "XF:07ID1-OP{Mono:PGM1-Ax::ENERGY_MON" }
bandwidth = { pv = "NBS_SIM:eslit:Resolution" }
```

### A.3 `devices.toml` (control side, as nbs-bl loads it)

```toml
# `_node` places each device on a beam map node; `_desc` is a one-line
# description for agents. Keys starting with `_` are dropped before the
# device is built, by both nbs-core and nbs-sim.

[en]
_target = "sst_base.energy.EnergySoftFactory"
_group = "source"
_node = "mono"
_desc = "Beamline photon energy (mono + undulator)."
_load_order = 2
prefix = ""
name = "en"

[energy]
_alias = "en.energy"
_group = "motors"
_load_order = 2
_role = "energy"

[eslit]
_target = "sst_base.motors.PrettyMotor"
_group = ["motors", "apertures"]
_role = "slits"
_node = "mono"
_desc = "Mono exit slit gap in um (5-500)."
prefix = "NBS_SIM:eslit:"
name = "eslit"

[mir1]
_target = "sst_base.mirrors.FMBHexapodMirror"
_group = "mirrors"
_node = "m1"
_desc = "M1: gold-coated plane mirror that deflects the beam horizontally; hexapod."
prefix = "XF:07IDA-OP{Mir:M1"
name = "mir1"
kind = "hinted"

[mir3]
_target = "sst_base.mirrors.FMBHexapodMirror"
_group = "mirrors"
_node = "m3"
_desc = "M3: gold-coated toroidal focusing mirror; its X position picks the branch."
prefix = "XF:07ID1-OP{Mir:M3ABC"
name = "mir3"
kind = "hinted"

[fe_shutter]
_target = "nbs_bl.devices.EPS_Shutter"
_group = "shutters"
_node = "front_end"
_desc = "Front-end photon shutter."
shutter_type = "FE"
prefix = "NBS_SIM:fe_shutter:"
name = "fe_shutter"
openval = 0
closeval = 1

[psh7]
_target = "nbs_bl.devices.EPS_Shutter"
_group = "shutters"
_node = "psh7"
_desc = "Endstation photon shutter."
_role = "default_shutter"
shutter_type = "PH"
prefix = "NBS_SIM:psh7:"
name = "psh7"
openval = 0
closeval = 1

[mono_pressure]
_target = "ophyd.EpicsSignalRO"
_group = "vacuum"
_node = "mono"
_baseline = true
_desc = "Mono tank pressure in Torr."
prefix = "NBS_SIM:mono_pressure:P:Raw-I"
name = "mono_pressure"

[gv_mono]
_target = "nbs_bl.devices.EPS_Shutter"
_group = "gatevalves"
_node = "gv_mono"
_baseline = true
_desc = "Gate valve after the mono."
shutter_type = "GV"
prefix = "NBS_SIM:gv_mono:"
name = "gv_mono"
openval = 0
closeval = 1

[es_pressure]
_target = "ophyd.EpicsSignalRO"
_group = "vacuum"
_node = "es_chamber"
_baseline = true
_desc = "Endstation chamber pressure in Torr."
prefix = "NBS_SIM:es_pressure:P:Raw-I"
name = "es_pressure"

[gv_es]
_target = "nbs_bl.devices.EPS_Shutter"
_group = "gatevalves"
_node = "gv_es"
_baseline = true
_desc = "Gate valve in front of the endstation chamber."
shutter_type = "GV"
prefix = "NBS_SIM:gv_es:"
name = "gv_es"
openval = 0
closeval = 1

[i0]
_target = "nbs_bl.devices.ophScalar"
_group = "detectors"
_node = "es_chamber"
_desc = "Gold mesh drain current; incoming intensity."
_role = "intensity_detector"
prefix = "NBS_SIM:i0:"
name = "i0"

[ref]
_target = "nbs_bl.devices.ophScalar"
_group = "detectors"
_node = "es_chamber"
_desc = "Energy reference mesh just upstream of i0."
prefix = "NBS_SIM:ref:"
name = "ref"

[sc]
_target = "nbs_bl.devices.ophScalar"
_group = "detectors"
_node = "es_chamber"
_desc = "Sample drain current; peaks when the sample is in the beam."
_role = "direct_alignment"
prefix = "NBS_SIM:sc:"
name = "sc"

[manipulator]
_target = "nbs_bl.sim.manipulator.ManipulatorBuilder"
_group = "manipulators"
_node = "es_chamber"
_desc = "4-axis sample manipulator (x, y, z, r) holding the sample bar."
_role = "primary_sampleholder"
# Real motor axes in the es_chamber frame (beam along -y, +z down, rotation
# about z). The manipulator hangs above the beam spot, pointing down.
_axes.x = { dir = "x", desc = "horizontal, across the beam" }
_axes.y = { dir = "y", desc = "horizontal, along the beam" }
_axes.z = { dir = "z", desc = "vertical; +z moves down toward the beam; z=0 load, z=464 bare end at the beam, z=364 with a 100 mm bar" }
_axes.r = { about = "z", desc = "bar rotation" }
_sample_frame.x = "horizontal, in the sample surface"
_sample_frame.y = "vertical, in the sample surface (along the bar)"
_sample_frame.z = "surface normal"
_sample_frame.r = "incidence angle in degrees; 0 is grazing on side 1; default 45"
prefix = "NBS_SIM:manipulator:"
name = "manip"

[manipx]
_alias = "manipulator.x"
_group = "motors"

[manipy]
_alias = "manipulator.y"
_group = "motors"

[manipz]
_alias = "manipulator.z"
_group = "motors"

[manipr]
_alias = "manipulator.r"
_group = "motors"

[ring_current]
_target = "ophyd.EpicsSignalRO"
_group = "signals"
_role = "beam_current"
_baseline = true
_desc = "Storage ring current in mA; 0 means the beam is dumped."
prefix = "NBS_SIM:Real-I"
name = "ring_current"

[beam_map]
_target = "nbs_bl.beam_map.BeamMapFactory"
_desc = "Beamline map: node tree and beam status."
_role = "beam_map"
map_file = "beam_map.toml"
endstation = "es_chamber"
```

### A.4 `sim_conf.toml`

```toml
[loaders]
"ophScalar" = "nbs_sim.devices.detectors.GenericDetector"
"EPS_Shutter" = "nbs_sim.devices.shutters.SSTShutter"
"ManipulatorBuilder" = "nbs_sim.devices.manipulator.Manipulator"
"EnergySoftFactory" = "nbs_sim.devices.energy.SST1Energy"
"FMBHexapodMirror" = "nbs_sim.devices.mirrors.FMBHexapodMirror"
"PrettyMotor" = "nbs_sim.devices.slits.ExitSlit"

[devices]
i0 = { kind = "i0", noise = "poisson", count_rate = 400 }
sc = { kind = "sc", noise = "poisson", count_rate = 400 }
ref = { kind = "ref" }
ring_current = { _target = "nbs_sim.devices.signals.RingCurrent" }
mono_pressure = { _target = "nbs_sim.devices.vacuum.VacuumGauge", prefix = "NBS_SIM:mono_pressure:", base = 3e-10 }
es_pressure = { _target = "nbs_sim.devices.vacuum.VacuumGauge", prefix = "NBS_SIM:es_pressure:", base = 1e-8 }
gv_mono = { _target = "nbs_sim.devices.vacuum.InterlockedGateValve", gauge = "mono_pressure", trip_above = 1e-8 }
gv_es = { _target = "nbs_sim.devices.vacuum.InterlockedGateValve", gauge = "es_pressure", trip_above = 1e-6 }
en = { _role = "energy", _load_order = 1 }
# Exit slit: resolution FWHM = sqrt((dispersion * gap * (E/ref_energy)^2)^2 + floor^2)
eslit = { dispersion = 0.01, ref_energy = 285.0, floor = 0.02, saturation_gap = 200.0, value = 50 }
manipulator = { sample_file = "samples/sim_truth.csv", charging = { first_amplitude = 2.0, first_tau = 120.0, repeat_amplitude = 0.5, repeat_tau = 40.0, recover_tau = 3600.0, gap = 10.0, energy_reset = 5.0, spot_size = 1.0 } }
```

### A.5 Additions to the example map (new nodes)

This adds front-end slits after the shutter, a screen after M1 and a screen in front of the sample. The upstream links of `m1`, `mono` and `es_chamber` change to make room.

```toml
[nodes.fe_slits]
upstream = "front_end"
desc = "Front-end four-blade slits."

[nodes.m1]
upstream = "fe_slits"            # was front_end
desc = "M1 deflecting mirror."

[nodes.fs1]
upstream = "m1"
desc = "Fluorescent screen after M1, imaged by a camera; blocks the beam when in."
blocked_when = { pv = "NBS_SIM:fs1:In-Sts", eq = 1 }

[nodes.mono]
upstream = "fs1"                 # was m1
desc = "Monochromator."

[nodes.fs_es]
upstream = "gv_es"
desc = "Screen in front of the sample position; blocks the beam when in."
blocked_when = { pv = "NBS_SIM:fs_es:In-Sts", eq = 1 }

[nodes.es_chamber]
upstream = "fs_es"               # was gv_es
desc = "Endstation chamber with the i0 and sample current detectors."
```

### A.6 Additions to the example devices and sim config

```toml
# devices.toml
[fe_slits]
_target = "sst_base.slits.FMBOQuadSlits"   # check the real class name in sst-base
_group = ["apertures"]
_node = "fe_slits"
_desc = "Front-end slits: four blades, mm."
prefix = "XF:07IDA-OP{Slt:FE-Ax:"
name = "fe_slits"

[fs1]
_target = "ophyd.EpicsSignal"            # until nbs-bl has a screen class
_group = ["screens"]
_node = "fs1"
_desc = "Screen after M1 (in = 1)."
prefix = "NBS_SIM:fs1:In-Sts"
write_pv = "NBS_SIM:fs1:Cmd:In-Cmd"
name = "fs1"

[fs_es]
_target = "ophyd.EpicsSignal"
_group = ["screens"]
_node = "fs_es"
_desc = "Screen in front of the sample (in = 1)."
prefix = "NBS_SIM:fs_es:In-Sts"
write_pv = "NBS_SIM:fs_es:Cmd:In-Cmd"
name = "fs_es"

# sim_conf.toml
[loaders]
"FMBOQuadSlits" = "nbs_sim.devices.slits.FMBOQuadSlits"

[devices]
fs1 = { _target = "nbs_sim.devices.screens.Screen", prefix = "NBS_SIM:fs1:" }
fs_es = { _target = "nbs_sim.devices.screens.Screen", prefix = "NBS_SIM:fs_es:" }
```

Check how `generate_device_config` treats a `[devices]` entry with `_target` but no `devices.toml` class (as `ring_current` does today), and how `ophyd.EpicsSignal` takes `write_pv` through the loader. Adjust the example rather than the loader if they differ.

### A.7 Proposed `beam_optics.sim.toml` (fictional geometry)

Every number marked PLACEHOLDER is invented. That's fine for the fictional beamline, but list them in the docs so staff can replace them. Check the pitch and translation units of the sim hexapod readbacks in `devices/mirrors.py`, and set `scale` so the engine gets mrad and mm.

```toml
[optics]
version = 1
n_particles = 4000
seed = 1
update_period_s = 0.1
profile_bins = [64, 64]

[source]
node = "front_end"
s = 0.0
undulator_length_m = 2.0                              # PLACEHOLDER
energy = { pv = "XF:07ID1-OP{Mono:PGM1-Ax::ENERGY_MON" }
sigma_e = { x_mm = 0.10, xp_mrad = 0.020, y_mm = 0.010, yp_mrad = 0.005 }   # PLACEHOLDER
bandwidth_rel = 0.0

[[element]]
name = "fe_slits"
node = "fe_slits"
type = "slit"
s = 20.0                                              # PLACEHOLDER
top      = { pv = "XF:07IDA-OP{Slt:FE-Ax:T}Mtr.RBV", sign = 1 }
bottom   = { pv = "XF:07IDA-OP{Slt:FE-Ax:B}Mtr.RBV", sign = 1 }
inboard  = { pv = "XF:07IDA-OP{Slt:FE-Ax:I}Mtr.RBV", sign = 1 }
outboard = { pv = "XF:07IDA-OP{Slt:FE-Ax:O}Mtr.RBV", sign = 1 }
# check FMBOQuadSlits blade sign and gap/centre semantics in devices/slits.py

[[element]]
name = "m1"
node = "m1"
type = "mirror"
s = 25.0                                              # PLACEHOLDER
plane = "x"                                           # deflects horizontally
theta_mrad = 26.0                                     # PLACEHOLDER (~1.5 deg)
length_mm = 500.0                                     # PLACEHOLDER
pitch       = { pv = "XF:07IDA-OP{Mir:M1-Ax:P}Mtr_MON", nominal = 0.0, scale = 1.0 }
translation = { pv = "XF:07IDA-OP{Mir:M1-Ax:X}Mtr_MON", nominal = 0.0, scale = 1.0 }
roll        = { pv = "XF:07IDA-OP{Mir:M1-Ax:R}Mtr_MON", nominal = 0.0, scale = 1.0 }

[[element]]
name = "fs1"
node = "fs1"
type = "screen"
s = 30.0                                              # PLACEHOLDER
inserted = { pv = "NBS_SIM:fs1:In-Sts", eq = 1 }
extent_mm = [-10.0, 10.0, -10.0, 10.0]
blur_mm = 0.05

[[element]]
name = "mono_aperture"
node = "mono"
type = "aperture"
s = 35.0                                              # PLACEHOLDER
shape = "rect"
half_x_mm = 15.0
half_y_mm = 5.0
# Step F replaces this with a grating plus the exit slit

[[element]]
name = "m3"
node = "m3"
type = "mirror"
s = 45.0                                              # PLACEHOLDER
plane = "x"
theta_mrad = 26.0                                     # PLACEHOLDER
length_mm = 300.0                                     # PLACEHOLDER
focal_x_m = 4.5                                       # 1/f = 1/45 + 1/5: focus at the sample
focal_y_m = 4.5
pitch       = { pv = "XF:07ID1-OP{Mir:M3ABC-Ax:P}Mtr_MON", nominal = 0.0, scale = 1.0 }
translation = { pv = "XF:07ID1-OP{Mir:M3ABC-Ax:Y}Mtr_MON", nominal = 0.0, scale = 1.0 }
# X selects the branch (beam map), so it isn't the normal translation here;
# check which hexapod axis is normal to M3's surface in the sim

[[element]]
name = "fs_es"
node = "fs_es"
type = "screen"
s = 49.5                                              # PLACEHOLDER
inserted = { pv = "NBS_SIM:fs_es:In-Sts", eq = 1 }
extent_mm = [-2.0, 2.0, -2.0, 2.0]

[[element]]
name = "sample"
node = "es_chamber"
type = "marker"
s = 50.0
```

Camera bridge config for the example (Step C), in `examples/claude-optics/adsim_bridge.toml`:

```toml
[[camera]]
camera = "cam_fs1"
screen = "fs1"
map_prefix = "NBS_MAP:"
cam_prefix = "XF:07ID-BI{BPM:16}cam1:"     # verify on the real container
pixel_mm = 0.0055
magnification = 0.1                         # 20 mm field on a ~1100 px sensor
center_px = [512, 512]
flip_x = false
flip_y = true                               # image rows run downward
counts_per_flux = 2000.0
max_counts = 4095
```
