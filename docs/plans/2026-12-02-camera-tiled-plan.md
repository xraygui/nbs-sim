# Camera images in Tiled, staged-baseline cameras, bar camera: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Runs in claude-pods record camera frames that Tiled can read, and
every run takes a start and end frame from staged-baseline cameras. A new
simulated `bar_cam` shows the sample bar. Camera failures never stop a run,
and they surface as nbs-reduce flags.

**Architecture:**
- **nbs-bl:** a new RE preprocessor, `StagedBaseline`. It stages the selected
  devices around each run and records frames after `open_run` and before
  `close_run`.
- **nbs-agents:** nbs-reduce turns the run's record of skipped devices into
  flags.
- **nbs-sim:** the camera bridge gains a `bar` camera kind that renders the
  bar from the sim's sample truth and the manipulator motors.
- **claude-pods:** cameras write HDF5 under `/nsls2/data/sst/proposals`
  (sst-base `ProposalDirectoryMixin`), which the IOCs, queueserver and Tiled
  all mount.

**Tech Stack:** bluesky 1.15.0, ophyd 1.11.2, bluesky-tiled-plugins 2.0.3
(TiledWriter), tiled 0.2.9, sst-base 0.2.5, numpy, p4p/caproto (bridge),
synApps pvaDriver (podman compose).

**Spec:** `nbs-sim/docs/plans/2026-12-02-camera-tiled-design.md` (approved by
Jamie 2026-12-02).

## Global Constraints

- Work only in `~/work/xraygui/wt/camera-tiled/<repo>`, on branch
  `t/camera-tiled`.
  - Never edit the main checkouts.
  - Every commit carries the trailer `Task: camera-tiled` plus
    `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
  - No `Claude-Session:` trailer.
  - Never leave uncommitted changes at the end of a turn (use `wip:` commits).
- Python for all tests is `PY=~/work/xraygui/claude-pods/.pixi/envs/qs/bin/python`.
  - nbs-bl: `PYTHONPATH=src $PY -m pytest src/nbs_bl/tests/<file> -q -p no:cacheprovider`
  - nbs-agents: `PYTHONPATH=src $PY -m pytest tests/<file> -q -p no:cacheprovider`
  - nbs-sim: `PYTHONPATH=src $PY -m pytest tests/<dir>/<file> -q -p no:cacheprovider`
    - IOC tests that need `}` in PV names need the caproto `no_macros` fork on
      PYTHONPATH (see the nbs-sim-testing notes:
      `pip install --no-deps --target $CLAUDE_JOB_DIR/tmp/caproto git+https://github.com/cjtitus/caproto.git@no_macros`).
  - `test_frames::test_frame_to_global` already fails on agent-dev; ignore it.
- Stream name `staged_baseline`. The status signal's data key is
  `staged_baseline_status`. The start-document key is `staged_baseline`. The
  opt-out is start metadata `staged_baseline=False`.
- Status values are `"ok"`, or `"; "`-joined `"<device>: <reason>"` entries.
- Sim proposal fallback: `cycle = "sim"`, `data_session = "pass-000000"`, used
  only when the md lacks the keys.
- Proposal root `/nsls2/data/sst/proposals`. The host directory is
  `/tmp/proposals`.
- `bar_cam` is mono uint16, and the stream data key carries
  `dtype_numpy = "<u2"`.
- Default baseline exposure is 0.1 s. The trigger timeout is acquire time +
  5 s.
- Live trials need an idle queue (qserver status) and the pods lock
  (`mkdir ~/work/xraygui/claude-pods/.pods-lock` with a note). Main checkouts
  move only through the STAGE procedure in `~/work/xraygui/CLAUDE.md`.
- **Spec deviation (Jamie to be told):** bluesky 1.15 refuses a second event
  in a stream with a different set of objects ("Mismatched objects read",
  `bluesky/bundlers.py:606`). So:
  - The `staged_baseline` stream is declared **after** the start triggers,
    with the devices that triggered.
  - If a device fails at the end snapshot, that snapshot (surviving devices
    plus the status signal) goes to stream `staged_baseline_end` instead.

