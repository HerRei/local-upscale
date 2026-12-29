"""Face detection and the five alignment points, on the CPU, with OpenCV's own network reader.

The two networks are the Apache-2.0 TFLite files of Google's Face Landmarker bundle
(``face_landmarker.task``, a zip): a short-range BlazeFace detector (128 px input, 6 keypoints) and
the 478-point face mesh (256 px input, with iris points). The reader is ``cv2.dnn`` (OpenCV 4.9
and later read TFLite directly), which LocalSR already ships, so neither the MediaPipe wheel nor a
conversion step is needed. The pre- and post-processing below follows the networks' published
contract: SSD anchors, box decoding, weighted non-maximum suppression, a rotated crop from the eye
keypoints and the projection of the mesh back into the photo.

The five points are the ones the face model was trained with: both eye centres (the mean of the
eyelid contour and the iris centre), the nose tip and the two mouth corners, image-left first.
"""

from __future__ import annotations

import math
import zipfile
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from .align import TEMPLATE, _similarity

DETECTOR_MEMBER = "face_detector.tflite"
MESH_MEMBER = "face_landmarks_detector.tflite"

_DETECTOR_SIZE = 128
_MESH_SIZE = 256
# Short-range BlazeFace SSD anchors: four layers, strides 8, 16, 16, 16, two anchors per cell.
_ANCHOR_STRIDES = (8, 16, 16, 16)
_ANCHOR_MIN_SCALE = 0.1484375
_ANCHOR_MAX_SCALE = 0.75

_EYE_A = (33, 7, 163, 144, 145, 153, 154, 155, 133, 246, 161, 160, 159, 158, 157, 173)
_EYE_B = (263, 249, 390, 373, 374, 380, 381, 382, 362, 466, 388, 387, 386, 385, 384, 398)
_IRIS_A, _IRIS_B, _NOSE_TIP, _MOUTH_A, _MOUTH_B = 468, 473, 1, 61, 291
_MESH_POINTS = 478

# BlazeFace score floor. Measured on 1,503 WIDER FACE val images, 2,307 no-person COCO val2017
# images and 399 FUNSD/CORD documents: raising the cluster peak floor from 0.5 to 0.7 drops false
# positives at eye >= 20 px from 105 to 37 (zero non-portrait document hits) while keeping 98.6 %
# of matched WIDER faces (1,724 of 1,748) and 99.9 % of unobstructed ones. Weighted NMS still
# averages supporting anchors down to _NMS_SUPPORT_THRESHOLD (0.5) around each kept peak so box
# and eye-keypoint placement do not coarsen when [0.5, 0.7) neighbours are present.
_DETECT_THRESHOLD = 0.7
_NMS_SUPPORT_THRESHOLD = 0.5
_NMS_IOU = 0.3
# The mesh's own "a face is in this crop" score (a logit) below which a detection is dropped.
# The detector alone accepts ornaments, cloth and stamps; on 47 public-domain photos (307 candidate
# crops outside the group photos, looked at one by one) every crop with a logit under 2 was no
# face and every face scored 4 or more, so 4 sits at the lowest face (the MediaPipe pipeline's own
# default, 0, keeps the ornaments).
_PRESENCE_LOGIT = 4.0
# Upright 256 px crop geometry and 5-point similarity residual against align.TEMPLATE (512 px
# space): 3/4-profile portraits reach 38.3 px max / 24.1 px mean residual from 3D nose-tip yaw,
# while pareidolia meshes with inverted, collapsed or skewed landmarks sit outside these bounds.
_MIN_CROP_EYE_DX = 22.0
_MAX_TEMPLATE_RESIDUAL = 42.0
_MEAN_TEMPLATE_RESIDUAL = 26.0
_MAX_REFINE_DRIFT = 0.24
# Detection windows overlap by a third (each step is two thirds of the side) and each size is 2.5 times the one before; measured on 47 photos: recall of 82.8 % of a dense scan's faces at 0.39 s a photo, against 82.5 % at 0.57 s for half overlap and 62 % with none.
WINDOW_OVERLAP = 0.33
WINDOW_GROWTH = 2.5


class FaceLandmarksUnavailable(RuntimeError):
    """The detector files are missing or the installed OpenCV cannot read them."""


