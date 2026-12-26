use super::*;

const Q8: &str = "kandinsky_imagesr_2_q8";
const GIB: u64 = 1 << 30;

thread_local! {
    pub(super) static LOOK_TABLE: std::cell::RefCell<Option<String>> = const {
        std::cell::RefCell::new(None)
    };
}

fn table_data() -> Value {
    json!({
        "schema": 1,
        "measured": true,
        "data_version": "test-only",
        "model_id": Q8,
        "checkpoint": "404eb3855947839a6fba2b0db821648eebdfb7bcd92b92fca8a1bfb8a3972b97",
        "rules": [{
            "id": "fixture_4x",
            "live": true,
            "scale": 4,
            "creativity": "faithful",
            "trigger": "damage",
            "baseline": {
                "model_id": BEST_UPSCALER,
                "sha256": "a9db66c9b674c6a5025b6ef3bee71a57c33b8605d8a2de0980470f89002efbbe"
            },
            "evidence": {
                "n": 6, "kinds": 2, "delta_dists": -0.02, "delta_lpips": -0.02,
                "dists_win_rate": 0.7, "lpips_win_rate": 0.7, "delta_psnr_y": -2.0,
                "best_classical": {
                    "n": 6, "kinds": 2, "delta_dists": -0.02, "delta_lpips": -0.02,
                    "dists_win_rate": 0.7, "lpips_win_rate": 0.7, "delta_psnr_y": -2.0
                },
                "eye": { "pairs": 6, "preferred": 4, "changed_letters": 0, "changed_faces": 0 },
                "source_commit": "test", "metrics_file": "test metrics",
                "diagnosis_file": "test diagnosis", "eye_file": "test eye check",
                "ground_truth": true, "eye_approved": true
            }
        }]
    })
}

fn use_table(table: Value) {
    LOOK_TABLE.set(Some(table.to_string()));
}

