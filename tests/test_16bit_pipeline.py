"""End-to-end 16-bit photo pipeline tests: I/O, validation, metadata, memory, and 8-bit parity."""

from __future__ import annotations

import io
import struct
import sys
import threading
import zlib
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import cv2
import numpy as np
import pytest
import tifffile
import torch
from PIL import Image, ImageCms
from test_image_io import _grey_profile

from localsr.core import disk_space
from localsr.core.image_io import ImageManager
from localsr.core.inference import InferenceEngine
from localsr.core.live_preview import encode_preview_jpeg
from localsr.core.model_adapter import NormalizedModelInfo
from localsr.core.output_writer import OutputWriter
from localsr.worker import image_batch
from localsr.worker.image_job import ImageJobRunner
from localsr.worker.request_validation import InvalidRequest, validate_image_job
from localsr.worker.server import _engine_features


def _srgb_bytes() -> bytes:
    return ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()


def _without_icc_date(profile: bytes | None) -> bytes | None:
    """An ICC profile minus its creation time (header bytes 24-35), which LittleCMS stamps."""
    return None if profile is None else profile[:24] + profile[36:]


def _encode_png(
    arr: np.ndarray,
    color_type: int,
    bit_depth: int = 16,
    *,
    interlace: int = 0,
    icc_profile: bytes | None = None,
    exif_bytes: bytes | None = None,
) -> bytes:
    """Minimal pure-Python PNG writer for test fixtures (supports 8/16-bit and Adam7)."""
    h, w = arr.shape[:2]
    channels = 1 if arr.ndim == 2 else arr.shape[2]
    dtype = ">u2" if bit_depth == 16 else "u1"
    adam7 = (
        (0, 0, 8, 8),
        (4, 0, 8, 8),
        (0, 4, 4, 8),
        (2, 0, 4, 4),
        (0, 2, 2, 4),
        (1, 0, 2, 2),
        (0, 1, 1, 2),
    )
    passes = adam7 if interlace else ((0, 0, 1, 1),)
    scanlines = bytearray()
    for x0, y0, dx, dy in passes:
        sub = arr[y0::dy, x0::dx]
        if sub.shape[0] == 0 or sub.shape[1] == 0:
            continue
        raw = np.ascontiguousarray(sub, dtype=dtype).view(np.uint8)
        row_bytes = sub.shape[1] * channels * (2 if bit_depth == 16 else 1)
        raw_2d = raw.reshape(sub.shape[0], row_bytes)
        for row in raw_2d:
            scanlines.append(0)
            scanlines.extend(row.tobytes())

    def chunk(tag: bytes, payload: bytes) -> bytes:
        return (
            struct.pack(">I", len(payload))
            + tag
            + payload
            + struct.pack(">I", zlib.crc32(tag + payload) & 0xFFFFFFFF)
        )

    ihdr = struct.pack(">IIBBBBB", w, h, bit_depth, color_type, 0, 0, interlace)
    parts = [b"\x89PNG\r\n\x1a\n", chunk(b"IHDR", ihdr)]
    if icc_profile:
        parts.append(chunk(b"iCCP", b"ICC Profile\x00\x00" + zlib.compress(icc_profile)))
    if exif_bytes:
        raw_exif = exif_bytes[6:] if exif_bytes.startswith(b"Exif\x00\x00") else exif_bytes
        parts.append(chunk(b"eXIf", raw_exif))
    parts.append(chunk(b"IDAT", zlib.compress(bytes(scanlines))))
    parts.append(chunk(b"IEND", b""))
    return b"".join(parts)


def _decode_png_16(data: bytes) -> tuple[int, int, int, int, np.ndarray, dict[bytes, bytes]]:
    """Verify a PNG's IHDR bit depth and decode its raw 16-bit sample array."""
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    pos = 8
    chunks: dict[bytes, list[bytes]] = {}
    while pos < len(data):
        length, tag = struct.unpack(">I4s", data[pos : pos + 8])
        body = data[pos + 8 : pos + 8 + length]
        crc = struct.unpack(">I", data[pos + 8 + length : pos + 12 + length])[0]
        assert (zlib.crc32(tag + body) & 0xFFFFFFFF) == crc
        chunks.setdefault(tag, []).append(body)
        pos += 12 + length
        if tag == b"IEND":
            break
    w, h, depth, colour, comp, filt, interlace = struct.unpack(">IIBBBBB", chunks[b"IHDR"][0])
    assert (comp, filt, interlace) == (0, 0, 0)
    assert depth == 16
    assert colour in (0, 2, 4, 6)
    decoded = cv2.imdecode(np.frombuffer(data, dtype=np.uint8), cv2.IMREAD_UNCHANGED)
    assert decoded is not None and decoded.dtype == np.uint16
    if colour == 2:
        pixels = cv2.cvtColor(decoded, cv2.COLOR_BGR2RGB)
    elif colour == 6:
        pixels = cv2.cvtColor(decoded, cv2.COLOR_BGRA2RGBA)
    elif colour == 4:
        pixels = np.stack((decoded[:, :, 0], decoded[:, :, 3]), axis=-1)
    else:
        pixels = decoded
    extra = {k: b"".join(v) for k, v in chunks.items() if k not in (b"IHDR", b"IDAT", b"IEND")}
    return w, h, depth, colour, pixels, extra


class _Identity1xModel(torch.nn.Module):
    def forward(self, x: torch.Tensor) -> torch.Tensor:
        return x


def _identity_engine_and_adapter():
    info = NormalizedModelInfo("Identity", 1, 3, 3, True, False, 1, 1, "identity.pth", [])
    adapter = SimpleNamespace(
        inspect=lambda _path: info,
        load=lambda _path, _dev, _prec: (_Identity1xModel().eval(), info),
        release=lambda: None,
        status_callback=None,
        cancel_event=None,
        allow_unverified_checkpoints=True,
        approved_checkpoint=None,
    )
    engine = InferenceEngine(adapter)
    return engine, adapter, info


def _run_identity_job(
    tmp_path: Path,
    source_path: Path,
    output_path: Path,
    fmt: str,
    bit_depth: int,
    *,
    preserve_metadata: bool = True,
    photo_bit_depth: str | None = None,
):
    engine, adapter, _ = _identity_engine_and_adapter()
    scratch = tmp_path / "scratch"
    scratch.mkdir(exist_ok=True)
    emitted = []
    runner = ImageJobRunner(
        engine=engine,
        model_adapter=adapter,
        cancel_event=threading.Event(),
        emit=emitted.append,
        emit_preview=lambda _pkt: None,
        preview_factory=lambda *a, **k: SimpleNamespace(
            close=lambda: None, submit=lambda **_: False
        ),
    )
    data = {
        "job_id": f"job-{bit_depth}",
        "image_path": str(source_path),
        "model_path": "identity.pth",
        "output_path": str(output_path),
        "scratch_directory": str(scratch),
        "output_temporary_directory": str(scratch),
        "output_format": fmt,
        "output_bit_depth": bit_depth,
        "device": "cpu",
        "tile_size": 64,
        "halo": 8,
        "precision": "fp32",
        "jpeg_quality": 98,
        "preserve_metadata": preserve_metadata,
        "safe_memory": False,
        "preview_enabled": False,
        "output_scale": 1,
    }
    if photo_bit_depth is not None:
        data["photo_bit_depth"] = photo_bit_depth
    validate_image_job(data)
    runner.run(data["job_id"], data)
    return emitted


def _sample_rgb16(h: int = 19, w: int = 23) -> np.ndarray:
    rng = np.random.default_rng(70)
    arr = rng.integers(0, 65536, (h, w, 3), dtype=np.uint16)
    # Include exact 16-bit step differences that 8-bit quantization would collapse.
    arr[0, 0] = (1000, 1001, 1002)
    arr[0, 1] = (32767, 32768, 32769)
    arr[0, 2] = (65533, 65534, 65535)
    return arr


@pytest.mark.parametrize("interlace", [0, 1])
def test_16bit_rgb_png_round_trip_preserves_values_within_one_16bit_step(tmp_path, interlace):
    src_arr = _sample_rgb16()
    exif = Image.new("RGB", (23, 19)).getexif()
    exif[315] = "Hermes"
    exif[316] = "private-host"
    src_path = tmp_path / f"in_{interlace}.png"
    src_path.write_bytes(
        _encode_png(
            src_arr,
            color_type=2,
            bit_depth=16,
            interlace=interlace,
            icc_profile=_srgb_bytes(),
            exif_bytes=exif.tobytes(),
        )
    )
    out_path = tmp_path / f"out_{interlace}.png"
    _run_identity_job(tmp_path, src_path, out_path, "png", 16)

    w, h, depth, colour, decoded, extra = _decode_png_16(out_path.read_bytes())
    assert (w, h, depth, colour) == (23, 19, 16, 2)
    assert np.abs(decoded.astype(np.int32) - src_arr.astype(np.int32)).max() <= 1
    # Metadata allow-list + ICC survived and Pillow reads both back from the written PNG.
    assert b"iCCP" in extra and b"eXIf" in extra
    with Image.open(out_path) as pil_out:
        assert _without_icc_date(pil_out.info.get("icc_profile")) == _without_icc_date(
            _srgb_bytes()
        )
        out_exif = pil_out.getexif()
        assert out_exif[274] == 1
        assert out_exif[315] == "Hermes"
        assert out_exif[40962] == 23
        assert out_exif[40963] == 19
        assert 316 not in out_exif


def test_16bit_rgb_tiff_round_trip_preserves_values_within_one_16bit_step(tmp_path):
    src_arr = _sample_rgb16(17, 29)
    src_path = tmp_path / "in.tif"
    tifffile.imwrite(
        src_path,
        src_arr,
        photometric="rgb",
        iccprofile=_srgb_bytes(),
        extratags=[(315, "s", 0, "TIFF Artist", False), (316, "s", 0, "secret-host", False)],
    )
    out_path = tmp_path / "out.tif"
    _run_identity_job(tmp_path, src_path, out_path, "tif", 16)

    with tifffile.TiffFile(out_path) as tf:
        page = tf.pages[0]
        assert page.bitspersample == 16
        assert page.samplesperpixel == 3
        decoded = page.asarray()
        assert decoded.dtype == np.uint16
        assert np.abs(decoded.astype(np.int32) - src_arr.astype(np.int32)).max() <= 1
        assert 34675 in page.tags
        assert page.tags[315].value == "TIFF Artist"
        assert 316 not in page.tags
        assert 305 not in page.tags  # no tifffile.py software leakage


