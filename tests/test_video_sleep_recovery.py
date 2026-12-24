"""Tests for recovering video jobs when the computer sleeps mid-chunk.

Covers:
- Sleep clock helpers for macOS (CLOCK_MONOTONIC_RAW vs CLOCK_UPTIME_RAW),
  Linux (CLOCK_BOOTTIME vs CLOCK_MONOTONIC), and Windows
  (QueryInterruptTime / GetTickCount64 vs QueryUnbiasedInterruptTime).
- Temporal video jobs (FlashVSR MLX / Metal, CUDA, ROCm, Kandinsky VSR):
  1. Sleep gap + GPU interactivity error on chunk 3 of 6 -> rebuild + 1 retry -> completes all frames.
  2. Same error without a sleep gap -> no retry, today's failure path.
  3. Error again on retry -> plain sleep message (no error codes) + partial output kept.
- Frame-by-frame video jobs (MPS Metal, Windows DirectML DXGI_ERROR_DEVICE_REMOVED,
  Intel XPU UR_RESULT_ERROR_DEVICE_LOST, and CPU unchanged).
"""

from __future__ import annotations

import threading
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace

import av
import numpy as np
import pytest

import localsr.worker.server as server_module
from localsr.core.disk_space import failure_fields
from localsr.core.model_adapter import NormalizedModelInfo
from localsr.core.onnx_runtime import GpuDeviceLost
from localsr.core.video_io import VideoStageError, count_video_frames, decode_timed_frames
from localsr.core.video_pipeline import VideoJobConfig, run_video_job

METAL_INTERACTIVITY_ERROR = (
    "[METAL] Command buffer execution failed: "
    "kIOGPUCommandBufferCallbackErrorImpactingInteractivity (Impacting Interactivity)"
)
DIRECTML_DEVICE_REMOVED = "DML failed: DXGI_ERROR_DEVICE_REMOVED (0x887A0005)"
LINUX_CUDA_ERROR = "CUDA error: unknown error"
LINUX_ROCM_ERROR = "HIP error: unknown error"
INTEL_XPU_ERROR = "Native API failed. Native API returns: -997 (UR_RESULT_ERROR_DEVICE_LOST)"


def _make_video(
    path: Path, *, frames: int = 12, width: int = 32, height: int = 24, fps: float = 12.0
) -> Path:
    container = av.open(str(path), mode="w", format="mp4")
    stream = container.add_stream("libvpx-vp9", rate=Fraction(int(fps * 1000), 1000))
    stream.width = width
    stream.height = height
    stream.pix_fmt = "yuv420p"
    stream.options = {"crf": "20", "b": "0", "deadline": "realtime", "cpu-used": "8"}
    for idx in range(frames):
        rgb = np.full((height, width, 3), (idx * 20) % 256, dtype=np.uint8)
        rgb[:, :, 1] = 255 - (idx * 15) % 256
        frame = av.VideoFrame.from_ndarray(rgb, format="rgb24")
        for packet in stream.encode(frame):
            container.mux(packet)
    for packet in stream.encode():
        container.mux(packet)
    container.close()
    return path


class _ControllableClock:
    """Mutable (continuous, awake) clock pair for deterministic sleep simulation."""

    def __init__(self) -> None:
        self.continuous = 1000.0
        self.awake = 1000.0

    def advance(self, *, awake_seconds: float, sleep_seconds: float = 0.0) -> None:
        self.awake += awake_seconds
        self.continuous += awake_seconds + sleep_seconds


