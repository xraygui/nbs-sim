from .motors import FakeMotor, FakeFMBOMotor
import asyncio
import json
import logging

from caproto import ChannelType
from caproto.server import PVGroup, SubGroup, pvproperty
from nbs_bl.geometry.frames import make_regular_polygon
from nbs_bl.geometry.linalg import vec
import numpy as np
from os.path import isabs, join

from ..effects import Effect, Param
from ..samples import norm_erf

log = logging.getLogger(__name__)


def misalignment_affine(misalignment, attachment_z=464):
    """``(rot, attach, shift)`` of ``bar_misalignment``: a true-bar point is
    ``attach + rot @ (p - attach) + shift`` for an ideal-bar point ``p``."""
    m = {k: float(misalignment.get(k, 0)) for k in ("x", "y", "angle", "tilt_x", "tilt_y")}
    a, tx, ty = (np.radians(m[k]) for k in ("angle", "tilt_x", "tilt_y"))
    rz = np.array([[np.cos(a), -np.sin(a), 0], [np.sin(a), np.cos(a), 0], [0, 0, 1]])
    rx = np.array([[1, 0, 0], [0, np.cos(tx), -np.sin(tx)], [0, np.sin(tx), np.cos(tx)]])
    ry = np.array([[np.cos(ty), 0, np.sin(ty)], [0, 1, 0], [-np.sin(ty), 0, np.cos(ty)]])
    rot = rx @ ry @ rz
    attach = np.array([0.0, 0.0, attachment_z])
    shift = np.array([m["x"], m["y"], 0.0])
    return rot, attach, shift


def bar_misalignment(misalignment, attachment_z=464):
    """
    A rigid misalignment of the sample bar, as a pair of functions.

    Points are in nbs-bl manipulator coordinates: the motor (x, y, z) that
    puts the point in the beam at r = 0, with the bar hanging from the
    attachment point (0, 0, attachment_z) on the rotation axis.

    Parameters
    ----------
    misalignment : dict
        Any of ``x``, ``y`` (mm, shift of the whole bar off the rotation
        axis), ``angle`` (degrees, rotation of the bar about its own long
        axis, i.e. on its mount), ``tilt_x``, ``tilt_y`` (degrees, rotation
        about the x and y axes through the attachment point). Missing keys
        are 0.

    Returns
    -------
    forward, inverse : callable
        Map a point on the ideal bar to the true bar, and back.
    """
    rot, attach, shift = misalignment_affine(misalignment, attachment_z)

    def forward(p):
        return attach + rot @ (np.asarray(p, dtype=float) - attach) + shift

    def inverse(q):
        return attach + rot.T @ (np.asarray(q, dtype=float) - shift - attach)

    return forward, inverse


class RayBundleMixin:
    """Subscribes to the optics IOC's ray bundle PV ``self.beam_rays`` and
    keeps the latest bundle in ``self._rays`` (a ``beam_on_sample.Rays``,
    with ``seq`` counting updates), or None while disconnected."""

    beam_rays = None
    _rays = None
    _rays_task = None

    def _start_rays(self):
        """Subscribe to ``beam_rays`` once, from the running event loop."""
        if self.beam_rays and self._rays_task is None:
            self._rays_task = asyncio.get_running_loop().create_task(self._watch_rays())

    async def _watch_rays(self):
        from ..beam_on_sample import Rays
        from ..sdk import _context

        seq = 0
        ctx = _context()
        try:
            async for event, context, data in ctx.monitor(
                self.beam_rays, data_type=ChannelType.DOUBLE
            ):
                if event == "connection":
                    if data != "connected":
                        self._rays = None  # back to the 1 mm beam
                        log.warning("%s disconnected", self.beam_rays)
                    else:
                        log.info("%s connected", self.beam_rays)
                    continue
                seq += 1
                self._rays = Rays.from_flat(data.data, seq=seq)
        except Exception:
            log.exception("Watching %s failed", self.beam_rays)
            self._rays = None


