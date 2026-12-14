//! The unscored model-speed phase of the full benchmark.
use std::time::{SystemTime, UNIX_EPOCH};

use serde::{Deserialize, Serialize};
use serde_json::Value;

use crate::{
    error::AppResult,
    estimate::Estimate,
    speeds::{backend_for_device, MeasuredSource, ModelSpeedMeasurement, Sample, SpeedKey},
    state::{lock, AppState},
    types::{BenchmarkResult, CatalogManifest, CatalogModel},
};

const MAX_SHARED_SPEEDS: usize = 40;

#[derive(Debug, Deserialize, Serialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct SharedModelSpeed {
    model_id: String,
    device_type: String,
    precision: String,
    unit: String,
    seconds: f64,
    cv_percent: f64,
}

fn share_rows(catalog: &CatalogManifest, rows: &[ModelSpeedMeasurement]) -> Vec<SharedModelSpeed> {
    rows.iter()
        .filter_map(|row| {
            let seconds = row
                .seconds
                .filter(|seconds| seconds.is_finite() && *seconds > 0.0)?;
            let device_type = backend_for_device(&row.backend);
            if row.status != "ok"
                || row.samples == 0
                || device_type.is_empty()
                || row.precision.is_empty()
                || !matches!(row.unit.as_str(), "out_mp" | "run" | "tile1024")
            {
                return None;
            }
            row.verified_digest(catalog)?;
            Some(SharedModelSpeed {
                model_id: row.model_id.clone(),
                device_type: device_type.into(),
                precision: row.precision.clone(),
                unit: row.unit.clone(),
                seconds,
                cv_percent: row.cv_percent.unwrap_or(0.0),
            })
        })
        .take(MAX_SHARED_SPEEDS)
        .collect()
}

fn current_share_rows(
    state: &AppState,
    completed_at_unix: Option<u64>,
) -> AppResult<Vec<SharedModelSpeed>> {
    let catalog = lock(&state.catalog)?;
    let benchmark = lock(&state.latest_benchmark)?;
    Ok(benchmark
        .as_ref()
        .filter(|run| completed_at_unix.is_none_or(|at| at == run.completed_at_unix))
        .map(|run| share_rows(&catalog, &run.model_speeds))
        .unwrap_or_default())
}

/// The eligible C39 rows for the result the window is preparing to show.
#[tauri::command]
pub fn benchmark_share_model_speeds(
    state: tauri::State<'_, std::sync::Arc<AppState>>,
    completed_at_unix: u64,
) -> AppResult<Vec<SharedModelSpeed>> {
    current_share_rows(&state, Some(completed_at_unix))
}

/// Recheck the previewed rows at send time so catalog changes cannot leak a stale row.
pub(crate) fn valid_share_body(state: &AppState, body: &Value) -> AppResult<bool> {
    let Some(rows) = body.get("model_speeds") else {
        return Ok(true);
    };
    let Ok(rows) = Vec::<SharedModelSpeed>::deserialize(rows) else {
        return Ok(false);
    };
    if rows.is_empty() {
        return Ok(true);
    }
    let mut eligible = current_share_rows(state, None)?;
    for row in rows {
        let Some(index) = eligible.iter().position(|entry| *entry == row) else {
            return Ok(false);
        };
        eligible.swap_remove(index);
    }
    Ok(true)
}

pub(crate) fn save(state: &AppState, result: &BenchmarkResult) -> AppResult<()> {
    if result.model_speeds.is_empty() {
        return Ok(());
    }
    let stored = lock(&state.runtime)?
        .benchmark
        .as_ref()
        .map(|run| run.stored.clone())
        .unwrap_or_default();
    let samples = samples(state, &result.model_speeds, result.completed_at_unix)?;
    lock(&state.database)?.record_speeds(
        samples
            .into_iter()
            .filter(|(sample, neural_engine)| {
                !stored
                    .iter()
                    .any(|(key, neural)| key == &sample.key && neural == neural_engine)
            })
            .map(|(sample, _)| sample),
    )
}

