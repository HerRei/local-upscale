"""Clip-level NAFNet fallback on video: never mix denoised and untouched frames."""

from __future__ import annotations

import hashlib
import threading
from fractions import Fraction
from pathlib import Path

import av
import numpy as np
import pytest
import torch
from torch import nn

import localsr.core.video_pipeline as video_pipeline
from localsr.core.inference import InferenceEngine
from localsr.core.model_adapter import NormalizedModelInfo
from localsr.core.video_io import decode_timed_frames
from localsr.core.video_pipeline import VideoFixStage, VideoJobConfig, run_video_job

FRAME_WIDTH = 32
FRAME_HEIGHT = 24
FRAME_COUNT = 9


def _make_nine_frame_clip(path: Path) -> Path:
    """Create a 9-frame lossless clip where every 3rd frame (indices 2, 5, 8) is marked in blue."""
    with av.open(str(path), mode="w", format="matroska") as container:
        stream = container.add_stream("ffv1", rate=12)
        stream.width = FRAME_WIDTH
        stream.height = FRAME_HEIGHT
        stream.pix_fmt = "yuv420p"
        for idx in range(FRAME_COUNT):
            rgb = np.empty((FRAME_HEIGHT, FRAME_WIDTH, 3), dtype=np.uint8)
            rgb[:, :, 0] = 60 + idx * 12
            rgb[:, :, 1] = 110 + idx * 6
            # Every 3rd frame (2, 5, 8) has high blue (> 180) so the fake NAFNet rejects it
            # consistently across tile retries, while other frames stay well below 180.
            rgb[:, :, 2] = 210 if idx % 3 == 2 else 90
            frame = av.VideoFrame.from_ndarray(rgb, format="rgb24")
            frame.pts = idx
            frame.time_base = Fraction(1, 12)
            for pkt in stream.encode(frame):
                container.mux(pkt)
        for pkt in stream.encode():
            container.mux(pkt)
    return path


class _EveryThirdFrameUnstableNAFNet(nn.Module):
    """Fake NAFNet that triggers _nafnet_unstable on every 3rd frame (blue > 0.7)."""

    def __init__(self, delta: float = 0.08) -> None:
        super().__init__()
        self.delta = delta
        self.calls = 0

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        self.calls += 1
        if float(x[:, 2].mean()) > 0.7:
            # Exceeds [-0.25, 1.25] and max-diff > 0.5 in _nafnet_unstable.
            return x + 10.0
        return (x + self.delta).clamp(0.0, 1.0)


class _ConstantShiftModel(nn.Module):
    def __init__(self, delta: float, scale: int = 1) -> None:
        super().__init__()
        self.delta = delta
        self.scale = scale
        self.calls = 0

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        self.calls += 1
        if self.scale > 1:
            x = torch.nn.functional.interpolate(x, scale_factor=self.scale, mode="nearest")
        return (x + self.delta).clamp(0.0, 1.0)


class _ClippingDescriptor:
    """Matches Spandrel's ImageModelDescriptor so _launch_tile hooks .model before clamping."""

    def __init__(self, model: nn.Module) -> None:
        self.model = model

    def __call__(self, x: torch.Tensor) -> torch.Tensor:
        return self.model(x).clamp(0.0, 1.0)


def _model_info(architecture: str, filename: str, scale: int = 1) -> NormalizedModelInfo:
    return NormalizedModelInfo(
        architecture=architecture,
        scale=scale,
        in_channels=3,
        out_channels=3,
        tiling_supported=True,
        half_supported=False,
        size_requirements_min=1,
        size_requirements_mult=1,
        filename=filename,
        warnings=[],
    )


class _FakeAdapter:
    def __init__(self, models: dict[str, tuple[nn.Module, NormalizedModelInfo]]) -> None:
        self._models = models
        self.loaded: list[str] = []

    def inspect(self, path: str) -> NormalizedModelInfo:
        return self._models[path][1]

    def load(self, path: str, device, precision):
        self.loaded.append(path)
        module, info = self._models[path]
        module = module.to(device).to(precision)
        return _ClippingDescriptor(module), info

    def release(self) -> None:
        pass


