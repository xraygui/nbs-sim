"""
Parse and validate a beam optics layout (``beam_optics.sim.toml``).

The layout adds geometry to the nodes of a beam map. It names no topology of
its own: each element belongs to a map node, and the map keeps the tree.

::

    [optics]
    version = 1
    backend = "linear"          # or "xrt" (needs the optional xrt package)
    n_particles = 4000
    seed = 1
    update_period_s = 0.1
    profile_bins = [64, 64]     # [nx, ny]
    worker = "auto"             # "auto", "inline" or "process"
    prefix = "NBS_OPTICS:"      # PV prefix of nbs-optics-ioc

    [source]
    node = "front_end"
    s = 0.0
    undulator_length_m = 2.0
    energy = { pv = "XF:07ID1-OP{Mono:PGM1-Ax::ENERGY_MON", default = 500 }
    sigma_e = { x_mm = 0.10, xp_mrad = 0.020, y_mm = 0.010, yp_mrad = 0.005 }

    [[element]]
    name = "m1"
    node = "m1"
    type = "mirror"             # mirror, slit, aperture, attenuator, screen, marker
    s = 25.0
    plane = "x"
    theta_mrad = 26.0
    pitch = { pv = "XF:07IDA-OP{Mir:M1-Ax:P}Mtr_MON", nominal = 0.0 }

A live input is ``{ pv, scale, sign, nominal, default }`` or a fixed
``{ value }`` (a bare number is short for it). Its value is
``sign * scale * (raw - nominal)``; ``default`` is used while the PV is
disconnected or unknown.

Units: ``s`` in m along the nominal beam, transverse positions in mm, angles
in mrad, energy in eV. See docs/beam-optics.md for the frame conventions.
"""

from __future__ import annotations

import math
import os
from dataclasses import dataclass, field

try:
    import tomllib
except ModuleNotFoundError:  # pragma: no cover
    import tomli as tomllib

from ..beam_map.mapfile import Condition, MapError, parse_condition

BACKENDS = ("linear", "xrt")
WORKERS = ("auto", "inline", "process")
TYPES = ("mirror", "slit", "aperture", "attenuator", "screen", "marker")

_OPTICS_KEYS = {"version", "backend", "n_particles", "seed", "update_period_s",
                "profile_bins", "worker", "prefix"}
_SOURCE_KEYS = {"node", "s", "undulator_length_m", "energy", "sigma_e",
                "bandwidth_rel"}
_SIGMA_KEYS = {"x_mm", "xp_mrad", "y_mm", "yp_mrad"}
_INPUT_KEYS = {"pv", "value", "scale", "sign", "nominal", "default", "units"}
_COMMON = {"name", "node", "type", "s", "desc"}
_TYPE_KEYS = {
    "mirror": {"plane", "side", "theta_mrad", "length_mm", "width_mm",
               "pitch", "translation", "roll", "focal_x_m", "focal_y_m",
               "misalign_cap"},
    "slit": {"top", "bottom", "inboard", "outboard"},
    "aperture": {"shape", "half_x_mm", "half_y_mm"},
    "attenuator": {"transmission"},
    "screen": {"inserted", "extent_mm", "bins", "blur_mm", "rays"},
    "marker": {"rays"},
}


class LayoutError(MapError):
    """The optics layout is not valid."""


@dataclass(frozen=True)
class LiveInput:
    """A layout input: ``sign * scale * (raw - nominal)`` from a PV, or a
    fixed ``value``. ``default`` stands in while the PV is unknown."""

    pv: str | None = None
    value: float | None = None
    scale: float = 1.0
    sign: float = 1.0
    nominal: float = 0.0
    default: float | None = None

    def read(self, values, fallback=None):
        if self.pv is None:
            return self.value
        x = values.get(self.pv)
        if x is None or x != x:
            return self.default if self.default is not None else fallback
        return self.sign * self.scale * (x - self.nominal)


@dataclass(frozen=True)
class SourceSpec:
    node: str
    s: float
    undulator_length_m: float
    energy: LiveInput
    sigma_e: tuple  # x_mm, xp_mrad, y_mm, yp_mrad
    bandwidth_rel: float = 0.0


