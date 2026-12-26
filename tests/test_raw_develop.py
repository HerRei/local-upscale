"""The model-independent half of RAW-domain denoise: read the mosaic, develop linear data.

The reference is LibRaw's own `postprocess` on small synthetic DNG files, so the tests
need no camera files: a develop from linear camera RGB must match it within one level.
"""

from __future__ import annotations

import numpy as np
import pytest
import rawpy
import tifffile

from localsr.core import raw_develop

COLOUR_MATRIX = [0.8, -0.2, -0.05, -0.3, 1.1, 0.15, -0.05, 0.1, 0.65]
BLACK = 64
WHITE = 4095


def write_dng(
    path,
    mosaic: np.ndarray,
    *,
    cfa=(0, 1, 1, 2),
    neutral=(0.5, 1.0, 0.6),
    black=BLACK,
    white=WHITE,
    matrix=True,
):
    """An uncompressed single-strip DNG with the tags LibRaw needs, from a uint16 mosaic."""

    def rationals(values, signed=False):
        return tuple(v for x in values for v in (int(round(x * 10000)), 10000))

    extra = [
        (271, "s", 0, "Synth", True),
        (272, "s", 0, "Synth One", True),
        (50706, "B", 4, (1, 4, 0, 0), True),
        (50707, "B", 4, (1, 1, 0, 0), True),
        (50708, "s", 0, "Synth One", True),
        (33421, "H", 2, (2, 2), True),
        (33422, "B", 4, cfa, True),
        (50710, "B", 3, (0, 1, 2), True),
        (50711, "H", 1, 1, True),
        (50714, "H", 1, black, True),
        (50717, "H", 1, white, True),
        (50721, 10, 9, rationals(COLOUR_MATRIX, signed=True), True),
        (50728, 5, 3, rationals(neutral), True),
        (50778, "H", 1, 21, True),
    ]
    if not matrix:
        extra = [tag for tag in extra if tag[0] != 50721]
    tifffile.imwrite(
        str(path),
        mosaic.astype(np.uint16),
        photometric=32803,
        extratags=extra,
        compression=None,
        metadata=None,
    )


def scene(height=96, width=128, seed=3) -> np.ndarray:
    """A gradient with a sine ripple, noise and a clipped corner, in sensor counts."""
    rng = np.random.default_rng(seed)
    rows, cols = np.mgrid[0:height, 0:width]
    signal = 300 + 2600 * (cols / width) + 700 * np.sin(rows / 7.0)
    signal = signal + rng.normal(0, 25, signal.shape)
    signal[:12, -16:] = WHITE  # a blown-out corner
    return np.clip(signal, 0, WHITE).astype(np.uint16)


@pytest.fixture
def dng(tmp_path):
    path = tmp_path / "scene.dng"
    write_dng(path, scene())
    return str(path)


def test_read_raw_reports_the_sensor_data(dng):
    data = raw_develop.read_raw(dng)
    meta = data.meta
    assert meta.cfa == "bayer"
    assert meta.black == (BLACK,) * 4
    assert meta.white == WHITE
    assert (meta.width, meta.height) == (128, 96)
    assert meta.camera_wb == pytest.approx((2.0, 1.0, 1.0 / 0.6), rel=1e-3)
    assert meta.bayer_offset == (0, 0)
    assert data.mosaic.dtype == np.uint16 and data.mosaic.shape == (96, 128)
    # The matrix from camera RGB to sRGB sends equal camera values to equal sRGB values.
    assert np.asarray(meta.camera_to_srgb).sum(axis=1) == pytest.approx(1.0, abs=1e-3)


def test_normalise_mosaic_puts_black_at_zero_and_white_at_one(tmp_path):
    mosaic = np.full((32, 32), BLACK, dtype=np.uint16)
    mosaic[0, 0] = WHITE
    mosaic[3, 3] = BLACK - 10  # noise below black stays negative
    path = tmp_path / "flat.dng"
    write_dng(path, mosaic)
    normalised = raw_develop.normalise_mosaic(raw_develop.read_raw(str(path)))
    assert normalised.dtype == np.float32
    assert normalised[0, 0] == pytest.approx(1.0)
    assert normalised[1, 1] == pytest.approx(0.0)
    assert normalised[3, 3] == pytest.approx(-10 / (WHITE - BLACK))


