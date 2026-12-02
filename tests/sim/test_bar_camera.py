"""The simulated sample camera's view of the bar (nbs_sim.camera.bar)."""

import time

import numpy as np
import pytest

from nbs_sim.beam_on_sample import BeamTarget, Rays, global_matrix
from nbs_sim.camera.bar import BarCameraSpec, BarScene, project, rasterise, render_bar
from nbs_sim.samples import SampleMap

# side 1 faces upstream (toward the camera) at r = 90; samples at bar y 15-55
CSV = """sample_id, sample_name, side, x1, y1, x2, y2, spectrum, signal_scale, noise, charging, description
A, sample_a, 1, 7.25, 15, 17.25, 25, flat.csv, 1.0, 1, 0, a
B, sample_b, 1, 7.25, 45, 17.25, 55, flat.csv, 1.0, 1, 0, b
C, sample_c, 2, 7.25, 15, 17.25, 25, flat.csv, 1.0, 1, 0, c
"""
Y = -12.25  # at r = 90, puts side 1 (the face toward the beam) in the sample plane, as a sample move does
MOTOR = (0.0, Y, 280.0, 90.0)  # sample A near the beam
EXPOSURE = 0.5


def write_samples(d):
    (d / "flat.csv").write_text("energy,yield\n200,1\n300,1\n400,1\n500,1\n")
    path = d / "samples.csv"
    path.write_text(CSV)
    return path


@pytest.fixture
def sample_file(tmp_path):
    return write_samples(tmp_path)


@pytest.fixture
def scene(sample_file):
    return BarScene(BeamTarget.from_sample_map(SampleMap(str(sample_file))))


def spec(**kw):
    base = dict(name="bar_cam", cam_prefix="SIM:bar_cam:cam1:", image_pv="SIM:bar:Image",
                motor_pvs={"x": "X", "y": "Y", "z": "Z", "r": "R"}, sim_conf="sim_conf.toml")
    base.update(kw)
    return BarCameraSpec(**base)


def quiet(**kw):
    return spec(shot_noise=False, read_noise=0.0, **kw)


def bright(frame, s):
    return frame > s.dark + 10


def centroid(frame, s):
    rows, cols = np.nonzero(bright(frame, s))
    return rows.mean(), cols.mean()


def test_frame_shape_and_dtype(scene):
    frame = render_bar(scene, MOTOR, spec(), EXPOSURE, rng=np.random.default_rng(0))
    assert frame.shape == (480, 640)
    assert frame.dtype == np.uint16


def test_bar_fills_part_of_the_frame(scene):
    s = quiet()
    frac = bright(render_bar(scene, MOTOR, s, EXPOSURE), s).mean()
    assert 0.05 < frac < 0.8


def test_moving_x_shifts_bar_sideways(scene):
    s = quiet()
    cols = [centroid(render_bar(scene, (x, Y, 280, 90), s, EXPOSURE), s)[1]
            for x in (-2.5, -1.25, 0.0, 1.25, 2.5)]
    steps = np.diff(cols)
    assert np.all(steps > 0) or np.all(steps < 0)
    assert abs(cols[-1] - cols[0]) > 20


def test_moving_z_shifts_bar_vertically(scene):
    s = quiet()
    # the bar's free end is in view (further on, the bar fills the frame);
    # +z lowers the manipulator, so the bar moves down the image
    rows = [centroid(render_bar(scene, (0, Y, z, 90), s, EXPOSURE), s)[0]
            for z in (250, 260, 270)]
    assert rows[1] - rows[0] > 5
    assert rows[2] - rows[1] > 5


def test_bar_hangs_down_from_the_top_of_the_image(scene):
    s = quiet()
    lit = bright(render_bar(scene, (0, Y, 260, 90), s, EXPOSURE), s)
    rows = np.nonzero(lit.any(axis=1))[0]
    assert rows.min() == 0               # the bar runs up out of the frame
    assert rows.max() > s.ny / 2         # its free end is below the centre
    assert rows.max() < s.ny - 20        # and in view, with nothing below it
    assert np.all(lit.any(axis=1)[: rows.max() + 1])  # unbroken from the top


def test_rotation_changes_visible_face(scene):
    s = quiet()
    f0, f45, f90 = (render_bar(scene, (0, Y, 280, r), s, EXPOSURE) for r in (0, 45, 90))
    # the square bar looks the same every 90 degrees apart from its samples
    assert (f0 != f90).sum() > 1000
    lit = bright(f0, s) | bright(f45, s)
    assert (f0 != f45)[lit].sum() > 0.1 * lit.sum()


def test_samples_brighter_or_darker_than_bar(sample_file, scene):
    s = quiet()
    corners, _ = scene.quads(MOTOR)
    centre = corners[-3].mean(axis=0)  # sample A (quads end with A, B, C)
    col, row, depth = project(centre[None, :], s, scene.target.frame)
    c, r = int(round(col[0])), int(round(row[0]))
    assert depth[0] > 0 and 0 <= c < s.nx and 0 <= r < s.ny
    bare = BarScene(BeamTarget.bare_bar())
    with_samples = render_bar(scene, MOTOR, s, EXPOSURE)[r, c]
    bar_only = render_bar(bare, MOTOR, s, EXPOSURE)[r, c]
    assert bar_only > s.dark + 10  # the bar itself is there
    assert with_samples != bar_only


