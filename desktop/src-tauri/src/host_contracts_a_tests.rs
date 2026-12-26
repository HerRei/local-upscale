//! Contract tests for Host Contracts Part A:
//! C2/C4/C5/C6 (FITS + 16-bit), C8 (Suggest offers), C9 (edit_kinds + #219 RAM + skipped fix),
//! C12 (remove_generative), C13 (find_stamps + remove_find), C14 (skipped_before_start).

use crate::test_sparse::SparseLen;

use std::{
    fs,
    path::Path,
    sync::{mpsc, Arc},
    time::Duration,
};

use serde_json::{json, Value};

use crate::{
    autopilot, commands,
    editing::{recommended_cpu_edit_size, StartEditInput, CUSTOM_EDIT_MODEL_ID},
    job_plan::resolve_photo_bit_depth,
    paths::AppPaths,
    repair_mask::{largest_component_share, remove_generative_limit, RepairStroke, StrokeMode},
    results::SkippedStep,
    stamps_find::{find_stamps_waiting, StampRegion},
    state::{lock, AppState},
    types::{
        CapabilityInfo, CustomEditModel, DeviceInfo, EngineInfo, JobStep, StepStageSelection,
        UiSettings, WorkerEnvelope,
    },
    worker,
};

const GIB: u64 = 1024 * 1024 * 1024;

fn test_state(root: &Path, features: &[&str]) -> Arc<AppState> {
    let state = Arc::new(AppState::from_paths(AppPaths::under(root)).unwrap());
    *lock(&state.engine).unwrap() = Some(EngineInfo {
        protocol_version: 1,
        minimum_protocol_version: 1,
        engine_id: "test".into(),
        engine_version: "0.8.0".into(),
        features: features.iter().map(|f| (*f).to_owned()).collect(),
        model_formats: vec!["pth".into(), "onnx".into()],
        video_engines: Vec::new(),
    });
    *lock(&state.capabilities).unwrap() = CapabilityInfo {
        system_ram_total: 16 * GIB,
        system_ram_available: 9 * GIB,
        devices: vec![
            DeviceInfo {
                id: "cpu".into(),
                device_type: "cpu".into(),
                name: "CPU".into(),
                chip: None,
                total_memory: 0,
                free_memory: 0,
                supports_fp16: false,
                is_integrated: false,
                recommended_tile_sizes: vec![256],
                neural_engine: false,
                identity: None,
                speed_modes: None,
            },
            DeviceInfo {
                id: "cuda:0".into(),
                device_type: "cuda".into(),
                name: "RTX 3050".into(),
                chip: None,
                total_memory: 4 * GIB,
                free_memory: 3500 * 1024 * 1024,
                supports_fp16: true,
                is_integrated: false,
                recommended_tile_sizes: vec![256],
                neural_engine: false,
                identity: None,
                speed_modes: None,
            },
        ],
        ..CapabilityInfo::default()
    };
    state
}

fn add_ready_photo(state: &AppState, root: &Path, id: &str, name: &str, w: u32, h: u32) -> String {
    let path = root.join(name);
    fs::write(&path, "pixels").unwrap();
    state.grants.grant_media_file(&path);
    let path_str = path.to_string_lossy().into_owned();
    let db = lock(&state.database).unwrap();
    db.insert_media(id, &path_str, name, "image").unwrap();
    db.update_media_probe(
        &path_str, "image", w, h, 1, 0.0, 0.0, "preview", "", "", true, "",
    )
    .unwrap();
    path_str
}

