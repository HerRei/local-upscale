use std::collections::BTreeMap;

use serde::{Deserialize, Serialize};

pub const PROTOCOL_VERSION: u32 = 1;
pub const APP_VERSION: &str = env!("CARGO_PKG_VERSION");
pub const AVAILABILITY_COMING_SOON: &str = "coming_soon";

pub fn coming_soon_error_message(name: &str) -> String {
    format!("{name} is coming soon and can't be used yet.")
}

#[derive(Clone, Debug, Deserialize, Serialize)]
pub struct CatalogManifest {
    pub schema_version: u32,
    pub catalog_revision: String,
    pub models: Vec<CatalogModel>,
    pub video_models: Vec<CatalogVideoModel>,
    // Catalog schema 3: optional frame-interpolation stages of a video job. They share
    // the bundle layout of video models but are never offered as video engines.
    #[serde(default)]
    pub interpolation_models: Vec<CatalogVideoModel>,
    // Optional speech audio denoising stages (ONNX bundles).
    #[serde(default)]
    pub audio_models: Vec<CatalogVideoModel>,
    // Catalog schema 4: photo models that come as several files and run on their own engine
    // code (Kandinsky ImageSR 2.0, Labs). A photo job's main model, installed like a bundle.
    #[serde(default)]
    pub photo_models: Vec<CatalogVideoModel>,
    // Files that pipeline steps fetch for themselves (detectors listed under StepDefinition.downloads).
    #[serde(default)]
    pub step_downloads: Vec<CatalogModel>,
}

#[derive(Clone, Copy, Debug, Default, Deserialize, Serialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub enum ModelDetail {
    Faithful,
    Generative,
    #[default]
    #[serde(other)]
    Texture,
}

#[derive(Clone, Debug, Deserialize, Serialize)]
pub struct CatalogModel {
    pub model_id: String,
    pub name: String,
    pub filename: String,
    pub description: String,
    pub size_bytes: u64,
    pub sha256: String,
    pub download_url: String,
    pub architecture: String,
    #[serde(default)]
    pub detail: ModelDetail,
    pub native_scale: u32,
    pub purposes: Vec<String>,
    pub quality_tier: u32,
    pub speed_tier: u32,
    pub recommended_halo: u32,
    #[serde(default)]
    pub shared_tile_statistics: bool,
    /// The Core ML units the engine runs this checkpoint on, in the order it tries them
    /// (`CPU_AND_NE` is the Neural Engine, `CPU_AND_GPU` the GPU); empty when it runs on PyTorch.
    /// Exported from coreml_runtime.catalog_coreml_units, the rule load_model uses, so the host
    /// keeps no list of its own.
    #[serde(default)]
    pub core_ml_units: Vec<String>,
    pub source_url: String,
    pub license_name: String,
    pub license_url: String,
    pub author: String,
    pub memory_factor: f64,
    pub time_factor: f64,
    pub speed_factor: f64,
    pub vram_estimate_mb: u64,
    pub pair_with: String,
    pub commercial_use_status: String,
    pub commercial_use_allowed: Option<bool>,
    // False: the library offers it, but no preset picks it on its own.
    #[serde(default = "preset_eligible_default")]
    pub preset_eligible: bool,
    /// Models that are sizes of one design share a family; `variant` names the size.
    #[serde(default)]
    pub family: String,
    #[serde(default)]
    pub variant: String,
    /// Seconds per megapixel relative to Real-ESRGAN x4 (1.0), measured by us; 0 for not
    /// measured, which leaves the model without an estimated time.
    #[serde(default)]
    pub relative_time: f64,
    pub automated_download_allowed: bool,
    pub redistribution_allowed: bool,
    pub attribution_required: bool,
    pub terms_acceptance_required: bool,
    pub engine_id: String,
    pub support_tier: String,
    // `support_tier` controls validation; `rights_status` describes checkpoint terms.
    #[serde(default)]
    pub rights_status: String,
    #[serde(default)]
    pub display_name: String,
    #[serde(default)]
    pub role: String,
    #[serde(default)]
    pub stage: String,
    #[serde(default)]
    pub fixes: Vec<String>,
    #[serde(default)]
    pub content: Vec<String>,
    /// Stage parameters declared by the model, such as the Astro deconvolution amount.
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub parameters: Vec<String>,
    #[serde(default)]
    pub availability: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub expected_size_bytes: Option<u64>,
    #[serde(default)]
    pub installed: bool,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub installed_path: Option<String>,
    #[serde(default)]
    pub bench_profile: String,
    #[serde(default)]
    pub bench_profile_digest: String,
}

impl CatalogModel {
    pub fn is_coming_soon(&self) -> bool {
        self.availability == AVAILABILITY_COMING_SOON
    }
}

#[derive(Clone, Debug, Deserialize, Serialize)]
pub struct ModelFile {
    pub role: String,
    pub filename: String,
    pub size_bytes: u64,
    pub sha256: String,
    pub download_url: String,
}

#[derive(Clone, Debug, Deserialize, Serialize)]
pub struct CatalogVideoModel {
    pub model_id: String,
    pub name: String,
    pub description: String,
    pub family: String,
    pub engine_kind: String,
    #[serde(default)]
    pub detail: ModelDetail,
    pub files: Vec<ModelFile>,
    #[serde(default)]
    pub license_name: String,
    #[serde(default)]
    pub license_url: String,
    #[serde(default)]
    pub author: String,
    #[serde(default)]
    pub source_url: String,
    pub min_unified_memory_gb: u64,
    pub min_vram_gb: u64,
    #[serde(default)]
    pub min_rocm_vram_gb: u64,
    pub temporal_window: u32,
    pub temporal_overlap: u32,
    #[serde(default)]
    pub summary: String,
    /// The size in plain words when the family has several members.
    #[serde(default)]
    pub variant: String,
    /// The library's dots for video models; 0 where a model is not rated.
    #[serde(default)]
    pub quality_tier: u32,
    #[serde(default)]
    pub speed_tier: u32,
    #[serde(default)]
    pub commercial_use_allowed: Option<bool>,
    #[serde(default)]
    pub automated_download_allowed: bool,
    #[serde(default)]
    pub redistribution_allowed: bool,
    #[serde(default)]
    pub attribution_required: bool,
    #[serde(default)]
    pub terms_acceptance_required: bool,
    pub engine_id: String,
    pub support_tier: String,
    #[serde(default)]
    pub architecture: String,
    #[serde(default)]
    pub availability: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub expected_size_bytes: Option<u64>,
    #[serde(default)]
    pub total_size_bytes: u64,
    /// Bytes still missing on disk for this bundle (excluding shared family files already present).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub missing_size_bytes: Option<u64>,
    #[serde(default)]
    pub installed: bool,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub installed_path: Option<String>,
    /// This video model replaces only the upscale step and keeps the other video steps (C7).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub keeps_steps: Option<bool>,
    /// Photo bundles: the factors the model runs at natively (Kandinsky ImageSR: 1, 2, 4).
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub scales: Vec<u32>,
    /// Photo bundles: the `upscale` step parameters its stage may carry (`creativity`).
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub parameters: Vec<String>,
    /// Photo bundles: Q8_0 weights, about half the memory of the BF16 ones.
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub quantized: bool,
    /// Photo bundles: too slow on the CPU to offer there (measured); the engine refuses it.
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub gpu_only: bool,
    /// Photo bundles: the peak the engine admits a job from on Apple GPUs (measured).
    #[serde(default, skip_serializing_if = "is_zero")]
    pub peak_memory_bytes: u64,
    /// Photo bundles: the free graphics memory the engine needs on CUDA and ROCm.
    #[serde(default, skip_serializing_if = "is_zero")]
    pub peak_vram_bytes: u64,
    /// The licence of each part of a bundle whose parts have different ones.
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub licenses: Vec<ComponentLicense>,
    /// Backends this checkpoint cannot run on (e.g. `["mps"]` for FP8 on Apple GPUs).
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub unsupported_backends: Vec<String>,
}

impl CatalogVideoModel {
    pub fn is_coming_soon(&self) -> bool {
        self.availability == AVAILABILITY_COMING_SOON
    }
}

fn is_zero(value: &u64) -> bool {
    *value == 0
}

/// The licence of one part of a bundle, for the library's attribution line.
#[derive(Clone, Debug, Deserialize, Serialize, PartialEq, Eq)]
pub struct ComponentLicense {
    pub part: String,
    pub license_name: String,
    pub holder: String,
    pub url: String,
}

/// FITS-specific metadata probed from the file header (C4).
#[derive(Clone, Copy, Debug, Default, Deserialize, Serialize, PartialEq, Eq)]
pub struct FitsInfo {
    pub linear: bool,
    pub mono: bool,
}

/// Largest connected painted object's share of the photo when it exceeds the Generative fill limit (C12).
#[derive(Clone, Copy, Debug, Deserialize, Serialize, PartialEq)]
pub struct RemoveGenerativeLimit {
    pub share: f64,
    pub limit: f64,
}

/// Playback proxy status for an image sequence (C16).
#[derive(Clone, Debug, Deserialize, Serialize, PartialEq)]
pub struct SequenceProxyStatus {
    pub state: String,
    pub progress: f64,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub url: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub message: Option<String>,
}

#[derive(Clone, Debug, Deserialize, Serialize)]
pub struct MediaItem {
    pub id: String,
    pub path: String,
    pub name: String,
    pub kind: String,
    pub width: u32,
    pub height: u32,
    pub frame_count: u64,
    pub fps: f64,
    #[serde(default)]
    pub image_sequence: bool,
    /// Destination chosen by the Beside rule when this source was imported.
    #[serde(default)]
    pub beside_folder: Option<String>,
    #[serde(default)]
    pub sequence_fps: Option<f64>,
    pub duration_seconds: f64,
    pub preview_data_url: String,
    #[serde(default, skip_serializing_if = "String::is_empty")]
    pub thumbnail_data_url: String,
    pub probe_status: String,
    #[serde(default)]
    pub hdr_format: String,
    #[serde(default)]
    pub audio_warning: String,
    #[serde(default = "default_true")]
    pub has_audio: bool,
    /// What the probe says about interlacing: `progressive`, `tff`, `bff`, `unknown`, or empty for
    /// a photo and for a file probed by an older build.
    #[serde(default)]
    pub field_order: String,
    /// How many marks Dust & scratches will fill on this photo: the strokes that paint, which
    /// stay in the host, and the marks the engine found (`repair_found`).
    #[serde(default)]
    pub repair_marks: u32,
    /// How many of those the engine found itself (found_marks.rs).
    #[serde(default)]
    pub repair_found: u32,
    /// Counts each save of the paint, so a view can tell when it changed.
    #[serde(default)]
    pub repair_rev: u32,
    /// The same two for the paint of Remove objects, kept apart from Dust & scratches'.
    #[serde(default)]
    pub remove_marks: u32,
    #[serde(default)]
    pub remove_rev: u32,
    /// How many strokes paint the area of each other step that takes one on this photo
    /// (Noise, Natural sharpen, ...). A step without paint is not listed and runs on the whole
    /// photo. Dust & scratches and Remove objects have their own counts above.
    #[serde(default)]
    pub step_areas: std::collections::BTreeMap<String, u32>,
    /// The photo's or video's own Enhance settings (C18); absent when it uses the shared ones.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub own_settings: Option<EnhanceSettings>,
    /// Why Start left this file out (C19); absent when it was not left out. Kept in memory
    /// until the next Start that names the file.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub skip_reason: Option<String>,
    /// Probed photo format, e.g. `fits`, `raw`, `tiff`, `png` (C4).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub source_format: Option<String>,
    /// Bit depth per channel of the source file (`8`, `16`, `32`) when known (C4).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub bits: Option<u8>,
    /// Colour filter array of a camera RAW file (`bayer`, `xtrans`, `linear`, `other`) (C4).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub raw_cfa: Option<String>,
    /// FITS header properties when `source_format` is `fits` (C4).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub fits: Option<FitsInfo>,
    /// Set when Remove objects' largest painted connected object exceeds the Generative fill limit (C12).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub remove_generative: Option<RemoveGenerativeLimit>,
    /// This clip's stored Scan choice. No choice means Automatic (C15).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub scan: Option<String>,
    /// Low-resolution playback copy status for an image sequence (C16).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub proxy: Option<SequenceProxyStatus>,
    /// Coded probe error when `probe_status == "failed"` (`no_video`, `video_as_image`, etc., C20).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub probe_error_code: Option<String>,
    pub error: String,
    pub selected: bool,
}

/// The part of the Enhance settings a single photo or video can keep for itself: what the
/// image contains, the Fix and Finish rows, the size, the preset and the model picks. Not the
/// output folder or format, the hardware or the advanced settings; those stay shared.
#[derive(Clone, Debug, Default, Deserialize, Serialize, PartialEq)]
#[serde(default)]
pub struct EnhanceSettings {
    pub quality: String,
    pub content: String,
    pub fixes: Vec<String>,
    pub preset_pins: BTreeMap<String, String>,
    pub selected_model_id: String,
    pub selected_video_model_id: String,
    pub fix_stages: Vec<FixStageSelection>,
    pub step_stages: Vec<StepStageSelection>,
    pub primary_params: Option<serde_json::Map<String, serde_json::Value>>,
    pub output_scale: u32,
    pub target_size: Option<crate::target_size::TargetSizeSetting>,
}

#[derive(Clone, Debug, Deserialize, Serialize)]
pub struct JobRecord {
    /// The edit whose saved result is this upscale's input.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub chained_from: Option<String>,
    /// The primary model of the recorded request, and its catalog name.
    #[serde(default)]
    pub model_id: String,
    #[serde(default)]
    pub model_label: String,
    pub id: String,
    pub media_id: String,
    pub media_name: String,
    pub media_kind: String,
    pub status: String,
    pub progress: f64,
    pub output_path: String,
    /// The frozen destination of a waiting or running job.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub planned_output_path: Option<String>,
    pub error: String,
    pub created_at: i64,
    /// Authoritative queue order for waiting jobs (`jobs.queue_position`, C11).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub queue_position: Option<i64>,
    #[serde(default)]
    pub work_key: String,
    #[serde(default)]
    pub work_units: f64,
    #[serde(default)]
    pub elapsed_seconds: f64,
    /// What one work unit typically took in earlier runs of this workload; 0 until two
    /// comparable runs were measured.
    #[serde(default)]
    pub seconds_per_unit: f64,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub estimate: Option<crate::estimate::Estimate>,
    /// What the job is: "upscale", "restore", "edit", "video" or "trial" (EQ H-8).
    #[serde(default)]
    pub kind: String,
    /// The job's own words for its row (EQ H-8, `results::job_label`).
    #[serde(default)]
    pub label: String,
    /// The catalog's name for the job's model; None when the catalog does not know it (C33).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub model_name: Option<String>,
    /// Whether a photo job runs a photo bundle at the same size, which the window calls
    /// Enhance; None for an edit or a video (C33).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub enhance: Option<bool>,
    /// Why a job was not sent at its turn, as a code (EQ-7): "source_changed",
    /// "path_not_allowed" or "cannot_run" (`commands::queued_refusal_code`); None otherwise.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub error_code: Option<String>,
    /// Whether the job ran a part of a video (a section preview), read from the recorded
    /// request, so a failed or stopped preview that left no clip is still told apart.
    #[serde(default)]
    pub section: bool,
}

