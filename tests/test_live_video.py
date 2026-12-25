"""Live ×2 (Labs): program shapes, the three-stage stream, and the Neural Engine upscaler."""

from __future__ import annotations

import platform
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
import torch

from localsr.core import live_video, video_engines
from localsr.core.live_video import (
    LANDSCAPE_SHAPE,
    PORTRAIT_SHAPE,
    LiveUpscaler,
    LiveVideoUnavailable,
    program_shape,
    stream,
    to_uint8,
)


@pytest.mark.parametrize(
    ("width", "height", "shape"),
    [
        (1280, 720, LANDSCAPE_SHAPE),
        (640, 360, LANDSCAPE_SHAPE),
        (720, 720, LANDSCAPE_SHAPE),
        (1280, 536, LANDSCAPE_SHAPE),
        (720, 1280, PORTRAIT_SHAPE),
        (360, 640, PORTRAIT_SHAPE),
        (1920, 1080, None),
        (1280, 800, None),
        (800, 1280, None),
        (1366, 720, None),
        (0, 720, None),
    ],
)
def test_program_shape_fits_frames_into_the_measured_720p_programs(width, height, shape):
    assert program_shape(width, height) == shape


def test_too_large_message_names_the_limit_and_the_video():
    message = live_video.too_large_message(1920, 1080)
    assert "1280×720" in message and "1920×1080" in message


