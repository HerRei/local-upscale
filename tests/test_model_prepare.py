"""Getting the next photo job's model ready while the engine is idle (prepare_request)."""

import json
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
import spandrel.architectures.ESRGAN as E
import torch

from localsr.core.preparation import bounded_preparation, busy_slot
from localsr.protocol.messages import LogMessage
from localsr.worker.prepare import ModelPreparer, request_key
from localsr.worker.request_validation import InvalidRequest, validate_prepare_request
from localsr.worker.server import PREPARE_EXIT_SECONDS, WorkerServer, _engine_features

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


def _is_set(stop) -> bool:
    return stop.is_set() if isinstance(stop, threading.Event) else stop()


def _two_step_load(entered, release, steps):
    """A load of two steps (weights, then the program) that waits in the first."""

    def load(data, stop):
        entered.set()
        assert release.wait(5)
        steps.append(("weights", data["model_path"]))
        if _is_set(stop):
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
    waited = threading.Thread(target=preparer.finish, args=(request_key(_request(str(model))),))
    waited.start()
    waited.join(0.2)
    assert waited.is_alive(), "the job waits for the load it would do itself"
    release.set()
    waited.join(5)
    assert not waited.is_alive()
    assert steps == [("weights", str(model)), ("program", str(model))]
    assert any("Prepared the model" in m.message for m in messages if isinstance(m, LogMessage))


@pytest.mark.parametrize("other", [None, "other.pth"])
def test_other_work_stops_the_prepare_after_its_current_step(tmp_path, other):
    model = tmp_path / "m.pth"
    model.write_bytes(b"x" * 100)
    entered, release = threading.Event(), threading.Event()
    steps, messages = [], []
    preparer = ModelPreparer(_two_step_load(entered, release, steps), messages.append, _plenty)
    preparer.start(_request(str(model)))
    assert entered.wait(5)
    key = request_key(_request(other)) if other else None
    waited = threading.Thread(target=preparer.finish, args=(key,))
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
    preparer.finish(request_key(_request(str(model))))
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
    preparer.finish(request_key(_request(paths[2])))
    assert loaded == [paths[0], paths[2]]
    # A job comes before a waiting prepare starts: the job goes first, the prepare is dropped.
    entered.clear()
    release.clear()
    preparer.start(_request(paths[0]))
    assert entered.wait(5)
    preparer.start(_request(paths[1]))
    finished = threading.Thread(target=preparer.finish, args=(request_key(_request(paths[0])),))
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
    seen = threading.Event()

    def lines():
        yield _line("prepare_request", _request(path))
        # The host stays connected; its leaving (end of input) would stop the prepare.
        assert seen.wait(60)

    server = WorkerServer(requests=lines())
    server.preparer = ModelPreparer(server._prepare_model, emitted, _plenty)
    runner = threading.Thread(target=server.run, name="localsr-test-worker")
    runner.start()
    assert "Prepared the model" in emitted.next().message
    seen.set()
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
        {"type": "job_request", "data": _request("/m.pth", job_id="a")},
        {"type": "image_batch_request", "data": {"jobs": [_request("/b.pth", job_id="b")]}},
        {"type": "shutdown_request", "data": {}},
    ]
    finished = []
    three = threading.Event()

    def requests():
        for line in lines[:-1]:
            yield json.dumps(line) + "\n"
        # A shutdown read early stops every prepare: it comes once the others are handled.
        assert three.wait(10)
        yield json.dumps(lines[-1]) + "\n"

    server = WorkerServer(requests=requests())

    def finish(key=None, timeout=None):
        finished.append((key, timeout))
        if len(finished) == 3:
            three.set()
        return True

    monkeypatch.setattr(server.preparer, "start", lambda _data: None)
    monkeypatch.setattr(server.preparer, "finish", finish)
    monkeypatch.setattr(server, "_release_patch_colour", lambda: None)
    monkeypatch.setattr(server, "_run_image_batch", lambda _jobs: None)
    server.run()
    # The patch release with no model, the job and the batch with theirs; not the speeds;
    # and the engine's exit, which waits a little.
    assert finished == [
        (None, None),
        (request_key(_request("/m.pth")), None),
        (request_key(_request("/b.pth")), None),
        (None, PREPARE_EXIT_SECONDS),
    ]


def _line(kind: str, data: dict) -> str:
    return json.dumps({"type": kind, "data": data}) + "\n"


@pytest.mark.parametrize(
    ("field", "value"),
    [
        (None, None),
        ("device", "mps"),
        ("precision", "fp16"),
        ("neural_engine", True),
        ("tile_size", 512),
        ("halo", 32),
    ],
)
def test_a_job_for_the_same_model_with_other_settings_stops_the_prepare(tmp_path, field, value):
    """Only the job the prepare was made for waits for its load: one for the same model with
    another device, precision, Neural Engine choice, tile or halo stops it after its step."""
    model = tmp_path / "m.pth"
    model.write_bytes(b"x" * 100)
    entered, release = threading.Event(), threading.Event()
    steps: list = []
    prepared = _request(str(model))
    job = dict(prepared, job_id="job-1", **({field: value} if field else {}))

    def lines():
        yield _line("prepare_request", prepared)
        assert entered.wait(5)
        yield _line("job_request", job)
        time.sleep(0.2)
        release.set()
        # A shutdown stops a prepare: it comes once this one has ended.
        emitted.next()
        yield _line("shutdown_request", {})

    emitted = Emitted()
    server = WorkerServer(requests=lines())
    server.preparer = ModelPreparer(_two_step_load(entered, release, steps), emitted, _plenty)
    server.run()
    path = str(model)
    if field is None:
        assert steps == [("weights", path), ("program", path)]
    else:
        assert steps == [("weights", path)]


