//! The host's local measurements. The engine's speed cache still weights live progress.
use serde::{Deserialize, Serialize};
use serde_json::Value;
use sha2::{Digest, Sha256};

use crate::{
    state::{lock, AppState},
    types::{CatalogManifest, EngineInfo, APP_VERSION},
};

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct SpeedKey {
    pub model_id: String,
    pub model_sha256: String,
    pub device: String,
    pub backend: String,
    pub precision: String,
    pub tile: u32,
    pub halo: u32,
    pub unit: String,
}

// Kandinsky has different inference work at each factor even though its output tile is always
// 1024 pixels. Keep the factor in the stored unit so old rows with unknown factors can't match.
pub(crate) fn speed_unit(unit: &str, factor: u32) -> &str {
    match (unit, factor) {
        ("tile1024", 1) => "tile1024_x1",
        ("tile1024", 2) => "tile1024_x2",
        ("tile1024", 4) => "tile1024_x4",
        _ => unit,
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Deserialize, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum MeasuredSource {
    Job,
    Probe,
    Benchmark,
}

impl MeasuredSource {
    pub fn as_str(self) -> &'static str {
        match self {
            Self::Job => "job",
            Self::Probe => "probe",
            Self::Benchmark => "benchmark",
        }
    }
}

#[derive(Clone, Debug, Default, Deserialize, Serialize)]
pub struct SpeedPoint {
    pub seconds: f64,
    pub measured_at: u64,
    pub load_seconds: Option<f64>,
    pub context: SpeedContext,
    /// The job protocol says whether it loaded the model, but has no separate load duration.
    pub cold: Option<bool>,
    #[serde(default)]
    pub spread: f64,
}

#[derive(Clone, Debug, Default, Deserialize, Serialize)]
pub struct SpeedContext {
    pub app_version: String,
    pub engine_version: String,
    pub backend_version: String,
    #[serde(default, skip_serializing_if = "String::is_empty")]
    pub requested_precision: String,
}

impl SpeedContext {
    pub fn current(engine: Option<&EngineInfo>, backend_version: &str) -> Self {
        Self {
            app_version: APP_VERSION.into(),
            engine_version: engine
                .map(|info| format!("{} {}", info.engine_id, info.engine_version))
                .unwrap_or_default(),
            backend_version: backend_version.into(),
            requested_precision: String::new(),
        }
    }
}

pub struct Sample {
    pub key: SpeedKey,
    pub point: SpeedPoint,
    pub source: MeasuredSource,
}

#[derive(Debug)]
pub struct SpeedRow {
    pub key: SpeedKey,
    pub source: MeasuredSource,
    pub seconds: f64,
    pub samples: usize,
    pub spread: f64,
    pub measured_at: u64,
    pub load_seconds: Option<f64>,
    pub context: SpeedContext,
}

#[derive(Default, Deserialize, Serialize)]
pub(crate) struct SampleWindow {
    accepted: Vec<SpeedPoint>,
    outliers: Vec<SpeedPoint>,
}

fn lower_middle(mut values: Vec<f64>) -> f64 {
    values.sort_by(f64::total_cmp);
    values[(values.len() - 1) / 2]
}

impl SampleWindow {
    pub fn add(&mut self, point: SpeedPoint) {
        // Live samples arrive in recording order even when the wall clock goes backward.
        if self.accepted.len() >= 3 {
            let middle = lower_middle(self.accepted.iter().map(|point| point.seconds).collect());
            if point.seconds < middle / 3.0 || point.seconds > middle * 3.0 {
                self.outliers.push(point);
                if self.outliers.len() == 3 {
                    self.accepted = std::mem::take(&mut self.outliers);
                }
                return;
            }
        }
        self.outliers.clear();
        if self.accepted.len() == 5 {
            self.accepted.remove(0);
        }
        self.accepted.push(point);
    }

    pub fn row(&self, key: SpeedKey, source: MeasuredSource) -> SpeedRow {
        let last = self
            .accepted
            .last()
            .expect("a stored speed has an accepted sample");
        let seconds = lower_middle(self.accepted.iter().map(|point| point.seconds).collect());
        let spread = lower_middle(
            self.accepted
                .iter()
                .map(|p| (p.seconds - seconds).abs())
                .collect(),
        ) / seconds;
        SpeedRow {
            key,
            source,
            seconds,
            samples: self.accepted.len(),
            spread: spread.max(last.spread),
            measured_at: last.measured_at,
            load_seconds: self
                .accepted
                .iter()
                .rev()
                .find_map(|point| point.load_seconds),
            context: last.context.clone(),
        }
    }
}

pub fn now() -> u64 {
    std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .unwrap_or_default()
        .as_secs()
}

pub fn model_digest(catalog: &CatalogManifest, model_id: &str) -> Option<String> {
    if let Some(model) = catalog
        .models
        .iter()
        .chain(&catalog.step_downloads)
        .find(|m| m.model_id == model_id)
    {
        return (!model.sha256.is_empty()).then(|| model.sha256.clone());
    }
    let bundle = crate::catalog::bundles(catalog).find(|m| m.model_id == model_id)?;
    if bundle.files.is_empty() || bundle.files.iter().any(|file| file.sha256.is_empty()) {
        return None;
    }
    // Each role participates in the identity of a multi-file checkpoint.
    let mut files: Vec<_> = bundle.files.iter().map(|f| (&f.role, &f.sha256)).collect();
    files.sort_unstable();
    Some(
        Sha256::digest(serde_json::to_vec(&files).ok()?)
            .iter()
            .map(|byte| format!("{byte:02x}"))
            .collect(),
    )
}

pub fn is_neural_engine(backend: &str) -> bool {
    backend.contains("coreml") || backend == "neural-engine"
}

pub fn backend_for_device(device: &str) -> &str {
    let backend = device.split(':').next().unwrap_or_default();
    if is_neural_engine(backend) {
        "coreml"
    } else {
        backend
    }
}

#[derive(Deserialize)]
struct StageTiming {
    seconds: f64,
    units: f64,
    unit: String,
    backend: Option<String>,
    precision: Option<String>,
    tile: Option<u32>,
    halo: Option<u32>,
    cold: Option<bool>,
    backend_version: Option<String>,
    load_seconds: Option<f64>,
}

pub fn stage_started(state: &AppState, data: &Value) {
    let (Some(job), Some(index), Some(model)) = (
        data["job_id"].as_str(),
        data["stage_index"].as_u64(),
        data["model_id"].as_str(),
    ) else {
        return;
    };
    if !model.is_empty() {
        if let Ok(mut stages) = state.worker.timed_stages.lock() {
            stages
                .entry(job.into())
                .or_default()
                .insert(index, model.into());
        }
    }
}

pub fn stage_completed(state: &AppState, data: &Value) -> crate::error::AppResult<()> {
    let (Some(job), Some(index)) = (data["job_id"].as_str(), data["stage_index"].as_u64()) else {
        return Ok(());
    };
    let model_id = lock(&state.worker.timed_stages)?
        .get_mut(job)
        .and_then(|stages| stages.remove(&index));
    let (Some(model_id), Ok(timing)) = (
        model_id,
        serde_json::from_value::<StageTiming>(data["timing"].clone()),
    ) else {
        return Ok(());
    };
    if !timing.units.is_finite() || timing.units <= 0.0 {
        return Ok(());
    }
    let Some(message) = lock(&state.database)?.job_request(job)? else {
        return Ok(());
    };
    let request = &message["data"];
    // The combined upscale and face pass reports one timing for both models.
    if data["stage_kind"] == "upscale"
        && (request["face_model_path"]
            .as_str()
            .is_some_and(|path| !path.is_empty())
            || request["stages"]
                .as_array()
                .is_some_and(|s| s.iter().any(|stage| stage["kind"] == "face_restore")))
    {
        return Ok(());
    }
    let Some(model_sha256) = model_digest(&*lock(&state.catalog)?, &model_id) else {
        return Ok(());
    };
    let factor = if timing.unit == "tile1024" {
        let media = {
            let db = lock(&state.database)?;
            let Some(media_id) = db.job_media_id(job)? else {
                return Ok(());
            };
            db.get_media(&media_id)?
        };
        let Some(media) = media else {
            return Ok(());
        };
        let Some(work) = crate::estimate::work_for(&*lock(&state.catalog)?, &message, &media)
            .into_iter()
            .find(|work| work.model_id == model_id && work.unit == "tile1024")
        else {
            return Ok(());
        };
        work.factor
    } else {
        1
    };
    let Some(device) = request["device"].as_str() else {
        return Ok(());
    };
    // A sample with an unknown backend cannot be assigned to the GPU or Neural Engine.
    let Some(backend) = timing.backend.filter(|value| !value.is_empty()) else {
        return Ok(());
    };
    let engine = lock(&state.engine)?;
    let mut context = SpeedContext::current(
        engine.as_ref(),
        timing.backend_version.as_deref().unwrap_or(""),
    );
    context.requested_precision = request["precision"].as_str().unwrap_or("auto").into();
    let sample = Sample {
        key: SpeedKey {
            model_id,
            model_sha256,
            device: device.into(),
            backend,
            precision: timing.precision.unwrap_or_default(),
            tile: timing.tile.unwrap_or_default(),
            halo: timing.halo.unwrap_or_default(),
            unit: speed_unit(&timing.unit, factor).into(),
        },
        point: SpeedPoint {
            seconds: timing.seconds / timing.units,
            measured_at: now(),
            context,
            cold: timing.cold,
            load_seconds: timing
                .load_seconds
                .filter(|value| value.is_finite() && *value >= 0.0),
            spread: 0.0,
        },
        source: MeasuredSource::Job,
    };
    drop(engine);
    lock(&state.database)?.record_speed(&sample)
}

#[tauri::command]
pub fn forget_speeds(
    state: tauri::State<'_, std::sync::Arc<AppState>>,
    app: tauri::AppHandle,
) -> crate::error::AppResult<()> {
    lock(&state.database)?.forget_speeds()?;
    lock(&state.runtime)?.speed_revision += 1;
    crate::state::emit_state_changed(&app);
    Ok(())
}

fn default_on_null<'de, D, T>(deserializer: D) -> Result<T, D::Error>
where
    D: serde::Deserializer<'de>,
    T: Deserialize<'de> + Default,
{
    Ok(Option::<T>::deserialize(deserializer)?.unwrap_or_default())
}

/// Both the unscored benchmark phase and a one-off probe use these fields.
#[derive(Clone, Debug, Default, Deserialize, Serialize)]
#[serde(default)]
pub struct ModelSpeedMeasurement {
    #[serde(deserialize_with = "default_on_null")]
    pub model_id: String,
    pub model_sha256: Option<String>,
    #[serde(deserialize_with = "default_on_null")]
    pub device: String,
    #[serde(deserialize_with = "default_on_null")]
    pub backend: String,
    #[serde(deserialize_with = "default_on_null")]
    pub precision: String,
    #[serde(skip_serializing_if = "String::is_empty")]
    #[serde(deserialize_with = "default_on_null")]
    pub requested_precision: String,
    #[serde(deserialize_with = "default_on_null")]
    pub tile: u32,
    #[serde(deserialize_with = "default_on_null")]
    pub halo: u32,
    #[serde(deserialize_with = "default_on_null")]
    pub unit: String,
    pub seconds: Option<f64>,
    #[serde(deserialize_with = "default_on_null")]
    pub samples: u32,
    pub cv_percent: Option<f64>,
    pub load_seconds: Option<f64>,
    #[serde(deserialize_with = "default_on_null")]
    pub status: String,
    #[serde(deserialize_with = "default_on_null")]
    pub reason: String,
    #[serde(deserialize_with = "default_on_null")]
    pub neural_engine: bool,
    pub measured_at: Option<u64>,
}

impl ModelSpeedMeasurement {
    pub fn sample(
        &self,
        catalog: &CatalogManifest,
        engine: Option<&EngineInfo>,
        source: MeasuredSource,
        fallback_date: u64,
        factor: u32,
    ) -> Option<Sample> {
        let seconds = self.seconds.filter(|s| s.is_finite() && *s > 0.0)?;
        if self.status != "ok"
            || self.samples == 0
            || self.device.is_empty()
            || self.backend.is_empty()
            || !matches!(self.unit.as_str(), "out_mp" | "run" | "tile1024")
        {
            return None;
        }
        let digest = model_digest(catalog, &self.model_id)?;
        if self
            .model_sha256
            .as_ref()
            .is_some_and(|sha| !sha.eq_ignore_ascii_case(&digest))
        {
            return None;
        }
        Some(Sample {
            key: SpeedKey {
                model_id: self.model_id.clone(),
                model_sha256: digest,
                device: self.device.clone(),
                backend: self.backend.clone(),
                precision: self.precision.clone(),
                tile: self.tile,
                halo: self.halo,
                unit: speed_unit(&self.unit, factor).into(),
            },
            point: SpeedPoint {
                seconds,
                measured_at: self
                    .measured_at
                    .filter(|at| *at > 0)
                    .unwrap_or(fallback_date),
                load_seconds: self.load_seconds.filter(|s| s.is_finite() && *s >= 0.0),
                spread: self
                    .cv_percent
                    .filter(|cv| cv.is_finite() && *cv >= 0.0)
                    .unwrap_or_default()
                    / 100.0,
                context: SpeedContext {
                    requested_precision: self.requested_precision.clone(),
                    ..SpeedContext::current(engine, "")
                },
                cold: None,
            },
            source,
        })
    }
}
