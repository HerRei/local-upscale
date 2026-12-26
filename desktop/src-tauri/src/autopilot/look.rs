//! Evidence and admission for the optional More detail plan.
use super::*;
use crate::{
    estimate::Estimate,
    types::{AutopilotAlternative, AutopilotCreativity, AutopilotGenerative, CatalogVideoModel},
};

const TABLE_JSON: &str = include_str!("../../resources/generative.json");
const MAX_SECONDS: f64 = 20.0 * 60.0;
const MIB: u64 = 1 << 20;
const GIB: u64 = 1 << 30;
// RC2 lowmem.py: choose_plan(0, quantized=True, device_kind="cuda").
// CUDA and ROCm share this Q8 ladder. Apple admission uses the catalog system RAM floor.
const Q8_CUDA_MIN_FREE_BYTES: u64 = 1_990_906_085;
const Q8_MODEL: &str = "kandinsky_imagesr_2_q8";
const FACE_DETECTOR: &str = "face_landmarker_bundle";
const TEXT_DETECTOR: &str = "ppocrv4_text_detector";

#[derive(Deserialize)]
pub(super) struct LookTable {
    schema: u32,
    measured: bool,
    data_version: String,
    model_id: String,
    checkpoint: String,
    rules: Vec<Rule>,
    #[serde(skip)]
    version: String,
}

#[derive(Deserialize)]
struct Rule {
    id: String,
    live: bool,
    scale: u32,
    creativity: AutopilotCreativity,
    trigger: Trigger,
    baseline: Option<Checkpoint>,
    evidence: Option<Evidence>,
}

#[derive(Deserialize)]
struct Checkpoint {
    model_id: String,
    sha256: String,
}

#[derive(Deserialize)]
#[serde(rename_all = "snake_case")]
enum Trigger {
    Damage,
    AlreadyUpscaled,
}

#[derive(Deserialize)]
struct Evidence {
    #[serde(flatten)]
    metrics: Metrics,
    best_classical: Option<Metrics>,
    eye: Option<EyeCheck>,
    #[serde(default)]
    source_commit: String,
    #[serde(default)]
    metrics_file: String,
    #[serde(default)]
    diagnosis_file: String,
    #[serde(default)]
    eye_file: String,
    #[serde(default)]
    ground_truth: bool,
    #[serde(default)]
    eye_approved: bool,
}

#[derive(Deserialize)]
struct Metrics {
    #[serde(default)]
    n: u32,
    #[serde(default)]
    kinds: u32,
    delta_dists: Option<f64>,
    delta_lpips: Option<f64>,
    dists_win_rate: Option<f64>,
    lpips_win_rate: Option<f64>,
    delta_psnr_y: Option<f64>,
}

impl Metrics {
    fn qualifies(&self) -> bool {
        self.n >= 6
            && (2..=self.n).contains(&self.kinds)
            && self.delta_dists.is_some_and(|value| value <= -0.02)
            && self.delta_lpips.is_some_and(|value| value <= -0.02)
            && self
                .dists_win_rate
                .is_some_and(|value| (0.70..=1.0).contains(&value))
            && self
                .lpips_win_rate
                .is_some_and(|value| (0.70..=1.0).contains(&value))
            && self.delta_psnr_y.is_some_and(|value| value >= -2.0)
    }
}

#[derive(Deserialize)]
struct EyeCheck {
    pairs: u32,
    preferred: u32,
    changed_letters: u32,
    changed_faces: u32,
}