def test_16bit_rgba_png_round_trip_preserves_rgb_and_16bit_alpha(tmp_path):
    rng = np.random.default_rng(71)
    src_arr = rng.integers(0, 65536, (15, 21, 4), dtype=np.uint16)
    src_arr[0, 0, 3] = 1234
    src_arr[0, 1, 3] = 1235
    src_path = tmp_path / "in_rgba.png"
    src_path.write_bytes(_encode_png(src_arr, color_type=6, bit_depth=16))

    out_path = tmp_path / "out_rgba.png"
    _run_identity_job(tmp_path, src_path, out_path, "png", 16)

    w, h, depth, colour, decoded, _ = _decode_png_16(out_path.read_bytes())
    assert (w, h, depth, colour) == (21, 15, 16, 6)
    assert np.abs(decoded.astype(np.int32) - src_arr.astype(np.int32)).max() <= 1


def test_16bit_grey_png_round_trip_preserves_grey_precision_and_strips_chroma(tmp_path):
    rng = np.random.default_rng(72)
    src_grey = rng.integers(0, 65536, (16, 20), dtype=np.uint16)
    src_grey[0, :3] = [1000, 1001, 1002]
    src_path = tmp_path / "in_grey.png"
    src_path.write_bytes(_encode_png(src_grey, color_type=0, bit_depth=16))

    out_path = tmp_path / "out_grey.png"
    _run_identity_job(tmp_path, src_path, out_path, "png", 16)

    w, h, depth, colour, decoded, _ = _decode_png_16(out_path.read_bytes())
    assert (w, h, depth, colour) == (20, 16, 16, 2)
    assert (decoded[..., 0] == decoded[..., 1]).all()
    assert (decoded[..., 1] == decoded[..., 2]).all()
    assert np.abs(decoded[..., 0].astype(np.int32) - src_grey.astype(np.int32)).max() <= 1

    # Also verify a tinted model output on a 16-bit grey source keeps luma only without 8-bit collapse.
    manager = ImageManager()
    loaded = manager.load(str(src_path), bit_depth=16)
    assert loaded["grayscale"] is True
    tinted = np.full((3, 8, 8), 30000, dtype=np.uint16)
    tinted[0] = 30100
    tinted[2] = 29900
    tinted_out = tmp_path / "tinted_grey.png"
    manager.save_from_writer(
        tinted, str(tinted_out), "png", 98, False, None, {}, 1, output_bit_depth=16
    )
    _, _, _, _, tinted_decoded, _ = _decode_png_16(tinted_out.read_bytes())
    assert (tinted_decoded[..., 0] == tinted_decoded[..., 1]).all()
    assert 29950 < int(tinted_decoded[0, 0, 0]) < 30050


def _wide_rgb_profile(
    gamma: float = 1.0,
    *,
    primaries=((0.6097, 0.3111, 0.0195), (0.2053, 0.6257, 0.0609), (0.1492, 0.0632, 0.7446)),
) -> bytes:
    """Minimal ICC v2 RGB profile with wide primaries and a custom gamma TRC."""

    def s15(value: float) -> bytes:
        return struct.pack(">i", round(value * 65536))

    def xyz_tag(x: float, y: float, z: float) -> bytes:
        return b"XYZ \0\0\0\0" + s15(x) + s15(y) + s15(z)

    white = s15(0.9642) + s15(1.0) + s15(0.8249)
    name = b"Wide Test RGB\0"
    trc = b"curv\0\0\0\0" + struct.pack(">IH", 1, round(gamma * 256)) + b"\0\0"
    tags = [
        (b"desc", b"desc\0\0\0\0" + struct.pack(">I", len(name)) + name + b"\0" * 78),
        (b"wtpt", b"XYZ \0\0\0\0" + white),
        (b"rXYZ", xyz_tag(*primaries[0])),
        (b"gXYZ", xyz_tag(*primaries[1])),
        (b"bXYZ", xyz_tag(*primaries[2])),
        (b"rTRC", trc),
        (b"gTRC", trc),
        (b"bTRC", trc),
        (b"cprt", b"text\0\0\0\0none\0\0\0\0"),
    ]
    offset = 128 + 4 + 12 * len(tags)
    table, body = struct.pack(">I", len(tags)), b""
    for signature, payload in tags:
        payload += b"\0" * (-len(payload) % 4)
        table += signature + struct.pack(">II", offset + len(body), len(payload))
        body += payload
    header = struct.pack(">I", offset + len(body)) + b"lcms" + bytes([2, 0x10, 0, 0])
    header += b"mntrRGB XYZ " + struct.pack(">6H", 2026, 11, 9, 0, 0, 0) + b"acspAPPL"
    header += b"\0" * 24 + white + b"lcms" + b"\0" * 44
    return header + table + body


def test_16bit_grey_profile_keeps_16bit_precision_and_profile(tmp_path):
    levels = np.array([[0, 1000, 1001, 32768, 65535]], dtype=np.uint16)
    grey_icc = _grey_profile(1.0)
    path = tmp_path / "linear_grey16.png"
    path.write_bytes(_encode_png(levels, color_type=0, bit_depth=16, icc_profile=grey_icc))
    data = ImageManager().load(str(path), bit_depth=16)
    assert data["has_invalid_icc"] is False
    assert _without_icc_date(data["icc_profile"]) == _without_icc_date(_srgb_bytes())
    scaled = data["tensor"][0, 0].mul(65535.0).round().numpy().astype(np.int32)
    assert scaled[0] == 0 and scaled[4] == 65535
    # Adjacent 16-bit linear codes stay distinct after conversion to 16-bit sRGB.
    assert scaled[2] > scaled[1]
    assert 48000 <= scaled[3] <= 48400


def test_16bit_wide_gamut_icc_stays_unconverted_and_invalid_icc_warns(tmp_path):
    wide_icc = _wide_rgb_profile(1.0)
    src_arr = np.full((6, 8, 3), 20000, dtype=np.uint16)
    src_arr[0, 0] = (1000, 20000, 50000)
    src_png = tmp_path / "wide.png"
    src_png.write_bytes(_encode_png(src_arr, color_type=2, bit_depth=16, icc_profile=wide_icc))

    # 16-bit keeps pixels in the source colour space and preserves the source ICC profile unchanged.
    data16 = ImageManager().load(str(src_png), bit_depth=16)
    assert data16["has_invalid_icc"] is False
    assert data16["icc_profile"] == wide_icc
    loaded_u16 = data16["tensor"].permute(1, 2, 0).mul(65535.0).round().numpy().astype(np.uint16)
    assert np.array_equal(loaded_u16, src_arr)

    # 8-bit still converts to sRGB.
    data8 = ImageManager().load(str(src_png), bit_depth=8)
    assert data8["has_invalid_icc"] is False
    assert _without_icc_date(data8["icc_profile"]) == _without_icc_date(_srgb_bytes())
    assert int(round(float(data8["tensor"][0, 1, 0]) * 255)) > 120

    # Round-trip embeds the original wide-gamut ICC unchanged in both PNG and TIFF.
    out_png = tmp_path / "wide_out.png"
    out_tif = tmp_path / "wide_out.tif"
    _run_identity_job(tmp_path, src_png, out_png, "png", 16)
    _run_identity_job(tmp_path, src_png, out_tif, "tif", 16)
    with Image.open(out_png) as pil_png, Image.open(out_tif) as pil_tif:
        assert pil_png.info.get("icc_profile") == wide_icc
        assert pil_tif.info.get("icc_profile") == wide_icc

    # Invalid and mismatched ICC profiles warn identically to 8-bit and are not embedded.
    bad_png = tmp_path / "bad_icc.png"
    bad_png.write_bytes(_encode_png(src_arr, color_type=2, bit_depth=16, icc_profile=b"not-icc"))
    with pytest.warns(RuntimeWarning, match="Invalid ICC profile"):
        bad_data = ImageManager().load(str(bad_png), bit_depth=16)
    assert bad_data["has_invalid_icc"] is True
    assert bad_data["icc_profile"] is None

    bad_out = tmp_path / "bad_out.png"
    with pytest.warns(RuntimeWarning, match="Invalid ICC profile"):
        _run_identity_job(tmp_path, bad_png, bad_out, "png", 16)
    with Image.open(bad_out) as pil_bad:
        assert "icc_profile" not in pil_bad.info

    grey_bad = tmp_path / "grey_srgb_mismatch.png"
    grey_bad.write_bytes(
        _encode_png(
            np.full((4, 4), 10000, dtype=np.uint16),
            color_type=0,
            bit_depth=16,
            icc_profile=_srgb_bytes(),
        )
    )
    with pytest.warns(RuntimeWarning, match="Invalid ICC profile"):
        mismatch_data = ImageManager().load(str(grey_bad), bit_depth=16)
    assert mismatch_data["has_invalid_icc"] is True
    assert mismatch_data["icc_profile"] is None


def test_16bit_raw_develops_at_output_bps_16_and_round_trips(tmp_path, monkeypatch):
    src_path = tmp_path / "sample.dng"
    Image.new("RGB", (12, 8)).save(src_path, format="TIFF")
    raw_rgb16 = _sample_rgb16(8, 12)
    captured_kwargs = {}

    class FakeRaw:
        sizes = SimpleNamespace(width=12, height=8, raw_width=12, raw_height=8)

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

        def postprocess(self, **kwargs):
            captured_kwargs.update(kwargs)
            return (
                raw_rgb16 if kwargs.get("output_bps") == 16 else (raw_rgb16 >> 8).astype(np.uint8)
            )

    monkeypatch.setitem(
        sys.modules,
        "rawpy",
        SimpleNamespace(imread=lambda _p: FakeRaw(), ColorSpace=SimpleNamespace(sRGB=object())),
    )
    out_path = tmp_path / "raw_out.tif"
    _run_identity_job(tmp_path, src_path, out_path, "tif", 16)
    assert captured_kwargs["output_bps"] == 16
    decoded = tifffile.imread(out_path)
    assert decoded.dtype == np.uint16
    assert np.abs(decoded.astype(np.int32) - raw_rgb16.astype(np.int32)).max() <= 1


