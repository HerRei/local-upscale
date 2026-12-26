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
    preserve_metadata: bool = True,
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
        "preserve_metadata": preserve_metadata,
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


def _card_keywords(cards: tuple[bytes, ...]) -> set[str]:
    return {card[:8].decode("ascii", errors="replace").strip() for card in cards}


def test_fits_metadata_privacy_roworder_and_wcs_integrity(tmp_path):
    from localsr.core.fits_io import read_fits

    # Asymmetric vertical gradient so any broken row-order flip fails pixel orientation checks.
    height, width = 12, 16
    row_ramp = np.linspace(0.1, 0.9, height, dtype=np.float32)[:, None]
    col_ramp = np.linspace(0.0, 0.05, width, dtype=np.float32)[None, :]
    stored_grad = (row_ramp + col_ramp).astype(np.float32)

    private_cards = [
        _card("SITELAT", 47.5596),
        _card("SITELONG", 7.5886),
        _card("SITEELEV", 260.0),
        _card("OBSGEO-X", 4331297.0),
        _card("OBSGEO-B", 47.5596),
        _card("OBSERVAT", "Backyard Basel"),
        _card("CAMSN", "SN-123456"),
        _card("SERIAL", "SER-99999"),
        _card("DETSN", "DET-88888"),
        _card("OBSERVER", "Private Name"),
        _card("AUTHOR", "Private Author"),
        _card("USER", "alice"),
        _card("HOSTNAME", "alice-laptop"),
        _card("FILENAME", "/Users/alice/private.fits"),
        _card("ORIGIN", "Private Observatory"),
        _card("NOTES", "Private free-text note"),
        b"COMMENT Private backyard session details".ljust(80, b" "),
        b"HISTORY Processed on /Users/alice/secret".ljust(80, b" "),
        b"        Uncontrolled blank commentary card".ljust(80, b" "),
    ]
    safe_obs_cards = [
        _card("OBJECT", "M42 / Orion's nebula", "Synthetic Observer"),
        _card("TELESCOP", "Askar 103APO"),
        _card("INSTRUME", "ASI2600MM"),
        _card("EXPTIME", 180.0, "Synthetic Observer"),
        _card("FILTER", "Ha"),
        _card("GAIN", 100),
        _card("DATE-OBS", "2026-12-19T01:23:45"),
        _card("FOCALLEN", 700.0),
        _card("BUNIT", "ADU"),
    ]
    wcs_cards = [
        _card("WCSAXES", 2),
        _card("CTYPE1", "RA---TAN-SIP"),
        _card("CTYPE2", "DEC--TAN-SIP"),
        _card("CRPIX1", 8.0),
        _card("CRPIX2", 6.0),
        _card("CRVAL1", 83.822, "Synthetic Observer"),
        _card("CRVAL2", -5.391),
        _card("CDELT1", -0.0005),
        _card("CDELT2", 0.0005),
        _card("CD1_1", -0.0005),
        _card("CD1_2", 0.0),
        _card("CD2_1", 0.0),
        _card("CD2_2", 0.0005),
        _card("PC1_1", 1.0),
        _card("PC2_2", 1.0),
        _card("CROTA2", 0.0),
        _card("LONPOLE", 180.0),
        _card("LATPOLE", 0.0),
        # Alternate WCS (A)
        _card("WCSAXESA", 2),
        _card("CTYPE1A", "RA---TAN"),
        _card("CRPIX1A", 8.0),
        _card("CRVAL1A", 83.822),
        _card("CDELT1A", -0.0005),
        _card("CD1_1A", -0.0005),
        _card("PV1_1A", 1.0),
        _card("EQUINOXA", 2000.0),
        _card("RADESYSA", "ICRS"),
        # SIP & TPV distortion (self-contained in the header)
        _card("A_ORDER", 2),
        _card("A_0_2", 1.0e-6),
        _card("B_ORDER", 2),
        _card("B_2_0", -1.0e-6),
        _card("AP_ORDER", 2),
        _card("AP_0_2", -1.0e-6),
        _card("BP_ORDER", 2),
        _card("BP_2_0", 1.0e-6),
        _card("PV1_1", 1.0),
        _card("PV2_1", 1.0),
        _card("PV1_4", 1.0e-5),
        # Pixel scale / plate solve
        _card("PIXSCALE", 1.8),
        _card("PLTSOLVD", True),
        _card("XPIXSZ", 3.76),
        _card("YPIXSZ", 3.76),
    ]
    layout_cards = [_card("ROWORDER", "BOTTOM-UP")]

    src = _make_raw_fits(
        tmp_path / "astro_private.fits",
        stored_grad,
        bitpix=-32,
        extra_cards=layout_cards + private_cards + safe_obs_cards + wcs_cards,
    )
    src_loaded = read_fits(src)
    assert src_loaded.header.row_order == "BOTTOM-UP"
    assert np.allclose(src_loaded.data[0], stored_grad[-1], atol=1e-6)

    private_keys = _card_keywords(tuple(private_cards))
    safe_obs_keys = _card_keywords(tuple(safe_obs_cards))
    wcs_keys = _card_keywords(tuple(wcs_cards))
    private_tokens = (
        "SITELAT",
        "SITELONG",
        "SITEELEV",
        "OBSGEO",
        "Backyard Basel",
        "CAMSN",
        "SN-123456",
        "SER-99999",
        "DET-88888",
        "Private Name",
        "Private Author",
        "alice-laptop",
        "/Users/alice",
        "Private Observatory",
        "Private free-text",
        "Private backyard",
        "Uncontrolled blank",
        "Synthetic Observer",
    )

    # 1. preserve_metadata=False, unchanged geometry (1x)
    out_strip = tmp_path / "out_no_meta_1x.fits"
    emitted_strip = _run_job(tmp_path, src, out_strip, "fits", scale=1, preserve_metadata=False)
    done_strip = next(m for m in emitted_strip if isinstance(m, JobCompleted))
    res_strip = read_fits(out_strip)
    keys_strip = _card_keywords(res_strip.header.cards)
    text_strip = b"".join(res_strip.header.cards).decode("ascii")
    assert res_strip.header.row_order == "BOTTOM-UP"
    assert np.allclose(res_strip.data, src_loaded.data, atol=1e-5)
    assert keys_strip.isdisjoint(private_keys)
    assert keys_strip.isdisjoint(safe_obs_keys)
    assert keys_strip.isdisjoint(wcs_keys)
    for token in private_tokens:
        assert token not in text_strip
    assert "WCS" not in (done_strip.notes or "")

    # 2. preserve_metadata=True, unchanged geometry (1x)
    out_keep = tmp_path / "out_meta_1x.fits"
    emitted_keep = _run_job(tmp_path, src, out_keep, "fits", scale=1, preserve_metadata=True)
    done_keep = next(m for m in emitted_keep if isinstance(m, JobCompleted))
    res_keep = read_fits(out_keep)
    keys_keep = _card_keywords(res_keep.header.cards)
    text_keep = b"".join(res_keep.header.cards).decode("ascii")
    assert res_keep.header.row_order == "BOTTOM-UP"
    assert np.allclose(res_keep.data, src_loaded.data, atol=1e-5)
    assert keys_keep.isdisjoint(private_keys)
    for token in private_tokens:
        assert token not in text_keep
    assert safe_obs_keys.issubset(keys_keep)
    assert wcs_keys.issubset(keys_keep)
    assert _card("EXPTIME", 180.0) in res_keep.header.cards
    assert _card("OBJECT", "M42 / Orion's nebula") in res_keep.header.cards
    assert _card("CRVAL1", 83.822) in res_keep.header.cards
    assert "WCS" not in (done_keep.notes or "")

    # 3. preserve_metadata=True, resized geometry (2x upscale)
    out_up = tmp_path / "out_meta_2x.fits"
    emitted_up = _run_job(tmp_path, src, out_up, "fits", scale=2, preserve_metadata=True)
    done_up = next(m for m in emitted_up if isinstance(m, JobCompleted))
    res_up = read_fits(out_up)
    keys_up = _card_keywords(res_up.header.cards)
    text_up = b"".join(res_up.header.cards).decode("ascii")
    assert (res_up.header.width, res_up.header.height) == (width * 2, height * 2)
    assert res_up.header.row_order == "BOTTOM-UP"
    # Top row in logical orientation must stay the bright row (stored_grad[-1]) after 2x upscale.
    assert float(res_up.data[0].mean()) > float(res_up.data[-1].mean()) + 0.5
    assert keys_up.isdisjoint(private_keys)
    for token in private_tokens:
        assert token not in text_up
    assert safe_obs_keys.issubset(keys_up)
    assert keys_up.isdisjoint(wcs_keys), f"Stale WCS cards retained: {keys_up & wcs_keys}"
    assert done_up.notes and "WCS" in done_up.notes

    # 4. preserve_metadata=False, resized geometry (2x upscale)
    out_up_strip = tmp_path / "out_no_meta_2x.fits"
    emitted_up_strip = _run_job(
        tmp_path, src, out_up_strip, "fits", scale=2, preserve_metadata=False
    )
    done_up_strip = next(m for m in emitted_up_strip if isinstance(m, JobCompleted))
    res_up_strip = read_fits(out_up_strip)
    keys_up_strip = _card_keywords(res_up_strip.header.cards)
    assert res_up_strip.header.row_order == "BOTTOM-UP"
    assert float(res_up_strip.data[0].mean()) > float(res_up_strip.data[-1].mean()) + 0.5
    assert keys_up_strip.isdisjoint(private_keys | safe_obs_keys | wcs_keys)
    assert "WCS" not in (done_up_strip.notes or "")

    # 5. Direct ImageManager.save with fits_source and fits_header=None, preserve_metadata=False
    out_reconstructed = tmp_path / "out_reconstructed_no_meta.fits"
    manager = ImageManager()
    writer_arr = np.repeat(src_loaded.data[None, ...], 3, axis=0)
    manager.save(
        writer_arr,
        str(out_reconstructed),
        format="fits",
        preserve_metadata=False,
        scale=1,
        fits_source=str(src),
        fits_header=None,
    )
    res_recon = read_fits(out_reconstructed)
    keys_recon = _card_keywords(res_recon.header.cards)
    assert res_recon.header.row_order == "BOTTOM-UP"
    assert np.allclose(res_recon.data, src_loaded.data, atol=1e-5)
    assert keys_recon.isdisjoint(private_keys | safe_obs_keys | wcs_keys)


