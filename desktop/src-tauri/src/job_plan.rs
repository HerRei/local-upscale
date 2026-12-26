//! Pure job-planning and `StartBatchInput` construction matching `plan.ts` and `startInput.ts`.

use std::collections::{BTreeMap, HashSet};

use serde::{Deserialize, Serialize};

use crate::{
    editing::{edit_speed, EditModel, LIGHTNING_SPEED},
    results::ResultUi,
    steps::{StepDefinition, StepPlacement, StepRegistry},
    types::{
        CapabilityInfo, CatalogManifest, CatalogModel, CatalogVideoModel, DeviceInfo,
        FixStageSelection, StartBatchInput, StepStageSelection, UiSettings,
    },
};

#[cfg_attr(not(test), allow(dead_code))]
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Fit {
    Runs,
    Heavy,
    TooHeavy,
    Unknown,
}

/// Hardware fit from the catalog's memory estimate against the device's total memory.
#[cfg_attr(not(test), allow(dead_code))]
pub fn fit_for(vram_estimate_mb: u64, device: Option<&DeviceInfo>) -> Fit {
    let Some(device) = device else {
        return Fit::Unknown;
    };
    if device.total_memory == 0 || vram_estimate_mb == 0 {
        return Fit::Unknown;
    }
    let needed = vram_estimate_mb.saturating_mul(1024 * 1024);
    if needed > device.total_memory {
        return Fit::TooHeavy;
    }
    if (needed as f64) > (device.total_memory as f64 * 2.0) / 3.0 {
        return Fit::Heavy;
    }
    Fit::Runs
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct PlanStage {
    pub kind: String,
    pub role: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub fix: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub remembered: Option<bool>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub missing: Option<bool>,
    pub label: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub model_id: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub video_model_id: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub interpolation_model_id: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub audio_model_id: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub edit_model_id: Option<String>,
    /// The main model when it is a photo bundle (Kandinsky ImageSR).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub photo_model_id: Option<String>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub download_ids: Vec<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub custom: Option<String>,
    pub installed: bool,
    pub can_download: bool,
    pub needs_file: bool,
    pub size_bytes: u64,
}

#[derive(Clone, Debug, Default)]
pub struct PlanOptions<'a> {
    pub using_temporal_video: bool,
    pub selected_video_model: Option<&'a CatalogVideoModel>,
    pub edit_model: Option<&'a EditModel>,
    /// The speed add-on Quick would use with `edit_model`, when Quick is offered for it.
    pub edit_addon: Option<&'a EditModel>,
    pub has_audio: Option<bool>,
    /// Steps that need paint, which the open photo has; the plan leaves out any other step that
    /// `requires_mask`.
    pub masked_steps: Vec<String>,
    /// The engine's features: a step that runs without a model and may use one (Dust & scratches)
    /// gets its model on the plan only when the engine lists `<required_feature>_model`.
    pub features: Vec<String>,
    /// The editing catalog's step models with their install state (`EditSetup::step_models`):
    /// a step whose models are native bundles takes the one its entry names from these.
    pub step_models: &'a [EditModel],
    /// The pixels of the photos the job is for (a target size is resolved from them): the Upscale
    /// row names the scale one photo gets, and is a model-less resize when none of them is
    /// enlarged.
    pub source_sizes: Vec<(u32, u32)>,
}

#[cfg_attr(not(test), allow(dead_code))]
#[derive(Clone, Debug)]
pub struct StartRequest<'a> {
    pub media_ids: Vec<String>,
    pub task: &'a str,
    pub batch_mode: bool,
    pub recipe_name: &'a str,
}

#[cfg_attr(not(test), allow(dead_code))]
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct JobPlan {
    pub stages: Vec<PlanStage>,
    pub start_input: StartBatchInput,
}

pub fn effective_video_task(settings: &UiSettings) -> &'static str {
    if settings.video_task == "denoise" {
        "denoise"
    } else {
        "upscale"
    }
}

/// Slow motion counts only while the frames are added as 2x or 4x on the frame-by-frame
/// engine; the engine leaves out the sound then, so no audio step is planned either.
pub fn slow_motion_applies(settings: &UiSettings, using_temporal_video: bool) -> bool {
    settings.task == "video"
        && !using_temporal_video
        && settings.video_slow_motion
        && matches!(settings.video_interpolation.as_str(), "x2" | "x4")
}

pub fn is_restore_task(settings: &UiSettings) -> bool {
    settings.task == "denoise" || (settings.task == "video" && settings.video_task == "denoise")
}

pub fn default_using_temporal_video(settings: &UiSettings) -> bool {
    settings.task == "video"
        && !is_restore_task(settings)
        && settings.selected_video_model_id != "frame_by_frame"
}

/// Problems a 1x checkpoint fixes, derived from purposes when the catalog omits `fixes`.
pub fn fixes_of(model: &CatalogModel) -> Vec<String> {
    if !model.fixes.is_empty() {
        return model.fixes.clone();
    }
    if model.native_scale != 1 || model.purposes.iter().any(|purpose| purpose == "face") {
        return Vec::new();
    }
    let mut found = Vec::new();
    if model.purposes.iter().any(|purpose| purpose == "denoise") {
        found.push("noise".into());
    }
    if model.purposes.iter().any(|purpose| purpose == "deblur") {
        found.push("blur".into());
    }
    if model.purposes.iter().any(|purpose| purpose == "colorize") {
        found.push("colour".into());
    }
    if model
        .purposes
        .iter()
        .any(|purpose| purpose == "restoration")
        && found.is_empty()
    {
        found.push("jpeg".into());
    }
    found
}

pub fn rights_allow_preset(model: &CatalogModel) -> bool {
    model.commercial_use_allowed == Some(true)
}

pub fn fix_slot(fix: &str, quality: &str) -> String {
    format!("fix/{fix}/{quality}")
}

pub fn fix_quality(quality: &str) -> &'static str {
    if quality == "quick" {
        "quick"
    } else {
        "best"
    }
}

pub fn fits_fix(model: &CatalogModel, fix: &str) -> bool {
    model.native_scale == 1
        && !model
            .purposes
            .iter()
            .any(|purpose| purpose == "face" || purpose == "background")
        && fixes_of(model).iter().any(|entry| entry == fix)
}

/// Whether `output_scale` asks for more than `max_scale` (a photo `target_size` resizes any upscaler's output).
pub fn exceeds_model_scale(
    task: &str,
    restoring: bool,
    has_target_size: bool,
    output_scale: u32,
    max_scale: u32,
) -> bool {
    !restoring && !(task == "upscale" && has_target_size) && output_scale > max_scale
}

pub fn remembered_fix_model<'a>(
    catalog: &'a CatalogManifest,
    fix: &str,
    quality: &str,
    pins: &BTreeMap<String, String>,
) -> Option<&'a CatalogModel> {
    let id = pins.get(&fix_slot(fix, quality))?;
    let model = catalog.models.iter().find(|entry| &entry.model_id == id)?;
    (!model.is_coming_soon() && fits_fix(model, fix) && rights_allow_preset(model)).then_some(model)
}

pub fn resolve_audio_model<'a>(
    audio_models: &'a [CatalogVideoModel],
    model_id: &str,
) -> Option<&'a CatalogVideoModel> {
    if audio_models.is_empty() {
        return None;
    }
    if !model_id.is_empty() {
        if let Some(found) = audio_models
            .iter()
            .find(|model| !model.is_coming_soon() && model.model_id == model_id)
        {
            return Some(found);
        }
    }
    audio_models.iter().find(|model| !model.is_coming_soon())
}

pub fn interpolation_label(target: &str) -> Option<String> {
    match target {
        "x2" => Some("Interpolate 2×".into()),
        "x4" => Some("Interpolate 4×".into()),
        "fps60" => Some("Interpolate to 60 fps".into()),
        "fps120" => Some("Interpolate to 120 fps".into()),
        _ => None,
    }
}

pub fn listed_device_id(device_id: &str, devices: &[DeviceInfo]) -> String {
    if devices.is_empty() || devices.iter().any(|device| device.id == device_id) {
        return device_id.to_owned();
    }
    if devices.iter().any(|device| device.id == "cpu") {
        "cpu".into()
    } else {
        devices[0].id.clone()
    }
}

pub fn with_listed_device(settings: &UiSettings, capabilities: &CapabilityInfo) -> UiSettings {
    let device_id = listed_device_id(&settings.device_id, &capabilities.devices);
    if device_id == settings.device_id {
        return settings.clone();
    }
    let mut next = settings.clone();
    next.device_id = device_id;
    next
}

/// The media a task's step stages run on: photos, or frame-by-frame video frames.
pub fn step_stage_media(task: &str, using_temporal_video: bool) -> Option<&'static str> {
    match task {
        "upscale" | "denoise" => Some("image"),
        "video" if !using_temporal_video => Some("video"),
        _ => None,
    }
}

/// The step stages that run for these settings, in their order, with where each runs.
/// Steps this version does not know and steps for another media are left out; the rest are in
/// run order (their phase, then their place in it). With
/// `masked_steps`, a step that needs paint stays only when it is listed (the plan of one photo);
/// without, every step stays (a start, where each photo is checked as the job is built).
pub fn active_step_stages<'a>(
    steps: &'a StepRegistry,
    settings: &'a UiSettings,
    using_temporal_video: bool,
    masked_steps: Option<&[String]>,
) -> Vec<(&'a StepStageSelection, &'a StepDefinition, StepPlacement)> {
    let Some(media) = step_stage_media(&settings.task, using_temporal_video) else {
        return Vec::new();
    };
    let mut active: Vec<_> = settings
        .step_stages
        .iter()
        .filter_map(|selection| {
            let (step, placement) = steps.step_stage(&selection.step)?;
            let painted =
                !step.requires_mask || masked_steps.is_none_or(|masked| masked.contains(&step.id));
            (painted && step.media.iter().any(|candidate| candidate == media))
                .then_some((selection, step, placement))
        })
        .collect();
    // Run order, not the order they were ticked in: Dust & scratches ahead of the background.
    active.sort_by_key(|(_, step, _)| (steps.phase_index(&step.phase), step.order));
    active
}