def test_sample_albedo_is_brighter_than_bar(scene):
    _, albedo = scene.quads(MOTOR)
    assert np.all(albedo[:6] == 0.35)
    assert np.all((albedo[6:] >= 0.45) & (albedo[6:] < 0.85))


def test_misalignment_changes_image(sample_file):
    s = quiet()
    ideal = BarScene(BeamTarget.from_sample_map(SampleMap(str(sample_file))))
    tilted = BarScene(BeamTarget.from_sample_map(
        SampleMap(str(sample_file), misalignment={"x": 1.5, "angle": 5})))
    a = render_bar(ideal, MOTOR, s, EXPOSURE)
    b = render_bar(tilted, MOTOR, s, EXPOSURE)
    assert (a != b).sum() > 1000


def test_deterministic_without_noise(scene):
    s = quiet()
    np.testing.assert_array_equal(render_bar(scene, MOTOR, s, EXPOSURE),
                                  render_bar(scene, MOTOR, s, EXPOSURE))


def test_bar_out_of_view_renders_dark_frame(scene):
    s = spec()
    frame = render_bar(scene, (0, 0, 0, 0), s, EXPOSURE, rng=np.random.default_rng(1))
    assert frame.min() >= s.dark - 5 * s.read_noise
    assert frame.max() <= s.dark + 5 * s.read_noise


def test_zero_exposure_renders_dark_frame(scene):
    s = quiet()
    assert np.all(render_bar(scene, MOTOR, s, 0.0) == s.dark)


def test_from_sim_conf_reads_sample_file(tmp_path):
    (tmp_path / "samples").mkdir()
    write_samples(tmp_path / "samples")
    conf = tmp_path / "sim_conf.toml"
    conf.write_text(
        "[devices]\n"
        'manipulator = { sample_file = "samples/samples.csv", '
        'beam_rays = "NBS_OPTICS:sample:Rays", misalignment = { x = 1.5 }, '
        "charging = { first_amplitude = 2.0 } }\n")
    scene = BarScene.from_sim_conf(str(conf))
    assert scene.target.ids == ["A", "B", "C"]
    assert scene.target.mis is not None
    corners, albedo = scene.quads(MOTOR)
    assert corners.shape == (9, 4, 3) and albedo.shape == (9,)


def test_from_sim_conf_without_sample_file_is_bare_bar(tmp_path):
    conf = tmp_path / "sim_conf.toml"
    conf.write_text('[devices]\nmanipulator = { beam_rays = "X" }\n')
    scene = BarScene.from_sim_conf(str(conf))
    assert scene.target.ids == []
    assert scene.quads(MOTOR)[0].shape == (6, 4, 3)


def test_render_time(scene):
    s = spec()
    rng = np.random.default_rng(2)
    times = []
    for _ in range(5):
        t0 = time.perf_counter()
        render_bar(scene, MOTOR, s, EXPOSURE, rng=rng)
        times.append(time.perf_counter() - t0)
    assert np.median(times) < 0.1


@pytest.mark.parametrize("misalignment", [None, {"x": 1.5, "y": -1, "angle": 4}])
@pytest.mark.parametrize("sid", ["A", "B"])
def test_image_centre_shows_the_sample_in_the_beam(sample_file, sid, misalignment):
    smap = SampleMap(str(sample_file), misalignment=misalignment)
    scene = BarScene(BeamTarget.from_sample_map(smap))
    # put the (ideal) sample's centre on the beam, its face normal to it
    g = global_matrix(smap.samples[sid]["frame"]) @ np.array([0.0, 0.0, 0.0, 1.0])
    r = (smap.samples[sid]["grazing"] + 90) % 360
    c, sn = np.cos(np.radians(r)), np.sin(np.radians(r))
    motor = (c * g[0] - sn * g[1], sn * g[0] + c * g[1], g[2], r)
    which, _ = scene.target.trace(Rays.gaussian(n=1, sig_x=0, sig_y=0), motor)
    assert which[0] == scene.target.ids.index(sid) + 1  # the beam is on it
    _, index = rasterise(scene, motor, quiet())
    rc, cc = (index.shape[0] - 1) // 2, (index.shape[1] - 1) // 2
    centre = index[rc - 2:rc + 4, cc - 2:cc + 4]  # +-2 px about (239.5, 319.5)
    assert np.all(centre == 6 + scene.target.ids.index(sid))  # quads: 6 bar faces, then samples


def test_aim_follows_the_face_when_the_rotation_axis_is_on_the_beam(scene):
    # at motor y = 0 the face toward the beam is 12.25 mm upstream of the origin
    motor = (0.0, 0.0, 269.0, 90.0)  # A's centre on the beam axis, the bar axis on the beam
    which, _ = scene.target.trace(Rays.gaussian(n=1, sig_x=0, sig_y=0), motor)
    assert which[0] == 1  # sample A
    _, index = rasterise(scene, motor, quiet(aim_mm=(0.0, -12.25, 0.0)))
    assert np.all(index[237:243, 317:323] == 6)