def test_packed_bayer_round_trips_and_orders_planes_r_g_g_b(tmp_path):
    mosaic = np.zeros((32, 40), dtype=np.uint16) + BLACK
    mosaic[0::2, 0::2] += 400  # R sites
    mosaic[0::2, 1::2] += 800  # G1
    mosaic[1::2, 0::2] += 1200  # G2
    mosaic[1::2, 1::2] += 1600  # B
    path = tmp_path / "planes.dng"
    write_dng(path, mosaic)
    data = raw_develop.read_raw(str(path))
    packed = raw_develop.packed_bayer(data)
    assert packed.shape == (4, 16, 20)
    span = WHITE - BLACK
    for plane, value in enumerate((400, 800, 1200, 1600)):
        assert packed[plane] == pytest.approx(value / span)
    assert np.array_equal(raw_develop.unpack_bayer(packed), raw_develop.normalise_mosaic(data))


@pytest.mark.parametrize(
    ("cfa", "offset"),
    [
        ((0, 1, 1, 2), (0, 0)),
        ((1, 0, 2, 1), (0, 1)),
        ((1, 2, 0, 1), (1, 0)),
        ((2, 1, 1, 0), (1, 1)),
    ],
)
def test_other_bayer_layouts_are_cropped_so_the_planes_read_r_g_g_b(tmp_path, cfa, offset):
    colour = np.array(cfa).reshape(2, 2)
    rng = np.random.default_rng(5)
    values = {0: 3000, 1: 1500, 2: 600}
    mosaic = np.zeros((34, 36), dtype=np.uint16)
    for row in range(34):
        for col in range(36):
            mosaic[row, col] = values[int(colour[row % 2, col % 2])]
    mosaic += rng.integers(0, 3, mosaic.shape).astype(np.uint16)
    path = tmp_path / "layout.dng"
    write_dng(path, mosaic, cfa=cfa)
    data = raw_develop.read_raw(str(path))
    assert data.meta.bayer_offset == offset
    packed = raw_develop.packed_bayer(data)
    red, green1, green2, blue = (plane.mean() for plane in packed)
    assert red > green1 > blue
    assert green1 == pytest.approx(green2, rel=0.01)
    # An odd offset costs one row or column, never more.
    assert packed.shape[1] * 2 >= 34 - offset[0] - 1 and packed.shape[2] * 2 >= 36 - offset[1] - 1


def test_a_mosaic_that_is_not_bayer_cannot_be_packed(dng):
    data = raw_develop.read_raw(dng)
    xtrans_like = raw_develop.RawData(
        meta=raw_develop.RawMeta(**{**data.meta.__dict__, "cfa": "xtrans"}),
        mosaic=data.mosaic,
        colours=data.colours,
    )
    with pytest.raises(ValueError, match="Bayer"):
        raw_develop.packed_bayer(xtrans_like)


def test_develop_of_linear_camera_rgb_matches_libraw_postprocess(dng):
    linear, meta = raw_develop.linear_camera_rgb(dng)
    assert linear.dtype == np.float32 and linear.shape == (96, 128, 3)
    ours = raw_develop.develop_linear(linear, meta)
    with rawpy.imread(dng) as raw:
        reference = raw.postprocess(
            use_camera_wb=True,
            use_auto_wb=False,
            output_color=rawpy.ColorSpace.sRGB,
            output_bps=8,
        )
    assert ours.shape == reference.shape and ours.dtype == np.uint8
    difference = np.abs(ours.astype(np.int16) - reference.astype(np.int16))
    assert difference.max() <= 1
    assert difference.mean() < 0.05


