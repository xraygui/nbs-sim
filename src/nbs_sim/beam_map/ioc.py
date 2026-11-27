"""
The beamline map IOC.

Reads a map file, monitors every PV named in its conditions, and serves four
read-only status PVs per node: ``{prefix}{node}:Blocking``, ``:PathClear``,
``:BeamExpected`` and ``:Reason``. It never writes to the PVs it monitors.

Run with ``nbs-map-ioc --map beam_map.toml``. ``--sim``, or ``NBS_SIM_MODE=1``
in the environment, ignores disconnected PVs instead of failing safe.

In sim mode the IOC also reads a sim overlay (``--sim-overlay``, or
``beam_map.sim.toml`` beside the map) if there is one, and then serves four
more read-only PVs per node, ``:Transmission``, ``:Flux``, ``:Energy`` and
``:Bandwidth``, plus ``{prefix}Source:Flux``. See ``physics``.

With an optics layout (``--optics``, or ``beam_optics.sim.toml`` beside the
map in sim mode; see ``nbs_sim.optics``) the IOC also traces the beam: each
node with layout elements gets ``:CenX``, ``:CenY``, ``:AngX``, ``:AngY``,
``:SigX``, ``:SigY``, ``:DivX`` and ``:DivY``, each screen element
``{prefix}{screen}:Profile``, ``:ProfileShape``, ``:ProfileExtent`` and
``:Inserted``, and the geometric clipping multiplies into ``:Transmission``
and every ``:Flux`` downstream. Optics inputs only mark the beam dirty; it is
recomputed at most every ``update_period_s``, in a worker process for the
xrt backend.

The PV database is built directly rather than from a PVGroup, because
pvproperty names are expanded as format strings and input PV names such as
``XF:07IDA-OP{Mir:M1-Ax:X}Mtr_MON`` would break that.
"""

import argparse
import asyncio
import logging
import math
import os

import numpy as np

from caproto import ChannelType
from caproto.asyncio.client import Context
from caproto.server import run

from ..channels import (
    ReadOnlyChar,
    ReadOnlyDouble,
    ReadOnlyEnum,
    ReadOnlyInteger,
    ReadOnlyString,
)
from .mapfile import (
    SOURCE,
    MapError,
    Physics,
    default_overlay,
    is_string_key,
    key_pv,
    load_map,
    string_key,
)
from .physics import compute_physics, same
from .status import compute_status

log = logging.getLogger(__name__)

STATUSES = {
    "Blocking": "blocking",
    "PathClear": "path_clear",
    "BeamExpected": "beam_expected",
    "Reason": "reason",
}
PHYSICS = {
    "Transmission": "transmission",
    "Flux": "flux",
    "Energy": "energy",
    "Bandwidth": "bandwidth",
}
OPTICS = {
    "CenX": ("cen_x", "mm"),
    "CenY": ("cen_y", "mm"),
    "AngX": ("ang_x", "mrad"),
    "AngY": ("ang_y", "mrad"),
    "SigX": ("sig_x", "mm"),
    "SigY": ("sig_y", "mm"),
    "DivX": ("div_x", "mrad"),
    "DivY": ("div_y", "mrad"),
}
REASON_MAX_LENGTH = 256