def _make_injected_os_detector(os_variant: str, clock: _ControllableClock):
    """Build a SleepDetector wired through the real OS-specific clock adapter."""
    from localsr.core.sleep_recovery import SleepDetector, make_os_clock_pair

    if os_variant == "darwin":
        clock_ids = {"CLOCK_MONOTONIC_RAW": 4, "CLOCK_UPTIME_RAW": 8}

        def fake_clock_gettime(cid: int) -> float:
            if cid == 4:
                return clock.continuous
            if cid == 8:
                return clock.awake
            raise ValueError(f"unexpected darwin clock id {cid}")

        cont, awake = make_os_clock_pair(
            "darwin", clock_gettime=fake_clock_gettime, clock_ids=clock_ids
        )
        return SleepDetector(continuous_clock=cont, awake_clock=awake, platform_name="darwin")

    if os_variant == "linux":
        clock_ids = {"CLOCK_BOOTTIME": 7, "CLOCK_MONOTONIC": 1}

        def fake_clock_gettime(cid: int) -> float:
            if cid == 7:
                return clock.continuous
            if cid == 1:
                return clock.awake
            raise ValueError(f"unexpected linux clock id {cid}")

        cont, awake = make_os_clock_pair(
            "linux", clock_gettime=fake_clock_gettime, clock_ids=clock_ids
        )
        return SleepDetector(continuous_clock=cont, awake_clock=awake, platform_name="linux")

    if os_variant == "win32":

        class FakeKernel32:
            def QueryInterruptTime(self, ptr) -> None:  # noqa: N802
                ptr._obj.value = int(round(clock.continuous * 10_000_000))

            def QueryUnbiasedInterruptTime(self, ptr) -> int:  # noqa: N802
                ptr._obj.value = int(round(clock.awake * 10_000_000))
                return 1

        cont, awake = make_os_clock_pair("win32", kernel32=FakeKernel32())
        return SleepDetector(continuous_clock=cont, awake_clock=awake, platform_name="win32")

    raise ValueError(f"unknown os_variant: {os_variant}")


def _patch_sleep_detector(monkeypatch, os_variant: str, clock: _ControllableClock) -> None:
    import localsr.core.sleep_recovery as sleep_recovery

    detector = _make_injected_os_detector(os_variant, clock)
    monkeypatch.setattr(sleep_recovery, "get_sleep_detector", lambda: detector)
    monkeypatch.setattr(sleep_recovery, "reset_gpu_after_sleep", lambda *a, **k: None)


def _expected_sleep_message(os_variant: str, *, saved_as: str | None = None) -> str:
    subject = "The Mac" if os_variant == "darwin" else "The computer"
    base = f"{subject} went to sleep while this video was processing (for example, the lid was closed)."
    # Bug hunt V7: the host shows no file for a failed job, so the message says where it is.
    if saved_as is None:
        return base
    return f"{base} The finished part is saved in the output folder as {saved_as}."


def _run_temporal_video(
    tmp_path: Path,
    monkeypatch,
    engine_factory,
    *,
    frames: int = 12,
    window: int = 2,
    overlap: int = 0,
    device: str = "mps",
    model_kind: str = "flashvsr",
    keep_partial: bool = False,
):
    source = _make_video(tmp_path / "source.mp4", frames=frames)
    output = tmp_path / "output.mp4"
    messages: list[object] = []
    monkeypatch.setattr(server_module, "send_message", messages.append)
    cancel = threading.Event()
    worker = SimpleNamespace(
        cancel_event=cancel,
        _emit_live_preview=lambda _: None,
        _keep_partial_for_job=lambda _job: keep_partial,
    )
    request = {
        "video_path": str(source),
        "output_video_path": str(output),
        "preview_enabled": False,
        "device": device,
        "precision": "bf16",
        "model_kind": model_kind,
        "temporal_window": window,
        "temporal_overlap": overlap,
        "container": "mp4",
        "video_codec": "vp9",
    }
    server_module.WorkerServer._run_temporal_video_job(worker, "job-sleep", request, engine_factory)
    return output, messages


# ---------------------------------------------------------------------------
# 1. OS clock helper tests (all three OS variants)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("os_variant", ["darwin", "linux", "win32"])
def test_sleep_detector_detects_sleep_gap_across_all_three_os_variants(os_variant: str):
    clock = _ControllableClock()
    detector = _make_injected_os_detector(os_variant, clock)

    # Long awake chunk (60s awake, 0s sleep) must NOT look like sleep.
    span_awake = detector.start()
    clock.advance(awake_seconds=60.0, sleep_seconds=0.0)
    assert span_awake.gap_seconds() < 0.01
    assert not span_awake.slept()

    # Short sleep (15s asleep, 0.2s awake) MUST be detected as sleep.
    span_slept = detector.start()
    clock.advance(awake_seconds=0.2, sleep_seconds=15.0)
    assert span_slept.gap_seconds() == pytest.approx(15.0, abs=0.01)
    assert span_slept.slept()


