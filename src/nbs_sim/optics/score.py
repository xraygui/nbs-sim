"""
``nbs-sim-optics-score``: judge a mirror alignment by the beam it gives.

The optics IOC's ``<mirror>.misalign`` effects put the mirrors off by hidden
offsets, so the best motor reading is ``nominal + offset``. The perfectly
aligned beam is therefore the one with no offsets and every mirror input at
its nominal. The scorer reads the live inputs and offsets over CA and runs
the optics engine twice on the same layout:

- **live:** the motor readings with the live offsets;
- **ideal:** every mirror input at its nominal, no offsets.

Both runs hold every attenuator at 1 (the exit slit's ramp, the multimesh
ladder): they are set for other reasons, and the ladder's transmission
depends on where the beam lands (0 on the phosphor), which would cancel or
blank the comparison. Their live values are reported under ``held``.

The result compares the beam at the sample (the layout's last node, or
``--at``): ``flux_ratio`` (live / ideal surviving weight), ``centre_mm``
(live - ideal centre, x and y), ``size_ratio`` (live / ideal sigma, x and
y), and for information ``motor_minus_offset`` per mirror axis (pitch and
translation can trade off, so this is not the score). With no beam at the
sample, ``beam_at_sample`` is false, ``flux_ratio`` 0 and the rest null.

Run it where the layout's backend is installed (xrt for claude-pods: the
optics-ioc container, via claude-pods' ``optics-score`` task).
"""

from __future__ import annotations

import argparse
import json
import os
import sys

from ..beam_map.mapfile import is_string_key, key_pv, load_map
from .engine import OpticsEngine, misalign_key
from .layout import default_layout, load_layout

MISALIGN = ".misalign"


def _hold_attenuators(layout, values):
    """Values with every attenuator's PV set so it transmits 1, and the
    live transmissions they had."""
    held, out = {}, dict(values)
    for el in layout.elements:
        if el.type != "attenuator" or el.transmission is None:
            continue
        inp = el.transmission
        x = inp.read(values, 1.0)
        held[el.name] = None if x is None else min(max(float(x), 0.0), 1.0)
        if inp.pv is not None:
            out[inp.pv] = inp.nominal + 1.0 / (inp.sign * inp.scale)
    return out, held


def _ratio(a, b):
    return float(a / b) if b else None


def score(layout, values, offsets, at=None, engine=None):
    """Compare the live beam (``values`` plus misalign ``offsets``, a dict of
    ``misalign_key`` -> offset) with the perfectly aligned one at node
    ``at`` (default: the layout's last node)."""
    engine = engine or OpticsEngine(layout)
    at = at or layout.nodes()[-1]
    base, held = _hold_attenuators(layout, values)
    ideal_values = dict(base)
    by_name = {el.name: el for el in layout.elements}
    for name, axes in layout.misalign_axes().items():
        for axis in axes:
            inp = getattr(by_name[name], axis)
            if inp.pv is not None:
                ideal_values[inp.pv] = inp.nominal
    live = engine.compute({**base, **offsets}).nodes[at]
    ideal = engine.compute(ideal_values).nodes[at]

    motor, offs = {}, {}
    for name, axes in layout.misalign_axes().items():
        for axis in axes:
            inp = getattr(by_name[name], axis)
            o = offsets.get(misalign_key(name, axis))
            if o is not None:
                offs.setdefault(name, {})[axis] = float(o)
            raw = values.get(inp.pv) if inp.pv is not None else None
            if raw is None or raw != raw:
                raw = inp.default if inp.pv is not None else inp.value
            motor.setdefault(name, {})[axis] = (
                None if raw is None else float(raw) - inp.nominal - float(o or 0.0))

    beam = live.weight > 0 and ideal.weight > 0
    return {
        "at": at,
        "beam_at_sample": bool(beam),
        "flux_ratio": float(live.weight / ideal.weight) if beam else 0.0,
        "centre_mm": [float(live.cen_x - ideal.cen_x), float(live.cen_y - ideal.cen_y)]
        if beam else None,
        "size_ratio": [_ratio(live.sig_x, ideal.sig_x), _ratio(live.sig_y, ideal.sig_y)]
        if beam else None,
        "motor_minus_offset": motor,
        "offsets": offs,
        "held": held,
    }


# ---- live inputs over CA ------------------------------------------------


def read_live(layout, client, process="optics"):
    """Input values and enabled misalign offsets from the running sim."""
    from ..simctl.client import Catalog, SimCtlError

    values = {}
    for key in layout.input_pvs():
        try:
            if is_string_key(key):
                values[key] = client.get(key_pv(key), as_string=True)
            else:
                v = client.get(key)
                values[key] = None if isinstance(v, (list, str)) else float(v)
        except SimCtlError:
            values[key] = None
    offsets = {}
    catalog = Catalog(client, [process])
    for name in catalog.names():
        if not name.endswith(MISALIGN):
            continue
        live = catalog.read(name)
        if live["enable"]:
            owner = catalog.find(name)["owner"]
            for axis, v in live["params"].items():
                offsets[misalign_key(owner, axis)] = float(v)
    return values, offsets


def format_text(r):
    lines = [f"Beam at {r['at']}: {'yes' if r['beam_at_sample'] else 'NO'}",
             f"  flux ratio   {r['flux_ratio']:.4f}"]
    if r["beam_at_sample"]:
        cx, cy = r["centre_mm"]
        sx, sy = r["size_ratio"]
        lines += [f"  centre (mm)  x {cx:+.4f}  y {cy:+.4f}",
                  f"  size ratio   x {sx:.4f}  y {sy:.4f}"]
    for name, axes in r["motor_minus_offset"].items():
        text = "  ".join(f"{a} {'?' if v is None else f'{v:+.4f}'}" for a, v in axes.items())
        lines.append(f"  {name} motor - offset: {text}")
    for name, v in r["held"].items():
        lines.append(f"  {name} (held at 1 for the score): live {v}")
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="nbs-sim-optics-score",
        description="Score the mirror alignment: the live beam against the perfectly "
                    "aligned one (sim only)")
    parser.add_argument("--map", required=True, help="Beam map file")
    parser.add_argument("--layout", help="Optics layout (default: beside the map)")
    parser.add_argument("--at", help="Node to compare at (default: the last one)")
    parser.add_argument("--process", default="optics",
                        help="Sim process serving the misalign effects")
    parser.add_argument("--timeout", type=float, default=2.0, help="CA timeout, s")
    parser.add_argument("--json", action="store_true", help="Print JSON")
    args = parser.parse_args(argv)
    from ..simctl.client import CAClient, SimCtlError

    path = args.layout or default_layout(args.map)
    if path is None or not os.path.exists(path):
        parser.error("no optics layout: pass --layout or put beam_optics.sim.toml "
                     "beside the map")
    layout = load_layout(path, load_map(args.map))
    try:
        values, offsets = read_live(layout, CAClient(args.timeout), args.process)
    except SimCtlError as e:
        print(f"nbs-sim-optics-score: {e}", file=sys.stderr)
        return 1
    result = score(layout, values, offsets, at=args.at)
    print(json.dumps(result) if args.json else format_text(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
