"""The photo check's side service (docs/design/autopilot.md, 8.1 and 8.2): every request ends in
exactly one of three answers, a newer request replaces the waiting one, a running check
finishes, and nothing waits behind a job. The check itself is faked here; it is lane AP-diag's
`localsr.core.diagnosis.check_photo`."""

from __future__ import annotations

import hashlib
import json
import os
import sys
import threading
import time
import types
from dataclasses import replace

import pytest

from localsr.protocol.messages import DiagnoseRequest
from localsr.worker import diagnosis as service_module
from localsr.worker.diagnosis import DiagnosisService

FOUND = {
    "schema": 1,
    "preprocessing": "p1",
    "calibration": "c1",
    "defects": {
        "noise": {"severity": 0.71, "level": "strong", "sure": True, "evidence": {"iso": 6400}},
        "jpeg": {"severity": 0.31, "level": "slight", "sure": True, "evidence": {}},
    },
    "regions": [{"x": 0, "y": 0, "size": 224, "noise": 0.78, "jpeg": 0.28}],
}


class Unsupported(Exception):
    def __init__(self, reason, message):
        super().__init__(message)
        self.reason = reason
        self.message = message


class FakeCheck:
    """Stands in for check_photo: records its calls, can hold a check until released."""

    def __init__(self, answer=None, raises=None):
        self.answer = dict(FOUND if answer is None else answer)
        self.raises = raises
        self.calls: list[dict] = []
        self.threads: list[str] = []
        self.hold = threading.Event()
        self.hold.set()
        self.started = threading.Event()

    def __call__(self, path, **options):
        self.calls.append({"path": path, **options})
        self.threads.append(threading.current_thread().name)
        self.started.set()
        assert self.hold.wait(10)
        if self.raises is not None:
            raise self.raises
        return dict(self.answer, media_path=path)


class Answers:
    def __init__(self):
        self.messages: list[dict] = []
        self.lock = threading.Lock()
        self.arrived = threading.Condition(self.lock)

    def __call__(self, message):
        with self.arrived:
            self.messages.append(json.loads(message.to_json()))
            self.arrived.notify_all()

    def wait_for(self, count, timeout=10):
        with self.arrived:
            assert self.arrived.wait_for(lambda: len(self.messages) >= count, timeout), (
                self.messages
            )
            return list(self.messages)

    def by_request(self):
        found: dict[str, list[str]] = {}
        for message in self.messages:
            found.setdefault(message["data"]["request_id"], []).append(message["type"])
        return found


def _service(check, unsupported=Unsupported):
    answers = Answers()
    return DiagnosisService(answers, load_check=lambda: (check, unsupported)), answers


def _request(path, request_id="r1", generation=1, **extra):
    data = json.loads(DiagnoseRequest(request_id, generation, str(path)).to_json())["data"]
    data.update(extra)
    return data


@pytest.fixture
def photo(tmp_path):
    path = tmp_path / "IMG_0412.jpg"
    path.write_bytes(b"\xff\xd8 not decoded by the fake check")
    return path


def test_a_check_is_answered_with_its_findings_and_the_file_as_it_was_opened(photo):
    check = FakeCheck()
    service, answers = _service(check)
    service.submit(_request(photo))
    (answer,) = answers.wait_for(1)
    service.close()
    assert answer["type"] == "diagnosis"
    data = answer["data"]
    stat = os.stat(photo)
    assert data["file_identity"] == {
        "size": stat.st_size,
        "modified": stat.st_mtime_ns,
        "inode": stat.st_ino,
        "device": stat.st_dev,
    }
    assert (data["request_id"], data["generation"], data["media_path"]) == ("r1", 1, str(photo))
    assert data["defects"] == FOUND["defects"] and data["regions"] == FOUND["regions"]
    assert (data["schema"], data["preprocessing"], data["calibration"]) == (1, "p1", "c1")
    # The rules: no model, no file.
    assert data["model_id"] == ""
    assert check.calls[0]["model_path"] is None and check.calls[0]["model_sha256"] is None
    assert (check.calls[0]["max_crops"], check.calls[0]["threads"]) == (9, 2)
    assert data["elapsed_seconds"] >= 0