#[test]
fn c2_c4_c5_c6_fits_settings_media_fields_and_bit_depth_resolution() {
    let dir = tempfile::tempdir().unwrap();
    let state = test_state(dir.path(), &["image", "image_16bit", "image_fits"]);

    // C2: astro and scan content kinds are accepted.
    let mut settings = UiSettings {
        content: "astro".into(),
        ..UiSettings::default()
    };
    commands::save_settings_checked(&state, settings.clone())
        .expect("C2: astro content should be accepted");
    settings.content = "scan".into();
    commands::save_settings_checked(&state, settings.clone())
        .expect("C2: scan content should be accepted");

    // C5 & C6: fits output format + fits_stretch + photo_bit_depth serialized on UiSettings.
    settings.output_format = "fits".into();
    settings.fits_stretch = "none".into();
    settings.photo_bit_depth = "auto".into();
    commands::save_settings_checked(&state, settings)
        .expect("C6: fits output_format should be accepted");
    let snap_json = serde_json::to_value(state.snapshot().unwrap()).unwrap();
    assert_eq!(snap_json["settings"]["fits_stretch"], json!("none"));
    assert_eq!(snap_json["settings"]["photo_bit_depth"], json!("auto"));

    // C4: media_info with source_format, bits, raw_cfa, fits persists on MediaItem.
    let fits_path = dir.path().join("m31.fits");
    fs::write(&fits_path, "SIMPLE  = T").unwrap();
    let fits_str = fits_path.to_string_lossy().into_owned();
    lock(&state.database)
        .unwrap()
        .insert_media("m31", &fits_str, "m31.fits", "image")
        .unwrap();
    let probe = worker::media_probe_request(&state, &fits_str);
    assert_eq!(probe["data"]["fits_stretch"], json!("none"));

    let envelope = WorkerEnvelope {
        message_type: "media_info".into(),
        data: json!({
            "media_path": fits_str,
            "media_kind": "image",
            "width": 4144,
            "height": 2822,
            "frame_count": 1,
            "source_format": "fits",
            "bits": 32,
            "raw_cfa": "bayer",
            "fits": { "linear": true, "mono": true }
        }),
    };
    worker::apply_job_envelope(&state, &envelope).unwrap();
    let media_json = serde_json::to_value(
        lock(&state.database)
            .unwrap()
            .get_media("m31")
            .unwrap()
            .unwrap(),
    )
    .unwrap();
    assert_eq!(media_json["source_format"], json!("fits"));
    assert_eq!(media_json["bits"], json!(32));
    assert_eq!(media_json["raw_cfa"], json!("bayer"));
    assert_eq!(media_json["fits"], json!({"linear": true, "mono": true}));

    // C6: bit-depth resolution from photo_bit_depth + source bits.
    assert_eq!(
        resolve_photo_bit_depth("png", Some("auto"), 8, Some(16)),
        16
    );
    assert_eq!(
        resolve_photo_bit_depth("tif", Some("auto"), 8, Some(32)),
        16
    );
    assert_eq!(resolve_photo_bit_depth("png", Some("auto"), 8, Some(8)), 8);
    // A 10-bit AVIF is high bit depth (R1-03).
    assert_eq!(
        resolve_photo_bit_depth("png", Some("auto"), 8, Some(10)),
        16
    );
    assert_eq!(resolve_photo_bit_depth("png", Some("auto"), 8, None), 8);
    assert_eq!(resolve_photo_bit_depth("png", Some("8"), 16, Some(16)), 8);
    assert_eq!(resolve_photo_bit_depth("tif", Some("16"), 8, Some(8)), 16);
    assert_eq!(resolve_photo_bit_depth("jpg", Some("16"), 8, Some(16)), 8);
    assert_eq!(resolve_photo_bit_depth("dng", Some("8"), 8, Some(16)), 16);
    assert_eq!(resolve_photo_bit_depth("fits", Some("8"), 8, Some(32)), 16);
}

