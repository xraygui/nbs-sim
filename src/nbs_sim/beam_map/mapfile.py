"""
Load and validate a beamline map file.

The map file is TOML. ``[map]`` names the map and the PV prefix for the node
status PVs, ``[beam]`` optionally gives the global beam condition, and each
``[nodes.<name>]`` table gives a node, the node directly upstream of it, and
the conditions under which it blocks the beam or is selected. ``[status]``
optionally names PVs, such as the ring mode, that clients read directly to
report the beamline's state; the IOC does not watch them. Each entry is a
table with ``pv`` and an optional ``desc``, or just the PV name::

    [status.ring_status]
    pv = "SR-OPS{}Mode-Sts"
    desc = "Beam operation status"

A condition is a table with ``pv`` and exactly one comparison::

    { pv = "NBS_SIM:fe_shutter:Pos-Sts", eq = 1 }
    { pv = "XF:07IDA-OP{Mir:M1-Ax:X}Mtr_MON", between = [10, 20] }

``between`` is inclusive and takes its bounds in either order. ``eq`` and
``ne`` also take a string, compared with the PV's string value, which for an
enum PV is the state name::

    { pv = "SR-OPS{}Mode-Sts", eq = "Operations" }

A sim overlay file adds physics inputs to a map, for the beam IOC's flux,
energy and bandwidth PVs (see ``physics``). It names no conditions, so it
can never change what the map's status PVs say::

    [beam]
    flux = { pv = "NBS_SIM:Real-I", scale = 1.0 }

    [nodes.m1]
    transmission = { pv = "NBS_SIM:m1:Sim:Transmission" }

    [nodes.mono]
    energy = { pv = "XF:07ID1-OP{Mono:PGM1-Ax:Energy}Mtr_MON" }
    bandwidth = { value = 0.25 }

An input is a table with either ``pv`` (and an optional ``scale`` it is
multiplied by) or a fixed ``value``. A bare number is short for ``value``.
A node's ``transmission`` can also be a list of inputs, which multiply::

    transmission = [
        { pv = "NBS_SIM:filter:transmission" },
        { pv = "NBS_SIM:mesh:transmission" },
    ]

With an optics layout, transmissions on nodes that have optics elements go
through the optics instead (``attenuator`` elements), and the overlay lists
only ``NBS_OPTICS:<node>:Transmission`` there, so the rays carry them too.
"""

import operator
import os
from dataclasses import dataclass, field

try:
    import tomllib
except ModuleNotFoundError:
    import tomli as tomllib


class MapError(ValueError):
    """The map file is not valid."""


_OPS = {
    "eq": operator.eq,
    "ne": operator.ne,
    "lt": operator.lt,
    "le": operator.le,
    "gt": operator.gt,
    "ge": operator.ge,
}
_SYMBOLS = {"eq": "=", "ne": "!=", "lt": "<", "le": "<=", "gt": ">", "ge": ">="}

_MAP_KEYS = {"name", "prefix", "desc"}
_BEAM_KEYS = {"on_when"}
_NODE_KEYS = {"upstream", "desc", "blocked_when", "selected_when"}
_TOP_KEYS = {"map", "beam", "nodes", "status"}
_STATUS_KEYS = {"pv", "desc"}
_OVERLAY_TOP_KEYS = {"beam", "nodes"}
_OVERLAY_BEAM_KEYS = {"flux"}
_OVERLAY_NODE_KEYS = {"transmission", "energy", "bandwidth"}
_INPUT_KEYS = {"pv", "scale", "value"}
# The physics PVs put the source flux under this name, beside the nodes.
SOURCE = "Source"
# Values of PVs read as strings (enum names) are kept under the PV name plus
# this suffix, apart from the same PV's numeric value. PV names have no
# spaces, so the keys can't clash.
STRING_SUFFIX = " (string)"


def string_key(pv):
    return pv + STRING_SUFFIX


def is_string_key(key):
    return key.endswith(STRING_SUFFIX)


def key_pv(key):
    return key[: -len(STRING_SUFFIX)] if is_string_key(key) else key


