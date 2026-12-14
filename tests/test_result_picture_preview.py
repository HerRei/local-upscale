"""The finished result's preview, made from its pixels while its file is written."""

import queue
import re
import threading
import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from PIL import Image, ImageCms

import localsr.worker.result_preview as result_preview
from localsr.core.image_io import ImageManager
from localsr.protocol.messages import (
    JobCompleted,
    PreviewFailed,
    PreviewReady,
    ResultPictureReady,
)
from localsr.worker.image_job import (
    RESULT_PREVIEW_MAX_DIMENSION,
    ResultPicturePreview,
    SavePipeline,
    _SaveTask,
    save_output,
)
from localsr.worker.result_preview import (
    ResultPreviewService,
    picture_preview,
    render_result_preview,
    thumbnail_size,
)

ROOT = Path(__file__).resolve().parents[1]


def _planes(width, height, seed=3):
    rng = np.random.default_rng(seed)
    return rng.integers(0, 256, size=(3, height, width), dtype=np.uint8)


def _job_data(tmp_path, name, output_format, **extra):
    return {
        "output_path": str(tmp_path / name),
        "output_format": output_format,
        "jpeg_quality": 98,
        "preserve_metadata": True,
        "image_path": str(tmp_path / "source.png"),
        **extra,
    }


def _manager(alpha=None, grayscale=False):
    manager = ImageManager()
    manager.alpha_channel = alpha
    manager.grayscale = grayscale
    return manager


def test_the_engine_says_it_offers_the_finished_picture():
    from localsr.worker.server import _engine_features

    assert "result_picture_ready" in _engine_features([])


def test_the_engine_asks_for_the_size_the_host_requests():
    source = (ROOT / "desktop/src-tauri/src/worker.rs").read_text(encoding="utf-8")
    host = re.search(r"pub const RESULT_PREVIEW_MAX_DIMENSION: u32 = (\d+);", source)
    assert host and int(host.group(1)) == RESULT_PREVIEW_MAX_DIMENSION


@pytest.mark.parametrize(
    "size",
    [(4000, 3000), (3000, 4000), (2049, 7), (7, 2049), (2048, 2048), (100, 50), (16000, 12000)]
    + [(int(w), int(h)) for w, h in np.random.default_rng(1).integers(1, 9000, size=(40, 2))],
)
def test_thumbnail_size_is_pillows(size):
    width, height = size
    # Pillow's own answer, from a 1-bit picture of that size (one byte a pixel).
    reference = Image.new("1", (width, height))
    reference.thumbnail((2048, 2048), Image.Resampling.NEAREST)
    assert thumbnail_size(width, height, 2048) == reference.size