## Review Focus

1. **A hung trigger (bridge down) never hangs the run.** The wait times out,
   the device is dropped, and `close_run` and unstage still run. Pinned by
   Task 1, `test_trigger_timeout_drops_device`.
2. **A plan that stages the camera as its own detector,** e.g.
   `bp.count([bar_cam])` with bar_cam also in the staged baseline: no
   RedundantStaging, no double unstage, and the plan's own staging is
   untouched. Pinned by Task 1, `test_device_staged_by_plan_is_left_alone`.
3. **Plans with several runs, and a plan that fails mid-run:**
   - Each run gets its own stage, unstage and snapshots.
   - An exception inside the run still unstages the preprocessor's devices.

   Pinned by Task 1, `test_each_run_staged_separately` and
   `test_plan_exception_still_unstages`.
4. **Runs without `cycle`/`data_session` in md** (all of claude-pods) write
   under `/nsls2/data/sst/proposals/sim/pass-000000/assets/<cam>/`. Pinned by
   Task 6, `test_proposal_path_falls_back_to_sim_session`.
5. **A bar rotated so no sample face looks at the camera, or moved out of
   view,** still renders a valid frame (dark background, no exception). Pinned
   by Task 4, `test_bar_out_of_view_renders_dark_frame`.

---

## File structure

| Repo | File | Responsibility |
|---|---|---|
| nbs-bl | `src/nbs_bl/staged_baseline.py` (new) | `StagedBaseline` preprocessor and `StagedBaselineStatus` signal |
| nbs-bl | `src/nbs_bl/beamline.py` | Selection: `_staged_baseline` key and `[configuration].staged_baseline` groups fill `self.staged_baseline` |
| nbs-bl | `src/nbs_bl/run_engine.py` | Append the preprocessor after `supplemental_data` |
| nbs-bl | `src/nbs_bl/plans/scan_decorators.py` | Fix the `staged_baseline_wrapper` docstring only |
| nbs-bl | `src/nbs_bl/tests/test_staged_baseline.py` (new) | Tests for Tasks 1-2 |
| nbs-agents | `src/nbs_agents/reduce/runs.py`, `reduce/analysis.py` | `Run.staged_baseline_problems()`; flags in `summary` |
| nbs-agents | `tests/test_reduce.py` | Flag tests |
| nbs-sim | `src/nbs_sim/camera/bar.py` (new) | `BarCameraSpec`, `BarScene`, `render_bar` |
| nbs-sim | `src/nbs_sim/camera/bridge.py` | `kind = "bar"` cameras |
| nbs-sim | `tests/sim/test_bar_camera.py` (new), `tests/optics/test_camera_bridge.py` | Tests |
| claude-pods | `startup/claude_devices.py` | Proposal-directory HDF5 plugin, data key, md fallback |
| claude-pods | `compose/cameras/docker-compose.yml`, `compose/queueserver/docker-compose.override.yml` | Proposals mount; `cam-bar` IOC; drop `nbs-camera-data` |
| claude-pods | `startup/cameras.sim.toml`, `startup/devices.toml`, `README.md` | `bar_cam` |
| claude-pods | `tests/test_camera_pod.py` | Proposal-path and Resource checks |

---

### Task 1: `StagedBaseline` preprocessor (nbs-bl)

**Files:**
- Create: `nbs-bl/src/nbs_bl/staged_baseline.py`
- Modify: `nbs-bl/src/nbs_bl/plans/scan_decorators.py:182-200` (docstring:
  the default stream is `staged_baseline`, not `baseline`)
- Test: `nbs-bl/src/nbs_bl/tests/test_staged_baseline.py`

**Interfaces:**
- Produces:
  - `class StagedBaseline` with `__init__(self, devices=None, *, exposure=0.1, timeout_margin=5.0, stream="staged_baseline")`,
    attribute `devices: list`, and `__call__(self, plan) -> generator`
    (usable as `RE.preprocessors.append(sb)`, like `SupplementalData`).
  - Module function
    `set_exposure_for_baseline(device, exposure) -> list[tuple[signal, old]]`,
    which handles devices with `cam.acquire_time` and is a no-op for others.
