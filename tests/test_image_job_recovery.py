"""Exercise job failures through the worker loop, including the next queued job."""

import errno
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest
from PIL import Image

from localsr.core.model_adapter import NormalizedModelInfo
from localsr.core.output_writer import OutputWriter
from localsr.core.pipeline import resolve_image_pipeline
from localsr.worker.job_progress import ImageJobProgress
from localsr.worker.server import WorkerServer


class TestPreview:
    __test__ = False

    def __init__(self, *_args, **_kwargs):
        self.closed = False

    def close(self):
        self.closed = True


@pytest.mark.parametrize("failure", ["corrupt_input", "disk_full", "cancel_before_decode"])
def test_failed_or_cancelled_job_cleans_up_and_next_job_completes(tmp_path, monkeypatch, failure):
    import localsr.worker.server as server_module

    first = tmp_path / "first.png"
    second = tmp_path / "second.png"
    Image.new("RGB", (8, 8), (32, 64, 96)).save(second)
    if failure == "corrupt_input":
        first.write_bytes(b"not an image")
    else:
        Image.new("RGB", (8, 8)).save(first)
    destination = tmp_path / "first-output.png"
    destination.write_bytes(b"existing output must survive")
    scratch = tmp_path / "scratch"
    previews = []
    writers = []
    decoded = []
    messages = []
    server = WorkerServer()
    server.model_adapter = SimpleNamespace(
        inspect=lambda path: NormalizedModelInfo("Test", 2, 3, 3, True, False, 1, 1, path, []),
        release=lambda: None,
    )

    def preview_factory(*args, **kwargs):
        preview = TestPreview(*args, **kwargs)
        previews.append(preview)
        return preview

    def process_image(**kwargs):
        writer = OutputWriter((3, 16, 16), temporary_directory=scratch)
        writer.mmap[:] = 96
        writers.append(writer)
        return writer

    server.engine = SimpleNamespace(
        process_image=process_image,
        release_model=lambda *args: None,
        release_models_except=lambda *args: None,
    )
    monkeypatch.setattr(server_module, "LatestPreviewEncoder", preview_factory)
    # Feed the actual worker loop without a stdin thread cancelling on EOF.
    monkeypatch.setattr(server, "reader_thread_func", lambda: None)
    from localsr.core.image_io import ImageManager

    real_load = ImageManager.load

    def record_load(manager, path):
        decoded.append(path)
        return real_load(manager, path)

    monkeypatch.setattr(ImageManager, "load", record_load)
    real_replace = __import__("os").replace

    def replace(source, target):
        if failure == "disk_full" and Path(target) == destination:
            raise OSError(errno.ENOSPC, "No space left on device")
        return real_replace(source, target)

    monkeypatch.setattr("os.replace", replace)

    def emit(message):
        envelope = json.loads(message.to_json())
        if envelope["type"] in {"job_completed", "job_failed", "job_cancelled"}:
            assert all(preview.closed for preview in previews)
            assert not list(scratch.glob("localsr-output-*.dat"))
        messages.append(envelope)

    monkeypatch.setattr(server_module, "send_message", emit)
    for index, path in enumerate((first, second)):
        job_id = f"job-{index}"
        server.message_queue.put(
            {
                "type": "job_request",
                "data": {
                    "job_id": job_id,
                    "image_path": str(path),
                    "model_path": str(tmp_path / "model.pth"),
                    "output_path": str(
                        destination if index == 0 else tmp_path / "second-output.png"
                    ),
                    "scratch_directory": str(scratch),
                    "output_format": "png",
                    "device": "cpu",
                    "precision": "fp32",
                    "tile_size": 64,
                    "halo": 8,
                    "jpeg_quality": 98,
                    "preserve_metadata": True,
                    "safe_memory": True,
                    "preview_enabled": False,
                },
            }
        )
    if failure == "cancel_before_decode":
        server._request_cancel("job-0")
    server.message_queue.put({"type": "shutdown_request"})
    server.run()

    terminal = [
        (item["type"], item["data"]["job_id"])
        for item in messages
        if item["type"] in {"job_failed", "job_cancelled", "job_completed"}
    ]
    assert terminal == [
        ("job_cancelled" if failure == "cancel_before_decode" else "job_failed", "job-0"),
        ("job_completed", "job-1"),
    ]
    assert destination.read_bytes() == b"existing output must survive"
    with Image.open(tmp_path / "second-output.png") as result:
        assert result.size == (16, 16)
        np.testing.assert_array_equal(np.asarray(result), np.full((16, 16, 3), 96, dtype=np.uint8))
    assert all(writer.mmap is None for writer in writers)
    assert not list(tmp_path.glob(".*.tmp*"))
    if failure == "cancel_before_decode":
        assert decoded == [str(second)]


