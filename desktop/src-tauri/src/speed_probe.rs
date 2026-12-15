//! C35. A speed probe holds the worker's job slot while the processing queue is idle.
use std::{
    collections::HashSet,
    path::Path,
    sync::{atomic::Ordering, Arc},
};

use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use tauri::{AppHandle, State};
use uuid::Uuid;

use crate::{
    error::{AppError, AppResult},
    estimate::{self, Work},
    speeds::{self, MeasuredSource, ModelSpeedMeasurement},
    state::{emit_state_changed, lock, AppState},
    types::{CatalogManifest, StartBatchInput},
    worker,
};

const FEATURE: &str = "speed_probe_v1";
const MAX_ITEMS: usize = 32;

#[derive(Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case")]
pub enum Scope {
    Start {
        media_ids: Vec<String>,
        input: Box<StartBatchInput>,
    },
    Edit {
        input: Box<crate::editing::StartEditInput>,
    },
    Plan {
        plan_id: String,
        #[serde(default)]
        offers: Vec<String>,
    },
    Trials {
        media_id: String,
        model_ids: Vec<String>,
        base: Box<StartBatchInput>,
    },
    Model {
        model_id: String,
        device: String,
    },
}

#[derive(Clone, Copy, Debug, Deserialize, PartialEq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum Block {
    QueueBusy,
    EngineNotReady,
    Downloading,
    Updating,
    BenchmarkRunning,
}

#[derive(Debug, Serialize)]
#[serde(untagged)]
pub enum ProbeError {
    Blocked { code: Block },
    Other(String),
}

impl From<AppError> for ProbeError {
    fn from(err: AppError) -> Self {
        Self::Other(err.to_string())
    }
}

#[derive(Clone, Copy, Debug, Deserialize, PartialEq, Serialize)]
#[serde(rename_all = "snake_case")]
enum RunState {
    Running,
    Done,
    Stopped,
    Failed,
}

#[derive(Clone, Copy, Debug, Deserialize, PartialEq, Serialize)]
#[serde(rename_all = "snake_case")]
enum ItemState {
    Waiting,
    Running,
    Measured,
    Missing,
    Rejected,
    Stopped,
    Failed,
}

#[derive(Clone, Copy, Debug, Deserialize, Serialize)]
#[serde(rename_all = "snake_case")]
enum ItemCode {
    Route,
    Memory,
    Engine,
}

#[derive(Clone, Debug, Deserialize, Serialize)]
struct ProbeItem {
    model_id: String,
    state: ItemState,
    #[serde(skip_serializing_if = "Option::is_none")]
    code: Option<ItemCode>,
}

#[derive(Clone, Debug, Deserialize, Serialize)]
pub struct ProbeProgress {
    state: RunState,
    scope_key: String,
    done: usize,
    total: usize,
    fraction: f64,
    current_model_id: String,
    items: Vec<ProbeItem>,
    #[serde(skip)]
    sent: Vec<(usize, Work)>,
}

impl ProbeProgress {
    fn advance(&mut self) {
        self.fraction = if self.total == 0 {
            1.0
        } else {
            self.done as f64 / self.total as f64
        };
        self.current_model_id.clear();
        if let Some((index, _)) = self.sent.get(self.done) {
            self.items[*index].state = ItemState::Running;
            self.current_model_id
                .clone_from(&self.items[*index].model_id);
        }
    }

    fn stop(&mut self, status: RunState) {
        self.state = status;
        self.current_model_id.clear();
        for item in &mut self.items {
            match (status, item.state) {
                (RunState::Failed, ItemState::Running | ItemState::Waiting) => {
                    item.state = ItemState::Failed;
                    item.code = Some(ItemCode::Engine);
                }
                (RunState::Stopped, ItemState::Running) => item.state = ItemState::Stopped,
                _ => {}
            }
        }
    }

    pub fn active_device(&self) -> Option<String> {
        (self.state == RunState::Running)
            .then(|| {
                self.sent
                    .get(self.done)
                    .map(|(_, work)| work.device.clone())
            })
            .flatten()
    }
}

