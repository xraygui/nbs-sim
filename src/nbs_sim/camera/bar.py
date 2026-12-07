"""
Render a sample camera's view of the sample bar.

The camera is fixed to the chamber and aimed at ``aim_mm``, by default
where the beam meets the sample. Chamber coordinates are the nbs-bl
manipulator axes with the motor offset taken out, as in ``beam_on_sample``:
the beam axis (beam x = y = 0) runs along +y through the origin, the
sample plane, and ``BeamTarget.frame`` gives which axis is outboard. A
motor position (x, y, z, r) puts that bar point at the origin, so a sample
move (nbs-bl puts the sample's centre, on the bar face, at the motor
position) brings the face to the origin: for the standard bar at r = 90
that is motor y = -12.25. At motor y = 0 the rotation axis is at the origin
instead and the beam meets the face 12.25 mm upstream of the aim.

Up is physical, not the beam frame's y: the manipulator hangs from its
flange above the beam spot, so up is +z, toward the attachment point
(nbs-bl puts the bar's free end at lower z). Increasing motor z then moves
the bar down, as claude-pods' manipulator does.

The camera sits ``distance_mm`` from the aim point, raised by
``elevation_deg`` above the horizontal (so it looks down at the bar) and
turned ``azimuth_deg`` from the upstream direction toward outboard, so it
sees the face the beam meets at an angle. Image up is the chamber's up as
seen by the camera.

The scene is the bar's six faces and each sample's rectangle, as flat
quads. A bar point is moved into the chamber as the exact inverse of
``BeamTarget._rays_in_manip``: misalignment forward, rotate by +r, subtract
the motor position. Each quad is shaded flat (Lambert, with the light
along the camera's view direction), so a face seen square-on is brightest.
The signal is ``albedo * cos(angle) * counts_full * exposure_s`` per pixel
(``counts_full`` is counts per second at albedo 1, seen square-on),
then dark, shot and read noise as for the screen cameras.
"""

from __future__ import annotations

import math
import zlib
from dataclasses import dataclass, field
from os.path import dirname, isabs, join

import numpy as np

from ..beam_on_sample import BeamTarget, parse_beam_frame
from .render import add_noise

try:
    import tomllib
except ModuleNotFoundError:  # Python < 3.11
    import tomli as tomllib

BAR_ALBEDO = 0.35
SAMPLE_LIFT = 0.01  # mm: samples are drawn this far off the bar face, above z-fighting
NEAR = 1.0          # mm: geometry nearer the camera than this is clipped

# corners of the bar's 6 faces, as indices into the 8 corners of its box
_BOX_FACES = np.array([
    [0, 1, 3, 2], [4, 6, 7, 5],  # -bar x, +bar x
    [0, 4, 5, 1], [2, 3, 7, 6],  # free end (bar y = 0), attachment end
    [0, 2, 6, 4], [1, 5, 7, 3],  # -bar z, +bar z
])


@dataclass
class BarCameraSpec:
    name: str
    cam_prefix: str          # pvaDriver IOC prefix of the cam plugin
    image_pv: str            # PVA name the bridge serves
    motor_pvs: dict = field(default_factory=dict)  # manipulator x, y, z, r readbacks
    sim_conf: str = ""       # sim_conf.toml with the manipulator's sample_file
    device: str = "manipulator"
    aim_mm: tuple = (0.0, 0.0, 0.0)  # chamber point at the image centre: the sample plane on the beam
    distance_mm: float = 150.0
    elevation_deg: float = 45.0  # down from horizontal
    azimuth_deg: float = 30.0    # from upstream toward outboard; not 45: two faces would shade alike
    fov_deg: float = 30.0        # horizontal
    nx: int = 640
    ny: int = 480
    dark: float = 50.0
    read_noise: float = 3.0
    shot_noise: bool = True
    counts_full: float = 2.0e5   # counts/s at albedo 1, face seen square-on


def sample_albedo(sample_id):
    """A sample's fixed albedo, brighter than the bar and distinct per id."""
    return 0.45 + 0.4 * ((zlib.crc32(str(sample_id).encode()) % 1000) / 1000)


def _homogeneous(m, pts):
    return pts @ m[:3, :3].T + m[:3, 3]


