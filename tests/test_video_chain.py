"""Byte-identity, callback-trace, and dispatch tests for the video stream chain."""

from __future__ import annotations

import hashlib
import json
import platform
import sys
import threading
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace

import av
import numpy as np
import pytest
import torch
from test_frame_interpolation import RecordingSynthesizer

import localsr.core.video_pipeline as video_pipeline
from localsr.core.face_detection import FaceBox, FaceMask
from localsr.core.inference import InferenceEngine, UnstableRestorationError
from localsr.core.model_adapter import NormalizedModelInfo
from localsr.core.tiling import generate_tiles
from localsr.core.video_io import decode_timed_frames
from localsr.core.video_pipeline import VideoFixStage, VideoJobConfig, run_video_job

BASELINE_PATH = Path(__file__).parent / "fixtures" / "video_chain_baseline.json"


class _ReliefSynthesizer(RecordingSynthesizer):
    def __init__(self) -> None:
        super().__init__()
        self.memory_relief = None

    def synthesize(self, first, second, timesteps, cancel_event=None):
        if self.memory_relief is not None:
            self.memory_relief()
        return super().synthesize(first, second, timesteps, cancel_event)


def _hash_array(arr: np.ndarray | None) -> str | None:
    if arr is None:
        return None
    contiguous = np.ascontiguousarray(arr)
    digest = hashlib.sha256(contiguous.tobytes()).hexdigest()[:16]
    return f"{contiguous.dtype.name}:{contiguous.shape}:{digest}"


def _make_clip(
    path: Path,
    *,
    frames: int = 6,
    width: int = 32,
    height: int = 24,
    fps: int = 12,
    grayscale: bool = False,
    flicker: bool = False,
) -> Path:
    with av.open(str(path), mode="w", format="mp4") as container:
        stream = container.add_stream("libvpx-vp9", rate=fps)
        stream.width, stream.height, stream.pix_fmt = width, height, "yuv420p"
        stream.options = {"lossless": "1", "lag-in-frames": "0"}
        for idx in range(frames):
            rgb = np.empty((height, width, 3), dtype=np.uint8)
            if grayscale:
                base = 70 + idx * 15
                rgb[...] = base
                rgb[4:12, 6:18, :] = min(255, base + 40)
            else:
                rgb[:, :, 0] = 60 + idx * 20
                rgb[:, :, 1] = 200 - idx * 15
                rgb[:, :, 2] = 100 + idx * 10
                rgb[4:12, 6:18] = [220, 40 + idx * 20, 30]
            if flicker:
                gain = 1.0 + (0.08 if idx % 2 == 0 else -0.08)
                rgb = np.clip(rgb.astype(np.float32) * gain, 0, 255).round().astype(np.uint8)
            frame = av.VideoFrame.from_ndarray(rgb, format="rgb24")
            frame.pts = idx
            frame.time_base = Fraction(1, fps)
            for pkt in stream.encode(frame):
                container.mux(pkt)
        for pkt in stream.encode():
            container.mux(pkt)
    return path


def _make_hdr_clip(
    path: Path, *, frames: int = 4, width: int = 32, height: int = 24, fps: int = 12
) -> Path:
    with av.open(str(path), mode="w") as container:
        stream = container.add_stream("ffv1", rate=fps)
        stream.width, stream.height, stream.pix_fmt = width, height, "yuv420p10le"
        stream.codec_context.color_primaries = 9
        stream.codec_context.color_trc = 16
        stream.codec_context.colorspace = 9
        stream.codec_context.color_range = 1
        for idx in range(frames):
            rgb = np.full((height, width, 3), 0.2 + idx * 0.15, dtype=np.float32)
            rgb[4:12, 6:18, 0] = min(0.95, 0.4 + idx * 0.1)
            frame = av.VideoFrame.from_ndarray(rgb, format="gbrpf32le")
            frame = frame.reformat(
                format="yuv420p10le",
                src_colorspace="BT2020",
                dst_colorspace="BT2020",
                src_color_range=2,
                dst_color_range=1,
            )
            frame.color_primaries, frame.color_trc, frame.colorspace, frame.color_range = (
                9,
                16,
                9,
                1,
            )
            frame.pts, frame.time_base = idx, Fraction(1, fps)
            for pkt in stream.encode(frame):
                container.mux(pkt)
        for pkt in stream.encode():
            container.mux(pkt)
    return path


class _FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def perf_counter(self) -> float:
        self.now += 0.25
        return self.now