#[test]
fn c8_suggest_offers_emitted_in_order_and_applied_with_cost_and_undo() {
    let dir = tempfile::tempdir().unwrap();
    let state = test_state(
        dir.path(),
        &[
            "image",
            "diagnosis",
            "image_repair",
            "dust_detect",
            "image_dereflect",
        ],
    );
    let (sender, sent) = mpsc::channel();
    *lock(&state.worker.sender).unwrap() = Some(sender);
    {
        let mut settings = lock(&state.settings).unwrap();
        settings.suggestions = true;
        settings.quality = "best".into();
        settings.task = "upscale".into();
        settings.output_scale = 2;
    }
    let photo_path = add_ready_photo(&state, dir.path(), "old", "old.png", 1200, 900);
    lock(&state.database).unwrap().select_media("old").unwrap();

    // Mark diagnosis model installed so request_checked and snapshot() both find it.
    let model_root = state.model_root();
    fs::create_dir_all(&model_root).unwrap();
    {
        let mut guard = lock(&state.catalog).unwrap();
        let catalog = &mut *guard;
        for model in catalog
            .models
            .iter_mut()
            .chain(catalog.step_downloads.iter_mut())
        {
            if model.model_id == "localsr_diagnosis_v2"
                || model.purposes.iter().any(|p| p == "diagnosis")
            {
                let file = model_root.join(&model.filename);
                let handle = fs::File::create(&file).unwrap();
                if model.size_bytes > 0 {
                    handle.set_sparse_len(model.size_bytes).unwrap();
                }
                model.installed = true;
                model.installed_path = Some(file.to_string_lossy().into_owned());
            }
        }
    }

    autopilot::request_checked(&state, "old").unwrap();
    let req_line = sent.recv_timeout(Duration::from_secs(2)).unwrap();
    let req: Value = serde_json::from_str(&req_line).unwrap();
    let identity = autopilot::identity_on_disk(Path::new(&photo_path)).unwrap();

    // Deliver a clean diagnosis carrying monochrome, marks_found, and glass signals.
    let diag = WorkerEnvelope {
        message_type: "diagnosis".into(),
        data: json!({
            "request_id": req["data"]["request_id"],
            "generation": req["data"]["generation"],
            "media_path": req["data"]["media_path"],
            "file_identity": identity,
            "schema": 1,
            "preprocessing": "p1",
            "model_id": req["data"]["model_id"],
            "calibration": "c1",
            "elapsed_seconds": 0.2,
            "defects": {
                "noise": {"severity": 0.0, "level": "none", "sure": true, "evidence": {}},
                "jpeg": {"severity": 0.0, "level": "none", "sure": true, "evidence": {}},
                "content": {"severity": 0.9, "level": "strong", "sure": true, "evidence": {"kind": "photo", "monochrome": true, "tone": "bw"}},
                "monochrome": {"severity": 0.9, "level": "strong", "sure": true, "evidence": {"monochrome": true, "tone": "bw"}},
                "marks_found": {"severity": 0.8, "level": "strong", "sure": true, "evidence": {"count": 14, "crops_with_marks": 3, "marks_per_megapixel": 12.0, "many": false}},
                "glass": {"severity": 0.85, "level": "strong", "sure": true, "evidence": {"score": 0.85, "available": true}}
            },
            "regions": []
        }),
    };
    autopilot::apply_message(&state, &diag).unwrap();
    let snap = state.snapshot().unwrap();
    let plan = snap
        .runtime
        .autopilot
        .expect("autopilot plan should be present");
    let steps_and_codes: Vec<(&str, &str)> = plan
        .offers
        .iter()
        .map(|o| (o.step.as_str(), o.code.as_str()))
        .collect();
    assert_eq!(
        steps_and_codes,
        vec![
            ("colour", "monochrome"),
            ("repair", "marks_found"),
            ("dereflect", "glass")
        ]
    );
    assert_eq!(plan.offers[1].args["count"], json!(14));

    // Plan cost query reflects added offer download bytes and relative_time cost.
    let base_cost = autopilot::suggestion_cost_checked(&state, &plan.plan_id, &[]).unwrap();
    let with_colour =
        autopilot::suggestion_cost_checked(&state, &plan.plan_id, &["colour".into()]).unwrap();
    assert!(
        with_colour.download_bytes > base_cost.download_bytes,
        "adding uninstalled colour offer must increase download_bytes ({} vs {})",
        with_colour.download_bytes,
        base_cost.download_bytes
    );
    // When a colour model carries a measured relative_time weight, added_cost increases too.
    {
        let mut catalog = lock(&state.catalog).unwrap();
        if let Some(colour_model) = catalog
            .models
            .iter_mut()
            .find(|m| !m.is_coming_soon() && m.fixes.iter().any(|f| f == "colour"))
        {
            colour_model.relative_time = 2.0;
        }
    }
    let with_colour_timed =
        autopilot::suggestion_cost_checked(&state, &plan.plan_id, &["colour".into()]).unwrap();
    assert!(
        with_colour_timed.added_cost > base_cost.added_cost,
        "adding weighted colour offer must increase added_cost ({} vs {})",
        with_colour_timed.added_cost,
        base_cost.added_cost
    );

    // Unknown offer is refused.
    assert!(autopilot::use_checked_with_offers(&state, &plan.plan_id, &["bogus".into()]).is_err());

    // Drop the mock sender so use_checked_with_offers does not block waiting for a dust_find reply.
    *lock(&state.worker.sender).unwrap() = None;

    // Using suggestion with selected offers ticks Colour, Dust & scratches, and Reflections.
    autopilot::use_checked_with_offers(
        &state,
        &plan.plan_id,
        &["colour".into(), "repair".into(), "dereflect".into()],
    )
    .unwrap();
    {
        let settings = lock(&state.settings).unwrap();
        assert!(settings.fix_stages.iter().any(|s| s.fix == "colour"));
        assert!(settings.step_stages.iter().any(|s| s.step == "repair"));
        assert!(settings.step_stages.iter().any(|s| s.step == "dereflect"));
    }

    // Undo reverts all three added offers.
    autopilot::undo_checked(&state).unwrap();
    {
        let settings = lock(&state.settings).unwrap();
        assert!(!settings.fix_stages.iter().any(|s| s.fix == "colour"));
        assert!(!settings.step_stages.iter().any(|s| s.step == "repair"));
        assert!(!settings.step_stages.iter().any(|s| s.step == "dereflect"));
    }
}

