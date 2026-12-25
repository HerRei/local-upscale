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
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub catalog_revision: Option<String>,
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
            catalog_revision: None,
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

pub const ARCH_PREFIX: &str = "arch-";

pub fn model_digest(catalog: &CatalogManifest, model_id: &str) -> Option<String> {
    fn is_sha256(digest: &str) -> bool {
        digest.len() == 64 && digest.bytes().all(|byte| byte.is_ascii_hexdigit())
    }

    if let Some(profile_id) = model_id.strip_prefix(ARCH_PREFIX) {
        if profile_id.is_empty() {
            return None;
        }
        return catalog
            .models
            .iter()
            .find(|m| m.bench_profile == profile_id && is_sha256(&m.bench_profile_digest))
            .map(|m| m.bench_profile_digest.to_ascii_lowercase());
    }

    if let Some(model) = catalog
        .models
        .iter()
        .chain(&catalog.step_downloads)
        .find(|m| m.model_id == model_id)
    {
        return is_sha256(&model.sha256).then(|| model.sha256.to_ascii_lowercase());
    }
    let bundle = crate::catalog::bundles(catalog).find(|m| m.model_id == model_id)?;
    if bundle.files.is_empty() || bundle.files.iter().any(|file| !is_sha256(&file.sha256)) {
        return None;
    }
    // Keep in sync with bundle_digest in model_catalog.py and the worker protocol.
    let mut digests: Vec<_> = bundle
        .files
        .iter()
        .map(|file| file.sha256.to_ascii_lowercase())
        .collect();
    digests.sort_unstable();
    digest_json(&digests)
}

fn digest_json(value: &impl Serialize) -> Option<String> {
    Some(
        Sha256::digest(serde_json::to_vec(value).ok()?)
            .iter()
            .map(|byte| format!("{byte:02x}"))
            .collect(),
    )
}