/// Whether a catalog model is one of the models a step stage takes (its `model_task`).
pub fn serves_step(model: &CatalogModel, step: &StepDefinition) -> bool {
    !model.is_coming_soon()
        && step
            .model_task
            .as_deref()
            .is_some_and(|task| model.purposes.iter().any(|purpose| purpose == task))
}

/// The catalog model a step that runs without a model may use (Dust & scratches fills wider
/// marks with MI-GAN): the one that serves the step's task, when the engine lists the step's
/// feature with `_model` appended (`image_repair_model`). Mirrors `optionalStepModel` in plan.ts.
pub fn optional_step_model<'a>(
    catalog: &'a CatalogManifest,
    step: &StepDefinition,
    features: &[String],
) -> Option<&'a CatalogModel> {
    if step.needs_model || step.model_task.is_none() {
        return None;
    }
    let feature = format!("{}_model", step.required_feature.as_deref()?);
    if !features.contains(&feature) {
        return None;
    }
    catalog.models.iter().find(|model| serves_step(model, step))
}

/// The catalog model a step stage runs: the chosen one, when it serves the step's task.
pub fn step_stage_model<'a>(
    catalog: &'a CatalogManifest,
    step: &StepDefinition,
    selection: &StepStageSelection,
) -> Option<&'a CatalogModel> {
    let id = selection.chosen_model()?;
    catalog
        .models
        .iter()
        .find(|model| model.model_id == id && serves_step(model, step))
}

/// The format a photo that is not a camera RAW saves in when the chosen format is DNG: a DNG
/// holds the camera's colours, which only a RAW photo has. Mirrors `NOT_RAW_FORMAT` in plan.ts.
pub const NOT_RAW_FORMAT: &str = "tif";

/// The format a photo that is not a FITS file saves in when the chosen format is FITS (W-04).
pub const NOT_FITS_FORMAT: &str = "tif";

/// The bit depth a job saves at: a DNG is always 16-bit, and so is the PNG a DNG job becomes when
/// a step sets alpha (the photo is 16-bit data; dropping to 8 bits would throw away precision the
/// user chose a DNG to keep); any other format keeps the chosen depth. Mirrors `outputBitDepthFor`
/// in plan.ts.
pub fn output_bit_depth_for(chosen: &str, saved: &str, setting: u8) -> u8 {
    if saved == "dng" || chosen == "dng" {
        16
    } else {
        setting
    }
}

/// Resolves a photo job's `output_bit_depth` from `photo_bit_depth` (`auto` | `8` | `16`),
/// the chosen `output_format`, legacy `output_bit_depth`, and the source photo's `bits` (C6 / W-07).
pub fn resolve_photo_bit_depth(
    output_format: &str,
    photo_bit_depth: Option<&str>,
    legacy_output_bit_depth: u8,
    source_bits: Option<u8>,
) -> u8 {
    match output_format {
        "dng" => 16,
        "fits" => 16,
        "png" | "tif" => match photo_bit_depth {
            Some("16") => 16,
            Some("8") => 8,
            Some("auto") | None => {
                if legacy_output_bit_depth == 16 || source_bits.is_some_and(|bits| bits > 8) {
                    16
                } else {
                    8
                }
            }
            _ => legacy_output_bit_depth,
        },
        _ => 8,
    }
}

/// The format a job saves in: one that keeps the alpha a step sets (PNG, TIFF, WebP), or
/// PNG in place of any other.
pub fn output_format_keeping_alpha(
    steps: &StepRegistry,
    step_stages: &[StepStageSelection],
    format: &str,
) -> String {
    let sets_alpha = step_stages.iter().any(|selection| {
        steps
            .step_stage(&selection.step)
            .is_some_and(|(step, _)| step.output_alpha)
    });
    if sets_alpha && !matches!(format, "png" | "tif" | "webp") {
        "png".into()
    } else {
        format.to_owned()
    }
}

/// The step model a native-bundle step's entry names (Reflections' size), from the editing
/// catalog's step models. Mirrors `stepBundle` in plan.ts.
pub fn step_bundle<'a>(
    step_models: &'a [EditModel],
    step: &StepDefinition,
    selection: &StepStageSelection,
) -> Option<&'a EditModel> {
    if !step.native_bundle {
        return None;
    }
    crate::editing::step_model(
        step_models,
        step.model_task.as_deref()?,
        selection.model_id.as_deref()?,
    )
}

fn attach_step_downloads(
    stage: &mut PlanStage,
    catalog: &CatalogManifest,
    step: &StepDefinition,
    seen_downloads: &mut HashSet<String>,
) {
    for download in &step.downloads {
        if !seen_downloads.insert(download.id.clone()) {
            continue;
        }
        let catalog_entry = catalog
            .step_downloads
            .iter()
            .find(|entry| entry.model_id == download.id);
        if catalog_entry.is_some_and(|entry| entry.is_coming_soon()) {
            continue;
        }
        let installed = catalog_entry.is_some_and(|entry| entry.installed);
        if installed {
            continue;
        }
        let size_bytes = catalog_entry
            .map(|entry| entry.size_bytes)
            .unwrap_or(download.size_bytes);
        let automated = catalog_entry
            .map(|entry| entry.automated_download_allowed)
            .unwrap_or(true);
        stage.download_ids.push(download.id.clone());
        stage.installed = false;
        stage.size_bytes = stage.size_bytes.saturating_add(size_bytes);
        if automated {
            stage.can_download = true;
        } else {
            stage.needs_file = true;
        }
    }
}

fn step_stage_row(
    catalog: &CatalogManifest,
    settings: &UiSettings,
    selection: &StepStageSelection,
    step: &StepDefinition,
    options: &PlanOptions<'_>,
    seen_downloads: &mut HashSet<String>,
) -> PlanStage {
    let mut stage = if step.native_bundle {
        // A bundle of several files that downloads with the start, as Quick's add-on does.
        let Some(bundle) = step_bundle(options.step_models, step, selection) else {
            let mut missing = missing_stage(&step.id, "step", &step.label, None);
            attach_step_downloads(&mut missing, catalog, step, seen_downloads);
            return missing;
        };
        PlanStage {
            kind: step.id.clone(),
            role: "step".into(),
            fix: None,
            remembered: None,
            missing: None,
            label: step.label.clone(),
            model_id: None,
            video_model_id: None,
            interpolation_model_id: None,
            audio_model_id: None,
            edit_model_id: Some(bundle.model_id.clone()),
            photo_model_id: None,
            download_ids: Vec::new(),
            custom: None,
            installed: bundle.installed,
            can_download: !bundle.installed && bundle.automated_download_allowed,
            needs_file: !bundle.installed && !bundle.automated_download_allowed,
            size_bytes: if bundle.installed {
                0
            } else {
                bundle.total_size_bytes
            },
        }
    } else {
        // Classic removal fills from the photo itself and carries no model, as Start queues it.
        let carries_no_model = step.id == "remove"
            && selection
                .params
                .as_ref()
                .and_then(|params| params.get("remove_method"))
                .and_then(serde_json::Value::as_str)
                == Some("classic");
        if let Some(model) =
            optional_step_model(catalog, step, &options.features).filter(|_| !carries_no_model)
        {
            // Runs without it, uses it when named: the row waits for the download like a fix.
            stage_for(
                catalog,
                settings,
                &step.id,
                "step",
                &step.label,
                Some(model),
                None,
            )
            .unwrap_or_else(|| missing_stage(&step.id, "step", &step.label, None))
        } else if step.needs_model {
            // Like a fix: the chosen model's row, or a row that waits for one.
            let model = step_stage_model(catalog, step, selection);
            stage_for(
                catalog,
                settings,
                &step.id,
                "step",
                &step.label,
                model,
                None,
            )
            .unwrap_or_else(|| missing_stage(&step.id, "step", &step.label, None))
        } else {
            PlanStage {
                kind: step.id.clone(),
                role: "step".into(),
                fix: None,
                remembered: None,
                missing: None,
                label: step.label.clone(),
                model_id: None,
                video_model_id: None,
                interpolation_model_id: None,
                audio_model_id: None,
                edit_model_id: None,
                photo_model_id: None,
                download_ids: Vec::new(),
                custom: None,
                installed: true,
                can_download: false,
                needs_file: false,
                size_bytes: 0,
            }
        }
    };
    if stage.model_id.as_deref() == Some("rawdenoise_treenet") {
        // The worker reads the sensor layout from the RAW data. Both graphs must be available.
        if let Some(model) = catalog
            .models
            .iter()
            .find(|model| model.model_id == "rawdenoise_treenet_xtrans" && !model.installed)
        {
            stage.download_ids.push(model.model_id.clone());
            stage.size_bytes += model.size_bytes;
            stage.installed = false;
            stage.can_download |= model.automated_download_allowed;
            stage.needs_file |= !model.automated_download_allowed;
        }
    }
    attach_step_downloads(&mut stage, catalog, step, seen_downloads);
    stage
}

fn missing_stage(kind: &str, role: &str, label: &str, fix: Option<&str>) -> PlanStage {
    PlanStage {
        kind: kind.to_owned(),
        role: role.to_owned(),
        fix: fix.map(str::to_owned),
        remembered: None,
        missing: Some(true),
        label: label.to_owned(),
        model_id: None,
        video_model_id: None,
        interpolation_model_id: None,
        audio_model_id: None,
        edit_model_id: None,
        photo_model_id: None,
        download_ids: Vec::new(),
        custom: None,
        installed: false,
        can_download: false,
        needs_file: false,
        size_bytes: 0,
    }
}

