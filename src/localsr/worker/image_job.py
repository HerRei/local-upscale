"""Execute an image recipe while owning its previews and temporary outputs."""

from __future__ import annotations

import gc
import os
import shutil
import sys
import threading
import time
import traceback
from collections.abc import Callable, Mapping
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import ExitStack
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import numpy as np
import psutil
from PIL import Image

import localsr.core.steps as step_registry
from localsr.core import kandinsky_sr, raw_denoise, repair, seedvr2_photo, steppe_sr, vosr_sr
from localsr.core.disk_space import (
    failure_fields,
    low_step_room,
    require_image_room,
    save_memory_bytes,
)
from localsr.core.dng_output import prepare_dng_source
from localsr.core.face_compositing import blend_with_alpha, load_mask
from localsr.core.faces.model import NonFiniteOutput
from localsr.core.grain import add_grain
from localsr.core.image_formats import is_fits_input
from localsr.core.image_io import (
    ImageManager,
    _picture_of_planes,
    require_output_format,
    resize_rgb_planes,
    resolve_output_bit_depth,
    source_size,
)
from localsr.core.inference import InferenceEngine, UnstableRestorationError
from localsr.core.live_preview import LatestPreviewEncoder, PreviewPacket, encode_picture
from localsr.core.memory_errors import Refusal, is_device_out_of_memory, is_out_of_memory
from localsr.core.model_adapter import ModelAdapter, NormalizedModelInfo
from localsr.core.model_catalog import CATALOG_BY_ID
from localsr.core.natural_sharpen import default_radius as sharpen_radius
from localsr.core.output_publish import DiscardOnStop, save_status_message
from localsr.core.output_writer import OutputWriter, cleanup_stale_work_files
from localsr.core.partial_image import (
    TilesStopped,
    fill_unfinished,
    partial_output_path,
    saved_tiles,
)
from localsr.core.pipeline import (
    ImagePipeline,
    PipelineStage,
    PipelineStageError,
    resolve_image_pipeline,
)
from localsr.core.sharpen_steps import photo_luma_weights
from localsr.core.sharpen_steps import run_on_tensor as run_sharpening_step
from localsr.core.speed_modes import BALANCED, FINEST, speed_mode_of
from localsr.core.steps import (
    FIX_SHORT_NAMES,
    PHASES,
    STEPS_BY_ID,
    is_model_step_stage,
    resolved_step_params,
)
from localsr.core.target_size import (
    TargetSize,
    TargetSizeError,
    check_ppi,
    plan_for,
    require_format_edges,
)
from localsr.protocol.messages import (
    EngineStatus,
    JobCancelled,
    JobCompleted,
    JobFailed,
    LivePreviewWarning,
    LogMessage,
    PreviewReady,
    ResultPictureReady,
    StageResult,
    WarningMessage,
    WorkerMessage,
    timing_now_ns,
)
from localsr.worker.job_progress import ImageJobProgress, region_pixels
from localsr.worker.result_preview import PICTURE_PREVIEW_FORMATS, picture_preview

# 8-bit ImageManager.save allocates ~8 B/px (Pillow image + strips) plus encoder
# buffers; 16 B/px (32 B/px for 16-bit) keeps an overlapped save within a
# quarter of available RAM so concurrent inference on the next photo stays out of swap.
_OVERLAP_BYTES_PER_PIXEL = 16
_FALLBACK_AVAILABLE_MEMORY = 1 * 2**30
# A step's picture is encoded as the finished result's preview is (result_preview.py).
STAGE_PICTURE_JPEG_QUALITY = 82
# Full-size step files fall back to JPEG at this quality when free space on their volume is low.
STEP_FILE_JPEG_QUALITY = 92
# The size the host asks every finished result's preview at (RESULT_PREVIEW_MAX_DIMENSION in
# desktop/src-tauri/src/worker.rs).
RESULT_PREVIEW_MAX_DIMENSION = 2048


class ResultPicturePreview:
    """The result's preview, made from its pixels in a thread while its file is written.

    The order a job's messages keep: its last tile; result_picture_ready (no pixels) once the
    preview exists, after which a preview_request with the job_id is answered from it; then
    job_completed, sent only after the file is complete and renamed into place, or
    job_failed / job_cancelled. Once the file is in place, a lossless file's preview (its
    pixels are the picture's) is also kept for the host's request by the file's path, so
    that request decodes nothing.
    """

    def __init__(
        self,
        job_id: str,
        output_path: str,
        output_format: str,
        emit: Callable[[WorkerMessage], None] | None = None,
        previews: Any = None,
    ) -> None:
        self.job_id = job_id
        self.output_path = output_path
        self.lossless = output_format.lower() in PICTURE_PREVIEW_FORMATS
        self.emit = emit
        # A ResultPreviewService (offer, withdraw, remember) or None.
        self.previews = previews
        self._thread: threading.Thread | None = None
        self._message: PreviewReady | None = None

    def start(self, picture: Image.Image, icc_profile: bytes | None) -> None:
        """Called with the picture as it is written (upright, RGB or RGBA, 8-bit)."""
        if self.previews is None:
            return

        def render() -> None:
            try:
                message = picture_preview(
                    picture, self.output_path, RESULT_PREVIEW_MAX_DIMENSION, icc_profile
                )
            except Exception:  # noqa: BLE001 - the saved file's own preview follows
                traceback.print_exc(file=sys.stderr)
                return
            if not isinstance(message, PreviewReady):
                return
            self._message = message
            self.previews.offer(self.job_id, message)
            if self.emit is not None:
                self.emit(
                    ResultPictureReady(
                        job_id=self.job_id, width=message.width, height=message.height
                    )
                )

        self._thread = threading.Thread(target=render, name="result-picture-preview", daemon=True)
        self._thread.start()

    def _join_render(self) -> None:
        if self._thread is not None:
            self._thread.join()
            self._thread = None

    def drop(self) -> None:
        """The file was not saved: the picture is no longer offered."""
        self._join_render()
        if self.previews is not None:
            self.previews.withdraw(self.job_id)

    def keep(self) -> None:
        """After the file is complete and in place: keep its preview for the host."""
        self._join_render()
        if self.lossless and self.previews is not None and self._message is not None:
            self.previews.remember(self._message, RESULT_PREVIEW_MAX_DIMENSION)


def _overlap_memory_budget() -> int:
    try:
        available = int(psutil.virtual_memory().available)
    except (OSError, RuntimeError, AttributeError):
        available = 0
    if available <= 0:
        available = _FALLBACK_AVAILABLE_MEMORY
    return available // 4


def _overlap_save_bytes(
    native_pixels: int,
    bit_depth: int = 8,
    *,
    output_format: str = "",
    out_pixels: int | None = None,
    alpha: bool = False,
) -> int:
    if output_format.lower() == "fits":
        target = native_pixels if out_pixels is None else out_pixels
        return save_memory_bytes(native_pixels, target, "fits", alpha=alpha, bit_depth=bit_depth)
    bytes_per_pixel = _OVERLAP_BYTES_PER_PIXEL * (2 if bit_depth == 16 else 1)
    return max(0, int(native_pixels)) * bytes_per_pixel


def _planned_output_pixels(
    data: Mapping[str, Any], native_width: int, native_height: int, native_scale: int
) -> int:
    target = data.get("target_pixels")
    if target is not None:
        return int(target[0]) * int(target[1])
    final = int(data.get("output_scale") or native_scale)
    if final != native_scale and native_scale > 0:
        return round(native_width * final / native_scale) * round(
            native_height * final / native_scale
        )
    return native_width * native_height


def overlap_pixel_threshold(bit_depth: int = 8, output_format: str = "") -> int:
    """Maximum output pixel count for overlapping a save with the next photo."""
    if output_format.lower() == "fits":
        bytes_per_pixel = save_memory_bytes(1, 1, "fits", bit_depth=bit_depth)
    else:
        bytes_per_pixel = _OVERLAP_BYTES_PER_PIXEL * (2 if bit_depth == 16 else 1)
    return max(1, _overlap_memory_budget() // bytes_per_pixel)


class StepsStopped(InterruptedError):
    """A stop that keeps the finished part, after the main model: ``writer`` holds the picture
    with the steps that finished, at ``scale`` times the photo; ``skipped`` are the steps it
    lacks, and ``unfinished`` the one the stop cut short (its work so far is in the picture)."""

    def __init__(self, writer, scale: int, skipped: list[PipelineStage], unfinished: bool):
        super().__init__("Stopped; the picture is kept without the steps still to run.")
        self.writer = writer
        self.scale = scale
        self.skipped = list(skipped)
        self.unfinished = unfinished


def _steps_left_note(stopped: StepsStopped) -> str:
    """The note naming the steps a kept picture lacks: "Film grain was not applied.", "Dehalo
    and Film grain were not applied." A Text step works on the picture itself, window by window,
    so a stop inside it leaves it part done."""
    labels = [step_registry.STEPS_BY_ID[stage.step_id].label for stage in stopped.skipped]
    notes = []
    if stopped.unfinished and stopped.skipped[0].step_id == "text":
        notes.append(f"{labels.pop(0)} was not finished.")
    if labels:
        names = labels[0] if len(labels) == 1 else f"{', '.join(labels[:-1])} and {labels[-1]}"
        notes.append(f"{names} {'was' if len(labels) == 1 else 'were'} not applied.")
    return " ".join(notes)


@dataclass(slots=True)
class _SaveTask:
    job_id: str
    manager: ImageManager
    writer: Any
    image: dict[str, Any]
    info: NormalizedModelInfo
    data: Mapping[str, Any]
    notes: list[str]
    started_at: float
    inference_started_at: float
    emit: Callable[[WorkerMessage], None]
    log: Callable[[str], None]
    progress: ImageJobProgress | None = None
    preview: ResultPicturePreview | None = None
    save_bytes: int = 0
    actual_devices: list[str] = field(default_factory=list)
    remove_method: str = ""


def _alpha_plane_8bit(alpha: Any) -> Image.Image:
    """An alpha plane as the 8-bit "L" plane of a step picture. A 16-bit plane (a 16-bit job's)
    is scaled, not converted: Pillow's conversion clips every value above 255, which made
    the step picture opaque wherever the alpha was not nearly transparent."""
    if getattr(alpha, "mode", "L") == "L":
        return alpha
    array = np.asarray(alpha)
    if array.dtype == np.uint16:
        return Image.fromarray(np.rint(array / 257.0).astype(np.uint8), mode="L")
    return alpha.convert("L")


def _rgb_picture_of_chw(pixels: np.ndarray) -> Image.Image:
    """Build an RGB Pillow image from (1 or >=3, H, W) pixels without transposing uint8."""
    array = np.asarray(pixels)
    if array.ndim == 3 and array.dtype == np.uint8:
        channels, height, width = array.shape
        if channels >= 3:
            return _picture_of_planes(array[:3])
        if channels == 1:
            picture = Image.new("RGB", (width, height))
            for top in range(0, height, 256):
                band = Image.fromarray(np.ascontiguousarray(array[0, top : top + 256, :]), mode="L")
                picture.paste(Image.merge("RGB", (band, band, band)), (0, top))
            return picture
    if array.shape[0] == 1:
        array = np.repeat(array, 3, axis=0)
    return Image.fromarray(np.ascontiguousarray(array[:3].transpose(1, 2, 0)))


class StepFiles:
    """Full-size pictures of the steps before the main model, written one file per step on a
    background thread so the next step starts at once (the idea of ``SavePipeline``).

    Writes PNG normally, or quality-92 JPEG for opaque 8-bit steps when free disk space on the
    target volume is low.
    """

    def __init__(self, directory: str, log: Callable[[str], None], *, bit_depth: int = 8) -> None:
        self._directory = directory
        self._log = log
        self._bit_depth = bit_depth
        self._pool: ThreadPoolExecutor | None = None
        self._futures: list[Future[None]] = []
        self._usable: bool | None = None
        self._low_disk = False
        self._finished = False

    @property
    def finished(self) -> bool:
        return self._finished

    def path_of(self, index: int, variation: int = 0, *, jpeg: bool = False) -> str:
        ext = "jpg" if jpeg else "png"
        name = f"{index}-v{variation}.{ext}" if variation else f"{index}.{ext}"
        return os.path.join(self._directory, name)

    def _use_jpeg(self, alpha: Any) -> bool:
        return self._low_disk and self._bit_depth != 16 and alpha is None

    def _prepare(self) -> bool:
        if self._usable is None:
            try:
                os.makedirs(self._directory, exist_ok=True)
                probe = os.path.join(self._directory, ".probe")
                with open(probe, "wb"):
                    pass
                os.remove(probe)
                self._low_disk = low_step_room(self._directory)
                self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="localsr-steps")
                self._usable = True
            except OSError as error:
                self._log(f"The step pictures cannot be kept: {error}")
                self._usable = False
        return self._usable

    def submit(self, index: int, pixels: np.ndarray, alpha: Any = None) -> str:
        """Queue the step's picture; returns its path, or "" when no file can be written."""
        if not self._prepare() or self._pool is None:
            return ""
        jpeg = self._use_jpeg(alpha)
        self._futures.append(self._pool.submit(self._write, index, pixels, alpha, 0, jpeg))
        return self.path_of(index, jpeg=jpeg)

    def submit_variation(
        self, index: int, variation: int, pixels: np.ndarray, alpha: Any = None
    ) -> str:
        """Queue another picture of the step to choose from, as ``<index>-v<n>.png`` (or ``.jpg``)."""
        if not self._prepare() or self._pool is None:
            return ""
        jpeg = self._use_jpeg(alpha)
        self._futures.append(self._pool.submit(self._write, index, pixels, alpha, variation, jpeg))
        return self.path_of(index, variation, jpeg=jpeg)

    def _write(
        self,
        index: int,
        pixels: np.ndarray,
        alpha: Any,
        variation: int = 0,
        jpeg: bool = False,
    ) -> None:
        path = self.path_of(index, variation, jpeg=jpeg)
        partial = path + ".part"
        try:
            picture = _rgb_picture_of_chw(pixels)
            if jpeg:
                picture.save(partial, format="JPEG", quality=STEP_FILE_JPEG_QUALITY)
            else:
                if alpha is not None:
                    plane = _alpha_plane_8bit(alpha)
                    if plane.size != picture.size:
                        plane = plane.resize(picture.size, Image.Resampling.BILINEAR)
                    picture.putalpha(plane)
                picture.save(partial, format="PNG", compress_level=1)
            os.replace(partial, path)
        except Exception as error:  # noqa: BLE001 - a missing step file must not stop the job
            self._log(f"The picture after step {index + 1} could not be kept: {error}")
            for leftover in (partial, path):
                try:
                    os.remove(leftover)
                except OSError:
                    pass

    def finish(self) -> None:
        """Wait for every file; the job's last message must find them complete."""
        for future in self._futures:
            future.result()
        self._futures.clear()
        if self._pool is not None:
            self._pool.shutdown(wait=True)
            self._pool = None
        self._finished = True

    def discard(self) -> None:
        """A cancelled or failed job keeps nothing."""
        if self._pool is not None:
            self._pool.shutdown(wait=True, cancel_futures=True)
            self._pool = None
        self._futures.clear()
        if self._usable:
            shutil.rmtree(self._directory, ignore_errors=True)


