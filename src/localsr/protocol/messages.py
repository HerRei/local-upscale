import json
import os
import time
from dataclasses import asdict, dataclass, field
from typing import Any, Protocol

# The worker protocol is deliberately versioned independently from the desktop
# application.  Version 1 is a backwards-compatible superset of the original
# Version 1 JSON-lines messages: existing clients may still wait for worker_ready,
# while newer hosts negotiate capabilities with HandshakeRequest.
PROTOCOL_VERSION = 1
MIN_PROTOCOL_VERSION = 1


_TIMING_STAMPS = os.environ.get("LOCALSR_TIMING_STAMPS") == "1"


def timing_now_ns() -> int | None:
    return time.monotonic_ns() if _TIMING_STAMPS else None


class WorkerMessage(Protocol):
    """A serializable event accepted by the worker's JSON-lines transport."""

    def to_json(self) -> str: ...


@dataclass
class HandshakeRequest:
    client_name: str
    client_version: str
    protocol_version: int = PROTOCOL_VERSION

    def to_json(self) -> str:
        return json.dumps({"type": "handshake_request", "data": asdict(self)})


@dataclass
class EngineInfo:
    protocol_version: int
    minimum_protocol_version: int
    engine_id: str
    engine_version: str
    features: list[str]
    model_formats: list[str]
    video_engines: list[str]
    timing_clock_received_ns: int | None = None
    timing_clock_sent_ns: int | None = None

    def to_json(self) -> str:
        data = asdict(self)
        if self.timing_clock_received_ns is None or self.timing_clock_sent_ns is None:
            del data["timing_clock_received_ns"]
            del data["timing_clock_sent_ns"]
        return json.dumps({"type": "engine_info", "data": data})


@dataclass
class ProtocolError:
    code: str
    message: str
    supported_protocol_version: int = PROTOCOL_VERSION

    def to_json(self) -> str:
        return json.dumps({"type": "protocol_error", "data": asdict(self)})


@dataclass
class JobRequest:
    job_id: str
    image_path: str
    model_path: str
    output_path: str
    output_format: str
    device: str
    tile_size: int
    halo: int
    precision: str
    jpeg_quality: int
    preserve_metadata: bool
    safe_memory: bool
    output_scale: int | None = None
    # The output size as a box in pixels, instead of output_scale (engine feature
    # image_target_size), and the pixel density written into the file with it.
    target_size: dict[str, object] | None = None
    output_ppi: int | None = None
    face_model_path: str | None = None
    face_fidelity: float = 0.7
    allow_unverified_checkpoint: bool | None = None
    approved_checkpoint_sha256: str | None = None
    preview_enabled: bool = True
    preview_max_fps: float = 2.0
    preview_max_dimension: int = 1280
    scratch_directory: str | None = None
    output_temporary_directory: str | None = None
    expected_output_dir_identity: dict[str, int] | None = None
    expected_scratch_dir_identity: dict[str, int] | None = None
    expected_source_file_identity: dict[str, int] | None = None
    stages: list[dict[str, object]] | None = None
    # Apple silicon: run supported models through Core ML on the Neural Engine.
    neural_engine: bool = True
    automatic_device: bool = False
    output_bit_depth: int = 8
    # Each step before the main model sends its picture at this size (stage_results).
    stage_picture_max_dimension: int | None = None
    # A folder for each step's full-size picture, as <stage_index>.png (or .jpg when disk is low) (stage_results).
    stage_results_directory: str | None = None
    # C5/C6 optional photo settings: left out of the wire message when None.
    fits_stretch: str = "auto"
    photo_bit_depth: str | None = None
    # Mark the finished file as an AI composite (the picture of an Expand edit); left out when off.
    composite_tag: bool = False
    # Faster or Finest (engine feature speed_modes); None (Balanced) stays off the wire.
    speed_mode: str | None = None

    def to_json(self) -> str:
        data = asdict(self)
        if not data["composite_tag"]:
            del data["composite_tag"]
        if data["photo_bit_depth"] is None:
            del data["photo_bit_depth"]
        if data["speed_mode"] is None:
            del data["speed_mode"]
        if not data["automatic_device"]:
            del data["automatic_device"]
        return json.dumps({"type": "job_request", "data": data})


@dataclass
class ImageBatchRequest:
    """Photos of one recipe for the Mac lanes (engine feature image_batch_v1)."""

    jobs: list[dict[str, object]]

    def to_json(self) -> str:
        return json.dumps({"type": "image_batch_request", "data": asdict(self)})


@dataclass
class EditJobRequest:
    job_id: str
    image_path: str
    output_path: str
    model_id: str
    bundle_dir: str
    runtime_path: str
    prompt: str
    device: str
    max_dimension: int = 512
    steps: int = 40
    seed: int = 42
    accepted_terms: bool = False
    scratch_directory: str | None = None
    output_temporary_directory: str | None = None
    expected_output_dir_identity: dict[str, int] | None = None
    expected_scratch_dir_identity: dict[str, int] | None = None
    expected_source_file_identity: dict[str, int] | None = None
    family: str = ""
    custom_files: dict[str, str] | None = None
    edit_text_encoder: str = "auto"
    edit_vae: str = "auto"
    edit_vram_limit_mb: int = 0
    edit_allow_any_size: bool = False
    edit_allow_over_minimum: bool = False
    edit_exact_size: bool | None = None
    # "lightning" applies the family's 4-step LoRA at lightning_lora_path, a file the host
    # resolves from the installed catalog item when it sends the job.
    speed: str = "full"
    lightning_lora_path: str | None = None
    # The painted area of an edit, a mask the size of the photo: only that area changes.
    mask_path: str | None = None
    # Reference images, in order: each one is passed as a further -r after the photo.
    reference_paths: list[str] | None = None
    # Generative Expand (Labs): pixels added on each side, and the installed add-on file.
    expand: dict[str, int] | None = None
    expand_lora_path: str | None = None
    # The app's photo model for the new area (optional; bicubic without it).
    expand_upscale_model_path: str | None = None
    # User-selected .safetensors LoRA adapters ({path, weight}); left out when absent/empty.
    user_loras: list[dict[str, Any]] | None = None

    def to_json(self) -> str:
        # An optional field left at None is left out: the schema takes its absence, and
        # lightning_lora_path is never null.
        data = {key: value for key, value in asdict(self).items() if value is not None}
        if not self.edit_exact_size:
            data.pop("edit_exact_size", None)
        if not self.user_loras:
            data.pop("user_loras", None)
        return json.dumps({"type": "edit_job_request", "data": data})


