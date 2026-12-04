"""
The optics engine: live inputs in, beam moments, transmissions and screen
profiles out, from one of two backends.

- ``linear`` (default): macro-particles through linear transfer maps; numpy
  only. See ``linear.py``.
- ``xrt``: the same layout ray-traced by xrt (optional dependency). See
  ``xrt_backend.py``.

The engine traces geometry only. Shutters, screens and branch selection
stay the beam map's job: its status zeroes the flux downstream of anything
that blocks, and the engine's transmissions multiply into the map's flux.

Run ``python -m nbs_sim.optics.engine --layout L --map M`` for a table of
nominal moments.
"""

from __future__ import annotations

import argparse
import math
import time
from dataclasses import dataclass, field

import numpy as np

NAN = float("nan")
INF = math.inf


@dataclass(frozen=True)
class Moments:
    """Weighted beam moments in the local beam frame: mm and mrad. ``weight``
    is the surviving fraction of the source weight. NaN with no weight."""

    cen_x: float
    cen_y: float
    ang_x: float
    ang_y: float
    sig_x: float
    sig_y: float
    div_x: float
    div_y: float
    weight: float


EMPTY = Moments(NAN, NAN, NAN, NAN, NAN, NAN, NAN, NAN, 0.0)


@dataclass(frozen=True)
class Profile:
    """Intensity on a screen: ``data`` is (ny, nx), row 0 at ymin, summing to
    the fraction of the source weight inside ``extent`` (xmin, xmax, ymin,
    ymax in mm)."""

    data: np.ndarray
    extent: tuple
    inserted: bool


@dataclass
class OpticsResult:
    nodes: dict = field(default_factory=dict)  # node -> Moments
    transmission: dict = field(default_factory=dict)  # node -> float
    profiles: dict = field(default_factory=dict)  # screen name -> Profile
    elements: dict = field(default_factory=dict)  # element name -> Moments
    # element name -> (5, n) array of surviving rays: x, x', y, y' (mm, mrad,
    # local beam frame, in the element's plane) and weight (fraction of the
    # source weight), for elements with rays = true
    rays: dict = field(default_factory=dict)
    elapsed_ms: float = 0.0


# ---- input resolution ---------------------------------------------------


def source_sigmas(energy_ev, und_len_m, sigma_e):
    """Electron beam sizes combined with the undulator photon's
    sqrt(2 lambda L) / 4 pi and sqrt(lambda / 2 L): (sx mm, sxp mrad, sy mm,
    syp mrad)."""
    lam = 1.23984e-6 / max(energy_ev, 1e-3)
    sr = math.sqrt(2 * lam * und_len_m) / (4 * math.pi) * 1e3
    srp = math.sqrt(lam / (2 * und_len_m)) * 1e3
    sx, sxp, sy, syp = sigma_e
    return (math.hypot(sx, sr), math.hypot(sxp, srp),
            math.hypot(sy, sr), math.hypot(syp, srp))


DEFAULT_ENERGY_EV = 500.0

# Mirror misalignment (the optics IOC's <mirror>.misalign effects): offsets in
# the motor's units under reserved keys of the values dict. The mirror sits
# off by the offset, so the optics see ``reading - offset`` and the best
# reading is ``nominal + offset``.
MISALIGN_AXES = ("pitch", "translation", "roll")


def misalign_key(element, axis):
    """The values-dict key of a mirror axis's misalignment offset."""
    return f"@misalign:{element}:{axis}"


def _mirror_input(el, axis, values, fallback):
    inp = getattr(el, axis)
    x = _r(inp, values, fallback)
    key = misalign_key(el.name, axis)
    if inp is not None and key in values:
        x = x - inp.sign * inp.scale * float(values[key])
    return x


def resolve(layout, values):
    """Turn input PV values into plain numbers: the source state and one
    tuple per element. Equal tuples mean the element is unchanged."""
    src = layout.source
    energy = src.energy.read(values, DEFAULT_ENERGY_EV)
    if energy is None or not energy > 0:
        energy = DEFAULT_ENERGY_EV
    sstate = (energy,) + source_sigmas(energy, src.undulator_length_m, src.sigma_e)
    states = []
    for el in layout.elements:
        if el.type == "mirror":
            states.append((
                _mirror_input(el, "pitch", values, 0.0),
                _mirror_input(el, "translation", values, 0.0),
                _mirror_input(el, "roll", values, 0.0), _r(el.focal_x_m, values, INF),
                _r(el.focal_y_m, values, INF)))
        elif el.type == "slit":
            states.append((
                _r(el.top, values, INF), _r(el.bottom, values, -INF),
                _r(el.inboard, values, -INF), _r(el.outboard, values, INF)))
        elif el.type == "attenuator":
            states.append((min(max(_r(el.transmission, values, 1.0), 0.0), 1.0),))
        elif el.type == "screen":
            if el.inserted is None:
                states.append((True,))
            else:
                x = values.get(el.inserted.key)
                states.append((x is not None and el.inserted.holds(x),))
        else:
            states.append(())
    return sstate, states


def _r(inp, values, fallback):
    if inp is None:
        return fallback
    x = inp.read(values, fallback)
    return fallback if x is None else float(x)


# ---- shared numerics ----------------------------------------------------


