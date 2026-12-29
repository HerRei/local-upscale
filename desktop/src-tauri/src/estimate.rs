//! C34: one estimate for a saved or proposed job, or the library's reference workload.
use std::{
    collections::{HashMap, HashSet},
    sync::OnceLock,
};

use serde::{Deserialize, Serialize};
use serde_json::{json, Value};

use crate::{
    database::Database,
    error::AppResult,
    speeds::{self, MeasuredSource, SpeedRow},
    state::{lock, AppState},
    types::{CapabilityInfo, CatalogManifest, CatalogModel, DeviceInfo, EngineInfo, MediaItem},
};

#[derive(Clone, Copy, Debug, Deserialize, Eq, Ord, PartialEq, PartialOrd, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum EstimateSource {
    Job,
    Probe,
    Benchmark,
    Arch,
    Anchor,
    Shared,
    Catalog,
}

#[derive(Clone, Copy, Debug, Deserialize, PartialEq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum Stale {
    Age,
    Version,
}

#[derive(Clone, Debug, Deserialize, PartialEq, Serialize)]
pub struct EstimatePart {
    pub model_id: String,
    pub stage: String,
    pub seconds: f64,
    pub source: EstimateSource,
    pub measured_at: Option<u64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub samples: Option<usize>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub stale: Option<Stale>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub anchor_model_id: Option<String>,
    #[serde(skip)]
    work: Option<Work>,
    #[serde(skip)]
    bounds: (f64, f64),
}

#[derive(Clone, Debug, Deserialize, PartialEq, Serialize)]
pub struct Estimate {
    pub seconds: f64,
    pub low: f64,
    pub high: f64,
    pub source: EstimateSource,
    pub measured_at: Option<u64>,
    pub parts: Vec<EstimatePart>,
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub whole_job: bool,
    /// True when this marginal estimate is known to add 0 extra seconds (distinct from `None` = unknown).
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub zero_extra: bool,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub device_name: Option<String>,
    /// A hardware class id from `Estimator::hardware`; the window shows it in the user's language.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub class_name: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub improve: Option<Improve>,
    /// How many jobs this time covers: the files Start would queue, without those it skips.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub jobs: Option<usize>,
}

#[derive(Clone, Debug, Deserialize, PartialEq, Serialize)]
pub struct Improve {
    pub models: usize,
    pub of: usize,
    pub seconds: f64,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub blocked: Option<crate::speed_probe::Block>,
}

/// Result of comparing a proposed estimate against a baseline, explicitly separating
/// positive added time, known zero extra time, and an unavailable/unknown estimate.
#[derive(Clone, Debug, PartialEq)]
pub(crate) enum MarginalEstimate {
    Added(Estimate),
    Zero(Estimate),
    Unknown,
}

#[derive(Deserialize)]
struct SpeedClasses {
    m1_pro_gpu: f64,
    m1_pro_neural_engine: f64,
    m1_pro_model_rates: HashMap<String, f64>,
    apple_generation: HashMap<String, f64>,
    apple_tier: HashMap<String, f64>,
    integrated_gpu: f64,
    discrete_gpu: Vec<(u64, f64)>,
    unknown_gpu: f64,
    cpu: f64,
    fixed_seconds: HashMap<String, f64>,
    relative_overrides: HashMap<String, f64>,
    save_rates: HashMap<String, f64>,
    default_save_rate: f64,
    safe_memory_seconds: f64,
    kandinsky_tile_seconds: f64,
    vosr_tile_seconds: f64,
    /// Recover (Labs), warm seconds per output MP by backend: Tesla T4 9.6-10.4 (CUDA, scaled
    /// by the GPU class against the T4's), Radeon VII 20-22 (ROCm, the RX 9060 XT is not
    /// measured), and M1 Pro 50 (16 GB, lane 441: 1 MP in one pass ~64 s, 12 MP in 35 passes
    /// of 0.5 MP 601 s; 4 MP in six 1.1 MP passes took 420 s, short of memory). Each photo
    /// loads the model again.
    recover_seconds_per_mp: HashMap<String, f64>,
    recover_cuda_reference_ratio: f64,
    recover_load_seconds: f64,
    ordinary_probe_seconds: f64,
    kandinsky_probe_seconds: f64,
}

fn classes() -> &'static SpeedClasses {
    static CLASSES: OnceLock<SpeedClasses> = OnceLock::new();
    CLASSES.get_or_init(|| {
        serde_json::from_str(include_str!("../resources/speed_classes.json"))
            .expect("bundled speed classes")
    })
}

/// How far past the largest measured run a whole-job time may be scaled.
const WHOLE_JOB_STRETCH: f64 = 4.0;

#[derive(Clone)]
pub(crate) struct WorkRun {
    pub key: String,
    pub units: f64,
    pub seconds: f64,
    pub measured_at: u64,
}

pub(crate) struct Estimator<'a> {
    catalog: &'a CatalogManifest,
    capabilities: &'a CapabilityInfo,
    rows: Vec<SpeedRow>,
    runs: HashMap<String, Vec<WorkRun>>,
    context: speeds::SpeedContext,
}

#[derive(Clone, Debug, PartialEq)]
pub(crate) struct Work {
    pub model_id: String,
    pub stage: String,
    pub device: String,
    pub precision: String,
    pub tile: u32,
    pub halo: u32,
    pub neural_engine: bool,
    pub unit: &'static str,
    pub units: f64,
    pub factor: u32,
}

fn text<'a>(value: &'a Value, key: &str, default: &'a str) -> &'a str {
    value[key]
        .as_str()
        .filter(|s| !s.is_empty())
        .unwrap_or(default)
}

/// Seconds of one FLUX.2 klein 4B edit on the CPU route at `edge` px, before this computer has
/// measured one. Measured with real weights on a loaded 24-core Core Ultra 7 270K Plus (24 Dec
/// 2026): Q4_0 at 512 px 96 s on all cores and 175 s on 8 threads, Q8_0 112 s at 512 px and
/// 314 s at 1024 px, 2.8 times the 512 px time: loading and text encoding take about two fifths
/// of a 512 px edit whatever the size, sampling the rest, which grows with the pixels. The seed
/// is the 8-thread time, for the eight-core desktops of PCs without a GPU that can edit.
pub(crate) fn klein_cpu_seconds(model_id: &str, edge: u32) -> f64 {
    let at_512 = if model_id.contains("q8") {
        210.0
    } else {
        180.0
    };
    let area = (f64::from(edge) / 512.0).powi(2);
    at_512 * (0.4 + 0.6 * area)
}

