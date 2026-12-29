"""Mac photo batches: Neural Engine and GPU lanes over one tile queue, parallel saves.

The desktop sends queued photos that share one model and every setting as one
batch. On the Neural Engine route, for a model the Neural Engine runs (SPAN,
Real-ESRGAN's RRDBNet, FBCNN, PULSE), their tiles share one queue: two Neural Engine
runners and, on AC power, two Core ML GPU runners pull from it at one fixed
input shape, every photo is stitched on its own, and finished photos are saved
by several encoder threads.

Each photo stays its own job: it starts, reports progress and tiles, and
completes, fails or is cancelled on its own. Anything the lanes do not cover
(another model, a fix before the upscaler, Faces, a gate the lanes do not pass)
and any photo whose tiles the lanes cannot render go back to the caller, which
runs them through the normal per-photo runner.
"""

from __future__ import annotations

import io
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Any

import numpy as np
import torch
from PIL import Image

from localsr.core import disk_space
from localsr.core.batch_scheduler import PhotoFallback, max_open_photos, run_photo_batch
from localsr.core.coreml_runtime import CORE_ML_GPU
from localsr.core.disk_space import (
    DiskFullError,
    failure_fields,
    image_need,
    require_room,
)
from localsr.core.dng_output import prepare_dng_source
from localsr.core.eta import RemainingTime
from localsr.core.fits_io import read_fits_header
from localsr.core.image_formats import (
    PILLOW_INPUT_FORMATS,
    is_fits_input,
    is_raw_input,
    is_system_decoded,
    require_dng_source,
    require_fits_source,
)
from localsr.core.image_io import ImageManager, require_output_format, resolve_output_bit_depth
from localsr.core.inference import (
    InferenceEngine,
    _all_finite,
    _fixed_window,
    _quantise_8bit,
    _span_output_is_unstable,
)
from localsr.core.live_preview import LatestPreviewEncoder, PreviewPacket
from localsr.core.model_adapter import ModelAdapter, NormalizedModelInfo
from localsr.core.model_catalog import PHOTO_CATALOG_BY_ID
from localsr.core.output_publish import open_verified_source_bytes, open_verified_source_file
from localsr.core.output_writer import OutputWriter
from localsr.core.partial_image import fill_unfinished, partial_output_path, saved_tiles
from localsr.core.pipeline import PipelineStageError, resolve_image_pipeline
from localsr.core.speed_modes import BALANCED, FINEST, speed_mode_of
from localsr.core.target_size import MAX_EDGE, MAX_OUTPUT_PIXELS, require_format_edges
from localsr.core.tiling import generate_tiles
from localsr.protocol.messages import (
    EngineStatus,
    JobCancelled,
    JobCompleted,
    JobFailed,
    JobStarted,
    LivePreviewWarning,
    LogMessage,
    WorkerMessage,
)
from localsr.worker.image_job import emit_save_status, save_output, stage_backend_of
from localsr.worker.job_progress import ImageJobProgress

# Fixed input side per architecture, including tile core and overlap.
BATCH_SIDES = {"SPAN": 384, "ESRGAN": 384, "FBCNN": 576, "PULSE": 384}
# Encoder thread counts accommodate the throughput of each architecture.
ENCODERS = {"SPAN": 6, "PULSE": 6}
DEFAULT_ENCODERS = 4
# What differs between the photos of one batch; everything else must be equal.
_PHOTO_FIELDS = frozenset(
    {
        "job_id",
        "image_path",
        "output_path",
        "scratch_directory",
        "output_temporary_directory",
        "expected_output_dir_identity",
        "expected_scratch_dir_identity",
        "expected_source_file_identity",
    }
)


def _has_resolved_depth(data: Mapping[str, Any]) -> bool:
    """Whether ``output_bit_depth`` already states the single effective depth for this request."""
    raw_depth = data.get("output_bit_depth")
    if raw_depth is None:
        numeric_depth = 8
    elif isinstance(raw_depth, bool):
        return False
    else:
        try:
            numeric_depth = int(raw_depth)
        except (TypeError, ValueError):
            return False
    if numeric_depth not in (8, 16):
        return False
    fmt = str(data.get("output_format") or "").lower()
    if fmt == "dng" and numeric_depth != 16:
        return False
    photo_bit_depth = data.get("photo_bit_depth")
    if photo_bit_depth is None:
        return True
    if photo_bit_depth == "8":
        return numeric_depth == 8
    if photo_bit_depth == "16":
        return numeric_depth == 16
    return False