@dataclass
class VideoJobRequest:
    """Run frame-by-frame or temporal video restoration in the worker.

    ``model_kind=spandrel_image`` uses the normal tiled image engine for each
    frame. Other kinds route to a vendored temporal engine with an externally
    downloaded, checksum-pinned bundle.
    """

    job_id: str
    video_path: str
    model_path: str
    output_video_path: str
    container: str
    crf: int
    fps: float | None
    device: str
    tile_size: int
    halo: int
    precision: str
    safe_memory: bool
    keyframe_interval: int | None = None
    start_frame: int | None = None
    end_frame: int | None = None
    face_model_path: str | None = None
    face_fidelity: float = 0.7
    deflicker: bool = False
    # Kept in the request schema for compatibility; ignored by the new deflicker engine.
    deflicker_window: int = 3
    # Temporal-engine routing. "spandrel_image" is the frame-by-frame path;
    # any other kind names vendored engine code and carries its bundle.
    model_kind: str = "spandrel_image"
    bundle_dir: str | None = None
    temporal_window: int = 0
    temporal_overlap: int = 0
    # Target shortest-edge in pixels for resolution-based engines (SeedVR2
    # has no fixed scale factor). 0 lets the engine keep the input size.
    target_resolution: int = 0
    video_low_memory: bool = True
    video_codec: str = "av1"
    external_ffmpeg: str | None = None
    scratch_directory: str | None = None
    output_temporary_directory: str | None = None
    expected_output_dir_identity: dict[str, int] | None = None
    expected_scratch_dir_identity: dict[str, int] | None = None
    expected_source_file_identity: dict[str, int] | None = None
    # Frame-by-frame engines run at the checkpoint's native scale, then
    # downsample each restored frame when a smaller 2×/3× output is requested.
    output_scale: int | None = None
    allow_unverified_checkpoint: bool | None = None
    approved_checkpoint_sha256: str | None = None
    preview_enabled: bool = True
    preview_max_fps: float = 2.0
    preview_max_dimension: int = 1280
    # Optional frame interpolation (frame-by-frame engine): "off", "x2", "x4", "fps60"
    # or "fps120", run "after_upscale" or "before_upscale" with a catalog RIFE bundle.
    interpolation: str = "off"
    interpolation_order: str = "after_upscale"
    slow_motion: bool = False
    interpolation_model_id: str | None = None
    interpolation_bundle_dir: str | None = None
    # Optional speech audio cleanup via DeepFilterNet3.
    audio_denoise: bool = False
    audio_denoise_model_id: str | None = None
    audio_denoise_bundle_dir: str | None = None
    # A temporal job names its catalog model here; the host also gives every video job a
    # folder for its scratch files.
    video_model_id: str | None = None
    temporary_directory: str | None = None

    hdr_mode: str = "reject"
    neural_engine: bool = True
    automatic_device: bool = False
    stages: list[dict[str, object]] | None = None
    video_bit_depth: int = 8
    av1_film_grain: bool = False
    image_sequence: bool = False
    sequence_fps: float | None = None
    # Faster or Finest (engine feature speed_modes); None (Balanced) stays off the wire.
    speed_mode: str | None = None

    def to_json(self) -> str:
        data = asdict(self)
        if not data["automatic_device"]:
            del data["automatic_device"]
        if data["speed_mode"] is None:
            del data["speed_mode"]
        return json.dumps({"type": "video_job_request", "data": data})


@dataclass
class BenchmarkRequest:
    job_id: str
    model_path: str
    model_id: str
    model_name: str
    device: str
    workload: str = "v1"
    models: list[dict[str, str]] | None = None
    # v3's unscored model-speeds phase: leave it out, include Kandinsky, and the precision and
    # tile it times at. Left out of the message when not set.
    skip_model_speeds: bool | None = None
    include_kandinsky: bool | None = None
    precision: str | None = None
    tile: int | None = None
    # v4: the unscored architecture sweep after the score.
    estimate_all: bool | None = None
    gpu_only: bool | None = None

    def to_json(self) -> str:
        data = asdict(self)
        for key in (
            "models",
            "skip_model_speeds",
            "include_kandinsky",
            "precision",
            "tile",
            "estimate_all",
            "gpu_only",
        ):
            if data[key] is None:
                del data[key]
        return json.dumps({"type": "benchmark_request", "data": data})


@dataclass
class MediaProbeRequest:
    media_path: str
    max_dimension: int = 1600
    image_sequence: bool = False
    sequence_fps: float | None = None
    expected_source_file_identity: dict[str, int] | None = None
    fits_stretch: str = "auto"

    def to_json(self) -> str:
        data = asdict(self)
        if data["expected_source_file_identity"] is None:
            del data["expected_source_file_identity"]
        return json.dumps({"type": "media_probe_request", "data": data})


