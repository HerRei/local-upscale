"""Run a plan on a square of one photo: the preview patch.

The window shows what the ticked fixes and the upscale will do on a part of the open photo
before a job starts. The square runs through the job's own step functions, so what it shows
is what the job makes; its results are kept in memory per file, region and step prefix, so
a changed last step runs only itself.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Mapping
from contextlib import ExitStack
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

import localsr.core.steps as step_registry
from localsr.core.face_compositing import load_mask
from localsr.core.image_formats import is_fits_input, is_video_input
from localsr.core.image_io import ImageManager
from localsr.core.model_catalog import PHOTO_CATALOG_BY_ID
from localsr.core.output_writer import default_work_directory
from localsr.core.pipeline import ImagePipeline, PipelineStage, resolve_image_pipeline
from localsr.core.sharpen_steps import SHARPENING_STEPS, photo_noise
from localsr.core.steps import is_model_step_stage
from localsr.protocol.messages import (
    PatchCompleted,
    PatchStage,
    PatchStarted,
    WarningMessage,
    WorkerMessage,
)

PATCH_CACHE_BYTES = 128 * 1024 * 1024
# The decoded 8-bit pixels of the last photo a patch cut from (72 MB at 24 MP), so the next
# square of that photo does not decode it again. A photo of more pixels is decoded each time.
PATCH_SOURCE_BYTES = 96 * 1024 * 1024
_IDENTITY_CHUNK_BYTES = 4096
# DDColor looks at a 512 x 512 picture whatever it is given, so a bigger picture only costs
# time to reduce.
COLOUR_REDUCED_SIDE = 512
_COLOUR_PLANES_KEPT = 16
# DDColor costs about 0.9 GB while idle. It stays loaded between patches only where the device
# has room for it next to the models a job loads: a 16 GB Mac (11.8 GiB for the GPU) does, an
# 8 GB one (about 5 GiB) does not.
COLOUR_RESIDENT_MIN_TOTAL = 10 * 1024**3
COLOUR_RESIDENT_MIN_FREE = 2 * 1024**3
_GEOMETRIES_KEPT = 256
# Low light's analyses of whole photos (about 110 MB each at 12 MP): the open photo and the one
# before it.
_LOWLIGHT_ANALYSES_KEPT = 2
# Reflections' finished 768 px tiles (1.7 MB each), so a square moved inside a tile runs
# nothing: twice the 16 tiles of the largest grid.
_DEREFLECT_TILES_KEPT = 32
_REMOVE_FILLS_KEPT = 32
LOWLIGHT_STEP = "lowlight"
REMOVE_STEP = "remove"
RAW_DENOISE_STEP = "raw_denoise"

GENERATIVE_NOTE = "The Generative fill shows in the result, not in the preview."
NO_PAINT_NOTE = "No paint in this square."
ALPHA_NOTE = "This step changes transparency, which the preview patch cannot show."
TEXT_NOTE = "Text is found on the whole photo, which the preview patch does not see."
RAW_DENOISE_NOTE = "RAW denoise happens as the photo is opened, so it shows only after Start."


def _strength_of(chip: PipelineStage) -> float:
    from localsr.worker.image_job import stage_strength

    return stage_strength(chip)


def _file_fingerprint(path: str, size: int) -> bytes:
    """Bounded content digest so in-place rewrites invalidate even when stat times match."""
    digest = hashlib.blake2b(digest_size=16)
    with open(path, "rb") as handle:
        if size <= _IDENTITY_CHUNK_BYTES * 3:
            digest.update(handle.read())
        else:
            digest.update(handle.read(_IDENTITY_CHUNK_BYTES))
            handle.seek((size - _IDENTITY_CHUNK_BYTES) // 2)
            digest.update(handle.read(_IDENTITY_CHUNK_BYTES))
            handle.seek(size - _IDENTITY_CHUNK_BYTES)
            digest.update(handle.read(_IDENTITY_CHUNK_BYTES))
    return digest.digest()


def _file_identity(path: str) -> tuple:
    stat = os.stat(path)
    return (
        os.path.abspath(path),
        stat.st_dev,
        stat.st_ino,
        stat.st_size,
        stat.st_mtime_ns,
        stat.st_ctime_ns,
        _file_fingerprint(path, stat.st_size),
    )


def colour_may_stay_loaded(device: str) -> bool:
    """Whether this device has memory to keep the Colour model loaded between patches."""
    try:
        from localsr.core.hardware import get_memory_snapshot

        snapshot = get_memory_snapshot(device)
    except Exception:  # noqa: BLE001 - no reading means no reason to hold 0.9 GB
        return False
    return (
        snapshot["device_total_memory"] >= COLOUR_RESIDENT_MIN_TOTAL
        and snapshot["device_free_memory"] >= COLOUR_RESIDENT_MIN_FREE
    )


def release_resident_colour(engine: Any, cache: PatchCache | None) -> None:
    """Let go of the Colour model the patches kept: the patch was switched off."""
    if cache is None or cache.colour_model is None:
        return
    path, cache.colour_model = cache.colour_model, None
    engine.release_model(path)


def _model_identity(path: str) -> tuple:
    if not path:
        return ()
    try:
        stat = os.stat(path)
    except OSError:
        return (path,)
    return (os.path.abspath(path), stat.st_size, stat.st_mtime_ns)


@dataclass(frozen=True, slots=True)
class _Geometry:
    """Where the region sits in the picture and in its padded crop."""

    width: int
    height: int
    box: tuple[int, int, int, int]  # the padded crop, in source pixels
    offset: tuple[int, int]  # the region inside the crop
    size: tuple[int, int]  # the region, cut to the picture


@dataclass(frozen=True, slots=True)
class _Done:
    """One finished step: the padded picture the next step starts from, and the picture shown."""

    working: np.ndarray  # channels first, at the stage's working precision
    png: bytes
    width: int
    height: int
    seconds: float
    scale: int
    skipped: bool = False
    note: str = ""
    # The step's model did not run for it (Low light reused the photo's analysis).
    reused: bool = False

    @property
    def cost(self) -> int:
        return int(self.working.nbytes) + len(self.png)


class PatchCache:
    """Finished steps, 128 MB of them, oldest out first."""

    def __init__(self, budget: int = PATCH_CACHE_BYTES) -> None:
        self.budget = budget
        self.steps: OrderedDict[tuple, _Done] = OrderedDict()
        self.bytes = 0
        self.geometries: OrderedDict[tuple, _Geometry] = OrderedDict()
        self.sharpen_noise: OrderedDict[tuple, float] = OrderedDict()
        # (colour planes, picture width, picture height) per file and colour model.
        self.planes: OrderedDict[tuple, tuple[np.ndarray, int, int]] = OrderedDict()
        # Low light's analysis of the whole photo per file, model, device and the analysis size
        # it was made at.
        self.lowlight: OrderedDict[tuple, Any] = OrderedDict()
        # Reflections' results per file, model, tile and the tile's pixels (the job's own tiles).
        self.dereflect: OrderedDict[tuple, np.ndarray] = OrderedDict()
        # Remove objects' filled objects per file, mask file, method, object and input windows.
        self.remove_fills: OrderedDict[
            tuple, tuple[tuple[int, int, int, int], np.ndarray, np.ndarray]
        ] = OrderedDict()
        # The Colour model a patch left loaded in the engine, so the next photo does not load
        # it again. The engine owns the weights; jobs, the idle release and memory pressure
        # release them there, and this only says which model the patches keep.
        self.colour_model: str | None = None
        # The last photo's decoded pixels: ((file identity, frame, bit depth), source).
        self.source: tuple[tuple, _Source] | None = None
        # Loaded temporal video engine (FlashVSR / SeedVR2) kept warm while previewing frames.
        self.temporal_engine: tuple[tuple, Any] | None = None
        # Validated media bridge keyed by (selected path, mtime_ns, size) while previewing video.
        self.media_bridge: tuple[tuple, Any] | None = None

    def release_temporal(self) -> None:
        if self.temporal_engine is None:
            return
        _, engine = self.temporal_engine
        self.temporal_engine = None
        for method in ("close", "release"):
            fn = getattr(engine, method, None)
            if callable(fn):
                try:
                    fn()
                except Exception:  # noqa: BLE001
                    pass
                break

    def clear(self) -> None:
        self.release_temporal()
        self.media_bridge = None
        self.source = None
        self.steps.clear()
        self.geometries.clear()
        self.sharpen_noise.clear()
        self.planes.clear()
        self.lowlight.clear()
        self.dereflect.clear()
        self.remove_fills.clear()
        self.bytes = 0

    def get(self, key: tuple) -> _Done | None:
        done = self.steps.get(key)
        if done is not None:
            self.steps.move_to_end(key)
        return done

    def put(self, key: tuple, done: _Done) -> None:
        previous = self.steps.pop(key, None)
        if previous is not None:
            self.bytes -= previous.cost
        if done.cost > self.budget:
            return
        while self.steps and self.bytes + done.cost > self.budget:
            _, oldest = self.steps.popitem(last=False)
            self.bytes -= oldest.cost
        self.steps[key] = done
        self.bytes += done.cost

    def remember(self, store: OrderedDict, key: tuple, value: Any, limit: int) -> None:
        store[key] = value
        store.move_to_end(key)
        while len(store) > limit:
            store.popitem(last=False)


class _NullPreview:
    def submit(self, **_kwargs: Any) -> None:
        pass

    def flush(self) -> None:
        pass


class _NullProgress:
    """What a job's step functions report to; the patch reports its own steps."""

    def __init__(self, patch_id: str) -> None:
        self.job_id = patch_id
        self.preview = _NullPreview()

    def start(self, *_args: Any, **_kwargs: Any) -> None:
        pass

    def emit_start(self, *_args: Any, **_kwargs: Any) -> None:
        pass

    def complete(self, *_args: Any, **_kwargs: Any) -> None:
        pass

    def work_finished(self) -> None:
        pass

    def update(self, *_args: Any, **_kwargs: Any) -> None:
        pass

    def pieces(self, *_args: Any, **_kwargs: Any) -> None:
        pass

    def tile(self, *_args: Any, **_kwargs: Any) -> None:
        pass

    def region(self, *_args: Any, **_kwargs: Any) -> None:
        pass


