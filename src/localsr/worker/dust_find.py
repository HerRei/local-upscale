"""The engine's answer to a `dust_find_request`: look for the dust and scratches of one photo
(core/dust_detect.py) and write them as a packed mask the host reads (core/dust_detect.py,
``write_found``)."""

from __future__ import annotations

import sys
import threading
import time
import traceback
from collections.abc import Callable
from typing import Any

import numpy as np

from localsr.core import dust_detect
from localsr.protocol.messages import DustFindFailed, DustFound

# A search is stopped with a `cancel_request` whose job id is this prefix and its request id.
JOB_PREFIX = "dust:"


def photo_pixels(path: str) -> np.ndarray:
    """The photo as a job decodes it, as 8-bit RGB (height x width x 3)."""
    from localsr.core.image_io import ImageManager

    tensor = ImageManager().load(path)["tensor"]
    planes = tensor.detach().cpu().clamp(0, 1).mul(255).round().byte().numpy()
    if planes.shape[0] == 1:
        planes = np.repeat(planes, 3, axis=0)
    return np.ascontiguousarray(planes[:3].transpose(1, 2, 0))


def find_marks(
    data: dict[str, Any], *, check_cancelled: Callable[[], None] = lambda: None
) -> DustFound:
    started = time.monotonic()
    pixels = photo_pixels(data["image_path"])
    check_cancelled()
    detection = dust_detect.detect_marks(
        pixels, float(data["sensitivity"]), check_cancelled=check_cancelled
    )
    height, width = detection.mask.shape
    dust_detect.write_found(data["output_path"], detection.mask)
    marks = [
        [mark.left, mark.top, mark.right, mark.bottom, mark.kind, mark.area]
        for mark in detection.marks
    ]
    return DustFound(
        request_id=int(data["request_id"]),
        count=detection.count,
        width=width,
        height=height,
        marks=marks,
        seconds=round(time.monotonic() - started, 2),
        marks_per_megapixel=round(detection.marks_per_megapixel, 1),
        many=detection.many,
    )


class _CombinedEvent:
    """Stop signal that fires when either a request is cancelled or the engine shuts down."""

    def __init__(self, first: threading.Event, second: threading.Event) -> None:
        self._first = first
        self._second = second

    def is_set(self) -> bool:
        return self._first.is_set() or self._second.is_set()


class BackgroundSearches:
    """One-at-a-time background searches on a worker thread, so the engine keeps answering jobs,
    previews and cancels meanwhile. A search is stopped by `cancel`, and all of them by the
    engine shutting down."""

    _job_prefix: str = ""
    _thread_prefix: str = "search"

    def __init__(
        self, send: Callable[[Any], None], shutdown: threading.Event | None = None
    ) -> None:
        self._send = send
        self._shutdown = shutdown or threading.Event()
        self._running = threading.Lock()
        self._cancelled: set[int] = set()
        self._cancel_events: dict[int, threading.Event] = {}
        self._state = threading.Lock()
        self.threads: list[threading.Thread] = []

    def start(self, data: dict[str, Any]) -> threading.Thread:
        request_id = int(data["request_id"])
        with self._state:
            event = self._cancel_events.setdefault(request_id, threading.Event())
            if request_id in self._cancelled:
                event.set()
        thread = threading.Thread(
            target=self._run,
            args=(data,),
            name=f"{self._thread_prefix}-{request_id}",
            daemon=True,
        )
        self.threads = [alive for alive in self.threads if alive.is_alive()] + [thread]
        thread.start()
        return thread

    def cancel(self, job_id: str) -> bool:
        """Stop the search a `cancel_request` names; False when it names none."""
        if not job_id.startswith(self._job_prefix) or not job_id[len(self._job_prefix) :].isdigit():
            return False
        request_id = int(job_id[len(self._job_prefix) :])
        with self._state:
            self._cancelled.add(request_id)
            if request_id in self._cancel_events:
                self._cancel_events[request_id].set()
        return True

    def _run_search(
        self,
        data: dict[str, Any],
        *,
        cancel_event: Any,
        check_cancelled: Callable[[], None],
    ) -> Any:
        raise NotImplementedError

    def _make_failed(self, request_id: int, error_message: str) -> Any:
        raise NotImplementedError

    def _run(self, data: dict[str, Any]) -> None:
        request_id = int(data["request_id"])
        with self._state:
            cancel_event = self._cancel_events.setdefault(request_id, threading.Event())
        stop_event = _CombinedEvent(cancel_event, self._shutdown)

        def check_cancelled() -> None:
            if self._shutdown.is_set():
                raise InterruptedError("The engine is shutting down.")
            with self._state:
                if request_id in self._cancelled:
                    raise InterruptedError("Stopped.")

        try:
            with self._running:
                check_cancelled()
                self._send(
                    self._run_search(data, cancel_event=stop_event, check_cancelled=check_cancelled)
                )
        except InterruptedError:
            self._send(self._make_failed(request_id, "Stopped."))
        except Exception as error:  # noqa: BLE001 - a search never ends the worker
            traceback.print_exc(file=sys.stderr)
            self._send(self._make_failed(request_id, str(error)))
        finally:
            with self._state:
                self._cancelled.discard(request_id)
                self._cancel_events.pop(request_id, None)


class DustSearches(BackgroundSearches):
    """The dust searches of the engine: one at a time (a search of a big scan holds hundreds of
    megabytes)."""

    _job_prefix = JOB_PREFIX
    _thread_prefix = "dust-find"

    def _run_search(
        self,
        data: dict[str, Any],
        *,
        cancel_event: Any,
        check_cancelled: Callable[[], None],
    ) -> DustFound:
        return find_marks(data, check_cancelled=check_cancelled)

    def _make_failed(self, request_id: int, error_message: str) -> DustFindFailed:
        return DustFindFailed(request_id=request_id, error_message=error_message)
