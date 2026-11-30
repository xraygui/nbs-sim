from caproto.server import (
    PVGroup,
    SubGroup,
    template_arg_parser,
    pvproperty,
    run,
    PvpropertyDouble,
)
import asyncio
import os
import time
from .effects import (
    Effect,
    EffectRegistry,
    Param,
    file_presets,
    read_effects_file,
    resolve_effects,
)
from .load import createIOCDevice
import numpy as np
from os.path import join, dirname, exists
from scipy.interpolate import UnivariateSpline
from nbs_core.beamline import BeamlineModel
from nbs_core.autoconf import generate_device_config, load_settings
from nbs_core.autoload import loadFromConfig
from .beam_map.mapfile import default_overlay, load_map
from .plugins import loader_table
from .samples import norm_erf

try:
    import tomllib
except ModuleNotFoundError:
    import tomli as tomllib


class Beamline(BeamlineModel, PVGroup):
    # Stand-in for the facility's beam-available signal, so the beamline map
    # IOC has a global beam condition. Write 0 to simulate a beam dump.
    # Also the beam.dump effect: the two stay in sync.
    beam_available = pvproperty(value=1, dtype=int, name="beam_available")

    def __init__(
        self,
        *args,
        config,
        config_dir="",
        beam_map=None,
        process=None,
        effects_settings=None,
        effects_presets=None,
        **kwargs,
    ):
        """
        ``beam_map`` is a BeamMap whose IOC serves physics PVs. Devices with
        a ``_node`` then read their beam from it (see ``nbs_sim.sdk``).

        ``process`` names the extra sim process this is (``--process``), or
        None for the main one. Only the main process holds the whole
        beamline, so only it can compute the beam itself.

        ``effects_settings`` (``{effect name: {key: value}}``, see
        ``nbs_sim.effects.load_effects_file``) sets effects' starting state.
        ``effects_presets`` are published in the manifest for scenarios.
        """
        super().__init__(*args, devices={}, groups={}, roles={}, **kwargs)
        # Before the devices load: createIOCDevice collects their effects
        self.effects = EffectRegistry(process or "main")
        self.config_dir = config_dir
        self.process = process
        self.computes_beam = process is None
        self.beam_map = beam_map
        self.beam_map_prefix = beam_map.prefix if beam_map is not None else None
        self.load_detector_data()
        devices, groups, roles = loadFromConfig(config, createIOCDevice, parent=self)
        self.loadDevices(devices, groups, roles)
        self.transmission_list = []

        self.configure_beamline()
        self.check_nodes(devices)
        self.configure_effects(effects_settings or {}, effects_presets or {})

    def configure_effects(self, settings, presets=None):
        """Register the beamline's own effects, apply the starting settings
        and serve the SIMCTL: PVs."""
        if self.process is None:
            self.dump = Effect(
                "dump",
                "Beam dump: the ring current goes to 0 (same as SIM:beam_available = 0)",
                params=[
                    Param("refill_after_s", 0, "s",
                          "Refill this many seconds after the dump; 0 stays dumped "
                          "until disabled", min=0),
                    Param("refill_ramp_s", 30, "s",
                          "After the dump, the ring current ramps up from 0 over this "
                          "long, and the ring status reads Setup until it is full",
                          min=0),
                ],
                state_units="mA",
                state_description="Ring current",
                on_change=self._dump_changed,
            )
            self.effects.register("beam", self.dump)
        else:
            self.dump = None
        self._refill_task = None
        # When the last dump ended, while the ring is refilling
        self._refill_start = None
        # The ring current's sawtooth restarts on a Seed write, so seeded
        # runs see the same ring current at the same times
        self._ring_t0 = 0.0
        self.effects.add_reseed(self._restart_ring)
        self.effects.presets = dict(presets or {})
        self.effects.apply(settings)
        self.pvdb.update(self.effects.pvdb())

    def _restart_ring(self, seed):
        self._ring_t0 = time.monotonic()

    def dumped(self):
        if self.beam_available.value == 0:
            return True
        return self.dump is not None and self.dump.enabled

    def refill_fraction(self):
        """How full the ring is after a dump: 1 when not refilling."""
        if self._refill_start is None or self.dumped():
            return 1.0
        ramp = self.dump.get("refill_ramp_s")
        elapsed = time.monotonic() - self._refill_start
        if ramp <= 0 or elapsed >= ramp:
            self._refill_start = None
            return 1.0
        return elapsed / ramp

    def refilling(self):
        """Whether the ring is ramping its current back up after a dump."""
        return self.refill_fraction() < 1.0

    async def _dump_changed(self, effect, changed):
        if "enable" in changed:
            # The ring refills from 0 once the dump ends
            self._refill_start = None if effect.enabled else time.monotonic()
            want = 0 if effect.enabled else 1
            if self.beam_available.value != want:
                await self.beam_available.write(want)
            if self._refill_task is not None:
                self._refill_task.cancel()
                self._refill_task = None
        refill = effect.get("refill_after_s")
        if effect.enabled and refill > 0 and self._refill_task is None:
            self._refill_task = asyncio.ensure_future(self._refill(refill))

    async def _refill(self, delay):
        await asyncio.sleep(delay)
        self._refill_task = None
        if self.dump.enabled:
            await self.dump.set(enable=False)

    @beam_available.putter
    async def beam_available(self, instance, value):
        value = int(value)
        if self.dump is not None and self.dump.enabled != (value == 0):
            await self.dump.set(enable=value == 0)
        return value

    @beam_available.scan(period=0.5)
    async def beam_available(self, instance, async_lib):
        if self.dump is not None:
            await self.dump.set_state(self.current_func())

    def check_nodes(self, devices):
        """Warn about devices placed on nodes the beam map lacks."""
        if self.beam_map is None:
            return
        for key, device in devices.items():
            node = getattr(device, "beam_node", None)
            if node and node not in self.beam_map.nodes:
                print(f"Warning: {key} is on node {node!r}, not in the beam map")

    def load_detector_data(self):
        dirpath = dirname(__file__)
        print(dirpath)
        data = np.load(join(dirpath, "all_edges.npz"))
        refdata = np.load(join(dirpath, "all_ref.npz"))
        self.yspl = UnivariateSpline(data["x"], data["y"], s=0, ext=3)
        self.refspl = UnivariateSpline(refdata["x"], refdata["y"], s=0, ext=3)

    def sample_manipulator(self):
        # Profiles give the manipulator the nbs-bl role "primary_sampleholder";
        # "primary_manipulator" is never set from config but kept for callers
        if self.primary_manipulator is not None:
            return self.primary_manipulator
        return getattr(self, "primary_sampleholder", None)

    def reference_holder(self):
        """The ray-traced reference ladder (role ``reference_sampleholder``,
        e.g. ``devices.manipulator.RayMultiMesh``), or None."""
        holder = getattr(self, "reference_sampleholder", None)
        if holder is None or not hasattr(holder, "ladder_hits"):
            return None
        return holder

    def reference_yield(self, energy, fwhm=None):
        """Yield of the reference ladder positions in the beam, or None
        without a ray-traced ladder (``ref`` then reads ``all_ref``)."""
        holder = self.reference_holder()
        if holder is None:
            return None
        hits = holder.ladder_hits()
        if hits is None:
            return None
        if fwhm is None:
            fwhm = self.energy_resolution(energy)
        return holder.ladder.yield_(hits.fractions, energy, fwhm)

    def sample_yield(self, energy, fwhm=None, beam_on=True):
        """Yield of the sample in the beam, or None if no sample map applies.
        ``fwhm`` is the energy resolution, by default the slits'. Includes
        the sample's charging baseline; ``beam_on`` False reads it without
        charging the spot further."""
        manip = self.sample_manipulator()
        hits = manip.beam_hits() if hasattr(manip, "beam_hits") else None
        if hits is not None:
            return self.mixture_yield(manip, hits, energy, fwhm, beam_on)
        if manip is None or getattr(manip, "sample_map", None) is None:
            return None
        hit = manip.locate_sample()
        if hit is None:
            return None
        sample_id, sx, sy = hit
        if fwhm is None:
            fwhm = self.energy_resolution(energy)
        sample_map = manip.sample_map
        value = sample_map.spectrum(sample_id, energy, fwhm)
        scale = manip.charging_scale() if hasattr(manip, "charging_scale") else 1.0
        if scale:
            value += scale * sample_map.charging_baseline(
                sample_id, sx, sy, beam_on, energy
            )
        return value

    def mixture_yield(self, manip, hits, energy, fwhm=None, beam_on=True):
        """Yield of everything the optics' rays hit: each sample's spectrum
        (with its charging baseline at that sample's hit centroid) and the
        bare bar's, weighted by the fraction of the beam on each. Rays that
        miss the bar give nothing."""
        from .beam_on_sample import BAR

        if fwhm is None:
            fwhm = self.energy_resolution(energy)
        sample_map = getattr(manip, "sample_map", None)
        scale = manip.charging_scale() if hasattr(manip, "charging_scale") else 1.0
        value = 0.0
        for key, frac in hits.fractions.items():
            if key == BAR:
                bar = manip.bar_yield(energy) if hasattr(manip, "bar_yield") else None
                value += frac * (bar if bar is not None else float(self.yspl(energy)))
                continue
            value += frac * sample_map.spectrum(key, energy, fwhm)
            if scale:
                sx, sy = hits.centroids[key]
                value += frac * scale * sample_map.charging_baseline(
                    key, sx, sy, beam_on, energy)
        return value

    def sample_noise(self):
        """Relative noise multiplier of the sample in the beam (1 without one)."""
        manip = self.sample_manipulator()
        if manip is None or getattr(manip, "sample_map", None) is None:
            return 1.0
        sample_id = manip.current_sample()
        if sample_id is None:
            return 1.0
        return manip.sample_map.noise(sample_id)

    def energy_resolution(self, energy):
        """Mono resolution (FWHM, eV) from the slits role, or 0 without one."""
        slit = getattr(self, "slits", None)
        if slit is None or not hasattr(slit, "resolution"):
            return 0.0
        return slit.resolution(energy)

    def add_to_transmission(self, device):
        self.transmission_list.append(device)

    def current_func(self):
        # A beam dump empties the ring, which also takes out every detector
        if self.dumped():
            return 0.0
        t = (time.monotonic() - getattr(self, "_ring_t0", 0.0)) % 300
        if t < 270:
            current = 500 - 50 * t / 270
        else:
            current = 500 - 50 * (300 - t) / 30
        if getattr(self, "_refill_start", None) is not None:
            current *= self.refill_fraction()
        return current

    def intensity_func(self, position=-1):
        base = self.current_func()
        for trans_dev in self.transmission_list:
            base *= trans_dev.transmission.value
        return base

    def distance_func(self, transmission=False):
        manip = self.sample_manipulator()
        hits = manip.beam_hits() if hasattr(manip, "beam_hits") else None
        if hits is not None:
            return hits.miss if transmission else hits.hit
        if manip is not None:
            dist = manip.distance_to_beam()
        else:
            dist = 0
        if transmission:
            sgn = 1
        else:
            sgn = -1
        intensity = norm_erf(sgn * dist, 1)
        return intensity

    def configure_beamline(self):
        self.configure_gatevalves()
        self.configure_shutters()
        self.configure_apertures()
        self.configure_detectors()
        self.configure_samples()

    def configure_samples(self):
        manip = self.sample_manipulator()
        if manip is not None and hasattr(manip, "load_sample_map"):
            manip.load_sample_map(self.config_dir)
        holder = getattr(self, "reference_sampleholder", None)
        if holder is not None and hasattr(holder, "load_reference"):
            holder.load_reference(self.config_dir)

    def configure_shutters(self):
        for key, device in self.shutters.items():
            print(f"Adding {key} to transmission")
            self.add_to_transmission(device)

    def configure_apertures(self):
        for key, device in self.apertures.items():
            print(f"Adding {key} to transmission")
            self.add_to_transmission(device)

    def configure_gatevalves(self):
        for key, device in self.gatevalves.items():
            print(f"Adding {key} to transmission")
            self.add_to_transmission(device)

    def configure_detectors(self):
        pass

    def configure_motors(self):
        pass


