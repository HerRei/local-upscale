"""speed_probe_v1 on the worker: the request, the gates, the messages, the feature."""

from __future__ import annotations

import json
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from localsr.core.model_catalog import CATALOG_BY_ID
from localsr.worker import server as module
from localsr.worker.request_validation import InvalidRequest, validate_speed_probe_request

QUICK = CATALOG_BY_ID["localsr_quick_x4_v1"]


def request(**item):
    entry = {
        "model_id": QUICK.model_id,
        "path": "/m/quick.pth",
        "kind": "tiled",
        "device": "mps",
        "precision": "fp16",
        "tile": 256,
        "halo": 16,
        "neural_engine": False,
    }
    return {"job_id": "probe-1", "items": [{**entry, **item}]}


def test_the_engine_advertises_speed_probe_v1():
    assert "speed_probe_v1" in module._engine_features([])


def test_a_good_request_passes():
    validate_speed_probe_request(request())
    kandinsky = request(kind="kandinsky", bundle="/m/k", factor=2)
    del kandinsky["items"][0]["path"]
    validate_speed_probe_request(kandinsky)


@pytest.mark.parametrize(
    "bad",
    [
        {"kind": "huge"},
        {"tile": 8},
        {"tile": 4096},
        {"halo": -1},
        {"precision": "fp8"},
        {"factor": 3},
        {"surprise": True},
        {"path": ""},
    ],
)
def test_a_bad_item_is_refused(bad):
    with pytest.raises(InvalidRequest):
        validate_speed_probe_request(request(**bad))


def test_a_tiled_item_needs_its_path_and_a_kandinsky_item_its_bundle():
    without_path = request()
    del without_path["items"][0]["path"]
    with pytest.raises(InvalidRequest, match="needs a path"):
        validate_speed_probe_request(without_path)
    with pytest.raises(InvalidRequest, match="needs a bundle"):
        validate_speed_probe_request(request(kind="kandinsky"))


def test_no_items_and_no_job_id_are_refused():
    with pytest.raises(InvalidRequest):
        validate_speed_probe_request({"job_id": "p", "items": []})
    with pytest.raises(InvalidRequest):
        validate_speed_probe_request({"items": request()["items"]})


def fake_worker(tmp_path: Path, *, installed=True):
    quick_path = tmp_path / QUICK.filename
    if installed:
        quick_path.write_bytes(b"fake")
    return SimpleNamespace(
        cancel_event=threading.Event(),
        engine=SimpleNamespace(neural_engine_enabled=True, status_callback=None),
        model_adapter=SimpleNamespace(),
        model_store=SimpleNamespace(
            path_for=lambda _model: quick_path, is_installed=lambda _model: True
        ),
    ), quick_path


def capture(monkeypatch):
    events: list[dict] = []
    monkeypatch.setattr(
        module, "send_message", lambda event: events.append(json.loads(event.to_json()))
    )
    return events


def test_a_probe_sends_one_item_per_model_then_done(monkeypatch, tmp_path):
    events = capture(monkeypatch)
    worker, quick_path = fake_worker(tmp_path)
    seen = []

    def fake_run(items, job_id, **kwargs):
        for item in items:
            seen.append((item.model_id, kwargs["resolve"](item)))
            kwargs["send_item"](
                {
                    "job_id": job_id, "model_id": item.model_id, "device": item.device,
                    "backend": "mps", "precision": "float16", "tile": 256, "halo": 16,
                    "unit": "out_mp", "seconds": 0.5, "samples": 4, "cv_percent": 1.0,
                    "load_seconds": 2.0, "status": "ok", "reason": "", "neural_engine": False,
                }
            )  # fmt: skip
        return len(items), False

    monkeypatch.setattr("localsr.core.speed_probe.run_speed_probe", fake_run)
    module.WorkerServer._run_speed_probe(worker, "probe-1", request(path=str(quick_path)))
    assert [e["type"] for e in events] == ["speed_probe_item", "speed_probe_done"]
    assert seen == [(QUICK.model_id, str(quick_path.resolve()))]
    assert events[-1]["data"] == {"job_id": "probe-1", "items": 1, "cancelled": False}


def resolve_with(worker, **item):
    from localsr.core.speed_probe import ProbeItem

    entry = request(**item)["items"][0]
    return module.WorkerServer._resolve_probe_item(worker, ProbeItem.from_request(entry))


def test_only_the_librarys_own_installed_copy_is_timed(tmp_path):
    from localsr.core.speed_probe import NotTimed

    worker, quick_path = fake_worker(tmp_path)
    assert resolve_with(worker, path=str(quick_path)) == str(quick_path.resolve())
    other = tmp_path / "other.pth"
    other.write_bytes(b"x")
    with pytest.raises(NotTimed, match="library's copy"):
        resolve_with(worker, path=str(other))
    with pytest.raises(NotTimed, match="Only models of the library"):
        resolve_with(worker, model_id="my_custom_model", path=str(other))


def test_a_model_that_is_not_installed_is_missing_and_never_downloaded(tmp_path):
    worker, quick_path = fake_worker(tmp_path, installed=False)
    with pytest.raises(FileNotFoundError):
        resolve_with(worker, path=str(quick_path))
    assert not quick_path.exists()


def test_a_busy_worker_and_a_bad_request_answer_with_done_and_an_error(monkeypatch, tmp_path):
    events = capture(monkeypatch)
    worker = SimpleNamespace(active_job_id="job-9")
    module.WorkerServer._handle_speed_probe(worker, request())
    assert events[-1]["type"] == "speed_probe_done"
    assert events[-1]["data"]["error_message"] == "The inference worker is already busy."
    module.WorkerServer._handle_speed_probe(worker, {"job_id": "p2", "items": []})
    assert events[-1]["data"]["job_id"] == "p2" and "items" in events[-1]["data"]["error_message"]


def test_a_probe_is_a_job_request_so_it_waits_for_the_slot():
    assert "speed_probe_request" in module.JOB_REQUESTS