class SavePipeline:
    """One background save thread behind a depth-1 slot so at most two results exist."""

    def __init__(self, *, pixel_threshold: int | None = None) -> None:
        self._pixel_threshold = pixel_threshold
        self._cond = threading.Condition()
        self._pending: _SaveTask | None = None
        self._active = False
        self._active_bytes = 0
        self._closed = False
        self._thread: threading.Thread | None = None

    def exceeds_threshold(
        self,
        output_pixels: int,
        bit_depth: int = 8,
        *,
        output_format: str = "",
        out_pixels: int | None = None,
        alpha: bool = False,
    ) -> bool:
        if self._pixel_threshold is not None:
            return output_pixels > self._pixel_threshold
        if output_format.lower() == "fits":
            need = _overlap_save_bytes(
                output_pixels,
                bit_depth,
                output_format=output_format,
                out_pixels=out_pixels,
                alpha=alpha,
            )
            return need > _overlap_memory_budget()
        return output_pixels > overlap_pixel_threshold(bit_depth)

    def wait_if_large(
        self,
        output_pixels: int,
        bit_depth: int = 8,
        *,
        output_format: str = "",
        out_pixels: int | None = None,
        alpha: bool = False,
    ) -> None:
        if self.exceeds_threshold(
            output_pixels,
            bit_depth,
            output_format=output_format,
            out_pixels=out_pixels,
            alpha=alpha,
        ):
            self.drain()
            return
        if self._pixel_threshold is not None:
            return
        with self._cond:
            active_bytes = self._active_bytes if self._active else 0
        if active_bytes <= 0:
            return
        need = _overlap_save_bytes(
            output_pixels,
            bit_depth,
            output_format=output_format,
            out_pixels=out_pixels,
            alpha=alpha,
        )
        if active_bytes + need > _overlap_memory_budget():
            self.drain()

    def submit(self, task: _SaveTask) -> None:
        with self._cond:
            while self._active:
                self._cond.wait(timeout=0.5)
            if self._closed:
                raise RuntimeError("SavePipeline is closed.")
            if self._thread is None:
                self._thread = threading.Thread(
                    target=self._run, name="localsr-save-pipeline", daemon=True
                )
                self._thread.start()
            self._pending = task
            self._active = True
            self._active_bytes = max(0, int(task.save_bytes))
            self._cond.notify_all()

    def drain(self) -> None:
        with self._cond:
            while self._active:
                self._cond.wait(timeout=0.5)

    def close(self) -> None:
        with self._cond:
            while self._active:
                self._cond.wait(timeout=0.5)
            self._closed = True
            self._cond.notify_all()
            thread = self._thread
        if thread is not None:
            thread.join()

    def _run(self) -> None:
        while True:
            with self._cond:
                while self._pending is None and not self._closed:
                    self._cond.wait(timeout=0.5)
                if self._pending is None and self._closed:
                    return
                task = self._pending
                self._pending = None
            assert task is not None
            try:
                self._execute(task)
            finally:
                with self._cond:
                    self._active = False
                    self._active_bytes = 0
                    self._cond.notify_all()

    def _execute(self, task: _SaveTask) -> None:
        try:
            try:
                task.log("Writing final output...")
                save_message = emit_save_status(
                    task.emit, task.job_id, task.writer, task.info, task.data
                )
                # The photo is finished: a stop that comes now, for it or for a later photo,
                # does not throw it away.
                if task.progress is not None:
                    with task.progress.saving(
                        detail=save_message,
                        strips=lambda: getattr(task.manager, "wrote_in_strips", False),
                    ):
                        save_notes = save_output(
                            task.manager,
                            task.writer,
                            task.image,
                            task.info,
                            task.data,
                            threading.Event(),
                            task.preview,
                        )
                else:
                    save_notes = save_output(
                        task.manager,
                        task.writer,
                        task.image,
                        task.info,
                        task.data,
                        threading.Event(),
                        task.preview,
                    )
            except InterruptedError:
                task.emit(JobCancelled(job_id=task.job_id))
                return
            except Exception as error:  # noqa: BLE001 - a save failure stops only this photo
                traceback.print_exc(file=sys.stderr)
                task.emit(
                    JobFailed(
                        job_id=task.job_id,
                        **failure_fields(error, task.data.get("output_path")),
                    )
                )
                return
            completed_at = time.monotonic()
            notes = [*task.notes, *save_notes]
            task.emit(
                JobCompleted(
                    job_id=task.job_id,
                    elapsed_seconds=completed_at - task.started_at,
                    inference_seconds=completed_at - task.inference_started_at,
                    output_path=task.data["output_path"],
                    notes=" ".join(notes),
                    output_sha256=getattr(task.manager, "last_published_sha256", None) or "",
                    timing_ns=getattr(task.manager, "last_published_ns", None),
                    actual_devices=task.actual_devices,
                    remove_method=task.remove_method,
                )
            )
        finally:
            task.writer.cleanup()


def stage_backend_of(engine: Any, stage: PipelineStage) -> tuple[str, str] | None:
    """Resolve the loaded engine backend/dtype for ``stage`` (handling Steppe's shared bundle folder)."""
    backend_of = getattr(engine, "backend_of", None)
    if not callable(backend_of):
        return None
    if stage.model_path and steppe_sr.photo_model(stage.model_id) is not None:
        for candidate in dict.fromkeys((stage.model_path, os.path.realpath(stage.model_path))):
            found = backend_of(steppe_sr.cache_key(candidate, stage.model_id))
            if found is not None:
                return found
    return backend_of(stage.model_path)


def emit_save_status(emit, job_id, writer, info, data):
    height, width = writer.shape[-2:]
    if data.get("target_pixels"):
        width, height = data["target_pixels"]
    else:
        final_scale = int(data.get("output_scale") or info.scale)
        width = round(width * final_scale / info.scale)
        height = round(height * final_scale / info.scale)
    message = save_status_message(width, height, data["output_format"])
    emit(EngineStatus(job_id=job_id, message=message))
    return message


def save_output(
    manager: ImageManager,
    writer: OutputWriter,
    image: Mapping[str, Any],
    info: NormalizedModelInfo,
    data: Mapping[str, Any],
    cancel_event: threading.Event,
    preview: ResultPicturePreview | None = None,
) -> list[str]:
    """Write a finished image atomically in the job's format, as every image job does.

    ``preview`` gets the picture as it is written, and keeps its preview once the file is in
    place. Returns what the save left out or changed, as sentences for the job's notes.
    """
    bit_depth = int(data.get("output_bit_depth") or 8)
    try:
        _save_picture(manager, writer, image, info, data, cancel_event, bit_depth, preview)
        manager.last_published_ns = timing_now_ns()
    except BaseException:
        if preview is not None:
            preview.drop()
        raise
    if preview is not None:
        preview.keep()
    notes = list(manager.notes)
    if data.get("target_pixels"):
        width, height = data["target_pixels"]
        size = f"{width} \N{MULTIPLICATION SIGN} {height} px"
        if data.get("resample_only"):
            notes.append(f"Resized to {size}; no model ran.")
        else:
            notes.append(
                f"Upscaled {info.scale}\N{MULTIPLICATION SIGN}, then resized to "
                f"{width} \N{MULTIPLICATION SIGN} {height}."
            )
    return notes


def _save_picture(manager, writer, image, info, data, cancel_event, bit_depth, preview):
    identity_kw: dict[str, Any] = {}
    if data.get("expected_output_dir_identity") is not None:
        identity_kw["expected_dir_identity"] = data["expected_output_dir_identity"]
    if data.get("expected_scratch_dir_identity") is not None:
        identity_kw["expected_scratch_dir_identity"] = data["expected_scratch_dir_identity"]
    fmt = str(data["output_format"]).lower()
    fits_kw: dict[str, Any] = {}
    if fmt == "fits":
        fits_kw["fits_source"] = data["image_path"]
        if image.get("fits_header") is not None:
            fits_kw["fits_header"] = image["fits_header"]
        if image.get("fits_mono") is not None:
            fits_kw["fits_mono"] = image["fits_mono"]
        if image.get("fits_value_range") is not None:
            fits_kw["fits_value_range"] = image["fits_value_range"]
    manager.save(
        writer,
        data["output_path"],
        format=data["output_format"],
        quality=data["jpeg_quality"],
        preserve_metadata=data["preserve_metadata"],
        icc_profile=image.get("icc_profile"),
        safe_exif=image.get("safe_exif", {}),
        scale=info.scale,
        output_scale=int(data.get("output_scale") or info.scale),
        temporary_directory=data.get("output_temporary_directory"),
        cancel_event=cancel_event,
        **identity_kw,
        **fits_kw,
        **({"output_bit_depth": 16} if bit_depth == 16 else {}),
        # A DNG is made in the camera colours of the RAW photo the job started from.
        **({"raw_source": data["image_path"]} if fmt == "dng" else {}),
        **({"target_pixels": tuple(data["target_pixels"])} if data.get("target_pixels") else {}),
        **({"ppi": int(data["output_ppi"])} if data.get("output_ppi") else {}),
        **({"on_picture": preview.start} if preview is not None else {}),
        # The photo of an Expand edit carries the IPTC DigitalSourceType; After: Upscale and
        # every other export writes a new file, so the save writes the marker again, into its
        # staged file before publishing it. A format that cannot hold it says so in the notes.
        **({"composite_tag": True} if data.get("composite_tag") else {}),
    )


def _stage_arrays(stage_input: Any, stage_output: Any) -> tuple[np.ndarray, np.ndarray]:
    """The stage's output and its input as arrays of one shape and one depth.

    The input is resized to the output when they differ and takes the output's depth (8 or
    16 bits, or float), so a blend of the two stays in the result's own depth.
    """
    if hasattr(stage_output, "detach"):
        out_arr = stage_output.detach().cpu().numpy()
    else:
        out_arr = np.asarray(stage_output)
    in_tensor = stage_input.detach().cpu()
    height, width = int(out_arr.shape[1]), int(out_arr.shape[2])
    if tuple(in_tensor.shape[1:]) != (height, width):
        import torch.nn.functional as F

        in_tensor = F.interpolate(
            in_tensor[None], size=(height, width), mode="bilinear", align_corners=False
        )[0]
    if out_arr.dtype == np.uint16:
        import torch

        in_arr = (
            in_tensor.clamp(0, 1)
            .mul(65535.0)
            .round()
            .to(torch.int32)
            .numpy()
            .astype(np.uint16, copy=False)
        )
    elif out_arr.dtype == np.uint8:
        in_arr = in_tensor.clamp(0, 1).mul(255).round().byte().numpy()
    else:
        in_arr = in_tensor.numpy().astype(np.float32, copy=False)
        out_arr = out_arr.astype(np.float32, copy=False)
    return out_arr, in_arr


def _apply_stage_mask(stage: PipelineStage, stage_input: Any, stage_output: Any) -> np.ndarray:
    """Composite ``mask * stage_output + (1 - mask) * stage_input`` once in one place."""
    assert stage.mask_path is not None
    out_arr, in_arr = _stage_arrays(stage_input, stage_output)
    mask = load_mask(stage.mask_path, int(out_arr.shape[2]), int(out_arr.shape[1]))
    return blend_with_alpha(out_arr, in_arr, mask)


def stage_strength(stage: PipelineStage) -> float:
    """A fix's strength: its ``strength`` parameter, 1.0 (the whole fix) when it has none."""
    return float(stage.params.get("strength", 1.0))


def apply_strength(strength: float, stage_input: Any, stage_output: Any) -> np.ndarray:
    """``input + strength * (output - input)`` in the output's own depth."""
    out_arr, in_arr = _stage_arrays(stage_input, stage_output)
    return blend_with_alpha(out_arr, in_arr, np.asarray(strength, dtype=np.float32))


def _alpha_plane(alpha: Image.Image, width: int, height: int) -> np.ndarray:
    """An 8- or 16-bit alpha as values 0..1 at ``width`` x ``height``, resized as saving does."""
    raw = np.asarray(alpha)
    values = raw.astype(np.float32) / (65535.0 if raw.dtype == np.uint16 else 255.0)
    if values.shape != (height, width):
        values = np.asarray(
            Image.fromarray(values).resize((width, height), Image.Resampling.LANCZOS),
            dtype=np.float32,
        )
    return np.clip(values, 0.0, 1.0)


def finish_alpha(image: Mapping[str, Any]) -> np.ndarray | None:
    source = image.get("alpha_image")
    if source is None:
        return None
    height, width = image["tensor"].shape[-2:]
    return _alpha_plane(source, width, height)


def finish_weights(image: Mapping[str, Any], bit_depth: int) -> tuple[float, float, float]:
    return photo_luma_weights(image.get("icc_profile") if bit_depth == 16 else None)


_POST_PRIMARY_PHASES: frozenset[str] = frozenset(PHASES[PHASES.index("primary") + 1 :])


def final_scale_pixels(
    pixels: np.ndarray,
    native: int,
    target: int,
    *,
    target_pixels: tuple[int, int] | None = None,
) -> np.ndarray:
    if target_pixels is not None:
        _, height, width = pixels.shape
        if (width, height) == tuple(target_pixels):
            return pixels
        return resize_rgb_planes(pixels, tuple(target_pixels))
    if not 1 <= target <= native:
        raise ValueError(f"Output scale must be between 1 and the model's native {native}× scale.")
    if native == target:
        return pixels
    _, height, width = pixels.shape
    return resize_rgb_planes(
        pixels, (round(width * target / native), round(height * target / native))
    )


def _resize_working_image(
    image: dict[str, Any], target_pixels: tuple[int, int], bit_depth: int
) -> dict[str, Any]:
    """Resize a working image tensor to ``target_pixels`` using the export resampler."""
    import torch

    tensor = image["tensor"]
    height, width = int(tensor.shape[-2]), int(tensor.shape[-1])
    if (width, height) == tuple(target_pixels):
        return image
    if bit_depth == 16:
        planes = (
            tensor.detach()
            .cpu()
            .clamp(0, 1)
            .mul(65535.0)
            .round()
            .to(torch.int32)
            .numpy()
            .astype(np.uint16, copy=False)
        )
    else:
        planes = tensor.detach().cpu().clamp(0, 1).mul(255).round().byte().numpy()
    return writer_image(image, resize_rgb_planes(planes, tuple(target_pixels)))


def writer_image(image: dict[str, Any], pixels: np.ndarray) -> dict[str, Any]:
    import torch

    tensor = torch.from_numpy(np.array(pixels, copy=True)).float()
    if not np.issubdtype(pixels.dtype, np.floating):
        divisor = 65535.0 if pixels.dtype == np.uint16 else 255.0
        tensor.div_(divisor)
    return {**image, "tensor": tensor}


def _with_matte(
    image: dict[str, Any], matte: Any, stage: PipelineStage, data: Mapping[str, Any]
) -> dict[str, Any]:
    """``image`` with its alpha multiplied by ``matte`` (height x width, 0..1); colour unchanged."""
    if hasattr(matte, "detach"):
        matte = matte.detach().cpu().float().numpy()
    values = np.asarray(matte, dtype=np.float32)
    height, width = (int(size) for size in image["tensor"].shape[-2:])
    if values.shape != (height, width):
        raise ValueError(
            f"The {stage.step_id} step returned a matte of {values.shape}, not ({height}, {width})."
        )
    values = np.clip(np.nan_to_num(values, nan=0.0), 0.0, 1.0)
    if stage.mask_path:
        # Outside the mask the alpha stays as it was.
        mask = load_mask(stage.mask_path, width, height)
        values = mask * values + (1.0 - mask)
    existing = image.get("alpha_image")
    if existing is not None:
        values = values * _alpha_plane(existing, width, height)
    if int(data.get("output_bit_depth") or 8) == 16:
        alpha = Image.fromarray(np.rint(values * 65535.0).astype(np.uint16))
    else:
        alpha = Image.fromarray(np.rint(values * 255.0).astype(np.uint8))
    return {**image, "alpha_image": alpha}


def _speed_request(data: Mapping[str, Any], engine: Any) -> str:
    """What the speed table files this job's measured speed under: the precision and the
    Neural Engine choice, and a Faster or Finest speed (Balanced adds nothing, so its key
    stays the one earlier speeds were filed under)."""
    request = f"{data.get('precision')}|{engine.neural_engine_enabled}"
    mode = speed_mode_of(data)
    return request if mode == BALANCED else f"{request}|{mode}"


def _run_fix_model_stage(
    runner: ImageJobRunner,
    image: dict[str, Any],
    stage: PipelineStage,
    _index: int,
    data: Mapping[str, Any],
    progress: ImageJobProgress,
    notes: list[str],
    *,
    clear_grayscale: bool = False,
) -> dict[str, Any]:
    runner._log(f"Running {stage.kind} stage with {stage.model_id}...")
    try:
        with ExitStack() as resources:
            info = runner.model_adapter.inspect(stage.model_path)
            if info.scale != 1:
                raise ValueError(
                    "A preprocessing restoration checkpoint must have native scale 1×."
                )
            channels = image["tensor"].shape[0]
            if info.in_channels != channels or info.out_channels != channels:
                raise ValueError("A fix must preserve the working image channels.")
            # A fix keeps at least the overlap its own model needs, whatever the
            # upscaler after it uses.
            model = CATALOG_BY_ID.get(stage.model_id)
            halo = max(int(data["halo"]), model.recommended_halo if model else 0)
            writer = runner._process_image(image, stage, info, data, progress, halo=halo)
            resources.callback(writer.cleanup)
            runner._check_cancelled()
            import torch

            # Copy before releasing the memmap; metadata and alpha remain
            # attached to the original image until the final atomic save.
            restored = np.asarray(writer.get_array())
            if restored.shape != tuple(image["tensor"].shape):
                raise ValueError("A fix must preserve the working image dimensions and channels.")
            divisor = 65535.0 if restored.dtype == np.uint16 else 255.0
            # Convert directly from the memmap into the new float32 tensor (1 allocation
            # instead of memmap -> uint8/16 RAM copy -> float32) before writer.cleanup() runs.
            restored_tensor = torch.from_numpy(restored).to(torch.float32).div_(divisor)
            return {
                **image,
                "grayscale": False
                if clear_grayscale or info.architecture == "DDColor"
                else image.get("grayscale", False),
                "tensor": restored_tensor,
                "_skip_preview": info.architecture == "DDColor",
            }
    except UnstableRestorationError as error:
        # The fix before the main model is optional. A model that cannot handle this
        # image (NAFNet's deblur runs away on line art, screentone and already sharp
        # pictures) must not stop the job: the image goes on without this fix, the job
        # says so, and nothing damaged is kept.
        model = CATALOG_BY_ID.get(stage.model_id)
        reason = str(error).split(". ")[0].rstrip(".")
        problem = FIX_SHORT_NAMES.get(stage.fix or "", "")
        note = (
            f"The {problem + ' ' if problem else ''}fix "
            f"({model.display_name if model else stage.model_id}) was skipped for this "
            f"image; the next step used the picture without it. Reason: {reason}."
        )
        runner._log(f"{note} ({error})")
        runner.emit(WarningMessage(message=note))
        notes.append(note)
        return {**image, "_skip_preview": True, "_skipped_note": note}
    finally:
        if stage.model_path:
            runner.engine.release_model(stage.model_path)
        runner.model_adapter.release()


