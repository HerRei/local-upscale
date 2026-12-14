"""FITS I/O, linear auto-stretch, C4/C6 bit-depth probe/output, and W-08 resize note tests."""

from __future__ import annotations

import json
import struct
import threading
from pathlib import Path
from types import SimpleNamespace

import cv2
import numpy as np
import pytest
import tifffile
import torch
from PIL import Image

from localsr.core.image_io import ImageManager
from localsr.core.image_io_16bit import read_png_16, write_png_16, write_tiff_16
from localsr.core.inference import InferenceEngine
from localsr.core.model_adapter import NormalizedModelInfo
from localsr.protocol.messages import JobCompleted, MediaProbeRequest
from localsr.worker.image_job import ImageJobRunner
from localsr.worker.request_validation import validate_image_job
from localsr.worker.server import WorkerServer, _engine_features

_BLOCK = 2880


def _card(keyword: str, value: object, comment: str = "") -> bytes:
    """Format a standard 80-byte FITS header card."""
    key = keyword.ljust(8)[:8]
    if isinstance(value, bool):
        val = "T" if value else "F"
        body = f"{key}= {val:>20s}"
    elif isinstance(value, int):
        body = f"{key}= {value:>20d}"
    elif isinstance(value, float):
        body = f"{key}= {value:>20.10G}"
    elif isinstance(value, str):
        escaped = value.replace("'", "''")
        quoted = f"'{escaped:<8s}'" if len(escaped) < 8 else f"'{escaped}'"
        body = f"{key}= {quoted:<20s}"
    else:
        raise TypeError(type(value))
    if comment:
        body = f"{body} / {comment}"
    return body.encode("ascii").ljust(80, b" ")[:80]


def _pad_header(cards: list[bytes]) -> bytes:
    raw = b"".join(cards) + b"END".ljust(80, b" ")
    rem = len(raw) % _BLOCK
    return raw + (b" " * (_BLOCK - rem) if rem else b"")


def _pad_data(data: bytes) -> bytes:
    rem = len(data) % _BLOCK
    return data + (b"\x00" * (_BLOCK - rem) if rem else b"")


def _make_raw_fits(
    path: Path,
    array: np.ndarray,
    *,
    bitpix: int,
    bzero: float = 0.0,
    bscale: float = 1.0,
    extra_cards: list[bytes] | None = None,
    interleaved: bool = False,
) -> Path:
    """Build a standard 2880-byte FITS file from a numpy array."""
    cards: list[bytes] = [_card("SIMPLE", True), _card("BITPIX", bitpix)]
    if array.ndim == 2:
        height, width = array.shape
        cards.extend([_card("NAXIS", 2), _card("NAXIS1", width), _card("NAXIS2", height)])
        payload = array
    elif array.ndim == 3 and interleaved:
        height, width, channels = array.shape
        cards.extend(
            [
                _card("NAXIS", 3),
                _card("NAXIS1", channels),
                _card("NAXIS2", width),
                _card("NAXIS3", height),
                _card("INTERLEV", True),
            ]
        )
        payload = array
    elif array.ndim == 3:
        height, width, channels = array.shape
        cards.extend(
            [
                _card("NAXIS", 3),
                _card("NAXIS1", width),
                _card("NAXIS2", height),
                _card("NAXIS3", channels),
            ]
        )
        payload = np.transpose(array, (2, 0, 1))
    else:
        raise ValueError(f"Unexpected ndim: {array.ndim}")

    if bzero != 0.0:
        cards.append(_card("BZERO", bzero))
    if bscale != 1.0:
        cards.append(_card("BSCALE", bscale))
    if extra_cards:
        cards.extend(extra_cards)

    dtype_map = {8: ">u1", 16: ">i2", 32: ">i4", -32: ">f4", -64: ">f8"}
    raw_bytes = np.ascontiguousarray(payload, dtype=dtype_map[bitpix]).tobytes()
    path.write_bytes(_pad_header(cards) + _pad_data(raw_bytes))
    return path


def _make_fits_table(path: Path, xtension: str = "BINTABLE") -> Path:
    primary = _pad_header([_card("SIMPLE", True), _card("BITPIX", 8), _card("NAXIS", 0)])
    ext = _pad_header(
        [
            _card("XTENSION", xtension),
            _card("BITPIX", 8),
            _card("NAXIS", 2),
            _card("NAXIS1", 8),
            _card("NAXIS2", 2),
            _card("PCOUNT", 0),
            _card("GCOUNT", 1),
            _card("TFIELDS", 1),
        ]
    )
    path.write_bytes(primary + ext + _pad_data(b"\x00" * 16))
    return path