def test_a_newer_request_replaces_the_waiting_one_and_the_running_check_finishes(photo):
    check = FakeCheck()
    check.hold.clear()
    service, answers = _service(check)
    service.submit(_request(photo, "first", 1))
    assert check.started.wait(5)
    # The first check runs; the second waits and is replaced by the third.
    service.submit(_request(photo, "second", 2))
    service.submit(_request(photo, "third", 3))
    (replaced,) = answers.wait_for(1)
    assert replaced == {
        "type": "diagnosis_cancelled",
        "data": {"request_id": "second", "generation": 2},
    }
    check.hold.set()
    answers.wait_for(3)
    service.close()
    assert answers.by_request() == {
        "second": ["diagnosis_cancelled"],
        "first": ["diagnosis"],
        "third": ["diagnosis"],
    }
    assert [call["path"] for call in check.calls] == [str(photo), str(photo)]


def test_the_check_runs_on_its_own_thread_and_a_request_never_waits_for_it(photo):
    check = FakeCheck()
    check.hold.clear()
    service, answers = _service(check)
    service.submit(_request(photo, "first", 1))
    assert check.started.wait(5)
    started = time.monotonic()
    service.submit(_request(photo, "second", 2))
    # Submitting while a check runs returns at once.
    assert time.monotonic() - started < 0.5
    check.hold.set()
    answers.wait_for(2)
    service.close()
    assert set(check.threads) == {"diagnosis"}
    assert threading.current_thread().name != "diagnosis"


def test_many_requests_from_many_threads_each_get_exactly_one_answer(photo):
    check = FakeCheck()
    service, answers = _service(check)
    ids = [f"r{index}" for index in range(200)]

    def send(chunk):
        for request_id in chunk:
            service.submit(_request(photo, request_id, int(request_id[1:]) + 1))

    senders = [threading.Thread(target=send, args=(ids[start::4],)) for start in range(4)]
    for sender in senders:
        sender.start()
    for sender in senders:
        sender.join()
    answers.wait_for(len(ids))
    service.close()
    found = answers.by_request()
    assert set(found) == set(ids)
    assert all(len(kinds) == 1 for kinds in found.values()), found
    assert all(kinds[0] in ("diagnosis", "diagnosis_cancelled") for kinds in found.values())


def test_a_picture_the_check_does_not_read_is_answered_with_its_reason(photo):
    check = FakeCheck(raises=Unsupported("unsupported", "HDR pictures are not checked yet."))
    service, answers = _service(check)
    service.submit(_request(photo))
    (answer,) = answers.wait_for(1)
    service.close()
    assert answer == {
        "type": "diagnosis_failed",
        "data": {
            "request_id": "r1",
            "generation": 1,
            "media_path": str(photo),
            "reason": "unsupported",
            "error_message": "HDR pictures are not checked yet.",
        },
    }


def test_a_failing_check_says_so_without_naming_the_photo(photo, capfd):
    check = FakeCheck(raises=RuntimeError(f"cannot decode {photo}"))
    service, answers = _service(check)
    service.submit(_request(photo))
    (answer,) = answers.wait_for(1)
    service.close()
    assert answer["type"] == "diagnosis_failed"
    assert answer["data"]["reason"] == "error"
    assert answer["data"]["error_message"] == "Could not check this photo."
    logged = capfd.readouterr()
    assert photo.name not in logged.err + logged.out
    assert "RuntimeError" in logged.err


def test_a_cancelled_check_is_answered_cancelled(photo):
    service, answers = _service(FakeCheck(raises=InterruptedError()))
    service.submit(_request(photo))
    (answer,) = answers.wait_for(1)
    service.close()
    assert answer["type"] == "diagnosis_cancelled"


def test_an_engine_without_the_check_answers_every_request(photo):
    answers = Answers()

    def missing():
        raise ModuleNotFoundError("localsr.core.diagnosis")

    service = DiagnosisService(answers, load_check=missing)
    service.submit(_request(photo))
    (answer,) = answers.wait_for(1)
    service.close()
    assert answer["data"]["reason"] == "unavailable"


