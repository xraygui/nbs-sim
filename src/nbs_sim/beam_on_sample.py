"""
Where the beam's rays land on the sample bar.

The optics IOC publishes the ray bundle at the sample plane
(``NBS_OPTICS:<marker>:Rays``: x, x', y, y' in the local beam frame and a
weight per ray). ``BeamTarget`` traces each ray from that plane to the first
surface it meets: a sample's rectangle (raised by its thickness) or one of
the bar's faces or ends. The result is, per material, the fraction of the
beam that lands on it, plus where each sample's share lands, so the sample
current can be a mixture of spectra and the transmission past the bar is
the fraction that misses.

Coordinates follow ``SampleMap``: nbs-bl manipulator coordinates, where the
motor position (x, y, z) at r = 0 puts that point of the bar in the beam,
the beam lies along y, and r rotates about z. A ray is the line through
``m + o`` along ``d``, with ``m`` the motor position, ``o`` the ray's offset
and ``d`` its direction in manipulator axes; like ``SampleMap.locate``, the
bar sees it rotated by -r (and moved by any bar misalignment). The sample
plane of the optics layout is where ``o`` is measured, i.e. the beam focus
lies at the motor position along the beam.

Direction of travel: rays travel along **+y** in these coordinates. That is
the only choice consistent with ``SampleMap.locate`` (nbs-bl's convention):
a sample faces the beam when 0 < r - grazing < 180, and with points rotated
by -r a sample at r = grazing + 90 is met from the front only by rays
travelling +y. (Descriptions say "beam along -y"; read that as the axis.)

``beam_frame`` maps the beam frame's x (outboard) and y (up) onto
manipulator axes. The default ``{"x": "+x", "y": "-z"}`` suits claude-pods,
whose manipulator has +z down: with travel along +y, right-handed frames
give outboard = +x. The claude beamline has no physical counterpart, so
only consistency matters.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np

BAR = "bar"
_AXES = {"x": 0, "y": 1, "z": 2}
FAR = 1e3  # mm: rays are traced this far either side of the sample plane


def parse_beam_frame(spec):
    """``{"x": "-x", "y": "-z"}`` -> (index, sign) for beam x and beam y."""
    spec = spec or {"x": "+x", "y": "-z"}
    out = []
    for key in ("x", "y"):
        v = str(spec.get(key, "")).strip()
        sign = -1.0 if v.startswith("-") else 1.0
        axis = v.lstrip("+-")
        if axis not in ("x", "z"):
            raise ValueError(f"beam_frame {key} must be +/-x or +/-z, got {v!r}")
        out.append((_AXES[axis], sign))
    if out[0][0] == out[1][0]:
        raise ValueError("beam_frame x and y must map to different axes")
    return tuple(out)


def global_matrix(frame):
    """4x4 homogeneous matrix from ``frame``'s coordinates to global ones."""
    from nbs_bl.geometry.affine import Frame

    m = np.eye(4)
    f = frame
    while isinstance(f, Frame):
        m = f.A @ m
        f = f.parent
    return m


@dataclass
class Rays:
    """A ray bundle in the local beam frame at the sample plane."""

    x: np.ndarray
    xp: np.ndarray
    y: np.ndarray
    yp: np.ndarray
    w: np.ndarray
    seq: int = 0

    @classmethod
    def from_flat(cls, flat, count=None, seq=0):
        a = np.asarray(flat, dtype=float)
        n = len(a) // 5 if count is None else int(count)
        a = a[: 5 * n].reshape(n, 5).T
        return cls(a[0], a[1], a[2], a[3], a[4], seq)

    @classmethod
    def gaussian(cls, n=4000, sig_x=0.5, sig_y=0.5, cen_x=0.0, cen_y=0.0,
                 div_x=0.0, div_y=0.0, seed=1):
        """A test bundle."""
        rng = np.random.default_rng(seed)
        u = rng.standard_normal((4, n))
        return cls(cen_x + sig_x * u[0], div_x * u[1], cen_y + sig_y * u[2],
                   div_y * u[3], np.full(n, 1.0 / n))

    @property
    def total(self):
        return float(self.w.sum())


