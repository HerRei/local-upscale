//! The preview patch: a square of the open photo run through the ticked fixes, asked for
//! by the window and answered by the engine's `patch_*` messages
//! (`docs/design/previews-and-recipes.md`, section 3).
//!
//! The engine runs a patch like a job, one after the other, so a patch never overlaps a
//! job there; the host adds the rest: no patch while a job runs or waits, one run per slot
//! (a newer request cancels the older), and the rule that decides whether an update runs
//! by itself or waits for a click.

use std::{collections::HashMap, path::Path, sync::Arc};

use serde::Deserialize;
use serde_json::{json, Value};
use tauri::{AppHandle, State};
use uuid::Uuid;

use crate::{
    commands::{patch_plan, PatchPlan},
    error::{AppError, AppResult},
    state::{emit_state_changed, lock, AppState},
    types::{PatchRegion, PatchState, PatchStep, Patches, RuntimeStatus, StartBatchInput},
    worker::{cleanup_stale_previews, send},
};

/// An update predicted at this many seconds or less runs by itself in `auto`.
const AUTO_SECONDS: f64 = 5.0;
/// Source pixels around the region the engine works on, so the borders of the picture sent
/// are the picture's own pixels.
const PADDING: u32 = 32;
/// The longest side of a region (the window sends 384).
const MAX_REGION_SIDE: u32 = 384;
/// The plan stage kind of Low light.
const LOWLIGHT_STEP: &str = "lowlight";
/// How many of Low light's analyses of whole photos the engine keeps
/// (`_LOWLIGHT_ANALYSES_KEPT` in patch_preview.py).
const LOWLIGHT_ANALYSES_KEPT: usize = 2;
/// The plan stage kind of Reflections.
const DEREFLECT_STEP: &str = "dereflect";
/// How many of Reflections' finished tiles the engine keeps (`_DEREFLECT_TILES_KEPT`).
const DEREFLECT_TILES_KEPT: usize = 32;
/// The plan stage kind of Remove objects.
const REMOVE_STEP: &str = "remove";
/// How many filled object clusters the host remembers as kept by the engine.
const REMOVE_OBJECTS_KEPT: usize = 64;
/// Margin matching `core/remove_objects.py` (`MERGE_DISTANCE / 2`).
const REMOVE_MERGE_MARGIN: f64 = 12.0;

/// What the host keeps of a slot beyond the snapshot.
#[derive(Default)]
pub struct SlotBook {
    /// The run the engine's messages are accepted for.
    patch_id: String,
    /// The engine may still be working on `patch_id`.
    running: bool,
    /// What the pictures of the slot were made from, except the steps.
    context: String,
    /// One signature per step of the slot's plan.
    signatures: Vec<String>,
    /// The same signatures without any strength (`step_base`): a step that differs only there
    /// is a new mix of a result the engine still holds.
    bases: Vec<String>,
    /// The steps after the ones that were mixed again were left for `Update preview`.
    rest_waits: bool,
    device: String,
    /// The first step the run works out; the engine answers the ones before it from its cache.
    ran_from: usize,
    /// Low light's analysis the run uses (`analysis_key`); empty without Low light.
    analysis: String,
    /// The scale the slot's square is made at: a photo bundle's time is kept per mode.
    output_scale: u32,
    /// Reflections' tiles under the square (`tile_keys`) and how many of them the run works
    /// out; empty without Reflections.
    tiles: Vec<String>,
    tiles_to_run: usize,
    /// Remove objects' timing key (`remove:classic` or `remove:gan`) and the object cluster
    /// keys reaching the square; empty without Remove objects.
    remove_timing: String,
    remove_objects: Vec<String>,
    /// Selected external FFmpeg for a video patch, and whether the engine advertised support.
    external_ffmpeg: String,
    supports_patch_external_ffmpeg: bool,
}

#[derive(Default)]
pub struct PatchBook {
    a: SlotBook,
    b: SlotBook,
    /// Low light's analyses the engine keeps for the patches, the newest last: a Low light step
    /// on one of them applies it again and runs no model.
    analyses: Vec<String>,
    /// Per device, the seconds of the last Low light step that only applied a kept analysis.
    remix_seconds: HashMap<String, f64>,
    /// Reflections' tiles the engine keeps for the patches, the newest last: a square inside
    /// them runs nothing.
    tiles: Vec<String>,
    /// Remove objects' filled object clusters the engine keeps for the patches, newest last.
    remove_objects: Vec<String>,
}

impl PatchBook {
    fn slot(&mut self, slot: &str) -> &mut SlotBook {
        if slot == "a" {
            &mut self.a
        } else {
            &mut self.b
        }
    }

    /// The engine has just used this analysis: it keeps it, and drops the oldest beyond
    /// `LOWLIGHT_ANALYSES_KEPT`.
    fn analysed(&mut self, analysis: &str) {
        if analysis.is_empty() {
            return;
        }
        self.analyses.retain(|kept| kept != analysis);
        self.analyses.push(analysis.to_owned());
        let extra = self.analyses.len().saturating_sub(LOWLIGHT_ANALYSES_KEPT);
        self.analyses.drain(..extra);
    }

    /// The engine has just used these tiles of Reflections: it keeps them, and drops the oldest
    /// beyond `DEREFLECT_TILES_KEPT`.
    fn tiled(&mut self, tiles: &[String]) {
        self.tiles.retain(|kept| !tiles.contains(kept));
        self.tiles.extend(tiles.iter().cloned());
        let extra = self.tiles.len().saturating_sub(DEREFLECT_TILES_KEPT);
        self.tiles.drain(..extra);
    }

    /// The engine has just filled these object clusters: keep them, oldest out first.
    fn removed(&mut self, objects: &[String]) {
        self.remove_objects.retain(|kept| !objects.contains(kept));
        self.remove_objects.extend(objects.iter().cloned());
        let extra = self
            .remove_objects
            .len()
            .saturating_sub(REMOVE_OBJECTS_KEPT);
        self.remove_objects.drain(..extra);
    }

    fn slot_of(&mut self, patch_id: &str) -> Option<&'static str> {
        if patch_id.is_empty() {
            None
        } else if self.a.patch_id == patch_id {
            Some("a")
        } else if self.b.patch_id == patch_id {
            Some("b")
        } else {
            None
        }
    }
}

/// Variant B's change to the plan: the model of one fix (or `upscale`) replaced.
#[derive(Clone, Debug, Deserialize)]
pub struct PatchReplace {
    pub slot: String,
    pub fix: String,
    pub model_id: String,
}

