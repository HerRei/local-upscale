"""A wrapper can exit before the process that still owns the output file."""

import ctypes
import gc
import os
import subprocess
import sys
import time
import weakref
from contextlib import suppress
from types import SimpleNamespace
from unittest.mock import Mock, call

import psutil
import pytest

from localsr.core import child_processes as children


@pytest.mark.parametrize(
    "terminate_first",
    [
        False,
        pytest.param(
            True, marks=pytest.mark.skipif(os.name != "nt", reason="requires a Windows job")
        ),
    ],
)
def test_stop_releases_a_shims_grandchild_output(tmp_path, terminate_first):
    shim_script = tmp_path / "shim.py"
    encoder_script = tmp_path / "encoder.py"
    output = tmp_path / "output.mp4"
    pid_file = tmp_path / "encoder.pid"
    shim_script.write_text(
        "import subprocess, sys\n"
        "encoder = subprocess.Popen([sys.executable, *sys.argv[1:]])\n"
        "encoder.wait()\n"
    )
    encoder_script.write_text(
        "import os, sys, time\n"
        "from pathlib import Path\n"
        "with open(sys.argv[1], 'wb') as output:\n"
        "    output.write(b'encoding')\n"
        "    output.flush()\n"
        "    ready = Path(sys.argv[2])\n"
        "    ready.with_suffix('.tmp').write_text(str(os.getpid()))\n"
        "    ready.with_suffix('.tmp').replace(ready)\n"
        "    time.sleep(60)\n"
    )
    shim = children.start(
        [sys.executable, str(shim_script), str(encoder_script), str(output), str(pid_file)]
    )
    encoder = None
    try:
        deadline = time.monotonic() + 10
        while not pid_file.exists():
            assert shim.poll() is None and time.monotonic() < deadline
            time.sleep(0.01)
        encoder = psutil.Process(int(pid_file.read_text()))
        assert encoder.is_running()
        if os.name == "nt":
            with pytest.raises(PermissionError) as error:
                output.unlink()
            assert error.value.winerror == 32
        if terminate_first:
            shim.terminate()
            shim.wait(timeout=5)
            assert encoder.is_running()

        children.stop(shim, grace=1.0)
        assert shim.poll() is not None
        output.unlink()
        with suppress(psutil.NoSuchProcess):
            assert not encoder.is_running() or encoder.status() == psutil.STATUS_ZOMBIE
    finally:
        remaining = [encoder] if encoder is not None else children._descendants(shim.pid)
        for descendant in remaining:
            with suppress(psutil.Error):
                if descendant.is_running():
                    descendant.kill()
        if shim.poll() is None:
            shim.kill()
        shim.wait(timeout=5)


def test_windows_job_layouts():
    wide = ctypes.sizeof(ctypes.c_size_t) == 8
    assert ctypes.sizeof(children._BasicLimits) == (64 if wide else 48)
    assert ctypes.sizeof(children._IOCounters) == 48
    assert ctypes.sizeof(children._ExtendedLimits) == (144 if wide else 112)
    assert children._BasicLimits.LimitFlags.offset == 16
    assert children._ExtendedLimits.IoInfo.offset == (64 if wide else 48)
    assert ctypes.sizeof(children._BasicAccounting) == 48
    assert children._BasicAccounting.ActiveProcesses.offset == 40
    pid_list = type(children._process_id_list(1))
    assert pid_list.NumberOfAssignedProcesses.offset == 0
    assert pid_list.NumberOfProcessIdsInList.offset == 4
    assert pid_list.ProcessIdList.offset == 8
    assert ctypes.sizeof(pid_list) == (16 if wide else 12)


@pytest.fixture
def windows(monkeypatch):
    # Keep pathlib and pytest on the host platform.
    monkeypatch.setattr(children, "os", SimpleNamespace(name="nt"))
    kernel = Mock()
    kernel.CreateJobObjectW.return_value = 0x123456789
    monkeypatch.setattr(ctypes, "WinDLL", lambda *_a, **_kw: kernel, raising=False)
    process = Mock(pid=123, _handle=0x987654321)
    process.poll.return_value = None
    monkeypatch.setattr(subprocess, "Popen", Mock(return_value=process))
    taskkill = Mock()
    monkeypatch.setattr(subprocess, "run", taskkill)
    parent = Mock()
    parent.children.return_value = []
    monkeypatch.setattr(psutil, "Process", Mock(return_value=parent))
    return kernel, process, taskkill, parent