/// The label of an Upscale row for a photo: `Upscale ×2`, or its target size.
fn upscale_label(settings: &UiSettings, options: &PlanOptions<'_>, resize_only: bool) -> String {
    let Some(target) = settings
        .target_size
        .as_ref()
        .filter(|_| settings.task == "upscale")
    else {
        return format!("Upscale \u{00d7}{}", settings.output_scale);
    };
    if let ([(width, height)], Ok(target_box)) = (options.source_sizes.as_slice(), target.to_box())
    {
        if let Ok(plan) = target_box.plan(*width, *height) {
            let size = format!("{} \u{00d7} {} px", plan.width, plan.height);
            return if plan.resample_only {
                format!("Resize to {size}")
            } else {
                format!(
                    "Upscale \u{00d7}{} to {size}",
                    crate::target_size::number(plan.factor)
                )
            };
        }
    }
    format!(
        "{} to {}",
        if resize_only { "Resize" } else { "Upscale" },
        target.describe()
    )
}

/// Whether the target size only resizes every photo of the job: no model is needed.
fn target_only_resizes(settings: &UiSettings, options: &PlanOptions<'_>) -> bool {
    let Some(Ok(target_box)) = settings
        .target_size
        .as_ref()
        .filter(|_| settings.task == "upscale" && !options.using_temporal_video)
        .map(crate::target_size::TargetSizeSetting::to_box)
    else {
        return false;
    };
    !options.source_sizes.is_empty()
        && options.source_sizes.iter().all(|(width, height)| {
            target_box
                .plan(*width, *height)
                .is_ok_and(|plan| plan.resample_only)
        })
}

fn stage_for(
    catalog: &CatalogManifest,
    settings: &UiSettings,
    kind: &str,
    role: &str,
    label: &str,
    model: Option<&CatalogModel>,
    fix: Option<&str>,
) -> Option<PlanStage> {
    let model = model?;
    let remembered = fix.is_some_and(|fix_kind| {
        remembered_fix_model(
            catalog,
            fix_kind,
            fix_quality(&settings.quality),
            &settings.preset_pins,
        )
        .is_some_and(|entry| entry.model_id == model.model_id)
    });
    Some(PlanStage {
        kind: kind.to_owned(),
        role: role.to_owned(),
        fix: fix.map(str::to_owned),
        remembered: Some(remembered),
        missing: None,
        label: label.to_owned(),
        model_id: Some(model.model_id.clone()),
        video_model_id: None,
        interpolation_model_id: None,
        audio_model_id: None,
        edit_model_id: None,
        photo_model_id: None,
        download_ids: Vec::new(),
        custom: None,
        installed: model.installed,
        can_download: !model.installed && model.automated_download_allowed,
        needs_file: !model.installed && !model.automated_download_allowed,
        size_bytes: if model.installed { 0 } else { model.size_bytes },
    })
}

/// Ordered stages the current settings will run, matching `plan.ts::resolvePlan`.
pub fn resolve_plan(
    catalog: &CatalogManifest,
    steps: &StepRegistry,
    settings: &UiSettings,
    options: &PlanOptions<'_>,
) -> Vec<PlanStage> {
    let mut stages = Vec::new();
    let mut seen_downloads = HashSet::new();
    if settings.task == "edit" {
        if let Some(model) = options.edit_model.filter(|model| !model.is_coming_soon()) {
            stages.push(PlanStage {
                kind: "edit".into(),
                role: "primary".into(),
                fix: None,
                remembered: None,
                missing: None,
                label: "Edit".into(),
                model_id: None,
                video_model_id: None,
                interpolation_model_id: None,
                audio_model_id: None,
                edit_model_id: Some(model.model_id.clone()),
                photo_model_id: None,
                download_ids: Vec::new(),
                custom: None,
                installed: model.installed,
                can_download: !model.installed && model.automated_download_allowed,
                needs_file: !model.installed && !model.automated_download_allowed,
                size_bytes: if model.installed {
                    0
                } else {
                    model.total_size_bytes
                },
            });
            // Quick runs the add-on as well: a stage only the download code reads, so a
            // missing file is fetched with the model (`edit_addon` in lib/plan.ts).
            if let Some(addon) = options.edit_addon.filter(|addon| {
                !addon.is_coming_soon() && edit_speed(settings, model, addon) == LIGHTNING_SPEED
            }) {
                stages.push(PlanStage {
                    kind: "edit_addon".into(),
                    role: "step".into(),
                    fix: None,
                    remembered: None,
                    missing: None,
                    label: "Quick".into(),
                    model_id: None,
                    video_model_id: None,
                    interpolation_model_id: None,
                    audio_model_id: None,
                    edit_model_id: Some(addon.model_id.clone()),
                    photo_model_id: None,
                    download_ids: Vec::new(),
                    custom: None,
                    installed: addon.installed,
                    can_download: !addon.installed && addon.automated_download_allowed,
                    needs_file: !addon.installed && !addon.automated_download_allowed,
                    size_bytes: if addon.installed {
                        0
                    } else {
                        addon.total_size_bytes
                    },
                });
            }
        }
        return stages;
    }

    let by_id = |id: &str| -> Option<&CatalogModel> {
        catalog
            .models
            .iter()
            .find(|m| !m.is_coming_soon() && m.model_id == id)
    };
    let step_stages = active_step_stages(
        steps,
        settings,
        options.using_temporal_video,
        Some(&options.masked_steps),
    );
    for (selection, step, placement) in &step_stages {
        if *placement == StepPlacement::BeforeFixes {
            stages.push(step_stage_row(
                catalog,
                settings,
                selection,
                step,
                options,
                &mut seen_downloads,
            ));
        }
    }
    // Steps ahead of the fixes (Scan) also run ahead of frames added before upscaling.
    let leading_steps = stages.len();
    let restoring = is_restore_task(settings);
    let fix_stages: &[FixStageSelection] = if !options.using_temporal_video
        && (settings.task == "upscale" || settings.task == "video" || restoring)
    {
        &settings.fix_stages
    } else {
        &[]
    };
    let chip = if restoring {
        fix_stages.last().map(|selection| selection.fix.as_str())
    } else {
        None
    };
    let no_restore_model =
        restoring && chip.is_none() && settings.selected_model_id != "__custom__";

    let prefix_fixes = if restoring && !fix_stages.is_empty() {
        &fix_stages[..fix_stages.len() - 1]
    } else {
        fix_stages
    };
    for selection in prefix_fixes {
        let model = by_id(&selection.model_id).filter(|found| fits_fix(found, &selection.fix));
        let kind = steps.fix_stage_kind(model.map_or("", |m| m.stage.as_str()), &selection.fix);
        let label = steps.fix_row_label(&selection.fix);
        stages.push(
            stage_for(
                catalog,
                settings,
                kind,
                "fix",
                label,
                model,
                Some(&selection.fix),
            )
            .unwrap_or_else(|| missing_stage(kind, "fix", label, Some(&selection.fix))),
        );
    }

    if no_restore_model {
        // Same size with no chip selected runs only video options.
    } else if let (true, Some(video)) = (
        options.using_temporal_video,
        options
            .selected_video_model
            .filter(|video| !video.is_coming_soon()),
    ) {
        let label = if settings.video_target_resolution > 0 {
            "Upscale".into()
        } else {
            format!("Upscale ×{}", settings.output_scale)
        };
        stages.push(PlanStage {
            kind: "video".into(),
            role: "primary".into(),
            fix: None,
            remembered: None,
            missing: None,
            label,
            model_id: None,
            video_model_id: Some(video.model_id.clone()),
            interpolation_model_id: None,
            audio_model_id: None,
            edit_model_id: None,
            photo_model_id: None,
            download_ids: Vec::new(),
            custom: None,
            installed: video.installed,
            can_download: !video.installed && video.automated_download_allowed,
            needs_file: !video.installed && !video.automated_download_allowed,
            size_bytes: if video.installed {
                0
            } else {
                video.missing_size_bytes.unwrap_or(video.total_size_bytes)
            },
        });
    } else if target_only_resizes(settings, options) {
        // Every photo is brought down to the target (or already is): no model is needed.
        stages.push(PlanStage {
            kind: "upscale".into(),
            role: "primary".into(),
            fix: None,
            remembered: None,
            missing: None,
            label: upscale_label(settings, options, true),
            model_id: None,
            video_model_id: None,
            interpolation_model_id: None,
            audio_model_id: None,
            edit_model_id: None,
            photo_model_id: None,
            download_ids: Vec::new(),
            custom: None,
            installed: true,
            can_download: false,
            needs_file: false,
            size_bytes: 0,
        });
    } else if settings.selected_model_id == "__custom__" {
        let custom_set = !settings.custom_model_path.is_empty();
        stages.push(PlanStage {
            kind: if restoring { "restore" } else { "upscale" }.into(),
            role: "primary".into(),
            fix: None,
            remembered: None,
            missing: None,
            label: if restoring {
                "Fix".into()
            } else {
                upscale_label(settings, options, false)
            },
            model_id: None,
            video_model_id: None,
            interpolation_model_id: None,
            audio_model_id: None,
            edit_model_id: None,
            photo_model_id: None,
            download_ids: Vec::new(),
            custom: Some(settings.custom_model_path.clone()),
            installed: custom_set,
            can_download: false,
            needs_file: !custom_set,
            size_bytes: 0,
        });
    } else if let (false, Some(bundle)) = (
        restoring,
        crate::catalog::photo_model(catalog, &settings.selected_model_id)
            .filter(|bundle| !bundle.is_coming_soon()),
    ) {
        // Kandinsky ImageSR: the bundle's row, downloaded with all its files.
        stages.push(PlanStage {
            kind: "upscale".into(),
            role: "primary".into(),
            fix: None,
            remembered: None,
            missing: None,
            label: upscale_label(settings, options, false),
            model_id: None,
            video_model_id: None,
            interpolation_model_id: None,
            audio_model_id: None,
            edit_model_id: None,
            photo_model_id: Some(bundle.model_id.clone()),
            download_ids: Vec::new(),
            custom: None,
            installed: bundle.installed,
            can_download: !bundle.installed && bundle.automated_download_allowed,
            needs_file: !bundle.installed && !bundle.automated_download_allowed,
            size_bytes: if bundle.installed {
                0
            } else {
                bundle.missing_size_bytes.unwrap_or(bundle.total_size_bytes)
            },
        });
    } else {
        let primary = by_id(&settings.selected_model_id);
        let restore_label = if let Some(c) = chip {
            steps.fix_row_label(c)
        } else if primary.is_some_and(|p| p.purposes.iter().any(|purp| purp == "colorize")) {
            steps.fix_row_label("colour")
        } else {
            "Fix"
        };
        let stage_fix = if restoring {
            match (primary, chip) {
                (Some(p), Some(c)) if fixes_of(p).iter().any(|f| f == c) => Some(c),
                _ => None,
            }
        } else {
            None
        };
        let label = if restoring {
            restore_label.to_owned()
        } else {
            upscale_label(settings, options, false)
        };
        if let Some(stage) = stage_for(
            catalog,
            settings,
            if restoring { "restore" } else { "upscale" },
            "primary",
            &label,
            primary,
            stage_fix,
        ) {
            stages.push(stage);
        } else if let Some(c) = chip {
            stages.push(missing_stage(
                "restore",
                "primary",
                steps.fix_row_label(c),
                Some(c),
            ));
        }
    }

    if settings.task == "video" && !options.using_temporal_video && settings.deflicker {
        stages.push(PlanStage {
            kind: "deflicker".into(),
            role: "step".into(),
            fix: None,
            remembered: None,
            missing: None,
            label: "De-flicker".into(),
            model_id: None,
            video_model_id: None,
            interpolation_model_id: None,
            audio_model_id: None,
            edit_model_id: None,
            photo_model_id: None,
            download_ids: Vec::new(),
            custom: None,
            installed: true,
            can_download: false,
            needs_file: false,
            size_bytes: 0,
        });
    }

    let target = if settings.video_interpolation.is_empty() {
        "off"
    } else {
        settings.video_interpolation.as_str()
    };
    if settings.task == "video" && !options.using_temporal_video && target != "off" {
        if let (Some(interpolation), Some(label)) = (
            catalog
                .interpolation_models
                .iter()
                .find(|model| !model.is_coming_soon()),
            interpolation_label(target),
        ) {
            let stage = PlanStage {
                kind: "interpolate".into(),
                role: "interpolate".into(),
                fix: None,
                remembered: None,
                missing: None,
                label,
                model_id: None,
                video_model_id: None,
                interpolation_model_id: Some(interpolation.model_id.clone()),
                audio_model_id: None,
                edit_model_id: None,
                photo_model_id: None,
                download_ids: Vec::new(),
                custom: None,
                installed: interpolation.installed,
                can_download: !interpolation.installed && interpolation.automated_download_allowed,
                needs_file: !interpolation.installed && !interpolation.automated_download_allowed,
                size_bytes: if interpolation.installed {
                    0
                } else {
                    interpolation
                        .missing_size_bytes
                        .unwrap_or(interpolation.total_size_bytes)
                },
            };
            if settings.video_interpolation_order == "before_upscale" {
                stages.insert(leading_steps, stage);
            } else {
                stages.push(stage);
            }
        }
    }

    for (selection, step, placement) in &step_stages {
        if *placement == StepPlacement::AfterPrimary {
            stages.push(step_stage_row(
                catalog,
                settings,
                selection,
                step,
                options,
                &mut seen_downloads,
            ));
        }
    }

    let audio_model = resolve_audio_model(&catalog.audio_models, &settings.video_audio_model);
    if settings.task == "video"
        && settings.video_clean_audio
        && options.has_audio != Some(false)
        && !slow_motion_applies(settings, options.using_temporal_video)
    {
        if let Some(audio) = audio_model {
            stages.insert(
                0,
                PlanStage {
                    kind: "audio_denoise".into(),
                    role: "audio_denoise".into(),
                    fix: None,
                    remembered: None,
                    missing: None,
                    label: "Clean up audio".into(),
                    model_id: None,
                    video_model_id: None,
                    interpolation_model_id: None,
                    audio_model_id: Some(audio.model_id.clone()),
                    edit_model_id: None,
                    photo_model_id: None,
                    download_ids: Vec::new(),
                    custom: None,
                    installed: audio.installed,
                    can_download: !audio.installed && audio.automated_download_allowed,
                    needs_file: !audio.installed && !audio.automated_download_allowed,
                    size_bytes: if audio.installed {
                        0
                    } else {
                        audio.missing_size_bytes.unwrap_or(audio.total_size_bytes)
                    },
                },
            );
        }
    }

    stages
}

