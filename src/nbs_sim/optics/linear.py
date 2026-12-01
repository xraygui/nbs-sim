"""
Linear macro-particle backend: (x, x', y, y') per particle, mm and mrad,
through drifts, flat-mirror maps, thin lenses, hard apertures and uniform
attenuators.

Frame and signs (docs/beam-optics.md, "Conventions"): z downstream, y up, x
outboard. A mirror deflects in ``plane`` toward ``side`` (+1: toward +u) by
2 theta, and the outgoing frame is the incoming one rotated with the beam.
In that frame a mirror acts on its plane's coordinate u as

- image inversion: u -> -u, u' -> -u'
- pitch (mrad, + = larger grazing angle): u' += side * 2 * dpitch
- translation d (mm, + = toward the beam): u += side * 2 * d * cos(theta)
- roll rho (mrad, + = right-handed about the downstream beam axis):
  v' += side * 2 * rho * sin(theta) for plane x, minus that for plane y
- focusing: u' -= (u - side * d) / f_u, v' -= v / f_v (f in m)
- length L: lost unless |u_in - side * d| <= (L/2) sin(theta); width W:
  lost unless |v| <= W/2.

These maps are tested against xrt's exact ray tracing (tests/optics).
"""

from __future__ import annotations

import math

import numpy as np

from .engine import collect


class LinearBackend:
    def __init__(self, layout):
        self.layout = layout
        n = layout.n_particles
        half = (n + 1) // 2
        rng = np.random.default_rng(layout.seed)
        u = rng.standard_normal((4, half))
        # antithetic pairs: means are exactly zero
        self.unit = np.concatenate([u, -u], axis=1)[:, :n]
        self.n = self.unit.shape[1]

    def compute(self, sstate, states):
        _, sx, sxp, sy, syp = sstate
        x, xp, y, yp = self.unit * np.array([[sx], [sxp], [sy], [syp]])
        w = np.ones(self.n)
        s_prev = self.layout.source.s
        obs = []
        for el, st in zip(self.layout.elements, states):
            L = el.s - s_prev
            x = x + L * xp
            y = y + L * yp
            s_prev = el.s
            w_in = float(w.sum())
            if el.type == "mirror":
                x, xp, y, yp, w = _mirror(el, st, x, xp, y, yp, w)
            elif el.type == "slit":
                top, bottom, inboard, outboard = st
                w = w * ((y <= top) & (y >= bottom) & (x >= inboard) & (x <= outboard))
            elif el.type == "attenuator":
                w = w * st[0]
            elif el.type == "aperture":
                hx, hy = el.half_x_mm, el.half_y_mm
                if el.shape == "rect":
                    w = w * ((np.abs(x) <= hx) & (np.abs(y) <= hy))
                else:
                    w = w * ((x / hx) ** 2 + (y / hy) ** 2 <= 1)
            obs.append((w_in, x, xp, y, yp, w))
        return collect(self.layout, obs, float(self.n), self.layout.profile_bins)


def _mirror(el, st, x, xp, y, yp, w):
    dpitch, d, rho, fx, fy = st
    th = el.theta_mrad * 1e-3
    sd = el.side
    if el.plane == "x":
        u, up, v, vp, fu, fv = x, xp, y, yp, fx, fy
    else:
        u, up, v, vp, fu, fv = y, yp, x, xp, fy, fx
    keep = (np.abs(u - sd * d) <= 0.5 * el.length_mm * math.sin(th)) & (
        np.abs(v) <= 0.5 * el.width_mm)
    w = w * keep
    u, up = -u, -up
    up = up + sd * 2 * dpitch
    u = u + sd * 2 * d * math.cos(th)
    roll_sign = sd if el.plane == "x" else -sd
    vp = vp + roll_sign * 2 * rho * math.sin(th)
    if math.isfinite(fu):
        up = up - (u - sd * d) / fu
    if math.isfinite(fv):
        vp = vp - v / fv
    if el.plane == "x":
        return u, up, v, vp, w
    return v, vp, u, up, w