class ManipulatorBase(RayBundleMixin, PVGroup):
    """
    A fake 4-axis manipulator
    """

    geometry = make_regular_polygon(24.5, 215, 4)
    origin = vec(0, 0, 464, 0)

    # For a beam map node at the sample, so detectors downstream see the
    # beam the sample lets through.
    transmission = pvproperty(
        value=1.0, dtype=float, read_only=True,
        doc="Fraction of the beam that passes the sample bar",
    )

    @transmission.scan(period=0.2)
    async def transmission(self, instance, async_lib):
        self._start_rays()
        hits = self.beam_hits()
        if hits is not None:
            await instance.write(value=float(hits.miss))
        else:
            await instance.write(value=float(norm_erf(self.distance_to_beam(), 1)))

    # The sample model for devices in other processes (nbs_sim.sdk.SampleInput)
    overlap = pvproperty(
        value=0.0, dtype=float, read_only=True, name="Sim:Overlap",
        doc="Fraction of the beam that hits the sample bar",
    )
    sample_id = pvproperty(
        value="", dtype=ChannelType.STRING, read_only=True, name="Sim:SampleID",
        doc="Id of the sample in the beam (the largest share), or empty",
    )
    # A char array, not reported as a string: a DBR_STRING would cut the JSON
    # at 40 characters.
    fractions = pvproperty(
        value="{}", dtype=ChannelType.CHAR, max_length=2048, read_only=True,
        name="Sim:Fractions",
        doc="JSON: fraction of the beam on each sample and the bar (from the "
            "optics ray bundle; {} without it)",
    )

    @overlap.scan(period=0.2)
    async def overlap(self, instance, async_lib):
        self._start_rays()
        hits = self.beam_hits()
        if hits is not None:
            await instance.write(value=float(hits.hit))
            text = json.dumps({k: round(v, 4) for k, v in sorted(hits.fractions.items())})
        else:
            await instance.write(value=float(norm_erf(-self.distance_to_beam(), 1)))
            text = "{}"
        if text != self.fractions.value:
            await self.fractions.write(text)
        sample = self.current_sample() or ""
        if sample != self.sample_id.value:
            await self.sample_id.write(sample)

    def distance_to_beam(self):
        mp = (
            self.x.true_position(),
            self.y.true_position(),
            self.z.true_position(),
            self.r.true_position(),
        )
        beam_pos = tuple(x - ox for x, ox in zip(mp, self.origin))
        distances = [side.distance_to_beam(*beam_pos) for side in self.geometry]
        return np.min(distances)

    def motor_position(self):
        return tuple(
            m.true_position()
            for m in (self.x, self.y, self.z, self.r)
        )

    def __init__(
        self,
        prefix,
        parent=None,
        sample_file=None,
        misalignment=None,
        charging=None,
        beam_rays=None,
        beam_frame=None,
        bar_spectrum=None,
        **kwargs,
    ):
        super().__init__(prefix, parent=parent)
        self.sample_file = sample_file
        self.charging = charging
        # The optics IOC's ray bundle at the sample (e.g.
        # "NBS_OPTICS:sample:Rays"): with it, overlap, transmission, the
        # sample in the beam and the sample current come from where the rays
        # land (nbs_sim.beam_on_sample) instead of a 1 mm beam at the origin.
        self.beam_rays = beam_rays
        self.beam_frame = beam_frame
        self.bar_spectrum = bar_spectrum
        self.bar_spline = None
        self._rays = None
        self._rays_task = None
        self._target = None
        self._hits_cache = (None, None)
        self.sample_map = None
        self.misalignment = misalignment
        if misalignment:
            self.geometry = self._misaligned_geometry(misalignment)
        self.sim_effects = []
        self.charging_effect = None
        if sample_file is not None:
            self.charging_effect = Effect(
                "charging",
                "Samples with a charging column build up a charging baseline "
                "under the beam; off means no baseline",
                params=[Param("scale", 1.0, "", "Multiplies every sample's "
                              "charging strength", min=0)],
                default_enable=True,
            )
            self.sim_effects.append(self.charging_effect)

    def charging_scale(self):
        """Factor on the samples' charging baseline: 0 with charging off."""
        effect = self.charging_effect
        if effect is None:
            return 1.0
        return effect.get("scale") if effect.enabled else 0.0

    def _misaligned_geometry(self, misalignment, width=24.5, length=215):
        """The bar from make_regular_polygon, moved by bar_misalignment."""
        az = self.origin[2]
        forward, _ = bar_misalignment(misalignment, az)
        # make_regular_polygon's first side, in its own coordinates (x and z
        # flipped from manipulator coordinates, z measured down from the
        # attachment point)
        p1 = vec(width / 2.0, width / 2.0, length)
        points = (p1, p1 + vec(0, 0, -1), p1 + vec(0, -1, 0))

        def to_manip(g):
            return np.array([-g[0], g[1], az - g[2]])

        def from_manip(c):
            return vec(-c[0], c[1], az - c[2])

        moved = tuple(from_manip(forward(to_manip(p))) for p in points)
        print(f"Misaligned sample bar: {misalignment}")
        return make_regular_polygon(width, length, 4, points=moved)

    def load_sample_map(self, basedir=""):
        """Load ``sample_file`` and ``bar_spectrum`` (relative paths are taken
        from ``basedir``)."""
        if self.bar_spectrum:
            from scipy.interpolate import UnivariateSpline

            bpath = self.bar_spectrum if isabs(self.bar_spectrum) else join(basedir, self.bar_spectrum)
            data = np.loadtxt(bpath, delimiter=",", skiprows=1)
            self.bar_spline = UnivariateSpline(data[:, 0], data[:, 1], s=0, ext=3)
            print(f"Bar spectrum {bpath}")
        if self.sample_file is None:
            return
        from ..samples import SampleMap

        path = self.sample_file
        if not isabs(path):
            path = join(basedir, path)
        print(f"Loading sample map {path}")
        self.sample_map = SampleMap(
            path, misalignment=self.misalignment, charging=self.charging
        )
        self._target = None

    def beam_target(self):
        """The bar (and samples) as surfaces for rays, built once."""
        if self._target is None:
            from ..beam_on_sample import BeamTarget

            if self.sample_map is not None:
                self._target = BeamTarget.from_sample_map(self.sample_map, self.beam_frame)
            else:
                self._target = BeamTarget.bare_bar(
                    misalignment=self.misalignment, beam_frame=self.beam_frame)
        return self._target

    def beam_hits(self):
        """Where the optics' rays land (``beam_on_sample.Hits``), or None
        without a ray bundle. Cached per motor position and bundle."""
        rays = self._rays
        if rays is None:
            return None
        key = (self.motor_position(), rays.seq)
        if self._hits_cache[0] != key:
            self._hits_cache = (key, self.beam_target().hits(rays, key[0]))
        return self._hits_cache[1]

    def bar_yield(self, energy):
        """Yield of the bare bar (``bar_spectrum``), or None if not set."""
        if self.bar_spline is None:
            return None
        return float(self.bar_spline(energy))

    def current_sample(self):
        """Id of the sample in the beam, or None if there is no map or no sample."""
        hits = self.beam_hits()
        if hits is not None:
            return hits.dominant_sample()
        if self.sample_map is None:
            return None
        return self.sample_map.sample_at(*self.motor_position())

    def locate_sample(self):
        """(sample_id, sx, sy) of the sample in the beam and the beam's
        position on it, or None."""
        if self.sample_map is None:
            return None
        return self.sample_map.locate(*self.motor_position())