#[derive(Clone, Debug, Default, Deserialize, Serialize)]
pub struct DeviceInfo {
    pub id: String,
    #[serde(rename = "type")]
    pub device_type: String,
    pub name: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub chip: Option<String>,
    pub total_memory: u64,
    pub free_memory: u64,
    pub supports_fp16: bool,
    #[serde(default)]
    pub is_integrated: bool,
    pub recommended_tile_sizes: Vec<u32>,
    // Apple GPU: supported models can also run through Core ML on the Neural Engine.
    #[serde(default)]
    pub neural_engine: bool,
    /// A DirectML adapter's own name (vendor, device, subsystem and revision ids, then its
    /// description), which stays when Windows changes the `directml:N` order.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub identity: Option<String>,
    /// Whether Faster and Finest change anything on this device (the engine's rules, from
    /// `inference.speed_mode_effects`); missing from an engine that does not say.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub speed_modes: Option<SpeedModeEffects>,
}

/// What Run settings › Speed can change on a device: Faster, Finest, or neither (then the
/// row is fixed at Balanced).
#[derive(Clone, Copy, Debug, Default, Deserialize, Serialize, PartialEq, Eq)]
pub struct SpeedModeEffects {
    pub faster: bool,
    pub finest: bool,
}

/// Per-model-family automatic skip when a device crashed only for that family.
#[derive(Clone, Debug, Default, Deserialize, Serialize, PartialEq, Eq)]
pub struct FamilyDeviceSkip {
    pub device_id: String,
    pub skipped_device_id: String,
    pub skipped_name: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub skipped_recorded: Option<String>,
}

/// Automatic default device choice and why it landed there (C24).
#[derive(Clone, Debug, Default, Deserialize, Serialize, PartialEq, Eq)]
pub struct DeviceChoice {
    pub device_id: String,
    pub code: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub slower_name: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub skipped_device_id: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub skipped_name: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub skipped_recorded: Option<String>,
    #[serde(default, skip_serializing_if = "std::collections::BTreeMap::is_empty")]
    pub family_skips: std::collections::BTreeMap<String, FamilyDeviceSkip>,
}

#[derive(Clone, Debug, Default, Deserialize, Serialize)]
pub struct CapabilityInfo {
    pub system_ram_total: u64,
    pub system_ram_available: u64,
    pub system_memory_pressure_percent: f64,
    pub system_memory_pressure_level: String,
    pub system_compressed_memory: u64,
    pub system_swap_total: u64,
    pub system_swap_used: u64,
    pub devices: Vec<DeviceInfo>,
    /// Which programs open and write the formats LocalSR's runtime omits
    /// (system codecs, a found FFmpeg); the worker reports it, the UI reads it.
    #[serde(default)]
    pub media: serde_json::Value,
    /// A GPU this edition cannot use and the download that would (or the missing driver).
    #[serde(default)]
    pub gpu_suggestion: serde_json::Value,
    /// An Intel NPU the machine has but cannot use yet (its compiler is missing).
    #[serde(default)]
    pub npu_hint: serde_json::Value,
    /// Model architectures the detected NPU supports, in display order (C24).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub npu_architectures: Option<Vec<String>>,
    /// Automatic default device choice and why it landed there (C24).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub device_choice: Option<DeviceChoice>,
    /// A native GPU route (Windows Intel XPU or AMD ROCm) this computer cannot use, and the
    /// DirectML device of the same GPU that takes the work instead (core/gpu_fallback.py).
    #[serde(default, skip_serializing_if = "serde_json::Value::is_null")]
    pub gpu_fallback: serde_json::Value,
}

impl CapabilityInfo {
    pub fn detecting() -> Self {
        Self {
            system_memory_pressure_level: "unknown".into(),
            devices: vec![DeviceInfo {
                id: "cpu".into(),
                device_type: "cpu".into(),
                name: "CPU · detecting hardware".into(),
                recommended_tile_sizes: vec![64, 128, 192, 256],
                ..DeviceInfo::default()
            }],
            ..Self::default()
        }
    }
}

#[derive(Clone, Debug, Deserialize, Serialize)]
pub struct EngineInfo {
    pub protocol_version: u32,
    pub minimum_protocol_version: u32,
    pub engine_id: String,
    pub engine_version: String,
    pub features: Vec<String>,
    pub model_formats: Vec<String>,
    pub video_engines: Vec<String>,
}

#[derive(Clone, Debug, Deserialize, Serialize)]
pub struct Recipe {
    pub id: String,
    pub name: String,
    pub task: String,
    #[serde(default)]
    pub video_task: String,
    pub model_id: String,
    pub output_scale: u32,
    /// A photo's output size in pixels or as a print size, instead of `output_scale`.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub target_size: Option<crate::target_size::TargetSizeSetting>,
    pub tile_size: u32,
    pub halo: u32,
    pub precision: String,
    pub safe_memory: bool,
    #[serde(default)]
    pub video_model_id: String,
    #[serde(default)]
    pub custom_model_path: String,
    #[serde(default)]
    pub output_format: String,
    #[serde(default)]
    pub output_bit_depth: Option<u8>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub photo_bit_depth: Option<String>,
    #[serde(default)]
    pub preserve_metadata: Option<bool>,
    #[serde(default)]
    pub jpeg_quality: Option<u32>,
    #[serde(default)]
    pub deflicker: Option<bool>,
    #[serde(default)]
    pub deflicker_window: Option<u32>,
    #[serde(default)]
    pub video_container: String,
    #[serde(default)]
    pub video_codec: String,
    #[serde(default = "default_hdr_mode")]
    pub video_hdr_mode: String,
    #[serde(default)]
    pub video_target_resolution: u32,
    #[serde(default = "default_true")]
    pub video_low_memory: bool,
    #[serde(default)]
    pub video_crf: Option<u32>,
    #[serde(default)]
    pub stages: Vec<RecipeStage>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub step_stages: Vec<StepStageSelection>,
    // Model-library state captured with the recipe so it re-applies the same
    // Quality/Content/Fix choices, not only the resolved checkpoints.
    #[serde(default)]
    pub quality: String,
    #[serde(default)]
    pub content: String,
    #[serde(default)]
    pub fixes: Vec<String>,
    // Empty in recipes saved before frame interpolation existed.
    #[serde(default)]
    pub video_interpolation: String,
    #[serde(default)]
    pub video_interpolation_order: String,
    // The added frames play over 2 or 4 times the length, without sound.
    #[serde(default)]
    pub video_slow_motion: bool,
    #[serde(default)]
    pub video_clean_audio: bool,
    #[serde(default)]
    pub video_audio_model: String,
    // An Edit recipe (`task: "edit"`): the settings that decide the picture, named as the
    // settings they come from. Left out of the file for every other recipe, so an older
    // LocalSR reads the file as before; the fields above carry neutral values for it.
    /// The instruction, 1 to 4000 characters, trimmed.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub edit_prompt: Option<String>,
    /// The exact editing bundle, or `__custom__` for your own files.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub edit_model_id: Option<String>,
    /// `full` or `lightning`; only when the model had the Quality row.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub edit_speed: Option<String>,
    /// The saved number; 0 is the model's own.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub edit_steps: Option<u32>,
    /// The saved size, not the one a computer allows.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub edit_max_dimension: Option<u32>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub edit_seed: Option<u32>,
}

#[derive(Clone, Debug, Default, Deserialize, Serialize)]
pub struct RecipeStage {
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub fix: Option<String>,
    pub kind: String,
    #[serde(default)]
    pub model_id: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub fidelity: Option<f64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub params: Option<serde_json::Map<String, serde_json::Value>>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub mask_path: Option<String>,
}

#[derive(Clone, Debug, Default, Deserialize, Serialize, PartialEq, Eq)]
pub struct FixStageSelection {
    pub fix: String,
    #[serde(default)]
    pub model_id: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub params: Option<serde_json::Map<String, serde_json::Value>>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub mask_path: Option<String>,
}

/// A registry step the job adds by id beside its fixes (`steps.rs` `step_stage`).
#[derive(Clone, Debug, Default, Deserialize, Serialize, PartialEq, Eq)]
pub struct StepStageSelection {
    pub step: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub params: Option<serde_json::Map<String, serde_json::Value>>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub mask_path: Option<String>,
    /// The catalog model of a step that needs one; absent while none is chosen.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub model_id: Option<String>,
}

impl StepStageSelection {
    /// The chosen model id; an empty one is no choice.
    pub fn chosen_model(&self) -> Option<&str> {
        self.model_id.as_deref().filter(|id| !id.is_empty())
    }
}

#[derive(Clone, Debug, Default, Deserialize, Serialize, PartialEq, Eq)]
pub struct CustomEditModel {
    #[serde(default)]
    pub family: String,
    #[serde(default)]
    pub diffusion_path: String,
    #[serde(default)]
    pub text_encoder_path: String,
    #[serde(default)]
    pub vision_path: String,
    #[serde(default)]
    pub vae_path: String,
}

impl CustomEditModel {
    pub fn non_empty_paths(&self) -> impl Iterator<Item = &str> {
        [
            self.diffusion_path.as_str(),
            self.text_encoder_path.as_str(),
            self.vision_path.as_str(),
            self.vae_path.as_str(),
        ]
        .into_iter()
        .filter(|path| !path.is_empty())
    }
}

#[derive(Clone, Debug, Default, Deserialize, Serialize)]
#[serde(default)]
pub struct CustomModel {
    pub path: String,
    pub name: String,
}

#[derive(Clone, Copy, Debug, Default, Deserialize, Serialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub enum OutputLocation {
    #[default]
    Folder,
    Beside,
    Ask,
}

/// The remembered Look used by photo Suggestions. Old settings use Natural.
#[derive(Clone, Copy, Debug, Default, Deserialize, Serialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub enum SuggestLook {
    Strict,
    MoreDetail,
    #[default]
    #[serde(other)]
    Natural,
}

impl SuggestLook {
    pub(crate) fn is_more_detail(self) -> bool {
        self == Self::MoreDetail
    }
}