def _render_reference(
    source: Path,
    out_path: Path,
    *,
    stage: VideoFixStage | None,
    adapter: _FakeAdapter,
    primary_path: str = "",
    primary_info: NormalizedModelInfo | None = None,
    output_scale: int = 1,
) -> list[np.ndarray]:
    engine = InferenceEngine(adapter)
    config = VideoJobConfig(
        video_path=str(source),
        model_path=primary_path,
        output_video_path=str(out_path),
        model_info=primary_info,
        device_str="cpu",
        precision_str="fp32",
        tile_size=64,
        halo=4,
        safe_memory=False,
        container="mkv",
        video_codec="ffv1",
        output_scale=output_scale,
        preprocess_stages=(stage,) if stage is not None else (),
    )
    run_video_job(config, engine, threading.Event())
    return [frame.rgb for frame in decode_timed_frames(str(out_path))]


def test_nafnet_rejection_on_every_third_frame_never_produces_mixed_frames_without_fallback(
    tmp_path: Path,
) -> None:
    """Without a fallback denoiser, rejecting NAFNet on every 3rd frame skips the whole clip."""
    source = _make_nine_frame_clip(tmp_path / "source.mkv")
    nafnet_info = _model_info("NAFNet", "NAFNet-SIDD-width64.pth")
    nafnet_model = _EveryThirdFrameUnstableNAFNet(delta=0.08)
    adapter = _FakeAdapter({"nafnet_sidd.pth": (nafnet_model, nafnet_info)})

    expected_input = _render_reference(
        source,
        tmp_path / "ref_input.mkv",
        stage=None,
        adapter=adapter,
    )
    assert len(expected_input) == FRAME_COUNT

    out_path = tmp_path / "out_skip.mkv"
    warnings: list[str] = []
    engine = InferenceEngine(adapter)
    config = VideoJobConfig(
        video_path=str(source),
        model_path="",
        output_video_path=str(out_path),
        model_info=None,
        device_str="cpu",
        precision_str="fp32",
        tile_size=64,
        halo=4,
        safe_memory=False,
        container="mkv",
        video_codec="ffv1",
        output_scale=1,
        preprocess_stages=(
            VideoFixStage(
                model_path="nafnet_sidd.pth",
                model_info=nafnet_info,
                model_id="nafnet_sidd_width64",
                halo=8,
                fix="noise",
                time_factor=1.0,
            ),
        ),
    )

    run_video_job(
        config,
        engine,
        threading.Event(),
        warning_callback=warnings.append,
    )

    actual = [frame.rgb for frame in decode_timed_frames(str(out_path))]
    assert len(actual) == FRAME_COUNT
    for index, (got, want) in enumerate(zip(actual, expected_input, strict=True)):
        assert np.array_equal(got, want), (
            f"Frame {index} differed from original input (mixed clip output): "
            f"mean_abs_diff={float(np.abs(got.astype(np.int16) - want.astype(np.int16)).mean()):.2f}"
        )
    assert len(warnings) == 1
    assert "skipped" in warnings[0].lower()
    notes = engine.take_notes()
    assert len(notes) == 1
    assert notes[0] == warnings[0]