impl Rule {
    fn qualifies(&self) -> bool {
        let Some(evidence) = self.evidence.as_ref().filter(|_| self.live) else {
            return false;
        };
        let Some(eye) = &evidence.eye else {
            return false;
        };
        let measured_comparison = match (&self.trigger, self.scale, self.creativity) {
            (Trigger::Damage, 4, AutopilotCreativity::Faithful) => {
                self.baseline.is_some()
                    && evidence
                        .best_classical
                        .as_ref()
                        .is_some_and(Metrics::qualifies)
            }
            (Trigger::AlreadyUpscaled, 1, AutopilotCreativity::Balanced) => self.baseline.is_none(),
            _ => false,
        };
        measured_comparison
            && evidence.ground_truth
            && evidence.eye_approved
            && [
                &evidence.source_commit,
                &evidence.metrics_file,
                &evidence.diagnosis_file,
                &evidence.eye_file,
            ]
            .iter()
            .all(|value| !value.trim().is_empty())
            && evidence.metrics.qualifies()
            && eye.pairs > 0
            && eye.preferred <= eye.pairs
            && 3 * u64::from(eye.preferred) >= 2 * u64::from(eye.pairs)
            && eye.changed_letters == 0
            && eye.changed_faces == 0
    }
}

impl LookTable {
    fn parse(raw: &str) -> Result<Self, serde_json::Error> {
        let mut table: Self = serde_json::from_str(raw)?;
        table.version = format!("{}:{}", table.data_version, &hex(raw.as_bytes())[..16]);
        Ok(table)
    }

    pub(super) fn version(&self) -> &str {
        &self.version
    }
}

pub(super) fn with_table<T>(read: impl FnOnce(&LookTable) -> T) -> T {
    #[cfg(test)]
    if let Some(table) = super::tests::look_table_json() {
        return read(&LookTable::parse(&table).expect("valid More detail test table"));
    }
    static TABLE: LazyLock<LookTable> = LazyLock::new(|| {
        LookTable::parse(TABLE_JSON).expect("bundled generative.json must be valid")
    });
    read(&TABLE)
}

fn missing(field: &str) -> AutopilotReason {
    reason("look_evidence_missing", &[("field", json!(field))])
}

fn guard(
    photo: &MediaItem,
    findings: &[AutopilotFinding],
    catalog: &CatalogManifest,
) -> Result<(), AutopilotReason> {
    if photo.kind != "image" {
        return Err(reason("video", &[]));
    }
    let find = |defect| findings.iter().find(|f| f.defect == defect);
    let installed = |detector| {
        catalog
            .step_downloads
            .iter()
            .any(|model| model.model_id == detector && model.installed && !model.is_coming_soon())
    };
    let faces = find("faces").ok_or_else(|| reason("face_detector_missing", &[]))?;
    match faces.evidence.get("count").and_then(Value::as_u64) {
        Some(count) if count > 0 => return Err(reason("faces", &[("count", json!(count))])),
        Some(0) if faces.sure && installed(FACE_DETECTOR) => {
            match faces.evidence.get("source").and_then(Value::as_str) {
                Some("landmarker") => {}
                Some(source) => {
                    return Err(reason(
                        "face_detector_missing",
                        &[("source", json!(source))],
                    ))
                }
                None => return Err(reason("face_detector_missing", &[])),
            }
        }
        _ => return Err(reason("face_detector_missing", &[])),
    }
    let text = find("text").ok_or_else(|| reason("text_detector_missing", &[]))?;
    if text.level != "none" {
        let mut why = explain::evidence("text", text, &["line_count", "source"]);
        why.args.insert("level".into(), json!(text.level));
        return Err(why);
    }
    match text.evidence.get("source").and_then(Value::as_str) {
        Some("dbnet")
            if installed(TEXT_DETECTOR)
                && text.sure
                && text.evidence.get("line_count").and_then(Value::as_u64) == Some(0) => {}
        Some(source) => {
            return Err(reason(
                "text_detector_missing",
                &[("source", json!(source))],
            ))
        }
        None => return Err(reason("text_detector_missing", &[])),
    }

    let content = &find("content").ok_or_else(|| missing("content"))?.evidence;
    let kind = content
        .get("kind")
        .and_then(Value::as_str)
        .ok_or_else(|| missing("content.kind"))?;
    let subkind = content
        .get("subkind")
        .and_then(Value::as_str)
        .ok_or_else(|| missing("content.subkind"))?;
    if kind == "astro" || subkind == "astro" {
        return Err(reason("astro", &[]));
    }
    if kind != "photo"
        || matches!(
            subkind,
            "anime" | "illustration" | "document" | "text" | "ui"
        )
    {
        let found = if kind == "photo" { subkind } else { kind };
        return Err(reason("not_photo", &[("content", json!(found))]));
    }
    if subkind == "old_scan" {
        return Err(reason("old_scan", &[]));
    }
    for field in ["film_grain", "monochrome"] {
        match content.get(field).and_then(Value::as_bool) {
            Some(true) => return Err(reason(field, &[])),
            Some(false) => {}
            None => return Err(missing(&format!("content.{field}"))),
        }
    }

    let lowlight = &find("lowlight")
        .ok_or_else(|| missing("lowlight"))?
        .evidence;
    let luma = lowlight
        .get("median_luma")
        .and_then(Value::as_f64)
        .ok_or_else(|| missing("lowlight.median_luma"))?;
    if luma >= 200.0 {
        return Err(reason(
            "bright",
            &[("median_luma", lowlight["median_luma"].clone())],
        ));
    }
    let dark = lowlight
        .get("dark_share")
        .and_then(Value::as_f64)
        .ok_or_else(|| missing("lowlight.dark_share"))?;
    if dark >= 0.05 {
        let blur = &find("blur").ok_or_else(|| missing("blur"))?.evidence;
        let kind = blur
            .get("kind")
            .and_then(Value::as_str)
            .ok_or_else(|| missing("blur.kind"))?;
        let blurred = blur
            .get("blurred_crops")
            .and_then(Value::as_u64)
            .ok_or_else(|| missing("blur.blurred_crops"))?;
        let sharp = blur
            .get("sharp_crops")
            .and_then(Value::as_u64)
            .ok_or_else(|| missing("blur.sharp_crops"))?;
        if kind == "defocus" && blurred >= 6 && sharp == 0 {
            return Err(reason(
                "astro",
                &[
                    ("dark_share", json!(dark)),
                    ("blurred_crops", json!(blurred)),
                    ("sharp_crops", json!(sharp)),
                ],
            ));
        }
    }
    Ok(())
}

