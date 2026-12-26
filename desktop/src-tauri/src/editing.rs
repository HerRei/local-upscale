//! Editing bundles share the normal verified downloader and single worker queue.
use std::{
    fs::File,
    io::{BufRead, BufReader, Read},
    path::{Path, PathBuf},
    process::Stdio,
    sync::mpsc,
    time::{Duration, Instant},
};

use serde::{Deserialize, Serialize};

use crate::{
    error::AppResult,
    paths::AppPaths,
    types::{CapabilityInfo, CustomEditModel, DeviceInfo, ModelFile, UiSettings},
};

const EDIT_CATALOG: &str = include_str!("../resources/edit-catalog.json");
pub const CUSTOM_EDIT_MODEL_ID: &str = "__custom__";
const GIB: u64 = 1024 * 1024 * 1024;
const MAC_TIERS: &[u64] = &[16, 24, 32, 36, 48, 64, 96, 128];
const GPU_TIERS: &[u64] = &[4, 6, 8, 12, 16, 20, 24, 32, 48];

#[derive(Clone, Copy, Debug)]
pub struct EditFamilySpec {
    pub id: &'static str,
    pub label: &'static str,
    pub needs_vision: bool,
    pub default_steps: u32,
    pub cfg_scale: f64,
    pub expected_sd_version: &'static str,
    /// Runs on the CPU backend on every computer, as the catalog's `cpu_only` says of its
    /// bundle (`edit_memory.runs_on_cpu`).
    pub cpu_only: bool,
}

/// Families the pinned stable-diffusion.cpp revision supports for custom edit models.
pub const CUSTOM_EDIT_FAMILIES: &[EditFamilySpec] = &[
    EditFamilySpec {
        id: "qwen-image-edit-2511",
        label: "Qwen Image Edit 2511",
        needs_vision: true,
        default_steps: 40,
        cfg_scale: 2.5,
        expected_sd_version: "Qwen Image",
        cpu_only: false,
    },
    EditFamilySpec {
        id: "qwen-image-2.1",
        label: "Qwen Image 2.1",
        needs_vision: true,
        default_steps: 40,
        cfg_scale: 6.0,
        expected_sd_version: "Qwen Image 2.1",
        cpu_only: false,
    },
    EditFamilySpec {
        id: "flux2-klein",
        label: "FLUX.2 klein",
        needs_vision: false,
        default_steps: 4,
        cfg_scale: 1.0,
        expected_sd_version: "Flux.2 klein",
        cpu_only: false,
    },
    EditFamilySpec {
        id: "flux3-klein",
        label: "FLUX.3 Image Klein",
        needs_vision: false,
        default_steps: 16,
        cfg_scale: 1.0,
        expected_sd_version: "Flux.3 Image Klein",
        cpu_only: false,
    },
    EditFamilySpec {
        id: "mage-flow-edit-turbo",
        label: "Mage-Flow-Edit-Turbo",
        needs_vision: true,
        default_steps: 4,
        cfg_scale: 1.0,
        expected_sd_version: "Mage Flow",
        cpu_only: true,
    },
];

/// Whether an edit model of this catalog id runs on the CPU backend on every computer
/// (`cpu_only`), so the GPU, its placement and its memory play no part in the edit's work.
/// Your own files and unknown ids: false here; the family says it for your own files.
pub fn runs_on_cpu(model_id: &str) -> bool {
    static CPU_ONLY: std::sync::OnceLock<Vec<String>> = std::sync::OnceLock::new();
    CPU_ONLY
        .get_or_init(|| {
            bundled_entries()
                .map(|models| {
                    models
                        .iter()
                        .filter(|model| model.cpu_only && model.kind.is_none())
                        .map(|model| model.model_id.clone())
                        .collect()
                })
                .unwrap_or_default()
        })
        .iter()
        .any(|id| id == model_id)
}

/// Whether an edit model of this catalog id has the CPU route (`cpu_fallback`): it runs on the
/// CPU when the edit is asked for a device that is no editing GPU.
pub fn has_cpu_fallback(model_id: &str) -> bool {
    static CPU_FALLBACK: std::sync::OnceLock<Vec<String>> = std::sync::OnceLock::new();
    CPU_FALLBACK
        .get_or_init(|| {
            bundled_entries()
                .map(|models| {
                    models
                        .iter()
                        .filter(|model| model.cpu_fallback && model.kind.is_none())
                        .map(|model| model.model_id.clone())
                        .collect()
                })
                .unwrap_or_default()
        })
        .iter()
        .any(|id| id == model_id)
}

/// Whether the edit an `edit_job_request`'s data asks for runs on the CPU: a catalog bundle by
/// its `cpu_only`, or by its `cpu_fallback` when the edit is asked for a device that is no
/// editing GPU; your own files by their family's.
pub fn request_runs_on_cpu(data: &serde_json::Value) -> bool {
    match data["model_id"].as_str() {
        Some(CUSTOM_EDIT_MODEL_ID) => data["family"]
            .as_str()
            .and_then(find_family_spec)
            .is_some_and(|spec| spec.cpu_only),
        Some(model_id) => {
            runs_on_cpu(model_id)
                || (has_cpu_fallback(model_id)
                    && !is_edit_gpu_id(data["device"].as_str().unwrap_or("mps")))
        }
        None => false,
    }
}

/// The engine feature for an edit of a `cpu_fallback` bundle on the CPU.
pub const CPU_FALLBACK_FEATURE: &str = "edit_cpu_fallback";

/// Whether native editing can use the device of this id as its GPU: Metal or a CUDA/ROCm card
/// (`edit_memory.edit_gpu`). An integrated card is ruled out by `is_edit_gpu`.
pub fn is_edit_gpu_id(id: &str) -> bool {
    id == "mps"
        || id == "cuda"
        || id.strip_prefix("cuda:").is_some_and(|index| {
            !index.is_empty() && index.bytes().all(|byte| byte.is_ascii_digit())
        })
}

/// Whether editing can use this device as its GPU, as the window's `editGpuDevice` says.
pub fn is_edit_gpu(device: &DeviceInfo) -> bool {
    device.id == "mps" || (!device.is_integrated && is_edit_gpu_id(&device.id))
}

/// The edit models as this computer runs them: where the engine has the CPU route and no
/// device can edit as a GPU (only the CPU, DirectML, XPU or an integrated card), the
/// `cpu_fallback` bundles are marked `cpu_only`, so the window offers them on the CPU and
/// judges them by system memory. Before the devices are known (`CapabilityInfo::detecting`
/// lists only the CPU, with no memory) nothing changes.
pub fn on_this_computer(
    mut models: Vec<EditModel>,
    capabilities: &CapabilityInfo,
    features: &[String],
) -> Vec<EditModel> {
    let cpu_route = features
        .iter()
        .any(|feature| feature == CPU_FALLBACK_FEATURE)
        && capabilities.system_ram_total > 0
        && capabilities.devices.iter().any(|device| device.id == "cpu")
        && !capabilities.devices.iter().any(is_edit_gpu);
    if cpu_route {
        for model in models.iter_mut().filter(|model| model.cpu_fallback) {
            model.cpu_only = true;
        }
    }
    models
}

pub fn find_family_spec(id: &str) -> Option<&'static EditFamilySpec> {
    CUSTOM_EDIT_FAMILIES.iter().find(|spec| spec.id == id)
}

/// The catalog `kind` of a speed add-on: a LoRA of one model family that a job applies
/// on top of an edit model, never a model to edit with.
pub const SPEED_ADDON_KIND: &str = "speed_addon";
pub const LIGHTNING_SPEED: &str = "lightning";
/// The catalog `kind` of a pipeline step's model: a bundle the native editing runtime runs
/// for one step (Reflections' WindowSeat sizes), never a model to edit with.
pub const STEP_MODEL_KIND: &str = "step_model";
/// The catalog `kind` of a task add-on: a LoRA that gives one task to a model family (Expand,
/// Labs), applied on top of an edit model, never a model to edit with.
pub const TASK_ADDON_KIND: &str = "task_addon";
pub const EXPAND_TASK: &str = "expand";

/// Per-component licence attribution for multi-component edit bundles (Kandinsky 5.0 I2I Lite).
#[derive(Clone, Debug, Deserialize, Serialize)]
pub struct EditComponentLicense {
    pub part: String,
    pub license_name: String,
    pub holder: String,
    pub url: String,
}

/// A catalog entry: an editing bundle, or (with a `kind`) a speed add-on of a family.
#[derive(Clone, Debug, Deserialize, Serialize)]
pub struct EditModel {
    pub model_id: String,
    /// None for an editing bundle; `speed_addon` for a speed LoRA; `step_model` for a step's.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub kind: Option<String>,
    /// For a speed add-on: the speed it gives (`lightning`).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub speed: Option<String>,
    /// For a step model: the `model_task` of the step it serves (`dereflect`).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub task: Option<String>,
    pub name: String,
    pub family: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub description: Option<String>,
    pub quantization: String,
    /// Optional runtime identifier (e.g. `kandinsky5_i2i`); absent means native `sd-cli`.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub runtime: Option<String>,
    /// Optional validation tier (`supported` or `labs`).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub support_tier: Option<String>,
    /// Optional faster step preset (e.g. 20 steps for Kandinsky 5.0 I2I Lite).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub fast_steps: Option<u32>,
    /// ROCm AOTriton flash attention default (true on ROCm AOTriton GPUs; math elsewhere).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub use_flash_attention: Option<bool>,
    /// Per-component licences for multi-component bundles.
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub licenses: Vec<EditComponentLicense>,
    /// The library's name for this size where the quantization does not give one (`Small`).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub variant_name: Option<String>,
    /// The model id of the size this one is an alternative to: it is never the default, and
    /// the engine suggests it when the free memory fits it but not that size (Qwen Image Edit
    /// 2511 Small beside Q2_K).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub alternative_to: Option<String>,
    pub files: Vec<ModelFile>,
    #[serde(default)]
    pub min_unified_memory_gb: u64,
    #[serde(default)]
    pub min_vram_gb: u64,
    /// The bundle runs on the CPU backend on every computer, whatever GPU it has (Mage-Flow:
    /// its GPU output was blank on Metal and noise under Vulkan). The engine then keeps all of
    /// it in system memory, ignores the GPU placement and sizes, and `peak_unified_bytes`
    /// is what it needs free beside a dedicated GPU too (`edit_memory.runs_on_cpu`).
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub cpu_only: bool,
    /// The bundle runs on the CPU backend where no GPU can edit (FLUX.2 klein 4B): an edit asked
    /// for the CPU runs all of it there and is admitted on system memory, as a `cpu_only` one
    /// (`edit_memory.on_device`). The window's snapshot marks it `cpu_only` on such a computer
    /// (`on_this_computer`).
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub cpu_fallback: bool,
    /// What a 512 px edit (a Reflections tile on a step model) needs free on a Mac, without
    /// the reserve for other apps, as the engine admits it (`edit_memory.unified_peak_bytes`,
    /// `dereflect.unified_required`). 0 on a step model not measured on a Mac. The window's
    /// fit labels read it; the catalog carries it, the host only works it out for custom files.
    #[serde(default)]
    pub peak_unified_bytes: u64,
    /// The same with the speed add-on applied (Quick); None where the family has none.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub peak_unified_quick_bytes: Option<u64>,
    #[serde(default = "default_steps")]
    pub default_steps: u32,
    #[serde(default = "default_cfg_scale")]
    pub cfg_scale: f64,
    #[serde(default)]
    pub max_references: u32,
    #[serde(default)]
    pub author: String,
    #[serde(default)]
    pub license_name: String,
    #[serde(default)]
    pub license_url: String,
    #[serde(default)]
    pub source_url: String,
    #[serde(default)]
    pub commercial_use_allowed: Option<bool>,
    #[serde(default)]
    pub attribution_required: bool,
    #[serde(default)]
    pub terms_acceptance_required: bool,
    #[serde(default)]
    pub automated_download_allowed: bool,
    #[serde(default)]
    pub availability: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub expected_size_bytes: Option<u64>,
    #[serde(default)]
    pub installed: bool,
    #[serde(default)]
    pub total_size_bytes: u64,
}

impl EditModel {
    pub fn is_coming_soon(&self) -> bool {
        self.availability == crate::types::AVAILABILITY_COMING_SOON
    }
}

fn default_steps() -> u32 {
    40
}

fn default_cfg_scale() -> f64 {
    2.5
}

#[derive(Clone, Debug, Deserialize, Serialize, PartialEq, Eq)]
pub struct EditReference {
    pub id: String,
    pub name: String,
    pub width: u32,
    pub height: u32,
    pub preview_data_url: String,
    pub status: String,
    pub error: String,
}

#[derive(Clone, Debug)]
pub struct StoredEditReference {
    pub id: String,
    pub path: String,
    pub name: String,
    pub width: u32,
    pub height: u32,
    pub preview_data_url: String,
    pub status: String,
    pub error: String,
}

impl StoredEditReference {
    pub fn to_public(&self) -> EditReference {
        EditReference {
            id: self.id.clone(),
            name: self.name.clone(),
            width: self.width,
            height: self.height,
            preview_data_url: self.preview_data_url.clone(),
            status: self.status.clone(),
            error: self.error.clone(),
        }
    }
}

/// The engine feature for `user_loras` on an edit request.
pub const EDIT_USER_LORAS_FEATURE: &str = "edit_user_loras";
pub const MAX_USER_LORAS: usize = 6;
pub const MIN_USER_LORA_WEIGHT: f64 = 0.0;
pub const MAX_USER_LORA_WEIGHT: f64 = 2.0;

#[derive(Clone, Debug, Deserialize, Serialize, PartialEq)]
pub struct EditUserLora {
    pub id: String,
    pub name: String,
    pub size_bytes: u64,
    pub weight: f64,
    #[serde(default)]
    pub missing: bool,
}

#[derive(Clone, Debug)]
pub struct StoredEditUserLora {
    pub id: String,
    pub path: String,
    pub canonical_path: PathBuf,
    pub name: String,
    pub size_bytes: u64,
    pub weight: f64,
}

