"""Face recovery for the frames of a video: tracked faces, steady alignment, no pops."""

from __future__ import annotations

import numpy as np

from .align import AlignedFace, align_face, source_eye_distance, source_landmarks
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
        small_restore: RestoreCrops | None = None,
        fps: float = 25.0,
        detect_every: int = DETECT_EVERY,
        fade_frames: int = FADE_FRAMES,
        change_memory: float = CHANGE_MEMORY,
        track_long_side: int = TRACK_LONG_SIDE,
    ) -> None:
        self.settings = settings or FaceSettings()
        self.restore = restore
        self.small_restore = small_restore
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
        self.small_faces_restored = 0

    def process(self, frame: np.ndarray, *, source_frame: np.ndarray | None = None) -> np.ndarray:
        """``frame`` with the model's change added at every tracked face."""
        import cv2

        height, width = frame.shape[:2]
        frame_shape = (height, width)
        src = source_frame if source_frame is not None else frame
        source_shape = src.shape[:2]
        paired_source = src is not frame and source_shape != frame_shape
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
        live: list[tuple[Track, float]] = []
        for track in tracks:
            if track.eye_distance / factor < self.settings.min_eye_distance:
                continue
            five_photo = track.smoothed / factor
            src_iod = source_eye_distance(five_photo, frame_shape, source_shape)
            if (
                self.settings.min_source_eye_distance > 0.0
                and src_iod < self.settings.min_source_eye_distance
            ):
                continue
            live.append((track, src_iod))
            if len(live) >= self.settings.max_faces:
                break
        aligned: list[tuple[Track, bool, np.ndarray, AlignedFace]] = []
        for track, src_iod in live:
            five_photo = track.smoothed / factor
            use_small = (
                self.small_restore is not None and src_iod < self.settings.small_eye_distance
            )
            if not use_small:
                crop = align_face(frame, five_photo)
                if crop is not None:
                    aligned.append((track, False, crop.crop, crop))
            else:
                target_crop = align_face(frame, five_photo, centred_shrink=paired_source)
                source_crop = (
                    align_face(
                        src,
                        source_landmarks(five_photo, frame_shape, source_shape),
                        centred_shrink=True,
                    )
                    if paired_source
                    else target_crop
                )
                if target_crop is not None and source_crop is not None:
                    aligned.append((track, True, source_crop.crop, target_crop))
        out: np.ndarray | None = None
        if aligned:
            out = frame.astype(np.float32, copy=True)
            large_indices = [idx for idx, (_, is_small, _, _) in enumerate(aligned) if not is_small]
            small_indices = [idx for idx, (_, is_small, _, _) in enumerate(aligned) if is_small]
            restored_by_idx: dict[int, np.ndarray] = {}
            if self.small_restore is not None and self.small_restore is self.restore:
                both = np.clip(self.restore(np.stack([inp for _, _, inp, _ in aligned])), 0.0, 1.0)
                for idx, res in enumerate(both):
                    restored_by_idx[idx] = res
            else:
                if large_indices:
                    res_large = np.clip(
                        self.restore(np.stack([aligned[i][2] for i in large_indices])), 0.0, 1.0
                    )
                    for idx, res in zip(large_indices, res_large, strict=True):
                        restored_by_idx[idx] = res
                if small_indices and self.small_restore is not None:
                    res_small = np.clip(
                        self.small_restore(np.stack([aligned[i][2] for i in small_indices])),
                        0.0,
                        1.0,
                    )
                    for idx, res in zip(small_indices, res_small, strict=True):
                        restored_by_idx[idx] = res
            taken: list = []
            for idx, (track, is_small, _inp, crop) in enumerate(aligned):
                result = restored_by_idx[idx]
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
                if is_small:
                    self.small_faces_restored += 1
        alive = {track.ident for track in self.tracker.tracks}
        for ident in [ident for ident in self._memory if ident not in alive]:
            del self._memory[ident]
        if out is None:
            return frame if frame.dtype == np.float32 else frame.astype(np.float32, copy=False)
        np.clip(out, 0.0, 1.0, out=out)
        return out