#[derive(Clone, Debug, Deserialize, Serialize)]
#[serde(default)]
pub struct UiSettings {
    #[serde(
        default = "default_appearance",
        deserialize_with = "deserialize_appearance"
    )]
    pub appearance: String,
    pub colour_blind_palette: bool,
    #[serde(
        default = "default_contrast",
        deserialize_with = "deserialize_contrast"
    )]
    pub contrast: String,
    #[serde(
        default = "default_viewer_background",
        deserialize_with = "deserialize_viewer_background"
    )]
    pub viewer_background: String,
    #[serde(default = "default_accent", deserialize_with = "deserialize_accent")]
    pub accent: String,
    #[serde(
        default = "default_accent_custom",
        deserialize_with = "deserialize_accent_custom"
    )]
    pub accent_custom: String,
    pub interface_scale: u32,
    #[serde(
        default = "default_interface_font",
        deserialize_with = "deserialize_interface_font"
    )]
    pub interface_font: String,
    #[serde(
        default = "default_folder_frames",
        deserialize_with = "deserialize_folder_frames"
    )]
    pub folder_frames: String,
    #[serde(
        default = "default_language",
        deserialize_with = "deserialize_language"
    )]
    pub language: String,
    pub batch_mode: bool,
    pub task: String,
    #[serde(default = "default_video_task")]
    pub video_task: String,
    pub selected_model_id: String,
    pub selected_video_model_id: String,
    pub fix_stages: Vec<FixStageSelection>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub step_stages: Vec<StepStageSelection>,
    /// Parameters of the main model's stage that its model declares (`parameters` of a photo
    /// bundle: Kandinsky ImageSR's `creativity`); sent only with such a model.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub primary_params: Option<serde_json::Map<String, serde_json::Value>>,
    pub custom_model_path: String,
    pub custom_models: Vec<CustomModel>,
    pub trusted_checkpoint_sha256: Vec<String>,
    pub output_scale: u32,
    /// A photo's output size in pixels or as a print size; when set, it replaces the factor
    /// `output_scale` (which stays saved for when it is cleared). Photos only.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub target_size: Option<crate::target_size::TargetSizeSetting>,
    pub output_directory: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub output_location: Option<OutputLocation>,
    #[serde(default, skip_serializing_if = "String::is_empty")]
    pub output_name_pattern: String,
    pub output_format: String,
    #[serde(default = "default_output_bit_depth")]
    pub output_bit_depth: u8,
    /// Photo bit depth setting for PNG and TIFF: `auto`, `8`, or `16` (C6).
    #[serde(default = "default_photo_bit_depth")]
    pub photo_bit_depth: String,
    /// Display/export stretch for linear FITS files: `auto` or `none` (C5).
    #[serde(default = "default_fits_stretch")]
    pub fits_stretch: String,
    pub preserve_metadata: bool,
    pub jpeg_quality: u32,
    pub device_id: String,
    /// True when the hardware selection is automatic. Missing in older saved settings.
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub automatic_device: bool,
    /// Set once a supporting engine has reported the default hardware choice.
    #[serde(default)]
    pub automatic_device_migrated: bool,
    /// Host-owned: the identity (`DeviceInfo::identity`) of the hand-picked DirectML adapter,
    /// so the pick follows it when Windows reorders adapters.
    #[serde(default, skip_serializing_if = "String::is_empty")]
    pub device_identity: String,
    /// Host-owned: the name of a picked adapter that is gone, set when LocalSR switched back
    /// to Automatic; the Hardware setting says so until the user picks again.
    #[serde(default, skip_serializing_if = "String::is_empty")]
    pub device_pick_lost: String,
    pub tile_size: u32,
    pub halo: u32,
    pub precision: String,
    pub safe_memory: bool,
    pub deflicker: bool,
    pub deflicker_window: u32,
    pub video_container: String,
    // Royalty-free AV1/VP9/FFV1 are bundled; H.264/HEVC use the user's FFmpeg.
    #[serde(default = "default_video_codec")]
    pub video_codec: String,
    #[serde(default = "default_video_bit_depth")]
    pub video_bit_depth: u8,
    /// Signal Film grain via AV1 film-grain synthesis parameters instead of pixel noise.
    #[serde(default)]
    pub video_av1_film_grain: bool,
    // Set once the old AV1 default has moved to "auto"; false in older files.
    #[serde(default)]
    pub automatic_video_format: bool,
    // An FFmpeg executable the user installed; LocalSR never bundles one.
    #[serde(default)]
    pub external_ffmpeg_path: String,
    #[serde(default = "default_hdr_mode")]
    pub video_hdr_mode: String,
    #[serde(default)]
    pub video_target_resolution: u32,
    #[serde(default = "default_true")]
    pub video_low_memory: bool,
    pub video_crf: u32,
    // Optional frame interpolation: off, x2, x4, fps60 or fps120, before or after the upscale.
    #[serde(default = "default_interpolation")]
    pub video_interpolation: String,
    #[serde(default = "default_interpolation_order")]
    pub video_interpolation_order: String,
    #[serde(default)]
    pub video_slow_motion: bool,
    #[serde(default)]
    pub video_clean_audio: bool,
    #[serde(default)]
    pub video_audio_model: String,
    // Apple silicon: run supported models through Core ML on the Neural Engine.
    #[serde(default = "default_true")]
    pub neural_engine: bool,
    /// Run settings › Speed: `faster` or `finest`; None is Balanced (`speed_modes.rs`).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub speed_mode: Option<String>,
    // Direct builds send version, platform and channel after an update check. New installs
    // start with it on and confirm it in the first-launch setup; a saved choice is kept.
    pub anonymous_update_count: bool,
    pub completion_sound: bool,
    // Direct builds look for an update once at launch, silently.
    #[serde(default = "default_true")]
    pub check_updates_at_launch: bool,
    #[serde(default = "default_true")]
    pub privacy_choice_made: bool,
    // On for new installs (the first-launch setup shows it); settings files from before
    // crash reports existed keep it off, since their users never saw the choice.
    #[serde(default)]
    pub crash_reports: bool,
    #[serde(default)]
    pub skipped_update_version: String,
    pub enable_live_preview: bool,
    pub low_priority: bool,
    pub allow_unsafe_pickle_model: bool,
    // Model-library state: which recipe is active ("quick", "best", "custom"
    // or empty), what the image contains, which problems to fix first, and
    // the checkpoint each preset slot is pinned to ("upscale/photo/best").
    pub quality: String,
    pub content: String,
    pub fixes: Vec<String>,
    pub preset_pins: BTreeMap<String, String>,
    // Image editing: the chosen Qwen bundle, the longest output edge and the
    // sampler settings. The prompt itself is never persisted.
    #[serde(default)]
    pub edit_model_id: String,
    #[serde(default = "default_edit_dimension")]
    pub edit_max_dimension: u32,
    #[serde(default = "default_edit_steps")]
    pub edit_steps: u32,
    #[serde(default = "default_edit_seed")]
    pub edit_seed: u32,
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub then_upscale: bool,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub then_scale: Option<u32>,
    #[serde(default = "default_edit_placement")]
    pub edit_text_encoder: String,
    #[serde(default = "default_edit_placement")]
    pub edit_vae: String,
    #[serde(default)]
    pub edit_vram_limit_mb: u64,
    #[serde(default)]
    pub edit_allow_any_size: bool,
    #[serde(default)]
    pub edit_allow_over_minimum: bool,
    /// `full` or `lightning` once the user chose; None until then, when the plan takes
    /// `lightning` unless the model is installed and its add-on is not.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub edit_speed: Option<String>,
    #[serde(default)]
    pub custom_edit_model: CustomEditModel,
    pub model_directory: String,
    #[serde(default)]
    pub gpu_download_notice_dismissed: bool,
    #[serde(default)]
    pub linux_menu_prompt_dismissed: bool,
    // Menu bar / tray icon and per-file completion notification.
    #[serde(default = "default_true")]
    pub show_in_menu_bar: bool,
    #[serde(default = "default_true")]
    pub notify_on_finish: bool,
    // macOS: a template (black or white) icon like the system's; false shows the app icon.
    #[serde(default = "default_true")]
    pub menu_bar_icon_monochrome: bool,
    // Remove unused compiled model caches (older than 30 days or over 5 GB) on startup.
    #[serde(default = "default_true")]
    pub auto_cache_cleanup: bool,
    // Keep the computer from going to idle sleep while jobs are queued or running.
    #[serde(default = "default_true")]
    pub keep_awake: bool,
    // What happens when stopping a running video job: ask, keep, or discard.
    #[serde(
        default = "default_stopped_job_result",
        deserialize_with = "deserialize_stopped_job_result"
    )]
    pub stopped_job_result: String,
    // Ask before moving a single output to the system Trash / Recycle Bin.
    #[serde(default = "default_true")]
    pub confirm_trash_output: bool,
    // Recipe and workflow ids in pin order; the Presets menu gives the first seven Cmd+3 to
    // Cmd+9. Always written, even empty: a file without the field is from before pins and
    // gets its first seven recipes pinned on load (`settings.rs`).
    #[serde(default)]
    pub recipe_pins: Vec<String>,
    // Applied recipe and workflow ids, newest first.
    #[serde(default)]
    pub recipe_recent: Vec<String>,
    /// How the preview patch updates: `auto`, `live`, `manual` or `off` (Settings, General).
    #[serde(
        default = "default_preview_patch",
        deserialize_with = "deserialize_preview_patch"
    )]
    pub preview_patch: String,
    /// The preview patch was turned on once, so it stays on.
    #[serde(default)]
    pub preview_patch_shown: bool,
    /// Preferred preview square side in source pixels (`192`, `256`, `384`, `512` or `768`).
    #[serde(
        default = "default_preview_patch_size",
        deserialize_with = "deserialize_preview_patch_size"
    )]
    pub preview_patch_size: u32,
    /// Suggestions (Settings › Labs): `Check this photo` and the plan it suggests. Off until
    /// the user turns it on.
    #[serde(default)]
    pub suggestions: bool,
    /// Recover (Settings › Labs): SeedVR2-3B Q4 on single photos. Off until the user turns it
    /// on; while off, the window neither lists the model nor starts a job with it.
    #[serde(default)]
    pub photo_recover: bool,
    /// Kandinsky ImageSR 2.0 Flash (Settings › Labs): fast one-step generative upscaling. Off
    /// until the user turns it on; while off, the window offers the model only as off in Labs
    /// and no job starts with it.
    #[serde(default)]
    pub photo_flash: bool,
    /// Live ×2 (Settings › Labs): fast 2× video upscaling on the Neural Engine. Off until the
    /// user turns it on; while off, the window neither lists the model nor starts a job with it.
    #[serde(default)]
    pub live_video: bool,
    /// Expand (Settings › Labs): make a photo larger and let the editing model fill the new
    /// area. Off until the user turns it on; nothing of it runs or shows while it is off.
    #[serde(default)]
    pub expand: bool,
    /// Opt into driver-probed AV1 encoding and royalty-free hardware decoding.
    #[serde(default)]
    pub hardware_video_encode: bool,
    #[serde(default)]
    pub hardware_video_decode: bool,
    #[serde(default)]
    pub suggest_look: SuggestLook,
    /// Automatically guess Content (Photo/Illustration/Film/Old video) when opening media.
    #[serde(default = "default_true")]
    pub auto_detect_content: bool,
    /// Scale Quick and Best presets according to the active CPU/NPU/iGPU/dGPU tier.
    #[serde(default = "default_true")]
    pub hardware_aware_presets: bool,
    /// Use GPU WebGL shaders for synchronized split video comparison (off forces 2D canvas).
    #[serde(default = "default_true")]
    pub video_compare_webgl: bool,
    /// Automatically reveal finished output files in the system file manager.
    #[serde(default)]
    pub open_output_on_finish: bool,
    /// Run Auto recipe automatically when a photo or video opens (when Suggestions is enabled).
    #[serde(default)]
    pub auto_recipe_on_open: bool,
    /// Show subtle falling snow while the Christmas theme is active.
    #[serde(default = "default_true")]
    pub festive_snow: bool,
    /// Unknown appearance value from a newer LocalSR (e.g. 0.9.0 `"custom"` or `"retro"`),
    /// kept so settings writes in 0.8.x preserve it until the user picks an appearance here.
    #[serde(skip)]
    pub(crate) preserved_appearance: Option<String>,
    /// Unknown UI settings from a newer LocalSR (e.g. 0.9.0 `custom_themes`, `custom_theme_id`),
    /// carried through loads and saves unchanged.
    #[serde(flatten)]
    pub extra: serde_json::Map<String, serde_json::Value>,
}

pub const MAX_RECIPES: usize = 100;
pub const MAX_RECIPE_PINS: usize = 20;
pub const MAX_RECIPE_RECENT: usize = 12;
const MAX_RECIPE_ID_CHARS: usize = 64;

/// An id the pin and recent lists can hold: a recipe's or a workflow's.
pub fn is_valid_recipe_list_id(id: &str) -> bool {
    !id.is_empty() && id.chars().count() <= MAX_RECIPE_ID_CHARS
}

fn default_true() -> bool {
    true
}

fn default_edit_dimension() -> u32 {
    0
}

fn default_edit_steps() -> u32 {
    crate::steps::registry().param_default_u32("edit", "steps")
}

fn default_edit_seed() -> u32 {
    crate::steps::registry().param_default_u32("edit", "seed")
}

fn default_edit_placement() -> String {
    "auto".into()
}

fn default_hdr_mode() -> String {
    "tone_map".into()
}

pub(crate) fn default_interpolation() -> String {
    crate::steps::registry().param_default_str("interpolate", "interpolation")
}

pub(crate) fn default_interpolation_order() -> String {
    crate::steps::registry().param_default_str("interpolate", "interpolation_order")
}

pub(crate) fn default_video_task() -> String {
    "upscale".into()
}

pub(crate) fn default_video_bit_depth() -> u8 {
    8
}

pub(crate) fn default_video_codec() -> String {
    // The worker picks the fastest format the computer can write.
    "auto".into()
}

fn default_appearance() -> String {
    "dark".into()
}

fn default_contrast() -> String {
    "system".into()
}

fn default_viewer_background() -> String {
    "checker".into()
}

pub const DEFAULT_ACCENT_CUSTOM: &str = "#2968de";

pub fn normalize_accent_hex(value: &str) -> Option<String> {
    let bytes = value.as_bytes();
    if bytes.len() == 7 && bytes[0] == b'#' && bytes[1..].iter().all(|b| b.is_ascii_hexdigit()) {
        Some(value.to_ascii_lowercase())
    } else {
        None
    }
}

fn default_accent() -> String {
    "system".into()
}

fn default_accent_custom() -> String {
    DEFAULT_ACCENT_CUSTOM.into()
}

fn default_stopped_job_result() -> String {
    "ask".into()
}

fn default_output_bit_depth() -> u8 {
    8
}

fn default_photo_bit_depth() -> String {
    "auto".into()
}

fn default_fits_stretch() -> String {
    "auto".into()
}

fn default_interface_font() -> String {
    "plex".into()
}

fn default_folder_frames() -> String {
    "ask".into()
}

fn default_language() -> String {
    "system".into()
}

fn deserialize_language<'de, D: serde::Deserializer<'de>>(
    deserializer: D,
) -> Result<String, D::Error> {
    let value = String::deserialize(deserializer)?;
    Ok(
        if matches!(value.as_str(), "system" | "en" | "zh-CN" | "de" | "ja") {
            value
        } else {
            default_language()
        },
    )
}

fn deserialize_interface_font<'de, D: serde::Deserializer<'de>>(
    deserializer: D,
) -> Result<String, D::Error> {
    let value = String::deserialize(deserializer)?;
    Ok(if matches!(value.as_str(), "plex" | "legible" | "lexend") {
        value
    } else {
        default_interface_font()
    })
}

fn deserialize_folder_frames<'de, D: serde::Deserializer<'de>>(
    deserializer: D,
) -> Result<String, D::Error> {
    let value = String::deserialize(deserializer)?;
    Ok(if matches!(value.as_str(), "ask" | "sequence" | "photos") {
        value
    } else {
        default_folder_frames()
    })
}

fn deserialize_stopped_job_result<'de, D: serde::Deserializer<'de>>(
    deserializer: D,
) -> Result<String, D::Error> {
    let value = String::deserialize(deserializer)?;
    Ok(if matches!(value.as_str(), "ask" | "keep" | "discard") {
        value
    } else {
        default_stopped_job_result()
    })
}

pub(crate) fn is_known_appearance(value: &str) -> bool {
    matches!(value, "dark" | "black" | "light" | "system" | "christmas")
}

fn deserialize_appearance<'de, D: serde::Deserializer<'de>>(
    deserializer: D,
) -> Result<String, D::Error> {
    let value = String::deserialize(deserializer)?;
    Ok(if is_known_appearance(&value) {
        value
    } else {
        "system".into()
    })
}

fn deserialize_contrast<'de, D: serde::Deserializer<'de>>(
    deserializer: D,
) -> Result<String, D::Error> {
    let value = String::deserialize(deserializer)?;
    Ok(
        if matches!(value.as_str(), "system" | "standard" | "high") {
            value
        } else {
            default_contrast()
        },
    )
}

fn deserialize_viewer_background<'de, D: serde::Deserializer<'de>>(
    deserializer: D,
) -> Result<String, D::Error> {
    let value = String::deserialize(deserializer)?;
    Ok(
        if matches!(value.as_str(), "checker" | "black" | "grey" | "white") {
            value
        } else {
            default_viewer_background()
        },
    )
}

fn default_preview_patch() -> String {
    "auto".into()
}

pub(crate) const DEFAULT_PREVIEW_PATCH_SIZE: u32 = 384;

pub(crate) fn is_valid_preview_patch_size(size: u32) -> bool {
    matches!(size, 192 | 256 | 384 | 512 | 768)
}

fn default_preview_patch_size() -> u32 {
    DEFAULT_PREVIEW_PATCH_SIZE
}

fn deserialize_preview_patch_size<'de, D: serde::Deserializer<'de>>(
    deserializer: D,
) -> Result<u32, D::Error> {
    let value = serde_json::Value::deserialize(deserializer)?;
    Ok(value
        .as_u64()
        .and_then(|n| u32::try_from(n).ok())
        .filter(|&n| is_valid_preview_patch_size(n))
        .unwrap_or_else(default_preview_patch_size))
}

fn deserialize_preview_patch<'de, D: serde::Deserializer<'de>>(
    deserializer: D,
) -> Result<String, D::Error> {
    let value = String::deserialize(deserializer)?;
    Ok(
        if matches!(value.as_str(), "auto" | "live" | "manual" | "off") {
            value
        } else {
            default_preview_patch()
        },
    )
}

fn deserialize_accent<'de, D: serde::Deserializer<'de>>(
    deserializer: D,
) -> Result<String, D::Error> {
    let value = String::deserialize(deserializer)?;
    Ok(
        if matches!(value.as_str(), "system" | "localsr" | "custom") {
            value
        } else {
            default_accent()
        },
    )
}

fn deserialize_accent_custom<'de, D: serde::Deserializer<'de>>(
    deserializer: D,
) -> Result<String, D::Error> {
    let value = Option::<String>::deserialize(deserializer)?;
    Ok(value
        .as_deref()
        .and_then(normalize_accent_hex)
        .unwrap_or_else(default_accent_custom))
}