def test_progress_excludes_initial_model_loading(monkeypatch):
    monkeypatch.setattr("localsr.worker.job_progress.get_memory_snapshot", lambda _: {})
    pipeline = resolve_image_pipeline(
        raw_stages=[
            {"kind": "restore", "model_id": "clean", "model_path": "clean.pth"},
            {"kind": "upscale", "model_id": "up", "model_path": "up.pth"},
        ],
        model_path="up.pth",
    )
    now = [100.0]
    emitted = []
    progress = ImageJobProgress(
        "job", pipeline, "cpu", emitted.append, Mock(), clock=lambda: now[0]
    )
    progress.start(0, pipeline.preprocess_stages[0])
    progress.update(0, 2, 64)
    now[0] = 200.0  # Expensive model loading has not started inference.
    progress.tile("started", None, None, 0, 2, 16, 16, 64)
    now[0] = 202.0
    progress.update(2, 2, 64)
    progress.start(1, pipeline.primary)
    now[0] = 204.0
    progress.update(1, 2, 64)
    now[0] = 206.0
    progress.update(2, 2, 64)

    envelopes = [json.loads(message.to_json()) for message in emitted]
    updates = [message["data"] for message in envelopes if message["type"] == "progress"]
    assert [item["percentage"] for item in updates] == pytest.approx([0, 50, 75, 100])
    assert [item["elapsed_seconds"] for item in updates] == [0, 2, 4, 6]
    # Two tiles per stage are too little to measure a speed; the job says nothing.
    assert [item["estimated_remaining_seconds"] for item in updates] == [0, 0, 0, 0]
    stages = [message["data"] for message in envelopes if message["type"] == "stage_progress"]
    assert stages[-1]["stage_kind"] == "upscale"
    assert stages[-1]["percentage"] == 100


def test_a_lost_device_exits_before_the_native_cleanup(tmp_path, monkeypatch):
    import localsr.worker.server as server_module
    from localsr.core.onnx_runtime import GpuDeviceLost

    class Exited(BaseException):
        pass

    image = tmp_path / "input.png"
    Image.new("RGB", (8, 8), (32, 64, 96)).save(image)
    events = []
    server = WorkerServer()
    server.model_adapter = SimpleNamespace(
        inspect=lambda path: NormalizedModelInfo("Test", 2, 3, 3, True, False, 1, 1, path, []),
        release=lambda: events.append("release"),
    )

    def process_image(**kwargs):
        raise GpuDeviceLost("The graphics driver stopped the GPU.")

    server.engine = SimpleNamespace(
        process_image=process_image,
        release_model=lambda *a: None,
        release_models_except=lambda *a: None,
    )
    monkeypatch.setattr(server, "reader_thread_func", lambda: None)

    def emit(message):
        envelope = json.loads(message.to_json())
        if envelope["type"] == "job_failed":
            events.append(("job_failed", envelope["data"]["restart_required"]))

    def exit_now(code):
        events.append(("exit", code))
        raise Exited

    monkeypatch.setattr(server_module, "send_message", emit)
    monkeypatch.setattr(server_module.os, "_exit", exit_now)
    server.message_queue.put(
        {
            "type": "job_request",
            "data": {
                "job_id": "job-0",
                "image_path": str(image),
                "model_path": str(tmp_path / "model.pth"),
                "output_path": str(tmp_path / "output.png"),
                "scratch_directory": str(tmp_path / "scratch"),
                "output_format": "png",
                "device": "directml:0",
                "precision": "fp32",
                "tile_size": 64,
                "halo": 8,
                "jpeg_quality": 98,
                "preserve_metadata": True,
                "safe_memory": True,
                "preview_enabled": False,
            },
        }
    )
    with pytest.raises(Exited):
        server.run()
    # The fake _exit returns control, so Python still unwinds through the cleanup
    # afterwards; the real os._exit never gets there.
    assert events[:2] == [("job_failed", True), ("exit", server_module.DEVICE_LOST_EXIT_CODE)]