def batch_settings(data: Mapping[str, Any]) -> dict[str, Any] | None:
    """The recipe a photo shares with its batch, or None when it needs the normal runner."""
    if data.get("device") != "mps" or not data.get("neural_engine", True):
        return None
    if speed_mode_of(data) == FINEST:
        # Finest keeps the Neural Engine out: the normal runner takes the GPU route.
        return None
    if data.get("target_size") is not None:
        # Each photo resolves its own size from its own pixels; the normal runner does that.
        return None
    if str(data.get("output_format") or "").lower() == "fits":
        # FITS float serialization holds multiple full-resolution copies; keep it off parallel encoders.
        return None
    if not _has_resolved_depth(data):
        # Unresolved ("auto") or inconsistent direct depth requests resolve per photo on the normal runner.
        return None
    try:
        pipeline = resolve_image_pipeline(
            raw_stages=data.get("stages"),
            model_path=str(data["model_path"]),
            output_scale=data.get("output_scale"),
        )
    except (KeyError, ValueError):
        return None  # The normal runner reports an invalid recipe for each photo.
    if pipeline.preprocess_stages or pipeline.postprocess_stages:
        return None
    if any(stage.params or stage.mask_path or not stage.model_path for stage in pipeline.stages):
        return None
    if pipeline.primary is None or (
        data.get("output_scale") == 1 and pipeline.primary.kind == "upscale"
    ):
        return None
    if pipeline.primary.model_id in PHOTO_CATALOG_BY_ID:
        return None  # Photo bundles run their own tiles, one photo at a time.
    return {key: value for key, value in data.items() if key not in _PHOTO_FIELDS}


def _check_output_format(
    item: Mapping[str, Any], info: NormalizedModelInfo, *, measure_dng: bool = True
) -> int:
    fmt = str(item["output_format"]).lower()
    explicit_depth = item.get("output_bit_depth")
    photo_bit_depth = item.get("photo_bit_depth")
    bit_depth = resolve_output_bit_depth(
        fmt,
        output_bit_depth=int(explicit_depth) if explicit_depth is not None else None,
        photo_bit_depth=str(photo_bit_depth) if photo_bit_depth is not None else None,
        source_path=item.get("image_path"),
        expected_source_file_identity=item.get("expected_source_file_identity"),
    )
    require_output_format(
        str(item["output_format"]),
        **({"output_bit_depth": bit_depth} if bit_depth != 8 else {}),
    )
    final_scale = info.scale if item.get("output_scale") is None else int(item["output_scale"])
    if final_scale < 1 or final_scale > info.scale:
        raise ValueError(
            f"Output scale must be between 1 and the model's native {info.scale}\N{MULTIPLICATION SIGN} scale."
        )
    if fmt == "dng":
        if measure_dng:
            prepare_dng_source(item["image_path"])
        else:
            require_dng_source(item["image_path"])
    elif fmt == "fits":
        require_fits_source(item["image_path"])
    return final_scale


