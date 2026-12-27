"""Bounded CPU face detection for Faces and the legacy face-aware path.

The detector and the five-point landmarks are the Apache-2.0 networks of Google's Face Landmarker
bundle (``core/faces/landmarks.py``), read by the OpenCV the engine already ships. The bundle is
downloaded on first use through LocalSR's normal size/SHA-256 verification path; no MediaPipe
wheel (and none of its plotting, audio and GUI dependencies) is installed. The detector stays on
the CPU, so it does not contend with the inference device. For video, the caller caches masks
across neighboring frames.
"""

from __future__ import annotations

import importlib
import threading
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from .model_catalog import (
    FACE_DETECTOR_MODEL,
    ModelDownloadCancelled,
    ModelDownloadError,
    ModelStore,
    download_model,
)

_download_lock = threading.Lock()
# The detector is a small file; a job does not wait the download's usual half hour for it.
DOWNLOAD_SECONDS = 120.0


class FaceDetectionUnavailable(RuntimeError):
    """Raised when a requested face-aware job cannot initialize its detector."""


@dataclass(frozen=True)
class FaceBox:
    """A single detected face bounding box in source-frame pixel coordinates."""

    x: int
    y: int
    w: int
    h: int
    confidence: float


@dataclass(frozen=True)
class FaceMask:
    """Per-pixel face mask plus the boxes that produced it.

    mask is a (H, W) boolean array where True means the pixel is inside
    at least one face bounding box. boxes is the list of detected faces.
    """

    mask: np.ndarray  # (H, W) bool
    boxes: tuple[FaceBox, ...]

    @property
    def has_faces(self) -> bool:
        return len(self.boxes) > 0


def _empty_mask(height: int, width: int) -> FaceMask:
    return FaceMask(mask=np.zeros((height, width), dtype=bool), boxes=())


def _import_cv2():
    return importlib.import_module("cv2")


def _detector_model_path(
    *,
    store: ModelStore | None,
    cancel_event: threading.Event | None,
    allow_download: bool,
) -> Path:
    model_store = store or ModelStore()
    path = model_store.path_for(FACE_DETECTOR_MODEL)
    if model_store.is_installed(FACE_DETECTOR_MODEL):
        return path
    if not allow_download:
        raise FaceDetectionUnavailable(
            "The verified face detector is not installed. Run the face-aware job once "
            "while online to install it."
        )
    with _download_lock:
        if not model_store.is_installed(FACE_DETECTOR_MODEL):
            try:
                download_model(
                    FACE_DETECTOR_MODEL,
                    path,
                    cancel_event=cancel_event,
                    max_seconds=DOWNLOAD_SECONDS,
                )
            except (ModelDownloadCancelled, InterruptedError) as error:
                raise InterruptedError("Job cancelled during face detector download.") from error
            except Exception as error:  # noqa: BLE001 - preserve actionable download cause
                raise FaceDetectionUnavailable(
                    f"Could not install the verified face detector: {error}"
                ) from error
    if not model_store.is_installed(FACE_DETECTOR_MODEL):
        raise FaceDetectionUnavailable("The face detector was downloaded but failed verification.")
    return path


def small_face_model_path(
    *,
    store: ModelStore | None = None,
    cancel_event: threading.Event | None = None,
    allow_download: bool = True,
) -> Path | None:
    """Installed path of the <48 px companion face model, or None while it is disabled."""
    from . import model_catalog

    small_model = model_catalog.SMALL_FACE_MODEL
    if small_model is None:
        return None
    model_store = store or ModelStore()
    path = model_store.path_for(small_model)
    if model_store.is_installed(small_model):
        return path
    if not allow_download:
        raise FaceDetectionUnavailable(
            "The verified small-face model is not installed. Run the job once while online "
            "to install it."
        )
    with _download_lock:
        if not model_store.is_installed(small_model):
            try:
                download_model(
                    small_model,
                    path,
                    cancel_event=cancel_event,
                )
            except (ModelDownloadCancelled, InterruptedError) as error:
                raise InterruptedError("Job cancelled during small-face model download.") from error
            except (ModelDownloadError, OSError) as error:
                raise FaceDetectionUnavailable(
                    f"Could not install the verified small-face model: {error}"
                ) from error
    if not model_store.is_installed(small_model):
        raise FaceDetectionUnavailable(
            "The small-face model was downloaded but failed verification."
        )
    return path