class _DeterministicTraceEngine:
    def __init__(self, clock: _FakeClock) -> None:
        self.clock = clock
        self.active = ""
        self.trace: list = []
        self.notes: list[str] = []

    def load_model(self, path, device_str, precision_str, model_info):
        self.active = path
        self.trace.append(
            [
                "engine.load_model",
                path,
                device_str,
                precision_str,
                int(getattr(model_info, "scale", 1)),
            ]
        )

    def switch_model(self, path):
        self.active = path
        self.trace.append(["engine.switch_model", path])

    def park_models(self):
        self.trace.append(["engine.park_models"])
        return True

    def release_model(self, path=None):
        self.trace.append(["engine.release_model", path])

    def add_note(self, note):
        self.notes.append(note)
        self.trace.append(["engine.add_note", note])

    def prepare_tiles(self, tile_size, halo, model_path, picture=None):
        self.trace.append(["engine.prepare_tiles", tile_size, halo, model_path])

    def after_tile(self, device, safe_memory):
        pass

    @property
    def _loaded_device(self):
        return torch.device("cpu")

    @property
    def _loaded_precision(self):
        return torch.float32

    @property
    def active_model(self):
        return self.active

    def _transform(
        self, model_path: str, tensor: torch.Tensor, scale: int, float_output: bool
    ) -> np.ndarray:
        if "unstable" in model_path:
            raise UnstableRestorationError("synthetic instability")
        t = tensor.float()
        if scale > 1:
            t = torch.nn.functional.interpolate(
                t.unsqueeze(0), scale_factor=scale, mode="nearest"
            ).squeeze(0)
        if "noise" in model_path:
            t = (t + 0.04).clamp(0.0, 1.0)
        elif "blur" in model_path:
            t = (t - 0.02).clamp(0.0, 1.0)
        elif "colour" in model_path:
            t = t.clone()
            t[0] = (t[0] + 0.25).clamp(0.0, 1.0)
            t[2] = (t[2] - 0.15).clamp(0.0, 1.0)
        elif "face" in model_path:
            t = (t * 0.9 + 0.08).clamp(0.0, 1.0)
        else:
            t = (t * 0.95 + 0.01).clamp(0.0, 1.0)
        if float_output:
            return t.cpu().numpy().astype(np.float32)
        return (t * 255.0).round().clamp(0, 255).to(torch.uint8).cpu().numpy()

    def run_tile(
        self,
        tile,
        img_tensor,
        model_info,
        device,
        precision,
        halo,
        active_model,
        float_output=False,
        tile_size=None,
    ):
        self.trace.append(
            [
                "engine.run_tile",
                self.active,
                tile.core_x,
                tile.core_y,
                tile.core_w,
                tile.core_h,
                float_output,
            ]
        )
        scale = int(getattr(model_info, "scale", 1))
        full = self._transform(self.active, img_tensor, scale, float_output)
        return full[:, tile.out_y : tile.out_y + tile.out_h, tile.out_x : tile.out_x + tile.out_w]

    def process_frame(
        self,
        img_tensor,
        model_info,
        tile_size,
        halo,
        cancel_event,
        progress_callback,
        safe_memory=True,
        tile_callback=None,
        whole_frame=True,
        float_output=False,
        expected_video_frames=None,
    ):
        self.trace.append(
            [
                "engine.process_frame",
                self.active,
                list(img_tensor.shape),
                tile_size,
                halo,
                whole_frame,
                float_output,
            ]
        )
        scale = int(getattr(model_info, "scale", 1))
        _, h, w = img_tensor.shape
        out = self._transform(self.active, img_tensor, scale, float_output)
        tiles = list(generate_tiles(w, h, tile_size, halo, scale))
        total_tiles = len(tiles)
        for i, tile in enumerate(tiles):
            if cancel_event is not None and cancel_event.is_set():
                raise InterruptedError("cancelled")
            if tile_callback is not None:
                tile_callback(
                    "started", tile, None, i, total_tiles, w * scale, h * scale, tile_size
                )
            self.clock.now += 0.5
            core = out[
                :, tile.out_y : tile.out_y + tile.out_h, tile.out_x : tile.out_x + tile.out_w
            ]
            if tile_callback is not None:
                tile_callback(
                    "completed", tile, core, i + 1, total_tiles, w * scale, h * scale, tile_size
                )
            if progress_callback is not None:
                progress_callback(i + 1, total_tiles, tile_size)
        return out


def _make_info(scale: int, arch: str = "SPAN") -> NormalizedModelInfo:
    return NormalizedModelInfo(
        architecture=arch,
        scale=scale,
        in_channels=3,
        out_channels=3,
        tiling_supported=True,
        half_supported=False,
        size_requirements_min=1,
        size_requirements_mult=1,
        filename="fake.pth",
        warnings=[],
    )


def _case_config(case_name: str, tmp: Path):
    info_1x = _make_info(1)
    info_2x = _make_info(2)
    info_4x = _make_info(4)
    colour_info = _make_info(1, "DDColor")
    hat_info = _make_info(2, "HAT")

    builders = {
        "no_fixes": lambda: (
            VideoJobConfig(
                str(_make_clip(tmp / "in.mp4")),
                "upscale2x.pth",
                str(tmp / "out.mkv"),
                info_2x,
                "cpu",
                "fp32",
                16,
                2,
                False,
                container="mkv",
                video_codec="ffv1",
            ),
            None,
        ),
        "two_fixes": lambda: (
            VideoJobConfig(
                str(_make_clip(tmp / "in.mp4")),
                "upscale2x.pth",
                str(tmp / "out.mkv"),
                info_2x,
                "cpu",
                "fp32",
                16,
                2,
                False,
                container="mkv",
                video_codec="ffv1",
                preprocess_stages=(
                    VideoFixStage(
                        "fix_noise.pth", info_1x, model_id="n", halo=2, fix="noise", time_factor=1.0
                    ),
                    VideoFixStage(
                        "fix_blur.pth", info_1x, model_id="b", halo=2, fix="blur", time_factor=1.5
                    ),
                ),
            ),
            None,
        ),
        "fix_colour_fix": lambda: (
            VideoJobConfig(
                str(_make_clip(tmp / "in.mp4", grayscale=True)),
                "upscale2x.pth",
                str(tmp / "out.mkv"),
                info_2x,
                "cpu",
                "fp32",
                16,
                2,
                False,
                container="mkv",
                video_codec="ffv1",
                preprocess_stages=(
                    VideoFixStage(
                        "fix_noise.pth", info_1x, model_id="n", halo=2, fix="noise", time_factor=1.0
                    ),
                    VideoFixStage(
                        "colour.pth",
                        colour_info,
                        model_id="c",
                        halo=0,
                        fix="colour",
                        time_factor=1.0,
                    ),
                    VideoFixStage(
                        "fix_blur.pth", info_1x, model_id="b", halo=2, fix="blur", time_factor=1.5
                    ),
                ),
            ),
            None,
        ),
        "deflicker": lambda: (
            VideoJobConfig(
                str(_make_clip(tmp / "in.mp4", frames=8, flicker=True)),
                "upscale2x.pth",
                str(tmp / "out.mkv"),
                info_2x,
                "cpu",
                "fp32",
                32,
                2,
                False,
                container="mkv",
                video_codec="ffv1",
                deflicker=True,
            ),
            None,
        ),
        "interp_before": lambda: (
            VideoJobConfig(
                str(_make_clip(tmp / "in.mp4", frames=4)),
                "upscale2x.pth",
                str(tmp / "out.mkv"),
                info_2x,
                "cpu",
                "fp32",
                32,
                2,
                False,
                container="mkv",
                video_codec="ffv1",
                interpolation="x2",
                interpolation_order="before_upscale",
            ),
            _ReliefSynthesizer(),
        ),
        "interp_after": lambda: (
            VideoJobConfig(
                str(_make_clip(tmp / "in.mp4", frames=4)),
                "upscale2x.pth",
                str(tmp / "out.mkv"),
                info_2x,
                "cpu",
                "fp32",
                32,
                2,
                False,
                container="mkv",
                video_codec="ffv1",
                interpolation="x2",
                interpolation_order="after_upscale",
            ),
            _ReliefSynthesizer(),
        ),
        "face_aware": lambda: (
            VideoJobConfig(
                str(_make_clip(tmp / "in.mp4")),
                "general.pth",
                str(tmp / "out.mkv"),
                info_2x,
                "cpu",
                "fp32",
                16,
                2,
                False,
                container="mkv",
                video_codec="ffv1",
                face_model_path="face.pth",
                face_model_info=info_2x,
                face_fidelity=0.7,
                face_detection_interval=0,
            ),
            None,
        ),
        "hdr_preserve": lambda: (
            VideoJobConfig(
                str(_make_hdr_clip(tmp / "hdr.mkv")),
                "hat.pth",
                str(tmp / "out.mkv"),
                hat_info,
                "cpu",
                "fp16",
                16,
                2,
                False,
                container="mkv",
                video_codec="ffv1",
                hdr_mode="preserve",
                start_frame=1,
                end_frame=3,
            ),
            None,
        ),
        "output_scale_differs": lambda: (
            VideoJobConfig(
                str(_make_clip(tmp / "in.mp4")),
                "upscale4x.pth",
                str(tmp / "out.mkv"),
                info_4x,
                "cpu",
                "fp32",
                16,
                2,
                False,
                container="mkv",
                video_codec="ffv1",
                output_scale=2,
            ),
            None,
        ),
        "skip_primary_sr": lambda: (
            VideoJobConfig(
                str(_make_clip(tmp / "in.mp4")),
                "upscale4x.pth",
                str(tmp / "out.mkv"),
                info_4x,
                "cpu",
                "fp32",
                16,
                2,
                False,
                container="mkv",
                video_codec="ffv1",
                output_scale=1,
                preprocess_stages=(
                    VideoFixStage(
                        "fix_noise.pth", info_1x, model_id="n", halo=2, fix="noise", time_factor=1.0
                    ),
                ),
            ),
            None,
        ),
        "colour_skipped": lambda: (
            VideoJobConfig(
                str(_make_clip(tmp / "in.mp4", grayscale=False)),
                "upscale2x.pth",
                str(tmp / "out.mkv"),
                info_2x,
                "cpu",
                "fp32",
                16,
                2,
                False,
                container="mkv",
                video_codec="ffv1",
                preprocess_stages=(
                    VideoFixStage(
                        "colour.pth",
                        colour_info,
                        model_id="c",
                        halo=0,
                        fix="colour",
                        time_factor=1.0,
                    ),
                ),
            ),
            None,
        ),
        "unstable_fix": lambda: (
            VideoJobConfig(
                str(_make_clip(tmp / "in.mp4")),
                "upscale2x.pth",
                str(tmp / "out.mkv"),
                info_2x,
                "cpu",
                "fp32",
                16,
                2,
                False,
                container="mkv",
                video_codec="ffv1",
                preprocess_stages=(
                    VideoFixStage(
                        "unstable_noise.pth",
                        info_1x,
                        model_id="u",
                        halo=2,
                        fix="noise",
                        time_factor=1.0,
                    ),
                ),
            ),
            None,
        ),
    }
    return builders[case_name]()


