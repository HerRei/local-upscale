"""The engine's answer to a `dust_find_request`: look for the dust and scratches of one photo
(core/dust_detect.py) and write them as a packed mask the host reads (core/dust_detect.py,
``write_found``)."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

import numpy as np

from localsr.core import dust_detect
from localsr.protocol.messages import DustFound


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
    )