def test_develop_in_sixteen_bits_matches_libraw_postprocess(dng):
    linear, meta = raw_develop.linear_camera_rgb(dng)
    ours = raw_develop.develop_linear(linear, meta, output_bps=16)
    with rawpy.imread(dng) as raw:
        reference = raw.postprocess(
            use_camera_wb=True,
            use_auto_wb=False,
            output_color=rawpy.ColorSpace.sRGB,
            output_bps=16,
        )
    assert ours.dtype == np.uint16
    difference = np.abs(ours.astype(np.int32) - reference.astype(np.int32))
    # One level of 8 bits is 257 of 16 bits; LibRaw rounds its curve differently.
    assert difference.max() <= 257
    assert difference.mean() < 20


def test_fixed_white_reproduces_the_automatic_brightness_and_changes_it_when_asked(dng):
    linear, meta = raw_develop.linear_camera_rgb(dng)
    white = raw_develop.auto_white_point(linear, meta)
    assert 0 < white <= 65535
    automatic = raw_develop.develop_linear(linear, meta)
    assert np.array_equal(raw_develop.develop_linear(linear, meta, white=white), automatic)
    darker = raw_develop.develop_linear(linear, meta, white=min(65535.0, white * 2))
    assert darker.mean() < automatic.mean()


def test_denoised_data_with_the_same_white_keeps_the_brightness_of_the_original(dng):
    linear, meta = raw_develop.linear_camera_rgb(dng)
    white = raw_develop.auto_white_point(linear, meta)
    smoothed = linear.copy()
    smoothed[1:-1, 1:-1] = (linear[:-2, 1:-1] + linear[2:, 1:-1] + linear[1:-1, :-2]) / 3
    developed = raw_develop.develop_linear(smoothed, meta, white=white)
    original = raw_develop.develop_linear(linear, meta, white=white)
    assert abs(float(developed.mean()) - float(original.mean())) < 3


def test_linear_output_is_black_at_zero_and_clips_at_white():
    meta = raw_develop.RawMeta(
        cfa="bayer",
        pattern=((0, 1), (3, 2)),
        black=(0.0,) * 4,
        white=1.0,
        camera_wb=(1.0, 1.0, 1.0),
        camera_to_srgb=((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)),
        xyz_to_camera=None,
        flip=0,
        width=2,
        height=1,
    )
    linear = np.array([[[0.0, 0.0, 0.0], [0.5, 0.5, 0.5]]], dtype=np.float32)
    out = raw_develop.develop_linear(linear, meta, gamma=None, auto_bright=False, output_bps=16)
    assert out[0, 0].tolist() == [0, 0, 0]
    assert out[0, 1].tolist() == [32767, 32767, 32767]  # LibRaw truncates 0.5 * 65535
    brighter = raw_develop.develop_linear(linear, meta, gamma=None, white=32767.0, output_bps=16)
    assert brighter[0, 1].tolist() == [65535, 65535, 65535]


def test_tone_curve_is_bt709_and_continuous():
    table = raw_develop.tone_curve_table(raw_develop.BT709_GAMMA, 65535.0)
    assert table[0] == 0 and table[-1] == 65535
    assert np.all(np.diff(table.astype(np.int32)) >= 0)
    # ITU-R BT.709: V = 4.5 L below L = 0.018, 1.099 L^0.45 - 0.099 above it.
    for light in (0.005, 0.1, 0.18, 0.5, 0.9):
        expected = 4.5 * light if light < 0.018 else 1.099 * light**0.45 - 0.099
        assert table[int(round(light * 65535))] / 65535 == pytest.approx(expected, abs=2e-3)
    assert float(np.max(np.abs(np.diff(table.astype(np.float64))))) < 600


def test_camera_matrix_sends_the_cameras_white_to_equal_srgb_values():
    xyz_to_camera = np.array(COLOUR_MATRIX).reshape(3, 3)
    matrix = raw_develop.camera_to_srgb_matrix(xyz_to_camera)
    assert matrix @ np.ones(3) == pytest.approx(np.ones(3), abs=1e-6)