def _engine_model(stage: PipelineStage) -> bool:
    """Whether the inference engine loads the stage's model. A step that runs without a model
    and may name one (Dust & scratches) runs it on ONNX Runtime itself, a step whose model
    is a native bundle (Reflections) runs it in the editing runtime, and RAW denoise runs its
    ONNX model while the photo is decoded."""
    step = step_registry.STEPS_BY_ID.get(stage.step_id)
    return bool(stage.model_path) and (
        step is None
        or (step.needs_model and not step.native_bundle and step.id != raw_denoise.STEP_ID)
    )


def _resident_kandinsky_key(
    engine: Any, pipeline: ImagePipeline, data: Mapping[str, Any]
) -> str | None:
    """The cache key of an already-loaded Kandinsky bundle if it may stay resident across
    ``pipeline.preprocess_stages``, else None."""
    primary = pipeline.primary
    if primary is None:
        return None
    model = kandinsky_sr.photo_model(primary.model_id)
    if model is None:
        return None
    for stage in pipeline.preprocess_stages:
        step = step_registry.STEPS_BY_ID.get(stage.step_id)
        if step is not None and (
            step.native_bundle or (stage.step_id == "remove" and bool(stage.model_path))
        ):
            return None
        if _engine_model(stage) and step is not None and not step.is_fix_stage:
            return None
    loaded_entry_fn = getattr(engine, "loaded_entry", None)
    if not callable(loaded_entry_fn):
        return None
    candidates = [primary.model_path]
    try:
        resolved = str(Path(primary.model_path).resolve())
        if resolved != primary.model_path:
            candidates.append(resolved)
    except OSError:
        pass
    key: str | None = None
    entry: Any = None
    for candidate in candidates:
        found = loaded_entry_fn(candidate)
        if found is not None:
            key, entry = candidate, found
            break
    if key is None or entry is None:
        return None
    loaded_module, loaded_device, loaded_dtype = entry
    estimates = [
        CATALOG_BY_ID[stage.model_id].vram_estimate_mb * 1024**2
        for stage in pipeline.preprocess_stages
        if _engine_model(stage)
        and stage.model_id in CATALOG_BY_ID
        and CATALOG_BY_ID[stage.model_id].vram_estimate_mb > 0
    ]
    preprocess_peak = max(estimates) if estimates else kandinsky_sr.GIB
    if kandinsky_sr.can_keep_resident(
        model,
        str(data["device"]),
        str(data.get("precision") or "auto"),
        loaded_device=loaded_device,
        loaded_compute_dtype=loaded_dtype,
        loaded_vae_dtype=getattr(loaded_module, "vae_dtype", None),
        preprocess_peak_bytes=preprocess_peak,
        safe_memory=bool(data.get("safe_memory", True)),
    ):
        return key
    return None


def _display_pixels(tensor: Any) -> np.ndarray:
    """The working picture as 8-bit channel-height-width pixels, as the previews show it."""
    return tensor.detach().cpu().clamp(0, 1).mul(255).round().byte().numpy()


def encode_stage_picture(
    pixels: np.ndarray, max_dimension: int, alpha: Any = None
) -> tuple[str, int, int]:
    """8-bit CHW ``pixels`` reduced to ``max_dimension`` on the long side, as a Base64 JPEG
    with its width and height. A picture with a transparent pixel (``alpha``, its plane) is a
    PNG instead, so the viewer can show the transparency."""
    arr = np.asarray(pixels)
    if (
        alpha is None
        and arr.ndim == 3
        and arr.dtype == np.uint8
        and arr.shape[0] >= 3
        and max(arr.shape[1], arr.shape[2]) > max_dimension
    ):
        try:
            import cv2

            height, width = int(arr.shape[1]), int(arr.shape[2])
            scale = max_dimension / max(height, width)
            new_w = max(1, round(width * scale))
            new_h = max(1, round(height * scale))
            # Resize each 8-bit plane with SIMD INTER_AREA before merging into a small Pillow
            # image, avoiding a full-resolution Pillow merge + single-threaded Lanczos pass.
            planes = [
                cv2.resize(
                    np.ascontiguousarray(arr[c]), (new_w, new_h), interpolation=cv2.INTER_AREA
                )
                for c in range(3)
            ]
            picture = Image.fromarray(np.stack(planes, axis=-1), mode="RGB")
            return (
                encode_picture(picture, STAGE_PICTURE_JPEG_QUALITY),
                picture.width,
                picture.height,
            )
        except ImportError:
            pass
    picture = _rgb_picture_of_chw(pixels)
    if alpha is not None:
        plane = _alpha_plane_8bit(alpha)
        if plane.size != picture.size:
            plane = plane.resize(picture.size, Image.Resampling.BILINEAR)
        picture.putalpha(plane)
    picture.thumbnail((max_dimension, max_dimension), Image.Resampling.LANCZOS)
    return encode_picture(picture, STAGE_PICTURE_JPEG_QUALITY), picture.width, picture.height


def _region_reporter(
    progress: ImageJobProgress, width: int, height: int, *, channels_last: bool = True
) -> Callable[..., None]:
    """What a step that works on regions of its own (``on_region`` of core/repair.py, lowlight,
    dereflect, remove_objects, faces) calls: it shows each region in the viewer as an outlined
    and then painted square of the step's ``width`` x ``height`` picture (`progress.region`).
    The pixels the step offers are cut only when the viewer would take a picture now. A picture
    of the work must never stop the work, so a failure here is dropped."""

    def report(phase, box, pixels, done: int, total: int) -> None:
        try:
            left, top, right, bottom = box
            shown = (
                None
                if pixels is None
                else lambda: region_pixels(pixels(), channels_last=channels_last)
            )
            progress.region(
                phase, (left, top, right - left, bottom - top), shown, done, total, width, height
            )
        except Exception:  # noqa: BLE001
            pass

    return report


def _run_colour_fix_stage(
    runner: ImageJobRunner,
    image: dict[str, Any],
    stage: PipelineStage,
    index: int,
    data: Mapping[str, Any],
    progress: ImageJobProgress,
    notes: list[str],
) -> dict[str, Any]:
    return _run_fix_model_stage(
        runner, image, stage, index, data, progress, notes, clear_grayscale=True
    )


def _run_grain_stage(
    _runner: ImageJobRunner,
    image: dict[str, Any],
    stage: PipelineStage,
    _index: int,
    _data: Mapping[str, Any],
    _progress: ImageJobProgress,
    _notes: list[str],
) -> dict[str, Any]:
    params = resolved_step_params(stage.step_id, stage.params)
    return {
        **image,
        "tensor": add_grain(
            image["tensor"],
            strength=int(params["strength"]),
            seed=int(params["seed"]),
            size=float(params["size"]),
            colour=bool(params["colour"]),
        ),
    }


def _run_sharpening_stage(
    runner: ImageJobRunner,
    image: dict[str, Any],
    stage: PipelineStage,
    _index: int,
    data: Mapping[str, Any],
    _progress: ImageJobProgress,
    _notes: list[str],
) -> dict[str, Any]:
    """Dehalo and Natural sharpen (core/sharpen_steps.py): the whole effect on the picture.
    The runner blends it with the input by the stage's strength, as it does for a fix. When Text
    ran in the same job, Dehalo leaves its protected windows untouched (soft-edged by the text
    mask) so lettering keeps its clarity."""
    if stage_strength(stage) <= 0:
        return image
    scale = float(data.get("target_factor") or data.get("output_scale") or 1)
    tensor = image["tensor"]
    dimensions = image.get("finish_dimensions")
    radius = sharpen_radius(*dimensions) if dimensions is not None else None
    alpha = image.get("finish_alpha") if "finish_alpha" in image else finish_alpha(image)
    weights = finish_weights(image, int(data.get("output_bit_depth") or 8))
    skip_mask = (
        runner._text_found[0]
        if stage.step_id == "dehalo" and runner._text_found is not None
        else None
    )
    return {
        **image,
        "tensor": run_sharpening_step(
            stage.step_id,
            tensor,
            scale,
            radius=radius,
            noise=image.get("finish_noise"),
            alpha=alpha,
            weights=weights,
            **({"skip_mask": skip_mask} if skip_mask is not None else {}),
        ),
    }


def _run_repair_stage(
    runner: ImageJobRunner,
    image: dict[str, Any],
    stage: PipelineStage,
    _index: int,
    _data: Mapping[str, Any],
    progress: ImageJobProgress,
    notes: list[str],
) -> dict[str, Any]:
    """Fill the painted pixels from the picture around them (core/repair.py): Telea for every
    mark, then MI-GAN for the marks wider than a hairline when the stage names that model.

    Alpha is a separate plane of the image and is not touched. The mask blend that follows the
    handler keeps every pixel outside the paint as it was. A preview patch runs this same
    handler on its crop.
    """
    import torch

    assert stage.mask_path is not None
    tensor = image["tensor"]
    _channels, height, width = (int(size) for size in tensor.shape)
    painted = load_mask(stage.mask_path, width, height) > 0.5
    if not painted.any():
        return image
    pixels = tensor.detach().cpu().float().numpy()
    started_at = time.monotonic()

    def report(done: int, total: int) -> None:
        progress.pieces(
            done,
            total,
            seconds_each=repair.SECONDS_PER_WINDOW,
            detail=f"Filling large marks: {done} of {total}",
        )

    result = repair.repair_picture(
        pixels,
        painted,
        open_model=repair.stage_model(stage.model_id, stage.model_path),
        check_cancelled=runner._check_cancelled,
        report=report,
        on_region=_region_reporter(progress, width, height),
    )
    if result.windows:
        runner._log(
            f"MI-GAN filled the large marks in {result.windows} windows "
            f"({time.monotonic() - started_at:.1f} s with Telea)."
        )
    if result.note:
        runner._log(result.note)
        notes.append(result.note)
    return {**image, "tensor": torch.from_numpy(result.pixels)}


REMOVE_SECONDS_PER_WINDOW = {"classic": 4.0, "gan": 0.5, "generative": 60.0}


def _run_remove_stage(
    runner: ImageJobRunner,
    image: dict[str, Any],
    stage: PipelineStage,
    _index: int,
    data: Mapping[str, Any],
    progress: ImageJobProgress,
    notes: list[str],
) -> dict[str, Any]:
    """Remove the painted objects (core/remove_objects.py) with the stage's method: Classic
    without a model, GAN with MI-GAN (the stage names the catalog's inpainting model), or
    Generative with a fill bundle of the editing catalog run in the native runtime (the stage
    names the bundle and its folder). The step fades its own fill into the photo, so the
    runner does not cut the result back to the paint (``blends_mask_itself``). Variations of a
    generative fill go out with the step's picture (``_variations``)."""
    import torch

    from localsr.core import remove_generative, remove_objects

    assert stage.mask_path is not None
    params = resolved_step_params(stage.step_id, stage.params or {})
    method = str(params["remove_method"])
    seed = int(params["remove_seed"])
    variations = int(params["remove_variations"])
    tensor = image["tensor"]
    _channels, height, width = (int(size) for size in tensor.shape)
    painted = load_mask(stage.mask_path, width, height) > 0.5
    if not painted.any():
        return image
    if painted.all():
        # Before any model is opened: nothing is left to fill from.
        raise Refusal(remove_objects.WHOLE_PHOTO_PAINTED)
    picture = np.ascontiguousarray(tensor.detach().cpu().float().numpy().transpose(1, 2, 0))
    fills: dict[str, Any] = {"classic": remove_objects.classic_fill(runner._check_cancelled)}
    model_id, model_path = stage.model_id or "", stage.model_path or ""
    generative_side = 512
    with ExitStack() as stack:
        if model_path and model_id == repair.INPAINT_MODEL.model_id:
            opened = repair.stage_model(model_id, model_path)
            assert opened is not None
            gan = None

            def fill_gan(window, hole, seed):
                nonlocal gan
                if gan is None:
                    gan = remove_objects.gan_fill(opened())
                return gan(window, hole, seed)

            fills["gan"] = fill_gan
        elif model_path:
            generative = None

            def open_generative():
                nonlocal generative
                if generative is None:
                    release_for_native_runtime(runner.engine)
                    work = Path(
                        stack.enter_context(
                            remove_generative.scratch_directory(
                                data.get("scratch_directory") or None
                            )
                        )
                    )
                    generative = remove_generative.open_fill(
                        model_id,
                        Path(model_path),
                        str(data["device"]),
                        runner.cancel_event,
                        work,
                        log=runner._log,
                    )
                return generative

            def fill_generative(window, hole, seed):
                return open_generative()(window, hole, seed)

            fills["generative"] = fill_generative
            if method == "generative":
                open_generative()
            generative_side = remove_generative.working_side(model_id)
        if method in ("gan", "generative") and method not in fills:
            raise ValueError(
                "The GAN fill needs MI-GAN. Download it in the model library."
                if method == "gan"
                else "The generative fill needs its model. Download it in the model library."
            )
        started_at = time.monotonic()

        def report(done: int, total: int) -> None:
            progress.pieces(
                done,
                total,
                seconds_each=REMOVE_SECONDS_PER_WINDOW.get(method, 4.0),
                detail=f"Removing objects: {done} of {total}",
            )

        result = remove_objects.remove_objects(
            picture,
            painted,
            method=method,
            fills=fills,
            generative_side=generative_side,
            seed=seed,
            variations=variations,
            check_cancelled=runner._check_cancelled,
            report=report,
            on_region=_region_reporter(progress, width, height),
        )
    runner._log(
        f"Removed objects with {result.method} in {result.windows} windows "
        f"({time.monotonic() - started_at:.1f} s)."
    )
    if method == "auto":
        runner._remove_method = result.method
    notes.extend(result.notes)

    def chw(pixels: np.ndarray) -> Any:
        return torch.from_numpy(np.ascontiguousarray(pixels.transpose(2, 0, 1)))

    output = {**image, "tensor": chw(result.picture)}
    if result.variations:
        output["_variations"] = [(seed_n, chw(pixels)) for seed_n, pixels in result.variations]
    return output


@dataclass(frozen=True, slots=True)
class StepModel:
    """A step stage's catalog model, checked and loaded the way a fix's is, active on the
    engine while its handler runs."""

    path: str
    info: NormalizedModelInfo
    module: Any
    device: Any
    precision: Any


def _mixes_colours(pipeline: ImagePipeline, data: dict) -> bool:
    """Whether a stage of this job can mix a pixel's colour with its neighbours': any model
    or resize. A job of steps that only replace the alpha keeps every colour exactly."""
    if (
        pipeline.primary is not None
        or data.get("target_pixels")
        or float(data.get("output_scale") or 1) != 1
    ):
        return True
    for stage in pipeline.stages:
        step = step_registry.STEPS_BY_ID.get(stage.step_id)
        if step is None or not step.output_alpha:
            return True
    return False


# A step's handler returns the updated image; a step with `output_alpha` returns a matte
# (height x width, values 0..1) that the stage multiplies into the image's alpha.
StageImpl = Callable[
    [
        "ImageJobRunner",
        dict[str, Any],
        PipelineStage,
        int,
        Mapping[str, Any],
        ImageJobProgress,
        list[str],
    ],
    Any,
]
ModelStageImpl = Callable[
    [
        "ImageJobRunner",
        dict[str, Any],
        PipelineStage,
        int,
        Mapping[str, Any],
        ImageJobProgress,
        list[str],
        StepModel,
    ],
    Any,
]


BIREFNET_INPUT_SIZE = 1024