def test_windows_sleep_clock_falls_back_to_gettickcount64():
    from localsr.core.sleep_recovery import SleepDetector, make_os_clock_pair

    clock = _ControllableClock()

    class LegacyKernel32:
        def GetTickCount64(self) -> int:  # noqa: N802
            return int(round(clock.continuous * 1000))

        def QueryUnbiasedInterruptTime(self, ptr) -> int:  # noqa: N802
            ptr._obj.value = int(round(clock.awake * 10_000_000))
            return 1

    cont, awake = make_os_clock_pair("win32", kernel32=LegacyKernel32())
    detector = SleepDetector(continuous_clock=cont, awake_clock=awake, platform_name="win32")
    span = detector.start()
    clock.advance(awake_seconds=0.5, sleep_seconds=12.0)
    assert span.gap_seconds() == pytest.approx(12.0, abs=0.02)
    assert span.slept()


# ---------------------------------------------------------------------------
# 2. Fake Metal temporal video model: 6 chunks, interactivity error on chunk 3
#    Run with injected clocks for all three OS variants!
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("os_variant", ["darwin", "linux", "win32"])
def test_temporal_sleep_interactivity_error_on_chunk_3_recovers_with_one_retry(
    tmp_path: Path, monkeypatch, os_variant: str
):
    clock = _ControllableClock()
    _patch_sleep_detector(monkeypatch, os_variant, clock)

    state = {"factory_calls": 0, "chunks_seen": 0, "chunk3_attempts": 0, "closed": 0}

    class FakeMetalVideoModel:
        _backend = "mps"

        def process_frames(self, frames, **_kwargs):
            # Chunk 1 = calls 1, Chunk 2 = call 2, Chunk 3 = call 3 (fails once after sleep)
            chunk_number = state["chunks_seen"] + 1
            if chunk_number == 3:
                state["chunk3_attempts"] += 1
                if state["chunk3_attempts"] == 1:
                    clock.advance(awake_seconds=0.2, sleep_seconds=25.0)
                    raise RuntimeError(METAL_INTERACTIVITY_ERROR)
            clock.advance(awake_seconds=0.2, sleep_seconds=0.0)
            state["chunks_seen"] += 1
            return [np.ascontiguousarray(frame) for frame in frames]

        def close(self):
            state["closed"] += 1

    def factory(*_args, **_kwargs):
        state["factory_calls"] += 1
        return FakeMetalVideoModel()

    output, messages = _run_temporal_video(
        tmp_path, monkeypatch, factory, frames=12, window=2, overlap=0, device="mps"
    )

    assert state["factory_calls"] == 2  # initial load + 1 rebuild after sleep
    assert state["closed"] >= 2
    assert state["chunk3_attempts"] == 2  # failed once + 1 retry
    assert state["chunks_seen"] == 6  # all 6 chunks completed
    assert output.is_file()
    assert count_video_frames(str(output)) == 12
    assert any(type(m).__name__ == "VideoJobCompleted" for m in messages)
    log_texts = [getattr(m, "message", "") for m in messages if type(m).__name__ == "LogMessage"]
    assert any("sleep" in text.lower() and "continued" in text.lower() for text in log_texts)


@pytest.mark.parametrize("os_variant", ["darwin", "linux", "win32"])
def test_temporal_interactivity_error_without_sleep_does_not_retry(
    tmp_path: Path, monkeypatch, os_variant: str
):
    clock = _ControllableClock()
    _patch_sleep_detector(monkeypatch, os_variant, clock)

    state = {"factory_calls": 0, "chunks_seen": 0, "chunk3_attempts": 0}

    class FakeMetalVideoModel:
        _backend = "mps"

        def process_frames(self, frames, **_kwargs):
            chunk_number = state["chunks_seen"] + 1
            if chunk_number == 3:
                state["chunk3_attempts"] += 1
                clock.advance(awake_seconds=0.2, sleep_seconds=0.0)
                raise RuntimeError(METAL_INTERACTIVITY_ERROR)
            clock.advance(awake_seconds=0.2, sleep_seconds=0.0)
            state["chunks_seen"] += 1
            return [np.ascontiguousarray(frame) for frame in frames]

        def close(self):
            pass

    def factory(*_args, **_kwargs):
        state["factory_calls"] += 1
        return FakeMetalVideoModel()

    with pytest.raises(RuntimeError, match="Impacting Interactivity"):
        _run_temporal_video(
            tmp_path, monkeypatch, factory, frames=12, window=2, overlap=0, device="mps"
        )

    assert state["factory_calls"] == 1  # NO rebuild
    assert state["chunk3_attempts"] == 1  # NO retry
    assert not (tmp_path / "output.mp4").exists()


