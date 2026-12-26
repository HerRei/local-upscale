"""The engine's answer to a `text_detect_request`: find the lines of text in one photo
(core/text_recovery.py) and return their corners, top to bottom."""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import Any

from localsr.protocol.messages import TextDetected, TextDetectFailed
from localsr.worker.dust_find import BackgroundSearches, photo_pixels

# A search is stopped with a `cancel_request` whose job id is this prefix and its request id.
JOB_PREFIX = "text:"


def find_text(
    data: dict[str, Any],
    *,
    cancel_event: threading.Event | Any = None,
    check_cancelled: Callable[[], None] = lambda: None,
) -> TextDetected:
    from localsr.core import text_recovery

    if not text_recovery.has_onnxruntime():
        raise text_recovery.TextDetectionUnavailable("Text detection requires ONNX Runtime.")
    pixels = photo_pixels(data["image_path"])
    check_cancelled()
    session = text_recovery.open_detector(text_recovery.detector_file(cancel_event=cancel_event))
    check_cancelled()
    binary, box = text_recovery.thresholds(float(data["sensitivity"]))
    boxes = text_recovery.detect_text(
        session,
        pixels,
        binary_threshold=binary,
        box_threshold=box,
        check_cancelled=check_cancelled,
    )
    boxes.sort(key=lambda item: (min(y for _, y in item.corners), min(x for x, _ in item.corners)))
    lines = [
        [round(float(coord), 2) for x, y in item.corners for coord in (x, y)] for item in boxes
    ]
    height, width = int(pixels.shape[0]), int(pixels.shape[1])
    return TextDetected(
        request_id=int(data["request_id"]),
        width=width,
        height=height,
        lines=lines,
    )


class TextSearches(BackgroundSearches):
    """The text searches of the engine: one at a time beside the main loop, so jobs, previews and
    cancels stay responsive."""

    _job_prefix = JOB_PREFIX
    _thread_prefix = "text-detect"

    def _run_search(
        self,
        data: dict[str, Any],
        *,
        cancel_event: Any,
        check_cancelled: Callable[[], None],
    ) -> TextDetected:
        return find_text(data, cancel_event=cancel_event, check_cancelled=check_cancelled)

    def _make_failed(self, request_id: int, error_message: str) -> TextDetectFailed:
        return TextDetectFailed(request_id=request_id, error_message=error_message)