@pytest.mark.parametrize(
    ("scale", "preserve_metadata"), [(1, True), (1, False), (2, True), (2, False)]
)
def test_fits_lookup_wcs_is_omitted(tmp_path, scale, preserve_metadata):
    from localsr.core.fits_io import read_fits

    arr = _linear_starfield(16, 20)
    wcs_cards = [
        _card("CTYPE1", "RA---TAN"),
        _card("CTYPE2", "DEC--TAN"),
        _card("CRPIX1", 10.0),
        _card("CRPIX2", 8.0),
        _card("CRVAL1", 83.822),
        _card("CRVAL2", -5.391),
        _card("CDELT1", -0.001),
        _card("CDELT2", 0.001),
    ]
    for axis in (1, 2):
        wcs_cards.extend(
            [
                _card(f"CPDIS{axis}", "LOOKUP"),
                _card(f"DP{axis}", f"EXTVER: {axis}"),
                _card(f"DP{axis}", "NAXES: 2"),
                _card(f"DP{axis}", "AXIS.1: 1"),
                _card(f"DP{axis}", "AXIS.2: 2"),
            ]
        )
    src = _make_raw_fits(
        tmp_path / "lookup.fits",
        arr,
        bitpix=-32,
        extra_cards=[_card("EXTEND", True), _card("EXPTIME", 120)] + wcs_cards,
    )
    # Paper IV distortion arrays referenced by CPDIS1 and CPDIS2.
    with src.open("ab") as handle:
        for axis in (1, 2):
            handle.write(
                _pad_header(
                    [
                        _card("XTENSION", "IMAGE"),
                        _card("BITPIX", -32),
                        _card("NAXIS", 2),
                        _card("NAXIS1", 2),
                        _card("NAXIS2", 2),
                        _card("PCOUNT", 0),
                        _card("GCOUNT", 1),
                        _card("EXTNAME", "WCSDVARR"),
                        _card("EXTVER", axis),
                        _card("CRPIX1", 1.0),
                        _card("CRPIX2", 1.0),
                        _card("CRVAL1", 1.0),
                        _card("CRVAL2", 1.0),
                        _card("CDELT1", 19.0),
                        _card("CDELT2", 15.0),
                    ]
                )
            )
            handle.write(_pad_data(np.full((2, 2), 0.1 * axis, dtype=">f4").tobytes()))

    out = tmp_path / "lookup_out.fits"
    emitted = _run_job(tmp_path, src, out, "fits", scale=scale, preserve_metadata=preserve_metadata)
    done = next(m for m in emitted if isinstance(m, JobCompleted))
    result = read_fits(out)
    assert np.allclose(result.data, arr.repeat(scale, axis=0).repeat(scale, axis=1), atol=1e-5)
    assert (_card("EXPTIME", 120) in result.header.cards) == preserve_metadata
    assert _card_keywords(result.header.cards).isdisjoint(_card_keywords(tuple(wcs_cards)))
    if not preserve_metadata:
        assert "WCS" not in (done.notes or "")
    elif scale == 1:
        assert (
            "FITS WCS coordinates were omitted because distortion lookup tables cannot be saved."
            in (done.notes or "")
        )
    else:
        assert "FITS WCS coordinates were omitted because the image size changed." in (
            done.notes or ""
        )


