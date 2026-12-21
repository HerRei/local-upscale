"""Face recovery for the frames of a video: tracked faces, steady alignment, no pops."""

from __future__ import annotations

import numpy as np

from .align import AlignedFace, align_face
from .landmarks import FaceLandmarker
from .paste import crop_change, oval_mask, paste_layers
from .restore import FaceSettings, RestoreCrops
from .track import DETECT_EVERY, FADE_FRAMES, FaceTracker, Track

# The tracker looks at a copy of the frame no larger than this on its long side.
TRACK_LONG_SIDE = 1280
# How much of the previous frame's change (in the aligned crop) is kept: 0 uses each frame's
# own result, which flickers with the model's frame-to-frame differences.
CHANGE_MEMORY = 0.35


class VideoFaceRestorer:
    """Restore the faces of consecutive frames of one video (float32 RGB, 0..1, same size)."""

    def __init__(
        self,
        landmarker: FaceLandmarker,
        restore: RestoreCrops,
        settings: FaceSettings | None = None,
        *,
        fps: float = 25.0,
        detect_every: int = DETECT_EVERY,
        fade_frames: int = FADE_FRAMES,
        change_memory: float = CHANGE_MEMORY,
        track_long_side: int = TRACK_LONG_SIDE,
    ) -> None:
        self.settings = settings or FaceSettings()
        self.restore = restore
        self.change_memory = float(change_memory)
        self.track_long_side = track_long_side
        self.tracker = FaceTracker(
            landmarker,
            min_face=self.settings.min_eye_distance * 2.0,
            detect_every=detect_every,
            fade_frames=fade_frames,
            fps=fps,
        )
        self._mask = oval_mask(self.settings.paste)
        self._memory: dict[int, np.ndarray] = {}
        self.frames = 0
        # Faces the tracker held, per frame, and of them the ones large enough to restore.
        self.faces_seen = 0
        self.faces_restored = 0

    def process(self, frame: np.ndarray) -> np.ndarray:
        """``frame`` with the model's change added at every tracked face."""
        import cv2

        height, width = frame.shape[:2]
        factor = min(1.0, self.track_long_side / max(height, width))
        small = (
            cv2.resize(
                frame,
                (max(1, round(width * factor)), max(1, round(height * factor))),
                interpolation=cv2.INTER_AREA,
            )
            if factor < 1.0
            else frame
        )
        tracks = self.tracker.update(small, min_face=self.settings.min_eye_distance * 2.0 * factor)
        self.frames += 1
        self.faces_seen += len(tracks)
        live = [
            track
            for track in tracks
            if track.eye_distance / factor >= self.settings.min_eye_distance
        ][: self.settings.max_faces]
        aligned: list[tuple[Track, AlignedFace]] = []
        for track in live:
            crop = align_face(frame, track.smoothed / factor)
            if crop is not None:
                aligned.append((track, crop))
        out: np.ndarray | None = None
        if aligned:
            out = frame.astype(np.float32, copy=True)
            restored = np.clip(self.restore(np.stack([crop.crop for _, crop in aligned])), 0.0, 1.0)
            taken: list = []
            for (track, crop), result in zip(aligned, restored, strict=True):
                layers = crop_change(crop, result, self.settings.paste, self._mask)
                previous = self._memory.get(track.ident)
                if previous is not None and self.change_memory > 0.0:
                    layers = layers + self.change_memory * (previous - layers)
                self._memory[track.ident] = layers
                paste_layers(
                    out,
                    crop,
                    layers,
                    strength=self.settings.strength * track.weight,
                    taken=taken,
                )
                self.faces_restored += 1
        alive = {track.ident for track in self.tracker.tracks}
        for ident in [ident for ident in self._memory if ident not in alive]:
            del self._memory[ident]
        if out is None:
            return frame if frame.dtype == np.float32 else frame.astype(np.float32, copy=False)
        np.clip(out, 0.0, 1.0, out=out)
        return out
