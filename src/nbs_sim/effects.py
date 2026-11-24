"""
Switchable sim effects, served as ``SIMCTL:`` PVs.

An effect is a named behaviour of a sim device, such as a beam dump or a
vacuum leak. It is on or off, has numeric parameters, and may report one
number of state. A device lists its effects in ``self.sim_effects``; the
beamline's ``EffectRegistry`` collects them, names them ``<owner>.<effect>``
and serves, for each one::

    SIMCTL:<owner>:<effect>:Enable      0/1, writable
    SIMCTL:<owner>:<effect>:<param>     writable, clamped to min and max
    SIMCTL:<owner>:<effect>:State       read-only, if the effect has a state
    SIMCTL:<owner>:<effect>:ChangedAt   read-only, Unix time of the last change

plus ``SIMCTL:<process>:Manifest`` (JSON listing every effect) and
``SIMCTL:<process>:Seed`` (write to reseed the random number generators).
Owners of effects on a device's subgroups have dots (``manipulator.x``);
their PVs use ``:`` instead, since EPICS reads a ``.`` as a field.

See docs/sim-control.md for the full contract.
"""

import inspect
import json
import logging
import math
import re
import time
import zlib
from dataclasses import dataclass

import numpy as np
from caproto import ChannelDouble, ChannelInteger

from .channels import ReadOnlyChar, ReadOnlyDouble

try:
    import tomllib
except ModuleNotFoundError:
    import tomli as tomllib

log = logging.getLogger(__name__)

PREFIX = "SIMCTL:"
MANIFEST_MAX_LENGTH = 65536
_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


@dataclass(frozen=True)
class Param:
    """One numeric parameter of an effect."""

    name: str
    default: float
    units: str = ""
    description: str = ""
    min: float = None
    max: float = None

    def clamp(self, value):
        value = float(value)
        if self.min is not None:
            value = max(value, self.min)
        if self.max is not None:
            value = min(value, self.max)
        return value

    def describe(self):
        return {
            "name": self.name,
            "default": self.default,
            "units": self.units,
            "min": self.min,
            "max": self.max,
            "description": self.description,
        }


class _EnableChannel(ChannelInteger):
    def __init__(self, effect, **kwargs):
        super().__init__(**kwargs)
        self._effect = effect

    async def verify_value(self, data):
        return int(bool(data))

    async def write(self, value, **kwargs):
        old = self.value
        result = await super().write(value, **kwargs)
        # Writing 1 to an effect that is already on is not a change: it
        # mustn't restart a leak's ramp or a dump's refill timer
        if self.value != old:
            await self._effect._written("enable", self.value)
        return result


class _ParamChannel(ChannelDouble):
    def __init__(self, effect, param, **kwargs):
        super().__init__(value=param.clamp(param.default), units=param.units,
                         precision=4, **kwargs)
        self._effect = effect
        self._param = param

    async def verify_value(self, data):
        return self._param.clamp(data)

    async def write(self, value, **kwargs):
        old = self.value
        result = await super().write(value, **kwargs)
        if self.value != old:
            await self._effect._written(self._param.name, self.value)
        return result