@dataclass
class WorkerReady:
    def to_json(self) -> str:
        return json.dumps({"type": "worker_ready", "data": {}})


@dataclass
class CapabilitiesInfo:
    system_ram_total: int
    system_ram_available: int
    devices: list[dict]
    system_memory_pressure_percent: float = 0.0
    system_memory_pressure_level: str = "unknown"
    system_compressed_memory: int = 0
    system_swap_total: int = 0
    system_swap_used: int = 0
    # Which programs can open and write the formats LocalSR's runtime omits.
    media: dict = field(default_factory=dict)
    # A GPU this edition cannot use and the download (or driver) that would use it.
    gpu_suggestion: dict | None = None
    gpu_fallback: dict | None = None
    npu_hint: dict | None = None
    npu_architectures: list[str] | None = None
    device_choice: dict | None = None

    def to_json(self) -> str:
        data = asdict(self)
        if data["gpu_fallback"] is None:
            del data["gpu_fallback"]
        if data["npu_architectures"] is None:
            del data["npu_architectures"]
        if data["device_choice"] is None:
            del data["device_choice"]
        return json.dumps({"type": "capabilities_info", "data": data})


@dataclass
class JobStarted:
    job_id: str

    def to_json(self) -> str:
        return json.dumps({"type": "job_started", "data": asdict(self)})


@dataclass
class StageStarted:
    job_id: str
    stage_index: int
    stage_count: int
    stage_kind: str
    model_id: str
    # The step's registry id and the problem a fix stage fixes ("" for none).
    step: str = ""
    fix: str = ""
    # The main model's stage: only its finished tiles can be kept by a stop; after it, the
    # whole result can, without the steps still to run.
    primary: bool = False

    def to_json(self) -> str:
        return json.dumps({"type": "stage_started", "data": asdict(self)})


@dataclass
class StageProgress:
    job_id: str
    stage_index: int
    stage_count: int
    stage_kind: str
    completed_units: int
    total_units: int
    percentage: float

    def to_json(self) -> str:
        return json.dumps({"type": "stage_progress", "data": asdict(self)})


@dataclass
class StageCompleted:
    job_id: str
    stage_index: int
    stage_count: int
    stage_kind: str
    step: str = ""
    fix: str = ""
    # One measured speed sample of a stage that ran to its end: seconds, units, unit
    # ("out_mp", "run" or "tile1024"), and, when known, backend, precision, tile, halo and cold
    # (the model was loaded for this stage). A stage that was cut short sends none, and an old
    # host never sees the field. A stage of three tiles or more leaves its first tile out of
    # both seconds and units (warm-up).
    timing: dict[str, Any] | None = None

    def to_json(self) -> str:
        data = asdict(self)
        if data["timing"] is None:
            del data["timing"]
        return json.dumps({"type": "stage_completed", "data": data})


@dataclass
class StageResult:
    """The picture a step before the main model finished with (engine feature stage_results).

    ``width`` and ``height`` are the step's own pixels, ``preview_*`` the JPEG's. A skipped
    step sends no picture and says why in ``note``.
    """

    job_id: str
    stage_index: int
    stage_count: int
    step: str
    fix: str = ""
    skipped: bool = False
    note: str = ""
    width: int = 0
    height: int = 0
    jpeg_base64: str = ""
    preview_width: int = 0
    preview_height: int = 0
    image_path: str = ""
    # Other pictures the step made to choose from (Remove objects' generative variations):
    # {"seed": n} and, when the job keeps step pictures, "image_path" (<stage_index>-v<n>.png or .jpg).
    # The step's own picture is the first variation; running the job again with a seed
    # reproduces that variation.
    variations: list[dict] = field(default_factory=list)

    def to_json(self) -> str:
        return json.dumps({"type": "stage_result", "data": asdict(self)})


@dataclass
class ProgressUpdate:
    job_id: str
    completed_tiles: int
    total_tiles: int
    percentage: float
    elapsed_seconds: float
    estimated_remaining_seconds: float
    active_tile_size: int
    device_free_memory: int = 0
    device_allocated_memory: int = 0
    system_ram_available: int = 0
    system_memory_pressure_percent: float = 0.0
    system_memory_pressure_level: str = "unknown"
    system_compressed_memory: int = 0
    system_swap_used: int = 0
    mps_tensor_allocated_memory: int = 0
    mps_driver_allocated_memory: int = 0
    mps_recommended_max_memory: int = 0
    unit: str = "tiles"
    # A short phase label for jobs whose units say little on their own (editing).
    detail: str = ""
    # Stable edit phase and its own counter, independent of the job's sampling steps.
    detail_phase: str = ""
    detail_completed: int = 0
    detail_total: int = 0

    def to_json(self) -> str:
        data = asdict(self)
        if not self.detail_phase:
            for key in ("detail_phase", "detail_completed", "detail_total"):
                del data[key]
        return json.dumps({"type": "progress", "data": data})


@dataclass
class PreviewReady:
    image_path: str
    width: int
    height: int
    jpeg_base64: str
    preview_width: int = 0
    preview_height: int = 0
    slot: str = ""
    generation: int = 0
    target_id: str = ""
    # Set when the request asked for a job's finished picture by its job_id.
    job_id: str = ""

    def to_json(self) -> str:
        return json.dumps({"type": "preview_ready", "data": asdict(self)})