@dataclass(frozen=True)
class Condition:
    pv: str
    op: str
    value: object

    @property
    def is_string(self):
        return isinstance(self.value, str)

    @property
    def key(self):
        """Where this condition's PV value lives in a values dict."""
        return string_key(self.pv) if self.is_string else self.pv

    def holds(self, x):
        if self.is_string:
            return _OPS[self.op](str(x).strip(), self.value)
        if self.op == "between":
            lo, hi = sorted(self.value)
            return lo <= x <= hi
        return _OPS[self.op](x, self.value)

    def text(self, x):
        """Describe the condition's PV and its current value."""
        if self.is_string:
            return f"{self.pv} = {x}"
        return f"{self.pv} = {x:g}"

    def describe(self):
        """Describe the condition itself, for logs."""
        if self.op == "between":
            lo, hi = sorted(self.value)
            return f"{self.pv} between {lo:g} and {hi:g}"
        if self.is_string:
            return f"{self.pv} {_SYMBOLS[self.op]} {self.value!r}"
        return f"{self.pv} {_SYMBOLS[self.op]} {self.value:g}"


@dataclass(frozen=True)
class Input:
    """A physics input: a PV times ``scale``, or a fixed ``value``."""

    pv: str = None
    value: float = None
    scale: float = 1.0

    def read(self, values):
        """The input's value, or None when its PV is unknown."""
        if self.pv is None:
            return self.value
        x = values.get(self.pv)
        if x is None or x != x:  # disconnected or NaN
            return None
        return x * self.scale


@dataclass
class Physics:
    """Physics inputs from a sim overlay: the source flux and, per node, its
    transmission (a tuple of inputs that multiply), the energy and the
    bandwidth it sets."""

    flux: Input = None
    transmission: dict = field(default_factory=dict)
    energy: dict = field(default_factory=dict)
    bandwidth: dict = field(default_factory=dict)

    def inputs(self):
        out = [self.flux] if self.flux else []
        for inputs in self.transmission.values():
            out += inputs
        for table in (self.energy, self.bandwidth):
            out += table.values()
        return out


@dataclass
class Node:
    name: str
    upstream: object = None
    desc: str = ""
    blocked_when: list = field(default_factory=list)
    selected_when: list = field(default_factory=list)


@dataclass
class BeamMap:
    name: str
    prefix: str
    beam_on: list
    nodes: dict
    status: dict = field(default_factory=dict)
    physics: Physics = None

    def children(self, name):
        return [n for n, node in self.nodes.items() if node.upstream == name]

    def ancestors(self, name):
        """Nodes upstream of ``name``, nearest first."""
        out = []
        up = self.nodes[name].upstream
        while up is not None:
            out.append(up)
            up = self.nodes[up].upstream
        return out

    def input_pvs(self):
        conds = list(self.beam_on)
        for node in self.nodes.values():
            conds += node.blocked_when + node.selected_when
        pvs = {c.key for c in conds}
        if self.physics is not None:
            pvs |= {i.pv for i in self.physics.inputs() if i.pv is not None}
        return pvs


def _check_keys(table, allowed, where):
    unknown = set(table) - allowed
    if unknown:
        raise MapError(f"{where}: unknown key(s) {', '.join(sorted(unknown))}")


def _number(x, where):
    if isinstance(x, bool) or not isinstance(x, (int, float)):
        raise MapError(f"{where}: expected a number, got {x!r}")
    return x


def parse_condition(spec, where="condition"):
    """A Condition from its TOML table; raises MapError."""
    if not isinstance(spec, dict):
        raise MapError(f"{where}: a condition must be a table, got {spec!r}")
    if "pv" not in spec or not isinstance(spec["pv"], str):
        raise MapError(f"{where}: a condition needs a pv name")
    ops = [k for k in spec if k != "pv"]
    _check_keys({k: 1 for k in ops}, set(_OPS) | {"between"}, where)
    if len(ops) != 1:
        raise MapError(f"{where}: a condition needs exactly one comparison, got {ops}")
    op = ops[0]
    value = spec[op]
    if op == "between":
        if not isinstance(value, list) or len(value) != 2:
            raise MapError(f"{where}: between needs [low, high], got {value!r}")
        value = tuple(_number(v, where) for v in value)
    elif isinstance(value, str):
        if op not in ("eq", "ne"):
            raise MapError(f"{where}: only eq and ne compare strings, not {op}")
    else:
        value = _number(value, where)
    return Condition(spec["pv"], op, value)


_condition = parse_condition


def _conditions(spec, where):
    if spec is None:
        return []
    specs = spec if isinstance(spec, list) else [spec]
    return [_condition(s, where) for s in specs]


def _input(spec, where):
    if not isinstance(spec, dict):
        spec = {"value": spec}
    _check_keys(spec, _INPUT_KEYS, where)
    if ("pv" in spec) == ("value" in spec):
        raise MapError(f"{where}: an input needs either pv or value")
    if "value" in spec:
        if "scale" in spec:
            raise MapError(f"{where}: scale only applies to a pv")
        return Input(value=float(_number(spec["value"], where)))
    if not isinstance(spec["pv"], str):
        raise MapError(f"{where}: pv must be a name, got {spec['pv']!r}")
    return Input(pv=spec["pv"], scale=float(_number(spec.get("scale", 1.0), where)))