/// Total missing download bytes across a planned stage list (including step detectors such as
/// the 3.8 MB face detector and 4.7 MB text detector attached via `attach_step_downloads`).
#[cfg_attr(not(test), allow(dead_code))]
pub fn total_download_bytes(stages: &[PlanStage]) -> u64 {
    stages
        .iter()
        .filter(|stage| !stage.installed)
        .fold(0u64, |acc, stage| acc.saturating_add(stage.size_bytes))
}

/// Pure `StartBatchInput` builder matching `startInput.ts::buildStartInput`.
#[cfg_attr(not(test), allow(dead_code))]
pub fn build_start_input(
    steps: &StepRegistry,
    capabilities: &CapabilityInfo,
    raw_settings: &UiSettings,
    has_audio: Option<bool>,
    request: &StartRequest<'_>,
) -> StartBatchInput {
    let settings = with_listed_device(raw_settings, capabilities);
    let video_task = effective_video_task(&settings);
    let restoring = is_restore_task(&settings);
    let using_temporal_video = default_using_temporal_video(&settings);
    let image_fixes =
        if !using_temporal_video && settings.task != "edit" && !settings.task.is_empty() {
            settings.fix_stages.clone()
        } else {
            Vec::new()
        };
    let no_restore_model =
        restoring && image_fixes.is_empty() && settings.selected_model_id != "__custom__";
    let audio_disabled = settings.task == "video" && has_audio == Some(false);
    let slow_motion = slow_motion_applies(&settings, using_temporal_video);
    let step_stages: Vec<StepStageSelection> =
        active_step_stages(steps, &settings, using_temporal_video, None)
            .into_iter()
            .map(|(selection, _, _)| selection.clone())
            .collect();
    let output_format = output_format_keeping_alpha(steps, &step_stages, &settings.output_format);

    let av1_film_grain = settings.task == "video"
        && !using_temporal_video
        && settings.video_av1_film_grain
        && step_stages.iter().any(|stage| stage.step == "grain");
    StartBatchInput {
        append: false,
        name_by_model: false,
        ui: Some(ResultUi {
            quality: settings.quality.clone(),
            content: settings.content.clone(),
            recipe_name: request.recipe_name.to_owned(),
            fixes: settings.fixes.clone(),
            launch_folder: false,
            trial: false,
            ..ResultUi::default()
        }),
        media_ids: request.media_ids.clone(),
        launch_ids: Vec::new(),
        batch_mode: request.batch_mode,
        task: request.task.to_owned(),
        video_task: video_task.to_owned(),
        model_id: if no_restore_model {
            String::new()
        } else {
            settings.selected_model_id.clone()
        },
        video_model_id: settings.selected_video_model_id.clone(),
        fix_stages: if using_temporal_video {
            Vec::new()
        } else {
            image_fixes
        },
        output_format: output_format.clone(),
        step_stages,
        // Upscale only: the host checks at start that the model declares them (Kandinsky
        // ImageSR's creativity).
        primary_params: if settings.task == "upscale" {
            settings
                .primary_params
                .clone()
                .filter(|params| !params.is_empty())
        } else {
            None
        },
        custom_model_path: settings.custom_model_path.clone(),
        output_directory: settings.output_directory.clone(),
        ask_output_directory: None,
        output_scale: settings.output_scale,
        target_size: settings
            .target_size
            .clone()
            .filter(|_| settings.task == "upscale"),
        preserve_metadata: settings.preserve_metadata,
        jpeg_quality: settings.jpeg_quality,
        device: settings.device_id.clone(),
        automatic_device: settings.automatic_device,
        tile_size: settings.tile_size,
        halo: settings.halo,
        precision: settings.precision.clone(),
        safe_memory: settings.safe_memory,
        neural_engine: settings.neural_engine,
        speed_mode: crate::speed_modes::job_mode(settings.speed_mode.as_deref()),
        deflicker: if using_temporal_video {
            false
        } else {
            settings.deflicker
        },
        deflicker_window: settings.deflicker_window,
        video_container: settings.video_container.clone(),
        video_codec: if settings.video_codec.is_empty() {
            "auto".into()
        } else {
            settings.video_codec.clone()
        },
        video_bit_depth: settings.video_bit_depth,
        video_av1_film_grain: av1_film_grain,
        external_ffmpeg_path: settings.external_ffmpeg_path.clone(),
        video_hdr_mode: if using_temporal_video || settings.video_hdr_mode.is_empty() {
            "tone_map".into()
        } else {
            settings.video_hdr_mode.clone()
        },
        video_target_resolution: settings.video_target_resolution,
        video_low_memory: settings.video_low_memory,
        video_crf: settings.video_crf,
        enable_live_preview: settings.enable_live_preview,
        allow_unsafe_pickle_model: settings.allow_unsafe_pickle_model,
        video_interpolation: if settings.task == "video" && !using_temporal_video {
            if settings.video_interpolation.is_empty() {
                "off".into()
            } else {
                settings.video_interpolation.clone()
            }
        } else {
            "off".into()
        },
        video_interpolation_order: if settings.video_interpolation_order.is_empty() {
            "after_upscale".into()
        } else {
            settings.video_interpolation_order.clone()
        },
        video_slow_motion: slow_motion,
        video_clean_audio: settings.task == "video"
            && !audio_disabled
            && !slow_motion
            && settings.video_clean_audio,
        video_audio_model: settings.video_audio_model.clone(),
        video_range: None,
        output_bit_depth: output_bit_depth_for(
            &settings.output_format,
            &output_format,
            settings.output_bit_depth,
        ),
        photo_bit_depth: (settings.photo_bit_depth != "auto"
            && !settings.photo_bit_depth.is_empty())
        .then(|| settings.photo_bit_depth.clone()),
        fits_stretch: settings.fits_stretch.clone(),
    }
}

