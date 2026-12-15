"""Parity, stride, fallback, and wiring tests for macOS Accelerate vImage 8-bit resize."""

from __future__ import annotations

import ctypes
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from PIL import Image

from localsr.core import image_io, vimage_resize


def _psnr(reference: np.ndarray, candidate: np.ndarray) -> float:
    diff = reference.astype(np.float64) - candidate.astype(np.float64)
    mse = float(np.mean(diff * diff))
    if mse == 0.0:
        return float("inf")
    return float(10.0 * np.log10((255.0 * 255.0) / mse))


def _smooth_rgb(height: int, width: int) -> np.ndarray:
    yy, xx = np.mgrid[0:height, 0:width]
    r = 127.5 + 100.0 * np.sin(xx / 11.0) * np.cos(yy / 13.0)
    g = 127.5 + 95.0 * np.cos((xx + yy) / 17.0)
    b = np.linspace(24.0, 232.0, width)[None, :] * np.ones((height, 1))
    return np.clip(np.rint(np.stack([r, g, b], axis=-1)), 0, 255).astype(np.uint8)


def _smooth_rgba(height: int, width: int, *, min_alpha: int = 128) -> np.ndarray:
    rgb = _smooth_rgb(height, width)
    alpha = np.clip(
        np.rint(np.linspace(min_alpha, 255.0, height)[:, None]) * np.ones((1, width)),
        0,
        255,
    ).astype(np.uint8)
    return np.ascontiguousarray(np.dstack([rgb, alpha]))


def _pillow_resize_array(pixels: np.ndarray, size: tuple[int, int]) -> np.ndarray:
    mode = "RGBA" if pixels.ndim == 3 and pixels.shape[2] == 4 else "RGB"
    return np.array(
        Image.fromarray(pixels, mode=mode).resize(size, Image.Resampling.LANCZOS),
        dtype=np.uint8,
    )


@pytest.mark.parametrize("mode", ["RGB", "RGBA"])
@pytest.mark.parametrize(
    ("src_size", "dst_size"),
    [
        ((256, 192), (128, 96)),  # even -> even downscale
        ((257, 193), (129, 97)),  # odd -> odd downscale
        ((257, 193), (128, 96)),  # odd -> even downscale
        ((256, 192), (129, 97)),  # even -> odd downscale
        ((128, 96), (256, 192)),  # even -> even upscale
        ((129, 97), (257, 193)),  # odd -> odd upscale
        ((129, 97), (256, 192)),  # odd -> even upscale
        ((128, 96), (257, 193)),  # even -> odd upscale
    ],
)
def test_resize_array_and_image_parity_odd_even_rgb_rgba(
    mode: str, src_size: tuple[int, int], dst_size: tuple[int, int]
) -> None:
    src_w, src_h = src_size
    dst_w, dst_h = dst_size
    arr = _smooth_rgb(src_h, src_w) if mode == "RGB" else _smooth_rgba(src_h, src_w)
    expected = _pillow_resize_array(arr, (dst_w, dst_h))

    actual = vimage_resize.resize_array(arr, (dst_w, dst_h))
    assert actual.shape == (dst_h, dst_w, 3 if mode == "RGB" else 4)
    assert actual.dtype == np.uint8
    assert actual.flags.c_contiguous
    assert _psnr(expected, actual) >= 50.0

    pil_in = Image.fromarray(arr, mode=mode)
    pil_out = vimage_resize.resize_image(pil_in, (dst_w, dst_h))
    assert pil_out.mode == mode
    assert pil_out.size == (dst_w, dst_h)
    assert _psnr(expected, np.asarray(pil_out)) >= 50.0


@pytest.mark.parametrize(
    ("src_size", "dst_size"),
    [
        ((256, 192), (128, 96)),
        ((257, 193), (129, 97)),
        ((129, 97), (257, 193)),
    ],
)
def test_resize_rgb_chw_parity(src_size: tuple[int, int], dst_size: tuple[int, int]) -> None:
    src_w, src_h = src_size
    dst_w, dst_h = dst_size
    hwc = _smooth_rgb(src_h, src_w)
    chw = np.ascontiguousarray(hwc.transpose(2, 0, 1))
    expected_hwc = _pillow_resize_array(hwc, (dst_w, dst_h))
    expected_chw = np.ascontiguousarray(expected_hwc.transpose(2, 0, 1))

    actual_hwc = vimage_resize.resize_rgb_chw_to_hwc(chw, (dst_w, dst_h))
    assert actual_hwc.shape == (dst_h, dst_w, 3)
    assert actual_hwc.dtype == np.uint8
    assert actual_hwc.flags.c_contiguous
    assert _psnr(expected_hwc, actual_hwc) >= 50.0

    actual_chw = vimage_resize.resize_rgb_chw_to_chw(chw, (dst_w, dst_h))
    assert actual_chw.shape == (3, dst_h, dst_w)
    assert actual_chw.dtype == np.uint8
    assert actual_chw.flags.c_contiguous
    assert _psnr(expected_chw, actual_chw) >= 50.0


