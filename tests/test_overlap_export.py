"""Tests for overlapping final inference tiles with the PNG/TIFF strip encoder."""

from __future__ import annotations

import io

import numpy as np
import pytest
import tifffile
from PIL import Image

from localsr.core import png_writer
from localsr.core.image_io import ImageManager
from localsr.core.image_io_16bit import read_png_16, read_tiff_16
from localsr.core.output_writer import OutputWriter
from localsr.core.tiling import generate_tiles


def _make_planes(width: int, height: int, dtype: type) -> np.ndarray:
    rng = np.random.default_rng(42 if dtype is np.uint8 else 99)
    hi = 256 if dtype is np.uint8 else 65536
    return rng.integers(0, hi, size=(3, height, width), dtype=dtype)


def test_overlap_export_env_switches(monkeypatch):
    assert png_writer.overlap_export_enabled() is True
    monkeypatch.setenv("LOCALSR_OVERLAP_EXPORT", "0")
    assert png_writer.overlap_export_enabled() is False
    monkeypatch.delenv("LOCALSR_OVERLAP_EXPORT", raising=False)
    monkeypatch.setenv("LOCALSR_FAST_EXPORT", "0")
    assert png_writer.overlap_export_enabled() is False


def test_strip_precompressor_overlaps_png_8bit_byte_identically(tmp_path):
    width, height = 384, 320
    planes = _make_planes(width, height, np.uint8)
    tiles = list(generate_tiles(width // 2, height // 2, tile_size=64, halo=0, scale=2))
    assert len(tiles) > 1

    with OutputWriter((3, height, width), dtype=np.uint8, temporary_directory=tmp_path) as writer:
        pre = png_writer.StripPrecompressor(
            fmt="png",
            size=(width, height),
            bit_depth=8,
            channels=3,
            grayscale=False,
            filter_mode="average",
            level=6,
        )
        submitted_before_last = 0
        for idx, t in enumerate(tiles):
            tile_data = planes[:, t.out_y : t.out_y + t.out_h, t.out_x : t.out_x + t.out_w]
            writer.write_tile(tile_data, t.out_x, t.out_y)
            pre.on_tile_completed(writer.mmap, t, width, height)
            if idx == len(tiles) - 2:
                submitted_before_last = pre.submitted_strips

        assert submitted_before_last >= 2, "Expected early strips submitted before last tile"

        pic = png_writer.PlanesPicture(writer.mmap, grayscale=False)
        buf_overlap = io.BytesIO()
        png_writer.write_png(
            buf_overlap,
            pic.size,
            pic.rows,
            filter_mode="average",
            level=6,
            precompressed=pre,
        )

        buf_plain = io.BytesIO()
        png_writer.write_png(
            buf_plain,
            pic.size,
            pic.rows,
            filter_mode="average",
            level=6,
        )

        assert buf_overlap.getvalue() == buf_plain.getvalue()
        with Image.open(io.BytesIO(buf_overlap.getvalue())) as decoded:
            assert np.array_equal(np.asarray(decoded), planes.transpose(1, 2, 0))


@pytest.mark.parametrize("fmt,bit_depth", [("png", 16), ("tiff", 8), ("tiff", 16)])
def test_strip_precompressor_overlaps_16bit_png_and_tiff_identically(tmp_path, fmt, bit_depth):
    width, height = 384, 320
    dtype = np.uint16 if bit_depth == 16 else np.uint8
    planes = _make_planes(width, height, dtype)
    tiles = list(generate_tiles(width // 2, height // 2, tile_size=64, halo=0, scale=2))

    filter_mode = "sub" if (fmt == "png" and bit_depth == 16) else ""
    level = 2 if bit_depth == 16 else 3

    with OutputWriter((3, height, width), dtype=dtype, temporary_directory=tmp_path) as writer:
        pre = png_writer.StripPrecompressor(
            fmt=fmt,
            size=(width, height),
            bit_depth=bit_depth,
            channels=3,
            grayscale=False,
            filter_mode=filter_mode,
            level=level,
        )
        submitted_before_last = 0
        for idx, t in enumerate(tiles):
            tile_data = planes[:, t.out_y : t.out_y + t.out_h, t.out_x : t.out_x + t.out_w]
            writer.write_tile(tile_data, t.out_x, t.out_y)
            pre.on_tile_completed(writer.mmap, t, width, height)
            if idx == len(tiles) - 2:
                submitted_before_last = pre.submitted_strips

        assert submitted_before_last >= 2
        writer.strip_precompressor = pre

        out_overlap = tmp_path / f"overlap.{fmt}"
        out_plain = tmp_path / f"plain.{fmt}"
        mgr = ImageManager()
        mgr.save(
            writer,
            str(out_overlap),
            format="tif" if fmt == "tiff" else "png",
            quality=95,
            preserve_metadata=False,
            icc_profile=None,
            safe_exif={},
            scale=2,
            output_scale=2,
            output_bit_depth=bit_depth,
        )
        assert writer.strip_precompressor is None

        mgr2 = ImageManager()
        mgr2.save(
            writer,
            str(out_plain),
            format="tif" if fmt == "tiff" else "png",
            quality=95,
            preserve_metadata=False,
            icc_profile=None,
            safe_exif={},
            scale=2,
            output_scale=2,
            output_bit_depth=bit_depth,
        )

        expected = planes.transpose(1, 2, 0)
        if fmt == "png":
            assert out_overlap.read_bytes() == out_plain.read_bytes()
            decoded_16, color_type = read_png_16(out_overlap)
            assert color_type == 2
            assert np.array_equal(decoded_16, expected)
        else:
            assert np.array_equal(tifffile.imread(out_overlap), expected)
            if bit_depth == 16:
                assert np.array_equal(read_tiff_16(out_overlap), expected)


def test_strip_precompressor_reset_and_cleanup_on_writer_exit(tmp_path):
    width, height = 256, 256
    planes_a = _make_planes(width, height, np.uint8)
    planes_b = np.flip(planes_a, axis=2).copy()
    tiles = list(generate_tiles(width // 2, height // 2, tile_size=64, halo=0, scale=2))

    writer = OutputWriter((3, height, width), dtype=np.uint8, temporary_directory=tmp_path)
    pre = png_writer.StripPrecompressor(
        fmt="png",
        size=(width, height),
        bit_depth=8,
        channels=3,
        grayscale=False,
        filter_mode="average",
        level=6,
    )
    writer.strip_precompressor = pre
    # Write first half of tiles from planes_a, then simulate OOM tile-size reset.
    for t in tiles[: len(tiles) // 2]:
        writer.write_tile(
            planes_a[:, t.out_y : t.out_y + t.out_h, t.out_x : t.out_x + t.out_w],
            t.out_x,
            t.out_y,
        )
        pre.on_tile_completed(writer.mmap, t, width, height)
    assert pre.submitted_strips > 0

    pre.reset()
    assert pre.submitted_strips == 0

    # Write full grid from planes_b; output must match planes_b cleanly.
    for t in tiles:
        writer.write_tile(
            planes_b[:, t.out_y : t.out_y + t.out_h, t.out_x : t.out_x + t.out_w],
            t.out_x,
            t.out_y,
        )
        pre.on_tile_completed(writer.mmap, t, width, height)

    buf = io.BytesIO()
    pic = png_writer.PlanesPicture(writer.mmap, grayscale=False)
    png_writer.write_png(buf, pic.size, pic.rows, filter_mode="average", level=6, precompressed=pre)
    with Image.open(io.BytesIO(buf.getvalue())) as decoded:
        assert np.array_equal(np.asarray(decoded), planes_b.transpose(1, 2, 0))

    # Re-attach a fresh precompressor and verify writer.cleanup() closes it without error.
    pre2 = png_writer.StripPrecompressor(
        fmt="tiff",
        size=(width, height),
        bit_depth=8,
        channels=3,
        grayscale=False,
        filter_mode="",
        level=3,
    )
    writer.strip_precompressor = pre2
    writer.cleanup()
    assert pre2.closed is True
    assert writer.strip_precompressor is None


def test_strip_precompressor_mismatch_is_discarded_safely(tmp_path):
    width, height = 256, 256
    planes = _make_planes(width, height, np.uint8)
    with OutputWriter((3, height, width), dtype=np.uint8, temporary_directory=tmp_path) as writer:
        writer.mmap[:] = planes
        # Precompressor configured for PNG grayscale=False, while manager saves grayscale=True.
        pre = png_writer.StripPrecompressor(
            fmt="png",
            size=(width, height),
            bit_depth=8,
            channels=3,
            grayscale=False,
            filter_mode="average",
            level=6,
        )
        writer.strip_precompressor = pre
        out_path = tmp_path / "gray.png"
        mgr = ImageManager()
        mgr.grayscale = True
        mgr.save(
            writer,
            str(out_path),
            format="png",
            quality=95,
            preserve_metadata=False,
            icc_profile=None,
            safe_exif={},
            scale=1,
            output_scale=1,
        )
        assert pre.closed is True
        with Image.open(out_path) as im:
            arr = np.asarray(im.convert("RGB"))
            assert np.array_equal(arr[:, :, 0], arr[:, :, 1])
            assert np.array_equal(arr[:, :, 1], arr[:, :, 2])


@pytest.mark.parametrize("drop", ["reset", "cancel"])
def test_dropping_the_precompressor_waits_for_running_strips(tmp_path, monkeypatch, drop):
    # The caller unmaps the writer right after reset() / close(cancel=True) (OOM retry, stop,
    # error). A strip worker still reading the memmap then would crash the process.
    import threading
    import time
    import types

    started = threading.Event()
    running = []
    real_strip = png_writer._strip

    def slow_strip(*args, **kwargs):
        running.append(1)
        started.set()
        time.sleep(0.3)
        try:
            return real_strip(*args, **kwargs)
        finally:
            running.pop()

    monkeypatch.setattr(png_writer, "_strip", slow_strip)
    width, height = 256, 128
    pre = png_writer.StripPrecompressor(
        fmt="png", size=(width, height), bit_depth=8, channels=3, max_workers=2
    )
    planes = _make_planes(width, height, np.uint8)
    tile = types.SimpleNamespace(out_x=0, out_w=width, out_y=0, out_h=height)
    pre.on_tile_completed(planes, tile, width, height)
    assert started.wait(5)
    if drop == "reset":
        pre.reset()
    else:
        pre.close(cancel=True)
    assert running == []


_STOPPED_SAVE_CHILD = """
import sys, tempfile, threading
from pathlib import Path
import numpy as np
from localsr.core import png_writer
from localsr.core.image_io import ImageManager
from localsr.core.output_writer import OutputWriter
from localsr.core.tiling import generate_tiles

fmt, bit_depth, tmp = sys.argv[1], int(sys.argv[2]), sys.argv[3]
width, height = 384, 320
dtype = np.uint16 if bit_depth == 16 else np.uint8
planes = np.random.default_rng(0).integers(
    0, np.iinfo(dtype).max, (3, height, width), dtype=dtype
)
tiles = list(generate_tiles(width // 2, height // 2, tile_size=64, halo=0, scale=2))
with OutputWriter((3, height, width), dtype=dtype, temporary_directory=tmp) as writer:
    pre = png_writer.StripPrecompressor(
        fmt=fmt, size=(width, height), bit_depth=bit_depth, channels=3, grayscale=False,
        filter_mode="sub" if (fmt == "png" and bit_depth == 16)
        else ("" if fmt == "tiff" else "average"),
        level=2 if bit_depth == 16 else 3,
    )
    for t in tiles:
        writer.write_tile(planes[:, t.out_y:t.out_y + t.out_h, t.out_x:t.out_x + t.out_w],
                          t.out_x, t.out_y)
        pre.on_tile_completed(writer.mmap, t, width, height)
    writer.strip_precompressor = pre
    cancel = threading.Event()
    cancel.set()
    try:
        ImageManager().save(
            writer, str(Path(tmp) / ("o." + fmt)), format="tif" if fmt == "tiff" else fmt,
            quality=95, preserve_metadata=False, icc_profile=None, safe_exif={}, scale=2,
            output_scale=2, output_bit_depth=bit_depth, cancel_event=cancel,
        )
        result = "saved"
    except Exception as exc:
        result = type(exc).__name__
    print("RESULT", result, "closed=%s pool=%s" % (pre.closed, pre._pool is not None), flush=True)
"""


@pytest.mark.parametrize("fmt,bit_depth", [("png", 8), ("png", 16), ("tiff", 16)])
def test_a_save_stopped_before_it_writes_closes_the_precompressor(tmp_path, fmt, bit_depth):
    # The save takes the precompressor off the writer. If it then stops before it writes,
    # nobody else closes it, and its strips read the writer's memmap after it is unmapped:
    # the worker dies with SIGSEGV. A child process, so a crash fails this test only.
    import os
    import subprocess
    import sys
    from pathlib import Path

    src = str(Path(png_writer.__file__).resolve().parents[2])
    env = {**os.environ, "PYTHONPATH": src + os.pathsep + os.environ.get("PYTHONPATH", "")}
    done = subprocess.run(
        [sys.executable, "-c", _STOPPED_SAVE_CHILD, fmt, str(bit_depth), str(tmp_path)],
        capture_output=True,
        text=True,
        env=env,
        timeout=120,
    )
    assert done.returncode == 0, (done.returncode, done.stdout, done.stderr[-2000:])
    assert "RESULT saved" not in done.stdout
    assert "closed=True pool=False" in done.stdout, done.stdout
