//! Suggestions (docs/design/autopilot.md, 8.3): the host's half of `Check this photo` and the plan
//! it suggests.
//!
//! - **Grants.** The window names a `media_id`; the host sends the path of the media row it holds.
//! - **Cache.** What the engine found lives in memory only, at most `CACHE_LIMIT` entries, keyed
//!   by the file's identity, the check's preprocessing and calibration and its model's SHA-256.
//! - **Late answers.** Each request gets a generation; an answer counts only when it answers the
//!   newest request for its photo and describes the same file the host asked about.
//! - **Plan.** `RuntimeStatus.autopilot` for the selected photo, from the cached findings, the
//!   settings, the catalog, the capabilities and the planner's table (`resources/autopilot.json`).
//!   Its `plan_id` hashes the photo's identity, the settings revision, the table's version and the
//!   chosen entry.
//! - **Use and Undo.** `use_suggestion` recomputes the plan, applies it only when its id is the
//!   one shown, and writes the one fix into `UiSettings`, so a job sees ordinary settings.
//!   `undo_suggestion` reverts only the fields that still hold the suggestion's value.
//! - **Where the check runs.** Never beside a job on the CPU; beside a GPU job, on two threads at
//!   low priority.
//!
//! Lock order: `scheduler`, `settings_io`, then single locks one at a time; `autopilot` is never
//! held while another lock is taken.

use std::{
    collections::{BTreeMap, HashMap, VecDeque},
    path::Path,
    sync::{Arc, LazyLock},
    time::UNIX_EPOCH,
};

use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use tauri::{AppHandle, State};

use crate::{
    error::{AppError, AppResult},
    state::{emit_state_changed, lock, AppState},
    types::{
        AutopilotApplied, AutopilotChange, AutopilotExplainItem, AutopilotFinding,
        AutopilotFixChange, AutopilotGenerative, AutopilotOffer, AutopilotPlan, AutopilotPlanCost,
        AutopilotReason, AutopilotRegion, CapabilityInfo, CatalogManifest, CatalogModel,
        EngineInfo, FixStageSelection, MediaItem, StartBatchInput, StepStageSelection, SuggestLook,
        UiSettings, WorkerEnvelope,
    },
    worker::send,
};

mod explain;
mod look;
mod quicker;
mod rules;

/// The engine feature that answers `diagnose_request`.
pub(crate) const FEATURE: &str = "diagnosis";
/// The most checked photos the host keeps findings for.
pub(crate) const CACHE_LIMIT: usize = 256;
/// The most photos whose last check request the host remembers.
const CHECKS_KEPT: usize = 256;
/// ONNX Runtime's intra-op threads for a check (5.4).
const CHECK_THREADS: u32 = 2;
/// Nine places of the photo, a 3 x 3 grid (5.3).
const MAX_CROPS: u32 = 9;
const DIAGNOSIS_PURPOSE: &str = "diagnosis";
/// Local pre-release diagnosis network (`PENDING_DIAGNOSIS_MODEL` in `model_catalog.py`): used
/// directly when placed in the models folder before its release download URL is published.
const LOCAL_DIAGNOSIS_ID: &str = "localsr_diagnosis_v2";
const LOCAL_DIAGNOSIS_FILE: &str = "localsr_diagnosis_v2.onnx";
const LOCAL_DIAGNOSIS_SIZE: u64 = 6_958_397;
const LOCAL_DIAGNOSIS_SHA256: &str =
    "6dc4be40432b1f9f165e893b3f3981bdd5571f092225330e9e983ac3663f4d69";
const LEVELS: [&str; 4] = ["none", "slight", "clear", "strong"];
/// The defects of the first release, in the order the window lists them.
const DEFECTS: [&str; 2] = ["noise", "jpeg"];
const SCENE_SIGNALS: [&str; 10] = [
    "content", "upscale", "faces", "blur", "lowlight", "halos", "text", "scan", "flicker", "shake",
];
const ALL_FINDING_ORDER: [&str; 15] = [
    "noise",
    "jpeg",
    "blur",
    "lowlight",
    "halos",
    "text",
    "faces",
    "upscale",
    "content",
    "scan",
    "flicker",
    "shake",
    "monochrome",
    "marks_found",
    "glass",
];
const FIX_STRENGTH_PARAM: &str = crate::commands::FIX_STRENGTH_PARAM;
/// A fix's strength below Full needs both: the parameter and the mix.
const STRENGTH_FEATURES: [&str; 2] = ["fix_strength", "stage_params_and_masks"];
/// Strengths closer than this are the same stop (`strengthLabel` in fixRows.ts).
const SAME_STRENGTH: f64 = 0.005;
/// The window's smallest photo for a suggestion (7.6).
const MIN_SIDE: u32 = 96;

/// The refusal of 4.3, when what `Use` would apply is no longer what was shown.
pub(crate) const CHANGED: &str = "The photo or the settings changed.";
const SWITCHED_OFF: &str = "Suggestions are off. Turn them on in Settings, Labs.";
const NO_FEATURE: &str = "This engine cannot check photos. Update LocalSR.";
const CPU_JOB: &str = "A job is running on the CPU. Check this photo when it has finished.";
const NOT_A_PHOTO: &str = "Only a photo or video that has finished loading can be checked.";
const MODEL_MISSING: &str = "Download the photo check's model first.";
const PREVIEW_SLOT: &str = "The suggested plan is previewed in slot B, on its own.";

// ---------------------------------------------------------------------------------------------
// The planner's table (6.3), written by scripts/export_autopilot.py.

#[cfg(not(test))]
const TABLE_JSON: &str = include_str!("../resources/autopilot.json");
// The planner's rules are tested on the pilot table (`export_autopilot.py --pilot --output
// src/autopilot/pilot-table.json`), whose numbers stay put when a new search is exported; the
// shipped table is checked on its own in tests.rs.
#[cfg(test)]
const TABLE_JSON: &str = include_str!("autopilot/pilot-table.json");

static TABLE: LazyLock<Table> =
    LazyLock::new(|| Table::parse(TABLE_JSON).expect("bundled autopilot.json must be valid"));

#[derive(Debug, Deserialize)]
pub(crate) struct Table {
    measured: bool,
    data_version: String,
    content: String,
    sizes: Vec<u32>,
    min_count: u32,
    score: Score,
    tau: f64,
    lambda: Lambda,
    baselines: Vec<Baseline>,
    plans: Vec<TablePlan>,
    cells: Vec<Cell>,
    /// The data version and a hash of the file: a new export is a new table.
    #[serde(skip)]
    version: String,
    #[serde(skip)]
    index: HashMap<String, usize>,
}

#[derive(Debug, Deserialize)]
struct Score {
    tie_margin: f64,
}

#[derive(Debug, Deserialize)]
struct Lambda {
    quick: f64,
    best: f64,
}

#[derive(Debug, Deserialize)]
struct Baseline {
    quality: String,
    size: u32,
    model_id: String,
    sha256: String,
}

#[derive(Debug, Deserialize)]
struct TablePlan {
    id: String,
    fix: String,
    model_id: String,
    sha256: String,
    strength: f64,
    /// Catalog units per megapixel of the photo.
    cost: f64,
}

#[derive(Debug, Deserialize)]
struct Cell {
    quality: String,
    size: u32,
    plan: String,
    noise: String,
    jpeg: String,
    gain: f64,
    chance_helps: f64,
    count: u32,
}

fn cell_key(quality: &str, size: u32, plan: &str, noise: &str, jpeg: &str) -> String {
    format!("{quality}|{size}|{plan}|{noise}|{jpeg}")
}

impl Table {
    pub(crate) fn parse(text: &str) -> Result<Self, serde_json::Error> {
        let mut table: Table = serde_json::from_str(text)?;
        table.version = format!("{}:{}", table.data_version, &hex(text.as_bytes())[..16]);
        table.index = table
            .cells
            .iter()
            .enumerate()
            .map(|(index, cell)| {
                (
                    cell_key(
                        &cell.quality,
                        cell.size,
                        &cell.plan,
                        &cell.noise,
                        &cell.jpeg,
                    ),
                    index,
                )
            })
            .collect();
        Ok(table)
    }

    fn baseline(&self, quality: &str, size: u32) -> Option<&Baseline> {
        self.baselines
            .iter()
            .find(|entry| entry.quality == quality && entry.size == size)
    }

    /// The cell, unless it is empty (fewer pictures than `min_count`).
    fn cell(&self, quality: &str, size: u32, plan: &str, noise: &str, jpeg: &str) -> Option<&Cell> {
        self.index
            .get(&cell_key(quality, size, plan, noise, jpeg))
            .map(|&index| &self.cells[index])
            .filter(|cell| cell.count >= self.min_count)
    }
}

pub(crate) fn table() -> &'static Table {
    &TABLE
}

fn hex(bytes: &[u8]) -> String {
    Sha256::digest(bytes)
        .iter()
        .map(|byte| format!("{byte:02x}"))
        .collect()
}

// ---------------------------------------------------------------------------------------------
// The file's identity, as the engine reports it in `file_identity`.

#[derive(Clone, Debug, Default, Deserialize, Serialize, PartialEq, Eq, Hash)]
pub(crate) struct FileIdentity {
    pub size: u64,
    /// Nanoseconds since 1970.
    pub modified: i64,
    /// 0 where the host cannot read it (Windows); the engine's value is then not compared.
    #[serde(default)]
    pub inode: u64,
    #[serde(default)]
    pub device: u64,
}

pub(crate) fn identity_on_disk(path: &Path) -> Option<FileIdentity> {
    let metadata = std::fs::metadata(path).ok()?;
    if !metadata.is_file() {
        return None;
    }
    let modified = match metadata.modified().ok()?.duration_since(UNIX_EPOCH) {
        Ok(after) => i64::try_from(after.as_nanos()).ok()?,
        Err(before) => -i64::try_from(before.duration().as_nanos()).ok()?,
    };
    #[cfg(unix)]
    let (inode, device) = {
        use std::os::unix::fs::MetadataExt;
        (metadata.ino(), metadata.dev())
    };
    #[cfg(not(unix))]
    let (inode, device) = (0, 0);
    Some(FileIdentity {
        size: metadata.len(),
        modified,
        inode,
        device,
    })
}

/// Whether the engine's identity of a file is the one the host holds.
fn same_file(engine: &FileIdentity, host: &FileIdentity) -> bool {
    engine.size == host.size
        && engine.modified == host.modified
        && (host.inode == 0 || (engine.inode == host.inode && engine.device == host.device))
}

// ---------------------------------------------------------------------------------------------
// What the host keeps: the last request per photo, the findings, and what `Use` applied.

#[derive(Clone, Debug, PartialEq, Eq, Hash)]
struct CacheKey {
    identity: FileIdentity,
    preprocessing: String,
    model_sha256: String,
    calibration: String,
}

#[derive(Clone, Debug, PartialEq)]
struct Findings {
    findings: Vec<AutopilotFinding>,
    regions: Vec<AutopilotRegion>,
}

#[derive(Clone, Debug, PartialEq)]
enum CheckState {
    Checking,
    Failed { reason: String, message: String },
}

#[derive(Clone, Debug)]
struct Check {
    generation: u64,
    request_id: String,
    path: String,
    identity: FileIdentity,
    model_sha256: String,
    state: CheckState,
}

#[derive(Clone, Debug, PartialEq)]
struct AppliedFix {
    fix: String,
    model_id: String,
    strength: f64,
    ticked: bool,
    listed: bool,
    previous_model: String,
    previous_strength: f64,
}

#[derive(Clone, Debug, PartialEq)]
struct AppliedStep {
    step: String,
    written: StepStageSelection,
    previous: Option<StepStageSelection>,
}

/// What `Use` changed, enough to put each untouched field back.
#[derive(Clone, Debug, PartialEq)]
struct Applied {
    media_id: String,
    plan_id: String,
    kind: Option<String>,
    quality: Option<(String, String)>,
    fixes: Vec<AppliedFix>,
    steps: Vec<AppliedStep>,
    content: Option<(String, String)>,
    output_scale: Option<(u32, u32)>,
    task: Option<(String, String)>,
    video_task: Option<(String, String)>,
    target_size_before: Option<crate::target_size::TargetSizeSetting>,
    /// Selected main model (`selected_model_id`): `(written, before)`.
    primary: Option<(String, String)>,
    creativity: Option<(u32, Option<serde_json::Map<String, Value>>)>,
    deflicker: Option<(bool, bool)>,
    removed_fixes: Vec<(usize, FixStageSelection, Option<usize>)>,
    removed_steps: Vec<(usize, StepStageSelection)>,
    look_card: Option<(FileIdentity, Box<AutopilotPlan>)>,
}

impl Applied {
    fn view(&self) -> AutopilotApplied {
        let mut fields = serde_json::Map::new();
        if let Some(first) = self.fixes.first() {
            fields.insert("fix".into(), json!(first.fix));
            fields.insert("tick".into(), json!(first.ticked));
            fields.insert("model_id".into(), json!(first.model_id));
            fields.insert("strength".into(), json!(first.strength));
        }
        if !self.fixes.is_empty() {
            fields.insert(
                "fixes".into(),
                json!(self
                    .fixes
                    .iter()
                    .map(|f| json!({
                        "fix": f.fix,
                        "tick": f.ticked,
                        "model_id": f.model_id,
                        "strength": f.strength,
                    }))
                    .collect::<Vec<_>>()),
            );
        }
        if !self.steps.is_empty() {
            fields.insert(
                "steps".into(),
                json!(self.steps.iter().map(|s| &s.step).collect::<Vec<_>>()),
            );
        }
        if let Some((written, _)) = &self.content {
            fields.insert("content".into(), json!(written));
        }
        if let Some((written, _)) = &self.output_scale {
            fields.insert("output_scale".into(), json!(written));
        }
        if let Some((written, _)) = &self.primary {
            fields.insert("selected_model_id".into(), json!(written));
        }
        if let Some((written, _)) = &self.creativity {
            fields.insert(
                "primary_params".into(),
                json!({(crate::commands::CREATIVITY_PARAM): written}),
            );
        }
        if let Some((written, _)) = &self.deflicker {
            fields.insert("deflicker".into(), json!(written));
        }
        if let Some((written, _)) = &self.quality {
            fields.insert("quality".into(), json!(written));
        }
        AutopilotApplied {
            media_id: self.media_id.clone(),
            plan_id: self.plan_id.clone(),
            kind: self.kind.clone(),
            fields,
        }
    }

    fn keeps_look_card(&self, settings: &UiSettings) -> bool {
        settings.task == "upscale"
            && self
                .primary
                .as_ref()
                .is_some_and(|(model, _)| settings.selected_model_id == *model)
    }

    fn look_card(
        &self,
        settings: &UiSettings,
        media_id: &str,
        identity: Option<&FileIdentity>,
    ) -> Option<AutopilotPlan> {
        let (used_identity, original) = self.look_card.as_ref()?;
        if media_id != self.media_id
            || identity != Some(used_identity)
            || !self.keeps_look_card(settings)
        {
            return None;
        }
        let mut plan = (**original).clone();
        plan.state = "matches".into();
        plan.applied = Some(self.view());
        Some(plan)
    }
}

#[derive(Default)]
pub struct AutopilotBook {
    generation: u64,
    checks: HashMap<String, Check>,
    /// The oldest first; a lookup moves its entry to the end.
    cache: VecDeque<(CacheKey, Findings)>,
    /// The engine the findings came from (`engine_id` and version).
    engine: String,
    applied: Option<Applied>,
}

impl AutopilotBook {
    fn remember(&mut self, key: CacheKey, findings: Findings) {
        self.cache.retain(|(kept, _)| *kept != key);
        self.cache.push_back((key, findings));
        while self.cache.len() > CACHE_LIMIT {
            self.cache.pop_front();
        }
    }

    fn findings_for(
        &mut self,
        identity: &FileIdentity,
        model_sha256: &str,
    ) -> Option<(CacheKey, Findings)> {
        let index = self
            .cache
            .iter()
            .rposition(|(key, _)| key.identity == *identity && key.model_sha256 == model_sha256)?;
        let entry = self.cache.remove(index)?;
        self.cache.push_back(entry.clone());
        Some(entry)
    }

    fn start_check(&mut self, media_id: &str, mut check: Check) -> Check {
        self.generation += 1;
        check.generation = self.generation;
        self.checks.insert(media_id.to_owned(), check.clone());
        if self.checks.len() > CHECKS_KEPT {
            if let Some(oldest) = self
                .checks
                .iter()
                .min_by_key(|(_, kept)| kept.generation)
                .map(|(id, _)| id.clone())
            {
                self.checks.remove(&oldest);
            }
        }
        check
    }
}

