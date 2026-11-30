# Screen cameras and multimesh ladder: implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** add to the claude-pods sim:
- an in/out screen after M1 (`fs1`) with a real areaDetector camera;
- a ucal-style multimesh reference ladder: elemental meshes that feed `ref`, plus a phosphor (with a camera) and a photodiode that block the beam.

**Architecture:**
- nbs-sim gains:
  - synthetic reference spectra;
  - a 1-D ladder ray tracer (`nbs_sim.ladder`);
  - a ray-traced `RayMultiMesh` sim device;
  - a sim `Screen`;
  - a camera bridge (`nbs_sim.camera`, console script `nbs-sim-camera`). The bridge renders frames from ray PVs and serves them over PV Access to stock synApps pvaDriver IOCs, one container per camera.
- claude-pods wires the pieces up: layout, beam map, overlay, `sim_conf`, devices, a small device module, pods, and the KB.

**Tech stack:** caproto (sim IOCs, CA client), numpy/scipy, p4p (NTNDArray server), ophyd + `nslsii.ad33` (bluesky side), `prjemian/synapps` `pvaDriverApp`, podman-compose.

**Spec:** `docs/plans/2026-11-30-cameras-multimesh-design.md` (same directory). Read it first, especially "Spike findings".

## Global Constraints

- No edits to **nbs-bl**. Import `Manipulator1AxBase` and `Bar1d` only.
- The map IOC and the optics IOC gain no camera code. The map IOC gains no optics code.
- `MultiMesh` (the ucal profile maps `MultiMeshBuilder` to it) stays exactly as it is. New behaviour lives in a subclass, `RayMultiMesh`. Without a reference holder, `ref` keeps reading `all_ref.npz`.
- Calibration edges agents rely on: **C K 284.3 eV** (C mesh), **N K 399.4 eV** (TiN), **O K 530.3 eV** (CrFeCoNi, oxidized, generic O K). Each must be the maximum-slope point of its mesh's spectrum, within 0.2 eV.
- HOPG's spectrum differs from C's: sharp π* at 285.4 eV and σ* exciton at 291.6 eV.
- Mesh transmission 0.8, blank 1.0, phosphor 0, photodiode 0, ladder frame 0, off the ladder 1.0.
- Ladder positions are ucal's `refsamples` (`ucal/multimesh.py`): C 16–20, HOPG 26.2–30.2, CaF2 36.1–40.1, TiN 54.2–58.2, V 73.0–77.0, Mn 91.9–95.9, CrFeCoNi 110.9–114.9, Blank 131.5–135.5, Photodiode 149.0–153.0, Phosphor 4–6 (mm, ids "0"–"9" in that order). The plate is 0–160 mm.
- Camera triggering (from the spike):
  - A frame is posted only when `cam1:Acquire_RBV` goes to 1. It is posted `AcquireTime` later.
  - In Multiple or Continuous mode, post every `max(AcquireTime, AcquirePeriod)` while `Acquire_RBV` = 1.
  - On start, write each `cam1:PvName` to force pvaDriver to reconnect.
- Rays are flat 5-tuples `(x mm, x' mrad, y mm, y' mrad, w)`, ray-major, as the optics IOC publishes them.
- Tests use CA ports 28064/28065 and PVA ports 28075/28076 on loopback. Test module names must be unique, because the test dirs have no `__init__`.
- Commits carry the trailer `Task: optics-cameras`. Never leave uncommitted work at the end of a turn; use `wip:` commits.
- Environments: nbs-sim tests run with the claude-pods `qs` env plus the caproto `no_macros` fork on `PYTHONPATH` (see `optics-next-steps.md`, Testing). Use `.venv-xrt` only for xrt.

## Review Focus

1. **The bridge restarts while pvaDriver is connected.** The camera must recover within a few seconds, because the bridge writes `PvName` on start. Owned by Task 6 (`test_pvname_written_on_start`).
2. **A screen is withdrawn while a camera acquires.** The next frame is dark (dark level and noise only), not the last beam image. Owned by Task 6 (`test_invisible_gives_dark_frame`).
3. **The rays PV is disconnected or empty.** The bridge still answers every trigger with a dark frame and never hangs a `SingleTrigger`. Owned by Task 6 (`test_no_rays_still_answers_trigger`).
4. **The ladder moves through the frame between positions.** Transmission falls smoothly, and `ref` falls with the mesh fraction; there are no jumps from rounding the motor to a position. Owned by Task 2 (`test_partial_mesh_partial_frame`).
5. **An element alias outside ucal's table** (e.g. `eref_sample="xe"`). `set_sample` falls back to CrFeCoNi ("6") as ucal does, instead of raising inside a scan. Owned by Task 7 (`test_unknown_alias_falls_back`).

