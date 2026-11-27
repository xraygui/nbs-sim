"""
``nbs-sim-scenario``: play a timed script of effect changes against a
running sim.

::

    nbs-sim-scenario validate FILE
    nbs-sim-scenario run FILE [--log PATH] [--dry-run] [--time-scale X]

A scenario is TOML: a ``[scenario]`` table and ``[[step]]`` tables, each with
one trigger (``at``, ``after`` or ``when``) and a ``set`` of effect changes
and/or a ``put`` of raw PV writes. See docs/sim-control.md.
"""

import argparse
import signal
import sys
import time
from dataclasses import dataclass, field

from ..beam_map.mapfile import MapError, parse_condition
from ..effects import PREFIX, parse_duration
from .client import CAClient, Catalog, SimCtlError
from .log import InjectionLog

try:
    import tomllib
except ModuleNotFoundError:
    import tomli as tomllib

_SCENARIO_KEYS = {"name", "description", "processes", "seed", "preset", "restore"}
_STEP_KEYS = {"at", "after", "when", "timeout", "set", "put"}
_TRIGGERS = ("at", "after", "when")
# An ``at`` step this far behind schedule (real seconds) is logged as late
LATE_AFTER = 0.5
POLL = 0.1


class ScenarioError(ValueError):
    """The scenario file is not valid."""


class Aborted(Exception):
    """SIGINT or SIGTERM."""


@dataclass
class Step:
    index: int
    trigger: str
    seconds: float = None
    condition: object = None
    timeout: float = None
    set: dict = field(default_factory=dict)
    put: dict = field(default_factory=dict)


@dataclass
class Scenario:
    name: str
    description: str = ""
    processes: list = field(default_factory=lambda: ["main"])
    seed: int = None
    preset: str = None
    restore: bool = False
    steps: list = field(default_factory=list)

    @classmethod
    def from_toml(cls, data):
        extra = set(data) - {"scenario", "step"}
        if extra:
            raise ScenarioError(f"Unknown top-level keys {sorted(extra)}")
        head = data.get("scenario", {})
        _check_keys(head, _SCENARIO_KEYS, "[scenario]")
        if "name" not in head:
            raise ScenarioError("[scenario] needs a name")
        processes = head.get("processes", ["main"])
        if not (isinstance(processes, list) and processes
                and all(isinstance(p, str) for p in processes)):
            raise ScenarioError(f"processes must be a list of names, got {processes!r}")
        seed = head.get("seed")
        if seed is not None and (isinstance(seed, bool) or not isinstance(seed, int)):
            raise ScenarioError(f"seed must be an integer, got {seed!r}")
        scenario = cls(
            name=str(head["name"]),
            description=str(head.get("description", "")),
            processes=processes,
            seed=seed,
            preset=head.get("preset"),
            restore=bool(head.get("restore", False)),
        )
        steps = data.get("step", [])
        if not steps:
            raise ScenarioError("A scenario needs at least one [[step]]")
        for i, spec in enumerate(steps, start=1):
            scenario.steps.append(_parse_step(i, spec))
        return scenario

    @classmethod
    def load(cls, path):
        with open(path, "rb") as f:
            return cls.from_toml(tomllib.load(f))

    def effect_names(self):
        return sorted({name for step in self.steps for name in step.set})


def _check_keys(table, allowed, where):
    extra = set(table) - allowed
    if extra:
        raise ScenarioError(f"{where}: unknown keys {sorted(extra)}")


def _duration(value, where):
    try:
        return parse_duration(value)
    except ValueError as e:
        raise ScenarioError(f"{where}: {e}") from None


