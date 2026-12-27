"""Regression tests for lane 551 (hardware, GPU fallback, video/audio, image I/O)."""

from __future__ import annotations

import errno
import json
import os
import queue
import shutil
import signal
import struct
import subprocess
import sys
import threading
import time
import zlib
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace

import av
import numpy as np
import pytest
import tifffile
import torch
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]


def _require_ffmpeg() -> str:
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None:
        pytest.skip("ffmpeg binary not installed")
    return ffmpeg


# ---------------------------------------------------------------------------
# 1. Protocol & Hardware (Hunter 01 #1, Hunter 08 #1, Hunter 07 #1)
# ---------------------------------------------------------------------------


def test_capabilities_info_accepts_gpu_fallback_and_omits_when_none():
    from localsr.protocol.messages import CapabilitiesInfo

    fallback = {
        "route": "rocm",
        "reason": "init_failed",
        "device_name": "AMD Radeon RX 7900 XTX",
        "fallback_device_id": "directml:0",
    }
    report = {
        "system_ram_total": 16 * 1024**3,
        "system_ram_available": 8 * 1024**3,
        "devices": [{"id": "cpu", "name": "CPU", "type": "cpu"}],
        "gpu_fallback": fallback,
    }
    info = CapabilitiesInfo(**report)
    payload = json.loads(info.to_json())["data"]
    assert payload["gpu_fallback"] == fallback

    plain = CapabilitiesInfo(
        system_ram_total=16 * 1024**3,
        system_ram_available=8 * 1024**3,
        devices=[{"id": "cpu", "name": "CPU", "type": "cpu"}],
    )
    plain_payload = json.loads(plain.to_json())["data"]
    assert "gpu_fallback" not in plain_payload


@pytest.mark.parametrize(
    ("gpu_type", "gpu_id", "gpu_name"),
    [
        ("cuda", "cuda:0", "NVIDIA GeForce RTX 4070"),
        ("rocm", "cuda:0", "AMD Radeon RX 9060 XT (ROCm)"),
        ("mps", "mps", "Apple M1 Pro (Metal)"),
    ],
)
def test_select_automatic_device_exempts_cuda_rocm_mps_from_slower_igpu_filter(
    tmp_path, gpu_type, gpu_id, gpu_name
):
    from localsr.core import hardware
    from localsr.core.gpu_guard import CrashNotes

    devices = [
        {"id": gpu_id, "name": gpu_name, "type": gpu_type, "is_integrated": False},
        {
            "id": "directml:0",
            "name": "Intel UHD Graphics 770 (DirectML)",
            "type": "directml",
            "is_integrated": True,
        },
        {"id": "cpu", "name": "CPU", "type": "cpu"},
    ]
    verdicts = {
        "directml|intel uhd graphics 770|default": {
            "accepted": True,
            "device_id": "directml:0",
            "gpu_ms": 500.0,
            "cpu_ms": 100.0,
        }
    }
    choice = hardware.select_automatic_device(
        devices, verdicts=verdicts, crash_notes=CrashNotes(tmp_path)
    )
    assert choice["device_id"] == gpu_id
    assert choice["code"] == "picked"


def test_cuda_memory_info_uses_system_ram_for_integrated_apu(monkeypatch):
    from localsr.core import hardware

    assert hasattr(hardware, "cuda_memory_info")
    monkeypatch.setattr(hardware.torch.cuda, "is_available", lambda: True)
    monkeypatch.setattr(
        hardware.torch.cuda,
        "mem_get_info",
        lambda idx=0: (256 * 1024**2, 512 * 1024**2),
    )
    monkeypatch.setattr(
        hardware.torch.cuda,
        "get_device_properties",
        lambda idx=0: SimpleNamespace(is_integrated=True),
    )
    monkeypatch.setattr(hardware, "_system_memory", lambda: (32 * 1024**3, 20 * 1024**3))
    monkeypatch.setattr(hardware, "_system_pressure_snapshot", lambda *_: {})

    free, total = hardware.cuda_memory_info(0)
    assert total == 32 * 1024**3
    assert free == 10 * 1024**3

    snap = hardware.get_memory_snapshot("cuda:0")
    assert snap["device_total_memory"] == 32 * 1024**3
    assert snap["device_free_memory"] == 10 * 1024**3


# ---------------------------------------------------------------------------
# 2. SDR-to-HDR 3x3 elementwise multiply (Hunter 01 #3)
# ---------------------------------------------------------------------------


def test_sdr_to_hdr_display_light_avoids_tall_matmul(monkeypatch):
    from localsr.core import sdr_to_hdr

    conv = sdr_to_hdr.SdrToHdr(transfer="pq", device="cpu")
    rng = np.random.default_rng(42)
    rgb = rng.integers(0, 256, size=(64, 96, 3), dtype=np.uint8)
    expected = conv.display_light(rgb).clone()

    def forbid_matmul(*_args, **_kwargs):
        raise AssertionError("SdrToHdr.display_light must not invoke matmul/@")

    monkeypatch.setattr(torch.Tensor, "__matmul__", forbid_matmul)
    monkeypatch.setattr(torch, "matmul", forbid_matmul)
    monkeypatch.setattr(torch, "mm", forbid_matmul)

    actual = conv.display_light(rgb)
    assert torch.allclose(actual, expected, atol=1e-4, rtol=1e-5)


# ---------------------------------------------------------------------------
# 3. Child processes POSIX SIGTERM deadlock & Windows OSError (Sol #1, Hunter 03 #1)
# ---------------------------------------------------------------------------


def test_posix_sigterm_while_main_thread_in_popen_wait_does_not_deadlock(tmp_path):
    if os.name != "posix":
        return
    pid_file = tmp_path / "child.pid"
    script = tmp_path / "sleeper.sh"
    script.write_text(
        f"#!/bin/sh\necho $$ > '{pid_file}.tmp' && mv '{pid_file}.tmp' '{pid_file}'\nexec sleep 300\n",
        encoding="utf-8",
    )
    script.chmod(0o755)
    worker_code = (
        "import sys\n"
        "from localsr.core.child_processes import start, stop_children_on_termination\n"
        "stop_children_on_termination()\n"
        f"proc = start([{str(script)!r}])\n"
        "proc.wait()\n"
    )
    env = {**os.environ, "PYTHONPATH": str(ROOT / "src")}
    worker = subprocess.Popen([sys.executable, "-c", worker_code], env=env)
    child_pid = None
    try:
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            if pid_file.exists() and pid_file.read_text().strip():
                child_pid = int(pid_file.read_text().strip())
                break
            time.sleep(0.02)
        assert child_pid is not None, "child never wrote pid"
        # Give the worker a moment to enter proc.wait() holding _waitpid_lock.
        time.sleep(0.15)
        worker.send_signal(signal.SIGTERM)
        rc = worker.wait(timeout=4.0)
        assert rc == -signal.SIGTERM
    finally:
        if worker.poll() is None:
            worker.kill()
            worker.wait(timeout=2.0)
        if child_pid is not None:
            try:
                os.kill(child_pid, signal.SIGKILL)
            except ProcessLookupError:
                pass