impl StoredEditUserLora {
    pub fn to_public(&self) -> EditUserLora {
        let missing = !std::fs::metadata(&self.canonical_path)
            .is_ok_and(|meta| meta.is_file() && meta.len() > 0);
        EditUserLora {
            id: self.id.clone(),
            name: self.name.clone(),
            size_bytes: self.size_bytes,
            weight: self.weight,
            missing,
        }
    }
}

#[derive(Clone, Debug, Deserialize, Serialize, PartialEq)]
pub struct StartEditLoraInput {
    pub id: String,
    pub weight: f64,
}

#[derive(Clone, Debug, Deserialize, Serialize, PartialEq, Eq)]
pub struct EditUserLoraError {
    pub code: String,
    pub name: String,
}

#[derive(Clone, Debug, Deserialize, Serialize, PartialEq)]
pub struct AddEditUserLorasResult {
    pub added: Vec<EditUserLora>,
    pub errors: Vec<EditUserLoraError>,
}

/// Model family hint for a kind of editing instruction (`remove`, `restyle`, `light`, C9).
#[derive(Clone, Debug, Deserialize, Serialize, PartialEq, Eq)]
pub struct EditKindRule {
    pub kind: String,
    pub family: String,
    pub words: Vec<String>,
}

#[derive(Clone, Debug, Deserialize, Serialize)]
pub struct EditSetup {
    /// The editing bundles a user can choose.
    pub models: Vec<EditModel>,
    /// Speed add-ons (the Lightning LoRA), with their install state; never edit models.
    #[serde(default)]
    pub addons: Vec<EditModel>,
    /// The bundles pipeline steps run (Reflections), with their install state; never edit
    /// models. An entry is in one of the three lists only.
    #[serde(default)]
    pub step_models: Vec<EditModel>,
    /// Instruction-kind to preferred-family hints (C9).
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub edit_kinds: Vec<EditKindRule>,
    pub runtime_path: String,
    #[serde(default)]
    pub custom_model: Option<EditModel>,
    #[serde(default)]
    pub references: Vec<EditReference>,
    #[serde(default)]
    pub user_loras: Vec<EditUserLora>,
}

#[derive(Clone, Deserialize)]
pub struct StartEditInput {
    #[serde(default)]
    pub then_upscale: bool,
    #[serde(default)]
    pub then_scale: Option<u32>,
    pub media_id: String,
    /// The photos of a batch, edited one after another in this order with the same request.
    /// Absent or empty means `[media_id]`.
    #[serde(default)]
    pub media_ids: Vec<String>,
    /// The launches whose own automatic start this is (`StartBatchInput::launch_ids`).
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub launch_ids: Vec<String>,
    pub model_id: String,
    pub prompt: String,
    pub runtime_path: String,
    pub device: String,
    pub max_dimension: u32,
    pub steps: u32,
    pub seed: u32,
    pub accepted_terms: bool,
    pub output_directory: String,
    /// The native picker result for this idle Ask start. Appends need no picker.
    #[serde(default)]
    pub ask_output_directory: Option<String>,
    #[serde(default = "default_edit_placement")]
    pub edit_text_encoder: String,
    #[serde(default = "default_edit_placement")]
    pub edit_vae: String,
    #[serde(default)]
    pub edit_vram_limit_mb: Option<u64>,
    #[serde(default)]
    pub edit_allow_any_size: Option<bool>,
    #[serde(default)]
    pub edit_allow_over_minimum: Option<bool>,
    /// `full` (the default) or `lightning`.
    #[serde(default = "default_edit_speed")]
    pub speed: String,
    /// Reference image ids for this edit, in order (`image 2`, `image 3`, ...).
    #[serde(default)]
    pub reference_ids: Vec<String>,
    /// Expand (Labs): pixels to add on each side of the photo. Absent for an ordinary edit.
    #[serde(default)]
    pub expand: Option<ExpandInput>,
    /// User-selected LoRA adapters for this edit, in display order.
    #[serde(default)]
    pub user_loras: Vec<StartEditLoraInput>,
}

/// Pixels added on each side of the photo by Expand, in the photo's own pixels.
#[derive(Clone, Copy, Debug, Deserialize, Serialize, PartialEq, Eq)]
pub struct ExpandInput {
    pub left: u32,
    pub top: u32,
    pub right: u32,
    pub bottom: u32,
}

impl ExpandInput {
    pub fn total(&self) -> u64 {
        u64::from(self.left) + u64::from(self.top) + u64::from(self.right) + u64::from(self.bottom)
    }

    /// The expanded picture's size for a `width` x `height` photo: the photo's own pixels
    /// with the new area around them (`Expand.canvas` in `core/image_expand.py`).
    pub fn canvas(&self, width: u32, height: u32) -> (u32, u32) {
        (
            width.saturating_add(self.left).saturating_add(self.right),
            height.saturating_add(self.top).saturating_add(self.bottom),
        )
    }

    /// The most Expand adds on one side of a photo `extent` px long: half of it (the two-pass
    /// cap; the engine and the window compute the same).
    pub fn side_limit(extent: u32) -> u32 {
        extent / 2
    }

    /// Refuses a side that adds more than half of the photo. Unknown sizes (0) are left to the
    /// engine, which checks against the decoded photo.
    pub fn check_against_photo(&self, width: u32, height: u32) -> Result<(), String> {
        if width == 0 || height == 0 {
            return Ok(());
        }
        for (name, value, extent) in [
            ("left", self.left, width),
            ("right", self.right, width),
            ("top", self.top, height),
            ("bottom", self.bottom, height),
        ] {
            let limit = Self::side_limit(extent);
            if value > limit {
                return Err(format!(
                    "Expand adds at most half of the photo on each side: {name} is {value} px, \
                     the limit is {limit} px."
                ));
            }
        }
        Ok(())
    }
}

impl StartEditInput {
    /// The photos this request edits, in list order and each once: `media_ids`, or
    /// `media_id` alone when the list is absent or empty.
    pub fn photo_ids(&self) -> Vec<String> {
        if self.media_ids.is_empty() {
            return vec![self.media_id.clone()];
        }
        let mut seen = std::collections::HashSet::new();
        self.media_ids
            .iter()
            .filter(|id| seen.insert(id.as_str()))
            .cloned()
            .collect()
    }
}

fn default_edit_placement() -> String {
    "auto".into()
}

pub fn default_edit_speed() -> String {
    "full".into()
}

#[cfg(test)]
pub fn catalog(paths: &AppPaths) -> AppResult<Vec<EditModel>> {
    catalog_in(&paths.model_root)
}

#[cfg(test)]
std::thread_local! {
    static EDIT_CATALOG_PARSE_COUNT: std::cell::Cell<usize> = const { std::cell::Cell::new(0) };
}

#[cfg(test)]
fn record_edit_catalog_parse() {
    EDIT_CATALOG_PARSE_COUNT.with(|count| count.set(count.get() + 1));
}

#[cfg(test)]
fn reset_edit_catalog_parse_count() {
    EDIT_CATALOG_PARSE_COUNT.with(|count| count.set(0));
}

#[cfg(test)]
fn edit_catalog_parse_count() -> usize {
    EDIT_CATALOG_PARSE_COUNT.with(std::cell::Cell::get)
}

#[derive(Deserialize)]
#[serde(untagged)]
enum EditCatalogRaw {
    Document {
        models: Vec<EditModel>,
        #[serde(default)]
        edit_kinds: Vec<EditKindRule>,
    },
    List(Vec<EditModel>),
}

struct BundledEditCatalog {
    models: Vec<EditModel>,
    edit_kinds: Vec<EditKindRule>,
}

fn bundled_catalog() -> AppResult<&'static BundledEditCatalog> {
    static BUNDLED: std::sync::OnceLock<Result<BundledEditCatalog, String>> =
        std::sync::OnceLock::new();
    let parsed = BUNDLED.get_or_init(|| {
        #[cfg(test)]
        record_edit_catalog_parse();
        let (mut models, edit_kinds) = match serde_json::from_str::<EditCatalogRaw>(EDIT_CATALOG)
            .map_err(|err| err.to_string())?
        {
            EditCatalogRaw::Document { models, edit_kinds } => (models, edit_kinds),
            EditCatalogRaw::List(models) => (models, Vec::new()),
        };
        for model in &mut models {
            model.total_size_bytes = model.files.iter().map(|file| file.size_bytes).sum();
        }
        Ok(BundledEditCatalog { models, edit_kinds })
    });
    match parsed {
        Ok(doc) => Ok(doc),
        Err(message) => Err(crate::error::AppError::Config(format!(
            "Invalid bundled edit catalog: {message}"
        ))),
    }
}

pub(crate) fn bundled_entries() -> AppResult<&'static [EditModel]> {
    Ok(bundled_catalog()?.models.as_slice())
}

pub(crate) fn bundled_edit_kinds() -> AppResult<&'static [EditKindRule]> {
    Ok(bundled_catalog()?.edit_kinds.as_slice())
}

/// Every catalog entry, bundles and add-ons, with its install state under `model_root`:
/// what the downloader, the model library's removal and a folder move work on.
pub fn entries_in(model_root: &Path) -> AppResult<Vec<EditModel>> {
    let mut models = bundled_entries()?.to_vec();
    let root_present = model_root.is_dir();
    for model in &mut models {
        if model.is_coming_soon() || model.files.is_empty() {
            model.installed = false;
            continue;
        }
        model.installed = root_present
            && model.files.iter().all(|file| {
                model_root
                    .join(&model.family)
                    .join(&file.filename)
                    .metadata()
                    .is_ok_and(|info| info.is_file() && info.len() == file.size_bytes)
            });
    }
    Ok(models)
}

/// Split all catalog entries into `(models, addons, step_models)` in a single pass.
pub fn setup_entries_in(
    model_root: &Path,
) -> AppResult<(Vec<EditModel>, Vec<EditModel>, Vec<EditModel>)> {
    let mut models = Vec::new();
    let mut addons = Vec::new();
    let mut step_models = Vec::new();
    for entry in entries_in(model_root)? {
        match entry.kind.as_deref() {
            None => models.push(entry),
            Some(SPEED_ADDON_KIND | TASK_ADDON_KIND) => addons.push(entry),
            Some(STEP_MODEL_KIND) => step_models.push(entry),
            Some(_) => {}
        }
    }
    Ok((models, addons, step_models))
}

/// The editing bundles a user can choose; add-ons are left out.
pub fn catalog_in(model_root: &Path) -> AppResult<Vec<EditModel>> {
    Ok(entries_in(model_root)?
        .into_iter()
        .filter(|model| model.kind.is_none())
        .collect())
}

/// The speed add-ons, with their install state.
pub fn addons_in(model_root: &Path) -> AppResult<Vec<EditModel>> {
    Ok(entries_in(model_root)?
        .into_iter()
        .filter(|model| model.kind.as_deref() == Some(SPEED_ADDON_KIND))
        .collect())
}

/// The task add-ons (Expand, Labs), with their install state.
pub fn task_addons_in(model_root: &Path) -> AppResult<Vec<EditModel>> {
    Ok(entries_in(model_root)?
        .into_iter()
        .filter(|model| model.kind.as_deref() == Some(TASK_ADDON_KIND))
        .collect())
}

/// The bundles of pipeline steps, with their install state.
pub fn step_models_in(model_root: &Path) -> AppResult<Vec<EditModel>> {
    Ok(entries_in(model_root)?
        .into_iter()
        .filter(|model| model.kind.as_deref() == Some(STEP_MODEL_KIND))
        .collect())
}

/// The step model `model_id` when it serves a step whose `model_task` is `task`.
pub fn step_model<'a>(
    models: &'a [EditModel],
    task: &str,
    model_id: &str,
) -> Option<&'a EditModel> {
    models.iter().find(|model| {
        !model.is_coming_soon()
            && model.kind.as_deref() == Some(STEP_MODEL_KIND)
            && model.task.as_deref() == Some(task)
            && model.model_id == model_id
    })
}

/// Whether this build's catalog has the step model `model_id` for a step's `task`.
pub fn is_step_model(task: &str, model_id: &str) -> bool {
    bundled_entries().is_ok_and(|models| step_model(models, task, model_id).is_some())
}

/// The add-on that gives `speed` to a model family, if the catalog has one.
pub fn speed_addon<'a>(
    addons: &'a [EditModel],
    family: &str,
    speed: &str,
) -> Option<&'a EditModel> {
    addons.iter().find(|addon| {
        !addon.is_coming_soon()
            && addon.kind.as_deref() == Some(SPEED_ADDON_KIND)
            && addon.family == family
            && addon.speed.as_deref() == Some(speed)
    })
}

/// The Expand add-on of a model family, if the catalog has one.
pub fn expand_addon<'a>(addons: &'a [EditModel], family: &str) -> Option<&'a EditModel> {
    addons.iter().find(|addon| {
        !addon.is_coming_soon()
            && addon.kind.as_deref() == Some(TASK_ADDON_KIND)
            && addon.family == family
            && addon.task.as_deref() == Some(EXPAND_TASK)
    })
}

/// The speed an edit with `model` runs: the user's choice once made; until then
/// `lightning`, unless the model is installed and its add-on is not, so an existing
/// install keeps editing as before without a new download (`editSpeed` in lib/editing.ts).
pub fn edit_speed<'a>(settings: &'a UiSettings, model: &EditModel, addon: &EditModel) -> &'a str {
    match settings.edit_speed.as_deref() {
        Some(speed) => speed,
        None if model.installed && !addon.installed => "full",
        None => LIGHTNING_SPEED,
    }
}

/// The installed file of a one-file add-on, where the downloader put it.
pub fn addon_file(model_root: &Path, addon: &EditModel) -> Option<PathBuf> {
    let [file] = addon.files.as_slice() else {
        return None;
    };
    addon
        .installed
        .then(|| model_root.join(&addon.family).join(&file.filename))
}