@pytest.mark.parametrize("flip", [0, 3, 5, 6])
def test_develop_rotates_like_the_camera_orientation(flip):
    meta = raw_develop.RawMeta(
        cfa="bayer",
        pattern=((0, 1), (3, 2)),
        black=(0.0,) * 4,
        white=1.0,
        camera_wb=(1.0, 1.0, 1.0),
        camera_to_srgb=((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)),
        xyz_to_camera=None,
        flip=flip,
        width=4,
        height=2,
    )
    linear = np.zeros((2, 4, 3), dtype=np.float32)
    linear[0, 0] = 0.5  # the top left corner
    out = raw_develop.develop_linear(linear, meta, gamma=None, auto_bright=False)
    top_left_in_input = {0: (0, 0), 3: (1, 3), 5: (3, 0), 6: (0, 1)}[flip]
    expected_shape = (2, 4, 3) if flip in (0, 3) else (4, 2, 3)
    assert out.shape == expected_shape
    assert out[top_left_in_input].tolist() == [127, 127, 127]
    assert (out > 0).any(axis=2).sum() == 1


def test_develop_refuses_what_is_not_a_picture():
    meta = raw_develop.RawMeta(
        cfa="bayer",
        pattern=((0, 1), (3, 2)),
        black=(0.0,) * 4,
        white=1.0,
        camera_wb=(1.0, 1.0, 1.0),
        camera_to_srgb=((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)),
        xyz_to_camera=None,
        flip=0,
        width=2,
        height=2,
    )
    with pytest.raises(ValueError, match="H, W, 3"):
        raw_develop.develop_linear(np.zeros((2, 2), dtype=np.float32), meta)
    with pytest.raises(ValueError, match="output_bps"):
        raw_develop.develop_linear(np.zeros((2, 2, 3), dtype=np.float32), meta, output_bps=12)


def test_a_file_that_is_not_raw_is_refused_by_libraw(tmp_path):
    path = tmp_path / "broken.dng"
    path.write_bytes(b"not a raw file at all")
    with pytest.raises(Exception, match=r"."):
        raw_develop.read_raw(str(path))


def box_blur(window: np.ndarray, radius: int = 3) -> np.ndarray:
    """A filter with a known reach: each output pixel sees `radius` pixels around it."""
    padded = np.pad(window, ((radius, radius), (radius, radius), (0, 0)), mode="reflect")
    size = 2 * radius + 1
    total = np.zeros_like(window, dtype=np.float32)
    for dy in range(size):
        for dx in range(size):
            total += padded[dy : dy + window.shape[0], dx : dx + window.shape[1]]
    return total / (size * size)


@pytest.mark.parametrize(("height", "width"), [(100, 130), (64, 64), (37, 211), (300, 41)])
def test_windows_give_the_same_picture_as_one_pass_when_the_halo_covers_the_reach(height, width):
    image = np.random.default_rng(1).random((height, width, 3)).astype(np.float32)
    whole = box_blur(image)
    stopped_at = []
    windowed = raw_develop.apply_in_windows(
        image,
        box_blur,
        window=64,
        halo=8,
        progress=lambda done, total: stopped_at.append((done, total)),
    )
    assert windowed.shape == image.shape
    assert np.abs(windowed - whole).max() < 1e-5
    assert stopped_at[-1][0] == stopped_at[-1][1] == len(stopped_at)


def test_windows_show_seams_when_the_halo_is_too_small():
    image = np.random.default_rng(2).random((100, 100, 3)).astype(np.float32)
    whole = box_blur(image, radius=5)
    windowed = raw_develop.apply_in_windows(
        image, lambda window: box_blur(window, radius=5), window=32, halo=1
    )
    assert np.abs(windowed - whole).max() > 1e-3


def test_windows_pass_only_the_size_the_model_accepts():
    sizes = set()

    def model(window):
        sizes.add(window.shape)
        return window

    image = np.zeros((50, 70, 3), dtype=np.float32)
    raw_develop.apply_in_windows(image, model, window=32, halo=4)
    assert sizes == {(32, 32, 3)}


def test_windows_stop_when_asked_and_refuse_a_model_that_changes_the_size():
    image = np.zeros((50, 50, 3), dtype=np.float32)
    calls = []

    def model(window):
        calls.append(1)
        return window

    with pytest.raises(InterruptedError):
        raw_develop.apply_in_windows(
            image, model, window=32, halo=4, should_stop=lambda: len(calls) >= 2
        )
    assert len(calls) == 2
    with pytest.raises(ValueError, match="another size"):
        raw_develop.apply_in_windows(image, lambda w: w[:-1], window=32, halo=4)
    with pytest.raises(ValueError, match="halo"):
        raw_develop.apply_in_windows(image, model, window=16, halo=8)