fn integer(value: &Value, key: &str, default: u32) -> u32 {
    value[key]
        .as_u64()
        .and_then(|v| u32::try_from(v).ok())
        .unwrap_or(default)
}

fn mp(width: u32, height: u32) -> f64 {
    f64::from(width) * f64::from(height) / 1e6
}

fn catalog_model<'a>(catalog: &'a CatalogManifest, id: &str) -> Option<&'a CatalogModel> {
    catalog
        .models
        .iter()
        .chain(&catalog.step_downloads)
        .find(|model| model.model_id == id)
}

fn catalog_unit(model: Option<&CatalogModel>) -> &'static str {
    if model.is_some_and(|m| matches!(m.architecture.as_str(), "DDColor" | "BiRefNet")) {
        "run"
    } else {
        "out_mp"
    }
}

/// Whether the engine runs this model on the Neural Engine: Core ML tries the Neural Engine
/// first for it (the catalog's `core_ml_units`), and it does not share the photo's tile
/// statistics (a compiled program cannot take them).
pub(crate) fn supports_neural_engine(model: &CatalogModel) -> bool {
    !model.shared_tile_statistics
        && model
            .core_ml_units
            .first()
            .is_some_and(|unit| unit == NEURAL_ENGINE_UNIT)
}

/// Core ML's compute-unit name for the Neural Engine (coreml_runtime.NEURAL_ENGINE).
pub(crate) const NEURAL_ENGINE_UNIT: &str = "CPU_AND_NE";

/// Whether the engine runs this model through Core ML at all, on the Neural Engine or the GPU.
pub(crate) fn runs_on_core_ml(model: &CatalogModel) -> bool {
    !model.shared_tile_statistics && !model.core_ml_units.is_empty()
}

fn route_neural(model: Option<&CatalogModel>, device: &str, neural: bool) -> bool {
    neural && matches!(device, "mps" | "neural-engine") && model.is_some_and(supports_neural_engine)
}

fn photo_target(data: &Value, media: &MediaItem) -> Option<crate::target_size::TargetPlan> {
    serde_json::from_value::<crate::target_size::TargetBox>(data["target_size"].clone())
        .ok()?
        .plan(media.width, media.height)
        .ok()
}

/// Model work is based on what the job sends, including immutable settings on queued jobs.
pub(crate) fn work_for(catalog: &CatalogManifest, request: &Value, media: &MediaItem) -> Vec<Work> {
    let data = &request["data"];
    let edit = request["type"] == "edit_job_request";
    let video = request["type"] == "video_job_request";
    let device = if edit && crate::editing::request_runs_on_cpu(data) {
        "cpu"
    } else {
        text(data, "device", "cpu")
    };
    let work = |id: &str, stage: &str, unit, units, factor| {
        let model = catalog_model(catalog, id);
        let tile = integer(data, "tile_size", 256).clamp(64, 1024);
        let halo = integer(data, "halo", 0).max(model.map_or(0, |m| m.recommended_halo));
        Work {
            model_id: id.into(),
            stage: stage.into(),
            device: device.into(),
            precision: text(data, "precision", "auto").into(),
            tile,
            halo,
            neural_engine: route_neural(
                model,
                device,
                // Finest never takes the Core ML route (core/speed_modes.py).
                (device == "neural-engine" || data["neural_engine"] != false)
                    && data["speed_mode"] != "finest",
            ),
            unit,
            units,
            factor,
        }
    };
    let id = crate::results::request_model(request).0;
    if edit {
        return (!id.is_empty() && id != crate::editing::CUSTOM_EDIT_MODEL_ID)
            .then(|| work(&id, "edit", "edit", 1.0, 1))
            .into_iter()
            .collect();
    }
    let mut stages = Vec::new();
    let scaled = integer(data, "output_scale", 1).max(1);
    let video_start = data["start_frame"]
        .as_u64()
        .unwrap_or(0)
        .min(media.frame_count);
    let video_end = data["end_frame"]
        .as_u64()
        .map_or(media.frame_count, |frame| {
            frame.saturating_add(1).min(media.frame_count)
        });
    let frames = if video {
        video_end.saturating_sub(video_start) as f64
    } else {
        1.0
    };
    let input_mp = mp(media.width, media.height);
    if input_mp <= 0.0 || frames <= 0.0 {
        return stages;
    }
    let target = (!video).then(|| photo_target(data, media)).flatten();
    let factor = target.as_ref().map_or(scaled, |plan| plan.model_scale);
    let resample_only = target.as_ref().is_some_and(|plan| plan.resample_only);
    let photo_bundle = data.as_object().and_then(|data| {
        crate::queue_timing::photo_bundle_factor(data, target.as_ref().map(|plan| plan.model_scale))
    });
    let recover = data.as_object().and_then(|data| {
        let model_scale = target.as_ref().map(|plan| plan.model_scale);
        crate::queue_timing::recover_factor(data, model_scale)
            .or_else(|| crate::queue_timing::steppe_factor(data, model_scale))
    });
    if let Some(recover_factor) = recover.filter(|_| !video && !resample_only) {
        // Recover runs its own passes over the whole result: the work is its megapixels.
        stages.push(work(
            &id,
            "upscale",
            "out_mp",
            input_mp * f64::from(recover_factor).powi(2),
            recover_factor,
        ));
    } else if let Some(bundle_factor) = photo_bundle.filter(|_| !video && !resample_only) {
        stages.push(work(
            &id,
            "upscale",
            "tile1024",
            crate::queue_timing::photo_bundle_tiles(media.width, media.height, bundle_factor)
                as f64,
            bundle_factor,
        ));
    } else if video && text(data, "model_kind", "spandrel_image") != "spandrel_image" {
        if scaled > 1 || integer(data, "target_resolution", 0) > 0 {
            stages.push(work(
                text(data, "video_model_id", &id),
                "upscale",
                "frame",
                frames,
                scaled,
            ));
        }
    } else {
        let mut current_mp = input_mp;
        if let Some(pipeline) = data["stages"].as_array() {
            for stage in pipeline {
                let kind = text(stage, "kind", "step");
                if matches!(kind, "upscale" | "face_restore") && (factor == 1 || resample_only) {
                    continue;
                }
                let model_id = text(stage, "model_id", "");
                if kind == "upscale" {
                    let scale =
                        catalog_model(catalog, model_id).map_or(factor, |m| m.native_scale.max(1));
                    current_mp *= f64::from(scale).powi(2);
                }
                let unit = catalog_unit(catalog_model(catalog, model_id));
                let units = if unit == "run" {
                    frames
                } else {
                    current_mp * frames
                };
                stages.push(work(
                    model_id,
                    text(stage, "step", text(stage, "fix", kind)),
                    unit,
                    units,
                    factor,
                ));
            }
        } else if !resample_only && (!id.is_empty() || !text(data, "model_path", "").is_empty()) {
            let scale = catalog_model(catalog, &id).map_or(factor, |m| m.native_scale.max(1));
            let unit = catalog_unit(catalog_model(catalog, &id));
            let units = if unit == "run" {
                frames
            } else {
                input_mp * frames * f64::from(scale).powi(2)
            };
            stages.push(work(
                &id,
                if factor == 1 { "restore" } else { "upscale" },
                unit,
                units,
                factor,
            ));
        }
    }
    if video {
        let interpolation = text(data, "interpolation_model_id", "");
        let mode = text(data, "interpolation", "");
        let added = match mode {
            "x2" => frames - 1.0,
            "x4" => (frames - 1.0) * 3.0,
            "fps60" if media.fps > 0.0 => frames * (60.0 / media.fps - 1.0),
            "fps120" if media.fps > 0.0 => frames * (120.0 / media.fps - 1.0),
            _ => 0.0,
        };
        if !interpolation.is_empty() && added > 0.0 {
            stages.push(work(interpolation, "interpolate", "frame", added, 1));
        }
    }
    stages
}

