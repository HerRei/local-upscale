"""Translate image inference callbacks into stage and job progress events."""

from __future__ import annotations

import math
import statistics
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import numpy as np

from localsr.core.eta import RemainingTime
from localsr.core.hardware import get_memory_snapshot
from localsr.core.live_preview import LatestPreviewEncoder
from localsr.core.model_catalog import CATALOG_BY_ID
from localsr.core.pipeline import ImagePipeline, PipelineStage
from localsr.core.seedvr2_photo import PHOTO_MODEL_ID as RECOVER_MODEL_ID
from localsr.core.speed_table import SpeedTable
from localsr.core.steppe_sr import MODEL_IDS as STEPPE_MODEL_IDS
from localsr.core.vosr_sr import MODEL_ID as VOSR_MODEL_ID
from localsr.protocol.messages import (
    ProgressUpdate,
    StageCompleted,
    StageProgress,
    StageStarted,
    TileUpdate,
    WorkerMessage,
    timing_now_ns,
)

# What the steps already finished in this job took against what the table expected moves the
# estimate for the rest of the job, within these bounds.
MIN_CALIBRATION = 0.2
MAX_CALIBRATION = 5.0
# A stage with at least this many tiles leaves its first tile out of the measured speed: the
# first tile carries warm-up (compiling, caches) that does not grow with the image.
WARMUP_TILE_MIN_TILES = 3
# Models that make one pass at a fixed size whatever the photo's size: the work of a stage of
# theirs is that pass (in pixels), not the photo's pixels.
FIXED_PASS_PIXELS = {"DDColor": 512 * 512, "BiRefNet": 1024 * 1024}
# A stage that took less than this did nothing (a step set to strength 0, say), so it says
# nothing about its speed.
MIN_LEARNED_SECONDS = 0.05
# Median seconds per output megapixel to encode and write a finished image, measured across
# 8, 16 and 31 MP natural-like textured RGB photos on an Apple M1 Pro Mac using LocalSR's
# encoders (PIL 8-bit PNG/JPEG q=98 subsampling=0/WebP q=98 method=6/TIFF deflate, macOS HEIC,
# OpenCV 16-bit PNG via write_png_16, tifffile 16-bit TIFF via write_tiff_16 and Linear DNG
# via write_linear_dng).
SAVE_SECONDS_PER_MP: dict[tuple[str, int], float] = {
    ("png", 8): 0.066,
    ("jpg", 8): 0.015,
    ("jpeg", 8): 0.015,
    ("webp", 8): 0.332,
    ("tif", 8): 0.047,
    ("tiff", 8): 0.047,
    ("heic", 8): 0.022,
    ("png", 16): 0.056,
    ("tif", 16): 0.032,
    ("tiff", 16): 0.032,
    ("dng", 16): 0.029,
    # An 8-bit PNG of png_writer.MIN_PIXELS or more, written in strips on several cores
    # (core/png_writer.py): a 192 MP result in 2.8 s on the M1 Pro, eight strips at once.
    ("png-strips", 8): 0.015,
}
DEFAULT_SAVE_SECONDS_PER_MP = 0.05

# The table is one Mac's. Other computers save slower or faster (a 31 MP PNG took 2 s on the M1
# Pro and 8-10 s on a Linux CPU), so the first save scales it by timing the whole save path once
# per engine (`machine_save_factor`: pixel conversion, PNG encode, temp-file write + flush/fsync,
# SHA-256 hash, and atomic replace), and every finished save replaces the estimate for its format
# with its own measured rate. PROBE_REFERENCE_SECONDS is the probe's fastest run on the M1 Pro
# that measured the table.
PROBE_REFERENCE_SECONDS = 0.030
PROBE_SIZE = (816, 612)
_machine_factor: float | None = None
_measured_rates: dict[tuple[str, int], float] = {}


def _save_key(output_format: str, bit_depth: int, strips: bool = False) -> tuple[str, int]:
    fmt, depth = output_format.lower().lstrip("."), 16 if int(bit_depth) == 16 else 8
    if fmt == "png" and depth == 8 and strips:
        return "png-strips", 8
    return fmt, depth


def writes_in_strips(
    output_format: str, bit_depth: int, width: int, height: int, *, resized: bool, alpha: bool
) -> bool:
    """Whether the result is written by png_writer, as ImageManager.save_from_writer decides:
    an 8-bit PNG of png_writer.MIN_PIXELS or more, at the model's own size, without alpha."""
    if output_format.lower().lstrip(".") != "png" or int(bit_depth) == 16 or resized or alpha:
        return False
    from localsr.core import png_writer

    return width * height >= png_writer.effective_min_pixels()


