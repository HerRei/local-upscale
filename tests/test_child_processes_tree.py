"""A wrapper can exit before the process that still owns the output file."""

import ctypes
import gc
import os
import subprocess
import sys
import time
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

    def configure(job, kind, data, size):
        assert (job, kind, size) == (handle, 9, ctypes.sizeof(children._ExtendedLimits))
        limits = ctypes.cast(data, ctypes.POINTER(children._ExtendedLimits)).contents
        assert limits.BasicLimitInformation.LimitFlags == 0x2000
        return 1

    def query(job, kind, data, size, length):
        assert (job, kind, size, length) == (handle, 1, 48, None)
        info = ctypes.cast(data, ctypes.POINTER(children._BasicAccounting)).contents
        info.ActiveProcesses = next(active)
        return 1

    kernel.SetInformationJobObject.side_effect = configure
    kernel.QueryInformationJobObject.side_effect = query
    children.start(["shim"])
    children.track(process)
    process.poll.return_value = returncode
    children.stop(process)
    children.stop(process)

    kernel.CreateJobObjectW.assert_called_once_with(None, None)
    kernel.SetInformationJobObject.assert_called_once()
    kernel.AssignProcessToJobObject.assert_called_once_with(handle, process._handle)
    assert kernel.QueryInformationJobObject.call_count == len(counts)
    if counts[0]:
        kernel.TerminateJobObject.assert_called_once_with(handle, 1)
    else:
        kernel.TerminateJobObject.assert_not_called()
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

    def still_active(_job, _kind, data, _size, _length):
        info = ctypes.cast(data, ctypes.POINTER(children._BasicAccounting)).contents
        info.ActiveProcesses = 1
        return 1

    kernel.QueryInformationJobObject.side_effect = still_active
    clock = Mock(side_effect=[10.0, 15.0])
    monkeypatch.setattr(children, "time", SimpleNamespace(monotonic=clock))
    children.track(process)
    children.stop(process, grace=1)
    kernel.TerminateJobObject.assert_called_once()
    assert kernel.QueryInformationJobObject.call_count == 2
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
