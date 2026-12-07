"""Time xrt vs the linear model on the claude layout.

Run single-threaded for honest per-core numbers:
    OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1 \
        .venv-xrt/bin/python examples/xrt-optics/bench.py
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
import warnings
from pathlib import Path

warnings.filterwarnings("ignore")
sys.path.insert(0, str(Path(__file__).parent))

from claude_xrt import ClaudeXrt  # noqa: E402
from linear_ref import ClaudeLinear  # noqa: E402


def timeit(fn, reps):
    wall, cpu = [], []
    for _ in range(reps):
        t0, c0 = time.perf_counter(), time.process_time()
        fn()
        wall.append(time.perf_counter() - t0)
        cpu.append(time.process_time() - c0)
    return statistics.median(wall) * 1e3, statistics.median(cpu) * 1e3


def bench_geometric(nrays_list, reps):
    rows = []
    for n in nrays_list:
        bl = ClaudeXrt(nrays=n)
        bl.propagate()
        k = [0]

        def step(start, key):
            def f():
                k[0] += 1
                bl.set(**{key: 0.01 * (k[0] % 7)})
                bl.propagate(start)
            return f

        def screens_in():
            bl.set(fs1_in=True)
            bl.propagate("fs1")
            bl.set(fs1_in=False)

        r = dict(engine="xrt-geometric", nrays=n)
        r["full_ms"], r["full_cpu_ms"] = timeit(lambda: bl.propagate(), reps)
        r["from_m1_ms"], _ = timeit(step("m1", "m1_dpitch_mrad"), reps)
        r["from_m3_ms"], _ = timeit(step("m3", "m3_dpitch_mrad"), reps)
        lin = ClaudeLinear(nrays=n)
        r["linear_full_ms"], _ = timeit(lambda: lin.propagate(), reps)
        rows.append(r)
        print(json.dumps(r), flush=True)
    return rows


def bench_undulator(nrays_list):
    rows = []
    for n in nrays_list:
        t0 = time.perf_counter()
        bl = ClaudeXrt(nrays=n, source="undulator")
        t1 = time.perf_counter()
        bl.propagate()
        t2 = time.perf_counter()
        bl.propagate("fe_slits")
        t3 = time.perf_counter()
        r = dict(engine="xrt-undulator", nrays=n,
                 build_ms=(t1 - t0) * 1e3, full_ms=(t2 - t1) * 1e3,
                 from_fe_ms=(t3 - t2) * 1e3)
        rows.append(r)
        print(json.dumps(r), flush=True)
    return rows


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--nrays", type=int, nargs="*",
                    default=[1000, 4000, 10000, 30000, 100000])
    ap.add_argument("--reps", type=int, default=15)
    ap.add_argument("--undulator", type=int, nargs="*", default=[])
    ap.add_argument("--out")
    a = ap.parse_args()
    rows = bench_geometric(a.nrays, a.reps) if a.nrays else []
    rows += bench_undulator(a.undulator)
    if a.out:
        Path(a.out).write_text(json.dumps(rows, indent=1))