def test_nafnet_rejection_on_every_third_frame_redoes_clip_with_scunet_fallback(
    tmp_path: Path,
) -> None:
    """When SCUNet fallback is allowed, every frame of the clip comes from SCUNet."""
    source = _make_nine_frame_clip(tmp_path / "source.mkv")
    nafnet_info = _model_info("NAFNet", "NAFNet-SIDD-width64.pth")
    scunet_info = _model_info("SCUNet", "scunet_color_real_psnr.pth")
    nafnet_model = _EveryThirdFrameUnstableNAFNet(delta=0.08)
    scunet_model = _ConstantShiftModel(delta=0.16)
    adapter = _FakeAdapter(
        {
            "nafnet_sidd.pth": (nafnet_model, nafnet_info),
            "scunet.pth": (scunet_model, scunet_info),
        }
    )
    scunet_stage = VideoFixStage(
        model_path="scunet.pth",
        model_info=scunet_info,
        model_id="scunet_color_real_psnr",
        halo=8,
        fix="noise",
        time_factor=1.0,
    )
    expected_scunet = _render_reference(
        source,
        tmp_path / "ref_scunet.mkv",
        stage=scunet_stage,
        adapter=adapter,
    )
    scunet_model.calls = 0

    out_path = tmp_path / "out_scunet.mkv"
    warnings: list[str] = []
    engine = InferenceEngine(adapter)
    config = VideoJobConfig(
        video_path=str(source),
        model_path="",
        output_video_path=str(out_path),
        model_info=None,
        device_str="cpu",
        precision_str="fp32",
        tile_size=64,
        halo=4,
        safe_memory=False,
        container="mkv",
        video_codec="ffv1",
        output_scale=1,
        preprocess_stages=(
            VideoFixStage(
                model_path="nafnet_sidd.pth",
                model_info=nafnet_info,
                model_id="nafnet_sidd_width64",
                halo=8,
                fix="noise",
                time_factor=1.0,
            ),
        ),
        noise_fallback=scunet_stage,
    )

    run_video_job(
        config,
        engine,
        threading.Event(),
        warning_callback=warnings.append,
    )

    actual = [frame.rgb for frame in decode_timed_frames(str(out_path))]
    assert len(actual) == FRAME_COUNT
    for index, (got, want) in enumerate(zip(actual, expected_scunet, strict=True)):
        assert np.array_equal(got, want), f"Frame {index} did not match SCUNet fallback output"
    # SCUNet ran on all 9 frames (whole clip from frame 0).
    assert scunet_model.calls == FRAME_COUNT
    assert len(warnings) == 1
    assert "scunet_color_real_psnr" in warnings[0]
    assert engine.take_notes() == warnings


@pytest.mark.parametrize("use_fallback", [True, False])
def test_nafnet_restart_rereads_source_stream_and_keeps_downstream_upscaler_uniform(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, use_fallback: bool
) -> None:
    """Redoing the clip re-reads from the source instead of buffering the whole clip."""
    source = _make_nine_frame_clip(tmp_path / "source.mkv")
    nafnet_info = _model_info("NAFNet", "NAFNet-SIDD-width64.pth")
    scunet_info = _model_info("SCUNet", "scunet_color_real_psnr.pth")
    upscale_info = _model_info("SPAN", "upscale2x.pth", scale=2)
    adapter = _FakeAdapter(
        {
            "nafnet_sidd.pth": (_EveryThirdFrameUnstableNAFNet(delta=0.08), nafnet_info),
            "scunet.pth": (_ConstantShiftModel(delta=0.16), scunet_info),
            "upscale2x.pth": (_ConstantShiftModel(delta=0.0, scale=2), upscale_info),
        }
    )
    scunet_stage = VideoFixStage(
        model_path="scunet.pth",
        model_info=scunet_info,
        model_id="scunet_color_real_psnr",
        halo=8,
        fix="noise",
        time_factor=1.0,
    )
    expected = _render_reference(
        source,
        tmp_path / f"ref_{use_fallback}.mkv",
        stage=scunet_stage if use_fallback else None,
        adapter=adapter,
        primary_path="upscale2x.pth",
        primary_info=upscale_info,
        output_scale=2,
    )

    real_decode = video_pipeline.decode_timed_frames
    decode_opens: list[int] = []

    def counting_decode(*args, **kwargs):
        pass_frames = 0
        decode_opens.append(0)
        slot = len(decode_opens) - 1
        for frame in real_decode(*args, **kwargs):
            pass_frames += 1
            decode_opens[slot] = pass_frames
            yield frame

    monkeypatch.setattr(video_pipeline, "decode_timed_frames", counting_decode)

    out_path = tmp_path / f"out_{use_fallback}.mkv"
    warnings: list[str] = []
    engine = InferenceEngine(adapter)
    config = VideoJobConfig(
        video_path=str(source),
        model_path="upscale2x.pth",
        output_video_path=str(out_path),
        model_info=upscale_info,
        device_str="cpu",
        precision_str="fp32",
        tile_size=64,
        halo=4,
        safe_memory=False,
        container="mkv",
        video_codec="ffv1",
        output_scale=2,
        preprocess_stages=(
            VideoFixStage(
                model_path="nafnet_sidd.pth",
                model_info=nafnet_info,
                model_id="nafnet_sidd_width64",
                halo=8,
                fix="noise",
                time_factor=1.0,
            ),
        ),
        noise_fallback=scunet_stage if use_fallback else None,
    )
    run_video_job(config, engine, threading.Event(), warning_callback=warnings.append)

    actual = [frame.rgb for frame in real_decode(str(out_path))]
    assert len(actual) == FRAME_COUNT
    for index, (got, want) in enumerate(zip(actual, expected, strict=True)):
        assert np.array_equal(got, want), f"Frame {index} differed after restart"
    # Pass 1 stopped early and closed; pass 2 re-read all 9 frames from the source.
    assert len(decode_opens) == 2
    assert decode_opens[1] == FRAME_COUNT
    assert len(warnings) == 1