@pytest.mark.parametrize("keep", [True, False])
def test_a_photo_stopped_after_some_tiles_keeps_them_only_when_asked(tmp_path, monkeypatch, keep):
    import localsr.worker.server as server_module
    from localsr.core.partial_image import TilesStopped

    source = tmp_path / "photo.png"
    Image.new("RGB", (8, 8), (32, 64, 96)).save(source)
    scratch = tmp_path / "scratch"
    messages = []
    server = WorkerServer()
    server.model_adapter = SimpleNamespace(
        inspect=lambda path: NormalizedModelInfo("Test", 2, 3, 3, True, False, 1, 1, path, []),
        release=lambda: None,
    )

    def process_image(**kwargs):
        writer = OutputWriter((3, 16, 16), temporary_directory=scratch)
        writer.mmap[:] = 0
        writer.mmap[:, 0:8, 0:8] = 200  # the one finished tile
        server._request_cancel("job-0", keep_partial=keep)
        if kwargs["keep_partial"]():
            raise TilesStopped(writer, [(0, 0, 8, 8)], 4)
        writer.cleanup()
        raise InterruptedError("Cancelled")

    server.engine = SimpleNamespace(
        process_image=process_image,
        release_model=lambda *args: None,
        release_models_except=lambda *args: None,
    )
    monkeypatch.setattr(server_module, "LatestPreviewEncoder", TestPreview)
    monkeypatch.setattr(server, "reader_thread_func", lambda: None)
    monkeypatch.setattr(
        server_module,
        "send_message",
        lambda message: messages.append(json.loads(message.to_json())),
    )
    server.message_queue.put(
        {
            "type": "job_request",
            "data": {
                "job_id": "job-0",
                "image_path": str(source),
                "model_path": str(tmp_path / "model.pth"),
                "output_path": str(tmp_path / "photo_upscaled_2x.png"),
                "scratch_directory": str(scratch),
                "output_format": "png",
                "device": "cpu",
                "precision": "fp32",
                "tile_size": 64,
                "halo": 8,
                "jpeg_quality": 98,
                "preserve_metadata": True,
                "safe_memory": True,
                "preview_enabled": False,
            },
        }
    )
    server.message_queue.put({"type": "shutdown_request"})
    server.run()

    terminal = [item for item in messages if item["type"] in {"job_completed", "job_cancelled"}]
    assert len(terminal) == 1
    if not keep:
        assert terminal[0]["type"] == "job_cancelled"
        assert not list(tmp_path.glob("photo_upscaled_2x*"))
        return
    done = terminal[0]["data"]
    assert terminal[0]["type"] == "job_completed"
    assert done["partial"] is True
    assert done["output_path"].endswith("photo_upscaled_2x_partial.png")
    assert done["finished_tiles"] == [[0, 0, 8, 8]] and done["total_tiles"] == 4
    with Image.open(done["output_path"]) as result:
        pixels = np.asarray(result)
    assert (pixels[0:8, 0:8] == 200).all()  # the finished tile as the model made it
    assert (pixels[8:, :] == (32, 64, 96)).all()  # the rest: a plain resize of the photo
    assert not list(scratch.glob("localsr-output-*.dat"))