- Records:
  - `open_run` kwargs get
    `staged_baseline = {"devices": [names], "skipped": {name: reason}}`, or
    `{"devices": [], "skipped": {}, "opted_out": True}`.
  - An internal `ophyd.Signal(name="staged_baseline_status", value="ok")` is
    read in every snapshot.

**Behaviour per run** (each `open_run` ... `close_run` pair; track plan-issued
`stage`/`unstage` messages so devices the plan stages itself are left alone):
1. **Opt-out:** if `open_run` md has `staged_baseline` False, pass the run
   through and record `opted_out`.
2. **Stage, before `open_run`:**
   - Skip devices with `device.connected` False (reason `"disconnected"`).
   - Set the baseline exposure.
   - `yield Msg("stage", dev)` inside try/except. On exception, record
     `"stage failed: <ExcType>: <msg>"`, attempt `Msg("unstage", dev)`, and
     restore the exposure.
3. **Start snapshot, after `open_run`:**
   - Trigger each staged device in its own group.
   - `bps.wait(group, timeout=acquire_time + timeout_margin)` in try/except.
     A timeout or exception drops the device and appends
     `"<name>: trigger <reason>"` to the status.
   - Then `declare_stream(*ok_devices, status_signal, name=stream)` and
     create/read/save.
4. **End snapshot, before `close_run`:**
   - Trigger and wait in the same way.
   - If every start device is still OK, save to `stream`; otherwise save the
     survivors plus the status signal to `stream + "_end"` (declared there).
5. **Unstage, after `close_run`** (and in a finalize, if the plan raises):
   unstage the devices this preprocessor staged and restore their exposure.

- [ ] **Step 1: Write the failing tests**

  Use `ophyd.sim.det` and `ophyd.sim.SynGauss`-style devices wrapped in a
  small test class:
  - `stage`/`unstage` are counted.
  - `trigger` can be told to raise or to return a never-finishing
    `DeviceStatus`.
  - `connected` can be set.

  Collect documents with `RE.subscribe`. Tests:

  - **`test_stages_once_and_snaps_start_and_end`:** a `bp.count([det])` with
    `sb = StagedBaseline([cam])` gives `cam.stage_count == 1`,
    `cam.unstage_count == 1`. The `staged_baseline` stream has 2 events, both
    `staged_baseline_status == "ok"`. Start doc
    `staged_baseline == {"devices": ["cam"], "skipped": {}}`.
  - **`test_each_run_staged_separately`:** a plan with two `open_run`/
    `close_run` pairs gives a stage count of 2 and 2 events in each run's
    stream.
  - **`test_device_staged_by_plan_is_left_alone`:** `bp.count([cam])` with
    `cam` in the staged baseline gives a stage count of 1, an unstage count of
    1, and no exception. The plan's own staging is unaffected.
  - **`test_disconnected_device_skipped`:** `connected=False` means no stage,
    start doc `skipped == {"cam": "disconnected"}`, and the run completes
    (`exit_status == "success"`).
  - **`test_stage_failure_skipped`:** stage raises `RuntimeError("no frame")`
    gives `skipped["cam"].startswith("stage failed: RuntimeError")`, and the
    run completes.
  - **`test_trigger_timeout_drops_device`:** the first trigger never finishes
    and `timeout_margin=0.2`. The run completes within 5 s, the stream's
    status contains `"cam: trigger"`, and cam is unstaged.
  - **`test_end_failure_goes_to_end_stream`:** the trigger succeeds at the
    start and raises at the end. `staged_baseline` has 1 event and
    `staged_baseline_end` has 1 event whose status mentions cam.
  - **`test_plan_exception_still_unstages`:** a plan that raises after
    `open_run` still leaves cam unstaged.
  - **`test_opt_out`:** `bp.count([det], md={"staged_baseline": False})` gives
    no stage and no stream, and the start doc has `opted_out: True`.
  - **`test_empty_list_is_noop`:** `StagedBaseline([])` passes documents
    through unchanged, with no `staged_baseline` key.
  - **`test_exposure_restored`:** a device with `cam.acquire_time` (use
    `ophyd.sim` `Signal` components) reads 0.1 s during the snapshots and its
    old value after.

