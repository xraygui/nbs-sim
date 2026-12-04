# Optics misalignment: a beamline that needs aligning, and a score for it

Written 2026-12-04 with Jamie. Thread `t/optics-misalignment` (nbs-sim, claude-pods).

## Why

In the optics sim the perfect alignment is every mirror axis at 0, so any alignment code "wins" by moving everything to 0. Jamie wants to exercise mirror optimisation code (his own and agents') against a beamline that is genuinely misaligned by hidden amounts, many times over, and judge each run by the beam it produced.

## Decisions (Jamie)

- **Approach C:** misalignment is a run-time optics sim effect (`SIMCTL:`, no restart), plus a scoring tool.
- **Judged by the beam:** flux, spot centre and spot size at the sample. The saved offsets only record where "right" was.
- **Only the axes the optics model:** two or three per mirror (pitch, translation along the surface normal, roll). Yaw, along-beam Z and the across-width axis stay unmodelled.
- **claude-pods geometry:** M1 steers horizontally, **M3 vertically**.
- **claude-pods has no branches.** Remove `branch_es` / `branch_other` and M3 X's role as a branch selector, and fix every KB note and description that mentions them (branches matter for HAXPES/NEXAFS, not here).

## Part 1: claude-pods geometry (no nbs-sim code)

- `startup/beam_optics.sim.toml`, element `m3`: `plane = "y"`, `side = 1` (deflects up; my call). `translation` stays M3 Y, now the true surface normal; add `roll` on M3 R. Re-check with xrt that the waist is still at the sample (within ±0.1 m) with ~1 mm FWHM in both planes; re-solve `focal_x_m` / `focal_y_m` with the linear model if not (the layout's comment block explains the method).
- `startup/beam_map.toml`: drop `branch_es` and `branch_other`; `psh7.upstream = "m3"`; `m3.desc` without the branch.
- Descriptions and notes that mention branches or contradict the layout:
  - `devices.toml` `mir1._desc` (says plane mirror; the layout's M1 is a toroid that images the source at the 42 m exit slit) and `mir3._desc` (branch; now deflects vertically).
  - `knowledge/hardware/mono-and-mirrors.md` (M1 "plane", M3 branch paragraph, `nodes`/`tags` front matter), `knowledge/about-this-beamline.md` ("picks the branch"), `knowledge/README.md` ("what each branch is"), `README.md` ("branch selection included"), comments in `beam_map.sim.toml` and `beam_optics.sim.toml`.
  - `knowledge/hardware/screens-and-cameras.md` (camera-tiled, integrated 2026-12-04): its M3 guidance (spot moves ~10 mm/mrad, leaves mesh_cam within ±0.15 mrad) becomes vertical: along the ladder axis, so M3 pitch also changes which part of the ladder the beam hits.
- The nbs-sim example layout (`examples/claude-optics`) and its tests keep the old horizontal M3; they are a frozen example.

## Part 2: the misalignment effect (nbs-sim)

- The optics IOC gets its own `EffectRegistry(process="optics")` (Step E of `docs/plans/optics-next-steps.md`), serving `SIMCTL:optics:Manifest` and `SIMCTL:optics:Seed`.
- One effect per mirror element: **`<mirror>.misalign`**, with one parameter per live input the element actually has, from `pitch_mrad`, `translation_mm`, `roll_mrad` (M1: all three; claude-pods M3 after Part 1: all three). Defaults 0, no min/max.
- **Meaning:** the mirror itself sits off by the offset, so the optics see `reading − offset` for that input. The best motor reading is therefore the offset. Motor readbacks stay honest.
- **Where:** a hook applied to the resolved element states (`engine.resolve`, or a wrapper used by the IOC), so both backends get it. Enabling, disabling or changing a parameter marks the beam dirty.
- **Off is identical:** with every misalign effect off (or all offsets 0), output is bit-identical to now. Test it on both backends.
- **Random draws:** a command draws offsets per mirror axis from a seed, sets them through `SIMCTL:`, enables the effects, and prints (optionally saves as JSON) the truth: `nbs-sim-ctl misalign random --seed N [--size AXIS=SIGMA ...] [--cap AXIS=LIMIT ...] [--save FILE]`, plus `misalign clear` and `misalign show`. It only writes PVs: no optics engine in the CLI.
  - Draws are Gaussian with the given sigma, **truncated (redrawn) at a hard cap per axis** (Jamie, 2026-12-04): losing the beam at the sample is allowed and part of the task, but the beam must always be findable on FS1.
  - **FS1 rule:** with M1's motors at 0, the beam centre on FS1 (5 m after M1) stays inside fs1_cam's field (25.6 x 19.2 mm). Default caps (my call, from ~10 mm/mrad pitch, ~2 mm/mm translation plus the toroid kick, ~0.26 mm/mrad roll at FS1): M1 pitch 0.5 mrad, translation 2 mm, roll 1 mrad (all at once: ~10 mm horizontal, inside ±12.8 mm). M3 does not affect FS1 or flux (nothing clips after it); caps pitch 0.3 mrad (~3 mm at the sample), translation 1 mm, roll 1 mrad. A test traces the worst-case cap corners through the engine and checks the FS1 rule.
  - Default sigmas (my call): half the caps. M1 pitch alone loses the sample at about ±0.2 mrad, so many draws mean "find the beam on FS1 first". Seeds, sizes and caps are how tests vary difficulty.
- **Scenarios:** usable from nbs-sim scenario files (`set = { "m1.misalign" = { enable = true, pitch_mrad = 0.02 } }`) with `processes = ["main", "optics"]`.
- claude-pods: `simctl` and `sim-scenario` tasks must reach the `optics` process (`--process optics`, or however `startup_processes` can learn it).

## Part 3: the alignment score (nbs-sim)

- **Two engine runs, same backend (my call, after the builder check):** the scorer reads the live inputs over CA (mirror motor readbacks, the `misalign` offsets, energy, eslit transmission) and runs the optics engine twice on the same layout:
  - **live:** the motor readings with the live offsets applied;
  - **ideal:** every mirror at its offset (the perfectly aligned beam; offsets cancel exactly, so no search).
  
  Both runs hold the multimesh attenuator at 1: the ladder is a reference device positioned for spectra, and its live transmission depends on the beam (0 on the phosphor), which would cancel or blank the comparison. The live ladder transmission is reported separately, for information. A perfectly aligned beam scores exactly 1.0 / 0 mm, since both runs use the same model.
- **Measured at the sample marker** (`es_chamber`): total transmission to it (product of node transmissions along the path), and the beam's centre and size there (`CenX/CenY/SigX/SigY` moments).
- **Who runs it and where (Jamie, 2026-12-04):** whatever drives a test (an external agent on the host, a test script, Jamie by hand), never the alignment code under test, and never bluesky or the queueserver. The scorer needs CA and, for claude-pods' xrt layout, xrt, so claude-pods gets a host pixi task (`pixi run -e pods optics-score`) that runs it inside the optics-ioc container (`podman exec`) and prints JSON. The scoring is also a Python function (`score(layout, values) -> dict`) for nbs-sim's tests.
- **No beam at the sample** is a defined result: `beam_at_sample: false`, flux ratio 0, centre and size null.
- **A test run:** `simctl misalign random --seed N --save truth.json` -> alignment code works with i0, sc, fs1_cam, mesh_cam -> `optics-score` -> the test compares the JSON with its thresholds.
- **Report:** `nbs-sim-optics-score --layout L --map M [--json]` prints, and returns as JSON: flux ratio (live / ideal), spot centre offset (mm, x and y), spot size ratio (x and y), plus for information each misaligned axis's `motor reading − offset` (how far the motors are from the truth; degenerate pairs like pitch and translation can trade off, which is why it is information, not the score). No single pass/fail number: tests set their own thresholds.
- Flux is geometric (optics transmission), not i0, so ring current and noise don't enter.

## Non-goals

- Unmodelled axes (yaw, along-beam Z, across-width); aberrations, coating non-uniformity.
- The exit slit as a real slit (option A), apertures downstream of M3 and thermal drift: separate threads (they add real tuning cliffs and drift; misalignment works without them).
- Hiding the truth from an agent under test: the offsets are readable via `SIMCTL:` PVs. The e2e harness (`t/e2e-harness`) must keep `SIMCTL:` and the saved truth away from the agent; not solved here.
- An e2e scenario pack for alignment (follows once the harness question is settled).

## Constraints

- The map IOC never imports optics; real operations unaffected.
- Effects off → bit-identical optics output.
- Live work: pods lock, qserver idle check before restarting optics-ioc or map-ioc.

## Approaches considered

- **A. A misalignment file read at start** (overriding inputs' `nominal`): simplest, but every new misalignment needs an optics-ioc restart, and the answer sits in a readable file.
- **B. A run-time optics effect:** no restart, seeds and presets, scenario-driven, and the hook later serves drift.
- **C. B plus a scoring tool (picked):** tests call the scorer after each alignment run.

## Left to the builder

- Hook placement (inside `resolve` with an offsets argument vs. a wrapper), and how the IOC wires `SIMCTL:` channels into its pvdb and dirty flag.
- Where `misalign` lives in `nbs-sim-ctl` (subcommand) and how claude-pods reaches the `optics` process.
- Exact score field names; docs (`docs/beam-optics.md`, `docs/sim-control.md`), tests (engine unit tests both backends, a CA test toggling an effect on a spawned optics IOC, scorer against a known offset).
- Live check: lock, idle, restart optics-ioc (and map-ioc for the map change); draw a misalignment, see i0/mesh_cam change, score it, restore by hand (motors to the offsets) and score again.