pub(crate) fn blocked(state: &AppState) -> AppResult<Option<Block>> {
    if state.updates.installing.load(Ordering::SeqCst) || state.moving_models.load(Ordering::SeqCst)
    {
        return Ok(Some(Block::Updating));
    }
    let (busy, benchmark, ready) = {
        let runtime = lock(&state.runtime)?;
        (
            !runtime.active_job_id.is_empty() || !runtime.active_batch_job_ids.is_empty(),
            runtime.benchmark.is_some() || runtime.active_job_id.starts_with("benchmark-"),
            runtime.worker == "ready",
        )
    };
    if benchmark {
        return Ok(Some(Block::BenchmarkRunning));
    }
    if busy || lock(&state.database)?.has_inflight_jobs()? {
        return Ok(Some(Block::QueueBusy));
    }
    if !lock(&state.downloads)?.is_empty() || state.engines.busy.load(Ordering::SeqCst) {
        return Ok(Some(Block::Downloading));
    }
    let supported = lock(&state.engine)?
        .as_ref()
        .is_some_and(|e| e.features.iter().any(|f| f == FEATURE));
    if !ready || !supported {
        return Ok(Some(Block::EngineNotReady));
    }
    Ok(None)
}

/// `speed_probe_v1` measures photo units (`tile1024`, `out_mp`, `run`) only. Video/interpolation
/// (`frame`) and image editing (`edit`) scopes are intentionally excluded until engine probe
/// support exists (080-list.md:275).
pub(crate) fn is_probeable_unit(unit: &str) -> bool {
    matches!(unit, "tile1024" | "out_mp" | "run")
}

/// The engine validates these paths against its local model store again. The host never
/// enqueues a download as part of preparing or running the probe.
pub(crate) fn request_item(catalog: &CatalogManifest, work: &Work) -> Option<Value> {
    if !is_probeable_unit(work.unit) {
        return None;
    }
    let (kind, path_key, path) = match work.unit {
        "tile1024" => {
            let model = crate::catalog::photo_model(catalog, &work.model_id)
                .filter(|model| model.engine_kind == "kandinsky_sr")?;
            let path = model
                .installed_path
                .as_deref()
                .filter(|path| Path::new(path).is_dir())?;
            if !model.installed || model.is_coming_soon() {
                return None;
            }
            ("kandinsky", "bundle", path)
        }
        "out_mp" | "run" => {
            let model = catalog
                .models
                .iter()
                .find(|m| m.model_id == work.model_id)?;
            let path = model
                .installed_path
                .as_deref()
                .filter(|path| Path::new(path).is_file())?;
            if !model.installed || model.is_coming_soon() {
                return None;
            }
            (
                if work.unit == "run" { "fixed" } else { "tiled" },
                "path",
                path,
            )
        }
        _ => return None,
    };
    if !matches!(work.precision.as_str(), "auto" | "fp32" | "fp16" | "bf16")
        || (kind == "kandinsky" && !matches!(work.factor, 1 | 2 | 4))
        || (kind == "tiled" && (!(64..=1024).contains(&work.tile) || work.halo > 128))
    {
        return None;
    }
    let device = if work.device == "neural-engine" {
        "mps"
    } else {
        &work.device
    };
    let mut item = json!({"model_id":work.model_id, "kind":kind, "device":device,
        "precision":work.precision, "neural_engine":work.neural_engine });
    item[path_key] = json!(path);
    if kind == "tiled" {
        item["tile"] = json!(work.tile);
        item["halo"] = json!(work.halo);
    }
    if kind == "kandinsky" {
        item["factor"] = json!(work.factor);
    }
    Some(item)
}

pub(crate) fn unique_work(works: Vec<Work>) -> Vec<Work> {
    let mut seen = HashSet::new();
    works
        .into_iter()
        .filter(|work| {
            !work.model_id.is_empty()
                && seen.insert((
                    work.model_id.clone(),
                    work.device.clone(),
                    work.precision.clone(),
                    work.tile,
                    work.halo,
                    work.neural_engine,
                    if work.unit == "tile1024" {
                        work.factor
                    } else {
                        1
                    },
                ))
        })
        .collect()
}

fn scope_work(state: &AppState, catalog: &CatalogManifest, scope: &Scope) -> AppResult<Vec<Work>> {
    let items = match scope {
        Scope::Start { media_ids, input } => crate::commands::start_estimate_items(
            state,
            media_ids.clone(),
            (**input).clone(),
            true,
        )?,
        Scope::Plan { plan_id, offers } => {
            let (media_id, input) =
                crate::autopilot::estimate_plan_input_with_offers(state, plan_id, offers)?;
            crate::commands::start_estimate_items(state, vec![media_id], input, true)?
        }
        Scope::Trials {
            media_id,
            model_ids,
            base,
        } => crate::commands::trial_estimate_items(state, media_id, model_ids, base)?,
        Scope::Edit { input } => {
            let Some((request, media)) = crate::commands::edit_estimate_items(state, input)? else {
                return Ok(Vec::new());
            };
            media
                .into_iter()
                .map(|media| (request.clone(), media))
                .collect()
        }
        Scope::Model { model_id, device } => {
            let settings = lock(&state.settings)?.clone();
            let device = if device == "neural-engine" {
                "neural-engine".into()
            } else {
                crate::commands::resolve_device(state, device)?
            };
            return Ok(vec![estimate::reference_work(
                catalog, &settings, model_id, &device, None, None,
            )]);
        }
    };
    Ok(unique_work(
        items
            .iter()
            .flat_map(|(request, media)| estimate::work_for(catalog, request, media))
            .collect(),
    ))
}