/// What the Outputs line of a recorded Edit says first: `quick` for a Lightning run, `best`
/// for a full run of a model that had the choice, nothing for a model without a speed
/// add-on (and for your own files). `speed` is the request's word, absent when full.
pub fn result_quality(model_id: &str, speed: Option<&str>) -> &'static str {
    if speed == Some(LIGHTNING_SPEED) {
        return "quick";
    }
    let Ok(entries) = bundled_entries() else {
        return "";
    };
    let Some(model) = entries
        .iter()
        .find(|entry| entry.model_id == model_id && entry.kind.is_none())
    else {
        return "";
    };
    if speed_addon(entries, &model.family, LIGHTNING_SPEED).is_some() {
        "best"
    } else {
        ""
    }
}

/// The name of an editing bundle, for labels of recorded Edit jobs.
pub fn model_name(model_id: &str) -> Option<String> {
    if model_id == CUSTOM_EDIT_MODEL_ID {
        return Some("Your edit model".into());
    }
    bundled_entries()
        .ok()?
        .iter()
        .find(|model| model.model_id == model_id && model.kind.is_none())
        .map(|model| model.name.clone())
}

pub const EDIT_PREVIEW_FEATURE: &str = "edit_memory_preview";

#[derive(Debug, Deserialize, Serialize)]
pub struct EditMemoryPreviewReply {
    pub device: String,
    pub busy: bool,
    pub results: Vec<EditMemoryPreview>,
}

#[derive(Debug, Deserialize, Serialize)]
pub struct EditMemoryPreview {
    pub model_id: String,
    pub device: String,
    pub plan: Option<EditPreviewPlan>,
    pub ceiling: u32,
    pub smaller_size: Option<u32>,
    pub sizes: Vec<u32>,
    pub automatic: bool,
    pub reason: String,
    pub message: String,
    pub required_bytes: u64,
    pub available_ram: u64,
    pub available_gpu: u64,
    pub missing_bytes: u64,
}

#[derive(Debug, Deserialize, Serialize)]
pub struct EditPreviewPlan {
    pub max_dimension: u32,
    pub required_ram: u64,
    pub reserve_ram: u64,
    pub gpu_budget: u64,
    pub process_limit: u64,
    pub vae_tiling: bool,
    pub stream_text_encoder: bool,
    pub stream_dit_blocks: bool,
    pub use_flash_attention: bool,
    pub text_encoder: crate::protocol::EditPlacement,
    pub vae: crate::protocol::EditPlacement,
    pub offload: bool,
    pub kandinsky_memory_plan: Option<String>,
}

/// Transfer bytes for just the absent components, including a selected speed add-on.
pub fn missing_bytes(root: &Path, model: &EditModel) -> u64 {
    let directory = root.join(&model.family);
    model
        .files
        .iter()
        .filter(|file| {
            !directory
                .join(&file.filename)
                .metadata()
                .is_ok_and(|info| info.is_file() && info.len() == file.size_bytes)
        })
        .map(|file| file.size_bytes)
        .sum()
}

fn activation_memory(unified: bool, limit: u64) -> u64 {
    let base = if unified { 1.5 } else { 1.0 } * GIB as f64;
    let scale = (limit as f64 / 512.0).powi(2);
    (base * scale) as u64
}

fn reserve_for(total_ram: u64, unified: bool) -> u64 {
    let floor = (if unified { 2 } else { 4 }) * GIB;
    floor.max((total_ram as f64 * 0.10) as u64)
}

pub fn estimate_edit_memory(files: &[ModelFile], unified: bool, limit: u64) -> u64 {
    let size = |role: &str| -> u64 {
        files
            .iter()
            .filter(|file| file.role == role)
            .map(|file| file.size_bytes)
            .sum()
    };
    let conditioning = size("text_encoder") + size("vision");
    let sampling = size("vae")
        + activation_memory(unified, limit)
        + if unified { size("diffusion") } else { 0 };
    ((conditioning.max(sampling) as f64) * 1.1) as u64
}

/// System memory an edit of a `cpu_fallback` bundle on the CPU needs at `limit` px: the whole
/// bundle, as sd-cli maps it, and a quarter GiB for every 512 x 512 px area beyond the first
/// (`edit_memory.cpu_route_memory`, from the peaks measured with real weights).
fn cpu_route_memory(files: &[ModelFile], limit: u64) -> u64 {
    let mapped: u64 = files.iter().map(|file| file.size_bytes).sum();
    let growth = ((limit as f64 / 512.0).powi(2) - 1.0).max(0.0);
    mapped + ((GIB / 4) as f64 * growth) as u64
}

fn cpu_edit_host_memory(model: &EditModel, limit: u64) -> u64 {
    if model.cpu_fallback && !model.files.is_empty() {
        cpu_route_memory(&model.files, limit)
    } else if !model.files.is_empty() {
        estimate_edit_memory(&model.files, true, limit)
    } else if model.peak_unified_bytes > 0 {
        let extra = activation_memory(true, limit).saturating_sub(activation_memory(true, 512));
        model
            .peak_unified_bytes
            .saturating_add(((extra as f64) * 1.1) as u64)
    } else {
        0
    }
}

/// Largest edit size (`1024`, `768`, `512`) a CPU-run edit model fits in available system RAM,
/// or `None` when even 512 px exceeds available RAM plus the OS reserve (#219).
#[cfg_attr(not(test), allow(dead_code))]
pub fn recommended_cpu_edit_size(
    model: &EditModel,
    total_ram: u64,
    available_ram: u64,
    unified: bool,
) -> Option<u32> {
    let effective_ram = if available_ram > 0 {
        available_ram
    } else {
        total_ram
    };
    if effective_ram == 0 {
        return Some(1024);
    }
    let reserve = reserve_for(total_ram.max(effective_ram), unified);
    [1024_u32, 768, 512].into_iter().find(|&limit| {
        let needed = cpu_edit_host_memory(model, u64::from(limit)).saturating_add(reserve);
        needed <= effective_ram
    })
}

/// Pre-start memory check for CPU-run edit models (sized by available system RAM) and custom GGUF
/// models (estimated from file sizes before Start, #219).
#[cfg_attr(not(test), allow(dead_code))]
pub fn validate_edit_memory(
    model: &EditModel,
    capabilities: &CapabilityInfo,
    device: &DeviceInfo,
    max_dimension: u32,
    allow_any_size: bool,
    allow_over_minimum: bool,
) -> Result<(), String> {
    validate_edit_memory_with_loras(
        model,
        capabilities,
        device,
        max_dimension,
        allow_any_size,
        allow_over_minimum,
        0,
    )
}

/// Pre-start memory check accounting for any user-selected LoRA bytes alongside the bundle.
pub fn validate_edit_memory_with_loras(
    model: &EditModel,
    capabilities: &CapabilityInfo,
    device: &DeviceInfo,
    max_dimension: u32,
    allow_any_size: bool,
    allow_over_minimum: bool,
    extra_lora_bytes: u64,
) -> Result<(), String> {
    let limit = u64::from(max_dimension);
    let unified = device.id == "mps";
    let effective_ram = if capabilities.system_ram_available > 0 {
        capabilities.system_ram_available
    } else {
        capabilities.system_ram_total
    };
    let unified_lora_extra = ((extra_lora_bytes as f64) * 2.14 * 1.1) as u64;

    if model.cpu_only || (device.id == "cpu" && model.cpu_fallback) {
        if effective_ram > 0 && !allow_any_size {
            let required = cpu_edit_host_memory(model, limit).saturating_add(
                if model.cpu_fallback {
                    extra_lora_bytes
                } else {
                    unified_lora_extra
                },
            );
            let reserve = reserve_for(capabilities.system_ram_total.max(effective_ram), unified);
            let needed = required.saturating_add(reserve);
            if required > 0 && needed > effective_ram {
                return Err(format!(
                    "This {max_dimension} px edit needs about {:.1} GB of RAM, but only {:.1} GB is available. Close other apps or choose a smaller edit size.",
                    needed as f64 / GIB as f64,
                    effective_ram as f64 / GIB as f64
                ));
            }
        }
        return Ok(());
    }

    if model.model_id == CUSTOM_EDIT_MODEL_ID && !model.files.is_empty() {
        if unified {
            if effective_ram > 0 && !allow_over_minimum {
                let required =
                    estimate_edit_memory(&model.files, true, limit).saturating_add(unified_lora_extra);
                let reserve = reserve_for(capabilities.system_ram_total.max(effective_ram), true);
                let needed = required.saturating_add(reserve);
                if needed > effective_ram {
                    return Err(format!(
                        "Your edit model needs about {:.1} GB of unified memory at {max_dimension} px, but only {:.1} GB is available. Choose a smaller model or edit size.",
                        needed as f64 / GIB as f64,
                        effective_ram as f64 / GIB as f64
                    ));
                }
            }
        } else {
            let diffusion: u64 = model
                .files
                .iter()
                .filter(|file| file.role == "diffusion")
                .map(|file| file.size_bytes)
                .sum::<u64>()
                .saturating_add(extra_lora_bytes);
            let vram_need = diffusion.saturating_add(activation_memory(false, limit));
            if device.total_memory > 0
                && !allow_over_minimum
                && (diffusion > (device.total_memory as f64 * 0.87) as u64
                    || vram_need > device.total_memory)
            {
                return Err(format!(
                    "Your edit model needs about {:.1} GB of GPU memory at {max_dimension} px, but this GPU has {:.1} GB. Choose a smaller model or edit size.",
                    vram_need as f64 / GIB as f64,
                    device.total_memory as f64 / GIB as f64
                ));
            }
            if effective_ram > 0 && !allow_any_size {
                let host_req = estimate_edit_memory(&model.files, false, limit);
                let reserve = reserve_for(capabilities.system_ram_total.max(effective_ram), false);
                let needed = host_req.saturating_add(reserve);
                if needed > effective_ram {
                    return Err(format!(
                        "Your edit model needs about {:.1} GB of RAM at {max_dimension} px, but only {:.1} GB is available. Close other apps or choose a smaller edit size.",
                        needed as f64 / GIB as f64,
                        effective_ram as f64 / GIB as f64
                    ));
                }
            }
        }
    }
    Ok(())
}

pub fn custom_memory_tiers(files: &[ModelFile]) -> (u64, u64) {
    let size = |role: &str| -> u64 {
        files
            .iter()
            .filter(|file| file.role == role)
            .map(|file| file.size_bytes)
            .sum()
    };
    let diffusion = size("diffusion");
    let vae = size("vae");
    let needed = estimate_edit_memory(files, true, 512);
    let sampling = diffusion + vae + activation_memory(true, 512);
    let min_unified = MAC_TIERS
        .iter()
        .copied()
        .find(|&tier| {
            let bytes = tier * GIB;
            needed + reserve_for(bytes, true) <= (bytes as f64 * 0.70) as u64
                && sampling <= (bytes as f64 * 0.60) as u64
        })
        .unwrap_or_else(|| {
            let a = ((needed + 2 * GIB) as f64 / 0.70 / GIB as f64).ceil() as u64;
            let b = (sampling as f64 / 0.60 / GIB as f64).ceil() as u64;
            let c = (needed as f64 / 0.60 / GIB as f64).ceil() as u64;
            MAC_TIERS[MAC_TIERS.len() - 1].max(a).max(b).max(c)
        });
    let min_vram = GPU_TIERS
        .iter()
        .copied()
        .find(|&tier| diffusion <= (tier as f64 * GIB as f64 * 0.87) as u64)
        .unwrap_or_else(|| {
            let needed_gb = (diffusion as f64 / (0.87 * GIB as f64)).ceil() as u64;
            GPU_TIERS[GPU_TIERS.len() - 1].max(needed_gb)
        });
    (min_unified, min_vram)
}

pub fn custom_role_entries(
    spec: &EditFamilySpec,
    custom: &CustomEditModel,
) -> Vec<(&'static str, &'static str, String)> {
    let mut entries = vec![
        (
            "diffusion",
            "diffusion model",
            custom.diffusion_path.clone(),
        ),
        (
            "text_encoder",
            "text encoder",
            custom.text_encoder_path.clone(),
        ),
    ];
    if spec.needs_vision {
        entries.push(("vision", "vision projector", custom.vision_path.clone()));
    }
    entries.push(("vae", "VAE", custom.vae_path.clone()));
    entries
}

/// Build an EditModel view of the user's custom files using their real disk sizes.
pub fn custom_edit_model(custom: &CustomEditModel) -> Option<EditModel> {
    if custom.family.is_empty() && custom.non_empty_paths().next().is_none() {
        return None;
    }
    let spec = find_family_spec(&custom.family)?;
    let entries = custom_role_entries(spec, custom);
    let mut files = Vec::with_capacity(entries.len());
    let mut installed = true;
    for (role, _, path) in entries {
        let size_bytes = if path.is_empty() {
            installed = false;
            0
        } else {
            match std::fs::metadata(&path) {
                Ok(info) if info.is_file() && info.len() > 0 => info.len(),
                _ => {
                    installed = false;
                    0
                }
            }
        };
        files.push(ModelFile {
            role: role.into(),
            // Keep custom filenames out of snapshots and reports.
            filename: role.into(),
            size_bytes,
            sha256: String::new(),
            download_url: String::new(),
        });
    }
    let total_size_bytes = files.iter().map(|file| file.size_bytes).sum();
    let (min_unified_memory_gb, min_vram_gb) = custom_memory_tiers(&files);
    let peak_unified_bytes = estimate_edit_memory(&files, true, 512);
    Some(EditModel {
        model_id: CUSTOM_EDIT_MODEL_ID.into(),
        kind: None,
        speed: None,
        task: None,
        name: "Your edit model".into(),
        family: spec.id.into(),
        description: None,
        quantization: "Custom".into(),
        runtime: None,
        support_tier: None,
        fast_steps: None,
        use_flash_attention: None,
        licenses: Vec::new(),
        variant_name: None,
        alternative_to: None,
        files,
        min_unified_memory_gb,
        min_vram_gb,
        cpu_only: spec.cpu_only,
        cpu_fallback: false,
        peak_unified_bytes,
        peak_unified_quick_bytes: None,
        default_steps: spec.default_steps,
        cfg_scale: spec.cfg_scale,
        max_references: 0,
        author: String::new(),
        license_name: "Your own file".into(),
        license_url: String::new(),
        source_url: String::new(),
        commercial_use_allowed: None,
        attribution_required: false,
        terms_acceptance_required: false,
        automated_download_allowed: false,
        availability: String::new(),
        expected_size_bytes: None,
        installed,
        total_size_bytes,
    })
}

