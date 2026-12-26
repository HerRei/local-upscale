"""Face recovery for one picture: find the faces, restore each aligned crop, paste the change back."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

import numpy as np

from localsr.core.live_preview import RegionReport

from .align import (
    SIZE,
    AlignedFace,
    _footprint,
    align_face,
    source_eye_distance,
    source_landmarks,
)
from .landmarks import DetectedFace, FaceLandmarker
from .paste import PasteOptions, paste_change

# A face whose eyes are closer than this many pixels is left alone: the crop would be a
# 5 to 10 times enlargement of a few pixels, and a model can only invent what it shows.
MIN_EYE_DISTANCE = 20.0
# Lowest source-pixel eye distance validated for the <48 px original-pixel face model.
MIN_SOURCE_EYE_DISTANCE = 16.0
# Source-pixel eye distance below which an original-pixel face model beats running after the upscaler.
SMALL_EYE_DISTANCE = 48.0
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
    min_source_eye_distance: float = 0.0
    small_eye_distance: float = SMALL_EYE_DISTANCE
    max_faces: int = MAX_FACES
    detect_long_side: int = DETECT_LONG_SIDE
    batch: int = BATCH
    paste: PasteOptions = field(default_factory=PasteOptions)


@dataclass
class FaceReport:
    found: int = 0
    restored: int = 0
    small_restored: int = 0
    too_small: int = 0
    beyond_limit: int = 0
    # Eye distances (photo pixels) of the faces that were restored, largest first.
    eye_distances: list[float] = field(default_factory=list)
    # Eye distances in source-photo pixels of the faces that were restored, largest first.
    source_eye_distances: list[float] = field(default_factory=list)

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


def _blocks_by_runner(
    items: list[tuple[DetectedFace, float, bool, np.ndarray, AlignedFace]],
    batch: int,
    same_runner: bool,
) -> list[list[tuple[DetectedFace, float, bool, np.ndarray, AlignedFace]]]:
    """Contiguous runs of up to ``batch`` faces that share the same model runner."""
    limit = max(1, batch)
    blocks: list[list[tuple[DetectedFace, float, bool, np.ndarray, AlignedFace]]] = []
    for item in items:
        if blocks and len(blocks[-1]) < limit and (same_runner or blocks[-1][0][2] == item[2]):
            blocks[-1].append(item)
        else:
            blocks.append([item])
    return blocks


def restore_faces(
    photo: np.ndarray,
    faces: list[DetectedFace],
    restore: RestoreCrops,
    settings: FaceSettings | None = None,
    *,
    source_photo: np.ndarray | None = None,
    small_restore: RestoreCrops | None = None,
    check_cancelled: Callable[[], None] | None = None,
    progress: Callable[[int, int], None] | None = None,
    on_region: RegionReport | None = None,
) -> tuple[np.ndarray, FaceReport]:
    """``photo`` (float32 RGB, 0..1) with the model's change added at each face.

    The result is a new array; the faces are taken largest first and the smallest are left alone
    (``min_eye_distance``, ``min_source_eye_distance``, ``max_faces``). When ``small_restore`` is
    supplied, faces with source eye distance below ``small_eye_distance`` are aligned from
    ``source_photo`` (or ``photo`` when none is given), restored by ``small_restore``, and pasted
    onto ``photo`` against ``photo``'s own aligned crop so only the model's high-frequency change
    replaces the upscaler's face detail.

    ``on_region`` shows each face: "started" with the box its paste covers (left, top, right,
    bottom) when the model begins on its block of faces (for the block's first face), and
    "completed" with a function that returns that box of the picture (height x width x 3, float
    0..1) once the face is pasted back. The result does not depend on it.
    """
    settings = settings or FaceSettings()
    report = FaceReport(found=len(faces))
    height, width = photo.shape[:2]
    photo_shape = (height, width)
    src = source_photo if source_photo is not None else photo
    source_shape = src.shape[:2]
    chosen: list[tuple[DetectedFace, float]] = []
    for face in sorted(faces, key=lambda item: -item.eye_distance):
        src_iod = source_eye_distance(face.five, photo_shape, source_shape)
        if face.eye_distance < settings.min_eye_distance or (
            settings.min_source_eye_distance > 0.0 and src_iod < settings.min_source_eye_distance
        ):
            report.too_small += 1
        elif len(chosen) >= settings.max_faces:
            report.beyond_limit += 1
        else:
            chosen.append((face, src_iod))
    out = photo.astype(np.float32, copy=True)
    if not chosen or settings.strength <= 0.0:
        return out, report
    paired_source = src is not photo and source_shape != photo_shape
    aligned: list[tuple[DetectedFace, float, bool, np.ndarray, AlignedFace]] = []
    for face, src_iod in chosen:
        use_small = small_restore is not None and src_iod < settings.small_eye_distance
        if not use_small:
            target_crop = align_face(photo, face.five)
            if target_crop is None:
                report.too_small += 1
            else:
                aligned.append((face, src_iod, False, target_crop.crop, target_crop))
        else:
            target_crop = align_face(photo, face.five, centred_shrink=paired_source)
            source_crop = (
                align_face(
                    src,
                    source_landmarks(face.five, photo_shape, source_shape),
                    centred_shrink=True,
                )
                if paired_source
                else target_crop
            )
            if target_crop is None or source_crop is None:
                report.too_small += 1
            else:
                aligned.append((face, src_iod, True, source_crop.crop, target_crop))
    taken: list = []
    done = 0
    blocks = _blocks_by_runner(aligned, settings.batch, small_restore is restore)
    for block in blocks:
        if check_cancelled is not None:
            check_cancelled()
        if on_region is not None:
            box = _footprint(block[0][4].matrix, SIZE, width, height)
            on_region("started", box, None, done, len(aligned))
        runner = small_restore if block[0][2] and small_restore is not None else restore
        restored = np.clip(
            runner(np.stack([input_crop for _, _, _, input_crop, _ in block])), 0.0, 1.0
        )
        if restored.shape != (len(block), SIZE, SIZE, 3):
            raise ValueError(
                f"The face model returned {restored.shape}, not {(len(block), SIZE, SIZE, 3)}."
            )
        for (face, src_iod, is_small, _input_crop, crop), result in zip(
            block, restored, strict=True
        ):
            paste_change(
                out, crop, result, strength=settings.strength, options=settings.paste, taken=taken
            )
            report.restored += 1
            if is_small:
                report.small_restored += 1
            report.eye_distances.append(face.eye_distance)
            report.source_eye_distances.append(src_iod)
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
