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
const MAX_SHARED_ARCH_SPEEDS: usize = 64;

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

#[derive(Debug, Deserialize, Serialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct SharedArchSpeed {
    profile_id: String,
    device_type: String,
    precision: String,
    unit: String,
    seconds: f64,
    cv_percent: f64,
}

#[derive(Debug, Deserialize, Serialize, PartialEq)]
#[serde(untagged)]
pub enum SharedSpeed {
    Model(SharedModelSpeed),
    Arch(SharedArchSpeed),
}

fn round_significant(value: f64, digits: i32) -> f64 {
    if value == 0.0 || !value.is_finite() {
        return value;
    }
    let decimals = digits - 1 - value.abs().log10().floor() as i32;
    if decimals >= 0 {
        let factor = 10_f64.powi(decimals);
        (value * factor).round() / factor
    } else {
        let factor = 10_f64.powi(-decimals);
        (value / factor).round() * factor
    }
}

fn share_precision(precision: &str) -> &str {
    match precision {
        "float32" => "fp32",
        "float16" => "fp16",
        "bfloat16" => "bf16",
        other => other,
    }
}

fn share_arch_rows(
    catalog: &CatalogManifest,
    rows: &[ModelSpeedMeasurement],
) -> Vec<SharedArchSpeed> {
    rows.iter()
        .filter_map(|row| {
            let profile_id = row
                .model_id
                .strip_prefix(crate::speeds::ARCH_PREFIX)
                .filter(|id| !id.is_empty())?;
            let seconds = row
                .seconds
                .filter(|seconds| seconds.is_finite() && *seconds > 0.0)?;
            let device_type = if row.neural_engine {
                "coreml"
            } else {
                backend_for_device(&row.backend)
            };
            let precision = share_precision(&row.precision);
            if row.status != "ok"
                || row.samples == 0
                || device_type.is_empty()
                || precision.is_empty()
                || !matches!(row.unit.as_str(), "out_mp" | "run" | "tile1024")
            {
                return None;
            }
            row.verified_digest(catalog)?;
            let cv_percent = row
                .cv_percent
                .filter(|cv| cv.is_finite() && *cv >= 0.0)
                .map(|cv| (cv * 100.0).round() / 100.0)
                .unwrap_or(0.0);
            Some(SharedArchSpeed {
                profile_id: profile_id.into(),
                device_type: device_type.into(),
                precision: precision.into(),
                unit: row.unit.clone(),
                seconds: round_significant(seconds, 4),
                cv_percent,
            })
        })
        .take(MAX_SHARED_ARCH_SPEEDS)
        .collect()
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
        .filter(|run| !run.is_v4())
        .filter(|run| completed_at_unix.is_none_or(|at| at == run.completed_at_unix))
        .map(|run| share_rows(&catalog, &run.model_speeds))
        .unwrap_or_default())
}

fn current_share_arch_rows(
    state: &AppState,
    completed_at_unix: Option<u64>,
) -> AppResult<Vec<SharedArchSpeed>> {
    let catalog = lock(&state.catalog)?;
    let benchmark = lock(&state.latest_benchmark)?;
    Ok(benchmark
        .as_ref()
        .filter(|run| run.is_v4())
        .filter(|run| completed_at_unix.is_none_or(|at| at == run.completed_at_unix))
        .map(|run| share_arch_rows(&catalog, &run.model_speeds))
        .unwrap_or_default())
}

/// The eligible C39 / v4 sweep rows for the result the window is preparing to show.
#[tauri::command]
pub fn benchmark_share_model_speeds(
    state: tauri::State<'_, std::sync::Arc<AppState>>,
    completed_at_unix: u64,
) -> AppResult<Vec<SharedSpeed>> {
    let is_v4 = lock(&state.latest_benchmark)?
        .as_ref()
        .filter(|run| run.completed_at_unix == completed_at_unix)
        .is_some_and(BenchmarkResult::is_v4);
    if is_v4 {
        Ok(current_share_arch_rows(&state, Some(completed_at_unix))?
            .into_iter()
            .map(SharedSpeed::Arch)
            .collect())
    } else {
        Ok(current_share_rows(&state, Some(completed_at_unix))?
            .into_iter()
            .map(SharedSpeed::Model)
            .collect())
    }
}