@dataclass
class PreviewFailed:
    image_path: str
    error_message: str
    slot: str = ""
    generation: int = 0
    target_id: str = ""
    job_id: str = ""
    error_code: str = ""
    error_params: dict[str, Any] = field(default_factory=dict)

    def to_json(self) -> str:
        data = asdict(self)
        if not self.error_code:
            data.pop("error_code")
        if not self.error_params:
            data.pop("error_params")
        return json.dumps({"type": "preview_failed", "data": data})


@dataclass
class ResultPictureReady:
    """A photo job's finished picture exists in the engine and its preview can be asked for
    with a preview_request carrying this job_id. It has no pixels, and it does not mean the
    file is saved: only job_completed, sent after the file is complete and renamed into
    place, says that. It comes after the job's last tile and before its job_completed,
    job_failed or job_cancelled."""

    job_id: str
    width: int
    height: int
    timing_ns: int | None = field(default_factory=timing_now_ns)

    def to_json(self) -> str:
        data = asdict(self)
        if self.timing_ns is None:
            del data["timing_ns"]
        return json.dumps({"type": "result_picture_ready", "data": data})


@dataclass
class MediaInfo:
    media_path: str
    media_kind: str
    width: int
    height: int
    frame_count: int = 0
    fps: float = 0.0
    duration_seconds: float = 0.0
    jpeg_base64: str = ""

    hdr_format: str = ""
    audio_warning: str = ""
    has_audio: bool = True
    field_order: str = ""
    source_format: str | None = None
    bits: int | None = None
    fits: dict[str, bool] | None = None

    def to_json(self) -> str:
        data = asdict(self)
        for key in ("source_format", "bits", "fits"):
            if data[key] is None:
                del data[key]
        return json.dumps({"type": "media_info", "data": data})


@dataclass
class MediaProbeProgress:
    media_path: str
    stage: str

    def to_json(self) -> str:
        return json.dumps({"type": "media_probe_progress", "data": asdict(self)})


@dataclass
class MediaProbeFailed:
    media_path: str
    error_message: str
    # "external_ffmpeg_required" when a user-installed FFmpeg would open the file.
    reason: str = ""
    error_code: str = ""
    error_params: dict[str, Any] = field(default_factory=dict)

    def to_json(self) -> str:
        data = asdict(self)
        if not data["reason"]:
            del data["reason"]  # Keep the wire format unchanged for ordinary failures.
        if not self.error_code:
            data.pop("error_code")
        if not self.error_params:
            data.pop("error_params")
        return json.dumps({"type": "media_probe_failed", "data": data})


@dataclass
class TileUpdate:
    job_id: str
    phase: str
    completed_tiles: int
    total_tiles: int
    output_x: int
    output_y: int
    output_width: int
    output_height: int
    image_width: int
    image_height: int
    active_tile_size: int
    jpeg_base64: str = ""
    frame_index: int = -1
    stage_index: int = 0
    processing_stage: str = ""
    # A step that works on regions of its own (the windows of Dust & scratches, a face, a strip
    # of Low light): they differ in size and may overlap, so the viewer draws no regular grid
    # for them. Left out of the message when false.
    regions: bool = False
    timing_ns: int | None = None

    def to_json(self) -> str:
        data = asdict(self)
        if self.timing_ns is None:
            del data["timing_ns"]
        if not data["regions"]:
            del data["regions"]  # Keep the wire format unchanged for ordinary tiles.
        return json.dumps({"type": "tile_update", "data": data})


@dataclass
class BenchmarkTile(TileUpdate):
    device: str = ""
    scene_id: str = ""
    model_name: str = ""
    scale: int = 4

    def to_json(self) -> str:
        data = asdict(self)
        del data["regions"]  # A benchmark runs the plain tiled models only.
        del data["timing_ns"]
        return json.dumps({"type": "benchmark_tile", "data": data})


@dataclass
class LivePreviewFrame:
    job_id: str
    sequence: int
    preview_kind: str
    jpeg_base64: str
    output_x: int = 0
    output_y: int = 0
    output_width: int = 0
    output_height: int = 0
    image_width: int = 0
    image_height: int = 0
    frame_index: int = -1
    active_tile_size: int = 0
    stage_index: int = 0
    # See TileUpdate.regions. Left out of the message when false.
    regions: bool = False

    def to_json(self) -> str:
        data = asdict(self)
        if not data["regions"]:
            del data["regions"]
        return json.dumps({"type": "live_preview_frame", "data": data})


@dataclass
class LivePreviewWarning:
    job_id: str
    message: str

    def to_json(self) -> str:
        return json.dumps({"type": "live_preview_warning", "data": asdict(self)})


@dataclass
class LogMessage:
    level: str
    message: str

    def to_json(self) -> str:
        return json.dumps({"type": "log", "data": asdict(self)})


@dataclass
class WarningMessage:
    message: str

    def to_json(self) -> str:
        return json.dumps({"type": "warning", "data": asdict(self)})


@dataclass
class EngineStatus:
    """Which backend runs a job's model, e.g. a one-time Core ML preparation."""

    job_id: str
    message: str

    def to_json(self) -> str:
        return json.dumps({"type": "engine_status", "data": asdict(self)})


@dataclass
class ModelPrepareProgress:
    """Progress and readiness of background model preparation (post-download or prepare-on-select)."""

    model_id: str
    phase: str  # "preparing" | "ready" | "skipped" | "failed"
    progress: float = 0.0
    message: str = ""
    device: str = ""
    precision: str = ""
    neural_engine: bool = True
    install_prepare: bool = False

    def to_json(self) -> str:
        return json.dumps({"type": "model_prepare_progress", "data": asdict(self)})


