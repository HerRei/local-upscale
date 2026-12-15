"""Parity and fast-path tests for planar-to-interleaved image and video conversions."""

from __future__ import annotations

import numpy as np
import pytest
from PIL import Image

from localsr.core import image_io, png_writer, video_io, vimage_resize
from localsr.core.output_writer import OutputWriter


def _old_picture_of_planes(planes: np.ndarray) -> Image.Image:
    _, height, width = planes.shape
    picture = Image.new("RGB", (width, height))
    for top in range(0, height, 256):
        strip = np.ascontiguousarray(np.transpose(planes[:, top : top + 256, :], (1, 2, 0)))
        picture.paste(Image.fromarray(strip, mode="RGB"), (0, top))
    return picture


def _old_resize_rgb_planes(planes: np.ndarray, size: tuple[int, int]) -> np.ndarray:
    if planes.dtype == np.uint16:
        return np.stack([image_io._resize_uint16_plane(plane, size) for plane in planes])
    picture = _old_picture_of_planes(planes).resize(size, Image.Resampling.LANCZOS)
    return np.ascontiguousarray(np.asarray(picture).transpose(2, 0, 1))


def _old_planes_picture_rows(
    planes: np.ndarray, grayscale: bool, top: int, bottom: int
) -> np.ndarray:
    strip = np.ascontiguousarray(np.transpose(planes[:, top:bottom, :], (1, 2, 0)))
    if not grayscale:
        return strip
    luma = np.asarray(Image.fromarray(strip, mode="RGB").convert("L"))
    return np.repeat(luma[:, :, None], 3, axis=2)


def _old_uint8_chw_to_rgb_hwc(array_chw: np.ndarray) -> np.ndarray:
    if array_chw.ndim != 3:
        raise ValueError("Expected a (C, H, W) array.")
    if array_chw.shape[0] == 1:
        array_chw = np.repeat(array_chw, 3, axis=0)
    if array_chw.shape[0] < 3:
        raise ValueError("Expected at least one or three channels.")
    return np.ascontiguousarray(array_chw[:3].transpose(1, 2, 0))


@pytest.mark.parametrize(
    ("height", "width"),
    [
        (1, 1),
        (3, 7),
        (7, 3),
        (1, 5000),
        (5000, 1),
        (255, 17),
        (256, 17),
        (257, 17),
        (513, 33),
        (0, 5),
        (5, 0),
    ],
)
def test_picture_of_planes_parity_odd_sizes(height: int, width: int):
    rng = np.random.default_rng(100 + height * 31 + width)
    planes = rng.integers(0, 256, (3, height, width), dtype=np.uint8)
    expected = _old_picture_of_planes(planes)
    actual = image_io._picture_of_planes(planes)
    assert actual.mode == expected.mode
    assert actual.size == expected.size
    assert actual.tobytes() == expected.tobytes()


def test_picture_of_planes_parity_non_contiguous_and_memmap(tmp_path):
    rng = np.random.default_rng(202)
    base = rng.integers(0, 256, (6, 600, 82), dtype=np.uint8)
    variants = [
        np.asfortranarray(rng.integers(0, 256, (3, 300, 41), dtype=np.uint8)),
        base[::2, ::2, ::2],
        base[:3, ::-1, ::-1],
        rng.integers(0, 256, (300, 41, 3), dtype=np.uint8).transpose(2, 0, 1),
        np.broadcast_to(rng.integers(0, 256, (3, 1, 1), dtype=np.uint8), (3, 300, 41)),
    ]
    for planes in variants:
        expected = _old_picture_of_planes(planes)
        actual = image_io._picture_of_planes(planes)
        assert actual.mode == expected.mode
        assert actual.size == expected.size
        assert actual.tobytes() == expected.tobytes()

    with OutputWriter((3, 300, 41), temporary_directory=tmp_path) as writer:
        writer.mmap[:] = rng.integers(0, 256, (3, 300, 41), dtype=np.uint8)
        expected = _old_picture_of_planes(writer.mmap)
        actual = image_io._picture_of_planes(writer.mmap)
        assert actual.mode == expected.mode
        assert actual.size == expected.size
        assert actual.tobytes() == expected.tobytes()