/// Computes both the UI plan rows and the `StartBatchInput` from pure inputs.
#[cfg_attr(not(test), allow(dead_code))]
pub fn plan_job(
    catalog: &CatalogManifest,
    steps: &StepRegistry,
    capabilities: &CapabilityInfo,
    settings: &UiSettings,
    options: &PlanOptions<'_>,
    request: &StartRequest<'_>,
) -> JobPlan {
    let effective = with_listed_device(settings, capabilities);
    JobPlan {
        stages: resolve_plan(catalog, steps, &effective, options),
        start_input: build_start_input(steps, capabilities, &effective, options.has_audio, request),
    }
}

#[cfg(test)]
mod tests {
    use crate::test_sparse::SparseLen;
    use std::collections::HashSet;

    use super::*;

    const PARITY_FIXTURE_JSON: &str = include_str!("../tests/fixtures/job_plan_cases.json");
    const EDIT_CATALOG_JSON: &str = include_str!("../../../src/localsr/core/edit_catalog.json");

    #[derive(Deserialize)]
    struct ParityFixture {
        schema_version: u32,
        cases: Vec<ParityCase>,
    }

    #[derive(Deserialize)]
    struct ParityCaseOptions {
        using_temporal_video: bool,
        selected_video_model_id: Option<String>,
        edit_model_id: Option<String>,
        #[serde(default)]
        edit_addon_id: Option<String>,
        has_audio: Option<bool>,
        #[serde(default)]
        masked_steps: Vec<String>,
        #[serde(default)]
        features: Vec<String>,
        #[serde(default)]
        source_sizes: Vec<(u32, u32)>,
    }

    #[derive(Deserialize)]
    struct ParityStartRequest {
        media_ids: Vec<String>,
        task: String,
        batch_mode: bool,
        recipe_name: String,
    }

    #[derive(Deserialize)]
    struct ParityCase {
        id: String,
        installed_ids: Vec<String>,
        /// Steps and catalog models that exist only in this case.
        #[serde(default)]
        extra_steps: Vec<StepDefinition>,
        #[serde(default)]
        extra_models: Vec<CatalogModel>,
        capabilities: CapabilityInfo,
        settings: UiSettings,
        options: ParityCaseOptions,
        start_request: ParityStartRequest,
        expected_plan: Vec<PlanStage>,
        expected_start_input: StartBatchInput,
    }

    #[test]
    fn rust_job_plan_matches_typescript_parity_fixture_across_all_cases() {
        let fixture: ParityFixture = serde_json::from_str(PARITY_FIXTURE_JSON).unwrap();
        assert_eq!(fixture.schema_version, 1);
        assert!(
            fixture.cases.len() >= 300,
            "expected at least 300 parity cases, got {}",
            fixture.cases.len()
        );

        let base_catalog = crate::catalog::bundled_catalog().unwrap();
        let base_edit_doc: serde_json::Value = serde_json::from_str(EDIT_CATALOG_JSON).unwrap();
        let base_edit_models: Vec<EditModel> = if base_edit_doc.is_array() {
            serde_json::from_value(base_edit_doc).unwrap()
        } else {
            serde_json::from_value(base_edit_doc["models"].clone()).unwrap()
        };
        let steps = crate::steps::registry();

        for case in &fixture.cases {
            let installed: HashSet<&str> = case.installed_ids.iter().map(String::as_str).collect();
            let mut catalog = base_catalog.clone();
            catalog.models.extend(case.extra_models.iter().cloned());
            let case_steps = steps.with_steps(case.extra_steps.clone());
            let steps = &case_steps;
            for model in &mut catalog.models {
                model.installed = installed.contains(model.model_id.as_str());
            }
            for model in &mut catalog.step_downloads {
                model.installed = installed.contains(model.model_id.as_str());
            }
            for model in crate::catalog::bundles_mut(&mut catalog) {
                model.total_size_bytes = model.files.iter().map(|file| file.size_bytes).sum();
                model.installed = installed.contains(model.model_id.as_str());
            }
            let mut edit_models = base_edit_models.clone();
            for model in &mut edit_models {
                model.total_size_bytes = model.files.iter().map(|file| file.size_bytes).sum();
                model.installed = installed.contains(model.model_id.as_str());
            }
            let (step_models, edit_models): (Vec<EditModel>, Vec<EditModel>) = edit_models
                .into_iter()
                .partition(|model| model.kind.as_deref() == Some(crate::editing::STEP_MODEL_KIND));
            let (edit_addons, edit_models): (Vec<EditModel>, Vec<EditModel>) = edit_models
                .into_iter()
                .partition(|model| model.kind.is_some());

            let selected_video_model = case
                .options
                .selected_video_model_id
                .as_deref()
                .and_then(|id| catalog.video_models.iter().find(|m| m.model_id == id));
            let edit_model = case
                .options
                .edit_model_id
                .as_deref()
                .and_then(|id| edit_models.iter().find(|m| m.model_id == id));
            let edit_addon = case
                .options
                .edit_addon_id
                .as_deref()
                .and_then(|id| edit_addons.iter().find(|m| m.model_id == id));

            let options = PlanOptions {
                using_temporal_video: case.options.using_temporal_video,
                selected_video_model,
                edit_model,
                edit_addon,
                has_audio: case.options.has_audio,
                masked_steps: case.options.masked_steps.clone(),
                features: case.options.features.clone(),
                step_models: &step_models,
                source_sizes: case.options.source_sizes.clone(),
            };
            let request = StartRequest {
                media_ids: case.start_request.media_ids.clone(),
                task: &case.start_request.task,
                batch_mode: case.start_request.batch_mode,
                recipe_name: &case.start_request.recipe_name,
            };

            let actual = plan_job(
                &catalog,
                steps,
                &case.capabilities,
                &case.settings,
                &options,
                &request,
            );
            assert_eq!(
                actual.stages, case.expected_plan,
                "plan mismatch on case {}",
                case.id
            );
            assert_eq!(
                actual.start_input, case.expected_start_input,
                "start_input mismatch on case {}",
                case.id
            );
        }
    }

    #[test]
    fn fit_for_and_purpose_fallbacks_match_ts_helpers() {
        let device = DeviceInfo {
            id: "mps".into(),
            device_type: "mps".into(),
            name: "Apple GPU".into(),
            total_memory: 8 * 1024 * 1024 * 1024,
            ..DeviceInfo::default()
        };
        assert_eq!(fit_for(1200, Some(&device)), Fit::Runs);
        assert_eq!(fit_for(6000, Some(&device)), Fit::Heavy);
        assert_eq!(fit_for(9000, Some(&device)), Fit::TooHeavy);
        assert_eq!(fit_for(0, Some(&device)), Fit::Unknown);
        assert_eq!(fit_for(1200, None), Fit::Unknown);

        let mut model = crate::catalog::bundled_catalog()
            .unwrap()
            .models
            .into_iter()
            .find(|m| m.model_id == "fbcnn_color")
            .unwrap();
        model.fixes.clear();
        assert_eq!(fixes_of(&model), vec!["jpeg"]);
        model.purposes = vec!["denoise".into(), "deblur".into(), "colorize".into()];
        assert_eq!(fixes_of(&model), vec!["noise", "blur", "colour"]);
        model.purposes.push("face".into());
        assert!(fixes_of(&model).is_empty());
    }

    #[test]
    fn deflicker_stage_matches_frame_by_frame_video_order_and_omits_temporal_and_photo() {
        let catalog = crate::catalog::bundled_catalog().unwrap();
        let steps = crate::steps::registry();

        let base_video = UiSettings {
            task: "video".into(),
            video_task: "upscale".into(),
            selected_video_model_id: "frame_by_frame".into(),
            selected_model_id: "span_photo_x4".into(),
            output_scale: 4,
            deflicker: true,
            video_interpolation: "x2".into(),
            video_interpolation_order: "after_upscale".into(),
            ..UiSettings::default()
        };
        let after_plan = resolve_plan(&catalog, steps, &base_video, &PlanOptions::default());
        assert_eq!(
            after_plan
                .iter()
                .map(|stage| stage.kind.as_str())
                .collect::<Vec<_>>(),
            vec!["upscale", "deflicker", "interpolate"]
        );
        assert_eq!(
            after_plan[1],
            PlanStage {
                kind: "deflicker".into(),
                role: "step".into(),
                fix: None,
                remembered: None,
                missing: None,
                label: "De-flicker".into(),
                model_id: None,
                video_model_id: None,
                interpolation_model_id: None,
                audio_model_id: None,
                edit_model_id: None,
                photo_model_id: None,
                download_ids: Vec::new(),
                custom: None,
                installed: true,
                can_download: false,
                needs_file: false,
                size_bytes: 0,
            }
        );

        let before_video = UiSettings {
            video_interpolation_order: "before_upscale".into(),
            ..base_video.clone()
        };
        let before_plan = resolve_plan(&catalog, steps, &before_video, &PlanOptions::default());
        assert_eq!(
            before_plan
                .iter()
                .map(|stage| stage.kind.as_str())
                .collect::<Vec<_>>(),
            vec!["interpolate", "upscale", "deflicker"]
        );

        let seedvr2 = catalog
            .video_models
            .iter()
            .find(|model| model.model_id == "seedvr2_3b")
            .unwrap();
        let temporal_plan = resolve_plan(
            &catalog,
            steps,
            &UiSettings {
                selected_video_model_id: "seedvr2_3b".into(),
                ..base_video.clone()
            },
            &PlanOptions {
                using_temporal_video: true,
                selected_video_model: Some(seedvr2),
                ..PlanOptions::default()
            },
        );
        assert!(temporal_plan.iter().all(|stage| stage.kind != "deflicker"));

        let photo_plan = resolve_plan(
            &catalog,
            steps,
            &UiSettings {
                task: "upscale".into(),
                ..base_video
            },
            &PlanOptions::default(),
        );
        assert!(photo_plan.iter().all(|stage| stage.kind != "deflicker"));
    }

    /// A catalog model for a test-only step's task, made from a shipped 1x model.
    fn task_model(id: &str, task: &str, installed: bool, downloadable: bool) -> CatalogModel {
        let mut model = crate::catalog::bundled_catalog()
            .unwrap()
            .models
            .into_iter()
            .find(|model| model.model_id == "denoise_realplksr_1x")
            .unwrap();
        model.model_id = id.into();
        model.filename = format!("{id}.safetensors");
        model.purposes = vec![task.into()];
        model.fixes = Vec::new();
        model.size_bytes = 4_321;
        model.installed = installed;
        model.automated_download_allowed = downloadable;
        model
    }