def test_stop_process_suppresses_permission_error_and_stop_all_catches_subprocess_error(
    monkeypatch,
):
    from localsr.core import child_processes

    class FakeProc:
        def __init__(self):
            self.pid = 999999
            self.terminated = False

        def poll(self):
            return None

        def terminate(self):
            self.terminated = True
            raise PermissionError(errno.EACCES, "Access is denied")

        def wait(self, timeout=None):
            raise subprocess.TimeoutExpired(["x"], timeout or 1)

        def kill(self):
            raise PermissionError(errno.EACCES, "Access is denied")

    proc = FakeProc()
    # stop_process must not raise PermissionError on terminate/kill
    with pytest.raises(subprocess.TimeoutExpired):
        child_processes.stop_process(proc, grace=0.01)
    assert proc.terminated

    # stop_all must catch SubprocessError too
    monkeypatch.setattr(child_processes, "_running", {proc: SimpleNamespace()})
    monkeypatch.setattr(
        child_processes,
        "stop",
        lambda *_a, **_kw: (_ for _ in ()).throw(subprocess.TimeoutExpired(["x"], 1)),
    )
    child_processes.stop_all()


# ---------------------------------------------------------------------------
# 4. Live x2, overlap_iterator, Core ML, BiRefNet, ImageBatch, gfx906, GPU fallback
#    (Hunter 08 #2-#9, Hunter 01 #4, Hunter 03 #5)
# ---------------------------------------------------------------------------


def test_overlap_iterator_drains_final_item_and_error_after_worker_exit(monkeypatch):
    from localsr.core import hw_video

    real_queue_cls = queue.Queue

    class RacingQueue(real_queue_cls):
        """Simulates a get(timeout=...) raising queue.Empty right as the producer finishes."""

        def __init__(self, maxsize=0):
            super().__init__(maxsize=maxsize)
            self._injected_empty = False

        def get(self, block=True, timeout=None):
            if not self._injected_empty:
                # Wait briefly until producer has queued everything and finished.
                time.sleep(0.05)
                self._injected_empty = True
                raise queue.Empty()
            return super().get(block=block, timeout=timeout)

    monkeypatch.setattr(hw_video.queue, "Queue", RacingQueue)

    # Case 1: trailing item must not be truncated
    items = list(hw_video.overlap_iterator(iter([10, 20]), max_items=4))
    assert items == [10, 20]

    # Case 2: trailing exception must not be swallowed
    def failing():
        yield 1
        raise RuntimeError("producer exploded")

    with pytest.raises(RuntimeError, match="producer exploded"):
        list(hw_video.overlap_iterator(failing(), max_items=4))


def test_live_video_stream_mid_stream_consumer_error_stops_producers():
    from localsr.core import live_video

    decode_closed = threading.Event()
    pull_count = 0

    class Frame:
        def __init__(self, idx):
            self.idx = idx
            self.rgb = np.zeros((4, 4, 3), dtype=np.uint8)

        def with_pixels(self, rgb):
            return Frame(self.idx)

    def slow_frames():
        nonlocal pull_count
        try:
            for i in range(100):
                pull_count += 1
                yield Frame(i)
                time.sleep(0.01)
        finally:
            decode_closed.set()

    cancel = threading.Event()
    upscaled = live_video.stream(slow_frames(), lambda rgb: rgb, cancel_event=cancel, depth=2)
    first = next(upscaled)
    assert first.idx == 0
    upscaled.close()
    assert decode_closed.wait(timeout=2.0), "decode producer did not close on mid-stream close"
    assert not cancel.is_set()


def test_encode_video_closes_overlap_source_frames_on_early_exit(tmp_path, monkeypatch):
    from localsr.core import video_io

    closed = threading.Event()

    def tracked_overlap(items, **_kwargs):
        def gen():
            try:
                yield from items
            finally:
                closed.set()

        return gen()

    monkeypatch.setattr(video_io, "overlap_iterator", tracked_overlap)
    monkeypatch.setattr(video_io, "configured_encode_queue_depth", lambda *_a, **_kw: 2)

    bad_frame = np.zeros((4, 4, 3), dtype=np.uint8)
    with pytest.raises(video_io.VideoStageError):
        video_io._encode_video(
            iter([bad_frame, bad_frame]),
            str(tmp_path / "out.mkv"),
            fps=25.0,
            container_format="mkv",
            video_codec="ffv1",
            width=8,  # mismatch triggers error on first frame
            height=8,
        )
    assert closed.is_set()


def test_coreml_convert_exports_copy_on_caller_thread():
    from localsr.core.coreml_runtime import _CoreMLImage

    caller_tid = threading.get_ident()
    export_tids: list[int] = []
    compile_tids: list[int] = []

    class DummyProgram:
        shape = (64, 64)

        def ensure_compiled(self, raw, channels):
            compile_tids.append(threading.get_ident())

        def clear_timeouts(self, units):
            pass

    obj = _CoreMLImage.__new__(_CoreMLImage)
    obj.identity = "id"
    obj.input_channels = 3
    obj.units = ("ALL",)
    obj._export_copy = lambda: export_tids.append(threading.get_ident()) or "copied-model"

    def fake_bounded(unit, work, on_late):
        t = threading.Thread(target=work)
        t.start()
        t.join(timeout=5.0)

    obj._bounded = fake_bounded
    obj._convert({"program": DummyProgram()}, "ALL")
    assert export_tids == [caller_tid]
    assert len(compile_tids) == 1 and compile_tids[0] != caller_tid


def test_step_precision_respects_finest_mode_on_mps_birefnet():
    from localsr.worker.image_job import step_precision

    base = {"precision": "auto", "device": "mps"}
    assert step_precision("remove_background", {**base, "speed_mode": "balanced"}) == "fp16"
    assert step_precision("remove_background", {**base, "speed_mode": "finest"}) == "auto"