@pytest.mark.parametrize("channels", [1, 2, 3, 4])
@pytest.mark.parametrize("dtype", [np.uint8, np.uint16, np.float32])
def test_picture_of_planes_parity_all_channels_and_dtypes(channels: int, dtype):
    rng = np.random.default_rng(303 + channels)
    if dtype is np.float32:
        planes = rng.random((channels, 7, 5), dtype=np.float32)
    else:
        planes = rng.integers(0, 256, (channels, 7, 5), dtype=dtype)

    try:
        expected = _old_picture_of_planes(planes)
    except Exception as exc:
        with pytest.raises(type(exc)):
            image_io._picture_of_planes(planes)
    else:
        actual = image_io._picture_of_planes(planes)
        assert actual.mode == expected.mode
        assert actual.size == expected.size
        assert actual.tobytes() == expected.tobytes()


def _psnr(reference: np.ndarray, candidate: np.ndarray) -> float:
    diff = reference.astype(np.float64) - candidate.astype(np.float64)
    mse = float(np.mean(diff * diff))
    return float("inf") if mse == 0.0 else float(10.0 * np.log10((255.0 * 255.0) / mse))


def test_resize_rgb_planes_parity(tmp_path, monkeypatch):
    rng = np.random.default_rng(404)
    # 16-bit always uses Pillow and must remain byte-identical on every platform.
    planes16 = rng.integers(0, 65536, (3, 300, 53), dtype=np.uint16)
    expected16 = _old_resize_rgb_planes(planes16, (29, 140))
    actual16 = image_io.resize_rgb_planes(planes16, (29, 140))
    assert actual16.dtype == expected16.dtype
    assert actual16.shape == expected16.shape
    assert actual16.tobytes() == expected16.tobytes()

    # Smooth 8-bit planes achieve >= 50 dB PSNR against Pillow on macOS vImage and
    # exact byte identity everywhere when Pillow fallback is active.
    yy, xx = np.mgrid[0:300, 0:53]
    smooth = np.stack(
        [
            np.clip(np.rint(127.5 + 100 * np.sin(xx / 7.0) * np.cos(yy / 11.0)), 0, 255),
            np.clip(np.rint(127.5 + 95 * np.cos((xx + yy) / 13.0)), 0, 255),
            np.clip(np.rint(np.linspace(20, 235, 53)[None, :] * np.ones((300, 1))), 0, 255),
        ],
        axis=0,
    ).astype(np.uint8)
    expected_smooth = _old_resize_rgb_planes(smooth, (29, 140))
    actual_smooth = image_io.resize_rgb_planes(smooth, (29, 140))
    assert actual_smooth.dtype == expected_smooth.dtype
    assert actual_smooth.shape == expected_smooth.shape
    assert _psnr(expected_smooth, actual_smooth) >= 50.0

    # Non-contiguous and memmap inputs match contiguous input identically on the active path.
    non_contig = smooth[:, ::-2, ::2]
    assert np.array_equal(
        image_io.resize_rgb_planes(non_contig, (25, 111)),
        image_io.resize_rgb_planes(np.ascontiguousarray(non_contig), (25, 111)),
    )
    with OutputWriter((3, 300, 41), temporary_directory=tmp_path) as writer:
        writer.mmap[:] = smooth[:, :, :41]
        assert np.array_equal(
            image_io.resize_rgb_planes(writer.mmap, (20, 120)),
            image_io.resize_rgb_planes(np.ascontiguousarray(writer.mmap), (20, 120)),
        )

    # Under the Pillow fallback, uint8 planes remain byte-identical to the reference.
    monkeypatch.setattr(vimage_resize.sys, "platform", "linux")
    planes8 = rng.integers(0, 256, (3, 300, 53), dtype=np.uint8)
    assert (
        image_io.resize_rgb_planes(planes8, (29, 140)).tobytes()
        == _old_resize_rgb_planes(planes8, (29, 140)).tobytes()
    )
    non_contig8 = rng.integers(0, 256, (3, 600, 80), dtype=np.uint8)[:, ::-2, ::2]
    assert (
        image_io.resize_rgb_planes(non_contig8, (25, 111)).tobytes()
        == _old_resize_rgb_planes(non_contig8, (25, 111)).tobytes()
    )
    with OutputWriter((3, 300, 41), temporary_directory=tmp_path) as writer:
        writer.mmap[:] = rng.integers(0, 256, (3, 300, 41), dtype=np.uint8)
        assert (
            image_io.resize_rgb_planes(writer.mmap, (20, 120)).tobytes()
            == _old_resize_rgb_planes(writer.mmap, (20, 120)).tobytes()
        )