    #[test]
    fn a_step_with_a_model_plans_like_a_fix_and_a_matte_step_keeps_a_transparent_format() {
        use crate::types::StepStageSelection;

        let steps = crate::steps::registry().with_steps(vec![crate::steps::testing::cutout()]);
        let mut catalog = crate::catalog::bundled_catalog().unwrap();
        catalog.models.extend([
            task_model("cutout_ready", "test_cutout", true, true),
            task_model("cutout_download", "test_cutout", false, true),
            task_model("cutout_manual", "test_cutout", false, false),
            task_model("other_task", "test_other", true, true),
        ]);
        for model in &mut catalog.models {
            if model.model_id == "span_photo_x4" {
                model.installed = true;
            }
        }
        let cutout = |model_id: Option<&str>| StepStageSelection {
            step: "test_cutout".into(),
            model_id: model_id.map(str::to_owned),
            ..StepStageSelection::default()
        };
        let settings = |model_id: Option<&str>, format: &str| UiSettings {
            task: "upscale".into(),
            selected_model_id: "span_photo_x4".into(),
            output_scale: 4,
            output_format: format.into(),
            step_stages: vec![cutout(model_id)],
            ..UiSettings::default()
        };
        let request = StartRequest {
            media_ids: vec!["m".into()],
            task: "upscale",
            batch_mode: false,
            recipe_name: "",
        };
        let plan = |settings: &UiSettings| {
            plan_job(
                &catalog,
                &steps,
                &CapabilityInfo::default(),
                settings,
                &PlanOptions::default(),
                &request,
            )
        };

        let ready = plan(&settings(Some("cutout_ready"), "jpg"));
        assert_eq!(
            ready
                .stages
                .iter()
                .map(|stage| stage.kind.as_str())
                .collect::<Vec<_>>(),
            vec!["test_cutout", "upscale"]
        );
        let row = &ready.stages[0];
        assert_eq!(
            (
                row.role.as_str(),
                row.label.as_str(),
                row.model_id.as_deref()
            ),
            ("step", "Test cut-out", Some("cutout_ready"))
        );
        assert!(row.installed && !row.can_download && row.missing.is_none());
        assert_eq!(ready.start_input.output_format, "png");
        assert_eq!(
            ready.start_input.step_stages,
            vec![cutout(Some("cutout_ready"))]
        );

        let download = &plan(&settings(Some("cutout_download"), "png")).stages[0];
        assert!(!download.installed && download.can_download && !download.needs_file);
        assert_eq!(download.size_bytes, 4_321);
        let manual = &plan(&settings(Some("cutout_manual"), "png")).stages[0];
        assert!(!manual.installed && !manual.can_download && manual.needs_file);
        for missing in [None, Some(""), Some("unknown"), Some("other_task")] {
            let row = &plan(&settings(missing, "png")).stages[0];
            assert_eq!(row.missing, Some(true), "{missing:?}");
            assert!(!row.installed && row.model_id.is_none() && row.fix.is_none());
        }

        for (format, saved) in [
            ("jpg", "png"),
            ("heic", "png"),
            ("png", "png"),
            ("tif", "tif"),
            ("webp", "webp"),
        ] {
            assert_eq!(
                plan(&settings(Some("cutout_ready"), format))
                    .start_input
                    .output_format,
                saved
            );
            assert_eq!(
                output_format_keeping_alpha(&steps, &[cutout(None)], format),
                saved
            );
        }
        // A DNG is always 16-bit; one that became a PNG for its transparency stays 16-bit.
        assert_eq!(output_bit_depth_for("dng", "dng", 8), 16);
        assert_eq!(output_bit_depth_for("dng", "png", 16), 16);
        assert_eq!(output_bit_depth_for("dng", "png", 8), 16);
        assert_eq!(output_bit_depth_for("tif", "tif", 16), 16);
        assert_eq!(output_bit_depth_for("png", "png", 8), 8);
        assert_eq!(
            plan(&settings(Some("cutout_ready"), "dng"))
                .start_input
                .output_bit_depth,
            16
        );
        assert_eq!(output_format_keeping_alpha(&steps, &[], "dng"), "dng");
        assert_eq!(output_format_keeping_alpha(&steps, &[], "jpg"), "jpg");
        let grain = StepStageSelection {
            step: "grain".into(),
            ..StepStageSelection::default()
        };
        assert_eq!(output_format_keeping_alpha(&steps, &[grain], "jpg"), "jpg");

        // Restore with nothing picked runs the step alone.
        let alone = UiSettings {
            task: "denoise".into(),
            selected_model_id: String::new(),
            output_scale: 1,
            ..settings(Some("cutout_ready"), "jpg")
        };
        let alone_plan = plan_job(
            &catalog,
            &steps,
            &CapabilityInfo::default(),
            &alone,
            &PlanOptions::default(),
            &StartRequest {
                task: "denoise",
                ..request.clone()
            },
        );
        assert_eq!(
            alone_plan
                .stages
                .iter()
                .map(|stage| stage.kind.as_str())
                .collect::<Vec<_>>(),
            vec!["test_cutout"]
        );
        assert_eq!(alone_plan.start_input.model_id, "");
        assert!(alone_plan.start_input.fix_stages.is_empty());
        assert_eq!(alone_plan.start_input.output_format, "png");
    }

    #[test]
    fn repair_is_planned_only_for_a_painted_photo() {
        use crate::types::StepStageSelection;

        let steps = crate::steps::registry();
        let step = |id: &str| StepStageSelection {
            step: id.into(),
            model_id: (id == "remove_background").then(|| "birefnet_general".into()),
            ..StepStageSelection::default()
        };
        let settings = |task: &str| UiSettings {
            task: task.into(),
            step_stages: vec![step("remove_background"), step("repair")],
            ..UiSettings::default()
        };
        let ids = |settings: &UiSettings, masked: Option<&[String]>| -> Vec<String> {
            active_step_stages(steps, settings, false, masked)
                .into_iter()
                .map(|(selection, _, _)| selection.step.clone())
                .collect()
        };
        let painted = ["repair".to_owned()];
        // Run order, not the order they were ticked in.
        assert_eq!(
            ids(&settings("upscale"), Some(&painted)),
            ["repair", "remove_background"]
        );
        assert_eq!(ids(&settings("upscale"), Some(&[])), ["remove_background"]);
        // A start keeps the step; the host decides for each photo.
        assert_eq!(
            ids(&settings("upscale"), None),
            ["repair", "remove_background"]
        );
        // Another media never runs it.
        assert!(ids(&settings("video"), Some(&painted)).is_empty());
    }

    #[test]
    fn remove_background_is_the_first_row_of_a_photo_plan() {
        use crate::types::StepStageSelection;

        let steps = crate::steps::registry();
        let mut catalog = crate::catalog::bundled_catalog().unwrap();
        for model in &mut catalog.models {
            if model.model_id == "span_photo_x4" || model.model_id == "denoise_realplksr_1x" {
                model.installed = true;
            }
            if model.model_id == "birefnet_general" {
                model.installed = false;
            }
        }
        let request = StartRequest {
            media_ids: vec!["m".into()],
            task: "upscale",
            batch_mode: false,
            recipe_name: "",
        };
        let background = StepStageSelection {
            step: "remove_background".into(),
            model_id: Some("birefnet_general".into()),
            ..StepStageSelection::default()
        };
        let settings = |format: &str| UiSettings {
            task: "upscale".into(),
            selected_model_id: "span_photo_x4".into(),
            output_scale: 4,
            output_format: format.into(),
            fix_stages: vec![crate::types::FixStageSelection {
                fix: "noise".into(),
                model_id: "denoise_realplksr_1x".into(),
                ..Default::default()
            }],
            step_stages: vec![background.clone()],
            ..UiSettings::default()
        };
        let plan = |settings: &UiSettings| {
            plan_job(
                &catalog,
                steps,
                &CapabilityInfo::default(),
                settings,
                &PlanOptions::default(),
                &request,
            )
        };

        let jpg = plan(&settings("jpg"));
        assert_eq!(
            jpg.stages
                .iter()
                .map(|stage| stage.kind.as_str())
                .collect::<Vec<_>>(),
            vec!["remove_background", "restore", "upscale"]
        );
        let row = &jpg.stages[0];
        assert_eq!(row.role, "step");
        assert_eq!(row.model_id.as_deref(), Some("birefnet_general"));
        assert_eq!(row.size_bytes, 444_473_596);
        assert!(!row.installed && row.can_download);
        assert_eq!(jpg.start_input.output_format, "png");
        assert_eq!(plan(&settings("tif")).start_input.output_format, "tif");
    }

