use super::*;

fn photo() -> Harness {
    Harness::with_features(&[
        FEATURE,
        "fix_strength",
        "stage_params_and_masks",
        "image_multi_fix",
        "image_faces",
        "image_lowlight",
        "image_dehalo",
        "image_sharpen",
        "image_text",
    ])
}

fn video() -> Harness {
    let harness = Harness::with_features(&[
        FEATURE,
        "video_stabilise",
        "video_deinterlace",
        "video_temporal_denoise",
    ]);
    lock(&harness.state.database)
        .unwrap()
        .update_media_probe(
            harness.photo.to_str().unwrap(),
            "video",
            1280,
            720,
            120,
            60.0,
            2.0,
            "",
            "",
            "",
            true,
            "",
        )
        .unwrap();
    harness.settings(|settings| {
        settings.task = "video".into();
        settings.video_task = "denoise".into();
        settings.selected_video_model_id = "frame_by_frame".into();
    });
    harness
}

fn has_step(plan: &AutopilotPlan, id: &str) -> bool {
    plan.change
        .as_ref()
        .is_some_and(|change| change.steps.iter().any(|step| step.step == id))
}

#[test]
fn scale_guard_only_keeps_already_upscaled_small_at_720_or_above() {
    for (side, expected) in [(256, "4"), (719, "4"), (720, "2"), (1024, "2")] {
        let harness = photo();
        harness.checked(json!({"upscale": {"level":"clear", "sure":true, "severity":0.7,
            "evidence":{"recommended_scale":2, "reason":"already_upscaled_small", "long_side":side}}}));
        let plan = serde_json::to_value(harness.plan()).unwrap();
        assert_eq!(explainer(&plan, "size")["chosen"], expected, "{side}px");
    }
}

#[test]
fn blur_with_noise_does_not_suggest_deblur() {
    let harness = photo();
    harness.checked(json!({"blur":found("clear", true), "noise":found("clear", true)}));
    let plan = serde_json::to_value(harness.plan()).unwrap();
    assert_eq!(explainer(&plan, "fix:blur")["action"], "skip");
}

#[test]
fn blur_without_noise_never_uses_full_strength() {
    let harness = photo();
    harness.checked(json!({
        "blur": {"severity": 0.85, "level": "strong", "sure": true, "evidence": {"kind": "motion"}},
        "noise": found("none", true),
    }));
    let plan = harness.plan();
    let fix = plan
        .change
        .unwrap()
        .fixes
        .into_iter()
        .find(|fix| fix.fix == "blur")
        .unwrap();
    assert_eq!(fix.model_id, "nafnet_gopro_deblur");
    assert_eq!(fix.strength, 0.7);
}

#[test]
fn soft_and_defocus_blur_suggests_natural_sharpen_full_not_nafnet() {
    for (level, kind) in [
        ("clear", "defocus"),
        ("strong", "defocus"),
        ("clear", "motion"),
    ] {
        let harness = photo();
        harness.checked(json!({
            "blur": {"severity": if level == "strong" { 0.8 } else { 0.55 }, "level": level, "sure": true, "evidence": {"kind": kind}},
            "noise": found("none", true),
        }));
        let plan = harness.plan();
        let change = plan.change.expect("expected sharpen plan");
        assert!(
            change.fixes.iter().all(|fix| fix.fix != "blur"),
            "{level}/{kind}: should not suggest NAFNet blur fix"
        );
        let sharpen = change
            .steps
            .iter()
            .find(|step| step.step == "sharpen")
            .unwrap_or_else(|| panic!("{level}/{kind}: expected Natural sharpen step"));
        assert_eq!(sharpen.model_id, None);
        assert_eq!(
            sharpen
                .params
                .as_ref()
                .and_then(|p| p.get("strength"))
                .and_then(Value::as_f64),
            Some(1.0),
            "{level}/{kind}"
        );
    }
}

#[test]
fn strong_directional_motion_blur_suggests_gopro_not_sharpen() {
    let harness = photo();
    harness.checked(json!({
        "blur": {"severity": 0.85, "level": "strong", "sure": true, "evidence": {"kind": "motion"}},
        "noise": found("none", true),
    }));
    let plan = harness.plan();
    let change = plan.change.expect("expected blur plan");
    let fix = change
        .fixes
        .iter()
        .find(|fix| fix.fix == "blur")
        .expect("expected blur fix");
    assert_eq!(fix.model_id, "nafnet_gopro_deblur");
    assert_eq!(fix.strength, 0.7);
    assert!(change.steps.iter().all(|step| step.step != "sharpen"));
}

