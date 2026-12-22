"""Getting the next photo job's model ready while the engine is idle (prepare_request)."""

import hashlib
import json
import os
import sys
import threading
import time
from dataclasses import replace
from pathlib import Path
from types import ModuleType, SimpleNamespace

import psutil
import pytest
import spandrel.architectures.ESRGAN as E
import torch

from localsr.core import kandinsky_sr, vosr_sr
from localsr.core.model_catalog import (
    INTERPOLATION_CATALOG_BY_ID,
    PHOTO_CATALOG_BY_ID,
    VIDEO_CATALOG_BY_ID,
    ModelFile,
    ModelStore,
)
from localsr.core.preparation import bounded_preparation, busy_slot
from localsr.protocol.messages import (
    EngineStatus,
    JobCancelled,
    JobCompleted,
    JobFailed,
    JobStarted,
    LogMessage,
    ModelPrepareProgress,
    VideoJobCompleted,
)
from localsr.worker import server as server_module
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
        self.status_callback = None
        self.compiling = threading.Event()
        self.compiled = threading.Event()

    def set_cancel_event(self, event):
        self.cancel_event = event

    def set_status_callback(self, callback):
        self.status_callback = callback

    def load_program(self):
        self.compiling.set()
        bounded_preparation(
            "Preparing the Neural Engine",
            120.0,
            lambda: self.compiled.wait(30),
            fallback="continues on the GPU",
            slot="test-model-prepare",
            cancel_event=self.cancel_event,
            status=self.status_callback,
        )