@dataclass(frozen=True)
class DetectedFace:
    """One face in photo pixels: the detector's box and score, and the five alignment points
    (eye, eye, nose tip, mouth corner, mouth corner; image-left first)."""

    box: tuple[float, float, float, float]  # x, y, width, height
    score: float
    five: np.ndarray  # (5, 2) float32
    mesh: np.ndarray | None = None  # (478, 3) float32: photo pixels, z scaled like x

    @property
    def eye_distance(self) -> float:
        return float(np.linalg.norm(self.five[1] - self.five[0]))


def five_points(mesh: np.ndarray) -> np.ndarray:
    """The five alignment points from the 478-point mesh (x, y columns, photo pixels)."""
    xy = np.asarray(mesh, dtype=np.float32)[:, :2]
    eye_a = 0.5 * (xy[list(_EYE_A)].mean(axis=0) + xy[_IRIS_A])
    eye_b = 0.5 * (xy[list(_EYE_B)].mean(axis=0) + xy[_IRIS_B])
    return np.array([eye_a, eye_b, xy[_NOSE_TIP], xy[_MOUTH_A], xy[_MOUTH_B]], dtype=np.float32)


def _anchors() -> np.ndarray:
    """The 896 detector anchors as (x centre, y centre) in 0..1; the width and height are 1."""

    def scale(layer: int) -> float:
        count = len(_ANCHOR_STRIDES)
        return _ANCHOR_MIN_SCALE + (_ANCHOR_MAX_SCALE - _ANCHOR_MIN_SCALE) * layer / (count - 1)

    anchors: list[tuple[float, float]] = []
    layer = 0
    while layer < len(_ANCHOR_STRIDES):
        per_cell = 0
        last = layer
        while last < len(_ANCHOR_STRIDES) and _ANCHOR_STRIDES[last] == _ANCHOR_STRIDES[layer]:
            # One anchor of the layer's scale and one of the scale between it and the next.
            per_cell += 2
            last += 1
        cells = math.ceil(_DETECTOR_SIZE / _ANCHOR_STRIDES[layer])
        for row in range(cells):
            for column in range(cells):
                for _ in range(per_cell):
                    anchors.append(((column + 0.5) / cells, (row + 0.5) / cells))
        layer = last
    return np.asarray(anchors, dtype=np.float32)


_ANCHORS = _anchors()


def _sigmoid(values: np.ndarray) -> np.ndarray:
    return 1.0 / (1.0 + np.exp(-np.clip(values.astype(np.float64), -60.0, 60.0)))


def _weighted_nms(
    boxes: np.ndarray,
    keypoints: np.ndarray,
    scores: np.ndarray,
    *,
    min_peak: float = 0.0,
) -> list[tuple[np.ndarray, np.ndarray, float]]:
    """Weighted non-maximum suppression: the strongest box of a cluster, averaged with the
    overlapping ones by score. ``boxes`` are x0, y0, x1, y1. Stops once the highest remaining
    anchor is below ``min_peak``."""
    order = np.argsort(-scores)
    kept: list[tuple[np.ndarray, np.ndarray, float]] = []
    remaining = list(order)
    while remaining:
        best = remaining[0]
        if float(scores[best]) < min_peak:
            break
        x0 = np.maximum(boxes[best, 0], boxes[remaining, 0])
        y0 = np.maximum(boxes[best, 1], boxes[remaining, 1])
        x1 = np.minimum(boxes[best, 2], boxes[remaining, 2])
        y1 = np.minimum(boxes[best, 3], boxes[remaining, 3])
        inter = np.clip(x1 - x0, 0, None) * np.clip(y1 - y0, 0, None)
        area = (boxes[:, 2] - boxes[:, 0]) * (boxes[:, 3] - boxes[:, 1])
        union = area[best] + area[remaining] - inter
        overlap = inter / np.maximum(union, 1e-9)
        cluster = [
            index for index, value in zip(remaining, overlap, strict=True) if value > _NMS_IOU
        ]
        if best not in cluster:
            cluster.insert(0, best)
        weights = scores[cluster][:, None]
        total = float(weights.sum())
        kept.append(
            (
                (boxes[cluster] * weights).sum(axis=0) / total,
                (keypoints[cluster] * weights[:, :, None]).sum(axis=0) / total,
                float(scores[best]),
            )
        )
        remaining = [index for index in remaining if index not in cluster]
    return kept