@pytest.mark.parametrize(
    ("pointer", "value"),
    [
        ("CPDIS1", "LOOKUP"),
        ("CPDIS1A", "Lookup"),
        ("CQDIS2", "LOOKUP"),
        ("D2IMDIS1", "LOOKUP"),
        ("D2IM1", "EXTVER: 1"),
        ("D2IMEXT", "D2IMARR"),
        ("D2IMVER", 1),
    ],
)
def test_write_fits_drops_lookup_wcs(tmp_path, pointer, value):
    from localsr.core.fits_io import read_fits, write_fits

    arr = _linear_starfield(16, 20)
    out = tmp_path / "direct.fits"
    write_fits(
        out,
        arr,
        header_cards=[_card(pointer, value), _card("CRPIX1", 10), _card("EXPTIME", 120)],
    )
    result = read_fits(out)
    assert _card_keywords(result.header.cards).isdisjoint({pointer, "CRPIX1"})
    assert _card("EXPTIME", 120) in result.header.cards


def test_fits_target_size_resize_strips_wcs_and_omits_note_without_wcs(tmp_path):
    from localsr.core.fits_io import read_fits, write_fits

    arr = _linear_starfield(16, 20, channels=None)
    # 1. Source with WCS resized via target_size -> WCS stripped, WCS note + resize note emitted
    src_wcs = _make_raw_fits(
        tmp_path / "wcs_target.fits",
        arr,
        bitpix=-32,
        extra_cards=[
            _card("OBJECT", "NGC7000"),
            _card("EXPTIME", 120.0),
            _card("CRPIX1", 10.0),
            _card("CDELT1", -0.001),
            _card("SITELAT", 47.0),
        ],
    )
    out_wcs = tmp_path / "wcs_target_out.fits"
    emitted_wcs = _run_job(
        tmp_path,
        src_wcs,
        out_wcs,
        "fits",
        scale=2,
        target_size={"max_width": 30},
        preserve_metadata=True,
    )
    done_wcs = next(m for m in emitted_wcs if isinstance(m, JobCompleted))
    res_wcs = read_fits(out_wcs)
    keys_wcs = _card_keywords(res_wcs.header.cards)
    assert (res_wcs.header.width, res_wcs.header.height) == (30, 24)
    assert "OBJECT" in keys_wcs and "EXPTIME" in keys_wcs
    assert "CRPIX1" not in keys_wcs and "CDELT1" not in keys_wcs and "SITELAT" not in keys_wcs
    assert (
        done_wcs.notes
        and "WCS" in done_wcs.notes
        and "30 \N{MULTIPLICATION SIGN} 24" in done_wcs.notes
    )

    # 2. Resized source WITHOUT WCS -> no spurious WCS note
    src_plain = _make_raw_fits(
        tmp_path / "plain_target.fits",
        arr,
        bitpix=-32,
        extra_cards=[_card("OBJECT", "M51"), _card("EXPTIME", 60.0)],
    )
    out_plain = tmp_path / "plain_target_out.fits"
    emitted_plain = _run_job(
        tmp_path, src_plain, out_plain, "fits", scale=2, preserve_metadata=True
    )
    done_plain = next(m for m in emitted_plain if isinstance(m, JobCompleted))
    res_plain = read_fits(out_plain)
    keys_plain = _card_keywords(res_plain.header.cards)
    assert "OBJECT" in keys_plain and "EXPTIME" in keys_plain
    assert "WCS" not in (done_plain.notes or "")

    # 3. Direct write_fits enforces privacy filtering, preserve_metadata=False, and ROWORDER
    direct_out = tmp_path / "direct_no_meta.fits"
    write_fits(
        direct_out,
        arr,
        header_cards=[
            _card("SITELAT", 47.0),
            _card("CAMSN", "ABC123"),
            _card("EXPTIME", 60.0),
            _card("ROWORDER", "BOTTOM-UP", "private comment"),
        ],
        mono=True,
        row_order="BOTTOM-UP",
        preserve_metadata=False,
    )
    direct_res = read_fits(direct_out)
    direct_keys = _card_keywords(direct_res.header.cards)
    direct_text = b"".join(direct_res.header.cards).decode("ascii")
    assert direct_res.header.row_order == "BOTTOM-UP"
    assert np.allclose(direct_res.data, arr, atol=1e-6)
    assert (
        "SITELAT" not in direct_keys and "CAMSN" not in direct_keys and "EXPTIME" not in direct_keys
    )
    assert "private comment" not in direct_text