def test_vimage_is_active_on_macos() -> None:
    if sys.platform == "darwin":
        assert vimage_resize.is_vimage_available() is True
    else:
        assert vimage_resize.is_vimage_available() is False


@pytest.mark.parametrize("mode", ["RGB", "RGBA"])
def test_strided_and_non_contiguous_buffers(mode: str) -> None:
    full = _smooth_rgb(240, 320) if mode == "RGB" else _smooth_rgba(240, 320)
    # Row-padded sub-view: pixel/channel strides are packed, rowBytes > width * channels.
    cropped = full[23:183, 31:223, :]
    assert not cropped.flags.c_contiguous
    cropped_contig = np.ascontiguousarray(cropped)

    out_strided = vimage_resize.resize_array(cropped, (97, 81))
    out_contig = vimage_resize.resize_array(cropped_contig, (97, 81))
    np.testing.assert_array_equal(out_strided, out_contig)
    assert _psnr(_pillow_resize_array(cropped_contig, (97, 81)), out_strided) >= 50.0

    # Negative-stride flipped and Fortran-ordered views.
    for variant in (cropped[::-1, ::-1, :], np.asfortranarray(cropped), full[::2, ::2, :]):
        ref = _pillow_resize_array(np.ascontiguousarray(variant), (73, 59))
        got = vimage_resize.resize_array(variant, (73, 59))
        assert got.shape == ref.shape
        assert got.flags.c_contiguous
        assert _psnr(ref, got) >= 50.0


def test_edge_dimensions_and_same_size_copy() -> None:
    arr = _smooth_rgb(17, 23)
    same = vimage_resize.resize_array(arr, (23, 17))
    np.testing.assert_array_equal(same, arr)
    assert same is not arr

    for (sh, sw), (dw, dh) in [
        ((1, 1), (5, 7)),
        ((5, 7), (1, 1)),
        ((1, 17), (9, 1)),
        ((17, 1), (1, 9)),
    ]:
        tiny = np.full((sh, sw, 3), 140, dtype=np.uint8)
        out = vimage_resize.resize_array(tiny, (dw, dh))
        assert out.shape == (dh, dw, 3)
        assert out.dtype == np.uint8
        assert np.all(out == 140)


@pytest.mark.parametrize("platform_name", ["linux", "win32"])
def test_fallback_on_non_macos_matches_pillow_exactly(
    monkeypatch: pytest.MonkeyPatch, platform_name: str
) -> None:
    monkeypatch.setattr(vimage_resize.sys, "platform", platform_name)
    assert vimage_resize.is_vimage_available() is False

    rgb = _smooth_rgb(129, 161)
    rgba = _smooth_rgba(129, 161, min_alpha=0)
    chw = np.ascontiguousarray(rgb.transpose(2, 0, 1))

    np.testing.assert_array_equal(
        vimage_resize.resize_array(rgb, (81, 65)),
        _pillow_resize_array(rgb, (81, 65)),
    )
    np.testing.assert_array_equal(
        vimage_resize.resize_array(rgba, (81, 65)),
        _pillow_resize_array(rgba, (81, 65)),
    )
    np.testing.assert_array_equal(
        np.asarray(vimage_resize.resize_image(Image.fromarray(rgb, "RGB"), (81, 65))),
        _pillow_resize_array(rgb, (81, 65)),
    )
    np.testing.assert_array_equal(
        vimage_resize.resize_rgb_chw_to_hwc(chw, (81, 65)),
        _pillow_resize_array(rgb, (81, 65)),
    )
    expected_chw = np.ascontiguousarray(_pillow_resize_array(rgb, (81, 65)).transpose(2, 0, 1))
    np.testing.assert_array_equal(
        vimage_resize.resize_rgb_chw_to_chw(chw, (81, 65)),
        expected_chw,
    )


