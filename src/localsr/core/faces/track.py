"""Faces across the frames of a video: tracked, steadied, faded in and out.

The detector runs on the first frame and then every ``detect_every`` frames; in between, each
face's own mesh is measured again on a crop placed from its last mesh (no detector), which is
both cheaper and steadier. The five points of a face are turned into a similarity transform to
the template (shift, scale, rotation), and the four numbers are smoothed with a One-Euro filter
(a low-pass whose cut-off rises with speed), so a still face does not tremble and a moving one
does not lag. A face that appears fades in and one that is lost fades out over a few frames, so
the restoration never pops on or off.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np

from .align import TEMPLATE, TEMPLATE_EYE_DISTANCE
from .landmarks import DetectedFace, FaceLandmarker

DETECT_EVERY = 6
FADE_FRAMES = 6


class OneEuro:
    """The One-Euro filter: low-pass with a cut-off that grows with the signal's speed."""

    def __init__(self, min_cutoff: float, beta: float, d_cutoff: float = 1.0) -> None:
        self.min_cutoff, self.beta, self.d_cutoff = min_cutoff, beta, d_cutoff
        self._x: np.ndarray | None = None
        self._dx = 0.0

    @staticmethod
    def _alpha(cutoff: float, dt: float) -> float:
        tau = 1.0 / (2.0 * math.pi * cutoff)
        return 1.0 / (1.0 + tau / dt)

    def __call__(self, value: np.ndarray, dt: float) -> np.ndarray:
        value = np.asarray(value, dtype=np.float64)
        if self._x is None:
            self._x = value
            return value
        speed = float(np.linalg.norm(value - self._x)) / dt
        self._dx = self._dx + self._alpha(self.d_cutoff, dt) * (speed - self._dx)
        cutoff = self.min_cutoff + self.beta * self._dx
        self._x = self._x + self._alpha(cutoff, dt) * (value - self._x)
        return self._x

    def rescale_position(self, factor: float) -> None:
        """Re-express the state's position (the first two numbers) in a unit ``factor`` times
        as large."""
        if self._x is not None:
            self._x = self._x.copy()
            self._x[:2] *= factor

    def reset(self) -> None:
        self._x = None
        self._dx = 0.0


def transform_of(five: np.ndarray) -> np.ndarray:
    """Centre x, y (in eye distances), log scale and angle of the similarity that carries the
    template onto the five points (a least-squares fit)."""
    src = TEMPLATE.astype(np.float64)
    dst = np.asarray(five, dtype=np.float64)
    sc, dc = src.mean(axis=0), dst.mean(axis=0)
    s, d = src - sc, dst - dc
    denom = float((s * s).sum())
    a = float((s[:, 0] * d[:, 0] + s[:, 1] * d[:, 1]).sum()) / denom
    b = float((s[:, 0] * d[:, 1] - s[:, 1] * d[:, 0]).sum()) / denom
    scale = math.hypot(a, b)
    return np.array([dc[0], dc[1], math.log(scale), math.atan2(b, a)])


def five_from(transform: np.ndarray) -> np.ndarray:
    cx, cy, log_scale, angle = (float(v) for v in transform)
    scale = math.exp(log_scale)
    a, b = scale * math.cos(angle), scale * math.sin(angle)
    src = TEMPLATE.astype(np.float64)
    sc = src.mean(axis=0)
    s = src - sc
    out = np.stack([a * s[:, 0] - b * s[:, 1] + cx, b * s[:, 0] + a * s[:, 1] + cy], axis=1)
    return out.astype(np.float32)


@dataclass
class Track:
    ident: int
    face: DetectedFace
    smoothed: np.ndarray  # (5, 2) float32
    filter: OneEuro
    age: int = 0
    misses: int = 0
    # 0..1: rises while the face is new, falls while it is lost; the restoration's strength is
    # multiplied by it.
    weight: float = 0.0
    last_transform: np.ndarray = field(default_factory=lambda: np.zeros(4))
    # The face's size (eye distance, photo pixels) the filter's position unit is set to.
    unit: float = 0.0

    @property
    def eye_distance(self) -> float:
        return float(np.linalg.norm(self.smoothed[1] - self.smoothed[0]))


