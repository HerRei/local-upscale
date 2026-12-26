use super::*;
use crate::{
    estimate::{Estimate, EstimateSource},
    types::{AutopilotExplainItem, AutopilotRejected},
};

pub(super) fn item(
    element: impl Into<String>,
    action: &str,
    chosen: Option<&str>,
    because: Vec<AutopilotReason>,
) -> AutopilotExplainItem {
    AutopilotExplainItem {
        element: element.into(),
        action: action.into(),
        chosen: chosen.map(str::to_owned),
        because,
        rejected: Vec::new(),
        estimate: None,
    }
}

pub(super) fn reject(item: &mut AutopilotExplainItem, id: &str, reason: AutopilotReason) {
    if item.rejected.len() < 3 && !item.rejected.iter().any(|option| option.id == id) {
        item.rejected.push(AutopilotRejected {
            id: id.into(),
            reason,
        });
    }
}

pub(super) fn refusal(why: &AutopilotReason) -> AutopilotExplainItem {
    let element = match why.code.as_str() {
        "size" => "size",
        "not_photo" => "content",
        "main_model" | "upscaler_not_measured" => "upscaler",
        "other_steps" | "two_fixes" => "pipeline",
        _ => "check",
    };
    item(element, "skip", None, vec![why.clone()])
}

pub(super) fn finding(found: &AutopilotFinding) -> AutopilotReason {
    let mut why = reason(
        "found",
        &[
            ("defect", json!(found.defect)),
            ("level", json!(found.level)),
        ],
    );
    let places = match found.defect.as_str() {
        "noise" => "crops_over",
        "jpeg" => "grid_crops",
        "blur" => "blurred_crops",
        "halos" => "rim_crops",
        _ => return why,
    };
    if let Some(places) = found.evidence.get(places).and_then(Value::as_u64) {
        why.args.insert("places".into(), json!(places));
    }
    why
}

pub(super) fn evidence(code: &str, found: &AutopilotFinding, keys: &[&str]) -> AutopilotReason {
    let mut why = reason(code, &[]);
    for key in keys {
        if let Some(value) = found.evidence.get(*key) {
            why.args.insert((*key).into(), value.clone());
        }
    }
    why
}

pub(super) fn places(items: &mut [AutopilotExplainItem], count: usize) {
    for entry in items {
        for why in &mut entry.because {
            if why.code == "found" && why.args.contains_key("places") {
                if count > 0
                    && why.args["places"]
                        .as_u64()
                        .is_some_and(|n| n <= count as u64)
                {
                    why.args.insert("of".into(), json!(count));
                } else {
                    why.args.remove("places");
                }
            }
        }
    }
}

pub(super) fn memory_reason(
    model: &CatalogModel,
    capabilities: &CapabilityInfo,
    device: &str,
) -> Option<AutopilotReason> {
    let device = capabilities
        .devices
        .iter()
        .find(|entry| entry.id == device)?;
    let needs_mb = model.vram_estimate_mb;
    if device.total_memory == 0 || needs_mb == 0 {
        return None;
    }
    let mib = 1024 * 1024;
    let code = if needs_mb.saturating_mul(mib) > device.total_memory {
        "too_heavy"
    } else {
        "fits"
    };
    Some(reason(
        code,
        &[
            ("needs_mb", json!(needs_mb)),
            ("has_mb", json!(device.total_memory / mib)),
            (
                "shared_memory",
                json!(device.is_integrated || matches!(device.device_type.as_str(), "cpu" | "mps")),
            ),
        ],
    ))
}

pub(super) fn model_reasons(
    model: &CatalogModel,
    inputs: &Inputs,
    quality: &str,
    pin: Option<&str>,
) -> Vec<AutopilotReason> {
    let mut because = vec![reason(
        "quality_rank",
        &[
            ("quality", json!(quality)),
            ("tier", json!(model.quality_tier)),
        ],
    )];
    if let Some(slot) = pin {
        because.insert(0, reason("pinned", &[("slot", json!(slot))]));
    }
    if model.installed {
        because.push(reason("installed", &[]));
    }
    if let Some(fit) = memory_reason(model, inputs.capabilities, &inputs.settings.device_id) {
        because.push(fit);
    }
    because
}

pub(super) fn lower_rank(
    model: &CatalogModel,
    chosen: &CatalogModel,
    quality: &str,
) -> AutopilotReason {
    if quality == "quick"
        && model.relative_time > chosen.relative_time
        && chosen.relative_time > 0.0
    {
        return reason(
            "slower",
            &[("factor", json!(model.relative_time / chosen.relative_time))],
        );
    }
    if model.quality_tier < chosen.quality_tier {
        return reason("lower_quality", &[("tier", json!(model.quality_tier))]);
    }
    reason("ranked_lower", &[("quality", json!(quality))])
}

pub(super) fn fix_item(
    settings: &UiSettings,
    finding: &AutopilotFinding,
    fix: Option<&AutopilotFixChange>,
    because: Vec<AutopilotReason>,
) -> AutopilotExplainItem {
    let stage = settings
        .fix_stages
        .iter()
        .find(|stage| stage.fix == finding.defect);
    let (action, chosen) = match (stage, fix) {
        (Some(stage), Some(fix))
            if stage.model_id == fix.model_id
                && (strength_of(stage) - fix.strength).abs() < SAME_STRENGTH =>
        {
            ("keep", Some(stage.model_id.as_str()))
        }
        (_, Some(fix)) => ("set", Some(fix.model_id.as_str())),
        (Some(stage), None) => ("keep", Some(stage.model_id.as_str())),
        (None, None) => ("skip", None),
    };
    let mut entry = item(format!("fix:{}", finding.defect), action, chosen, because);
    entry.because.push(self::finding(finding));
    if let Some(fix) = fix {
        entry
            .because
            .push(reason("strength", &[("strength", json!(fix.strength))]));
    }
    entry
}