def _run_background_stage(runner, image, _stage, _index, _data, _progress, _notes, model):
    import torch
    import torch.nn.functional as F

    runner._check_cancelled()
    rgb = image["tensor"][:3].unsqueeze(0).to(dtype=torch.float32)
    size = rgb.shape[-2:]
    rgb = F.interpolate(
        rgb, size=(BIREFNET_INPUT_SIZE, BIREFNET_INPUT_SIZE), mode="bilinear", align_corners=False
    ).to(device=model.device, dtype=model.precision)
    mean = rgb.new_tensor((0.485, 0.456, 0.406)).view(1, 3, 1, 1)
    std = rgb.new_tensor((0.229, 0.224, 0.225)).view(1, 3, 1, 1)
    with torch.inference_mode():
        logits = model.module((rgb - mean) / std)
        matte = logits.sigmoid().float().cpu()
    runner._check_cancelled()
    return F.interpolate(matte, size=size, mode="bilinear", align_corners=False)[0, 0]


# Steps whose model is run again on the CPU when the graphics memory is not enough: Remove
# background is one 1024 px pass that no tile size, output scale or Safe memory setting makes
# smaller, and a Mac with 8 GB allows the GPU about 3.3 GiB (see docs/models/README.md).
CPU_RETRY_STEPS = frozenset({"remove_background"})
# Steps that run in FP16 on the Apple GPU when the precision is Auto. Measured on an M1 Pro with
# the real BiRefNet weights on six CC0 photos: the matte is the FP32 one to within 0.00017 mean
# |alpha difference| (edge band 0.011, IoU 0.9996 and up), in about half the memory (3.4 GiB
# against 6.2 GiB held by the driver) and 14 % faster.
HALF_ON_APPLE_GPU_STEPS = frozenset({"remove_background"})


def _is_accelerator(device: str) -> bool:
    """Whether a device id names a GPU PyTorch allocates on (the CPU needs no retry)."""
    return device.partition(":")[0] in {"mps", "cuda", "xpu"}


def step_precision(step_id: str, data: Mapping[str, Any]) -> str:
    """The precision a step's model is loaded with: Auto runs the steps in
    ``HALF_ON_APPLE_GPU_STEPS`` in FP16 on the Apple GPU, anything else is as chosen."""
    precision = str(data["precision"])
    if (
        precision == "auto"
        and step_id in HALF_ON_APPLE_GPU_STEPS
        and str(data["device"]).partition(":")[0] == "mps"
        and speed_mode_of(data) != FINEST
    ):
        return "fp16"
    return precision


def free_device_memory_now(device: str) -> None:
    """Flush the allocator's cache of ``device`` whatever it holds (``free_device_memory`` waits
    for a good many cached bytes)."""
    import torch

    from localsr.core import lowlight

    try:
        lowlight.free_device_memory(torch.device(device))
    except (RuntimeError, ValueError):
        gc.collect()


# What one part of Low light is expected to take until the parts have been timed.
LOWLIGHT_SECONDS_PER_PART = 0.1


def lowlight_strength(stage: PipelineStage) -> float:
    """The stage's ``lowlight_strength``, the registry's default when it names none."""
    return float(resolved_step_params(stage.step_id, stage.params)["lowlight_strength"])


def lowlight_network(model: StepModel) -> Any:
    """The HVI-CIDNet module itself: Low light pads and crops its input on its own."""
    return getattr(model.module, "model", model.module)


def _run_lowlight_stage(runner, image, stage, _index, data, progress, _notes, model):
    """Brighten the photo with HVI-CIDNet (core/lowlight.py). The colour and the alpha plane,
    the bit depth (the picture stays float) and the grey flag are kept as they are; a strength
    of 0 leaves the picture untouched and runs no model."""
    import torch

    from localsr.core import lowlight

    strength = lowlight_strength(stage)
    if strength <= 0.0:
        return image
    picture = image["tensor"].detach().to("cpu", torch.float32)
    height = int(picture.shape[-2])
    total = lowlight.piece_count(height, strength)
    done = [0]

    def step() -> None:
        runner._check_cancelled()
        done[0] = min(total, done[0] + 1)
        progress.pieces(
            done[0],
            total,
            seconds_each=LOWLIGHT_SECONDS_PER_PART,
            detail=f"Brightening: {done[0]} of {total}",
        )

    def retrying() -> None:
        done[0] = 0
        runner._log("Low light ran out of memory at the full size; trying the lighter analysis.")

    network = lowlight_network(model)
    pixels = lowlight.analysis_pixels(model.device, bool(data.get("safe_memory", True)))
    started_at = time.monotonic()
    # The lighter analysis is the fallback on a device that ran out of memory at the full one; a
    # device without room for it ends the job with the engine's memory message.
    analysis = lowlight.analyse_fitting(picture, network, model.device, pixels, step, retrying)
    result, _ = lowlight.render(
        picture,
        analysis,
        model.device,
        strength=strength,
        step=step,
        on_region=_region_reporter(progress, int(picture.shape[-1]), height, channels_last=False),
    )
    analysed = lowlight.analysis_size(analysis.height, analysis.width, analysis.pixels)
    runner._log(
        f"Low light analysed the photo at {analysed[1]} x {analysed[0]} px (noise "
        f"{analysis.sigma:.4f}) and applied {strength:.0%} in "
        f"{time.monotonic() - started_at:.1f} s."
    )
    return {**image, "tensor": result}


# Less cached than this is not worth a collection and a flush.
DEVICE_CACHE_FLUSH_BYTES = 128 * 1024 * 1024


def _cached_device_bytes(device) -> int:
    """What the allocator holds for ``device`` beyond its tensors in use (0 when unknown)."""
    import torch

    from localsr.core.hardware import mps_usable

    try:
        if device.type == "mps" and mps_usable():
            return max(
                0, torch.mps.driver_allocated_memory() - torch.mps.current_allocated_memory()
            )
        backend = {"cuda": torch.cuda, "xpu": getattr(torch, "xpu", None)}.get(device.type)
        if backend is not None:
            return max(0, backend.memory_reserved(device) - backend.memory_allocated(device))
    except (AttributeError, RuntimeError):
        pass
    return 0


def free_device_memory(device: str) -> None:
    """Hand the allocator's cached blocks back to the device when it holds a good many: collect
    what nothing refers to, then flush the cache (Apple GPU, CUDA, ROCm, XPU; other devices
    have none)."""
    import torch

    from localsr.core import lowlight

    try:
        target = torch.device(device)
    except (RuntimeError, ValueError):
        return
    if _cached_device_bytes(target) < DEVICE_CACHE_FLUSH_BYTES:
        return
    lowlight.free_device_memory(target)


def release_for_native_runtime(engine) -> None:
    """Let go of every model the engine holds, and of the device memory PyTorch keeps cached,
    before the native editing runtime runs: it takes most of the memory, and its admission
    counts what is still held as other apps' memory (as an edit does). The models of later
    steps are loaded again when they run."""
    import torch

    from localsr.core.hardware import mps_usable

    engine.release_models_except(set())
    gc.collect()
    if torch.cuda.is_available():
        torch.cuda.empty_cache()
    elif mps_usable():
        torch.mps.empty_cache()


def _run_dereflect_stage(runner, image, stage, _index, data, progress, _notes):
    """Remove reflections with WindowSeat (core/dereflect.py): tile by tile in the engine's own
    editing runtime, under the edit guard, with the stage's bundle (``model_path`` is its
    folder). The colour comes back at the photo's size in float, so a 16-bit photo keeps its
    depth; the alpha plane and the grey flag are kept as they are."""
    import torch

    from localsr.core import dereflect

    picture = image["tensor"].detach().to("cpu", torch.float32).permute(1, 2, 0).numpy()
    release_for_native_runtime(runner.engine)

    def tiles(done: int, total: int) -> None:
        progress.update(done, total, dereflect.PROCESSING_RESOLUTION)

    result = dereflect.run_stage(
        np.ascontiguousarray(picture[..., :3]),
        stage.model_id,
        Path(stage.model_path),
        str(data["device"]),
        runner.cancel_event,
        scratch=data.get("scratch_directory") or None,
        on_tile=tiles,
        log=runner._log,
        on_region=_region_reporter(progress, picture.shape[1], picture.shape[0]),
    )
    return {**image, "tensor": torch.from_numpy(np.ascontiguousarray(result.transpose(2, 0, 1)))}


def _text_scale(runner, out_shape: tuple[int, ...]) -> tuple[dict[str, Any], int]:
    """The photo the main model received and the factor the picture ``out_shape`` is of it."""
    source = runner._text_source
    _channels, height, width = (int(size) for size in source["tensor"].shape)
    if (
        out_shape[-2] % height
        or out_shape[-1] % width
        or out_shape[-2] // height != (out_shape[-1] // width)
    ):
        raise ValueError("The text step needs a picture that is a whole multiple of the photo.")
    return source, int(out_shape[-1]) // width


def _blend_text(runner, array: np.ndarray, stage, params, progress, notes: list[str]) -> None:
    """Remake the lines of text from the photo as the main model got it, and mix them into
    ``array`` (channels x height x width, float 0..1 or the integers of an output file) in
    place, window by window, by the mask and the stage's strength."""
    from localsr.core import text_recovery as text

    source, scale = _text_scale(runner, array.shape)
    src = source["tensor"]
    mask = runner.text_mask(source, stage, params)
    windows = text.plan_windows(mask)
    if not windows:
        note = "No text was found in this photo."
        runner._log(note)
        notes.append(note)
        return
    strength = float(params["text_strength"])
    started_at = time.monotonic()
    for done, window in enumerate(windows):
        runner._check_cancelled()
        progress.pieces(
            done,
            len(windows),
            seconds_each=TEXT_SECONDS_PER_WINDOW,
            detail=f"Restoring text: {done} of {len(windows)}",
        )
        for band, above, below in text.split_window(window, scale):
            runner._check_cancelled()
            crop = (
                src[:3, band.top - above : band.bottom + below, band.left : band.right]
                .detach()
                .cpu()
                .float()
                .numpy()
            )
            made = text.remake_window(crop, scale)[
                :, above * scale : (crop.shape[1] - below) * scale
            ]
            own = crop[:, above : crop.shape[1] - below]
            text.blend_window(array, band, scale, made, mask, strength, source=own)
    progress.pieces(
        len(windows),
        len(windows),
        seconds_each=TEXT_SECONDS_PER_WINDOW,
        detail=f"Restoring text: {len(windows)} of {len(windows)}",
    )
    runner._log(
        f"Text recovery remade {len(windows)} windows of text in "
        f"{time.monotonic() - started_at:.1f} s."
    )


def _text_wanted(runner, stage) -> bool:
    """Whether the Text stage has work: a main model to protect the lettering from (a job
    without one has nothing to do) and a strength above 0."""
    params = resolved_step_params(stage.step_id, stage.params)
    return runner._text_source is not None and float(params["text_strength"]) > 0.0


def _run_text_stage(runner, image, stage, _index, data, progress, notes):
    """Text recovery (core/text_recovery.py): the lines of text the detector finds, or the user
    paints in, are made again from the photo as it was before the main model ran, by plain
    resampling (measured to read back better than any catalog upscaler, see the module), and
    mixed into the result by the mask and the stage's strength. Nothing outside the mask changes.
    A job without a main model has nothing to protect the text from, so the step does nothing.
    The usual route is `_run_text_in_place`; this one serves a Text step that follows others."""
    import torch

    if not _text_wanted(runner, stage):
        return image
    params = resolved_step_params(stage.step_id, stage.params)
    out = image["tensor"].detach().cpu()
    if out.dtype != torch.float32 or not out.is_contiguous():
        out = out.to(torch.float32).contiguous()
    _blend_text(runner, out.numpy(), stage, params, progress, notes)
    return {**image, "tensor": out}


# The long side of the picture the in-place Text step hands the live preview.
STAGE_PREVIEW_SIDE = 1024

# What one window of the text step is expected to take until the windows have been timed.
TEXT_SECONDS_PER_WINDOW = 0.05


def _source_photo_for_faces(
    runner, image: Mapping[str, Any], photo: np.ndarray
) -> np.ndarray | None:
    """The cleaned pre-upscale RGB photo (0..1) when the primary stage enlarged it, else None."""
    import torch

    source = runner._text_source
    if source is None:
        return None
    if source.get("grayscale") and not image.get("grayscale"):
        return None
    src_tensor = source["tensor"]
    src_h, src_w = (int(size) for size in src_tensor.shape[-2:])
    out_h, out_w = photo.shape[:2]
    if (src_h, src_w) == (out_h, out_w) or src_h <= 0 or src_w <= 0:
        return None
    scale_x, scale_y = out_w / src_w, out_h / src_h
    if abs(scale_x - scale_y) > 0.05 * max(scale_x, scale_y):
        return None
    cpu = src_tensor[:3].detach().to("cpu", torch.float32)
    return np.ascontiguousarray(cpu.permute(1, 2, 0).numpy())


def _run_faces_stage(runner, image, stage, _index, data, progress, notes, model):
    """Restore the faces of the picture with LocalSR's face model (core/faces).

    Each face is found, aligned to a 512 px crop, restored and pasted back as the change only, so
    the rest of the picture is exactly as it was. The result is the model's whole change: the
    runner mixes it with the input by the stage's `strength`, like a fix's, and nothing outside
    the faces differs between the two. The colour planes after the first three, the alpha plane and
    the grey flag stay as they are.
    """
    import torch

    from localsr.core import face_detection
    from localsr.core.faces import restore as faces
    from localsr.core.faces.align import source_eye_distance
    from localsr.core.faces.model import torch_restorer

    if stage_strength(stage) <= 0.0:
        return image
    runner._check_cancelled()
    bundle = face_detection._detector_model_path(
        store=None, cancel_event=runner.cancel_event, allow_download=True
    )
    landmarker = face_detection.landmarker_for(bundle)
    tensor = image["tensor"].detach().to("cpu", torch.float32)
    photo = np.ascontiguousarray(tensor[:3].permute(1, 2, 0).numpy())
    started_at = time.monotonic()
    found = faces.find_faces(landmarker, photo, faces.FaceSettings())
    runner._check_cancelled()
    if not found:
        runner._log("Faces found no face in the picture.")
        notes.append("No faces were found.")
        return {**image, "_skip_preview": True, "_skipped_note": "No faces were found."}

    def step(done: int, total: int) -> None:
        runner._check_cancelled()
        progress.pieces(
            done, total, seconds_each=FACES_SECONDS_PER_FACE, detail=f"Faces: {done} of {total}"
        )

    # A graphics-driver or Core ML route compiles for one input shape: one face at a time.
    from localsr.core.cuda_tuning import select_cuda_face_batch

    one_at_a_time = hasattr(model.module, "export_state") or hasattr(model.module, "input_device")
    face_batch = 1 if one_at_a_time else select_cuda_face_batch(model.device)
    restore = torch_restorer(model.module, model.device, model.precision, batch=face_batch)
    small_path = face_detection.small_face_model_path(
        store=None, cancel_event=runner.cancel_event, allow_download=True
    )
    if small_path is None:
        result, report = faces.restore_faces(
            photo,
            found,
            restore,
            faces.FaceSettings(batch=face_batch),
            check_cancelled=runner._check_cancelled,
            progress=step,
            on_region=_region_reporter(progress, photo.shape[1], photo.shape[0]),
        )
    else:
        source_photo = _source_photo_for_faces(runner, image, photo)
        source_shape = source_photo.shape[:2] if source_photo is not None else photo.shape[:2]
        settings = faces.FaceSettings(
            batch=face_batch,
            min_source_eye_distance=faces.MIN_SOURCE_EYE_DISTANCE,
        )
        needs_small = any(
            face.eye_distance >= settings.min_eye_distance
            and settings.min_source_eye_distance
            <= source_eye_distance(face.five, photo.shape[:2], source_shape)
            < settings.small_eye_distance
            for face in found
        )
        loaded_small: str | None = None
        try:
            small_restore = None
            if needs_small:
                loaded_small = str(small_path)
                small_info = runner.model_adapter.inspect(loaded_small)
                small_device, small_precision = runner.engine.load_model(
                    loaded_small,
                    data["device"],
                    data["precision"],
                    small_info,
                    safe_memory=bool(data["safe_memory"]),
                )
                small_module, _, _ = runner.engine.loaded_model(loaded_small)
                small_single = hasattr(small_module, "export_state") or hasattr(
                    small_module, "input_device"
                )
                small_batch = 1 if small_single else select_cuda_face_batch(small_device)
                small_restore = torch_restorer(
                    small_module, small_device, small_precision, batch=small_batch
                )
            result, report = faces.restore_faces(
                photo,
                found,
                restore,
                settings,
                source_photo=source_photo,
                small_restore=small_restore,
                check_cancelled=runner._check_cancelled,
                progress=step,
                on_region=_region_reporter(progress, photo.shape[1], photo.shape[0]),
            )
        finally:
            if loaded_small is not None and loaded_small != stage.model_path:
                runner.engine.release_model(loaded_small)
    runner._log(f"Faces: {report.note()} {time.monotonic() - started_at:.1f} s.")
    notes.append(report.note())
    merged = tensor.clone()
    merged[:3] = torch.from_numpy(np.ascontiguousarray(result.transpose(2, 0, 1)))
    return {**image, "tensor": merged}


