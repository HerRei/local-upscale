use super::*;
use crate::{estimate::Estimate, types::AutopilotAlternative};

/// Speed measurements can add or withdraw an offer. The id changes only when the job would.
pub(super) fn execution_revision(settings: &UiSettings) -> String {
    let job = json!({
        "output_directory": settings.output_directory,
        "output_format": settings.output_format,
        "output_bit_depth": settings.output_bit_depth,
        "preserve_metadata": settings.preserve_metadata,
        "jpeg_quality": settings.jpeg_quality,
        "tile_size": settings.tile_size,
        "halo": settings.halo,
        "precision": settings.precision,
        "safe_memory": settings.safe_memory,
        "neural_engine": settings.neural_engine,
        "primary_params": settings.primary_params,
    });
    hex(job.to_string().as_bytes())[..16].to_owned()
}

pub(super) fn comparable_time(estimate: &Estimate) -> bool {
    estimate.seconds.is_finite()
        && estimate.seconds > 0.0
        && estimate.low.is_finite()
        && estimate.high.is_finite()
        && estimate.low >= 0.0
        && estimate.low <= estimate.seconds
        && estimate.high >= estimate.seconds
}

pub(super) fn savings(main: Option<&Estimate>, quicker: Option<&Estimate>) -> Option<f64> {
    let (main, quicker) = (main?, quicker?);
    if !comparable_time(main) || !comparable_time(quicker) {
        return None;
    }
    let saved = main.seconds - quicker.seconds;
    (main.seconds >= 60.0 && quicker.seconds <= main.seconds / 2.0 && saved >= 30.0)
        .then_some(saved)
}

fn quick_change(inputs: &Inputs, plan: &AutopilotPlan, size: u32) -> Option<AutopilotChange> {
    let decision = decide(inputs, &plan.findings, "quick", true);
    let recipe = has_extended_signals(&plan.findings);
    let recipe_upscaler = decision
        .explain
        .iter()
        .find(|item| {
            item.element == "upscaler" && item.because.iter().any(|why| why.code == "quality_rank")
        })
        .and_then(|item| item.chosen.clone());
    let mut change = match decision.state {
        "suggest" | "matches" => decision.change?,
        "nothing_at_quality" => AutopilotChange::default(),
        "none" if decision.reason.code == "no_confident_finding" && recipe => {
            AutopilotChange::default()
        }
        _ => return None,
    };
    if change.upscaler_model_id.is_none() {
        change.upscaler_model_id = recipe_upscaler;
    }
    if size > 1 && change.upscaler_model_id.is_none() {
        let settings = inputs.settings;
        let slot = format!("upscale/{}/quick", settings.content);
        let pin = settings
            .preset_pins
            .get(&slot)
            .and_then(|id| stock_upscaler(inputs.catalog, id))
            .filter(|model| model_refusal(model, inputs, false, true).is_none());
        // The table chooses Quick's measured baseline. The recipe branch may already have
        // chosen a different upscaler, or may have kept a stock model in place.
        let baseline = inputs
            .table
            .baseline("quick", size)
            .filter(|_| !recipe || settings.content == inputs.table.content);
        if !recipe
            && pin
                .zip(baseline)
                .is_some_and(|(pin, baseline)| pin.model_id != baseline.model_id)
        {
            // The available table cells were measured with the table's baseline.
            return None;
        }
        let model = pin.or_else(|| {
            let baseline = baseline?;
            stock_upscaler(inputs.catalog, &baseline.model_id).filter(|model| {
                model.sha256 == baseline.sha256
                    && model_refusal(model, inputs, false, true).is_none()
            })
        });
        if let Some(model) = model {
            change.upscaler_model_id = Some(model.model_id.clone());
        } else if !recipe {
            return None;
        }
    }
    Some(change)
}