def test_8bit_source_with_output_bit_depth_16_produces_16bit_container(tmp_path):
    src_path = tmp_path / "src8.png"
    arr8 = np.array([[[10, 128, 250], [0, 255, 64]]], dtype=np.uint8)
    Image.fromarray(arr8, mode="RGB").save(src_path)
    out_path = tmp_path / "out16.png"
    _run_identity_job(tmp_path, src_path, out_path, "png", 16)

    w, h, depth, colour, decoded, _ = _decode_png_16(out_path.read_bytes())
    assert (w, h, depth, colour) == (2, 1, 16, 2)
    assert np.array_equal(decoded, arr8.astype(np.uint16) * 257)


def test_default_8bit_output_is_byte_identical_across_formats(tmp_path):
    rng = np.random.default_rng(88)
    arr8 = rng.integers(0, 256, (16, 24, 3), dtype=np.uint8)
    src_path = tmp_path / "in8.png"
    Image.fromarray(arr8, mode="RGB").save(src_path)

    for fmt in ("png", "tif", "jpg"):
        out_omitted = tmp_path / f"omitted.{fmt}"
        out_explicit = tmp_path / f"explicit8.{fmt}"

        # Baseline using direct 8-bit ImageManager path without bit_depth arg.
        engine, adapter, _ = _identity_engine_and_adapter()
        scratch = tmp_path / f"scratch_{fmt}"
        scratch.mkdir()
        runner = ImageJobRunner(
            engine=engine,
            model_adapter=adapter,
            cancel_event=threading.Event(),
            emit=lambda _m: None,
            emit_preview=lambda _p: None,
            preview_factory=lambda *a, **k: SimpleNamespace(
                close=lambda: None, submit=lambda **_: False
            ),
        )
        base_data = {
            "job_id": f"j-{fmt}",
            "image_path": str(src_path),
            "model_path": "identity.pth",
            "output_path": str(out_omitted),
            "scratch_directory": str(scratch),
            "output_temporary_directory": str(scratch),
            "output_format": fmt,
            "device": "cpu",
            "tile_size": 64,
            "halo": 8,
            "precision": "fp32",
            "jpeg_quality": 95,
            "preserve_metadata": False,
            "safe_memory": False,
            "preview_enabled": False,
            "output_scale": 1,
        }
        runner.run(f"j-{fmt}-omitted", base_data)
        runner.run(
            f"j-{fmt}-8",
            {**base_data, "output_path": str(out_explicit), "output_bit_depth": 8},
        )
        assert out_omitted.read_bytes() == out_explicit.read_bytes(), fmt


@pytest.mark.parametrize("fmt", ["jpg", "webp", "heic"])
def test_16bit_is_refused_for_unsupported_formats_before_job_starts(tmp_path, fmt):
    request = {
        "job_id": "bad-depth",
        "image_path": str(tmp_path / "in.png"),
        "model_path": "m.pth",
        "output_path": str(tmp_path / f"out.{fmt}"),
        "output_format": fmt,
        "output_bit_depth": 16,
        "device": "cpu",
        "tile_size": 256,
        "halo": 16,
        "precision": "fp32",
        "jpeg_quality": 98,
        "preserve_metadata": True,
        "safe_memory": False,
    }
    with pytest.raises(InvalidRequest, match="16-bit"):
        validate_image_job(request)

    engine = MagicMock()
    runner = ImageJobRunner(
        engine=engine,
        model_adapter=MagicMock(),
        cancel_event=threading.Event(),
        emit=MagicMock(),
        emit_preview=MagicMock(),
    )
    with pytest.raises(ValueError, match="16-bit"):
        runner.run("bad-depth", request)
    engine.release_models_except.assert_not_called()


@pytest.mark.parametrize("bad_depth", [0, 10, 12, 32, "16", True, None])
def test_schema_validation_rejects_invalid_output_bit_depth(tmp_path, bad_depth):
    request = {
        "job_id": "bad-depth-val",
        "image_path": str(tmp_path / "in.png"),
        "model_path": "m.pth",
        "output_path": str(tmp_path / "out.png"),
        "output_format": "png",
        "output_bit_depth": bad_depth,
        "device": "cpu",
        "tile_size": 256,
        "halo": 16,
        "precision": "fp32",
        "jpeg_quality": 98,
        "preserve_metadata": True,
        "safe_memory": False,
    }
    with pytest.raises(InvalidRequest, match="output_bit_depth"):
        validate_image_job(request)


def test_engine_features_advertise_image_16bit():
    assert "image_16bit" in _engine_features()


def test_16bit_memory_and_disk_estimates_count_two_bytes_per_sample():
    need8 = disk_space.image_need(1000, 500, 4, 4, "png", alpha=False, bit_depth=8)
    need16 = disk_space.image_need(1000, 500, 4, 4, "png", alpha=False, bit_depth=16)
    assert need16.scratch == 2 * need8.scratch
    assert need16.encoded > need8.encoded

    assert image_batch.save_bytes(1000, 500, 4, 4, alpha=True, bit_depth=16) == 2 * (
        image_batch.save_bytes(1000, 500, 4, 4, alpha=True, bit_depth=8)
    )


def test_output_writer_and_live_preview_support_uint16(tmp_path):
    with OutputWriter((3, 8, 8), dtype=np.uint16, temporary_directory=tmp_path) as writer:
        assert writer.get_array().dtype == np.uint16
        tile = np.full((3, 8, 8), 32768, dtype=np.uint16)
        writer.write_tile(tile, 0, 0)
        assert int(writer.get_array()[0, 0, 0]) == 32768

    # Live preview must scale uint16 down to 8-bit rather than clipping >255 to white.
    dark16 = np.full((3, 64, 64), 1000, dtype=np.uint16)
    b64 = encode_preview_jpeg(dark16, 64, 80)
    import base64

    preview_im = Image.open(io.BytesIO(base64.b64decode(b64)))
    assert np.asarray(preview_im).mean() < 20


def test_16bit_rgba_tiff_and_output_scale_downsample_preserve_16bit_alpha(tmp_path):
    rng = np.random.default_rng(75)
    src_arr = rng.integers(0, 65536, (16, 20, 4), dtype=np.uint16)
    src_arr[0, 0, 3] = 1000
    src_arr[0, 1, 3] = 1001
    src_path = tmp_path / "in_rgba.tif"
    tifffile.imwrite(
        src_path,
        src_arr,
        photometric="rgb",
        extrasamples=["unassalpha"],
        iccprofile=_srgb_bytes(),
        extratags=[(315, "s", 0, "Alpha Artist", False)],
    )
    out_path = tmp_path / "out_rgba.tif"
    _run_identity_job(tmp_path, src_path, out_path, "tif", 16)

    with tifffile.TiffFile(out_path) as tf:
        page = tf.pages[0]
        assert page.bitspersample == 16
        assert page.samplesperpixel == 4
        decoded = page.asarray()
        assert np.abs(decoded.astype(np.int32) - src_arr.astype(np.int32)).max() <= 1
        assert page.tags[315].value == "Alpha Artist"

    # Also test preserve_metadata=False strips EXIF and ICC on both 16-bit PNG and TIFF.
    manager = ImageManager()
    manager.alpha_channel = Image.fromarray(np.full((8, 10), 40000, dtype=np.uint16))
    native_2x = np.full((3, 16, 20), 50000, dtype=np.uint16)
    scaled_png = tmp_path / "scaled_nometa.png"
    manager.save_from_writer(
        native_2x,
        str(scaled_png),
        "png",
        98,
        False,
        _srgb_bytes(),
        {315: "Hidden"},
        2,
        output_scale=1,
        output_bit_depth=16,
    )
    w, h, depth, colour, decoded_png, extra = _decode_png_16(scaled_png.read_bytes())
    assert (w, h, depth, colour) == (10, 8, 16, 6)
    assert int(decoded_png[0, 0, 0]) == 50000
    assert int(decoded_png[0, 0, 3]) == 40000
    assert b"iCCP" not in extra and b"eXIf" not in extra

    scaled_tif = tmp_path / "scaled_nometa.tif"
    manager.save_from_writer(
        native_2x,
        str(scaled_tif),
        "tif",
        98,
        False,
        _srgb_bytes(),
        {315: "Hidden"},
        2,
        output_scale=1,
        output_bit_depth=16,
    )
    with tifffile.TiffFile(scaled_tif) as tf:
        p = tf.pages[0]
        assert p.shape == (8, 10, 4)
        assert 34675 not in p.tags
        assert 315 not in p.tags
        assert 274 not in p.tags