#[derive(Clone)]
pub struct PatchAsk {
    pub media_id: String,
    pub slot: String,
    pub region: PatchRegion,
    pub frame_index: Option<i64>,
    pub input: StartBatchInput,
    pub replace: Option<PatchReplace>,
    /// Slot b only: the `plan_id` of the suggestion to show (Suggestions' `Preview`). The host
    /// builds slot b's plan from slot a's input and that plan's change, never from the window.
    pub alternative: Option<String>,
    /// Optional offers added to the suggestion for slot b `Preview` (W-11).
    pub alternative_offers: Option<Vec<String>>,
    pub stage_limit: Option<usize>,
    pub force: bool,
}

#[tauri::command]
#[allow(clippy::too_many_arguments)]
pub async fn request_patch_preview(
    state: State<'_, Arc<AppState>>,
    app: AppHandle,
    media_id: String,
    slot: String,
    region: PatchRegion,
    frame_index: Option<i64>,
    input: StartBatchInput,
    replace: Option<PatchReplace>,
    alternative: Option<String>,
    alternative_offers: Option<Vec<String>>,
    stage_limit: Option<usize>,
    force: bool,
) -> AppResult<()> {
    let state = Arc::clone(&state);
    tauri::async_runtime::spawn_blocking(move || {
        let _scheduler = lock(&state.scheduler)?;
        let outcome = request_checked(
            &state,
            PatchAsk {
                media_id,
                slot,
                region,
                frame_index,
                input,
                replace,
                alternative,
                alternative_offers,
                stage_limit,
                force,
            },
        );
        emit_state_changed(&app);
        outcome
    })
    .await
    .map_err(|error| AppError::Config(format!("Could not ask for a preview: {error}")))?
}

#[tauri::command]
pub fn cancel_patch_preview(
    state: State<'_, Arc<AppState>>,
    app: AppHandle,
    slot: String,
) -> AppResult<()> {
    let _scheduler = lock(&state.scheduler)?;
    cancel_checked(&state, &slot)?;
    emit_state_changed(&app);
    Ok(())
}

fn slot_name(slot: &str) -> AppResult<&'static str> {
    match slot {
        "a" => Ok("a"),
        "b" => Ok("b"),
        _ => Err(AppError::Validation("unknown preview patch slot".into())),
    }
}

fn slot_state<'a>(runtime: &'a mut RuntimeStatus, slot: &str) -> &'a mut PatchState {
    let patches = runtime.patches.get_or_insert_with(Patches::default);
    if slot == "a" {
        &mut patches.a
    } else {
        &mut patches.b
    }
}

/// Stops the slot's run on the engine, when it has one.
fn stop_run(state: &AppState, book: &mut SlotBook) {
    if book.running {
        let _ = send(
            state,
            &json!({"type": "cancel_request", "data": {"job_id": book.patch_id}}),
        );
        book.running = false;
    }
}

pub(crate) fn cancel_checked(state: &AppState, slot: &str) -> AppResult<()> {
    let slot = slot_name(slot)?;
    let mut runtime = lock(&state.runtime)?;
    let mut book = lock(&state.patch)?;
    stop_run(state, book.slot(slot));
    // A message the engine already sent for the stopped run must not reach the slot.
    book.slot(slot).patch_id.clear();
    let patch = slot_state(&mut runtime, slot);
    if matches!(patch.state.as_str(), "running" | "stale") {
        patch.state = "idle".into();
        for step in &mut patch.steps {
            if matches!(step.state.as_str(), "running") {
                step.state = "waiting".into();
                step.done = 0;
                step.total = 0;
            }
        }
    }
    Ok(())
}

/// A job is about to be sent: running patches stop, and both slots read `busy` until the
/// window asks again.
pub(crate) fn job_dispatched(state: &AppState) {
    let Ok(mut runtime) = lock(&state.runtime) else {
        return;
    };
    let Ok(mut book) = lock(&state.patch) else {
        return;
    };
    // The engine lets go of Low light's analyses, Reflections' tiles and Remove objects' fills
    // before a job starts.
    book.analyses.clear();
    book.tiles.clear();
    book.remove_objects.clear();
    for slot in ["a", "b"] {
        stop_run(state, book.slot(slot));
        if runtime.patches.is_some() {
            let patch = slot_state(&mut runtime, slot);
            patch.state = "busy".into();
            for step in &mut patch.steps {
                if step.state == "running" {
                    step.state = "waiting".into();
                    step.done = 0;
                    step.total = 0;
                }
            }
        }
    }
}

/// The preview patch was switched off: the engine lets go of the Colour model it kept loaded
/// for the next photo. An engine without the feature never kept one.
pub(crate) fn switched_off(state: &AppState) {
    let has_feature = lock(&state.engine).ok().is_some_and(|engine| {
        engine
            .as_ref()
            .is_some_and(|engine| engine.features.iter().any(|f| f == "patch_preview"))
    });
    if has_feature {
        let _ = send(state, &json!({"type": "patch_release", "data": {}}));
    }
    // The release drops Low light's analyses, Reflections' tiles and Remove objects' fills too.
    if let Ok(mut book) = lock(&state.patch) {
        book.analyses.clear();
        book.tiles.clear();
        book.remove_objects.clear();
    }
}

/// A new engine process knows no patch: runs that were under way are over.
pub(crate) fn engine_started(state: &AppState) {
    let Ok(mut runtime) = lock(&state.runtime) else {
        return;
    };
    let Ok(mut book) = lock(&state.patch) else {
        return;
    };
    book.analyses.clear();
    book.tiles.clear();
    book.remove_objects.clear();
    for slot in ["a", "b"] {
        let book = book.slot(slot);
        book.running = false;
        book.patch_id.clear();
        if runtime.patches.is_some() {
            let patch = slot_state(&mut runtime, slot);
            if patch.state == "running" {
                patch.state = "idle".into();
            }
            for step in &mut patch.steps {
                if step.state == "running" {
                    step.state = "waiting".into();
                    step.done = 0;
                    step.total = 0;
                }
            }
        }
    }
}

fn apply_replace(input: &mut StartBatchInput, replace: &PatchReplace) {
    let restoring = input.task == "denoise";
    if restoring {
        if input
            .fix_stages
            .last()
            .is_some_and(|stage| stage.fix == replace.fix)
        {
            input.model_id.clone_from(&replace.model_id);
        }
    } else if replace.fix == "upscale" {
        input.model_id.clone_from(&replace.model_id);
    }
    for stage in &mut input.fix_stages {
        if stage.fix == replace.fix {
            stage.model_id.clone_from(&replace.model_id);
        }
    }
    for stage in &mut input.step_stages {
        if stage.step == replace.fix {
            stage.model_id = Some(replace.model_id.clone());
        }
    }
}