fn gain(
    inputs: &Inputs,
    plan: &AutopilotPlan,
    size: u32,
    settings: &UiSettings,
    fix: Option<&FixStageSelection>,
) -> Option<f64> {
    let Some(fix) = fix else { return Some(0.0) };
    let table = inputs.table;
    if !table.measured
        || settings.content != table.content
        || !matches!(fix.fix.as_str(), "noise" | "jpeg")
    {
        return None;
    }
    let baseline = table.baseline(&settings.quality, size)?;
    if size > 1
        && (baseline.model_id != settings.selected_model_id
            || stock_upscaler(inputs.catalog, &baseline.model_id)
                .is_none_or(|model| model.sha256 != baseline.sha256))
    {
        return None;
    }
    let level = |defect: &str| {
        plan.findings
            .iter()
            .find(|found| found.defect == defect)
            .map_or("none", |found| found.level.as_str())
    };
    let entry = table.plans.iter().find(|entry| {
        entry.fix == fix.fix
            && entry.model_id == fix.model_id
            && (entry.strength - strength_of(fix)).abs() < SAME_STRENGTH
            && inputs.catalog.models.iter().any(|model| {
                model.model_id == entry.model_id
                    && model.sha256 == entry.sha256
                    && !model.is_coming_soon()
            })
    })?;
    let cell = table.cell(
        &settings.quality,
        size,
        &entry.id,
        level("noise"),
        level("jpeg"),
    )?;
    (cell.chance_helps >= table.tau && cell.gain.is_finite()).then_some(cell.gain)
}

fn keeps_quality(
    inputs: &Inputs,
    plan: &AutopilotPlan,
    main: &UiSettings,
    quicker: &UiSettings,
    size: u32,
) -> bool {
    if size > 1 && main.selected_model_id != quicker.selected_model_id {
        let models = stock_upscaler(inputs.catalog, &main.selected_model_id)
            .zip(stock_upscaler(inputs.catalog, &quicker.selected_model_id));
        if models
            .is_none_or(|(main, quick)| quick.quality_tier.saturating_add(1) < main.quality_tier)
        {
            return false;
        }
    }
    if main.step_stages != quicker.step_stages {
        // The current table has quality evidence for fix rows only.
        return false;
    }
    let mut removed = 0;
    for name in ["jpeg", "noise", "blur"] {
        let before = main.fix_stages.iter().find(|fix| fix.fix == name);
        let after = quicker.fix_stages.iter().find(|fix| fix.fix == name);
        if before == after {
            continue;
        }
        removed += usize::from(before.is_some() && after.is_none());
        let gains =
            gain(inputs, plan, size, main, before).zip(gain(inputs, plan, size, quicker, after));
        if gains.is_none_or(|(main, quick)| quick < main - 0.1) {
            return false;
        }
    }
    removed <= 1
}

fn with_fixes(mut change: AutopilotChange, fixes: Vec<AutopilotFixChange>) -> AutopilotChange {
    let first = fixes.first().cloned().unwrap_or_default();
    change.fix = first.fix;
    change.model_id = first.model_id;
    change.strength = first.strength;
    change.held_by = first.held_by;
    change.fixes = fixes;
    change
}

pub(super) fn download_bytes(catalog: &CatalogManifest, settings: &UiSettings, size: u32) -> u64 {
    let mut models = std::collections::BTreeSet::new();
    if size > 1 {
        models.insert(settings.selected_model_id.as_str());
    }
    models.extend(settings.fix_stages.iter().map(|fix| fix.model_id.as_str()));
    models.extend(
        settings
            .step_stages
            .iter()
            .filter_map(StepStageSelection::chosen_model),
    );
    let picked = catalog
        .models
        .iter()
        .filter(|model| !model.installed && models.contains(model.model_id.as_str()))
        .map(|model| model.size_bytes);
    let detectors = settings
        .step_stages
        .iter()
        .map(|step| step_detector_download(catalog, &step.step));
    let bundle = crate::catalog::photo_model(catalog, &settings.selected_model_id)
        .filter(|model| !model.installed)
        .map_or(0, |model| model.total_size_bytes);
    picked.chain(detectors).fold(bundle, u64::saturating_add)
}