def _probe_macos_header(
    path: str, verified_id: dict[str, int] | None
) -> tuple[tuple[int, int], bool]:
    """Read pixel size and alpha of a macOS-decoded image (HEIC/HEIF/JXL) without decoding."""
    if verified_id is not None:
        with tempfile.TemporaryDirectory(prefix="localsr-probe-") as work:
            staged = Path(work) / f"input{Path(path).suffix or '.heic'}"
            staged.write_bytes(open_verified_source_bytes(path, verified_id))
            result = subprocess.run(
                [
                    "/usr/bin/sips",
                    "-g",
                    "pixelWidth",
                    "-g",
                    "pixelHeight",
                    "-g",
                    "hasAlpha",
                    str(staged),
                ],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
    else:
        result = subprocess.run(
            [
                "/usr/bin/sips",
                "-g",
                "pixelWidth",
                "-g",
                "pixelHeight",
                "-g",
                "hasAlpha",
                str(Path(path).resolve()),
            ],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    if result.returncode != 0:
        raise OSError(f"sips could not inspect {Path(path).name}")
    values: dict[str, str] = {}
    for line in (result.stdout or "").splitlines():
        if ":" in line:
            key, value = line.split(":", 1)
            values[key.strip()] = value.strip()
    width, height = int(values["pixelWidth"]), int(values["pixelHeight"])
    if width <= 0 or height <= 0:
        raise ValueError(f"Invalid dimensions for {Path(path).name}")
    return (width, height), values.get("hasAlpha", "").lower() == "yes"


def _probe_photo_header(data: Mapping[str, Any]) -> tuple[tuple[int, int], bool]:
    """Read ``((width, height), has_alpha)`` from a photo header, honoring file identity."""
    path = str(data["image_path"])
    expected_id = data.get("expected_source_file_identity")
    verified_id = expected_id if isinstance(expected_id, dict) else None
    if is_fits_input(path):
        fits_source: str | bytes = (
            open_verified_source_bytes(path, verified_id) if verified_id is not None else path
        )
        header = read_fits_header(fits_source, name=Path(path).name)
        return (header.width, header.height), False
    if is_raw_input(path):
        import rawpy

        raw_input: str | io.BytesIO = (
            io.BytesIO(open_verified_source_bytes(path, verified_id))
            if verified_id is not None
            else path
        )
        with rawpy.imread(raw_input) as raw:
            width, height = int(raw.sizes.width), int(raw.sizes.height)
            if raw.sizes.flip in (5, 6):
                width, height = height, width
            return (width, height), False
    if is_system_decoded(path):
        return _probe_macos_header(path, verified_id)
    if verified_id is not None:
        with open_verified_source_file(path, verified_id) as handle:
            with Image.open(handle, formats=PILLOW_INPUT_FORMATS) as header:
                return header.size, "A" in header.mode
    with Image.open(path, formats=PILLOW_INPUT_FORMATS) as header:
        return header.size, "A" in header.mode


def _format_possible(item: Mapping[str, Any], info: NormalizedModelInfo) -> bool:
    try:
        _check_output_format(item, info, measure_dng=False)
    except ValueError:
        return False
    return True


def save_bytes(
    width: int,
    height: int,
    scale: int,
    output_scale: int,
    alpha: bool,
    bit_depth: int = 8,
    output_format: str = "",
) -> int:
    """Peak bytes one save holds for a ``width`` x ``height`` native-scale output.

    Pillow copies the transposed output (3 B/px) into an RGB image (4 B/px), and
    the save reads the output's pages; the estimate uses 8 B/px. A smaller
    output scale adds the resized RGB copy; alpha adds the RGBA image (4 B/px) and
    its scaled alpha plane (1 B/px). At 16 bits, sample buffers double. FITS uses
    its float-buffer serialization estimate.
    """
    native = width * height
    final = round(width * output_scale / scale) * round(height * output_scale / scale)
    if output_format.lower() == "fits":
        return disk_space.save_memory_bytes(native, final, "fits", alpha=alpha, bit_depth=bit_depth)
    total = 8 * native
    if output_scale != scale:
        total += 4 * final
    if alpha:
        total += 5 * final
    return total * (2 if bit_depth == 16 else 1)


def default_memory_budget() -> int:
    """What saves may hold at once: a quarter of the memory, 2 GiB when unknown."""
    # psutil works on every platform; os.sysconf does not exist on Windows.
    from localsr.core.system_memory import total_memory_bytes

    try:
        total = total_memory_bytes()
    except (OSError, RuntimeError, AttributeError):
        return 2 * 2**30
    return total // 4 if total > 0 else 2 * 2**30


def read_ac_power() -> bool:
    """Whether the Mac draws from AC power; anything unclear counts as battery."""
    try:
        result = subprocess.run(
            ["/usr/bin/pmset", "-g", "batt"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=2,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return "Now drawing from 'AC Power'" in (result.stdout or "")


class PowerSource:
    """The power source, read again at most once per ``interval`` seconds."""

    def __init__(
        self,
        read: Callable[[], bool] = read_ac_power,
        *,
        interval: float = 5.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._read, self._interval, self._clock = read, interval, clock
        self._lock = threading.Lock()
        self._checked: float | None = None
        self._ac = False

    def on_ac(self) -> bool:
        with self._lock:
            now = self._clock()
            if self._checked is None or now - self._checked >= self._interval:
                self._ac = bool(self._read())
                self._checked = now
            return self._ac


class _Lane:
    """One native runner: renders a tile of any photo at the batch's fixed shape."""

    def __init__(self, runner, shape: tuple[int, int], info: NormalizedModelInfo, power=None):
        self.runner, self.shape, self.info, self.power = runner, shape, info, power
        self.unit = runner.unit
        self.tiles = 0

    @property
    def available(self) -> bool:
        # The GPU lane works only on AC power; the Neural Engine always.
        return self.power is None or self.power.on_ac()

    def __call__(self, photo: _Photo, tile) -> Any:
        window = _fixed_window(photo.tensor, tile, self.shape)
        if window is None:
            raise ValueError("A batch tile does not fit the lane's input shape.")
        pixels, top, left = window
        with torch.inference_mode():
            output = torch.as_tensor(
                self.runner.predict({"image": pixels.numpy()[None]})["restored"]
            )
            scale = self.info.scale
            expected = (1, self.info.out_channels, self.shape[0] * scale, self.shape[1] * scale)
            if tuple(output.shape) != expected:
                raise ValueError(f"Core ML returned a {tuple(output.shape)} tile, not {expected}.")
            if not _all_finite(output):
                raise PhotoFallback("Model produced NaN or Infinity.")
            core = output[
                0,
                :,
                top * scale : top * scale + tile.out_h,
                left * scale : left * scale + tile.out_w,
            ]
            # The normal runner retries such regions with more context.
            if self.info.architecture == "SPAN" and _span_output_is_unstable(core):
                raise PhotoFallback("SPAN produced extreme pixel values.")
            self.tiles += 1
            if photo.bit_depth == 16:
                return (
                    core.to(torch.float32, copy=True)
                    .clamp_(0, 1)
                    .mul_(65535.0)
                    .round_()
                    .to(torch.int32)
                    .numpy()
                    .astype(np.uint16, copy=False)
                )
            return _quantise_8bit(core).numpy()


class _Photo:
    """One photo of a batch: its input, output writer, progress and save."""

    def __init__(self, batch: ImageBatchRunner, data, manager, image, info, shape):
        self.batch, self.data, self.manager, self.info = batch, data, manager, info
        self.bit_depth = int(data.get("output_bit_depth") or 8)
        self.tensor = image["tensor"]
        # The save needs the metadata and alpha, not the decoded input.
        self.image = {key: value for key, value in image.items() if key != "tensor"}
        self.core = shape[0] - 2 * int(data["halo"])
        height, width = self.tensor.shape[-2:]
        self.width, self.height = width * info.scale, height * info.scale
        self.tiles = list(generate_tiles(width, height, self.core, int(data["halo"]), info.scale))
        self.pipeline = resolve_image_pipeline(
            raw_stages=data.get("stages"),
            model_path=str(data["model_path"]),
            output_scale=data.get("output_scale"),
        )
        job_id = str(data["job_id"])
        self.preview = batch.preview_factory(
            batch.emit_preview,
            lambda message, jid=job_id: batch.emit(LivePreviewWarning(job_id=jid, message=message)),
            enabled=bool(data.get("preview_enabled", True)),
            max_fps=float(data.get("preview_max_fps", 2.0)),
            max_dimension=int(data.get("preview_max_dimension", 1280)),
        )
        self.progress = ImageJobProgress(
            data["job_id"],
            self.pipeline,
            data["device"],
            batch.emit,
            self.preview,
            clock=batch.clock,
            rate=batch.rate,
            # The backend the batch's model settled on, for the batch speed it reports.
            backend=lambda stage: stage_backend_of(batch.engine, stage),
        )
        target_pixels = (
            (int(data["target_pixels"][0]), int(data["target_pixels"][1]))
            if data.get("target_pixels")
            else None
        )
        self.progress.configure_work(
            width,
            height,
            info.scale,
            output_format=str(data.get("output_format") or ""),
            output_bit_depth=self.bit_depth,
            output_scale=int(data["output_scale"]) if data.get("output_scale") else None,
            target_pixels=target_pixels,
            alpha=manager.alpha_channel is not None,
        )
        self.completed = 0
        # The finished tiles, [x, y, width, height] in output pixels, for a kept part.
        self.finished: list[tuple[int, int, int, int]] = []
        self.nbytes = save_bytes(
            self.width,
            self.height,
            info.scale,
            int(data.get("output_scale") or info.scale),
            getattr(manager, "alpha_channel", None) is not None,
            bit_depth=self.bit_depth,
            output_format=str(data.get("output_format") or ""),
        )
        self.writer = OutputWriter(
            (info.out_channels, self.height, self.width),
            dtype=np.uint16 if self.bit_depth == 16 else np.uint8,
            temporary_directory=data.get("scratch_directory"),
            expected_dir_identity=data.get("expected_scratch_dir_identity"),
        )

    def start(self) -> None:
        self.batch.announce(self.data)
        self.batch.photo_started(self.width * self.height)
        self.progress.start(self.pipeline.primary_index, self.pipeline.primary)

    def dispatch(self, tile) -> None:
        # A retried tile starts again; the count stays the tiles done so far.
        self.progress.tile(
            "started",
            tile,
            None,
            self.completed,
            len(self.tiles),
            self.width,
            self.height,
            self.core,
        )

    def stitch(self, tile, pixels) -> None:
        try:
            self.writer.write_tile(pixels, tile.out_x, tile.out_y)
        except Exception as error:  # noqa: BLE001 - reported like the normal runner's
            raise PipelineStageError(self.pipeline.primary, str(error)) from error
        self.completed += 1
        self.finished.append((tile.out_x, tile.out_y, tile.out_w, tile.out_h))
        total = len(self.tiles)
        self.batch.tile_done(int(tile.out_w) * int(tile.out_h))
        self.progress.tile(
            "completed", tile, pixels, self.completed, total, self.width, self.height, self.core
        )
        self.progress.update(self.completed, total, self.core)
        if self.completed == total:
            self.progress.complete(self.pipeline.primary_index, self.pipeline.primary)
            self.tensor = None

    def encode(self) -> float:
        """Save atomically; returns the seconds from the first tile to the saved file."""
        # Only a photo whose tiles are all done is encoded; a stop never discards it.
        save_message = emit_save_status(
            self.batch.emit, self.data["job_id"], self.writer, self.info, self.data
        )
        with self.progress.saving(
            detail=save_message, strips=lambda: getattr(self.manager, "wrote_in_strips", False)
        ):
            notes = save_output(
                self.manager, self.writer, self.image, self.info, self.data, threading.Event()
            )
        if notes:
            self.batch.save_notes[str(self.data["job_id"])] = notes
        published_sha = getattr(self.manager, "last_published_sha256", None) or ""
        if published_sha:
            self.batch.save_sha256[str(self.data["job_id"])] = published_sha
        published_ns = getattr(self.manager, "last_published_ns", None)
        if published_ns is not None:
            self.batch.save_timing[str(self.data["job_id"])] = published_ns
        started = self.progress.inference_started_at
        return self.batch.clock() - (started if started is not None else self.batch.clock())

    def save_kept(self) -> tuple[str, bool]:
        """A stop that keeps the finished part: a photo with every tile done is saved as
        usual, one with some as `<name>_partial` with the rest a plain resize. Returns the
        saved path and whether it is partial."""
        complete = self.completed == len(self.tiles)
        data = self.data
        if not complete:
            fill_unfinished(self.writer.get_array(), self.finished, self.tensor)
            data = {**data, "output_path": partial_output_path(str(data["output_path"]))}
        emit_save_status(self.batch.emit, self.data["job_id"], self.writer, self.info, self.data)
        notes = save_output(
            self.manager, self.writer, self.image, self.info, data, threading.Event()
        )
        if notes:
            self.batch.save_notes[str(self.data["job_id"])] = notes
        published_sha = getattr(self.manager, "last_published_sha256", None) or ""
        if published_sha:
            self.batch.save_sha256[str(self.data["job_id"])] = published_sha
        return str(data["output_path"]), not complete

    def close(self) -> None:
        self.preview.close()
        self.tensor = None
        self.writer.cleanup()


class ImageBatchRunner:
    """Run what the lanes can of one batch; hand the rest back for the normal runner."""

    def __init__(
        self,
        *,
        engine: InferenceEngine,
        model_adapter: ModelAdapter,
        cancel_event: threading.Event,
        emit: Callable[[WorkerMessage], None],
        emit_preview: Callable[[PreviewPacket], None],
        preview_factory: Callable[..., LatestPreviewEncoder] = LatestPreviewEncoder,
        power: PowerSource | None = None,
        memory_budget: int | None = None,
        clock: Callable[[], float] = time.monotonic,
        keep_partial: Callable[[str], bool] | None = None,
        stopped: Callable[[str], bool] | None = None,
        announced: Iterable[str] = (),
    ) -> None:
        # Whether the stop of a photo (by its job id) keeps its finished part.
        self.keep_partial = keep_partial
        # Whether a photo was asked to stop. The lanes share one stop, so a stop for one photo
        # stops them all; the photos it was not for go back to run on their own. Without it
        # every stop is for the whole batch.
        self.stopped = stopped
        self.engine = engine
        self.model_adapter = model_adapter
        self.cancel_event = cancel_event
        self.emit = emit
        self.emit_preview = emit_preview
        self.preview_factory = preview_factory
        self.power = power or PowerSource()
        self.memory_budget = memory_budget or default_memory_budget()
        self.clock = clock
        self.lane_tile_counts: dict[str, int] = {}
        # What each saved photo's save left out, until its job_completed carries it.
        self.save_notes: dict[str, list[str]] = {}
        self.save_sha256: dict[str, str] = {}
        self.save_timing: dict[str, int] = {}
        self.lane_notes: list[str] = []
        self._announced: set[str] = set(announced)
        self._focus = ""
        # The speed of all lanes together over the whole batch: a photo's remaining time is
        # its unfinished pixels at this speed, whichever lane reports last.
        self.rate = RemainingTime(1.0)
        self._pixels_done = 0
        self._photos_started = 0
        self._started_pixels = 0
        self._photo_count = 0

    def announce(self, data: Mapping[str, Any]) -> None:
        """A photo's JobStarted, once: the desktop then shows this photo."""
        job_id = str(data["job_id"])
        self._focus = job_id
        if job_id not in self._announced:
            self._announced.add(job_id)
            self.emit(JobStarted(job_id=job_id))

    def run(self, jobs: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Report every photo the lanes finish, fail or cancel; return the others in order."""
        self.lane_tile_counts = {}
        self.lane_notes = []
        if self.cancel_event.is_set():
            return self._end_stopped(jobs)
        # The checkpoint read is bounded and cancellable like a single job's. Its status
        # waits for the first photo's start, and an earlier job's callback must not hear it.
        self.model_adapter.cancel_event = self.cancel_event
        self.model_adapter.status_callback = None
        info = self._plan(jobs)
        if info is None:
            return list(jobs)
        if not any(_format_possible(item, info) for item in jobs):
            remaining = list(jobs)
            try:
                self._decode_first(remaining, info)
            except InterruptedError:
                return self._end_stopped(remaining)
            return []
        encoders = self._encoders_that_fit(jobs, info)
        if encoders is None:
            return list(jobs)
        shape = (BATCH_SIDES[info.architecture],) * 2
        data = jobs[0]
        self.announce(data)
        remaining = list(jobs)
        self.engine.speed_mode = speed_mode_of(data)
        try:
            try:
                self.engine.neural_engine_enabled = True
                self.engine.status_callback = lambda message: self.emit(
                    EngineStatus(job_id=self._focus, message=message)
                )
                self.model_adapter.status_callback = self.engine.status_callback
                self._take_engine_notes()
                self.engine.release_models_except({data["model_path"]})
                self.engine.load_model(
                    data["model_path"],
                    data["device"],
                    data["precision"],
                    info,
                    safe_memory=data["safe_memory"],
                )
                model = self.engine.active_model
                if not callable(getattr(model, "batch_lanes", None)):
                    return remaining
                model.set_cancel_event(self.cancel_event)
                handed = self._decode_first(remaining, info)
                if not handed:
                    return []
                tensor = handed["first"][1]["tensor"]
                sample = self._sample(tensor, shape, int(data["halo"]), info.scale)
                del tensor
                # The GPU lanes are loaded on battery too; they take tiles only on AC power.
                with torch.inference_mode():
                    runners = model.batch_lanes(sample, shape, gpu=True)
                del sample
                # A route the lanes gave up is told on the result of every photo they finish; a
                # photo handed back runs the normal path, which says it for itself.
                self.lane_notes = self._take_engine_notes()
            except InterruptedError:
                return self._end_stopped(remaining)
            except Exception as error:  # noqa: BLE001 - the normal runner reports per photo
                self._log(f"Photo batch lanes are unavailable; using the normal runner: {error}")
                return remaining
            if not runners:
                return remaining
            return self._run_lanes(remaining, handed, model, runners, info, shape, encoders)
        finally:
            self.engine.speed_mode = BALANCED

    def _stops(self, data: Mapping[str, Any]) -> bool:
        """Whether the stop that came is for this photo."""
        return self.stopped is None or self.stopped(str(data["job_id"]))

    def _end_stopped(self, jobs: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """After a stop: cancel the photos it was for, and return the others for the normal
        runner."""
        others = []
        for data in jobs:
            if self._stops(data):
                self.emit(JobCancelled(job_id=str(data["job_id"])))
            else:
                others.append(data)
        return others

    def _plan(self, jobs: list[dict[str, Any]]) -> NormalizedModelInfo | None:
        if len(jobs) < 2:
            return None
        settings = batch_settings(jobs[0])
        if settings is None or any(batch_settings(data) != settings for data in jobs[1:]):
            return None
        try:
            info = self.model_adapter.inspect(str(jobs[0]["model_path"]))
        except Exception:  # noqa: BLE001 - the normal runner reports it for each photo
            return None
        side = BATCH_SIDES.get(info.architecture)
        if side is None or info.in_channels != 3 or info.out_channels != 3:
            return None
        return info if side > 2 * int(jobs[0]["halo"]) else None

    def _encoders_that_fit(
        self, jobs: list[dict[str, Any]], info: NormalizedModelInfo
    ) -> int | None:
        """The encoder count whose open photos fit on the disk, fewer than usual when needed.

        None when not even one encoder fits: the photos then go one at a time through the
        normal runner, which refuses each that cannot be written, with the reason.
        """
        usual = ENCODERS.get(info.architecture, DEFAULT_ENCODERS)
        largest = None
        for data in jobs:
            try:
                size, alpha = _probe_photo_header(data)
            except Exception:  # noqa: BLE001 - that photo fails on its own when it is decoded
                continue
            if largest is None or size[0] * size[1] > largest[0][0] * largest[0][1]:
                largest = (size, alpha)
        if largest is None:
            return usual
        (width, height), alpha = largest
        data = jobs[0]
        need = image_need(
            width,
            height,
            info.scale,
            data.get("output_scale"),
            str(data["output_format"]),
            alpha,
            bit_depth=int(data.get("output_bit_depth") or 8),
        )
        memmap_folders: dict[int, Path] = {}
        temp_folders: dict[int, Path] = {}
        for item in jobs:
            memmap_folder, temp_folder = disk_space.job_folders(item)
            memmap_folders.setdefault(disk_space.volume_of(memmap_folder).device, memmap_folder)
            temp_folders.setdefault(disk_space.volume_of(temp_folder).device, temp_folder)
        for encoders in range(usual, 0, -1):
            claims = [
                *(
                    (folder, max_open_photos(encoders) * need.scratch)
                    for folder in memmap_folders.values()
                ),
                *((folder, encoders * need.encoded) for folder in temp_folders.values()),
            ]
            try:
                require_room(claims)
            except DiskFullError as error:
                refusal = error
                continue
            if encoders < usual:
                self._log(f"Photo batch lanes run with {encoders} encoders: the disk is short.")
            return encoders
        self._log(f"Photo batch lanes are off; the photos run one at a time. {refusal}")
        return None

    def _open_decoded(
        self, item: Mapping[str, Any], info: NormalizedModelInfo
    ) -> tuple[dict[str, Any], ImageManager]:
        self._check_cancelled()
        final_scale = _check_output_format(item, info)
        manager = ImageManager()
        fmt = str(item["output_format"]).lower()
        explicit_depth = item.get("output_bit_depth")
        photo_bit_depth = item.get("photo_bit_depth")
        bit_depth = resolve_output_bit_depth(
            fmt,
            output_bit_depth=int(explicit_depth) if explicit_depth is not None else None,
            photo_bit_depth=str(photo_bit_depth) if photo_bit_depth is not None else None,
            source_path=str(item["image_path"]),
            expected_source_file_identity=item.get("expected_source_file_identity"),
        )
        load_kw: dict[str, Any] = {}
        if bit_depth == 16:
            load_kw["bit_depth"] = 16
        if is_fits_input(item["image_path"]):
            load_kw["fits_stretch"] = (
                "none" if fmt == "fits" else str(item.get("fits_stretch") or "auto")
            )
        if item.get("expected_source_file_identity") is not None:
            load_kw["expected_source_file_identity"] = item["expected_source_file_identity"]
        image = manager.load(item["image_path"], **load_kw)
        height, width = image["tensor"].shape[-2:]
        out_width, out_height = width * final_scale, height * final_scale
        if str(item["output_format"]).lower() == "dng":
            from localsr.core.dng_writer import MAX_PIXELS, TOO_LARGE_MESSAGE

            if out_width * out_height > MAX_PIXELS:
                raise ValueError(TOO_LARGE_MESSAGE)
        if (
            out_width > MAX_EDGE
            or out_height > MAX_EDGE
            or out_width * out_height > MAX_OUTPUT_PIXELS
        ):
            raise ValueError(
                f"A photo of {width} \N{MULTIPLICATION SIGN} {height} px at "
                f"{out_width} \N{MULTIPLICATION SIGN} {out_height} px is larger than LocalSR writes."
            )
        require_format_edges(item["output_format"], out_width, out_height)
        return image, manager

    def _decode_first(
        self, remaining: list[dict[str, Any]], info: NormalizedModelInfo
    ) -> dict[str, tuple]:
        """Decode the first photo that opens; it supplies the gate's sample tile.

        It comes in a dict that the batch empties when it opens that photo, so no
        other reference keeps the decoded input alive for the whole batch.
        """
        while remaining:
            data = remaining[0]
            try:
                image, manager = self._open_decoded(data, info)
                return {"first": (data, image, manager)}
            except InterruptedError:
                raise
            except Exception as error:  # noqa: BLE001 - this photo only, as in the normal runner
                remaining.pop(0)
                self.announce(data)
                self.emit(
                    JobFailed(
                        job_id=str(data["job_id"]),
                        **failure_fields(error, data.get("output_path")),
                    )
                )
        return {}

    @staticmethod
    def _sample(tensor: torch.Tensor, shape, halo: int, scale: int) -> torch.Tensor:
        height, width = tensor.shape[-2:]
        tile = next(generate_tiles(width, height, shape[0] - 2 * halo, halo, scale))
        window = _fixed_window(tensor, tile, shape)
        if window is None:
            raise ValueError("The batch overlap does not fit the lane shape.")
        return window[0][None].contiguous()

    def _run_lanes(
        self, remaining, handed, model, runners, info, shape, encoders
    ) -> list[dict[str, Any]]:
        lanes = [
            _Lane(runner, shape, info, self.power if runner.unit == CORE_ML_GPU else None)
            for runner in runners
        ]
        # Each lane's first tile may still carry a one-off cost.
        self.rate = RemainingTime(1.0, warmup=len(lanes))
        self._pixels_done = self._photos_started = self._started_pixels = 0
        self._photo_count = len(remaining)

        def open_photo(item):
            decoded = handed.pop("first", None)
            if decoded is not None and decoded[0] is item:
                self._check_cancelled()
                _, image, manager = decoded
            else:
                image, manager = self._open_decoded(item, info)
            return _Photo(self, item, manager, image, info, shape)

        last = [self.clock()]

        def finished(item, inference_seconds):
            now = self.clock()
            # Photos overlap: report each one's share of the batch's time, so the
            # queue's time estimate stays right for later batches.
            elapsed, last[0] = now - last[0], now
            self.emit(
                JobCompleted(
                    job_id=str(item["job_id"]),
                    elapsed_seconds=elapsed,
                    inference_seconds=max(inference_seconds, 0.0),
                    output_path=item["output_path"],
                    notes=" ".join(
                        [*self.lane_notes, *self.save_notes.pop(str(item["job_id"]), [])]
                    ),
                    output_sha256=self.save_sha256.pop(str(item["job_id"]), ""),
                    timing_ns=self.save_timing.pop(str(item["job_id"]), None),
                )
            )

        def kept(item, photo: _Photo):
            path, partial = photo.save_kept()
            now = self.clock()
            elapsed, last[0] = now - last[0], now
            output_scale = int(item.get("output_scale") or photo.info.scale)
            self.emit(
                JobCompleted(
                    job_id=str(item["job_id"]),
                    elapsed_seconds=elapsed,
                    output_path=path,
                    notes=" ".join(
                        [*self.lane_notes, *self.save_notes.pop(str(item["job_id"]), [])]
                    ),
                    partial=partial,
                    output_sha256=self.save_sha256.pop(str(item["job_id"]), ""),
                    finished_tiles=saved_tiles(photo.finished, photo.info.scale, output_scale)
                    if partial
                    else [],
                    total_tiles=len(photo.tiles) if partial else 0,
                )
            )

        try:
            returned = run_photo_batch(
                remaining,
                open_photo=open_photo,
                lanes=lanes,
                cancel=self.cancel_event,
                finished=finished,
                failed=lambda item, error: self.emit(
                    JobFailed(
                        job_id=str(item["job_id"]),
                        **failure_fields(error, item.get("output_path")),
                    )
                ),
                cancelled=lambda item: self.emit(JobCancelled(job_id=str(item["job_id"]))),
                lane_failed=lambda lane, error: self._lane_failed(model, lane, error),
                encoders=encoders,
                memory_budget=self.memory_budget,
                keep=(
                    (lambda item: self.keep_partial(str(item["job_id"])))
                    if self.keep_partial
                    else None
                ),
                kept=kept,
                stopped=self._stops,
            )
        finally:
            handed.clear()
            for lane in lanes:
                self.lane_tile_counts[lane.unit] = (
                    self.lane_tile_counts.get(lane.unit, 0) + lane.tiles
                )
        return returned

    def photo_started(self, pixels: int) -> None:
        """A photo's tiles begin: the batch's size is that of the photos seen so far, scaled."""
        self._photos_started += 1
        self._started_pixels += pixels
        self.rate.total = float(self._started_pixels / self._photos_started * self._photo_count)

    def tile_done(self, pixels: int) -> None:
        self._pixels_done += pixels
        self.rate.update(self.clock(), float(self._pixels_done))

    def _lane_failed(self, model, lane: _Lane, error: BaseException) -> None:
        self._log(f"A batch lane on {lane.unit} stopped: {error}")
        # The next batch loads fresh runners instead of this one again.
        forget = getattr(model, "forget_batch_unit", None)
        if callable(forget):
            forget(lane.unit)

    def _take_engine_notes(self) -> list[str]:
        take = getattr(self.engine, "take_notes", None)
        return take() if callable(take) else []

    def _check_cancelled(self) -> None:
        if self.cancel_event.is_set():
            raise InterruptedError("Cancelled before the photo started.")

    def _log(self, message: str) -> None:
        self.emit(LogMessage(level="info", message=message))
