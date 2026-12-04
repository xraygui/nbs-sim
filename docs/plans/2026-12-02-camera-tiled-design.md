# Camera images in Tiled, staged-baseline cameras, and a simulated bar camera

Thread `t/camera-tiled` (nbs-sim, nbs-bl, claude-pods, nbs-agents; base `agent-dev`). 2026-12-02.

## Intent

claude-pods already has two simulated screen cameras (`fs1_cam`, `mesh_cam`:
pvaDriver IOCs fed by the nbs-sim camera bridge, `ScreenCam` in
`claude-pods/startup/claude_devices.py`). Their HDF5 frames never reach Tiled,
and no camera can sit in a run's baseline.

Jamie wants:

1. Camera frames from runs to land in Tiled, the way VPPEM and RSoXS cameras
   do on the real beamlines.
2. Cameras in the "baseline", for an optical sample camera that looks at the
   bar. Its purpose is **after-the-fact diagnosis**: did a sample change its
   appearance or position between runs, did it fall off? It is not precise
   enough to align samples, and is not meant to.
3. A simulated **bar camera**: a rendering of the bar and its sample squares
   inside the chamber. Like real sample cameras it is fixed to the chamber,
   typically mounted at about 45 degrees pointing down, looking straight at the
   interaction point (where the beam meets the bar). Moving the manipulator
   moves the bar in the picture.

## Goals

- Any claude-pods camera used as a detector in a run (fs1_cam, mesh_cam,
  bar_cam) produces image data readable from Tiled.
- Devices marked for the *staged baseline* are staged around every run, and
  one frame each is recorded after `open_run` and before `close_run`, in a
  stream of its own. This works for every plan (nbs plans, `bp.count`, agent
  plans), not only for plans that use nbs-bl decorators.
- `bar_cam`: a new simulated camera whose frame shows the bar and its samples
  from a fixed chamber viewpoint, following manipulator x, y, z, r and the sim's
  bar misalignment. `bar_cam` is in the staged baseline in claude-pods.

## Non-goals

- Sample fall-off, sample shifts or other faults (Jamie: "too much for now").
- Showing the X-ray beam spot or fluorescence on the bar.
- Using the bar camera for alignment or sample finding.
- GUI / nbs-viewer / nbs-agents display of the images.
- Colour images (all cameras stay mono uint16, see "Builder's calls").
- Rolling the cameras out to HAXPES/UCAL or moving `ScreenCam` into sst-base
  (separate plan: `~/work/xraygui/xrt-beamline-rollout-plan.md`).

## Anti-goals

