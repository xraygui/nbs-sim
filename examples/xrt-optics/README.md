# xrt optics prototype (claude beamline)

Feasibility prototype for `docs/xrt-optics-feasibility.md`. The real implementation is `nbs_sim.optics` (`docs/beam-optics.md`). The files are not part of the `nbs_sim` package, and xrt is not a dependency.

- `claude_xrt.py`: the plan's appendix A.7 claude layout in xrt 2.0, with incremental re-tracing (`propagate(start=element)`).
- `linear_ref.py`: the plan's linear macro-particle model on the same geometry, as a reference.
- `bench.py`: timings. `compare.py`: linear vs xrt moments.
- `serve_dynamic.py`: the layout served by xrt's own `DynamicBeamline` softIOC.
- `results/`: grettir numbers from 2026-11-27.

```bash
uv venv -p 3.12 .venv-xrt && uv pip install -p .venv-xrt/bin/python xrt softioc
OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 .venv-xrt/bin/python examples/xrt-optics/bench.py
.venv-xrt/bin/python examples/xrt-optics/bench.py --nrays --undulator 1000 4000
.venv-xrt/bin/python examples/xrt-optics/compare.py
# isolated CA ports only; never the pods' 5064
EPICS_CA_SERVER_PORT=28064 EPICS_CA_REPEATER_PORT=28065 \
    .venv-xrt/bin/python examples/xrt-optics/serve_dynamic.py --seconds 60
```