/// Suggestions were switched off: the findings go, what `Use` applied stays revertible.
pub(crate) fn switched_off(state: &AppState) {
    if let Ok(mut book) = lock(&state.autopilot) {
        book.checks.clear();
        book.cache.clear();
    }
}

/// A later manual switch away from this bundle ends the card's applied Look state.
pub(crate) fn settings_saved(state: &AppState) {
    let Ok(settings) = lock(&state.settings).map(|settings| settings.clone()) else {
        return;
    };
    if let Some(applied) = lock(&state.autopilot)
        .ok()
        .as_mut()
        .and_then(|book| book.applied.as_mut())
    {
        if applied.look_card.is_some() && !applied.keeps_look_card(&settings) {
            applied.look_card = None;
        }
    }
}

/// A new engine process knows no request: the checks under way are over.
pub(crate) fn engine_started(state: &AppState) {
    if let Ok(mut book) = lock(&state.autopilot) {
        book.checks
            .retain(|_, check| check.state != CheckState::Checking);
    }
}

/// An engine reported itself: findings of another engine or version are dropped.
pub(crate) fn engine_ready(state: &AppState, info: &EngineInfo) {
    let engine = format!("{}|{}", info.engine_id, info.engine_version);
    if let Ok(mut book) = lock(&state.autopilot) {
        if book.engine != engine {
            book.engine = engine;
            book.cache.clear();
        }
    }
}

// ---------------------------------------------------------------------------------------------
// Asking the engine, and its answers.

#[tauri::command]
pub async fn request_diagnosis(
    state: State<'_, Arc<AppState>>,
    app: AppHandle,
    media_id: String,
) -> AppResult<()> {
    let state = Arc::clone(&state);
    tauri::async_runtime::spawn_blocking(move || {
        let outcome = request_checked(&state, &media_id);
        emit_state_changed(&app);
        outcome
    })
    .await
    .map_err(|error| AppError::Config(format!("Could not check the photo: {error}")))?
}

fn has_feature(features: &[String], feature: &str) -> bool {
    features.iter().any(|f| f == feature)
}

fn diagnosis_model(catalog: &CatalogManifest) -> Option<&CatalogModel> {
    catalog.models.iter().find(|model| {
        !model.is_coming_soon() && model.purposes.iter().any(|p| p == DIAGNOSIS_PURPOSE)
    })
}

fn local_diagnosis_path(state: &AppState, settings: &UiSettings) -> Option<String> {
    let root = crate::state::effective_model_root(&state.paths, settings);
    let path = root.join(LOCAL_DIAGNOSIS_FILE);
    let meta = std::fs::metadata(&path).ok()?;
    if meta.is_file() && meta.len() == LOCAL_DIAGNOSIS_SIZE {
        Some(path.to_string_lossy().into_owned())
    } else {
        None
    }
}

fn engine_features(state: &AppState) -> AppResult<Vec<String>> {
    Ok(lock(&state.engine)?
        .as_ref()
        .map(|engine| engine.features.clone())
        .unwrap_or_default())
}

/// The device of the job the engine runs now, if one runs. A job whose request names no device
/// counts as a CPU job.
fn running_job_device(state: &AppState) -> AppResult<Option<String>> {
    let ids = {
        let runtime = lock(&state.runtime)?;
        if let Some(device) = runtime
            .speed_probe
            .as_ref()
            .and_then(|probe| probe.active_device())
        {
            return Ok(Some(device));
        }
        let mut ids = runtime.active_batch_job_ids.clone();
        if !runtime.active_job_id.is_empty() {
            ids.insert(0, runtime.active_job_id.clone());
        }
        ids
    };
    if ids.is_empty() {
        return Ok(None);
    }
    let database = lock(&state.database)?;
    for id in &ids {
        if let Some(source) = database.job_for_cpu_retry(id)? {
            let request: Value = serde_json::from_str(&source.request_json).unwrap_or_default();
            if let Some(device) = request["data"]["device"].as_str() {
                return Ok(Some(device.to_owned()));
            }
        }
    }
    Ok(Some("cpu".into()))
}

pub(crate) fn request_checked(state: &AppState, media_id: &str) -> AppResult<()> {
    if !lock(&state.settings)?.suggestions {
        return Err(AppError::Validation(SWITCHED_OFF.into()));
    }
    if !has_feature(&engine_features(state)?, FEATURE) {
        return Err(AppError::Validation(NO_FEATURE.into()));
    }
    let media = lock(&state.database)?
        .get_media(media_id)?
        .ok_or_else(|| AppError::Validation("the picture no longer exists".into()))?;
    if !matches!(media.kind.as_str(), "image" | "video") || media.probe_status != "ready" {
        return Err(AppError::Validation(NOT_A_PHOTO.into()));
    }
    state.grants.check_media_input(Path::new(&media.path))?;
    let identity = identity_on_disk(Path::new(&media.path))
        .ok_or_else(|| AppError::Validation(format!("{} is no longer available", media.name)))?;
    let model = diagnosis_model(&*lock(&state.catalog)?).cloned();
    let local_path = if model.is_none() {
        let settings = lock(&state.settings)?.clone();
        local_diagnosis_path(state, &settings)
    } else {
        None
    };
    let (model_id, model_path, model_sha256) = match model {
        None => match local_path {
            Some(path) => (
                Some(LOCAL_DIAGNOSIS_ID.to_owned()),
                Some(path),
                LOCAL_DIAGNOSIS_SHA256.to_owned(),
            ),
            None => (None, None, String::new()),
        },
        Some(model) => match model.installed_path.filter(|_| model.installed) {
            Some(path) => (Some(model.model_id), Some(path), model.sha256),
            None => return Err(AppError::Validation(MODEL_MISSING.into())),
        },
    };
    let low_priority = match running_job_device(state)? {
        Some(device) if device == "cpu" => return Err(AppError::Validation(CPU_JOB.into())),
        Some(_) => true,
        None => false,
    };
    let check = lock(&state.autopilot)?.start_check(
        media_id,
        Check {
            generation: 0,
            request_id: uuid::Uuid::new_v4().to_string(),
            path: media.path.clone(),
            identity,
            model_sha256,
            state: CheckState::Checking,
        },
    );
    let sent = send(
        state,
        &json!({"type": "diagnose_request", "data": {
            "request_id": check.request_id,
            "generation": check.generation,
            "media_path": media.path,
            "frame_index": -1,
            "model_id": model_id,
            "model_path": model_path,
            "max_crops": MAX_CROPS,
            "threads": CHECK_THREADS,
            "low_priority": low_priority,
        }}),
    );
    if let Err(error) = sent {
        let mut book = lock(&state.autopilot)?;
        if book
            .checks
            .get(media_id)
            .is_some_and(|kept| kept.generation == check.generation)
        {
            book.checks.remove(media_id);
        }
        return Err(error);
    }
    Ok(())
}

#[derive(Deserialize)]
struct Answer {
    media_path: String,
    file_identity: FileIdentity,
    preprocessing: String,
    calibration: String,
    defects: BTreeMap<String, Defect>,
    #[serde(default)]
    regions: Vec<AutopilotRegion>,
}

#[derive(Deserialize)]
struct Defect {
    severity: f64,
    level: String,
    sure: bool,
    #[serde(default)]
    evidence: serde_json::Map<String, Value>,
}

fn findings_of(defects: BTreeMap<String, Defect>) -> Vec<AutopilotFinding> {
    let mut findings: Vec<AutopilotFinding> = defects
        .into_iter()
        .map(|(defect, found)| {
            let known = LEVELS.contains(&found.level.as_str());
            AutopilotFinding {
                defect,
                level: if known { found.level } else { "none".into() },
                severity: found.severity,
                sure: known && found.sure,
                evidence: found.evidence,
            }
        })
        .collect();
    let rank = |defect: &str| {
        ALL_FINDING_ORDER
            .iter()
            .position(|known| *known == defect)
            .unwrap_or(ALL_FINDING_ORDER.len())
    };
    findings.sort_by(|a, b| {
        rank(&a.defect)
            .cmp(&rank(&b.defect))
            .then(a.defect.cmp(&b.defect))
    });
    findings
}

/// The engine's `diagnosis`, `diagnosis_failed` or `diagnosis_cancelled`. Only the answer to the
/// newest request for its photo counts, and a finding only when it describes the file the host
/// asked about.
pub(crate) fn apply_message(state: &AppState, envelope: &WorkerEnvelope) -> AppResult<()> {
    let data = &envelope.data;
    let (Some(request_id), Some(generation)) =
        (data["request_id"].as_str(), data["generation"].as_u64())
    else {
        return Ok(());
    };
    let mut book = lock(&state.autopilot)?;
    let Some(media_id) = book
        .checks
        .iter()
        .find(|(_, check)| check.request_id == request_id && check.generation == generation)
        .map(|(id, _)| id.clone())
    else {
        return Ok(());
    };
    let check = book.checks[&media_id].clone();
    match envelope.message_type.as_str() {
        "diagnosis" => {
            book.checks.remove(&media_id);
            let Ok(answer) = serde_json::from_value::<Answer>(data.clone()) else {
                book.checks.insert(
                    media_id,
                    Check {
                        state: CheckState::Failed {
                            reason: "error".into(),
                            message: "Could not check this photo.".into(),
                        },
                        ..check
                    },
                );
                return Ok(());
            };
            if answer.media_path != check.path || !same_file(&answer.file_identity, &check.identity)
            {
                // About an earlier file at the same path.
                return Ok(());
            }
            book.remember(
                CacheKey {
                    identity: check.identity,
                    preprocessing: answer.preprocessing,
                    model_sha256: check.model_sha256,
                    calibration: answer.calibration,
                },
                Findings {
                    findings: findings_of(answer.defects),
                    regions: answer.regions,
                },
            );
        }
        "diagnosis_failed" => {
            let text = |key: &str| data[key].as_str().unwrap_or_default().to_owned();
            if let Some(kept) = book.checks.get_mut(&media_id) {
                kept.state = CheckState::Failed {
                    reason: text("reason"),
                    message: text("error_message"),
                };
            }
        }
        _ => {
            book.checks.remove(&media_id);
        }
    }
    Ok(())
}

// ---------------------------------------------------------------------------------------------
// The planner (6.1 to 6.3).

/// Everything a plan is computed from, read from the state beforehand.
pub(crate) struct Inputs<'a> {
    pub table: &'a Table,
    pub catalog: &'a CatalogManifest,
    pub settings: &'a UiSettings,
    pub capabilities: &'a CapabilityInfo,
    pub features: &'a [String],
    pub selected: Vec<&'a MediaItem>,
    /// A job runs or waits.
    pub busy: bool,
}

fn reason(code: &str, args: &[(&str, Value)]) -> AutopilotReason {
    AutopilotReason {
        code: code.into(),
        args: args
            .iter()
            .map(|(key, value)| ((*key).to_owned(), value.clone()))
            .collect(),
    }
}

/// The settings the planner reads, hashed: a plan stays valid while this does not change.
pub(crate) fn settings_revision(settings: &UiSettings) -> String {
    let pins: BTreeMap<&String, &String> = settings
        .preset_pins
        .iter()
        .filter(|(slot, _)| {
            slot.starts_with("fix/") || slot.starts_with("upscale/") || slot.starts_with("video/")
        })
        .collect();
    let mut read = json!({
        "suggestions": settings.suggestions,
        "task": settings.task,
        "video_task": settings.video_task,
        "quality": settings.quality,
        "content": settings.content,
        "output_scale": settings.output_scale,
        "target_size": settings.target_size,
        "selected_model_id": settings.selected_model_id,
        "selected_video_model_id": settings.selected_video_model_id,
        "custom_model_path": settings.custom_model_path,
        "fix_stages": settings.fix_stages,
        "fixes": settings.fixes,
        "step_stages": settings.step_stages,
        "deflicker": settings.deflicker,
        "video_bit_depth": settings.video_bit_depth,
        "fix_pins": pins,
        "device_id": settings.device_id,
    });
    if settings.suggest_look != SuggestLook::Natural {
        read["suggest_look"] = json!(settings.suggest_look);
    }
    hex(read.to_string().as_bytes())[..16].to_owned()
}

/// Same size runs no upscaler: the Restore task, Upscale at 1x, or a target size that only
/// resizes this photo (`resample_only`).
fn size_of(settings: &UiSettings, media: &MediaItem) -> u32 {
    if settings.task == "video" {
        if settings.video_task == "denoise" {
            1
        } else {
            settings.output_scale
        }
    } else if settings.task == "denoise" {
        1
    } else if let Some(target) = &settings.target_size {
        if media.width > 0 && media.height > 0 {
            if let Ok(plan) = target
                .to_box()
                .and_then(|b| b.plan(media.width, media.height))
            {
                return plan.model_scale;
            }
        }
        settings.output_scale
    } else {
        settings.output_scale
    }
}

fn strength_of(stage: &FixStageSelection) -> f64 {
    stage
        .params
        .as_ref()
        .and_then(|params| params.get(FIX_STRENGTH_PARAM))
        .and_then(Value::as_f64)
        .unwrap_or(1.0)
}

fn has_extended_signals(findings: &[AutopilotFinding]) -> bool {
    findings
        .iter()
        .any(|found| SCENE_SIGNALS.contains(&found.defect.as_str()))
}

fn keeps_catalog_upscaler(inputs: &Inputs) -> bool {
    inputs.settings.quality == "custom"
        && inputs.selected[0].kind == "image"
        && (stock_upscaler(inputs.catalog, &inputs.settings.selected_model_id).is_some()
            || inputs.settings.selected_model_id == crate::catalog::VOSR_MODEL_ID)
}

fn not_offered(inputs: &Inputs) -> Option<AutopilotReason> {
    let settings = inputs.settings;
    let media = match inputs.selected.as_slice() {
        [] => return Some(reason("no_photo", &[])),
        [media] => *media,
        several => return Some(reason("several_photos", &[("count", json!(several.len()))])),
    };
    if !matches!(media.kind.as_str(), "image" | "video") {
        return Some(reason("video", &[]));
    }
    if media.probe_status != "ready" {
        return Some(reason("not_ready", &[]));
    }
    if !media.hdr_format.is_empty() {
        return Some(reason("hdr", &[]));
    }
    if media.width.min(media.height) < MIN_SIDE {
        return Some(reason("too_small", &[("minimum", json!(MIN_SIDE))]));
    }
    if settings.task == "edit" {
        return Some(reason("edit", &[]));
    }
    if media.kind == "video" {
        if !matches!(settings.task.as_str(), "video" | "upscale" | "denoise" | "") {
            return Some(reason("task", &[("task", json!(settings.task))]));
        }
        let vscale = if settings.video_task == "denoise" {
            1
        } else {
            settings.output_scale
        };
        if vscale > 1
            && !settings.selected_video_model_id.is_empty()
            && settings.selected_video_model_id != "frame_by_frame"
        {
            return Some(reason(
                "main_model",
                &[("model_id", json!(settings.selected_video_model_id))],
            ));
        }
    } else if !matches!(settings.task.as_str(), "upscale" | "denoise") {
        return Some(reason("task", &[("task", json!(settings.task))]));
    }
    if !matches!(
        settings.content.as_str(),
        "" | "photo" | "illustration" | "film" | "old_video" | "scan"
    ) {
        return Some(reason("not_photo", &[("content", json!(settings.content))]));
    }
    let main = settings.selected_model_id.as_str();
    // `custom_model_path` alone is the remembered file: jobs use it only while it is picked.
    if main == "__custom__" {
        return Some(reason("main_model", &[("model_id", json!("custom"))]));
    }
    if inputs.catalog.photo_models.iter().any(|model| {
        !model.is_coming_soon()
            && model.model_id == main
            && model.model_id != crate::catalog::VOSR_MODEL_ID
    }) {
        return Some(reason("main_model", &[("model_id", json!(main))]));
    }
    if !matches!(settings.quality.as_str(), "quick" | "best") && !keeps_catalog_upscaler(inputs) {
        return Some(reason("quality", &[("quality", json!(settings.quality))]));
    }
    None
}

/// What the planner decided for one Quality.
struct Decision {
    state: &'static str,
    change: Option<AutopilotChange>,
    reason: AutopilotReason,
    notes: Vec<AutopilotReason>,
    added_cost: f64,
    download_bytes: u64,
    chosen: String,
    explain: Vec<AutopilotExplainItem>,
}

impl Decision {
    fn nothing(state: &'static str, reason: AutopilotReason) -> Self {
        let explain = vec![explain::refusal(&reason)];
        Self {
            state,
            change: None,
            reason,
            notes: Vec::new(),
            added_cost: 0.0,
            download_bytes: 0,
            chosen: String::new(),
            explain,
        }
    }

    fn with_explain(mut self, explain: Vec<AutopilotExplainItem>) -> Self {
        self.explain = explain;
        self
    }
}