#[test]
fn c9_edit_kinds_exported_and_in_snapshot() {
    let resource_path = Path::new(env!("CARGO_MANIFEST_DIR")).join("resources/edit-catalog.json");
    assert!(
        resource_path.is_file(),
        "C9: desktop/src-tauri/resources/edit-catalog.json must exist"
    );
    let raw: Value = serde_json::from_str(&fs::read_to_string(&resource_path).unwrap()).unwrap();
    let kinds = raw["edit_kinds"]
        .as_array()
        .expect("C9: edit-catalog.json must contain edit_kinds");
    assert_eq!(kinds.len(), 3);

    let dir = tempfile::tempdir().unwrap();
    let state = test_state(dir.path(), &["image"]);
    let snap = state.snapshot().unwrap();
    let names: Vec<&str> = snap
        .edit
        .edit_kinds
        .iter()
        .map(|item| item.kind.as_str())
        .collect();
    assert_eq!(names, vec!["remove", "restyle", "light"]);
    for rule in &snap.edit.edit_kinds {
        assert!(!rule.family.is_empty());
        assert!(!rule.words.is_empty());
    }
}

#[test]
fn c9_cpu_ram_and_custom_gguf_refusal_before_start() {
    let dir = tempfile::tempdir().unwrap();
    let state = test_state(
        dir.path(),
        &["image", "image_edit", "edit_placement", "edit_expert"],
    );
    lock(&state.runtime).unwrap().worker = "ready".into();
    let _photo = add_ready_photo(&state, dir.path(), "p1", "p1.png", 512, 512);
    let out_dir = dir.path().join("out");
    fs::create_dir_all(&out_dir).unwrap();
    state.grants.grant_output_folder(&out_dir);

    let runtime_bin = dir.path().join("sd-cli");
    fs::write(&runtime_bin, "#!/bin/sh\n").unwrap();
    *lock(&state.edit_runtime).unwrap() = runtime_bin.to_string_lossy().into_owned();

    // Custom Mage-Flow (cpu_only): ~5 GiB diffusion + 2 GiB encoder + 256 MiB VAE.
    // On 16 GB machine with 9 GiB available RAM and 4 GiB host reserve: 1024 px needs >12 GB.
    let diff = dir.path().join("mage-diff.gguf");
    let enc = dir.path().join("mage-enc.gguf");
    let vis = dir.path().join("mage-vis.gguf");
    let vae = dir.path().join("mage-vae.safetensors");
    for (p, size) in [
        (&diff, 5 * GIB),
        (&enc, 2 * GIB),
        (&vis, 512 * 1024 * 1024),
        (&vae, 256 * 1024 * 1024),
    ] {
        let f = fs::File::create(p).unwrap();
        f.set_sparse_len(size).unwrap();
        state.grants.grant_model_file(p);
    }
    let custom_mage = CustomEditModel {
        family: "mage-flow-edit-turbo".into(),
        diffusion_path: diff.to_string_lossy().into_owned(),
        text_encoder_path: enc.to_string_lossy().into_owned(),
        vision_path: vis.to_string_lossy().into_owned(),
        vae_path: vae.to_string_lossy().into_owned(),
    };
    let mage_model = crate::editing::custom_edit_model(&custom_mage).unwrap();
    assert_eq!(
        recommended_cpu_edit_size(&mage_model, 16 * GIB, 9 * GIB, false),
        None
    );
    assert_eq!(
        recommended_cpu_edit_size(&mage_model, 32 * GIB, 16 * GIB, false),
        Some(768)
    );
    lock(&state.settings).unwrap().custom_edit_model = custom_mage;

    let make_input = |max_dimension: u32, allow_over: bool| StartEditInput {
        then_upscale: false,
        then_scale: None,
        media_id: "p1".into(),
        media_ids: vec!["p1".into()],
        launch_ids: Vec::new(),
        model_id: CUSTOM_EDIT_MODEL_ID.into(),
        prompt: "make it brighter".into(),
        runtime_path: runtime_bin.to_string_lossy().into_owned(),
        device: "cuda:0".into(),
        max_dimension,
        steps: 4,
        seed: 1,
        accepted_terms: true,
        output_directory: out_dir.to_string_lossy().into_owned(),
        ask_output_directory: None,
        edit_text_encoder: "auto".into(),
        edit_vae: "auto".into(),
        edit_vram_limit_mb: Some(0),
        edit_allow_any_size: Some(false),
        edit_allow_over_minimum: Some(allow_over),
        speed: "full".into(),
        reference_ids: Vec::new(),
        expand: None,
        user_loras: Vec::new(),
    };

    let err = commands::start_edit_checked(&state, make_input(1024, false))
        .expect_err("#219: CPU-run edit exceeding available RAM must be refused before Start")
        .to_string();
    assert!(
        err.contains("needs about") && err.contains("RAM"),
        "expected RAM sizing message, got: {err}"
    );

    // Oversized custom GPU GGUF model (5 GiB diffusion on 4 GB RTX 3050) refused before Start.
    lock(&state.settings).unwrap().custom_edit_model = CustomEditModel {
        family: "flux2-klein".into(),
        diffusion_path: diff.to_string_lossy().into_owned(),
        text_encoder_path: enc.to_string_lossy().into_owned(),
        vision_path: String::new(),
        vae_path: vae.to_string_lossy().into_owned(),
    };
    let gpu_err = commands::start_edit_checked(&state, make_input(512, false))
        .expect_err("#219: oversized custom GGUF on 4 GB GPU must be refused before Start")
        .to_string();
    assert!(
        gpu_err.contains("needs about") && gpu_err.contains("GPU memory"),
        "expected GPU memory estimate message, got: {gpu_err}"
    );
}

