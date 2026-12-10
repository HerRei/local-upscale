"""Small supervisor: worker pipe EOF, pressure or cancellation releases native weights.

This entry point deliberately never imports torch or the inference server.
"""

from __future__ import annotations

import hashlib
import json
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

from localsr.core.child_processes import native_environment, stop_process
from localsr.core.edit_memory import (
    EditPlan,
    check_edit_pressure,
    memory_stalled,
    memory_tight,
    read_host_memory,
)


def process_memory(process) -> int:
    """The editor's own memory: physical footprint on macOS, RSS elsewhere.

    On macOS RSS includes the memory-mapped weights, clean pages the system drops
    under pressure at no cost; the footprint is what Activity Monitor shows.
    """
    if sys.platform == "darwin":
        import ctypes

        class RUsageInfo(ctypes.Structure):
            _fields_ = [("uuid", ctypes.c_uint8 * 16)] + [
                (name, ctypes.c_uint64)
                for name in (
                    "user_time",
                    "system_time",
                    "idle_wakeups",
                    "interrupt_wakeups",
                    "pageins",
                    "wired_size",
                    "resident_size",
                    "phys_footprint",
                    "start_abstime",
                    "exit_abstime",
                )
            ]

        usage = RUsageInfo()
        try:
            libproc = ctypes.CDLL("/usr/lib/libproc.dylib")
            if libproc.proc_pid_rusage(process.pid, 0, ctypes.byref(usage)) == 0:
                return int(usage.phys_footprint)
        except OSError:
            pass
    return process.memory_info().rss


def reset_dll_search():
    if os.name == "nt" and getattr(sys, "frozen", False):
        import ctypes

        ctypes.windll.kernel32.SetDllDirectoryW(None)


def probe(args) -> int:
    """Run help/device enumeration without importing the inference worker."""
    if len(args) != 2 or args[1] not in {"--help", "--list-devices"}:
        return 2
    reset_dll_search()
    try:
        return subprocess.run(
            args,
            stdin=subprocess.DEVNULL,
            env=native_environment(),
            creationflags=0x08000000 if os.name == "nt" else 0,
            # Slightly below the caller's limit in image_edit.PROBE_TIMEOUTS (#160).
            timeout=110 if args[1] == "--list-devices" else 80,
        ).returncode
    except subprocess.TimeoutExpired:
        return 124


def main(args=None) -> int:
    import psutil

    args = sys.argv[1:] if args is None else args
    digest, path = args
    payload = Path(path).read_bytes()
    # The worker passes the plan's digest, so the guard runs exactly the plan it wrote.
    if hashlib.sha256(payload).hexdigest() != digest:
        print("The editing plan changed after it was written.", file=sys.stderr, flush=True)
        return 2
    spec = json.loads(payload)
    plan = EditPlan(**spec["plan"])
    cancelled = threading.Event()

    def read_cancel():
        # The worker keeps this pipe open. A forced restart or crash closes it.
        # Read the raw descriptor: a daemon thread parked inside the buffered
        # reader holds its lock at interpreter shutdown and aborts the process
        # after the child has already finished.
        try:
            descriptor = sys.stdin.fileno()
        except (AttributeError, OSError, ValueError):
            sys.stdin.buffer.read(1)
        else:
            try:
                os.read(descriptor, 1)
            except OSError:
                pass
        cancelled.set()

    threading.Thread(target=read_cancel, daemon=True).start()
    reset_dll_search()
    # The worker terminates a guard that is slow to exit after a cancel. Python's default
    # for SIGTERM ends the process without running ``finally``, which would leave sd-cli
    # running on its own; treat it as a cancel instead. (Windows cannot catch terminate();
    # the worker then ends the guard's children itself, see stop_process_tree.)
    previous_handlers = {}
    if threading.current_thread() is threading.main_thread():
        for name in ("SIGTERM", "SIGHUP"):
            number = getattr(signal, name, None)
            if number is not None:
                previous_handlers[number] = signal.signal(
                    number, lambda _number, _frame: cancelled.set()
                )
    process = None
    try:
        if cancelled.is_set():
            return 130
        # Recheck immediately before spawning, including time spent verifying files.
        memory = read_host_memory(spec["unified"])
        check_edit_pressure(memory, plan, spec["swap_used"], 0)
        if memory.free_ram < plan.required_ram + plan.reserve_ram:
            raise MemoryError("Available memory changed before loading. Close apps and retry.")
        process = subprocess.Popen(
            spec["command"],
            stdin=subprocess.DEVNULL,
            env=native_environment(),
            creationflags=0x08000000 if os.name == "nt" else 0,
        )
        watched = psutil.Process(process.pid)
        warning_since = None
        warning_swap = 0
        critical_samples = 0
        stall_since = None
        tight_swap = None
        while process.poll() is None:
            if cancelled.wait(0.25):
                return 130
            try:
                used = process_memory(watched)
            except psutil.NoSuchProcess:
                break
            memory = read_host_memory(spec["unified"])
            now = time.monotonic()
            raised = memory.pressure in {"warning", "critical"}
            if raised and warning_since is None:
                warning_swap = memory.swap_used
            warning_since = (warning_since or now) if raised else None
            critical_samples = critical_samples + 1 if memory.pressure == "critical" else 0
            stall_since = (stall_since or now) if memory_stalled(memory) else None
            if not memory_tight(memory, plan):
                tight_swap = None
            elif tight_swap is None:
                tight_swap = memory.disk_swap
            check_edit_pressure(
                memory,
                plan,
                spec["swap_used"],
                used,
                warning_seconds=now - warning_since if warning_since else 0.0,
                critical_samples=critical_samples,
                warning_swap=warning_swap,
                stall_seconds=now - stall_since if stall_since else 0.0,
                tight_swap=tight_swap,
            )
        return process.wait()
    except MemoryError as error:
        print(str(error), file=sys.stderr, flush=True)
        return 75
    finally:
        if process is not None:
            stop_process(process)
        for number, handler in previous_handlers.items():
            signal.signal(number, handler)


if __name__ == "__main__":
    raise SystemExit(main())