@dataclass(frozen=True)
class ElementSpec:
    name: str
    node: str
    type: str
    s: float
    desc: str = ""
    # mirror
    plane: str = "x"
    side: int = 1
    theta_mrad: float = 0.0
    length_mm: float = 1e6
    width_mm: float = 1e6
    pitch: LiveInput | None = None
    translation: LiveInput | None = None
    roll: LiveInput | None = None
    focal_x_m: LiveInput | None = None
    focal_y_m: LiveInput | None = None
    # sim misalignment: largest offset a random draw may give each axis
    # (motor units); becomes the misalign effect's parameter limits
    misalign_cap: dict = field(default_factory=dict)
    # slit
    top: LiveInput | None = None
    bottom: LiveInput | None = None
    inboard: LiveInput | None = None
    outboard: LiveInput | None = None
    # aperture
    shape: str = "rect"
    half_x_mm: float = math.inf
    half_y_mm: float = math.inf
    # attenuator: a uniform factor on the ray weights, clipped to [0, 1]
    transmission: LiveInput | None = None
    # screen
    inserted: Condition | None = None
    extent_mm: tuple = (-10.0, 10.0, -10.0, 10.0)
    bins: tuple | None = None
    blur_mm: float = 0.0
    # screen or marker: publish the ray bundle here (<name>:Rays)
    rays: bool = False

    def inputs(self):
        names = ("pitch", "translation", "roll", "focal_x_m", "focal_y_m",
                 "top", "bottom", "inboard", "outboard", "transmission")
        return [getattr(self, n) for n in names if getattr(self, n) is not None]


@dataclass(frozen=True)
class Layout:
    source: SourceSpec
    elements: tuple
    backend: str = "linear"
    n_particles: int = 4000
    seed: int = 1
    update_period_s: float = 0.1
    profile_bins: tuple = (64, 64)
    worker: str = "auto"
    prefix: str = "NBS_OPTICS:"
    path: str | None = None
    # node -> elements of that node, in beam order
    by_node: dict = field(default_factory=dict, compare=False)

    def input_pvs(self):
        pvs = set()
        inputs = [self.source.energy]
        for el in self.elements:
            inputs += el.inputs()
        pvs |= {i.pv for i in inputs if i.pv is not None}
        pvs |= {el.inserted.key for el in self.elements if el.inserted}
        return pvs

    def nodes(self):
        """Map nodes that have elements, in beam order."""
        return list(self.by_node)

    def misalign_axes(self):
        """Mirror name -> its live inputs that can be misaligned, in
        (pitch, translation, roll) order."""
        out = {}
        for el in self.elements:
            if el.type == "mirror":
                axes = tuple(a for a in ("pitch", "translation", "roll")
                             if getattr(el, a) is not None)
                if axes:
                    out[el.name] = axes
        return out

    def screens(self):
        return [el for el in self.elements if el.type == "screen"]

    def use_process(self):
        if self.worker == "auto":
            return self.backend == "xrt"
        return self.worker == "process"


def _check_keys(table, allowed, where):
    unknown = set(table) - allowed
    if unknown:
        raise LayoutError(f"{where}: unknown key(s) {', '.join(sorted(unknown))}")


def _num(x, where):
    if isinstance(x, bool) or not isinstance(x, (int, float)):
        raise LayoutError(f"{where}: expected a number, got {x!r}")
    return float(x)


def parse_input(spec, where):
    if not isinstance(spec, dict):
        spec = {"value": spec}
    _check_keys(spec, _INPUT_KEYS, where)
    if ("pv" in spec) == ("value" in spec):
        raise LayoutError(f"{where}: an input needs either pv or value")
    if "value" in spec:
        extra = set(spec) - {"value", "units"}
        if extra:
            raise LayoutError(f"{where}: {', '.join(sorted(extra))} only apply to a pv")
        return LiveInput(value=_num(spec["value"], where))
    if not isinstance(spec["pv"], str):
        raise LayoutError(f"{where}: pv must be a name")
    sign = _num(spec.get("sign", 1), where)
    if sign not in (1.0, -1.0):
        raise LayoutError(f"{where}: sign must be 1 or -1")
    default = spec.get("default")
    return LiveInput(
        pv=spec["pv"],
        scale=_num(spec.get("scale", 1.0), where),
        sign=sign,
        nominal=_num(spec.get("nominal", 0.0), where),
        default=None if default is None else _num(default, where),
    )


def _pair(x, where, n=2):
    if not isinstance(x, list) or len(x) != n:
        raise LayoutError(f"{where}: expected a list of {n} numbers")
    return tuple(_num(v, where) for v in x)


