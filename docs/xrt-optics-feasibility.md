# xrt for the optics sim: feasibility (2026-11-27)

Question (Jamie): can the optics sim (`docs/plans/beam-positioning-plan.md`) be done in a way that's compatible with xrt, without duplicating xrt and without overloading grettir with ray tracing? Try an xrt version of the claude beamline first and measure it.

**Status (2026-11-27): option 2 is implemented. See `docs/beam-optics.md`.**

Prototype: `examples/xrt-optics/` (branch `t/xrt-optics`). It builds the plan's appendix A.7 claude layout in xrt 2.0.0 and benchmarks it against a plain-numpy version of the plan's linear model on the same geometry.

## Short answer

xrt is cheap enough to be the engine. On one grettir core, a full trace of the claude layout takes 8 ms at 4000 rays and 16 ms at 10000 rays. Re-tracing from a moved mirror is a bit faster, because upstream beams are cached. Even recomputing at the plan's 10 Hz cap all the time, that's 8 to 16% of one core, and the engine only recomputes while something moves. The one expensive part is xrt's real `Undulator` source: 0.3 to 0.7 s per shine on the CPU. It has to be cached per energy, or replaced by a Gaussian source sized with the plan's undulator formula (the prototype's default).

Recommendation: keep the plan's contract (layout TOML, per-node PVs, screen profiles, camera bridge) and put xrt behind it as the tracing backend, in nbs-sim's own caproto process. Don't use xrt's built-in softIOC server as the sim's interface. Keep the linear model as a small test oracle and dependency-free fallback.

## Measurements

grettir: 8 cores, 31 GB, no GPU and no OpenCL device; load average about 1.8 with the pods running. `OMP/OPENBLAS/MKL_NUM_THREADS=1`; median of 15. Raw data: `examples/xrt-optics/results/bench-grettir-2026-11-27.json`.

Layout: Gaussian source, FE slits (20 m), flat M1 (25 m, 26 mrad, horizontal), fs1 screen (30 m), mono aperture (35 m), toroidal M3 (45 m, focus at the sample), fs_es screen (49.5 m), sample (50 m). Moments at every screen and 64 x 64 profiles.

| rays | xrt full trace | xrt from M1 | xrt from M3 | linear (numpy) |
| ---: | ---: | ---: | ---: | ---: |
| 1 000 | 3.9 ms | 3.4 ms | 2.1 ms | 0.25 ms |
| 4 000 | 8.1 ms | 7.1 ms | 4.3 ms | 0.53 ms |
| 10 000 | 16 ms | 15 ms | 9.8 ms | 1.2 ms |
| 30 000 | 50 ms | 43 ms | 28 ms | 3.5 ms |
| 100 000 | 186 ms | 212 ms | 118 ms | 21 ms |

xrt `Undulator` source (NSLS-II-like electron beam, ±5 eV window, CPU only):

| rays | shine | re-trace from FE slits with the source cached |
| ---: | ---: | ---: |
| 1 000 | 265 ms | 7 ms |
| 4 000 | 690 ms | 11 ms |

Wall time equals CPU time (single-threaded numpy). The linear model is about 15 times faster, but both are far below what grettir can spare.

## Fidelity: linear vs xrt on the same layout

From `examples/xrt-optics/compare.py`, 40 000 rays; full table in `results/compare-grettir-2026-11-27.txt`. Sizes are RMS in mm.

| case | where | centroid x (xrt / linear) | size x | size y | transmission |
| --- | --- | --- | --- | --- | --- |
| nominal | sample | -0.014 / 0.000 | 0.019 / 0.011 | 0.006 / 0.001 | 0.993 / 0.993 |
| M1 +0.1 mrad | fs1 | +1.006 / +1.002 | 0.963 / 0.964 | 0.760 / 0.763 | 1.000 / 1.000 |
| M1 +0.1 mrad | sample | -0.594 / -0.556 | 0.022 / 0.011 | 0.018 / 0.001 | 0.473 / 0.472 |
| FE 1 x 1 mm, centre +0.5 | fs1 | -0.616 / -0.608 | 0.405 / 0.403 | 0.406 / 0.405 | 0.298 / 0.297 |
| M3 +0.05 mrad | sample | +0.486 / +0.500 | 0.019 / 0.011 | 0.007 / 0.001 | 0.993 / 0.993 |

- Spot motion, image inversion at the mirrors, slit clipping and transmission agree to 1 to 2% (sample centroids after steering, to about 10%). The linear model gets the plan's first-slice workflows (find and centre the beam, blade scans) right.
- The focus differs. The thin-lens model gives a demagnified source (11 µm x 1 µm). xrt's toroid at 26 mrad adds aberrations (19 µm x 6 µm), and the spot grows when the beam is steered off-centre on M3. For "find the focus" or "beam size at the sample" workflows, xrt is the more honest model.
- Both models put the M1 steering signs (2 x pitch x distance, inversion at each mirror) the same way. That also checks the plan's Conventions section, which had left signs to a reference test.

## What xrt 2.0 already has for EPICS

xrt 2.0 ships `xrt.backends.raycing.epics.DynamicBeamline`. It serves a beamline layout (xrtQook XML/JSON, or `BeamLine.export_to_json()`) as pythonSoftIOC records, and runs the tracing in a separate worker process. That process re-traces from the changed element downstream and reuses the cached upstream beams. Tried here (`serve_dynamic.py`, CA port 28064, loopback only):

- It came up with 128 records for the claude layout, for example `XRTCLAUDE:m1:pitch` and `m1:pitch_RBV`, element centres and limits, and slit blades. Writing `m1:pitch` triggered a re-trace, and the readback updated within 0.14 s. Idle CPU was about 0.2% per process.
- **Why not use it as the sim's interface.** Its records are xrt's own element parameters (writable `pitch` in rad, `center`), not the beamline's motor PVs. A bridge from nbs-sim's motor readbacks would still be needed. It has no beam centroid, size or transmission PVs. Images need xrt's `DetectorScreen`, and plain screens publish nothing. The record set is fixed at start. It also brings a second IOC stack (EPICS base through pythonSoftIOC) into a caproto-only sim. The plan's PV contract (`N:CenX`, `N:SigX`, `N:Transmission`, `<screen>:Profile`) is what the beam map, the manipulator and the camera bridge need.
- **What's worth reusing.** Its worker design: trace in a separate process, cache beams per element, and restart from the first changed element. The prototype's `ClaudeXrt.propagate(start=...)` does the same in-process.

## Options

1. **Linear engine only (the plan as written).** Cheapest (0.5 ms per update) with no new dependencies. Gets positions, clipping and transmission right. Wrong about focus size and aberrations, and Step F (grating dispersion) needs hand-built physics. xrt is used only for one-off validation.
2. **xrt as the backend behind the plan's contract (recommended).** Layout TOML, then an xrt `BeamLine` built by nbs-sim (as `claude_xrt.py` does by hand), traced in a process that nbs-sim controls. It runs in the map IOC, or better in its own optics IOC so the map IOC stays light. Live inputs map to xrt attributes (pitch, blades, `center`, R and r for benders, energy). On each change it re-traces from the first changed element and publishes the plan's PVs.
   - Gains: real mirror geometry and focus; signs come from xrt, not from hand-derived formulas (the plan's top risk); and gratings, crystals and figure errors can be added later from xrt's library instead of being written for nbs-sim.
   - Compatibility: staff can open the same layout in xrtQook or xrtGlow through `export_to_json()`. That's untested here.
   - Costs: 8 to 16 ms per update; xrt as an optional dependency (`nbs-sim[xrt]`); xrt's random source has to be shone once per energy and cached, so outputs don't flicker; the `Undulator` source is too slow for every update.
3. **xrt's DynamicBeamline as the IOC, plus a motor-to-xrt bridge.** Least code, but the wrong PV surface and a second IOC stack (see above). Not recommended.

The linear model stays useful under option 2 as a unit-test oracle for the backend (centroids and transmission to 1 to 2%) and as a fallback when xrt isn't installed. It's about 100 lines (`linear_ref.py`), so it isn't a duplicate of xrt.

## Caveats and things not checked

- **Dependencies.** xrt 2.0.0's dependencies are heavy: matplotlib, pyopencl, pyopengl, sphinx and freetype-py. All installed as wheels on Python 3.12, and headless tracing ran without an OpenCL device. A `--no-deps` install with only numpy and scipy might work for the sim container, but isn't tested.
- **The prototype geometry is the plan's placeholders.** It has no grating mono (the mono is an aperture) and no bender inputs.
- **Ray noise.** With 4000 rays, centroid statistical error is about 1.6% of the beam size. It doesn't change between updates as long as the source beam is cached.
- **The pods weren't touched.** Everything ran as local processes on isolated CA ports, with no live claude-pods trial yet.

## Next steps, if option 2 is chosen

1. Step A of the plan with a backend interface: `Layout`, then `backend.compute(values) -> OpticsResult`. The xrt backend builds the `BeamLine` from the TOML, and the linear backend is the oracle.
2. An optics IOC (caproto) that reads the layout's input PVs and serves the plan's per-node PVs and screen profiles, recomputing from the first changed element at most every 0.1 s.
3. A live claude-pods trial (lock, STAGE, `--dev`) with fs1 and the M1-pitch centring workflow, measuring the IOC's CPU during a pitch scan.