struct Candidate<'a> {
    index: usize,
    plan: &'a TablePlan,
    cell: &'a Cell,
    model: &'a CatalogModel,
    net: f64,
    pinned: bool,
    current: bool,
}

/// Higher net gain first; then an installed model, then the model the row already has, then the
/// table's order.
fn better(a: &Candidate, b: &Candidate) -> std::cmp::Ordering {
    a.net
        .partial_cmp(&b.net)
        .unwrap_or(std::cmp::Ordering::Equal)
        .then(a.model.installed.cmp(&b.model.installed))
        .then(a.current.cmp(&b.current))
        .then(b.index.cmp(&a.index))
}

fn too_heavy(model: &CatalogModel, capabilities: &CapabilityInfo, device: &str) -> bool {
    let Some(device) = capabilities.devices.iter().find(|entry| entry.id == device) else {
        return false;
    };
    device.total_memory > 0
        && model.vram_estimate_mb > 0
        && model.vram_estimate_mb.saturating_mul(1024 * 1024) > device.total_memory
}

/// The saved model for a fix and Quality, when it is still one a preset may run for that fix.
fn pinned_model<'a>(
    catalog: &'a CatalogManifest,
    settings: &UiSettings,
    fix: &str,
    quality: &str,
) -> Option<&'a CatalogModel> {
    let id = settings.preset_pins.get(&format!("fix/{fix}/{quality}"))?;
    catalog.models.iter().find(|model| {
        !model.is_coming_soon()
            && model.model_id == *id
            && model.native_scale == 1
            && model.fixes.iter().any(|found| found == fix)
            && model.commercial_use_allowed == Some(true)
            && !model.terms_acceptance_required
            && model.automated_download_allowed
    })
}

fn content_match_score(model: &CatalogModel, content: &str) -> u8 {
    let has = |p: &str| model.purposes.iter().any(|x| x == p);
    match content {
        "illustration" => {
            if has("illustration") || has("anime") {
                2
            } else if has("general") {
                1
            } else {
                0
            }
        }
        "film" | "old_video" => {
            if has(content) {
                2
            } else if has("photo") || has("general") {
                1
            } else {
                0
            }
        }
        _ => {
            if has("photo") {
                2
            } else if has("general") {
                1
            } else {
                0
            }
        }
    }
}

fn rank_quality_cmp(a: &CatalogModel, b: &CatalogModel, quality: &str) -> std::cmp::Ordering {
    if quality == "quick" {
        b.speed_tier
            .cmp(&a.speed_tier)
            .then_with(|| {
                b.speed_factor
                    .partial_cmp(&a.speed_factor)
                    .unwrap_or(std::cmp::Ordering::Equal)
            })
            .then_with(|| {
                a.memory_factor
                    .partial_cmp(&b.memory_factor)
                    .unwrap_or(std::cmp::Ordering::Equal)
            })
            .then_with(|| a.size_bytes.cmp(&b.size_bytes))
            .then_with(|| a.model_id.cmp(&b.model_id))
    } else {
        b.quality_tier
            .cmp(&a.quality_tier)
            .then_with(|| b.size_bytes.cmp(&a.size_bytes))
            .then_with(|| b.speed_tier.cmp(&a.speed_tier))
            .then_with(|| a.model_id.cmp(&b.model_id))
    }
}

fn upscale_model(model: &CatalogModel) -> bool {
    model.native_scale > 1 && model.stage == "upscale"
}

fn stock_upscaler<'a>(catalog: &'a CatalogManifest, id: &str) -> Option<&'a CatalogModel> {
    catalog
        .models
        .iter()
        .find(|model| model.model_id == id && !model.is_coming_soon() && upscale_model(model))
}

fn model_refusal(
    model: &CatalogModel,
    inputs: &Inputs,
    needs_preset_slot: bool,
    needs_commercial_use: bool,
) -> Option<AutopilotReason> {
    if model.is_coming_soon() {
        return Some(reason("coming_soon", &[]));
    }
    if needs_preset_slot && !model.preset_eligible {
        return Some(reason("not_preset", &[]));
    }
    if model.terms_acceptance_required
        || !model.automated_download_allowed
        || (needs_commercial_use && model.commercial_use_allowed != Some(true))
    {
        return Some(reason("licence", &[]));
    }
    explain::memory_reason(model, inputs.capabilities, &inputs.settings.device_id)
        .filter(|why| why.code == "too_heavy")
}

fn choose_preset_upscaler<'a>(
    inputs: &Inputs<'a>,
    quality: &str,
    content: &str,
) -> (Option<&'a CatalogModel>, AutopilotExplainItem) {
    let slot_task = if inputs.selected[0].kind == "video" {
        "video"
    } else {
        "upscale"
    };
    let mut entry = explain::item("upscaler", "skip", None, vec![reason("no_model", &[])]);
    let mut pinned = None;
    for pin_slot in [
        format!("{slot_task}/{content}/{quality}"),
        format!("upscale/{content}/{quality}"),
    ] {
        let Some(pin_id) = inputs.settings.preset_pins.get(&pin_slot) else {
            continue;
        };
        let candidate = inputs
            .catalog
            .models
            .iter()
            .find(|m| &m.model_id == pin_id && upscale_model(m));
        match candidate {
            Some(model) => {
                if let Some(why) = model_refusal(model, inputs, false, true) {
                    explain::reject(&mut entry, pin_id, why);
                } else {
                    pinned = Some((model, pin_slot));
                    break;
                }
            }
            None => explain::reject(&mut entry, pin_id, reason("not_preset", &[])),
        }
    }
    let mut ranked: Vec<_> = inputs
        .catalog
        .models
        .iter()
        .filter(|model| upscale_model(model))
        .collect();
    ranked.sort_by(|a, b| {
        content_match_score(b, content)
            .cmp(&content_match_score(a, content))
            .then_with(|| rank_quality_cmp(a, b, quality))
    });
    let eligibility = |model: &CatalogModel| {
        model_refusal(model, inputs, true, true).or_else(|| {
            (content_match_score(model, content) == 0)
                .then(|| reason("not_for_content", &[("content", json!(model.content))]))
        })
    };
    let chosen = pinned.as_ref().map(|(model, _)| *model).or_else(|| {
        ranked
            .iter()
            .copied()
            .find(|model| eligibility(model).is_none())
    });
    if let Some(model) = chosen {
        entry.chosen = Some(model.model_id.clone());
        entry.because = explain::model_reasons(
            model,
            inputs,
            quality,
            pinned.as_ref().map(|(_, slot)| slot.as_str()),
        );
        let tier = content_match_score(model, content);
        if tier > 0 {
            entry.because.push(reason(
                "content_fit",
                &[("content", json!(content)), ("tier", json!(tier))],
            ));
        }
    }
    for model in ranked {
        if chosen.is_some_and(|model_chosen| model_chosen.model_id == model.model_id) {
            continue;
        }
        let why = eligibility(model).or_else(|| {
            chosen.map(|chosen| {
                if let Some((_, slot)) = &pinned {
                    return reason("pinned", &[("slot", json!(slot))]);
                }
                if content_match_score(model, content) < content_match_score(chosen, content) {
                    return reason("not_for_content", &[("content", json!(model.content))]);
                }
                explain::lower_rank(model, chosen, quality)
            })
        });
        if let Some(why) = why {
            explain::reject(&mut entry, &model.model_id, why);
        }
    }
    (chosen, entry)
}

struct BlurOptions<'a> {
    chosen: Option<(&'a CatalogModel, bool)>,
    rejected: Vec<(&'a CatalogModel, AutopilotReason)>,
}

fn blur_options<'a>(inputs: &Inputs<'a>, quality: &str) -> BlurOptions<'a> {
    let pinned = pinned_model(inputs.catalog, inputs.settings, "blur", quality);
    let mut refused = Vec::new();
    let mut chosen = None;
    if let Some(model) = pinned {
        if let Some(why) = model_refusal(model, inputs, false, true) {
            refused.push((model, why));
        } else {
            chosen = Some((model, true));
        }
    }
    let mut group: Vec<_> = inputs
        .catalog
        .models
        .iter()
        .filter(|m| {
            m.native_scale == 1
                && (m.fixes.iter().any(|fix| fix == "blur")
                    || m.purposes.iter().any(|p| p == "deblur"))
        })
        .collect();
    group.sort_by(|a, b| rank_quality_cmp(a, b, quality));
    for model in group {
        if chosen.is_some_and(|(chosen, _)| chosen.model_id == model.model_id) {
            continue;
        }
        if let Some(why) = model_refusal(model, inputs, true, true) {
            refused.push((model, why));
        } else if let Some((winner, pinned)) = chosen {
            let why = if pinned {
                reason("pinned", &[("slot", json!(format!("fix/blur/{quality}")))])
            } else {
                explain::lower_rank(model, winner, quality)
            };
            refused.push((model, why));
        } else {
            chosen = Some((model, false));
        }
    }
    BlurOptions {
        chosen,
        rejected: refused,
    }
}

fn step_detector_download(catalog: &CatalogManifest, step_id: &str) -> u64 {
    let Some(step) = crate::steps::registry().step(step_id) else {
        return 0;
    };
    step.downloads
        .iter()
        .filter_map(|dl| {
            catalog
                .step_downloads
                .iter()
                .find(|m| m.model_id == dl.id)
                .map_or(Some(dl.size_bytes), |m| {
                    (!m.is_coming_soon() && !m.installed).then_some(m.size_bytes)
                })
        })
        .sum()
}

struct TableOptions<'a> {
    candidates: Vec<Candidate<'a>>,
    refused: Vec<(&'a TablePlan, AutopilotReason)>,
}

impl<'a> TableOptions<'a> {
    fn winner(&self, table: &Table) -> Option<&Candidate<'a>> {
        let best = self.candidates.first()?;
        if best.model.installed {
            return Some(best);
        }
        Some(
            self.candidates
                .iter()
                .find(|candidate| {
                    candidate.model.installed
                        && candidate.cell.gain >= best.cell.gain - table.score.tie_margin
                })
                .unwrap_or(best),
        )
    }

    fn reason_for(
        candidate: &Candidate,
        table: &Table,
        chosen: Option<&Candidate>,
    ) -> AutopilotReason {
        if candidate.cell.chance_helps < table.tau {
            reason(
                "chance",
                &[
                    ("chance", json!(candidate.cell.chance_helps)),
                    ("tau", json!(table.tau)),
                ],
            )
        } else if candidate.net <= 0.0 {
            reason(
                "time",
                &[
                    ("model_id", json!(candidate.model.model_id)),
                    ("strength", json!(candidate.plan.strength)),
                ],
            )
        } else if let Some(chosen) = chosen {
            if candidate.plan.fix != chosen.plan.fix {
                reason("one_fix_only", &[("other", json!(chosen.plan.fix))])
            } else if !candidate.model.installed
                && chosen.model.installed
                && better(candidate, chosen).is_gt()
            {
                reason(
                    "not_installed",
                    &[("bytes", json!(candidate.model.size_bytes))],
                )
            } else {
                reason("lower_net", &[("gain", json!(candidate.net))])
            }
        } else {
            reason("not_measured", &[])
        }
    }

    fn explain(
        &self,
        inputs: &Inputs,
        found: &AutopilotFinding,
        fix: Option<&AutopilotFixChange>,
        winner: Option<&Candidate>,
        mut because: Vec<AutopilotReason>,
        quality: &str,
    ) -> AutopilotExplainItem {
        if let Some(chosen) = winner.filter(|chosen| chosen.plan.fix == found.defect) {
            because.extend([
                reason(
                    "helped",
                    &[
                        ("chance", json!(chosen.cell.chance_helps)),
                        ("count", json!(chosen.cell.count)),
                        (
                            "helped_count",
                            json!(
                                (chosen.cell.chance_helps * f64::from(chosen.cell.count)).round()
                                    as u32
                            ),
                        ),
                    ],
                ),
                reason(
                    "net",
                    &[
                        ("gain", json!(chosen.net)),
                        ("table_gain", json!(chosen.cell.gain)),
                    ],
                ),
            ]);
            if chosen.pinned {
                because.push(reason(
                    "pinned",
                    &[("slot", json!(format!("fix/{}/{quality}", chosen.plan.fix)))],
                ));
            }
            if chosen.model.installed {
                because.push(reason("installed", &[]));
            }
        }
        let mut item = explain::fix_item(inputs.settings, found, fix, because);
        for (plan, why) in &self.refused {
            if plan.fix == found.defect && why.code == "too_heavy" {
                explain::reject(&mut item, &plan.model_id, why.clone());
            }
        }
        for candidate in &self.candidates {
            if candidate.plan.fix == found.defect
                && fix.is_none_or(|fix| fix.model_id != candidate.plan.model_id)
            {
                explain::reject(
                    &mut item,
                    &candidate.plan.model_id,
                    Self::reason_for(candidate, inputs.table, winner),
                );
            }
        }
        for (plan, why) in &self.refused {
            if plan.fix == found.defect {
                explain::reject(&mut item, &plan.model_id, why.clone());
            }
        }
        item
    }
}

fn table_options<'a>(
    inputs: &Inputs<'a>,
    fixes: &[&str],
    quality: &str,
    size: u32,
    levels: (&str, &str),
) -> TableOptions<'a> {
    let (noise, jpeg) = levels;
    let settings = inputs.settings;
    let table = inputs.table;
    let media = inputs.selected[0];
    let megapixels = f64::from(media.width) * f64::from(media.height) / 1_000_000.0;
    let strength_runs = STRENGTH_FEATURES
        .iter()
        .all(|feature| has_feature(inputs.features, feature));
    let lambda = if quality == "quick" {
        table.lambda.quick
    } else {
        table.lambda.best
    };
    let mut options = TableOptions {
        candidates: Vec::new(),
        refused: Vec::new(),
    };
    for (index, plan) in table.plans.iter().enumerate() {
        if !fixes.contains(&plan.fix.as_str()) {
            continue;
        }
        let model = inputs.catalog.models.iter().find(|model| {
            !model.is_coming_soon()
                && model.model_id == plan.model_id
                && model.sha256 == plan.sha256
        });
        let pin = pinned_model(inputs.catalog, settings, &plan.fix, quality);
        let refused = |model| {
            model_refusal(model, inputs, false, false).or_else(|| {
                if let Some(pin) = pin.filter(|pin| pin.model_id != plan.model_id) {
                    Some(reason(
                        "pinned",
                        &[
                            ("slot", json!(format!("fix/{}/{quality}", plan.fix))),
                            ("model_id", json!(pin.model_id)),
                        ],
                    ))
                } else if plan.strength < 1.0 && !strength_runs {
                    let feature = STRENGTH_FEATURES
                        .iter()
                        .find(|feature| !has_feature(inputs.features, feature));
                    Some(reason("engine_lacks", &[("feature", json!(feature))]))
                } else {
                    None
                }
            })
        };
        match (model, table.cell(quality, size, &plan.id, noise, jpeg)) {
            (Some(model), cell) => {
                if let Some(why) = refused(model) {
                    options.refused.push((plan, why));
                } else if let Some(cell) = cell {
                    options.candidates.push(Candidate {
                        index,
                        plan,
                        cell,
                        model,
                        net: cell.gain - lambda * plan.cost * megapixels,
                        pinned: pin.is_some(),
                        current: settings
                            .fix_stages
                            .iter()
                            .any(|stage| stage.fix == plan.fix && stage.model_id == plan.model_id),
                    });
                } else {
                    options.refused.push((plan, reason("not_measured", &[])));
                }
            }
            (None, _) => {
                let code = if inputs
                    .catalog
                    .models
                    .iter()
                    .any(|model| model.model_id == plan.model_id && model.is_coming_soon())
                {
                    "coming_soon"
                } else {
                    "not_measured"
                };
                options.refused.push((plan, reason(code, &[])));
            }
        }
    }
    options.candidates.sort_by(|a, b| better(b, a));
    options
}

fn table_fix_change(candidate: &Candidate, strength: f64) -> AutopilotFixChange {
    AutopilotFixChange {
        fix: candidate.plan.fix.clone(),
        model_id: candidate.plan.model_id.clone(),
        strength,
        held_by: candidate.pinned.then(|| "pin".into()),
    }
}

