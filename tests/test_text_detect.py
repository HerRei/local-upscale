"""Engine `text_detect_request` (H5a): finds lines of text off the main loop and cancels cleanly."""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from localsr.core import repair, text_recovery
from localsr.protocol.messages import TextDetectRequest
from localsr.worker.request_validation import InvalidRequest, validate_text_detect_request
from tests.test_text_recovery import DarkIsText


def _request(tmp_path: Path, **change: object) -> dict[str, object]:
    data: dict[str, object] = {
        "request_id": 7,
        "image_path": str(tmp_path / "page.png"),
        "sensitivity": 0.5,
    }
    data.update(change)
    return data


def _page(width: int = 400, height: int = 300) -> np.ndarray:
    """White photo with two dark bars standing for lines of text (bottom bar first in array)."""
    page = np.full((height, width, 3), 255, dtype=np.uint8)
    page[40:70, 50:250] = 0
    page[180:210, 60:320] = 0
    return page


def test_the_request_is_validated(tmp_path: Path) -> None:
    validate_text_detect_request(_request(tmp_path))
    for change in (
        {"sensitivity": 1.5},
        {"sensitivity": -0.1},
        {"request_id": 0},
        {"request_id": True},
        {"image_path": ""},
        {"image_path": "a\0b"},
        {"extra": 1},
    ):
        with pytest.raises(InvalidRequest):
            validate_text_detect_request(_request(tmp_path, **change))
    data = _request(tmp_path)
    del data["sensitivity"]
    with pytest.raises(InvalidRequest):
        validate_text_detect_request(data)
    assert json.loads(TextDetectRequest(**_request(tmp_path)).to_json())["type"] == (
        "text_detect_request"
    )


def test_the_engine_lists_text_detect_only_with_onnxruntime(monkeypatch) -> None:
    from localsr.worker.server import _engine_features

    assert "text_detect" in _engine_features([])
    monkeypatch.setattr(repair, "has_onnxruntime", lambda: False)
    assert "text_detect" not in _engine_features([])


def test_find_text_returns_corners_top_to_bottom_and_uses_sensitivity(
    tmp_path: Path, monkeypatch
) -> None:
    from localsr.worker.text_find import find_text

    seen: list[tuple[float, float]] = []
    real_thresholds = text_recovery.thresholds

    def record_thresholds(sensitivity: float) -> tuple[float, float]:
        pair = real_thresholds(sensitivity)
        seen.append(pair)
        return pair

    monkeypatch.setattr(text_recovery, "has_onnxruntime", lambda: True)
    monkeypatch.setattr(text_recovery, "detector_file", lambda **_kw: Path("detector.onnx"))
    monkeypatch.setattr(text_recovery, "open_detector", lambda _path: DarkIsText())
    monkeypatch.setattr(text_recovery, "thresholds", record_thresholds)

    Image.fromarray(_page()).save(tmp_path / "page.png")
    answer = find_text(_request(tmp_path, sensitivity=0.75))
    assert (answer.request_id, answer.width, answer.height) == (7, 400, 300)
    assert len(answer.lines) == 2
    assert all(len(corners) == 8 for corners in answer.lines)
    # Ordered top to bottom by the top corner's y.
    assert min(answer.lines[0][1::2]) < min(answer.lines[1][1::2])
    assert seen == [real_thresholds(0.75)]
    payload = json.loads(answer.to_json())
    assert payload["type"] == "text_detected"
    assert payload["data"]["lines"] == answer.lines


def test_the_server_answers_a_bad_request_with_its_id(tmp_path: Path, monkeypatch) -> None:
    from localsr.worker import server

    sent = []
    monkeypatch.setattr(server, "send_message", sent.append)
    worker = server.WorkerServer.__new__(server.WorkerServer)
    worker._answer_text_detect(_request(tmp_path, sensitivity=4))
    assert [(m.request_id, "sensitivity" in m.error_message) for m in sent] == [(7, True)]
    sent.clear()
    worker._answer_text_detect({"nonsense": True})
    assert sent[0].level == "error"


def test_text_detect_runs_off_the_engines_main_loop(tmp_path: Path, monkeypatch) -> None:
    from localsr.worker import server, text_find

    gate, entered = threading.Event(), threading.Event()
    sent = []

    def slow_search(data, *, cancel_event, check_cancelled):
        entered.set()
        gate.wait(10)
        check_cancelled()
        return "answer"

    monkeypatch.setattr(text_find, "find_text", slow_search)
    monkeypatch.setattr(server, "send_message", sent.append)
    worker = server.WorkerServer.__new__(server.WorkerServer)
    worker.text_searches = text_find.TextSearches(sent.append)
    handled = threading.Thread(target=worker._answer_text_detect, args=(_request(tmp_path),))
    handled.start()
    try:
        handled.join(2)
        assert not handled.is_alive(), "the request holds up the engine until the search is done"
        assert entered.wait(2)
        assert sent == []
    finally:
        gate.set()
    worker.text_searches.threads[0].join(5)
    assert sent == ["answer"]


def test_cancel_request_stops_waiting_and_running_searches_and_downloads(
    tmp_path: Path, monkeypatch
) -> None:
    from localsr.worker import text_find

    started = threading.Event()
    sent = []

    def search(data, *, cancel_event, check_cancelled):
        started.set()
        while not cancel_event.is_set():
            check_cancelled()
            time.sleep(0.01)
        raise InterruptedError("cancelled")

    monkeypatch.setattr(text_find, "find_text", search)
    searches = text_find.TextSearches(sent.append)
    first = searches.start(_request(tmp_path, request_id=1))
    assert started.wait(2)
    second = searches.start(_request(tmp_path, request_id=2))
    assert searches.cancel("text:2") and searches.cancel("text:1")
    assert (
        not searches.cancel("dust:1")
        and not searches.cancel("text:")
        and not searches.cancel("text:x")
    )
    first.join(5)
    second.join(5)
    assert sorted((m.request_id, m.error_message) for m in sent) == [
        (1, "Stopped."),
        (2, "Stopped."),
    ]
    assert searches._cancelled == set()


def test_shutdown_stops_a_search_and_an_error_is_answered(tmp_path: Path, monkeypatch) -> None:
    from localsr.worker import text_find

    sent = []
    shutdown = threading.Event()
    monkeypatch.setattr(
        text_find,
        "find_text",
        lambda data, *, cancel_event, check_cancelled: (shutdown.set(), check_cancelled())[1],
    )
    searches = text_find.TextSearches(sent.append, shutdown)
    searches.start(_request(tmp_path, request_id=3)).join(5)
    assert [(m.request_id, m.error_message) for m in sent] == [(3, "Stopped.")]
    sent.clear()
    monkeypatch.setattr(
        text_find, "find_text", lambda data, *, cancel_event, check_cancelled: 1 / 0
    )
    text_find.TextSearches(sent.append).start(_request(tmp_path, request_id=4)).join(5)
    assert [m.request_id for m in sent] == [4] and "division" in sent[0].error_message