_landmarkers = threading.local()


def landmarker_for(path: Path):
    """The detector of one bundle file, kept per thread (OpenCV networks are not shared)."""
    from .faces.landmarks import FaceLandmarker

    stat = path.stat()
    key = (str(path.resolve()), stat.st_size, stat.st_mtime_ns)
    if getattr(_landmarkers, "key", None) != key or getattr(_landmarkers, "instance", None) is None:
        _landmarkers.instance = FaceLandmarker(path)
        _landmarkers.key = key
    return _landmarkers.instance


def detect_faces(
    rgb: np.ndarray,
    min_confidence: float = 0.5,
    *,
    store: ModelStore | None = None,
    cancel_event: threading.Event | None = None,
    allow_download: bool = True,
) -> FaceMask:
    """Find the faces of one 8-bit RGB frame as boxes.

    A missing optional OpenCV runtime means the capability is unavailable and returns an empty
    mask, matching feature negotiation. Once the runtime is present, model download or
    initialization failures are surfaced instead of silently claiming that an image contains no
    faces.
    """
    h, w = rgb.shape[:2]
    try:
        _import_cv2()
    except ImportError:
        return _empty_mask(h, w)
    if rgb.ndim != 3 or rgb.shape[2] < 3 or h <= 0 or w <= 0:
        raise ValueError("Face detection requires a non-empty H×W×3 RGB image.")
    if not 0.0 <= min_confidence <= 1.0:
        raise ValueError("Face detection confidence must be between 0 and 1.")

    path = _detector_model_path(
        store=store,
        cancel_event=cancel_event,
        allow_download=allow_download,
    )
    from .faces.landmarks import FaceLandmarksUnavailable

    try:
        found = landmarker_for(path).candidates(
            np.ascontiguousarray(rgb[:, :, :3], dtype=np.uint8),
            min_face=max(24.0, 0.04 * max(h, w)),
            threshold=max(0.05, float(min_confidence)),
        )
    except (FaceLandmarksUnavailable, OSError) as error:
        raise FaceDetectionUnavailable(f"Face detection failed: {error}") from error

    boxes: list[FaceBox] = []
    mask = np.zeros((h, w), dtype=bool)
    for (fx, fy, fw, fh), _keypoints, score in found:
        x = max(0, int(round(fx)))
        y = max(0, int(round(fy)))
        bw = min(w - x, int(round(fw)))
        bh = min(h - y, int(round(fh)))
        if bw <= 0 or bh <= 0 or score < min_confidence:
            continue
        boxes.append(FaceBox(x=x, y=y, w=bw, h=bh, confidence=float(score)))
        mask[y : y + bh, x : x + bw] = True
    return FaceMask(mask=mask, boxes=tuple(boxes))


def face_mask_for_tile_core(
    face_mask: np.ndarray, tile_core_x: int, tile_core_y: int, tile_core_w: int, tile_core_h: int
) -> np.ndarray:
    """Return the face-mask region corresponding to a tile's core, as float32.

    Values are 0.0 (non-face) or 1.0 (face). The caller blends boundary
    tiles using this as the alpha.
    """
    return face_mask[
        tile_core_y : tile_core_y + tile_core_h, tile_core_x : tile_core_x + tile_core_w
    ].astype(np.float32)


def smooth_alpha(alpha: np.ndarray, kernel_size: int = 5) -> np.ndarray:
    """Light box-filter on the alpha mask for smoother boundary transitions.

    Uses a simple separable box filter implemented with numpy so no
    OpenCV dependency is needed.
    """
    if kernel_size <= 1:
        return alpha
    k = kernel_size
    # Pad with edge values to avoid shrinking the output.
    padded = np.pad(alpha, k // 2, mode="edge")
    # Separable box filter: sum along rows, then along cols, then divide.
    row_sum = np.cumsum(padded, axis=1)
    row_sum[:, k:] -= row_sum[:, :-k]
    col_sum = np.cumsum(row_sum, axis=0)
    col_sum[k:, :] -= col_sum[:-k, :]
    return (col_sum[k - 1 :, k - 1 :] / float(k * k)).clip(0.0, 1.0)