def test_image_batch_runner_propagates_speed_mode_and_restores_balanced(tmp_path, monkeypatch):
    from localsr.core import speed_modes
    from localsr.worker.image_batch import ImageBatchRunner

    seen_modes: list[str] = []

    class FakeEngine:
        def __init__(self):
            self.speed_mode = speed_modes.BALANCED
            self.neural_engine_enabled = True
            self.status_callback = None
            self.active_model = SimpleNamespace()  # no batch_lanes -> returns remaining

        def release_models_except(self, keep):
            pass

        def take_notes(self):
            return []

        def load_model(self, *args, **kwargs):
            seen_modes.append(self.speed_mode)

    engine = FakeEngine()
    runner = ImageBatchRunner(
        engine=engine,
        model_adapter=SimpleNamespace(status_callback=None),
        cancel_event=threading.Event(),
        emit=lambda _msg: None,
        emit_preview=lambda _pkt: None,
        preview_factory=lambda *a, **k: None,
        keep_partial=lambda _jid: False,
    )
    info = SimpleNamespace(architecture="SPAN", scale=2)
    monkeypatch.setattr(runner, "_plan", lambda _jobs: info)
    monkeypatch.setattr(runner, "_encoders_that_fit", lambda _jobs, _info: [])
    jobs = [
        {
            "job_id": "j1",
            "image_path": str(tmp_path / "a.png"),
            "output_path": str(tmp_path / "a_out.png"),
            "output_format": "png",
            "model_path": str(tmp_path / "m.pth"),
            "device": "cpu",
            "precision": "auto",
            "safe_memory": False,
            "halo": 8,
            "speed_mode": "faster",
        },
        {
            "job_id": "j2",
            "image_path": str(tmp_path / "b.png"),
            "output_path": str(tmp_path / "b_out.png"),
            "output_format": "png",
            "model_path": str(tmp_path / "m.pth"),
            "device": "cpu",
            "precision": "auto",
            "safe_memory": False,
            "halo": 8,
            "speed_mode": "faster",
        },
    ]
    runner.run(jobs)
    assert seen_modes == [speed_modes.FASTER]
    assert engine.speed_mode == speed_modes.BALANCED


def test_gfx906_models_for_prepare_request_checks_model_kind():
    from localsr.worker.server import WorkerServer

    server = WorkerServer.__new__(WorkerServer)
    server._model_token_for_path = lambda _p: "real_esrgan"
    dev, models = server._gfx906_models_for_request(
        "prepare_request", {"device": "cuda:0", "model_kind": "flashvsr", "model_path": "/a/b.pth"}
    )
    assert dev == "cuda:0"
    assert models == ["flashvsr"]

    dev2, models2 = server._gfx906_models_for_request(
        "prepare_request", {"device": "cuda:0", "model_kind": "seedvr2", "model_path": "/a/b.pth"}
    )
    assert dev2 == "cuda:0"
    assert models2 == ["seedvr2"]


def test_route_failure_passes_sticky_and_uses_job_route_when_unmatched(monkeypatch, tmp_path):
    from localsr.core import gpu_fallback
    from localsr.core.inference import InferenceEngine

    monkeypatch.setenv("LOCALSR_ONNX_GATE_CACHE", str(tmp_path))
    monkeypatch.setattr(gpu_fallback, "applies", lambda: True)
    monkeypatch.setattr(
        gpu_fallback, "job_route", lambda dev_id: "rocm" if dev_id.startswith("cuda:") else None
    )

    recorded: list[dict] = []

    def fake_record(route, device_id, name, error, *, driver=None, sticky=None):
        recorded.append({"route": route, "device_id": device_id, "sticky": sticky})
        return True

    monkeypatch.setattr(gpu_fallback, "record_runtime_failure", fake_record)

    engine = InferenceEngine.__new__(InferenceEngine)
    engine._torch_route = True
    engine._active_path = "m"
    engine._loaded_models = {}
    engine._loaded_backend_ids = {"m": "cuda:0"}
    engine.available_devices = []  # unmatched -> must fall back to job_route("cuda:0") -> "rocm"

    err = RuntimeError("UR_RESULT_ERROR_PROGRAM_BUILD_FAILURE")
    failure = engine._route_failure(torch.device("cuda:0"), err)
    assert isinstance(failure, gpu_fallback.RouteFailure)
    assert len(recorded) == 1
    assert recorded[0]["route"] == "rocm"
    assert callable(recorded[0]["sticky"])
    assert recorded[0]["sticky"](err) is True


def test_load_model_automatic_crash_skips_crashed_onnx_device(monkeypatch, tmp_path):
    from localsr.core import gpu_guard
    from localsr.core.inference import InferenceEngine

    monkeypatch.setenv("LOCALSR_ONNX_GATE_CACHE", str(tmp_path))
    monkeypatch.setattr(gpu_guard, "_CRASHED", {})
    monkeypatch.setattr(gpu_guard, "_CRASHED_RECORDS", {})
    notes = gpu_guard.CrashNotes(tmp_path)
    notes.record_device_crash("directml:0", "crash", device_name="Broken GPU", driver="")

    engine = InferenceEngine(model_adapter=SimpleNamespace())
    engine.automatic_device = True
    engine.available_devices = [
        {"id": "directml:0", "name": "Broken GPU", "type": "directml"},
        {"id": "directml:1", "name": "Good GPU", "type": "directml"},
        {"id": "cpu", "name": "CPU", "type": "cpu"},
    ]

    picked_devices: list[str] = []

    def fake_adapter_load(path, device, precision, **kwargs):
        picked_devices.append(
            str(kwargs.get("onnx_route").device_id if kwargs.get("onnx_route") else device)
        )
        return SimpleNamespace(), None

    engine.model_adapter = SimpleNamespace(load=fake_adapter_load)
    model_path = tmp_path / "dummy.pth"
    model_path.write_bytes(b"123")
    info = SimpleNamespace(architecture="SPAN", scale=2, half_supported=False, safe_memory=False)
    monkeypatch.setattr(
        "localsr.core.inference._onnx_route",
        lambda dev: (
            SimpleNamespace(
                device_id=dev,
                provider="DmlExecutionProvider",
                kind="GPU",
                adapter_identity="",
            )
            if dev.startswith("directml:")
            else None
        ),
    )
    engine.load_model(str(model_path), "directml:0", "fp32", info, safe_memory=False)
    assert picked_devices == ["directml:1"]