#[test]
fn c9_named_skipped_fix_notification_and_job_notes() {
    let dir = tempfile::tempdir().unwrap();
    let state = test_state(dir.path(), &["image", "stage_results"]);
    let _photo = add_ready_photo(&state, dir.path(), "m1", "portrait.jpg", 800, 600);
    let out_file = dir.path().join("portrait_4x.png");
    fs::write(&out_file, "png").unwrap();

    // Queue a 2-stage photo job and simulate runtime skipped stage -> job_completed.
    let job_req = json!({
        "type": "job_request",
        "data": {
            "job_id": "j1",
            "image_path": dir.path().join("portrait.jpg"),
            "output_path": out_file,
            "output_format": "png",
            "output_scale": 4,
            "device": "cpu",
            "stages": [
                {"kind": "face_restore", "role": "step", "step": "faces", "model_id": "faces_v1"},
                {"kind": "upscale", "role": "primary", "model_id": "span_photo_x4"}
            ]
        }
    });
    lock(&state.database)
        .unwrap()
        .insert_job("j1", "m1", &job_req.to_string())
        .unwrap();
    {
        let (steps, names) = worker::job_steps_for_with_skipped(&job_req, &[]);
        let mut runtime = lock(&state.runtime).unwrap();
        runtime.active_job_id = "j1".into();
        runtime.job_steps = steps;
        runtime.job_step_names = names;
    }

    worker::apply_job_envelope(
        &state,
        &WorkerEnvelope {
            message_type: "stage_result".into(),
            data: json!({
                "job_id": "j1",
                "stage_index": 0,
                "stage_count": 2,
                "skipped": true,
                "note": "not enough memory"
            }),
        },
    )
    .unwrap();
    let done_data = json!({
        "job_id": "j1",
        "output_path": out_file,
        "notes": "Faces skipped",
        "elapsed_seconds": 1.2
    });
    worker::apply_job_envelope(
        &state,
        &WorkerEnvelope {
            message_type: "job_completed".into(),
            data: done_data.clone(),
        },
    )
    .unwrap();

    assert_eq!(
        worker::finished_notice(&state, &done_data).as_deref(),
        Some("portrait.jpg: done. Faces was skipped: not enough memory")
    );
    let ui = lock(&state.database)
        .unwrap()
        .job_ui("j1")
        .unwrap()
        .unwrap();
    assert_eq!(
        ui.skipped,
        vec![SkippedStep {
            step: "Faces".into(),
            reason: "not enough memory".into(),
        }]
    );

    // Two skipped fixes produce the plural summary notification.
    let plural = json!({
        "job_id": "j1",
        "output_path": out_file,
        "skipped": [
            {"step": "Faces", "reason": "no faces found"},
            {"step": "Blur", "reason": "not enough memory"}
        ]
    });
    assert_eq!(
        worker::finished_notice(&state, &plural).as_deref(),
        Some("portrait.jpg: done. 2 fixes were skipped; the Outputs card lists them.")
    );
}

