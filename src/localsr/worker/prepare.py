"""Getting the next photo job's model ready while the engine is idle.

The host asks with a prepare_request when a photo is added or selected and nothing runs. The
model is loaded as the job will load it, and on the Neural Engine its program is compiled (or
read from the compile cache) and loaded for the job's tile size, so the job's first tile does
not wait for either. The model then stays loaded, as it does after a job.

A prepare never runs beside other work on the engine: every request that uses the engine
first stops it (``finish``). The job it was made for (the same model, device, precision,
Neural Engine choice, tile and halo) waits for the load under way, which it would otherwise
do itself; any other request stops it. A stop ends the prepare after its current step
(reading the weights), or at once while the Neural Engine program compiles, as a job's own
Stop ends that compile's wait; a Stop or a shutdown does so without waiting (``stop``). It is
skipped when memory is not plentiful, and a newer request replaces an older one that has not
started.
"""

from __future__ import annotations

import os
import sys
import threading
import time
import traceback
from collections.abc import Callable
from typing import Any

from localsr.protocol.messages import LogMessage, WorkerMessage

# Requests that leave the engine's models alone and so need not wait for a prepare.
LIGHT_REQUESTS = frozenset(
    {
        "handshake_request",
        "capabilities_request",
        "media_probe_request",
        "model_speeds_request",
        "preview_request",
        "scan_check_request",
        "cancel_request",
        "prepare_request",
    }
)
# Free memory a prepare leaves for the rest of the computer, beyond the model itself.
RESERVE_BYTES = 2 * 1024**3


def request_key(data: Any) -> tuple | None:
    """What a prepare, a job or a photo batch (its first photo) loads its model with: the
    model, device, precision, Neural Engine choice, tile size and halo. None when it names
    no model or the request is not one of these."""
    if isinstance(data, dict) and isinstance(data.get("jobs"), list) and data["jobs"]:
        data = data["jobs"][0]
    if not isinstance(data, dict) or not isinstance(data.get("model_path"), str):
        return None
    try:
        return (
            data["model_path"],
            str(data["device"]),
            str(data["precision"]),
            bool(data.get("neural_engine", True)),
            int(data["tile_size"]),
            int(data["halo"]),
        )
    except (KeyError, TypeError, ValueError):
        return None


class ModelPreparer:
    """Loads one model at a time on a thread of its own, for the server's engine.

    ``load(data, stop)`` does the work; it checks the event ``stop`` between its steps and
    hands it to a step that can end early (the Neural Engine compile's wait)."""

    def __init__(
        self,
        load: Callable[[dict[str, Any], threading.Event], None],
        emit: Callable[[WorkerMessage], None],
        memory: Callable[[str], dict] | None = None,
    ) -> None:
        self._load = load
        self._emit = emit
        self._memory = memory
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._waiting: dict[str, Any] | None = None
        self._current: tuple | None = None
        self._stop = threading.Event()

    def start(self, data: dict[str, Any]) -> None:
        """Prepare the model ``data`` names, after the one under way."""
        with self._lock:
            self._waiting = dict(data)
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop.clear()
            self._thread = threading.Thread(target=self._run, name="model-prepare", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        """Drop a prepare that has not started and stop the one under way, without waiting:
        a Stop or a shutdown, which may come while a job waits for the prepare."""
        with self._lock:
            self._waiting = None
            self._stop.set()

    def finish(self, key: tuple | None = None, timeout: float | None = None) -> bool:
        """Drop a prepare that has not started and end the one under way: the job with
        ``key`` (``request_key``) lets it finish, anything else stops it. Waits at most
        ``timeout`` seconds; returns whether no prepare runs any more."""
        with self._lock:
            self._waiting = None
            thread = self._thread
            if self._current is None or self._current != key:
                self._stop.set()
        if thread is None:
            return True
        thread.join(timeout)
        return not thread.is_alive()

    def alive(self) -> bool:
        """Whether a prepare still runs (one in native code cannot be stopped)."""
        with self._lock:
            thread = self._thread
        return thread is not None and thread.is_alive()

    def _refusal(self, data: dict[str, Any]) -> str:
        if self._memory is None:
            return ""
        try:
            snapshot = self._memory(str(data["device"]))
        except Exception:  # noqa: BLE001 - without a reading, nothing is loaded early
            return "memory could not be read."
        if snapshot.get("system_memory_pressure_level", "low") != "low":
            return "the computer is short of memory."
        free = int(snapshot.get("system_ram_available") or 0)
        try:
            size = os.path.getsize(str(data["model_path"]))
        except OSError:
            return "the model file could not be read."
        if free < size * 3 + RESERVE_BYTES:
            return "the computer is short of memory."
        return ""

    def _run(self) -> None:
        while True:
            with self._lock:
                data, self._waiting = self._waiting, None
                if data is None or self._stop.is_set():
                    self._thread = None
                    self._current = None
                    return
                self._current = request_key(data)
            reason = self._refusal(data)
            if reason:
                self._emit(LogMessage(level="info", message=f"Not preparing the model: {reason}"))
                continue
            started = time.monotonic()
            try:
                self._load(data, self._stop)
            except InterruptedError:
                pass  # stopped during a step that ends early; said below
            except Exception as error:  # noqa: BLE001 - the job reports a real failure itself
                traceback.print_exc(file=sys.stderr)
                self._emit(
                    LogMessage(level="warning", message=f"The model was not prepared: {error}")
                )
                continue
            done = "Stopped preparing the model" if self._stop.is_set() else "Prepared the model"
            self._emit(
                LogMessage(level="info", message=f"{done} in {time.monotonic() - started:.1f} s.")
            )
