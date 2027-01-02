# ruff: noqa
# Vulture allowlist for `vulture src scripts packaging ci/vulture_whitelist.py`.
# Every name here is used in a way static analysis cannot see. Add a name only
# after confirming that; delete code instead when it is genuinely unused.

# Serialized dataclass fields: protocol messages, benchmark reports and
# catalog entries are emitted through dataclasses.asdict() or the catalog export.
VIDEO  # ModelPurpose enum member used by catalog data and the desktop
allow_unverified_checkpoint
approved_checkpoint_sha256
client_name
client_version
completed_frames
completed_tiles
cpu_score
cv_percent
detail_completed  # ProgressUpdate field serialized by asdict() and read by the desktop frontend
detail_total  # ProgressUpdate field serialized by asdict() and read by the desktop frontend
end_to_end_fps
engine_kind
engine_version
# Kandinsky VSR's tiny-model parity and window-blend tests use these public helpers.
from_models
from_torch_transformer
from_vosr
run_window
blend_windows
estimated_remaining_seconds
expected_output_dir_identity  # Serialized dataclass field read from request dicts by the worker
expected_scratch_dir_identity  # Serialized dataclass field read from request dicts by the worker
expected_source_file_identity  # Serialized dataclass field read from request dicts by the worker
gpu_suggestion
holder  # ComponentLicense field of a photo bundle, read by the desktop catalog export
image_path
input_height
input_width
interpolation_bundle_dir
interpolation_model_id
keyframe_interval
lightning_lora_path  # EditJobRequest field, read by run_edit_job from the request dict
edit_text_encoder  # EditJobRequest fields, read by plan_or_suggest_alternative from the request dict
edit_vae
edit_allow_any_size
edit_allow_over_minimum
measured_frame_count
media_kind
median_inference_ms
min_unified_memory_gb
min_vram_gb
minimum_protocol_version
model_formats
mps_driver_allocated_memory
mps_recommended_max_memory
mps_tensor_allocated_memory
npu_hint
npu_architectures
device_choice
oom
output_sha256  # JobCompleted field serialized by asdict() and recorded by the Rust host
notes_are_info  # JobCompleted field serialized by asdict(); the host reads it to tell facts from skipped fixes
skip_model_speeds  # BenchmarkRequest field the host sends; the worker reads it from the JSON
output_temporary_directory
p05_ms
p95_inference_ms
pair_with
peak_device_memory_bytes
preview_enabled
preview_max_dimension
preview_max_fps
# Result preview fields serialized by asdict() and consumed by the Rust host.
preview_width
preview_height
process_ram
processed_megapixels_per_second
processing_stage
restart_required
disk_full
scratch_directory
shared_memory
source_url
supported_protocol_version
system_compressed_memory
system_memory_pressure_level
system_memory_pressure_percent
system_ram_available
system_ram_total
system_swap_total
system_swap_used
target_resolution
temporal_window
thermal_state
video_engines
video_low_memory
video_model_id
vram_estimate_mb
warmup_count
workload_version

# Worker protocol request contracts exercised by tests and external hosts.
HandshakeRequest
BenchmarkRequest
MediaProbeRequest
RegionRequest
IMAGE_JOB_FIELDS
VIDEO_JOB_FIELDS
EDIT_JOB_FIELDS
validate_edit_job
request_id
target_width
target_height
png_base64

