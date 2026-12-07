"""
``nbs-sim-ctl``: list, inspect and switch sim effects over Channel Access.

::

    nbs-sim-ctl list [--json]
    nbs-sim-ctl status
    nbs-sim-ctl get es_pressure.leak
    nbs-sim-ctl enable es_pressure.leak [pressure=5e-6]
    nbs-sim-ctl disable es_pressure.leak
    nbs-sim-ctl set es_pressure.leak pressure=2e-6
    nbs-sim-ctl seed 42
"""

import argparse
import json
import sys
from datetime import datetime

import numpy as np

from ..effects import PREFIX
from .client import CAClient, Catalog, SimCtlError, startup_processes
from .log import InjectionLog


def parse_assignments(items):
    """["pressure=5e-6", ...] -> {"pressure": 5e-6}"""
    params = {}
    for item in items:
        key, sep, value = item.partition("=")
        if not sep or not key:
            raise SimCtlError(f"Expected param=value, got {item!r}")
        try:
            params[key] = float(value)
        except ValueError:
            raise SimCtlError(f"{key}: {value!r} is not a number") from None
    return params


def _fmt(value):
    if isinstance(value, float):
        return f"{value:.6g}"
    return str(value)


def _param_text(param, value=None):
    units = f" {param['units']}" if param["units"] else ""
    shown = param["default"] if value is None else value
    return f"{param['name']}={_fmt(shown)}{units}"


def cmd_list(catalog, args, out):
    if args.json:
        json.dump({"processes": [catalog.manifests[p] for p in catalog.processes]},
                  out, indent=2)
        out.write("\n")
        return
    for process in catalog.processes:
        out.write(f"# sim process {process}\n")
        for entry in catalog.manifests[process]["effects"]:
            default = "on" if entry["enable"] else "off"
            out.write(f"{entry['name']}  (default {default})  {entry['description']}\n")
            for param in entry["params"]:
                limits = []
                if param["min"] is not None:
                    limits.append(f"min {_fmt(param['min'])}")
                if param["max"] is not None:
                    limits.append(f"max {_fmt(param['max'])}")
                extra = f" [{', '.join(limits)}]" if limits else ""
                out.write(f"    {_param_text(param)}{extra}  {param['description']}\n")
            if entry["state"] is not None:
                out.write(f"    state: {entry['state']['description']} "
                          f"({entry['state']['units']})\n")


def _describe_live(catalog, name, live):
    entry = catalog.find(name)
    params = " ".join(_param_text(p, live["params"][p["name"]]) for p in entry["params"])
    text = f"{name}: {'on' if live['enable'] else 'off'}"
    if params:
        text += f"  {params}"
    if live["state"] is not None:
        text += f"  state={_fmt(live['state'])} {entry['state']['units']}"
    return text


def cmd_status(catalog, args, out):
    any_on = False
    for name in catalog.names():
        live = catalog.read(name)
        if live["enable"]:
            any_on = True
            out.write(_describe_live(catalog, name, live) + "\n")
    if not any_on:
        out.write("No effects enabled\n")


def cmd_get(catalog, args, out):
    live = catalog.read(args.name)
    out.write(_describe_live(catalog, args.name, live) + "\n")
    if live["changed_at"]:
        when = datetime.fromtimestamp(live["changed_at"]).isoformat(timespec="seconds")
        out.write(f"  last changed {when}\n")


def _change(catalog, log, name, enable, params, out):
    pvs = catalog.pvs_for(name, enable, **params)
    values = dict(params)
    if enable is not None:
        values = {"enable": int(enable), **values}
    try:
        catalog.write(pvs, name)
    except SimCtlError as e:
        log.event("set", effect=name, values=values, pvs=pvs, ok=False, error=str(e))
        raise
    log.event("set", effect=name, values=values, pvs=pvs)
    out.write(_describe_live(catalog, name, catalog.read(name)) + "\n")


def cmd_enable(catalog, args, out, log):
    _change(catalog, log, args.name, True, parse_assignments(args.params), out)


def cmd_disable(catalog, args, out, log):
    _change(catalog, log, args.name, False, {}, out)


def cmd_set(catalog, args, out, log):
    params = parse_assignments(args.params)
    if not params:
        raise SimCtlError("set needs at least one param=value")
    _change(catalog, log, args.name, None, params, out)


def cmd_seed(catalog, args, out, log):
    pvs = {f"{PREFIX}{p}:Seed": args.seed for p in catalog.processes}
    for pv, value in pvs.items():
        try:
            catalog.client.put(pv, value)
        except SimCtlError as e:
            log.event("put", pvs={pv: value}, ok=False, error=str(e))
            raise
    log.event("put", pvs=pvs)
    out.write(f"Seeded {', '.join(catalog.processes)} with {args.seed}\n")


MISALIGN = ".misalign"


def _axis_values(items, what):
    out = {}
    for item in items or ():
        axis, sep, value = item.partition("=")
        try:
            out[axis] = float(value)
        except ValueError:
            sep = ""
        if not sep or not axis:
            raise SimCtlError(f"--{what} takes axis=value, not {item!r}")
        if not out[axis] > 0:
            raise SimCtlError(f"--{what} {axis} must be positive, not {value}")
    return out