/// Whether a request for `mode` runs now: Some(true) runs, Some(false) waits for a click
/// and None is refused. `estimate` is the predicted seconds of the steps that would run.
/// Under what a step's patch time is kept: the model, and for a photo bundle (Kandinsky
/// ImageSR) also its mode, x1, x2 or x4: its square is one tile at x1 and x2 and four at x4.
fn timing_key(model_id: &str, output_scale: u32) -> String {
    match crate::catalog::photo_bundle_scales(model_id) {
        Some(scales) => {
            let factor = if output_scale <= 1 && scales.contains(&1) {
                1
            } else if output_scale <= 2 {
                2
            } else {
                4
            };
            format!("{model_id}@x{factor}")
        }
        None => model_id.to_owned(),
    }
}

fn runs_by_itself(mode: &str, force: bool, estimate: f64) -> Option<bool> {
    match mode {
        "off" => None,
        _ if force => Some(true),
        "live" => Some(true),
        "manual" => Some(false),
        _ => Some(estimate <= AUTO_SECONDS),
    }
}

fn validate_region(region: &PatchRegion, width: u32, height: u32) -> AppResult<()> {
    if region.width == 0
        || region.height == 0
        || region.width > MAX_REGION_SIDE
        || region.height > MAX_REGION_SIDE
        || region.x.checked_add(region.width).is_none_or(|v| v > width)
        || region
            .y
            .checked_add(region.height)
            .is_none_or(|v| v > height)
    {
        return Err(AppError::Validation("Invalid preview region".into()));
    }
    Ok(())
}

fn step_signature(stage: &crate::protocol::PipelineStageRequest) -> String {
    // The path is part of it: a file replaced at the same place makes a different step.
    serde_json::to_string(stage).unwrap_or_default()
}

/// The signature of a step with its strength left out: a fix's `strength` (the engine mixes
/// the fix's whole result again) and Low light's `lowlight_strength` (it applies the photo's
/// analysis again).
fn step_base(stage: &crate::protocol::PipelineStageRequest) -> String {
    let mut base = stage.clone();
    if let Some(params) = base.params.as_mut() {
        params.remove(crate::commands::FIX_STRENGTH_PARAM);
        params.remove(crate::commands::LOWLIGHT_STRENGTH_PARAM);
        if params.is_empty() {
            base.params = None;
        }
    }
    step_signature(&base)
}

/// What the engine keeps Low light's analysis of a whole photo under: the file, the model, the
/// device and the analysis size, which follows the device and Safe memory mode.
fn analysis_key(
    path: &str,
    stage: &crate::protocol::PipelineStageRequest,
    device: &str,
    precision: &str,
    safe_memory: bool,
) -> String {
    format!(
        "{path}|{}|{}|{device}|{precision}|{safe_memory}",
        stage.model_id.as_deref().unwrap_or_default(),
        stage.model_path.as_deref().unwrap_or_default(),
    )
}

/// What the engine keeps each of Reflections' tiles under the square under: the file, the size
/// and its files, and the tile (`dereflect::tiles_touching` on the padded square, which is what
/// the engine works on). Steps before Reflections that change the tile's pixels make the engine
/// run it again; the time then shows after the run.
fn tile_keys(
    path: &str,
    stage: &crate::protocol::PipelineStageRequest,
    width: u32,
    height: u32,
    region: &PatchRegion,
) -> Vec<String> {
    let area = (
        region.x.saturating_sub(PADDING),
        region.y.saturating_sub(PADDING),
        (region.x + region.width + PADDING).min(width),
        (region.y + region.height + PADDING).min(height),
    );
    crate::dereflect::tiles_touching(width, height, area)
        .into_iter()
        .map(|index| {
            format!(
                "{path}|{}|{}|{index}",
                stage.model_id.as_deref().unwrap_or_default(),
                stage.model_path.as_deref().unwrap_or_default(),
            )
        })
        .collect()
}

fn remove_method(stage: &crate::protocol::PipelineStageRequest) -> &str {
    stage
        .params
        .as_ref()
        .and_then(|params| params.get("remove_method"))
        .and_then(Value::as_str)
        .unwrap_or("auto")
}

fn remove_timing_key(stage: &crate::protocol::PipelineStageRequest) -> String {
    match remove_method(stage) {
        "classic" => "remove:classic".into(),
        "gan" => "remove:gan".into(),
        "generative" => String::new(),
        _ if stage.model_id.as_deref() == Some(crate::commands::INPAINT_MODEL_ID) => {
            "remove:gan".into()
        }
        _ => "remove:classic".into(),
    }
}