# Rough seconds one face takes (a placeholder for the progress bar until measured on the real
# model; the engine's own speed memory takes over after the first jobs).
FACES_SECONDS_PER_FACE = 4.0


# Dispatch non-primary stages by registry step id; new steps add one entry here.
IMAGE_STEP_HANDLERS: dict[str, StageImpl] = {
    "blur": _run_fix_model_stage,
    "jpeg": _run_fix_model_stage,
    "noise": _run_fix_model_stage,
    "colour": _run_colour_fix_stage,
    "restore": _run_fix_model_stage,
    "grain": _run_grain_stage,
    "dehalo": _run_sharpening_stage,
    "sharpen": _run_sharpening_stage,
    "repair": _run_repair_stage,
    "remove": _run_remove_stage,
    "text": _run_text_stage,
    # A model-bearing step whose model the engine does not load (`native_bundle`).
    "dereflect": _run_dereflect_stage,
}

# Step stages that bring a catalog model (`model_task`); each handler gets it loaded.
IMAGE_MODEL_STEP_HANDLERS: dict[str, ModelStageImpl] = {
    "remove_background": _run_background_stage,
    "lowlight": _run_lowlight_stage,
    "faces": _run_faces_stage,
}


def resolve_target(data: Mapping[str, Any]) -> Mapping[str, Any]:
    """The job with its target size settled for this photo: the exact pixels in
    ``target_pixels`` (every save resizes to them), the enlargement in ``target_factor`` and,
    for a main model with modes of its own, the mode in ``target_model_scale``. A target at or
    under the photo's size runs no model (``resample_only``). A job without a target is
    returned as it is."""
    ppi = check_ppi(data.get("output_ppi"))
    if data.get("target_size") is None:
        if ppi is not None:
            raise TargetSizeError("output_ppi needs a target size.")
        return data
    if data.get("output_scale") is not None:
        raise TargetSizeError("A job names a target size or an output scale, not both.")
    plan = plan_for(
        TargetSize.from_request(data["target_size"]), *source_size(str(data["image_path"]))
    )
    require_format_edges(data.get("output_format"), plan.width, plan.height)
    return {
        **data,
        "output_scale": 1 if plan.resample_only else None,
        "resample_only": plan.resample_only,
        "target_pixels": [plan.width, plan.height],
        "target_factor": plan.factor,
        "target_model_scale": plan.model_scale,
    }


def requested_scale(data: Mapping[str, Any]) -> int | None:
    """The scale a main model with modes of its own (x1, x2, x4) is asked for: the job's output
    scale, or the mode a target size needs."""
    if data.get("target_pixels") is not None:
        return data.get("target_model_scale")
    scale = data.get("output_scale")
    return None if scale is None else int(scale)


def primary_scale(pipeline: ImagePipeline, data: Mapping[str, Any]) -> int:
    """The factor the main model enlarges by: Kandinsky ImageSR's own x1, x2 or x4 for the
    requested scale, a catalog checkpoint's native scale, else the requested scale."""
    primary = pipeline.primary
    if primary is not None and kandinsky_sr.photo_model(primary.model_id) is not None:
        from localsr.image_models.kandinsky_sr import factor_for

        return factor_for(primary.kind, requested_scale(data))
    if primary is not None and vosr_sr.photo_model(primary.model_id) is not None:
        return vosr_sr.factor_for(primary.kind, requested_scale(data))
    if primary is not None and steppe_sr.photo_model(primary.model_id) is not None:
        return steppe_sr.factor_for(primary.kind, requested_scale(data))
    if primary is not None and seedvr2_photo.photo_model(primary.model_id) is not None:
        return seedvr2_photo.factor_for(primary.kind, requested_scale(data))
    model = CATALOG_BY_ID.get(primary.model_id) if primary else None
    return model.native_scale if model else int(data.get("output_scale") or 1)


# Primary steps that produce colour output from monochrome sources.
_PRIMARY_GRAYSCALE_CLEARING_STEPS: frozenset[str] = frozenset({"colour"})