def test_a_video_frame_is_not_checked_yet(photo):
    check = FakeCheck()
    service, answers = _service(check)
    service.submit(_request(photo, frame_index=12))
    (answer,) = answers.wait_for(1)
    service.close()
    assert (answer["type"], answer["data"]["reason"]) == ("diagnosis_failed", "unsupported")
    assert not check.calls


def test_a_photo_that_changes_during_the_check_is_not_answered_with_findings(photo):
    def rewrite(path, **_options):
        with open(path, "ab") as stream:
            stream.write(b"more")
        return dict(FOUND)

    service, answers = _service(rewrite)
    service.submit(_request(photo))
    (answer,) = answers.wait_for(1)
    service.close()
    assert (answer["type"], answer["data"]["reason"]) == ("diagnosis_failed", "changed")


def test_a_missing_photo_is_answered_without_its_name(tmp_path):
    check = FakeCheck()
    service, answers = _service(check)
    gone = tmp_path / "gone.jpg"
    service.submit(_request(gone))
    (answer,) = answers.wait_for(1)
    service.close()
    assert answer["data"]["reason"] == "unreadable"
    assert "gone" not in answer["data"]["error_message"]
    assert not check.calls


def test_an_answer_without_findings_is_a_failure(photo):
    service, answers = _service(lambda path, **_: {"schema": 1})
    service.submit(_request(photo))
    (answer,) = answers.wait_for(1)
    service.close()
    assert answer["data"]["reason"] == "error"


@pytest.fixture
def check_model(tmp_path, monkeypatch):
    """A catalog check model whose file is the given bytes."""
    from localsr.core import model_catalog

    weights = tmp_path / "check.onnx"
    weights.write_bytes(b"check weights")
    model = replace(
        model_catalog.PENDING_DIAGNOSIS_MODEL,
        size_bytes=weights.stat().st_size,
        sha256=hashlib.sha256(weights.read_bytes()).hexdigest(),
        download_url="https://example.invalid/check.onnx",
    )
    monkeypatch.setitem(model_catalog.CATALOG_BY_ID, model.model_id, model)
    return model, weights


def test_the_model_file_is_checked_against_the_catalog_before_the_check_loads_it(
    photo, check_model
):
    model, weights = check_model
    check = FakeCheck()
    service, answers = _service(check)
    service.submit(_request(photo, model_id=model.model_id, model_path=str(weights)))
    (answer,) = answers.wait_for(1)
    assert answer["type"] == "diagnosis"
    assert answer["data"]["model_id"] == model.model_id
    assert check.calls[0]["model_path"] == str(weights)
    assert check.calls[0]["model_sha256"] == model.sha256

    weights.write_bytes(b"other weights")
    service.submit(_request(photo, "r2", 2, model_id=model.model_id, model_path=str(weights)))
    answers.wait_for(2)
    service.close()
    assert answers.messages[1]["type"] == "diagnosis_failed"
    assert answers.messages[1]["data"]["reason"] == "model"
    assert len(check.calls) == 1


def test_a_model_the_catalog_does_not_list_as_a_check_model_is_refused(photo, tmp_path):
    check = FakeCheck()
    service, answers = _service(check)
    upscaler = tmp_path / "x.pth"
    upscaler.write_bytes(b"x")
    service.submit(_request(photo, model_id="hat_s_x4", model_path=str(upscaler)))
    answers.wait_for(1)
    service.submit(_request(photo, "r2", 2, model_id="localsr_diagnosis_v1", model_path="/m"))
    answers.wait_for(2)
    service.close()
    assert [message["data"]["reason"] for message in answers.messages] == ["model", "model"]
    assert not check.calls


def test_a_check_beside_a_gpu_job_runs_at_low_priority(photo, monkeypatch):
    lowered: list[str] = []
    restored: list[str] = []

    def lower():
        lowered.append(threading.current_thread().name)
        return lambda: restored.append(threading.current_thread().name)

    monkeypatch.setattr(service_module, "_lower_thread_priority", lower)
    service, answers = _service(FakeCheck())
    service.submit(_request(photo, "plain", 1))
    answers.wait_for(1)
    service.submit(_request(photo, "beside", 2, low_priority=True))
    answers.wait_for(2)
    service.close()
    assert lowered == ["diagnosis"] and restored == ["diagnosis"]