class _StageProgress(_NullProgress):
    """Forwards tile/step progress from primary/Kandinsky steps to PatchStage messages."""

    def __init__(
        self,
        patch_id: str,
        index: int,
        count: int,
        emit: Callable[[WorkerMessage], None],
    ) -> None:
        super().__init__(patch_id)
        self._index = index
        self._count = count
        self._emit = emit
        self._last = (-1, -1)

    def update(self, completed: int = 0, total: int = 0, *_args: Any, **_kwargs: Any) -> None:
        try:
            done_i = max(0, int(completed))
            total_i = max(0, int(total))
        except (TypeError, ValueError):
            return
        if total_i <= 0:
            return
        pair = (min(done_i, total_i), total_i)
        if pair == self._last:
            return
        self._last = pair
        self._emit(
            PatchStage(
                patch_id=self.job_id,
                stage_index=self._index,
                stage_count=self._count,
                state="running",
                done=pair[0],
                total=pair[1],
            )
        )


class _Source:
    """The picture the patch cuts from. ``tensor`` is float32 (3, H, W), 0..1; a source that
    comes from the pixel cache holds only ``pixels`` (H, W, 3) uint8 and makes the tensor when
    a step asks for it, the same way the decoder does."""

    __slots__ = ("_tensor", "alpha", "pixels", "profile")

    def __init__(
        self,
        tensor: Any = None,
        alpha: Image.Image | None = None,
        profile: bytes | None = None,
        pixels: np.ndarray | None = None,
    ) -> None:
        self._tensor = tensor
        self.alpha = alpha
        self.profile = profile
        self.pixels = pixels

    @property
    def tensor(self) -> Any:
        if self._tensor is None:
            import torch

            assert self.pixels is not None
            self._tensor = torch.from_numpy(self.pixels.astype(np.float32) / 255.0).permute(2, 0, 1)
        return self._tensor

    def crop_uint8(self, left: int, top: int, right: int, bottom: int) -> np.ndarray:
        """The box as channels-first uint8, as ``_to_uint8`` of the tensor's slice gives it."""
        if self.pixels is not None:
            return np.ascontiguousarray(self.pixels[top:bottom, left:right].transpose(2, 0, 1))
        return _to_uint8(self.tensor[:, top:bottom, left:right])

    @property
    def width(self) -> int:
        if self.pixels is not None:
            return int(self.pixels.shape[1])
        return int(self.tensor.shape[-1])

    @property
    def height(self) -> int:
        if self.pixels is not None:
            return int(self.pixels.shape[0])
        return int(self.tensor.shape[-2])


def _video_needs_bridge(path: str) -> bool:
    from localsr.core.external_ffmpeg import plan_source

    return not plan_source(path, "mkv").video_decodable


def _video_window_plan(
    path: str,
    start_f: int,
    end_f: int,
    center_f: int,
    bridge: Any,
    cancel_event: threading.Event,
) -> tuple[float, float, float, float]:
    """Return ``(win_start, win_len, target_center_ts, approx_fps)`` using exact container
    packet/rational timing when headers are readable, falling back to ``external_timing``."""
    from fractions import Fraction

    import av

    from localsr.core import media_bridge

    av_err = getattr(av, "FFmpegError", None) or getattr(av, "AVError", OSError)
    rate: Fraction | None = None
    start_pts = Fraction(0)
    packet_stamps: list[Fraction] | None = None
    try:
        with av.open(str(path), options={"protocol_whitelist": "file"}) as container:
            if container.start_time is not None and container.start_time > 0:
                start_pts = Fraction(int(container.start_time), 1_000_000)
            if container.streams.video:
                stream = container.streams.video[0]
                raw_rate = stream.average_rate or stream.guessed_rate
                if raw_rate and raw_rate > 0:
                    rate = Fraction(int(raw_rate.numerator), int(raw_rate.denominator))
                if stream.start_time is not None and stream.time_base is not None:
                    v_start = Fraction(int(stream.start_time)) * Fraction(
                        int(stream.time_base.numerator), int(stream.time_base.denominator)
                    )
                    if v_start >= 0:
                        start_pts = v_start
                # For short/medium frame indices, demuxing packet timestamps without a decoder
                # resolves exact VFR/B-frame times without reading gigabytes on multi-hour files.
                if end_f <= 4096:
                    needed = end_f + 32
                    stamps: list[Fraction] = []
                    valid = True
                    for packet in container.demux(stream):
                        if cancel_event.is_set():
                            raise InterruptedError("Cancelled between preview steps.")
                        if packet.size == 0:
                            continue
                        if packet.pts is None or packet.time_base is None:
                            valid = False
                            break
                        tb = Fraction(
                            int(packet.time_base.numerator), int(packet.time_base.denominator)
                        )
                        stamps.append(Fraction(int(packet.pts)) * tb)
                        if len(stamps) >= needed:
                            break
                    if valid and stamps:
                        stamps.sort()
                        packet_stamps = stamps
    except InterruptedError:
        raise
    except (av_err, OSError, ValueError):
        pass

    if packet_stamps is not None and len(packet_stamps) > 0:
        step = (Fraction(1) / rate) if rate is not None else Fraction(1, 30)
        clamped_center = min(center_f, len(packet_stamps) - 1)
        first_idx = min(max(0, start_f - 1), len(packet_stamps) - 1)
        last_idx = min(len(packet_stamps) - 1, end_f + 1)
        win_start_f = max(Fraction(0), packet_stamps[first_idx] - step / 4)
        win_end_f = packet_stamps[last_idx] + step * 2
        win_len_f = max(step * 2, win_end_f - win_start_f)
        return (
            float(win_start_f),
            float(win_len_f),
            float(packet_stamps[clamped_center]),
            float(rate) if rate is not None else 30.0,
        )

    if rate is None:
        ext_fps, _dur = (
            media_bridge.external_timing(bridge, path) if bridge is not None else (0.0, 0.0)
        )
        fps_val = ext_fps if ext_fps > 0.0 else 30.0
        rate = Fraction(fps_val).limit_denominator(1_000_000)

    step = Fraction(1) / rate
    win_start_f = max(Fraction(0), start_pts + max(0, start_f - 1) * step)
    win_len_f = max(2 * step, (end_f - start_f + 3) * step)
    target_center_f = start_pts + center_f * step
    return float(win_start_f), float(win_len_f), float(target_center_f), float(rate)


def _resolve_patch_media_bridge(
    external_ffmpeg: str | None,
    cache: PatchCache | None,
) -> Any:
    from localsr.core import media_bridge

    selected = (external_ffmpeg or os.environ.get("LOCALSR_EXTERNAL_FFMPEG", "")).strip()
    stat_key: tuple[int, int] | None = None
    if selected:
        try:
            st = Path(selected).expanduser().stat()
            stat_key = (st.st_mtime_ns, st.st_size)
        except OSError:
            stat_key = None
    key = (selected, stat_key)
    if (
        cache is not None
        and cache.media_bridge is not None
        and cache.media_bridge[0] == key
        and (not selected or stat_key is not None)
    ):
        return cache.media_bridge[1]
    bridge = media_bridge.load_media_bridge(external_ffmpeg)
    if cache is not None and (not selected or stat_key is not None):
        cache.media_bridge = (key, bridge)
    return bridge


def _decode_video_window(
    path: str,
    start_frame: int,
    end_frame: int,
    center_frame: int,
    cancel_event: threading.Event,
    *,
    external_ffmpeg: str | None = None,
    cache: PatchCache | None = None,
) -> tuple[list[np.ndarray], int]:
    from localsr.core import media_bridge
    from localsr.core.video_io import decode_timed_frames

    start_f = max(0, int(start_frame))
    end_f = max(start_f, int(end_frame))
    center_f = min(max(start_f, int(center_frame)), end_f)

    if not _video_needs_bridge(path):
        decoded: list[np.ndarray] = []
        frames_iter = decode_timed_frames(
            path, start_f, end_f, cancel_event, hdr_mode="tone_map", decoder_threads=1
        )
        try:
            for item in frames_iter:
                if cancel_event.is_set():
                    raise InterruptedError("Cancelled between preview steps.")
                decoded.append(np.ascontiguousarray(np.asarray(item.rgb, dtype=np.uint8)))
        finally:
            frames_iter.close()
        if not decoded:
            raise ValueError("This video has no frame to preview.")
        return decoded, min(max(0, center_f - start_f), len(decoded) - 1)

    bridge = _resolve_patch_media_bridge(external_ffmpeg, cache)
    win_start, win_len, target_center_ts, fps = _video_window_plan(
        path, start_f, end_f, center_f, bridge, cancel_event
    )

    items: list[tuple[float, np.ndarray]] = []
    with media_bridge.decodable_source(
        path,
        ffmpeg=bridge,
        cancel_event=cancel_event,
        time_window=(win_start, win_len),
        include_audio=False,
    ) as (frame_src, _audio_src):
        frames_iter = decode_timed_frames(
            str(frame_src), 0, None, cancel_event, hdr_mode="tone_map", decoder_threads=1
        )
        try:
            for item in frames_iter:
                if cancel_event.is_set():
                    raise InterruptedError("Cancelled between preview steps.")
                items.append(
                    (
                        float(item.timestamp),
                        np.ascontiguousarray(np.asarray(item.rgb, dtype=np.uint8)),
                    )
                )
        finally:
            frames_iter.close()
    if not items:
        raise ValueError("This video has no frame to preview.")

    shift = (
        win_start
        if (items[0][0] < 0.05 and win_start > 1.0 and items[-1][0] < target_center_ts - 1.5 / fps)
        else 0.0
    )
    best_center = min(
        range(len(items)),
        key=lambda idx: abs((items[idx][0] + shift) - target_center_ts),
    )
    half_before = max(0, center_f - start_f)
    half_after = max(0, end_f - center_f)
    lo = max(0, best_center - half_before)
    hi = min(len(items), best_center + half_after + 1)
    window = [rgb for _ts, rgb in items[lo:hi]]
    return window, best_center - lo