# The baseline was recorded on macOS arm64 from the code before the refactor; decoding
# and colour conversion differ slightly between CPUs and library builds, so the hashes
# are only comparable there (the macOS CI job runs it).
@pytest.mark.skipif(
    sys.platform != "darwin" or platform.machine() != "arm64",
    reason="baseline hashes were recorded on macOS arm64",
)
@pytest.mark.parametrize(
    "case_name",
    [
        "no_fixes",
        "two_fixes",
        "fix_colour_fix",
        "deflicker",
        "interp_before",
        "interp_after",
        "face_aware",
        "hdr_preserve",
        "output_scale_differs",
        "skip_primary_sr",
        "colour_skipped",
        "unstable_fix",
    ],
)
def test_video_chain_byte_and_callback_identity(
    case_name: str, tmp_path: Path, monkeypatch
) -> None:
    baselines = json.loads(BASELINE_PATH.read_text(encoding="utf-8"))
    expected = baselines[case_name]

    torch.manual_seed(0)
    clock = _FakeClock()
    monkeypatch.setattr(video_pipeline, "time", SimpleNamespace(perf_counter=clock.perf_counter))
    face_calls: list[int] = []

    def fake_detect(rgb, cancel_event=None):
        idx = len(face_calls)
        face_calls.append(idx)
        mask = np.zeros(rgb.shape[:2], dtype=bool)
        if idx % 2 == 0:
            mask[:12, :16] = True
            return FaceMask(mask=mask, boxes=(FaceBox(0, 0, 16, 12, 0.99),))
        return FaceMask(mask=mask, boxes=())

    monkeypatch.setattr(video_pipeline, "detect_faces", fake_detect)

    engine = _DeterministicTraceEngine(clock)
    config, synthesizer = _case_config(case_name, tmp_path)
    trace = engine.trace

    def round_opt(val):
        return None if val is None else round(float(val), 6)

    result = run_video_job(
        config,
        engine,  # type: ignore[arg-type]
        threading.Event(),
        frame_started_cb=lambda idx, total: trace.append(["frame_started", idx, total]),
        source_frame_cb=lambda idx, total, rgb: trace.append(
            ["source_frame", idx, total, _hash_array(rgb)]
        ),
        tile_callback=lambda phase, tile, pixels, done, count, iw, ih, sz: trace.append(
            [
                "tile",
                phase,
                tile.core_x,
                tile.core_y,
                tile.core_w,
                tile.core_h,
                _hash_array(pixels),
                done,
                count,
                iw,
                ih,
                sz,
            ]
        ),
        tile_progress_cb=lambda frame, total, done, count, elapsed, rem, sz: trace.append(
            ["tile_progress", frame, total, done, count, round_opt(elapsed), round_opt(rem), sz]
        ),
        enhanced_frame_cb=lambda idx, total, rgb: trace.append(
            ["enhanced_frame", idx, total, _hash_array(rgb)]
        ),
        frame_completed_cb=lambda idx, total, b64: trace.append(
            ["frame_completed", idx, total, b64]
        ),
        progress_cb=lambda done, total, elapsed, rem: trace.append(
            ["progress", done, total, round_opt(elapsed), round_opt(rem)]
        ),
        warning_callback=lambda msg: trace.append(["warning", msg]),
        stage_cb=lambda stage, *counts: trace.append(["stage", stage, *counts]),
        synthesizer=synthesizer,
    )
    decoded_frames = list(
        decode_timed_frames(
            str(result.output_path),
            hdr_mode="preserve" if config.hdr_mode == "preserve" else "reject",
        )
    )
    decoded_hashes = [
        [
            frame.index,
            str(frame.timestamp),
            str(frame.duration),
            str(frame.time_base),
            _hash_array(frame.rgb),
        ]
        for frame in decoded_frames
    ]

    assert result.frames_processed == expected["frames_processed"]
    from localsr.core import vimage_resize

    vimage_resize_active = (
        case_name == "output_scale_differs" and vimage_resize.is_vimage_available()
    )
    if vimage_resize_active:
        assert [row[:4] for row in decoded_hashes] == [
            row[:4] for row in expected["decoded_hashes"]
        ]
        # Re-run under Pillow fallback to verify >= 50 dB PSNR parity on decoded frames.
        ref_dir = tmp_path / "pil_ref"
        ref_dir.mkdir()
        ref_engine = _DeterministicTraceEngine(_FakeClock())
        ref_config, ref_synth = _case_config(case_name, ref_dir)
        with monkeypatch.context() as mp:
            mp.setattr(vimage_resize.sys, "platform", "linux")
            ref_result = run_video_job(
                ref_config, ref_engine, threading.Event(), synthesizer=ref_synth
            )  # type: ignore[arg-type]
        ref_frames = list(decode_timed_frames(str(ref_result.output_path), hdr_mode="reject"))
        for actual_f, ref_f in zip(decoded_frames, ref_frames, strict=True):
            diff = ref_f.rgb.astype(np.float64) - actual_f.rgb.astype(np.float64)
            mse = float(np.mean(diff * diff))
            psnr = float("inf") if mse == 0.0 else float(10.0 * np.log10((255.0 * 255.0) / mse))
            assert psnr >= 50.0
    else:
        assert decoded_hashes == expected["decoded_hashes"]
    if case_name in {"hdr_preserve", "output_scale_differs"}:
        # When resize/HDR-anchor runs on its own stage overlapping the next frame's
        # inference, frame i's post-resize callbacks (enhanced_frame, frame_completed,
        # progress) occur after frame i+1's pre-resize callbacks, shifting fake-clock
        # timestamps. Upstream and downstream callback streams remain identical.
        downstream_kinds = {"enhanced_frame", "frame_completed", "progress", "engine.release_model"}

        def split_streams(events):
            up, down = [], []
            for ev in events:
                kind = ev[0]
                norm = (
                    [*ev[:5], ev[7]]
                    if kind == "tile_progress"
                    else ev[:3]
                    if kind == "progress"
                    else ev[:3]
                    if vimage_resize_active and kind in {"enhanced_frame", "frame_completed"}
                    else ev
                )
                (down if kind in downstream_kinds else up).append(norm)
            return up, down

        assert split_streams(trace) == split_streams(expected["trace"])
    else:
        assert trace == expected["trace"]