/// Recheck the previewed rows at send time so catalog changes cannot leak a stale row.
pub(crate) fn valid_share_body(state: &AppState, body: &Value) -> AppResult<bool> {
    if body.get("schema_version").and_then(Value::as_u64) == Some(3) {
        if body.get("model_speeds").is_some() {
            return Ok(false);
        }
        let Some(rows) = body.get("arch_speeds") else {
            return Ok(true);
        };
        let Ok(rows) = Vec::<SharedArchSpeed>::deserialize(rows) else {
            return Ok(false);
        };
        if rows.is_empty() {
            return Ok(true);
        }
        let mut eligible = current_share_arch_rows(state, None)?;
        for row in rows {
            let Some(index) = eligible.iter().position(|entry| *entry == row) else {
                return Ok(false);
            };
            eligible.swap_remove(index);
        }
        return Ok(true);
    }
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
    #[cfg(test)]
    pub fn new(model_speeds: bool) -> Self {
        Self::new_with_options(model_speeds, false)
    }

    pub fn new_with_options(model_speeds: bool, gpu_only: bool) -> Self {
        Self {
            phase: "quick".into(),
            phases: ["quick", "best", "cleanup", "model_speeds"]
                .into_iter()
                .map(|id| BenchmarkPhase {
                    id: id.into(),
                    state: if (id == "model_speeds" && !model_speeds)
                        || (id == "cleanup" && gpu_only)
                    {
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

    fn display_state(
        &self,
        model_id: &str,
        bench_profile: Option<&str>,
        device: &str,
    ) -> &'static str {
        if self
            .phases
            .iter()
            .any(|phase| phase.id == "model_speeds" && phase.state == "skipped")
        {
            return "skipped";
        }
        let arch_id = bench_profile
            .filter(|pid| !pid.is_empty())
            .map(|pid| format!("{}{pid}", crate::speeds::ARCH_PREFIX));
        let matches_model = |id: &str| id == model_id || arch_id.as_deref() == Some(id);
        if self
            .current_model
            .as_ref()
            .is_some_and(|(route, model)| route == device && matches_model(model))
        {
            return "running";
        }
        if self.stored.iter().any(|(key, neural)| {
            matches_model(&key.model_id)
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
            .any(|(route, model)| route == device && matches_model(model))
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

/// One scored part on one device under the frozen v4 timing rules (benchmark_v4_spec.py,
/// docs/benchmark.md): warm-up ends by WARMUP_MAX_SECONDS (8 s), then each of the two scenes
/// runs for MEASURE_TARGET_SECONDS (5 s).
const V4_PART_SECONDS: f64 = 8.0 + 2.0 * 5.0;
/// The CPU thread probe before the score: physical and logical cores, THREAD_PROBE_SECONDS each.
const V4_THREAD_PROBE_SECONDS: f64 = 2.0 * 3.0;

/// The score phase's estimate from the rows this computer will time, as
/// benchmark_v3.enumerate_benchmark_devices and benchmark_v4_spec.BUCKET_PARTS list them: the
/// CPU 3 parts (always run), each GPU 2, each NPU 1 (an Apple GPU brings its Neural Engine).
fn v4_score_seconds(devices: &[crate::types::DeviceInfo]) -> f64 {
    let accelerator_parts: usize = devices
        .iter()
        .map(|device| {
            let parts = match device.device_type.to_ascii_lowercase().as_str() {
                "mps" | "cuda" | "rocm" | "xpu" | "directml" | "openvino" => 2,
                "coreml" | "npu" => 1,
                _ => 0,
            };
            parts + usize::from(device.id == "mps" && device.neural_engine)
        })
        .sum();
    (3 + accelerator_parts) as f64 * V4_PART_SECONDS + V4_THREAD_PROBE_SECONDS
}

#[tauri::command]
pub fn benchmark_plan(
    state: tauri::State<'_, std::sync::Arc<AppState>>,
) -> AppResult<BenchmarkPlan> {
    let catalog = lock(&state.catalog)?.clone();
    let capabilities = lock(&state.capabilities)?.clone();
    let is_v4 = lock(&state.engine)?
        .as_ref()
        .is_some_and(|e| e.features.iter().any(|f| f == "benchmark_v4"));
    let neural = capabilities.devices.iter().any(|d| d.neural_engine);
    if is_v4 {
        let mut profiles: std::collections::BTreeMap<&str, bool> =
            std::collections::BTreeMap::new();
        for model in &catalog.models {
            if model.bench_profile.is_empty() {
                continue;
            }
            let ne = crate::estimate::supports_neural_engine(model);
            profiles
                .entry(model.bench_profile.as_str())
                .and_modify(|flag| *flag |= ne)
                .or_insert(ne);
        }
        let routes = profiles
            .values()
            .map(|&ne| if neural && ne { 2 } else { 1 })
            .sum::<usize>();
        return Ok(BenchmarkPlan {
            score: Estimate::rough("benchmark", v4_score_seconds(&capabilities.devices)),
            model_speeds: ModelSpeedPlan {
                models: routes,
                estimate: Estimate::rough("model_speeds", (routes as f64 * 7.0).min(240.0)),
            },
            kandinsky: None,
        });
    }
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
    installed: bool,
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
            let (label, group, role, installed, bench_profile) = match (model, bundle) {
                (Some(m), _) => {
                    if device == "neural-engine" && !crate::estimate::supports_neural_engine(m) {
                        continue;
                    }
                    (
                        &m.name,
                        if m.native_scale > 1 { "upscale" } else { "fix" },
                        m.role.clone(),
                        m.installed,
                        Some(m.bench_profile.as_str()),
                    )
                }
                (_, Some(m))
                    if m.installed && !matches!(device.as_str(), "cpu" | "neural-engine") =>
                {
                    (&m.name, "redraw", "Kandinsky".into(), true, None)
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
                Some(run) => run.display_state(&row.model_id, bench_profile, &device),
                None if measured => "measured",
                None => "idle",
            };
            rows.push(SpeedDisplayRow {
                model_id: row.model_id,
                name: label.clone(),
                group,
                role,
                installed,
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
        assert_eq!(run.display_state("model", None, "mps"), "waiting");
        run.current_model = Some(("mps".into(), "model".into()));
        assert_eq!(run.display_state("model", None, "mps"), "running");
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
        assert_eq!(run.display_state("model", None, "mps"), "measured");
        assert_eq!(run.display_state("model", None, "neural-engine"), "waiting");
        run.rejected.push(("neural-engine".into(), "other".into()));
        assert_eq!(
            run.display_state("other", None, "neural-engine"),
            "rejected"
        );
        assert_eq!(
            BenchmarkProgress::new(false).display_state("model", None, "mps"),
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
                .display_state("span_photo_x4", None, "mps"),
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
        assert_eq!(run.display_state("span_photo_x4", None, "mps"), "measured");
        assert_eq!(run.display_state("fbcnn_color", None, "mps"), "rejected");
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

    fn catalog_with_profiles(entries: &[(&str, &str, &str)]) -> CatalogManifest {
        let mut manifest =
            serde_json::to_value(crate::catalog::bundled_catalog().unwrap()).unwrap();
        for model in manifest["models"].as_array_mut().unwrap() {
            model["installed"] = json!(false);
            // Only the listed models have a profile, whatever the shipped catalog says.
            model["bench_profile"] = json!("");
            model["bench_profile_digest"] = json!("");
            for (model_id, profile, digest) in entries {
                if model["model_id"] == *model_id {
                    model["bench_profile"] = json!(profile);
                    model["bench_profile_digest"] = json!(digest);
                }
            }
        }
        serde_json::from_value(manifest).unwrap()
    }

    #[test]
    fn bench_v4_arch_rows_store_via_item_and_save_and_drive_display_state() {
        use tauri::Manager;

        let dir = tempfile::tempdir().unwrap();
        let state = std::sync::Arc::new(
            AppState::from_paths(crate::paths::AppPaths::under(dir.path())).unwrap(),
        );
        let app = tauri::test::mock_app();
        app.manage(state.clone());

        let span_digest = "1".repeat(64);
        let plksr_digest = "2".repeat(64);
        *lock(&state.catalog).unwrap() = catalog_with_profiles(&[
            ("span_photo_x4", "span_48x6_x4", &span_digest),
            (
                "realplksr_nomoswebphoto_x4",
                "realplksr_64x28_x4",
                &plksr_digest,
            ),
        ]);
        lock(&state.capabilities).unwrap().devices = vec![crate::types::DeviceInfo {
            id: "mps".into(),
            name: "Apple M1 Pro GPU".into(),
            device_type: "mps".into(),
            supports_fp16: true,
            neural_engine: true,
            ..Default::default()
        }];
        {
            let mut runtime = lock(&state.runtime).unwrap();
            runtime.begin_active_job("bench-v4".into());
            let mut progress = BenchmarkProgress::new(true);
            progress.stage("models:mps:arch-span_48x6_x4", 10, 12, false);
            runtime.benchmark = Some(progress);
        }

        // Running stage models:mps:arch-span_48x6_x4 marks span_photo_x4 on mps as running.
        let rows =
            serde_json::to_value(speed_rows(app.state(), Some("mps".into())).unwrap()).unwrap();
        let span_row = rows
            .as_array()
            .unwrap()
            .iter()
            .find(|r| r["model_id"] == "span_photo_x4")
            .expect("uninstalled eligible span_photo_x4 must be listed");
        assert_eq!(span_row["state"], "running");
        assert_eq!(span_row["installed"], false);

        // Streamed accepted arch row stores in DB and marks model measured.
        let good_arch = ModelSpeedMeasurement {
            model_id: "arch-span_48x6_x4".into(),
            model_sha256: Some(span_digest.clone()),
            device: "mps".into(),
            backend: "mps".into(),
            precision: "float16".into(),
            requested_precision: "auto".into(),
            tile: 256,
            halo: 16,
            unit: "out_mp".into(),
            seconds: Some(0.08),
            samples: 4,
            cv_percent: Some(1.5),
            status: "ok".into(),
            ..Default::default()
        };
        item(
            &state,
            &json!({"job_id":"bench-v4", "measurement": good_arch}),
        )
        .unwrap();
        assert_eq!(
            lock(&state.database).unwrap().speed_rows().unwrap().len(),
            1
        );
        let rows =
            serde_json::to_value(speed_rows(app.state(), Some("mps".into())).unwrap()).unwrap();
        let span_row = rows
            .as_array()
            .unwrap()
            .iter()
            .find(|r| r["model_id"] == "span_photo_x4")
            .unwrap();
        assert_eq!(span_row["state"], "measured");

        // Rejected arch row marks its catalog model rejected.
        let rejected_arch = ModelSpeedMeasurement {
            model_id: "arch-realplksr_64x28_x4".into(),
            model_sha256: None,
            device: "mps".into(),
            backend: "mps".into(),
            precision: "float16".into(),
            unit: "out_mp".into(),
            status: "failed".into(),
            ..Default::default()
        };
        item(
            &state,
            &json!({"job_id":"bench-v4", "measurement": rejected_arch}),
        )
        .unwrap();
        let rows =
            serde_json::to_value(speed_rows(app.state(), Some("mps".into())).unwrap()).unwrap();
        let plksr_row = rows
            .as_array()
            .unwrap()
            .iter()
            .find(|r| r["model_id"] == "realplksr_nomoswebphoto_x4")
            .unwrap();
        assert_eq!(plksr_row["state"], "rejected");

        // save() stores an unstreamed NE arch row from BenchmarkResult.
        let ne_arch = ModelSpeedMeasurement {
            model_id: "arch-span_48x6_x4".into(),
            model_sha256: Some(span_digest),
            device: "mps".into(),
            backend: "mps+coreml".into(),
            precision: "float16".into(),
            requested_precision: "auto".into(),
            tile: 256,
            halo: 16,
            unit: "out_mp".into(),
            seconds: Some(0.02),
            samples: 4,
            status: "ok".into(),
            neural_engine: true,
            ..Default::default()
        };
        let result: BenchmarkResult = serde_json::from_value(json!({
            "workload_version": "localsr-benchmark-v4",
            "backend": "mps", "device": "mps",
            "model_id": "bench_v4_pulse_64x8", "model_name": "LocalSR Benchmark v4",
            "scale": 4, "input_width": 256, "input_height": 256,
            "warmup_count": 2, "measured_frame_count": 10,
            "median_inference_ms": 10, "p95_inference_ms": 11,
            "end_to_end_fps": 10, "processed_megapixels_per_second": 5,
            "total_elapsed_seconds": 8, "score": 1000,
            "model_speeds": [ne_arch]
        }))
        .unwrap();
        save(&state, &result).unwrap();
        assert_eq!(
            lock(&state.database).unwrap().speed_rows().unwrap().len(),
            2
        );
    }

    #[test]
    fn bench_v4_speed_rows_list_uninstalled_models_and_keep_kandinsky_installed_only() {
        use tauri::Manager;

        let dir = tempfile::tempdir().unwrap();
        let state = std::sync::Arc::new(
            AppState::from_paths(crate::paths::AppPaths::under(dir.path())).unwrap(),
        );
        let app = tauri::test::mock_app();
        app.manage(state.clone());

        lock(&state.capabilities).unwrap().devices = vec![crate::types::DeviceInfo {
            id: "mps".into(),
            name: "Apple M1 Pro GPU".into(),
            device_type: "mps".into(),
            supports_fp16: true,
            neural_engine: true,
            ..Default::default()
        }];
        {
            let mut catalog = lock(&state.catalog).unwrap();
            for model in &mut catalog.models {
                model.installed = model.model_id == "span_photo_x4";
            }
            for bundle in &mut catalog.photo_models {
                bundle.installed = bundle.model_id == "kandinsky_imagesr_2_q8";
            }
        }
        let mps_rows =
            serde_json::to_value(speed_rows(app.state(), Some("mps".into())).unwrap()).unwrap();
        let mps_arr = mps_rows.as_array().unwrap();
        let installed_span = mps_arr
            .iter()
            .find(|r| r["model_id"] == "span_photo_x4")
            .unwrap();
        assert_eq!(installed_span["installed"], true);
        let uninstalled_plksr = mps_arr
            .iter()
            .find(|r| r["model_id"] == "realplksr_nomoswebphoto_x4")
            .expect("uninstalled eligible catalog model must appear");
        assert_eq!(uninstalled_plksr["installed"], false);
        // Installed Kandinsky appears; uninstalled Kandinsky does not.
        assert!(mps_arr
            .iter()
            .any(|r| r["model_id"] == "kandinsky_imagesr_2_q8" && r["installed"] == true));
        assert!(!mps_arr
            .iter()
            .any(|r| r["model_id"] == "kandinsky_imagesr_2_bf16"));

        // NE only includes supports_neural_engine models (even if not installed): Best runs
        // there through Core ML, the 1x RealPLKSR denoiser (shared tile statistics) and HAT
        // do not.
        let ne_rows =
            serde_json::to_value(speed_rows(app.state(), Some("neural-engine".into())).unwrap())
                .unwrap();
        let ne_arr = ne_rows.as_array().unwrap();
        assert!(ne_arr.iter().any(|r| r["model_id"] == "span_photo_x4"));
        assert!(ne_arr
            .iter()
            .any(|r| r["model_id"] == "realplksr_nomoswebphoto_x4"));
        assert!(!ne_arr
            .iter()
            .any(|r| r["model_id"] == "denoise_realplksr_1x"));
        assert!(!ne_arr.iter().any(|r| r["model_id"] == "hat_s_x4"));
    }

    #[test]
    fn bench_v4_plan_counts_profile_routes_and_caps_estimate_at_240s() {
        use tauri::Manager;

        let dir = tempfile::tempdir().unwrap();
        let state = std::sync::Arc::new(
            AppState::from_paths(crate::paths::AppPaths::under(dir.path())).unwrap(),
        );
        let app = tauri::test::mock_app();
        app.manage(state.clone());

        let digest = "3".repeat(64);
        // Two models share one SPAN profile; one RealPLKSR profile. Both run on the Neural
        // Engine through Core ML (the catalog's core_ml_units).
        *lock(&state.catalog).unwrap() = catalog_with_profiles(&[
            ("span_photo_x4", "span_48x6_x4", &digest),
            ("span_photo_x2", "span_48x6_x4", &digest),
            ("realplksr_nomoswebphoto_x4", "realplksr_64x28_x4", &digest),
        ]);
        *lock(&state.engine).unwrap() = Some(crate::types::EngineInfo {
            protocol_version: 1,
            minimum_protocol_version: 1,
            engine_id: "test".into(),
            engine_version: "0.8.0".into(),
            features: vec!["benchmark_v1".into(), "benchmark_v4".into()],
            model_formats: vec![],
            video_engines: vec![],
        });
        // Without NE: 2 profiles -> 2 routes, 14s, kandinsky null.
        lock(&state.capabilities).unwrap().devices = vec![crate::types::DeviceInfo {
            id: "cuda:0".into(),
            device_type: "cuda".into(),
            neural_engine: false,
            ..Default::default()
        }];
        let plan_no_ne = serde_json::to_value(benchmark_plan(app.state()).unwrap()).unwrap();
        assert_eq!(plan_no_ne["model_speeds"]["models"], 2);
        assert_eq!(plan_no_ne["model_speeds"]["estimate"]["seconds"], 14.0);
        assert!(plan_no_ne["kandinsky"].is_null());

        // With NE: 2 profiles + 2 NE-eligible profiles (SPAN, RealPLKSR) = 4 routes, 28s.
        lock(&state.capabilities).unwrap().devices = vec![crate::types::DeviceInfo {
            id: "mps".into(),
            device_type: "mps".into(),
            neural_engine: true,
            ..Default::default()
        }];
        let plan_ne = serde_json::to_value(benchmark_plan(app.state()).unwrap()).unwrap();
        assert_eq!(plan_ne["model_speeds"]["models"], 4);
        assert_eq!(plan_ne["model_speeds"]["estimate"]["seconds"], 28.0);
        assert!(plan_ne["kandinsky"].is_null());

        // Cap at 240s when many profiles exist (40 profiles * 7s = 280s -> capped to 240s).
        let mut manifest = serde_json::to_value(&*lock(&state.catalog).unwrap()).unwrap();
        let template = manifest["models"][0].clone();
        let models = manifest["models"].as_array_mut().unwrap();
        models.clear();
        for i in 0..40 {
            let mut m = template.clone();
            m["model_id"] = json!(format!("m_{i}"));
            m["architecture"] = json!("HAT");
            m["core_ml_units"] = json!([]);
            m["bench_profile"] = json!(format!("prof_{i}"));
            m["bench_profile_digest"] = json!(digest);
            models.push(m);
        }
        *lock(&state.catalog).unwrap() = serde_json::from_value(manifest).unwrap();
        let capped = serde_json::to_value(benchmark_plan(app.state()).unwrap()).unwrap();
        assert_eq!(capped["model_speeds"]["models"], 40);
        assert_eq!(capped["model_speeds"]["estimate"]["seconds"], 240.0);
    }

    #[test]
    fn bench_v4_plan_estimates_the_score_from_this_computers_device_rows() {
        use tauri::Manager;

        let dir = tempfile::tempdir().unwrap();
        let state = std::sync::Arc::new(
            AppState::from_paths(crate::paths::AppPaths::under(dir.path())).unwrap(),
        );
        let app = tauri::test::mock_app();
        app.manage(state.clone());
        *lock(&state.engine).unwrap() = Some(crate::types::EngineInfo {
            protocol_version: 1,
            minimum_protocol_version: 1,
            engine_id: "test".into(),
            engine_version: "0.8.0".into(),
            features: vec!["benchmark_v1".into(), "benchmark_v4".into()],
            model_formats: vec![],
            video_engines: vec![],
        });
        let device = |id: &str, kind: &str, neural_engine: bool| crate::types::DeviceInfo {
            id: id.into(),
            device_type: kind.into(),
            neural_engine,
            ..Default::default()
        };
        let score = |devices: Vec<crate::types::DeviceInfo>| {
            lock(&state.capabilities).unwrap().devices = devices;
            serde_json::to_value(benchmark_plan(app.state()).unwrap()).unwrap()["score"]["seconds"]
                .as_f64()
                .unwrap()
        };
        // 18 s a part (8 s warm-up, two scenes of 5 s) and 6 s for the CPU thread probe.
        // The CPU alone: Quick, Best and Clean-up.
        assert_eq!(score(vec![device("cpu", "cpu", false)]), 60.0);
        // The CPU runs even when the capabilities do not list it yet.
        assert_eq!(score(vec![]), 60.0);
        // An Apple chip: CPU 3, the GPU 2 (Quick, Best), the Neural Engine 1 (Quick).
        assert_eq!(
            score(vec![
                device("mps", "mps", true),
                device("cpu", "cpu", false)
            ]),
            114.0
        );
        // Two CUDA GPUs and an OpenVINO NPU; a device type the score does not time adds nothing.
        assert_eq!(
            score(vec![
                device("cpu", "cpu", false),
                device("cuda:0", "cuda", false),
                device("cuda:1", "cuda", false),
                device("npu", "npu", false),
                device("vulkan", "vulkan", false),
            ]),
            150.0
        );
    }

    #[test]
    fn bench_v4_share_arch_rows_and_valid_share_body_schema_3() {
        use tauri::Manager;

        let dir = tempfile::tempdir().unwrap();
        let state = std::sync::Arc::new(
            AppState::from_paths(crate::paths::AppPaths::under(dir.path())).unwrap(),
        );
        let app = tauri::test::mock_app();
        app.manage(state.clone());

        let span_digest = "a".repeat(64);
        let plksr_digest = "b".repeat(64);
        *lock(&state.catalog).unwrap() = catalog_with_profiles(&[
            ("span_photo_x4", "span_48x6_x4", &span_digest),
            (
                "realplksr_nomoswebphoto_x4",
                "realplksr_64x28_x4",
                &plksr_digest,
            ),
        ]);

        let rows = vec![
            ModelSpeedMeasurement {
                model_id: "arch-realplksr_64x28_x4".into(),
                model_sha256: Some(plksr_digest.clone()),
                device: "mps".into(),
                backend: "mps".into(),
                precision: "float16".into(),
                unit: "out_mp".into(),
                seconds: Some(0.41174),
                samples: 4,
                cv_percent: Some(2.004),
                status: "ok".into(),
                ..Default::default()
            },
            ModelSpeedMeasurement {
                model_id: "arch-span_48x6_x4".into(),
                model_sha256: Some(span_digest.clone()),
                device: "mps".into(),
                backend: "mps+coreml".into(),
                precision: "float32".into(),
                unit: "out_mp".into(),
                seconds: Some(0.021134),
                samples: 4,
                cv_percent: None,
                status: "ok".into(),
                neural_engine: true,
                ..Default::default()
            },
            ModelSpeedMeasurement {
                model_id: "arch-span_48x6_x4".into(),
                model_sha256: Some(span_digest.clone()),
                device: "cuda:0".into(),
                backend: "cuda".into(),
                precision: "bfloat16".into(),
                unit: "out_mp".into(),
                seconds: Some(12.3456),
                samples: 4,
                cv_percent: Some(0.556),
                status: "ok".into(),
                ..Default::default()
            },
            ModelSpeedMeasurement {
                model_id: "arch-span_48x6_x4".into(),
                model_sha256: Some("0".repeat(64)), // bad digest -> excluded
                device: "mps".into(),
                backend: "mps".into(),
                precision: "bfloat16".into(),
                unit: "out_mp".into(),
                seconds: Some(0.05),
                samples: 4,
                status: "ok".into(),
                ..Default::default()
            },
            ModelSpeedMeasurement {
                model_id: "arch-span_48x6_x4".into(),
                model_sha256: Some(span_digest.clone()),
                device: "mps".into(),
                backend: "mps".into(),
                precision: "bfloat16".into(),
                unit: "out_mp".into(),
                seconds: Some(0.05),
                samples: 4,
                status: "failed".into(), // not ok -> excluded
                ..Default::default()
            },
        ];

        *lock(&state.latest_benchmark).unwrap() = Some(
            serde_json::from_value(json!({
                "workload_version": "localsr-benchmark-v4",
                "backend": "mps", "device": "mps",
                "model_id": "bench_v4_pulse_64x8", "model_name": "LocalSR Benchmark v4",
                "scale": 4, "input_width": 256, "input_height": 256,
                "warmup_count": 2, "measured_frame_count": 10,
                "median_inference_ms": 10, "p95_inference_ms": 11,
                "end_to_end_fps": 10, "processed_megapixels_per_second": 5,
                "total_elapsed_seconds": 8, "score": 1000,
                "completed_at_unix": 9999,
                "model_speeds": rows
            }))
            .unwrap(),
        );

        let shared =
            serde_json::to_value(benchmark_share_model_speeds(app.state(), 9999).unwrap()).unwrap();
        assert_eq!(
            shared,
            json!([
                {
                    "profile_id": "realplksr_64x28_x4",
                    "device_type": "mps",
                    "precision": "fp16",
                    "unit": "out_mp",
                    "seconds": 0.4117,
                    "cv_percent": 2.0
                },
                {
                    "profile_id": "span_48x6_x4",
                    "device_type": "coreml",
                    "precision": "fp32",
                    "unit": "out_mp",
                    "seconds": 0.02113,
                    "cv_percent": 0.0
                },
                {
                    "profile_id": "span_48x6_x4",
                    "device_type": "cuda",
                    "precision": "bf16",
                    "unit": "out_mp",
                    "seconds": 12.35,
                    "cv_percent": 0.56
                }
            ])
        );

        // Cap at 64 rows.
        let many: Vec<ModelSpeedMeasurement> = (0..70)
            .map(|_| ModelSpeedMeasurement {
                model_id: "arch-span_48x6_x4".into(),
                model_sha256: Some(span_digest.clone()),
                device: "mps".into(),
                backend: "mps".into(),
                precision: "float16".into(),
                unit: "out_mp".into(),
                seconds: Some(0.1),
                samples: 4,
                status: "ok".into(),
                ..Default::default()
            })
            .collect();
        assert_eq!(
            share_arch_rows(&lock(&state.catalog).unwrap(), &many).len(),
            64
        );

        // Schema 3 valid body accepted.
        let body = json!({"schema_version": 3, "arch_speeds": shared});
        assert!(valid_share_body(&state, &body).unwrap());
        // Schema 3 without arch_speeds accepted.
        assert!(valid_share_body(&state, &json!({"schema_version": 3})).unwrap());
        // Schema 3 with model_speeds key is refused (even empty).
        assert!(
            !valid_share_body(&state, &json!({"schema_version": 3, "model_speeds": []})).unwrap()
        );
        assert!(!valid_share_body(
            &state,
            &json!({"schema_version": 3, "arch_speeds": shared, "model_speeds": []})
        )
        .unwrap());
        // Unknown field in arch_speeds is refused.
        let mut with_extra = body.clone();
        with_extra["arch_speeds"][0]["model_sha256"] = json!("leak");
        assert!(!valid_share_body(&state, &with_extra).unwrap());
        // Forged row is refused.
        let mut forged = body.clone();
        forged["arch_speeds"][0]["seconds"] = json!(0.9999);
        assert!(!valid_share_body(&state, &forged).unwrap());
        // After catalog drops the profile, body is refused.
        *lock(&state.catalog).unwrap() = catalog_with_profiles(&[]);
        assert!(!valid_share_body(&state, &body).unwrap());
    }
}