def load_source(
    path: str,
    frame_index: int,
    cancel_event: threading.Event,
    *,
    bit_depth: int = 8,
    keep_pixels: bool = False,
    expected_source_file_identity: dict[str, int] | None = None,
    fits_stretch: str = "auto",
    external_ffmpeg: str | None = None,
    cache: PatchCache | None = None,
) -> _Source:
    """The picture the patch cuts from: the photo as a job decodes it, or a video's frame."""
    import torch

    if is_video_input(path):
        index = max(0, int(frame_index))
        frames, center_idx = _decode_video_window(
            path,
            index,
            index,
            index,
            cancel_event,
            external_ffmpeg=external_ffmpeg,
            cache=cache,
        )
        rgb = np.ascontiguousarray(frames[center_idx].transpose(2, 0, 1))
        return _Source(torch.from_numpy(rgb).float().div_(255.0))
    load_kw: dict[str, Any] = {"bit_depth": bit_depth, "keep_pixels": keep_pixels}
    if expected_source_file_identity is not None:
        load_kw["expected_source_file_identity"] = expected_source_file_identity
    if is_fits_input(path):
        load_kw["fits_stretch"] = fits_stretch
    image = ImageManager().load(path, **load_kw)
    return _Source(
        image["tensor"], image.get("alpha_image"), image.get("icc_profile"), image.get("pixels")
    )


def _geometry(source: _Source, region: Mapping[str, int], padding: int) -> _Geometry:
    width, height = source.width, source.height
    x, y = int(region["x"]), int(region["y"])
    if x >= width or y >= height:
        raise ValueError("The preview region is outside the picture.")
    region_width = min(int(region["width"]), width - x)
    region_height = min(int(region["height"]), height - y)
    left, top = max(0, x - padding), max(0, y - padding)
    right = min(width, x + region_width + padding)
    bottom = min(height, y + region_height + padding)
    return _Geometry(
        width,
        height,
        (left, top, right, bottom),
        (x - left, y - top),
        (region_width, region_height),
    )


def _to_uint8(tensor: Any) -> np.ndarray:
    return tensor.detach().cpu().clamp(0, 1).mul(255).round().byte().numpy()


def _to_image(working: np.ndarray) -> dict[str, Any]:
    import torch

    tensor = torch.from_numpy(working).float()
    if np.issubdtype(working.dtype, np.integer):
        tensor = tensor.div(65535.0 if working.dtype == np.uint16 else 255.0)
    return {"tensor": tensor}


def _encode_png(picture: np.ndarray) -> bytes:
    if picture.dtype != np.uint8:
        if picture.dtype == np.uint16:
            picture = np.rint(picture.astype(np.float32) * (255.0 / 65535.0)).astype(np.uint8)
        else:
            picture = np.rint(np.clip(picture, 0, 1) * 255.0).astype(np.uint8)
    encoded = io.BytesIO()
    Image.fromarray(np.ascontiguousarray(picture.transpose(1, 2, 0))).save(
        encoded, format="PNG", compress_level=1
    )
    return encoded.getvalue()


def _nearest_index(count: int, source_count: int, start: int, stop: int) -> np.ndarray:
    """The cell of a ``count``-long plane that each of the pixels ``start`` to ``stop`` of a
    ``source_count``-long picture reads: the cell torch's nearest resize gives it."""
    scale = np.float32(count) / np.float32(source_count)
    cells = np.floor(np.arange(start, stop, dtype=np.float32) * scale).astype(np.int64)
    return np.minimum(cells, count - 1)


def _blend_area(result: np.ndarray, source: np.ndarray, mask: np.ndarray) -> np.ndarray:
    """``mask * result + (1 - mask) * source`` for channels-first pictures of one size, in the
    result's own depth. ``mask`` (0..1, the area's pixels in the photo) is resized to the picture
    with the bilinear resampling a job uses."""
    if result.shape != source.shape:
        raise ValueError("A step that takes an area must not change the picture's size.")
    height, width = int(result.shape[1]), int(result.shape[2])
    if mask.shape != (height, width):
        mask = np.clip(
            np.asarray(
                Image.fromarray(np.ascontiguousarray(mask), mode="F").resize(
                    (width, height), Image.Resampling.BILINEAR
                ),
                dtype=np.float32,
            ),
            0.0,
            1.0,
        )

    def unit(pixels: np.ndarray) -> np.ndarray:
        if pixels.dtype == np.uint8:
            return pixels.astype(np.float32) / 255.0
        if pixels.dtype == np.uint16:
            return pixels.astype(np.float32) / 65535.0
        return pixels.astype(np.float32)

    mixed = mask[None] * unit(result) + (1.0 - mask[None]) * unit(source)
    if result.dtype == np.uint8:
        return np.rint(np.clip(mixed, 0.0, 1.0) * 255.0).astype(np.uint8)
    if result.dtype == np.uint16:
        return np.rint(np.clip(mixed, 0.0, 1.0) * 65535.0).astype(np.uint16)
    return mixed


class PatchStale(Exception):
    """A step needs Reflections' tiles, the engine no longer holds them and the request did
    not allow it to run them: the run ends there, answered stale."""