fn source_rank(row: &SpeedRow) -> u8 {
    match row.source {
        MeasuredSource::Job if row.samples >= 2 => 0,
        MeasuredSource::Probe | MeasuredSource::Benchmark => 1,
        MeasuredSource::Job => 2,
    }
}

fn part_rank(part: &EstimatePart) -> u8 {
    match part.source {
        EstimateSource::Job if part.samples.unwrap_or(2) >= 2 => 0,
        EstimateSource::Probe | EstimateSource::Benchmark => 1,
        EstimateSource::Job => 2,
        EstimateSource::Arch => 3,
        EstimateSource::Anchor => 4,
        EstimateSource::Shared => 5,
        EstimateSource::Catalog => 6,
    }
}

impl Estimate {
    pub(crate) fn rough(stage: &str, seconds: f64) -> Self {
        Self::from_part(
            EstimatePart {
                model_id: String::new(),
                stage: stage.into(),
                seconds,
                source: EstimateSource::Catalog,
                measured_at: None,
                samples: None,
                stale: None,
                anchor_model_id: None,
                work: None,
                bounds: (0.0, 0.0),
            },
            0.0,
            None,
            None,
        )
    }

    fn from_part(
        mut part: EstimatePart,
        spread: f64,
        class_name: Option<String>,
        device_name: Option<String>,
    ) -> Self {
        let (low, high) = if part.source == EstimateSource::Catalog {
            (part.seconds * 0.5, part.seconds * 2.0)
        } else {
            (
                part.seconds * (1.0 - spread).max(0.0),
                part.seconds * (1.0 + spread),
            )
        };
        part.bounds = (low, high);
        Self {
            seconds: part.seconds,
            low,
            high,
            source: part.source,
            measured_at: part.measured_at,
            parts: vec![part],
            whole_job: false,
            zero_extra: false,
            device_name,
            class_name,
            improve: None,
            jobs: None,
        }
    }

    pub(crate) fn sum(items: impl IntoIterator<Item = Self>) -> Option<Self> {
        let mut items = items.into_iter();
        let mut result = items.next()?;
        for next in items {
            result.seconds += next.seconds;
            result.low += next.low;
            result.high += next.high;
            result.whole_job &= next.whole_job;
            if result.device_name != next.device_name {
                result.device_name = None;
            }
            if next.class_name.is_some() {
                result.class_name = next.class_name;
            }
            result.parts.extend(next.parts);
        }
        let weakest = result
            .parts
            .iter()
            .max_by_key(|part| (part_rank(part), std::cmp::Reverse(part.measured_at)))?;
        result.source = weakest.source;
        result.measured_at = weakest.measured_at;
        Some(result)
    }