---

### Task 1: Synthetic reference spectra

**Files:**
- Create: `src/nbs_sim/refspectra.py`
- Modify: `pyproject.toml`, to add the script `nbs-sim-refspectra = "nbs_sim.refspectra:main"`
- Test: `tests/sim/test_refspectra.py`

**Interfaces:**
- Produces:
  - `MATERIALS: dict[str, list[Edge]]`, with keys `C, HOPG, CaF2, TiN, V, Mn, CrFeCoNi`.
  - `Edge(energy: float, step: float, peak: float, width: float)`.
  - `spectrum(material: str, energy: np.ndarray) -> np.ndarray`.
  - `LADDER: list[tuple[str, str, float, float, str]]`, holding (id, name, lo, hi, kind) in ucal order.
  - `write_reference_set(outdir: Path) -> Path`, which writes `outdir/references.csv` and `outdir/spectra/<name>.csv` (header `energy,yield`, 150–1000 eV in 0.05 eV steps).
  - `main(argv)`, as `nbs-sim-refspectra OUTDIR`.
- The `references.csv` columns are `position_id,name,lo,hi,width,kind,transmission,spectrum`. `width` is 10 for holes. `transmission` follows Global Constraints. `spectrum` is empty for blank, phosphor and photodiode.

**Line shape:** per edge, an erf step at `energy` (width `width`) plus a Lorentzian white line of height `peak` at `energy + 0.5·width`, on a 0.1 baseline. Metal meshes (V, Mn, CrFeCoNi, TiN) add C K contamination with step 0.05. CrFeCoNi adds a generic O K at 530.3 eV, with step 1 and a broad peak. Spin-orbit L₂ lies above L₃: Ca +3.5, Ti +6, V +7.5, Cr +9, Mn +11, Fe +13, Co +15, Ni +17.3 eV. L₃ edges: Ca 346.2, Ti 455.8, V 512.1, Cr 574.1, Mn 638.7, Fe 706.8, Co 778.1, Ni 852.7. F K is 690.0. HOPG: a step at 284.3 plus two Lorentzian peaks of width 0.3 eV at 285.4 and 291.6, with heights 3 and 2. Plain C: a step at 284.3 with a single broad peak (width 1.5 eV).

- [ ] **Step 1: Write failing tests**

```python
def max_slope(material, lo, hi):
    e = np.arange(lo, hi, 0.01); y = spectrum(material, e)
    return e[np.argmax(np.gradient(y, e))]

def test_calibration_edges():
    assert abs(max_slope("C", 280, 290) - 284.3) < 0.2
    assert abs(max_slope("TiN", 395, 405) - 399.4) < 0.2
    assert abs(max_slope("CrFeCoNi", 525, 535) - 530.3) < 0.2

def test_hopg_is_sharper_than_c():
    e = np.arange(283, 295, 0.01)
    h, c = spectrum("HOPG", e), spectrum("C", e)
    assert e[np.argmax(h)] == pytest.approx(285.4, abs=0.1)
    assert h.max() > 1.5 * c.max()
    assert not np.allclose(h, c)

def test_contamination_is_small():
    assert spectrum("V", np.array([300.0]))[0] - spectrum("V", np.array([280.0]))[0] < 0.1

def test_write_reference_set(tmp_path):
    ref = write_reference_set(tmp_path)
    rows = list(csv.DictReader(open(ref)))
    assert [r["name"] for r in rows][:3] == ["C", "HOPG", "CaF2"]
    assert {r["name"]: float(r["transmission"]) for r in rows}["Phosphor"] == 0
    assert (tmp_path / "spectra" / "HOPG.csv").exists()
```

- [ ] **Step 2:** `pytest tests/sim/test_refspectra.py -v`. Expected: FAIL (module missing).
- [ ] **Step 3:** Implement `refspectra.py` as specified.
- [ ] **Step 4:** Run the tests. Expected: PASS.
- [ ] **Step 5:** Commit: `refspectra: synthetic multimesh reference spectra (HOPG distinct)`.