fn remove_object_keys(
    state: &AppState,
    media_id: &str,
    stage: &crate::protocol::PipelineStageRequest,
    width: u32,
    height: u32,
    region: &PatchRegion,
    timing_key: &str,
) -> Vec<String> {
    if timing_key.is_empty() {
        return Vec::new();
    }
    let strokes_json = lock(&state.database)
        .ok()
        .and_then(|database| database.step_paint(media_id, REMOVE_STEP).ok().flatten())
        .map(|paint| paint.strokes)
        .unwrap_or_default();
    let strokes: Vec<crate::repair_mask::RepairStroke> = if strokes_json.is_empty() {
        Vec::new()
    } else {
        serde_json::from_str(&strokes_json).unwrap_or_default()
    };
    let boxes: Vec<[f64; 4]> = strokes
        .into_iter()
        .filter(|stroke| stroke.mode == crate::repair_mask::StrokeMode::Paint)
        .filter_map(|stroke| {
            let mut min_x = f64::INFINITY;
            let mut min_y = f64::INFINITY;
            let mut max_x = f64::NEG_INFINITY;
            let mut max_y = f64::NEG_INFINITY;
            for pair in stroke.points.chunks_exact(2) {
                min_x = min_x.min(pair[0]);
                min_y = min_y.min(pair[1]);
                max_x = max_x.max(pair[0]);
                max_y = max_y.max(pair[1]);
            }
            if !min_x.is_finite() {
                return None;
            }
            let r = stroke.size / 2.0 + REMOVE_MERGE_MARGIN;
            Some([min_x - r, min_y - r, max_x + r, max_y + r])
        })
        .collect();
    if boxes.is_empty() {
        return Vec::new();
    }
    let mut parent: Vec<usize> = (0..boxes.len()).collect();
    let find = |parent: &mut Vec<usize>, mut x: usize| {
        while parent[x] != x {
            parent[x] = parent[parent[x]];
            x = parent[x];
        }
        x
    };
    for i in 0..boxes.len() {
        for j in (i + 1)..boxes.len() {
            let (a, b) = (boxes[i], boxes[j]);
            if a[0] <= b[2] && b[0] <= a[2] && a[1] <= b[3] && b[1] <= a[3] {
                let ri = find(&mut parent, i);
                let rj = find(&mut parent, j);
                if ri != rj {
                    parent[rj] = ri;
                }
            }
        }
    }
    let mut clusters: HashMap<usize, [f64; 4]> = HashMap::new();
    for (i, b) in boxes.iter().enumerate() {
        let root = find(&mut parent, i);
        clusters
            .entry(root)
            .and_modify(|c| {
                c[0] = c[0].min(b[0]);
                c[1] = c[1].min(b[1]);
                c[2] = c[2].max(b[2]);
                c[3] = c[3].max(b[3]);
            })
            .or_insert(*b);
    }
    let feather = (f64::from(width.max(height)) / 512.0 * 3.0)
        .ceil()
        .max(48.0);
    let area = [
        f64::from(region.x.saturating_sub(PADDING)),
        f64::from(region.y.saturating_sub(PADDING)),
        f64::from((region.x + region.width + PADDING).min(width)),
        f64::from((region.y + region.height + PADDING).min(height)),
    ];
    let mask = stage.mask_path.as_deref().unwrap_or_default();
    let mut keys: Vec<String> = clusters
        .into_values()
        .filter(|c| {
            c[0] - feather < area[2]
                && area[0] < c[2] + feather
                && c[1] - feather < area[3]
                && area[1] < c[3] + feather
        })
        .map(|c| {
            format!(
                "{mask}|{timing_key}|{:.0},{:.0}..{:.0},{:.0}",
                c[0], c[1], c[2], c[3]
            )
        })
        .collect();
    keys.sort();
    keys
}