impl Default for UiSettings {
    fn default() -> Self {
        let steps = crate::steps::registry();
        Self {
            appearance: default_appearance(),
            colour_blind_palette: false,
            contrast: default_contrast(),
            viewer_background: default_viewer_background(),
            accent: default_accent(),
            accent_custom: default_accent_custom(),
            interface_scale: 100,
            interface_font: default_interface_font(),
            folder_frames: default_folder_frames(),
            language: default_language(),
            batch_mode: false,
            task: String::new(),
            video_task: default_video_task(),
            selected_model_id: String::new(),
            selected_video_model_id: "frame_by_frame".into(),
            fix_stages: Vec::new(),
            step_stages: Vec::new(),
            primary_params: None,
            custom_model_path: String::new(),
            custom_models: Vec::new(),
            trusted_checkpoint_sha256: Vec::new(),
            output_scale: steps.param_default_u32("upscale", "output_scale"),
            target_size: None,
            output_directory: String::new(),
            output_location: None,
            output_name_pattern: String::new(),
            output_format: "png".into(),
            output_bit_depth: default_output_bit_depth(),
            photo_bit_depth: default_photo_bit_depth(),
            fits_stretch: default_fits_stretch(),
            preserve_metadata: true,
            jpeg_quality: 98,
            device_id: "cpu".into(),
            automatic_device: true,
            automatic_device_migrated: false,
            device_identity: String::new(),
            device_pick_lost: String::new(),
            tile_size: 256,
            halo: 32,
            precision: "auto".into(),
            safe_memory: false,
            deflicker: steps.param_default_bool("deflicker", "deflicker"),
            deflicker_window: steps.param_default_u32("deflicker", "deflicker_window"),
            video_container: "mp4".into(),
            video_codec: default_video_codec(),
            video_bit_depth: default_video_bit_depth(),
            video_av1_film_grain: false,
            automatic_video_format: true,
            external_ffmpeg_path: String::new(),
            video_hdr_mode: default_hdr_mode(),
            video_target_resolution: steps.param_default_u32("video", "target_resolution"),
            video_low_memory: steps.param_default_bool("video", "video_low_memory"),
            video_crf: 18,
            video_interpolation: default_interpolation(),
            video_interpolation_order: default_interpolation_order(),
            video_slow_motion: false,
            video_clean_audio: false,
            video_audio_model: String::new(),
            neural_engine: true,
            speed_mode: None,
            anonymous_update_count: true,
            completion_sound: false,
            check_updates_at_launch: true,
            privacy_choice_made: false,
            crash_reports: true,
            skipped_update_version: String::new(),
            enable_live_preview: true,
            low_priority: false,
            allow_unsafe_pickle_model: false,
            quality: String::new(),
            content: "photo".into(),
            fixes: Vec::new(),
            preset_pins: BTreeMap::new(),
            edit_model_id: String::new(),
            edit_max_dimension: default_edit_dimension(),
            edit_steps: default_edit_steps(),
            edit_seed: default_edit_seed(),
            then_upscale: false,
            then_scale: None,
            edit_text_encoder: default_edit_placement(),
            edit_vae: default_edit_placement(),
            edit_vram_limit_mb: 0,
            edit_allow_any_size: false,
            edit_allow_over_minimum: false,
            edit_speed: None,
            custom_edit_model: CustomEditModel::default(),
            model_directory: String::new(),
            gpu_download_notice_dismissed: false,
            linux_menu_prompt_dismissed: false,
            show_in_menu_bar: true,
            notify_on_finish: true,
            menu_bar_icon_monochrome: true,
            auto_cache_cleanup: true,
            keep_awake: true,
            stopped_job_result: default_stopped_job_result(),
            confirm_trash_output: true,
            recipe_pins: Vec::new(),
            recipe_recent: Vec::new(),
            preview_patch: default_preview_patch(),
            preview_patch_shown: false,
            preview_patch_size: default_preview_patch_size(),
            suggestions: false,
            photo_recover: false,
            photo_flash: false,
            live_video: false,
            expand: false,
            hardware_video_encode: false,
            hardware_video_decode: false,
            suggest_look: SuggestLook::Natural,
            auto_detect_content: true,
            hardware_aware_presets: true,
            video_compare_webgl: true,
            open_output_on_finish: false,
            auto_recipe_on_open: false,
            festive_snow: true,
            preserved_appearance: None,
            extra: serde_json::Map::new(),
        }
    }
}

#[derive(Clone, Debug, Default, Deserialize, Serialize, PartialEq)]
pub struct ModelDownloadStatus {
    pub model_id: String,
    pub status: String,
    pub progress: f64,
    #[serde(default)]
    pub downloaded_bytes: u64,
    #[serde(default)]
    pub total_bytes: u64,
    #[serde(default = "default_download_phase")]
    pub phase: String,
    #[serde(default)]
    pub received_bytes: u64,
}

fn default_download_phase() -> String {
    "downloading".into()
}

/// One step of the running photo job, in the order the engine runs them.
#[derive(Clone, Debug, Default, Deserialize, Serialize, PartialEq)]
pub struct JobStep {
    /// The request stage's kind: `restore`, `deblock`, `upscale`, `face_restore`, a step's.
    pub kind: String,
    /// `jpeg`, `noise`, `blur`, `colour`, or empty for a stage that fixes nothing.
    pub fix: String,
    pub model_id: String,
    /// `waiting`, `running`, `done` or `skipped`.
    pub state: String,
    /// Why the engine skipped the step.
    pub note: String,
    /// The step's finished picture in the preview folder; empty until it arrived.
    pub preview_url: String,
    /// A full-size file of the step's picture exists.
    pub kept: bool,
    /// Known not to run before the job starts (unpainted Dust & scratches); left out of `Step x of y` (C14).
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub skipped_before_start: bool,
}

/// The steps of the last finished lone photo job, for the step chips after it.
#[derive(Clone, Debug, Default, Deserialize, Serialize, PartialEq)]
pub struct LastSteps {
    pub job_id: String,
    pub media_id: String,
    pub steps: Vec<JobStep>,
    /// The folder of the step files; never sent to the window.
    #[serde(skip)]
    pub directory: std::path::PathBuf,
}

/// A photo job whose finished result is being written: from the engine's status that the
/// write began (or its `result_picture_ready`) until the job's `job_completed`, `job_failed` or
/// `job_cancelled`. Only `job_completed` says the file is in place. Kept by job id, as an
/// earlier photo of a batch can still be saving after the next one started.
#[derive(Clone, Debug, Default, Deserialize, Serialize, PartialEq)]
pub struct SavingResult {
    pub job_id: String,
    /// The finished picture's size in pixels once the engine holds it in memory; 0 until
    /// then, and for a save that never offers it (16-bit, DNG, a kept part).
    pub width: u32,
    pub height: u32,
    /// The finished picture's preview in the preview folder, made from the pixels being
    /// written; empty until it arrived, and for a photo the window does not show.
    pub preview_url: String,
    pub preview_width: u32,
    pub preview_height: u32,
}

/// The step files the running lone photo job is asked to write.
#[derive(Clone, Debug, Default, PartialEq)]
pub struct StepFilesRun {
    pub job_id: String,
    pub media_id: String,
    pub directory: std::path::PathBuf,
}

/// A square of the source picture for the preview patch, in source pixels.
#[derive(Clone, Debug, Default, Deserialize, Serialize, PartialEq)]
pub struct PatchRegion {
    pub x: u32,
    pub y: u32,
    pub width: u32,
    pub height: u32,
}

/// One step of a preview patch run (`docs/design/previews-and-recipes.md`, section 3).
#[derive(Clone, Debug, Default, Deserialize, Serialize, PartialEq)]
pub struct PatchStep {
    pub kind: String,
    pub fix: String,
    pub model_id: String,
    /// `waiting`, `running`, `done`, `skipped` or `missing`.
    pub state: String,
    /// The picture's address in the preview folder; empty until the step is done.
    pub url: String,
    pub width: u32,
    pub height: u32,
    pub seconds: f64,
    /// The engine's reason for a skipped step.
    pub note: String,
    #[serde(default)]
    pub done: u32,
    #[serde(default)]
    pub total: u32,
}

/// One preview patch variant.
fn default_patch_frame_index() -> i64 {
    -1
}

#[derive(Clone, Debug, Deserialize, Serialize, PartialEq)]
pub struct PatchState {
    /// `idle`, `running`, `ready`, `stale`, `busy` or `failed`.
    pub state: String,
    pub media_id: String,
    pub region: Option<PatchRegion>,
    /// Video frame index the patch was rendered for (`-1` for photos).
    #[serde(default = "default_patch_frame_index")]
    pub frame_index: i64,
    /// 0 when unknown.
    pub estimate_seconds: f64,
    /// Estimated seconds for an active run (`0` when not running or unknown).
    #[serde(default)]
    pub run_estimate_seconds: f64,
    pub error: String,
    pub steps: Vec<PatchStep>,
}

impl Default for PatchState {
    fn default() -> Self {
        Self {
            state: "idle".into(),
            media_id: String::new(),
            region: None,
            frame_index: -1,
            estimate_seconds: 0.0,
            run_estimate_seconds: 0.0,
            error: String::new(),
            steps: Vec::new(),
        }
    }
}

/// Variant A is the plan as it stands; B swaps one slot's model for comparison.
#[derive(Clone, Debug, Default, Deserialize, Serialize, PartialEq)]
pub struct Patches {
    pub a: PatchState,
    pub b: PatchState,
}

/// What Suggestions say about the selected photo (docs/design/autopilot.md, 8.3): the check's
/// findings for the Found line, and the plan for the Suggested line. The window owns the words:
/// it turns `check`, `state` and the reason codes into sentences.
#[derive(Clone, Debug, Default, Deserialize, Serialize, PartialEq)]
pub struct AutopilotPlan {
    /// A hash of the photo's identity, the settings revision, the table's version and the chosen
    /// entry: what `use_suggestion` must name to apply this plan.
    pub plan_id: String,
    pub media_id: String,
    /// The pressed Quality: `quick`, `best`, or `custom`.
    pub quality: String,
    /// The planner table's data version, and whether the search measured it. A plan from an
    /// unmeasured table carries the note `not_measured`.
    pub data_version: String,
    pub measured: bool,
    /// The Found line: `not_offered`, `not_checked`, `checking`, `checked`, `failed`,
    /// `unsupported`, `model_missing` or `unavailable` (the engine cannot check).
    pub check: String,
    /// Every defect the check looked for, sure or not; empty until checked.
    pub findings: Vec<AutopilotFinding>,
    /// The places checked, for the preview square's first position.
    pub regions: Vec<AutopilotRegion>,
    /// `suggest`, `matches` (the settings already do it), `nothing_at_quality` or `none`.
    pub state: String,
    /// Exactly what `use_suggestion` writes; present for `suggest` and `matches`.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub change: Option<AutopilotChange>,
    pub reason: AutopilotReason,
    /// Further sentences for the `?`: `also_found`, `not_measured`.
    pub notes: Vec<AutopilotReason>,
    /// The time the change adds, in the catalog's units (`relative_time` × megapixels); negative
    /// when it replaces a slower model of the same fix.
    pub added_cost: f64,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub estimate: Option<crate::estimate::Estimate>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub explain: Option<Vec<AutopilotExplainItem>>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub alternatives: Vec<AutopilotAlternative>,
    #[serde(default)]
    pub look_available: bool,
    #[serde(default)]
    pub faithful_available: bool,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub strict_timing: Option<AutopilotStrictTiming>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub more_detail_too_slow: Option<crate::estimate::Estimate>,
    /// What the change needs downloaded before Start; `Use` never downloads.
    pub download_bytes: u64,
    /// The suggestion `Use` applied, for whichever photo; `Undo` reverts it.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub applied: Option<AutopilotApplied>,
    /// Optional steps the check saw that LocalSR does not switch on by itself (C8).
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub offers: Vec<AutopilotOffer>,
}

/// One optional step offered alongside a suggestion (`colour`, `repair`, or `dereflect`) (C8).
#[derive(Clone, Debug, Default, Deserialize, Serialize, PartialEq)]
pub struct AutopilotOffer {
    pub step: String,
    pub code: String,
    #[serde(default)]
    pub args: serde_json::Map<String, serde_json::Value>,
}

/// Time and download cost for a suggestion plan with optional selected offers (C8).
#[derive(Clone, Debug, Default, Deserialize, Serialize, PartialEq)]
pub struct AutopilotPlanCost {
    pub added_cost: f64,
    pub download_bytes: u64,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub estimate: Option<crate::estimate::Estimate>,
}

#[derive(Clone, Debug, Deserialize, Serialize, PartialEq)]
pub struct AutopilotStrictTiming {
    pub strict: crate::estimate::Estimate,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub natural: Option<crate::estimate::Estimate>,
}

/// One defect the check looked for. Only a sure `clear` or `strong` reaches the planner.
#[derive(Clone, Debug, Default, Deserialize, Serialize, PartialEq)]
pub struct AutopilotFinding {
    /// `noise` or `jpeg`.
    pub defect: String,
    /// `none`, `slight`, `clear` or `strong`.
    pub level: String,
    pub severity: f64,
    pub sure: bool,
    /// The evidence for the `?`, as the engine gave it (`iso`, `crops_over`, `table_quality`).
    pub evidence: serde_json::Map<String, serde_json::Value>,
}

/// One place the check looked at, in source pixels, with its scores.
#[derive(Clone, Debug, Default, Deserialize, Serialize, PartialEq)]
pub struct AutopilotRegion {
    pub x: u32,
    pub y: u32,
    pub size: u32,
    #[serde(default)]
    pub noise: f64,
    #[serde(default)]
    pub jpeg: f64,
}

/// One fix row a suggestion ticks or updates.
#[derive(Clone, Debug, Default, Deserialize, Serialize, PartialEq)]
pub struct AutopilotFixChange {
    pub fix: String,
    pub model_id: String,
    /// 0.4 Light, 0.7 Medium, 1.0 Full.
    pub strength: f64,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub held_by: Option<String>,
}

/// What a suggestion changes when `Use` is pressed: single-fix fields stay populated when a fix is
/// included, alongside multi-field recipe choices (`content`, `output_scale`, `upscaler_model_id`,
/// `fixes`, `steps`, `video_deflicker`).
#[derive(Clone, Debug, Default, Deserialize, Serialize, PartialEq)]
pub struct AutopilotChange {
    #[serde(default)]
    pub fix: String,
    #[serde(default)]
    pub model_id: String,
    /// 0.4 Light, 0.7 Medium, 1.0 Full.
    #[serde(default)]
    pub strength: f64,
    /// `pin`: the model is the user's saved choice for this fix and Quality.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub held_by: Option<String>,
    /// Target `Content` (`photo`, `illustration`, `film`, `old_video`) when changed.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub content: Option<String>,
    /// Target `Size` (`1` Same size, `2` 2×, `4` 4×) when changed.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub output_scale: Option<u32>,
    /// Preset upscaler model chosen for `(quality, content, output_scale)` when `output_scale > 1`.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub upscaler_model_id: Option<String>,
    /// Fix stages to tick or update (`jpeg`, `noise`, `blur`), in pipeline order.
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub fixes: Vec<AutopilotFixChange>,
    /// Step stages to enable (`faces`, `lowlight`, `dehalo`, `text`, `deinterlace`, `stabilise`).
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub steps: Vec<StepStageSelection>,
    /// Stages Strict removes from the active recipe.
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub remove_fixes: Vec<String>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub remove_steps: Vec<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub look: Option<SuggestLook>,
    /// Video `De-flicker` toggle when recommended.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub video_deflicker: Option<bool>,
}