class BarScene:
    """The bar and its samples as quads, from a ``BeamTarget``."""

    def __init__(self, target: BeamTarget):
        self.target = target
        a, b = target.half
        box = np.array([[x, y, z] for x in (-a, a) for y in (0.0, target.length)
                        for z in (-b, b)])
        bar = _homogeneous(np.linalg.inv(target.bar_inv), box)[_BOX_FACES]
        quads, albedo = [bar], [np.full(len(bar), BAR_ALBEDO)]
        for inv, (hw, hh), sid in zip(target.sample_inv, target.sample_half, target.ids):
            rect = np.array([[-hw, -hh, SAMPLE_LIFT], [hw, -hh, SAMPLE_LIFT],
                             [hw, hh, SAMPLE_LIFT], [-hw, hh, SAMPLE_LIFT]])
            quads.append(_homogeneous(np.linalg.inv(inv), rect)[None])
            albedo.append([sample_albedo(sid)])
        self._ideal = np.concatenate(quads)  # (n, 4, 3), ideal-bar manipulator coords
        self._albedo = np.concatenate(albedo).astype(float)

    @classmethod
    def from_sim_conf(cls, path, device="manipulator", basedir=None):
        """The scene of ``[devices][device]`` in a sim_conf.toml: its
        ``sample_file`` (relative to ``basedir``, default the TOML's
        directory), ``misalignment`` and ``beam_frame``. No sample file
        gives the bare bar."""
        from ..samples import SampleMap

        with open(path, "rb") as f:
            entry = tomllib.load(f).get("devices", {}).get(device, {})
        mis = entry.get("misalignment")
        frame = entry.get("beam_frame")
        sample_file = entry.get("sample_file")
        if not sample_file:
            return cls(BeamTarget.bare_bar(misalignment=mis, beam_frame=frame))
        if not isabs(sample_file):
            sample_file = join(dirname(path) if basedir is None else basedir, sample_file)
        smap = SampleMap(sample_file, misalignment=mis)
        return cls(BeamTarget.from_sample_map(smap, frame))

    def quads(self, motor):
        """``(corners (n, 4, 3), albedo (n,))`` in chamber coordinates at
        motor position (x, y, z, r): the bar's 6 faces, then one per sample."""
        x, y, z, r = motor
        p = self._ideal.reshape(-1, 3)
        if self.target.mis is not None:  # ideal bar -> true bar
            mrot, attach, shift = self.target.mis
            p = (p - attach) @ mrot.T + attach + shift
        phi = math.radians(r)
        c, s = math.cos(phi), math.sin(phi)
        rot = np.array([[c, -s, 0.0], [s, c, 0.0], [0.0, 0.0, 1.0]])
        p = p @ rot.T - np.array([x, y, z], dtype=float)
        return p.reshape(self._ideal.shape), self._albedo.copy()


def camera_axes(spec, frame=None):
    """Camera position, and unit right, up and forward vectors, in chamber
    coordinates. ``frame`` is ``BeamTarget.frame`` (default beam frame)."""
    (ix, sx), _ = frame or parse_beam_frame(None)
    outboard = np.zeros(3)
    outboard[ix] = sx
    up = np.array([0.0, 0.0, 1.0])  # toward the flange: the bar hangs down from it
    upstream = np.array([0.0, -1.0, 0.0])  # rays travel +y
    az, el = math.radians(spec.azimuth_deg), math.radians(spec.elevation_deg)
    horiz = math.cos(az) * upstream + math.sin(az) * outboard
    offset = math.cos(el) * horiz + math.sin(el) * up
    pos = np.asarray(spec.aim_mm, dtype=float) + spec.distance_mm * offset
    fwd = -offset / np.linalg.norm(offset)
    right = np.cross(fwd, up)
    right /= np.linalg.norm(right)
    return pos, right, np.cross(right, fwd), fwd


def _focal_px(spec):
    return (spec.nx / 2) / math.tan(math.radians(spec.fov_deg) / 2)


def project(points, spec, frame=None):
    """``(col, row, depth)`` of chamber ``points`` (n, 3) on the sensor;
    depth (mm along the view axis) <= 0 is behind the camera."""
    pos, right, up, fwd = camera_axes(spec, frame)
    rel = np.asarray(points, dtype=float) - pos
    depth = rel @ fwd
    f = _focal_px(spec)
    with np.errstate(divide="ignore", invalid="ignore"):
        col = (spec.nx - 1) / 2 + f * (rel @ right) / depth
        row = (spec.ny - 1) / 2 - f * (rel @ up) / depth
    return col, row, depth