def test_16bit_downscale_below_native_scale_with_alpha_matches_8bit_within_tolerance(tmp_path):
    # Model native scale=4 producing 24x32 RGB; source alpha is 1x (6x8); output_scale=2 -> 12x16.
    y_grad = np.linspace(0, 65535, 24, dtype=np.float64)[:, None]
    x_grad = np.linspace(0, 65535, 32, dtype=np.float64)[None, :]
    r16 = np.rint(0.6 * x_grad + 0.4 * y_grad).clip(0, 65535).astype(np.uint16)
    g16 = np.rint(0.3 * x_grad + 0.7 * (65535 - y_grad)).clip(0, 65535).astype(np.uint16)
    b16 = np.rint(0.5 * (65535 - x_grad) + 0.5 * y_grad).clip(0, 65535).astype(np.uint16)
    planes16 = np.stack((r16, g16, b16), axis=0)

    alpha16_src = np.linspace(1000, 64000, 6 * 8, dtype=np.uint16).reshape(6, 8)
    alpha8_src = np.clip(np.rint(alpha16_src / 257.0), 0, 255).astype(np.uint8)
    planes8 = np.clip(np.rint(planes16 / 257.0), 0, 255).astype(np.uint8)

    mgr16 = ImageManager()
    mgr16.alpha_channel = Image.fromarray(alpha16_src)
    out16_path = tmp_path / "downscaled_16.png"
    mgr16.save_from_writer(
        planes16,
        str(out16_path),
        "png",
        98,
        False,
        None,
        {},
        4,
        output_scale=2,
        output_bit_depth=16,
    )

    mgr8 = ImageManager()
    mgr8.alpha_channel = Image.fromarray(alpha8_src, mode="L")
    out8_path = tmp_path / "downscaled_8.png"
    mgr8.save_from_writer(
        planes8, str(out8_path), "png", 98, False, None, {}, 4, output_scale=2, output_bit_depth=8
    )

    w, h, depth, colour, decoded16, _ = _decode_png_16(out16_path.read_bytes())
    assert (w, h, depth, colour) == (16, 12, 16, 6)
    assert decoded16.dtype == np.uint16
    assert int(decoded16[..., :3].min()) >= 0 and int(decoded16[..., :3].max()) <= 65535
    assert int(decoded16[..., 3].min()) >= 0 and int(decoded16[..., 3].max()) <= 65535
    # Non-trivial 16-bit alpha smoothness check (not quantized to 8-bit steps).
    assert len(np.unique(decoded16[..., 3])) > len(np.unique(alpha8_src))

    with Image.open(out8_path) as im8:
        arr8_scaled = np.asarray(im8, dtype=np.int32) * 257
    assert np.abs(decoded16.astype(np.int32) - arr8_scaled).max() <= 514


def test_read_png_16_handles_filters_colour_types_adam7_and_non_ascii_paths(tmp_path):
    from localsr.core.image_io_16bit import read_png_16

    def paeth(a: int, b: int, c: int) -> int:
        p = a + b - c
        pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
        if pa <= pb and pa <= pc:
            return a
        return b if pb <= pc else c

    arr = np.array(
        [
            [[1000, 2000, 3000], [1100, 2200, 3300], [1250, 2400, 3600]],
            [[1500, 2500, 3500], [1650, 2700, 3800], [1800, 2900, 4100]],
            [[2000, 3000, 4000], [2100, 3200, 4300], [2200, 3400, 4600]],
            [[2500, 3500, 4500], [2600, 3700, 4800], [2700, 3900, 5100]],
            [[3000, 4000, 5000], [3100, 4200, 5300], [3200, 4400, 5600]],
        ],
        dtype=np.uint16,
    )
    h, w, c = arr.shape
    bpp = c * 2
    raw_rows = np.ascontiguousarray(arr, dtype=">u2").view(np.uint8).reshape(h, w * bpp)
    encoded_rows = bytearray()
    for y in range(h):
        ftype = y % 5
        cur = raw_rows[y]
        prev = raw_rows[y - 1] if y > 0 else np.zeros(w * bpp, dtype=np.uint8)
        encoded_rows.append(ftype)
        for i in range(w * bpp):
            a = int(cur[i - bpp]) if i >= bpp else 0
            b = int(prev[i])
            c_val = int(prev[i - bpp]) if i >= bpp else 0
            if ftype == 0:
                pred = 0
            elif ftype == 1:
                pred = a
            elif ftype == 2:
                pred = b
            elif ftype == 3:
                pred = (a + b) >> 1
            else:
                pred = paeth(a, b, c_val)
            encoded_rows.append((int(cur[i]) - pred) & 0xFF)

    def chunk(tag: bytes, payload: bytes) -> bytes:
        return (
            struct.pack(">I", len(payload))
            + tag
            + payload
            + struct.pack(">I", zlib.crc32(tag + payload) & 0xFFFFFFFF)
        )

    png_bytes = (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 16, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(bytes(encoded_rows)))
        + chunk(b"IEND", b"")
    )
    path = tmp_path / "all_filters_café_16.png"
    path.write_bytes(png_bytes)
    decoded, colour = read_png_16(path)
    assert colour == 2
    assert np.array_equal(decoded, arr)

    # Colour type 4 (grey+alpha) both non-interlaced and Adam7 interlaced.
    rng = np.random.default_rng(79)
    ga = rng.integers(0, 65536, (11, 13, 2), dtype=np.uint16)
    for interlace in (0, 1):
        ga_path = tmp_path / f"ga_{interlace}.png"
        ga_path.write_bytes(_encode_png(ga, color_type=4, bit_depth=16, interlace=interlace))
        dec_ga, ct_ga = read_png_16(ga_path)
        assert ct_ga == 4
        assert np.array_equal(dec_ga, ga)

    # 8-bit PNG returns None (handled by Pillow).
    p8 = tmp_path / "eight.png"
    Image.new("RGB", (4, 4), (10, 20, 30)).save(p8)
    assert read_png_16(p8) is None


def test_16bit_wide_gamut_output_keeps_its_profile_when_metadata_is_off(tmp_path):
    """With "Preserve safe metadata and colour profile" off, the 16-bit output (which keeps the
    source's colour space) was saved untagged, so every viewer read Adobe RGB numbers as sRGB."""
    wide_icc = _wide_rgb_profile(1.0)
    src_arr = np.full((6, 8, 3), 20000, dtype=np.uint16)
    src_arr[0, 0] = (1000, 40000, 30000)
    src_png = tmp_path / "wide.png"
    src_png.write_bytes(_encode_png(src_arr, color_type=2, bit_depth=16, icc_profile=wide_icc))
    for fmt in ("png", "tif"):
        out = tmp_path / f"wide_off.{fmt}"
        _run_identity_job(tmp_path, src_png, out, fmt, 16, preserve_metadata=False)
        with Image.open(out) as saved:
            assert saved.info.get("icc_profile") == wide_icc, fmt
    # An sRGB source is the untagged default: nothing to embed, as with 8 bits.
    srgb_png = tmp_path / "srgb.png"
    srgb_png.write_bytes(
        _encode_png(src_arr, color_type=2, bit_depth=16, icc_profile=_srgb_bytes())
    )
    out = tmp_path / "srgb_off.png"
    _run_identity_job(tmp_path, srgb_png, out, "png", 16, preserve_metadata=False)
    with Image.open(out) as saved:
        assert "icc_profile" not in saved.info
    kept = tmp_path / "srgb_on.png"
    _run_identity_job(tmp_path, srgb_png, kept, "png", 16, preserve_metadata=True)
    with Image.open(kept) as saved:
        assert saved.info.get("icc_profile")


@pytest.mark.parametrize("fmt", ["png", "tif"])
def test_a_grey_16bit_scans_profile_is_not_embedded_in_the_rgb_output(tmp_path, fmt):
    """The output always has three colour planes; a grey profile is converted to sRGB, never
    embedded raw as GRAY."""
    ramp = np.linspace(1000, 60000, 64, dtype=np.uint16)
    pixels = np.broadcast_to(ramp, (16, 64)).copy()
    src = tmp_path / "scan.png"
    src.write_bytes(_encode_png(pixels, color_type=0, bit_depth=16, icc_profile=_grey_profile(1.0)))
    out = tmp_path / f"grey_out.{fmt}"
    _run_identity_job(tmp_path, src, out, fmt, 16)
    with Image.open(out) as saved:
        icc = saved.info.get("icc_profile")
        assert icc is not None
        space = ImageCms.ImageCmsProfile(io.BytesIO(icc)).profile.xcolor_space.strip()
        assert space == "RGB"


def _dir_identity(path: Path) -> dict[str, int]:
    import os

    if os.name == "posix":
        st = os.stat(path)
        return {"dev": int(st.st_dev), "ino": int(st.st_ino)}
    from localsr.core.output_publish import _open_verified_windows_dir, _win_nt_helpers

    _, kernel32, *_ = _win_nt_helpers()
    handle, identity = _open_verified_windows_dir(path)
    kernel32.CloseHandle(handle)
    return identity


def _run_verified_job(
    root: Path,
    source_path: Path,
    output_path: Path,
    fmt: str,
    bit_depth: int,
    *,
    use_scratch: bool = True,
):
    engine, adapter, _ = _identity_engine_and_adapter()
    out_dir = output_path.parent
    out_dir.mkdir(parents=True, exist_ok=True)
    scratch = root / f"scratch-{output_path.stem}-{fmt}-{bit_depth}"
    if use_scratch:
        scratch.mkdir(parents=True, exist_ok=True)
    emitted = []
    runner = ImageJobRunner(
        engine=engine,
        model_adapter=adapter,
        cancel_event=threading.Event(),
        emit=emitted.append,
        emit_preview=lambda _pkt: None,
        preview_factory=lambda *a, **k: SimpleNamespace(
            close=lambda: None, submit=lambda **_: False
        ),
    )
    data: dict[str, object] = {
        "job_id": f"verified-{output_path.name}",
        "image_path": str(source_path),
        "model_path": "identity.pth",
        "output_path": str(output_path),
        "output_format": fmt,
        "output_bit_depth": bit_depth,
        "expected_output_dir_identity": _dir_identity(out_dir),
        "device": "cpu",
        "tile_size": 64,
        "halo": 8,
        "precision": "fp32",
        "jpeg_quality": 95,
        "preserve_metadata": True,
        "safe_memory": False,
        "preview_enabled": False,
        "output_scale": 1,
    }
    if use_scratch:
        data["scratch_directory"] = str(scratch)
        data["output_temporary_directory"] = str(scratch)
        data["expected_scratch_dir_identity"] = _dir_identity(scratch)
    validate_image_job(data)
    runner.run(str(data["job_id"]), data)
    return emitted


