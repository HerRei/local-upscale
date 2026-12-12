"""Getting the next photo job's model ready while the engine is idle (prepare_request)."""

import json
import threading
from pathlib import Path

import pytest
import spandrel.architectures.ESRGAN as E
import torch

from localsr.protocol.messages import LogMessage
from localsr.worker.prepare import ModelPreparer
from localsr.worker.request_validation import InvalidRequest, validate_prepare_request
from localsr.worker.server import WorkerServer, _engine_features

GIB = 1024**3


def _checkpoint(path: Path) -> str:
    from safetensors.torch import save_file

    torch.manual_seed(3)
    save_file(E.ESRGAN(in_nc=3, out_nc=3, num_filters=8, num_blocks=1, scale=2).state_dict(), path)
    return str(path)


def _request(model_path: str, **fields) -> dict:
    data = {
        "model_path": model_path,
        "device": "cpu",
        "precision": "fp32",
        "tile_size": 256,
        "halo": 16,
        "neural_engine": False,
    }
    data.update(fields)
    return data


def _plenty(_device):
    return {"system_memory_pressure_level": "low", "system_ram_available": 32 * GIB}


class Emitted(list):
    """Messages, with a wait for the next one (the preparer's thread sends them)."""

    def __init__(self):
        super().__init__()
        self.arrived = threading.Semaphore(0)

    def __call__(self, message):
        self.append(message)
        self.arrived.release()

    def next(self):
        assert self.arrived.acquire(timeout=10)
        return self[-1]


def test_the_engine_says_it_prepares():
    assert "model_prepare" in _engine_features([])


def test_a_prepare_request_names_only_what_a_load_needs(tmp_path):
    validate_prepare_request(_request("/m.pth"))
    with pytest.raises(InvalidRequest):
        validate_prepare_request(_request("/m.pth", output_path="/x.png"))
    with pytest.raises(InvalidRequest):
        validate_prepare_request({k: v for k, v in _request("/m.pth").items() if k != "halo"})


def _two_step_load(entered, release, steps):
    """A load of two steps (weights, then the program) that waits in the first."""

    def load(data, stopped):
        entered.set()
        assert release.wait(5)
        steps.append(("weights", data["model_path"]))
        if stopped():
            return
        steps.append(("program", data["model_path"]))

    return load


def test_a_job_for_the_prepared_model_waits_for_the_whole_load(tmp_path):
    model = tmp_path / "m.pth"
    model.write_bytes(b"x" * 100)
    entered, release = threading.Event(), threading.Event()
    steps, messages = [], []
    preparer = ModelPreparer(_two_step_load(entered, release, steps), messages.append, _plenty)
    preparer.start(_request(str(model)))
    assert entered.wait(5)
    waited = threading.Thread(target=preparer.finish, args=(str(model),))
    waited.start()
    waited.join(0.2)
    assert waited.is_alive(), "the job waits for the load it would do itself"
    release.set()
    waited.join(5)
    assert not waited.is_alive()
    assert steps == [("weights", str(model)), ("program", str(model))]
    assert any("Prepared the model" in m.message for m in messages if isinstance(m, LogMessage))


@pytest.mark.parametrize("request_model", [None, "other.pth"])
def test_other_work_stops_the_prepare_after_its_current_step(tmp_path, request_model):
    model = tmp_path / "m.pth"
    model.write_bytes(b"x" * 100)
    entered, release = threading.Event(), threading.Event()
    steps, messages = [], []
    preparer = ModelPreparer(_two_step_load(entered, release, steps), messages.append, _plenty)
    preparer.start(_request(str(model)))
    assert entered.wait(5)
    waited = threading.Thread(target=preparer.finish, args=(request_model,))
    waited.start()
    waited.join(0.2)
    release.set()
    waited.join(5)
    assert not waited.is_alive()
    assert steps == [("weights", str(model))]
    assert "Stopped preparing" in messages[-1].message
    # The next prepare runs whole again.
    entered.clear()
    preparer.start(_request(str(model)))
    assert entered.wait(5)
    preparer.finish(str(model))
    assert steps[-1] == ("program", str(model))