#[test]
fn b82_failure_notification_follows_notify_on_finish() {
    let dir = tempfile::tempdir().unwrap();
    let state = test_state(dir.path(), &["image"]);
    lock(&state.settings).unwrap().notify_on_finish = true;
    assert!(worker::failed_notice_allowed(&state));
    lock(&state.settings).unwrap().notify_on_finish = false;
    assert!(!worker::failed_notice_allowed(&state));
}

#[test]
fn c12_remove_generative_share_threshold_and_disjoint_blobs() {
    let dir = tempfile::tempdir().unwrap();
    let state = test_state(dir.path(), &["image", "image_remove_objects_generative"]);
    let _photo = add_ready_photo(&state, dir.path(), "m1", "m1.png", 100, 100);

    // One large connected blob covering > 15% of 100x100 photo.
    let big_stroke = vec![RepairStroke {
        mode: StrokeMode::Paint,
        size: 50.0,
        points: vec![50.0, 50.0, 50.0, 55.0],
    }];
    assert!(remove_generative_limit(&big_stroke, 100, 100).is_some());
    commands::set_step_strokes_checked(&state, "m1", "remove", &big_stroke).unwrap();
    let media = lock(&state.database)
        .unwrap()
        .get_media("m1")
        .unwrap()
        .unwrap();
    let limit = media
        .remove_generative
        .expect("C12: MediaItem must expose remove_generative when largest component > 15%");
    assert!(limit.share > 0.15);
    assert!((limit.limit - 0.15).abs() < 1e-6);

    // Above 15%, Automatic refuses Generative (falls back to MI-GAN) and explicit Generative errors.
    let features = vec!["image_remove_objects_generative".into()];
    let auto_sel = StepStageSelection {
        step: "remove".into(),
        params: Some(
            json!({"remove_method": "auto"})
                .as_object()
                .unwrap()
                .clone(),
        ),
        ..StepStageSelection::default()
    };
    assert_eq!(
        commands::removal_model(&state.model_root(), &features, &auto_sel, Some(limit), None)
            .unwrap(),
        commands::RemovalModel::Gan
    );
    let gen_sel = StepStageSelection {
        step: "remove".into(),
        params: Some(
            json!({"remove_method": "generative"})
                .as_object()
                .unwrap()
                .clone(),
        ),
        ..StepStageSelection::default()
    };
    let gen_err =
        commands::removal_model(&state.model_root(), &features, &gen_sel, Some(limit), None)
            .unwrap_err()
            .to_string();
    assert!(
        gen_err.contains("15%"),
        "expected generative size-limit error, got: {gen_err}"
    );

    // Two disjoint blobs each covering ~10% (~20% total, but largest component ~10% <= 15%).
    let two_small = vec![
        RepairStroke {
            mode: StrokeMode::Paint,
            size: 34.0,
            points: vec![20.0, 20.0],
        },
        RepairStroke {
            mode: StrokeMode::Paint,
            size: 34.0,
            points: vec![80.0, 80.0],
        },
    ];
    let max_share = largest_component_share(&two_small, 100, 100);
    assert!(max_share > 0.07 && max_share <= 0.15, "got {max_share}");
    commands::set_step_strokes_checked(&state, "m1", "remove", &two_small).unwrap();
    let media_after = lock(&state.database)
        .unwrap()
        .get_media("m1")
        .unwrap()
        .unwrap();
    assert!(
        media_after.remove_generative.is_none(),
        "disjoint blobs each under 15% must not trigger remove_generative"
    );
}