pub(crate) fn request_checked(state: &AppState, ask: PatchAsk) -> AppResult<()> {
    let slot = slot_name(&ask.slot)?;
    let (supports_patch_preview, supports_patch_external_ffmpeg) = {
        let engine = lock(&state.engine)?;
        let features = engine
            .as_ref()
            .map(|engine| engine.features.as_slice())
            .unwrap_or(&[]);
        (
            features.iter().any(|f| f == "patch_preview"),
            features.iter().any(|f| f == "patch_external_ffmpeg"),
        )
    };
    if !supports_patch_preview {
        return Err(AppError::Validation(
            "This engine cannot preview a part of a photo. Update LocalSR.".into(),
        ));
    }
    if !ask.input.external_ffmpeg_path.trim().is_empty() {
        state
            .programs
            .check(ask.input.external_ffmpeg_path.trim())?;
    }
    let media = lock(&state.database)?
        .get_media(&ask.media_id)?
        .ok_or_else(|| AppError::Validation("the picture no longer exists".into()))?;
    state.grants.check_media_input(Path::new(&media.path))?;
    if !matches!(media.kind.as_str(), "image" | "video") || media.probe_status != "ready" {
        return Err(AppError::Validation(
            "the preview patch needs a photo or video that is ready".into(),
        ));
    }
    if !Path::new(&media.path).is_file() {
        return Err(AppError::Validation(format!(
            "{} is no longer available",
            media.name
        )));
    }
    validate_region(&ask.region, media.width, media.height)?;
    let frame_index: i64 = if media.kind == "video" {
        let max_frame = media.frame_count.saturating_sub(1) as i64;
        ask.frame_index.unwrap_or(0).clamp(0, max_frame)
    } else {
        -1
    };

    let busy = state
        .moving_models
        .load(std::sync::atomic::Ordering::SeqCst)
        || !lock(&state.runtime)?.active_job_id.is_empty()
        || lock(&state.database)?.next_queued_job()?.is_some();
    if busy {
        let mut runtime = lock(&state.runtime)?;
        let patch = slot_state(&mut runtime, slot);
        patch.state = "busy".into();
        patch.media_id.clone_from(&ask.media_id);
        patch.region = Some(ask.region.clone());
        patch.frame_index = frame_index;
        return Ok(());
    }
    let mode = lock(&state.settings)?.preview_patch.clone();
    if mode == "off" {
        return Err(AppError::Validation(
            "The preview patch is turned off in Settings.".into(),
        ));
    }

    let mut input = ask.input;
    let external_ffmpeg = if media.kind == "video" {
        let candidate = if !input.external_ffmpeg_path.trim().is_empty() {
            input.external_ffmpeg_path.trim().to_owned()
        } else {
            lock(&state.settings)?
                .external_ffmpeg_path
                .trim()
                .to_owned()
        };
        if !candidate.is_empty() {
            state.programs.check(&candidate)?;
        }
        candidate
    } else {
        String::new()
    };
    if let Some(plan_id) = ask.alternative.as_deref() {
        if ask.replace.is_some() {
            return Err(AppError::Validation(
                "The suggested plan is previewed in slot B, on its own.".into(),
            ));
        }
        crate::autopilot::apply_alternative_with_offers(
            state,
            slot,
            &ask.media_id,
            plan_id,
            ask.alternative_offers.as_deref().unwrap_or(&[]),
            &mut input,
        )?;
    }
    if let Some(replace) = ask.replace.as_ref().filter(|replace| replace.slot == slot) {
        apply_replace(&mut input, replace);
    }
    let PatchPlan {
        stages,
        output_scale,
        missing,
        device,
        precision,
    } = patch_plan(state, input.clone(), &media)?;
    let registry = crate::steps::registry();
    let first_missing = stages.iter().position(|stage| {
        let skipped_in_patch = stage
            .step
            .as_deref()
            .or(stage.kind.as_deref())
            .and_then(|id| registry.step(id))
            .is_some_and(|step| step.mask_edits_detection || step.output_alpha);
        !skipped_in_patch
            && stage
                .model_id
                .as_ref()
                .is_some_and(|id| missing.contains(id))
    });
    let mut runnable = first_missing.unwrap_or(stages.len());
    if let Some(limit) = ask.stage_limit {
        runnable = runnable.min(limit);
    }
    let context = format!(
        "{}|{}|{}|{:?}|{}|{}|{}|{}|{}|{}",
        media.path,
        ask.media_id,
        frame_index,
        (
            ask.region.x,
            ask.region.y,
            ask.region.width,
            ask.region.height
        ),
        device,
        precision,
        input.tile_size,
        input.halo,
        input.neural_engine,
        input.safe_memory,
    ) + &format!("|{output_scale}|{}", input.output_bit_depth)
        + &if media.kind == "video" {
            format!("|{external_ffmpeg}")
        } else {
            String::new()
        };
    let signatures: Vec<String> = stages.iter().map(step_signature).collect();
    let bases: Vec<String> = stages.iter().map(step_base).collect();
    let analysis = stages
        .iter()
        .find(|stage| stage.kind.as_deref() == Some(LOWLIGHT_STEP))
        .map(|stage| analysis_key(&media.path, stage, &device, &precision, input.safe_memory))
        .unwrap_or_default();
    let tiles = stages
        .iter()
        .find(|stage| stage.kind.as_deref() == Some(DEREFLECT_STEP))
        .map(|stage| tile_keys(&media.path, stage, media.width, media.height, &ask.region))
        .unwrap_or_default();
    let remove_stage = stages
        .iter()
        .find(|stage| stage.kind.as_deref() == Some(REMOVE_STEP));
    let remove_timing = remove_stage.map(remove_timing_key).unwrap_or_default();
    let remove_objects = remove_stage
        .map(|stage| {
            remove_object_keys(
                state,
                &ask.media_id,
                stage,
                media.width,
                media.height,
                &ask.region,
                &remove_timing,
            )
        })
        .unwrap_or_default();
    let remove_is_generative =
        remove_stage.is_some_and(|stage| remove_method(stage) == "generative");
    let template: Vec<PatchStep> = stages
        .iter()
        .enumerate()
        .map(|(index, stage)| PatchStep {
            kind: stage.kind.clone().unwrap_or_default(),
            fix: stage.fix.clone().unwrap_or_default(),
            model_id: stage.model_id.clone().unwrap_or_default(),
            state: if first_missing == Some(index) {
                "missing"
            } else {
                "waiting"
            }
            .into(),
            ..Default::default()
        })
        .collect();

    // The steps the slot already shows for this file and position cost nothing again.
    let (shown, mixed, held, remix, tiles_to_run, remove_to_run) = {
        let runtime = lock(&state.runtime)?;
        let book = lock(&state.patch)?;
        let held = !analysis.is_empty() && book.analyses.contains(&analysis);
        let tiles_to_run = tiles
            .iter()
            .filter(|tile| !book.tiles.contains(tile))
            .count();
        let remove_to_run = remove_objects
            .iter()
            .filter(|obj| !book.remove_objects.contains(obj))
            .count();
        let remix = book.remix_seconds.get(&device).copied().unwrap_or(0.0);
        let slot_book = if slot == "a" { &book.a } else { &book.b };
        let old = runtime.patches.as_ref().map(
            |patches| {
                if slot == "a" {
                    &patches.a
                } else {
                    &patches.b
                }
            },
        );
        match old {
            Some(old) if slot_book.context == context => {
                let is_done = |index: usize| {
                    old.steps
                        .get(index)
                        .is_some_and(|step| matches!(step.state.as_str(), "done" | "skipped"))
                };
                // A step being mixed again by the run this request replaces: it still shows its
                // last picture, and the engine still holds what it mixes.
                let remixing = |index: usize| {
                    old.steps
                        .get(index)
                        .is_some_and(|step| step.state == "running" && !step.url.is_empty())
                };
                let shown = (0..runnable)
                    .take_while(|&index| {
                        slot_book.signatures.get(index) == Some(&signatures[index])
                            && is_done(index)
                    })
                    .count();
                // Fixes that differ from the shown ones only in strength are mixed again
                // from the engine's cache: no model runs for them. Low light needs the
                // engine to still hold the photo's analysis (a job or the release drops it).
                let mixed = (shown..runnable)
                    .take_while(|&index| {
                        slot_book.bases.get(index) == Some(&bases[index])
                            && (held || template[index].kind != LOWLIGHT_STEP)
                            && ((slot_book.signatures.get(index) != Some(&signatures[index])
                                && is_done(index))
                                || remixing(index))
                    })
                    .count();
                (shown, mixed, held, remix, tiles_to_run, remove_to_run)
            }
            _ => (0, 0, held, remix, tiles_to_run, remove_to_run),
        }
    };
    // Reflections with a tile to run, whose seconds per tile this device has not measured.
    let mut unmeasured_tiles = false;
    let mut tiles_run = false;
    let mut untimed_remove = false;
    let estimate = {
        let database = lock(&state.database)?;
        let mut seconds = 0.0;
        for (index, step) in template.iter().enumerate().take(runnable).skip(shown) {
            // Low light on an analysis the engine holds applies it again, wherever the square is.
            seconds += if held && step.kind == LOWLIGHT_STEP {
                remix
            } else if index < shown + mixed {
                0.0
            } else if step.kind == DEREFLECT_STEP {
                // The tiles the engine keeps cost nothing; the others take a tile's seconds each.
                tiles_run = tiles_to_run > 0;
                let per_tile = database.patch_seconds(&step.model_id, &device)?;
                unmeasured_tiles |= tiles_run && per_tile.is_none();
                per_tile.unwrap_or(0.0) * tiles_to_run as f64
            } else if step.kind == REMOVE_STEP {
                if remove_is_generative || remove_to_run == 0 {
                    0.0
                } else {
                    let timed = database.patch_seconds(&remove_timing, &device)?;
                    untimed_remove |= timed.is_none();
                    timed.unwrap_or(0.0)
                }
            } else {
                database
                    .patch_seconds(&timing_key(&step.model_id, output_scale), &device)?
                    .unwrap_or(0.0)
            };
        }
        seconds
    };
    // A photo bundle (Kandinsky ImageSR) loads 4 to 8 GB and takes tens of seconds a tile: an
    // unknown time would count 0, so under Automatic its first look on this device waits for
    // `Update preview`, with no time on the button. Once timed, the rule of every step decides.
    let untimed_bundle = {
        let database = lock(&state.database)?;
        let mut untimed = false;
        for step in template.iter().take(runnable).skip(shown + mixed) {
            if (step.kind == "video_ai"
                || crate::catalog::photo_bundle_scales(&step.model_id).is_some())
                && database
                    .patch_seconds(&timing_key(&step.model_id, output_scale), &device)?
                    .is_none()
            {
                untimed = true;
            }
        }
        untimed
    };
    let remove_fast = remove_is_generative
        || remove_timing.is_empty()
        || lock(&state.database)?
            .patch_seconds(&remove_timing, &device)?
            .is_some_and(|seconds| seconds <= AUTO_SECONDS);
    let untimed_wait = untimed_bundle || untimed_remove;
    let estimate = if untimed_wait { 0.0 } else { estimate };
    let mut wait = match runs_by_itself(&mode, ask.force, estimate) {
        None => {
            return Err(AppError::Validation(
                "The preview patch is turned off in Settings.".into(),
            ))
        }
        Some(runs) => !runs || (untimed_wait && mode == "auto" && !ask.force),
    };
    // Under Automatic, Reflections with a tile to run waits for `Update preview` whatever its
    // time: a tile loads up to 13 GB and takes about 12 s, and before it is measured it counts 0.
    if tiles_run && mode == "auto" && !ask.force {
        wait = true;
    }
    // Under Automatic, steps that are too slow to run by themselves do not hold back the
    // fix whose strength changed: the request is cut after the last step that costs nothing
    // and the rest waits behind `Update preview`.
    let mut rest_waits = false;
    let mut sent = runnable;
    if wait && mixed > 0 && mode != "manual" {
        wait = false;
        rest_waits = true;
        sent = shown + mixed;
    }
    // A photo job keeps its working depth until the file is written; the patch shows the same
    // numbers. A video frame is always 8-bit.
    let working_depth = if media.kind == "video" {
        8
    } else {
        input.output_bit_depth
    };
    // Even a wait replaces the run before it: its answer would be for another plan.
    let patch_id = format!("patch-{}", Uuid::new_v4());
    let expected_source_file_identity = state
        .verified_media_identities
        .lock()
        .ok()
        .and_then(|identities| identities.get(&media.path).copied())
        .and_then(|identity| serde_json::to_value(identity).ok());
    let sent_stages = &stages[..sent];
    let sent_output_scale = if sent_stages.iter().any(|stage| {
        stage.role.as_deref() == Some("primary") || stage.kind.as_deref() == Some("upscale")
    }) {
        output_scale
    } else {
        1
    };
    let mut message_data = json!({
        "patch_id": patch_id,
        "slot": slot,
        "image_path": media.path,
        "frame_index": frame_index,
        "region": {
            "x": ask.region.x,
            "y": ask.region.y,
            "width": ask.region.width,
            "height": ask.region.height,
        },
        "padding": PADDING,
        "stages": sent_stages,
        "output_scale": sent_output_scale,
        "device": device,
        "precision": precision,
        "tile_size": input.tile_size,
        "halo": input.halo,
        "neural_engine": input.neural_engine,
        "safe_memory": input.safe_memory,
        // Reflections' tiles take minutes: under Automatic only the click on `Update
        // preview` allows them, so a tile the engine no longer holds ends the run stale.
        "may_run_tiles": ask.force || mode != "auto",
        "may_run_remove": ask.force || mode != "auto" || remove_fast,
        "output_bit_depth": working_depth,
    });
    if let Some(identity) = expected_source_file_identity {
        if let Some(obj) = message_data.as_object_mut() {
            obj.insert("expected_source_file_identity".into(), identity);
        }
    }
    if media.kind == "video" && supports_patch_external_ffmpeg && !external_ffmpeg.is_empty() {
        if let Some(obj) = message_data.as_object_mut() {
            obj.insert("external_ffmpeg".into(), json!(external_ffmpeg));
        }
    }
    let message = json!({
        "type": "patch_request",
        "data": message_data,
    });
    let run = !wait && sent > 0;

    let stale = {
        let mut runtime = lock(&state.runtime)?;
        let mut book = lock(&state.patch)?;
        let slot_book = book.slot(slot);
        stop_run(state, slot_book);
        let patch = slot_state(&mut runtime, slot);
        let mut steps = template;
        for (index, step) in steps.iter_mut().enumerate().take(shown) {
            *step = patch.steps[index].clone();
        }
        // A step that is only mixed again keeps its picture while it runs, so the patch goes
        // on showing it; the new picture replaces it when it lands (`apply_done`).
        if run {
            let remixed = (shown + mixed).min(sent);
            for (index, step) in steps.iter_mut().enumerate().take(remixed).skip(shown) {
                if let Some(old) = patch.steps.get(index) {
                    *step = PatchStep {
                        state: "running".into(),
                        ..old.clone()
                    };
                }
            }
        }
        // The steps still to run keep their last picture, which the window shows dashed until the
        // new one lands (`apply_done` replaces it and removes its file). Only for the same photo
        // and place and the same step at that place: a picture never moves to another step. A
        // slider asks for the steps up to its own alone, and then the later ones show nothing.
        let same_place = ask.stage_limit.is_none()
            && patch.media_id == ask.media_id
            && patch.frame_index == frame_index
            && patch.region.as_ref() == Some(&ask.region);
        if same_place {
            for (index, step) in steps.iter_mut().enumerate().skip(shown) {
                if !step.url.is_empty() || step.state != "waiting" {
                    continue;
                }
                let Some(old) = patch.steps.get(index) else {
                    continue;
                };
                if !old.url.is_empty()
                    && old.kind == step.kind
                    && old.fix == step.fix
                    && old.model_id == step.model_id
                {
                    step.url.clone_from(&old.url);
                    step.width = old.width;
                    step.height = old.height;
                    step.seconds = old.seconds;
                }
            }
        }
        let kept: Vec<&str> = steps.iter().map(|step| step.url.as_str()).collect();
        let stale: Vec<String> = patch
            .steps
            .iter()
            .filter(|step| !step.url.is_empty() && !kept.contains(&step.url.as_str()))
            .map(|step| step.url.clone())
            .collect();
        patch.media_id.clone_from(&ask.media_id);
        patch.region = Some(ask.region.clone());
        patch.frame_index = frame_index;
        patch.error.clear();
        patch.steps = steps;
        // A wait shows no time while Reflections' seconds per tile are not known.
        patch.estimate_seconds = if (wait || rest_waits) && !unmeasured_tiles {
            estimate
        } else {
            0.0
        };
        patch.run_estimate_seconds = if run && !unmeasured_tiles {
            estimate
        } else {
            0.0
        };
        patch.state = if wait {
            "stale"
        } else if run {
            "running"
        } else {
            "ready"
        }
        .into();
        slot_book.context = context;
        slot_book.signatures = signatures;
        slot_book.bases = bases;
        slot_book.rest_waits = rest_waits;
        slot_book.device = device;
        slot_book.ran_from = shown;
        slot_book.analysis = analysis;
        slot_book.output_scale = output_scale;
        slot_book.tiles = tiles;
        slot_book.tiles_to_run = tiles_to_run;
        slot_book.remove_timing = remove_timing;
        slot_book.remove_objects = remove_objects;
        slot_book.external_ffmpeg = external_ffmpeg;
        slot_book.supports_patch_external_ffmpeg = supports_patch_external_ffmpeg;
        slot_book.patch_id = if run { patch_id } else { String::new() };
        stale
    };
    cleanup_stale_previews(state, stale)?;
    if run {
        if let Err(error) = send(state, &message) {
            let mut runtime = lock(&state.runtime)?;
            let patch = slot_state(&mut runtime, slot);
            patch.state = "failed".into();
            patch.error = error.to_string();
            return Err(error);
        }
        lock(&state.patch)?.slot(slot).running = true;
    }
    Ok(())
}