@pytest.mark.parametrize("os_variant", ["darwin", "linux", "win32"])
def test_temporal_sleep_retry_failure_stops_with_plain_message_and_keeps_partial(
    tmp_path: Path, monkeypatch, os_variant: str
):
    clock = _ControllableClock()
    _patch_sleep_detector(monkeypatch, os_variant, clock)

    state = {"factory_calls": 0, "chunks_seen": 0, "chunk3_attempts": 0}

    class AlwaysFailsChunk3MetalModel:
        _backend = "mps"

        def process_frames(self, frames, **_kwargs):
            chunk_number = state["chunks_seen"] + 1
            if chunk_number == 3:
                state["chunk3_attempts"] += 1
                if state["chunk3_attempts"] == 1:
                    clock.advance(awake_seconds=0.2, sleep_seconds=30.0)
                else:
                    clock.advance(awake_seconds=0.2, sleep_seconds=0.0)
                raise RuntimeError(METAL_INTERACTIVITY_ERROR)
            clock.advance(awake_seconds=0.2, sleep_seconds=0.0)
            state["chunks_seen"] += 1
            return [np.ascontiguousarray(frame) for frame in frames]

        def close(self):
            pass

    def factory(*_args, **_kwargs):
        state["factory_calls"] += 1
        return AlwaysFailsChunk3MetalModel()

    with pytest.raises(RuntimeError) as caught:
        _run_temporal_video(
            tmp_path, monkeypatch, factory, frames=12, window=2, overlap=0, device="mps"
        )

    partial_path = getattr(caught.value, "partial_output_path", None)
    assert partial_path is not None
    expected_msg = _expected_sleep_message(os_variant, saved_as=Path(partial_path).name)
    assert "_partial_" in expected_msg
    assert str(caught.value) == expected_msg
    assert "kIOGPU" not in str(caught.value)
    assert "Impacting Interactivity" not in str(caught.value)
    assert failure_fields(caught.value, str(tmp_path / "output.mp4"), video_request={}) == {
        "error_message": expected_msg
    }
    assert state["factory_calls"] == 2  # initial + 1 rebuild
    assert state["chunk3_attempts"] == 2  # initial + 1 retry, then stopped
    assert not (tmp_path / "output.mp4").exists()

    # Partial file from chunks 1 & 2 (4 frames) must be kept on disk.
    partial_path = getattr(caught.value, "partial_output_path", None)
    assert partial_path is not None
    assert Path(partial_path).is_file()
    assert count_video_frames(partial_path) == 4


# ---------------------------------------------------------------------------
# 3. Frame-by-frame video pipeline: DirectML, CUDA, ROCm, XPU, and CPU
# ---------------------------------------------------------------------------


class _FakeFrameEngine:
    """Minimal InferenceEngine stand-in for frame-by-frame video sleep tests."""

    def __init__(
        self,
        *,
        fail_on_frame: int,
        error_factory,
        clock: _ControllableClock,
        sleep_on_fail: float,
        fail_retry: bool = False,
    ):
        self.fail_on_frame = fail_on_frame
        self.error_factory = error_factory
        self.clock = clock
        self.sleep_on_fail = sleep_on_fail
        self.fail_retry = fail_retry
        self.load_calls = 0
        self.release_calls = 0
        self.frame_calls = 0
        self.target_attempts = 0
        self.notes: list[str] = []

    def load_model(self, *_args, **_kwargs):
        self.load_calls += 1

    def release_model(self, *_args, **_kwargs):
        self.release_calls += 1

    def switch_model(self, *_args, **_kwargs):
        pass

    def add_note(self, note: str) -> None:
        self.notes.append(note)

    def process_frame(self, img_tensor, model_info, **_kwargs):
        current = self.frame_calls
        if current == self.fail_on_frame:
            self.target_attempts += 1
            if self.target_attempts == 1:
                self.clock.advance(awake_seconds=0.1, sleep_seconds=self.sleep_on_fail)
                raise self.error_factory()
            if self.fail_retry:
                self.clock.advance(awake_seconds=0.1, sleep_seconds=0.0)
                raise self.error_factory()
        self.clock.advance(awake_seconds=0.1, sleep_seconds=0.0)
        self.frame_calls += 1
        return img_tensor.clamp(0, 1).mul(255).round().byte().numpy()