def test_a_stop_that_keeps_after_the_last_tile_saves_the_whole_photo(tmp_path, monkeypatch):
    import localsr.worker.server as server_module

    source = tmp_path / "photo.png"
    Image.new("RGB", (8, 8), (32, 64, 96)).save(source)
    scratch = tmp_path / "scratch"
    messages = []
    server = WorkerServer()
    server.model_adapter = SimpleNamespace(
        inspect=lambda path: NormalizedModelInfo("Test", 2, 3, 3, True, False, 1, 1, path, []),
        release=lambda: None,
    )

    def process_image(**kwargs):
        writer = OutputWriter((3, 16, 16), temporary_directory=scratch)
        writer.mmap[:] = 150  # every tile done
        server._request_cancel("job-0", keep_partial=True)
        return writer

    server.engine = SimpleNamespace(
        process_image=process_image,
        release_model=lambda *args: None,
        release_models_except=lambda *args: None,
    )
    monkeypatch.setattr(server_module, "LatestPreviewEncoder", TestPreview)
    monkeypatch.setattr(server, "reader_thread_func", lambda: None)
    monkeypatch.setattr(
        server_module,
        "send_message",
        lambda message: messages.append(json.loads(message.to_json())),
    )
    server.message_queue.put(
        {
            "type": "job_request",
            "data": {
                "job_id": "job-0",
                "image_path": str(source),
                "model_path": str(tmp_path / "model.pth"),
                "output_path": str(tmp_path / "photo_upscaled_2x.png"),
                "scratch_directory": str(scratch),
                "output_format": "png",
                "device": "cpu",
                "precision": "fp32",
                "tile_size": 64,
                "halo": 8,
                "jpeg_quality": 98,
                "preserve_metadata": True,
                "safe_memory": True,
                "preview_enabled": False,
            },
        }
    )
    server.message_queue.put({"type": "shutdown_request"})
    server.run()
    terminal = [item for item in messages if item["type"] in {"job_completed", "job_cancelled"}]
    assert [item["type"] for item in terminal] == ["job_completed"]
    assert terminal[0]["data"]["partial"] is False
    assert terminal[0]["data"]["output_path"].endswith("photo_upscaled_2x.png")
    with Image.open(tmp_path / "photo_upscaled_2x.png") as result:
        assert (np.asarray(result) == 150).all()


class StagePreview:
    """A live preview that shows nothing, for jobs with steps (they hand it their pictures)."""

    __test__ = False

    def __init__(self, *_args, **_kwargs):
        pass

    def submit(self, **_kwargs):
        pass

    def flush(self):
        pass

    def close(self):
        pass