@pytest.mark.parametrize("use_fallback", [True, False])
def test_nafnet_primary_restore_rejection_uses_scunet_or_skips_whole_clip(
    tmp_path: Path, use_fallback: bool
) -> None:
    """1x Restore Noise jobs where NAFNet SIDD is primary also never mix frames."""
    source = _make_nine_frame_clip(tmp_path / "source.mkv")
    nafnet_info = _model_info("NAFNet", "NAFNet-SIDD-width64.pth")
    scunet_info = _model_info("SCUNet", "scunet_color_real_psnr.pth")
    adapter = _FakeAdapter(
        {
            "nafnet_sidd.pth": (_EveryThirdFrameUnstableNAFNet(delta=0.08), nafnet_info),
            "scunet.pth": (_ConstantShiftModel(delta=0.16), scunet_info),
        }
    )
    scunet_stage = VideoFixStage(
        model_path="scunet.pth",
        model_info=scunet_info,
        model_id="scunet_color_real_psnr",
        halo=8,
        fix="noise",
        time_factor=1.0,
    )
    expected = _render_reference(
        source,
        tmp_path / f"ref_primary_{use_fallback}.mkv",
        stage=None,
        adapter=adapter,
        primary_path="scunet.pth" if use_fallback else "",
        primary_info=scunet_info if use_fallback else None,
        output_scale=1,
    )

    out_path = tmp_path / f"out_primary_{use_fallback}.mkv"
    warnings: list[str] = []
    engine = InferenceEngine(adapter)
    config = VideoJobConfig(
        video_path=str(source),
        model_path="nafnet_sidd.pth",
        output_video_path=str(out_path),
        model_info=nafnet_info,
        device_str="cpu",
        precision_str="fp32",
        tile_size=64,
        halo=4,
        safe_memory=False,
        container="mkv",
        video_codec="ffv1",
        output_scale=1,
        primary_model_id="nafnet_sidd_width64",
        primary_fix="noise",
        noise_fallback=scunet_stage if use_fallback else None,
    )
    run_video_job(config, engine, threading.Event(), warning_callback=warnings.append)

    actual = [frame.rgb for frame in decode_timed_frames(str(out_path))]
    assert len(actual) == FRAME_COUNT
    for index, (got, want) in enumerate(zip(actual, expected, strict=True)):
        assert np.array_equal(got, want), f"Frame {index} differed on primary NAFNet clip"
    assert len(warnings) == 1
    assert engine.take_notes() == warnings


