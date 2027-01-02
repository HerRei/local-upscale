"""Keep the programs the worker starts (FFmpeg, the system codec helper) from outliving it.

They are started in the worker's own process group, never in a new one: the
desktop host starts the worker as the leader of a group (POSIX) or in a
kill-on-close Job Object (Windows) and ends the whole of it, which only reaches
programs that stayed inside. This module covers the exits the host does not:
the worker ends or is asked to terminate while a program still runs.
"""

from __future__ import annotations

import atexit
import ctypes
import os
import signal
import subprocess
import sys
import threading
import time
import weakref
from contextlib import suppress

import psutil

_running: weakref.WeakKeyDictionary[subprocess.Popen, _Child] = weakref.WeakKeyDictionary()
# Atomic weakref tuple read by the POSIX signal handler without taking _lock.
_snapshot: tuple[weakref.ref[subprocess.Popen], ...] = ()
_lock = threading.Lock()
_low_priority = False
# Linux: the nice value each process had before Low priority lowered it, by pid.
_normal_nice: dict[int, int] = {}

_PRIO_DARWIN_PROCESS = 4
_PRIO_DARWIN_BG = 0x1000
_LOW_NICE = 10


def _darwin_libc():
    try:
        libc = ctypes.CDLL("libc.dylib")
        libc.setpriority.restype = ctypes.c_int
        libc.setpriority.argtypes = [ctypes.c_int, ctypes.c_uint, ctypes.c_int]
        return libc
    except OSError:
        return None


def _apply_pid_priority(pid: int, enabled: bool, *, is_self: bool = False) -> None:
    if pid <= 0:
        return
    if sys.platform == "darwin":
        libc = _darwin_libc()
        if libc is not None:
            who = 0 if is_self else pid
            libc.setpriority(_PRIO_DARWIN_PROCESS, who, _PRIO_DARWIN_BG if enabled else 0)
        # No nice on macOS: it could not be raised back, and background QoS is reversible.
        return
    if os.name == "nt":
        try:
            proc = psutil.Process(pid)
            proc.nice(
                psutil.BELOW_NORMAL_PRIORITY_CLASS if enabled else psutil.NORMAL_PRIORITY_CLASS
            )
        except Exception:
            pass
        return
    if sys.platform.startswith("linux"):
        _apply_linux_nice(pid, enabled, 0 if is_self else pid)
        try:
            proc = psutil.Process(pid)
            if hasattr(proc, "ionice"):
                proc.ionice(psutil.IOPRIO_CLASS_IDLE if enabled else psutil.IOPRIO_CLASS_NONE)
        except Exception:
            pass


def _apply_linux_nice(pid: int, enabled: bool, who: int) -> None:
    """Lower ``pid`` to nice 10, or give it back the nice value it had before.

    Raising the priority again needs CAP_SYS_NICE or an RLIMIT_NICE that allows the old
    value; without either the kernel refuses, the process stays at nice 10 until the
    engine starts again (the Linux texts say so), and the old value is kept for a later try.
    A process already at nice 10 or lower priority is left alone.
    """
    try:
        current = os.getpriority(os.PRIO_PROCESS, who)
        if enabled:
            if current < _LOW_NICE:
                with _lock:
                    _normal_nice.setdefault(pid, current)
                os.setpriority(os.PRIO_PROCESS, who, _LOW_NICE)
            elif who != 0 and current == _LOW_NICE:
                # A program started while the engine ran low inherited its nice 10: its
                # normal value is the engine's.
                with _lock:
                    inherited = _normal_nice.get(os.getpid())
                    if inherited is not None:
                        _normal_nice.setdefault(pid, inherited)
            return
        with _lock:
            normal = _normal_nice.get(pid)
        if normal is None:
            return
        if current > normal:
            os.setpriority(os.PRIO_PROCESS, who, normal)
        with _lock:
            _normal_nice.pop(pid, None)
    except ProcessLookupError:
        with _lock:
            _normal_nice.pop(pid, None)
    except OSError:
        pass


def set_low_priority(enabled: bool) -> None:
    """Apply or clear low scheduling priority on this worker and its running children."""
    enabled = bool(enabled)
    with _lock:
        global _low_priority
        _low_priority = enabled
        tracked_pids = [process.pid for process in _running if process.poll() is None]
    _apply_pid_priority(os.getpid(), enabled, is_self=True)
    seen = {os.getpid()}
    for pid in tracked_pids:
        if pid not in seen:
            seen.add(pid)
            _apply_pid_priority(pid, enabled)
    try:
        for child in psutil.Process(os.getpid()).children(recursive=True):
            if child.pid not in seen:
                seen.add(child.pid)
                _apply_pid_priority(child.pid, enabled)
    except Exception:
        pass