def test_shutting_down_answers_the_waiting_request_and_later_ones(photo):
    check = FakeCheck()
    check.hold.clear()
    service, answers = _service(check)
    service.submit(_request(photo, "running", 1))
    assert check.started.wait(5)
    service.submit(_request(photo, "waiting", 2))
    closer = threading.Thread(target=service.close)
    closer.start()
    time.sleep(0.05)
    assert service.stop.is_set() and service.stop()
    check.hold.set()
    closer.join(5)
    service.submit(_request(photo, "late", 3))
    answers.wait_for(3)
    assert answers.by_request() == {
        "waiting": ["diagnosis_cancelled"],
        "running": ["diagnosis"],
        "late": ["diagnosis_cancelled"],
    }
    # The check was handed the signal it may stop on.
    assert check.calls[0]["cancel"] is service.stop


def test_a_worker_without_requests_starts_no_thread():
    service = DiagnosisService(Answers())
    service.close()
    assert service.thread is None


def _fake_module(check, monkeypatch):
    module = types.ModuleType("localsr.core.diagnosis")
    module.check_photo = check
    module.DiagnosisUnsupported = Unsupported
    monkeypatch.setitem(sys.modules, "localsr.core.diagnosis", module)


def test_the_engine_lists_the_feature_only_when_the_check_imports(monkeypatch):
    from localsr.worker.server import _engine_features

    monkeypatch.setitem(sys.modules, "localsr.core.diagnosis", None)
    assert "diagnosis" not in _engine_features([])
    _fake_module(FakeCheck(), monkeypatch)
    assert "diagnosis" in _engine_features([])


def test_the_worker_answers_a_check_beside_its_job_loop(photo, monkeypatch):
    from localsr.worker import server

    answers = Answers()
    monkeypatch.setattr(server, "send_message", answers)
    _fake_module(FakeCheck(), monkeypatch)
    worker = server.WorkerServer()
    worker._read_line(json.dumps({"type": "diagnose_request", "data": _request(photo)}))
    # Nothing waits in the job loop's queue.
    assert worker.message_queue.empty()
    (answer,) = answers.wait_for(1)
    worker.diagnosis.close()
    assert answer["type"] == "diagnosis"


def test_the_worker_refuses_a_request_outside_the_schema_with_its_identity(photo, monkeypatch):
    from localsr.worker import server

    answers = Answers()
    monkeypatch.setattr(server, "send_message", answers)
    worker = server.WorkerServer()
    worker._read_line(
        json.dumps({"type": "diagnose_request", "data": _request(photo, max_crops=10)})
    )
    worker._read_line(json.dumps({"type": "diagnose_request", "data": {"media_path": "x"}}))
    first, second = answers.wait_for(2)
    worker.diagnosis.close()
    assert first["type"] == "diagnosis_failed"
    assert (first["data"]["reason"], first["data"]["request_id"]) == ("invalid", "r1")
    assert "max_crops" in first["data"]["error_message"]
    assert second["type"] == "log" and second["data"]["message"].startswith("Protocol error")


def test_the_request_is_held_to_the_schema(photo):
    from localsr.worker.request_validation import InvalidRequest, validate_diagnose_request

    validate_diagnose_request(_request(photo))
    validate_diagnose_request(_request(photo, model_id="m", model_path=str(photo), threads=4))
    for bad, field in (
        (_request(photo, model_id="m"), "model_path"),
        (_request(photo, model_path=str(photo)), "model_id"),
        (_request(photo, threads=0), "threads"),
        (_request(photo, max_crops=10), "max_crops"),
        (_request(photo, generation=0), "generation"),
        (_request(photo, request_id=""), "request_id"),
        (_request(photo, frame_index=-2), "frame_index"),
        (dict(_request(photo), path="x"), "path"),
    ):
        with pytest.raises(InvalidRequest, match=field):
            validate_diagnose_request(bad)