def test_server_resolves_queued_automatic_device_after_crash(monkeypatch, tmp_path):
    from localsr.core import gpu_guard
    from localsr.worker.server import WorkerServer

    monkeypatch.setenv("LOCALSR_ONNX_GATE_CACHE", str(tmp_path))
    monkeypatch.setattr(gpu_guard, "_CRASHED", {})
    monkeypatch.setattr(gpu_guard, "_CRASHED_RECORDS", {})
    notes = gpu_guard.CrashNotes(tmp_path)
    notes.record_device_crash("cuda:0", "crash", device_name="Bad GPU", driver="")

    server = WorkerServer.__new__(WorkerServer)
    server._engine = SimpleNamespace(
        available_devices=[
            {"id": "cuda:0", "name": "Bad GPU", "type": "rocm"},
            {"id": "directml:0", "name": "Bad GPU (DirectML)", "type": "directml"},
            {"id": "cpu", "name": "CPU", "type": "cpu"},
        ],
        active_backend_id="cuda:0",
    )
    server.last_capabilities = {"devices": server._engine.available_devices}

    assert hasattr(server, "_resolve_automatic_request_device")
    resolved = server._resolve_automatic_request_device(
        {"device": "cuda:0", "automatic_device": True}
    )
    assert resolved["device"] == "directml:0"
    manual = server._resolve_automatic_request_device(
        {"device": "cuda:0", "automatic_device": False}
    )
    assert manual["device"] == "cuda:0"


# ---------------------------------------------------------------------------
# 5. Video / Audio / Media Codecs / System Codecs (Hunter 02 #1-#7, Hunter 01 #2A/2B, Sol #2-#4)
# ---------------------------------------------------------------------------


def test_vfr_sub_millisecond_pts_collision_clamped_in_picture_stream(tmp_path):
    from localsr.core import video_io
    from localsr.core.video_io import TimedVideoFrame

    # 3600/90000 = 40.000ms, 3601/90000 = 40.011ms -> both round to 40ms
    tb = Fraction(1, 90000)
    rgb = np.zeros((16, 16, 3), dtype=np.uint8)
    frames = [
        TimedVideoFrame(0, rgb, Fraction(0, 90000), Fraction(3600, 90000), tb),
        TimedVideoFrame(1, rgb, Fraction(3600, 90000), Fraction(1, 90000), tb),
        TimedVideoFrame(2, rgb, Fraction(3601, 90000), Fraction(3600, 90000), tb),
    ]
    recorded_stamps: list[int] = []

    class FakeSystem:
        label = "macOS"

        def encode_frames(self, scheduled_frames, out_path, **_kw):
            for f in scheduled_frames:
                recorded_stamps.append(int(f.timestamp * 1000))
            Path(out_path).write_bytes(b"ok")

    dest = tmp_path / "out.mp4"
    video_io._system_picture_stream_export(
        iter(frames),
        dest,
        system=FakeSystem(),
        video_codec="hevc",
        container_format="mp4",
        crf=20,
        fps=25.0,
        width=16,
        height=16,
        hdr_format="",
        hdr_metadata=None,
        video_bit_depth=10,
        preserve_timing=True,
        sdr_bt709=False,
        sdr_color=None,
        cancel_event=None,
        temporary_directory=str(tmp_path),
        stage_callback=None,
    )
    assert recorded_stamps == [0, 40, 41]


def test_needs_audio_transcode_rejects_mkv_unsupported_pcm(tmp_path):
    from localsr.core.video_audio import needs_audio_transcode

    # Create a real WAV/MOV with pcm_mulaw which audio_copy_allowed("pcm_mulaw", "mkv") says True
    # for, but stream_copy_supported(stream, "mkv") is False.
    wav_path = tmp_path / "mulaw.wav"
    ffmpeg = _require_ffmpeg()
    subprocess.run(
        [
            ffmpeg,
            "-y",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=0.2",
            "-c:a",
            "pcm_mulaw",
            str(wav_path),
        ],
        check=True,
    )
    with av.open(str(wav_path)) as c:
        stream = c.streams.audio[0]
        assert needs_audio_transcode(stream, "mkv") is True


def test_external_export_forwards_keep_partial_to_picture_stream_and_master(tmp_path, monkeypatch):
    from localsr.core import video_io

    seen_picture_keep: list[object] = []
    seen_master_keep: list[object] = []

    def fake_pic(*args, **kwargs):
        seen_picture_keep.append(kwargs.get("keep_partial"))
        return str(tmp_path / "pic.mp4")

    def fake_master(*args, **kwargs):
        seen_master_keep.append(kwargs.get("keep_partial"))
        return str(tmp_path / "master.mp4")

    monkeypatch.setattr(video_io, "streams_to_system", lambda *a, **k: False)
    monkeypatch.setattr(video_io, "_system_picture_stream_export", fake_pic)
    monkeypatch.setattr(video_io, "_master_export", fake_master)
    monkeypatch.setattr(video_io, "_user_stream_provider", lambda *a, **k: None)

    kp = lambda: True  # noqa: E731
    bridge = SimpleNamespace(system=SimpleNamespace(name="macOS system codecs"))

    # Native picture route
    monkeypatch.setattr(video_io, "_streams_to_system_pictures", lambda *a, **k: True)
    video_io._external_export(
        iter([]),
        tmp_path / "out1.mp4",
        video_codec="hevc",
        container_format="mp4",
        crf=20,
        external_ffmpeg=bridge,
        stage_callback=None,
        hdr_format="",
        width=64,
        height=64,
        fps=25.0,
        cancel_event=None,
        temporary_directory=str(tmp_path),
        stream_to_system=True,
        keep_partial=kp,
    )
    assert seen_picture_keep == [kp]

    # Master route
    monkeypatch.setattr(video_io, "_streams_to_system_pictures", lambda *a, **k: False)
    video_io._external_export(
        iter([]),
        tmp_path / "out2.mp4",
        video_codec="hevc",
        container_format="mp4",
        crf=20,
        external_ffmpeg=bridge,
        stage_callback=None,
        hdr_format="",
        width=64,
        height=64,
        fps=25.0,
        cancel_event=None,
        temporary_directory=str(tmp_path),
        stream_to_system=True,
        keep_partial=kp,
    )
    assert seen_master_keep == [kp]