fn decide_full_recipe(
    inputs: &Inputs,
    findings: &[AutopilotFinding],
    quality: &str,
    strict: bool,
    strict_fast: bool,
) -> Decision {
    let settings = inputs.settings;
    let media = inputs.selected[0];
    let is_video = media.kind == "video";
    let rules = rules::bundled();
    let megapixels = f64::from(media.width) * f64::from(media.height) / 1_000_000.0;
    let find = |name: &str| findings.iter().find(|f| f.defect == name);
    let sure_active = |name: &str| {
        find(name).is_some_and(|f| f.sure && matches!(f.level.as_str(), "clear" | "strong"))
    };
    let level_of = |name: &str| find(name).map_or("none", |f| f.level.as_str());
    let strength_runs = STRENGTH_FEATURES
        .iter()
        .all(|feature| has_feature(inputs.features, feature));

    // 1. Target Content (`photo`, `illustration`, `film`, `old_video`).
    let cur_content = if settings.content.is_empty() {
        "photo"
    } else {
        settings.content.as_str()
    };
    let mut target_content = cur_content.to_owned();
    let mut film_grain = false;
    let mut monochrome = false;
    let mut tone = "";
    let mut old_scan = false;
    let mut seen_content = "";
    let mut subkind = "";
    if let Some(cf) = find("content") {
        film_grain = cf
            .evidence
            .get("film_grain")
            .and_then(Value::as_bool)
            .unwrap_or(false);
        monochrome = cf
            .evidence
            .get("monochrome")
            .and_then(Value::as_bool)
            .unwrap_or(false);
        tone = cf
            .evidence
            .get("tone")
            .and_then(Value::as_str)
            .unwrap_or_default();
        subkind = cf
            .evidence
            .get("subkind")
            .and_then(Value::as_str)
            .unwrap_or_default();
        old_scan = subkind == "old_scan";
        seen_content = cf
            .evidence
            .get("kind")
            .and_then(Value::as_str)
            .unwrap_or_default();
        if cf.sure {
            if let Some(kind) = cf.evidence.get("kind").and_then(Value::as_str) {
                if matches!(kind, "photo" | "illustration" | "film" | "old_video") {
                    target_content = if !is_video && kind == "old_video" {
                        "photo".into()
                    } else {
                        kind.to_owned()
                    };
                }
            }
        }
    }
    let screen_recording = [seen_content, subkind].contains(&"screen_recording");
    if target_content == "film" {
        film_grain = true;
    }

    // 2. Target Size (`1` Same, `2` 2x, `4` 4x) & Upscaler.
    let current_scale = size_of(settings, media);
    let mut target_scale = current_scale;
    if settings.target_size.is_none() {
        if let Some(uf) = find("upscale").filter(|f| f.sure) {
            if let Some(rec) = uf
                .evidence
                .get("recommended_scale")
                .and_then(Value::as_u64)
                .map(|v| v as u32)
            {
                if matches!(rec, 1 | 2 | 4) {
                    let side = uf
                        .evidence
                        .get("long_side")
                        .and_then(Value::as_u64)
                        .and_then(|pixels| u32::try_from(pixels).ok())
                        .unwrap_or_else(|| media.width.max(media.height));
                    target_scale = if is_video {
                        rec
                    } else {
                        rules.scale(uf, side, rec)
                    };
                }
            }
        }
    }
    let table_size = match target_scale {
        1 => 1,
        2 => 2,
        _ => 4,
    };
    let keeps_upscaler = !strict && keeps_catalog_upscaler(inputs);
    if keeps_upscaler && settings.selected_model_id == crate::catalog::VOSR_MODEL_ID {
        target_scale = current_scale;
    }
    if keeps_upscaler && target_scale == 1 && current_scale > 1 {
        target_scale = current_scale;
    }
    let (chosen_upscaler, mut upscale_explanation) = if target_scale > 1 && strict {
        let Some(model) = look::strict_upscaler(inputs, strict_fast) else {
            return Decision::nothing("none", reason("no_model", &[]));
        };
        let because = explain::model_reasons(model, inputs, quality, None);
        (
            Some(model),
            explain::item("upscaler", "keep", Some(&model.model_id), because),
        )
    } else if target_scale > 1 && !keeps_upscaler {
        choose_preset_upscaler(inputs, quality, &target_content)
    } else {
        (
            None,
            explain::item(
                "upscaler",
                "keep",
                Some(&settings.selected_model_id),
                vec![reason("kept_setting", &[])],
            ),
        )
    };
    if upscale_explanation.chosen.is_none()
        && target_scale > 1
        && !settings.selected_model_id.is_empty()
    {
        upscale_explanation.action = "keep".into();
        upscale_explanation.chosen = Some(settings.selected_model_id.clone());
        upscale_explanation.because = vec![reason("kept_setting", &[])];
    }
    if target_scale == 1 {
        upscale_explanation = explain::item(
            "upscaler",
            if current_scale > 1 { "remove" } else { "skip" },
            None,
            vec![reason("same_size", &[])],
        );
    }

    let mut explanations = Vec::new();
    let mut fixes: Vec<AutopilotFixChange> = Vec::new();
    let mut notes: Vec<AutopilotReason> = Vec::new();
    let mut added_cost = 0.0;
    let mut download_bytes = 0u64;
    let mut skipped_for_time: Option<String> = None;
    let multi_fix = has_feature(inputs.features, "image_multi_fix");

    let blur_decision =
        find("blur")
            .filter(|_| sure_active("blur"))
            .map_or(rules::BlurDecision::None, |found| {
                let kind = found
                    .evidence
                    .get("kind")
                    .and_then(Value::as_str)
                    .unwrap_or_default();
                rules.blur_decision(&found.level, kind, level_of("noise"))
            });

    for name in ["jpeg", "noise", "blur"] {
        let Some(found) = find(name).filter(|_| sure_active(name)) else {
            continue;
        };
        // The JPEG fix gains nothing on video blocking (GD-4: 0.00 dB on H.264).
        if name == "jpeg" && is_video {
            explanations.push(explain::fix_item(
                settings,
                found,
                None,
                vec![explain::finding(found)],
            ));
            continue;
        }
        if name == "blur" && matches!(blur_decision, rules::BlurDecision::Sharpen(_)) {
            continue;
        }
        if !multi_fix && !fixes.is_empty() {
            explanations.push(explain::fix_item(
                settings,
                found,
                None,
                vec![reason("one_fix_only", &[("other", json!(fixes[0].fix))])],
            ));
            continue;
        }
        let blur_strength = match blur_decision {
            rules::BlurDecision::Deblur(strength) => Some(strength),
            rules::BlurDecision::None | rules::BlurDecision::Sharpen(_) => None,
        };
        if (name == "blur" && (blur_strength.is_none() || !strength_runs))
            || (strict && !strength_runs)
        {
            explanations.push(explain::fix_item(
                settings,
                found,
                None,
                vec![explain::finding(found)],
            ));
            continue;
        }
        if name == "noise" && film_grain && found.level != "strong" {
            notes.push(reason("film_grain_kept", &[]));
            explanations.push(explain::fix_item(
                settings,
                found,
                None,
                vec![reason("film_grain_kept", &[])],
            ));
            continue;
        }
        let (picked, explanation) = if strict {
            let selected = look::strict_fix(inputs, name, quality);
            let picked = selected.map(|(model, pinned)| {
                (
                    AutopilotFixChange {
                        fix: name.into(),
                        model_id: model.model_id.clone(),
                        strength: look::STRICT_FIX_STRENGTH,
                        held_by: pinned.then(|| "pin".into()),
                    },
                    model,
                    model.relative_time * megapixels,
                )
            });
            let because = selected.map_or_else(
                || vec![reason("no_model", &[])],
                |(model, _)| explain::model_reasons(model, inputs, quality, None),
            );
            let item = explain::fix_item(
                settings,
                found,
                picked.as_ref().map(|(fix, _, _)| fix),
                because,
            );
            (picked, item)
        } else if name == "blur" {
            let options = blur_options(inputs, quality);
            let (picked, because) = if let Some((model, pinned)) = options.chosen {
                let strength = blur_strength.expect("guarded blur strength");
                let cost = model.relative_time * megapixels;
                if quality != "best" && cost > 18.0 {
                    skipped_for_time = Some(name.into());
                    (
                        None,
                        vec![reason(
                            "quick_time_gate",
                            &[
                                ("model_id", json!(model.model_id)),
                                ("strength", json!(strength)),
                            ],
                        )],
                    )
                } else {
                    let slot = pinned.then(|| format!("fix/blur/{quality}"));
                    let fix = AutopilotFixChange {
                        fix: name.into(),
                        model_id: model.model_id.clone(),
                        strength,
                        held_by: pinned.then(|| "pin".into()),
                    };
                    (
                        Some((fix, model, cost)),
                        explain::model_reasons(model, inputs, quality, slot.as_deref()),
                    )
                }
            } else {
                (None, vec![reason("no_model", &[])])
            };
            let mut explanation = explain::fix_item(
                settings,
                found,
                picked.as_ref().map(|(fix, _, _)| fix),
                because,
            );
            for (model, why) in options.rejected {
                explain::reject(&mut explanation, &model.model_id, why);
            }
            (picked, explanation)
        } else {
            let options = table_options(
                inputs,
                &[name],
                quality,
                table_size,
                (level_of("noise"), level_of("jpeg")),
            );
            let candidate = options.winner(inputs.table);
            let mut because = Vec::new();
            let picked = candidate.and_then(|candidate| {
                if candidate.cell.chance_helps < inputs.table.tau || candidate.net <= 0.0 {
                    let why = TableOptions::reason_for(candidate, inputs.table, None);
                    if why.code == "time" {
                        skipped_for_time = Some(name.into());
                    }
                    because.push(why);
                    return None;
                }
                let base_strength = if name == "noise" && strength_runs {
                    rules.noise_strength().unwrap_or(candidate.plan.strength)
                } else if name == "jpeg" && strength_runs {
                    rules.jpeg_strength().unwrap_or(candidate.plan.strength)
                } else {
                    candidate.plan.strength
                };
                let preserve_grain = name == "noise" && film_grain;
                let strength = if preserve_grain && strength_runs {
                    base_strength.min(0.4)
                } else {
                    base_strength
                };
                if preserve_grain {
                    notes.push(reason("film_grain_kept", &[]));
                    because.push(reason("film_grain_kept", &[]));
                }
                Some((
                    table_fix_change(candidate, strength),
                    candidate.model,
                    candidate.plan.cost * megapixels,
                ))
            });
            if candidate.is_none() {
                because.push(reason("not_measured", &[]));
            }
            let explanation = options.explain(
                inputs,
                found,
                picked.as_ref().map(|(fix, _, _)| fix),
                candidate,
                because,
                quality,
            );
            (picked, explanation)
        };
        if let Some((fix, model, cost)) = picked {
            let prev_cost = settings
                .fix_stages
                .iter()
                .find(|stage| stage.fix == name)
                .and_then(|stage| {
                    inputs
                        .catalog
                        .models
                        .iter()
                        .find(|model| model.model_id == stage.model_id)
                })
                .map_or(0.0, |model| model.relative_time * megapixels);
            added_cost += cost - prev_cost;
            if !model.installed {
                download_bytes = download_bytes.saturating_add(model.size_bytes);
            }
            fixes.push(fix);
        }
        explanations.push(explanation);
    }

    let step_reg = crate::steps::registry();
    fixes.sort_by_key(|f| step_reg.step(&f.fix).map_or(i64::MAX, |s| s.order));

    // 4. Step stages (`faces`, `lowlight`, `dehalo`, `text`, `deinterlace`, `stabilise`) & `deflicker`.
    let mut steps: Vec<StepStageSelection> = Vec::new();
    let mut video_deflicker: Option<bool> = None;

    if !strict && sure_active("faces") && has_feature(inputs.features, "image_faces") {
        if let Some(face_model) = inputs.catalog.models.iter().find(|m| {
            !m.is_coming_soon()
                && m.purposes.iter().any(|p| p == "face_recovery")
                && !m.terms_acceptance_required
                && m.automated_download_allowed
                && !too_heavy(m, inputs.capabilities, &settings.device_id)
        }) {
            let mut params = serde_json::Map::new();
            params.insert("strength".into(), json!(0.7));
            let already = settings.step_stages.iter().any(|s| s.step == "faces");
            if !already {
                added_cost += face_model.relative_time * 0.25;
                if !face_model.installed {
                    download_bytes = download_bytes.saturating_add(face_model.size_bytes);
                }
                download_bytes =
                    download_bytes.saturating_add(step_detector_download(inputs.catalog, "faces"));
            }
            steps.push(StepStageSelection {
                step: "faces".into(),
                model_id: Some(face_model.model_id.clone()),
                params: Some(params),
                mask_path: None,
            });
        }
    }

    if !strict
        && !is_video
        && sure_active("lowlight")
        && has_feature(inputs.features, "image_lowlight")
        && rules.suggests_lowlight(seen_content, subkind)
    {
        if let Some(ll_model) = inputs.catalog.models.iter().find(|m| {
            !m.is_coming_soon()
                && m.purposes.iter().any(|p| p == "lowlight")
                && !m.terms_acceptance_required
                && m.automated_download_allowed
                && !too_heavy(m, inputs.capabilities, &settings.device_id)
        }) {
            let strength = rules.lowlight_strength(level_of("lowlight"));
            let mut params = serde_json::Map::new();
            params.insert("lowlight_strength".into(), json!(strength));
            if !settings.step_stages.iter().any(|s| s.step == "lowlight") {
                added_cost += ll_model.relative_time * megapixels;
                if !ll_model.installed {
                    download_bytes = download_bytes.saturating_add(ll_model.size_bytes);
                }
            }
            steps.push(StepStageSelection {
                step: "lowlight".into(),
                model_id: Some(ll_model.model_id.clone()),
                params: Some(params),
                mask_path: None,
            });
        }
    }

    if sure_active("halos")
        && rules.suggests_dehalo("halos")
        && has_feature(inputs.features, "image_dehalo")
    {
        let strength = if level_of("halos") == "strong" {
            1.0
        } else {
            0.7
        };
        let params = (strength < 1.0 - SAME_STRENGTH).then(|| {
            let mut m = serde_json::Map::new();
            m.insert("strength".into(), json!(strength));
            m
        });
        steps.push(StepStageSelection {
            step: "dehalo".into(),
            model_id: None,
            params,
            mask_path: None,
        });
    }

    if let rules::BlurDecision::Sharpen(strength) = blur_decision {
        if has_feature(inputs.features, "image_sharpen") {
            let mut params = serde_json::Map::new();
            params.insert("strength".into(), json!(strength));
            steps.push(StepStageSelection {
                step: "sharpen".into(),
                model_id: None,
                params: Some(params),
                mask_path: None,
            });
        }
    }

    let active_upscaler_id = chosen_upscaler
        .map(|model| model.model_id.as_str())
        .unwrap_or(settings.selected_model_id.as_str());
    let upscaler_detail = inputs
        .catalog
        .models
        .iter()
        .find(|model| model.model_id == active_upscaler_id)
        .map(|model| model.detail)
        .or_else(|| {
            crate::catalog::bundles(inputs.catalog)
                .find(|model| model.model_id == active_upscaler_id)
                .map(|model| model.detail)
        })
        .map_or("texture", |detail| match detail {
            crate::types::ModelDetail::Faithful => "faithful",
            crate::types::ModelDetail::Texture => "texture",
            crate::types::ModelDetail::Generative => "generative",
        });
    let text_strength = rules.text_strength(upscaler_detail);

    if !strict
        && !is_video
        && target_scale > 1
        && sure_active("text")
        && has_feature(inputs.features, "image_text")
    {
        if let Some(strength) = text_strength {
            if !settings.step_stages.iter().any(|s| s.step == "text") {
                download_bytes =
                    download_bytes.saturating_add(step_detector_download(inputs.catalog, "text"));
            }
            let mut params = serde_json::Map::new();
            params.insert("text_strength".into(), json!(strength));
            steps.push(StepStageSelection {
                step: "text".into(),
                model_id: None,
                params: Some(params),
                mask_path: None,
            });
        }
    }

    if is_video && sure_active("scan") && has_feature(inputs.features, "video_deinterlace") {
        if let Some(sf) = find("scan").filter(|scan| {
            !screen_recording || scan.evidence.get("scan").and_then(Value::as_str) == Some("film")
        }) {
            let scan_kind = sf
                .evidence
                .get("scan")
                .and_then(Value::as_str)
                .unwrap_or("interlaced");
            let field_order = sf
                .evidence
                .get("field_order")
                .and_then(Value::as_str)
                .unwrap_or("auto");
            let mode =
                if scan_kind == "film" && has_feature(inputs.features, "video_inverse_telecine") {
                    "film"
                } else {
                    "frame"
                };
            let parity = if matches!(field_order, "tff" | "bff") {
                field_order
            } else {
                "auto"
            };
            let mut params = serde_json::Map::new();
            params.insert("mode".into(), json!(mode));
            params.insert("parity".into(), json!(parity));
            steps.push(StepStageSelection {
                step: "deinterlace".into(),
                model_id: None,
                params: Some(params),
                mask_path: None,
            });
        }
    }

    if is_video
        && !screen_recording
        && sure_active("shake")
        && has_feature(inputs.features, "video_stabilise")
    {
        if let Some(smoothing) = find("shake").and_then(|found| rules.stabilise(found, subkind)) {
            steps.push(StepStageSelection {
                step: "stabilise".into(),
                model_id: None,
                params: Some(serde_json::Map::from_iter([(
                    "smoothing".into(),
                    json!(smoothing),
                )])),
                mask_path: None,
            });
        }
    }

    if is_video
        && matches!(
            settings.selected_video_model_id.as_str(),
            "" | "frame_by_frame"
        )
        && has_feature(inputs.features, "video_temporal_denoise")
    {
        if let Some(strength) = rules.temporal_denoise(level_of("noise"), level_of("jpeg")) {
            steps.push(StepStageSelection {
                step: "temporal_denoise".into(),
                model_id: None,
                params: Some(serde_json::Map::from_iter([(
                    "strength".into(),
                    json!(strength),
                )])),
                mask_path: None,
            });
        }
    }

    if is_video && sure_active("flicker") && settings.video_bit_depth == 8 {
        video_deflicker = Some(true);
    }

    let sharpen_from_blur = matches!(blur_decision, rules::BlurDecision::Sharpen(_));
    let registered_steps = [
        ("faces", "faces", "image_faces", true),
        ("lowlight", "lowlight", "image_lowlight", !is_video),
        ("dehalo", "halos", "image_dehalo", true),
        ("sharpen", "blur", "image_sharpen", sharpen_from_blur),
        ("text", "text", "image_text", !is_video && target_scale > 1),
        ("deinterlace", "scan", "video_deinterlace", is_video),
        ("stabilise", "shake", "video_stabilise", is_video),
    ];
    for (step, defect, feature, in_scope) in registered_steps {
        if step == "sharpen" && !sharpen_from_blur {
            continue;
        }
        let Some(found) = find(defect) else { continue };
        let selected = steps.iter().find(|stage| stage.step == step);
        let sharp_faces = step == "faces"
            && found.sure
            && found
                .evidence
                .get("count")
                .and_then(Value::as_u64)
                .is_some_and(|count| count > 0)
            && found.evidence.get("needs_restore") == Some(&Value::Bool(false));
        if !sure_active(defect) && !sharp_faces {
            continue;
        }
        let seen = match step {
            "faces" => explain::evidence(
                "faces_seen",
                found,
                &["count", "min_face_px", "needs_restore"],
            ),
            "lowlight" => explain::evidence("lowlight_seen", found, &["median_luma", "dark_share"]),
            "text" => explain::evidence("text_seen", found, &["line_count", "source"]),
            "deinterlace" => explain::evidence("scan_seen", found, &["scan", "field_order"]),
            "stabilise" => selected
                .and_then(|step| step.params.as_ref())
                .and_then(|params| params.get("smoothing"))
                .map_or_else(
                    || explain::finding(found),
                    |smoothing| reason("shake_seen", &[("smoothing", smoothing.clone())]),
                ),
            _ => explain::finding(found),
        };
        let current = settings.step_stages.iter().find(|stage| stage.step == step);
        let (action, because) = if let Some(selected) = selected {
            let keeps = current.is_some_and(|current| current.model_id == selected.model_id);
            (if keeps { "keep" } else { "set" }, vec![seen])
        } else {
            let why = if sharp_faces {
                explain::evidence("faces_sharp", found, &["count", "min_face_px"])
            } else if !in_scope {
                reason(
                    if step == "text" && !is_video {
                        "same_size"
                    } else {
                        "media_kind"
                    },
                    &[],
                )
            } else if !has_feature(inputs.features, feature) {
                reason("engine_lacks", &[("feature", json!(feature))])
            } else if step == "text" && text_strength.is_none() {
                reason("faithful_upscaler", &[])
            } else {
                reason("no_model", &[])
            };
            (
                if current.is_some() { "keep" } else { "skip" },
                vec![why, seen],
            )
        };
        let chosen = selected
            .or(current)
            .map(|stage| stage.chosen_model().unwrap_or(step));
        let mut entry = explain::item(format!("step:{step}"), action, chosen, because);
        if in_scope && has_feature(inputs.features, feature) && sure_active(defect) {
            let purpose = match step {
                "faces" => Some("face_recovery"),
                "lowlight" => Some("lowlight"),
                _ => None,
            };
            if let Some(purpose) = purpose {
                for model in inputs
                    .catalog
                    .models
                    .iter()
                    .filter(|m| m.purposes.iter().any(|p| p == purpose))
                {
                    if Some(model.model_id.as_str()) == chosen {
                        if model.installed {
                            entry.because.push(reason("installed", &[]));
                        }
                        if let Some(fit) =
                            explain::memory_reason(model, inputs.capabilities, &settings.device_id)
                        {
                            entry.because.push(fit);
                        }
                    } else if let Some(why) = model_refusal(model, inputs, false, false) {
                        explain::reject(&mut entry, &model.model_id, why);
                    }
                }
            }
        }
        explanations.push(entry);
    }
    if let Some(found) = find("flicker").filter(|_| is_video && sure_active("flicker")) {
        let mut because = Vec::new();
        let action = if video_deflicker.is_some() && !settings.deflicker {
            "set"
        } else if settings.deflicker {
            "keep"
        } else {
            because.push(reason(
                "bit_depth",
                &[("bits", json!(settings.video_bit_depth))],
            ));
            "skip"
        };
        because.push(explain::evidence(
            "flicker_seen",
            found,
            &["step_log", "bit_depth"],
        ));
        explanations.push(explain::item(
            "deflicker",
            action,
            video_deflicker.map(|_| "true"),
            because,
        ));
    }

    let colour_offer = !strict && rules.offers_colour(monochrome, tone);
    if colour_offer {
        notes.push(reason("colour_offer", &[]));
    }
    if old_scan {
        notes.push(reason("old_scan", &[]));
    }

    // Account for upscaler cost & download if switching scale or upscaler model.
    let upscaler_changes = chosen_upscaler.is_some_and(|up| {
        target_scale != current_scale || settings.selected_model_id != up.model_id
    });
    if let Some(up) = chosen_upscaler.filter(|_| upscaler_changes) {
        let prev_up_cost = if current_scale > 1 {
            inputs
                .catalog
                .models
                .iter()
                .find(|m| m.model_id == settings.selected_model_id)
                .map_or(0.0, |m| m.relative_time * megapixels)
        } else {
            0.0
        };
        added_cost += up.relative_time * megapixels - prev_up_cost;
        if !up.installed {
            download_bytes = download_bytes.saturating_add(up.size_bytes);
        }
    } else if target_scale == 1 && current_scale > 1 {
        let prev_up_cost = inputs
            .catalog
            .models
            .iter()
            .find(|m| m.model_id == settings.selected_model_id)
            .map_or(0.0, |m| m.relative_time * megapixels);
        added_cost -= prev_up_cost;
    }

    // Check which fields actually differ from the user's current settings.
    let content_differs =
        target_content != cur_content && (target_scale > 1 || target_content != "photo");
    let scale_differs = target_scale != current_scale;
    let upscaler_differs = chosen_upscaler.is_some_and(|up| {
        target_scale > 1
            && (scale_differs || content_differs || settings.selected_model_id != up.model_id)
    });
    if upscaler_differs {
        upscale_explanation.action = "set".into();
    } else if chosen_upscaler.is_some() {
        upscale_explanation.action = "keep".into();
    }
    let content_reason = find("content")
        .filter(|found| {
            found.evidence.get("kind").and_then(Value::as_str) == Some(target_content.as_str())
        })
        .map_or_else(
            || reason("kept_setting", &[]),
            |found| {
                reason(
                    "seen_kind",
                    &[("kind", json!(target_content)), ("sure", json!(found.sure))],
                )
            },
        );
    let size_reason = if settings.target_size.is_some() {
        reason("target_size_set", &[])
    } else if let Some(found) = find("upscale").filter(|found| {
        found.sure
            && found
                .evidence
                .get("recommended_scale")
                .and_then(Value::as_u64)
                == Some(u64::from(target_scale))
    }) {
        explain::evidence(
            "upscale_reason",
            found,
            &["reason", "megapixels", "long_side", "width", "height"],
        )
    } else {
        reason("kept_setting", &[])
    };
    explanations.extend([
        explain::item(
            "content",
            if content_differs { "set" } else { "keep" },
            Some(&target_content),
            vec![content_reason],
        ),
        explain::item(
            "size",
            if scale_differs { "set" } else { "keep" },
            Some(&target_scale.to_string()),
            vec![size_reason],
        ),
        upscale_explanation,
    ]);
    let fixes_match = fixes.iter().all(|want| {
        settings.fix_stages.iter().any(|have| {
            have.fix == want.fix
                && have.model_id == want.model_id
                && (strength_of(have) - want.strength).abs() < SAME_STRENGTH
        })
    });
    let steps_match = steps.iter().all(|want| {
        settings
            .step_stages
            .iter()
            .any(|have| have.step == want.step && have.model_id == want.model_id)
    });
    let deflicker_matches = video_deflicker.is_none_or(|want| settings.deflicker == want);

    let (remove_fixes, remove_steps): (Vec<_>, Vec<_>) = if strict {
        (
            settings
                .fix_stages
                .iter()
                .filter(|stage| {
                    !look::strict_model(inputs.catalog, &stage.model_id)
                        && !fixes.iter().any(|fix| fix.fix == stage.fix)
                })
                .map(|stage| stage.fix.clone())
                .collect(),
            settings
                .step_stages
                .iter()
                .filter(|stage| !look::strict_step(inputs.catalog, stage))
                .map(|stage| stage.step.clone())
                .collect(),
        )
    } else {
        (Vec::new(), Vec::new())
    };

    let all_match = !content_differs
        && !scale_differs
        && !upscaler_differs
        && fixes_match
        && steps_match
        && deflicker_matches
        && remove_fixes.is_empty()
        && remove_steps.is_empty();

    let no_issues_found = fixes.is_empty()
        && steps.is_empty()
        && video_deflicker.is_none()
        && !old_scan
        && !colour_offer
        && remove_fixes.is_empty()
        && remove_steps.is_empty()
        && target_content == "photo";

    if no_issues_found && (all_match || target_scale <= 1) {
        if let Some(skipped) = skipped_for_time {
            let mut r = reason("no_extra_fix", &[("why", json!("time"))]);
            if quality == "quick" {
                r.args.insert("best_would".into(), json!(skipped));
            }
            return Decision {
                state: "nothing_at_quality",
                change: None,
                reason: r,
                notes,
                added_cost: 0.0,
                download_bytes: 0,
                chosen: format!("recipe:{target_content}:{current_scale}:clean"),
                explain: explanations,
            };
        }
        return Decision {
            state: "none",
            change: None,
            reason: reason("no_confident_finding", &[]),
            notes,
            added_cost: 0.0,
            download_bytes: 0,
            chosen: format!("recipe:{target_content}:{current_scale}:clean"),
            explain: explanations,
        };
    }

    let first_fix = fixes.first();
    let change = AutopilotChange {
        fix: first_fix.map(|f| f.fix.clone()).unwrap_or_default(),
        model_id: first_fix.map(|f| f.model_id.clone()).unwrap_or_default(),
        strength: first_fix.map_or(0.0, |f| f.strength),
        held_by: first_fix.and_then(|f| f.held_by.clone()),
        content: content_differs.then(|| target_content.clone()),
        output_scale: scale_differs.then_some(target_scale),
        upscaler_model_id: chosen_upscaler
            .filter(|_| upscaler_differs)
            .map(|m| m.model_id.clone()),
        fixes: fixes.clone(),
        steps: steps.clone(),
        video_deflicker: video_deflicker.filter(|&want| settings.deflicker != want),
        remove_fixes,
        remove_steps,
        look: strict.then_some(SuggestLook::Strict),
    };

    let chosen_sig = format!(
        "recipe:{target_content}:{target_scale}:{}:{}:{}:{}",
        chosen_upscaler.map_or("", |m| m.model_id.as_str()),
        fixes
            .iter()
            .map(|f| format!("{}={}:{:.2}", f.fix, f.model_id, f.strength))
            .collect::<Vec<_>>()
            .join(","),
        if is_video {
            serde_json::to_string(&steps).expect("serializable video steps")
        } else {
            steps
                .iter()
                .map(|s| s.step.as_str())
                .collect::<Vec<_>>()
                .join(",")
        },
        video_deflicker.unwrap_or(false),
    );

    Decision {
        state: if all_match { "matches" } else { "suggest" },
        change: Some(change),
        reason: reason(
            "recipe",
            &[
                ("content", json!(target_content)),
                ("scale", json!(target_scale)),
            ],
        ),
        notes,
        added_cost: if all_match { 0.0 } else { added_cost },
        download_bytes: if all_match { 0 } else { download_bytes },
        chosen: chosen_sig,
        explain: explanations,
    }
}