fn read_u32_le<R: Read>(reader: &mut R) -> std::io::Result<u32> {
    let mut buf = [0_u8; 4];
    reader.read_exact(&mut buf)?;
    Ok(u32::from_le_bytes(buf))
}

fn read_u64_le<R: Read>(reader: &mut R) -> std::io::Result<u64> {
    let mut buf = [0_u8; 8];
    reader.read_exact(&mut buf)?;
    Ok(u64::from_le_bytes(buf))
}

fn read_gguf_string<R: Read>(reader: &mut R) -> std::io::Result<String> {
    let len = read_u64_le(reader)?;
    if len > 65_536 {
        return Err(std::io::Error::new(
            std::io::ErrorKind::InvalidData,
            "string too long",
        ));
    }
    let mut buf = vec![0_u8; len as usize];
    reader.read_exact(&mut buf)?;
    Ok(String::from_utf8_lossy(&buf).into_owned())
}

fn skip_gguf_value<R: Read>(reader: &mut R, value_type: u32, depth: u8) -> std::io::Result<()> {
    if depth > 4 {
        return Err(std::io::Error::new(
            std::io::ErrorKind::InvalidData,
            "nested array too deep",
        ));
    }
    match value_type {
        0 | 1 | 7 => {
            let mut b = [0_u8; 1];
            reader.read_exact(&mut b)
        }
        2 | 3 => {
            let mut b = [0_u8; 2];
            reader.read_exact(&mut b)
        }
        4..=6 => {
            let mut b = [0_u8; 4];
            reader.read_exact(&mut b)
        }
        10..=12 => {
            let mut b = [0_u8; 8];
            reader.read_exact(&mut b)
        }
        8 => {
            let _ = read_gguf_string(reader)?;
            Ok(())
        }
        9 => {
            let elem_type = read_u32_le(reader)?;
            let count = read_u64_le(reader)?;
            if count > 100_000 {
                return Err(std::io::Error::new(
                    std::io::ErrorKind::InvalidData,
                    "array too long",
                ));
            }
            for _ in 0..count {
                skip_gguf_value(reader, elem_type, depth + 1)?;
            }
            Ok(())
        }
        _ => Err(std::io::Error::new(
            std::io::ErrorKind::InvalidData,
            "unknown gguf value type",
        )),
    }
}

/// Inspect GGUF metadata and tensor headers to identify the editing model family.
pub fn detect_gguf_edit_family(path: &Path) -> Option<&'static str> {
    let file = File::open(path).ok()?;
    detect_gguf_edit_family_reader(BufReader::new(file))
}

pub fn detect_gguf_edit_family_bytes(bytes: &[u8]) -> Option<&'static str> {
    detect_gguf_edit_family_reader(std::io::Cursor::new(bytes))
}

fn detect_gguf_edit_family_reader<R: Read>(mut reader: R) -> Option<&'static str> {
    let mut magic = [0_u8; 4];
    reader.read_exact(&mut magic).ok()?;
    if &magic != b"GGUF" {
        return None;
    }
    let version = read_u32_le(&mut reader).ok()?;
    if !matches!(version, 2 | 3) {
        return None;
    }
    let tensor_count = read_u64_le(&mut reader).ok()?.min(16_384);
    let kv_count = read_u64_le(&mut reader).ok()?.min(4_096);
    let mut meta_hint: Option<&'static str> = None;
    for _ in 0..kv_count {
        let key = read_gguf_string(&mut reader).ok()?;
        let value_type = read_u32_le(&mut reader).ok()?;
        if value_type == 8
            && matches!(
                key.as_str(),
                "general.name" | "general.basename" | "general.architecture"
            )
        {
            let value = read_gguf_string(&mut reader).ok()?.to_lowercase();
            if value.contains("qwen-image-2.1")
                || value.contains("qwen_image_2.1")
                || value.contains("qwen_image_2_1")
            {
                meta_hint = Some("qwen-image-2.1");
            } else if value.contains("qwen-image-edit-2511")
                || value.contains("qwen_image_edit_2511")
            {
                meta_hint = Some("qwen-image-edit-2511");
            } else if value.contains("flux-3")
                || value.contains("flux.3")
                || value.contains("flux3")
            {
                meta_hint = Some("flux3-klein");
            } else if value.contains("flux-2-klein")
                || value.contains("flux.2-klein")
                || value.contains("flux2-klein")
            {
                meta_hint = Some("flux2-klein");
            } else if value.contains("mage-flow") || value.contains("mage_flow") {
                meta_hint = Some("mage-flow-edit-turbo");
            }
        } else {
            skip_gguf_value(&mut reader, value_type, 0).ok()?;
        }
    }
    let mut has_qwen21 = false;
    let mut has_qwen = false;
    let mut has_block_11 = false;
    let mut has_block_12 = false;
    let mut has_flux2 = false;
    let mut has_flux2_dev = false;
    let mut has_flux3 = false;
    for _ in 0..tensor_count {
        let name = read_gguf_string(&mut reader).ok()?;
        let n_dims = read_u32_le(&mut reader).ok()?;
        if n_dims > 8 {
            return meta_hint;
        }
        for _ in 0..n_dims {
            let _ = read_u64_le(&mut reader).ok()?;
        }
        let _tensor_type = read_u32_le(&mut reader).ok()?;
        let _offset = read_u64_le(&mut reader).ok()?;
        if name == "model.diffusion_model.txt_in.text_norm.weight"
            || name == "txt_in.text_norm.weight"
        {
            has_qwen21 = true;
        } else if name.contains("transformer_blocks.0.img_mod.1.weight") {
            has_qwen = true;
        } else if name.contains("transformer_blocks.11.") {
            has_block_11 = true;
        } else if name.contains("transformer_blocks.12.") {
            has_block_12 = true;
        } else if name.contains("double_stream_modulation_img.lin.weight") {
            has_flux2 = true;
        } else if name.contains("single_blocks.47.") {
            has_flux2_dev = true;
        } else if name.contains("txt_mode_blocks.0.") || name.contains("emb_in.image.weight") {
            has_flux3 = true;
        }
    }
    if has_qwen21 {
        Some("qwen-image-2.1")
    } else if has_qwen && has_block_11 && !has_block_12 {
        Some("mage-flow-edit-turbo")
    } else if has_qwen {
        Some("qwen-image-edit-2511")
    } else if has_flux3 {
        Some("flux3-klein")
    } else if has_flux2 && !has_flux2_dev {
        Some("flux2-klein")
    } else {
        meta_hint
    }
}

fn sanitize_load_error(lines: &[String], custom: &CustomEditModel) -> String {
    let mut detail = lines
        .iter()
        .filter(|line| {
            let lower = line.to_ascii_lowercase();
            lower.contains("[error") || lower.contains("failed") || lower.contains("invalid")
        })
        .cloned()
        .collect::<Vec<_>>();
    if detail.is_empty() {
        detail = lines.iter().rev().take(3).cloned().collect();
        detail.reverse();
    }
    let mut joined = detail.join(" ");
    for (path, label) in [
        (&custom.diffusion_path, "the diffusion model"),
        (&custom.text_encoder_path, "the text encoder"),
        (&custom.vision_path, "the vision projector"),
        (&custom.vae_path, "the VAE"),
    ] {
        if !path.is_empty() {
            joined = joined.replace(path, label);
            if let Some(name) = Path::new(path).file_name().and_then(|n| n.to_str()) {
                if !name.is_empty() {
                    joined = joined.replace(name, label);
                }
            }
        }
    }
    let cleaned = crate::crash_reports::redact(&joined).trim().to_owned();
    if cleaned.is_empty() {
        "sd-cli could not load these model files. Check that each file matches the chosen family."
            .into()
    } else {
        format!("sd-cli could not load these model files: {cleaned}")
    }
}

/// Run a quick metadata/tensor load check with sd-cli before saving a custom edit model.
pub fn verify_custom_edit_load(runtime: &Path, custom: &CustomEditModel) -> Result<(), String> {
    let spec = find_family_spec(&custom.family)
        .ok_or_else(|| "Choose a supported editing model family.".to_owned())?;
    for (_, label, path) in custom_role_entries(spec, custom) {
        if path.trim().is_empty() {
            return Err(format!("Choose the {label} file first."));
        }
        let meta = std::fs::metadata(&path)
            .map_err(|_| format!("The chosen {label} file is unavailable."))?;
        if !meta.is_file() || meta.len() == 0 {
            return Err(format!("The chosen {label} file is invalid or empty."));
        }
    }

    let mut command = crate::host_open::host_command(runtime);
    command.args([
        "-M",
        "img_gen",
        "-v",
        "--diffusion-model",
        &custom.diffusion_path,
        "--llm",
        &custom.text_encoder_path,
    ]);
    if spec.needs_vision {
        command.args(["--llm_vision", &custom.vision_path]);
    }
    command.args([
        "--vae",
        &custom.vae_path,
        "-p",
        "check",
        "--steps",
        "1",
        "-W",
        "32",
        "-H",
        "32",
        "--offload-to-cpu",
        "--mmap",
        "--disable-prefetch",
        "--backend",
        "cpu",
    ]);
    command
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        command.creation_flags(0x0800_0000);
    }

    let mut child = command
        .spawn()
        .map_err(|error| format!("Could not start sd-cli: {error}"))?;
    let stdout = child.stdout.take();
    let stderr = child.stderr.take();
    let (tx, rx) = mpsc::channel::<String>();
    let spawn_reader = |stream: Option<Box<dyn Read + Send>>, sender: mpsc::Sender<String>| {
        if let Some(stream) = stream {
            std::thread::spawn(move || {
                let reader = BufReader::new(stream);
                for line in reader.lines().map_while(Result::ok) {
                    if sender.send(line).is_err() {
                        break;
                    }
                }
            });
        }
    };
    spawn_reader(
        stdout.map(|s| Box::new(s) as Box<dyn Read + Send>),
        tx.clone(),
    );
    spawn_reader(stderr.map(|s| Box::new(s) as Box<dyn Read + Send>), tx);

    let deadline = Instant::now() + Duration::from_secs(30);
    let mut lines = Vec::new();
    let mut detected_version: Option<String> = None;
    let mut validated = false;
    let mut timed_out = false;
    loop {
        let now = Instant::now();
        if now >= deadline {
            timed_out = true;
            let _ = child.kill();
            break;
        }
        match rx.recv_timeout(deadline - now) {
            Ok(line) => {
                if let Some((_, rest)) = line.split_once("Version:") {
                    let version = rest.trim();
                    if !version.is_empty() {
                        detected_version = Some(version.to_owned());
                    }
                } else if let Some((_, rest)) = line.split_once("Detected model family:") {
                    let trimmed = rest.trim();
                    let version = trimmed
                        .rsplit_once(" (")
                        .map(|(head, _)| head.trim())
                        .unwrap_or(trimmed);
                    if !version.is_empty() {
                        detected_version = Some(version.to_owned());
                    }
                }
                if line.contains("model metadata validated")
                    || line.contains("total params memory size =")
                    || line.contains("VAE weights:")
                {
                    validated = true;
                    let _ = child.kill();
                    break;
                }
                lines.push(line);
                if lines.len() > 80 {
                    lines.remove(0);
                }
            }
            Err(mpsc::RecvTimeoutError::Timeout) => {
                timed_out = true;
                let _ = child.kill();
                break;
            }
            Err(mpsc::RecvTimeoutError::Disconnected) => break,
        }
    }
    let status = child
        .wait()
        .map_err(|error| format!("Could not finish sd-cli check: {error}"))?;
    if timed_out {
        return Err("Checking the editing model with sd-cli timed out.".into());
    }
    if let Some(ref version) = detected_version {
        if !version.eq_ignore_ascii_case(spec.expected_sd_version) {
            return Err(format!(
                "The diffusion model is {version}, which does not match {}. Choose the matching model family.",
                spec.label
            ));
        }
    }
    if validated || status.success() {
        return Ok(());
    }
    Err(sanitize_load_error(&lines, custom))
}

/// Delete a bundle's files, keeping components that another installed bundle
/// of the same family still uses. Returns false for an unknown model.
#[cfg(test)]
pub fn remove_bundle(paths: &AppPaths, model_id: &str) -> AppResult<bool> {
    remove_bundle_in(&paths.model_root, model_id)
}

#[cfg(test)]
pub fn remove_bundle_in(model_root: &Path, model_id: &str) -> AppResult<bool> {
    let models = entries_in(model_root)?;
    let Some(model) = models.iter().find(|model| model.model_id == model_id) else {
        return Ok(false);
    };
    let shared: Vec<&str> = models
        .iter()
        .filter(|other| {
            other.installed && other.family == model.family && other.model_id != model.model_id
        })
        .flat_map(|other| other.files.iter().map(|file| file.filename.as_str()))
        .collect();
    let directory = model_root.join(&model.family);
    for file in &model.files {
        if shared.contains(&file.filename.as_str()) {
            continue;
        }
        let path = directory.join(&file.filename);
        if path.is_file() {
            std::fs::remove_file(&path)?;
        }
    }
    Ok(true)
}

fn resolve_runtime_path(
    explicit: Option<&Path>,
    engine_root: Option<&Path>,
    development: Option<&Path>,
    available: &[PathBuf],
    name: &str,
) -> Option<PathBuf> {
    let mut candidates = Vec::new();
    if let Some(path) = explicit {
        candidates.push(path.to_path_buf());
    }
    if let Some(root) = engine_root {
        candidates.push(root.join("_internal/edit").join(name));
        candidates.push(root.join("edit").join(name));
    }
    if let Some(root) = development {
        candidates.push(root.join(name));
    }
    candidates.into_iter().find(|path| available.contains(path))
}

