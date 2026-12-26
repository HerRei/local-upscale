"""Tests for fast multi-threaded photo export paths (PNG 8/16, TIFF 8/16, HEIC ImageIO, WebP)."""

from __future__ import annotations

import io
import struct
import subprocess
import sys
import threading
import zlib

import cv2
import numpy as np
import pytest
import tifffile
from PIL import Image, ImageCms

from localsr.core import image_io, image_io_16bit, png_writer
from localsr.core.image_io import ImageManager, open_image
from localsr.core.image_io_16bit import read_png_16, read_tiff_16, write_png_16, write_tiff_16

SRGB = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()


def _photo_u8(width: int, height: int, seed: int = 11) -> np.ndarray:
    rng = np.random.default_rng(seed)
    x = (np.arange(width, dtype=np.int32) * 255 // max(1, width - 1)).astype(np.int16)
    y = (np.arange(height, dtype=np.int32) * 255 // max(1, height - 1)).astype(np.int16)
    planes = np.empty((3, height, width), dtype=np.uint8)
    for c, base in enumerate(
        (
            np.broadcast_to(x, (height, width)),
            np.broadcast_to(y[:, None], (height, width)),
            ((np.arange(height, dtype=np.int16)[:, None] + np.arange(width, dtype=np.int16)) & 255),
        )
    ):
        noise = rng.integers(-5, 6, size=(height, width), dtype=np.int16)
        np.add(base, noise, out=noise)
        np.clip(noise, 0, 255, out=noise)
        planes[c] = noise
    return planes


def _photo_u16(width: int, height: int, seed: int = 17) -> np.ndarray:
    rng = np.random.default_rng(seed)
    x = (np.arange(width, dtype=np.int32) * 65535 // max(1, width - 1)).astype(np.int32)
    y = (np.arange(height, dtype=np.int32) * 65535 // max(1, height - 1)).astype(np.int32)
    planes = np.empty((3, height, width), dtype=np.uint16)
    for c, base in enumerate(
        (
            np.broadcast_to(x, (height, width)),
            np.broadcast_to(y[:, None], (height, width)),
            np.broadcast_to((x + y[:, None]) // 2, (height, width)),
        )
    ):
        noise = rng.integers(-200, 201, size=(height, width), dtype=np.int32)
        planes[c] = np.clip(base + noise, 0, 65535).astype(np.uint16)
    return planes


def _png_chunks(data: bytes) -> list[tuple[bytes, bytes]]:
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    pos = 8
    out = []
    while pos < len(data):
        length, kind = struct.unpack(">I4s", data[pos : pos + 8])
        payload = data[pos + 8 : pos + 8 + length]
        crc = struct.unpack(">I", data[pos + 8 + length : pos + 12 + length])[0]
        assert (zlib.crc32(kind + payload) & 0xFFFFFFFF) == crc
        out.append((kind, payload))
        pos += 12 + length
    return out


# --- 1. Shared zlib-ng helper and PNG 8-bit improvements ---


def test_zlib_compress_round_trips_and_falls_back(monkeypatch):
    payload = np.random.default_rng(3).integers(0, 256, 65_536, dtype=np.uint8).tobytes()
    compressed = png_writer.zlib_compress(payload, level=3)
    assert zlib.decompress(compressed) == payload
    monkeypatch.setattr(png_writer, "_NATIVE", None)
    fallback = png_writer.zlib_compress(payload, level=3)
    assert zlib.decompress(fallback) == payload


def test_png_min_pixels_covers_12mp_and_respects_fast_export_switch(monkeypatch):
    assert png_writer.MIN_PIXELS == 2_000_000
    assert png_writer.effective_min_pixels() == 2_000_000
    monkeypatch.setenv("LOCALSR_FAST_EXPORT", "0")
    assert png_writer.effective_min_pixels() == 16_000_000
    # Explicit monkeypatch of MIN_PIXELS still takes precedence for tests.
    monkeypatch.setattr(png_writer, "MIN_PIXELS", 0)
    assert png_writer.effective_min_pixels() == 0


@pytest.mark.parametrize("color_type,channels", [(2, 3), (6, 4)])
@pytest.mark.parametrize("filter_mode", ["average", "sub"])
@pytest.mark.parametrize(
    "size,strip_rows", [((1, 1), 64), ((1, 150), 7), ((257, 1), 64), ((313, 197), 13)]
)
def test_write_png_8bit_fast_filters_rgb_and_rgba_exact(
    color_type, channels, filter_mode, size, strip_rows
):
    w, h = size
    rgb = _photo_u8(w, h, seed=21).transpose(1, 2, 0)
    if channels == 4:
        alpha = (np.arange(h, dtype=np.uint8)[:, None] * 7 + np.arange(w, dtype=np.uint8)) & 255
        hwc = np.ascontiguousarray(np.dstack((rgb, alpha)))
        mode = "RGBA"
    else:
        hwc = np.ascontiguousarray(rgb)
        mode = "RGB"
    exif = Image.Exif()
    exif[274], exif[315], exif[40962], exif[40963] = 1, "Fast PNG", w, h
    options = {"icc_profile": SRGB, "exif": exif, "dpi": (300, 300)}

    buf = io.BytesIO()
    png_writer.write_png(
        buf,
        (w, h),
        lambda top, bottom: hwc[top:bottom],
        options=options,
        color_type=color_type,
        filter_mode=filter_mode,
        strip_rows=strip_rows,
        threads=3,
    )
    with Image.open(io.BytesIO(buf.getvalue())) as decoded:
        decoded.load()
        assert decoded.mode == mode
        assert np.array_equal(np.asarray(decoded), hwc)
        assert decoded.info.get("icc_profile") == SRGB
        assert decoded.getexif().get(315) == "Fast PNG"
        assert tuple(round(v) for v in decoded.info["dpi"]) == (300, 300)


def test_png_8bit_average_filter_used_by_save_from_writer_and_flippable(tmp_path, monkeypatch):
    monkeypatch.setattr(png_writer, "MIN_PIXELS", 0)
    planes = _photo_u8(120, 90, seed=31)
    fast_out = tmp_path / "fast.png"
    mgr = ImageManager()
    mgr.save_from_writer(planes, str(fast_out), "png", 98, True, SRGB, {315: "Artist"}, 4)
    assert mgr.wrote_in_strips is True
    chunks = _png_chunks(fast_out.read_bytes())
    raw_scanlines = zlib.decompress(b"".join(d for k, d in chunks if k == b"IDAT"))
    span = 120 * 3 + 1
    filter_bytes = {raw_scanlines[row * span] for row in range(90)}
    assert filter_bytes == {3}, f"expected PNG average filter (3), got {filter_bytes}"

    # Flipping LOCALSR_FAST_EXPORT=0 reverts to Pillow-matching adaptive filter (not all-3).
    monkeypatch.setenv("LOCALSR_FAST_EXPORT", "0")
    legacy_out = tmp_path / "legacy.png"
    mgr2 = ImageManager()
    mgr2.save_from_writer(planes, str(legacy_out), "png", 98, True, SRGB, {315: "Artist"}, 4)
    chunks_legacy = _png_chunks(legacy_out.read_bytes())
    raw_legacy = zlib.decompress(b"".join(d for k, d in chunks_legacy if k == b"IDAT"))
    filter_bytes_legacy = {raw_legacy[row * span] for row in range(90)}
    assert 3 not in filter_bytes_legacy
    # Decoded pixels must be identical between fast and legacy.
    with Image.open(fast_out) as im_f, Image.open(legacy_out) as im_l:
        assert np.array_equal(np.asarray(im_f), np.asarray(im_l))
        assert im_f.info == im_l.info


# --- 2. 16-bit PNG multi-threaded zlib-ng writer ---


@pytest.mark.parametrize("channels", [1, 3, 4])
@pytest.mark.parametrize("size", [(1, 1), (23, 19), (211, 137)])
def test_write_png_16_fast_strip_encoder_exact_and_metadata(tmp_path, channels, size):
    w, h = size
    rgb16 = _photo_u16(w, h, seed=41).transpose(1, 2, 0)
    if channels == 1:
        arr = np.ascontiguousarray(rgb16[:, :, 0])
        expected_ctype = 0
    elif channels == 3:
        arr = np.ascontiguousarray(rgb16)
        expected_ctype = 2
    else:
        alpha = _photo_u16(w, h, seed=42)[0]
        arr = np.ascontiguousarray(np.dstack((rgb16, alpha)))
        expected_ctype = 6

    exif = Image.Exif()
    exif[274], exif[315], exif[40962], exif[40963] = 1, "PNG16 Artist", w, h
    out = tmp_path / f"p16_{channels}_{w}x{h}.png"
    write_png_16(out, arr, icc_profile=SRGB, exif_bytes=exif.tobytes(), ppi=300)

    data = out.read_bytes()
    chunks = _png_chunks(data)
    kinds = [k for k, _ in chunks]
    assert b"iCCP" in kinds and b"eXIf" in kinds and b"pHYs" in kinds
    # Fast strip writer uses Sub filter (1) on all scanlines.
    raw_scanlines = zlib.decompress(b"".join(d for k, d in chunks if k == b"IDAT"))
    span = w * channels * 2 + 1
    assert {raw_scanlines[row * span] for row in range(h)} == {1}

    decoded, ctype = read_png_16(data)
    assert ctype == expected_ctype
    assert np.array_equal(decoded, arr)
    with Image.open(out) as pil_im:
        assert pil_im.info.get("icc_profile") == SRGB
        assert pil_im.getexif().get(315) == "PNG16 Artist"
        assert tuple(round(v) for v in pil_im.info["dpi"]) == (300, 300)


def test_save_16bit_png_streams_without_cv2_imencode_and_respects_switch(tmp_path, monkeypatch):
    planes = _photo_u16(180, 140, seed=51)
    # Fail if cv2.imencode is called while fast 16-bit PNG is enabled.
    monkeypatch.setattr(
        image_io_16bit.cv2,
        "imencode",
        lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("cv2.imencode should not run")),
    )
    out = tmp_path / "streamed16.png"
    mgr = ImageManager()
    mgr.save_from_writer(
        planes,
        str(out),
        "png",
        98,
        True,
        SRGB,
        {315: "Stream16"},
        4,
        output_bit_depth=16,
        ppi=240,
    )
    dec, ctype = read_png_16(out)
    assert ctype == 2
    assert np.array_equal(dec, planes.transpose(1, 2, 0))
    with Image.open(out) as pil_im:
        assert pil_im.info.get("icc_profile") == SRGB
        assert pil_im.getexif().get(315) == "Stream16"


def test_save_16bit_png_streaming_handles_grayscale_and_alpha(tmp_path):
    planes = _photo_u16(100, 80, seed=53)
    alpha16 = _photo_u16(100, 80, seed=54)[0]
    out_fast = tmp_path / "fast_ga.png"
    out_legacy = tmp_path / "legacy_ga.png"

    mgr_fast = ImageManager()
    mgr_fast.grayscale = True
    mgr_fast.alpha_channel = Image.fromarray(alpha16)
    mgr_fast.save_from_writer(
        planes, str(out_fast), "png", 98, True, SRGB, {315: "GA"}, 1, output_bit_depth=16
    )

    # Compare bit-for-bit against legacy path.
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("LOCALSR_FAST_EXPORT", "0")
        mgr_leg = ImageManager()
        mgr_leg.grayscale = True
        mgr_leg.alpha_channel = Image.fromarray(alpha16)
        mgr_leg.save_from_writer(
            planes, str(out_legacy), "png", 98, True, SRGB, {315: "GA"}, 1, output_bit_depth=16
        )

    dec_f, ct_f = read_png_16(out_fast)
    dec_l, ct_l = read_png_16(out_legacy)
    assert ct_f == ct_l == 6
    assert np.array_equal(dec_f, dec_l)


# --- 3. 16-bit and 8-bit TIFF multi-threaded zlib-ng + predictor=2 ---


@pytest.mark.parametrize("has_alpha", [False, True])
def test_write_tiff_16_uses_horizontal_predictor_strips_and_preserves_metadata(tmp_path, has_alpha):
    w, h = 190, 150
    rgb16 = _photo_u16(w, h, seed=61).transpose(1, 2, 0)
    if has_alpha:
        alpha = _photo_u16(w, h, seed=62)[0]
        arr = np.ascontiguousarray(np.dstack((rgb16, alpha)))
    else:
        arr = np.ascontiguousarray(rgb16)

    out = tmp_path / f"out16_{has_alpha}.tif"
    write_tiff_16(
        out,
        arr,
        icc_profile=SRGB,
        exif_dict={
            274: 1,
            306: "2026:12:15 00:00:00",
            315: "TIFF16 Artist",
            33432: "CC0",
            40962: w,
            40963: h,
        },
        ppi=300,
    )
    with tifffile.TiffFile(out) as tf:
        page = tf.pages[0]
        assert int(page.compression) == 8  # ADOBE_DEFLATE
        assert int(page.predictor) == 2  # HORIZONTAL
        assert page.rowsperstrip == 64
        assert 305 not in page.tags  # no software tag
        assert page.tags[34675].value == SRGB
        assert page.tags[315].value == "TIFF16 Artist"
        assert np.array_equal(page.asarray(), arr)

    # Also verify read_tiff_16 and OpenCV decode it cleanly.
    assert np.array_equal(read_tiff_16(out), arr)
    cv_dec = cv2.imread(str(out), cv2.IMREAD_UNCHANGED)
    assert cv_dec is not None and cv_dec.dtype == np.uint16
    cv_rgb = cv2.cvtColor(cv_dec, cv2.COLOR_BGRA2RGBA if has_alpha else cv2.COLOR_BGR2RGB)
    assert np.array_equal(cv_rgb, arr)


@pytest.mark.parametrize("has_alpha", [False, True])
@pytest.mark.parametrize("preserve", [True, False])
def test_save_8bit_tiff_uses_fast_strips_predictor_and_matches_pillow_metadata(
    tmp_path, has_alpha, preserve
):
    w, h = 200, 150
    planes = _photo_u8(w, h, seed=71)
    out = tmp_path / f"out8_{has_alpha}_{preserve}.tif"
    mgr = ImageManager()
    if has_alpha:
        mgr.alpha_channel = Image.fromarray(np.full((h, w), 123, dtype=np.uint8), mode="L")
    mgr.save_from_writer(
        planes,
        str(out),
        "tif",
        98,
        preserve,
        SRGB,
        {306: "2026:12:15 00:00:00", 315: "TIFF8 Artist", 33432: "CC0"},
        1,
        ppi=300,
    )
    with tifffile.TiffFile(out) as tf:
        page = tf.pages[0]
        assert int(page.compression) == 8
        assert int(page.predictor) == 2
        assert page.rowsperstrip == 64
        assert 305 not in page.tags
    with Image.open(out) as pil_im:
        assert pil_im.size == (w, h)
        assert pil_im.mode == ("RGBA" if has_alpha else "RGB")
        expected = planes.transpose(1, 2, 0)
        if has_alpha:
            expected = np.dstack((expected, np.full((h, w), 123, dtype=np.uint8)))
        assert np.array_equal(np.asarray(pil_im), expected)
        assert tuple(round(v) for v in pil_im.info["dpi"]) == (300, 300)
        ex = pil_im.getexif()
        assert ex[282] == 300 and ex[283] == 300 and ex[296] == 2
        if preserve:
            assert pil_im.info.get("icc_profile") == SRGB
            assert ex[274] == 1 and ex[315] == "TIFF8 Artist"
            assert ex[40962] == w and ex[40963] == h
        else:
            assert "icc_profile" not in pil_im.info
            assert 315 not in ex and 274 not in ex


def test_fast_tiff_cancel_leaves_no_temp_file(tmp_path):
    planes = _photo_u8(200, 260, seed=75)
    cancel = threading.Event()
    cancel.set()
    out = tmp_path / "cancelled.tif"
    with pytest.raises(InterruptedError):
        ImageManager().save_from_writer(
            planes, str(out), "tif", 98, False, None, {}, 1, cancel_event=cancel
        )
    assert list(tmp_path.iterdir()) == []


# --- 4. macOS ImageIO HEIC direct encoder ---


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS ImageIO HEIC is darwin-only")
def test_heic_uses_macos_imageio_without_sips_subprocess(tmp_path, monkeypatch):
    planes = _photo_u8(128, 96, seed=81)
    monkeypatch.setattr(
        image_io.subprocess,
        "run",
        lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("sips subprocess should not run")),
    )
    out = tmp_path / "direct.heic"
    ImageManager().save_from_writer(
        planes, str(out), "heic", 95, True, SRGB, {315: "ImageIO Artist", 33432: "CC0"}, 1, ppi=300
    )
    assert out.is_file() and out.stat().st_size > 0
    # Re-enable subprocess.run for open_image (which uses sips to decode HEIC)
    monkeypatch.undo()
    decoded = open_image(out)
    assert decoded.size == (128, 96)
    assert decoded.info.get("icc_profile")
    assert decoded.getexif().get(315) == "ImageIO Artist"
    assert decoded.getexif().get(33432) == "CC0"
    assert tuple(round(v) for v in decoded.info["dpi"]) == (300, 300)


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS ImageIO HEIC is darwin-only")
def test_heic_falls_back_to_sips_when_switch_off_or_imageio_fails(tmp_path, monkeypatch):
    planes = _photo_u8(64, 64, seed=82)
    called = []
    real_run = subprocess.run

    def spy_run(cmd, *args, **kwargs):
        called.append(cmd)
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(image_io.subprocess, "run", spy_run)
    monkeypatch.setenv("LOCALSR_FAST_EXPORT", "0")
    out = tmp_path / "fallback.heic"
    ImageManager().save_from_writer(planes, str(out), "heic", 90, True, SRGB, {315: "Sips"}, 1)
    assert any("/usr/bin/sips" in c for c in called)
    assert out.is_file() and out.stat().st_size > 0


# --- 5. WebP method=4 default with switch ---


def test_webp_uses_method_4_by_default_and_method_6_when_switch_off(tmp_path, monkeypatch):
    seen_methods: list[int | None] = []
    real_save = Image.Image.save

    def spy_save(self, fp, *args, **kwargs):
        if kwargs.get("format") == "WEBP":
            seen_methods.append(kwargs.get("method"))
        return real_save(self, fp, *args, **kwargs)

    monkeypatch.setattr(Image.Image, "save", spy_save)
    planes = _photo_u8(64, 48, seed=91)
    ImageManager().save_from_writer(
        planes, str(tmp_path / "fast.webp"), "webp", 98, False, None, {}, 1
    )
    monkeypatch.setenv("LOCALSR_FAST_EXPORT", "0")
    ImageManager().save_from_writer(
        planes, str(tmp_path / "legacy.webp"), "webp", 98, False, None, {}, 1
    )
    monkeypatch.setenv("LOCALSR_WEBP_METHOD", "2")
    ImageManager().save_from_writer(
        planes, str(tmp_path / "custom.webp"), "webp", 98, False, None, {}, 1
    )
    assert seen_methods == [4, 6, 2]


# --- 6. BigTIFF selection for oversized compressed TIFF outputs (PYE-03) ---

_CLASSIC_TIFF_LIMIT = 2**32 - 2**25


def _height_just_below_and_above(
    width: int, channels: int, itemsize: int, *, rowsperstrip: int | None
) -> tuple[int, int]:
    """Find consecutive heights whose conservative deflated TIFF bound crosses CLASSIC_TIFF_LIMIT."""
    row_bytes = width * channels * itemsize
    effective_rps = (
        max(1, 262_144 // max(1, row_bytes)) if rowsperstrip is None else max(1, rowsperstrip)
    )

    def _bound(h: int) -> int:
        raw = row_bytes * h
        strips = (h + effective_rps - 1) // effective_rps
        deflate = (raw >> 12) + (raw >> 14) + (raw >> 25) + strips * 16
        return 1024 + raw + deflate + strips * 8

    # Binary search for the smallest height whose bound exceeds _CLASSIC_TIFF_LIMIT.
    lo, hi = 1, _CLASSIC_TIFF_LIMIT // row_bytes + 100
    while lo < hi:
        mid = (lo + hi) // 2
        if _bound(mid) > _CLASSIC_TIFF_LIMIT:
            hi = mid
        else:
            lo = mid + 1
    assert _bound(lo - 1) <= _CLASSIC_TIFF_LIMIT < _bound(lo)
    return lo - 1, lo


def test_write_tiff_strips_selects_bigtiff_across_classic_limit(monkeypatch):
    calls: list[dict] = []
    monkeypatch.setattr(image_io_16bit.tifffile, "imwrite", lambda *_a, **kw: calls.append(kw))
    monkeypatch.setattr(image_io_16bit, "_tiff_compress_strip", lambda *_a, **_kw: b"")

    below_h, above_h = _height_just_below_and_above(10_000, 3, 2, rowsperstrip=64)

    for w, h, ch, dtype, icc in [
        (8_000, 6_000, 3, np.uint16, None),
        (10_000, below_h, 3, np.uint16, None),
        (10_000, above_h, 3, np.uint16, None),
        (32_000, 24_000, 3, np.uint16, None),
        (10_000, below_h, 3, np.uint16, b"x" * 200_000),
    ]:
        image_io_16bit.write_tiff_strips(
            io.BytesIO(),
            (w, h),
            ch,
            dtype,
            lambda _t, _b, _ch=ch, _dt=dtype: np.empty((1, 1, _ch), dtype=_dt),
            icc_profile=icc,
            rowsperstrip=64,
            threads=1,
        )

    assert [c.get("bigtiff") for c in calls] == [False, False, True, True, True]


def test_write_tiff_16_fallback_selects_bigtiff_across_classic_limit(monkeypatch):
    monkeypatch.setenv("LOCALSR_TIFF_FAST", "0")
    calls: list[dict] = []
    monkeypatch.setattr(image_io_16bit.tifffile, "imwrite", lambda *_a, **kw: calls.append(kw))

    class _FakeArray:
        def __init__(self, shape: tuple[int, ...], dtype: np.dtype):
            self.shape = shape
            self.ndim = len(shape)
            self.dtype = dtype

    monkeypatch.setattr(image_io_16bit.np, "ascontiguousarray", lambda arr, dtype=None: arr)

    below_h, above_h = _height_just_below_and_above(10_000, 3, 2, rowsperstrip=None)

    for h in (6_000, below_h, above_h, 24_000):
        w = 32_000 if h == 24_000 else 10_000
        image_io_16bit.write_tiff_16(io.BytesIO(), _FakeArray((h, w, 3), np.dtype(np.uint16)))

    assert [c.get("bigtiff") for c in calls] == [False, False, True, True]


def test_save_tiff_8bit_pillow_fallback_refuses_bigtiff(monkeypatch):
    monkeypatch.setenv("LOCALSR_TIFF_FAST", "0")

    class _FakeImage:
        width = 32_000
        height = 35_000
        mode = "RGBA"

        def getbands(self):
            return ("R", "G", "B", "A")

        def save(self, *_a, **_kw):
            raise AssertionError("Pillow compressed TIFF writer must not be called for BigTIFF")

    with pytest.raises(ValueError, match="BigTIFF"):
        image_io._save_tiff_8bit(_FakeImage(), io.BytesIO(), {}, None, None)


def test_require_image_room_rejects_8bit_tiff_needing_bigtiff_on_fallback(tmp_path, monkeypatch):
    from localsr.core.disk_space import require_image_room

    monkeypatch.setenv("LOCALSR_TIFF_FAST", "0")
    data = {
        "output_path": str(tmp_path / "huge.tif"),
        "output_format": "tif",
        "output_bit_depth": 8,
        "target_pixels": [32_000, 35_000],
    }
    with pytest.raises(ValueError, match="BigTIFF"):
        require_image_room(data, 8_000, 8_750, 4, alpha=True)


def test_write_tiff_strips_simulated_4gb_plus_succeeds_as_bigtiff(monkeypatch):
    class _FakeBytes(bytes):
        def __new__(cls, nbytes: int):
            obj = super().__new__(cls, b"\x00")
            obj._fake_len = nbytes
            return obj

        def __len__(self) -> int:
            return self._fake_len

    class _CountingFile(io.RawIOBase):
        def __init__(self):
            self.pos = 0
            self.end = 0
            self.header = bytearray()

        def writable(self) -> bool:
            return True

        def seekable(self) -> bool:
            return True

        def tell(self) -> int:
            return self.pos

        def seek(self, offset: int, whence: int = 0) -> int:
            if whence == 0:
                self.pos = offset
            elif whence == 1:
                self.pos += offset
            elif whence == 2:
                self.pos = self.end + offset
            return self.pos

        def write(self, b) -> int:
            data = bytes(b)
            if self.pos < 16:
                end = min(16, self.pos + len(data))
                if len(self.header) < end:
                    self.header.extend(b"\x00" * (end - len(self.header)))
                self.header[self.pos : end] = data[: end - self.pos]
            self.pos += len(data)
            self.end = max(self.end, self.pos)
            return len(data)

    orig_write = tifffile.FileHandle.write

    def _fake_write(self, data):
        if isinstance(data, _FakeBytes):
            self._fh.seek(data._fake_len, 1)
            return data._fake_len
        return orig_write(self, data)

    width, height, channels, rowsperstrip = 32_000, 24_000, 3, 64
    strip_nbytes = width * rowsperstrip * channels * 2
    monkeypatch.setattr(tifffile.FileHandle, "write", _fake_write)
    monkeypatch.setattr(
        image_io_16bit, "_tiff_compress_strip", lambda *_a, **_kw: _FakeBytes(strip_nbytes)
    )

    fh = _CountingFile()
    image_io_16bit.write_tiff_strips(
        fh,
        (width, height),
        channels,
        np.uint16,
        lambda _t, _b: None,
        rowsperstrip=rowsperstrip,
        threads=1,
    )
    assert bytes(fh.header[:4]) in (b"II+\x00", b"MM\x00+")
