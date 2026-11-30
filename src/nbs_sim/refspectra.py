"""
Synthetic reference spectra for the multimesh reference ladder.

The ladder (positions and materials from ucal's ``multimesh.py``) holds
elemental meshes in front of the sample. The sim's ``ref`` detector reads the
spectrum of whatever mesh the beam passes through. Each spectrum here is a
sum of edges: an erf step at the edge energy plus a Lorentzian white line a
little above it, on a 0.1 baseline. They are made up, not measured: only the
edge positions matter for energy calibration, and those are the values the
claude-pods knowledge base tells agents to calibrate against (C K 284.3 eV,
N K 399.4 eV on TiN, O K 530.3 eV on the oxidized CrFeCoNi mesh).

HOPG is not plain C K: it has a sharp pi* (285.4 eV) and a sharp sigma*
exciton (291.6 eV). Measured HOPG data can replace ``spectra/HOPG.csv``
(same two-column ``energy,yield`` format).

``nbs-sim-refspectra OUTDIR`` writes ``OUTDIR/references.csv`` (the ladder,
see ``nbs_sim.ladder``) and ``OUTDIR/spectra/<material>.csv``.
"""

from __future__ import annotations

import argparse
import csv
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from scipy.special import erf

BASELINE = 0.1
GRID = (150.0, 1000.0, 0.05)  # eV: first, last, step of the written spectra


@dataclass(frozen=True)
class Edge:
    """An erf step of ``step`` at ``energy`` (width ``width`` eV) plus a
    Lorentzian of height ``peak`` and half width ``gamma`` at ``energy +
    offset``."""

    energy: float
    step: float
    peak: float = 0.0
    width: float = 0.4
    offset: float = 1.5
    gamma: float = 0.75

    def __call__(self, e):
        y = self.step * 0.5 * (1.0 + erf((e - self.energy) / self.width))
        if self.peak:
            x = e - self.energy - self.offset
            y = y + self.peak * self.gamma**2 / (x**2 + self.gamma**2)
        return y


def _l23(l3, spin_orbit, step=1.0, peak=1.0):
    """An L3 edge and its L2 partner (half the step and white line)."""
    return [Edge(l3, step, peak, 0.4, 1.0, 0.6),
            Edge(l3 + spin_orbit, 0.5 * step, 0.5 * peak, 0.4, 1.0, 0.6)]


# Weak carbon contamination on the metal meshes
_C_CONTAMINATION = Edge(284.3, 0.05, 0.05)
_O_OXIDE = Edge(530.3, 1.0, 0.8, 0.5, 2.0, 1.5)

MATERIALS = {
    # Calibration edges keep their white line 3 eV above the step, so the
    # max slope stays put under the mono's ~1.5 eV broadening
    "C": [Edge(284.3, 1.0, 1.0, 0.4, 3.0, 0.75)],
    "HOPG": [Edge(284.3, 1.0, 3.0, 0.4, 1.1, 0.15),   # sharp pi* at 285.4
             Edge(291.6, 0.0, 2.0, 0.4, 0.0, 0.15)],  # sigma* exciton
    "CaF2": _l23(346.2, 3.5) + [Edge(690.0, 1.0, 0.5)],
    "TiN": [_C_CONTAMINATION, Edge(399.4, 1.0, 0.8, 0.4, 3.0, 0.75)] + _l23(455.8, 6.0),
    "V": [_C_CONTAMINATION] + _l23(512.1, 7.5),
    "Mn": [_C_CONTAMINATION] + _l23(638.7, 11.0),
    # Heavily oxidized (Jamie): a generic O K edge on top of the metal L edges
    "CrFeCoNi": [_C_CONTAMINATION, _O_OXIDE]
    + _l23(574.1, 9.0, 0.5, 0.5) + _l23(706.8, 13.0, 0.5, 0.5)
    + _l23(778.1, 15.0, 0.5, 0.5) + _l23(852.7, 17.3, 0.5, 0.5),
}

# (position id, name, lo, hi, kind): ucal multimesh.refsamples, in its order
LADDER = [
    ("0", "C", 16.0, 20.0, "mesh"),
    ("1", "HOPG", 26.2, 30.2, "mesh"),
    ("2", "CaF2", 36.1, 40.1, "mesh"),
    ("3", "TiN", 54.2, 58.2, "mesh"),
    ("4", "V", 73.0, 77.0, "mesh"),
    ("5", "Mn", 91.9, 95.9, "mesh"),
    ("6", "CrFeCoNi", 110.9, 114.9, "mesh"),
    ("7", "Blank", 131.5, 135.5, "blank"),
    ("8", "Photodiode", 149.0, 153.0, "photodiode"),
    ("9", "Phosphor", 4.0, 6.0, "phosphor"),
]
TRANSMISSION = {"mesh": 0.8, "blank": 1.0, "photodiode": 0.0, "phosphor": 0.0}
HOLE_WIDTH = 10.0  # mm across the ladder (a placeholder: no physical counterpart)


def spectrum(material, energy):
    """Yield of ``material`` at ``energy`` (eV, scalar or array)."""
    e = np.asarray(energy, dtype=float)
    return BASELINE + sum(edge(e) for edge in MATERIALS[material])


def write_reference_set(outdir):
    """Write the ladder table and one spectrum per mesh; return the table path."""
    outdir = Path(outdir)
    (outdir / "spectra").mkdir(parents=True, exist_ok=True)
    first, last, step = GRID
    e = np.round(np.arange(first, last + step / 2, step), 4)
    for name in MATERIALS:
        np.savetxt(outdir / "spectra" / f"{name}.csv",
                   np.column_stack([e, spectrum(name, e)]),
                   delimiter=",", fmt=["%.2f", "%.6f"],
                   header="energy,yield", comments="")
    table = outdir / "references.csv"
    with open(table, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["position_id", "name", "lo", "hi", "width", "kind",
                    "transmission", "spectrum"])
        for pid, name, lo, hi, kind in LADDER:
            spec = f"spectra/{name}.csv" if kind == "mesh" else ""
            w.writerow([pid, name, lo, hi, HOLE_WIDTH, kind, TRANSMISSION[kind], spec])
    return table


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Write synthetic multimesh reference spectra and the ladder table")
    parser.add_argument("outdir", help="Directory for references.csv and spectra/")
    args = parser.parse_args(argv)
    path = write_reference_set(args.outdir)
    print(f"Wrote {path}")


if __name__ == "__main__":
    main()