class _Compiling:
    """A model whose Neural Engine program compiles for as long as the test lets it, in the
    engine's bounded step (as coreml_runtime runs it), with the model's cancel event."""

    def __init__(self):
        self.cancel_event = None
        self.compiling = threading.Event()
        self.compiled = threading.Event()

    def set_cancel_event(self, event):
        self.cancel_event = event

    def load_program(self):
        self.compiling.set()
        bounded_preparation(
            "Preparing the Neural Engine",
            120.0,
            lambda: self.compiled.wait(30),
            fallback="continues on the GPU",
            slot="test-model-prepare",
            cancel_event=self.cancel_event,
        )


def _server_with_compiling_model(requests, model, emitted):
    server = WorkerServer(requests=requests)
    server.model_adapter = SimpleNamespace(
        approved_checkpoint=None, status_callback=None, inspect=lambda _p: None, release=list
    )
    server.engine = SimpleNamespace(
        neural_engine_enabled=False,
        status_callback=None,
        load_model=lambda *_a, **_k: None,
        prepare_tiles=lambda *_a: None,
        loaded_entry=lambda _p: (model, None, None),
        take_notes=list,
    )
    server.preparer = ModelPreparer(server._prepare_model, emitted, _plenty)
    return server


def _end_compile(model):
    model.compiled.set()
    deadline = time.monotonic() + 10
    while busy_slot("test-model-prepare") and time.monotonic() < deadline:
        time.sleep(0.05)


def _prepare_thread(server):
    return server.preparer._thread


def test_a_stop_ends_the_prepare_its_job_waits_for(tmp_path):
    """A job for the prepared model waits for the prepare's compile; a Stop for it ends the
    compile's wait at once, as it would end the job's own compile."""
    model_file = tmp_path / "m.pth"
    model_file.write_bytes(b"x" * 100)
    model = _Compiling()
    emitted = Emitted()
    prepared = _request(str(model_file), device="mps", neural_engine=True)
    stopped_at: list[float] = []

    def lines():
        yield _line("prepare_request", prepared)
        assert model.compiling.wait(5)
        yield _line("job_request", dict(prepared, job_id="job-1"))
        time.sleep(0.3)
        stopped_at.append(time.monotonic())
        yield _line("cancel_request", {"job_id": "job-1"})
        message = emitted.next()
        stopped_at.append(time.monotonic())
        assert "Stopped preparing" in message.message, message.message
        yield _line("shutdown_request", {})

    server = _server_with_compiling_model(lines(), model, emitted)
    runner = threading.Thread(target=server.run, name="localsr-test-worker")
    runner.start()
    try:
        runner.join(5)
        assert not runner.is_alive(), "the job still waits for the prepare's compile"
        assert stopped_at[1] - stopped_at[0] < 2.0
        assert model.cancel_event is None, "the prepare's stop is not left on the model"
    finally:
        _end_compile(model)
        runner.join(10)


@pytest.mark.parametrize("job_waits", [False, True])
def test_a_shutdown_during_a_prepare_ends_it(tmp_path, job_waits):
    """The engine exits with no prepare still compiling in it, also when a job for the
    prepared model waits for that compile."""
    model_file = tmp_path / "m.pth"
    model_file.write_bytes(b"x" * 100)
    model = _Compiling()
    prepared = _request(str(model_file), device="mps", neural_engine=True)

    def lines():
        yield _line("prepare_request", prepared)
        assert model.compiling.wait(5)
        if job_waits:
            yield _line("job_request", dict(prepared, job_id="job-1"))
            time.sleep(0.3)
        yield _line("shutdown_request", {})

    server = _server_with_compiling_model(lines(), model, Emitted())
    runner = threading.Thread(target=server.run, name="localsr-test-worker")
    runner.start()
    try:
        runner.join(5)
        assert not runner.is_alive()
        thread = _prepare_thread(server)
        assert thread is None or not thread.is_alive(), "the prepare outlives the shutdown"
    finally:
        _end_compile(model)
        runner.join(10)


def test_the_engine_exits_at_once_when_a_prepare_outlives_the_shutdown(monkeypatch):
    """A prepare stuck in native code cannot be stopped; Python must not finalize around it."""
    from localsr.worker import server as server_module

    class Exited(Exception):
        pass

    class Server:
        def __init__(self, requests=None):
            self.preparer = SimpleNamespace(alive=lambda: True)

        def run(self):
            pass

    def exit_now(code):
        raise Exited(code)

    monkeypatch.setattr(server_module, "WorkerServer", Server)
    monkeypatch.setattr(server_module, "detach_request_stream", lambda: None)
    monkeypatch.setattr(server_module.os, "_exit", exit_now)
    with pytest.raises(Exited):
        server_module.main()


def test_a_prepare_stopped_before_it_starts_loads_nothing(tmp_path, monkeypatch):
    model_file = tmp_path / "m.pth"
    model_file.write_bytes(b"x" * 100)
    server = WorkerServer(requests=[])
    loaded = []
    server.engine = SimpleNamespace(
        load_model=lambda *a, **_k: loaded.append(a), take_notes=list, loaded_entry=lambda _p: None
    )
    server.model_adapter = SimpleNamespace(
        approved_checkpoint=None, release=list, inspect=lambda _p: None
    )
    stop = threading.Event()
    stop.set()
    server._prepare_model(_request(str(model_file)), stop)
    assert loaded == []