#[test]
fn unflagged_blur_never_suggests_blur_or_sharpen() {
    for (level, sure) in [("none", true), ("slight", true), ("clear", false)] {
        let harness = photo();
        harness.checked(json!({
            "blur": {"severity": 0.3, "level": level, "sure": sure, "evidence": {"kind": "defocus"}},
            "noise": found("none", true),
        }));
        let plan = harness.plan();
        assert!(plan.change.as_ref().is_none_or(|change| {
            change.fixes.iter().all(|fix| fix.fix != "blur")
                && change.steps.iter().all(|step| step.step != "sharpen")
        }));
    }
}

#[test]
fn slight_defocus_does_not_start_a_deblur_chain() {
    let harness = photo();
    harness.checked(json!({
        "blur": {"severity": 0.3, "level": "slight", "sure": true, "evidence": {"kind": "defocus"}},
        "noise": found("none", true),
    }));
    assert!(harness
        .plan()
        .change
        .is_none_or(|change| change.fixes.iter().all(|fix| fix.fix != "blur")));
}

#[test]
fn halos_do_not_trigger_dehalo() {
    let harness = photo();
    harness.checked(json!({"halos":found("strong", true)}));
    assert!(!has_step(&harness.plan(), "dehalo"));
}

#[test]
fn stabilise_uses_the_lowest_level_for_jitter() {
    for (ratio, expected) in [
        (0.005, None),
        (0.008, Some("light")),
        (0.018, Some("medium")),
        (0.03, Some("strong")),
    ] {
        let harness = video();
        harness.checked(
            json!({"shake":{"level":"strong", "sure":true, "severity":0.9,
            "evidence":{"jitter_ratio":ratio, "smoothing":"strong"}}}),
        );
        let plan = harness.plan();
        let step = plan
            .change
            .as_ref()
            .and_then(|change| change.steps.iter().find(|step| step.step == "stabilise"));
        let smoothing = step
            .and_then(|step| step.params.as_ref())
            .and_then(|params| params["smoothing"].as_str());
        assert_eq!(smoothing, expected, "{ratio}");
    }
}

fn screen_recording() -> AutopilotPlan {
    let harness = video();
    harness.checked(json!({
        "content":{"level":"strong", "sure":true, "severity":0.9, "evidence":{"kind":"old_video", "subkind":"screen_recording"}},
        "scan":{"level":"strong", "sure":true, "severity":0.9, "evidence":{"scan":"interlaced"}},
        "shake":{"level":"strong", "sure":true, "severity":0.9, "evidence":{"jitter_ratio":0.03, "smoothing":"strong"}}
    }));
    harness.plan()
}

#[test]
fn screen_recordings_do_not_get_stabilise() {
    assert!(!has_step(&screen_recording(), "stabilise"));
}

#[test]
fn screen_recordings_do_not_get_deinterlaced() {
    assert!(!has_step(&screen_recording(), "deinterlace"));
}

#[test]
fn strong_unsure_video_noise_gets_temporal_denoise_at_100() {
    let harness = video();
    harness.checked(json!({"noise":found("strong", false)}));
    let plan = harness.plan();
    let step = plan
        .change
        .unwrap()
        .steps
        .into_iter()
        .find(|step| step.step == "temporal_denoise")
        .unwrap();
    assert_eq!(step.params.unwrap()["strength"], 100);
}

#[test]
fn temporal_denoise_stays_off_without_strong_noise_or_on_temporal_engines() {
    for (noise, engine) in [("clear", "frame_by_frame"), ("strong", "seedvr2_3b")] {
        let harness = video();
        harness.settings(|settings| settings.selected_video_model_id = engine.into());
        harness.checked(json!({"noise":found(noise, true), "shake":found("none", true)}));
        assert!(!has_step(&harness.plan(), "temporal_denoise"));
    }
}

#[test]
fn temporal_denoise_stays_off_with_strong_blockiness() {
    let harness = video();
    harness.checked(json!({
        "noise":found("strong", false),
        "jpeg":{"level":"strong", "sure":true, "severity":0.9, "evidence":{"table_quality":null, "grid_crops":8}},
        "shake":found("none", true)
    }));
    assert!(!has_step(&harness.plan(), "temporal_denoise"));
}