class MapIOC:
    """Status PVs for a beam map, kept up to date from its input PVs."""

    def __init__(self, bmap, prefix=None, sim=False, layout=None, runner=None):
        self.bmap = bmap
        self.prefix = bmap.prefix if prefix is None else prefix
        self.sim = sim
        self.layout = layout
        if layout is not None and bmap.physics is None:
            bmap.physics = Physics()  # optics needs the Flux PVs
        self.values = {pv: None for pv in bmap.input_pvs()}
        self.optics_inputs = set()
        if layout is not None:
            self.optics_inputs = layout.input_pvs()
            for pv in self.optics_inputs:
                self.values.setdefault(pv, None)
        self.status = compute_status(bmap, self.values, sim)
        self.pvdb = {f"{self.prefix}MapName": ReadOnlyString(value=bmap.name)}
        self.channels = {}
        for node, status in self.status.items():
            for suffix, field in STATUSES.items():
                value = getattr(status, field)
                if suffix == "Reason":
                    # A char array, not reported as a string: a DBR_STRING
                    # would cut the reason at 40 characters.
                    channel = ReadOnlyChar(value=value, max_length=REASON_MAX_LENGTH)
                else:
                    channel = ReadOnlyEnum(
                        value="On" if value else "Off", enum_strings=["Off", "On"]
                    )
                self.channels[(node, field)] = channel
                self.pvdb[f"{self.prefix}{node}:{suffix}"] = channel
        self.physics = None
        if bmap.physics is not None:
            self.physics, self.source = compute_physics(
                bmap, self.status, self.values, sim
            )
            self.source_channel = ReadOnlyDouble(value=self.source, precision=4)
            self.pvdb[f"{self.prefix}{SOURCE}:Flux"] = self.source_channel
            for node, phys in self.physics.items():
                for suffix, field in PHYSICS.items():
                    channel = ReadOnlyDouble(value=getattr(phys, field), precision=4)
                    self.channels[(node, field)] = channel
                    self.pvdb[f"{self.prefix}{node}:{suffix}"] = channel
        self.optics = None  # the latest OpticsResult
        self.optics_dirty = True
        self.runner = runner
        self._optics_task = None
        self._written = {}  # optics channel -> last value written
        if layout is not None:
            self._add_optics_pvs(layout)
            if self.runner is None:
                from ..optics.runner import OpticsRunner

                self.runner = OpticsRunner(layout)

    def _add_optics_pvs(self, layout):
        self.optics_channels = {}
        for node in layout.nodes():
            for suffix, (field, units) in OPTICS.items():
                ch = ReadOnlyDouble(value=math.nan, precision=4, units=units)
                self.optics_channels[(node, field)] = ch
                self.pvdb[f"{self.prefix}{node}:{suffix}"] = ch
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
            p = f"{self.prefix}{el.name}:"
            self.pvdb[p + "Profile"] = chans["profile"]
            self.pvdb[p + "ProfileShape"] = chans["shape"]
            self.pvdb[p + "ProfileExtent"] = chans["extent"]
            self.pvdb[p + "Inserted"] = chans["inserted"]

    async def _write_if_changed(self, channel, value, key=None):
        key = channel if key is None else key
        old = self._written.get(key, _UNSET)
        if old is not _UNSET and (
            same(old, value) if isinstance(value, float) else old == value
        ):
            return
        self._written[key] = value
        await channel.write(value)

    async def update_optics(self):
        """Write the optics PVs that changed since the last result."""
        res = self.optics
        for (node, field), ch in self.optics_channels.items():
            m = res.nodes.get(node)
            if m is not None:
                await self._write_if_changed(ch, float(getattr(m, field)))
        for name, chans in self.screen_channels.items():
            prof = res.profiles.get(name)
            if prof is None:
                continue
            await self._write_if_changed(
                chans["inserted"], "On" if prof.inserted else "Off")
            data = prof.data if prof.inserted else np.zeros_like(prof.data)
            digest = hash(data.tobytes())
            if self._written.get((name, "profile")) != digest:
                self._written[(name, "profile")] = digest
                await chans["profile"].write(data.ravel().astype(float).tolist())

    async def optics_loop(self):
        """Recompute the beam when an optics input changed, at most every
        update_period_s."""
        period = self.layout.update_period_s
        while True:
            if self.optics_dirty:
                self.optics_dirty = False
                res = await self.runner.compute(dict(self.values))
                if res is not None:
                    self.optics = res
                    try:
                        await self.update_optics()
                        await self.update()
                    except Exception:
                        log.exception("Error writing optics PVs")
            await asyncio.sleep(period)

    async def update(self):
        """Recompute every node and write the status PVs that changed."""
        new = compute_status(self.bmap, self.values, self.sim)
        for node, status in new.items():
            for field in STATUSES.values():
                value = getattr(status, field)
                if value == getattr(self.status[node], field):
                    continue
                if isinstance(value, bool):
                    value = "On" if value else "Off"
                await self.channels[(node, field)].write(value)
        self.status = new
        if self.physics is None:
            return
        extra = self.optics.transmission if self.optics is not None else None
        physics, source = compute_physics(
            self.bmap, new, self.values, self.sim, extra_transmission=extra
        )
        if not same(source, self.source):
            await self.source_channel.write(source)
        for node, phys in physics.items():
            for field in PHYSICS.values():
                value = getattr(phys, field)
                if not same(value, getattr(self.physics[node], field)):
                    await self.channels[(node, field)].write(value)
        self.physics, self.source = physics, source

    async def monitor(self, async_lib):
        """Startup hook: subscribe to every input PV and track it."""
        if self.sim:
            for pv in sorted({key_pv(k) for k in self.values}):
                log.info("Sim mode: %s is ignored while disconnected", pv)
        if self.layout is not None and self._optics_task is None:
            self._optics_task = asyncio.ensure_future(self.optics_loop())
        await self.update()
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
            await self.handle(string_key(name) if as_string else name, data)

    async def handle(self, name, data):
        """
        Take one update for input ``name`` (a PV name, or a string key from
        ``mapfile.string_key`` for a PV read as a string): an event with
        ``.data``, or "disconnected". Never raises, so one bad update can't stop the
        monitoring and freeze the statuses; a value that can't be read
        counts as unknown, which fails safe.
        """
        try:
            if isinstance(data, str):  # "disconnected"
                self.values[name] = None
                log.warning("%s disconnected", name)
            elif is_string_key(name):
                value = data.data[0]
                self.values[name] = (
                    value.decode() if isinstance(value, bytes) else str(value)
                ).strip()
            else:
                try:
                    self.values[name] = float(data.data[0])
                except (IndexError, TypeError, ValueError) as e:
                    self.values[name] = None
                    log.warning("%s: unreadable value %r (%s)", name, data.data, e)
            if name in self.optics_inputs:
                self.optics_dirty = True
            await self.update()
        except Exception:
            log.exception("Error handling an update for %s", name)