def sim_loaders(config_file):
    """Installed packages' loader tables, under sim_conf.toml [loaders]."""
    table = loader_table()
    table.update(load_settings(config_file, sim_mode=True).get("loaders", {}))
    return table


def select_process(config, process=None):
    """The devices that run in ``process`` (``_process`` in the config), or
    with ``process`` None, the devices that name no process."""
    return {k: v for k, v in config.items() if v.get("_process") == process}


def main(argv=None):
    parser, split_args = template_arg_parser(
        desc="Simulation IOC Generator", default_prefix="SIM:"
    )
    # Create a group for startup-dir that is not required and not mutually exclusive
    parser.add_argument(
        "--startup-dir",
        help="Directory to initialize the simulation. Either this or both --device-file and --config-file must be provided, but not both.",
    )

    # Add device-file and config-file directly to the parser, not in a mutually exclusive group
    parser.add_argument(
        "--device-file",
        required=False,
        help="Location of device file. Required if --startup-dir is not provided.",
    )
    parser.add_argument(
        "--beam-map",
        help="Beam map whose IOC serves physics PVs (default: the startup "
        "dir's beam_map.toml, if it has a beam_map.sim.toml overlay)",
    )
    parser.add_argument(
        "--no-beam-map",
        action="store_true",
        help="Compute the beam in this process even if there is a beam map",
    )
    parser.add_argument(
        "--process",
        help="Run only the devices with this _process, as an extra sim "
        "process; by default run the devices that name no process",
    )
    parser.add_argument(
        "--effects",
        help="Effects file setting the sim effects' starting state (default: "
        "the startup dir's sim_effects.toml, if there is one)",
    )
    parser.add_argument(
        "--effects-preset",
        default=os.environ.get("NBS_SIM_EFFECTS_PRESET") or None,
        help="Preset from the effects file (default: $NBS_SIM_EFFECTS_PRESET, "
        "else the file's own preset)",
    )
    parser.add_argument(
        "--config-file",
        required=False,
        help="Location of simulation file. Required if --startup-dir is not provided.",
    )
    args = parser.parse_args()
    ioc_options, run_options = split_args(args)

    # Validate that either startup-dir or both device-file and config-file are provided
    if args.startup_dir:
        device_file = join(args.startup_dir, "devices.toml")
        config_file = join(args.startup_dir, "sim_conf.toml")
    elif args.device_file and args.config_file:
        device_file = args.device_file
        config_file = args.config_file
    else:
        parser.error(
            "Either --startup-dir or both --device-file and --config-file must be provided"
        )

    map_file = args.beam_map
    if map_file is None and args.startup_dir:
        candidate = join(args.startup_dir, "beam_map.toml")
        if exists(candidate) and default_overlay(candidate):
            map_file = candidate
    beam_map = None
    if map_file is not None and not args.no_beam_map:
        print(f"Reading the beam from the beam map IOC for {map_file}")
        beam_map = load_map(map_file)

    config = generate_device_config(
        device_file,
        config_file,
        translation_dict=sim_loaders(config_file),
        sim_mode=True,
    )
    config = select_process(config, args.process)
    effects_file = args.effects
    if effects_file is None and args.startup_dir:
        candidate = join(args.startup_dir, "sim_effects.toml")
        if exists(candidate):
            effects_file = candidate
    effects_settings, effects_presets = {}, {}
    if effects_file is not None:
        print(f"Sim effects from {effects_file}")
        data = read_effects_file(effects_file)
        effects_settings = resolve_effects(data, args.effects_preset, effects_file)
        effects_presets = file_presets(data, effects_file)
    elif args.effects_preset:
        parser.error(f"--effects-preset {args.effects_preset} needs an effects file")
    if args.process:
        print(f"Sim process {args.process}: {', '.join(config) or 'no devices'}")
    ioc = Beamline(
        config=config,
        config_dir=dirname(config_file),
        beam_map=beam_map,
        process=args.process,
        effects_settings=effects_settings,
        effects_presets=effects_presets,
        **ioc_options,
    )
    pvdb = dict(ioc.pvdb)
    if args.process:
        # The main process serves the beamline's own PVs
        pvdb.pop(ioc.beam_available.pvname)

    run(pvdb, **run_options)


if __name__ == "__main__":
    main()