@pytest.mark.parametrize(
    ("output_format", "size", "with_alpha", "with_profile", "grayscale"),
    [
        ("png", (2500, 1301), False, False, False),
        ("png", (1301, 2500), True, False, False),
        ("png", (900, 700), False, True, False),
        ("png", (2100, 2100), False, False, True),
        ("tiff", (2500, 1301), False, True, False),
        ("tif", (1500, 1000), True, False, False),
    ],
)
def test_the_picture_preview_is_the_saved_files_preview(
    tmp_path, output_format, size, with_alpha, with_profile, grayscale
):
    width, height = size
    planes = _planes(width // 4, height // 4)
    alpha = None
    if with_alpha:
        alpha = Image.fromarray(
            np.random.default_rng(5).integers(0, 256, (height // 4, width // 4), dtype=np.uint8)
        )
    profile = None
    if with_profile:
        profile = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
    seen = []
    manager = _manager(alpha, grayscale)
    destination = tmp_path / f"result.{output_format}"
    manager.save_from_writer(
        writer_mmap=planes,
        destination_path=str(destination),
        format=output_format,
        quality=98,
        preserve_metadata=True,
        icc_profile=profile,
        safe_exif={},
        scale=1,
        target_pixels=(width, height),
        on_picture=lambda picture, icc: seen.append(
            (picture_preview(picture, destination, 2048, icc), destination.exists())
        ),
    )
    ((from_pixels, existed),) = seen
    # The picture is handed over before its file is in place.
    assert not existed
    from_file = render_result_preview({"image_path": str(destination), "max_dimension": 2048})
    assert isinstance(from_file, PreviewReady)
    assert from_pixels == from_file


class Recorder:
    """Messages as a job sends them, with a wait for one kind."""

    def __init__(self):
        self.messages = []
        self.condition = threading.Condition()

    def __call__(self, message):
        with self.condition:
            self.messages.append(message)
            self.condition.notify_all()

    def wait_for(self, kind, timeout=10):
        with self.condition:
            assert self.condition.wait_for(
                lambda: any(isinstance(m, kind) for m in self.messages), timeout
            )
            return next(m for m in self.messages if isinstance(m, kind))


def _save(data, preview, planes=None, scale=4, cancel_event=None):
    planes = _planes(3000, 2000) if planes is None else planes
    writer = SimpleNamespace(get_array=lambda: planes, shape=planes.shape)
    return save_output(
        _manager(),
        writer,
        {},
        SimpleNamespace(scale=scale),
        data,
        cancel_event or threading.Event(),
        preview,
    )


def test_the_finished_picture_is_offered_before_its_file_and_kept_after(tmp_path, monkeypatch):
    replies = queue.Queue()
    service = ResultPreviewService(replies.put)
    sent = Recorder()
    data = _job_data(tmp_path, "result.png", "png")
    preview = ResultPicturePreview("job-1", data["output_path"], "png", sent, service)
    try:
        _save(data, preview)
        (ready,) = [m for m in sent.messages if isinstance(m, ResultPictureReady)]
        assert (ready.job_id, ready.width, ready.height) == ("job-1", 3000, 2000)
        decoded = render_result_preview(
            {"image_path": data["output_path"], "max_dimension": RESULT_PREVIEW_MAX_DIMENSION}
        )

        def no_decode(_data):
            raise AssertionError("the finished result was decoded again")

        monkeypatch.setattr(result_preview, "render_result_preview", no_decode)
        # By the job: the picture, with no path (it names no saved file).
        service.submit({"job_id": "job-1", "max_dimension": RESULT_PREVIEW_MAX_DIMENSION})
        by_job = replies.get(timeout=5)
        assert by_job == replace(decoded, image_path="", job_id="job-1")
        # By the saved file's path: the same preview, from memory.
        service.submit(
            {"image_path": data["output_path"], "max_dimension": RESULT_PREVIEW_MAX_DIMENSION}
        )
        by_path = replies.get(timeout=5)
        assert by_path == decoded
        assert (by_path.width, by_path.height) == (3000, 2000)
        # Another job's picture is not this one's.
        service.submit({"job_id": "job-0", "max_dimension": RESULT_PREVIEW_MAX_DIMENSION})
        other = replies.get(timeout=5)
        assert isinstance(other, PreviewFailed) and other.job_id == "job-0"
    finally:
        service.close()


def test_job_completed_comes_only_after_the_file_is_in_place(tmp_path, monkeypatch):
    """The order a photo job keeps, with a write held back until the test lets it go: the
    last tile; result_picture_ready, whose picture can be asked for while the file does not
    exist; job_completed only once the file exists under its final name."""
    import localsr.core.image_io as image_io

    events = Recorder()
    replies = Recorder()
    service = ResultPreviewService(replies)
    data = _job_data(tmp_path, "result.png", "png")
    final = Path(data["output_path"])
    writing, release = threading.Event(), threading.Event()
    renamed_at = []
    real_save_png = image_io._save_png
    real_publish = image_io.publish_output

    def stalled_save_png(*args, **kwargs):
        writing.set()
        assert release.wait(30)
        return real_save_png(*args, **kwargs)

    def publish(*args, **kwargs):
        digest = real_publish(*args, **kwargs)
        renamed_at.append(len(events.messages))
        return digest

    monkeypatch.setattr(image_io, "_save_png", stalled_save_png)
    monkeypatch.setattr(image_io, "publish_output", publish)
    planes = _planes(600, 400)
    writer = SimpleNamespace(get_array=lambda: planes, shape=planes.shape)
    task = _SaveTask(
        job_id="job-1",
        manager=_manager(),
        writer=SimpleNamespace(**vars(writer), cleanup=lambda: None),
        image={},
        info=SimpleNamespace(scale=1),
        data=data,
        notes=[],
        started_at=0.0,
        inference_started_at=0.0,
        emit=events,
        log=lambda _m: None,
        progress=None,
        preview=ResultPicturePreview("job-1", data["output_path"], "png", events, service),
    )
    pipeline = SavePipeline()
    try:
        pipeline.submit(task)
        assert writing.wait(10)
        ready = events.wait_for(ResultPictureReady)
        # The picture is there to show while the write is held and the file does not exist.
        service.submit({"job_id": "job-1", "max_dimension": 2048})
        shown = replies.wait_for(PreviewReady)
        assert shown.job_id == "job-1" and shown.image_path == ""
        time.sleep(0.3)
        assert not final.exists()
        assert not any(isinstance(m, JobCompleted) for m in events.messages)
        release.set()
        completed = events.wait_for(JobCompleted)
        assert final.exists() and completed.output_path == str(final)
        kinds = [type(m).__name__ for m in events.messages]
        assert kinds.index("ResultPictureReady") < kinds.index("JobCompleted")
        # The rename came before job_completed was sent.
        assert renamed_at and renamed_at[0] <= kinds.index("JobCompleted")
        assert ready.width == 600
    finally:
        release.set()
        pipeline.close()
        service.close()


def test_a_failed_write_withdraws_the_picture_and_leaves_no_file(tmp_path, monkeypatch):
    import localsr.core.image_io as image_io

    events = Recorder()
    replies = queue.Queue()
    service = ResultPreviewService(replies.put)
    data = _job_data(tmp_path, "result.png", "png")
    preview = ResultPicturePreview("job-1", data["output_path"], "png", events, service)

    def broken_publish(*_args, **_kwargs):
        raise OSError("the disk went away")

    monkeypatch.setattr(image_io, "publish_output", broken_publish)
    try:
        with pytest.raises(OSError, match="went away"):
            _save(data, preview, _planes(300, 200), scale=1)
        assert not Path(data["output_path"]).exists()
        assert [p.name for p in tmp_path.iterdir()] == []
        # It may have been offered while the write ran; it is not offered after the failure,
        # and nothing was kept for the path.
        service.submit({"job_id": "job-1", "max_dimension": 2048})
        assert isinstance(replies.get(timeout=5), PreviewFailed)
        assert service.cache == {}
    finally:
        service.close()


def test_a_changed_file_is_decoded_again(tmp_path, monkeypatch):
    emitted = queue.Queue()
    service = ResultPreviewService(emitted.put)
    data = _job_data(tmp_path, "result.png", "png")
    preview = ResultPicturePreview("job-1", data["output_path"], "png", None, service)
    try:
        _save(data, preview, _planes(600, 400), scale=1)
        Image.new("RGB", (60, 40), (1, 2, 3)).save(data["output_path"])
        decoded = []
        real = result_preview.render_result_preview
        monkeypatch.setattr(
            result_preview, "render_result_preview", lambda d: decoded.append(1) or real(d)
        )
        service.submit({"image_path": data["output_path"], "max_dimension": 2048})
        answer = emitted.get(timeout=5)
        assert decoded == [1]
        assert (answer.width, answer.height) == (60, 40)
    finally:
        service.close()


@pytest.mark.parametrize("output_format", ["jpg", "webp"])
def test_a_lossy_files_picture_is_offered_but_its_file_preview_comes_from_the_file(
    tmp_path, output_format
):
    events = Recorder()
    replies = queue.Queue()
    service = ResultPreviewService(replies.put)
    data = _job_data(tmp_path, f"result.{output_format}", output_format)
    preview = ResultPicturePreview("job-1", data["output_path"], output_format, events, service)
    try:
        _save(data, preview, _planes(300, 200), scale=1)
        assert [type(m).__name__ for m in events.messages] == ["ResultPictureReady"]
        assert Path(data["output_path"]).exists()
        # Not kept for the file: its pixels are not the picture's.
        assert service.cache == {}
        service.submit({"job_id": "job-1", "max_dimension": 2048})
        assert replies.get(timeout=5).job_id == "job-1"
    finally:
        service.close()