    pub(crate) fn marginal_after(mut self, before: Option<Self>) -> MarginalEstimate {
        if !self.seconds.is_finite() || !self.low.is_finite() || !self.high.is_finite() {
            return MarginalEstimate::Unknown;
        }
        let Some(mut before) = before else {
            if self.seconds <= 0.0 {
                self.seconds = 0.0;
                self.low = 0.0;
                self.high = 0.0;
                self.whole_job = false;
                self.zero_extra = true;
                self.parts.clear();
                return MarginalEstimate::Zero(self);
            }
            return MarginalEstimate::Added(self);
        };
        if !before.seconds.is_finite() || !before.low.is_finite() || !before.high.is_finite() {
            return MarginalEstimate::Unknown;
        }
        let delta = self.seconds - before.seconds;
        if !delta.is_finite() {
            return MarginalEstimate::Unknown;
        }
        if delta <= 0.0 {
            if let Some((weakest, class_name)) = self
                .parts
                .iter()
                .map(|part| (part, &self.class_name))
                .chain(before.parts.iter().map(|part| (part, &before.class_name)))
                .max_by_key(|(part, _)| (part_rank(part), std::cmp::Reverse(part.measured_at)))
            {
                self.source = weakest.source;
                self.measured_at = weakest.measured_at;
                self.class_name = class_name.clone();
            }
            self.seconds = 0.0;
            self.low = 0.0;
            self.high = 0.0;
            self.whole_job = false;
            self.zero_extra = true;
            self.parts.clear();
            return MarginalEstimate::Zero(self);
        }
        self.seconds = delta;
        // The range of an identical stage cancels along with its point estimate.
        let mut common_spread = 0.0;
        self.parts.retain(|part| {
            if part.work.is_some() {
                if let Some(index) = before.parts.iter().position(|prior| prior == part) {
                    before.parts.remove(index);
                    common_spread += part.bounds.1 - part.bounds.0;
                    return false;
                }
            }
            true
        });
        self.low = (self.low - before.high + common_spread).clamp(0.0, self.seconds);
        self.high = (self.high - before.low - common_spread).max(self.seconds);
        if !self.low.is_finite() || !self.high.is_finite() {
            return MarginalEstimate::Unknown;
        }
        self.whole_job = false;
        self.zero_extra = false;
        if let Some((weakest, class_name)) = self
            .parts
            .iter()
            .map(|part| (part, &self.class_name))
            .chain(before.parts.iter().map(|part| (part, &before.class_name)))
            .max_by_key(|(part, _)| (part_rank(part), std::cmp::Reverse(part.measured_at)))
        {
            self.source = weakest.source;
            self.measured_at = weakest.measured_at;
            self.class_name = class_name.clone();
        }
        MarginalEstimate::Added(self)
    }

    pub(crate) fn added_after(self, before: Option<Self>) -> Option<Self> {
        match self.marginal_after(before) {
            MarginalEstimate::Added(estimate) | MarginalEstimate::Zero(estimate) => Some(estimate),
            MarginalEstimate::Unknown => None,
        }
    }

    fn add_overhead(&mut self, seconds: f64) {
        self.seconds += seconds;
        self.low += seconds;
        self.high += seconds;
    }
}

impl<'a> Estimator<'a> {
    pub(crate) fn new(
        db: &Database,
        catalog: &'a CatalogManifest,
        capabilities: &'a CapabilityInfo,
        engine: Option<&EngineInfo>,
        history: bool,
    ) -> AppResult<Self> {
        let mut runs: HashMap<String, Vec<WorkRun>> = HashMap::new();
        if history {
            for run in db.completed_runs()? {
                let same = runs.entry(run.key.clone()).or_default();
                if same.len() < 5 {
                    same.push(run);
                }
            }
        }
        Ok(Self {
            catalog,
            capabilities,
            rows: db.speed_rows()?,
            runs,
            context: speeds::SpeedContext::current(engine, ""),
        })
    }

    fn device(&self, work: &Work) -> Option<&DeviceInfo> {
        let id = if work.device == "neural-engine" {
            "mps"
        } else {
            &work.device
        };
        self.capabilities.devices.iter().find(|d| d.id == id)
    }

    fn device_name(&self, work: &Work) -> Option<String> {
        if work.neural_engine {
            return Some("Neural Engine".into());
        }
        self.device(work)
            .map(|d| d.name.clone())
            .or_else(|| (!work.device.is_empty()).then(|| work.device.clone()))
    }

    /// The hardware class a rough estimate scales from, as a stable id the window translates
    /// (`cpu`, `apple_m1_pro`, `integrated_gpu`, `discrete_gpu`), and its speed ratio.
    fn hardware(&self, work: &Work) -> (String, f64) {
        let class = classes();
        let dev = self.device(work);
        let kind = dev.map_or(work.device.as_str(), |d| d.device_type.as_str());
        if kind == "cpu" {
            return ("cpu".into(), class.cpu);
        }
        if matches!(kind, "mps" | "neural-engine") {
            let name = dev
                .and_then(|d| d.chip.as_deref().filter(|chip| !chip.trim().is_empty()))
                .or_else(|| dev.map(|d| d.name.as_str()))
                .unwrap_or("")
                .to_ascii_lowercase();
            let words: Vec<&str> = name.split_ascii_whitespace().collect();
            let generation = words
                .iter()
                .find_map(|word| class.apple_generation.get(*word))
                .copied()
                .unwrap_or(1.0);
            let tier = words
                .iter()
                .find_map(|word| class.apple_tier.get(*word))
                .copied()
                .unwrap_or(if dev.is_some() {
                    class.apple_tier["base"]
                } else {
                    1.0
                });
            return ("apple_m1_pro".into(), generation * tier);
        }
        if dev.is_some_and(|d| d.is_integrated) {
            return ("integrated_gpu".into(), class.integrated_gpu);
        }
        let gb = dev.map_or(0, |d| d.total_memory >> 30);
        let ratio = class
            .discrete_gpu
            .iter()
            .find(|(minimum, _)| gb >= *minimum)
            .map_or(class.unknown_gpu, |(_, ratio)| *ratio);
        ("discrete_gpu".into(), ratio)
    }

    fn relative(&self, id: &str) -> Option<f64> {
        catalog_model(self.catalog, id)
            .map(|m| m.relative_time)
            .filter(|v| *v > 0.0)
            .or_else(|| classes().relative_overrides.get(id).copied())
    }