def _probe_image() -> Any:
    from PIL import Image

    width, height = PROBE_SIZE
    rng = np.random.default_rng(7)
    y = np.linspace(0, 1, height, dtype=np.float32)[:, None]
    x = np.linspace(0, 1, width, dtype=np.float32)[None, :]
    red = 40 + 160 * (0.5 + 0.5 * np.sin(x * 12.0 + y * 5.0))
    green = 30 + 170 * (0.5 + 0.5 * np.cos(x * 7.0 - y * 9.0))
    blue = 60 + 120 * (0.5 + 0.5 * np.sin((x + y) * 6.0))
    planes = np.stack(np.broadcast_arrays(red, green, blue), -1)
    noisy = planes + rng.normal(0, 10, (height, width, 3))
    return Image.fromarray(np.clip(noisy, 0, 255).astype(np.uint8))


def machine_save_factor() -> float:
    """How much slower this computer saves than the Mac that measured the table (once per engine).

    Times the whole save path (array-to-PIL conversion, PNG encode, temp-file write + flush/fsync,
    SHA-256 digest, and atomic replace) rather than an in-memory BytesIO encode (080-list.md:83).
    """
    global _machine_factor
    if _machine_factor is None:
        import hashlib
        import os
        import tempfile

        from PIL import Image

        try:
            image = _probe_image()
            pixels = np.asarray(image)
            fastest = math.inf
            with tempfile.TemporaryDirectory(prefix="localsr-save-probe-") as tmpdir:
                tmp_path = Path(tmpdir) / "probe.png.tmp"
                dst_path = Path(tmpdir) / "probe.png"
                for _ in range(2):
                    started = time.perf_counter()
                    encoded = Image.fromarray(pixels)
                    with open(tmp_path, "wb") as handle:
                        encoded.save(handle, format="PNG")
                        handle.flush()
                        os.fsync(handle.fileno())
                    digest = hashlib.sha256()
                    with open(tmp_path, "rb") as handle:
                        for chunk in iter(lambda: handle.read(65536), b""):
                            digest.update(chunk)
                    digest.hexdigest()
                    os.replace(tmp_path, dst_path)
                    fastest = min(fastest, time.perf_counter() - started)
            _machine_factor = min(10.0, max(0.5, fastest / PROBE_REFERENCE_SECONDS))
        except Exception:
            _machine_factor = 1.0
    return _machine_factor


def record_save(
    output_format: str, bit_depth: int, megapixels: float, seconds: float, *, strips: bool = False
) -> None:
    """Remember how fast this computer saved this format, for the next estimate; ``strips``
    says the save was png_writer's."""
    if not output_format or megapixels < 1.0 or seconds <= 0.0:
        return
    _measured_rates[_save_key(output_format, bit_depth, strips)] = seconds / megapixels


def estimate_save_seconds(
    output_width: int,
    output_height: int,
    output_format: str,
    bit_depth: int = 8,
    *,
    strips: bool | None = None,
) -> float:
    """Estimate seconds to encode and write an output image of the given size and format;
    ``strips`` says whether png_writer writes it (by default: when its size alone says so)."""
    if output_width <= 0 or output_height <= 0 or not output_format:
        return 0.0
    megapixels = output_width * output_height / 1_000_000.0
    if strips is None:
        strips = writes_in_strips(
            output_format, bit_depth, output_width, output_height, resized=False, alpha=False
        )
    fmt, depth = _save_key(output_format, bit_depth, strips)
    measured = _measured_rates.get((fmt, depth))
    if measured is not None:
        return megapixels * measured
    rate = SAVE_SECONDS_PER_MP.get((fmt, depth))
    if rate is None:
        rate = SAVE_SECONDS_PER_MP.get((fmt, 8), DEFAULT_SAVE_SECONDS_PER_MP)
    if fmt == "png-strips":
        from localsr.core import png_writer

        # The table's Mac wrote eight strips at once; fewer cores write fewer.
        rate *= 8 / png_writer.workers()
    return megapixels * rate * machine_save_factor()


def region_pixels(values: Any, *, channels_last: bool = False) -> np.ndarray:
    """A region's finished colour as the live preview takes it: 8-bit, three channels, channels
    first. ``values`` is 8-bit levels, 16-bit levels, or floats 0..1, channels first or, with
    ``channels_last``, last; a grey picture is repeated into three channels and an alpha channel
    or any further plane is left out (only the colour is shown). The result is always a new
    array, so the picture can go on changing."""
    array = np.asarray(values)
    if channels_last:
        array = array.transpose(2, 0, 1)
    if array.shape[0] == 1:
        array = np.repeat(array, 3, axis=0)
    array = array[:3]
    if array.dtype == np.uint8:
        return np.array(array, order="C", copy=True)
    if array.dtype == np.uint16:
        return np.ascontiguousarray(array >> 8).astype(np.uint8)
    levels = np.nan_to_num(array.astype(np.float32), nan=0.0) * 255.0 + 0.5
    return np.ascontiguousarray(np.clip(levels, 0.0, 255.0).astype(np.uint8))


def _fixed_pass(model: Any) -> int | None:
    """The pixels of ``model``'s one fixed-size pass, or None for a model that follows the photo."""
    return FIXED_PASS_PIXELS.get(model.architecture) if model else None


