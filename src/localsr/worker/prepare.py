"""Getting the next photo job's model ready while the engine is idle.

The host asks with a prepare_request when a photo is added or selected and nothing runs. The
model is loaded as the job will load it, and on the Neural Engine its program is compiled (or
read from the compile cache) and loaded for the job's tile size, so the job's first tile does
not wait for either. The model then stays loaded, as it does after a job.

A prepare never runs beside other work on the engine: every request that uses the engine
first stops it (``finish``). The job it was made for (the same model, device, precision,
Neural Engine choice, tile and halo) waits for the load under way, which it would otherwise
do itself; any other request stops it. A photo job waits for the weights but not for the
Neural Engine program (``photo_skips_compile``): its conversion goes on in the background and
the photo starts on the standard path (coreml_runtime, lane 395). A stop ends the prepare
after its current step (reading the weights), or at once while the Neural Engine program
compiles, as a job's own Stop ends that compile's wait; a Stop or a shutdown does so without
waiting (``stop``). It is skipped when memory is not plentiful, and a newer request replaces
an older one that has not started.
"""

from __future__ import annotations

import os
import sys
import threading
import time
import traceback
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

from localsr.protocol.messages import LogMessage, ModelPrepareProgress, WorkerMessage

# Requests that leave the engine's models alone and so need not wait for a prepare.
LIGHT_REQUESTS = frozenset(
    {
        "handshake_request",
        "capabilities_request",
        "media_probe_request",
        "model_speeds_request",
        "photo_plan_request",
        "preview_request",
        "scan_check_request",
        "cancel_request",
        "prepare_request",
    }
)
# Free memory a prepare leaves for the rest of the computer, beyond the model itself.
RESERVE_BYTES = 2 * 1024**3


