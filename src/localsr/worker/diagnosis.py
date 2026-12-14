"""The photo check of Suggestions (docs/design/autopilot.md, section 8): a side service of the
engine, like the Compare crops (`compare_regions.RegionService`).

It runs on its own thread and on the CPU only, so a check never waits behind a job and never
competes for the GPU. It holds one pending request: a newer one replaces it, and the replaced one
is answered `diagnosis_cancelled`. A check that is already running finishes and is answered.
Every request ends in exactly one of `diagnosis`, `diagnosis_failed` and `diagnosis_cancelled`.

The check itself is `localsr.core.diagnosis.check_photo`, imported on first use. This module
owns what the protocol promises around it: the file's identity as it was opened, the model's
SHA-256 against the catalog before anything loads it, and an answer without the photo's name in
any error text or log line.
"""

from __future__ import annotations

import contextlib
import importlib
import os
import sys
import threading
import time
from collections.abc import Callable, Iterator
from typing import Any

from localsr.protocol.messages import Diagnosis, DiagnosisCancelled, DiagnosisFailed

# The engine feature that answers `diagnose_request`.
FEATURE = "diagnosis"
# The module that reads the photo and finds its defects.
CHECK_MODULE = "localsr.core.diagnosis"
# The keys of the check's answer the message takes; the service adds the rest.
CHECK_KEYS = ("schema", "preprocessing", "calibration", "defects", "regions")

COULD_NOT_CHECK = "Could not check this photo."
UNREADABLE = "LocalSR could not read this photo."
CHANGED = "The photo changed while it was checked. Check it again."
NO_CHECK = "This engine cannot check photos. Update LocalSR."
NO_VIDEO = "Video frames are not checked yet."


def feature_available() -> bool:
    """Whether this engine can check photos: the check's module imports."""
    try:
        module = importlib.import_module(CHECK_MODULE)
    except Exception:  # noqa: BLE001 - any failure to import means no check
        return False
    return callable(getattr(module, "check_photo", None))


def file_identity(path: str) -> dict[str, int]:
    """What the host compares an answer against: size, modification time in nanoseconds since
    1970, inode and device, as one `stat` reports them."""
    stat = os.stat(path)
    return {
        "size": stat.st_size,
        "modified": stat.st_mtime_ns,
        "inode": stat.st_ino,
        "device": stat.st_dev,
    }


class _Refused(Exception):
    def __init__(self, reason: str, message: str):
        super().__init__(message)
        self.reason = reason
        self.message = message


class StopSignal(threading.Event):
    """Set when the engine shuts down. The check may poll it as an event or call it."""

    def __call__(self) -> bool:
        return self.is_set()


@contextlib.contextmanager
def _thread_priority(low: bool) -> Iterator[None]:
    """Run this thread at low priority while a job uses the GPU, and at its own priority again
    afterwards where the system allows it (macOS and Windows; Linux keeps a raised nice value,
    which only a privileged process may lower again)."""
    if not low:
        yield
        return
    restore: Callable[[], None] | None = None
    try:
        restore = _lower_thread_priority()
    except Exception:  # noqa: BLE001 - priority is a courtesy, never a reason to fail
        restore = None
    try:
        yield
    finally:
        if restore is not None:
            with contextlib.suppress(Exception):
                restore()


def _lower_thread_priority() -> Callable[[], None] | None:
    if sys.platform == "darwin":
        import ctypes

        system = ctypes.CDLL("/usr/lib/libSystem.dylib")
        system.qos_class_self.restype = ctypes.c_uint
        system.pthread_set_qos_class_self_np.argtypes = [ctypes.c_uint, ctypes.c_int]
        qos_utility = 0x11
        previous = system.qos_class_self()
        system.pthread_set_qos_class_self_np(qos_utility, 0)
        return lambda: system.pthread_set_qos_class_self_np(previous, 0)
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        kernel = ctypes.windll.kernel32  # type: ignore[attr-defined]
        kernel.GetCurrentThread.argtypes = []
        kernel.GetCurrentThread.restype = wintypes.HANDLE
        kernel.GetThreadPriority.argtypes = [wintypes.HANDLE]
        kernel.GetThreadPriority.restype = ctypes.c_int
        kernel.SetThreadPriority.argtypes = [wintypes.HANDLE, ctypes.c_int]
        kernel.SetThreadPriority.restype = wintypes.BOOL
        thread = kernel.GetCurrentThread()
        previous = kernel.GetThreadPriority(thread)
        below_normal = -1
        kernel.SetThreadPriority(thread, below_normal)
        return lambda: kernel.SetThreadPriority(thread, previous)
    native = threading.get_native_id()
    previous = os.getpriority(os.PRIO_PROCESS, native)
    os.setpriority(os.PRIO_PROCESS, native, max(previous, 10))
    return None


def _load_check() -> tuple[Callable[..., dict[str, Any]], type[BaseException] | None]:
    module = importlib.import_module(CHECK_MODULE)
    return module.check_photo, getattr(module, "DiagnosisUnsupported", None)