- [ ] **Step 2: Run them to verify they fail**

  Run: `PYTHONPATH=src $PY -m pytest src/nbs_bl/tests/test_staged_baseline.py -q -p no:cacheprovider`
  Expected: an ImportError for `nbs_bl.staged_baseline`.

- [ ] **Step 3: Implement `StagedBaseline` in `nbs_bl/staged_baseline.py`**

  - Use `bluesky.preprocessors.plan_mutator` (or a `msg_mutator` plus
    `finalize_wrapper`).
  - Messages inserted by a mutator get the RE's exceptions thrown into them,
    so try/except around the yielded `stage` and `wait` works.
  - Propagate `msg.run` (as `set_run_key_wrapper` does in
    `staged_baseline_wrapper`).
  - Drop the wrapper's head/tail rather than reusing them: they cannot drop
    devices.

- [ ] **Step 4: Run the tests to verify they pass, plus the existing suite**

  Run:
  - `PYTHONPATH=src $PY -m pytest src/nbs_bl/tests/test_staged_baseline.py -q -p no:cacheprovider`
  - `PYTHONPATH=src $PY -m pytest src/nbs_bl/tests --ignore=src/nbs_bl/tests/test_panels.py -q -p no:cacheprovider`

  Expected: all new tests pass. The only failure is the known
  `test_frame_to_global`.

- [ ] **Step 5: Commit** with the message
  `staged baseline: preprocessor that stages devices around each run`.

### Task 2: Selection and RE wiring (nbs-bl)

**Files:**
- Modify:
  - `nbs-bl/src/nbs_bl/beamline.py`: around `_add_device_to_baseline`
    (:531-545), the call at :91, `reset()` (:640-660), and the reserved
    attribute list (:49).
  - `nbs-bl/src/nbs_bl/run_engine.py:50-53`
- Test: `nbs-bl/src/nbs_bl/tests/test_staged_baseline.py`

**Interfaces:**
- Consumes: `StagedBaseline` (Task 1).
- Produces:
  - `BeamlineModel.staged_baseline: StagedBaseline`, created in `reset()` and
    `__init__`.
  - `BeamlineModel.add_to_staged_baseline(device_or_name)`.
  - Selection mirrors `_add_device_to_baseline`: the devices.toml key
    `_staged_baseline` (bool), or group membership in
    `config["configuration"]["staged_baseline"]` (list of group names), with
    `_staged_baseline = false` overriding.
  - Optional `config["configuration"]["staged_baseline_exposure"]` (float,
    default 0.1).
  - `setup_run_engine(RE)` appends `GLOBAL_BEAMLINE.staged_baseline` after
    `supplemental_data`.
  - The existing decorator reads `GLOBAL_BEAMLINE.staged_baseline.values()`.
    Leave the decorator unused, but make `_nbs_setup_detectors_with_baseline`
    use `.devices`, so it does not crash if someone calls it.
- Removing a device (`beamline.py:620-626` pattern) also removes it from
  `staged_baseline.devices`.

- [ ] **Step 1: Write failing tests**
  - `test_selection_by_key_and_group`: build a `BeamlineModel` config dict
    (follow how `test_detector_roles.py` builds one, or call
    `_add_device_to_staged_baseline(name, info)` directly with fake infos).
    `_staged_baseline = true` selects. Group `cameras` in
    `configuration.staged_baseline` selects. `_staged_baseline = false` in that
    group does not.
  - `test_setup_run_engine_appends_preprocessor`: after `setup_run_engine(RE)`,
    `RE.preprocessors[-1] is GLOBAL_BEAMLINE.staged_baseline`.
