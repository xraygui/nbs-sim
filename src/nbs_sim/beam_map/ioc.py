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

The PV database is built directly rather than from a PVGroup, because
pvproperty names are expanded as format strings and input PV names such as
``XF:07IDA-OP{Mir:M1-Ax:X}Mtr_MON`` would break that.
"""

import argparse
import asyncio
import logging
import os

from caproto import ChannelType
from caproto.asyncio.client import Context
from caproto.server import run

from ..channels import ReadOnlyChar, ReadOnlyDouble, ReadOnlyEnum, ReadOnlyString
from .mapfile import (
    SOURCE,
    MapError,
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
REASON_MAX_LENGTH = 256


class MapIOC:
    """Status PVs for a beam map, kept up to date from its input PVs."""

    def __init__(self, bmap, prefix=None, sim=False):
        self.bmap = bmap
        self.prefix = bmap.prefix if prefix is None else prefix
        self.sim = sim
        self.values = {pv: None for pv in bmap.input_pvs()}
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
        physics, source = compute_physics(self.bmap, new, self.values, self.sim)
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
        """Track ``keys``' PVs; string keys (enum names) as strings."""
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
            await self.update()
        except Exception:
            log.exception("Error handling an update for %s", name)


def make_ioc(bmap, prefix=None, sim=False):
    return MapIOC(bmap, prefix=prefix, sim=sim)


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
    ioc = make_ioc(bmap, prefix=args.prefix, sim=sim)
    run(
        ioc.pvdb,
        interfaces=args.interfaces,
        log_pv_names=args.list_pvs,
        startup_hook=ioc.monitor,
    )


if __name__ == "__main__":
    main()