def _parse_step(index, spec):
    where = f"step {index}"
    if not isinstance(spec, dict):
        raise ScenarioError(f"{where}: must be a table")
    _check_keys(spec, _STEP_KEYS, where)
    triggers = [t for t in _TRIGGERS if t in spec]
    if len(triggers) != 1:
        raise ScenarioError(f"{where}: needs exactly one of at, after or when, got {triggers}")
    trigger = triggers[0]
    step = Step(index, trigger)
    if trigger == "when":
        try:
            step.condition = parse_condition(spec["when"], f"{where} when")
        except MapError as e:
            raise ScenarioError(str(e)) from None
    else:
        step.seconds = _duration(spec[trigger], f"{where} {trigger}")
    if "timeout" in spec:
        if trigger != "when":
            raise ScenarioError(f"{where}: timeout only goes with when")
        step.timeout = _duration(spec["timeout"], f"{where} timeout")
    for name, values in spec.get("set", {}).items():
        if "." not in name:
            raise ScenarioError(f"{where}: effect names are <owner>.<effect>, got {name!r}")
        if not isinstance(values, dict) or not values:
            raise ScenarioError(f"{where}: {name} needs a table of values")
        for key, value in values.items():
            if key == "enable":
                if not (isinstance(value, bool) or value in (0, 1)):
                    raise ScenarioError(f"{where}: {name} enable must be true/false")
            elif isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ScenarioError(f"{where}: {name} {key} must be a number")
        step.set[name] = dict(values)
    for pv, value in spec.get("put", {}).items():
        if isinstance(value, bool) or not isinstance(value, (int, float, str)):
            raise ScenarioError(f"{where}: put {pv} needs a number or string")
        step.put[pv] = value
    return step


def validate(scenario, catalog, client=None):
    """Problems with the scenario against the live manifests (empty if
    none). With ``client``, also checks that ``put`` and ``when`` PVs
    answer."""
    problems = []
    for step in scenario.steps:
        for name, values in step.set.items():
            values = dict(values)
            enable = values.pop("enable", None)
            try:
                catalog.pvs_for(name, enable, **values)
            except SimCtlError as e:
                problems.append(f"step {step.index}: {e}")
    if scenario.preset is not None and scenario.preset not in presets_of(catalog):
        problems.append(
            f"preset {scenario.preset!r} is not in the sims' effects files; "
            f"presets: {sorted(presets_of(catalog)) or 'none'}"
        )
    if client is not None:
        pvs = {pv for step in scenario.steps for pv in step.put}
        pvs |= {step.condition.pv for step in scenario.steps if step.condition}
        for pv in sorted(pvs):
            try:
                client.get(pv)
            except Exception as e:
                problems.append(f"{pv}: {e}")
    return problems


def presets_of(catalog):
    """Presets merged over the processes' manifests."""
    presets = {}
    for manifest in catalog.manifests.values():
        for name, settings in manifest.get("presets", {}).items():
            presets.setdefault(name, {}).update(settings)
    return presets