#[test]
fn c13_find_stamps_forwarding_and_remove_find_feature() {
    let dir = tempfile::tempdir().unwrap();
    let state = test_state(dir.path(), &["image", "text_detect"]);
    let snap = state.snapshot().unwrap();
    let features = &snap.engine.unwrap().features;
    assert!(
        features.iter().any(|f| f == "remove_find"),
        "C13: host must expose remove_find feature when text_detect is available; got {features:?}"
    );

    // Now test find_stamps_waiting forwarding to engine and parsing stamps_found.
    let state = test_state(dir.path(), &["image", "text_detect", "remove_find"]);
    let _photo = add_ready_photo(&state, dir.path(), "scan", "scan.png", 400, 300);
    let (sender, receiver) = mpsc::channel();
    *lock(&state.worker.sender).unwrap() = Some(sender);
    let worker_state = Arc::clone(&state);
    let engine = std::thread::spawn(move || {
        let line = receiver.recv_timeout(Duration::from_secs(5)).unwrap();
        let request: Value = serde_json::from_str(&line).unwrap();
        worker::apply_job_envelope(
            &worker_state,
            &WorkerEnvelope {
                message_type: "stamps_found".into(),
                data: json!({
                    "request_id": request["data"]["request_id"],
                    "width": 400,
                    "height": 300,
                    "regions": [
                        {"kind": "date", "corners": [310.0, 260.0, 390.0, 260.0, 390.0, 285.0, 310.0, 285.0]}
                    ]
                }),
            },
        )
        .unwrap();
        request
    });
    let found = find_stamps_waiting(
        &state,
        "scan",
        &["date".into(), "text".into()],
        None,
        Duration::from_secs(5),
    )
    .unwrap();
    let request = engine.join().unwrap();
    assert_eq!(request["type"], "find_stamps_request");
    assert_eq!(request["data"]["kinds"], json!(["date", "text"]));
    assert_eq!(request["data"]["media_id"], json!("scan"));
    assert_eq!((found.width, found.height), (400, 300));
    assert_eq!(
        found.regions,
        vec![StampRegion {
            kind: "date".into(),
            corners: vec![310.0, 260.0, 390.0, 260.0, 390.0, 285.0, 310.0, 285.0],
        }]
    );
}

