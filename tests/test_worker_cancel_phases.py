"""Cancellation during preparation, inspection, helper downloads, and video preview teardown."""

from __future__ import annotations

import io
import json
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from localsr.core import face_detection
from localsr.core.live_preview import LatestPreviewEncoder
from localsr.core.model_catalog import ModelDownloadCancelled
from localsr.worker import server as worker_server
from localsr.worker.image_job import ImageJobRunner


def test_image_job_cancel_during_model_inspect_emits_cancelled(tmp_path: Path):
    source = tmp_path / "in.png"
    output = tmp_path / "out.png"
    Image.new("RGB", (8, 8), (120, 140, 160)).save(source)

    class CancellingInspectAdapter:
        status_callback = None
        cancel_event = None

        def inspect(self, _path):
            raise InterruptedError("cancelled while inspecting model")

        def release(self):
            pass

    events = []
    runner = ImageJobRunner(
        engine=SimpleNamespace(
            take_notes=lambda: [],
            release_models_except=lambda _keep: None,
        ),
        model_adapter=CancellingInspectAdapter(),
        cancel_event=threading.Event(),
        emit=events.append,
        emit_preview=lambda _p: None,
        preview_factory=lambda *a, **kw: LatestPreviewEncoder(*a, **kw),
    )
    runner.run(
        "job-inspect-cancel",
        {
            "job_id": "job-inspect-cancel",
            "image_path": str(source),
            "model_path": str(tmp_path / "model.pth"),
            "output_path": str(output),
            "output_format": "png",
            "device": "cpu",
            "tile_size": 64,
            "halo": 8,
            "precision": "fp32",
            "jpeg_quality": 95,
            "preserve_metadata": False,
            "safe_memory": False,
            "neural_engine": False,
            "preview_enabled": False,
        },
    )
    types = [type(event).__name__ for event in events]
    assert "JobCancelled" in types, f"expected JobCancelled, got {types}"
    assert "JobFailed" not in types


def test_face_detector_download_cancel_raises_interrupted_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    cancel = threading.Event()
    cancel.set()

    class FakeStore:
        def path_for(self, _spec):
            return tmp_path / "face_landmarker.task"

        def is_installed(self, _spec):
            return False

    def cancelled_download(*_args, **_kwargs):
        raise ModelDownloadCancelled("download cancelled")

    monkeypatch.setattr(face_detection, "download_model", cancelled_download)
    with pytest.raises(InterruptedError):
        face_detection._detector_model_path(
            store=FakeStore(),
            cancel_event=cancel,
            allow_download=True,
        )


def test_video_job_cancel_during_preparation_emits_cancelled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"fake")
    model = tmp_path / "model.pth"
    model.write_bytes(b"fake")

    sent = []
    monkeypatch.setattr(worker_server, "send_message", sent.append)

    worker = worker_server.WorkerServer()

    class DummyAdapter:
        allow_unverified_checkpoints = True
        approved_checkpoint = None

        def release(self):
            pass

    worker.model_adapter = DummyAdapter()
    monkeypatch.setattr(worker, "_check_approved_checkpoint", lambda _data: None)

    def cancelled_video_job(_job_id, _data):
        raise InterruptedError("cancelled during video preparation")

    monkeypatch.setattr(worker, "_run_video_job", cancelled_video_job)

    payload = (
        "\n".join(
            [
                json.dumps(
                    {
                        "type": "video_job_request",
                        "data": {
                            "job_id": "vid-prep-cancel",
                            "video_path": str(video),
                            "model_path": str(model),
                            "output_video_path": str(tmp_path / "out.mp4"),
                            "model_kind": "spandrel_image",
                            "container": "mp4",
                            "video_codec": "av1",
                            "crf": 28,
                            "device": "cpu",
                            "precision": "fp32",
                            "tile_size": 128,
                            "halo": 16,
                            "safe_memory": True,
                            "neural_engine": False,
                            "output_scale": 4,
                        },
                    }
                ),
                json.dumps({"type": "shutdown_request", "data": {}}),
            ]
        )
        + "\n"
    )
    monkeypatch.setattr(sys, "stdin", io.StringIO(payload))

    worker.run()
    types = [type(msg).__name__ for msg in sent]
    assert "JobStarted" in types, f"expected JobStarted, got {types}"
    assert "JobCancelled" in types, f"expected JobCancelled, got {types}"
    assert "JobFailed" not in types