pub(crate) fn estimate_checkpoint_matches(catalog: &CatalogManifest, key: &SpeedKey) -> bool {
    let Some(digest) = model_digest(catalog, &key.model_id) else {
        return false;
    };
    if key.model_sha256 == digest {
        return true;
    }
    // Estimates saved before benchmark identities used an array of (role, digest) pairs.
    let Some(bundle) = crate::catalog::bundles(catalog).find(|m| m.model_id == key.model_id) else {
        return false;
    };
    let mut files: Vec<_> = bundle
        .files
        .iter()
        .map(|file| (&file.role, &file.sha256))
        .collect();
    files.sort_unstable();
    digest_json(&files).as_ref() == Some(&key.model_sha256)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn kandinsky_bundle_digest_matches_the_engine_and_ignores_file_order() {
        let mut catalog = crate::catalog::bundled_catalog().unwrap();
        let model_id = "kandinsky_imagesr_2_q8";
        let expected = "404eb3855947839a6fba2b0db821648eebdfb7bcd92b92fca8a1bfb8a3972b97";
        assert_eq!(model_digest(&catalog, model_id).as_deref(), Some(expected));
        catalog
            .photo_models
            .iter_mut()
            .find(|bundle| bundle.model_id == model_id)
            .unwrap()
            .files
            .reverse();
        assert_eq!(model_digest(&catalog, model_id).as_deref(), Some(expected));
    }

    #[test]
    fn old_bundle_digests_still_match_local_estimates() {
        let mut catalog = crate::catalog::bundled_catalog().unwrap();
        let row = ModelSpeedMeasurement {
            model_id: "kandinsky_imagesr_2_q8".into(),
            model_sha256: Some(
                "51705b08f9af14f1815d3d95a31f5bcfecb599eae45efddb17a1208f61c4f9b1".into(),
            ),
            ..Default::default()
        };
        let key = SpeedKey {
            model_id: row.model_id.clone(),
            model_sha256: row.model_sha256.clone().unwrap(),
            device: "mps".into(),
            backend: "mps".into(),
            precision: "float32".into(),
            tile: 0,
            halo: 0,
            unit: "tile1024_x4".into(),
        };
        assert!(estimate_checkpoint_matches(&catalog, &key));
        assert!(row.verified_digest(&catalog).is_none());
        catalog
            .photo_models
            .iter_mut()
            .find(|bundle| bundle.model_id == row.model_id)
            .unwrap()
            .files[0]
            .sha256 = "b".repeat(64);
        assert!(!estimate_checkpoint_matches(&catalog, &key));
    }

    #[test]
    fn bench_v4_arch_model_digest_accepts_matching_profile_and_rejects_invalid() {
        let mut manifest =
            serde_json::to_value(crate::catalog::bundled_catalog().unwrap()).unwrap();
        let digest = "1234567890abcdef".repeat(4);
        for model in manifest["models"].as_array_mut().unwrap() {
            if model["model_id"] == "span_photo_x4" {
                model["bench_profile"] = serde_json::json!("span_48x6_x4");
                model["bench_profile_digest"] = serde_json::json!(digest.to_ascii_uppercase());
            } else if model["model_id"] == "fbcnn_color" {
                model["bench_profile"] = serde_json::json!("bad_hex_profile");
                model["bench_profile_digest"] = serde_json::json!("not-64-hex");
            }
        }
        let catalog: CatalogManifest = serde_json::from_value(manifest).unwrap();
        assert_eq!(
            model_digest(&catalog, "arch-span_48x6_x4").as_deref(),
            Some(digest.as_str())
        );
        assert_eq!(model_digest(&catalog, "arch-bad_hex_profile"), None);
        assert_eq!(model_digest(&catalog, "arch-unknown_profile"), None);
        assert_eq!(model_digest(&catalog, "arch-"), None);

        let key = SpeedKey {
            model_id: "arch-span_48x6_x4".into(),
            model_sha256: digest.clone(),
            device: "mps".into(),
            backend: "mps".into(),
            precision: "float16".into(),
            tile: 256,
            halo: 16,
            unit: "out_mp".into(),
        };
        assert!(estimate_checkpoint_matches(&catalog, &key));

        let measurement = ModelSpeedMeasurement {
            model_id: "arch-span_48x6_x4".into(),
            model_sha256: Some(digest.clone()),
            device: "mps".into(),
            backend: "mps".into(),
            precision: "float16".into(),
            requested_precision: "auto".into(),
            tile: 256,
            halo: 16,
            unit: "out_mp".into(),
            seconds: Some(0.08),
            samples: 4,
            status: "ok".into(),
            ..Default::default()
        };
        assert_eq!(measurement.verified_digest(&catalog), Some(digest.as_str()));
        let mut wrong = measurement.clone();
        wrong.model_sha256 = Some("0".repeat(64));
        assert!(wrong.verified_digest(&catalog).is_none());
    }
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

/// The smallest stage, in output megapixels (a 512 x 512 px result), whose job timing is
/// kept as a speed. Whole-job times still learn from every photo.
pub(crate) const MIN_JOB_SAMPLE_OUT_MP: f64 = 0.25;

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
    // A small photo's stage is mostly fixed cost (loading the tile, starting the model), so
    // its seconds per megapixel say nothing about a real photo: a 1 x 1 px photo measured
    // thousands of times slower and set the time of the next big one (A2-06).
    if timing.unit == "out_mp" && timing.units < MIN_JOB_SAMPLE_OUT_MP {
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
    let requested_precision = request["precision"].as_str().unwrap_or("auto").to_owned();
    let neural_engine =
        device == "neural-engine" || (matches!(device, "mps") && request["neural_engine"] != false);
    if request["safe_memory"] != true {
        if let Ok(mut warm) = state.worker.warm_models.lock() {
            warm.insert((
                model_id.clone(),
                device.to_owned(),
                requested_precision.clone(),
                neural_engine,
            ));
        }
    }
    let engine = lock(&state.engine)?;
    let mut context = SpeedContext::current(
        engine.as_ref(),
        timing.backend_version.as_deref().unwrap_or(""),
    );
    context.requested_precision = requested_precision;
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
    #[serde(skip_serializing_if = "Option::is_none")]
    pub catalog_revision: Option<String>,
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
    pub(crate) fn verified_digest(&self, catalog: &CatalogManifest) -> Option<&str> {
        let measured = self.model_sha256.as_deref()?;
        let expected = model_digest(catalog, &self.model_id)?;
        measured.eq_ignore_ascii_case(&expected).then_some(measured)
    }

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
        let digest = if self.model_sha256.is_none() && source == MeasuredSource::Probe {
            // Standalone probes resolve and verify their own catalog files before timing.
            model_digest(catalog, &self.model_id)?
        } else {
            self.verified_digest(catalog)?.to_ascii_lowercase()
        };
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
                    catalog_revision: self.catalog_revision.clone(),
                    ..SpeedContext::current(engine, "")
                },
                cold: None,
            },
            source,
        })
    }
}
