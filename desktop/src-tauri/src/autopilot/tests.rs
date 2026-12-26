use std::sync::mpsc;

use super::*;
use crate::{
    paths::AppPaths,
    types::{DeviceInfo, EngineInfo, PatchRegion, StepStageSelection},
};

#[path = "tests/look.rs"]
mod look_tests;
#[path = "tests/rules.rs"]
mod rules_tests;

pub(super) fn look_table_json() -> Option<String> {
    look_tests::LOOK_TABLE.with(|table| table.borrow().clone())
}

const NAFNET: &str = "nafnet_sidd_width64";
const SCUNET: &str = "scunet_color_real_psnr";
const FBCNN: &str = "fbcnn_color";
const BEST_UPSCALER: &str = "realplksr_nomoswebphoto_x4";
const QUICK_UPSCALER: &str = "localsr_quick_x4_v1";
const FEATURES: [&str; 5] = [
    FEATURE,
    "fix_strength",
    "stage_params_and_masks",
    "image_multi_fix",
    "patch_preview",
];

fn shipped_preset_upscaler(content: &str) -> Option<String> {
    let catalog = crate::catalog::bundled_catalog().unwrap();
    let harness = Harness::new();
    let media = lock(&harness.state.database).unwrap().list_media().unwrap();
    let inputs = Inputs {
        table: table(),
        catalog: &catalog,
        settings: &UiSettings::default(),
        capabilities: &CapabilityInfo::default(),
        features: &[],
        selected: vec![&media[0]],
        busy: false,
    };
    choose_preset_upscaler(&inputs, "best", content)
        .0
        .map(|model| model.model_id.clone())
}

#[test]
fn shipped_catalog_recognizes_upscalers_by_stage() {
    let catalog = crate::catalog::bundled_catalog().unwrap();
    let missed: Vec<_> = catalog
        .models
        .iter()
        .filter(|model| {
            !model.is_coming_soon() && model.stage == "upscale" && model.native_scale > 1
        })
        .filter(|model| !upscale_model(model))
        .map(|model| model.model_id.as_str())
        .collect();
    let text = catalog
        .models
        .iter()
        .find(|model| model.model_id == "localsr_text_v3")
        .unwrap();
    assert!(!upscale_model(text));
    assert!(missed.is_empty(), "{missed:?}");
}

#[test]
fn shipped_catalog_picks_best_photo_upscaler() {
    assert_eq!(
        shipped_preset_upscaler("photo").as_deref(),
        Some(BEST_UPSCALER)
    );
}

#[test]
fn shipped_catalog_picks_best_illustration_upscaler() {
    assert_eq!(
        shipped_preset_upscaler("illustration").as_deref(),
        Some("esrgan_hfa2k_x4")
    );
}

struct Harness {
    directory: tempfile::TempDir,
    state: Arc<AppState>,
    sent: mpsc::Receiver<String>,
    photo: std::path::PathBuf,
}

impl Harness {
    fn new() -> Self {
        Self::with_features(&FEATURES)
    }