fn samples(
    state: &AppState,
    rows: &[ModelSpeedMeasurement],
    fallback_date: u64,
) -> AppResult<Vec<(Sample, bool)>> {
    let engine = lock(&state.engine)?.clone();
    let catalog = lock(&state.catalog)?;
    Ok(rows
        .iter()
        .filter_map(|row| {
            row.sample(
                &catalog,
                engine.as_ref(),
                MeasuredSource::Benchmark,
                fallback_date,
                // The benchmark's Kandinsky workload has always timed one x4 tile.
                4,
            )
            .map(|sample| (sample, row.neural_engine))
        })
        .collect())
}

pub(crate) fn item(state: &AppState, data: &Value) -> AppResult<()> {
    let Ok(row) = ModelSpeedMeasurement::deserialize(&data["measurement"]) else {
        return Ok(());
    };
    let now = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_secs();
    let mut samples = samples(state, std::slice::from_ref(&row), now)?;

    let database = lock(&state.database)?;
    let mut runtime = lock(&state.runtime)?;
    if data["job_id"].as_str() != Some(runtime.active_job_id.as_str()) {
        return Ok(());
    }
    let Some(run) = runtime.benchmark.as_mut() else {
        return Ok(());
    };
    let sample = samples.pop();
    let accepted = sample.is_some();
    if let Some((sample, neural_engine)) = sample.filter(|(sample, neural_engine)| {
        !run.stored
            .iter()
            .any(|(key, neural)| key == &sample.key && neural == neural_engine)
    }) {
        database.record_speed(&sample)?;
        run.stored.push((sample.key, neural_engine));
    }
    let device = if row.neural_engine {
        "neural-engine"
    } else {
        &row.device
    };
    if !accepted {
        run.rejected.push((device.to_owned(), row.model_id.clone()));
    }
    if run
        .current_model
        .as_ref()
        .is_some_and(|(route, model)| route == device && model == &row.model_id)
    {
        run.current_model = None;
    }
    Ok(())
}

fn eligible(model: &CatalogModel) -> bool {
    !model.is_coming_soon()
        && matches!(
            model.stage.as_str(),
            "upscale" | "deblock" | "restore" | "background"
        )
}

#[derive(Clone, Debug, Deserialize, Serialize)]
pub struct BenchmarkPhase {
    pub id: String,
    pub state: String,
}

#[derive(Clone, Debug, Deserialize, Serialize)]
pub struct BenchmarkProgress {
    pub phase: String,
    pub phases: Vec<BenchmarkPhase>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub model_index: Option<u64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub model_total: Option<u64>,
    #[serde(skip)]
    first_model: Option<u64>,
    #[serde(skip)]
    current_model: Option<(String, String)>,
    #[serde(skip)]
    // Both requested routes can resolve to the same database key.
    stored: Vec<(SpeedKey, bool)>,
    #[serde(skip)]
    rejected: Vec<(String, String)>,
}

impl BenchmarkProgress {
    pub fn new(model_speeds: bool) -> Self {
        Self {
            phase: "quick".into(),
            phases: ["quick", "best", "cleanup", "model_speeds"]
                .into_iter()
                .map(|id| BenchmarkPhase {
                    id: id.into(),
                    state: if id == "model_speeds" && !model_speeds {
                        "skipped"
                    } else {
                        "waiting"
                    }
                    .into(),
                })
                .collect(),
            model_index: None,
            model_total: None,
            first_model: None,
            current_model: None,
            stored: Vec::new(),
            rejected: Vec::new(),
        }
    }