def test_nafnet_deblur_rejection_skips_whole_clip_without_using_scunet_denoiser(
    tmp_path: Path,
) -> None:
    """A rejected NAFNet blur stage must skip for the whole clip, never substitute a denoiser."""
    source = _make_nine_frame_clip(tmp_path / "source.mkv")
    nafnet_info = _model_info("NAFNet", "NAFNet-GoPro-width64.pth")
    scunet_info = _model_info("SCUNet", "scunet_color_real_psnr.pth")
    scunet_model = _ConstantShiftModel(delta=0.16)
    adapter = _FakeAdapter(
        {
            "nafnet_gopro.pth": (_EveryThirdFrameUnstableNAFNet(delta=0.08), nafnet_info),
            "scunet.pth": (scunet_model, scunet_info),
        }
    )
    expected_input = _render_reference(
        source,
        tmp_path / "ref_input.mkv",
        stage=None,
        adapter=adapter,
    )

    out_path = tmp_path / "out_blur_skip.mkv"
    warnings: list[str] = []
    engine = InferenceEngine(adapter)
    config = VideoJobConfig(
        video_path=str(source),
        model_path="",
        output_video_path=str(out_path),
        model_info=None,
        device_str="cpu",
        precision_str="fp32",
        tile_size=64,
        halo=4,
        safe_memory=False,
        container="mkv",
        video_codec="ffv1",
        output_scale=1,
        preprocess_stages=(
            VideoFixStage(
                model_path="nafnet_gopro.pth",
                model_info=nafnet_info,
                model_id="nafnet_gopro_deblur",
                halo=8,
                fix="blur",
                time_factor=1.0,
            ),
        ),
        noise_fallback=VideoFixStage(
            model_path="scunet.pth",
            model_info=scunet_info,
            model_id="scunet_color_real_psnr",
            halo=8,
            fix="noise",
            time_factor=1.0,
        ),
    )
    run_video_job(config, engine, threading.Event(), warning_callback=warnings.append)

    actual = [frame.rgb for frame in decode_timed_frames(str(out_path))]
    assert len(actual) == FRAME_COUNT
    for index, (got, want) in enumerate(zip(actual, expected_input, strict=True)):
        assert np.array_equal(got, want), f"Frame {index} differed from input on blur skip"
    assert scunet_model.calls == 0
    assert len(warnings) == 1
    assert "skipped" in warnings[0].lower()


def test_nafnet_fix_strength_is_preserved_on_scunet_fallback(tmp_path: Path) -> None:
    """Strength parameter on the NAFNet noise stage carries over to the SCUNet fallback."""
    source = _make_nine_frame_clip(tmp_path / "source.mkv")
    nafnet_info = _model_info("NAFNet", "NAFNet-SIDD-width64.pth")
    scunet_info = _model_info("SCUNet", "scunet_color_real_psnr.pth")
    adapter = _FakeAdapter(
        {
            "nafnet_sidd.pth": (_EveryThirdFrameUnstableNAFNet(delta=0.08), nafnet_info),
            "scunet.pth": (_ConstantShiftModel(delta=0.16), scunet_info),
        }
    )
    scunet_stage = VideoFixStage(
        model_path="scunet.pth",
        model_info=scunet_info,
        model_id="scunet_color_real_psnr",
        halo=8,
        fix="noise",
        time_factor=1.0,
        params={"strength": 0.5},
    )
    expected = _render_reference(
        source,
        tmp_path / "ref_strength.mkv",
        stage=scunet_stage,
        adapter=adapter,
    )

    out_path = tmp_path / "out_strength.mkv"
    engine = InferenceEngine(adapter)
    config = VideoJobConfig(
        video_path=str(source),
        model_path="",
        output_video_path=str(out_path),
        model_info=None,
        device_str="cpu",
        precision_str="fp32",
        tile_size=64,
        halo=4,
        safe_memory=False,
        container="mkv",
        video_codec="ffv1",
        output_scale=1,
        preprocess_stages=(
            VideoFixStage(
                model_path="nafnet_sidd.pth",
                model_info=nafnet_info,
                model_id="nafnet_sidd_width64",
                halo=8,
                fix="noise",
                time_factor=1.0,
                params={"strength": 0.5},
            ),
        ),
        noise_fallback=VideoFixStage(
            model_path="scunet.pth",
            model_info=scunet_info,
            model_id="scunet_color_real_psnr",
            halo=8,
            fix="noise",
            time_factor=1.0,
        ),
    )
    run_video_job(config, engine, threading.Event())

    actual = [frame.rgb for frame in decode_timed_frames(str(out_path))]
    assert len(actual) == FRAME_COUNT
    for index, (got, want) in enumerate(zip(actual, expected, strict=True)):
        assert np.array_equal(got, want), f"Frame {index} did not preserve strength on fallback"


