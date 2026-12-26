//! What the model library shows as a model's time: the engine's own measured speeds, and the
//! typical time of the user's own finished video, interpolation and edit jobs.

use std::{
    collections::HashMap,
    sync::{
        atomic::{AtomicU64, Ordering},
        mpsc::{channel, Sender},
        Arc, Mutex,
    },
    time::Duration,
};

use serde::Serialize;
use serde_json::{json, Value};

use crate::{
    database::FinishedRun,
    error::{AppError, AppResult},
    queue_timing,
    state::{lock, AppState},
};

/// The engine feature that answers `model_speeds_request`.
const FEATURE: &str = "model_speeds";
/// How long the library waits for the engine before it shows the Benchmark's times only.
const ANSWER_TIMEOUT: Duration = Duration::from_secs(4);
/// How many of the newest finished jobs are read for `runs`.
const RECENT_JOBS: u32 = 400;

/// The requests waiting for the engine's answer.
#[derive(Default)]
pub struct SpeedsBook {
    waiting: Mutex<HashMap<u64, Sender<Value>>>,
    sequence: AtomicU64,
}

impl SpeedsBook {
    fn register(&self) -> AppResult<(u64, std::sync::mpsc::Receiver<Value>)> {
        let id = self.sequence.fetch_add(1, Ordering::SeqCst) + 1;
        let (sender, receiver) = channel();
        lock(&self.waiting)?.insert(id, sender);
        Ok((id, receiver))
    }

    fn forget(&self, id: u64) {
        if let Ok(mut waiting) = lock(&self.waiting) {
            waiting.remove(&id);
        }
    }

    /// Wakes every waiting speed request without an answer when the engine exits.
    pub fn clear_all(&self) {
        if let Ok(mut waiting) = self.waiting.lock() {
            waiting.clear();
        }
    }

    /// The engine's `model_speeds` message: hands the speeds to the request that asked.
    pub fn deliver(&self, data: &Value) -> AppResult<()> {
        let Some(id) = data["request_id"].as_u64() else {
            return Ok(());
        };
        if let Some(sender) = lock(&self.waiting)?.remove(&id) {
            let _ = sender.send(data["speeds"].clone());
        }
        Ok(())
    }
}

/// One model's typical time per unit of work, from the user's own finished jobs.
#[derive(Clone, Debug, PartialEq, Serialize)]
pub struct ModelRun {
    pub model_id: String,
    /// `frame` (a video model, or a frame the interpolation made) or `edit`.
    pub unit: String,
    pub seconds: f64,
    /// The workload the seconds belong to: the sizes of a video, the size, steps and speed
    /// of an edit.
    pub detail: Value,
}

#[derive(Debug, Default, Serialize)]
pub struct ModelSpeedsAnswer {
    /// The engine's speed table for the request: `model_id`, `unit`, `seconds`, `backend`,
    /// `updated`. Empty when the engine cannot answer.
    pub speeds: Vec<Value>,
    pub runs: Vec<ModelRun>,
}

/// The engine's speeds for a device and the host's settings, plus the typical time of
/// finished video, interpolation and edit jobs on that device.
pub fn model_speeds_for(state: &AppState, device: &str) -> AppResult<ModelSpeedsAnswer> {
    model_speeds_waiting(state, device, ANSWER_TIMEOUT)
}

fn model_speeds_waiting(
    state: &AppState,
    device: &str,
    timeout: Duration,
) -> AppResult<ModelSpeedsAnswer> {
    let saved = {
        let database = lock(&state.database)?;
        let permanent = database.saved_finished_runs(RECENT_JOBS)?;
        if permanent.is_empty() {
            database.finished_runs(RECENT_JOBS)?
        } else {
            permanent
        }
    };
    Ok(ModelSpeedsAnswer {
        speeds: engine_speeds(state, device, timeout),
        runs: saved_runs(&saved, device),
    })
}

/// A request the engine cannot answer (no such feature, no worker, no answer in time)
/// falls back to the last saved engine speeds in SQLite (or empty); it is never an error.
fn engine_speeds(state: &AppState, device: &str, timeout: Duration) -> Vec<Value> {
    let (precision, neural_engine) = match lock(&state.settings) {
        Ok(settings) => (settings.precision.clone(), settings.neural_engine),
        Err(_) => return Vec::new(),
    };
    let profile_key = format!("{device}|{precision}|{neural_engine}");
    let cached = || {
        lock(&state.database)
            .ok()
            .and_then(|db| db.load_engine_speeds(&profile_key).ok())
            .unwrap_or_default()
    };
    let listed = lock(&state.engine)
        .ok()
        .and_then(|engine| {
            engine
                .as_ref()
                .map(|info| info.features.iter().any(|feature| feature == FEATURE))
        })
        .unwrap_or(false);
    if !listed {
        return cached();
    }
    let Ok((id, receiver)) = state.model_speeds.register() else {
        return cached();
    };
    let sent = crate::worker::send(
        state,
        &json!({"type": "model_speeds_request", "data": {
            "request_id": id,
            "device": device,
            "precision": precision,
            "neural_engine": neural_engine,
        }}),
    );
    let speeds = match sent {
        Ok(()) => receiver.recv_timeout(timeout).ok(),
        Err(_) => None,
    };
    state.model_speeds.forget(id);
    match speeds.and_then(|speeds| speeds.as_array().cloned()) {
        Some(entries) if !entries.is_empty() => {
            if let Ok(db) = lock(&state.database) {
                let _ = db.save_engine_speeds(&profile_key, &entries);
            }
            entries
        }
        Some(_) => cached(),
        None => cached(),
    }
}