# Windows DWORDs are 32 bits even on 64-bit hosts. Keep these layouts testable
# on POSIX, where ctypes.c_ulong can be 64 bits.
class _BasicLimits(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", ctypes.c_uint32),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", ctypes.c_uint32),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", ctypes.c_uint32),
        ("SchedulingClass", ctypes.c_uint32),
    ]


class _IOCounters(ctypes.Structure):
    _fields_ = [
        ("ReadOperationCount", ctypes.c_uint64),
        ("WriteOperationCount", ctypes.c_uint64),
        ("OtherOperationCount", ctypes.c_uint64),
        ("ReadTransferCount", ctypes.c_uint64),
        ("WriteTransferCount", ctypes.c_uint64),
        ("OtherTransferCount", ctypes.c_uint64),
    ]


class _ExtendedLimits(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _BasicLimits),
        ("IoInfo", _IOCounters),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


class _BasicAccounting(ctypes.Structure):
    _fields_ = [
        ("TotalUserTime", ctypes.c_int64),
        ("TotalKernelTime", ctypes.c_int64),
        ("ThisPeriodTotalUserTime", ctypes.c_int64),
        ("ThisPeriodTotalKernelTime", ctypes.c_int64),
        ("TotalPageFaultCount", ctypes.c_uint32),
        ("TotalProcesses", ctypes.c_uint32),
        ("ActiveProcesses", ctypes.c_uint32),
        ("TotalTerminatedProcesses", ctypes.c_uint32),
    ]


_SYNCHRONIZE = 0x00100000
_ERROR_MORE_DATA = 234
_WAIT_OBJECT_0 = 0


def _process_id_list(capacity: int):
    class _ProcessIdList(ctypes.Structure):
        _fields_ = [
            ("NumberOfAssignedProcesses", ctypes.c_uint32),
            ("NumberOfProcessIdsInList", ctypes.c_uint32),
            ("ProcessIdList", ctypes.c_size_t * capacity),
        ]

    return _ProcessIdList()


def _windows_kernel32():
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.argtypes = (ctypes.c_void_p, wintypes.LPCWSTR)
    kernel.CreateJobObjectW.restype = wintypes.HANDLE
    kernel.SetInformationJobObject.argtypes = (
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
    )
    kernel.SetInformationJobObject.restype = wintypes.BOOL
    kernel.QueryInformationJobObject.argtypes = (
        *kernel.SetInformationJobObject.argtypes,
        ctypes.POINTER(wintypes.DWORD),
    )
    kernel.QueryInformationJobObject.restype = wintypes.BOOL
    kernel.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
    kernel.AssignProcessToJobObject.restype = wintypes.BOOL
    kernel.TerminateJobObject.argtypes = (wintypes.HANDLE, wintypes.UINT)
    kernel.TerminateJobObject.restype = wintypes.BOOL
    kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    kernel.WaitForSingleObject.restype = wintypes.DWORD
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel.CloseHandle.restype = wintypes.BOOL
    return kernel


def _process_handle(process: subprocess.Popen) -> int | None:
    raw_handle = getattr(process, "_handle", None)
    if raw_handle is None:
        return None
    try:
        return int(raw_handle)
    except (TypeError, ValueError):
        return None