/// The engine's `patch_*` messages, applied to the slot whose run they name. A message for
/// a run that was replaced or cancelled is dropped.
pub(crate) fn apply_message(
    state: &Arc<AppState>,
    envelope: &crate::types::WorkerEnvelope,
) -> AppResult<()> {
    let data = &envelope.data;
    let patch_id = data["patch_id"].as_str().unwrap_or_default();
    let kind = envelope.message_type.as_str();
    if kind == "patch_stage" && data["state"] == "done" {
        return apply_done(state, patch_id, data);
    }
    let mut runtime = lock(&state.runtime)?;
    let mut book = lock(&state.patch)?;
    let Some(slot) = book.slot_of(patch_id) else {
        return Ok(());
    };
    let patch = slot_state(&mut runtime, slot);
    match kind {
        "patch_started" => patch.state = "running".into(),
        "patch_stage" => {
            let index = data["stage_index"].as_u64().unwrap_or(u64::MAX);
            let Some(step) = usize::try_from(index)
                .ok()
                .and_then(|index| patch.steps.get_mut(index))
            else {
                return Ok(());
            };
            match data["state"].as_str() {
                Some("running") if matches!(step.state.as_str(), "waiting" | "running") => {
                    step.state = "running".into();
                    step.done = u32::try_from(data["done"].as_u64().unwrap_or(0)).unwrap_or(0);
                    step.total = u32::try_from(data["total"].as_u64().unwrap_or(0)).unwrap_or(0);
                }
                Some("skipped") => {
                    step.state = "skipped".into();
                    step.note = data["note"].as_str().unwrap_or_default().to_owned();
                    step.done = 0;
                    step.total = 0;
                }
                _ => {}
            }
        }
        "patch_completed" => {
            book.slot(slot).running = false;
            // The engine stopped before a Reflections step whose tiles it no longer holds (its
            // idle release drops them without a message) and was not allowed to run them: the
            // host forgets the tiles it believed held, so the next request waits for the click.
            let engine_dropped_tiles = data["stale"].as_bool().unwrap_or(false);
            if engine_dropped_tiles {
                book.tiles.clear();
                book.analyses.clear();
                book.remove_objects.clear();
            }
            if patch.state == "running" {
                patch.run_estimate_seconds = 0.0;
                patch.state = if engine_dropped_tiles || book.slot(slot).rest_waits {
                    "stale"
                } else {
                    "ready"
                }
                .into();
                if engine_dropped_tiles {
                    patch.estimate_seconds = 0.0;
                    for step in &mut patch.steps {
                        if step.state == "running" {
                            step.state = "waiting".into();
                            step.done = 0;
                            step.total = 0;
                        }
                    }
                }
            }
        }
        "patch_failed" => {
            let slot_book = book.slot(slot);
            slot_book.running = false;
            let needs_engine_hint =
                !slot_book.supports_patch_external_ffmpeg && !slot_book.external_ffmpeg.is_empty();
            patch.state = "failed".into();
            patch.run_estimate_seconds = 0.0;
            let mut error = data["error_message"]
                .as_str()
                .unwrap_or_default()
                .to_owned();
            if needs_engine_hint && error.contains("patent-licensed format") {
                if !error.ends_with('.') {
                    error.push('.');
                }
                error.push_str(
                    " Update the inference engine under Settings › Engine so the preview can use your selected FFmpeg.",
                );
            }
            patch.error = error;
            for step in &mut patch.steps {
                if step.state == "running" {
                    step.state = "waiting".into();
                    step.done = 0;
                    step.total = 0;
                }
            }
        }
        "patch_cancelled" => {
            book.slot(slot).running = false;
            if patch.state == "running" {
                patch.state = "idle".into();
                patch.run_estimate_seconds = 0.0;
                for step in &mut patch.steps {
                    if step.state == "running" {
                        step.state = "waiting".into();
                        step.done = 0;
                        step.total = 0;
                    }
                }
            }
        }
        _ => {}
    }
    Ok(())
}

