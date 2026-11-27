"""The fictional claude beamline (beam-positioning-plan.md, appendix A.7) in xrt.

Feasibility prototype, not wired to EPICS. Geometry follows the plan's
placeholders: source at s=0, FE slits 20 m, M1 (flat, horizontal, 26 mrad)
25 m, fs1 screen 30 m, mono aperture 35 m, M3 (toroid, horizontal, 26 mrad,
focus at the sample) 45 m, fs_es screen 49.5 m, sample 50 m.

xrt frame: y along the beam, x horizontal, z up, lengths in mm, angles in rad.
Both mirrors deflect toward +x (positionRoll = pi/2).

The beamline caches each element's output beam, so a change re-traces only
from the changed element downstream (as xrt's own DynamicBeamline does).
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np

import xrt.backends.raycing as raycing
import xrt.backends.raycing.apertures as ra
import xrt.backends.raycing.oes as roe
import xrt.backends.raycing.screens as rsc
import xrt.backends.raycing.sources as rs

THETA1 = 0.026  # M1 grazing angle, rad
THETA3 = 0.026  # M3 grazing angle, rad
S = dict(fe_slits=20.0, m1=25.0, fs1=30.0, mono=35.0, m3=45.0, fs_es=49.5,
         sample=50.0)  # m along the beam


def source_sigmas(energy_ev: float, und_len_m: float = 2.0,
                  sig_e=(0.10, 0.020, 0.010, 0.005)):
    """Plan's source model: electron beam (+) photon, in mm and mrad."""
    lam = 1.23984e-6 / energy_ev
    sr = math.sqrt(2 * lam * und_len_m) / (4 * math.pi) * 1e3
    srp = math.sqrt(lam / (2 * und_len_m)) * 1e3
    sx, sxp, sy, syp = sig_e
    return (math.hypot(sx, sr), math.hypot(sxp, srp),
            math.hypot(sy, sr), math.hypot(syp, srp))


def _dir(alpha):
    """Unit beam direction after a total horizontal deflection alpha."""
    return np.array([math.sin(alpha), math.cos(alpha), 0.0])


def _xvec(alpha):
    """Transverse horizontal unit vector (beam-frame +x) for direction alpha."""
    return np.array([math.cos(alpha), -math.sin(alpha), 0.0])


@dataclass
class Settings:
    energy_ev: float = 500.0
    # slit blade edges in beam-frame mm (inboard, outboard, bottom, top)
    fe: tuple = (-5.0, 5.0, -5.0, 5.0)
    m1_dpitch_mrad: float = 0.0
    m3_dpitch_mrad: float = 0.0
    fs1_in: bool = False
    fs_es_in: bool = False


@dataclass
class Moments:
    cen_x: float
    cen_y: float
    sig_x: float
    sig_y: float
    weight: float


@dataclass
class Result:
    moments: dict = field(default_factory=dict)
    profiles: dict = field(default_factory=dict)