def _run_photo(tmp_path, monkeypatch, process_image, stages=None, stopping=None):
    """Run one photo job (an 8 x 8 photo, a 2x model the test fakes) through the worker loop;
    returns the messages it sent. ``stopping["server"]`` is the worker, for a fake step that
    asks it to stop as the reader thread would."""
    import localsr.worker.server as server_module

    source = tmp_path / "photo.png"
    Image.new("RGB", (8, 8), (32, 64, 96)).save(source)
    messages = []
    server = WorkerServer()
    if stopping is not None:
        stopping["server"] = server
    server.model_adapter = SimpleNamespace(
        inspect=lambda path: NormalizedModelInfo("Test", 2, 3, 3, True, False, 1, 1, path, []),
        release=lambda: None,
    )
    server.engine = SimpleNamespace(
        process_image=lambda **kwargs: process_image(server, **kwargs),
        release_model=lambda *args: None,
        release_models_except=lambda *args: None,
        load_model=lambda *args, **kwargs: ("cpu", "fp32"),
        active_model=None,
    )
    monkeypatch.setattr(server_module, "LatestPreviewEncoder", StagePreview)
    monkeypatch.setattr(server, "reader_thread_func", lambda: None)
    monkeypatch.setattr(
        server_module,
        "send_message",
        lambda message: messages.append(json.loads(message.to_json())),
    )
    model = str(tmp_path / "model.pth")
    data = {
        "job_id": "job-0",
        "image_path": str(source),
        "model_path": model,
        "output_path": str(tmp_path / "photo_upscaled_2x.png"),
        "scratch_directory": str(tmp_path / "scratch"),
        "output_format": "png",
        "device": "cpu",
        "precision": "fp32",
        "tile_size": 64,
        "halo": 8,
        "jpeg_quality": 98,
        "preserve_metadata": True,
        "safe_memory": True,
        "preview_enabled": False,
    }
    if stages is not None:
        data["stages"] = [
            {**stage, "model_path": model} if stage.get("role") == "primary" else stage
            for stage in stages
        ]
    server.message_queue.put({"type": "job_request", "data": data})
    server.message_queue.put({"type": "shutdown_request"})
    server.run()
    return messages


def _whole_output(server, **kwargs):
    writer = OutputWriter((3, 16, 16), temporary_directory=kwargs["temporary_directory"])
    writer.mmap[:] = 150  # every tile done
    return writer


def _terminal(messages):
    return [m for m in messages if m["type"] in {"job_completed", "job_cancelled", "job_failed"}]


def test_a_stop_while_a_finished_photo_is_written_does_not_throw_it_away(tmp_path, monkeypatch):
    import localsr.worker.image_job as image_job

    real_save = image_job.save_output
    stopping = {}

    def save_while_stopped(manager, writer, image, info, data, cancel_event, preview=None):
        # Stop (discard) comes after the last tile, while the file is being written.
        stopping["server"]._request_cancel("job-0")
        return real_save(manager, writer, image, info, data, cancel_event, preview)

    monkeypatch.setattr(image_job, "save_output", save_while_stopped)
    messages = _run_photo(tmp_path, monkeypatch, _whole_output, stopping=stopping)
    terminal = _terminal(messages)
    assert [m["type"] for m in terminal] == ["job_completed"]
    assert terminal[0]["data"]["partial"] is False
    # The kept photo's preview, made from the pixels as they were written, comes first.
    kinds = [m["type"] for m in messages]
    assert kinds.index("result_picture_ready") < kinds.index("job_completed")
    with Image.open(tmp_path / "photo_upscaled_2x.png") as result:
        assert (np.asarray(result) == 150).all()


def _upscale_then(*steps):
    # Natural sharpen at full strength: its result is what the (fake) step makes.
    params = {"sharpen": {"strength": 1.0}}
    return [
        {"kind": "upscale", "role": "primary", "model_id": "test_up", "params": {}},
        *({"kind": step, "step": step, "params": params.get(step, {})} for step in steps),
    ]


def test_a_stop_that_keeps_during_a_finishing_step_saves_the_photo_without_it(
    tmp_path, monkeypatch
):
    import localsr.worker.image_job as image_job

    def sharpen(runner, image, *_args):
        # The first finishing step runs to its end: its change is in the kept photo.
        return {**image, "tensor": image["tensor"] * 0 + 0.8}

    def grain(runner, image, *_args):
        # Stop, keeping the finished part, while the grain is being made.
        stopping["server"]._request_cancel("job-0", keep_partial=True)
        runner._check_cancelled()
        raise AssertionError("the step went on after the stop")

    stopping = {}
    monkeypatch.setitem(image_job.IMAGE_STEP_HANDLERS, "sharpen", sharpen)
    monkeypatch.setitem(image_job.IMAGE_STEP_HANDLERS, "grain", grain)
    messages = _run_photo(
        tmp_path,
        monkeypatch,
        _whole_output,
        stages=_upscale_then("sharpen", "grain"),
        stopping=stopping,
    )
    terminal = _terminal(messages)
    assert [m["type"] for m in terminal] == ["job_completed"]
    done = terminal[0]["data"]
    assert done["partial"] is True
    assert done["output_path"] == str(tmp_path / "photo_upscaled_2x_partial.png")
    assert "Film grain was not applied." in done["notes"]
    assert not (tmp_path / "photo_upscaled_2x.png").exists()
    with Image.open(done["output_path"]) as result:
        pixels = np.asarray(result)
    assert pixels.shape[:2] == (16, 16)
    assert (pixels == 204).all()  # the main model's result with Natural sharpen, no grain
    assert not list((tmp_path / "scratch").glob("localsr-output-*.dat"))