class _WindowsJob:
    def __init__(self, kernel, handle):
        self.kernel = kernel
        self.handle = handle
        self.close = weakref.finalize(self, kernel.CloseHandle, handle)

    @classmethod
    def attach(cls, process: subprocess.Popen) -> _WindowsJob | None:
        proc_handle = _process_handle(process)
        if proc_handle is None:
            return None
        kernel = _windows_kernel32()
        handle = kernel.CreateJobObjectW(None, None)
        if not handle:
            return None
        job = cls(kernel, handle)
        limits = _ExtendedLimits()
        limits.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        try:
            if kernel.SetInformationJobObject(
                handle, 9, ctypes.byref(limits), ctypes.sizeof(limits)
            ) and kernel.AssignProcessToJobObject(handle, proc_handle):
                return job
        except OSError:
            job.close()
            raise
        job.close()
        return None

    def _active(self) -> int:
        info = _BasicAccounting()
        if not self.kernel.QueryInformationJobObject(
            self.handle, 1, ctypes.byref(info), ctypes.sizeof(info), None
        ):
            raise OSError("Could not query job accounting")
        return info.ActiveProcesses

    def _member_pids(self) -> list[int]:
        set_err = getattr(ctypes, "set_last_error", None)
        get_err = getattr(ctypes, "get_last_error", None)
        capacity = 16
        for attempt in range(8):
            buf = _process_id_list(capacity)
            if set_err is not None:
                set_err(0)
            ok = self.kernel.QueryInformationJobObject(
                self.handle, 3, ctypes.byref(buf), ctypes.sizeof(buf), None
            )
            assigned = buf.NumberOfAssignedProcesses
            count = buf.NumberOfProcessIdsInList
            if ok:
                if isinstance(assigned, int) and assigned > capacity and attempt < 7:
                    capacity = max(capacity * 2, assigned + 4)
                    continue
                if not isinstance(count, int) or count <= 0:
                    return []
                return [
                    int(buf.ProcessIdList[i])
                    for i in range(min(count, capacity))
                    if int(buf.ProcessIdList[i]) > 0
                ]
            if get_err is not None and get_err() == _ERROR_MORE_DATA:
                capacity = max(
                    capacity * 2,
                    assigned + 4
                    if isinstance(assigned, int) and assigned > capacity
                    else capacity * 2,
                )
                continue
            return []
        return []

    def stop(self, grace: float) -> bool:
        """Wait for the last member to release its files, even if the shim has exited."""
        if not self._active():
            return True
        # ActiveProcesses drops to 0 before ObKillProcess finishes closing open file
        # handles; waiting on SYNCHRONIZE process handles waits until handles are closed.
        handles: list[int] = []
        for pid in self._member_pids():
            proc_handle = self.kernel.OpenProcess(_SYNCHRONIZE, False, pid)
            if proc_handle:
                handles.append(proc_handle)
        try:
            if not self.kernel.TerminateJobObject(self.handle, 1):
                return False
            deadline = time.monotonic() + max(grace, 5.0)
            for proc_handle in handles:
                remaining_ms = max(0, int((deadline - time.monotonic()) * 1000))
                if self.kernel.WaitForSingleObject(proc_handle, remaining_ms) != _WAIT_OBJECT_0:
                    return False
            while self._active():
                if time.monotonic() >= deadline:
                    return False
                time.sleep(0.01)
            return True
        finally:
            for proc_handle in handles:
                self.kernel.CloseHandle(proc_handle)


class _Child:
    def __init__(self, process: subprocess.Popen):
        # The cancellation watcher and the caller's finally block can stop the same child.
        self.lock = threading.Lock()
        self.stopped = False
        self.job = None
        self.assignment_failed = False
        if os.name == "nt" and process.poll() is None and _process_handle(process) is not None:
            # A host job can forbid nested jobs. Keep the process usable in that case.
            with suppress(OSError):
                self.job = _WindowsJob.attach(process)
            self.assignment_failed = self.job is None


def track(process: subprocess.Popen) -> subprocess.Popen:
    """Track an externally spawned child process for shutdown and priority updates."""
    global _snapshot
    with _lock:
        if process not in _running:
            _running[process] = _Child(process)
            _snapshot = tuple(ref for ref in _snapshot if ref() is not None) + (
                weakref.ref(process),
            )
        enabled = _low_priority
    if enabled and process.poll() is None:
        _apply_pid_priority(process.pid, True)
    return process


def start(command: list[str], **options) -> subprocess.Popen:
    """Start a program that is stopped again when this process ends.

    The worker keeps reading its own stdin from the host. On Windows a child that
    inherits that pipe blocks at startup while the read is pending (#160), so a
    child gets no stdin unless the caller passes one.
    """
    options.setdefault("stdin", subprocess.DEVNULL)
    process = subprocess.Popen(command, **options)
    return track(process)


def _taskkill(pid: int) -> None:
    with suppress(OSError, subprocess.TimeoutExpired):
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(pid)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=0x0800_0000,  # CREATE_NO_WINDOW
            timeout=5,
            check=False,
        )