def test_video_fix_stage_step_id_and_params_defaults() -> None:
    info = _make_info(1)
    colour_info = _make_info(1, "DDColor")

    noise_stage = VideoFixStage("n.pth", info, fix="noise")
    assert noise_stage.step_id == "noise"
    assert noise_stage.params == {}

    colour_stage = VideoFixStage("c.pth", colour_info)
    assert colour_stage.step_id == "colour"

    custom_stage = VideoFixStage("", None, step_id="custom_tint", params={"amount": 0.5})
    assert custom_stage.step_id == "custom_tint"
    assert custom_stage.params == {"amount": 0.5}


def test_video_step_handlers_dispatch_registered_step_with_params(
    tmp_path: Path, monkeypatch
) -> None:
    from localsr.core import video_chain

    assert {"blur", "jpeg", "noise", "colour", "restore"} <= set(video_chain.VIDEO_STEP_HANDLERS)

    source = _make_clip(tmp_path / "in.mp4", frames=3)
    output = tmp_path / "out.mkv"
    seen_params: list[dict] = []

    def build_add_constant_stage(stage: VideoFixStage, _ctx):
        seen_params.append(dict(stage.params))
        delta = int(stage.params["delta"])

        def _stage(frames):
            for item in frames:
                rgb = np.clip(item.frame.rgb.astype(np.int16) + delta, 0, 255).astype(np.uint8)
                yield item.with_pixels(rgb)

        return _stage

    monkeypatch.setitem(video_chain.VIDEO_STEP_HANDLERS, "custom_add", build_add_constant_stage)

    class FailOnLoadAdapter:
        def load(self, path, device, precision):
            raise AssertionError(f"Unexpected model load: {path}")

        def release(self):
            pass

    config = VideoJobConfig(
        video_path=str(source),
        model_path="",
        output_video_path=str(output),
        model_info=None,
        device_str="cpu",
        precision_str="fp32",
        tile_size=64,
        halo=0,
        safe_memory=False,
        container="mkv",
        video_codec="ffv1",
        output_scale=1,
        preprocess_stages=(VideoFixStage("", None, step_id="custom_add", params={"delta": 15}),),
    )
    enhanced: list[np.ndarray] = []
    result = run_video_job(
        config,
        InferenceEngine(FailOnLoadAdapter()),
        threading.Event(),
        enhanced_frame_cb=lambda _idx, _total, rgb: enhanced.append(rgb.copy()),
    )
    assert result.frames_processed == 3
    assert seen_params == [{"delta": 15}]
    src_frames = [f.rgb for f in decode_timed_frames(str(source))]
    for src, out in zip(src_frames, enhanced, strict=True):
        expected = np.clip(src.astype(np.int16) + 15, 0, 255).astype(np.uint8)
        np.testing.assert_array_equal(out, expected)
    assert len(list(decode_timed_frames(str(output)))) == 3


def test_unknown_video_step_id_raises_value_error(tmp_path: Path) -> None:
    source = _make_clip(tmp_path / "in.mp4", frames=2)
    info = _make_info(1)
    config = VideoJobConfig(
        video_path=str(source),
        model_path="",
        output_video_path=str(tmp_path / "out.mkv"),
        model_info=None,
        device_str="cpu",
        precision_str="fp32",
        tile_size=64,
        halo=0,
        safe_memory=False,
        container="mkv",
        video_codec="ffv1",
        output_scale=1,
        preprocess_stages=(VideoFixStage("x.pth", info, step_id="does_not_exist"),),
    )
    with pytest.raises(ValueError, match="does_not_exist"):
        run_video_job(config, SimpleNamespace(), threading.Event())  # type: ignore[arg-type]