def _clip_near(tri):
    """The part of triangle ``tri`` (3, 3; camera x, y, depth) in front of
    the near plane, as a polygon (list of vertices)."""
    out = []
    for i in range(3):
        a, b = tri[i], tri[(i + 1) % 3]
        if a[2] >= NEAR:
            out.append(a)
        if (a[2] >= NEAR) != (b[2] >= NEAR):
            t = (NEAR - a[2]) / (b[2] - a[2])
            out.append(a + t * (b - a))
    return out


def _fill(tri, value, index, signal, quad, inv_depth, f):
    """Z-buffered flat fill of a camera-space triangle (all depth >= NEAR)
    with ``value``, recording ``index`` in ``quad``."""
    ny, nx = signal.shape
    col = (nx - 1) / 2 + f * tri[:, 0] / tri[:, 2]
    row = (ny - 1) / 2 - f * tri[:, 1] / tri[:, 2]
    c0, c1 = max(int(math.ceil(col.min())), 0), min(int(math.floor(col.max())), nx - 1)
    r0, r1 = max(int(math.ceil(row.min())), 0), min(int(math.floor(row.max())), ny - 1)
    if c0 > c1 or r0 > r1:
        return
    (xa, xb, xc), (ya, yb, yc) = col, row
    area = (xb - xa) * (yc - ya) - (xc - xa) * (yb - ya)
    if abs(area) < 1e-12:
        return
    cc, rr = np.meshgrid(np.arange(c0, c1 + 1), np.arange(r0, r1 + 1))
    # barycentric weights of each pixel centre
    wa = ((xb - cc) * (yc - rr) - (xc - cc) * (yb - rr)) / area
    wb = ((xc - cc) * (ya - rr) - (xa - cc) * (yc - rr)) / area
    wc = 1.0 - wa - wb
    eps = -1e-9
    inside = (wa >= eps) & (wb >= eps) & (wc >= eps)
    if not inside.any():
        return
    iz = 1.0 / tri[:, 2]  # 1/depth is linear in screen space
    z = wa * iz[0] + wb * iz[1] + wc * iz[2]
    win = signal[r0:r1 + 1, c0:c1 + 1]
    zbuf = inv_depth[r0:r1 + 1, c0:c1 + 1]
    front = inside & (z > zbuf)
    win[front] = value
    quad[r0:r1 + 1, c0:c1 + 1][front] = index
    zbuf[front] = z[front]


def rasterise(scene, motor, spec):
    """Per pixel, the noise-free brightness (0-1: albedo times the cosine
    between the face and the view direction, 0 off the bar) and the index of
    the quad drawn there (as in ``scene.quads``; -1 off the bar)."""
    corners, albedo = scene.quads(motor)
    pos, right, up, fwd = camera_axes(spec, scene.target.frame)
    cam = (corners - pos) @ np.column_stack([right, up, fwd])  # (n, 4, 3)
    normals = np.cross(corners[:, 1] - corners[:, 0], corners[:, 3] - corners[:, 0])
    normals /= np.linalg.norm(normals, axis=1, keepdims=True)
    lambert = np.abs(normals @ fwd)
    signal = np.zeros((spec.ny, spec.nx))
    index = np.full(signal.shape, -1)
    inv_depth = np.zeros_like(signal)  # 0 = nothing drawn yet (infinitely far)
    f = _focal_px(spec)
    for i, (quad, value) in enumerate(zip(cam, albedo * lambert)):
        for tri in (quad[[0, 1, 2]], quad[[0, 2, 3]]):
            if tri[:, 2].max() < NEAR:
                continue
            poly = _clip_near(tri)
            for k in range(1, len(poly) - 1):
                _fill(np.array([poly[0], poly[k], poly[k + 1]]), value, i,
                      signal, index, inv_depth, f)
    return signal, index


def render_bar(scene, motor, spec, exposure_s, rng=None):
    """A uint16 (ny, nx) frame of the bar at motor position (x, y, z, r)."""
    signal = np.zeros((spec.ny, spec.nx))
    if exposure_s > 0:
        signal = rasterise(scene, motor, spec)[0] * spec.counts_full * exposure_s
    return add_noise(signal, spec, rng)