    fn rate_guess(&self, work: &Work, request: &Value, ratio: f64) -> f64 {
        let id = &work.model_id;
        let class = classes();
        let base = match work.unit {
            "tile1024" if id == crate::catalog::VOSR_MODEL_ID => class.vosr_tile_seconds,
            "tile1024" => class.kandinsky_tile_seconds,
            "run" => class.fixed_seconds.get(id).copied().unwrap_or(1.0),
            "frame" if work.stage == "interpolate" => 0.38,
            // Live ×2: 34 ms per 720p frame on an M1 Pro Neural Engine, 41 ms in the stream.
            "frame" if id == "localsr_live_x2_v1" => 0.05,
            "frame" if id.contains("flashvsr") => 42.0,
            "frame" if id.contains("7b") => {
                if id.contains("q4") {
                    68.0
                } else {
                    82.0
                }
            }
            "frame" if id.contains("3b") => {
                if id.contains("q4") {
                    36.0
                } else {
                    44.0
                }
            }
            "frame" => 38.0,
            // FLUX.2 klein 4B on the CPU route (a PC with no GPU that can edit).
            "edit" if work.device == "cpu" && id.contains("flux2_klein") => {
                return klein_cpu_seconds(id, integer(request, "max_dimension", 512));
            }
            "edit" if work.device == "cpu" => return 90.0,
            "edit" if id.contains("qwen") => {
                let steps = integer(request, "steps", 40);
                let quant = if id.contains("q8") {
                    1.35
                } else if id.contains("q5") || id.contains("q6") {
                    1.2
                } else if id.contains("q4") {
                    1.05
                } else {
                    0.95
                };
                let seconds_per_step = if request["speed"] == "lightning" {
                    210.0 / 4.0
                } else {
                    620.0 / 40.0
                };
                seconds_per_step * f64::from(steps) * quant
            }
            "edit" if id.contains("flux2") => {
                if id.contains("q8") {
                    95.0
                } else {
                    65.0
                }
            }
            "edit" if id.contains("flux3") => {
                if id.contains("q8") {
                    190.0
                } else {
                    140.0
                }
            }
            "edit" => 120.0,
            _ if work.stage == "dereflect" => {
                // The legacy reference is one 12 MP restoration.
                (if id.contains("q4") {
                    125.0
                } else if id.contains("q3") {
                    105.0
                } else {
                    85.0
                }) / 12.0
            }
            _ if id == crate::catalog::RECOVER_MODEL_ID => {
                return self.recover_rate(work, ratio);
            }
            _ if id.is_empty() => 0.10,
            _ => {
                let base = if work.neural_engine {
                    class.m1_pro_neural_engine
                } else {
                    class.m1_pro_gpu
                };
                if !work.neural_engine {
                    if let Some(rate) = class.m1_pro_model_rates.get(id) {
                        return rate * ratio;
                    }
                }
                let relative = self
                    .relative(id)
                    .or_else(|| catalog_model(self.catalog, id).map(|m| m.time_factor))
                    .filter(|v| *v > 0.0)
                    .unwrap_or(1.0);
                base * relative
            }
        };
        base * ratio
    }

    /// Recover's seconds per output MP on this device, its model load spread over the photo.
    fn recover_rate(&self, work: &Work, ratio: f64) -> f64 {
        let class = classes();
        let kind = self
            .device(work)
            .map_or(work.device.as_str(), |d| d.device_type.as_str());
        let rate = |key: &str| {
            class
                .recover_seconds_per_mp
                .get(key)
                .copied()
                .unwrap_or(50.0)
        };
        let per_mp = match kind {
            "rocm" => rate("rocm"),
            "cuda" => rate("cuda") * ratio / class.recover_cuda_reference_ratio,
            _ => rate("mps") * ratio,
        };
        per_mp + class.recover_load_seconds / work.units.max(0.01)
    }

    fn fits_row(&self, row: &SpeedRow, work: &Work) -> bool {
        let key = &row.key;
        let same_device = key.device == work.device
            || (work.neural_engine
                && matches!(key.device.as_str(), "mps" | "neural-engine")
                && matches!(work.device.as_str(), "mps" | "neural-engine"));
        let requested = work.precision.as_str();
        let resolved = match (requested, work.device.as_str()) {
            (_, "cpu") => "fp32",
            ("auto", "mps")
                if !work.neural_engine
                    && catalog_model(self.catalog, &key.model_id).is_some_and(|m| {
                        matches!(
                            m.architecture.as_str(),
                            "SPAN" | "ESRGAN" | "RealESRGAN" | "PULSE"
                        )
                    })
                    && self.device(work).is_some_and(|d| d.supports_fp16) =>
            {
                "fp16"
            }
            ("auto", _) => "fp32",
            (precision, _) => precision,
        };
        let precision = match key.precision.as_str() {
            "float32" => "fp32",
            "float16" => "fp16",
            "bfloat16" => "bf16",
            other => other,
        };
        let neural = speeds::is_neural_engine(&key.backend);
        let expected = speeds::backend_for_device(&work.device);
        let backend = speeds::backend_for_device(&key.backend);
        same_device
            && key.unit == speeds::speed_unit(work.unit, work.factor)
            && neural == work.neural_engine
            && (neural
                || backend == expected
                || self.device(work).is_some_and(|d| d.device_type == backend))
            && (precision == resolved
                || precision == requested
                || precision.is_empty()
                || (requested == "auto"
                    && (work.unit == "tile1024"
                        || self.device(work).is_none()
                        || (work.device != "cpu"
                            && row.context.requested_precision == "auto"
                            && matches!(precision, "fp32" | "fp16" | "bf16")))))
            && speeds::estimate_checkpoint_matches(self.catalog, key)
    }

    fn row_stale(&self, row: &SpeedRow) -> Option<Stale> {
        if !row.context.engine_version.is_empty()
            && !self.context.engine_version.is_empty()
            && row.context.engine_version != self.context.engine_version
        {
            Some(Stale::Version)
        } else if row.measured_at > 0
            && speeds::now().saturating_sub(row.measured_at) > 120 * 86_400
        {
            Some(Stale::Age)
        } else {
            None
        }
    }

    fn measured(&self, work: &Work, anchor: bool) -> Option<&SpeedRow> {
        self.rows
            .iter()
            .filter(|row| {
                self.fits_row(row, work)
                    && if anchor {
                        row.key.model_id != work.model_id
                            && self.relative(&row.key.model_id).is_some()
                    } else {
                        row.key.model_id == work.model_id
                    }
            })
            .min_by(|a, b| {
                let distance = |row: &SpeedRow| {
                    if anchor {
                        (self.relative(&work.model_id).unwrap_or_default()
                            - self.relative(&row.key.model_id).unwrap_or_default())
                        .abs()
                    } else {
                        0.0
                    }
                };
                (self.row_stale(a).is_some(), source_rank(a))
                    .cmp(&(self.row_stale(b).is_some(), source_rank(b)))
                    .then_with(|| distance(a).total_cmp(&distance(b)))
                    .then_with(|| b.measured_at.cmp(&a.measured_at))
                    .then_with(|| {
                        a.key
                            .tile
                            .abs_diff(work.tile)
                            .cmp(&b.key.tile.abs_diff(work.tile))
                    })
            })
    }