@dataclass
class JobCompleted:
    job_id: str
    elapsed_seconds: float = 0.0
    inference_seconds: float = 0.0
    output_path: str = ""
    # What the user should know about a job that finished, such as a skipped fix.
    notes: str = ""
    # True when the notes only state facts (an edit's placement), so none is a skipped fix.
    notes_are_info: bool = False
    # A photo stopped with its finished part kept: the tiles done, as [x, y, width,
    # height] in the saved image's pixels, of how many.
    partial: bool = False
    finished_tiles: list[list[int]] = field(default_factory=list)
    total_tiles: int = 0
    output_sha256: str = ""
    timing_ns: int | None = None
    actual_devices: list[str] = field(default_factory=list)
    # The fill a Remove objects step with the ``auto`` method used ("classic", "gan",
    # "generative", or several joined by "+"), so the result names the method that ran.
    remove_method: str = ""

    def to_json(self) -> str:
        data = asdict(self)
        if not data["output_sha256"]:
            del data["output_sha256"]
        if self.timing_ns is None:
            del data["timing_ns"]
        if not self.actual_devices:
            del data["actual_devices"]
        if not self.remove_method:
            del data["remove_method"]
        return json.dumps({"type": "job_completed", "data": data})


@dataclass
class JobCancelled:
    job_id: str

    def to_json(self) -> str:
        return json.dumps({"type": "job_cancelled", "data": asdict(self)})


@dataclass
class JobFailed:
    job_id: str
    error_message: str
    # The GPU device was lost: the worker exits after this message and the app must
    # not hand it another job.
    restart_required: bool = False
    # The job failed for lack of disk space: the app stops the rest of the queue.
    disk_full: bool = False
    edit_plan_changed: bool = False
    error_code: str = ""
    error_params: dict[str, Any] = field(default_factory=dict)

    def to_json(self) -> str:
        data = asdict(self)
        if not self.edit_plan_changed:
            data.pop("edit_plan_changed")
        if not self.error_code:
            data.pop("error_code")
        if not self.error_params:
            data.pop("error_params")
        return json.dumps({"type": "job_failed", "data": data})


@dataclass
class BenchmarkPreview:
    job_id: str
    render: dict

    def to_json(self) -> str:
        return json.dumps({"type": "benchmark_preview", "data": asdict(self)})


@dataclass
class BenchmarkStarted:
    job_id: str
    workload_version: str
    warmup_count: int
    measured_frame_count: int

    def to_json(self) -> str:
        return json.dumps({"type": "benchmark_started", "data": asdict(self)})


@dataclass
class BenchmarkStageStarted:
    job_id: str
    device: str
    stage: str
    stage_index: int
    stage_count: int
    percentage: float

    def to_json(self) -> str:
        return json.dumps({"type": "benchmark_stage_started", "data": asdict(self)})


@dataclass
class BenchmarkStageProgress:
    job_id: str
    device: str
    stage: str
    stage_index: int
    stage_count: int
    completed_units: int
    total_units: int
    percentage: float

    def to_json(self) -> str:
        return json.dumps({"type": "benchmark_stage_progress", "data": asdict(self)})


@dataclass
class BenchmarkStageCompleted:
    job_id: str
    device: str
    stage: str
    stage_index: int
    stage_count: int
    percentage: float

    def to_json(self) -> str:
        return json.dumps({"type": "benchmark_stage_completed", "data": asdict(self)})


@dataclass
class BenchmarkProgress:
    job_id: str
    completed_frames: int
    total_frames: int
    percentage: float
    # Optional human-readable phase label ("mps:s2-gallery", "cpu:warmup").
    # Absent in v1 progress; the host may surface it or ignore it.
    stage: str = ""

    def to_json(self) -> str:
        return json.dumps({"type": "benchmark_progress", "data": asdict(self)})


@dataclass
class BenchmarkModelSpeed:
    job_id: str
    measurement: dict[str, object]

    def to_json(self) -> str:
        return json.dumps({"type": "benchmark_model_speed", "data": asdict(self)}, allow_nan=False)


@dataclass
class BenchmarkCompleted:
    job_id: str
    result: dict[str, object]

    def to_json(self) -> str:
        # A malformed terminal event leaves a native host waiting forever.
        # Reject non-finite results here so the worker emits benchmark_failed.
        return json.dumps({"type": "benchmark_completed", "data": asdict(self)}, allow_nan=False)


@dataclass
class BenchmarkFailed:
    job_id: str
    error_message: str
    # The GPU device was lost: the worker exits after this message and the app must
    # not hand it another job.
    restart_required: bool = False
    error_code: str = ""
    error_params: dict[str, Any] = field(default_factory=dict)

    def to_json(self) -> str:
        data = asdict(self)
        if not self.error_code:
            data.pop("error_code")
        if not self.error_params:
            data.pop("error_params")
        return json.dumps({"type": "benchmark_failed", "data": data})


@dataclass
class BenchmarkCancelled:
    job_id: str

    def to_json(self) -> str:
        return json.dumps({"type": "benchmark_cancelled", "data": asdict(self)})


@dataclass
class VideoMemoryStatus:
    job_id: str
    device: str
    stage: str
    low_memory: bool = True
    clip_frames: int = 5
    vae_tile_size: int = 128
    blocks_to_swap: int = 0
    offload_tensors: bool = False
    output_width: int = 0
    output_height: int = 0
    gpu_sample_available: bool = False
    shared_memory: bool = False
    device_total_memory: int = 0
    device_free_memory: int = 0
    device_allocated_memory: int = 0
    device_reserved_memory: int = 0
    device_peak_memory: int = 0
    system_ram_available: int = 0
    process_ram: int = 0
    elapsed_seconds: float = 0.0
    oom: bool = False

    def to_json(self) -> str:
        return json.dumps({"type": "video_memory", "data": asdict(self)})