def _unit(pixels: np.ndarray) -> np.ndarray:
    """Pixels as float32 in 0..1, whether they are 8-bit or already float."""
    if pixels.dtype == np.uint8:
        return pixels.astype(np.float32) / 255.0
    return pixels.astype(np.float32, copy=False)


def _letterbox(rgb: np.ndarray, size: int) -> tuple[np.ndarray, float, float, float]:
    """``rgb`` scaled to fit ``size`` x ``size`` and centred on grey zeros; returns the square and
    the scale and the offsets (x, y) of the picture inside it."""
    import cv2

    height, width = rgb.shape[:2]
    scale = size / max(height, width)
    new_w, new_h = max(1, round(width * scale)), max(1, round(height * scale))
    interpolation = cv2.INTER_AREA if scale < 1.0 else cv2.INTER_LINEAR
    resized = cv2.resize(rgb, (new_w, new_h), interpolation=interpolation)
    square = np.zeros((size, size, 3), dtype=resized.dtype)
    off_x, off_y = (size - new_w) // 2, (size - new_h) // 2
    square[off_y : off_y + new_h, off_x : off_x + new_w] = resized
    return square, scale, float(off_x), float(off_y)


class FaceLandmarker:
    """Detector and mesh from one ``face_landmarker.task`` bundle."""

    def __init__(self, bundle: str | Path) -> None:
        try:
            import cv2
        except ImportError as error:
            raise FaceLandmarksUnavailable("Face recovery needs OpenCV.") from error
        if not hasattr(cv2.dnn, "readNetFromTFLite"):
            raise FaceLandmarksUnavailable("This OpenCV cannot read TFLite networks (4.9+).")
        self._cv2 = cv2
        try:
            with zipfile.ZipFile(bundle) as archive:
                detector = archive.read(DETECTOR_MEMBER)
                mesh = archive.read(MESH_MEMBER)
            self._detector = cv2.dnn.readNetFromTFLite(detector)
            self._mesh = cv2.dnn.readNetFromTFLite(mesh)
        except (OSError, KeyError, zipfile.BadZipFile, cv2.error) as error:
            raise FaceLandmarksUnavailable(f"Could not read the face detector: {error}") from error
        self._detector_outputs = self._detector.getUnconnectedOutLayersNames()
        self._mesh_outputs = self._mesh.getUnconnectedOutLayersNames()

    # ---- detector -------------------------------------------------------------------------

    def detect_boxes(
        self, rgb: np.ndarray, *, threshold: float = _DETECT_THRESHOLD
    ) -> list[tuple[tuple[float, float, float, float], np.ndarray, float]]:
        """Faces in an 8-bit RGB picture as (x, y, w, h), six keypoints (pixels), score.

        The picture is fitted to the detector's 128 px square, so a face has to be a fifth or
        more of the picture's long side; ``detect`` tiles larger pictures."""
        square, scale, off_x, off_y = _letterbox(rgb, _DETECTOR_SIZE)
        blob = (_unit(square) * 2.0 - 1.0).transpose(2, 0, 1)[None]
        self._detector.setInput(np.ascontiguousarray(blob))
        outputs = dict(
            zip(
                self._detector_outputs,
                self._detector.forward(self._detector_outputs),
                strict=True,
            )
        )
        raw = np.asarray(outputs["regressors"], dtype=np.float32).reshape(-1, 16)
        scores = _sigmoid(np.asarray(outputs["classificators"], dtype=np.float32).reshape(-1))
        if not (scores >= threshold).any():
            return []
        keep = scores >= min(threshold, _NMS_SUPPORT_THRESHOLD)
        raw, scores, anchors = raw[keep], scores[keep], _ANCHORS[keep]
        centre = raw[:, 0:2] / _DETECTOR_SIZE + anchors
        half = raw[:, 2:4] / _DETECTOR_SIZE / 2.0
        boxes = np.concatenate([centre - half, centre + half], axis=1)
        points = raw[:, 4:16].reshape(-1, 6, 2) / _DETECTOR_SIZE + anchors[:, None, :]
        found = []
        for box, keypoints, score in _weighted_nms(boxes, points, scores, min_peak=threshold):
            x0, y0, x1, y1 = box * _DETECTOR_SIZE
            keypoints = keypoints * _DETECTOR_SIZE
            origin = np.array([off_x, off_y], dtype=np.float32)
            keypoints_px = (keypoints - origin) / scale
            found.append(
                (
                    (
                        float((x0 - off_x) / scale),
                        float((y0 - off_y) / scale),
                        float((x1 - x0) / scale),
                        float((y1 - y0) / scale),
                    ),
                    keypoints_px.astype(np.float32),
                    score,
                )
            )
        return found

    # ---- mesh -----------------------------------------------------------------------------

    @staticmethod
    def crop_matrix(
        box: tuple[float, float, float, float], keypoints: np.ndarray, *, scale: float = 1.0
    ) -> np.ndarray:
        """The 2x3 matrix that maps the mesh's 256 px crop onto the photo: a square 1.5 times the
        box's long side, centred on the box, turned so the eyes are level."""
        x, y, w, h = box
        left, right = keypoints[0], keypoints[1]
        angle = math.atan2(float(right[1] - left[1]), float(right[0] - left[0]))
        side = 1.5 * scale * max(w, h)
        cos, sin = math.cos(angle), math.sin(angle)
        centre_x, centre_y = x + w / 2.0, y + h / 2.0
        k = side / _MESH_SIZE
        return np.array(
            [
                [k * cos, -k * sin, centre_x - k * (cos * _MESH_SIZE / 2 - sin * _MESH_SIZE / 2)],
                [k * sin, k * cos, centre_y - k * (sin * _MESH_SIZE / 2 + cos * _MESH_SIZE / 2)],
            ],
            dtype=np.float64,
        )

    def mesh_at(
        self, rgb: np.ndarray, crop_to_photo: np.ndarray
    ) -> tuple[np.ndarray, float] | None:
        """The 478 mesh points (x, y, z in photo pixels) of the face in the crop the matrix
        describes, and the network's presence logit; None for a crop that is not a face."""
        cv2 = self._cv2
        height, width = rgb.shape[:2]
        corners = np.array(
            [[0, 0, 1], [_MESH_SIZE, 0, 1], [_MESH_SIZE, _MESH_SIZE, 1], [0, _MESH_SIZE, 1]],
            dtype=np.float64,
        )
        pts = corners @ crop_to_photo.T
        x0 = max(0, int(math.floor(pts[:, 0].min())) - 2)
        y0 = max(0, int(math.floor(pts[:, 1].min())) - 2)
        x1 = min(width, int(math.ceil(pts[:, 0].max())) + 2)
        y1 = min(height, int(math.ceil(pts[:, 1].max())) + 2)
        if x1 > x0 and y1 > y0 and (x0 > 0 or y0 > 0 or x1 < width or y1 < height):
            local_matrix = crop_to_photo.copy()
            local_matrix[0, 2] -= x0
            local_matrix[1, 2] -= y0
            source = np.ascontiguousarray(rgb[y0:y1, x0:x1])
        else:
            local_matrix = crop_to_photo
            source = rgb
        crop = cv2.warpAffine(
            source,
            local_matrix,
            (_MESH_SIZE, _MESH_SIZE),
            flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP,
            borderMode=cv2.BORDER_CONSTANT,
            borderValue=(0, 0, 0),
        )
        blob = _unit(crop).transpose(2, 0, 1)[None]
        self._mesh.setInput(np.ascontiguousarray(blob))
        outputs = dict(zip(self._mesh_outputs, self._mesh.forward(self._mesh_outputs), strict=True))
        flag = float(np.asarray(outputs["Identity_1"]).reshape(-1)[0])
        mesh = np.asarray(outputs["Identity"], dtype=np.float32).reshape(_MESH_POINTS, 3)
        if flag < _PRESENCE_LOGIT:
            return None
        crop_five = five_points(mesh)
        if not np.isfinite(crop_five).all():
            return None
        eye_a, eye_b, nose, mouth_a, mouth_b = crop_five
        dx = float(eye_b[0] - eye_a[0])
        if dx < _MIN_CROP_EYE_DX or abs(float(eye_b[1] - eye_a[1])) > 0.45 * dx:
            return None
        if float(mouth_b[0] - mouth_a[0]) < 0.20 * dx:
            return None
        eye_mid = 0.5 * (eye_a + eye_b)
        mouth_mid = 0.5 * (mouth_a + mouth_b)
        mouth_drop = float(mouth_mid[1] - eye_mid[1])
        if not (0.45 * dx <= mouth_drop <= 1.85 * dx):
            return None
        if not (0.05 * mouth_drop <= float(nose[1] - eye_mid[1]) <= 1.10 * mouth_drop):
            return None
        crop_five_64 = crop_five.astype(np.float64)
        template_64 = TEMPLATE.astype(np.float64)
        fit = _similarity(crop_five_64, template_64)
        if fit is None:
            return None
        residuals = np.linalg.norm(
            crop_five_64 @ fit[:, :2].T + fit[:, 2] - template_64,
            axis=1,
        )
        if (
            float(residuals.max()) > _MAX_TEMPLATE_RESIDUAL
            or float(residuals.mean()) > _MEAN_TEMPLATE_RESIDUAL
        ):
            return None
        xy1 = np.concatenate([mesh[:, :2], np.ones((_MESH_POINTS, 1), np.float32)], axis=1)
        photo_xy = xy1 @ crop_to_photo.T.astype(np.float32)
        scale = float(np.hypot(crop_to_photo[0, 0], crop_to_photo[1, 0]))
        return np.concatenate([photo_xy, mesh[:, 2:3] * scale], axis=1), flag

    # ---- both -----------------------------------------------------------------------------

    def face_from_box(
        self,
        rgb: np.ndarray,
        box: tuple[float, float, float, float],
        keypoints: np.ndarray,
        score: float,
    ) -> DetectedFace | None:
        box_side = max(box[2], box[3])
        if box_side <= 0.0:
            return None
        matrix = self.crop_matrix(box, keypoints)
        result = self.mesh_at(rgb, matrix)
        if result is None:
            return None
        mesh, _flag = result
        five = five_points(mesh)
        face = DetectedFace(box=box, score=score, five=five, mesh=mesh)
        if not (0.18 <= face.eye_distance / box_side <= 0.90):
            return None
        eye_mid = 0.5 * (five[0] + five[1])
        box_centre = np.array([box[0] + box[2] / 2.0, box[1] + box[3] / 2.0], dtype=np.float32)
        if float(np.linalg.norm(eye_mid - box_centre)) > 0.60 * box_side:
            return None
        return face

    # ---- tiled detection ------------------------------------------------------------------

    def candidates(
        self,
        rgb: np.ndarray,
        *,
        min_face: float = 32.0,
        threshold: float = _DETECT_THRESHOLD,
        overlap: float = WINDOW_OVERLAP,
        growth: float = WINDOW_GROWTH,
    ) -> list[tuple[tuple[float, float, float, float], np.ndarray, float]]:
        """Boxes of faces of at least ``min_face`` pixels across, with their keypoints and scores.

        The detector sees a fifth to four fifths of its 128 px square as a face, so one pass finds
        only large faces. Windows of 5 times ``min_face`` and each 2.5 times larger step across the
        picture with a third overlap until one covers it; a face found twice is kept once.
        """
        height, width = rgb.shape[:2]
        found: list[tuple[tuple[float, float, float, float], np.ndarray, float]] = []
        window = max(_DETECTOR_SIZE // 2, 5.0 * min_face)
        long_side = max(height, width)
        while True:
            if window >= long_side:
                found.extend(self.detect_boxes(rgb, threshold=threshold))
                break
            found.extend(self._detect_in_windows(rgb, int(round(window)), threshold, overlap))
            window *= growth
        return [item for item in _merge(found) if max(item[0][2], item[0][3]) >= min_face * 0.75]

    def measure(
        self,
        rgb: np.ndarray,
        candidates: list[tuple[tuple[float, float, float, float], np.ndarray, float]],
        *,
        refine: bool = True,
    ) -> list[DetectedFace]:
        """The five points of each candidate, from the mesh of ``rgb`` (which may be larger than
        the picture the candidates were found in, when their coordinates are scaled to it)."""
        faces = []
        for box, keypoints, score in candidates:
            face = self.face_from_box(rgb, box, keypoints, score)
            if face is not None and refine:
                face = self.refine(rgb, face)
            if face is not None:
                faces.append(face)
        return faces

    def detect(
        self,
        rgb: np.ndarray,
        *,
        min_face: float = 32.0,
        threshold: float = _DETECT_THRESHOLD,
        refine: bool = True,
    ) -> list[DetectedFace]:
        """Every face of at least ``min_face`` pixels across: candidates, then their meshes."""
        faces = self.measure(
            rgb, self.candidates(rgb, min_face=min_face, threshold=threshold), refine=refine
        )
        return [face for face in faces if face.eye_distance * 2.0 >= min_face * 0.75]

    def _detect_in_windows(
        self, rgb: np.ndarray, window: int, threshold: float, overlap: float = 0.5
    ) -> list[tuple[tuple[float, float, float, float], np.ndarray, float]]:
        height, width = rgb.shape[:2]
        window_w, window_h = min(window, width), min(window, height)
        step_x = max(1, int(window_w * (1.0 - overlap)))
        step_y = max(1, int(window_h * (1.0 - overlap)))
        xs = list(range(0, max(1, width - window_w + 1), step_x))
        ys = list(range(0, max(1, height - window_h + 1), step_y))
        if xs[-1] + window_w < width:
            xs.append(width - window_w)
        if ys[-1] + window_h < height:
            ys.append(height - window_h)
        found = []
        for y in ys:
            for x in xs:
                for box, keypoints, score in self.detect_boxes(
                    rgb[y : y + window_h, x : x + window_w], threshold=threshold
                ):
                    origin = np.array([x, y], dtype=np.float32)
                    found.append(
                        ((box[0] + x, box[1] + y, box[2], box[3]), keypoints + origin, score)
                    )
        return found

    def roi_from_mesh(self, mesh: np.ndarray, *, scale: float = 1.5) -> np.ndarray:
        """The crop matrix that fits a known mesh: its bounding square, turned so the eyes are
        level, enlarged by ``scale``. The next frame of a video starts from the last mesh this way
        and needs no detector."""
        five = five_points(mesh)
        xy = mesh[:, :2]
        low, high = xy.min(axis=0), xy.max(axis=0)
        side = float(max(high - low))
        centre = (low + high) / 2.0
        box = (float(centre[0] - side / 2), float(centre[1] - side / 2), side, side)
        return self.crop_matrix(box, five[:2], scale=scale / 1.5)

    def refine(self, rgb: np.ndarray, face: DetectedFace) -> DetectedFace | None:
        """A second mesh pass on the crop the first mesh implies; the detector's box and eye
        keypoints are coarse."""
        if face.mesh is None:
            return face
        result = self.mesh_at(rgb, self.roi_from_mesh(face.mesh))
        if result is None:
            return None
        mesh, _flag = result
        refined_five = five_points(mesh)
        iod = max(face.eye_distance, 1e-6)
        max_drift = float(np.linalg.norm(refined_five - face.five, axis=1).max()) / iod
        refined_iod = float(np.linalg.norm(refined_five[1] - refined_five[0]))
        if max_drift > _MAX_REFINE_DRIFT or not (0.75 <= refined_iod / iod <= 1.33):
            return None
        return DetectedFace(box=face.box, score=face.score, five=refined_five, mesh=mesh)


def _merge(
    found: list[tuple[tuple[float, float, float, float], np.ndarray, float]],
) -> list[tuple[tuple[float, float, float, float], np.ndarray, float]]:
    """One entry per face out of the detections of overlapping windows: the strongest of each
    group whose boxes overlap by more than a third (intersection over the smaller box)."""
    order = sorted(found, key=lambda item: -item[2])
    kept: list[tuple[tuple[float, float, float, float], np.ndarray, float]] = []
    for item in order:
        x, y, w, h = item[0]
        duplicate = False
        for other in kept:
            ox, oy, ow, oh = other[0]
            iw = min(x + w, ox + ow) - max(x, ox)
            ih = min(y + h, oy + oh) - max(y, oy)
            if iw > 0 and ih > 0 and iw * ih > min(w * h, ow * oh) / 3.0:
                duplicate = True
                break
        if not duplicate:
            kept.append(item)
    return kept