fn fit(inputs: &Inputs, model: &CatalogVideoModel) -> Result<AutopilotReason, AutopilotReason> {
    let id = inputs.settings.device_id.as_str();
    let device = inputs
        .capabilities
        .devices
        .iter()
        .find(|device| device.id == id);
    let (required, available, shared) = match device {
        Some(device) if id == "mps" && device.device_type == "mps" => (
            model.min_unified_memory_gb.saturating_mul(GIB),
            inputs.capabilities.system_ram_total,
            true,
        ),
        Some(device)
            if crate::speeds::backend_for_device(id) == "cuda"
                && matches!(device.device_type.as_str(), "cuda" | "rocm") =>
        {
            let total_required = model.min_vram_gb.saturating_mul(GIB);
            if device.total_memory < total_required {
                (total_required, device.total_memory, false)
            } else {
                (Q8_CUDA_MIN_FREE_BYTES, device.free_memory, false)
            }
        }
        _ => return Err(reason("device", &[("device", json!(id))])),
    };
    let fits = required > 0 && available >= required;
    let why = reason(
        if fits { "fits" } else { "memory" },
        &[
            ("needs_mb", json!(required.div_ceil(MIB))),
            ("has_mb", json!(available / MIB)),
            ("shared_memory", json!(shared)),
        ],
    );
    if fits {
        Ok(why)
    } else {
        Err(why)
    }
}

fn matches_trigger(
    rule: &Rule,
    findings: &[AutopilotFinding],
    upscale: &serde_json::Map<String, Value>,
) -> bool {
    match rule.trigger {
        Trigger::Damage => findings.iter().any(|f| {
            matches!(f.defect.as_str(), "noise" | "jpeg" | "blur" | "halos")
                && matches!(f.level.as_str(), "slight" | "clear" | "strong")
        }),
        Trigger::AlreadyUpscaled => {
            upscale.get("already_upscaled").and_then(Value::as_bool) == Some(true)
        }
    }
}