pub(crate) fn start_checked(state: &AppState, scope: &Scope) -> Result<String, ProbeError> {
    let _scheduler = lock(&state.scheduler)?;
    if let Some(code) = blocked(state)? {
        return Err(ProbeError::Blocked { code });
    }
    let catalog = lock(&state.catalog)?.clone();
    let work = scope_work(state, &catalog, scope)?;
    if !work.is_empty() && work.iter().all(|item| !is_probeable_unit(item.unit)) {
        return Err(ProbeError::Other(
            "Speed measurement is currently supported for photo models only.".into(),
        ));
    }
    let id = format!("speed-probe-{}", Uuid::new_v4());
    let mut request = Vec::new();
    let mut progress = ProbeProgress {
        state: RunState::Running,
        scope_key: id.clone(),
        done: 0,
        total: 0,
        fraction: 0.0,
        current_model_id: String::new(),
        items: Vec::new(),
        sent: Vec::new(),
    };
    for work in work {
        let item = request_item(&catalog, &work);
        let status = if item.is_some() {
            ItemState::Waiting
        } else {
            ItemState::Missing
        };
        let model_id = work.model_id.clone();
        if let Some(item) = item {
            progress.sent.push((progress.items.len(), work));
            request.push(item);
        }
        progress.items.push(ProbeItem {
            model_id,
            state: status,
            code: None,
        });
    }
    if request.len() > MAX_ITEMS {
        return Err(ProbeError::Other(format!(
            "A speed test can measure up to {MAX_ITEMS} model configurations at once."
        )));
    }
    if let Some(code) = blocked(state)? {
        return Err(ProbeError::Blocked { code });
    }
    progress.total = request.len();
    progress.advance();
    if request.is_empty() {
        let mut runtime = lock(&state.runtime)?;
        progress.stop(RunState::Done);
        runtime.speed_probe = Some(progress);
        runtime.speed_revision += 1;
        return Ok(id);
    }
    let mut message = json!({"type":"speed_probe_request", "data":{"job_id":id, "items":request}});
    let mut cancellation = lock(&state.worker.cancellation)?;
    {
        let mut runtime = lock(&state.runtime)?;
        cancellation.prepare(&id, &mut message)?;
        runtime.begin_active_job(id.clone());
        runtime.speed_probe = Some(progress);
    }
    if let Err(error) = worker::send(state, &message) {
        cancellation.finish()?;
        let mut runtime = lock(&state.runtime)?;
        finish(&mut runtime, RunState::Failed);
        return Err(error.into());
    }
    crate::stay_awake::sync(state);
    Ok(id)
}

#[tauri::command]
pub async fn improve_estimate(
    state: State<'_, Arc<AppState>>,
    app: AppHandle,
    scope: Scope,
) -> Result<String, ProbeError> {
    let state = Arc::clone(&state);
    tauri::async_runtime::spawn_blocking(move || {
        let result = start_checked(&state, &scope);
        emit_state_changed(&app);
        result
    })
    .await
    .map_err(|e| ProbeError::Other(e.to_string()))?
}

#[tauri::command]
pub fn cancel_improve_estimate(state: State<'_, Arc<AppState>>, app: AppHandle) -> AppResult<()> {
    let _scheduler = lock(&state.scheduler)?;
    stop(&state)?;
    emit_state_changed(&app);
    Ok(())
}

fn stop(state: &AppState) -> AppResult<bool> {
    let mut cancellation = lock(&state.worker.cancellation)?;
    let id = {
        let runtime = lock(&state.runtime)?;
        runtime
            .speed_probe
            .as_ref()
            .filter(|probe| {
                probe.state == RunState::Running && runtime.active_job_id == probe.scope_key
            })
            .map(|probe| probe.scope_key.clone())
    };
    let active = id.is_some();
    if let Some(id) = id.filter(|id| !cancellation.is_cancelling(id)) {
        cancellation.request(&id, std::time::Instant::now());
        worker::send(
            state,
            &json!({"type":"cancel_request","data":{"job_id":id,"keep_partial":false}}),
        )?;
    }
    Ok(active)
}