- A camera failure must not stop runs (Jamie: "definitely want to survive
  staging baseline errors"). This covers an unreachable IOC, an IOC with no
  frames (bridge down or stuck: warm-up raises, trigger never completes), and
  HDF5 write errors.
- A camera failure must not go unnoticed either: the data-quality monitors
  must be able to pick it up (Jamie).
- claude-pods must not diverge from production conventions for file paths
  (Jamie chose the VPPEM layout over a claude-only volume).
- The baseline images must not be mixed into the regular `baseline` table of
  motor positions.

## Constraints and facts

- Versions (claude-pods `pixi.lock`, qs env): bluesky 1.15.0, ophyd 1.11.2,
  tiled 0.2.9, bluesky-tiled-plugins 2.0.3 (TiledWriter), sst-base 0.2.5,
  event-model 1.23.1.
- Runs reach Tiled through `TiledWriter(client, validate=False)` subscribed to
  the RE (`nbs-bl/src/nbs_bl/publishers.py`). TiledWriter converts legacy
  Resource/Datum (spec `AD_HDF5`, dataset `/entry/data/data`) into
  StreamResource/StreamDatum and registers the file as an external asset at
  `file://localhost/<root>/<resource_path>`.
- The Tiled server (`databroker-nsls2:main`, nbs-pods postgres config) only
  reads external files under `readable_storage: [/nsls2/data/sst/proposals]`.
  In claude-pods both the Tiled server and the queueserver mount host
  `/tmp/proposals` at `/nsls2/data/sst/proposals`.
- Today the camera IOCs write to the named volume `nbs-camera-data` at
  `/data/cameras`, which Tiled cannot see. That is why images are not in Tiled.
- bluesky's `SupplementalData` baseline triggers and reads devices but never
  stages them. `SingleTriggerV33.trigger()` raises when unstaged, so a camera in
  the ordinary baseline would abort every run.
- nbs-bl has `staged_baseline_wrapper` and `_nbs_setup_detectors_with_baseline`
  (`nbs-bl/src/nbs_bl/plans/scan_decorators.py:182-276`). They were written for
  exactly this but never used or tested. Nothing fills
  `GLOBAL_BEAMLINE.staged_baseline`. The wrapper's stream is named
  `staged_baseline`; its docstring still says `baseline`.
- `sst_base.cameras.ProposalDirectoryMixin` writes to
  `<root>/{md['cycle']}/{md['data_session']}/assets/<camera_name>/<date>/`.
  The claude-pods RE metadata (Redis, prefix `claude-`) has **no `cycle` or
  `data_session`**; on the real beamlines NSLS-II's experiment sync sets them.
- The sim manipulator's physical truth is
  `claude-pods/startup/samples/sim_truth.csv` (`sim_conf.toml`, `manipulator`
  entry: `sample_file`, plus misalignment). It is distinct from the user's
  sample file on purpose. `nbs_sim.beam_on_sample.BeamTarget` already builds the
  bar and sample surfaces from it (holder frame, half extents, sample frames,
  misalignment affine) and maps motor (x, y, z, r) to bar coordinates.
- Camera bridge (`nbs_sim.camera.bridge`): one p4p process serving all camera
  images. It posts a frame when the pvaDriver IOC's `cam1:Acquire` goes high,
  after AcquireTime. The pvaDriver gotchas it handles (PvName rewrite, first
  stale frame) are in `docs/beam-optics.md` and must keep working.
- Before any live trial, check that the queue is idle (pods are shared).

## Approaches considered (Jamie picked the first of each)

1. **Where the bar picture is rendered**
   - **Camera bridge (chosen).** The bridge loads the same sample truth and
     misalignment and reads the manipulator motors over CA. This matches the
     one-bridge design of the screen cameras.
   - Sim IOC: it already holds the geometry, but it is caproto/CA. The camera
     path is PVA, so this would need a second publisher inside the
     manipulator's process.
2. **How the staged baseline is applied**
   - **RE preprocessor (chosen).** A preprocessor next to `SupplementalData`
     stages the devices and records frames around every run, for every plan.
   - Only through `_nbs_setup_detectors_with_baseline`: simpler, but runs that
     don't use that decorator would get no picture.
3. **File paths for Tiled**
   - **VPPEM layout (chosen).** Use the sst-base `ProposalDirectoryMixin` and
     write under `/nsls2/data/sst/proposals/...`. The same path is mounted in
     the IOCs, the queueserver and Tiled.
   - Mount `nbs-camera-data` into Tiled and add it to `readable_storage`: less
     code, but it diverges from production.

## Design

### 1. Camera files Tiled can read (claude-pods)

- `ScreenCam.hdf5` becomes a proposal-directory plugin, built on
  `ProposalDirectoryMixin` with the `HDF5PluginWithStore` behaviour kept: V33,
  `create_directory=-3`, the warm-up in `stage()`, `lazy_open`.
  `camera_name` is the device name (`fs1_cam`, `mesh_cam`, `bar_cam`).
  `md` is the beamline's RE metadata (`GLOBAL_BEAMLINE.md` / the `md`
  namespace object).
- **Data key for TiledWriter**, as in VPPEM `pco.py` `make_data_key`: the right
  shape, plus `dtype_numpy` (`<u2`).