@dataclass
class VideoStageProgress:
    job_id: str
    stage: str
    completed: int = 0
    total: int = 0
    frame_index: int = 0
    total_frames: int = 0
    elapsed_seconds: float = 0.0
    frames_processed: int = 0
    estimated_remaining_seconds: float = 0.0

    def to_json(self) -> str:
        return json.dumps({"type": "video_stage_progress", "data": asdict(self)})


@dataclass
class VideoFrameStarted:
    job_id: str
    frame_index: int
    total_frames: int

    def to_json(self) -> str:
        return json.dumps({"type": "video_frame_started", "data": asdict(self)})


@dataclass
class VideoFrameCompleted:
    job_id: str
    frame_index: int
    total_frames: int
    frames_processed: int
    elapsed_seconds: float
    estimated_remaining_seconds: float
    jpeg_base64: str = ""

    def to_json(self) -> str:
        return json.dumps({"type": "video_frame_completed", "data": asdict(self)})


@dataclass
class VideoTileProgress:
    job_id: str
    frame_index: int
    total_frames: int
    completed_tiles: int
    total_tiles: int
    elapsed_seconds: float
    estimated_remaining_seconds: float | None
    active_tile_size: int

    def to_json(self) -> str:
        return json.dumps({"type": "video_tile_progress", "data": asdict(self)})


@dataclass
class VideoJobCompleted:
    job_id: str
    output_path: str
    frames_processed: int
    elapsed_seconds: float = 0.0
    inference_seconds: float = 0.0
    # What the user should know about a video that finished, such as a route that was given up.
    notes: str = ""
    partial: bool = False
    kept_seconds: float = 0.0
    kept_frames: int = 0
    output_duration_seconds: float = 0.0
    actual_devices: list[str] = field(default_factory=list)

    def to_json(self) -> str:
        data = asdict(self)
        if not self.actual_devices:
            del data["actual_devices"]
        return json.dumps({"type": "video_job_completed", "data": data})


@dataclass
class ModelSpeedsRequest:
    """Asks for the speeds this computer has measured under one request (engine feature
    model_speeds): the three values the next job would carry."""

    request_id: int
    device: str
    precision: str
    neural_engine: bool

    def to_json(self) -> str:
        return json.dumps({"type": "model_speeds_request", "data": asdict(self)})


@dataclass
class EditMemoryPreview:
    request_id: str
    device: str
    results: list[dict]
    busy: bool = False

    def to_json(self) -> str:
        return json.dumps({"type": "edit_memory_preview", "data": asdict(self)})


@dataclass
class ModelSpeeds:
    """The speed table's entries for one request, one per catalog model: `unit` is
    "megapixel" or "run"; `seconds` is per unit; `updated` is a Unix time."""

    request_id: int
    speeds: list[dict[str, object]]

    def to_json(self) -> str:
        return json.dumps({"type": "model_speeds", "data": asdict(self)})


@dataclass
class PhotoPlanRequest:
    """Asks the worker's photo bundle planners for a weight-free memory admission preview
    (engine feature photo_plan_preview)."""

    request_id: int
    device: str
    precision: str
    output_width: int | None = None
    output_height: int | None = None

    def to_json(self) -> str:
        payload = asdict(self)
        if payload["output_width"] is None:
            del payload["output_width"]
        if payload["output_height"] is None:
            del payload["output_height"]
        return json.dumps({"type": "photo_plan_request", "data": payload})


@dataclass
class PhotoPlan:
    """Weight-free photo bundle admission preview for one device and live memory reading."""

    request_id: int
    device: str
    busy: bool
    models: list[dict[str, object]]

    def to_json(self) -> str:
        return json.dumps({"type": "photo_plan", "data": asdict(self)})


@dataclass
class SpeedProbeItem:
    """The timing of one installed model (engine feature speed_probe_v1).

    ``unit`` is what ``seconds`` counts: "out_mp" (one output megapixel), "run" (one fixed-size
    pass) or "tile1024" (one 1024 px output tile). ``status`` is "ok", "missing" (not installed;
    nothing is downloaded), "route_rejected" (this device must not run it) or "failed"; only
    "ok" carries numbers, and ``reason`` says in plain words why not.
    """

    job_id: str
    model_id: str
    device: str
    backend: str
    precision: str
    tile: int
    halo: int
    unit: str
    seconds: float | None
    samples: int
    cv_percent: float | None
    load_seconds: float | None
    status: str
    reason: str = ""
    neural_engine: bool = False

    def to_json(self) -> str:
        return json.dumps({"type": "speed_probe_item", "data": asdict(self)}, allow_nan=False)


@dataclass
class SpeedProbeDone:
    """The end of a speed probe: ``items`` were sent. A cancel keeps them (``cancelled``); a
    failure of the whole request is in ``error_message``."""

    job_id: str
    items: int
    cancelled: bool = False
    error_message: str = ""
    restart_required: bool = False

    def to_json(self) -> str:
        data = asdict(self)
        if not data["error_message"]:
            del data["error_message"]
        if not data["restart_required"]:
            del data["restart_required"]
        return json.dumps({"type": "speed_probe_done", "data": data})