class ImageJobRunner:
    # The device a model step of this job ran on, until its memory has been handed back.
    _stepped_device: str | None = None
    # The photo as the main model received it (set before the main model runs), and the text
    # mask found on it (core/text_recovery.py); both belong to one job.
    _text_source: dict[str, Any] | None = None
    _text_found: tuple[np.ndarray, int] | None = None

    def __init__(
        self,
        *,
        engine: InferenceEngine,
        model_adapter: ModelAdapter,
        cancel_event: threading.Event,
        emit: Callable[[WorkerMessage], None],
        emit_preview: Callable[[PreviewPacket], None],
        preview_factory: Callable[..., LatestPreviewEncoder] = LatestPreviewEncoder,
        keep_partial: Callable[[], bool] | None = None,
        save_pipeline: SavePipeline | None = None,
        overlap_save: bool = False,
        result_previews: Any = None,
        patch_preview: bool = False,
    ) -> None:
        # Whether a stop keeps the finished tiles of the upscaling step (the host asks).
        self.keep_partial = keep_partial
        # Keeps a finished result's preview for the host's request (ResultPicturePreview).
        # The server's ResultPreviewService: the finished picture's preview goes there.
        self.result_previews = result_previews
        self.patch_preview = patch_preview
        self.engine = engine
        self.model_adapter = model_adapter
        self.cancel_event = cancel_event
        self.emit = emit
        self.emit_preview = emit_preview
        self.preview_factory = preview_factory
        self.save_pipeline = save_pipeline
        self.overlap_save = overlap_save
        # The fill an ``auto`` Remove objects step used in the current job (JobCompleted).
        self._remove_method = ""

    def run(self, job_id: str, data: Mapping[str, Any]) -> None:
        fmt = str(data["output_format"]).lower()
        explicit_depth = data.get("output_bit_depth")
        photo_bit_depth = data.get("photo_bit_depth")
        bit_depth = resolve_output_bit_depth(
            fmt,
            output_bit_depth=int(explicit_depth) if explicit_depth is not None else None,
            photo_bit_depth=str(photo_bit_depth) if photo_bit_depth is not None else None,
            source_path=data.get("image_path"),
            expected_source_file_identity=data.get("expected_source_file_identity"),
        )
        if photo_bit_depth is not None or fmt in ("fits", "dng"):
            data = {**data, "output_bit_depth": bit_depth}
        require_output_format(
            str(data["output_format"]),
            **({"output_bit_depth": bit_depth} if bit_depth != 8 else {}),
        )
        if fmt == "dng":
            # A photo that cannot become a DNG is refused now, not after its inference.
            prepare_dng_source(data["image_path"])
        started_at = time.monotonic()
        data = resolve_target(data)
        self.engine.neural_engine_enabled = bool(data.get("neural_engine", True))
        self.engine.status_callback = lambda message: self.emit(
            EngineStatus(job_id=job_id, message=message)
        )
        self.model_adapter.status_callback = self.engine.status_callback
        self.model_adapter.cancel_event = self.cancel_event
        self._take_engine_notes()
        self._remove_method = ""
        self._text_source = None
        self._text_found = None
        pipeline = resolve_image_pipeline(
            raw_stages=data.get("stages"),
            model_path=str(data["model_path"]),
            output_scale=data.get("output_scale"),
            resample_only=bool(data.get("resample_only")),
        )
        # The engine cache otherwise keeps every upscaler used since the engine started. A
        # fix runs alone: the upscaler is loaded after it, not kept beside it, unless it is an
        # already-loaded Kandinsky ImageSR bundle and memory allows keeping it resident.
        first_preprocess_model = next(
            (stage.model_path for stage in pipeline.preprocess_stages if _engine_model(stage)),
            None,
        )
        preprocess_needs_vram = first_preprocess_model is not None or any(
            (
                (step := step_registry.STEPS_BY_ID.get(stage.step_id)) is not None
                and step.native_bundle
            )
            or (stage.step_id in ("remove", "repair") and bool(stage.model_path))
            for stage in pipeline.preprocess_stages
        )
        if first_preprocess_model is not None:
            keep = {first_preprocess_model}
            resident_key = _resident_kandinsky_key(self.engine, pipeline, data)
            if resident_key is not None:
                keep.add(resident_key)
        elif preprocess_needs_vram:
            keep = set()
        else:
            keep = {stage.model_path for stage in pipeline.stages if _engine_model(stage)}
            if (
                pipeline.primary is not None
                and pipeline.primary.model_path
                and seedvr2_photo.photo_model(pipeline.primary.model_id) is not None
            ):
                try:
                    keep.add(str(Path(pipeline.primary.model_path).resolve()))
                except OSError:
                    pass
            if (
                pipeline.primary is not None
                and pipeline.primary.model_path
                and steppe_sr.photo_model(pipeline.primary.model_id) is not None
            ):
                keep.add(
                    steppe_sr.cache_key(pipeline.primary.model_path, pipeline.primary.model_id)
                )
                try:
                    keep.add(
                        steppe_sr.cache_key(
                            Path(pipeline.primary.model_path).resolve(), pipeline.primary.model_id
                        )
                    )
                except OSError:
                    pass
        self.engine.release_models_except(keep)
        scratch = data.get("scratch_directory")
        if scratch and data.get("expected_scratch_dir_identity") is None:
            cleanup_stale_work_files(scratch)

        step_files: StepFiles | None = None
        if data.get("automatic_device") and getattr(self.engine, "available_devices", None):
            from localsr.core import hardware

            resolved = hardware.resolve_device_for_family(
                self.engine.available_devices,
                requested_device=str(data["device"]),
                automatic=True,
            )
            picked = resolved.get("device_id")
            if isinstance(picked, str) and picked and picked != data["device"]:
                data = {**data, "device": picked}
        self.engine.automatic_device = bool(data.get("automatic_device", False))
        self.engine.cpu_on_mismatch = True
        try:
            # Ownership begins before image decoding: corrupt media must also
            # release an encoder, and failed writes must release every memmap.
            kept_writer: list[OutputWriter | None] = [None]
            with ExitStack() as resources:
                preview = self.preview_factory(
                    self.emit_preview,
                    lambda message: self.emit(LivePreviewWarning(job_id=job_id, message=message)),
                    enabled=bool(data.get("preview_enabled", True)),
                    max_fps=float(data.get("preview_max_fps", 2.0)),
                    max_dimension=int(data.get("preview_max_dimension", 1280)),
                )
                resources.callback(preview.close)
                progress = ImageJobProgress(
                    job_id,
                    pipeline,
                    data["device"],
                    self.emit,
                    preview,
                    request=_speed_request(data, self.engine),
                    backend=lambda stage: stage_backend_of(self.engine, stage),
                )
                self._check_cancelled()
                self._log("Loading image...")
                manager = ImageManager()
                manager.fill_transparent = _mixes_colours(pipeline, data)
                # RAW denoise is the decode of a camera RAW photo, not a stage on its pixels.
                raw_index, raw_stage = next(
                    (
                        (position, stage)
                        for position, stage in enumerate(pipeline.preprocess_stages)
                        if stage.step_id == raw_denoise.STEP_ID
                    ),
                    (None, None),
                )
                load_kw: dict[str, Any] = {}
                raw_windows: list[int] = []
                if raw_stage is not None:
                    progress.start(raw_index, raw_stage)
                    load_kw["raw_denoise"] = self._raw_denoise_request(
                        raw_stage, progress, raw_windows
                    )
                if bit_depth == 16:
                    load_kw["bit_depth"] = 16
                if is_fits_input(data["image_path"]):
                    # FITS output always preserves raw linear values; display stretch applies
                    # only to screen previews and non-FITS outputs (PNG/TIFF/JPEG).
                    load_kw["fits_stretch"] = (
                        "none" if fmt == "fits" else str(data.get("fits_stretch") or "auto")
                    )
                if data.get("expected_source_file_identity") is not None:
                    load_kw["expected_source_file_identity"] = data["expected_source_file_identity"]
                image = manager.load(data["image_path"], **load_kw)
                if raw_stage is not None:
                    progress.work_finished()
                    if not raw_windows:
                        # The photo was developed the ordinary way: nothing of the step to time.
                        progress.skip_measurement()
                height, width = image["tensor"].shape[-2:]
                target_pixels = (
                    (int(data["target_pixels"][0]), int(data["target_pixels"][1]))
                    if data.get("target_pixels")
                    else None
                )
                progress.configure_work(
                    width,
                    height,
                    primary_scale(pipeline, data),
                    output_format=str(data.get("output_format") or ""),
                    output_bit_depth=bit_depth,
                    output_scale=int(data["output_scale"]) if data.get("output_scale") else None,
                    target_pixels=target_pixels,
                    alpha=manager.alpha_channel is not None,
                )
                if raw_stage is not None:
                    # After configure_work, so its speed is learnt per megapixel of the photo.
                    progress.complete(raw_index, raw_stage)
                self._log("Starting inference pipeline...")
                processing_started_at = time.monotonic()
                working_image = image
                notes: list[str] = []
                if pipeline.preprocess_stages and self.save_pipeline is not None:
                    self.save_pipeline.drain()
                picture_limit = data.get("stage_picture_max_dimension")
                if (
                    picture_limit
                    and data.get("stage_results_directory")
                    and (pipeline.preprocess_stages)
                ):
                    step_files = StepFiles(
                        str(data["stage_results_directory"]),
                        self._log,
                        bit_depth=bit_depth,
                    )
                resized_before_finish = False
                for index, stage in enumerate(pipeline.preprocess_stages):
                    if stage.step_id == raw_denoise.STEP_ID:
                        continue
                    if (
                        pipeline.primary is None
                        and target_pixels is not None
                        and not resized_before_finish
                        and stage.step_id in STEPS_BY_ID
                        and STEPS_BY_ID[stage.step_id].phase in _POST_PRIMARY_PHASES
                    ):
                        working_image = _resize_working_image(
                            working_image, target_pixels, bit_depth
                        )
                        resized_before_finish = True
                    working_image = self._run_stage(
                        working_image,
                        stage,
                        index,
                        data,
                        progress,
                        notes,
                        picture_limit=int(picture_limit) if picture_limit else None,
                        step_files=step_files,
                    )
                    if not working_image.get("grayscale", True):
                        manager.grayscale = False
                    if "alpha_image" in working_image:
                        manager.alpha_channel = working_image["alpha_image"]
                self._check_cancelled()
                self._text_source = working_image
                self.prepare_text(pipeline, working_image)
                primary_clears_grayscale = (
                    pipeline.primary is not None
                    and pipeline.primary.step_id in _PRIMARY_GRAYSCALE_CLEARING_STEPS
                )
                try:
                    writer, info = self._primary(
                        working_image,
                        pipeline,
                        data,
                        progress,
                        resources,
                        kept_writer=kept_writer,
                    )
                except TilesStopped as stopped:
                    resources.callback(stopped.writer.cleanup)
                    colour = stopped.info is not None and stopped.info.architecture == "DDColor"
                    if colour or primary_clears_grayscale:
                        manager.grayscale = False
                    if self.save_pipeline is not None:
                        self.save_pipeline.drain()
                    self._save_finished_part(
                        job_id, data, manager, image, working_image, stopped, started_at
                    )
                    return
                if info.architecture == "DDColor" or primary_clears_grayscale:
                    manager.grayscale = False
                if "alpha_image" in working_image:
                    manager.alpha_channel = working_image["alpha_image"]
                if pipeline.postprocess_stages:
                    finish_scale = (
                        info.scale
                        if target_pixels is not None
                        else int(data.get("output_scale") or info.scale)
                    )
                    try:
                        writer, resized = self._run_postprocess(
                            writer,
                            working_image,
                            pipeline,
                            data,
                            progress,
                            notes,
                            resources,
                            manager,
                            native_scale=info.scale,
                            finish_scale=finish_scale,
                            target_pixels=target_pixels,
                            kept_writer=kept_writer,
                        )
                    except StepsStopped as stopped:
                        if self.save_pipeline is not None:
                            self.save_pipeline.drain()
                        self._save_without_steps(
                            job_id, data, manager, image, info, stopped, notes, started_at
                        )
                        return
                    if resized and target_pixels is None and finish_scale != info.scale:
                        info = replace(info, scale=finish_scale)
                # Every step is done: a stop that keeps the finished part saves it whole, and
                # from here on no stop throws the result away.
                if self._discard_signal().is_set():
                    raise InterruptedError("Cancelled before the output was saved.")
                shape = getattr(writer, "shape", None)
                native_h, native_w = (int(shape[1]), int(shape[2])) if shape is not None else (0, 0)
                output_pixels = native_w * native_h
                save_out_pixels = _planned_output_pixels(data, native_w, native_h, info.scale)
                has_alpha = manager.alpha_channel is not None
                if (
                    self.save_pipeline is not None
                    and self.overlap_save
                    and not self.save_pipeline.exceeds_threshold(
                        output_pixels,
                        bit_depth,
                        output_format=fmt,
                        out_pixels=save_out_pixels,
                        alpha=has_alpha,
                    )
                ):
                    notes.extend(self._take_engine_notes())
                    save_image = {
                        "icc_profile": image.get("icc_profile"),
                        "safe_exif": image.get("safe_exif", {}),
                    }
                    for key in ("fits_header", "fits_mono", "fits_value_range"):
                        if image.get(key) is not None:
                            save_image[key] = image[key]
                    inf_start = (
                        progress.inference_started_at
                        if progress.inference_started_at is not None
                        else processing_started_at
                    )
                    task_save_bytes = _overlap_save_bytes(
                        output_pixels,
                        bit_depth,
                        output_format=fmt,
                        out_pixels=save_out_pixels,
                        alpha=has_alpha,
                    )
                    kept_writer[0] = writer
                    del image, working_image
                    try:
                        self.save_pipeline.submit(
                            _SaveTask(
                                job_id=job_id,
                                manager=manager,
                                writer=writer,
                                image=save_image,
                                info=info,
                                data=dict(data),
                                notes=notes,
                                started_at=started_at,
                                inference_started_at=inf_start,
                                emit=self.emit,
                                log=self._log,
                                progress=progress,
                                preview=self._result_preview(job_id, data),
                                save_bytes=task_save_bytes,
                                actual_devices=self._automatic_actual_devices(data),
                                remove_method=self._remove_method,
                            )
                        )
                    except BaseException:
                        kept_writer[0] = None
                        raise
                    return
                if self.save_pipeline is not None:
                    self.save_pipeline.drain()
                self._log("Writing final output...")
                save_message = emit_save_status(self.emit, job_id, writer, info, data)
                with progress.saving(
                    detail=save_message, strips=lambda: getattr(manager, "wrote_in_strips", False)
                ):
                    notes.extend(
                        self._save(
                            manager, writer, image, info, data, self._result_preview(job_id, data)
                        )
                    )
                notes.extend(self._take_engine_notes())
            if step_files is not None:
                step_files.finish()
            completed_at = time.monotonic()
            self.emit(
                JobCompleted(
                    job_id=job_id,
                    elapsed_seconds=completed_at - started_at,
                    inference_seconds=completed_at
                    - (
                        progress.inference_started_at
                        if progress.inference_started_at is not None
                        else processing_started_at
                    ),
                    output_path=data["output_path"],
                    notes=" ".join(notes),
                    output_sha256=getattr(manager, "last_published_sha256", None) or "",
                    timing_ns=getattr(manager, "last_published_ns", None),
                    actual_devices=self._automatic_actual_devices(data),
                    remove_method=self._remove_method,
                )
            )
        except InterruptedError:
            seedvr2_photo.release_cached(self.engine)
            self.emit(JobCancelled(job_id=job_id))
        finally:
            self.engine.automatic_device = False
            self.engine.cpu_on_mismatch = False
            if step_files is not None and not step_files.finished:
                step_files.discard()
            self._free_after_steps()

    def prepare_text(self, pipeline: ImagePipeline, picture: dict[str, Any]) -> None:
        """Find the lines of text before the main model starts. The detector is fetched and
        opened here, so that a job which cannot have it (offline, a damaged file, a broken
        ONNX Runtime) ends at once and not after the minutes the main model takes."""
        stage = next((s for s in pipeline.postprocess_stages if s.step_id == "text"), None)
        if stage is None or not _text_wanted(self, stage):
            return
        try:
            self.text_mask(picture, stage, resolved_step_params(stage.step_id, stage.params))
        except InterruptedError:
            raise
        except Exception as error:  # noqa: BLE001
            raise PipelineStageError(stage, str(error)) from error

    def text_mask(
        self, picture: dict[str, Any], stage: PipelineStage, params: Mapping[str, Any]
    ) -> np.ndarray:
        """The job's text mask (float32, photo height x width, 0..1): the detector's lines on
        ``picture`` grown and softened, with the stage's own edit applied. Made once per job."""
        from localsr.core import text_recovery as text

        if self._text_found is not None:
            return self._text_found[0]
        tensor = picture["tensor"]
        height, width = (int(size) for size in tensor.shape[-2:])
        rgb = np.ascontiguousarray(
            tensor[:3].detach().cpu().float().clamp(0, 1).mul(255).round().byte().numpy()
        ).transpose(1, 2, 0)
        if rgb.shape[2] == 1:
            rgb = np.repeat(rgb, 3, axis=2)
        edit = load_mask(stage.mask_path, width, height) if stage.mask_path else None
        session = text.open_detector(
            text.detector_file(cancel_event=self.cancel_event, log=self._log)
        )
        self._check_cancelled()
        mask, boxes = text.photo_mask(
            session,
            np.ascontiguousarray(rgb),
            sensitivity=float(params["text_sensitivity"]),
            grow=int(params["text_grow"]),
            edit=edit,
        )
        self._log(f"Text recovery found {len(boxes)} lines of text.")
        self._text_found = (mask, len(boxes))
        return mask

    def _raw_denoise_request(
        self, stage: PipelineStage, progress: ImageJobProgress, windows: list[int]
    ) -> raw_denoise.RawDenoiseRequest:
        """The loader's request for the job's RAW denoise stage: its model, the ISO the user set,
        and progress and stop callbacks that work like any step's. ``windows`` gets the count
        of windows done, so the caller can tell whether the network ran at all."""
        iso = resolved_step_params(stage.step_id, stage.params)["iso"]
        seconds = raw_denoise.SECONDS_PER_WINDOW.get(stage.model_id, 0.3)

        def report(done: int, total: int) -> None:
            windows[:] = [done]
            progress.pieces(
                done,
                total,
                seconds_each=seconds,
                detail=f"Cleaning RAW noise: {done} of {total}",
            )

        return raw_denoise.RawDenoiseRequest(
            model_id=stage.model_id,
            model_path=stage.model_path,
            iso=None if iso is None else int(iso),
            progress=report,
            should_stop=self.cancel_event.is_set,
        )

    def _automatic_actual_devices(self, data: Mapping[str, Any]) -> list[str]:
        return self.engine.automatic_actual_devices if data.get("automatic_device") else []

    def _take_engine_notes(self) -> list[str]:
        """What the engine's backends said about the route they took, once per job."""
        take: Callable[[], list[str]] | None = getattr(self.engine, "take_notes", None)
        return take() if callable(take) else []

    def _run_stage(
        self,
        image: dict[str, Any],
        stage: PipelineStage,
        index: int,
        data: Mapping[str, Any],
        progress: ImageJobProgress,
        notes: list[str],
        *,
        picture_limit: int | None = None,
        step_files: StepFiles | None = None,
        make_preview: bool = True,
    ) -> dict[str, Any]:
        self._check_cancelled()
        progress.start(index, stage)
        step = step_registry.STEPS_BY_ID.get(stage.step_id)
        # The engine loads a step's catalog model; a native bundle runs in its handler.
        brings_model = step is not None and is_model_step_stage(step) and not step.native_bundle
        handlers: Mapping[str, Any] = (
            IMAGE_MODEL_STEP_HANDLERS if brings_model else IMAGE_STEP_HANDLERS
        )
        if stage.step_id not in handlers:
            raise PipelineStageError(
                stage, f"No implementation registered for step {stage.step_id!r}."
            )
        try:
            import torch

            if brings_model:
                result = self._run_model_step(image, stage, index, data, progress, notes)
            else:
                result = IMAGE_STEP_HANDLERS[stage.step_id](
                    self, image, stage, index, data, progress, notes
                )
            progress.work_finished()
            skipped_note: str | None = None
            variations: list[tuple[int, Any]] = []
            if step is not None and step.output_alpha:
                output_image = _with_matte(image, result, stage, data)
                skip_preview = False
            else:
                output_image = result
                skip_preview = bool(output_image.pop("_skip_preview", False))
                skipped_note = output_image.pop("_skipped_note", None)
                variations = output_image.pop("_variations", [])
                if skipped_note is None and stage_strength(stage) < 1.0:
                    s_val = stage_strength(stage)
                    in_t = image["tensor"]
                    out_t = output_image["tensor"]
                    if (
                        isinstance(in_t, torch.Tensor)
                        and isinstance(out_t, torch.Tensor)
                        and in_t.shape == out_t.shape
                        and in_t.dtype == torch.float32
                        and out_t.dtype == torch.float32
                    ):
                        mixed_tensor = torch.lerp(
                            in_t.detach().cpu(), out_t.detach().cpu(), float(s_val)
                        ).clamp_(0.0, 1.0)
                    else:
                        mixed = apply_strength(s_val, in_t, out_t)
                        mixed_tensor = torch.from_numpy(np.ascontiguousarray(mixed))
                    output_image = {
                        **output_image,
                        "tensor": mixed_tensor,
                    }
                if stage.mask_path and not (
                    step is not None and (step.blends_mask_itself or step.mask_edits_detection)
                ):
                    blended = _apply_stage_mask(stage, image["tensor"], output_image["tensor"])
                    output_image = {
                        **output_image,
                        "tensor": torch.from_numpy(np.ascontiguousarray(blended)),
                    }
            pixels: np.ndarray | None = None
            if make_preview and not skip_preview:
                pixels = _display_pixels(output_image["tensor"])
                _, height, width = pixels.shape
                progress.preview.submit(
                    job_id=progress.job_id,
                    preview_kind="tile",
                    pixels=pixels,
                    force=True,
                    output_x=0,
                    output_y=0,
                    output_width=int(width),
                    output_height=int(height),
                    image_width=int(width),
                    image_height=int(height),
                    active_tile_size=max(int(width), int(height)),
                    stage_index=index,
                )
            flush_preview = getattr(progress.preview, "flush", None)
            if callable(flush_preview):
                flush_preview()
            if picture_limit is not None:
                self.emit(
                    self._stage_result(
                        progress,
                        index,
                        stage,
                        output_image,
                        pixels,
                        skipped_note,
                        picture_limit,
                        step_files,
                        variations,
                    )
                )
            progress.complete(index, stage)
            return output_image
        except InterruptedError:
            raise
        except PipelineStageError:
            raise
        except Exception as error:  # noqa: BLE001
            raise PipelineStageError(stage, str(error)) from error

    def _stage_result(
        self,
        progress: ImageJobProgress,
        index: int,
        stage: PipelineStage,
        image: dict[str, Any],
        pixels: np.ndarray | None,
        skipped_note: str | None,
        picture_limit: int,
        step_files: StepFiles | None = None,
        variations: list[tuple[int, Any]] | None = None,
    ) -> StageResult:
        """The 320 px live preview is too small to stand in for the photo between steps, so
        the viewer gets the step's picture at its own size limit."""
        result = StageResult(
            job_id=progress.job_id,
            stage_index=index,
            stage_count=len(progress.pipeline.stages),
            step=stage.step_id,
            fix=stage.fix or "",
        )
        if skipped_note is not None:
            result.skipped = True
            result.note = skipped_note
            return result
        try:
            if pixels is None:
                pixels = _display_pixels(image["tensor"])
            _, height, width = pixels.shape
            encoded, preview_width, preview_height = encode_stage_picture(
                pixels, picture_limit, image.get("alpha_image")
            )
        except Exception as error:  # noqa: BLE001 - a missing picture must not stop the job
            self._log(f"The picture after step {index + 1} could not be made: {error}")
            return result
        result.width, result.height = int(width), int(height)
        if step_files is not None:
            result.image_path = step_files.submit(index, pixels, image.get("alpha_image"))
        for number, (seed, tensor) in enumerate(variations or (), start=1):
            # The other pictures a step made to choose from (Remove objects' variations):
            # each one's seed, and its file beside the step's own when the job keeps them.
            entry: dict[str, Any] = {"seed": int(seed)}
            if step_files is not None:
                entry["image_path"] = step_files.submit_variation(
                    index, number, _display_pixels(tensor), image.get("alpha_image")
                )
            result.variations.append(entry)
        result.jpeg_base64 = encoded
        result.preview_width, result.preview_height = preview_width, preview_height
        return result

    def _run_model_step(
        self,
        image: dict[str, Any],
        stage: PipelineStage,
        index: int,
        data: Mapping[str, Any],
        progress: ImageJobProgress,
        notes: list[str],
    ) -> Any:
        """Run a step stage's model with the device's cached memory handed back first.

        A step is one big forward pass (Remove background holds about 6 GiB in FP32 and 3.4 GiB
        in FP16 at its 1024 px) and the allocator keeps the blocks it used. Left alone, the next step or job in the
        same worker finds the device's allowance full of blocks that do not fit its request,
        and runs out of memory while nothing is in use. The blocks of this step go back
        when the job has finished (``_free_after_steps``), not while the photo waits.
        """
        self._stepped_device = str(data["device"])
        free_device_memory(self._stepped_device)
        return self._load_and_run_model_step(image, stage, index, data, progress, notes)

    def _free_after_steps(self) -> None:
        """After a job that ran model steps: hand the blocks they used back to the device."""
        device, self._stepped_device = self._stepped_device, None
        if device is not None:
            free_device_memory(device)

    def _load_and_run_model_step(
        self,
        image: dict[str, Any],
        stage: PipelineStage,
        index: int,
        data: Mapping[str, Any],
        progress: ImageJobProgress,
        notes: list[str],
    ) -> Any:
        """Run a step stage's model on the chosen device. A step that is allowed a second try
        and runs out of graphics memory there is run again on the CPU in FP32."""
        retry = stage.step_id in CPU_RETRY_STEPS and _is_accelerator(str(data["device"]))
        precision = step_precision(stage.step_id, data)
        try:
            return self._load_and_run_step_on(
                image, stage, index, {**data, "precision": precision}, progress, notes
            )
        except NonFiniteOutput:
            # A model that gives NaN in FP16 (NAFNet's depthwise convolutions on some graphics
            # backends) is run again in FP32 on the same device.
            if precision == "fp32":
                raise
            self._log(f"{stage.kind} stage gave NaN in {precision}; running it in FP32.")
            return self._load_and_run_step_on(
                image, stage, index, {**data, "precision": "fp32"}, progress, notes
            )
        except Exception as error:  # noqa: BLE001 - only a full graphics allocator is retried
            if not retry or not is_device_out_of_memory(error):
                raise
            self._log(f"{stage.kind} stage ran out of graphics memory; trying the CPU.")
        free_device_memory_now(str(data["device"]))
        notes.append(
            f"{step_registry.STEPS_BY_ID[stage.step_id].label} ran on the CPU: "
            "the graphics memory was not enough for it."
        )
        return self._load_and_run_step_on(
            image, stage, index, {**data, "device": "cpu", "precision": "fp32"}, progress, notes
        )

    def _load_and_run_step_on(
        self,
        image: dict[str, Any],
        stage: PipelineStage,
        index: int,
        data: Mapping[str, Any],
        progress: ImageJobProgress,
        notes: list[str],
    ) -> Any:
        """Load a step stage's model as a fix's is loaded, run its handler, release it."""
        self._log(f"Running {stage.kind} stage with {stage.model_id}...")
        seedvr2_photo.release_cached(self.engine)
        try:
            info = self.model_adapter.inspect(stage.model_path)
            device, precision = self.engine.load_model(
                stage.model_path,
                data["device"],
                data["precision"],
                info,
                safe_memory=bool(data["safe_memory"]),
            )
            self._check_cancelled()
            model = StepModel(
                path=stage.model_path,
                info=info,
                module=self.engine.active_model,
                device=device,
                precision=precision,
            )
            return IMAGE_MODEL_STEP_HANDLERS[stage.step_id](
                self, image, stage, index, data, progress, notes, model
            )
        finally:
            self.engine.release_model(stage.model_path)
            self.model_adapter.release()

    def _run_postprocess(
        self,
        writer: OutputWriter,
        working_image: dict[str, Any],
        pipeline: ImagePipeline,
        data: Mapping[str, Any],
        progress: ImageJobProgress,
        notes: list[str],
        resources: ExitStack,
        manager: ImageManager,
        *,
        native_scale: int,
        finish_scale: int,
        target_pixels: tuple[int, int] | None = None,
        kept_writer: list[OutputWriter | None] | None = None,
    ) -> tuple[OutputWriter, bool]:
        assert pipeline.primary_index is not None
        start_index = pipeline.primary_index + 1
        native_pixels = np.asarray(writer.get_array())
        stages = list(pipeline.postprocess_stages)
        if self._stop_keeps():
            # The stop came with the last tile: the main model's result is all there is.
            raise StepsStopped(writer, native_scale, stages, False)
        if (
            stages
            and stages[0].step_id == "text"
            and native_pixels.flags.writeable
            and _text_wanted(self, stages[0])
        ):
            # Text only needs its windows: they are mixed straight into the output's memmap, and
            # the whole picture never becomes a float tensor (4.6 GB for 24 MP at x4). It runs
            # at the model's own scale; any final resize for the steps after it follows.
            try:
                self._run_text_in_place(
                    native_pixels, stages[0], start_index, data, progress, notes
                )
            except InterruptedError as stop:
                if self._stop_keeps():
                    raise StepsStopped(writer, native_scale, stages, True) from stop
                raise
            stages, start_index = stages[1:], start_index + 1
            if not stages:
                return writer, False
        pixels = final_scale_pixels(
            native_pixels, native_scale, finish_scale, target_pixels=target_pixels
        )
        post_image = writer_image(working_image, pixels)
        if target_pixels is None:
            data = {**data, "output_scale": finish_scale}
        for offset, stage in enumerate(stages):
            try:
                post_image = self._run_stage(
                    post_image, stage, start_index + offset, data, progress, notes
                )
            except InterruptedError as stop:
                if self._stop_keeps():
                    picture = self._tensor_writer(post_image, data, resources, kept_writer)
                    stopped_scale = native_scale if target_pixels is not None else finish_scale
                    raise StepsStopped(picture, stopped_scale, stages[offset:], True) from stop
                raise
            if not post_image.get("grayscale", True):
                manager.grayscale = False
            if "alpha_image" in post_image:
                manager.alpha_channel = post_image["alpha_image"]
        return self._tensor_writer(post_image, data, resources, kept_writer), True

    def _tensor_writer(
        self,
        post_image: dict[str, Any],
        data: Mapping[str, Any],
        resources: ExitStack,
        kept_writer: list[OutputWriter | None] | None,
    ) -> OutputWriter:
        """The picture of the steps after the main model, as an output file's pixels."""
        import torch

        bit_depth = int(data.get("output_bit_depth") or 8)
        if str(data.get("output_format") or "").lower() == "fits":
            final_pixels = np.ascontiguousarray(
                post_image["tensor"].detach().cpu().float().numpy(), dtype=np.float32
            )
            out_dtype: Any = np.float32
        elif bit_depth == 16:
            final_pixels = (
                post_image["tensor"]
                .detach()
                .cpu()
                .clamp(0, 1)
                .mul(65535.0)
                .round()
                .to(torch.int32)
                .numpy()
                .astype(np.uint16, copy=False)
            )
            out_dtype = np.uint16
        else:
            final_pixels = (
                post_image["tensor"].detach().cpu().clamp(0, 1).mul(255).round().byte().numpy()
            )
            out_dtype = np.uint8
        out_writer = OutputWriter(
            final_pixels.shape,
            dtype=out_dtype,
            temporary_directory=data.get("scratch_directory"),
            expected_dir_identity=data.get("expected_scratch_dir_identity"),
        )
        self._register_writer(resources, out_writer, kept_writer)
        out_writer.mmap[:] = final_pixels
        out_writer.mmap.flush()
        return out_writer

    def _run_text_in_place(
        self,
        pixels: np.ndarray,
        stage: PipelineStage,
        index: int,
        data: Mapping[str, Any],
        progress: ImageJobProgress,
        notes: list[str],
    ) -> None:
        """The Text stage on the output file's own array: the same work as `_run_stage` does for
        a tensor, with a small picture for the preview instead of the whole output."""
        self._check_cancelled()
        progress.start(index, stage)
        try:
            _blend_text(
                self,
                pixels,
                stage,
                resolved_step_params(stage.step_id, stage.params),
                progress,
                notes,
            )
            stride = max(1, -(-max(pixels.shape[-2:]) // STAGE_PREVIEW_SIDE))
            shown = np.asarray(pixels[:, ::stride, ::stride])
            if np.issubdtype(shown.dtype, np.floating):
                shown = np.clip(np.rint(shown * 255.0), 0, 255).astype(np.uint8)
            elif shown.dtype == np.uint16:
                shown = (shown >> 8).astype(np.uint8)
            height, width = (int(size) for size in shown.shape[-2:])
            progress.preview.submit(
                job_id=progress.job_id,
                preview_kind="tile",
                pixels=np.ascontiguousarray(shown),
                force=True,
                output_x=0,
                output_y=0,
                output_width=width,
                output_height=height,
                image_width=width,
                image_height=height,
                active_tile_size=max(width, height),
                stage_index=index,
            )
            flush_preview = getattr(progress.preview, "flush", None)
            if callable(flush_preview):
                flush_preview()
            progress.complete(index, stage)
        except InterruptedError:
            raise
        except PipelineStageError:
            raise
        except Exception as error:  # noqa: BLE001
            raise PipelineStageError(stage, str(error)) from error

    @staticmethod
    def _register_writer(
        resources: ExitStack,
        writer: OutputWriter,
        kept_writer: list[OutputWriter | None] | None,
    ) -> None:
        if kept_writer is None:
            resources.callback(writer.cleanup)
        else:
            resources.callback(
                lambda w=writer, kept=kept_writer: w.cleanup() if w is not kept[0] else None
            )

    def _primary(
        self,
        image: dict[str, Any],
        pipeline: ImagePipeline,
        data: Mapping[str, Any],
        progress: ImageJobProgress,
        resources: ExitStack,
        *,
        kept_writer: list[OutputWriter | None] | None = None,
    ) -> tuple[OutputWriter, NormalizedModelInfo]:
        primary = pipeline.primary
        height, width = image["tensor"].shape[-2:]
        fmt = str(data.get("output_format") or "")
        bit_depth = int(data.get("output_bit_depth") or 8)
        has_alpha = image.get("alpha_image") is not None
        if primary is None:
            if self.save_pipeline is not None:
                self.save_pipeline.wait_if_large(
                    width * height,
                    bit_depth,
                    output_format=fmt,
                    out_pixels=_planned_output_pixels(data, width, height, 1),
                    alpha=has_alpha,
                )
            return self._passthrough_1x(image, data, resources, width, height, kept_writer)
        assert pipeline.primary_index is not None
        progress.start(pipeline.primary_index, primary)
        is_kandinsky = kandinsky_sr.photo_model(primary.model_id) is not None
        if not is_kandinsky and kandinsky_sr.CREATIVITY_PARAM in primary.params:
            raise PipelineStageError(primary, "Creativity applies to Kandinsky ImageSR only.")
        if (
            is_kandinsky
            or vosr_sr.photo_model(primary.model_id) is not None
            or steppe_sr.photo_model(primary.model_id) is not None
        ):
            return self._photo_bundle_primary(
                image, pipeline, data, progress, resources, kept_writer
            )
        if seedvr2_photo.photo_model(primary.model_id) is not None:
            return self._recover_primary(image, pipeline, data, progress, resources, kept_writer)
        self._log("Loading primary model...")
        info = self._inspect(primary.model_path, primary)
        if int(data.get("output_scale") or 1) > info.scale:
            raise PipelineStageError(
                primary,
                f"Output scale must be between 1 and the model's native {info.scale}× scale.",
            )
        if data.get("output_scale") == 1 and info.scale > 1:
            if self.save_pipeline is not None:
                self.save_pipeline.wait_if_large(
                    width * height,
                    bit_depth,
                    output_format=fmt,
                    out_pixels=_planned_output_pixels(data, width, height, 1),
                    alpha=has_alpha,
                )
            progress.complete(pipeline.primary_index, primary)
            return self._passthrough_1x(image, data, resources, width, height, kept_writer)
        if self.save_pipeline is not None:
            native_w, native_h = width * info.scale, height * info.scale
            self.save_pipeline.wait_if_large(
                native_w * native_h,
                bit_depth,
                output_format=fmt,
                out_pixels=_planned_output_pixels(data, native_w, native_h, info.scale),
                alpha=has_alpha,
            )
        # Before any memmap exists: a photo that cannot be written must not start.
        require_image_room(data, width, height, info.scale, image.get("alpha_image") is not None)
        strip_precompressor = self._build_strip_precompressor(
            image, pipeline, primary, info, data, width, height, fmt, bit_depth, has_alpha
        )
        try:
            writer = self._process_image(
                image,
                primary,
                info,
                data,
                progress,
                keep_partial=self.keep_partial,
                strip_precompressor=strip_precompressor,
            )
            self._register_writer(resources, writer, kept_writer)
            self._mix_primary(primary, image, writer)
        except TilesStopped as stopped:
            # The finished tiles are saved as the whole result would be: at the asked strength
            # and inside the mask (the rest of the picture is filled from the input).
            try:
                self._mix_primary(primary, image, stopped.writer)
            except Exception as error:  # noqa: BLE001 - the stop keeps what it can
                self._log(f"The finished part could not be mixed at its strength: {error}")
            stopped.info = info
            raise
        except InterruptedError:
            raise
        except Exception as error:  # noqa: BLE001
            raise PipelineStageError(primary, str(error)) from error
        progress.complete(pipeline.primary_index, primary)
        return writer, info

    @staticmethod
    def _mix_primary(primary: PipelineStage, image: dict[str, Any], writer: Any) -> None:
        """Mix the main model's output with its input at the stage's strength and inside its
        mask, in the output as it is held."""
        if not (primary.mask_path or stage_strength(primary) < 1.0):
            return
        blended = writer.get_array()
        if stage_strength(primary) < 1.0:
            blended = apply_strength(stage_strength(primary), image["tensor"], blended)
        if primary.mask_path:
            blended = _apply_stage_mask(primary, image["tensor"], blended)
        target = getattr(writer, "mmap", None)
        if target is not None:
            target[:] = blended
            target.flush()
        else:
            writer.get_array()[:] = blended

    def _photo_bundle_primary(
        self,
        image: dict[str, Any],
        pipeline: ImagePipeline,
        data: Mapping[str, Any],
        progress: ImageJobProgress,
        resources: ExitStack,
        kept_writer: list[OutputWriter | None] | None,
    ) -> tuple[OutputWriter, NormalizedModelInfo]:
        """Run a verified generative photo bundle with its own tile grid."""
        from localsr.image_models.kandinsky_sr import TILE_SIZE, factor_for

        primary = pipeline.primary
        assert primary is not None and pipeline.primary_index is not None
        model = (
            kandinsky_sr.photo_model(primary.model_id)
            or vosr_sr.photo_model(primary.model_id)
            or steppe_sr.photo_model(primary.model_id)
        )
        assert model is not None
        is_vosr = model.engine_kind == "vosr"
        is_steppe = model.engine_kind == steppe_sr.ENGINE_KIND
        tile_size = 512 if (is_vosr or is_steppe) else TILE_SIZE
        status = self.engine.status_callback
        device = str(data["device"])
        try:
            factor_fn = (
                vosr_sr.factor_for if is_vosr else steppe_sr.factor_for if is_steppe else factor_for
            )
            factor = factor_fn(primary.kind, requested_scale(data))
            creativity = (
                None if (is_vosr or is_steppe) else kandinsky_sr.creativity_of(primary.params)
            )
            directory = kandinsky_sr.verify_bundle(
                model, primary.model_path, cancel_event=self.cancel_event, status=status
            )
            if not (is_vosr or is_steppe):
                loaded = self.engine.loaded_entry(str(directory))
                if loaded is not None and pipeline.preprocess_stages:
                    kandinsky_sr.empty_device_cache(device)
                in_height, in_width = (int(size) for size in image["tensor"].shape[-2:])
                admission = kandinsky_sr.admit(
                    model,
                    device,
                    str(data.get("precision") or "auto"),
                    loaded_on=loaded[1] if loaded is not None else None,
                    output_shape=(in_height * factor, in_width * factor),
                )
        except InterruptedError:
            raise
        except Exception as error:  # noqa: BLE001
            raise PipelineStageError(primary, str(error)) from error
        tensor = image["tensor"]
        height, width = (int(size) for size in tensor.shape[-2:])
        bit_depth = int(data.get("output_bit_depth") or 8)
        if self.save_pipeline is not None:
            native_w, native_h = width * factor, height * factor
            self.save_pipeline.wait_if_large(
                native_w * native_h,
                bit_depth,
                output_format=str(data.get("output_format") or ""),
                out_pixels=_planned_output_pixels(data, native_w, native_h, factor),
                alpha=image.get("alpha_image") is not None,
            )
        require_image_room(data, width, height, factor, image.get("alpha_image") is not None)
        info = NormalizedModelInfo(
            "VOSR 2.0" if is_vosr else "Steppe 2.1" if is_steppe else "Kandinsky ImageSR",
            factor,
            3,
            3,
            True,
            False,
            1,
            1,
            model.model_id,
            [],
        )
        output_width, output_height = width * factor, height * factor
        writer = OutputWriter(
            (3, output_height, output_width),
            dtype=np.uint16 if bit_depth == 16 else np.uint8,
            temporary_directory=data.get("scratch_directory"),
            expected_dir_identity=data.get("expected_scratch_dir_identity"),
        )

        def started(index: int, total: int) -> None:
            progress.tile(
                "started", None, None, index, total, output_width, output_height, tile_size
            )

        def done(box: Any, pixels: np.ndarray, index: int, total: int) -> None:
            progress.tile(
                "completed", box, pixels, index, total, output_width, output_height, tile_size
            )
            progress.update(index, total, tile_size)

        started_at = time.monotonic()
        step_downs: list[dict[str, str]] = []
        try:
            self._log(f"Loading {kandinsky_sr.shown_name(model)}...")
            if is_vosr:
                network = vosr_sr.load(
                    self.engine,
                    model,
                    directory,
                    device,
                    output_height,
                    output_width,
                    cancel_event=self.cancel_event,
                    status=status,
                    log=self._log,
                )
                self._check_cancelled()
                total = vosr_sr.run_into(
                    network,
                    tensor,
                    factor,
                    writer.mmap,
                    on_tile_started=started,
                    on_tile_done=done,
                    cancel_event=self.cancel_event,
                    status=status,
                )
                dtype_name = str(network.dtype).removeprefix("torch.")
                progress.work_finished()
            elif is_steppe:
                network = steppe_sr.load(
                    self.engine,
                    model,
                    directory,
                    device,
                    output_height,
                    output_width,
                    cancel_event=self.cancel_event,
                    status=status,
                    log=self._log,
                )
                self._check_cancelled()
                tile_size = int(getattr(network, "vae_tile", tile_size))
                total, upscaled_alpha = steppe_sr.run_into(
                    network,
                    tensor,
                    factor,
                    writer.mmap,
                    alpha_image=image.get("alpha_image"),
                    bit_depth=bit_depth,
                    on_tile_started=started,
                    on_tile_done=done,
                    cancel_event=self.cancel_event,
                    status=status,
                )
                if upscaled_alpha is not None:
                    image["alpha_image"] = upscaled_alpha
                dtype_name = str(network.dtype).removeprefix("torch.")
                progress.work_finished()
            else:
                from localsr.image_models.kandinsky_sr.lowmem import LowMemoryPlan

                forced_plan: Any = None
                while True:
                    network = kandinsky_sr.load(
                        self.engine,
                        model,
                        directory,
                        admission,
                        cancel_event=self.cancel_event,
                        status=status,
                        log=self._log,
                        forced_plan=forced_plan,
                        output_shape=(height * factor, width * factor),
                    )
                    load_step_downs = getattr(network, "step_downs", None)
                    if load_step_downs:
                        step_downs.extend(load_step_downs)
                    self._check_cancelled()
                    progress.tile_work_scale = kandinsky_sr.tile_work_scale(
                        height,
                        width,
                        factor,
                        network.tile_size,
                        reduce_overlap=getattr(network, "uses_mlx", False),
                        pipeline=network,
                    )
                    next_plan = None
                    active_plan = getattr(network, "low_memory", None) or LowMemoryPlan()
                    try:
                        fast_preview = (
                            self.patch_preview
                            and primary.params.get(kandinsky_sr.FAST_PREVIEW_DECODER_PARAM) is True
                        )
                        if fast_preview:
                            network.use_fast_autoencoder(
                                kandinsky_sr.fast_preview_decoder(
                                    network, directory, self.cancel_event
                                ),
                                encode=False,
                            )
                        _, total = kandinsky_sr.run_into(
                            network,
                            tensor,
                            factor,
                            creativity,
                            writer.mmap,
                            on_tile_started=started,
                            on_tile_done=done,
                            cancel_event=self.cancel_event,
                        )
                        dtype_name = admission.dtype_name
                        break
                    except BaseException as error:
                        if (
                            step_downs
                            or not is_out_of_memory(error)
                            or admission.device.type != "cuda"
                        ):
                            raise
                        candidate = kandinsky_sr.next_oom_step_down_plan(
                            model,
                            active_plan,
                            admission,
                            cancel_event=self.cancel_event,
                        )
                        if candidate is None:
                            raise
                        next_plan = candidate
                    finally:
                        if fast_preview:
                            network.use_fast_autoencoder(None)
                    # Release GPU tensors outside the except frame before reloading lighter plan.
                    del network
                    self.engine.release_model(str(directory))
                    kandinsky_sr.empty_device_cache(device)
                    step_downs.append(
                        {
                            "from_plan": str(active_plan),
                            "to_plan": str(next_plan),
                            "reason": "out_of_memory",
                        }
                    )
                    self._log(
                        f"Kandinsky ImageSR ran out of graphics memory on plan {active_plan}; "
                        f"stepping down to {next_plan} and retrying."
                    )
                    forced_plan = next_plan
        except InterruptedError as stop:
            finished = list(getattr(stop, "finished", []))
            if finished and self.keep_partial is not None and self.keep_partial():
                stopped = TilesStopped(writer, finished, int(getattr(stop, "total", 0)))
                stopped.info = info
                stopped.partial_alpha = getattr(stop, "partial_alpha", None)
                raise stopped from None
            writer.cleanup()
            raise
        except Exception as error:  # noqa: BLE001
            writer.cleanup()
            if is_out_of_memory(error):
                release_key = (
                    steppe_sr.cache_key(directory, model.model_id) if is_steppe else str(directory)
                )
                self.engine.release_model(release_key)
                message = (
                    "VOSR 2.0 ran out of graphics memory. Close other programs using the GPU "
                    "or choose a smaller output."
                    if is_vosr
                    else f"{kandinsky_sr.shown_name(model)} ran out of graphics memory. "
                    "Close other programs using the GPU or choose a smaller output."
                    if is_steppe
                    else kandinsky_sr.out_of_memory_message(model, device)
                )
                raise PipelineStageError(primary, message) from error
            raise PipelineStageError(primary, str(error)) from error
        writer.mmap.flush()
        self._register_writer(resources, writer, kept_writer)
        if getattr(network, "vae_tiled", False):
            self.engine.add_note(kandinsky_sr.VAE_TILES_NOTE)
        if step_downs:
            self.engine.add_note(kandinsky_sr.format_step_down_note(model, step_downs))
        creativity_note = f", creativity {creativity}," if creativity is not None else ""
        self._log(
            f"{kandinsky_sr.shown_name(model)} ran {total} tiles at x{factor}{creativity_note} "
            f"in {dtype_name} on {device} ({time.monotonic() - started_at:.1f} s)."
        )
        progress.complete(pipeline.primary_index, primary)
        return writer, info

    def _recover_primary(
        self,
        image: dict[str, Any],
        pipeline: ImagePipeline,
        data: Mapping[str, Any],
        progress: ImageJobProgress,
        resources: ExitStack,
        kept_writer: list[OutputWriter | None] | None,
    ) -> tuple[OutputWriter, NormalizedModelInfo]:
        """Recover (Labs): the verified SeedVR2-3B Q4 bundle on this one photo, in as few
        passes as memory allows (core/seedvr2_photo.py)."""
        primary = pipeline.primary
        assert primary is not None and pipeline.primary_index is not None
        model = seedvr2_photo.photo_model(primary.model_id)
        assert model is not None
        device = str(data["device"])
        try:
            factor = seedvr2_photo.factor_for(primary.kind, requested_scale(data))
            directory = kandinsky_sr.verify_bundle(
                model,
                primary.model_path,
                cancel_event=self.cancel_event,
                status=self.engine.status_callback,
            )
        except InterruptedError:
            raise
        except Exception as error:  # noqa: BLE001
            raise PipelineStageError(primary, str(error)) from error
        tensor = image["tensor"]
        height, width = (int(size) for size in tensor.shape[-2:])
        bit_depth = int(data.get("output_bit_depth") or 8)
        if self.save_pipeline is not None:
            native_w, native_h = width * factor, height * factor
            self.save_pipeline.wait_if_large(
                native_w * native_h,
                bit_depth,
                output_format=str(data.get("output_format") or ""),
                out_pixels=_planned_output_pixels(data, native_w, native_h, factor),
                alpha=image.get("alpha_image") is not None,
            )
        require_image_room(data, width, height, factor, image.get("alpha_image") is not None)
        info = NormalizedModelInfo(
            seedvr2_photo.SHOWN_NAME, factor, 3, 3, True, False, 1, 1, model.model_id, []
        )
        output_width, output_height = width * factor, height * factor
        tile_size = max(output_width, output_height)
        writer = OutputWriter(
            (3, output_height, output_width),
            dtype=np.uint16 if bit_depth == 16 else np.uint8,
            temporary_directory=data.get("scratch_directory"),
            expected_dir_identity=data.get("expected_scratch_dir_identity"),
        )

        def started(index: int, total: int) -> None:
            progress.tile(
                "started", None, None, index, total, output_width, output_height, tile_size
            )

        def done(box: Any, pixels: np.ndarray, index: int, total: int) -> None:
            progress.tile(
                "completed", box, pixels, index, total, output_width, output_height, tile_size
            )
            progress.update(index, total, tile_size)

        started_at = time.monotonic()
        bundle_key = str(directory)
        try:
            # Recover needs the device to itself while running, but stays cached across
            # consecutive Recover jobs until another model/step, cancel, close or pressure evicts it.
            total = seedvr2_photo.run_into(
                tensor,
                factor,
                writer.mmap,
                bundle_dir=bundle_key,
                device=device,
                precision=str(data.get("precision") or "auto"),
                cancel_event=self.cancel_event,
                on_tile_started=started,
                on_tile_done=done,
                log=self._log,
                cache=self.engine,
                cache_key=bundle_key,
            )
            progress.work_finished()
        except InterruptedError:
            self.engine.release_model(bundle_key)
            writer.cleanup()
            raise
        except Exception as error:  # noqa: BLE001
            self.engine.release_model(bundle_key)
            writer.cleanup()
            message = seedvr2_photo.OUT_OF_MEMORY if is_out_of_memory(error) else str(error)
            raise PipelineStageError(primary, message) from error
        if any(
            _engine_model(stage)
            or (
                (step := step_registry.STEPS_BY_ID.get(stage.step_id)) is not None
                and step.native_bundle
            )
            or (stage.step_id in ("remove", "repair") and bool(stage.model_path))
            for stage in pipeline.postprocess_stages
        ):
            self.engine.release_model(bundle_key)
        writer.mmap.flush()
        self._register_writer(resources, writer, kept_writer)
        self._log(
            f"Recover ran {total} pass{'' if total == 1 else 'es'} at x{factor} on {device} "
            f"({time.monotonic() - started_at:.1f} s)."
        )
        progress.complete(pipeline.primary_index, primary)
        return writer, info

    def _inspect(self, path: str, stage: PipelineStage) -> NormalizedModelInfo:
        try:
            return self.model_adapter.inspect(path)
        except InterruptedError:
            raise
        except Exception as error:  # noqa: BLE001
            raise PipelineStageError(stage, str(error)) from error

    @staticmethod
    def _build_strip_precompressor(
        image: Mapping[str, Any],
        pipeline: ImagePipeline,
        primary: PipelineStage,
        info: NormalizedModelInfo,
        data: Mapping[str, Any],
        width: int,
        height: int,
        fmt: str,
        bit_depth: int,
        has_alpha: bool,
    ) -> Any:
        """Create a background strip pre-compressor when the final tiled stage streams PNG/TIFF."""
        from localsr.core import png_writer

        if not png_writer.overlap_export_enabled():
            return None
        if pipeline.postprocess_stages or has_alpha:
            return None
        if primary.mask_path or stage_strength(primary) < 1.0:
            return None
        if info.architecture == "DDColor" or info.out_channels != 3:
            return None
        native_w, native_h = width * info.scale, height * info.scale
        target_pixels = data.get("target_pixels")
        if target_pixels is not None and tuple(int(v) for v in target_pixels) != (
            native_w,
            native_h,
        ):
            return None
        output_scale = int(data.get("output_scale") or info.scale)
        if target_pixels is None and output_scale != info.scale:
            return None
        grayscale = bool(image.get("grayscale", False)) and (
            primary.step_id not in _PRIMARY_GRAYSCALE_CLEARING_STEPS
        )
        return png_writer.precompressor_for(fmt, (native_w, native_h), bit_depth, grayscale)

    def _process_image(
        self,
        image: dict[str, Any],
        stage: PipelineStage,
        info: NormalizedModelInfo,
        data: Mapping[str, Any],
        progress: ImageJobProgress,
        halo: int | None = None,
        keep_partial: Callable[[], bool] | None = None,
        strip_precompressor: Any = None,
    ) -> OutputWriter:
        bit_depth = int(data.get("output_bit_depth") or 8)
        return self.engine.process_image(
            img_data=image,
            model_info=info,
            model_path=stage.model_path,
            device_str=data["device"],
            precision_str=data["precision"],
            tile_size=data["tile_size"],
            halo=data["halo"] if halo is None else halo,
            cancel_event=self.cancel_event,
            progress_callback=progress.update,
            safe_memory=data["safe_memory"],
            tile_callback=progress.tile,
            temporary_directory=data.get("scratch_directory"),
            **(
                {"expected_scratch_dir_identity": data["expected_scratch_dir_identity"]}
                if data.get("expected_scratch_dir_identity") is not None
                else {}
            ),
            **({"keep_partial": keep_partial} if keep_partial is not None else {}),
            **({"output_bit_depth": 16} if bit_depth == 16 else {}),
            **(
                {"strip_precompressor": strip_precompressor}
                if strip_precompressor is not None
                else {}
            ),
        )

    def _save_finished_part(
        self,
        job_id: str,
        data: Mapping[str, Any],
        manager: ImageManager,
        image: dict[str, Any],
        working_image: dict[str, Any],
        stopped: TilesStopped,
        started_at: float,
    ) -> None:
        """Save a stopped photo: its finished tiles, the rest a plain resize of the image
        the model was given, under `<name>_partial`."""
        info = stopped.info
        assert info is not None
        self._log("Saving the finished part...")
        fill_unfinished(stopped.writer.get_array(), stopped.finished, working_image["tensor"])
        partial_alpha = getattr(stopped, "partial_alpha", None)
        source_alpha = working_image.get("alpha_image") or image.get("alpha_image")
        if partial_alpha is not None and source_alpha is not None:
            alpha_tensor, _ = steppe_sr._alpha_to_tensor(source_alpha)
            fill_unfinished(partial_alpha[None], stopped.finished, alpha_tensor[0])
            if partial_alpha.dtype == np.uint16:
                merged_alpha = Image.fromarray(np.ascontiguousarray(partial_alpha))
            else:
                merged_alpha = Image.fromarray(partial_alpha, mode="L")
            image = {**image, "alpha_image": merged_alpha}
            manager.alpha_channel = merged_alpha
        elif source_alpha is not None:
            manager.alpha_channel = source_alpha
        partial = {**data, "output_path": partial_output_path(str(data["output_path"]))}
        # The stop is what ends this job; the save itself must not be refused for it.
        emit_save_status(self.emit, job_id, stopped.writer, info, partial)
        notes = save_output(manager, stopped.writer, image, info, partial, threading.Event())
        if data.get("target_pixels"):
            output_scale = info.scale * data["target_pixels"][0] / stopped.writer.shape[-1]
        else:
            output_scale = int(data.get("output_scale") or info.scale)
        self.emit(
            JobCompleted(
                job_id=job_id,
                elapsed_seconds=time.monotonic() - started_at,
                output_path=partial["output_path"],
                notes=" ".join([*notes, *self._take_engine_notes()]),
                partial=True,
                finished_tiles=saved_tiles(stopped.finished, info.scale, output_scale),
                total_tiles=stopped.total,
                output_sha256=getattr(manager, "last_published_sha256", None) or "",
                actual_devices=self._automatic_actual_devices(data),
                remove_method=self._remove_method,
            )
        )

    def _save_without_steps(
        self,
        job_id: str,
        data: Mapping[str, Any],
        manager: ImageManager,
        image: dict[str, Any],
        info: NormalizedModelInfo,
        stopped: StepsStopped,
        notes: list[str],
        started_at: float,
    ) -> None:
        """Save a photo stopped after its main model: the picture as the stop found it, under
        `<name>_partial`, with a note naming the steps it lacks."""
        if stopped.scale != info.scale:
            info = replace(info, scale=stopped.scale)
        self._log("Saving the finished part...")
        partial = {**data, "output_path": partial_output_path(str(data["output_path"]))}
        # The stop is what ends this job; the save itself must not be refused for it.
        emit_save_status(self.emit, job_id, stopped.writer, info, partial)
        save_notes = save_output(manager, stopped.writer, image, info, partial, threading.Event())
        self.emit(
            JobCompleted(
                job_id=job_id,
                elapsed_seconds=time.monotonic() - started_at,
                output_path=partial["output_path"],
                notes=" ".join(
                    [*notes, *save_notes, *self._take_engine_notes(), _steps_left_note(stopped)]
                ),
                partial=True,
                output_sha256=getattr(manager, "last_published_sha256", None) or "",
                actual_devices=self._automatic_actual_devices(data),
                remove_method=self._remove_method,
            )
        )

    def _passthrough_1x(
        self,
        image: dict[str, Any],
        data: Mapping[str, Any],
        resources: ExitStack,
        width: int,
        height: int,
        kept_writer: list[OutputWriter | None] | None = None,
    ) -> tuple[OutputWriter, NormalizedModelInfo]:
        """Package 1× working pixels for atomic save without running an upscaler."""
        require_image_room(data, width, height, 1, image.get("alpha_image") is not None)
        bit_depth = int(data.get("output_bit_depth") or 8)
        if str(data.get("output_format") or "").lower() == "fits":
            pixels = np.ascontiguousarray(
                image["tensor"].detach().cpu().float().numpy(), dtype=np.float32
            )
            out_dtype: Any = np.float32
        elif bit_depth == 16:
            import torch

            pixels = (
                image["tensor"]
                .clamp(0, 1)
                .mul(65535.0)
                .round()
                .to(torch.int32)
                .numpy()
                .astype(np.uint16, copy=False)
            )
            out_dtype = np.uint16
        else:
            pixels = image["tensor"].clamp(0, 1).mul(255).round().byte().numpy()
            out_dtype = np.uint8
        writer = OutputWriter(
            pixels.shape,
            dtype=out_dtype,
            temporary_directory=data.get("scratch_directory"),
            expected_dir_identity=data.get("expected_scratch_dir_identity"),
        )
        self._register_writer(resources, writer, kept_writer)
        writer.mmap[:] = pixels
        writer.mmap.flush()
        channels = int(pixels.shape[0])
        info = NormalizedModelInfo("Identity", 1, channels, channels, True, False, 1, 1, "", [])
        return writer, info

    def _save(
        self,
        manager: ImageManager,
        writer: OutputWriter,
        image: dict[str, Any],
        info: NormalizedModelInfo,
        data: Mapping[str, Any],
        preview: ResultPicturePreview | None = None,
    ) -> list[str]:
        # The image is finished; a stop during the write does not throw it away.
        return save_output(manager, writer, image, info, data, threading.Event(), preview)

    def _result_preview(self, job_id: str, data: Mapping[str, Any]) -> ResultPicturePreview:
        return ResultPicturePreview(
            job_id,
            str(data["output_path"]),
            str(data["output_format"]),
            self.emit,
            self.result_previews,
        )

    def _stop_keeps(self) -> bool:
        """Whether a stop came that keeps the finished part."""
        return self.cancel_event.is_set() and not self._discard_signal().is_set()

    def _discard_signal(self) -> DiscardOnStop:
        """Set when a stop discards; a stop that keeps lets a finished image be saved."""
        return DiscardOnStop(self.cancel_event, self.keep_partial or False)

    def _check_cancelled(self) -> None:
        if self.cancel_event.is_set():
            raise InterruptedError("Cancelled between pipeline stages.")

    def _log(self, message: str) -> None:
        self.emit(LogMessage(level="info", message=message))