def _darwin_descendants(pid: int) -> list[psutil.Process]:
    """Some macOS sandboxes allow child queries but deny psutil's system-wide PID list."""
    libproc = ctypes.CDLL("/usr/lib/libproc.dylib")
    list_children = libproc.proc_listchildpids
    list_children.argtypes = (ctypes.c_int, ctypes.c_void_p, ctypes.c_int)
    list_children.restype = ctypes.c_int
    descendants = []
    pending = [pid]
    while pending:
        parent = pending.pop()
        pids = (ctypes.c_int * 16)()
        count = list_children(parent, pids, ctypes.sizeof(pids))
        while count == len(pids):
            pids = (ctypes.c_int * (2 * count))()
            count = list_children(parent, pids, ctypes.sizeof(pids))
        if count <= 0:
            continue
        for child_pid in pids[:count]:
            with suppress(psutil.Error):
                child = psutil.Process(child_pid)
                if child.ppid() == parent:
                    descendants.append(child)
                    pending.append(child_pid)
    return descendants


def _descendants(pid: int) -> list[psutil.Process]:
    try:
        return psutil.Process(pid).children(recursive=True)
    except PermissionError:
        if sys.platform == "darwin":
            with suppress(psutil.Error, OSError):
                return _darwin_descendants(pid)
    except (psutil.Error, OSError):
        pass
    return []


def _stop_tree(process: subprocess.Popen, grace: float, *, assignment_failed: bool) -> None:
    if process.poll() is not None:
        return
    # Capture identities before stopping the wrapper severs the parent links.
    descendants = _descendants(process.pid)
    if os.name == "nt" and assignment_failed and process.poll() is None:
        # taskkill needs the wrapper's PID while its tree is still intact.
        _taskkill(process.pid)
    stop_process(process, grace)
    if not descendants:
        return
    for child in descendants:
        with suppress(psutil.Error):
            child.terminate()
    with suppress(psutil.Error):
        _, descendants = psutil.wait_procs(descendants, timeout=1)
    for child in descendants:
        with suppress(psutil.Error):
            if os.name == "nt" and child.is_running():
                _taskkill(child.pid)
            child.kill()
    if descendants:
        with suppress(psutil.Error):
            psutil.wait_procs(descendants, timeout=2)


def _stop_child_locked(process: subprocess.Popen, child: _Child, grace: float) -> None:
    if child.stopped:
        return
    if child.job is not None:
        try:
            if child.job.stop(grace):
                process.wait(timeout=2)
                child.stopped = True
                return
        except OSError:
            pass
        finally:
            child.job.close()
            child.job = None
        child.assignment_failed = True
    _stop_tree(process, grace, assignment_failed=child.assignment_failed)
    child.stopped = True


def stop(process: subprocess.Popen, grace: float = 5.0, *, _nonblocking: bool = False) -> None:
    """End the program and its descendants before the caller cleans up their files."""
    if _nonblocking:
        child = None
        if _lock.acquire(blocking=False):
            try:
                child = _running.get(process)
            finally:
                _lock.release()
        if child is None:
            _stop_tree(process, grace, assignment_failed=False)
            return
        if child.lock.acquire(blocking=False):
            try:
                _stop_child_locked(process, child, grace)
            finally:
                child.lock.release()
        elif not child.stopped:
            _stop_tree(process, grace, assignment_failed=child.assignment_failed)
            child.stopped = True
        return
    with _lock:
        child = _running.get(process)
    if child is None:
        _stop_tree(process, grace, assignment_failed=False)
        return
    with child.lock:
        _stop_child_locked(process, child, grace)


def stop_process(process: subprocess.Popen, grace: float = 1.0) -> None:
    """Stop just the given process, allowing it time to handle termination on POSIX."""
    if process.poll() is not None:
        return
    with suppress(OSError):
        process.terminate()
    try:
        process.wait(timeout=grace)
    except subprocess.TimeoutExpired:
        with suppress(OSError):
            process.kill()
        process.wait(timeout=2)


def _signal_tracked_posix(sig: int) -> None:
    """Signal tracked live child processes directly from a POSIX signal handler.

    Avoids ``Popen.wait()`` and ``psutil`` tree walks: if the main thread was
    interrupted inside ``Popen.wait()``, ``Popen._waitpid_lock`` is already held
    and a re-entrant wait would deadlock.
    """
    if os.name == "posix":
        if _lock.acquire(blocking=False):
            try:
                remaining = list(_running)
            finally:
                _lock.release()
        else:
            remaining = [proc for ref in _snapshot if (proc := ref()) is not None]
        my_pgid = None
        with suppress(OSError):
            my_pgid = os.getpgrp()
        for process in remaining:
            if getattr(process, "returncode", None) is not None:
                continue
            pid = getattr(process, "pid", None)
            if not pid:
                continue
            with suppress(OSError):
                pgid = os.getpgid(pid)
                if pgid == pid and (my_pgid is None or pgid != my_pgid):
                    os.killpg(pgid, sig)
            with suppress(OSError):
                os.kill(pid, sig)