    fn arch(&self, work: &Work) -> Option<&SpeedRow> {
        let profile = catalog_model(self.catalog, &work.model_id)
            .map(|m| m.bench_profile.as_str())
            .filter(|pid| !pid.is_empty())?;
        let arch_id = format!("{}{profile}", speeds::ARCH_PREFIX);
        self.rows
            .iter()
            .filter(|row| row.key.model_id == arch_id && self.fits_row(row, work))
            .min_by(|a, b| {
                (self.row_stale(a).is_some(), source_rank(a))
                    .cmp(&(self.row_stale(b).is_some(), source_rank(b)))
                    .then_with(|| b.measured_at.cmp(&a.measured_at))
                    .then_with(|| {
                        a.key
                            .tile
                            .abs_diff(work.tile)
                            .cmp(&b.key.tile.abs_diff(work.tile))
                    })
            })
    }

    fn model(&self, work: &Work, request: &Value) -> (Estimate, Option<f64>) {
        let mut part = EstimatePart {
            model_id: work.model_id.clone(),
            stage: work.stage.clone(),
            seconds: 0.0,
            source: EstimateSource::Catalog,
            measured_at: None,
            samples: None,
            stale: None,
            anchor_model_id: None,
            work: Some(work.clone()),
            bounds: (0.0, 0.0),
        };
        let direct = self.measured(work, false);
        let arch = if direct.is_none() {
            self.arch(work)
        } else {
            None
        };
        let anchor = direct.is_none()
            && arch.is_none()
            && work.unit == "out_mp"
            && self.relative(&work.model_id).is_some();
        let from = direct
            .or(arch)
            .or_else(|| anchor.then(|| self.measured(work, true)).flatten());
        let mut spread = 0.0;
        let mut class_name = None;
        if let Some(row) = from {
            let overhead = |tile: u32, halo: u32| {
                (1.0 + 2.0 * f64::from(halo) / f64::from(tile.max(1))).powi(2)
            };
            let scale = if row.key.tile == 0 || work.unit != "out_mp" || work.tile == 0 {
                1.0
            } else {
                overhead(work.tile, work.halo) / overhead(row.key.tile, row.key.halo)
            };
            part.seconds = row.seconds * work.units * scale;
            part.measured_at = (row.measured_at > 0).then_some(row.measured_at);
            part.stale = self.row_stale(row);
            if let Some(row) = direct {
                part.source = match row.source {
                    MeasuredSource::Job => {
                        part.samples = Some(row.samples);
                        EstimateSource::Job
                    }
                    MeasuredSource::Probe => EstimateSource::Probe,
                    MeasuredSource::Benchmark => EstimateSource::Benchmark,
                };
                spread = row.spread;
            } else if arch.is_some() {
                part.source = EstimateSource::Arch;
                spread = row.spread.max(0.15);
            } else if let (Some(target), Some(reference)) = (
                self.relative(&work.model_id),
                self.relative(&row.key.model_id),
            ) {
                part.seconds *= target / reference;
                part.source = EstimateSource::Anchor;
                part.anchor_model_id = Some(row.key.model_id.clone());
                spread = row.spread.max(0.5);
            }
        } else {
            let (name, ratio) = self.hardware(work);
            part.seconds = self.rate_guess(work, request, ratio) * work.units;
            class_name = Some(name);
        }
        (
            Estimate::from_part(part, spread, class_name, self.device_name(work)),
            direct.and_then(|row| row.load_seconds),
        )
    }

    fn whole_job(&self, request: &Value, media: &MediaItem) -> Option<Estimate> {
        let (key, units) = crate::queue_timing::work_profile_of(
            request.clone(),
            media.width,
            media.height,
            media.frame_count,
            &media.hdr_format,
        );
        let runs = self.runs.get(&key)?;
        // Runs of much less work are mostly fixed cost: their rate would multiply that cost by
        // the size of this photo (A2-06). The stage rates answer for it instead.
        let largest = runs.iter().map(|r| r.units).fold(0.0, f64::max);
        if units > largest * WHOLE_JOB_STRETCH {
            return None;
        }
        let samples: Vec<_> = runs.iter().map(|r| (r.units, r.seconds)).collect();
        let (rate, spread) = crate::queue_timing::typical_rate_and_spread(&samples)?;
        let seconds = rate * units;
        if seconds <= 0.0 || !(seconds * (1.0 + spread)).is_finite() {
            return None;
        }
        let at = runs[0].measured_at;
        let device = text(&request["data"], "device", "cpu");
        let device_name = self
            .capabilities
            .devices
            .iter()
            .find(|d| d.id == device)
            .map(|d| d.name.clone());
        let part = EstimatePart {
            model_id: crate::results::request_model(request).0,
            stage: "job".into(),
            seconds,
            source: EstimateSource::Job,
            measured_at: Some(at),
            samples: Some(runs.len()),
            stale: (speeds::now().saturating_sub(at) > 120 * 86_400).then_some(Stale::Age),
            anchor_model_id: None,
            work: None,
            bounds: (0.0, 0.0),
        };
        let mut estimate = Estimate::from_part(part, spread, None, device_name);
        estimate.whole_job = true;
        Some(estimate)
    }