class Runner:
    """
    Plays a scenario. ``client`` has ``get(pv)`` and ``put(pv, value)``;
    ``clock()`` and ``sleep(s)`` are injectable for tests.
    """

    def __init__(self, scenario, catalog, log, *, clock=time.monotonic,
                 sleep=time.sleep, time_scale=1.0, dry_run=False, out=None):
        if time_scale <= 0:
            raise ValueError("time_scale must be positive")
        self.scenario = scenario
        self.catalog = catalog
        self.client = catalog.client
        self.log = log
        self.clock = clock
        self.sleep = sleep
        self.time_scale = time_scale
        self.dry_run = dry_run
        self.out = out
        self.enabled = []
        self.start = None

    def t_rel(self):
        return self.clock() - self.start

    def event(self, event, **fields):
        record = self.log.event(event, t_rel=self.t_rel(), **fields)
        if self.out is not None:
            what = fields.get("effect") or ""
            values = fields.get("values") or fields.get("pvs") or ""
            error = f"  ERROR {fields['error']}" if fields.get("error") else ""
            step = f"step {fields['step']} " if fields.get("step") else ""
            self.out.write(f"{record['t_rel']:8.3f}  {step}{event} {what} {values}{error}\n")
            self.out.flush()
        return record

    def run(self):
        """Play the scenario; returns "end", or "abort" if it stopped early."""
        self.start = self.clock()
        self.event("start", values={"name": self.scenario.name,
                                    "steps": len(self.scenario.steps),
                                    "time_scale": self.time_scale,
                                    "dry_run": self.dry_run})
        outcome = "end"
        try:
            self._prepare()
            last = self.start
            for step in self.scenario.steps:
                if not self._wait(step, last):
                    last = self.clock()
                    continue
                self._fire(step)
                last = self.clock()
            self.event("end")
        except (Aborted, KeyboardInterrupt):
            outcome = "abort"
            self.event("abort", error="interrupted")
        except Exception as e:
            outcome = "abort"
            self.event("abort", ok=False, error=str(e))
        finally:
            if self.scenario.restore:
                self._restore()
        return outcome

    def _write(self, pvs):
        if not self.dry_run:
            for pv, value in pvs.items():
                self.client.put(pv, value)

    def _prepare(self):
        if self.scenario.seed is not None:
            pvs = {f"{PREFIX}{p}:Seed": self.scenario.seed
                   for p in self.scenario.processes}
            self._write(pvs)
            self.event("put", step=0, pvs=pvs)
        if self.scenario.preset is not None:
            preset = presets_of(self.catalog).get(self.scenario.preset)
            if preset is None:
                raise SimCtlError(f"No preset {self.scenario.preset!r} in the sims")
            # A preset is a whole state: every effect back to its default first
            for name in self.catalog.names():
                entry = self.catalog.find(name)
                values = {"enable": entry["enable"]}
                values.update({p["name"]: p["default"] for p in entry["params"]})
                values.update(preset.get(name, {}))
                self._set(0, name, values, log=name in preset)

    def _wait(self, step, last):
        """Wait for the step's trigger; False if it timed out."""
        if step.trigger == "at":
            due = self.start + step.seconds / self.time_scale
        elif step.trigger == "after":
            due = last + step.seconds / self.time_scale
        else:
            return self._wait_for(step)
        if self.dry_run:
            return True
        lateness = self.clock() - due
        if lateness > LATE_AFTER:
            self.event("late", step=step.index, values={"late_s": round(lateness, 3)})
        while self.clock() < due:
            self.sleep(min(due - self.clock(), POLL))
        return True

    def _wait_for(self, step):
        if self.dry_run:
            return True
        cond = step.condition
        end = None
        if step.timeout is not None:
            end = self.clock() + step.timeout / self.time_scale
        while True:
            try:
                if cond.is_string:
                    value = self.client.get(cond.pv, as_string=True)
                else:
                    value = float(self.client.get(cond.pv))
            except (SimCtlError, TypeError, ValueError):
                value = None
            if value is not None and cond.holds(value):
                return True
            if end is not None and self.clock() >= end:
                self.event("timeout", step=step.index,
                           values={"when": cond.describe(), "last": value})
                return False
            self.sleep(POLL)

    def _fire(self, step):
        if not step.set and not step.put:
            # A step that only waits, e.g. for a fault to play out before
            # the scenario ends and restore switches it off
            self.event("wait", step=step.index)
            return
        for name, values in step.set.items():
            self._set(step.index, name, values)
        if step.put:
            pvs = dict(step.put)
            try:
                self._write(pvs)
            except SimCtlError as e:
                self.event("put", step=step.index, pvs=pvs, ok=False, error=str(e))
                raise
            self.event("put", step=step.index, pvs=pvs)

    def _set(self, step, name, values, log=True):
        values = dict(values)
        enable = values.pop("enable", None)
        logged = dict(values)
        # Durations inside the sim (a leak's ramp_s, a dump's refill_after_s)
        # run faster too, so the scenario plays out the same, only sooner
        if self.time_scale != 1:
            units = {p["name"]: p["units"] for p in self.catalog.find(name)["params"]}
            values = {k: v / self.time_scale if units.get(k) == "s" else v
                      for k, v in values.items()}
        pvs = self.catalog.pvs_for(name, enable, **values)
        if enable is not None:
            logged = {"enable": int(bool(enable)), **logged}
        # Restore switches off only what the steps or the preset switched on,
        # not effects that were already on (by default, or by hand). Noted
        # before the write, so an interrupted write is still restored.
        if enable and log and name not in self.enabled and not self._is_on(name):
            self.enabled.append(name)
        try:
            self._write(pvs)
        except SimCtlError as e:
            self.event("set", step=step, effect=name, values=logged, pvs=pvs,
                       ok=False, error=str(e))
            raise
        if enable is not None and not enable and name in self.enabled:
            self.enabled.remove(name)
        if log:
            self.event("set", step=step, effect=name, values=logged, pvs=pvs)

    def _is_on(self, name):
        """Whether the effect is on now (its default if it can't be read)."""
        entry = self.catalog.find(name)
        try:
            return bool(self.client.get(f"{entry['pv_prefix']}Enable"))
        except (SimCtlError, TypeError, ValueError):
            return bool(entry["enable"])

    def _restore(self):
        for name in list(self.enabled):
            # Effects that switched themselves off (a dump's refill_after_s)
            # need nothing
            if not self.dry_run and not self._is_on(name):
                continue
            pvs = self.catalog.pvs_for(name, False)
            try:
                self._write(pvs)
                self.event("restore", effect=name, values={"enable": 0}, pvs=pvs)
            except Exception as e:
                self.event("restore", effect=name, values={"enable": 0}, pvs=pvs,
                           ok=False, error=str(e))
        self.enabled = []