    fn display_state(&self, model_id: &str, device: &str) -> &'static str {
        if self
            .phases
            .iter()
            .any(|phase| phase.id == "model_speeds" && phase.state == "skipped")
        {
            return "skipped";
        }
        if self
            .current_model
            .as_ref()
            .is_some_and(|(route, model)| route == device && model == model_id)
        {
            return "running";
        }
        if self.stored.iter().any(|(key, neural)| {
            key.model_id == model_id
                && if *neural {
                    device == "neural-engine"
                } else {
                    key.device == device
                }
        }) {
            return "measured";
        }
        if self
            .rejected
            .iter()
            .any(|(route, model)| route == device && model == model_id)
        {
            return "rejected";
        }
        "waiting"
    }

    pub fn stage(&mut self, label: &str, index: u64, total: u64, completed: bool) {
        let phase = label.split(':').next().unwrap_or_default();
        let phase = if phase == "models" {
            "model_speeds"
        } else {
            phase
        };
        if !self.phases.iter().any(|entry| entry.id == phase) {
            return;
        }
        self.phase = phase.into();
        for entry in &mut self.phases {
            if entry.id == phase {
                entry.state = "running".into();
                break;
            }
            if entry.state == "running" {
                entry.state = "done".into();
            }
        }
        if phase == "model_speeds" {
            let first = *self.first_model.get_or_insert(index);
            self.model_index = Some(index.saturating_sub(first) + 1);
            self.model_total = Some(total.saturating_sub(first) + 1);
            // Device ids may contain a colon (for example cuda:0).
            self.current_model = if completed {
                None
            } else {
                label
                    .strip_prefix("models:")
                    .and_then(|label| label.rsplit_once(':'))
                    .map(|(device, model)| (device.into(), model.into()))
            };
        }
    }
}

#[derive(Serialize)]
pub struct BenchmarkPlan {
    score: Estimate,
    model_speeds: ModelSpeedPlan,
    kandinsky: Option<KandinskyPlan>,
}

#[derive(Serialize)]
struct ModelSpeedPlan {
    models: usize,
    estimate: Estimate,
}

#[derive(Serialize)]
struct KandinskyPlan {
    installed: bool,
    estimate: Estimate,
}

#[tauri::command]
pub fn benchmark_plan(
    state: tauri::State<'_, std::sync::Arc<AppState>>,
) -> AppResult<BenchmarkPlan> {
    let catalog = lock(&state.catalog)?.clone();
    let capabilities = lock(&state.capabilities)?.clone();
    let neural = capabilities.devices.iter().any(|d| d.neural_engine);
    let models = catalog
        .models
        .iter()
        .filter(|m| m.installed && eligible(m))
        .count();
    let extra_routes = if neural {
        catalog
            .models
            .iter()
            .filter(|m| m.installed && eligible(m) && crate::estimate::supports_neural_engine(m))
            .count()
    } else {
        0
    };
    let kandinsky_models: Vec<_> = catalog
        .photo_models
        .iter()
        .filter(|model| model.engine_kind == "kandinsky_sr")
        .collect();
    let bundles = kandinsky_models.iter().filter(|m| m.installed).count();
    Ok(BenchmarkPlan {
        score: Estimate::rough("benchmark", 190.0),
        model_speeds: ModelSpeedPlan {
            models,
            estimate: Estimate::rough("model_speeds", (models + extra_routes) as f64 * 7.0),
        },
        kandinsky: (!kandinsky_models.is_empty()).then(|| KandinskyPlan {
            installed: bundles > 0,
            estimate: Estimate::rough("kandinsky", bundles.max(1) as f64 * 50.0),
        }),
    })
}

#[derive(Serialize)]
pub struct SpeedDisplayRow {
    model_id: String,
    name: String,
    group: &'static str,
    role: String,
    device_id: String,
    device_name: String,
    estimate: Option<Estimate>,
    state: &'static str,
}