/// A reason code and its values; the window turns it into words.
#[derive(Clone, Debug, Default, Deserialize, Serialize, PartialEq)]
pub struct AutopilotReason {
    pub code: String,
    pub args: BTreeMap<String, serde_json::Value>,
}

/// One decision in the plan, in panel order. A rejected option names the catalog entry or step.
#[derive(Clone, Debug, Deserialize, Serialize, PartialEq)]
pub struct AutopilotExplainItem {
    pub element: String,
    pub action: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub chosen: Option<String>,
    pub because: Vec<AutopilotReason>,
    pub rejected: Vec<AutopilotRejected>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub estimate: Option<crate::estimate::Estimate>,
}

#[derive(Clone, Debug, Deserialize, Serialize, PartialEq)]
pub struct AutopilotRejected {
    pub id: String,
    pub reason: AutopilotReason,
}

/// A complete suggestion to use or preview in place of the main plan, with comparable job times.
#[derive(Clone, Debug, Deserialize, Serialize, PartialEq)]
pub struct AutopilotAlternative {
    pub kind: String,
    pub plan_id: String,
    pub change: AutopilotChange,
    pub estimate: crate::estimate::Estimate,
    pub main_estimate: crate::estimate::Estimate,
    pub saved_seconds: f64,
    pub download_bytes: u64,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub sets_preset: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub generative: Option<AutopilotGenerative>,
    pub notes: Vec<AutopilotReason>,
}

#[derive(Clone, Debug, Deserialize, Serialize, PartialEq)]
pub struct AutopilotGenerative {
    pub model_id: String,
    pub creativity: AutopilotCreativity,
}

#[derive(Clone, Copy, Debug, Deserialize, Serialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub enum AutopilotCreativity {
    Faithful,
    Balanced,
}

impl AutopilotCreativity {
    pub(crate) fn level(self) -> u32 {
        match self {
            Self::Faithful => 0,
            Self::Balanced => 4,
        }
    }
}

/// What `Use` wrote: the photo it was for and each field with the value it set.
#[derive(Clone, Debug, Default, Deserialize, Serialize, PartialEq)]
pub struct AutopilotApplied {
    pub media_id: String,
    pub plan_id: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub kind: Option<String>,
    pub fields: serde_json::Map<String, serde_json::Value>,
}

impl EnhanceSettings {
    /// The shared settings with this file's own laid over them, as the checks of the settings
    /// file see them.
    pub fn over_settings(&self, shared: &UiSettings) -> UiSettings {
        let mut settings = shared.clone();
        if settings.task == "upscale" || settings.task == "denoise" {
            let upscale = self.output_scale > 1
                || self.target_size.is_some()
                || crate::catalog::photo_model_runs_at_1x(&self.selected_model_id);
            settings.task = if upscale {
                "upscale".into()
            } else {
                "denoise".into()
            };
        } else if settings.task == "video" {
            let upscale = self.output_scale > 1
                || (!self.selected_video_model_id.is_empty()
                    && self.selected_video_model_id != "frame_by_frame");
            settings.video_task = if upscale {
                "upscale".into()
            } else {
                "denoise".into()
            };
            if !upscale {
                settings.video_target_resolution = 0;
            }
        }
        settings.quality = self.quality.clone();
        settings.content = self.content.clone();
        settings.fixes = self.fixes.clone();
        settings.preset_pins = self.preset_pins.clone();
        settings.selected_model_id = self.selected_model_id.clone();
        settings.selected_video_model_id = self.selected_video_model_id.clone();
        settings.fix_stages = self.fix_stages.clone();
        settings.step_stages = self.step_stages.clone();
        settings.primary_params = self.primary_params.clone();
        settings.output_scale = self.output_scale;
        settings.target_size = self.target_size.clone();
        settings
    }

    /// The Start input with this file's own settings laid over the shared ones. The recipe
    /// name stays out: a recipe is shared.
    pub fn over_input(&self, shared: &StartBatchInput) -> StartBatchInput {
        let mut input = shared.clone();
        if input.task == "upscale" || input.task == "denoise" {
            let upscale = self.output_scale > 1
                || self.target_size.is_some()
                || crate::catalog::photo_model_runs_at_1x(&self.selected_model_id);
            input.task = if upscale {
                "upscale".into()
            } else {
                "denoise".into()
            };
        } else if input.task == "video" {
            let upscale = self.output_scale > 1
                || (!self.selected_video_model_id.is_empty()
                    && self.selected_video_model_id != "frame_by_frame");
            input.video_task = if upscale {
                "upscale".into()
            } else {
                "denoise".into()
            };
            if !upscale {
                input.video_target_resolution = 0;
            }
        }
        input.model_id = self.selected_model_id.clone();
        input.video_model_id = self.selected_video_model_id.clone();
        input.fix_stages = self.fix_stages.clone();
        input.step_stages = self.step_stages.clone();
        input.primary_params = self.primary_params.clone();
        input.output_scale = self.output_scale;
        input.target_size = self.target_size.clone();
        if let Some(ui) = input.ui.as_mut() {
            ui.quality = self.quality.clone();
            ui.content = self.content.clone();
            ui.fixes = self.fixes.clone();
            ui.recipe_name.clear();
        }
        input
    }
}

/// What a queue of two or more jobs came to: jobs by outcome, the files Start left out, and
/// the time from the queue's first job being queued to its last one finishing.
#[derive(Clone, Copy, Debug, Default, Deserialize, Serialize, PartialEq)]
pub struct QueueSummary {
    pub done: u32,
    pub failed: u32,
    pub cancelled: u32,
    pub skipped: u32,
    pub seconds: f64,
}

#[derive(Clone, Copy, Debug, Deserialize, Serialize, PartialEq, Eq, PartialOrd, Ord)]
#[serde(rename_all = "snake_case")]
pub enum OutputFallbackKind {
    Photo,
    Video,
    File,
}

impl OutputFallbackKind {
    pub(crate) fn for_media(media: &MediaItem) -> Self {
        match media.kind.as_str() {
            "image" => Self::Photo,
            "video" => Self::Video,
            _ => Self::File,
        }
    }

    pub(crate) fn note(self, count: u32, folder: String) -> OutputFallbackNote {
        let noun = match self {
            Self::Photo => "photo",
            Self::Video => "video",
            Self::File => "file",
        };
        let message = if count == 1 {
            format!("1 {noun} can't be saved next to its original, so it goes to {folder}.")
        } else {
            format!(
                "{count} {noun}s can't be saved next to their originals, so they go to {folder}."
            )
        };
        OutputFallbackNote {
            kind: self,
            count,
            folder,
            message,
        }
    }
}

#[derive(Clone, Debug, Deserialize, Serialize)]
pub struct OutputFallbackNote {
    pub kind: OutputFallbackKind,
    pub count: u32,
    pub folder: String,
    pub message: String,
}

#[derive(Clone, Debug, Deserialize, Serialize)]
pub struct RuntimeStatus {
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub timing_stamps_enabled: bool,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub benchmark: Option<crate::benchmark_speeds::BenchmarkProgress>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub speed_probe: Option<crate::speed_probe::ProbeProgress>,
    #[serde(default)]
    pub speed_revision: u64,
    #[serde(default)]
    pub compare: crate::compare::CompareState,
    #[serde(default)]
    pub comparison_pair: ComparisonPair,
    #[serde(default)]
    pub preview_original: PreviewOriginalRegion,
    #[serde(default)]
    pub video_memory: Option<serde_json::Value>,
    pub worker: String,
    pub active_job_id: String,
    #[serde(default)]
    pub active_batch_job_ids: Vec<String>,
    pub status_title: String,
    pub status_detail: String,
    pub progress: f64,
    pub last_output_path: String,
    pub result_preview_data_url: String,
    #[serde(default)]
    pub comparison_media_id: String,
    #[serde(default)]
    pub comparison_output_path: String,
    #[serde(default)]
    pub comparison_preview_data_url: String,
    #[serde(default)]
    pub comparison_error: String,
    pub download_model_id: String,
    pub download_progress: f64,
    #[serde(default)]
    pub downloads: Vec<ModelDownloadStatus>,
    pub elapsed_seconds: f64,
    pub estimated_remaining_seconds: f64,
    pub throughput: f64,
    pub throughput_unit: String,
    pub active_tile_size: u32,
    pub device_free_memory: u64,
    pub device_allocated_memory: u64,
    pub live_system_ram_available: u64,
    pub live_memory_pressure_percent: f64,
    pub thermal_status: String,
    /// What the engine said about the hardware route during the running job (a check, a
    /// GPU slower than the CPU, a model the NPU does not run). Progress replaces
    /// `status_detail`; this stays until the job ends.
    #[serde(default)]
    pub hardware_note: String,
    /// How the last queue of two or more jobs ended (C19). Set once every job of the queue has
    /// finished; the next Start that begins a new queue clears it.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub queue_summary: Option<QueueSummary>,
    /// The folder picked at the start of this active Ask run, if there was one.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub active_ask_output_directory: Option<String>,
    /// Files sent to the stored folder by the latest successful Start or Add.
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub output_fallbacks: Vec<OutputFallbackNote>,
    /// The engine stopped too often and the host gave up restarting it; `retry_engine`
    /// may start it again. A protocol mismatch or any other failure never sets this.
    #[serde(default)]
    pub engine_retry: bool,
    /// How long a cancelled job may take to stop before the engine is restarted.
    #[serde(default)]
    pub cancel_grace_seconds: u64,
    /// Queued jobs left from before LocalSR closed that this start-up continues.
    #[serde(default)]
    pub resumed_queued_jobs: u32,
    /// Ids of the catalog models that running and waiting jobs name, sorted (C32); filled by
    /// the snapshot, empty and left out when no job waits.
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub models_in_queue: Vec<String>,
    #[serde(default)]
    pub queue_paused: bool,
    #[serde(default)]
    pub frames_processed: u64,
    #[serde(default)]
    pub total_frames: u64,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub can_keep_partial: Option<bool>,
    /// Tiles finished of the running photo stage, for the stop question.
    #[serde(default)]
    pub tiles_completed: u64,
    #[serde(default)]
    pub tiles_total: u64,
    /// Where the running photo job is with its main model: "waiting" (a step before it
    /// runs), "running" or "done" (a step after it runs); "" when the engine does not
    /// say. Only the main model's tiles can be kept, and once it is done, all of it.
    #[serde(default)]
    pub main_model: String,
    /// The running photo job's steps; empty outside a job of two or more steps.
    #[serde(default)]
    pub job_steps: Vec<JobStep>,
    /// Set when a lone photo job with step results ends (S6 keeps its full-size files).
    #[serde(default)]
    pub last_steps: Option<LastSteps>,
    /// The photo jobs whose results are being written, in the order their saves began.
    #[serde(default)]
    pub saving: Vec<SavingResult>,
    /// The preview patch's two variants; present when the engine lists `patch_preview`.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub patches: Option<Patches>,
    /// Suggestions for the selected photo (`autopilot.rs`); absent while they are switched off.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub autopilot: Option<AutopilotPlan>,
    /// The plan line's name of each of `job_steps`, for the status title.
    #[serde(skip)]
    pub job_step_names: Vec<String>,
    /// The folder the running job writes its step files into, when it is asked to.
    #[serde(skip)]
    pub step_files_run: Option<StepFilesRun>,
}

#[derive(Clone, Debug, Deserialize, Serialize)]
pub struct BenchmarkSceneResult {
    pub scene_id: String,
    pub purpose: String,
    pub input_width: u32,
    pub input_height: u32,
    pub output_width: u32,
    pub output_height: u32,
    pub iterations: u32,
    pub median_ms: f64,
    pub p05_ms: f64,
    pub p95_ms: f64,
    pub cv_percent: Option<f64>,
    pub megapixels_per_second: f64,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub seconds_per_input_mp: Option<f64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub encode_ms: Option<f64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub preview: Option<serde_json::Value>,
}

#[derive(Clone, Debug, Deserialize, Serialize)]
pub struct BenchmarkDeviceResult {
    #[serde(default)]
    pub completed_at_unix: u64,
    pub device: String,
    pub device_type: String,
    pub device_name: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub preset: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub model_id: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub model_name: Option<String>,
    pub thermal_state: String,
    pub warmup_iterations: u32,
    #[serde(default)]
    pub peak_memory_bytes: Option<u64>,
    #[serde(default)]
    pub peak_device_memory_bytes: Option<u64>,
    pub stable: bool,
    pub cv_percent: Option<f64>,
    #[serde(default)]
    pub score: f64,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub seconds_per_input_mp: Option<f64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub matched_cpu: Option<bool>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub psnr_db: Option<f64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub status: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub status_note: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub recommended: Option<bool>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub device_slot: Option<u32>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub part_score: Option<u32>,
    pub scenes: Vec<BenchmarkSceneResult>,
}

#[derive(Clone, Debug, Default, Deserialize, Serialize, PartialEq, Eq)]
pub struct BenchmarkScores {
    #[serde(default)]
    pub overall: Option<u32>,
    #[serde(default)]
    pub cpu: Option<u32>,
    #[serde(default)]
    pub gpu: Option<u32>,
    #[serde(default)]
    pub npu: Option<u32>,
}

#[derive(Clone, Debug, Deserialize, Serialize)]
pub struct CpuThreadBenchmark {
    pub physical_cores: u32,
    pub logical_cores: u32,
    pub recommended_threads: u32,
    #[serde(default)]
    pub tested: bool,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub physical_seconds_per_input_mp: Option<f64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub logical_seconds_per_input_mp: Option<f64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub model_id: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub model_name: Option<String>,
}

#[derive(Clone, Debug, Deserialize, Serialize)]
pub struct MissingPresetModel {
    pub preset: String,
    pub preset_label: String,
    pub model_id: String,
    pub model_name: String,
}

#[derive(Clone, Debug, Deserialize, Serialize)]
pub struct BenchmarkedModelSummary {
    pub preset: String,
    pub preset_label: String,
    pub model_id: String,
    pub model_name: String,
    pub scale: u32,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub recommended_device: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub recommended_device_name: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub recommended_seconds_per_input_mp: Option<f64>,
}