pub fn runtime_path(paths: &AppPaths, engine_root: Option<&Path>) -> String {
    let name = if cfg!(windows) {
        "sd-cli.exe"
    } else {
        "sd-cli"
    };
    let explicit = std::env::var_os("LOCALSR_EDIT_RUNTIME").map(PathBuf::from);
    #[cfg(debug_assertions)]
    let development = Some(paths.repo_root.join(".cache/edit-runtime"));
    #[cfg(not(debug_assertions))]
    let development: Option<PathBuf> = {
        let _ = paths;
        None
    };
    let mut available = Vec::new();
    if let Some(path) = explicit.as_ref().filter(|path| path.is_file()) {
        available.push(path.clone());
    }
    if let Some(root) = engine_root {
        for directory in ["_internal/edit", "edit"] {
            let path = root.join(directory).join(name);
            if path.is_file() {
                available.push(path);
            }
        }
    }
    if let Some(root) = development.as_ref() {
        let path = root.join(name);
        if path.is_file() {
            available.push(path);
        }
    }
    resolve_runtime_path(
        explicit.as_deref(),
        engine_root,
        development.as_deref(),
        &available,
        name,
    )
    .map(|path| path.to_string_lossy().into_owned())
    .unwrap_or_default()
}

pub fn max_catalog_references() -> usize {
    bundled_entries()
        .map(|entries| {
            entries
                .iter()
                .filter(|model| model.kind.is_none())
                .map(|model| model.max_references as usize)
                .max()
                .unwrap_or(0)
        })
        .unwrap_or(0)
}

pub fn model_reference_limit(model: &EditModel) -> usize {
    if model.model_id == CUSTOM_EDIT_MODEL_ID {
        0
    } else {
        model.max_references as usize
    }
}

