"""
Render a camera frame from the rays on a screen.

The rays are in the screen's own frame (x across, y up, mm), as the optics
IOC publishes them at a screen element or the sim multimesh publishes them
on its phosphor. Pixel (col, row) of the sensor sees::

    col = (nx - 1) / 2 + (x - centre_x) / pixel_mm
    row = (ny - 1) / 2 - (y - centre_y) / pixel_mm      # beam-up is image-up

then ``flip_x`` / ``flip_y`` mirror the image. The signal is the ray weight
(fraction of the source) per pixel times ``counts_per_unit``, the exposure
and ``scale`` (ring current, path clear, screen visible), blurred by the
phosphor (``blur_mm``), plus ``dark``, shot and read noise, clipped to
16 bits.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
from scipy.ndimage import gaussian_filter

MAX_COUNTS = 65535


@dataclass
class CameraSpec:
    name: str
    cam_prefix: str           # pvaDriver IOC prefix of the cam plugin, e.g. "NBS_SIM:fs1_cam:cam1:"
    image_pv: str             # PVA name the bridge serves (the IOC's pvaDriver PvName)
    rays_pv: str              # CA rays on the screen, flat 5-tuples
    visible_when: dict | None = None  # {"pv": ..., "eq": value}: dark frames otherwise
    path_clear_pv: str | None = None  # beam map {node}:PathClear
    current_pv: str | None = None     # ring current, mA
    nx: int = 640
    ny: int = 480
    pixel_mm: float = 0.01
    centre_mm: tuple = field(default=(0.0, 0.0))
    flip_x: bool = False
    flip_y: bool = False
    blur_mm: float = 0.02
    counts_per_unit: float = 2.0e7
    dark: float = 50.0
    read_noise: float = 3.0
    shot_noise: bool = True
    ref_current_ma: float = 400.0


def render(rays, spec, exposure_s, scale=1.0, rng=None):
    """A uint16 (ny, nx) frame of ``rays`` (``beam_on_sample.Rays`` or None)."""
    signal = np.zeros((spec.ny, spec.nx))
    if rays is not None and len(rays.w) and scale > 0 and exposure_s > 0:
        cx, cy = spec.centre_mm
        col = (spec.nx - 1) / 2 + (np.asarray(rays.x) - cx) / spec.pixel_mm
        row = (spec.ny - 1) / 2 - (np.asarray(rays.y) - cy) / spec.pixel_mm
        signal, _, _ = np.histogram2d(
            row, col, bins=(spec.ny, spec.nx),
            range=((-0.5, spec.ny - 0.5), (-0.5, spec.nx - 0.5)), weights=rays.w)
        signal *= spec.counts_per_unit * exposure_s * scale
        if spec.blur_mm > 0:
            signal = gaussian_filter(signal, spec.blur_mm / spec.pixel_mm, mode="constant")
    if spec.flip_x:
        signal = signal[:, ::-1]
    if spec.flip_y:
        signal = signal[::-1, :]
    return add_noise(signal, spec, rng)


def add_noise(signal, spec, rng=None):
    """Shot noise on ``signal`` (counts), then ``spec.dark`` and read noise,
    as a uint16 frame."""
    noisy = spec.shot_noise or spec.read_noise > 0
    if noisy and rng is None:
        rng = np.random.default_rng()
    if spec.shot_noise:
        signal = rng.poisson(np.clip(signal, 0, None)).astype(float)
    signal = signal + spec.dark
    if spec.read_noise > 0:
        signal = signal + rng.normal(0.0, spec.read_noise, signal.shape)
    return np.clip(np.rint(signal), 0, MAX_COUNTS).astype(np.uint16)