### Task 2: Ladder ray tracer

**Files:**
- Create: `src/nbs_sim/ladder.py`
- Test: `tests/sim/test_ladder.py`

**Interfaces:**
- Consumes: `beam_on_sample.Rays`, `samples.gaussian_average`, and Task 1's `references.csv` format.
- Produces:
  - `Ladder.from_csv(path: str) -> Ladder`. It loads the spectra relative to the CSV and builds `UnivariateSpline(s=0, ext=3)`.
  - `Ladder(positions, plate=(0.0, 160.0), plate_width=20.0)`.
  - `Ladder.hits(rays: Rays, motor: float) -> LadderHits`.
  - `Ladder.yield_(fractions: dict, energy: float, fwhm: float) -> float`. Meshes contribute their spectrum, photodiode contributes 1.0, others 0.
  - `Ladder.position_name(pid) -> str`.
  - `LadderHits(fractions: dict[str, float], transmission: float, phosphor: Rays | None)`, plus a `dominant()` method.
- **Geometry (document it in the module docstring):**
  - The ladder travels along beam-frame y.
  - A ray at beam y lands at ladder coordinate `u = motor + y`, and across the ladder at `x`.
  - A ray is on position p if `lo ≤ u ≤ hi` and `|x| ≤ width/2`.
  - Otherwise it is on the frame if inside the plate (`plate[0] ≤ u ≤ plate[1]`, `|x| ≤ plate_width/2`), and otherwise it misses.
  - `phosphor` holds the rays on the phosphor, re-centred: `x' = x`, `y' = u − centre`. Ray weights are kept.