def test_system_stream_export_passes_first_origin_start_seconds(tmp_path):
    from localsr.core import video_io
    from localsr.core.video_io import TimedVideoFrame

    audio_mkv = tmp_path / "audio_only.mkv"
    ffmpeg = _require_ffmpeg()
    subprocess.run(
        [
            ffmpeg,
            "-y",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=0.3",
            "-c:a",
            "flac",
            str(audio_mkv),
        ],
        check=True,
    )
    seen_start: list[object] = []

    class FakeSystem:
        label = "macOS"
        muxes_soundtracks = False

        def wav_layout(self, rate, channels):
            return "mono" if channels == 1 else "stereo"

        def _master_audios_with_languages(self, source, wav, cancel, **kwargs):
            seen_start.append(kwargs.get("start_seconds"))
            Path(wav).write_bytes(b"RIFF")
            return [(0, Path(wav), "eng")]

        def encode_frames(self, frames_iter, out_path, **_kw):
            for _ in frames_iter:
                pass
            Path(out_path).write_bytes(b"mp4data")

    rgb = np.zeros((16, 16, 3), dtype=np.uint8)
    tb = Fraction(1, 25)
    frames = [
        TimedVideoFrame(0, rgb, Fraction(5, 1), Fraction(1, 25), tb),
        TimedVideoFrame(1, rgb, Fraction(126, 25), Fraction(1, 25), tb),
    ]
    video_io._system_stream_export(
        iter(frames),
        tmp_path / "out.mp4",
        system=FakeSystem(),
        video_codec="h264",
        container_format="mp4",
        crf=20,
        fps=25.0,
        audio_source=str(audio_mkv),
        cancel_event=None,
        temporary_directory=str(tmp_path),
        keep_partial=False,
    )
    assert seen_start == [Fraction(5, 1)]


def test_decode_audio_stream_bounds_delayed_silence_padding_and_checks_cancel(tmp_path):
    from localsr.core.system_codecs import SystemCodecs

    # Create an audio track delayed by +100 seconds
    delayed = tmp_path / "delayed.mkv"
    ffmpeg = _require_ffmpeg()
    subprocess.run(
        [
            ffmpeg,
            "-y",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=0.2",
            "-af",
            "asetpts=PTS+100/TB",
            "-c:a",
            "flac",
            str(delayed),
        ],
        check=True,
    )
    # Verify chunked padding: no single writeframes call allocates > 2 MiB
    from localsr.core import system_codecs as sc_mod

    max_chunk = 0
    orig_writeframes = sc_mod._WavWriter.writeframes

    def spy_writeframes(self, data):
        nonlocal max_chunk
        max_chunk = max(max_chunk, len(data))
        return orig_writeframes(self, data)

    sc_mod._WavWriter.writeframes = spy_writeframes
    try:
        # 10s delay with 15s max_seconds => 10s * 48000 * 2 = 960_000 bytes; use 30s delay => 2.88 MB
        out3 = SystemCodecs._decode_audio_stream(
            delayed,
            0,
            tmp_path / "out3.wav",
            Fraction(0),
            cancel_event=None,
            max_seconds=30.0,
        )
        assert out3 is None or max_chunk <= 2 * 1024 * 1024
        # Specifically for delayed=+100s with max_seconds=30.0, track starts beyond video end so out3 is None
        assert out3 is None
    finally:
        sc_mod._WavWriter.writeframes = orig_writeframes

    # Even without max_seconds, cancellation interrupts chunked padding
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(InterruptedError):
        SystemCodecs._decode_audio_stream(
            delayed,
            0,
            tmp_path / "out2.wav",
            Fraction(0),
            cancel_event=cancel,
        )


def test_undecodable_dts_and_wma_rejected_for_mp4_and_mov(tmp_path, monkeypatch):
    from localsr.core import media_codecs

    ffmpeg = _require_ffmpeg()
    # Create real DTS-in-MKV and WMA-in-ASF files and simulate undecodable streams (codec_context=None)
    dts_path = tmp_path / "dts.mkv"
    subprocess.run(
        [
            ffmpeg,
            "-y",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=0.2",
            "-c:a",
            "dca",
            "-strict",
            "-2",
            str(dts_path),
        ],
        check=True,
    )
    wma_path = tmp_path / "wma.asf"
    subprocess.run(
        [
            ffmpeg,
            "-y",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=0.2",
            "-c:a",
            "wmav2",
            str(wma_path),
        ],
        check=True,
    )
    monkeypatch.setattr(media_codecs, "stream_decodable", lambda _s: False)
    with av.open(str(dts_path)) as c:
        s = c.streams.audio[0]
        assert not media_codecs.native_player_audio_copy_supported(s, "mp4")
        assert not media_codecs.native_player_audio_copy_supported(s, "mov")
        assert not media_codecs.audio_stream_usable(s, "mp4")
        assert not media_codecs.audio_stream_usable(s, "mov")
    with av.open(str(wma_path)) as c:
        s = c.streams.audio[0]
        assert not media_codecs.native_player_audio_copy_supported(s, "mp4")
        assert not media_codecs.native_player_audio_copy_supported(s, "mov")
        assert not media_codecs.audio_stream_usable(s, "mov")


def test_master_soundtrack_and_media_bridge_preserve_24bit_pcm_in_mov(tmp_path):
    from localsr.core.system_codecs import SystemCodecs
    from localsr.core.video_io import _MasterSoundtrack

    ffmpeg = _require_ffmpeg()
    # Source with 24-bit PCM audio in MOV/MKV
    src = tmp_path / "pcm24.mkv"
    subprocess.run(
        [
            ffmpeg,
            "-y",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=blue:s=32x32:r=25:d=0.4",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=0.4",
            "-c:v",
            "ffv1",
            "-c:a",
            "pcm_s24le",
            str(src),
        ],
        check=True,
    )
    pic = tmp_path / "pic.mov"
    subprocess.run(
        [
            ffmpeg,
            "-y",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=blue:s=32x32:r=25:d=0.4",
            "-c:v",
            "prores_ks",
            "-profile:v",
            "3",
            str(pic),
        ],
        check=True,
    )
    mux_called: list[bool] = []

    class FakeHelper(SystemCodecs):
        def mux_soundtracks(self, *args, **kwargs):
            mux_called.append(True)
            raise AssertionError("Should copy 24-bit PCM natively into MOV without AAC re-encode")

    dest = tmp_path / "out.mov"
    added = _MasterSoundtrack(
        audio_source=str(src),
        subtitle_source=None,
        copy_audio=True,
        reencode_audio=False,
        source_start_seconds=0.0,
        warning_callback=None,
        note_callback=None,
    ).add_to(
        FakeHelper("/nonexistent", 5),
        pic,
        dest,
        schedule=[(0, 40), (360, 40)],
        start_seconds=0.0,
        container_format="mov",
        cancel_event=None,
        temporary_directory=str(tmp_path),
    )
    assert added
    assert mux_called == []
    with av.open(str(dest)) as out:
        assert out.streams.audio[0].codec_context.name == "pcm_s24le"