def test_video_job_refuses_stage_with_mask_path(tmp_path: Path, monkeypatch) -> None:
    from localsr.core import steps as steps_mod
    from localsr.worker.server import WorkerServer

    source = _make_clip(tmp_path / "in.mp4", frames=2)
    fix_file = tmp_path / "fix.pth"
    fix_file.write_bytes(b"fix")
    mask_file = tmp_path / "mask.png"
    mask_file.write_bytes(b"mask")

    masked_noise = replace_step_mask_support(steps_mod.STEPS_BY_ID["noise"])
    new_steps = tuple(masked_noise if s.id == "noise" else s for s in steps_mod.STEPS)
    monkeypatch.setattr(steps_mod, "STEPS", new_steps)
    monkeypatch.setattr("localsr.core.pipeline.STEPS", new_steps)

    server = WorkerServer()
    server.engine = InferenceEngine(SimpleNamespace(load=lambda *a: None, release=lambda: None))
    with pytest.raises(ValueError, match="mask"):
        server._run_video_job(
            "masked-video",
            {
                "video_path": str(source),
                "model_path": "",
                "output_video_path": str(tmp_path / "out.mkv"),
                "device": "cpu",
                "precision": "fp32",
                "tile_size": 64,
                "halo": 4,
                "safe_memory": False,
                "output_scale": 1,
                "stages": [
                    {
                        "kind": "restore",
                        "fix": "noise",
                        "model_id": "scunet",
                        "model_path": str(fix_file),
                        "role": "fix",
                        "mask_path": str(mask_file),
                    }
                ],
            },
        )


def replace_step_mask_support(step):
    from dataclasses import replace

    return replace(step, supports_mask=True)


def test_video_job_refuses_a_step_after_the_main_model_instead_of_dropping_it(
    tmp_path: Path, monkeypatch
) -> None:
    from localsr.core import steps as steps_mod
    from localsr.core.steps import StepDefinition
    from localsr.worker.server import WorkerServer

    source = _make_clip(tmp_path / "in.mp4", frames=2)
    model_file = tmp_path / "up.pth"
    model_file.write_bytes(b"model")
    late_step = StepDefinition(
        id="test_video_grade",
        media=("video",),
        phase="grade",
        order=10,
        needs_model=False,
        in_image_pipeline=True,
    )
    new_steps = (*steps_mod.STEPS, late_step)
    monkeypatch.setattr(steps_mod, "STEPS", new_steps)
    monkeypatch.setattr(
        steps_mod, "STEPS_BY_ID", {**steps_mod.STEPS_BY_ID, late_step.id: late_step}
    )
    monkeypatch.setattr("localsr.core.pipeline.STEPS", new_steps)

    server = WorkerServer()
    server.engine = InferenceEngine(SimpleNamespace(load=lambda *a: None, release=lambda: None))
    with pytest.raises(ValueError, match="after the main model"):
        server._run_video_job(
            "late-step-video",
            {
                "video_path": str(source),
                "model_path": str(model_file),
                "output_video_path": str(tmp_path / "out.mkv"),
                "device": "cpu",
                "precision": "fp32",
                "tile_size": 64,
                "halo": 4,
                "safe_memory": False,
                "output_scale": 2,
                "stages": [
                    {
                        "kind": "upscale",
                        "role": "primary",
                        "model_id": "up",
                        "model_path": str(model_file),
                    },
                    {"step": "test_video_grade"},
                ],
            },
        )


def test_video_job_refuses_a_step_that_brings_its_own_model(tmp_path: Path, monkeypatch) -> None:
    from localsr.core import steps as steps_mod
    from localsr.core.steps import StepDefinition
    from localsr.worker.server import WorkerServer

    source = _make_clip(tmp_path / "in.mp4", frames=2)
    model_file = tmp_path / "up.pth"
    model_file.write_bytes(b"model")
    model_step = StepDefinition(
        id="test_video_matte",
        media=("image", "video"),
        phase="cleanup",
        order=10,
        needs_model=True,
        in_image_pipeline=True,
        model_task="test_video_matte",
    )
    new_steps = (*steps_mod.STEPS, model_step)
    monkeypatch.setattr(steps_mod, "STEPS", new_steps)
    monkeypatch.setattr(
        steps_mod, "STEPS_BY_ID", {**steps_mod.STEPS_BY_ID, model_step.id: model_step}
    )
    monkeypatch.setattr("localsr.core.pipeline.STEPS", new_steps)

    server = WorkerServer()
    server.engine = InferenceEngine(SimpleNamespace(load=lambda *a: None, release=lambda: None))
    with pytest.raises(ValueError, match="brings its own model"):
        server._run_video_job(
            "model-step-video",
            {
                "video_path": str(source),
                "model_path": str(model_file),
                "output_video_path": str(tmp_path / "out.mkv"),
                "device": "cpu",
                "precision": "fp32",
                "tile_size": 64,
                "halo": 4,
                "safe_memory": False,
                "output_scale": 2,
                "stages": [
                    {
                        "step": "test_video_matte",
                        "model_id": "matte",
                        "model_path": str(tmp_path / "matte.pth"),
                    },
                    {
                        "kind": "upscale",
                        "role": "primary",
                        "model_id": "up",
                        "model_path": str(model_file),
                    },
                ],
            },
        )


def _wrap_pil_resize(monkeypatch, hook):
    """Wrap the 8-bit video resize call so tests can observe/control resize calls."""
    from localsr.core import video_chain

    real_resize = video_chain.resize_rgb_chw_to_hwc

    def wrapped_resize(planes, size):
        return hook(lambda: real_resize(planes, size))

    monkeypatch.setattr(video_chain, "resize_rgb_chw_to_hwc", wrapped_resize)


def _resize_threads() -> list[threading.Thread]:
    return [t for t in threading.enumerate() if t.name == "localsr-video-resize"]