    #[test]
    fn lowlight_follows_repair_and_precedes_the_background() {
        use crate::types::StepStageSelection;

        let steps = crate::steps::registry();
        let mut catalog = crate::catalog::bundled_catalog().unwrap();
        for model in &mut catalog.models {
            if ["span_photo_x4", "denoise_realplksr_1x", "birefnet_general"]
                .contains(&model.model_id.as_str())
            {
                model.installed = true;
            }
        }
        let request = StartRequest {
            media_ids: vec!["m".into()],
            task: "upscale",
            batch_mode: false,
            recipe_name: "",
        };
        let lowlight = StepStageSelection {
            step: "lowlight".into(),
            model_id: Some("cidnet_lowlight".into()),
            params: serde_json::json!({"lowlight_strength": 0.5})
                .as_object()
                .cloned(),
            mask_path: None,
        };
        let settings = |task: &str| UiSettings {
            task: task.into(),
            selected_model_id: "span_photo_x4".into(),
            output_scale: 4,
            fix_stages: vec![crate::types::FixStageSelection {
                fix: "noise".into(),
                model_id: "denoise_realplksr_1x".into(),
                ..Default::default()
            }],
            // Ticked in another order than they run.
            step_stages: vec![
                StepStageSelection {
                    step: "remove_background".into(),
                    model_id: Some("birefnet_general".into()),
                    ..StepStageSelection::default()
                },
                lowlight.clone(),
                StepStageSelection {
                    step: "repair".into(),
                    ..StepStageSelection::default()
                },
            ],
            ..UiSettings::default()
        };
        let plan = |settings: &UiSettings, catalog: &CatalogManifest| {
            plan_job(
                catalog,
                steps,
                &CapabilityInfo::default(),
                settings,
                &PlanOptions {
                    masked_steps: vec!["repair".into()],
                    ..PlanOptions::default()
                },
                &request,
            )
        };
        let photo = plan(&settings("upscale"), &catalog);
        assert_eq!(
            photo
                .stages
                .iter()
                .map(|stage| stage.kind.as_str())
                .collect::<Vec<_>>(),
            vec![
                "repair",
                "lowlight",
                "remove_background",
                "restore",
                "upscale"
            ]
        );
        let row = &photo.stages[1];
        assert_eq!(
            (row.role.as_str(), row.label.as_str()),
            ("step", "Low light")
        );
        assert_eq!(row.model_id.as_deref(), Some("cidnet_lowlight"));
        assert_eq!(row.size_bytes, 7_920_332);
        assert!(!row.installed && row.can_download && !row.needs_file);
        for model in &mut catalog.models {
            if model.model_id == "cidnet_lowlight" {
                model.installed = true;
            }
        }
        let ready = plan(&settings("upscale"), &catalog);
        assert!(ready.stages[1].installed && ready.stages[1].size_bytes == 0);
        // A video never runs it.
        let video = plan(&settings("video"), &catalog);
        assert!(video.stages.iter().all(|stage| stage.kind != "lowlight"));
    }

    #[test]
    fn raw_denoise_runs_first_and_waits_for_its_model_like_a_fix() {
        use crate::types::StepStageSelection;

        let steps = crate::steps::registry();
        let mut catalog = crate::catalog::bundled_catalog().unwrap();
        for model in &mut catalog.models {
            if ["span_photo_x4", "cidnet_lowlight"].contains(&model.model_id.as_str()) {
                model.installed = true;
            }
        }
        let request = StartRequest {
            media_ids: vec!["m".into()],
            task: "upscale",
            batch_mode: false,
            recipe_name: "",
        };
        let raw = |model: &str| StepStageSelection {
            step: "raw_denoise".into(),
            model_id: Some(model.into()),
            params: serde_json::json!({"iso": 6400}).as_object().cloned(),
            mask_path: None,
        };
        let settings = |task: &str, model: &str| UiSettings {
            task: task.into(),
            selected_model_id: "span_photo_x4".into(),
            output_scale: 4,
            // Ticked in another order than they run.
            step_stages: vec![
                StepStageSelection {
                    step: "lowlight".into(),
                    model_id: Some("cidnet_lowlight".into()),
                    ..StepStageSelection::default()
                },
                raw(model),
            ],
            ..UiSettings::default()
        };
        let plan = |settings: &UiSettings, catalog: &CatalogManifest| {
            plan_job(
                catalog,
                steps,
                &CapabilityInfo::default(),
                settings,
                &PlanOptions::default(),
                &request,
            )
        };
        let treenet = plan(&settings("upscale", "rawdenoise_treenet"), &catalog);
        assert_eq!(
            treenet
                .stages
                .iter()
                .map(|stage| stage.kind.as_str())
                .collect::<Vec<_>>(),
            vec!["raw_denoise", "lowlight", "upscale"]
        );
        let row = &treenet.stages[0];
        assert_eq!(
            (row.role.as_str(), row.label.as_str()),
            ("step", "RAW noise")
        );
        assert_eq!(row.model_id.as_deref(), Some("rawdenoise_treenet"));
        assert_eq!(row.size_bytes, 10_073_980 + 9_996_092);
        assert_eq!(row.download_ids, ["rawdenoise_treenet_xtrans"]);
        assert!(!row.installed && row.can_download && !row.needs_file);
        // The stage carries the model and the user's ISO to the engine.
        let stage = treenet
            .start_input
            .step_stages
            .iter()
            .find(|stage| stage.step == "raw_denoise")
            .unwrap();
        assert_eq!(stage.model_id.as_deref(), Some("rawdenoise_treenet"));
        assert_eq!(stage.params.as_ref().unwrap()["iso"], 6400);
        // The X-Trans model named on the stage is the same row with its own download.
        let xtrans = plan(&settings("upscale", "rawdenoise_treenet_xtrans"), &catalog);
        assert_eq!(
            xtrans.stages[0].model_id.as_deref(),
            Some("rawdenoise_treenet_xtrans")
        );
        assert_eq!(xtrans.stages[0].size_bytes, 9_996_092);
        for model in &mut catalog.models {
            if ["rawdenoise_treenet", "rawdenoise_treenet_xtrans"]
                .contains(&model.model_id.as_str())
            {
                model.installed = true;
            }
        }
        let ready = plan(&settings("upscale", "rawdenoise_treenet"), &catalog);
        assert!(ready.stages[0].installed && ready.stages[0].size_bytes == 0);
        // A video never runs it.
        let video = plan(&settings("video", "rawdenoise_treenet"), &catalog);
        assert!(video.stages.iter().all(|stage| stage.kind != "raw_denoise"));
    }

    #[test]
    fn deinterlace_is_the_first_row_of_a_frame_by_frame_video_plan() {
        use crate::types::StepStageSelection;

        let catalog = crate::catalog::bundled_catalog().unwrap();
        let steps = crate::steps::registry();
        let deinterlace = StepStageSelection {
            step: "deinterlace".into(),
            params: serde_json::json!({"mode": "field", "parity": "auto"})
                .as_object()
                .cloned(),
            ..StepStageSelection::default()
        };
        let video = UiSettings {
            task: "video".into(),
            video_task: "upscale".into(),
            selected_video_model_id: "frame_by_frame".into(),
            selected_model_id: "span_photo_x4".into(),
            output_scale: 2,
            video_interpolation: "x2".into(),
            video_interpolation_order: "before_upscale".into(),
            step_stages: vec![deinterlace.clone()],
            ..UiSettings::default()
        };
        let kinds = |plan: &[PlanStage]| {
            plan.iter()
                .map(|stage| stage.kind.clone())
                .collect::<Vec<_>>()
        };
        let plan = resolve_plan(&catalog, steps, &video, &PlanOptions::default());
        assert_eq!(kinds(&plan), ["deinterlace", "interpolate", "upscale"]);
        assert_eq!(plan[0].role, "step");

        let alone = UiSettings {
            video_task: "denoise".into(),
            selected_model_id: String::new(),
            output_scale: 1,
            video_interpolation: "off".into(),
            ..video.clone()
        };
        assert_eq!(
            kinds(&resolve_plan(
                &catalog,
                steps,
                &alone,
                &PlanOptions::default()
            )),
            ["deinterlace"]
        );

        let seedvr2 = catalog
            .video_models
            .iter()
            .find(|model| model.model_id == "seedvr2_3b")
            .unwrap();
        let temporal = resolve_plan(
            &catalog,
            steps,
            &UiSettings {
                selected_video_model_id: "seedvr2_3b".into(),
                ..video.clone()
            },
            &PlanOptions {
                using_temporal_video: true,
                selected_video_model: Some(seedvr2),
                ..PlanOptions::default()
            },
        );
        assert!(temporal.iter().all(|stage| stage.kind != "deinterlace"));
        let photo = resolve_plan(
            &catalog,
            steps,
            &UiSettings {
                task: "upscale".into(),
                ..video
            },
            &PlanOptions::default(),
        );
        assert!(photo.iter().all(|stage| stage.kind != "deinterlace"));
    }

    #[test]
    fn stabilise_follows_deinterlace_in_a_frame_by_frame_video_plan() {
        use crate::types::StepStageSelection;

        let catalog = crate::catalog::bundled_catalog().unwrap();
        let steps = crate::steps::registry();
        let stage = |step: &str, params: serde_json::Value| StepStageSelection {
            step: step.into(),
            params: params.as_object().cloned(),
            ..StepStageSelection::default()
        };
        let stabilise = stage("stabilise", serde_json::json!({"smoothing": "medium"}));
        let video = UiSettings {
            task: "video".into(),
            video_task: "upscale".into(),
            selected_video_model_id: "frame_by_frame".into(),
            selected_model_id: "span_photo_x4".into(),
            output_scale: 2,
            // Stored in the opposite order: the plan runs by the registry's order.
            step_stages: vec![
                stabilise.clone(),
                stage(
                    "deinterlace",
                    serde_json::json!({"mode": "frame", "parity": "tff"}),
                ),
            ],
            ..UiSettings::default()
        };
        let kinds = |plan: &[PlanStage]| {
            plan.iter()
                .map(|stage| stage.kind.clone())
                .collect::<Vec<_>>()
        };
        let plan = resolve_plan(&catalog, steps, &video, &PlanOptions::default());
        assert_eq!(kinds(&plan), ["deinterlace", "stabilise", "upscale"]);
        assert_eq!(plan[1].role, "step");

        let alone = UiSettings {
            video_task: "denoise".into(),
            selected_model_id: String::new(),
            output_scale: 1,
            step_stages: vec![stabilise.clone()],
            ..video.clone()
        };
        assert_eq!(
            kinds(&resolve_plan(
                &catalog,
                steps,
                &alone,
                &PlanOptions::default()
            )),
            ["stabilise"]
        );

        let seedvr2 = catalog
            .video_models
            .iter()
            .find(|model| model.model_id == "seedvr2_3b")
            .unwrap();
        let temporal = resolve_plan(
            &catalog,
            steps,
            &UiSettings {
                selected_video_model_id: "seedvr2_3b".into(),
                ..video.clone()
            },
            &PlanOptions {
                using_temporal_video: true,
                selected_video_model: Some(seedvr2),
                ..PlanOptions::default()
            },
        );
        assert!(temporal.iter().all(|stage| stage.kind != "stabilise"));
        let photo = resolve_plan(
            &catalog,
            steps,
            &UiSettings {
                task: "upscale".into(),
                ..video
            },
            &PlanOptions::default(),
        );
        assert!(photo.iter().all(|stage| stage.kind != "stabilise"));
    }

