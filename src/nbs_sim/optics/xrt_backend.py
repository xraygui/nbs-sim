"""
xrt backend: the layout ray-traced by xrt (optional dependency, ``pip
install xrt``). xrt is used as a library only; its own EPICS server is not.

Geometry. Each beam segment (source to the first mirror, mirror to mirror,
last mirror onward) has its own straight frame: nominal beam along xrt's +y,
xrt x = beam-frame x (outboard), xrt z = beam-frame y (up), lengths in mm.
After each mirror the traced rays are rotated into the next segment's frame,
which is the incoming one rotated with the beam (as in the linear model), so
mirrors in either plane and on either side need no global yaw bookkeeping.

xrt traces the source (``GeometricSource`` sized as the linear model's) and
the mirrors (``OE``, or ``ToroidMirror`` when a focal length is set; no
material, so reflectivity 1). Slits, apertures, screens and markers are exact
plane crossings of straight rays, done here. An attenuator is a crossing too;
its transmission is a uniform factor carried with the rays (not a mask), so a
change re-traces only from it.

Each element's outgoing rays are cached. A call re-traces from the first
element whose resolved inputs changed (from the source if the energy did).
"""

from __future__ import annotations

import math

import numpy as np

from .engine import collect

BIG = 1e12  # mm: "flat" radius


def _rotation(plane, side, theta):
    """Rotation taking segment coordinates into the frame after a mirror
    that deflects by 2 theta in ``plane`` toward ``side``."""
    phi = side * 2 * theta
    c, s = math.cos(phi), math.sin(phi)
    if plane == "x":  # about xrt z
        return np.array([[c, -s, 0.0], [s, c, 0.0], [0.0, 0.0, 1.0]])
    # about xrt x; the beam turns toward side * z
    return np.array([[1.0, 0.0, 0.0], [0.0, c, s], [0.0, -s, c]])


def _out_direction(plane, side, theta):
    phi = side * 2 * theta
    if plane == "x":
        return np.array([math.sin(phi), math.cos(phi), 0.0])
    return np.array([0.0, math.cos(phi), math.sin(phi)])