class FaceTracker:
    """Per-frame face state for one video. Call ``update`` with each frame in order."""

    def __init__(
        self,
        landmarker: FaceLandmarker,
        *,
        min_face: float = 40.0,
        detect_every: int = DETECT_EVERY,
        fade_frames: int = FADE_FRAMES,
        fps: float = 25.0,
        min_cutoff: float = 0.8,
        beta: float = 2.0,
    ) -> None:
        self.landmarker = landmarker
        self.min_face = min_face
        self.detect_every = max(1, detect_every)
        self.fade_frames = max(1, fade_frames)
        self.dt = 1.0 / max(1.0, fps)
        self.min_cutoff, self.beta = min_cutoff, beta
        self.tracks: list[Track] = []
        self.frame = -1
        self._next_id = 0
        self.detector_calls = 0

    def _new_filter(self) -> OneEuro:
        return OneEuro(self.min_cutoff, self.beta)

    def _smooth(self, track: Track, five: np.ndarray) -> None:
        """Steady one measurement of a track. The filter works on the transform with the position
        in units of the face's own size (so a small face is held as firmly as a large one). The unit
        is fixed for a track and renewed only when the face has grown or shrunk by a third:
        dividing an absolute position by a size that itself jitters would put the size's jitter
        into the position."""
        raw = transform_of(five)
        size = float(np.linalg.norm(five[1] - five[0]))
        if track.unit <= 0.0:
            track.unit = size
        elif not 0.75 <= size / track.unit <= 1.33:
            track.filter.rescale_position(track.unit / size)
            track.unit = size
        scaled = raw.copy()
        scaled[:2] = raw[:2] / track.unit
        out = track.filter(scaled, self.dt)
        result = out.copy()
        result[:2] = out[:2] * track.unit
        track.last_transform = result
        track.smoothed = five_from(result)

    def update(self, rgb: np.ndarray, *, min_face: float | None = None) -> list[Track]:
        """Advance to the next frame (8-bit or 0..1 float RGB) and return the live tracks that
        have a visible weight, largest first."""
        self.frame += 1
        measured: list[tuple[Track, DetectedFace]] = []
        for track in self.tracks:
            mesh = track.face.mesh
            result = None
            if mesh is not None:
                result = self.landmarker.mesh_at(rgb, self.landmarker.roi_from_mesh(mesh))
            if result is None:
                track.misses += 1
                continue
            from .landmarks import five_points

            new_mesh, _flag = result
            face = DetectedFace(
                box=track.face.box,
                score=track.face.score,
                five=five_points(new_mesh),
                mesh=new_mesh,
            )
            measured.append((track, face))
        for track, face in measured:
            track.face = face
            track.misses = 0
            self._smooth(track, face.five)
        if self.frame % self.detect_every == 0 or not self.tracks:
            self._detect(rgb, min_face=min_face)
        for track in self.tracks:
            track.age += 1
            if track.misses == 0:
                track.weight = min(1.0, track.weight + 1.0 / self.fade_frames)
            else:
                track.weight = max(0.0, track.weight - 1.0 / self.fade_frames)
        # A lost face stays, fading on its last pose, until its weight reaches zero.
        self.tracks = [t for t in self.tracks if t.misses == 0 or t.weight > 0.0]
        self._drop_duplicates()
        return sorted([t for t in self.tracks if t.weight > 0.0], key=lambda t: -t.eye_distance)

    def _detect(self, rgb: np.ndarray, *, min_face: float | None = None) -> None:
        self.detector_calls += 1
        threshold = self.min_face if min_face is None else min_face
        for face in self.landmarker.detect(rgb, min_face=threshold):
            centre = face.five.mean(axis=0)
            match = None
            for track in self.tracks:
                other = track.smoothed.mean(axis=0)
                if float(np.linalg.norm(centre - other)) < 0.6 * track.eye_distance:
                    match = track
                    break
            if match is not None:
                continue
            track = Track(
                ident=self._next_id,
                face=face,
                smoothed=face.five.copy(),
                filter=self._new_filter(),
            )
            self._next_id += 1
            self._smooth(track, face.five)
            self.tracks.append(track)

    def _drop_duplicates(self) -> None:
        """Two tracks that came to sit on one face (the later one is dropped)."""
        keep: list[Track] = []
        for track in sorted(self.tracks, key=lambda t: t.ident):
            centre = track.smoothed.mean(axis=0)
            if any(
                float(np.linalg.norm(centre - other.smoothed.mean(axis=0)))
                < 0.4 * other.eye_distance
                for other in keep
            ):
                continue
            keep.append(track)
        self.tracks = keep


__all__ = ["FaceTracker", "OneEuro", "Track", "five_from", "transform_of", "TEMPLATE_EYE_DISTANCE"]