def test_resize_stage_overlaps_next_frame_inference_and_is_byte_identical_8bit(
    tmp_path: Path, monkeypatch
) -> None:
    from PIL import Image as PilImage

    from localsr.core.video_io import uint8_chw_to_rgb_hwc

    source = _make_clip(tmp_path / "in.mp4", frames=6, flicker=True)
    clock = _FakeClock()
    engine = _DeterministicTraceEngine(clock)
    barrier = threading.Barrier(2, timeout=1.0)
    orig_process = engine.process_frame
    infer_calls = 0
    resize_calls = 0

    def overlapped_process(*args, **kwargs):
        nonlocal infer_calls
        idx = infer_calls
        infer_calls += 1
        if idx == 1:
            barrier.wait()
        return orig_process(*args, **kwargs)

    def resize_hook(do_resize):
        nonlocal resize_calls
        idx = resize_calls
        resize_calls += 1
        if idx == 0:
            barrier.wait()
        return do_resize()

    monkeypatch.setattr(engine, "process_frame", overlapped_process)
    _wrap_pil_resize(monkeypatch, resize_hook)

    enhanced: list[np.ndarray] = []
    config = VideoJobConfig(
        str(source),
        "upscale4x.pth",
        str(tmp_path / "out.mkv"),
        _make_info(4),
        "cpu",
        "fp32",
        16,
        2,
        False,
        container="mkv",
        video_codec="ffv1",
        output_scale=2,
    )
    result = run_video_job(
        config,
        engine,  # type: ignore[arg-type]
        threading.Event(),
        enhanced_frame_cb=lambda idx, _t, rgb: enhanced.append((idx, rgb.copy())),
    )
    assert result.frames_processed == 6
    assert [idx for idx, _ in enhanced] == list(range(6))

    # Compute exact serial reference frame-by-frame without threading, plus Pillow PSNR parity.
    from localsr.core.vimage_resize import resize_rgb_chw_to_hwc

    ref_engine = _DeterministicTraceEngine(_FakeClock())
    ref_engine.load_model("upscale4x.pth", "cpu", "fp32", _make_info(4))
    for frame in decode_timed_frames(str(source)):
        t = torch.from_numpy(frame.rgb.astype(np.float32) / 255.0).permute(2, 0, 1)
        out_chw = ref_engine.process_frame(t, _make_info(4), 16, 2, threading.Event(), None)
        expected = resize_rgb_chw_to_hwc(out_chw, (64, 48))
        np.testing.assert_array_equal(enhanced[frame.index][1], expected)
        pil_expected = np.array(
            PilImage.fromarray(uint8_chw_to_rgb_hwc(out_chw)).resize(
                (64, 48), PilImage.Resampling.LANCZOS
            ),
            dtype=np.uint8,
        )
        diff = pil_expected.astype(np.float64) - enhanced[frame.index][1].astype(np.float64)
        mse = float(np.mean(diff * diff))
        psnr = float("inf") if mse == 0.0 else float(10.0 * np.log10((255.0 * 255.0) / mse))
        assert psnr >= 50.0
    assert not _resize_threads()


def test_resize_stage_overlaps_next_frame_inference_and_is_byte_identical_float_hdr(
    tmp_path: Path, monkeypatch
) -> None:
    from localsr.core import video_chain
    from localsr.core.hdr import anchor_hdr_detail

    source = _make_hdr_clip(tmp_path / "hdr.mkv", frames=4)
    clock = _FakeClock()
    engine = _DeterministicTraceEngine(clock)
    barrier = threading.Barrier(2, timeout=1.0)
    orig_process = engine.process_frame
    real_anchor = video_chain.anchor_hdr_detail
    infer_calls = 0
    anchor_calls = 0

    def overlapped_process(*args, **kwargs):
        nonlocal infer_calls
        idx = infer_calls
        infer_calls += 1
        if idx == 1:
            barrier.wait()
        return orig_process(*args, **kwargs)

    def overlapped_anchor(src_rgb, out_rgb, transfer):
        nonlocal anchor_calls
        idx = anchor_calls
        anchor_calls += 1
        if idx == 0:
            barrier.wait()
        return real_anchor(src_rgb, out_rgb, transfer)

    monkeypatch.setattr(engine, "process_frame", overlapped_process)
    monkeypatch.setattr(video_chain, "anchor_hdr_detail", overlapped_anchor)

    enhanced: list[tuple[int, np.ndarray]] = []
    config = VideoJobConfig(
        str(source),
        "hat4x.pth",
        str(tmp_path / "out.mkv"),
        _make_info(4, "HAT"),
        "cpu",
        "fp16",
        16,
        2,
        False,
        container="mkv",
        video_codec="ffv1",
        hdr_mode="preserve",
        output_scale=2,
    )
    result = run_video_job(
        config,
        engine,  # type: ignore[arg-type]
        threading.Event(),
        enhanced_frame_cb=lambda idx, _t, rgb: enhanced.append((idx, rgb.copy())),
    )
    assert result.frames_processed == 4
    assert [idx for idx, _ in enhanced] == list(range(4))

    ref_engine = _DeterministicTraceEngine(_FakeClock())
    ref_engine.load_model("hat4x.pth", "cpu", "fp32", _make_info(4, "HAT"))
    for frame in decode_timed_frames(str(source), hdr_mode="preserve"):
        t = torch.from_numpy(frame.rgb).permute(2, 0, 1)
        out_chw = ref_engine.process_frame(
            t, _make_info(4, "HAT"), 16, 2, threading.Event(), None, float_output=True
        )
        resized = (
            torch.nn.functional.interpolate(
                torch.from_numpy(out_chw).unsqueeze(0),
                size=(48, 64),
                mode="bicubic",
                align_corners=False,
                antialias=True,
            )[0]
            .permute(1, 2, 0)
            .clamp(0, 1)
            .numpy()
            .copy()
        )
        expected = anchor_hdr_detail(frame.rgb, resized, 16)
        np.testing.assert_array_equal(enhanced[frame.index][1], expected)
    assert not _resize_threads()


def test_cancel_during_resize_stops_promptly_and_leaves_no_thread(
    tmp_path: Path, monkeypatch
) -> None:
    import time

    source = _make_clip(tmp_path / "in.mp4", frames=8)
    clock = _FakeClock()
    engine = _DeterministicTraceEngine(clock)
    cancel_event = threading.Event()
    resize_entered = threading.Event()
    resize_thread_names: list[str] = []

    def blocking_resize(do_resize):
        resize_thread_names.append(threading.current_thread().name)
        resize_entered.set()
        cancel_event.wait(timeout=2.0)
        return do_resize()

    _wrap_pil_resize(monkeypatch, blocking_resize)

    config = VideoJobConfig(
        str(source),
        "upscale4x.pth",
        str(tmp_path / "out.mkv"),
        _make_info(4),
        "cpu",
        "fp32",
        16,
        2,
        False,
        container="mkv",
        video_codec="ffv1",
        output_scale=2,
        keep_partial=False,
    )

    def trigger_cancel() -> None:
        assert resize_entered.wait(timeout=2.0)
        cancel_event.set()

    canceller = threading.Thread(target=trigger_cancel, daemon=True)
    canceller.start()
    started_at = time.perf_counter()
    with pytest.raises(InterruptedError):
        run_video_job(config, engine, cancel_event)  # type: ignore[arg-type]
    elapsed = time.perf_counter() - started_at
    canceller.join(timeout=1.0)

    assert elapsed < 0.8
    assert resize_thread_names and "resize" in resize_thread_names[0]
    assert not _resize_threads()
    assert not (tmp_path / "out.mkv").exists()