def _server_with_compiling_model(requests, model, emitted):
    server = WorkerServer(requests=requests)
    server.model_adapter = SimpleNamespace(
        approved_checkpoint=None,
        allow_unverified_checkpoints=False,
        status_callback=None,
        inspect=lambda _p: None,
        release=list,
    )

    def load_model(*_a, **_k):
        model.set_status_callback(server.engine.status_callback)

    server.engine = SimpleNamespace(
        neural_engine_enabled=False,
        status_callback=None,
        load_model=load_model,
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


@pytest.mark.parametrize("tail", ["shutdown", "eof"])
def test_no_prepare_starts_after_shutdown_or_eof(tmp_path, monkeypatch, tail):
    model_file = tmp_path / "m.pth"
    model_file.write_bytes(b"x" * 100)
    started = []
    start_calls = []
    release = threading.Event()

    def wait_until_reader_stopped(_data):
        assert server.shutdown_event.wait(5)

    lines = [
        _line("model_speeds_request", {"request_id": 1}),
        _line("prepare_request", _request(str(model_file))),
    ]
    if tail == "shutdown":
        lines.append(_line("shutdown_request", {}))
    server = WorkerServer(requests=lines)
    server.preparer = ModelPreparer(
        lambda data, _stop: (started.append(data["model_path"]), release.wait(5)),
        lambda _m: None,
        _plenty,
    )
    orig_start = server.preparer.start

    def record_start(data):
        start_calls.append(data["model_path"])
        return orig_start(data)

    monkeypatch.setattr(server.preparer, "start", record_start)
    monkeypatch.setattr(server, "_answer_model_speeds", wait_until_reader_stopped)
    t0 = time.monotonic()
    server.run()
    took = time.monotonic() - t0
    release.set()
    assert start_calls == [], "server must skip prepare_request when shutdown_event is set"
    # Even if start() is called after the shutdown/EOF stop, the sticky closed state refuses it.
    orig_start(_request(str(model_file)))
    time.sleep(0.05)
    assert started == []
    assert not server.preparer.alive()
    assert took < 2.0


def test_a_prepare_started_right_after_stop_still_runs(tmp_path):
    first = tmp_path / "a.pth"
    second = tmp_path / "b.pth"
    first.write_bytes(b"x")
    second.write_bytes(b"x")
    entered, release, overlap = threading.Event(), threading.Event(), []
    active = [0]
    loaded = []
    emitted = Emitted()

    def load(data, stop):
        active[0] += 1
        if active[0] > 1:
            overlap.append(data["model_path"])
        try:
            loaded.append((data["model_path"], stop.is_set()))
            if data["model_path"] == str(first):
                entered.set()
                assert release.wait(5)
        finally:
            active[0] -= 1

    preparer = ModelPreparer(load, emitted, _plenty)
    preparer.start(_request(str(first)))
    assert entered.wait(5)
    preparer.stop()
    preparer.start(_request(str(second)))
    release.set()
    emitted.next()
    emitted.next()
    preparer.finish(request_key(_request(str(second))))
    assert overlap == []
    assert loaded == [(str(first), False), (str(second), False)]
    assert "Stopped preparing" in emitted[0].message
    assert "Prepared the model" in emitted[1].message
    assert not preparer.alive()


def _image_job(model_path: str, job_id: str, **extra) -> dict:
    data = {
        "job_id": job_id,
        "image_path": "in.png",
        "model_path": model_path,
        "output_path": f"{job_id}.png",
        "output_format": "png",
        "device": "mps",
        "tile_size": 256,
        "halo": 16,
        "precision": "fp32",
        "jpeg_quality": 98,
        "preserve_metadata": True,
        "safe_memory": False,
        "neural_engine": True,
    }
    data.update(extra)
    return data


def test_a_job_waiting_for_its_prepare_announces_start_and_status(tmp_path, monkeypatch):
    import queue

    model_file = tmp_path / "m.pth"
    model_file.write_bytes(b"x" * 100)
    model = _Compiling()
    sent = []
    started_event = threading.Event()
    status_event = threading.Event()
    done_event = threading.Event()

    def capture(msg):
        sent.append(msg)
        if isinstance(msg, JobStarted) and msg.job_id == "job-1":
            started_event.set()
        if isinstance(msg, EngineStatus) and msg.job_id == "job-1" and msg.message:
            status_event.set()
        if isinstance(msg, JobCompleted) and msg.job_id == "job-1":
            done_event.set()

    monkeypatch.setattr(server_module, "send_message", capture)
    prepared = _request(str(model_file), device="mps", neural_engine=True)
    incoming: queue.Queue[str] = queue.Queue()
    incoming.put(_line("prepare_request", prepared))

    def requests():
        while True:
            item = incoming.get()
            if item == "__EOF__":
                return
            yield item

    server = _server_with_compiling_model(requests(), model, Emitted())
    ran_jobs = []
    monkeypatch.setattr(
        server,
        "_run_job",
        lambda job_id, _data: (
            ran_jobs.append(job_id),
            capture(JobCompleted(job_id=job_id, elapsed_seconds=0.1)),
        ),
    )
    runner = threading.Thread(target=server.run, name="localsr-test-worker")
    runner.start()
    try:
        assert model.compiling.wait(5)
        incoming.put(_line("job_request", _image_job(str(model_file), "job-1")))
        assert started_event.wait(2), f"job_started was not sent while waiting: {sent}"
        assert status_event.wait(2), f"engine_status was not sent while waiting: {sent}"
        assert any(
            isinstance(m, EngineStatus) and "Preparing the Neural Engine" in m.message for m in sent
        ), sent
        model.compiled.set()
        assert done_event.wait(5), sent
        incoming.put(_line("shutdown_request", {}))
        runner.join(5)
        assert not runner.is_alive()
        assert ran_jobs == ["job-1"]
        assert sum(isinstance(m, JobStarted) and m.job_id == "job-1" for m in sent) == 1
    finally:
        _end_compile(model)
        incoming.put("__EOF__")
        runner.join(5)


def test_a_stop_during_the_prepare_wait_cancels_the_job(tmp_path, monkeypatch):
    import queue

    model_file = tmp_path / "m.pth"
    model_file.write_bytes(b"x" * 100)
    model = _Compiling()
    sent = []
    started_event = threading.Event()
    cancelled_event = threading.Event()

    def capture(msg):
        sent.append(msg)
        if isinstance(msg, JobStarted) and msg.job_id == "job-1":
            started_event.set()
        if isinstance(msg, JobCancelled) and msg.job_id == "job-1":
            cancelled_event.set()

    monkeypatch.setattr(server_module, "send_message", capture)
    prepared = _request(str(model_file), device="mps", neural_engine=True)
    incoming: queue.Queue[str] = queue.Queue()
    incoming.put(_line("prepare_request", prepared))

    def requests():
        while True:
            item = incoming.get()
            if item == "__EOF__":
                return
            yield item

    server = _server_with_compiling_model(requests(), model, Emitted())

    def fake_run_job(job_id, _data):
        if server.cancel_event.is_set():
            capture(JobCancelled(job_id=job_id))
            return
        capture(JobCompleted(job_id=job_id, elapsed_seconds=0.1))

    monkeypatch.setattr(server, "_run_job", fake_run_job)
    runner = threading.Thread(target=server.run, name="localsr-test-worker")
    runner.start()
    try:
        assert model.compiling.wait(5)
        incoming.put(_line("job_request", _image_job(str(model_file), "job-1")))
        assert started_event.wait(2), f"job_started was not sent while waiting: {sent}"
        incoming.put(_line("cancel_request", {"job_id": "job-1"}))
        assert cancelled_event.wait(2), f"job_cancelled was not sent after cancel: {sent}"
        incoming.put(_line("shutdown_request", {}))
        runner.join(5)
        assert not runner.is_alive()
        assert sum(isinstance(m, JobStarted) and m.job_id == "job-1" for m in sent) == 1
    finally:
        _end_compile(model)
        incoming.put("__EOF__")
        runner.join(5)


def test_a_batch_waiting_for_its_prepare_announces_start_and_status(tmp_path, monkeypatch):
    import queue

    from localsr.worker import image_batch as image_batch_module

    model_file = tmp_path / "m.pth"
    model_file.write_bytes(b"x" * 100)
    model = _Compiling()
    sent = []
    started_event = threading.Event()
    status_event = threading.Event()
    done_event = threading.Event()

    def capture(msg):
        sent.append(msg)
        if isinstance(msg, JobStarted) and msg.job_id == "job-1":
            started_event.set()
        if isinstance(msg, EngineStatus) and msg.job_id == "job-1" and msg.message:
            status_event.set()
        if isinstance(msg, JobCompleted) and msg.job_id == "job-2":
            done_event.set()

    monkeypatch.setattr(server_module, "send_message", capture)
    monkeypatch.setattr(image_batch_module.ImageBatchRunner, "_plan", lambda _self, _jobs: None)
    prepared = _request(str(model_file), device="mps", neural_engine=True)
    incoming: queue.Queue[str] = queue.Queue()
    incoming.put(_line("prepare_request", prepared))

    def requests():
        while True:
            item = incoming.get()
            if item == "__EOF__":
                return
            yield item

    server = _server_with_compiling_model(requests(), model, Emitted())
    monkeypatch.setattr(
        server,
        "_run_job",
        lambda job_id, _data: capture(JobCompleted(job_id=job_id, elapsed_seconds=0.1)),
    )
    runner = threading.Thread(target=server.run, name="localsr-test-worker")
    runner.start()
    try:
        assert model.compiling.wait(5)
        batch = {
            "jobs": [
                _image_job(str(model_file), "job-1", output_path="out1.png"),
                _image_job(str(model_file), "job-2", output_path="out2.png"),
            ]
        }
        incoming.put(_line("image_batch_request", batch))
        assert started_event.wait(2), f"job_started was not sent while batch waited: {sent}"
        assert status_event.wait(2), f"engine_status was not sent while batch waited: {sent}"
        model.compiled.set()
        assert done_event.wait(5), sent
        incoming.put(_line("shutdown_request", {}))
        runner.join(5)
        assert not runner.is_alive()
        assert sum(isinstance(m, JobStarted) and m.job_id == "job-1" for m in sent) == 1
        assert sum(isinstance(m, JobStarted) and m.job_id == "job-2" for m in sent) == 1
    finally:
        _end_compile(model)
        incoming.put("__EOF__")
        runner.join(5)


def _install_catalog_bundle(tmp_path: Path, template, *, tamper_last: bool = False):
    """Install a tiny catalog bundle of real shape with known SHA-256 digests."""
    store = ModelStore(tmp_path / "models")
    bundle_dir = store.bundle_dir_for(template)
    bundle_dir.mkdir(parents=True, exist_ok=True)
    elsewhere = tmp_path / "elsewhere" / template.family
    elsewhere.mkdir(parents=True, exist_ok=True)

    files = []
    for index, item in enumerate(template.files):
        payload = f"{template.model_id}:{item.role}:{index}".encode()
        digest = hashlib.sha256(payload).hexdigest()
        files.append(
            ModelFile(
                role=item.role,
                filename=item.filename,
                size_bytes=len(payload),
                sha256=digest,
                download_url=item.download_url,
            )
        )
        (bundle_dir / item.filename).write_bytes(payload)
        os.utime(bundle_dir / item.filename, (1, 1))
        (elsewhere / item.filename).write_bytes(payload)
        os.utime(elsewhere / item.filename, (1, 1))

    if tamper_last:
        target = bundle_dir / files[-1].filename
        # Same length as expected so only SHA-256 verification catches the corruption.
        original = target.read_bytes()
        corrupted = bytes([original[0] ^ 0xFF]) + original[1:]
        target.write_bytes(corrupted)
        os.utime(target, (1, 1))

    model = replace(template, files=tuple(files))
    return model, store, bundle_dir, elsewhere


def _bundle_prepare_fixture(tmp_path: Path, monkeypatch, family: str, case: str):
    """Build a WorkerServer, request and loader/cache-builder spy for a bundle family."""
    tamper = case == "wrong_digest"
    sent: list = []
    calls: list = []
    monkeypatch.setattr(server_module, "send_message", sent.append)
    server = WorkerServer(requests=[])

    if family == "kandinsky_sr":
        model, store, expected_dir, elsewhere = _install_catalog_bundle(
            tmp_path, PHOTO_CATALOG_BY_ID["kandinsky_imagesr_2_q8"], tamper_last=tamper
        )
        monkeypatch.setitem(PHOTO_CATALOG_BY_ID, model.model_id, model)
        server.model_store = store
        monkeypatch.setattr(
            kandinsky_sr,
            "admit",
            lambda _m, _d, _p: SimpleNamespace(
                device=torch.device("cpu"),
                dtype_name="bfloat16",
                compute_dtype=torch.bfloat16,
                vae_dtype=torch.bfloat16,
                backend_id="kandinsky-cpu",
            ),
        )
        monkeypatch.setattr(kandinsky_sr, "memory_reading", lambda _d: (32 * GIB, "test"))
        monkeypatch.setattr(kandinsky_sr, "_resolve_cuda_sdpa_kind", lambda *_a: None)
        monkeypatch.setattr(
            kandinsky_sr,
            "choose_memory_plan",
            lambda *_a, **_kw: SimpleNamespace(plan=SimpleNamespace(is_resident=True)),
        )
        monkeypatch.setattr(
            kandinsky_sr,
            "load",
            lambda _eng, _m, directory, _adm, **_kw: calls.append(Path(directory)),
        )
        target_dir = elsewhere if case == "mismatched_dir" else expected_dir
        req = _request(
            str(target_dir),
            bundle_dir=str(target_dir),
            model_id=model.model_id,
            model_kind="kandinsky_sr",
            device="cpu",
            precision="auto",
        )
        return server, req, expected_dir.resolve(), calls, sent

    if family == "vosr":
        model, store, expected_dir, elsewhere = _install_catalog_bundle(
            tmp_path, PHOTO_CATALOG_BY_ID["vosr_2"], tamper_last=tamper
        )
        monkeypatch.setitem(PHOTO_CATALOG_BY_ID, model.model_id, model)
        server.model_store = store
        monkeypatch.setattr(kandinsky_sr, "memory_reading", lambda _d: (32 * GIB, "test"))
        monkeypatch.setattr(
            psutil,
            "virtual_memory",
            lambda: SimpleNamespace(available=32 * GIB, total=64 * GIB),
        )
        monkeypatch.setattr(
            vosr_sr,
            "choose_plan",
            lambda *_a, **_kw: SimpleNamespace(offload=False, need_bytes=4 * GIB),
        )
        monkeypatch.setattr(
            vosr_sr,
            "load",
            lambda _eng, _m, directory, *_a, **_kw: calls.append(Path(directory)),
        )
        target_dir = elsewhere if case == "mismatched_dir" else expected_dir
        req = _request(
            str(target_dir),
            bundle_dir=str(target_dir),
            model_id=model.model_id,
            model_kind="vosr",
            device="mps",
            precision="auto",
        )
        return server, req, expected_dir.resolve(), calls, sent

    if family == "rife":
        from localsr.video_models.rife import engine as rife_engine

        model, store, expected_dir, elsewhere = _install_catalog_bundle(
            tmp_path, INTERPOLATION_CATALOG_BY_ID["rife_4_26"], tamper_last=tamper
        )
        monkeypatch.setitem(INTERPOLATION_CATALOG_BY_ID, model.model_id, model)
        monkeypatch.setitem(server_module.INTERPOLATION_CATALOG_BY_ID, model.model_id, model)
        server.model_store = store

        class _FakeRife:
            def __init__(self, ckpt, device, **_kw):
                calls.append(Path(ckpt))
                self.device = torch.device("cpu")
                self.half = False

            def synthesize(self, *_a, **_kw):
                return []

        monkeypatch.setattr(rife_engine, "RifeSynthesizer", _FakeRife)
        monkeypatch.setenv("LOCALSR_PREPARE_WARM_KERNELS", "0")
        target_dir = elsewhere if case == "mismatched_dir" else expected_dir
        ckpt_name = model.files[0].filename
        req = _request(
            str(target_dir / ckpt_name),
            bundle_dir=str(target_dir),
            model_id=model.model_id,
            model_kind="rife",
            device="cpu",
            precision="fp32",
        )
        return server, req, (expected_dir / ckpt_name).resolve(), calls, sent

    if family == "flashvsr":
        from localsr.video_models.flashvsr import mlx_cache as flashvsr_mlx_cache

        model, store, expected_dir, elsewhere = _install_catalog_bundle(
            tmp_path, VIDEO_CATALOG_BY_ID["flashvsr_v11"], tamper_last=tamper
        )
        monkeypatch.setitem(VIDEO_CATALOG_BY_ID, model.model_id, model)
        monkeypatch.setitem(server_module.VIDEO_CATALOG_BY_ID, model.model_id, model)
        server.model_store = store
        monkeypatch.setattr(
            psutil,
            "virtual_memory",
            lambda: SimpleNamespace(available=32 * GIB, total=64 * GIB),
        )
        monkeypatch.setattr(flashvsr_mlx_cache, "cache_enabled", lambda: True)
        monkeypatch.setattr(flashvsr_mlx_cache, "is_cache_valid", lambda _d: False)
        monkeypatch.setattr(
            flashvsr_mlx_cache,
            "prepare_bundle",
            lambda bundle_dir, **_kw: calls.append(Path(bundle_dir)),
        )
        target_dir = elsewhere if case == "mismatched_dir" else expected_dir
        req = _request(
            str(target_dir),
            bundle_dir=str(target_dir),
            model_id=model.model_id,
            model_kind="flashvsr",
            device="mps",
            precision="auto",
        )
        return server, req, expected_dir.resolve(), calls, sent

    raise AssertionError(f"Unknown family {family}")


@pytest.mark.parametrize("family", ["kandinsky_sr", "vosr", "rife", "flashvsr"])
@pytest.mark.parametrize("case", ["mismatched_dir", "wrong_digest", "valid"])
def test_background_prepare_verifies_model_bundles(tmp_path, monkeypatch, family, case):
    server, req, expected_target, calls, sent = _bundle_prepare_fixture(
        tmp_path, monkeypatch, family, case
    )
    if case == "valid":
        server._prepare_model(req, threading.Event())
        assert len(calls) == 1
        assert calls[0].resolve() == expected_target
        assert any(isinstance(m, ModelPrepareProgress) and m.phase == "ready" for m in sent)
    else:
        with pytest.raises((ValueError, FileNotFoundError)):
            server._prepare_model(req, threading.Event())
        assert calls == []
        assert not any(isinstance(m, ModelPrepareProgress) and m.phase == "ready" for m in sent)


@pytest.mark.parametrize("family", ["kandinsky_sr", "flashvsr"])
@pytest.mark.parametrize("case", ["mismatched_dir", "wrong_digest", "valid"])
def test_install_prepare_verifies_model_bundles(tmp_path, monkeypatch, family, case):
    tamper = case == "wrong_digest"
    sent: list = []
    calls: list = []
    monkeypatch.setattr(server_module, "send_message", sent.append)
    server = WorkerServer(requests=[])

    if family == "kandinsky_sr":
        model, store, expected_dir, elsewhere = _install_catalog_bundle(
            tmp_path, PHOTO_CATALOG_BY_ID["kandinsky_imagesr_2_q8"], tamper_last=tamper
        )
        monkeypatch.setitem(PHOTO_CATALOG_BY_ID, model.model_id, model)
        server.model_store = store
        fake_mlx_cache = ModuleType("localsr.image_models.kandinsky_sr.mlx_cache")
        fake_mlx_cache.prepare = lambda transformer_path, **_kw: calls.append(
            Path(transformer_path)
        )
        monkeypatch.setitem(
            sys.modules, "localsr.image_models.kandinsky_sr.mlx_cache", fake_mlx_cache
        )
        target_dir = elsewhere if case == "mismatched_dir" else expected_dir
        expected_target = (expected_dir / model.files[0].filename).resolve()
    else:
        from localsr.video_models.flashvsr import mlx_cache as flashvsr_mlx_cache

        model, store, expected_dir, elsewhere = _install_catalog_bundle(
            tmp_path, VIDEO_CATALOG_BY_ID["flashvsr_v11"], tamper_last=tamper
        )
        monkeypatch.setitem(VIDEO_CATALOG_BY_ID, model.model_id, model)
        monkeypatch.setitem(server_module.VIDEO_CATALOG_BY_ID, model.model_id, model)
        server.model_store = store
        monkeypatch.setattr(
            flashvsr_mlx_cache,
            "prepare_bundle",
            lambda bundle_dir, **_kw: calls.append(Path(bundle_dir)),
        )
        target_dir = elsewhere if case == "mismatched_dir" else expected_dir
        expected_target = expected_dir.resolve()

    req = _request(
        str(target_dir),
        bundle_dir=str(target_dir),
        model_id=model.model_id,
        model_kind=family,
        device="mps",
        precision="auto",
        install_prepare=True,
    )
    if case == "valid":
        server._prepare_model(req, threading.Event())
        assert len(calls) == 1
        assert calls[0].resolve() == expected_target
        assert any(isinstance(m, ModelPrepareProgress) and m.phase == "ready" for m in sent)
    else:
        with pytest.raises((ValueError, FileNotFoundError)):
            server._prepare_model(req, threading.Event())
        assert calls == []
        assert any(isinstance(m, ModelPrepareProgress) and m.phase == "failed" for m in sent)
        assert not any(isinstance(m, ModelPrepareProgress) and m.phase == "ready" for m in sent)


def test_rife_prepare_rejects_non_catalog_filename_and_mismatched_bundle_dir(tmp_path, monkeypatch):
    from localsr.video_models.rife import engine as rife_engine

    model, store, expected_dir, elsewhere = _install_catalog_bundle(
        tmp_path, INTERPOLATION_CATALOG_BY_ID["rife_4_26"], tamper_last=False
    )
    monkeypatch.setitem(INTERPOLATION_CATALOG_BY_ID, model.model_id, model)
    monkeypatch.setitem(server_module.INTERPOLATION_CATALOG_BY_ID, model.model_id, model)
    calls: list = []

    class _FakeRife:
        def __init__(self, ckpt, device, **_kw):
            calls.append(Path(ckpt))
            self.device = torch.device("cpu")
            self.half = False

    monkeypatch.setattr(rife_engine, "RifeSynthesizer", _FakeRife)
    monkeypatch.setattr(server_module, "send_message", lambda _m: None)
    server = WorkerServer(requests=[])
    server.model_store = store

    # A sibling file in the trusted directory with identical bytes must still be rejected.
    sibling = expected_dir / "other_flownet.pkl"
    sibling.write_bytes((expected_dir / model.files[0].filename).read_bytes())
    with pytest.raises(ValueError, match="does not match"):
        server._prepare_model(
            _request(
                str(sibling),
                bundle_dir=str(expected_dir),
                model_id=model.model_id,
                model_kind="rife",
                device="cpu",
            ),
            threading.Event(),
        )
    # Valid checkpoint path with mismatched bundle_dir must also be rejected.
    with pytest.raises(ValueError, match="does not match"):
        server._prepare_model(
            _request(
                str(expected_dir / model.files[0].filename),
                bundle_dir=str(elsewhere),
                model_id=model.model_id,
                model_kind="rife",
                device="cpu",
            ),
            threading.Event(),
        )
    # Unknown catalog model_id must be rejected.
    with pytest.raises(ValueError, match="trusted catalog"):
        server._prepare_model(
            _request(
                str(expected_dir / model.files[0].filename),
                bundle_dir=str(expected_dir),
                model_id="unknown_rife",
                model_kind="rife",
                device="cpu",
            ),
            threading.Event(),
        )
    assert calls == []


def test_flashvsr_prepare_rejects_mismatched_catalog_engine_kind(tmp_path, monkeypatch):
    from localsr.video_models.flashvsr import mlx_cache as flashvsr_mlx_cache

    model, store, expected_dir, _elsewhere = _install_catalog_bundle(
        tmp_path, VIDEO_CATALOG_BY_ID["seedvr2_3b_q4"], tamper_last=False
    )
    monkeypatch.setitem(VIDEO_CATALOG_BY_ID, model.model_id, model)
    monkeypatch.setitem(server_module.VIDEO_CATALOG_BY_ID, model.model_id, model)
    calls: list = []
    monkeypatch.setattr(
        psutil,
        "virtual_memory",
        lambda: SimpleNamespace(available=32 * GIB, total=64 * GIB),
    )
    monkeypatch.setattr(flashvsr_mlx_cache, "cache_enabled", lambda: True)
    monkeypatch.setattr(flashvsr_mlx_cache, "is_cache_valid", lambda _d: False)
    monkeypatch.setattr(
        flashvsr_mlx_cache,
        "prepare_bundle",
        lambda bundle_dir, **_kw: calls.append(Path(bundle_dir)),
    )
    monkeypatch.setattr(server_module, "send_message", lambda _m: None)
    server = WorkerServer(requests=[])
    server.model_store = store

    for install_prepare in (False, True):
        with pytest.raises(ValueError):
            server._prepare_model(
                _request(
                    str(expected_dir),
                    bundle_dir=str(expected_dir),
                    model_id=model.model_id,
                    model_kind="flashvsr",
                    device="mps",
                    install_prepare=install_prepare,
                ),
                threading.Event(),
            )
    assert calls == []


@pytest.mark.parametrize("model_id", ["flashvsr_plus_turbo", "flashvsr_plus_base"])
def test_flashvsr_plus_skips_mlx_cache_prepare(tmp_path, monkeypatch, model_id):
    from localsr.video_models.flashvsr import mlx_cache as flashvsr_mlx_cache

    model, store, expected_dir, _elsewhere = _install_catalog_bundle(
        tmp_path, VIDEO_CATALOG_BY_ID[model_id], tamper_last=False
    )
    monkeypatch.setitem(VIDEO_CATALOG_BY_ID, model.model_id, model)
    monkeypatch.setitem(server_module.VIDEO_CATALOG_BY_ID, model.model_id, model)
    calls: list = []
    sent: list = []
    monkeypatch.setattr(
        psutil,
        "virtual_memory",
        lambda: SimpleNamespace(available=32 * GIB, total=64 * GIB),
    )
    monkeypatch.setattr(flashvsr_mlx_cache, "cache_enabled", lambda: True)
    monkeypatch.setattr(flashvsr_mlx_cache, "is_cache_valid", lambda _d: False)
    monkeypatch.setattr(
        flashvsr_mlx_cache,
        "prepare_bundle",
        lambda bundle_dir, **_kw: calls.append(Path(bundle_dir)),
    )
    monkeypatch.setattr(server_module, "send_message", sent.append)
    server = WorkerServer(requests=[])
    server.model_store = store

    for install_prepare in (True, False):
        server._prepare_model(
            _request(
                str(expected_dir),
                bundle_dir=str(expected_dir),
                model_id=model.model_id,
                model_kind="flashvsr",
                device="mps",
                install_prepare=install_prepare,
            ),
            threading.Event(),
        )
    assert calls == []
    assert any(isinstance(m, ModelPrepareProgress) and m.phase == "skipped" for m in sent)


def test_unverified_bundle_kind_skips_speculative_prepare(tmp_path, monkeypatch):
    bundle_dir = tmp_path / "kandinsky_vsr_2"
    bundle_dir.mkdir()
    sent: list = []
    monkeypatch.setattr(server_module, "send_message", sent.append)
    server = WorkerServer(requests=[])
    inspected: list = []
    server.model_adapter = SimpleNamespace(
        approved_checkpoint=None,
        status_callback=None,
        inspect=lambda path: inspected.append(path),
        release=list,
    )
    server._prepare_model(
        _request(
            str(bundle_dir),
            bundle_dir=str(bundle_dir),
            model_id="kandinsky_vsr_2_q8",
            model_kind="kandinsky_vsr",
            device="cpu",
        ),
        threading.Event(),
    )
    server._prepare_model(
        _request(
            str(bundle_dir),
            bundle_dir=str(bundle_dir),
            model_id="kandinsky_vsr_2_q8",
            model_kind="kandinsky_vsr",
            device="mps",
            install_prepare=True,
        ),
        threading.Event(),
    )
    assert inspected == []
    assert not any(isinstance(m, ModelPrepareProgress) and m.phase == "ready" for m in sent)


def _video_job(model_path: str, job_id: str, **extra) -> dict:
    data = {
        "job_id": job_id,
        "video_path": "in.mp4",
        "output_video_path": f"{job_id}.mp4",
        "model_path": model_path,
        "model_kind": "spandrel_image",
        "container": "mp4",
        "crf": 20,
        "device": "mps",
        "tile_size": 256,
        "halo": 16,
        "precision": "fp32",
        "safe_memory": False,
        "neural_engine": True,
    }
    data.update(extra)
    return data


@pytest.mark.parametrize("case", ["invalid_crf", "missing_model_path_with_digest"])
def test_malformed_video_job_fails_before_activation_while_prepare_matches(
    tmp_path, monkeypatch, case
):
    import queue

    model_file = tmp_path / "m.pth"
    model_file.write_bytes(b"x" * 100)
    entered = threading.Event()
    release = threading.Event()

    def slow_load(_data, _stop):
        entered.set()
        release.wait(5)

    sent: list = []
    bad_id = f"vid-bad-{case}"
    valid_id = "vid-next-valid"
    bad_event = threading.Event()
    valid_started = threading.Event()
    valid_terminal = threading.Event()

    def capture(msg):
        sent.append(msg)
        msg_job_id = getattr(msg, "job_id", None)
        if msg_job_id == bad_id and isinstance(msg, (JobStarted, JobFailed)):
            bad_event.set()
        if msg_job_id == valid_id and isinstance(msg, JobStarted):
            valid_started.set()
        if msg_job_id == valid_id and isinstance(msg, (VideoJobCompleted, JobFailed, JobCancelled)):
            valid_terminal.set()

    monkeypatch.setattr(server_module, "send_message", capture)
    prepared = _request(str(model_file), device="mps", neural_engine=True)
    incoming: queue.Queue[str] = queue.Queue()
    incoming.put(_line("prepare_request", prepared))

    def requests():
        while True:
            item = incoming.get()
            if item == "__EOF__":
                return
            yield item

    server = WorkerServer(requests=requests())
    server.model_adapter = SimpleNamespace(
        approved_checkpoint=None,
        allow_unverified_checkpoints=False,
        status_callback=None,
        release=lambda: None,
    )
    server.preparer = ModelPreparer(slow_load, Emitted(), _plenty)
    ran_video_jobs: list[str] = []

    def fake_run_video_job(job_id, data):
        ran_video_jobs.append(job_id)
        capture(
            VideoJobCompleted(
                job_id=job_id,
                output_path=str(data.get("output_video_path", "")),
                frames_processed=1,
                elapsed_seconds=0.1,
                inference_seconds=0.05,
            )
        )

    monkeypatch.setattr(server, "_run_video_job", fake_run_video_job)
    monkeypatch.setattr(server, "_check_approved_checkpoint", lambda _data: None)

    runner = threading.Thread(target=server.run, name="localsr-test-worker")
    runner.start()
    try:
        assert entered.wait(5)
        if case == "invalid_crf":
            malformed = _video_job(str(model_file), bad_id, crf=999)
        else:
            malformed = _video_job(
                str(model_file),
                bad_id,
                bundle_dir=str(model_file),
                approved_checkpoint_sha256="a" * 64,
            )
            malformed.pop("model_path")

        incoming.put(_line("video_job_request", malformed))
        assert bad_event.wait(3), f"expected response for {bad_id}, got {sent}"

        # Release the prepare so any waiting job finishes, then submit the next valid job.
        if any(isinstance(m, JobStarted) and m.job_id == bad_id for m in sent):
            release.set()
            incoming.put(_line("video_job_request", _video_job(str(model_file), valid_id)))
            valid_terminal.wait(3)
        else:
            # Verify active state is already clear while the prepare is still running.
            assert server.active_job_id is None
            incoming.put(_line("video_job_request", _video_job(str(model_file), valid_id)))
            assert valid_started.wait(3), f"valid job did not start: {sent}"
            release.set()
            assert valid_terminal.wait(5), f"valid job did not complete: {sent}"

        incoming.put(_line("shutdown_request", {}))
        runner.join(5)
        assert not runner.is_alive()

        bad_starts = [m for m in sent if isinstance(m, JobStarted) and m.job_id == bad_id]
        bad_fails = [m for m in sent if isinstance(m, JobFailed) and m.job_id == bad_id]
        bad_completions = [
            m for m in sent if isinstance(m, VideoJobCompleted) and m.job_id == bad_id
        ]
        valid_completions = [
            m for m in sent if isinstance(m, VideoJobCompleted) and m.job_id == valid_id
        ]
        assert bad_starts == [], f"malformed job prematurely announced start: {sent}"
        assert len(bad_fails) == 1, f"expected one JobFailed for {bad_id}, got: {sent}"
        assert bad_completions == [], f"malformed job must not complete: {sent}"
        assert server.active_job_id is None
        assert ran_video_jobs == [valid_id], f"unexpected video executions: {ran_video_jobs}"
        assert len(valid_completions) == 1, f"next valid job did not complete: {sent}"
    finally:
        release.set()
        incoming.put("__EOF__")
        runner.join(5)


def test_malformed_video_job_is_rejected_before_isolated_gfx906_dispatch(tmp_path, monkeypatch):
    model_file = tmp_path / "m.pth"
    model_file.write_bytes(b"x" * 100)
    sent: list = []
    monkeypatch.setattr(server_module, "send_message", sent.append)

    bad = _video_job(str(model_file), "vid-bad-gfx906", crf=999)
    good = _video_job(str(model_file), "vid-good-gfx906")
    server = WorkerServer(
        requests=[
            _line("video_job_request", bad),
            _line("video_job_request", good),
            _line("shutdown_request", {}),
        ]
    )
    isolated_calls: list[str] = []

    def fake_prepare_gfx906(msg):
        isolated_calls.append(str(msg["data"].get("job_id") or ""))
        return True

    monkeypatch.setattr(server, "_prepare_gfx906_gemm_for_request", fake_prepare_gfx906)
    server.run()

    assert isolated_calls == ["vid-good-gfx906"]
    bad_fails = [m for m in sent if isinstance(m, JobFailed) and m.job_id == "vid-bad-gfx906"]
    bad_starts = [m for m in sent if isinstance(m, JobStarted) and m.job_id == "vid-bad-gfx906"]
    assert bad_starts == []
    assert len(bad_fails) == 1
    assert server.active_job_id is None


def test_post_activation_video_failure_deactivates_and_emits_one_failure(tmp_path, monkeypatch):
    import queue

    model_file = tmp_path / "m.pth"
    model_file.write_bytes(b"x" * 100)
    entered = threading.Event()
    release = threading.Event()

    def slow_load(_data, _stop):
        entered.set()
        release.wait(5)

    sent: list = []
    first_started = threading.Event()
    second_done = threading.Event()

    def capture(msg):
        sent.append(msg)
        if isinstance(msg, JobStarted) and msg.job_id == "vid-boom":
            first_started.set()
        if isinstance(msg, (VideoJobCompleted, JobFailed)) and msg.job_id == "vid-after":
            second_done.set()

    monkeypatch.setattr(server_module, "send_message", capture)
    prepared = _request(str(model_file), device="mps", neural_engine=True)
    incoming: queue.Queue[str] = queue.Queue()
    incoming.put(_line("prepare_request", prepared))

    def requests():
        while True:
            item = incoming.get()
            if item == "__EOF__":
                return
            yield item

    server = WorkerServer(requests=requests())
    server.model_adapter = SimpleNamespace(
        approved_checkpoint=None,
        allow_unverified_checkpoints=False,
        status_callback=None,
        release=lambda: None,
    )
    server.preparer = ModelPreparer(slow_load, Emitted(), _plenty)
    fail_once = {"raise": True}

    def flaky_release_lowlight():
        if fail_once["raise"]:
            fail_once["raise"] = False
            raise RuntimeError("post-activation setup failure")

    ran_video_jobs: list[str] = []

    def fake_run_video_job(job_id, data):
        ran_video_jobs.append(job_id)
        capture(
            VideoJobCompleted(
                job_id=job_id,
                output_path=str(data.get("output_video_path", "")),
                frames_processed=1,
                elapsed_seconds=0.1,
                inference_seconds=0.05,
            )
        )

    monkeypatch.setattr(server, "_release_lowlight_analyses", flaky_release_lowlight)
    monkeypatch.setattr(server, "_check_approved_checkpoint", lambda _data: None)
    monkeypatch.setattr(server, "_run_video_job", fake_run_video_job)

    runner = threading.Thread(target=server.run, name="localsr-test-worker")
    runner.start()
    try:
        assert entered.wait(5)
        incoming.put(_line("video_job_request", _video_job(str(model_file), "vid-boom")))
        assert first_started.wait(3)
        release.set()
        incoming.put(_line("video_job_request", _video_job(str(model_file), "vid-after")))
        assert second_done.wait(5), sent
        incoming.put(_line("shutdown_request", {}))
        runner.join(5)
        assert not runner.is_alive()

        boom_fails = [m for m in sent if isinstance(m, JobFailed) and m.job_id == "vid-boom"]
        after_done = [
            m for m in sent if isinstance(m, VideoJobCompleted) and m.job_id == "vid-after"
        ]
        assert len(boom_fails) == 1, f"expected one JobFailed for vid-boom, got {sent}"
        assert "post-activation setup failure" in boom_fails[0].error_message
        assert server.active_job_id is None
        assert ran_video_jobs == ["vid-after"]
        assert len(after_done) == 1, f"next valid job did not complete: {sent}"
    finally:
        release.set()
        incoming.put("__EOF__")
        runner.join(5)


@pytest.mark.parametrize("kind", ["job_request", "image_batch_request"])
def test_a_photo_does_not_wait_for_its_prepare_s_core_ml_compile(tmp_path, monkeypatch, kind):
    """A photo (or photo batch) for the prepared model waits for the weights, not for the
    Neural Engine compile: the compile goes on in the background and the photo starts at
    once on the standard path (lane 395)."""
    import queue

    from localsr.worker import image_batch as image_batch_module

    model_file = tmp_path / "m.pth"
    model_file.write_bytes(b"x" * 100)
    model = _Compiling()
    sent = []
    done = threading.Event()

    def capture(msg):
        sent.append(msg)
        if isinstance(msg, JobCompleted) and msg.job_id == "job-1":
            done.set()

    monkeypatch.setattr(server_module, "send_message", capture)
    monkeypatch.setattr(image_batch_module.ImageBatchRunner, "_plan", lambda _self, _jobs: None)
    prepared = _request(str(model_file), device="mps", neural_engine=True)
    incoming: queue.Queue[str] = queue.Queue()
    incoming.put(_line("prepare_request", prepared))

    def requests():
        while True:
            item = incoming.get()
            if item == "__EOF__":
                return
            yield item

    emitted = Emitted()
    server = _server_with_compiling_model(requests(), model, emitted)
    monkeypatch.setattr(
        server,
        "_run_job",
        lambda job_id, _data: capture(JobCompleted(job_id=job_id, elapsed_seconds=0.1)),
    )
    runner = threading.Thread(target=server.run, name="localsr-test-worker")
    runner.start()
    try:
        assert model.compiling.wait(5)
        job = _image_job(str(model_file), "job-1")
        if kind == "job_request":
            incoming.put(_line(kind, job))
        else:
            second = _image_job(str(model_file), "job-2", output_path="out2.png")
            incoming.put(_line(kind, {"jobs": [job, second]}))
        assert done.wait(2), f"the photo waited for the compile: {sent}"
        assert not model.compiled.is_set()
        assert any("Stopped preparing" in m.message for m in emitted)
        assert model.cancel_event is None, "the prepare's stop is not left on the model"
        incoming.put(_line("shutdown_request", {}))
        runner.join(5)
        assert not runner.is_alive()
    finally:
        _end_compile(model)
        incoming.put("__EOF__")
        runner.join(5)


def test_a_photo_still_waits_for_the_weights_its_prepare_reads(tmp_path):
    """Only the Core ML step is skipped: the weights a prepare reads are the photo's own."""
    model = tmp_path / "m.pth"
    model.write_bytes(b"x" * 100)
    entered, release = threading.Event(), threading.Event()
    steps, messages = [], []
    preparer = ModelPreparer(_two_step_load(entered, release, steps), messages.append, _plenty)
    preparer.start(_request(str(model)))
    assert entered.wait(5)
    key = request_key(_request(str(model)))
    preparer.photo_skips_compile(key)
    waited = threading.Thread(target=preparer.finish, args=(key,))
    waited.start()
    waited.join(0.2)
    assert waited.is_alive(), "the photo waits for the weights"
    release.set()
    waited.join(5)
    assert steps == [("weights", str(model)), ("program", str(model))]
