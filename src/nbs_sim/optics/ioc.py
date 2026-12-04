"""
The optics IOC: traces the beam through a layout and serves the result.

Run ``nbs-optics-ioc --map beam_map.toml`` (layout: ``--layout``, default
``beam_optics.sim.toml`` beside the map). It watches the layout's input PVs
(mirror axes, slit blades, energy, screen conditions) and serves, under its
prefix (``[optics] prefix``, default ``NBS_OPTICS:``):

- per node with layout elements: ``{node}:CenX``, ``:CenY``, ``:AngX``,
  ``:AngY``, ``:SigX``, ``:SigY``, ``:DivX``, ``:DivY`` and
  ``:Transmission`` (the node's geometric clipping, 0 to 1);
- per screen element: ``{screen}:Profile``, ``:ProfileShape``,
  ``:ProfileExtent`` and ``:Inserted``;
- per screen or marker with ``rays = true``: ``{name}:Rays``, the surviving
  rays as a flat float array of 5-tuples (x mm, x' mrad, y mm, y' mrad,
  weight as a fraction of the source weight; local beam frame, in the
  element's plane), and ``{name}:RaysCount``;
- ``Backend`` and ``ComputeTime`` (ms, last computation).

It is sim-only and separate from the beam map IOC, which never imports it.
The map picks up the clipping through its sim overlay, e.g.
``[nodes.m3] transmission = { pv = "NBS_OPTICS:m3:Transmission" }``.

Input changes only mark the beam dirty; it is recomputed at most every
``update_period_s``, in a worker process for the xrt backend.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import math
import os

import numpy as np
from caproto import ChannelType
from caproto.asyncio.client import Context
from caproto.server import run

from ..beam_map.mapfile import (MapError, default_overlay, is_string_key, key_pv,
                                load_map, string_key)
from ..channels import ReadOnlyDouble, ReadOnlyEnum, ReadOnlyInteger, ReadOnlyString
from ..effects import Effect, EffectRegistry, Param
from .engine import misalign_key
from .layout import default_layout, load_layout, overlay_bypasses
from .runner import OpticsRunner

log = logging.getLogger(__name__)

MOMENTS = {
    "CenX": ("cen_x", "mm"),
    "CenY": ("cen_y", "mm"),
    "AngX": ("ang_x", "mrad"),
    "AngY": ("ang_y", "mrad"),
    "SigX": ("sig_x", "mm"),
    "SigY": ("sig_y", "mm"),
    "DivX": ("div_x", "mrad"),
    "DivY": ("div_y", "mrad"),
}
_UNSET = object()
MISALIGN_UNITS = {"pitch": "mrad", "translation": "mm", "roll": "mrad"}


def _same(a, b):
    if isinstance(a, float) and isinstance(b, float):
        return a == b or (math.isnan(a) and math.isnan(b))
    return a == b


class OpticsIOC:
    def __init__(self, layout, prefix=None, runner=None):
        self.layout = layout
        self.prefix = layout.prefix if prefix is None else prefix
        self.runner = runner or OpticsRunner(layout)
        self.values = {k: None for k in layout.input_pvs()}
        self.dirty = True
        self.result = None
        self._written = {}
        self._task = None
        p = self.prefix
        self.pvdb = {
            f"{p}Backend": ReadOnlyString(value=layout.backend),
            f"{p}ComputeTime": ReadOnlyDouble(value=math.nan, precision=2, units="ms"),
        }
        self.moment_channels = {}
        self.transmission_channels = {}
        for node in layout.nodes():
            for suffix, (field, units) in MOMENTS.items():
                ch = ReadOnlyDouble(value=math.nan, precision=4, units=units)
                self.moment_channels[(node, field)] = ch
                self.pvdb[f"{p}{node}:{suffix}"] = ch
            ch = ReadOnlyDouble(value=1.0, precision=4)
            self.transmission_channels[node] = ch
            self.pvdb[f"{p}{node}:Transmission"] = ch
        self.ray_channels = {}
        for el in layout.elements:
            if el.rays:
                n = layout.n_particles
                chans = {
                    "rays": ReadOnlyDouble(value=[0.0] * 5, max_length=5 * n),
                    "count": ReadOnlyInteger(value=0),
                }
                self.ray_channels[el.name] = chans
                self.pvdb[f"{p}{el.name}:Rays"] = chans["rays"]
                self.pvdb[f"{p}{el.name}:RaysCount"] = chans["count"]
        self.effects = self._make_effects()
        self.pvdb.update(self.effects.pvdb())
        self.screen_channels = {}
        for el in layout.screens():
            nx, ny = el.bins or layout.profile_bins
            chans = {
                "profile": ReadOnlyDouble(value=[0.0] * (nx * ny), max_length=nx * ny),
                "shape": ReadOnlyInteger(value=[ny, nx], max_length=2),
                "extent": ReadOnlyDouble(value=list(el.extent_mm), max_length=4,
                                         units="mm"),
                "inserted": ReadOnlyEnum(value="Off", enum_strings=["Off", "On"]),
            }
            self.screen_channels[el.name] = chans
            self.pvdb[f"{p}{el.name}:Profile"] = chans["profile"]
            self.pvdb[f"{p}{el.name}:ProfileShape"] = chans["shape"]
            self.pvdb[f"{p}{el.name}:ProfileExtent"] = chans["extent"]
            self.pvdb[f"{p}{el.name}:Inserted"] = chans["inserted"]

    # ---- sim effects ----------------------------------------------------
    def _make_effects(self):
        """``SIMCTL:optics:`` effects: one ``<mirror>.misalign`` per mirror
        with misalignable inputs. Its parameters are offsets in the motor's
        units, limited by the layout's ``misalign_cap``."""
        registry = EffectRegistry(process="optics")
        by_name = {el.name: el for el in self.layout.elements}
        for name, axes in self.layout.misalign_axes().items():
            caps = by_name[name].misalign_cap
            params = [
                Param(axis, 0.0, units=MISALIGN_UNITS[axis],
                      description=f"{axis} offset: the best reading is nominal + offset",
                      min=-caps[axis] if axis in caps else None, max=caps.get(axis))
                for axis in axes
            ]
            registry.register(name, Effect(
                "misalign", f"{name} sits off by these offsets (motor units)",
                params=params, on_change=self._effect_changed))
        return registry

    def _effect_changed(self, effect, changed):
        self.dirty = True

    def offsets(self):
        """Misalignment offsets of the enabled effects, as values-dict keys."""
        out = {}
        for effect in self.effects.effects.values():
            if effect.enabled:
                for axis in effect.params:
                    out[misalign_key(effect.owner, axis)] = float(effect.get(axis))
        return out

    # ---- writing --------------------------------------------------------
    async def _write(self, channel, value):
        old = self._written.get(id(channel), _UNSET)
        if old is not _UNSET and _same(old, value):
            return
        self._written[id(channel)] = value
        await channel.write(value)

    async def publish(self, res):
        for (node, field), ch in self.moment_channels.items():
            m = res.nodes.get(node)
            if m is not None:
                await self._write(ch, float(getattr(m, field)))
        for node, ch in self.transmission_channels.items():
            t = res.transmission.get(node)
            if t is not None and t == t:
                await self._write(ch, float(min(max(t, 0.0), 1.0)))
        for name, chans in self.screen_channels.items():
            prof = res.profiles.get(name)
            if prof is None:
                continue
            await self._write(chans["inserted"], "On" if prof.inserted else "Off")
            data = prof.data if prof.inserted else np.zeros_like(prof.data)
            digest = hash(data.tobytes())
            if self._written.get((name, "profile")) != digest:
                self._written[(name, "profile")] = digest
                await chans["profile"].write(data.ravel().astype(float).tolist())
        for name, chans in self.ray_channels.items():
            rays = res.rays.get(name)
            if rays is None:
                continue
            flat = np.ascontiguousarray(rays.T).ravel()  # ray-major 5-tuples
            digest = hash(flat.tobytes())
            if self._written.get((name, "rays")) != digest:
                self._written[(name, "rays")] = digest
                # count first: a reader seeing new Rays knows how many
                await chans["count"].write(int(rays.shape[1]))
                await chans["rays"].write(flat.tolist() if flat.size else [0.0] * 5)
        await self.pvdb[f"{self.prefix}ComputeTime"].write(float(res.elapsed_ms))

    # ---- loop and inputs ------------------------------------------------
    async def loop(self):
        period = self.layout.update_period_s
        while True:
            if self.dirty:
                self.dirty = False
                res = await self.runner.compute({**self.values, **self.offsets()})
                if res is not None:
                    self.result = res
                    try:
                        await self.publish(res)
                    except Exception:
                        log.exception("Error writing optics PVs")
            await asyncio.sleep(period)

    async def monitor(self, async_lib):
        """Startup hook: start the loop, then track every input PV."""
        if not self.effects.started:
            await self.effects.startup()
        if self._task is None:
            self._task = asyncio.ensure_future(self.loop())
        if not self.values:
            return
        ctx = Context()
        numeric = [k for k in self.values if not is_string_key(k)]
        strings = [k for k in self.values if is_string_key(k)]
        watches = []
        if numeric:
            watches.append(self._watch(ctx, numeric, ChannelType.DOUBLE, False))
        if strings:
            watches.append(self._watch(ctx, strings, ChannelType.STRING, True))
        await asyncio.gather(*watches)

    async def _watch(self, ctx, keys, data_type, as_string):
        async for event, context, data in ctx.monitor(
            *[key_pv(k) for k in keys], data_type=data_type
        ):
            if event == "connection":
                name = context.name
                if data == "connected":
                    log.info("%s connected", name)
                    continue
            else:
                name = context.pv.name
            self.handle(string_key(name) if as_string else name, data)

    def handle(self, name, data):
        """Store one input update (an event with ``.data``, or
        "disconnected") and mark the beam dirty if the value changed (sim
        devices rewrite unchanged values on every scan). Never raises."""
        old = self.values.get(name)
        try:
            if isinstance(data, str):
                self.values[name] = None
            elif is_string_key(name):
                v = data.data[0]
                self.values[name] = (v.decode() if isinstance(v, bytes) else str(v)).strip()
            else:
                self.values[name] = float(data.data[0])
        except (IndexError, TypeError, ValueError):
            self.values[name] = None
        new = self.values[name]
        nan_both = isinstance(new, float) and isinstance(old, float) and new != new and old != old
        if not (new == old or nan_both):
            self.dirty = True