@pytest.mark.parametrize("grayscale", [False, True])
def test_planes_picture_rows_and_reduced_parity(grayscale: bool, tmp_path):
    rng = np.random.default_rng(505)
    planes = rng.integers(0, 256, (3, 70, 31), dtype=np.uint8)
    pic = png_writer.PlanesPicture(planes, grayscale=grayscale)
    for top, bottom in [(0, 1), (0, 64), (17, 70), (0, 70)]:
        expected = _old_planes_picture_rows(planes, grayscale, top, bottom)
        actual = pic.rows(top, bottom)
        assert actual.dtype == expected.dtype
        assert actual.shape == expected.shape
        assert np.array_equal(actual, expected)

    non_contig = rng.integers(0, 256, (3, 140, 62), dtype=np.uint8)[:, ::2, ::-2]
    pic_nc = png_writer.PlanesPicture(non_contig, grayscale=grayscale)
    assert np.array_equal(
        pic_nc.rows(3, 55), _old_planes_picture_rows(non_contig, grayscale, 3, 55)
    )

    with OutputWriter((3, 70, 31), temporary_directory=tmp_path) as writer:
        writer.mmap[:] = planes
        pic_mm = png_writer.PlanesPicture(writer.mmap, grayscale=grayscale)
        assert np.array_equal(
            pic_mm.rows(0, 64), _old_planes_picture_rows(planes, grayscale, 0, 64)
        )

    big = rng.integers(0, 256, (3, 600, 800), dtype=np.uint8)
    expected_full = Image.fromarray(_old_planes_picture_rows(big, grayscale, 0, 600), mode="RGB")
    expected_reduced = expected_full.resize((200, 150), Image.Resampling.LANCZOS, reducing_gap=2.0)
    actual_reduced = png_writer.PlanesPicture(big, grayscale=grayscale).reduced((200, 150))
    assert actual_reduced.mode == expected_reduced.mode
    assert actual_reduced.tobytes() == expected_reduced.tobytes()


@pytest.mark.parametrize("channels", [1, 2, 3, 4])
@pytest.mark.parametrize("dtype", [np.uint8, np.uint16, np.float32])
def test_uint8_chw_to_rgb_hwc_parity(channels: int, dtype):
    rng = np.random.default_rng(606 + channels)
    for height, width in [(1, 1), (3, 7), (25, 19), (0, 4)]:
        if dtype is np.float32:
            arr = rng.random((channels, height, width), dtype=np.float32)
        else:
            arr = rng.integers(0, 256, (channels, height, width), dtype=dtype)
        try:
            expected = _old_uint8_chw_to_rgb_hwc(arr)
        except Exception as exc:
            with pytest.raises(type(exc)):
                video_io.uint8_chw_to_rgb_hwc(arr)
        else:
            actual = video_io.uint8_chw_to_rgb_hwc(arr)
            assert actual.dtype == expected.dtype
            assert actual.shape == expected.shape
            assert actual.flags.c_contiguous
            assert actual.flags.writeable
            assert np.array_equal(actual, expected)


def test_uint8_chw_to_rgb_hwc_non_contiguous_parity():
    rng = np.random.default_rng(707)
    for arr in [
        np.asfortranarray(rng.integers(0, 256, (3, 30, 41), dtype=np.uint8)),
        rng.integers(0, 256, (6, 60, 82), dtype=np.uint8)[::2, ::-2, ::2],
        rng.integers(0, 256, (1, 60, 82), dtype=np.uint8)[:, ::2, ::-2],
    ]:
        expected = _old_uint8_chw_to_rgb_hwc(arr)
        actual = video_io.uint8_chw_to_rgb_hwc(arr)
        assert actual.flags.writeable
        assert np.array_equal(actual, expected)


def test_picture_of_planes_uses_merge_without_transpose_for_uint8_rgb(monkeypatch):
    planes = np.random.default_rng(1).integers(0, 256, (3, 300, 40), dtype=np.uint8)
    expected_bytes = _old_picture_of_planes(planes).tobytes()
    merge_calls = []
    real_merge = Image.merge

    def spy_merge(mode, bands):
        merge_calls.append((mode, len(bands), bands[0].size))
        return real_merge(mode, bands)

    monkeypatch.setattr(Image, "merge", spy_merge)
    monkeypatch.setattr(
        np,
        "transpose",
        lambda *_a, **_kw: pytest.fail("np.transpose must not run on uint8 RGB planes"),
    )

    picture = image_io._picture_of_planes(planes)
    assert len(merge_calls) == 2
    assert merge_calls[0] == ("RGB", 3, (40, 256))
    assert merge_calls[1] == ("RGB", 3, (40, 44))
    assert picture.tobytes() == expected_bytes