@dataclass
class ScanCheckInfo:
    """The scan check of one video (engine feature video_inverse_telecine): what FFmpeg's
    idet saw in its first frames. ``scan`` is film, interlaced, progressive or unknown;
    ``reason`` says why a check could not run."""

    request_id: int
    media_path: str
    scan: str
    field_order: str = ""
    frames: int = 0
    combed: int = 0
    progressive: int = 0
    residual: float = 0.0
    duplicates: bool = False
    reason: str = ""

    def to_json(self) -> str:
        return json.dumps({"type": "scan_check", "data": asdict(self)})


@dataclass
class DustFindRequest:
    """Asks the engine to look for dust, hairs and scratches in one photo (engine feature
    dust_find). The engine writes the marks it found as a packed mask to `output_path`
    (core/dust_detect.py: "LSRD", width and height as 32-bit little-endian numbers, then the
    mask's bits, row by row, most significant bit first) and answers with `dust_found`."""

    request_id: int
    image_path: str
    output_path: str
    sensitivity: float

    def to_json(self) -> str:
        return json.dumps({"type": "dust_find_request", "data": asdict(self)})


@dataclass
class DustFound:
    """The answer to a `dust_find_request`: how many marks, the picture's size (the mask's),
    the marks' boxes ([left, top, right, bottom, kind, area]; at most 5000, top to bottom), how
    long the search took, how many marks there are per megapixel and whether that is a lot (stars,
    glints, sand and text are marked like dust: the window should show the marks before the
    step fills them)."""

    request_id: int
    count: int
    width: int
    height: int
    marks: list[list[object]]
    seconds: float
    marks_per_megapixel: float = 0.0
    many: bool = False

    def to_json(self) -> str:
        return json.dumps({"type": "dust_found", "data": asdict(self)})


@dataclass
class DustFindFailed:
    request_id: int
    error_message: str

    def to_json(self) -> str:
        return json.dumps({"type": "dust_find_failed", "data": asdict(self)})


@dataclass
class TextDetectRequest:
    """Asks the engine to find the lines of text in one photo (engine feature text_detect)."""

    request_id: int
    image_path: str
    sensitivity: float

    def to_json(self) -> str:
        return json.dumps({"type": "text_detect_request", "data": asdict(self)})


@dataclass
class TextDetected:
    """The answer to a `text_detect_request`: photo size and line corners, top to bottom."""

    request_id: int
    width: int
    height: int
    lines: list[list[float]]

    def to_json(self) -> str:
        return json.dumps({"type": "text_detected", "data": asdict(self)})


@dataclass
class TextDetectFailed:
    request_id: int
    error_message: str

    def to_json(self) -> str:
        return json.dumps({"type": "text_detect_failed", "data": asdict(self)})


@dataclass
class FindStampsRequest:
    """Asks the engine to find date stamps and text lines on one photo (Contract C13,
    engine feature remove_find)."""

    request_id: int
    image_path: str
    kinds: list[str]
    sensitivity: float = 0.5
    media_id: str | None = None

    def to_json(self) -> str:
        data = asdict(self)
        if data["media_id"] is None:
            del data["media_id"]
        return json.dumps({"type": "find_stamps_request", "data": data})


@dataclass
class StampsFound:
    """The answer to a `find_stamps_request`: photo size and classified regions
    (`{kind: "date" | "text", corners: [x0, y0, ..., x3, y3]}`), top to bottom."""

    request_id: int
    width: int
    height: int
    regions: list[dict[str, object]]

    def to_json(self) -> str:
        return json.dumps({"type": "stamps_found", "data": asdict(self)})


@dataclass
class FindStampsFailed:
    request_id: int
    error_message: str

    def to_json(self) -> str:
        return json.dumps({"type": "find_stamps_failed", "data": asdict(self)})


@dataclass
class SequenceProxyRequest:
    """Asks the engine to build a low-res playback proxy for an image sequence (Contract C16,
    engine feature sequence_proxy). The ready message may report a WebM sibling of output_path.
    """

    request_id: int
    media_path: str
    output_path: str
    sequence_fps: float | None = None
    max_dimension: int = 960
    external_ffmpeg: str | None = None
    media_id: str | None = None

    def to_json(self) -> str:
        data = asdict(self)
        for key in ("sequence_fps", "external_ffmpeg", "media_id"):
            if data[key] is None:
                del data[key]
        return json.dumps({"type": "sequence_proxy_request", "data": data})


@dataclass
class SequenceProxyProgress:
    """Progress while building an image sequence playback proxy."""

    request_id: int
    media_path: str
    completed_frames: int
    total_frames: int
    progress: float

    def to_json(self) -> str:
        return json.dumps({"type": "sequence_proxy_progress", "data": asdict(self)})


@dataclass
class SequenceProxyReady:
    """Completed image sequence playback proxy in the cache folder."""

    request_id: int
    media_path: str
    output_path: str
    width: int
    height: int
    frame_count: int
    fps: float
    duration_seconds: float

    def to_json(self) -> str:
        return json.dumps({"type": "sequence_proxy_ready", "data": asdict(self)})


@dataclass
class SequenceProxyFailed:
    request_id: int
    media_path: str
    error_message: str
    cancelled: bool = False

    def to_json(self) -> str:
        return json.dumps({"type": "sequence_proxy_failed", "data": asdict(self)})


@dataclass
class RegionRequest:
    image_path: str
    slot: str
    generation: int
    target_id: str
    request_id: int
    x: int
    y: int
    width: int
    height: int
    target_width: int
    target_height: int
    fits_stretch: str = "auto"

    def to_json(self) -> str:
        data = asdict(self)
        if data["fits_stretch"] == "auto":
            del data["fits_stretch"]
        return json.dumps({"type": "region_request", "data": data})