def _is_photo_bundle(stage: PipelineStage) -> bool:
    """Whether the stage runs a generative photo bundle (Kandinsky) in 1024 px tiles."""
    from localsr.core import kandinsky_sr

    return bool(stage.model_id) and kandinsky_sr.photo_model(stage.model_id) is not None


def _subject(stage: PipelineStage) -> str:
    """What a stage is called in the speed table: its model, or its step if it has none."""
    if stage.model_id:
        return stage.model_id
    name = Path(stage.model_path).name
    return f"{stage.step_id}:{name}" if name else stage.step_id


class ImageJobProgress:
    def __init__(
        self,
        job_id: str,
        pipeline: ImagePipeline,
        device: str,
        emit: Callable[[WorkerMessage], None],
        preview: LatestPreviewEncoder,
        *,
        clock: Callable[[], float] = time.monotonic,
        rate: RemainingTime | None = None,
        request: str = "",
        backend: Callable[[PipelineStage], tuple[str, str] | None] | None = None,
        speed_table: SpeedTable | None = None,
    ) -> None:
        self.job_id = job_id
        self.pipeline = pipeline
        self.device = device
        self.emit = emit
        self.preview = preview
        self.clock = clock
        self.active_index = pipeline.primary_index if pipeline.primary_index is not None else 0
        self.active_stage = pipeline.primary or (
            pipeline.stages[-1] if pipeline.stages else PipelineStage("restore", "none", "")
        )
        self.active_span = 1
        self.inference_started_at: float | None = None
        self.last_memory_sample_at = 0.0
        self.memory_snapshot: dict[str, Any] = {}
        # The running stage's work in output pixels: tiles differ in size (edges, a smaller
        # tile size after a memory back-off), so tile counts do not measure work.
        self.stage_pixels_done = 0
        self.stage_pixels_total = 0
        # When tiles carry their padded compute area (e.g. fixed-shape ONNX/CoreML or halo
        # overhead on edge tiles), progress and ETA track actual compute work instead of core
        # output pixels alone.
        self.stage_work_done = 0
        self.stage_work_total = 0
        self.remaining_time: RemainingTime | None = None
        # A batch's photos share one measured speed (the lanes' work together), fed by the
        # batch; alone a photo measures its own.
        self.rate = rate
        self.weights = [1.0] * len(pipeline.stages)
        self.weighted_speed: float | None = None
        self.last_percentage = 0.0
        # What the job asked for (device, precision, settings): the speed table finds a
        # step's last measurement by it, before the step has resolved to a backend.
        self.request = f"{device}|{request}"
        self.backend = backend
        self.speed_table = speed_table
        # The work of each stage: megapixels, or runs for a stage of fixed size.
        self.work_units = [1.0] * len(pipeline.stages)
        # Whether the weights are expected seconds (some step is in the speed table) or
        # only relative.
        self.weights_in_seconds = False
        self.measured_seconds = 0.0
        self.expected_seconds = 0.0
        # Set while a step reports its own pieces (`pieces`): what one is expected to take.
        self.piece_seconds: float | None = None
        # How much of the stage's work (its output pixels) a reported tile pixel counts for:
        # Kandinsky's tiles overlap, so their boxes add up to more than the picture.
        self.tile_work_scale = 1.0
        # The running stage's own clock, for a stage that reports no tiles (`work_finished`).
        self.stage_started_at: float | None = None
        self.work_finished_at: float | None = None
        # Estimated time to encode and write the final image, counted in the ETA and counted
        # down once saving starts.
        self.save_seconds = 0.0
        self.save_started_at: float | None = None
        # Format, bit depth and megapixels of the result, and whether png_writer is expected
        # to write it, to record how fast it was saved.
        self.save_target: tuple[str, int, float, bool] | None = None
        self.last_completed_tiles = 0
        self.last_total_tiles = 0
        self._reset_measurement()

    def _reset_measurement(self) -> None:
        self.first_started_at: float | None = None
        self.first_done_at = 0.0
        self.first_done_pixels = 0
        self.last_done_at = 0.0
        self.done_tiles = 0
        self.done_pixels = 0
        self.measurable = True
        self.resolved = ("", "")
        # The largest core tile, and its halo, the stage ran with (input pixels).
        self.tile_core = 0
        self.tile_halo: int | None = None
        self.loaded_at_start: bool | None = None

    def configure_work(
        self,
        width: int,
        height: int,
        upscale: int,
        *,
        output_format: str = "",
        output_bit_depth: int = 8,
        output_scale: int | None = None,
        target_pixels: tuple[int, int] | None = None,
        alpha: bool = False,
    ) -> None:
        stages = self.pipeline.stages
        current = width * height
        fallback: list[float] = []
        units: list[float] = []
        has_upscale = False
        for stage in stages:
            model = CATALOG_BY_ID.get(stage.model_id)
            if stage.kind == "upscale":
                current *= upscale * upscale
                has_upscale = True
            fixed = _fixed_pass(model)
            work = fixed or current
            units.append(1.0 if fixed else current / 1e6)
            # The catalog time factor is already used for video stage timing; benchmark
            # references measure hardware, not relative speeds of individual models.
            fallback.append(work * (model.time_factor if model else 1.0))
        if output_format:
            scale = int(upscale) if has_upscale else 1
            planes = (int(width) * scale, int(height) * scale)
            if target_pixels is not None:
                out_w, out_h = int(target_pixels[0]), int(target_pixels[1])
            elif has_upscale:
                final_scale = int(output_scale) if output_scale is not None else int(upscale)
                out_w, out_h = int(width) * final_scale, int(height) * final_scale
            else:
                out_w, out_h = planes
            depth = int(output_bit_depth or 8)
            strips = writes_in_strips(
                output_format, depth, out_w, out_h, resized=(out_w, out_h) != planes, alpha=alpha
            )
            self.save_seconds = estimate_save_seconds(
                out_w, out_h, output_format, depth, strips=strips
            )
            self.save_target = (str(output_format), depth, out_w * out_h / 1e6, strips)
        else:
            self.save_seconds = 0.0
            self.save_target = None
        self.save_started_at = None
        self.work_units = units
        self.weights = fallback
        self.weights_in_seconds = False
        if self.rate is not None:
            return
        if self.speed_table is None:
            self.speed_table = SpeedTable()
        known: dict[int, float] = {}
        for index in range(len(stages)):
            seconds_per_unit = self.speed_table.lookup(self._subject_at(index), self.request)
            if seconds_per_unit is not None:
                known[index] = seconds_per_unit * units[index]
        if not known:
            return
        ratios = [seconds / fallback[index] for index, seconds in known.items() if fallback[index]]
        scale = statistics.median(ratios) if ratios else 1.0
        expected = [known.get(index, weight * scale) for index, weight in enumerate(fallback)]
        self.weights = expected
        self.weights_in_seconds = True

    def _subject_at(self, index: int) -> str:
        """The speed table's name for the stage at ``index``."""
        return _subject(self.pipeline.stages[index])

    def start(self, index: int, stage: PipelineStage, *, span: int = 1) -> None:
        self.active_index = index
        self.active_stage = stage
        self.active_span = span
        self.stage_pixels_done = 0
        self.stage_pixels_total = 0
        self.stage_work_done = 0
        self.stage_work_total = 0
        self.remaining_time = None
        self.piece_seconds = None
        self.tile_work_scale = 1.0
        self.stage_started_at = self.clock()
        self.work_finished_at = None
        self._reset_measurement()
        self.loaded_at_start = self._is_loaded(stage)
        self.emit_start(index, stage)

    def work_finished(self) -> None:
        """The running stage's work is done (its picture is still to be encoded and sent)."""
        self.work_finished_at = self.clock()

    def skip_measurement(self) -> None:
        """The running stage did nothing worth timing (RAW denoise on a photo it could not
        take), so its completion puts no speed in the speed table."""
        self.measurable = False

    def emit_start(self, index: int, stage: PipelineStage) -> None:
        self.emit(
            StageStarted(
                job_id=self.job_id,
                stage_index=index,
                stage_count=len(self.pipeline.stages),
                stage_kind=stage.kind,
                model_id=stage.model_id,
                step=stage.step_id,
                fix=stage.fix or "",
                primary=index == self.pipeline.primary_index,
            )
        )

    def complete(self, index: int, stage: PipelineStage) -> None:
        timing = self._learn_speed(index) if index == self.active_index else None
        self.emit(
            StageCompleted(
                job_id=self.job_id,
                stage_index=index,
                stage_count=len(self.pipeline.stages),
                stage_kind=stage.kind,
                step=stage.step_id,
                fix=stage.fix or "",
                timing=timing,
            )
        )

    def _is_loaded(self, stage: PipelineStage) -> bool | None:
        """Whether the stage's model was already loaded when the stage began, or None when the
        engine cannot say."""
        if self.backend is None:
            return None
        try:
            return self.backend(stage) is not None
        except Exception:  # noqa: BLE001 - a missing label must not stop a job
            return None

    def _timing(self, seconds: float, units: float, unit: str) -> dict[str, Any]:
        """The sample `stage_completed` carries: only what is known is in it."""
        timing: dict[str, Any] = {"seconds": seconds, "units": units, "unit": unit}
        backend, precision = self.resolved
        if backend:
            timing["backend"] = backend
        if precision:
            timing["precision"] = precision
        if self.tile_core > 0 and self.tile_halo is not None:
            timing["tile"] = self.tile_core
            timing["halo"] = self.tile_halo
        if backend and self.loaded_at_start is not None:
            timing["cold"] = not self.loaded_at_start
        return timing

    def _batch_timing(self, stage: PipelineStage, fixed: bool) -> dict[str, Any] | None:
        """A photo of a batch: its lanes work on several photos at once, so its own clock says
        nothing about its speed. The batch's speed over all its photos does: this photo's
        pixels at that speed. Without it the photos of a batch (Quick runs most photos in
        one) were never measured, and the time took another model's speed (A2-06)."""
        speed = self.rate.seconds_per_unit() if self.rate is not None else None
        if fixed or _is_photo_bundle(stage) or speed is None or self.done_pixels <= 0:
            return None
        seconds = speed * self.done_pixels
        if not seconds > 0:
            return None
        return self._timing(seconds, self.done_pixels / 1e6, "out_mp")

    def _learn_speed(self, index: int) -> dict[str, Any] | None:
        """Put the finished stage's measured speed in the speed table, and compare it with
        what was expected of it. A stage that was cut short, restarted at a smaller tile
        size or did no tiled work leaves nothing. Returns the sample, for `stage_completed`."""
        measurable, self.measurable = self.measurable, False
        if not measurable:
            return None
        stage = self.pipeline.stages[index]
        model = CATALOG_BY_ID.get(stage.model_id)
        fixed = _fixed_pass(model)
        if self.rate is not None:
            return self._batch_timing(stage, fixed)
        unit = "run" if fixed else "out_mp"
        timing_units: float | None = None
        if self.done_tiles == 0 or stage.model_id in (
            VOSR_MODEL_ID,
            RECOVER_MODEL_ID,
            *STEPPE_MODEL_IDS,
        ):
            # A step that reports no tiles (Reflections, Remove background, Low light, Dust &
            # scratches) is timed from its start to the end of its work. VOSR's tile events
            # also arrive after its final decode, so the whole stage supplies the timing;
            # Recover loads its model inside the stage, which a photo pays every time.
            if self.stage_started_at is None:
                return None
            end = self.work_finished_at if self.work_finished_at is not None else self.clock()
            seconds = end - self.stage_started_at
            units = 1.0 if fixed else self.work_units[index]
            if seconds < MIN_LEARNED_SECONDS:
                return None
        else:
            if self.first_started_at is None:
                return None
            if self.done_tiles >= WARMUP_TILE_MIN_TILES:
                seconds = self.last_done_at - self.first_done_at
                pixels = self.done_pixels - self.first_done_pixels
                tiles = self.done_tiles - 1
            else:
                seconds = self.last_done_at - self.first_started_at
                pixels = self.done_pixels
                tiles = self.done_tiles
            units = 1.0 if fixed else pixels / 1e6
            if self.active_span > 1:
                # Its tile events mix the primary's and the faces', so the planned work stands,
                # less the share of it the measured stretch left out.
                units = self.work_units[index] * pixels / self.done_pixels
            if _is_photo_bundle(stage):
                # Kandinsky's tiles are 1024 px output tiles: the host counts them as such.
                unit, timing_units = "tile1024", float(tiles)
        if seconds <= 0 or units <= 0:
            return None
        timing = self._timing(seconds, units if timing_units is None else timing_units, unit)
        if self.speed_table is None:
            return timing
        seconds_per_unit = seconds / units
        backend, precision = self.resolved
        self.speed_table.record(
            self._subject_at(index),
            backend or self.device.split(":", 1)[0],
            precision,
            self.request,
            seconds_per_unit,
        )
        if self.weights_in_seconds:
            end = index + self.active_span
            self.expected_seconds += sum(self.weights[index:end])
            self.measured_seconds += seconds_per_unit * self.work_units[index]
        return timing

    def _calibration(self) -> float:
        """How much slower (above 1) or faster the finished stages (or, before any stage has
        finished, the running stage's live measured speed) ran than the table expected, so load
        and heat carry over to the stages after them."""
        if self.expected_seconds > 0 and self.measured_seconds > 0:
            ratio = self.measured_seconds / self.expected_seconds
        elif self.weighted_speed is not None and self.weighted_speed > 0:
            ratio = self.weighted_speed
        else:
            return 1.0
        return max(MIN_CALIBRATION, min(MAX_CALIBRATION, ratio))

    def pieces(self, done: int, total: int, *, seconds_each: float, detail: str) -> None:
        """Progress of a step through pieces it works on one at a time (the windows of Dust &
        scratches). Until the pieces have been timed, each one still to do counts
        ``seconds_each`` in the time left. Pieces are not tiles, and nothing of them can be kept
        on a stop, so the progress message counts no tiles and names them in ``detail``."""
        self.piece_seconds = seconds_each
        self.update(done, total, 0, detail=detail)

    def update(
        self, completed: int, total: int, active_tile_size: int, *, detail: str = ""
    ) -> None:
        now = self.clock()
        elapsed = max(
            0.0,
            now - (self.inference_started_at if self.inference_started_at is not None else now),
        )
        stage_count = len(self.pipeline.stages)
        fraction = max(0.0, min(1.0, completed / max(total, 1)))
        if self.stage_work_total > 0 and completed < total:
            fraction = min(1.0, self.stage_work_done / self.stage_work_total)
        elif self.stage_pixels_total > 0 and completed < total:
            fraction = min(1.0, self.stage_pixels_done / self.stage_pixels_total)
        weights = self.weights
        active_weight = sum(weights[self.active_index : self.active_index + self.active_span])
        completed_weight = sum(weights[: self.active_index]) + fraction * active_weight
        percentage = completed_weight / (sum(weights) or 1.0) * 100.0
        if self.active_index + self.active_span < stage_count or completed < total:
            percentage = min(percentage, math.nextafter(100.0, 0.0))
        percentage = max(self.last_percentage, min(100.0, percentage))
        self.last_percentage = percentage
        remaining = self._remaining(now, completed, total)
        if now - self.last_memory_sample_at >= 1.0 or completed == total:
            try:
                self.memory_snapshot = get_memory_snapshot(self.device)
            except (OSError, RuntimeError, ValueError):
                self.memory_snapshot = {}
            self.last_memory_sample_at = now

        self.emit(
            StageProgress(
                job_id=self.job_id,
                stage_index=self.active_index,
                stage_count=stage_count,
                stage_kind=self.active_stage.kind,
                completed_units=completed,
                total_units=total,
                percentage=percentage,
            )
        )
        memory = self.memory_snapshot
        tiles = self.piece_seconds is None
        if tiles:
            self.last_completed_tiles = completed
            self.last_total_tiles = total
        self.emit(
            ProgressUpdate(
                job_id=self.job_id,
                completed_tiles=completed if tiles else 0,
                total_tiles=total if tiles else 0,
                percentage=percentage,
                elapsed_seconds=elapsed,
                estimated_remaining_seconds=remaining,
                active_tile_size=active_tile_size,
                device_free_memory=memory.get("device_free_memory", 0),
                device_allocated_memory=memory.get("device_allocated_memory", 0),
                system_ram_available=memory.get("system_ram_available", 0),
                system_memory_pressure_percent=memory.get("system_memory_pressure_percent", 0.0),
                system_memory_pressure_level=memory.get("system_memory_pressure_level", "unknown"),
                system_compressed_memory=memory.get("system_compressed_memory", 0),
                system_swap_used=memory.get("system_swap_used", 0),
                mps_tensor_allocated_memory=memory.get("mps_tensor_allocated_memory", 0),
                mps_driver_allocated_memory=memory.get("mps_driver_allocated_memory", 0),
                mps_recommended_max_memory=memory.get("mps_recommended_max_memory", 0),
                detail=detail,
            )
        )

    def save_remaining(self, now: float | None = None) -> float:
        """Seconds left in the save estimate: full estimate before save, counting down during it."""
        if self.save_seconds <= 0.0:
            return 0.0
        if self.save_started_at is None:
            return self.save_seconds
        current = self.clock() if now is None else now
        return max(0.0, self.save_seconds - max(0.0, current - self.save_started_at))

    def begin_save(self) -> None:
        """Mark the start of the output save phase. The last tile's update already carries the
        whole save estimate, so nothing is sent until the save has run for a while."""
        if self.save_started_at is None:
            self.save_started_at = self.clock()

    def save_progress(self, *, detail: str = "") -> None:
        """Emit a progress update counting down the estimated save time."""
        now = self.clock()
        if self.save_started_at is None:
            self.save_started_at = now
        elapsed = max(
            0.0,
            now - (self.inference_started_at if self.inference_started_at is not None else now),
        )
        self.last_percentage = 100.0
        memory = self.memory_snapshot
        self.emit(
            ProgressUpdate(
                job_id=self.job_id,
                completed_tiles=self.last_completed_tiles,
                total_tiles=self.last_total_tiles,
                percentage=100.0,
                elapsed_seconds=elapsed,
                estimated_remaining_seconds=self.save_remaining(now),
                active_tile_size=0,
                device_free_memory=memory.get("device_free_memory", 0),
                device_allocated_memory=memory.get("device_allocated_memory", 0),
                system_ram_available=memory.get("system_ram_available", 0),
                system_memory_pressure_percent=memory.get("system_memory_pressure_percent", 0.0),
                system_memory_pressure_level=memory.get("system_memory_pressure_level", "unknown"),
                system_compressed_memory=memory.get("system_compressed_memory", 0),
                system_swap_used=memory.get("system_swap_used", 0),
                mps_tensor_allocated_memory=memory.get("mps_tensor_allocated_memory", 0),
                mps_driver_allocated_memory=memory.get("mps_driver_allocated_memory", 0),
                mps_recommended_max_memory=memory.get("mps_recommended_max_memory", 0),
                detail=detail,
            )
        )

    @contextmanager
    def saving(
        self,
        *,
        detail: str = "",
        interval: float = 1.0,
        strips: Callable[[], bool] | None = None,
    ) -> Iterator[None]:
        """Count down the save estimate while the output image is written. ``strips`` says,
        once it is written, whether png_writer wrote it (ImageManager.wrote_in_strips), so the
        save teaches the estimate of the writer that took it."""
        if self.save_seconds <= 0.0:
            yield
            return
        self.begin_save()
        stop = threading.Event()
        thread: threading.Thread | None = None
        if interval > 0:

            def _tick() -> None:
                while not stop.wait(interval):
                    self.save_progress(detail=detail)

            thread = threading.Thread(target=_tick, name="localsr-save-eta", daemon=True)
            thread.start()
        started = self.clock()
        try:
            yield
        finally:
            stop.set()
            if thread is not None:
                thread.join(timeout=1.0)
        if self.save_target is not None:
            output_format, bit_depth, megapixels, expected = self.save_target
            took_strips = strips() if strips is not None else expected
            record_save(
                output_format, bit_depth, megapixels, self.clock() - started, strips=took_strips
            )

    def _remaining(self, now: float, completed: int, total: int) -> float:
        """Estimate future stages using the latest measured weighted work rate."""
        if self.piece_seconds is not None:
            return self._pieces_remaining(now, completed, total)
        if self.rate is not None:
            if self.stage_pixels_total > 0:
                done, work = self.stage_pixels_done, self.stage_pixels_total
            else:
                done, work = completed, max(total, 1)
            speed = self.rate.seconds_per_unit()
            seconds = None if speed is None else max(0, work - done) * speed
        else:
            if self.stage_work_total > 0:
                done, work = self.stage_work_done, self.stage_work_total
            elif self.stage_pixels_total > 0:
                done, work = self.stage_pixels_done, self.stage_pixels_total
            else:
                done, work = completed, max(total, 1)
            if self.remaining_time is None:
                self.remaining_time = RemainingTime(work)
            self.remaining_time.update(now, done)
            speed = self.remaining_time.seconds_per_unit()
            seconds = self.remaining_time.remaining()
        active_weight = sum(self.weights[self.active_index : self.active_index + self.active_span])
        if speed is not None and active_weight > 0:
            self.weighted_speed = speed * work / active_weight
        future = sum(self.weights[self.active_index + self.active_span :])
        save_left = self.save_remaining(now)
        if self.weights_in_seconds:
            calibration = self._calibration()
            if seconds is None:
                if self.weighted_speed is None and self.expected_seconds <= 0:
                    return 0.0
                share = max(0, work - done) / max(work, 1)
                seconds = share * active_weight * calibration
            return seconds + future * calibration + save_left
        if seconds is None and self.weighted_speed is not None:
            seconds = max(0, work - done) / max(work, 1) * active_weight * self.weighted_speed
        if seconds is None:
            return 0.0
        return seconds + future * (self.weighted_speed or 0.0) + save_left

    def _pieces_remaining(self, now: float, done: int, total: int) -> float:
        """The step's pieces at their measured speed, or the expected one until it is known.
        Their speed says nothing about the model stages after the step, so it is not taken
        for them."""
        assert self.piece_seconds is not None
        if self.remaining_time is None:
            self.remaining_time = RemainingTime(max(total, 1))
        self.remaining_time.update(now, done)
        seconds = self.remaining_time.remaining()
        if seconds is None:
            seconds = max(0, total - done) * self.piece_seconds
        future = sum(self.weights[self.active_index + self.active_span :])
        save_left = self.save_remaining(now)
        if self.weights_in_seconds:
            return seconds + future * self._calibration() + save_left
        return seconds + future * (self.weighted_speed or 0.0) + save_left

    def _resolve_backend(self) -> tuple[str, str]:
        """The backend and precision the engine settled on for the running stage (it has
        loaded its model by the first tile), or an empty answer when it cannot say."""
        if self.backend is None:
            return ("", "")
        try:
            found = self.backend(self.active_stage)
        except Exception:  # noqa: BLE001 - a missing label must not stop a job
            return ("", "")
        if (
            isinstance(found, tuple)
            and len(found) == 2
            and all(isinstance(part, str) for part in found)
        ):
            return (found[0].split(":", 1)[0], found[1])
        return ("", "")

    def region(
        self,
        phase: str,
        box: tuple[int, int, int, int],
        pixels: Any,
        completed: int,
        total: int,
        picture_width: int,
        picture_height: int,
    ) -> None:
        """Show a region of a step that works on regions of its own (the windows of Dust &
        scratches, a face, a strip of Low light): outlined when it ``started``, painted with its
        finished ``pixels`` when ``completed``. ``box`` is (x, y, width, height) in the step's
        picture of ``picture_width`` x ``picture_height``.

        ``pixels`` is what `region_pixels` returns, or a function that makes it: it is called
        only when the viewer would take a picture now, so a step with hundreds of windows crops
        only the few that are shown. Nothing here counts as work done or as a speed measurement
        (a step's own `pieces` do that), and no regular grid is drawn for these regions."""
        x, y, width, height = (int(value) for value in box)
        right, bottom = min(x + width, int(picture_width)), min(y + height, int(picture_height))
        left, top = max(x, 0), max(y, 0)
        if right <= left or bottom <= top:
            return
        if (left, top, right, bottom) != (x, y, x + width, y + height):
            pixels = None  # Pixels cut for the whole box would not fit the part inside.
        size = max(right - left, bottom - top)
        if phase == "completed" and pixels is not None:
            force = bool(total > 0 and completed >= total)
            accepts = getattr(self.preview, "accepts", None)
            if accepts is None or accepts(force):
                values = pixels() if callable(pixels) else pixels
                if values is not None:
                    self.preview.submit(
                        job_id=self.job_id,
                        preview_kind="tile",
                        pixels=values,
                        force=force,
                        output_x=left,
                        output_y=top,
                        output_width=right - left,
                        output_height=bottom - top,
                        image_width=int(picture_width),
                        image_height=int(picture_height),
                        active_tile_size=size,
                        stage_index=self.active_index,
                        regions=1,
                    )
                    if force:
                        # The encoder keeps one pending frame, and the step's finished picture
                        # replaces it: wait until this last region's frame has been sent.
                        flush = getattr(self.preview, "flush", None)
                        if callable(flush):
                            flush()
        self.emit(
            TileUpdate(
                job_id=self.job_id,
                stage_index=self.active_index,
                phase=phase,
                completed_tiles=completed,
                total_tiles=total,
                output_x=left,
                output_y=top,
                output_width=right - left,
                output_height=bottom - top,
                image_width=int(picture_width),
                image_height=int(picture_height),
                active_tile_size=size,
                jpeg_base64="",
                regions=True,
            )
        )

    def _note_tile_shape(self, tile: Any) -> None:
        """Remember the biggest core tile and its halo (input pixels), for the timing sample."""
        core = max(int(getattr(tile, "core_w", 0) or 0), int(getattr(tile, "core_h", 0) or 0))
        if core <= 0:
            return
        if core >= self.tile_core:
            self.tile_core = core
            width = int(getattr(tile, "halo_w", 0) or 0) - int(getattr(tile, "core_w", 0) or 0)
            self.tile_halo = max(0, width // 2) if width >= 0 else None

    def tile(
        self,
        phase: str,
        tile: Any,
        tile_data: Any,
        completed: int,
        total: int,
        output_width: int,
        output_height: int,
        active_tile_size: int,
    ) -> None:
        timing_ns = timing_now_ns() if phase in {"started", "completed"} else None
        if phase == "started" and self.inference_started_at is None:
            # Model loading must not count as time spent on the first tile.
            self.inference_started_at = self.clock()
        if phase == "started" and self.first_started_at is None:
            self.first_started_at = self.clock()
            self.resolved = self._resolve_backend()
        if output_width > 0 and output_height > 0:
            self.stage_pixels_total = int(output_width) * int(output_height)
        self._note_tile_shape(tile)
        tile_work_total = (
            int(getattr(tile, "stage_compute_pixels", 0) or 0) if tile is not None else 0
        )
        if tile_work_total > 0:
            self.stage_work_total = tile_work_total
            if self.remaining_time is not None and self.stage_work_done == 0:
                self.remaining_time.total = float(tile_work_total)
        if phase == "reset":
            # Tiles start over at a smaller size; the speed in pixels per second still holds.
            self.stage_pixels_done = 0
            self.stage_work_done = 0
            self.stage_work_total = 0
            self.measurable = False
            if self.remaining_time is not None:
                self.remaining_time.restart(self.clock(), self.stage_pixels_total)
        elif phase == "completed" and tile is not None:
            # The first real tile can resolve an automatic ONNX job to the CPU.
            # A later change means this stage's time includes two different backends.
            resolved = self._resolve_backend()
            if resolved != self.resolved and resolved[0] == "cpu":
                if self.done_tiles:
                    self.measurable = False
                self.resolved = resolved
            pixels = round(int(tile.out_w) * int(tile.out_h) * self.tile_work_scale)
            self.stage_pixels_done += pixels
            tile_work = int(getattr(tile, "compute_pixels", 0) or 0)
            if tile_work > 0 and self.stage_work_total > 0:
                self.stage_work_done += tile_work
            if self.done_tiles == 0:
                self.first_done_at, self.first_done_pixels = self.clock(), pixels
            self.last_done_at = self.clock()
            self.done_tiles += 1
            self.done_pixels += pixels
        if phase == "completed" and tile_data is not None:
            self.preview.submit(
                job_id=self.job_id,
                preview_kind="tile",
                pixels=tile_data,
                force=bool(total > 0 and completed >= total),
                output_x=int(tile.out_x),
                output_y=int(tile.out_y),
                output_width=int(tile.out_w),
                output_height=int(tile.out_h),
                image_width=int(output_width),
                image_height=int(output_height),
                active_tile_size=int(active_tile_size),
                stage_index=self.active_index,
            )
        self.emit(
            TileUpdate(
                job_id=self.job_id,
                stage_index=self.active_index,
                phase=phase,
                completed_tiles=completed,
                total_tiles=total,
                output_x=int(tile.out_x) if tile is not None else 0,
                output_y=int(tile.out_y) if tile is not None else 0,
                output_width=int(tile.out_w) if tile is not None else 0,
                output_height=int(tile.out_h) if tile is not None else 0,
                image_width=int(output_width),
                image_height=int(output_height),
                active_tile_size=int(active_tile_size),
                jpeg_base64="",
                timing_ns=timing_ns,
            )
        )