def _frame_job_config(source: Path, output: Path, *, device_str: str) -> VideoJobConfig:
    info = NormalizedModelInfo(
        architecture="SPAN",
        scale=1,
        in_channels=3,
        out_channels=3,
        half_supported=True,
        tiling_supported=True,
        size_requirements_min=1,
        size_requirements_mult=1,
        filename="fake-model.pth",
        warnings=[],
    )
    return VideoJobConfig(
        video_path=str(source),
        model_path="fake-model.pth",
        output_video_path=str(output),
        model_info=info,
        device_str=device_str,
        precision_str="fp32",
        tile_size=64,
        halo=4,
        safe_memory=True,
        container="mp4",
        video_codec="vp9",
    )


@pytest.mark.parametrize(
    ("os_variant", "device_str", "error_factory"),
    [
        ("win32", "directml:0", lambda: GpuDeviceLost(DIRECTML_DEVICE_REMOVED)),
        ("win32", "cuda:0", lambda: RuntimeError(LINUX_CUDA_ERROR)),
        ("linux", "cuda:0", lambda: RuntimeError(LINUX_CUDA_ERROR)),
        ("linux", "cuda:0", lambda: RuntimeError(LINUX_ROCM_ERROR)),
        ("linux", "xpu:0", lambda: RuntimeError(INTEL_XPU_ERROR)),
        ("darwin", "mps", lambda: RuntimeError(METAL_INTERACTIVITY_ERROR)),
    ],
)
def test_frame_by_frame_video_recovers_after_sleep_across_gpu_backends(
    tmp_path: Path, monkeypatch, os_variant: str, device_str: str, error_factory
):
    clock = _ControllableClock()
    _patch_sleep_detector(monkeypatch, os_variant, clock)
    source = _make_video(tmp_path / "source.mp4", frames=6)
    output = tmp_path / "output.mp4"
    engine = _FakeFrameEngine(
        fail_on_frame=2, error_factory=error_factory, clock=clock, sleep_on_fail=20.0
    )

    result = run_video_job(
        _frame_job_config(source, output, device_str=device_str),
        engine,  # type: ignore[arg-type]
        threading.Event(),
    )

    assert result.output_path == str(output)
    assert result.frames_processed == 6
    assert engine.release_calls >= 1
    assert engine.load_calls == 2  # initial load + 1 rebuild
    assert engine.target_attempts == 2
    assert len(list(decode_timed_frames(str(output)))) == 6


def test_frame_by_frame_directml_retry_failure_keeps_partial_and_plain_message(
    tmp_path: Path, monkeypatch
):
    clock = _ControllableClock()
    _patch_sleep_detector(monkeypatch, "win32", clock)
    source = _make_video(tmp_path / "source.mp4", frames=6)
    output = tmp_path / "output.mp4"
    engine = _FakeFrameEngine(
        fail_on_frame=2,
        error_factory=lambda: GpuDeviceLost(DIRECTML_DEVICE_REMOVED),
        clock=clock,
        sleep_on_fail=20.0,
        fail_retry=True,
    )

    with pytest.raises(RuntimeError) as caught:
        run_video_job(
            _frame_job_config(source, output, device_str="directml:0"),
            engine,  # type: ignore[arg-type]
            threading.Event(),
            keep_partial=lambda: False,
        )

    partial_path = getattr(caught.value, "partial_output_path", None)
    assert partial_path is not None
    expected = _expected_sleep_message("win32", saved_as=Path(partial_path).name)
    assert str(caught.value) == expected
    assert "887A0005" not in str(caught.value)
    assert "DXGI" not in str(caught.value)
    assert server_module._device_lost(caught.value) is True
    partial_path = getattr(caught.value, "partial_output_path", None)
    assert partial_path is not None and Path(partial_path).is_file()
    assert count_video_frames(partial_path) == 2