- [ ] **Step 2: Run them to verify they fail** (AttributeError).
- [ ] **Step 3: Implement as above.**
- [ ] **Step 4: Run the full nbs-bl suite** (command in Task 1 Step 4).
  Expected: only the known failure.
- [ ] **Step 5: Commit** with the message
  `staged baseline: select from devices.toml and install in the RunEngine`.

### Task 3: nbs-reduce flags (nbs-agents)

**Files:**
- Modify: `nbs-agents/src/nbs_agents/reduce/runs.py` (class `Run`),
  `nbs-agents/src/nbs_agents/reduce/analysis.py:90-146` (`summary`)
- Test: `nbs-agents/tests/test_reduce.py`

**Interfaces:**
- Produces: `Run.staged_baseline_problems() -> list[str]`, which returns `[]`
  when the start doc has no `staged_baseline` key or has `opted_out`.
  Otherwise one entry per problem:
  - `"<dev> missing (<reason>)"` for each `skipped` entry.
  - `"<status entry>"` for each non-`ok` `staged_baseline_status` value in
    stream `staged_baseline` or `staged_baseline_end`, de-duplicated.
  - `"<dev> missing end frame"` when an expected device has fewer than 2 frames
    across both streams and no other entry names it.

  Read only the status column and the per-device event counts. Never load
  image arrays: use `stream.read(variables=[...])` or the stream's length
  metadata.
- `summary` adds `f"staged_baseline: {p}"` to `out["flags"]` for each problem.
  The plotter's existing `flag` events carry it to integrity; workers stay
  unchanged.

- [ ] **Step 1: Write failing tests.** Extend `write_run` with an optional
  `staged=None` argument: a dict giving the start key, the status values per
  stream and the device keys (a scalar stand-in for the image is fine). Tests:
  - `test_staged_baseline_clean_run_has_no_flag`
  - `test_staged_baseline_skipped_device_is_flagged`: the flag is
    `"staged_baseline: bar_cam missing (disconnected)"`.
  - `test_staged_baseline_bad_status_is_flagged`
  - `test_staged_baseline_missing_end_frame_is_flagged`
  - `test_run_without_staged_baseline_has_no_flag`
  - `test_opted_out_run_has_no_flag`
- [ ] **Step 2: Run them to verify they fail.**
  `PYTHONPATH=src $PY -m pytest tests/test_reduce.py -q -p no:cacheprovider`
- [ ] **Step 3: Implement** `staged_baseline_problems` and the `summary` hook.
- [ ] **Step 4: Run** `tests/test_reduce.py` and `tests/test_assistant_workers.py`.
  Expected: all pass.
- [ ] **Step 5: Commit** with the message
  `nbs-reduce: flag runs whose staged-baseline frames are missing`.

### Task 4: Bar scene renderer (nbs-sim)

**Files:**
- Create: `nbs-sim/src/nbs_sim/camera/bar.py`
- Test: `nbs-sim/tests/sim/test_bar_camera.py`

**Interfaces:**
- Consumes:
  - `nbs_sim.beam_on_sample.BeamTarget` (holder `bar_frame`, `half`, `length`,
    `sample_inv`, `sample_half`, `mis`, `frame`, and the motor transform in
    `_rays_in_manip`).
  - `nbs_sim.samples.SampleMap(path, misalignment=..., charging=...)`.
  - `CameraSpec` noise fields from `camera/render.py`.