#[derive(Clone, Debug, Deserialize, Serialize)]
pub struct BenchmarkResult {
    pub workload_version: String,
    pub backend: String,
    pub device: String,
    pub model_id: String,
    pub model_name: String,
    pub scale: u32,
    pub input_width: u32,
    pub input_height: u32,
    pub warmup_count: u32,
    pub measured_frame_count: u32,
    pub median_inference_ms: f64,
    pub p95_inference_ms: f64,
    pub end_to_end_fps: f64,
    pub processed_megapixels_per_second: f64,
    pub total_elapsed_seconds: f64,
    pub peak_memory_bytes: Option<u64>,
    pub score: f64,
    // ---- LocalSR Benchmark v2 (localsr-benchmark-v2) ----
    // v2 results are multi-device/multi-scene payloads. The v1 fields above
    // stay mandatory so an old saved result keeps deserializing; v2 fills
    // them with the fastest accelerator's headline scene for continuity.
    #[serde(default)]
    pub device_results: Vec<BenchmarkDeviceResult>,
    /// Most recent completed run per device, from this same workload version.
    #[serde(default)]
    pub device_history: Vec<BenchmarkDeviceResult>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub system_score: Option<f64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub cpu_score: Option<f64>,
    #[serde(default)]
    pub stable: bool,
    #[serde(default)]
    pub cv_percent: Option<f64>,
    #[serde(default)]
    pub result_elapsed_seconds: f64,
    #[serde(default)]
    pub thermal_state: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub reference_label: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub reference_ratio: Option<f64>,
    // ---- LocalSR Benchmark v3 (localsr-benchmark-v3) ----
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub recommended_device: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub recommended_device_name: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub recommended_device_seconds_per_input_mp: Option<f64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub recommended_cpu_threads: Option<u32>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub cpu_threads: Option<CpuThreadBenchmark>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub cpu_avx2: Option<bool>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub cpu_memory_format: Option<String>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub missing_presets: Vec<MissingPresetModel>,
    #[serde(default)]
    pub completed_at_unix: u64,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub benchmarked_models: Vec<BenchmarkedModelSummary>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub model_speeds: Vec<crate::speeds::ModelSpeedMeasurement>,
    // ---- LocalSR Benchmark v4 (localsr-benchmark-v4) ----
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub workload_check: Option<String>,
    /// benchmark_v4_spec.spec_digest() of the engine that ran it; uploaded, pinned by the server.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub spec_digest: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub scores: Option<BenchmarkScores>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub sweep_revision: Option<u32>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub golden_delta: Option<BTreeMap<String, f64>>,
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub gpu_only: bool,
}

impl BenchmarkResult {
    pub fn is_v2(&self) -> bool {
        self.workload_version.starts_with("localsr-benchmark-v2")
    }

    pub fn is_v3(&self) -> bool {
        self.workload_version.starts_with("localsr-benchmark-v3")
    }

    pub fn is_v4(&self) -> bool {
        self.workload_version.starts_with("localsr-benchmark-v4")
    }

    pub fn retain_device_scores(&mut self, previous: Option<&Self>, completed_at: u64) {
        self.completed_at_unix = completed_at;
        if self.is_v3() || self.is_v4() {
            for device in &mut self.device_results {
                device.completed_at_unix = completed_at;
            }
            self.device_history = self.device_results.clone();
            return;
        }
        let mut history = previous
            .filter(|old| old.workload_version == self.workload_version)
            .map(|old| {
                if old.device_history.is_empty() {
                    old.device_results.clone()
                } else {
                    old.device_history.clone()
                }
            })
            .unwrap_or_default();
        for device in &mut self.device_results {
            device.completed_at_unix = completed_at;
            history.retain(|old| old.device != device.device);
            history.push(device.clone());
        }
        history.sort_by(|a, b| a.device.cmp(&b.device));
        self.device_history = history;
    }
}

impl RuntimeStatus {
    /// Makes `id` the running job or benchmark; the route note belonged to the one before.
    pub fn begin_active_job(&mut self, id: String) {
        if self.active_job_id != id {
            self.frames_processed = 0;
            self.total_frames = 0;
            // Handing over within the same batch keeps the batch's partial-save capability.
            if !self.active_batch_job_ids.iter().any(|member| member == &id) {
                self.can_keep_partial = None;
            }
            self.tiles_completed = 0;
            self.tiles_total = 0;
            self.main_model.clear();
        }
        self.active_job_id = id;
        self.hardware_note.clear();
    }

    /// Ends or abandons the running job, whatever ended it (its own message, a failed
    /// send, a killed or crashed engine), and returns its id. Its route note goes with it.
    pub fn take_active_job(&mut self) -> String {
        self.hardware_note.clear();
        self.frames_processed = 0;
        self.total_frames = 0;
        self.can_keep_partial = None;
        self.tiles_completed = 0;
        self.tiles_total = 0;
        self.main_model.clear();
        self.benchmark = None;
        std::mem::take(&mut self.active_job_id)
    }

    /// Ends the steps of the job that ran; returns the step pictures for the caller to
    /// release from the preview folder.
    pub fn take_job_steps(&mut self) -> Vec<String> {
        self.job_step_names.clear();
        std::mem::take(&mut self.job_steps)
            .into_iter()
            .map(|step| step.preview_url)
            .filter(|url| !url.is_empty())
            .collect()
    }

    /// Ends every save the engine was making (it stopped or was stopped); returns their
    /// pictures for the caller to release from the preview folder.
    pub fn take_saving(&mut self) -> Vec<String> {
        std::mem::take(&mut self.saving)
            .into_iter()
            .map(|entry| entry.preview_url)
            .filter(|url| !url.is_empty())
            .collect()
    }
}

impl Default for RuntimeStatus {
    fn default() -> Self {
        Self {
            timing_stamps_enabled: false,
            benchmark: None,
            speed_probe: None,
            speed_revision: 0,
            compare: crate::compare::CompareState::default(),
            comparison_pair: ComparisonPair::default(),
            preview_original: PreviewOriginalRegion::default(),
            worker: "starting".into(),
            active_job_id: String::new(),
            active_batch_job_ids: Vec::new(),
            status_title: "Starting".into(),
            status_detail: "Opening the isolated inference engine.".into(),
            progress: 0.0,
            last_output_path: String::new(),
            result_preview_data_url: String::new(),
            comparison_media_id: String::new(),
            comparison_output_path: String::new(),
            comparison_preview_data_url: String::new(),
            comparison_error: String::new(),
            download_model_id: String::new(),
            download_progress: 0.0,
            downloads: Vec::new(),
            elapsed_seconds: 0.0,
            estimated_remaining_seconds: 0.0,
            throughput: 0.0,
            throughput_unit: String::new(),
            active_tile_size: 0,
            video_memory: None,
            device_free_memory: 0,
            device_allocated_memory: 0,
            live_system_ram_available: 0,
            live_memory_pressure_percent: 0.0,
            thermal_status: "Not exposed by this backend".into(),
            hardware_note: String::new(),
            queue_summary: None,
            active_ask_output_directory: None,
            output_fallbacks: Vec::new(),
            engine_retry: false,
            cancel_grace_seconds: 0,
            resumed_queued_jobs: 0,
            models_in_queue: Vec::new(),
            queue_paused: false,
            frames_processed: 0,
            total_frames: 0,
            can_keep_partial: None,
            tiles_completed: 0,
            tiles_total: 0,
            main_model: String::new(),
            job_steps: Vec::new(),
            last_steps: None,
            saving: Vec::new(),
            patches: None,
            autopilot: None,
            job_step_names: Vec::new(),
            step_files_run: None,
        }
    }
}

/// The two saved results the preview compares. The host numbers each request;
/// a worker answer updates a slot only when its slot, generation and target
/// match, so a late answer for an earlier pair or media is dropped.
#[derive(Clone, Debug, Default, Deserialize, Serialize, PartialEq)]
pub struct ComparisonPair {
    pub media_id: String,
    pub generation: u64,
    pub showing: ComparisonSlot,
    pub against: ComparisonSlot,
    #[serde(skip)]
    pub region_request_id: u64,
}

impl ComparisonPair {
    /// Clears the shown pair while keeping `generation` monotonic for the worker's preview gate.
    pub fn clear(&mut self) -> Self {
        let generation = self.generation;
        std::mem::replace(
            self,
            Self {
                generation,
                ..Default::default()
            },
        )
    }
}

/// Full-resolution crop state for the Original layer in the main preview.
#[derive(Clone, Debug, Default, Deserialize, Serialize, PartialEq, Eq)]
pub struct PreviewOriginalRegion {
    pub media_id: String,
    #[serde(skip)]
    pub generation: u64,
    #[serde(default)]
    pub region: Option<crate::compare::RegionResult>,
    #[serde(skip)]
    pub requested_region: Option<crate::compare::Region>,
    #[serde(skip)]
    pub path: String,
    #[serde(skip)]
    pub file: Option<crate::compare::FileIdentity>,
    #[serde(skip)]
    pub request_id: u64,
}

impl PreviewOriginalRegion {
    pub fn clear(&mut self) -> Self {
        let generation = self.generation;
        std::mem::replace(
            self,
            Self {
                generation,
                ..Default::default()
            },
        )
    }
}

/// One side of the pair. The Original is drawn from the probe thumbnail the
/// media already carries, so its slot holds only the target and dimensions.
#[derive(Clone, Debug, Default, Deserialize, Serialize, PartialEq)]
pub struct ComparisonSlot {
    /// "original" or a job id.
    pub target_id: String,
    #[serde(skip)]
    pub output_path: String,
    pub preview_data_url: String,
    pub error: String,
    /// The saved file's dimensions, and the bounded preview's.
    pub width: u32,
    pub height: u32,
    pub preview_width: u32,
    pub preview_height: u32,
    #[serde(default)]
    pub region: Option<crate::compare::RegionResult>,
    #[serde(skip)]
    pub requested_region: Option<crate::compare::Region>,
    #[serde(skip)]
    pub file: Option<crate::compare::FileIdentity>,
}

#[derive(Clone, Debug, Default, Deserialize, Serialize, PartialEq, Eq)]
pub struct InstalledEngine {
    pub id: String,
    pub backend: String,
    pub bundled: bool,
    pub active: bool,
    pub path: String,
    pub needs_reinstall: bool,
    /// Installed by an earlier version and kept as it is until its signed file list is
    /// fetched or imported (`updates::engine_awaits_file_list`); not started until then.
    #[serde(default)]
    pub awaiting_file_list: bool,
    /// Why the last read of the update feed did not give it its list, while it waits.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub file_list_error: Option<String>,
    /// A waiting engine `active-engine.txt` names: kept (Remove refuses it) until it has its
    /// list or another engine is chosen.
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub selected: bool,
}

impl InstalledEngine {
    /// Whether the engine can be chosen and run now.
    pub fn usable(&self) -> bool {
        !self.needs_reinstall && !self.awaiting_file_list
    }
}

#[derive(Clone, Debug, Default, Deserialize, Serialize, PartialEq, Eq)]
pub struct EngineRecommendation {
    pub backend: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub adapter_name: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub cuda_unavailable_reason: Option<String>,
}

impl EngineRecommendation {
    pub(crate) fn cuda_fallback(&self) -> Option<&str> {
        self.cuda_unavailable_reason
            .as_ref()
            .map(|_| self.backend.as_str())
    }
}

/// Whether an NVIDIA engine may not run here, given the recommendation's fallback: with
/// the main CUDA engine ruled out, only the engine recommended instead runs. That is the
/// CUDA 12 (Legacy) engine on the Pascal and Volta cards its edition runs, so it stays
/// allowed then; and it is ruled out with the main one everywhere else.
pub(crate) fn nvidia_backend_blocked(backend: &str, cuda_fallback: Option<&str>) -> bool {
    matches!(backend, "cuda" | "cuda12")
        && cuda_fallback.is_some_and(|fallback| fallback != backend)
}

#[derive(Clone, Debug, Default, Deserialize, Serialize, PartialEq, Eq)]
pub struct EngineCatalogEntry {
    pub backend: String,
    pub engine_id: String,
    pub version: String,
    pub size: u64,
    pub manifest_url: String,
    pub parts_count: usize,
    pub installed: bool,
    pub active: bool,
}

#[derive(Clone, Debug, Default, Deserialize, Serialize, PartialEq, Eq)]
pub struct EngineDownloadStatus {
    pub stage: String,
    pub backend: String,
    pub engine_id: String,
    pub downloaded: u64,
    pub total: u64,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub error: Option<String>,
}

#[derive(Clone, Debug, Default, Deserialize, Serialize, PartialEq, Eq)]
pub struct MlxComponentSnapshot {
    pub installed: bool,
    pub available: bool,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub component_id: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub version: Option<String>,
    pub size: u64,
    pub stage: String,
    pub downloaded: u64,
    pub total: u64,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub error: Option<String>,
}

#[derive(Clone, Debug, Default, Deserialize, Serialize, PartialEq, Eq)]
pub struct EngineManagerSnapshot {
    pub supported: bool,
    pub managed_by_store: bool,
    pub configured: bool,
    pub active_backend: String,
    pub active_engine_id: String,
    pub bundled_backend: String,
    pub installed: Vec<InstalledEngine>,
    pub recommendation: EngineRecommendation,
    pub catalog: Vec<EngineCatalogEntry>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub catalog_error: Option<String>,
    pub download: EngineDownloadStatus,
    /// The graphics engine a portable copy's data folder brought from another version of
    /// LocalSR: the window offers this version's engine of that kind until it is installed
    /// or the offer is turned down (`engine_manager::note_engine_after_move`).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub offer_after_move: Option<String>,
    /// On-demand macOS arm64 MLX runtime component state (FIX-PLAN P6).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub mlx_component: Option<MlxComponentSnapshot>,
}

/// About dialog text for Windows and Linux, shared with macOS's About panel (C21).
#[derive(Clone, Debug, Deserialize, Serialize, PartialEq, Eq)]
pub struct AboutInfo {
    pub version: String,
    pub licence_line: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub portable_line: Option<String>,
}

/// Build architecture, Labs build marker (`LOCALSR_BUILD_LABS`), emulation flag (Windows ARM64
/// or macOS Rosetta via `sysctl.proc_translated`), and optional edition identifier (C25, L3).
#[derive(Clone, Debug, Deserialize, Serialize, PartialEq, Eq)]
pub struct BuildInfo {
    pub arch: String,
    pub labs: bool,
    pub emulated: bool,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub edition: Option<String>,
}

impl BuildInfo {
    pub fn current() -> Self {
        Self::from_target(
            std::env::consts::OS,
            std::env::consts::ARCH,
            option_env!("LOCALSR_BUILD_LABS"),
            option_env!("LOCALSR_UPDATE_BACKEND"),
            build_emulated(),
        )
    }

    pub(crate) fn from_target(
        rust_os: &str,
        rust_arch: &str,
        labs_env: Option<&str>,
        backend_env: Option<&str>,
        emulated: bool,
    ) -> Self {
        let arch = match rust_arch {
            "aarch64" => "arm64",
            "x86_64" => "x64",
            other => other,
        };
        let labs = labs_env.is_some_and(|v| {
            matches!(v.trim().to_ascii_lowercase().as_str(), "1" | "true" | "yes")
        });
        let backend = backend_env.map(|v| v.trim().to_ascii_lowercase());
        let edition = match (rust_os, rust_arch, labs, backend.as_deref()) {
            ("macos", "x86_64", _, _) => Some("macos-intel".into()),
            ("windows", "aarch64", true, _) => Some("windows-arm".into()),
            ("linux", "x86_64", true, Some("xpu")) => Some("linux-xpu".into()),
            ("windows", "x86_64", true, Some("xpu")) => Some("windows-xpu".into()),
            _ => None,
        };
        Self {
            arch: arch.into(),
            labs,
            emulated,
            edition,
        }
    }