# Framework callbacks and third-party object attributes.
__getattr__  # PEP 562 lazy module exports (image_models/kandinsky_i2i/__init__.py)
_.__torch_dispatch__  # PyTorch calls the profiling mode from its dispatcher
_.MAX_IMAGE_PIXELS  # Pillow reads this only in the isolated export-preview child
_.do_GET  # http.server handler
_.log_message  # http.server handler
exc_type  # __exit__ protocol
exc_val  # __exit__ protocol
exc_tb  # __exit__ protocol
_.bit_rate  # PyAV stream
_.max_b_frames  # PyAV codec context
_.thread_type  # PyAV codec context
_.execution_mode  # onnxruntime.SessionOptions
_.enable_mem_pattern  # onnxruntime.SessionOptions
_.enable_cpu_mem_arena  # onnxruntime.SessionOptions
_.intra_op_num_threads  # onnxruntime.SessionOptions
_.graph_optimization_level  # onnxruntime.SessionOptions
_.enable_profiling  # onnxruntime.SessionOptions
_.profile_file_prefix  # onnxruntime.SessionOptions
_.text_rope_embeddings  # Diffusers Kandinsky5Transformer3DModel RoPE buffer
_.uid  # tarfile.TarInfo
_.gid  # tarfile.TarInfo
_.gname  # tarfile.TarInfo
_.mtime  # tarfile.TarInfo
_.uname  # tarfile.TarInfo
_._model  # spandrel descriptor internals
_._load_pth  # spandrel.ModelLoader._load_pth override in core/model_adapter.py

# PyInstaller hooks and spec-file imports.
hiddenimports
datas
metadata_names
collect_runtime  # packaging/tauri_worker.spec
filter_binaries  # packaging/tauri_worker.spec
keep_windows_binaries  # packaging/tauri_worker.spec (Windows Intel XPU)
llvm_openmp  # packaging/tauri_worker.spec (Windows ROCm engine)
replace_microsoft_openmp  # packaging/tauri_worker.spec (Windows ROCm engine)

# Public helpers kept by decision and exercised by tests.
IMAGE_PIPELINE_STAGE_KINDS  # core/steps.py: tested in test_steps_registry.py
_.size_megabytes
_.file_size_bytes
_.total_size_bytes

# Threading server knobs read by the stdlib, never by our own code.
daemon_threads  # socketserver.ThreadingMixIn, packaging/hosting/stats
_.daemon_threads  # set on a ThreadingHTTPServer instance

# Dataclass field serialized through asdict(); removing it breaks the protocol.
_.media  # protocol/messages.py CapabilitiesInfo
EditJobRequest  # protocol/messages.py: the edit request shape, built by the desktop app
runtime_path  # EditJobRequest
accepted_terms  # EditJobRequest
custom_files  # EditJobRequest


# ctypes structure field written for Windows to read (core/gpu_guard.py job object).
LimitFlags  # JOBOBJECT_BASIC_LIMIT_INFORMATION
_fields_  # ctypes Structure layout (scripts/verify_appimage_gstreamer.py GList)
next_in  # z_stream fields zlib reads (core/png_writer.py)
next_out  # z_stream

ImageBatchRequest  # protocol/messages.py: additive batch envelope built by the Rust host

# Catalog field exported to the desktop catalog with asdict() and read by the host and the front end.
time_factor

# ONNX Runtime session options, read by onnxruntime itself (core/audio_denoise.py).
log_severity_level
inter_op_num_threads

# Protocol field set by the Rust host for the audio cleanup model (protocol/messages.py).
audio_denoise_model_id

# Fields of a kept photo's job_completed, read by the host from the JSON (protocol/messages.py).
finished_tiles
total_tiles

# Step pictures (engine feature stage_results): the request field the Rust host sets and
# stage_result's skipped flag it reads (protocol/messages.py).
stage_picture_max_dimension
stage_results_directory
skipped

# Target size (engine feature image_target_size): the pixel density the Rust host sends with
# target_size on a photo job request (protocol/messages.py).
output_ppi

# Vendored mlx_flashvsr symbols kept unmodified for parity with the upstream port.
compatibility_mode
return_KV
_cross_kv_initialized
clear_cross_kv
timesteps
last_lq_cur_idx
DecoderResult

# Public dataclass/engine attributes on FlashVSREngine and FlashVSRTilePlan (inspected by tests).
padded_width
padded_height
tile_width
tile_height
max_tile_area