def _read_raw_fits_f32(path: Path) -> np.ndarray:
    """Decode raw BITPIX=-32 FITS physical pixel values without re-normalizing."""
    from localsr.core.fits_io import read_fits_header

    raw_bytes = path.read_bytes()
    header = read_fits_header(raw_bytes, name=path.name)
    assert header.bitpix == -32
    payload = np.frombuffer(
        raw_bytes[header.data_offset : header.data_offset + header.data_bytes], dtype=">f4"
    )
    if header.mono:
        arr = payload.reshape((header.height, header.width))
    else:
        arr = payload.reshape((3, header.height, header.width)).transpose(1, 2, 0)
    if header.row_order == "BOTTOM-UP":
        arr = arr[::-1]
    return np.ascontiguousarray(arr, dtype=np.float32)


def test_fits_float_normalization_and_restoration_preserves_near_unit_and_constant_samples(
    tmp_path,
):
    from localsr.core.fits_io import read_fits

    # 1. Near-unit mixed negative and above-one samples (BITPIX=-32 mono, RGB, and BITPIX=-64)
    near_unit = np.tile(np.array([-0.02, 0.1, 1.03], dtype=np.float32), (8, 4))
    for label, arr, bitpix in [
        ("mono_f32", near_unit, -32),
        ("rgb_f32", np.repeat(near_unit[..., None], 3, axis=-1), -32),
        ("mono_f64", near_unit.astype(np.float64), -64),
    ]:
        src = _make_raw_fits(tmp_path / f"{label}.fits", arr, bitpix=bitpix)
        loaded = read_fits(src)
        assert float(loaded.data.min()) >= 0.0 and float(loaded.data.max()) <= 1.0
        restored_direct = loaded.data * np.float32(loaded.value_scale) + np.float32(
            loaded.value_offset
        )
        assert np.allclose(restored_direct, arr.astype(np.float32), atol=1e-5), label

        out = tmp_path / f"{label}_out.fits"
        emitted = _run_job(tmp_path, src, out, "fits", scale=1, preserve_metadata=True)
        assert any(isinstance(m, JobCompleted) for m in emitted), emitted
        assert np.allclose(_read_raw_fits_f32(out), arr.astype(np.float32), atol=1e-5), label

    # 2. Negative-only and positive-overshoot near-unit samples stay bright and reversible
    neg_only = np.tile(np.array([-0.04, -0.02, -0.005], dtype=np.float32), (8, 4))
    src_neg = _make_raw_fits(tmp_path / "neg_only.fits", neg_only, bitpix=-32)
    out_neg = tmp_path / "neg_only_out.fits"
    emitted_neg = _run_job(tmp_path, src_neg, out_neg, "fits", scale=1, preserve_metadata=False)
    assert any(isinstance(m, JobCompleted) for m in emitted_neg), emitted_neg
    assert np.allclose(_read_raw_fits_f32(out_neg), neg_only, atol=1e-5)

    above_one = np.tile(np.array([0.2, 0.5, 1.03], dtype=np.float32), (8, 4))
    src_above = _make_raw_fits(tmp_path / "above_one.fits", above_one, bitpix=-32)
    loaded_above = read_fits(src_above)
    # Must stay near unit brightness for models/previews rather than dividing by 65535.
    assert float(np.median(loaded_above.data)) > 0.4
    out_above = tmp_path / "above_one_out.fits"
    emitted_above = _run_job(tmp_path, src_above, out_above, "fits", scale=1)
    assert any(isinstance(m, JobCompleted) for m in emitted_above), emitted_above
    assert np.allclose(_read_raw_fits_f32(out_above), above_one, atol=1e-5)

    # 3. Constant-valued float images across all regimes round-trip without clipping
    for idx, value in enumerate([0.0, 0.5, 1.0, -0.02, 1.03, 1000.0, -5.0, 100000.0]):
        const_arr = np.full((8, 12), value, dtype=np.float32)
        src_c = _make_raw_fits(tmp_path / f"const_{idx}.fits", const_arr, bitpix=-32)
        loaded_c = read_fits(src_c)
        assert np.isfinite(loaded_c.data).all()
        assert float(loaded_c.data.min()) >= 0.0 and float(loaded_c.data.max()) <= 1.0
        restored_c = loaded_c.data * np.float32(loaded_c.value_scale) + np.float32(
            loaded_c.value_offset
        )
        assert np.allclose(restored_c, const_arr, rtol=1e-5, atol=1e-5), value

        out_c = tmp_path / f"const_{idx}_out.fits"
        emitted_c = _run_job(tmp_path, src_c, out_c, "fits", scale=1)
        assert any(isinstance(m, JobCompleted) for m in emitted_c), emitted_c
        assert np.allclose(_read_raw_fits_f32(out_c), const_arr, rtol=1e-5, atol=1e-5), value

    # 4. Ordinary unit-range and 16-bit integer-scale float inputs keep established scaling
    unit_arr = np.tile(np.array([0.0, 0.25, 1.0], dtype=np.float32), (8, 4))
    loaded_unit = read_fits(_make_raw_fits(tmp_path / "unit.fits", unit_arr, bitpix=-32))
    assert (loaded_unit.value_offset, loaded_unit.value_scale) == (0.0, 1.0)
    assert np.allclose(loaded_unit.data, unit_arr, atol=1e-6)

    adu_arr = np.tile(np.array([0.0, 1000.0, 65535.0], dtype=np.float32), (8, 4))
    src_adu = _make_raw_fits(tmp_path / "adu.fits", adu_arr, bitpix=-32)
    loaded_adu = read_fits(src_adu)
    assert (loaded_adu.value_offset, loaded_adu.value_scale) == (0.0, 65535.0)
    out_adu = tmp_path / "adu_out.fits"
    emitted_adu = _run_job(tmp_path, src_adu, out_adu, "fits", scale=1)
    assert any(isinstance(m, JobCompleted) for m in emitted_adu), emitted_adu
    assert np.allclose(_read_raw_fits_f32(out_adu), adu_arr, atol=1e-2)