- Produces:
  - `@dataclass BarCameraSpec` with these fields:
    - `name`, `cam_prefix`, `image_pv`
    - `motor_pvs: dict` (keys x, y, z, r)
    - `sim_conf: str` (path to sim_conf.toml), `device: str = "manipulator"`
    - `distance_mm: float = 150.0`, `elevation_deg: float = 45.0`
      (down from horizontal), `azimuth_deg: float = 45.0` (from the beam
      direction, about vertical)
    - `fov_deg: float = 30.0`, `nx: int = 640`, `ny: int = 480`
    - `dark: float = 50.0`, `read_noise: float = 3.0`,
      `shot_noise: bool = True`, `counts_full: float = 4.0e4`
  - `class BarScene` with:
    - `__init__(self, target: BeamTarget)`
    - `@classmethod from_sim_conf(cls, path, device="manipulator", basedir=None) -> BarScene`:
      reads the `sample_file` and misalignment from the TOML entry and resolves
      relative paths against the TOML's directory.
    - `quads(self, motor: tuple[float, float, float, float]) -> tuple[np.ndarray, np.ndarray]`:
      returns `(corners (n, 4, 3) in chamber/manipulator coordinates,
      albedo (n,))`.
  - `render_bar(scene: BarScene, motor, spec: BarCameraSpec, exposure_s: float, rng=None) -> np.ndarray`:
    returns a uint16 `(ny, nx)` array.
- **Geometry:**
  - The interaction point is the manipulator-coordinate origin of the beam
    (beam x = y = 0 mapped through `BeamTarget.frame`).
  - Bar points are mapped as the exact inverse of `_rays_in_manip`: the
    misalignment forward, rotate by `+r`, then subtract the motor offset.
  - Albedo:
    - bar 0.35
    - samples `0.45 + 0.4 * ((crc32(id) % 1000) / 1000)`
    - background 0
  - Lambert shading uses a fixed light along the camera's view direction.
  - Rasterise each quad by splitting it into 2 triangles, using a numpy
    barycentric test over the triangle's bounding box and a z-buffer.

- [ ] **Step 1: Write the failing tests** (build the scene from
  `BeamTarget.bare_bar()` and a small sample CSV in `tmp_path` in the
  `sim_truth.csv` column format):
  - `test_frame_shape_and_dtype`: `(480, 640)` and `uint16`.
  - `test_moving_x_shifts_bar_sideways`: with noise off, the bright-pixel
    centroid column moves monotonically with x, by more than 20 px for 5 mm.
  - `test_moving_z_shifts_bar_vertically`: the centroid row changes with z.
  - `test_rotation_changes_visible_face`: the frames at `r=0` and `r=90`
    differ by more than 10% of the bright pixels.
  - `test_samples_brighter_or_darker_than_bar`: the pixel at the projected
    centre of a sample in view has a value different from the bar's.
  - `test_misalignment_changes_image`
  - `test_deterministic_without_noise`
  - `test_bar_out_of_view_renders_dark_frame`: z = 0 (load position) gives all
    pixels within `dark ± 5·read_noise` and no exception.
  - `test_from_sim_conf_reads_sample_file`: uses a TOML written to `tmp_path`.
  - `test_render_time`: the median of 5 renders is under 0.1 s.
- [ ] **Step 2: Run them to verify they fail.**
  `PYTHONPATH=src $PY -m pytest tests/sim/test_bar_camera.py -q -p no:cacheprovider`
- [ ] **Step 3: Implement** `bar.py`.
- [ ] **Step 4: Run** `tests/sim`. Expected: all pass.
- [ ] **Step 5: Commit** with the message
  `camera: render the sample bar for a simulated sample camera`.

### Task 5: Bar cameras in the bridge (nbs-sim)

**Files:**
- Modify: `nbs-sim/src/nbs_sim/camera/bridge.py` (`load_cameras` :63,
  `_Camera` :141-258)
- Test: `nbs-sim/tests/optics/test_camera_bridge.py` (and a fake manipulator
  IOC: extend `tests/optics/fake_cam_ioc.py`, or add motor PVs to the existing
  fake)

**Interfaces:**
- Consumes: `BarCameraSpec`, `BarScene.from_sim_conf`, `render_bar` (Task 4).
- Produces:
  - `[[camera]]` entries with `kind = "bar"` load as `BarCameraSpec`. A
    missing `kind` means `"screen"`, as today.
  - A bar camera watches its `motor_pvs` instead of `rays_pv`. `frame()` calls
    `render_bar` with the latest motor readbacks.
  - Acquire handling, PvName and first-frame handling are shared. Split
    `_Camera` into a base class and two frame sources rather than branching
    everywhere.
  - Bar frames are not scaled by ring current.
  - Missing motor readbacks give a dark frame (as "no rays" does today).