class PatchRunner:
    def __init__(
        self,
        *,
        engine: Any,
        model_adapter: Any,
        cancel_event: threading.Event,
        emit: Callable[[WorkerMessage], None],
        cache: PatchCache,
        verify_temporal_bundle: Callable[[str, str, str], Any] | None = None,
    ) -> None:
        from localsr.worker.image_job import ImageJobRunner

        self.engine = engine
        # (model_id, engine_kind, bundle_dir) -> the verified bundle folder; raises when the
        # bundle is not the catalog's. Without it a temporal preview loads nothing.
        self.verify_temporal_bundle = verify_temporal_bundle
        self.model_adapter = model_adapter
        self.cancel_event = cancel_event
        self.emit = emit
        self.cache = cache
        self._warnings: list[str] = []
        self.runner = ImageJobRunner(
            engine=engine,
            model_adapter=model_adapter,
            cancel_event=cancel_event,
            emit=self._collect,
            emit_preview=lambda _packet: None,
            patch_preview=True,
        )
        self.source: _Source | None = None
        self.expected_source_id: dict[str, int] | None = None
        self.external_ffmpeg: str | None = None
        self.may_run_tiles = True
        self.may_run_remove = True

    def _collect(self, message: WorkerMessage) -> None:
        # The only message a step function sends that matters here is the one that says a fix
        # was left out; the rest is the job's own progress, which the patch reports itself.
        if isinstance(message, WarningMessage):
            self._warnings.append(message.message)

    def _check_cancelled(self) -> None:
        if self.cancel_event.is_set():
            raise InterruptedError("Cancelled between preview steps.")

    def run(self, patch_id: str, data: Mapping[str, Any]) -> None:
        started_at = time.monotonic()
        self.emit(PatchStarted(patch_id=patch_id))
        raw_ffmpeg = data.get("external_ffmpeg")
        self.external_ffmpeg = (
            raw_ffmpeg.strip() if isinstance(raw_ffmpeg, str) and raw_ffmpeg.strip() else None
        )
        raw_stages = [item for item in data["stages"] if isinstance(item, dict)]
        if len(raw_stages) == 1 and raw_stages[0].get("kind") == "video_ai":
            try:
                self._run_temporal_video(patch_id, raw_stages[0], data, started_at)
            finally:
                self.external_ffmpeg = None
            return
        pipeline, chips = self._plan(data)
        stage_count = len(chips)
        job = self._job_data(data)
        self.bit_depth = int(job["output_bit_depth"])
        self.fits_stretch = str(data.get("fits_stretch") or "auto")
        path = str(data["image_path"])
        frame = int(data.get("frame_index", -1))
        region = data["region"]
        region_key = tuple(int(region[name]) for name in ("x", "y", "width", "height"))
        padding = int(data.get("padding", 32))
        self.may_run_tiles = bool(data.get("may_run_tiles", True))
        self.may_run_remove = bool(data.get("may_run_remove", True))
        raw_expected_id = data.get("expected_source_file_identity")
        expected_source_id: dict[str, int] | None = (
            dict(raw_expected_id) if isinstance(raw_expected_id, Mapping) else None
        )
        self.expected_source_id = expected_source_id
        identity = _file_identity(path)
        expected_id_key = tuple(sorted(expected_source_id.items())) if expected_source_id else None
        base_key = (
            identity,
            expected_id_key,
            frame,
            region_key,
            padding,
            self.bit_depth,
            *((self.fits_stretch,) if is_fits_input(path) else ()),
            *((self.external_ffmpeg or "",) if is_video_input(path) else ()),
            job["tile_size"],
            job["halo"],
            job["safe_memory"],
            job["neural_engine"],
        )
        keys = [self._stage_key(chip, job, pipeline) for chip in chips]
        # A fix with a strength below 1 also keeps its whole result under a key without the
        # strength, so a new strength mixes that result again and the model does not run.
        whole_keys = [self._stage_key(chip, job, pipeline, whole=True) for chip in chips]

        finished: list[_Done] = []
        for index in range(stage_count):
            done = self.cache.get((*base_key, tuple(keys[: index + 1])))
            if done is None:
                break
            finished.append(done)
            self._announce(patch_id, index, stage_count, done, cached=True)

        self.source = None
        geometry_key = base_key
        try:
            self.engine.neural_engine_enabled = bool(job.get("neural_engine", True))
            self.engine.status_callback = None
            self.model_adapter.status_callback = None
            self.model_adapter.cancel_event = self.cancel_event
            self.runner._take_engine_notes()
            keep = {chip.model_path for chip in chips if chip is not None and chip.model_path}
            for chip in chips:
                if chip is not None and chip.model_path:
                    photo_entry = PHOTO_CATALOG_BY_ID.get(chip.model_id)
                    if photo_entry is not None and photo_entry.engine_kind == "steppe":
                        keep.add(f"{chip.model_path}:{chip.model_id}")
                        try:
                            keep.add(f"{Path(chip.model_path).resolve()}:{chip.model_id}")
                        except OSError:
                            pass
            if self.cache.colour_model is not None:
                keep.add(self.cache.colour_model)
            self.engine.release_models_except(keep)
            geometry = self.cache.geometries.get(geometry_key)
            if len(finished) < stage_count and (not finished or geometry is None):
                source = self._load(path, frame, expected_source_id)
                geometry = _geometry(source, region, padding)
                self.cache.remember(self.cache.geometries, geometry_key, geometry, _GEOMETRIES_KEPT)
            for index in range(len(finished), stage_count):
                self._check_cancelled()
                chip = chips[index]
                if finished:
                    working, scale = finished[-1].working, finished[-1].scale
                else:
                    assert geometry is not None and self.source is not None
                    left, top, right, bottom = geometry.box
                    if self.bit_depth == 16:
                        working = self.source.tensor[:, top:bottom, left:right].numpy()
                    else:
                        working = self.source.crop_uint8(left, top, right, bottom)
                    scale = 1
                assert geometry is not None
                strength = _strength_of(chip)
                ran = True
                if strength <= 0 and chip is not None and chip.step_id in SHARPENING_STEPS:
                    done = self._finish(working, scale, geometry, 0.0)
                    ran = False
                elif strength < 1.0 or (chip is not None and chip.step_id in SHARPENING_STEPS):
                    whole_key = (*base_key, (*keys[:index], whole_keys[index]))
                    whole = self.cache.get(whole_key)
                    ran = whole is None
                    if whole is None:
                        whole = self._run_one(
                            (patch_id, index, stage_count),
                            chip,
                            pipeline,
                            job,
                            working,
                            scale,
                            geometry,
                            (identity, frame, path),
                            whole=True,
                        )
                        self.cache.put(whole_key, whole)
                    done = (
                        whole
                        if strength >= 1.0
                        else self._remix(whole, working, strength, geometry)
                    )
                else:
                    done = self._run_one(
                        (patch_id, index, stage_count),
                        chip,
                        pipeline,
                        job,
                        working,
                        scale,
                        geometry,
                        (identity, frame, path),
                    )
                self.cache.put((*base_key, tuple(keys[: index + 1])), done)
                finished.append(done)
                self._announce(patch_id, index, stage_count, done, cached=not ran or done.reused)
        except PatchStale:
            self.emit(
                PatchCompleted(
                    patch_id=patch_id, elapsed_seconds=time.monotonic() - started_at, stale=True
                )
            )
            return
        finally:
            self.source = None
            self.expected_source_id = None
            self.external_ffmpeg = None
        self.emit(PatchCompleted(patch_id=patch_id, elapsed_seconds=time.monotonic() - started_at))

    def _announce(
        self, patch_id: str, index: int, count: int, done: _Done, *, cached: bool
    ) -> None:
        if done.skipped:
            self.emit(
                PatchStage(
                    patch_id=patch_id,
                    stage_index=index,
                    stage_count=count,
                    state="skipped",
                    note=done.note,
                )
            )
            return
        self.emit(
            PatchStage(
                patch_id=patch_id,
                stage_index=index,
                stage_count=count,
                state="done",
                png_base64=base64.b64encode(done.png).decode("ascii"),
                width=done.width,
                height=done.height,
                elapsed_seconds=done.seconds,
                cached=cached,
                note=done.note,
            )
        )

    def _load(
        self,
        path: str,
        frame: int,
        expected_source_file_identity: dict[str, int] | None = None,
    ) -> _Source:
        if self.source is None:
            expected = (
                expected_source_file_identity
                if expected_source_file_identity is not None
                else getattr(self, "expected_source_id", None)
            )
            self.source = self._decode(path, frame, expected)
        return self.source

    def _decode(
        self,
        path: str,
        frame: int,
        expected_source_file_identity: dict[str, int] | None = None,
    ) -> _Source:
        """The photo's pixels: kept from the last patch while the file is the one that was
        decoded (same place, size, change times, file number and sampled bytes), decoded again
        otherwise. A video's frame is never kept."""
        if is_video_input(path):
            return load_source(
                path,
                frame,
                self.cancel_event,
                bit_depth=self.bit_depth,
                external_ffmpeg=getattr(self, "external_ffmpeg", None),
                cache=self.cache,
            )
        expected_id_key = (
            tuple(sorted(expected_source_file_identity.items()))
            if expected_source_file_identity
            else None
        )
        key = (
            _file_identity(path),
            expected_id_key,
            frame,
            self.bit_depth,
            *((getattr(self, "fits_stretch", "auto"),) if is_fits_input(path) else ()),
        )
        kept = self.cache.source
        if kept is not None:
            if kept[0] == key:
                return _Source(None, kept[1].alpha, kept[1].profile, kept[1].pixels)
            self.cache.source = None
        load_kw: dict[str, Any] = {"bit_depth": self.bit_depth, "keep_pixels": True}
        if expected_source_file_identity is not None:
            load_kw["expected_source_file_identity"] = expected_source_file_identity
        if is_fits_input(path):
            load_kw["fits_stretch"] = getattr(self, "fits_stretch", "auto")
        source = load_source(path, frame, self.cancel_event, **load_kw)
        if source.pixels is not None and source.pixels.nbytes <= PATCH_SOURCE_BYTES:
            self.cache.source = (key, _Source(None, source.alpha, source.profile, source.pixels))
        return source

    @staticmethod
    def _job_data(data: Mapping[str, Any]) -> dict[str, Any]:
        """The fields the job's step functions read. The output is never written, but the
        disk check of the upscaler reads where a job would have put it."""
        work = str(default_work_directory())
        return {
            "device": data["device"],
            "precision": data["precision"],
            "tile_size": int(data["tile_size"]),
            "halo": int(data["halo"]),
            "safe_memory": bool(data["safe_memory"]),
            "neural_engine": bool(data.get("neural_engine", True)),
            "output_scale": data.get("output_scale"),
            "output_bit_depth": int(data.get("output_bit_depth") or 8),
            "output_format": "png",
            "output_path": os.path.join(work, "patch.png"),
            "output_temporary_directory": work,
        }

    @staticmethod
    def _plan(data: Mapping[str, Any]) -> tuple[ImagePipeline, list[PipelineStage]]:
        """The stages a job would resolve, and one entry per chip."""
        raw = [item for item in data["stages"] if isinstance(item, dict)]
        if not raw:
            raise ValueError("The preview has no step to run.")
        has_primary = False
        primary_path = ""
        for matches in (
            lambda item: item.get("role") == "primary",
            lambda item: item.get("kind") == "upscale",
            lambda item: item.get("kind") == "restore" and not item.get("role"),
        ):
            found = next((item for item in raw if matches(item)), None)
            if found is not None:
                has_primary = True
                primary_path = str(found.get("model_path") or "")
                break
        pipeline = resolve_image_pipeline(
            raw_stages=raw,
            model_path=primary_path,
            output_scale=data.get("output_scale") if has_primary else 1,
        )
        return pipeline, list(pipeline.stages)

    @staticmethod
    def _stage_key(
        chip: PipelineStage,
        job: Mapping[str, Any],
        pipeline: ImagePipeline,
        *,
        whole: bool = False,
    ) -> tuple:
        """What a finished step is cached under; ``whole`` leaves the strength out."""
        params = {k: v for k, v in chip.params.items() if not (whole and k == "strength")}
        return (
            chip.kind,
            chip.step_id,
            chip.fix,
            chip.model_id,
            _model_identity(chip.model_path),
            json.dumps(params, sort_keys=True, default=str),
            (chip.mask_path, _model_identity(chip.mask_path)) if chip.mask_path else None,
            job["device"],
            job["precision"],
            job["output_scale"] if chip is pipeline.primary else None,
        )

    def _run_one(
        self,
        position: tuple[str, int, int],
        chip: PipelineStage,
        pipeline: ImagePipeline,
        job: dict[str, Any],
        working: np.ndarray,
        scale: int,
        geometry: _Geometry,
        source: tuple[tuple, int, str],
        *,
        whole: bool = False,
    ) -> _Done:
        """Run one step. With ``whole`` a fix runs at full strength, whatever it asks for."""
        patch_id, index, count = position
        identity, frame, path = source
        skip_note = self._skip_reason(chip)
        if skip_note:
            return self._finish(working, scale, geometry, 0.0, skipped=True, note=skip_note)
        area = step_registry.STEPS_BY_ID.get(chip.step_id)
        if chip.mask_path and area is not None and not area.requires_mask:
            return self._run_area(
                position, chip, pipeline, job, working, scale, geometry, source, whole=whole
            )
        if chip.step_id == REMOVE_STEP:
            return self._run_remove(position, chip, working, scale, geometry, source)
        self.emit(
            PatchStage(patch_id=patch_id, stage_index=index, stage_count=count, state="running")
        )
        started_at = time.monotonic()
        self._warnings.clear()
        is_primary = pipeline.primary is not None and chip is pipeline.primary
        if whole and ("strength" in chip.params or chip.step_id == "sharpen"):
            params = {k: v for k, v in chip.params.items() if k != "strength"}
            if chip.step_id == "sharpen":
                params["strength"] = 1.0
            stripped = replace(chip, params=params)
            pipeline = ImagePipeline(
                tuple(stripped if item is chip else item for item in pipeline.stages),
                pipeline.primary_index,
            )
            chip = stripped
        step = step_registry.STEPS_BY_ID.get(chip.step_id)
        # Before the checkpoint is inspected: Dust & scratches runs its own model (ONNX).
        if step is not None and step.requires_mask and chip.mask_path:
            return self._run_masked(position, chip, job, working, scale, geometry, started_at)
        if step is not None and step.native_bundle:
            result, reused = self._dereflect(chip, working, geometry, job, source)
            done = self._finish(result, scale, geometry, time.monotonic() - started_at)
            return replace(done, reused=reused)
        # The main model's runner verifies the bundle before loading it.
        bundle = chip.model_id in PHOTO_CATALOG_BY_ID
        info = (
            self.model_adapter.inspect(chip.model_path) if chip.model_path and not bundle else None
        )
        brings_model = step is not None and is_model_step_stage(step)
        if chip.step_id == LOWLIGHT_STEP and info is not None:
            result, reused = self._lowlight(chip, info, working, scale, geometry, job, source)
            done = self._finish(result, scale, geometry, time.monotonic() - started_at)
            return replace(done, reused=reused)
        if info is not None and info.architecture == "DDColor" and not brings_model:
            result = self._colour(chip, info, working, geometry, job, identity, frame, path)
            result_scale = scale
        elif is_primary:
            result, result_scale = self._primary(
                chip,
                pipeline,
                working,
                scale,
                job,
                geometry=geometry,
                source=source,
                position=position,
            )
        else:
            input_image = _to_image(working)
            stage_job = job
            if chip.step_id in SHARPENING_STEPS:
                input_image.update(
                    self._finish_context(chip, pipeline, job, working, scale, geometry, source)
                )
                stage_job = {**job, "output_scale": scale}
            image = self.runner._run_stage(
                input_image,
                chip,
                index,
                stage_job,
                _NullProgress(patch_id),
                [],
                make_preview=False,
            )
            result = self._working_pixels(image["tensor"], finish=chip.step_id in SHARPENING_STEPS)
            result_scale = scale
            if self._warnings:
                return self._finish(
                    working, scale, geometry, 0.0, skipped=True, note=self._warnings[0]
                )
        return self._finish(result, result_scale, geometry, time.monotonic() - started_at)

    def _working_pixels(self, tensor: Any, *, finish: bool = False) -> np.ndarray:
        return (
            tensor.detach().cpu().float().numpy()
            if self.bit_depth == 16 or finish
            else _to_uint8(tensor)
        )

    def _finish_context(
        self,
        chip: PipelineStage,
        pipeline: ImagePipeline,
        job: dict[str, Any],
        working: np.ndarray,
        scale: int,
        geometry: _Geometry,
        source: tuple[tuple, int, str],
    ) -> dict[str, Any]:
        from localsr.worker.image_job import _alpha_plane, finish_alpha, finish_weights

        identity, frame, path = source
        photo = self._load(path, frame)
        width, height = geometry.width * scale, geometry.height * scale
        alpha = None
        if photo.alpha is not None:
            left, top, right, bottom = (edge * scale for edge in geometry.box)
            alpha = _alpha_plane(photo.alpha, width, height)[top:bottom, left:right]
        context = {
            "finish_dimensions": (width, height),
            "finish_alpha": alpha,
            "icc_profile": photo.profile,
        }
        if chip.step_id == "sharpen":
            before = pipeline.stages[
                : next(
                    index
                    for index, stage in enumerate(pipeline.stages)
                    if stage.step_id == "sharpen"
                )
            ]
            # Avoid running neural-network upscale/restoration prefixes across the whole
            # multi-megapixel frame just to measure scalar noise for a single preview square.
            model_prefix = any(
                stage is pipeline.primary
                or bool(stage.model_path)
                or stage.model_id in PHOTO_CATALOG_BY_ID
                for stage in before
            )
            key = (
                identity,
                frame,
                geometry.box if model_prefix else None,
                self.bit_depth,
                scale,
                job["tile_size"],
                job["halo"],
                job["safe_memory"],
                job["neural_engine"],
                tuple(self._stage_key(stage, job, pipeline) for stage in before),
            )
            noise = self.cache.sharpen_noise.get(key)
            if noise is None:
                if model_prefix:
                    crop_image = _to_image(working)
                    noise = photo_noise(
                        crop_image["tensor"],
                        alpha,
                        finish_weights(crop_image, self.bit_depth),
                    )
                else:
                    image = self._finish_input(photo, before, pipeline, job, scale)
                    noise = photo_noise(
                        image["tensor"], finish_alpha(image), finish_weights(image, self.bit_depth)
                    )
                self.cache.remember(self.cache.sharpen_noise, key, noise, _GEOMETRIES_KEPT)
            context["finish_noise"] = noise
        return context

    def _finish_input(
        self,
        photo: _Source,
        before: tuple[PipelineStage, ...],
        pipeline: ImagePipeline,
        job: dict[str, Any],
        scale: int,
    ) -> dict[str, Any]:
        """Render the whole prefix once for Natural sharpen's noise measurement."""
        from localsr.worker.image_job import final_scale_pixels, writer_image

        image = {"tensor": photo.tensor, "alpha_image": photo.alpha, "icc_profile": photo.profile}
        progress = _NullProgress("")
        for index, stage in enumerate(before):
            self._check_cancelled()
            if self._skip_reason(stage):
                continue
            if stage is pipeline.primary:
                with ExitStack() as resources:
                    writer, info = self.runner._primary(image, pipeline, job, progress, resources)
                    pixels = final_scale_pixels(np.asarray(writer.get_array()), info.scale, scale)
                    image = writer_image(image, pixels)
            else:
                image = self.runner._run_stage(
                    image,
                    stage,
                    index,
                    {**job, "output_scale": scale},
                    progress,
                    [],
                    make_preview=False,
                )
        return image

    def _run_area(
        self,
        position: tuple[str, int, int],
        chip: PipelineStage,
        pipeline: ImagePipeline,
        job: dict[str, Any],
        working: np.ndarray,
        scale: int,
        geometry: _Geometry,
        source: tuple[tuple, int, str],
        *,
        whole: bool,
    ) -> _Done:
        """A step that works on an area of the photo: the step runs on the whole padded square and
        the picture it started from is mixed back by the host's mask, cut to the same square.

        A job blends once after the step, ``mask * result + (1 - mask) * input``; here the mask is
        the part of the photo's mask under the square, resized to the step's picture as a job
        resizes it. A strength mixes the whole result afterwards, which gives the job's pixels
        because both mixes are linear."""
        started_at = time.monotonic()
        assert chip.mask_path is not None
        plain = replace(chip, mask_path=None)
        stripped = ImagePipeline(
            tuple(plain if item is chip else item for item in pipeline.stages),
            pipeline.primary_index,
        )
        done = self._run_one(
            position, plain, stripped, job, working, scale, geometry, source, whole=whole
        )
        if done.skipped:
            return done
        left, top, right, bottom = geometry.box
        mask = load_mask(chip.mask_path, geometry.width, geometry.height)[top:bottom, left:right]
        picture = _blend_area(done.working, working, mask)
        return replace(
            self._finish(picture, done.scale, geometry, time.monotonic() - started_at),
            reused=done.reused,
        )

    def _run_masked(
        self,
        position: tuple[str, int, int],
        chip: PipelineStage,
        job: dict[str, Any],
        working: np.ndarray,
        scale: int,
        geometry: _Geometry,
        started_at: float,
    ) -> _Done:
        """Run a step that needs paint with its mask cut to the padded region.

        The host draws the mask at the photo's size; the patch's picture is the padded crop, so
        the same part of the mask is written next to the patch and the step reads that file.
        """
        patch_id, index, _count = position
        left, top, right, bottom = geometry.box
        whole = load_mask(chip.mask_path or "", geometry.width, geometry.height)
        part = np.ascontiguousarray(whole[top:bottom, left:right])
        work = default_work_directory()
        work.mkdir(parents=True, exist_ok=True)
        cut = work / f"patch-mask-{os.getpid()}-{threading.get_ident()}.png"
        Image.fromarray(np.rint(part * 255.0).astype(np.uint8)).save(cut)
        try:
            image = self.runner._run_stage(
                _to_image(working),
                replace(chip, mask_path=str(cut)),
                index,
                job,
                _NullProgress(patch_id),
                [],
            )
        finally:
            cut.unlink(missing_ok=True)
        return self._finish(
            self._working_pixels(image["tensor"]), scale, geometry, time.monotonic() - started_at
        )

    def _remix(
        self, whole: _Done, working: np.ndarray, strength: float, geometry: _Geometry
    ) -> _Done:
        """The fix's whole result mixed with the picture it started from, as a job mixes it."""
        if whole.skipped:
            return whole
        from localsr.worker.image_job import apply_strength

        mixed = apply_strength(strength, _to_image(working)["tensor"], whole.working)
        return self._finish(np.ascontiguousarray(mixed), whole.scale, geometry, whole.seconds)

    @staticmethod
    def _skip_reason(chip: PipelineStage) -> str:
        step = step_registry.STEPS_BY_ID.get(chip.step_id)
        if step is not None and step.mask_edits_detection:
            return TEXT_NOTE
        if step is not None and step.output_alpha:
            return ALPHA_NOTE
        if step is not None and step.id == RAW_DENOISE_STEP:
            return RAW_DENOISE_NOTE
        return ""

    @staticmethod
    def _finish(
        working: np.ndarray,
        scale: int,
        geometry: _Geometry,
        seconds: float,
        *,
        skipped: bool = False,
        note: str = "",
    ) -> _Done:
        """Cut the padding off, as many pixels as the picture has grown, for the picture shown."""
        offset_x, offset_y = geometry.offset
        width, height = geometry.size
        picture = working[
            :,
            offset_y * scale : (offset_y + height) * scale,
            offset_x * scale : (offset_x + width) * scale,
        ]
        return _Done(
            working=working,
            png=b"" if skipped else _encode_png(picture),
            width=int(picture.shape[2]),
            height=int(picture.shape[1]),
            seconds=seconds,
            scale=scale,
            skipped=skipped,
            note=note,
        )

    def _primary(
        self,
        chip: PipelineStage,
        pipeline: ImagePipeline,
        working: np.ndarray,
        scale: int,
        job: Mapping[str, Any],
        *,
        geometry: _Geometry | None = None,
        source: tuple[tuple, int, str] | None = None,
        position: tuple[str, int, int] | None = None,
    ) -> tuple[np.ndarray, int]:
        progress: _NullProgress = (
            _StageProgress(position[0], position[1], position[2], self.emit)
            if position is not None
            else _NullProgress("")
        )
        primary_image = _to_image(working)
        if geometry is not None and source is not None:
            photo = self.source if self.source is not None else self._load(source[2], source[1])
            if photo.alpha is not None:
                alpha_crop = photo.alpha.crop(geometry.box)
                h, w = int(working.shape[1]), int(working.shape[2])
                if alpha_crop.size != (w, h):
                    alpha_crop = alpha_crop.resize((w, h), Image.Resampling.BILINEAR)
                primary_image["alpha_image"] = alpha_crop
        with ExitStack() as resources:
            writer, info = self.runner._primary(primary_image, pipeline, job, progress, resources)
            pixels = np.array(writer.get_array(), copy=True)
        final = int(job.get("output_scale") or info.scale)
        from localsr.worker.image_job import final_scale_pixels

        return final_scale_pixels(pixels, info.scale, final), scale * final

    def _run_temporal_video(
        self,
        patch_id: str,
        stage: Mapping[str, Any],
        data: Mapping[str, Any],
        started_at: float,
    ) -> None:
        """Preview one square of any video frame through FlashVSR or SeedVR2."""
        from localsr.core.video_engines import resolve_video_engine

        job = self._job_data(data)
        self.bit_depth = 8
        path = str(data["image_path"])
        frame = max(0, int(data.get("frame_index", 0)))
        region = data["region"]
        region_key = tuple(int(region[name]) for name in ("x", "y", "width", "height"))
        padding = int(data.get("padding", 32))
        params = stage.get("params") if isinstance(stage.get("params"), Mapping) else {}
        engine_kind = str(params.get("engine_kind") or "")
        model_id = str(stage.get("model_id") or "")
        bundle_dir = str(stage.get("model_path") or "")
        target_resolution = int(params.get("target_resolution") or 0)
        frame_count = int(params.get("frame_count") or 0)
        identity = _file_identity(path)
        cache_key = (
            "video_ai",
            identity,
            frame,
            region_key,
            padding,
            engine_kind,
            model_id,
            bundle_dir,
            target_resolution,
            job["device"],
            job["precision"],
            job["output_scale"],
            self.external_ffmpeg or "",
        )
        cached = self.cache.get(cache_key)
        if cached is not None:
            self._announce(patch_id, 0, 1, cached, cached=True)
            self.emit(
                PatchCompleted(patch_id=patch_id, elapsed_seconds=time.monotonic() - started_at)
            )
            return

        self.emit(PatchStage(patch_id=patch_id, stage_index=0, stage_count=1, state="running"))
        step_started = time.monotonic()

        engine_key = (engine_kind, model_id, bundle_dir, str(job["device"]), str(job["precision"]))
        engine_cached = (
            self.cache.temporal_engine is not None and self.cache.temporal_engine[0] == engine_key
        )
        load_dir = bundle_dir
        if not engine_cached:
            # A full job hash-checks the bundle before it loads it (stamp-cached, so only the
            # first check reads the files); the preview loads the same files, so it does too.
            if self.verify_temporal_bundle is None:
                raise ValueError("The preview cannot check this video model's files.")
            load_dir = str(self.verify_temporal_bundle(model_id, engine_kind, bundle_dir))

        # Decode a small 5-frame temporal window centered on `frame` for fast, true temporal context.
        start_f = max(0, frame - 2)
        end_f = frame + 2
        if frame_count > 0:
            end_f = min(frame_count - 1, end_f)
            start_f = min(start_f, end_f)
        decoded, center_idx = _decode_video_window(
            path,
            start_f,
            end_f,
            frame,
            self.cancel_event,
            external_ffmpeg=self.external_ffmpeg,
            cache=self.cache,
        )
        src_h, src_w = int(decoded[0].shape[0]), int(decoded[0].shape[1])
        dummy_source = _Source(pixels=decoded[center_idx])
        geometry = _geometry(dummy_source, region, padding)
        left, top, right, bottom = geometry.box
        crop_w = right - left
        crop_h = bottom - top
        cropped_frames = [np.ascontiguousarray(frm[top:bottom, left:right]) for frm in decoded]

        src_short = max(1, min(src_w, src_h))
        if target_resolution > 0:
            ratio = float(target_resolution) / float(src_short)
        else:
            ratio = float(job.get("output_scale") or 1)
        ratio = max(1.0, min(4.0, ratio))
        crop_short = max(1, min(crop_w, crop_h))
        crop_res = max(64, int(round(crop_short * ratio)))
        crop_output_size = (
            max(64, int(round(crop_w * ratio))),
            max(64, int(round(crop_h * ratio))),
        )
        if engine_kind == "seedvr2":
            engine_key = (*engine_key, crop_output_size)
            engine_cached = (
                self.cache.temporal_engine is not None
                and self.cache.temporal_engine[0] == engine_key
            )

        if engine_cached and self.cache.temporal_engine is not None:
            engine = self.cache.temporal_engine[1]
        else:
            self.cache.release_temporal()
            self.engine.release_models_except(set())
            factory = resolve_video_engine(engine_kind)
            if factory is None:
                raise ValueError(f"Video AI engine '{engine_kind}' is unavailable.")
            extra_kwargs = {"output_size": crop_output_size} if engine_kind == "seedvr2" else {}
            engine = factory(
                load_dir,
                str(job["device"]),
                str(job["precision"]),
                model_id=model_id,
                **extra_kwargs,
            )
            self.cache.temporal_engine = (engine_key, engine)

        def on_progress(_stage: str, completed: int = 0, total: int = 0) -> None:
            self._check_cancelled()
            if total and int(total) > 0:
                self.emit(
                    PatchStage(
                        patch_id=patch_id,
                        stage_index=0,
                        stage_count=1,
                        state="running",
                        done=min(max(0, int(completed)), int(total)),
                        total=int(total),
                    )
                )

        self._check_cancelled()
        enhanced = engine.process_frames(
            cropped_frames,
            resolution=crop_res,
            batch_size=len(cropped_frames),
            temporal_overlap=0,
            seed=42,
            cancel_event=self.cancel_event,
            progress_callback=on_progress,
        )
        if not enhanced:
            raise ValueError("Video AI returned no frames for the preview.")
        center_out = np.ascontiguousarray(enhanced[min(center_idx, len(enhanced) - 1)])
        out_h, out_w = int(center_out.shape[0]), int(center_out.shape[1])

        offset_x, offset_y = geometry.offset
        reg_w, reg_h = geometry.size
        sx = out_w / float(max(1, crop_w))
        sy = out_h / float(max(1, crop_h))
        x0 = max(0, min(out_w - 1, int(round(offset_x * sx))))
        y0 = max(0, min(out_h - 1, int(round(offset_y * sy))))
        x1 = max(x0 + 1, min(out_w, int(round((offset_x + reg_w) * sx))))
        y1 = max(y0 + 1, min(out_h, int(round((offset_y + reg_h) * sy))))
        cut_hwc = np.ascontiguousarray(center_out[y0:y1, x0:x1])
        cut_chw = np.ascontiguousarray(cut_hwc.transpose(2, 0, 1))

        done = _Done(
            working=cut_chw,
            png=_encode_png(cut_chw),
            width=int(cut_chw.shape[2]),
            height=int(cut_chw.shape[1]),
            seconds=time.monotonic() - step_started,
            scale=max(1, int(round(ratio))),
        )
        self.cache.put(cache_key, done)
        self._announce(patch_id, 0, 1, done, cached=False)
        self.emit(PatchCompleted(patch_id=patch_id, elapsed_seconds=time.monotonic() - started_at))

    def _colour(
        self,
        chip: PipelineStage,
        info: Any,
        working: np.ndarray,
        geometry: _Geometry,
        job: Mapping[str, Any],
        identity: tuple,
        frame: int,
        path: str,
    ) -> np.ndarray:
        """Colour the padded crop with colours guessed from the whole picture.

        A tight crop changes the model's guess, so the planes come from the whole picture
        reduced; they are kept per file and model, and moving the patch reuses them.
        """
        from localsr.image_models.ddcolor.engine import lab_to_rgb, rgb_to_lab

        key = (identity, frame, _model_identity(chip.model_path), job["device"], job["precision"])
        planes = self.cache.planes.get(key)
        if planes is None:
            planes = self._colour_planes(chip, info, job, path, frame)
            self.cache.remember(self.cache.planes, key, planes, _COLOUR_PLANES_KEPT)
        ab, width, height = planes
        left, top, right, bottom = geometry.box
        rows = _nearest_index(ab.shape[1], height, top, bottom)
        columns = _nearest_index(ab.shape[2], width, left, right)
        crop_ab = ab[:, rows][:, :, columns].transpose(1, 2, 0)
        rgb = _to_image(working)["tensor"].permute(1, 2, 0).numpy()
        lightness = rgb_to_lab(rgb)[:, :, :1]
        coloured = lab_to_rgb(np.concatenate((lightness, crop_ab), axis=-1))
        if self.bit_depth == 8:
            coloured = np.rint(coloured * 255.0).clip(0, 255).astype(np.uint8)
        return np.ascontiguousarray(coloured.transpose(2, 0, 1))

    def _dereflect(
        self,
        chip: PipelineStage,
        working: np.ndarray,
        geometry: _Geometry,
        job: Mapping[str, Any],
        source: tuple[tuple, int, str],
    ) -> tuple[np.ndarray, bool]:
        """Reflections on the square as the job makes it there: the job's tiles over the whole
        photo (with the steps before it on the square), the ones the padded square touches run
        whole and blended as in the job. Finished tiles are kept per file, model, tile and the
        tile's pixels, so a square moved inside them runs nothing; True when none ran."""
        from localsr.core import dereflect

        identity, frame, path = source
        picture = self._load(path, frame).tensor.permute(1, 2, 0).numpy().astype(np.float32)
        left, top, right, bottom = geometry.box
        picture[top:bottom, left:right] = _to_image(working)["tensor"].permute(1, 2, 0).numpy()
        grid = dereflect.tile_grid(geometry.width, geometry.height)
        sx, sy = grid.width / geometry.width, grid.height / geometry.height
        region = (
            int(left * sx),
            int(top * sy),
            min(grid.width, -(-right * grid.width // geometry.width)),
            min(grid.height, -(-bottom * grid.height // geometry.height)),
        )
        work = dereflect.working_picture(picture, grid)
        model = (chip.model_id, _model_identity(chip.model_path))
        outputs: dict[int, np.ndarray] = {}
        todo: list[tuple[int, np.ndarray]] = []
        keys: dict[int, tuple] = {}
        inputs: dict[int, np.ndarray] = {}
        for index in dereflect.tiles_touching(grid, region):
            tile = dereflect.tile_input(work, grid.tiles[index])
            inputs[index] = tile
            keys[index] = (identity, frame, *model, index, hashlib.sha1(tile).hexdigest())
            found = self.cache.dereflect.get(keys[index])
            if found is None:
                todo.append((index, tile))
            else:
                self.cache.dereflect.move_to_end(keys[index])
                outputs[index] = found
        if todo and not self.may_run_tiles:
            # The host believed the engine still held these tiles (the idle release and a job
            # drop them without a message): running them takes minutes, which only a click on
            # Update preview or the Always setting allows.
            raise PatchStale
        if todo:
            from localsr.worker.image_job import release_for_native_runtime

            # As in a job: the runtime runs with none of the engine's models beside it, the
            # Colour model the patches keep included. Later steps load theirs again.
            self.cache.colour_model = None
            release_for_native_runtime(self.engine)
            scratch = Path(str(job["output_temporary_directory"]))
            scratch.mkdir(parents=True, exist_ok=True)
            ran, _ = dereflect.run_tiles(
                chip.model_id,
                Path(chip.model_path),
                str(job["device"]),
                self.cancel_event,
                todo,
                scratch=str(scratch),
            )
            for index, output in ran.items():
                outputs[index] = output
                self.cache.remember(
                    self.cache.dereflect, keys[index], output, _DEREFLECT_TILES_KEPT
                )
        results = {
            index: dereflect.tile_carry(
                work[
                    grid.tiles[index][1] : grid.tiles[index][3],
                    grid.tiles[index][0] : grid.tiles[index][2],
                ],
                inputs[index],
                output,
            )
            for index, output in outputs.items()
        }
        blended = dereflect.blend(grid, results, region)
        crop = dereflect.resize(blended, right - left, bottom - top)
        pixels = np.clip(crop, 0.0, 1.0)
        if self.bit_depth == 8:
            pixels = np.rint(pixels * 255.0).astype(np.uint8)
        return np.ascontiguousarray(pixels.transpose(2, 0, 1)), not todo

    def _lowlight(
        self,
        chip: PipelineStage,
        info: Any,
        working: np.ndarray,
        scale: int,
        geometry: _Geometry,
        job: Mapping[str, Any],
        source: tuple[tuple, int, str],
    ) -> tuple[np.ndarray, bool]:
        """Brighten the padded crop with the analysis of the whole photo, as the job does.

        The model looks at the whole photo reduced to the job's analysis size, and runs once more
        at the lighter size when memory runs out, as in a job (`lowlight.analyse_fitting`), so
        the square shows the job's pixels there. The analysis is kept per file, model, device and
        the size it was made at, the chosen one looked up first: moving the square or a new
        strength reapplies it and runs no model (returned True).
        """

        from localsr.core import lowlight
        from localsr.worker.image_job import lowlight_network, lowlight_strength

        strength = lowlight_strength(chip)
        if strength <= 0.0:
            return working, True
        if scale != 1:
            raise ValueError("Low light runs before the picture is enlarged.")
        identity, frame, path = source
        device = lowlight.model_device(str(job["device"]))
        pixels = lowlight.analysis_pixels(device, bool(job["safe_memory"]))
        photo = (
            identity,
            frame,
            _model_identity(chip.model_path),
            job["device"],
            job["precision"],
        )
        # After the full size ran out of memory the lighter analysis is kept, and found again, so
        # a moving square does not run out of memory once more each time.
        sizes = dict.fromkeys((pixels, min(pixels, lowlight.SMALL_ANALYSIS_PIXELS)))
        analysis = next(
            (
                found
                for size in sizes
                if (found := self.cache.lowlight.get((*photo, size))) is not None
            ),
            None,
        )
        reused = analysis is not None
        picture = None
        if analysis is None:
            picture = self._load(path, frame).tensor
            self._check_cancelled()
            try:
                model_device, precision = self.engine.load_model(
                    chip.model_path,
                    job["device"],
                    job["precision"],
                    info,
                    safe_memory=bool(job["safe_memory"]),
                )
                from localsr.worker.image_job import StepModel

                model = StepModel(
                    chip.model_path, info, self.engine.active_model, model_device, precision
                )
                analysis = lowlight.analyse_fitting(
                    picture, lowlight_network(model), model_device, pixels, self._check_cancelled
                ).to("cpu")
            finally:
                # The model's working memory goes back at once; the analysis is kept here.
                self.engine.release_model(chip.model_path)
                self.model_adapter.release()
                lowlight.free_device_memory(device)
            # Kept before the gain map is fitted, so a stop during the fit keeps what the model
            # made.
            self.cache.remember(
                self.cache.lowlight, (*photo, analysis.pixels), analysis, _LOWLIGHT_ANALYSES_KEPT
            )
        if strength < 1.0 and analysis.gain is None:
            if picture is None:
                picture = self._load(path, frame).tensor
            analysis = lowlight.with_gain(
                picture, analysis.to(device), device, self._check_cancelled
            ).to("cpu")
        self.cache.remember(
            self.cache.lowlight, (*photo, analysis.pixels), analysis, _LOWLIGHT_ANALYSES_KEPT
        )
        left, top, _right, _bottom = geometry.box
        window = _to_image(working)["tensor"]
        result = lowlight.render_window(window, analysis, top=top, left=left, strength=strength)
        return self._working_pixels(result), reused

    def _colour_planes(
        self, chip: PipelineStage, info: Any, job: Mapping[str, Any], path: str, frame: int
    ) -> tuple[np.ndarray, int, int]:
        import cv2

        from localsr.image_models.ddcolor.engine import predict_ab

        source = self._load(path, frame)
        picture = source.tensor.permute(1, 2, 0).numpy().astype(np.float32, copy=False)
        longest = max(source.width, source.height)
        if longest > COLOUR_REDUCED_SIDE:
            factor = COLOUR_REDUCED_SIDE / longest
            picture = cv2.resize(
                picture,
                (max(1, round(source.width * factor)), max(1, round(source.height * factor))),
                interpolation=cv2.INTER_AREA,
            )
        self._check_cancelled()
        try:
            device, _precision = self.engine.load_model(
                chip.model_path,
                job["device"],
                job["precision"],
                info,
                safe_memory=bool(job["safe_memory"]),
            )
            self._check_cancelled()
            ab = predict_ab(
                self.engine.active_model, picture, device=device, cancel_event=self.cancel_event
            )
        finally:
            # The model stays loaded for the next photo while the patch is on and the device
            # has room: loading it costs more than the prediction. Anything that needs the
            # memory releases it through the engine like every other warm model.
            if colour_may_stay_loaded(str(job["device"])):
                self.cache.colour_model = chip.model_path
            else:
                self.cache.colour_model = None
                self.engine.release_model(chip.model_path)
            self.model_adapter.release()
        return ab[0].numpy(), source.width, source.height

    def _run_remove(
        self,
        position: tuple[str, int, int],
        chip: PipelineStage,
        working: np.ndarray,
        scale: int,
        geometry: _Geometry,
        source: tuple[tuple, int, str],
    ) -> _Done:
        """Remove objects on the square as the job makes it: every object whose fill reaches the
        padded square (plus any earlier object that overlaps its windows) runs whole in the job's
        windows, cached per file, mask file, method, object and window inputs."""
        from localsr.core import remove_generative, remove_objects, repair
        from localsr.worker.image_job import resolved_step_params

        patch_id, index, count = position
        identity, frame, path = source
        params = resolved_step_params(chip.step_id, chip.params or {})
        method = str(params["remove_method"])
        seed = int(params["remove_seed"])
        if method == "generative":
            return self._finish(working, scale, geometry, 0.0, skipped=True, note=GENERATIVE_NOTE)
        if not chip.mask_path:
            return self._finish(working, scale, geometry, 0.0, note=NO_PAINT_NOTE)
        painted = load_mask(chip.mask_path, geometry.width, geometry.height) > 0.5
        if not painted.any():
            return self._finish(working, scale, geometry, 0.0, note=NO_PAINT_NOTE)

        model_id, model_path = chip.model_id or "", chip.model_path or ""
        available_names = ["classic"]
        generative_side = 512
        if model_path and model_id == repair.INPAINT_MODEL.model_id:
            available_names.append("gan")
        elif model_path:
            available_names.append("generative")
            generative_side = remove_generative.working_side(model_id)
        if method == "gan" and "gan" not in available_names:
            raise ValueError("The GAN fill needs MI-GAN. Download it in the model library.")
        groups = remove_objects.plan_objects(
            painted,
            method=method,
            available=tuple(available_names),
            generative_side=generative_side,
        )
        reaches = [
            i
            for i, grp in enumerate(groups)
            if remove_objects.object_reaches_box(grp, geometry.box, geometry.width, geometry.height)
        ]
        if not reaches:
            return self._finish(working, scale, geometry, 0.0, note=NO_PAINT_NOTE)

        needed_set = set(reaches)
        for i in range(len(groups) - 1, -1, -1):
            if i in needed_set:
                continue
            for k in needed_set:
                if k > i and remove_objects.object_writes_to_windows(
                    groups[i], groups[k], geometry.width, geometry.height
                ):
                    needed_set.add(i)
                    break
        needed = [groups[i] for i in sorted(needed_set)]
        if any(grp.method == "generative" for grp in needed):
            return self._finish(working, scale, geometry, 0.0, skipped=True, note=GENERATIVE_NOTE)

        started_at = time.monotonic()
        picture = (
            self._load(path, frame).tensor.permute(1, 2, 0).numpy().astype(np.float32, copy=True)
        )
        if index > 0:
            left, top, right, bottom = geometry.box
            picture[top:bottom, left:right] = _to_image(working)["tensor"].permute(1, 2, 0).numpy()

        mask_id = _file_identity(chip.mask_path)
        gan_key = (model_id, _model_identity(model_path))

        def cache_key(grp: remove_objects.ObjectPlan) -> tuple:
            crops = tuple(
                hashlib.sha1(
                    np.ascontiguousarray(picture[w.box[1] : w.box[3], w.box[0] : w.box[2]])
                ).hexdigest()
                for w in grp.windows
            )
            return (
                identity,
                frame,
                mask_id,
                grp.method,
                gan_key if grp.method == "gan" else (),
                seed if grp.method == "classic" else 0,
                grp.box,
                crops,
            )

        dirty: list[remove_objects.ObjectPlan] = []
        hits: dict[int, tuple[tuple[int, int, int, int], np.ndarray, np.ndarray]] = {}
        todo_indices: list[int] = []
        for pos, grp in enumerate(needed):
            if any(
                remove_objects.object_writes_to_windows(prev, grp, geometry.width, geometry.height)
                for prev in dirty
            ):
                todo_indices.append(pos)
                dirty.append(grp)
                continue
            key = cache_key(grp)
            found = self.cache.remove_fills.get(key)
            if found is None:
                todo_indices.append(pos)
                dirty.append(grp)
            else:
                self.cache.remove_fills.move_to_end(key)
                hits[pos] = found
                if not todo_indices:
                    paste_box, fill_crop, strongest_crop = found
                    remove_objects.paste(picture, fill_crop, paste_box, strongest_crop)
                else:
                    dirty.append(grp)

        if todo_indices and not self.may_run_remove:
            raise PatchStale

        if todo_indices:
            total = sum(len(needed[pos].windows) for pos in todo_indices)
            self.emit(
                PatchStage(
                    patch_id=patch_id,
                    stage_index=index,
                    stage_count=count,
                    state="running",
                    done=0,
                    total=total,
                )
            )
            fills: dict[str, remove_objects.WindowFill] = {
                "classic": remove_objects.classic_fill(self._check_cancelled)
            }
            if "gan" in available_names:
                opened = repair.stage_model(model_id, model_path)
                assert opened is not None
                gan: remove_objects.WindowFill | None = None

                def fill_gan(window: np.ndarray, hole: np.ndarray, window_seed: int) -> np.ndarray:
                    nonlocal gan
                    if gan is None:
                        gan = remove_objects.gan_fill(opened())
                    return gan(window, hole, window_seed)

                fills["gan"] = fill_gan

            runs = 0

            def on_window() -> None:
                nonlocal runs
                runs += 1
                self.emit(
                    PatchStage(
                        patch_id=patch_id,
                        stage_index=index,
                        stage_count=count,
                        state="running",
                        done=runs,
                        total=total,
                    )
                )

            for pos in range(todo_indices[0], len(needed)):
                grp = needed[pos]
                if pos in hits:
                    paste_box, fill_crop, strongest_crop = hits[pos]
                    remove_objects.paste(picture, fill_crop, paste_box, strongest_crop)
                    continue
                key = cache_key(grp)
                found = self.cache.remove_fills.get(key)
                if found is None:
                    [fill], strongest = remove_objects.fill_object(
                        [picture],
                        grp,
                        fills[grp.method],
                        generative_side=generative_side,
                        seed=seed,
                        check_cancelled=self._check_cancelled,
                        on_window=on_window,
                    )
                    entry = _tight_paste(grp.paste_box, fill, strongest)
                    self.cache.remember(self.cache.remove_fills, key, entry, _REMOVE_FILLS_KEPT)
                else:
                    self.cache.remove_fills.move_to_end(key)
                    entry = found
                    runs += len(grp.windows)
                    self.emit(
                        PatchStage(
                            patch_id=patch_id,
                            stage_index=index,
                            stage_count=count,
                            state="running",
                            done=runs,
                            total=total,
                        )
                    )
                paste_box, fill_crop, strongest_crop = entry
                remove_objects.paste(picture, fill_crop, paste_box, strongest_crop)

        left, top, right, bottom = geometry.box
        crop = np.clip(picture[top:bottom, left:right], 0.0, 1.0)
        if self.bit_depth == 8:
            crop = np.rint(crop * 255.0).astype(np.uint8)
        result = np.ascontiguousarray(crop.transpose(2, 0, 1))
        done = self._finish(result, scale, geometry, time.monotonic() - started_at)
        return replace(done, reused=not todo_indices)


def _tight_paste(
    paste_box: tuple[int, int, int, int], fill: np.ndarray, strongest: np.ndarray
) -> tuple[tuple[int, int, int, int], np.ndarray, np.ndarray]:
    ys, xs = np.nonzero(strongest > 0)
    if not len(ys):
        return paste_box, fill, strongest
    y0, y1 = int(ys.min()), int(ys.max()) + 1
    x0, x1 = int(xs.min()), int(xs.max()) + 1
    left, top, _, _ = paste_box
    return (
        (left + x0, top + y0, left + x1, top + y1),
        np.ascontiguousarray(fill[y0:y1, x0:x1]),
        np.ascontiguousarray(strongest[y0:y1, x0:x1]),
    )