    /// Whether this binary is the Intel Mac (macOS x86_64) Labs edition.
    pub(crate) fn is_intel_mac(&self) -> bool {
        self.edition.as_deref() == Some("macos-intel")
    }

    /// The Intel Mac edition runs on the processor only (PyTorch 2.2 MPS is untested on AMD Macs).
    pub(crate) fn allows_mps(&self) -> bool {
        !self.is_intel_mac()
    }

    /// PyTorch 2.2 on Intel Mac stays below the CVE-2025-32434 fix (2.6.0), so the approval path
    /// for unverified pickle checkpoints (.pth/.pt/.ckpt) is disabled on that edition.
    pub(crate) fn allows_unverified_checkpoint_approval(&self) -> bool {
        !self.is_intel_mac()
    }
}

/// Returns true when an x86_64 macOS build runs under Rosetta 2 on Apple silicon
/// (`sysctl.proc_translated == 1`).
#[cfg(any(target_os = "macos", test))]
pub(crate) fn is_macos_rosetta_emulated(rust_arch: &str, proc_translated: Option<i32>) -> bool {
    rust_arch == "x86_64" && proc_translated == Some(1)
}

#[cfg(target_os = "macos")]
fn macos_rosetta_emulated() -> bool {
    use std::ffi::{c_char, c_int, c_void};

    extern "C" {
        fn sysctlbyname(
            name: *const c_char,
            oldp: *mut c_void,
            oldlenp: *mut usize,
            newp: *mut c_void,
            newlen: usize,
        ) -> c_int;
    }

    let mut translated: c_int = 0;
    let mut size = std::mem::size_of::<c_int>();
    let ret = unsafe {
        sysctlbyname(
            c"sysctl.proc_translated".as_ptr(),
            (&mut translated as *mut c_int).cast(),
            &mut size,
            std::ptr::null_mut(),
            0,
        )
    };
    let value = if ret == 0 && size == std::mem::size_of::<c_int>() {
        Some(translated)
    } else {
        None
    };
    is_macos_rosetta_emulated(std::env::consts::ARCH, value)
}

/// Returns true when an x64 build runs under Windows on ARM64 emulation (IMAGE_FILE_MACHINE_ARM64 = 0xAA64).
#[cfg(any(target_os = "windows", test))]
pub(crate) fn is_arm64_emulated(rust_arch: &str, native_machine: Option<u16>) -> bool {
    const IMAGE_FILE_MACHINE_ARM64: u16 = 0xAA64;
    rust_arch == "x86_64" && native_machine == Some(IMAGE_FILE_MACHINE_ARM64)
}

#[cfg(target_os = "windows")]
fn build_emulated() -> bool {
    use std::ffi::c_void;

    type IsWow64Process2Fn = unsafe extern "system" fn(*mut c_void, *mut u16, *mut u16) -> i32;

    extern "system" {
        fn GetCurrentProcess() -> *mut c_void;
        fn GetModuleHandleA(lp_module_name: *const u8) -> *mut c_void;
        fn GetProcAddress(h_module: *mut c_void, lp_proc_name: *const u8) -> *const c_void;
    }

    let native_machine = unsafe {
        let kernel32 = GetModuleHandleA(c"kernel32.dll".as_ptr().cast());
        if kernel32.is_null() {
            None
        } else {
            let proc = GetProcAddress(kernel32, c"IsWow64Process2".as_ptr().cast());
            if proc.is_null() {
                None
            } else {
                let func: IsWow64Process2Fn = std::mem::transmute(proc);
                let mut process_machine: u16 = 0;
                let mut native: u16 = 0;
                if func(GetCurrentProcess(), &mut process_machine, &mut native) != 0 {
                    Some(native)
                } else {
                    None
                }
            }
        }
    };
    is_arm64_emulated(std::env::consts::ARCH, native_machine)
}

#[cfg(target_os = "macos")]
fn build_emulated() -> bool {
    macos_rosetta_emulated()
}

#[cfg(not(any(target_os = "windows", target_os = "macos")))]
fn build_emulated() -> bool {
    false
}

#[derive(Clone, Debug, Deserialize, Serialize)]
pub struct AppSnapshot {
    pub app_version: String,
    pub protocol_version: u32,
    pub catalog: CatalogManifest,
    pub media: Vec<MediaItem>,
    pub jobs: Vec<JobRecord>,
    pub settings: UiSettings,
    pub recipes: Vec<Recipe>,
    pub capabilities: CapabilityInfo,
    pub engine: Option<EngineInfo>,
    pub runtime: RuntimeStatus,
    pub latest_benchmark: Option<BenchmarkResult>,
    pub edit: crate::editing::EditSetup,
    #[serde(default)]
    pub default_model_directory: String,
    #[serde(default)]
    pub model_directory_missing: bool,
    /// Installed catalog files that are one file on disk under several family folders (a
    /// hard link, `shared_files`): `family/filename` to the file's SHA-256. The window counts
    /// each such file once in the size it shows for the installed models.
    #[serde(default, skip_serializing_if = "std::collections::HashMap::is_empty")]
    pub shared_model_files: std::collections::HashMap<String, String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub gpu_download_notice: Option<String>,
    #[serde(default)]
    pub linux_menu_offer: bool,
    #[serde(default)]
    pub linux_menu_installed: bool,
    #[serde(default)]
    pub linux_menu_available: bool,
    #[serde(default)]
    pub engines: EngineManagerSnapshot,
    /// A portable copy: its data folder beside the app, the folder's name and the free
    /// space on its drive. Null for an installed copy.
    #[serde(default)]
    pub portable: Option<crate::portable_copy::PortableInfo>,
    /// About dialog copy for Windows and Linux (C21).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub about: Option<AboutInfo>,
    /// Build architecture, Labs marker, and Windows ARM emulation flag (C25).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub build: Option<BuildInfo>,
}

#[derive(Clone, Debug, Default, Deserialize)]
pub struct StartBenchmarkInput {
    #[serde(default)]
    pub model_speeds: Option<bool>,
    #[serde(default)]
    pub kandinsky: Option<bool>,
    #[serde(default)]
    pub device: Option<String>,
    #[serde(default)]
    pub gpu_only: Option<bool>,
}

#[derive(Clone, Debug, Serialize)]
pub struct VideoComparisonSources {
    pub playback_note: String,
    pub original_path: String,
    pub enhanced_path: String,
    pub original_url: Option<String>,
    pub enhanced_url: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub combined: Option<CompareVideoSources>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub window_start: Option<f64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub full_duration: Option<f64>,
}

#[derive(Clone, Debug, Serialize)]
pub struct CompareVideoSlot {
    pub x: u32,
    pub y: u32,
    pub width: u32,
    pub height: u32,
    pub fps: f64,
    pub duration: f64,
    pub frames: u64,
    pub audio_path: String,
    pub audio_url: Option<String>,
}

#[derive(Clone, Debug, Serialize)]
pub struct CompareVideoSources {
    pub playback_note: String,
    pub video_path: String,
    pub video_url: Option<String>,
    pub width: u32,
    pub height: u32,
    pub duration: f64,
    /// A playback window: where it starts on the shared timeline, and that timeline's length.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub window_start: Option<f64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub full_duration: Option<f64>,
    pub slots: Vec<CompareVideoSlot>,
}

/// A part of one video, in frames of the source: `start_frame` is the first frame and
/// `end_frame` the one after the last (end exclusive).
#[derive(Clone, Copy, Debug, Deserialize, Serialize, PartialEq, Eq)]
pub struct VideoRange {
    pub start_frame: u64,
    pub end_frame: u64,
}

#[derive(Clone, Debug, Deserialize, Serialize, PartialEq)]
pub struct StartBatchInput {
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub append: bool,
    /// Host-only: "Try others…" names each output after its model. The UI
    /// cannot set it, so Start, Finder and the CLI keep their names.
    #[serde(skip)]
    pub name_by_model: bool,
    /// The quality, content and recipe the plan card showed, kept with the job
    /// (`jobs.ui_json`) and never sent to the worker.
    #[serde(default)]
    pub ui: Option<crate::results::ResultUi>,
    pub media_ids: Vec<String>,
    /// The launches whose own automatic start this is (`LaunchIntent::launch_id`): only
    /// such a start sends files to the output folders those launches asked for.
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub launch_ids: Vec<String>,
    pub batch_mode: bool,
    pub task: String,
    #[serde(default = "default_video_task")]
    pub video_task: String,
    pub model_id: String,
    pub video_model_id: String,
    pub fix_stages: Vec<FixStageSelection>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub step_stages: Vec<StepStageSelection>,
    /// The main model's stage parameters (`UiSettings::primary_params`).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub primary_params: Option<serde_json::Map<String, serde_json::Value>>,
    pub custom_model_path: String,
    pub output_directory: String,
    /// The native picker result for this idle Ask start. Appends need no picker.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub ask_output_directory: Option<String>,
    pub output_format: String,
    #[serde(default = "default_output_bit_depth")]
    pub output_bit_depth: u8,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub photo_bit_depth: Option<String>,
    #[serde(default = "default_fits_stretch")]
    pub fits_stretch: String,
    pub output_scale: u32,
    /// The photo's output size (`UiSettings::target_size`); photos only, and then the engine
    /// is sent this instead of `output_scale`.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub target_size: Option<crate::target_size::TargetSizeSetting>,
    pub preserve_metadata: bool,
    pub jpeg_quality: u32,
    pub device: String,
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub automatic_device: bool,
    pub tile_size: u32,
    pub halo: u32,
    pub precision: String,
    pub safe_memory: bool,
    pub deflicker: bool,
    pub deflicker_window: u32,
    pub video_container: String,
    #[serde(default = "default_video_codec")]
    pub video_codec: String,
    #[serde(default = "default_video_bit_depth")]
    pub video_bit_depth: u8,
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub video_av1_film_grain: bool,
    #[serde(default)]
    pub external_ffmpeg_path: String,
    #[serde(default = "default_hdr_mode")]
    pub video_hdr_mode: String,
    #[serde(default)]
    pub video_target_resolution: u32,
    #[serde(default = "default_true")]
    pub video_low_memory: bool,
    pub video_crf: u32,
    #[serde(default = "default_true")]
    pub neural_engine: bool,
    /// Faster or Finest (`UiSettings::speed_mode`); the window leaves Balanced out.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub speed_mode: Option<String>,
    pub enable_live_preview: bool,
    pub allow_unsafe_pickle_model: bool,
    #[serde(default = "default_interpolation")]
    pub video_interpolation: String,
    #[serde(default = "default_interpolation_order")]
    pub video_interpolation_order: String,
    #[serde(default)]
    pub video_slow_motion: bool,
    #[serde(default)]
    pub video_clean_audio: bool,
    #[serde(default)]
    pub video_audio_model: String,
    /// Run only this part of the single video chosen. The result is a short clip in LocalSR's
    /// cache, not in the output folder (`commands::start_jobs_checked`).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub video_range: Option<VideoRange>,
}