- [ ] **Step 1: Write the failing tests:**
  - `test_load_cameras_bar_kind`: a TOML with one screen and one bar camera
    loads both spec types.
  - `test_bar_camera_follows_motor`: trigger a frame, write motor x + 5 mm,
    trigger again; the frames differ and the centroid column moves.
  - `test_bar_camera_without_motor_pvs_gives_dark_frame`
- [ ] **Step 2: Run them to verify they fail** (caproto fork on PYTHONPATH if
  the fakes need `}`).
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `tests/optics/test_camera_bridge.py`. Expected: all
  pass, the existing tests included.
- [ ] **Step 5: Commit** with the message
  `camera bridge: bar cameras rendered from the manipulator`.

### Task 6: Proposal-directory HDF5 (claude-pods)

**Files:**
- Modify:
  - `claude-pods/startup/claude_devices.py:105-184`
  - `claude-pods/compose/cameras/docker-compose.yml`: the `camera-data` volume
    becomes `/tmp/proposals:/nsls2/data/sst/proposals`; delete the `volumes:`
    block.
  - `claude-pods/compose/queueserver/docker-compose.override.yml:8-14`: drop
    the camera-data mount. nbs-pods already mounts `/tmp/proposals`; confirm.
- Test: `claude-pods/tests/test_camera_pod.py`

