"""Channel Access access to the SIMCTL: PVs of running sim processes."""

import json
import logging
import os
import sys

from caproto import ChannelType

try:
    import tomllib
except ModuleNotFoundError:
    import tomli as tomllib

from ..effects import PREFIX


class SimCtlError(RuntimeError):
    """A sim control request failed; the message names the PV and process."""


class CAClient:
    """Blocking get and put by PV name, with a timeout."""

    def __init__(self, timeout=2.0):
        from caproto.threading.client import Context

        # In a container the sim answers searches on loopback and on the
        # container address; caproto warns for every PV. The first answer is
        # used either way.
        logging.getLogger("caproto.bcast.search").setLevel(logging.ERROR)
        self.timeout = timeout
        self.ctx = Context()
        self._pvs = {}

    def _pv(self, name):
        if name not in self._pvs:
            (self._pvs[name],) = self.ctx.get_pvs(name, timeout=self.timeout)
        return self._pvs[name]

    def get(self, name, as_string=False):
        try:
            if as_string:  # an enum's state name, say
                resp = self._pv(name).read(
                    timeout=self.timeout, data_type=ChannelType.STRING)
                value = resp.data[0]
                return value.decode() if isinstance(value, bytes) else str(value)
            resp = self._pv(name).read(timeout=self.timeout)
        except TimeoutError:
            raise SimCtlError(f"{name}: no response within {self.timeout} s")
        if resp.data_type in (ChannelType.CHAR, ChannelType.TIME_CHAR):
            return bytes(resp.data).rstrip(b"\0").decode()
        data = resp.data
        if len(data) == 1:
            value = data[0]
            return value.decode() if isinstance(value, bytes) else value.item()
        return list(data)

    def put(self, name, value):
        try:
            self._pv(name).write([value], wait=True, timeout=self.timeout)
        except TimeoutError:
            raise SimCtlError(f"{name}: no response within {self.timeout} s")


def manifest_pv(process):
    return f"{PREFIX}{process}:Manifest"


def startup_processes(startup_dir):
    """The extra sim processes named by ``_process`` in a startup dir's
    devices.toml and sim_conf.toml."""
    found = set()
    for fname in ("devices.toml", "sim_conf.toml"):
        path = os.path.join(startup_dir, fname)
        if not os.path.exists(path):
            continue
        with open(path, "rb") as f:
            _find_process(tomllib.load(f), found)
    return sorted(found)


def _find_process(table, found):
    for key, value in table.items():
        if key == "_process" and isinstance(value, str):
            found.add(value)
        elif isinstance(value, dict):
            _find_process(value, found)


class Catalog:
    """The effects of a set of sim processes, read from their manifests."""

    def __init__(self, client, processes=("main",), optional=()):
        """``optional`` processes are skipped, with a warning on stderr,
        when their manifest doesn't answer (e.g. the optics IOC is down)."""
        self.client = client
        wanted = list(dict.fromkeys([*processes, *optional]))
        self.processes = []
        self.manifests = {}
        self.effects = {}
        for process in wanted:
            pv = manifest_pv(process)
            try:
                text = client.get(pv)
            except SimCtlError as e:
                if process in optional and process not in processes:
                    print(f"nbs-sim-ctl: skipping sim process {process}: {e}",
                          file=sys.stderr)
                    continue
                raise SimCtlError(f"Sim process {process}: {e}") from None
            self.processes.append(process)
            manifest = json.loads(text)
            self.manifests[process] = manifest
            for entry in manifest["effects"]:
                self.effects[entry["name"]] = dict(entry, process=process)

    def names(self):
        return sorted(self.effects)

    def find(self, name):
        if name not in self.effects:
            raise SimCtlError(
                f"No effect {name!r} in sim process(es) {', '.join(self.processes)}; "
                f"known: {', '.join(self.names()) or 'none'}"
            )
        return self.effects[name]

    def pvs_for(self, name, enable=None, **params):
        """{pv: value} to write for a change, checked against the manifest."""
        entry = self.find(name)
        known = {p["name"] for p in entry["params"]}
        unknown = set(params) - known
        if unknown:
            raise SimCtlError(
                f"{name}: unknown parameter(s) {sorted(unknown)}; known: {sorted(known)}"
            )
        prefix = entry["pv_prefix"]
        pvs = {}
        # Parameters first, so the effect switches on with its new values
        for key, value in params.items():
            pvs[f"{prefix}{key}"] = float(value)
        if enable is not None:
            pvs[f"{prefix}Enable"] = int(bool(enable))
        return pvs

    def write(self, pvs, name=None):
        entry = self.effects.get(name) if name else None
        for pv, value in pvs.items():
            try:
                self.client.put(pv, value)
            except SimCtlError as e:
                where = f" (sim process {entry['process']})" if entry else ""
                raise SimCtlError(f"{e}{where}") from None

    def read(self, name):
        """Live values: {"enable": 0/1, "params": {...}, "state": x or None,
        "changed_at": t}."""
        entry = self.find(name)
        prefix = entry["pv_prefix"]
        out = {
            "enable": self.client.get(f"{prefix}Enable"),
            "params": {p["name"]: self.client.get(f"{prefix}{p['name']}")
                       for p in entry["params"]},
            "state": None,
            "changed_at": self.client.get(f"{prefix}ChangedAt"),
        }
        if entry["state"] is not None:
            out["state"] = self.client.get(f"{prefix}State")
        return out