def test_exception_in_resize_thread_fails_job_with_same_error_and_leaves_no_thread(
    tmp_path: Path, monkeypatch
) -> None:
    from localsr.core.video_io import VideoStageError

    source = _make_clip(tmp_path / "in.mp4", frames=4)
    clock = _FakeClock()
    engine = _DeterministicTraceEngine(clock)
    caller_tid = threading.get_ident()
    resize_tids: list[int] = []
    calls = 0

    def failing_resize(do_resize):
        nonlocal calls
        resize_tids.append(threading.get_ident())
        calls += 1
        if calls == 2:
            raise ValueError("synthetic resize boom")
        return do_resize()

    _wrap_pil_resize(monkeypatch, failing_resize)
    config = VideoJobConfig(
        str(source),
        "upscale4x.pth",
        str(tmp_path / "out.mkv"),
        _make_info(4),
        "cpu",
        "fp32",
        16,
        2,
        False,
        container="mkv",
        video_codec="ffv1",
        output_scale=2,
    )
    with pytest.raises(VideoStageError, match="synthetic resize boom") as exc_info:
        run_video_job(config, engine, threading.Event())  # type: ignore[arg-type]
    assert isinstance(exc_info.value.__cause__, ValueError)
    assert resize_tids and any(tid != caller_tid for tid in resize_tids)
    assert not _resize_threads()


def test_resize_stage_keeps_bounded_frames_in_flight(monkeypatch) -> None:
    from localsr.core import video_chain
    from localsr.core.video_chain import StreamFrame, VideoChainContext, _resize_and_anchor_stage
    from localsr.core.video_io import TimedVideoFrame

    # Bounded in-flight guarantee: worker queue holds N=1 frame in flight while at most
    # 1 more frame is pulled ahead during the overlap step (max 2 unyielded frames).
    max_in_flight_allowed = 2
    produced = 0
    consumed = 0
    max_in_flight = 0
    second_pulled = threading.Event()
    frame0_resize_started = threading.Event()

    def resize_hook(do_resize):
        frame0_resize_started.set()
        # Prove frame 1 can be pulled while frame 0 is inside resize (overlap).
        assert second_pulled.wait(timeout=1.0)
        return do_resize()

    _wrap_pil_resize(monkeypatch, resize_hook)

    ctx = VideoChainContext(
        config=SimpleNamespace(),  # type: ignore[arg-type]
        engine=SimpleNamespace(),  # type: ignore[arg-type]
        cancel_event=threading.Event(),
        preserve_hdr=False,
        transfer=16,
        precision_str="fp32",
        fps=24.0,
        interpolation=None,
        before_upscale=False,
        total_frames=20,
        remaining_time=None,
        model_info=None,
        native_scale=4,
        output_scale=2,
        skip_primary_sr=False,
        use_face_aware=False,
        output_width=16,
        output_height=16,
        job_started_at=0.0,
        colour_index=None,
        has_preprocess_stages=False,
        stage_offsets=[],
        stage_spans=[],
        primary_stage_index=0,
        frame_started_cb=None,
        frame_completed_cb=None,
        enhanced_frame_cb=None,
        progress_cb=None,
        tile_callback=None,
        tile_progress_cb=None,
        warning_callback=None,
        source_frame_cb=None,
        stage_cb=None,
        synthesizer=None,
        keep_partial=False,
        now_fn=lambda: 0.0,
        detect_faces_fn=lambda *_a, **_k: None,  # type: ignore[arg-type]
        process_face_aware_fn=lambda *_a, **_k: None,  # type: ignore[arg-type]
        deflicker_fn=lambda x, *_a, **_k: x,
        prefetch_fn=lambda x, _d: x,
        release_after_last_fn=lambda x, *_a: x,
        should_keep_partial_fn=lambda _v: False,
        colour_keyframe_interval=12,
    )

    def upstream():
        nonlocal produced, max_in_flight
        for idx in range(20):
            if idx == 1:
                assert frame0_resize_started.wait(timeout=1.0)
                second_pulled.set()
            rgb = np.full((8, 8, 3), idx, dtype=np.uint8)
            out_chw = np.full((3, 32, 32), idx, dtype=np.uint8)
            timed = TimedVideoFrame(idx, rgb, Fraction(idx, 24), Fraction(1, 24), Fraction(1, 24))
            produced += 1
            max_in_flight = max(max_in_flight, produced - consumed)
            yield StreamFrame(frame=timed, frame_index=idx, out_chw=out_chw)

    stage = _resize_and_anchor_stage(ctx)(upstream())
    first = next(stage)
    consumed += 1
    assert first.frame_index == 0
    # When paused between yields, at most N=1 frame sits in the resize worker.
    assert produced - consumed <= 1
    assert max_in_flight <= max_in_flight_allowed

    # Drain two more frames then close early; thread must exit cleanly.
    for _ in range(2):
        item = next(stage)
        consumed += 1
        assert item.frame_index == consumed - 1
    assert max_in_flight <= max_in_flight_allowed
    assert produced < 10
    stage.close()
    assert not _resize_threads()
    assert video_chain is not None


def test_resize_stage_with_deflicker_and_ten_bit_sdr_is_byte_identical(
    tmp_path: Path, monkeypatch
) -> None:
    from localsr.core import video_chain

    source = _make_clip(tmp_path / "in.mp4", frames=6, flicker=True)

    def run_variant(out_name: str, *, serial: bool, deflicker: bool, bit_depth: int):
        torch.manual_seed(0)
        if serial:
            monkeypatch.setattr(
                video_chain,
                "_resize_and_anchor_stage",
                lambda c: (
                    lambda frames: (video_chain._resize_and_anchor_frame(f, c) for f in frames)
                ),
            )
        else:
            monkeypatch.undo()
        engine = _DeterministicTraceEngine(_FakeClock())
        cfg = VideoJobConfig(
            str(source),
            "upscale4x.pth",
            str(tmp_path / out_name),
            _make_info(4),
            "cpu",
            "fp32",
            16,
            2,
            False,
            container="mkv",
            video_codec="ffv1",
            output_scale=2,
            deflicker=deflicker,
            video_bit_depth=bit_depth,
        )
        res = run_video_job(cfg, engine, threading.Event())  # type: ignore[arg-type]
        return res.frames_processed, [f.rgb for f in decode_timed_frames(res.output_path)]

    n_ser, frames_ser = run_variant("df_ser.mkv", serial=True, deflicker=True, bit_depth=8)
    n_par, frames_par = run_variant("df_par.mkv", serial=False, deflicker=True, bit_depth=8)
    assert n_ser == n_par == 6
    for expected, actual in zip(frames_ser, frames_par, strict=True):
        np.testing.assert_array_equal(actual, expected)

    n10_ser, f10_ser = run_variant("10_ser.mkv", serial=True, deflicker=False, bit_depth=10)
    n10_par, f10_par = run_variant("10_par.mkv", serial=False, deflicker=False, bit_depth=10)
    assert n10_ser == n10_par == 6
    for expected, actual in zip(f10_ser, f10_par, strict=True):
        np.testing.assert_array_equal(actual, expected)
    assert not _resize_threads()