class Manipulator(ManipulatorBase):
    x = SubGroup(FakeMotor, velocity=2, precision=3, prefix="SampX}Mtr")
    y = SubGroup(FakeMotor, velocity=2, precision=3, prefix="SampY}Mtr")
    z = SubGroup(FakeMotor, velocity=2, precision=3, prefix="SampZ}Mtr")
    r = SubGroup(FakeMotor, velocity=2, precision=3, prefix="SampTh}Mtr")


class ManipulatorRSOXS(ManipulatorBase):
    x = SubGroup(FakeFMBOMotor, velocity=2, precision=3, prefix="X}Mtr")
    y = SubGroup(FakeFMBOMotor, velocity=2, precision=3, prefix="Y}Mtr")
    z = SubGroup(FakeFMBOMotor, velocity=2, precision=3, prefix="Z}Mtr")
    r = SubGroup(FakeFMBOMotor, velocity=2, precision=3, prefix="Yaw}Mtr")

class ManipulatorNEXAFS(ManipulatorBase):
    x = SubGroup(FakeMotor, velocity=2, precision=3, prefix="SampX}Mtr")
    y = SubGroup(FakeMotor, velocity=2, precision=3, prefix="SampY}Mtr")
    z = SubGroup(FakeMotor, velocity=2, precision=3, prefix="SampZ}Mtr")
    r = SubGroup(FakeMotor, velocity=2, precision=3, prefix="SampRot}Mtr")


class MultiMesh(PVGroup):
    """
    A fake 1-axis manipulator
    """

    x = SubGroup(FakeMotor, velocity=10.0, precision=3, prefix="MMesh}Mtr")

    def __init__(self, prefix, parent=None, **kwargs):
        super().__init__(prefix, parent=parent)


MAX_PHOSPHOR_RAYS = 50000