@dataclass
class RegionReady:
    image_path: str
    slot: str
    generation: int
    target_id: str
    request_id: int
    png_base64: str

    def to_json(self) -> str:
        return json.dumps({"type": "region_ready", "data": asdict(self)})


@dataclass
class RegionFailed:
    image_path: str
    slot: str
    generation: int
    target_id: str
    request_id: int
    error_message: str

    def to_json(self) -> str:
        return json.dumps({"type": "region_failed", "data": asdict(self)})


@dataclass
class PatchRequest:
    """A square of one photo run through a plan (engine feature patch_preview)."""

    patch_id: str
    slot: str
    image_path: str
    region: dict[str, int]
    stages: list[dict[str, object]]
    device: str
    precision: str
    tile_size: int
    halo: int
    safe_memory: bool
    # -1 for a photo; a video's frame number otherwise.
    frame_index: int = -1
    padding: int = 32
    output_scale: int | None = None
    neural_engine: bool = True
    # Whether the engine may run Reflections' tiles for this request. The host sets it from
    # the preview setting (not under Automatic, unless the person clicked Update preview); a
    # request that would need a tile the engine no longer holds is then answered stale.
    may_run_tiles: bool = True
    # Whether the engine may run slow or untimed Remove objects fills for this request.
    may_run_remove: bool = True
    output_bit_depth: int = 8
    expected_source_file_identity: dict[str, int] | None = None
    fits_stretch: str = "auto"

    def to_json(self) -> str:
        data = asdict(self)
        if data["expected_source_file_identity"] is None:
            del data["expected_source_file_identity"]
        return json.dumps({"type": "patch_request", "data": data})


@dataclass
class PatchStarted:
    patch_id: str

    def to_json(self) -> str:
        return json.dumps({"type": "patch_started", "data": asdict(self)})


@dataclass
class PatchStage:
    patch_id: str
    stage_index: int
    stage_count: int
    # "running", "done" or "skipped"
    state: str
    png_base64: str = ""
    width: int = 0
    height: int = 0
    elapsed_seconds: float = 0.0
    cached: bool = False
    note: str = ""
    done: int = 0
    total: int = 0

    def to_json(self) -> str:
        return json.dumps({"type": "patch_stage", "data": asdict(self)})


@dataclass
class PatchCompleted:
    patch_id: str
    elapsed_seconds: float
    # The run stopped before a step that needs Reflections' tiles, which the engine no longer
    # holds (its idle release, or a job, dropped them), and the request did not allow it to
    # run them: the host shows Update preview. The steps before it were answered.
    stale: bool = False
    region: dict[str, int] | None = None

    def to_json(self) -> str:
        data = asdict(self)
        if data["region"] is None:
            del data["region"]
        return json.dumps({"type": "patch_completed", "data": data})


@dataclass
class PatchFailed:
    patch_id: str
    error_message: str
    error_code: str = ""
    error_params: dict[str, Any] = field(default_factory=dict)

    def to_json(self) -> str:
        data = asdict(self)
        if not self.error_code:
            data.pop("error_code")
        if not self.error_params:
            data.pop("error_params")
        return json.dumps({"type": "patch_failed", "data": data})


@dataclass
class PatchCancelled:
    patch_id: str

    def to_json(self) -> str:
        return json.dumps({"type": "patch_cancelled", "data": asdict(self)})


@dataclass
class DiagnoseRequest:
    """Check one photo for clear JPEG damage and noise (engine feature diagnosis). The host
    names the request (`request_id`) and counts its requests (`generation`), so it can drop an
    answer that a newer request made out of date."""

    request_id: str
    generation: int
    media_path: str
    # -1 for a photo; a video's frame number in a later stage.
    frame_index: int = -1
    # The catalog's check model and its file; both None for the rules, which load no file.
    model_id: str | None = None
    model_path: str | None = None
    max_crops: int = 9
    threads: int = 2
    # A job runs on the GPU: the check runs at low priority beside it.
    low_priority: bool = False

    def to_json(self) -> str:
        return json.dumps({"type": "diagnose_request", "data": asdict(self)})


@dataclass
class Diagnosis:
    """What the check found. `file_identity` is the file as it was opened (size, modification
    time in nanoseconds, inode, device); `defects` holds one entry per defect looked for, and a
    missing key means it was not looked for."""

    request_id: str
    generation: int
    media_path: str
    file_identity: dict[str, int]
    schema: int
    preprocessing: str
    # Empty for the rules, which use no model.
    model_id: str
    calibration: str
    defects: dict[str, object]
    regions: list[dict[str, object]]
    elapsed_seconds: float

    def to_json(self) -> str:
        return json.dumps({"type": "diagnosis", "data": asdict(self)})


@dataclass
class DiagnosisFailed:
    """The photo was not checked: `reason` is a short code (`unsupported` for a picture the
    check does not read, such as HDR), `error_message` one sentence for the window."""

    request_id: str
    generation: int
    media_path: str
    reason: str
    error_message: str

    def to_json(self) -> str:
        return json.dumps({"type": "diagnosis_failed", "data": asdict(self)})


@dataclass
class DiagnosisCancelled:
    """A newer request replaced this one before it ran, or the engine is shutting down."""

    request_id: str
    generation: int

    def to_json(self) -> str:
        return json.dumps({"type": "diagnosis_cancelled", "data": asdict(self)})


@dataclass
class PlanPreviewInfo:
    """Weight-free candidate admission and preset preview using current memory readings."""

    request_id: int
    device_id: str
    candidates: list[dict[str, object]]
    recommended_quick_id: str | None = None
    recommended_best_id: str | None = None

    def to_json(self) -> str:
        return json.dumps({"type": "plan_preview_info", "data": asdict(self)})