#[test]
fn c14_unpainted_repair_job_step_skipped_before_start() {
    let dir = tempfile::tempdir().unwrap();
    let state = test_state(dir.path(), &["image", "image_repair"]);
    let _photo = add_ready_photo(&state, dir.path(), "m1", "clean.png", 400, 300);

    // Job with unpainted repair dropped into skipped_before_start + 1 active upscale stage.
    let job_req = json!({
        "type": "job_request",
        "data": {
            "job_id": "j_c14",
            "image_path": dir.path().join("clean.png"),
            "output_path": dir.path().join("clean_4x.png"),
            "output_format": "png",
            "output_scale": 4,
            "device": "cpu",
            "stages": [
                {"kind": "upscale", "role": "primary", "model_id": "span_photo_x4"}
            ]
        }
    });
    let (steps, names) = worker::job_steps_for_with_skipped(&job_req, &["repair".into()]);
    assert_eq!(steps.len(), 2);
    assert_eq!(steps[0].kind, "repair");
    assert_eq!(steps[0].state, "skipped");
    assert!(steps[0].skipped_before_start);
    assert_eq!(steps[1].kind, "upscale");
    assert!(!steps[1].skipped_before_start);

    // Round-trip serialization keeps skipped_before_start only when true.
    let s0 = serde_json::to_value(&steps[0]).unwrap();
    let s1 = serde_json::to_value(&steps[1]).unwrap();
    assert_eq!(s0["skipped_before_start"], json!(true));
    assert!(s1.get("skipped_before_start").is_none());

    // stage_started for active stage 0 of 1 must display "Step 1 of 1", not "Step 2 of 2".
    {
        let mut runtime = lock(&state.runtime).unwrap();
        runtime.active_job_id = "j_c14".into();
        runtime.job_steps = steps;
        runtime.job_step_names = names;
    }
    worker::apply_job_envelope(
        &state,
        &WorkerEnvelope {
            message_type: "stage_started".into(),
            data: json!({
                "job_id": "j_c14",
                "stage_index": 0,
                "stage_count": 1,
                "stage_kind": "upscale",
                "model_name": "SPAN"
            }),
        },
    )
    .unwrap();
    let runtime = lock(&state.runtime).unwrap();
    assert!(
        runtime.status_title.starts_with("Step 1 of 1"),
        "C14: skipped_before_start step must not be counted in Step x of y; got {:?}",
        runtime.status_title
    );
    assert_eq!(runtime.job_steps[0].state, "skipped");
    assert_eq!(runtime.job_steps[1].state, "running");

    // Ensure StepStageSelection import stays tested with repair step.
    let _ = StepStageSelection {
        step: "repair".into(),
        ..StepStageSelection::default()
    };
    let _ = JobStep::default();
}
