# Optics attenuators Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** an `attenuator` optics element so every fake transmission runs through the ray trace and reaches all ray consumers (cameras).

**Architecture:** new element type in `layout.py` with one live input `transmission`; `engine.resolve` clips it to [0, 1] (state `(t,)`); the linear backend multiplies `w`, the xrt backend carries a scalar factor alongside its `alive` mask so the cached incremental re-trace still works. The optics IOC warns about overlay transmissions that bypass the trace. claude-pods and the nbs-sim example move their fakes into the layout.

**Tech Stack:** Python, numpy, xrt (optional), caproto IOC, TOML.

**Spec:** `docs/plans/2026-12-01-optics-attenuators-design.md`

## Global Constraints

- With every attenuator at 1 (and with none), output is bit-identical to now, on both backends.
- A disconnected `transmission` PV reads as 1 (`default` overrides).
- The map IOC never imports optics.
- Commit trailer `Task: optics-attenuators`; tests via `PYTHONPATH=src .venv-xrt/bin/python -m pytest tests/optics tests/beam_map -q -p no:cacheprovider`.

## Review Focus

- Transmission NaN, < 0 or > 1 from a PV: clipped to [0, 1]; NaN reads as the default (1). Test in Task 1.
- Attenuation 0: downstream nodes get EMPTY moments, node transmission 0, empty Rays, no division-by-zero warnings. Test in Task 1.
- xrt: changing only an attenuator must not re-shine or re-trace upstream; changing an upstream mirror afterwards must keep the factor. Test in Task 1 (incremental == fresh).
- An attenuator sharing a node with other elements: node transmission is the product. Test in Task 1.
- Overlay with a fixed `{ value }` transmission on an optics node is also a bypass. Test in Task 2.

---

### Task 1: `attenuator` element (layout, resolve, both backends)

**Files:**
- Modify: `src/nbs_sim/optics/layout.py` (TYPES, `_TYPE_KEYS`, `ElementSpec.transmission`, `inputs()`, `_element`, docstring)
- Modify: `src/nbs_sim/optics/engine.py` (`resolve`)
- Modify: `src/nbs_sim/optics/linear.py`, `src/nbs_sim/optics/xrt_backend.py`
- Test: `tests/optics/test_linear.py`, `tests/optics/test_xrt.py`, `tests/optics/test_layout.py`

**Interfaces:**
- Produces: layout key `type = "attenuator"`, required key `transmission` (live input). `ElementSpec.transmission: LiveInput | None`. Resolved state `(t,)` with `t = min(max(x, 0), 1)`, fallback 1.0.
- xrt rays tuple becomes `(pos, drc, alive, factor)`, `factor` a float (1.0 at the source).

- [ ] **Step 1: Failing tests** in `test_linear.py`:
  - `test_attenuator_scales_weight_downstream`: `[att(s=10, node="a", transmission=pv("T")), marker(s=15, node="b", rays=True)]`; with `{"T": 0.25}` node `a` transmission == 0.25, node `b` moments weight == 0.25, rays row 4 sums to 0.25; sizes equal the unattenuated ones.
  - `test_attenuator_identity_is_bit_identical`: T=1 and T missing give `np.array_equal` rays and equal `nodes` to a layout without the attenuator (marker in its place).
  - `test_attenuator_clips_and_defaults`: T=1.7 -> 1, T=-1 -> 0, T=NaN -> 1, missing -> 1.
  - `test_attenuator_zero`: T=0 -> node `b` moments EMPTY (weight 0), rays shape (5, 0), no RuntimeWarning (`warnings.simplefilter("error")`).
  - `test_attenuator_shares_node`: aperture + attenuator on node `a`: transmission == aperture's × 0.5.
  - In `test_layout.py` invalid cases: attenuator without `transmission` ("needs transmission"); unknown key rejected.
  - In `test_xrt.py`: `test_attenuator_matches_linear` (node transmission and downstream weight equal) and `test_attenuator_incremental`: mirror + attenuator + marker; compute `{}`, then `{"T": 0.5}`, then `{"T": 0.5, "P": 0.05}`; each equals a fresh engine's `nodes` and `transmission`.
- [ ] **Step 2:** run, expect failures (unknown type).
- [ ] **Step 3:** implement. Linear: `w = w * st[0]`. xrt: non-mirror branch; `w_in = factor * w0[alive].sum()`; obs weight `np.where(alive, w0 * factor, 0)`; mirrors pass `factor` through; attenuator sets `factor *= t`. It intersects the element plane like slits (keeps positions consistent).
- [ ] **Step 4:** tests pass, whole `tests/optics` too.
- [ ] **Step 5:** commit.

### Task 2: overlay bypass warning

**Files:**
- Modify: `src/nbs_sim/optics/layout.py` (new `overlay_bypasses`), `src/nbs_sim/optics/ioc.py` (`main`)
- Test: `tests/optics/test_layout.py`

**Interfaces:**
- Produces: `overlay_bypasses(layout, bmap, prefix) -> list[str]`: one message per overlay transmission input on a node that has optics elements whose `pv` is None (fixed value) or doesn't start with `prefix` (layout's PV prefix). Empty when `bmap.physics` is None.

- [ ] **Step 1:** failing test `test_overlay_bypasses`: map with overlay `a = [NBS_OPTICS:a:Transmission, NBS_SIM:x:transmission]`, `b = {value=0.5}`, `side = NBS_SIM:y` (no optics elements): two messages naming `a` / `NBS_SIM:x:transmission` and `b`; none for `side`.
- [ ] **Step 2:** run, fail.
- [ ] **Step 3:** implement; in `ioc.main` load `default_overlay(args.map)` when present into a separate map (`load_map(args.map, overlay)`), log each message with `log.warning`; an overlay that fails to parse logs a warning and continues.
- [ ] **Step 4:** pass. **Step 5:** commit.

### Task 3: configs and docs

**Files:**
- Modify: `examples/claude-optics/beam_optics.sim.toml`, `examples/claude-optics/beam_map.sim.toml`, `docs/beam-optics.md` (element table + a short "Attenuators" section; `mesh_cam ignores eslit` open item resolved)
- Modify (claude-pods worktree): `startup/beam_optics.sim.toml`, `startup/beam_map.sim.toml`
- Test: `tests/optics/test_layout.py::test_example_layout_loads` gains `overlay_bypasses(...) == []`; same check for claude-pods via a one-off command.

- [ ] **Step 1:** layouts: `eslit` attenuator (node `mono`, s 41.9, `transmission = { pv = "NBS_SIM:eslit:transmission", default = 1 }`); claude-pods also `multimesh_mesh` attenuator (node `multimesh`, s 49.51, `NBS_SIM:multimesh:transmission`). Overlays: `mono` and `multimesh` list only `NBS_OPTICS:<node>:Transmission`.
- [ ] **Step 2:** `test_example_layout_loads` asserts no bypasses; check claude-pods: `load_layout` + `overlay_bypasses` on its startup files returns `[]`.
- [ ] **Step 3:** full nbs-sim suite (`tests/optics tests/beam_map tests/sim`) passes.
- [ ] **Step 4:** commit both repos.

### Task 4: whole-branch review, then (with lock and Jamie's OK) live check

- Fresh reviewer over `agent-dev..t/optics-attenuators` in both repos.
- Live: lock, qserver idle, restart optics-ioc + map-ioc; close eslit 200 -> 50 µm: i0 and mesh_cam Stats total both drop ×0.25.