def test_a_stop_that_keeps_before_the_finishing_steps_names_every_one(tmp_path, monkeypatch):
    import localsr.worker.image_job as image_job

    def process_image(server, **kwargs):
        writer = _whole_output(server, **kwargs)
        # The stop comes as the last tile is done: the main model's result is whole.
        server._request_cancel("job-0", keep_partial=True)
        return writer

    def no_step(*_args):
        raise AssertionError("a step ran after the stop")

    monkeypatch.setitem(image_job.IMAGE_STEP_HANDLERS, "sharpen", no_step)
    monkeypatch.setitem(image_job.IMAGE_STEP_HANDLERS, "grain", no_step)
    messages = _run_photo(
        tmp_path, monkeypatch, process_image, stages=_upscale_then("sharpen", "grain")
    )
    terminal = _terminal(messages)
    assert [m["type"] for m in terminal] == ["job_completed"]
    done = terminal[0]["data"]
    assert done["partial"] is True
    assert done["output_path"].endswith("photo_upscaled_2x_partial.png")
    assert "Natural sharpen and Film grain were not applied." in done["notes"]
    with Image.open(done["output_path"]) as result:
        assert (np.asarray(result) == 150).all()


def test_a_stop_that_keeps_during_a_fix_before_the_main_model_keeps_nothing(tmp_path, monkeypatch):
    import localsr.worker.image_job as image_job

    def denoise(runner, image, *_args):
        stopping["server"]._request_cancel("job-0", keep_partial=True)
        runner._check_cancelled()
        return image

    stopping = {}
    monkeypatch.setitem(image_job.IMAGE_STEP_HANDLERS, "noise", denoise)

    def process_image(server, **kwargs):
        raise AssertionError("the main model ran after the stop")

    messages = _run_photo(
        tmp_path,
        monkeypatch,
        process_image,
        stopping=stopping,
        stages=[
            {
                "kind": "restore",
                "role": "fix",
                "fix": "noise",
                "model_id": "test_noise",
                "model_path": str(tmp_path / "noise.pth"),
                "params": {},
            },
            {"kind": "upscale", "role": "primary", "model_id": "test_up", "params": {}},
        ],
    )
    assert [m["type"] for m in _terminal(messages)] == ["job_cancelled"]
    assert not list(tmp_path.glob("photo_upscaled_2x*"))


def test_the_note_of_a_kept_picture_names_the_steps_it_lacks():
    from localsr.core.pipeline import PipelineStage
    from localsr.worker.image_job import StepsStopped, _steps_left_note

    text, dehalo, grain = (PipelineStage(step, "") for step in ("text", "dehalo", "grain"))
    assert _steps_left_note(StepsStopped(None, 2, [grain], True)) == "Film grain was not applied."
    assert (
        _steps_left_note(StepsStopped(None, 2, [text, dehalo, grain], False))
        == "Text, Dehalo and Film grain were not applied."
    )
    # A Text step changes the picture as it goes: a stop inside it leaves it part done.
    assert (
        _steps_left_note(StepsStopped(None, 2, [text, grain], True))
        == "Text was not finished. Film grain was not applied."
    )