@pytest.mark.parametrize("scunet_installed", [True, False])
def test_worker_server_video_job_uses_installed_scunet_or_skips_whole_clip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, scunet_installed: bool
) -> None:
    """WorkerServer wires installed SCUNet as fallback and skips whole clip when absent."""
    from dataclasses import replace

    import localsr.worker.server as worker_server
    from localsr.core.model_catalog import CATALOG_BY_ID, ModelStore
    from localsr.protocol.messages import LogMessage, VideoJobCompleted
    from localsr.worker.server import WorkerServer

    source = _make_nine_frame_clip(tmp_path / "source.mkv")
    models_dir = tmp_path / "models"
    models_dir.mkdir()
    nafnet_file = models_dir / "NAFNet-SIDD-width64.pth"
    nafnet_file.write_bytes(b"nafnet-sidd")
    scunet_bytes = b"scunet-weights"
    scunet_file = models_dir / "scunet_color_real_psnr.pth"
    if scunet_installed:
        scunet_file.write_bytes(scunet_bytes)

    real_scunet = CATALOG_BY_ID["scunet_color_real_psnr"]
    patched_scunet = replace(
        real_scunet,
        size_bytes=len(scunet_bytes),
        sha256=hashlib.sha256(scunet_bytes).hexdigest(),
    )
    patched_catalog = {**CATALOG_BY_ID, "scunet_color_real_psnr": patched_scunet}
    monkeypatch.setattr(worker_server, "CATALOG_BY_ID", patched_catalog)

    nafnet_info = _model_info("NAFNet", nafnet_file.name)
    scunet_info = _model_info("SCUNet", scunet_file.name)
    adapter = _FakeAdapter(
        {
            str(nafnet_file): (_EveryThirdFrameUnstableNAFNet(delta=0.08), nafnet_info),
            str(scunet_file): (_ConstantShiftModel(delta=0.16), scunet_info),
        }
    )
    expected = _render_reference(
        source,
        tmp_path / f"ref_worker_{scunet_installed}.mkv",
        stage=(
            VideoFixStage(
                model_path=str(scunet_file),
                model_info=scunet_info,
                model_id="scunet_color_real_psnr",
                halo=8,
                fix="noise",
                time_factor=1.0,
            )
            if scunet_installed
            else None
        ),
        adapter=adapter,
    )

    sent: list[object] = []
    monkeypatch.setattr(worker_server, "send_message", sent.append)
    server = WorkerServer()
    server.model_store = ModelStore(models_dir)
    server.model_adapter = adapter
    server.engine = InferenceEngine(adapter)

    out_path = tmp_path / f"worker_out_{scunet_installed}.mkv"
    server._run_video_job(
        "job-nafclip",
        {
            "job_id": "job-nafclip",
            "video_path": str(source),
            "model_path": "",
            "output_video_path": str(out_path),
            "container": "mkv",
            "video_codec": "ffv1",
            "device": "cpu",
            "precision": "fp32",
            "tile_size": 64,
            "halo": 4,
            "safe_memory": False,
            "output_scale": 1,
            "preview_enabled": False,
            "stages": [
                {
                    "kind": "restore",
                    "role": "fix",
                    "fix": "noise",
                    "model_id": "nafnet_sidd_width64",
                    "model_path": str(nafnet_file),
                }
            ],
        },
    )

    actual = [frame.rgb for frame in decode_timed_frames(str(out_path))]
    assert len(actual) == FRAME_COUNT
    for index, (got, want) in enumerate(zip(actual, expected, strict=True)):
        assert np.array_equal(got, want), f"Worker frame {index} mismatched"

    warning_logs = [m for m in sent if isinstance(m, LogMessage) and m.level == "warning"]
    completed = [m for m in sent if isinstance(m, VideoJobCompleted)]
    assert len(completed) == 1
    assert len(warning_logs) == 1
    assert completed[0].notes == warning_logs[0].message
    if scunet_installed:
        assert "scunet_color_real_psnr" in warning_logs[0].message
    else:
        assert "skipped" in warning_logs[0].message.lower()