class RayMultiMesh(RayBundleMixin, MultiMesh):
    """
    The multimesh reference ladder, ray traced (``nbs_sim.ladder``).

    ``reference_file`` is the ladder table (``nbs-sim-refspectra``) and
    ``beam_rays`` the optics ray bundle at the ladder (e.g.
    ``NBS_OPTICS:multimesh:Rays``). Serves the fraction of the beam that
    passes (``transmission``, for the beam map overlay), what it hits
    (``Sim:Overlap``, ``Sim:SampleID``, ``Sim:Fractions`` by position name)
    and the rays on the phosphor (``Phosphor:Rays``, ``Phosphor:RaysCount``,
    for the camera bridge), every 0.2 s. The sim beamline's ``ref``
    detector reads the mixture of reference spectra through
    ``Beamline.reference_yield``. Before a bundle arrives a pencil beam
    stands in. ``initial_position`` (mm) is where the motor starts.
    """

    transmission = pvproperty(
        value=1.0, dtype=float, read_only=True,
        doc="Fraction of the beam that passes the ladder",
    )
    overlap = pvproperty(
        value=0.0, dtype=float, read_only=True, name="Sim:Overlap",
        doc="Fraction of the beam on a ladder position",
    )
    sample_id = pvproperty(
        value="", dtype=ChannelType.STRING, read_only=True, name="Sim:SampleID",
        doc="Name of the position with the largest share of the beam, or empty",
    )
    fractions = pvproperty(
        value="{}", dtype=ChannelType.CHAR, max_length=2048, read_only=True,
        name="Sim:Fractions",
        doc="JSON: fraction of the beam on each position, by name",
    )
    phosphor_rays = pvproperty(
        value=[0.0] * 5, dtype=float, max_length=5 * MAX_PHOSPHOR_RAYS,
        read_only=True, name="Phosphor:Rays",
        doc="Rays on the phosphor: flat 5-tuples (x mm, x' mrad, y mm, y' mrad, w), "
            "x across and y along the ladder from the phosphor's centre",
    )
    phosphor_count = pvproperty(
        value=0, dtype=int, read_only=True, name="Phosphor:RaysCount",
        doc="Number of rays in Phosphor:Rays",
    )

    def __init__(self, prefix, parent=None, reference_file=None, beam_rays=None,
                 initial_position=None, **kwargs):
        super().__init__(prefix, parent=parent, **kwargs)
        # The ladder's positions run to 153 mm; start on a position, not the
        # frame (motor 0 puts half the beam on it)
        self.x.defaults["user_limits"] = (0.0, 160.0)
        if initial_position is not None:
            self.x.initial_value = float(initial_position)
        self.reference_file = reference_file
        self.beam_rays = beam_rays
        self.ladder = None
        self._rays = None
        self._rays_task = None
        self._hits_cache = (None, None)
        self._written_key = None
        self._truncated = False

    def load_reference(self, basedir=""):
        """Load ``reference_file`` (relative paths are taken from ``basedir``)."""
        if not self.reference_file:
            return
        from ..ladder import Ladder

        path = self.reference_file
        if not isabs(path):
            path = join(basedir, path)
        print(f"Loading multimesh references {path}")
        self.ladder = Ladder.from_csv(path)
        self._hits_cache = (None, None)

    def ladder_hits(self):
        """``ladder.LadderHits`` for the current motor position and bundle,
        cached; None without a ladder."""
        if self.ladder is None:
            return None
        from ..beam_on_sample import Rays

        rays = self._rays
        if rays is None:
            rays = Rays(*(np.zeros(1) for _ in range(4)), np.ones(1), seq=-1)
        key = (self.x.true_position(), rays.seq)
        if self._hits_cache[0] != key:
            self._hits_cache = (key, self.ladder.hits(rays, key[0]))
        return self._hits_cache[1]

    async def update_beam_pvs(self):
        hits = self.ladder_hits()
        if hits is None:
            return
        await self.transmission.write(value=float(hits.transmission))
        await self.overlap.write(value=float(sum(hits.fractions.values())))
        names = {self.ladder.position_name(k): round(v, 4)
                 for k, v in sorted(hits.fractions.items())}
        text = json.dumps(names)
        if text != self.fractions.value:
            await self.fractions.write(text)
        dom = hits.dominant()
        name = self.ladder.position_name(dom) if dom is not None else ""
        if name != self.sample_id.value:
            await self.sample_id.write(name)
        key = self._hits_cache[0]
        if key != self._written_key:
            self._written_key = key
            await self._write_phosphor(hits.phosphor)

    async def _write_phosphor(self, rays):
        if rays is None or len(rays.w) == 0:
            await self.phosphor_count.write(0)
            await self.phosphor_rays.write([0.0] * 5)
            return
        n = len(rays.w)
        if n > MAX_PHOSPHOR_RAYS:
            if not self._truncated:
                log.warning("Phosphor:Rays: %d rays, publishing the first %d",
                            n, MAX_PHOSPHOR_RAYS)
                self._truncated = True
            n = MAX_PHOSPHOR_RAYS
        flat = np.column_stack([rays.x, rays.xp, rays.y, rays.yp, rays.w])[:n].ravel()
        await self.phosphor_count.write(n)
        await self.phosphor_rays.write(flat.tolist())

    @transmission.scan(period=0.2)
    async def transmission(self, instance, async_lib):
        self._start_rays()
        await self.update_beam_pvs()