def test_a_picture_smaller_than_the_halo_still_goes_through():
    image = np.random.default_rng(4).random((5, 7, 3)).astype(np.float32)
    out = raw_develop.apply_in_windows(image, lambda window: window, window=32, halo=8)
    assert np.array_equal(out, image)


def test_only_a_two_by_two_block_with_red_green_green_blue_is_bayer():
    cfa = raw_develop._cfa_kind
    assert cfa(np.array([[0, 1], [3, 2]])) == "bayer"
    assert cfa(np.array([[0, 1], [1, 2]])) == "bayer"
    # A monochrome sensor, a two-colour one and a RGBE or CMYG one are not.
    assert cfa(np.array([[1, 1], [1, 1]])) == "other"
    assert cfa(np.array([[0, 1], [0, 1]])) == "other"
    assert cfa(np.zeros((4, 4), dtype=int)) == "other"
    assert cfa(np.zeros((6, 6), dtype=int)) == "xtrans"


def test_cfa_kind_rejects_four_colour_sensors_and_non_diagonal_red_blue_patterns(tmp_path):
    cfa = raw_develop._cfa_kind
    bayer_pat = np.array([[0, 1], [3, 2]])
    assert cfa(bayer_pat, num_colors=4, color_desc=b"RGBE") == "other"
    assert cfa(bayer_pat, num_colors=4, color_desc=b"GMCY") == "other"
    assert cfa(bayer_pat, num_colors=3, color_desc=b"CYGM") == "other"
    # Adjacent red (0) and blue (2) cannot shift to R G / G B.
    assert cfa(np.array([[0, 2], [1, 3]])) == "other"
    assert cfa(np.array([[0, 2], [1, 1]])) == "other"

    rgbe = tmp_path / "rgbe.dng"
    cm4 = [0.8, -0.2, -0.05, -0.3, 1.1, 0.15, -0.05, 0.1, 0.65, -0.1, 0.8, 0.2]
    rats = tuple(v for x in cm4 for v in (int(round(x * 10000)), 10000))
    tifffile.imwrite(
        rgbe,
        np.full((64, 64), 1000, dtype=np.uint16),
        photometric=32803,
        extratags=[
            (271, "s", 0, "Sony", True),
            (272, "s", 0, "DSC-F828", True),
            (50706, "B", 4, (1, 4, 0, 0), True),
            (33421, "H", 2, (2, 2), True),
            (33422, "B", 4, (0, 1, 3, 2), True),
            (50710, "B", 4, (0, 1, 2, 6), True),
            (50711, "H", 1, 1, True),
            (50714, "H", 1, 64, True),
            (50717, "H", 1, 4095, True),
            (50721, 10, 12, rats, True),
        ],
        compression=None,
        metadata=None,
    )
    assert raw_develop.read_raw(str(rgbe)).meta.cfa == "other"


def test_read_raw_rejects_linear_dng_and_normalise_mosaic_guards_colour_index(tmp_path):
    linear_dng = tmp_path / "linear.dng"
    tifffile.imwrite(
        linear_dng,
        np.full((32, 48, 3), 12000, dtype=np.uint16),
        photometric=34892,
        planarconfig="contig",
        extratags=[
            (50706, "B", 4, (1, 4, 0, 0), True),
            (50717, "I", 3, (65535, 65535, 65535), True),
        ],
        compression=None,
    )
    with pytest.raises(ValueError):
        raw_develop.read_raw(str(linear_dng))

    bayer_path = tmp_path / "bayer.dng"
    write_dng(bayer_path, scene(32, 48))
    data = raw_develop.read_raw(str(bayer_path))
    bad_colours = data.colours.copy()
    bad_colours[0, 0] = 6
    bad_data = raw_develop.RawData(meta=data.meta, mosaic=data.mosaic, colours=bad_colours)
    with pytest.raises(ValueError, match="colour"):
        raw_develop.normalise_mosaic(bad_data)