/// The model, the unit and the workload of a finished job, and its units of work, for the
/// jobs the library times by the user's own runs.
struct Workload {
    model_id: String,
    unit: &'static str,
    /// Another workload of the same model is another entry when this differs (an edit's
    /// speed: `full` or `lightning`).
    variant: String,
    key: String,
    units: f64,
    detail: Value,
}

fn workload(run: &FinishedRun, device: &str) -> Option<Workload> {
    let request: Value = serde_json::from_str(&run.request_json).ok()?;
    let data = &request["data"];
    // An edit model that runs on the CPU on every computer takes the same time on any GPU.
    let cpu_edit =
        request["type"] == "edit_job_request" && crate::editing::request_runs_on_cpu(data);
    if !cpu_edit && data["device"].as_str() != Some(device) {
        return None;
    }
    match request["type"].as_str()? {
        "edit_job_request" => {
            let (key, units) = queue_timing::work_profile(
                &run.request_json,
                run.width,
                run.height,
                run.frame_count,
                &run.hdr,
            );
            let model_id = data["model_id"].as_str().filter(|id| !id.is_empty())?;
            if key.is_empty() || units <= 0.0 {
                return None;
            }
            let speed = data["speed"].as_str().unwrap_or("full");
            Some(Workload {
                model_id: model_id.to_owned(),
                unit: "edit",
                variant: speed.to_owned(),
                key,
                units,
                detail: json!({
                    "max_dimension": data["max_dimension"],
                    "steps": data["steps"],
                    "speed": speed,
                }),
            })
        }
        "video_job_request" => video_workload(run, &request),
        "job_request" => photo_bundle_or_dereflect_workload(run, &request, device),
        _ => None,
    }
}

fn photo_bundle_or_dereflect_workload(
    run: &FinishedRun,
    request: &Value,
    device: &str,
) -> Option<Workload> {
    let data = request["data"].as_object()?;
    let stages = data.get("stages")?.as_array()?;
    if stages.len() != 1
        || data.get("face_model_path").is_some_and(|v| !v.is_null())
        || run.width == 0
        || run.height == 0
    {
        return None;
    }
    let stage = &stages[0];
    if stage["kind"] == "upscale" {
        let model_id = stage["model_id"]
            .as_str()
            .filter(|id| crate::catalog::photo_bundle_scales(id).is_some())?;
        let factor = queue_timing::photo_bundle_factor(data, None)?;
        let tiles = queue_timing::photo_bundle_tiles(run.width, run.height, factor) as f64;
        if tiles <= 0.0 {
            return None;
        }
        // Normalize to a 1 MP -> 4x reference photo (25 tiles of 1024 px output).
        return Some(Workload {
            model_id: model_id.to_owned(),
            unit: "photo",
            variant: String::new(),
            key: json!({"type": "photo_bundle", "model_id": model_id, "device": device, "factor": factor})
                .to_string(),
            units: tiles / 25.0,
            detail: json!({
                "width": run.width,
                "height": run.height,
                "output_scale": factor,
            }),
        });
    }
    if stage["step"] == "dereflect"
        && data
            .get("output_scale")
            .and_then(Value::as_u64)
            .unwrap_or(1)
            == 1
    {
        let model_id = stage["model_id"].as_str().filter(|id| !id.is_empty())?;
        let tiles = f64::from(crate::dereflect::dereflect_tiles(run.width, run.height));
        if tiles <= 0.0 {
            return None;
        }
        // Normalize to a 12 MP reference photo (2 WindowSeat tiles).
        return Some(Workload {
            model_id: model_id.to_owned(),
            unit: "photo",
            variant: String::new(),
            key: json!({"type": "dereflect", "model_id": model_id, "device": device}).to_string(),
            units: tiles / 2.0,
            detail: json!({
                "width": run.width,
                "height": run.height,
                "step": "dereflect",
            }),
        });
    }
    None
}