def test_cpu_video_job_never_retries_after_sleep(tmp_path: Path, monkeypatch):
    clock = _ControllableClock()
    _patch_sleep_detector(monkeypatch, "linux", clock)
    source = _make_video(tmp_path / "source.mp4", frames=6)
    output = tmp_path / "output.mp4"
    engine = _FakeFrameEngine(
        fail_on_frame=2,
        error_factory=lambda: RuntimeError("unexpected CPU failure"),
        clock=clock,
        sleep_on_fail=20.0,
    )

    with pytest.raises(RuntimeError, match="unexpected CPU failure"):
        run_video_job(
            _frame_job_config(source, output, device_str="cpu"),
            engine,  # type: ignore[arg-type]
            threading.Event(),
        )

    assert engine.load_calls == 1
    assert engine.target_attempts == 1


def test_frame_by_frame_directml_without_sleep_does_not_retry(tmp_path: Path, monkeypatch):
    clock = _ControllableClock()
    _patch_sleep_detector(monkeypatch, "win32", clock)
    source = _make_video(tmp_path / "source.mp4", frames=6)
    output = tmp_path / "output.mp4"
    engine = _FakeFrameEngine(
        fail_on_frame=2,
        error_factory=lambda: GpuDeviceLost(DIRECTML_DEVICE_REMOVED),
        clock=clock,
        sleep_on_fail=0.0,
    )

    with pytest.raises((GpuDeviceLost, VideoStageError)) as caught:
        run_video_job(
            _frame_job_config(source, output, device_str="directml:0"),
            engine,  # type: ignore[arg-type]
            threading.Event(),
        )

    assert server_module._device_lost(caught.value) is True
    assert engine.load_calls == 1
    assert engine.target_attempts == 1


def test_oom_error_is_not_retried_even_with_sleep_gap(tmp_path: Path, monkeypatch):
    clock = _ControllableClock()
    _patch_sleep_detector(monkeypatch, "darwin", clock)

    state = {"factory_calls": 0, "attempts": 0}

    class OomAfterSleepModel:
        _backend = "mps"

        def process_frames(self, frames, **_kwargs):
            state["attempts"] += 1
            clock.advance(awake_seconds=0.2, sleep_seconds=20.0)
            raise RuntimeError("MPS backend out of memory (MPS allocated: 12.00 GB)")

        def close(self):
            pass

    def factory(*_args, **_kwargs):
        state["factory_calls"] += 1
        return OomAfterSleepModel()

    with pytest.raises(RuntimeError):
        _run_temporal_video(
            tmp_path, monkeypatch, factory, frames=6, window=2, overlap=0, device="mps"
        )

    assert state["factory_calls"] == 1
    assert state["attempts"] == 1


def test_kandinsky_tail_preserved_across_sleep_rebuild(tmp_path: Path, monkeypatch):
    clock = _ControllableClock()
    _patch_sleep_detector(monkeypatch, "darwin", clock)

    state = {"factory_calls": 0, "chunks_seen": 0, "chunk2_attempts": 0, "tail_on_retry": None}

    class FakeKandinskyModel:
        blends_context = True
        max_temporal_overlap = 1

        def __init__(self) -> None:
            self._tail: list[np.ndarray] = []

        def process_frames(self, frames, *, temporal_overlap=0, **_kwargs):
            chunk_number = state["chunks_seen"] + 1
            if chunk_number == 2:
                state["chunk2_attempts"] += 1
                if state["chunk2_attempts"] == 1:
                    clock.advance(awake_seconds=0.2, sleep_seconds=20.0)
                    raise RuntimeError(METAL_INTERACTIVITY_ERROR)
                state["tail_on_retry"] = list(self._tail)
            clock.advance(awake_seconds=0.2, sleep_seconds=0.0)
            state["chunks_seen"] += 1
            out = [np.ascontiguousarray(frame) for frame in frames]
            if temporal_overlap:
                assert len(self._tail) >= temporal_overlap
            self._tail = out[-1:]
            return out

        def close(self):
            self._tail.clear()

    def factory(*_args, **_kwargs):
        state["factory_calls"] += 1
        return FakeKandinskyModel()

    output, messages = _run_temporal_video(
        tmp_path,
        monkeypatch,
        factory,
        frames=6,
        window=3,
        overlap=1,
        device="mps",
        model_kind="kandinsky_vsr",
    )

    assert state["factory_calls"] == 2
    assert state["chunk2_attempts"] == 2
    assert state["tail_on_retry"] is not None and len(state["tail_on_retry"]) == 1
    assert output.is_file()
    assert count_video_frames(str(output)) == 6
    assert any(type(m).__name__ == "VideoJobCompleted" for m in messages)