def _verified_model(data: dict[str, Any]) -> tuple[str | None, str | None]:
    """The model file and its SHA-256 after checking both against the catalog; (None, None) for
    the rules, which load no file."""
    model_id = data.get("model_id")
    if model_id is None:
        return None, None
    from localsr.core.model_catalog import (
        CATALOG_BY_ID,
        PENDING_DIAGNOSIS_MODEL,
        ModelPurpose,
        coming_soon_error_message,
        coming_soon_model,
        verify_file_checksum,
    )

    if upcoming := coming_soon_model(str(model_id)):
        raise _Refused("model", coming_soon_error_message(upcoming))

    model = CATALOG_BY_ID.get(model_id)
    if model is None and model_id == PENDING_DIAGNOSIS_MODEL.model_id:
        model = PENDING_DIAGNOSIS_MODEL
    if model is None or ModelPurpose.DIAGNOSIS not in model.purposes:
        raise _Refused("model", "This engine does not know the check's model. Update LocalSR.")
    if not verify_file_checksum(data["model_path"], model.sha256, expected_size=model.size_bytes):
        raise _Refused("model", f"{model.name} failed its integrity check. Download it again.")
    return data["model_path"], model.sha256


class DiagnosisService:
    """One photo check at a time on its own thread; see the module's description."""

    def __init__(self, emit, load_check=_load_check):
        self.emit = emit
        self.load_check = load_check
        self.condition = threading.Condition()
        self.pending: dict[str, Any] | None = None
        self.stop = StopSignal()
        self.closed = False
        # Started by the first request: a worker that never checks keeps no thread.
        self.thread: threading.Thread | None = None

    def submit(self, data: dict[str, Any]) -> None:
        """Hold `data` (a valid request) as the next check, answering the one it replaces."""
        with self.condition:
            if self.closed:
                self.emit(DiagnosisCancelled(data["request_id"], data["generation"]))
                return
            if self.pending is not None:
                replaced = self.pending
                self.emit(DiagnosisCancelled(replaced["request_id"], replaced["generation"]))
            self.pending = dict(data)
            if self.thread is None:
                self.thread = threading.Thread(target=self._run, name="diagnosis", daemon=True)
                self.thread.start()
            self.condition.notify()

    def close(self) -> None:
        """Answer the waiting request as cancelled, ask a running check to stop, and wait a
        moment for the thread."""
        with self.condition:
            self.closed = True
            self.stop.set()
            if self.pending is not None:
                waiting = self.pending
                self.pending = None
                self.emit(DiagnosisCancelled(waiting["request_id"], waiting["generation"]))
            self.condition.notify()
        if self.thread is not None:
            self.thread.join(timeout=2)

    def _run(self) -> None:
        while True:
            with self.condition:
                self.condition.wait_for(lambda: self.closed or self.pending is not None)
                if self.pending is None:
                    return
                data = self.pending
                self.pending = None
            answer = self._answer(data)
            with self.condition:
                self.emit(answer)

    def _answer(self, data: dict[str, Any]):
        request_id = data["request_id"]
        generation = data["generation"]
        path = data["media_path"]

        def failed(reason: str, message: str) -> DiagnosisFailed:
            return DiagnosisFailed(request_id, generation, path, reason, message)

        started = time.monotonic()
        try:
            if data.get("frame_index", -1) != -1:
                raise _Refused("unsupported", NO_VIDEO)
            try:
                check, unsupported = self.load_check()
            except Exception:  # noqa: BLE001 - an engine without the check answers it plainly
                raise _Refused("unavailable", NO_CHECK) from None
            model_path, model_sha256 = _verified_model(data)
            try:
                before = file_identity(path)
            except OSError:
                raise _Refused("unreadable", UNREADABLE) from None
            with _thread_priority(bool(data.get("low_priority", False))):
                try:
                    found = check(
                        path,
                        max_crops=data.get("max_crops", 9),
                        threads=data.get("threads", 2),
                        model_path=model_path,
                        model_sha256=model_sha256,
                        cancel=self.stop,
                    )
                except InterruptedError:
                    return DiagnosisCancelled(request_id, generation)
                except Exception as error:  # noqa: BLE001 - every failure gets its one answer
                    if unsupported is not None and isinstance(error, unsupported):
                        raise _Refused(
                            str(getattr(error, "reason", "unsupported")),
                            str(getattr(error, "message", "")) or COULD_NOT_CHECK,
                        ) from None
                    if isinstance(error, OSError):
                        raise _Refused("unreadable", UNREADABLE) from None
                    # The type only: a message or traceback could name the photo.
                    print(f"The photo check failed: {type(error).__name__}", file=sys.stderr)
                    raise _Refused("error", COULD_NOT_CHECK) from None
            try:
                after = file_identity(path)
            except OSError:
                raise _Refused("changed", CHANGED) from None
            if after != before:
                raise _Refused("changed", CHANGED)
            if not isinstance(found, dict) or any(key not in found for key in CHECK_KEYS):
                print("The photo check answered without its findings.", file=sys.stderr)
                raise _Refused("error", COULD_NOT_CHECK)
            return Diagnosis(
                request_id=request_id,
                generation=generation,
                media_path=path,
                file_identity=before,
                schema=found["schema"],
                preprocessing=found["preprocessing"],
                model_id=(
                    (found["model_id"] or "")
                    if "model_id" in found
                    else (data.get("model_id") or "")
                ),
                calibration=found["calibration"],
                defects=found["defects"],
                regions=found["regions"],
                elapsed_seconds=round(time.monotonic() - started, 4),
            )
        except _Refused as refusal:
            return failed(refusal.reason, refusal.message)