def test_16bit_tiff_saves_and_reads_back_through_verified_handle(tmp_path):
    """App exports always set expected directory identities, staging through os.fdopen()."""
    from localsr.core.image_io_16bit import read_tiff_16
    from localsr.protocol.messages import JobCompleted

    root = tmp_path.resolve()
    rgb16 = _sample_rgb16(15, 19)
    wide_icc = _wide_rgb_profile(1.0)
    src_rgb = root / "in_rgb16.png"
    src_rgb.write_bytes(_encode_png(rgb16, color_type=2, bit_depth=16, icc_profile=wide_icc))

    for use_scratch in (True, False):
        out = root / "out" / f"saved_{use_scratch}.tif"
        emitted = _run_verified_job(root, src_rgb, out, "tif", 16, use_scratch=use_scratch)
        done = [m for m in emitted if isinstance(m, JobCompleted)]
        assert len(done) == 1, emitted
        assert done[0].output_sha256
        assert np.array_equal(read_tiff_16(out), rgb16)
        with tifffile.TiffFile(out) as tf:
            assert tf.pages[0].tags[34675].value == wide_icc

    # Also check RGBA + PPI + "tiff" directly through ImageManager.save with verified identities.
    alpha16 = np.linspace(100, 65000, 15 * 19, dtype=np.uint16).reshape(15, 19)
    rgba16 = np.dstack((rgb16, alpha16))
    out_dir = root / "direct"
    scratch_dir = root / "direct_scratch"
    out_dir.mkdir()
    scratch_dir.mkdir()
    manager = ImageManager()
    manager.alpha_channel = Image.fromarray(alpha16)
    planes = np.ascontiguousarray(rgb16.transpose(2, 0, 1))
    with OutputWriter(
        planes.shape,
        dtype=np.uint16,
        temporary_directory=scratch_dir,
        expected_dir_identity=_dir_identity(scratch_dir),
    ) as writer:
        writer.get_array()[:] = planes
        out_rgba = out_dir / "saved_rgba.tiff"
        manager.save(
            writer,
            str(out_rgba),
            format="tiff",
            quality=95,
            preserve_metadata=True,
            icc_profile=wide_icc,
            safe_exif={315: "Hermes"},
            scale=1,
            temporary_directory=scratch_dir,
            output_bit_depth=16,
            ppi=300,
            expected_dir_identity=_dir_identity(out_dir),
            expected_scratch_dir_identity=_dir_identity(scratch_dir),
        )
    assert np.array_equal(read_tiff_16(out_rgba), rgba16)
    with tifffile.TiffFile(out_rgba) as tf:
        assert tf.pages[0].tags[282].value == (300, 1)


def test_every_output_format_saves_through_verified_handle_app_path(tmp_path):
    """Every 8-bit and 16-bit output format works through the verified temporary handle path."""
    import hashlib

    from localsr.core.image_io_16bit import read_png_16, read_tiff_16

    root = tmp_path.resolve()
    out_dir = root / "exports"
    scratch_dir = root / "exports_scratch"
    out_dir.mkdir()
    scratch_dir.mkdir()
    out_id = _dir_identity(out_dir)
    scratch_id = _dir_identity(scratch_dir)

    rgb8 = np.zeros((16, 20, 3), dtype=np.uint8)
    rgb8[:, :, 0] = 180
    rgb8[:, :, 1] = 90
    rgb8[:, :, 2] = 40
    planes8 = np.ascontiguousarray(rgb8.transpose(2, 0, 1))

    formats_8bit = ["jpg", "jpeg", "png", "tif", "tiff", "webp", "bmp"]
    if sys.platform == "darwin":
        formats_8bit.append("heic")

    with OutputWriter(
        planes8.shape,
        dtype=np.uint8,
        temporary_directory=scratch_dir,
        expected_dir_identity=scratch_id,
    ) as writer8:
        writer8.get_array()[:] = planes8
        for fmt in formats_8bit:
            dest = out_dir / f"eight.{fmt}"
            mgr = ImageManager()
            mgr.save(
                writer8,
                str(dest),
                format=fmt,
                quality=95,
                preserve_metadata=True,
                icc_profile=_srgb_bytes(),
                safe_exif={},
                scale=1,
                temporary_directory=scratch_dir,
                output_bit_depth=8,
                expected_dir_identity=out_id,
                expected_scratch_dir_identity=scratch_id,
            )
            assert dest.is_file() and dest.stat().st_size > 0, fmt
            assert mgr.last_published_sha256 == hashlib.sha256(dest.read_bytes()).hexdigest()

    rgb16 = _sample_rgb16(384, 512)
    planes16 = np.ascontiguousarray(rgb16.transpose(2, 0, 1))
    with OutputWriter(
        planes16.shape,
        dtype=np.uint16,
        temporary_directory=scratch_dir,
        expected_dir_identity=scratch_id,
    ) as writer16:
        writer16.get_array()[:] = planes16

        dest_png16 = out_dir / "sixteen.png"
        ImageManager().save(
            writer16,
            str(dest_png16),
            format="png",
            quality=95,
            preserve_metadata=True,
            icc_profile=_srgb_bytes(),
            safe_exif={},
            scale=1,
            temporary_directory=scratch_dir,
            output_bit_depth=16,
            expected_dir_identity=out_id,
            expected_scratch_dir_identity=scratch_id,
        )
        decoded_png16 = read_png_16(dest_png16)
        assert decoded_png16 is not None and np.array_equal(decoded_png16[0], rgb16)

        pytest.importorskip("rawpy")
        import rawpy
        from test_dng_output import make_bayer_dng

        raw_src = make_bayer_dng(root / "camera.dng")
        dest_dng = out_dir / "camera_out.dng"
        ImageManager().save(
            writer16,
            str(dest_dng),
            format="dng",
            quality=95,
            preserve_metadata=True,
            icc_profile=None,
            safe_exif={},
            scale=1,
            temporary_directory=scratch_dir,
            output_bit_depth=16,
            raw_source=raw_src,
            expected_dir_identity=out_id,
            expected_scratch_dir_identity=scratch_id,
        )
        with rawpy.imread(str(dest_dng)) as raw_out:
            assert (raw_out.sizes.width, raw_out.sizes.height) == (512, 384)

        # Placed last so every other format above proves it already succeeds before the fix.
        for fmt in ("tif", "tiff"):
            dest_tif16 = out_dir / f"sixteen.{fmt}"
            ImageManager().save(
                writer16,
                str(dest_tif16),
                format=fmt,
                quality=95,
                preserve_metadata=True,
                icc_profile=_srgb_bytes(),
                safe_exif={},
                scale=1,
                temporary_directory=scratch_dir,
                output_bit_depth=16,
                expected_dir_identity=out_id,
                expected_scratch_dir_identity=scratch_id,
            )
            assert np.array_equal(read_tiff_16(dest_tif16), rgb16)


def test_dng_batch_non_raw_photos_export_as_16bit_tiff_through_verified_handles(
    tmp_path, monkeypatch
):
    """commands.rs rewrites non-RAW members of a DNG batch to output_format='tif' at 16-bit."""
    pytest.importorskip("rawpy")
    import rawpy
    from test_dng_output import make_bayer_dng

    from localsr.core.image_io_16bit import read_tiff_16
    from localsr.protocol.messages import JobCompleted
    from localsr.worker import server as server_mod

    root = tmp_path.resolve()
    out_dir = root / "batch_out"
    out_dir.mkdir()
    out_id = _dir_identity(out_dir)

    raw_src = make_bayer_dng(root / "shot1.dng")
    png_pixels = _sample_rgb16(18, 22)
    png_src = root / "shot2.png"
    png_src.write_bytes(_encode_png(png_pixels, color_type=2, bit_depth=16))
    png_src2 = root / "shot3.png"
    png_src2.write_bytes(_encode_png(png_pixels[::-1], color_type=2, bit_depth=16))

    def _batch_job(job_id: str, image_path: Path, output_path: Path, fmt: str) -> dict[str, object]:
        scratch = out_dir / f".localsr-job-{job_id}"
        scratch.mkdir()
        return {
            "job_id": job_id,
            "image_path": str(image_path),
            "model_path": "identity.pth",
            "output_path": str(output_path),
            "scratch_directory": str(scratch),
            "output_temporary_directory": str(scratch),
            "expected_output_dir_identity": out_id,
            "expected_scratch_dir_identity": _dir_identity(scratch),
            "output_format": fmt,
            "output_bit_depth": 16,
            "device": "cpu",
            "tile_size": 64,
            "halo": 8,
            "precision": "fp32",
            "jpeg_quality": 95,
            "preserve_metadata": True,
            "safe_memory": False,
            "preview_enabled": False,
            "output_scale": 1,
        }

    engine, adapter, _ = _identity_engine_and_adapter()
    sent = []
    monkeypatch.setattr(server_mod, "send_message", sent.append)
    worker = server_mod.WorkerServer()
    worker.engine = engine
    worker.model_adapter = adapter
    monkeypatch.setattr(worker, "_check_approved_checkpoint", lambda _data: None)
    monkeypatch.setattr(worker, "_restart_if_required", lambda: None)

    dng_out = out_dir / "shot1_out.dng"
    tif_out_1 = out_dir / "shot2_out.tif"
    tif_out_2 = out_dir / "shot3_out.tif"
    worker._run_image_batch(
        [
            _batch_job("raw-1", raw_src, dng_out, "dng"),
            _batch_job("nonraw-2", png_src, tif_out_1, "tif"),
            _batch_job("nonraw-3", png_src2, tif_out_2, "tif"),
        ]
    )

    completed = {m.job_id: m for m in sent if isinstance(m, JobCompleted)}
    assert set(completed) == {"raw-1", "nonraw-2", "nonraw-3"}, sent
    with rawpy.imread(str(dng_out)) as raw_res:
        assert (raw_res.sizes.width, raw_res.sizes.height) == (512, 384)
    assert np.array_equal(read_tiff_16(tif_out_1), png_pixels)
    assert np.array_equal(read_tiff_16(tif_out_2), png_pixels[::-1])