#[derive(Clone, Debug, Deserialize, Serialize)]
pub struct WorkerEnvelope {
    #[serde(rename = "type")]
    pub message_type: String,
    #[serde(default)]
    pub data: serde_json::Value,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Deserialize, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum TrashCode {
    Moved,
    Deleted,
    Missing,
    NoTrash,
    InUse,
    Blocked,
}

#[derive(Clone, Debug, PartialEq, Eq, Deserialize, Serialize)]
pub struct TrashResult {
    pub code: TrashCode,
}

#[derive(Clone, Debug, PartialEq, Eq, Deserialize, Serialize)]
pub struct TrashAllResult {
    pub moved: u64,
    #[serde(default)]
    pub deleted: u64,
    pub stayed: u64,
}

fn preset_eligible_default() -> bool {
    true
}

#[cfg(test)]
impl BuildInfo {
    pub(crate) fn from_parts(rust_arch: &str, labs_env: Option<&str>, emulated: bool) -> Self {
        Self::from_target(
            std::env::consts::OS,
            rust_arch,
            labs_env,
            option_env!("LOCALSR_UPDATE_BACKEND"),
            emulated,
        )
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_devices_speed_effects_reach_the_window_and_stay_absent_from_an_older_engine() {
        let reported = serde_json::json!({
            "id": "cuda:0", "type": "cuda", "name": "NVIDIA L4 (CUDA)",
            "total_memory": 1, "free_memory": 1, "supports_fp16": true,
            "recommended_tile_sizes": [256],
            "speed_modes": {"faster": false, "finest": true},
        });
        let device: DeviceInfo = serde_json::from_value(reported).unwrap();
        assert_eq!(
            device.speed_modes,
            Some(SpeedModeEffects {
                faster: false,
                finest: true
            })
        );
        let sent = serde_json::to_value(&device).unwrap();
        assert_eq!(
            sent["speed_modes"],
            serde_json::json!({"faster": false, "finest": true})
        );

        let older: DeviceInfo = serde_json::from_value(serde_json::json!({
            "id": "cpu", "type": "cpu", "name": "CPU", "total_memory": 1, "free_memory": 1,
            "supports_fp16": false, "recommended_tile_sizes": [256],
        }))
        .unwrap();
        assert_eq!(older.speed_modes, None);
        assert!(serde_json::to_value(&older)
            .unwrap()
            .get("speed_modes")
            .is_none());
    }

    #[test]
    fn catalog_models_without_the_preset_flag_stay_preset_eligible() {
        let catalog: serde_json::Value =
            serde_json::from_str(include_str!("../resources/model-catalog.json")).unwrap();
        let mut coming_soon_count = 0usize;
        for entry in catalog["models"].as_array().unwrap() {
            let model: CatalogModel = serde_json::from_value(entry.clone()).unwrap();
            if model.is_coming_soon() {
                coming_soon_count += 1;
                assert!(!model.preset_eligible, "{}", model.model_id);
                assert!(!model.automated_download_allowed, "{}", model.model_id);
            }
            let excluded = model.is_coming_soon()
                || model.model_id.contains("dat2")
                || model.model_id == "birefnet_general"
                || model.model_id == "migan"
                || model.model_id == "cidnet_lowlight"
                || model.model_id == "localsr_faces_x1"
                || model.model_id == "localsr_diagnosis_v2"
                || model.model_id == "localsr_anime_x4_v1"
                || model.model_id == "localsr_illustration_x4_v1"
                || model.model_id == "nafnet_reds_deblur"
                || model.model_id.starts_with("rawdenoise_treenet");
            assert_eq!(model.preset_eligible, !excluded, "{}", model.model_id);
            let mut older = entry.clone();
            older.as_object_mut().unwrap().remove("preset_eligible");
            older.as_object_mut().unwrap().remove("availability");
            older.as_object_mut().unwrap().remove("expected_size_bytes");
            let older: CatalogModel = serde_json::from_value(older).unwrap();
            assert!(older.preset_eligible, "{}", model.model_id);
            assert!(!older.is_coming_soon(), "{}", model.model_id);
            assert_eq!(older.expected_size_bytes, None, "{}", model.model_id);
        }
        assert!(coming_soon_count > 0);
    }

    #[test]
    fn older_catalog_entries_without_availability_or_architecture_deserialize_as_available() {
        let catalog: serde_json::Value =
            serde_json::from_str(include_str!("../resources/model-catalog.json")).unwrap();
        let mut video_entry = catalog["video_models"][0].clone();
        let obj = video_entry.as_object_mut().unwrap();
        obj.remove("availability");
        obj.remove("expected_size_bytes");
        obj.remove("architecture");
        let parsed: CatalogVideoModel = serde_json::from_value(video_entry).unwrap();
        assert!(!parsed.is_coming_soon());
        assert_eq!(parsed.expected_size_bytes, None);
        assert_eq!(parsed.architecture, "");
    }

    #[test]
    fn video_interpolation_and_audio_models_deserialize_attribution_and_defaults() {
        let catalog: serde_json::Value =
            serde_json::from_str(include_str!("../resources/model-catalog.json")).unwrap();
        for section in ["video_models", "interpolation_models", "audio_models"] {
            let entries = catalog[section].as_array().unwrap();
            assert!(!entries.is_empty(), "{section} must not be empty");
            for entry in entries {
                let model: CatalogVideoModel = serde_json::from_value(entry.clone()).unwrap();
                assert!(!model.author.is_empty(), "{}", model.model_id);
                assert!(
                    model.source_url.starts_with("https://"),
                    "{}",
                    model.model_id
                );
                assert!(!model.license_name.is_empty(), "{}", model.model_id);
                assert!(
                    model.license_url.starts_with("https://"),
                    "{}",
                    model.model_id
                );
                assert_eq!(
                    model.attribution_required,
                    !matches!(model.license_name.as_str(), "MIT" | "MIT OR Apache-2.0"),
                    "{}",
                    model.model_id
                );

                let mut minimal = entry.clone();
                let obj = minimal.as_object_mut().unwrap();
                for key in [
                    "author",
                    "source_url",
                    "license_name",
                    "license_url",
                    "commercial_use_allowed",
                    "automated_download_allowed",
                    "redistribution_allowed",
                    "attribution_required",
                    "terms_acceptance_required",
                ] {
                    obj.remove(key);
                }
                let fallback: CatalogVideoModel = serde_json::from_value(minimal).unwrap();
                assert_eq!(fallback.author, "");
                assert!(!fallback.attribution_required);
                assert!(!fallback.redistribution_allowed);
            }
        }
    }

    #[test]
    fn v1_benchmark_results_keep_deserializing_after_v2_fields_were_added() {
        let legacy = serde_json::json!({
            "workload_version": "localsr-benchmark-v1",
            "backend": "mps",
            "device": "mps",
            "model_id": "span_photo_x4",
            "model_name": "Quick",
            "scale": 4,
            "input_width": 128,
            "input_height": 128,
            "warmup_count": 1,
            "measured_frame_count": 5,
            "median_inference_ms": 40.0,
            "p95_inference_ms": 48.0,
            "end_to_end_fps": 25.0,
            "processed_megapixels_per_second": 0.4096,
            "total_elapsed_seconds": 0.2,
            "peak_memory_bytes": 1234,
            "score": 409.6
        });
        let result: BenchmarkResult = serde_json::from_value(legacy).unwrap();
        assert!(!result.is_v2());
        assert_eq!(result.score, 409.6);
        assert!(result.device_results.is_empty());
        assert!(!result.stable);
    }

    #[test]
    fn v2_benchmark_results_carry_the_full_device_table() {
        let scene = serde_json::json!({
            "scene_id": "s1-classroom",
            "purpose": "compute",
            "input_width": 512,
            "input_height": 512,
            "output_width": 2048,
            "output_height": 2048,
            "iterations": 9,
            "median_ms": 400.0,
            "p05_ms": 390.0,
            "p95_ms": 430.0,
            "cv_percent": 3.1,
            "megapixels_per_second": 1.28,
            "encode_ms": null
        });
        let device = serde_json::json!({
            "device": "mps",
            "device_type": "mps",
            "device_name": "Apple GPU (Metal)",
            "thermal_state": "nominal",
            "warmup_iterations": 6,
            "peak_memory_bytes": 8_000_000,
            "peak_device_memory_bytes": 4_000_000,
            "stable": true,
            "cv_percent": 3.1,
            "score": 1.28,
            "scenes": [scene]
        });
        let mut v2 = serde_json::json!({
            "workload_version": "localsr-benchmark-v2",
            "backend": "mps",
            "device": "mps",
            "model_id": "span_photo_x4",
            "model_name": "Quick",
            "scale": 4,
            "input_width": 512,
            "input_height": 512,
            "warmup_count": 6,
            "measured_frame_count": 15,
            "median_inference_ms": 400.0,
            "p95_inference_ms": 430.0,
            "end_to_end_fps": 2.5,
            "processed_megapixels_per_second": 0.2621,
            "total_elapsed_seconds": 180.0,
            "peak_memory_bytes": 8_000_000,
            "score": 1.41,
            "system_score": 1.41,
            "cpu_score": 0.06,
            "stable": true,
            "cv_percent": 3.1,
            "result_elapsed_seconds": 180.0,
            "thermal_state": "nominal",
            "reference_label": "Apple M1 (8-core GPU)",
            "reference_ratio": 1.08
        });
        v2["device_results"] = serde_json::Value::Array(vec![device]);
        let result: BenchmarkResult = serde_json::from_value(v2).unwrap();
        assert!(result.is_v2());
        assert_eq!(result.device_results.len(), 1);
        assert_eq!(result.device_results[0].scenes[0].scene_id, "s1-classroom");
        assert_eq!(result.device_results[0].scenes[0].encode_ms, None);
        assert_eq!(result.system_score, Some(1.41));
        assert_eq!(result.cpu_score, Some(0.06));
        assert_eq!(
            result.reference_label.as_deref(),
            Some("Apple M1 (8-core GPU)")
        );
        assert_eq!(result.reference_ratio, Some(1.08));
        assert!(result.stable);
        let mut cpu = result.clone();
        cpu.device_results[0].device = "cpu".into();
        cpu.device_results[0].device_type = "cpu".into();
        cpu.device_results[0].score = 0.25;
        cpu.retain_device_scores(Some(&result), 1234);
        assert_eq!(cpu.device_results.len(), 1);
        assert_eq!(cpu.device_history.len(), 2);
        let saved: BenchmarkResult =
            serde_json::from_slice(&serde_json::to_vec(&cpu).unwrap()).unwrap();
        let mut gpu = result.clone();
        gpu.device_results[0].score = 2.0;
        gpu.retain_device_scores(Some(&saved), 2345);
        assert_eq!(gpu.device_history.len(), 2);
        assert_eq!(gpu.device_history[0].device, "cpu");
        assert_eq!(gpu.device_history[0].score, 0.25);
        assert_eq!(gpu.device_history[0].completed_at_unix, 1234);
        assert_eq!(gpu.device_history[1].score, 2.0);
        assert_eq!(gpu.device_history[1].completed_at_unix, 2345);
        assert_eq!(gpu.completed_at_unix, 2345);
        gpu.workload_version = "future-incompatible-workload".into();
        gpu.retain_device_scores(Some(&saved), 3456);
        assert_eq!(gpu.device_history.len(), 1);
    }

    #[test]
    fn v3_benchmark_results_keep_all_devices_and_models_in_history() {
        let devices = serde_json::json!([
            {
                "device": "cpu",
                "device_type": "cpu",
                "device_name": "CPU",
                "preset": "quick",
                "model_id": "localsr_quick_x4_v1",
                "model_name": "LocalSR Photo S",
                "thermal_state": "nominal",
                "warmup_iterations": 2,
                "stable": true,
                "cv_percent": 1.2,
                "score": 0.3,
                "seconds_per_input_mp": 9.1,
                "matched_cpu": true,
                "recommended": true,
                "scenes": []
            },
            {
                "device": "cpu",
                "device_type": "cpu",
                "device_name": "CPU",
                "preset": "best",
                "model_id": "realplksr_nomoswebphoto_x4",
                "model_name": "RealPLKSR 4x NomosWebPhoto — Best",
                "thermal_state": "nominal",
                "warmup_iterations": 2,
                "stable": true,
                "cv_percent": 1.5,
                "score": 0.05,
                "seconds_per_input_mp": 200.8,
                "matched_cpu": true,
                "recommended": true,
                "scenes": []
            }
        ]);
        let mut v3 = serde_json::json!({
            "workload_version": "localsr-benchmark-v3",
            "backend": "cpu",
            "device": "cpu",
            "model_id": "localsr_quick_x4_v1",
            "model_name": "LocalSR Photo S",
            "scale": 4,
            "input_width": 256,
            "input_height": 256,
            "warmup_count": 3,
            "measured_frame_count": 10,
            "median_inference_ms": 200.0,
            "p95_inference_ms": 220.0,
            "end_to_end_fps": 5.0,
            "processed_megapixels_per_second": 0.3,
            "total_elapsed_seconds": 30.0,
            "peak_memory_bytes": 1024,
            "score": 0.3,
            "recommended_device": "cpu",
            "recommended_device_name": "CPU",
            "recommended_device_seconds_per_input_mp": 9.1,
            "recommended_cpu_threads": 4,
            "cpu_avx2": false,
            "cpu_memory_format": "nchw"
        });
        v3["device_results"] = devices;
        let mut result: BenchmarkResult = serde_json::from_value(v3).unwrap();
        assert!(result.is_v3());
        assert!(!result.is_v2());
        assert_eq!(result.recommended_cpu_threads, Some(4));
        assert_eq!(result.cpu_memory_format.as_deref(), Some("nchw"));
        result.retain_device_scores(None, 5555);
        assert_eq!(result.completed_at_unix, 5555);
        assert_eq!(result.device_history.len(), 2);
        assert_eq!(result.device_history[0].completed_at_unix, 5555);
    }

    #[test]
    fn an_image_catalog_model_can_declare_stage_parameters() {
        let catalog = crate::catalog::bundled_catalog().unwrap();
        let mut entry = serde_json::to_value(&catalog.models[0]).unwrap();
        assert!(entry.get("parameters").is_none());
        entry["parameters"] = serde_json::json!(["amount"]);
        let model: CatalogModel = serde_json::from_value(entry).unwrap();
        assert_eq!(
            serde_json::to_value(model).unwrap()["parameters"],
            serde_json::json!(["amount"])
        );
    }

    #[test]
    fn a_video_catalog_can_declare_that_its_upscaler_keeps_other_steps() {
        let catalog = crate::catalog::bundled_catalog().unwrap();
        let mut entry = serde_json::to_value(&catalog.video_models[0]).unwrap();
        assert!(entry.get("keeps_steps").is_none());
        entry["keeps_steps"] = serde_json::json!(true);
        let model: CatalogVideoModel = serde_json::from_value(entry).unwrap();
        assert_eq!(serde_json::to_value(model).unwrap()["keeps_steps"], true);
    }

    #[test]
    fn ui_settings_accepts_retired_preview_hold_compare_field() {
        let legacy = serde_json::json!({
            "preview_hold_compare": false,
            "appearance": "dark"
        });
        let settings: UiSettings = serde_json::from_value(legacy).unwrap();
        assert_eq!(settings.appearance, "dark");
    }

    #[test]
    fn bench_v4_result_survives_save_load_and_retains_all_part_rows() {
        let dir = tempfile::tempdir().unwrap();
        let paths = crate::paths::AppPaths::under(dir.path());
        let devices = serde_json::json!([
            {
                "device": "mps",
                "device_type": "mps",
                "device_name": "Apple M1 Pro GPU",
                "device_slot": 0,
                "preset": "quick",
                "model_id": "bench_v4_pulse_64x8",
                "thermal_state": "nominal",
                "warmup_iterations": 2,
                "stable": true,
                "cv_percent": 0.88,
                "score": 1.67,
                "part_score": 601,
                "seconds_per_input_mp": 0.598,
                "matched_cpu": true,
                "psnr_db": 104.37,
                "status": "ok",
                "recommended": true,
                "scenes": []
            },
            {
                "device": "mps",
                "device_type": "mps",
                "device_name": "Apple M1 Pro GPU",
                "device_slot": 0,
                "preset": "best",
                "model_id": "bench_v4_realplksr_64x28",
                "thermal_state": "nominal",
                "warmup_iterations": 2,
                "stable": true,
                "cv_percent": 0.31,
                "score": 0.13,
                "part_score": 1003,
                "seconds_per_input_mp": 7.683,
                "matched_cpu": true,
                "psnr_db": 99.12,
                "status": "ok",
                "recommended": true,
                "scenes": []
            }
        ]);
        let mut raw = serde_json::json!({
            "workload_version": "localsr-benchmark-v4",
            "workload_check": "ok",
            "spec_digest": "2b39c967d1904314b1d7cdf8112e58a5d679b47e029e3643df807c2bae4aee13",
            "golden_delta": {"quick": 0.012, "best": 0.034, "cleanup": 0.0},
            "scores": {"overall": 1003, "cpu": 153, "gpu": 779, "npu": 1003},
            "sweep_revision": 1,
            "backend": "mps",
            "device": "mps",
            "model_id": "bench_v4_pulse_64x8",
            "model_name": "Light upscaler (PULSE)",
            "scale": 4,
            "input_width": 256,
            "input_height": 256,
            "warmup_count": 2,
            "measured_frame_count": 12,
            "median_inference_ms": 100.0,
            "p95_inference_ms": 105.0,
            "end_to_end_fps": 10.0,
            "processed_megapixels_per_second": 0.65,
            "total_elapsed_seconds": 210.5,
            "peak_memory_bytes": 1024,
            "score": 1003.0,
            "recommended_device": "mps",
            "recommended_device_name": "Apple M1 Pro GPU",
            "recommended_device_seconds_per_input_mp": 2.14
        });
        raw["device_results"] = devices;
        let mut result: BenchmarkResult = serde_json::from_value(raw).unwrap();
        assert!(result.is_v4());
        assert!(!result.is_v3());
        assert!(!result.is_v2());
        result.retain_device_scores(None, 7777);
        assert_eq!(result.device_history.len(), 2);
        assert_eq!(result.device_history[0].completed_at_unix, 7777);
        assert_eq!(result.device_history[1].completed_at_unix, 7777);

        crate::settings::save_benchmark(&paths, &result).unwrap();
        let loaded = crate::settings::load_benchmark(&paths).unwrap();
        let json = serde_json::to_value(&loaded).unwrap();
        assert_eq!(json["workload_check"], "ok");
        assert_eq!(
            json["spec_digest"],
            "2b39c967d1904314b1d7cdf8112e58a5d679b47e029e3643df807c2bae4aee13"
        );
        assert_eq!(json["sweep_revision"], 1);
        assert_eq!(
            json["scores"],
            serde_json::json!({"overall": 1003, "cpu": 153, "gpu": 779, "npu": 1003})
        );
        assert_eq!(
            json["golden_delta"],
            serde_json::json!({"quick": 0.012, "best": 0.034, "cleanup": 0.0})
        );
        assert_eq!(json["device_results"][0]["device_slot"], 0);
        assert_eq!(json["device_results"][0]["part_score"], 601);
        assert_eq!(json["device_results"][1]["part_score"], 1003);
    }
}