fn video_workload(run: &FinishedRun, request: &Value) -> Option<Workload> {
    let data = &request["data"];
    let engine_kind = data["model_kind"].as_str().unwrap_or("spandrel_image");
    if engine_kind != "spandrel_image" {
        let model_id = data["video_model_id"]
            .as_str()
            .filter(|id| !id.is_empty())?;
        let (key, units) = queue_timing::work_profile(
            &run.request_json,
            run.width,
            run.height,
            run.frame_count,
            &run.hdr,
        );
        if key.is_empty() || units <= 0.0 {
            return None;
        }
        return Some(Workload {
            model_id: model_id.to_owned(),
            unit: "frame",
            variant: String::new(),
            key,
            units,
            detail: json!({
                "width": run.width,
                "height": run.height,
                "target_resolution": data["target_resolution"],
            }),
        });
    }
    // Interpolation alone: its job has no model of its own to enlarge or fix, so the seconds
    // are the interpolation's. Mixed with an upscale they belong to no single model.
    let model_id = data["interpolation_model_id"]
        .as_str()
        .filter(|id| !id.is_empty())?;
    let alone = data["output_scale"].as_u64() == Some(1)
        && data["model_path"].as_str().is_none_or(str::is_empty)
        && data["stages"].as_array().is_none_or(Vec::is_empty)
        && data["face_model_path"].is_null()
        && data["deflicker"] != true;
    // The frames the model makes: one between each pair at 2x, three at 4x. A target frame
    // rate depends on the clip and is left out.
    let made = match data["interpolation"].as_str() {
        Some("x2") => 1.0,
        Some("x4") => 3.0,
        _ => 0.0,
    };
    let frames = run.frame_count as f64;
    if !alone || made == 0.0 || frames < 2.0 || run.width == 0 || run.height == 0 {
        return None;
    }
    Some(Workload {
        model_id: model_id.to_owned(),
        unit: "frame",
        variant: String::new(),
        key: json!({
            "interpolation": data["interpolation"],
            "model_id": model_id,
            "width": run.width,
            "height": run.height,
        })
        .to_string(),
        units: (frames - 1.0) * made,
        detail: json!({"width": run.width, "height": run.height}),
    })
}

/// For each video, interpolation and edit model, the typical seconds per unit of its newest
/// workload on `device` that has two finished runs. `finished` is newest first.
#[cfg(test)]
pub fn model_runs(finished: &[FinishedRun], device: &str) -> Vec<ModelRun> {
    collect_model_runs(finished, device, false)
}

/// Like `model_runs`, and also includes models that have been run once so a user's first run
/// of a heavy model is remembered permanently.
pub fn saved_runs(finished: &[FinishedRun], device: &str) -> Vec<ModelRun> {
    collect_model_runs(finished, device, true)
}

fn collect_model_runs(finished: &[FinishedRun], device: &str, allow_single: bool) -> Vec<ModelRun> {
    struct Group {
        workload: Workload,
        runs: Vec<(f64, f64)>,
    }
    // Workloads in the order of their newest run.
    let mut groups: Vec<Group> = Vec::new();
    for run in finished {
        let Some(found) = workload(run, device) else {
            continue;
        };
        let position = groups.iter().position(|group| {
            group.workload.model_id == found.model_id
                && group.workload.variant == found.variant
                && group.workload.unit == found.unit
                && group.workload.key == found.key
        });
        let run = (found.units, run.elapsed_seconds);
        match position {
            Some(index) => groups[index].runs.push(run),
            None => groups.push(Group {
                workload: found,
                runs: vec![run],
            }),
        }
    }
    let mut chosen: Vec<ModelRun> = Vec::new();
    for group in &groups {
        let work = &group.workload;
        if chosen.iter().any(|entry| {
            entry.model_id == work.model_id
                && entry.unit == work.unit
                && entry.detail["speed"] == work.detail["speed"]
        }) {
            continue;
        }
        if let Some(seconds) = queue_timing::typical_seconds_per_unit(&group.runs) {
            chosen.push(ModelRun {
                model_id: work.model_id.clone(),
                unit: work.unit.into(),
                seconds,
                detail: work.detail.clone(),
            });
        }
    }
    if allow_single {
        for group in &groups {
            let work = &group.workload;
            if chosen.iter().any(|entry| {
                entry.model_id == work.model_id
                    && entry.unit == work.unit
                    && entry.detail["speed"] == work.detail["speed"]
            }) {
                continue;
            }
            if let Some(&(units, seconds)) = group
                .runs
                .first()
                .filter(|&&(u, s)| u.is_finite() && s.is_finite() && u > 0.0 && s > 0.0)
            {
                chosen.push(ModelRun {
                    model_id: work.model_id.clone(),
                    unit: work.unit.into(),
                    seconds: seconds / units,
                    detail: work.detail.clone(),
                });
            }
        }
    }
    chosen
}

#[tauri::command]
pub async fn model_speeds(
    state: tauri::State<'_, Arc<AppState>>,
    device: String,
) -> AppResult<ModelSpeedsAnswer> {
    let state = Arc::clone(&state);
    tauri::async_runtime::spawn_blocking(move || model_speeds_for(&state, &device))
        .await
        .map_err(|error| AppError::Config(format!("Could not read the model speeds: {error}")))?
}

#[cfg(test)]
mod tests;