class Effect:
    """
    A named, switchable behaviour of a sim device.

    Parameters
    ----------
    name : str
        Lower snake case, no ``.`` or ``:``.
    description : str
        One line, for the manifest.
    params : sequence of Param
    state_units : str, optional
        Units of the effect's state; None means the effect has no state.
    state_description : str
    default_enable : bool
        Off means the device behaves as if the effect did not exist.
    on_change : callable, optional
        ``on_change(effect, changed)``, called (and awaited if it returns a
        coroutine) after any change to Enable or a parameter, from CA or
        in-process. ``changed`` maps "enable" or a parameter name to its new
        value.
    """

    def __init__(self, name, description="", params=(), state_units=None,
                 state_description="", default_enable=False, on_change=None):
        if not _NAME.match(name):
            raise ValueError(f"Bad effect name {name!r}: use letters, digits and _")
        self.name = name
        self.description = description
        self.params = {p.name: p for p in params}
        self.state_units = state_units
        self.state_description = state_description
        self.default_enable = bool(default_enable)
        self.on_change = on_change
        self.owner = None
        self.full_name = name
        self.enable_channel = _EnableChannel(self, value=int(self.default_enable))
        self.param_channels = {
            p.name: _ParamChannel(self, p) for p in params
        }
        self.state_channel = None
        if state_units is not None:
            self.state_channel = ReadOnlyDouble(value=0.0, units=state_units, precision=4)
        self.changed_at = ReadOnlyDouble(value=0.0, units="s", precision=3)
        self._batch = None
        self._pending = {}

    @property
    def enabled(self):
        return bool(self.enable_channel.value)

    @property
    def state(self):
        return None if self.state_channel is None else self.state_channel.value

    @property
    def pv_prefix(self):
        owner = (self.owner or "").replace(".", ":")
        return f"{PREFIX}{owner}:{self.name}:"

    def get(self, param):
        return self.param_channels[param].value

    def check(self, enable=None, **params):
        """Raise ValueError for an unknown parameter or a value that isn't a
        number."""
        unknown = set(params) - set(self.params)
        if unknown:
            raise ValueError(
                f"{self.full_name}: unknown parameter(s) {sorted(unknown)}; "
                f"known: {sorted(self.params)}"
            )
        if enable is not None and not _is_flag(enable):
            raise ValueError(f"{self.full_name}: enable must be true/false or 0/1, got {enable!r}")
        for key, value in params.items():
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError(f"{self.full_name}: {key} must be a number, got {value!r}")

    async def set(self, enable=None, **params):
        """Change the effect in-process: the same as CA writes, but with one
        call to ``on_change`` for all of them."""
        self.check(enable, **params)
        self._batch = {}
        try:
            if enable is not None:
                await self.enable_channel.write(int(bool(enable)))
            for key, value in params.items():
                await self.param_channels[key].write(float(value))
        finally:
            changed, self._batch = self._batch, None
        if changed:
            await self._changed(changed)

    def preset(self, enable=None, **params):
        """Set values before the server runs (no event loop). ``on_change``
        runs for them when the server starts (``EffectRegistry.startup``)."""
        self.check(enable, **params)
        if enable is not None:
            self.enable_channel._data["value"] = int(bool(enable))
            self._pending["enable"] = self.enable_channel.value
        for key, value in params.items():
            clamped = self.params[key].clamp(value)
            self.param_channels[key]._data["value"] = clamped
            self._pending[key] = clamped
        if self._pending:
            self.changed_at._data["value"] = time.time()

    async def fire_pending(self):
        pending, self._pending = self._pending, {}
        if pending:
            await self._call_on_change(pending)

    async def set_state(self, value):
        if self.state_channel is None:
            raise ValueError(f"{self.full_name} has no state")
        await self.state_channel.write(float(value))

    async def _written(self, key, value):
        if self._batch is not None:
            self._batch[key] = value
        else:
            await self._changed({key: value})

    async def _changed(self, changed):
        await self.changed_at.write(time.time())
        await self._call_on_change(changed)

    async def _call_on_change(self, changed):
        if self.on_change is None:
            return
        try:
            result = self.on_change(self, changed)
            if inspect.isawaitable(result):
                await result
        except Exception:
            log.exception("%s: error applying %s", self.full_name, changed)

    def channels(self):
        """{pv name: channel} for this effect."""
        prefix = self.pv_prefix
        pvs = {f"{prefix}Enable": self.enable_channel}
        for key, channel in self.param_channels.items():
            pvs[f"{prefix}{key}"] = channel
        if self.state_channel is not None:
            pvs[f"{prefix}State"] = self.state_channel
        pvs[f"{prefix}ChangedAt"] = self.changed_at
        return pvs

    def describe(self):
        """The effect's manifest entry."""
        entry = {
            "name": self.full_name,
            "owner": self.owner,
            "pv_prefix": self.pv_prefix,
            "description": self.description,
            "enable": self.default_enable,
            "params": [p.describe() for p in self.params.values()],
            "state": None,
        }
        if self.state_units is not None:
            entry["state"] = {"units": self.state_units,
                              "description": self.state_description}
        return entry