    #[test]
    fn step_stages_join_the_plan_and_start_input_where_their_media_runs() {
        use crate::types::StepStageSelection;

        let catalog = crate::catalog::bundled_catalog().unwrap();
        let steps = crate::steps::registry();
        let capabilities = CapabilityInfo::default();
        let grain = StepStageSelection {
            step: "grain".into(),
            params: serde_json::json!({"strength": 40, "seed": 7})
                .as_object()
                .cloned(),
            mask_path: Some("/in/mask.png".into()),
            model_id: None,
        };
        let unknown = StepStageSelection {
            step: "tool_from_a_newer_version".into(),
            ..StepStageSelection::default()
        };
        let photo = UiSettings {
            task: "upscale".into(),
            selected_model_id: "span_photo_x4".into(),
            output_scale: 4,
            fix_stages: vec![FixStageSelection {
                fix: "noise".into(),
                model_id: "denoise_realplksr_1x".into(),
                ..FixStageSelection::default()
            }],
            step_stages: vec![unknown.clone(), grain.clone()],
            ..UiSettings::default()
        };
        let request = |task: &'static str| StartRequest {
            media_ids: vec!["m".into()],
            task,
            batch_mode: false,
            recipe_name: "",
        };
        let plan = plan_job(
            &catalog,
            steps,
            &capabilities,
            &photo,
            &PlanOptions::default(),
            &request("upscale"),
        );
        assert_eq!(
            plan.stages
                .iter()
                .map(|stage| stage.kind.as_str())
                .collect::<Vec<_>>(),
            vec!["restore", "upscale", "grain"]
        );
        assert_eq!(
            plan.stages[2],
            PlanStage {
                kind: "grain".into(),
                role: "step".into(),
                fix: None,
                remembered: None,
                missing: None,
                label: "Film grain".into(),
                model_id: None,
                video_model_id: None,
                interpolation_model_id: None,
                audio_model_id: None,
                edit_model_id: None,
                photo_model_id: None,
                download_ids: Vec::new(),
                custom: None,
                installed: true,
                can_download: false,
                needs_file: false,
                size_bytes: 0,
            }
        );
        assert_eq!(plan.start_input.step_stages, vec![grain.clone()]);

        let restore = UiSettings {
            task: "denoise".into(),
            selected_model_id: "denoise_realplksr_1x".into(),
            output_scale: 1,
            ..photo.clone()
        };
        let restore_plan = plan_job(
            &catalog,
            steps,
            &capabilities,
            &restore,
            &PlanOptions::default(),
            &request("denoise"),
        );
        assert_eq!(
            restore_plan
                .stages
                .iter()
                .map(|stage| stage.kind.as_str())
                .collect::<Vec<_>>(),
            vec!["restore", "grain"]
        );
        assert_eq!(restore_plan.start_input.step_stages, vec![grain.clone()]);

        // A frame-by-frame video takes grain after the upscale; a temporal model and Edit run none.
        let video = UiSettings {
            task: "video".into(),
            video_task: "upscale".into(),
            selected_video_model_id: "frame_by_frame".into(),
            ..photo.clone()
        };
        let video_plan = plan_job(
            &catalog,
            steps,
            &capabilities,
            &video,
            &PlanOptions::default(),
            &request("video"),
        );
        assert_eq!(
            video_plan.stages.last().map(|stage| stage.kind.as_str()),
            Some("grain")
        );
        assert_eq!(video_plan.start_input.step_stages, vec![grain.clone()]);
        let edit = UiSettings {
            task: "edit".into(),
            ..photo.clone()
        };
        let other = plan_job(
            &catalog,
            steps,
            &capabilities,
            &edit,
            &PlanOptions::default(),
            &request("edit"),
        );
        assert!(other.stages.iter().all(|stage| stage.kind != "grain"));
        assert!(other.start_input.step_stages.is_empty());
        let temporal = UiSettings {
            task: "video".into(),
            selected_video_model_id: "seedvr2_3b".into(),
            ..photo
        };
        assert!(
            build_start_input(steps, &capabilities, &temporal, None, &request("video"))
                .step_stages
                .is_empty()
        );
    }

    #[test]
    fn step_detectors_are_counted_in_job_plan_when_missing() {
        let mut catalog = crate::catalog::bundled_catalog().unwrap();
        let steps = crate::steps::registry();
        for model in &mut catalog.models {
            model.installed = true;
        }
        let settings = UiSettings {
            task: "upscale".into(),
            selected_model_id: "span_photo_x4".into(),
            output_scale: 4,
            step_stages: vec![StepStageSelection {
                step: "text".into(),
                params: None,
                model_id: None,
                mask_path: None,
            }],
            ..UiSettings::default()
        };
        let options = PlanOptions {
            features: vec!["image_text".into(), "image_faces".into()],
            ..PlanOptions::default()
        };
        let text_plan = resolve_plan(&catalog, steps, &settings, &options);
        let text_stage = text_plan.iter().find(|s| s.kind == "text").unwrap();
        assert!(!text_stage.installed);
        assert!(text_stage.can_download);
        assert_eq!(text_stage.size_bytes, 4_745_517);
        assert_eq!(text_stage.download_ids, vec!["ppocrv4_text_detector"]);

        let faces_settings = UiSettings {
            step_stages: vec![StepStageSelection {
                step: "faces".into(),
                params: serde_json::json!({"strength": 0.7}).as_object().cloned(),
                model_id: Some("localsr_faces_x1".into()),
                mask_path: None,
            }],
            ..settings.clone()
        };
        let faces_plan = resolve_plan(&catalog, steps, &faces_settings, &options);
        let faces_stage = faces_plan.iter().find(|s| s.kind == "faces").unwrap();
        assert!(!faces_stage.installed);
        assert!(faces_stage.can_download);
        assert_eq!(faces_stage.size_bytes, 3_758_596);
        assert_eq!(faces_stage.download_ids, vec!["face_landmarker_bundle"]);

        catalog
            .models
            .iter_mut()
            .find(|m| m.model_id == "localsr_faces_x1")
            .unwrap()
            .installed = false;
        let both_plan = resolve_plan(&catalog, steps, &faces_settings, &options);
        let both_stage = both_plan.iter().find(|s| s.kind == "faces").unwrap();
        assert_eq!(both_stage.size_bytes, 68_510_420 + 3_758_596);
        catalog
            .models
            .iter_mut()
            .find(|m| m.model_id == "localsr_faces_x1")
            .unwrap()
            .installed = true;

        // Two steps naming the same detector count it once.
        let mut shared = steps.step("dehalo").unwrap().clone();
        shared.id = "shared_face_probe".into();
        shared.required_feature = None;
        shared.downloads = steps.step("faces").unwrap().downloads.clone();
        let with_shared = steps.with_steps(vec![shared]);
        let shared_settings = UiSettings {
            step_stages: vec![
                faces_settings.step_stages[0].clone(),
                StepStageSelection {
                    step: "shared_face_probe".into(),
                    params: None,
                    model_id: None,
                    mask_path: None,
                },
            ],
            ..settings.clone()
        };
        let shared_plan = resolve_plan(&catalog, &with_shared, &shared_settings, &options);
        let detector_total: u64 = shared_plan
            .iter()
            .filter(|s| s.kind == "faces" || s.kind == "shared_face_probe")
            .map(|s| s.size_bytes)
            .sum();
        assert_eq!(detector_total, 3_758_596);

        // Once the detector files exist in model_root, catalog refresh marks them installed and 0 bytes.
        let model_root = tempfile::tempdir().unwrap();
        for model in &catalog.step_downloads {
            let file = std::fs::File::create(model_root.path().join(&model.filename)).unwrap();
            file.set_sparse_len(model.size_bytes).unwrap();
        }
        crate::catalog::refresh_install_state_in(&mut catalog, model_root.path());
        assert!(catalog.step_downloads.iter().all(|m| m.installed));
        let clean_text = resolve_plan(&catalog, steps, &settings, &options);
        let clean_stage = clean_text.iter().find(|s| s.kind == "text").unwrap();
        assert!(clean_stage.installed);
        assert!(!clean_stage.can_download);
        assert_eq!(clean_stage.size_bytes, 0);
        assert!(clean_stage.download_ids.is_empty());
    }

    #[test]
    fn resolve_plan_skips_coming_soon_models_across_primary_fix_step_and_video() {
        let catalog = crate::catalog::bundled_catalog().unwrap();
        let steps = crate::steps::registry();
        let repair_step = steps.step("repair").unwrap();
        assert_eq!(
            optional_step_model(&catalog, repair_step, &["image_repair_model".into()])
                .map(|m| m.model_id.as_str()),
            Some("migan")
        );
        let mut without_migan = catalog.clone();
        without_migan.models.retain(|m| m.model_id != "migan");
        assert!(
            optional_step_model(&without_migan, repair_step, &["image_repair_model".into()])
                .is_none()
        );

        let stand_in_upscaler = catalog
            .models
            .iter()
            .find(|m| m.is_coming_soon() && m.native_scale > 1)
            .unwrap();
        let stand_in_video = catalog
            .video_models
            .iter()
            .find(|m| m.is_coming_soon())
            .unwrap();
        let settings = UiSettings {
            task: "upscale".into(),
            selected_model_id: stand_in_upscaler.model_id.clone(),
            output_scale: 4,
            ..UiSettings::default()
        };
        assert!(resolve_plan(&catalog, steps, &settings, &PlanOptions::default()).is_empty());

        let video_settings = UiSettings {
            task: "video".into(),
            video_task: "upscale".into(),
            selected_video_model_id: stand_in_video.model_id.clone(),
            output_scale: 2,
            ..UiSettings::default()
        };
        let video_options = PlanOptions {
            using_temporal_video: true,
            selected_video_model: Some(stand_in_video),
            ..PlanOptions::default()
        };
        assert!(resolve_plan(&catalog, steps, &video_settings, &video_options).is_empty());
    }
}
