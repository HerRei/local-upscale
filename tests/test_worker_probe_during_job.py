"""A photo or reference image added while a job runs gets its preview now, not after the job.

The edit queue (EQ E-2) lets references and photos be added during a run; their probes must not
wait behind a long upscale or edit on the engine's main loop.
"""

from __future__ import annotations

import io
import json
import sys
import time

from PIL import Image

from localsr.worker import server as worker_server
from localsr.worker.server import WorkerServer


def _server(monkeypatch):
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))
    server = WorkerServer()
    sent = []
    monkeypatch.setattr(worker_server, "send_message", sent.append)
    return server, sent


def _probe(path) -> str:
    return json.dumps(
        {"type": "media_probe_request", "data": {"media_path": str(path), "max_dimension": 256}}
    )


def _answers(sent, path, timeout=20.0):
    """The answers about `path` (its preview or its failure), once one has arrived."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        found = [
            message
            for message in list(sent)
            if type(message).__name__ in ("MediaInfo", "MediaProbeFailed")
            and message.media_path == str(path)
        ]
        if found:
            return found
        time.sleep(0.01)
    raise AssertionError(f"no answer about {path}: {sent}")


def test_a_photo_probed_while_a_job_runs_is_answered_without_the_main_loop(monkeypatch, tmp_path):
    server, sent = _server(monkeypatch)
    photo = tmp_path / "harbour.png"
    Image.new("RGB", (48, 32), (200, 120, 40)).save(photo)
    server.active_job_id = "job-1"
    server._read_line(_probe(photo))
    (answer,) = _answers(sent, photo)
    assert type(answer).__name__ == "MediaInfo"
    assert (answer.media_kind, answer.width, answer.height) == ("image", 48, 32)
    assert answer.jpeg_base64
    # The main loop, busy with the job, was never asked.
    assert server.message_queue.empty()


def test_a_file_that_cannot_be_read_while_a_job_runs_is_reported_as_failed(monkeypatch, tmp_path):
    server, sent = _server(monkeypatch)
    broken = tmp_path / "broken.png"
    broken.write_bytes(b"not a picture")
    server.active_job_id = "job-1"
    server._read_line(_probe(broken))
    (answer,) = _answers(sent, broken)
    assert type(answer).__name__ == "MediaProbeFailed"
    assert answer.error_message
    assert server.message_queue.empty()


def test_probes_during_a_job_are_answered_one_after_another_in_order(monkeypatch, tmp_path):
    server, sent = _server(monkeypatch)
    photos = []
    for index in range(3):
        photo = tmp_path / f"photo-{index}.png"
        Image.new("RGB", (16 + index, 16), (index * 40, 0, 0)).save(photo)
        photos.append(photo)
    server.active_job_id = "job-1"
    for photo in photos:
        server._read_line(_probe(photo))
    for photo in photos:
        _answers(sent, photo)
    infos = [message.media_path for message in sent if type(message).__name__ == "MediaInfo"]
    assert infos == [str(photo) for photo in photos]


def test_an_idle_worker_still_probes_on_its_main_loop(monkeypatch, tmp_path):
    server, sent = _server(monkeypatch)
    photo = tmp_path / "idle.png"
    Image.new("RGB", (8, 8)).save(photo)
    server._read_line(_probe(photo))
    assert server.message_queue.get_nowait()["type"] == "media_probe_request"
    assert sent == []