def _is_flag(value):
    return isinstance(value, bool) or value in (0, 1)


class _SeedChannel(ChannelInteger):
    def __init__(self, registry, **kwargs):
        super().__init__(**kwargs)
        self._registry = registry

    async def write(self, value, **kwargs):
        result = await super().write(value, **kwargs)
        self._registry.reseed(self.value)
        return result


class _ManifestChannel(ReadOnlyChar):
    """The manifest; also the registry's server startup hook."""

    def __init__(self, registry, **kwargs):
        super().__init__(**kwargs)
        self._registry = registry

    async def server_startup(self, async_lib):
        await self._registry.startup()


def derive_seed(seed, key):
    """A seed for one device's generator, from the process seed and a
    stable key (its prefix), so devices don't share a random stream."""
    return [int(seed) & 0xFFFFFFFF, zlib.crc32(str(key).encode())]


def _reseeder(obj, key):
    def reseed(seed):
        obj.rng = np.random.default_rng(derive_seed(seed, key))

    return reseed


class EffectRegistry:
    """The effects of one sim process, and their PVs."""

    def __init__(self, process="main"):
        if not _NAME.match(process or ""):
            raise ValueError(f"Bad process name {process!r}")
        self.process = process
        self.effects = {}
        self._reseeds = []
        self._seed_channel = None
        self.started = False
        # The effects file's presets, published in the manifest so that
        # scenarios can apply them over CA
        self.presets = {}

    def register(self, owner, effect):
        parts = owner.split(".")
        if not all(_NAME.match(p) for p in parts):
            raise ValueError(f"Bad effect owner {owner!r}")
        full = f"{owner}.{effect.name}"
        if full in self.effects:
            raise ValueError(f"Duplicate effect {full}")
        if effect.owner is not None:
            raise ValueError(f"{effect.full_name} is already registered")
        effect.owner = owner
        effect.full_name = full
        self.effects[full] = effect
        return effect

    def collect(self, device_key, device):
        """Register ``device.sim_effects``, and those of its subgroups under
        ``<device_key>.<attr>``. A device or subgroup with an ``rng``
        attribute (a numpy Generator) gets a new one on every Seed write."""
        parts = [(device_key, device)]
        for attr, group in (getattr(device, "groups", None) or {}).items():
            parts.append((f"{device_key}.{attr}", group))
        for owner, part in parts:
            for effect in getattr(part, "sim_effects", None) or ():
                self.register(owner, effect)
            if isinstance(getattr(part, "rng", None), np.random.Generator):
                self.add_reseed(_reseeder(part, owner))

    def names(self):
        return sorted(self.effects)

    def get(self, name):
        return self.effects[name]

    def apply(self, settings):
        """Apply ``{name: {"enable": ..., param: ...}}`` before the server
        runs. Unknown names (which may belong to another process) are
        returned and logged; bad parameters raise ValueError."""
        unknown = [name for name in settings if name not in self.effects]
        for name, values in settings.items():
            if name in self.effects:
                values = dict(values)
                self.effects[name].check(**values)
        for name, values in settings.items():
            if name in self.effects:
                self.effects[name].preset(**values)
        if unknown:
            log.warning(
                "Sim process %s has no effect(s) %s (they may belong to another "
                "process); its effects: %s", self.process, ", ".join(unknown),
                ", ".join(self.names()) or "none",
            )
        return unknown

    async def startup(self):
        """Run ``on_change`` for the settings applied before the server ran."""
        self.started = True
        for effect in self.effects.values():
            await effect.fire_pending()

    def add_reseed(self, callback):
        """``callback(seed)`` runs on every write to the Seed PV."""
        self._reseeds.append(callback)

    def reseed(self, seed):
        np.random.seed(int(seed) & 0xFFFFFFFF)
        for callback in self._reseeds:
            try:
                callback(int(seed))
            except Exception:
                log.exception("Error reseeding with %s", seed)

    def manifest(self):
        return {
            "process": self.process,
            "effects": [self.effects[n].describe() for n in self.names()],
            "presets": self.presets,
        }

    def pvdb(self):
        pvdb = {}
        for name in self.names():
            pvdb.update(self.effects[name].channels())
        text = json.dumps(self.manifest(), separators=(",", ":"))
        if len(text.encode()) > MANIFEST_MAX_LENGTH:
            raise ValueError(
                f"Effect manifest is {len(text)} bytes, over {MANIFEST_MAX_LENGTH}"
            )
        pvdb[f"{PREFIX}{self.process}:Manifest"] = _ManifestChannel(
            self, value=text, max_length=MANIFEST_MAX_LENGTH
        )
        self._seed_channel = _SeedChannel(self, value=0)
        pvdb[f"{PREFIX}{self.process}:Seed"] = self._seed_channel
        for pv in pvdb:
            assert "." not in pv, pv
        return pvdb