#[tauri::command]
pub fn speed_rows(
    state: tauri::State<'_, std::sync::Arc<AppState>>,
    device: Option<String>,
) -> AppResult<Vec<SpeedDisplayRow>> {
    let catalog = lock(&state.catalog)?.clone();
    let capabilities = lock(&state.capabilities)?.clone();
    let benchmark = lock(&state.runtime)?.benchmark.clone();
    let mut devices: Vec<_> = capabilities
        .devices
        .iter()
        .map(|d| (d.id.clone(), d.name.clone()))
        .collect();
    if capabilities.devices.iter().any(|d| d.neural_engine) {
        devices.push(("neural-engine".into(), "Neural Engine".into()));
    }
    if let Some(device) = device {
        devices.retain(|(id, _)| id == &device);
    }
    let mut rows = Vec::new();
    for (device, name) in devices {
        let times = crate::estimate::model_times_for(
            &state,
            device.clone(),
            None,
            Some(device == "neural-engine"),
        )?;
        for row in times {
            let model = catalog
                .models
                .iter()
                .find(|m| m.model_id == row.model_id && eligible(m));
            let bundle = crate::catalog::photo_model(&catalog, &row.model_id);
            let (label, group, role) = match (model, bundle) {
                (Some(m), _) if m.installed => {
                    if device == "neural-engine" && !crate::estimate::supports_neural_engine(m) {
                        continue;
                    }
                    (
                        &m.name,
                        if m.native_scale > 1 { "upscale" } else { "fix" },
                        m.role.clone(),
                    )
                }
                (_, Some(m))
                    if m.installed && !matches!(device.as_str(), "cpu" | "neural-engine") =>
                {
                    (&m.name, "redraw", "Kandinsky".into())
                }
                _ => continue,
            };
            let measured = row.estimate.as_ref().is_some_and(|e| {
                matches!(
                    e.source,
                    crate::estimate::EstimateSource::Benchmark
                        | crate::estimate::EstimateSource::Job
                        | crate::estimate::EstimateSource::Probe
                )
            });
            let status = match &benchmark {
                Some(run) => run.display_state(&row.model_id, &device),
                None if measured => "measured",
                None => "idle",
            };
            rows.push(SpeedDisplayRow {
                model_id: row.model_id,
                name: label.clone(),
                group,
                role,
                device_id: device.clone(),
                device_name: name.clone(),
                estimate: row.estimate,
                state: status,
            });
        }
    }
    Ok(rows)
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn display_state_distinguishes_prior_speeds_from_this_run() {
        let mut run = BenchmarkProgress::new(true);
        assert_eq!(run.display_state("model", "mps"), "waiting");
        run.current_model = Some(("mps".into(), "model".into()));
        assert_eq!(run.display_state("model", "mps"), "running");
        run.current_model = None;
        run.stored.push((
            SpeedKey {
                model_id: "model".into(),
                model_sha256: "digest".into(),
                device: "mps".into(),
                backend: "mps".into(),
                precision: "float16".into(),
                tile: 256,
                halo: 16,
                unit: "out_mp".into(),
            },
            false,
        ));
        assert_eq!(run.display_state("model", "mps"), "measured");
        assert_eq!(run.display_state("model", "neural-engine"), "waiting");
        run.rejected.push(("neural-engine".into(), "other".into()));
        assert_eq!(run.display_state("other", "neural-engine"), "rejected");
        assert_eq!(
            BenchmarkProgress::new(false).display_state("model", "mps"),
            "skipped"
        );
    }

    fn measurement(
        catalog: &crate::types::CatalogManifest,
        model_id: &str,
    ) -> ModelSpeedMeasurement {
        ModelSpeedMeasurement {
            model_id: model_id.into(),
            model_sha256: crate::speeds::model_digest(catalog, model_id),
            status: "ok".into(),
            device: "mps".into(),
            backend: "mps".into(),
            precision: "float32".into(),
            unit: "out_mp".into(),
            seconds: Some(1.0),
            samples: 3,
            ..Default::default()
        }
    }

    #[test]
    fn streamed_items_update_the_reopen_state_only_for_this_run() {
        let directory = tempfile::tempdir().unwrap();
        let state = AppState::from_paths(crate::paths::AppPaths::under(directory.path())).unwrap();
        {
            let mut runtime = lock(&state.runtime).unwrap();
            runtime.begin_active_job("benchmark-test".into());
            runtime.benchmark = Some(BenchmarkProgress::new(true));
        }
        let catalog = lock(&state.catalog).unwrap().clone();
        let good = measurement(&catalog, "span_photo_x4");
        let mut failed = measurement(&catalog, "fbcnn_color");
        failed.status = "route_rejected".into();
        item(&state, &json!({"job_id":"another-run", "measurement":good})).unwrap();
        assert_eq!(
            lock(&state.runtime)
                .unwrap()
                .benchmark
                .as_ref()
                .unwrap()
                .display_state("span_photo_x4", "mps"),
            "waiting"
        );
        item(
            &state,
            &json!({"job_id":"benchmark-test", "measurement":good}),
        )
        .unwrap();
        item(
            &state,
            &json!({"job_id":"benchmark-test", "measurement":failed}),
        )
        .unwrap();
        let runtime = lock(&state.runtime).unwrap();
        let run = runtime.benchmark.as_ref().unwrap();
        assert_eq!(run.display_state("span_photo_x4", "mps"), "measured");
        assert_eq!(run.display_state("fbcnn_color", "mps"), "rejected");
    }

    #[test]
    fn share_filter_uses_the_current_catalog_and_an_engine_digest() {
        let mut catalog = crate::catalog::bundled_catalog().unwrap();
        let match_single = measurement(&catalog, "span_photo_x4");
        let mut match_bundle = measurement(&catalog, "kandinsky_imagesr_2_q8");
        match_bundle.unit = "tile1024".into();
        let mismatch = measurement(&catalog, "fbcnn_color");
        let mut missing = match_single.clone();
        missing.model_sha256 = None;
        let mut failed = match_single.clone();
        failed.status = "route_rejected".into();
        let removed = measurement(&catalog, "realesrgan_x2plus");
        catalog
            .models
            .retain(|model| model.model_id != removed.model_id);
        catalog
            .models
            .iter_mut()
            .find(|model| model.model_id == mismatch.model_id)
            .unwrap()
            .sha256 = "a".repeat(64);
        let shared = share_rows(
            &catalog,
            &[
                missing,
                match_single,
                failed,
                mismatch,
                removed,
                match_bundle,
            ],
        );
        assert_eq!(
            serde_json::to_value(shared).unwrap(),
            json!([
                {"model_id":"span_photo_x4","device_type":"mps","precision":"float32",
                 "unit":"out_mp","seconds":1.0,"cv_percent":0.0},
                {"model_id":"kandinsky_imagesr_2_q8","device_type":"mps","precision":"float32",
                 "unit":"tile1024","seconds":1.0,"cv_percent":0.0}
            ])
        );
    }

    #[test]
    fn share_filter_rechecks_the_catalog_before_sending_the_previewed_body() {
        let dir = tempfile::tempdir().unwrap();
        let state = AppState::from_paths(crate::paths::AppPaths::under(dir.path())).unwrap();
        let catalog = lock(&state.catalog).unwrap().clone();
        let row = measurement(&catalog, "span_photo_x4");
        let shared = share_rows(&catalog, std::slice::from_ref(&row));
        *lock(&state.latest_benchmark).unwrap() = Some(
            serde_json::from_value(json!({
                "workload_version":"localsr-benchmark-v3", "backend":"mps", "device":"mps",
                "model_id":"span_photo_x4", "model_name":"SPAN", "scale":4,
                "input_width":256, "input_height":256, "warmup_count":1, "measured_frame_count":3,
                "median_inference_ms":10, "p95_inference_ms":11, "end_to_end_fps":10,
                "processed_megapixels_per_second":5, "total_elapsed_seconds":8, "score":1000,
                "model_speeds":[row]
            }))
            .unwrap(),
        );
        let mut body = json!({"schema_version":2,"model_speeds":shared});
        body["model_speeds"][0]["seconds"] = json!(1);
        assert!(valid_share_body(&state, &body).unwrap());
        body["model_speeds"][0]["model_sha256"] = json!("private metadata");
        assert!(!valid_share_body(&state, &body).unwrap());
        body["model_speeds"][0]
            .as_object_mut()
            .unwrap()
            .remove("model_sha256");
        lock(&state.catalog)
            .unwrap()
            .models
            .retain(|model| model.model_id != row.model_id);
        assert!(!valid_share_body(&state, &body).unwrap());
        assert!(valid_share_body(&state, &json!({"schema_version":1})).unwrap());
    }
}