**Interfaces:**
- Produces:
  - `class ProposalHDF5Plugin(ProposalDirectoryMixin, HDF5PluginWithStore)`,
    keeping `stage()` (warm-up, `create_directory=-3`) and `warmup()`.
    Mixin first (sst-base's comment).
  - `ScreenCam(..., md=None)`: `md` defaults to `GLOBAL_BEAMLINE.md` at stage
    time.
  - `make_filename` uses `_SimSessionMd(md)`, a read-only mapping that
    returns `md[k]` when present and otherwise `{"cycle": "sim",
    "data_session": "pass-000000"}[k]`.
  - The image data key from `describe()`: shape `[ny, nx]` (from
    `cam.array_size`) and `dtype_numpy: "<u2"`, following VPPEM
    `pco.py:166-176` `make_data_key`.
  - `camera_name = self.name` for each ScreenCam.

- [ ] **Step 1: Write the failing tests** (pod tests run against a camera pod
  fixture already in the file):
  - `test_proposal_path_falls_back_to_sim_session`: after `stage()`/
    `trigger()`/`unstage()` with md lacking the keys, the Resource `root` is
    `/nsls2/data/sst/proposals`, and the resource path starts with
    `sim/pass-000000/assets/fs1_cam/`. The file exists under host
    `/tmp/proposals/...`.
  - `test_data_key_has_dtype_numpy`: `describe()` image key has
    `dtype_numpy == "<u2"` and a 2-element shape.
  - Update `test_stats_image_and_hdf5_equal_the_rendered_frame` for the new
    path.
  - A unit test without the pod, `test_sim_session_md_prefers_real_keys`:
    `_SimSessionMd({"cycle": "2026-3"})["cycle"] == "2026-3"`.
- [ ] **Step 2: Run them to verify they fail.**
  `PYTHONPATH=startup $PY -m pytest tests/test_camera_pod.py -q -p no:cacheprovider`
  (check the file's header for how it finds its pod and env; follow it).
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `tests/test_camera_pod.py` and `tests/test_plans.py`.
  Expected: all pass.
- [ ] **Step 5: Commit** with the message
  `cameras: write HDF5 under the proposals directory so Tiled can read it`.

### Task 7: `bar_cam` wiring and docs (claude-pods)

**Files:**
- Modify:
  - `claude-pods/compose/cameras/docker-compose.yml`: add `cam-bar`
    (`CAM_PREFIX=NBS_SIM:bar_cam:`, `CAM_PVNAME=NBS_CAM:bar:Image`, proposals
    mount).
  - `claude-pods/startup/cameras.sim.toml`: a `[[camera]]` entry with
    `name = "bar"`, `kind = "bar"`,
    `cam_prefix = "NBS_SIM:bar_cam:cam1:"`, `image_pv = "NBS_CAM:bar:Image"`,
    `sim_conf = "sim_conf.toml"`, and
    `motor_pvs = { x = "NBS_SIM:manipulator:SampX}Mtr.RBV", y = "NBS_SIM:manipulator:SampY}Mtr.RBV", z = "NBS_SIM:manipulator:SampZ}Mtr.RBV", r = "NBS_SIM:manipulator:SampTh}Mtr.RBV" }`.
    Verify the readback field name against the sim manipulator (nbs-bl
    `sim/manipulator.py:30`); use what the sim serves.
  - `claude-pods/startup/devices.toml`: a `[bar_cam]` entry with
    `_target = "claude_devices.ScreenCamFactory"`, `_group = "cameras"`,
    `_staged_baseline = true`, `_desc = "Optical sample camera: 45° down
    view of the bar at the beam, for checking samples between runs (start
    and end frame of every run, stream staged_baseline). Not precise enough
    to align samples."`, `prefix = "NBS_SIM:bar_cam:"`, `name = "bar_cam"`.
  - The `camera-bridge` start script, if it lists cameras.
  - README camera section: bar_cam, the proposal paths, the staged baseline,
    the opt-out, and reading frames from Tiled
    (`c[uid]["staged_baseline"]["bar_cam_image"]`).
- Test: `claude-pods/tests/test_camera_pod.py`

- [ ] **Step 1: Write the failing test**
  `test_bar_cam_frame_shows_bar`: with the pod fixture's bridge running the
  bar config, one trigger gives a frame whose max is more than 10× the dark
  level.
- [ ] **Step 2: Run it to verify it fails.**
- [ ] **Step 3: Implement the wiring.**
- [ ] **Step 4: Run** `tests/test_camera_pod.py`, `tests/test_plans.py` and
  `tests/test_ipython_namespace.py`. Expected: all pass, and bar_cam is in the
  namespace and in `GLOBAL_BEAMLINE.staged_baseline.devices`.
- [ ] **Step 5: Commit** with the message
  `bar_cam: simulated sample camera in the staged baseline`.

### Task 8: Live trial (all repos; needs the lock and an idle queue)

- [ ] **Step 1: Check that the queue is idle and take the lock** (per
  `~/work/xraygui/CLAUDE.md` Live trials). If a plan is running, ask Jamie.
- [ ] **Step 2: Detach and merge t/camera-tiled into each main checkout.** In
  nbs-sim, nbs-bl, claude-pods and nbs-agents: `git switch --detach
  agent-dev && git merge --no-edit t/camera-tiled`. Record the shas in
  `~/work/xraygui/STAGE`.
- [ ] **Step 3: Restart the services.** This touches the cameras pod (new
  `cam-bar` and mounts), camera-bridge, queueserver (`--dev`) and the
  nbs-agents runner. Tell Jamie which ones need a restart before doing it.
- [ ] **Step 4: Run three scans:**
  - `count([fs1_cam])`.
  - A short nbs scan at manipulator position A.
  - The same scan at position B.

  Expected for all three: success. Read them with `tiled.client` (API key per
  the nbs-sim-testing notes): `staged_baseline/bar_cam_image` decodes to
  `(2, 480, 640)`, and A and B differ visibly. Save PNGs to
  `$CLAUDE_JOB_DIR/tmp`.
- [ ] **Step 5: Run the failure cases:**
  - Stop `cam-bar` and run a scan: it succeeds, and `nbs-reduce summary`
    flags `staged_baseline: bar_cam missing (disconnected)`.
  - Restart it, stop camera-bridge, and run a scan: it succeeds within the
    timeout and is flagged.
  - Restore all services.
- [ ] **Step 6: Return the main checkouts and release the lock.**
  `git switch --detach agent-dev` in each main checkout, update STAGE,
  release the lock, and record the results in TASK.md.