#[test]
fn video_blocking_never_gets_the_jpeg_fix() {
    // GD-4 (080-list): FBCNN gains 0.00 dB on H.264 blocking, so a video never gets it.
    let harness = video();
    harness.checked(json!({
        "jpeg":{"level":"strong", "sure":true, "severity":0.9, "evidence":{"table_quality":null, "grid_crops":8}},
        "shake":found("none", true)
    }));
    let change = harness.plan().change.unwrap_or_default();
    assert_ne!(change.model_id, FBCNN);
    assert!(
        change.fixes.iter().all(|fix| fix.fix != "jpeg"),
        "{:?}",
        change.fixes
    );

    // The same finding on a photo still gets it.
    let harness = photo();
    harness.checked(jpeg("strong"));
    let change = harness.plan().change.unwrap();
    assert!(change.model_id == FBCNN || change.fixes.iter().any(|fix| fix.fix == "jpeg"));
}

fn strict_photo(device: &str, memory: u64) -> Harness {
    let harness = photo();
    lock(&harness.state.capabilities).unwrap().devices = vec![DeviceInfo {
        id: device.into(),
        device_type: device.into(),
        total_memory: memory << 30,
        ..DeviceInfo::default()
    }];
    harness.settings(|settings| {
        settings.device_id = device.into();
        settings.suggest_look = serde_json::from_value(json!("strict")).unwrap();
    });
    harness
}

fn damaged_photo() -> Value {
    json!({"faces":found("strong", true), "lowlight":found("strong", true),
        "noise":found("strong", true), "jpeg":found("clear", true),
        "halos":found("strong", true), "text":found("strong", true)})
}

#[test]
fn strict_damaged_plan_uses_hat_l_and_only_faithful_fixes_and_steps() {
    let harness = strict_photo("mps", 16);
    lock(&harness.state.database)
        .unwrap()
        .update_media_probe(
            harness.photo.to_str().unwrap(),
            "image",
            256,
            192,
            1,
            0.0,
            0.0,
            "",
            "",
            "",
            true,
            "",
        )
        .unwrap();
    harness.checked(damaged_photo());
    let plan = harness.plan();
    let serialized = serde_json::to_value(&plan).unwrap();
    assert_eq!(serialized["faithful_available"], true);
    let change = plan.change.unwrap();
    assert_eq!(
        change.upscaler_model_id.as_deref(),
        Some("hat_l_x4_imagenet")
    );
    assert!(!change.fixes.is_empty());
    let catalog = serde_json::to_value(crate::catalog::bundled_catalog().unwrap()).unwrap();
    for fix in change.fixes {
        let model = catalog["models"]
            .as_array()
            .unwrap()
            .iter()
            .find(|model| model["model_id"] == fix.model_id)
            .unwrap();
        assert_eq!(model["detail"], "faithful");
        assert_eq!(fix.strength, 0.7);
    }
    assert!(change.steps.is_empty(), "{:?}", change.steps);
    assert!(!plan.look_available);
    assert!(plan
        .alternatives
        .iter()
        .all(|entry| entry.generative.is_none()));
}

#[test]
fn strict_uses_hat_s_on_cpu_or_low_memory() {
    for (device, memory) in [("cpu", 16), ("mps", 4)] {
        let harness = strict_photo(device, memory);
        harness.checked(damaged_photo());
        let plan = harness.plan();
        assert_eq!(
            plan.change.unwrap().upscaler_model_id.as_deref(),
            Some("hat_s_x4")
        );
    }
}

#[test]
fn strict_uses_hat_s_above_the_time_gate() {
    let harness = strict_photo("mps", 16);
    harness.checked(damaged_photo());
    let plan = harness.plan();
    assert_eq!(
        plan.change.unwrap().upscaler_model_id.as_deref(),
        Some("hat_s_x4")
    );
    let timing = plan.strict_timing.unwrap();
    assert!(timing.strict.seconds > timing.natural.unwrap().seconds);
}

#[test]
fn strict_compares_times_when_the_faithful_upscaler_is_already_selected() {
    let harness = strict_photo("cpu", 16);
    harness.settings(|settings| settings.selected_model_id = "hat_s_x4".into());
    harness.checked(json!({"noise":found("none", true), "blur":found("none", true)}));
    let plan = harness.plan();
    assert!(plan.change.is_none());
    let timing = plan.strict_timing.unwrap();
    assert!(timing.strict.seconds > timing.natural.unwrap().seconds);
}