fn apply_done(state: &Arc<AppState>, patch_id: &str, data: &Value) -> AppResult<()> {
    let index =
        usize::try_from(data["stage_index"].as_u64().unwrap_or(u64::MAX)).unwrap_or(usize::MAX);
    let cached = data["cached"].as_bool().unwrap_or(false);
    let elapsed = data["elapsed_seconds"].as_f64().unwrap_or(0.0);
    let note = data["note"].as_str().unwrap_or_default().to_owned();
    let known = {
        let runtime = lock(&state.runtime)?;
        let mut book = lock(&state.patch)?;
        book.slot_of(patch_id).map(|slot| {
            let step = runtime
                .patches
                .as_ref()
                .map(|patches| if slot == "a" { &patches.a } else { &patches.b })
                .and_then(|patch| patch.steps.get(index))
                .map(|step| (step.model_id.clone(), step.kind.clone()));
            let slot_book = book.slot(slot);
            // A Low light step the engine worked out (not one of the steps before `ran_from`,
            // which it answers from its cache): it keeps the photo's analysis now.
            let worked = index >= slot_book.ran_from;
            let analysis = worked.then(|| slot_book.analysis.clone());
            let tiles = worked.then(|| (slot_book.tiles.clone(), slot_book.tiles_to_run));
            let remove = worked.then(|| {
                (
                    slot_book.remove_timing.clone(),
                    slot_book.remove_objects.clone(),
                )
            });
            (
                step,
                slot_book.device.clone(),
                analysis,
                tiles,
                remove,
                slot_book.output_scale,
            )
        })
    };
    let Some((Some((model_id, kind)), device, analysis, tiles, remove, output_scale)) = known
    else {
        return Ok(());
    };
    let lowlight = kind == LOWLIGHT_STEP;
    if kind == DEREFLECT_STEP {
        if let Some((tiles, to_run)) = tiles {
            // Reflections is timed per tile it ran; the engine keeps the square's tiles now.
            if !cached && to_run > 0 {
                lock(&state.database)?.record_patch_seconds(
                    &model_id,
                    &device,
                    elapsed / to_run as f64,
                )?;
            }
            lock(&state.patch)?.tiled(&tiles);
        }
    } else if kind == REMOVE_STEP {
        if let Some((timing, objects)) = remove {
            if !cached && note.is_empty() && !timing.is_empty() {
                lock(&state.database)?.record_patch_seconds(&timing, &device, elapsed)?;
            }
            if note.is_empty() && !objects.is_empty() {
                lock(&state.patch)?.removed(&objects);
            }
        }
    } else if !cached && note.is_empty() {
        lock(&state.database)?.record_patch_seconds(
            &timing_key(&model_id, output_scale),
            &device,
            elapsed,
        )?;
    }
    if let (true, Some(analysis)) = (lowlight, analysis) {
        let mut book = lock(&state.patch)?;
        book.analysed(&analysis);
        // `cached` here: the analysis was applied again and no model ran.
        if cached && elapsed.is_finite() && elapsed > 0.0 {
            book.remix_seconds.insert(device, elapsed);
        }
    }
    // Written outside the locks: the window reads snapshots meanwhile.
    let url = crate::preview_cache::save_png_base64(
        &state.paths.preview_root,
        data["png_base64"].as_str().unwrap_or_default(),
    )
    .unwrap_or_default();
    let stale = {
        let mut runtime = lock(&state.runtime)?;
        let mut book = lock(&state.patch)?;
        match book.slot_of(patch_id) {
            Some(slot) => {
                let step = slot_state(&mut runtime, slot).steps.get_mut(index);
                match step {
                    Some(step) => {
                        step.state = "done".into();
                        step.width =
                            u32::try_from(data["width"].as_u64().unwrap_or(0)).unwrap_or(0);
                        step.height =
                            u32::try_from(data["height"].as_u64().unwrap_or(0)).unwrap_or(0);
                        step.seconds = elapsed;
                        step.note = note;
                        step.done = 0;
                        step.total = 0;
                        if url.is_empty() || url == step.url {
                            String::new()
                        } else {
                            std::mem::replace(&mut step.url, url)
                        }
                    }
                    None => url,
                }
            }
            // The run was replaced while the picture was written.
            None => url,
        }
    };
    cleanup_stale_previews(state, vec![stale])
}