    pub(crate) fn job(
        &self,
        request: &Value,
        media: &MediaItem,
        loaded: &mut HashSet<(String, String, String, bool)>,
    ) -> Option<Estimate> {
        let whole = self.whole_job(request, media);
        if whole
            .as_ref()
            .is_some_and(|estimate| estimate.parts[0].stale.is_none())
        {
            return whole;
        }
        let data = &request["data"];
        if request["type"] == "video_job_request"
            && data["audio_denoise"] == true
            && data["fps"].is_null()
            && data["slow_motion"] != true
            && media.has_audio
        {
            // The engine denoises the source track before trimming. There is no stage rate for it.
            return whole;
        }
        let works = work_for(self.catalog, request, media);
        // Keep an old whole-job measurement until every stage has a fresh, direct rate.
        if whole.is_some()
            && (works.is_empty()
                || !works.iter().all(|work| {
                    self.measured(work, false)
                        .is_some_and(|row| source_rank(row) < 2 && self.row_stale(row).is_none())
                }))
        {
            return whole;
        }
        let save = (request["type"] == "job_request").then(|| {
            let target = photo_target(data, media);
            let scale = f64::from(integer(data, "output_scale", 1).max(1));
            let out_mp = target.map_or_else(
                || mp(media.width, media.height) * scale * scale,
                |plan| mp(plan.width, plan.height),
            );
            photo_save_overhead(
                text(data, "output_format", "png"),
                integer(data, "output_bit_depth", 8) as u8,
                out_mp,
            )
        });
        let safe = data["safe_memory"] == true;
        self.stage_job_estimate(
            works,
            data,
            save,
            safe && request["type"] == "job_request",
            loaded,
        )
    }

    /// Shared stage-level job estimate helper used by both whole-job Start (`job`) and
    /// open-photo library per-model estimates (`model_times_for`) so their calculations align.
    fn stage_job_estimate(
        &self,
        works: Vec<Work>,
        request_data: &Value,
        save_seconds: Option<f64>,
        safe_memory_overhead: bool,
        loaded: &mut HashSet<(String, String, String, bool)>,
    ) -> Option<Estimate> {
        let safe = request_data["safe_memory"] == true || safe_memory_overhead;
        let mut parts = Vec::new();
        for work in works {
            let (mut estimate, load) = self.model(&work, request_data);
            if let Some(seconds) = load {
                if safe
                    || loaded.insert((
                        work.model_id,
                        work.device,
                        work.precision,
                        work.neural_engine,
                    ))
                {
                    estimate.add_overhead(seconds);
                }
            }
            parts.push(estimate);
        }
        let mut result = Estimate::sum(parts).or_else(|| {
            save_seconds.filter(|s| *s > 0.0).map(|seconds| {
                Estimate::from_part(
                    EstimatePart {
                        model_id: String::new(),
                        stage: "save".into(),
                        seconds,
                        source: EstimateSource::Catalog,
                        measured_at: None,
                        samples: None,
                        stale: None,
                        anchor_model_id: None,
                        work: None,
                        bounds: (0.0, 0.0),
                    },
                    0.0,
                    None,
                    None,
                )
            })
        })?;
        if result.parts[0].stage != "save" {
            result.add_overhead(save_seconds.unwrap_or_default());
        }
        if safe_memory_overhead {
            result.add_overhead(classes().safe_memory_seconds);
        }
        Some(result)
    }
}

/// Estimated save overhead in seconds for an output image of `out_mp` megapixels.
fn photo_save_overhead(output_format: &str, bit_depth: u8, out_mp: f64) -> f64 {
    let key = format!("{output_format}{bit_depth}");
    classes()
        .save_rates
        .get(&key)
        .copied()
        .unwrap_or(classes().default_save_rate)
        * out_mp
}

pub(crate) fn probe_duration(work: &Work) -> f64 {
    if work.unit == "tile1024" {
        classes().kandinsky_probe_seconds
    } else {
        classes().ordinary_probe_seconds
    }
}

pub(crate) fn improve_for(
    estimate: &mut Estimate,
    catalog: &CatalogManifest,
    works: Vec<Work>,
    blocked: Option<crate::speed_probe::Block>,
) {
    if !estimate
        .parts
        .iter()
        .any(|part| part.stale.is_some() || part_rank(part) >= 2)
    {
        return;
    }
    let work = crate::speed_probe::unique_work(works);
    let mut models = 0;
    let mut seconds = 0.0;
    for item in &work {
        if crate::speed_probe::request_item(catalog, item).is_some() {
            models += 1;
            seconds += probe_duration(item);
        }
    }
    if models > 0 {
        estimate.improve = Some(Improve {
            models,
            of: work.len(),
            seconds,
            blocked,
        });
    }
}

pub(crate) fn for_jobs(
    state: &AppState,
    items: &[(Value, &MediaItem)],
    queued: bool,
) -> AppResult<Option<Estimate>> {
    let catalog = lock(&state.catalog)?.clone();
    let capabilities = lock(&state.capabilities)?.clone();
    let engine = lock(&state.engine)?.clone();
    let db = lock(&state.database)?;
    let estimator = Estimator::new(&db, &catalog, &capabilities, engine.as_ref(), true)?;
    let mut loaded = lock(&state.worker.warm_models)?.clone();
    let Some(parts) = items
        .iter()
        .map(|(request, media)| estimator.job(request, media, &mut loaded))
        .collect::<Option<Vec<_>>>()
    else {
        return Ok(None);
    };
    let Some(mut estimate) = Estimate::sum(parts) else {
        return Ok(None);
    };
    estimate.jobs = Some(items.len());
    drop(db);
    let blocked = if queued {
        Some(crate::speed_probe::Block::QueueBusy)
    } else {
        crate::speed_probe::blocked(state)?
    };
    improve_for(
        &mut estimate,
        &catalog,
        items
            .iter()
            .flat_map(|(request, media)| work_for(&catalog, request, media))
            .collect(),
        blocked,
    );
    Ok(Some(estimate))
}

#[derive(Serialize)]
pub struct ModelTime {
    pub model_id: String,
    pub estimate: Option<Estimate>,
}

#[tauri::command]
pub fn model_times(
    state: tauri::State<'_, std::sync::Arc<AppState>>,
    device: String,
    media_id: Option<String>,
) -> AppResult<Vec<ModelTime>> {
    model_times_for(&state, device, media_id, None)
}