pub(crate) fn stop_for_start(state: &AppState) {
    match stop(state) {
        Ok(true) => worker::set_queue_paused_locked(state, false),
        Ok(false) => {}
        Err(error) => {
            worker::set_queue_paused_locked(state, false);
            eprintln!("LocalSR could not stop the speed test: {error}");
        }
    }
}

fn current<'a>(
    runtime: &'a crate::types::RuntimeStatus,
    data: &Value,
) -> Option<&'a ProbeProgress> {
    let job = data["job_id"].as_str()?;
    runtime.speed_probe.as_ref().filter(|probe| {
        probe.state == RunState::Running && job == probe.scope_key && job == runtime.active_job_id
    })
}

pub(crate) fn item(state: &AppState, data: &Value) -> AppResult<()> {
    let Some((index, work)) = current(&*lock(&state.runtime)?, data)
        .and_then(|probe| probe.sent.get(probe.done))
        .cloned()
    else {
        return Ok(());
    };
    let device = if work.device == "neural-engine" {
        "mps"
    } else {
        &work.device
    };
    if data["model_id"] != work.model_id || data["device"] != device {
        return Ok(());
    }
    let mut row: ModelSpeedMeasurement = serde_json::from_value(data.clone()).unwrap_or_default();
    row.requested_precision.clone_from(&work.precision);
    // A failure can omit its unit. An unrecognized result still consumes the matched item.
    let (status, code) = match (row.status.as_str(), row.unit.as_str()) {
        ("missing", unit) if unit.is_empty() || unit == work.unit => (ItemState::Missing, None),
        ("route_rejected", unit) if unit.is_empty() || unit == work.unit => {
            let reason = row.reason.to_ascii_lowercase();
            let memory = ["memory", "vram", "ram"]
                .iter()
                .any(|word| reason.contains(word));
            (
                ItemState::Rejected,
                Some(if memory {
                    ItemCode::Memory
                } else {
                    ItemCode::Route
                }),
            )
        }
        ("ok", unit) if unit == work.unit => {
            let catalog = lock(&state.catalog)?.clone();
            let engine = lock(&state.engine)?.clone();
            let saved = if let Some(sample) = row.sample(
                &catalog,
                engine.as_ref(),
                MeasuredSource::Probe,
                speeds::now(),
                work.factor,
            ) {
                match lock(&state.database)?.record_speed(&sample) {
                    Ok(()) => true,
                    Err(error) => {
                        eprintln!("LocalSR could not save a speed test measurement: {error}");
                        false
                    }
                }
            } else {
                false
            };
            if saved {
                (ItemState::Measured, None)
            } else {
                (ItemState::Failed, Some(ItemCode::Engine))
            }
        }
        _ => (ItemState::Failed, Some(ItemCode::Engine)),
    };
    let mut runtime = lock(&state.runtime)?;
    if current(&runtime, data).is_some() {
        if let Some(probe) = runtime.speed_probe.as_mut() {
            probe.items[index].state = status;
            probe.items[index].code = code;
            probe.done += 1;
            probe.advance();
        }
    }
    Ok(())
}

fn finish(runtime: &mut crate::types::RuntimeStatus, terminal: RunState) {
    if let Some(probe) = runtime.speed_probe.as_mut() {
        probe.stop(terminal);
    }
    runtime.take_active_job();
    runtime.speed_revision += 1;
}

pub(crate) fn done(runtime: &mut crate::types::RuntimeStatus, data: &Value) -> bool {
    let Some(probe) = current(runtime, data) else {
        return false;
    };
    let terminal = if data["cancelled"] == true {
        RunState::Stopped
    } else if data["error_message"]
        .as_str()
        .is_some_and(|s| !s.is_empty())
        || probe.done < probe.total
        || probe.items.iter().all(|item| {
            matches!(
                item.state,
                ItemState::Missing | ItemState::Failed | ItemState::Rejected
            )
        })
    {
        RunState::Failed
    } else {
        RunState::Done
    };
    finish(runtime, terminal);
    true
}

pub(crate) fn engine_exited(state: &AppState) {
    if let Ok(mut runtime) = state.runtime.lock() {
        if let Some(probe) = runtime
            .speed_probe
            .as_mut()
            .filter(|probe| probe.state == RunState::Running)
        {
            probe.stop(RunState::Failed);
            runtime.speed_revision += 1;
        }
    }
}