@pytest.mark.parametrize("returncode, counts", [(None, [2, 1, 0]), (1, [1, 0]), (0, [0])])
def test_windows_job_drains_even_after_the_shim_exits(windows, returncode, counts):
    kernel, process, taskkill, parent = windows
    handle = kernel.CreateJobObjectW.return_value
    active = iter(counts)
    accounting_queries = 0

    def configure(job, kind, data, size):
        assert (job, kind, size) == (handle, 9, ctypes.sizeof(children._ExtendedLimits))
        limits = ctypes.cast(data, ctypes.POINTER(children._ExtendedLimits)).contents
        assert limits.BasicLimitInformation.LimitFlags == 0x2000
        return 1

    def query(job, kind, data, size, length):
        nonlocal accounting_queries
        assert (job, length) == (handle, None)
        if kind == 1:
            assert size == 48
            accounting_queries += 1
            info = ctypes.cast(data, ctypes.POINTER(children._BasicAccounting)).contents
            info.ActiveProcesses = next(active)
            return 1
        assert kind == 3
        pid_list = ctypes.cast(data, ctypes.POINTER(type(children._process_id_list(16)))).contents
        pid_list.NumberOfAssignedProcesses = 1
        pid_list.NumberOfProcessIdsInList = 1
        pid_list.ProcessIdList[0] = 456
        return 1

    kernel.SetInformationJobObject.side_effect = configure
    kernel.QueryInformationJobObject.side_effect = query
    kernel.OpenProcess.return_value = 0x555
    kernel.WaitForSingleObject.return_value = 0
    children.start(["shim"])
    children.track(process)
    process.poll.return_value = returncode
    children.stop(process)
    children.stop(process)

    kernel.CreateJobObjectW.assert_called_once_with(None, None)
    kernel.SetInformationJobObject.assert_called_once()
    kernel.AssignProcessToJobObject.assert_called_once_with(handle, process._handle)
    assert accounting_queries == len(counts)
    if counts[0]:
        kernel.OpenProcess.assert_called_once_with(0x00100000, False, 456)
        kernel.TerminateJobObject.assert_called_once_with(handle, 1)
        kernel.WaitForSingleObject.assert_called_once()
        assert kernel.WaitForSingleObject.call_args.args[0] == 0x555
        assert kernel.CloseHandle.call_args_list == [call(0x555), call(handle)]
    else:
        kernel.OpenProcess.assert_not_called()
        kernel.TerminateJobObject.assert_not_called()
        kernel.WaitForSingleObject.assert_not_called()
        kernel.CloseHandle.assert_called_once_with(handle)
    assert kernel.method_calls[-1] == call.CloseHandle(handle)
    for name, *_ in kernel.method_calls:
        function = getattr(kernel, name)
        assert isinstance(function.argtypes, tuple)
        assert isinstance(function.restype, type)
    parent.children.assert_not_called()
    taskkill.assert_not_called()