    fn with_features(features: &[&str]) -> Self {
        let directory = tempfile::tempdir().unwrap();
        let state = Arc::new(AppState::from_paths(AppPaths::under(directory.path())).unwrap());
        let photo = directory.path().join("IMG_0412.jpg");
        std::fs::write(&photo, "a photo").unwrap();
        state.grants.grant_media_file(&photo);
        {
            let database = lock(&state.database).unwrap();
            database
                .insert_media("photo", photo.to_str().unwrap(), "IMG_0412.jpg", "image")
                .unwrap();
            database
                .update_media_probe(
                    photo.to_str().unwrap(),
                    "image",
                    4000,
                    3000,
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
        }
        *lock(&state.engine).unwrap() = Some(EngineInfo {
            protocol_version: 1,
            minimum_protocol_version: 1,
            engine_id: "test".into(),
            engine_version: "1".into(),
            features: features.iter().map(|f| (*f).to_owned()).collect(),
            model_formats: Vec::new(),
            video_engines: Vec::new(),
        });
        {
            let mut settings = lock(&state.settings).unwrap();
            settings.suggestions = true;
            settings.task = "upscale".into();
            settings.quality = "best".into();
            settings.content = "photo".into();
            settings.output_scale = 4;
            settings.selected_model_id = BEST_UPSCALER.into();
            settings.device_id = "cpu".into();
            settings.fix_stages.clear();
            settings.fixes.clear();
        }
        {
            let mut catalog = lock(&state.catalog).unwrap();
            if let Some(model) = catalog
                .models
                .iter_mut()
                .find(|m| m.model_id == "localsr_diagnosis_v2")
            {
                model.installed = true;
                model.installed_path = Some("/models/localsr_diagnosis_v2.onnx".into());
            }
        }
        let (sender, sent) = mpsc::channel();
        *lock(&state.worker.sender).unwrap() = Some(sender);
        Self {
            directory,
            state,
            sent,
            photo,
        }
    }

    fn settings(&self, change: impl FnOnce(&mut UiSettings)) {
        change(&mut lock(&self.state.settings).unwrap());
    }

    fn install(&self, model_id: &str) {
        let mut catalog = lock(&self.state.catalog).unwrap();
        let model = catalog
            .models
            .iter_mut()
            .find(|model| model.model_id == model_id)
            .unwrap();
        model.installed = true;
        model.installed_path = Some(self.photo.to_string_lossy().into_owned());
    }

    fn sent(&self) -> Vec<Value> {
        self.sent
            .try_iter()
            .map(|line| serde_json::from_str(&line).unwrap())
            .collect()
    }

    fn plan(&self) -> AutopilotPlan {
        current_plan(&self.state).unwrap().plan.unwrap()
    }

    /// Asks for a check and returns the request the engine received.
    fn ask(&self) -> Value {
        request_checked(&self.state, "photo").unwrap();
        let mut sent = self.sent();
        assert_eq!(sent.len(), 1, "{sent:?}");
        sent.remove(0)
    }

    fn answer(&self, request: &Value, defects: Value) {
        self.answer_about(request, defects, identity_on_disk(&self.photo).unwrap());
    }

    fn answer_about(&self, request: &Value, defects: Value, identity: FileIdentity) {
        let data = &request["data"];
        let envelope = WorkerEnvelope {
            message_type: "diagnosis".into(),
            data: json!({
                "request_id": data["request_id"], "generation": data["generation"],
                "media_path": data["media_path"], "file_identity": identity,
                "schema": 1, "preprocessing": "p1", "model_id": data["model_id"],
                "calibration": "c1", "defects": defects,
                "regions": [{"x": 1024, "y": 768, "size": 224, "noise": 0.78, "jpeg": 0.28}],
                "elapsed_seconds": 0.31,
            }),
        };
        apply_message(&self.state, &envelope).unwrap();
    }

    /// A check that found what `defects` says, answered.
    fn checked(&self, defects: Value) {
        let request = self.ask();
        self.answer(&request, defects);
    }
}

fn found(level: &str, sure: bool) -> Value {
    json!({"severity": 0.7, "level": level, "sure": sure, "evidence": {"iso": 6400}})
}

fn noise(level: &str) -> Value {
    json!({"noise": found(level, true), "jpeg": found("none", true)})
}

fn jpeg(level: &str) -> Value {
    json!({"noise": found("none", true), "jpeg": found(level, true)})
}

fn args(plan: &AutopilotPlan, key: &str) -> Value {
    plan.reason.args.get(key).cloned().unwrap_or(Value::Null)
}

fn explainer(plan: &Value, element: &str) -> Value {
    plan["explain"]
        .as_array()
        .and_then(|items| items.iter().find(|item| item["element"] == element))
        .unwrap_or_else(|| panic!("no explanation for {element}: {plan}"))
        .clone()
}

#[test]
fn apx_contract_c36_table_reports_the_winning_cell_pin_places_and_h2_time() {
    let harness = Harness::new();
    harness.install(NAFNET);
    harness.settings(|s| {
        s.preset_pins.insert("fix/noise/best".into(), NAFNET.into());
    });
    harness.checked(json!({
        "noise": {"severity": 0.9, "level": "strong", "sure": true, "evidence": {"crops_over": 1}},
        "jpeg": found("clear", true)
    }));
    let plan = serde_json::to_value(harness.plan()).unwrap();
    let fix = explainer(&plan, "fix:noise");
    assert_eq!(fix["action"], "set");
    assert_eq!(fix["chosen"], NAFNET);
    let because = fix["because"].as_array().unwrap();
    let args = |code: &str| &because.iter().find(|why| why["code"] == code).unwrap()["args"];
    assert_eq!(args("pinned")["slot"], "fix/noise/best");
    assert_eq!(args("found")["places"], 1);
    assert_eq!(args("found")["of"], 1);
    let cell = table()
        .cell("best", 4, "noise/nafnet_sidd_width64/1", "strong", "clear")
        .unwrap();
    assert_eq!(args("helped")["count"], cell.count);
    assert_eq!(
        args("helped")["helped_count"],
        (cell.chance_helps * f64::from(cell.count)).round() as u32
    );
    assert_eq!(args("net")["gain"], cell.gain);
    assert!(fix["estimate"]["seconds"]
        .as_f64()
        .is_some_and(|value| value > 0.0));
    assert_eq!(explainer(&plan, "fix:jpeg")["action"], "skip");
}

#[test]
fn apx_contract_c36_recipe_reports_selected_and_refused_models_and_skipped_steps() {
    let harness = Harness::new();
    lock(&harness.state.capabilities).unwrap().devices = vec![DeviceInfo {
        id: "cpu".into(),
        device_type: "cpu".into(),
        total_memory: 4 << 30,
        ..DeviceInfo::default()
    }];
    harness.settings(|s| {
        s.preset_pins
            .insert("upscale/photo/best".into(), "hat_s_x4".into());
    });
    harness.checked(json!({
        "content": {"level": "strong", "sure": true, "severity": 0.9, "evidence": {"kind": "photo", "film_grain": true}},
        "noise": found("clear", true),
        "upscale": {"level": "clear", "sure": true, "severity": 0.7, "evidence": {"recommended_scale": 2, "reason": "medium", "megapixels": 12.0, "long_side": 4000}},
        "faces": {"level": "slight", "sure": true, "severity": 0.28, "evidence": {"count": 1, "min_face_px": 500, "needs_restore": false}},
        "lowlight": found("strong", true)
    }));
    let plan = serde_json::to_value(harness.plan()).unwrap();
    let upscale = explainer(&plan, "upscaler");
    assert_eq!(upscale["chosen"], "hat_s_x4");
    let pin = upscale["because"]
        .as_array()
        .unwrap()
        .iter()
        .find(|why| why["code"] == "pinned")
        .unwrap();
    assert_eq!(pin["args"]["slot"], "upscale/photo/best");
    let heavy = upscale["rejected"]
        .as_array()
        .unwrap()
        .iter()
        .find(|entry| entry["id"] == "hat_l_x4_imagenet")
        .unwrap();
    assert_eq!(
        heavy["reason"],
        json!({"code":"too_heavy","args":{"needs_mb":6000,"has_mb":4096,"shared_memory":true}})
    );
    assert_eq!(
        explainer(&plan, "size")["because"][0]["args"]["long_side"],
        4000
    );
    assert_eq!(
        explainer(&plan, "fix:noise")["because"][0]["code"],
        "film_grain_kept"
    );
    assert_eq!(
        explainer(&plan, "step:faces")["because"][0]["code"],
        "faces_sharp"
    );
    assert_eq!(
        explainer(&plan, "step:lowlight")["because"][0]["code"],
        "engine_lacks"
    );
}

#[test]
fn apx_contract_c36_keeps_the_legacy_hash_and_hashes_the_new_upscaler_choice() {
    let harness = Harness::new();
    let catalog = lock(&harness.state.catalog).unwrap().clone();
    let settings = lock(&harness.state.settings).unwrap().clone();
    let media = lock(&harness.state.database).unwrap().list_media().unwrap();
    let features = FEATURES.map(str::to_owned);
    let inputs = Inputs {
        table: table(),
        catalog: &catalog,
        settings: &settings,
        capabilities: &CapabilityInfo::default(),
        features: &features,
        selected: vec![&media[0]],
        busy: false,
    };
    let mut key = key(123);
    key.model_sha256 = diagnosis_model(&catalog).unwrap().sha256.clone();
    let mut book = AutopilotBook::default();
    for (defects, expected) in [
        (noise("strong"), "361ccf34877b417fdde324cf56c7de96"),
        (
            json!({"upscale": {"severity": 0.9,"sure": true,"level": "strong","evidence": {"recommended_scale": 2, "reason": "medium"}}}),
            "537ee2a7e51da044d48cdf6f2e7ed458",
        ),
    ] {
        let defects = serde_json::from_value::<BTreeMap<String, Defect>>(defects).unwrap();
        book.remember(
            key.clone(),
            Findings {
                findings: findings_of(defects),
                regions: vec![],
            },
        );
        let plan =
            plan_for_with_model(&inputs, &mut book, Some(&key.identity), None, false).unwrap();
        assert_eq!(plan.plan_id, expected);
    }
}

fn apx_best_quicker_fixture() -> Harness {
    let harness = Harness::with_features(&[
        FEATURE,
        "fix_strength",
        "stage_params_and_masks",
        "patch_preview",
        "image_16bit",
        crate::target_size::FEATURE,
    ]);
    harness.settings(|s| {
        s.preset_pins
            .insert("upscale/photo/best".into(), "hat_s_x4".into());
        s.preset_pins
            .insert("upscale/photo/quick".into(), QUICK_UPSCALER.into());
        s.target_size = Some(crate::target_size::TargetSizeSetting {
            kind: "long_edge".into(),
            pixels: 12_000,
            ..Default::default()
        });
        s.output_scale = 3;
        s.output_format = "tif".into();
        s.output_bit_depth = 16;
        s.tile_size = 256;
        s.precision = "fp32".into();
    });
    for (id, seconds) in [("hat_s_x4", 2.0), (QUICK_UPSCALER, 0.03)] {
        harness.install(id);
        let model = lock(&harness.state.catalog)
            .unwrap()
            .models
            .iter()
            .find(|m| m.model_id == id)
            .unwrap()
            .clone();
        lock(&harness.state.database)
            .unwrap()
            .record_speed(&crate::speeds::Sample {
                key: crate::speeds::SpeedKey {
                    model_id: model.model_id,
                    model_sha256: model.sha256,
                    device: "cpu".into(),
                    backend: "cpu".into(),
                    precision: "fp32".into(),
                    tile: 256,
                    halo: model.recommended_halo,
                    unit: "out_mp".into(),
                },
                point: crate::speeds::SpeedPoint {
                    seconds,
                    measured_at: crate::speeds::now(),
                    ..Default::default()
                },
                source: crate::speeds::MeasuredSource::Probe,
            })
            .unwrap();
    }
    harness.checked(json!({"content": {"level": "strong", "sure": true, "severity": 0.9, "evidence": {"kind":"photo"}}}));
    harness
}

#[test]
fn apx_contract_c37_best_offer_is_timed_and_uses_previews_and_undoes_as_one_change() {
    let harness = apx_best_quicker_fixture();
    let before = lock(&harness.state.settings).unwrap().clone();
    let plan = serde_json::to_value(harness.plan()).unwrap();
    let alternative = &plan["alternatives"][0];
    assert_eq!(alternative["kind"], "quicker", "{plan}");
    assert_eq!(alternative["sets_preset"], "quick");
    assert_eq!(alternative["change"]["upscaler_model_id"], QUICK_UPSCALER);
    assert_eq!(alternative["main_estimate"]["source"], "probe");
    assert_eq!(alternative["estimate"]["source"], "probe");
    let comparison = alternative["saved_seconds"].as_f64().unwrap();
    assert!(comparison >= 30.0);
    let id = alternative["plan_id"].as_str().unwrap();
    assert_ne!(plan["plan_id"], id);
    let (photo_id, timed_input) = estimate_plan_input(&harness.state, id).unwrap();
    assert_eq!(photo_id, "photo");
    assert_eq!(timed_input.model_id, QUICK_UPSCALER);
    assert_eq!(timed_input.output_scale, before.output_scale);
    assert_eq!(timed_input.target_size, before.target_size);
    assert_eq!(timed_input.output_format, before.output_format);
    assert_eq!(timed_input.output_bit_depth, before.output_bit_depth);
    assert_eq!(timed_input.device, before.device_id);
    assert_eq!(timed_input.tile_size, before.tile_size);
    assert_eq!(timed_input.precision, before.precision);
    let photo = lock(&harness.state.database)
        .unwrap()
        .get_media("photo")
        .unwrap()
        .unwrap();
    let mut preview_input =
        crate::commands::preview_batch_input(&harness.state, &before, Some(&photo), &before.task)
            .unwrap();
    preview_input.media_ids = vec![photo.id.clone()];
    let ask = || {
        let mut ask = patch_ask("b", Some(id.into()));
        ask.input = preview_input.clone();
        ask
    };
    crate::patch_preview::request_checked(&harness.state, ask()).unwrap();
    let sent = harness.sent();
    assert_eq!(sent.len(), 1);
    assert_eq!(sent[0]["data"]["stages"][0]["model_id"], QUICK_UPSCALER);
    assert_eq!(lock(&harness.state.settings).unwrap().quality, "best");
    harness.settings(|s| s.tile_size = 128);
    assert_eq!(json!(harness.plan().plan_id), plan["plan_id"]);
    assert!(use_checked(&harness.state, id)
        .unwrap_err()
        .to_string()
        .contains(CHANGED));
    assert!(crate::patch_preview::request_checked(&harness.state, ask())
        .unwrap_err()
        .to_string()
        .contains(CHANGED));
    harness.settings(|s| s.tile_size = 256);
    use_checked(&harness.state, id).unwrap();
    let after = lock(&harness.state.settings).unwrap().clone();
    assert_eq!(after.quality, "quick");
    assert_eq!(after.selected_model_id, QUICK_UPSCALER);
    let mut expected = before.clone();
    expected.quality = "quick".into();
    expected.selected_model_id = QUICK_UPSCALER.into();
    assert_eq!(
        serde_json::to_value(after).unwrap(),
        serde_json::to_value(expected).unwrap()
    );
    let in_use = serde_json::to_value(harness.plan()).unwrap();
    assert_eq!(in_use["applied"]["plan_id"], id);
    assert_eq!(in_use["applied"]["kind"], "quicker");
    assert!(in_use.get("alternatives").is_none());
    assert!(use_checked(&harness.state, id)
        .unwrap_err()
        .to_string()
        .contains(CHANGED));
    undo_checked(&harness.state).unwrap();
    assert_eq!(
        serde_json::to_value(&*lock(&harness.state.settings).unwrap()).unwrap(),
        serde_json::to_value(before).unwrap()
    );
}

#[test]
fn apx_contract_c37_requires_three_inclusive_time_bounds_and_comparable_estimates() {
    let seconds = |value| crate::estimate::Estimate::rough("upscale", value);
    let saved = |main, quick| quicker::savings(Some(&seconds(main)), Some(&seconds(quick)));
    assert_eq!(saved(60.0, 30.0), Some(30.0));
    assert_eq!(saved(80.0, 40.0), Some(40.0));
    assert_eq!(saved(80.0, 40.001), None);
    assert_eq!(saved(59.999, 10.0), None);
    assert_eq!(saved(60.0, 30.001), None);
    assert_eq!(saved(80.0, 0.0), None);
    assert_eq!(saved(80.0, -1.0), None);
    assert_eq!(saved(80.0, f64::NAN), None);
    assert_eq!(saved(f64::INFINITY, 30.0), None);
    assert_eq!(quicker::savings(None, Some(&seconds(30.0))), None);
    assert_eq!(quicker::savings(Some(&seconds(60.0)), None), None);
    let mut malformed = seconds(30.0);
    malformed.high = 29.0;
    assert_eq!(
        quicker::savings(Some(&seconds(60.0)), Some(&malformed)),
        None
    );
}

#[test]
fn apx_contract_c37_withholds_equal_plans_quality_drops_missing_times_and_video() {
    let harness = apx_best_quicker_fixture();
    let first = harness.plan();
    assert_eq!(first.alternatives.len(), 1);
    harness.settings(|s| {
        s.preset_pins
            .insert("upscale/photo/quick".into(), "hat_s_x4".into());
    });
    assert!(harness.plan().alternatives.is_empty());
    harness.settings(|s| {
        s.preset_pins
            .insert("upscale/photo/quick".into(), QUICK_UPSCALER.into());
    });
    {
        let mut catalog = lock(&harness.state.catalog).unwrap();
        let best = catalog
            .models
            .iter_mut()
            .find(|m| m.model_id == "hat_s_x4")
            .unwrap();
        best.quality_tier = 4;
    }
    let guarded = harness.plan();
    assert_eq!(guarded.plan_id, first.plan_id);
    assert!(guarded.alternatives.is_empty());
    {
        let mut catalog = lock(&harness.state.catalog).unwrap();
        let best = catalog
            .models
            .iter_mut()
            .find(|m| m.model_id == "hat_s_x4")
            .unwrap();
        best.quality_tier = 3;
    }
    assert_eq!(
        harness.plan().alternatives[0].plan_id,
        first.alternatives[0].plan_id
    );
    {
        let mut engine = lock(&harness.state.engine).unwrap();
        engine
            .as_mut()
            .unwrap()
            .features
            .retain(|feature| feature != crate::target_size::FEATURE);
    }
    assert!(harness.plan().alternatives.is_empty());
    lock(&harness.state.database)
        .unwrap()
        .update_media_probe(
            harness.photo.to_str().unwrap(),
            "video",
            4000,
            3000,
            24,
            24.0,
            1.0,
            "",
            "",
            "",
            true,
            "",
        )
        .unwrap();
    harness.settings(|s| {
        s.task = "video".into();
        s.video_task = "upscale".into();
        s.target_size = None;
        s.output_scale = 4;
        s.selected_video_model_id = "frame_by_frame".into();
    });
    let plan = harness.plan();
    assert_eq!(plan.check, "checked");
    assert!(plan.alternatives.is_empty());
}

#[test]
fn apx_contract_c37_quick_omits_only_one_measured_optional_fix() {
    let harness = Harness::new();
    harness.settings(|s| {
        s.quality = "quick".into();
        s.selected_model_id = QUICK_UPSCALER.into();
    });
    harness.install(QUICK_UPSCALER);
    harness.install(FBCNN);
    harness.install(SCUNET);
    lock(&harness.state.database)
        .unwrap()
        .update_media_probe(
            harness.photo.to_str().unwrap(),
            "image",
            320,
            240,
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
    harness.checked(json!({
        "content": {"level":"strong", "sure":true, "severity":0.9, "evidence":{"kind":"photo"}},
        "noise": found("strong", true),
        "jpeg": found("strong", true)
    }));
    let mut local_table = Table::parse(TABLE_JSON).unwrap();
    local_table.measured = true;
    for cell in &mut local_table.cells {
        if cell.quality == "quick"
            && cell.size == 4
            && cell.noise == "strong"
            && cell.jpeg == "strong"
        {
            (cell.gain, cell.chance_helps) = if matches!(
                cell.plan.as_str(),
                "jpeg/fbcnn_color/0.7" | "noise/scunet_color_real_psnr/0.7"
            ) {
                (0.1, local_table.tau)
            } else {
                (0.0, 0.0)
            };
        }
    }
    let catalog = lock(&harness.state.catalog).unwrap().clone();
    for (id, rate) in [(FBCNN, 960.0), (SCUNET, 240.0), (QUICK_UPSCALER, 0.15)] {
        let model = catalog
            .models
            .iter()
            .find(|model| model.model_id == id)
            .unwrap();
        lock(&harness.state.database)
            .unwrap()
            .record_speed(&crate::speeds::Sample {
                key: crate::speeds::SpeedKey {
                    model_id: id.into(),
                    model_sha256: model.sha256.clone(),
                    device: "cpu".into(),
                    backend: "cpu".into(),
                    precision: "fp32".into(),
                    tile: 256,
                    halo: model.recommended_halo,
                    unit: "out_mp".into(),
                },
                point: crate::speeds::SpeedPoint {
                    seconds: rate,
                    measured_at: crate::speeds::now(),
                    ..Default::default()
                },
                source: crate::speeds::MeasuredSource::Probe,
            })
            .unwrap();
    }
    let mut settings = lock(&harness.state.settings).unwrap().clone();
    let media = lock(&harness.state.database).unwrap().list_media().unwrap();
    let photo = &media[0];
    assert_eq!((photo.width, photo.height), (320, 240));
    let features = FEATURES.map(str::to_owned);
    let identity = identity_on_disk(&harness.photo).unwrap();
    let capabilities = lock(&harness.state.capabilities).unwrap().clone();
    let alternative = |table: &Table, settings: &UiSettings| {
        let inputs = Inputs {
            table,
            catalog: &catalog,
            settings,
            capabilities: &capabilities,
            features: &features,
            selected: vec![photo],
            busy: false,
        };
        let plan = plan_for(
            &inputs,
            &mut lock(&harness.state.autopilot).unwrap(),
            Some(&identity),
        )
        .unwrap();
        let mut proposed = settings.clone();
        let change = plan.change.as_ref().unwrap_or_else(|| panic!("{plan:?}"));
        assert_eq!(change.fixes.len(), 2);
        write_change(&mut proposed, change, &plan.media_id, &plan.plan_id);
        let estimate = |settings: &UiSettings| {
            let input = crate::commands::preview_batch_input(
                &harness.state,
                settings,
                Some(photo),
                &settings.task,
            )
            .unwrap();
            crate::commands::estimate_start_answer(&harness.state, vec![photo.id.clone()], input)
                .unwrap()
        };
        let main = estimate(&proposed).unwrap();
        quicker::offer(&inputs, &plan, &proposed, &main, estimate)
    };
    let quicker = alternative(&local_table, &settings).unwrap();
    assert_eq!(quicker.sets_preset, None);
    assert_eq!(quicker.change.fixes.len(), 1);
    assert_eq!(quicker.change.fixes[0].fix, "noise");
    assert_eq!(quicker.notes[0].code, "removed_fix");
    assert_eq!(quicker.notes[0].args["fix"], "jpeg");
    settings
        .preset_pins
        .insert("fix/jpeg/quick".into(), FBCNN.into());
    assert!(alternative(&local_table, &settings).is_none());
    settings.preset_pins.clear();
    let cell = local_table
        .cells
        .iter_mut()
        .find(|cell| {
            cell.quality == "quick"
                && cell.size == 4
                && cell.noise == "strong"
                && cell.jpeg == "strong"
                && cell.plan == "jpeg/fbcnn_color/0.7"
        })
        .unwrap();
    cell.gain = 0.1001;
    assert!(alternative(&local_table, &settings).is_none());
}

#[test]
fn apx_contract_older_snapshots_round_trip_without_optional_explanations_or_offers() {
    let harness = Harness::new();
    harness.checked(noise("strong"));
    let plan = harness.plan();
    use_checked(&harness.state, &plan.plan_id).unwrap();
    let mut old = serde_json::to_value(harness.plan()).unwrap();
    old.as_object_mut().unwrap().remove("explain");
    assert!(old.get("alternatives").is_none());
    assert!(old["applied"].get("kind").is_none());
    let decoded: AutopilotPlan = serde_json::from_value(old.clone()).unwrap();
    assert!(decoded.explain.is_none());
    assert!(decoded.alternatives.is_empty());
    assert_eq!(serde_json::to_value(decoded).unwrap(), old);
}

// --- the table ---------------------------------------------------------------------------

#[test]
fn the_shipped_table_is_measured_and_plans_on_the_same_menu() {
    let shipped = Table::parse(include_str!("../../resources/autopilot.json")).unwrap();
    assert!(shipped.measured);
    assert!(!shipped.version.starts_with("pilot-"));
    assert_eq!(shipped.sizes, table().sizes);
    assert_eq!(shipped.plans.len(), table().plans.len());
}

#[test]
fn the_test_table_parses_and_says_it_is_the_unmeasured_pilot() {
    let table = table();
    assert!(!table.measured);
    assert_eq!(table.sizes, vec![1, 2, 4]);
    assert_eq!(table.plans.len(), 12);
    assert!(table.version.starts_with("pilot-1:"));
    assert!(table
        .cell("best", 4, "noise/nafnet_sidd_width64/1", "strong", "none")
        .is_some());
    // An empty cell: the pilot measured nothing for a slight level.
    assert!(table
        .cell("best", 4, "noise/nafnet_sidd_width64/1", "slight", "none")
        .is_none());
}

// --- asking ------------------------------------------------------------------------------

#[test]
fn a_check_names_the_media_rows_path_and_the_schema_accepts_it() {
    let harness = Harness::new();
    let request = harness.ask();
    assert_eq!(request["type"], "diagnose_request");
    let data = &request["data"];
    assert_eq!(data["media_path"], harness.photo.to_str().unwrap());
    assert_eq!(data["generation"], 1);
    assert_eq!(data["threads"], 2);
    assert_eq!(data["max_crops"], 9);
    assert_eq!(data["low_priority"], false);
    assert_eq!(data["model_id"], "localsr_diagnosis_v2");
    assert_eq!(data["model_path"], "/models/localsr_diagnosis_v2.onnx");
    let schema: Value = serde_json::from_str(include_str!(
        "../../../../protocol/worker-protocol.schema.json"
    ))
    .unwrap();
    assert!(jsonschema::validator_for(&schema)
        .unwrap()
        .is_valid(&request));
    assert_eq!(harness.plan().check, "checking");
    // A second request is a newer generation.
    assert_eq!(harness.ask()["data"]["generation"], 2);
}

#[test]
fn with_suggestions_off_nothing_is_checked_or_shown() {
    let harness = Harness::new();
    harness.settings(|settings| settings.suggestions = false);
    let refused = request_checked(&harness.state, "photo").unwrap_err();
    assert!(refused.to_string().contains("Suggestions are off"));
    assert!(harness.sent().is_empty());
    assert!(current_plan(&harness.state).unwrap().plan.is_none());
    assert!(harness
        .state
        .snapshot()
        .unwrap()
        .runtime
        .autopilot
        .is_none());
}

#[test]
fn switching_suggestions_off_forgets_the_findings() {
    let harness = Harness::new();
    harness.checked(noise("strong"));
    assert_eq!(harness.plan().check, "checked");
    crate::commands::apply_preference(&harness.state, "suggestions", &json!(false)).unwrap();
    crate::commands::apply_preference(&harness.state, "suggestions", &json!(true)).unwrap();
    assert_eq!(harness.plan().check, "not_checked");
}

#[test]
fn an_engine_without_the_check_is_not_asked() {
    let harness = Harness::with_features(&["fix_strength"]);
    let refused = request_checked(&harness.state, "photo").unwrap_err();
    assert!(refused.to_string().contains("cannot check photos"));
    assert!(harness.sent().is_empty());
    assert_eq!(harness.plan().check, "unavailable");
}

fn running_job(harness: &Harness, device: &str) {
    let database = lock(&harness.state.database).unwrap();
    let request = json!({"type": "job_request", "data": {"device": device}});
    database
        .insert_job("job", "photo", &request.to_string())
        .unwrap();
    database.set_job_status("job", "running").unwrap();
    drop(database);
    lock(&harness.state.runtime).unwrap().active_job_id = "job".into();
}

#[test]
fn no_check_runs_beside_a_cpu_job_and_one_beside_a_gpu_job_runs_at_low_priority() {
    let harness = Harness::new();
    running_job(&harness, "cpu");
    let refused = request_checked(&harness.state, "photo").unwrap_err();
    assert!(refused.to_string().contains("running on the CPU"));
    assert!(harness.sent().is_empty());

    let harness = Harness::new();
    running_job(&harness, "mps");
    assert_eq!(harness.ask()["data"]["low_priority"], true);
}

#[test]
fn an_unready_item_is_not_checked_while_a_ready_video_is() {
    let harness = Harness::new();
    // Ready video IS checked in 0.7.0.
    lock(&harness.state.database)
        .unwrap()
        .update_media_probe(
            harness.photo.to_str().unwrap(),
            "video",
            1920,
            1080,
            60,
            24.0,
            2.5,
            "",
            "",
            "",
            true,
            "",
        )
        .unwrap();
    let req = harness.ask();
    assert_eq!(req["type"], "diagnose_request");

    // Unready media (probe failed / not ready) is refused.
    let harness = Harness::new();
    let pending = harness.directory.path().join("pending.jpg");
    std::fs::write(&pending, "x").unwrap();
    harness.state.grants.grant_media_file(&pending);
    lock(&harness.state.database)
        .unwrap()
        .insert_media("pending", pending.to_str().unwrap(), "pending.jpg", "image")
        .unwrap();
    assert!(request_checked(&harness.state, "pending").is_err());
    assert!(harness.sent().is_empty());
}

fn with_check_model(harness: &Harness, installed: bool) -> String {
    let mut catalog = lock(&harness.state.catalog).unwrap();
    catalog
        .models
        .retain(|m| !m.purposes.iter().any(|p| p == "diagnosis"));
    let mut model = catalog
        .models
        .iter()
        .find(|model| model.model_id == "migan")
        .unwrap()
        .clone();
    model.model_id = "localsr_diagnosis_v1".into();
    model.purposes = vec!["diagnosis".into()];
    model.sha256 = "e".repeat(64);
    model.size_bytes = 9_000_000;
    model.installed = installed;
    model.installed_path = installed.then(|| "/models/localsr_diagnosis_v1.onnx".into());
    catalog.models.push(model);
    "e".repeat(64)
}

#[test]
fn the_check_model_is_downloaded_first_and_then_named_with_its_file() {
    let harness = Harness::new();
    with_check_model(&harness, false);
    let refused = request_checked(&harness.state, "photo").unwrap_err();
    assert!(refused.to_string().contains("Download"));
    assert!(harness.sent().is_empty());
    let plan = harness.plan();
    assert_eq!(plan.check, "model_missing");
    assert_eq!(plan.download_bytes, 9_000_000);

    let harness = Harness::new();
    with_check_model(&harness, true);
    let request = harness.ask();
    assert_eq!(request["data"]["model_id"], "localsr_diagnosis_v1");
    assert_eq!(
        request["data"]["model_path"],
        "/models/localsr_diagnosis_v1.onnx"
    );
    harness.answer(&request, noise("strong"));
    assert_eq!(harness.plan().check, "checked");
    // Findings belong to the model file that made them.
    lock(&harness.state.catalog)
        .unwrap()
        .models
        .last_mut()
        .unwrap()
        .sha256 = "f".repeat(64);
    assert_eq!(harness.plan().check, "not_checked");
}

// --- answers -----------------------------------------------------------------------------

#[test]
fn only_the_answer_to_the_newest_request_counts() {
    let harness = Harness::new();
    let first = harness.ask();
    let second = harness.ask();
    // The first check had started and finishes; its answer is late.
    harness.answer(&first, noise("strong"));
    assert_eq!(harness.plan().check, "checking");
    harness.answer(&second, jpeg("clear"));
    let plan = harness.plan();
    assert_eq!(plan.check, "checked");
    assert_eq!(plan.findings[1].defect, "jpeg");
    assert_eq!(plan.findings[1].level, "clear");
    assert_eq!(plan.findings[0].level, "none");
}

#[test]
fn an_answer_about_an_earlier_file_at_the_same_path_is_dropped() {
    let harness = Harness::new();
    let request = harness.ask();
    let mut earlier = identity_on_disk(&harness.photo).unwrap();
    earlier.size += 1;
    harness.answer_about(&request, noise("strong"), earlier);
    assert_eq!(harness.plan().check, "not_checked");
    // A file replaced after the check: its findings are not this file's.
    harness.checked(noise("strong"));
    assert_eq!(harness.plan().check, "checked");
    std::fs::write(&harness.photo, "another photo, longer").unwrap();
    assert_eq!(harness.plan().check, "not_checked");
}

#[test]
fn a_failed_or_cancelled_check_shows_as_such() {
    let harness = Harness::new();
    let request = harness.ask();
    let data = &request["data"];
    apply_message(
        &harness.state,
        &WorkerEnvelope {
            message_type: "diagnosis_failed".into(),
            data: json!({"request_id": data["request_id"], "generation": data["generation"],
                "media_path": data["media_path"], "reason": "unsupported",
                "error_message": "HDR pictures are not checked yet."}),
        },
    )
    .unwrap();
    let plan = harness.plan();
    assert_eq!(plan.check, "unsupported");
    assert_eq!(plan.reason.code, "cannot_check");
    assert_eq!(args(&plan, "message"), "HDR pictures are not checked yet.");

    let request = harness.ask();
    let data = &request["data"];
    apply_message(
        &harness.state,
        &WorkerEnvelope {
            message_type: "diagnosis_cancelled".into(),
            data: json!({"request_id": data["request_id"], "generation": data["generation"]}),
        },
    )
    .unwrap();
    assert_eq!(harness.plan().check, "not_checked");
}

#[test]
fn a_new_engine_ends_the_checks_under_way_and_drops_their_late_answers() {
    let harness = Harness::new();
    let request = harness.ask();
    engine_started(&harness.state);
    assert_eq!(harness.plan().check, "not_checked");
    harness.answer(&request, noise("strong"));
    assert_eq!(harness.plan().check, "not_checked");
}

#[test]
fn another_engine_version_drops_the_findings() {
    let harness = Harness::new();
    let info = |version: &str| EngineInfo {
        protocol_version: 1,
        minimum_protocol_version: 1,
        engine_id: "test".into(),
        engine_version: version.into(),
        features: Vec::new(),
        model_formats: Vec::new(),
        video_engines: Vec::new(),
    };
    engine_ready(&harness.state, &info("1"));
    harness.checked(noise("strong"));
    engine_ready(&harness.state, &info("1"));
    assert_eq!(harness.plan().check, "checked");
    engine_ready(&harness.state, &info("2"));
    assert_eq!(harness.plan().check, "not_checked");
}

// --- the cache ---------------------------------------------------------------------------

fn findings() -> Findings {
    Findings {
        findings: Vec::new(),
        regions: Vec::new(),
    }
}

fn key(size: u64) -> CacheKey {
    CacheKey {
        identity: FileIdentity {
            size,
            modified: 1,
            inode: 2,
            device: 3,
        },
        preprocessing: "p1".into(),
        model_sha256: String::new(),
        calibration: "c1".into(),
    }
}

#[test]
fn the_cache_keeps_the_256_most_recently_used_photos() {
    let mut book = AutopilotBook::default();
    for size in 0..300 {
        book.remember(key(size), findings());
        if size == 100 {
            // Looked at again: it counts as recent.
            assert!(book.findings_for(&key(0).identity, "").is_some());
        }
    }
    assert_eq!(book.cache.len(), CACHE_LIMIT);
    assert!(book.findings_for(&key(0).identity, "").is_some());
    assert!(book.findings_for(&key(44).identity, "").is_none());
    assert!(book.findings_for(&key(45).identity, "").is_some());
    assert!(book.findings_for(&key(299).identity, "").is_some());
}

#[test]
fn the_cache_is_keyed_by_identity_preprocessing_model_and_calibration() {
    let mut book = AutopilotBook::default();
    book.remember(key(1), findings());
    let mut other = key(1);
    other.calibration = "c2".into();
    book.remember(other.clone(), findings());
    other.preprocessing = "p2".into();
    book.remember(other, findings());
    // The same key again replaces its entry.
    book.remember(key(1), findings());
    assert_eq!(book.cache.len(), 3);
    assert!(book.findings_for(&key(1).identity, "a model").is_none());
    let mut moved = key(1).identity;
    moved.inode += 1;
    assert!(book.findings_for(&moved, "").is_none());
}

#[test]
fn the_host_compares_inode_and_device_only_where_it_reads_them() {
    let host = FileIdentity {
        size: 1,
        modified: 2,
        inode: 3,
        device: 4,
    };
    assert!(same_file(&host, &host));
    assert!(!same_file(
        &FileIdentity {
            inode: 9,
            ..host.clone()
        },
        &host
    ));
    // Windows: the host has no inode; the engine's is not compared.
    let windows = FileIdentity {
        inode: 0,
        device: 0,
        ..host.clone()
    };
    assert!(same_file(&host, &windows));
    assert!(!same_file(
        &FileIdentity {
            modified: 3,
            ..host.clone()
        },
        &windows
    ));
}

// --- the plan ----------------------------------------------------------------------------

#[test]
fn strong_noise_at_best_suggests_the_full_noise_fix_and_says_the_table_is_not_measured() {
    let harness = Harness::new();
    harness.checked(noise("strong"));
    let plan = harness.plan();
    assert_eq!(plan.state, "suggest");
    let change = plan.change.clone().unwrap();
    // Three noise models tie in the pilot; none is installed, so the table's order decides.
    assert_eq!(
        (
            change.fix.as_str(),
            change.model_id.as_str(),
            change.strength
        ),
        ("noise", NAFNET, 1.0)
    );
    assert_eq!(plan.reason.code, "found");
    assert_eq!(args(&plan, "level"), "strong");
    assert!(plan.notes.iter().any(|note| note.code == "not_measured"));
    assert!(!plan.measured);
    assert_eq!(plan.download_bytes, 464_154_961);
    // NAFNet SIDD 6.6 x 12 MP.
    assert!((plan.added_cost - 79.2).abs() < 1e-9, "{}", plan.added_cost);
    assert_eq!(plan.regions.len(), 1);
}

#[test]
fn an_installed_model_wins_a_tie_over_a_download() {
    let harness = Harness::new();
    harness.install(SCUNET);
    harness.checked(noise("strong"));
    let plan = harness.plan();
    assert_eq!(plan.change.unwrap().model_id, SCUNET);
    assert_eq!(plan.download_bytes, 0);
}

#[test]
fn a_clear_level_suggests_medium_and_falls_back_to_full_on_an_engine_without_the_mix() {
    let harness = Harness::new();
    harness.checked(jpeg("clear"));
    let change = harness.plan().change.unwrap();
    assert_eq!((change.model_id.as_str(), change.strength), (FBCNN, 0.7));

    let harness = Harness::with_features(&[FEATURE, "image_multi_fix"]);
    harness.checked(jpeg("clear"));
    let change = harness.plan().change.unwrap();
    assert_eq!(change.strength, 1.0);
}

#[test]
fn no_sure_clear_or_strong_finding_suggests_nothing() {
    for defects in [
        noise("slight"),
        json!({"noise": found("strong", false), "jpeg": found("none", true)}),
        json!({"noise": found("loud", true)}),
    ] {
        let harness = Harness::new();
        harness.checked(defects);
        let plan = harness.plan();
        assert_eq!(
            (plan.state.as_str(), plan.reason.code.as_str()),
            ("none", "no_confident_finding")
        );
        assert!(plan.change.is_none());
    }
}

#[test]
fn quick_on_a_large_photo_suggests_no_extra_fix_and_says_what_best_would() {
    let harness = Harness::new();
    harness.settings(|settings| {
        settings.quality = "quick".into();
        settings.selected_model_id = QUICK_UPSCALER.into();
    });
    harness.checked(noise("strong"));
    let plan = harness.plan();
    assert_eq!(plan.state, "nothing_at_quality");
    assert_eq!(plan.reason.code, "no_extra_fix");
    assert_eq!(args(&plan, "why"), "time");
    assert_eq!(args(&plan, "best_would"), "noise");
    assert!(plan.change.is_none());
    let explanation = explainer(&serde_json::to_value(plan).unwrap(), "fix:noise");
    assert_eq!(explanation["action"], "skip");
    assert_eq!(explanation["because"][0]["code"], "time");
    assert_eq!(
        explanation["because"][0]["args"]["seconds"],
        explanation["estimate"]["seconds"]
    );
    assert!(explanation["estimate"]["seconds"]
        .as_f64()
        .is_some_and(|seconds| seconds > 0.0));
}

#[test]
fn quick_on_a_small_photo_suggests_the_fix() {
    let harness = Harness::new();
    lock(&harness.state.database)
        .unwrap()
        .update_media_probe(
            harness.photo.to_str().unwrap(),
            "image",
            1000,
            750,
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
    harness.settings(|settings| {
        settings.quality = "quick".into();
        settings.selected_model_id = QUICK_UPSCALER.into();
    });
    harness.checked(jpeg("strong"));
    let plan = harness.plan();
    assert_eq!(plan.state, "suggest", "{plan:?}");
    assert_eq!(plan.change.unwrap().model_id, FBCNN);
}

#[test]
fn a_photo_with_both_defects_gets_one_fix_and_the_other_is_named() {
    let harness = Harness::new();
    harness.checked(json!({"noise": found("strong", true), "jpeg": found("clear", true)}));
    let plan = harness.plan();
    assert_eq!(plan.state, "suggest");
    let fix = plan.change.unwrap().fix;
    let other = if fix == "noise" { "jpeg" } else { "noise" };
    assert!(plan
        .notes
        .iter()
        .any(|note| note.code == "also_found" && note.args["defect"] == other));
}

#[test]
fn a_pinned_model_is_the_one_asked_about() {
    let harness = Harness::new();
    harness.settings(|settings| {
        settings
            .preset_pins
            .insert("fix/noise/best".into(), SCUNET.into());
    });
    harness.checked(noise("strong"));
    let change = harness.plan().change.unwrap();
    assert_eq!(change.model_id, SCUNET);
    assert_eq!(change.held_by.as_deref(), Some("pin"));
}

#[test]
fn a_model_too_heavy_for_the_device_is_off_the_menu() {
    let harness = Harness::new();
    // 3 GiB: NAFNet SIDD (4000 MB) does not fit, SCUNet (1500 MB) does.
    lock(&harness.state.capabilities).unwrap().devices = vec![DeviceInfo {
        id: "cpu".into(),
        device_type: "cpu".into(),
        name: "CPU".into(),
        total_memory: 3 << 30,
        ..DeviceInfo::default()
    }];
    harness.checked(noise("strong"));
    assert_eq!(harness.plan().change.unwrap().model_id, SCUNET);
}

type SettingsChange = fn(&mut UiSettings);

#[test]
fn settings_that_were_not_measured_get_no_suggestion() {
    let cases: [(&str, SettingsChange); 9] = [
        ("upscaler_not_measured", |s| {
            s.selected_model_id = "hat_s_x4".into()
        }),
        ("other_steps", |s| {
            s.fix_stages = vec![FixStageSelection {
                fix: "blur".into(),
                model_id: "nafnet_gopro_deblur".into(),
                ..FixStageSelection::default()
            }]
        }),
        ("two_fixes", |s| {
            s.fix_stages = ["jpeg", "noise"]
                .map(|fix| FixStageSelection {
                    fix: fix.into(),
                    model_id: if fix == "jpeg" { FBCNN } else { NAFNET }.into(),
                    ..FixStageSelection::default()
                })
                .to_vec()
        }),
        ("other_steps", |s| {
            s.step_stages = vec![StepStageSelection {
                step: "faces".into(),
                ..StepStageSelection::default()
            }]
        }),
        ("not_photo", |s| s.content = "illustration".into()),
        ("quality", |s| {
            s.quality = "custom".into();
            s.selected_model_id.clear();
        }),
        ("size", |s| s.output_scale = 3),
        ("main_model", |s| {
            s.selected_model_id = "kandinsky_imagesr_2_q8".into()
        }),
        ("edit", |s| s.task = "edit".into()),
    ];
    for (code, change) in cases {
        let harness = Harness::new();
        harness.checked(noise("strong"));
        harness.settings(change);
        let plan = harness.plan();
        assert_eq!(plan.state, "none", "{code}");
        assert_eq!(plan.reason.code, code);
        assert!(plan.change.is_none(), "{code}");
    }
}

#[test]
fn a_remembered_checkpoint_file_is_the_main_model_only_while_it_is_picked() {
    let harness = Harness::new();
    harness.checked(noise("strong"));
    harness.settings(|s| s.custom_model_path = "/models/own.pth".into());
    assert_ne!(harness.plan().reason.code, "main_model");
    harness.settings(|s| s.selected_model_id = "__custom__".into());
    let plan = harness.plan();
    assert_eq!(
        (plan.state.as_str(), plan.reason.code.as_str()),
        ("none", "main_model")
    );
    assert_eq!(plan.reason.args["model_id"], "custom");
}

#[test]
fn w10_custom_catalog_upscaler_stays_selected_through_use_and_undo() {
    let harness = Harness::new();
    harness.settings(|s| {
        s.quality = "custom".into();
        s.selected_model_id = "hat_s_x4".into();
        s.output_scale = 3;
        s.target_size = Some(crate::target_size::TargetSizeSetting {
            kind: "long_edge".into(),
            pixels: 12_000,
            ..Default::default()
        });
    });
    harness.checked(json!({
        "content": {"level": "strong", "severity": 0.9, "sure": true, "evidence": {"kind": "photo"}},
        "upscale": {"level": "clear", "severity": 0.7, "sure": true, "evidence": {"recommended_scale": 1}},
        "noise": found("strong", true)
    }));
    let plan = harness.plan();
    assert_eq!(plan.check, "checked");
    assert_eq!(plan.state, "suggest");
    let change = plan.change.unwrap();
    assert_eq!(change.upscaler_model_id, None);
    assert_eq!(change.output_scale, None);
    assert!(change.fixes.iter().any(|fix| fix.fix == "noise"));
    use_checked(&harness.state, &plan.plan_id).unwrap();
    assert_eq!(harness.plan().state, "matches");
    for undo in [false, true] {
        if undo {
            undo_checked(&harness.state).unwrap();
        }
        let settings = lock(&harness.state.settings).unwrap();
        assert_eq!(settings.quality, "custom");
        assert_eq!(settings.selected_model_id, "hat_s_x4");
        assert_eq!(settings.output_scale, 3);
        assert_eq!(settings.target_size.as_ref().unwrap().pixels, 12_000);
        assert_eq!(settings.fix_stages.is_empty(), undo);
    }
}

#[test]
fn w10_plain_table_checks_a_catalog_model_and_still_requires_its_measured_baseline() {
    let harness = Harness::new();
    harness.settings(|s| s.quality = "custom".into());
    harness.checked(noise("strong"));
    let plan = harness.plan();
    assert_eq!(plan.check, "checked");
    assert_eq!(plan.state, "suggest");
    assert_eq!(plan.change.unwrap().upscaler_model_id, None);
    harness.settings(|s| s.selected_model_id = "hat_s_x4".into());
    let plan = harness.plan();
    assert_eq!(plan.check, "checked");
    assert_eq!(plan.reason.code, "upscaler_not_measured");
    harness.settings(|s| s.selected_model_id = "__custom__".into());
    let plan = harness.plan();
    assert_eq!(plan.check, "not_offered");
    assert_eq!(plan.reason.code, "main_model");
    assert_eq!(args(&plan, "model_id"), "custom");
}

#[test]
fn several_photos_or_a_job_get_no_suggestion() {
    let harness = Harness::new();
    harness.checked(noise("strong"));
    running_job(&harness, "mps");
    let plan = harness.plan();
    assert_eq!(
        (plan.state.as_str(), plan.reason.code.as_str()),
        ("none", "busy")
    );
    // The findings still show.
    assert_eq!(plan.check, "checked");

    let catalog = lock(&harness.state.catalog).unwrap().clone();
    let settings = lock(&harness.state.settings).unwrap().clone();
    let media = lock(&harness.state.database).unwrap().list_media().unwrap();
    let inputs = Inputs {
        table: table(),
        catalog: &catalog,
        settings: &settings,
        capabilities: &CapabilityInfo::default(),
        features: &[FEATURE.to_owned()],
        selected: vec![&media[0], &media[0]],
        busy: false,
    };
    let plan = plan_for(&inputs, &mut AutopilotBook::default(), None).unwrap();
    assert_eq!(plan.reason.code, "several_photos");
    assert_eq!(plan.check, "not_offered");
}

#[test]
fn the_settings_already_doing_it_match() {
    let harness = Harness::new();
    harness.settings(|settings| {
        settings.fix_stages = vec![FixStageSelection {
            fix: "noise".into(),
            model_id: NAFNET.into(),
            ..FixStageSelection::default()
        }];
    });
    harness.checked(noise("strong"));
    let plan = harness.plan();
    assert_eq!(plan.state, "matches");
    assert_eq!(plan.added_cost, 0.0);
}

// --- plan_id -----------------------------------------------------------------------------

#[test]
fn the_plan_id_is_stable_and_changes_with_photo_settings_table_or_entry() {
    let harness = Harness::new();
    harness.checked(noise("strong"));
    let first = harness.plan().plan_id;
    assert_eq!(harness.plan().plan_id, first);
    assert_eq!(first.len(), 32);
    // A setting the planner does not read keeps it.
    harness.settings(|settings| settings.appearance = "light".into());
    assert_eq!(harness.plan().plan_id, first);
    // A setting it reads changes it.
    harness.settings(|settings| settings.output_scale = 2);
    let at_two = harness.plan().plan_id;
    assert_ne!(at_two, first);
    harness.settings(|settings| settings.output_scale = 4);
    assert_eq!(harness.plan().plan_id, first);
    // Another chosen entry (an installed model now wins).
    harness.install(SCUNET);
    let installed = harness.plan().plan_id;
    assert_ne!(installed, first);
    // Another table.
    let catalog = lock(&harness.state.catalog).unwrap().clone();
    let settings = lock(&harness.state.settings).unwrap().clone();
    let media = lock(&harness.state.database).unwrap().list_media().unwrap();
    let features: Vec<String> = FEATURES.iter().map(|f| (*f).to_owned()).collect();
    let other = Table::parse(&TABLE_JSON.replace("\"pilot-1\"", "\"pilot-2\"")).unwrap();
    let identity = identity_on_disk(&harness.photo).unwrap();
    let mut book = std::mem::take(&mut *lock(&harness.state.autopilot).unwrap());
    let plan_with = |table: &Table, book: &mut AutopilotBook| {
        plan_for(
            &Inputs {
                table,
                catalog: &catalog,
                settings: &settings,
                capabilities: &CapabilityInfo::default(),
                features: &features,
                selected: vec![&media[0]],
                busy: false,
            },
            book,
            Some(&identity),
        )
        .unwrap()
        .plan_id
    };
    assert_eq!(plan_with(table(), &mut book), installed);
    assert_ne!(plan_with(&other, &mut book), installed);
    // The photo changed.
    std::fs::write(&harness.photo, "the same photo, edited").unwrap();
    *lock(&harness.state.autopilot).unwrap() = book;
    harness.checked(noise("strong"));
    assert_ne!(harness.plan().plan_id, installed);
}

// --- Use and Undo ------------------------------------------------------------------------

#[test]
fn use_writes_the_one_fix_into_the_settings_and_records_it() {
    let harness = Harness::new();
    harness.checked(noise("strong"));
    let plan = harness.plan();
    use_checked(&harness.state, &plan.plan_id).unwrap();
    let settings = lock(&harness.state.settings).unwrap().clone();
    assert_eq!(
        settings.fix_stages,
        vec![FixStageSelection {
            fix: "noise".into(),
            model_id: NAFNET.into(),
            ..FixStageSelection::default()
        }]
    );
    assert_eq!(settings.fixes, vec!["noise".to_owned()]);
    // Nothing else, and no pin.
    assert_eq!(settings.selected_model_id, BEST_UPSCALER);
    assert_eq!(settings.output_scale, 4);
    assert!(settings.preset_pins.is_empty());
    // Written to the settings file, so a job sees ordinary settings.
    let (saved, _) = crate::settings::load(&harness.state.paths);
    assert_eq!(saved.fix_stages, settings.fix_stages);
    let after = harness.plan();
    assert_eq!(after.state, "matches");
    let applied = after.applied.unwrap();
    assert_eq!(applied.media_id, "photo");
    assert_eq!(applied.plan_id, plan.plan_id);
    assert_eq!(applied.fields["tick"], true);
    assert_eq!(applied.fields["model_id"], NAFNET);
}

#[test]
fn use_refuses_a_plan_that_is_no_longer_the_one_shown() {
    let harness = Harness::new();
    harness.checked(noise("strong"));
    let shown = harness.plan().plan_id;
    let refuse = |harness: &Harness| {
        let error = use_checked(&harness.state, &shown).unwrap_err();
        assert_eq!(error.to_string(), CHANGED);
        assert!(lock(&harness.state.settings).unwrap().fix_stages.is_empty());
    };
    // Another setting.
    harness.settings(|settings| settings.output_scale = 2);
    refuse(&harness);
    harness.settings(|settings| settings.output_scale = 4);
    // Another photo selected.
    let other = harness.directory.path().join("other.jpg");
    std::fs::write(&other, "x").unwrap();
    {
        let database = lock(&harness.state.database).unwrap();
        database
            .insert_media("other", other.to_str().unwrap(), "other.jpg", "image")
            .unwrap();
        database.select_media("other").unwrap();
    }
    refuse(&harness);
    lock(&harness.state.database)
        .unwrap()
        .select_media("photo")
        .unwrap();
    // The file changed.
    std::fs::write(&harness.photo, "the photo, saved again").unwrap();
    refuse(&harness);
    // A plan that suggests nothing cannot be used either.
    let harness = Harness::new();
    harness.checked(noise("slight"));
    let none = harness.plan().plan_id;
    assert!(use_checked(&harness.state, &none).is_err());
}

#[test]
fn use_refuses_when_the_settings_moved_after_the_plan_was_computed() {
    let harness = Harness::new();
    harness.checked(noise("strong"));
    let plan = harness.plan();
    let CurrentPlan { revision, .. } = current_plan(&harness.state).unwrap();
    harness.settings(|settings| settings.output_scale = 2);
    assert_ne!(
        settings_revision(&lock(&harness.state.settings).unwrap()),
        revision
    );
    assert!(use_checked(&harness.state, &plan.plan_id).is_err());
}

#[test]
fn undo_puts_back_a_tick_the_user_left_alone() {
    let harness = Harness::new();
    harness.checked(noise("strong"));
    use_checked(&harness.state, &harness.plan().plan_id).unwrap();
    undo_checked(&harness.state).unwrap();
    let settings = lock(&harness.state.settings).unwrap().clone();
    assert!(settings.fix_stages.is_empty() && settings.fixes.is_empty());
    assert!(harness.plan().applied.is_none());
    let (saved, _) = crate::settings::load(&harness.state.paths);
    assert!(saved.fix_stages.is_empty());
}

#[test]
fn undo_leaves_a_row_the_user_changed_since() {
    let harness = Harness::new();
    harness.checked(noise("strong"));
    use_checked(&harness.state, &harness.plan().plan_id).unwrap();
    harness.settings(|settings| {
        set_strength(&mut settings.fix_stages[0].params, 0.4);
    });
    undo_checked(&harness.state).unwrap();
    let settings = lock(&harness.state.settings).unwrap().clone();
    assert_eq!(settings.fix_stages.len(), 1);
    assert_eq!(settings.fix_stages[0].model_id, NAFNET);
    assert!((strength_of(&settings.fix_stages[0]) - 0.4).abs() < SAME_STRENGTH);
}

#[test]
fn undo_of_a_changed_model_reverts_only_the_fields_that_still_hold_it() {
    let harness = Harness::new();
    harness.settings(|settings| {
        settings.fix_stages = vec![FixStageSelection {
            fix: "noise".into(),
            model_id: SCUNET.into(),
            ..FixStageSelection::default()
        }];
        settings.fixes = vec!["noise".into()];
    });
    harness.checked(noise("clear"));
    let plan = harness.plan();
    let change = plan.change.clone().unwrap();
    assert_eq!(plan.state, "suggest");
    // Medium of the model the row has: only the strength changes.
    assert_eq!((change.model_id.as_str(), change.strength), (SCUNET, 0.7));
    use_checked(&harness.state, &plan.plan_id).unwrap();
    let applied = harness.plan().applied.unwrap();
    assert_eq!(applied.fields["tick"], false);
    undo_checked(&harness.state).unwrap();
    let settings = lock(&harness.state.settings).unwrap().clone();
    assert_eq!(settings.fix_stages.len(), 1);
    assert_eq!(strength_of(&settings.fix_stages[0]), 1.0);
    assert!(settings.fix_stages[0].params.is_none());
}

#[test]
fn undo_reaches_a_suggestion_applied_for_another_photo() {
    let harness = Harness::new();
    harness.checked(noise("strong"));
    use_checked(&harness.state, &harness.plan().plan_id).unwrap();
    let other = harness.directory.path().join("other.jpg");
    std::fs::write(&other, "x").unwrap();
    {
        let database = lock(&harness.state.database).unwrap();
        database
            .insert_media("other", other.to_str().unwrap(), "other.jpg", "image")
            .unwrap();
        database.select_media("other").unwrap();
    }
    let plan = harness.plan();
    assert_eq!(plan.media_id, "other");
    assert_eq!(plan.applied.unwrap().media_id, "photo");
    undo_checked(&harness.state).unwrap();
    assert!(lock(&harness.state.settings).unwrap().fix_stages.is_empty());
}

#[test]
fn at_same_size_use_makes_the_fix_the_main_model_and_undo_puts_it_back() {
    let harness = Harness::new();
    harness.settings(|settings| {
        settings.task = "denoise".into();
        settings.output_scale = 1;
        settings.selected_model_id = String::new();
    });
    harness.checked(noise("strong"));
    let plan = harness.plan();
    assert_eq!(plan.state, "suggest", "{plan:?}");
    use_checked(&harness.state, &plan.plan_id).unwrap();
    assert_eq!(
        lock(&harness.state.settings).unwrap().selected_model_id,
        NAFNET
    );
    undo_checked(&harness.state).unwrap();
    let settings = lock(&harness.state.settings).unwrap().clone();
    assert_eq!(settings.selected_model_id, "");
    assert!(settings.fix_stages.is_empty());
}

#[test]
fn use_ticks_the_fix_at_its_place_in_the_default_order() {
    let mut stages = vec![FixStageSelection {
        fix: "colour".into(),
        ..FixStageSelection::default()
    }];
    apply_fix(
        &mut stages,
        &AutopilotChange {
            fix: "jpeg".into(),
            model_id: FBCNN.into(),
            strength: 0.4,
            held_by: None,
            ..AutopilotChange::default()
        },
    );
    assert_eq!(stages[0].fix, "jpeg");
    assert_eq!(stages[0].params.as_ref().unwrap()["strength"], 0.4);
    apply_fix(
        &mut stages,
        &AutopilotChange {
            fix: "blur".into(),
            model_id: "nafnet_gopro_deblur".into(),
            strength: 1.0,
            held_by: None,
            ..AutopilotChange::default()
        },
    );
    let order: Vec<&str> = stages.iter().map(|stage| stage.fix.as_str()).collect();
    assert_eq!(order, ["jpeg", "blur", "colour"]);
}

/// EQ H-5: settings change while a job runs; the job keeps the request it was queued with.
#[test]
fn undo_works_while_a_job_runs() {
    let harness = Harness::new();
    harness.checked(noise("strong"));
    use_checked(&harness.state, &harness.plan().plan_id).unwrap();
    running_job(&harness, "mps");
    undo_checked(&harness.state).unwrap();
    assert!(lock(&harness.state.settings).unwrap().fix_stages.is_empty());
}

// --- the preview's slot b ------------------------------------------------------------------

fn patch_input() -> StartBatchInput {
    serde_json::from_value(json!({
        "media_ids": ["photo"], "batch_mode": false, "task": "upscale",
        "model_id": BEST_UPSCALER, "video_model_id": "frame_by_frame",
        "fix_stages": [], "custom_model_path": "", "output_directory": "",
        "output_format": "png", "output_scale": 4, "preserve_metadata": true,
        "jpeg_quality": 98, "device": "cpu", "tile_size": 256, "halo": 32,
        "precision": "fp32", "safe_memory": false, "deflicker": false,
        "deflicker_window": 3, "video_container": "mp4", "video_crf": 18,
        "enable_live_preview": true,
        "allow_unsafe_pickle_model": false,
    }))
    .unwrap()
}

fn patch_ask(slot: &str, alternative: Option<String>) -> crate::patch_preview::PatchAsk {
    crate::patch_preview::PatchAsk {
        media_id: "photo".into(),
        slot: slot.into(),
        region: PatchRegion {
            x: 0,
            y: 0,
            width: 384,
            height: 384,
        },
        frame_index: None,
        input: patch_input(),
        replace: None,
        alternative,
        alternative_offers: None,
        stage_limit: None,
        force: true,
    }
}

#[test]
fn slot_b_previews_the_suggested_plan_built_by_the_host() {
    let harness = Harness::new();
    harness.install(NAFNET);
    harness.install(BEST_UPSCALER);
    harness.checked(noise("strong"));
    let plan_id = harness.plan().plan_id;
    crate::patch_preview::request_checked(&harness.state, patch_ask("b", Some(plan_id.clone())))
        .unwrap();
    let sent = harness.sent();
    assert_eq!(sent.len(), 1, "{sent:?}");
    let stages = sent[0]["data"]["stages"].as_array().unwrap();
    assert_eq!(stages.len(), 2);
    assert_eq!(stages[0]["fix"], "noise");
    assert_eq!(stages[0]["model_id"], NAFNET);
    assert_eq!(stages[1]["model_id"], BEST_UPSCALER);
    // Slot a, a stale id, or a model swap beside it are refused.
    assert!(crate::patch_preview::request_checked(
        &harness.state,
        patch_ask("a", Some(plan_id.clone()))
    )
    .is_err());
    assert!(crate::patch_preview::request_checked(
        &harness.state,
        patch_ask("b", Some("0".repeat(32)))
    )
    .is_err());
    let mut swapped = patch_ask("b", Some(plan_id));
    swapped.replace = Some(crate::patch_preview::PatchReplace {
        slot: "b".into(),
        fix: "upscale".into(),
        model_id: "hat_s_x4".into(),
    });
    assert!(crate::patch_preview::request_checked(&harness.state, swapped).is_err());
    assert!(harness.sent().is_empty());
}

// --- privacy -----------------------------------------------------------------------------

#[test]
fn a_crash_report_carries_no_finding_and_no_file_name() {
    let harness = Harness::new();
    harness.checked(noise("strong"));
    use_checked(&harness.state, &harness.plan().plan_id).unwrap();
    running_job(&harness, "mps");
    let report = crate::crash_reports::CrashReport::new("host", "a crash").with_job(&harness.state);
    let text = serde_json::to_string(&report).unwrap();
    for private in [
        "IMG_0412",
        "strong",
        "severity",
        "6400",
        "autopilot",
        "noise",
    ] {
        assert!(!text.contains(private), "{private} in {text}");
    }
}

#[test]
fn the_suggestions_switch_is_a_host_preference_a_window_save_keeps() {
    let harness = Harness::new();
    let mut from_window = lock(&harness.state.settings).unwrap().clone();
    from_window.suggestions = false;
    crate::commands::save_settings_checked(&harness.state, from_window).unwrap();
    assert!(lock(&harness.state.settings).unwrap().suggestions);
    crate::commands::apply_preference(&harness.state, "suggestions", &json!(false)).unwrap();
    assert!(!crate::settings::load(&harness.state.paths).0.suggestions);
    assert!(
        crate::commands::apply_preference(&harness.state, "suggestions", &json!("on")).is_err()
    );
}

// --- Full 0.7.0 multi-field photo & video recipes ---------------------------------------

#[test]
fn full_recipe_picks_content_upscale_scale_faces_and_protects_film_grain_with_undo() {
    let harness = Harness::with_features(&[
        FEATURE,
        "fix_strength",
        "stage_params_and_masks",
        "image_multi_fix",
        "patch_preview",
        "image_faces",
        "image_dehalo",
        "image_lowlight",
        "image_text",
    ]);
    // 1. Small film scan with moderate film grain + blur + 2 small faces:
    //    - switches Content -> `film`
    //    - switches Size -> `2x` (from default 4x)
    //    - ticks `faces` and leaves blur alone in the presence of noise
    //    - protects `film_grain` (does NOT tick digital `noise` removal for `clear` grain!)
    harness.checked(json!({
        "noise": {"severity": 0.55, "level": "clear", "sure": true, "evidence": {"iso": null, "crops_over": 7}},
        "jpeg": {"severity": 0.0, "level": "none", "sure": true, "evidence": {"table_quality": null, "grid_crops": 0}},
        "blur": {"severity": 0.62, "level": "clear", "sure": true, "evidence": {"kind": "defocus", "sharp_crops": 0, "blurred_crops": 6}},
        "halos": {"severity": 0.0, "level": "none", "sure": true, "evidence": {"overshoot": 0.0, "rim_crops": 0}},
        "lowlight": {"severity": 0.0, "level": "none", "sure": true, "evidence": {"median_luma": 118.0, "dark_share": 0.05}},
        "text": {"severity": 0.0, "level": "none", "sure": true, "evidence": {"line_count": 0, "source": "strokes"}},
        "faces": {"severity": 0.80, "level": "strong", "sure": true, "evidence": {"count": 2, "min_face_px": 92, "max_face_px": 115, "needs_restore": true}},
        "upscale": {"severity": 0.55, "level": "clear", "sure": true, "evidence": {"recommended_scale": 2, "reason": "medium", "already_upscaled": false, "width": 2000, "height": 1500, "megapixels": 3.0}},
        "content": {"severity": 0.78, "level": "strong", "sure": true, "evidence": {"kind": "film", "subkind": "grain", "monochrome": false, "tone": "colour", "film_grain": true, "media": "image"}}
    }));

    let plan = harness.plan();
    assert_eq!(plan.state, "suggest", "{plan:?}");
    let change = plan.change.clone().unwrap();
    assert_eq!(change.content.as_deref(), Some("film"));
    assert_eq!(change.output_scale, Some(2));
    assert!(change.fixes.is_empty());
    assert!(plan.notes.iter().any(|n| n.code == "film_grain_kept"));
    assert!(change.steps.iter().any(|s| s.step == "faces"));

    use_checked(&harness.state, &plan.plan_id).unwrap();
    {
        let settings = lock(&harness.state.settings).unwrap();
        assert_eq!(settings.content, "film");
        assert_eq!(settings.output_scale, 2);
        assert_eq!(settings.task, "upscale");
        assert!(settings.fix_stages.is_empty());
        assert!(settings.step_stages.iter().any(|s| s.step == "faces"));
    }
    assert_eq!(harness.plan().state, "matches");

    undo_checked(&harness.state).unwrap();
    {
        let settings = lock(&harness.state.settings).unwrap();
        assert_eq!(settings.content, "photo");
        assert_eq!(settings.output_scale, 4);
        assert!(settings.fix_stages.is_empty());
        assert!(settings.step_stages.is_empty());
    }
}

#[test]
fn high_res_photo_recommends_same_size_and_switches_task_to_denoise_with_undo() {
    let harness = Harness::new();
    harness.checked(json!({
        "noise": {"severity": 0.80, "level": "strong", "sure": true, "evidence": {"iso": 6400, "crops_over": 9}},
        "jpeg": {"severity": 0.0, "level": "none", "sure": true, "evidence": {"table_quality": 95, "grid_crops": 0}},
        "blur": {"severity": 0.0, "level": "none", "sure": true, "evidence": {"kind": "none", "sharp_crops": 8, "blurred_crops": 0}},
        "halos": {"severity": 0.0, "level": "none", "sure": true, "evidence": {"overshoot": 0.0, "rim_crops": 0}},
        "lowlight": {"severity": 0.0, "level": "none", "sure": true, "evidence": {"median_luma": 120.0, "dark_share": 0.0}},
        "text": {"severity": 0.0, "level": "none", "sure": true, "evidence": {"line_count": 0, "source": "strokes"}},
        "faces": {"severity": 0.0, "level": "none", "sure": true, "evidence": {"count": 0, "min_face_px": 0, "max_face_px": 0, "needs_restore": false}},
        "upscale": {"severity": 0.0, "level": "none", "sure": true, "evidence": {"recommended_scale": 1, "reason": "high_res", "already_upscaled": false, "width": 4000, "height": 3000, "megapixels": 12.0}},
        "content": {"severity": 0.0, "level": "none", "sure": true, "evidence": {"kind": "photo", "subkind": "", "monochrome": false, "tone": "colour", "film_grain": false, "media": "image"}}
    }));

    let plan = harness.plan();
    assert_eq!(plan.state, "suggest");
    let view = serde_json::to_value(&plan).unwrap();
    assert_eq!(explainer(&view, "upscaler")["action"], "remove");
    assert_eq!(
        explainer(&view, "size")["because"][0]["args"]["reason"],
        "high_res"
    );
    assert!(plan.alternatives.is_empty());
    let change = plan.change.clone().unwrap();
    assert_eq!(change.output_scale, Some(1));
    assert_eq!(change.fixes.len(), 1);
    assert_eq!(change.fixes[0].fix, "noise");

    use_checked(&harness.state, &plan.plan_id).unwrap();
    {
        let settings = lock(&harness.state.settings).unwrap();
        assert_eq!(settings.task, "denoise");
        assert_eq!(settings.output_scale, 1);
        assert_eq!(settings.selected_model_id, NAFNET);
    }
    undo_checked(&harness.state).unwrap();
    {
        let settings = lock(&harness.state.settings).unwrap();
        assert_eq!(settings.task, "upscale");
        assert_eq!(settings.output_scale, 4);
        assert_eq!(settings.selected_model_id, BEST_UPSCALER);
    }
}

#[test]
fn clean_high_res_video_with_no_defects_reports_no_confident_finding_instead_of_empty_recipe() {
    let harness = Harness::with_features(&[FEATURE, "fix_strength", "stage_params_and_masks"]);
    lock(&harness.state.database)
        .unwrap()
        .update_media_probe(
            harness.photo.to_str().unwrap(),
            "video",
            1440,
            1920,
            60,
            29.34,
            2.0,
            "",
            "",
            "",
            true,
            "",
        )
        .unwrap();
    harness.settings(|s| {
        s.task = "video".into();
        s.video_task = "upscale".into();
        s.output_scale = 4;
        s.selected_video_model_id = "frame_by_frame".into();
        s.deflicker = false;
    });
    harness.checked(json!({
        "noise": {"severity": 0.0, "level": "none", "sure": true, "evidence": {"crops_over": 0}},
        "jpeg": {"severity": 0.0, "level": "none", "sure": true, "evidence": {"grid_crops": 0}},
        "blur": {"severity": 0.0, "level": "none", "sure": true, "evidence": {"kind": "none", "sharp_crops": 8, "blurred_crops": 0}},
        "halos": {"severity": 0.0, "level": "none", "sure": true, "evidence": {"overshoot": 0.0, "rim_crops": 0}},
        "lowlight": {"severity": 0.0, "level": "none", "sure": true, "evidence": {"median_luma": 120.0, "dark_share": 0.0}},
        "faces": {"severity": 0.0, "level": "none", "sure": true, "evidence": {"count": 0, "min_face_px": 0, "max_face_px": 0, "needs_restore": false}},
        "upscale": {"severity": 0.0, "level": "none", "sure": true, "evidence": {"recommended_scale": 1, "reason": "already_upscaled", "already_upscaled": true, "width": 1440, "height": 1920, "megapixels": 2.76}},
        "content": {"severity": 0.0, "level": "none", "sure": true, "evidence": {"kind": "photo", "subkind": "", "monochrome": false, "tone": "colour", "film_grain": false, "media": "video"}},
        "scan": {"severity": 0.0, "level": "none", "sure": true, "evidence": {"scan": "progressive"}},
        "flicker": {"severity": 0.0, "level": "none", "sure": true, "evidence": {}},
        "shake": {"severity": 0.0, "level": "none", "sure": true, "evidence": {}}
    }));

    let plan = harness.plan();
    assert_eq!(plan.state, "none");
    assert!(plan.change.is_none());
    assert_eq!(plan.reason.code, "no_confident_finding");
}

#[test]
fn video_recipe_sets_old_video_deinterlace_deflicker_and_stabilise_with_undo() {
    let harness = Harness::with_features(&[
        FEATURE,
        "fix_strength",
        "stage_params_and_masks",
        "image_multi_fix",
        "video_deinterlace",
        "video_inverse_telecine",
        "video_stabilise",
        "image_faces",
    ]);
    lock(&harness.state.database)
        .unwrap()
        .update_media_probe(
            harness.photo.to_str().unwrap(),
            "video",
            720,
            480,
            120,
            29.97,
            4.0,
            "",
            "",
            "",
            true,
            "",
        )
        .unwrap();
    harness.settings(|s| {
        s.task = "video".into();
        s.video_task = "denoise".into();
        s.output_scale = 1;
        s.selected_video_model_id = "frame_by_frame".into();
        s.deflicker = false;
    });

    harness.checked(json!({
        "noise": {"severity": 0.0, "level": "none", "sure": true, "evidence": {}},
        "jpeg": {"severity": 0.65, "level": "clear", "sure": true, "evidence": {}},
        "blur": {"severity": 0.0, "level": "none", "sure": true, "evidence": {}},
        "halos": {"severity": 0.0, "level": "none", "sure": true, "evidence": {}},
        "faces": {"severity": 0.0, "level": "none", "sure": true, "evidence": {"count": 0, "needs_restore": false}},
        "upscale": {"severity": 0.80, "level": "strong", "sure": true, "evidence": {"recommended_scale": 4, "reason": "sd", "already_upscaled": false}},
        "content": {"severity": 0.85, "level": "strong", "sure": true, "evidence": {"kind": "old_video", "subkind": "interlaced", "monochrome": false, "tone": "colour", "film_grain": false, "media": "video"}},
        "scan": {"severity": 0.82, "level": "strong", "sure": true, "evidence": {"scan": "interlaced", "field_order": "tff", "duplicates": false, "fps": 29.97}},
        "flicker": {"severity": 0.68, "level": "clear", "sure": true, "evidence": {"step_log": 0.025, "bit_depth": 8}},
        "shake": {"severity": 0.62, "level": "clear", "sure": true, "evidence": {"jitter_ratio": 0.006, "smoothing": "medium"}}
    }));

    let plan = harness.plan();
    assert_eq!(plan.state, "suggest", "{plan:?}");
    let change = plan.change.clone().unwrap();
    assert_eq!(change.content.as_deref(), Some("old_video"));
    assert_eq!(change.output_scale, Some(4));
    assert_eq!(change.video_deflicker, Some(true));
    assert!(change.steps.iter().any(|s| s.step == "deinterlace"));
    assert!(change.steps.iter().any(|s| s.step == "stabilise"));

    use_checked(&harness.state, &plan.plan_id).unwrap();
    {
        let settings = lock(&harness.state.settings).unwrap();
        assert_eq!(settings.content, "old_video");
        assert_eq!(settings.video_task, "upscale");
        assert_eq!(settings.output_scale, 4);
        assert!(settings.deflicker);
        assert!(settings.step_stages.iter().any(|s| s.step == "deinterlace"));
        assert!(settings.step_stages.iter().any(|s| s.step == "stabilise"));
    }
    assert_eq!(harness.plan().state, "matches");

    undo_checked(&harness.state).unwrap();
    {
        let settings = lock(&harness.state.settings).unwrap();
        assert_eq!(settings.content, "photo");
        assert_eq!(settings.video_task, "denoise");
        assert_eq!(settings.output_scale, 1);
        assert!(!settings.deflicker);
        assert!(settings.step_stages.is_empty());
    }
}

#[test]
fn video_1x_alternative_preview_keeps_video_task_and_deinterlace() {
    let harness = Harness::with_features(&[
        FEATURE,
        "fix_strength",
        "stage_params_and_masks",
        "image_multi_fix",
        "video_deinterlace",
    ]);
    lock(&harness.state.database)
        .unwrap()
        .update_media_probe(
            harness.photo.to_str().unwrap(),
            "video",
            1920,
            1080,
            120,
            29.97,
            4.0,
            "",
            "",
            "",
            true,
            "",
        )
        .unwrap();
    harness.settings(|s| {
        s.task = "video".into();
        s.video_task = "upscale".into();
        s.output_scale = 2;
        s.selected_video_model_id = "frame_by_frame".into();
    });
    harness.checked(json!({
        "noise": {"severity": 0.80, "level": "strong", "sure": true, "evidence": {}},
        "jpeg": {"severity": 0.0, "level": "none", "sure": true, "evidence": {}},
        "blur": {"severity": 0.0, "level": "none", "sure": true, "evidence": {}},
        "halos": {"severity": 0.0, "level": "none", "sure": true, "evidence": {}},
        "faces": {"severity": 0.0, "level": "none", "sure": true, "evidence": {"count": 0, "needs_restore": false}},
        "upscale": {"severity": 0.80, "level": "strong", "sure": true, "evidence": {"recommended_scale": 1, "reason": "hd", "already_upscaled": false}},
        "content": {"severity": 0.85, "level": "strong", "sure": true, "evidence": {"kind": "old_video", "subkind": "interlaced", "monochrome": false, "tone": "colour", "film_grain": false, "media": "video"}},
        "scan": {"severity": 0.82, "level": "strong", "sure": true, "evidence": {"scan": "interlaced", "field_order": "tff", "duplicates": false, "fps": 29.97}}
    }));

    let plan = harness.plan();
    assert_eq!(plan.state, "suggest", "{plan:?}");
    assert_eq!(plan.change.as_ref().unwrap().output_scale, Some(1));

    let mut preview = patch_input();
    preview.task = "video".into();
    preview.video_task = "upscale".into();
    preview.output_scale = 2;
    apply_alternative(&harness.state, "b", "photo", &plan.plan_id, &mut preview).unwrap();
    assert_eq!(preview.task, "video");
    assert_eq!(preview.video_task, "denoise");
    assert_eq!(preview.output_scale, 1);
    assert!(!preview.model_id.is_empty());
    assert!(preview.step_stages.iter().any(|s| s.step == "deinterlace"));
}

#[test]
fn applying_suggestion_preserves_custom_step_parameters_and_undoes_cleanly() {
    let harness = Harness::with_features(&[
        FEATURE,
        "fix_strength",
        "stage_params_and_masks",
        "image_multi_fix",
        "image_lowlight",
        "image_sharpen",
        "image_text",
    ]);
    let mut ll_params = serde_json::Map::new();
    ll_params.insert("lowlight_strength".into(), json!(0.35));
    let mut text_params = serde_json::Map::new();
    text_params.insert("text_sensitivity".into(), json!("high"));
    harness.settings(|s| {
        s.step_stages = vec![
            StepStageSelection {
                step: "lowlight".into(),
                model_id: Some("cidnet_lowlight".into()),
                params: Some(ll_params.clone()),
                mask_path: None,
            },
            StepStageSelection {
                step: "text".into(),
                model_id: None,
                params: Some(text_params.clone()),
                mask_path: None,
            },
        ];
    });
    harness.checked(json!({
        "noise": {"severity": 0.0, "level": "none", "sure": true, "evidence": {}},
        "jpeg": {"severity": 0.0, "level": "none", "sure": true, "evidence": {}},
        "blur": {"severity": 0.65, "level": "clear", "sure": true, "evidence": {"kind": "defocus", "sharp_crops": 0, "blurred_crops": 6}},
        "halos": {"severity": 0.0, "level": "none", "sure": true, "evidence": {}},
        "lowlight": {"severity": 0.85, "level": "strong", "sure": true, "evidence": {"median_luma": 30.0, "dark_share": 0.6}},
        "text": {"severity": 0.80, "level": "strong", "sure": true, "evidence": {"line_count": 4, "source": "strokes"}},
        "faces": {"severity": 0.0, "level": "none", "sure": true, "evidence": {"count": 0, "needs_restore": false}},
        "upscale": {"severity": 0.55, "level": "clear", "sure": true, "evidence": {"recommended_scale": 4, "reason": "small", "already_upscaled": false}},
        "content": {"severity": 0.80, "level": "strong", "sure": true, "evidence": {"kind": "photo", "subkind": "photo", "monochrome": false, "tone": "colour", "film_grain": false, "media": "image"}}
    }));

    let plan = harness.plan();
    assert_eq!(plan.state, "suggest", "{plan:?}");
    use_checked(&harness.state, &plan.plan_id).unwrap();
    {
        let settings = lock(&harness.state.settings).unwrap();
        let ll = settings
            .step_stages
            .iter()
            .find(|s| s.step == "lowlight")
            .unwrap();
        let tx = settings
            .step_stages
            .iter()
            .find(|s| s.step == "text")
            .unwrap();
        assert_eq!(ll.params, Some(ll_params.clone()));
        assert_eq!(tx.params, Some(text_params.clone()));
    }
    undo_checked(&harness.state).unwrap();
    {
        let settings = lock(&harness.state.settings).unwrap();
        assert!(settings.fix_stages.is_empty());
        assert_eq!(settings.step_stages.len(), 2);
        assert_eq!(settings.step_stages[0].params, Some(ll_params));
        assert_eq!(settings.step_stages[1].params, Some(text_params));
    }
}

#[test]
fn target_size_shrink_runs_at_1x_in_autopilot_without_recommending_upscaler_or_text() {
    let harness = Harness::with_features(&[
        FEATURE,
        "fix_strength",
        "stage_params_and_masks",
        "image_multi_fix",
        "image_text",
        crate::target_size::FEATURE,
    ]);
    {
        let mut catalog = lock(&harness.state.catalog).unwrap();
        for m in &mut catalog.models {
            m.installed = m.native_scale == 1;
        }
    }
    harness.settings(|s| {
        s.task = "upscale".into();
        s.output_scale = 4;
        s.target_size = Some(crate::target_size::TargetSizeSetting {
            kind: "long_edge".into(),
            pixels: 500,
            ..Default::default()
        });
    });
    harness.checked(json!({
        "noise": {"severity": 0.75, "level": "strong", "sure": true, "evidence": {"iso": 3200, "crops_over": 8}},
        "jpeg": {"severity": 0.0, "level": "none", "sure": true, "evidence": {}},
        "blur": {"severity": 0.0, "level": "none", "sure": true, "evidence": {}},
        "halos": {"severity": 0.0, "level": "none", "sure": true, "evidence": {}},
        "lowlight": {"severity": 0.0, "level": "none", "sure": true, "evidence": {}},
        "text": {"severity": 0.80, "level": "strong", "sure": true, "evidence": {"line_count": 3, "source": "strokes"}},
        "faces": {"severity": 0.0, "level": "none", "sure": true, "evidence": {"count": 0, "needs_restore": false}},
        "upscale": {"severity": 0.80, "level": "strong", "sure": true, "evidence": {"recommended_scale": 4, "reason": "small", "already_upscaled": false}},
        "content": {"severity": 0.80, "level": "strong", "sure": true, "evidence": {"kind": "illustration", "subkind": "drawing", "monochrome": false, "tone": "colour", "film_grain": false, "media": "image"}}
    }));

    let plan = harness.plan();
    assert_eq!(plan.state, "suggest", "{plan:?}");
    let change = plan.change.unwrap();
    assert_eq!(change.output_scale, None);
    assert_eq!(change.upscaler_model_id, None);
    assert!(!change.steps.iter().any(|s| s.step == "text"));
    assert_eq!(plan.download_bytes, 0);
}

#[test]
fn autopilot_never_suggests_models_requiring_terms_acceptance() {
    let harness = Harness::with_features(&[
        FEATURE,
        "fix_strength",
        "stage_params_and_masks",
        "image_multi_fix",
        "image_faces",
        "image_lowlight",
    ]);
    {
        let mut catalog = lock(&harness.state.catalog).unwrap();
        for model in &mut catalog.models {
            model.installed = true;
            model.terms_acceptance_required = true;
        }
    }
    harness.settings(|s| {
        s.task = "upscale".into();
        s.output_scale = 4;
    });
    harness.checked(json!({
        "noise": {"severity": 0.80, "level": "strong", "sure": true, "evidence": {"iso": 3200, "crops_over": 8}},
        "jpeg": {"severity": 0.75, "level": "strong", "sure": true, "evidence": {"blockiness": 2.4}},
        "blur": {"severity": 0.75, "level": "strong", "sure": true, "evidence": {"kind": "defocus", "sharp_crops": 0, "blurred_crops": 8}},
        "halos": {"severity": 0.0, "level": "none", "sure": true, "evidence": {}},
        "lowlight": {"severity": 0.85, "level": "strong", "sure": true, "evidence": {"median_luma": 25.0, "dark_share": 0.7}},
        "text": {"severity": 0.0, "level": "none", "sure": true, "evidence": {}},
        "faces": {"severity": 0.85, "level": "strong", "sure": true, "evidence": {"count": 2, "needs_restore": true}},
        "upscale": {"severity": 0.80, "level": "strong", "sure": true, "evidence": {"recommended_scale": 4, "reason": "small", "already_upscaled": false}},
        "content": {"severity": 0.80, "level": "strong", "sure": true, "evidence": {"kind": "photo", "subkind": "photo", "monochrome": false, "tone": "colour", "film_grain": false, "media": "image"}}
    }));

    let plan = harness.plan();
    if let Some(change) = plan.change {
        assert_eq!(change.upscaler_model_id, None, "{change:?}");
        assert!(change.fixes.is_empty(), "{change:?}");
        assert!(
            !change
                .steps
                .iter()
                .any(|s| s.step == "faces" || s.step == "lowlight"),
            "{change:?}"
        );
    }
}

#[test]
fn autopilot_never_suggests_coming_soon_models() {
    let harness = Harness::with_features(&[
        FEATURE,
        "fix_strength",
        "stage_params_and_masks",
        "image_multi_fix",
        "image_faces",
        "image_lowlight",
    ]);
    {
        let mut catalog = lock(&harness.state.catalog).unwrap();
        // Keep only coming-soon models (plus give them fake automated_download_allowed /
        // preset_eligible / installed flags to verify availability == "coming_soon" alone blocks them).
        catalog.models.retain(|m| m.is_coming_soon());
        for model in &mut catalog.models {
            model.installed = true;
            model.automated_download_allowed = true;
            model.preset_eligible = true;
        }
    }
    harness.settings(|s| {
        s.task = "upscale".into();
        s.output_scale = 4;
    });
    harness.checked(json!({
        "noise": {"severity": 0.80, "level": "strong", "sure": true, "evidence": {"iso": 3200, "crops_over": 8}},
        "jpeg": {"severity": 0.75, "level": "strong", "sure": true, "evidence": {"blockiness": 2.4}},
        "blur": {"severity": 0.75, "level": "strong", "sure": true, "evidence": {"kind": "defocus", "sharp_crops": 0, "blurred_crops": 8}},
        "halos": {"severity": 0.0, "level": "none", "sure": true, "evidence": {}},
        "lowlight": {"severity": 0.85, "level": "strong", "sure": true, "evidence": {"median_luma": 25.0, "dark_share": 0.7}},
        "text": {"severity": 0.0, "level": "none", "sure": true, "evidence": {}},
        "faces": {"severity": 0.85, "level": "strong", "sure": true, "evidence": {"count": 2, "needs_restore": true}},
        "upscale": {"severity": 0.80, "level": "strong", "sure": true, "evidence": {"recommended_scale": 4, "reason": "small", "already_upscaled": false}},
        "content": {"severity": 0.80, "level": "strong", "sure": true, "evidence": {"kind": "photo", "subkind": "photo", "monochrome": false, "tone": "colour", "film_grain": false, "media": "image"}}
    }));

    let plan = harness.plan();
    if let Some(change) = plan.change {
        assert_eq!(change.upscaler_model_id, None, "{change:?}");
        assert!(change.fixes.is_empty(), "{change:?}");
        assert!(
            !change
                .steps
                .iter()
                .any(|s| s.step == "faces" || s.step == "lowlight"),
            "{change:?}"
        );
    }
}

#[test]
fn quicker_use_updates_settings_while_a_job_runs() {
    let harness = apx_best_quicker_fixture();
    let plan = harness.plan();
    let id = plan.alternatives[0].plan_id.clone();
    lock(&harness.state.runtime).unwrap().active_job_id = "job-running".into();
    let busy = current_plan(&harness.state).unwrap().plan.unwrap();
    assert_eq!(busy.reason.code, "busy");
    use_checked(&harness.state, &id).unwrap();
    assert_eq!(lock(&harness.state.settings).unwrap().quality, "quick");
}

#[test]
fn vosr_keeps_the_upscaler_and_pairs_it_with_a_noise_fix() {
    let harness = Harness::new();
    harness.settings(|s| {
        s.quality = "custom".into();
        s.selected_model_id = crate::catalog::VOSR_MODEL_ID.into();
        s.output_scale = 4;
    });
    harness.checked(noise("strong"));
    let plan = harness.plan();
    assert_eq!(plan.check, "checked");
    assert_eq!(plan.state, "suggest");
    let change = plan.change.unwrap();
    assert!(change.fixes.iter().any(|fix| fix.fix == "noise"));
    assert_eq!(change.upscaler_model_id, None);
    assert_eq!(change.output_scale, None);
}