pub(super) fn offer(
    table: &LookTable,
    inputs: &Inputs,
    plan: &mut AutopilotPlan,
    proposed: &UiSettings,
    main_estimate: Option<&Estimate>,
    estimate: impl Fn(&UiSettings) -> Option<Estimate>,
) {
    let settings = inputs.settings;
    if table.schema != 1
        || !table.measured
        || table.model_id != Q8_MODEL
        || plan.check != "checked"
        || inputs.busy
        || plan
            .applied
            .as_ref()
            .is_some_and(|applied| applied.media_id == plan.media_id)
        || !matches!(settings.quality.as_str(), "quick" | "best")
        || !has_feature(inputs.features, crate::commands::PHOTO_BUNDLE_FEATURE)
        || !table.rules.iter().any(Rule::qualifies)
    {
        return;
    }
    let Some(model) = crate::catalog::photo_model(inputs.catalog, &table.model_id)
        .filter(|model| {
            model.quantized
                && model.automated_download_allowed
                && model.commercial_use_allowed == Some(true)
                && !model.terms_acceptance_required
                && model
                    .parameters
                    .iter()
                    .any(|param| param == crate::commands::CREATIVITY_PARAM)
        })
        .filter(|model| {
            crate::speeds::model_digest(inputs.catalog, &model.model_id).as_ref()
                == Some(&table.checkpoint)
        })
    else {
        return;
    };
    let photo = inputs.selected[0];
    let requested = settings.quality == "best" && settings.suggest_look.is_more_detail();
    let result = guard(photo, &plan.findings, inputs.catalog).and_then(|()| fit(inputs, model));
    let fitting = match result {
        Ok(why) => why,
        Err(why) => {
            if requested && !plan.notes.contains(&why) {
                plan.notes.push(why);
            }
            return;
        }
    };
    let Some(change) = plan.change.as_ref() else {
        return;
    };
    if !matches!(plan.state.as_str(), "suggest" | "matches")
        || !matches!(proposed.content.as_str(), "" | "photo")
        || settings.target_size.is_some()
    {
        return;
    }
    let Some(upscale) = plan
        .findings
        .iter()
        .find(|f| f.defect == "upscale")
        .map(|f| &f.evidence)
    else {
        return;
    };
    for field in ["hf_ratio", "long_side"] {
        let available = match field {
            "hf_ratio" => upscale
                .get(field)
                .and_then(Value::as_f64)
                .is_some_and(|ratio| ratio >= 0.0),
            _ => upscale
                .get(field)
                .and_then(Value::as_u64)
                .is_some_and(|side| side > 0),
        };
        if !available {
            if requested {
                plan.notes.push(missing(&format!("upscale.{field}")));
            }
            return;
        }
    }

    let Some(rule) = table.rules.iter().find(|rule| {
        rule.qualifies()
            && model.scales.contains(&rule.scale)
            && matches_trigger(rule, &plan.findings, upscale)
            && rule.baseline.as_ref().is_none_or(|baseline| {
                size_of(proposed, photo) == rule.scale
                    && (settings.quality == "quick"
                        || proposed.selected_model_id == baseline.model_id)
                    && stock_upscaler(inputs.catalog, &baseline.model_id)
                        .is_some_and(|model| model.sha256 == baseline.sha256)
            })
    }) else {
        return;
    };
    let Some(main) = main_estimate.filter(|estimate| quicker::comparable_time(estimate)) else {
        return;
    };
    let generative = AutopilotGenerative {
        model_id: model.model_id.clone(),
        creativity: rule.creativity,
    };
    let mut change = change.clone();
    change.upscaler_model_id = Some(model.model_id.clone());
    if rule.scale == 1 {
        change.output_scale = Some(1);
    }
    let mut alternate = settings.clone();
    write_change_with_generative(
        &mut alternate,
        &change,
        &plan.media_id,
        "",
        Some(&generative),
    );
    let Some(timing) = estimate(&alternate).filter(quicker::comparable_time) else {
        return;
    };
    plan.look_available = true;
    if !requested {
        return;
    }
    if timing.seconds > MAX_SECONDS {
        plan.notes.push(reason(
            "more_detail_too_slow",
            &[
                ("seconds", json!(timing.seconds)),
                ("limit_seconds", json!(MAX_SECONDS)),
            ],
        ));
        plan.more_detail_too_slow = Some(timing);
        return;
    }
    let entry = json!([
        plan.plan_id,
        "more_detail",
        quicker::execution_revision(settings),
        rule.id,
        change,
        generative
    ]);
    plan.alternatives.push(AutopilotAlternative {
        kind: "more_detail".into(),
        plan_id: hex(entry.to_string().as_bytes())[..32].to_owned(),
        change,
        main_estimate: main.clone(),
        saved_seconds: main.seconds - timing.seconds,
        estimate: timing,
        download_bytes: quicker::download_bytes(inputs.catalog, &alternate, rule.scale),
        sets_preset: None,
        generative: Some(generative),
        notes: vec![
            fitting,
            reason(
                "look_rule",
                &[
                    ("rule_id", json!(rule.id)),
                    ("data_version", json!(table.data_version)),
                    ("hf_ratio", upscale["hf_ratio"].clone()),
                    ("long_side", upscale["long_side"].clone()),
                ],
            ),
        ],
    });
}