def read_effects_file(path):
    """The raw contents of a sim_effects.toml."""
    with open(path, "rb") as f:
        return tomllib.load(f)


def load_effects_file(path, preset=None):
    """
    Resolve a sim_effects.toml into ``{effect name: {key: value}}``.

    Order, last wins: the chosen preset (``preset``, else the file's
    ``preset``), then ``[effects]``. Values merge key by key.
    """
    return resolve_effects(read_effects_file(path), preset, where=str(path))


def file_presets(data, where="effects"):
    """``{preset: {effect name: {key: value}}}`` from an effects file."""
    presets = {}
    for name, table in data.get("presets", {}).items():
        presets[name] = {}
        _merge(presets[name], table, f"{where} preset {name}")
    return presets


def resolve_effects(data, preset=None, where="effects"):
    extra = set(data) - {"preset", "presets", "effects"}
    if extra:
        raise ValueError(f"{where}: unknown top-level keys {sorted(extra)}")
    presets = data.get("presets", {})
    chosen = preset if preset is not None else data.get("preset")
    settings = {}
    if chosen is not None:
        if chosen not in presets:
            raise ValueError(
                f"{where}: no preset {chosen!r}; presets: {sorted(presets) or 'none'}"
            )
        _merge(settings, presets[chosen], f"{where} preset {chosen}")
    _merge(settings, data.get("effects", {}), f"{where} [effects]")
    return settings


def _merge(settings, table, where):
    for name, values in table.items():
        if not isinstance(values, dict):
            raise ValueError(f"{where}: {name} must be a table, got {values!r}")
        if "." not in name:
            raise ValueError(f"{where}: effect names are <owner>.<effect>, got {name!r}")
        settings.setdefault(name, {}).update(values)


_DURATION = re.compile(r"(\d+(?:\.\d*)?|\.\d+)\s*(h|m|s)")


def parse_duration(value):
    """Seconds from a number or a string such as "90s", "15m", "1h30m"."""
    if isinstance(value, bool):
        raise ValueError(f"Bad duration {value!r}")
    if isinstance(value, (int, float)):
        if not math.isfinite(value):
            raise ValueError(f"Bad duration {value!r}")
        if value < 0:
            raise ValueError(f"Negative duration {value!r}")
        return float(value)
    text = str(value).strip()
    try:
        return parse_duration(float(text))
    except ValueError:
        pass
    pos, total = 0, 0.0
    for m in _DURATION.finditer(text):
        if m.start() != pos and text[pos:m.start()].strip():
            raise ValueError(f"Bad duration {value!r}")
        total += float(m.group(1)) * {"h": 3600, "m": 60, "s": 1}[m.group(2)]
        pos = m.end()
    if pos == 0 or text[pos:].strip():
        raise ValueError(f"Bad duration {value!r}")
    return total