@pytest.mark.parametrize("fmt", ["png", "tif"])
@pytest.mark.parametrize("preserve_metadata", [True, False])
def test_16bit_linear_grey_icc_converts_to_srgb_brightness_on_save(
    tmp_path, fmt, preserve_metadata
):
    """A 16-bit greyscale photo with a non-sRGB Gray ICC profile keeps its brightness on 16-bit
    save (converted to 16-bit sRGB) instead of dropping the profile while leaving raw linear codes."""
    from localsr.core.image_io_16bit import read_png_16, read_tiff_16

    # 12059/65535 (~0.184 linear) maps to ~0.466 sRGB (~30547 in 16-bit, ~119 in 8-bit).
    pixels = np.full((8, 12), 12059, dtype=np.uint16)
    pixels[0, 0] = 1000
    pixels[0, 1] = 1001
    src = tmp_path / "linear_grey.png"
    src.write_bytes(_encode_png(pixels, color_type=0, bit_depth=16, icc_profile=_grey_profile(1.0)))
    out = tmp_path / f"linear_grey_out_{preserve_metadata}.{fmt}"
    _run_identity_job(tmp_path, src, out, fmt, 16, preserve_metadata=preserve_metadata)

    if fmt == "png":
        decoded = read_png_16(out)
        assert decoded is not None
        out_pixels = decoded[0]
    else:
        out_pixels = read_tiff_16(out)

    mid = int(out_pixels[4, 4, 0])
    assert 30300 <= mid <= 30800, f"expected ~30547 sRGB 16-bit, got {mid}"
    assert int(out_pixels[0, 1, 0]) > int(out_pixels[0, 0, 0])

    with Image.open(out) as saved:
        icc = saved.info.get("icc_profile")
        if preserve_metadata:
            assert icc is not None
            space = ImageCms.ImageCmsProfile(io.BytesIO(icc)).profile.xcolor_space.strip()
            assert space == "RGB"
        else:
            assert icc is None


def _linear_srgb_icc() -> bytes:
    """Minimal ICC v2 Linear sRGB (gamma 1.0) profile whose description contains 'sRGB'."""

    def xyz_tag(x: float, y: float, z: float) -> bytes:
        return b"XYZ \0\0\0\0" + struct.pack(
            ">3i", round(x * 65536), round(y * 65536), round(z * 65536)
        )

    d50 = (0.9642, 1.0, 0.8249)
    trc = b"curv\0\0\0\0" + struct.pack(">I", 0)
    desc = b"desc\0\0\0\0" + struct.pack(">I", 12) + b"Linear sRGB\0" + b"\0" * 67
    tags = [
        (b"desc", desc),
        (b"wtpt", xyz_tag(*d50)),
        (b"rXYZ", xyz_tag(0.4360657, 0.2224884, 0.0139160)),
        (b"gXYZ", xyz_tag(0.3851471, 0.7168732, 0.0970764)),
        (b"bXYZ", xyz_tag(0.1430664, 0.0606079, 0.7140961)),
        (b"rTRC", trc),
        (b"gTRC", trc),
        (b"bTRC", trc),
    ]
    offset = 128 + 4 + 12 * len(tags)
    table, body = struct.pack(">I", len(tags)), b""
    for sig, payload in tags:
        payload += b"\0" * (-len(payload) % 4)
        table += sig + struct.pack(">II", offset + len(body), len(payload))
        body += payload
    header = struct.pack(">I", offset + len(body)) + b"lcms" + bytes([2, 0x10, 0, 0])
    header += b"mntrRGB XYZ " + struct.pack(">6H", 2026, 1, 1, 0, 0, 0) + b"acspAPPL"
    header += (
        b"\0" * 24 + struct.pack(">3i", *(round(v * 65536) for v in d50)) + b"lcms" + b"\0" * 44
    )
    return header + table + body


@pytest.mark.parametrize("fmt", ["png", "tif"])
def test_16bit_linear_srgb_keeps_icc_profile_when_metadata_is_stripped(tmp_path, fmt):
    """A 16-bit Linear sRGB image keeps its ICC profile even with preserve_metadata=False
    because its gamma 1.0 pixels would display far too dark if left untagged."""
    lin_icc = _linear_srgb_icc()
    pixels = np.full((12, 16, 3), 12059, dtype=np.uint16)
    src = tmp_path / "linear_srgb.tif"
    tifffile.imwrite(src, pixels, photometric="rgb", iccprofile=lin_icc)
    out = tmp_path / f"linear_srgb_out.{fmt}"
    _run_identity_job(tmp_path, src, out, fmt, 16, preserve_metadata=False)

    with Image.open(out) as saved:
        icc = saved.info.get("icc_profile")
        assert icc is not None
        desc = ImageCms.getProfileDescription(ImageCms.ImageCmsProfile(io.BytesIO(icc))).strip()
        assert desc == "Linear sRGB"


def test_16bit_cmyk_tiff_converts_to_rgb_instead_of_rgba(tmp_path):
    """A 16-bit CMYK TIFF loaded at bit_depth=16 must not treat K as alpha."""
    cmyk8 = np.zeros((16, 16, 4), dtype=np.uint8)
    # Pure cyan ink (C=200, M=0, Y=0, K=0) -> RGB should have low R, high G/B, and no alpha.
    cmyk8[..., 0] = 200
    src = tmp_path / "cmyk16.tif"
    tifffile.imwrite(src, cmyk8.astype(np.uint16) * 257, photometric="separated")

    loaded = ImageManager().load(str(src), bit_depth=16)
    assert loaded["alpha_image"] is None
    assert loaded["original_mode"] == "CMYK"
    rgb = loaded["tensor"].numpy()
    assert rgb.shape == (3, 16, 16)
    assert rgb[0].mean() < 0.35 and rgb[1].mean() > 0.85 and rgb[2].mean() > 0.85


def test_16bit_tiff_with_associated_alpha_unpremultiplies_edge_pixels(tmp_path):
    """A 16-bit TIFF with associated (premultiplied) alpha must be unpremultiplied on load
    so writing it as unassociated alpha does not darken semi-transparent edges."""
    from localsr.core.image_io_16bit import read_tiff_16

    alpha = np.full((16, 16), 32768, dtype=np.uint16)
    alpha[:, :8] = 65535
    fg = (56000.0, 10000.0, 10000.0)
    af = alpha.astype(np.float64) / 65535.0
    premult = np.dstack(
        [np.rint(fg[0] * af), np.rint(fg[1] * af), np.rint(fg[2] * af), alpha]
    ).astype(np.uint16)
    src = tmp_path / "assoc16.tif"
    tifffile.imwrite(src, premult, photometric="rgb", extrasamples=["assocalpha"])
    out = tmp_path / "out_assoc16.tif"
    _run_identity_job(tmp_path, src, out, "tif", 16)

    dec = read_tiff_16(out)
    # Semi-transparent right half should keep unpremultiplied foreground colour (~56000, 10000, 10000).
    edge_r = float(dec[:, 8:, 0].mean())
    assert 55000.0 <= edge_r <= 57000.0, f"expected ~56000 unpremultiplied R, got {edge_r}"


def test_16bit_tiff_unspecified_extra_sample_is_dropped_not_alpha(tmp_path):
    """A 16-bit RGB TIFF with ExtraSamples=0 (e.g. IR dust channel or saved selection)
    must drop the extra sample instead of turning dark regions into transparent holes."""
    from localsr.core.image_io import probe_image_preview
    from localsr.core.image_io_16bit import read_png_16, read_tiff_16

    pixels = np.empty((24, 32, 4), dtype=np.uint16)
    pixels[..., 0] = 10000
    pixels[..., 1] = 40000
    pixels[..., 2] = 30000
    pixels[..., 3] = 65535
    # Distinct 16-bit colour inside the zero patch of the unspecified 4th channel.
    pixels[4:14, 6:18, 0] = 51234
    pixels[4:14, 6:18, 1] = 12345
    pixels[4:14, 6:18, 2] = 23456
    pixels[4:14, 6:18, 3] = 0

    src_contig = tmp_path / "rgbi16_contig.tif"
    tifffile.imwrite(src_contig, pixels, photometric="rgb", extrasamples=[0])

    loaded16 = ImageManager().load(str(src_contig), bit_depth=16)
    assert loaded16["alpha_image"] is None
    assert loaded16["original_mode"] == "RGB"
    tensor_u16 = np.rint(loaded16["tensor"].numpy() * 65535.0).astype(np.int32)
    assert tensor_u16.shape == (3, 24, 32)
    assert abs(int(tensor_u16[0, 8, 10]) - 51234) <= 1
    assert abs(int(tensor_u16[1, 8, 10]) - 12345) <= 1
    assert abs(int(tensor_u16[2, 8, 10]) - 23456) <= 1

    out_png = tmp_path / "rgbi16_out.png"
    _run_identity_job(tmp_path, src_contig, out_png, "png", 16)
    decoded_png, colour = read_png_16(out_png)
    assert colour == 2
    assert decoded_png.shape == (24, 32, 3)
    assert np.abs(decoded_png.astype(np.int32) - pixels[..., :3].astype(np.int32)).max() <= 1

    # Planar-separate 16-bit TIFF hits the tifffile bypass (_uint16_array_to_pillow) on 8-bit load.
    src_sep = tmp_path / "rgbi16_sep.tif"
    tifffile.imwrite(
        src_sep,
        np.ascontiguousarray(np.moveaxis(pixels, -1, 0)),
        photometric="rgb",
        planarconfig="separate",
        extrasamples=[0],
    )
    for bit_depth in (8, 16):
        loaded_sep = ImageManager().load(str(src_sep), bit_depth=bit_depth)
        assert loaded_sep["alpha_image"] is None
        assert loaded_sep["original_mode"] == "RGB"
    probed_sep = probe_image_preview(str(src_sep), 256)
    assert probed_sep["alpha"] is None

    # Extra samples beyond the first are dropped, keeping alpha only when the first extra is 1 or 2.
    extra5 = np.dstack([pixels, np.full((24, 32), 1234, dtype=np.uint16)])
    src_extra00 = tmp_path / "rgb16_extra00.tif"
    tifffile.imwrite(
        src_extra00,
        np.ascontiguousarray(np.moveaxis(extra5, -1, 0)),
        photometric="rgb",
        planarconfig="separate",
        extrasamples=[0, 0],
    )
    assert read_tiff_16(src_extra00).shape == (24, 32, 3)
    assert ImageManager().load(str(src_extra00), bit_depth=16)["alpha_image"] is None
    assert ImageManager().load(str(src_extra00), bit_depth=8)["alpha_image"] is None

    src_extra20 = tmp_path / "rgb16_extra20.tif"
    tifffile.imwrite(
        src_extra20, extra5, photometric="rgb", planarconfig="contig", extrasamples=[2, 0]
    )
    dec20 = read_tiff_16(src_extra20)
    assert dec20.shape == (24, 32, 4)
    assert np.array_equal(dec20, pixels)


