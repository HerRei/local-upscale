"""The model library's times: the engine answers with what its speed table has measured."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from localsr.core import speed_table
from localsr.core.speed_table import SpeedTable
from localsr.protocol.messages import ModelSpeedsRequest
from localsr.worker import server
from localsr.worker.model_speeds import model_speeds
from localsr.worker.request_validation import InvalidRequest, validate_model_speeds_request

REQUEST = "mps|fp16|True"


def _table(tmp_path):
    table = SpeedTable(tmp_path / "speeds.json")
    table.record("hat_s_x4", "mps", "fp16", REQUEST, 3.0)
    # Measured under another request (the Neural Engine switched off): not this request's.
    table.record("hat_l_x4_imagenet", "mps", "fp16", "mps|fp16|False", 9.0)
    # A model with its face model is measured as the two together.
    table.record("hat_s_x4+hat_s_x4_face", "mps", "fp16", REQUEST, 5.0)
    return table


def test_model_speeds_returns_the_entries_of_one_request_for_single_models(tmp_path):
    speeds = model_speeds(REQUEST, _table(tmp_path))
    assert [(speed["model_id"], speed["unit"], speed["seconds"]) for speed in speeds] == [
        ("hat_s_x4", "megapixel", 3.0)
    ]
    assert speeds[0]["backend"] == "mps"
    assert speeds[0]["updated"] > 0


def test_model_speeds_counts_ddcolor_per_run_and_skips_unknown_subjects(tmp_path):
    table = _table(tmp_path)
    table.record("ddcolor_modelscope", "mps", "fp16", REQUEST, 7.0)
    table.record("restore:my-own.pth", "mps", "fp16", REQUEST, 2.0)
    by_id = {speed["model_id"]: speed for speed in model_speeds(REQUEST, table)}
    assert set(by_id) == {"hat_s_x4", "ddcolor_modelscope"}
    assert by_id["ddcolor_modelscope"]["unit"] == "run"


def test_model_speeds_with_no_table_file_is_empty(tmp_path):
    assert model_speeds(REQUEST, SpeedTable(tmp_path / "missing.json")) == []


def test_model_speeds_takes_the_newest_backend_of_a_model(tmp_path, monkeypatch):
    # Two records in a row can share a clock reading on Windows; give each its own second.
    clock = iter((1000.0, 2000.0))
    monkeypatch.setattr(speed_table, "time", SimpleNamespace(time=lambda: next(clock)))
    table = SpeedTable(tmp_path / "speeds.json")
    table.record("hat_s_x4", "mps", "fp16", REQUEST, 3.0)
    table.record("hat_s_x4", "coreml", "fp16", REQUEST, 1.0)
    (speed,) = model_speeds(REQUEST, table)
    assert speed["backend"] == "coreml"


def test_the_request_is_held_to_the_schema():
    good = {"request_id": 1, "device": "mps", "precision": "fp16", "neural_engine": True}
    validate_model_speeds_request(good)
    for change in (
        {"request_id": 0},
        {"device": ""},
        {"precision": "int4"},
        {"neural_engine": "yes"},
        {"extra": 1},
    ):
        with pytest.raises(InvalidRequest):
            validate_model_speeds_request({**good, **change})
    with pytest.raises(InvalidRequest):
        validate_model_speeds_request({"request_id": 1})


def _answer(monkeypatch, data):
    sent = []
    monkeypatch.setattr(server, "send_message", sent.append)
    worker = server.WorkerServer.__new__(server.WorkerServer)
    worker._answer_model_speeds(data)
    return [json.loads(message.to_json()) for message in sent]


def test_the_worker_answers_with_the_speeds_of_the_request(tmp_path, monkeypatch):
    _table(tmp_path)
    monkeypatch.setenv("LOCALSR_SPEED_TABLE", str(tmp_path / "speeds.json"))
    data = json.loads(ModelSpeedsRequest(4, "mps", "fp16", True).to_json())["data"]
    (answer,) = _answer(monkeypatch, data)
    assert answer["type"] == "model_speeds"
    assert answer["data"]["request_id"] == 4
    assert [speed["model_id"] for speed in answer["data"]["speeds"]] == ["hat_s_x4"]


def test_the_worker_answers_with_no_speeds_without_a_table_and_without_an_error(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("LOCALSR_SPEED_TABLE", str(tmp_path / "nothing.json"))
    data = json.loads(ModelSpeedsRequest(5, "cpu", "fp32", False).to_json())["data"]
    answers = _answer(monkeypatch, data)
    assert answers == [{"type": "model_speeds", "data": {"request_id": 5, "speeds": []}}]


def test_the_worker_names_a_bad_request_and_still_answers_its_id(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALSR_SPEED_TABLE", str(tmp_path / "nothing.json"))
    answers = _answer(monkeypatch, {"request_id": 6, "device": "mps"})
    assert [answer["type"] for answer in answers] == ["log", "model_speeds"]
    assert answers[0]["data"]["level"] == "error"
    assert answers[1]["data"] == {"request_id": 6, "speeds": []}


def test_the_engine_lists_the_feature():
    assert "model_speeds" in server._engine_features([])