#[test]
fn strict_preview_use_and_undo_exclude_existing_texture_and_generative_stages() {
    let harness = strict_photo("cpu", 16);
    harness.settings(|settings| {
        settings.fixes = vec!["noise".into()];
        settings.fix_stages = vec![FixStageSelection {
            fix: "noise".into(),
            model_id: "denoise_realplksr_1x".into(),
            ..Default::default()
        }];
        settings.step_stages = vec![
            StepStageSelection {
                step: "faces".into(),
                model_id: Some("localsr_faces_x1".into()),
                ..Default::default()
            },
            StepStageSelection {
                step: "remove".into(),
                model_id: Some("migan".into()),
                ..Default::default()
            },
            StepStageSelection {
                step: "colour".into(),
                model_id: Some("ddcolor_modelscope".into()),
                ..Default::default()
            },
            StepStageSelection {
                step: "dereflect".into(),
                ..Default::default()
            },
            StepStageSelection {
                step: "interpolate".into(),
                model_id: Some("rife_4_26".into()),
                ..Default::default()
            },
            StepStageSelection {
                step: "grain".into(),
                ..Default::default()
            },
            StepStageSelection {
                step: "lowlight".into(),
                model_id: Some("cidnet_lowlight".into()),
                ..Default::default()
            },
        ];
    });
    let before = lock(&harness.state.settings).unwrap().clone();
    harness.checked(json!({"noise":found("none", true), "blur":found("none", true)}));
    let plan = harness.plan();
    let photo = lock(&harness.state.database)
        .unwrap()
        .get_media("photo")
        .unwrap()
        .unwrap();
    let mut preview =
        crate::commands::preview_batch_input(&harness.state, &before, Some(&photo), &before.task)
            .unwrap();
    apply_alternative(&harness.state, "b", "photo", &plan.plan_id, &mut preview).unwrap();
    assert_eq!(preview.model_id, "hat_s_x4");
    assert!(preview.fix_stages.is_empty());
    assert!(preview.step_stages.is_empty());
    use_checked(&harness.state, &plan.plan_id).unwrap();
    {
        let after = lock(&harness.state.settings).unwrap();
        assert_eq!(after.selected_model_id, "hat_s_x4");
        assert!(after.fixes.is_empty());
        assert!(after.fix_stages.is_empty());
        assert!(after.step_stages.is_empty());
    }
    assert_eq!(
        harness.plan().applied.unwrap().kind.as_deref(),
        Some("strict")
    );
    undo_checked(&harness.state).unwrap();
    assert_eq!(
        serde_json::to_value(&*lock(&harness.state.settings).unwrap()).unwrap(),
        serde_json::to_value(before).unwrap(),
    );
}

#[test]
fn noise_rule_uses_0_7_when_check_does_not_separate_levels() {
    let harness = photo();
    harness.checked(json!({
        "content": {"level": "none", "sure": true, "severity": 0.0, "evidence": {"kind": "photo", "subkind": "", "monochrome": false, "tone": "colour", "film_grain": false}},
        "noise": {"severity": 1.0, "level": "strong", "sure": true, "evidence": {"crops_over": 9}},
        "jpeg": found("none", true),
    }));
    let fix = harness
        .plan()
        .change
        .expect("expected noise plan")
        .fixes
        .into_iter()
        .find(|fix| fix.fix == "noise")
        .expect("expected noise fix");
    assert_eq!(fix.strength, 0.7);
}

#[test]
fn jpeg_rule_uses_0_7_when_check_cannot_separate_heavy_from_moderate() {
    let harness = photo();
    harness.checked(json!({
        "content": {"level": "none", "sure": true, "severity": 0.0, "evidence": {"kind": "photo", "subkind": "", "monochrome": false, "tone": "colour", "film_grain": false}},
        "noise": found("none", true),
        "jpeg": {"severity": 1.0, "level": "strong", "sure": true, "evidence": {"grid_crops": 9}},
    }));
    let fix = harness
        .plan()
        .change
        .expect("expected jpeg plan")
        .fixes
        .into_iter()
        .find(|fix| fix.fix == "jpeg")
        .expect("expected jpeg fix");
    assert_eq!(fix.strength, 0.7);
}

#[test]
fn colour_offer_only_triggers_for_bw_never_for_tinted_or_colour() {
    for (monochrome, tone, expected_offer) in [
        (false, "colour", false),
        (true, "tinted", false),
        (true, "bw", true),
    ] {
        let harness = photo();
        harness.checked(json!({
            "content": {"level": "none", "sure": true, "severity": 0.0, "evidence": {"kind": "photo", "subkind": "", "monochrome": monochrome, "tone": tone, "film_grain": false}},
            "noise": found("none", true),
            "jpeg": found("none", true),
        }));
        let plan = harness.plan();
        assert_eq!(
            plan.notes.iter().any(|note| note.code == "colour_offer"),
            expected_offer,
            "monochrome={monochrome}, tone={tone}"
        );
        assert!(plan
            .change
            .as_ref()
            .is_none_or(|change| change.fixes.iter().all(|fix| fix.fix != "colour")));
    }
}