def test_partial_stop_never_transcodes_native_mp4_alac_to_opus(tmp_path):
    from localsr.core.video_io import _remux_source_streams

    ffmpeg = _require_ffmpeg()
    video = tmp_path / "vid.mp4"
    src = tmp_path / "alac.mov"
    subprocess.run(
        [
            ffmpeg,
            "-y",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=green:s=32x32:r=25:d=0.4",
            "-c:v",
            "libx264",
            str(video),
        ],
        check=True,
    )
    subprocess.run(
        [
            ffmpeg,
            "-y",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=1.0",
            "-c:a",
            "alac",
            str(src),
        ],
        check=True,
    )
    out = tmp_path / "out.mp4"
    copied = _remux_source_streams(
        video,
        src,
        out,
        container_format="mp4",
        force_audio_transcode=True,
        cut_packet_durations=True,
    )
    assert copied
    with av.open(str(out)) as res:
        assert res.streams.audio[0].codec_context.name == "alac"


def test_system_stream_export_disk_full_remux_fallback_keeps_video(tmp_path, monkeypatch):
    from localsr.core import video_io
    from localsr.core.video_io import TimedVideoFrame

    ffmpeg = _require_ffmpeg()
    audio_src = tmp_path / "tone.mp4"
    subprocess.run(
        [
            ffmpeg,
            "-y",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=0.3",
            "-c:a",
            "aac",
            str(audio_src),
        ],
        check=True,
    )

    class FakeSystem:
        label = "macOS"
        muxes_soundtracks = True

        def encode_frames(self, frames_iter, out_path, **_kw):
            for _ in frames_iter:
                pass
            Path(out_path).write_bytes(b"encoded-video-bytes")

    def fail_enospc(*args, **kwargs):
        raise video_io.VideoStageError("audio/subtitle remux", "disk full") from OSError(
            errno.ENOSPC, "No space left on device"
        )

    monkeypatch.setattr(video_io, "_remux_source_streams", fail_enospc)
    notes: list[str] = []
    rgb = np.zeros((16, 16, 3), dtype=np.uint8)
    tb = Fraction(1, 25)
    dest = tmp_path / "out.mp4"
    written = video_io._system_stream_export(
        iter([TimedVideoFrame(0, rgb, Fraction(0), tb, tb)]),
        dest,
        system=FakeSystem(),
        video_codec="h264",
        container_format="mp4",
        crf=20,
        fps=25.0,
        audio_source=str(audio_src),
        cancel_event=None,
        temporary_directory=str(tmp_path),
        keep_partial=True,
        note_callback=notes.append,
    )
    assert Path(written).read_bytes() == b"encoded-video-bytes"
    assert any("ran out of room" in n for n in notes)


def test_remux_shifts_negative_cts_for_short_bframe_hevc_clip(tmp_path, monkeypatch):
    from localsr.core import video_io
    from localsr.core.video_io import _remux_source_streams

    ffmpeg = _require_ffmpeg()
    vid = tmp_path / "short_hevc.mp4"
    encoder = "hevc_videotoolbox" if sys.platform == "darwin" else "libx264"
    subprocess.run(
        [
            ffmpeg,
            "-y",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=s=64x64:r=25:d=0.16",
            "-frames:v",
            "4",
            "-c:v",
            encoder,
            "-bf",
            "2",
            str(vid),
        ],
        check=True,
    )
    audio = tmp_path / "a.mp4"
    subprocess.run(
        [
            ffmpeg,
            "-y",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=0.2",
            "-c:a",
            "aac",
            str(audio),
        ],
        check=True,
    )
    # Inject pts < dts on demuxed packets of vid (matching 3-5 frame VideoToolbox HEVC clips)
    real_open = video_io.av.open

    class ShiftingContainer:
        def __init__(self, inner):
            self._inner = inner

        def __getattr__(self, name):
            return getattr(self._inner, name)

        def demux(self, *streams):
            for pkt in self._inner.demux(*streams):
                if pkt.stream.type == "video" and pkt.pts is not None and pkt.dts is not None:
                    # Keep DTS strictly monotonic while making pts < dts on B-frames
                    pkt.dts = pkt.dts + 2000
                yield pkt

        def close(self):
            return self._inner.close()

    def patched_open(path, *args, **kwargs):
        c = real_open(path, *args, **kwargs)
        if str(path) == str(vid):
            return ShiftingContainer(c)
        return c

    monkeypatch.setattr(video_io.av, "open", patched_open)
    out = tmp_path / "remuxed.mp4"
    copied = _remux_source_streams(vid, audio, out, container_format="mp4")
    assert copied and out.is_file()


def test_matroska_master_drops_aac_priming_packets(tmp_path):
    from localsr.core.video_io import _encode_video

    ffmpeg = _require_ffmpeg()
    # Create MP4 with AAC (which has a negative-PTS priming packet at -1024 samples)
    src = tmp_path / "aac_src.mp4"
    subprocess.run(
        [
            ffmpeg,
            "-y",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=48000:duration=0.5",
            "-c:a",
            "aac",
            str(src),
        ],
        check=True,
    )
    with av.open(str(src)) as c:
        priming = [p for p in c.demux(c.streams.audio[0]) if p.pts is not None and p.pts < 0]
    assert priming, "fixture must have negative-PTS AAC priming packet"

    master = tmp_path / "master.mkv"
    rgb = np.zeros((16, 16, 3), dtype=np.uint8)
    _encode_video(
        iter([rgb, rgb, rgb, rgb]),
        str(master),
        fps=25.0,
        container_format="mkv",
        video_codec="ffv1",
        width=16,
        height=16,
        audio_source=str(src),
        replace_existing=True,
    )
    with av.open(str(master)) as c:
        v_first = next(p for p in c.demux(c.streams.video[0]) if p.pts is not None)
        # Video PTS must start at 0, not shifted forward by ~21ms priming packet
        assert float(v_first.pts * v_first.time_base) == pytest.approx(0.0, abs=0.002)