def cmd_misalign(catalog, args, out, log):
    names = [n for n in catalog.names() if n.endswith(MISALIGN)]
    if not names:
        raise SimCtlError("No <mirror>.misalign effects: is the optics IOC running "
                          "(sim process optics)?")
    if args.action == "show":
        shown = False
        for name in names:
            live = catalog.read(name)
            if live["enable"]:
                shown = True
                out.write(_describe_live(catalog, name, live) + "\n")
        if not shown:
            out.write("No mirror is misaligned\n")
        return
    if args.action == "clear":
        for name in names:
            zeros = {p["name"]: 0.0 for p in catalog.find(name)["params"]}
            _change(catalog, log, name, False, zeros, out)
        return
    if args.seed is None:
        raise SimCtlError("misalign random needs --seed")
    size_over = _axis_values(args.size, "size")
    cap_over = _axis_values(args.cap, "cap")
    known = {p["name"] for n in names for p in catalog.find(n)["params"]}
    for axis in sorted((set(size_over) | set(cap_over)) - known):
        raise SimCtlError(f"No misalign axis {axis!r} (axes: {', '.join(sorted(known))})")
    rng = np.random.default_rng(args.seed)
    truth = {"seed": args.seed, "offsets": {}, "caps": {}, "sizes": {}}
    draws = {}
    for name in names:  # sorted: the same seed gives the same draw
        entry = catalog.find(name)
        owner = entry["owner"]
        params = {}
        for p in entry["params"]:
            axis = p["name"]
            cap = cap_over.get(axis, p["max"])
            if p["max"] is not None and cap > p["max"]:
                raise SimCtlError(f"{name} {axis}: --cap {cap} exceeds the layout cap "
                                  f"{p['max']}, which the IOC enforces")
            size = size_over.get(axis, None if cap is None else cap / 2)
            if size is None:
                raise SimCtlError(f"{name} {axis}: no cap in the layout; give --size {axis}=SIGMA")
            for _ in range(10000):  # Gaussian, redrawn beyond the cap
                x = float(rng.normal(0.0, size))
                if cap is None or abs(x) <= cap:
                    break
            else:
                raise SimCtlError(f"{name} {axis}: cap {cap} is far below the size {size}")
            params[axis] = x
            truth["caps"].setdefault(owner, {})[axis] = cap
            truth["sizes"].setdefault(owner, {})[axis] = size
        truth["offsets"][owner] = params
        draws[name] = params
    for name, params in draws.items():
        _change(catalog, log, name, True, params, out)
    if args.save:
        with open(args.save, "w") as f:
            json.dump(truth, f, indent=2)
        out.write(f"Saved the offsets to {args.save}\n")


def make_parser():
    parser = argparse.ArgumentParser(
        prog="nbs-sim-ctl", description="Switch nbs-sim effects over Channel Access"
    )
    parser.add_argument("--process", action="append", default=[],
                        help="Also talk to this sim process (repeatable)")
    parser.add_argument("--optional-process", action="append", default=[],
                        help="Also talk to this sim process if it answers (repeatable)")
    parser.add_argument("--startup-dir",
                        help="Also talk to the processes named by _process there")
    parser.add_argument("--log", help="Injection log (default: $NBS_SIM_INJECTION_LOG)")
    parser.add_argument("--timeout", type=float, default=2.0, help="CA timeout, s")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("list", help="Every effect, from the manifests")
    p.add_argument("--json", action="store_true")
    sub.add_parser("status", help="Enabled effects with parameters and state")
    p = sub.add_parser("get", help="One effect's live values")
    p.add_argument("name")
    for command, text in (("enable", "Switch on, optionally setting parameters"),
                          ("set", "Set parameters")):
        p = sub.add_parser(command, help=text)
        p.add_argument("name")
        p.add_argument("params", nargs="*", metavar="param=value")
    p = sub.add_parser("disable", help="Switch off")
    p.add_argument("name")
    p = sub.add_parser("seed", help="Reseed the random number generators")
    p.add_argument("seed", type=int)
    p = sub.add_parser("misalign", help="Mirror misalignment (optics process): "
                       "random offsets, show, clear")
    p.add_argument("action", choices=("random", "show", "clear"))
    p.add_argument("--seed", type=int, help="random: seed of the draw")
    p.add_argument("--size", action="append", metavar="AXIS=SIGMA",
                   help="random: Gaussian sigma for an axis (default: cap / 2)")
    p.add_argument("--cap", action="append", metavar="AXIS=LIMIT",
                   help="random: largest |offset| for an axis (default: the layout's cap)")
    p.add_argument("--save", help="random: write the offsets (the truth) to this JSON file")
    return parser


def processes_from(args):
    processes = ["main", *args.process]
    if args.startup_dir:
        processes += startup_processes(args.startup_dir)
    return list(dict.fromkeys(processes))


def main(argv=None, out=None, client=None):
    out = out or sys.stdout
    args = make_parser().parse_args(argv)
    log = InjectionLog.open(args.log, source="cli")
    try:
        catalog = Catalog(client or CAClient(args.timeout), processes_from(args),
                          optional=args.optional_process)
        command = {
            "list": cmd_list, "status": cmd_status, "get": cmd_get,
        }.get(args.command)
        if command is not None:
            command(catalog, args, out)
        else:
            {"enable": cmd_enable, "disable": cmd_disable, "set": cmd_set,
             "seed": cmd_seed, "misalign": cmd_misalign}[args.command](
                catalog, args, out, log)
    except SimCtlError as e:
        print(f"nbs-sim-ctl: {e}", file=sys.stderr)
        return 1
    finally:
        log.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
