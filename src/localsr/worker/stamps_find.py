"""The engine's answer to a `find_stamps_request` (Contract C13, feature `remove_find`):
find date stamps and text lines on one photo using `core/text_recovery.py` and classify them."""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import Any

from localsr.protocol.messages import FindStampsFailed, StampsFound
from localsr.worker.dust_find import BackgroundSearches, photo_pixels

# A search is stopped with a `cancel_request` whose job id is this prefix and its request id.
JOB_PREFIX = "stamps:"
DEFAULT_SENSITIVITY = 0.5


def find_stamps(
    data: dict[str, Any],
    *,
    cancel_event: threading.Event | Any = None,
    check_cancelled: Callable[[], None] = lambda: None,
) -> StampsFound:
    from localsr.core import stamps, text_recovery

    if not text_recovery.has_onnxruntime():
        raise text_recovery.TextDetectionUnavailable("Text detection requires ONNX Runtime.")
    pixels = photo_pixels(data["image_path"])
    check_cancelled()
    session = text_recovery.open_detector(text_recovery.detector_file(cancel_event=cancel_event))
    check_cancelled()
    sensitivity = float(data.get("sensitivity", DEFAULT_SENSITIVITY))
    binary, box = text_recovery.thresholds(sensitivity)
    boxes = text_recovery.detect_text(
        session,
        pixels,
        binary_threshold=binary,
        box_threshold=box,
        check_cancelled=check_cancelled,
    )
    check_cancelled()
    kinds = [str(kind) for kind in data["kinds"]]
    regions = [
        region.as_dict() for region in stamps.classify_stamp_regions(boxes, pixels, kinds=kinds)
    ]
    height, width = int(pixels.shape[0]), int(pixels.shape[1])
    return StampsFound(
        request_id=int(data["request_id"]),
        width=width,
        height=height,
        regions=regions,
    )


class StampSearches(BackgroundSearches):
    """Stamp and text searches of the engine: one at a time beside the main loop."""

    _job_prefix = JOB_PREFIX
    _thread_prefix = "stamps-find"

    def _run_search(
        self,
        data: dict[str, Any],
        *,
        cancel_event: Any,
        check_cancelled: Callable[[], None],
    ) -> StampsFound:
        return find_stamps(data, cancel_event=cancel_event, check_cancelled=check_cancelled)

    def _make_failed(self, request_id: int, error_message: str) -> FindStampsFailed:
        return FindStampsFailed(request_id=request_id, error_message=error_message)
