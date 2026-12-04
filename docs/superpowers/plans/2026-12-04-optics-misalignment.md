# Optics misalignment Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** hidden, capped mirror offsets as an optics sim effect, a host-run scorer judging the beam at the sample, and the claude-pods geometry (M3 vertical, no branches).

**Architecture:** the optics IOC adds enabled offsets to the `values` dict under reserved keys; `engine.resolve` subtracts them from the mirror inputs, so both backends and the xrt worker get them for free. `nbs-sim-ctl misalign` draws and writes them over `SIMCTL:optics:`; caps come from the layout (`misalign_cap`) and become the params' min/max. `nbs-sim-optics-score` reads the live inputs and offsets over CA and runs the engine twice (live, ideal), all attenuators held at 1.

**Tech Stack:** Python, numpy, caproto, xrt (optional), TOML, pixi tasks.

**Spec:** `docs/plans/2026-12-04-optics-misalignment-design.md`

## Global Constraints

- No offsets (or all 0) -> optics output bit-identical to now, both backends.
- Offsets are in motor-reading units: the best motor reading is `nominal + offset`.
- The map IOC never imports optics. Commit trailer `Task: optics-misalignment`.
- Tests: `PYTHONPATH=src .venv-xrt/bin/python -m pytest tests/optics tests/simctl -q -p no:cacheprovider`; full suite in the claude-pods qs env with the caproto fork.

## Review Focus

- A disconnected motor PV with an offset: the input's default/fallback is still shifted by the offset (consistent with the motor "being" at its default). Test in Task 1.
- `scale`/`sign`/`nominal` inputs: optimum at `nominal + offset` in raw units. Test in Task 1.
- Optics IOC down when `nbs-sim-ctl` runs: `--optional-process optics` skips it with a warning, plain commands still work. Test in Task 3.
- Same seed -> same draw, independent of effect listing order; draws never exceed caps. Test in Task 3.
- No beam at the sample: scorer returns `beam_at_sample: false` without NaN arithmetic warnings. Test in Task 4.

---

### Task 1: offsets in the engine; `misalign_cap` in the layout

**Files:** `src/nbs_sim/optics/engine.py`, `src/nbs_sim/optics/layout.py`; tests `tests/optics/test_misalign.py`.

**Interfaces (produces):**
- `MISALIGN_AXES = ("pitch", "translation", "roll")`; `misalign_key(element: str, axis: str) -> str` returning `"@misalign:<element>:<axis>"` (engine.py).
- `resolve` subtracts `sign * scale * values[misalign_key(...)]` from a mirror's pitch/translation/roll input when the key is present (no key: untouched expression).
- `ElementSpec.misalign_cap: dict` (axis -> positive float), layout key `misalign_cap = { pitch = 0.5, ... }` on mirrors only, keys limited to the element's own inputs among MISALIGN_AXES.
- `Layout.misalign_axes() -> dict[str, tuple[str, ...]]`: mirror name -> its inputs among MISALIGN_AXES (in that order).

- [ ] Tests: `test_offsets_absent_bit_identical`, `test_offset_equals_moving_the_motor` (offset o with reading 0 == no offset with reading -o, exact equality of `nodes`, linear; xrt in test_xrt-style skip), `test_optimum_at_nominal_plus_offset_with_scale_sign` (input with nominal 0.3, scale 2, sign -1), `test_offset_shifts_default`, `test_misalign_cap_parse` (+ invalid: non-mirror, unknown axis, axis without input, non-positive).
- [ ] Implement, run, commit.

### Task 2: misalign effects in the optics IOC

**Files:** `src/nbs_sim/optics/ioc.py`; tests `tests/optics/test_misalign_ioc.py` (CA, ports 28064/28065 like `test_optics_ioc.py`).

**Interfaces:** `OpticsIOC.effects: EffectRegistry(process="optics")` with one `Effect("misalign")` per mirror in `layout.misalign_axes()`, owner = element name, params `Param(axis, 0.0, units=<"mrad"|"mm">, min=-cap, max=cap)` (no min/max without a cap); `on_change` marks the beam dirty. `OpticsIOC.offsets() -> dict` (misalign keys of enabled effects). `loop` computes with `{**values, **offsets()}`. Registry PVs join `pvdb`; `registry.startup()` runs in the startup hook.

- [ ] CA test: spawn the IOC on the claude example layout (linear), read `SIMCTL:optics:Manifest` (lists `m1.misalign`), write `SIMCTL:m1:misalign:pitch` 0.05 then `Enable` 1 -> `NBS_OPTICS:fs1:CenX` moves by the same amount as pitch reading -0.05 would; disable -> back to the original value exactly.
- [ ] Implement, run, commit.

### Task 3: `nbs-sim-ctl misalign` and `--optional-process`