@pytest.mark.parametrize("fixed_shape", [False, True])
def test_fix_reuses_tiles_only_when_their_halo_also_matches(monkeypatch, fixed_shape):
    from localsr.core import inference, video_chain
    from localsr.core.video_io import TimedVideoFrame

    calls = []

    def model(pixels):
        calls.append(pixels.shape)
        pooled = torch.nn.functional.avg_pool2d(pixels, 3, stride=1, padding=1)
        return 0.5 * pooled + 0.5 * pixels.mean(dim=(2, 3), keepdim=True)

    def enable_test_queue(_device):
        return (lambda: SimpleNamespace(synchronize=lambda: None), lambda: None)

    monkeypatch.setattr(inference, "_queue_backend", enable_test_queue)
    if fixed_shape:
        runner = object()
        model.fixed_input_shape = (80, 80)
        model.input_device = torch.device("cpu")
        model.checked_tile_runner = lambda: runner
    engine = InferenceEngine(SimpleNamespace())
    engine.keep_loaded("jpeg", model, torch.device("cpu"), torch.float32, "cpu")
    info = NormalizedModelInfo("FBCNN", 1, 3, 3, True, True, 1, 1, "fbcnn_color.pth", [])
    fix = VideoFixStage("jpeg", info, model_id="fbcnn_color", step_id="jpeg")
    shared = SimpleNamespace(
        config=SimpleNamespace(tile_size=64, halo=8, safe_memory=False),
        engine=engine,
        cancel_event=threading.Event(),
        float_frames=False,
        working_tensor=lambda item: video_chain.rgb_to_tensor(item.frame.rgb),
    )
    step = video_chain.VideoStepContext(
        shared, stage_index=0, report_tiles=False, is_final_stage=True
    )
    original = np.random.default_rng(13).integers(0, 256, (128, 176, 3), dtype=np.uint8)
    changed = original.copy()
    if fixed_shape:
        # The partial right tile's fixed window includes x=110, outside its regular halo.
        changed[32, 110] ^= 255
    else:
        changed[32, 64] ^= 255

    def render():
        frames = [
            video_chain.StreamFrame(
                TimedVideoFrame(i, rgb, Fraction(i, 25), Fraction(1, 25), Fraction(1, 25))
            )
            for i, rgb in enumerate((original, original.copy(), changed))
        ]
        stage = video_chain.VIDEO_STEP_HANDLERS["jpeg"](fix, step)
        return [item.frame.rgb for item in stage(iter(frames))]

    reused = render()
    assert len(calls) == 8
    monkeypatch.setattr(inference, "_queue_backend", lambda _device: None)
    if fixed_shape:
        model.checked_tile_runner = lambda: None
    reference = render()
    np.testing.assert_array_equal(reused, reference)


def test_native_scale_sdr_frame_reuses_interleaved_model_output():
    from localsr.core.video_chain import StreamFrame, _resize_and_anchor_frame
    from localsr.core.video_io import TimedVideoFrame

    rng = np.random.default_rng(148)
    restored = rng.integers(0, 256, (12, 20, 3), dtype=np.uint8)
    source = rng.integers(0, 256, (3, 5, 3), dtype=np.uint8)
    timestamp = Fraction(1, 24)
    item = StreamFrame(
        frame=TimedVideoFrame(1, source, timestamp, timestamp, timestamp),
        out_chw=restored.transpose(2, 0, 1),
    )
    context = SimpleNamespace(
        skip_primary_sr=False,
        float_frames=False,
        output_scale=4,
        native_scale=4,
    )

    result = _resize_and_anchor_frame(item, context)

    np.testing.assert_array_equal(result.frame.rgb, restored)
    assert result.frame.timestamp == timestamp
    assert np.shares_memory(result.frame.rgb, restored)


def test_hdr_tile_previews_are_anchored_only_when_the_live_preview_takes_them(
    tmp_path: Path, monkeypatch
) -> None:
    # Lane 403: every completed HDR tile was anchored at full output size in the inference
    # thread (~1.1 s for a 4K frame), then the 2 fps preview dropped most of them.
    from localsr.core import hdr, video_chain

    source = _make_hdr_clip(tmp_path / "hdr.mkv", frames=3)
    anchors = 0
    real_anchor = hdr.anchor_hdr_detail

    def counted(src_rgb, out_rgb, transfer):
        nonlocal anchors
        anchors += 1
        return real_anchor(src_rgb, out_rgb, transfer)

    monkeypatch.setattr(hdr, "anchor_hdr_detail", counted)
    monkeypatch.setattr(video_chain, "anchor_hdr_detail", counted)

    def run(tile_callback):
        enhanced: list[np.ndarray] = []
        config = VideoJobConfig(
            str(source),
            "hat4x.pth",
            str(tmp_path / f"out-{len(runs)}.mkv"),
            _make_info(4, "HAT"),
            "cpu",
            "fp16",
            16,
            2,
            False,
            container="mkv",
            video_codec="ffv1",
            hdr_mode="preserve",
        )
        result = run_video_job(
            config,
            _DeterministicTraceEngine(_FakeClock()),  # type: ignore[arg-type]
            threading.Event(),
            enhanced_frame_cb=lambda _i, _t, rgb: enhanced.append(rgb.copy()),
            tile_callback=tile_callback,
        )
        assert result.frames_processed == 3
        runs.append(enhanced)

    runs: list[list[np.ndarray]] = []
    run(None)
    assert anchors == 3

    previews: list[tuple[int, int, np.ndarray | None]] = []

    def tile_preview(phase, tile, pixels, done, count, width, height, size):
        if phase == "completed":
            previews.append((done, count, pixels))

    # The live preview takes only each frame's last tile here (it is forced).
    tile_preview.wants_pixels = lambda final: final  # type: ignore[attr-defined]
    anchors = 0
    run(tile_preview)
    tiles_per_frame = previews[0][1]
    assert tiles_per_frame > 1 and len(previews) == 3 * tiles_per_frame
    assert all((pixels is not None) == (done == count) for done, count, pixels in previews)
    assert anchors == 3 + 3  # one export anchor and one preview anchor per frame
    # The exported frames do not change.
    assert all(a.tobytes() == b.tobytes() for a, b in zip(runs[0], runs[1], strict=True))