def stop_all(*, _nonblocking: bool = False) -> None:
    if _nonblocking:
        if _lock.acquire(blocking=False):
            try:
                remaining = list(_running)
            finally:
                _lock.release()
        else:
            remaining = [proc for ref in _snapshot if (proc := ref()) is not None]
    else:
        with _lock:
            remaining = list(_running)
    for process in remaining:
        try:
            stop(process, grace=2.0, _nonblocking=_nonblocking)
        except (OSError, subprocess.SubprocessError):
            pass


atexit.register(stop_all)


def stop_children_on_termination() -> None:
    """POSIX: a terminate or hangup signal stops the running programs before the process ends.

    Python's default for these signals ends the process at once, without
    ``atexit``. Call this from the main thread of a worker process.
    """
    if os.name == "posix":

        def handler(number: int, _frame) -> None:
            try:
                _signal_tracked_posix(signal.SIGTERM)
            except Exception:  # noqa: BLE001
                pass
            finally:
                signal.signal(number, signal.SIG_DFL)
                os.kill(os.getpid(), number)

        signal.signal(signal.SIGTERM, handler)
        signal.signal(signal.SIGHUP, handler)


def _bundle_folders(environment: dict) -> list[str]:
    """The folders that are LocalSR's and not the system's: a frozen engine's own folder and
    its sys._MEIPASS, and the mounted AppImage ($APPDIR)."""
    folders = [environment.get("APPDIR", "")]
    if getattr(sys, "frozen", False):
        folders += [os.path.dirname(sys.executable), getattr(sys, "_MEIPASS", "")]
    folders = [os.path.normpath(folder) for folder in folders if os.path.isabs(folder)]
    return [folder for folder in folders if os.path.dirname(folder) != folder]


def _in_folders(entry: str, folders: list[str]) -> bool:
    # Compared as text, never resolved: resolving the user's own entries would touch their
    # folders, and one on an automount or a lost network share blocks for minutes (ddp).
    if not os.path.isabs(entry):
        return False
    entry = os.path.normpath(entry)
    return any(entry == folder or entry.startswith(folder + os.sep) for folder in folders)


def native_environment() -> dict:
    """The environment for a program that has to load the system's libraries, not LocalSR's:
    the user's FFmpeg and the edit runtime.

    A frozen engine runs with its own folder first on the library path; PyInstaller keeps the
    value it started with in ``*_ORIG``. Inside an AppImage that value already starts with the
    AppImage's libraries, and AppRun also points Python, GTK, GIO, GStreamer and PATH into the
    image. A system FFmpeg that loads those older libraries does not start (#264), so on Linux
    every entry inside these folders goes, from every variable.
    """
    environment = os.environ.copy()
    from localsr.core.edition import is_legacy_apple_silicon_macos

    if is_legacy_apple_silicon_macos():
        environment["GGML_METAL_DEVICES"] = "0"
    if getattr(sys, "frozen", False):
        for key in ("LD_LIBRARY_PATH", "DYLD_LIBRARY_PATH"):
            original = environment.get(key + "_ORIG", "")
            if original:
                environment[key] = original
            else:
                environment.pop(key, None)
    if not sys.platform.startswith("linux"):
        return environment
    folders = _bundle_folders(environment)
    if not folders:
        return environment
    for key, value in list(environment.items()):
        entries = value.split(":")
        kept = [entry for entry in entries if not _in_folders(entry, folders)]
        if len(kept) == len(entries):
            continue
        # An empty entry is the working folder on LD_LIBRARY_PATH: none is kept.
        kept = [entry for entry in kept if entry]
        if kept:
            environment[key] = ":".join(kept)
        else:
            del environment[key]
    return environment


def stop_process_tree(process):
    """End a program and whatever it started, even when it cannot clean up after itself.

    The edit guard runs sd-cli as its child. On Windows ``terminate`` is a hard kill the guard
    cannot catch, and on any system a guard that does not exit in time is killed: its sd-cli
    would stay in the engine's process group (or Job Object) until the whole engine ends.
    """
    stop(process, grace=1)