pub(super) const STRICT_LARGE: &str = "hat_l_x4_imagenet";
const STRICT_SMALL: &str = "hat_s_x4";
pub(super) const STRICT_FIX_STRENGTH: f64 = 0.7;

pub(super) fn strict_upscaler<'a>(inputs: &Inputs<'a>, fast: bool) -> Option<&'a CatalogModel> {
    let device = inputs.settings.device_id.as_str();
    let info = inputs
        .capabilities
        .devices
        .iter()
        .find(|entry| entry.id == device);
    let cpu = device.is_empty()
        || crate::speeds::backend_for_device(device) == "cpu"
        || info.is_some_and(|entry| entry.device_type == "cpu");
    let available = info.map_or(0, |entry| entry.free_memory);
    let eligible = |id| {
        stock_upscaler(inputs.catalog, id).filter(|model| {
            model.detail == crate::types::ModelDetail::Faithful
                && model_refusal(model, inputs, false, true).is_none()
        })
    };
    if fast || cpu {
        eligible(STRICT_SMALL)
    } else {
        eligible(STRICT_LARGE)
            .filter(|model| available == 0 || available >= model.vram_estimate_mb * MIB)
            .or_else(|| eligible(STRICT_SMALL))
    }
}

pub(super) fn strict_too_slow(estimate: &Estimate) -> bool {
    estimate.seconds > MAX_SECONDS
}

pub(super) fn strict_model(catalog: &CatalogManifest, id: &str) -> bool {
    catalog
        .models
        .iter()
        .any(|model| model.model_id == id && model.detail == crate::types::ModelDetail::Faithful)
        || crate::catalog::bundles(catalog).any(|model| {
            model.model_id == id && model.detail == crate::types::ModelDetail::Faithful
        })
}

pub(super) fn strict_step(catalog: &CatalogManifest, step: &StepStageSelection) -> bool {
    matches!(
        step.step.as_str(),
        "dehalo"
            | "deinterlace"
            | "stabilise"
            | "deflicker"
            | "temporal_denoise"
            | "sdr_to_hdr"
            | "audio_denoise"
            | "sharpen"
    ) && step
        .chosen_model()
        .is_none_or(|id| strict_model(catalog, id))
}

pub(super) fn strict_fix<'a>(
    inputs: &Inputs<'a>,
    name: &str,
    quality: &str,
) -> Option<(&'a CatalogModel, bool)> {
    let eligible = |model: &CatalogModel, preset| {
        model.detail == crate::types::ModelDetail::Faithful
            && model_refusal(model, inputs, preset, true).is_none()
    };
    if let Some(pin) = pinned_model(inputs.catalog, inputs.settings, name, quality)
        .filter(|pin| eligible(pin, false))
    {
        return Some((pin, true));
    }
    inputs
        .catalog
        .models
        .iter()
        .filter(|model| model.fixes.iter().any(|fix| fix == name) && eligible(model, true))
        .min_by(|a, b| rank_quality_cmp(a, b, quality))
        .map(|model| (model, false))
}