def test_video_job_cancel_during_face_model_inspect_propagates_interrupted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"fake")
    model = tmp_path / "model.pth"
    model.write_bytes(b"fake")
    face_model = tmp_path / "face.pth"
    face_model.write_bytes(b"fake")

    worker = worker_server.WorkerServer()

    class PrimaryOkFaceCancelsAdapter:
        def inspect(self, path):
            if str(path) == str(face_model):
                raise InterruptedError("cancelled during face model inspect")
            return SimpleNamespace(scale=4, in_channels=3, out_channels=3)

        def release(self):
            pass

    worker.model_adapter = PrimaryOkFaceCancelsAdapter()
    monkeypatch.setattr(worker_server, "send_message", lambda _m: None)
    monkeypatch.setattr(
        worker_server,
        "_run_video_job_fn",
        lambda: (
            lambda **_kwargs: (_ for _ in ()).throw(
                AssertionError("should not have fallen back past cancelled face model inspect")
            )
        ),
    )

    with pytest.raises(InterruptedError):
        worker._run_video_job(
            "vid-face-cancel",
            {
                "job_id": "vid-face-cancel",
                "video_path": str(video),
                "model_path": str(model),
                "face_model_path": str(face_model),
                "output_video_path": str(tmp_path / "out.mp4"),
                "model_kind": "spandrel_image",
                "device": "cpu",
                "precision": "fp32",
                "tile_size": 128,
                "halo": 16,
                "output_scale": 4,
            },
        )


def test_video_job_closes_source_preview_before_sending_cancelled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"fake")
    model = tmp_path / "model.pth"
    model.write_bytes(b"fake")

    order: list[str] = []

    class RecordingPreviewEncoder:
        enabled = True

        def __init__(self, label: str):
            self.label = label

        def submit(self, *_args, **_kwargs):
            pass

        def clear(self):
            pass

        def close(self):
            order.append(f"close:{self.label}")

    monkeypatch.setattr(
        worker_server.WorkerServer,
        "_create_video_preview_encoders",
        staticmethod(
            lambda _self, _job_id, _data: (
                RecordingPreviewEncoder("preview"),
                RecordingPreviewEncoder("source"),
            )
        ),
    )
    monkeypatch.setattr(
        worker_server,
        "_run_video_job_fn",
        lambda: lambda **_kwargs: (_ for _ in ()).throw(InterruptedError("cancelled mid-frame")),
    )
    monkeypatch.setattr(
        worker_server,
        "send_message",
        lambda msg: order.append(f"msg:{type(msg).__name__}"),
    )

    worker = worker_server.WorkerServer()
    worker._engine = SimpleNamespace(
        take_notes=lambda: [],
        release_models_except=lambda _keep: None,
    )
    worker.model_adapter = SimpleNamespace(
        inspect=lambda _p: SimpleNamespace(scale=4, in_channels=3, out_channels=3),
        release=lambda: None,
    )

    worker._run_video_job(
        "vid-source-close",
        {
            "job_id": "vid-source-close",
            "video_path": str(video),
            "model_path": str(model),
            "output_video_path": str(tmp_path / "out.mp4"),
            "model_kind": "spandrel_image",
            "device": "cpu",
            "precision": "fp32",
            "tile_size": 128,
            "halo": 16,
            "output_scale": 4,
            "preview_enabled": True,
        },
    )
    cancel_idx = order.index("msg:JobCancelled")
    source_close_idx = order.index("close:source")
    assert source_close_idx < cancel_idx, f"source encoder closed after JobCancelled: {order}"


def test_video_tile_preview_tells_the_chain_whether_the_preview_takes_pixels(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    # The chain anchors an HDR tile for the live preview only when the preview will take it.
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"fake")
    model = tmp_path / "model.pth"
    model.write_bytes(b"fake")
    asked: list[bool] = []

    class ThrottledPreviewEncoder:
        enabled = True

        def accepts(self, force: bool = False) -> bool:
            asked.append(force)
            return force

        def submit(self, *_args, **_kwargs):
            pass

        def clear(self):
            pass

        def close(self):
            pass

    monkeypatch.setattr(
        worker_server.WorkerServer,
        "_create_video_preview_encoders",
        staticmethod(
            lambda _self, _job_id, _data: (ThrottledPreviewEncoder(), ThrottledPreviewEncoder())
        ),
    )
    callbacks = []

    def fake_run(**kwargs):
        callbacks.append(kwargs["tile_callback"])
        raise InterruptedError("stop after setup")

    monkeypatch.setattr(worker_server, "_run_video_job_fn", lambda: fake_run)
    monkeypatch.setattr(worker_server, "send_message", lambda _m: None)
    worker = worker_server.WorkerServer()
    worker._engine = SimpleNamespace(take_notes=lambda: [], release_models_except=lambda _k: None)
    worker.model_adapter = SimpleNamespace(
        inspect=lambda _p: SimpleNamespace(scale=4, in_channels=3, out_channels=3),
        release=lambda: None,
    )
    worker._run_video_job(
        "vid-preview-gate",
        {
            "job_id": "vid-preview-gate",
            "video_path": str(video),
            "model_path": str(model),
            "output_video_path": str(tmp_path / "out.mp4"),
            "model_kind": "spandrel_image",
            "device": "cpu",
            "precision": "fp32",
            "tile_size": 128,
            "halo": 16,
            "output_scale": 4,
            "preview_enabled": True,
        },
    )
    wants_pixels = callbacks[0].wants_pixels
    assert wants_pixels(False) is False and wants_pixels(True) is True
    assert asked == [False, True]