pub fn validate(input: &StartEditInput, model: &EditModel) -> Result<(), String> {
    // Expand fills the new area by itself: its prompt is optional.
    if (input.prompt.trim().is_empty() && input.expand.is_none())
        || input.prompt.chars().count() > 4000
        || input.prompt.contains('\0')
    {
        return Err("Describe the edit in 1–4000 characters.".into());
    }
    if let Some(expand) = &input.expand {
        if model.family != "flux2-klein-4b" {
            return Err("Expand needs FLUX.2 klein 4B.".into());
        }
        if expand.total() == 0 {
            return Err("Expand adds nothing: make at least one side larger.".into());
        }
        if !input.reference_ids.is_empty() {
            return Err("Expand uses no reference images.".into());
        }
        if input.speed != "full" {
            return Err("Expand has its own speed; do not combine it with Quick.".into());
        }
        if input.media_ids.len() > 1 {
            return Err("Expand works on one photo at a time.".into());
        }
    }
    match input.speed.parse::<crate::protocol::EditSpeed>() {
        Err(_) => return Err("Turn Lightning on or off for the edit.".into()),
        // The Lightning file is made for the catalog's bundles of its family, not your own files.
        Ok(crate::protocol::EditSpeed::Lightning) if model.model_id == CUSTOM_EDIT_MODEL_ID => {
            return Err(format!(
                "Lightning is not available for {}. Turn Lightning off.",
                model.name
            ));
        }
        Ok(_) => {}
    }
    let steps = crate::steps::registry();
    if !steps.param_has_int_choice("edit", "max_dimension", input.max_dimension)
        || !steps.param_int_in_range("edit", "steps", input.steps)
        || !steps.param_int_in_range("edit", "seed", input.seed)
    {
        return Err("Invalid edit size, step count, or seed.".into());
    }
    let cpu_route = input.device == "cpu" && model.cpu_fallback;
    let supported =
        is_edit_gpu_id(&input.device) || input.device == "cpu" && model.cpu_only || cpu_route;
    if cpu_route && input.expand.is_some() {
        return Err(
            "Expand needs an Apple, NVIDIA or AMD GPU. On the CPU, FLUX.2 klein 4B edits but does not expand."
                .into(),
        );
    }
    if !supported {
        return Err(
            "This model needs an Apple or NVIDIA/AMD GPU. Use Mage-Flow on CPU or Upscale & restore."
                .into(),
        );
    }
    if model.terms_acceptance_required && !input.accepted_terms {
        return Err("Review and accept the editing model's license first.".into());
    }
    if !model.installed {
        return Err("Download all components of the editing model first.".into());
    }
    if input
        .edit_text_encoder
        .parse::<crate::protocol::EditPlacement>()
        .is_err()
        || input
            .edit_vae
            .parse::<crate::protocol::EditPlacement>()
            .is_err()
    {
        return Err("Invalid text encoder or VAE placement.".into());
    }
    if let Some(limit_mb) = input.edit_vram_limit_mb {
        if limit_mb != 0 && limit_mb < 1024 {
            return Err("Edit VRAM limit must be 0 (automatic) or at least 1024 MiB.".into());
        }
    }
    let max_refs = model_reference_limit(model);
    if input.reference_ids.len() > max_refs {
        if max_refs == 0 {
            return Err("This model takes no references. Remove them first.".into());
        }
        let phrase = if max_refs == 1 {
            "1 reference".to_string()
        } else {
            format!("{max_refs} references")
        };
        return Err(format!("This model takes {phrase}. Remove one first."));
    }
    if !input.user_loras.is_empty() {
        if model.runtime.as_deref() == Some("kandinsky5_i2i") {
            return Err("LoRAs are unavailable for this model.".into());
        }
        if input.expand.is_some() {
            return Err("Expand cannot be combined with user LoRAs.".into());
        }
        if input.user_loras.len() > MAX_USER_LORAS {
            return Err(format!("You can add up to {MAX_USER_LORAS} LoRAs."));
        }
        for entry in &input.user_loras {
            if !entry.weight.is_finite()
                || !(MIN_USER_LORA_WEIGHT..=MAX_USER_LORA_WEIGHT).contains(&entry.weight)
            {
                return Err("LoRA strength must be between 0 and 2.".into());
            }
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use crate::test_sparse::SparseLen;
    #[test]
    fn desktop_preserves_worker_edit_plans_and_refusals() {
        let cases: serde_json::Value = serde_json::from_str(include_str!(
            "../../../tests/fixtures/edit_memory_cases.json"
        ))
        .unwrap();
        for case in cases["live"].as_array().unwrap() {
            let reply: EditMemoryPreviewReply = serde_json::from_value(serde_json::json!({
                "device": case["device"],
                "busy": false,
                "results": case["results"],
            }))
            .unwrap();
            for result in reply.results {
                if let Some(plan) = result.plan {
                    assert_eq!(result.required_bytes, plan.required_ram + plan.reserve_ram);
                    assert!(
                        result.sizes.contains(&plan.max_dimension),
                        "{}",
                        case["name"]
                    );
                    assert!(result.available_ram >= result.required_bytes);
                    if result.device == "cpu" {
                        // Mage-Flow everywhere, FLUX.2 klein 4B where no GPU can edit.
                        assert!(
                            runs_on_cpu(&result.model_id) || has_cpu_fallback(&result.model_id)
                        );
                    }
                } else if let Some(size) = result.smaller_size {
                    assert!(result.reason == "host_memory" || result.reason == "size_limit");
                    assert!(result.sizes.contains(&size));
                } else {
                    // A refusal with no plan and no smaller size still says why.
                    assert!(!result.reason.is_empty(), "{}", case["name"]);
                    assert!(!result.message.is_empty(), "{}", case["name"]);
                }
            }
        }
    }

    #[test]
    fn only_the_catalogs_cpu_only_bundle_runs_on_the_cpu_everywhere() {
        let models: Vec<EditModel> = bundled_entries().unwrap().to_vec();
        let cpu: Vec<&str> = models
            .iter()
            .filter(|model| model.cpu_only)
            .map(|model| model.model_id.as_str())
            .collect();
        assert_eq!(cpu, ["mage_flow_edit_turbo_q6_k"]);
        for model in &models {
            assert_eq!(
                runs_on_cpu(&model.model_id),
                model.cpu_only,
                "{}",
                model.model_id
            );
        }
        assert!(!runs_on_cpu(CUSTOM_EDIT_MODEL_ID));
        assert!(!runs_on_cpu("no_such_model"));
        // The flag reaches the window, and only where it is set.
        let json = serde_json::to_value(&models).unwrap();
        let flagged = json
            .as_array()
            .unwrap()
            .iter()
            .filter(|entry| entry.get("cpu_only") == Some(&serde_json::json!(true)))
            .count();
        assert_eq!(flagged, 1);
        assert!(json[0].get("cpu_only").is_none());
    }

    #[test]
    fn an_edit_request_runs_on_the_cpu_for_the_mage_bundle_and_your_own_mage_files() {
        use serde_json::json;
        assert!(request_runs_on_cpu(
            &json!({"model_id": "mage_flow_edit_turbo_q6_k"})
        ));
        assert!(request_runs_on_cpu(
            &json!({"model_id": CUSTOM_EDIT_MODEL_ID, "family": "mage-flow-edit-turbo"})
        ));
        assert!(!request_runs_on_cpu(
            &json!({"model_id": CUSTOM_EDIT_MODEL_ID, "family": "qwen-image-edit-2511"})
        ));
        assert!(!request_runs_on_cpu(
            &json!({"model_id": CUSTOM_EDIT_MODEL_ID})
        ));
        assert!(!request_runs_on_cpu(
            &json!({"model_id": "qwen_edit_2511_q4_k_m"})
        ));
        assert!(!request_runs_on_cpu(&json!({})));
    }

    #[test]
    fn your_own_mage_files_run_on_the_cpu_like_the_catalog_bundle() {
        let dir = tempfile::tempdir().unwrap();
        let file = |name: &str| {
            let path = dir.path().join(name);
            std::fs::write(&path, vec![1u8; 4096]).unwrap();
            path.to_string_lossy().into_owned()
        };
        let own = |family: &str| {
            custom_edit_model(&CustomEditModel {
                family: family.into(),
                diffusion_path: file("d.gguf"),
                text_encoder_path: file("t.gguf"),
                vision_path: file("v.gguf"),
                vae_path: file("vae.safetensors"),
            })
            .unwrap()
        };
        assert!(own("mage-flow-edit-turbo").cpu_only);
        assert!(!own("flux2-klein").cpu_only);
        assert!(!own("qwen-image-edit-2511").cpu_only);
    }

    #[test]
    fn runtime_follows_engine_and_explicit_choice_wins() {
        use super::*;
        let cpu = Path::new("/engines/cpu");
        let cuda = Path::new("/engines/cuda");
        let old = cpu.join("_internal/edit/sd-cli");
        let new = cuda.join("_internal/edit/sd-cli");
        let chosen = PathBuf::from("/chosen/sd-cli");
        let available = vec![old.clone(), new.clone(), chosen.clone()];
        assert_eq!(
            resolve_runtime_path(None, Some(cpu), None, &available, "sd-cli"),
            Some(old.clone())
        );
        assert_eq!(
            resolve_runtime_path(None, Some(cuda), None, &available, "sd-cli"),
            Some(new.clone())
        );
        assert_eq!(
            resolve_runtime_path(None, Some(cuda), None, &[old], "sd-cli"),
            None
        );
        assert_eq!(
            resolve_runtime_path(Some(&chosen), Some(cuda), None, &available, "sd-cli"),
            Some(chosen)
        );
    }

    use super::*;

    fn install(paths: &AppPaths, model: &EditModel) {
        let directory = paths.model_root.join(&model.family);
        std::fs::create_dir_all(&directory).unwrap();
        for file in &model.files {
            let handle = std::fs::File::create(directory.join(&file.filename)).unwrap();
            handle.set_sparse_len(file.size_bytes).unwrap();
        }
    }

    #[test]
    fn recorded_edit_jobs_are_labelled_with_the_bundle_name() {
        let models: Vec<EditModel> = bundled_entries().unwrap().to_vec();
        assert_eq!(
            model_name(&models[0].model_id).as_deref(),
            Some(models[0].name.as_str())
        );
        assert_eq!(model_name("no-such-bundle"), None);
    }

    #[test]
    fn removing_a_bundle_keeps_components_shared_with_an_installed_sibling() {
        let directory = tempfile::tempdir().unwrap();
        let paths = AppPaths::under(directory.path());
        let models: Vec<EditModel> = bundled_entries().unwrap().to_vec();
        let (q2, q3) = (&models[0], &models[1]);
        assert_eq!(q2.family, q3.family);
        install(&paths, q2);
        install(&paths, q3);
        let installed = |id: &str| {
            catalog(&paths)
                .unwrap()
                .iter()
                .any(|m| m.model_id == id && m.installed)
        };
        assert!(installed(&q2.model_id) && installed(&q3.model_id));

        assert!(remove_bundle(&paths, &q2.model_id).unwrap());
        assert!(!installed(&q2.model_id));
        assert!(
            installed(&q3.model_id),
            "shared encoder and VAE must survive"
        );

        assert!(remove_bundle(&paths, &q3.model_id).unwrap());
        assert!(!installed(&q3.model_id));
        assert!(std::fs::read_dir(paths.model_root.join(&q3.family))
            .unwrap()
            .next()
            .is_none());
        assert!(!remove_bundle(&paths, "not-a-model").unwrap());
    }

    #[test]
    fn all_edit_bundles_pin_each_component_under_an_open_license() {
        let entries: Vec<EditModel> = bundled_entries().unwrap().to_vec();
        // 13 bundles, the Lightning add-on, the Expand add-on and 3 step models.
        assert_eq!(entries.len(), 18);
        let (step_models, entries): (Vec<EditModel>, Vec<EditModel>) = entries
            .into_iter()
            .partition(|model| model.kind.as_deref() == Some(STEP_MODEL_KIND));
        assert_eq!(step_models.len(), 3);
        let (addons, models): (Vec<EditModel>, Vec<EditModel>) =
            entries.into_iter().partition(|model| model.kind.is_some());
        assert_eq!(models.len(), 13);
        let (task_addons, addons): (Vec<EditModel>, Vec<EditModel>) = addons
            .into_iter()
            .partition(|model| model.kind.as_deref() == Some(TASK_ADDON_KIND));
        let [expand] = task_addons.as_slice() else {
            panic!("one task add-on")
        };
        assert_eq!(expand.model_id, "flux2_klein_4b_expand");
        assert_eq!(expand.task.as_deref(), Some(EXPAND_TASK));
        assert_eq!(expand.files.len(), 1);
        assert_eq!(expand.files[0].size_bytes, 76_038_936);
        assert_eq!(
            expand.files[0].sha256,
            "b8a5142b40f2e24aa1f5cfd0710323188836f49ea70b15b5f85b1e364316bc5b"
        );
        assert!(expand.files[0]
            .download_url
            .contains("/resolve/b11770ac6a3cf9325dcf81742c12b1c4e257880f/"));
        assert_eq!(expand.license_name, "Apache-2.0");
        let [addon] = addons.as_slice() else {
            panic!("one speed add-on")
        };
        assert_eq!(addon.files.len(), 1);
        assert_eq!(addon.files[0].role, "lora");
        assert_eq!(addon.files[0].sha256.len(), 64);
        assert!(!addon.files[0].download_url.contains("/resolve/main/"));
        assert_eq!((addon.default_steps, addon.cfg_scale), (4, 1.0));
        assert_eq!(addon.license_name, "Apache-2.0");
        assert_eq!(addon.commercial_use_allowed, Some(true));
        assert!(addon.automated_download_allowed && !addon.terms_acceptance_required);
        for model in models {
            // Qwen and Mage-Flow carry a vision projector; FLUX.2/FLUX.3 klein edit without one;
            // Kandinsky 5.0 I2I Lite pins its DiT, 4 Qwen2.5-VL shards + tokenizer, CLIP + tokenizer,
            // and the Apache-2.0 FLUX.1-schnell VAE (11 files).
            assert_eq!(
                model.files.len(),
                if model.family == "kandinsky-5-i2i-lite" {
                    11
                } else if model.family.starts_with("flux2") || model.family == "flux-3-image-klein"
                {
                    3
                } else {
                    4
                }
            );
            assert!((1..=60).contains(&model.default_steps) && model.cfg_scale >= 1.0);
            for file in &model.files {
                assert_eq!(file.sha256.len(), 64);
                assert!(file.download_url.starts_with("https://huggingface.co/"));
                assert!(!file.download_url.contains("/resolve/main/"));
            }
            assert!(!model.author.is_empty());
            assert!(model.source_url.starts_with("https://"));
            assert!(model.license_url.starts_with("https://"));
            if model.family == "flux-3-image-klein" {
                assert_eq!(model.license_name, "FLUX Kommunity License v1.0");
                assert_eq!(model.commercial_use_allowed, Some(false));
                assert!(model.attribution_required);
                assert!(model.terms_acceptance_required);
                for file in &model.files {
                    assert!(!file.download_url.contains("HerRei/localsr-models"));
                }
            } else {
                // Default built-in bundles stay 100% open-licensed without terms gates.
                assert!(matches!(
                    model.license_name.as_str(),
                    "Apache-2.0" | "MIT" | "MIT AND Apache-2.0"
                ));
                assert_eq!(
                    model.commercial_use_allowed,
                    Some(model.family != "mage-flow-edit-turbo")
                );
                // MIT included: the Model Library keeps the copyright and permission notice.
                assert!(model.attribution_required);
                assert!(!model.terms_acceptance_required);
            }
        }
    }

    #[test]
    fn qwen_small_is_a_size_of_the_family_beside_q2_k_and_shares_its_other_files() {
        let directory = tempfile::tempdir().unwrap();
        let paths = AppPaths::under(directory.path());
        let find = |id: &str| {
            catalog(&paths)
                .unwrap()
                .into_iter()
                .find(|model| model.model_id == id)
                .unwrap()
        };
        let (q2, small) = (find("qwen_edit_2511_q2_k"), find("qwen_edit_2511_small"));
        assert_eq!(small.family, q2.family);
        assert_eq!(small.alternative_to.as_deref(), Some("qwen_edit_2511_q2_k"));
        assert_eq!(small.variant_name.as_deref(), Some("Small"));
        assert_eq!(
            (q2.alternative_to.as_deref(), q2.variant_name.as_deref()),
            (None, None)
        );
        let diffusion = |model: &EditModel| {
            model
                .files
                .iter()
                .find(|file| file.role == "diffusion")
                .unwrap()
                .clone()
        };
        assert_eq!(diffusion(&small).filename, "qwen16-M-imat.gguf");
        assert_eq!(diffusion(&small).size_bytes, 6_861_712_576);
        assert_eq!(
            diffusion(&small).sha256,
            "137c641553f851362b23871680a339540df287fe44f86321c275056058273fba"
        );
        // The three other components are the same entries: one file on disk, one download.
        for role in ["text_encoder", "vision", "vae"] {
            let of = |model: &EditModel| {
                model
                    .files
                    .iter()
                    .find(|file| file.role == role)
                    .map(|file| (file.filename.clone(), file.size_bytes, file.sha256.clone()))
            };
            assert_eq!(of(&small), of(&q2), "{role}");
        }
        assert!(
            small.min_unified_memory_gb > 0 && small.peak_unified_bytes < q2.peak_unified_bytes
        );
        // Installed Q2_K alone does not make Small installed; its own file does, with no copy
        // of the shared files.
        install(&paths, &q2);
        assert!(find("qwen_edit_2511_q2_k").installed && !find("qwen_edit_2511_small").installed);
        let own = paths
            .model_root
            .join(&small.family)
            .join("qwen16-M-imat.gguf");
        std::fs::File::create(&own)
            .unwrap()
            .set_sparse_len(6_861_712_576)
            .unwrap();
        assert!(find("qwen_edit_2511_small").installed);
        // Removing Small keeps what Q2_K uses; removing Q2_K then keeps nothing of Small's.
        assert!(remove_bundle(&paths, "qwen_edit_2511_small").unwrap());
        assert!(!own.exists() && find("qwen_edit_2511_q2_k").installed);
        // The window receives the two catalog fields.
        let json = serde_json::to_value(&small).unwrap();
        assert_eq!(json["alternative_to"], "qwen_edit_2511_q2_k");
        assert_eq!(json["variant_name"], "Small");
        assert!(serde_json::to_value(&q2)
            .unwrap()
            .get("alternative_to")
            .is_none());
    }

    #[test]
    fn reflections_sizes_are_step_models_and_share_the_family_files() {
        let directory = tempfile::tempdir().unwrap();
        let paths = AppPaths::under(directory.path());
        let sizes = step_models_in(&paths.model_root).unwrap();
        let ids: Vec<&str> = sizes.iter().map(|model| model.model_id.as_str()).collect();
        assert_eq!(ids, ["windowseat_q4", "windowseat_q3", "windowseat_q2"]);
        for model in &sizes {
            assert_eq!(model.task.as_deref(), Some("dereflect"));
            assert_eq!(model.family, "windowseat-reflection");
            let roles: Vec<&str> = model.files.iter().map(|file| file.role.as_str()).collect();
            assert_eq!(roles, ["diffusion", "vae", "conditioning"]);
            assert!(model.min_vram_gb >= 8 && model.automated_download_allowed);
            assert_eq!(model.license_name, "Apache-2.0");
            assert!(model.attribution_required);
        }
        // Never a model to edit with, nor an add-on.
        let listed: Vec<String> = catalog(&paths)
            .unwrap()
            .into_iter()
            .chain(addons_in(&paths.model_root).unwrap())
            .map(|model| model.model_id)
            .collect();
        assert!(sizes.iter().all(|size| !listed.contains(&size.model_id)));
        assert!(model_name("windowseat_q4").is_none());
        assert!(step_model(&sizes, "dereflect", "windowseat_q3").is_some());
        assert!(step_model(&sizes, "lowlight", "windowseat_q3").is_none());
        assert!(is_step_model("dereflect", "windowseat_q2"));
        assert!(!is_step_model("dereflect", "qwen_edit_2511_q2_k"));
        // Removing one size keeps the VAE and the conditioning file another size uses.
        for model in sizes
            .iter()
            .filter(|model| model.model_id != "windowseat_q4")
        {
            install(&paths, model);
        }
        assert!(remove_bundle(&paths, "windowseat_q3").unwrap());
        let folder = paths.model_root.join("windowseat-reflection");
        let q3 = &sizes[1];
        assert!(!folder.join(&q3.files[0].filename).exists());
        assert!(folder.join(&q3.files[1].filename).exists());
        assert!(folder.join(&q3.files[2].filename).exists());
        let q2 = step_models_in(&paths.model_root)
            .unwrap()
            .into_iter()
            .find(|model| model.model_id == "windowseat_q2")
            .unwrap();
        assert!(q2.installed);
    }

    #[test]
    fn the_lightning_add_on_is_listed_apart_from_the_edit_models_and_installs_like_one() {
        let directory = tempfile::tempdir().unwrap();
        let paths = AppPaths::under(directory.path());
        let models = catalog(&paths).unwrap();
        let addons = addons_in(&paths.model_root).unwrap();
        // Never a model to pick: not among the bundles, no label for a recorded job.
        assert!(models.iter().all(|model| model.kind.is_none()));
        assert!(!models
            .iter()
            .any(|model| model.model_id == "qwen_edit_2511_lightning_4step"));
        assert_eq!(model_name("qwen_edit_2511_lightning_4step"), None);
        let [addon] = addons.as_slice() else {
            panic!("one speed add-on")
        };
        assert_eq!(addon.model_id, "qwen_edit_2511_lightning_4step");
        assert_eq!(addon.kind.as_deref(), Some(SPEED_ADDON_KIND));
        assert_eq!(addon.total_size_bytes, 849_608_296);
        assert!(!addon.installed);
        assert_eq!(addon_file(&paths.model_root, addon), None);
        let qwen = models
            .iter()
            .find(|model| model.model_id == "qwen_edit_2511_q2_k")
            .unwrap();
        assert_eq!(
            speed_addon(&addons, &qwen.family, LIGHTNING_SPEED).map(|a| &a.model_id),
            Some(&addon.model_id)
        );
        assert!(speed_addon(&addons, "flux2-klein-4b", LIGHTNING_SPEED).is_none());
        assert!(speed_addon(&addons, &qwen.family, "full").is_none());

        // Downloaded into the family's folder beside an installed bundle, then removed alone.
        install(&paths, qwen);
        install(&paths, addon);
        let addons = addons_in(&paths.model_root).unwrap();
        assert!(addons[0].installed);
        assert_eq!(
            addon_file(&paths.model_root, &addons[0]),
            Some(
                paths
                    .model_root
                    .join("qwen-image-edit-2511")
                    .join("Qwen-Image-Edit-2511-Lightning-4steps-V1.0-bf16.safetensors")
            )
        );
        assert!(remove_bundle(&paths, "qwen_edit_2511_lightning_4step").unwrap());
        assert!(!addons_in(&paths.model_root).unwrap()[0].installed);
        assert!(catalog(&paths)
            .unwrap()
            .iter()
            .any(|model| model.model_id == qwen.model_id && model.installed));
    }

    #[test]
    fn quick_is_the_default_unless_the_model_is_installed_without_its_add_on() {
        let entries: Vec<EditModel> = bundled_entries().unwrap().to_vec();
        let mut model = entries[0].clone();
        let mut addon = entries
            .iter()
            .find(|entry| entry.kind.is_some())
            .unwrap()
            .clone();
        let mut settings = UiSettings::default();
        assert_eq!(edit_speed(&settings, &model, &addon), "lightning");
        model.installed = true;
        assert_eq!(edit_speed(&settings, &model, &addon), "full");
        addon.installed = true;
        assert_eq!(edit_speed(&settings, &model, &addon), "lightning");
        addon.installed = false;
        settings.edit_speed = Some("lightning".into());
        assert_eq!(edit_speed(&settings, &model, &addon), "lightning");
        settings.edit_speed = Some("full".into());
        model.installed = false;
        assert_eq!(edit_speed(&settings, &model, &addon), "full");
    }

    #[test]
    fn edit_validation_requires_a_complete_bundle_and_explicit_license_acceptance() {
        let mut models: Vec<EditModel> = bundled_entries().unwrap().to_vec();
        let model = &mut models[0];
        model.terms_acceptance_required = true;
        let mut input = StartEditInput {
            then_upscale: false,
            then_scale: None,
            media_id: "image".into(),
            media_ids: Vec::new(),
            launch_ids: Vec::new(),
            model_id: model.model_id.clone(),
            prompt: "Replace the background.".into(),
            runtime_path: "sd-cli".into(),
            device: "mps".into(),
            max_dimension: 512,
            steps: 40,
            seed: 42,
            accepted_terms: false,
            output_directory: String::new(),
            ask_output_directory: None,
            edit_text_encoder: "auto".into(),
            edit_vae: "auto".into(),
            edit_vram_limit_mb: None,
            edit_allow_any_size: None,
            edit_allow_over_minimum: None,
            speed: "full".into(),
            reference_ids: Vec::new(),
            expand: None,
            user_loras: Vec::new(),
        };
        assert!(validate(&input, model).unwrap_err().contains("license"));
        input.accepted_terms = true;
        assert!(validate(&input, model).unwrap_err().contains("Download"));
        model.installed = true;
        assert!(validate(&input, model).is_ok());
        input.edit_vae = "tpu".into();
        assert!(validate(&input, model).is_err());
        input.edit_vae = "auto".into();
        input.prompt = " ".into();
        assert!(validate(&input, model).is_err());
        input.prompt = "Edit".into();
        input.speed = "turbo".into();
        assert!(validate(&input, model)
            .unwrap_err()
            .contains("Turn Lightning on or off"));
        input.speed = "lightning".into();
        assert!(validate(&input, model).is_ok());
        input.device = "cpu".into();
        assert!(validate(&input, model).is_err());
        let mut mage = bundled_entries()
            .unwrap()
            .iter()
            .find(|model| model.cpu_only)
            .unwrap()
            .clone();
        mage.installed = true;
        input.speed = "full".into();
        input.model_id.clone_from(&mage.model_id);
        assert!(validate(&input, &mage).is_ok());
    }

    fn cpu_route_device(id: &str, integrated: bool) -> DeviceInfo {
        DeviceInfo {
            id: id.into(),
            device_type: id.split(':').next().unwrap_or(id).into(),
            name: id.into(),
            total_memory: 8 * GIB,
            is_integrated: integrated,
            ..DeviceInfo::default()
        }
    }

    fn cpu_route_capabilities(devices: Vec<DeviceInfo>) -> CapabilityInfo {
        CapabilityInfo {
            system_ram_total: 16 * GIB,
            devices,
            ..CapabilityInfo::default()
        }
    }

    #[test]
    fn a_pc_without_an_editing_gpu_gets_klein_on_the_cpu() {
        let models: Vec<EditModel> = bundled_entries().unwrap().to_vec();
        let fallback: Vec<&str> = models
            .iter()
            .filter(|model| model.cpu_fallback)
            .map(|model| model.model_id.as_str())
            .collect();
        assert_eq!(fallback, ["flux2_klein_4b_q4_0", "flux2_klein_4b_q8_0"]);
        let features = vec![CPU_FALLBACK_FEATURE.to_string()];
        let cpu_ids = |models: Vec<EditModel>| -> Vec<String> {
            models
                .into_iter()
                .filter(|model| model.cpu_only && model.kind.is_none())
                .map(|model| model.model_id)
                .collect()
        };
        // Only the CPU, or beside it a device editing cannot use: klein runs on the CPU.
        for devices in [
            vec![cpu_route_device("cpu", false)],
            vec![
                cpu_route_device("cpu", false),
                cpu_route_device("directml:0", false),
            ],
            vec![
                cpu_route_device("cpu", false),
                cpu_route_device("cuda:0", true),
            ],
        ] {
            let here =
                on_this_computer(models.clone(), &cpu_route_capabilities(devices), &features);
            assert_eq!(
                cpu_ids(here),
                [
                    "flux2_klein_4b_q4_0",
                    "flux2_klein_4b_q8_0",
                    "mage_flow_edit_turbo_q6_k"
                ]
            );
        }
        // A GPU that can edit, an engine without the route, or devices not known yet: as listed.
        let gpu = cpu_route_capabilities(vec![
            cpu_route_device("cpu", false),
            cpu_route_device("cuda:0", false),
        ]);
        let mac = cpu_route_capabilities(vec![cpu_route_device("mps", false)]);
        let listed = cpu_ids(models.clone());
        assert_eq!(listed, ["mage_flow_edit_turbo_q6_k"]);
        assert_eq!(
            cpu_ids(on_this_computer(models.clone(), &gpu, &features)),
            listed
        );
        assert_eq!(
            cpu_ids(on_this_computer(models.clone(), &mac, &features)),
            listed
        );
        let cpu = cpu_route_capabilities(vec![cpu_route_device("cpu", false)]);
        assert_eq!(cpu_ids(on_this_computer(models.clone(), &cpu, &[])), listed);
        assert_eq!(
            cpu_ids(on_this_computer(
                models,
                &CapabilityInfo::detecting(),
                &features
            )),
            listed
        );
    }

    #[test]
    fn a_klein_edit_asked_for_the_cpu_runs_there_and_does_not_expand() {
        let request =
            |device: &str| serde_json::json!({"model_id": "flux2_klein_4b_q4_0", "device": device});
        assert!(request_runs_on_cpu(&request("cpu")));
        assert!(request_runs_on_cpu(&request("directml:0")));
        assert!(!request_runs_on_cpu(&request("cuda:0")));
        assert!(!request_runs_on_cpu(&request("mps")));
        let qwen = serde_json::json!({"model_id": "qwen_edit_2511_q2_k", "device": "cpu"});
        assert!(!request_runs_on_cpu(&qwen));

        let mut klein = bundled_entries()
            .unwrap()
            .iter()
            .find(|model| model.model_id == "flux2_klein_4b_q4_0")
            .unwrap()
            .clone();
        klein.installed = true;
        let mut input = StartEditInput {
            then_upscale: false,
            then_scale: None,
            media_id: "image".into(),
            media_ids: Vec::new(),
            launch_ids: Vec::new(),
            model_id: klein.model_id.clone(),
            prompt: "Add snow.".into(),
            runtime_path: "sd-cli".into(),
            device: "cpu".into(),
            max_dimension: 512,
            steps: 4,
            seed: 42,
            accepted_terms: false,
            output_directory: String::new(),
            ask_output_directory: None,
            edit_text_encoder: "auto".into(),
            edit_vae: "auto".into(),
            edit_vram_limit_mb: None,
            edit_allow_any_size: None,
            edit_allow_over_minimum: None,
            speed: "full".into(),
            reference_ids: Vec::new(),
            expand: None,
            user_loras: Vec::new(),
        };
        assert!(validate(&input, &klein).is_ok());
        input.prompt = String::new();
        input.expand = Some(ExpandInput {
            left: 100,
            top: 0,
            right: 0,
            bottom: 0,
        });
        assert!(validate(&input, &klein)
            .unwrap_err()
            .starts_with("Expand needs an Apple, NVIDIA or AMD GPU."));
        input.device = "cuda:0".into();
        assert!(validate(&input, &klein).is_ok());
    }

    #[test]
    fn the_cpu_route_checks_system_memory_before_start() {
        let klein = bundled_entries()
            .unwrap()
            .iter()
            .find(|model| model.model_id == "flux2_klein_4b_q4_0")
            .unwrap()
            .clone();
        let cpu = cpu_route_device("cpu", false);
        let mut capabilities = cpu_route_capabilities(vec![cpu.clone()]);
        // The whole 4.93 GiB bundle at 512 px and 4 GiB for the system: 8.5 GiB free is too
        // little (edit_memory.cpu_route_memory).
        capabilities.system_ram_available = 17 * GIB / 2;
        let refused =
            validate_edit_memory(&klein, &capabilities, &cpu, 512, false, false).unwrap_err();
        assert!(refused.contains("needs about 8.9 GB of RAM"), "{refused}");
        capabilities.system_ram_available = 9 * GIB;
        assert!(validate_edit_memory(&klein, &capabilities, &cpu, 512, false, false).is_ok());
    }

    #[test]
    fn expand_needs_klein_one_photo_no_references_and_may_have_no_prompt() {
        let mut models: Vec<EditModel> = bundled_entries().unwrap().to_vec();
        let klein = models
            .iter_mut()
            .find(|model| model.model_id == "flux2_klein_4b_q4_0")
            .unwrap();
        klein.installed = true;
        let klein = klein.clone();
        let mut qwen = models
            .iter()
            .find(|model| model.family == "qwen-image-edit-2511" && model.kind.is_none())
            .unwrap()
            .clone();
        qwen.installed = true;
        let mut input = StartEditInput {
            then_upscale: false,
            then_scale: None,
            media_id: "image".into(),
            media_ids: Vec::new(),
            launch_ids: Vec::new(),
            model_id: klein.model_id.clone(),
            prompt: String::new(),
            runtime_path: "sd-cli".into(),
            device: "mps".into(),
            max_dimension: 512,
            steps: 4,
            seed: 42,
            accepted_terms: false,
            output_directory: String::new(),
            ask_output_directory: None,
            edit_text_encoder: "auto".into(),
            edit_vae: "auto".into(),
            edit_vram_limit_mb: None,
            edit_allow_any_size: None,
            edit_allow_over_minimum: None,
            speed: "full".into(),
            reference_ids: Vec::new(),
            expand: None,
            user_loras: Vec::new(),
        };
        // Without expand an empty prompt is still refused.
        assert!(validate(&input, &klein).unwrap_err().contains("Describe"));
        input.expand = Some(ExpandInput {
            left: 100,
            top: 0,
            right: 100,
            bottom: 0,
        });
        assert!(validate(&input, &klein).is_ok());
        assert_eq!(
            validate(&input, &qwen).unwrap_err(),
            "Expand needs FLUX.2 klein 4B."
        );
        input.reference_ids = vec!["ref".into()];
        assert!(validate(&input, &klein).unwrap_err().contains("reference"));
        input.reference_ids.clear();
        input.media_ids = vec!["a".into(), "b".into()];
        assert!(validate(&input, &klein).unwrap_err().contains("one photo"));
        input.media_ids.clear();
        input.speed = "lightning".into();
        assert!(validate(&input, &klein).unwrap_err().contains("Quick"));
        input.speed = "full".into();
        input.expand = Some(ExpandInput {
            left: 0,
            top: 0,
            right: 0,
            bottom: 0,
        });
        assert!(validate(&input, &klein).unwrap_err().contains("nothing"));
    }

    #[test]
    fn expand_sides_are_capped_at_half_the_photo_like_the_engine_and_the_window() {
        let sides = |left, top, right, bottom| ExpandInput {
            left,
            top,
            right,
            bottom,
        };
        // 4000 x 3000: half is 2000 wide, 1500 high.
        assert!(sides(2000, 1500, 2000, 1500)
            .check_against_photo(4000, 3000)
            .is_ok());
        for over in [
            sides(2001, 0, 0, 0),
            sides(0, 1501, 0, 0),
            sides(0, 0, 2001, 0),
            sides(0, 0, 0, 1501),
        ] {
            let message = over.check_against_photo(4000, 3000).unwrap_err();
            assert!(message.contains("half of the photo"), "{message}");
        }
        // Odd sizes round down, as in the engine (103 px: 51) and the window.
        assert_eq!(ExpandInput::side_limit(103), 51);
        assert!(sides(51, 0, 51, 0).check_against_photo(103, 200).is_ok());
        assert!(sides(52, 0, 0, 0).check_against_photo(103, 200).is_err());
        // An unknown size is left to the engine.
        assert!(sides(9_999, 0, 0, 0).check_against_photo(0, 0).is_ok());
    }

    fn write_gguf_header(path: &Path, tensor_names: &[&str], model_name_meta: Option<&str>) {
        use std::io::Write;
        let mut f = File::create(path).unwrap();
        f.write_all(b"GGUF").unwrap();
        f.write_all(&3_u32.to_le_bytes()).unwrap();
        f.write_all(&(tensor_names.len() as u64).to_le_bytes())
            .unwrap();
        let kv_count: u64 = u64::from(model_name_meta.is_some());
        f.write_all(&kv_count.to_le_bytes()).unwrap();
        if let Some(name) = model_name_meta {
            let key = b"general.name";
            f.write_all(&(key.len() as u64).to_le_bytes()).unwrap();
            f.write_all(key).unwrap();
            f.write_all(&8_u32.to_le_bytes()).unwrap();
            f.write_all(&(name.len() as u64).to_le_bytes()).unwrap();
            f.write_all(name.as_bytes()).unwrap();
        }
        for name in tensor_names {
            f.write_all(&(name.len() as u64).to_le_bytes()).unwrap();
            f.write_all(name.as_bytes()).unwrap();
            f.write_all(&1_u32.to_le_bytes()).unwrap();
            f.write_all(&4_u64.to_le_bytes()).unwrap();
            f.write_all(&0_u32.to_le_bytes()).unwrap();
            f.write_all(&0_u64.to_le_bytes()).unwrap();
        }
    }

    #[test]
    fn custom_edit_model_uses_real_file_sizes_and_never_exposes_paths() {
        let dir = tempfile::tempdir().unwrap();
        let diff = dir.path().join("my-secret-qwen21.gguf");
        let te = dir.path().join("my-secret-te.gguf");
        let vis = dir.path().join("my-secret-mmproj.gguf");
        let vae = dir.path().join("my-secret-vae.safetensors");
        for (path, size) in [
            (&diff, 14 * GIB),
            (&te, 5 * GIB),
            (&vis, GIB),
            (&vae, 256 * 1024 * 1024),
        ] {
            File::create(path).unwrap().set_sparse_len(size).unwrap();
        }
        let custom = CustomEditModel {
            family: "qwen-image-2.1".into(),
            diffusion_path: diff.to_string_lossy().into_owned(),
            text_encoder_path: te.to_string_lossy().into_owned(),
            vision_path: vis.to_string_lossy().into_owned(),
            vae_path: vae.to_string_lossy().into_owned(),
        };
        let model = custom_edit_model(&custom).unwrap();
        assert_eq!(model.model_id, CUSTOM_EDIT_MODEL_ID);
        assert_eq!(model.default_steps, 40);
        assert_eq!(model.cfg_scale, 6.0);
        assert!(model.installed);
        assert_eq!(model.files.len(), 4);
        assert_eq!(model.total_size_bytes, 20 * GIB + 256 * 1024 * 1024);
        assert!(model.min_unified_memory_gb >= 32);
        assert!(model.min_vram_gb >= 16);
        let serialized = serde_json::to_string(&model).unwrap();
        assert!(!serialized.contains("my-secret"));

        // Removing a file marks the custom model incomplete without crashing.
        std::fs::remove_file(&vae).unwrap();
        assert!(!custom_edit_model(&custom).unwrap().installed);

        // FLUX.2 klein uses 3 roles (no vision projector) and defaults to 4 steps / CFG 1.0.
        let klein = custom_edit_model(&CustomEditModel {
            family: "flux2-klein".into(),
            diffusion_path: diff.to_string_lossy().into_owned(),
            text_encoder_path: te.to_string_lossy().into_owned(),
            vision_path: String::new(),
            vae_path: vis.to_string_lossy().into_owned(),
        })
        .unwrap();
        assert_eq!(klein.files.len(), 3);
        assert_eq!(klein.default_steps, 4);
        assert_eq!(klein.cfg_scale, 1.0);

        let mage = custom_edit_model(&CustomEditModel {
            family: "mage-flow-edit-turbo".into(),
            diffusion_path: diff.to_string_lossy().into_owned(),
            text_encoder_path: te.to_string_lossy().into_owned(),
            vision_path: vis.to_string_lossy().into_owned(),
            vae_path: vis.to_string_lossy().into_owned(),
        })
        .unwrap();
        assert_eq!(mage.files.len(), 4);
        assert_eq!(mage.default_steps, 4);
        assert_eq!(mage.cfg_scale, 1.0);

        // Small cards get 4 GB and 6 GB minimums from the 0.87 diffusion rule.
        File::create(&diff)
            .unwrap()
            .set_sparse_len(3 * GIB)
            .unwrap();
        assert_eq!(custom_edit_model(&custom).unwrap().min_vram_gb, 4);
        File::create(&diff)
            .unwrap()
            .set_sparse_len(4 * GIB)
            .unwrap();
        assert_eq!(custom_edit_model(&custom).unwrap().min_vram_gb, 6);
    }

    #[test]
    fn detects_edit_family_from_gguf_headers() {
        let dir = tempfile::tempdir().unwrap();
        let q21 = dir.path().join("q21.gguf");
        write_gguf_header(
            &q21,
            &["model.diffusion_model.txt_in.text_norm.weight"],
            None,
        );
        assert_eq!(detect_gguf_edit_family(&q21), Some("qwen-image-2.1"));

        let q2511 = dir.path().join("q2511.gguf");
        write_gguf_header(
            &q2511,
            &["model.diffusion_model.transformer_blocks.0.img_mod.1.weight"],
            None,
        );
        assert_eq!(
            detect_gguf_edit_family(&q2511),
            Some("qwen-image-edit-2511")
        );

        let mage = dir.path().join("mage.gguf");
        write_gguf_header(
            &mage,
            &[
                "model.diffusion_model.transformer_blocks.0.img_mod.1.weight",
                "model.diffusion_model.transformer_blocks.11.img_mod.1.weight",
            ],
            None,
        );
        assert_eq!(detect_gguf_edit_family(&mage), Some("mage-flow-edit-turbo"));

        let klein = dir.path().join("klein.gguf");
        write_gguf_header(
            &klein,
            &["model.diffusion_model.double_stream_modulation_img.lin.weight"],
            None,
        );
        assert_eq!(detect_gguf_edit_family(&klein), Some("flux2-klein"));

        let flux3 = dir.path().join("flux3.gguf");
        write_gguf_header(
            &flux3,
            &["model.diffusion_model.txt_mode_blocks.0.attn.qkv.weight"],
            None,
        );
        assert_eq!(detect_gguf_edit_family(&flux3), Some("flux3-klein"));

        let not_gguf = dir.path().join("other.safetensors");
        std::fs::write(&not_gguf, b"not gguf").unwrap();
        assert_eq!(detect_gguf_edit_family(&not_gguf), None);
    }

    #[cfg(unix)]
    #[test]
    fn load_check_validates_with_sd_cli_and_refuses_mismatch_or_error_without_leaking_names() {
        use std::os::unix::fs::PermissionsExt;

        let dir = tempfile::tempdir().unwrap();
        let diff = dir.path().join("private-qwen21.gguf");
        let te = dir.path().join("private-te.gguf");
        let vis = dir.path().join("private-mmproj.gguf");
        let vae = dir.path().join("private-vae.safetensors");
        for path in [&diff, &te, &vis, &vae] {
            std::fs::write(path, b"weights").unwrap();
        }
        let custom = CustomEditModel {
            family: "qwen-image-2.1".into(),
            diffusion_path: diff.to_string_lossy().into_owned(),
            text_encoder_path: te.to_string_lossy().into_owned(),
            vision_path: vis.to_string_lossy().into_owned(),
            vae_path: vae.to_string_lossy().into_owned(),
        };

        let make_script = |name: &str, body: &str| {
            let script = dir.path().join(name);
            std::fs::write(&script, format!("#!/bin/sh\n{body}\n")).unwrap();
            let mut perms = std::fs::metadata(&script).unwrap().permissions();
            perms.set_mode(0o755);
            std::fs::set_permissions(&script, perms).unwrap();
            script
        };

        let ok_cli = make_script(
            "sd-ok",
            "echo '[INFO] Version: Qwen Image 2.1 '\necho '[VERBOSE] model metadata validated; weights will be prepared lazily'",
        );
        assert!(verify_custom_edit_load(&ok_cli, &custom).is_ok());

        let mismatch_cli = make_script(
            "sd-mismatch",
            "echo '[INFO] Version: Flux.2 klein '\necho '[VERBOSE] model metadata validated'",
        );
        let mismatch = verify_custom_edit_load(&mismatch_cli, &custom).unwrap_err();
        assert!(mismatch.contains("Flux.2 klein"));
        assert!(!mismatch.contains("private-"));

        let fail_cli = make_script(
            "sd-fail",
            &format!(
                "echo '[ERROR] loading tensors from \"{}\" failed' >&2\nexit 1",
                vae.display()
            ),
        );
        let err = verify_custom_edit_load(&fail_cli, &custom).unwrap_err();
        assert!(err.contains("the VAE"));
        assert!(!err.contains("private-"));
    }

    proptest::proptest! {
        #[test]
        fn gguf_family_parser_never_panics_on_arbitrary_bytes(data in proptest::collection::vec(proptest::arbitrary::any::<u8>(), 0..512)) {
            let _ = detect_gguf_edit_family_bytes(&data);
        }

        #[test]
        fn gguf_family_parser_handles_mutated_headers(
            tail in proptest::collection::vec(proptest::arbitrary::any::<u8>(), 0..256),
            version in 0_u32..6,
            tensors in 0_u64..16,
            kvs in 0_u64..16,
        ) {
            let mut bytes = Vec::with_capacity(24 + tail.len());
            bytes.extend_from_slice(b"GGUF");
            bytes.extend_from_slice(&version.to_le_bytes());
            bytes.extend_from_slice(&tensors.to_le_bytes());
            bytes.extend_from_slice(&kvs.to_le_bytes());
            bytes.extend_from_slice(&tail);
            let _ = detect_gguf_edit_family_bytes(&bytes);
        }
    }

    fn memory_cases() -> serde_json::Value {
        serde_json::from_str(include_str!(
            "../../../tests/fixtures/edit_memory_cases.json"
        ))
        .unwrap()
    }

    /// The memory sizes of a case's files, as the engine's tests list them.
    fn case_files(case: &serde_json::Value) -> Vec<ModelFile> {
        use super::*;
        case["files"]
            .as_array()
            .unwrap()
            .iter()
            .map(|file| ModelFile {
                role: file["role"].as_str().unwrap().into(),
                filename: String::new(),
                size_bytes: file["size_bytes"].as_u64().unwrap(),
                sha256: String::new(),
                download_url: String::new(),
            })
            .collect()
    }

    #[test]
    fn the_host_estimates_of_custom_files_agree_with_the_engine() {
        use super::*;
        let cases = memory_cases();
        let tiers = |key: &str| -> Vec<u64> {
            cases[key]
                .as_array()
                .unwrap()
                .iter()
                .map(|value| value.as_u64().unwrap())
                .collect()
        };
        assert_eq!(tiers("mac_tiers"), MAC_TIERS);
        assert_eq!(tiers("gpu_tiers"), GPU_TIERS);
        for case in cases["reserves"].as_array().unwrap() {
            assert_eq!(
                reserve_for(
                    case["total"].as_u64().unwrap(),
                    case["unified"].as_bool().unwrap()
                ),
                case["reserve"].as_u64().unwrap(),
                "{case}"
            );
        }
        let customs = cases["custom"].as_array().unwrap();
        assert!(customs.len() >= 10);
        for case in customs {
            let files = case_files(case);
            assert_eq!(
                estimate_edit_memory(&files, true, 512),
                case["peak_unified_bytes"].as_u64().unwrap(),
                "{case}"
            );
            assert_eq!(
                custom_memory_tiers(&files),
                (
                    case["min_unified_memory_gb"].as_u64().unwrap(),
                    case["min_vram_gb"].as_u64().unwrap()
                ),
                "{case}"
            );
        }
    }

    #[test]
    fn the_catalog_carries_the_engines_peaks_to_the_window() {
        use super::*;
        let cases = memory_cases();
        let catalog: Vec<EditModel> = bundled_entries().unwrap().to_vec();
        let peaks = cases["peaks"].as_object().unwrap();
        let mut seen = 0;
        for model in catalog.iter().filter(|model| {
            !matches!(
                model.kind.as_deref(),
                Some(SPEED_ADDON_KIND | TASK_ADDON_KIND)
            )
        }) {
            let expected = &peaks[&model.model_id];
            assert_eq!(
                model.peak_unified_bytes,
                expected["unified"].as_u64().unwrap_or(0),
                "{}",
                model.model_id
            );
            assert_eq!(
                model.peak_unified_quick_bytes,
                expected["quick"].as_u64(),
                "{}",
                model.model_id
            );
            // A step model has a Mac number exactly when it has a measured peak.
            assert_eq!(
                model.min_unified_memory_gb > 0,
                model.peak_unified_bytes > 0,
                "{}",
                model.model_id
            );
            seen += 1;
        }
        assert_eq!(seen, peaks.len());
        // The window reads the same numbers back from the host's JSON.
        let q6 = catalog
            .iter()
            .find(|model| model.model_id == "qwen_edit_2511_q6_k")
            .unwrap();
        let json = serde_json::to_value(q6).unwrap();
        assert_eq!(json["peak_unified_bytes"], q6.peak_unified_bytes);
        assert_eq!(
            json["peak_unified_quick_bytes"],
            q6.peak_unified_quick_bytes.unwrap()
        );
    }

    #[test]
    fn a_custom_model_carries_its_own_peak() {
        use super::*;
        let cases = memory_cases();
        let case = &cases["custom"].as_array().unwrap()[0];
        let dir = std::env::temp_dir().join(format!("localsr-edit-peak-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let mut paths = std::collections::BTreeMap::new();
        for file in case["files"].as_array().unwrap() {
            let role = file["role"].as_str().unwrap();
            let path = dir.join(role);
            // Sparse files: the sizes are what matters.
            let handle = std::fs::File::create(&path).unwrap();
            handle
                .set_sparse_len(file["size_bytes"].as_u64().unwrap())
                .unwrap();
            paths.insert(role.to_string(), path.to_string_lossy().to_string());
        }
        let custom = CustomEditModel {
            family: "qwen-image-edit-2511".into(),
            diffusion_path: paths["diffusion"].clone(),
            text_encoder_path: paths["text_encoder"].clone(),
            vision_path: paths["vision"].clone(),
            vae_path: paths["vae"].clone(),
        };
        let model = custom_edit_model(&custom).unwrap();
        std::fs::remove_dir_all(&dir).unwrap();
        assert_eq!(
            model.peak_unified_bytes,
            case["peak_unified_bytes"].as_u64().unwrap()
        );
        assert_eq!(model.peak_unified_quick_bytes, None);
    }

    #[test]
    fn snapshot_parses_edit_catalog_at_most_once_and_tracks_installs() {
        let dir = tempfile::tempdir().unwrap();
        let state = crate::state::AppState::from_paths(AppPaths::under(dir.path())).unwrap();
        let entries: Vec<EditModel> = bundled_entries().unwrap().to_vec();
        let bundle = entries.iter().find(|m| m.kind.is_none()).unwrap();
        let addon = entries
            .iter()
            .find(|m| m.kind.as_deref() == Some(SPEED_ADDON_KIND))
            .unwrap();
        let step_model = entries
            .iter()
            .find(|m| m.kind.as_deref() == Some(STEP_MODEL_KIND))
            .unwrap();

        // Warm once, then count parses on subsequent snapshots.
        let _ = state.snapshot().unwrap();
        reset_edit_catalog_parse_count();
        let before = state.snapshot().unwrap();
        let parses = edit_catalog_parse_count();
        assert!(
            parses <= 1,
            "snapshot parsed edit catalog {parses} times (expected <= 1)"
        );

        let expected = |root: &Path| {
            serde_json::to_value(EditSetup {
                models: catalog_in(root).unwrap(),
                addons: addons_in(root)
                    .unwrap()
                    .into_iter()
                    .chain(task_addons_in(root).unwrap())
                    .collect(),
                step_models: step_models_in(root).unwrap(),
                edit_kinds: bundled_edit_kinds().unwrap().to_vec(),
                runtime_path: String::new(),
                custom_model: None,
                references: Vec::new(),
                user_loras: Vec::new(),
            })
            .unwrap()
        };
        assert_eq!(
            serde_json::to_value(&before.edit).unwrap(),
            expected(&state.model_root())
        );

        // Installing and removing a bundle, addon, and step model must be seen immediately.
        install(&state.paths, bundle);
        install(&state.paths, addon);
        install(&state.paths, step_model);
        let after_install = state.snapshot().unwrap();
        assert_eq!(
            serde_json::to_value(&after_install.edit).unwrap(),
            expected(&state.model_root())
        );
        assert!(after_install
            .edit
            .models
            .iter()
            .any(|m| m.model_id == bundle.model_id && m.installed));
        assert!(after_install
            .edit
            .addons
            .iter()
            .any(|m| m.model_id == addon.model_id && m.installed));
        assert!(after_install
            .edit
            .step_models
            .iter()
            .any(|m| m.model_id == step_model.model_id && m.installed));

        assert!(remove_bundle(&state.paths, &bundle.model_id).unwrap());
        let after_remove = state.snapshot().unwrap();
        assert_eq!(
            serde_json::to_value(&after_remove.edit).unwrap(),
            expected(&state.model_root())
        );
        assert!(!after_remove
            .edit
            .models
            .iter()
            .any(|m| m.model_id == bundle.model_id && m.installed));
    }

    #[test]
    fn catalog_sets_max_references_per_family_and_custom_is_zero() {
        let entries = bundled_entries().unwrap();
        for entry in entries {
            match entry.family.as_str() {
                "qwen-image-edit-2511" => assert_eq!(entry.max_references, 2, "{}", entry.model_id),
                "flux2-klein-4b" => assert_eq!(entry.max_references, 3, "{}", entry.model_id),
                _ => assert_eq!(entry.max_references, 0, "{}", entry.model_id),
            }
        }
        assert_eq!(max_catalog_references(), 3);
        let custom = custom_edit_model(&CustomEditModel {
            family: "qwen-image-edit-2511".into(),
            diffusion_path: String::new(),
            text_encoder_path: String::new(),
            vision_path: String::new(),
            vae_path: String::new(),
        })
        .unwrap();
        assert_eq!(model_reference_limit(&custom), 0);
    }
}