class ClaudeXrt:
    ORDER = ["source", "fe_slits", "m1", "fs1", "mono", "m3", "fs_es",
             "sample"]

    def __init__(self, nrays=4000, source="geometric", bins=(64, 64),
                 settings: Settings | None = None):
        self.nrays = nrays
        self.bins = bins
        self.s = settings or Settings()
        self.source_kind = source
        self._beams: dict[str, object] = {}  # element -> outgoing global beam
        self._build()

    # ---- construction -------------------------------------------------
    def _build(self):
        bl = self.bl = raycing.BeamLine()
        e = self.s.energy_ev
        if self.source_kind == "geometric":
            sx, sxp, sy, syp = source_sigmas(e)
            self.src = rs.GeometricSource(
                bl, "source", (0, 0, 0), nrays=self.nrays,
                dx=sx, dz=sy, dxprime=sxp * 1e-3, dzprime=syp * 1e-3,
                distE="lines", energies=(e,), polarization="horizontal")
        elif self.source_kind == "undulator":
            # NSLS-II-like electron beam; K tuned to put 1st harmonic near e
            self.src = rs.Undulator(
                bl, "source", (0, 0, 0), nrays=self.nrays,
                eE=3.0, eI=0.5, eEspread=0.0009,
                eEpsilonX=0.9, eEpsilonZ=0.008, betaX=1.8, betaZ=1.2,
                period=58.0, n=34, K=2.0,
                eMin=e - 5, eMax=e + 5,
                xPrimeMax=0.08, zPrimeMax=0.08)
        else:
            raise ValueError(self.source_kind)

        a0, a1 = 0.0, 2 * THETA1
        a3 = 2 * THETA1 + 2 * THETA3

        def at(s_m, alpha, origin, s0):
            return origin + _dir(alpha) * (s_m - s0) * 1e3

        o = np.zeros(3)
        self.c = {}
        self.c["fe_slits"] = at(S["fe_slits"], a0, o, 0)
        self.c["m1"] = at(S["m1"], a0, o, 0)
        self.c["fs1"] = at(S["fs1"], a1, self.c["m1"], S["m1"])
        self.c["mono"] = at(S["mono"], a1, self.c["m1"], S["m1"])
        self.c["m3"] = at(S["m3"], a1, self.c["m1"], S["m1"])
        self.c["fs_es"] = at(S["fs_es"], a3, self.c["m3"], S["m3"])
        self.c["sample"] = at(S["sample"], a3, self.c["m3"], S["m3"])
        self.alpha = dict(fe_slits=a0, m1=a0, fs1=a1, mono=a1, m3=a1,
                          fs_es=a3, sample=a3)

        def xz(name):
            return dict(x=list(_xvec(self.alpha[name])), z=[0, 0, 1])

        self.fe_slits = self.fe = ra.RectangularAperture(
            bl, "fe_slits", self.c["fe_slits"],
            kind=["left", "right", "bottom", "top"],
            opening=list(self.s.fe), **xz("fe_slits"))
        self.m1 = roe.OE(bl, "m1", self.c["m1"], pitch=THETA1,
                         positionRoll=math.pi / 2,
                         limPhysX=[-20, 20], limPhysY=[-250, 250])
        self.fs1 = rsc.Screen(bl, "fs1", self.c["fs1"], **xz("fs1"))
        self.mono = ra.RectangularAperture(
            bl, "mono", self.c["mono"],
            kind=["left", "right", "bottom", "top"],
            opening=[-15, 15, -5, 5], **xz("mono"))
        p, q = S["m3"] * 1e3, (S["sample"] - S["m3"]) * 1e3
        R = 2 * p * q / ((p + q) * math.sin(THETA3))
        r = 2 * p * q * math.sin(THETA3) / (p + q)
        # M3 surface makes angle (2*THETA1 + THETA3) with global y
        self.m3 = roe.ToroidMirror(
            bl, "m3", self.c["m3"], pitch=2 * THETA1 + THETA3,
            positionRoll=math.pi / 2, R=R, r=r,
            limPhysX=[-15, 15], limPhysY=[-150, 150])
        self.fs_es = rsc.Screen(bl, "fs_es", self.c["fs_es"], **xz("fs_es"))
        self.sample = rsc.Screen(bl, "sample", self.c["sample"],
                                 **xz("sample"))
        self.extent = dict(fs1=(-10, 10, -10, 10), fs_es=(-2, 2, -2, 2),
                           sample=(-2, 2, -2, 2))
        self._apply_settings()

    def _apply_settings(self):
        st = self.s
        self.fe.opening = list(st.fe)
        self.m1.pitch = THETA1 + st.m1_dpitch_mrad * 1e-3
        self.m3.pitch = 2 * THETA1 + THETA3 + st.m3_dpitch_mrad * 1e-3

    # ---- changes ------------------------------------------------------
    def set(self, **kw):
        """Change settings; return the first element that needs re-tracing."""
        first = None
        touched = {"energy_ev": "source", "fe": "fe_slits",
                   "m1_dpitch_mrad": "m1", "m3_dpitch_mrad": "m3",
                   "fs1_in": "fs1", "fs_es_in": "fs_es"}
        for k, v in kw.items():
            setattr(self.s, k, v)
            el = touched[k]
            if first is None or self.ORDER.index(el) < self.ORDER.index(first):
                first = el
        if "energy_ev" in kw and self.source_kind == "geometric":
            sx, sxp, sy, syp = source_sigmas(self.s.energy_ev)
            self.src.dx, self.src.dz = sx, sy
            self.src.dxprime, self.src.dzprime = sxp * 1e-3, syp * 1e-3
            self.src.energies = (self.s.energy_ev,)
        self._apply_settings()
        return first

    # ---- propagation --------------------------------------------------
    def propagate(self, start: str = "source") -> Result:
        res = Result()
        i0 = self.ORDER.index(start)
        b = self._beams.get(self.ORDER[i0 - 1]) if i0 > 0 else None
        for name in self.ORDER[i0:]:
            if name == "source":
                b = self.src.shine()
            elif name in ("fe_slits", "mono"):
                # apertures mark lost rays in place: copy so cached
                # upstream beams stay valid for incremental re-tracing
                b = rs.Beam(copyFrom=b)
                getattr(self, name).propagate(b)
            elif name in ("m1", "m3"):
                b, _ = getattr(self, name).reflect(b)
            else:  # screen
                local = getattr(self, name).expose(b)
                inserted = {"fs1": self.s.fs1_in,
                            "fs_es": self.s.fs_es_in}.get(name, True)
                self._observe(res, name, local, inserted)
                if inserted and name != "sample":
                    # screen blocks downstream; keep b so later screens
                    # report zero weight
                    b = _blocked(b)
            self._beams[name] = b
        return res

    def _observe(self, res, name, local, inserted):
        good = (local.state == 1) | (local.state == 2)
        w = local.Jss + local.Jpp
        wsum = float(w[good].sum())
        if wsum > 0:
            x, z, ww = local.x[good], local.z[good], w[good]
            cx = float(np.average(x, weights=ww))
            cz = float(np.average(z, weights=ww))
            sx = float(np.sqrt(np.average((x - cx) ** 2, weights=ww)))
            sz = float(np.sqrt(np.average((z - cz) ** 2, weights=ww)))
        else:
            cx = cz = sx = sz = float("nan")
        res.moments[name] = Moments(cx, cz, sx, sz, wsum / self.nrays)
        if inserted:
            ext = self.extent[name]
            h, _, _ = np.histogram2d(
                local.z[good], local.x[good], bins=self.bins,
                range=[[ext[2], ext[3]], [ext[0], ext[1]]], weights=w[good])
            res.profiles[name] = (h / self.nrays).astype(np.float32)


def _blocked(beam):
    import copy
    b = copy.copy(beam)
    b.state = np.full_like(beam.state, 3)  # 3 = lost (absorbed)
    return b