def test_resize_rgb_planes_splits_without_transpose_copy(monkeypatch):
    monkeypatch.setattr(vimage_resize.sys, "platform", "linux")
    planes = np.random.default_rng(2).integers(0, 256, (3, 40, 60), dtype=np.uint8)
    splits = []
    real_split = Image.Image.split

    def spy_split(self):
        splits.append(self.size)
        return real_split(self)

    monkeypatch.setattr(Image.Image, "split", spy_split)
    resized = image_io.resize_rgb_planes(planes, (30, 20))
    assert splits == [(30, 20)]
    assert np.array_equal(resized, _old_resize_rgb_planes(planes, (30, 20)))


@pytest.mark.parametrize("grayscale", [False, True])
def test_planes_picture_rows_uses_merge_without_transpose(monkeypatch, grayscale: bool):
    planes = np.random.default_rng(3).integers(0, 256, (3, 32, 48), dtype=np.uint8)
    expected = _old_planes_picture_rows(planes, grayscale, 0, 32)
    merges = []
    real_merge = Image.merge

    def spy_merge(mode, bands):
        merges.append(mode)
        return real_merge(mode, bands)

    monkeypatch.setattr(Image, "merge", spy_merge)
    monkeypatch.setattr(
        np,
        "transpose",
        lambda *_a, **_kw: pytest.fail("np.transpose must not run in PlanesPicture.rows"),
    )

    got = png_writer.PlanesPicture(planes, grayscale=grayscale).rows(0, 32)
    assert merges
    assert np.array_equal(got, expected)


@pytest.mark.parametrize("channels", [1, 3])
def test_uint8_chw_to_rgb_hwc_uses_merge_without_repeat(monkeypatch, channels: int):
    arr = np.random.default_rng(4).integers(0, 256, (channels, 18, 24), dtype=np.uint8)
    expected = _old_uint8_chw_to_rgb_hwc(arr)
    merges = []
    real_merge = Image.merge

    def spy_merge(mode, bands):
        merges.append((mode, len(bands)))
        return real_merge(mode, bands)

    monkeypatch.setattr(Image, "merge", spy_merge)
    monkeypatch.setattr(
        np,
        "repeat",
        lambda *_a, **_kw: pytest.fail("np.repeat must not copy 1-channel uint8 frames"),
    )

    got = video_io.uint8_chw_to_rgb_hwc(arr)
    assert merges == [("RGB", 3)]
    assert np.array_equal(got, expected)


def test_save_jpeg_with_alpha_avoids_redundant_rgb_copy(tmp_path, monkeypatch):
    planes = np.random.default_rng(5).integers(0, 256, (3, 16, 20), dtype=np.uint8)
    alpha = Image.new("L", (20, 16), 128)
    manager = image_io.ImageManager()
    manager.alpha_channel = alpha

    rgb_conversions = []
    real_convert = Image.Image.convert

    def spy_convert(self, mode=None, *args, **kwargs):
        if mode == "RGB" and self.mode == "RGB":
            rgb_conversions.append(self.size)
        return real_convert(self, mode, *args, **kwargs)

    monkeypatch.setattr(Image.Image, "convert", spy_convert)
    out_path = tmp_path / "out.jpg"
    manager.save_from_writer(planes, str(out_path), "jpg", 95, False, None, {}, 1)
    assert rgb_conversions == []
    assert out_path.is_file()


@pytest.mark.parametrize("channels", [1, 3, 4])
def test_rgb_picture_of_chw_parity(channels: int):
    from localsr.worker.image_job import _rgb_picture_of_chw

    rng = np.random.default_rng(808 + channels)
    pixels = rng.integers(0, 256, (channels, 300, 41), dtype=np.uint8)
    expected_arr = np.repeat(pixels, 3, axis=0) if channels == 1 else pixels[:3]
    expected = Image.fromarray(np.ascontiguousarray(expected_arr.transpose(1, 2, 0)))
    actual = _rgb_picture_of_chw(pixels)
    assert actual.mode == expected.mode
    assert actual.size == expected.size
    assert actual.tobytes() == expected.tobytes()