pub(crate) fn reference_work(
    catalog: &CatalogManifest,
    settings: &crate::types::UiSettings,
    id: &str,
    device: &str,
    photo: Option<&MediaItem>,
    neural_override: Option<bool>,
) -> Work {
    let model = catalog_model(catalog, id);
    let (factor, stage, unit) = if let Some(model) = model {
        let scale = model.native_scale.max(1);
        (
            scale,
            if scale > 1 { "upscale" } else { "restore" },
            catalog_unit(Some(model)),
        )
    } else if id == crate::catalog::RECOVER_MODEL_ID || crate::catalog::is_steppe_id(id) {
        (4, "upscale", "out_mp")
    } else if crate::catalog::photo_model(catalog, id).is_some() {
        (4, "upscale", "tile1024")
    } else if catalog.video_models.iter().any(|m| m.model_id == id) {
        (1, "upscale", "frame")
    } else if catalog
        .interpolation_models
        .iter()
        .any(|m| m.model_id == id)
    {
        (1, "interpolate", "frame")
    } else {
        (1, "restore", "out_mp")
    };
    let (width, height) = photo.filter(|m| m.width > 0 && m.height > 0).map_or(
        if factor > 1 {
            (1000, 1000)
        } else {
            (4000, 3000)
        },
        |m| (m.width, m.height),
    );
    let units = match unit {
        "out_mp" => mp(width, height) * f64::from(factor).powi(2),
        "tile1024" => crate::queue_timing::photo_bundle_tiles(width, height, factor) as f64,
        _ => 1.0,
    };
    Work {
        model_id: id.into(),
        stage: stage.into(),
        device: device.into(),
        precision: settings.precision.clone(),
        tile: settings.tile_size.clamp(64, 1024),
        halo: settings.halo.max(model.map_or(0, |m| m.recommended_halo)),
        neural_engine: route_neural(
            model,
            device,
            neural_override.unwrap_or(settings.neural_engine || device == "neural-engine"),
        ),
        unit,
        units,
        factor,
    }
}

pub(crate) fn model_times_for(
    state: &AppState,
    device: String,
    media_id: Option<String>,
    neural_override: Option<bool>,
) -> AppResult<Vec<ModelTime>> {
    let catalog = lock(&state.catalog)?.clone();
    let capabilities = lock(&state.capabilities)?.clone();
    let engine = lock(&state.engine)?.clone();
    let settings = lock(&state.settings)?.clone();
    let db = lock(&state.database)?;
    let photo = media_id
        .as_deref()
        .map(|id| db.get_media(id))
        .transpose()?
        .flatten();
    let estimator = Estimator::new(&db, &catalog, &capabilities, engine.as_ref(), false)?;
    drop(db);
    let blocked = crate::speed_probe::blocked(state)?;
    let mut times = Vec::new();
    for id in catalog
        .models
        .iter()
        .filter(|m| !m.is_coming_soon())
        .map(|m| &m.model_id)
        .chain(catalog.photo_models.iter().map(|m| &m.model_id))
        .chain(catalog.video_models.iter().map(|m| &m.model_id))
        .chain(catalog.interpolation_models.iter().map(|m| &m.model_id))
    {
        let work = reference_work(
            &catalog,
            &settings,
            id,
            &device,
            photo.as_ref(),
            neural_override,
        );
        let estimate = if let Some(media) = photo
            .as_ref()
            .filter(|m| m.kind == "image" && m.width > 0 && m.height > 0)
            .filter(|_| matches!(work.unit, "out_mp" | "run" | "tile1024"))
        {
            let out_mp = mp(media.width, media.height) * f64::from(work.factor).powi(2);
            let bit_depth = crate::job_plan::resolve_photo_bit_depth(
                &settings.output_format,
                Some(settings.photo_bit_depth.as_str()),
                settings.output_bit_depth,
                media.bits,
            );
            let save = Some(photo_save_overhead(
                &settings.output_format,
                bit_depth,
                out_mp,
            ));
            let mut loaded = HashSet::new();
            estimator
                .stage_job_estimate(
                    vec![work.clone()],
                    &Value::Null,
                    save,
                    settings.safe_memory,
                    &mut loaded,
                )
                .unwrap_or_else(|| estimator.model(&work, &Value::Null).0)
        } else {
            estimator.model(&work, &Value::Null).0
        };
        let mut estimate = estimate;
        improve_for(&mut estimate, &catalog, vec![work], blocked);
        times.push(ModelTime {
            model_id: id.into(),
            estimate: Some(estimate),
        });
    }
    // Edit models use the non-photo `"edit"` unit, which `speed_probe::is_probeable_unit`
    // excludes until engine-side edit probing exists, so no Improve offer is attached here.
    for edit in crate::editing::catalog_in(&state.model_root())?
        .into_iter()
        .filter(|m| !m.is_coming_soon() && m.kind.is_none())
    {
        let work = Work {
            model_id: edit.model_id.clone(),
            stage: "edit".into(),
            device: if edit.cpu_only {
                "cpu".into()
            } else {
                device.clone()
            },
            precision: "auto".into(),
            tile: 0,
            halo: 0,
            neural_engine: false,
            unit: "edit",
            units: 1.0,
            factor: 1,
        };
        let (estimate, _) = estimator.model(&work, &json!({"steps": edit.default_steps}));
        times.push(ModelTime {
            model_id: edit.model_id,
            estimate: Some(estimate),
        });
    }
    Ok(times)
}

pub(crate) fn attach_queue_estimates(
    state: &AppState,
    catalog: &CatalogManifest,
    capabilities: &CapabilityInfo,
    engine: Option<&EngineInfo>,
    jobs: &mut [crate::types::JobRecord],
    media: &[MediaItem],
) -> AppResult<()> {
    if jobs.iter().all(|job| job.status != "queued") {
        return Ok(());
    }
    let db = lock(&state.database)?;
    let estimator = Estimator::new(&db, catalog, capabilities, engine, true)?;
    let media: HashMap<_, _> = media.iter().map(|item| (item.id.as_str(), item)).collect();
    let mut loaded = HashSet::new();
    for job in jobs.iter_mut().rev().filter(|job| job.status == "queued") {
        let Some(item) = media.get(job.media_id.as_str()) else {
            continue;
        };
        let Some(request) = db.job_request(&job.id)? else {
            continue;
        };
        job.estimate = estimator
            .job(&request, item, &mut loaded)
            .map(|mut estimate| {
                improve_for(
                    &mut estimate,
                    catalog,
                    work_for(catalog, &request, item),
                    Some(crate::speed_probe::Block::QueueBusy),
                );
                estimate
            });
    }
    Ok(())
}

#[cfg(test)]
mod tests;
