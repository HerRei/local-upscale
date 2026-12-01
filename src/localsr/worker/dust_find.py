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


class DustSearches:
    """The searches of the engine: each runs on its own thread, one at a time (a search of a big
    scan holds hundreds of megabytes), so the engine keeps answering jobs, previews and cancels
    meanwhile. A search is stopped by `cancel`, and all of them by the engine shutting down."""

    def __init__(
        self, send: Callable[[Any], None], shutdown: threading.Event | None = None
    ) -> None:
        self._send = send
        self._shutdown = shutdown or threading.Event()
        self._running = threading.Lock()
        self._cancelled: set[int] = set()
        self._state = threading.Lock()
        self.threads: list[threading.Thread] = []

    def start(self, data: dict[str, Any]) -> threading.Thread:
        thread = threading.Thread(
            target=self._run, args=(data,), name=f"dust-find-{data['request_id']}", daemon=True
        )
        self.threads = [alive for alive in self.threads if alive.is_alive()] + [thread]
        thread.start()
        return thread

    def cancel(self, job_id: str) -> bool:
        """Stop the search a `cancel_request` names; False when it names none."""
        if not job_id.startswith(JOB_PREFIX) or not job_id[len(JOB_PREFIX) :].isdigit():
            return False
        with self._state:
            self._cancelled.add(int(job_id[len(JOB_PREFIX) :]))
        return True

    def _run(self, data: dict[str, Any]) -> None:
        request_id = int(data["request_id"])

        def check_cancelled() -> None:
            if self._shutdown.is_set():
                raise InterruptedError("The engine is shutting down.")
            with self._state:
                if request_id in self._cancelled:
                    raise InterruptedError("Stopped.")

        try:
            with self._running:
                check_cancelled()
                self._send(find_marks(data, check_cancelled=check_cancelled))
        except InterruptedError:
            self._send(DustFindFailed(request_id=request_id, error_message="Stopped."))
        except Exception as error:  # noqa: BLE001 - a search never ends the worker
            traceback.print_exc(file=sys.stderr)
            self._send(DustFindFailed(request_id=request_id, error_message=str(error)))
        finally:
            with self._state:
                self._cancelled.discard(request_id)
