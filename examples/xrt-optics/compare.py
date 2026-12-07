"""Compare the linear model with xrt on the claude layout (same settings)."""
import sys
import warnings
from pathlib import Path

warnings.filterwarnings("ignore")
sys.path.insert(0, str(Path(__file__).parent))
from claude_xrt import ClaudeXrt  # noqa: E402
from linear_ref import ClaudeLinear  # noqa: E402

CASES = [
    ("nominal", {}),
    ("m1 +0.1 mrad", dict(m1_dpitch_mrad=0.1)),
    ("m1 +0.02 mrad", dict(m1_dpitch_mrad=0.02)),
    ("fe 1x1 mm", dict(fe=(-0.5, 0.5, -0.5, 0.5))),
    ("fe 1x1 mm, centre +0.5", dict(fe=(0.0, 1.0, -0.5, 0.5))),
    ("m3 +0.05 mrad", dict(m3_dpitch_mrad=0.05)),
]
N = 40000
print(f"{'case':24s} {'el':7s} {'cx xrt/lin':>16s} {'sx xrt/lin':>14s} "
      f"{'sy xrt/lin':>14s} {'T xrt/lin':>12s}")
for name, kw in CASES:
    x, lin = ClaudeXrt(nrays=N), ClaudeLinear(nrays=N)
    x.set(**kw)
    lin.set(**kw)
    rx, rl = x.propagate(), lin.propagate()
    for el in ("fs1", "sample"):
        a, b = rx.moments[el], rl.moments[el]
        print(f"{name:24s} {el:7s} {a.cen_x:+7.3f}/{b.cen_x:+7.3f} "
              f"{a.sig_x:6.3f}/{b.sig_x:6.3f} {a.sig_y:6.3f}/{b.sig_y:6.3f} "
              f"{a.weight:5.3f}/{b.weight:5.3f}")