def parse_overlay(bmap, data):
    """Add the physics inputs of a parsed sim overlay to ``bmap``."""
    _check_keys(data, _OVERLAY_TOP_KEYS, "sim overlay")
    beam = data.get("beam", {})
    _check_keys(beam, _OVERLAY_BEAM_KEYS, "sim overlay [beam]")
    physics = Physics()
    if "flux" in beam:
        physics.flux = _input(beam["flux"], "sim overlay [beam] flux")
    for name, spec in data.get("nodes", {}).items():
        where = f"sim overlay node {name}"
        if name not in bmap.nodes:
            raise MapError(f"{where}: not a node of map {bmap.name!r}")
        if not isinstance(spec, dict):
            raise MapError(f"{where}: must be a table")
        _check_keys(spec, _OVERLAY_NODE_KEYS, where)
        for key, inp in spec.items():
            if key == "transmission":
                specs = inp if isinstance(inp, list) else [inp]
                if not specs:
                    raise MapError(f"{where} transmission: empty list")
                physics.transmission[name] = tuple(
                    _input(i, f"{where} transmission") for i in specs
                )
            else:
                getattr(physics, key)[name] = _input(inp, f"{where} {key}")
    bmap.physics = physics
    return bmap


def parse_map(data):
    """Build a BeamMap from the parsed TOML of a map file."""
    _check_keys(data, _TOP_KEYS, "map file")
    meta = data.get("map", {})
    _check_keys(meta, _MAP_KEYS, "[map]")
    beam = data.get("beam", {})
    _check_keys(beam, _BEAM_KEYS, "[beam]")
    status = {}
    specs = data.get("status", {})
    if not isinstance(specs, dict):
        raise MapError("[status]: must be a table")
    for name, spec in specs.items():
        where = f"[status.{name}]"
        if isinstance(spec, str):
            spec = {"pv": spec}
        if not isinstance(spec, dict):
            raise MapError(f"{where}: expected a table with pv, got {spec!r}")
        _check_keys(spec, _STATUS_KEYS, where)
        if not isinstance(spec.get("pv"), str):
            raise MapError(f"{where}: needs a pv name")
        status[name] = {"pv": spec["pv"], "desc": str(spec.get("desc", ""))}

    nodes = {}
    for name, spec in data.get("nodes", {}).items():
        where = f"node {name}"
        if not isinstance(spec, dict):
            raise MapError(f"{where}: must be a table")
        _check_keys(spec, _NODE_KEYS, where)
        nodes[name] = Node(
            name=name,
            upstream=spec.get("upstream"),
            desc=spec.get("desc", ""),
            blocked_when=_conditions(spec.get("blocked_when"), f"{where} blocked_when"),
            selected_when=_conditions(
                spec.get("selected_when"), f"{where} selected_when"
            ),
        )

    if SOURCE in nodes:
        raise MapError(f"node name {SOURCE!r} is reserved for the source flux PV")
    for name, node in nodes.items():
        if node.upstream is not None and node.upstream not in nodes:
            raise MapError(f"node {name}: upstream {node.upstream!r} is not a node")
    for name in nodes:
        seen = {name}
        up = nodes[name].upstream
        while up is not None:
            if up in seen:
                raise MapError(f"node {name}: upstream chain has a cycle")
            seen.add(up)
            up = nodes[up].upstream

    return BeamMap(
        name=meta.get("name", ""),
        prefix=meta.get("prefix", ""),
        beam_on=_conditions(beam.get("on_when"), "[beam] on_when"),
        nodes=nodes,
        status=status,
    )


def load_map(path, overlay=None):
    """Read and validate the map file at ``path``, and the sim overlay file
    at ``overlay`` if given."""
    with open(path, "rb") as f:
        data = tomllib.load(f)
    try:
        bmap = parse_map(data)
    except MapError as e:
        raise MapError(f"{path}: {e}") from None
    if overlay is not None:
        with open(overlay, "rb") as f:
            data = tomllib.load(f)
        try:
            parse_overlay(bmap, data)
        except MapError as e:
            raise MapError(f"{overlay}: {e}") from None
    return bmap


def default_overlay(path):
    """The sim overlay beside the map at ``path`` (``beam_map.toml`` ->
    ``beam_map.sim.toml``), or None if there is none."""
    root, ext = os.path.splitext(path)
    candidate = f"{root}.sim{ext}"
    return candidate if os.path.exists(candidate) else None
