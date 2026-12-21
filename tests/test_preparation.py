import ast
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from localsr.core import preparation
from localsr.core.preparation import PreparationTimeout, bounded_preparation, busy_slot


@pytest.fixture(autouse=True)
def fast_waits(monkeypatch):
    monkeypatch.setattr(preparation, "WAIT_SLICE_SECONDS", 0.02)
    monkeypatch.setattr(preparation, "STATUS_INTERVAL_SECONDS", 0.1)
    preparation._abandoned.clear()
    yield
    preparation._abandoned.clear()


def call(work, limit=1.0, slot="test", **options):
    return bounded_preparation(
        "Preparing X", limit, work, fallback="going on", slot=slot, **options
    )


def test_returns_the_result_and_reraises_the_errors_of_the_work():
    assert call(lambda: 7) == 7
    with pytest.raises(ValueError, match="bad"):
        call(lambda: (_ for _ in ()).throw(ValueError("bad")))


def test_gives_up_at_the_limit_and_leaves_one_thread_behind():
    release = threading.Event()
    started = time.monotonic()
    with pytest.raises(PreparationTimeout):
        call(release.wait, limit=0.2)
    assert time.monotonic() - started < 1.0
    assert busy_slot("test")
    # A second compile is not started on top of the first.
    began = time.monotonic()
    with pytest.raises(PreparationTimeout) as refused:
        call(lambda: 1)
    assert refused.value.busy and time.monotonic() - began < 0.1
    release.set()
    deadline = time.monotonic() + 2
    while busy_slot("test") and time.monotonic() < deadline:
        time.sleep(0.01)
    assert not busy_slot("test")
    assert call(lambda: 2) == 2


def test_a_shared_deadline_cuts_the_limit_short():
    release = threading.Event()
    started = time.monotonic()
    with pytest.raises(PreparationTimeout):
        call(release.wait, limit=30.0, deadline=started + 0.2)
    assert time.monotonic() - started < 1.0
    release.set()


def test_cancellation_is_seen_within_a_second_and_the_helper_is_left_to_finish():
    release, cancel = threading.Event(), threading.Event()
    threading.Timer(0.1, cancel.set).start()
    started = time.monotonic()
    with pytest.raises(InterruptedError):
        call(release.wait, limit=30.0, cancel_event=cancel)
    assert time.monotonic() - started < 1.0
    release.set()


def test_a_cancelled_job_never_starts_the_work():
    cancel = threading.Event()
    cancel.set()
    ran = []
    with pytest.raises(InterruptedError):
        call(lambda: ran.append(1), cancel_event=cancel)
    assert not ran


def test_late_result_reaches_the_hook():
    release, seen = threading.Event(), []
    with pytest.raises(PreparationTimeout):
        call(lambda: [release.wait(), "done"][1], limit=0.1, on_late=lambda *a: seen.append(a))
    release.set()
    deadline = time.monotonic() + 2
    while not seen and time.monotonic() < deadline:
        time.sleep(0.01)
    assert seen == [("ok", "done")]


def test_status_is_repeated_with_elapsed_time_and_the_way_out():
    release, messages = threading.Event(), []

    def status(message):
        messages.append(message)
        if len(messages) == 3:
            release.set()

    call(release.wait, limit=5.0, status=status)
    assert len(messages) >= 4
    assert messages[0] == "Preparing X. 0 s so far; going on in 5 s if it is not ready."
    assert messages[-1] == ""
    assert all("going on in" in message for message in messages[:-1])


# The guard: nothing in the engine may wait without a bound ----------------------