def test_runtime_issue_refuses_off_apple_silicon(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    assert live_video.runtime_issue() == video_engines.LIVE_NOT_APPLE_SILICON
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(platform, "machine", lambda: "x86_64")
    assert live_video.runtime_issue() == video_engines.LIVE_NOT_APPLE_SILICON


def test_runtime_issue_honours_the_core_ml_switch(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(platform, "machine", lambda: "arm64")
    from localsr.core import video_engines

    monkeypatch.setattr(video_engines, "find_spec", lambda name: None)
    assert live_video.runtime_issue() == video_engines.LIVE_NO_CORE_ML


def test_to_uint8_rounds_and_clamps_fp16_output():
    restored = torch.tensor(
        [[[[-0.2, 0.0, 0.5, 1.0, 1.4]], [[0.1, 0.2, 0.3, 0.4, 0.6]], [[0.0] * 5]]],
        dtype=torch.float16,
    )
    out = to_uint8(restored)
    assert out.dtype == np.uint8 and out.shape == (1, 5, 3)
    assert out[0, :, 0].tolist() == [0, 0, 128, 255, 255]
    # FP16 arithmetic, as measured in the moonshot: at most one level from FP32 rounding.
    expected = np.floor(restored[0, 1, 0].float().numpy() * 255 + 0.5)
    assert np.abs(out[0, :, 1].astype(np.int16) - expected).max() <= 1


class _Frame(SimpleNamespace):
    def with_pixels(self, rgb):
        return _Frame(index=self.index, rgb=rgb)


def _frames(count, *, delay=0.0, log=None):
    for index in range(count):
        if delay:
            time.sleep(delay)
        if log is not None:
            log.append(index)
        yield _Frame(index=index, rgb=np.full((2, 2, 3), index % 256, np.uint8))


def _double(rgb):
    return rgb.repeat(2, axis=0).repeat(2, axis=1)


def test_stream_keeps_order_and_upscales_every_frame():
    out = list(stream(_frames(50), _double))
    assert [frame.index for frame in out] == list(range(50))
    assert all(frame.rgb.shape == (4, 4, 3) for frame in out)
    assert all(int(frame.rgb[0, 0, 0]) == frame.index for frame in out)


def test_stream_runs_decode_upscale_and_consumer_side_by_side():
    """While the consumer still holds frame 0, the upscaler works on frame 1 and the decoder
    reads frame 2: all three stages at once. One after the other, neither could start."""
    decoding = [threading.Event() for _ in range(6)]
    upscaling = [threading.Event() for _ in range(6)]
    release = threading.Event()

    def frames():
        for index, frame in enumerate(_frames(6)):
            decoding[index].set()
            yield frame

    def upscale(rgb):
        index = int(rgb[0, 0, 0])
        upscaling[index].set()
        if index == 1:
            # Holds frame 1 until the consumer has seen the overlap.
            release.wait(10)
        return _double(rgb)

    seen = []
    try:
        for frame in stream(frames(), upscale):
            if frame.index == 0:
                assert upscaling[1].wait(10), "the upscaler waited for the consumer"
                assert decoding[2].wait(10), "the decoder waited for the upscaler"
                release.set()
            seen.append(frame.index)
    finally:
        release.set()
    assert seen == list(range(6))


def test_stream_bounds_the_frames_in_flight():
    decoded: list[int] = []
    consumed = 0
    worst = 0
    for frame in stream(_frames(60, log=decoded), _double, depth=2):
        consumed += 1
        time.sleep(0.005)
        worst = max(worst, len(decoded) - consumed)
        assert frame.index == consumed - 1
    # Two queues of two, one frame in each stage's hands, and the one being handed on.
    assert worst <= 2 * 2 + 3


def test_stream_hands_on_an_upscale_error():
    def broken(rgb):
        raise RuntimeError("the Neural Engine failed")

    with pytest.raises(RuntimeError, match="Neural Engine failed"):
        list(stream(_frames(5), broken))


def test_stream_stops_every_stage_on_cancel():
    cancel = threading.Event()
    decoded: list[int] = []
    received = 0
    with pytest.raises(InterruptedError):
        for _frame in stream(_frames(10_000, log=decoded), _double, cancel_event=cancel):
            received += 1
            if received == 3:
                cancel.set()
    time.sleep(0.2)
    settled = len(decoded)
    time.sleep(0.2)
    assert len(decoded) == settled < 100


class _FakeModel:
    architecture = "PULSE"
    scale = 2

    def __init__(self, *, whole=True, ready=True):
        self.whole, self.ready = whole, ready
        self.prepared = None
        self.active_unit = "CPU_AND_NE"
        self.calls = 0

    def prepare(self, tile_size, halo, frame=None):
        self.prepared = (tile_size, halo, frame)

    def whole_frame_shape(self, height, width, halo, *, expected_frames=None):
        return (height, width) if self.whole else None

    def prepare_whole_frame(self):
        return self.ready

    def __call__(self, image):
        self.calls += 1
        assert image.dtype == torch.float32 and image.shape[0] == 1
        return torch.nn.functional.interpolate(image, scale_factor=2, mode="nearest").half()


class _FakeAdapter:
    def __init__(self, model):
        self.model = model
        self.loaded = []

    def load(self, path, device, precision, *, coreml_units=()):
        self.loaded.append((path, device.type, precision, coreml_units))
        return SimpleNamespace(model=self.model), None


def test_upscaler_loads_one_whole_frame_neural_engine_program():
    from localsr.core.coreml_runtime import NEURAL_ENGINE

    model = _FakeModel()
    adapter = _FakeAdapter(model)
    upscaler = LiveUpscaler("ckpt.safetensors", LANDSCAPE_SHAPE, adapter=adapter)
    assert adapter.loaded == [("ckpt.safetensors", "mps", torch.float32, (NEURAL_ENGINE,))]
    assert model.prepared == (0, 0, LANDSCAPE_SHAPE)
    rgb = np.random.default_rng(0).integers(0, 256, (360, 640, 3), dtype=np.uint8)
    out = upscaler(rgb)
    assert out.shape == (720, 1280, 3) and out.dtype == np.uint8
    assert np.array_equal(out[::2, ::2], rgb)
    assert upscaler.unit == "CPU_AND_NE"


@pytest.mark.parametrize("model", [_FakeModel(whole=False), _FakeModel(ready=False)])
def test_upscaler_refuses_without_the_whole_frame_program(model):
    with pytest.raises(LiveVideoUnavailable, match="Neural Engine"):
        LiveUpscaler("ckpt.safetensors", LANDSCAPE_SHAPE, adapter=_FakeAdapter(model))


def test_upscaler_refuses_another_architecture_or_scale():
    other = _FakeModel()
    other.architecture = "SPAN"
    with pytest.raises(LiveVideoUnavailable):
        LiveUpscaler("ckpt.safetensors", LANDSCAPE_SHAPE, adapter=_FakeAdapter(other))
    four = _FakeModel()
    four.scale = 4
    with pytest.raises(LiveVideoUnavailable):
        LiveUpscaler("ckpt.safetensors", LANDSCAPE_SHAPE, adapter=_FakeAdapter(four))


def test_upscaler_refuses_a_frame_larger_than_its_program():
    upscaler = LiveUpscaler("ckpt.safetensors", LANDSCAPE_SHAPE, adapter=_FakeAdapter(_FakeModel()))
    with pytest.raises(LiveVideoUnavailable, match="1280×720"):
        upscaler(np.zeros((1080, 1920, 3), np.uint8))


def test_live_engine_is_the_preview_patch_face_of_the_model(monkeypatch, tmp_path):
    from localsr.core.video_engines import resolve_video_engine

    monkeypatch.setattr(live_video, "runtime_issue", lambda: None)
    built = []

    class Recording(LiveUpscaler):
        def __init__(self, checkpoint, shape, **kwargs):
            built.append((Path(checkpoint).name, shape))
            super().__init__(checkpoint, shape, adapter=_FakeAdapter(_FakeModel()), **kwargs)

    monkeypatch.setattr(live_video, "LiveUpscaler", Recording)
    engine_class = resolve_video_engine("live_ane")
    engine = engine_class(str(tmp_path), "mps", "fp16", model_id="localsr_live_x2_v1")
    frames = [np.zeros((40, 64, 3), np.uint8), np.zeros((40, 64, 3), np.uint8)]
    out = engine.process_frames(frames, resolution=80, batch_size=1)
    assert [frame.shape for frame in out] == [(80, 128, 3), (80, 128, 3)]
    assert built == [("2xLocalSRLive_PULSE-32x4.safetensors", LANDSCAPE_SHAPE)]
    engine.close()


def test_resolve_video_engine_says_why_off_apple_silicon(monkeypatch):
    from localsr.core.video_engines import TemporalEngineUnavailable, resolve_video_engine

    monkeypatch.setattr(live_video, "runtime_issue", lambda: video_engines.LIVE_NOT_APPLE_SILICON)
    with pytest.raises(TemporalEngineUnavailable, match="Apple silicon"):
        resolve_video_engine("live_ane")


def _psnr(first: np.ndarray, second: np.ndarray) -> float:
    error = np.mean((first.astype(np.float64) - second.astype(np.float64)) ** 2)
    return float("inf") if error == 0 else 10 * np.log10(255.0**2 / error)


@pytest.mark.skipif(
    live_video.runtime_issue() is not None or not torch.backends.mps.is_available(),
    reason="needs Core ML and the Apple GPU",
)
def test_live_upscaler_runs_a_real_720p_program_on_the_neural_engine(tmp_path, monkeypatch):
    from safetensors.torch import save_file

    from localsr.core import coreml_runtime
    from localsr.image_models.pulse.arch import PULSE

    monkeypatch.setenv(coreml_runtime.CACHE_ENV, str(tmp_path / "cache"))
    monkeypatch.delenv("LOCALSR_COREML_PULSE_WHOLE", raising=False)
    torch.manual_seed(0)
    reference = PULSE(dim=8, scale=2, n_blocks=1).eval()
    checkpoint = tmp_path / "student.safetensors"
    save_file(reference.state_dict(), str(checkpoint))
    live_rule = coreml_runtime.MEASURED_PULSE_WHOLE_FRAMES[1]
    # The rule is keyed to the published checkpoint's digest; this test model stands in for it.
    monkeypatch.setattr(
        coreml_runtime,
        "measured_whole_frame",
        lambda identity, shape: live_rule if tuple(shape) == LANDSCAPE_SHAPE else None,
    )
    upscaler = LiveUpscaler(checkpoint, LANDSCAPE_SHAPE, expected_frames=3)
    rgb = np.random.default_rng(1).integers(0, 256, (720, 1280, 3), dtype=np.uint8)
    out = upscaler(rgb)
    assert out.shape == (1440, 2560, 3)
    assert upscaler.unit == coreml_runtime.NEURAL_ENGINE
    with torch.no_grad():
        expected = to_uint8(reference(torch.from_numpy(rgb).permute(2, 0, 1)[None].float() / 255))
    assert _psnr(out, expected) > 45
    smaller = upscaler(rgb[:360, :640])
    assert smaller.shape == (720, 1280, 3)
    upscaler.close()


def test_no_preset_picks_live_and_only_the_apple_gpu_admits_it():
    from localsr.core.model_catalog import VIDEO_CATALOG_BY_ID
    from localsr.core.video_memory import preview_video_bundle

    live = VIDEO_CATALOG_BY_ID["localsr_live_x2_v1"]
    on_mac = preview_video_bundle(
        live,
        device_id="mps",
        video_engines=["spandrel_image", "live_ane"],
        total_ram_bytes=16 * 1024**3,
        free_ram_bytes=8 * 1024**3,
        target_resolution=1440,
    )
    assert on_mac.admitted and not on_mac.preset_eligible
    on_cuda = preview_video_bundle(
        live,
        device_id="cuda:0",
        video_engines=["spandrel_image", "live_ane"],
        total_gpu_bytes=24 * 1024**3,
        free_gpu_bytes=20 * 1024**3,
    )
    assert not on_cuda.admitted
    off = preview_video_bundle(live, device_id="mps", video_engines=["spandrel_image"])
    assert not off.admitted


def test_live_engine_has_a_name_in_status_text():
    from localsr.core.video_memory import temporal_engine_name

    assert temporal_engine_name("live_ane") == "Live ×2"
