"""
The multimesh reference ladder as a target for the optics ray bundle.

The ladder is a flat plate across the beam, moved by one motor. Holes in the
plate hold the positions of ``references.csv`` (``nbs-sim-refspectra``):
meshes (part of the beam passes, and the mesh's drain current is the energy
reference), a blank hole, and two opaque positions, the photodiode and the
phosphor screen. Everywhere else the plate blocks the beam; off the plate
the beam passes.

Geometry. The plate travels along the beam frame's y (up). The motor reading
is the ladder coordinate in the beam: a ray at beam ``y`` lands at ``u =
motor + y`` along the ladder and at ``x`` across it. So moving the motor to
a position's centre ``(lo + hi) / 2`` (as ucal's ``MultiMesh`` does) centres
the beam on it. A ray is on a position if ``lo <= u <= hi`` and ``|x| <=
width / 2``. The ladder is thin and sits at the optics marker's plane, so
ray directions don't matter.
"""

from __future__ import annotations

import csv
from dataclasses import dataclass, field
from os.path import dirname, isabs, join

import numpy as np
from scipy.interpolate import UnivariateSpline

from .beam_on_sample import Rays
from .samples import gaussian_average

FRAME = "frame"


@dataclass
class LadderPosition:
    pid: str
    name: str
    lo: float
    hi: float
    width: float
    kind: str  # mesh, blank, photodiode, phosphor
    transmission: float
    spline: object = None  # UnivariateSpline of the mesh's yield, or None

    @property
    def centre(self):
        return 0.5 * (self.lo + self.hi)


@dataclass
class LadderHits:
    """Where the beam met the ladder. ``fractions`` maps position ids to the
    fraction of the bundle's weight on them (the frame is left out);
    ``transmission`` is the fraction that passes downstream; ``phosphor``
    holds the rays on the phosphor (x across, y along the ladder from the
    phosphor's centre, mm; weights as in the bundle), or None if none land
    there."""

    fractions: dict = field(default_factory=dict)
    transmission: float = 1.0
    phosphor: Rays | None = None

    def dominant(self):
        if not self.fractions:
            return None
        return max(self.fractions, key=self.fractions.get)


class Ladder:
    def __init__(self, positions, plate=(0.0, 160.0), plate_width=20.0):
        self.positions = list(positions)
        self.by_id = {p.pid: p for p in self.positions}
        self.plate = plate
        self.plate_width = plate_width

    @classmethod
    def from_csv(cls, path, **kwargs):
        """Positions from a ``references.csv``; spectra are read relative to it."""
        base = dirname(path)
        positions = []
        with open(path, newline="") as f:
            for row in csv.DictReader(f):
                row = {k.strip(): (v or "").strip() for k, v in row.items()}
                spline = None
                if row["spectrum"]:
                    spath = row["spectrum"]
                    if not isabs(spath):
                        spath = join(base, spath)
                    data = np.loadtxt(spath, delimiter=",", skiprows=1)
                    spline = UnivariateSpline(data[:, 0], data[:, 1], s=0, ext=3)
                positions.append(LadderPosition(
                    row["position_id"], row["name"], float(row["lo"]), float(row["hi"]),
                    float(row["width"]), row["kind"], float(row["transmission"]), spline))
        return cls(positions, **kwargs)

    def position_name(self, pid):
        return self.by_id[pid].name

    def hits(self, rays, motor):
        """Where ``rays`` (beam frame, at the ladder's plane) meet the ladder
        with the motor at ``motor``."""
        total = rays.total
        if total <= 0 or len(rays.w) == 0:
            return LadderHits()
        u = motor + rays.y
        x = rays.x
        w = rays.w
        on_plate = ((u >= self.plate[0]) & (u <= self.plate[1])
                    & (np.abs(x) <= self.plate_width / 2))
        passed = float(w[~on_plate].sum())
        claimed = np.zeros(len(w), dtype=bool)
        res = LadderHits()
        for p in self.positions:
            sel = (on_plate & ~claimed & (u >= p.lo) & (u <= p.hi)
                   & (np.abs(x) <= p.width / 2))
            if not sel.any():
                continue
            claimed |= sel
            wp = float(w[sel].sum())
            res.fractions[p.pid] = wp / total
            passed += p.transmission * wp
            if p.kind == "phosphor":
                # keep the bundle's weights (fractions of the source), so
                # upstream losses dim the phosphor camera
                res.phosphor = Rays(x[sel], rays.xp[sel], u[sel] - p.centre,
                                    rays.yp[sel], w[sel], rays.seq)
        res.transmission = passed / total
        return res

    def yield_(self, fractions, energy, fwhm):
        """Reference yield for a mixture of positions: meshes give their
        spectrum, the photodiode 1 (flat flux), everything else nothing."""
        value = 0.0
        for pid, frac in fractions.items():
            p = self.by_id.get(pid)
            if p is None:
                continue
            if p.kind == "mesh" and p.spline is not None:
                value += frac * gaussian_average(p.spline, energy, fwhm)
            elif p.kind == "photodiode":
                value += frac
        return value