def test_16bit_tiff_alpha_extrasamples_2_and_1_keep_alpha_and_unpremultiply(tmp_path):
    """ExtraSamples=2 (unassociated) still loads 16-bit alpha; ExtraSamples=1 still un-premultiplies."""
    from localsr.core.image_io_16bit import read_png_16

    rgba = np.empty((16, 16, 4), dtype=np.uint16)
    rgba[..., :3] = (42000, 21000, 10500)
    rgba[..., 3] = 65535
    rgba[4:12, 4:12, 3] = 20000

    src_unassoc = tmp_path / "unassoc16.tif"
    tifffile.imwrite(src_unassoc, rgba, photometric="rgb", extrasamples=[2])
    loaded_unassoc = ImageManager().load(str(src_unassoc), bit_depth=16)
    assert loaded_unassoc["alpha_image"] is not None
    assert loaded_unassoc["original_mode"] == "RGBA"
    assert np.array_equal(np.asarray(loaded_unassoc["alpha_image"]), rgba[..., 3])

    out_unassoc = tmp_path / "unassoc16_out.png"
    _run_identity_job(tmp_path, src_unassoc, out_unassoc, "png", 16)
    dec_png, colour = read_png_16(out_unassoc)
    assert colour == 6
    assert np.array_equal(dec_png[..., 3], rgba[..., 3])

    alpha = np.full((16, 16), 32768, dtype=np.uint16)
    alpha[:, :8] = 65535
    af = alpha.astype(np.float64) / 65535.0
    premult = np.dstack(
        [
            np.rint(50000.0 * af),
            np.rint(20000.0 * af),
            np.rint(10000.0 * af),
            alpha,
        ]
    ).astype(np.uint16)
    src_assoc = tmp_path / "assoc16_load.tif"
    tifffile.imwrite(src_assoc, premult, photometric="rgb", extrasamples=[1])
    loaded_assoc = ImageManager().load(str(src_assoc), bit_depth=16)
    assert loaded_assoc["alpha_image"] is not None
    assert loaded_assoc["original_mode"] == "RGBA"
    rgb_u16 = loaded_assoc["tensor"].numpy() * 65535.0
    assert 49500.0 <= float(rgb_u16[0, :, 8:].mean()) <= 50500.0
    assert 19500.0 <= float(rgb_u16[1, :, 8:].mean()) <= 20500.0


def test_16bit_gray_tiff_unspecified_extra_sample_loads_gray_without_alpha(tmp_path):
    """A 2-channel 16-bit gray TIFF with ExtraSamples=0 drops the extra sample and loads gray."""
    from localsr.core.image_io_16bit import read_png_16, read_tiff_16

    gray_extra = np.empty((16, 20, 2), dtype=np.uint16)
    gray_extra[..., 0] = 31000
    gray_extra[4:10, 4:12, 0] = 48765
    gray_extra[..., 1] = 65535
    gray_extra[4:10, 4:12, 1] = 0

    src_contig = tmp_path / "gray16_extra0_contig.tif"
    tifffile.imwrite(
        src_contig, gray_extra, photometric="minisblack", planarconfig="contig", extrasamples=[0]
    )
    dec_contig = read_tiff_16(src_contig)
    assert dec_contig.shape == (16, 20)
    assert np.array_equal(dec_contig, gray_extra[..., 0])

    # MINISWHITE with ExtraSamples=0 drops the extra sample and inverts the luma plane.
    src_white = tmp_path / "gray16_white_extra0.tif"
    tifffile.imwrite(
        src_white, gray_extra, photometric="miniswhite", planarconfig="contig", extrasamples=[0]
    )
    dec_white = read_tiff_16(src_white)
    assert dec_white.shape == (16, 20)
    assert np.array_equal(dec_white, np.uint16(65535) - gray_extra[..., 0])

    # Gray + real alpha (2 and 1) still keep the alpha plane (and un-premultiply for 1).
    src_la2 = tmp_path / "gray16_extra2.tif"
    tifffile.imwrite(
        src_la2, gray_extra, photometric="minisblack", planarconfig="contig", extrasamples=[2]
    )
    assert np.array_equal(read_tiff_16(src_la2), gray_extra)

    la1 = np.empty((16, 16, 2), dtype=np.uint16)
    la1[..., 0] = 20000
    la1[..., 1] = 32768
    src_la1 = tmp_path / "gray16_extra1.tif"
    tifffile.imwrite(
        src_la1, la1, photometric="minisblack", planarconfig="contig", extrasamples=[1]
    )
    dec_la1 = read_tiff_16(src_la1)
    assert dec_la1.shape == (16, 16, 2)
    assert 39500.0 <= float(dec_la1[..., 0].mean()) <= 40500.0
    assert int(dec_la1[0, 0, 1]) == 32768

    # Planar-separate 2-channel gray+extra(0) opens through ImageManager at both 8 and 16 bits.
    src_sep = tmp_path / "gray16_extra0_sep.tif"
    tifffile.imwrite(
        src_sep,
        np.ascontiguousarray(np.moveaxis(gray_extra, -1, 0)),
        photometric="minisblack",
        planarconfig="separate",
        extrasamples=[0],
    )
    for bit_depth in (8, 16):
        loaded = ImageManager().load(str(src_sep), bit_depth=bit_depth)
        assert loaded["alpha_image"] is None
        assert loaded["grayscale"] is True
        assert loaded["original_mode"] == "I;16"
    loaded16 = ImageManager().load(str(src_sep), bit_depth=16)
    patch_u16 = float(loaded16["tensor"].numpy()[0, 6, 6] * 65535.0)
    assert abs(patch_u16 - 48765.0) <= 1.0

    out_png = tmp_path / "gray16_extra0_out.png"
    _run_identity_job(tmp_path, src_sep, out_png, "png", 16)
    dec_png, colour = read_png_16(out_png)
    assert colour in (0, 2)
    if colour == 0:
        assert np.abs(dec_png.astype(np.int32) - gray_extra[..., 0].astype(np.int32)).max() <= 1
    else:
        assert (
            np.abs(dec_png[..., 0].astype(np.int32) - gray_extra[..., 0].astype(np.int32)).max()
            <= 1
        )


def _write_avif_10bit(
    path: Path,
    height: int = 64,
    width: int = 96,
    *,
    rgb: np.ndarray | None = None,
    nclx: tuple[int, int] | None = None,
    pix_fmt: str = "yuv420p10le",
) -> np.ndarray:
    """A 10-bit AVIF of smooth ramps (the low bits carry the gradient) and its 16-bit source.

    ``rgb`` (0..1) replaces the ramps; ``nclx`` = (primaries, transfer) names the colours in
    the file's nclx box, with no ICC profile; ``pix_fmt`` "yuv420p" writes 8 bits."""
    import av

    if "libsvtav1" not in av.codecs_available or "avif" not in av.formats_available:
        pytest.skip("this PyAV build cannot write AVIF")
    if rgb is None:
        ramp_x = np.linspace(0.05, 0.95, width)[None, :] * np.ones((height, 1))
        ramp_y = np.linspace(0.05, 0.95, height)[:, None] * np.ones((1, width))
        rgb = np.stack([ramp_x, 1.0 - ramp_x, ramp_y], axis=2)
    height, width = rgb.shape[:2]
    source = np.round(rgb * 65535).astype(np.uint16)
    with av.open(str(path), "w", format="avif") as container:
        stream = container.add_stream("libsvtav1", rate=1)
        stream.width, stream.height, stream.pix_fmt = width, height, pix_fmt
        stream.options = {"crf": "4"}
        if nclx is not None:
            context = stream.codec_context
            context.color_primaries, context.color_trc, context.colorspace = (*nclx, 1)
        frame = av.VideoFrame.from_ndarray(source, format="rgb48le").reformat(
            format=pix_fmt, dst_colorspace="ITU709" if nclx is not None else None
        )
        frame.pts = 0
        for packet in stream.encode(frame):
            container.mux(packet)
        for packet in stream.encode():
            container.mux(packet)
    return source


def test_a_10bit_avif_keeps_its_high_bits(tmp_path):
    """R1-03: a 10-bit AVIF was read as 8-bit ("AVIF · 8-bit", an 8-bit PNG out). It counts as
    high bit depth, as a 16-bit PNG or TIFF does, and loads without dropping the low bits."""
    from localsr.core.image_io import probe_source_bits, resolve_output_bit_depth

    path = tmp_path / "avif_10bit.avif"
    _write_avif_10bit(path)
    assert probe_source_bits(path) == 10
    assert resolve_output_bit_depth("png", photo_bit_depth="auto", source_path=path) == 16

    manager = ImageManager()
    wide = manager.load(str(path), bit_depth=16)["tensor"].permute(1, 2, 0).numpy()
    # More than 256 levels survive in each channel.
    assert len(np.unique(np.round(wide[..., 0] * 65535))) > 256
    # The colours are those of the 8-bit decode, to a few 8-bit steps.
    narrow = ImageManager().load(str(path), bit_depth=8)["tensor"].permute(1, 2, 0).numpy()
    assert wide.shape == narrow.shape == (64, 96, 3)
    assert np.abs(wide - narrow).max() <= 5 / 255
    preview = ImageManager()._load(str(path), preview_dimension=64)
    assert (preview["source_format"], preview["bits"]) == ("avif", 10)