# Waits that are not preparation phases, each with the reason it cannot hang.
ALLOWED_WAITS = {
    ("core/batch_scheduler.py", "thread.join()"): "workers end after the stop flag is set",
    ("core/child_processes.py", "process.wait()"): "the process was just killed",
    ("core/external_ffmpeg.py", "code = process.wait()"): "an encode, not a preparation",
    (
        "core/external_ffmpeg.py",
        "writer.join()  # cancellation watcher will unblock a blocked stdin write",
    ): "an encode drain; cancellation stops the child process and unblocks stdin",
    (
        "core/external_ffmpeg.py",
        "writer.join()",
    ): "the stop flag is set and the child process was just stopped",
    (
        "core/external_ffmpeg.py",
        "watcher.join()",
    ): "the watcher ends within 0.1 s of the stop flag",
    ("core/gpu_guard.py", "process.wait()"): "the preflight child was just killed",
    ("core/onnx_runtime.py", "watcher.join()"): "the watcher ends within 0.1 s of the event",
    ("core/system_codecs.py", "process.wait()"): "the process was just killed",
    (
        "core/video_chain.py",
        "worker.join()",
    ): "the resize thread checks the stop flag every 20 ms and ends after its current frame",
    ("core/video_pipeline.py", "worker.join()"): "the frame producer stops with its consumer",
    ("desktop_launcher.py", "return subprocess.run("): "the app's launcher, not the engine",
    ("worker/edit_guard.py", "return process.wait()"): "the guarded process ends with the job",
    (
        "worker/image_job.py",
        "thread.join()",
    ): "the save thread exits after the active save finishes and _closed is set",
    (
        "worker/image_job.py",
        "self._thread.join()",
    ): "the result's preview is computed from pixels in memory, and job_completed must follow it",
    (
        "worker/prepare.py",
        "thread.join(timeout)",
    ): "a job waits only for its own model's prepare, bounded by the read and Core ML budgets, and a stop ends it",
}
BOUNDED_CALLS = {"join", "wait", "communicate"}
SUBPROCESS_CALLS = {"run", "check_output", "check_call", "call"}


def _is_num_const(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Constant)
        and isinstance(node.value, (int, float))
        and not isinstance(node.value, bool)
    )


def _ann_is_number(ann: ast.AST | None) -> bool:
    return isinstance(ann, ast.Name) and ann.id in {"int", "float"}


def _is_path_join(name: str, receiver: ast.AST) -> bool:
    if name != "join":
        return False
    if isinstance(receiver, ast.Constant | ast.JoinedStr):
        return True
    if isinstance(receiver, ast.Attribute) and receiver.attr == "path":
        return True
    return isinstance(receiver, ast.Name) and receiver.id in {"ntpath", "posixpath"}


def _collect_module_info(tree: ast.Module) -> tuple[set[str], set[str]]:
    consts: set[str] = set()
    dicts: set[str] = set()
    bad: set[str] = set()
    for stmt in tree.body:
        if (
            isinstance(stmt, ast.Assign)
            and len(stmt.targets) == 1
            and isinstance(stmt.targets[0], ast.Name)
        ):
            name = stmt.targets[0].id
            if _is_num_const(stmt.value):
                if name not in bad:
                    consts.add(name)
            elif (
                isinstance(stmt.value, ast.Dict)
                and stmt.value.values
                and all(_is_num_const(value) for value in stmt.value.values)
            ):
                if name not in bad:
                    dicts.add(name)
            else:
                bad.add(name)
                consts.discard(name)
                dicts.discard(name)
    return consts, dicts


