"""Tests for libdeflate-accelerated TIFF strip compression and fallback behavior."""

from __future__ import annotations

import io
import zlib

import numpy as np
import pytest
import tifffile
from PIL import Image

from localsr.core import image_io_16bit, png_writer


def test_libdeflate_roundtrip_and_switches(monkeypatch):
    rng = np.random.default_rng(77)
    payload = rng.integers(0, 256, size=128 * 1024, dtype=np.uint8).tobytes()

    available = png_writer.libdeflate_available()
    assert isinstance(available, bool)

    for level in (1, 2, 3, 6):
        compressed = png_writer.zlib_compress(payload, level=level)
        assert zlib.decompress(compressed) == payload

    # Explicit disable falls back to zlib-ng / stdlib zlib and still round-trips identically.
    monkeypatch.setenv("LOCALSR_LIBDEFLATE", "0")
    disabled = png_writer.zlib_compress(payload, level=3)
    assert zlib.decompress(disabled) == payload

    # Missing shared library falls back cleanly without error.
    monkeypatch.delenv("LOCALSR_LIBDEFLATE", raising=False)
    monkeypatch.setattr(png_writer, "_LIBDEFLATE", None)
    monkeypatch.setattr(png_writer, "_DEFLATE_MODULE", None)
    assert png_writer.libdeflate_available() is False
    fallback = png_writer.zlib_compress(payload, level=3)
    assert zlib.decompress(fallback) == payload


def test_libdeflate_used_when_available_and_disabled_by_env(monkeypatch):
    if not png_writer.libdeflate_available():
        pytest.skip("libdeflate shared library not installed on this machine")

    calls: list[int] = []
    module = png_writer._deflate_module()
    if module is not None:
        real_fn = module.zlib_compress

        def _spy(data, level):
            calls.append(level)
            return real_fn(data, level)

        monkeypatch.setattr(module, "zlib_compress", _spy)
    else:
        real_ctypes = png_writer._libdeflate_zlib_compress

        def _spy_ctypes(data: bytes, level: int) -> bytes:
            calls.append(level)
            return real_ctypes(data, level)

        monkeypatch.setattr(png_writer, "_libdeflate_zlib_compress", _spy_ctypes)

    payload = b"LocalSR TIFF strip data " * 4096
    out_on = png_writer.zlib_compress(payload, level=3)
    assert zlib.decompress(out_on) == payload
    assert calls == [1]

    calls.clear()
    monkeypatch.setenv("LOCALSR_LIBDEFLATE", "0")
    out_off = png_writer.zlib_compress(payload, level=3)
    assert zlib.decompress(out_off) == payload
    assert calls == []


@pytest.mark.parametrize("dtype", [np.uint8, np.uint16])
@pytest.mark.parametrize("channels", [3, 4])
def test_write_tiff_strips_libdeflate_matches_zlib_ng_pixels_bit_identically(
    monkeypatch, dtype, channels
):
    rng = np.random.default_rng(101)
    h, w = 150, 211
    max_val = 65536 if dtype is np.uint16 else 256
    arr = rng.integers(0, max_val, size=(h, w, channels), dtype=dtype)
    level = 2 if dtype is np.uint16 else 3

    monkeypatch.setenv("LOCALSR_LIBDEFLATE", "1")
    buf_ld = io.BytesIO()
    image_io_16bit.write_tiff_strips(
        buf_ld,
        (w, h),
        channels,
        dtype,
        lambda t, b: arr[t:b],
        level=level,
        predictor=2,
        rowsperstrip=64,
    )

    monkeypatch.setenv("LOCALSR_LIBDEFLATE", "0")
    buf_zn = io.BytesIO()
    image_io_16bit.write_tiff_strips(
        buf_zn,
        (w, h),
        channels,
        dtype,
        lambda t, b: arr[t:b],
        level=level,
        predictor=2,
        rowsperstrip=64,
    )

    decoded_ld = tifffile.imread(io.BytesIO(buf_ld.getvalue()))
    decoded_zn = tifffile.imread(io.BytesIO(buf_zn.getvalue()))
    assert np.array_equal(decoded_ld, arr)
    assert np.array_equal(decoded_ld, decoded_zn)
    if dtype is np.uint8:
        with Image.open(io.BytesIO(buf_ld.getvalue())) as pil_img:
            assert np.array_equal(np.asarray(pil_img), arr)


def test_packaged_app_never_loads_a_host_libdeflate(monkeypatch, tmp_path):
    """A frozen build only looks inside its own bundle, never Homebrew or the DLL search path."""
    import ctypes
    import sys

    from localsr.core import png_writer

    tried: list[str] = []

    def refuse(path, *args, **kwargs):
        tried.append(path)
        raise OSError("not loadable")

    monkeypatch.setattr(ctypes, "CDLL", refuse)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path), raising=False)
    assert png_writer._load_libdeflate() is None
    assert all(path.startswith(str(tmp_path)) for path in tried), tried


def test_packaged_app_finds_the_bundled_deflate_wheel(monkeypatch, tmp_path):
    """A frozen build gets libdeflate from the pinned ``deflate`` wheel, not from a host copy."""
    import sys

    from localsr.core import png_writer

    pytest.importorskip("deflate")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path), raising=False)
    monkeypatch.setattr(png_writer, "_DEFLATE_MODULE", False)
    monkeypatch.setattr(png_writer, "_LIBDEFLATE", None)  # no ctypes library at all
    assert png_writer.libdeflate_available() is True
    payload = b"strip " * 50_000
    assert zlib.decompress(png_writer.zlib_compress(payload, level=2)) == payload


def test_deflate_wheel_is_pinned_locked_and_collected_by_the_spec():
    """The build-time check: dependency, every hash-locked backend lock, and the PyInstaller spec."""
    import pathlib
    import re

    root = pathlib.Path(__file__).resolve().parents[1]
    assert re.search(r'"deflate>=', (root / "pyproject.toml").read_text(encoding="utf-8"))
    assert 'name = "deflate"' in (root / "uv.lock").read_text(encoding="utf-8")
    locks = sorted((root / "requirements/locks").glob("*.txt"))
    assert locks
    for lock in locks:
        assert re.search(r"^deflate==\S+ \\$", lock.read_text(encoding="utf-8"), re.M), lock.name
    spec = (root / "packaging/tauri_worker.spec").read_text(encoding="utf-8")
    assert '"deflate"' in spec
