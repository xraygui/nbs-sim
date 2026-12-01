# Optics attenuators: one path for every transmission

Written 2026-12-01 with Jamie. Thread `t/optics-attenuators` (nbs-sim, claude-pods).

## Why

Intensity is counted on two paths that disagree:

- **Detectors** (i0, sc, ref) read absolute flux from the map IOC's node `Flux`: ring current times every node `transmission` in the sim overlay, both the fake ones (`NBS_SIM:eslit:transmission`, `NBS_SIM:multimesh:transmission`) and the optics ones (`NBS_OPTICS:<node>:Transmission`).
- **Cameras** (nbs-sim-camera) take brightness from the ray weights times ring current. The weights only carry optics clipping, so closing the exit slit dims i0 but not mesh_cam.

Jamie wants a single path: anything with a transmission that is not otherwise an optical element runs through the optics trace, so every ray consumer sees it.

This is step 1. Step 2 (separate thread) replaces the eslit attenuator with a vertical two-blade `slit` element with fake dispersion at 42 m (option A: rays get a fixed random energy offset, shifted by D·δ at the slit, so flux grows with the gap and M3 images the slit onto the sample; resolution stays the `ExitSlit` formula).

## Goals

- New optics element type `attenuator`: `transmission` is a live input (any PV; `default` 1 while disconnected) that multiplies the ray weights uniformly. Both backends.
- Its effect shows in the node's `NBS_OPTICS:<node>:Transmission` (the engine already computes w_out/w_in per node) and in every ray bundle downstream.
- claude-pods: every fake overlay transmission becomes an attenuator, and the overlay lists only `NBS_OPTICS:` transmissions.
  - `eslit` on node `mono`, s = 41.9 (just before `int_focus`), reading `NBS_SIM:eslit:transmission`.
  - `multimesh` attenuator on node `multimesh`, s = 49.51 (after the `multimesh` marker whose rays RayMultiMesh reads, so there is no feedback loop), reading `NBS_SIM:multimesh:transmission`.
- Same change in the nbs-sim example `examples/claude-optics`.
- The optics IOC warns at startup when the beam map overlay (if it can find one beside the layout, or given by option) lists a non-`NBS_OPTICS:` transmission on a node that has optics elements: that would be counted twice by detectors or missed by cameras.

## Non-goals

- No change to the camera bridge, the manipulator or the detectors: they already read rays (cameras, fractions) or map flux (detectors).
- Shutters, gate valves and branch selection stay in the map (blocking, `PathClear`); they are status, not transmission.
- No geometry for attenuators: the multimesh frame's clipping is applied as a uniform weight factor downstream (the ladder device still traces its own frame).
- The exit slit model itself (step 2).

## Constraints and consequences

- The map IOC still never imports optics; real operations are unaffected.
- With the optics IOC down, the overlay's `NBS_OPTICS:` inputs are disconnected and sim mode ignores them, so the eslit no longer attenuates i0. Accepted: the sim needs the optics IOC anyway.
- With every attenuator at 1, output must be bit-identical to now (test both backends).
- xrt backend: an attenuator change re-traces only from that element (existing incremental logic); scaling weights must not re-shine.

## Approaches considered

1. **Fakes into the trace (picked).** Rays become the single record of intensity; cameras need no change; step 2 swaps one element.
2. **Cameras read map flux, rays only for shape.** Keeps fakes out of optics, but each camera must normalise by the bundle arriving at its node, which isn't published (mesh_cam sees only the phosphor subset; within-node clipping doesn't match the map's flux-before-own-transmission). Rejected as fiddly.

## Left to the builder

- Where the overlay-lint lives (optics IOC startup or `nbs-optics` CLI) and how it locates the overlay.
- Layout docs (`layout.py` docstring, `docs/beam-optics.md`) and tests: engine unit tests on both backends, a layout parse test, and the claude-pods layout loading cleanly.
- Live check afterwards: lock, idle qserver, restart optics-ioc and map-ioc; mesh_cam counts and i0 both scale with eslit.
