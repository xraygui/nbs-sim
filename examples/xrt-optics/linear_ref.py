"""The plan's linear macro-particle model on the same claude geometry.

Reference for claude_xrt.py: same settings object, same outputs (moments and
screen profiles), plain numpy. Units: s in m, x/y in mm, x'/y' in mrad.
"""
from __future__ import annotations

import math

import numpy as np

from claude_xrt import S, THETA1, THETA3, Moments, Result, Settings, \
    source_sigmas


class ClaudeLinear:
    def __init__(self, nrays=4000, bins=(64, 64), settings=None, seed=1):
        self.nrays = nrays
        self.bins = bins
        self.s = settings or Settings()
        self.unit = np.random.default_rng(seed).standard_normal((4, nrays))
        self.extent = dict(fs1=(-10, 10, -10, 10), fs_es=(-2, 2, -2, 2),
                           sample=(-2, 2, -2, 2))

    def set(self, **kw):
        for k, v in kw.items():
            setattr(self.s, k, v)
        return "source"

    def propagate(self, start="source") -> Result:
        st, res = self.s, Result()
        sx, sxp, sy, syp = source_sigmas(st.energy_ev)
        x, xp, y, yp = (self.unit * np.array([[sx], [sxp], [sy], [syp]]))
        w = np.ones(self.nrays)

        def drift(L):
            nonlocal x, y
            x = x + L * xp
            y = y + L * yp

        def observe(name, inserted):
            ws = w.sum()
            if ws > 0:
                cx, cy = np.average(x, weights=w), np.average(y, weights=w)
                m = Moments(cx, cy,
                            math.sqrt(np.average((x - cx) ** 2, weights=w)),
                            math.sqrt(np.average((y - cy) ** 2, weights=w)),
                            ws / self.nrays)
            else:
                m = Moments(*(float("nan"),) * 4, 0.0)
            res.moments[name] = m
            if inserted:
                e = self.extent[name]
                h, _, _ = np.histogram2d(y, x, bins=self.bins,
                                         range=[[e[2], e[3]], [e[0], e[1]]],
                                         weights=w)
                res.profiles[name] = (h / self.nrays).astype(np.float32)

        def mirror(theta, dpitch_mrad, half_len_mm, f_m=None):
            nonlocal x, xp, yp, w
            x, xp = -x, -xp + 2 * dpitch_mrad
            w = w * (np.abs(x) <= half_len_mm * math.sin(theta))
            if f_m:
                xp = xp - x / f_m
                yp_ = yp - y / f_m
                yp = yp_

        drift(S["fe_slits"])
        i, o, b, t = st.fe
        w = w * ((x >= i) & (x <= o) & (y >= b) & (y <= t))
        drift(S["m1"] - S["fe_slits"])
        mirror(THETA1, st.m1_dpitch_mrad, 250.0)
        drift(S["fs1"] - S["m1"])
        observe("fs1", st.fs1_in)
        if st.fs1_in:
            w = w * 0
        drift(S["mono"] - S["fs1"])
        w = w * ((np.abs(x) <= 15) & (np.abs(y) <= 5))
        drift(S["m3"] - S["mono"])
        f3 = 1 / (1 / S["m3"] + 1 / (S["sample"] - S["m3"]))
        mirror(THETA3, st.m3_dpitch_mrad, 150.0, f3)
        drift(S["fs_es"] - S["m3"])
        observe("fs_es", st.fs_es_in)
        if st.fs_es_in:
            w = w * 0
        drift(S["sample"] - S["fs_es"])
        observe("sample", True)
        return res