fn precise(source: EstimateSource) -> bool {
    matches!(
        source,
        EstimateSource::Job | EstimateSource::Probe | EstimateSource::Benchmark
    )
}

fn measured_stage(estimate: &Estimate, stage: &str, id: &str) -> Option<f64> {
    estimate
        .parts
        .iter()
        .find(|part| part.stage == stage && part.model_id == id && precise(part.source))
        .map(|part| part.seconds)
        .filter(|seconds| seconds.is_finite() && *seconds > 0.0)
}

/// Price the decision against the same proposed job with only this choice restored.
pub(super) fn add_estimates(
    items: &mut [AutopilotExplainItem],
    settings: &UiSettings,
    proposed: &UiSettings,
    after: Option<&Estimate>,
    estimate: impl Fn(&UiSettings) -> Option<Estimate>,
) {
    for entry in items {
        let (kind, step) = entry
            .element
            .split_once(':')
            .unwrap_or((&entry.element, ""));
        if let Some(after) = after.filter(|_| entry.action == "set") {
            let mut before = proposed.clone();
            match kind {
                "size" => {
                    before.output_scale = settings.output_scale;
                    before.task.clone_from(&settings.task);
                    before.video_task.clone_from(&settings.video_task);
                    before.target_size.clone_from(&settings.target_size);
                    if before.task == "upscale" && proposed.task == "denoise" {
                        before
                            .selected_model_id
                            .clone_from(&settings.selected_model_id);
                    }
                }
                "upscaler" => before
                    .selected_model_id
                    .clone_from(&settings.selected_model_id),
                "fix" => {
                    before.fix_stages.retain(|stage| stage.fix != step);
                    if let Some(old) = settings.fix_stages.iter().find(|stage| stage.fix == step) {
                        before.fix_stages.push(old.clone());
                        let registry = crate::steps::registry();
                        before.fix_stages.sort_by_key(|stage| {
                            registry.step(&stage.fix).map_or(i64::MAX, |def| def.order)
                        });
                    }
                    if before.task == "denoise"
                        || (before.task == "video" && before.video_task == "denoise")
                    {
                        before.selected_model_id = last_fix_model(&before.fix_stages);
                    }
                }
                "step" => {
                    before.step_stages.retain(|stage| stage.step != step);
                    if let Some(old) = settings.step_stages.iter().find(|stage| stage.step == step)
                    {
                        apply_step_item(&mut before.step_stages, old);
                    }
                }
                "deflicker" => before.deflicker = settings.deflicker,
                _ => continue,
            }
            entry.estimate = after.clone().added_after(estimate(&before));
        }
        if kind == "fix" {
            for why in &mut entry.because {
                if matches!(why.code.as_str(), "time" | "quick_time_gate") {
                    if let (Some(id), Some(strength)) = (
                        why.args.get("model_id").and_then(Value::as_str),
                        why.args.get("strength").and_then(Value::as_f64),
                    ) {
                        let mut tried = proposed.clone();
                        let change = AutopilotChange {
                            fix: step.into(),
                            model_id: id.into(),
                            strength,
                            ..Default::default()
                        };
                        write_change(&mut tried, &change, "", "");
                        entry.estimate = estimate(&tried)
                            .and_then(|after_trial| after_trial.added_after(after.cloned()));
                        if let Some(estimate) = &entry.estimate {
                            why.args.insert("seconds".into(), json!(estimate.seconds));
                        }
                    }
                }
            }
        }
        if kind == "upscaler" {
            let Some((after, chosen)) = after.zip(entry.chosen.as_deref()) else {
                continue;
            };
            for option in &mut entry.rejected {
                if option.reason.code == "slower" {
                    let mut tried = proposed.clone();
                    tried.selected_model_id.clone_from(&option.id);
                    if let Some(other) = estimate(&tried) {
                        let pair = measured_stage(after, "upscale", chosen)
                            .zip(measured_stage(&other, "upscale", &option.id))
                            .or_else(|| {
                                (after.whole_job
                                    && other.whole_job
                                    && precise(after.source)
                                    && precise(other.source))
                                .then_some((after.seconds, other.seconds))
                            });
                        if let Some((chosen_seconds, seconds)) = pair {
                            if seconds > chosen_seconds {
                                option
                                    .reason
                                    .args
                                    .insert("chosen_seconds".into(), json!(chosen_seconds));
                                option.reason.args.insert("seconds".into(), json!(seconds));
                            } else {
                                option.reason =
                                    reason("ranked_lower", &[("quality", json!(settings.quality))]);
                            }
                        }
                    }
                }
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn bench_v4_arch_estimate_is_not_precise() {
        assert!(!precise(EstimateSource::Arch));
        assert!(precise(EstimateSource::Job));
        assert!(precise(EstimateSource::Probe));
        assert!(precise(EstimateSource::Benchmark));
    }
}
