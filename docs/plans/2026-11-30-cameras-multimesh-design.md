# Design: screen cameras and the multimesh reference ladder (Step C, part 1)

Written 2026-11-30 with Jamie. Branch `t/optics-cameras` in nbs-sim and claude-pods, stacked on `t/xrt-optics` (worktrees `~/work/xraygui/wt/optics-cameras/{nbs-sim,claude-pods}`). This narrows Step C of `docs/plans/optics-next-steps.md`; read that file's "Where things stand" first. The 42 m beam-defining slit and the beam-pipe apertures are **deferred**. Step E (effects) is out of scope.

## Intent

Give the claude-pods sim the beam diagnostics a real SST branch has, so agents and people can align with them the way they would on the floor:

- a **screen after M1** (`fs1`) with a camera;
- a **multimesh reference ladder** before the sample, as on ucal: elemental meshes that give the energy reference (`ref`) and a phosphor screen with a camera.

Screens are only seen when inserted, and an inserted screen blocks everything downstream. Camera images must be *real*: built from the optics ray bundle, so clipped, steered or non-Gaussian spots look right, and the live image, the Stats plugin and saved files all agree.

## Goals

1. `fs1`: an in/out screen after M1. Inserted, it blocks downstream (the beam map Reason names it) and its camera shows the spot. Moving M1 pitch moves the camera spot by the predicted pixel count.
2. Multimesh: a second sim manipulator, 1 axis, built on the sample manipulator's ray machinery. It computes overlaps and fractions, and `ref` reads the mixture of reference spectra the beam hits. Meshes pass 80% of the beam. Moving to the phosphor blocks downstream and its camera shows the spot.
3. nbs-bl's existing `eref_sample=` scan argument moves the ladder to the right mesh (`reference_sampleholder` role, `has_motorized_eref`), with no plan changes.
4. Cameras are plain areaDetector to bluesky: `SingleTrigger`, Stats, Image, HDF5.

## Non-goals