def _make_fits_cube(path: Path, slices: int = 5) -> Path:
    cards = [
        _card("SIMPLE", True),
        _card("BITPIX", -32),
        _card("NAXIS", 3),
        _card("NAXIS1", 16),
        _card("NAXIS2", 12),
        _card("NAXIS3", slices),
    ]
    raw = np.zeros((slices, 12, 16), dtype=">f4").tobytes()
    path.write_bytes(_pad_header(cards) + _pad_data(raw))
    return path


def _linear_starfield(height: int = 48, width: int = 64, channels: int | None = None) -> np.ndarray:
    """Synthetic linear astro stack: dark sky background (~0.002), faint nebula, bright stars."""
    rng = np.random.default_rng(42)
    shape = (height, width) if channels is None else (height, width, channels)
    img = np.clip(rng.normal(0.002, 0.0003, size=shape), 0.0005, 0.006).astype(np.float32)
    yy, xx = np.ogrid[:height, :width]
    nebula = np.exp(-((xx - width * 0.5) ** 2 + (yy - height * 0.5) ** 2) / (2.0 * 10.0**2))
    if channels is None:
        img += (0.012 * nebula).astype(np.float32)
        img[height // 5, width // 5] = 0.85
        img[height - 4, width - 5] = 0.72
    else:
        img[..., 0] += (0.016 * nebula).astype(np.float32)
        img[..., 1] += (0.010 * nebula).astype(np.float32)
        img[..., 2] += (0.008 * nebula).astype(np.float32)
        img[height // 5, width // 5] = (0.90, 0.85, 0.80)
        img[height - 4, width - 5] = (0.70, 0.75, 0.92)
    return np.clip(img, 0.0, 1.0).astype(np.float32)


class _ScaleModel(torch.nn.Module):
    def __init__(self, scale: int = 1):
        super().__init__()
        self.scale = scale

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        if self.scale == 1:
            return x
        return torch.nn.functional.interpolate(x, scale_factor=self.scale, mode="nearest")


def _run_job(
    tmp_path: Path,
    source_path: Path,
    output_path: Path,
    fmt: str,
    *,
    scale: int = 1,
    output_bit_depth: int | None = None,
    photo_bit_depth: str | None = None,
    fits_stretch: str | None = None,
    target_size: dict[str, object] | None = None,
) -> list[object]:
    info = NormalizedModelInfo("Synthetic", scale, 3, 3, True, False, 1, 1, "synthetic.pth", [])
    adapter = SimpleNamespace(
        inspect=lambda _path: info,
        load=lambda _path, _dev, _prec: (_ScaleModel(scale).eval(), info),
        release=lambda: None,
        status_callback=None,
        cancel_event=None,
        allow_unverified_checkpoints=True,
        approved_checkpoint=None,
    )
    engine = InferenceEngine(adapter)
    scratch = tmp_path / f"scratch-{output_path.stem}"
    scratch.mkdir(exist_ok=True)
    emitted: list[object] = []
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
        "job_id": f"job-{output_path.stem}",
        "image_path": str(source_path),
        "model_path": "synthetic.pth",
        "output_path": str(output_path),
        "scratch_directory": str(scratch),
        "output_temporary_directory": str(scratch),
        "output_format": fmt,
        "device": "cpu",
        "tile_size": 64,
        "halo": 4,
        "precision": "fp32",
        "jpeg_quality": 98,
        "preserve_metadata": True,
        "safe_memory": False,
        "preview_enabled": False,
        "output_scale": None if target_size is not None else scale,
    }
    if output_bit_depth is not None:
        data["output_bit_depth"] = output_bit_depth
    if photo_bit_depth is not None:
        data["photo_bit_depth"] = photo_bit_depth
    if fits_stretch is not None:
        data["fits_stretch"] = fits_stretch
    if target_size is not None:
        data["target_size"] = target_size
    validate_image_job(data)
    runner.run(str(data["job_id"]), data)
    return emitted


def _probe_via_worker(monkeypatch, capsys, paths: list[Path], **extra) -> dict[str, dict]:
    worker = WorkerServer()
    monkeypatch.setattr(worker, "reader_thread_func", lambda: None)
    for path in paths:
        req = json.loads(MediaProbeRequest(str(path), max_dimension=128).to_json())
        req["data"].update(extra)
        worker.message_queue.put(req)
    worker.message_queue.put({"type": "shutdown_request", "data": {}})
    worker.run()
    responses = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    return {
        msg["data"]["media_path"]: msg
        for msg in responses
        if msg["type"] in ("media_info", "media_probe_failed")
    }


def test_engine_features_advertise_image_fits():
    assert "image_fits" in _engine_features()


def test_fits_16bit_int_and_32bit_float_mono_and_rgb_roundtrip(tmp_path):
    from localsr.core.fits_io import read_fits

    cards = [
        _card("OBJECT", "M42 Orion"),
        _card("TELESCOP", "Askar 103APO"),
        _card("EXPTIME", 180.0),
    ]

    # 1. Synthetic 32-bit float mono FITS -> FITS out (untouched linear) & PNG out (stretched)
    mono_f32 = _linear_starfield(40, 56, channels=None)
    src_mono_f32 = _make_raw_fits(
        tmp_path / "mono_f32.fits", mono_f32, bitpix=-32, extra_cards=cards
    )
    out_mono_fits = tmp_path / "mono_f32_out.fits"
    emitted = _run_job(tmp_path, src_mono_f32, out_mono_fits, "fits", scale=1)
    assert any(isinstance(m, JobCompleted) for m in emitted), emitted
    round_mono = read_fits(out_mono_fits)
    assert round_mono.header.bitpix == -32
    assert round_mono.mono is True
    assert (round_mono.header.width, round_mono.header.height) == (56, 40)
    assert np.allclose(round_mono.data, mono_f32, atol=1e-4)
    header_text = b"".join(round_mono.header.cards).decode("ascii")
    assert "M42 Orion" in header_text and "Askar 103APO" in header_text

    # PNG output with default fits_stretch="auto" must be noticeably brighter (auto-stretched)
    out_mono_png = tmp_path / "mono_f32_stretched.png"
    emitted_png = _run_job(tmp_path, src_mono_f32, out_mono_png, "png", scale=1)
    assert any(isinstance(m, JobCompleted) for m in emitted_png), emitted_png
    stretched_px = np.asarray(Image.open(out_mono_png), dtype=np.float32) / 255.0
    assert float(np.median(stretched_px)) > 0.15
    assert float(np.median(stretched_px)) > float(np.median(mono_f32)) * 20.0

    # PNG output with fits_stretch="none" keeps raw dark linear brightness
    out_mono_png_none = tmp_path / "mono_f32_linear.png"
    emitted_none = _run_job(
        tmp_path, src_mono_f32, out_mono_png_none, "png", scale=1, fits_stretch="none"
    )
    assert any(isinstance(m, JobCompleted) for m in emitted_none), emitted_none
    linear_px = np.asarray(Image.open(out_mono_png_none), dtype=np.float32) / 255.0
    assert float(np.median(linear_px)) < 0.02

    # 2. Synthetic 16-bit unsigned integer RGB FITS (BZERO=32768) -> FITS out & PNG out
    rgb_lin = _linear_starfield(36, 48, channels=3)
    rgb_u16 = np.rint(rgb_lin * 65535.0).astype(np.uint16)
    rgb_i16 = (rgb_u16.astype(np.int32) - 32768).astype(np.int16)
    src_rgb_i16 = _make_raw_fits(
        tmp_path / "rgb_u16.fit", rgb_i16, bitpix=16, bzero=32768.0, bscale=1.0, extra_cards=cards
    )
    out_rgb_fits = tmp_path / "rgb_u16_out.fits"
    emitted_rgb = _run_job(tmp_path, src_rgb_i16, out_rgb_fits, "fits", scale=1)
    assert any(isinstance(m, JobCompleted) for m in emitted_rgb), emitted_rgb
    round_rgb = read_fits(out_rgb_fits)
    assert round_rgb.header.bitpix == -32
    assert round_rgb.mono is False
    assert (round_rgb.header.width, round_rgb.header.height) == (48, 36)
    assert np.allclose(round_rgb.data, rgb_u16.astype(np.float32) / 65535.0, atol=1e-4)
    rgb_header_text = b"".join(round_rgb.header.cards).decode("ascii")
    assert "M42 Orion" in rgb_header_text and "BZERO" not in rgb_header_text

    out_rgb_png = tmp_path / "rgb_u16_stretched.png"
    emitted_rgb_png = _run_job(tmp_path, src_rgb_i16, out_rgb_png, "png", scale=1)
    assert any(isinstance(m, JobCompleted) for m in emitted_rgb_png), emitted_rgb_png
    rgb_stretched_px = np.asarray(Image.open(out_rgb_png), dtype=np.float32) / 255.0
    assert float(np.median(rgb_stretched_px)) > 0.15


def test_fits_bitpix_variants_and_interleaved_rgb(tmp_path):
    from localsr.core.fits_io import read_fits

    # BITPIX=8 mono
    arr8 = np.linspace(0, 255, 24 * 32, dtype=np.uint8).reshape(24, 32)
    p8 = _make_raw_fits(tmp_path / "img8.fts", arr8, bitpix=8)
    f8 = read_fits(p8)
    assert f8.bits == 8 and f8.mono is True and f8.linear is False
    assert np.allclose(f8.data, arr8.astype(np.float32) / 255.0, atol=1e-5)

    # BITPIX=32 unsigned with BZERO
    arr32_lin = _linear_starfield(20, 28, channels=None)
    u32 = np.rint(arr32_lin.astype(np.float64) * 4294967295.0).astype(np.uint32)
    i32 = (u32.astype(np.int64) - 2147483648).astype(np.int32)
    p32 = _make_raw_fits(tmp_path / "img32.fits", i32, bitpix=32, bzero=2147483648.0, bscale=1.0)
    f32 = read_fits(p32)
    assert f32.bits == 32 and f32.mono is True and f32.linear is True
    assert np.allclose(f32.data, arr32_lin, atol=1e-4)

    # BITPIX=-64 interleaved RGB
    rgb64 = _linear_starfield(20, 28, channels=3).astype(np.float64)
    p64 = _make_raw_fits(tmp_path / "rgb64.fits", rgb64, bitpix=-64, interleaved=True)
    f64 = read_fits(p64)
    assert f64.bits == 32 and f64.mono is False and f64.linear is True
    assert (f64.header.width, f64.header.height) == (28, 20)
    assert np.allclose(f64.data, rgb64.astype(np.float32), atol=1e-5)


@pytest.mark.parametrize(
    ("filename", "builder"),
    [
        ("catalog.fits", lambda p: _make_fits_table(p, "BINTABLE")),
        ("ascii_tab.fits", lambda p: _make_fits_table(p, "TABLE")),
        ("spectral_cube.fits", lambda p: _make_fits_cube(p, slices=5)),
    ],
)
def test_fits_tables_and_cubes_rejected_with_exact_sentence(
    tmp_path, monkeypatch, capsys, filename, builder
):
    path = builder(tmp_path / filename)
    expected = f"{filename} is a FITS table or cube, not one picture."
    with pytest.raises(Exception, match=f"^{expected}$"):
        ImageManager().load(str(path))
    probed = _probe_via_worker(monkeypatch, capsys, [path])
    assert probed[str(path)]["type"] == "media_probe_failed"
    assert probed[str(path)]["data"]["error_message"] == expected


def test_probe_exposes_bits_and_fits_metadata(tmp_path, monkeypatch, capsys):
    # 8-bit PNG
    png8 = tmp_path / "eight.png"
    Image.new("RGB", (24, 16), (120, 140, 160)).save(png8)

    # 16-bit greyscale PNG (I;16)
    png16_grey = tmp_path / "grey16.png"
    grey16 = np.linspace(0, 65535, 16 * 24, dtype=np.uint16).reshape(16, 24)
    write_png_16(png16_grey, grey16)

    # 16-bit RGB PNG
    png16_rgb = tmp_path / "rgb16.png"
    rgb16 = np.full((16, 24, 3), 40000, dtype=np.uint16)
    write_png_16(png16_rgb, rgb16)

    # 16-bit TIFF
    tif16 = tmp_path / "deep16.tiff"
    write_tiff_16(tif16, rgb16)

    # 16-bit integer linear mono FITS
    mono_u16 = np.rint(_linear_starfield(24, 32, channels=None) * 65535.0).astype(np.uint16)
    fits16 = _make_raw_fits(
        tmp_path / "stack16.fits",
        (mono_u16.astype(np.int32) - 32768).astype(np.int16),
        bitpix=16,
        bzero=32768.0,
    )

    # 32-bit float already-stretched RGB FITS
    stretched = np.linspace(0.05, 0.95, 24 * 32 * 3, dtype=np.float32).reshape(24, 32, 3)
    fits32 = _make_raw_fits(tmp_path / "stretched32.fits", stretched, bitpix=-32)

    probed = _probe_via_worker(
        monkeypatch, capsys, [png8, png16_grey, png16_rgb, tif16, fits16, fits32]
    )

    d8 = probed[str(png8)]["data"]
    assert d8["source_format"] == "png" and d8["bits"] == 8 and "fits" not in d8

    dg16 = probed[str(png16_grey)]["data"]
    assert dg16["source_format"] == "png" and dg16["bits"] == 16

    dr16 = probed[str(png16_rgb)]["data"]
    assert dr16["source_format"] == "png" and dr16["bits"] == 16

    dt16 = probed[str(tif16)]["data"]
    assert dt16["source_format"] == "tiff" and dt16["bits"] == 16

    df16 = probed[str(fits16)]["data"]
    assert df16["source_format"] == "fits"
    assert df16["bits"] == 16
    assert df16["fits"] == {"linear": True, "mono": True}

    df32 = probed[str(fits32)]["data"]
    assert df32["source_format"] == "fits"
    assert df32["bits"] == 32
    assert df32["fits"] == {"linear": False, "mono": False}


@pytest.mark.parametrize("with_alpha", [False, True])
@pytest.mark.parametrize("src_kind", ["png", "tiff"])
@pytest.mark.parametrize("out_fmt", ["png", "tif"])
def test_16bit_png_and_tiff_outputs_honour_bit_depth_and_preserve_alpha(
    tmp_path, with_alpha, src_kind, out_fmt
):
    rng = np.random.default_rng(79)
    rgb16 = rng.integers(0, 65536, (18, 24, 3), dtype=np.uint16)
    rgb16[0, 0] = (1000, 1001, 1002)
    if with_alpha:
        alpha16 = rng.integers(1000, 65000, (18, 24, 1), dtype=np.uint16)
        alpha16[:3, :3, 0] = 0
        src_pixels = np.concatenate([rgb16, alpha16], axis=-1)
    else:
        src_pixels = rgb16

    src = tmp_path / f"in_{src_kind}_{with_alpha}.{src_kind}"
    if src_kind == "png":
        write_png_16(src, src_pixels)
    else:
        write_tiff_16(src, src_pixels)

    # output_bit_depth=16 -> verified 16-bit container with alpha preserved
    out16 = tmp_path / f"out16_{src_kind}_{with_alpha}.{out_fmt}"
    emitted16 = _run_job(tmp_path, src, out16, out_fmt, scale=1, output_bit_depth=16)
    assert any(isinstance(m, JobCompleted) for m in emitted16), emitted16
    if out_fmt == "png":
        ihdr = out16.read_bytes()[16:29]
        _, _, depth, colour, _, _, _ = struct.unpack(">IIBBBBB", ihdr)
        assert depth == 16
        assert colour == (6 if with_alpha else 2)
        decoded = read_png_16(out16)
        assert decoded is not None and decoded[0].dtype == np.uint16
        assert decoded[0].shape == (18, 24, 4 if with_alpha else 3)
        if with_alpha:
            assert int(decoded[0][:3, :3, 3].max()) == 0
    else:
        with tifffile.TiffFile(out16) as tf:
            page = tf.pages[0]
            assert page.bitspersample == 16
            arr = page.asarray()
            assert arr.dtype == np.uint16 and arr.shape == (18, 24, 4 if with_alpha else 3)
            if with_alpha:
                assert int(arr[:3, :3, 3].max()) == 0

    # output_bit_depth=8 -> verified 8-bit container with alpha preserved
    out8 = tmp_path / f"out8_{src_kind}_{with_alpha}.{out_fmt}"
    emitted8 = _run_job(tmp_path, src, out8, out_fmt, scale=1, output_bit_depth=8)
    assert any(isinstance(m, JobCompleted) for m in emitted8), emitted8
    if out_fmt == "png":
        ihdr = out8.read_bytes()[16:29]
        _, _, depth, colour, _, _, _ = struct.unpack(">IIBBBBB", ihdr)
        assert depth == 8
        assert colour == (6 if with_alpha else 2)
    else:
        with tifffile.TiffFile(out8) as tf:
            page = tf.pages[0]
            assert page.bitspersample == 8
            arr = page.asarray()
            assert arr.dtype == np.uint8 and arr.shape == (18, 24, 4 if with_alpha else 3)


def test_photo_bit_depth_auto_resolves_from_source_depth(tmp_path):
    # 16-bit TIFF with photo_bit_depth="auto" -> 16-bit PNG
    rgb16 = np.full((16, 20, 3), 32001, dtype=np.uint16)
    src16 = tmp_path / "deep.tiff"
    write_tiff_16(src16, rgb16)
    out_auto_16 = tmp_path / "auto16.png"
    emitted = _run_job(tmp_path, src16, out_auto_16, "png", scale=1, photo_bit_depth="auto")
    assert any(isinstance(m, JobCompleted) for m in emitted), emitted
    decoded = cv2.imread(str(out_auto_16), cv2.IMREAD_UNCHANGED)
    assert decoded is not None and decoded.dtype == np.uint16

    # 8-bit PNG with photo_bit_depth="auto" -> 8-bit PNG
    src8 = tmp_path / "eight.png"
    Image.new("RGB", (20, 16), (50, 100, 150)).save(src8)
    out_auto_8 = tmp_path / "auto8.png"
    emitted8 = _run_job(tmp_path, src8, out_auto_8, "png", scale=1, photo_bit_depth="auto")
    assert any(isinstance(m, JobCompleted) for m in emitted8), emitted8
    decoded8 = cv2.imread(str(out_auto_8), cv2.IMREAD_UNCHANGED)
    assert decoded8 is not None and decoded8.dtype == np.uint8


def test_w08_resize_note_matches_exact_wording(tmp_path):
    src = tmp_path / "photo.png"
    Image.new("RGB", (30, 20), (80, 120, 160)).save(src)
    # 30x20 photo with 4x model, target max_width=150 -> 150x100 (or check 5000x3333 directly too)
    emitted = _run_job(
        tmp_path, src, tmp_path / "resized.png", "png", scale=4, target_size={"max_width": 150}
    )
    done = next(m for m in emitted if isinstance(m, JobCompleted))
    assert (
        done.notes
        == "Upscaled 4\N{MULTIPLICATION SIGN}, then resized to 150 \N{MULTIPLICATION SIGN} 100."
    )

    # Verify exact 5000 x 3333 example string from docs/design/080-ui.md:659 via save_output
    from localsr.worker.image_job import save_output

    class _DummyManager:
        notes: list[str] = []

        def save(self, *_args, **_kwargs):
            return None

    info = NormalizedModelInfo("Synthetic", 4, 3, 3, True, False, 1, 1, "m.pth", [])
    notes = save_output(
        _DummyManager(),
        SimpleNamespace(shape=(3, 100, 150)),
        {},
        info,
        {
            "output_path": str(tmp_path / "exact.png"),
            "output_format": "png",
            "jpeg_quality": 98,
            "preserve_metadata": False,
            "target_pixels": [5000, 3333],
            "target_factor": 6.25,
            "resample_only": False,
        },
        threading.Event(),
    )
    assert notes == [
        "Upscaled 4\N{MULTIPLICATION SIGN}, then resized to 5000 \N{MULTIPLICATION SIGN} 3333."
    ]


def test_fits_preview_and_compare_regions_honour_fits_stretch(tmp_path):
    import base64
    import io

    from localsr.core.image_io import source_size
    from localsr.protocol.messages import PreviewReady, RegionReady
    from localsr.worker.compare_regions import RegionCache
    from localsr.worker.result_preview import render_result_preview

    linear = _linear_starfield(40, 56, channels=None)
    src = _make_raw_fits(tmp_path / "nebula.fits", linear, bitpix=-32)
    assert source_size(str(src)) == (56, 40)

    auto_msg = render_result_preview(
        {"image_path": str(src), "max_dimension": 128, "fits_stretch": "auto"}
    )
    none_msg = render_result_preview(
        {"image_path": str(src), "max_dimension": 128, "fits_stretch": "none"}
    )
    assert isinstance(auto_msg, PreviewReady) and isinstance(none_msg, PreviewReady)
    assert (auto_msg.width, auto_msg.height) == (56, 40)
    auto_arr = np.asarray(Image.open(io.BytesIO(base64.b64decode(auto_msg.jpeg_base64))))
    none_arr = np.asarray(Image.open(io.BytesIO(base64.b64decode(none_msg.jpeg_base64))))
    assert float(np.median(auto_arr)) > 40.0
    assert float(np.median(none_arr)) < 5.0

    cache = RegionCache()
    common = {
        "image_path": str(src),
        "slot": "original",
        "generation": 1,
        "target_id": "t1",
        "request_id": 1,
        "x": 0,
        "y": 0,
        "width": 56,
        "height": 40,
        "target_width": 56,
        "target_height": 40,
    }
    reg_auto = cache.render({**common, "fits_stretch": "auto"})
    reg_none = cache.render({**common, "request_id": 2, "fits_stretch": "none"})
    assert isinstance(reg_auto, RegionReady) and isinstance(reg_none, RegionReady)
    ra = np.asarray(Image.open(io.BytesIO(base64.b64decode(reg_auto.png_base64))))
    rn = np.asarray(Image.open(io.BytesIO(base64.b64decode(reg_none.png_base64))))
    assert float(np.median(ra)) > 40.0
    assert float(np.median(rn)) < 5.0


def test_fits_roworder_bottom_up_and_mef_image_extension(tmp_path):
    from localsr.core.fits_io import read_fits, write_fits

    # ROWORDER = 'BOTTOM-UP': top/bottom rows flip on read and flip back on FITS write.
    grad = np.linspace(0.001, 0.02, 24 * 32, dtype=np.float32).reshape(24, 32)
    bu = _make_raw_fits(
        tmp_path / "bottom_up.fits",
        grad,
        bitpix=-32,
        extra_cards=[_card("ROWORDER", "BOTTOM-UP"), _card("OBJECT", "M31")],
    )
    loaded = read_fits(bu)
    # Stored row 0 is at the bottom when BOTTOM-UP, so row 0 of loaded.data is stored row -1.
    assert np.allclose(loaded.data[0], grad[-1], atol=1e-6)
    out = tmp_path / "bottom_up_out.fits"
    write_fits(
        out,
        loaded.data,
        header_cards=loaded.header.cards,
        mono=True,
        row_order=loaded.header.row_order,
    )
    reloaded = read_fits(out)
    assert np.allclose(reloaded.data, loaded.data, atol=1e-6)

    # Multi-extension FITS: empty primary HDU + IMAGE extension.
    primary = _pad_header(
        [_card("SIMPLE", True), _card("BITPIX", 8), _card("NAXIS", 0), _card("TELESCOP", "JWST")]
    )
    img_ext = _pad_header(
        [
            _card("XTENSION", "IMAGE"),
            _card("BITPIX", -32),
            _card("NAXIS", 2),
            _card("NAXIS1", 32),
            _card("NAXIS2", 24),
            _card("PCOUNT", 0),
            _card("GCOUNT", 1),
        ]
    )
    mef = tmp_path / "mef_image.fits"
    mef.write_bytes(
        primary + img_ext + _pad_data(np.ascontiguousarray(grad, dtype=">f4").tobytes())
    )
    mef_img = read_fits(mef)
    assert (mef_img.header.width, mef_img.header.height) == (32, 24)
    assert np.allclose(mef_img.data, grad, atol=1e-6)
    assert b"JWST" in b"".join(mef_img.header.cards)


def test_fits_output_rejected_for_non_fits_source_and_photo_bit_depth_validated(tmp_path):
    from localsr.worker.request_validation import InvalidRequest

    base = {
        "job_id": "j1",
        "image_path": str(tmp_path / "photo.png"),
        "model_path": "m.pth",
        "output_path": str(tmp_path / "out.fits"),
        "output_format": "fits",
        "device": "cpu",
        "tile_size": 64,
        "halo": 4,
        "precision": "fp32",
        "jpeg_quality": 95,
        "preserve_metadata": True,
        "safe_memory": False,
    }
    with pytest.raises(InvalidRequest, match="FITS photo"):
        validate_image_job(base)

    with pytest.raises(InvalidRequest, match="PNG and TIFF"):
        validate_image_job({**base, "output_format": "jpg", "photo_bit_depth": "16"})