def test_a_newer_request_replaces_one_that_has_not_started(tmp_path):
    paths = []
    for name in ("a", "b", "c"):
        (tmp_path / name).write_bytes(b"x")
        paths.append(str(tmp_path / name))
    entered, release = threading.Event(), threading.Event()
    loaded = []

    def load(data, _stopped):
        loaded.append(data["model_path"])
        entered.set()
        assert release.wait(5)

    emitted = Emitted()
    preparer = ModelPreparer(load, emitted, _plenty)
    preparer.start(_request(paths[0]))
    assert entered.wait(5)
    preparer.start(_request(paths[1]))
    preparer.start(_request(paths[2]))
    release.set()
    emitted.next()
    emitted.next()
    preparer.finish(paths[2])
    assert loaded == [paths[0], paths[2]]
    # A job comes before a waiting prepare starts: the job goes first, the prepare is dropped.
    entered.clear()
    release.clear()
    preparer.start(_request(paths[0]))
    assert entered.wait(5)
    preparer.start(_request(paths[1]))
    finished = threading.Thread(target=preparer.finish, args=(paths[0],))
    finished.start()
    finished.join(0.2)
    release.set()
    finished.join(5)
    assert not finished.is_alive()
    assert loaded == [paths[0], paths[2], paths[0]]


@pytest.mark.parametrize(
    ("snapshot", "size"),
    [
        ({"system_memory_pressure_level": "moderate", "system_ram_available": 32 * GIB}, 10),
        ({"system_memory_pressure_level": "low", "system_ram_available": 2 * GIB}, 10),
        ({"system_memory_pressure_level": "low", "system_ram_available": 3 * GIB}, GIB // 2),
    ],
)
def test_nothing_is_loaded_early_when_memory_is_short(tmp_path, snapshot, size):
    model = tmp_path / "m.pth"
    with open(model, "wb") as handle:
        handle.truncate(size)
    loaded = []
    emitted = Emitted()
    preparer = ModelPreparer(lambda data, _s: loaded.append(data), emitted, lambda _d: snapshot)
    preparer.start(_request(str(model)))
    message = emitted.next()
    preparer.finish()
    assert loaded == []
    assert "short of memory" in message.message


def test_a_failed_prepare_leaves_the_job_to_report_it(tmp_path):
    model = tmp_path / "m.pth"
    model.write_bytes(b"x")
    emitted = Emitted()

    def load(_data, _stopped):
        raise ValueError("not a model")

    preparer = ModelPreparer(load, emitted, _plenty)
    preparer.start(_request(str(model)))
    message = emitted.next()
    preparer.finish()
    assert message.level == "warning"
    assert "not a model" in message.message


def test_the_server_prepares_the_job_model_and_the_job_finds_it_loaded(tmp_path, monkeypatch):
    path = _checkpoint(tmp_path / "up2.safetensors")
    emitted = Emitted()
    server = WorkerServer(
        requests=[json.dumps({"type": "prepare_request", "data": _request(path)}) + "\n"]
    )
    server.preparer = ModelPreparer(server._prepare_model, emitted, _plenty)
    runner = threading.Thread(target=server.run, name="localsr-test-worker")
    runner.start()
    assert "Prepared the model" in emitted.next().message
    runner.join(60)
    assert not runner.is_alive()
    assert path in server.engine._loaded_models
    loads = []
    original = server.engine.model_adapter.load

    def counted(*args, **kwargs):
        loads.append(args[0])
        return original(*args, **kwargs)

    monkeypatch.setattr(server.engine.model_adapter, "load", counted)
    info = server.model_adapter.inspect(path)
    server.engine.load_model(path, "cpu", "fp32", info, safe_memory=True)
    assert loads == [], "the job's load found the prepared model"


def test_no_prepare_starts_while_a_job_runs(monkeypatch):
    server = WorkerServer(
        requests=[
            json.dumps({"type": "prepare_request", "data": _request("/m.pth")}) + "\n",
            json.dumps({"type": "shutdown_request", "data": {}}) + "\n",
        ]
    )
    started = []
    monkeypatch.setattr(server.preparer, "start", started.append)
    server.active_job_id = "job-1"
    server.run()
    assert started == []


def test_work_that_uses_the_engine_ends_a_prepare_first(monkeypatch):
    lines = [
        {"type": "prepare_request", "data": _request("/m.pth")},
        {"type": "model_speeds_request", "data": {"request_id": 1}},
        {"type": "patch_release", "data": {}},
        {"type": "job_request", "data": {"model_path": "/m.pth"}},
        {"type": "image_batch_request", "data": {"jobs": [{"model_path": "/b.pth"}]}},
        {"type": "shutdown_request", "data": {}},
    ]
    server = WorkerServer(requests=[json.dumps(line) + "\n" for line in lines])
    finished = []
    monkeypatch.setattr(server.preparer, "start", lambda _data: None)
    monkeypatch.setattr(server.preparer, "finish", finished.append)
    monkeypatch.setattr(server, "_release_patch_colour", lambda: None)
    monkeypatch.setattr(server, "_run_image_batch", lambda _jobs: None)
    server.run()
    # The patch release with no model, the job and the batch with theirs; not the speeds.
    assert finished == [None, "/m.pth", "/b.pth"]