- The 42 m beam-defining slit, apertures and pipes (deferred), the exit slit and mono dispersion (Step F), and optics effects (Step E).
- Measured reference spectra. They're synthetic now, and HOPG data from Jamie drops in later.
- Camera images in Tiled (Jamie: not in this step, but it will come). Stats values reach runs as ordinary readings. Keep the HDF5 path on a named volume, so Tiled can mount it later.
- Ray-accurate clipping by the ladder (Claude's call). The ladder frame scales intensity through the overlay. The sample manipulator still gets the unclipped `sample:Rays`, so spot shape and sample fractions ignore ladder clipping. Revisit together with the deferred slit.
- PNG images for agents through `nbs-cli` (still an open question from the original plan).

## Anti-goals (failure even if it "works")

- Stats computed from a different image than the one displayed or saved. This is why the Peaks bridge was rejected.
- Any change to **nbs-bl**. Jamie wants to avoid it: import its classes, don't edit them.
- Camera or optics code in the **map IOC** (real operations run it), or camera code in the optics IOC.
- Changed behaviour for other profiles. The ucal profile maps `MultiMeshBuilder` to `nbs_sim.devices.manipulator.MultiMesh`. Without the new configuration, `MultiMesh` must stay a plain motor and `ref` must keep its fixed `all_ref` spectrum.

## Approaches considered

**Camera image path** (decided after a spike, see "Spike findings"):

1. **pvaDriver fed from Python (chosen).** A stock `prjemian/synapps` container runs `pvaDriverApp` with all common plugins. A Python `p4p` server publishes NTNDArray frames. The image is real everywhere, with no custom container image.
2. ADURL reading image files. Rejected: file handoff, atomic writes, 8/16-bit only.
3. simDetector Peaks with a sim ophyd class saving the real image. Rejected: Stats and the live image are a single Gaussian, and the sim class drifts from the real camera classes.

**Where the frames are made** (Jamie chose A):

- **A. One generic camera bridge process, `nbs-sim-camera` (chosen).** Each camera is configured with one ray PV in its screen's own frame. The screen's owner publishes the rays. No camera code goes in the IOCs, and adding a camera is configuration only.
- B. Inside the optics IOC. Rejected: it would duplicate the multimesh geometry and make the optics IOC a CA client of the cameras.
- C. Each IOC publishes its own camera. Rejected: the trigger, exposure and noise logic would be written twice.

**Deployment** (Jamie): one synApps container per camera. One `p4p` server in the bridge serves every camera's image PV.

## Spike findings (2026-11-30, throwaway, stock image, verified)

- `prjemian/synapps:latest` has `pvaDriverApp` and `URLDriverApp` at `/opt/synApps/support/areaDetector-R3-11/{pvaDriver,ADURL}/iocs/*/bin/linux-x86_64/`, with all `commonPlugins.cmd` plugins. `optics-next-steps.md` says neither is present; that's wrong, so correct it.
- A custom `st.cmd` is enough. It sources `.../iocPvaDriver/envPaths`, calls `pvaDriverConfig(PORT, PVNAME, 0,0,0,0)`, loads `pvaDriver.template` as `cam1:`, an Int16 `NDStdArrays` `image1:`, then `< $(ADCORE)/iocBoot/commonPlugins.cmd`. Keep stdin open (`tail -f /dev/null | pvaDriverApp st.cmd`) or the IOC shell exits.
- An ophyd `SingleTriggerV33` + `AreaDetectorCam` + `ImagePlugin` + `StatsPluginV33` + HDF5 (`FileStoreHDF5IterativeWrite`) camera worked. Image, Stats and HDF5 frames were bit-identical to the published frames, and Stats sigma showed the clipping.
- **pvaDriver's monitor stops when `Acquire` goes to 0, and a restart does not redeliver the current value.** So the bridge must post when it sees the trigger: on `cam1:Acquire` going to 1, wait `AcquireTime`, render, post. This also makes ophyd `HDF5Plugin.warmup()` reliable; it hung when frames were instant.
- After a publisher restart, pvaDriver reconnects only after its search backoff (6–24 s seen). Writing `cam1:PvName` (same value) forces a reconnect.
- The IOC and every CA client of `image1:ArrayData` need `EPICS_CA_MAX_ARRAY_BYTES` (10000000 was used).
- The spike client code (`spike2.py`) is in Claude job dir `01a36f99/tmp/pvaspike`, which is deleted with the job. Everything above is enough to rebuild it.

## Design

### 1. Reference spectra (nbs-sim + claude-pods data)

- The ladder's truth is a CSV in the existing sample-file spirit: one row per position. Proposed columns: `position_id, name, y1, y2, width, kind, transmission, spectrum`.
  - `kind` is `mesh`, `blank`, `phosphor` or `photodiode`.
  - `y1/y2` is the motor range from ucal's `refsamples`. The centre is where the motor goes.
  - `spectrum` is a two-column `energy,yield` CSV.
- Positions and materials are copied from `ucal/multimesh.py`: C, HOPG, CaF2, TiN, V, Mn, CrFeCoNi, Blank, Photodiode, Phosphor (4–6 mm).
- **Synthetic spectra:** a small generator in nbs-sim writes one CSV per material, using an edge step plus white-line peak per edge, normalised like the existing sim spectra. Edges:
  - C K
  - Ca L₂,₃ and F K
  - Ti L₂,₃ and N K
  - V L₂,₃
  - Mn L₂,₃
  - Cr, Fe, Co and Ni L₂,₃
- **CrFeCoNi is heavily oxidized** (Jamie): it shows a generic O K oxide spectrum on top of its Cr, Fe, Co and Ni L edges, and it is the O K reference. ucal's alias table already maps `o` to it.
- **Contamination (Claude's call):** metal meshes get a weak C K contamination feature, as real meshes have. Keep it small enough that C scans still prefer the C mesh.
- **Calibration edges (Claude's call):** choose the synthetic edge energies deliberately and record them. The KB page states the values agents calibrate against, so it must quote the generated truth. Keep C 284.3, N 399.4 and O 530.3 eV (today's KB values) unless the new spectra force a change.
- **HOPG has its own file and must differ from plain C K.** It gets a sharp π* (≈285.4 eV) and a sharp σ* exciton (≈291.6 eV). Jamie will supply measured HOPG data to replace it, so the file is the drop-in point.
- The generated CSVs live in claude-pods (`startup/references/`). The generator is a script, so they can be regenerated.

### 2. Sim multimesh (nbs-sim, `devices/manipulator.py`)

- `MultiMesh` keeps its `MMesh}Mtr` motor. With new optional config (`beam_rays`, `reference_file`, `beam_frame`) it becomes ray-traced, like `ManipulatorBase`:
  - It subscribes to `beam_rays` and traces the rays onto the ladder's rectangles at the current motor position.
  - It caches hits per (position, bundle).
  - It serves `transmission`, `Sim:Overlap`, `Sim:SampleID` and `Sim:Fractions` at the same 0.2 s cadence.
- Transmission downstream is the ray-weighted sum: mesh 0.8, blank 1.0, phosphor 0, photodiode 0, ladder frame 0. Off the ladder ends it is 1.0.
- `Phosphor:Rays` publishes the rays that land on the phosphor, as flat 5-tuples in the phosphor's own frame (mm about the phosphor centre). It is empty when nothing hits.
- Without `beam_rays` the class behaves exactly as today. That's the ucal anti-goal.
- Ladder orientation in the beam frame, the mesh width across the beam (proposed 10 mm) and the sign convention are the builder's call. Document them, and test that `motor = centre` puts the beam on that mesh's centre.

### 3. `ref` detector (nbs-sim)

- Today `kind = "ref"` reads `parent.refspl` (`all_ref.npz`). New: if the sim beamline has a ray-traced reference holder, `ref` reads `flux × Σ fraction × spectrum(E)`, with the same mono broadening as now.
  - Meshes contribute their spectrum.
  - The photodiode position contributes flat flux. Jamie confirmed the photodiode reads flux.
  - Blank and phosphor contribute nothing.
- Otherwise it keeps today's behaviour.
- **`ref` moves to the `multimesh` map node (Claude's call).** The map's Flux at a node is the flux arriving there, before the node's own transmission. So `ref` reads the incident flux, and it neither gets the 0.8 mesh factor twice nor reads 0 on the photodiode. Do this in claude-pods `devices.toml` (`_node`) and wherever the sim takes `ref`'s flux.
- The reference holder is found the way `sample_manipulator()` finds the sample one: by its role (`reference_sampleholder`). Its exact wiring is the builder's call.

### 4. Sim screen device (nbs-sim)

`nbs_sim.devices.screens.Screen`, modelled on `SSTShutter`, as in `optics-next-steps.md`:

- PVs `Cmd:In-Cmd`, `Cmd:Out-Cmd`, `In-Sts` (1 = in) and `Pos-Sts` (0 out, 1 in, 2 moving), with `move_time` defaulting to 2 s.
- Registered in the `nbs_sim.devices` entry point.

### 5. Camera bridge (nbs-sim, `nbs_sim.camera`, console script `nbs-sim-camera`)

- A config TOML lists cameras. Each entry has:
  - `name`
  - `cam_prefix` (the pvaDriver IOC prefix)
  - `image_pv` (served by the bridge)
  - `rays_pv`
  - optional `visible_when` PV condition (e.g. `NBS_SIM:fs1:In-Sts eq 1`)
  - optional `path_clear_pv` (the map's `{node}:PathClear`, so a closed upstream shutter gives a dark frame)
  - sensor `nx, ny`, `pixel_mm`, `centre_mm`, `orientation` (flips or rotation)
  - phosphor `blur_mm`
  - `counts_per_unit` (counts per unit ray weight per second), `dark`, `read_noise`, shot noise, and 16-bit saturation
- **Render:** histogram ray positions × weights onto the sensor, blur, scale by `AcquireTime` × `counts_per_unit` (× ring current, if a PV is given), add noise, clip, and post as uint16.
- **Triggering (from the spike):**
  - Watch `cam1:Acquire` (and `ImageMode`, `NumImages`, `AcquirePeriod`).
  - On a rising edge, post one frame after `AcquireTime`.
  - In Multiple or Continuous mode, keep posting every `max(AcquireTime, AcquirePeriod)` while `Acquire` = 1, so a GUI live view works.
  - On bridge start, write each camera's `cam1:PvName` to force pvaDriver to reconnect.
- The ray-PV contract is the only coupling. fs1 uses the optics IOC's `NBS_OPTICS:fs1:Rays` (screen element with `rays = true`), gated by `visible_when`. The phosphor uses `NBS_SIM:<multimesh>:Phosphor:Rays`.

### 6. claude-pods

**Layout** (`startup/beam_optics.sim.toml`):
- `fs1` moves to a new map node `fs1` and gets `rays = true`. Its `inserted` condition reads `NBS_SIM:fs1:In-Sts`.
- The `fs_es` screen at 49.5 m is replaced by a `multimesh` marker at 49.5 m with `rays = true`.

**Beam map** (`startup/beam_map.toml`):
- New node `fs1` between `m1` and `mono`, with `blocked_when` `In-Sts eq 1`.
- New node `multimesh` between `gv_es` and `es_chamber`, with `blocked_when` the ladder readback inside the phosphor or photodiode ranges, so Reason names it.
  - **Blocking suspends scans (Jamie):** the `beam_map` suspender pauses whenever no beam reaches `es_chamber`, so a scan with the phosphor or photodiode in waits until the ladder moves. That's intended. Engineering scans turn suspenders off through scan keyword arguments. Don't add an exemption.
  - Every XAS scan moves the ladder: nbs-bl `plans/xas.py` defaults `eref_sample` to the scan's element. So `c_xas` goes to C, `n_xas` to TiN and `o_xas` to CrFeCoNi. Test all three.
- **Blocked on Jamie:** `beam_map.toml` has his uncommitted ring-mode `on_when` edit in the main checkout. He must commit it before these nodes are added.

**Sim overlay** (`beam_map.sim.toml`): the `multimesh` node transmission reads the sim multimesh `transmission`, so meshes give 0.8 and frame edges clip.

**`sim_conf.toml`:** add the screen and the multimesh with `beam_rays = "NBS_OPTICS:multimesh:Rays"`, `reference_file`, and `beam_frame`.

**Knowledge base (Jamie: rewrite):** `knowledge/calibration/energy-reference.md` says `ref` is one fixed film that never moves. Rewrite it for the ladder: which mesh each edge uses, that scans move it automatically (`eref_sample`), the calibration energies, and that the phosphor and photodiode block the beam and pause scans. Also update `ref`'s `_desc` in `devices.toml`.

**Bluesky devices** (`devices.toml` + a small module under `startup/`; nbs-bl untouched):
- `MultiMesh`: an nbs-bl `Manipulator1AxBase` with a `Bar1d` holder and a standard ophyd `EpicsMotor` on `MMesh}Mtr`. It has ucal's positions and element-alias `set_sample`. `_role = "reference_sampleholder"`, and `beamline.toml` sets `has_motorized_eref = true`.
- `Screen`: in, out and status, with `set("in"/"out")`.
- `ScreenCam`: `SingleTriggerV33` + `AreaDetectorCam` + Image + `StatsPluginV33` + HDF5, as in the spike.
- Verify the profile can import a module from `startup/`. If it can't, put these classes in nbs-sim (still not nbs-bl) and record why.

**Pods:**
- One synApps container per camera, from a shared `st.cmd` template with `PREFIX` and `PVNAME` per camera.
- A `camera-bridge` service from the sim image (its env has `p4p`; install nbs-sim from the checkout in `--dev`, as optics-ioc does).
- Set `EPICS_CA_MAX_ARRAY_BYTES` everywhere it's needed.
- PVA must be able to find the bridge on the pod network. Check that `EPICS_PVA_ADDR_LIST` accepts the service name, or use broadcast.
- HDF5 files go on a named volume per camera (or one shared volume). Tests read them directly with h5py. Tiled ingestion comes later (see Non-goals).

## Build stages (each independently testable)

1. Synthetic reference spectra and references CSV (HOPG distinct).
2. Ray-traced sim `MultiMesh`, `Phosphor:Rays`, and the `ref` mixture. Off-config behaviour is unchanged (test it).
3. Sim `Screen` device.
4. Camera bridge. Unit-test rendering. Integration-test triggering against a fake caproto cam IOC plus the real `p4p` server, without containers. Add an optional podman test with the stock image, skipped if podman or the image is missing.
5. claude-pods wiring: layout, map, overlay, `sim_conf`, devices module, camera and bridge pods.
6. Live trial (lock, idle-queue check, STAGE record). Checks:
   - fs1 inserted blocks downstream, with Reason `fs1`.
   - M1 pitch moves the fs1 spot by the predicted pixels.
   - `c_xas`, `n_xas` and `o_xas` move the ladder to C, TiN and CrFeCoNi, `ref` shows the edge, and i0 drops to 0.8.
   - Phosphor in: the scan suspends with Reason `multimesh`. It resumes when the ladder moves.
   - Ladder on the phosphor blocks downstream and its camera shows the ~1 mm spot.
   - Stats, image and HDF5 agree.

## Left to the builder

Ladder orientation and mesh width, sensor sizes and pixel scales (placeholders are fine, since claude-pods has no physical counterpart), counts scaling and noise numbers, edge line shapes, config key names, the pod and service names, and how the sim beamline finds the reference holder.