@pytest.mark.parametrize(
    "failure", ["CreateJobObjectW", "SetInformationJobObject", "AssignProcessToJobObject"]
)
def test_windows_job_refusal_stops_the_captured_tree(windows, monkeypatch, failure):
    kernel, process, taskkill, parent = windows
    getattr(kernel, failure).return_value = 0
    encoder = Mock(pid=456)
    parent.children.return_value = [encoder]
    waits = Mock(side_effect=[([], [encoder]), ([encoder], [])])
    monkeypatch.setattr(psutil, "wait_procs", waits)
    events = Mock()
    events.attach_mock(parent.children, "snapshot")
    events.attach_mock(taskkill, "taskkill")
    events.attach_mock(process.terminate, "terminate")

    children.start(["shim"])
    if failure == "CreateJobObjectW":
        kernel.CloseHandle.assert_not_called()
    else:
        kernel.CloseHandle.assert_called_once_with(kernel.CreateJobObjectW.return_value)
    children.stop(process)
    assert events.mock_calls[0] == call.snapshot(recursive=True)
    assert events.mock_calls[1] == call.taskkill(
        ["taskkill", "/F", "/T", "/PID", "123"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=0x0800_0000,
        timeout=5,
        check=False,
    )
    process.terminate.assert_called_once()
    encoder.terminate.assert_called_once()
    encoder.kill.assert_called_once()
    assert taskkill.call_args.args[0] == ["taskkill", "/F", "/T", "/PID", "456"]
    assert waits.call_args_list == [call([encoder], timeout=1), call([encoder], timeout=2)]


def test_windows_job_drain_is_bounded(windows, monkeypatch):
    kernel, process, taskkill, _ = windows
    accounting_queries = 0

    def still_active(_job, kind, data, _size, _length):
        nonlocal accounting_queries
        if kind == 3:
            return 0
        accounting_queries += 1
        info = ctypes.cast(data, ctypes.POINTER(children._BasicAccounting)).contents
        info.ActiveProcesses = 1
        return 1

    kernel.QueryInformationJobObject.side_effect = still_active
    clock = Mock(side_effect=[10.0, 15.0])
    monkeypatch.setattr(children, "time", SimpleNamespace(monotonic=clock))
    children.track(process)
    children.stop(process, grace=1)
    kernel.TerminateJobObject.assert_called_once()
    assert accounting_queries == 2
    kernel.CloseHandle.assert_called_once()
    taskkill.assert_called_once()
    process.terminate.assert_called_once()


def test_windows_missing_taskkill_still_stops_the_process(windows):
    kernel, process, taskkill, parent = windows
    kernel.AssignProcessToJobObject.return_value = 0
    parent.children.side_effect = psutil.AccessDenied()
    taskkill.side_effect = FileNotFoundError()
    children.track(process)
    children.stop(process)
    process.terminate.assert_called_once()
    process.wait.assert_called_once_with(timeout=5.0)


def test_windows_exited_without_job_skips_taskkill(windows):
    kernel, process, taskkill, _ = windows
    kernel.AssignProcessToJobObject.return_value = 0
    children.track(process)
    process.poll.return_value = 0
    children.stop(process)
    taskkill.assert_not_called()
    process.terminate.assert_not_called()


def test_windows_job_closes_when_the_process_is_forgotten(windows):
    kernel, process, _, _ = windows
    children.track(process)
    # The fixture holds the mock, so use a separate process with no other owners.
    other = Mock(pid=456, _handle=123)
    other.poll.return_value = None
    children.track(other)
    del other
    gc.collect()
    kernel.CloseHandle.assert_called_once_with(kernel.CreateJobObjectW.return_value)
    children.stop(process)


def test_windows_track_accepts_fake_popen_without_handle(windows):
    kernel, _, taskkill, _ = windows

    class _FakeChild:
        def __init__(self):
            self.pid = 424242
            self.terminated = False

        def poll(self):
            return 0 if self.terminated else None

        def terminate(self):
            self.terminated = True

        def wait(self, timeout=None):
            return 0

    fake = _FakeChild()
    children.track(fake)
    kernel.CreateJobObjectW.assert_not_called()
    children.stop(fake)
    assert fake.terminated is True
    taskkill.assert_not_called()


def test_windows_job_waits_for_member_handles_and_retries_more_data(windows, monkeypatch):
    kernel, process, _, _ = windows
    handle = kernel.CreateJobObjectW.return_value
    active = iter([2, 0])
    pid_list_calls = 0
    last_error = [0]

    monkeypatch.setattr(
        ctypes, "set_last_error", lambda code: last_error.__setitem__(0, code), raising=False
    )
    monkeypatch.setattr(ctypes, "get_last_error", lambda: last_error[0], raising=False)

    def query(job, kind, data, size, length):
        nonlocal pid_list_calls
        assert (job, length) == (handle, None)
        if kind == 1:
            info = ctypes.cast(data, ctypes.POINTER(children._BasicAccounting)).contents
            info.ActiveProcesses = next(active)
            return 1
        assert kind == 3
        pid_list_calls += 1
        if pid_list_calls == 1:
            small = ctypes.cast(data, ctypes.POINTER(type(children._process_id_list(16)))).contents
            small.NumberOfAssignedProcesses = 20
            small.NumberOfProcessIdsInList = 16
            last_error[0] = 234  # ERROR_MORE_DATA
            return 0
        assert size >= ctypes.sizeof(children._process_id_list(24))
        large = ctypes.cast(data, ctypes.POINTER(type(children._process_id_list(24)))).contents
        large.NumberOfAssignedProcesses = 2
        large.NumberOfProcessIdsInList = 2
        large.ProcessIdList[0] = 456
        large.ProcessIdList[1] = 789
        return 1

    kernel.QueryInformationJobObject.side_effect = query
    kernel.OpenProcess.side_effect = [0xA1, 0xA2]
    kernel.WaitForSingleObject.return_value = 0

    children.track(process)
    children.stop(process, grace=1.0)

    assert pid_list_calls == 2
    assert kernel.OpenProcess.call_args_list == [
        call(0x00100000, False, 456),
        call(0x00100000, False, 789),
    ]
    names = [name for name, *_ in kernel.method_calls]
    term_idx = names.index("TerminateJobObject")
    wait_indices = [i for i, name in enumerate(names) if name == "WaitForSingleObject"]
    assert len(wait_indices) == 2 and all(i > term_idx for i in wait_indices)
    assert kernel.CloseHandle.call_args_list == [call(0xA1), call(0xA2), call(handle)]


def test_stop_and_stop_all_skip_descendants_for_exited_process(monkeypatch):
    monkeypatch.setattr(children, "_running", weakref.WeakKeyDictionary())
    monkeypatch.setattr(children, "_snapshot", ())
    unrelated_child = Mock(pid=88888)
    unrelated_parent = Mock()
    unrelated_parent.children.return_value = [unrelated_child]
    process_lookup = Mock(return_value=unrelated_parent)
    monkeypatch.setattr(psutil, "Process", process_lookup)

    reaped_one = Mock(pid=77771)
    reaped_one.poll.return_value = 0
    children.track(reaped_one)
    children.stop(reaped_one)

    reaped_two = Mock(pid=77772)
    reaped_two.poll.return_value = 0
    children.track(reaped_two)
    children.stop_all()

    process_lookup.assert_not_called()
    unrelated_parent.children.assert_not_called()
    unrelated_child.terminate.assert_not_called()
    unrelated_child.kill.assert_not_called()


def test_external_ffmpeg_run_cancels_after_wrapper_exits_while_grandchild_holds_stdout(
    tmp_path, monkeypatch
):
    import threading

    from localsr.core import external_ffmpeg

    shim_script = tmp_path / "shim.py"
    grandchild_script = tmp_path / "grandchild.py"
    pid_file = tmp_path / "grandchild.pid"
    shim_script.write_text(
        "import subprocess, sys, time\n"
        "from pathlib import Path\n"
        "grandchild = subprocess.Popen([sys.executable, sys.argv[1], sys.argv[2]])\n"
        "pid_file = Path(sys.argv[2])\n"
        "deadline = time.monotonic() + 10\n"
        "while not pid_file.exists() and time.monotonic() < deadline:\n"
        "    time.sleep(0.01)\n"
        "sys.exit(0)\n",
        encoding="utf-8",
    )
    grandchild_script.write_text(
        "import os, sys, time\n"
        "from pathlib import Path\n"
        "sys.stdout.write('frame=1\\n')\n"
        "sys.stdout.flush()\n"
        "ready = Path(sys.argv[1])\n"
        "ready.with_suffix('.tmp').write_text(str(os.getpid()), encoding='utf-8')\n"
        "ready.with_suffix('.tmp').replace(ready)\n"
        "time.sleep(60)\n",
        encoding="utf-8",
    )

    started: list[subprocess.Popen] = []
    real_start = children.start

    class _PosixJobStandIn:
        def __init__(self, pid_path):
            self._pid_path = pid_path

        def stop(self, grace: float) -> bool:
            if self._pid_path.exists():
                with suppress(psutil.Error, ValueError):
                    proc = psutil.Process(int(self._pid_path.read_text(encoding="utf-8")))
                    proc.terminate()
                    proc.wait(timeout=max(grace, 2.0))
            return True

        def close(self) -> None:
            pass

    def start_shim(_command, **options):
        proc = real_start(
            [sys.executable, str(shim_script), str(grandchild_script), str(pid_file)],
            **options,
        )
        if os.name != "nt":
            with children._lock:
                children._running[proc].job = _PosixJobStandIn(pid_file)
        started.append(proc)
        return proc

    monkeypatch.setattr(external_ffmpeg, "start_child", start_shim)
    fake_ffmpeg = external_ffmpeg.ExternalFFmpeg(
        path=str(shim_script), version="test", encoders=frozenset()
    )
    cancel_event = threading.Event()
    outcome: list[BaseException | None] = []

    def run_target():
        try:
            external_ffmpeg._run(
                fake_ffmpeg,
                [],
                cancel_event=cancel_event,
                stage="test",
            )
            outcome.append(None)
        except BaseException as error:
            outcome.append(error)

    worker = threading.Thread(target=run_target, daemon=True)
    grandchild_proc = None
    try:
        worker.start()
        deadline = time.monotonic() + 10
        while (not pid_file.exists() or not started or started[0].poll() is None) and (
            time.monotonic() < deadline
        ):
            time.sleep(0.01)
        assert pid_file.exists() and started and started[0].poll() is not None
        grandchild_proc = psutil.Process(int(pid_file.read_text(encoding="utf-8")))
        assert grandchild_proc.is_running()
        # Let watch_cancel observe that the wrapper has already exited.
        time.sleep(0.25)
        cancel_event.set()
        worker.join(timeout=3.0)
        assert not worker.is_alive(), "_run() hung waiting on stdout after wrapper exited"
        assert len(outcome) == 1 and isinstance(outcome[0], InterruptedError)
        with suppress(psutil.NoSuchProcess):
            assert (
                not grandchild_proc.is_running() or grandchild_proc.status() == psutil.STATUS_ZOMBIE
            )
    finally:
        if grandchild_proc is not None:
            with suppress(psutil.Error):
                if grandchild_proc.is_running():
                    grandchild_proc.kill()
                    grandchild_proc.wait(timeout=2)
        worker.join(timeout=2.0)


@pytest.mark.skipif(os.name != "posix", reason="POSIX signal handler")
@pytest.mark.parametrize("held", ["child_lock", "global_lock"])
def test_posix_termination_signal_handler_does_not_deadlock_on_held_locks(monkeypatch, held):
    import signal

    handlers = {}
    killed = []
    real_signal = signal.signal
    real_kill = os.kill
    self_pid = os.getpid()

    def fake_signal(num, action):
        if num in (signal.SIGTERM, signal.SIGHUP):
            handlers[num] = action
            return signal.SIG_DFL
        return real_signal(num, action)

    def fake_kill(pid, num):
        if pid == self_pid:
            killed.append((pid, num))
            return
        real_kill(pid, num)

    monkeypatch.setattr(children.signal, "signal", fake_signal)
    monkeypatch.setattr(children.os, "kill", fake_kill)

    children.stop_children_on_termination()
    handler = handlers[signal.SIGTERM]

    proc = children.start([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        with children._lock:
            child = children._running[proc]
        lock = child.lock if held == "child_lock" else children._lock

        # Invoke handler on the SAME thread while holding the lock, bounded by a watchdog
        # so a deadlock fails fast instead of hanging the test runner.
        previous = real_signal(
            signal.SIGALRM, lambda *_a: (_ for _ in ()).throw(TimeoutError("handler deadlocked"))
        )
        signal.alarm(5)
        try:
            with lock:
                handler(signal.SIGTERM, None)
        finally:
            signal.alarm(0)
            real_signal(signal.SIGALRM, previous)

        assert proc.wait(timeout=5) is not None
        assert killed == [(self_pid, signal.SIGTERM)]
        assert handlers[signal.SIGTERM] == signal.SIG_DFL
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)