def _read_fits_physical(path: Path) -> np.ndarray:
    """Decode physical pixel values through the project's FITS reader."""
    from localsr.core.fits_io import read_fits

    img = read_fits(path)
    return (img.data.astype(np.float64) * img.value_scale + img.value_offset).astype(np.float32)


def test_fits_integer_sources_preserve_physical_values(tmp_path):
    from localsr.core.fits_io import read_fits

    cards = [
        _card("OBJECT", "M31"),
        _card("TELESCOP", "Askar 103APO"),
        _card("BUNIT", "ADU"),
    ]

    # 1. BITPIX 16 with BZERO 32768 (unsigned 16-bit camera ADU values 1000 and 60000)
    adu_mono = np.full((16, 20), 1000, dtype=np.uint16)
    adu_mono[5, 5] = 60000
    raw_i16 = (adu_mono.astype(np.int32) - 32768).astype(np.int16)
    src_u16 = _make_raw_fits(
        tmp_path / "adu16.fits", raw_i16, bitpix=16, bzero=32768.0, bscale=1.0, extra_cards=cards
    )
    out_u16 = tmp_path / "adu16_out.fits"
    emitted = _run_job(tmp_path, src_u16, out_u16, "fits", scale=1)
    assert any(isinstance(m, JobCompleted) for m in emitted), emitted
    raw_out = _read_raw_fits_f32(out_u16)
    phys_out = _read_fits_physical(out_u16)
    assert np.isclose(float(raw_out[0, 0]), 1000.0, atol=1.0)
    assert np.isclose(float(raw_out[5, 5]), 60000.0, atol=1.0)
    assert np.allclose(raw_out, adu_mono.astype(np.float32), atol=1.0)
    assert np.allclose(phys_out, adu_mono.astype(np.float32), atol=1.0)
    hdr_out = read_fits(out_u16).header
    assert hdr_out.bscale == 1.0 and hdr_out.bzero == 0.0
    hdr_text = b"".join(hdr_out.cards).decode("ascii")
    assert "M31" in hdr_text and "Askar 103APO" in hdr_text and "ADU" in hdr_text

    # 2x upscale of BITPIX 16 BZERO 32768 preserves ADU values too
    out_u16_2x = tmp_path / "adu16_out_2x.fits"
    emitted_2x = _run_job(tmp_path, src_u16, out_u16_2x, "fits", scale=2)
    assert any(isinstance(m, JobCompleted) for m in emitted_2x), emitted_2x
    raw_out_2x = _read_raw_fits_f32(out_u16_2x)
    assert np.isclose(float(raw_out_2x[0, 0]), 1000.0, atol=1.0)
    assert np.isclose(float(raw_out_2x[10, 10]), 60000.0, atol=1.0)

    # RGB BITPIX 16 with BZERO 32768
    adu_rgb = np.full((12, 16, 3), 1000, dtype=np.uint16)
    adu_rgb[3, 4] = (60000, 30000, 15000)
    src_rgb_u16 = _make_raw_fits(
        tmp_path / "adu16_rgb.fits",
        (adu_rgb.astype(np.int32) - 32768).astype(np.int16),
        bitpix=16,
        bzero=32768.0,
        bscale=1.0,
        extra_cards=cards,
    )
    out_rgb_u16 = tmp_path / "adu16_rgb_out.fits"
    emitted_rgb = _run_job(tmp_path, src_rgb_u16, out_rgb_u16, "fits", scale=1)
    assert any(isinstance(m, JobCompleted) for m in emitted_rgb), emitted_rgb
    assert np.allclose(_read_raw_fits_f32(out_rgb_u16), adu_rgb.astype(np.float32), atol=1.0)
    assert np.allclose(_read_fits_physical(out_rgb_u16), adu_rgb.astype(np.float32), atol=1.0)

    # 2. Signed BITPIX 16 (negative & positive) and custom BSCALE/BZERO
    signed_i16 = np.full((12, 16), -5000, dtype=np.int16)
    signed_i16[2, 3] = 0
    signed_i16[4, 5] = 12000
    src_signed = _make_raw_fits(tmp_path / "signed16.fits", signed_i16, bitpix=16)
    out_signed = tmp_path / "signed16_out.fits"
    emitted_signed = _run_job(tmp_path, src_signed, out_signed, "fits", scale=1)
    assert any(isinstance(m, JobCompleted) for m in emitted_signed), emitted_signed
    assert np.allclose(_read_raw_fits_f32(out_signed), signed_i16.astype(np.float32), atol=1.0)
    assert np.allclose(_read_fits_physical(out_signed), signed_i16.astype(np.float32), atol=1.0)

    scaled_raw = np.full((12, 16), 2000, dtype=np.int16)
    scaled_raw[3, 3] = 20000
    src_bscale = _make_raw_fits(
        tmp_path / "bscale16.fits", scaled_raw, bitpix=16, bscale=0.5, bzero=100.0
    )
    out_bscale = tmp_path / "bscale16_out.fits"
    emitted_bscale = _run_job(tmp_path, src_bscale, out_bscale, "fits", scale=1)
    assert any(isinstance(m, JobCompleted) for m in emitted_bscale), emitted_bscale
    expected_bscale = scaled_raw.astype(np.float32) * 0.5 + 100.0
    assert np.allclose(_read_raw_fits_f32(out_bscale), expected_bscale, atol=1.0)
    assert np.allclose(_read_fits_physical(out_bscale), expected_bscale, atol=1.0)

    # 3. 8-bit BITPIX source keeps 0..255 physical values
    arr8 = np.full((12, 16), 100, dtype=np.uint8)
    arr8[0, 0] = 0
    arr8[4, 4] = 255
    src_u8 = _make_raw_fits(tmp_path / "img8.fits", arr8, bitpix=8)
    out_u8 = tmp_path / "img8_out.fits"
    emitted_u8 = _run_job(tmp_path, src_u8, out_u8, "fits", scale=1)
    assert any(isinstance(m, JobCompleted) for m in emitted_u8), emitted_u8
    raw_out8 = _read_raw_fits_f32(out_u8)
    phys_out8 = _read_fits_physical(out_u8)
    assert np.allclose(raw_out8, arr8.astype(np.float32), atol=0.5)
    assert np.allclose(phys_out8, arr8.astype(np.float32), atol=0.5)

    # 4. Float sources keep today's behaviour (unit [0, 1] and physical ADU float32)
    f32_unit = np.full((12, 16), 0.25, dtype=np.float32)
    f32_unit[2, 2] = 0.75
    src_f32_unit = _make_raw_fits(tmp_path / "f32_unit.fits", f32_unit, bitpix=-32)
    out_f32_unit = tmp_path / "f32_unit_out.fits"
    emitted_f32 = _run_job(tmp_path, src_f32_unit, out_f32_unit, "fits", scale=1)
    assert any(isinstance(m, JobCompleted) for m in emitted_f32), emitted_f32
    assert np.allclose(_read_raw_fits_f32(out_f32_unit), f32_unit, atol=1e-4)

    f64_adu = np.full((12, 16), 1000.0, dtype=np.float64)
    f64_adu[5, 5] = 60000.0
    src_f64 = _make_raw_fits(tmp_path / "f64_adu.fits", f64_adu, bitpix=-64)
    out_f64 = tmp_path / "f64_adu_out.fits"
    emitted_f64 = _run_job(tmp_path, src_f64, out_f64, "fits", scale=1)
    assert any(isinstance(m, JobCompleted) for m in emitted_f64), emitted_f64
    assert np.allclose(_read_raw_fits_f32(out_f64), f64_adu.astype(np.float32), atol=1.0)