- **Missing `cycle` / `data_session`:** the camera falls back to fixed sim
  values when the keys are absent (builder's call, below). Real beamlines,
  where the keys exist, are unaffected.
- **Camera IOC containers** mount host `/tmp/proposals` at
  `/nsls2/data/sst/proposals`, the same as the queueserver and Tiled. The
  `nbs-camera-data` volume and its queueserver mount are dropped. The IOC
  writes the HDF5 at the same absolute path the RE records, so no read/write
  path mapping is needed.
- **Nothing changes in the Tiled server config:** `/nsls2/data/sst/proposals`
  is already readable.

### 2. Staged baseline (nbs-bl)

- **New preprocessor** (e.g. `nbs_bl.preprocessors.StagedBaseline`, with the
  same shape as `SupplementalData`: a callable that takes a plan and holds a
  device list). `setup_run_engine` appends it to `RE.preprocessors` after
  `supplemental_data`.
- For each run in the plan:
  1. Stage the listed devices before `open_run`. Skip any the plan stages itself:
     bluesky 1.15 `RE._stage` calls `obj.stage()` directly and ophyd raises
     RedundantStaging, so the preprocessor tracks the plan's own
     `stage`/`unstage` messages and leaves those devices to the plan.
  2. After `open_run`: `declare_stream` + `trigger_and_read` into the stream.
  3. Before `close_run`: `trigger_and_read` again.
  4. After `close_run`: unstage the devices the preprocessor staged.

  Reuse `staged_baseline_wrapper` for steps 2-3 and fix its docstring.
- **Stream name: `staged_baseline`**, the existing default. It stays separate
  from `baseline`, as the anti-goals ask.
- **Failures (Jamie's pick: survive them all)**:
  - A device that is disconnected, or whose `stage()` raises (e.g. warm-up "no
    frame reached the plugin", a directory or permission error), is dropped for
    that run, with a logged warning, and unstaged if it was partly staged.
  - Each snapshot's trigger gets a timeout of AcquireTime plus a few seconds
    (builder picks the margin). A device whose trigger times out or raises is
    dropped for the rest of the run. The snapshot is still read for the
    remaining devices, and the dropped device is unstaged cleanly at the end.
  - The stream may then hold only the start frame for that device, or none.
  - bluesky 1.15 refuses events with a different set of objects in one stream
    (`bundlers.py:606`, found while planning). So the stream is declared after
    the start triggers, with the devices that triggered. If a device fails at
    the end, the end snapshot (survivors plus the status) goes to
    `staged_baseline_end`.
- **Recording the outcome, so monitors see it:**
  - The start document gets `staged_baseline`:
    `{"devices": [...expected...], "skipped": {name: reason}}`. Stage failures
    happen before `open_run`, so they go into the open_run metadata.
  - The stream also carries a string status signal `staged_baseline_status`,
    read at both snapshots. Its value is `"ok"`, or a short list such as
    `"bar_cam: trigger timeout"` (trigger-time failures, which happen after the
    start document).
  - A logged warning at each failure.
- **Per-run cost and opt-out (Jamie's pick):**
  - The preprocessor runs on every run.
  - The baseline frames use a short fixed exposure per device (config,
    default e.g. 0.1 s), restoring the device's exposure afterwards.
  - A run opts out with start metadata `staged_baseline=False` (e.g.
    `md={"staged_baseline": False}`), for agents' tight loops. An opted-out run
    records `{"devices": [], "skipped": {}, "opted_out": true}`.
- **Selection:**
  - A per-device `devices.toml` key `_staged_baseline = true`.
  - A group list `[configuration].staged_baseline` in `beamline.toml`.
  - Both fill `GLOBAL_BEAMLINE.staged_baseline` (the attribute the existing
    decorator already reads), mirroring how `_baseline` and
    `[configuration].baseline` fill `supplemental_data.baseline`
    (`nbs-bl/src/nbs_bl/beamline.py:522-545`).
- **The existing `_nbs_setup_detectors_with_baseline` stays unused.** It must
  not be wired in as well, or runs would get two snapshots.

### 2b. Data-quality flag (nbs-agents nbs-reduce)

- `nbs_agents.reduce.analysis.summary` adds flags when a run's start document
  has a `staged_baseline` entry and:
  - any device is in `skipped`;
  - the `staged_baseline_status` in the `staged_baseline` stream is not `ok`;
  - or the stream lacks a start or end frame for an expected device.

  Each flag reads e.g. `staged_baseline: bar_cam missing (trigger timeout)`.
- The plotter worker already turns reducer flags into `flag` events for the
  integrity role, so no worker change is needed.
- Runs without the start key are unaffected.

### 3. Simulated bar camera (nbs-sim)

- **Scene:**
  - The bar: a rectangular prism from the holder, using its half extents and
    length.
  - The sample rectangles on its faces, from the sample truth.
  - Both are placed by the same motor-to-bar transform `BeamTarget` uses for
    rays (x, y, z, r and the misalignment affine), inverted so that bar
    geometry maps into chamber coordinates.
  - A dark chamber background.
- **Camera:** a fixed pinhole camera in chamber coordinates.
  - It looks at the interaction point: where the beam axis meets the bar at
    nominal manipulator position, i.e. the beam-frame origin.
  - Configured by distance, elevation (default 45 degrees down), azimuth around
    the vertical axis, field of view or focal length, and nx/ny.
  - With the defaults, a sample-sized square at the interaction point spans
    tens of pixels, and a few samples are in view.
- **Rendering:** plain numpy, no new dependencies.
  - Rasterise the quads with a depth buffer and fixed-light Lambert shading.
  - The bar is metallic grey. Each sample gets a deterministic flat grey level
    (e.g. from a hash of its id), so neighbours look different.
  - The existing dark, read noise and shot noise model, mono uint16.
  - Render on demand, when Acquire triggers a frame, like the screen cameras.
    Target well under 100 ms per 640x480 frame.
- **Bridge integration:**
  - A camera spec gains a kind: `screen` (today's ray cameras) or `bar`.
  - A bar camera's config names the manipulator motor readback PVs and points
    at the sim's manipulator config (`sim_conf.toml` file and device key). It
    reads `sample_file` and misalignment from there, so the truth has one
    source.
  - Everything else (Acquire watching, PvName and first-frame handling,
    exposure and current scaling as applicable) is shared with the screen
    cameras.

### 4. claude-pods wiring

- `compose/cameras`: a third pvaDriver IOC, `cam-bar` (prefix
  `NBS_SIM:bar_cam:`, PvName `NBS_CAM:bar:Image`), with the proposals mount.
- `startup/cameras.sim.toml`: a `bar` camera entry (kind `bar`, geometry,
  manipulator PVs, sim_conf pointer).
- `startup/devices.toml`: `bar_cam` (ScreenCamFactory, `_group = "cameras"`,
  `_staged_baseline = true`, a description for agents).
- README: how to view `bar_cam`, where files go, and how to read the frames
  from Tiled.

## Testing

- **nbs-sim unit tests (render):**
  - Moving x shifts the bar image sideways.
  - z moves it vertically.
  - r rotates which face is visible.
  - Samples are where the truth file says.
  - A misaligned bar renders differently from an aligned one.
  - The frame is deterministic with noise off.
  - Render time is bounded.
- **nbs-bl unit tests (preprocessor), with ophyd sim devices:**
  - Stage and unstage each happen once per run.
  - Frames appear at the start and end of the `staged_baseline` stream.
  - Plans with several runs work.
  - A device the plan already stages as a detector is not double-staged or
    double-unstaged.
  - A disconnected device, a device whose stage raises, and a device whose
    trigger hangs (timeout) are each skipped. The run completes, the device is
    unstaged, and the start doc and status signal record it.
  - `staged_baseline=False` opts out.
  - An empty list is a no-op.
- **nbs-agents unit tests (reduce):** flags for a skipped device, a non-ok
  status and a missing end frame; none for a clean run or a run without the
  key.
- **claude-pods tests:** extend `tests/test_camera_pod.py` to check that the
  files land under the proposal path with an `AD_HDF5` Resource whose root is
  `/nsls2/data/sst/proposals`.
- **Live trial** (after the queue-idle check and the pods lock):
  1. `bp.count([fs1_cam])` and a nbs scan with `bar_cam` in the staged baseline.
  2. Read both from Tiled with `tiled.client`. The image arrays decode, and the
     bar visibly moved between two runs at different manipulator positions.
  3. Stop the bar_cam IOC, and separately the camera bridge. Confirm runs
     still complete and `nbs-reduce` flags them.

## Builder's calls (marked as such; Jamie may override)

- **Sim `cycle` / `data_session` fallback:** `cycle = "sim"`,
  `data_session = "pass-000000"`. Alternatively, claude-pods could seed them
  into Redis md at startup. Either is fine; prefer the one that doesn't touch
  nbs-bl.
- **Mono uint16 for bar_cam**, like the other cameras. RGB complicates
  TiledWriter shapes and buys nothing for diagnosis.
- **Sample grey levels** come from a hash of the sample id, with no new CSV
  column.
- **The exact default camera distance, azimuth and field of view**, within the
  intent above.
- **Module layout** in nbs-sim (e.g. `camera/bar.py` for the scene and
  rasteriser).
- **The preprocessor's name and module.**
