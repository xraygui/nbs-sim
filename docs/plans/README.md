# nbs-sim plans for an independent implementer

Self-contained implementation plans for nbs-sim (github.com/xraygui/nbs-sim, branch `develop` at 2ef955f or later).

1. `sim-control-plan.md`: switchable sim effects (`SIMCTL:` PVs), a `sim_effects.toml` with presets, the `nbs-sim-ctl` CLI, the `nbs-sim-scenario` runner and a JSONL injection log. Branch `t/sim-control`.
2. `beam-positioning-plan.md`: linear-optics macro-particle beam tracking in the beam map IOC, slits, screens, an adsim (areaDetector simDetector) camera bridge, beam at the sample, and optics effects. Branch `t/beam-optics`.

Order: plan 1 first, or both in parallel. Beam positioning Steps A to D don't depend on plan 1. Its Step E needs plan 1's `Effect` API.

Both plans hold their own working rules:
- Isolated CA ports.
- No containers or live beamlines.
- No push without Jamie's OK.
- No `Claude-Session:` trailer.

Each plan ends with open items that need Jamie's answer: the caproto `no_macros` fork URL, push permission, and the live camera checks.

Online versions (kept in sync as of 2026-11-21):
- https://claude.ai/artifact/EUuNuo6AW6cuxh2mfpfRxf
- https://claude.ai/artifact/WrTnDLbJA3zygrULZTRUnu

3. `optics-next-steps.md` (2026-11-30): Steps E (optics effects), C (screens, cameras, slit at the intermediate focus) and F (mono dispersion), updated for the separate optics IOC, the ray bundle (Step D) and the two-stage claude-pods layout. Supersedes those parts of `beam-positioning-plan.md`.