def test_audio_for_route_passes_per_stream_copy_flags(tmp_path, monkeypatch):
    from localsr.core import external_ffmpeg as user_ffmpeg
    from localsr.core import video_io

    ffmpeg = _require_ffmpeg()
    # Mixed MOV: track 0 = AAC (native), track 1 = pcm_f32be (MKV-unsupported)
    mixed = tmp_path / "mixed.mov"
    subprocess.run(
        [
            ffmpeg,
            "-y",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=0.2",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=880:duration=0.2",
            "-map",
            "0:a",
            "-map",
            "1:a",
            "-c:a:0",
            "aac",
            "-c:a:1",
            "pcm_f32be",
            str(mixed),
        ],
        check=True,
    )
    seen_flags: list[object] = []
    real_inter = user_ffmpeg._intermediate_arguments

    def spy_inter(*args, **kwargs):
        seen_flags.append(kwargs.get("audio_copy_flags"))
        return real_inter(*args, **kwargs)

    monkeypatch.setattr(user_ffmpeg, "_intermediate_arguments", spy_inter)
    ff = user_ffmpeg.load_external_ffmpeg(ffmpeg)
    with video_io._audio_for_route(
        str(mixed),
        "mkv",
        ff,
        temporary_directory=str(tmp_path),
        cancel_event=None,
        delivery_container="mov",
    ) as converted:
        with av.open(str(converted)) as c:
            assert c.streams.audio[0].codec_context.name == "aac"
            assert c.streams.audio[1].codec_context.name == "flac"
    assert seen_flags == [[True, False]]


# ---------------------------------------------------------------------------
# 6. MP4 language bounds, Image I/O, Benchmark v4, Image job/batch
#    (Hunter 12 #1, #2, #3, #7, #8; Hunter 09 #1, #2, #3, #4, #5)
# ---------------------------------------------------------------------------


def test_mp4_language_bounds_checks_short_and_empty_mdhd_and_hdlr(tmp_path):
    from localsr.core.mp4_language import set_audio_languages, set_track_languages

    def box(kind: bytes, payload: bytes) -> bytes:
        return struct.pack(">I4s", 8 + len(payload), kind) + payload

    # Empty mdhd (0 payload bytes) must not raise IndexError
    empty_mdhd = box(
        b"moov", box(b"trak", box(b"mdia", box(b"hdlr", b"\x00" * 8 + b"soun") + box(b"mdhd", b"")))
    )
    p1 = tmp_path / "empty_mdhd.mp4"
    p1.write_bytes(empty_mdhd)
    assert set_audio_languages(p1, ["eng"]) == 0
    assert p1.stat().st_size == len(empty_mdhd)

    # Short mdhd (v0 with only 4 payload bytes) must not write past EOF
    short_mdhd = box(
        b"moov",
        box(
            b"trak",
            box(b"mdia", box(b"hdlr", b"\x00" * 8 + b"soun") + box(b"mdhd", b"\x00\x00\x00\x00")),
        ),
    )
    p2 = tmp_path / "short_mdhd.mp4"
    p2.write_bytes(short_mdhd)
    assert set_track_languages(p2, ["eng"]) == 0
    assert p2.stat().st_size == len(short_mdhd)


def test_corrupt_idat_png_raises_unreadable_image_error(tmp_path):
    from localsr.core.image_io import ImageManager, UnreadableImageError, probe_image_preview

    def png_chunk(kind: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data))
            + kind
            + data
            + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
        )

    ihdr = struct.pack(">IIBBBBB", 16, 16, 8, 2, 0, 0, 0)
    corrupt_png = (
        b"\x89PNG\r\n\x1a\n"
        + png_chunk(b"IHDR", ihdr)
        + png_chunk(b"IDAT", b"not-valid-zlib")
        + png_chunk(b"IEND", b"")
    )
    p = tmp_path / "corrupt_idat.png"
    p.write_bytes(corrupt_png)

    with pytest.raises(UnreadableImageError):
        ImageManager().load(str(p), bit_depth=8)
    with pytest.raises(UnreadableImageError):
        probe_image_preview(str(p), 128)


def test_16bit_grey_alpha_and_32bit_uint_rgb_tiff_load_preview_and_size(tmp_path):
    from localsr.core.image_io import ImageManager, probe_image_preview, source_size

    # 16-bit grey + alpha TIFF with EXIF orientation 6 (90 CW: 17x31 -> 31x17)
    ga = np.zeros((17, 31, 2), dtype=np.uint16)
    ga[:, :, 0] = 40000
    ga[:, :, 1] = 65535
    ga[0, 0, 1] = 32768
    ga_path = tmp_path / "ga16.tif"
    tifffile.imwrite(
        ga_path,
        ga,
        photometric="minisblack",
        extrasamples=[2],
        extratags=[(274, "H", 1, 6, False)],
    )
    assert source_size(str(ga_path)) == (17, 31)
    loaded16 = ImageManager().load(str(ga_path), bit_depth=16)
    assert loaded16["tensor"].shape == (3, 31, 17)
    assert loaded16["alpha_image"] is not None
    loaded8 = ImageManager().load(str(ga_path), bit_depth=8)
    assert loaded8["tensor"].shape == (3, 31, 17)
    prev = probe_image_preview(str(ga_path), 128)
    assert (prev["width"], prev["height"]) == (17, 31)

    # 32-bit unsigned RGB TIFF
    u32 = np.full((12, 20, 3), 2**31, dtype=np.uint32)
    u32_path = tmp_path / "u32_rgb.tif"
    tifffile.imwrite(u32_path, u32, photometric="rgb")
    assert source_size(str(u32_path)) == (20, 12)
    res16 = ImageManager().load(str(u32_path), bit_depth=16)
    assert res16["tensor"].shape == (3, 12, 20)
    assert float(res16["tensor"].mean()) == pytest.approx(0.5, abs=0.01)


def test_bigtiff_float_and_signed_give_specific_error_message(tmp_path):
    from localsr.core.image_io import ImageManager, UnreadableImageError

    flt = tmp_path / "big_flt.tif"
    tifffile.imwrite(flt, np.zeros((8, 8, 3), dtype=np.float32), bigtiff=True, photometric="rgb")
    with pytest.raises(UnreadableImageError, match="floating-point"):
        ImageManager().load(str(flt))

    sgn = tmp_path / "big_signed.tif"
    tifffile.imwrite(sgn, np.zeros((8, 8, 3), dtype=np.int16), bigtiff=True, photometric="rgb")
    with pytest.raises(UnreadableImageError, match="signed integer"):
        ImageManager().load(str(sgn))


def test_benchmark_v4_scores_for_rejects_non_positive_part_score():
    from localsr.core import benchmark_v4

    rows = [
        {"preset": "quick", "device_type": "cpu", "device_slot": 0, "part_score": -5},
        {"preset": "best", "device_type": "cpu", "device_slot": 0, "part_score": 1000},
        {"preset": "cleanup", "device_type": "cpu", "device_slot": 0, "part_score": 1000},
    ]
    scores = benchmark_v4.scores_for(rows)
    assert scores["overall"] is None
    assert scores["cpu"] is None