/// The address of a finished step's picture, for the message the window gets.
pub(crate) fn step_url(state: &AppState, patch_id: &str, index: u64) -> Option<String> {
    let runtime = state.runtime.lock().ok()?;
    let mut book = state.patch.lock().ok()?;
    let slot = book.slot_of(patch_id)?;
    let patches = runtime.patches.as_ref()?;
    let patch = if slot == "a" { &patches.a } else { &patches.b };
    patch
        .steps
        .get(usize::try_from(index).ok()?)
        .map(|step| step.url.clone())
        .filter(|url| !url.is_empty())
}

#[cfg(test)]
mod tests;

#[cfg(test)]
mod moving_models_tests {
    use std::sync::{atomic::Ordering, mpsc, Arc};

    use serde_json::json;

    use super::*;
    use crate::{paths::AppPaths, types::EngineInfo};

    #[test]
    fn patch_preview_marks_slot_busy_while_models_are_moving() {
        let directory = tempfile::tempdir().unwrap();
        let state = Arc::new(AppState::from_paths(AppPaths::under(directory.path())).unwrap());
        let image = directory.path().join("photo.png");
        std::fs::write(&image, b"source").unwrap();
        state.grants.grant_media_file(&image);
        {
            let database = lock(&state.database).unwrap();
            database
                .insert_media("media", image.to_str().unwrap(), "photo.png", "image")
                .unwrap();
            database
                .update_media_probe(
                    image.to_str().unwrap(),
                    "image",
                    2000,
                    1500,
                    1,
                    0.0,
                    0.0,
                    "preview",
                    "",
                    "",
                    true,
                    "",
                )
                .unwrap();
        }
        *lock(&state.engine).unwrap() = Some(EngineInfo {
            protocol_version: 1,
            minimum_protocol_version: 1,
            engine_id: "test".into(),
            engine_version: "0".into(),
            features: vec!["patch_preview".into()],
            model_formats: Vec::new(),
            video_engines: Vec::new(),
        });
        let (sender, sent) = mpsc::channel();
        *lock(&state.worker.sender).unwrap() = Some(sender);

        state.moving_models.store(true, Ordering::SeqCst);

        let input: StartBatchInput = serde_json::from_value(json!({
            "media_ids": ["media"],
            "batch_mode": false,
            "task": "upscale",
            "model_id": "hat_s_x4",
            "video_model_id": "frame_by_frame",
            "fix_stages": [],
            "custom_model_path": "",
            "output_directory": "",
            "output_format": "png",
            "output_scale": 4,
            "preserve_metadata": true,
            "jpeg_quality": 98,
            "device": "cpu",
            "tile_size": 256,
            "halo": 32,
            "precision": "fp32",
            "safe_memory": false,
            "deflicker": false,
            "deflicker_window": 3,
            "video_container": "mp4",
            "video_crf": 18,
            "enable_face_model": false,
            "face_fidelity": 70,
            "enable_live_preview": true,
            "allow_unsafe_pickle_model": false
        }))
        .unwrap();
        let ask = PatchAsk {
            media_id: "media".into(),
            slot: "a".into(),
            region: PatchRegion {
                x: 160,
                y: 96,
                width: 384,
                height: 384,
            },
            frame_index: None,
            input,
            replace: None,
            alternative: None,
            alternative_offers: None,
            stage_limit: None,
            force: false,
        };
        request_checked(&state, ask).unwrap();
        let patches = lock(&state.runtime)
            .unwrap()
            .patches
            .clone()
            .unwrap_or_default();
        assert_eq!(patches.a.state, "busy");
        assert!(sent.try_recv().is_err());
    }
}