class XrtBackend:
    def __init__(self, layout):
        import xrt.backends.raycing as raycing
        import xrt.backends.raycing.oes as roe
        import xrt.backends.raycing.sources as rs

        self.rs = rs
        self.layout = layout
        self.n = layout.n_particles
        self.bl = raycing.BeamLine()
        self.src = rs.GeometricSource(
            self.bl, "source", (0, 0, 0), nrays=self.n, distE="lines",
            energies=(500.0,), polarization="horizontal")
        self.y_local, self.oes, self.rot, self.normal = [], {}, {}, {}
        seg_s = layout.source.s
        for el in layout.elements:
            yl = (el.s - seg_s) * 1e3
            self.y_local.append(yl)
            if el.type != "mirror":
                continue
            th = el.theta_mrad * 1e-3
            if el.plane == "x":
                proll = math.pi / 2 if el.side == 1 else -math.pi / 2
            else:
                proll = 0.0 if el.side == 1 else math.pi
            kw = dict(pitch=th, positionRoll=proll,
                      limPhysX=[-el.width_mm / 2, el.width_mm / 2],
                      limPhysY=[-el.length_mm / 2, el.length_mm / 2])
            if el.focal_x_m is not None or el.focal_y_m is not None:
                oe = roe.ToroidMirror(self.bl, el.name, [0, yl, 0], R=BIG, r=BIG, **kw)
            else:
                oe = roe.OE(self.bl, el.name, [0, yl, 0], **kw)
            self.oes[el.name] = oe
            self.rot[el.name] = _rotation(el.plane, el.side, th)
            d_out = _out_direction(el.plane, el.side, th)
            nrm = d_out - np.array([0.0, 1.0, 0.0])
            self.normal[el.name] = nrm / np.linalg.norm(nrm)
            seg_s = el.s
        self._sstate = None
        self._states = [None] * len(layout.elements)
        self._rays = [None] * len(layout.elements)  # (pos, dir, alive, factor) after el
        self._obs = [None] * len(layout.elements)
        self._source = None

    # ---- source ---------------------------------------------------------
    def _shine(self, sstate):
        energy, sx, sxp, sy, syp = sstate
        src = self.src
        src.dx, src.dz = sx, sy
        src.dxprime, src.dzprime = sxp * 1e-3, syp * 1e-3
        src.energies = (energy,)
        saved = np.random.get_state()
        np.random.seed(self.layout.seed)
        try:
            beam = src.shine()
        finally:
            np.random.set_state(saved)
        self._template = beam
        self._w0 = np.asarray(beam.Jss + beam.Jpp, dtype=float)
        self._total = float(self._w0.sum())
        pos = np.vstack([beam.x, beam.y, beam.z]).astype(float)
        drc = np.vstack([beam.a, beam.b, beam.c]).astype(float)
        self._source = (pos, drc, np.ones(self.n, dtype=bool), 1.0)

    # ---- tracing --------------------------------------------------------
    def compute(self, sstate, states):
        first = None
        if sstate != self._sstate or self._source is None:
            self._shine(sstate)
            first = 0
        else:
            for i, st in enumerate(states):
                if st != self._states[i] or self._rays[i] is None:
                    first = i
                    break
        if first is not None:
            rays = self._source if first == 0 else self._rays[first - 1]
            for i in range(first, len(states)):
                rays = self._trace(i, states[i], rays)
                self._rays[i] = rays
        self._sstate, self._states = sstate, list(states)
        return collect(self.layout, self._obs, self._total,
                       self.layout.profile_bins)

    def _trace(self, i, st, rays):
        el = self.layout.elements[i]
        pos, drc, alive, factor = rays
        w_in = factor * float(self._w0[alive].sum())
        if el.type == "mirror":
            pos, drc, alive = self._reflect(el, st, pos, drc, alive)
            plane_y = 0.0  # the mirror centre in the new segment frame
        else:
            plane_y = self.y_local[i]
            t = (plane_y - pos[1]) / drc[1]
            pos = pos + drc * t
            x, y = pos[0], pos[2]
            if el.type == "slit":
                top, bottom, inboard, outboard = st
                alive = alive & (y <= top) & (y >= bottom) & (x >= inboard) & (x <= outboard)
            elif el.type == "aperture":
                hx, hy = el.half_x_mm, el.half_y_mm
                if el.shape == "rect":
                    alive = alive & (np.abs(x) <= hx) & (np.abs(y) <= hy)
                else:
                    alive = alive & ((x / hx) ** 2 + (y / hy) ** 2 <= 1)
            elif el.type == "attenuator":
                factor = factor * st[0]
        t = (plane_y - pos[1]) / drc[1]
        xp = pos[0] + drc[0] * t
        yp = pos[2] + drc[2] * t
        w = np.where(alive, self._w0 * factor, 0.0)
        self._obs[i] = (w_in, xp, drc[0] / drc[1] * 1e3, yp, drc[2] / drc[1] * 1e3, w)
        return pos, drc, alive, factor

    def _reflect(self, el, st, pos, drc, alive):
        dpitch, d, rho, fx, fy = st
        th = el.theta_mrad * 1e-3
        oe = self.oes[el.name]
        yl = self.y_local[self.layout.elements.index(el)]
        oe.pitch = th + dpitch * 1e-3
        # xrt's frame (x, beam, up) swaps two beam-frame axes, so its roll
        # is left-handed about the beam: negate for our right-handed roll.
        oe.roll = -rho * 1e-3
        centre = np.array([0.0, yl, 0.0]) + d * self.normal[el.name]
        oe.center = list(centre)
        if hasattr(oe, "R"):
            f_mer, f_sag = (fx, fy) if el.plane == "x" else (fy, fx)
            oe.R = 2e3 * f_mer / math.sin(th) if math.isfinite(f_mer) else BIG
            oe.r = 2e3 * f_sag * math.sin(th) if math.isfinite(f_sag) else BIG
        beam = self.rs.Beam(copyFrom=self._template)
        beam.x, beam.y, beam.z = pos[0].copy(), pos[1].copy(), pos[2].copy()
        beam.a, beam.b, beam.c = drc[0].copy(), drc[1].copy(), drc[2].copy()
        beam.state = np.where(alive, 1, 3).astype(beam.state.dtype)
        gb, _ = oe.reflect(beam)
        alive = alive & ((gb.state == 1) | (gb.state == 2))
        R = self.rot[el.name]
        origin = np.array([[0.0], [yl], [0.0]])
        pos = R @ (np.vstack([gb.x, gb.y, gb.z]) - origin)
        drc = R @ np.vstack([gb.a, gb.b, gb.c])
        return pos, drc, alive