def warn_overlay_bypasses(layout, map_path, prefix=None):
    """Log overlay transmissions (beside the map) that bypass the optics."""
    overlay = default_overlay(map_path)
    if overlay is None:
        return
    try:
        bmap = load_map(map_path, overlay)
    except MapError as e:
        log.warning("Not checking the sim overlay: %s", e)
        return
    for msg in overlay_bypasses(layout, bmap, prefix):
        log.warning("%s: %s", overlay, msg)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Beam optics IOC (sim only)")
    parser.add_argument("--map", required=True, help="Beam map file (for validation)")
    parser.add_argument("--layout", default=None,
                        help="Optics layout (default: beam_optics.sim.toml beside the map)")
    parser.add_argument("--prefix", default=None,
                        help="PV prefix (default: [optics] prefix, NBS_OPTICS:)")
    parser.add_argument("--list-pvs", action="store_true", help="Log PV names")
    parser.add_argument("--interfaces", nargs="+", default=None)
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO)
    path = args.layout or default_layout(args.map)
    if path is None or not os.path.exists(path):
        parser.error("no optics layout: pass --layout or put beam_optics.sim.toml "
                     "beside the map")
    try:
        layout = load_layout(path, load_map(args.map))
    except MapError as e:
        parser.error(str(e))
    log.info("Beam optics from %s (%s backend)", path, layout.backend)
    warn_overlay_bypasses(layout, args.map, args.prefix)
    ioc = OpticsIOC(layout, prefix=args.prefix)
    try:
        run(ioc.pvdb, interfaces=args.interfaces, log_pv_names=args.list_pvs,
            startup_hook=ioc.monitor)
    finally:
        ioc.runner.close()


if __name__ == "__main__":
    main()
