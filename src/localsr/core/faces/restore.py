"""Face recovery for one picture: find the faces, restore each aligned crop, paste the change back."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

import numpy as np

from localsr.core.live_preview import RegionReport

from .align import SIZE, AlignedFace, _footprint, align_face
from .landmarks import DetectedFace, FaceLandmarker
from .paste import PasteOptions, paste_change

# A face whose eyes are closer than this many pixels is left alone: the crop would be a
# 5 to 10 times enlargement of a few pixels, and a model can only invent what it shows.
MIN_EYE_DISTANCE = 20.0
# The detector looks for faces on a copy of the picture no larger than this on its long side;
# the five points are then measured on the full picture.
DETECT_LONG_SIDE = 1600
MAX_FACES = 24
BATCH = 4

# One call of the face model on N aligned crops, (N, 512, 512, 3) float32 0..1 in and out.
RestoreCrops = Callable[[np.ndarray], np.ndarray]


@dataclass(frozen=True)
class FaceSettings:
    strength: float = 1.0
    min_eye_distance: float = MIN_EYE_DISTANCE
    max_faces: int = MAX_FACES
    detect_long_side: int = DETECT_LONG_SIDE
    batch: int = BATCH
    paste: PasteOptions = field(default_factory=PasteOptions)


@dataclass
class FaceReport:
    found: int = 0
    restored: int = 0
    too_small: int = 0
    beyond_limit: int = 0
    # Eye distances (photo pixels) of the faces that were restored, largest first.
    eye_distances: list[float] = field(default_factory=list)

    def note(self) -> str:
        """The one line a finished job says about its faces."""
        if self.found == 0:
            return "No faces were found."
        parts = [f"Restored {self.restored} of {self.found} faces"]
        if self.too_small:
            parts.append(f"{self.too_small} too small")
        if self.beyond_limit:
            parts.append(f"{self.beyond_limit} beyond the {MAX_FACES} face limit")
        return ", ".join(parts) + "."


def find_faces(
    landmarker: FaceLandmarker, photo: np.ndarray, settings: FaceSettings
) -> list[DetectedFace]:
    """The faces of a float32 RGB photo (0..1), largest first, with their five points measured at
    the photo's own resolution."""
    import cv2

    height, width = photo.shape[:2]
    factor = min(1.0, settings.detect_long_side / max(height, width))
    small = (
        cv2.resize(
            photo,
            (max(1, round(width * factor)), max(1, round(height * factor))),
            interpolation=cv2.INTER_AREA,
        )
        if factor < 1.0
        else photo
    )
    found = landmarker.candidates(small, min_face=settings.min_eye_distance * 2.0 * factor)
    if factor < 1.0:
        found = [
            ((x / factor, y / factor, w / factor, h / factor), keypoints / factor, score)
            for (x, y, w, h), keypoints, score in found
        ]
    faces = landmarker.measure(photo, found)
    return sorted(faces, key=lambda face: -face.eye_distance)


def restore_faces(
    photo: np.ndarray,
    faces: list[DetectedFace],
    restore: RestoreCrops,
    settings: FaceSettings | None = None,
    *,
    check_cancelled: Callable[[], None] | None = None,
    progress: Callable[[int, int], None] | None = None,
    on_region: RegionReport | None = None,
) -> tuple[np.ndarray, FaceReport]:
    """``photo`` (float32 RGB, 0..1) with the model's change added at each face.

    The result is a new array; the faces are taken largest first and the smallest are left alone
    (``min_eye_distance``, ``max_faces``).

    ``on_region`` shows each face: "started" with the box its paste covers (left, top, right,
    bottom) when the model begins on its block of faces (for the block's first face), and
    "completed" with a function that returns that box of the picture (height x width x 3, float
    0..1) once the face is pasted back. The result does not depend on it.
    """
    settings = settings or FaceSettings()
    report = FaceReport(found=len(faces))
    chosen: list[DetectedFace] = []
    for face in sorted(faces, key=lambda item: -item.eye_distance):
        if face.eye_distance < settings.min_eye_distance:
            report.too_small += 1
        elif len(chosen) >= settings.max_faces:
            report.beyond_limit += 1
        else:
            chosen.append(face)
    out = photo.astype(np.float32, copy=True)
    if not chosen or settings.strength <= 0.0:
        return out, report
    aligned: list[tuple[DetectedFace, AlignedFace]] = []
    for face in chosen:
        crop = align_face(photo, face.five)
        if crop is None:
            report.too_small += 1
        else:
            aligned.append((face, crop))
    taken: list = []
    done = 0
    height, width = photo.shape[:2]
    for start in range(0, len(aligned), max(1, settings.batch)):
        if check_cancelled is not None:
            check_cancelled()
        block = aligned[start : start + max(1, settings.batch)]
        if on_region is not None:
            box = _footprint(block[0][1].matrix, SIZE, width, height)
            on_region("started", box, None, done, len(aligned))
        restored = np.clip(restore(np.stack([crop.crop for _, crop in block])), 0.0, 1.0)
        if restored.shape != (len(block), SIZE, SIZE, 3):
            raise ValueError(
                f"The face model returned {restored.shape}, not {(len(block), SIZE, SIZE, 3)}."
            )
        for (face, crop), result in zip(block, restored, strict=True):
            paste_change(
                out, crop, result, strength=settings.strength, options=settings.paste, taken=taken
            )
            report.restored += 1
            report.eye_distances.append(face.eye_distance)
            done += 1
            if on_region is not None:
                left, top, right, bottom = _footprint(crop.matrix, SIZE, width, height)
                on_region(
                    "completed",
                    (left, top, right, bottom),
                    lambda y0=top, y1=bottom, x0=left, x1=right: np.clip(
                        out[y0:y1, x0:x1], 0.0, 1.0
                    ),
                    done,
                    len(aligned),
                )
            if progress is not None:
                progress(done, len(aligned))
    np.clip(out, 0.0, 1.0, out=out)
    return out, report