- [ ] **Step 1: Write failing tests** (with a `Rays.gaussian(sig_x=0.3, sig_y=0.3)` beam and Task 1's set written to `tmp_path`)

```python
def test_centre_of_mesh():   # motor = centre of TiN ("3")
    h = ladder.hits(beam, 56.2)
    assert h.fractions == {"3": pytest.approx(1.0)}
    assert h.transmission == pytest.approx(0.8)

def test_phosphor_blocks_and_reports_rays():
    h = ladder.hits(beam, 5.0)
    assert h.transmission == pytest.approx(0.0)
    assert h.phosphor.total == pytest.approx(1.0, rel=0.02)   # sig 0.3 fits 2 mm
    assert abs(np.average(h.phosphor.y, weights=h.phosphor.w)) < 0.05

def test_off_the_ladder():
    assert ladder.hits(beam, 300.0).transmission == pytest.approx(1.0)

def test_partial_mesh_partial_frame():   # beam centred on the C hole's upper edge (u = 20)
    h = ladder.hits(beam, 20.0)
    assert h.fractions["0"] == pytest.approx(0.5, abs=0.03)
    assert h.transmission == pytest.approx(0.4, abs=0.03)

def test_yield_mixture_and_photodiode():
    assert ladder.yield_({"8": 1.0}, 500.0, 0) == pytest.approx(1.0)
    assert ladder.yield_({"7": 1.0}, 500.0, 0) == 0.0
```

- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3:** Implement `ladder.py`.
- [ ] **Step 4:** Run. Expected: PASS.
- [ ] **Step 5:** Commit: `ladder: 1-D ray tracer for the multimesh reference ladder`.

### Task 3: `RayMultiMesh` sim device and the `ref` mixture

**Files:**
- Modify: `src/nbs_sim/devices/manipulator.py`
  - Move `_start_rays` and `_watch_rays` from `ManipulatorBase` into a `RayBundleMixin`. Both `ManipulatorBase` and `RayMultiMesh` use it.
  - Add `class RayMultiMesh(MultiMesh)`.
- Modify: `src/nbs_sim/beamline.py`: add `reference_holder()` and `reference_yield()`, and load the ladder in `configure_samples`.
- Modify: `src/nbs_sim/devices/detectors.py`: the `ref` branch.
- Test: `tests/sim/test_multimesh_rays.py`

**Interfaces:**
- Consumes: Task 2's `Ladder` and `LadderHits`.
- Produces:
  - `RayMultiMesh(prefix, parent=None, reference_file=None, beam_rays=None, **kw)`.
  - pvproperties:
    - `transmission` (float)
    - `Sim:Overlap` (1 − miss fraction)
    - `Sim:SampleID` (string: the dominant position's name, or "")
    - `Sim:Fractions` (JSON char array, keyed by position name)
    - `Phosphor:Rays` (double array, `max_length = 5 * 50000`; truncate and log once if longer)
    - `Phosphor:RaysCount` (int)
  - These refresh every 0.2 s.
  - Methods: `load_reference(basedir)` and `ladder_hits() -> LadderHits | None`. Hits are cached per `(self.x.true_position(), rays.seq)`.
  - `Beamline.reference_holder()` returns the `reference_sampleholder` role device if it has `ladder_hits`, else None.
  - `Beamline.reference_yield(energy, fwhm) -> float | None`.
  - In the `ref` detector: if `parent.reference_yield(...)` is not None, return `flux * that`. Otherwise use today's code.
- Without rays (no bundle yet), `ladder_hits()` uses a pencil beam: one ray at (0, 0) with weight 1.

- [ ] **Step 1: Write failing tests**, in the style of `test_manipulator_rays.py` (set `bl.reference_sampleholder = mm`, then set `mm._rays` and stub `mm.x.true_position`):
  - `test_multimesh_class_unchanged`: `set(MultiMesh("T:").pvdb)` equals the set from before this task. Record it in the test as a literal.
  - `test_ref_reads_tin_n_edge`: motor at 56.2. The max slope of `bl.reference_yield(e, 0)` over 395–405 eV is within 0.2 of 399.4.
  - `test_ref_photodiode_flat_and_blank_zero`.
  - `test_transmission_and_fractions_json`: run the scan body once at 5.0, then at 56.2.
  - `test_no_reference_holder_keeps_all_ref`: `reference_yield` is None, and the detector uses `refspl`.
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3:** Implement as specified.
- [ ] **Step 4:** Run the new tests and the whole `tests/sim`. Expected: PASS, with no regressions in `test_manipulator_rays.py` or `test_step_d.py`.
- [ ] **Step 5:** Commit: `RayMultiMesh: ray-traced reference ladder; ref reads the mesh mixture`.

### Task 4: Sim `Screen`

**Files:**
- Create: `src/nbs_sim/devices/screens.py`
- Modify: `pyproject.toml`, to add a `[project.entry-points."nbs_sim.devices"]` entry `screen = "nbs_sim.devices.screens:Screen"` (add the group if it's missing).
- Test: `tests/sim/screen_ioc.py` (a spawnable IOC) and `tests/sim/test_screen.py`

**Interfaces:**
- Produces: `Screen(prefix, move_time=2.0, parent=None)` with PVs `Cmd:In-Cmd`, `Cmd:Out-Cmd`, `In-Sts` (0/1) and `Pos-Sts` (0 out, 1 in, 2 moving). It starts out. A command while moving retargets.

- [ ] **Step 1:** Write `test_insert_and_retract`. Spawn the IOC with `move_time=0.3` on port 28064, then:
  - `Cmd:In-Cmd` = 1 gives `Pos-Sts` 2 within 0.1 s, then `Pos-Sts` 1 and `In-Sts` 1 within 1 s.
  - `Cmd:Out-Cmd` returns both to 0.
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run. Expected: PASS.
- [ ] **Step 5:** Commit: `devices: sim in/out Screen`.

### Task 5: Camera rendering

**Files:**
- Create: `src/nbs_sim/camera/__init__.py`, `src/nbs_sim/camera/render.py`
- Test: `tests/sim/test_camera_render.py`

**Interfaces:**
- Produces:
  - `CameraSpec`, a dataclass with: `name`, `cam_prefix`, `image_pv`, `rays_pv`, `visible_when` (dict `{pv, eq}` or None), `path_clear_pv` (str or None), `current_pv` (str or None), `nx=640`, `ny=480`, `pixel_mm=0.01`, `centre_mm=(0.0, 0.0)`, `flip_x=False`, `flip_y=False`, `blur_mm=0.02`, `counts_per_unit=2.0e5`, `dark=50.0`, `read_noise=3.0`, `shot_noise=True`, and `ref_current_ma=400.0`.
  - `render(rays: Rays | None, spec: CameraSpec, exposure_s: float, scale: float = 1.0, rng=None) -> np.ndarray` (uint16, shape (ny, nx)).
- Mapping:
  - `col = (nx−1)/2 + (x − cx)/pixel_mm`
  - `row = (ny−1)/2 − (y − cy)/pixel_mm`, so beam-up is image-up
  - flips are applied afterwards.
- Signal: `counts = hist(w) · counts_per_unit · exposure_s · scale`, blurred by `blur_mm/pixel_mm` px (`scipy.ndimage.gaussian_filter`). Then add `dark` and noise, and clip to [0, 65535]. `rng=None` with `shot_noise=False` and `read_noise=0` is deterministic. Use that in tests.

- [ ] **Step 1: Write failing tests**
  - `test_centroid_follows_offset`: rays centred at x = +0.5 mm put the centroid col at `319.5 + 50` (±0.5).
  - `test_exposure_scales_counts`: the sum minus dark doubles from 0.1 s to 0.2 s.
  - `test_saturation_clips`: max = 65535.
  - `test_none_rays_dark_frame`: all pixels equal `dark` (noise off).
  - `test_flip_x`.
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run. Expected: PASS.
- [ ] **Step 5:** Commit: `camera: render frames from ray bundles`.

### Task 6: Camera bridge (`nbs-sim-camera`)

**Files:**
- Create: `src/nbs_sim/camera/bridge.py`
- Modify: `pyproject.toml`: add the script `nbs-sim-camera = "nbs_sim.camera.bridge:main"` and the optional dependency `camera = ["p4p"]`.
- Test: `tests/sim/fake_cam_ioc.py` (a caproto IOC serving the `cam1:` PVs below plus `T:Rays`, `T:In-Sts` and `T:PathClear`) and `tests/sim/test_camera_bridge.py`
- Optional test: `tests/sim/test_camera_pvadriver.py`, skipped unless `podman` and `docker.io/prjemian/synapps:latest` are available. It is the spike, automated, with the `st.cmd` from Task 8.

**Interfaces:**
- Consumes: Task 5's `CameraSpec` and `render`, and `beam_on_sample.Rays.from_flat`.
- Produces:
  - `load_cameras(path) -> list[CameraSpec]`, reading TOML `[[camera]]` tables whose keys equal the field names.
  - `CameraBridge(specs, pva_conf: dict | None = None)` with `start()` and `stop()`.
  - `main(argv)`, as `nbs-sim-camera --config cameras.toml`.
- The CA client is `caproto.threading.client`. The bridge reads `cam1:Acquire_RBV`, `AcquireTime_RBV`, `AcquirePeriod_RBV`, `ImageMode_RBV` (0 Single, 1 Multiple, 2 Continuous) and `NumImages_RBV`, and writes `cam1:PvName`. The PVA server is `p4p.server.Server` with one `SharedPV(nt=NTNDArray())` per camera.
- `scale` = (current / `ref_current_ma` if `current_pv`, else 1) × (`PathClear` if `path_clear_pv`, else 1) × (`visible_when` holds, else 0).

- [ ] **Step 1: Write failing tests** (start the fake IOC, then the bridge with PVA ports 28075/28076 on loopback, and read with a `p4p.client.thread.Context` monitor):
  - `test_trigger_posts_one_frame_after_exposure`: `Acquire_RBV` 0→1 with `AcquireTime` 0.2. Exactly one new frame arrives, 0.15–0.6 s later, and its centroid matches the fake rays.
  - `test_no_frame_while_idle`.
  - `test_continuous_posts_repeatedly`: in Continuous mode with period 0.1, at least 4 frames arrive in 0.6 s.
  - `test_invisible_gives_dark_frame`: `T:In-Sts` = 0 gives a frame with max ≤ dark + 6·read_noise.
  - `test_no_rays_still_answers_trigger`: the rays PV is absent and the trigger still gets a dark frame.
  - `test_pvname_written_on_start`: the fake records a `PvName` put equal to `image_pv`.
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3:** Implement. Render on a worker thread. Post via `SharedPV.post`. Ignore Acquire edges that arrive while a frame for the same trigger is pending.
- [ ] **Step 4:** Run all of `tests/sim`. Expected: PASS. The optional podman test passes when run explicitly (`pytest -m podman`).
- [ ] **Step 5:** Commit: `camera: nbs-sim-camera bridge (p4p NTNDArray, trigger-driven)`.

### Task 7: claude-pods configuration, devices module and KB

**Files (claude-pods):**
- Create: `startup/references/` (generated by `nbs-sim-refspectra startup/references`; commit the output).
- Create: `startup/claude_devices.py`, holding:
  - `MultiMeshBuilder(prefix, *, name, **kw)`: `Manipulator1AxBase` + `Bar1d`, with `x = Cpt(EpicsMotor, "MMesh}Mtr")`, ucal's positions and alias table, and `set_sample` falling back to "6";
  - `Screen(Device)`, with `in_cmd`, `out_cmd`, `in_sts`, `pos_sts` and `set("in"|"out")` returning a status done when `In-Sts` matches;
  - `ScreenCam`: `SingleTriggerV33` + `AreaDetector` with `cam`, `image`, `stats1` and `hdf5` (`FileStoreHDF5IterativeWrite`, path `/data/cameras/<name>/`, staged with `nd_array_port="PVA"`).
- Modify:
  - `startup/devices.toml`: add `multimesh` (`_role = "reference_sampleholder"`, prefix `NBS_SIM:multimesh:`), `multimeshx` alias, `fs1` screen, `fs1_cam` and `mesh_cam` (`_group = "cameras"`), and give `ref` `_node = "multimesh"` and a new `_desc`.
  - `startup/beamline.toml`: `has_motorized_eref = true` under `[configuration]`.
  - `startup/sim_conf.toml`: loaders `"MultiMeshBuilder" = "nbs_sim.devices.manipulator.RayMultiMesh"` and `"Screen" = "screen"`; devices `multimesh = { reference_file = "references/references.csv", beam_rays = "NBS_OPTICS:multimesh:Rays" }` and `fs1 = { move_time = 2.0 }`.
  - `startup/beam_optics.sim.toml`: `fs1` gets `node = "fs1"`, `rays = true`, `inserted = { pv = "NBS_SIM:fs1:In-Sts", eq = 1 }`. Replace `fs_es` with a `multimesh` marker (`node = "multimesh"`, `s = 49.5`, `rays = true`).
  - `startup/beam_map.toml`:
    - node `fs1`: `upstream = "m1"`, `blocked_when = { pv = "NBS_SIM:fs1:In-Sts", eq = 1 }`; `mono` becomes `upstream = "fs1"`.
    - node `multimesh`: `upstream = "gv_es"`, `blocked_when` a list of two conditions `between = [4.0, 6.0]` and `between = [149.0, 153.0]` on `NBS_SIM:multimesh:MMesh}Mtr.RBV`; `es_chamber` becomes `upstream = "multimesh"`.
  - `startup/beam_map.sim.toml`: `[nodes.multimesh] transmission = { pv = "NBS_SIM:multimesh:transmission" }`.
  - `knowledge/calibration/energy-reference.md`: rewrite per the design (ladder, eref per edge, calibration energies, blocking pauses scans).
- Test: `tests/test_beam_config.py` (claude-pods), covering:
  - `load_map` of `beam_map.toml` with the overlay;
  - `load_layout` of the layout (node names exist in the map);
  - `test_unknown_alias_falls_back`;
  - `test_alias_targets`: `c`→"0", `n`→"3", `o`→"6", `ni`→"6";
  - `generate_device_config` with `sim_conf` maps `multimesh` to `RayMultiMesh` and cameras to `IGNORE`.

- [ ] **Step 1:** Write the claude-pods tests. Run them (`pixi run -e qs pytest tests/test_beam_config.py`). Expected: FAIL.
- [ ] **Step 2:** Make the config and module changes. Generate the references.
- [ ] **Step 3:** Run them again. Expected: PASS. Also confirm that `pixi run -e qs qs-pytest` (profile tests) still passes. This verifies that `claude_devices` imports from `startup/`. If it doesn't, move the module into nbs-sim as `nbs_sim.claude_devices` and record why in the design.
- [ ] **Step 4:** Commit to claude-pods: `multimesh ladder, fs1 screen and cameras: config, devices, KB`.

### Task 8: Camera pods

**Files (claude-pods):**
- Create: `compose/cameras/st.cmd`. This is the spike `st.cmd` with `$(CAM_PREFIX)` and `$(CAM_PVNAME)` from the environment, Int16 `image1`, and `XSIZE`/`YSIZE` 1024.
- Create: `compose/cameras/docker-compose.yml`. Services `cam-fs1` and `cam-mesh`, from `docker.io/prjemian/synapps:latest`, with:
  - command `bash -c 'cd /cameras && tail -f /dev/null | /opt/synApps/support/areaDetector-R3-11/pvaDriver/iocs/pvaDriverIOC/bin/linux-x86_64/pvaDriverApp st.cmd'`;
  - env `CAM_PREFIX` (`NBS_SIM:fs1_cam:` and `NBS_SIM:mesh_cam:`), `CAM_PVNAME` (`NBS_CAM:fs1:Image` and `NBS_CAM:mesh:Image`), and `EPICS_CA_MAX_ARRAY_BYTES=10000000`;
  - a named volume `camera-data` at `/data/cameras`.
- Create: `compose/camera-bridge/docker-compose.yml` and `.development.yml`, modelled on optics-ioc (`pixi run camera-bridge`).
- Create: `scripts/camera-bridge-start.sh`, modelled on `optics-ioc-start.sh`. It runs `nbs-sim-camera --config startup/cameras.sim.toml`.
- Create: `startup/cameras.sim.toml`, with two cameras:
  - `fs1`: `rays_pv` `NBS_OPTICS:fs1:Rays`, `visible_when` In-Sts eq 1, `path_clear_pv` `BEAM:fs1:PathClear` (use the map's prefix), `pixel_mm` 0.02, nx/ny 640/480;
  - `mesh`: `rays_pv` `NBS_SIM:multimesh:Phosphor:Rays`, `pixel_mm` 0.005, `path_clear_pv` for the `multimesh` node.
- Modify:
  - `compose/pods.toml`: add `cameras` and `camera-bridge` to the `headless`, `develop` and `test` presets, and add sections like `optics-ioc`'s.
  - `pixi.toml`: `[feature.sim.tasks] camera-bridge = "scripts/camera-bridge-start.sh"`.
  - Mount `camera-data` in the queueserver compose at `/data/cameras`.
- PVA discovery: set `EPICS_PVA_ADDR_LIST=camera-bridge` and `EPICS_PVA_AUTO_ADDR_LIST=NO` in the camera services. If hostnames are not accepted (check in Task 9), use the bridge's network broadcast address instead.

- [ ] **Step 1:** `podman-compose -f compose/cameras/docker-compose.yml config` and the same for camera-bridge parse without errors.
- [ ] **Step 2:** Run the Task 6 optional podman test against `compose/cameras/st.cmd`. Expected: PASS.
- [ ] **Step 3:** Commit: `pods: per-camera pvaDriver containers and the camera bridge`.

### Task 9: Docs and live trial

**Files:**
- Modify (nbs-sim): `docs/beam-optics.md`, adding a Decisions entry and a short "Screens, cameras and the multimesh" section; `docs/plans/optics-next-steps.md`, fixing the pvaDriver/ADURL claim and marking Step C part 1 done.
- Modify: `~/work/xraygui/STAGE`, the claude-pods `README` pods list, and `wt/optics-cameras/TASK.md`.

- [ ] **Step 1:** Commit the docs.
- [ ] **Step 2: Live trial.**
  - Take `claude-pods/.pods-lock`. `qserver status` must be idle; if a plan is running, ask Jamie.
  - Detach the main nbs-sim and claude-pods checkouts at `t/optics-cameras` and record them in STAGE.
  - Start the new pods and restart sim, map-ioc, optics-ioc and queueserver (`--dev`).
- [ ] **Step 3: Checks**, each recorded in `docs/beam-optics.md` "Live trial":
  - fs1 in: Reason `fs1`, i0 = 0, and the fs1 camera Stats total > 0. M1 pitch +0.01 mrad moves Stats centroid x by the predicted pixels (0.41 mm × the fs1 lever ratio over `pixel_mm`).
  - `c_xas`, `n_xas` and `o_xas` move the ladder to positions 0, 3 and 6. `ref` shows the edge at 284.3, 399.4 and 530.3 eV. i0 is 0.8 of its off-ladder value.
  - Ladder at the phosphor: the scan suspends with Reason `multimesh`, and the mesh camera shows the ~1 mm spot. It resumes after moving off the phosphor.
  - Stats, `image1` and the HDF5 frame agree.
- [ ] **Step 4:** Release the lock. Tell Jamie whether the GUI or runner needs a restart. Commit the trial notes.