fn fixture() -> Harness {
    let harness = Harness::with_features(&[
        FEATURE,
        "patch_preview",
        "precision_auto",
        crate::commands::PHOTO_BUNDLE_FEATURE,
    ]);
    {
        let mut catalog = lock(&harness.state.catalog).unwrap();
        for id in ["face_landmarker_bundle", "ppocrv4_text_detector"] {
            catalog
                .step_downloads
                .iter_mut()
                .find(|model| model.model_id == id)
                .unwrap()
                .installed = true;
        }
    }
    let mut caps = lock(&harness.state.capabilities).unwrap();
    caps.system_ram_total = 16 * GIB;
    caps.devices.push(DeviceInfo {
        id: "mps".into(),
        device_type: "mps".into(),
        name: "Apple M1 Pro".into(),
        total_memory: 16 * GIB,
        free_memory: 12 * GIB,
        ..DeviceInfo::default()
    });
    drop(caps);
    harness.settings(|s| {
        s.device_id = "mps".into();
        s.output_scale = 2;
    });
    lock(&harness.state.database)
        .unwrap()
        .update_media_probe(
            harness.photo.to_str().unwrap(),
            "image",
            256,
            256,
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
    harness.checked(photo_findings());
    harness
}

fn photo_findings() -> Value {
    json!({
        "noise": found("slight", true),
        "content": {"level": "none", "sure": true, "severity": 0.0, "evidence": {
            "kind": "photo", "subkind": "", "film_grain": false, "monochrome": false
        }},
        "faces": {"level": "none", "sure": true, "severity": 0.0, "evidence": {
            "count": 0, "source": "landmarker"
        }},
        "text": {"level": "none", "sure": true, "severity": 0.0, "evidence": {
            "source": "dbnet", "line_count": 0
        }},
        "upscale": {"level": "strong", "sure": true, "severity": 0.8, "evidence": {
            "recommended_scale": 4, "already_upscaled": false, "reason": "small",
            "hf_ratio": 0.3, "long_side": 256
        }},
        "blur": {"level": "none", "sure": true, "severity": 0.0, "evidence": {
            "kind": "none", "blurred_crops": 0, "sharp_crops": 9
        }},
        "lowlight": {"level": "none", "sure": true, "severity": 0.0, "evidence": {
            "median_luma": 110, "dark_share": 0.0
        }}
    })
}

fn set_look(harness: &Harness, look: &str) {
    let mut settings =
        serde_json::to_value(lock(&harness.state.settings).unwrap().clone()).unwrap();
    settings["suggest_look"] = json!(look);
    crate::commands::save_settings_checked(
        &harness.state,
        serde_json::from_value(settings).unwrap(),
    )
    .unwrap();
}

fn serialized(harness: &Harness) -> Value {
    serde_json::to_value(harness.plan()).unwrap()
}

fn more_detail(plan: &Value) -> Option<&Value> {
    plan["alternatives"]
        .as_array()?
        .iter()
        .find(|row| row["kind"] == "more_detail")
}

#[test]
fn h6_legacy_missing_look_is_natural_and_shipped_rules_stay_inert() {
    LOOK_TABLE.set(None);
    let shipped: Value =
        serde_json::from_str(include_str!("../../../resources/generative.json")).unwrap();
    let rules = shipped["rules"].as_array().unwrap();
    assert_eq!(rules.len(), 2);
    assert!(rules.iter().all(|rule| rule["live"] == false));
    let harness = fixture();
    let natural = serialized(&harness);
    let mut old_settings = serde_json::to_value(UiSettings::default()).unwrap();
    old_settings.as_object_mut().unwrap().remove("suggest_look");
    let loaded: UiSettings = serde_json::from_value(old_settings).unwrap();
    assert_eq!(
        serde_json::to_value(loaded).unwrap()["suggest_look"],
        "natural"
    );
    let mut old_plan = natural.clone();
    old_plan.as_object_mut().unwrap().remove("look_available");
    let loaded: AutopilotPlan = serde_json::from_value(old_plan).unwrap();
    assert_eq!(
        serde_json::to_value(loaded).unwrap()["look_available"],
        false
    );
    assert_eq!(natural["look_available"], false);
    set_look(&harness, " more ");
    assert!(more_detail(&serialized(&harness)).is_none());
    set_look(&harness, "more_detail");
    let changed = serialized(&harness);
    assert_eq!(changed["look_available"], false);
    assert!(more_detail(&changed).is_none());
    assert_eq!(natural["change"], changed["change"]);
    assert_ne!(natural["plan_id"], changed["plan_id"]);
}

#[test]
fn strict_suppresses_a_qualifying_more_detail_rule() {
    use_table(table_data());
    let harness = fixture();
    set_look(&harness, "more_detail");
    let before = serialized(&harness);
    assert!(more_detail(&before).is_some());

    set_look(&harness, "strict");
    let strict = serialized(&harness);
    assert_eq!(strict["faithful_available"], true);
    assert_eq!(strict["change"]["look"], "strict");
    assert_eq!(strict["look_available"], false);
    assert!(more_detail(&strict).is_none());
    assert_ne!(strict["plan_id"], before["plan_id"]);
    assert!(use_checked(
        &harness.state,
        more_detail(&before).unwrap()["plan_id"].as_str().unwrap()
    )
    .is_err());
}

#[test]
fn h6_best_look_preview_use_preserves_original_card_and_undo() {
    use_table(table_data());
    let harness = fixture();
    let natural = serialized(&harness);
    assert!(more_detail(&natural).is_none());
    set_look(&harness, "more_detail");
    let before = lock(&harness.state.settings).unwrap().clone();
    let plan = serialized(&harness);
    let row = more_detail(&plan).unwrap_or_else(|| panic!("missing alternative: {plan}"));
    assert_eq!(plan["look_available"], true);
    for field in ["change", "reason", "state", "findings", "estimate"] {
        assert_eq!(natural[field], plan[field], "{field}");
    }
    assert_ne!(natural["plan_id"], plan["plan_id"]);
    assert_eq!(
        row["generative"],
        json!({"model_id": Q8, "creativity": "faithful"})
    );
    let bundle = lock(&harness.state.catalog).unwrap().photo_models[0].clone();
    assert_eq!(bundle.model_id, Q8);
    assert!(bundle.total_size_bytes > 0);
    assert_eq!(row["download_bytes"], bundle.total_size_bytes);
    let id = row["plan_id"].as_str().unwrap();
    let (_, mut preview) = estimate_plan_input(&harness.state, id).unwrap();
    assert_eq!(preview.model_id, Q8);
    assert_eq!(preview.primary_params.as_ref().unwrap()["creativity"], 0);
    preview.model_id = BEST_UPSCALER.into();
    preview.primary_params = None;
    apply_alternative(&harness.state, "b", "photo", id, &mut preview).unwrap();
    assert_eq!(preview.model_id, Q8);
    assert_eq!(preview.primary_params.as_ref().unwrap()["creativity"], 0);
    assert_eq!(
        serde_json::to_value(&*lock(&harness.state.settings).unwrap()).unwrap(),
        serde_json::to_value(&before).unwrap()
    );
    use_checked(&harness.state, id).unwrap();
    let applied = serialized(&harness);
    assert_eq!(applied["check"], "checked", "{applied}");
    assert_eq!(applied["state"], "matches");
    for field in ["plan_id", "change", "reason", "findings", "estimate"] {
        assert_eq!(applied[field], plan[field], "{field}");
    }
    assert_eq!(applied["applied"]["kind"], "more_detail");
    assert_eq!(applied["applied"]["plan_id"], id);
    assert!(more_detail(&applied).is_none());
    assert_eq!(lock(&harness.state.settings).unwrap().selected_model_id, Q8);
    undo_checked(&harness.state).unwrap();
    assert_eq!(
        serde_json::to_value(&*lock(&harness.state.settings).unwrap()).unwrap(),
        serde_json::to_value(&before).unwrap()
    );
    assert_eq!(more_detail(&serialized(&harness)).unwrap()["plan_id"], id);
}

#[test]
fn h6_same_size_balanced_has_its_own_scale_and_undoes_creativity() {
    let mut table = table_data();
    let rule = &mut table["rules"][0];
    rule["scale"] = json!(1);
    rule["creativity"] = json!("balanced");
    rule["trigger"] = json!("already_upscaled");
    rule.as_object_mut().unwrap().remove("baseline");
    use_table(table);
    let harness = fixture();
    harness.settings(|s| {
        s.output_scale = 4;
        s.primary_params = Some(serde_json::from_value(json!({"creativity": 8})).unwrap());
    });
    lock(&harness.state.database)
        .unwrap()
        .update_media_probe(
            harness.photo.to_str().unwrap(),
            "image",
            768,
            512,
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
    let mut defects = photo_findings();
    defects["upscale"]["evidence"]["already_upscaled"] = json!(true);
    defects["upscale"]["evidence"]["reason"] = json!("already_upscaled_small");
    defects["upscale"]["evidence"]["long_side"] = json!(768);
    defects["upscale"]["evidence"]["recommended_scale"] = json!(2);
    harness.checked(defects);
    set_look(&harness, "more_detail");
    let before = lock(&harness.state.settings).unwrap().clone();
    let plan = serialized(&harness);
    assert_eq!(plan["change"]["output_scale"], 2);
    let row = more_detail(&plan).expect("same size fixture offers");
    assert_eq!(row["change"]["output_scale"], 1);
    let id = row["plan_id"].as_str().unwrap();
    let (_, estimated) = estimate_plan_input(&harness.state, id).unwrap();
    assert_eq!(
        (
            estimated.output_scale,
            estimated.task.as_str(),
            estimated.model_id.as_str()
        ),
        (1, "upscale", Q8)
    );
    let photo = lock(&harness.state.database)
        .unwrap()
        .get_media("photo")
        .unwrap()
        .unwrap();
    let mut preview =
        crate::commands::preview_batch_input(&harness.state, &before, Some(&photo), &before.task)
            .unwrap();
    apply_alternative(&harness.state, "b", "photo", id, &mut preview).unwrap();
    assert_eq!(
        (
            preview.output_scale,
            preview.task.as_str(),
            preview.model_id.as_str()
        ),
        (1, "upscale", Q8)
    );
    assert_eq!(preview.primary_params.unwrap()["creativity"], 4);
    use_checked(&harness.state, id).unwrap();
    let after = lock(&harness.state.settings).unwrap().clone();
    assert_eq!(
        (
            after.output_scale,
            after.task.as_str(),
            after.selected_model_id.as_str()
        ),
        (1, "upscale", Q8)
    );
    assert_eq!(after.primary_params.unwrap()["creativity"], 4);
    assert_eq!(serialized(&harness)["change"], plan["change"]);
    undo_checked(&harness.state).unwrap();
    assert_eq!(
        serde_json::to_value(&*lock(&harness.state.settings).unwrap()).unwrap(),
        serde_json::to_value(&before).unwrap()
    );
}

#[test]
fn h6_manual_kandinsky_selection_still_refuses_with_main_model() {
    use_table(table_data());
    let harness = fixture();
    set_look(&harness, "more_detail");
    let mut settings = lock(&harness.state.settings).unwrap().clone();
    settings.selected_model_id = Q8.into();
    crate::commands::save_settings_checked(&harness.state, settings).unwrap();
    let manual = serialized(&harness);
    assert_eq!(manual["check"], "not_offered");
    assert_eq!(
        manual["reason"],
        json!({"code": "main_model", "args": {"model_id": Q8}})
    );
    assert!(manual["applied"].is_null());
}

#[test]
fn h6_look_and_table_changes_invalidate_use_and_preview() {
    use_table(table_data());
    let harness = fixture();
    set_look(&harness, "more_detail");
    let plan = serialized(&harness);
    let id = more_detail(&plan)
        .expect("live fixture offers")
        .get("plan_id")
        .unwrap()
        .as_str()
        .unwrap();
    let (_, mut preview) = estimate_plan_input(&harness.state, id).unwrap();
    set_look(&harness, "natural");
    assert_ne!(serialized(&harness)["plan_id"], plan["plan_id"]);
    let stale = |preview: &mut StartBatchInput| {
        assert!(matches!(
            use_checked(&harness.state, id),
            Err(AppError::Validation(ref text)) if text == CHANGED
        ));
        assert!(matches!(
            apply_alternative(&harness.state, "b", "photo", id, preview),
            Err(AppError::Validation(ref text)) if text == CHANGED
        ));
    };
    stale(&mut preview);
    set_look(&harness, "more_detail");
    let mut next = table_data();
    next["data_version"] = json!("test-next");
    use_table(next);
    let changed = serialized(&harness);
    assert_ne!(changed["plan_id"], plan["plan_id"]);
    assert_ne!(more_detail(&changed).unwrap()["plan_id"], id);
    stale(&mut preview);
}

fn assert_refused(harness: &Harness, code: &str, args: Value) {
    let plan = serialized(harness);
    assert!(more_detail(&plan).is_none(), "{code}: {plan}");
    assert_eq!(plan["look_available"], false, "{code}: {plan}");
    assert!(
        plan["notes"]
            .as_array()
            .unwrap()
            .contains(&json!({"code": code, "args": args})),
        "{code}: {plan}"
    );
}

#[test]
fn h6_never_cases_use_photo_check_readings_and_exact_args() {
    use_table(table_data());
    let harness = fixture();
    set_look(&harness, "more_detail");
    for (pointer, value, code, args) in [
        (
            "/faces/evidence/count",
            json!(1),
            "faces",
            json!({"count": 1}),
        ),
        (
            "/faces/sure",
            json!(false),
            "face_detector_missing",
            json!({}),
        ),
        (
            "/faces/evidence/source",
            json!("haar"),
            "face_detector_missing",
            json!({"source":"haar"}),
        ),
        (
            "/faces/evidence/source",
            Value::Null,
            "face_detector_missing",
            json!({}),
        ),
        (
            "/text/level",
            json!("slight"),
            "text",
            json!({"level":"slight","line_count":0,"source":"dbnet"}),
        ),
        (
            "/text/evidence/source",
            json!("strokes"),
            "text_detector_missing",
            json!({"source":"strokes"}),
        ),
        (
            "/content/evidence/kind",
            json!("illustration"),
            "not_photo",
            json!({"content":"illustration"}),
        ),
        (
            "/content/evidence/kind",
            json!("film"),
            "not_photo",
            json!({"content":"film"}),
        ),
        (
            "/content/evidence/kind",
            json!("document"),
            "not_photo",
            json!({"content":"document"}),
        ),
        (
            "/content/evidence/subkind",
            json!("anime"),
            "not_photo",
            json!({"content":"anime"}),
        ),
        (
            "/content/evidence/subkind",
            json!("old_scan"),
            "old_scan",
            json!({}),
        ),
        (
            "/content/evidence/subkind",
            json!("astro"),
            "astro",
            json!({}),
        ),
        (
            "/content/evidence/monochrome",
            json!(true),
            "monochrome",
            json!({}),
        ),
        (
            "/content/evidence/film_grain",
            json!(true),
            "film_grain",
            json!({}),
        ),
        (
            "/lowlight/evidence/median_luma",
            json!(200),
            "bright",
            json!({"median_luma":200}),
        ),
        (
            "/upscale/evidence/hf_ratio",
            Value::Null,
            "look_evidence_missing",
            json!({"field":"upscale.hf_ratio"}),
        ),
        (
            "/upscale/evidence/long_side",
            Value::Null,
            "look_evidence_missing",
            json!({"field":"upscale.long_side"}),
        ),
    ] {
        let mut defects = photo_findings();
        *defects.pointer_mut(pointer).unwrap() = value;
        harness.checked(defects);
        assert_refused(&harness, code, args);
    }
    let mut defects = photo_findings();
    defects["blur"]["evidence"] = json!({"kind":"defocus","blurred_crops":6,"sharp_crops":0});
    defects["lowlight"]["evidence"]["dark_share"] = json!(0.05);
    harness.checked(defects);
    assert_refused(
        &harness,
        "astro",
        json!({"dark_share":0.05,"blurred_crops":6,"sharp_crops":0}),
    );
    for detector in ["faces", "text"] {
        let mut defects = photo_findings();
        defects.as_object_mut().unwrap().remove(detector);
        harness.checked(defects);
        let (code, args) = if detector == "faces" {
            ("face_detector_missing", json!({}))
        } else {
            ("text_detector_missing", json!({}))
        };
        assert_refused(&harness, code, args);
    }
    harness.checked(photo_findings());
    for (id, code, args) in [
        ("face_landmarker_bundle", "face_detector_missing", json!({})),
        (
            "ppocrv4_text_detector",
            "text_detector_missing",
            json!({"source":"dbnet"}),
        ),
    ] {
        let installed = |installed| {
            lock(&harness.state.catalog)
                .unwrap()
                .step_downloads
                .iter_mut()
                .find(|model| model.model_id == id)
                .unwrap()
                .installed = installed;
        };
        installed(false);
        assert_refused(&harness, code, args);
        installed(true);
    }
    lock(&harness.state.database)
        .unwrap()
        .update_media_probe(
            harness.photo.to_str().unwrap(),
            "video",
            256,
            256,
            60,
            30.0,
            2.0,
            "",
            "",
            "",
            true,
            "",
        )
        .unwrap();
    harness.checked(photo_findings());
    assert_refused(&harness, "video", json!({}));
}

#[test]
fn h6_admission_and_download_use_runtime_limits_and_bundle_status() {
    use_table(table_data());
    let harness = fixture();
    set_look(&harness, "more_detail");
    for device in ["cpu", "directml", "openvino", "npu", "xpu", "neural-engine"] {
        harness.settings(|s| s.device_id = device.into());
        assert_refused(&harness, "device", json!({"device":device}));
    }
    harness.settings(|s| s.device_id = "mps".into());
    lock(&harness.state.capabilities).unwrap().system_ram_total = 15 * GIB;
    assert_refused(
        &harness,
        "memory",
        json!({"needs_mb":16384,"has_mb":15360,"shared_memory":true}),
    );
    for kind in ["cuda", "rocm"] {
        harness.settings(|s| s.device_id = "cuda:0".into());
        let mut caps = lock(&harness.state.capabilities).unwrap();
        caps.devices.retain(|device| device.id != "cuda:0");
        caps.devices.push(DeviceInfo {
            id: "cuda:0".into(),
            device_type: kind.into(),
            name: "test GPU".into(),
            total_memory: 4 * GIB,
            free_memory: GIB,
            ..DeviceInfo::default()
        });
        drop(caps);
        assert_refused(
            &harness,
            "memory",
            json!({"needs_mb":1899,"has_mb":1024,"shared_memory":false}),
        );
        lock(&harness.state.capabilities)
            .unwrap()
            .devices
            .last_mut()
            .unwrap()
            .free_memory = 2 * GIB;
        let plan = serialized(&harness);
        let row = more_detail(&plan).expect("4 GiB runtime tier can fit");
        let bundle_bytes = lock(&harness.state.catalog).unwrap().photo_models[0].total_size_bytes;
        assert_eq!(row["download_bytes"], bundle_bytes);
        assert!(row["notes"].as_array().unwrap().contains(
            &json!({"code":"fits","args":{"needs_mb":1899,"has_mb":2048,"shared_memory":false}})
        ));
        lock(&harness.state.catalog).unwrap().photo_models[0].installed = true;
        assert_eq!(
            more_detail(&serialized(&harness)).unwrap()["download_bytes"],
            0
        );
        lock(&harness.state.catalog).unwrap().photo_models[0].installed = false;
    }
}

#[test]
fn h6_only_live_measured_rules_passing_every_gate_can_offer() {
    use_table(table_data());
    let harness = fixture();
    set_look(&harness, "more_detail");
    assert!(
        more_detail(&serialized(&harness)).is_some(),
        "exact quality bounds pass"
    );
    for (pointer, value) in [
        ("/rules/0/live", json!(false)),
        ("/measured", json!(false)),
        ("/schema", json!(2)),
        ("/checkpoint", json!("different bundle")),
        ("/rules/0/baseline/sha256", json!("different checkpoint")),
        ("/rules/0/evidence/n", json!(5)),
        ("/rules/0/evidence/kinds", json!(1)),
        ("/rules/0/evidence/delta_dists", json!(-0.019)),
        ("/rules/0/evidence/delta_lpips", json!(-0.019)),
        ("/rules/0/evidence/dists_win_rate", json!(0.69)),
        ("/rules/0/evidence/lpips_win_rate", json!(0.69)),
        ("/rules/0/evidence/delta_psnr_y", json!(-2.01)),
        ("/rules/0/evidence/eye/pairs", json!(0)),
        ("/rules/0/evidence/eye/preferred", json!(3)),
        ("/rules/0/evidence/eye/changed_letters", json!(1)),
        ("/rules/0/evidence/eye/changed_faces", json!(1)),
        ("/rules/0/evidence/ground_truth", json!(false)),
        ("/rules/0/evidence/eye_approved", json!(false)),
        ("/rules/0/evidence", Value::Null),
        ("/rules/0/evidence/delta_lpips", Value::Null),
        ("/rules/0/evidence/source_commit", json!("")),
        (
            "/rules/0/evidence/best_classical/delta_dists",
            json!(-0.019),
        ),
    ] {
        let mut table = table_data();
        *table.pointer_mut(pointer).unwrap() = value;
        use_table(table);
        let plan = serialized(&harness);
        assert!(more_detail(&plan).is_none(), "{pointer}");
        assert_eq!(plan["look_available"], false, "{pointer}");
    }
    use_table(table_data());
    for quality in ["quick", "custom"] {
        harness.settings(|s| s.quality = quality.into());
        assert!(more_detail(&serialized(&harness)).is_none(), "{quality}");
    }
    harness.settings(|s| s.quality = "best".into());
    let mut defects = photo_findings();
    defects["noise"]["level"] = json!("none");
    harness.checked(defects);
    assert!(
        more_detail(&serialized(&harness)).is_none(),
        "without matching damage"
    );
    harness.checked(photo_findings());
    assert!(
        more_detail(&serialized(&harness)).is_some(),
        "matching damage"
    );
}

fn total_for(harness: &Harness, rate: f64) -> f64 {
    let photo = lock(&harness.state.database)
        .unwrap()
        .get_media("photo")
        .unwrap()
        .unwrap();
    let settings = lock(&harness.state.settings).unwrap().clone();
    let mut input =
        crate::commands::preview_batch_input(&harness.state, &settings, Some(&photo), "upscale")
            .unwrap();
    input.output_scale = 4;
    input.model_id = Q8.into();
    let estimate = || {
        crate::commands::estimate_start_answer(&harness.state, vec!["photo".into()], input.clone())
            .unwrap()
            .unwrap()
    };
    let initial = estimate();
    let overhead = initial.seconds - initial.parts[0].seconds;
    let model_sha256 =
        crate::speeds::model_digest(&lock(&harness.state.catalog).unwrap(), Q8).unwrap();
    lock(&harness.state.database)
        .unwrap()
        .record_speed(&crate::speeds::Sample {
            key: crate::speeds::SpeedKey {
                model_id: Q8.into(),
                model_sha256,
                device: "mps".into(),
                backend: "mps".into(),
                precision: "bf16".into(),
                tile: 1024,
                halo: 0,
                unit: "tile1024_x4".into(),
            },
            point: crate::speeds::SpeedPoint {
                seconds: rate - overhead,
                measured_at: 0,
                ..Default::default()
            },
            source: crate::speeds::MeasuredSource::Probe,
        })
        .unwrap();
    estimate().seconds
}

#[test]
fn h6_twenty_minute_limit_uses_whole_job_estimate_and_slow_reason() {
    use_table(table_data());
    for seconds in [1199.0, 1200.0, 1201.0] {
        let harness = fixture();
        set_look(&harness, "more_detail");
        assert_eq!(total_for(&harness, seconds), seconds, "H2 fixture");
        let plan = serialized(&harness);
        if seconds <= 1200.0 {
            assert_eq!(
                more_detail(&plan).expect("at or below ceiling")["estimate"]["seconds"],
                seconds
            );
            assert!(plan["more_detail_too_slow"].is_null());
        } else {
            assert!(more_detail(&plan).is_none());
            assert_eq!(plan["more_detail_too_slow"]["seconds"], seconds);
            assert!(plan["notes"].as_array().unwrap().contains(
                &json!({"code":"more_detail_too_slow","args":{"seconds":seconds,"limit_seconds":1200.0}})
            ));
        }
    }
}