# localsr-benchmark-v3 result fields (serialized with asdict())
status_note
recommended_device
recommended_device_name
recommended_device_seconds_per_input_mp
recommended_cpu_threads
cpu_threads
cpu_avx2
framerate  # PyAV codec_context.framerate: set to 0/1 so Matroska writes no DefaultDuration

# Preview patch (engine feature patch_preview): the request message the Rust host sends,
# parsed through the schema by request_validation.validate_patch_request.
PatchRequest

# Diffusers' AutoencoderKL reads these when its tiling is on (Kandinsky ImageSR's VAE fallback).
tile_sample_min_size
tile_latent_min_size
_.compress_type  # zipfile reads ZipInfo.compress_type when it writes the entry

# Model library times (engine feature model_speeds): the request message the Rust host sends,
# parsed through the schema by request_validation.validate_model_speeds_request.
ModelSpeedsRequest
# Photo bundle memory preview (engine feature photo_plan_preview): sent by the Rust host.
PhotoPlanRequest

# Catalog weight measured against Real-ESRGAN x4 (task M0): exported with the catalog by
# asdict and read by the model library's time estimate.
relative_time

# tile_statistics.TileStatistics swaps a model's nn.GroupNorm layers to its shared-statistics
# subclass in place by assigning the instance's class.
__class__

# Dust and scratch search (engine feature dust_find): the request message the Rust host sends,
# parsed through the schema by request_validation.validate_dust_find_request; and the reader of
# the packed mask the engine writes (the host reads it in Rust, the tests read it here).
DustFindRequest
read_found
# Faces (core/faces): fields the video tracker keeps for its callers and the tests, the detector
# box's score, and the unreleased face model's catalog slot (released by moving it into the catalog).
confidence
age
last_transform
detector_calls
faces_restored
# Suggestions' photo check (protocol/messages.py): the request the Rust host builds, and the
# fields of the answer the host reads from the JSON.
DiagnoseRequest
max_crops
low_priority
preprocessing
defects
regions
# Text line search (engine feature text_detect): the request message the Rust host sends,
# parsed through the schema by request_validation.validate_text_detect_request.
TextDetectRequest
# The defect keys of a photo and a video check answer; the diagnosis tests compare against them.
PHOTO_DEFECT_KEYS
VIDEO_DEFECT_KEYS
# HardwareTier values are looked up by their string in presets.rank_models_for_preset.
IGPU_LARGE
# Called by the system codec tests (the one-track form of _master_audios).
_master_audio
# The Python side's record of the desktop's EDIT_MASK_SOFTER_RATIO (lib/maskPaint.ts), which
# decides when Edit shows the softer-mask note; the engine itself does not use it.
MASK_SOFTER_RATIO
# The leaderboard service (packaging/hosting/leaderboard): names socketserver and http.server
# read or call themselves. handle_error is overridden so no traceback or peer address reaches
# the journal; server_version and sys_version make the Server header just the service name.
handle_error
request_queue_size
server_name
server_port
server_version
sys_version
close_connection
do_HEAD
do_POST
do_PUT
do_PATCH
do_DELETE

# Kandinsky's streamed blocks (image_models/kandinsky_sr/lowmem.py): bytes copied to the device,
# which test_kandinsky_lowmem.py compares with two passes over the blocks.
copied_bytes

# RAW denoise (docs/design/raw-denoise.md): the packed-Bayer form of a mosaic, inverse of the
# unpack_bayer the step uses, and the number of windows a photo takes; both asserted by the tests.
packed_bayer
window_count

# Backwards-compatible 5-tuple preview probe helper kept for callers and tests/test_probe_preview.py.
load_preview_probe

# Stamp/text search (C13, engine feature remove_find) and sequence playback proxy (C16,
# engine feature sequence_proxy): protocol request messages built by the host and serialized
# through dataclasses.asdict().
FindStampsRequest
SequenceProxyRequest
media_id