pub(super) fn offer(
    inputs: &Inputs,
    plan: &AutopilotPlan,
    proposed: &UiSettings,
    main_estimate: &Estimate,
    estimate: impl Fn(&UiSettings) -> Option<Estimate>,
) -> Option<AutopilotAlternative> {
    let photo = inputs.selected[0];
    let settings = inputs.settings;
    let change = plan.change.as_ref()?;
    if photo.kind != "image"
        || !matches!(plan.state.as_str(), "suggest" | "matches")
        || plan
            .applied
            .as_ref()
            .is_some_and(|applied| applied.media_id == photo.id)
        || !matches!(settings.quality.as_str(), "best" | "quick")
        || change.content.is_some()
        || change.output_scale.is_some()
        || !comparable_time(main_estimate)
        || main_estimate.seconds < 60.0
    {
        return None;
    }
    let size = size_of(settings, photo);
    let switches_preset = settings.quality == "best";
    let outcome = |change: AutopilotChange, removed: Option<&str>| {
        let mut quicker = settings.clone();
        if switches_preset {
            quicker.quality = "quick".into();
        }
        write_change(&mut quicker, &change, &photo.id, "");
        let changed_model = size > 1 && proposed.selected_model_id != quicker.selected_model_id;
        if change.content.is_some()
            || change.output_scale.is_some()
            || (!changed_model
                && proposed.fix_stages == quicker.fix_stages
                && proposed.step_stages == quicker.step_stages)
            || !keeps_quality(inputs, plan, proposed, &quicker, size)
        {
            return None;
        }
        let estimate = estimate(&quicker)?;
        let saved_seconds = savings(Some(main_estimate), Some(&estimate))?;
        let notes = removed
            .into_iter()
            .map(|name| reason("removed_fix", &[("fix", json!(name))]))
            .chain(changed_model.then(|| {
                reason(
                    "upscaler_switch",
                    &[
                        ("previous_model_id", json!(proposed.selected_model_id)),
                        ("model_id", json!(quicker.selected_model_id)),
                    ],
                )
            }))
            .collect();
        let sets_preset = switches_preset.then(|| "quick".to_owned());
        let revision = execution_revision(settings);
        let entry = json!([plan.plan_id, "quicker", revision, change, sets_preset]);
        Some(AutopilotAlternative {
            kind: "quicker".into(),
            plan_id: hex(entry.to_string().as_bytes())[..32].to_owned(),
            change,
            estimate,
            main_estimate: main_estimate.clone(),
            saved_seconds,
            download_bytes: download_bytes(inputs.catalog, &quicker, size),
            sets_preset,
            generative: None,
            notes,
        })
    };
    if switches_preset {
        let change = quick_change(inputs, plan, size)?;
        let quick_fixes = effective_fixes(&change);
        let main_fixes = effective_fixes(plan.change.as_ref()?);
        let removed = main_fixes.iter().find(|fix| {
            !quick_fixes.iter().any(|quick| quick.fix == fix.fix)
                && !settings
                    .fix_stages
                    .iter()
                    .any(|current| current.fix == fix.fix)
        });
        if removed.is_some_and(|fix| fix.held_by.is_some()) {
            return None;
        }
        return outcome(change, removed.map(|fix| fix.fix.as_str()));
    }
    let fixes = effective_fixes(change);
    fixes
        .iter()
        .filter(|fix| {
            fix.held_by.is_none() && !settings.fix_stages.iter().any(|stage| stage.fix == fix.fix)
        })
        .filter_map(|omitted| {
            let kept = fixes
                .iter()
                .filter(|fix| fix.fix != omitted.fix)
                .cloned()
                .collect();
            outcome(with_fixes(change.clone(), kept), Some(&omitted.fix))
        })
        .max_by(|a, b| a.saved_seconds.total_cmp(&b.saved_seconds))
}