_UNSET = object()


def make_ioc(bmap, prefix=None, sim=False, layout=None):
    return MapIOC(bmap, prefix=prefix, sim=sim, layout=layout)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Beamline map status IOC")
    parser.add_argument("--map", required=True, help="Path to the map file")
    parser.add_argument(
        "--prefix", default=None, help="Status PV prefix (default: from the map)"
    )
    parser.add_argument(
        "--sim",
        action="store_true",
        help="Ignore disconnected PVs (also on when NBS_SIM_MODE=1)",
    )
    parser.add_argument(
        "--sim-overlay",
        default=None,
        help="Sim overlay file with physics inputs (sim mode only; default: "
        "<map>.sim.toml beside the map, if it exists)",
    )
    parser.add_argument(
        "--optics",
        default=None,
        help="Beam optics layout (sim mode only; default: beam_optics.sim.toml "
        "beside the map, if it exists)",
    )
    parser.add_argument(
        "--no-optics", action="store_true", help="Don't load an optics layout"
    )
    parser.add_argument("--list-pvs", action="store_true", help="Log PV names")
    parser.add_argument("--interfaces", nargs="+", default=None)
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO)

    sim = args.sim or os.environ.get("NBS_SIM_MODE", "") == "1"
    overlay = args.sim_overlay
    if overlay is not None and not sim:
        parser.error("--sim-overlay needs sim mode (--sim or NBS_SIM_MODE=1)")
    if overlay is None and sim:
        overlay = default_overlay(args.map)
    if overlay is not None:
        log.info("Physics inputs from sim overlay %s", overlay)
    try:
        bmap = load_map(args.map, overlay)
    except MapError as e:
        parser.error(str(e))
    layout = None
    optics = None if args.no_optics else args.optics
    if optics is not None and not sim:
        parser.error("--optics needs sim mode (--sim or NBS_SIM_MODE=1)")
    if optics is None and sim and not args.no_optics:
        from ..optics.layout import default_layout

        optics = default_layout(args.map)
    if optics is not None:
        from ..optics.layout import load_layout

        try:
            layout = load_layout(optics, bmap)
        except MapError as e:
            parser.error(str(e))
        log.info("Beam optics from %s (%s backend)", optics, layout.backend)
        _warn_double_counting(bmap, layout)
    ioc = make_ioc(bmap, prefix=args.prefix, sim=sim, layout=layout)
    run(
        ioc.pvdb,
        interfaces=args.interfaces,
        log_pv_names=args.list_pvs,
        startup_hook=ioc.monitor,
    )


def _warn_double_counting(bmap, layout):
    if bmap.physics is None:
        return
    for node in layout.nodes():
        if node in bmap.physics.transmission and any(
            e.type == "slit" for e in layout.by_node[node]
        ):
            log.warning(
                "Node %s has a transmission in the sim overlay and clipping "
                "elements in the optics layout; both apply. Remove one.",
                node,
            )


if __name__ == "__main__":
    main()