# Invoked from src/localsr/video_models/seedvr2/vendor/core/generation_phases.py (excluded by vulture).
convert_runner_dit_to_mlx
# Invoked by the vendored SeedVR2 DiT compatibility wrapper.
configure_fp16_linear_gemm
fp32_gemm_accumulation
# Read by the vendored SeedVR2 VAE tile methods (excluded by vulture).
_localsr_mlx_vae_tile
_vae_direct_fp16
_vae_fp16_autocast
_localsr_stream_decode
encode_tile_size
encode_tile_overlap
decode_tile_overlap
use_sample
# Invoked from the vendored SeedVR2 loader and generation context.
is_int8_convrot_state
prepare_int8_convrot
use_fp16_vae
# PyTorch's nn.Module repr hook.
extra_repr
# On-demand MLX component runtime inspection helper (localsr.core.mlx_runtime, FIX-PLAN P6).
describe_mlx_runtime

# Weight-free Low light planner and bundle missing-byte helper shared with tests and parity checks.
LowLightPlan
admitted
execution_device
plan_lowlight
bundle_missing_bytes

# HardwareTier enum member kept aligned with desktop hardwarePreset.ts (SPEC §7/§9), and
# PlanPreviewInfo fields serialized via dataclasses.asdict() in protocol/messages.py.
IGPU_SMALL
recommended_quick_id
recommended_best_id

# Post-download / prepare-on-select progress field serialized via asdict (protocol/messages.py).
install_prepare

# Benchmark v4: fields serialized via asdict (the device row's slot, the run request's sweep
# switch); the precision-state helper the v4 tests use to prove the score restores it; the
# spec digest tests/test_benchmark_v4_frozen.py pins.
device_slot
estimate_all
pinned_precision_state
spec_digest

# Called by packaging/tauri_worker.spec (not parsed by vulture) and tested in test_media_licensing_tools.py.
flatten_dist_info_license_entries

# Called from .github/workflows/{windows-installers,linux-appimages}.yml inline Python and tested in test_tauri_release_tools.py.
older_releases_for

# Public B-tier release target helpers in scripts/release_targets.py (tested in test_tauri_release_tools.py).
required_targets
optional_targets
optional_feed_targets

# PyAV av.Packet write-only Cython flag set before muxing raw Matroska video packets (video_io.py).
is_keyframe

# Hardware codec header metadata table in packaging/ffmpeg/build_lgpl_media.py (tested in test_hw_video.py).
HW_CODEC_SOURCES

# Public device crash-skip helpers in gpu_guard.py / hardware.py (tested in test_device_crash_skip.py).
record_device_crash
resolve_device_for_family

# Public single-platform signed feed merge helper in scripts/beta_update_signing.py (tested in test_tauri_release_tools.py).
merge_platform

# Generative Expand (Labs): the seam check helper for the real-model run, and two protocol fields
# the engine reads by key (data.get / data[...]) from the request model.
seam_metric
composite_tag
expand_lora_path
expand_upscale_model_path

# Called by packaging/tauri_worker.spec (not parsed by vulture) and tested in test_build_nvshmem.py.
replaced_distribution
is_replaced_metadata
licence_datas
rewrite_binaries

# torch_import's loader wrapper hands a module its own loader back; the import system reads it.
__loader__

# Dormant <48 px small-face routing counters on FaceReport and VideoFaceRestorer (tested in
# test_faces_geometry.py and test_faces_tracking.py; read by the small-face blind-test harness).
small_restored
small_faces_restored

# Cross-module SeedVR2 MLX VAE abort flag read by excluded vendor attn_video_vae.py,
# and Windows DACL SDDL constants imported by tests/test_tauri_build_script.py.
_._localsr_mlx_vae_aborted
READONLY_DACL
NOREAD_DACL
NOQUERY_DACL
FULL_DACL