#[test]
fn lowlight_keeps_0_5_default_and_pairs_with_noise_when_flagged() {
    let harness = photo();
    harness.checked(json!({
        "content": {"level": "none", "sure": true, "severity": 0.0, "evidence": {"kind": "photo", "subkind": "", "monochrome": false, "tone": "colour", "film_grain": false}},
        "lowlight": {"severity": 0.829, "level": "strong", "sure": true, "evidence": {"median_luma": 26.0, "dark_share": 0.751}},
        "noise": {"severity": 1.0, "level": "strong", "sure": true, "evidence": {"crops_over": 9}},
        "jpeg": found("none", true),
    }));
    let change = harness
        .plan()
        .change
        .expect("expected lowlight + noise plan");
    let lowlight = change
        .steps
        .iter()
        .find(|step| step.step == "lowlight")
        .expect("expected lowlight step");
    assert_eq!(
        lowlight
            .params
            .as_ref()
            .and_then(|p| p.get("lowlight_strength"))
            .and_then(Value::as_f64),
        Some(0.5)
    );
    let noise = change
        .fixes
        .iter()
        .find(|fix| fix.fix == "noise")
        .expect("expected noise fix alongside lowlight");
    assert_eq!(noise.strength, 0.7);
    let reg = crate::steps::registry();
    let ll_phase = reg
        .phase_index(&reg.step("lowlight").unwrap().phase)
        .unwrap();
    let noise_phase = reg.phase_index(&reg.step("noise").unwrap().phase).unwrap();
    assert!(ll_phase < noise_phase, "lowlight must run before noise");
}

#[test]
fn text_step_skips_faithful_upscalers_and_uses_0_5_for_gan_upscalers() {
    let defects = json!({
        "content": {"level": "none", "sure": true, "severity": 0.0, "evidence": {"kind": "photo", "subkind": "", "monochrome": false, "tone": "colour", "film_grain": false}},
        "text": {"severity": 0.85, "level": "strong", "sure": true, "evidence": {"line_count": 4, "source": "dbnet"}},
        "upscale": {"severity": 0.8, "level": "strong", "sure": true, "evidence": {"recommended_scale": 4, "reason": "small", "long_side": 512}},
    });

    let gan = photo();
    gan.checked(defects.clone());
    let gan_text = gan
        .plan()
        .change
        .expect("expected plan")
        .steps
        .into_iter()
        .find(|step| step.step == "text")
        .expect("expected text step for GAN upscaler");
    assert_eq!(
        gan_text
            .params
            .as_ref()
            .and_then(|p| p.get("text_strength"))
            .and_then(Value::as_f64),
        Some(0.5)
    );

    for faithful_id in ["hat_l_x4_imagenet", "hat_s_x4"] {
        let faithful = photo();
        faithful.settings(|s| {
            s.preset_pins
                .insert("upscale/photo/best".into(), faithful_id.into());
        });
        faithful.checked(defects.clone());
        assert!(
            !has_step(&faithful.plan(), "text"),
            "{faithful_id}: must not auto-enable Text"
        );
    }

    let custom_faithful = photo();
    custom_faithful.settings(|s| {
        s.quality = "custom".into();
        s.selected_model_id = "hat_l_x4_imagenet".into();
    });
    custom_faithful.checked(defects);
    assert!(!has_step(&custom_faithful.plan(), "text"));
}

#[test]
fn denoise_plan_never_suggests_film_grain() {
    let harness = photo();
    harness.checked(json!({
        "content": {"level": "none", "sure": true, "severity": 0.0, "evidence": {"kind": "photo", "subkind": "", "monochrome": false, "tone": "colour", "film_grain": false}},
        "noise": {"severity": 1.0, "level": "strong", "sure": true, "evidence": {"crops_over": 9}},
    }));
    let plan = harness.plan();
    assert!(!has_step(&plan, "grain"));
}

#[test]
fn old_scan_does_not_change_rule_choices() {
    let harness = photo();
    let mut defects = damaged_photo();
    defects["content"] =
        json!({"level":"none", "sure":true, "severity":0.0, "evidence":{"kind":"photo"}});
    harness.checked(defects.clone());
    let before = serde_json::to_value(harness.plan().change).unwrap();
    defects["content"]["evidence"]["subkind"] = json!("old_scan");
    harness.checked(defects);
    assert_eq!(serde_json::to_value(harness.plan().change).unwrap(), before);
}