def moments(x, xp, y, yp, w, total):
    ws = float(w.sum())
    if ws <= 0 or total <= 0:
        return EMPTY

    def mean_sd(v):
        m = float(np.dot(w, v) / ws)
        return m, math.sqrt(max(float(np.dot(w, (v - m) ** 2) / ws), 0.0))

    cx, sx = mean_sd(x)
    cy, sy = mean_sd(y)
    ax, dx = mean_sd(xp)
    ay, dy = mean_sd(yp)
    return Moments(cx, cy, ax, ay, sx, sy, dx, dy, ws / total)


def histogram(x, y, w, extent, bins, blur_mm, total):
    """Weighted (ny, nx) histogram, normalised by ``total``, with an
    optional Gaussian blur."""
    nx, ny = bins
    xmin, xmax, ymin, ymax = extent
    h, _, _ = np.histogram2d(y, x, bins=(ny, nx),
                             range=((ymin, ymax), (xmin, xmax)), weights=w)
    h = h / total if total > 0 else h
    if blur_mm > 0:
        h = _blur(h, blur_mm / ((xmax - xmin) / nx), blur_mm / ((ymax - ymin) / ny))
    return h.astype(np.float32)


def _blur(h, sx_bins, sy_bins):
    def kernel(s):
        r = max(1, int(math.ceil(3 * s)))
        k = np.exp(-0.5 * (np.arange(-r, r + 1) / s) ** 2)
        return k / k.sum()

    kx, ky = kernel(sx_bins), kernel(sy_bins)
    h = np.apply_along_axis(lambda row: np.convolve(row, kx, mode="same"), 1, h)
    return np.apply_along_axis(lambda col: np.convolve(col, ky, mode="same"), 0, h)


def collect(layout, per_element, total, bins_default):
    """Build an OpticsResult from per-element observations.

    ``per_element`` is a list, in element order, of tuples
    ``(w_in, x, xp, y, yp, w_out)``: the weight arriving at the element and
    the particles leaving it (positions in the element's plane, local beam
    frame).
    """
    res = OpticsResult()
    for el, (w_in, x, xp, y, yp, w) in zip(layout.elements, per_element):
        res.elements[el.name] = moments(x, xp, y, yp, w, total)
        if el.rays:
            alive = w > 0
            res.rays[el.name] = np.vstack(
                [x[alive], xp[alive], y[alive], yp[alive], w[alive] / total])
        if el.type == "screen":
            res.profiles[el.name] = histogram(
                x, y, w, el.extent_mm, el.bins or bins_default, el.blur_mm, total)
    for node, els in layout.by_node.items():
        idx = [layout.elements.index(e) for e in els]
        w_in = per_element[idx[0]][0]
        w_out = float(per_element[idx[-1]][5].sum())
        res.transmission[node] = (w_out / w_in) if w_in > 0 else 1.0
        res.nodes[node] = res.elements[els[-1].name]
    return res


# ---- engine -------------------------------------------------------------


def make_backend(layout):
    if layout.backend == "xrt":
        from .xrt_backend import XrtBackend

        return XrtBackend(layout)
    from .linear import LinearBackend

    return LinearBackend(layout)


class OpticsEngine:
    """Compute beam optics for a layout from live input values."""

    def __init__(self, layout, backend=None):
        self.layout = layout
        self.backend = backend or make_backend(layout)

    def input_pvs(self):
        return self.layout.input_pvs()

    def compute(self, values):
        t0 = time.perf_counter()
        sstate, states = resolve(self.layout, values)
        res = self.backend.compute(sstate, states)
        for el, st in zip(self.layout.elements, states):
            if el.type == "screen":
                p = res.profiles[el.name]
                res.profiles[el.name] = Profile(p, el.extent_mm, bool(st[0]))
        res.elapsed_ms = (time.perf_counter() - t0) * 1e3
        return res


def format_table(layout, res):
    lines = [f"{'node':14s} {'T':>6s} {'CenX':>8s} {'CenY':>8s} {'SigX':>7s} "
             f"{'SigY':>7s} {'DivX':>7s} {'DivY':>7s} {'weight':>7s}"]
    for node in layout.nodes():
        m, t = res.nodes[node], res.transmission[node]
        lines.append(
            f"{node:14s} {t:6.3f} {m.cen_x:+8.3f} {m.cen_y:+8.3f} {m.sig_x:7.3f} "
            f"{m.sig_y:7.3f} {m.div_x:7.4f} {m.div_y:7.4f} {m.weight:7.3f}")
    lines.append(f"({layout.backend}, {layout.n_particles} particles, "
                 f"{res.elapsed_ms:.1f} ms)")
    return "\n".join(lines)


def main(argv=None):
    from ..beam_map.mapfile import load_map
    from .layout import load_layout

    p = argparse.ArgumentParser(description="Print nominal beam optics")
    p.add_argument("--layout", required=True)
    p.add_argument("--map", required=True)
    p.add_argument("--backend", choices=("linear", "xrt"))
    a = p.parse_args(argv)
    layout = load_layout(a.layout, load_map(a.map))
    if a.backend:
        import dataclasses

        layout = dataclasses.replace(layout, backend=a.backend)
    engine = OpticsEngine(layout)
    print(format_table(layout, engine.compute({})))


if __name__ == "__main__":
    main()