def _raise_aborted(signum, frame):
    raise Aborted()


def make_parser():
    parser = argparse.ArgumentParser(
        prog="nbs-sim-scenario", description="Play sim effect scenarios"
    )
    parser.add_argument("--timeout", type=float, default=2.0, help="CA timeout, s")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("validate", help="Check a scenario against the running sims")
    p.add_argument("file")
    p = sub.add_parser("run", help="Play a scenario")
    p.add_argument("file")
    p.add_argument("--log", help="Injection log (default: $NBS_SIM_INJECTION_LOG)")
    p.add_argument("--dry-run", action="store_true",
                   help="Log the steps without waiting or writing")
    p.add_argument("--time-scale", type=float, default=1.0,
                   help="Run this many times faster")
    return parser


def main(argv=None, out=None, client=None, clock=time.monotonic, sleep=time.sleep):
    out = out or sys.stdout
    args = make_parser().parse_args(argv)
    try:
        scenario = Scenario.load(args.file)
    except (OSError, ScenarioError, tomllib.TOMLDecodeError) as e:
        print(f"nbs-sim-scenario: {args.file}: {e}", file=sys.stderr)
        return 2
    try:
        client = client or CAClient(args.timeout)
        catalog = Catalog(client, scenario.processes)
    except SimCtlError as e:
        print(f"nbs-sim-scenario: {e}", file=sys.stderr)
        return 1
    problems = validate(scenario, catalog, client)
    if args.command == "validate" or problems:
        for problem in problems:
            print(f"nbs-sim-scenario: {problem}", file=sys.stderr)
        if not problems:
            out.write(f"{args.file}: OK ({len(scenario.steps)} steps)\n")
        return 1 if problems else 0
    log = InjectionLog.open(args.log, source="scenario", scenario=scenario.name)
    old = {s: signal.signal(s, _raise_aborted) for s in (signal.SIGINT, signal.SIGTERM)}
    try:
        runner = Runner(scenario, catalog, log, clock=clock, sleep=sleep,
                        time_scale=args.time_scale, dry_run=args.dry_run, out=out)
        outcome = runner.run()
    finally:
        for s, handler in old.items():
            signal.signal(s, handler)
        log.close()
    return 0 if outcome == "end" else 1


if __name__ == "__main__":
    sys.exit(main())
