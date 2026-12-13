//! The unscored model-speed phase of the full benchmark.
use std::time::{SystemTime, UNIX_EPOCH};

use serde::{Deserialize, Serialize};
use serde_json::Value;

use crate::{
    error::AppResult,
    estimate::Estimate,
    speeds::{MeasuredSource, ModelSpeedMeasurement, Sample, SpeedKey},
    state::{lock, AppState},
    types::{BenchmarkResult, CatalogModel},
};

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
    if let Some((sample, neural_engine)) = samples.pop().filter(|(sample, neural_engine)| {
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
        }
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
    let bundles = catalog.photo_models.iter().filter(|m| m.installed).count();
    Ok(BenchmarkPlan {
        score: Estimate::rough("benchmark", 190.0),
        model_speeds: ModelSpeedPlan {
            models,
            estimate: Estimate::rough("model_speeds", (models + extra_routes) as f64 * 7.0),
        },
        kandinsky: (!catalog.photo_models.is_empty()).then(|| KandinskyPlan {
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
                Some(run)
                    if run.current_model.as_ref().is_some_and(|(route, model)| {
                        *route == device && *model == row.model_id
                    }) =>
                {
                    "running"
                }
                Some(run)
                    if run
                        .phases
                        .iter()
                        .any(|phase| phase.id == "model_speeds" && phase.state == "skipped") =>
                {
                    "skipped"
                }
                Some(_) if !measured => "waiting",
                _ if measured => "measured",
                _ => "idle",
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