def _fn_bounded_params(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> tuple[set[str], set[str]]:
    args = fn.args
    pos_args = list(args.posonlyargs) + list(args.args)
    defaults = [None] * (len(pos_args) - len(args.defaults)) + list(args.defaults)
    bounded: set[str] = set()
    all_params: set[str] = set()
    for arg, default in list(zip(pos_args, defaults, strict=True)) + list(
        zip(args.kwonlyargs, args.kw_defaults, strict=True)
    ):
        all_params.add(arg.arg)
        if _ann_is_number(arg.annotation) or (
            arg.annotation is None and default is not None and _is_num_const(default)
        ):
            bounded.add(arg.arg)
    return bounded, all_params


def _is_clock_call(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in {"monotonic", "perf_counter"}
    )


def _is_bounded_expr(
    expr: ast.expr,
    consts: set[str],
    dicts: set[str],
    fn_vars: set[str],
    self_attrs: set[str],
) -> bool:
    if _is_num_const(expr):
        return True
    if isinstance(expr, ast.IfExp):
        return _is_bounded_expr(expr.body, consts, dicts, fn_vars, self_attrs) and _is_bounded_expr(
            expr.orelse, consts, dicts, fn_vars, self_attrs
        )
    if isinstance(expr, ast.Call) and isinstance(expr.func, ast.Name):
        if expr.func.id == "min":
            return any(_is_bounded_expr(a, consts, dicts, fn_vars, self_attrs) for a in expr.args)
        if expr.func.id == "max":
            return all(_is_bounded_expr(a, consts, dicts, fn_vars, self_attrs) for a in expr.args)
    if isinstance(expr, ast.BinOp) and isinstance(expr.op, ast.Add | ast.Sub | ast.Mult | ast.Div):
        return (
            _is_clock_call(expr.left)
            or _is_bounded_expr(expr.left, consts, dicts, fn_vars, self_attrs)
        ) and (
            _is_clock_call(expr.right)
            or _is_bounded_expr(expr.right, consts, dicts, fn_vars, self_attrs)
        )
    if isinstance(expr, ast.Subscript) and isinstance(expr.value, ast.Name):
        return expr.value.id in dicts
    if isinstance(expr, ast.Name):
        return expr.id in consts or expr.id in fn_vars
    if (
        isinstance(expr, ast.Attribute)
        and isinstance(expr.value, ast.Name)
        and expr.value.id == "self"
    ):
        return expr.attr in self_attrs
    return False


def _class_bounded_attrs(cls: ast.ClassDef, consts: set[str], dicts: set[str]) -> set[str]:
    attrs: set[str] = set()
    bad: set[str] = set()
    for item in cls.body:
        if isinstance(item, ast.FunctionDef) and item.name == "__init__":
            fn_vars, _ = _fn_bounded_params(item)
            for node in ast.walk(item):
                if isinstance(node, ast.Assign):
                    for target in node.targets:
                        if (
                            isinstance(target, ast.Attribute)
                            and isinstance(target.value, ast.Name)
                            and target.value.id == "self"
                        ):
                            if (
                                _is_bounded_expr(node.value, consts, dicts, fn_vars, set())
                                and target.attr not in bad
                            ):
                                attrs.add(target.attr)
                            else:
                                bad.add(target.attr)
                                attrs.discard(target.attr)
        elif isinstance(item, ast.FunctionDef | ast.AsyncFunctionDef):
            for node in ast.walk(item):
                if isinstance(node, ast.Assign):
                    for target in node.targets:
                        if (
                            isinstance(target, ast.Attribute)
                            and isinstance(target.value, ast.Name)
                            and target.value.id == "self"
                        ):
                            bad.add(target.attr)
                            attrs.discard(target.attr)
    return attrs


def scan_unbounded_waits_in_source(source: str, rel: str) -> set[tuple[str, str]]:
    tree = ast.parse(source)
    consts, dicts = _collect_module_info(tree)
    lines = source.splitlines()
    found: set[tuple[str, str]] = set()

    def visit(node: ast.AST, fn_vars: set[str], self_attrs: set[str]) -> None:
        if isinstance(node, ast.ClassDef):
            cls_attrs = _class_bounded_attrs(node, consts, dicts)
            for child in node.body:
                visit(child, set(), cls_attrs)
            return
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            bounded_params, all_params = _fn_bounded_params(node)
            local_vars = (fn_vars - all_params) | bounded_params
            bad_vars: set[str] = set()
            for stmt in node.body:
                for sub in ast.walk(stmt):
                    if (
                        isinstance(sub, ast.Assign)
                        and len(sub.targets) == 1
                        and isinstance(sub.targets[0], ast.Name)
                    ):
                        var_name = sub.targets[0].id
                        if var_name not in bad_vars and _is_bounded_expr(
                            sub.value, consts, dicts, local_vars, self_attrs
                        ):
                            local_vars.add(var_name)
                        else:
                            bad_vars.add(var_name)
                            local_vars.discard(var_name)
                    elif isinstance(sub, ast.AnnAssign) and isinstance(sub.target, ast.Name):
                        var_name = sub.target.id
                        if (
                            var_name not in bad_vars
                            and _ann_is_number(sub.annotation)
                            and sub.value is not None
                            and _is_bounded_expr(sub.value, consts, dicts, local_vars, self_attrs)
                        ):
                            local_vars.add(var_name)
                        else:
                            bad_vars.add(var_name)
                            local_vars.discard(var_name)
            for child in node.body:
                visit(child, local_vars - bad_vars, self_attrs)
            return
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            name, receiver = node.func.attr, node.func.value
            kw_timeout = next((kw.value for kw in node.keywords if kw.arg == "timeout"), None)
            is_sub = (
                name in SUBPROCESS_CALLS
                and isinstance(receiver, ast.Name)
                and receiver.id == "subprocess"
            )
            if name in BOUNDED_CALLS and not _is_path_join(name, receiver):
                timeout_expr = (
                    kw_timeout if kw_timeout is not None else (node.args[0] if node.args else None)
                )
                if timeout_expr is None or not _is_bounded_expr(
                    timeout_expr, consts, dicts, fn_vars, self_attrs
                ):
                    found.add((rel, lines[node.lineno - 1].strip()))
            elif is_sub:
                if kw_timeout is None or not _is_bounded_expr(
                    kw_timeout, consts, dicts, fn_vars, self_attrs
                ):
                    found.add((rel, lines[node.lineno - 1].strip()))
        for child in ast.iter_child_nodes(node):
            visit(child, fn_vars, self_attrs)

    visit(tree, set(), set())
    return found


def unbounded_waits() -> set[tuple[str, str]]:
    root = Path(__file__).parents[1] / "src" / "localsr"
    found = set()
    for path in sorted(root.rglob("*.py")):
        if "vendor" in path.parts:
            continue
        found |= scan_unbounded_waits_in_source(
            path.read_text(encoding="utf-8"), path.relative_to(root).as_posix()
        )
    return found


def test_the_engine_has_no_unbounded_wait_outside_the_helper():
    """A new thread join, event wait or subprocess call without a timeout fails here:
    give it a timeout, run the phase through bounded_preparation, or list it above
    with the reason it cannot hang."""
    found = unbounded_waits()
    assert found - set(ALLOWED_WAITS) == set()
    assert set(ALLOWED_WAITS) - found == set(), "an allowed wait is gone: drop it from the list"


def test_the_wait_scanner_flags_none_and_unproved_timeouts():
    source = """
import subprocess

def f(t, ev, timeout: float | None = None, limit: float = 1.0):
    t.join()
    t.join(None)
    t.join(timeout=None)
    t.join(timeout)
    ev.wait(unknown_var)
    subprocess.run(["x"], timeout=None)
    t.join(1.0)
    ev.wait(limit)
"""
    found = scan_unbounded_waits_in_source(source, "sample.py")
    assert found == {
        ("sample.py", "t.join()"),
        ("sample.py", "t.join(None)"),
        ("sample.py", "t.join(timeout=None)"),
        ("sample.py", "t.join(timeout)"),
        ("sample.py", "ev.wait(unknown_var)"),
        ("sample.py", 'subprocess.run(["x"], timeout=None)'),
    }


def test_a_checkpoint_that_cannot_be_read_stops_the_job_with_a_sentence(monkeypatch, tmp_path):
    from localsr.core import model_adapter

    monkeypatch.setattr(model_adapter, "MODEL_READ_SECONDS", 0.2)
    release = threading.Event()
    path = tmp_path / "model.pth"
    path.write_bytes(b"x")
    adapter = model_adapter.ModelAdapter(allow_unverified_checkpoints=True)
    adapter.loader = SimpleNamespace(load_from_file=lambda _path: release.wait())
    messages = []
    adapter.status_callback = messages.append
    started = time.monotonic()
    with pytest.raises(RuntimeError, match=r"Reading the model file model\.pth did not finish"):
        adapter.inspect(str(path))
    assert time.monotonic() - started < 2.0
    assert messages and "the job stops in" in messages[0]
    release.set()
    deadline = time.monotonic() + 2
    while preparation.busy_slot("model-read") and time.monotonic() < deadline:
        time.sleep(0.01)


def test_a_read_a_cancelled_preview_left_behind_delays_the_next_read_instead_of_failing_it(
    tmp_path,
):
    from localsr.core import model_adapter

    path = tmp_path / "model.pth"
    path.write_bytes(b"x")
    release = threading.Event()
    first = model_adapter.ModelAdapter(allow_unverified_checkpoints=True)
    first.loader = SimpleNamespace(load_from_file=lambda _path: release.wait(5))
    first.cancel_event = threading.Event()
    threading.Timer(0.1, first.cancel_event.set).start()
    with pytest.raises(InterruptedError):
        first.inspect(str(path))
    assert preparation.busy_slot("model-read")

    second = model_adapter.ModelAdapter(allow_unverified_checkpoints=True)

    def unreadable(_path):
        raise ValueError("not a checkpoint")

    second.loader = SimpleNamespace(load_from_file=unreadable)
    threading.Timer(0.3, release.set).start()
    started = time.monotonic()
    # The second read runs once the first one ends: its own error, not "still running".
    with pytest.raises(RuntimeError, match=r"model\.pth is not a model file LocalSR can read"):
        second.inspect(str(path))
    assert time.monotonic() - started >= 0.15
    assert not preparation.busy_slot("model-read")


def test_the_face_detector_download_before_a_job_has_a_short_limit(monkeypatch, tmp_path):
    from localsr.core import face_detection

    seen = {}

    def download(model, path, **options):
        seen.update(options)
        raise RuntimeError("offline")

    monkeypatch.setattr(face_detection, "download_model", download)
    store = SimpleNamespace(
        path_for=lambda model: tmp_path / "face_landmarker.task", is_installed=lambda model: False
    )
    with pytest.raises(face_detection.FaceDetectionUnavailable, match="offline"):
        face_detection._detector_model_path(store=store, cancel_event=None, allow_download=True)
    assert seen["max_seconds"] == face_detection.DOWNLOAD_SECONDS <= 120


def test_a_worker_that_ends_while_abandoned_work_still_runs_exits_without_finalizing(monkeypatch):
    """A thread stuck in native code (an ONNX export, a compile) aborts the interpreter when
    it finalizes around it, so the exit after the normal shutdown skips that."""
    from localsr.worker import server as server_module

    release = threading.Event()
    with pytest.raises(PreparationTimeout):
        call(release.wait, limit=0.1)
    exits = []
    monkeypatch.setattr(server_module, "detach_request_stream", lambda: None)
    idle = SimpleNamespace(alive=lambda: False)
    monkeypatch.setattr(
        server_module,
        "WorkerServer",
        lambda **_: SimpleNamespace(run=lambda: None, preparer=idle),
    )
    monkeypatch.setattr(server_module.os, "_exit", exits.append)
    monkeypatch.setattr(server_module.sys, "argv", ["worker"])
    server_module.main()
    assert exits == [0]
    release.set()
    deadline = time.monotonic() + 2
    while busy_slot("test") and time.monotonic() < deadline:
        time.sleep(0.01)
    exits.clear()
    server_module.main()
    assert exits == []