/// The plan for one Quality. `as_if_pressed` asks what that Quality would suggest once pressed,
/// when the preset's own upscaler would run: it skips the check of the upscaler set now.
fn decide(
    inputs: &Inputs,
    findings: &[AutopilotFinding],
    quality: &str,
    as_if_pressed: bool,
) -> Decision {
    let video_noise = inputs.selected[0].kind == "video"
        && has_feature(inputs.features, "video_temporal_denoise")
        && findings
            .iter()
            .any(|found| found.defect == "noise" && found.level == "strong");
    if has_extended_signals(findings)
        || video_noise
        || inputs.settings.selected_model_id == crate::catalog::VOSR_MODEL_ID
    {
        return decide_full_recipe(inputs, findings, quality, false, false);
    }
    let settings = inputs.settings;
    let table = inputs.table;
    if inputs.selected[0].kind != "image" {
        return Decision::nothing("none", reason("video", &[]));
    }
    if settings.content != table.content {
        return Decision::nothing(
            "none",
            reason("not_photo", &[("content", json!(settings.content))]),
        );
    }
    let level = |defect: &str| {
        findings
            .iter()
            .find(|found| found.defect == defect)
            .map_or("none", |found| found.level.as_str())
    };
    let confident: Vec<&str> = DEFECTS
        .into_iter()
        .filter(|defect| {
            findings.iter().any(|found| {
                found.defect == *defect
                    && found.sure
                    && matches!(found.level.as_str(), "clear" | "strong")
            })
        })
        .collect();
    if confident.is_empty() {
        return Decision::nothing("none", reason("no_confident_finding", &[]));
    }
    let size = size_of(settings, inputs.selected[0]);
    if !table.sizes.contains(&size) {
        return Decision::nothing("none", reason("size", &[("scale", json!(size))]));
    }
    let Some(baseline) = table.baseline(quality, size) else {
        return Decision::nothing("none", reason("size", &[("scale", json!(size))]));
    };
    if size > 1 && !as_if_pressed {
        let upscaler =
            inputs.catalog.models.iter().find(|model| {
                !model.is_coming_soon() && model.model_id == settings.selected_model_id
            });
        if baseline.model_id != settings.selected_model_id
            || upscaler.is_none_or(|model| model.sha256 != baseline.sha256)
        {
            return Decision::nothing(
                "none",
                reason(
                    "upscaler_not_measured",
                    &[("model_id", json!(settings.selected_model_id))],
                ),
            );
        }
    }
    if let Some(step) = settings.step_stages.first() {
        return Decision::nothing("none", reason("other_steps", &[("step", json!(step.step))]));
    }
    let ticked: Vec<&str> = settings
        .fix_stages
        .iter()
        .map(|stage| stage.fix.as_str())
        .collect();
    // One fix at a time: a plan with two was not measured, nor one beside another step.
    let allowed: Vec<&str> = match ticked.as_slice() {
        [] => confident.clone(),
        [fix] if confident.contains(fix) => vec![*fix],
        [fix] => {
            return Decision::nothing("none", reason("other_steps", &[("step", json!(fix))]));
        }
        several => {
            return Decision::nothing("none", reason("two_fixes", &[("fixes", json!(several))]));
        }
    };
    let media = inputs.selected[0];
    let megapixels = f64::from(media.width) * f64::from(media.height) / 1_000_000.0;
    let options = table_options(
        inputs,
        &allowed,
        quality,
        size,
        (level("noise"), level("jpeg")),
    );
    let winner = options.winner(table);
    let failure = winner.map_or("not_measured", |winner| {
        if winner.cell.chance_helps < table.tau {
            "chance"
        } else if winner.net <= 0.0 {
            "time"
        } else {
            ""
        }
    });
    let chosen = winner.filter(|_| failure.is_empty());
    let mut explanations = vec![
        explain::item(
            "content",
            "keep",
            Some(&settings.content),
            vec![reason("kept_setting", &[])],
        ),
        explain::item(
            "size",
            "keep",
            Some(&size.to_string()),
            vec![reason(
                if settings.target_size.is_some() {
                    "target_size_set"
                } else {
                    "kept_setting"
                },
                &[],
            )],
        ),
    ];
    if size > 1 {
        let mut because = vec![reason(
            "measured_baseline",
            &[("quality", json!(quality)), ("scale", json!(size))],
        )];
        if let Some(model) = inputs
            .catalog
            .models
            .iter()
            .find(|model| model.model_id == baseline.model_id)
        {
            because.extend(
                explain::model_reasons(model, inputs, quality, None)
                    .into_iter()
                    .filter(|why| why.code != "quality_rank"),
            );
        }
        explanations.push(explain::item(
            "upscaler",
            "keep",
            Some(&baseline.model_id),
            because,
        ));
    }
    for found in findings
        .iter()
        .filter(|found| confident.contains(&found.defect.as_str()))
    {
        let fix = chosen
            .filter(|chosen| chosen.plan.fix == found.defect)
            .map(|chosen| table_fix_change(chosen, chosen.plan.strength));
        let because = if fix.is_some() {
            Vec::new()
        } else if let Some(other) =
            chosen.or_else(|| winner.filter(|winner| winner.plan.fix != found.defect))
        {
            vec![reason("one_fix_only", &[("other", json!(other.plan.fix))])]
        } else if let Some(winner) = winner {
            vec![TableOptions::reason_for(winner, table, None)]
        } else {
            vec![reason("not_measured", &[])]
        };
        explanations.push(options.explain(inputs, found, fix.as_ref(), winner, because, quality));
    }
    let Some(chosen) = chosen else {
        return Decision::nothing(
            "nothing_at_quality",
            reason("no_extra_fix", &[("why", json!(failure))]),
        )
        .with_explain(explanations);
    };
    let plan = chosen.plan;
    let stage = settings
        .fix_stages
        .iter()
        .find(|stage| stage.fix == plan.fix);
    let matches = stage.is_some_and(|stage| {
        stage.model_id == plan.model_id
            && (strength_of(stage) - plan.strength).abs() < SAME_STRENGTH
    });
    let replaced = stage
        .and_then(|stage| {
            inputs
                .catalog
                .models
                .iter()
                .find(|model| model.model_id == stage.model_id)
        })
        .map_or(0.0, |model| model.relative_time * megapixels);
    let notes = confident
        .iter()
        .filter(|defect| **defect != plan.fix)
        .map(|defect| {
            reason(
                "also_found",
                &[("defect", json!(defect)), ("level", json!(level(defect)))],
            )
        })
        .collect();
    Decision {
        state: if matches { "matches" } else { "suggest" },
        change: Some(AutopilotChange {
            fix: plan.fix.clone(),
            model_id: plan.model_id.clone(),
            strength: plan.strength,
            held_by: chosen.pinned.then(|| "pin".into()),
            ..AutopilotChange::default()
        }),
        reason: reason(
            "found",
            &[
                ("defect", json!(plan.fix)),
                ("level", json!(level(&plan.fix))),
            ],
        ),
        notes,
        added_cost: plan.cost * megapixels - replaced,
        download_bytes: if chosen.model.installed {
            0
        } else {
            chosen.model.size_bytes
        },
        chosen: plan.id.clone(),
        explain: explanations,
    }
}