@pytest.mark.parametrize("bitpix,dtype", [(-32, np.float32), (-64, np.float64)])
def test_fits_nonfinite_pixels_keep_finite_range_and_map_pos_inf_white_nan_neg_inf_black(
    tmp_path, bitpix, dtype
):
    from localsr.core.fits_io import read_fits

    arr = np.full((8, 8), 60_000.0, dtype=dtype)
    arr[0, 0] = dtype(10_000.0)
    arr[0, 1] = dtype(110_000.0)
    arr[1, 0] = dtype(np.nan)
    arr[1, 1] = dtype(np.inf)
    arr[1, 2] = dtype(-np.inf)
    fits_path = _make_raw_fits(tmp_path / f"nonfinite_{abs(bitpix)}.fits", arr, bitpix=bitpix)

    loaded = read_fits(fits_path)
    assert loaded.value_offset == pytest.approx(10_000.0)
    assert loaded.value_scale == pytest.approx(100_000.0)
    assert float(loaded.data[0, 0]) == pytest.approx(0.0)
    assert float(loaded.data[0, 1]) == pytest.approx(1.0)
    assert float(loaded.data[0, 2]) == pytest.approx(0.5)
    assert float(loaded.data[1, 0]) == pytest.approx(0.0)
    assert float(loaded.data[1, 1]) == pytest.approx(1.0)
    assert float(loaded.data[1, 2]) == pytest.approx(0.0)