def _element(spec, where):
    if not isinstance(spec, dict):
        raise LayoutError(f"{where}: must be a table")
    typ = spec.get("type")
    if typ not in TYPES:
        raise LayoutError(f"{where}: type must be one of {', '.join(TYPES)}")
    _check_keys(spec, _COMMON | _TYPE_KEYS[typ], where)
    for key in ("name", "node"):
        if not isinstance(spec.get(key), str) or not spec[key]:
            raise LayoutError(f"{where}: needs a {key}")
    name = spec["name"]
    if any(c in name for c in ".: "):
        raise LayoutError(f"{where}: name {name!r} can't contain '.', ':' or spaces")
    if "s" not in spec:
        raise LayoutError(f"{where}: needs s")
    kw = dict(name=name, node=spec["node"], type=typ, s=_num(spec["s"], where),
              desc=str(spec.get("desc", "")))
    w = f"{where} ({name})"
    if typ == "mirror":
        plane = spec.get("plane", "x")
        if plane not in ("x", "y"):
            raise LayoutError(f"{w}: plane must be 'x' or 'y'")
        side = spec.get("side", 1)
        if side not in (1, -1):
            raise LayoutError(f"{w}: side must be 1 or -1")
        if "theta_mrad" not in spec:
            raise LayoutError(f"{w}: a mirror needs theta_mrad")
        theta = _num(spec["theta_mrad"], w)
        if not 0 < theta < 500:
            raise LayoutError(f"{w}: theta_mrad must be in (0, 500)")
        kw.update(plane=plane, side=side, theta_mrad=theta,
                  length_mm=_num(spec.get("length_mm", 1e6), w),
                  width_mm=_num(spec.get("width_mm", 1e6), w))
        for key in ("pitch", "translation", "roll", "focal_x_m", "focal_y_m"):
            if key in spec:
                kw[key] = parse_input(spec[key], f"{w} {key}")
        if "misalign_cap" in spec:
            caps = spec["misalign_cap"]
            if not isinstance(caps, dict):
                raise LayoutError(f"{w}: misalign_cap must be a table")
            out = {}
            for axis, cap in caps.items():
                if axis not in ("pitch", "translation", "roll"):
                    raise LayoutError(f"{w}: misalign_cap keys are pitch, translation, roll")
                if axis not in spec:
                    raise LayoutError(f"{w}: misalign_cap {axis}: the mirror has no {axis} input")
                cap = _num(cap, f"{w} misalign_cap")
                if not cap > 0:
                    raise LayoutError(f"{w}: misalign_cap {axis} must be positive")
                out[axis] = cap
            kw["misalign_cap"] = out
    elif typ == "slit":
        for key in ("top", "bottom", "inboard", "outboard"):
            if key in spec:
                kw[key] = parse_input(spec[key], f"{w} {key}")
    elif typ == "aperture":
        shape = spec.get("shape", "rect")
        if shape not in ("rect", "ellipse"):
            raise LayoutError(f"{w}: shape must be 'rect' or 'ellipse'")
        kw.update(shape=shape,
                  half_x_mm=_num(spec.get("half_x_mm", math.inf), w),
                  half_y_mm=_num(spec.get("half_y_mm", math.inf), w))
    elif typ == "attenuator":
        if "transmission" not in spec:
            raise LayoutError(f"{w}: an attenuator needs transmission")
        kw["transmission"] = parse_input(spec["transmission"], f"{w} transmission")
    if typ in ("screen", "marker") and "rays" in spec:
        if not isinstance(spec["rays"], bool):
            raise LayoutError(f"{w}: rays must be true or false")
        kw["rays"] = spec["rays"]
    if typ == "screen":
        if "inserted" in spec:
            kw["inserted"] = parse_condition(spec["inserted"], f"{w} inserted")
        if "extent_mm" in spec:
            ext = _pair(spec["extent_mm"], f"{w} extent_mm", 4)
            if not (ext[0] < ext[1] and ext[2] < ext[3]):
                raise LayoutError(f"{w}: extent_mm must be [xmin, xmax, ymin, ymax]")
            kw["extent_mm"] = ext
        if "bins" in spec:
            kw["bins"] = tuple(int(b) for b in _pair(spec["bins"], f"{w} bins"))
        kw["blur_mm"] = _num(spec.get("blur_mm", 0.0), w)
    return ElementSpec(**kw)