/// `RuntimeStatus.autopilot` for the selected photo; None while Suggestions are off.
/// `identity` is the selected file as it is on disk now.
#[cfg(test)]
pub(crate) fn plan_for(
    inputs: &Inputs,
    book: &mut AutopilotBook,
    identity: Option<&FileIdentity>,
) -> Option<AutopilotPlan> {
    let mut plan = plan_for_with_model(inputs, book, identity, None, false)?;
    look::with_table(|table| bind_look_revision(&mut plan, table));
    Some(plan)
}

fn plan_for_with_model(
    inputs: &Inputs,
    book: &mut AutopilotBook,
    identity: Option<&FileIdentity>,
    local_model_sha256: Option<&str>,
    strict_fast: bool,
) -> Option<AutopilotPlan> {
    let settings = inputs.settings;
    if !settings.suggestions {
        return None;
    }
    let mut plan = AutopilotPlan {
        quality: settings.quality.clone(),
        data_version: inputs.table.data_version.clone(),
        measured: inputs.table.measured,
        check: "not_offered".into(),
        state: "none".into(),
        applied: book.applied.as_ref().map(Applied::view),
        ..AutopilotPlan::default()
    };
    if let [media] = inputs.selected.as_slice() {
        plan.media_id.clone_from(&media.id);
    }
    let mut cache_key = String::new();
    let decision = 'decided: {
        if let Some(why) = not_offered(inputs) {
            break 'decided Decision::nothing("none", why);
        }
        let media = inputs.selected[0];
        if !has_feature(inputs.features, FEATURE) {
            plan.check = "unavailable".into();
            break 'decided Decision::nothing("none", reason("engine", &[]));
        }
        let model = diagnosis_model(inputs.catalog);
        if let Some(model) = model.filter(|model| !model.installed) {
            plan.check = "model_missing".into();
            plan.download_bytes = model.size_bytes;
            break 'decided Decision::nothing(
                "none",
                reason(
                    "model_missing",
                    &[
                        ("model_id", json!(model.model_id)),
                        ("download_bytes", json!(model.size_bytes)),
                    ],
                ),
            );
        }
        let Some(identity) = identity else {
            plan.check = "failed".into();
            break 'decided Decision::nothing("none", reason("missing_file", &[]));
        };
        if let Some(check) = book
            .checks
            .get(&media.id)
            .filter(|check| check.identity == *identity)
        {
            match &check.state {
                CheckState::Checking => {
                    plan.check = "checking".into();
                    break 'decided Decision::nothing("none", reason("checking", &[]));
                }
                CheckState::Failed {
                    reason: why,
                    message,
                } => {
                    let unsupported = why == "unsupported";
                    plan.check = if unsupported { "unsupported" } else { "failed" }.into();
                    break 'decided Decision::nothing(
                        "none",
                        reason(
                            if unsupported {
                                "cannot_check"
                            } else {
                                "failed"
                            },
                            &[("reason", json!(why)), ("message", json!(message))],
                        ),
                    );
                }
            }
        }
        let model_sha256 = model
            .map(|model| model.sha256.as_str())
            .or(local_model_sha256)
            .unwrap_or_default();
        let Some((key, found)) = book.findings_for(identity, model_sha256) else {
            plan.check = "not_checked".into();
            break 'decided Decision::nothing("none", reason("not_checked", &[]));
        };
        cache_key = format!(
            "{}|{}|{}",
            key.preprocessing, key.model_sha256, key.calibration
        );
        plan.check = "checked".into();
        plan.findings = found.findings;
        plan.regions = found.regions;
        if inputs.busy {
            break 'decided Decision::nothing("none", reason("busy", &[]));
        }
        // A picked stock model has no preset tier of its own. Use Best's fix policy and
        // keep the selected upscaler, including any explicit target size.
        let quality = if keeps_catalog_upscaler(inputs) {
            "best"
        } else {
            &settings.quality
        };
        plan.faithful_available = media.kind == "image"
            && matches!(settings.quality.as_str(), "quick" | "best")
            && look::strict_upscaler(inputs, strict_fast).is_some();
        let strict = media.kind == "image" && settings.suggest_look == SuggestLook::Strict;
        let mut decision = if strict {
            decide_full_recipe(inputs, &plan.findings, quality, true, strict_fast)
        } else {
            decide(inputs, &plan.findings, quality, false)
        };
        if !strict && decision.state == "nothing_at_quality" && settings.quality == "quick" {
            let best = decide(inputs, &plan.findings, "best", true);
            if let Some(change) = best.change.filter(|_| best.state != "nothing_at_quality") {
                decision
                    .reason
                    .args
                    .insert("best_would".into(), json!(change.fix));
            }
        }
        decision
    };
    plan.state = decision.state.into();
    plan.change = decision.change;
    plan.reason = decision.reason;
    plan.notes = decision.notes;
    if !inputs.table.measured {
        plan.notes.push(reason("not_measured", &[]));
    }
    plan.added_cost = decision.added_cost;
    plan.download_bytes = plan.download_bytes.max(decision.download_bytes);
    if plan.check == "checked"
        && !inputs.busy
        && inputs
            .selected
            .first()
            .is_some_and(|media| media.kind == "image")
    {
        let strict = settings.suggest_look == SuggestLook::Strict;
        plan.offers = compute_offers(inputs, &plan.findings, strict);
    }
    let mut explanations = decision.explain;
    explain::places(&mut explanations, plan.regions.len());
    let order = |entry: &AutopilotExplainItem| match entry.element.as_str() {
        "content" => (0, 0),
        "size" => (1, 0),
        "upscaler" => (2, 0),
        "deflicker" => (5, 0),
        element => element.split_once(':').map_or((6, 0), |(kind, step)| {
            let rank = crate::steps::registry()
                .step(step)
                .map_or(i64::MAX, |step| step.order);
            (if kind == "fix" { 3 } else { 4 }, rank)
        }),
    };
    explanations.sort_by_key(order);
    plan.explain = (!explanations.is_empty()).then_some(explanations);
    let photo = identity
        .map(|identity| serde_json::to_string(identity).unwrap_or_default())
        .unwrap_or_default();
    plan.plan_id = hex(format!(
        "{}\n{photo}\n{cache_key}\n{}\n{}\n{}\n{}",
        plan.media_id,
        settings_revision(settings),
        inputs.table.version,
        plan.state,
        decision.chosen,
    )
    .as_bytes())[..32]
        .to_owned();
    Some(plan)
}

fn bind_look_revision(plan: &mut AutopilotPlan, table: &look::LookTable) {
    let entry = json!([plan.plan_id, table.version(), rules::bundled().version()]);
    plan.plan_id = hex(entry.to_string().as_bytes())[..32].to_owned();
}

/// The plan as the snapshot shows it, from the copies the snapshot already took.
pub(crate) fn status_for(
    state: &AppState,
    catalog: &CatalogManifest,
    settings: &UiSettings,
    capabilities: &CapabilityInfo,
    engine: Option<&EngineInfo>,
    media: &[MediaItem],
    busy: bool,
) -> Option<AutopilotPlan> {
    status_with_identity(state, catalog, settings, capabilities, engine, media, busy)
        .map(|(plan, _)| plan)
}

fn status_with_identity(
    state: &AppState,
    catalog: &CatalogManifest,
    settings: &UiSettings,
    capabilities: &CapabilityInfo,
    engine: Option<&EngineInfo>,
    media: &[MediaItem],
    busy: bool,
) -> Option<(AutopilotPlan, Option<FileIdentity>)> {
    if !settings.suggestions {
        return None;
    }
    let selected: Vec<&MediaItem> = media.iter().filter(|item| item.selected).collect();
    let identity = match selected.as_slice() {
        [one] => identity_on_disk(Path::new(&one.path)),
        _ => None,
    };
    let features = engine
        .map(|engine| engine.features.clone())
        .unwrap_or_default();
    let inputs = Inputs {
        table: table(),
        catalog,
        settings,
        capabilities,
        features: &features,
        selected,
        busy,
    };
    let local_sha =
        if diagnosis_model(catalog).is_none() && local_diagnosis_path(state, settings).is_some() {
            Some(LOCAL_DIAGNOSIS_SHA256)
        } else {
            None
        };
    let mut plan = {
        let mut book = lock(&state.autopilot).ok()?;
        if let [photo] = inputs.selected.as_slice() {
            if let Some(applied) = book
                .applied
                .as_ref()
                .and_then(|applied| applied.look_card(settings, &photo.id, identity.as_ref()))
            {
                return Some((applied, identity));
            }
        }
        plan_for_with_model(&inputs, &mut book, identity.as_ref(), local_sha, false)?
    };
    if let [photo] = inputs.selected.as_slice() {
        let strict_large = settings.suggest_look == SuggestLook::Strict
            && photo.kind == "image"
            && plan.explain.iter().flatten().any(|item| {
                item.element == "upscaler" && item.chosen.as_deref() == Some(look::STRICT_LARGE)
            });
        if strict_large && look::strict_upscaler(&inputs, true).is_some() {
            let mut proposed = settings.clone();
            if let Some(change) = &plan.change {
                write_change(&mut proposed, change, &plan.media_id, &plan.plan_id);
            }
            if estimate_for(state, photo, &proposed)
                .as_ref()
                .is_some_and(look::strict_too_slow)
            {
                let mut book = lock(&state.autopilot).ok()?;
                plan = plan_for_with_model(&inputs, &mut book, identity.as_ref(), local_sha, true)?;
            }
        }
    }
    look::with_table(|table| {
        bind_look_revision(&mut plan, table);
        add_estimates_and_alternatives(state, &inputs, table, &mut plan);
    });
    Some((plan, identity))
}

fn estimate_for(
    state: &AppState,
    photo: &MediaItem,
    settings: &UiSettings,
) -> Option<crate::estimate::Estimate> {
    let input =
        crate::commands::preview_batch_input(state, settings, Some(photo), &settings.task).ok()?;
    crate::commands::estimate_start_answer(state, vec![photo.id.clone()], input)
        .ok()
        .flatten()
}

fn add_estimates_and_alternatives(
    state: &AppState,
    inputs: &Inputs,
    table: &look::LookTable,
    plan: &mut AutopilotPlan,
) {
    let settings = inputs.settings;
    if let [photo] = inputs.selected.as_slice() {
        let mut proposed = settings.clone();
        if let Some(change) = &plan.change {
            write_change(&mut proposed, change, &plan.media_id, &plan.plan_id);
        }
        let estimate = |settings: &UiSettings| estimate_for(state, photo, settings);
        let strict = photo.kind == "image" && settings.suggest_look == SuggestLook::Strict;
        let timed = plan.change.is_some()
            || plan.explain.iter().flatten().any(|item| {
                (strict && item.element == "upscaler" && item.chosen.is_some())
                    || item
                        .because
                        .iter()
                        .any(|why| matches!(why.code.as_str(), "time" | "quick_time_gate"))
            });
        let total = timed.then(|| estimate(&proposed)).flatten();
        if plan.state == "suggest" {
            plan.estimate = total
                .clone()
                .and_then(|after| after.added_after(estimate(settings)));
        }
        if strict {
            if let Some(strict) = total.clone().filter(quicker::comparable_time) {
                let comparison = decide(inputs, &plan.findings, &settings.quality, false);
                let mut natural = settings.clone();
                if let Some(change) = &comparison.change {
                    write_change(&mut natural, change, &plan.media_id, "");
                }
                if let Some(model) = comparison
                    .explain
                    .iter()
                    .find(|item| item.element == "upscaler")
                    .and_then(|item| item.chosen.as_ref())
                {
                    natural.selected_model_id.clone_from(model);
                } else if size_of(&natural, photo) > 1 && !keeps_catalog_upscaler(inputs) {
                    if let (Some(model), _) =
                        choose_preset_upscaler(inputs, &settings.quality, &natural.content)
                    {
                        natural.selected_model_id.clone_from(&model.model_id);
                    }
                }
                plan.strict_timing = Some(crate::types::AutopilotStrictTiming {
                    strict,
                    natural: estimate(&natural).filter(quicker::comparable_time),
                });
            }
        } else {
            if let Some(total) = &total {
                let alternative = quicker::offer(inputs, plan, &proposed, total, estimate);
                plan.alternatives.extend(alternative);
            }
            look::offer(table, inputs, plan, &proposed, total.as_ref(), estimate);
        }
        if let Some(explain) = &mut plan.explain {
            explain::add_estimates(explain, settings, &proposed, total.as_ref(), estimate);
        }
    }
}

struct CurrentPlan {
    plan: Option<AutopilotPlan>,
    identity: Option<FileIdentity>,
    revision: String,
}

/// The plan computed afresh from the state, and the settings revision it was computed from.
fn current_plan(state: &AppState) -> AppResult<CurrentPlan> {
    current_plan_for_use(state, false)
}

// Use changes settings for later jobs. Queued job requests already have their own inputs.
fn current_plan_for_use(state: &AppState, allow_busy: bool) -> AppResult<CurrentPlan> {
    let catalog = lock(&state.catalog)?.clone();
    let settings = lock(&state.settings)?.clone();
    let capabilities = lock(&state.capabilities)?.clone();
    let engine = lock(&state.engine)?.clone();
    let (media, queued) = {
        let database = lock(&state.database)?;
        (
            database.list_media()?,
            database.next_queued_job()?.is_some(),
        )
    };
    let busy = queued || {
        let runtime = lock(&state.runtime)?;
        !runtime.active_job_id.is_empty() || !runtime.active_batch_job_ids.is_empty()
    };
    let status = status_with_identity(
        state,
        &catalog,
        &settings,
        &capabilities,
        engine.as_ref(),
        &media,
        busy && !allow_busy,
    );
    let (plan, identity) = status
        .map(|(plan, identity)| (Some(plan), identity))
        .unwrap_or_default();
    Ok(CurrentPlan {
        plan,
        identity,
        revision: application_revision(&settings),
    })
}