def test_fits_header_comment_stripping_removes_post_quote_notes_and_non_string_slashes():
    from localsr.core.fits_io import _without_card_comment, filter_fits_header_cards

    post_quote_no_slash = (b"OBJECT  = 'M42 / Orion''s' Private backyard note by Alice").ljust(
        80, b" "
    )
    post_quote_with_apostrophe = (
        b"TELESCOP= 'Askar   ' Alice's backyard / private location"
    ).ljust(80, b" ")
    non_string_with_quote_before_slash = (
        b"EXPTIME =                180.0 / Alice's private exposure log"
    ).ljust(80, b" ")
    non_string_stray_quote = (b"GAIN    =                  100 'stray / private note").ljust(
        80, b" "
    )

    kept, _ = filter_fits_header_cards(
        [
            post_quote_no_slash,
            post_quote_with_apostrophe,
            non_string_with_quote_before_slash,
            non_string_stray_quote,
        ],
        preserve_metadata=True,
    )
    assert len(kept) == 4
    joined = b"".join(kept)
    assert b"M42 / Orion''s" in kept[0]
    assert b"Alice" not in joined
    assert b"backyard" not in joined
    assert b"private" not in joined
    assert _without_card_comment(post_quote_no_slash) == (
        b"OBJECT  = 'M42 / Orion''s'".ljust(80, b" ")
    )
    assert _without_card_comment(post_quote_with_apostrophe) == (
        b"TELESCOP= 'Askar   '".ljust(80, b" ")
    )