def _packaged_demuxers_only(monkeypatch) -> None:
    """``av.open`` as the bundled FFmpeg answers it: a format name outside codec-policy.json's
    demuxers does not exist there and PyAV raises ValueError (PA-05). The PyPI wheel also has
    an output-only ``avif`` format, so without this the tests read the bytes branch fine."""
    import json

    import av

    policy = json.loads(
        (Path(__file__).parents[1] / "packaging" / "ffmpeg" / "codec-policy.json").read_text()
    )
    demuxers = set(policy["demuxers"])
    real_open = av.open

    def packaged_open(file, mode="r", format=None, **kwargs):
        if mode == "r" and format is not None and format not in demuxers:
            raise ValueError(f"no container format {format!r}")
        return real_open(file, mode, format=format, **kwargs)

    monkeypatch.setattr(av, "open", packaged_open)


def test_a_10bit_avif_opened_from_verified_bytes_keeps_its_high_bits_in_the_packaged_build(
    tmp_path, monkeypatch
):
    """PA-05: the app always loads a photo from the bytes it verified against the approved file
    identity, and that branch opened them with ``format="avif"``, a name the bundled FFmpeg
    lacks (codec-policy.json lists only the mov/mp4 demuxer for ISO-BMFF). The read failed and
    the photo came out at 8 bits under an "AVIF · 10-bit" probe."""
    from localsr.core.output_publish import file_identity_of_open_file

    path = tmp_path / "avif_10bit.avif"
    _write_avif_10bit(path)
    with open(path, "rb") as handle:
        identity = file_identity_of_open_file(handle)
    assert identity is not None
    _packaged_demuxers_only(monkeypatch)

    wide = (
        ImageManager()
        .load(str(path), bit_depth=16, expected_source_file_identity=identity)["tensor"]
        .permute(1, 2, 0)
        .numpy()
    )
    assert wide.shape == (64, 96, 3)
    assert len(np.unique(np.round(wide[..., 0] * 65535))) > 256


# avifenc's (irot, imir) for each EXIF orientation: irot turns anti-clockwise, imir 0 flips
# top to bottom and 1 left to right, and the mirror is applied after the turn.
_AVIF_ORIENTATION_BOXES = {
    1: (None, None),
    2: (None, 1),
    3: (2, None),
    4: (None, 0),
    5: (1, 0),
    6: (3, None),
    7: (3, 0),
    8: (1, None),
}


@pytest.mark.parametrize("orientation", sorted(_AVIF_ORIENTATION_BOXES))
def test_a_turned_or_mirrored_10bit_avif_keeps_its_high_bits(tmp_path, orientation):
    """A 10-bit AVIF shot in portrait (an irot box) fell back to the 8-bit decode at 16 bits:
    FFmpeg turned the frame by the box, so it no longer matched Pillow's stored size. Every
    irot/imir pair loads upright, in the 8-bit decode's orientation, with its low bits."""
    import shutil
    import subprocess

    from localsr.core.image_io_16bit import write_png_16

    if shutil.which("avifenc") is None:
        pytest.skip("needs avifenc")
    height, width = 40, 60
    y, x = np.mgrid[0:height, 0:width]
    pixels = np.zeros((height, width, 3), np.uint16)
    pixels[..., 0] = x * 1000
    pixels[..., 1] = y * 1500
    pixels[..., 2] = (x + y) * 600
    source = tmp_path / "source16.png"
    with open(source, "wb") as handle:
        write_png_16(handle, pixels)
    path = tmp_path / f"orientation{orientation}.avif"
    command = ["avifenc", "-d", "10", "-l"]
    irot, imir = _AVIF_ORIENTATION_BOXES[orientation]
    if irot is not None:
        command += ["--irot", str(irot)]
    if imir is not None:
        command += ["--imir", str(imir)]
    subprocess.run([*command, str(source), str(path)], check=True, capture_output=True)
    with Image.open(path) as image:
        assert image.getexif().get(274, 1) == orientation

    wide = ImageManager().load(str(path), bit_depth=16)["tensor"].permute(1, 2, 0).numpy()
    narrow = ImageManager().load(str(path), bit_depth=8)["tensor"].permute(1, 2, 0).numpy()
    upright = (width, height) if orientation >= 5 else (height, width)
    assert wide.shape[:2] == narrow.shape[:2] == upright
    levels = np.unique(np.rint(wide * 65535).astype(np.int64))
    assert not np.all(levels % 257 == 0), "the 10-bit AVIF was read through the 8-bit decoder"
    assert np.abs(wide - narrow).max() <= 5 / 255


def _p3_to_srgb(p3: np.ndarray) -> np.ndarray:
    """Display P3 code values to sRGB ones (both on the sRGB curve), unclipped, from the
    H.273 primaries: an independent check of the profile LocalSR builds."""
    linear = np.where(p3 <= 0.04045, p3 / 12.92, ((p3 + 0.055) / 1.055) ** 2.4)
    matrix = np.array(
        [
            [1.2249401, -0.2249404, 0.0],
            [-0.0420569, 1.0420571, 0.0],
            [-0.0196376, -0.0786361, 1.0982735],
        ]
    )
    out = np.clip(linear @ matrix.T, 0.0, 1.0)
    return np.where(out <= 0.0031308, out * 12.92, 1.055 * out ** (1 / 2.4) - 0.055)


@pytest.mark.parametrize("pix_fmt", ["yuv420p", "yuv420p10le"])
def test_a_display_p3_avif_named_only_by_nclx_keeps_its_colours(tmp_path, pix_fmt):
    """An AVIF whose colours are named only in its nclx box (primaries 12 = P3-D65, transfer
    13 = the sRGB curve, no ICC) was read as sRGB: the output had the same numbers and no
    profile, so viewers showed duller colours. The 8-bit load now converts it to sRGB and
    the 16-bit load keeps a Display P3 profile, as for an embedded profile."""
    p3 = np.array([0.8, 0.4, 0.2])
    path = tmp_path / "p3.avif"
    _write_avif_10bit(path, rgb=np.broadcast_to(p3, (32, 48, 3)), nclx=(12, 13), pix_fmt=pix_fmt)
    with Image.open(path) as image:
        assert not image.info.get("icc_profile")
        # Pillow's own YUV decode, before any colour handling (a few levels off ``p3``).
        decoded = np.asarray(image.convert("RGB"), dtype=np.float64)[16, 24] / 255

    narrow = ImageManager().load(str(path), bit_depth=8)
    profile = ImageCms.ImageCmsProfile(io.BytesIO(narrow["icc_profile"]))
    assert "sRGB" in ImageCms.getProfileDescription(profile)
    pixel = narrow["tensor"].numpy()[:, 16, 24]
    assert np.abs(pixel - _p3_to_srgb(decoded)).max() <= 2 / 255, (pixel, decoded)
    assert np.abs(pixel - decoded).max() >= 10 / 255  # converted, not the P3 numbers

    if pix_fmt == "yuv420p":
        return
    wide = ImageManager().load(str(path), bit_depth=16)
    profile = ImageCms.ImageCmsProfile(io.BytesIO(wide["icc_profile"]))
    assert ImageCms.getProfileDescription(profile).strip() == "Display P3"
    wide_pixel = wide["tensor"].numpy()[:, 16, 24].astype(np.float64)
    assert np.abs(wide_pixel - p3).max() <= 3 / 255

    # The 16-bit PNG carries the profile, and LocalSR's own 8-bit reading of it gives back
    # the same sRGB colour as the source's.
    out = tmp_path / "p3_out.png"
    _run_identity_job(tmp_path, path, out, "png", 16)
    with Image.open(out) as saved:
        assert saved.info.get("icc_profile") == wide["icc_profile"]
    again = ImageManager().load(str(out), bit_depth=8)["tensor"].numpy()[:, 16, 24]
    assert np.abs(again - _p3_to_srgb(wide_pixel)).max() <= 2 / 255


def test_a_ramped_10bit_display_p3_avif_still_keeps_its_high_bits(tmp_path):
    path = tmp_path / "p3_ramp.avif"
    _write_avif_10bit(path, nclx=(12, 13))
    wide = ImageManager().load(str(path), bit_depth=16)
    assert wide["icc_profile"] is not None
    assert len(np.unique(np.round(wide["tensor"].numpy()[0] * 65535))) > 256


def test_an_srgb_named_avif_gets_no_made_up_profile(tmp_path):
    """BT.709 primaries with the sRGB curve are sRGB already: nothing changes for them."""
    path = tmp_path / "srgb.avif"
    _write_avif_10bit(path, nclx=(1, 13))
    assert ImageManager().load(str(path), bit_depth=16)["icc_profile"] is None
    loaded = ImageManager().load(str(path), bit_depth=8)
    assert loaded["icc_profile"] is None


@pytest.mark.parametrize(
    ("primaries", "transfer", "expected"),
    [(12, 13, "Display P3"), (9, 1, "BT.2020 (BT.709 curve)"), (9, 13, "BT.2020 (sRGB curve)")],
)
def test_nclx_profiles_match_their_code_points(primaries, transfer, expected):
    from localsr.core.nclx_profile import nclx_profile

    profile = ImageCms.ImageCmsProfile(io.BytesIO(nclx_profile(primaries, transfer)))
    assert ImageCms.getProfileDescription(profile).strip() == expected
    to_srgb = ImageCms.buildTransform(profile, ImageCms.createProfile("sRGB"), "RGB", "RGB")
    grey = ImageCms.applyTransform(Image.new("RGB", (1, 1), (128, 128, 128)), to_srgb)
    assert abs(grey.getpixel((0, 0))[1] - (128 if transfer == 13 else 140)) <= 1
    if primaries == 12:
        colour = np.array([204, 102, 51]) / 255
        converted = ImageCms.applyTransform(Image.new("RGB", (1, 1), (204, 102, 51)), to_srgb)
        assert (
            np.abs(np.array(converted.getpixel((0, 0))) / 255 - _p3_to_srgb(colour)).max()
            <= 2 / 255
        )


@pytest.mark.parametrize(
    ("primaries", "transfer"), [(1, 13), (2, 2), (11, 17), (12, 16), (9, 18), (13, 13)]
)
def test_nclx_pairs_without_a_mapping_stay_unprofiled(primaries, transfer):
    from localsr.core.nclx_profile import nclx_profile

    assert nclx_profile(primaries, transfer) is None