fn application_revision(settings: &UiSettings) -> String {
    format!(
        "{}{}",
        settings_revision(settings),
        quicker::execution_revision(settings)
    )
}

struct PlanChoice<'a> {
    change: &'a AutopilotChange,
    sets_preset: Option<&'a str>,
    kind: Option<&'a str>,
    generative: Option<&'a AutopilotGenerative>,
}

fn plan_choice<'a>(
    plan: &'a AutopilotPlan,
    plan_id: &str,
    main_matches: bool,
) -> Option<PlanChoice<'a>> {
    if plan.plan_id == plan_id
        && (plan.state == "suggest" || (main_matches && plan.state == "matches"))
        && !plan
            .applied
            .as_ref()
            .is_some_and(|applied| applied.kind.is_some() && applied.media_id == plan.media_id)
    {
        let change = plan.change.as_ref()?;
        return Some(PlanChoice {
            change,
            sets_preset: None,
            kind: (change.look == Some(SuggestLook::Strict)).then_some("strict"),
            generative: None,
        });
    }
    let alternative = plan
        .alternatives
        .iter()
        .find(|alternative| alternative.plan_id == plan_id)?;
    Some(PlanChoice {
        change: &alternative.change,
        sets_preset: alternative.sets_preset.as_deref(),
        kind: Some(&alternative.kind),
        generative: alternative.generative.as_ref(),
    })
}

fn write_choice(
    settings: &mut UiSettings,
    choice: PlanChoice,
    media_id: &str,
    plan_id: &str,
) -> Applied {
    let mut applied = write_change_with_generative(
        settings,
        choice.change,
        media_id,
        plan_id,
        choice.generative,
    );
    if let Some(quality) = choice.sets_preset {
        applied.quality = Some((
            quality.to_owned(),
            std::mem::replace(&mut settings.quality, quality.to_owned()),
        ));
    }
    applied.kind = choice.kind.map(str::to_owned);
    applied
}

#[cfg(test)]
pub(crate) fn estimate_plan_input(
    state: &AppState,
    plan_id: &str,
) -> AppResult<(String, crate::types::StartBatchInput)> {
    estimate_plan_input_with_offers(state, plan_id, &[])
}

pub(crate) fn estimate_plan_input_with_offers(
    state: &AppState,
    plan_id: &str,
    offers: &[String],
) -> AppResult<(String, crate::types::StartBatchInput)> {
    let CurrentPlan { plan, revision, .. } = current_plan(state)?;
    let changed = || AppError::Validation("The photo or the settings changed.".into());
    let plan = plan.ok_or_else(changed)?;
    let normalized = validate_requested_offers(&plan, offers)?;
    let choice =
        plan_choice_for_offers(&plan, plan_id, true, !normalized.is_empty()).ok_or_else(changed)?;
    let catalog = lock(&state.catalog)?.clone();
    let model_root = state.model_root();
    let merged_change = change_with_offers(choice.change, &catalog, &model_root, &normalized);
    let effective = PlanChoice {
        change: &merged_change,
        sets_preset: choice.sets_preset,
        kind: choice.kind,
        generative: choice.generative,
    };
    let mut settings = lock(&state.settings)?.clone();
    if application_revision(&settings) != revision {
        return Err(changed());
    }
    let photo = lock(&state.database)?
        .get_media(&plan.media_id)?
        .ok_or_else(changed)?;
    write_choice(&mut settings, effective, &plan.media_id, plan_id);
    let input =
        crate::commands::preview_batch_input(state, &settings, Some(&photo), &settings.task)?;
    Ok((plan.media_id, input))
}

fn default_colour_model(catalog: &CatalogManifest) -> Option<&CatalogModel> {
    catalog.models.iter().find(|model| {
        !model.is_coming_soon()
            && model.native_scale == 1
            && model.fixes.iter().any(|fix| fix == "colour")
    })
}

fn default_dereflect_model(model_root: &Path) -> Option<crate::editing::EditModel> {
    let models = crate::editing::step_models_in(model_root).ok()?;
    let candidates: Vec<_> = models
        .into_iter()
        .filter(|model| !model.is_coming_soon() && model.task.as_deref() == Some("dereflect"))
        .collect();
    candidates
        .iter()
        .find(|model| model.installed)
        .or_else(|| candidates.first())
        .cloned()
}

fn compute_offers(
    inputs: &Inputs<'_>,
    findings: &[AutopilotFinding],
    strict: bool,
) -> Vec<AutopilotOffer> {
    if !inputs
        .selected
        .first()
        .is_some_and(|media| media.kind == "image")
    {
        return Vec::new();
    }
    let find = |name: &str| findings.iter().find(|f| f.defect == name);
    let mut offers = Vec::new();

    // 1. Colour (`monochrome`)
    let is_mono = find("monochrome").is_some_and(|f| {
        f.sure
            && (f.level != "none"
                || f.evidence
                    .get("monochrome")
                    .and_then(Value::as_bool)
                    .unwrap_or(false))
    }) || find("content").is_some_and(|f| {
        f.evidence
            .get("monochrome")
            .and_then(Value::as_bool)
            .unwrap_or(false)
    });
    let colour_ticked = inputs
        .settings
        .fix_stages
        .iter()
        .any(|stage| stage.fix == "colour");
    if !strict && is_mono && !colour_ticked && default_colour_model(inputs.catalog).is_some() {
        offers.push(AutopilotOffer {
            step: "colour".into(),
            code: "monochrome".into(),
            args: serde_json::Map::new(),
        });
    }

    // 2. Dust & scratches (`marks_found`)
    let repair_ticked = inputs
        .settings
        .step_stages
        .iter()
        .any(|stage| stage.step == "repair");
    if !repair_ticked && has_feature(inputs.features, "image_repair") {
        if let Some(found) = find("marks_found") {
            let count = found
                .evidence
                .get("count")
                .and_then(Value::as_u64)
                .unwrap_or(0);
            if found.sure
                && matches!(found.level.as_str(), "slight" | "clear" | "strong")
                && count > 0
            {
                let mut args = serde_json::Map::new();
                args.insert("count".into(), json!(count));
                offers.push(AutopilotOffer {
                    step: "repair".into(),
                    code: "marks_found".into(),
                    args,
                });
            }
        }
    }

    // 3. Reflections (`glass`)
    let dereflect_ticked = inputs
        .settings
        .step_stages
        .iter()
        .any(|stage| stage.step == "dereflect");
    let has_dereflect_bundle = crate::editing::bundled_entries().is_ok_and(|entries| {
        entries.iter().any(|entry| {
            !entry.is_coming_soon()
                && entry.kind.as_deref() == Some(crate::editing::STEP_MODEL_KIND)
                && entry.task.as_deref() == Some("dereflect")
        })
    });
    if !dereflect_ticked && has_feature(inputs.features, "image_dereflect") && has_dereflect_bundle
    {
        if let Some(found) = find("glass") {
            let available = found
                .evidence
                .get("available")
                .and_then(Value::as_bool)
                .unwrap_or(true);
            if available && found.sure && matches!(found.level.as_str(), "clear" | "strong") {
                offers.push(AutopilotOffer {
                    step: "dereflect".into(),
                    code: "glass".into(),
                    args: serde_json::Map::new(),
                });
            }
        }
    }

    offers
}

fn validate_requested_offers(plan: &AutopilotPlan, offers: &[String]) -> AppResult<Vec<String>> {
    let mut normalized = Vec::new();
    for step in offers {
        if !plan.offers.iter().any(|offer| offer.step == *step) {
            return Err(AppError::Validation(format!(
                "Suggestion offer '{step}' is not available for this plan."
            )));
        }
        if !normalized.contains(step) {
            normalized.push(step.clone());
        }
    }
    Ok(normalized)
}

fn plan_choice_for_offers<'a>(
    plan: &'a AutopilotPlan,
    plan_id: &str,
    main_matches: bool,
    has_offers: bool,
) -> Option<PlanChoice<'a>> {
    if let Some(choice) = plan_choice(plan, plan_id, main_matches || has_offers) {
        return Some(choice);
    }
    // Clean / matches plans with no `change` can still be used once an offer is added (W-11).
    if has_offers && plan.plan_id == plan_id {
        static EMPTY_CHANGE: LazyLock<AutopilotChange> = LazyLock::new(AutopilotChange::default);
        return Some(PlanChoice {
            change: &EMPTY_CHANGE,
            sets_preset: None,
            kind: None,
            generative: None,
        });
    }
    None
}

fn change_with_offers(
    base: &AutopilotChange,
    catalog: &CatalogManifest,
    model_root: &Path,
    offers: &[String],
) -> AutopilotChange {
    let mut change = base.clone();
    if offers.is_empty() {
        return change;
    }
    // Normalize single-fix legacy field into `fixes` before appending offer fixes.
    if change.fixes.is_empty() && !change.fix.is_empty() {
        change.fixes.push(AutopilotFixChange {
            fix: change.fix.clone(),
            model_id: change.model_id.clone(),
            strength: change.strength,
            held_by: change.held_by.clone(),
        });
    }
    for offer in offers {
        match offer.as_str() {
            "colour" if !change.fixes.iter().any(|f| f.fix == "colour") => {
                if let Some(model) = default_colour_model(catalog) {
                    change.fixes.push(AutopilotFixChange {
                        fix: "colour".into(),
                        model_id: model.model_id.clone(),
                        strength: 1.0,
                        held_by: None,
                    });
                }
            }
            "repair" if !change.steps.iter().any(|s| s.step == "repair") => {
                change.steps.push(StepStageSelection {
                    step: "repair".into(),
                    model_id: None,
                    params: None,
                    mask_path: None,
                });
            }
            "dereflect" if !change.steps.iter().any(|s| s.step == "dereflect") => {
                let model_id = default_dereflect_model(model_root).map(|m| m.model_id);
                change.steps.push(StepStageSelection {
                    step: "dereflect".into(),
                    model_id,
                    params: None,
                    mask_path: None,
                });
            }
            _ => {}
        }
    }
    change
}

// ---------------------------------------------------------------------------------------------
// Use, Undo, and the preview's slot b.

fn effective_fixes(change: &AutopilotChange) -> Vec<AutopilotFixChange> {
    if !change.fixes.is_empty() {
        return change.fixes.clone();
    }
    if !change.fix.is_empty() {
        return vec![AutopilotFixChange {
            fix: change.fix.clone(),
            model_id: change.model_id.clone(),
            strength: change.strength,
            held_by: change.held_by.clone(),
        }];
    }
    Vec::new()
}

fn apply_fix_item(
    stages: &mut Vec<FixStageSelection>,
    item: &AutopilotFixChange,
) -> Option<FixStageSelection> {
    if let Some(stage) = stages.iter_mut().find(|stage| stage.fix == item.fix) {
        let before = stage.clone();
        stage.model_id.clone_from(&item.model_id);
        set_strength(&mut stage.params, item.strength);
        return Some(before);
    }
    let steps = crate::steps::registry();
    let order = |fix: &str| steps.step(fix).map_or(i64::MAX, |step| step.order);
    let rank = order(&item.fix);
    let at = stages
        .iter()
        .position(|stage| order(&stage.fix) > rank)
        .unwrap_or(stages.len());
    let mut stage = FixStageSelection {
        fix: item.fix.clone(),
        model_id: item.model_id.clone(),
        ..FixStageSelection::default()
    };
    set_strength(&mut stage.params, item.strength);
    stages.insert(at, stage);
    None
}

/// Ticks the fix at its place in the default order (`toggleFixStage`), or changes the ticked
/// row's model and strength. Returns the row as it was, if it was ticked.
#[cfg_attr(not(test), allow(dead_code))]
fn apply_fix(
    stages: &mut Vec<FixStageSelection>,
    change: &AutopilotChange,
) -> Option<FixStageSelection> {
    apply_fix_item(
        stages,
        &AutopilotFixChange {
            fix: change.fix.clone(),
            model_id: change.model_id.clone(),
            strength: change.strength,
            held_by: change.held_by.clone(),
        },
    )
}

fn apply_step_item(
    stages: &mut Vec<StepStageSelection>,
    item: &StepStageSelection,
) -> Option<StepStageSelection> {
    if let Some(existing) = stages.iter_mut().find(|s| s.step == item.step) {
        let before = existing.clone();
        if item.model_id.is_some() {
            existing.model_id.clone_from(&item.model_id);
        }
        if existing.params.is_none() && item.params.is_some() {
            existing.params.clone_from(&item.params);
        }
        return Some(before);
    }
    let reg = crate::steps::registry();
    let rank_of = |id: &str| {
        reg.step(id).map_or((usize::MAX, i64::MAX), |s| {
            (reg.phase_index(&s.phase).unwrap_or(usize::MAX), s.order)
        })
    };
    let rank = rank_of(&item.step);
    let at = stages
        .iter()
        .position(|s| rank_of(&s.step) > rank)
        .unwrap_or(stages.len());
    stages.insert(at, item.clone());
    None
}

fn set_strength(params: &mut Option<serde_json::Map<String, Value>>, strength: f64) {
    if strength >= 1.0 - SAME_STRENGTH {
        if let Some(map) = params.as_mut() {
            map.remove(FIX_STRENGTH_PARAM);
            if map.is_empty() {
                *params = None;
            }
        }
    } else {
        params
            .get_or_insert_with(serde_json::Map::new)
            .insert(FIX_STRENGTH_PARAM.into(), json!(strength));
    }
}

fn last_fix_model(stages: &[FixStageSelection]) -> String {
    stages
        .last()
        .map(|stage| stage.model_id.clone())
        .unwrap_or_default()
}

fn write_change(
    settings: &mut UiSettings,
    change: &AutopilotChange,
    media_id: &str,
    plan_id: &str,
) -> Applied {
    write_change_with_generative(settings, change, media_id, plan_id, None)
}

fn write_change_with_generative(
    settings: &mut UiSettings,
    change: &AutopilotChange,
    media_id: &str,
    plan_id: &str,
    generative: Option<&AutopilotGenerative>,
) -> Applied {
    let mut removed_fixes = Vec::new();
    for index in (0..settings.fix_stages.len()).rev() {
        if change
            .remove_fixes
            .contains(&settings.fix_stages[index].fix)
        {
            let stage = settings.fix_stages.remove(index);
            let listed = settings.fixes.iter().position(|fix| *fix == stage.fix);
            if let Some(listed) = listed {
                settings.fixes.remove(listed);
            }
            removed_fixes.push((index, stage, listed));
        }
    }
    let mut removed_steps = Vec::new();
    for index in (0..settings.step_stages.len()).rev() {
        if change
            .remove_steps
            .contains(&settings.step_stages[index].step)
        {
            removed_steps.push((index, settings.step_stages.remove(index)));
        }
    }

    let mut applied_fixes = Vec::new();
    for item in effective_fixes(change) {
        let before = apply_fix_item(&mut settings.fix_stages, &item);
        let listed = !settings.fixes.contains(&item.fix);
        if listed {
            settings.fixes.push(item.fix.clone());
        }
        applied_fixes.push(AppliedFix {
            fix: item.fix,
            model_id: item.model_id,
            strength: item.strength,
            ticked: before.is_none(),
            listed,
            previous_model: before
                .as_ref()
                .map(|stage| stage.model_id.clone())
                .unwrap_or_default(),
            previous_strength: before.as_ref().map_or(1.0, strength_of),
        });
    }

    let mut applied_steps = Vec::new();
    for step_item in &change.steps {
        let before = apply_step_item(&mut settings.step_stages, step_item);
        let written = settings
            .step_stages
            .iter()
            .find(|s| s.step == step_item.step)
            .cloned()
            .unwrap_or_else(|| step_item.clone());
        applied_steps.push(AppliedStep {
            step: step_item.step.clone(),
            written,
            previous: before,
        });
    }

    let content = change.content.as_ref().and_then(|target| {
        (settings.content != *target).then(|| {
            let prev = std::mem::replace(&mut settings.content, target.clone());
            (target.clone(), prev)
        })
    });

    let mut task_change = None;
    let mut video_task_change = None;
    let mut target_size_before = None;
    let output_scale = change.output_scale.map(|scale| {
        let prev_scale = std::mem::replace(&mut settings.output_scale, scale);
        if settings.task == "video" {
            let new_vtask = if scale == 1 { "denoise" } else { "upscale" }.to_owned();
            if settings.video_task != new_vtask {
                let prev_vt = std::mem::replace(&mut settings.video_task, new_vtask.clone());
                video_task_change = Some((new_vtask, prev_vt));
            }
        } else {
            target_size_before = settings.target_size.take();
            let new_task = if scale == 1 && generative.is_none() {
                "denoise"
            } else {
                "upscale"
            }
            .to_owned();
            if settings.task != new_task {
                let prev_t = std::mem::replace(&mut settings.task, new_task.clone());
                task_change = Some((new_task, prev_t));
            }
        }
        (scale, prev_scale)
    });

    let at_same = settings.task == "denoise"
        || (settings.task == "video" && settings.video_task == "denoise");
    let primary = if at_same {
        let written = last_fix_model(&settings.fix_stages);
        (settings.selected_model_id != written || !applied_fixes.is_empty()).then(|| {
            let previous = std::mem::replace(&mut settings.selected_model_id, written.clone());
            (written, previous)
        })
    } else if let Some(up_id) = &change.upscaler_model_id {
        (settings.selected_model_id != *up_id).then(|| {
            let previous = std::mem::replace(&mut settings.selected_model_id, up_id.clone());
            (up_id.clone(), previous)
        })
    } else {
        None
    };

    let deflicker = change.video_deflicker.and_then(|want| {
        (settings.deflicker != want).then(|| {
            let prev = std::mem::replace(&mut settings.deflicker, want);
            (want, prev)
        })
    });
    let creativity = generative.map(|model| {
        let previous = settings.primary_params.clone();
        set_creativity(&mut settings.primary_params, model.creativity.level());
        (model.creativity.level(), previous)
    });

    Applied {
        media_id: media_id.to_owned(),
        plan_id: plan_id.to_owned(),
        kind: None,
        quality: None,
        fixes: applied_fixes,
        steps: applied_steps,
        content,
        output_scale,
        task: task_change,
        video_task: video_task_change,
        target_size_before,
        primary,
        creativity,
        deflicker,
        removed_fixes,
        removed_steps,
        look_card: None,
    }
}