def request_key(data: Any) -> tuple | None:
    """What a prepare, a job, a video job, or a photo batch (its first photo) loads its model
    with: the model path or bundle dir, device, precision, Neural Engine choice, tile size and
    halo. None when it names no model or the request is not one of these."""
    if isinstance(data, dict) and isinstance(data.get("jobs"), list) and data["jobs"]:
        data = data["jobs"][0]
    if not isinstance(data, dict):
        return None
    model_path = data.get("model_path")
    if not isinstance(model_path, str) or not model_path:
        model_path = data.get("bundle_dir")
    if not isinstance(model_path, str) or not model_path:
        return None
    try:
        return (
            model_path,
            str(data["device"]),
            str(data.get("precision", "auto")),
            bool(data.get("neural_engine", True)),
            int(data.get("tile_size", 256)),
            int(data.get("halo", 32)),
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
        self._thread_stop: threading.Event | None = None
        self._waiting: dict[str, Any] | None = None
        self._current: tuple | None = None
        self._closed = False
        self._status_sink: Callable[[str], None] | None = None
        self._last_status: str | None = None
        self._status_seq = 0
        # The prepare is in its Core ML step, and a photo for its model does not wait for it.
        self._compiling = False
        self._photo_skips = False

    def start(self, data: dict[str, Any]) -> None:
        """Prepare the model ``data`` names, after the one under way."""
        with self._lock:
            if self._closed:
                return
            self._waiting = dict(data)
            if self._thread is not None and self._thread.is_alive():
                return
            self._thread = threading.Thread(target=self._run, name="model-prepare", daemon=True)
            self._thread.start()

    def stop(self, *, close: bool = False) -> None:
        """Drop a prepare that has not started and stop the one under way, without waiting:
        a Stop or a shutdown, which may come while a job waits for the prepare. Once closed
        (shutdown or EOF), later ``start`` calls are refused."""
        with self._lock:
            if close:
                self._closed = True
            self._waiting = None
            if self._thread_stop is not None:
                self._thread_stop.set()

    @contextmanager
    def compile_step(self) -> Iterator[None]:
        """The prepare's Core ML step: a photo that skips it (``photo_skips_compile``) stops
        the prepare there."""
        with self._lock:
            self._compiling = True
            if self._photo_skips and self._thread_stop is not None:
                self._thread_stop.set()
        try:
            yield
        finally:
            with self._lock:
                self._compiling = False

    def photo_skips_compile(self, key: tuple | None) -> None:
        """A photo job with ``key`` comes: when the prepare for it reaches (or is in) its Core
        ML step, stop it there. The job still waits for the weights (``finish``)."""
        with self._lock:
            if key is None or self._current != key:
                return
            self._photo_skips = True
            if self._compiling and self._thread_stop is not None:
                self._thread_stop.set()

    def report_status(self, message: str) -> None:
        """Record the running prepare's latest status and forward it to any waiting job."""
        with self._lock:
            self._last_status = message or None
            self._status_seq += 1
            sink = self._status_sink
        if sink is not None:
            try:
                sink(message)
            except Exception:  # noqa: BLE001
                pass

    @contextmanager
    def wait_for(
        self,
        key: tuple | None,
        on_wait: Callable[[], None],
        on_status: Callable[[str], None],
    ) -> Iterator[None]:
        """While a job waits for its matching prepare, announce the job and forward status."""
        matched = False
        sent_fallback = False
        start_seq = 0
        with self._lock:
            thread = self._thread
            if (
                thread is not None
                and thread.is_alive()
                and key is not None
                and self._current == key
            ):
                matched = True
                self._status_sink = on_status
                last_status = self._last_status
                start_seq = self._status_seq
            else:
                last_status = None
        if matched:
            on_wait()
            if last_status:
                on_status(last_status)
            else:
                sent_fallback = True
                on_status("Preparing the selected model.")
        try:
            yield
        finally:
            if matched:
                with self._lock:
                    self._status_sink = None
                    clear = sent_fallback and self._status_seq == start_seq
                if clear:
                    on_status("")

    def finish(self, key: tuple | None = None, timeout: float | None = None) -> bool:
        """Drop a prepare that has not started and end the one under way: the job with
        ``key`` (``request_key``) lets it finish, anything else stops it. Waits at most
        ``timeout`` seconds; returns whether no prepare runs any more."""
        with self._lock:
            self._waiting = None
            thread = self._thread
            if (self._current is None or self._current != key) and self._thread_stop is not None:
                self._thread_stop.set()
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
        if data.get("install_prepare"):
            if free < RESERVE_BYTES // 2:
                return "the computer is short of memory."
            return ""
        path = str(data.get("bundle_dir") or data["model_path"])
        if os.path.isdir(path):
            # Multi-file generative/video bundles enforce their own lane 131-145 memory plans
            # inside _prepare_model; keep a basic free-RAM reserve here.
            if free < RESERVE_BYTES:
                return "the computer is short of memory."
            return ""
        try:
            size = os.path.getsize(path)
        except OSError:
            return "the model file could not be read."
        if free < size * 3 + RESERVE_BYTES:
            return "the computer is short of memory."
        return ""

    def _run(self) -> None:
        while True:
            with self._lock:
                data, self._waiting = self._waiting, None
                if data is None or self._closed:
                    self._thread = None
                    self._current = None
                    self._thread_stop = None
                    self._last_status = None
                    self._status_sink = None
                    return
                stop = threading.Event()
                self._thread_stop = stop
                self._current = request_key(data)
                self._last_status = None
                self._photo_skips = False
            reason = self._refusal(data)
            if reason:
                self._emit(LogMessage(level="info", message=f"Not preparing the model: {reason}"))
                if data.get("install_prepare") and data.get("model_id"):
                    self._emit(
                        ModelPrepareProgress(
                            model_id=str(data["model_id"]),
                            phase="skipped",
                            progress=0.0,
                            message=reason,
                            device=str(data.get("device", "")),
                            precision=str(data.get("precision", "auto")),
                            neural_engine=bool(data.get("neural_engine", True)),
                            install_prepare=True,
                        )
                    )
                continue
            started = time.monotonic()
            try:
                self._load(data, stop)
                dev = str(data.get("device", ""))
                if not stop.is_set() and dev.startswith("cuda"):
                    from localsr.core.triton_runtime import (
                        triton_kernels_opted_in,
                        warmup_triton_kernels,
                    )

                    if triton_kernels_opted_in():
                        warmup_triton_kernels(dev, stop_event=stop)
            except InterruptedError:
                pass  # stopped during a step that ends early; said below
            except Exception as error:  # noqa: BLE001 - the job reports a real failure itself
                traceback.print_exc(file=sys.stderr)
                self._emit(
                    LogMessage(level="warning", message=f"The model was not prepared: {error}")
                )
                continue
            finally:
                with self._lock:
                    self._last_status = None
            done = "Stopped preparing the model" if stop.is_set() else "Prepared the model"
            self._emit(
                LogMessage(level="info", message=f"{done} in {time.monotonic() - started:.1f} s.")
            )