def test_monochrome_raw_expands_to_3ch_and_marks_grayscale(tmp_path, monkeypatch):
    import rawpy

    from localsr.core.image_io import ImageManager, _develop_raw

    class FakeRaw:
        num_colors = 1
        sizes = SimpleNamespace(width=8, height=6, raw_width=8, raw_height=6, flip=0)

        def postprocess(self, **_kw):
            return np.full((6, 8, 1), 30000, dtype=np.uint16)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    monkeypatch.setattr(rawpy, "imread", lambda *_a, **_kw: FakeRaw())
    dng = tmp_path / "mono.dng"
    dng.write_bytes(b"fake")

    dev = _develop_raw(str(dng), output_bps=16)
    assert dev.shape == (6, 8, 3)

    mgr = ImageManager()
    loaded = mgr.load(str(dng), bit_depth=16)
    assert loaded["tensor"].shape == (3, 6, 8)
    assert loaded["grayscale"] is True
    assert mgr.grayscale is True


def test_fat32_staged_identity_refreshed_in_finally_on_mid_write_cancel(tmp_path, monkeypatch):
    from localsr.core import image_io

    # Simulate FAT32 inode change when data is written before InterruptedError is raised
    identities = [{"dev": 1, "ino": 100}, {"dev": 1, "ino": 200}]
    unlinked: list[dict | None] = []

    def fake_open_verified(stage_dir, prefix, expected_dir_identity=None, mode="wb"):
        p = Path(stage_dir) / f".{prefix}-fat32.tmp"
        return p, open(p, mode)

    def fake_id(_handle):
        return identities.pop(0) if len(identities) > 1 else identities[0]

    def fake_unlink(stage_dir, name, *, expected_dir_identity=None, expected_file_identity=None):
        unlinked.append(expected_file_identity)
        (Path(stage_dir) / name).unlink(missing_ok=True)

    monkeypatch.setattr(image_io, "open_owned_temporary_verified", fake_open_verified)
    monkeypatch.setattr(image_io, "file_identity_of_open_file", fake_id)
    monkeypatch.setattr(image_io, "unlink_verified_child", fake_unlink)
    monkeypatch.setattr(
        image_io, "_save_png", lambda *_a, **_kw: (_ for _ in ()).throw(InterruptedError("cancel"))
    )

    mgr = image_io.ImageManager()
    arr = np.zeros((3, 8, 8), dtype=np.uint8)
    with pytest.raises(InterruptedError):
        mgr.save_from_writer(
            writer_mmap=arr,
            destination_path=str(tmp_path / "out.png"),
            format="png",
            quality=95,
            icc_profile=None,
            safe_exif={},
            preserve_metadata=False,
            scale=1,
            output_scale=1,
            temporary_directory=None,
            cancel_event=None,
            expected_dir_identity={"dev": 1, "ino": 1},
        )
    assert unlinked == [{"dev": 1, "ino": 200}]


def test_save_fits_from_writer_rescales_in_float64_and_clamps_to_float32(tmp_path):
    from localsr.core.image_io import ImageManager

    mgr = ImageManager()
    arr = np.full((3, 4, 4), 0.5, dtype=np.float32)
    dest = tmp_path / "huge.fits"
    # BITPIX=-64 span > float32 max (3.4e38) must not overflow to Inf
    mgr._save_fits_from_writer(
        writer_mmap=arr,
        destination_path=str(dest),
        preserve_metadata=False,
        scale=1,
        final_scale=1,
        temporary_directory=None,
        cancel_event=None,
        fits_mono=True,
        fits_value_range=(0.0, 1e40),
    )
    raw_bytes = dest.read_bytes()
    # FITS primary HDU header is a multiple of 2880 bytes; data follows immediately as big-endian float32
    pixels = np.frombuffer(raw_bytes[2880 : 2880 + 4 * 4 * 4], dtype=">f4")
    assert np.isfinite(pixels).all()
    assert float(pixels.max()) <= float(np.finfo(np.float32).max)


def test_writer_image_preserves_float_pixels_and_text_preview_scales_float():
    from localsr.worker.image_job import ImageJobRunner, writer_image

    pixels = np.full((3, 8, 8), 0.5, dtype=np.float32)
    res = writer_image({}, pixels)
    assert float(res["tensor"].mean()) == pytest.approx(0.5, abs=1e-6)

    # Check _run_text_in_place scales floating preview by 255.0
    submitted: list[np.ndarray] = []

    class FakePreview:
        def submit(self, **kwargs):
            submitted.append(kwargs["pixels"])

    runner = ImageJobRunner.__new__(ImageJobRunner)
    runner._check_cancelled = lambda: None
    stage = SimpleNamespace(step_id="text", params={})
    progress = SimpleNamespace(
        job_id="j1",
        preview=FakePreview(),
        start=lambda *a: None,
        complete=lambda *a: None,
    )
    # Monkeypatch _blend_text to no-op
    import localsr.worker.image_job as image_job_mod

    orig_blend = image_job_mod._blend_text
    image_job_mod._blend_text = lambda *a, **k: None
    try:
        runner._run_text_in_place(pixels, stage, 0, {}, progress, [])
    finally:
        image_job_mod._blend_text = orig_blend
    assert len(submitted) == 1
    assert submitted[0].dtype == np.uint8
    assert int(submitted[0].mean()) == pytest.approx(128, abs=1)


def test_image_batch_open_decoded_enforces_max_edge_and_max_output_pixels(tmp_path, monkeypatch):
    from localsr.worker import image_batch as image_batch_mod
    from localsr.worker.image_batch import ImageBatchRunner

    tiny = tmp_path / "tiny.png"
    Image.new("RGB", (4, 4), color=(10, 20, 30)).save(tiny)

    class HugeShapeManager:
        def load(self, *args, **kwargs):
            return {"tensor": SimpleNamespace(shape=(3, 10, 20000))}

    monkeypatch.setattr(image_batch_mod, "ImageManager", HugeShapeManager)
    runner = ImageBatchRunner(
        engine=SimpleNamespace(),
        model_adapter=SimpleNamespace(),
        cancel_event=threading.Event(),
        emit=lambda _m: None,
        emit_preview=lambda _p: None,
        preview_factory=lambda *a, **k: None,
        keep_partial=lambda _j: False,
    )
    # 20000 * 4 = 80000 > MAX_EDGE (65535)
    info = SimpleNamespace(scale=4, architecture="SPAN")
    item = {
        "image_path": str(tiny),
        "output_format": "png",
        "output_scale": 4,
    }
    with pytest.raises(ValueError, match="larger than LocalSR writes"):
        runner._open_decoded(item, info)