def test_fallback_on_library_load_error_matches_pillow_exactly(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(vimage_resize, "_cache_loaded", False)
    monkeypatch.setattr(vimage_resize, "_cached_bindings", None)
    monkeypatch.setattr(vimage_resize.sys, "platform", "darwin")

    def fail_cdll(*_args, **_kwargs):
        raise OSError("Accelerate framework unavailable")

    monkeypatch.setattr(ctypes, "CDLL", fail_cdll)
    assert vimage_resize.is_vimage_available() is False
    rgb = _smooth_rgb(97, 131)
    rgba = _smooth_rgba(97, 131, min_alpha=0)
    np.testing.assert_array_equal(
        vimage_resize.resize_array(rgb, (64, 48)),
        _pillow_resize_array(rgb, (64, 48)),
    )
    np.testing.assert_array_equal(
        vimage_resize.resize_array(rgba, (64, 48)),
        _pillow_resize_array(rgba, (64, 48)),
    )


def test_fallback_on_vimage_error_return_code_matches_pillow_exactly(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_bindings = SimpleNamespace(
        scale_argb8888=lambda *_args: -21776,
        convert_rgb888_to_argb8888=lambda *_args: -21776,
        convert_argb8888_to_rgb888=lambda *_args: -21776,
        premultiply_rgba8888=lambda *_args: -21776,
        unpremultiply_rgba8888=lambda *_args: -21776,
        scale_planar8=lambda *_args: -21776,
        convert_planar8_to_rgb888=lambda *_args: -21776,
    )
    monkeypatch.setattr(vimage_resize, "_get_accelerate", lambda: fake_bindings)

    rgb = _smooth_rgb(80, 100)
    rgba = _smooth_rgba(80, 100)
    chw = np.ascontiguousarray(rgb.transpose(2, 0, 1))
    np.testing.assert_array_equal(
        vimage_resize.resize_array(rgb, (50, 40)),
        _pillow_resize_array(rgb, (50, 40)),
    )
    np.testing.assert_array_equal(
        vimage_resize.resize_array(rgba, (50, 40)),
        _pillow_resize_array(rgba, (50, 40)),
    )
    np.testing.assert_array_equal(
        vimage_resize.resize_rgb_chw_to_hwc(chw, (50, 40)),
        _pillow_resize_array(rgb, (50, 40)),
    )


def test_fallback_for_non_8bit_and_other_modes_matches_pillow_exactly() -> None:
    # Grayscale "L", 16-bit "I;16", float "F" PIL images.
    gray = Image.fromarray(_smooth_rgb(64, 80)[..., 0], mode="L")
    assert (
        vimage_resize.resize_image(gray, (40, 32)).tobytes()
        == gray.resize((40, 32), Image.Resampling.LANCZOS).tobytes()
    )

    wide_arr = _smooth_rgb(64, 80)[..., 0].astype(np.uint16) * 257
    wide = Image.fromarray(wide_arr)
    assert wide.mode == "I;16"
    assert (
        vimage_resize.resize_image(wide, (40, 32)).tobytes()
        == wide.resize((40, 32), Image.Resampling.LANCZOS).tobytes()
    )

    flt_arr = _smooth_rgb(64, 80)[..., 0].astype(np.float32) / 255.0
    flt = Image.fromarray(flt_arr)
    assert flt.mode == "F"
    assert (
        vimage_resize.resize_image(flt, (40, 32)).tobytes()
        == flt.resize((40, 32), Image.Resampling.LANCZOS).tobytes()
    )

    # 2D grayscale, 16-bit, and float32 arrays via resize_array.
    gray_arr = _smooth_rgb(64, 80)[..., 0]
    np.testing.assert_array_equal(
        vimage_resize.resize_array(gray_arr, (40, 32)),
        np.asarray(Image.fromarray(gray_arr).resize((40, 32), Image.Resampling.LANCZOS)),
    )
    np.testing.assert_array_equal(
        vimage_resize.resize_array(wide_arr, (40, 32)),
        np.asarray(Image.fromarray(wide_arr).resize((40, 32), Image.Resampling.LANCZOS)),
    )
    np.testing.assert_array_equal(
        vimage_resize.resize_array(flt_arr, (40, 32)),
        np.asarray(Image.fromarray(flt_arr).resize((40, 32), Image.Resampling.LANCZOS)),
    )


def test_photo_save_from_writer_resize_parity_and_wiring(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hwc = _smooth_rgb(192, 256)
    chw = np.ascontiguousarray(hwc.transpose(2, 0, 1))
    pil_expected = _pillow_resize_array(hwc, (128, 96))

    calls: list[tuple[int, int]] = []
    real_fn = vimage_resize.resize_rgb_chw_to_hwc

    def spy_resize(planes: np.ndarray, size: tuple[int, int]) -> np.ndarray:
        calls.append(size)
        return real_fn(planes, size)

    monkeypatch.setattr(image_io, "resize_rgb_chw_to_hwc", spy_resize)
    out_path = tmp_path / "resized.png"
    image_io.ImageManager().save_from_writer(
        chw,
        str(out_path),
        "png",
        98,
        False,
        None,
        {},
        scale=4,
        output_scale=2,
    )
    assert calls == [(128, 96)]
    with Image.open(out_path) as saved:
        assert saved.size == (128, 96)
        assert _psnr(pil_expected, np.asarray(saved)) >= 50.0