fn set_creativity(params: &mut Option<serde_json::Map<String, Value>>, value: u32) {
    params
        .get_or_insert_with(serde_json::Map::new)
        .insert(crate::commands::CREATIVITY_PARAM.into(), json!(value));
}

/// Puts back the fields that still hold what `Use` wrote; a row the user changed since keeps
/// its tick.
fn revert(settings: &mut UiSettings, applied: &Applied) {
    for item in applied.fixes.iter().rev() {
        if let Some(index) = settings
            .fix_stages
            .iter()
            .position(|stage| stage.fix == item.fix)
        {
            let stage = &mut settings.fix_stages[index];
            let model_holds = stage.model_id == item.model_id;
            let strength_holds = (strength_of(stage) - item.strength).abs() < SAME_STRENGTH;
            if item.ticked {
                if model_holds && strength_holds {
                    settings.fix_stages.remove(index);
                    if item.listed {
                        settings.fixes.retain(|fix| *fix != item.fix);
                    }
                }
            } else {
                if model_holds {
                    stage.model_id.clone_from(&item.previous_model);
                }
                if strength_holds {
                    set_strength(&mut stage.params, item.previous_strength);
                }
            }
        }
    }

    for item in applied.steps.iter().rev() {
        if let Some(index) = settings
            .step_stages
            .iter()
            .position(|s| s.step == item.step)
        {
            let current = &settings.step_stages[index];
            if current.model_id == item.written.model_id && current.params == item.written.params {
                match &item.previous {
                    Some(prev) => settings.step_stages[index] = prev.clone(),
                    None => {
                        settings.step_stages.remove(index);
                    }
                }
            }
        }
    }

    for (index, stage, listed) in applied.removed_fixes.iter().rev() {
        if !settings.fix_stages.iter().any(|have| have.fix == stage.fix) {
            settings
                .fix_stages
                .insert((*index).min(settings.fix_stages.len()), stage.clone());
            if let Some(listed) = listed.filter(|_| !settings.fixes.contains(&stage.fix)) {
                settings
                    .fixes
                    .insert(listed.min(settings.fixes.len()), stage.fix.clone());
            }
        }
    }
    for (index, stage) in applied.removed_steps.iter().rev() {
        if !settings
            .step_stages
            .iter()
            .any(|have| have.step == stage.step)
        {
            settings
                .step_stages
                .insert((*index).min(settings.step_stages.len()), stage.clone());
        }
    }

    if let Some((written, previous)) = &applied.content {
        if settings.content == *written {
            settings.content.clone_from(previous);
        }
    }
    if let Some((written, previous)) = &applied.output_scale {
        if settings.output_scale == *written {
            settings.output_scale = *previous;
            if settings.target_size.is_none() {
                settings.target_size.clone_from(&applied.target_size_before);
            }
        }
    }
    if let Some((written, previous)) = &applied.task {
        if settings.task == *written {
            settings.task.clone_from(previous);
        }
    }
    if let Some((written, previous)) = &applied.video_task {
        if settings.video_task == *written {
            settings.video_task.clone_from(previous);
        }
    }
    if let Some((written, previous)) = &applied.primary {
        if settings.selected_model_id == *written {
            settings.selected_model_id.clone_from(previous);
        }
    }
    if let Some((written, previous)) = &applied.creativity {
        let key = crate::commands::CREATIVITY_PARAM;
        if let Some(params) = &mut settings.primary_params {
            if params.get(key).and_then(Value::as_u64) == Some(u64::from(*written)) {
                match previous.as_ref().and_then(|old| old.get(key)) {
                    Some(value) => {
                        params.insert(key.into(), value.clone());
                    }
                    None => {
                        params.remove(key);
                        if params.is_empty() && previous.is_none() {
                            settings.primary_params = None;
                        }
                    }
                }
            }
        }
    }
    if let Some((written, previous)) = &applied.deflicker {
        if settings.deflicker == *written {
            settings.deflicker = *previous;
        }
    }
    if let Some((written, previous)) = &applied.quality {
        if settings.quality == *written {
            settings.quality.clone_from(previous);
        }
    }
}

#[tauri::command]
pub async fn use_suggestion(
    state: State<'_, Arc<AppState>>,
    app: AppHandle,
    plan_id: String,
    offers: Option<Vec<String>>,
) -> AppResult<()> {
    let state = Arc::clone(&state);
    tauri::async_runtime::spawn_blocking(move || {
        let offer_list = offers.unwrap_or_default();
        let outcome = use_checked_with_offers(&state, &plan_id, &offer_list);
        emit_state_changed(&app);
        outcome
    })
    .await
    .map_err(|error| AppError::Config(format!("Could not use the suggestion: {error}")))?
}

/// Computes time and download cost for a suggestion plan including selected offers (C8).
#[tauri::command]
pub async fn suggestion_cost(
    state: State<'_, Arc<AppState>>,
    plan_id: String,
    offers: Option<Vec<String>>,
) -> AppResult<AutopilotPlanCost> {
    let state = Arc::clone(&state);
    tauri::async_runtime::spawn_blocking(move || {
        suggestion_cost_checked(&state, &plan_id, offers.as_deref().unwrap_or(&[]))
    })
    .await
    .map_err(|error| AppError::Config(format!("Could not estimate the suggestion cost: {error}")))?
}

pub(crate) fn suggestion_cost_checked(
    state: &AppState,
    plan_id: &str,
    offers: &[String],
) -> AppResult<AutopilotPlanCost> {
    let CurrentPlan { plan, revision, .. } = current_plan(state)?;
    let changed = || AppError::Validation(CHANGED.into());
    let plan = plan.ok_or_else(changed)?;
    let normalized = validate_requested_offers(&plan, offers)?;
    let choice =
        plan_choice_for_offers(&plan, plan_id, true, !normalized.is_empty()).ok_or_else(changed)?;
    let catalog = lock(&state.catalog)?.clone();
    let settings = lock(&state.settings)?.clone();
    if application_revision(&settings) != revision {
        return Err(changed());
    }
    let photo = lock(&state.database)?
        .get_media(&plan.media_id)?
        .ok_or_else(changed)?;
    let megapixels = (f64::from(photo.width) * f64::from(photo.height)) / 1_000_000.0;
    let model_root = state.model_root();

    let mut added_cost = if plan.plan_id == plan_id {
        plan.added_cost
    } else {
        0.0
    };
    let mut download_bytes = if plan.plan_id == plan_id {
        plan.download_bytes
    } else {
        plan.alternatives
            .iter()
            .find(|a| a.plan_id == plan_id)
            .map_or(0, |a| a.download_bytes)
    };
    for offer in &normalized {
        match offer.as_str() {
            "colour" => {
                if let Some(model) = default_colour_model(&catalog) {
                    added_cost += model.relative_time * megapixels;
                    if !model.installed {
                        download_bytes = download_bytes.saturating_add(model.size_bytes);
                    }
                }
            }
            "repair" => {
                if let Some(migan) = catalog
                    .models
                    .iter()
                    .find(|m| m.model_id == crate::commands::INPAINT_MODEL_ID)
                {
                    added_cost += migan.relative_time * megapixels;
                    if !migan.installed {
                        download_bytes = download_bytes.saturating_add(migan.size_bytes);
                    }
                }
            }
            "dereflect" => {
                if let Some(bundle) = default_dereflect_model(&model_root) {
                    if !bundle.installed {
                        download_bytes = download_bytes.saturating_add(bundle.total_size_bytes);
                    }
                }
            }
            _ => {}
        }
    }

    let merged_change = change_with_offers(choice.change, &catalog, &model_root, &normalized);
    let mut proposed = settings.clone();
    write_choice(
        &mut proposed,
        PlanChoice {
            change: &merged_change,
            sets_preset: choice.sets_preset,
            kind: choice.kind,
            generative: choice.generative,
        },
        &plan.media_id,
        plan_id,
    );
    let estimate = estimate_for(state, &photo, &proposed);
    Ok(AutopilotPlanCost {
        added_cost,
        download_bytes,
        estimate,
    })
}

#[tauri::command]
pub async fn undo_suggestion(state: State<'_, Arc<AppState>>, app: AppHandle) -> AppResult<()> {
    let state = Arc::clone(&state);
    tauri::async_runtime::spawn_blocking(move || {
        let outcome = undo_checked(&state);
        emit_state_changed(&app);
        outcome
    })
    .await
    .map_err(|error| AppError::Config(format!("Could not undo the suggestion: {error}")))?
}

/// Writes the plan the window showed, or refuses with 4.3's sentence when it is not the plan
/// the host computes now.
#[cfg(test)]
pub(crate) fn use_checked(state: &AppState, plan_id: &str) -> AppResult<()> {
    use_checked_with_offers(state, plan_id, &[])
}

pub(crate) fn use_checked_with_offers(
    state: &AppState,
    plan_id: &str,
    offers: &[String],
) -> AppResult<()> {
    crate::updates::ensure_not_installing(state)?;
    let (media_id, run_find_marks) = {
        let _scheduler = lock(&state.scheduler)?;
        let _io = lock(&state.settings_io)?;
        let CurrentPlan {
            plan,
            identity,
            revision,
        } = current_plan_for_use(state, true)?;
        let changed = || AppError::Validation(CHANGED.into());
        let plan = plan.ok_or_else(changed)?;
        let normalized = validate_requested_offers(&plan, offers)?;
        let choice = plan_choice_for_offers(&plan, plan_id, false, !normalized.is_empty())
            .ok_or_else(changed)?;
        let original = if choice.generative.is_some() {
            Some(identity.ok_or_else(changed)?)
        } else {
            None
        };
        let catalog = lock(&state.catalog)?.clone();
        let model_root = state.model_root();
        let merged_change = change_with_offers(choice.change, &catalog, &model_root, &normalized);
        let effective = PlanChoice {
            change: &merged_change,
            sets_preset: choice.sets_preset,
            kind: choice.kind,
            generative: choice.generative,
        };
        let (previous, mut applied) = {
            let mut settings = lock(&state.settings)?;
            // Another window save may have landed since the plan was computed.
            if application_revision(&settings) != revision {
                return Err(changed());
            }
            let previous = settings.clone();
            let applied = write_choice(&mut settings, effective, &plan.media_id, plan_id);
            (previous, applied)
        };
        if let Err(error) = state.write_settings() {
            *lock(&state.settings)? = previous;
            return Err(error);
        }
        let media_id = plan.media_id.clone();
        if let Some(identity) = original {
            let mut original = plan;
            original.alternatives.clear();
            original.look_available = false;
            original.more_detail_too_slow = None;
            applied.look_card = Some((identity, Box::new(original)));
        }
        lock(&state.autopilot)?.applied = Some(applied);
        let needs_marks = normalized.iter().any(|o| o == "repair")
            && lock(&state.database)?
                .get_media(&media_id)?
                .is_some_and(|item| item.repair_found == 0)
            && lock(&state.worker.sender)?.is_some()
            && has_feature(&engine_features(state)?, crate::found_marks::FEATURE);
        (media_id, needs_marks)
    };
    if run_find_marks {
        let _ = crate::found_marks::find_marks_checked(state, &media_id, None);
    }
    Ok(())
}

pub(crate) fn undo_checked(state: &AppState) -> AppResult<()> {
    crate::updates::ensure_not_installing(state)?;
    // Also while a job runs (EQ H-5): queued requests do not read the settings again.
    let _scheduler = lock(&state.scheduler)?;
    let _io = lock(&state.settings_io)?;
    let Some(applied) = lock(&state.autopilot)?.applied.clone() else {
        return Ok(());
    };
    let previous = {
        let mut settings = lock(&state.settings)?;
        let previous = settings.clone();
        revert(&mut settings, &applied);
        previous
    };
    if let Err(error) = state.write_settings() {
        *lock(&state.settings)? = previous;
        return Err(error);
    }
    let mut book = lock(&state.autopilot)?;
    if book.applied.as_ref() == Some(&applied) {
        book.applied = None;
    }
    Ok(())
}

/// Slot b's plan for `Preview` (`PatchAsk.alternative`): slot a's input with the suggestion's
/// fields, once the host has recomputed the plan and found it is the one named.
#[cfg(test)]
pub(crate) fn apply_alternative(
    state: &AppState,
    slot: &str,
    media_id: &str,
    plan_id: &str,
    input: &mut StartBatchInput,
) -> AppResult<()> {
    apply_alternative_with_offers(state, slot, media_id, plan_id, &[], input)
}

pub(crate) fn apply_alternative_with_offers(
    state: &AppState,
    slot: &str,
    media_id: &str,
    plan_id: &str,
    offers: &[String],
    input: &mut StartBatchInput,
) -> AppResult<()> {
    if slot != "b" {
        return Err(AppError::Validation(PREVIEW_SLOT.into()));
    }
    let CurrentPlan { plan, revision, .. } = current_plan(state)?;
    let changed = || AppError::Validation(CHANGED.into());
    let plan = plan
        .filter(|plan| plan.media_id == media_id)
        .ok_or_else(changed)?;
    let normalized = validate_requested_offers(&plan, offers)?;
    let choice =
        plan_choice_for_offers(&plan, plan_id, true, !normalized.is_empty()).ok_or_else(changed)?;
    if application_revision(&*lock(&state.settings)?) != revision {
        return Err(changed());
    }
    let catalog = lock(&state.catalog)?.clone();
    let model_root = state.model_root();
    let merged = change_with_offers(choice.change, &catalog, &model_root, &normalized);
    let change = &merged;
    input
        .fix_stages
        .retain(|stage| !change.remove_fixes.contains(&stage.fix));
    input
        .step_stages
        .retain(|stage| !change.remove_steps.contains(&stage.step));
    for item in effective_fixes(change) {
        apply_fix_item(&mut input.fix_stages, &item);
    }
    for step_item in &change.steps {
        apply_step_item(&mut input.step_stages, step_item);
    }
    if let Some(scale) = change.output_scale {
        input.output_scale = scale;
        if input.task == "video" {
            input.video_task = if scale == 1 { "denoise" } else { "upscale" }.into();
        } else {
            input.target_size = None;
            input.task = if scale == 1 && choice.generative.is_none() {
                "denoise"
            } else {
                "upscale"
            }
            .into();
        }
    }
    let at_same =
        input.task == "denoise" || (input.task == "video" && input.video_task == "denoise");
    if at_same {
        input.model_id = last_fix_model(&input.fix_stages);
    } else if let Some(up_id) = &change.upscaler_model_id {
        input.model_id.clone_from(up_id);
    }
    if let Some(generative) = choice.generative {
        set_creativity(&mut input.primary_params, generative.creativity.level());
    }
    Ok(())
}

#[cfg(test)]
mod tests;