**Files:** `src/nbs_sim/simctl/cli.py`, `src/nbs_sim/simctl/client.py`; tests `tests/simctl/test_misalign_cli.py` (fake client with an optics manifest).

**Interfaces:**
- `--optional-process NAME` (repeatable): like `--process`, but an unreachable manifest is skipped with a stderr warning. `Catalog(client, processes, optional=())`.
- `misalign random --seed N [--size AXIS=SIGMA]... [--cap AXIS=LIMIT]... [--save FILE]`: for every `*.misalign` effect, sorted by name then axis order, draw `rng.normal(0, sigma)` redrawn while `|x| > cap` (`rng = np.random.default_rng(seed)`); cap = `--cap` else the param's max; sigma = `--size` else cap/2; an axis with neither -> error. Writes params then `Enable=1` per effect (logged like `set`), prints and saves `{"seed", "offsets": {"m1": {"pitch": ...}}, "caps", "sizes"}`.
- `misalign show` (live offsets of enabled effects), `misalign clear` (disable all, params to 0).

- [ ] Tests: deterministic for a seed; within caps; `--size` override; error without cap/size; clear zeroes; optional process missing -> warning and other commands work.
- [ ] Implement, run, commit.

### Task 4: the scorer

**Files:** create `src/nbs_sim/optics/score.py`; `pyproject.toml` script `nbs-sim-optics-score = "nbs_sim.optics.score:main"`; tests `tests/optics/test_score.py`.

**Interfaces:**
- `score(layout, values: dict, offsets: dict, at: str | None = None, engine=None) -> dict`: `at` defaults to the layout's last node. Attenuator inputs held at 1 in both runs (their live values reported under `held`). Live run: `values + offsets`. Ideal: `values` with every mirror input PV replaced by its `nominal` and no offsets. Returns `beam_at_sample`, `flux_ratio` (live weight / ideal weight at `at`), `centre_mm` [dx, dy], `size_ratio` [x, y] (None without beam), `motor_minus_offset` {mirror: {axis: reading - nominal - offset}}, `held` {attenuator: live value}, `offsets`, `at`.
- `main(argv)`: `--map`, `--layout` (default beside the map), `--at`, `--json`, `--timeout`; reads `layout.input_pvs()` and the optics manifest's enabled `*.misalign` params over CA (caproto sync); computes inline.

- [ ] Tests (linear): aligned with offsets and motors at the offsets -> flux_ratio 1, centre 0, size 1 exactly; motor off -> centre equals the engine's shift; M1 pitch far off -> `beam_at_sample` false, no warnings; held attenuator value reported.
- [ ] Implement, run, commit.

### Task 5: claude-pods geometry, caps, tasks, KB

**Files (claude-pods):** `startup/beam_optics.sim.toml` (M3 `plane = "y"`, `side = 1`, roll on `M3ABC-Ax:R`, `misalign_cap` M1 {pitch 0.5, translation 2, roll 1} and M3 {pitch 0.3, translation 1, roll 1}, comments), `startup/beam_map.toml` (no branches), `startup/beam_map.sim.toml` comment, `startup/devices.toml` (mir1/mir3 `_desc`), `knowledge/hardware/mono-and-mirrors.md`, `knowledge/about-this-beamline.md`, `knowledge/README.md`, `knowledge/hardware/screens-and-cameras.md`, `README.md`, `pixi.toml` (`simctl` gets `--optional-process optics`; new `optics-score = "scripts/optics-score.sh"`), create `scripts/optics-score.sh` (podman exec into `optics-ioc_optics-ioc_1` in the profile dir: `nbs-sim-optics-score --map startup/beam_map.toml "$@"`).
**Test:** in nbs-sim, `tests/optics/test_claude_pods_layout.py` (skips if `../claude-pods` is absent): xrt waist at the sample (FWHM 0.9-1.1 mm both planes, minimum within ±0.1 m of 50 m via markers or a quick s-scan); FS1 rule: all 8 sign corners of M1 caps (motors 0) keep fs1 CenX/CenY within ±12.8/±9.6 mm.

- [ ] Layout change, waist check with xrt (re-solve focal lengths with the linear model if needed), FS1 corner test.
- [ ] Map/desc/KB/README edits; check nothing else references `branch_es`.
- [ ] Commit both repos.

### Task 6: docs, review, live trial

- `docs/beam-optics.md` (misalignment and scoring section; layout key), `docs/sim-control.md` (optics process, `misalign`, `--optional-process`).
- Full suite; whole-branch review by a fresh agent.
- Live (lock, idle check): restart map-ioc and optics-ioc `--dev`; `simctl misalign random --seed 1`; see fs1_cam/i0 change; `optics-score`; move motors to the offsets; score ~1.