def test_candidate_n_stays_out_of_the_catalog_until_its_file_is_published():
    from localsr.core import model_catalog
    from localsr.core.model_catalog import (
        MODEL_CATALOG,
        PENDING_DIAGNOSIS_MODEL,
        ModelPurpose,
        released_diagnosis_models,
    )

    assert PENDING_DIAGNOSIS_MODEL.size_bytes == 6_958_397
    assert (
        PENDING_DIAGNOSIS_MODEL.sha256
        == "6dc4be40432b1f9f165e893b3f3981bdd5571f092225330e9e983ac3663f4d69"
    )
    assert PENDING_DIAGNOSIS_MODEL.download_url == (
        "https://github.com/HerRei/localsr-app-models/releases/download/v1/"
        "localsr_diagnosis_v2.onnx"
    )
    assert PENDING_DIAGNOSIS_MODEL.license_name == "PolyForm-Shield-1.0.0"
    assert PENDING_DIAGNOSIS_MODEL.model_id in model_catalog.CATALOG_BY_ID
    assert any(ModelPurpose.DIAGNOSIS in model.purposes for model in MODEL_CATALOG)
    assert released_diagnosis_models() == (PENDING_DIAGNOSIS_MODEL,)
    unpublished = replace(PENDING_DIAGNOSIS_MODEL, download_url="")
    assert released_diagnosis_models((unpublished,)) == ()
    # Never a fix, an upscaler or a preset's choice.
    assert PENDING_DIAGNOSIS_MODEL.preset_eligible is False
    assert PENDING_DIAGNOSIS_MODEL.fixes == () and PENDING_DIAGNOSIS_MODEL.content == ()
    assert PENDING_DIAGNOSIS_MODEL.stage_kind == "diagnosis"
    assert PENDING_DIAGNOSIS_MODEL.rights_status == "verified"


def test_a_check_opens_no_socket(photo, monkeypatch, check_model):
    """docs/design/autopilot.md, 8.6: nothing about a photo leaves the computer."""
    import socket

    def refuse(*_args, **_kwargs):
        raise AssertionError("the photo check opened a socket")

    monkeypatch.setattr(socket, "socket", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    model, weights = check_model
    service, answers = _service(FakeCheck())
    service.submit(_request(photo, model_id=model.model_id, model_path=str(weights)))
    (answer,) = answers.wait_for(1)
    service.close()
    assert answer["type"] == "diagnosis"


def test_windows_thread_priority_sets_64bit_handle_argtypes_and_restype(monkeypatch):
    import ctypes
    import sys
    import types
    from ctypes import wintypes

    from localsr.worker.diagnosis import _lower_thread_priority

    pseudo_handle = 0xFFFFFFFFFFFFFFFE
    calls: list[tuple[str, object]] = []

    class FakeFn:
        def __init__(self, name, impl):
            self.name = name
            self._impl = impl
            self.argtypes = None
            self.restype = ctypes.c_int

        def __call__(self, *args):
            return self._impl(self, *args)

    def get_current_thread(fn):
        assert fn.restype == wintypes.HANDLE
        assert fn.argtypes == []
        return pseudo_handle

    def get_thread_priority(fn, handle):
        assert fn.argtypes == [wintypes.HANDLE]
        assert fn.restype == ctypes.c_int
        assert handle == pseudo_handle
        return 0

    def set_thread_priority(fn, handle, priority):
        assert fn.argtypes == [wintypes.HANDLE, ctypes.c_int]
        assert fn.restype == wintypes.BOOL
        assert handle == pseudo_handle
        calls.append(("set", priority))
        return 1

    fake_kernel = types.SimpleNamespace(
        GetCurrentThread=FakeFn("GetCurrentThread", get_current_thread),
        GetThreadPriority=FakeFn("GetThreadPriority", get_thread_priority),
        SetThreadPriority=FakeFn("SetThreadPriority", set_thread_priority),
    )
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(
        ctypes, "windll", types.SimpleNamespace(kernel32=fake_kernel), raising=False
    )

    restore = _lower_thread_priority()
    assert restore is not None
    assert calls == [("set", -1)]
    restore()
    assert calls == [("set", -1), ("set", 0)]