def parse_layout(data, bmap=None, path=None):
    """Build a Layout from parsed TOML; validate it against ``bmap``."""
    _check_keys(data, {"optics", "source", "element"}, "layout")
    opt = data.get("optics", {})
    _check_keys(opt, _OPTICS_KEYS, "[optics]")
    if opt.get("version", 1) != 1:
        raise LayoutError("[optics]: only version = 1 is supported")
    backend = opt.get("backend", "linear")
    if backend not in BACKENDS:
        raise LayoutError(f"[optics]: backend must be one of {', '.join(BACKENDS)}")
    worker = opt.get("worker", "auto")
    if worker not in WORKERS:
        raise LayoutError(f"[optics]: worker must be one of {', '.join(WORKERS)}")

    src = data.get("source")
    if not isinstance(src, dict):
        raise LayoutError("layout needs a [source] table")
    _check_keys(src, _SOURCE_KEYS, "[source]")
    sig = src.get("sigma_e", {})
    _check_keys(sig, _SIGMA_KEYS, "[source] sigma_e")
    if "energy" not in src:
        raise LayoutError("[source]: needs energy")
    if not isinstance(src.get("node"), str):
        raise LayoutError("[source]: needs a node")
    source = SourceSpec(
        node=src["node"],
        s=_num(src.get("s", 0.0), "[source] s"),
        undulator_length_m=_num(src.get("undulator_length_m", 2.0),
                                "[source] undulator_length_m"),
        energy=parse_input(src["energy"], "[source] energy"),
        sigma_e=tuple(_num(sig.get(k, 0.0), "[source] sigma_e")
                      for k in ("x_mm", "xp_mrad", "y_mm", "yp_mrad")),
        bandwidth_rel=_num(src.get("bandwidth_rel", 0.0), "[source] bandwidth_rel"),
    )
    specs = data.get("element", [])
    if not isinstance(specs, list):
        raise LayoutError("element must be an array of tables ([[element]])")
    elements = [_element(e, f"element {i}") for i, e in enumerate(specs)]
    names = [e.name for e in elements]
    dup = {n for n in names if names.count(n) > 1}
    if dup:
        raise LayoutError(f"duplicate element name(s): {', '.join(sorted(dup))}")
    elements.sort(key=lambda e: e.s)
    last = source.s
    for e in elements:
        if e.s <= last:
            raise LayoutError(f"element {e.name}: s = {e.s:g} must be greater than "
                              f"the source's and unique along the beam")
        last = e.s

    bins = tuple(int(b) for b in _pair(opt.get("profile_bins", [64, 64]),
                                       "[optics] profile_bins"))
    by_node = {}
    for e in elements:
        by_node.setdefault(e.node, []).append(e)
    layout = Layout(
        source=source,
        elements=tuple(elements),
        backend=backend,
        n_particles=int(_num(opt.get("n_particles", 4000), "[optics] n_particles")),
        seed=int(_num(opt.get("seed", 1), "[optics] seed")),
        update_period_s=_num(opt.get("update_period_s", 0.1),
                             "[optics] update_period_s"),
        profile_bins=bins,
        worker=worker,
        prefix=str(opt.get("prefix", "NBS_OPTICS:")),
        path=path,
        by_node={k: tuple(v) for k, v in by_node.items()},
    )
    if bmap is not None:
        validate(layout, bmap)
    return layout


def validate(layout, bmap):
    """Check the layout against a beam map: nodes exist and lie on one path,
    in beam order (v1 traces a single path; see docs/beam-optics.md)."""
    nodes = [layout.source.node] + [e.node for e in layout.elements]
    for n in nodes:
        if n not in bmap.nodes:
            raise LayoutError(f"node {n!r} is not a node of map {bmap.name!r}")
    # Every element's node must be the source node or downstream of the
    # previous element's node: one path, in order.
    prev = layout.source.node
    for e in layout.elements:
        if e.node != prev and prev not in bmap.ancestors(e.node):
            raise LayoutError(
                f"element {e.name}: node {e.node!r} is not downstream of "
                f"{prev!r}; elements must follow one path of the map in s order")
        prev = e.node


def overlay_bypasses(layout, bmap, prefix=None):
    """Overlay transmissions that bypass the optics trace.

    On a node with optics elements, the sim overlay should list only the
    optics IOC's ``<prefix><node>:Transmission``: anything else (a sim PV or
    a fixed value) dims the map's flux but not the rays, so cameras miss it.
    Make it an ``attenuator`` element instead. Returns one message per such
    input; empty without an overlay.
    """
    physics = getattr(bmap, "physics", None)
    if physics is None:
        return []
    prefix = layout.prefix if prefix is None else prefix
    out = []
    for node in layout.nodes():
        for inp in physics.transmission.get(node, ()):
            if inp.pv is None:
                what = f"a fixed value {inp.value}"
            elif not inp.pv.startswith(prefix):
                what = inp.pv
            else:
                continue
            out.append(f"{node}: overlay transmission {what} bypasses the optics "
                       "(cameras won't see it); make it an attenuator element")
    return out


def load_layout(path, bmap=None):
    with open(path, "rb") as f:
        data = tomllib.load(f)
    try:
        return parse_layout(data, bmap, path=os.fspath(path))
    except LayoutError as e:
        raise LayoutError(f"{path}: {e}") from None


def default_layout(map_path):
    """``beam_optics.sim.toml`` beside the map at ``map_path``, if present."""
    candidate = os.path.join(os.path.dirname(os.fspath(map_path)) or ".",
                             "beam_optics.sim.toml")
    return candidate if os.path.exists(candidate) else None