@dataclass
class Hits:
    """Where a ray bundle landed. ``fractions`` maps sample ids and ``BAR``
    to the fraction of the bundle's weight that lands there; the rest
    (``miss``) passes the bar. ``centroids`` gives each hit sample's
    weighted (sx, sy) from its centre, mm."""

    fractions: dict = field(default_factory=dict)
    centroids: dict = field(default_factory=dict)
    miss: float = 1.0

    @property
    def hit(self):
        return 1.0 - self.miss

    def dominant_sample(self):
        samples = {k: v for k, v in self.fractions.items() if k != BAR}
        if not samples:
            return None
        return max(samples, key=samples.get)


class BeamTarget:
    """The bar and its samples, as surfaces for rays.

    Parameters
    ----------
    holder : RectangularBar
        nbs-bl bar holder, attached to its manipulator frame.
    samples : dict
        ``SampleMap.samples``: per id ``frame``, ``half_width``,
        ``half_height``. Empty for a bare bar.
    misalignment_affine : tuple, optional
        ``(rot, attach, shift)`` from ``misalignment_affine``.
    beam_frame : dict, optional
        Beam x and y onto manipulator axes (default ``{"x": "+x", "y": "-z"}``).
    """

    def __init__(self, holder, samples=None, misalignment_affine=None,
                 beam_frame=None):
        self.bar_inv = np.linalg.inv(global_matrix(holder.bar_frame))
        # (a, b): half-extents along bar x and bar z; older nbs-bl bars
        # (0.3.x) are square with only ``width``
        half = getattr(holder, "half_extents", None)
        self.half = half if half is not None else (holder.width / 2.0,) * 2
        self.length = holder.length
        self.ids = []
        mats, halves = [], []
        for sid, s in (samples or {}).items():
            self.ids.append(sid)
            mats.append(np.linalg.inv(global_matrix(s["frame"])))
            halves.append((s["half_width"], s["half_height"]))
        self.sample_inv = np.array(mats) if mats else np.zeros((0, 4, 4))
        self.sample_half = np.array(halves) if halves else np.zeros((0, 2))
        self.mis = misalignment_affine
        self.frame = parse_beam_frame(beam_frame)

    @classmethod
    def from_sample_map(cls, sample_map, beam_frame=None):
        return cls(sample_map.holder, sample_map.samples,
                   sample_map.misalignment_affine, beam_frame)

    @classmethod
    def bare_bar(cls, width=24.5, length=215, attachment_point=(0, 0, 464),
                 misalignment=None, beam_frame=None):
        from nbs_bl.geometry.affine import Frame
        from nbs_bl.geometry.bars import Standard4SidedBar

        manip = Frame(origin=np.zeros(3))
        holder = Standard4SidedBar(width, length)
        holder.attach_manipulator(manip.make_child_frame(origin=attachment_point))
        mis = None
        if misalignment:
            from .devices.manipulator import misalignment_affine

            mis = misalignment_affine(misalignment, attachment_point[2])
        return cls(holder, None, mis, beam_frame)

    # ---- geometry -------------------------------------------------------
    def _rays_in_manip(self, rays, motor):
        """Points (n, 3) at the sample plane and directions (n, 3), in the
        ideal bar's manipulator coordinates."""
        x, y, z, r = motor
        n = len(rays.x)
        o = np.zeros((n, 3))
        d = np.zeros((n, 3))
        d[:, 1] = 1.0  # rays travel +y (see the module docstring)
        (ix, sx), (iy, sy) = self.frame
        o[:, ix] = sx * rays.x
        o[:, iy] = sy * rays.y
        d[:, ix] = sx * rays.xp * 1e-3
        d[:, iy] = sy * rays.yp * 1e-3
        p = o + np.array([x, y, z], dtype=float)
        phi = -math.radians(r)  # as SampleMap.locate: rotate_in_plane by -r
        c, s = math.cos(phi), math.sin(phi)
        rot = np.array([[c, -s, 0.0], [s, c, 0.0], [0.0, 0.0, 1.0]])
        p = p @ rot.T
        d = d @ rot.T
        if self.mis is not None:  # true bar -> ideal bar: rot.T (q - shift - attach)
            mrot, attach, shift = self.mis
            p = (p - shift - attach) @ mrot + attach
            d = d @ mrot
        return p, d

    def trace(self, rays, motor):
        """Per ray: the index of the surface hit first (-1 miss, 0 bar, k+1
        sample k), and the hit's (sx, sy) on its sample (NaN otherwise)."""
        p, d = self._rays_in_manip(rays, motor)
        n = len(p)
        # bar: slab test in bar coordinates
        bp = p @ self.bar_inv[:3, :3].T + self.bar_inv[:3, 3]
        bd = d @ self.bar_inv[:3, :3].T
        a, b = self.half
        lo = np.array([-a, 0.0, -b])
        hi = np.array([a, self.length, b])
        with np.errstate(divide="ignore", invalid="ignore"):
            t1 = (lo - bp) / bd
            t2 = (hi - bp) / bd
        tmin = np.where(np.isnan(t1), -np.inf, np.minimum(t1, t2))
        tmax = np.where(np.isnan(t1), np.inf, np.maximum(t1, t2))
        # a ray parallel to a slab is inside it only if its offset is
        par = bd == 0
        outside = par & ((bp < lo) | (bp > hi))
        tmin = np.where(par, -np.inf, tmin)
        tmax = np.where(par, np.inf, tmax)
        t_in = tmin.max(axis=1)
        t_out = tmax.min(axis=1)
        bar_hit = (t_in <= t_out) & ~outside.any(axis=1) & (np.abs(t_in) < FAR)
        best_t = np.where(bar_hit, t_in, np.inf)
        which = np.where(bar_hit, 0, -1)
        sxy = np.full((n, 2), np.nan)
        # samples: front side of the plane w = 0 in each sample frame
        for k in range(len(self.ids)):
            inv = self.sample_inv[k]
            sp = p @ inv[:3, :3].T + inv[:3, 3]
            sd = d @ inv[:3, :3].T
            with np.errstate(divide="ignore", invalid="ignore"):
                t = -sp[:, 2] / sd[:, 2]
            u = sp[:, 0] + t * sd[:, 0]
            v = sp[:, 1] + t * sd[:, 1]
            hw, hh = self.sample_half[k]
            ok = ((sd[:, 2] < 0) & (np.abs(u) <= hw) & (np.abs(v) <= hh)
                  & (np.abs(t) < FAR) & (t <= best_t + 1e-6))
            best_t = np.where(ok, t, best_t)
            which = np.where(ok, k + 1, which)
            sxy[ok] = np.column_stack([u[ok], v[ok]])
        sxy[which <= 0] = np.nan
        return which, sxy

    def hits(self, rays, motor):
        """Fractions of ``rays`` landing on each sample, the bar, or missing."""
        total = rays.total
        if total <= 0 or len(rays.w) == 0:
            return Hits()
        which, sxy = self.trace(rays, motor)
        w = rays.w
        res = Hits()
        bar_w = float(w[which == 0].sum())
        if bar_w > 0:
            res.fractions[BAR] = bar_w / total
        for k in np.unique(which[which > 0]):
            sel = which == k
            wk = w[sel]
            sid = self.ids[k - 1]
            res.fractions[sid] = float(wk.sum()) / total
            res.centroids[sid] = tuple(np.average(sxy[sel], axis=0, weights=wk))
        res.miss = float(w[which < 0].sum()) / total
        return res
