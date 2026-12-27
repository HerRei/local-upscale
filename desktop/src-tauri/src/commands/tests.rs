use super::*;
use crate::paths::AppPaths;
use crate::test_sparse::SparseLen;
use crate::types::{RecipeStage, StepStageSelection};

#[test]
fn w10_saving_a_preset_or_model_switch_keeps_the_supplied_size() {
    let directory = tempfile::tempdir().unwrap();
    let state = AppState::from_paths(AppPaths::under(directory.path())).unwrap();
    let target = crate::target_size::TargetSizeSetting {
        kind: "long_edge".into(),
        pixels: 3000,
        ..Default::default()
    };
    for (quality, model) in [
        ("custom", "hat_s_x4"),
        ("best", "realplksr_nomoswebphoto_x4"),
        ("quick", "localsr_quick_x4_v1"),
    ] {
        save_settings_checked(
            &state,
            UiSettings {
                task: "upscale".into(),
                quality: quality.into(),
                selected_model_id: model.into(),
                output_scale: 3,
                target_size: Some(target.clone()),
                ..UiSettings::default()
            },
        )
        .unwrap();
        let settings = lock(&state.settings).unwrap();
        assert_eq!(settings.quality, quality);
        assert_eq!(settings.selected_model_id, model);
        assert_eq!(settings.output_scale, 3);
        assert_eq!(settings.target_size, Some(target.clone()));
    }
}

#[test]
fn the_download_page_is_the_one_the_release_publishes() {
    let release: serde_json::Value =
        serde_json::from_str(include_str!("../../../../ci/public-beta-release.json")).unwrap();
    assert_eq!(release["download_page"], DOWNLOAD_PAGE_URL);
}

#[cfg(unix)]
#[test]
fn catalog_models_can_be_found_and_removed_through_a_linked_model_folder() {
    use std::os::unix::fs::symlink;

    let directory = tempfile::tempdir().unwrap();
    let mut paths = AppPaths::under(directory.path());
    let target = directory.path().join("other-volume-models");
    fs::create_dir_all(&target).unwrap();
    fs::create_dir_all(&paths.next_root).unwrap();
    symlink(&target, &paths.model_root).unwrap();

    let model = crate::catalog::bundled_catalog().unwrap().models[0].clone();
    let checkpoint = target.join(&model.filename);
    fs::File::create(&checkpoint)
        .unwrap()
        .set_sparse_len(model.size_bytes)
        .unwrap();
    let unrelated = target.join("my-own-file");
    fs::write(&unrelated, b"keep").unwrap();

    let state = Arc::new(AppState::from_paths(paths.clone()).unwrap());
    assert!(lock(&state.catalog).unwrap().models[0].installed);
    assert!(state.grants.is_app_owned(&checkpoint).unwrap());
    remove_model_checked(&state, &model.model_id).unwrap();
    assert!(!checkpoint.exists());
    assert_eq!(fs::read(&unrelated).unwrap(), b"keep");
    assert!(fs::symlink_metadata(&paths.model_root)
        .unwrap()
        .file_type()
        .is_symlink());
    assert!(!lock(&state.catalog).unwrap().models[0].installed);

    let bundle = lock(&state.catalog).unwrap().interpolation_models[0].clone();
    let bundle_dir = target.join(&bundle.family);
    fs::create_dir_all(&bundle_dir).unwrap();
    for file in &bundle.files {
        fs::File::create(bundle_dir.join(&file.filename))
            .unwrap()
            .set_sparse_len(file.size_bytes)
            .unwrap();
    }
    state.refresh_catalog().unwrap();
    assert!(remove_catalog_bundle(&state, &bundle.model_id).unwrap());
    for file in &bundle.files {
        assert!(!bundle_dir.join(&file.filename).exists());
    }
    assert!(unrelated.is_file());

    // A direct custom root has the same catalog and grant behavior.
    fs::File::create(&checkpoint)
        .unwrap()
        .set_sparse_len(model.size_bytes)
        .unwrap();
    paths.model_root = target.clone();
    let state = AppState::from_paths(paths.clone()).unwrap();
    assert!(lock(&state.catalog).unwrap().models[0].installed);
    assert!(state.grants.is_app_owned(&unrelated).unwrap());
    remove_model_checked(&state, &model.model_id).unwrap();
    assert!(!checkpoint.exists());
    assert!(unrelated.is_file());

    // Configured via settings.model_directory (both direct and symlinked) behaves identically.
    let link_setting = directory.path().join("settings-link");
    symlink(&target, &link_setting).unwrap();
    fs::File::create(&checkpoint)
        .unwrap()
        .set_sparse_len(model.size_bytes)
        .unwrap();
    let paths = AppPaths::under(&directory.path().join("settings-profile"));
    fs::create_dir_all(&paths.model_root).unwrap();
    crate::settings::save(
        &paths,
        &UiSettings {
            model_directory: link_setting.to_string_lossy().into_owned(),
            ..UiSettings::default()
        },
        &[],
    )
    .unwrap();
    let state = AppState::from_paths(paths).unwrap();
    assert!(lock(&state.catalog).unwrap().models[0].installed);
    assert!(state.grants.is_app_owned(&checkpoint).unwrap());
    remove_model_checked(&state, &model.model_id).unwrap();
    assert!(!checkpoint.exists());
    assert!(unrelated.is_file());
}

#[test]
fn save_settings_keeps_host_managed_model_directory_and_gpu_notice_dismissal() {
    let dir = tempfile::tempdir().unwrap();
    let paths = AppPaths::under(dir.path());
    let custom = dir.path().join("custom-models");
    fs::create_dir_all(&custom).unwrap();
    let initial = UiSettings {
        model_directory: custom.to_string_lossy().into_owned(),
        gpu_download_notice_dismissed: true,
        ..UiSettings::default()
    };
    crate::settings::save(&paths, &initial, &[]).unwrap();

    let state = AppState::from_paths(paths.clone()).unwrap();
    save_settings_checked(
        &state,
        UiSettings {
            model_directory: "/tmp/should-not-overwrite".into(),
            gpu_download_notice_dismissed: false,
            output_scale: 2,
            ..UiSettings::default()
        },
    )
    .unwrap();

    let saved = lock(&state.settings).unwrap().clone();
    assert_eq!(saved.model_directory, custom.to_string_lossy());
    assert!(saved.gpu_download_notice_dismissed);
    assert_eq!(saved.output_scale, 2);
}

#[test]
fn multi_fix_requires_a_capable_engine_before_queueing() {
    let mut options = input("upscale");
    options.fix_stages = serde_json::from_value(json!([
        {"fix":"blur","model_id":"blur"}, {"fix":"noise","model_id":"noise"}
    ]))
    .unwrap();
    let mut engine: crate::types::EngineInfo = serde_json::from_value(json!({
            "protocol_version":1,"minimum_protocol_version":1,"engine_id":"test","engine_version":"test",
            "features":["image"],"model_formats":[],"video_engines":[]
        })).unwrap();
    assert!(validate_fix_engine(&options, Some(&engine)).is_err());
    engine.features.push("image_multi_fix".into());
    assert!(validate_fix_engine(&options, Some(&engine)).is_ok());
}

#[test]
fn the_benchmark_is_sent_only_to_an_engine_that_lists_it() {
    let mut engine: crate::types::EngineInfo = serde_json::from_value(json!({
            "protocol_version":1,"minimum_protocol_version":1,"engine_id":"test","engine_version":"test",
            "features":["image"],"model_formats":[],"video_engines":[]
        })).unwrap();
    assert!(benchmark_workload(None).is_err());
    let refusal = benchmark_workload(Some(&engine)).unwrap_err().to_string();
    assert!(refusal.contains("cannot run the benchmark"), "{refusal}");
    engine.features.push("benchmark_v1".into());
    assert_eq!(benchmark_workload(Some(&engine)).unwrap(), "v3");
}

fn target_input(target: crate::target_size::TargetSizeSetting) -> StartBatchInput {
    let mut photo = input("upscale");
    photo.model_id = "span_photo_x4".into();
    photo.output_scale = 2;
    photo.target_size = Some(target);
    photo
}

fn long_edge(pixels: u32) -> crate::target_size::TargetSizeSetting {
    crate::target_size::TargetSizeSetting {
        kind: "long_edge".into(),
        pixels,
        ..Default::default()
    }
}

fn print_size() -> crate::target_size::TargetSizeSetting {
    crate::target_size::TargetSizeSetting {
        kind: "print".into(),
        width: 30.0,
        height: 20.0,
        unit: "cm".into(),
        ppi: Some(300),
        ..Default::default()
    }
}

fn image_selection(skip_upscale: bool) -> ModelSelection {
    ModelSelection::Image {
        model_id: "span_photo_x4".into(),
        path: if skip_upscale {
            String::new()
        } else {
            "/models/span.safetensors".into()
        },
        approved_checkpoint_sha256: None,
        preprocess: Vec::new(),
        step_models: Vec::new(),
        native_scale: if skip_upscale { 1 } else { 4 },
        skip_upscale,
        interpolation: None,
        audio_denoise: None,
    }
}

fn plain_image(path: &str) -> crate::types::MediaItem {
    crate::types::MediaItem {
        id: "media".into(),
        path: path.into(),
        name: "photo.png".into(),
        kind: "image".into(),
        width: 1920,
        height: 1080,
        frame_count: 1,
        fps: 0.0,
        image_sequence: false,
        beside_folder: None,
        sequence_fps: None,
        duration_seconds: 0.0,
        preview_data_url: String::new(),
        thumbnail_data_url: String::new(),
        probe_status: "ready".into(),
        hdr_format: String::new(),
        audio_warning: String::new(),
        has_audio: false,
        field_order: String::new(),
        repair_marks: 0,
        repair_found: 0,
        repair_rev: 0,
        remove_marks: 0,
        remove_rev: 0,
        step_areas: Default::default(),
        own_settings: None,
        scan: None,
        skip_reason: None,
        source_format: None,
        bits: None,
        raw_cfa: None,
        fits: None,
        remove_generative: None,
        proxy: None,
        probe_error_code: None,
        error: String::new(),
        selected: true,
    }
}

#[test]
fn a_target_size_is_sent_as_a_box_instead_of_the_scale_and_named_in_the_file() {
    let mut photo = target_input(print_size());
    let message = build_job_message(
        "job",
        &plain_image("/in/photo.png"),
        Path::new("/out/photo_20x30cm.png"),
        Path::new("/work"),
        &photo,
        &image_selection(false),
    )
    .unwrap();
    let data = &message["data"];
    assert_eq!(
        data["target_size"],
        json!({"max_width": 3543, "max_height": 2362, "match_orientation": true})
    );
    assert_eq!(data["output_ppi"], 300);
    assert!(
        data.get("output_scale").is_none(),
        "the engine is sent a target or a scale, never both"
    );
    assert_eq!(output_ending(&photo).0, "_30x20cm");

    // Only the factor when no target is set: nothing new in the request.
    photo.target_size = None;
    let plain = build_job_message(
        "job",
        &plain_image("/in/photo.png"),
        Path::new("/out/photo_upscaled_2x.png"),
        Path::new("/work"),
        &photo,
        &image_selection(false),
    )
    .unwrap();
    assert_eq!(plain["data"]["output_scale"], 2);
    assert!(plain["data"].get("target_size").is_none());
    assert!(plain["data"].get("output_ppi").is_none());
    assert_eq!(output_ending(&photo).0, "_upscaled_2x");

    // A pixel size without a PPI writes none.
    let long = target_input(long_edge(3000));
    let message = build_job_message(
        "job",
        &plain_image("/in/photo.png"),
        Path::new("/out/photo_3000px.png"),
        Path::new("/work"),
        &long,
        &image_selection(false),
    )
    .unwrap();
    assert_eq!(
        message["data"]["target_size"],
        json!({"max_width": 3000, "max_height": 3000})
    );
    assert!(message["data"].get("output_ppi").is_none());
    assert_eq!(output_ending(&long).0, "_3000px");
}

#[test]
fn a_target_size_never_reaches_video_or_restore() {
    for task in ["denoise", "video"] {
        let mut other = target_input(long_edge(3000));
        other.task = task.into();
        let selection = image_selection(false);
        let sent = match build_job_message(
            "job",
            &plain_image("/in/photo.png"),
            Path::new("/out/x.png"),
            Path::new("/work"),
            &other,
            &selection,
        ) {
            Ok(message) => message,
            Err(_) => continue,
        };
        assert!(sent["data"].get("target_size").is_none(), "{task}");
        assert!(sent["data"].get("output_ppi").is_none(), "{task}");
    }
}

#[test]
fn a_speed_reaches_only_an_engine_that_lists_the_feature() {
    let mut engine: crate::types::EngineInfo = serde_json::from_value(json!({
        "protocol_version": 1,
        "minimum_protocol_version": 1,
        "engine_id": "test",
        "engine_version": "test",
        "features": ["image"],
        "model_formats": [],
        "video_engines": []
    }))
    .unwrap();
    let send = |input: &StartBatchInput, engine: &crate::types::EngineInfo| {
        build_job_message_for_engine(
            "job",
            &plain_image("/in/photo.png"),
            Path::new("/out/photo.png"),
            Path::new("/work"),
            input,
            &image_selection(false),
            Some(engine),
        )
        .unwrap()
    };
    let mut photo = input("upscale");
    photo.model_id = "span_photo_x4".into();
    // Balanced (no speed) is the request it always was, on every engine.
    assert!(validate_speed_mode_engine(&photo, Some(&engine)).is_ok());
    assert!(validate_speed_mode_engine(&photo, None).is_ok());
    assert!(send(&photo, &engine)["data"].get("speed_mode").is_none());
    photo.speed_mode = Some("finest".into());
    assert!(validate_speed_mode_engine(&photo, Some(&engine)).is_err());
    assert!(send(&photo, &engine)["data"].get("speed_mode").is_none());
    engine.features.push(crate::speed_modes::FEATURE.into());
    assert!(validate_speed_mode_engine(&photo, Some(&engine)).is_ok());
    assert_eq!(send(&photo, &engine)["data"]["speed_mode"], "finest");
    photo.speed_mode = Some("balanced".into());
    assert!(send(&photo, &engine)["data"].get("speed_mode").is_none());
    let mut video = photo.clone();
    video.task = "video".into();
    video.speed_mode = Some("faster".into());
    if let Ok(message) = build_job_message_for_engine(
        "job",
        &plain_image("/in/clip.mp4"),
        Path::new("/out/clip.mp4"),
        Path::new("/work"),
        &video,
        &image_selection(false),
        Some(&engine),
    ) {
        assert_eq!(message["data"]["speed_mode"], "faster");
    }
}

#[test]
fn an_unknown_speed_is_refused() {
    let mut settings = UiSettings::default();
    assert!(validate_settings(&settings).is_ok());
    for mode in ["faster", "balanced", "finest"] {
        settings.speed_mode = Some(mode.into());
        assert!(validate_settings(&settings).is_ok(), "{mode}");
    }
    settings.speed_mode = Some("turbo".into());
    assert!(validate_settings(&settings).is_err());
}

#[test]
fn prepare_edit_upscale_omits_saved_speed_mode_on_fixed_speed_routes() {
    use edit_batches::{edit_state, set_chained_upscale_model};

    let directory = tempfile::tempdir().unwrap();
    let state = edit_state(directory.path());
    set_chained_upscale_model(&state);
    {
        let mut caps = lock(&state.capabilities).unwrap();
        caps.devices.extend([
            crate::types::DeviceInfo {
                id: "cpu".into(),
                device_type: "cpu".into(),
                name: "CPU".into(),
                ..Default::default()
            },
            crate::types::DeviceInfo {
                id: "directml:0".into(),
                device_type: "directml".into(),
                name: "DirectML GPU".into(),
                ..Default::default()
            },
            crate::types::DeviceInfo {
                id: "openvino:8680".into(),
                device_type: "openvino".into(),
                name: "Intel GPU (OpenVINO)".into(),
                ..Default::default()
            },
            crate::types::DeviceInfo {
                id: "qnn:0".into(),
                device_type: "npu".into(),
                name: "Snapdragon NPU".into(),
                ..Default::default()
            },
            crate::types::DeviceInfo {
                id: "npu:0".into(),
                device_type: "npu".into(),
                name: "Test NPU".into(),
                ..Default::default()
            },
            crate::types::DeviceInfo {
                id: "xpu:0".into(),
                device_type: "xpu".into(),
                name: "Intel Arc A770".into(),
                speed_modes: Some(crate::types::SpeedModeEffects {
                    faster: false,
                    finest: false,
                }),
                ..Default::default()
            },
            crate::types::DeviceInfo {
                id: "cuda:0".into(),
                device_type: "cuda".into(),
                name: "NVIDIA RTX 4070".into(),
                speed_modes: Some(crate::types::SpeedModeEffects {
                    faster: false,
                    finest: true,
                }),
                ..Default::default()
            },
        ]);
    }

    // Engine lacks the `speed_modes` feature (edit_state sets only `image_edit`).
    for device_id in [
        "cpu",
        "directml:0",
        "openvino:8680",
        "qnn:0",
        "npu:0",
        "xpu:0",
    ] {
        for mode in ["faster", "finest"] {
            {
                let mut settings = lock(&state.settings).unwrap();
                settings.device_id = device_id.into();
                settings.speed_mode = Some(mode.into());
            }
            let (input, _) = prepare_edit_upscale(&state, vec!["a".into()], 2)
                .unwrap_or_else(|err| panic!("{device_id} {mode} should omit speed_mode: {err}"));
            assert_eq!(input.speed_mode, None, "{device_id} {mode}");
        }
    }

    // Partial speed support: `faster` is omitted (succeeds), while live `finest` still requires
    // an engine declaring `speed_modes`.
    {
        let mut settings = lock(&state.settings).unwrap();
        settings.device_id = "cuda:0".into();
        settings.speed_mode = Some("faster".into());
    }
    let (input, _) = prepare_edit_upscale(&state, vec!["a".into()], 2).unwrap();
    assert_eq!(input.speed_mode, None);

    {
        let mut settings = lock(&state.settings).unwrap();
        settings.device_id = "cuda:0".into();
        settings.speed_mode = Some("finest".into());
    }
    assert!(prepare_edit_upscale(&state, vec!["a".into()], 2).is_err());
}

#[test]
fn a_target_size_needs_an_engine_that_lists_the_feature() {
    let mut engine: crate::types::EngineInfo = serde_json::from_value(json!({
        "protocol_version": 1,
        "minimum_protocol_version": 1,
        "engine_id": "test",
        "engine_version": "test",
        "features": ["image"],
        "model_formats": [],
        "video_engines": []
    }))
    .unwrap();
    let photo = target_input(long_edge(3000));
    assert!(validate_target_size_engine(&photo, Some(&engine)).is_err());
    assert!(validate_target_size_engine(&photo, None).is_err());
    // Without a target nothing changes for older engines, and video and Restore are not asked.
    assert!(validate_target_size_engine(&input("upscale"), Some(&engine)).is_ok());
    let mut video = photo.clone();
    video.task = "video".into();
    assert!(validate_target_size_engine(&video, Some(&engine)).is_ok());
    engine.features.push(crate::target_size::FEATURE.into());
    assert!(validate_target_size_engine(&photo, Some(&engine)).is_ok());
}

#[test]
fn the_model_is_left_out_only_when_every_photo_is_only_resized() {
    let directory = tempfile::tempdir().unwrap();
    // The photo of this state is 100 x 80 pixels.
    let (state, ids) = trial_state(directory.path(), 1, upscaler);
    let mut photo = input("upscale");
    photo.model_id = ids[0].clone();
    photo.media_ids = vec!["media".into()];
    photo.target_size = Some(long_edge(50));
    assert!(target_needs_no_model(&state, &photo).unwrap());
    // The photo's own size is only a resize too, and so is anything under 5 % more; 5 % more
    // (105 px of 100) enlarges it.
    photo.target_size = Some(long_edge(100));
    assert!(target_needs_no_model(&state, &photo).unwrap());
    photo.target_size = Some(long_edge(104));
    assert!(target_needs_no_model(&state, &photo).unwrap());
    photo.target_size = Some(long_edge(105));
    assert!(!target_needs_no_model(&state, &photo).unwrap());
    // Without a target, for another task, or for a photo this app does not know: the model stays.
    photo.target_size = None;
    assert!(!target_needs_no_model(&state, &photo).unwrap());
    photo.target_size = Some(long_edge(50));
    photo.task = "denoise".into();
    assert!(!target_needs_no_model(&state, &photo).unwrap());
    photo.task = "upscale".into();
    photo.media_ids = vec!["gone".into()];
    assert!(!target_needs_no_model(&state, &photo).unwrap());
    // With the model left out, the selection runs no upscaler and the request still carries the
    // target for the engine to resize to.
    photo.media_ids = vec!["media".into()];
    let selection = resolve_model_selection(&state, &photo).unwrap();
    let ModelSelection::Image {
        skip_upscale, path, ..
    } = &selection
    else {
        panic!("an image selection");
    };
    assert!(*skip_upscale && path.is_empty());
}

#[test]
fn a_target_size_of_the_photos_size_or_less_does_not_skip_the_model_by_itself() {
    // The factor 1 skips the upscaler; a target is resolved per photo by the engine, and the
    // model is left out only when every photo is only resized (`target_needs_no_model`).
    let mut photo = input("upscale");
    photo.output_scale = 1;
    assert!(upscale_skips_sr(&photo));
    photo.target_size = Some(long_edge(1000));
    assert!(!upscale_skips_sr(&photo));
    assert!(photo_has_work(&photo));
}

#[test]
fn settings_with_a_bad_target_size_are_refused_before_they_are_saved() {
    let mut settings = UiSettings {
        task: "upscale".into(),
        target_size: Some(long_edge(3000)),
        ..UiSettings::default()
    };
    assert!(validate_settings(&settings).is_ok());
    settings.target_size = Some(long_edge(0));
    let error = validate_settings(&settings).unwrap_err().to_string();
    assert!(error.contains("Size:"), "{error}");
    settings.target_size = Some(crate::target_size::TargetSizeSetting {
        ppi: Some(99_999),
        ..long_edge(3000)
    });
    assert!(validate_settings(&settings).is_err());
}

#[test]
fn output_bit_depth_16_requires_image_16bit_feature_and_png_or_tiff() {
    let mut options = input("upscale");
    options.output_bit_depth = 16;
    options.output_format = "png".into();

    let mut engine: crate::types::EngineInfo = serde_json::from_value(json!({
        "protocol_version": 1,
        "minimum_protocol_version": 1,
        "engine_id": "test",
        "engine_version": "test",
        "features": ["image"],
        "model_formats": [],
        "video_engines": []
    }))
    .unwrap();
    assert!(validate_bit_depth_engine(&options, Some(&engine)).is_err());
    assert!(validate_bit_depth_engine(&options, None).is_err());
    // Default 8-bit never requires the feature so old engines stay supported.
    assert!(validate_bit_depth_engine(&input("upscale"), Some(&engine)).is_ok());

    engine.features.push("image_16bit".into());
    assert!(validate_bit_depth_engine(&options, Some(&engine)).is_ok());

    for bad_fmt in ["jpg", "webp", "heic"] {
        options.output_format = bad_fmt.into();
        assert!(validate_start_input(&options, false).is_err(), "{bad_fmt}");
    }
    for good_fmt in ["png", "tif"] {
        options.output_format = good_fmt.into();
        assert!(validate_start_input(&options, false).is_ok(), "{good_fmt}");
    }
    // Missing output_bit_depth in saved v2 settings defaults to 8 without a schema bump.
    let v2_without_depth = json!({
        "schema_version": 2,
        "ui": {"output_format": "png"},
        "recipes": []
    });
    let dir = tempfile::tempdir().unwrap();
    let paths = AppPaths::under(dir.path());
    fs::create_dir_all(&paths.next_root).unwrap();
    fs::write(&paths.settings, v2_without_depth.to_string()).unwrap();
    let (loaded_settings, _) = crate::settings::load(&paths);
    assert_eq!(loaded_settings.output_bit_depth, 8);
}

#[test]
fn multi_fix_serialization_preserves_five_stages_and_restore_primary_role() {
    let prefix: Vec<_> = [
        ("blur", "restore"),
        ("jpeg", "deblock"),
        ("noise", "restore"),
    ]
    .iter()
    .map(|(fix, kind)| ResolvedImageStage {
        kind,
        fix: (*fix).into(),
        model_id: (*fix).into(),
        path: format!("/models/{fix}"),
        params: None,
        mask_path: None,
    })
    .collect();
    let mut options = input("upscale");
    let stages = serde_json::to_value(image_pipeline_stages(
        &prefix,
        &[],
        "main",
        "/models/main",
        false,
        &options,
    ))
    .unwrap();
    let stages = stages.as_array().unwrap();
    assert_eq!(stages.len(), 4);
    assert_eq!(
        stages
            .iter()
            .map(|stage| stage["model_id"].as_str().unwrap())
            .collect::<Vec<_>>(),
        ["blur", "jpeg", "noise", "main"]
    );
    assert_eq!(stages[3]["role"], "primary");
    options.task = "denoise".into();
    options.fix_stages =
        serde_json::from_value(json!([{"fix":"noise","model_id":"noise"}])).unwrap();
    let stages = serde_json::to_value(image_pipeline_stages(
        &prefix[..2],
        &[],
        "noise",
        "/models/noise",
        false,
        &options,
    ))
    .unwrap();
    let stages = stages.as_array().unwrap();
    assert_eq!(stages.len(), 3);
    assert_eq!(stages[2]["role"], "primary");
    assert_eq!(stages[2]["fix"], "noise");
}

#[test]
fn multi_fix_host_resolves_every_catalog_stage_and_rejects_invalid_choices() {
    use crate::types::FixStageSelection;
    let directory = tempfile::tempdir().unwrap();
    let paths = crate::paths::AppPaths::under(directory.path());
    fs::create_dir_all(&paths.next_root).unwrap();
    fs::create_dir_all(&paths.model_root).unwrap();
    let state = AppState::from_paths(paths).unwrap();
    {
        let mut catalog = lock(&state.catalog).unwrap();
        for model in &mut catalog.models {
            model.installed = true;
            model.installed_path = Some(format!("/models/{}", model.filename));
        }
    }
    let mut options = input("upscale");
    options.model_id = "hat_s_x4".into();
    options.fix_stages = [
        ("blur", "nafnet_gopro_deblur"),
        ("jpeg", "fbcnn_color"),
        ("noise", "scunet_color_real_psnr"),
    ]
    .iter()
    .map(|(fix, id)| FixStageSelection {
        fix: (*fix).into(),
        model_id: (*id).into(),
        ..Default::default()
    })
    .collect();
    match resolve_model_selection(&state, &options).unwrap() {
        ModelSelection::Image { preprocess, .. } => {
            assert_eq!(
                preprocess
                    .iter()
                    .map(|stage| stage.model_id.as_str())
                    .collect::<Vec<_>>(),
                [
                    "nafnet_gopro_deblur",
                    "fbcnn_color",
                    "scunet_color_real_psnr"
                ]
            );
            assert_eq!(preprocess[1].kind, "deblock");
            assert!(preprocess
                .iter()
                .all(|stage| stage.path.starts_with("/models/")));
        }
        _ => panic!("expected image plan"),
    }
    let valid = options.fix_stages.clone();
    for id in ["unknown", "hat_s_x4", "fbcnn_color"] {
        options.fix_stages[0].model_id = id.into();
        assert!(
            resolve_model_selection(&state, &options).is_err(),
            "accepted {id} as blur"
        );
    }
    options.fix_stages = valid.clone();
    options.fix_stages[1].fix = "blur".into();
    assert!(resolve_model_selection(&state, &options).is_err());
    options.fix_stages = valid.clone();
    lock(&state.catalog)
        .unwrap()
        .models
        .iter_mut()
        .find(|m| m.model_id == "fbcnn_color")
        .unwrap()
        .installed = false;
    assert!(resolve_model_selection(&state, &options).is_err());
    lock(&state.catalog)
        .unwrap()
        .models
        .iter_mut()
        .find(|m| m.model_id == "fbcnn_color")
        .unwrap()
        .installed = true;
    options.task = "denoise".into();
    options.model_id = "scunet_color_real_psnr".into();
    match resolve_model_selection(&state, &options).unwrap() {
        ModelSelection::Image { preprocess, .. } => assert_eq!(preprocess.len(), 2),
        _ => panic!("expected restore plan"),
    }
    options.model_id = "fbcnn_color".into();
    assert!(
        resolve_model_selection(&state, &options).is_err(),
        "Restore primary must be the final fix"
    );
    options.task = "video".into();
    options.model_id = "hat_s_x4".into();
    options.video_model_id = "frame_by_frame".into();
    match resolve_model_selection(&state, &options).unwrap() {
        ModelSelection::Image { preprocess, .. } => assert_eq!(preprocess.len(), 3),
        _ => panic!("expected frame-by-frame video plan"),
    }
    options.video_model_id = "seedvr2_3b".into();
    assert!(resolve_model_selection(&state, &options).is_err());
}

#[test]
fn multi_fix_recipe_validation_accepts_bounded_orders_for_both_image_tasks() {
    let base = serde_json::json!({"id":"r", "name":"r", "task":"upscale", "model_id":"main", "output_scale":4, "tile_size":128, "halo":16, "precision":"fp32", "safe_memory":true});
    let mut recipe: Recipe = serde_json::from_value(base).unwrap();
    for task in ["upscale", "denoise"] {
        recipe.task = task.into();
        recipe.stages = serde_json::from_value(serde_json::json!([
            {"kind":"restore","model_id":"blur","fix":"blur"},
            {"kind":"deblock","model_id":"jpeg","fix":"jpeg"},
            {"kind":"restore","model_id":"noise","fix":"noise"}
        ]))
        .unwrap();
        if task == "upscale" {
            recipe.stages.extend(
                serde_json::from_value::<Vec<RecipeStage>>(serde_json::json!([
                    {"kind":"upscale","model_id":"main"}
                ]))
                .unwrap(),
            );
        }
        assert!(validate_recipe_stages(&recipe).is_ok());
        let good = recipe.stages.clone();
        recipe.stages.insert(0, good[0].clone());
        assert!(validate_recipe_stages(&recipe).is_err());
        recipe.stages = good;
        recipe.stages.swap(0, 2);
        assert!(validate_recipe_stages(&recipe).is_ok());
    }
}

#[test]
fn a_restore_recipe_ends_with_its_restore_model_and_only_restorations_name_a_fix() {
    let base = serde_json::json!({"id":"r", "name":"r", "task":"denoise", "model_id":"main", "output_scale":1, "tile_size":128, "halo":16, "precision":"fp32", "safe_memory":true});
    let mut recipe: Recipe = serde_json::from_value(base).unwrap();
    let stages = |value: Value| serde_json::from_value::<Vec<RecipeStage>>(value).unwrap();
    // A 0.3.5 Restore recipe: one restore stage, no fix named.
    recipe.stages = stages(json!([{"kind":"restore","model_id":"main"}]));
    assert!(validate_recipe_stages(&recipe).is_ok());
    // The host sends Restore's model as a restore stage, never as a deblock.
    recipe.stages = stages(json!([{"kind":"deblock","model_id":"jpeg","fix":"jpeg"}]));
    assert!(validate_recipe_stages(&recipe).is_err());
    recipe.stages = stages(json!([
        {"kind":"restore","model_id":"a"}, {"kind":"restore","model_id":"b"},
        {"kind":"restore","model_id":"c"}, {"kind":"restore","model_id":"d"},
        {"kind":"restore","model_id":"e"}
    ]));
    assert!(validate_recipe_stages(&recipe).is_err());
    recipe.task = "upscale".into();
    for invalid in [
        json!([{"kind":"upscale","model_id":"main","fix":"noise"}]),
        json!([
            {"kind":"upscale","model_id":"main"},
            {"kind":"face_restore","model_id":"face","fix":"blur"}
        ]),
    ] {
        recipe.stages = stages(invalid);
        assert!(validate_recipe_stages(&recipe).is_err());
    }
}

#[test]
fn set_preference_round_trips_all_keys_rejects_bad_input_and_rolls_back_on_error() {
    let directory = tempfile::tempdir().unwrap();
    let paths = crate::paths::AppPaths::under(directory.path());
    fs::create_dir_all(&paths.next_root).unwrap();
    fs::create_dir_all(&paths.model_root).unwrap();
    let state = AppState::from_paths(paths).unwrap();
    lock(&state.runtime).unwrap().active_job_id = "running".into();

    for (name, value) in [
        ("check_updates_at_launch", serde_json::json!(false)),
        ("anonymous_update_count", serde_json::json!(false)),
        ("crash_reports", serde_json::json!(false)),
        ("low_priority", serde_json::json!(true)),
        ("keep_awake", serde_json::json!(false)),
        ("show_in_menu_bar", serde_json::json!(false)),
        ("notify_on_finish", serde_json::json!(false)),
        ("completion_sound", serde_json::json!(true)),
        ("menu_bar_icon_monochrome", serde_json::json!(false)),
        ("colour_blind_palette", serde_json::json!(true)),
        ("auto_cache_cleanup", serde_json::json!(false)),
        ("stopped_job_result", serde_json::json!("keep")),
        ("appearance", serde_json::json!("light")),
        ("contrast", serde_json::json!("high")),
        ("viewer_background", serde_json::json!("grey")),
        ("accent", serde_json::json!("custom")),
        ("accent_custom", serde_json::json!("#F37513")),
        ("interface_scale", serde_json::json!(125)),
        ("language", serde_json::json!("zh-CN")),
    ] {
        apply_preference(&state, name, &value).unwrap();
    }

    let saved = crate::settings::load(&state.paths).0;
    assert!(!saved.check_updates_at_launch);
    assert!(!saved.anonymous_update_count);
    assert!(!saved.crash_reports);
    assert!(saved.low_priority);
    assert!(!saved.keep_awake);
    assert!(!saved.show_in_menu_bar);
    assert!(!saved.notify_on_finish);
    assert!(saved.completion_sound);
    assert!(!saved.menu_bar_icon_monochrome);
    assert!(saved.colour_blind_palette);
    assert!(!saved.auto_cache_cleanup);
    assert_eq!(saved.stopped_job_result, "keep");
    assert_eq!(saved.appearance, "light");
    assert_eq!(saved.contrast, "high");
    assert_eq!(saved.viewer_background, "grey");
    assert_eq!(saved.accent, "custom");
    assert_eq!(saved.accent_custom, "#f37513");
    assert_eq!(saved.interface_scale, 125);
    assert_eq!(saved.language, "zh-CN");

    apply_preference(&state, "language", &serde_json::json!("ja")).unwrap();
    assert_eq!(crate::settings::load(&state.paths).0.language, "ja");

    apply_preference(&state, "stopped_job_result", &serde_json::json!("discard")).unwrap();
    assert_eq!(
        crate::settings::load(&state.paths).0.stopped_job_result,
        "discard"
    );

    // Reject unknown names and bad values.
    assert!(apply_preference(&state, "device_id", &serde_json::json!("cpu")).is_err());
    assert!(apply_preference(&state, "low_priority", &serde_json::json!("yes")).is_err());
    assert!(apply_preference(&state, "keep_awake", &serde_json::json!("yes")).is_err());
    assert!(apply_preference(&state, "stopped_job_result", &serde_json::json!("always")).is_err());
    assert!(apply_preference(&state, "stopped_job_result", &serde_json::json!(true)).is_err());
    assert!(apply_preference(&state, "appearance", &serde_json::json!("sepia")).is_err());
    assert!(apply_preference(&state, "appearance", &serde_json::json!(123)).is_err());
    assert!(apply_preference(&state, "contrast", &serde_json::json!("loud")).is_err());
    assert!(apply_preference(&state, "contrast", &serde_json::json!(true)).is_err());
    assert!(apply_preference(&state, "language", &serde_json::json!("fr")).is_err());
    assert!(apply_preference(&state, "language", &serde_json::json!(123)).is_err());
    assert!(apply_preference(&state, "viewer_background", &serde_json::json!("blue")).is_err());
    assert!(apply_preference(&state, "accent", &serde_json::json!("red")).is_err());
    assert!(apply_preference(&state, "accent", &serde_json::json!(true)).is_err());
    assert!(apply_preference(&state, "accent_custom", &serde_json::json!("red")).is_err());
    assert!(apply_preference(&state, "accent_custom", &serde_json::json!("#fff")).is_err());
    assert!(apply_preference(&state, "accent_custom", &serde_json::json!(123)).is_err());
    assert!(apply_preference(&state, "interface_scale", &serde_json::json!(200)).is_err());
    assert!(apply_preference(&state, "interface_scale", &serde_json::json!("125")).is_err());
    let still_saved = crate::settings::load(&state.paths).0;
    assert_eq!(still_saved.contrast, "high");
    assert_eq!(still_saved.viewer_background, "grey");
    assert_eq!(still_saved.accent, "custom");
    assert_eq!(still_saved.accent_custom, "#f37513");

    // An unreadable settings file refuses the write; memory goes back to match the disk.
    fs::write(&state.paths.settings, b"{ not json").unwrap();
    assert!(apply_preference(&state, "anonymous_update_count", &serde_json::json!(true)).is_err());
    assert!(apply_preference(&state, "appearance", &serde_json::json!("dark")).is_err());
    assert!(apply_preference(&state, "interface_scale", &serde_json::json!(100)).is_err());
    let mem = lock(&state.settings).unwrap();
    assert!(!mem.anonymous_update_count);
    assert_eq!(mem.appearance, "light");
    assert_eq!(mem.interface_scale, 125);
}

#[test]
fn a_full_settings_save_never_changes_host_owned_preferences() {
    let current = UiSettings {
        anonymous_update_count: false,
        appearance: "light".into(),
        colour_blind_palette: true,
        contrast: "high".into(),
        viewer_background: "white".into(),
        accent: "custom".into(),
        accent_custom: "#3ed0c8".into(),
        interface_scale: 125,
        completion_sound: true,
        menu_bar_icon_monochrome: false,
        auto_cache_cleanup: false,
        keep_awake: false,
        stopped_job_result: "discard".into(),
        preview_patch: "manual".into(),
        preview_patch_shown: true,
        hardware_video_encode: true,
        hardware_video_decode: true,
        ..UiSettings::default()
    };
    // A window copy from an older refresh still has defaults for host-owned preferences.
    let mut incoming = UiSettings {
        tile_size: UiSettings::default().tile_size + 64,
        ..UiSettings::default()
    };
    keep_update_switches(&current, &mut incoming);
    assert!(!incoming.anonymous_update_count);
    assert!(incoming.check_updates_at_launch);
    assert_eq!(incoming.appearance, "light");
    assert!(incoming.colour_blind_palette);
    assert_eq!(incoming.contrast, "high");
    assert_eq!(incoming.viewer_background, "white");
    assert_eq!(incoming.accent, "custom");
    assert_eq!(incoming.accent_custom, "#3ed0c8");
    assert_eq!(incoming.interface_scale, 125);
    assert!(incoming.completion_sound);
    assert!(!incoming.menu_bar_icon_monochrome);
    assert!(!incoming.auto_cache_cleanup);
    assert!(!incoming.keep_awake);
    assert_eq!(incoming.stopped_job_result, "discard");
    assert_eq!(incoming.preview_patch, "manual");
    assert!(incoming.preview_patch_shown);
    assert!(incoming.hardware_video_encode);
    assert!(incoming.hardware_video_decode);
    assert_eq!(incoming.tile_size, UiSettings::default().tile_size + 64);

    // Settings saved before 0.3.3 check at launch, and before 0.6.0 auto-clean cache / stopped_job_result.
    let mut saved = serde_json::to_value(UiSettings::default()).unwrap();
    let map = saved.as_object_mut().unwrap();
    map.remove("check_updates_at_launch");
    map.remove("crash_reports");
    map.remove("auto_cache_cleanup");
    map.remove("keep_awake");
    map.remove("stopped_job_result");
    let loaded = serde_json::from_value::<UiSettings>(saved).unwrap();
    assert!(loaded.check_updates_at_launch);
    assert!(!loaded.crash_reports);
    assert!(loaded.auto_cache_cleanup);
    assert!(loaded.keep_awake);
    assert_eq!(loaded.stopped_job_result, "ask");
}

#[test]
fn settings_from_090_custom_themes_validate_and_survive_preference_and_full_saves() {
    let dir = tempfile::tempdir().unwrap();
    let paths = crate::paths::AppPaths::under(dir.path());
    fs::create_dir_all(&paths.next_root).unwrap();
    fs::create_dir_all(&paths.model_root).unwrap();

    let theme_id = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee";
    let custom_themes = serde_json::json!([
        {
            "id": theme_id,
            "format": "localsr-theme",
            "version": 1,
            "name": "Harbour night",
            "based_on": "dark",
            "colours": {
                "background": "#0d1420",
                "panels": "#131c2b",
                "text": "#e6ecf5",
                "accent": "#e0a030"
            },
            "contrast": "standard",
            "shape": { "corners": "default", "edges": "flat", "density": "default" },
            "font_hint": "plex"
        }
    ]);
    let settings_090 = serde_json::json!({
        "schema_version": 2,
        "ui": {
            "appearance": "custom",
            "custom_theme_id": theme_id,
            "custom_themes": custom_themes,
            "tile_size": 256
        },
        "recipes": []
    });
    fs::write(
        &paths.settings,
        serde_json::to_vec_pretty(&settings_090).unwrap(),
    )
    .unwrap();

    let state = AppState::from_paths(paths).unwrap();
    let loaded = lock(&state.settings).unwrap().clone();
    assert_eq!(loaded.appearance, "system");
    assert!(validate_settings(&loaded).is_ok());

    // Unrelated set_preference keeps appearance="custom" and the 0.9.0 custom-theme keys intact.
    apply_preference(&state, "completion_sound", &serde_json::json!(true)).unwrap();
    let after_pref: serde_json::Value =
        serde_json::from_str(&fs::read_to_string(&state.paths.settings).unwrap()).unwrap();
    assert_eq!(after_pref["ui"]["completion_sound"], true);
    assert_eq!(after_pref["ui"]["appearance"], "custom");
    assert_eq!(after_pref["ui"]["custom_theme_id"], theme_id);
    assert_eq!(after_pref["ui"]["custom_themes"], custom_themes);

    // Full save_settings from a window payload without unknown keys still preserves them.
    save_settings_checked(
        &state,
        UiSettings {
            tile_size: 512,
            ..UiSettings::default()
        },
    )
    .unwrap();
    let after_full: serde_json::Value =
        serde_json::from_str(&fs::read_to_string(&state.paths.settings).unwrap()).unwrap();
    assert_eq!(after_full["ui"]["tile_size"], 512);
    assert_eq!(after_full["ui"]["appearance"], "custom");
    assert_eq!(after_full["ui"]["custom_theme_id"], theme_id);
    assert_eq!(after_full["ui"]["custom_themes"], custom_themes);

    // Explicitly choosing an appearance in 0.8.1 updates appearance while keeping custom_themes.
    apply_preference(&state, "appearance", &serde_json::json!("light")).unwrap();
    let after_explicit: serde_json::Value =
        serde_json::from_str(&fs::read_to_string(&state.paths.settings).unwrap()).unwrap();
    assert_eq!(after_explicit["ui"]["appearance"], "light");
    assert_eq!(after_explicit["ui"]["custom_theme_id"], theme_id);
    assert_eq!(after_explicit["ui"]["custom_themes"], custom_themes);
}

#[test]
fn confirm_trash_output_defaults_true_and_round_trips() {
    let directory = tempfile::tempdir().unwrap();
    let paths = crate::paths::AppPaths::under(directory.path());
    fs::create_dir_all(&paths.next_root).unwrap();
    fs::create_dir_all(&paths.model_root).unwrap();
    let state = AppState::from_paths(paths).unwrap();

    // Default is true on a fresh settings file.
    assert!(UiSettings::default().confirm_trash_output);
    assert!(crate::settings::load(&state.paths).0.confirm_trash_output);

    // Persists through apply_preference and rejects non-bool values.
    apply_preference(&state, "confirm_trash_output", &serde_json::json!(false)).unwrap();
    assert!(!crate::settings::load(&state.paths).0.confirm_trash_output);
    assert!(apply_preference(&state, "confirm_trash_output", &serde_json::json!("no")).is_err());

    // A full settings save preserves the host-owned preference.
    let current = UiSettings {
        confirm_trash_output: false,
        ..UiSettings::default()
    };
    let mut incoming = UiSettings::default();
    keep_update_switches(&current, &mut incoming);
    assert!(!incoming.confirm_trash_output);

    // Older settings files without confirm_trash_output deserialize as true.
    let mut saved = serde_json::to_value(UiSettings::default()).unwrap();
    saved
        .as_object_mut()
        .unwrap()
        .remove("confirm_trash_output");
    let loaded = serde_json::from_value::<UiSettings>(saved).unwrap();
    assert!(loaded.confirm_trash_output);
}

#[test]
fn crash_reports_switch_saves_while_a_job_runs_and_full_save_keeps_it() {
    let directory = tempfile::tempdir().unwrap();
    let paths = crate::paths::AppPaths::under(directory.path());
    fs::create_dir_all(&paths.next_root).unwrap();
    fs::create_dir_all(&paths.model_root).unwrap();
    let state = AppState::from_paths(paths).unwrap();
    // New installs start with crash reports on; turning them off must stick.
    assert!(crate::settings::load(&state.paths).0.crash_reports);
    lock(&state.runtime).unwrap().active_job_id = "running".into();
    apply_preference(&state, "crash_reports", &serde_json::json!(false)).unwrap();
    let saved = crate::settings::load(&state.paths).0;
    assert!(!saved.crash_reports);
    let mut stale = UiSettings::default();
    keep_update_switches(&saved, &mut stale);
    assert!(!stale.crash_reports);
}

#[test]
fn setup_choices_save_while_a_job_runs_and_roll_back_on_error() {
    let directory = tempfile::tempdir().unwrap();
    let paths = crate::paths::AppPaths::under(directory.path());
    fs::create_dir_all(&paths.next_root).unwrap();
    fs::create_dir_all(&paths.model_root).unwrap();
    let state = AppState::from_paths(paths).unwrap();
    assert!(!crate::settings::load(&state.paths).0.privacy_choice_made);
    lock(&state.runtime).unwrap().active_job_id = "running".into();

    assert!(apply_privacy_choice(
        &state,
        SetupChoices {
            appearance: "sepia".into(),
            contrast: "system".into(),
            show_in_menu_bar: None,
            completion_sound: false,
            colour_blind_palette: false,
            check_at_launch: true,
            anonymous_count: false,
            crash_reports: false,
        },
    )
    .is_err());
    assert!(!lock(&state.settings).unwrap().privacy_choice_made);

    apply_privacy_choice(
        &state,
        SetupChoices {
            appearance: "light".into(),
            contrast: "system".into(),
            show_in_menu_bar: None,
            completion_sound: false,
            colour_blind_palette: true,
            check_at_launch: false,
            anonymous_count: true,
            crash_reports: true,
        },
    )
    .unwrap();
    let saved = crate::settings::load(&state.paths).0;
    assert!(saved.privacy_choice_made);
    assert_eq!(saved.appearance, "light");
    assert!(saved.colour_blind_palette);
    assert!(!saved.check_updates_at_launch);
    assert!(saved.anonymous_update_count);
    assert!(saved.crash_reports);

    fs::write(&state.paths.settings, b"{ not json").unwrap();
    assert!(apply_privacy_choice(
        &state,
        SetupChoices {
            appearance: "dark".into(),
            contrast: "system".into(),
            show_in_menu_bar: None,
            completion_sound: false,
            colour_blind_palette: false,
            check_at_launch: true,
            anonymous_count: false,
            crash_reports: false,
        },
    )
    .is_err());
    let mem = lock(&state.settings).unwrap();
    assert_eq!(mem.appearance, "light");
    assert!(mem.colour_blind_palette);
    assert!(!mem.check_updates_at_launch);
    assert!(mem.anonymous_update_count);
    assert!(mem.crash_reports);
}

#[test]
fn setup_choices_validate_and_preserve_notification_and_tray_preferences() {
    let dir = tempfile::tempdir().unwrap();
    let paths = crate::paths::AppPaths::under(dir.path());
    fs::create_dir_all(&paths.next_root).unwrap();
    fs::create_dir_all(&paths.model_root).unwrap();
    let state = AppState::from_paths(paths).unwrap();
    let choices = |contrast: &str, tray: Option<bool>, sound: bool| SetupChoices {
        appearance: "light".into(),
        colour_blind_palette: true,
        contrast: contrast.into(),
        check_at_launch: false,
        anonymous_count: false,
        crash_reports: false,
        show_in_menu_bar: tray,
        completion_sound: sound,
    };
    assert!(apply_privacy_choice(&state, choices("loud", Some(false), true)).is_err());
    assert!(!lock(&state.settings).unwrap().privacy_choice_made);
    assert!(!state.paths.settings.exists());
    lock(&state.settings).unwrap().notify_on_finish = false;
    apply_privacy_choice(&state, choices("high", Some(false), true)).unwrap();
    let saved = crate::settings::load(&state.paths).0;
    assert_eq!(saved.appearance, "light");
    assert!(saved.colour_blind_palette);
    assert_eq!(saved.contrast, "high");
    assert!(
        !saved.check_updates_at_launch && !saved.anonymous_update_count && !saved.crash_reports
    );
    assert!(
        !saved.show_in_menu_bar
            && saved.completion_sound
            && saved.notify_on_finish
            && saved.privacy_choice_made
    );
    lock(&state.settings).unwrap().notify_on_finish = false;
    apply_privacy_choice(&state, choices("standard", None, false)).unwrap();
    let saved = crate::settings::load(&state.paths).0;
    assert!(!saved.show_in_menu_bar && !saved.completion_sound && !saved.notify_on_finish);
    let before = lock(&state.settings).unwrap().clone();
    fs::write(&state.paths.settings, b"{ not json").unwrap();
    assert!(apply_privacy_choice(&state, choices("system", Some(true), true)).is_err());
    let after = lock(&state.settings).unwrap().clone();
    assert_eq!(
        serde_json::to_value(before).unwrap(),
        serde_json::to_value(after).unwrap()
    );
}

#[test]
fn revisiting_video_comparisons_keeps_only_explicit_files_authorized() {
    let app = tauri::test::mock_app();
    let scope = tauri::scope::fs::Scope::new(
        &app,
        &tauri::utils::config::FsScope::AllowedPaths(Vec::new()),
    )
    .unwrap();
    let directory = tempfile::tempdir().unwrap();
    let files: Vec<_> = [
        "first.mov",
        "first-output.mp4",
        "second-output.mp4",
        "private.mp4",
    ]
    .iter()
    .map(|name| {
        let path = directory.path().join(name);
        fs::write(&path, b"test media").unwrap();
        fs::canonicalize(path).unwrap()
    })
    .collect();
    // Open A, start a job using A's output, inspect B, then return to A.
    for (original, enhanced) in [(0, 1), (1, 2), (0, 1), (1, 2)] {
        allow_video_preview_pair(&scope, &files[original], Some(&files[enhanced])).unwrap();
        assert!(scope.is_allowed(&files[original]));
        assert!(scope.is_allowed(&files[enhanced]));
        assert!(!scope.is_allowed(&files[3]));
        assert!(!scope.is_allowed(directory.path()));
    }
    // An unfinished video authorizes only its source.
    allow_video_preview_pair(&scope, &files[3], None).unwrap();
    assert!(scope.is_allowed(&files[3]));
    assert!(!scope.is_allowed(directory.path()));
    assert!(scope.forbidden_patterns().is_empty());
}

fn input(task: &str) -> StartBatchInput {
    StartBatchInput {
        append: false,
        name_by_model: false,
        ui: None,
        media_ids: vec!["media".into()],
        launch_ids: Vec::new(),
        batch_mode: false,
        task: task.into(),
        video_task: "upscale".into(),
        model_id: "model".into(),
        video_model_id: "frame_by_frame".into(),
        fix_stages: Vec::new(),
        custom_model_path: String::new(),
        output_directory: String::new(),
        ask_output_directory: None,
        output_format: "png".into(),
        output_bit_depth: 8,
        photo_bit_depth: None,
        fits_stretch: "auto".into(),
        output_scale: 4,
        target_size: None,
        preserve_metadata: true,
        jpeg_quality: 98,
        device: "cpu".into(),
        automatic_device: false,
        tile_size: 256,
        halo: 32,
        precision: "fp32".into(),
        safe_memory: false,
        deflicker: false,
        deflicker_window: 3,
        video_container: "mp4".into(),
        video_codec: "av1".into(),
        video_bit_depth: 8,
        video_av1_film_grain: false,
        external_ffmpeg_path: String::new(),
        video_hdr_mode: "tone_map".into(),
        video_target_resolution: 0,
        video_low_memory: true,
        video_crf: 18,
        neural_engine: true,
        speed_mode: None,
        enable_live_preview: true,
        allow_unsafe_pickle_model: false,
        video_interpolation: "off".into(),
        video_interpolation_order: "after_upscale".into(),
        video_slow_motion: false,
        video_clean_audio: false,
        video_audio_model: String::new(),
        step_stages: Vec::new(),
        primary_params: None,
        video_range: None,
    }
}

/// An app state with one ready image and `count` installed catalog models
/// matching `pick`, all pointing at a real file.
fn trial_state(
    directory: &Path,
    count: usize,
    pick: impl Fn(&CatalogModel) -> bool,
) -> (AppState, Vec<String>) {
    let state = AppState::from_paths(crate::paths::AppPaths::under(directory)).unwrap();
    let image = directory.join("photo.png");
    fs::write(&image, "source").unwrap();
    state.grants.grant_media_file(&image);
    {
        let db = lock(&state.database).unwrap();
        db.insert_media("media", image.to_str().unwrap(), "photo.png", "image")
            .unwrap();
        db.update_media_probe(
            image.to_str().unwrap(),
            "image",
            100,
            80,
            1,
            0.0,
            0.0,
            "preview",
            "",
            "",
            true,
            "",
        )
        .unwrap();
    }
    let ids: Vec<String> = {
        let mut catalog = lock(&state.catalog).unwrap();
        catalog
            .models
            .iter_mut()
            .filter(|m| pick(m))
            .take(count)
            .map(|m| {
                m.installed = true;
                m.installed_path = Some(image.to_string_lossy().into_owned());
                m.model_id.clone()
            })
            .collect()
    };
    assert_eq!(ids.len(), count, "the bundled catalog has enough models");
    (state, ids)
}

fn upscaler(model: &CatalogModel) -> bool {
    model.native_scale == 4 && !model.purposes.iter().any(|p| p == "face")
}

fn no_jobs(state: &AppState) -> bool {
    lock(&state.database)
        .unwrap()
        .list_jobs()
        .unwrap()
        .is_empty()
}

#[test]
fn model_trials_validate_every_candidate_before_admitting_any() {
    let directory = tempfile::tempdir().unwrap();
    let (state, ids) = trial_state(directory.path(), 2, upscaler);
    state.grants.grant_output_folder(directory.path());
    let mut base = input("upscale");
    base.output_directory = directory.path().to_string_lossy().into_owned();
    for invalid in [
        vec![ids[0].clone()],
        vec![ids[0].clone(), ids[0].clone()],
        vec![ids[0].clone(), "missing".into()],
        vec![ids[0].clone(), "__custom__".into()],
        vec![
            ids[0].clone(),
            ids[1].clone(),
            "a".into(),
            "b".into(),
            "c".into(),
        ],
    ] {
        assert!(admit_model_trials(&state, "media", &invalid, &base).is_err());
        assert!(no_jobs(&state));
    }
    let mut batch = base.clone();
    batch.batch_mode = true;
    let mut video = base.clone();
    video.task = "video".into();
    let mut other_media = base.clone();
    other_media.media_ids = vec!["elsewhere".into()];
    // A fix stage and a scale no candidate can keep.
    let mut fix = base.clone();
    fix.fix_stages = vec![crate::types::FixStageSelection {
        fix: "blur".into(),
        model_id: "missing-fix".into(),
        ..Default::default()
    }];
    let mut scale = base.clone();
    scale.output_scale = 8;
    for refused in [batch, video, other_media, fix, scale] {
        assert!(admit_model_trials(&state, "media", &ids, &refused).is_err());
        assert!(no_jobs(&state));
    }
    // The second checkpoint vanished: the first is not queued alone.
    lock(&state.catalog)
        .unwrap()
        .models
        .iter_mut()
        .find(|m| m.model_id == ids[1])
        .unwrap()
        .installed_path = Some("/missing-checkpoint.pth".into());
    assert!(admit_model_trials(&state, "media", &ids, &base).is_err());
    assert!(no_jobs(&state));
}

#[test]
fn model_trials_queue_ordinary_jobs_in_order_named_by_model() {
    let directory = tempfile::tempdir().unwrap();
    let (state, ids) = trial_state(directory.path(), 3, upscaler);
    state.grants.grant_output_folder(directory.path());
    let mut base = input("upscale");
    base.output_directory = directory.path().to_string_lossy().into_owned();
    base.model_id = ids[0].clone();
    base.halo = 0;
    base.ui = Some(ResultUi {
        quality: "best".into(),
        content: "photo".into(),
        recipe_name: "Mine".into(),
        fixes: vec![],
        launch_folder: false,
        trial: false,
        ..ResultUi::default()
    });
    let jobs = admit_model_trials(&state, "media", &ids, &base).unwrap();
    assert_eq!(jobs.len(), 3);
    let db = lock(&state.database).unwrap();
    assert_eq!(db.next_queued_job().unwrap().unwrap().id, jobs[0]);
    // Snapshot order is newest first; the queue runs the reverse.
    let queued: Vec<String> = db
        .list_jobs()
        .unwrap()
        .into_iter()
        .rev()
        .map(|j| j.id)
        .collect();
    assert_eq!(queued, jobs);
    let requests = db.unfinished_requests().unwrap();
    let catalog = lock(&state.catalog).unwrap();
    for request in &requests {
        let data = &request["data"];
        assert!(data.get("ui").is_none() && data.get("name_by_model").is_none());
        let model_id = data["stages"][0]["model_id"].as_str().unwrap();
        let output = data["output_path"].as_str().unwrap();
        assert!(
            output.contains(&format!("_upscaled_4x_{}", model_slug(model_id))),
            "{output}"
        );
        let model = catalog
            .models
            .iter()
            .find(|m| m.model_id == model_id)
            .unwrap();
        assert!(data["halo"].as_u64().unwrap() >= u64::from(model.recommended_halo));
    }
    drop(catalog);
    drop(db);
    // The image now has work: a second submission is refused whole.
    assert!(admit_model_trials(&state, "media", &ids[..2], &base).is_err());
    assert_eq!(lock(&state.database).unwrap().list_jobs().unwrap().len(), 3);
    // The current model keeps its labels; another model reads Custom.
    let db = lock(&state.database).unwrap();
    for id in &jobs {
        db.finish_job(id, "failed", "", "stopped").unwrap();
    }
    let history = db.list_media_results("media", 50, None).unwrap();
    let ui_of = |job: &str| {
        history
            .results
            .iter()
            .find(|r| r.job_id == job)
            .and_then(|r| r.ui.clone())
            .unwrap()
    };
    assert_eq!(
        (ui_of(&jobs[0]).quality, ui_of(&jobs[0]).recipe_name),
        ("best".to_owned(), "Mine".to_owned())
    );
    assert_eq!(
        (ui_of(&jobs[1]).quality, ui_of(&jobs[1]).recipe_name),
        ("custom".to_owned(), String::new())
    );
    assert_eq!(ui_of(&jobs[1]).content, "photo");
}

#[test]
fn restore_trials_need_models_that_fix_the_selected_problem() {
    let directory = tempfile::tempdir().unwrap();
    let restorer =
        |m: &CatalogModel| m.native_scale == 1 && !m.purposes.iter().any(|p| p == "face");
    let (state, ids) = trial_state(directory.path(), 2, restorer);
    state.grants.grant_output_folder(directory.path());
    let catalog = lock(&state.catalog).unwrap().clone();
    let fixes = |id: &str| model_fixes(catalog.models.iter().find(|m| m.model_id == id).unwrap());
    let mut base = input("denoise");
    base.output_scale = 1;
    base.output_directory = directory.path().to_string_lossy().into_owned();
    // A problem one of the models does not fix refuses the whole trial.
    let missing = ["noise", "blur", "jpeg"]
        .into_iter()
        .find(|fix| !fixes(&ids[0]).iter().any(|f| f == fix))
        .expect("a restorer that does not fix everything");
    base.fix_stages = vec![crate::types::FixStageSelection {
        fix: missing.into(),
        model_id: ids[1].clone(),
        ..Default::default()
    }];
    assert!(admit_model_trials(&state, "media", &ids, &base).is_err());
    assert!(no_jobs(&state));
    // Without an active problem both run, named like Restore outputs.
    base.fix_stages.clear();
    base.ui = Some(ResultUi::default());
    admit_model_trials(&state, "media", &ids, &base).unwrap();
    let requests = lock(&state.database)
        .unwrap()
        .unfinished_requests()
        .unwrap();
    assert!(requests.iter().all(|r| r["data"]["output_path"]
        .as_str()
        .unwrap()
        .contains("_denoised_")));
}

#[test]
fn restore_trials_replace_the_last_fix_model_with_each_candidate() {
    let directory = tempfile::tempdir().unwrap();
    let restorer =
        |m: &CatalogModel| m.native_scale == 1 && !m.purposes.iter().any(|p| p == "face");
    let (state, ids) = trial_state(directory.path(), 2, restorer);
    state.grants.grant_output_folder(directory.path());
    let catalog = lock(&state.catalog).unwrap().clone();
    let fixes = |id: &str| model_fixes(catalog.models.iter().find(|m| m.model_id == id).unwrap());
    let Some(common) = ["noise", "blur", "jpeg"]
        .into_iter()
        .find(|fix| ids.iter().all(|id| fixes(id).iter().any(|f| f == fix)))
    else {
        return;
    };
    let mut base = input("denoise");
    base.output_scale = 1;
    base.model_id = ids[0].clone();
    base.output_directory = directory.path().to_string_lossy().into_owned();
    base.fix_stages = vec![crate::types::FixStageSelection {
        fix: common.into(),
        model_id: ids[0].clone(),
        ..Default::default()
    }];
    admit_model_trials(&state, "media", &ids, &base).unwrap();
    let requests = lock(&state.database)
        .unwrap()
        .unfinished_requests()
        .unwrap();
    assert_eq!(requests.len(), 2);
    for id in &ids {
        assert!(requests.iter().any(|r| {
            let stages = r["data"]["stages"].as_array().unwrap();
            stages.len() == 1 && stages[0]["model_id"] == id.as_str()
        }));
    }
}

#[test]
fn a_run_names_only_a_device_the_computer_reports() {
    let directory = tempfile::tempdir().unwrap();
    let state = AppState::from_paths(AppPaths::under(directory.path())).unwrap();
    lock(&state.capabilities).unwrap().system_ram_total = 8 << 30;
    assert_eq!(resolve_device(&state, "cpu").unwrap(), "cpu");
    let error = resolve_device(&state, "cuda:3").unwrap_err();
    assert!(error.to_string().contains("not available"));
}

#[test]
fn a_saved_device_that_is_gone_runs_on_the_cpu_and_stays_saved() {
    let directory = tempfile::tempdir().unwrap();
    let state = AppState::from_paths(AppPaths::under(directory.path())).unwrap();
    lock(&state.capabilities).unwrap().system_ram_total = 8 << 30;
    lock(&state.settings).unwrap().device_id = "cuda:1".into();
    assert_eq!(resolve_device(&state, "cuda:1").unwrap(), "cpu");
    assert_eq!(lock(&state.settings).unwrap().device_id, "cuda:1");
    assert!(resolve_device(&state, "cuda:2").is_err());
}

#[test]
fn no_device_is_judged_before_the_hardware_has_been_reported() {
    let directory = tempfile::tempdir().unwrap();
    let state = AppState::from_paths(AppPaths::under(directory.path())).unwrap();
    lock(&state.settings).unwrap().device_id = "mps".into();
    let error = resolve_device(&state, "mps").unwrap_err();
    assert!(error.to_string().contains("still detecting"));
}

#[test]
fn try_others_runs_a_gone_saved_device_on_the_cpu() {
    let directory = tempfile::tempdir().unwrap();
    let (state, ids) = trial_state(directory.path(), 2, upscaler);
    lock(&state.capabilities).unwrap().system_ram_total = 8 << 30;
    lock(&state.settings).unwrap().device_id = "cuda:1".into();
    let mut base = input("upscale");
    base.device = "cuda:1".into();
    let candidates = trial_candidates(&state, "media", &ids, &base, false).unwrap();
    assert!(candidates
        .iter()
        .all(|candidate| candidate.input.device == "cpu"));
}

#[test]
fn try_others_needs_two_to_four_models_and_an_engine_that_runs_the_fixes() {
    let directory = tempfile::tempdir().unwrap();
    let (state, ids) = trial_state(directory.path(), 2, upscaler);
    let base = input("upscale");
    let error = trial_candidates(&state, "media", &ids[..1], &base, false)
        .err()
        .unwrap();
    assert!(error.to_string().contains("2 to 4"));
    // Two fixes need an engine that runs several; this one is not known to.
    let mut several = base.clone();
    several.fix_stages = ["blur", "jpeg"]
        .iter()
        .map(|fix| crate::types::FixStageSelection {
            fix: (*fix).into(),
            model_id: ids[0].clone(),
            ..Default::default()
        })
        .collect();
    let error = trial_candidates(&state, "media", &ids, &several, false)
        .err()
        .unwrap();
    assert!(error.to_string().contains("one fix at a time"));
}

#[test]
fn trial_estimates_check_candidates_without_queueing_or_creating_folders() {
    let directory = tempfile::tempdir().unwrap();
    let (state, ids) = trial_state(directory.path(), 2, upscaler);
    let mut base = input("upscale");
    let output = directory.path().join("not-yet");
    state.grants.grant_output_folder(&output);
    base.output_directory = output.to_string_lossy().into_owned();
    let candidates = trial_candidates(&state, "media", &ids, &base, false).unwrap();
    assert_eq!(candidates.len(), 2);
    assert!(!output.exists());
    assert!(no_jobs(&state));
}

#[test]
fn try_others_keeps_only_the_main_stage_parameters_each_candidate_declares() {
    // Creativity saved with Kandinsky ImageSR stays in the settings after a switch to
    // another upscaler; Start drops it for that model, and so must every trial.
    let directory = tempfile::tempdir().unwrap();
    let (state, ids) = trial_state(directory.path(), 2, upscaler);
    state.grants.grant_output_folder(directory.path());
    let mut base = input("upscale");
    base.output_directory = directory.path().to_string_lossy().into_owned();
    base.model_id = ids[0].clone();
    base.primary_params = Some(serde_json::Map::from_iter([(
        CREATIVITY_PARAM.into(),
        json!(6),
    )]));
    let candidates = trial_candidates(&state, "media", &ids, &base, false).unwrap();
    assert!(candidates.iter().all(|c| c.input.primary_params.is_none()));
    admit_model_trials(&state, "media", &ids, &base).unwrap();
    let requests = lock(&state.database)
        .unwrap()
        .unfinished_requests()
        .unwrap();
    assert_eq!(requests.len(), 2);
    for request in &requests {
        for stage in request["data"]["stages"].as_array().unwrap() {
            assert!(stage.get("params").is_none(), "{stage}");
        }
    }
}

#[test]
fn try_others_and_the_estimate_refuse_what_the_engine_cannot_run_as_start_does() {
    let directory = tempfile::tempdir().unwrap();
    let (state, ids) = trial_state(directory.path(), 2, upscaler);
    state.grants.grant_output_folder(directory.path());
    *lock(&state.engine).unwrap() = Some(crate::types::EngineInfo {
        protocol_version: 1,
        minimum_protocol_version: 1,
        engine_id: "test".into(),
        engine_version: "0".into(),
        features: vec!["image".into()],
        model_formats: vec![],
        video_engines: vec![],
    });
    let mut base = input("upscale");
    base.output_directory = directory.path().to_string_lossy().into_owned();
    base.model_id = ids[0].clone();
    base.media_ids = vec!["media".into()];
    base.output_bit_depth = 16;
    base.output_format = "png".into();
    let refused = |error: AppError| {
        let error = error.to_string();
        assert!(error.contains("16-bit"), "{error}");
    };
    refused(start_jobs_checked(&state, base.clone()).unwrap_err());
    refused(
        trial_candidates(&state, "media", &ids, &base, false)
            .err()
            .unwrap(),
    );
    refused(admit_model_trials(&state, "media", &ids, &base).unwrap_err());
    refused(estimate_start_checked(&state, vec!["media".into()], base.clone()).unwrap_err());
    assert!(no_jobs(&state));
}

#[test]
fn try_others_keeps_fix_stage_masks_and_non_raw_dng_tiff_fallback() {
    let directory = tempfile::tempdir().unwrap();
    let (state, ids) = trial_state(directory.path(), 2, upscaler);
    state.grants.grant_output_folder(directory.path());
    // Install one noise-fix model and enable step_areas + 16-bit + dng features.
    let noise_model_id: String = {
        let mut catalog = lock(&state.catalog).unwrap();
        let img_path = directory.path().join("photo.png");
        let model = catalog
            .models
            .iter_mut()
            .find(|m| m.purposes.iter().any(|p| p == "denoise") && m.native_scale == 1)
            .expect("bundled noise model");
        model.installed = true;
        model.installed_path = Some(img_path.to_string_lossy().into_owned());
        model.model_id.clone()
    };
    *lock(&state.engine).unwrap() = Some(crate::types::EngineInfo {
        protocol_version: 1,
        minimum_protocol_version: 1,
        engine_id: "test".into(),
        engine_version: "0".into(),
        features: vec![
            "image".into(),
            "image_pipeline".into(),
            "image_step_areas".into(),
            "image_16bit".into(),
            "image_dng".into(),
        ],
        model_formats: vec![],
        video_engines: vec![],
    });
    // Paint a local area on the `noise` fix stage.
    set_step_strokes_checked(
        &state,
        "media",
        "noise",
        &[crate::repair_mask::RepairStroke {
            mode: crate::repair_mask::StrokeMode::Paint,
            size: 20.0,
            points: vec![20.0, 20.0, 40.0, 20.0],
        }],
    )
    .unwrap();
    let mut base = input("upscale");
    base.output_directory = directory.path().to_string_lossy().into_owned();
    base.model_id = ids[0].clone();
    base.output_format = "dng".into();
    base.output_bit_depth = 16;
    base.fix_stages = vec![crate::types::FixStageSelection {
        fix: "noise".into(),
        model_id: noise_model_id,
        ..Default::default()
    }];

    let candidates = trial_candidates(&state, "media", &ids, &base, true).unwrap();
    assert_eq!(candidates.len(), 2);
    for candidate in &candidates {
        // Non-RAW photo.png must fall back from DNG to 16-bit TIFF, matching input_for_photo.
        assert_eq!(candidate.input.output_format, "tif");
        assert_eq!(candidate.input.output_bit_depth, 16);
        // Painted area on the noise fix stage must be kept on every trial candidate.
        assert!(
            candidate.input.fix_stages[0]
                .mask_path
                .as_deref()
                .is_some_and(|p| p.contains("paint-media-noise-")),
            "{:?}",
            candidate.input.fix_stages
        );
    }
}

#[test]
fn raw_denoise_reaches_only_the_camera_raw_photos_of_a_batch() {
    let directory = tempfile::tempdir().unwrap();
    let (state, ids) = trial_state(directory.path(), 1, upscaler);
    let photo = lock(&state.database)
        .unwrap()
        .get_media("media")
        .unwrap()
        .unwrap();
    let mut base = input("upscale");
    base.model_id = ids[0].clone();
    base.step_stages = vec![
        crate::types::StepStageSelection {
            step: "raw_denoise".into(),
            model_id: Some("rawdenoise_treenet".into()),
            ..Default::default()
        },
        crate::types::StepStageSelection {
            step: "lowlight".into(),
            model_id: Some("cidnet_lowlight".into()),
            ..Default::default()
        },
    ];
    let steps_of = |media: &crate::types::MediaItem| -> Vec<String> {
        input_for_photo(&state, &base, media, false)
            .unwrap()
            .step_stages
            .into_iter()
            .map(|selection| selection.step)
            .collect()
    };
    // A PNG of the batch keeps its other steps and never gets RAW denoise.
    assert_eq!(steps_of(&photo), ["lowlight"]);
    for name in ["photo.NEF", "photo.raf", "photo.dng"] {
        let raw = crate::types::MediaItem {
            path: directory.path().join(name).to_string_lossy().into_owned(),
            name: name.into(),
            ..photo.clone()
        };
        assert_eq!(steps_of(&raw), ["raw_denoise", "lowlight"], "{name}");
    }
}

#[test]
fn a_pair_decodes_each_result_once_and_never_the_original() {
    let directory = tempfile::tempdir().unwrap();
    let db = crate::database::Database::open(&directory.path().join("q.db")).unwrap();
    db.insert_media("photo", "/tmp/photo.png", "photo.png", "image")
        .unwrap();
    db.update_media_probe(
        "/tmp/photo.png",
        "image",
        640,
        480,
        1,
        0.0,
        0.0,
        "thumb",
        "",
        "",
        true,
        "",
    )
    .unwrap();
    let media = db.get_media("photo").unwrap().unwrap();
    let mut runtime = crate::types::RuntimeStatus::default();
    let sent = |requests: Vec<Value>| -> Vec<(String, String, u64)> {
        requests
            .iter()
            .map(|r| {
                let data = &r["data"];
                assert_eq!(data["max_dimension"], worker::RESULT_PREVIEW_MAX_DIMENSION);
                (
                    data["slot"].as_str().unwrap().to_owned(),
                    data["target_id"].as_str().unwrap().to_owned(),
                    data["generation"].as_u64().unwrap(),
                )
            })
            .collect()
    };
    // Result against Original: one decode, the Original keeps its size.
    let first = plan_pair_requests(&mut runtime, &media, ("a", "/a.png"), ("original", ""));
    assert_eq!(sent(first), vec![("showing".into(), "a".into(), 1)]);
    assert_eq!(
        (
            runtime.comparison_pair.against.width,
            runtime.comparison_pair.against.height
        ),
        (640, 480)
    );
    // Still loading: asking again sends it again under a new generation.
    let again = plan_pair_requests(&mut runtime, &media, ("a", "/a.png"), ("original", ""));
    assert_eq!(sent(again), vec![("showing".into(), "a".into(), 2)]);
    runtime.comparison_pair.showing.preview_data_url = "data:a".into();
    // Decoded: the same pair needs nothing.
    assert!(plan_pair_requests(&mut runtime, &media, ("a", "/a.png"), ("original", "")).is_empty());
    // A second result: only it is decoded; the first moves sides intact.
    let pair = plan_pair_requests(&mut runtime, &media, ("b", "/b.png"), ("a", "/a.png"));
    assert_eq!(sent(pair), vec![("showing".into(), "b".into(), 3)]);
    assert_eq!(runtime.comparison_pair.against.preview_data_url, "data:a");
    runtime.comparison_pair.showing.preview_data_url = "data:b".into();
    // Swapping both decoded sides decodes nothing.
    assert!(plan_pair_requests(&mut runtime, &media, ("a", "/a.png"), ("b", "/b.png")).is_empty());
    assert_eq!(runtime.comparison_pair.showing.preview_data_url, "data:a");
    assert_eq!(runtime.comparison_pair.against.preview_data_url, "data:b");
    // Another image never reuses these previews.
    db.insert_media("other", "/tmp/other.png", "other.png", "image")
        .unwrap();
    let other = db.get_media("other").unwrap().unwrap();
    let fresh = plan_pair_requests(&mut runtime, &other, ("a", "/a.png"), ("original", ""));
    assert_eq!(sent(fresh).len(), 1);
    assert!(runtime.comparison_pair.showing.preview_data_url.is_empty());
}

#[test]
fn removing_or_clearing_media_keeps_pair_generation_monotonic() {
    let directory = tempfile::tempdir().unwrap();
    let state = AppState::from_paths(AppPaths::under(directory.path())).unwrap();
    let add_ready_image = |id: &str, path: &str, name: &str| {
        let db = lock(&state.database).unwrap();
        db.insert_media(id, path, name, "image").unwrap();
        db.update_media_probe(
            path, "image", 640, 480, 1, 0.0, 0.0, "thumb", "", "", true, "",
        )
        .unwrap();
        db.get_media(id).unwrap().unwrap()
    };
    let alpha = add_ready_image("alpha", "/tmp/alpha.png", "alpha.png");
    let deep = add_ready_image("deep", "/tmp/deep.tif", "deep.tif");

    {
        let mut runtime = lock(&state.runtime).unwrap();
        let r1 = plan_pair_requests(&mut runtime, &alpha, ("ja", "/ja.png"), ("original", ""));
        assert_eq!(r1[0]["data"]["generation"], 1);
        let r2 = plan_pair_requests(&mut runtime, &deep, ("jd", "/jd.tif"), ("original", ""));
        assert_eq!(r2[0]["data"]["generation"], 2);
        let r3 = plan_pair_requests(&mut runtime, &alpha, ("ja", "/ja.png"), ("original", ""));
        assert_eq!(r3[0]["data"]["generation"], 3);
        runtime.preview_original.media_id = "alpha".into();
        runtime.preview_original.generation = 3;
    }

    remove_media_checked(&state, "alpha").unwrap();
    {
        let mut runtime = lock(&state.runtime).unwrap();
        assert!(runtime.comparison_pair.media_id.is_empty());
        assert_eq!(runtime.preview_original.generation, 3);
        let after_remove =
            plan_pair_requests(&mut runtime, &deep, ("jd", "/jd.tif"), ("original", ""));
        assert_eq!(after_remove[0]["data"]["generation"], 4);
    }

    clear_results_checked(&state).unwrap();
    {
        let mut runtime = lock(&state.runtime).unwrap();
        let after_clear_results = plan_pair_requests(
            &mut runtime,
            &deep,
            ("jd#0", "/step0.png"),
            ("original", ""),
        );
        assert_eq!(after_clear_results[0]["data"]["generation"], 5);
        runtime.last_steps = Some(crate::types::LastSteps {
            media_id: "deep".into(),
            job_id: "jd".into(),
            directory: directory.path().join("steps"),
            steps: Vec::new(),
        });
        crate::step_results::release_locked(&mut runtime, Some("deep"), false);
        assert!(runtime.comparison_pair.media_id.is_empty());
        let after_step_release =
            plan_pair_requests(&mut runtime, &deep, ("jd", "/jd.tif"), ("original", ""));
        assert_eq!(after_step_release[0]["data"]["generation"], 6);
    }

    clear_media_checked(&state).unwrap();
    let next = add_ready_image("next", "/tmp/next.png", "next.png");
    let mut runtime = lock(&state.runtime).unwrap();
    assert_eq!(runtime.preview_original.generation, 3);
    let after_clear_media =
        plan_pair_requests(&mut runtime, &next, ("jn", "/jn.png"), ("original", ""));
    assert_eq!(after_clear_media[0]["data"]["generation"], 7);
}

#[test]
fn trial_names_sanitize_models_and_keep_collision_counters() {
    let directory = tempfile::tempdir().unwrap();
    let mut base = input("upscale");
    base.name_by_model = true;
    base.model_id = "../SwinIR_M///".into();
    let mut reserved = ReservedOutputs::default();
    let first = unique_output_path(directory.path(), "/photo.png", &base, &mut reserved);
    assert_eq!(first.file_name().unwrap(), "photo_upscaled_4x_swinir-m.png");
    let second = unique_output_path(directory.path(), "/photo.png", &base, &mut reserved);
    assert_eq!(
        second.file_name().unwrap(),
        "photo_upscaled_4x_swinir-m_1.png"
    );
    assert_eq!(model_slug("///"), "model");
    assert!(model_slug(&"a".repeat(100)).len() <= 24);
}

#[test]
fn repeated_use_as_input_suffixes_are_deduplicated() {
    let directory = tempfile::tempdir().unwrap();
    let mut upscale_2x = input("upscale");
    upscale_2x.output_scale = 2;
    let mut reserved = ReservedOutputs::default();

    // Long pre-existing chain from repeated Use as input collapses cleanly.
    let collapsed = unique_output_path(
        directory.path(),
        "/out/photo_upscaled_2x_5_upscaled_2x_1.png",
        &upscale_2x,
        &mut reserved,
    );
    assert_eq!(collapsed.file_name().unwrap(), "photo_upscaled_2x.png");

    // Repeated Use as input in the same output folder increments the counter instead of stacking suffixes.
    fs::write(&collapsed, b"first").unwrap();
    let second = unique_output_path(
        directory.path(),
        collapsed.to_str().unwrap(),
        &upscale_2x,
        &mut reserved,
    );
    assert_eq!(second.file_name().unwrap(), "photo_upscaled_2x_1.png");
    fs::write(&second, b"second").unwrap();
    let third = unique_output_path(
        directory.path(),
        second.to_str().unwrap(),
        &upscale_2x,
        &mut reserved,
    );
    assert_eq!(third.file_name().unwrap(), "photo_upscaled_2x_2.png");

    // Repeated Edit chains replace the trailing `_localsr_edit_<8 chars>` tag instead of stacking it.
    let first_edit = edit_output_path(directory.path(), "/in/photo.png", "11111111-aaaa", None);
    assert_eq!(
        first_edit.file_name().unwrap(),
        "photo_localsr_edit_11111111.png"
    );
    let second_edit = edit_output_path(
        directory.path(),
        first_edit.to_str().unwrap(),
        "22222222-bbbb",
        None,
    );
    assert_eq!(
        second_edit.file_name().unwrap(),
        "photo_localsr_edit_22222222.png"
    );

    // Ordinary numbered stems and stems that equal the suffix alone are preserved safely.
    let numbered = unique_output_path(
        directory.path(),
        "/in/photo_2024.png",
        &upscale_2x,
        &mut reserved,
    );
    assert_eq!(numbered.file_name().unwrap(), "photo_2024_upscaled_2x.png");
    let suffix_only = unique_output_path(
        directory.path(),
        "/in/_upscaled_2x.png",
        &upscale_2x,
        &mut reserved,
    );
    assert_eq!(
        suffix_only.file_name().unwrap(),
        "_upscaled_2x_upscaled_2x.png"
    );
}

#[test]
fn pending_output_is_reserved_across_submissions() {
    let directory = tempfile::tempdir().unwrap();
    let db = crate::database::Database::open(&directory.path().join("queue.db")).unwrap();
    db.insert_media("m", "/first/photo.png", "photo.png", "image")
        .unwrap();
    let options = input("upscale");
    let first = unique_output_path(
        directory.path(),
        "/first/photo.png",
        &options,
        &mut ReservedOutputs::default(),
    );
    db.insert_job(
        "j",
        "m",
        &serde_json::json!({"data":{"output_path":first}}).to_string(),
    )
    .unwrap();
    let mut reserved = db.unfinished_output_paths().unwrap().into_iter().collect();
    let second = unique_output_path(
        directory.path(),
        "/second/photo.png",
        &options,
        &mut reserved,
    );
    assert_ne!(first, second, "pending output must be reserved");
}

#[test]
fn output_names_do_not_overwrite_existing_or_batched_files() {
    let directory = tempfile::tempdir().unwrap();
    let options = input("upscale");
    fs::write(directory.path().join("photo_upscaled_4x.png"), b"old").unwrap();
    let mut reserved = ReservedOutputs::default();
    let first = unique_output_path(
        directory.path(),
        "/media/photo.png",
        &options,
        &mut reserved,
    );
    let second = unique_output_path(
        directory.path(),
        "/other/photo.jpg",
        &options,
        &mut reserved,
    );
    assert_eq!(first.file_name().unwrap(), "photo_upscaled_4x_1.png");
    assert_eq!(second.file_name().unwrap(), "photo_upscaled_4x_2.png");
    let mut video = input("video");
    video.video_model_id = "seedvr2_3b".into();
    video.video_target_resolution = 256;
    let smaller = unique_output_path(directory.path(), "/media/clip.mov", &video, &mut reserved);
    assert_eq!(smaller.file_name().unwrap(), "clip_video_256px.mp4");
    video.video_model_id = "frame_by_frame".into();
    let tiled = unique_output_path(directory.path(), "/media/clip.mov", &video, &mut reserved);
    assert_eq!(tiled.file_name().unwrap(), "clip_video_4x.mp4");
}

#[test]
fn unrecorded_existing_and_missing_outputs_have_the_same_error() {
    let directory = tempfile::tempdir().unwrap();
    let state =
        AppState::from_paths(crate::paths::AppPaths::under(&directory.path().join("app"))).unwrap();
    let recorded = directory.path().join("recorded.png");
    let existing = directory.path().join("existing.png");
    fs::write(&recorded, b"result").unwrap();
    fs::write(&existing, b"private").unwrap();
    lock(&state.runtime).unwrap().last_output_path = recorded.to_string_lossy().into_owned();
    let missing = directory.path().join("missing.png");
    let error = authorized_result(&state, &existing.to_string_lossy())
        .unwrap_err()
        .to_string();
    assert!(error.contains("output path was not authorized"));
    assert_eq!(
        error,
        authorized_result(&state, &missing.to_string_lossy())
            .unwrap_err()
            .to_string()
    );
}

#[cfg(unix)]
#[test]
fn a_recorded_output_that_became_a_link_is_not_authorized() {
    let directory = tempfile::tempdir().unwrap();
    let directory_root = std::fs::canonicalize(directory.path()).unwrap();
    let state = AppState::from_paths(crate::paths::AppPaths::under(
        &directory_root.as_path().join("app"),
    ))
    .unwrap();
    let output = directory_root.as_path().join("result.png");
    let private = directory_root.as_path().join("private.png");
    fs::write(&output, b"result").unwrap();
    fs::write(&private, b"private").unwrap();
    {
        let database = lock(&state.database).unwrap();
        database
            .insert_media("m", "/in/photo.png", "photo.png", "image")
            .unwrap();
        database.insert_job("j", "m", "{}").unwrap();
        database
            .finish_job("j", "completed", &output.to_string_lossy(), "")
            .unwrap();
    }
    let requested = output.to_string_lossy().into_owned();
    assert_eq!(
        authorized_result(&state, &requested).unwrap(),
        fs::canonicalize(&output).unwrap()
    );
    fs::remove_file(&output).unwrap();
    std::os::unix::fs::symlink(&private, &output).unwrap();
    assert!(authorized_result(&state, &requested).is_err());
}

#[cfg(unix)]
#[test]
fn playback_and_comparison_refuse_a_result_that_became_a_link() {
    let directory = tempfile::tempdir().unwrap();
    let directory_root = std::fs::canonicalize(directory.path()).unwrap();
    let state = AppState::from_paths(crate::paths::AppPaths::under(
        &directory_root.as_path().join("app"),
    ))
    .unwrap();
    let output = directory_root.as_path().join("result.png");
    let private = directory_root.as_path().join("private.png");
    fs::write(&output, b"result").unwrap();
    fs::write(&private, b"private").unwrap();
    {
        let database = lock(&state.database).unwrap();
        database
            .insert_media("m", "/in/photo.png", "photo.png", "image")
            .unwrap();
        database.insert_job("j", "m", "{}").unwrap();
        database
            .finish_job("j", "completed", &output.to_string_lossy(), "")
            .unwrap();
    }
    assert_eq!(
        canonical_result_video(output.clone()).unwrap(),
        fs::canonicalize(&output).unwrap()
    );
    fs::remove_file(&output).unwrap();
    std::os::unix::fs::symlink(&private, &output).unwrap();
    // A link is never followed to the file it names, whatever it names.
    let error = canonical_result_video(output.clone()).unwrap_err();
    assert!(error.to_string().contains("not authorized"), "{error}");
    let error = request_latest_comparison(&state, "m".into()).unwrap_err();
    assert!(error.to_string().contains("not authorized"), "{error}");
    assert!(lock(&state.runtime)
        .unwrap()
        .comparison_output_path
        .is_empty());
}

#[test]
fn open_launches_only_the_types_the_app_writes() {
    for name in [
        "result.png",
        "result.JPG",
        "result.tif",
        "result.webp",
        "result.heic",
        "clip.mp4",
        "clip.MKV",
        "clip.mov",
    ] {
        assert!(is_openable_output(Path::new(name)), "{name}");
    }
    for name in [
        "result.exe",
        "result.bat",
        "result.cmd",
        "result.lnk",
        "result.ps1",
        "result.msi",
        "result.scr",
        "result.com",
        "result.js",
        "result.app",
        "result.png.exe",
        "result.exe.",
        "result.exe ",
        "result",
        ".png",
    ] {
        assert!(!is_openable_output(Path::new(name)), "{name}");
    }
}

#[cfg(unix)]
#[test]
fn importing_a_folder_follows_in_folder_links_and_blocks_escapes_and_linked_dirs() {
    use std::os::unix::fs::symlink;
    let directory = tempfile::tempdir().unwrap();
    let state = AppState::from_paths(AppPaths::under(&directory.path().join("app"))).unwrap();
    let chosen = directory.path().join("chosen");
    let elsewhere = directory.path().join("elsewhere");
    fs::create_dir_all(chosen.join("real-folder")).unwrap();
    fs::create_dir_all(&elsewhere).unwrap();
    fs::write(chosen.join("own.png"), b"own").unwrap();
    fs::write(chosen.join("real-folder").join("inner.png"), b"inner").unwrap();
    fs::write(elsewhere.join("linked.jpg"), b"linked").unwrap();
    fs::write(elsewhere.join("nested.jpg"), b"nested").unwrap();
    fs::write(elsewhere.join("notes.txt"), b"text").unwrap();
    // A link inside the granted folder to a sibling inside the same folder stays within the grant.
    symlink(
        chosen.join("real-folder").join("inner.png"),
        chosen.join("in-folder.png"),
    )
    .unwrap();
    // A link pointing outside the granted folder must not escape the folder grant.
    symlink(elsewhere.join("linked.jpg"), chosen.join("escape.jpg")).unwrap();
    // A link to a folder is not followed, a link that loops cannot hang the scan,
    // and neither can a link named like media that points at something else.
    symlink(&elsewhere, chosen.join("folder-link")).unwrap();
    symlink(&chosen, chosen.join("loop")).unwrap();
    symlink(elsewhere.join("notes.txt"), chosen.join("disguised.png")).unwrap();
    symlink(
        directory.path().join("missing.png"),
        chosen.join("dangling.png"),
    )
    .unwrap();

    state.grants.grant_media_folder(&chosen);
    let found =
        normalize_media_paths_checked(vec![chosen.to_string_lossy().into_owned()], &state.grants)
            .unwrap();
    let names: Vec<String> = found
        .iter()
        .map(|(path, _)| path.file_name().unwrap().to_string_lossy().into_owned())
        .collect();
    assert_eq!(names, ["inner.png", "own.png"]);
    let listed = scan_media_folder_checked(&state, &chosen.to_string_lossy()).unwrap();
    assert_eq!(listed.len(), 2);
    assert!(listed.iter().all(|path| !path.contains("escape")
        && !path.contains("nested")
        && !path.contains("notes")));
}

#[test]
fn names_that_differ_only_by_case_are_one_name() {
    let directory = tempfile::tempdir().unwrap();
    let options = input("upscale");
    let mut reserved = ReservedOutputs::default();
    let first = unique_output_path(directory.path(), "/day1/A.jpg", &options, &mut reserved);
    let second = unique_output_path(directory.path(), "/day2/a.jpg", &options, &mut reserved);
    let third = unique_output_path(directory.path(), "/day3/Ä.jpg", &options, &mut reserved);
    let fourth = unique_output_path(directory.path(), "/day4/ä.jpg", &options, &mut reserved);
    let names: Vec<String> = [&first, &second, &third, &fourth]
        .iter()
        .map(|path| path.to_string_lossy().to_uppercase().to_lowercase())
        .collect();
    let distinct: HashSet<&String> = names.iter().collect();
    assert_eq!(distinct.len(), 4, "{names:?}");
}

#[test]
fn benchmark_export_is_unique_atomic_and_never_clobbers() {
    let directory = tempfile::tempdir().unwrap();
    let destination = directory.path().join("result.json");
    let unrelated = directory.path().join("result.json.tmp");
    fs::write(&unrelated, b"user-owned").unwrap();

    write_benchmark_export(&destination, br#"{"score":42}"#).unwrap();
    assert_eq!(fs::read(&destination).unwrap(), br#"{"score":42}"#);
    assert_eq!(fs::read(&unrelated).unwrap(), b"user-owned");
    assert!(directory.path().read_dir().unwrap().all(|entry| !entry
        .unwrap()
        .file_name()
        .to_string_lossy()
        .contains("localsr-benchmark")));

    let error = write_benchmark_export(&destination, b"replacement").unwrap_err();
    assert!(error.to_string().contains("already exists"));
    assert_eq!(fs::read(&destination).unwrap(), br#"{"score":42}"#);
}

#[test]
fn extension_matching_is_case_insensitive_and_bounded() {
    assert_eq!(media_kind(Path::new("A.DNG")), Some("image"));
    assert_eq!(media_kind(Path::new("pixel.BMP")), Some("image"));
    assert_eq!(media_kind(Path::new("DSCF0001.RAF")), Some("image"));
    assert_eq!(media_kind(Path::new("IMG_0001.CR3")), Some("image"));
    assert_eq!(media_kind(Path::new("photo.avif")), Some("image"));
    let heic = media_kind(Path::new("IMG_0001.HEIC"));
    assert_eq!(heic, cfg!(target_os = "macos").then_some("image"));
    assert_eq!(media_kind(Path::new("clip.MKV")), Some("video"));
    assert_eq!(media_kind(Path::new("notes.txt")), None);
}

#[test]
fn launch_directories_expand_supported_files_without_recursing() {
    let directory = tempfile::tempdir().unwrap();
    let state = AppState::from_paths(AppPaths::under(&directory.path().join("app"))).unwrap();
    let incoming = directory.path().join("incoming");
    fs::create_dir_all(&incoming).unwrap();
    fs::write(incoming.join("B.MP4"), b"video").unwrap();
    fs::write(incoming.join("a.png"), b"image").unwrap();
    fs::write(incoming.join("notes.txt"), b"ignored").unwrap();
    fs::create_dir(incoming.join("nested")).unwrap();
    fs::write(incoming.join("nested/hidden.png"), b"ignored").unwrap();

    state.grants.grant_media_folder(&incoming);
    let normalized =
        normalize_media_paths_checked(vec![incoming.to_string_lossy().into()], &state.grants)
            .expect("directory should expand");

    assert_eq!(normalized.len(), 2);
    assert_eq!(normalized[0].0.file_name().unwrap(), "a.png");
    assert_eq!(normalized[0].1, "image");
    assert_eq!(normalized[1].0.file_name().unwrap(), "B.MP4");
    assert_eq!(normalized[1].1, "video");
}

#[test]
fn launch_path_expansion_deduplicates_and_rejects_explicit_unknown_files() {
    let directory = tempfile::tempdir().unwrap();
    let state = AppState::from_paths(AppPaths::under(&directory.path().join("app"))).unwrap();
    let image = directory.path().join("photo.png");
    let text = directory.path().join("notes.txt");
    fs::write(&image, b"image").unwrap();
    fs::write(&text, b"text").unwrap();
    state.grants.grant_media_file(&image);
    state.grants.grant_media_file(&text);

    let duplicated = normalize_media_paths_checked(
        vec![
            image.to_string_lossy().into(),
            image.to_string_lossy().into(),
        ],
        &state.grants,
    )
    .unwrap();
    assert_eq!(duplicated.len(), 1);
    assert!(
        normalize_media_paths_checked(vec![text.to_string_lossy().into()], &state.grants).is_err()
    );
}

#[test]
fn unsupported_media_errors_name_files_explain_linux_heic_and_summarize_extras() {
    let directory = tempfile::tempdir().unwrap();
    let state = AppState::from_paths(AppPaths::under(&directory.path().join("app"))).unwrap();
    let ok_jpg = directory.path().join("good.jpg");
    let heic = directory.path().join("photo.heic");
    let heic_a = directory.path().join("a.heic");
    let heic_b = directory.path().join("b.heic");
    let heic_c = directory.path().join("c.heic");
    let heic_d = directory.path().join("d.heic");
    let heic_e = directory.path().join("e.heic");
    let jxl = directory.path().join("scan.jxl");
    let notes = directory.path().join("notes.txt");
    let report = directory.path().join("report.pdf");
    for file in [
        &ok_jpg, &heic, &heic_a, &heic_b, &heic_c, &heic_d, &heic_e, &jxl, &notes, &report,
    ] {
        fs::write(file, b"bytes").unwrap();
        state.grants.grant_media_file(file);
    }

    let linux_single = normalize_media_paths_for_os(
        vec![heic.to_string_lossy().into_owned()],
        &state.grants,
        "linux",
    )
    .unwrap_err();
    assert_eq!(
        linux_single.to_string(),
        "photo.heic is a HEIC photo, which LocalSR cannot read on Linux."
    );

    let windows_single = normalize_media_paths_for_os(
        vec![heic.to_string_lossy().into_owned()],
        &state.grants,
        "windows",
    )
    .unwrap_err();
    assert_eq!(
        windows_single.to_string(),
        "photo.heic is a HEIC photo, which LocalSR cannot read on Windows."
    );

    let linux_jxl = normalize_media_paths_for_os(
        vec![jxl.to_string_lossy().into_owned()],
        &state.grants,
        "linux",
    )
    .unwrap_err();
    assert_eq!(
        linux_jxl.to_string(),
        "scan.jxl is a JPEG XL photo, which LocalSR cannot read on Linux."
    );

    let mac_allowed = normalize_media_paths_for_os(
        vec![
            heic.to_string_lossy().into_owned(),
            jxl.to_string_lossy().into_owned(),
        ],
        &state.grants,
        "macos",
    )
    .unwrap();
    assert_eq!(mac_allowed.len(), 2);

    let mixed_one_unsupported = normalize_media_paths_for_os(
        vec![
            ok_jpg.to_string_lossy().into_owned(),
            heic.to_string_lossy().into_owned(),
        ],
        &state.grants,
        "linux",
    )
    .unwrap_err();
    assert_eq!(
        mixed_one_unsupported.to_string(),
        "photo.heic is a HEIC photo, which LocalSR cannot read on Linux."
    );

    let mixed_many_heic = normalize_media_paths_for_os(
        vec![
            ok_jpg.to_string_lossy().into_owned(),
            heic_a.to_string_lossy().into_owned(),
            heic_b.to_string_lossy().into_owned(),
            heic_c.to_string_lossy().into_owned(),
            heic_d.to_string_lossy().into_owned(),
            heic_e.to_string_lossy().into_owned(),
        ],
        &state.grants,
        "linux",
    )
    .unwrap_err();
    assert_eq!(
        mixed_many_heic.to_string(),
        "a.heic, b.heic, c.heic, and 2 more are HEIC photos, which LocalSR cannot read on Linux."
    );

    let plain_unknown = normalize_media_paths_for_os(
        vec![notes.to_string_lossy().into_owned()],
        &state.grants,
        "macos",
    )
    .unwrap_err();
    assert_eq!(
        plain_unknown.to_string(),
        "notes.txt is not a photo or video format LocalSR can read."
    );

    let mixed_unknown = normalize_media_paths_for_os(
        vec![
            ok_jpg.to_string_lossy().into_owned(),
            notes.to_string_lossy().into_owned(),
            report.to_string_lossy().into_owned(),
        ],
        &state.grants,
        "macos",
    )
    .unwrap_err();
    assert_eq!(
        mixed_unknown.to_string(),
        "notes.txt and report.pdf are not photo or video formats LocalSR can read."
    );

    // A2-18: EXR, PSD and ICO are read on no system; only the HEIC depends on it.
    let exr = directory.path().join("exr_half.exr");
    let heic_one = directory.path().join("heic_8bit.heic");
    for file in [&exr, &heic_one] {
        fs::write(file, b"x").unwrap();
        state.grants.grant_media_file(file);
    }
    let mixed_heic = normalize_media_paths_for_os(
        vec![
            exr.to_string_lossy().into_owned(),
            heic_one.to_string_lossy().into_owned(),
        ],
        &state.grants,
        "linux",
    )
    .unwrap_err();
    assert_eq!(
        mixed_heic.to_string(),
        "exr_half.exr and heic_8bit.heic are not photo or video formats LocalSR can read. It cannot read HEIC photos on Linux."
    );
}

#[test]
fn a_drop_with_unreadable_files_adds_the_readable_ones_and_names_every_skipped_file() {
    // R1-02: one unreadable file in a drop used to reject the whole batch.
    let directory = tempfile::tempdir().unwrap();
    let state = AppState::from_paths(AppPaths::under(&directory.path().join("app"))).unwrap();
    let good = directory.path().join("good.jpg");
    let other = directory.path().join("other.png");
    let heic = directory.path().join("heic_8bit.heic");
    let names = [
        "notes.txt",
        "report.pdf",
        "layers.xyz",
        "letter.docx",
        "archive.zip",
    ];
    let bad: Vec<PathBuf> = names
        .iter()
        .map(|name| directory.path().join(name))
        .collect();
    for file in [&good, &other, &heic].into_iter().chain(bad.iter()) {
        fs::write(file, b"bytes").unwrap();
        state.grants.grant_media_file(file);
    }
    let text = |path: &PathBuf| path.to_string_lossy().into_owned();

    let selection = normalize_media_selection_for_os(
        vec![text(&good), text(&heic), text(&other)],
        &state.grants,
        "linux",
    )
    .unwrap();
    assert_eq!(selection.media.len(), 2);
    assert_eq!(selection.skipped, vec![PathBuf::from("heic_8bit.heic")]);

    let mut requested = vec![text(&good)];
    requested.extend(bad.iter().map(text));
    let (reply, to_probe) = add_media_reply_checked(&state, requested, false).unwrap();
    assert_eq!(reply.ids.len(), 1);
    assert_eq!(to_probe.len(), 1);
    assert_eq!(reply.skipped, names.map(String::from).to_vec());
    assert_eq!(
        reply.skipped_message,
        "notes.txt, report.pdf, layers.xyz, and 2 more are not photo or video formats LocalSR can read."
    );
    assert_eq!(
        reply.skipped_detail,
        "notes.txt, report.pdf, layers.xyz, letter.docx, and archive.zip are not photo or video formats LocalSR can read."
    );
    assert_eq!(
        lock(&state.database).unwrap().list_media().unwrap().len(),
        1
    );

    // Nothing readable: still refused, with the short sentence on screen and every name in
    // the details.
    let refused =
        add_media_reply_checked(&state, bad.iter().map(text).collect(), false).unwrap_err();
    let payload = serde_json::to_value(&refused).unwrap();
    assert_eq!(
        payload["message"],
        "notes.txt, report.pdf, layers.xyz, and 2 more are not photo or video formats LocalSR can read."
    );
    assert_eq!(payload["detail"], reply.skipped_detail.as_str());
}

#[test]
fn image_jobs_request_a_bounded_nonblocking_progressive_preview() {
    let media = crate::types::MediaItem {
        id: "media".into(),
        path: "/input/photo.png".into(),
        name: "photo.png".into(),
        kind: "image".into(),
        width: 100,
        height: 80,
        frame_count: 1,
        fps: 0.0,
        image_sequence: false,
        beside_folder: None,
        sequence_fps: None,
        duration_seconds: 0.0,
        preview_data_url: String::new(),
        thumbnail_data_url: String::new(),
        probe_status: "ready".into(),
        hdr_format: String::new(),
        audio_warning: String::new(),
        has_audio: true,
        field_order: String::new(),
        repair_marks: 0,
        repair_rev: 0,
        remove_marks: 0,
        remove_rev: 0,
        step_areas: Default::default(),
        own_settings: None,
        scan: None,
        skip_reason: None,
        source_format: None,
        bits: None,
        raw_cfa: None,
        fits: None,
        remove_generative: None,
        proxy: None,
        probe_error_code: None,
        repair_found: 0,
        error: String::new(),
        selected: true,
    };
    let selection = ModelSelection::Image {
        approved_checkpoint_sha256: None,
        model_id: "model".into(),
        path: "/models/upscaler.safetensors".into(),
        preprocess: Vec::new(),
        step_models: Vec::new(),
        native_scale: 4,
        skip_upscale: false,
        interpolation: None,
        audio_denoise: None,
    };

    let message = build_job_message(
        "job",
        &media,
        Path::new("/output/photo.png"),
        Path::new("/app-owned/work"),
        &input("upscale"),
        &selection,
    )
    .unwrap();

    assert_eq!(message["data"]["preview_enabled"], true);
    assert_eq!(message["data"]["preview_max_fps"], 2.0);
    assert_eq!(message["data"]["preview_max_dimension"], 1280);
    assert_eq!(message["data"]["face_fidelity"], 0.7);
    assert_eq!(message["data"]["scratch_directory"], "/app-owned/work");
    assert_eq!(message["data"]["stages"].as_array().unwrap().len(), 1);
    assert_eq!(message["data"]["stages"][0]["kind"], "upscale");
    assert_eq!(message["data"]["neural_engine"], true);

    // Probed average FPS is metadata, not a request to retime a VFR clip.
    let mut video = media.clone();
    video.kind = "video".into();
    video.fps = 29.97;
    let video_message = build_job_message(
        "video-job",
        &video,
        Path::new("/output/clip.mp4"),
        Path::new("/app-owned/work"),
        &input("video"),
        &selection,
    )
    .unwrap();
    assert_eq!(video_message["type"], "video_job_request");
    assert!(video_message["data"]["fps"].is_null());
    assert_eq!(video_message["data"]["preview_max_dimension"], 1280);
    assert_eq!(video_message["data"]["neural_engine"], true);
    let mut without_neural_engine = input("video");
    without_neural_engine.neural_engine = false;
    let gpu_message = build_job_message(
        "gpu-job",
        &video,
        Path::new("/output/gpu.mp4"),
        Path::new("/app-owned/work"),
        &without_neural_engine,
        &selection,
    )
    .unwrap();
    assert_eq!(gpu_message["data"]["neural_engine"], false);
    assert_eq!(video_message["data"]["hdr_mode"], "tone_map");
    let mut hdr_input = input("video");
    hdr_input.video_hdr_mode = "preserve".into();
    let hdr_message = build_job_message(
        "hdr-job",
        &video,
        Path::new("/output/hdr.mp4"),
        Path::new("/app-owned/work"),
        &hdr_input,
        &selection,
    )
    .unwrap();
    assert_eq!(hdr_message["data"]["hdr_mode"], "preserve");

    let temporal = ModelSelection::Temporal {
        model_id: "seedvr2_3b".into(),
        engine_kind: "seedvr2".into(),
        bundle_dir: "/models/seedvr2".into(),
        temporal_window: 9,
        temporal_overlap: 2,
        audio_denoise: None,
    };
    let temporal_message = build_job_message(
        "temporal-job",
        &video,
        Path::new("/output/clip.mp4"),
        Path::new("/app-owned/work"),
        &input("video"),
        &temporal,
    )
    .unwrap();
    assert!(temporal_message["data"]["fps"].is_null());
    assert_eq!(temporal_message["data"]["video_low_memory"], true);
    assert_eq!(temporal_message["data"]["hdr_mode"], "tone_map");
    let mut smaller = input("video");
    smaller.video_target_resolution = 512;
    smaller.video_low_memory = false;
    let smaller_message = build_job_message(
        "small-job",
        &video,
        Path::new("/output/small.mp4"),
        Path::new("/app-owned/work"),
        &smaller,
        &temporal,
    )
    .unwrap();
    assert_eq!(smaller_message["data"]["target_resolution"], 512);
    assert_eq!(smaller_message["data"]["video_low_memory"], false);
    let mut old_settings = serde_json::to_value(UiSettings::default()).unwrap();
    old_settings
        .as_object_mut()
        .unwrap()
        .remove("neural_engine");
    assert!(
        serde_json::from_value::<UiSettings>(old_settings)
            .unwrap()
            .neural_engine
    );
    let mut old_memory_settings = serde_json::to_value(UiSettings::default()).unwrap();
    old_memory_settings
        .as_object_mut()
        .unwrap()
        .remove("video_low_memory");
    assert!(
        serde_json::from_value::<UiSettings>(old_memory_settings)
            .unwrap()
            .video_low_memory
    );
    let mut old_settings = serde_json::to_value(UiSettings::default()).unwrap();
    old_settings
        .as_object_mut()
        .unwrap()
        .remove("video_target_resolution");
    assert_eq!(
        serde_json::from_value::<UiSettings>(old_settings)
            .unwrap()
            .video_target_resolution,
        0
    );
}

#[test]
fn image_recipe_serializes_restore_and_upscale_in_order_and_sends_no_face_stage() {
    let media = crate::types::MediaItem {
        id: "media".into(),
        path: "/input/photo.png".into(),
        name: "photo.png".into(),
        kind: "image".into(),
        width: 100,
        height: 80,
        frame_count: 1,
        fps: 0.0,
        image_sequence: false,
        beside_folder: None,
        sequence_fps: None,
        duration_seconds: 0.0,
        preview_data_url: String::new(),
        thumbnail_data_url: String::new(),
        probe_status: "ready".into(),
        hdr_format: String::new(),
        audio_warning: String::new(),
        has_audio: true,
        field_order: String::new(),
        repair_marks: 0,
        repair_rev: 0,
        remove_marks: 0,
        remove_rev: 0,
        step_areas: Default::default(),
        own_settings: None,
        scan: None,
        skip_reason: None,
        source_format: None,
        bits: None,
        raw_cfa: None,
        fits: None,
        remove_generative: None,
        proxy: None,
        probe_error_code: None,
        repair_found: 0,
        error: String::new(),
        selected: true,
    };
    let selection = ModelSelection::Image {
        approved_checkpoint_sha256: None,
        model_id: "upscale".into(),
        path: "/models/upscale.pth".into(),
        preprocess: vec![ResolvedImageStage {
            kind: "deblock",
            fix: "jpeg".into(),
            model_id: "fbcnn_color".into(),
            path: "/models/fbcnn.pth".into(),
            params: None,
            mask_path: None,
        }],
        step_models: Vec::new(),
        native_scale: 4,
        skip_upscale: false,
        interpolation: None,
        audio_denoise: None,
    };
    let options = input("upscale");
    let message = build_job_message(
        "job",
        &media,
        Path::new("/output/photo.png"),
        Path::new("/app-owned/work"),
        &options,
        &selection,
    )
    .unwrap();

    let stages = message["data"]["stages"].as_array().unwrap();
    assert_eq!(
        stages
            .iter()
            .map(|stage| stage["kind"].as_str().unwrap())
            .collect::<Vec<_>>(),
        vec!["deblock", "upscale"]
    );
    // The old fused Faces stage is never sent: the job names no face model.
    assert!(message["data"]["face_model_path"].is_null());
}

#[test]
fn install_hints_follow_the_distribution() {
    let fedora = "NAME=\"Fedora Linux\"\nID=fedora\nID_LIKE=\"rhel centos\"\n";
    assert_eq!(
        install_hint_for("linux", fedora).command,
        "sudo dnf install ffmpeg"
    );
    assert!(install_hint_for("linux", fedora)
        .note
        .contains("RPM Fusion"));
    let mint = "ID=linuxmint\nID_LIKE=\"ubuntu debian\"\n";
    assert_eq!(
        install_hint_for("linux", mint).command,
        "sudo apt install ffmpeg"
    );
    assert_eq!(install_hint_for("linux", mint).system, "Ubuntu");
    assert_eq!(
        install_hint_for("linux", "ID=arch\n").command,
        "sudo pacman -S ffmpeg"
    );
    assert_eq!(
        install_hint_for("linux", "").command,
        "sudo apt install ffmpeg"
    );
    assert_eq!(install_hint_for("macos", "").command, "brew install ffmpeg");
    assert_eq!(
        install_hint_for("windows", "").command,
        "winget install Gyan.FFmpeg"
    );
}

#[test]
fn windows_install_terminal_names_cmd_by_its_system_path_and_runs_in_system32() {
    let system =
        crate::system_dir::system_directory_from(Some(r"C:\Windows\System32".into()), None);
    let command = install_hint_for("windows", "").command;
    let launch = windows_terminal_launch(&system, &command);
    let cmd = PathBuf::from(r"C:\Windows\System32\cmd.exe");
    let cmd_text = cmd.to_string_lossy().into_owned();
    // The outer cmd.exe by full path, never a bare name cmd.exe would look up.
    assert_eq!(launch.program, cmd);
    assert_eq!(launch.current_dir, system);
    // `start "" /D <System32> <System32>\cmd.exe /k <command>`: the inner cmd.exe
    // by full path too, after an empty title so `start` cannot take it as one.
    assert_eq!(
        launch.arguments,
        vec![
            "/c".to_owned(),
            "start".to_owned(),
            String::new(),
            "/D".to_owned(),
            r"C:\Windows\System32".to_owned(),
            cmd_text.clone(),
            "/k".to_owned(),
            command.clone(),
        ]
    );
    assert!(!launch.arguments.iter().any(|argument| argument == "cmd"));
    assert_eq!(
        launch.environment,
        vec![("NoDefaultCurrentDirectoryInExePath", "1")]
    );
}

#[test]
fn video_codec_settings_follow_the_media_policy() {
    let mut video = input("video");
    assert!(validate_start_input(&video, false).is_ok());
    video.video_codec = "ffv1".into();
    assert!(
        validate_start_input(&video, false).is_err(),
        "FFV1 requires MKV"
    );
    video.video_container = "mkv".into();
    assert!(validate_start_input(&video, false).is_ok());
    video.video_codec = "h264".into();
    video.video_container = "mp4".into();
    assert!(
        validate_start_input(&video, false).is_err(),
        "H.264 export needs the system codecs or an FFmpeg"
    );
    assert!(
        validate_start_input(&video, true).is_ok(),
        "the system codecs or a found FFmpeg write H.264"
    );
    video.external_ffmpeg_path = "/opt/homebrew/bin/ffmpeg".into();
    assert!(validate_start_input(&video, false).is_ok());
    video.video_codec = "x264".into();
    assert!(validate_start_input(&video, false).is_err());
}

#[test]
fn heic_mov_and_prores_are_accepted_on_macos_only() {
    let mac = cfg!(target_os = "macos");
    let mut photo = input("upscale");
    photo.output_format = "heic".into();
    assert_eq!(validate_start_input(&photo, false).is_ok(), mac);
    photo.output_format = "webp".into();
    assert!(validate_start_input(&photo, false).is_ok());

    let mut video = input("video");
    video.video_container = "mov".into();
    video.video_codec = "hevc".into();
    assert_eq!(validate_start_input(&video, true).is_ok(), mac);
    video.video_codec = "prores".into();
    assert_eq!(validate_start_input(&video, true).is_ok(), mac);
    // MOV holds HEVC or ProRes; ProRes needs MOV, on every platform.
    for (container, codec) in [("mov", "av1"), ("mov", "h264"), ("mp4", "prores")] {
        video.video_container = container.into();
        video.video_codec = codec.into();
        assert!(
            validate_start_input(&video, true).is_err(),
            "{container} with {codec}"
        );
    }
    let settings = UiSettings {
        output_format: "heic".into(),
        ..UiSettings::default()
    };
    assert_eq!(validate_settings(&settings).is_ok(), mac);
}

#[test]
fn heic_and_mov_options_need_the_engines_announcement() {
    let announced = json!({
        "image_output": ["heic"],
        "system_codecs": {"encode": ["h264", "hevc", "prores", "aac"]},
    });
    let silent = json!({"image_output": [], "system_codecs": null});
    let mut photo = input("upscale");
    photo.output_format = "heic".into();
    assert!(validate_system_outputs(&photo, &announced).is_ok());
    assert!(validate_system_outputs(&photo, &silent).is_err());
    assert!(validate_system_outputs(&photo, &Value::Null).is_err());
    photo.output_format = "png".into();
    assert!(validate_system_outputs(&photo, &silent).is_ok());

    let mut video = input("video");
    video.video_container = "mov".into();
    video.video_codec = "prores".into();
    assert!(validate_system_outputs(&video, &announced).is_ok());
    assert!(validate_system_outputs(&video, &silent).is_err());
    // A leftover HEIC choice does not stop a video job.
    video.output_format = "heic".into();
    video.video_container = "mp4".into();
    video.video_codec = "av1".into();
    assert!(validate_system_outputs(&video, &silent).is_ok());
}

#[test]
fn exports_take_the_extension_of_the_chosen_format() {
    let mut reserved = ReservedOutputs::default();
    let directory = tempfile::tempdir().unwrap();
    let mut photo = input("upscale");
    photo.output_format = "heic".into();
    let path = unique_output_path(directory.path(), "/in/photo.jpg", &photo, &mut reserved);
    assert_eq!(path.extension().and_then(|e| e.to_str()), Some("heic"));
    let mut video = input("video");
    video.video_container = "mov".into();
    let path = unique_output_path(directory.path(), "/in/clip.mp4", &video, &mut reserved);
    assert_eq!(path.extension().and_then(|e| e.to_str()), Some("mov"));
}

#[test]
fn recipe_stage_validation_accepts_legacy_and_rejects_ambiguous_order() {
    let legacy = Recipe {
        id: "legacy".into(),
        name: "Legacy".into(),
        task: "upscale".into(),
        video_task: String::new(),
        model_id: "model".into(),
        output_scale: 4,
        target_size: None,
        tile_size: 256,
        halo: 32,
        precision: "fp32".into(),
        safe_memory: true,
        video_model_id: String::new(),
        custom_model_path: String::new(),
        output_format: "png".into(),
        output_bit_depth: None,
        photo_bit_depth: None,
        preserve_metadata: Some(true),
        jpeg_quality: Some(98),
        deflicker: None,
        deflicker_window: None,
        video_container: String::new(),
        video_codec: String::new(),
        video_hdr_mode: "tone_map".into(),
        video_target_resolution: 0,
        video_low_memory: true,
        video_crf: None,
        stages: Vec::new(),
        step_stages: Vec::new(),
        quality: String::new(),
        content: String::new(),
        fixes: Vec::new(),
        video_interpolation: String::new(),
        video_interpolation_order: String::new(),
        video_slow_motion: false,
        video_clean_audio: false,
        video_audio_model: String::new(),
        edit_prompt: None,
        edit_model_id: None,
        edit_speed: None,
        edit_steps: None,
        edit_max_dimension: None,
        edit_seed: None,
    };
    assert!(validate_recipe_stages(&legacy).is_ok());

    let mut invalid = legacy;
    invalid.stages = vec![
        RecipeStage {
            kind: "upscale".into(),
            model_id: "first".into(),
            fidelity: None,
            fix: None,
            ..Default::default()
        },
        RecipeStage {
            kind: "upscale".into(),
            model_id: "second".into(),
            fidelity: None,
            fix: None,
            ..Default::default()
        },
    ];
    assert!(validate_recipe_stages(&invalid).is_err());
}

#[test]
fn verified_catalog_import_is_atomic_and_idempotent() {
    let directory = tempfile::tempdir().unwrap();
    let source = directory.path().join("downloaded.pth");
    let destination = directory.path().join("models").join("model.pth");
    fs::create_dir(destination.parent().unwrap()).unwrap();
    fs::write(&source, b"trusted checkpoint").unwrap();
    let source = fs::canonicalize(source).unwrap();
    let digest = catalog::sha256_file(&source).unwrap();

    import_verified_catalog_file(&source, &destination, 18, &digest).unwrap();
    assert_eq!(fs::read(&destination).unwrap(), b"trusted checkpoint");
    assert!(directory
        .path()
        .join("models")
        .read_dir()
        .unwrap()
        .all(|entry| !entry
            .unwrap()
            .file_name()
            .to_string_lossy()
            .ends_with(".tmp")));

    import_verified_catalog_file(&source, &destination, 18, &digest).unwrap();
    assert_eq!(fs::read(&destination).unwrap(), b"trusted checkpoint");
}

#[test]
fn verified_catalog_import_rejects_conflict_and_bad_digest() {
    let directory = tempfile::tempdir().unwrap();
    let source = directory.path().join("downloaded.pth");
    let destination = directory.path().join("models").join("model.pth");
    fs::create_dir(destination.parent().unwrap()).unwrap();
    fs::write(&source, b"trusted checkpoint").unwrap();
    let source = fs::canonicalize(source).unwrap();

    assert!(import_verified_catalog_file(&source, &destination, 18, &"0".repeat(64)).is_err());
    assert!(!destination.exists());

    fs::write(&destination, b"conflicting bytes").unwrap();
    let digest = catalog::sha256_file(&source).unwrap();
    assert!(import_verified_catalog_file(&source, &destination, 18, &digest).is_err());
    assert_eq!(fs::read(&destination).unwrap(), b"conflicting bytes");
}

fn video_media() -> crate::types::MediaItem {
    crate::types::MediaItem {
        id: "media".into(),
        path: "/input/clip.mp4".into(),
        name: "clip.mp4".into(),
        kind: "video".into(),
        width: 640,
        height: 360,
        frame_count: 48,
        fps: 23.976,
        image_sequence: false,
        beside_folder: None,
        sequence_fps: None,
        duration_seconds: 2.0,
        preview_data_url: String::new(),
        thumbnail_data_url: String::new(),
        probe_status: "ready".into(),
        hdr_format: String::new(),
        audio_warning: String::new(),
        has_audio: true,
        field_order: String::new(),
        repair_marks: 0,
        repair_rev: 0,
        remove_marks: 0,
        remove_rev: 0,
        step_areas: Default::default(),
        own_settings: None,
        scan: None,
        skip_reason: None,
        source_format: None,
        bits: None,
        raw_cfa: None,
        fits: None,
        remove_generative: None,
        proxy: None,
        probe_error_code: None,
        repair_found: 0,
        error: String::new(),
        selected: true,
    }
}

#[test]
fn double_rate_reaches_the_worker_as_a_deinterlace_stage_with_no_upscale() {
    let mut options = input("video");
    options.video_task = "denoise".into();
    options.model_id = String::new();
    options.output_scale = 1;
    options.step_stages = vec![crate::types::StepStageSelection {
        step: "deinterlace".into(),
        params: json!({"mode": "field", "parity": "auto"})
            .as_object()
            .cloned(),
        mask_path: None,
        model_id: None,
    }];
    let selection = ModelSelection::Image {
        model_id: String::new(),
        path: String::new(),
        approved_checkpoint_sha256: None,
        preprocess: Vec::new(),
        step_models: Vec::new(),
        native_scale: 1,
        skip_upscale: true,
        interpolation: None,
        audio_denoise: None,
    };
    let message = build_job_message(
        "job",
        &video_media(),
        Path::new("/output/clip.mp4"),
        Path::new("/app-owned/work"),
        &options,
        &selection,
    )
    .unwrap();
    let stages = message["data"]["stages"].as_array().unwrap();
    assert_eq!(stages.len(), 1, "{message}");
    assert_eq!(stages[0]["kind"], "deinterlace");
    assert_eq!(stages[0]["params"]["mode"], "field");
    assert_eq!(stages[0]["params"]["parity"], "auto");
}

#[test]
fn stabilise_reaches_the_worker_after_deinterlace_whatever_order_they_were_ticked_in() {
    let mut options = input("video");
    options.video_task = "denoise".into();
    options.model_id = String::new();
    options.output_scale = 1;
    let stage = |step: &str, params: serde_json::Value| crate::types::StepStageSelection {
        step: step.into(),
        params: params.as_object().cloned(),
        mask_path: None,
        model_id: None,
    };
    options.step_stages = vec![
        stage("stabilise", json!({"smoothing": "strong"})),
        stage("deinterlace", json!({"mode": "frame", "parity": "tff"})),
    ];
    let selection = ModelSelection::Image {
        model_id: String::new(),
        path: String::new(),
        approved_checkpoint_sha256: None,
        preprocess: Vec::new(),
        step_models: Vec::new(),
        native_scale: 1,
        skip_upscale: true,
        interpolation: None,
        audio_denoise: None,
    };
    let message = build_job_message(
        "job",
        &video_media(),
        Path::new("/output/clip.mp4"),
        Path::new("/app-owned/work"),
        &options,
        &selection,
    )
    .unwrap();
    let stages = message["data"]["stages"].as_array().unwrap();
    assert_eq!(stages.len(), 2, "{message}");
    assert_eq!(stages[0]["kind"], "deinterlace");
    assert_eq!(stages[1]["kind"], "stabilise");
    assert_eq!(stages[1]["params"]["smoothing"], "strong");
}

#[test]
fn frame_interpolation_reaches_the_worker_with_its_downloaded_model() {
    let directory = tempfile::tempdir().unwrap();
    let paths = crate::paths::AppPaths::under(directory.path());
    fs::create_dir_all(&paths.next_root).unwrap();
    fs::create_dir_all(&paths.model_root).unwrap();
    let state = AppState::from_paths(paths).unwrap();
    {
        let mut catalog = lock(&state.catalog).unwrap();
        for model in &mut catalog.models {
            model.installed = model.model_id == "span_photo_x4";
            model.installed_path = model.installed.then(|| "/models/span.pth".into());
        }
    }
    let mut options = input("video");
    options.model_id = "span_photo_x4".into();
    options.video_interpolation = "x2".into();
    options.video_interpolation_order = "before_upscale".into();
    let missing = resolve_model_selection(&state, &options).err().unwrap();
    assert!(missing
        .to_string()
        .contains("download the frame interpolation model first"));
    {
        let mut catalog = lock(&state.catalog).unwrap();
        let rife = catalog
            .interpolation_models
            .iter_mut()
            .find(|model| model.model_id == "rife_4_26")
            .unwrap();
        rife.installed = true;
        rife.installed_path = Some("/models/rife_4_26".into());
    }
    let selection = resolve_model_selection(&state, &options).unwrap();
    let work = Path::new("/app-owned/work");
    let output = Path::new("/output/clip.mp4");
    let message =
        build_job_message("job", &video_media(), output, work, &options, &selection).unwrap();
    assert_eq!(message["data"]["interpolation"], "x2");
    assert_eq!(message["data"]["interpolation_order"], "before_upscale");
    assert_eq!(message["data"]["interpolation_model_id"], "rife_4_26");
    assert_eq!(
        message["data"]["interpolation_bundle_dir"],
        "/models/rife_4_26"
    );

    options.video_interpolation = "off".into();
    let plain = resolve_model_selection(&state, &options).unwrap();
    let message =
        build_job_message("plain", &video_media(), output, work, &options, &plain).unwrap();
    assert_eq!(message["data"]["interpolation"], "off");
    assert!(message["data"]["interpolation_model_id"].is_null());
    assert!(message["data"]["interpolation_bundle_dir"].is_null());

    // A photo job ignores a leftover video setting.
    let mut photo = input("upscale");
    photo.model_id = "span_photo_x4".into();
    photo.video_interpolation = "x2".into();
    let selection = resolve_model_selection(&state, &photo).unwrap();
    let mut image = video_media();
    image.kind = "image".into();
    let message = build_job_message(
        "photo",
        &image,
        Path::new("/output/photo.png"),
        work,
        &photo,
        &selection,
    )
    .unwrap();
    assert_eq!(message["type"], "job_request");
    assert!(message["data"].get("interpolation").is_none());
}

#[test]
fn audio_denoise_reaches_the_worker_and_skips_videos_without_audio() {
    let directory = tempfile::tempdir().unwrap();
    let paths = crate::paths::AppPaths::under(directory.path());
    fs::create_dir_all(&paths.next_root).unwrap();
    fs::create_dir_all(&paths.model_root).unwrap();
    let state = AppState::from_paths(paths).unwrap();
    {
        let mut catalog = lock(&state.catalog).unwrap();
        for model in &mut catalog.models {
            model.installed = model.model_id == "span_photo_x4";
            model.installed_path = model.installed.then(|| "/models/span.pth".into());
        }
    }
    let mut options = input("video");
    options.model_id = "span_photo_x4".into();
    options.video_clean_audio = true;
    let missing = resolve_model_selection(&state, &options).err().unwrap();
    assert!(missing
        .to_string()
        .contains("download the audio cleanup model first"));
    {
        let mut catalog = lock(&state.catalog).unwrap();
        for model in &mut catalog.audio_models {
            model.installed = true;
            model.installed_path = Some(format!("/models/{}", model.family));
        }
    }
    let selection = resolve_model_selection(&state, &options).unwrap();
    let work = Path::new("/app-owned/work");
    let output = Path::new("/output/clip.mp4");
    let with_audio =
        build_job_message("job", &video_media(), output, work, &options, &selection).unwrap();
    assert_eq!(with_audio["data"]["audio_denoise"], true);
    assert_eq!(
        with_audio["data"]["audio_denoise_model_id"],
        "deepfilternet3"
    );
    assert_eq!(
        with_audio["data"]["audio_denoise_bundle_dir"],
        "/models/deepfilternet3"
    );

    // Selecting DPDFNet sends its id and bundle path; unknown id falls back to default.
    let mut dpdf_options = options.clone();
    dpdf_options.video_audio_model = "dpdfnet8_48khz_hr".into();
    let dpdf_selection = resolve_model_selection(&state, &dpdf_options).unwrap();
    let with_dpdf = build_job_message(
        "job-dpdf",
        &video_media(),
        output,
        work,
        &dpdf_options,
        &dpdf_selection,
    )
    .unwrap();
    assert_eq!(
        with_dpdf["data"]["audio_denoise_model_id"],
        "dpdfnet8_48khz_hr"
    );
    assert_eq!(
        with_dpdf["data"]["audio_denoise_bundle_dir"],
        "/models/dpdfnet8_48khz_hr"
    );

    let mut unknown_options = options.clone();
    unknown_options.video_audio_model = "removed_audio_model".into();
    let fallback_selection = resolve_model_selection(&state, &unknown_options).unwrap();
    let with_fallback = build_job_message(
        "job-fallback",
        &video_media(),
        output,
        work,
        &unknown_options,
        &fallback_selection,
    )
    .unwrap();
    assert_eq!(
        with_fallback["data"]["audio_denoise_model_id"],
        "deepfilternet3"
    );

    let mut silent = video_media();
    silent.has_audio = false;
    let without_audio =
        build_job_message("silent", &silent, output, work, &options, &selection).unwrap();
    assert_eq!(without_audio["data"]["audio_denoise"], false);
    assert!(without_audio["data"]["audio_denoise_model_id"].is_null());
    assert!(without_audio["data"]["audio_denoise_bundle_dir"].is_null());

    // Default off when disabled in settings and backward-compatible when omitted.
    let defaults = UiSettings::default();
    assert!(!defaults.video_clean_audio);
    assert!(defaults.video_audio_model.is_empty());
    let mut older = serde_json::to_value(&defaults).unwrap();
    older.as_object_mut().unwrap().remove("video_clean_audio");
    older.as_object_mut().unwrap().remove("video_audio_model");
    let parsed: UiSettings = serde_json::from_value(older).unwrap();
    assert!(!parsed.video_clean_audio);
    assert!(parsed.video_audio_model.is_empty());

    let older_recipe: crate::types::Recipe = serde_json::from_value(serde_json::json!({
        "id": "r1",
        "name": "Old video recipe",
        "task": "video",
        "model_id": "span_photo_x4",
        "output_scale": 4,
        "tile_size": 256,
        "halo": 32,
        "precision": "fp32",
        "safe_memory": false
    }))
    .unwrap();
    assert!(older_recipe.video_audio_model.is_empty());
}

#[test]
fn temporal_jobs_always_send_interpolation_off() {
    let temporal = ModelSelection::Temporal {
        model_id: "seedvr2_3b".into(),
        engine_kind: "seedvr2".into(),
        bundle_dir: "/models/seedvr2".into(),
        temporal_window: 9,
        temporal_overlap: 2,
        audio_denoise: None,
    };
    let message = build_job_message(
        "temporal",
        &video_media(),
        Path::new("/output/clip.mp4"),
        Path::new("/app-owned/work"),
        &input("video"),
        &temporal,
    )
    .unwrap();
    assert_eq!(message["data"]["interpolation"], "off");
}

#[test]
fn interpolation_settings_are_validated_and_default_to_off() {
    let defaults = UiSettings::default();
    assert_eq!(defaults.video_interpolation, "off");
    assert_eq!(defaults.video_interpolation_order, "after_upscale");
    let mut older = serde_json::to_value(UiSettings::default()).unwrap();
    let object = older.as_object_mut().unwrap();
    object.remove("video_interpolation");
    object.remove("video_interpolation_order");
    let older: UiSettings = serde_json::from_value(older).unwrap();
    assert_eq!(older.video_interpolation, "off");
    assert_eq!(older.video_interpolation_order, "after_upscale");

    for target in ["off", "x2", "x4", "fps60", "fps120"] {
        for order in ["after_upscale", "before_upscale"] {
            assert!(
                interpolation_choice_is_valid(target, order),
                "{target} {order}"
            );
        }
    }
    assert!(!interpolation_choice_is_valid("x3", "after_upscale"));
    assert!(!interpolation_choice_is_valid("x2", "sideways"));
    let mut settings = UiSettings {
        video_interpolation: "x8".into(),
        ..UiSettings::default()
    };
    assert!(validate_settings(&settings).is_err());
    settings.video_interpolation = "fps60".into();
    assert!(validate_settings(&settings).is_ok());

    let mut video = input("video");
    video.video_interpolation = "x2".into();
    assert!(validate_start_input(&video, false).is_ok());
    video.video_model_id = "seedvr2_3b".into();
    let error = validate_start_input(&video, false).err().unwrap();
    assert!(error.to_string().contains("Frame-by-frame"));
    // Photos never interpolate, so a leftover video setting does not block them.
    let mut photo = input("upscale");
    photo.video_interpolation = "x2".into();
    assert!(validate_start_input(&photo, false).is_ok());
}

#[test]
fn hdr_preservation_refuses_interpolation_only_for_hdr_sources() {
    let selection = ModelSelection::Image {
        approved_checkpoint_sha256: None,
        model_id: "span_photo_x4".into(),
        path: "/models/span.pth".into(),
        preprocess: Vec::new(),
        step_models: Vec::new(),
        native_scale: 4,
        skip_upscale: false,
        interpolation: Some(ResolvedBundle {
            model_id: "rife_4_26".into(),
            bundle_dir: "/models/rife_4_26".into(),
        }),
        audio_denoise: None,
    };
    let mut options = input("video");
    options.video_interpolation = "x2".into();
    options.video_hdr_mode = "preserve".into();
    let work = Path::new("/app-owned/work");
    let output = Path::new("/output/clip.mp4");
    // The saved HDR choice stays "preserve" for an SDR clip; it has no effect there.
    assert!(build_job_message("sdr", &video_media(), output, work, &options, &selection).is_ok());
    let mut hdr = video_media();
    hdr.hdr_format = "HLG".into();
    let error = build_job_message("hdr", &hdr, output, work, &options, &selection)
        .err()
        .unwrap();
    assert!(error.to_string().contains("HDR"));
    options.video_hdr_mode = "tone_map".into();
    assert!(build_job_message("tone", &hdr, output, work, &options, &selection).is_ok());
}

#[test]
fn the_editing_runtime_is_the_one_the_host_found() {
    let directory = tempfile::tempdir().unwrap();
    let state = AppState::from_paths(AppPaths::under(directory.path())).unwrap();
    let found = directory.path().join("sd-cli");
    let planted = directory.path().join("planted-tool");
    fs::write(&found, b"found").unwrap();
    fs::write(&planted, b"planted").unwrap();
    // Nothing found at start-up: no program can be named.
    assert!(edit_runtime(&state, planted.to_str().unwrap()).is_err());
    *lock(&state.edit_runtime).unwrap() = found.to_string_lossy().into_owned();
    assert_eq!(
        edit_runtime(&state, "").unwrap(),
        fs::canonicalize(&found).unwrap()
    );
    assert_eq!(
        edit_runtime(&state, found.to_str().unwrap()).unwrap(),
        fs::canonicalize(&found).unwrap()
    );
    assert!(edit_runtime(&state, planted.to_str().unwrap()).is_err());
    assert!(edit_runtime(&state, "/nonexistent/sd-cli").is_err());
}

#[test]
fn an_editing_runtime_chosen_in_the_host_dialog_is_accepted() {
    let directory = tempfile::tempdir().unwrap();
    let state = AppState::from_paths(AppPaths::under(directory.path())).unwrap();
    let chosen = directory.path().join("chosen-sd-cli");
    let planted = directory.path().join("planted-tool");
    fs::write(&chosen, b"chosen").unwrap();
    fs::write(&planted, b"planted").unwrap();
    // The build has no runtime: only the host's own picker can supply one.
    assert!(edit_runtime(&state, chosen.to_str().unwrap()).is_err());
    assert!(edit_runtime(&state, "").is_err());
    state.edit_programs.grant(chosen.to_str().unwrap());
    assert_eq!(
        edit_runtime(&state, chosen.to_str().unwrap()).unwrap(),
        fs::canonicalize(&chosen).unwrap()
    );
    assert!(edit_runtime(&state, planted.to_str().unwrap()).is_err());
    // A program granted for FFmpeg is not an editing runtime.
    state.programs.grant(planted.to_str().unwrap());
    assert!(edit_runtime(&state, planted.to_str().unwrap()).is_err());
    // Another valid runtime the user picked later is accepted next to the found one.
    let found = directory.path().join("sd-cli");
    fs::write(&found, b"found").unwrap();
    *lock(&state.edit_runtime).unwrap() = found.to_string_lossy().into_owned();
    assert_eq!(
        edit_runtime(&state, chosen.to_str().unwrap()).unwrap(),
        fs::canonicalize(&chosen).unwrap()
    );
}

#[test]
fn a_batch_names_only_an_ffmpeg_the_host_obtained() {
    let directory = tempfile::tempdir().unwrap();
    let state = AppState::from_paths(AppPaths::under(directory.path())).unwrap();
    let mut input = input("upscale");
    assert!(validate_start(&input, &state).is_ok());
    input.external_ffmpeg_path = "/tmp/planted-tool".into();
    assert!(validate_start(&input, &state).is_err());
    state.programs.grant("/tmp/planted-tool");
    assert!(validate_start(&input, &state).is_ok());
}

#[test]
fn a_long_source_name_is_shortened_so_the_result_name_fits_the_file_system() {
    let directory = tempfile::tempdir().unwrap();
    let mut video = input("video");
    video.video_container = "mkv".into();
    let mut named = input("upscale");
    named.name_by_model = true;
    for (stem, task) in [
        ("a".repeat(300), input("upscale")),
        ("写".repeat(200), input("upscale")),
        ("🎞".repeat(120), input("denoise")),
        ("é".repeat(127) + "x", named),
        ("v".repeat(255), video),
    ] {
        let source = format!("/in/{stem}.png");
        let mut reserved = ReservedOutputs::default();
        let mut names = Vec::new();
        for _ in 0..3 {
            let path = unique_output_path(directory.path(), &source, &task, &mut reserved);
            names.push(path.file_name().unwrap().to_str().unwrap().to_owned());
        }
        let ending = match task.task.as_str() {
            "denoise" => "_denoised",
            "video" => "_video_4x",
            _ => "_upscaled_4x",
        };
        for (index, name) in names.iter().enumerate() {
            assert!(name.len() <= 255, "{} bytes: {name}", name.len());
            assert!(name.contains(ending));
            let extension = if task.task == "video" { ".mkv" } else { ".png" };
            assert!(name.ends_with(extension), "{name}");
            if index > 0 {
                assert!(name[..name.len() - extension.len()].ends_with(&format!("_{index}")));
            }
        }
        assert_eq!(names.iter().collect::<HashSet<_>>().len(), 3);
    }
}

/// What Windows counts: UTF-16 units of the whole path.
fn path_units(path: &Path) -> usize {
    path.to_string_lossy().encode_utf16().count()
}

#[test]
fn the_whole_path_of_a_result_stays_within_the_windows_limit() {
    let mut deep = String::from("C:\\Users\\hermes\\Pictures");
    while deep.len() < 150 {
        deep.push_str("\\Holiday");
    }
    let directory = PathBuf::from(deep);
    for (stem, task) in [
        ("a".repeat(250), input("upscale")),
        ("\u{1f39e}".repeat(100), input("denoise")),
        ("v".repeat(250), input("video")),
    ] {
        let source = format!("/in/{stem}.png");
        let mut reserved = ReservedOutputs::default();
        let mut names = Vec::new();
        for _ in 0..3 {
            let path = unique_output_path_within(
                &directory,
                &source,
                &task,
                &mut reserved,
                Some(WINDOWS_PATH_LIMIT),
            );
            // The terminating NUL counts against the limit.
            assert!(path_units(&path) < WINDOWS_PATH_LIMIT, "{}", path.display());
            names.push(path.file_name().unwrap().to_string_lossy().into_owned());
        }
        assert_eq!(names.iter().collect::<HashSet<_>>().len(), 3, "{names:?}");
        assert!(names.iter().all(|name| name.contains("_upscaled_")
            || name.contains("_denoised")
            || name.contains("_video_")));
    }
    // Without a limit the name is only cut for the file system's own length.
    let mut reserved = ReservedOutputs::default();
    let long = format!("/in/{}.png", "a".repeat(100));
    let path = unique_output_path_within(&directory, &long, &input("upscale"), &mut reserved, None);
    assert!(path_units(&path) > WINDOWS_PATH_LIMIT - 60);
}

#[test]
fn a_folder_too_deep_for_a_sensible_name_is_refused_with_its_name() {
    let task = input("upscale");
    let shallow = PathBuf::from("C:\\Users\\hermes\\Pictures");
    assert!(check_output_room(&shallow, &task, Some(WINDOWS_PATH_LIMIT)).is_ok());
    // No limit, no refusal, however deep.
    let deep = PathBuf::from(format!("C:\\{}", "d".repeat(400)));
    assert!(check_output_room(&deep, &task, None).is_ok());
    // The scratch folder and temporary name the engine makes below the folder need room.
    let cramped = PathBuf::from(format!("C:\\{}", "d".repeat(190)));
    for folder in [&deep, &cramped] {
        let error = check_output_room(folder, &task, Some(WINDOWS_PATH_LIMIT)).unwrap_err();
        let message = error.to_string();
        assert!(message.contains(&*folder.to_string_lossy()), "{message}");
        assert!(message.contains("shorter"), "{message}");
    }
    // Room for a name of 16 characters and the ending, and the engine's temporary.
    let fits = PathBuf::from(format!("C:\\{}", "d".repeat(150)));
    assert!(check_output_room(&fits, &task, Some(WINDOWS_PATH_LIMIT)).is_ok());
    // The extended-length prefix is not part of the path other tools see.
    let prefixed = PathBuf::from(format!("\\\\?\\C:\\{}", "d".repeat(150)));
    assert!(check_output_room(&prefixed, &task, Some(WINDOWS_PATH_LIMIT)).is_ok());
    assert_eq!(
        path_units_without_prefix(&PathBuf::from("\\\\?\\UNC\\server\\share")),
        "\\\\server\\share".len()
    );
}

#[test]
fn a_name_that_already_fits_is_left_as_it_is() {
    let directory = tempfile::tempdir().unwrap();
    let mut reserved = ReservedOutputs::default();
    let path = unique_output_path(
        directory.path(),
        "/in/holiday.png",
        &input("upscale"),
        &mut reserved,
    );
    assert_eq!(path.file_name().unwrap(), "holiday_upscaled_4x.png");
}

#[test]
fn a_benchmark_can_be_exported_under_the_longest_file_name() {
    let directory = tempfile::tempdir().unwrap();
    let destination = directory.path().join(format!("{}.json", "n".repeat(250)));
    write_benchmark_export(&destination, b"{}").unwrap();
    assert_eq!(fs::read(&destination).unwrap(), b"{}");
    assert_eq!(fs::read_dir(directory.path()).unwrap().count(), 1);
}

#[test]
fn a_volume_without_hard_links_gets_a_copy_that_never_replaces_a_file() {
    let directory = tempfile::tempdir().unwrap();
    let no_links =
        |_: &Path, _: &Path| -> std::io::Result<()> { Err(std::io::ErrorKind::Unsupported.into()) };
    let temporary = directory.path().join("temporary");
    fs::write(&temporary, b"new").unwrap();
    let destination = directory.path().join("export.json");
    publish_without_replacing(&temporary, &destination, no_links).unwrap();
    assert_eq!(fs::read(&destination).unwrap(), b"new");
    let error = publish_without_replacing(&temporary, &destination, no_links).unwrap_err();
    assert!(error.to_string().contains("already exists"));
    assert_eq!(fs::read(&destination).unwrap(), b"new");
}

#[test]
fn a_relative_output_folder_is_refused_and_not_created() {
    let directory = tempfile::tempdir().unwrap();
    let state = AppState::from_paths(AppPaths::under(directory.path())).unwrap();
    let name = format!("relative-output-{}", std::process::id());
    let outcome = prepare_output_directory(&state, &format!("{name}/inner"));
    let created = Path::new(&name).exists();
    let _ = fs::remove_dir_all(&name);
    assert!(outcome.is_err());
    assert!(!created);
    let absolute = directory.path().join("made/here");
    assert!(prepare_output_directory(&state, absolute.to_str().unwrap()).is_err());
    assert!(!absolute.exists());
    state.grants.grant_output_folder(&absolute);
    assert!(prepare_output_directory(&state, absolute.to_str().unwrap()).is_ok());
    assert!(absolute.is_dir());
    assert_eq!(
        prepare_output_directory(&state, "  ").unwrap(),
        fs::canonicalize(&state.paths.default_output).unwrap()
    );
}

/// A settings file that cannot be read makes every write fail, as a file the user
/// has to recover first does.
fn state_that_cannot_save(directory: &Path) -> AppState {
    let paths = AppPaths::under(directory);
    fs::create_dir_all(&paths.next_root).unwrap();
    fs::write(&paths.settings, b"{ cut off").unwrap();
    AppState::from_paths(paths).unwrap()
}

fn recipe_named(id: &str) -> Recipe {
    serde_json::from_value(serde_json::json!({
        "id": id, "name": id, "task": "upscale", "model_id": "m", "output_scale": 2,
        "tile_size": 256, "halo": 16, "precision": "fp32", "safe_memory": false
    }))
    .unwrap()
}

#[test]
fn a_failed_write_leaves_the_settings_and_recipes_as_they_were() {
    let directory = tempfile::tempdir().unwrap();
    let state = state_that_cannot_save(directory.path());
    let before = lock(&state.settings).unwrap().tile_size;
    let mut changed = lock(&state.settings).unwrap().clone();
    changed.tile_size = if before == 64 { 128 } else { 64 };
    assert!(replace_settings(&state, changed).is_err());
    assert_eq!(lock(&state.settings).unwrap().tile_size, before);
    assert!(store_recipe(&state, recipe_named("r1")).is_err());
    assert!(lock(&state.recipes).unwrap().is_empty());
    lock(&state.recipes).unwrap().push(recipe_named("kept"));
    lock(&state.settings).unwrap().recipe_pins = vec!["kept".into()];
    lock(&state.settings).unwrap().recipe_recent = vec!["kept".into()];
    assert!(remove_recipe(&state, "kept").is_err());
    assert_eq!(lock(&state.recipes).unwrap().len(), 1);
    assert_eq!(lock(&state.settings).unwrap().recipe_pins, ["kept"]);
    assert_eq!(lock(&state.settings).unwrap().recipe_recent, ["kept"]);
}

#[test]
fn a_written_recipe_is_kept_replaced_and_removed() {
    let directory = tempfile::tempdir().unwrap();
    let state = AppState::from_paths(AppPaths::under(directory.path())).unwrap();
    store_recipe(&state, recipe_named("r1")).unwrap();
    let mut renamed = recipe_named("r1");
    renamed.name = "renamed".into();
    store_recipe(&state, renamed).unwrap();
    assert_eq!(lock(&state.recipes).unwrap().len(), 1);
    assert_eq!(lock(&state.recipes).unwrap()[0].name, "renamed");
    remove_recipe(&state, "r1").unwrap();
    assert!(lock(&state.recipes).unwrap().is_empty());
}

#[test]
fn pins_and_recent_survive_a_settings_save_from_the_window_and_a_restart() {
    let directory = tempfile::tempdir().unwrap();
    let paths = AppPaths::under(directory.path());
    let state = AppState::from_paths(paths.clone()).unwrap();
    for id in ["a", "b"] {
        store_recipe(&state, recipe_named(id)).unwrap();
    }
    // The window sends its whole settings object, as `api.saveSettings` does.
    let mut sent = serde_json::to_value(UiSettings::default()).unwrap();
    sent["recipe_pins"] = json!(["b", "workflow.old-scan"]);
    sent["recipe_recent"] = json!(["a", "b"]);
    save_settings_checked(&state, serde_json::from_value(sent).unwrap()).unwrap();

    let restarted = AppState::from_paths(paths).unwrap();
    let settings = lock(&restarted.settings).unwrap().clone();
    assert_eq!(settings.recipe_pins, ["b", "workflow.old-scan"]);
    assert_eq!(settings.recipe_recent, ["a", "b"]);
    let snapshot = serde_json::to_value(&settings).unwrap();
    assert_eq!(snapshot["recipe_pins"], json!(["b", "workflow.old-scan"]));
}

#[test]
fn deleting_a_recipe_takes_its_id_out_of_the_pins_and_the_recent_list() {
    let directory = tempfile::tempdir().unwrap();
    let paths = AppPaths::under(directory.path());
    let state = AppState::from_paths(paths.clone()).unwrap();
    for id in ["a", "b"] {
        store_recipe(&state, recipe_named(id)).unwrap();
    }
    save_settings_checked(
        &state,
        UiSettings {
            recipe_pins: vec!["a".into(), "workflow.old-scan".into(), "b".into()],
            recipe_recent: vec!["b".into(), "a".into()],
            ..UiSettings::default()
        },
    )
    .unwrap();
    delete_recipe_checked(&state, "a").unwrap();
    for settings in [
        lock(&state.settings).unwrap().clone(),
        crate::settings::load(&paths).0,
    ] {
        assert_eq!(settings.recipe_pins, ["workflow.old-scan", "b"]);
        assert_eq!(settings.recipe_recent, ["b"]);
    }
}

#[test]
fn pins_and_recent_are_bounded_lists_of_different_short_ids() {
    let check = |pins: Vec<String>, recent: Vec<String>| {
        validate_settings(&UiSettings {
            recipe_pins: pins,
            recipe_recent: recent,
            ..UiSettings::default()
        })
    };
    let ids = |count: usize| -> Vec<String> { (0..count).map(|i| format!("r{i}")).collect() };
    assert!(check(ids(20), ids(12)).is_ok());
    assert!(check(vec!["x".repeat(64)], vec!["x".repeat(64)]).is_ok());
    for (pins, recent) in [
        (ids(21), Vec::new()),
        (Vec::new(), ids(13)),
        (vec!["a".into(), "a".into()], Vec::new()),
        (Vec::new(), vec!["a".into(), "a".into()]),
        (vec!["x".repeat(65)], Vec::new()),
        (Vec::new(), vec!["x".repeat(65)]),
        (vec![String::new()], Vec::new()),
    ] {
        assert!(
            check(pins.clone(), recent.clone()).is_err(),
            "{pins:?} {recent:?}"
        );
    }
}

#[test]
fn a_pinned_workflow_does_not_count_toward_the_hundred_recipes() {
    let directory = tempfile::tempdir().unwrap();
    let state = AppState::from_paths(AppPaths::under(directory.path())).unwrap();
    lock(&state.recipes)
        .unwrap()
        .extend((0..100).map(|i| recipe_named(&format!("r{i}"))));
    assert!(store_recipe(&state, recipe_named("r100")).is_err());
    save_settings_checked(
        &state,
        UiSettings {
            recipe_pins: vec!["workflow.old-scan".into(), "r0".into()],
            ..UiSettings::default()
        },
    )
    .unwrap();
    assert_eq!(
        lock(&state.settings).unwrap().recipe_pins,
        ["workflow.old-scan", "r0"]
    );
    assert_eq!(lock(&state.recipes).unwrap().len(), 100);
}

#[cfg(target_os = "linux")]
#[test]
fn a_file_whose_name_is_not_valid_text_is_left_out_of_a_folder() {
    use std::os::unix::ffi::OsStrExt;
    let directory = tempfile::tempdir().unwrap();
    let state = AppState::from_paths(AppPaths::under(&directory.path().join("app"))).unwrap();
    let incoming = directory.path().join("incoming");
    fs::create_dir_all(&incoming).unwrap();
    fs::write(incoming.join("good.png"), b"x").unwrap();
    let odd = incoming.join(std::ffi::OsStr::from_bytes(b"holiday-\xff.png"));
    fs::write(odd, b"x").unwrap();
    state.grants.grant_media_folder(&incoming);
    let folder = incoming.to_string_lossy().into_owned();
    let scanned = scan_media_folder_checked(&state, &folder).unwrap();
    assert_eq!(scanned.len(), 1);
    assert!(scanned[0].ends_with("good.png"));
    let normalized = normalize_media_paths_checked(vec![folder], &state.grants).unwrap();
    assert_eq!(normalized.len(), 1);
    assert!(Path::new(&scanned[0]).exists());
}

#[test]
fn a_video_that_is_gone_is_reported_as_no_longer_available() {
    let directory = tempfile::tempdir().unwrap();
    let present = directory.path().join("clip.mp4");
    fs::write(&present, b"x").unwrap();
    assert_eq!(
        canonical_video(present.clone()).unwrap(),
        fs::canonicalize(&present).unwrap()
    );
    for gone in [
        directory.path().join("missing.mp4"),
        directory.path().to_path_buf(),
    ] {
        let error = canonical_video(gone).unwrap_err();
        assert!(error.to_string().contains("no longer available"), "{error}");
    }
}

#[test]
fn start_requests_from_an_older_window_default_to_no_interpolation() {
    let mut request = serde_json::json!({
        "media_ids": ["media"], "batch_mode": false, "task": "video", "model_id": "model",
        "video_model_id": "frame_by_frame", "fix_stages": [], "custom_model_path": "",
        "output_directory": "", "output_format": "png", "output_scale": 4,
        "preserve_metadata": true, "jpeg_quality": 98, "device": "cpu", "tile_size": 256,
        "halo": 32, "precision": "fp32", "safe_memory": false, "deflicker": false,
        "deflicker_window": 3, "video_container": "mp4", "video_crf": 18,
        "enable_face_model": false, "face_fidelity": 70, "enable_live_preview": true,
        "allow_unsafe_pickle_model": false
    });
    let parsed: StartBatchInput = serde_json::from_value(request.clone()).unwrap();
    assert_eq!(parsed.video_interpolation, "off");
    assert_eq!(parsed.video_interpolation_order, "after_upscale");
    request["video_interpolation"] = "fps120".into();
    let parsed: StartBatchInput = serde_json::from_value(request).unwrap();
    assert_eq!(parsed.video_interpolation, "fps120");
}

#[test]
fn a_start_that_cannot_be_written_is_refused_before_anything_is_queued() {
    let selection = ModelSelection::Image {
        approved_checkpoint_sha256: None,
        model_id: "model".into(),
        path: "/models/m.pth".into(),
        preprocess: Vec::new(),
        step_models: Vec::new(),
        native_scale: 4,
        skip_upscale: false,
        interpolation: None,
        audio_denoise: None,
    };
    let photo = crate::types::MediaItem {
        id: "media".into(),
        path: "/in/phone.jpg".into(),
        name: "phone.jpg".into(),
        kind: "image".into(),
        width: 3024,
        height: 4032,
        frame_count: 1,
        fps: 0.0,
        image_sequence: false,
        beside_folder: None,
        sequence_fps: None,
        duration_seconds: 0.0,
        preview_data_url: String::new(),
        thumbnail_data_url: String::new(),
        probe_status: "ready".into(),
        hdr_format: String::new(),
        audio_warning: String::new(),
        has_audio: true,
        field_order: String::new(),
        repair_marks: 0,
        repair_rev: 0,
        remove_marks: 0,
        remove_rev: 0,
        step_areas: Default::default(),
        own_settings: None,
        scan: None,
        skip_reason: None,
        source_format: None,
        bits: None,
        raw_cfa: None,
        fits: None,
        remove_generative: None,
        proxy: None,
        probe_error_code: None,
        repair_found: 0,
        error: String::new(),
        selected: true,
    };
    let folder = Path::new("/Users/a/Desktop");
    let (free, reserve) = if cfg!(windows) {
        (2_700_000_000, 3_000_000_000)
    } else {
        (4_700_000_000, 8_000_000_000)
    };
    crate::disk_room::set_test_volume(Some(crate::disk_room::Volume {
        free,
        total: 500_000_000_000,
        system: true,
    }));
    let refused = refuse_when_disk_is_short(&input("upscale"), &selection, &photo, folder);
    // The platform's system reserve must stay free; one photo at 4x needs 1.2 GB more.
    match refused {
        Err(AppError::Validation(text)) => assert_eq!(
            text,
            format!("Not enough free disk space in \"/Users/a/Desktop\": about 1.2 GB is needed, but only {:.1} GB is free, and {:.1} GB must stay free so the computer keeps working.", free as f64 / 1e9, reserve as f64 / 1e9)
        ),
        other => panic!("not refused: {other:?}"),
    }
    crate::disk_room::set_test_volume(Some(crate::disk_room::Volume {
        free: 1_173_856_576 + reserve,
        total: 500_000_000_000,
        system: true,
    }));
    assert!(refuse_when_disk_is_short(&input("upscale"), &selection, &photo, folder).is_ok());
    crate::disk_room::set_test_volume(None);
}

fn state_with_result(directory: &Path, file: &str, contents: &[u8]) -> (AppState, PathBuf) {
    let root = std::fs::canonicalize(directory).unwrap();
    let state = AppState::from_paths(crate::paths::AppPaths::under(&root.join("app"))).unwrap();
    let output = root.join(file);
    fs::write(&output, contents).unwrap();
    {
        let database = lock(&state.database).unwrap();
        database
            .insert_media("m", "/in/photo.png", "photo.png", "image")
            .unwrap();
        database.insert_job("j", "m", "{}").unwrap();
        database
            .finish_job("j", "completed", &output.to_string_lossy(), "")
            .unwrap();
    }
    (state, output)
}

#[test]
fn a_result_becomes_one_new_input_and_the_original_stays() {
    let directory = tempfile::tempdir().unwrap();
    let directory_root = std::fs::canonicalize(directory.path()).unwrap();
    let (state, output) =
        state_with_result(directory_root.as_path(), "photo_upscaled_4x.png", b"png");
    let requested = output.to_string_lossy().into_owned();
    let (id, to_probe) = add_result_as_input(&state, &requested).unwrap();
    let canonical = fs::canonicalize(&output)
        .unwrap()
        .to_string_lossy()
        .into_owned();
    assert_eq!(to_probe.as_deref(), Some(canonical.as_str()));
    let (again, to_probe) = add_result_as_input(&state, &requested).unwrap();
    assert_eq!(again, id);
    assert!(to_probe.is_none());
    let media = lock(&state.database).unwrap().list_media().unwrap();
    assert_eq!(media.len(), 2);
    let original = media.iter().find(|item| item.id == "m").unwrap();
    assert_eq!(original.path, "/in/photo.png");
    assert!(!original.selected);
    let added = media.iter().find(|item| item.id == id).unwrap();
    assert!(added.selected);
    assert_eq!(added.name, "photo_upscaled_4x.png");
}

#[test]
fn only_an_authorised_existing_result_becomes_an_input() {
    let directory = tempfile::tempdir().unwrap();
    let (state, output) = state_with_result(directory.path(), "result.png", b"png");
    let stranger = directory.path().join("stranger.png");
    fs::write(&stranger, b"png").unwrap();
    assert!(add_result_as_input(&state, &stranger.to_string_lossy()).is_err());
    assert!(add_result_as_input(&state, "unknown-id").is_err());
    fs::remove_file(&output).unwrap();
    assert!(add_result_as_input(&state, &output.to_string_lossy()).is_err());
    assert_eq!(
        lock(&state.database).unwrap().list_media().unwrap().len(),
        1
    );
}

#[test]
fn a_result_that_cannot_be_a_source_is_refused() {
    let directory = tempfile::tempdir().unwrap();
    let directory_root = std::fs::canonicalize(directory.path()).unwrap();
    let (state, output) = state_with_result(directory_root.as_path(), "notes.txt", b"text");
    let error = add_result_as_input(&state, &output.to_string_lossy()).unwrap_err();
    assert!(error.to_string().contains("cannot be used as an input"));
    assert_eq!(
        lock(&state.database).unwrap().list_media().unwrap().len(),
        1
    );
}

#[cfg(unix)]
#[test]
fn a_result_that_became_a_link_is_not_added() {
    let directory = tempfile::tempdir().unwrap();
    let (state, output) = state_with_result(directory.path(), "result.png", b"png");
    let private = directory.path().join("private.png");
    fs::write(&private, b"private").unwrap();
    fs::remove_file(&output).unwrap();
    std::os::unix::fs::symlink(&private, &output).unwrap();
    assert!(add_result_as_input(&state, &output.to_string_lossy()).is_err());
    assert_eq!(
        lock(&state.database).unwrap().list_media().unwrap().len(),
        1
    );
}

#[test]
fn switching_the_preview_patch_off_tells_the_engine_to_release_the_colour_model() {
    let directory = tempfile::tempdir().unwrap();
    let paths = crate::paths::AppPaths::under(directory.path());
    fs::create_dir_all(&paths.next_root).unwrap();
    fs::create_dir_all(&paths.model_root).unwrap();
    let state = AppState::from_paths(paths).unwrap();
    let (sender, receiver) = std::sync::mpsc::channel();
    *lock(&state.worker.sender).unwrap() = Some(sender);
    let release = |expected: bool| {
        let sent: Vec<Value> = receiver
            .try_iter()
            .map(|line| serde_json::from_str(&line).unwrap())
            .collect();
        assert_eq!(
            sent.iter()
                .any(|message| message["type"] == "patch_release"),
            expected
        );
    };

    // An engine without the feature never kept a model.
    apply_preference(&state, "preview_patch_shown", &serde_json::json!(false)).unwrap();
    release(false);

    *lock(&state.engine).unwrap() = Some(crate::types::EngineInfo {
        protocol_version: 1,
        minimum_protocol_version: 1,
        engine_id: "test".into(),
        engine_version: "1".into(),
        features: vec!["patch_preview".into()],
        model_formats: vec![],
        video_engines: vec![],
    });
    apply_preference(&state, "preview_patch_shown", &serde_json::json!(true)).unwrap();
    release(false);
    apply_preference(&state, "preview_patch_shown", &serde_json::json!(false)).unwrap();
    release(true);
    apply_preference(&state, "preview_patch_shown", &serde_json::json!(true)).unwrap();
    release(false);
    apply_preference(&state, "preview_patch", &serde_json::json!("off")).unwrap();
    release(true);
}

#[test]
fn low_priority_switch_saves_while_a_job_runs_and_notifies_the_engine() {
    let directory = tempfile::tempdir().unwrap();
    let paths = crate::paths::AppPaths::under(directory.path());
    fs::create_dir_all(&paths.next_root).unwrap();
    fs::create_dir_all(&paths.model_root).unwrap();
    let state = AppState::from_paths(paths).unwrap();
    assert!(!crate::settings::load(&state.paths).0.low_priority);

    let (sender, receiver) = std::sync::mpsc::channel();
    *lock(&state.worker.sender).unwrap() = Some(sender);
    lock(&state.runtime).unwrap().active_job_id = "running".into();

    apply_preference(&state, "low_priority", &serde_json::json!(true)).unwrap();
    let saved = crate::settings::load(&state.paths).0;
    assert!(saved.low_priority);

    let message: Value = serde_json::from_str(&receiver.try_recv().unwrap()).unwrap();
    assert_eq!(message["type"], "set_low_priority");
    assert_eq!(message["data"]["low_priority"], true);

    let mut stale = UiSettings::default();
    keep_update_switches(&saved, &mut stale);
    assert!(stale.low_priority);

    // Older settings JSON without low_priority defaults to false.
    let mut old = serde_json::to_value(UiSettings::default()).unwrap();
    old.as_object_mut().unwrap().remove("low_priority");
    let loaded = serde_json::from_value::<UiSettings>(old).unwrap();
    assert!(!loaded.low_priority);
}

#[test]
fn menu_bar_and_finish_notification_switches_save_while_running_and_default_on() {
    let directory = tempfile::tempdir().unwrap();
    let paths = crate::paths::AppPaths::under(directory.path());
    fs::create_dir_all(&paths.next_root).unwrap();
    fs::create_dir_all(&paths.model_root).unwrap();
    let state = AppState::from_paths(paths).unwrap();
    assert!(crate::settings::load(&state.paths).0.show_in_menu_bar);
    assert!(crate::settings::load(&state.paths).0.notify_on_finish);

    lock(&state.runtime).unwrap().active_job_id = "running".into();
    apply_preference(&state, "show_in_menu_bar", &serde_json::json!(false)).unwrap();
    apply_preference(&state, "notify_on_finish", &serde_json::json!(false)).unwrap();
    let saved = crate::settings::load(&state.paths).0;
    assert!(!saved.show_in_menu_bar);
    assert!(!saved.notify_on_finish);

    let mut stale = UiSettings::default();
    keep_update_switches(&saved, &mut stale);
    assert!(!stale.show_in_menu_bar);
    assert!(!stale.notify_on_finish);

    let mut old = serde_json::to_value(UiSettings::default()).unwrap();
    let map = old.as_object_mut().unwrap();
    map.remove("show_in_menu_bar");
    map.remove("notify_on_finish");
    let loaded = serde_json::from_value::<UiSettings>(old).unwrap();
    assert!(loaded.show_in_menu_bar);
    assert!(loaded.notify_on_finish);
}

#[test]
fn custom_model_tutorial_url_points_to_the_exact_help_anchor() {
    assert_eq!(
        CUSTOM_MODEL_TUTORIAL_URL,
        "https://localsr.com/help/#custom-model"
    );
}

#[test]
fn video_restore_and_fix_first_build_stages_names_and_reject_temporal() {
    let directory = tempfile::tempdir().unwrap();
    let paths = crate::paths::AppPaths::under(directory.path());
    fs::create_dir_all(&paths.next_root).unwrap();
    fs::create_dir_all(&paths.model_root).unwrap();
    let state = AppState::from_paths(paths).unwrap();
    // Mark required models installed in the catalog.
    {
        let mut catalog = lock(&state.catalog).unwrap();
        for id in ["fbcnn_color", "scunet_color_real_psnr", "span_photo_x4"] {
            let entry = catalog
                .models
                .iter_mut()
                .find(|m| m.model_id == id)
                .unwrap();
            entry.installed = true;
            entry.installed_path = Some(format!("/models/{id}.pth"));
        }
    }

    // 1) Video Restore with prefix deblock fix + primary restore at 1x.
    let mut restore_input = input("video");
    restore_input.video_task = "denoise".into();
    restore_input.model_id = "scunet_color_real_psnr".into();
    restore_input.output_scale = 4; // clamped to 1 for video restore
    restore_input.fix_stages = vec![
        crate::types::FixStageSelection {
            fix: "jpeg".into(),
            model_id: "fbcnn_color".into(),
            ..Default::default()
        },
        crate::types::FixStageSelection {
            fix: "noise".into(),
            model_id: "scunet_color_real_psnr".into(),
            ..Default::default()
        },
    ];
    let selection = resolve_model_selection(&state, &restore_input).unwrap();
    let msg = build_job_message(
        "vid-restore",
        &video_media(),
        Path::new("/output/clip_video_restored.mp4"),
        Path::new("/app-owned/work"),
        &restore_input,
        &selection,
    )
    .unwrap();
    assert_eq!(msg["type"], "video_job_request");
    assert_eq!(msg["data"]["output_scale"], 1);
    assert_eq!(msg["data"]["stages"].as_array().unwrap().len(), 2);
    assert_eq!(msg["data"]["stages"][0]["kind"], "deblock");
    assert_eq!(msg["data"]["stages"][0]["role"], "fix");
    assert_eq!(msg["data"]["stages"][1]["kind"], "restore");
    assert_eq!(msg["data"]["stages"][1]["role"], "primary");
    assert_eq!(output_ending(&restore_input).0, "_video_restored");

    // 2) Video Upscale at 1x with fix-first stage skips the SR model stage.
    let mut upscale_1x = input("video");
    upscale_1x.video_task = "upscale".into();
    upscale_1x.model_id = "span_photo_x4".into();
    upscale_1x.output_scale = 1;
    upscale_1x.fix_stages = vec![crate::types::FixStageSelection {
        fix: "jpeg".into(),
        model_id: "fbcnn_color".into(),
        ..Default::default()
    }];
    let selection_1x = resolve_model_selection(&state, &upscale_1x).unwrap();
    let msg_1x = build_job_message(
        "vid-1x",
        &video_media(),
        Path::new("/output/clip_video_upscaled_1x.mp4"),
        Path::new("/app-owned/work"),
        &upscale_1x,
        &selection_1x,
    )
    .unwrap();
    assert_eq!(msg_1x["data"]["output_scale"], 1);
    assert_eq!(msg_1x["data"]["model_path"], "");
    assert_eq!(msg_1x["data"]["stages"].as_array().unwrap().len(), 1);
    assert_eq!(msg_1x["data"]["stages"][0]["kind"], "deblock");
    assert_eq!(output_ending(&upscale_1x).0, "_video_1x");

    // 2b) At 1x Upscale, an uninstalled SR model is not required, while empty 1x work is refused.
    {
        let mut catalog = lock(&state.catalog).unwrap();
        let entry = catalog
            .models
            .iter_mut()
            .find(|m| m.model_id == "span_photo_x4")
            .unwrap();
        entry.installed = false;
        entry.installed_path = None;
    }
    assert!(resolve_model_selection(&state, &upscale_1x).is_ok());
    let mut empty_1x = upscale_1x.clone();
    empty_1x.fix_stages.clear();
    empty_1x.deflicker = false;
    empty_1x.video_interpolation = "off".into();
    empty_1x.video_clean_audio = false;
    assert!(validate_start_input(&empty_1x, true).is_err());

    // 2c) Temporal engine at Match 1x scale also skips the video model and requires other work.
    let mut temporal_1x_empty = empty_1x.clone();
    temporal_1x_empty.video_model_id = "seedvr2_3b".into();
    temporal_1x_empty.video_target_resolution = 0;
    assert!(validate_start_input(&temporal_1x_empty, true).is_err());

    // 3) Temporal SeedVR2 rejects video_task == "denoise" and rejects fix_stages.
    let mut bad_restore = restore_input.clone();
    bad_restore.video_model_id = "seedvr2_3b".into();
    bad_restore.fix_stages.clear();
    assert!(resolve_model_selection(&state, &bad_restore).is_err());

    let mut bad_fixes = upscale_1x.clone();
    bad_fixes.video_model_id = "seedvr2_3b".into();
    assert!(resolve_model_selection(&state, &bad_fixes).is_err());

    // 4) Video disk check uses 1x for video Restore rather than 4x.
    let big_video = crate::types::MediaItem {
        id: "vid".into(),
        path: "/in/clip.mp4".into(),
        name: "clip.mp4".into(),
        kind: "video".into(),
        width: 1920,
        height: 1080,
        frame_count: 10,
        fps: 24.0,
        image_sequence: false,
        beside_folder: None,
        sequence_fps: None,
        duration_seconds: 0.4,
        preview_data_url: String::new(),
        thumbnail_data_url: String::new(),
        probe_status: "ready".into(),
        hdr_format: String::new(),
        has_audio: true,
        field_order: String::new(),
        repair_marks: 0,
        repair_rev: 0,
        remove_marks: 0,
        remove_rev: 0,
        step_areas: Default::default(),
        own_settings: None,
        scan: None,
        skip_reason: None,
        source_format: None,
        bits: None,
        raw_cfa: None,
        fits: None,
        remove_generative: None,
        proxy: None,
        probe_error_code: None,
        repair_found: 0,
        audio_warning: String::new(),
        error: String::new(),
        selected: true,
    };
    let folder = Path::new("/Users/a/Desktop");
    crate::disk_room::set_test_volume(Some(crate::disk_room::Volume {
        free: 9_000_000_000,
        total: 500_000_000_000,
        system: true,
    }));
    // 1x restore passes while 4x upscale requires 16x pixel workspace.
    assert!(refuse_when_disk_is_short(&restore_input, &selection, &big_video, folder).is_ok());
    crate::disk_room::set_test_volume(None);

    // 5) Recipe validation accepts video Restore and video Fix-first recipes.
    let video_restore_recipe: Recipe = serde_json::from_value(serde_json::json!({
        "id": "vr",
        "name": "Video Restore",
        "task": "video",
        "video_task": "denoise",
        "model_id": "scunet_color_real_psnr",
        "video_model_id": "frame_by_frame",
        "output_scale": 1,
        "tile_size": 256,
        "halo": 16,
        "precision": "fp32",
        "safe_memory": true,
        "fixes": ["jpeg"],
        "stages": [
            {"kind": "deblock", "model_id": "fbcnn_color", "role": "fix", "fix": "jpeg"},
            {"kind": "restore", "model_id": "scunet_color_real_psnr", "role": "primary"}
        ]
    }))
    .unwrap();
    assert!(validate_recipe_stages(&video_restore_recipe).is_ok());

    // 6) No-chip video Restore runs only video/audio options and rejects when nothing is on.
    let mut no_chip_restore = input("video");
    no_chip_restore.video_task = "denoise".into();
    no_chip_restore.model_id.clear();
    no_chip_restore.fix_stages.clear();
    no_chip_restore.output_scale = 1;
    no_chip_restore.deflicker = false;
    no_chip_restore.video_interpolation = "off".into();
    no_chip_restore.video_clean_audio = false;
    assert!(validate_start_input(&no_chip_restore, true).is_err());

    no_chip_restore.deflicker = true;
    assert!(validate_start_input(&no_chip_restore, true).is_ok());
    let no_chip_selection = resolve_model_selection(&state, &no_chip_restore).unwrap();
    let no_chip_msg = build_job_message(
        "vid-restore-deflicker",
        &video_media(),
        Path::new("/output/clip_video_restored.mp4"),
        Path::new("/app-owned/work"),
        &no_chip_restore,
        &no_chip_selection,
    )
    .unwrap();
    assert_eq!(no_chip_msg["data"]["model_path"], "");
    assert_eq!(no_chip_msg["data"]["output_scale"], 1);
    assert_eq!(no_chip_msg["data"]["stages"], serde_json::json!([]));
    assert_eq!(no_chip_msg["data"]["deflicker"], true);
}

#[test]
fn ungranted_paths_are_refused_for_every_path_taking_command() {
    let dir = tempfile::tempdir().unwrap();
    let paths = AppPaths::under(&dir.path().join("app"));
    fs::create_dir_all(&paths.next_root).unwrap();
    fs::create_dir_all(&paths.model_root).unwrap();
    fs::create_dir_all(&paths.work_root).unwrap();
    fs::create_dir_all(&paths.default_output).unwrap();

    let ungranted_dir = dir.path().join("ungranted_dir");
    let ungranted_img = dir.path().join("ungranted.png");
    let ungranted_vid = dir.path().join("ungranted.mp4");
    let ungranted_model = dir.path().join("ungranted.safetensors");
    let ungranted_export = dir.path().join("ungranted_bench.json");
    let ungranted_exe = dir.path().join("ungranted_tool");
    fs::create_dir_all(&ungranted_dir).unwrap();
    fs::write(&ungranted_img, b"img").unwrap();
    fs::write(&ungranted_vid, b"vid").unwrap();
    fs::write(&ungranted_model, b"model").unwrap();
    fs::write(&ungranted_exe, b"bin").unwrap();

    let (state, trial_ids) = trial_state(dir.path(), 2, upscaler);
    lock(&state.capabilities).unwrap().system_ram_total = 8 << 30;
    lock(&state.runtime).unwrap().worker = "ready".into();
    *lock(&state.latest_benchmark).unwrap() = Some(
        serde_json::from_value(json!({
            "workload_version": "localsr-benchmark-v1",
            "backend": "cpu",
            "device": "cpu",
            "model_id": "span_photo_x4",
            "model_name": "Quick",
            "scale": 4,
            "input_width": 128,
            "input_height": 128,
            "warmup_count": 1,
            "measured_frame_count": 5,
            "median_inference_ms": 40.0,
            "p95_inference_ms": 48.0,
            "end_to_end_fps": 25.0,
            "processed_megapixels_per_second": 0.4,
            "total_elapsed_seconds": 0.2,
            "peak_memory_bytes": null,
            "score": 409.6
        }))
        .unwrap(),
    );

    // Prepare an ungranted video row in DB and an edit bundle so start_edit / video comparison
    // reach the path grant checks.
    let edit_model = crate::editing::catalog(&state.paths)
        .unwrap()
        .into_iter()
        .next()
        .unwrap();
    let edit_bundle_dir = state.paths.model_root.join(&edit_model.family);
    fs::create_dir_all(&edit_bundle_dir).unwrap();
    for file in &edit_model.files {
        let handle = fs::File::create(edit_bundle_dir.join(&file.filename)).unwrap();
        handle.set_sparse_len(file.size_bytes).unwrap();
    }
    *lock(&state.engine).unwrap() = Some(crate::types::EngineInfo {
        protocol_version: 1,
        minimum_protocol_version: 1,
        engine_id: "test".into(),
        engine_version: "1".into(),
        features: vec!["image_edit".into()],
        model_formats: vec![],
        video_engines: vec![],
    });
    lock(&state.capabilities)
        .unwrap()
        .devices
        .push(crate::types::DeviceInfo {
            id: "mps".into(),
            device_type: "mps".into(),
            name: "Apple GPU".into(),
            ..Default::default()
        });
    let edit_runtime_file = dir.path().join("sd-cli");
    fs::write(&edit_runtime_file, b"rt").unwrap();
    *lock(&state.edit_runtime).unwrap() = edit_runtime_file.to_string_lossy().into_owned();

    {
        let db = lock(&state.database).unwrap();
        db.insert_media(
            "ungranted-vid",
            ungranted_vid.to_str().unwrap(),
            "u.mp4",
            "video",
        )
        .unwrap();
    }

    let app = tauri::test::mock_app();
    let state = Arc::new(state);
    app.manage(state.clone());

    let catalog_model_id = lock(&state.catalog).unwrap().models[0].model_id.clone();
    let ungranted_original = vec![crate::compare::ComparePick::Original {
        media_id: "ungranted-vid".into(),
    }];
    let compare_generation = {
        let database = lock(&state.database).unwrap();
        let mut runtime = lock(&state.runtime).unwrap();
        crate::compare::plan(&database, &mut runtime.compare, &ungranted_original).unwrap();
        runtime.compare.generation
    };

    type Case = (&'static str, AppResult<()>);
    let cases: Vec<Case> = vec![
        (
            "scan_media_folder",
            scan_media_folder_checked(&state, &ungranted_dir.to_string_lossy()).map(drop),
        ),
        (
            "add_media",
            add_media_checked(
                &state,
                vec![ungranted_img.to_string_lossy().into_owned()],
                false,
            )
            .map(drop),
        ),
        (
            "save_settings(output_directory)",
            save_settings_checked(
                &state,
                UiSettings {
                    output_directory: ungranted_dir.to_string_lossy().into_owned(),
                    ..UiSettings::default()
                },
            ),
        ),
        (
            "save_settings(custom_model_path)",
            save_settings_checked(
                &state,
                UiSettings {
                    custom_model_path: ungranted_model.to_string_lossy().into_owned(),
                    ..UiSettings::default()
                },
            ),
        ),
        (
            "save_settings(external_ffmpeg_path)",
            save_settings_checked(
                &state,
                UiSettings {
                    external_ffmpeg_path: ungranted_exe.to_string_lossy().into_owned(),
                    ..UiSettings::default()
                },
            ),
        ),
        (
            "save_recipe(custom_model_path)",
            save_recipe_checked(
                &state,
                Recipe {
                    custom_model_path: ungranted_model.to_string_lossy().into_owned(),
                    ..recipe_named("r")
                },
            ),
        ),
        (
            "start_jobs(output_directory)",
            start_jobs_checked(
                &state,
                StartBatchInput {
                    model_id: trial_ids[0].clone(),
                    output_directory: ungranted_dir.to_string_lossy().into_owned(),
                    ..input("upscale")
                },
            ),
        ),
        (
            "start_jobs(custom_model_path)",
            start_jobs_checked(
                &state,
                StartBatchInput {
                    model_id: "__custom__".into(),
                    custom_model_path: ungranted_model.to_string_lossy().into_owned(),
                    ..input("upscale")
                },
            ),
        ),
        (
            "start_jobs(external_ffmpeg_path)",
            start_jobs_checked(
                &state,
                StartBatchInput {
                    model_id: trial_ids[0].clone(),
                    external_ffmpeg_path: ungranted_exe.to_string_lossy().into_owned(),
                    ..input("upscale")
                },
            ),
        ),
        (
            "start_edit(output_directory)",
            start_edit_checked(
                &state,
                crate::editing::StartEditInput {
                    then_upscale: false,
                    then_scale: None,
                    media_id: "media".into(),
                    media_ids: Vec::new(),
                    launch_ids: Vec::new(),
                    model_id: edit_model.model_id.clone(),
                    prompt: "Brighten".into(),
                    runtime_path: String::new(),
                    device: "mps".into(),
                    max_dimension: 512,
                    steps: 20,
                    seed: 1,
                    accepted_terms: true,
                    output_directory: ungranted_dir.to_string_lossy().into_owned(),
                    ask_output_directory: None,
                    edit_text_encoder: "auto".into(),
                    edit_vae: "auto".into(),
                    edit_vram_limit_mb: None,
                    edit_allow_any_size: None,
                    edit_allow_over_minimum: None,
                    speed: "full".into(),
                    reference_ids: Vec::new(),
                    expand: None,
                    user_loras: Vec::new(),
                },
            ),
        ),
        (
            "start_edit(runtime_path)",
            start_edit_checked(
                &state,
                crate::editing::StartEditInput {
                    then_upscale: false,
                    then_scale: None,
                    media_id: "media".into(),
                    media_ids: Vec::new(),
                    launch_ids: Vec::new(),
                    model_id: edit_model.model_id.clone(),
                    prompt: "Brighten".into(),
                    runtime_path: ungranted_exe.to_string_lossy().into_owned(),
                    device: "mps".into(),
                    max_dimension: 512,
                    steps: 20,
                    seed: 1,
                    accepted_terms: true,
                    output_directory: String::new(),
                    ask_output_directory: None,
                    edit_text_encoder: "auto".into(),
                    edit_vae: "auto".into(),
                    edit_vram_limit_mb: None,
                    edit_allow_any_size: None,
                    edit_allow_over_minimum: None,
                    speed: "full".into(),
                    reference_ids: Vec::new(),
                    expand: None,
                    user_loras: Vec::new(),
                },
            ),
        ),
        (
            "start_model_trials(output_directory)",
            admit_model_trials(
                &state,
                "media",
                &trial_ids,
                &StartBatchInput {
                    model_id: trial_ids[0].clone(),
                    output_directory: ungranted_dir.to_string_lossy().into_owned(),
                    ..input("upscale")
                },
            )
            .map(drop),
        ),
        (
            "start_model_trials(external_ffmpeg_path)",
            admit_model_trials(
                &state,
                "media",
                &trial_ids,
                &StartBatchInput {
                    model_id: trial_ids[0].clone(),
                    external_ffmpeg_path: ungranted_exe.to_string_lossy().into_owned(),
                    ..input("upscale")
                },
            )
            .map(drop),
        ),
        (
            "estimate_model_trials(output_directory)",
            estimate_model_trials(
                app.state(),
                "media".into(),
                trial_ids.clone(),
                StartBatchInput {
                    model_id: trial_ids[0].clone(),
                    output_directory: ungranted_dir.to_string_lossy().into_owned(),
                    ..input("upscale")
                },
            )
            .map(drop),
        ),
        (
            "estimate_model_trials(custom_model_path)",
            estimate_model_trials(
                app.state(),
                "media".into(),
                trial_ids.clone(),
                StartBatchInput {
                    model_id: "__custom__".into(),
                    custom_model_path: ungranted_model.to_string_lossy().into_owned(),
                    ..input("upscale")
                },
            )
            .map(drop),
        ),
        (
            "export_benchmark",
            export_benchmark(app.state(), ungranted_export.to_string_lossy().into_owned()),
        ),
        (
            "probe_path",
            probe_path_checked(&state, &ungranted_img.to_string_lossy()).map(drop),
        ),
        (
            "import_catalog_model",
            import_catalog_model_checked(
                &state,
                &catalog_model_id,
                &ungranted_model.to_string_lossy(),
                true,
            ),
        ),
        (
            "open_result",
            open_result(app.state(), ungranted_img.to_string_lossy().into_owned()),
        ),
        (
            "reveal_result",
            reveal_result(app.state(), ungranted_img.to_string_lossy().into_owned()),
        ),
        (
            "use_result_as_input",
            add_result_as_input(&state, &ungranted_img.to_string_lossy()).map(drop),
        ),
        (
            "prepare_output_directory",
            prepare_output_directory(&state, &ungranted_dir.to_string_lossy()).map(drop),
        ),
        (
            "prepare_video_comparison",
            resolve_video_comparison_inputs(&state, "ungranted-vid", None).map(drop),
        ),
        (
            "request_compare",
            request_compare_checked(&state, &ungranted_original).map(drop),
        ),
        (
            "request_compare_regions",
            request_compare_regions_checked(&state, compare_generation, &[None]),
        ),
    ];

    for (name, outcome) in cases {
        assert!(
            outcome.is_err(),
            "{name} unexpectedly accepted ungranted path"
        );
    }

    // open_output_directory refuses an ungranted settings.output_directory as well.
    lock(&state.settings).unwrap().output_directory = ungranted_dir.to_string_lossy().into_owned();
    assert!(open_output_directory(app.state()).is_err());

    assert!(!ungranted_export.exists());
}

#[test]
fn parent_traversal_and_symlink_escape_are_refused_by_commands() {
    let dir = tempfile::tempdir().unwrap();
    let state = Arc::new(AppState::from_paths(AppPaths::under(&dir.path().join("app"))).unwrap());
    let app = tauri::test::mock_app();
    app.manage(state.clone());

    let granted = dir.path().join("granted");
    let outside = dir.path().join("outside");
    fs::create_dir_all(&granted).unwrap();
    fs::create_dir_all(&outside).unwrap();
    let secret_img = outside.join("secret.png");
    let secret_model = outside.join("secret.safetensors");
    fs::write(&secret_img, b"img").unwrap();
    fs::write(&secret_model, b"model").unwrap();

    state.grants.grant_media_folder(&granted);
    state.grants.grant_output_folder(&granted);

    // `..` escape attempts.
    assert!(add_media_checked(
        &state,
        vec![granted
            .join("..")
            .join("outside")
            .join("secret.png")
            .to_string_lossy()
            .into_owned()],
        false,
    )
    .is_err());
    assert!(scan_media_folder_checked(
        &state,
        &granted.join("..").join("outside").to_string_lossy(),
    )
    .is_err());
    assert!(save_settings_checked(
        &state,
        UiSettings {
            output_directory: granted
                .join("new_sub")
                .join("..")
                .join("..")
                .join("outside")
                .to_string_lossy()
                .into_owned(),
            ..UiSettings::default()
        },
    )
    .is_err());

    #[cfg(unix)]
    {
        use std::os::unix::fs::symlink;
        let escaped_img = granted.join("escape.png");
        let escaped_dir = granted.join("escape_dir");
        symlink(&secret_img, &escaped_img).unwrap();
        symlink(&outside, &escaped_dir).unwrap();

        assert!(add_media_checked(
            &state,
            vec![escaped_img.to_string_lossy().into_owned()],
            false,
        )
        .is_err());
        assert!(save_settings_checked(
            &state,
            UiSettings {
                output_directory: escaped_dir.join("child").to_string_lossy().into_owned(),
                ..UiSettings::default()
            },
        )
        .is_err());
        // export_benchmark refuses symlink destination outside export grant.
        let export_target = granted.join("export.json");
        state.grants.grant_export_file(&export_target);
        let escape_export = granted.join("escape_export.json");
        symlink(outside.join("escape.json"), &escape_export).unwrap();
        assert!(
            export_benchmark(app.state(), escape_export.to_string_lossy().into_owned(),).is_err()
        );
    }
}

#[test]
fn persisted_grants_survive_restart_and_removal_drops_them() {
    let dir = tempfile::tempdir().unwrap();
    let paths = AppPaths::under(&dir.path().join("app"));
    let photo1 = dir.path().join("photo1.png");
    let photo2 = dir.path().join("photo2.png");
    let out_dir1 = dir.path().join("out1");
    let out_dir2 = dir.path().join("out2");
    let model1 = dir.path().join("model1.safetensors");
    let model2 = dir.path().join("model2.safetensors");
    fs::write(&photo1, b"p1").unwrap();
    fs::write(&photo2, b"p2").unwrap();
    fs::create_dir_all(&out_dir1).unwrap();
    fs::create_dir_all(&out_dir2).unwrap();
    fs::write(&model1, b"m1").unwrap();
    fs::write(&model2, b"m2").unwrap();

    // First session: grant and persist media, output directory, custom model, and recipe model.
    {
        let state = AppState::from_paths(paths.clone()).unwrap();

        state.grants.grant_media_files(&[&photo1, &photo2]);
        add_media_checked(
            &state,
            vec![
                photo1.to_string_lossy().into_owned(),
                photo2.to_string_lossy().into_owned(),
            ],
            false,
        )
        .unwrap();

        state.grants.grant_output_folder(&out_dir1);
        state.grants.grant_model_file(&model1);
        save_settings_checked(
            &state,
            UiSettings {
                output_directory: out_dir1.to_string_lossy().into_owned(),
                custom_model_path: model1.to_string_lossy().into_owned(),
                ..UiSettings::default()
            },
        )
        .unwrap();

        state.grants.grant_model_file(&model2);
        save_recipe_checked(
            &state,
            Recipe {
                custom_model_path: model2.to_string_lossy().into_owned(),
                ..recipe_named("r-model2")
            },
        )
        .unwrap();
    }

    // Restart: new AppState from disk must inherit persisted grants.
    let restarted = AppState::from_paths(paths.clone()).unwrap();

    assert!(restarted.grants.check_media_input(&photo1).is_ok());
    assert!(restarted.grants.check_media_input(&photo2).is_ok());
    assert!(restarted.grants.check_output_folder(&out_dir1).is_ok());
    assert!(restarted.grants.check_model_file(&model1).is_ok());
    assert!(restarted.grants.check_model_file(&model2).is_ok());

    // Removing photo1 drops photo1's grant while keeping photo2.
    let photo1_id = lock(&restarted.database)
        .unwrap()
        .list_media()
        .unwrap()
        .into_iter()
        .find(|m| m.path == fs::canonicalize(&photo1).unwrap().to_string_lossy())
        .unwrap()
        .id;
    remove_media_checked(&restarted, &photo1_id).unwrap();
    assert!(restarted.grants.check_media_input(&photo1).is_err());
    assert!(restarted.grants.check_media_input(&photo2).is_ok());

    // Changing output_directory and clearing custom_model_path drops old grants.
    restarted.grants.grant_output_folder(&out_dir2);
    save_settings_checked(
        &restarted,
        UiSettings {
            output_directory: out_dir2.to_string_lossy().into_owned(),
            custom_model_path: String::new(),
            ..UiSettings::default()
        },
    )
    .unwrap();
    assert!(restarted.grants.check_output_folder(&out_dir1).is_err());
    assert!(restarted.grants.check_output_folder(&out_dir2).is_ok());
    assert!(restarted.grants.check_model_file(&model1).is_err());
    // model2 is still referenced by the recipe.
    assert!(restarted.grants.check_model_file(&model2).is_ok());

    // Deleting the recipe drops model2's grant.
    delete_recipe_checked(&restarted, "r-model2").unwrap();
    assert!(restarted.grants.check_model_file(&model2).is_err());

    // clear_media drops photo2's grant.
    clear_media_checked(&restarted).unwrap();
    assert!(restarted.grants.check_media_input(&photo2).is_err());

    // Restart again: none of the removed items come back.
    drop(restarted);
    let after_removal = AppState::from_paths(paths).unwrap();
    assert!(after_removal.grants.check_media_input(&photo1).is_err());
    assert!(after_removal.grants.check_media_input(&photo2).is_err());
    assert!(after_removal.grants.check_output_folder(&out_dir1).is_err());
    assert!(after_removal.grants.check_model_file(&model1).is_err());
    assert!(after_removal.grants.check_model_file(&model2).is_err());
    assert!(after_removal.grants.check_output_folder(&out_dir2).is_ok());
}

fn test_png_header(width: u32, height: u32) -> Vec<u8> {
    let mut bytes = Vec::with_capacity(33);
    bytes.extend_from_slice(b"\x89PNG\r\n\x1a\n");
    bytes.extend_from_slice(&13u32.to_be_bytes());
    bytes.extend_from_slice(b"IHDR");
    bytes.extend_from_slice(&width.to_be_bytes());
    bytes.extend_from_slice(&height.to_be_bytes());
    bytes.extend_from_slice(&[8, 2, 0, 0, 0]);
    bytes.extend_from_slice(&[0u8; 4]);
    bytes
}

/// Mirrors `App.svelte`'s `addDroppedMedia`: probe every dropped path with `add_folder`
/// first and fall back to `add_media` only on the frontend's accepted error substrings.
fn drop_paths_folder_first(state: &AppState, paths: &[PathBuf]) -> AppResult<Vec<AddFolderReply>> {
    let mut replies = Vec::new();
    let mut file_paths = Vec::new();
    for path in paths {
        let text_path = path.to_string_lossy().into_owned();
        match add_folder_checked(state, &text_path, false) {
            Ok((reply, _)) => replies.push(reply),
            Err(error) => {
                let text = error.to_string().to_ascii_lowercase();
                if text.contains("not a directory")
                    || text.contains("unknown command")
                    || text.contains("not allowed")
                {
                    file_paths.push(text_path);
                } else {
                    return Err(error);
                }
            }
        }
    }
    if !file_paths.is_empty() {
        add_media_checked(state, file_paths, false)?;
    }
    Ok(replies)
}

#[test]
fn host_flows_for_drop_launch_folder_import_and_result_reuse_work_end_to_end() {
    let dir = tempfile::tempdir().unwrap();
    let dir_root = std::fs::canonicalize(dir.path()).unwrap();
    let paths = AppPaths::under(&dir_root.as_path().join("app"));
    let state = AppState::from_paths(paths).unwrap();

    // 1. Native drag and drop exercises the frontend's folder-first sequence:
    //    single JPEG, single video, mixed file + folder, ungranted sibling refusal,
    //    and unsupported file validation.
    let dropped_jpeg = dir_root.as_path().join("dropped.jpg");
    let dropped_video = dir_root.as_path().join("dropped_clip.mp4");
    let ungranted_sibling = dir_root.as_path().join("sibling.jpg");
    let dropped_unsupported = dir_root.as_path().join("notes.txt");
    let dropped_file = dir_root.as_path().join("dropped.png");
    let dropped_folder = dir_root.as_path().join("dropped_folder");
    fs::create_dir_all(&dropped_folder).unwrap();
    let inside_dropped = dropped_folder.join("clip.mp4");
    fs::write(&dropped_jpeg, b"jpg").unwrap();
    fs::write(&dropped_video, b"vid").unwrap();
    fs::write(&ungranted_sibling, b"secret").unwrap();
    fs::write(&dropped_unsupported, b"plain text").unwrap();
    fs::write(&dropped_file, b"img").unwrap();
    fs::write(&inside_dropped, b"vid").unwrap();

    // Single granted JPEG drop.
    state
        .grants
        .grant_dropped_media(std::slice::from_ref(&dropped_jpeg));
    let jpeg_folder_err = add_folder_checked(&state, &dropped_jpeg.to_string_lossy(), false)
        .expect_err("a dropped JPEG is not a folder");
    assert_eq!(
        jpeg_folder_err.to_string(),
        "selected path is not a directory"
    );
    drop_paths_folder_first(&state, std::slice::from_ref(&dropped_jpeg)).unwrap();

    // Single granted video drop.
    state
        .grants
        .grant_dropped_media(std::slice::from_ref(&dropped_video));
    let video_folder_err = add_folder_checked(&state, &dropped_video.to_string_lossy(), false)
        .expect_err("a dropped video is not a folder");
    assert_eq!(
        video_folder_err.to_string(),
        "selected path is not a directory"
    );
    drop_paths_folder_first(&state, std::slice::from_ref(&dropped_video)).unwrap();

    // Mixed drop (file + folder).
    state
        .grants
        .grant_dropped_media(&[dropped_file.clone(), dropped_folder.clone()]);
    let mixed_replies =
        drop_paths_folder_first(&state, &[dropped_file.clone(), dropped_folder.clone()]).unwrap();
    assert_eq!(mixed_replies.len(), 1);
    assert!(matches!(
        &mixed_replies[0],
        AddFolderReply::Added(added) if added.mode == "photos" && added.media_ids.len() == 1
    ));

    let media_paths: std::collections::HashSet<String> = lock(&state.database)
        .unwrap()
        .list_media()
        .unwrap()
        .into_iter()
        .map(|item| item.path)
        .collect();
    for expected in [
        &dropped_jpeg,
        &dropped_video,
        &dropped_file,
        &inside_dropped,
    ] {
        let canonical = fs::canonicalize(expected)
            .unwrap()
            .to_string_lossy()
            .into_owned();
        assert!(
            media_paths.contains(&canonical),
            "expected dropped media {canonical} to be added"
        );
    }

    // Ungranted sibling in the same directory must stay inaccessible (media refusal, not
    // "selected path is not a directory").
    let sibling_err = add_folder_checked(&state, &ungranted_sibling.to_string_lossy(), false)
        .expect_err("ungranted sibling must be refused");
    assert!(
        !sibling_err
            .to_string()
            .to_ascii_lowercase()
            .contains("not a directory"),
        "ungranted sibling must not produce a not-a-directory fallback: {sibling_err}"
    );
    assert!(drop_paths_folder_first(&state, std::slice::from_ref(&ungranted_sibling)).is_err());
    assert!(add_media_checked(
        &state,
        vec![ungranted_sibling.to_string_lossy().into_owned()],
        false
    )
    .is_err());
    assert!(state.grants.check_media_input(&ungranted_sibling).is_err());

    // An unsupported granted file still hits add_media's format validation.
    state
        .grants
        .grant_dropped_media(std::slice::from_ref(&dropped_unsupported));
    assert_eq!(
        add_folder_checked(&state, &dropped_unsupported.to_string_lossy(), false)
            .unwrap_err()
            .to_string(),
        "selected path is not a directory"
    );
    assert!(drop_paths_folder_first(&state, std::slice::from_ref(&dropped_unsupported)).is_err());

    // Dropped folder with eight numbered frames: answer Photos and save the returned
    // LocalSR Results directory in folder-output mode.
    let dropped_frames = dir_root.as_path().join("dropped_frames");
    fs::create_dir_all(&dropped_frames).unwrap();
    for i in 1..=8u32 {
        fs::write(
            dropped_frames.join(format!("frame_{i:04}.png")),
            test_png_header(320, 240),
        )
        .unwrap();
    }
    state
        .grants
        .grant_dropped_media(std::slice::from_ref(&dropped_frames));
    let frame_replies =
        drop_paths_folder_first(&state, std::slice::from_ref(&dropped_frames)).unwrap();
    assert_eq!(frame_replies.len(), 1);
    let question_folder = match &frame_replies[0] {
        AddFolderReply::Question {
            question,
            count,
            folder,
            ..
        } => {
            assert_eq!(*question, "sequence");
            assert_eq!(*count, 8);
            folder.clone()
        }
        other => panic!("expected sequence question for 8 numbered frames, got {other:?}"),
    };
    let (photos_added, _) =
        add_folder_as_checked(&state, &question_folder, "photos", false, false).unwrap();
    assert_eq!(photos_added.mode, "photos");
    assert_eq!(photos_added.media_ids.len(), 8);
    let results_dir = photos_added
        .output_directory
        .expect("folder-output mode should return LocalSR Results");
    assert_eq!(
        PathBuf::from(&results_dir),
        dropped_frames.join("LocalSR Results")
    );
    save_settings_checked(
        &state,
        UiSettings {
            output_directory: results_dir.clone(),
            batch_mode: true,
            ..UiSettings::default()
        },
    )
    .unwrap();
    assert!(prepare_output_directory(&state, &results_dir).is_ok());

    // A LocalSR Results symlink escaping the dropped folder must stay refused.
    #[cfg(unix)]
    {
        let escaped_drop = dir_root.as_path().join("escaped_drop");
        let outside_dir = dir_root.as_path().join("outside_results");
        fs::create_dir_all(&escaped_drop).unwrap();
        fs::create_dir_all(&outside_dir).unwrap();
        for i in 1..=8u32 {
            fs::write(
                escaped_drop.join(format!("shot_{i:04}.png")),
                test_png_header(320, 240),
            )
            .unwrap();
        }
        let escaping_results = escaped_drop.join("LocalSR Results");
        std::os::unix::fs::symlink(&outside_dir, &escaping_results).unwrap();

        state
            .grants
            .grant_dropped_media(std::slice::from_ref(&escaped_drop));
        let (escaped_added, _) = add_folder_as_checked(
            &state,
            &escaped_drop.to_string_lossy(),
            "photos",
            false,
            false,
        )
        .unwrap();
        let escaped_out = escaped_added
            .output_directory
            .expect("folder-output mode returns the LocalSR Results path");
        assert!(save_settings_checked(
            &state,
            UiSettings {
                output_directory: escaped_out,
                batch_mode: true,
                ..UiSettings::default()
            },
        )
        .is_err());
        assert!(state.grants.check_output_folder(&escaping_results).is_err());
        assert!(state.grants.check_output_folder(&outside_dir).is_err());
    }

    // 2. Open With / launch intent files.
    let opened_file = dir_root.as_path().join("opened.jpg");
    fs::write(&opened_file, b"jpg").unwrap();
    state
        .grants
        .grant_launch_files(&[opened_file.to_string_lossy().into_owned()]);
    add_media_checked(
        &state,
        vec![opened_file.to_string_lossy().into_owned()],
        false,
    )
    .unwrap();

    // 3. Add Folder flow (scan + add + LocalSR Results output folder).
    let scan_dir = dir_root.as_path().join("album");
    fs::create_dir_all(&scan_dir).unwrap();
    let album_photo = scan_dir.join("a.png");
    fs::write(&album_photo, b"album").unwrap();
    state.grants.grant_media_folder(&scan_dir);
    state
        .grants
        .grant_output_folder(&scan_dir.join("LocalSR Results"));
    let scanned = scan_media_folder_checked(&state, &scan_dir.to_string_lossy()).unwrap();
    assert_eq!(scanned.len(), 1);
    add_media_checked(&state, scanned, false).unwrap();
    save_settings_checked(
        &state,
        UiSettings {
            output_directory: scan_dir
                .join("LocalSR Results")
                .to_string_lossy()
                .into_owned(),
            ..UiSettings::default()
        },
    )
    .unwrap();
    assert!(
        prepare_output_directory(&state, &scan_dir.join("LocalSR Results").to_string_lossy(),)
            .is_ok()
    );

    // 4. App-owned completed output: use_result_as_input grants it and persists across restart.
    let output_file = scan_dir.join("LocalSR Results").join("a_upscaled_4x.png");
    fs::write(&output_file, b"upscaled").unwrap();
    let media_id = lock(&state.database)
        .unwrap()
        .list_media()
        .unwrap()
        .into_iter()
        .find(|m| m.path == fs::canonicalize(&album_photo).unwrap().to_string_lossy())
        .unwrap()
        .id;
    {
        let db = lock(&state.database).unwrap();
        db.insert_job("job-done", &media_id, "{}").unwrap();
        db.finish_job("job-done", "completed", &output_file.to_string_lossy(), "")
            .unwrap();
    }
    let (new_input_id, _) = add_result_as_input(&state, &output_file.to_string_lossy()).unwrap();
    assert!(!new_input_id.is_empty());
    assert!(state.grants.check_media_input(&output_file).is_ok());

    // 5. Compare works for granted media and completed outputs.
    let mut runtime = lock(&state.runtime).unwrap();
    let database = lock(&state.database).unwrap();
    assert!(crate::compare::plan(
        &database,
        &mut runtime.compare,
        &[
            crate::compare::ComparePick::Original {
                media_id: media_id.clone(),
            },
            crate::compare::ComparePick::Output {
                media_id,
                job_id: "job-done".into(),
            },
        ],
    )
    .is_ok());
}

#[cfg(unix)]
#[test]
fn compare_refuses_an_original_that_is_ungranted_or_became_a_link() {
    let directory = tempfile::tempdir().unwrap();
    let root = fs::canonicalize(directory.path()).unwrap();
    let state = AppState::from_paths(AppPaths::under(&root.join("app"))).unwrap();
    let photo = root.join("photo.png");
    let stranger = root.join("stranger.png");
    let private = root.join("private.png");
    for file in [&photo, &stranger, &private] {
        fs::write(file, b"png").unwrap();
    }
    state.grants.grant_media_file(&photo);
    *lock(&state.engine).unwrap() = Some(crate::types::EngineInfo {
        protocol_version: 1,
        minimum_protocol_version: 1,
        engine_id: "test".into(),
        engine_version: "1".into(),
        features: vec!["compare_regions".into()],
        model_formats: vec![],
        video_engines: vec![],
    });
    {
        let database = lock(&state.database).unwrap();
        database
            .insert_media("m", photo.to_str().unwrap(), "photo.png", "image")
            .unwrap();
        database
            .insert_media("s", stranger.to_str().unwrap(), "stranger.png", "image")
            .unwrap();
    }
    let original = |id: &str| crate::compare::ComparePick::Original {
        media_id: id.into(),
    };

    // Never granted: refused before anything is planned or sent.
    let error = request_compare_checked(&state, &[original("s")]).unwrap_err();
    assert!(error.to_string().contains("dialog"), "{error}");
    assert!(lock(&state.runtime).unwrap().compare.slots.is_empty());

    // Granted, then swapped for a link to a file nobody granted.
    let returned_generation = request_compare_checked(&state, &[original("m")]).unwrap();
    let generation = lock(&state.runtime).unwrap().compare.generation;
    assert_eq!(returned_generation, generation);
    assert!(returned_generation > 0);
    fs::remove_file(&photo).unwrap();
    std::os::unix::fs::symlink(&private, &photo).unwrap();
    assert!(request_compare_regions_checked(&state, generation, &[None]).is_err());
    assert!(request_compare_checked(&state, &[original("m")]).is_err());
    assert_eq!(lock(&state.runtime).unwrap().compare.generation, generation);
}

#[cfg(unix)]
#[test]
fn a_result_below_a_folder_that_became_a_link_is_refused() {
    let directory = tempfile::tempdir().unwrap();
    let root = fs::canonicalize(directory.path()).unwrap();
    let state = AppState::from_paths(AppPaths::under(&root.join("app"))).unwrap();
    let app = tauri::test::mock_app();
    let state = Arc::new(state);
    app.manage(state.clone());
    let folder = root.join("out");
    let output = folder.join("result.png");
    fs::create_dir_all(&folder).unwrap();
    fs::write(&output, b"result").unwrap();
    let recorded = output.to_string_lossy().into_owned();
    {
        let database = lock(&state.database).unwrap();
        database
            .insert_media("m", "/in/photo.png", "photo.png", "image")
            .unwrap();
        database.insert_job("j", "m", "{}").unwrap();
        database
            .finish_job("j", "completed", &recorded, "")
            .unwrap();
    }
    lock(&state.runtime).unwrap().last_output_path = recorded.clone();
    assert!(authorized_result(&state, &recorded).is_ok());

    // The folder is moved away and a link to a private folder takes its place.
    let elsewhere = root.join("private");
    fs::create_dir_all(&elsewhere).unwrap();
    fs::write(elsewhere.join("result.png"), b"private").unwrap();
    fs::rename(&folder, root.join("moved")).unwrap();
    std::os::unix::fs::symlink(&elsewhere, &folder).unwrap();

    assert!(open_result(app.state(), recorded.clone()).is_err());
    assert!(reveal_result(app.state(), recorded.clone()).is_err());
    assert!(add_result_as_input(&state, &recorded).is_err());
    assert!(probe_path_checked(&state, &recorded).is_err());
    assert_eq!(
        lock(&state.database).unwrap().list_media().unwrap().len(),
        1
    );
    assert!(state
        .grants
        .check_media_input(&elsewhere.join("result.png"))
        .is_err());
}

#[cfg(unix)]
#[test]
fn a_result_that_became_a_second_name_for_another_file_is_refused() {
    let directory = tempfile::tempdir().unwrap();
    let (state, output) = state_with_result(directory.path(), "result.png", b"png");
    let private = fs::canonicalize(directory.path())
        .unwrap()
        .join("private.png");
    fs::write(&private, b"private").unwrap();
    fs::remove_file(&output).unwrap();
    fs::hard_link(&private, &output).unwrap();
    let recorded = output.to_string_lossy().into_owned();
    lock(&state.runtime).unwrap().last_output_path = recorded.clone();
    assert!(add_result_as_input(&state, &recorded).is_err());
    assert!(probe_path_checked(&state, &recorded).is_err());
}

#[cfg(unix)]
#[test]
fn the_target_of_a_last_output_that_became_a_link_is_not_a_result() {
    let directory = tempfile::tempdir().unwrap();
    let root = fs::canonicalize(directory.path()).unwrap();
    let state = Arc::new(AppState::from_paths(AppPaths::under(&root.join("app"))).unwrap());
    let app = tauri::test::mock_app();
    app.manage(state.clone());
    let private = root.join("private.png");
    let output = root.join("result.png");
    fs::write(&private, b"private").unwrap();
    std::os::unix::fs::symlink(&private, &output).unwrap();
    lock(&state.runtime).unwrap().last_output_path = output.to_string_lossy().into_owned();
    let target = private.to_string_lossy().into_owned();

    assert!(open_result(app.state(), target.clone()).is_err());
    assert!(reveal_result(app.state(), target.clone()).is_err());
    assert!(add_result_as_input(&state, &target).is_err());
    assert!(probe_path_checked(&state, &target).is_err());
    assert!(lock(&state.database)
        .unwrap()
        .list_media()
        .unwrap()
        .is_empty());
    assert!(state.grants.check_media_input(&private).is_err());
}

#[test]
fn open_result_refuses_unopenable_types_with_the_os_reveal_action() {
    let directory = tempfile::tempdir().unwrap();
    let (state, output) = state_with_result(directory.path(), "notes.txt", b"plain");
    let app = tauri::test::mock_app();
    app.manage(Arc::new(state));

    let err = open_result(app.state(), output.to_string_lossy().into_owned()).unwrap_err();
    let payload = serde_json::to_value(&err).unwrap();
    assert_eq!(payload["code"], "errors.host.fileTypeNotOpened");
    let detail = payload["detail"].as_str().unwrap();
    assert!(!detail.contains("Show in Finder or Show in folder"));
    #[cfg(target_os = "macos")]
    {
        assert!(detail.contains("Show in Finder"), "{detail}");
        assert!(!detail.contains("Show in folder"), "{detail}");
    }
    #[cfg(not(target_os = "macos"))]
    {
        assert!(detail.contains("Show in folder"), "{detail}");
        assert!(!detail.contains("Show in Finder"), "{detail}");
    }
}

#[cfg(unix)]
#[test]
fn custom_edit_model_requires_grants_checks_sd_cli_and_persists_paths_in_place() {
    use std::os::unix::fs::PermissionsExt;

    let directory = tempfile::tempdir().unwrap();
    let root = fs::canonicalize(directory.path()).unwrap();
    let paths = AppPaths::under(&root.join("app"));
    let state = AppState::from_paths(paths.clone()).unwrap();

    let diff = root.join("custom-diff.gguf");
    let te = root.join("custom-te.gguf");
    let vae = root.join("custom-vae.safetensors");
    for file in [&diff, &te, &vae] {
        fs::write(file, b"gguf").unwrap();
    }
    let sd_cli = root.join("sd-cli");
    fs::write(
        &sd_cli,
        "#!/bin/sh\necho '[INFO] Version: Flux.2 klein '\necho '[VERBOSE] model metadata validated'\n",
    )
    .unwrap();
    let mut perms = fs::metadata(&sd_cli).unwrap().permissions();
    perms.set_mode(0o755);
    fs::set_permissions(&sd_cli, perms).unwrap();
    *lock(&state.edit_runtime).unwrap() = sd_cli.to_string_lossy().into_owned();

    let custom = crate::types::CustomEditModel {
        family: "flux2-klein".into(),
        diffusion_path: diff.to_string_lossy().into_owned(),
        text_encoder_path: te.to_string_lossy().into_owned(),
        vision_path: String::new(),
        vae_path: vae.to_string_lossy().into_owned(),
    };

    // Un-granted files cannot be saved or persisted.
    assert!(save_custom_edit_model_checked(&state, custom.clone(), "").is_err());

    state.grants.grant_model_file(&diff);
    state.grants.grant_model_file(&te);
    state.grants.grant_model_file(&vae);
    save_custom_edit_model_checked(&state, custom.clone(), "").unwrap();

    let snap = state.snapshot().unwrap();
    assert_eq!(snap.settings.edit_model_id, "__custom__");
    assert_eq!(snap.settings.custom_edit_model, custom);
    assert_eq!(
        snap.edit.custom_model.as_ref().unwrap().family,
        "flux2-klein"
    );

    // Persisted custom edit files remain granted after reload and can queue an edit job.
    let reloaded = AppState::from_paths(paths).unwrap();
    *lock(&reloaded.edit_runtime).unwrap() = sd_cli.to_string_lossy().into_owned();
    lock(&reloaded.runtime).unwrap().worker = "ready".into();
    *lock(&reloaded.engine).unwrap() = Some(crate::types::EngineInfo {
        protocol_version: 1,
        minimum_protocol_version: 1,
        engine_id: "test".into(),
        engine_version: "1".into(),
        features: vec!["image_edit".into()],
        model_formats: vec![],
        video_engines: vec![],
    });
    lock(&reloaded.capabilities)
        .unwrap()
        .devices
        .push(crate::types::DeviceInfo {
            id: "mps".into(),
            device_type: "mps".into(),
            name: "Apple GPU".into(),
            ..Default::default()
        });
    let photo = root.join("photo.png");
    fs::write(&photo, b"png").unwrap();
    reloaded.grants.grant_media_file(&photo);
    {
        let db = lock(&reloaded.database).unwrap();
        db.insert_media("m1", photo.to_str().unwrap(), "photo.png", "image")
            .unwrap();
        db.update_media_probe(
            photo.to_str().unwrap(),
            "image",
            512,
            512,
            1,
            0.0,
            0.0,
            "",
            "",
            "",
            false,
            "",
        )
        .unwrap();
    }
    start_edit_checked(
        &reloaded,
        crate::editing::StartEditInput {
            then_upscale: false,
            then_scale: None,
            media_id: "m1".into(),
            media_ids: Vec::new(),
            launch_ids: Vec::new(),
            model_id: "__custom__".into(),
            prompt: "Add snow".into(),
            runtime_path: String::new(),
            device: "mps".into(),
            max_dimension: 512,
            steps: 4,
            seed: 42,
            accepted_terms: false,
            output_directory: String::new(),
            ask_output_directory: None,
            edit_text_encoder: "auto".into(),
            edit_vae: "auto".into(),
            edit_vram_limit_mb: None,
            edit_allow_any_size: None,
            edit_allow_over_minimum: None,
            speed: "full".into(),
            reference_ids: Vec::new(),
            expand: None,
            user_loras: Vec::new(),
        },
    )
    .unwrap();
}

#[test]
fn edit_placement_overrides_are_gated_by_engine_feature() {
    let dir = tempfile::tempdir().unwrap();
    let paths = AppPaths::under(&dir.path().join("app"));
    let state = AppState::from_paths(paths).unwrap();
    let edit_model = crate::editing::catalog_in(&state.model_root())
        .unwrap()
        .into_iter()
        .find(|m| m.model_id == "flux2_klein_4b_q4_0")
        .unwrap();
    let bundle_dir = state.paths.model_root.join(&edit_model.family);
    fs::create_dir_all(&bundle_dir).unwrap();
    for file in &edit_model.files {
        fs::File::create(bundle_dir.join(&file.filename))
            .unwrap()
            .set_sparse_len(file.size_bytes)
            .unwrap();
    }
    let sd_cli = dir.path().join("sd-cli");
    fs::write(&sd_cli, b"rt").unwrap();
    *lock(&state.edit_runtime).unwrap() = sd_cli.to_string_lossy().into_owned();
    lock(&state.runtime).unwrap().worker = "ready".into();
    *lock(&state.engine).unwrap() = Some(crate::types::EngineInfo {
        protocol_version: 1,
        minimum_protocol_version: 1,
        engine_id: "old".into(),
        engine_version: "0.6.2".into(),
        features: vec!["image_edit".into()],
        model_formats: vec![],
        video_engines: vec![],
    });
    lock(&state.capabilities)
        .unwrap()
        .devices
        .push(crate::types::DeviceInfo {
            id: "cuda:0".into(),
            device_type: "cuda".into(),
            name: "RTX".into(),
            ..Default::default()
        });
    let photo = dir.path().join("photo.png");
    fs::write(&photo, b"png").unwrap();
    state.grants.grant_media_file(&photo);
    {
        let db = lock(&state.database).unwrap();
        db.insert_media("m1", photo.to_str().unwrap(), "photo.png", "image")
            .unwrap();
        db.update_media_probe(
            photo.to_str().unwrap(),
            "image",
            512,
            512,
            1,
            0.0,
            0.0,
            "",
            "",
            "",
            false,
            "",
        )
        .unwrap();
    }

    let make_input = |te: &str, vae: &str| crate::editing::StartEditInput {
        then_upscale: false,
        then_scale: None,
        media_id: "m1".into(),
        media_ids: Vec::new(),
        launch_ids: Vec::new(),
        model_id: edit_model.model_id.clone(),
        prompt: "Add snow".into(),
        runtime_path: String::new(),
        device: "cuda:0".into(),
        max_dimension: 512,
        steps: 4,
        seed: 42,
        accepted_terms: false,
        output_directory: String::new(),
        ask_output_directory: None,
        edit_text_encoder: te.into(),
        edit_vae: vae.into(),
        edit_vram_limit_mb: None,
        edit_allow_any_size: None,
        edit_allow_over_minimum: None,
        speed: "full".into(),
        reference_ids: Vec::new(),
        expand: None,
        user_loras: Vec::new(),
    };

    // Old engine without edit_placement: auto succeeds and omits placement fields from the wire.
    start_edit_checked(&state, make_input("auto", "auto")).unwrap();
    let queued = lock(&state.database)
        .unwrap()
        .next_queued_job()
        .unwrap()
        .unwrap();
    let wire: Value = serde_json::from_str(&queued.request_json).unwrap();
    assert!(wire["data"].get("edit_text_encoder").is_none());
    assert!(wire["data"].get("edit_vae").is_none());
    lock(&state.database)
        .unwrap()
        .finish_job(&queued.id, "completed", "", "")
        .unwrap();

    // Old engine refuses explicit overrides.
    assert!(start_edit_checked(&state, make_input("cpu", "auto")).is_err());
    assert!(start_edit_checked(&state, make_input("auto", "gpu")).is_err());

    // Engine with edit_placement accepts overrides and serializes them.
    lock(&state.engine)
        .unwrap()
        .as_mut()
        .unwrap()
        .features
        .push("edit_placement".into());
    start_edit_checked(&state, make_input("cpu", "gpu")).unwrap();
    let next = lock(&state.database)
        .unwrap()
        .next_queued_job()
        .unwrap()
        .unwrap();
    let latest: Value = serde_json::from_str(&next.request_json).unwrap();
    assert_eq!(latest["data"]["edit_text_encoder"], "cpu");
    assert_eq!(latest["data"]["edit_vae"], "gpu");

    // A plugin launch's own start in Edit saves in the folder that launch asked for.
    lock(&state.database)
        .unwrap()
        .finish_job(&next.id, "completed", "", "")
        .unwrap();
    let folder = fs::canonicalize(dir.path()).unwrap().join("plugin-results");
    state.run_outputs.register_for_test(
        "launch-e",
        &crate::run_report::Source {
            given: photo.to_string_lossy().into_owned(),
            canonical: Some(photo.to_string_lossy().into_owned()),
            file_id: None,
        },
        &folder,
    );
    let mut launched = make_input("auto", "auto");
    launched.launch_ids = vec!["launch-e".into()];
    start_edit_checked(&state, launched).unwrap();
    let edited = lock(&state.database)
        .unwrap()
        .next_queued_job()
        .unwrap()
        .unwrap();
    let request: serde_json::Value = serde_json::from_str(&edited.request_json).unwrap();
    let output_path = request["data"]["output_path"].as_str().unwrap();
    assert!(
        Path::new(output_path).starts_with(&folder),
        "{}",
        edited.request_json
    );
}

#[test]
fn a_quick_edit_queues_only_with_the_engine_feature_and_the_installed_lightning_file() {
    let dir = tempfile::tempdir().unwrap();
    let state = AppState::from_paths(AppPaths::under(&dir.path().join("app"))).unwrap();
    let install = |model: &crate::editing::EditModel| {
        let folder = state.paths.model_root.join(&model.family);
        fs::create_dir_all(&folder).unwrap();
        for file in &model.files {
            fs::File::create(folder.join(&file.filename))
                .unwrap()
                .set_sparse_len(file.size_bytes)
                .unwrap();
        }
    };
    let qwen = crate::editing::catalog_in(&state.model_root())
        .unwrap()
        .into_iter()
        .find(|m| m.model_id == "qwen_edit_2511_q2_k")
        .unwrap();
    install(&qwen);
    let sd_cli = dir.path().join("sd-cli");
    fs::write(&sd_cli, b"rt").unwrap();
    *lock(&state.edit_runtime).unwrap() = sd_cli.to_string_lossy().into_owned();
    lock(&state.runtime).unwrap().worker = "ready".into();
    *lock(&state.engine).unwrap() = Some(crate::types::EngineInfo {
        protocol_version: 1,
        minimum_protocol_version: 1,
        engine_id: "old".into(),
        engine_version: "0.6.3".into(),
        features: vec!["image_edit".into()],
        model_formats: vec![],
        video_engines: vec![],
    });
    lock(&state.capabilities)
        .unwrap()
        .devices
        .push(crate::types::DeviceInfo {
            id: "mps".into(),
            device_type: "mps".into(),
            name: "Apple GPU".into(),
            ..Default::default()
        });
    let photo = dir.path().join("photo.png");
    fs::write(&photo, b"png").unwrap();
    state.grants.grant_media_file(&photo);
    {
        let db = lock(&state.database).unwrap();
        db.insert_media("m1", photo.to_str().unwrap(), "photo.png", "image")
            .unwrap();
        db.update_media_probe(
            photo.to_str().unwrap(),
            "image",
            512,
            512,
            1,
            0.0,
            0.0,
            "",
            "",
            "",
            false,
            "",
        )
        .unwrap();
    }
    let input = |speed: &str| crate::editing::StartEditInput {
        then_upscale: false,
        then_scale: None,
        media_id: "m1".into(),
        media_ids: Vec::new(),
        launch_ids: Vec::new(),
        model_id: qwen.model_id.clone(),
        prompt: "Remove the scratches".into(),
        runtime_path: String::new(),
        device: "mps".into(),
        max_dimension: 512,
        steps: 40,
        seed: 42,
        accepted_terms: false,
        output_directory: String::new(),
        ask_output_directory: None,
        edit_text_encoder: "auto".into(),
        edit_vae: "auto".into(),
        edit_vram_limit_mb: None,
        edit_allow_any_size: None,
        edit_allow_over_minimum: None,
        speed: speed.into(),
        reference_ids: Vec::new(),
        expand: None,
        user_loras: Vec::new(),
    };
    let queued = || lock(&state.database).unwrap().next_queued_job().unwrap();

    // An engine without the feature would ignore the speed and run 40 steps.
    let error = start_edit_checked(&state, input("lightning")).unwrap_err();
    assert!(
        error.to_string().contains("cannot run Lightning"),
        "{error}"
    );
    assert!(queued().is_none());
    lock(&state.engine)
        .unwrap()
        .as_mut()
        .unwrap()
        .features
        .push("edit_lightning".into());
    // Without the file nothing is queued, and the message says what is missing.
    let error = start_edit_checked(&state, input("lightning")).unwrap_err();
    assert!(error.to_string().contains("not downloaded"), "{error}");
    assert!(queued().is_none());
    assert!(start_edit_checked(&state, input("turbo")).is_err());
    assert!(queued().is_none());

    let addons = crate::editing::addons_in(&state.model_root()).unwrap();
    install(&addons[0]);
    start_edit_checked(&state, input("lightning")).unwrap();
    let job = queued().unwrap();
    let wire: Value = serde_json::from_str(&job.request_json).unwrap();
    assert_eq!(wire["data"]["speed"], "lightning");
    assert_eq!(
        wire["data"]["lightning_lora_path"],
        json!(state
            .model_root()
            .join("qwen-image-edit-2511")
            .join("Qwen-Image-Edit-2511-Lightning-4steps-V1.0-bf16.safetensors")
            .to_string_lossy())
    );
    lock(&state.database)
        .unwrap()
        .finish_job(&job.id, "completed", "", "")
        .unwrap();

    // Best sends neither field, so engines that do not know them take the request.
    start_edit_checked(&state, input("full")).unwrap();
    let wire: Value = serde_json::from_str(&queued().unwrap().request_json).unwrap();
    assert!(wire["data"].get("speed").is_none());
    assert!(wire["data"].get("lightning_lora_path").is_none());
}

/// A state that can edit photo "m1" on the Mac in Quick: the engine lists `edit_lightning`,
/// the Lightning file is installed, and your own Qwen Image Edit 2511 files are chosen.
pub(crate) fn own_qwen_edit_state(dir: &Path) -> AppState {
    let state = AppState::from_paths(AppPaths::under(&dir.join("app"))).unwrap();
    let addons = crate::editing::addons_in(&state.model_root()).unwrap();
    let folder = state.model_root().join(&addons[0].family);
    fs::create_dir_all(&folder).unwrap();
    for file in &addons[0].files {
        fs::File::create(folder.join(&file.filename))
            .unwrap()
            .set_sparse_len(file.size_bytes)
            .unwrap();
    }
    let own = dir.join("own");
    fs::create_dir_all(&own).unwrap();
    let file = |name: &str| {
        let path = own.join(name);
        fs::write(&path, b"weights").unwrap();
        path.to_string_lossy().into_owned()
    };
    let custom = crate::types::CustomEditModel {
        family: "qwen-image-edit-2511".into(),
        diffusion_path: file("diffusion.gguf"),
        text_encoder_path: file("text_encoder.gguf"),
        vision_path: file("vision.gguf"),
        vae_path: file("vae.safetensors"),
    };
    for path in custom.non_empty_paths() {
        state.grants.grant_model_file(Path::new(path));
    }
    lock(&state.settings).unwrap().custom_edit_model = custom;
    let sd_cli = dir.join("sd-cli");
    fs::write(&sd_cli, b"rt").unwrap();
    *lock(&state.edit_runtime).unwrap() = sd_cli.to_string_lossy().into_owned();
    lock(&state.runtime).unwrap().worker = "ready".into();
    *lock(&state.engine).unwrap() = Some(crate::types::EngineInfo {
        protocol_version: 1,
        minimum_protocol_version: 1,
        engine_id: "test".into(),
        engine_version: "0.7.0".into(),
        features: vec!["image_edit".into(), "edit_lightning".into()],
        model_formats: vec![],
        video_engines: vec![],
    });
    lock(&state.capabilities)
        .unwrap()
        .devices
        .push(crate::types::DeviceInfo {
            id: "mps".into(),
            device_type: "mps".into(),
            name: "Apple GPU".into(),
            ..Default::default()
        });
    let photo = dir.join("photo.png");
    fs::write(&photo, b"png").unwrap();
    state.grants.grant_media_file(&photo);
    let db = lock(&state.database).unwrap();
    db.insert_media("m1", photo.to_str().unwrap(), "photo.png", "image")
        .unwrap();
    db.update_media_probe(
        photo.to_str().unwrap(),
        "image",
        512,
        512,
        1,
        0.0,
        0.0,
        "",
        "",
        "",
        false,
        "",
    )
    .unwrap();
    drop(db);
    state
}

#[test]
fn your_own_edit_model_starts_in_best_and_never_in_quick() {
    let dir = tempfile::tempdir().unwrap();
    let state = own_qwen_edit_state(dir.path());
    let input = |speed: &str| crate::editing::StartEditInput {
        then_upscale: false,
        then_scale: None,
        media_id: "m1".into(),
        media_ids: Vec::new(),
        launch_ids: Vec::new(),
        model_id: crate::editing::CUSTOM_EDIT_MODEL_ID.into(),
        prompt: "Remove the scratches".into(),
        runtime_path: String::new(),
        device: "mps".into(),
        max_dimension: 512,
        steps: 40,
        seed: 42,
        accepted_terms: false,
        output_directory: String::new(),
        ask_output_directory: None,
        edit_text_encoder: "auto".into(),
        edit_vae: "auto".into(),
        edit_vram_limit_mb: None,
        edit_allow_any_size: None,
        edit_allow_over_minimum: None,
        speed: speed.into(),
        reference_ids: Vec::new(),
        expand: None,
        user_loras: Vec::new(),
    };
    let queued = || lock(&state.database).unwrap().next_queued_job().unwrap();

    // The Lightning file is made for LocalSR's Qwen bundles, not for your own files.
    let error = start_edit_checked(&state, input("lightning"))
        .unwrap_err()
        .to_string();
    assert!(
        error.contains("Lightning is not available for Your edit model. Turn Lightning off."),
        "{error}"
    );
    assert!(queued().is_none());
    start_edit_checked(&state, input("full")).unwrap();
    let wire: Value = serde_json::from_str(&queued().unwrap().request_json).unwrap();
    assert_eq!(
        wire["data"]["model_id"],
        crate::editing::CUSTOM_EDIT_MODEL_ID
    );
    assert!(wire["data"].get("speed").is_none(), "{wire}");
    assert!(wire["data"].get("lightning_lora_path").is_none(), "{wire}");
}

#[test]
fn a_queued_quick_edit_of_your_own_model_is_sent_as_best() {
    let dir = tempfile::tempdir().unwrap();
    let state = own_qwen_edit_state(dir.path());
    let queued = |model_id: &str| {
        json!({"type": "edit_job_request", "data": {
            "model_id": model_id, "family": "qwen-image-edit-2511", "speed": "lightning",
            "lightning_lora_path": "/elsewhere/Qwen-Image-Edit-2511-Lightning-4steps-V1.0-bf16.safetensors"
        }})
    };
    // A queue row that asks for Quick with your own files runs them in Best.
    let mut own = queued(crate::editing::CUSTOM_EDIT_MODEL_ID);
    // An ordinary edit never carries Expand's photo model, whatever the row holds.
    own["data"]["expand_upscale_model_path"] = json!("/elsewhere/photo.safetensors");
    use_current_programs(&state, &mut own).unwrap();
    assert!(
        own["data"].get("expand_upscale_model_path").is_none(),
        "{own}"
    );
    assert!(own["data"].get("speed").is_none(), "{own}");
    assert!(own["data"].get("lightning_lora_path").is_none(), "{own}");
    // A Qwen bundle of the catalog keeps Quick, with the file installed now.
    let mut bundle = queued("qwen_edit_2511_q2_k");
    use_current_programs(&state, &mut bundle).unwrap();
    assert_eq!(bundle["data"]["speed"], "lightning");
    assert_eq!(
        bundle["data"]["lightning_lora_path"],
        json!(state
            .model_root()
            .join("qwen-image-edit-2511")
            .join("Qwen-Image-Edit-2511-Lightning-4steps-V1.0-bf16.safetensors")
            .to_string_lossy())
    );
}

#[test]
fn plan_job_adds_the_quick_add_on_stage_by_the_saved_speed_and_the_default_rule() {
    let dir = tempfile::tempdir().unwrap();
    let state = AppState::from_paths(AppPaths::under(&dir.path().join("app"))).unwrap();
    let edit_settings = |speed: Option<&str>| UiSettings {
        task: "edit".into(),
        edit_model_id: "qwen_edit_2511_q2_k".into(),
        edit_speed: speed.map(str::to_owned),
        ..UiSettings::default()
    };
    let kinds = |settings: UiSettings| {
        plan_job_checked(&state, settings, PlanJobOptions::default())
            .unwrap()
            .into_iter()
            .map(|stage| (stage.kind, stage.edit_model_id, stage.size_bytes))
            .collect::<Vec<_>>()
    };
    let qwen_size: u64 = crate::editing::catalog_in(&state.model_root())
        .unwrap()
        .into_iter()
        .find(|m| m.model_id == "qwen_edit_2511_q2_k")
        .unwrap()
        .total_size_bytes;
    let lightning = Some("qwen_edit_2511_lightning_4step".to_owned());
    // An engine without edit_lightning offers no Quick.
    assert_eq!(kinds(edit_settings(Some("lightning"))).len(), 1);
    *lock(&state.engine).unwrap() = Some(crate::types::EngineInfo {
        protocol_version: 1,
        minimum_protocol_version: 1,
        engine_id: "new".into(),
        engine_version: "0.7.0".into(),
        features: vec!["image_edit".into(), "edit_lightning".into()],
        model_formats: vec![],
        video_engines: vec![],
    });
    // Nothing chosen and nothing installed: Quick, and both downloads are counted.
    assert_eq!(
        kinds(edit_settings(None)),
        vec![
            (
                "edit".to_owned(),
                Some("qwen_edit_2511_q2_k".to_owned()),
                qwen_size
            ),
            ("edit_addon".to_owned(), lightning.clone(), 849_608_296),
        ]
    );
    assert_eq!(kinds(edit_settings(Some("full"))).len(), 1);
    // The model installed before Quick existed: Best until the user chooses.
    let folder = state.paths.model_root.join("qwen-image-edit-2511");
    fs::create_dir_all(&folder).unwrap();
    for model in crate::editing::catalog_in(&state.model_root()).unwrap() {
        if model.model_id == "qwen_edit_2511_q2_k" {
            for file in &model.files {
                fs::File::create(folder.join(&file.filename))
                    .unwrap()
                    .set_sparse_len(file.size_bytes)
                    .unwrap();
            }
        }
    }
    assert_eq!(kinds(edit_settings(None)).len(), 1);
    assert_eq!(
        kinds(edit_settings(Some("lightning")))[1],
        ("edit_addon".to_owned(), lightning, 849_608_296)
    );
    // FLUX.2 klein has no add-on.
    let mut flux = edit_settings(Some("lightning"));
    flux.edit_model_id = "flux2_klein_4b_q4_0".into();
    assert_eq!(kinds(flux).len(), 1);
}

#[test]
fn edit_expert_settings_validate_and_flow_from_settings_to_request() {
    let dir = tempfile::tempdir().unwrap();
    let paths = AppPaths::under(&dir.path().join("app"));
    let state = AppState::from_paths(paths).unwrap();
    let edit_model = crate::editing::catalog_in(&state.model_root())
        .unwrap()
        .into_iter()
        .find(|m| m.model_id == "flux2_klein_4b_q4_0")
        .unwrap();
    let bundle_dir = state.paths.model_root.join(&edit_model.family);
    fs::create_dir_all(&bundle_dir).unwrap();
    for file in &edit_model.files {
        fs::File::create(bundle_dir.join(&file.filename))
            .unwrap()
            .set_sparse_len(file.size_bytes)
            .unwrap();
    }
    let sd_cli = dir.path().join("sd-cli");
    fs::write(&sd_cli, b"rt").unwrap();
    *lock(&state.edit_runtime).unwrap() = sd_cli.to_string_lossy().into_owned();
    lock(&state.runtime).unwrap().worker = "ready".into();
    *lock(&state.engine).unwrap() = Some(crate::types::EngineInfo {
        protocol_version: 1,
        minimum_protocol_version: 1,
        engine_id: "old".into(),
        engine_version: "0.6.2".into(),
        features: vec!["image_edit".into(), "edit_placement".into()],
        model_formats: vec![],
        video_engines: vec![],
    });
    lock(&state.capabilities)
        .unwrap()
        .devices
        .push(crate::types::DeviceInfo {
            id: "cuda:0".into(),
            device_type: "cuda".into(),
            name: "RTX 3060".into(),
            total_memory: 12 * 1024 * 1024 * 1024,
            free_memory: 11 * 1024 * 1024 * 1024,
            ..Default::default()
        });
    let photo = dir.path().join("photo.png");
    fs::write(&photo, b"png").unwrap();
    state.grants.grant_media_file(&photo);
    {
        let db = lock(&state.database).unwrap();
        db.insert_media("m1", photo.to_str().unwrap(), "photo.png", "image")
            .unwrap();
        db.update_media_probe(
            photo.to_str().unwrap(),
            "image",
            512,
            512,
            1,
            0.0,
            0.0,
            "",
            "",
            "",
            false,
            "",
        )
        .unwrap();
    }

    // Settings validation rejects non-zero VRAM limits under 1024 MiB and invalid placements.
    let bad_settings = UiSettings {
        edit_vram_limit_mb: 512,
        ..UiSettings::default()
    };
    assert!(validate_settings(&bad_settings).is_err());
    // The saved quality is unset (old settings files), full or lightning.
    for (speed, valid) in [
        (None, true),
        (Some("full"), true),
        (Some("lightning"), true),
        (Some("fast"), false),
    ] {
        let settings = UiSettings {
            edit_speed: speed.map(str::to_owned),
            ..UiSettings::default()
        };
        assert_eq!(validate_settings(&settings).is_ok(), valid, "{speed:?}");
    }
    assert!(validate_settings(&UiSettings {
        edit_text_encoder: "tpu".into(),
        ..UiSettings::default()
    })
    .is_err());
    assert!(validate_settings(&UiSettings {
        edit_vae: "tpu".into(),
        ..UiSettings::default()
    })
    .is_err());
    let ok_settings = UiSettings {
        edit_text_encoder: "cpu".into(),
        edit_vae: "gpu".into(),
        edit_vram_limit_mb: 9830,
        edit_allow_any_size: true,
        edit_allow_over_minimum: true,
        ..UiSettings::default()
    };
    save_settings_checked(&state, ok_settings).unwrap();

    let base_input = || crate::editing::StartEditInput {
        then_upscale: false,
        then_scale: None,
        media_id: "m1".into(),
        media_ids: Vec::new(),
        launch_ids: Vec::new(),
        model_id: edit_model.model_id.clone(),
        prompt: "Add snow".into(),
        runtime_path: String::new(),
        device: "cuda:0".into(),
        max_dimension: 1024,
        steps: 4,
        seed: 42,
        accepted_terms: false,
        output_directory: String::new(),
        ask_output_directory: None,
        edit_text_encoder: "auto".into(),
        edit_vae: "auto".into(),
        edit_vram_limit_mb: None,
        edit_allow_any_size: None,
        edit_allow_over_minimum: None,
        speed: "full".into(),
        reference_ids: Vec::new(),
        expand: None,
        user_loras: Vec::new(),
    };

    // Old engine without edit_expert refuses non-default settings overrides.
    assert!(start_edit_checked(&state, base_input()).is_err());

    // Old engine succeeds when defaults are active and omits expert fields from the wire.
    save_settings_checked(&state, UiSettings::default()).unwrap();
    start_edit_checked(&state, base_input()).unwrap();
    let queued = lock(&state.database)
        .unwrap()
        .next_queued_job()
        .unwrap()
        .unwrap();
    let default_wire: Value = serde_json::from_str(&queued.request_json).unwrap();
    assert!(default_wire["data"].get("edit_vram_limit_mb").is_none());
    assert!(default_wire["data"].get("edit_allow_any_size").is_none());
    assert!(default_wire["data"]
        .get("edit_allow_over_minimum")
        .is_none());
    lock(&state.database)
        .unwrap()
        .finish_job(&queued.id, "completed", "", "")
        .unwrap();

    // Engine with edit_expert enforces 1024..total_vram_mb and forwards settings into the request.
    lock(&state.engine)
        .unwrap()
        .as_mut()
        .unwrap()
        .features
        .push("edit_expert".into());
    save_settings_checked(
        &state,
        UiSettings {
            edit_vram_limit_mb: 12 * 1024 + 1,
            edit_allow_any_size: true,
            ..UiSettings::default()
        },
    )
    .unwrap();
    assert!(start_edit_checked(&state, base_input()).is_err());

    save_settings_checked(
        &state,
        UiSettings {
            edit_vram_limit_mb: 9830,
            edit_allow_any_size: true,
            edit_allow_over_minimum: true,
            ..UiSettings::default()
        },
    )
    .unwrap();
    start_edit_checked(&state, base_input()).unwrap();
    let next = lock(&state.database)
        .unwrap()
        .next_queued_job()
        .unwrap()
        .unwrap();
    let wire: Value = serde_json::from_str(&next.request_json).unwrap();
    assert_eq!(wire["data"]["edit_vram_limit_mb"], 9830);
    assert_eq!(wire["data"]["edit_allow_any_size"], true);
    assert_eq!(wire["data"]["edit_allow_over_minimum"], true);
}

#[test]
fn colour_fix_is_resolved_for_photos_and_video() {
    use crate::types::FixStageSelection;

    let directory = tempfile::tempdir().unwrap();
    let paths = crate::paths::AppPaths::under(directory.path());
    fs::create_dir_all(&paths.next_root).unwrap();
    fs::create_dir_all(&paths.model_root).unwrap();
    let state = AppState::from_paths(paths).unwrap();
    {
        let mut catalog = lock(&state.catalog).unwrap();
        for model in &mut catalog.models {
            model.installed = true;
            model.installed_path = Some(format!("/models/{}", model.filename));
        }
    }

    let mut photo_upscale = input("upscale");
    photo_upscale.model_id = "span_photo_x4".into();
    photo_upscale.fix_stages = vec![FixStageSelection {
        fix: "colour".into(),
        model_id: "ddcolor_modelscope".into(),
        ..Default::default()
    }];
    match resolve_model_selection(&state, &photo_upscale).unwrap() {
        ModelSelection::Image { preprocess, .. } => {
            assert_eq!(preprocess.len(), 1);
            assert_eq!(preprocess[0].fix, "colour");
            assert_eq!(preprocess[0].model_id, "ddcolor_modelscope");
        }
        _ => panic!("expected photo upscale plan with colour fix"),
    }

    let mut photo_restore = input("denoise");
    photo_restore.output_scale = 1;
    photo_restore.model_id = "ddcolor_modelscope".into();
    photo_restore.fix_stages = vec![FixStageSelection {
        fix: "colour".into(),
        model_id: "ddcolor_modelscope".into(),
        ..Default::default()
    }];
    match resolve_model_selection(&state, &photo_restore).unwrap() {
        ModelSelection::Image {
            model_id,
            preprocess,
            ..
        } => {
            assert_eq!(model_id, "ddcolor_modelscope");
            assert!(preprocess.is_empty());
        }
        _ => panic!("expected photo restore plan with ddcolor"),
    }

    let mut video_job = input("video");
    video_job.model_id = "span_photo_x4".into();
    video_job.video_model_id = "frame_by_frame".into();
    video_job.fix_stages = vec![FixStageSelection {
        fix: "colour".into(),
        model_id: "ddcolor_modelscope".into(),
        ..Default::default()
    }];
    match resolve_model_selection(&state, &video_job).unwrap() {
        ModelSelection::Image { preprocess, .. } => {
            assert_eq!(preprocess.len(), 1);
            assert_eq!(preprocess[0].fix, "colour");
        }
        _ => panic!("expected video plan with colour fix"),
    }
    video_job.video_task = "denoise".into();
    video_job.output_scale = 1;
    video_job.model_id = "ddcolor_modelscope".into();
    match resolve_model_selection(&state, &video_job).unwrap() {
        ModelSelection::Image {
            model_id,
            preprocess,
            ..
        } => {
            assert_eq!(model_id, "ddcolor_modelscope");
            assert!(preprocess.is_empty());
        }
        _ => panic!("expected video restore with colour"),
    }
    let recipe: Recipe = serde_json::from_value(json!({
        "id": "colour-video", "name": "Colour video", "task": "video",
        "video_task": "denoise", "video_model_id": "frame_by_frame",
        "model_id": "ddcolor_modelscope", "output_scale": 1,
        "tile_size": 128, "halo": 16, "precision": "fp32", "safe_memory": true,
        "stages": [{"kind":"restore", "model_id":"ddcolor_modelscope", "fix":"colour"}]
    }))
    .unwrap();
    assert!(validate_recipe_stages(&recipe).is_ok());
}

#[test]
fn custom_checkpoint_consent_is_persisted_by_digest_and_changes_require_new_consent() {
    let dir = tempfile::tempdir().unwrap();
    let paths = AppPaths::under(dir.path());
    let checkpoint = dir.path().join("my_model.pth");
    fs::write(&checkpoint, b"first").unwrap();
    let state = AppState::from_paths(paths.clone()).unwrap();
    state.grants.grant_model_file(&checkpoint);
    assert!(!custom_checkpoint_trusted(&state, &checkpoint).unwrap());
    set_custom_checkpoint_consent(&state, &checkpoint, true).unwrap();
    assert!(custom_checkpoint_trusted(&state, &checkpoint).unwrap());
    let state = AppState::from_paths(paths).unwrap();
    state.grants.grant_model_file(&checkpoint);
    assert!(custom_checkpoint_trusted(&state, &checkpoint).unwrap());
    fs::write(&checkpoint, b"changed").unwrap();
    assert!(!custom_checkpoint_trusted(&state, &checkpoint).unwrap());
}

#[test]
fn a_checkpoint_digest_added_to_the_settings_file_is_not_trusted() {
    let dir = tempfile::tempdir().unwrap();
    let paths = AppPaths::under(dir.path());
    let checkpoint = dir.path().join("my_model.pth");
    fs::write(&checkpoint, b"weights").unwrap();
    let digest = catalog::sha256_file(&checkpoint).unwrap();
    let state = AppState::from_paths(paths.clone()).unwrap();
    state.persist_settings().unwrap();
    drop(state);

    // The digest is written into the settings file, not approved in LocalSR.
    let mut document: serde_json::Value =
        serde_json::from_slice(&fs::read(&paths.settings).unwrap()).unwrap();
    document["ui"]["trusted_checkpoint_sha256"] = json!([digest]);
    fs::write(&paths.settings, serde_json::to_vec(&document).unwrap()).unwrap();

    let state = AppState::from_paths(paths).unwrap();
    state.grants.grant_model_file(&checkpoint);
    assert!(!custom_checkpoint_trusted(&state, &checkpoint).unwrap());
    let request = json!({"type": "job_request", "data": {
        "model_path": checkpoint.to_string_lossy(),
        "allow_unverified_checkpoint": true,
        "approved_checkpoint_sha256": digest,
    }});
    assert!(check_retry_checkpoint_consent(&state, &request).is_err());
}

#[test]
fn custom_checkpoint_job_requires_matching_approval_and_safe_format_does_not() {
    let dir = tempfile::tempdir().unwrap();
    let state = AppState::from_paths(AppPaths::under(dir.path())).unwrap();
    let checkpoint = dir.path().join("custom.ckpt");
    fs::write(&checkpoint, b"first").unwrap();
    state.grants.grant_model_file(&checkpoint);
    let mut request = input("upscale");
    request.model_id = "__custom__".into();
    request.custom_model_path = checkpoint.to_string_lossy().into_owned();
    request.allow_unsafe_pickle_model = true;
    assert!(resolve_model_selection(&state, &request).is_err());
    set_custom_checkpoint_consent(&state, &checkpoint, true).unwrap();
    let selected = resolve_model_selection(&state, &request).unwrap();
    match selected {
        ModelSelection::Image {
            approved_checkpoint_sha256,
            ..
        } => {
            assert_eq!(
                approved_checkpoint_sha256,
                Some(catalog::sha256_file(&checkpoint).unwrap())
            );
        }
        _ => panic!("expected image model"),
    }
    request.allow_unsafe_pickle_model = false;
    assert!(resolve_model_selection(&state, &request).is_err());
    request.allow_unsafe_pickle_model = true;
    fs::write(&checkpoint, b"changed").unwrap();
    assert!(resolve_model_selection(&state, &request).is_err());
    let safe = dir.path().join("safe.safetensors");
    fs::write(&safe, b"fixture").unwrap();
    state.grants.grant_model_file(&safe);
    request.custom_model_path = safe.to_string_lossy().into_owned();
    request.allow_unsafe_pickle_model = false;
    assert!(resolve_model_selection(&state, &request).is_ok());
}

#[test]
fn saved_custom_model_names_and_grants_survive_restart() {
    let dir = tempfile::tempdir().unwrap();
    let paths = AppPaths::under(dir.path());
    let file = dir.path().join("my_model.pth");
    fs::write(&file, b"fixture").unwrap();
    let state = AppState::from_paths(paths.clone()).unwrap();
    state.grants.grant_model_file(&file);
    let mut settings = lock(&state.settings).unwrap().clone();
    settings.custom_models.push(crate::types::CustomModel {
        path: file.to_string_lossy().into_owned(),
        name: "My model".into(),
    });
    save_settings_checked(&state, settings).unwrap();
    let restarted = AppState::from_paths(paths).unwrap();
    assert_eq!(
        lock(&restarted.settings).unwrap().custom_models[0].name,
        "My model"
    );
    assert!(restarted.grants.check_model_file(&file).is_ok());
}

fn minimal_stored_zip(entries: &[(&str, &[u8])]) -> Vec<u8> {
    let mut out = Vec::new();
    let mut central = Vec::new();
    for &(name, data) in entries {
        let local_offset = out.len() as u32;
        let name_bytes = name.as_bytes();
        let size = data.len() as u32;
        out.extend_from_slice(&[0x50, 0x4b, 0x03, 0x04]);
        out.extend_from_slice(&20_u16.to_le_bytes());
        out.extend_from_slice(&0_u16.to_le_bytes());
        out.extend_from_slice(&0_u16.to_le_bytes());
        out.extend_from_slice(&0_u32.to_le_bytes());
        out.extend_from_slice(&0_u32.to_le_bytes());
        out.extend_from_slice(&size.to_le_bytes());
        out.extend_from_slice(&size.to_le_bytes());
        out.extend_from_slice(&(name_bytes.len() as u16).to_le_bytes());
        out.extend_from_slice(&0_u16.to_le_bytes());
        out.extend_from_slice(name_bytes);
        out.extend_from_slice(data);

        central.extend_from_slice(&[0x50, 0x4b, 0x01, 0x02]);
        central.extend_from_slice(&20_u16.to_le_bytes());
        central.extend_from_slice(&20_u16.to_le_bytes());
        central.extend_from_slice(&0_u16.to_le_bytes());
        central.extend_from_slice(&0_u16.to_le_bytes());
        central.extend_from_slice(&[0_u8; 8]);
        central.extend_from_slice(&size.to_le_bytes());
        central.extend_from_slice(&size.to_le_bytes());
        central.extend_from_slice(&(name_bytes.len() as u16).to_le_bytes());
        central.extend_from_slice(&[0_u8; 12]);
        central.extend_from_slice(&local_offset.to_le_bytes());
        central.extend_from_slice(name_bytes);
    }
    let cd_offset = out.len() as u32;
    let cd_size = central.len() as u32;
    out.extend_from_slice(&central);
    out.extend_from_slice(&[0x50, 0x4b, 0x05, 0x06, 0, 0, 0, 0]);
    out.extend_from_slice(&(entries.len() as u16).to_le_bytes());
    out.extend_from_slice(&(entries.len() as u16).to_le_bytes());
    out.extend_from_slice(&cd_size.to_le_bytes());
    out.extend_from_slice(&cd_offset.to_le_bytes());
    out.extend_from_slice(&0_u16.to_le_bytes());
    out
}

#[test]
fn custom_checkpoint_picker_refuses_unreadable_files_without_granting_and_accepts_valid_checkpoints(
) {
    let dir = tempfile::tempdir().unwrap();
    let state = AppState::from_paths(AppPaths::under(&dir.path().join("app"))).unwrap();

    let garbage_pth = dir.path().join("garbage_model.pth");
    fs::write(&garbage_pth, b"y\x91\x02\xffrandom bytes").unwrap();
    let pth_err = accept_custom_model_checked(&state, &garbage_pth).unwrap_err();
    assert_eq!(
        pth_err.to_string(),
        "garbage_model.pth is not a model file LocalSR can read."
    );
    assert_eq!(
        serde_json::to_value(&pth_err).unwrap(),
        serde_json::json!({
            "code": "errors.host.unreadableCheckpoint",
            "params": { "name": "garbage_model.pth" },
            "detail": "garbage_model.pth is not a model file LocalSR can read.",
        })
    );
    assert!(state.grants.check_model_file(&garbage_pth).is_err());

    let text_st = dir.path().join("text_as.safetensors");
    fs::write(&text_st, b"hello world").unwrap();
    let st_err = accept_custom_model_checked(&state, &text_st).unwrap_err();
    assert_eq!(
        st_err.to_string(),
        "text_as.safetensors is not a model file LocalSR can read."
    );
    assert!(state.grants.check_model_file(&text_st).is_err());

    let empty_st = dir.path().join("empty.safetensors");
    let mut empty_st_bytes = 2_u64.to_le_bytes().to_vec();
    empty_st_bytes.extend_from_slice(b"{}");
    fs::write(&empty_st, &empty_st_bytes).unwrap();
    assert!(accept_custom_model_checked(&state, &empty_st).is_err());
    assert!(state.grants.check_model_file(&empty_st).is_err());

    let plain_zip_pth = dir.path().join("not_pytorch.pth");
    fs::write(
        &plain_zip_pth,
        minimal_stored_zip(&[("readme.txt", b"not a model")]),
    )
    .unwrap();
    assert!(accept_custom_model_checked(&state, &plain_zip_pth).is_err());
    assert!(state.grants.check_model_file(&plain_zip_pth).is_err());

    let header = br#"{"weight":{"dtype":"F32","shape":[2,2],"data_offsets":[0,16]}}"#;
    let mut valid_st_bytes = (header.len() as u64).to_le_bytes().to_vec();
    valid_st_bytes.extend_from_slice(header);
    valid_st_bytes.extend_from_slice(&[0_u8; 16]);
    let valid_st = dir.path().join("tiny_good.safetensors");
    fs::write(&valid_st, &valid_st_bytes).unwrap();
    assert_eq!(
        accept_custom_model_checked(&state, &valid_st).unwrap(),
        valid_st.to_string_lossy()
    );
    assert!(state.grants.check_model_file(&valid_st).is_ok());

    let valid_zip_pth = dir.path().join("tiny_good.pth");
    fs::write(
        &valid_zip_pth,
        minimal_stored_zip(&[
            ("archive/data.pkl", b"\x80\x02}q\x00."),
            ("archive/data/0", &[0_u8; 16]),
        ]),
    )
    .unwrap();
    assert!(accept_custom_model_checked(&state, &valid_zip_pth).is_ok());
    assert!(state.grants.check_model_file(&valid_zip_pth).is_ok());

    let valid_legacy_pth = dir.path().join("legacy_good.pth");
    fs::write(
        &valid_legacy_pth,
        b"\x80\x02\x8a\nl\xfc\x9cF\xf9 j\xa8P\x19.\x80\x02M\xe9\x03.\x80\x02}q\x00.",
    )
    .unwrap();
    assert!(accept_custom_model_checked(&state, &valid_legacy_pth).is_ok());
    assert!(state.grants.check_model_file(&valid_legacy_pth).is_ok());

    let repo_fixture = Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("../../src/localsr/video_models/flashvsr/posi_prompt.safetensors");
    assert!(accept_custom_model_checked(&state, &repo_fixture).is_ok());
}

#[test]
fn remembered_pickle_consent_requires_an_engine_that_checks_the_digest() {
    let selection = ModelSelection::Image {
        model_id: "__custom__".into(),
        path: "/models/checkpoint.pth".into(),
        approved_checkpoint_sha256: Some("a".repeat(64)),
        preprocess: vec![],
        step_models: Vec::new(),
        native_scale: 4,
        skip_upscale: false,
        interpolation: None,
        audio_denoise: None,
    };
    let mut engine = crate::types::EngineInfo {
        protocol_version: 1,
        minimum_protocol_version: 1,
        engine_id: "test".into(),
        engine_version: "old".into(),
        features: vec!["image".into()],
        model_formats: vec![],
        video_engines: vec![],
    };
    assert!(validate_checkpoint_engine(&selection, Some(&engine)).is_err());
    engine.features.push("checkpoint_sha256_consent".into());
    assert!(validate_checkpoint_engine(&selection, Some(&engine)).is_ok());
}

#[test]
fn retry_job_on_cpu_queues_only_the_failed_job_on_cpu_without_changing_device_id() {
    let dir = tempfile::tempdir().unwrap();
    let photo = dir.path().join("photo.png");
    let out_dir = dir.path().join("out");
    fs::write(&photo, b"fixture").unwrap();
    fs::create_dir_all(&out_dir).unwrap();

    let paths = AppPaths::under(&dir.path().join("app"));
    let state = AppState::from_paths(paths).unwrap();
    {
        let mut settings = lock(&state.settings).unwrap();
        settings.device_id = "mps".into();
        settings.neural_engine = true;
        settings.output_directory = out_dir.to_string_lossy().into_owned();
        settings.output_scale = 2;
    }
    state.grants.grant_media_file(&photo);
    state.grants.grant_output_folder(&out_dir);
    {
        let mut caps = lock(&state.capabilities).unwrap();
        caps.system_ram_total = 16 * 1024 * 1024 * 1024;
        caps.devices = vec![
            crate::types::DeviceInfo {
                id: "mps".into(),
                device_type: "mps".into(),
                name: "Apple GPU".into(),
                chip: None,
                total_memory: 8 * 1024 * 1024 * 1024,
                free_memory: 4 * 1024 * 1024 * 1024,
                supports_fp16: true,
                is_integrated: true,
                recommended_tile_sizes: vec![128, 256],
                neural_engine: true,
                identity: None,
                speed_modes: None,
            },
            crate::types::DeviceInfo {
                id: "cpu".into(),
                device_type: "cpu".into(),
                name: "CPU".into(),
                chip: None,
                total_memory: 16 * 1024 * 1024 * 1024,
                free_memory: 8 * 1024 * 1024 * 1024,
                supports_fp16: false,
                is_integrated: false,
                recommended_tile_sizes: vec![128, 256],
                neural_engine: false,
                identity: None,
                speed_modes: None,
            },
        ];
    }

    let media_id = Uuid::new_v4().to_string();
    let failed_job_id = Uuid::new_v4().to_string();
    let out_file = out_dir.join("photo_upscaled_2x.png");
    fs::create_dir_all(&state.paths.model_root).unwrap();
    let model = state.paths.model_root.join("span.safetensors");
    fs::write(&model, b"model fixture").unwrap();
    let request_json = json!({
        "type": "job_request",
        "data": {
            "job_id": failed_job_id,
            "image_path": photo.to_string_lossy(),
            "model_path": model,
            "output_path": out_file.to_string_lossy(),
            "output_format": "png",
            "device": "mps",
            "neural_engine": true,
            "output_scale": 2
        }
    })
    .to_string();
    {
        let db = lock(&state.database).unwrap();
        let photo_str = photo.to_str().unwrap();
        db.insert_media(&media_id, photo_str, "photo.png", "image")
            .unwrap();
        db.update_media_probe(
            photo_str, "image", 64, 64, 1, 0.0, 0.0, "preview", "", "", false, "",
        )
        .unwrap();
        db.insert_job(&failed_job_id, &media_id, &request_json)
            .unwrap();
        db.finish_job(&failed_job_id, "failed", "", "GPU driver reset")
            .unwrap();
    }

    retry_job_on_cpu_checked(&state, &failed_job_id).unwrap();

    // App-wide device_id and neural_engine stay unchanged.
    {
        let settings = lock(&state.settings).unwrap();
        assert_eq!(settings.device_id, "mps");
        assert!(settings.neural_engine);
    }

    let queued = lock(&state.database)
        .unwrap()
        .next_queued_job()
        .unwrap()
        .expect("retried job should be queued");
    assert_ne!(queued.id, failed_job_id);
    let queued_req: Value = serde_json::from_str(&queued.request_json).unwrap();
    assert_eq!(queued_req["data"]["job_id"], queued.id);
    assert_eq!(queued_req["data"]["device"], "cpu");
    assert_eq!(queued_req["data"]["neural_engine"], false);
    assert_eq!(queued_req["data"]["output_scale"], 2);
    assert_eq!(
        queued_req["data"]["output_path"],
        out_file.to_string_lossy().as_ref()
    );

    // Retrying a job that is not failed is rejected.
    let err = retry_job_on_cpu_checked(&state, &queued.id).unwrap_err();
    assert!(err.to_string().contains("failed"));

    // A job whose result went to the folder a plugin's launch asked for is not retried
    // there, even though that folder is also an output folder of the session here.
    lock(&state.database)
        .unwrap()
        .finish_job(&queued.id, "failed", "", "x")
        .unwrap();
    let launched = Uuid::new_v4().to_string();
    {
        let db = lock(&state.database).unwrap();
        db.admit_jobs(|_| {
            Ok(vec![NewJob {
                chained_from: None,
                id: launched.clone(),
                media_id: media_id.clone(),
                request_json: request_json.clone(),
                ui_json: r#"{"launch_folder":true}"#.into(),
            }])
        })
        .unwrap();
        db.finish_job(&launched, "failed", "", "GPU driver reset")
            .unwrap();
    }
    let error = retry_job_on_cpu_checked(&state, &launched).unwrap_err();
    assert!(error.to_string().contains("plugin"), "{error}");
}

#[test]
fn cancel_jobs_and_cancel_jobs_for_media_forward_keep_partial_and_cancel_queued() {
    use std::sync::mpsc;

    for keep_partial in [false, true] {
        let directory = tempfile::tempdir().unwrap();
        let state = AppState::from_paths(AppPaths::under(directory.path())).unwrap();
        let (sender, receiver) = mpsc::channel();
        *lock(&state.worker.sender).unwrap() = Some(sender);

        {
            let db = lock(&state.database).unwrap();
            db.insert_media("m1", "/in/clip1.mp4", "clip1.mp4", "video")
                .unwrap();
            db.insert_media("m2", "/in/clip2.mp4", "clip2.mp4", "video")
                .unwrap();
            db.insert_job(
                "j1",
                "m1",
                &json!({"type": "video_job_request", "data": {"job_id": "j1"}}).to_string(),
            )
            .unwrap();
            db.set_job_status("j1", "running").unwrap();
            db.insert_job(
                "j2",
                "m2",
                &json!({"type": "video_job_request", "data": {"job_id": "j2"}}).to_string(),
            )
            .unwrap();
        }
        lock(&state.runtime).unwrap().active_job_id = "j1".into();
        lock(&state.worker.cancellation).unwrap().job_ids = vec!["j1".into()];

        cancel_jobs_checked(&state, keep_partial).unwrap();

        let sent: Value = serde_json::from_str(&receiver.try_recv().unwrap()).unwrap();
        assert_eq!(sent["type"], "cancel_request");
        assert_eq!(sent["data"]["job_id"], "j1");
        assert_eq!(sent["data"]["keep_partial"], keep_partial);

        let jobs = lock(&state.database).unwrap().list_jobs().unwrap();
        assert_eq!(
            jobs.iter().find(|j| j.id == "j1").unwrap().status,
            "cancelling"
        );
        assert_eq!(
            jobs.iter().find(|j| j.id == "j2").unwrap().status,
            "cancelled"
        );
    }

    for keep_partial in [false, true] {
        let directory = tempfile::tempdir().unwrap();
        let state = AppState::from_paths(AppPaths::under(directory.path())).unwrap();
        let (sender, receiver) = mpsc::channel();
        *lock(&state.worker.sender).unwrap() = Some(sender);

        {
            let db = lock(&state.database).unwrap();
            db.insert_media("m1", "/in/clip1.mp4", "clip1.mp4", "video")
                .unwrap();
            db.insert_media("m2", "/in/clip2.mp4", "clip2.mp4", "video")
                .unwrap();
            db.insert_job(
                "j1",
                "m1",
                &json!({"type": "video_job_request", "data": {"job_id": "j1"}}).to_string(),
            )
            .unwrap();
            db.set_job_status("j1", "running").unwrap();
            db.insert_job(
                "j1-q",
                "m1",
                &json!({"type": "video_job_request", "data": {"job_id": "j1-q"}}).to_string(),
            )
            .unwrap();
            db.insert_job(
                "j2",
                "m2",
                &json!({"type": "video_job_request", "data": {"job_id": "j2"}}).to_string(),
            )
            .unwrap();
        }
        lock(&state.runtime).unwrap().active_job_id = "j1".into();

        cancel_jobs_for_media_checked(&state, "m1", keep_partial).unwrap();

        let sent: Value = serde_json::from_str(&receiver.try_recv().unwrap()).unwrap();
        assert_eq!(sent["type"], "cancel_request");
        assert_eq!(sent["data"]["job_id"], "j1");
        assert_eq!(sent["data"]["keep_partial"], keep_partial);

        let jobs = lock(&state.database).unwrap().list_jobs().unwrap();
        assert_eq!(
            jobs.iter().find(|j| j.id == "j1").unwrap().status,
            "cancelling"
        );
        assert_eq!(
            jobs.iter().find(|j| j.id == "j1-q").unwrap().status,
            "cancelled"
        );
        assert_eq!(jobs.iter().find(|j| j.id == "j2").unwrap().status, "queued");
    }
}

#[test]
fn a_queued_request_loads_a_pickle_checkpoint_only_with_an_approval_made_in_localsr() {
    let dir = tempfile::tempdir().unwrap();
    let checkpoint = dir.path().join("mine.pth");
    fs::write(&checkpoint, b"pickled weights").unwrap();
    let state = AppState::from_paths(AppPaths::under(&dir.path().join("app"))).unwrap();
    let digest = catalog::sha256_file(&checkpoint).unwrap();
    let request = |approved: Option<&str>, allowed: bool| {
        json!({"type": "job_request", "data": {
            "model_path": checkpoint.to_string_lossy(),
            "allow_unverified_checkpoint": allowed,
            "approved_checkpoint_sha256": approved,
        }})
    };
    // Nothing to load that needs an approval.
    assert!(queued_checkpoint_still_approved(
        &state,
        &request(None, false)
    ));
    // The general permission without a digest is sent withdrawn.
    assert!(queued_checkpoint_still_approved(
        &state,
        &request(None, true)
    ));
    let mut flagged = request(None, true);
    withdraw_unapproved_checkpoint_permission(&mut flagged);
    assert_eq!(flagged["data"]["allow_unverified_checkpoint"], json!(false));
    let mut batch = json!({"type": "image_batch_request", "data": {"jobs": [
        request(None, true)["data"].clone(),
        request(Some(&digest), true)["data"].clone(),
    ]}});
    withdraw_unapproved_checkpoint_permission(&mut batch);
    assert_eq!(
        batch["data"]["jobs"][0]["allow_unverified_checkpoint"],
        json!(false)
    );
    assert_eq!(
        batch["data"]["jobs"][1]["allow_unverified_checkpoint"],
        json!(true)
    );
    // A digest only the settings list, or one never approved: refused.
    assert!(!queued_checkpoint_still_approved(
        &state,
        &request(Some(&"1".repeat(64)), true)
    ));
    lock(&state.settings).unwrap().trusted_checkpoint_sha256 = vec![digest.clone()];
    assert!(!queued_checkpoint_still_approved(
        &state,
        &request(Some(&digest), true)
    ));
    // Approved in LocalSR: sent.
    state.grants.grant_model_file(&checkpoint);
    set_custom_checkpoint_consent(&state, &checkpoint, true).unwrap();
    assert!(queued_checkpoint_still_approved(
        &state,
        &request(Some(&digest), true)
    ));
    // Each photo of a batch is checked.
    let batch = json!({"type": "image_batch_request", "data": {"jobs": [
        request(Some(&digest), true)["data"].clone(),
        request(Some(&"1".repeat(64)), true)["data"].clone(),
    ]}});
    assert!(!queued_checkpoint_still_approved(&state, &batch));
    // Withdrawn: refused again.
    set_custom_checkpoint_consent(&state, &checkpoint, false).unwrap();
    assert!(!queued_checkpoint_still_approved(
        &state,
        &request(Some(&digest), true)
    ));
}

#[test]
fn a_photo_or_video_request_is_checked_and_sent_as_its_own_single_job() {
    // The engine runs a photo or video request's data as the job; a `jobs` field in it
    // lists nothing that runs. Only a photo batch is a list of jobs.
    let dir = tempfile::tempdir().unwrap();
    let state = AppState::from_paths(AppPaths::under(dir.path())).unwrap();
    for kind in ["job_request", "video_job_request"] {
        let request = json!({"type": kind, "data": {
            "model_path": "/models/own.pth",
            "approved_checkpoint_sha256": "1".repeat(64),
            "allow_unverified_checkpoint": true,
            "jobs": [],
        }});
        assert!(
            !queued_checkpoint_still_approved(&state, &request),
            "{kind}"
        );
        let mut sent = json!({"type": kind, "data": {
            "model_path": "/models/own.pth",
            "allow_unverified_checkpoint": true,
            "jobs": [{"model_path": "/models/own.pth"}],
        }});
        withdraw_unapproved_checkpoint_permission(&mut sent);
        assert_eq!(
            sent["data"]["allow_unverified_checkpoint"],
            json!(false),
            "{kind}"
        );
    }
    let batch = json!({"type": "image_batch_request", "data": {
        "approved_checkpoint_sha256": "1".repeat(64),
        "jobs": [{"model_path": "/models/span.safetensors"}],
    }});
    assert!(queued_checkpoint_still_approved(&state, &batch));
}

#[test]
fn a_queued_job_without_an_approved_digest_is_sent_with_the_permission_off() {
    let digest = "1".repeat(64);
    for kind in ["job_request", "video_job_request"] {
        let mut message = json!({"type": kind, "data": {"model_path": "/models/own.pth"}});
        withdraw_unapproved_checkpoint_permission(&mut message);
        assert_eq!(
            message["data"]["allow_unverified_checkpoint"],
            json!(false),
            "{kind}"
        );
    }
    let mut batch = json!({"type": "image_batch_request", "data": {"jobs": [
        {"model_path": "/models/own.pth"},
        {"model_path": "/models/own.pth", "approved_checkpoint_sha256": digest,
         "allow_unverified_checkpoint": true},
    ]}});
    withdraw_unapproved_checkpoint_permission(&mut batch);
    assert_eq!(
        batch["data"]["jobs"][0]["allow_unverified_checkpoint"],
        json!(false)
    );
    assert_eq!(
        batch["data"]["jobs"][1]["allow_unverified_checkpoint"],
        json!(true)
    );
    // Requests whose format has no such field are left as they are.
    let edit = json!({"type": "edit_job_request", "data": {"job_id": "e"}});
    let mut sent = edit.clone();
    withdraw_unapproved_checkpoint_permission(&mut sent);
    assert_eq!(sent, edit);
}

#[test]
fn retry_on_cpu_rechecks_the_approval_of_an_own_checkpoint() {
    let dir = tempfile::tempdir().unwrap();
    let checkpoint = dir.path().join("mine.pth");
    fs::write(&checkpoint, b"pickled weights").unwrap();
    let paths = AppPaths::under(&dir.path().join("app"));
    let state = AppState::from_paths(paths).unwrap();
    let digest = catalog::sha256_file(&checkpoint).unwrap();
    let request = |approved: Option<&str>| {
        json!({"type": "job_request", "data": {
            "model_path": checkpoint.to_string_lossy(),
            "allow_unverified_checkpoint": approved.is_some(),
            "approved_checkpoint_sha256": approved,
        }})
    };
    // No own checkpoint in the request: nothing to check.
    let catalog_job =
        json!({"type": "job_request", "data": {"model_path": "/models/span.safetensors"}});
    assert!(check_retry_checkpoint_consent(&state, &catalog_job).is_ok());

    // Not granted any more: refused.
    lock(&state.settings).unwrap().trusted_checkpoint_sha256 = vec![digest.clone()];
    crate::checkpoint_approvals::record(&state.paths, &digest, true).unwrap();
    assert!(check_retry_checkpoint_consent(&state, &request(Some(&digest))).is_err());

    state.grants.grant_model_file(&checkpoint);
    assert!(check_retry_checkpoint_consent(&state, &request(Some(&digest))).is_ok());

    // Approval withdrawn: refused.
    lock(&state.settings)
        .unwrap()
        .trusted_checkpoint_sha256
        .clear();
    let error = check_retry_checkpoint_consent(&state, &request(Some(&digest))).unwrap_err();
    assert!(error.to_string().contains("Confirm your own model again"));

    // The file changed since it was approved: refused, even if the new file is trusted.
    fs::write(&checkpoint, b"other weights").unwrap();
    let changed = catalog::sha256_file(&checkpoint).unwrap();
    crate::checkpoint_approvals::record(&state.paths, &changed, true).unwrap();
    lock(&state.settings).unwrap().trusted_checkpoint_sha256 = vec![digest.clone(), changed];
    assert!(check_retry_checkpoint_consent(&state, &request(Some(&digest))).is_err());

    // A flag without a digest is never enough.
    let mut flag_only = request(None);
    flag_only["data"]["allow_unverified_checkpoint"] = json!(true);
    assert!(check_retry_checkpoint_consent(&state, &flag_only).is_err());
}

#[test]
fn low_priority_from_advanced_lasts_for_the_session_and_a_new_default_ends_it() {
    let dir = tempfile::tempdir().unwrap();
    let state = AppState::from_paths(AppPaths::under(&dir.path().join("app"))).unwrap();
    assert!(!crate::worker::effective_low_priority(&state));
    set_run_low_priority_checked(&state, true);
    assert!(crate::worker::effective_low_priority(&state));
    // The saved default is untouched.
    assert!(!lock(&state.settings).unwrap().low_priority);
    // Choosing a default in Settings ends the session choice.
    apply_preference(&state, "low_priority", &json!(false)).unwrap();
    assert!(lock(&state.run_low_priority).unwrap().is_none());
    assert!(!crate::worker::effective_low_priority(&state));
}

#[test]
fn benchmark_preset_candidates_pick_quick_and_best_from_catalog() {
    let manifest: crate::types::CatalogManifest =
        serde_json::from_str(include_str!("../../resources/model-catalog.json")).unwrap();
    let picks = benchmark_preset_candidates(&manifest.models);
    assert_eq!(picks.len(), 2);
    assert_eq!(picks[0].0, "quick");
    assert_eq!(picks[0].1.model_id, "localsr_quick_x4_v1");
    assert_eq!(picks[1].0, "best");
    assert_eq!(picks[1].1.model_id, "realplksr_nomoswebphoto_x4");
}

/// B17: a second benchmark (or one asked for while a batch photo is between two pictures)
/// is refused before it touches the running work's cancellation and scratch bookkeeping.
#[test]
fn a_benchmark_asked_for_while_work_runs_leaves_that_work_s_cancellation_alone() {
    let directory = tempfile::tempdir().unwrap();
    let state = Arc::new(AppState::from_paths(AppPaths::under(directory.path())).unwrap());
    let checkpoint = directory.path().join("model.pth");
    fs::write(&checkpoint, "weights").unwrap();
    for model in &mut lock(&state.catalog).unwrap().models {
        if model.model_id == "localsr_quick_x4_v1" {
            model.installed = true;
            model.installed_path = Some(checkpoint.to_string_lossy().into_owned());
        }
    }
    *lock(&state.engine).unwrap() = Some(crate::types::EngineInfo {
        protocol_version: 1,
        minimum_protocol_version: 1,
        engine_id: "test".into(),
        engine_version: "0".into(),
        features: vec![BENCHMARK_FEATURE.into()],
        model_formats: vec![],
        video_engines: vec![],
    });
    for (active, batch) in [("benchmark-running", vec![]), ("", vec!["b".to_string()])] {
        {
            let mut runtime = lock(&state.runtime).unwrap();
            runtime.worker = "ready".into();
            runtime.active_job_id = active.into();
            runtime.active_batch_job_ids = batch;
        }
        lock(&state.worker.cancellation).unwrap().job_id = "running".into();
        let error = start_benchmark_checked(&state, StartBenchmarkInput::default()).unwrap_err();
        assert!(
            error.to_string().contains("wait for the current work"),
            "{error}"
        );
        assert_eq!(lock(&state.worker.cancellation).unwrap().job_id, "running");
        assert_eq!(lock(&state.runtime).unwrap().active_job_id, active);
    }
}

#[test]
fn stage_params_and_masks_are_forwarded_and_gated_by_engine_feature() {
    use crate::types::FixStageSelection;

    let stage_with_params = FixStageSelection {
        fix: "noise".into(),
        model_id: "scunet_color_real_psnr".into(),
        params: Some(serde_json::Map::from_iter([(
            "strength".into(),
            json!(0.5),
        )])),
        mask_path: Some("/tmp/mask.png".into()),
    };
    let old_engine = crate::types::EngineInfo {
        protocol_version: 1,
        minimum_protocol_version: 1,
        engine_id: "test".into(),
        engine_version: "0.6.0".into(),
        features: vec!["image".into(), "image_multi_fix".into()],
        model_formats: vec![],
        video_engines: vec![],
    };
    assert!(validate_stage_params_engine(
        std::slice::from_ref(&stage_with_params),
        Some(&old_engine)
    )
    .is_err());
    assert!(validate_stage_params_engine(std::slice::from_ref(&stage_with_params), None).is_err());

    // Without params or masks, an older engine is still accepted.
    let plain_stage = FixStageSelection {
        fix: "noise".into(),
        model_id: "scunet_color_real_psnr".into(),
        params: None,
        mask_path: None,
    };
    assert!(validate_stage_params_engine(&[plain_stage], Some(&old_engine)).is_ok());

    let mut new_engine = old_engine;
    new_engine.features.push(
        crate::steps::registry()
            .limits()
            .stage_params_feature
            .clone(),
    );
    new_engine.features.push("fix_strength".into());
    assert!(validate_stage_params_engine(
        std::slice::from_ref(&stage_with_params),
        Some(&new_engine)
    )
    .is_ok());

    let resolved = vec![ResolvedImageStage {
        kind: "restore",
        fix: "noise".into(),
        model_id: "scunet_color_real_psnr".into(),
        path: "/models/scunet.pth".into(),
        params: stage_with_params.params,
        mask_path: stage_with_params.mask_path,
    }];
    let serialized = serde_json::to_value(image_pipeline_stages(
        &resolved,
        &[],
        "main",
        "/models/main.pth",
        false,
        &input("upscale"),
    ))
    .unwrap();
    let serialized = serialized.as_array().unwrap();
    assert_eq!(serialized[0]["params"], json!({"strength": 0.5}));
    assert_eq!(serialized[0]["mask_path"], "/tmp/mask.png");
    // Primary stage without params/mask_path omits those keys cleanly.
    assert!(serialized[1].get("params").is_none());
    assert!(serialized[1].get("mask_path").is_none());
}

fn strength_stage(strength: Option<f64>) -> crate::types::FixStageSelection {
    crate::types::FixStageSelection {
        fix: "noise".into(),
        model_id: "scunet_color_real_psnr".into(),
        params: strength
            .map(|value| serde_json::Map::from_iter([("strength".to_owned(), json!(value))])),
        mask_path: None,
    }
}

#[test]
fn a_strength_needs_an_engine_that_lists_it() {
    let engine = |features: &[&str]| crate::types::EngineInfo {
        protocol_version: 1,
        minimum_protocol_version: 1,
        engine_id: "test".into(),
        engine_version: "0.7.0".into(),
        features: features.iter().map(|f| (*f).to_owned()).collect(),
        model_formats: vec![],
        video_engines: vec![],
    };
    let params_only = engine(&["image", "image_multi_fix", "stage_params_and_masks"]);
    let with_strength = engine(&[
        "image",
        "image_multi_fix",
        "stage_params_and_masks",
        "fix_strength",
    ]);
    let light = [strength_stage(Some(0.4))];
    let message = validate_stage_params_engine(&light, Some(&params_only))
        .unwrap_err()
        .to_string();
    assert!(
        message.contains("This engine cannot change a fix's strength. Update LocalSR."),
        "{message}"
    );
    assert!(validate_stage_params_engine(&light, None).is_err());
    assert!(validate_stage_params_engine(&light, Some(&with_strength)).is_ok());
    // Without a strength, or at the whole fix, any engine is accepted.
    let older = engine(&["image"]);
    assert!(validate_stage_params_engine(&[strength_stage(None)], Some(&older)).is_ok());
    assert!(validate_stage_params_engine(&[strength_stage(Some(1.0))], Some(&params_only)).is_ok());
}

#[test]
fn a_recipe_keeps_a_fix_strength() {
    let recipe = |strength: serde_json::Value| -> Recipe {
        serde_json::from_value(json!({
            "id": "r", "name": "Light noise", "task": "upscale", "model_id": "model",
            "output_scale": 4, "tile_size": 256, "halo": 32, "precision": "fp32",
            "safe_memory": true,
            "stages": [
                {"kind": "restore", "model_id": "scunet_color_real_psnr", "fix": "noise",
                 "params": {"strength": strength}},
                {"kind": "upscale", "model_id": "model"}
            ],
        }))
        .unwrap()
    };
    let saved = recipe(json!(0.4));
    assert!(validate_recipe_stages(&saved).is_ok());
    let again: Recipe = serde_json::from_str(&serde_json::to_string(&saved).unwrap()).unwrap();
    assert_eq!(
        again.stages[0].params.as_ref().unwrap()["strength"],
        json!(0.4)
    );
    assert!(validate_recipe_stages(&recipe(json!(2))).is_err());
    assert!(validate_recipe_stages(&recipe(json!(-0.1))).is_err());
}

#[test]
fn the_request_carries_the_strength() {
    let resolved = |stage: &crate::types::FixStageSelection| ResolvedImageStage {
        kind: "restore",
        fix: stage.fix.clone(),
        model_id: stage.model_id.clone(),
        path: "/models/scunet.pth".into(),
        params: stage.params.clone(),
        mask_path: None,
    };
    let stages_for = |stage: crate::types::FixStageSelection| {
        let mut denoise = input("denoise");
        denoise.fix_stages = vec![stage.clone()];
        // Restore's own model is the last fix, and is the primary stage as well.
        let mut upscale = input("upscale");
        upscale.fix_stages = vec![stage.clone()];
        let fix = serde_json::to_value(image_pipeline_stages(
            &[resolved(&stage)],
            &[],
            "main",
            "/models/main.pth",
            false,
            &upscale,
        ))
        .unwrap();
        let primary = serde_json::to_value(image_pipeline_stages(
            &[],
            &[],
            "scunet_color_real_psnr",
            "/models/scunet.pth",
            false,
            &denoise,
        ))
        .unwrap();
        (fix, primary)
    };
    let (fix, primary) = stages_for(strength_stage(Some(0.4)));
    assert_eq!(fix[0]["params"], json!({"strength": 0.4}));
    assert_eq!(primary[0]["role"], "primary");
    assert_eq!(primary[0]["params"], json!({"strength": 0.4}));
    let (fix, primary) = stages_for(strength_stage(None));
    assert!(fix[0].get("params").is_none());
    assert!(primary[0].get("params").is_none());
}

fn grain_stage(params: serde_json::Value, mask_path: Option<&str>) -> StepStageSelection {
    StepStageSelection {
        step: "grain".into(),
        params: params.as_object().cloned(),
        mask_path: mask_path.map(str::to_owned),
        model_id: None,
    }
}

#[test]
fn step_stages_are_checked_against_the_registry_and_their_media() {
    let valid = grain_stage(json!({"strength": 100, "seed": 7}), Some("/in/mask.png"));
    assert!(validate_step_stages(std::slice::from_ref(&valid), Some("image")).is_ok());
    assert!(validate_step_stages(std::slice::from_ref(&valid), None).is_ok());
    for params in [
        json!({"strength": 101}),
        json!({"strength": -1}),
        json!({"strength": 2.5}),
        json!({"seed": 2_147_483_648_u64}),
        json!({"grain_size": 1}),
    ] {
        assert!(
            validate_step_stages(&[grain_stage(params.clone(), None)], Some("image")).is_err(),
            "{params}"
        );
    }
    let unknown = StepStageSelection {
        step: "noise".into(),
        ..StepStageSelection::default()
    };
    for stages in [
        vec![valid.clone(), grain_stage(json!({}), None)],
        vec![unknown],
        vec![grain_stage(json!({}), Some(""))],
    ] {
        assert!(validate_step_stages(&stages, Some("image")).is_err());
    }
    // Grain runs on both; Temporal denoise runs on video only.
    assert!(validate_step_stages(std::slice::from_ref(&valid), Some("video")).is_ok());
    let temporal = StepStageSelection {
        step: "temporal_denoise".into(),
        params: json!({"strength": 70}).as_object().cloned(),
        ..StepStageSelection::default()
    };
    assert!(validate_step_stages(std::slice::from_ref(&temporal), Some("video")).is_ok());
    let photo = validate_step_stages(std::slice::from_ref(&temporal), Some("image"))
        .unwrap_err()
        .to_string();
    assert!(photo.contains("Temporal denoise"), "{photo}");
    assert!(validate_step_stages(
        &[StepStageSelection {
            params: json!({"strength": 101}).as_object().cloned(),
            ..temporal
        }],
        Some("video")
    )
    .is_err());

    let mut settings = UiSettings {
        step_stages: vec![grain_stage(json!({"strength": 300}), None)],
        ..UiSettings::default()
    };
    assert!(validate_settings(&settings).is_err());
    settings.step_stages = vec![valid];
    assert!(validate_settings(&settings).is_ok());
}

#[test]
fn step_stages_need_their_engine_feature_and_a_start_that_can_run_them() {
    let engine = |features: &[&str]| crate::types::EngineInfo {
        protocol_version: 1,
        minimum_protocol_version: 1,
        engine_id: "test".into(),
        engine_version: "0.7.0".into(),
        features: features
            .iter()
            .map(|feature| (*feature).to_owned())
            .collect(),
        model_formats: vec![],
        video_engines: vec![],
    };
    let plain = grain_stage(json!(null), None);
    let tuned = grain_stage(json!({"strength": 40}), None);
    let without_grain = engine(&["image", "stage_params_and_masks"]);
    let refusal = validate_step_stages_engine(std::slice::from_ref(&plain), Some(&without_grain))
        .unwrap_err()
        .to_string();
    assert!(refusal.contains("Update LocalSR"), "{refusal}");
    assert!(validate_step_stages_engine(std::slice::from_ref(&plain), None).is_err());
    let grain_only = engine(&["image", "film_grain"]);
    assert!(validate_step_stages_engine(std::slice::from_ref(&plain), Some(&grain_only)).is_ok());
    assert!(validate_step_stages_engine(std::slice::from_ref(&tuned), Some(&grain_only)).is_err());
    let full = engine(&["image", "film_grain", "stage_params_and_masks"]);
    assert!(validate_step_stages_engine(&[tuned], Some(&full)).is_ok());
    assert!(validate_step_stages_engine(&[], Some(&without_grain)).is_ok());

    // Upscale at 1× with only a step is work; a temporal video model runs no steps.
    let mut one_times = input("upscale");
    one_times.output_scale = 1;
    assert!(validate_start_input(&one_times, true).is_err());
    one_times.step_stages = vec![plain.clone()];
    assert!(validate_start_input(&one_times, true).is_ok());
    let mut temporal = input("video");
    temporal.video_model_id = "seedvr2_3b".into();
    temporal.video_target_resolution = 1080;
    temporal.step_stages = vec![plain];
    assert!(validate_start_input(&temporal, true).is_err());
}

fn photo_media() -> crate::types::MediaItem {
    crate::types::MediaItem {
        id: "media".into(),
        path: "/in/photo.png".into(),
        name: "photo.png".into(),
        kind: "image".into(),
        width: 64,
        height: 48,
        frame_count: 1,
        fps: 0.0,
        image_sequence: false,
        beside_folder: None,
        sequence_fps: None,
        duration_seconds: 0.0,
        preview_data_url: String::new(),
        thumbnail_data_url: String::new(),
        probe_status: "ready".into(),
        hdr_format: String::new(),
        audio_warning: String::new(),
        has_audio: false,
        field_order: String::new(),
        repair_marks: 0,
        repair_rev: 0,
        remove_marks: 0,
        remove_rev: 0,
        step_areas: Default::default(),
        own_settings: None,
        scan: None,
        skip_reason: None,
        source_format: None,
        bits: None,
        raw_cfa: None,
        fits: None,
        remove_generative: None,
        proxy: None,
        probe_error_code: None,
        repair_found: 0,
        error: String::new(),
        selected: true,
    }
}

/// The test cut-out step (`steps::testing::cutout`) with `model_id` chosen.
fn cutout_stage(model_id: Option<&str>) -> StepStageSelection {
    StepStageSelection {
        step: "test_cutout".into(),
        model_id: model_id.map(str::to_owned),
        ..StepStageSelection::default()
    }
}

/// A catalog model for task `task`, made from a shipped 1x model.
fn task_model(id: &str, task: &str, installed: bool) -> CatalogModel {
    let mut model = crate::catalog::bundled_catalog()
        .unwrap()
        .models
        .into_iter()
        .find(|model| model.model_id == "denoise_realplksr_1x")
        .unwrap();
    model.model_id = id.into();
    model.filename = format!("{id}.safetensors");
    model.purposes = vec![task.into()];
    model.fixes = Vec::new();
    model.installed = installed;
    model.installed_path = installed.then(|| format!("/models/{id}.safetensors"));
    model
}

/// An app state whose catalog also has cut-out models: one installed, one not, and an
/// installed one of another task.
fn cutout_state(directory: &Path) -> AppState {
    let state = AppState::from_paths(AppPaths::under(directory)).unwrap();
    {
        let mut catalog = lock(&state.catalog).unwrap();
        for model in &mut catalog.models {
            model.installed = true;
            model.installed_path = Some(format!("/models/{}", model.filename));
        }
        catalog.models.extend([
            task_model("cutout_ready", "test_cutout", true),
            task_model("cutout_missing", "test_cutout", false),
            task_model("other_task", "test_other", true),
        ]);
    }
    state
}

#[test]
fn a_step_stage_names_a_model_exactly_when_its_step_needs_one() {
    crate::steps::testing::with_steps(vec![crate::steps::testing::cutout()], || {
        let ready = cutout_stage(Some("cutout_ready"));
        assert!(validate_step_stages(std::slice::from_ref(&ready), Some("image")).is_ok());
        // Saved settings may wait for a choice, as a fix's may; a start may not.
        for waiting in [cutout_stage(None), cutout_stage(Some(""))] {
            assert!(validate_step_stages(std::slice::from_ref(&waiting), None).is_ok());
            let refusal = validate_step_stages(&[waiting], Some("image"))
                .unwrap_err()
                .to_string();
            assert!(
                refusal.contains("Choose a model for Test cut-out"),
                "{refusal}"
            );
        }
        let too_long = cutout_stage(Some(&"m".repeat(65)));
        assert!(validate_step_stages(&[too_long], None).is_err());
        let mut grain = grain_stage(json!({}), None);
        grain.model_id = Some("cutout_ready".into());
        let refusal = validate_step_stages(std::slice::from_ref(&grain), None)
            .unwrap_err()
            .to_string();
        assert!(refusal.contains("without a model"), "{refusal}");
        assert!(validate_settings(&UiSettings {
            step_stages: vec![grain],
            ..UiSettings::default()
        })
        .is_err());
        assert!(validate_step_stages(&[ready], Some("video")).is_err());
    });
}

#[test]
fn a_step_model_is_resolved_like_a_fix_model_and_travels_with_its_stage() {
    crate::steps::testing::with_steps(vec![crate::steps::testing::cutout()], || {
        let directory = tempfile::tempdir().unwrap();
        let state = cutout_state(directory.path());
        let mut options = input("upscale");
        options.model_id = "span_photo_x4".into();
        options.fix_stages = vec![crate::types::FixStageSelection {
            fix: "noise".into(),
            model_id: "scunet_color_real_psnr".into(),
            ..Default::default()
        }];
        options.step_stages = vec![cutout_stage(Some("cutout_ready"))];
        let selection = resolve_model_selection(&state, &options).unwrap();
        let ModelSelection::Image {
            step_models,
            preprocess,
            ..
        } = &selection
        else {
            panic!("expected an image plan");
        };
        assert_eq!(
            step_models,
            &vec![ResolvedStepModel {
                step: "test_cutout".into(),
                model_id: "cutout_ready".into(),
                path: "/models/cutout_ready.safetensors".into(),
            }]
        );
        assert_eq!(preprocess.len(), 1);

        for (model_id, message) in [
            (None, "choose a model for Test cut-out"),
            (Some("unknown"), "choose a model for Test cut-out"),
            (
                Some("cutout_missing"),
                "download and verify the model for Test cut-out",
            ),
            (
                Some("other_task"),
                "Test cut-out must use one of its own models",
            ),
            (
                Some("scunet_color_real_psnr"),
                "must use one of its own models",
            ),
        ] {
            options.step_stages = vec![cutout_stage(model_id)];
            let refusal = resolve_model_selection(&state, &options)
                .err()
                .unwrap()
                .to_string();
            assert!(refusal.contains(message), "{model_id:?}: {refusal}");
        }

        // The stage carries the model as a fix stage carries its own: id and catalog path,
        // which the worker checks against the catalog's SHA-256 before reading it.
        options.step_stages = vec![cutout_stage(Some("cutout_ready"))];
        let message = build_job_message(
            "job",
            &photo_media(),
            Path::new("/out/photo.png"),
            Path::new("/work"),
            &options,
            &resolve_model_selection(&state, &options).unwrap(),
        )
        .unwrap();
        let stages = message["data"]["stages"].as_array().unwrap();
        assert_eq!(
            stages[0],
            json!({
                "kind": "test_cutout",
                "step": "test_cutout",
                "model_id": "cutout_ready",
                "model_path": "/models/cutout_ready.safetensors"
            })
        );
        let fix_file = lock(&state.catalog)
            .unwrap()
            .models
            .iter()
            .find(|model| model.model_id == "scunet_color_real_psnr")
            .unwrap()
            .filename
            .clone();
        assert_eq!(stages[1]["model_id"], "scunet_color_real_psnr");
        assert_eq!(stages[1]["model_path"], format!("/models/{fix_file}"));
        assert!(message["data"]["approved_checkpoint_sha256"].is_null());
        assert_eq!(message["data"]["allow_unverified_checkpoint"], false);
    });
}

#[test]
fn a_photo_job_with_a_matte_step_saves_in_a_format_that_keeps_the_alpha() {
    crate::steps::testing::with_steps(vec![crate::steps::testing::cutout()], || {
        for (format, saved) in [
            ("jpg", "png"),
            ("heic", "png"),
            ("png", "png"),
            ("tif", "tif"),
            ("webp", "webp"),
        ] {
            let mut photo = input("upscale");
            photo.output_format = format.into();
            photo.step_stages = vec![cutout_stage(Some("cutout_ready"))];
            keep_alpha_output_format(&mut photo);
            assert_eq!(photo.output_format, saved, "{format}");
            assert_eq!(output_ending(&photo).1, saved);
        }
        let mut plain = input("upscale");
        plain.output_format = "jpg".into();
        plain.step_stages = vec![grain_stage(json!({}), None)];
        keep_alpha_output_format(&mut plain);
        assert_eq!(plain.output_format, "jpg");
    });
}

#[test]
fn a_dng_is_16_bit_needs_an_engine_that_saves_it_and_is_named_dng() {
    let mut options = input("upscale");
    options.output_format = "dng".into();
    options.output_bit_depth = 16;
    assert_eq!(output_ending(&options).1, "dng");
    assert!(validate_start_input(&options, false).is_ok());
    assert!(output_format_is_valid("dng"));

    let mut engine: crate::types::EngineInfo = serde_json::from_value(json!({
        "protocol_version": 1, "minimum_protocol_version": 1, "engine_id": "test",
        "engine_version": "test", "features": ["image", "image_16bit"],
        "model_formats": [], "video_engines": []
    }))
    .unwrap();
    // An engine that reads 16-bit pictures but has no DNG writer is refused in a sentence.
    let refusal = validate_bit_depth_engine(&options, Some(&engine))
        .unwrap_err()
        .to_string();
    assert!(refusal.contains("cannot save DNG"), "{refusal}");
    assert!(validate_bit_depth_engine(&options, None).is_err());
    engine.features.push("image_dng".into());
    assert!(validate_bit_depth_engine(&options, Some(&engine)).is_ok());
    // The same photo as a PNG needs no such feature.
    options.output_format = "png".into();
    engine.features.retain(|feature| feature != "image_dng");
    assert!(validate_bit_depth_engine(&options, Some(&engine)).is_ok());
}

#[test]
fn only_camera_raw_files_are_raw_photos() {
    for path in [
        "/p/a.dng", "/p/A.DNG", "/p/b.CR3", "/p/c.nef", "/p/d.ARW", "/p/e.raf", "/p/f.orf",
        "/p/g.rw2", "/p/h.pef", "/p/i.3fr",
    ] {
        assert!(is_raw_photo(path), "{path}");
    }
    for path in [
        "/p/a.jpg",
        "/p/b.png",
        "/p/c.tif",
        "/p/d.heic",
        "/p/e.webp",
        "/p/raw",
        "/p/dng",
        "",
        "/p/a.dng.jpg",
    ] {
        assert!(!is_raw_photo(path), "{path}");
    }
    // Every RAW extension the window accepts is one the engine decides is RAW.
    for extension in RAW_EXTENSIONS {
        assert!(IMAGE_EXTENSIONS.contains(extension), "{extension}");
    }
}

#[test]
fn a_dng_job_with_a_step_that_sets_alpha_saves_in_png_at_16_bit() {
    crate::steps::testing::with_steps(vec![crate::steps::testing::cutout()], || {
        let mut photo = input("upscale");
        photo.output_format = "dng".into();
        photo.output_bit_depth = 16;
        photo.step_stages = vec![cutout_stage(Some("cutout_ready"))];
        keep_alpha_output_format(&mut photo);
        assert_eq!(
            (photo.output_format.as_str(), photo.output_bit_depth),
            ("png", 16)
        );
        // Without such a step the DNG stays a 16-bit DNG.
        let mut plain = input("upscale");
        plain.output_format = "dng".into();
        plain.output_bit_depth = 16;
        keep_alpha_output_format(&mut plain);
        assert_eq!(
            (plain.output_format.as_str(), plain.output_bit_depth),
            ("dng", 16)
        );
    });
}

#[test]
fn a_cut_out_alone_is_named_cutout() {
    let background = StepStageSelection {
        step: "remove_background".into(),
        model_id: Some("birefnet_general".into()),
        ..StepStageSelection::default()
    };
    let mut cutout = input("denoise");
    cutout.model_id = String::new();
    cutout.fix_stages = Vec::new();
    cutout.step_stages = vec![background.clone()];
    cutout.output_format = "png".into();
    assert_eq!(output_ending(&cutout), ("_cutout".to_owned(), "png"));

    let mut with_fix = cutout.clone();
    with_fix.fix_stages = vec![crate::types::FixStageSelection {
        fix: "noise".into(),
        model_id: "denoise_realplksr_1x".into(),
        ..Default::default()
    }];
    assert_eq!(output_ending(&with_fix).0, "_denoised");

    let mut upscale = input("upscale");
    upscale.output_scale = 4;
    upscale.step_stages = vec![background];
    assert_eq!(output_ending(&upscale).0, "_upscaled_4x");

    let mut grain_only = input("denoise");
    grain_only.model_id = String::new();
    grain_only.step_stages = vec![grain_stage(json!({}), None)];
    assert_eq!(output_ending(&grain_only).0, "_denoised");
}

#[test]
fn restore_with_only_a_step_plans_a_one_times_job_without_a_main_model() {
    crate::steps::testing::with_steps(vec![crate::steps::testing::cutout()], || {
        let directory = tempfile::tempdir().unwrap();
        let state = cutout_state(directory.path());
        let mut alone = input("denoise");
        alone.model_id = String::new();
        alone.output_scale = 1;
        let refusal = validate_start_input(&alone, true).unwrap_err().to_string();
        assert!(refusal.contains("Nothing to run"), "{refusal}");

        for stage in [
            grain_stage(json!({}), None),
            cutout_stage(Some("cutout_ready")),
        ] {
            alone.step_stages = vec![stage];
            assert!(validate_start_input(&alone, true).is_ok());
            let selection = resolve_model_selection(&state, &alone).unwrap();
            let ModelSelection::Image {
                model_id,
                path,
                skip_upscale,
                native_scale,
                ..
            } = &selection
            else {
                panic!("expected an image plan");
            };
            assert!(*skip_upscale && model_id.is_empty() && path.is_empty());
            assert_eq!(*native_scale, 1);
            let message = build_job_message(
                "job",
                &photo_media(),
                Path::new("/out/photo_denoised.png"),
                Path::new("/work"),
                &alone,
                &selection,
            )
            .unwrap();
            assert_eq!(message["data"]["model_path"], "");
            assert_eq!(message["data"]["output_scale"], 1);
            let stages = message["data"]["stages"].as_array().unwrap();
            assert_eq!(stages.len(), 1);
            assert_eq!(stages[0]["step"], alone.step_stages[0].step);
        }
    });
}

#[test]
fn a_stage_mask_must_be_a_file_the_user_granted() {
    let directory = tempfile::tempdir().unwrap();
    let state = AppState::from_paths(AppPaths::under(directory.path())).unwrap();
    let mask = std::fs::canonicalize(directory.path())
        .unwrap()
        .join("mask.png");
    fs::write(&mask, b"png").unwrap();
    let mask_text = mask.to_string_lossy().into_owned();

    let mut stepped = input("upscale");
    stepped.step_stages = vec![grain_stage(json!({}), Some(&mask_text))];
    let mut fixed = input("upscale");
    fixed.fix_stages = vec![crate::types::FixStageSelection {
        fix: "noise".into(),
        model_id: "scunet_color_real_psnr".into(),
        mask_path: Some(mask_text.clone()),
        ..Default::default()
    }];
    assert!(validate_start(&stepped, &state).is_err());
    assert!(check_stage_masks_granted(&fixed, &state).is_err());
    state.grants.grant_media_file(&mask);
    assert!(validate_start(&stepped, &state).is_ok());
    assert!(check_stage_masks_granted(&fixed, &state).is_ok());
    state.grants.revoke_media_file(&mask);
    assert!(validate_start(&stepped, &state).is_err());
}

#[test]
fn image_pipeline_stages_place_step_stages_by_their_phase() {
    let mut photo = input("upscale");
    photo.step_stages = vec![grain_stage(
        json!({"strength": 40, "seed": 7}),
        Some("/in/mask.png"),
    )];
    let fix = vec![ResolvedImageStage {
        kind: "restore",
        fix: "noise".into(),
        model_id: "scunet_color_real_psnr".into(),
        path: "/models/scunet.pth".into(),
        params: None,
        mask_path: None,
    }];
    let kinds = |stages: &[crate::protocol::PipelineStageRequest]| {
        stages
            .iter()
            .map(|stage| stage.kind.clone().unwrap_or_default())
            .collect::<Vec<_>>()
    };
    let stages = image_pipeline_stages(
        &fix,
        &[],
        "span_photo_x4",
        "/models/span.pth",
        false,
        &photo,
    );
    assert_eq!(kinds(&stages), vec!["restore", "upscale", "grain"]);
    let grain = serde_json::to_value(&stages[2]).unwrap();
    assert_eq!(
        grain,
        json!({
            "kind": "grain",
            "step": "grain",
            "params": {"strength": 40, "seed": 7},
            "mask_path": "/in/mask.png"
        })
    );
    let one_times = image_pipeline_stages(&fix, &[], "", "", true, &photo);
    assert_eq!(kinds(&one_times), vec!["restore", "grain"]);
}

#[test]
fn typed_job_requests_match_fixtures_and_validate_against_schema() {
    let schema: serde_json::Value = serde_json::from_str(include_str!(
        "../../../../protocol/worker-protocol.schema.json"
    ))
    .unwrap();
    let validator = jsonschema::validator_for(&schema).unwrap();
    let fixtures: serde_json::Value = serde_json::from_str(include_str!(
        "../../../../tests/fixtures/job_request_samples.json"
    ))
    .unwrap();

    let image_media = |path: &str, name: &str| crate::types::MediaItem {
        id: "media".into(),
        path: path.into(),
        name: name.into(),
        kind: "image".into(),
        width: 1920,
        height: 1080,
        frame_count: 1,
        fps: 0.0,
        image_sequence: false,
        beside_folder: None,
        sequence_fps: None,
        duration_seconds: 0.0,
        preview_data_url: String::new(),
        thumbnail_data_url: String::new(),
        probe_status: "ready".into(),
        hdr_format: String::new(),
        audio_warning: String::new(),
        has_audio: false,
        field_order: String::new(),
        repair_marks: 0,
        repair_rev: 0,
        remove_marks: 0,
        remove_rev: 0,
        step_areas: Default::default(),
        own_settings: None,
        scan: None,
        skip_reason: None,
        source_format: None,
        bits: None,
        raw_cfa: None,
        fits: None,
        remove_generative: None,
        proxy: None,
        probe_error_code: None,
        repair_found: 0,
        error: String::new(),
        selected: true,
    };

    let mut upscale_input = input("upscale");
    upscale_input.model_id = "span_photo_x4".into();
    let upscale_selection = ModelSelection::Image {
        model_id: "span_photo_x4".into(),
        path: "/models/span.safetensors".into(),
        approved_checkpoint_sha256: None,
        preprocess: vec![
            ResolvedImageStage {
                kind: "restore",
                fix: "blur".into(),
                model_id: "nafnet_gopro_deblur".into(),
                path: "/models/nafnet.pth".into(),
                params: None,
                mask_path: None,
            },
            ResolvedImageStage {
                kind: "deblock",
                fix: "jpeg".into(),
                model_id: "fbcnn_color".into(),
                path: "/models/fbcnn.pth".into(),
                params: None,
                mask_path: None,
            },
        ],
        step_models: Vec::new(),
        native_scale: 4,
        skip_upscale: false,
        interpolation: None,
        audio_denoise: None,
    };

    let mut restore_input = input("denoise");
    restore_input.model_id = "scunet_color_real_psnr".into();
    restore_input.output_scale = 1;
    restore_input.fix_stages = vec![
        crate::types::FixStageSelection {
            fix: "jpeg".into(),
            model_id: "fbcnn_color".into(),
            ..Default::default()
        },
        crate::types::FixStageSelection {
            fix: "noise".into(),
            model_id: "scunet_color_real_psnr".into(),
            ..Default::default()
        },
    ];
    let restore_selection = ModelSelection::Image {
        model_id: "scunet_color_real_psnr".into(),
        path: "/models/scunet.pth".into(),
        approved_checkpoint_sha256: None,
        preprocess: vec![ResolvedImageStage {
            kind: "deblock",
            fix: "jpeg".into(),
            model_id: "fbcnn_color".into(),
            path: "/models/fbcnn.pth".into(),
            params: None,
            mask_path: None,
        }],
        step_models: Vec::new(),
        native_scale: 1,
        skip_upscale: false,
        interpolation: None,
        audio_denoise: None,
    };

    let mut params_input = input("upscale");
    params_input.model_id = "span_photo_x4".into();
    params_input.output_scale = 2;
    let params_selection = ModelSelection::Image {
        model_id: "span_photo_x4".into(),
        path: "/models/span.safetensors".into(),
        approved_checkpoint_sha256: None,
        preprocess: vec![ResolvedImageStage {
            kind: "restore",
            fix: "noise".into(),
            model_id: "scunet_color_real_psnr".into(),
            path: "/models/scunet.pth".into(),
            params: Some(serde_json::Map::from_iter([(
                "strength".into(),
                json!(0.5),
            )])),
            mask_path: Some("/in/mask.png".into()),
        }],
        step_models: Vec::new(),
        native_scale: 4,
        skip_upscale: false,
        interpolation: None,
        audio_denoise: None,
    };

    let mut grain_input = input("upscale");
    grain_input.model_id = "span_photo_x4".into();
    grain_input.output_scale = 2;
    grain_input.step_stages = vec![grain_stage(
        json!({"strength": 40, "seed": 7}),
        Some("/in/mask.png"),
    )];
    let grain_selection = ModelSelection::Image {
        model_id: "span_photo_x4".into(),
        path: "/models/span.safetensors".into(),
        approved_checkpoint_sha256: None,
        preprocess: vec![ResolvedImageStage {
            kind: "restore",
            fix: "noise".into(),
            model_id: "scunet_color_real_psnr".into(),
            path: "/models/scunet.pth".into(),
            params: None,
            mask_path: None,
        }],
        step_models: Vec::new(),
        native_scale: 4,
        skip_upscale: false,
        interpolation: None,
        audio_denoise: None,
    };

    let work = Path::new("/work/scratch");
    // Restore with nothing but a step that brings its catalog model, as background removal
    // alone will run; the step exists only in this test (`steps::testing::cutout`).
    let mut step_alone_input = input("denoise");
    step_alone_input.model_id = String::new();
    step_alone_input.output_scale = 1;
    step_alone_input.step_stages = vec![cutout_stage(Some("test_cutout_model"))];
    let step_alone_selection = ModelSelection::Image {
        model_id: String::new(),
        path: String::new(),
        approved_checkpoint_sha256: None,
        preprocess: Vec::new(),
        step_models: vec![ResolvedStepModel {
            step: "test_cutout".into(),
            model_id: "test_cutout_model".into(),
            path: "/models/test-cutout.safetensors".into(),
        }],
        native_scale: 1,
        skip_upscale: true,
        interpolation: None,
        audio_denoise: None,
    };
    let step_alone_sample =
        crate::steps::testing::with_steps(vec![crate::steps::testing::cutout()], || {
            build_job_message(
                "sample-image-step-alone",
                &image_media("/in/portrait.png", "portrait.png"),
                Path::new("/out/portrait_denoised.png"),
                work,
                &step_alone_input,
                &step_alone_selection,
            )
            .unwrap()
        });

    let mut fbf_video_input = input("video");
    fbf_video_input.model_id = "span_photo_x4".into();
    fbf_video_input.deflicker = true;
    fbf_video_input.deflicker_window = 5;
    fbf_video_input.video_interpolation = "x2".into();
    fbf_video_input.video_interpolation_order = "before_upscale".into();
    fbf_video_input.video_clean_audio = true;
    let fbf_video_selection = ModelSelection::Image {
        model_id: "span_photo_x4".into(),
        path: "/models/span.safetensors".into(),
        approved_checkpoint_sha256: None,
        preprocess: Vec::new(),
        step_models: Vec::new(),
        native_scale: 4,
        skip_upscale: false,
        interpolation: Some(ResolvedBundle {
            model_id: "rife_4_26".into(),
            bundle_dir: "/models/rife_4_26".into(),
        }),
        audio_denoise: Some(ResolvedBundle {
            model_id: "deepfilternet3".into(),
            bundle_dir: "/models/deepfilternet3".into(),
        }),
    };

    let mut slow_video_input = input("video");
    slow_video_input.model_id = "span_photo_x4".into();
    slow_video_input.video_interpolation = "x2".into();
    slow_video_input.video_slow_motion = true;
    let slow_video_selection = ModelSelection::Image {
        model_id: "span_photo_x4".into(),
        path: "/models/span.safetensors".into(),
        approved_checkpoint_sha256: None,
        preprocess: Vec::new(),
        step_models: Vec::new(),
        native_scale: 4,
        skip_upscale: false,
        interpolation: Some(ResolvedBundle {
            model_id: "rife_4_26".into(),
            bundle_dir: "/models/rife_4_26".into(),
        }),
        audio_denoise: None,
    };

    let mut temporal_input = input("video");
    temporal_input.video_model_id = "seedvr2_3b".into();
    temporal_input.video_target_resolution = 1080;
    temporal_input.video_low_memory = true;
    let temporal_selection = ModelSelection::Temporal {
        model_id: "seedvr2_3b".into(),
        engine_kind: "seedvr2".into(),
        bundle_dir: "/models/seedvr2".into(),
        temporal_window: 9,
        temporal_overlap: 2,
        audio_denoise: None,
    };
    let mut silent_video = video_media();
    silent_video.has_audio = false;

    let catalog_edit_model = crate::editing::EditModel {
        model_id: "qwen_edit_2511_q2_k".into(),
        kind: None,
        speed: None,
        task: None,
        name: "Qwen Image Edit 2511".into(),
        family: "qwen-image-edit-2511".into(),
        description: None,
        quantization: "Q2_K".into(),
        runtime: None,
        support_tier: None,
        fast_steps: None,
        use_flash_attention: None,
        licenses: Vec::new(),
        variant_name: None,
        alternative_to: None,
        files: Vec::new(),
        min_unified_memory_gb: 24,
        min_vram_gb: 8,
        cpu_only: false,
        cpu_fallback: false,
        peak_unified_bytes: 0,
        peak_unified_quick_bytes: None,
        default_steps: 40,
        cfg_scale: 2.5,
        max_references: 2,
        author: String::new(),
        license_name: String::new(),
        license_url: String::new(),
        source_url: String::new(),
        commercial_use_allowed: None,
        attribution_required: false,
        terms_acceptance_required: false,
        automated_download_allowed: true,
        availability: String::new(),
        expected_size_bytes: None,
        installed: true,
        total_size_bytes: 0,
    };
    let catalog_edit_input = crate::editing::StartEditInput {
        then_upscale: false,
        then_scale: None,
        media_id: "media".into(),
        media_ids: Vec::new(),
        launch_ids: Vec::new(),
        model_id: "qwen_edit_2511_q2_k".into(),
        prompt: "Replace the sky with sunset clouds.".into(),
        runtime_path: "/bin/sd-cli".into(),
        device: "mps".into(),
        max_dimension: 512,
        steps: 40,
        seed: 42,
        accepted_terms: false,
        output_directory: "/out".into(),
        ask_output_directory: None,
        edit_text_encoder: "auto".into(),
        edit_vae: "auto".into(),
        edit_vram_limit_mb: None,
        edit_allow_any_size: None,
        edit_allow_over_minimum: None,
        speed: "full".into(),
        reference_ids: Vec::new(),
        expand: None,
        user_loras: Vec::new(),
    };
    let custom_edit_model = crate::editing::EditModel {
        model_id: "__custom__".into(),
        family: "flux2-klein".into(),
        ..catalog_edit_model.clone()
    };
    let custom_edit_input = crate::editing::StartEditInput {
        then_upscale: false,
        then_scale: None,
        media_id: "media".into(),
        media_ids: Vec::new(),
        launch_ids: Vec::new(),
        model_id: "__custom__".into(),
        prompt: "Make it warmer.".into(),
        runtime_path: "/bin/sd-cli".into(),
        device: "mps".into(),
        max_dimension: 768,
        steps: 4,
        seed: 7,
        accepted_terms: false,
        output_directory: "/out".into(),
        ask_output_directory: None,
        edit_text_encoder: "auto".into(),
        edit_vae: "auto".into(),
        edit_vram_limit_mb: None,
        edit_allow_any_size: None,
        edit_allow_over_minimum: None,
        speed: "full".into(),
        reference_ids: Vec::new(),
        expand: None,
        user_loras: Vec::new(),
    };
    let custom_files = std::collections::BTreeMap::from([
        ("diffusion".into(), "/custom/flux.gguf".into()),
        ("text_encoder".into(), "/custom/te.gguf".into()),
        ("vae".into(), "/custom/vae.safetensors".into()),
    ]);

    let generated = [
        (
            "image_upscale_fixes",
            build_job_message(
                "sample-image-upscale",
                &image_media("/in/photo.png", "photo.png"),
                Path::new("/out/photo_upscaled_4x.png"),
                work,
                &upscale_input,
                &upscale_selection,
            )
            .unwrap(),
        ),
        (
            "image_same_size_restore",
            build_job_message(
                "sample-image-restore",
                &image_media("/in/noisy.png", "noisy.png"),
                Path::new("/out/noisy_denoised.png"),
                work,
                &restore_input,
                &restore_selection,
            )
            .unwrap(),
        ),
        (
            "image_stage_params_and_mask",
            build_job_message(
                "sample-image-stage-params",
                &image_media("/in/masked.png", "masked.png"),
                Path::new("/out/masked_upscaled_2x.png"),
                work,
                &params_input,
                &params_selection,
            )
            .unwrap(),
        ),
        (
            "image_modelless_grain_step",
            build_job_message(
                "sample-image-grain",
                &image_media("/in/grain.png", "grain.png"),
                Path::new("/out/grain_upscaled_2x.png"),
                work,
                &grain_input,
                &grain_selection,
            )
            .unwrap(),
        ),
        (
            "image_target_size_print_with_ppi",
            build_job_message(
                "sample-image-target",
                &image_media("/in/photo.png", "photo.png"),
                Path::new("/out/photo_30x20cm.png"),
                work,
                &target_input(print_size()),
                &image_selection(false),
            )
            .unwrap(),
        ),
        ("image_step_with_model_alone", step_alone_sample),
        (
            "video_interpolation_deflicker_audio",
            build_job_message(
                "sample-video-fbf",
                &video_media(),
                Path::new("/out/clip_video_4x.mp4"),
                work,
                &fbf_video_input,
                &fbf_video_selection,
            )
            .unwrap(),
        ),
        (
            "video_slow_motion",
            build_job_message(
                "sample-video-slow",
                &video_media(),
                Path::new("/out/clip_video_4x_slow.mp4"),
                work,
                &slow_video_input,
                &slow_video_selection,
            )
            .unwrap(),
        ),
        (
            "video_temporal_model",
            build_job_message(
                "sample-video-temporal",
                &silent_video,
                Path::new("/out/clip_video_1080px.mp4"),
                work,
                &temporal_input,
                &temporal_selection,
            )
            .unwrap(),
        ),
        (
            "edit_catalog_model",
            serde_json::to_value(build_edit_request(
                "sample-edit-catalog",
                "/in/photo.png",
                Path::new("/out/photo_localsr_edit_sample.png"),
                &catalog_edit_model,
                "/models/qwen-image-edit-2511".into(),
                Path::new("/bin/sd-cli"),
                &catalog_edit_input,
                None,
                0,
                false,
                false,
                None,
                None,
                Vec::new(),
                None,
                Vec::new(),
            ))
            .unwrap(),
        ),
        (
            "edit_lightning",
            serde_json::to_value(build_edit_request(
                "sample-edit-lightning",
                "/in/photo.png",
                Path::new("/out/photo_localsr_edit_quick.png"),
                &catalog_edit_model,
                "/models/qwen-image-edit-2511".into(),
                Path::new("/bin/sd-cli"),
                &crate::editing::StartEditInput {
                    speed: "lightning".into(),
                    ..catalog_edit_input.clone()
                },
                None,
                0,
                false,
                false,
                Some(Path::new(
                    "/models/qwen-image-edit-2511/Qwen-Image-Edit-2511-Lightning-4steps-V1.0-bf16.safetensors",
                )),
                None,
                Vec::new(),
                None,
                Vec::new(),
            ))
            .unwrap(),
        ),
        (
            "edit_custom_model",
            serde_json::to_value(build_edit_request(
                "sample-edit-custom",
                "/in/photo.png",
                Path::new("/out/photo_localsr_edit_custom.png"),
                &custom_edit_model,
                String::new(),
                Path::new("/bin/sd-cli"),
                &custom_edit_input,
                Some(custom_files),
                0,
                false,
                false,
                None,
                None,
                Vec::new(),
                None,
                Vec::new(),
            ))
            .unwrap(),
        ),
    ];

    assert_eq!(
        generated.len(),
        fixtures.as_object().unwrap().len(),
        "fixture sample count must match Rust sample set"
    );
    for (name, sample) in generated {
        let errors: Vec<String> = validator
            .iter_errors(&sample)
            .map(|error| error.to_string())
            .collect();
        assert!(errors.is_empty(), "{name} failed schema: {errors:?}");
        assert_eq!(sample, fixtures[name], "{name} drifted from fixture");
        let round_trip: crate::protocol::WorkerJobRequest =
            serde_json::from_value(sample.clone()).unwrap();
        assert_eq!(serde_json::to_value(round_trip).unwrap(), sample, "{name}");
    }
}

#[test]
fn plan_job_checked_resolves_stages_from_app_state() {
    let directory = tempfile::tempdir().unwrap();
    let paths = AppPaths::under(directory.path());
    let state = AppState::from_paths(paths).unwrap();

    let upscale_settings = UiSettings {
        task: "upscale".into(),
        selected_model_id: "span_photo_x4".into(),
        output_scale: 4,
        fix_stages: vec![crate::types::FixStageSelection {
            fix: "jpeg".into(),
            model_id: "fbcnn_color".into(),
            ..Default::default()
        }],
        ..UiSettings::default()
    };
    let upscale_plan =
        plan_job_checked(&state, upscale_settings, PlanJobOptions::default()).unwrap();
    assert_eq!(upscale_plan.len(), 2);
    assert_eq!(upscale_plan[0].kind, "deblock");
    assert_eq!(upscale_plan[0].model_id.as_deref(), Some("fbcnn_color"));
    assert_eq!(upscale_plan[1].kind, "upscale");
    assert_eq!(upscale_plan[1].model_id.as_deref(), Some("span_photo_x4"));

    let temporal_settings = UiSettings {
        task: "video".into(),
        video_task: "upscale".into(),
        selected_video_model_id: "flashvsr_v11".into(),
        video_clean_audio: true,
        output_scale: 4,
        ..UiSettings::default()
    };
    let temporal_plan =
        plan_job_checked(&state, temporal_settings, PlanJobOptions::default()).unwrap();
    assert_eq!(
        temporal_plan
            .iter()
            .map(|stage| stage.kind.as_str())
            .collect::<Vec<_>>(),
        vec!["audio_denoise", "video"]
    );

    let edit_settings = UiSettings {
        task: "edit".into(),
        edit_model_id: "qwen_edit_2511_q4_k_m".into(),
        ..UiSettings::default()
    };
    let edit_plan = plan_job_checked(&state, edit_settings, PlanJobOptions::default()).unwrap();
    assert_eq!(edit_plan.len(), 1);
    assert_eq!(edit_plan[0].kind, "edit");
    assert_eq!(
        edit_plan[0].edit_model_id.as_deref(),
        Some("qwen_edit_2511_q4_k_m")
    );
}

#[test]
fn stay_awake_follows_queue_activity_preference_and_shutdown() {
    let directory = tempfile::tempdir().unwrap();
    let paths = crate::paths::AppPaths::under(directory.path());
    fs::create_dir_all(&paths.next_root).unwrap();
    fs::create_dir_all(&paths.model_root).unwrap();
    let state = AppState::from_paths(paths).unwrap();
    assert!(!state.stay_awake.is_held());

    {
        let database = lock(&state.database).unwrap();
        database
            .insert_media("m1", "/in/photo.png", "photo.png", "image")
            .unwrap();
        database
            .insert_job(
                "j1",
                "m1",
                r#"{"type":"job_request","data":{"output_path":"/out/photo.png"}}"#,
            )
            .unwrap();
    }
    crate::stay_awake::sync(&state);
    assert!(state.stay_awake.is_held());

    apply_preference(&state, "keep_awake", &json!(false)).unwrap();
    assert!(!state.stay_awake.is_held());

    apply_preference(&state, "keep_awake", &json!(true)).unwrap();
    assert!(state.stay_awake.is_held());

    cancel_jobs_checked(&state, false).unwrap();
    assert!(!state.stay_awake.is_held());

    lock(&state.database)
        .unwrap()
        .insert_job(
            "j2",
            "m1",
            r#"{"type":"job_request","data":{"output_path":"/out/photo2.png"}}"#,
        )
        .unwrap();
    crate::stay_awake::sync(&state);
    assert!(state.stay_awake.is_held());

    crate::worker::shutdown(&state);
    assert!(!state.stay_awake.is_held());
}

#[test]
fn precision_auto_validates_and_falls_back_to_fp32_without_engine_feature() {
    let mut settings = UiSettings::default();
    assert_eq!(settings.precision, "auto");
    assert!(validate_settings(&settings).is_ok());

    for valid in ["auto", "fp32", "fp16", "bf16"] {
        settings.precision = valid.into();
        assert!(validate_settings(&settings).is_ok(), "{valid}");
    }
    settings.precision = "fp8".into();
    assert!(validate_settings(&settings).is_err());

    let mut auto_input = input("upscale");
    auto_input.precision = "auto".into();
    auto_input.device = "directml:0".into();
    auto_input.automatic_device = true;
    let selection = ModelSelection::Image {
        model_id: "span_photo_x4".into(),
        path: "/models/span.pth".into(),
        approved_checkpoint_sha256: None,
        preprocess: vec![],
        step_models: Vec::new(),
        native_scale: 4,
        skip_upscale: false,
        interpolation: None,
        audio_denoise: None,
    };
    let media = crate::types::MediaItem {
        id: "media".into(),
        path: "/in/photo.png".into(),
        name: "photo.png".into(),
        kind: "image".into(),
        width: 100,
        height: 100,
        frame_count: 1,
        fps: 0.0,
        image_sequence: false,
        beside_folder: None,
        sequence_fps: None,
        duration_seconds: 0.0,
        preview_data_url: String::new(),
        thumbnail_data_url: String::new(),
        probe_status: "ready".into(),
        hdr_format: String::new(),
        audio_warning: String::new(),
        has_audio: false,
        field_order: String::new(),
        repair_marks: 0,
        repair_rev: 0,
        remove_marks: 0,
        remove_rev: 0,
        step_areas: Default::default(),
        own_settings: None,
        scan: None,
        skip_reason: None,
        source_format: None,
        bits: None,
        raw_cfa: None,
        fits: None,
        remove_generative: None,
        proxy: None,
        probe_error_code: None,
        repair_found: 0,
        error: String::new(),
        selected: true,
    };

    // Older engine (no engine info or missing "precision_auto") receives "fp32" instead of "auto".
    let no_engine_msg = build_job_message_for_engine(
        "j1",
        &media,
        Path::new("/out/a.png"),
        Path::new("/work"),
        &auto_input,
        &selection,
        None,
    )
    .unwrap();
    assert_eq!(no_engine_msg["data"]["precision"], "fp32");
    assert!(no_engine_msg["data"].get("automatic_device").is_none());

    let mut engine = crate::types::EngineInfo {
        protocol_version: 1,
        minimum_protocol_version: 1,
        engine_id: "test".into(),
        engine_version: "0.6.2".into(),
        features: vec!["image".into()],
        model_formats: vec![],
        video_engines: vec![],
    };
    let old_engine_msg = build_job_message_for_engine(
        "j2",
        &media,
        Path::new("/out/a.png"),
        Path::new("/work"),
        &auto_input,
        &selection,
        Some(&engine),
    )
    .unwrap();
    assert_eq!(old_engine_msg["data"]["precision"], "fp32");
    assert!(old_engine_msg["data"].get("automatic_device").is_none());

    // Capable engine receives "auto".
    engine.features.push("precision_auto".into());
    engine.features.push("automatic_device".into());
    let new_engine_msg = build_job_message_for_engine(
        "j3",
        &media,
        Path::new("/out/a.png"),
        Path::new("/work"),
        &auto_input,
        &selection,
        Some(&engine),
    )
    .unwrap();
    assert_eq!(new_engine_msg["data"]["precision"], "auto");
    assert_eq!(new_engine_msg["data"]["automatic_device"], true);

    let mut video_input = auto_input.clone();
    video_input.task = "video".into();
    let video_msg = build_job_message_for_engine(
        "j-video",
        &media,
        Path::new("/out/a.mp4"),
        Path::new("/work"),
        &video_input,
        &selection,
        Some(&engine),
    )
    .unwrap();
    assert_eq!(video_msg["data"]["automatic_device"], true);
    video_input.automatic_device = false;
    let explicit = build_job_message_for_engine(
        "j-explicit",
        &media,
        Path::new("/out/a.mp4"),
        Path::new("/work"),
        &video_input,
        &selection,
        Some(&engine),
    )
    .unwrap();
    assert!(explicit["data"].get("automatic_device").is_none());

    // Explicit fp16 is unchanged even for an older engine.
    let mut fp16_input = input("upscale");
    fp16_input.precision = "fp16".into();
    let fp16_msg = build_job_message_for_engine(
        "j4",
        &media,
        Path::new("/out/a.png"),
        Path::new("/work"),
        &fp16_input,
        &selection,
        None,
    )
    .unwrap();
    assert_eq!(fp16_msg["data"]["precision"], "fp16");
}

#[cfg(unix)]
#[test]
fn preview_regions_refuses_ungranted_originals_and_non_owned_outputs() {
    let directory = tempfile::tempdir().unwrap();
    let root = fs::canonicalize(directory.path()).unwrap();
    let state = AppState::from_paths(AppPaths::under(&root.join("app"))).unwrap();
    let photo = root.join("photo.png");
    let stranger = root.join("stranger.png");
    let private = root.join("private.png");
    let output = root.join("out.png");
    let other_output = root.join("other_out.png");
    for file in [&photo, &stranger, &private, &output, &other_output] {
        fs::write(file, b"png").unwrap();
    }
    state.grants.grant_media_file(&photo);
    *lock(&state.engine).unwrap() = Some(crate::types::EngineInfo {
        protocol_version: 1,
        minimum_protocol_version: 1,
        engine_id: "test".into(),
        engine_version: "1".into(),
        features: vec!["compare_regions".into(), "preview_regions".into()],
        model_formats: vec![],
        video_engines: vec![],
    });
    {
        let db = lock(&state.database).unwrap();
        db.insert_media("m", photo.to_str().unwrap(), "photo.png", "image")
            .unwrap();
        db.update_media_probe(
            photo.to_str().unwrap(),
            "image",
            3264,
            4896,
            1,
            0.0,
            0.0,
            "thumb",
            "",
            "",
            true,
            "",
        )
        .unwrap();
        db.insert_media("s", stranger.to_str().unwrap(), "stranger.png", "image")
            .unwrap();
        db.update_media_probe(
            stranger.to_str().unwrap(),
            "image",
            3264,
            4896,
            1,
            0.0,
            0.0,
            "thumb",
            "",
            "",
            true,
            "",
        )
        .unwrap();
        db.insert_job("job-m", "m", "{}").unwrap();
        db.finish_job("job-m", "completed", output.to_str().unwrap(), "")
            .unwrap();
        db.insert_job("job-s", "s", "{}").unwrap();
        db.finish_job("job-s", "completed", other_output.to_str().unwrap(), "")
            .unwrap();
    }
    let region = crate::compare::Region {
        x: 0,
        y: 0,
        width: 100,
        height: 100,
        target_width: 200,
        target_height: 200,
    };

    // Ungranted original media is refused.
    assert!(request_preview_regions_checked(
        &state,
        "s",
        0,
        &crate::compare::PairRegions {
            original: Some(region),
            showing: None,
            against: None,
        },
    )
    .is_err());

    // Unknown media is refused.
    assert!(request_preview_regions_checked(
        &state,
        "missing",
        0,
        &crate::compare::PairRegions {
            original: Some(region),
            showing: None,
            against: None,
        },
    )
    .is_err());

    // Non-owned job output (job-s belongs to media "s", not "m") is refused.
    {
        let mut runtime = lock(&state.runtime).unwrap();
        runtime.comparison_pair = crate::types::ComparisonPair {
            media_id: "m".into(),
            generation: 1,
            showing: crate::types::ComparisonSlot {
                target_id: "job-s".into(),
                output_path: other_output.to_string_lossy().into_owned(),
                preview_data_url: "asset://other".into(),
                width: 3264,
                height: 4896,
                preview_width: 1365,
                preview_height: 2048,
                ..Default::default()
            },
            against: crate::types::ComparisonSlot {
                target_id: "original".into(),
                width: 3264,
                height: 4896,
                ..Default::default()
            },
            ..Default::default()
        };
    }
    assert!(request_preview_regions_checked(
        &state,
        "m",
        1,
        &crate::compare::PairRegions {
            original: None,
            showing: Some(region),
            against: None,
        },
    )
    .is_err());

    // Granted original + owned job output succeed; symlink replacement is refused.
    {
        let mut runtime = lock(&state.runtime).unwrap();
        runtime.comparison_pair.showing.target_id = "job-m".into();
        runtime.comparison_pair.showing.output_path = output.to_string_lossy().into_owned();
    }
    assert!(request_preview_regions_checked(
        &state,
        "m",
        1,
        &crate::compare::PairRegions {
            original: Some(region),
            showing: Some(region),
            against: None,
        },
    )
    .is_ok());

    fs::remove_file(&photo).unwrap();
    std::os::unix::fs::symlink(&private, &photo).unwrap();
    assert!(request_preview_regions_checked(
        &state,
        "m",
        1,
        &crate::compare::PairRegions {
            original: Some(region),
            showing: None,
            against: None,
        },
    )
    .is_err());

    // An engine without preview regions skips without error after auth passes.
    fs::remove_file(&photo).unwrap();
    fs::write(&photo, b"png").unwrap();
    lock(&state.engine)
        .unwrap()
        .as_mut()
        .unwrap()
        .features
        .clear();
    assert!(request_preview_regions_checked(
        &state,
        "m",
        1,
        &crate::compare::PairRegions {
            original: Some(region),
            showing: Some(region),
            against: None,
        },
    )
    .is_ok());
    assert!(clear_preview_regions_checked(&state).is_ok());
}

#[cfg(unix)]
#[test]
fn preview_regions_go_only_to_an_engine_that_has_them() {
    let directory = tempfile::tempdir().unwrap();
    let root = fs::canonicalize(directory.path()).unwrap();
    let state = AppState::from_paths(AppPaths::under(&root.join("app"))).unwrap();
    let photo = root.join("photo.png");
    fs::write(&photo, b"png").unwrap();
    state.grants.grant_media_file(&photo);
    {
        let db = lock(&state.database).unwrap();
        db.insert_media("m", photo.to_str().unwrap(), "photo.png", "image")
            .unwrap();
        db.update_media_probe(
            photo.to_str().unwrap(),
            "image",
            3264,
            4896,
            1,
            0.0,
            0.0,
            "thumb",
            "",
            "",
            true,
            "",
        )
        .unwrap();
    }
    let (sender, receiver) = std::sync::mpsc::channel();
    *lock(&state.worker.sender).unwrap() = Some(sender);
    let region = crate::compare::Region {
        x: 0,
        y: 0,
        width: 100,
        height: 100,
        target_width: 200,
        target_height: 200,
    };
    let regions = crate::compare::PairRegions {
        original: Some(region),
        showing: None,
        against: None,
    };
    let engine = |features: &[&str]| crate::types::EngineInfo {
        protocol_version: 1,
        minimum_protocol_version: 1,
        engine_id: "test".into(),
        engine_version: "1".into(),
        features: features.iter().map(|f| (*f).to_string()).collect(),
        model_formats: vec![],
        video_engines: vec![],
    };

    // A 0.6 engine knows Compare regions but would drop these slots unanswered.
    *lock(&state.engine).unwrap() = Some(engine(&["compare_regions"]));
    request_preview_regions_checked(&state, "m", 0, &regions).unwrap();
    clear_preview_regions_checked(&state).unwrap();
    assert!(receiver.try_recv().is_err());

    *lock(&state.engine).unwrap() = Some(engine(&["compare_regions", "preview_regions"]));
    request_preview_regions_checked(&state, "m", 0, &regions).unwrap();
    let sent: serde_json::Value = serde_json::from_str(&receiver.try_recv().unwrap()).unwrap();
    assert_eq!(sent["data"]["slot"], "original");
}

#[cfg(unix)]
#[test]
fn a_crop_that_cannot_be_removed_does_not_cost_the_next_one() {
    // #230: on Windows a crop file still held open could not be deleted, and that error ended
    // the request before the new crop was asked for, so the zoom stayed soft without a word.
    let directory = tempfile::tempdir().unwrap();
    let root = fs::canonicalize(directory.path()).unwrap();
    let state = AppState::from_paths(AppPaths::under(&root.join("app"))).unwrap();
    let photo = root.join("photo.png");
    fs::write(&photo, b"png").unwrap();
    state.grants.grant_media_file(&photo);
    {
        let db = lock(&state.database).unwrap();
        db.insert_media("m", photo.to_str().unwrap(), "photo.png", "image")
            .unwrap();
        db.update_media_probe(
            photo.to_str().unwrap(),
            "image",
            3264,
            4896,
            1,
            0.0,
            0.0,
            "thumb",
            "",
            "",
            true,
            "",
        )
        .unwrap();
    }
    let (sender, receiver) = std::sync::mpsc::channel();
    *lock(&state.worker.sender).unwrap() = Some(sender);
    let region = crate::compare::Region {
        x: 0,
        y: 0,
        width: 100,
        height: 100,
        target_width: 200,
        target_height: 200,
    };
    let regions = crate::compare::PairRegions {
        original: Some(region),
        showing: None,
        against: None,
    };
    let engine = |features: &[&str]| crate::types::EngineInfo {
        protocol_version: 1,
        minimum_protocol_version: 1,
        engine_id: "test".into(),
        engine_version: "1".into(),
        features: features.iter().map(|f| (*f).to_string()).collect(),
        model_formats: vec![],
        video_engines: vec![],
    };

    *lock(&state.engine).unwrap() = Some(engine(&["compare_regions", "preview_regions"]));
    let old_crop =
        crate::preview_cache::save_png_base64(&state.paths.preview_root, "iVBORw0K").unwrap();
    {
        let mut runtime = lock(&state.runtime).unwrap();
        runtime.preview_original.media_id = "m".into();
        runtime.preview_original.region = Some(crate::compare::RegionResult {
            bounds: region,
            data_url: old_crop,
            has_alpha: false,
        });
    }
    use std::os::unix::fs::PermissionsExt;
    let locked = fs::Permissions::from_mode(0o555);
    fs::set_permissions(&state.paths.preview_root, locked).unwrap();
    let result = request_preview_regions_checked(&state, "m", 0, &regions);
    fs::set_permissions(&state.paths.preview_root, fs::Permissions::from_mode(0o755)).unwrap();
    result.unwrap();
    let sent: serde_json::Value = serde_json::from_str(&receiver.try_recv().unwrap()).unwrap();
    assert_eq!(sent["data"]["slot"], "original");
}

#[test]
fn background_models_cannot_be_used_for_primary_or_fix_tasks() {
    // MI-GAN, the Dust & scratches model, is a 1x model that Restore must not take either.
    for id in ["birefnet_general", "migan"] {
        let model = crate::catalog::bundled_catalog()
            .unwrap()
            .models
            .into_iter()
            .find(|model| model.model_id == id)
            .unwrap();
        for task in ["denoise", "upscale", "video"] {
            assert!(
                validate_model_for_task(&model, task).is_err(),
                "{id} {task}"
            );
        }
        for fix in ["blur", "noise", "jpeg", "colour"] {
            assert!(!crate::job_plan::fits_fix(&model, fix));
        }
    }
}

fn estimate_state() -> (tempfile::TempDir, Arc<AppState>) {
    const MODELS: [&str; 3] = ["scunet_color_real_psnr", "fbcnn_color", "hat_s_x4"];
    let directory = tempfile::tempdir().unwrap();
    let state = Arc::new(AppState::from_paths(AppPaths::under(directory.path())).unwrap());
    let checkpoint = directory.path().join("model.pth");
    fs::write(&checkpoint, "weights").unwrap();
    for id in ["a", "b", "c"] {
        let image = directory.path().join(format!("{id}.png"));
        fs::write(&image, "source").unwrap();
        state.grants.grant_media_file(&image);
        let database = lock(&state.database).unwrap();
        database
            .insert_media(id, image.to_str().unwrap(), &format!("{id}.png"), "image")
            .unwrap();
        database
            .update_media_probe(
                image.to_str().unwrap(),
                "image",
                2000,
                1500,
                1,
                0.0,
                0.0,
                "preview",
                "",
                "",
                true,
                "",
            )
            .unwrap();
    }
    for model in &mut lock(&state.catalog).unwrap().models {
        if MODELS.contains(&model.model_id.as_str()) {
            model.installed = true;
            model.installed_path = Some(checkpoint.to_string_lossy().into_owned());
        }
    }
    lock(&state.capabilities).unwrap().system_ram_total = 8 << 30;
    *lock(&state.engine).unwrap() = Some(crate::types::EngineInfo {
        protocol_version: 1,
        minimum_protocol_version: 1,
        engine_id: "test".into(),
        engine_version: "0".into(),
        features: vec!["image_multi_fix".into(), "stage_params_and_masks".into()],
        model_formats: vec![],
        video_engines: vec![],
    });
    (directory, state)
}

fn estimate_input(scale: u32) -> StartBatchInput {
    StartBatchInput {
        model_id: "hat_s_x4".into(),
        output_scale: scale,
        fix_stages: vec![
            crate::types::FixStageSelection {
                fix: "jpeg".into(),
                model_id: "fbcnn_color".into(),
                ..Default::default()
            },
            crate::types::FixStageSelection {
                fix: "noise".into(),
                model_id: "scunet_color_real_psnr".into(),
                ..Default::default()
            },
        ],
        ..input("upscale")
    }
}

#[test]
fn estimate_start_waits_for_two_measured_runs_of_the_same_work() {
    let (_directory, state) = estimate_state();
    let ask = |ids: &[&str], scale: u32| {
        estimate_start_checked(
            &state,
            ids.iter().map(|id| (*id).to_owned()).collect(),
            estimate_input(scale),
        )
        .unwrap()
    };
    assert_eq!(ask(&["c"], 4), None);

    // The same two-fix plan Start queues, run and measured on two other photos.
    for (media, seconds) in [("a", 12.0), ("b", 4.0)] {
        start_jobs_checked(
            &state,
            StartBatchInput {
                media_ids: vec![media.into()],
                ..estimate_input(4)
            },
        )
        .unwrap();
        let job = lock(&state.database)
            .unwrap()
            .next_queued_job()
            .unwrap()
            .unwrap();
        let database = lock(&state.database).unwrap();
        database
            .finish_job(&job.id, "completed", "out.png", "")
            .unwrap();
        database.record_job_duration(&job.id, seconds).unwrap();
        drop(database);
        if media == "a" {
            assert_eq!(ask(&["c"], 4), None, "one run is not enough");
        }
    }
    assert_eq!(ask(&["c"], 4), Some(4.0));
    // A batch is the sum of its items, and any item without a number removes the total.
    assert_eq!(ask(&["a", "b", "c"], 4), Some(12.0));
    assert_eq!(ask(&["c", "missing"], 4), None);
    // Another scale is other work: no number.
    assert_eq!(ask(&["c"], 2), None);
    // Settings Start would refuse give an error, not a number.
    assert!(estimate_start_checked(
        &state,
        vec!["c".into()],
        StartBatchInput {
            model_id: "no_such_model".into(),
            ..estimate_input(4)
        }
    )
    .is_err());
}

#[test]
fn estimate_edit_needs_two_runs() {
    let (_directory, state) = estimate_state();
    let input = |speed: &str, steps: u32| crate::editing::StartEditInput {
        then_upscale: false,
        then_scale: None,
        media_id: "c".into(),
        media_ids: Vec::new(),
        launch_ids: Vec::new(),
        model_id: "qwen_edit_2511_q2_k".into(),
        prompt: "Warmer light".into(),
        runtime_path: String::new(),
        device: "mps".into(),
        max_dimension: 512,
        steps,
        seed: 1,
        accepted_terms: false,
        output_directory: String::new(),
        ask_output_directory: None,
        edit_text_encoder: "auto".into(),
        edit_vae: "auto".into(),
        edit_vram_limit_mb: None,
        edit_allow_any_size: None,
        edit_allow_over_minimum: None,
        speed: speed.into(),
        reference_ids: Vec::new(),
        expand: None,
        user_loras: Vec::new(),
    };
    let ask =
        |speed: &str, steps: u32| estimate_edit_checked(&state, &input(speed, steps)).unwrap();
    // The model and the add-on are not downloaded: the estimate is for after Start fetched them.
    assert_eq!(ask("lightning", 4), None);

    // Finished edits of Quick and of Best, measured on the other two photos of the same size.
    let finish = |media: &str, speed: &str, steps: u32, seconds: f64| {
        let mut data = json!({"model_id": "qwen_edit_2511_q2_k", "device": "mps",
            "steps": steps, "max_dimension": 512, "prompt": "Warmer light", "seed": 1});
        if speed == "lightning" {
            data["speed"] = json!("lightning");
        }
        let request = json!({"type": "edit_job_request", "data": data}).to_string();
        let database = lock(&state.database).unwrap();
        let id = format!("{media}-{speed}-{seconds}");
        database.insert_job(&id, media, &request).unwrap();
        database
            .finish_job(&id, "completed", "out.png", "")
            .unwrap();
        database.record_job_duration(&id, seconds).unwrap();
    };
    finish("a", "lightning", 4, 400.0);
    assert_eq!(ask("lightning", 4), None, "one run is not enough");
    finish("b", "lightning", 4, 140.0);
    assert_eq!(ask("lightning", 4), Some(140.0));
    finish("a", "lightning", 4, 150.0);
    // The lower middle of the three, not the newest or the average.
    assert_eq!(ask("lightning", 4), Some(150.0));
    // Best, other steps and a model that was never run have no runs of their own.
    assert_eq!(ask("full", 40), None);
    assert_eq!(ask("lightning", 8), None);
    // Settings Start would refuse are an error, not a number.
    assert!(estimate_edit_checked(&state, &input("turbo", 4)).is_err());
    // Your own files have no number.
    let mut own = input("full", 40);
    own.model_id = crate::editing::CUSTOM_EDIT_MODEL_ID.into();
    assert_eq!(estimate_edit_checked(&state, &own).unwrap(), None);
}

#[test]
fn slow_motion_needs_two_or_four_times_and_an_engine_that_lists_it() {
    let mut slow = input("video");
    slow.video_slow_motion = true;
    for target in ["off", "fps60", "fps120"] {
        slow.video_interpolation = target.into();
        let error = validate_start_input(&slow, true).unwrap_err().to_string();
        assert!(error.contains("Slow motion needs 2"), "{target}: {error}");
    }
    for target in ["x2", "x4"] {
        slow.video_interpolation = target.into();
        validate_start_input(&slow, true).unwrap();
    }
    slow.video_model_id = "seedvr2_3b".into();
    assert!(validate_start_input(&slow, true).is_err());

    let mut photo = input("upscale");
    photo.video_slow_motion = true;
    photo.video_interpolation = "x2".into();
    assert!(validate_start_input(&photo, true).is_err());

    let mut wanted = input("video");
    wanted.video_slow_motion = true;
    wanted.video_interpolation = "x2".into();
    let mut engine = crate::types::EngineInfo {
        protocol_version: 1,
        minimum_protocol_version: 1,
        engine_id: "test".into(),
        engine_version: "0".into(),
        features: vec!["video_interpolation".into()],
        model_formats: Vec::new(),
        video_engines: Vec::new(),
    };
    let refused = validate_slow_motion_engine(&wanted, Some(&engine))
        .unwrap_err()
        .to_string();
    assert_eq!(
        refused,
        "This engine cannot make slow motion. Update LocalSR."
    );
    assert!(validate_slow_motion_engine(&wanted, None).is_err());
    engine.features.push(SLOW_MOTION_FEATURE.into());
    validate_slow_motion_engine(&wanted, Some(&engine)).unwrap();
    wanted.video_slow_motion = false;
    validate_slow_motion_engine(&wanted, None).unwrap();
}

#[test]
fn the_video_request_carries_slow_motion() {
    let work = Path::new("/app-owned/work");
    let selection = |audio: bool| ModelSelection::Image {
        model_id: "span_photo_x4".into(),
        path: "/models/span.safetensors".into(),
        approved_checkpoint_sha256: None,
        preprocess: Vec::new(),
        step_models: Vec::new(),
        native_scale: 4,
        skip_upscale: false,
        interpolation: Some(ResolvedBundle {
            model_id: "rife_4_26".into(),
            bundle_dir: "/models/rife_4_26".into(),
        }),
        audio_denoise: audio.then(|| ResolvedBundle {
            model_id: "deepfilternet3".into(),
            bundle_dir: "/models/deepfilternet3".into(),
        }),
    };
    let mut slow = input("video");
    slow.video_interpolation = "x4".into();
    slow.video_slow_motion = true;
    slow.video_clean_audio = true;
    let message = build_job_message(
        "slow",
        &video_media(),
        Path::new("/out/clip.mp4"),
        work,
        &slow,
        &selection(true),
    )
    .unwrap();
    assert_eq!(message["data"]["slow_motion"], true);
    assert_eq!(message["data"]["interpolation"], "x4");
    assert_eq!(message["data"]["audio_denoise"], false);
    slow.video_slow_motion = false;
    let normal = build_job_message(
        "normal",
        &video_media(),
        Path::new("/out/clip.mp4"),
        work,
        &slow,
        &selection(true),
    )
    .unwrap();
    assert!(normal["data"].get("slow_motion").is_none());
    assert_eq!(normal["data"]["audio_denoise"], true);
}

#[test]
fn a_slow_motion_result_is_named_slow() {
    let mut slow = input("video");
    slow.output_scale = 2;
    assert_eq!(output_ending(&slow).0, "_video_2x");
    slow.video_slow_motion = true;
    assert_eq!(output_ending(&slow).0, "_video_2x_slow");
}

#[test]
fn slow_motion_settings_default_to_off_and_a_recipe_without_it_loads_false() {
    assert!(!UiSettings::default().video_slow_motion);
    let mut older = serde_json::to_value(UiSettings::default()).unwrap();
    older.as_object_mut().unwrap().remove("video_slow_motion");
    let parsed: UiSettings = serde_json::from_value(older).unwrap();
    assert!(!parsed.video_slow_motion);
    let recipe: crate::types::Recipe = serde_json::from_value(serde_json::json!({
        "id": "r", "name": "n", "task": "video", "model_id": "m", "output_scale": 2,
        "tile_size": 256, "halo": 32, "precision": "fp32", "safe_memory": true,
        "stages": [], "video_interpolation": "x2"
    }))
    .unwrap();
    assert!(!recipe.video_slow_motion);
}

mod repair {
    use super::*;
    use crate::repair_mask::{RepairStroke, StrokeMode};

    fn paint(x: f64, y: f64) -> RepairStroke {
        RepairStroke {
            mode: StrokeMode::Paint,
            size: 12.0,
            points: vec![x, y, x + 30.0, y + 4.0],
        }
    }

    fn erase(x: f64, y: f64) -> RepairStroke {
        RepairStroke {
            mode: StrokeMode::Erase,
            size: 6.0,
            points: vec![x, y],
        }
    }

    fn repairing_state() -> (tempfile::TempDir, Arc<AppState>) {
        let (directory, state) = estimate_state();
        let video = directory.path().join("clip.mp4");
        fs::write(&video, "source").unwrap();
        state.grants.grant_media_file(&video);
        {
            let database = lock(&state.database).unwrap();
            database
                .insert_media("clip", video.to_str().unwrap(), "clip.mp4", "video")
                .unwrap();
            database
                .update_media_probe(
                    video.to_str().unwrap(),
                    "video",
                    640,
                    480,
                    100,
                    25.0,
                    4.0,
                    "preview",
                    "",
                    "",
                    true,
                    "",
                )
                .unwrap();
        }
        *lock(&state.engine).unwrap() = Some(crate::types::EngineInfo {
            protocol_version: 1,
            minimum_protocol_version: 1,
            engine_id: "test".into(),
            engine_version: "0".into(),
            features: vec![
                "image_multi_fix".into(),
                "stage_params_and_masks".into(),
                "image_repair".into(),
            ],
            model_formats: vec![],
            video_engines: vec![],
        });
        (directory, state)
    }

    fn marks(state: &AppState, id: &str) -> (u32, u32) {
        let media = lock(&state.database)
            .unwrap()
            .get_media(id)
            .unwrap()
            .unwrap();
        (media.repair_marks, media.repair_rev)
    }

    fn repair_step() -> StepStageSelection {
        StepStageSelection {
            step: "repair".into(),
            ..StepStageSelection::default()
        }
    }

    /// The restore-alone input of Dust & scratches over `ids`.
    fn repair_alone(ids: &[&str]) -> StartBatchInput {
        StartBatchInput {
            media_ids: ids.iter().map(|id| (*id).to_owned()).collect(),
            batch_mode: true,
            model_id: String::new(),
            output_scale: 1,
            step_stages: vec![repair_step()],
            ..input("denoise")
        }
    }

    fn queued_requests(state: &AppState) -> Vec<serde_json::Value> {
        let mut requests = Vec::new();
        loop {
            let database = lock(&state.database).unwrap();
            let Some(job) = database.next_queued_job().unwrap() else {
                break;
            };
            database
                .finish_job(&job.id, "completed", "out.png", "")
                .unwrap();
            requests.push(serde_json::from_str(&job.request_json).unwrap());
        }
        requests
    }

    fn mask_files(state: &AppState) -> Vec<String> {
        let root = crate::repair_mask::masks_root(&state.paths.next_root);
        let mut names: Vec<String> = fs::read_dir(root)
            .map(|entries| {
                entries
                    .map(|entry| entry.unwrap().file_name().into_string().unwrap())
                    .collect()
            })
            .unwrap_or_default();
        names.sort();
        names
    }

    #[test]
    fn paint_is_kept_per_photo() {
        let (_directory, state) = repairing_state();
        set_repair_strokes_checked(&state, "a", &[paint(10.0, 10.0), paint(50.0, 50.0)]).unwrap();
        assert_eq!(marks(&state, "a"), (2, 1));
        // An erase stroke alone is no mark.
        set_repair_strokes_checked(&state, "b", &[erase(5.0, 5.0)]).unwrap();
        assert_eq!(marks(&state, "b"), (0, 1));
        assert_eq!(marks(&state, "c"), (0, 0));
        assert_eq!(get_repair_strokes_checked(&state, "a").unwrap().len(), 2);
        assert_eq!(get_repair_strokes_checked(&state, "b").unwrap().len(), 1);
        assert!(get_repair_strokes_checked(&state, "c").unwrap().is_empty());
        set_repair_strokes_checked(&state, "a", &[paint(10.0, 10.0)]).unwrap();
        assert_eq!(marks(&state, "a"), (1, 2));
        set_repair_strokes_checked(&state, "a", &[]).unwrap();
        assert_eq!(marks(&state, "a"), (0, 3));
        assert!(get_repair_strokes_checked(&state, "a").unwrap().is_empty());
        assert!(get_repair_strokes_checked(&state, "missing").is_err());
    }

    /// EQ H-5: paint changes while a job of the photo waits. The waiting job keeps the mask
    /// it was queued with; the photo added again runs with the new one.
    #[test]
    fn paint_changes_while_a_job_waits_and_the_waiting_job_keeps_its_mask() {
        let (_directory, state) = repairing_state();
        set_repair_strokes_checked(&state, "a", &[paint(1.0, 1.0)]).unwrap();
        start_jobs_checked(&state, repair_alone(&["a"])).unwrap();
        let mask_of = |request: &Value| -> PathBuf {
            PathBuf::from(request["data"]["stages"][0]["mask_path"].as_str().unwrap())
        };
        let first = lock(&state.database)
            .unwrap()
            .next_queued_job()
            .unwrap()
            .unwrap();
        let first_request: Value = serde_json::from_str(&first.request_json).unwrap();
        lock(&state.runtime)
            .unwrap()
            .begin_active_job("other".into());
        set_repair_strokes_checked(&state, "a", &[paint(1.0, 1.0), paint(9.0, 9.0)]).unwrap();
        assert_eq!(get_repair_strokes_checked(&state, "a").unwrap().len(), 2);
        assert_eq!(marks(&state, "a"), (2, 2));
        start_jobs_checked(&state, repair_alone(&["a"])).unwrap();
        let requests = queued_requests(&state);
        assert_eq!(requests.len(), 2);
        assert_eq!(requests[0], first_request);
        assert_ne!(mask_of(&requests[0]), mask_of(&requests[1]));
        assert_eq!(mask_of(&requests[0]), mask_of(&first_request));
        assert!(mask_of(&requests[0]).is_file());
        assert!(mask_of(&requests[1]).is_file());
    }

    #[test]
    fn too_much_paint_is_refused() {
        let (_directory, state) = repairing_state();
        let many = vec![paint(1.0, 1.0); crate::repair_mask::MAX_STROKES + 1];
        let wide = RepairStroke {
            mode: StrokeMode::Paint,
            size: 5.0,
            points: vec![1.0; crate::repair_mask::MAX_NUMBERS + 2],
        };
        let huge_brush = RepairStroke {
            size: 1025.0,
            ..paint(1.0, 1.0)
        };
        let not_finite = RepairStroke {
            points: vec![1.0, f64::NAN],
            ..paint(1.0, 1.0)
        };
        for bad in [many, vec![wide], vec![huge_brush], vec![not_finite]] {
            assert!(set_repair_strokes_checked(&state, "a", &bad).is_err());
        }
        assert_eq!(marks(&state, "a"), (0, 0));
        assert!(get_repair_strokes_checked(&state, "a").unwrap().is_empty());
    }

    #[test]
    fn paint_on_a_video_is_refused() {
        let (_directory, state) = repairing_state();
        assert!(set_repair_strokes_checked(&state, "clip", &[paint(1.0, 1.0)]).is_err());
        assert!(set_repair_strokes_checked(&state, "missing", &[paint(1.0, 1.0)]).is_err());
        assert_eq!(marks(&state, "clip"), (0, 0));
    }

    #[test]
    fn removing_a_photo_removes_its_mask_file() {
        let (_directory, state) = repairing_state();
        for id in ["a", "b"] {
            set_repair_strokes_checked(&state, id, &[paint(10.0, 10.0)]).unwrap();
            let path = step_mask_path(&state, id, "repair", true).unwrap().unwrap();
            assert!(path.is_file(), "{path:?}");
        }
        assert_eq!(
            mask_files(&state),
            ["paint-a-repair-1.png", "paint-b-repair-1.png"]
        );
        // A newer state of the paint replaces the older file on its first use.
        set_repair_strokes_checked(&state, "a", &[paint(20.0, 20.0)]).unwrap();
        step_mask_path(&state, "a", "repair", true)
            .unwrap()
            .unwrap();
        assert_eq!(
            mask_files(&state),
            ["paint-a-repair-2.png", "paint-b-repair-1.png"]
        );
        assert!(step_mask_path(&state, "c", "repair", true)
            .unwrap()
            .is_none());
        remove_media_checked(&state, "a").unwrap();
        assert_eq!(mask_files(&state), ["paint-b-repair-1.png"]);
        clear_media_checked(&state).unwrap();
        assert!(mask_files(&state).is_empty());
    }

    #[test]
    fn a_painted_photo_gets_the_stage_and_an_unpainted_one_does_not() {
        let (_directory, state) = repairing_state();
        set_repair_strokes_checked(&state, "a", &[paint(10.0, 10.0)]).unwrap();
        let mut both = estimate_input(4);
        both.media_ids = vec!["a".into(), "b".into()];
        both.batch_mode = true;
        both.step_stages = vec![repair_step()];
        start_jobs_checked(&state, both).unwrap();
        let requests = queued_requests(&state);
        assert_eq!(requests.len(), 2);
        let steps = |request: &serde_json::Value| -> Vec<String> {
            request["data"]["stages"]
                .as_array()
                .unwrap()
                .iter()
                .map(|stage| {
                    stage["step"]
                        .as_str()
                        .or_else(|| stage["fix"].as_str())
                        .or_else(|| stage["kind"].as_str())
                        .unwrap()
                        .to_owned()
                })
                .collect()
        };
        let painted = &requests[0];
        assert!(painted["data"]["image_path"]
            .as_str()
            .unwrap()
            .ends_with("a.png"));
        // First of all, ahead of the fixes, with the host's own mask.
        assert_eq!(steps(painted)[0], "repair");
        let mask = painted["data"]["stages"][0]["mask_path"].as_str().unwrap();
        assert!(
            mask.ends_with("masks/paint-a-repair-1.png")
                || mask.ends_with("masks\\paint-a-repair-1.png")
        );
        assert!(Path::new(mask).is_file());
        let plain = &requests[1];
        assert!(!steps(plain).contains(&"repair".to_owned()));
        assert_eq!(steps(plain).len(), steps(painted).len() - 1);
    }

    #[test]
    fn a_painted_photo_gets_an_estimate() {
        let (_directory, state) = repairing_state();
        for id in ["a", "b", "c"] {
            set_repair_strokes_checked(&state, id, &[paint(10.0, 10.0)]).unwrap();
        }
        let painted = |ids: &[&str]| StartBatchInput {
            media_ids: ids.iter().map(|id| (*id).to_owned()).collect(),
            step_stages: vec![repair_step()],
            ..estimate_input(4)
        };
        let ask = |ids: &[&str]| {
            estimate_start_checked(
                &state,
                ids.iter().map(|id| (*id).to_owned()).collect(),
                painted(ids),
            )
            .unwrap()
        };
        assert_eq!(ask(&["c"]), None);
        for (media, seconds) in [("a", 12.0), ("b", 4.0)] {
            start_jobs_checked(&state, painted(&[media])).unwrap();
            let job = lock(&state.database)
                .unwrap()
                .next_queued_job()
                .unwrap()
                .unwrap();
            let database = lock(&state.database).unwrap();
            database
                .finish_job(&job.id, "completed", "out.png", "")
                .unwrap();
            database.record_job_duration(&job.id, seconds).unwrap();
        }
        // Each photo's job reads its own mask; the measured time of the same plan still counts.
        assert_eq!(ask(&["c"]), Some(4.0));
        // Asking draws no mask: only the two started photos have one.
        assert_eq!(
            mask_files(&state),
            ["paint-a-repair-1.png", "paint-b-repair-1.png"]
        );
        // Without paint the photo runs no repair, which is other work.
        set_repair_strokes_checked(&state, "c", &[]).unwrap();
        assert_eq!(ask(&["c"]), None);
    }

    fn remove_step(method: &str) -> StepStageSelection {
        StepStageSelection {
            step: "remove".into(),
            params: Some(serde_json::Map::from_iter([(
                "remove_method".to_owned(),
                serde_json::Value::String(method.to_owned()),
            )])),
            ..StepStageSelection::default()
        }
    }

    fn removal_marks(state: &AppState, id: &str) -> (u32, u32) {
        let media = lock(&state.database)
            .unwrap()
            .get_media(id)
            .unwrap()
            .unwrap();
        (media.remove_marks, media.remove_rev)
    }

    #[test]
    fn remove_objects_keeps_its_own_paint_and_mask_beside_dust_and_scratches() {
        let (_directory, state) = repairing_state();
        set_step_strokes_checked(
            &state,
            "a",
            "remove",
            &[paint(10.0, 10.0), paint(40.0, 40.0)],
        )
        .unwrap();
        set_repair_strokes_checked(&state, "a", &[paint(70.0, 70.0)]).unwrap();
        assert_eq!(removal_marks(&state, "a"), (2, 1));
        assert_eq!(marks(&state, "a"), (1, 1));
        assert_eq!(
            get_step_strokes_checked(&state, "a", "remove")
                .unwrap()
                .len(),
            2
        );
        assert_eq!(
            get_step_strokes_checked(&state, "a", "repair")
                .unwrap()
                .len(),
            1
        );
        assert!(get_step_strokes_checked(&state, "a", "dereflect").is_err());
        assert!(set_step_strokes_checked(&state, "a", "dereflect", &[paint(1.0, 1.0)]).is_err());
        step_mask_path(&state, "a", "remove", true)
            .unwrap()
            .unwrap();
        step_mask_path(&state, "a", "repair", true)
            .unwrap()
            .unwrap();
        assert_eq!(
            mask_files(&state),
            ["paint-a-remove-1.png", "paint-a-repair-1.png"]
        );
        // A new state of one step's paint replaces only that step's file.
        set_step_strokes_checked(&state, "a", "remove", &[paint(12.0, 12.0)]).unwrap();
        step_mask_path(&state, "a", "remove", true)
            .unwrap()
            .unwrap();
        assert_eq!(
            mask_files(&state),
            ["paint-a-remove-2.png", "paint-a-repair-1.png"]
        );
        remove_media_checked(&state, "a").unwrap();
        assert!(mask_files(&state).is_empty());
    }

    #[test]
    fn drawing_new_paint_keeps_a_failed_jobs_retry_mask() {
        let (_directory, state) = repairing_state();
        set_step_strokes_checked(&state, "a", "remove", &[paint(10.0, 10.0)]).unwrap();
        let old = step_mask_path(&state, "a", "remove", true)
            .unwrap()
            .unwrap();
        let request = serde_json::json!({"type": "job_request", "data": {
            "stages": [{"step": "remove", "mask_path": old.to_string_lossy()}]
        }})
        .to_string();
        {
            let db = lock(&state.database).unwrap();
            db.insert_job("failed-remove", "a", &request).unwrap();
            db.finish_job("failed-remove", "failed", "", "failed")
                .unwrap();
        }
        set_step_strokes_checked(&state, "a", "remove", &[paint(20.0, 20.0)]).unwrap();
        step_mask_path(&state, "a", "remove", true)
            .unwrap()
            .unwrap();
        assert!(old.is_file(), "retry mask was deleted: {}", old.display());
    }

    #[test]
    fn drawing_new_paint_keeps_the_mask_of_a_queued_or_running_job() {
        for status in ["queued", "running"] {
            let (_directory, state) = repairing_state();
            set_step_strokes_checked(&state, "a", "remove", &[paint(10.0, 10.0)]).unwrap();
            let old = step_mask_path(&state, "a", "remove", true)
                .unwrap()
                .unwrap();
            let request = serde_json::json!({"type": "job_request", "data": {
                "stages": [{"step": "remove", "mask_path": old.to_string_lossy()}]
            }})
            .to_string();
            {
                let db = lock(&state.database).unwrap();
                db.insert_job("job", "a", &request).unwrap();
                if status == "running" {
                    db.update_job_progress("job", 5.0).unwrap();
                }
                // The preview patch works without the scheduler lock: the paint moved on after
                // the job was queued with the old mask, and the patch draws the newer one.
                db.set_step_strokes("a", "remove", "[]", 1).unwrap();
            }
            step_mask_path(&state, "a", "remove", true)
                .unwrap()
                .unwrap();
            assert!(old.is_file(), "{status} job's mask was deleted");
        }
    }

    #[test]
    fn paint_saves_wait_for_job_admission() {
        let (_directory, state) = repairing_state();
        let scheduler = lock(&state.scheduler).unwrap();
        let (sent, received) = std::sync::mpsc::channel();
        let worker_state = Arc::clone(&state);
        let worker = std::thread::spawn(move || {
            let result =
                set_step_strokes_checked(&worker_state, "a", "remove", &[paint(10.0, 10.0)]);
            sent.send(result).unwrap();
        });
        let early = received.recv_timeout(std::time::Duration::from_millis(250));
        drop(scheduler);
        worker.join().unwrap();
        assert!(
            early.is_err(),
            "paint was saved while admission held the scheduler"
        );
        received.recv().unwrap().unwrap();
    }

    #[test]
    fn a_removal_runs_before_the_repair_with_its_own_mask_and_names_the_result() {
        let (_directory, state) = repairing_state();
        lock(&state.engine)
            .unwrap()
            .as_mut()
            .unwrap()
            .features
            .push("image_remove_objects".into());
        set_step_strokes_checked(&state, "a", "remove", &[paint(10.0, 10.0)]).unwrap();
        set_repair_strokes_checked(&state, "a", &[paint(60.0, 60.0)]).unwrap();
        start_jobs_checked(
            &state,
            StartBatchInput {
                step_stages: vec![repair_step(), remove_step("classic")],
                ..repair_alone(&["a", "b"])
            },
        )
        .unwrap();
        let requests = queued_requests(&state);
        // The unpainted photo has nothing to do and is not queued.
        assert_eq!(requests.len(), 1);
        let stages = requests[0]["data"]["stages"].as_array().unwrap();
        assert_eq!(stages[0]["step"], "remove");
        assert_eq!(stages[1]["step"], "repair");
        let mask = stages[0]["mask_path"].as_str().unwrap();
        assert!(mask.ends_with("paint-a-remove-1.png"), "{mask}");
        assert!(stages[1]["mask_path"]
            .as_str()
            .unwrap()
            .ends_with("paint-a-repair-1.png"));
        // Classic carries no model.
        assert!(stages[0].get("model_id").is_none_or(Value::is_null));
        assert_eq!(stages[0]["params"]["remove_method"], "classic");
        let output = requests[0]["data"]["output_path"].as_str().unwrap();
        assert!(output.ends_with("a_removed.png"), "{output}");
    }

    #[test]
    fn a_generative_removal_needs_the_engine_and_the_downloaded_model() {
        let (_directory, state) = repairing_state();
        lock(&state.engine)
            .unwrap()
            .as_mut()
            .unwrap()
            .features
            .push("image_remove_objects".into());
        set_step_strokes_checked(&state, "a", "remove", &[paint(10.0, 10.0)]).unwrap();
        let start = |method: &str| {
            start_jobs_checked(
                &state,
                StartBatchInput {
                    step_stages: vec![remove_step(method)],
                    ..repair_alone(&["a"])
                },
            )
        };
        let error = start("generative").unwrap_err().to_string();
        assert!(error.contains("cannot run the generative fill"), "{error}");
        lock(&state.engine)
            .unwrap()
            .as_mut()
            .unwrap()
            .features
            .push(REMOVE_GENERATIVE_FEATURE.into());
        let error = start("generative").unwrap_err().to_string();
        assert!(
            error.contains("Download the generative fill model"),
            "{error}"
        );
        // Auto never downloads it: without it, it runs (Classic and, where listed, MI-GAN).
        start("auto").unwrap();
        assert_eq!(queued_requests(&state).len(), 1);
    }

    /// The state of `repairing_state` with an engine that lists `image_repair_model`; MI-GAN is
    /// installed at the returned path, or not installed at all.
    fn repair_model_state(installed: bool) -> (tempfile::TempDir, Arc<AppState>, String) {
        let (directory, state) = repairing_state();
        lock(&state.engine)
            .unwrap()
            .as_mut()
            .unwrap()
            .features
            .push("image_repair_model".into());
        let path = directory.path().join("migan.onnx");
        fs::write(&path, "weights").unwrap();
        let path = path.to_string_lossy().into_owned();
        for model in &mut lock(&state.catalog).unwrap().models {
            if model.model_id == "migan" {
                model.installed = installed;
                model.installed_path = installed.then(|| path.clone());
            }
        }
        (directory, state, path)
    }

    fn repair_stage(request: &serde_json::Value) -> Option<&serde_json::Value> {
        request["data"]["stages"]
            .as_array()
            .unwrap()
            .iter()
            .find(|stage| stage["step"] == "repair")
    }

    #[test]
    fn a_painted_photo_carries_the_installed_model_and_an_unpainted_one_no_stage() {
        let (_directory, state, path) = repair_model_state(true);
        set_repair_strokes_checked(&state, "a", &[paint(10.0, 10.0)]).unwrap();
        let mut both = estimate_input(4);
        both.media_ids = vec!["a".into(), "b".into()];
        both.batch_mode = true;
        both.step_stages = vec![repair_step()];
        start_jobs_checked(&state, both).unwrap();
        let requests = queued_requests(&state);
        let stage = repair_stage(&requests[0]).unwrap();
        assert_eq!(stage["model_id"], "migan");
        assert_eq!(stage["model_path"], path.as_str());
        assert!(stage["mask_path"].as_str().unwrap().contains("a-repair-1"));
        assert!(repair_stage(&requests[1]).is_none());
    }

    #[test]
    fn a_painted_photo_is_refused_while_the_model_is_missing() {
        let (_directory, state, _path) = repair_model_state(false);
        set_repair_strokes_checked(&state, "a", &[paint(10.0, 10.0)]).unwrap();
        let mut both = estimate_input(4);
        both.media_ids = vec!["a".into(), "b".into()];
        both.batch_mode = true;
        both.step_stages = vec![repair_step()];
        let refused = start_jobs_checked(&state, both.clone())
            .unwrap_err()
            .to_string();
        assert!(
            refused.contains("Choose or download the required models before starting."),
            "{refused}"
        );
        assert!(queued_requests(&state).is_empty());
        // Photos without marks need no model: the step is left out for them.
        both.media_ids = vec!["b".into()];
        both.batch_mode = false;
        start_jobs_checked(&state, both).unwrap();
        let requests = queued_requests(&state);
        assert_eq!(requests.len(), 1);
        assert!(repair_stage(&requests[0]).is_none());
    }

    /// HAT-S and a second installed upscaler, for Try others… on one photo.
    fn two_upscalers(state: &AppState) -> Vec<String> {
        let mut catalog = lock(&state.catalog).unwrap();
        let checkpoint = catalog
            .models
            .iter()
            .find(|model| model.model_id == "hat_s_x4")
            .and_then(|model| model.installed_path.clone());
        let other = catalog
            .models
            .iter_mut()
            .find(|model| {
                model.native_scale == 4
                    && model.model_id != "hat_s_x4"
                    && !model.purposes.iter().any(|purpose| purpose == "face")
            })
            .unwrap();
        other.installed = true;
        other.installed_path = checkpoint;
        vec!["hat_s_x4".into(), other.model_id.clone()]
    }

    /// Try others… on photo `media` with Dust & scratches ticked.
    fn trial_of(media: &str) -> StartBatchInput {
        StartBatchInput {
            media_ids: vec![media.into()],
            step_stages: vec![repair_step()],
            ..estimate_input(4)
        }
    }

    #[test]
    fn a_trial_repairs_a_painted_photo_with_its_mask_and_leaves_an_unpainted_one_alone() {
        let (_directory, state, path) = repair_model_state(true);
        let ids = two_upscalers(&state);
        set_repair_strokes_checked(&state, "a", &[paint(10.0, 10.0)]).unwrap();
        admit_model_trials(&state, "a", &ids, &trial_of("a")).unwrap();
        admit_model_trials(&state, "b", &ids, &trial_of("b")).unwrap();
        let requests = queued_requests(&state);
        assert_eq!(requests.len(), 4);
        for request in &requests[..2] {
            let stage = repair_stage(request).unwrap();
            let mask = stage["mask_path"].as_str().unwrap_or_default();
            assert!(mask.contains("a-repair-1"), "{stage}");
            assert!(Path::new(mask).is_file(), "{stage}");
            assert_eq!(stage["model_id"], "migan");
            assert_eq!(stage["model_path"], path.as_str());
        }
        for request in &requests[2..] {
            assert!(request["data"]["image_path"]
                .as_str()
                .unwrap()
                .ends_with("b.png"));
            assert!(repair_stage(request).is_none(), "{request}");
        }
    }

    #[test]
    fn a_trial_on_a_painted_photo_is_refused_while_the_model_is_missing() {
        let (_directory, state, _path) = repair_model_state(false);
        let ids = two_upscalers(&state);
        set_repair_strokes_checked(&state, "a", &[paint(10.0, 10.0)]).unwrap();
        let refused = admit_model_trials(&state, "a", &ids, &trial_of("a"))
            .unwrap_err()
            .to_string();
        assert!(
            refused.contains("Choose or download the required models before starting."),
            "{refused}"
        );
        assert!(queued_requests(&state).is_empty());
        // A photo without marks needs no model.
        admit_model_trials(&state, "b", &ids, &trial_of("b")).unwrap();
        assert_eq!(queued_requests(&state).len(), 2);
    }

    #[test]
    fn an_engine_without_the_model_feature_gets_the_stage_as_before() {
        let (_directory, state, _path) = repair_model_state(true);
        lock(&state.engine)
            .unwrap()
            .as_mut()
            .unwrap()
            .features
            .retain(|feature| feature != "image_repair_model");
        set_repair_strokes_checked(&state, "a", &[paint(10.0, 10.0)]).unwrap();
        start_jobs_checked(&state, repair_alone(&["a"])).unwrap();
        let requests = queued_requests(&state);
        let stage = repair_stage(&requests[0]).unwrap();
        assert!(stage.get("model_id").is_none_or(serde_json::Value::is_null));
        assert!(stage
            .get("model_path")
            .is_none_or(serde_json::Value::is_null));
        assert!(stage["mask_path"].is_string());
    }

    #[test]
    fn a_queued_job_is_sent_with_the_model_path_of_the_day() {
        let (directory, state, queued_path) = repair_model_state(true);
        set_repair_strokes_checked(&state, "a", &[paint(10.0, 10.0)]).unwrap();
        start_jobs_checked(&state, repair_alone(&["a"])).unwrap();
        let queued: serde_json::Value = {
            let job = lock(&state.database)
                .unwrap()
                .next_queued_job()
                .unwrap()
                .unwrap();
            serde_json::from_str(&job.request_json).unwrap()
        };
        assert_eq!(
            repair_stage(&queued).unwrap()["model_path"],
            queued_path.as_str()
        );
        // The file moved (a changed model folder): the path sent is the installed one now.
        let moved = directory.path().join("elsewhere.onnx");
        fs::write(&moved, "weights").unwrap();
        let moved = moved.to_string_lossy().into_owned();
        for model in &mut lock(&state.catalog).unwrap().models {
            if model.model_id == "migan" {
                model.installed_path = Some(moved.clone());
            }
        }
        for batch in [false, true] {
            let mut sent = queued.clone();
            if batch {
                sent = serde_json::json!({"type": "image_batch_request", "data": {"jobs": [sent["data"].clone()]}});
            }
            use_current_programs(&state, &mut sent).unwrap();
            let job = if batch {
                &sent["data"]["jobs"][0]
            } else {
                &sent["data"]
            };
            let stage = job["stages"]
                .as_array()
                .unwrap()
                .iter()
                .find(|stage| stage["step"] == "repair")
                .unwrap();
            assert_eq!(stage["model_path"], moved.as_str());
        }
        // Removed since it was queued: the job fails with the start's text.
        for model in &mut lock(&state.catalog).unwrap().models {
            if model.model_id == "migan" {
                model.installed = false;
                model.installed_path = None;
            }
        }
        let mut sent = queued;
        let error = use_current_programs(&state, &mut sent)
            .unwrap_err()
            .to_string();
        assert!(
            error.contains("Choose or download the required models before starting."),
            "{error}"
        );
    }

    #[test]
    fn the_estimate_of_a_painted_photo_does_not_need_the_model() {
        let (_directory, state, _path) = repair_model_state(false);
        set_repair_strokes_checked(&state, "a", &[paint(10.0, 10.0)]).unwrap();
        let input = StartBatchInput {
            media_ids: vec!["a".into()],
            step_stages: vec![repair_step()],
            ..estimate_input(4)
        };
        assert_eq!(
            estimate_start_checked(&state, vec!["a".into()], input).unwrap(),
            None
        );
        assert_eq!(mask_files(&state), Vec::<String>::new());
    }

    #[test]
    fn the_patch_of_a_painted_photo_names_the_missing_model() {
        let (_directory, state, path) = repair_model_state(false);
        set_repair_strokes_checked(&state, "a", &[paint(10.0, 10.0)]).unwrap();
        let media = lock(&state.database)
            .unwrap()
            .get_media("a")
            .unwrap()
            .unwrap();
        let input = StartBatchInput {
            media_ids: vec!["a".into()],
            step_stages: vec![repair_step()],
            ..estimate_input(4)
        };
        let plan = patch_plan(&state, input.clone(), &media).unwrap();
        assert_eq!(plan.missing, ["migan"]);
        assert_eq!(plan.stages[0].model_id.as_deref(), Some("migan"));
        for model in &mut lock(&state.catalog).unwrap().models {
            if model.model_id == "migan" {
                model.installed = true;
                model.installed_path = Some(path.clone());
            }
        }
        let plan = patch_plan(&state, input, &media).unwrap();
        assert!(plan.missing.is_empty());
        assert_eq!(plan.stages[0].model_path.as_deref(), Some(path.as_str()));
    }

    #[test]
    fn patch_keeps_remove_without_resolving_its_model() {
        let (_directory, state, _path) = repair_model_state(false);
        lock(&state.engine)
            .unwrap()
            .as_mut()
            .unwrap()
            .features
            .extend([
                "image_remove_objects".into(),
                "image_remove_objects_model".into(),
            ]);
        set_step_strokes_checked(&state, "a", "remove", &[paint(10.0, 10.0)]).unwrap();
        let media = lock(&state.database)
            .unwrap()
            .get_media("a")
            .unwrap()
            .unwrap();
        let input = StartBatchInput {
            media_ids: vec!["a".into()],
            step_stages: vec![remove_step("gan")],
            ..estimate_input(4)
        };
        let plan = patch_plan(&state, input, &media).unwrap();
        assert!(plan.missing.is_empty(), "{:?}", plan.missing);
        assert_eq!(plan.stages[0].step.as_deref(), Some("remove"));
    }

    #[test]
    fn patch_with_patch_remove_resolves_the_fill_model_as_start_does() {
        let (_directory, state, path) = repair_model_state(false);
        lock(&state.engine)
            .unwrap()
            .as_mut()
            .unwrap()
            .features
            .extend([
                "image_remove_objects".into(),
                "image_remove_objects_model".into(),
                "patch_remove".into(),
            ]);
        set_step_strokes_checked(&state, "a", "remove", &[paint(10.0, 10.0)]).unwrap();
        let media = lock(&state.database)
            .unwrap()
            .get_media("a")
            .unwrap()
            .unwrap();
        let ask = |method: &str| StartBatchInput {
            media_ids: vec!["a".into()],
            step_stages: vec![remove_step(method)],
            ..estimate_input(4)
        };
        // Classic names no model.
        let classic = patch_plan(&state, ask("classic"), &media).unwrap();
        assert!(classic.missing.is_empty(), "{:?}", classic.missing);
        assert!(classic.stages[0].model_id.is_none());

        // GAN and Automatic require MI-GAN installed; otherwise it is listed missing.
        for method in ["gan", "auto"] {
            let plan = patch_plan(&state, ask(method), &media).unwrap();
            assert_eq!(plan.missing, ["migan"], "{method}");
            assert_eq!(plan.stages[0].model_id.as_deref(), Some("migan"));
        }

        for model in &mut lock(&state.catalog).unwrap().models {
            if model.model_id == "migan" {
                model.installed = true;
                model.installed_path = Some(path.clone());
            }
        }
        for method in ["gan", "auto"] {
            let plan = patch_plan(&state, ask(method), &media).unwrap();
            assert!(plan.missing.is_empty(), "{method}: {:?}", plan.missing);
            assert_eq!(plan.stages[0].model_path.as_deref(), Some(path.as_str()));
        }
    }

    #[test]
    fn a_start_of_repair_alone_queues_only_painted_photos() {
        let (_directory, state) = repairing_state();
        let refused = start_jobs_checked(&state, repair_alone(&["a", "b", "c"]))
            .unwrap_err()
            .to_string();
        assert!(
            refused.contains("Paint over the marks on a photo first."),
            "{refused}"
        );
        assert!(queued_requests(&state).is_empty());
        set_repair_strokes_checked(&state, "b", &[paint(10.0, 10.0)]).unwrap();
        start_jobs_checked(&state, repair_alone(&["a", "b", "c"])).unwrap();
        let requests = queued_requests(&state);
        assert_eq!(requests.len(), 1);
        assert!(requests[0]["data"]["image_path"]
            .as_str()
            .unwrap()
            .ends_with("b.png"));
        assert!(requests[0]["data"]["output_path"]
            .as_str()
            .unwrap()
            .ends_with("b_repaired.png"));
        assert_eq!(requests[0]["data"]["stages"][0]["step"], "repair");
    }

    #[test]
    fn a_mask_path_from_the_window_is_refused() {
        let (_directory, state) = repairing_state();
        set_repair_strokes_checked(&state, "a", &[paint(10.0, 10.0)]).unwrap();
        let mut sent = repair_alone(&["a"]);
        sent.step_stages[0].mask_path = Some("/somewhere/mask.png".into());
        let error = start_jobs_checked(&state, sent).unwrap_err().to_string();
        assert!(
            error.contains("The mask of Dust & scratches is painted in LocalSR."),
            "{error}"
        );
        assert!(validate_step_stages(&[repair_step()], Some("image")).is_ok());
        assert!(validate_step_stages(&[repair_step()], Some("video")).is_err());
        assert!(queued_requests(&state).is_empty());
    }

    #[test]
    fn an_engine_without_the_feature_cannot_start_it() {
        let (_directory, state) = repairing_state();
        set_repair_strokes_checked(&state, "a", &[paint(10.0, 10.0)]).unwrap();
        lock(&state.engine).unwrap().as_mut().unwrap().features =
            vec!["image_multi_fix".into(), "stage_params_and_masks".into()];
        assert!(start_jobs_checked(&state, repair_alone(&["a"])).is_err());
        // A listed feature without the mask feature is not enough either.
        lock(&state.engine).unwrap().as_mut().unwrap().features = vec!["image_repair".into()];
        assert!(start_jobs_checked(&state, repair_alone(&["a"])).is_err());
    }

    #[test]
    fn the_repair_alone_is_named_repaired() {
        let alone = repair_alone(&["a"]);
        assert_eq!(output_ending(&alone), ("_repaired".to_owned(), "png"));
        let mut with_fix = alone.clone();
        with_fix.fix_stages = vec![crate::types::FixStageSelection {
            fix: "noise".into(),
            model_id: "denoise_realplksr_1x".into(),
            ..Default::default()
        }];
        assert_eq!(output_ending(&with_fix).0, "_denoised");
        let mut upscaled = alone;
        upscaled.task = "upscale".into();
        upscaled.model_id = "span_photo_x4".into();
        upscaled.output_scale = 2;
        assert_eq!(output_ending(&upscaled).0, "_upscaled_2x");
    }

    #[test]
    fn repair_comes_before_the_background_whatever_order_it_was_ticked_in() {
        let mut ticked = input("upscale");
        ticked.step_stages = vec![
            StepStageSelection {
                step: "remove_background".into(),
                model_id: Some("birefnet_general".into()),
                ..StepStageSelection::default()
            },
            StepStageSelection {
                step: "repair".into(),
                mask_path: Some("/masks/a-1.png".into()),
                ..StepStageSelection::default()
            },
        ];
        let stages = image_pipeline_stages(&[], &[], "span", "/m/span", false, &ticked);
        let sent: Vec<_> = stages
            .iter()
            .map(|stage| stage.step.clone().or_else(|| stage.kind.clone()).unwrap())
            .collect();
        assert_eq!(sent, ["repair", "remove_background", "upscale"]);
    }
}

mod lowlight {
    use super::*;

    fn lowlight_step(strength: f64) -> StepStageSelection {
        StepStageSelection {
            step: "lowlight".into(),
            model_id: Some("cidnet_lowlight".into()),
            params: Some(serde_json::Map::from_iter([(
                "lowlight_strength".into(),
                serde_json::json!(strength),
            )])),
            mask_path: None,
        }
    }

    /// The estimate state with Low light's model installed or not, and the engine's feature.
    fn lowlight_state(installed: bool) -> (tempfile::TempDir, Arc<AppState>, String) {
        let (directory, state) = estimate_state();
        let path = directory.path().join("cidnet_lowlight.safetensors");
        fs::write(&path, "weights").unwrap();
        let path = path.to_string_lossy().into_owned();
        for model in &mut lock(&state.catalog).unwrap().models {
            if model.model_id == "cidnet_lowlight" {
                model.installed = installed;
                model.installed_path = installed.then(|| path.clone());
            }
        }
        lock(&state.engine)
            .unwrap()
            .as_mut()
            .unwrap()
            .features
            .push("image_lowlight".into());
        (directory, state, path)
    }

    #[test]
    fn expand_is_refused_until_labs_has_it_on_the_engine_lists_it_and_the_add_on_is_there() {
        let (_directory, state) = estimate_state();
        let family = "flux2-klein-4b";
        // 1. Settings > Labs > Expand is off by default: nothing resolves, whatever else is true.
        assert!(!lock(&state.settings).unwrap().expand);
        let error = expand_lora_path(&state, family).unwrap_err().to_string();
        assert!(error.contains("Expand is off"), "{error}");
        // 2. On, but an engine without the feature.
        lock(&state.settings).unwrap().expand = true;
        let error = expand_lora_path(&state, family).unwrap_err().to_string();
        assert!(error.contains("cannot expand"), "{error}");
        // 3. Engine lists it, add-on not downloaded.
        lock(&state.engine)
            .unwrap()
            .as_mut()
            .unwrap()
            .features
            .push(EDIT_EXPAND_FEATURE.into());
        let error = expand_lora_path(&state, family).unwrap_err().to_string();
        assert!(error.contains("not downloaded"), "{error}");
        // 4. Downloaded: the file where the downloader puts it.
        let addon = crate::editing::task_addons_in(&state.model_root())
            .unwrap()
            .into_iter()
            .find(|addon| addon.task.as_deref() == Some("expand"))
            .unwrap();
        let file = &addon.files[0];
        let folder = state.model_root().join(family);
        fs::create_dir_all(&folder).unwrap();
        let path = folder.join(&file.filename);
        fs::File::create(&path)
            .unwrap()
            .set_sparse_len(file.size_bytes)
            .unwrap();
        assert_eq!(expand_lora_path(&state, family).unwrap(), path);
        // 5. Switched off again: refused again, the file does not matter.
        lock(&state.settings).unwrap().expand = false;
        assert!(expand_lora_path(&state, family).is_err());
    }

    #[test]
    fn expand_enlarges_its_new_area_with_localsr_photo_s_when_it_is_installed() {
        let (directory, state) = estimate_state();
        let set = |installed: bool, path: Option<String>| {
            for model in &mut lock(&state.catalog).unwrap().models {
                if model.model_id == EXPAND_PHOTO_MODEL_ID {
                    model.installed = installed;
                    model.installed_path = path.clone();
                }
            }
        };
        assert!(lock(&state.catalog)
            .unwrap()
            .models
            .iter()
            .any(|model| model.model_id == EXPAND_PHOTO_MODEL_ID));
        set(false, None);
        assert_eq!(expand_upscale_model_path(&state).unwrap(), None);
        let path = directory
            .path()
            .join("4xLocalSRPhoto_PULSE-64x8.safetensors");
        fs::write(&path, "weights").unwrap();
        let path = path.to_string_lossy().into_owned();
        set(true, Some(path.clone()));
        assert_eq!(expand_upscale_model_path(&state).unwrap(), Some(path));
        set(true, Some(String::new()));
        assert_eq!(expand_upscale_model_path(&state).unwrap(), None);
    }

    #[test]
    fn the_memory_check_of_an_expand_counts_localsr_photo_s_when_it_is_installed() {
        let (directory, state) = estimate_state();
        let set = |installed: bool, path: Option<String>| {
            for model in &mut lock(&state.catalog).unwrap().models {
                if model.model_id == EXPAND_PHOTO_MODEL_ID {
                    model.installed = installed;
                    model.installed_path = path.clone();
                }
            }
        };
        let path = directory
            .path()
            .join("4xLocalSRPhoto_PULSE-64x8.safetensors");
        fs::write(&path, "weights").unwrap();
        let path = path.to_string_lossy().into_owned();
        set(true, Some(path.clone()));
        // The window says only that the candidate expands; the host adds the installed path.
        let mut input = serde_json::json!({"model_id": "flux2_klein_4b_q4_0", "expand": true});
        expand_preview_input(&state, &mut input).unwrap();
        assert_eq!(
            input,
            serde_json::json!({"model_id": "flux2_klein_4b_q4_0", "expand_upscale_model_path": path})
        );
        // Not an expand: no path, whatever the window sent.
        let mut input =
            serde_json::json!({"model_id": "m", "expand_upscale_model_path": "/elsewhere"});
        expand_preview_input(&state, &mut input).unwrap();
        assert_eq!(input, serde_json::json!({"model_id": "m"}));
        // Photo S not installed: the expand is checked without it.
        set(false, None);
        let mut input = serde_json::json!({"model_id": "m", "expand": true});
        expand_preview_input(&state, &mut input).unwrap();
        assert_eq!(input, serde_json::json!({"model_id": "m"}));
    }

    #[test]
    fn expand_only_goes_to_engines_that_list_the_feature() {
        let (_directory, state) = estimate_state();
        let request = serde_json::json!({
            "type": "edit_job_request",
            "data": {"expand": {"left": 1, "top": 0, "right": 0, "bottom": 0}}
        });
        lock(&state.engine)
            .unwrap()
            .as_mut()
            .unwrap()
            .features
            .retain(|feature| feature != EDIT_EXPAND_FEATURE);
        assert_eq!(
            queued_engine_refusal(&state, &request),
            Some(EDIT_EXPAND_UNSUPPORTED)
        );
        lock(&state.engine)
            .unwrap()
            .as_mut()
            .unwrap()
            .features
            .push(EDIT_EXPAND_FEATURE.into());
        assert_eq!(queued_engine_refusal(&state, &request), None);
        let plain = serde_json::json!({"type": "edit_job_request", "data": {}});
        assert_eq!(queued_engine_refusal(&state, &plain), None);
    }

    /// Restore at Same size with nothing but Low light.
    fn brightened_alone(ids: &[&str]) -> StartBatchInput {
        StartBatchInput {
            media_ids: ids.iter().map(|id| (*id).to_owned()).collect(),
            batch_mode: true,
            model_id: String::new(),
            output_scale: 1,
            step_stages: vec![lowlight_step(0.5)],
            ..input("denoise")
        }
    }

    fn lowlight_stage(request: &serde_json::Value) -> Option<&serde_json::Value> {
        request["data"]["stages"]
            .as_array()?
            .iter()
            .find(|stage| stage["step"] == "lowlight")
    }

    fn next_request(state: &AppState) -> serde_json::Value {
        let job = lock(&state.database)
            .unwrap()
            .next_queued_job()
            .unwrap()
            .unwrap();
        serde_json::from_str(&job.request_json).unwrap()
    }

    #[test]
    fn the_low_light_model_is_no_primary_model() {
        let catalog = crate::catalog::bundled_catalog().unwrap();
        let model = catalog
            .models
            .iter()
            .find(|model| model.model_id == "cidnet_lowlight")
            .unwrap();
        for task in ["denoise", "upscale", "video"] {
            let refusal = validate_model_for_task(model, task)
                .unwrap_err()
                .to_string();
            assert!(
                refusal.contains("the Low light model cannot be used as the primary model"),
                "{task}: {refusal}"
            );
        }
    }

    #[test]
    fn the_faces_model_is_no_primary_model() {
        let catalog = crate::catalog::bundled_catalog().unwrap();
        // The bundled catalog has no face model yet; a stand-in carries the purpose.
        let mut model = catalog
            .models
            .iter()
            .find(|model| model.model_id == "cidnet_lowlight")
            .unwrap()
            .clone();
        model.purposes = vec!["face_recovery".into()];
        for task in ["denoise", "upscale", "video"] {
            let refusal = validate_model_for_task(&model, task)
                .unwrap_err()
                .to_string();
            assert!(
                refusal.contains("the Faces model cannot be used as the primary model"),
                "{task}: {refusal}"
            );
        }
        model.purposes = vec!["diagnosis".into()];
        for task in ["denoise", "upscale", "video"] {
            let refusal = validate_model_for_task(&model, task)
                .unwrap_err()
                .to_string();
            assert!(
                refusal.contains("the Photo Check model cannot be used as the primary model"),
                "{task}: {refusal}"
            );
        }
    }

    #[test]
    fn low_light_alone_is_named_brightened() {
        let mut alone = brightened_alone(&["a"]);
        alone.output_format = "jpg".into();
        assert_eq!(output_ending(&alone), ("_brightened".to_owned(), "jpg"));
        let mut with_fix = alone.clone();
        with_fix.fix_stages = vec![crate::types::FixStageSelection {
            fix: "noise".into(),
            model_id: "denoise_realplksr_1x".into(),
            ..Default::default()
        }];
        assert_eq!(output_ending(&with_fix).0, "_denoised");
        let mut upscaled = alone.clone();
        upscaled.task = "upscale".into();
        upscaled.model_id = "span_photo_x4".into();
        upscaled.output_scale = 2;
        assert_eq!(output_ending(&upscaled).0, "_upscaled_2x");
        let mut repaired = alone.clone();
        repaired.step_stages.insert(
            0,
            StepStageSelection {
                step: "repair".into(),
                mask_path: Some("/masks/a-1.png".into()),
                ..StepStageSelection::default()
            },
        );
        assert_eq!(output_ending(&repaired).0, "_repaired");
        let mut cutout = alone;
        cutout.step_stages.push(StepStageSelection {
            step: "remove_background".into(),
            model_id: Some("birefnet_general".into()),
            ..StepStageSelection::default()
        });
        assert_eq!(output_ending(&cutout).0, "_cutout");
    }

    #[test]
    fn a_lowlight_strength_outside_0_to_1_is_refused() {
        for strength in [0.0, 0.1, 0.5, 1.0] {
            assert!(
                validate_step_stages(&[lowlight_step(strength)], Some("image")).is_ok(),
                "{strength}"
            );
        }
        for strength in [2.0, 1.01, -0.1] {
            assert!(
                validate_step_stages(&[lowlight_step(strength)], Some("image")).is_err(),
                "{strength}"
            );
        }
        assert!(validate_step_stages(&[lowlight_step(0.5)], Some("video")).is_err());
    }

    #[test]
    fn the_stage_runs_after_repair_and_before_the_background_and_carries_its_strength() {
        let (_directory, state, path) = lowlight_state(true);
        let mut photo = input("upscale");
        photo.model_id = "hat_s_x4".into();
        photo.media_ids = vec!["a".into()];
        photo.fix_stages = vec![crate::types::FixStageSelection {
            fix: "noise".into(),
            model_id: "scunet_color_real_psnr".into(),
            ..Default::default()
        }];
        photo.step_stages = vec![
            StepStageSelection {
                step: "remove_background".into(),
                model_id: Some("birefnet_general".into()),
                ..StepStageSelection::default()
            },
            lowlight_step(0.8),
            StepStageSelection {
                step: "repair".into(),
                mask_path: Some("/masks/a-1.png".into()),
                ..StepStageSelection::default()
            },
        ];
        for model in &mut lock(&state.catalog).unwrap().models {
            if model.model_id == "birefnet_general" {
                model.installed = true;
                model.installed_path = Some(path.clone());
            }
        }
        let message = build_job_message(
            "job",
            &photo_media(),
            Path::new("/out/photo.png"),
            Path::new("/work"),
            &photo,
            &resolve_model_selection(&state, &photo).unwrap(),
        )
        .unwrap();
        let stages = message["data"]["stages"].as_array().unwrap();
        let order: Vec<&str> = stages
            .iter()
            .map(|stage| {
                stage["step"]
                    .as_str()
                    .or_else(|| stage["kind"].as_str())
                    .unwrap()
            })
            .collect();
        assert_eq!(
            order,
            [
                "repair",
                "lowlight",
                "remove_background",
                "restore",
                "upscale"
            ]
        );
        assert_eq!(
            stages[1],
            serde_json::json!({
                "kind": "lowlight",
                "step": "lowlight",
                "model_id": "cidnet_lowlight",
                "model_path": path,
                "params": {"lowlight_strength": 0.8}
            })
        );
    }

    #[test]
    fn a_start_waits_for_the_model_and_an_old_engine_is_told_to_update() {
        let (_directory, state, _path) = lowlight_state(false);
        let refusal = start_jobs_checked(&state, brightened_alone(&["a"]))
            .unwrap_err()
            .to_string();
        assert!(
            refusal.contains("download and verify the model for Low light first"),
            "{refusal}"
        );
        let (_directory, state, _path) = lowlight_state(true);
        lock(&state.engine)
            .unwrap()
            .as_mut()
            .unwrap()
            .features
            .retain(|feature| feature != "image_lowlight");
        let refusal = start_jobs_checked(&state, brightened_alone(&["a"]))
            .unwrap_err()
            .to_string();
        assert!(
            refusal.contains("This engine cannot run Low light. Update LocalSR."),
            "{refusal}"
        );
    }

    #[test]
    fn a_queued_lowlight_job_is_sent_with_the_model_path_of_the_day() {
        let (directory, state, queued_path) = lowlight_state(true);
        start_jobs_checked(&state, brightened_alone(&["a"])).unwrap();
        let queued = next_request(&state);
        assert_eq!(
            lowlight_stage(&queued).unwrap()["model_path"],
            queued_path.as_str()
        );
        // The file moved (a changed model folder): the path sent is the installed one now.
        let moved = directory.path().join("elsewhere.safetensors");
        fs::write(&moved, "weights").unwrap();
        let moved = moved.to_string_lossy().into_owned();
        for model in &mut lock(&state.catalog).unwrap().models {
            if model.model_id == "cidnet_lowlight" {
                model.installed_path = Some(moved.clone());
            }
        }
        for batch in [false, true] {
            let mut sent = queued.clone();
            if batch {
                sent = serde_json::json!({"type": "image_batch_request", "data": {"jobs": [sent["data"].clone()]}});
            }
            use_current_programs(&state, &mut sent).unwrap();
            let job = if batch {
                serde_json::json!({"data": sent["data"]["jobs"][0].clone()})
            } else {
                sent.clone()
            };
            assert_eq!(lowlight_stage(&job).unwrap()["model_path"], moved.as_str());
        }
        // Removed since it was queued: the job fails with the start's text.
        for model in &mut lock(&state.catalog).unwrap().models {
            if model.model_id == "cidnet_lowlight" {
                model.installed = false;
                model.installed_path = None;
            }
        }
        let mut sent = queued;
        let error = use_current_programs(&state, &mut sent)
            .unwrap_err()
            .to_string();
        assert!(
            error.contains("Choose or download the required models before starting."),
            "{error}"
        );
    }
}

mod dereflect {
    use super::*;

    fn dereflect_step(model_id: &str) -> StepStageSelection {
        StepStageSelection {
            step: "dereflect".into(),
            model_id: Some(model_id.into()),
            ..StepStageSelection::default()
        }
    }

    /// The estimate state with WindowSeat Q2's files in the model folder or not (sparse files of
    /// the catalog's sizes), and the engine's feature.
    fn dereflect_state(installed: bool) -> (tempfile::TempDir, Arc<AppState>, PathBuf) {
        let (directory, state) = estimate_state();
        lock(&state.capabilities)
            .unwrap()
            .devices
            .push(crate::types::DeviceInfo {
                id: "mps".into(),
                device_type: "mps".into(),
                total_memory: 16 << 30,
                free_memory: 12 << 30,
                is_integrated: true,
                ..Default::default()
            });
        let model_root = state.model_root();
        let models = crate::editing::step_models_in(&model_root).unwrap();
        let q2 = models
            .iter()
            .find(|model| model.model_id == "windowseat_q2")
            .unwrap();
        let folder = model_root.join(&q2.family);
        if installed {
            fs::create_dir_all(&folder).unwrap();
            for file in &q2.files {
                fs::File::create(folder.join(&file.filename))
                    .unwrap()
                    .set_sparse_len(file.size_bytes)
                    .unwrap();
            }
        }
        lock(&state.engine)
            .unwrap()
            .as_mut()
            .unwrap()
            .features
            .push("image_dereflect".into());
        (directory, state, folder)
    }

    /// Restore at Same size with nothing but Reflections.
    fn dereflected_alone(ids: &[&str]) -> StartBatchInput {
        StartBatchInput {
            media_ids: ids.iter().map(|id| (*id).to_owned()).collect(),
            batch_mode: true,
            model_id: String::new(),
            output_scale: 1,
            device: "mps".into(),
            step_stages: vec![dereflect_step("windowseat_q2")],
            ..input("denoise")
        }
    }

    fn dereflect_stage(request: &serde_json::Value) -> Option<&serde_json::Value> {
        request["data"]["stages"]
            .as_array()?
            .iter()
            .find(|stage| stage["step"] == "dereflect")
    }

    #[test]
    fn reflections_refuse_cpu_before_the_job_can_queue() {
        let (_directory, state, _folder) = dereflect_state(true);
        let mut photo = dereflected_alone(&["a"]);
        photo.device = "cpu".into();
        let refusal = start_jobs_checked(&state, photo).unwrap_err().to_string();
        assert!(
            refusal.contains("Reflections needs Apple silicon or a CUDA or ROCm graphics card.")
        );
        assert!(lock(&state.database)
            .unwrap()
            .next_queued_job()
            .unwrap()
            .is_none());
    }

    #[test]
    fn a_dereflect_entry_must_name_one_of_its_sizes() {
        let (_directory, state, _folder) = dereflect_state(true);
        for model_id in [
            "cidnet_lowlight",
            "qwen_edit_2511_q2_k",
            "qwen_edit_2511_lightning_4step",
        ] {
            let mut photo = dereflected_alone(&["a"]);
            photo.step_stages = vec![dereflect_step(model_id)];
            let refusal = start_jobs_checked(&state, photo).unwrap_err().to_string();
            assert!(
                refusal.contains("Reflections must use one of its own models"),
                "{model_id}: {refusal}"
            );
        }
        // It has no parameters.
        let mut with_params = dereflect_step("windowseat_q2");
        with_params.params = Some(serde_json::Map::from_iter([(
            "strength".into(),
            serde_json::json!(0.5),
        )]));
        assert!(validate_step_stages(&[with_params], Some("image")).is_err());
        assert!(validate_step_stages(&[dereflect_step("windowseat_q2")], Some("image")).is_ok());
        assert!(validate_step_stages(&[dereflect_step("windowseat_q2")], Some("video")).is_err());
    }

    #[test]
    fn reflections_alone_is_named_dereflected() {
        let mut alone = dereflected_alone(&["a"]);
        alone.output_format = "jpg".into();
        assert_eq!(output_ending(&alone), ("_dereflected".to_owned(), "jpg"));
        // It runs before Low light, so it names the result.
        let mut brightened = alone.clone();
        brightened.step_stages.push(StepStageSelection {
            step: "lowlight".into(),
            model_id: Some("cidnet_lowlight".into()),
            ..StepStageSelection::default()
        });
        assert_eq!(output_ending(&brightened).0, "_dereflected");
        let mut with_fix = alone.clone();
        with_fix.fix_stages = vec![crate::types::FixStageSelection {
            fix: "noise".into(),
            model_id: "denoise_realplksr_1x".into(),
            ..Default::default()
        }];
        assert_eq!(output_ending(&with_fix).0, "_denoised");
        let mut upscaled = alone;
        upscaled.task = "upscale".into();
        upscaled.model_id = "span_photo_x4".into();
        upscaled.output_scale = 2;
        assert_eq!(output_ending(&upscaled).0, "_upscaled_2x");
    }

    #[test]
    fn a_start_waits_for_the_files_and_an_old_engine_is_told_to_update() {
        let (_directory, state, _folder) = dereflect_state(false);
        let refusal = start_jobs_checked(&state, dereflected_alone(&["a"]))
            .unwrap_err()
            .to_string();
        assert!(
            refusal.contains("Choose or download the required models before starting."),
            "{refusal}"
        );
        let (_directory, state, _folder) = dereflect_state(true);
        lock(&state.engine)
            .unwrap()
            .as_mut()
            .unwrap()
            .features
            .retain(|feature| feature != "image_dereflect");
        let refusal = start_jobs_checked(&state, dereflected_alone(&["a"]))
            .unwrap_err()
            .to_string();
        assert!(
            refusal.contains("This engine cannot run Reflections. Update LocalSR."),
            "{refusal}"
        );
    }

    #[test]
    fn the_stage_sends_the_bundle_folder_after_repair_and_before_low_light() {
        let (_directory, state, folder) = dereflect_state(true);
        let mut photo = input("upscale");
        photo.model_id = "hat_s_x4".into();
        photo.media_ids = vec!["a".into()];
        photo.step_stages = vec![
            StepStageSelection {
                step: "lowlight".into(),
                model_id: Some("cidnet_lowlight".into()),
                ..StepStageSelection::default()
            },
            dereflect_step("windowseat_q2"),
            StepStageSelection {
                step: "repair".into(),
                mask_path: Some("/masks/a-1.png".into()),
                ..StepStageSelection::default()
            },
        ];
        for model in &mut lock(&state.catalog).unwrap().models {
            if model.model_id == "cidnet_lowlight" {
                model.installed = true;
                model.installed_path = Some("/m/cidnet_lowlight.safetensors".into());
            }
        }
        let message = build_job_message(
            "job",
            &photo_media(),
            Path::new("/out/photo.png"),
            Path::new("/work"),
            &photo,
            &resolve_model_selection(&state, &photo).unwrap(),
        )
        .unwrap();
        let stages = message["data"]["stages"].as_array().unwrap();
        let order: Vec<&str> = stages
            .iter()
            .map(|stage| {
                stage["step"]
                    .as_str()
                    .or_else(|| stage["kind"].as_str())
                    .unwrap()
            })
            .collect();
        assert_eq!(order, ["repair", "dereflect", "lowlight", "upscale"]);
        assert_eq!(
            stages[1],
            serde_json::json!({
                "kind": "dereflect",
                "step": "dereflect",
                "model_id": "windowseat_q2",
                "model_path": folder.to_string_lossy(),
            })
        );
    }

    #[test]
    fn a_queued_dereflect_job_is_sent_with_the_folder_of_the_day() {
        let (_directory, state, folder) = dereflect_state(true);
        start_jobs_checked(&state, dereflected_alone(&["a"])).unwrap();
        let job = lock(&state.database)
            .unwrap()
            .next_queued_job()
            .unwrap()
            .unwrap();
        let mut queued: serde_json::Value = serde_json::from_str(&job.request_json).unwrap();
        assert_eq!(
            dereflect_stage(&queued).unwrap()["model_path"],
            folder.to_string_lossy().as_ref()
        );
        // A path in the queue file is never what is sent.
        queued["data"]["stages"][0]["model_path"] = serde_json::json!("/elsewhere");
        let mut sent = queued.clone();
        use_current_programs(&state, &mut sent).unwrap();
        assert_eq!(
            dereflect_stage(&sent).unwrap()["model_path"],
            folder.to_string_lossy().as_ref()
        );
        // A size removed since: the job fails with the start's text.
        fs::remove_dir_all(&folder).unwrap();
        let error = use_current_programs(&state, &mut queued)
            .unwrap_err()
            .to_string();
        assert!(
            error.contains("Choose or download the required models before starting."),
            "{error}"
        );
    }
}

/// Edit batches (#199): one instruction on every photo of the list, one job per photo.
pub(crate) mod edit_batches {
    use super::*;

    /// A Mac host ready to edit with Qwen Q2_K, and its photos: `a`, `b` and `c` at
    /// 512 × 512, `wide` at 768 × 512, `clip` a video, `waiting` not probed yet.
    pub(crate) fn edit_state(directory: &Path) -> AppState {
        let state = AppState::from_paths(AppPaths::under(&directory.join("app"))).unwrap();
        let qwen = crate::editing::catalog_in(&state.model_root())
            .unwrap()
            .into_iter()
            .find(|model| model.model_id == "qwen_edit_2511_q2_k")
            .unwrap();
        let folder = state.paths.model_root.join(&qwen.family);
        fs::create_dir_all(&folder).unwrap();
        for file in &qwen.files {
            fs::File::create(folder.join(&file.filename))
                .unwrap()
                .set_sparse_len(file.size_bytes)
                .unwrap();
        }
        let sd_cli = directory.join("sd-cli");
        fs::write(&sd_cli, b"rt").unwrap();
        *lock(&state.edit_runtime).unwrap() = sd_cli.to_string_lossy().into_owned();
        lock(&state.runtime).unwrap().worker = "ready".into();
        *lock(&state.engine).unwrap() = Some(crate::types::EngineInfo {
            protocol_version: 1,
            minimum_protocol_version: 1,
            engine_id: "test".into(),
            engine_version: "0.7.0".into(),
            features: vec!["image_edit".into()],
            model_formats: vec![],
            video_engines: vec![],
        });
        lock(&state.capabilities)
            .unwrap()
            .devices
            .push(crate::types::DeviceInfo {
                id: "mps".into(),
                device_type: "mps".into(),
                name: "Apple GPU".into(),
                ..Default::default()
            });
        let photos: [(&str, &str, u32, u32, bool); 6] = [
            ("a", "image", 512, 512, true),
            ("b", "image", 512, 512, true),
            ("c", "image", 512, 512, true),
            ("wide", "image", 768, 512, true),
            ("clip", "video", 512, 512, true),
            ("waiting", "image", 0, 0, false),
        ];
        for (id, kind, width, height, probed) in photos {
            let path = directory.join(format!(
                "{id}.{}",
                if kind == "video" { "mp4" } else { "png" }
            ));
            fs::write(&path, b"media").unwrap();
            state.grants.grant_media_file(&path);
            let path = path.to_string_lossy().into_owned();
            let db = lock(&state.database).unwrap();
            db.insert_media(id, &path, &format!("{id}.png"), kind)
                .unwrap();
            if probed {
                db.update_media_probe(
                    &path, kind, width, height, 1, 0.0, 0.0, "", "", "", false, "",
                )
                .unwrap();
            }
        }
        state
    }

    pub(crate) fn edit_input(ids: &[&str]) -> crate::editing::StartEditInput {
        crate::editing::StartEditInput {
            then_upscale: false,
            then_scale: None,
            media_id: ids.first().copied().unwrap_or("a").into(),
            media_ids: ids.iter().map(|id| (*id).to_owned()).collect(),
            launch_ids: Vec::new(),
            model_id: "qwen_edit_2511_q2_k".into(),
            prompt: "Add natural colour".into(),
            runtime_path: String::new(),
            device: "mps".into(),
            max_dimension: 512,
            steps: 40,
            seed: 42,
            accepted_terms: false,
            output_directory: String::new(),
            ask_output_directory: None,
            edit_text_encoder: "auto".into(),
            edit_vae: "auto".into(),
            edit_vram_limit_mb: None,
            edit_allow_any_size: None,
            edit_allow_over_minimum: None,
            speed: "full".into(),
            reference_ids: Vec::new(),
            expand: None,
            user_loras: Vec::new(),
        }
    }

    /// The queued jobs in the order the queue sends them, with their media.
    fn queued(state: &AppState) -> Vec<(String, Value)> {
        let database = lock(&state.database).unwrap();
        let media: std::collections::HashMap<String, String> = database
            .list_jobs()
            .unwrap()
            .into_iter()
            .map(|job| (job.id, job.media_id))
            .collect();
        database
            .queued_job_window(100)
            .unwrap()
            .into_iter()
            .map(|job| {
                (
                    media[&job.id].clone(),
                    serde_json::from_str(&job.request_json).unwrap(),
                )
            })
            .collect()
    }

    /// B17: an Edit result's name is cut as Start cuts it, so a long or CJK source name
    /// does not fail at save after minutes of work.
    #[test]
    fn a_long_source_name_gets_an_edit_result_name_that_fits() {
        let directory = tempfile::tempdir().unwrap();
        let state = edit_state(directory.path());
        // 80 CJK characters: 240 bytes, a name the file system takes.
        let stem = "写".repeat(80);
        let path = directory.path().join(format!("{stem}.png"));
        fs::write(&path, b"media").unwrap();
        state.grants.grant_media_file(&path);
        {
            let path = path.to_string_lossy().into_owned();
            let db = lock(&state.database).unwrap();
            db.insert_media("long", &path, "long.png", "image").unwrap();
            db.update_media_probe(&path, "image", 512, 512, 1, 0.0, 0.0, "", "", "", false, "")
                .unwrap();
        }
        start_edit_checked(&state, edit_input(&["long"])).unwrap();
        let (_, request) = queued(&state).pop().unwrap();
        let output = PathBuf::from(request["data"]["output_path"].as_str().unwrap());
        let name = output.file_name().unwrap().to_str().unwrap().to_owned();
        assert!(
            name.len() <= MAX_FILE_NAME_BYTES,
            "{} bytes: {name}",
            name.len()
        );
        let id = request["data"]["job_id"].as_str().unwrap();
        assert!(name.starts_with("写写"), "{name}");
        assert!(
            name.ends_with(&format!("_localsr_edit_{}.png", &id[..8])),
            "{name}"
        );
    }

    /// Where paths are limited (Windows' MAX_PATH), an Edit result fits the whole path, and a
    /// folder with no room for one is refused before anything is queued.
    #[test]
    fn an_edit_result_fits_a_limited_path_and_a_folder_without_room_is_refused() {
        let folder = PathBuf::from(format!("C:\\{}", "f".repeat(150)));
        let id = "0123456789abcdef";
        let output = edit_output_path(
            &folder,
            &format!("/in/{}.png", "n".repeat(200)),
            id,
            Some(260),
        );
        let units = output.to_string_lossy().encode_utf16().count();
        assert!(units < 260, "{units} units: {}", output.display());
        assert!(output
            .to_string_lossy()
            .ends_with("_localsr_edit_01234567.png"));
        assert!(check_room_for_ending(&folder, EDIT_NAME_ENDING.len() + 8, Some(260)).is_ok());
        let deep = PathBuf::from(format!("C:\\{}", "f".repeat(220)));
        let error = check_room_for_ending(&deep, EDIT_NAME_ENDING.len() + 8, Some(260))
            .unwrap_err()
            .to_string();
        assert!(error.contains("too long a path"), "{error}");
    }

    #[test]
    fn three_photos_queue_three_edits_in_list_order_with_one_prompt_and_seed() {
        let directory = tempfile::tempdir().unwrap();
        let state = edit_state(directory.path());
        start_edit_checked(&state, edit_input(&["c", "a", "b"])).unwrap();
        let jobs = queued(&state);
        assert_eq!(
            jobs.iter()
                .map(|(media, _)| media.as_str())
                .collect::<Vec<_>>(),
            ["c", "a", "b"]
        );
        let mut outputs = HashSet::new();
        for (media, request) in &jobs {
            let data = &request["data"];
            assert_eq!(request["type"], "edit_job_request");
            assert_eq!(data["prompt"], "Add natural colour");
            assert_eq!(data["seed"], 42);
            assert!(data["image_path"]
                .as_str()
                .unwrap()
                .ends_with(&format!("{media}.png")));
            let output = Path::new(data["output_path"].as_str().unwrap());
            let name = output.file_name().unwrap().to_string_lossy().into_owned();
            let id = data["job_id"].as_str().unwrap();
            assert_eq!(name, format!("{media}_localsr_edit_{}.png", &id[..8]));
            outputs.insert(name);
        }
        assert_eq!(outputs.len(), 3);
    }

    #[test]
    fn one_photo_that_cannot_run_refuses_the_batch_and_queues_nothing() {
        let directory = tempfile::tempdir().unwrap();
        let state = edit_state(directory.path());
        for (other, refusal) in [
            (
                "clip",
                "The chosen task does not match one or more media items.",
            ),
            (
                "waiting",
                "the preview for waiting.png is still being prepared",
            ),
            ("gone", "A selected media item no longer exists."),
        ] {
            let error = start_edit_checked(&state, edit_input(&["a", other, "b"]))
                .unwrap_err()
                .to_string();
            assert!(error.contains(refusal), "{other}: {error}");
            assert!(queued(&state).is_empty(), "{other}");
        }
        // A photo whose file was moved away since it was added.
        fs::remove_file(directory.path().join("b.png")).unwrap();
        let error = start_edit_checked(&state, edit_input(&["a", "b"]))
            .unwrap_err()
            .to_string();
        assert!(error.contains("b.png is no longer available"), "{error}");
        assert!(queued(&state).is_empty());
        // Already queued: the queue is not empty, so nothing new is admitted.
        start_edit_checked(&state, edit_input(&["c"])).unwrap();
        assert!(start_edit_checked(&state, edit_input(&["a", "c"])).is_err());
        assert_eq!(queued(&state).len(), 1);
    }

    #[test]
    fn without_media_ids_one_edit_is_queued_for_media_id_as_before() {
        let directory = tempfile::tempdir().unwrap();
        let state = edit_state(directory.path());
        let mut input = edit_input(&[]);
        input.media_id = "b".into();
        assert!(input.media_ids.is_empty());
        start_edit_checked(&state, input).unwrap();
        let jobs = queued(&state);
        assert_eq!(
            jobs.iter()
                .map(|(media, _)| media.as_str())
                .collect::<Vec<_>>(),
            ["b"]
        );
    }

    /// A reference image the person chose for the next edit, loaded and ready: the file is
    /// `refs/{name}` beside the photos, granted as choosing it in LocalSR's dialog grants it.
    /// Returns its id.
    pub(crate) fn ready_reference(state: &AppState, directory: &Path, name: &str) -> String {
        let folder = directory.join("refs");
        fs::create_dir_all(&folder).unwrap();
        let path = folder.join(name);
        fs::write(&path, format!("reference {name}")).unwrap();
        state.grants.grant_media_file(&path);
        {
            let mut engine = lock(&state.engine).unwrap();
            let features = &mut engine.as_mut().unwrap().features;
            if !features.iter().any(|f| f == EDIT_REFERENCES_FEATURE) {
                features.push(EDIT_REFERENCES_FEATURE.into());
            }
        }
        let id = format!("ref-{name}");
        lock(&state.edit_references)
            .unwrap()
            .push(crate::editing::StoredEditReference {
                id: id.clone(),
                path: path.to_string_lossy().into_owned(),
                name: name.into(),
                width: 64,
                height: 64,
                preview_data_url: String::new(),
                status: "ready".into(),
                error: String::new(),
            });
        id
    }

    /// The engine runs job `id`, as after the host sent it.
    pub(crate) fn running(state: &AppState, id: &str) {
        lock(&state.database)
            .unwrap()
            .set_job_status(id, "running")
            .unwrap();
        lock(&state.runtime)
            .unwrap()
            .begin_active_job(id.to_owned());
    }

    /// EQ H-1: an edit is added to a queue that runs, behind the jobs already in it.
    #[test]
    fn an_edit_joins_a_running_queue_and_runs_after_it() {
        let directory = tempfile::tempdir().unwrap();
        let state = edit_state(directory.path());
        start_edit_checked(&state, edit_input(&["a"])).unwrap();
        let first = queued(&state)[0].1["data"]["job_id"]
            .as_str()
            .unwrap()
            .to_owned();
        running(&state, &first);
        start_edit_checked(&state, edit_input(&["b", "c"])).unwrap();
        let waiting: Vec<String> = queued(&state).into_iter().map(|(media, _)| media).collect();
        assert_eq!(waiting, ["b", "c"]);
        // The running edit keeps the engine; the next to be sent is the first one added.
        let next = lock(&state.database)
            .unwrap()
            .next_queued_job()
            .unwrap()
            .unwrap();
        assert_ne!(next.id, first);
        assert_eq!(queued(&state)[0].1["data"]["job_id"], json!(next.id));
        assert_eq!(lock(&state.runtime).unwrap().active_job_id, first);
    }

    /// EQ H-2: a photo can have several edits in the queue; only the same edit again (the
    /// same request apart from its id and output name) is refused.
    #[test]
    fn two_instructions_on_one_photo_both_queue_and_the_same_edit_twice_is_refused() {
        let directory = tempfile::tempdir().unwrap();
        let state = edit_state(directory.path());
        start_edit_checked(&state, edit_input(&["a"])).unwrap();
        let mut warmer = edit_input(&["a"]);
        warmer.prompt = "Make the sky warmer".into();
        start_edit_checked(&state, warmer.clone()).unwrap();
        // Another seed is another edit too.
        let mut reseeded = edit_input(&["a"]);
        reseeded.seed = 7;
        start_edit_checked(&state, reseeded).unwrap();
        assert_eq!(queued(&state).len(), 3);
        for again in [edit_input(&["a"]), warmer] {
            let error = start_edit_checked(&state, again).unwrap_err().to_string();
            assert_eq!(error, "This edit is already in the queue.");
        }
        // A batch in which one photo already has this edit queues nothing.
        let error = start_edit_checked(&state, edit_input(&["b", "a"]))
            .unwrap_err()
            .to_string();
        assert_eq!(error, "This edit is already in the queue.");
        assert_eq!(queued(&state).len(), 3);
        // The same edit is refused while it runs, and taken again once it ended.
        let first = queued(&state)[0].1["data"]["job_id"]
            .as_str()
            .unwrap()
            .to_owned();
        running(&state, &first);
        assert!(start_edit_checked(&state, edit_input(&["a"])).is_err());
        lock(&state.database)
            .unwrap()
            .finish_job(&first, "completed", "", "")
            .unwrap();
        lock(&state.runtime).unwrap().take_active_job();
        start_edit_checked(&state, edit_input(&["a"])).unwrap();
        assert_eq!(queued(&state).len(), 3);
    }

    /// EQ H-2: an edit of a photo whose upscale waits or runs is queued too.
    #[test]
    fn an_edit_of_a_photo_with_an_upscale_in_the_queue_is_queued() {
        let directory = tempfile::tempdir().unwrap();
        let state = edit_state(directory.path());
        let upscale = json!({"type": "job_request", "data": {"job_id": "up",
            "image_path": directory.path().join("a.png"), "output_path": "/out/a.png",
            "model_path": "", "output_format": "png", "device": "cpu"}});
        lock(&state.database)
            .unwrap()
            .insert_job("up", "a", &upscale.to_string())
            .unwrap();
        start_edit_checked(&state, edit_input(&["a"])).unwrap();
        running(&state, "up");
        let mut second = edit_input(&["a"]);
        second.prompt = "Make the sky warmer".into();
        start_edit_checked(&state, second).unwrap();
        let photos: Vec<String> = queued(&state).into_iter().map(|(media, _)| media).collect();
        assert_eq!(photos, ["a", "a"]);
    }

    /// EQ H-3: reference images can be added and removed while a queue runs; a queued edit
    /// keeps the references it was queued with.
    #[test]
    fn references_change_while_an_edit_waits_and_it_keeps_its_own() {
        let directory = tempfile::tempdir().unwrap();
        let state = edit_state(directory.path());
        let first = ready_reference(&state, directory.path(), "first.png");
        let mut with_reference = edit_input(&["a"]);
        with_reference.reference_ids = vec![first.clone()];
        start_edit_checked(&state, with_reference).unwrap();
        let (_, queued_edit) = queued(&state).pop().unwrap();
        let copy = PathBuf::from(queued_edit["data"]["reference_paths"][0].as_str().unwrap());
        // The edit reads a copy LocalSR made in its own folder, not the person's file.
        assert_ne!(copy, directory.path().join("refs").join("first.png"));
        assert!(
            copy.starts_with(state.paths.next_root.join("edit-refs")),
            "{copy:?}"
        );
        assert_eq!(fs::read(&copy).unwrap(), b"reference first.png");
        // While it waits, the reference list changes.
        let other = directory.path().join("other.png");
        fs::write(&other, b"other").unwrap();
        state.grants.grant_media_file(&other);
        let (added, _) =
            add_edit_references_checked(&state, vec![other.to_string_lossy().into_owned()])
                .unwrap();
        assert_eq!(added.added, 1);
        remove_edit_references_checked(&state, &[first]).unwrap();
        fs::remove_file(directory.path().join("refs").join("first.png")).unwrap();
        let (_, still) = queued(&state).pop().unwrap();
        assert_eq!(
            still["data"]["reference_paths"],
            queued_edit["data"]["reference_paths"]
        );
        assert!(copy.is_file());
    }

    #[test]
    fn restarted_state_accepts_persisted_edit_reference_copies_without_path_not_allowed() {
        let directory = tempfile::tempdir().unwrap();
        let state = edit_state(directory.path());
        let reference = ready_reference(&state, directory.path(), "sky.png");
        let mut with_reference = edit_input(&["a"]);
        with_reference.reference_ids = vec![reference];
        start_edit_checked(&state, with_reference).unwrap();
        let job = lock(&state.database)
            .unwrap()
            .next_queued_job()
            .unwrap()
            .unwrap();
        drop(state);

        // Fresh AppState after restart has empty session edit_references and fresh grants.
        let restarted =
            AppState::from_paths(AppPaths::under(&directory.path().join("app"))).unwrap();
        *lock(&restarted.engine).unwrap() = Some(crate::types::EngineInfo {
            protocol_version: crate::types::PROTOCOL_VERSION,
            minimum_protocol_version: crate::types::PROTOCOL_VERSION,
            engine_id: "e".into(),
            engine_version: "1".into(),
            features: vec![
                "image".into(),
                "image_edit".into(),
                "edit_mask".into(),
                "edit_references".into(),
            ],
            model_formats: Vec::new(),
            video_engines: Vec::new(),
        });
        assert!(lock(&restarted.edit_references).unwrap().is_empty());
        assert!(check_queued_request(&restarted, &job.id, &job.request_json).is_ok());
    }

    /// EQ H-8: each job says what kind it is and carries the short label its row shows; for
    /// an edit, the instruction with its white space made single, cut to 40 characters.
    #[test]
    fn a_queued_edit_lists_its_kind_and_the_first_40_characters_of_its_instruction() {
        let directory = tempfile::tempdir().unwrap();
        let state = edit_state(directory.path());
        let mut long = edit_input(&["a"]);
        long.prompt = "  Remove the cable on the left\n and   the bird on the right side  ".into();
        start_edit_checked(&state, long).unwrap();
        let mut forty = edit_input(&["b"]);
        forty.prompt = "Make the sky warmer and the sea greener!".into();
        assert_eq!(forty.prompt.chars().count(), 40);
        start_edit_checked(&state, forty).unwrap();
        let mut accented = edit_input(&["c"]);
        accented.prompt = "Färbe den Himmel über dem See wärmer ein, bitte".into();
        start_edit_checked(&state, accented).unwrap();
        let jobs: Vec<Value> = lock(&state.database)
            .unwrap()
            .list_jobs()
            .unwrap()
            .into_iter()
            .map(|job| serde_json::to_value(job).unwrap())
            .collect();
        let of = |media: &str| {
            jobs.iter()
                .find(|job| job["media_id"] == media)
                .unwrap()
                .clone()
        };
        assert_eq!(of("a")["kind"], "edit");
        assert_eq!(
            of("a")["label"],
            "Remove the cable on the left and the bir…"
        );
        assert_eq!(of("b")["label"], "Make the sky warmer and the sea greener!");
        assert_eq!(
            of("c")["label"],
            "Färbe den Himmel über dem See wärmer ein…"
        );
    }

    #[test]
    fn start_edit_uses_each_photos_edit_strokes_and_requires_edit_mask_feature() {
        use crate::repair_mask::{RepairStroke, StrokeMode};

        let directory = tempfile::tempdir().unwrap();
        let state = edit_state(directory.path());
        let stroke = RepairStroke {
            mode: StrokeMode::Paint,
            size: 60.0,
            points: vec![100.0, 100.0, 200.0, 100.0],
        };
        let off_canvas = RepairStroke {
            mode: StrokeMode::Paint,
            size: 10.0,
            points: vec![2000.0, 2000.0],
        };
        set_step_strokes_checked(&state, "a", "edit", &[stroke]).unwrap();
        set_step_strokes_checked(&state, "c", "edit", &[off_canvas]).unwrap();

        let media = lock(&state.database).unwrap().list_media().unwrap();
        let a_media = media.iter().find(|item| item.id == "a").unwrap();
        let c_media = media.iter().find(|item| item.id == "c").unwrap();
        assert_eq!(a_media.step_areas.get("edit"), Some(&1));
        assert!(!c_media.step_areas.contains_key("edit"));

        // Without edit_mask feature, a painted edit is refused and queues nothing.
        let error = start_edit_checked(&state, edit_input(&["a", "b"]))
            .unwrap_err()
            .to_string();
        assert!(error.contains("cannot run"), "{error}");
        assert!(queued(&state).is_empty());

        // With edit_mask feature, only photo "a" gets mask_path; "b" and "c" stay unmasked.
        lock(&state.engine)
            .unwrap()
            .as_mut()
            .unwrap()
            .features
            .push(EDIT_MASK_FEATURE.into());
        start_edit_checked(&state, edit_input(&["a", "b", "c"])).unwrap();
        let jobs = queued(&state);
        assert_eq!(jobs.len(), 3);
        let mask_a = jobs[0].1["data"]["mask_path"].as_str().unwrap();
        assert!(Path::new(mask_a).is_file());
        assert!(jobs[1].1["data"].get("mask_path").is_none());
        assert!(jobs[2].1["data"].get("mask_path").is_none());
    }

    #[test]
    fn queue_contract_batch_chains_each_edit_with_its_own_mask_and_input() {
        let directory = tempfile::tempdir().unwrap();
        let state = edit_state(directory.path());
        lock(&state.engine)
            .unwrap()
            .as_mut()
            .unwrap()
            .features
            .push(EDIT_MASK_FEATURE.into());
        let stroke = crate::repair_mask::RepairStroke {
            mode: crate::repair_mask::StrokeMode::Paint,
            size: 60.0,
            points: vec![100.0, 100.0, 200.0, 100.0],
        };
        set_step_strokes_checked(&state, "a", "edit", &[stroke]).unwrap();
        set_chained_upscale_model(&state);
        let input = serde_json::from_value(json!({
            "media_id": "a", "media_ids": ["a", "b"], "model_id": "qwen_edit_2511_q2_k",
            "prompt": "Add natural colour", "runtime_path": "", "device": "mps",
            "max_dimension": 512, "steps": 40, "seed": 42, "accepted_terms": false,
            "output_directory": "", "then_upscale": true, "then_scale": 2
        }))
        .unwrap();
        start_edit_checked(&state, input).unwrap();
        let jobs = queued(&state);
        assert_eq!(jobs.len(), 4);
        let records = lock(&state.database).unwrap().list_jobs().unwrap();
        for (i, pair) in jobs.chunks_exact(2).enumerate() {
            assert_eq!(pair[0].0, pair[1].0);
            let edit = &pair[0].1;
            let upscale = &pair[1].1;
            assert_eq!(edit["type"], "edit_job_request");
            assert_eq!(upscale["type"], "job_request");
            assert_eq!(edit["data"]["mask_path"].is_string(), i == 0);
            assert_eq!(upscale["data"]["image_path"], edit["data"]["output_path"]);
            assert_eq!(upscale["data"]["output_scale"], 2);
            assert!(!upscale.to_string().contains("mask_path"));
            let child = records
                .iter()
                .find(|job| upscale["data"]["job_id"] == job.id)
                .unwrap();
            assert_eq!(
                child.chained_from.as_deref(),
                edit["data"]["job_id"].as_str()
            );
        }
    }

    pub(crate) fn set_chained_upscale_model(state: &AppState) {
        let checkpoint = state.model_root().join("hat.pth");
        fs::write(&checkpoint, b"weights").unwrap();
        let mut catalog = lock(&state.catalog).unwrap();
        let model = catalog
            .models
            .iter_mut()
            .find(|model| model.model_id == "hat_s_x4")
            .unwrap();
        model.installed = true;
        model.installed_path = Some(checkpoint.to_string_lossy().into_owned());
        let mut settings = lock(&state.settings).unwrap();
        settings.selected_model_id = model.model_id.clone();
        settings.device_id = "mps".into();
        settings.output_scale = 4;
    }

    #[test]
    fn queue_contract_removes_only_the_waiting_job_and_releases_its_files() {
        let directory = tempfile::tempdir().unwrap();
        let state = edit_state(directory.path());
        let reference = ready_reference(&state, directory.path(), "ref.png");
        let mut edit = edit_input(&["a"]);
        edit.reference_ids = vec![reference];
        start_edit_checked(&state, edit).unwrap();
        let waiting = lock(&state.database)
            .unwrap()
            .next_queued_job()
            .unwrap()
            .unwrap();
        let request: Value = serde_json::from_str(&waiting.request_json).unwrap();
        let copy = Path::new(request["data"]["reference_paths"][0].as_str().unwrap());
        assert!(copy.is_file());
        let custom = directory.path().join("custom.safetensors");
        fs::write(&custom, b"weights").unwrap();
        state
            .grants
            .reconcile_models(custom.to_str().unwrap(), &[], &Default::default(), &[]);
        state
            .grants
            .hold_models_for_job(&waiting.id, std::slice::from_ref(&custom));
        state
            .grants
            .reconcile_models("", &[], &Default::default(), &[]);
        assert!(state
            .grants
            .check_queued_model_path(&custom, &waiting.id)
            .is_ok());

        // The engine can already own a batch member that SQLite still calls queued.
        lock(&state.worker.cancellation)
            .unwrap()
            .job_ids
            .push(waiting.id.clone());
        assert!(remove_queued_checked(&state, &waiting.id).is_err());
        lock(&state.worker.cancellation).unwrap().job_ids.clear();
        remove_queued_checked(&state, &waiting.id).unwrap();

        let db = lock(&state.database).unwrap();
        assert!(db.job_request(&waiting.id).unwrap().is_none());
        assert!(db.get_media("a").unwrap().is_some());
        assert!(!copy.exists());
        assert!(state
            .grants
            .check_queued_model_path(&custom, &waiting.id)
            .is_err());
    }

    #[test]
    fn the_estimate_of_a_batch_is_the_sum_once_every_size_was_measured_twice() {
        let directory = tempfile::tempdir().unwrap();
        let state = edit_state(directory.path());
        let runs = std::cell::Cell::new(0);
        let finish = |media: &str, seconds: f64| {
            runs.set(runs.get() + 1);
            let request = json!({"type": "edit_job_request", "data": {
                "model_id": "qwen_edit_2511_q2_k", "device": "mps", "steps": 40,
                "max_dimension": 512, "prompt": "Earlier", "seed": 1}})
            .to_string();
            let database = lock(&state.database).unwrap();
            let id = format!("{media}-{}", runs.get());
            database.insert_job(&id, media, &request).unwrap();
            database
                .finish_job(&id, "completed", "out.png", "")
                .unwrap();
            database.record_job_duration(&id, seconds).unwrap();
        };
        let ask = |ids: &[&str]| estimate_edit_checked(&state, &edit_input(ids)).unwrap();
        // Two sizes: the square photos are measured twice, the wide one is not.
        finish("a", 100.0);
        finish("b", 100.0);
        assert_eq!(ask(&["a"]), Some(100.0));
        assert_eq!(ask(&["a", "b", "wide"]), None);
        finish("wide", 60.0);
        assert_eq!(ask(&["a", "b", "wide"]), None, "one run is not enough");
        finish("wide", 60.0);
        assert_eq!(ask(&["a", "b", "wide"]), Some(260.0));
        assert_eq!(ask(&["a", "b", "c"]), Some(300.0));
        // A photo that is not ready, or a video, gives no number.
        assert_eq!(ask(&["a", "waiting"]), None);
        assert_eq!(ask(&["a", "clip"]), None);
    }

    fn edit_recipe(id: &str) -> Recipe {
        serde_json::from_value(json!({
            "id": id, "name": "Colourise prints", "task": "edit", "model_id": "",
            "output_scale": 1, "tile_size": 0, "halo": 0, "precision": "",
            "safe_memory": false,
            "edit_prompt": "  Add natural colour to this black-and-white photo.  ",
            "edit_model_id": "qwen_edit_2511_q2_k", "edit_speed": "lightning",
            "edit_steps": 0, "edit_max_dimension": 512, "edit_seed": 42
        }))
        .unwrap()
    }

    #[test]
    fn an_edit_recipe_is_stored_with_its_six_settings_and_read_back() {
        let directory = tempfile::tempdir().unwrap();
        let paths = AppPaths::under(directory.path());
        let state = AppState::from_paths(paths.clone()).unwrap();
        let mut sent = edit_recipe("e1");
        // What only an Enhance recipe uses is not kept, whatever the window sends.
        sent.model_id = "hat_s_x4".into();
        sent.custom_model_path = "/elsewhere/model.safetensors".into();
        save_recipe_checked(&state, sent).unwrap();
        save_recipe_checked(&state, recipe_named("enhance")).unwrap();

        let restarted = AppState::from_paths(paths.clone()).unwrap();
        let recipes = lock(&restarted.recipes).unwrap().clone();
        let edit = recipes.iter().find(|recipe| recipe.id == "e1").unwrap();
        assert_eq!(edit.task, "edit");
        assert_eq!(
            edit.edit_prompt.as_deref(),
            Some("Add natural colour to this black-and-white photo.")
        );
        assert_eq!(edit.edit_model_id.as_deref(), Some("qwen_edit_2511_q2_k"));
        assert_eq!(edit.edit_speed.as_deref(), Some("lightning"));
        assert_eq!(edit.edit_steps, Some(0));
        assert_eq!(edit.edit_max_dimension, Some(512));
        assert_eq!(edit.edit_seed, Some(42));
        assert_eq!(edit.model_id, "");
        assert_eq!(edit.custom_model_path, "");
        // Another recipe keeps no Edit field, and the file has none for it.
        let file: Value =
            serde_json::from_str(&fs::read_to_string(&paths.settings).unwrap()).unwrap();
        let stored = file["recipes"].as_array().unwrap();
        let enhance = stored
            .iter()
            .find(|recipe| recipe["id"] == "enhance")
            .unwrap();
        for key in [
            "edit_prompt",
            "edit_model_id",
            "edit_speed",
            "edit_steps",
            "edit_max_dimension",
            "edit_seed",
        ] {
            assert!(enhance.get(key).is_none(), "{key}");
        }
        // Quality is optional: a model without the row stores none.
        let mut best_less = edit_recipe("e2");
        best_less.edit_speed = None;
        save_recipe_checked(&state, best_less).unwrap();
        assert!(lock(&state.recipes)
            .unwrap()
            .iter()
            .any(|recipe| recipe.id == "e2" && recipe.edit_speed.is_none()));
    }

    #[test]
    fn an_edit_recipe_at_automatic_size_is_saved_and_older_versions_read_a_valid_size() {
        // The window sends 0 (Automatic, the default) when it has no checked edit model.
        let directory = tempfile::tempdir().unwrap();
        let paths = AppPaths::under(directory.path());
        let state = AppState::from_paths(paths.clone()).unwrap();
        let mut automatic = edit_recipe("auto");
        automatic.edit_max_dimension = Some(0);
        save_recipe_checked(&state, automatic).unwrap();

        // LocalSR 0.7.4 refuses recipe edit sizes it does not offer: the file keeps 512 for
        // it, and 0.8.0 reads Automatic back.
        let file: Value =
            serde_json::from_str(&fs::read_to_string(&paths.settings).unwrap()).unwrap();
        let stored = file["recipes"]
            .as_array()
            .unwrap()
            .iter()
            .find(|recipe| recipe["id"] == "auto")
            .unwrap();
        assert_eq!(stored["edit_max_dimension"], 512);
        assert_eq!(stored["edit_max_dimension_080"], 0);
        let restarted = AppState::from_paths(paths).unwrap();
        let recipes = lock(&restarted.recipes).unwrap().clone();
        let edit = recipes.iter().find(|recipe| recipe.id == "auto").unwrap();
        assert_eq!(edit.edit_max_dimension, Some(0));
    }

    #[test]
    fn an_edit_recipe_that_could_not_run_is_refused() {
        let directory = tempfile::tempdir().unwrap();
        let state = AppState::from_paths(AppPaths::under(directory.path())).unwrap();
        type Change = Box<dyn Fn(&mut Recipe)>;
        let refused: [(&str, Change); 9] = [
            (
                "empty",
                Box::new(|recipe| recipe.edit_prompt = Some("   ".into())),
            ),
            ("absent", Box::new(|recipe| recipe.edit_prompt = None)),
            (
                "4001 characters",
                Box::new(|recipe| recipe.edit_prompt = Some("a".repeat(4001))),
            ),
            (
                "turbo",
                Box::new(|recipe| recipe.edit_speed = Some("turbo".into())),
            ),
            (
                "seed out of range",
                Box::new(|recipe| recipe.edit_seed = Some(u32::MAX)),
            ),
            (
                "no model",
                Box::new(|recipe| recipe.edit_model_id = Some(String::new())),
            ),
            (
                "a 65-character model id",
                Box::new(|recipe| recipe.edit_model_id = Some("m".repeat(65))),
            ),
            ("61 steps", Box::new(|recipe| recipe.edit_steps = Some(61))),
            (
                "an edit size not offered",
                Box::new(|recipe| recipe.edit_max_dimension = Some(640)),
            ),
        ];
        for (case, change) in refused {
            let mut recipe = edit_recipe("e");
            change(&mut recipe);
            assert!(save_recipe_checked(&state, recipe).is_err(), "{case}");
        }
        assert!(lock(&state.recipes).unwrap().is_empty());
        let mut longest = edit_recipe("e");
        longest.edit_prompt = Some("a".repeat(4000));
        save_recipe_checked(&state, longest).unwrap();
    }

    #[test]
    fn a_settings_file_with_an_edit_recipe_loads_and_its_pin_stays() {
        let directory = tempfile::tempdir().unwrap();
        let paths = AppPaths::under(directory.path());
        fs::create_dir_all(paths.settings.parent().unwrap()).unwrap();
        let recipe = serde_json::to_value(edit_recipe("e1")).unwrap();
        fs::write(
            &paths.settings,
            json!({"schema_version": 2, "ui": {"recipe_pins": ["e1"]}, "recipes": [recipe]})
                .to_string(),
        )
        .unwrap();
        let state = AppState::from_paths(paths).unwrap();
        let snapshot = state.snapshot().unwrap();
        assert_eq!(snapshot.recipes.len(), 1);
        assert_eq!(snapshot.recipes[0].task, "edit");
        assert_eq!(snapshot.settings.recipe_pins, ["e1"]);
    }

    /// The fields a recipe of LocalSR 0.6 and earlier must have; everything else it ignores.
    #[derive(serde::Deserialize)]
    #[allow(dead_code)]
    struct OlderRecipe {
        id: String,
        name: String,
        task: String,
        model_id: String,
        output_scale: u32,
        tile_size: u32,
        halo: u32,
        precision: String,
        safe_memory: bool,
    }

    #[test]
    fn an_edit_recipe_as_written_is_readable_by_an_older_localsr() {
        let directory = tempfile::tempdir().unwrap();
        let paths = AppPaths::under(directory.path());
        let state = AppState::from_paths(paths.clone()).unwrap();
        save_recipe_checked(&state, edit_recipe("e1")).unwrap();
        let file: Value =
            serde_json::from_str(&fs::read_to_string(&paths.settings).unwrap()).unwrap();
        // The schema an older version reads is unchanged, so it does not take the file for a
        // newer one it must leave alone.
        assert_eq!(file["schema_version"], 2);
        let older: Vec<OlderRecipe> = serde_json::from_value(file["recipes"].clone()).unwrap();
        assert_eq!(older[0].task, "edit");
        assert_eq!(older[0].precision, "fp32");
    }

    /// What LocalSR 0.6.3 saves as settings when a recipe is chosen there: its `applyRecipe`
    /// (`desktop/src/App.svelte` at v0.6.3-beta) over the settings it has, as JSON.
    fn applied_by_0_6_3(recipe: &Value, current: &Value) -> Value {
        let mut settings = current.clone();
        // A missing field is null in JSON: `??` takes the setting, `||` also an empty text.
        let either = |key: &str, empty_too: bool| -> Value {
            match &recipe[key] {
                Value::Null => current[key].clone(),
                Value::String(text) if empty_too && text.is_empty() => current[key].clone(),
                value => value.clone(),
            }
        };
        let restoring = recipe["task"] == "denoise"
            || (recipe["task"] == "video" && recipe["video_task"] == "denoise")
            || ((recipe["task"] == "upscale" || recipe["task"] == "video")
                && recipe["output_scale"] == 1);
        let task = if recipe["task"] == "upscale" && restoring {
            json!("denoise")
        } else {
            recipe["task"].clone()
        };
        // No catalog model has the id "" (the edit recipe's), so the scale is the recipe's.
        let scale = if restoring {
            json!(1)
        } else {
            recipe["output_scale"].clone()
        };
        for (key, value) in [
            ("task", task),
            ("selected_model_id", recipe["model_id"].clone()),
            ("output_scale", scale),
            ("output_format", either("output_format", false)),
            ("preserve_metadata", either("preserve_metadata", false)),
            ("jpeg_quality", either("jpeg_quality", false)),
            ("tile_size", recipe["tile_size"].clone()),
            ("halo", recipe["halo"].clone()),
            ("precision", recipe["precision"].clone()),
            ("safe_memory", recipe["safe_memory"].clone()),
            ("deflicker_window", either("deflicker_window", false)),
            ("video_container", either("video_container", true)),
            ("video_codec", either("video_codec", true)),
            (
                "video_hdr_mode",
                if recipe["video_hdr_mode"].is_null() {
                    json!("tone_map")
                } else {
                    recipe["video_hdr_mode"].clone()
                },
            ),
            (
                "video_target_resolution",
                if recipe["video_target_resolution"].is_null() {
                    json!(0)
                } else {
                    recipe["video_target_resolution"].clone()
                },
            ),
            ("video_crf", either("video_crf", false)),
            (
                "video_interpolation",
                match recipe["video_interpolation"].as_str() {
                    Some(value) if !value.is_empty() => json!(value),
                    _ => json!("off"),
                },
            ),
            (
                "video_interpolation_order",
                match recipe["video_interpolation_order"].as_str() {
                    Some(value) if !value.is_empty() => json!(value),
                    _ => json!("after_upscale"),
                },
            ),
            (
                "quality",
                match recipe["quality"].as_str() {
                    Some(value) if !value.is_empty() => json!(value),
                    _ => json!("custom"),
                },
            ),
            ("content", either("content", true)),
        ] {
            settings[key] = value;
        }
        settings
    }

    /// The rules of `validate_settings` at v0.6.3-beta for every field `applied_by_0_6_3` sets.
    fn valid_for_0_6_3(settings: &Value) -> Result<(), String> {
        let text = |key: &str| settings[key].as_str().unwrap_or("<not text>").to_owned();
        let number = |key: &str| settings[key].as_u64().unwrap_or(u64::MAX);
        let task = text("task");
        if !task.is_empty() && !matches!(task.as_str(), "upscale" | "denoise" | "edit" | "video") {
            return Err("unknown task".into());
        }
        if !matches!(text("quality").as_str(), "" | "quick" | "best" | "custom")
            || !matches!(text("content").as_str(), "" | "photo" | "illustration")
        {
            return Err("unsupported quality, content, fix, or preset pin setting".into());
        }
        let format_ok = matches!(
            text("output_format").as_str(),
            "png" | "jpg" | "tif" | "webp"
        ) || (text("output_format") == "heic" && cfg!(target_os = "macos"));
        if !format_ok
            || !matches!(text("video_hdr_mode").as_str(), "tone_map" | "preserve")
            || !matches!(text("precision").as_str(), "fp32" | "fp16" | "bf16")
            || !matches!(
                text("video_interpolation").as_str(),
                "off" | "x2" | "x4" | "fps60" | "fps120"
            )
            || !matches!(
                text("video_interpolation_order").as_str(),
                "after_upscale" | "before_upscale"
            )
        {
            return Err("unsupported output or precision setting".into());
        }
        if !(1..=8).contains(&number("output_scale"))
            || !(32..=2048).contains(&number("tile_size"))
            || number("halo") > 256
            || !(1..=9).contains(&number("deflicker_window"))
            || number("video_crf") > 51
            || !(1..=100).contains(&number("jpeg_quality"))
            || !matches!(
                number("video_target_resolution"),
                0 | 256 | 512 | 720 | 1080 | 1440 | 2160
            )
        {
            return Err("one or more numeric settings are out of range".into());
        }
        Ok(())
    }

    #[test]
    fn choosing_an_edit_recipe_in_localsr_0_6_3_saves_settings_its_host_accepts() {
        let directory = tempfile::tempdir().unwrap();
        let paths = AppPaths::under(directory.path());
        let state = AppState::from_paths(paths.clone()).unwrap();
        // Whatever the window sends in the fields an Edit recipe does not use.
        let mut sent = edit_recipe("e1");
        sent.output_format = "avif".into();
        sent.video_codec = "h264".into();
        sent.jpeg_quality = Some(0);
        save_recipe_checked(&state, sent).unwrap();
        let file: Value =
            serde_json::from_str(&fs::read_to_string(&paths.settings).unwrap()).unwrap();
        let written = &file["recipes"][0];
        // The settings of a 0.6.3 install: its defaults (FP32 then), and one that was in use.
        let mut current = serde_json::to_value(UiSettings::default()).unwrap();
        current["precision"] = json!("fp32");
        assert_eq!(valid_for_0_6_3(&current), Ok(()));
        let mut in_use = current.clone();
        in_use["output_format"] = json!("jpg");
        in_use["precision"] = json!("fp16");
        in_use["task"] = json!("upscale");
        for current in [current, in_use] {
            let applied = applied_by_0_6_3(written, &current);
            assert_eq!(valid_for_0_6_3(&applied), Ok(()), "{written}");
            assert_eq!(applied["task"], "edit");
        }
        // The values the first draft stored would have been refused there.
        let mut first_draft = written.clone();
        for (key, value) in [
            ("output_scale", json!(1)),
            ("tile_size", json!(0)),
            ("halo", json!(0)),
            ("precision", json!("")),
        ] {
            first_draft[key] = value;
        }
        let current = serde_json::to_value(UiSettings::default()).unwrap();
        assert!(valid_for_0_6_3(&applied_by_0_6_3(&first_draft, &current)).is_err());
    }
}

#[test]
fn a_portable_copy_opens_the_download_page_at_its_section() {
    let directory = tempfile::tempdir().unwrap();
    assert_eq!(
        download_page_for(&AppPaths::under(directory.path())),
        "https://localsr.com/download/"
    );
    assert_eq!(
        download_page_for(&AppPaths::portable_under(directory.path())),
        "https://localsr.com/download/#portable"
    );
    assert!(is_allowed_download_page_url(
        "https://localsr.com/download/#portable"
    ));
    assert!(is_allowed_download_page_url(
        "https://localsr.com/download/"
    ));
    assert!(is_allowed_download_page_url("https://localsr.com/download"));
    assert!(!is_allowed_download_page_url(
        "https://example.com/download"
    ));
}

mod kandinsky {
    use super::*;

    const Q8: &str = "kandinsky_imagesr_2_q8";

    /// The estimate state with Kandinsky ImageSR Q8 installed or not, and the engine's feature.
    fn kandinsky_state(installed: bool) -> (tempfile::TempDir, Arc<AppState>, String) {
        let (directory, state) = estimate_state();
        let bundle = directory.path().join("kandinsky_imagesr_2");
        fs::create_dir_all(&bundle).unwrap();
        let bundle = bundle.to_string_lossy().into_owned();
        for model in &mut lock(&state.catalog).unwrap().photo_models {
            if model.model_id == Q8 {
                model.installed = installed;
                model.installed_path = installed.then(|| bundle.clone());
            }
        }
        lock(&state.engine)
            .unwrap()
            .as_mut()
            .unwrap()
            .features
            .push(PHOTO_BUNDLE_FEATURE.into());
        (directory, state, bundle)
    }

    fn creativity(value: i64) -> Option<serde_json::Map<String, serde_json::Value>> {
        Some(serde_json::Map::from_iter([(
            CREATIVITY_PARAM.into(),
            serde_json::json!(value),
        )]))
    }

    fn photo(
        scale: u32,
        params: Option<serde_json::Map<String, serde_json::Value>>,
    ) -> StartBatchInput {
        StartBatchInput {
            media_ids: vec!["a".into()],
            model_id: Q8.into(),
            output_scale: scale,
            primary_params: params,
            ..input("upscale")
        }
    }

    fn next_request(state: &AppState) -> serde_json::Value {
        let job = lock(&state.database)
            .unwrap()
            .next_queued_job()
            .unwrap()
            .unwrap();
        serde_json::from_str(&job.request_json).unwrap()
    }

    fn primary(request: &serde_json::Value) -> &serde_json::Value {
        request["data"]["stages"]
            .as_array()
            .unwrap()
            .iter()
            .find(|stage| stage["role"] == "primary")
            .unwrap()
    }

    /// Lock order (B6): `prepare_start_input` holds `catalog` and then takes `engine`, so the
    /// send-time check of a queued bundle job must never wait for `catalog` while it holds
    /// `engine`. Here the test holds `catalog`, the check runs on another thread, and `engine`
    /// must stay free while that check waits; with the old order it stayed taken (a deadlock
    /// with Start, the estimate or Try others).
    #[test]
    fn the_send_time_bundle_check_never_holds_the_engine_while_it_waits_for_the_catalog() {
        let (_directory, state, _bundle) = kandinsky_state(true);
        let request = serde_json::json!({
            "type": "job_request",
            "data": {"stages": [{"kind": "upscale", "role": "primary", "model_id": Q8}]},
        });
        std::thread::scope(|scope| {
            let catalog = lock(&state.catalog).unwrap();
            let check = scope.spawn(|| queued_engine_refusal(&state, &request));
            std::thread::sleep(std::time::Duration::from_millis(200));
            let deadline = std::time::Instant::now() + std::time::Duration::from_secs(1);
            let mut engine_free = false;
            while std::time::Instant::now() < deadline {
                if state.engine.try_lock().is_ok() {
                    engine_free = true;
                    break;
                }
                std::thread::sleep(std::time::Duration::from_millis(10));
            }
            drop(catalog);
            assert_eq!(check.join().unwrap(), None);
            assert!(
                engine_free,
                "the check held engine while it waited for catalog"
            );
        });
    }

    #[test]
    fn a_job_sends_the_bundle_directory_and_its_creativity() {
        let (_directory, state, bundle) = kandinsky_state(true);
        start_jobs_checked(&state, photo(2, creativity(6))).unwrap();
        let request = next_request(&state);
        assert_eq!(request["data"]["model_path"], bundle.as_str());
        assert_eq!(request["data"]["output_scale"], 2);
        let stage = primary(&request);
        assert_eq!(stage["kind"], "upscale");
        assert_eq!(stage["model_id"], Q8);
        assert_eq!(stage["model_path"], bundle.as_str());
        assert_eq!(stage["params"], serde_json::json!({"creativity": 6}));
    }

    #[test]
    fn upscale_at_one_times_runs_its_own_x1() {
        let (_directory, state, _bundle) = kandinsky_state(true);
        let input = photo(1, None);
        assert!(!upscale_skips_sr(&input));
        assert!(upscale_skips_sr(&StartBatchInput {
            model_id: "hat_s_x4".into(),
            ..input.clone()
        }));
        start_jobs_checked(&state, input).unwrap();
        let request = next_request(&state);
        assert_eq!(request["data"]["output_scale"], 1);
        assert_eq!(primary(&request)["model_id"], Q8);
        assert!(primary(&request).get("params").is_none());
    }

    #[test]
    fn another_upscaler_never_gets_the_saved_creativity() {
        let (_directory, state, _bundle) = kandinsky_state(true);
        let mut other = photo(4, creativity(7));
        other.model_id = "hat_s_x4".into();
        start_jobs_checked(&state, other).unwrap();
        assert!(primary(&next_request(&state)).get("params").is_none());
    }

    #[test]
    fn a_creativity_above_eight_is_refused() {
        let (_directory, state, _bundle) = kandinsky_state(true);
        let error = start_jobs_checked(&state, photo(2, creativity(9)))
            .unwrap_err()
            .to_string();
        assert!(error.contains("creativity"), "{error}");
    }

    #[test]
    fn an_engine_without_the_feature_or_a_missing_bundle_is_refused() {
        let (_directory, state, _bundle) = kandinsky_state(true);
        lock(&state.engine)
            .unwrap()
            .as_mut()
            .unwrap()
            .features
            .retain(|feature| feature != PHOTO_BUNDLE_FEATURE);
        let error = start_jobs_checked(&state, photo(2, None))
            .unwrap_err()
            .to_string();
        assert!(error.contains("cannot run Kandinsky ImageSR"), "{error}");

        let (_directory, state, _bundle) = kandinsky_state(false);
        let error = start_jobs_checked(&state, photo(2, None))
            .unwrap_err()
            .to_string();
        assert!(error.contains("download and verify"), "{error}");
        let mut missing = Vec::new();
        resolve_model_selection_with(&state, &photo(2, None), Some(&mut missing)).unwrap();
        assert_eq!(missing, [Q8]);
    }

    #[test]
    fn video_restore_and_scales_above_four_are_refused() {
        let (_directory, state, _bundle) = kandinsky_state(true);
        let mut video = photo(2, None);
        video.task = "video".into();
        let error = resolve_model_selection(&state, &video)
            .err()
            .unwrap()
            .to_string();
        assert!(error.contains("runs in Upscale on photos"), "{error}");
        let error = resolve_model_selection(&state, &photo(6, None))
            .err()
            .unwrap()
            .to_string();
        assert!(error.contains("up to 4×"), "{error}");
    }

    #[test]
    fn a_queued_job_is_sent_with_the_bundle_of_the_day() {
        let (directory, state, bundle) = kandinsky_state(true);
        start_jobs_checked(&state, photo(2, creativity(3))).unwrap();
        let queued = next_request(&state);
        assert_eq!(primary(&queued)["model_path"], bundle.as_str());
        let moved = directory.path().join("moved").join("kandinsky_imagesr_2");
        fs::create_dir_all(&moved).unwrap();
        let moved = moved.to_string_lossy().into_owned();
        for model in &mut lock(&state.catalog).unwrap().photo_models {
            if model.model_id == Q8 {
                model.installed_path = Some(moved.clone());
            }
        }
        for batch in [false, true] {
            let mut sent = queued.clone();
            if batch {
                sent = serde_json::json!({"type": "image_batch_request", "data": {"jobs": [sent["data"].clone()]}});
            }
            use_current_programs(&state, &mut sent).unwrap();
            let job = if batch {
                serde_json::json!({"data": sent["data"]["jobs"][0].clone()})
            } else {
                sent.clone()
            };
            assert_eq!(primary(&job)["model_path"], moved.as_str());
            assert_eq!(job["data"]["model_path"], moved.as_str());
            assert_eq!(
                primary(&job)["params"],
                serde_json::json!({"creativity": 3})
            );
        }
        for model in &mut lock(&state.catalog).unwrap().photo_models {
            if model.model_id == Q8 {
                model.installed = false;
                model.installed_path = None;
            }
        }
        let mut sent = queued;
        let error = use_current_programs(&state, &mut sent)
            .unwrap_err()
            .to_string();
        assert!(
            error.contains("Choose or download the required models before starting."),
            "{error}"
        );
    }

    #[test]
    fn the_preview_patch_runs_the_same_stage_and_names_a_missing_bundle() {
        let (_directory, state, bundle) = kandinsky_state(true);
        let media = lock(&state.database)
            .unwrap()
            .get_media("a")
            .unwrap()
            .unwrap();
        let plan = patch_plan(&state, photo(2, creativity(5)), &media).unwrap();
        let stage = plan
            .stages
            .iter()
            .find(|s| s.role.as_deref() == Some("primary"))
            .unwrap();
        assert_eq!(stage.model_path.as_deref(), Some(bundle.as_str()));
        assert_eq!(stage.params, creativity(5));
        assert_eq!(plan.output_scale, 2);

        let (_directory, state, _bundle) = kandinsky_state(false);
        let media = lock(&state.database)
            .unwrap()
            .get_media("a")
            .unwrap()
            .unwrap();
        let plan = patch_plan(&state, photo(2, None), &media).unwrap();
        assert_eq!(plan.missing, [Q8]);
    }

    #[test]
    fn a_recipe_keeps_its_creativity_on_the_upscale_stage_from_zero_to_eight() {
        let base = serde_json::json!({"id":"r", "name":"r", "task":"upscale", "model_id":Q8,
            "output_scale":1, "tile_size":128, "halo":16, "precision":"fp32", "safe_memory":true});
        let mut recipe: Recipe = serde_json::from_value(base).unwrap();
        for (creativity, valid) in [(0, true), (4, true), (8, true), (9, false), (-1, false)] {
            recipe.stages = serde_json::from_value(serde_json::json!([
                {"kind":"restore","model_id":"noise","fix":"noise"},
                {"kind":"upscale","model_id":Q8,"params":{"creativity":creativity}}
            ]))
            .unwrap();
            assert_eq!(
                validate_recipe_stages(&recipe).is_ok(),
                valid,
                "{creativity}"
            );
        }
        recipe.stages = serde_json::from_value(serde_json::json!([
            {"kind":"upscale","model_id":Q8,"params":{"creativity":2.5}}
        ]))
        .unwrap();
        assert!(validate_recipe_stages(&recipe).is_err());
    }

    #[test]
    fn its_x1_result_is_named_enhanced_and_its_upscales_as_usual() {
        assert_eq!(output_ending(&photo(1, None)).0, "_enhanced");
        assert_eq!(output_ending(&photo(2, None)).0, "_upscaled_2x");
        let mut other = photo(1, None);
        other.model_id = "hat_s_x4".into();
        assert_eq!(output_ending(&other).0, "_upscaled_1x");
    }

    #[test]
    fn removing_q8_removes_its_rotated_weights_and_keeps_the_shared_vae() {
        let (_directory, state, _bundle) = kandinsky_state(true);
        let bundle = state.model_root().join("kandinsky_imagesr_2");
        fs::create_dir_all(&bundle).unwrap();
        let gguf = bundle.join("Kandinsky-ImageSR-2.0-x1-Q8_0.gguf");
        let rotated = gguf.with_extension("mlx-convrot-q8.safetensors");
        let vae = bundle.join("flux1_schnell_vae.safetensors");
        for file in [&gguf, &rotated, &vae] {
            fs::write(file, b"model data").unwrap();
        }
        lock(&state.catalog)
            .unwrap()
            .photo_models
            .iter_mut()
            .find(|model| model.model_id == "kandinsky_imagesr_2_bf16")
            .unwrap()
            .installed = true;

        assert!(remove_catalog_bundle(&state, Q8).unwrap());
        assert!(!gguf.exists());
        assert!(vae.exists());
        assert!(
            !rotated.exists(),
            "the generated MLX cache still occupies disk space"
        );
    }

    #[test]
    fn the_catalog_lists_kandinsky_variants_as_photo_bundles_with_their_licences() {
        let catalog = crate::catalog::bundled_catalog().unwrap();
        let ids: Vec<_> = catalog
            .photo_models
            .iter()
            .map(|m| m.model_id.as_str())
            .collect();
        assert_eq!(
            ids,
            [
                Q8,
                "kandinsky_imagesr_2_bf16",
                "kandinsky_imagesr_2_int8",
                "kandinsky_imagesr_2_flash_q8",
                crate::catalog::VOSR_MODEL_ID,
                crate::catalog::RECOVER_MODEL_ID
            ]
        );
        for model in catalog
            .photo_models
            .iter()
            .filter(|model| model.engine_kind == "kandinsky_sr")
        {
            assert_eq!(model.scales, [1, 2, 4]);
            // The TAEF1 preview decoder (353) is offered on Q8, BF16 and Flash; the AMD-only
            // INT8 (lane 400) came later and was not tried with it.
            if model.model_id == "kandinsky_imagesr_2_int8" {
                assert_eq!(model.parameters, [CREATIVITY_PARAM]);
            } else {
                assert_eq!(model.parameters, [CREATIVITY_PARAM, "fast_preview_decoder"]);
            }
            assert_eq!(model.license_name, "MIT AND Apache-2.0");
            assert!(model.attribution_required);
            let parts: Vec<_> = model
                .licenses
                .iter()
                .map(|l| l.license_name.as_str())
                .collect();
            assert_eq!(parts, ["MIT", "Apache-2.0"]);
            assert!(crate::catalog::photo_model_runs_at_1x(&model.model_id));
        }
        assert!(!crate::catalog::photo_model_runs_at_1x("hat_s_x4"));
        assert_eq!(
            crate::catalog::bundles(&catalog)
                .filter(|model| model.family == "kandinsky_imagesr_2")
                .count(),
            3
        );
        assert_eq!(
            crate::catalog::bundles(&catalog)
                .filter(|model| model.family == "kandinsky_imagesr_2_flash")
                .count(),
            1
        );
        let vosr = crate::catalog::photo_model(&catalog, crate::catalog::VOSR_MODEL_ID).unwrap();
        assert_eq!(vosr.scales, [2, 4]);
        assert!(vosr.parameters.is_empty());
        assert_eq!(vosr.license_name, "Apache-2.0");
        assert_eq!(vosr.licenses.len(), 3);
        assert!(vosr
            .licenses
            .iter()
            .all(|licence| licence.license_name == "Apache-2.0"));
        assert!(!crate::catalog::photo_model_runs_at_1x(&vosr.model_id));
    }
}

#[test]
fn an_example_source_opens_the_page_pinned_for_its_id() {
    assert_eq!(
        example_source_page("clothes-line").unwrap(),
        "https://commons.wikimedia.org/wiki/File:Clothes_line_in_use,_Nowa_Huta.jpg"
    );
    assert!(example_source_page("cartoon-elephant")
        .unwrap()
        .starts_with("https://commons.wikimedia.org/wiki/File:"));
    assert!(example_source_page("https://example.com").is_err());
    assert!(example_source_page("").is_err());
}

#[test]
fn every_pinned_example_source_has_an_https_page() {
    let sources: serde_json::Value = serde_json::from_str(include_str!(
        "../../../../scripts/model_examples/sources.json"
    ))
    .unwrap();
    for source in sources["sources"].as_array().unwrap() {
        let id = source["id"].as_str().unwrap();
        assert!(example_source_page(id).is_ok(), "{id}");
    }
}

#[test]
fn pq_preservation_refuses_photo_finish_in_video_jobs_and_patches() {
    let directory = tempfile::tempdir().unwrap();
    let state = AppState::from_paths(AppPaths::under(directory.path())).unwrap();
    *lock(&state.engine).unwrap() = Some(crate::types::EngineInfo {
        protocol_version: 1,
        minimum_protocol_version: 1,
        engine_id: "test".into(),
        engine_version: "1".into(),
        features: vec![
            "image_dehalo".into(),
            "image_sharpen".into(),
            "film_grain".into(),
        ],
        model_formats: vec![],
        video_engines: vec![],
    });
    let mut options = input("video");
    options.model_id = "hat_s_x4".into();
    let mut hdr = video_media();
    hdr.hdr_format = "PQ".into();
    let mut refusals = Vec::new();
    for step in ["dehalo", "sharpen", "grain"] {
        options.step_stages = vec![crate::types::StepStageSelection {
            step: step.into(),
            ..Default::default()
        }];
        for scale in [1, 2] {
            options.output_scale = scale;
            options.video_hdr_mode = "preserve".into();
            let selection =
                resolve_model_selection_with(&state, &options, Some(&mut Vec::new())).unwrap();
            let build = |media: &crate::types::MediaItem, options: &StartBatchInput| {
                build_job_message(
                    "hdr-finish",
                    media,
                    Path::new("/output/clip.mp4"),
                    Path::new("/app-owned/work"),
                    options,
                    &selection,
                )
            };
            let job_refused = build(&hdr, &options)
                .is_err_and(|error| error.to_string().contains("HDR preservation"));
            let patch_refused = patch_plan(&state, options.clone(), &hdr)
                .is_err_and(|error| error.to_string().contains("HDR preservation"));
            if !job_refused || !patch_refused {
                refusals.push(format!(
                    "{step} at {scale}x: job refused={job_refused}, patch refused={patch_refused}"
                ));
            }
            assert!(build(&video_media(), &options).is_ok());
            assert!(patch_plan(&state, options.clone(), &video_media()).is_ok());
            options.video_hdr_mode = "tone_map".into();
            assert!(build(&hdr, &options).is_ok());
            assert!(patch_plan(&state, options.clone(), &hdr).is_ok());
        }
    }
    assert!(refusals.is_empty(), "{refusals:?}");
}

#[test]
fn faces_is_refused_on_a_clip_whose_hdr_is_preserved_like_the_other_finish_steps() {
    let mut options = input("video");
    options.step_stages = vec![crate::types::StepStageSelection {
        step: "faces".into(),
        model_id: Some("localsr_faces_x1".into()),
        ..Default::default()
    }];
    let mut hdr = video_media();
    hdr.hdr_format = "PQ".into();
    options.video_hdr_mode = "preserve".into();
    let refused = refuse_finish_steps_on_preserved_hdr(&options, &hdr).unwrap_err();
    assert!(refused.to_string().contains("Faces"), "{refused}");
    // A clip without HDR, or HDR converted to SDR, is not refused.
    assert!(refuse_finish_steps_on_preserved_hdr(&options, &video_media()).is_ok());
    options.video_hdr_mode = "tone_map".into();
    assert!(refuse_finish_steps_on_preserved_hdr(&options, &hdr).is_ok());
}

#[test]
fn sequence_proxy_cache_tracks_rate_and_ignores_pre_fix_copies() {
    exercise_sequence_proxy_rate_changes(true);
}

#[test]
fn sequence_proxy_cache_invalidates_on_rate_change() {
    exercise_sequence_proxy_rate_changes(false);
}

fn exercise_sequence_proxy_rate_changes(seed_legacy: bool) {
    use sha2::{Digest, Sha256};

    let directory = tempfile::tempdir().unwrap();
    let (state, _) = trial_state(directory.path(), 0, |_| false);
    let sequence = directory.path().join("sequence");
    fs::create_dir(&sequence).unwrap();
    let first = sequence.join("shot.0001.png");
    fs::write(&first, b"first frame").unwrap();
    let encoded = insert_image_sequence(&state, &first).unwrap();
    let id = lock(&state.database)
        .unwrap()
        .get_media_by_path(&encoded)
        .unwrap()
        .unwrap()
        .id;
    let finish_probe = |fps: f64| {
        lock(&state.database)
            .unwrap()
            .update_media_probe(
                &encoded,
                "video",
                64,
                64,
                3,
                fps,
                3.0 / fps,
                "",
                "",
                "",
                false,
                "",
            )
            .unwrap();
    };
    finish_probe(24.0);
    *lock(&state.engine).unwrap() = Some(crate::types::EngineInfo {
        protocol_version: 1,
        minimum_protocol_version: 1,
        engine_id: "test".into(),
        engine_version: "0.8.0".into(),
        features: vec!["sequence_proxy".into()],
        model_formats: vec!["pth".into()],
        video_engines: vec![],
    });
    let (tx, rx) = std::sync::mpsc::channel::<String>();
    *lock(&state.worker.sender).unwrap() = Some(tx);
    let original_hash: String = Sha256::digest(format!("sequence-proxy-v1:{id}:{encoded}"))
        .iter()
        .map(|byte| format!("{byte:02x}"))
        .collect();
    let original_path = state
        .paths
        .sequence_proxies_root
        .join(format!("{original_hash}.mp4"));
    if seed_legacy {
        fs::create_dir_all(&state.paths.sequence_proxies_root).unwrap();
        fs::write(&original_path, b"old cached copy").unwrap();
    }

    // The sidecar-timed sequence must ignore a pre-fix proxy even after restart.
    assert_eq!(
        crate::sequence_proxy::make_sequence_proxy_checked(&state, &id)
            .unwrap()
            .state,
        "making"
    );
    let request = || -> serde_json::Value {
        serde_json::from_str(&rx.try_recv().expect("fresh worker request")).unwrap()
    };
    let first_request = request();
    assert_eq!(first_request["type"], "sequence_proxy_request");
    assert!(first_request["data"]["sequence_fps"].is_null());
    let first_path = first_request["data"]["output_path"].as_str().unwrap();
    if seed_legacy {
        assert_ne!(Path::new(first_path), original_path);
    }
    let ready = |req: &serde_json::Value, webm: bool| {
        let data = &req["data"];
        let requested_path = PathBuf::from(data["output_path"].as_str().unwrap());
        let output_path = if webm {
            requested_path.with_extension("webm")
        } else {
            requested_path
        };
        fs::write(&output_path, b"cached copy").unwrap();
        crate::sequence_proxy::apply_message(
            &state,
            &crate::types::WorkerEnvelope {
                message_type: "sequence_proxy_ready".into(),
                data: json!({
                    "request_id": data["request_id"],
                    "media_path": encoded,
                    "output_path": output_path,
                }),
            },
        )
        .unwrap();
    };
    let status = || lock(&state.sequence_proxies).unwrap().status_for(&id);
    ready(&first_request, seed_legacy);
    assert_eq!(status().unwrap().state, "ready");

    set_image_sequence_fps_checked(&state, &id, Some(24.0)).unwrap();
    finish_probe(24.0);
    assert!(status().is_none_or(|proxy| proxy.state == "none"));
    assert_eq!(
        crate::sequence_proxy::make_sequence_proxy_checked(&state, &id)
            .unwrap()
            .state,
        "making"
    );
    let explicit_request = request();
    assert_eq!(explicit_request["data"]["sequence_fps"], 24.0);
    assert_ne!(explicit_request["data"]["output_path"], first_path);
    ready(&explicit_request, false);
    let original_url = status().unwrap().url.unwrap();

    set_image_sequence_fps_checked(&state, &id, Some(10.0)).unwrap();
    finish_probe(10.0);
    assert!(status().is_none_or(|proxy| proxy.state == "none" && proxy.url.is_none()));
    // A late completion from the invalidated request cannot expose the old URL.
    ready(&explicit_request, false);
    assert!(status().is_none_or(|proxy| proxy.state == "none" && proxy.url.is_none()));
    assert_eq!(
        crate::sequence_proxy::make_sequence_proxy_checked(&state, &id)
            .unwrap()
            .state,
        "making"
    );
    let next_request = request();
    assert_eq!(next_request["data"]["sequence_fps"], 10.0);
    assert_ne!(
        next_request["data"]["output_path"],
        explicit_request["data"]["output_path"]
    );
    ready(&next_request, true);
    let next_status = status().unwrap();
    assert_eq!(next_status.state, "ready");
    assert_ne!(next_status.url.as_ref().unwrap(), &original_url);
    ready(&explicit_request, false);
    assert_eq!(status().unwrap().url, next_status.url);
    for message_type in ["sequence_proxy_progress", "sequence_proxy_failed"] {
        crate::sequence_proxy::apply_message(
            &state,
            &crate::types::WorkerEnvelope {
                message_type: message_type.into(),
                data: json!({
                    "request_id": explicit_request["data"]["request_id"],
                    "media_path": encoded,
                    "progress": 0.5,
                    "error_message": "old request",
                }),
            },
        )
        .unwrap();
        let current = status().unwrap();
        assert_eq!(current.state, "ready");
        assert_eq!(current.url, next_status.url);
    }

    // A rate change while a copy is still building cancels it and ignores its late messages.
    set_image_sequence_fps_checked(&state, &id, Some(12.0)).unwrap();
    finish_probe(12.0);
    crate::sequence_proxy::make_sequence_proxy_checked(&state, &id).unwrap();
    let active_request = request();
    set_image_sequence_fps_checked(&state, &id, None).unwrap();
    let cancel = request();
    assert_eq!(cancel["type"], "cancel_request");
    assert_eq!(
        cancel["data"]["job_id"],
        format!("sequence_proxy:{}", active_request["data"]["request_id"])
    );
    finish_probe(24.0);
    ready(&active_request, true);
    assert!(status().is_none_or(|proxy| proxy.state == "none"));
    // The corrected sidecar-timed copy can be recovered by its own cache key.
    assert_eq!(
        crate::sequence_proxy::make_sequence_proxy_checked(&state, &id)
            .unwrap()
            .state,
        "ready"
    );
    assert!(rx.try_recv().is_err());
}

#[test]
fn removing_an_image_sequence_cancels_its_playback_copy_build() {
    let directory = tempfile::tempdir().unwrap();
    let (state, _) = trial_state(directory.path(), 0, |_| false);
    let sequence = directory.path().join("sequence");
    fs::create_dir(&sequence).unwrap();
    let first = sequence.join("shot.0001.png");
    fs::write(&first, b"first frame").unwrap();
    let encoded = insert_image_sequence(&state, &first).unwrap();
    let id = lock(&state.database)
        .unwrap()
        .get_media_by_path(&encoded)
        .unwrap()
        .unwrap()
        .id;
    lock(&state.database)
        .unwrap()
        .update_media_probe(
            &encoded, "video", 64, 64, 3, 24.0, 0.125, "", "", "", false, "",
        )
        .unwrap();
    *lock(&state.engine).unwrap() = Some(crate::types::EngineInfo {
        protocol_version: 1,
        minimum_protocol_version: 1,
        engine_id: "test".into(),
        engine_version: "0.8.0".into(),
        features: vec!["sequence_proxy".into()],
        model_formats: vec!["pth".into()],
        video_engines: vec![],
    });
    let (tx, rx) = std::sync::mpsc::channel::<String>();
    *lock(&state.worker.sender).unwrap() = Some(tx);
    assert_eq!(
        crate::sequence_proxy::make_sequence_proxy_checked(&state, &id)
            .unwrap()
            .state,
        "making"
    );
    let request: serde_json::Value = serde_json::from_str(&rx.try_recv().unwrap()).unwrap();
    assert_eq!(request["type"], "sequence_proxy_request");

    // The encode of a removed item would otherwise run to its end for nothing.
    remove_media_checked(&state, &id).unwrap();
    let sent: Vec<serde_json::Value> = rx
        .try_iter()
        .map(|message| serde_json::from_str(&message).unwrap())
        .collect();
    let job_id = format!("sequence_proxy:{}", request["data"]["request_id"]);
    let cancelled = |message: &serde_json::Value| {
        message["type"] == "cancel_request" && message["data"]["job_id"] == job_id.as_str()
    };
    assert!(
        sent.iter().any(cancelled),
        "no cancel for {job_id} in {sent:?}"
    );
    let status = lock(&state.sequence_proxies).unwrap().status_for(&id);
    assert!(status.is_none_or(|proxy| proxy.state == "none"));
}

#[test]
fn image_sequence_is_one_video_row_with_a_rate_override_in_the_worker_job() {
    let directory = tempfile::tempdir().unwrap();
    let (state, _) = trial_state(directory.path(), 0, |_| false);
    let sequence = directory.path().join("sequence");
    fs::create_dir(&sequence).unwrap();
    let first = sequence.join("shot.0001.png");
    fs::write(&first, b"first frame").unwrap();
    let encoded = insert_image_sequence(&state, &first).unwrap();
    let media = lock(&state.database)
        .unwrap()
        .get_media_by_path(&encoded)
        .unwrap()
        .unwrap();
    assert!(media.image_sequence);
    assert_eq!(
        (media.kind.as_str(), media.sequence_fps, media.has_audio),
        ("video", None, false)
    );
    assert!(state
        .grants
        .check_media_input(&sequence.join("shot.0002.png"))
        .is_err());
    assert_eq!(
        worker::media_probe_request(&state, &encoded)["data"]["image_sequence"],
        true
    );
    lock(&state.database)
        .unwrap()
        .update_media_probe(
            &encoded,
            "video",
            64,
            64,
            2,
            24.0,
            2.0 / 24.0,
            "",
            "",
            "",
            false,
            "progressive",
        )
        .unwrap();
    assert!(set_image_sequence_fps_checked(&state, &media.id, Some(0.0)).is_err());
    assert_eq!(
        set_image_sequence_fps_checked(&state, &media.id, Some(30.0)).unwrap(),
        encoded
    );
    let media = lock(&state.database)
        .unwrap()
        .get_media(&media.id)
        .unwrap()
        .unwrap();
    assert_eq!(
        worker::media_probe_request(&state, &encoded)["data"]["sequence_fps"],
        30.0
    );

    let mut options = input("video");
    options.video_container = "sequence".into();
    options.video_codec = "png16".into();
    options.video_bit_depth = 10;
    assert!(validate_start_input(&options, false).is_ok());
    let selection = ModelSelection::Image {
        approved_checkpoint_sha256: None,
        model_id: "model".into(),
        path: "/models/upscaler.safetensors".into(),
        preprocess: Vec::new(),
        step_models: Vec::new(),
        native_scale: 4,
        skip_upscale: false,
        interpolation: None,
        audio_denoise: None,
    };
    let output = unique_output_path(
        directory.path(),
        &media.path,
        &options,
        &mut ReservedOutputs::default(),
    );
    assert_eq!(
        output.extension().and_then(|ext| ext.to_str()),
        Some("frames")
    );
    let request = build_job_message(
        "delivery",
        &media,
        &output,
        directory.path(),
        &options,
        &selection,
    )
    .unwrap();
    assert_eq!(request["data"]["sequence_fps"], 30.0);
    assert!(request["data"]["fps"].is_null());
    assert_eq!(request["data"]["container"], "sequence");
    assert_eq!(request["data"]["video_codec"], "png16");
    assert_eq!(request["data"]["video_bit_depth"], 10);
}

#[test]
fn a_completed_sequence_folder_can_be_reimported_as_video() {
    let directory = tempfile::tempdir().unwrap();
    let (state, _) = trial_state(directory.path(), 0, |_| false);
    let folder = directory.path().join("restored.frames");
    fs::create_dir(&folder).unwrap();
    let folder = fs::canonicalize(folder).unwrap();
    let path = folder.to_str().unwrap();
    assert!(authorized_result(&state, path).is_err());
    lock(&state.runtime).unwrap().last_output_path = path.into();
    assert_eq!(
        probe_path_checked(&state, path).unwrap(),
        (path.to_owned(), false, true)
    );

    let (id, probe) = add_result_as_input(&state, path).unwrap();
    assert_eq!(probe.as_deref(), Some(path));
    let media = lock(&state.database)
        .unwrap()
        .get_media(&id)
        .unwrap()
        .unwrap();
    assert_eq!(media.kind, "video");
    assert!(media.image_sequence);
    assert_eq!(
        worker::media_probe_request(&state, path)["data"]["image_sequence"],
        true
    );
}

/// A profile with one photo in the media list (`m`) and one other item, and a launch
/// that asked for `results` for the photo.
fn launch_with_folder(root: &Path) -> (AppState, PathBuf, String) {
    let state = AppState::from_paths(crate::paths::AppPaths::under(&root.join("app"))).unwrap();
    let photo = root.join("photo.tif");
    fs::write(&photo, b"x").unwrap();
    let canonical = fs::canonicalize(&photo)
        .unwrap()
        .to_string_lossy()
        .into_owned();
    {
        let database = lock(&state.database).unwrap();
        database
            .insert_media("m", &canonical, "photo.tif", "image")
            .unwrap();
        database
            .insert_media("other", "/in/other.tif", "other.tif", "image")
            .unwrap();
    }
    let results = root.join("results");
    state.run_outputs.register_for_test(
        "launch-1",
        &crate::run_report::Source::new(&photo.to_string_lossy()),
        &results,
    );
    (state, results, canonical)
}

#[test]
fn files_a_launch_gave_a_folder_are_saved_there_once_by_its_own_start_and_lost_plans_refuse() {
    let directory = tempfile::tempdir().unwrap();
    let root = std::fs::canonicalize(directory.path()).unwrap();
    let (state, results, _) = launch_with_folder(&root);
    let mut input = input("upscale");
    input.media_ids = vec!["m".into()];
    input.launch_ids = vec!["launch-1".into()];

    // The folder is made only now, when the launch's own start begins.
    assert!(!results.exists());
    let first = launch_output_directories(&state, &input.media_ids, &input.launch_ids).unwrap();
    assert_eq!(first.len(), 1);
    assert_eq!(first["m"].path, fs::canonicalize(&results).unwrap());
    // No grant for the session: nothing else may write there.
    assert!(state.grants.check_output_folder(&results).is_err());
    // Used once: reusing an already-consumed launch_id refuses instead of falling back to the
    // user's saved output folder.
    assert!(launch_output_directories(&state, &input.media_ids, &input.launch_ids).is_err());
}

#[test]
fn a_start_by_hand_never_uses_the_folder_a_launch_asked_for_and_drops_it() {
    let directory = tempfile::tempdir().unwrap();
    let root = std::fs::canonicalize(directory.path()).unwrap();
    let (state, results, _) = launch_with_folder(&root);
    let mut input = input("upscale");
    input.media_ids = vec!["m".into()];
    assert!(
        launch_output_directories(&state, &input.media_ids, &input.launch_ids)
            .unwrap()
            .is_empty()
    );
    assert!(!results.exists());
    // Once a manual start dropped the plan, a stale launch start refuses instead of falling back.
    input.launch_ids = vec!["launch-1".into()];
    assert!(launch_output_directories(&state, &input.media_ids, &input.launch_ids).is_err());
}

#[test]
fn removing_the_media_drops_the_folder_a_launch_asked_for() {
    let directory = tempfile::tempdir().unwrap();
    let root = std::fs::canonicalize(directory.path()).unwrap();
    let (state, _, canonical) = launch_with_folder(&root);
    state.run_outputs.forget(&canonical);
    let mut input = input("upscale");
    input.media_ids = vec!["m".into()];
    input.launch_ids = vec!["launch-1".into()];
    assert!(launch_output_directories(&state, &input.media_ids, &input.launch_ids).is_err());

    let second = tempfile::tempdir().unwrap();
    let (state, _, canonical) = launch_with_folder(&std::fs::canonicalize(second.path()).unwrap());
    clear_media_checked(&state).unwrap();
    assert!(state
        .run_outputs
        .take(&["launch-1".into()], &[canonical])
        .is_empty());
}

#[cfg(unix)]
#[test]
fn a_link_put_in_place_of_a_launch_folder_before_the_start_is_refused() {
    let directory = tempfile::tempdir().unwrap();
    let root = std::fs::canonicalize(directory.path()).unwrap();
    let (state, results, _) = launch_with_folder(&root);
    let elsewhere = root.join("elsewhere");
    fs::create_dir(&elsewhere).unwrap();
    std::os::unix::fs::symlink(&elsewhere, &results).unwrap();
    let mut input = input("upscale");
    input.media_ids = vec!["m".into()];
    input.launch_ids = vec!["launch-1".into()];
    assert!(launch_output_directories(&state, &input.media_ids, &input.launch_ids).is_err());
}

#[test]
fn adding_media_returns_the_ids_of_new_and_listed_items_whatever_the_spelling() {
    let directory = tempfile::tempdir().unwrap();
    let state = AppState::from_paths(AppPaths::under(&directory.path().join("app"))).unwrap();
    // The temporary folder is reached through a link on macOS (/var -> /private/var): the
    // list keeps the canonical path, which differs from the one asked for.
    let first = directory.path().join("a.png");
    let second = directory.path().join("b.png");
    fs::write(&first, b"x").unwrap();
    fs::write(&second, b"x").unwrap();
    state.grants.grant_media_files(&[&first, &second]);
    let (_, ids) = add_media_with_ids(
        &state,
        vec![first.to_string_lossy().into_owned()],
        false,
        false,
    )
    .unwrap();
    assert_eq!(ids.len(), 1);
    let (to_probe, again) = add_media_with_ids(
        &state,
        vec![
            second.to_string_lossy().into_owned(),
            first.to_string_lossy().into_owned(),
        ],
        false,
        false,
    )
    .unwrap();
    assert_eq!(to_probe.len(), 1);
    assert_eq!(again.len(), 2);
    assert_eq!(again[1], ids[0]);
    assert_ne!(again[0], ids[0]);
}

#[test]
fn adding_already_listed_media_during_an_inflight_job_returns_its_id_without_error() {
    let directory = tempfile::tempdir().unwrap();
    let state = AppState::from_paths(AppPaths::under(&directory.path().join("app"))).unwrap();
    let listed = directory.path().join("a.png");
    let newcomer = directory.path().join("b.png");
    fs::write(&listed, b"x").unwrap();
    fs::write(&newcomer, b"x").unwrap();
    state.grants.grant_media_files(&[&listed, &newcomer]);
    let (_, ids) = add_media_with_ids(
        &state,
        vec![listed.to_string_lossy().into_owned()],
        false,
        false,
    )
    .unwrap();
    lock(&state.database)
        .unwrap()
        .insert_job("job-1", &ids[0], "{}")
        .unwrap();

    let (to_probe, same_ids) = add_media_with_ids(
        &state,
        vec![listed.to_string_lossy().into_owned()],
        false,
        false,
    )
    .unwrap();
    assert!(to_probe.is_empty());
    assert_eq!(same_ids, ids);

    let parent_dir =
        crate::verified_dir::VerifiedDirHandle::open_existing(directory.path()).unwrap();
    let (file, file_id, _) = parent_dir.open_regular_file_ro("a.png", false).unwrap();
    let canonical = parent_dir
        .canonical_path_of_open_file("a.png", &file)
        .unwrap();
    let (req_probe, req_ids) =
        insert_verified_request_media(&state, vec![(canonical, file_id)]).unwrap();
    assert!(req_probe.is_empty());
    assert_eq!(req_ids, ids);

    let replace_err = add_media_with_ids(
        &state,
        vec![listed.to_string_lossy().into_owned()],
        true,
        false,
    )
    .unwrap_err();
    assert!(replace_err
        .to_string()
        .contains("wait for the current queue to finish or cancel it before changing media"));

    let (to_probe, new_ids) = add_media_with_ids(
        &state,
        vec![
            listed.to_string_lossy().into_owned(),
            newcomer.to_string_lossy().into_owned(),
        ],
        false,
        false,
    )
    .unwrap();
    assert_eq!(to_probe.len(), 1);
    assert_eq!(new_ids.len(), 2);
    assert_eq!(new_ids[0], ids[0]);
}

#[test]
fn queue_contract_adds_files_and_folder_during_a_run_without_changing_its_destination() {
    let (directory, state) = estimate_state();
    let mut input = estimate_input(4);
    input.media_ids = vec!["a".into()];
    start_jobs_checked(&state, input).unwrap();
    let running = {
        let db = lock(&state.database).unwrap();
        let job = db.next_queued_job().unwrap().unwrap();
        db.set_job_status(&job.id, "running").unwrap();
        lock(&state.runtime)
            .unwrap()
            .begin_active_job(job.id.clone());
        job
    };
    let before = serde_json::to_value(&*lock(&state.settings).unwrap()).unwrap();
    let single = directory.path().join("single.png");
    fs::write(&single, b"source").unwrap();
    state.grants.grant_media_file(&single);
    let folder = directory.path().join("folder");
    fs::create_dir(&folder).unwrap();
    fs::write(folder.join("extra.png"), b"source").unwrap();
    state.grants.grant_media_folder(&folder);
    let scan = scan_media_folder_details(&state, folder.to_str().unwrap()).unwrap();
    assert!(scan.output_directory.is_none());
    assert_eq!(scan.paths.len(), 1);
    let (_, folder_ids) = add_media_with_ids(&state, scan.paths, false, false).unwrap();
    let (_, single_ids) = add_media_with_ids(
        &state,
        vec![single.to_string_lossy().into_owned()],
        false,
        false,
    )
    .unwrap();
    assert_eq!(folder_ids.len(), 1);
    assert_eq!(single_ids.len(), 1);
    assert_eq!(
        serde_json::to_value(&*lock(&state.settings).unwrap()).unwrap(),
        before
    );
    let db = lock(&state.database).unwrap();
    assert_eq!(db.list_jobs().unwrap()[0].status, "running");
    assert_eq!(
        db.job_request(&running.id).unwrap().unwrap(),
        serde_json::from_str::<Value>(&running.request_json).unwrap()
    );
}

#[test]
fn queue_contract_reorders_waiting_jobs_and_persists_the_order_after_appending() {
    let (_directory, state) = estimate_state();
    let mut first = estimate_input(4);
    first.media_ids = vec!["a".into()];
    start_jobs_checked(&state, first).unwrap();
    let running = {
        let db = lock(&state.database).unwrap();
        let job = db.next_queued_job().unwrap().unwrap();
        db.set_job_status(&job.id, "running").unwrap();
        db.insert_job("finished", "a", "{}").unwrap();
        db.finish_job("finished", "completed", "", "").unwrap();
        job
    };
    lock(&state.runtime)
        .unwrap()
        .begin_active_job(running.id.clone());
    let mut batch = estimate_input(2);
    batch.media_ids = vec!["b".into(), "c".into()];
    batch.batch_mode = true;
    batch.append = true;
    start_jobs_checked(&state, batch).unwrap();
    let jobs = lock(&state.database).unwrap().queued_job_window(2).unwrap();
    let [b, c] = jobs.as_slice() else {
        panic!("two appended jobs expected")
    };
    let wanted = vec![c.id.clone(), b.id.clone()];
    for fixed in [&running.id, &"finished".to_owned()] {
        assert!(reorder_queue_checked(&state, &[c.id.clone(), fixed.clone()]).is_err());
        assert!(remove_queued_checked(&state, fixed).is_err());
    }
    assert_eq!(reorder_queue_checked(&state, &wanted).unwrap(), wanted);
    {
        let db = lock(&state.database).unwrap();
        let jobs = db.list_jobs().unwrap();
        let seen: Vec<_> = jobs
            .iter()
            .rev()
            .filter(|job| job.status == "queued")
            .map(|job| &job.id)
            .collect();
        assert_eq!(seen, wanted.iter().collect::<Vec<_>>());
        assert_eq!(
            db.job_request(&running.id).unwrap().unwrap(),
            serde_json::from_str::<Value>(&running.request_json).unwrap()
        );
    }
    let path = state.paths.database.clone();
    drop(state);
    let db = crate::database::Database::open(&path).unwrap();
    let ids: Vec<_> = db
        .queued_job_window(2)
        .unwrap()
        .into_iter()
        .map(|job| job.id)
        .collect();
    assert_eq!(ids, wanted);
}

#[test]
fn queue_contract_retries_a_failed_job_with_local_options_and_current_source() {
    let (directory, state) = estimate_state();
    fs::create_dir_all(&state.paths.default_output).unwrap();
    let output = state.paths.default_output.join("a.png");
    let photo = directory.path().join("a.png");
    let request = json!({"type": "job_request", "data": {
        "job_id": "failure", "image_path": photo, "output_path": output,
        "device": "mps", "output_scale": 4, "output_format": "png",
        "safe_memory": false, "tile_size": AUTO_LARGE_TILE_SIZE, "neural_engine": true,
    }});
    {
        let db = lock(&state.database).unwrap();
        db.insert_job("failure", "a", &request.to_string()).unwrap();
        db.finish_job("failure", "failed", "", "out of memory")
            .unwrap();
        db.insert_job("other", "b", "{}").unwrap();
        db.finish_job("other", "failed", "", "out of memory")
            .unwrap();
    }
    let before = serde_json::to_value(&*lock(&state.settings).unwrap()).unwrap();
    let first_identity = crate::verified_dir::regular_file_identity(&photo).unwrap();
    fs::rename(&photo, directory.path().join("old.png")).unwrap();
    fs::write(&photo, b"current source").unwrap();
    for (options, safe, scale) in [
        (
            RetryJobOptions {
                safe_memory: Some(true),
                scale: None,
            },
            true,
            4,
        ),
        (
            RetryJobOptions {
                safe_memory: None,
                scale: Some(2),
            },
            false,
            2,
        ),
        (RetryJobOptions::default(), false, 4),
    ] {
        retry_job_checked(&state, "failure", Some(options)).unwrap();
        let db = lock(&state.database).unwrap();
        let queued = db.queued_job_window(2).unwrap();
        assert_eq!(queued.len(), 1);
        let retried = &queued[0];
        assert_eq!(db.job_media_id(&retried.id).unwrap().as_deref(), Some("a"));
        assert_ne!(retried.id, "failure");
        let sent: Value = serde_json::from_str(&retried.request_json).unwrap();
        assert_eq!(sent["data"]["job_id"], retried.id);
        assert_eq!(sent["data"]["safe_memory"], safe);
        assert_eq!(sent["data"]["output_scale"], scale);
        assert_eq!(sent["data"]["device"], "mps");
        assert_eq!(sent["data"]["neural_engine"], true);
        assert_ne!(
            sent["data"]["expected_source_file_identity"],
            serde_json::to_value(first_identity).unwrap()
        );
        assert!(queued_source_changed(&retried.request_json).is_none());
        assert_eq!(db.job_request("failure").unwrap().unwrap(), request);
        db.finish_job(&retried.id, "failed", "", "test ended")
            .unwrap();
    }
    assert_eq!(
        serde_json::to_value(&*lock(&state.settings).unwrap()).unwrap(),
        before
    );
}

#[test]
fn retrying_a_failed_edit_requeues_its_failed_chained_upscale() {
    use edit_batches::{edit_input, edit_state, set_chained_upscale_model};

    let directory = tempfile::tempdir().unwrap();
    let state = edit_state(directory.path());
    set_chained_upscale_model(&state);
    let mut input = edit_input(&["a"]);
    input.then_upscale = true;
    input.then_scale = Some(2);
    start_edit_checked(&state, input).unwrap();

    let (edit_id, child_id, orig_child_request) = {
        let db = lock(&state.database).unwrap();
        let jobs = db.queued_job_window(4).unwrap();
        assert_eq!(jobs.len(), 2);
        assert_eq!(jobs[1].chained_from.as_deref(), Some(jobs[0].id.as_str()));
        let child_req: Value = serde_json::from_str(&jobs[1].request_json).unwrap();
        (jobs[0].id.clone(), jobs[1].id.clone(), child_req)
    };

    // Failing the edit fails its waiting chained upscale with EDIT_FAILED.
    lock(&state.database)
        .unwrap()
        .finish_job(
            &edit_id,
            "failed",
            "",
            "This photo changed after it was queued.",
        )
        .unwrap();
    {
        let db = lock(&state.database).unwrap();
        let child = db
            .jobs_by_id(std::slice::from_ref(&child_id))
            .unwrap()
            .remove(&child_id)
            .unwrap();
        assert_eq!(child.status, "failed");
        assert_eq!(child.error, crate::database::EDIT_FAILED);
    }

    // Retry on the edit must re-queue both the edit and its chained upscale.
    retry_job_checked(&state, &edit_id, Some(RetryJobOptions::default())).unwrap();
    let waiting = lock(&state.database).unwrap().queued_job_window(8).unwrap();
    assert_eq!(
        waiting.len(),
        2,
        "expected retried edit plus chained upscale, got: {:?}",
        waiting
            .iter()
            .map(|job| (&job.id, &job.chained_from))
            .collect::<Vec<_>>()
    );
    let retried_edit = &waiting[0];
    let retried_child = &waiting[1];
    assert_eq!(retried_edit.chained_from, None);
    assert_eq!(
        retried_child.chained_from.as_deref(),
        Some(retried_edit.id.as_str())
    );
    let edit_req: Value = serde_json::from_str(&retried_edit.request_json).unwrap();
    let child_req: Value = serde_json::from_str(&retried_child.request_json).unwrap();
    assert_eq!(child_req["data"]["job_id"], retried_child.id);
    assert_eq!(
        child_req["data"]["image_path"],
        edit_req["data"]["output_path"]
    );
    assert_eq!(
        child_req["data"]["output_scale"],
        orig_child_request["data"]["output_scale"]
    );
    assert_eq!(
        child_req["data"]["model_path"],
        orig_child_request["data"]["model_path"]
    );
    assert_ne!(
        child_req["data"]["output_path"],
        edit_req["data"]["output_path"]
    );

    // Completing the retried edit lets the retried chained upscale pass verification.
    let edit_output = edit_req["data"]["output_path"].as_str().unwrap();
    fs::write(edit_output, b"edited png").unwrap();
    lock(&state.database)
        .unwrap()
        .finish_job(&retried_edit.id, "completed", edit_output, "")
        .unwrap();
    assert!(check_pending_job(&state, retried_child).is_ok());
}

#[test]
fn retrying_a_failed_edit_does_not_duplicate_a_waiting_child_or_revive_a_cancelled_one() {
    use edit_batches::{edit_input, edit_state, set_chained_upscale_model};

    let directory = tempfile::tempdir().unwrap();
    let state = edit_state(directory.path());
    set_chained_upscale_model(&state);
    let mut input = edit_input(&["a"]);
    input.then_upscale = true;
    input.then_scale = Some(2);
    start_edit_checked(&state, input).unwrap();
    let (edit_id, child_id) = {
        let db = lock(&state.database).unwrap();
        let jobs = db.queued_job_window(4).unwrap();
        (jobs[0].id.clone(), jobs[1].id.clone())
    };
    // User cancels the chained upscale before the edit fails: retrying the edit must not revive it.
    lock(&state.database)
        .unwrap()
        .finish_job(&child_id, "cancelled", "", "Stopped before it started.")
        .unwrap();
    lock(&state.database)
        .unwrap()
        .finish_job(&edit_id, "failed", "", "edit failed")
        .unwrap();
    retry_job_checked(&state, &edit_id, Some(RetryJobOptions::default())).unwrap();
    let waiting = lock(&state.database).unwrap().queued_job_window(8).unwrap();
    assert_eq!(waiting.len(), 1);
    assert_eq!(waiting[0].chained_from, None);

    // If a child is still waiting for the parent edit, retrying does not create a duplicate child.
    let _ = cancel_jobs_checked(&state, false);
    let mut input_b = edit_input(&["b"]);
    input_b.then_upscale = true;
    input_b.then_scale = Some(2);
    start_edit_checked(&state, input_b).unwrap();
    let (edit_b, child_b, child_b_req) = {
        let db = lock(&state.database).unwrap();
        let jobs = db.queued_job_window(4).unwrap();
        (
            jobs[0].id.clone(),
            jobs[1].id.clone(),
            jobs[1].request_json.clone(),
        )
    };
    lock(&state.database)
        .unwrap()
        .finish_job(&edit_b, "failed", "", "edit failed")
        .unwrap();
    // Simulate a child still waiting alongside the failed parent.
    lock(&state.database)
        .unwrap()
        .admit_jobs(|_| {
            Ok(vec![crate::database::NewJob {
                id: format!("{child_b}-still-waiting"),
                media_id: "b".into(),
                request_json: child_b_req,
                ui_json: String::new(),
                chained_from: Some(edit_b.clone()),
            }])
        })
        .unwrap();
    retry_job_checked(&state, &edit_b, Some(RetryJobOptions::default())).unwrap();
    let waiting_b: Vec<_> = lock(&state.database)
        .unwrap()
        .queued_job_window(8)
        .unwrap()
        .into_iter()
        .filter(|job| job.chained_from.is_some())
        .collect();
    assert_eq!(
        waiting_b.len(),
        1,
        "a still-waiting child must not be duplicated"
    );
}

#[test]
fn retrying_a_photo_upscale_at_a_new_scale_updates_the_output_name_uniquely() {
    let (directory, state) = estimate_state();
    state
        .grants
        .grant_model_file(&directory.path().join("model.pth"));
    lock(&state.engine)
        .unwrap()
        .as_mut()
        .unwrap()
        .features
        .push(crate::target_size::FEATURE.into());
    fs::create_dir_all(&state.paths.default_output).unwrap();

    // 1. Standard 4x photo upscale retried at 2x gets a 2x name, not _upscaled_4x.
    start_jobs_checked(
        &state,
        StartBatchInput {
            media_ids: vec!["a".into()],
            ..estimate_input(4)
        },
    )
    .unwrap();
    let job_4x = lock(&state.database)
        .unwrap()
        .next_queued_job()
        .unwrap()
        .unwrap();
    let first_req: Value = serde_json::from_str(&job_4x.request_json).unwrap();
    assert!(first_req["data"]["output_path"]
        .as_str()
        .unwrap()
        .ends_with("a_upscaled_4x.png"));
    lock(&state.database)
        .unwrap()
        .finish_job(&job_4x.id, "failed", "", "out of memory")
        .unwrap();
    retry_job_checked(
        &state,
        &job_4x.id,
        Some(RetryJobOptions {
            safe_memory: None,
            scale: Some(2),
        }),
    )
    .unwrap();
    let retried_2x = lock(&state.database)
        .unwrap()
        .next_queued_job()
        .unwrap()
        .unwrap();
    let sent_2x: Value = serde_json::from_str(&retried_2x.request_json).unwrap();
    assert_eq!(sent_2x["data"]["output_scale"], 2);
    let path_2x = PathBuf::from(sent_2x["data"]["output_path"].as_str().unwrap());
    assert_eq!(
        path_2x.file_name().unwrap().to_str().unwrap(),
        "a_upscaled_2x.png",
        "2x retry must not keep 4x name: {}",
        path_2x.display()
    );
    lock(&state.database)
        .unwrap()
        .finish_job(&retried_2x.id, "failed", "", "test ended")
        .unwrap();

    // 2. Never overwrite an existing 2x file on disk: pick a unique numbered name.
    fs::write(&path_2x, b"existing 2x result").unwrap();
    retry_job_checked(
        &state,
        &job_4x.id,
        Some(RetryJobOptions {
            safe_memory: None,
            scale: Some(2),
        }),
    )
    .unwrap();
    let retried_unique = lock(&state.database)
        .unwrap()
        .next_queued_job()
        .unwrap()
        .unwrap();
    let sent_unique: Value = serde_json::from_str(&retried_unique.request_json).unwrap();
    assert_eq!(
        Path::new(sent_unique["data"]["output_path"].as_str().unwrap())
            .file_name()
            .unwrap()
            .to_str()
            .unwrap(),
        "a_upscaled_2x_1.png"
    );
    lock(&state.database)
        .unwrap()
        .finish_job(&retried_unique.id, "failed", "", "test ended")
        .unwrap();

    // 3. Target-size job (long_edge 3840px) retried at 2x drops the target name too.
    start_jobs_checked(
        &state,
        StartBatchInput {
            media_ids: vec!["b".into()],
            target_size: Some(long_edge(3840)),
            ..estimate_input(4)
        },
    )
    .unwrap();
    let job_px = lock(&state.database)
        .unwrap()
        .next_queued_job()
        .unwrap()
        .unwrap();
    let req_px: Value = serde_json::from_str(&job_px.request_json).unwrap();
    assert!(req_px["data"]["output_path"]
        .as_str()
        .unwrap()
        .ends_with("b_3840px.png"));
    lock(&state.database)
        .unwrap()
        .finish_job(&job_px.id, "failed", "", "out of memory")
        .unwrap();
    retry_job_checked(
        &state,
        &job_px.id,
        Some(RetryJobOptions {
            safe_memory: None,
            scale: Some(2),
        }),
    )
    .unwrap();
    let retried_px = lock(&state.database)
        .unwrap()
        .next_queued_job()
        .unwrap()
        .unwrap();
    let sent_px: Value = serde_json::from_str(&retried_px.request_json).unwrap();
    assert_eq!(sent_px["data"]["output_scale"], 2);
    assert!(sent_px["data"].get("target_size").is_none());
    assert_eq!(
        Path::new(sent_px["data"]["output_path"].as_str().unwrap())
            .file_name()
            .unwrap()
            .to_str()
            .unwrap(),
        "b_upscaled_2x.png"
    );
    lock(&state.database)
        .unwrap()
        .finish_job(&retried_px.id, "failed", "", "test ended")
        .unwrap();

    // 4. Print target-size job (30x20cm) retried at 2x drops the print size name too.
    start_jobs_checked(
        &state,
        StartBatchInput {
            media_ids: vec!["c".into()],
            target_size: Some(print_size()),
            ..estimate_input(4)
        },
    )
    .unwrap();
    let job_print = lock(&state.database)
        .unwrap()
        .next_queued_job()
        .unwrap()
        .unwrap();
    let req_print: Value = serde_json::from_str(&job_print.request_json).unwrap();
    assert!(req_print["data"]["output_path"]
        .as_str()
        .unwrap()
        .ends_with("c_30x20cm.png"));
    lock(&state.database)
        .unwrap()
        .finish_job(&job_print.id, "failed", "", "out of memory")
        .unwrap();
    retry_job_checked(
        &state,
        &job_print.id,
        Some(RetryJobOptions {
            safe_memory: None,
            scale: Some(2),
        }),
    )
    .unwrap();
    let retried_print = lock(&state.database)
        .unwrap()
        .next_queued_job()
        .unwrap()
        .unwrap();
    let sent_print: Value = serde_json::from_str(&retried_print.request_json).unwrap();
    assert_eq!(
        Path::new(sent_print["data"]["output_path"].as_str().unwrap())
            .file_name()
            .unwrap()
            .to_str()
            .unwrap(),
        "c_upscaled_2x.png"
    );
}

#[test]
fn retry_scaled_output_path_handles_targets_models_patterns_and_long_names() {
    let dir = Path::new("/out");
    let cases = [
        (
            "photo_upscaled_4x.png",
            "/in/photo.png",
            Some(4),
            false,
            2,
            "photo_upscaled_2x.png",
        ),
        (
            "photo_upscaled_4x_1.png",
            "/in/photo.png",
            Some(4),
            false,
            2,
            "photo_upscaled_2x.png",
        ),
        (
            "photo_upscaled_4x_hat_s_x4.png",
            "/in/photo.png",
            Some(4),
            false,
            2,
            "photo_upscaled_2x_hat_s_x4.png",
        ),
        (
            "a_localsr_edit_11111111_upscaled_4x.png",
            "/out/a_localsr_edit_11111111.png",
            Some(4),
            false,
            2,
            "a_localsr_edit_11111111_upscaled_2x.png",
        ),
        (
            "photo_3840px.png",
            "/in/photo.png",
            None,
            true,
            2,
            "photo_upscaled_2x.png",
        ),
        (
            "photo_w3840px_1.png",
            "/in/photo.png",
            None,
            true,
            2,
            "photo_upscaled_2x.png",
        ),
        (
            "photo_h2160px.png",
            "/in/photo.png",
            None,
            true,
            2,
            "photo_upscaled_2x.png",
        ),
        (
            "photo_8.5x11in_hat_s_x4.png",
            "/in/photo.png",
            None,
            true,
            2,
            "photo_upscaled_2x_hat_s_x4.png",
        ),
        (
            "photo_upscaled_3840px.png",
            "/in/photo.png",
            None,
            true,
            2,
            "photo_upscaled_2x.png",
        ),
        (
            "photo_4x.png",
            "/in/photo.png",
            Some(4),
            false,
            2,
            "photo_2x.png",
        ),
        (
            "4x_photo.png",
            "/in/photo.png",
            Some(4),
            false,
            2,
            "2x_photo.png",
        ),
        (
            "photo_enhanced.png",
            "/in/photo.png",
            Some(1),
            false,
            2,
            "photo_upscaled_2x.png",
        ),
    ];
    for (orig, input_path, old_scale, had_target, new_scale, expected) in cases {
        let actual = retry_scaled_output_path(
            &dir.join(orig),
            input_path,
            old_scale,
            had_target,
            new_scale,
        );
        assert_eq!(
            actual.file_name().unwrap().to_str().unwrap(),
            expected,
            "case {orig}"
        );
    }
    // A name already near 255 bytes trims the stem rather than exceeding the limit.
    let long_stem = "a".repeat(240);
    let long_orig = dir.join(format!("{long_stem}_3840px.png"));
    let fitted = retry_scaled_output_path(&long_orig, "/in/long.png", None, true, 2);
    let fitted_name = fitted.file_name().unwrap().to_str().unwrap();
    assert!(fitted_name.len() <= MAX_FILE_NAME_BYTES);
    assert!(fitted_name.ends_with("_upscaled_2x.png"), "{fitted_name}");
}

#[test]
fn chained_upscale_disk_check_uses_the_edit_output_dimensions() {
    use edit_batches::{edit_input, edit_state, set_chained_upscale_model};

    let directory = tempfile::tempdir().unwrap();
    let state = edit_state(directory.path());
    set_chained_upscale_model(&state);
    for id in ["a", "b"] {
        let db = lock(&state.database).unwrap();
        let path = db.get_media(id).unwrap().unwrap().path;
        db.update_media_probe(
            &path, "image", 6000, 4000, 1, 0.0, 0.0, "", "", "", false, "",
        )
        .unwrap();
    }
    let probe = crate::disk_room::Volume {
        free: 0,
        total: 500_000_000_000,
        system: true,
    };
    let reserve = crate::disk_room::reserve(&probe);
    // 500 MB free above reserve: far more than a 512x320 edit + 2x upscale (~12 MB),
    // far less than a 6000x4000 4x-model memmap (~1.4 GB).
    crate::disk_room::set_test_volume(Some(crate::disk_room::Volume {
        free: reserve + 500_000_000,
        ..probe
    }));
    let mut input = edit_input(&["a"]);
    input.max_dimension = 512;
    input.then_upscale = true;
    input.then_scale = Some(2);
    let chained = start_edit_checked(&state, input);
    crate::disk_room::set_test_volume(None);
    assert!(
        chained.is_ok(),
        "unmasked edit + 2x upscale should fit using edit output dimensions: {chained:?}"
    );
}

#[test]
fn c27_a_launch_start_whose_photos_all_have_their_folder_never_touches_the_saved_output_folder() {
    let (directory, state) = estimate_state();
    let photo = directory
        .path()
        .join("a.png")
        .to_string_lossy()
        .into_owned();
    let folder = fs::canonicalize(directory.path())
        .unwrap()
        .join("plugin-out");
    state.run_outputs.register_for_test(
        "L",
        &crate::run_report::Source {
            given: photo.clone(),
            canonical: Some(photo),
            file_id: None,
        },
        &folder,
    );
    c27_save_destinations::save_to(&state, "ask", &state.paths.default_output, "");
    let mut input = estimate_input(4);
    input.media_ids = vec!["a".into()];
    input.launch_ids = vec!["L".into()];
    // A saved output folder LocalSR may not use (not granted, unreachable).
    input.output_directory = "/no/such/volume/LocalSR".into();
    start_jobs_checked(&state, input).unwrap();
    let queued = lock(&state.database)
        .unwrap()
        .next_queued_job()
        .unwrap()
        .unwrap();
    let request: Value = serde_json::from_str(&queued.request_json).unwrap();
    assert!(request["data"]["output_path"]
        .as_str()
        .unwrap()
        .starts_with(folder.to_str().unwrap()));
}

#[test]
fn a_launch_start_records_the_jobs_it_admitted_for_its_report() {
    let (directory, state) = estimate_state();
    let photo = directory
        .path()
        .join("a.png")
        .to_string_lossy()
        .into_owned();
    let folder = fs::canonicalize(directory.path())
        .unwrap()
        .join("plugin-out");
    state.run_outputs.register_for_test(
        "L",
        &crate::run_report::Source {
            given: photo.clone(),
            canonical: Some(photo.clone()),
            file_id: None,
        },
        &folder,
    );
    let mut input = estimate_input(4);
    input.media_ids = vec!["a".into()];
    input.launch_ids = vec!["L".into()];
    start_jobs_checked(&state, input).unwrap();
    let queued = lock(&state.database)
        .unwrap()
        .next_queued_job()
        .unwrap()
        .unwrap();
    assert_eq!(
        state.run_jobs.of("L"),
        std::collections::HashMap::from([(photo, queued.id)])
    );
}

#[test]
fn a_request_file_adds_only_photos_that_are_regular_files() {
    let directory = tempfile::tempdir().unwrap();
    let state = AppState::from_paths(AppPaths::under(&directory.path().join("app"))).unwrap();
    let photo = directory.path().join("a.png");
    let video = directory.path().join("clip.mp4");
    let folder = directory.path().join("looks-like.png");
    fs::write(&photo, b"x").unwrap();
    fs::write(&video, b"x").unwrap();
    fs::create_dir(&folder).unwrap();
    fs::write(folder.join("inside.png"), b"x").unwrap();
    state.grants.grant_media_files(&[&photo, &video, &folder]);
    for refused in [&video, &folder] {
        let error = add_media_with_ids(
            &state,
            vec![refused.to_string_lossy().into_owned()],
            false,
            true,
        )
        .unwrap_err();
        assert!(error.to_string().contains("only add photos"), "{error}");
    }
    let (_, ids) = add_media_with_ids(
        &state,
        vec![photo.to_string_lossy().into_owned()],
        false,
        true,
    )
    .unwrap();
    assert_eq!(ids.len(), 1);
}

#[cfg(unix)]
#[test]
fn ancestor_symlink_swap_blocks_deep_launch_folder_creation_without_touching_target() {
    let directory = tempfile::tempdir().unwrap();
    let root = fs::canonicalize(directory.path()).unwrap();
    let state = AppState::from_paths(AppPaths::under(&root.join("app"))).unwrap();
    let photo = root.join("photo.tif");
    fs::write(&photo, b"x").unwrap();
    let canonical = fs::canonicalize(&photo)
        .unwrap()
        .to_string_lossy()
        .into_owned();
    lock(&state.database)
        .unwrap()
        .insert_media("m", &canonical, "photo.tif", "image")
        .unwrap();
    let parent = root.join("session");
    let elsewhere = root.join("elsewhere");
    fs::create_dir(&parent).unwrap();
    fs::create_dir(&elsewhere).unwrap();
    let deep = parent.join("nested").join("results");
    state.run_outputs.register_for_test(
        "launch-deep",
        &crate::run_report::Source::new(&photo.to_string_lossy()),
        &deep,
    );
    // Replace the approved ancestor with a symlink before Start creates `nested/results`.
    fs::remove_dir(&parent).unwrap();
    std::os::unix::fs::symlink(&elsewhere, &parent).unwrap();
    let err =
        launch_output_directories(&state, &["m".into()], &["launch-deep".into()]).unwrap_err();
    assert!(err.to_string().contains("plain local folder"), "{err}");
    assert!(
        !elsewhere.join("nested").exists(),
        "must not create missing descendants inside the swapped target"
    );
}

#[test]
fn av1_film_grain_defaults_off_and_forwards_only_when_grain_step_is_active() {
    assert!(!UiSettings::default().video_av1_film_grain);
    let mut older: serde_json::Value = serde_json::to_value(UiSettings::default()).unwrap();
    older
        .as_object_mut()
        .unwrap()
        .remove("video_av1_film_grain");
    let parsed: UiSettings = serde_json::from_value(older).unwrap();
    assert!(!parsed.video_av1_film_grain);

    let directory = tempfile::tempdir().unwrap();
    let media = video_media();
    let selection = ModelSelection::Image {
        approved_checkpoint_sha256: None,
        model_id: "model".into(),
        path: "/models/upscaler.safetensors".into(),
        preprocess: Vec::new(),
        step_models: Vec::new(),
        native_scale: 4,
        skip_upscale: false,
        interpolation: None,
        audio_denoise: None,
    };
    let mut options = input("video");
    options.video_codec = "av1".into();
    options.video_av1_film_grain = true;
    let output = directory.path().join("out.mp4");

    // Without the grain step, av1_film_grain is omitted from the worker request.
    let without_grain = build_job_message(
        "no-grain",
        &media,
        &output,
        directory.path(),
        &options,
        &selection,
    )
    .unwrap();
    assert!(without_grain["data"].get("av1_film_grain").is_none());

    // With the grain step ticked, av1_film_grain is forwarded as true.
    options.step_stages = vec![StepStageSelection {
        step: "grain".into(),
        params: serde_json::json!({"strength": 25}).as_object().cloned(),
        mask_path: None,
        model_id: None,
    }];
    let with_grain = build_job_message(
        "with-grain",
        &media,
        &output,
        directory.path(),
        &options,
        &selection,
    )
    .unwrap();
    assert_eq!(with_grain["data"]["av1_film_grain"], true);
}

mod video_section {
    use super::*;
    use crate::types::VideoRange;

    /// The estimate state plus a ready 100-frame clip, `clip`, and a second one, `other`.
    fn section_state() -> (tempfile::TempDir, Arc<AppState>) {
        let (directory, state) = estimate_state();
        for id in ["clip", "other"] {
            let video = directory.path().join(format!("{id}.mp4"));
            fs::write(&video, "source").unwrap();
            state.grants.grant_media_file(&video);
            let database = lock(&state.database).unwrap();
            database
                .insert_media(id, video.to_str().unwrap(), &format!("{id}.mp4"), "video")
                .unwrap();
            database
                .update_media_probe(
                    video.to_str().unwrap(),
                    "video",
                    640,
                    480,
                    100,
                    25.0,
                    4.0,
                    "preview",
                    "",
                    "",
                    true,
                    "",
                )
                .unwrap();
        }
        (directory, state)
    }

    fn video_input(range: Option<(u64, u64)>) -> StartBatchInput {
        StartBatchInput {
            media_ids: vec!["clip".into()],
            model_id: "hat_s_x4".into(),
            output_scale: 4,
            video_range: range.map(|(start_frame, end_frame)| VideoRange {
                start_frame,
                end_frame,
            }),
            ..input("video")
        }
    }

    fn only_job(state: &AppState) -> (String, Value) {
        let job = lock(&state.database)
            .unwrap()
            .next_queued_job()
            .unwrap()
            .unwrap();
        (job.id, serde_json::from_str(&job.request_json).unwrap())
    }

    #[test]
    fn c27_a_section_sends_the_engine_its_frames_and_writes_into_the_cache_in_ask() {
        let (directory, state) = section_state();
        c27_save_destinations::save_to(&state, "ask", &state.paths.default_output, "");
        start_jobs_checked(&state, video_input(Some((10, 50)))).unwrap();
        let (_, request) = only_job(&state);
        let data = &request["data"];
        // The window's end is exclusive; the engine counts its last frame as part of the range.
        assert_eq!(data["start_frame"], 10);
        assert_eq!(data["end_frame"], 49);
        let output = PathBuf::from(data["output_video_path"].as_str().unwrap());
        assert_eq!(
            output.parent().unwrap(),
            fs::canonicalize(&state.paths.sections_root).unwrap()
        );
        // The job's id is in the clip's name.
        let name = output.file_name().unwrap().to_string_lossy().into_owned();
        let (job_id, _) = only_job(&state);
        assert!(
            name.ends_with(&format!("_section_{}.mp4", &job_id[..8])),
            "{name}"
        );
        assert!(!output.starts_with(directory.path().join("output")));
    }

    #[test]
    fn a_cleaned_up_clip_never_gives_its_name_to_the_next_section() {
        let (_directory, state) = section_state();
        let mut names = Vec::new();
        for _ in 0..3 {
            start_jobs_checked(&state, video_input(Some((10, 50)))).unwrap();
            let (job, request) = only_job(&state);
            let clip = PathBuf::from(request["data"]["output_video_path"].as_str().unwrap());
            fs::write(&clip, "clip").unwrap();
            lock(&state.database)
                .unwrap()
                .finish_job(&job, "completed", clip.to_str().unwrap(), "")
                .unwrap();
            // The cache cleanup removes the clip; the row keeps its path.
            fs::remove_file(&clip).unwrap();
            names.push(clip);
        }
        assert_ne!(names[0], names[1]);
        assert_ne!(names[1], names[2]);
        assert_ne!(names[0], names[2]);
    }

    #[test]
    fn a_frame_number_beyond_32_bits_is_refused_not_run_on_the_whole_video() {
        let (directory, state) = section_state();
        let long = directory.path().join("long.mp4");
        fs::write(&long, "source").unwrap();
        state.grants.grant_media_file(&long);
        {
            let database = lock(&state.database).unwrap();
            database
                .insert_media("long", long.to_str().unwrap(), "long.mp4", "video")
                .unwrap();
            database
                .update_media_probe(
                    long.to_str().unwrap(),
                    "video",
                    640,
                    480,
                    6_000_000_000,
                    25.0,
                    240_000_000.0,
                    "preview",
                    "",
                    "",
                    true,
                    "",
                )
                .unwrap();
        }
        let input = |range: (u64, u64)| StartBatchInput {
            media_ids: vec!["long".into()],
            ..video_input(Some(range))
        };
        let error = start_jobs_checked(&state, input((0, 5_000_000_000)))
            .unwrap_err()
            .to_string();
        assert!(error.contains("cannot reach past frame"), "{error}");
        assert!(lock(&state.database)
            .unwrap()
            .next_queued_job()
            .unwrap()
            .is_none());
        // The last frame 32 bits can name is still a section.
        start_jobs_checked(&state, input((4_000_000_000, 4_294_967_295))).unwrap();
        let (_, request) = only_job(&state);
        assert_eq!(request["data"]["end_frame"], 4_294_967_294_u64);
    }

    #[test]
    fn a_failed_section_can_be_retried_on_cpu_into_the_cache_folder() {
        let (directory, state) = section_state();
        state
            .grants
            .grant_model_file(&directory.path().join("model.pth"));
        lock(&state.capabilities).unwrap().devices = vec![crate::types::DeviceInfo {
            id: "cpu".into(),
            device_type: "cpu".into(),
            name: "CPU".into(),
            chip: None,
            total_memory: 16 << 30,
            free_memory: 8 << 30,
            supports_fp16: false,
            is_integrated: false,
            recommended_tile_sizes: vec![128, 256],
            neural_engine: false,
            identity: None,
            speed_modes: None,
        }];
        start_jobs_checked(&state, video_input(Some((10, 50)))).unwrap();
        let (job, request) = only_job(&state);
        let clip = PathBuf::from(request["data"]["output_video_path"].as_str().unwrap());
        lock(&state.database)
            .unwrap()
            .finish_job(&job, "failed", "", "GPU driver reset")
            .unwrap();
        retry_job_on_cpu_checked(&state, &job).unwrap();
        let (retried, request) = only_job(&state);
        assert_ne!(retried, job);
        assert_eq!(request["data"]["device"], "cpu");
        assert_eq!(request["data"]["start_frame"], 10);
        let output = PathBuf::from(request["data"]["output_video_path"].as_str().unwrap());
        assert_eq!(output.parent(), clip.parent());
        // A section whose clip was put outside the cache folder is still refused.
        lock(&state.database)
            .unwrap()
            .finish_job(&retried, "failed", "", "again")
            .unwrap();
        let elsewhere = tempfile::tempdir().unwrap();
        let mut moved = request.clone();
        moved["data"]["output_video_path"] = Value::String(
            elsewhere
                .path()
                .join("clip.mp4")
                .to_string_lossy()
                .into_owned(),
        );
        let database = lock(&state.database).unwrap();
        database
            .insert_job("outside", "clip", &moved.to_string())
            .unwrap();
        database
            .finish_job("outside", "failed", "", "failed")
            .unwrap();
        drop(database);
        assert!(retry_job_on_cpu_checked(&state, "outside").is_err());
    }

    #[test]
    fn without_a_range_the_whole_video_goes_to_the_output_folder() {
        let (directory, state) = section_state();
        start_jobs_checked(&state, video_input(None)).unwrap();
        let (_, request) = only_job(&state);
        let data = &request["data"];
        assert!(data["start_frame"].is_null() && data["end_frame"].is_null());
        let output = PathBuf::from(data["output_video_path"].as_str().unwrap());
        assert!(output.starts_with(fs::canonicalize(directory.path().join("output")).unwrap()));
        assert!(!state.paths.sections_root.exists());
    }

    #[test]
    fn a_range_is_refused_unless_it_fits_one_video() {
        let (_directory, state) = section_state();
        let refusal =
            |input: StartBatchInput| start_jobs_checked(&state, input).unwrap_err().to_string();
        assert!(refusal(video_input(Some((50, 50)))).contains("end after it starts"));
        assert!(refusal(video_input(Some((60, 20)))).contains("end after it starts"));
        let past_end = refusal(video_input(Some((10, 101))));
        assert!(past_end.contains("after the last frame") && past_end.contains("100 frames"));
        let start_past_end = refusal(video_input(Some((100, 120))));
        assert!(
            start_past_end.contains("starts after the end"),
            "{start_past_end}"
        );
        let two = refusal(StartBatchInput {
            media_ids: vec!["clip".into(), "other".into()],
            batch_mode: true,
            ..video_input(Some((0, 10)))
        });
        assert!(two.contains("one video at a time"), "{two}");
        let photo = refusal(StartBatchInput {
            media_ids: vec!["a".into()],
            ..StartBatchInput {
                video_range: Some(VideoRange {
                    start_frame: 0,
                    end_frame: 1,
                }),
                ..estimate_input(4)
            }
        });
        assert!(photo.contains("video only"), "{photo}");
        // Nothing was queued by any of them, and no clip folder was filled.
        assert!(lock(&state.database)
            .unwrap()
            .next_queued_job()
            .unwrap()
            .is_none());
        // The whole video, the first and the last frame, is a range.
        start_jobs_checked(&state, video_input(Some((0, 100)))).unwrap();
    }

    #[test]
    fn a_video_of_unknown_length_takes_no_range() {
        let (directory, state) = section_state();
        let unknown = directory.path().join("unknown.mp4");
        fs::write(&unknown, "source").unwrap();
        state.grants.grant_media_file(&unknown);
        {
            let database = lock(&state.database).unwrap();
            database
                .insert_media("unknown", unknown.to_str().unwrap(), "unknown.mp4", "video")
                .unwrap();
            database
                .update_media_probe(
                    unknown.to_str().unwrap(),
                    "video",
                    640,
                    480,
                    0,
                    0.0,
                    0.0,
                    "preview",
                    "",
                    "",
                    true,
                    "",
                )
                .unwrap();
        }
        let error = start_jobs_checked(
            &state,
            StartBatchInput {
                media_ids: vec!["unknown".into()],
                ..video_input(Some((0, 10)))
            },
        )
        .unwrap_err()
        .to_string();
        assert!(error.contains("does not know how many frames"), "{error}");
    }

    #[test]
    fn a_section_result_is_marked_and_is_not_a_result_of_the_video() {
        let (directory, state) = section_state();
        start_jobs_checked(&state, video_input(Some((10, 50)))).unwrap();
        let (section_job, request) = only_job(&state);
        let clip = PathBuf::from(request["data"]["output_video_path"].as_str().unwrap());
        fs::write(&clip, "clip").unwrap();
        lock(&state.database)
            .unwrap()
            .finish_job(&section_job, "completed", clip.to_str().unwrap(), "")
            .unwrap();
        let listed = lock(&state.database)
            .unwrap()
            .list_media_results("clip", 10, None)
            .unwrap();
        assert_eq!(listed.results.len(), 1);
        assert!(listed.results[0].section && listed.results[0].available);
        assert_eq!(listed.default_result_id, None);
        assert_eq!((listed.completed_count, listed.available_count), (0, 0));
        // The whole video's result, later or earlier, is the one the video offers.
        start_jobs_checked(&state, video_input(None)).unwrap();
        let (whole_job, _) = only_job(&state);
        let whole = directory.path().join("output").join("clip_video_4x.mp4");
        fs::write(&whole, "whole").unwrap();
        lock(&state.database)
            .unwrap()
            .finish_job(&whole_job, "completed", whole.to_str().unwrap(), "")
            .unwrap();
        start_jobs_checked(&state, video_input(Some((0, 5)))).unwrap();
        let (again, again_request) = only_job(&state);
        let second = PathBuf::from(again_request["data"]["output_video_path"].as_str().unwrap());
        fs::write(&second, "clip").unwrap();
        lock(&state.database)
            .unwrap()
            .finish_job(&again, "completed", second.to_str().unwrap(), "")
            .unwrap();
        let one = lock(&state.database)
            .unwrap()
            .list_media_results("clip", 10, None)
            .unwrap();
        let all = lock(&state.database)
            .unwrap()
            .list_all_media_results()
            .unwrap()
            .into_iter()
            .find(|group| group.media_id == "clip")
            .unwrap();
        for listed in [one, all] {
            assert_eq!(
                listed.default_result_id.as_deref(),
                Some(whole_job.as_str())
            );
            assert_eq!((listed.completed_count, listed.available_count), (1, 1));
            assert_eq!(listed.results.iter().filter(|row| row.section).count(), 2);
            assert_eq!(listed.results.len(), 3);
        }
    }
}

mod step_areas {
    use super::*;
    use crate::repair_mask::{RepairStroke, StrokeMode};

    fn paint(x: f64, y: f64) -> RepairStroke {
        RepairStroke {
            mode: StrokeMode::Paint,
            size: 80.0,
            points: vec![x, y, x + 300.0, y + 40.0],
        }
    }

    /// Three 2000 x 1500 photos, and an engine that can run the area of a step.
    fn areas_state() -> (tempfile::TempDir, Arc<AppState>) {
        let (directory, state) = estimate_state();
        *lock(&state.engine).unwrap() = Some(crate::types::EngineInfo {
            protocol_version: 1,
            minimum_protocol_version: 1,
            engine_id: "test".into(),
            engine_version: "0".into(),
            features: vec![
                "image_multi_fix".into(),
                "stage_params_and_masks".into(),
                "image_dehalo".into(),
                "image_sharpen".into(),
                "film_grain".into(),
                "image_step_areas".into(),
            ],
            model_formats: vec![],
            video_engines: vec![],
        });
        (directory, state)
    }

    fn stage_of(request: &Value, name: &str) -> Value {
        request["data"]["stages"]
            .as_array()
            .unwrap()
            .iter()
            .find(|stage| stage["fix"] == name || stage["step"] == name)
            .unwrap_or_else(|| panic!("no {name} stage in {request}"))
            .clone()
    }

    fn started(state: &AppState, input: StartBatchInput) -> Vec<Value> {
        start_jobs_checked(state, input).unwrap();
        let mut requests = Vec::new();
        loop {
            let next = lock(&state.database).unwrap().next_queued_job().unwrap();
            let Some(job) = next else { break };
            lock(&state.database)
                .unwrap()
                .finish_job(&job.id, "completed", "out.png", "")
                .unwrap();
            requests.push(serde_json::from_str(&job.request_json).unwrap());
        }
        requests
    }

    fn sharpened(ids: &[&str]) -> StartBatchInput {
        StartBatchInput {
            media_ids: ids.iter().map(|id| (*id).to_owned()).collect(),
            batch_mode: true,
            step_stages: vec![
                StepStageSelection {
                    step: "dehalo".into(),
                    ..StepStageSelection::default()
                },
                StepStageSelection {
                    step: "sharpen".into(),
                    ..StepStageSelection::default()
                },
            ],
            ..estimate_input(4)
        }
    }

    #[test]
    fn every_step_that_takes_a_mask_keeps_paint_and_the_others_refuse_it() {
        let (_directory, state) = areas_state();
        for step in [
            "noise", "blur", "jpeg", "colour", "lowlight", "dehalo", "text", "sharpen", "grain",
            "repair", "remove", "edit",
        ] {
            set_step_strokes_checked(&state, "a", step, &[paint(10.0, 10.0)])
                .unwrap_or_else(|error| panic!("{step}: {error}"));
            assert_eq!(
                get_step_strokes_checked(&state, "a", step).unwrap().len(),
                1
            );
        }
        for step in ["dereflect", "upscale", "deinterlace", "nothing"] {
            let error = set_step_strokes_checked(&state, "a", step, &[paint(1.0, 1.0)])
                .unwrap_err()
                .to_string();
            assert!(error.contains("keeps no paint"), "{step}: {error}");
        }
        // Each step's paint is its own.
        set_step_strokes_checked(&state, "a", "noise", &[]).unwrap();
        assert!(get_step_strokes_checked(&state, "a", "noise")
            .unwrap()
            .is_empty());
        assert_eq!(
            get_step_strokes_checked(&state, "a", "blur").unwrap().len(),
            1
        );
        assert!(get_step_strokes_checked(&state, "b", "blur")
            .unwrap()
            .is_empty());
    }

    #[test]
    fn the_media_item_counts_the_strokes_of_each_area() {
        let (_directory, state) = areas_state();
        set_step_strokes_checked(&state, "a", "noise", &[paint(1.0, 1.0), paint(9.0, 9.0)])
            .unwrap();
        set_step_strokes_checked(&state, "a", "sharpen", &[paint(1.0, 1.0)]).unwrap();
        // Dust & scratches and Remove objects keep their own counts.
        set_step_strokes_checked(&state, "a", "repair", &[paint(1.0, 1.0)]).unwrap();
        set_step_strokes_checked(&state, "a", "remove", &[paint(1.0, 1.0)]).unwrap();
        // Erasing alone paints no area.
        let erase = RepairStroke {
            mode: StrokeMode::Erase,
            ..paint(1.0, 1.0)
        };
        set_step_strokes_checked(&state, "a", "blur", &[erase]).unwrap();
        let database = lock(&state.database).unwrap();
        let media = database.get_media("a").unwrap().unwrap();
        assert_eq!(
            media.step_areas,
            [("noise".to_owned(), 2), ("sharpen".to_owned(), 1)].into()
        );
        assert_eq!((media.repair_marks, media.remove_marks), (1, 1));
        assert!(database
            .get_media("b")
            .unwrap()
            .unwrap()
            .step_areas
            .is_empty());
        let listed = database.list_media().unwrap();
        assert_eq!(listed[0].step_areas.len(), 2);
        assert!(listed[1].step_areas.is_empty());
        let json = serde_json::to_value(&media).unwrap();
        assert_eq!(json["step_areas"], json!({"noise": 2, "sharpen": 1}));
    }

    #[test]
    fn start_gives_a_painted_fix_and_step_their_soft_mask_and_leaves_other_photos_whole() {
        let (_directory, state) = areas_state();
        set_step_strokes_checked(&state, "a", "noise", &[paint(100.0, 100.0)]).unwrap();
        set_step_strokes_checked(&state, "a", "sharpen", &[paint(500.0, 500.0)]).unwrap();
        let mut input = sharpened(&["a", "b"]);
        // The area of a step a photo has no paint for runs on the whole photo.
        input.step_stages.push(StepStageSelection {
            step: "grain".into(),
            ..StepStageSelection::default()
        });
        let requests = started(&state, input);
        let painted = &requests[0];
        assert!(painted["data"]["image_path"]
            .as_str()
            .unwrap()
            .ends_with("a.png"));
        let noise = stage_of(painted, "noise")["mask_path"]
            .as_str()
            .unwrap()
            .to_owned();
        let sharpen = stage_of(painted, "sharpen")["mask_path"]
            .as_str()
            .unwrap()
            .to_owned();
        assert!(
            noise.ends_with("masks/paint-a-noise-1.png")
                || noise.ends_with("masks\\paint-a-noise-1.png")
        );
        assert!(sharpen.contains("paint-a-sharpen-1.png"));
        assert!(stage_of(painted, "jpeg")["mask_path"].is_null());
        assert!(stage_of(painted, "dehalo")["mask_path"].is_null());
        assert!(stage_of(painted, "grain")["mask_path"].is_null());
        // A grey 8-bit picture of the photo's size, with a soft edge and a solid middle.
        let bytes = fs::read(&noise).unwrap();
        assert_eq!(u32::from_be_bytes(bytes[16..20].try_into().unwrap()), 2000);
        assert_eq!(u32::from_be_bytes(bytes[20..24].try_into().unwrap()), 1500);
        let plain = &requests[1];
        assert!(plain["data"]["image_path"]
            .as_str()
            .unwrap()
            .ends_with("b.png"));
        for name in ["noise", "jpeg", "dehalo", "sharpen", "grain"] {
            assert!(stage_of(plain, name)["mask_path"].is_null(), "{name}");
        }
    }

    #[test]
    fn restore_alone_and_the_fix_before_it_carry_their_masks_too() {
        let (_directory, state) = areas_state();
        set_step_strokes_checked(&state, "a", "jpeg", &[paint(10.0, 10.0)]).unwrap();
        set_step_strokes_checked(&state, "a", "noise", &[paint(20.0, 20.0)]).unwrap();
        let requests = started(
            &state,
            StartBatchInput {
                media_ids: vec!["a".into()],
                model_id: "scunet_color_real_psnr".into(),
                output_scale: 1,
                ..StartBatchInput {
                    task: "denoise".into(),
                    ..estimate_input(1)
                }
            },
        );
        let request = &requests[0];
        // The fix before the model is a stage of its own; the last fix is the model.
        assert!(stage_of(request, "jpeg")["mask_path"]
            .as_str()
            .unwrap()
            .contains("paint-a-jpeg-"));
        assert!(stage_of(request, "noise")["mask_path"]
            .as_str()
            .unwrap()
            .contains("paint-a-noise-"));
    }

    #[test]
    fn paint_that_covers_nothing_is_no_area_and_found_marks_stay_with_dust_and_scratches() {
        let (_directory, state) = areas_state();
        // Everything erased: the paint counts a mark but draws no pixel.
        set_step_strokes_checked(
            &state,
            "a",
            "noise",
            &[
                RepairStroke {
                    size: 20.0,
                    ..paint(50.0, 50.0)
                },
                RepairStroke {
                    mode: StrokeMode::Erase,
                    size: 1000.0,
                    points: vec![0.0, 0.0, 400.0, 400.0],
                },
            ],
        )
        .unwrap();
        // A stroke off the photo.
        set_step_strokes_checked(&state, "b", "noise", &[paint(-5000.0, -5000.0)]).unwrap();
        // Marks the engine found are Dust & scratches' alone.
        lock(&state.database)
            .unwrap()
            .set_found_marks("c", 9)
            .unwrap();
        let requests = started(&state, sharpened(&["a", "b", "c"]));
        assert_eq!(requests.len(), 3);
        for request in &requests {
            assert!(stage_of(request, "noise")["mask_path"].is_null());
        }
        assert!(step_mask_path(&state, "c", "noise", true)
            .unwrap()
            .is_none());
        assert!(step_mask_path(&state, "c", "repair", false)
            .unwrap()
            .is_some());
    }

    #[test]
    fn erasing_all_paint_clears_step_areas_so_ui_matches_whole_photo() {
        let (_directory, state) = areas_state();
        set_step_strokes_checked(
            &state,
            "a",
            "sharpen",
            &[
                RepairStroke {
                    mode: StrokeMode::Paint,
                    size: 20.0,
                    points: vec![50.0, 50.0],
                },
                RepairStroke {
                    mode: StrokeMode::Erase,
                    size: 100.0,
                    points: vec![50.0, 50.0],
                },
            ],
        )
        .unwrap();
        let media = lock(&state.database)
            .unwrap()
            .get_media("a")
            .unwrap()
            .unwrap();
        assert!(
            !media.step_areas.contains_key("sharpen"),
            "erased-all area should not be shown as Painted: {:?}",
            media.step_areas
        );
    }

    #[test]
    fn the_preview_plan_carries_the_photos_masks() {
        let (_directory, state) = areas_state();
        set_step_strokes_checked(&state, "a", "noise", &[paint(100.0, 100.0)]).unwrap();
        set_step_strokes_checked(&state, "a", "dehalo", &[paint(300.0, 100.0)]).unwrap();
        let media = lock(&state.database)
            .unwrap()
            .get_media("a")
            .unwrap()
            .unwrap();
        let plan = patch_plan(&state, sharpened(&["a"]), &media).unwrap();
        let mask = |name: &str| {
            plan.stages
                .iter()
                .find(|stage| {
                    stage.fix.as_deref() == Some(name) || stage.step.as_deref() == Some(name)
                })
                .and_then(|stage| stage.mask_path.clone())
        };
        assert!(mask("noise").unwrap().contains("paint-a-noise-1"));
        assert!(mask("dehalo").unwrap().contains("paint-a-dehalo-1"));
        assert!(mask("jpeg").is_none() && mask("sharpen").is_none());
    }

    #[test]
    fn a_painted_area_is_refused_by_an_engine_that_cannot_run_it() {
        let (_directory, state) = areas_state();
        set_step_strokes_checked(&state, "a", "noise", &[paint(100.0, 100.0)]).unwrap();
        lock(&state.engine)
            .unwrap()
            .as_mut()
            .unwrap()
            .features
            .retain(|feature| feature != "image_step_areas");
        let error = start_jobs_checked(&state, sharpened(&["a"]))
            .unwrap_err()
            .to_string();
        assert!(error.contains("cannot run"), "{error}");
        // A photo without paint runs as it always did.
        start_jobs_checked(&state, sharpened(&["b"])).unwrap();
    }

    #[test]
    fn a_queued_job_with_a_painted_area_is_refused_when_the_engine_lost_the_feature() {
        let (_directory, state) = areas_state();
        set_step_strokes_checked(&state, "a", "noise", &[paint(100.0, 100.0)]).unwrap();
        let requests = started(&state, sharpened(&["a"]));
        // The engine was switched to an older one after the job was queued.
        lock(&state.engine)
            .unwrap()
            .as_mut()
            .unwrap()
            .features
            .retain(|feature| feature != "image_step_areas");
        let reason = queued_engine_refusal(&state, &requests[0]).expect("the job must be refused");
        assert!(
            reason.contains("cannot run a step on a painted area"),
            "{reason}"
        );
        // With the feature, the same request passes this check.
        lock(&state.engine)
            .unwrap()
            .as_mut()
            .unwrap()
            .features
            .push("image_step_areas".into());
        assert_eq!(queued_engine_refusal(&state, &requests[0]), None);
    }

    #[test]
    fn the_host_lists_step_areas_when_the_engine_can_run_them() {
        let (_directory, state) = areas_state();
        let features = |state: &AppState| state.snapshot().unwrap().engine.unwrap().features;
        assert!(features(&state).contains(&"step_areas".to_owned()));
        assert!(features(&state).contains(&"text_mask".to_owned()));
        lock(&state.engine)
            .unwrap()
            .as_mut()
            .unwrap()
            .features
            .retain(|feature| feature != "image_step_areas");
        assert!(!features(&state).contains(&"step_areas".to_owned()));
    }

    #[test]
    fn get_snapshot_and_bootstrap_run_off_the_caller_thread_with_matching_output() {
        let _ = crate::gpu_notice::engine_recommendation();
        let dir = tempfile::tempdir().unwrap();
        let state = Arc::new(AppState::from_paths(AppPaths::under(dir.path())).unwrap());

        let app = tauri::test::mock_app();
        app.manage(state.clone());

        let rt = tokio::runtime::Builder::new_current_thread()
            .enable_all()
            .build()
            .unwrap();

        let (locked_tx, locked_rx) = std::sync::mpsc::channel();
        let (release_tx, release_rx) = std::sync::mpsc::channel();
        let holder_state = Arc::clone(&state);
        let holder = std::thread::spawn(move || {
            let guard = lock(&holder_state.database).unwrap();
            locked_tx.send(()).unwrap();
            release_rx
                .recv_timeout(std::time::Duration::from_secs(2))
                .expect("caller thread was blocked and could not release lock");
            drop(guard);
        });
        locked_rx.recv().unwrap();

        let (snap, boot) = rt.block_on(async {
            let snap_fut = get_snapshot(app.state());
            let releaser = async {
                tokio::task::yield_now().await;
                release_tx.send(()).unwrap();
            };
            let (snap_res, ()) = tokio::join!(snap_fut, releaser);
            let boot_res = bootstrap(app.state()).await;
            (snap_res.unwrap(), boot_res.unwrap())
        });
        holder.join().unwrap();

        let expected = serde_json::to_value(state.snapshot().unwrap()).unwrap();
        assert_eq!(serde_json::to_value(&snap).unwrap(), expected);
        assert_eq!(serde_json::to_value(&boot).unwrap(), expected);
    }

    #[test]
    fn clearing_preview_regions_deletes_unreferenced_crop_files() {
        use base64::Engine;
        let dir = tempfile::tempdir().unwrap();
        let dir_root = fs::canonicalize(dir.path()).unwrap();
        let state = AppState::from_paths(AppPaths::under(&dir_root)).unwrap();
        let photo = dir_root.join("photo.png");
        fs::write(&photo, b"photo").unwrap();
        state.grants.grant_media_file(&photo);
        {
            let db = lock(&state.database).unwrap();
            db.insert_media("m1", photo.to_str().unwrap(), "photo.png", "image")
                .unwrap();
            db.update_media_probe(
                photo.to_str().unwrap(),
                "image",
                1600,
                1200,
                1,
                0.0,
                0.0,
                "",
                "",
                "",
                false,
                "",
            )
            .unwrap();
        }
        *lock(&state.engine).unwrap() = Some(crate::types::EngineInfo {
            protocol_version: crate::types::PROTOCOL_VERSION,
            minimum_protocol_version: crate::types::PROTOCOL_VERSION,
            engine_id: "cpu".into(),
            engine_version: crate::types::APP_VERSION.into(),
            features: vec!["preview_regions".into()],
            model_formats: vec![],
            video_engines: vec![],
        });
        let crop_url = crate::preview_cache::save_png_base64(
            &state.paths.preview_root,
            &base64::engine::general_purpose::STANDARD.encode(b"\x89PNG-crop"),
        )
        .unwrap();
        let crop_path =
            crate::preview_cache::confined_preview_path(&state.paths.preview_root, &crop_url)
                .unwrap();
        assert!(crop_path.is_file());
        lock(&state.runtime).unwrap().preview_original.region =
            Some(crate::compare::RegionResult {
                bounds: crate::compare::Region {
                    x: 0,
                    y: 0,
                    width: 10,
                    height: 10,
                    target_width: 20,
                    target_height: 20,
                },
                data_url: crop_url,
                has_alpha: false,
            });

        clear_preview_regions_checked(&state).unwrap();
        assert!(lock(&state.runtime)
            .unwrap()
            .preview_original
            .region
            .is_none());
        assert!(!crop_path.exists());
    }

    #[test]
    fn text_strokes_support_exclude_count_in_step_areas_and_draw_edit_mask_on_start() {
        let (_directory, state) = areas_state();
        lock(&state.engine)
            .unwrap()
            .as_mut()
            .unwrap()
            .features
            .push("image_text".into());
        let exclude = RepairStroke {
            mode: StrokeMode::Exclude,
            ..paint(600.0, 400.0)
        };
        // Other steps refuse exclude strokes.
        for other in ["noise", "repair", "remove", "sharpen"] {
            let error =
                set_step_strokes_checked(&state, "a", other, std::slice::from_ref(&exclude))
                    .unwrap_err()
                    .to_string();
            assert!(error.contains("Text"), "{other}: {error}");
        }
        // Text accepts paint and exclude, and both count in step_areas.text.
        set_step_strokes_checked(&state, "a", "text", &[paint(100.0, 100.0), exclude]).unwrap();
        let media = lock(&state.database)
            .unwrap()
            .get_media("a")
            .unwrap()
            .unwrap();
        assert_eq!(media.step_areas.get("text"), Some(&2));
        // Starting a job with Text gives photo `a` its edit mask and leaves photo `b` with none.
        let mut input = sharpened(&["a", "b"]);
        input.step_stages = vec![StepStageSelection {
            step: "text".into(),
            ..StepStageSelection::default()
        }];
        let requests = started(&state, input);
        let mask_path = stage_of(&requests[0], "text")["mask_path"]
            .as_str()
            .unwrap()
            .to_owned();
        assert!(mask_path.contains("paint-a-text-1.png"), "{mask_path}");
        assert!(stage_of(&requests[1], "text")["mask_path"].is_null());
        // Check the drawn grey PNG has ground 128, paint 255, exclude 0.
        let bytes = fs::read(&mask_path).unwrap();
        assert_eq!(u32::from_be_bytes(bytes[16..20].try_into().unwrap()), 2000);
        assert_eq!(u32::from_be_bytes(bytes[20..24].try_into().unwrap()), 1500);
        let idat_len = u32::from_be_bytes(bytes[33..37].try_into().unwrap()) as usize;
        let mut raw = Vec::new();
        std::io::Read::read_to_end(
            &mut flate2::read::ZlibDecoder::new(&bytes[41..41 + idat_len]),
            &mut raw,
        )
        .unwrap();
        let stride = 2001_usize;
        assert_eq!(raw[1], 128);
        assert!(raw[100 * stride + 1 + 100] >= 250);
        assert!(raw[400 * stride + 1 + 600] <= 5);
    }
}

mod ram_gated_tile_size {
    use super::*;

    const GIB: u64 = 1024 * 1024 * 1024;

    fn tile_state(free_memory: u64) -> (tempfile::TempDir, Arc<AppState>) {
        let models = [
            "localsr_quick_x4_v1",
            "hat_s_x4",
            "realesrgan_x4plus",
            "denoise_realplksr_1x",
        ];
        let (directory, state) = estimate_state();
        let checkpoint = directory.path().join("model.pth");
        for model in &mut lock(&state.catalog).unwrap().models {
            if models.contains(&model.model_id.as_str()) {
                model.installed = true;
                model.installed_path = Some(checkpoint.to_string_lossy().into_owned());
            }
        }
        let mut caps = lock(&state.capabilities).unwrap();
        caps.system_ram_total = 16 * GIB;
        caps.system_ram_available = free_memory;
        caps.devices = vec![
            crate::types::DeviceInfo {
                id: "mps".into(),
                device_type: "mps".into(),
                name: "Apple GPU".into(),
                total_memory: 12 * GIB,
                free_memory,
                supports_fp16: true,
                is_integrated: true,
                neural_engine: true,
                ..Default::default()
            },
            crate::types::DeviceInfo {
                id: "cpu".into(),
                device_type: "cpu".into(),
                name: "CPU".into(),
                total_memory: 16 * GIB,
                free_memory,
                supports_fp16: false,
                is_integrated: false,
                ..Default::default()
            },
        ];
        drop(caps);
        (directory, state)
    }

    fn queued_tile_size(state: &AppState, settings: StartBatchInput) -> u64 {
        start_jobs_checked(state, settings).unwrap();
        let job = lock(&state.database)
            .unwrap()
            .next_queued_job()
            .unwrap()
            .unwrap();
        lock(&state.database)
            .unwrap()
            .finish_job(&job.id, "completed", "out.png", "")
            .unwrap();
        let request: Value = serde_json::from_str(&job.request_json).unwrap();
        request["data"]["tile_size"].as_u64().unwrap()
    }

    fn job_input(model_id: &str, device: &str) -> StartBatchInput {
        StartBatchInput {
            media_ids: vec!["a".into()],
            model_id: model_id.into(),
            device: device.into(),
            ..input("upscale")
        }
    }

    #[test]
    fn uses_512_tiles_when_free_memory_and_model_size_clear_the_gate() {
        // 5.12 GiB free (16 GiB Apple M1 Pro) clears PULSE-64x8 (500 MB -> 4 GiB floor)
        // but keeps HAT-S (2000 MB -> 7.81 GiB needed) at 256 px.
        let five_point_one_gib = 5 * GIB + (120 * 1024 * 1024);
        let (_dir, state) = tile_state(five_point_one_gib);
        assert_eq!(
            queued_tile_size(&state, job_input("localsr_quick_x4_v1", "mps")),
            512
        );
        assert_eq!(queued_tile_size(&state, job_input("hat_s_x4", "mps")), 256);

        // At 8 GiB free, HAT-S (7.81 GiB requirement) also clears the gate.
        lock(&state.capabilities).unwrap().devices[0].free_memory = 8 * GIB;
        assert_eq!(queued_tile_size(&state, job_input("hat_s_x4", "mps")), 512);
    }

    #[test]
    fn keeps_256_tiles_on_small_or_unmeasured_memory_and_safe_memory() {
        let (_dir, state) = tile_state(2 * GIB + 512 * 1024 * 1024);
        assert_eq!(
            queued_tile_size(&state, job_input("localsr_quick_x4_v1", "mps")),
            256
        );

        lock(&state.capabilities).unwrap().devices[0].free_memory = 0;
        assert_eq!(
            queued_tile_size(&state, job_input("localsr_quick_x4_v1", "mps")),
            256
        );

        lock(&state.capabilities).unwrap().devices[0].free_memory = 10 * GIB;
        let safe = StartBatchInput {
            safe_memory: true,
            ..job_input("localsr_quick_x4_v1", "mps")
        };
        assert_eq!(queued_tile_size(&state, safe), 256);
    }

    #[test]
    fn keeps_256_tiles_for_shared_tile_statistics_and_high_halo_coreml_esrgan() {
        let (_dir, state) = tile_state(10 * GIB);
        let standalone_denoise = StartBatchInput {
            task: "denoise".into(),
            output_scale: 1,
            halo: 8,
            ..job_input("denoise_realplksr_1x", "mps")
        };
        assert_eq!(queued_tile_size(&state, standalone_denoise), 256);

        let quick_plus_noise = StartBatchInput {
            fix_stages: vec![crate::types::FixStageSelection {
                fix: "noise".into(),
                model_id: "denoise_realplksr_1x".into(),
                ..Default::default()
            }],
            ..job_input("localsr_quick_x4_v1", "mps")
        };
        assert_eq!(queued_tile_size(&state, quick_plus_noise), 256);

        // Core ML ESRGAN caps input tiles at 544 px (512 + 2*16); halo 32 (576) stays at 256.
        assert_eq!(
            queued_tile_size(&state, job_input("realesrgan_x4plus", "mps")),
            256
        );
        let esrgan_halo_16 = StartBatchInput {
            halo: 16,
            ..job_input("realesrgan_x4plus", "mps")
        };
        assert_eq!(queued_tile_size(&state, esrgan_halo_16), 512);
        let esrgan_pytorch = StartBatchInput {
            neural_engine: false,
            ..job_input("realesrgan_x4plus", "mps")
        };
        assert_eq!(queued_tile_size(&state, esrgan_pytorch), 512);
    }

    #[test]
    fn preserves_explicit_tile_size_and_matches_start_estimate() {
        let (_dir, state) = tile_state(10 * GIB);
        let small_explicit = StartBatchInput {
            tile_size: 128,
            ..job_input("localsr_quick_x4_v1", "mps")
        };
        assert_eq!(queued_tile_size(&state, small_explicit), 128);

        for media in ["a", "b"] {
            start_jobs_checked(
                &state,
                StartBatchInput {
                    media_ids: vec![media.into()],
                    ..job_input("localsr_quick_x4_v1", "mps")
                },
            )
            .unwrap();
            let job = lock(&state.database)
                .unwrap()
                .next_queued_job()
                .unwrap()
                .unwrap();
            let db = lock(&state.database).unwrap();
            db.finish_job(&job.id, "completed", "out.png", "").unwrap();
            db.record_job_duration(&job.id, 3.0).unwrap();
        }
        let estimate = estimate_start_checked(
            &state,
            vec!["c".into()],
            job_input("localsr_quick_x4_v1", "mps"),
        )
        .unwrap();
        assert_eq!(estimate, Some(3.0));
    }
}

#[test]
fn untrusted_launch_request_grants_nothing_until_explicitly_approved() {
    let directory = tempfile::tempdir().unwrap();
    let root = fs::canonicalize(directory.path()).unwrap();
    let state = AppState::from_paths(AppPaths::under(&root.join("app"))).unwrap();
    let photo = root.join("a.png");
    fs::write(&photo, b"x").unwrap();
    let photo_str = photo.to_string_lossy().into_owned();
    lock(&state.pending_untrusted_requests).unwrap().insert(
        "req-1".into(),
        (vec![photo_str.clone()], std::time::Instant::now()),
    );
    // Before approval, the file is NOT granted.
    assert!(state.grants.check_media_input(&photo).is_err());

    // Approving grants, imports, and pins the photo's filesystem identity for media probing.
    let (to_probe, ids) = approve_untrusted_launch_request_checked(&state, "req-1").unwrap();
    assert_eq!(ids.len(), 1);
    assert_eq!(to_probe.len(), 1);
    assert!(state.grants.check_media_input(&photo).is_ok());
    let probe = crate::worker::media_probe_request(&state, &to_probe[0]);
    assert!(
        probe["data"]["expected_source_file_identity"].is_object(),
        "approved unsigned photo probe must carry pinned expected_source_file_identity"
    );

    // Reusing the same approval ID fails cleanly.
    assert!(approve_untrusted_launch_request_checked(&state, "req-1").is_err());
}

#[test]
fn add_request_media_rejects_unapproved_photo_for_signed_launch() {
    let directory = tempfile::tempdir().unwrap();
    let root = fs::canonicalize(directory.path()).unwrap();
    let state = AppState::from_paths(AppPaths::under(&root.join("app"))).unwrap();
    let photo_a = root.join("a.png");
    let photo_b = root.join("b.png");
    fs::write(&photo_a, b"a").unwrap();
    fs::write(&photo_b, b"b").unwrap();
    let canon_a = fs::canonicalize(&photo_a)
        .unwrap()
        .to_string_lossy()
        .into_owned();
    let canon_b = fs::canonicalize(&photo_b)
        .unwrap()
        .to_string_lossy()
        .into_owned();
    state.grants.grant_media_files(&[&photo_a, &photo_b]);
    state.run_outputs.register_for_test(
        "launch-a",
        &crate::run_report::Source::new(&canon_a),
        &root.join("out"),
    );
    // Attempting to admit photo B under launch-a is rejected even though B is granted.
    let err = add_request_media_checked(&state, vec![canon_b], Some("launch-a")).unwrap_err();
    assert!(err.to_string().contains("does not match"), "{err}");

    // Admitting photo A succeeds and binds its media_id to launch-a.
    let (_, ids) = add_request_media_checked(&state, vec![canon_a], Some("launch-a")).unwrap();
    assert_eq!(ids.len(), 1);
    let folders = launch_output_directories(&state, &ids, &["launch-a".into()]).unwrap();
    assert_eq!(
        folders[&ids[0]].path,
        fs::canonicalize(root.join("out")).unwrap()
    );
}

#[test]
fn save_recipe_checked_validates_target_size_and_clears_it_outside_upscale() {
    let directory = tempfile::tempdir().unwrap();
    let state = AppState::from_paths(AppPaths::under(directory.path())).unwrap();

    let mut bad = recipe_named("bad-target");
    bad.target_size = Some(long_edge(0));
    let err = save_recipe_checked(&state, bad).unwrap_err();
    assert!(err.to_string().contains("Size:"), "{err}");

    let mut bad_webp = recipe_named("webp-over");
    bad_webp.output_format = "webp".into();
    bad_webp.target_size = Some(long_edge(20_000));
    let err = save_recipe_checked(&state, bad_webp).unwrap_err();
    assert!(err.to_string().contains("WebP"), "{err}");

    let mut valid = recipe_named("print-target");
    valid.target_size = Some(print_size());
    save_recipe_checked(&state, valid).unwrap();
    assert_eq!(
        lock(&state.recipes).unwrap()[0].target_size,
        Some(print_size())
    );

    let mut restore = recipe_named("restore-no-target");
    restore.task = "denoise".into();
    restore.output_scale = 1;
    restore.target_size = Some(print_size());
    save_recipe_checked(&state, restore).unwrap();
    assert_eq!(lock(&state.recipes).unwrap()[1].target_size, None);
}

#[test]
fn save_recipe_checked_persists_step_stages_and_rejects_invalid_ones() {
    let directory = tempfile::tempdir().unwrap();
    let paths = AppPaths::under(directory.path());
    let state = AppState::from_paths(paths.clone()).unwrap();

    let mut value = serde_json::to_value(recipe_named("with-faces")).unwrap();
    value["step_stages"] = json!([
        {"step": "faces", "model_id": "codeformer_v0_1_0", "params": {"strength": 0.6}},
        {"step": "grain", "params": {"strength": 40, "size": 2, "colour": true}},
        {"step": "repair", "mask_path": "/tmp/should-not-stick.png"}
    ]);
    let recipe: crate::types::Recipe = serde_json::from_value(value).unwrap();
    save_recipe_checked(&state, recipe).unwrap();

    let (_, loaded) = crate::settings::load(&paths);
    let saved = serde_json::to_value(&loaded[0]).unwrap();
    assert_eq!(
        saved["step_stages"],
        json!([
            {"step": "faces", "model_id": "codeformer_v0_1_0", "params": {"strength": 0.6}},
            {"step": "grain", "params": {"strength": 40, "size": 2, "colour": true}},
            {"step": "repair"}
        ])
    );

    let mut bad_value = serde_json::to_value(recipe_named("bad-step")).unwrap();
    bad_value["step_stages"] = json!([{"step": "not_a_real_step"}]);
    let bad_recipe: crate::types::Recipe = serde_json::from_value(bad_value).unwrap();
    assert!(save_recipe_checked(&state, bad_recipe).is_err());
}

#[test]
fn target_size_allows_2x_upscaler_in_start_patch_and_trials_when_output_scale_is_4() {
    let directory = tempfile::tempdir().unwrap();
    let (state, four_ids) = trial_state(directory.path(), 1, upscaler);
    let two_id = {
        let mut catalog = lock(&state.catalog).unwrap();
        let two = catalog
            .models
            .iter_mut()
            .find(|m| m.native_scale == 2 && !m.purposes.iter().any(|p| p == "face"))
            .unwrap();
        let file = directory.path().join("two.safetensors");
        fs::write(&file, b"weights").unwrap();
        two.installed = true;
        two.installed_path = Some(file.to_string_lossy().into_owned());
        two.model_id.clone()
    };
    *lock(&state.engine).unwrap() = Some(crate::types::EngineInfo {
        protocol_version: 1,
        minimum_protocol_version: 1,
        engine_id: "localsr.pytorch-spandrel".into(),
        engine_version: "0.7.0".into(),
        features: vec![
            "image".into(),
            crate::target_size::FEATURE.into(),
            "patch_preview".into(),
        ],
        model_formats: vec![".safetensors".into(), ".pth".into()],
        video_engines: Vec::new(),
    });
    state.grants.grant_output_folder(directory.path());

    let mut targeted = input("upscale");
    targeted.output_scale = 4;
    targeted.target_size = Some(long_edge(180));
    targeted.output_directory = directory.path().to_string_lossy().into_owned();
    targeted.model_id = two_id.clone();

    resolve_model_selection(&state, &targeted).unwrap();
    let media = lock(&state.database)
        .unwrap()
        .get_media("media")
        .unwrap()
        .unwrap();
    let patch = patch_plan(&state, targeted.clone(), &media).unwrap();
    assert_eq!(patch.output_scale, 2);

    let mut base = targeted.clone();
    base.model_id = four_ids[0].clone();
    let candidates = trial_candidates(
        &state,
        "media",
        &[four_ids[0].clone(), two_id.clone()],
        &base,
        false,
    )
    .unwrap();
    assert_eq!(candidates.len(), 2);
}

#[test]
fn target_size_width_and_height_check_both_axes_against_format_limits_in_host() {
    let directory = tempfile::tempdir().unwrap();
    let (state, ids) = trial_state(directory.path(), 1, upscaler);
    {
        let db = lock(&state.database).unwrap();
        let media = db.get_media("media").unwrap().unwrap();
        db.update_media_probe(
            &media.path,
            "image",
            3000,
            1500,
            1,
            0.0,
            0.0,
            "preview",
            "",
            "",
            true,
            "",
        )
        .unwrap();
    }
    *lock(&state.engine).unwrap() = Some(crate::types::EngineInfo {
        protocol_version: 1,
        minimum_protocol_version: 1,
        engine_id: "localsr.pytorch-spandrel".into(),
        engine_version: "0.7.0".into(),
        features: vec!["image".into(), crate::target_size::FEATURE.into()],
        model_formats: vec![".safetensors".into(), ".pth".into()],
        video_engines: Vec::new(),
    });
    state.grants.grant_output_folder(directory.path());

    let mut webp_job = input("upscale");
    webp_job.model_id = ids[0].clone();
    webp_job.output_directory = directory.path().to_string_lossy().into_owned();
    webp_job.output_format = "webp".into();
    webp_job.target_size = Some(crate::target_size::TargetSizeSetting {
        kind: "height".into(),
        pixels: 10_000,
        ..Default::default()
    });
    let err = start_jobs_checked(&state, webp_job).unwrap_err();
    let msg = err.to_string();
    assert!(
        msg.contains("WebP") && msg.contains("16383") && msg.contains("20000"),
        "{msg}"
    );
    assert!(no_jobs(&state));
}

#[test]
fn native_scale_refuses_webp_above_16383_px_before_queuing() {
    let directory = tempfile::tempdir().unwrap();
    let (state, ids) = trial_state(directory.path(), 1, upscaler);
    {
        let db = lock(&state.database).unwrap();
        let media = db.get_media("media").unwrap().unwrap();
        db.update_media_probe(
            &media.path,
            "image",
            6000,
            4000,
            1,
            0.0,
            0.0,
            "preview",
            "",
            "",
            true,
            "",
        )
        .unwrap();
    }
    *lock(&state.engine).unwrap() = Some(crate::types::EngineInfo {
        protocol_version: 1,
        minimum_protocol_version: 1,
        engine_id: "localsr.pytorch-spandrel".into(),
        engine_version: "0.7.0".into(),
        features: vec!["image".into()],
        model_formats: vec![".safetensors".into(), ".pth".into()],
        video_engines: Vec::new(),
    });
    state.grants.grant_output_folder(directory.path());

    let mut webp_job = input("upscale");
    webp_job.model_id = ids[0].clone();
    webp_job.output_directory = directory.path().to_string_lossy().into_owned();
    webp_job.output_format = "webp".into();
    webp_job.output_scale = 4;
    webp_job.target_size = None;
    let err = start_jobs_checked(&state, webp_job).unwrap_err();
    let msg = err.to_string();
    assert!(
        msg.contains("WebP") && msg.contains("16383") && msg.contains("24000"),
        "{msg}"
    );
    assert!(no_jobs(&state));
}

#[test]
fn import_and_remove_model_support_step_downloads() {
    let directory = tempfile::tempdir().unwrap();
    let state = AppState::from_paths(AppPaths::under(directory.path())).unwrap();
    let payload = b"step-detector-weights";
    let digest = crate::catalog::sha256_file(&{
        let tmp = directory.path().join("hash-src.bin");
        fs::write(&tmp, payload).unwrap();
        tmp
    })
    .unwrap();
    let dl_id = {
        let mut catalog = lock(&state.catalog).unwrap();
        let entry = catalog
            .step_downloads
            .first_mut()
            .expect("bundled catalog has step_downloads");
        entry.size_bytes = payload.len() as u64;
        entry.sha256 = digest;
        entry.terms_acceptance_required = false;
        entry.installed = false;
        entry.installed_path = None;
        entry.model_id.clone()
    };
    let source = directory.path().join("detector.onnx");
    fs::write(&source, payload).unwrap();
    state.grants.grant_model_file(&source);

    import_catalog_model_checked(&state, &dl_id, &source.to_string_lossy(), false).unwrap();
    assert!(
        lock(&state.catalog)
            .unwrap()
            .step_downloads
            .iter()
            .find(|m| m.model_id == dl_id)
            .unwrap()
            .installed
    );

    remove_model_checked(&state, &dl_id).unwrap();
    assert!(
        !lock(&state.catalog)
            .unwrap()
            .step_downloads
            .iter()
            .find(|m| m.model_id == dl_id)
            .unwrap()
            .installed
    );
}

#[test]
fn queued_and_retried_v064_faces_jobs_are_refused_with_a_plain_explanation() {
    let dir = tempfile::tempdir().unwrap();
    let paths = AppPaths::under(dir.path());
    fs::create_dir_all(&paths.model_root).unwrap();
    fs::create_dir_all(&paths.default_output).unwrap();
    let photo = dir.path().join("photo.png");
    let clip = dir.path().join("clip.mp4");
    fs::write(&photo, b"\x89PNG\r\n\x1a\n").unwrap();
    fs::write(&clip, b"\x00\x00\x00\x18ftypmp42").unwrap();
    let hat_s = paths.model_root.join("HAT-S_SRx4.pth");
    let face_s = paths.model_root.join("base_95k_interp_a0p1.pth");
    fs::write(&hat_s, b"stub").unwrap();
    fs::write(&face_s, b"stub").unwrap();

    let state = AppState::from_paths(paths.clone()).unwrap();
    *lock(&state.engine).unwrap() = Some(crate::types::EngineInfo {
        protocol_version: 1,
        minimum_protocol_version: 1,
        engine_id: "localsr-mps".into(),
        engine_version: "0.7.0-beta".into(),
        features: vec!["image".into(), "image_faces".into()],
        model_formats: vec!["pth".into(), "safetensors".into()],
        video_engines: Vec::new(),
    });
    let canonical_photo = fs::canonicalize(&photo)
        .unwrap()
        .to_string_lossy()
        .into_owned();
    let canonical_clip = fs::canonicalize(&clip)
        .unwrap()
        .to_string_lossy()
        .into_owned();
    state.grants.grant_media_file(Path::new(&canonical_photo));
    state.grants.grant_media_file(Path::new(&canonical_clip));

    let photo_req = json!({
        "type": "job_request",
        "data": {
            "job_id": "j-photo-faces",
            "image_path": canonical_photo,
            "model_path": hat_s.to_string_lossy(),
            "output_path": paths.default_output.join("out.png").to_string_lossy(),
            "output_format": "png",
            "device": "mps",
            "tile_size": 256,
            "halo": 32,
            "precision": "fp32",
            "jpeg_quality": 95,
            "preserve_metadata": true,
            "safe_memory": false,
            "neural_engine": true,
            "output_scale": 4,
            "face_model_path": face_s.to_string_lossy(),
            "face_fidelity": 0.7,
            "stages": [
                {"kind": "upscale", "role": "primary", "fix": null, "model_id": "hat_s_x4", "model_path": hat_s.to_string_lossy()},
                {"kind": "face_restore", "model_id": "hat_s_x4_face", "model_path": face_s.to_string_lossy(), "fidelity": 0.7, "execution": "fused-with-upscale"}
            ],
            "allow_unverified_checkpoint": false,
            "approved_checkpoint_sha256": null
        }
    });
    let video_req = json!({
        "type": "video_job_request",
        "data": {
            "job_id": "j-video-faces",
            "video_path": canonical_clip,
            "model_path": hat_s.to_string_lossy(),
            "output_video_path": paths.default_output.join("out.mp4").to_string_lossy(),
            "container": "mp4",
            "video_codec": "hevc",
            "crf": 18,
            "device": "mps",
            "tile_size": 256,
            "halo": 32,
            "precision": "fp32",
            "safe_memory": false,
            "neural_engine": true,
            "model_kind": "spandrel_image",
            "output_scale": 4,
            "face_model_path": face_s.to_string_lossy(),
            "face_fidelity": 0.7,
            "stages": [
                {"kind": "upscale", "role": "primary", "fix": null, "model_id": "hat_s_x4", "model_path": hat_s.to_string_lossy()},
                {"kind": "face_restore", "model_id": "hat_s_x4_face", "model_path": face_s.to_string_lossy(), "fidelity": 0.7, "execution": "fused-with-upscale"}
            ],
            "allow_unverified_checkpoint": false,
            "approved_checkpoint_sha256": null
        }
    });

    assert_eq!(
        check_queued_request(&state, "j-photo-faces", &photo_req.to_string()).err(),
        Some("Faces changed in 0.7.0. Start this photo again.")
    );
    assert_eq!(
        check_queued_request(&state, "j-video-faces", &video_req.to_string()).err(),
        Some("Faces changed in 0.7.0. Start this video again.")
    );

    {
        let db = lock(&state.database).unwrap();
        db.insert_media("m1", &canonical_photo, "photo.png", "image")
            .unwrap();
        db.update_media_probe(
            &canonical_photo,
            "image",
            64,
            48,
            1,
            0.0,
            0.0,
            "",
            "",
            "",
            false,
            "",
        )
        .unwrap();
        db.insert_media("m2", &canonical_clip, "clip.mp4", "video")
            .unwrap();
        db.update_media_probe(
            &canonical_clip,
            "video",
            64,
            48,
            12,
            24.0,
            0.5,
            "",
            "",
            "",
            false,
            "",
        )
        .unwrap();
        for (id, media_id, req) in [
            ("j-photo-faces", "m1", &photo_req),
            ("j-video-faces", "m2", &video_req),
        ] {
            db.insert_job(id, media_id, &req.to_string()).unwrap();
            db.set_job_status(id, "running").unwrap();
            db.finish_job(id, "failed", "", "MPS out of memory")
                .unwrap();
        }
    }

    let photo_err = retry_job_on_cpu_checked(&state, "j-photo-faces")
        .unwrap_err()
        .to_string();
    assert!(
        photo_err.contains("Faces changed in 0.7.0. Start this photo again."),
        "{photo_err}"
    );
    let video_err = retry_job_on_cpu_checked(&state, "j-video-faces")
        .unwrap_err()
        .to_string();
    assert!(
        video_err.contains("Faces changed in 0.7.0. Start this video again."),
        "{video_err}"
    );
}

#[test]
fn retired_v064_face_checkpoints_can_be_removed_without_loading() {
    let dir = tempfile::tempdir().unwrap();
    let paths = AppPaths::under(dir.path());
    fs::create_dir_all(&paths.model_root).unwrap();
    let face_s = paths.model_root.join("base_95k_interp_a0p1.pth");
    let face_l = paths.model_root.join("hat_l_x4_face_task4.pth");
    fs::write(&face_s, b"not-a-valid-pickle").unwrap();
    fs::write(&face_l, b"not-a-valid-pickle").unwrap();

    let state = AppState::from_paths(paths).unwrap();
    remove_model_checked(&state, "hat_s_x4_face").unwrap();
    remove_model_checked(&state, "hat_l_x4_face").unwrap();
    assert!(!face_s.exists() && !face_l.exists());
    assert!(remove_model_checked(&state, "hat_s_x4_face").is_err());
}

#[test]
fn moved_portable_v064_data_folder_keeps_queued_and_retried_catalog_jobs_runnable() {
    let dir = tempfile::tempdir().unwrap();
    let old_064_app = dir.path().join("LocalSR-0.6.4");
    let new_070_app = dir.path().join("LocalSR-0.7.0");
    let elsewhere = dir.path().join("elsewhere");
    fs::create_dir_all(&old_064_app).unwrap();
    fs::create_dir_all(&new_070_app).unwrap();
    fs::create_dir_all(&elsewhere).unwrap();
    fs::write(elsewhere.join("evil.pth"), b"evil").unwrap();

    let old_data = old_064_app.join("LocalSR-Data");
    fs::create_dir_all(old_data.join("next")).unwrap();
    fs::create_dir_all(old_data.join("models/seedvr2_3b")).unwrap();
    let old_span = old_data.join("models/4xNomosUni_span_multijpg.pth");
    let old_seedvr = old_data.join("models/seedvr2_3b");
    fs::write(&old_span, b"span").unwrap();
    fs::write(old_data.join("next/data-version.json"), "0.6.4-beta").unwrap();

    let photo = dir.path().join("input.png");
    let retry_photo = dir.path().join("retry.png");
    let clip = dir.path().join("clip.mp4");
    let out_dir = dir.path().join("outputs");
    fs::create_dir_all(&out_dir).unwrap();
    fs::write(&photo, b"\x89PNG\r\n\x1a\n").unwrap();
    fs::write(&retry_photo, b"\x89PNG\r\n\x1a\n").unwrap();
    fs::write(&clip, b"\x00\x00\x00\x18ftypmp42").unwrap();
    let canonical_photo = fs::canonicalize(&photo)
        .unwrap()
        .to_string_lossy()
        .into_owned();
    let canonical_retry_photo = fs::canonicalize(&retry_photo)
        .unwrap()
        .to_string_lossy()
        .into_owned();
    let canonical_clip = fs::canonicalize(&clip)
        .unwrap()
        .to_string_lossy()
        .into_owned();
    let canonical_out = fs::canonicalize(&out_dir)
        .unwrap()
        .to_string_lossy()
        .into_owned();

    let queued_photo = json!({
        "type": "job_request",
        "data": {
            "job_id": "q-photo",
            "image_path": canonical_photo,
            "model_path": old_span.to_string_lossy(),
            "output_path": Path::new(&canonical_out).join("out.png").to_string_lossy(),
            "stages": [{"kind": "upscale", "role": "primary", "model_id": "span_photo_x4", "model_path": old_span.to_string_lossy()}]
        }
    });
    let failed_photo = json!({
        "type": "job_request",
        "data": {
            "job_id": "f-photo",
            "image_path": canonical_retry_photo,
            "model_path": old_span.to_string_lossy(),
            "output_path": Path::new(&canonical_out).join("retry_out.png").to_string_lossy(),
            "stages": [{"kind": "upscale", "role": "primary", "model_id": "span_photo_x4", "model_path": old_span.to_string_lossy()}]
        }
    });
    let queued_video = json!({
        "type": "video_job_request",
        "data": {
            "job_id": "q-video",
            "video_path": canonical_clip,
            "model_path": "",
            "bundle_dir": old_seedvr.to_string_lossy(),
            "video_model_id": "seedvr2_3b",
            "model_kind": "seedvr2",
            "output_video_path": Path::new(&canonical_out).join("out.mp4").to_string_lossy()
        }
    });
    let tampered = json!({
        "type": "job_request",
        "data": {
            "job_id": "q-evil",
            "image_path": canonical_photo,
            "model_path": elsewhere.join("evil.pth").to_string_lossy(),
            "output_path": Path::new(&canonical_out).join("evil.png").to_string_lossy(),
            "stages": [{"kind": "upscale", "role": "primary", "model_id": "span_photo_x4", "model_path": elsewhere.join("evil.pth").to_string_lossy()}]
        }
    });
    {
        let (db, _) =
            crate::database::Database::open_or_set_aside(&old_data.join("next/queue.sqlite3"))
                .unwrap();
        db.insert_media("m1", &canonical_photo, "input.png", "image")
            .unwrap();
        db.update_media_probe(
            &canonical_photo,
            "image",
            64,
            48,
            1,
            0.0,
            0.0,
            "",
            "",
            "",
            false,
            "",
        )
        .unwrap();
        db.insert_media("m3", &canonical_retry_photo, "retry.png", "image")
            .unwrap();
        db.update_media_probe(
            &canonical_retry_photo,
            "image",
            64,
            48,
            1,
            0.0,
            0.0,
            "",
            "",
            "",
            false,
            "",
        )
        .unwrap();
        db.insert_media("m2", &canonical_clip, "clip.mp4", "video")
            .unwrap();
        db.insert_job("q-photo", "m1", &queued_photo.to_string())
            .unwrap();
        db.insert_job("q-video", "m2", &queued_video.to_string())
            .unwrap();
        db.insert_job("f-photo", "m3", &failed_photo.to_string())
            .unwrap();
        db.set_job_status("f-photo", "running").unwrap();
        db.finish_job("f-photo", "failed", "", "MPS out of memory")
            .unwrap();
    }

    fs::rename(&old_data, new_070_app.join("LocalSR-Data")).unwrap();
    let paths_070 = AppPaths::portable_under(&new_070_app);
    let state_070 = AppState::from_paths(paths_070).unwrap();
    state_070
        .grants
        .grant_output_folder(Path::new(&canonical_out));

    assert_eq!(
        check_queued_request(&state_070, "q-photo", &queued_photo.to_string()).err(),
        None
    );
    assert_eq!(
        check_queued_request(&state_070, "q-video", &queued_video.to_string()).err(),
        None
    );
    assert_eq!(
        check_queued_request(&state_070, "q-evil", &tampered.to_string()).err(),
        Some(QUEUED_PATH_NOT_ALLOWED)
    );

    let mut dispatched = queued_photo.clone();
    use_current_programs(&state_070, &mut dispatched).unwrap();
    // One component at a time: on Windows a "/" inside join stays as written.
    let expected_span = new_070_app
        .join("LocalSR-Data")
        .join("models")
        .join("4xNomosUni_span_multijpg.pth")
        .to_string_lossy()
        .into_owned();
    assert_eq!(dispatched["data"]["model_path"], expected_span);
    assert_eq!(dispatched["data"]["stages"][0]["model_path"], expected_span);

    retry_job_on_cpu_checked(&state_070, "f-photo").unwrap();
}

#[test]
fn live_deleted_model_flips_uninstalled_in_snapshot_and_refuses_start_jobs() {
    let directory = tempfile::tempdir().unwrap();
    let paths = AppPaths::under(directory.path());
    fs::create_dir_all(&paths.model_root).unwrap();
    let quick = crate::catalog::bundled_catalog()
        .unwrap()
        .models
        .into_iter()
        .find(|m| m.model_id == "localsr_quick_x4_v1")
        .unwrap();
    let quick_path = paths.model_root.join(&quick.filename);
    fs::File::create(&quick_path)
        .unwrap()
        .set_sparse_len(quick.size_bytes)
        .unwrap();

    let state = AppState::from_paths(paths).unwrap();
    assert!(
        state
            .snapshot()
            .unwrap()
            .catalog
            .models
            .iter()
            .find(|m| m.model_id == "localsr_quick_x4_v1")
            .unwrap()
            .installed
    );

    // User deletes the model file while LocalSR is running.
    fs::remove_file(&quick_path).unwrap();

    let snap = state.snapshot().unwrap();
    assert!(
        !snap
            .catalog
            .models
            .iter()
            .find(|m| m.model_id == "localsr_quick_x4_v1")
            .unwrap()
            .installed,
        "snapshot must reconcile deleted model files in model_root"
    );

    let photo = directory.path().join("photo.png");
    fs::write(&photo, "source").unwrap();
    state.grants.grant_media_file(&photo);
    {
        let database = lock(&state.database).unwrap();
        database
            .insert_media("media", photo.to_str().unwrap(), "photo.png", "image")
            .unwrap();
        database
            .update_media_probe(
                photo.to_str().unwrap(),
                "image",
                640,
                480,
                1,
                0.0,
                0.0,
                "preview",
                "",
                "",
                true,
                "",
            )
            .unwrap();
    }

    let mut start_in = input("upscale");
    start_in.model_id = "localsr_quick_x4_v1".into();
    let err = start_jobs_checked(&state, start_in)
        .unwrap_err()
        .to_string();
    assert!(err.contains("download and verify"), "{err}");
}

#[test]
fn removing_one_family_keeps_the_file_it_shares_with_another_family() {
    use std::io::{Read, Write};
    let directory = tempfile::tempdir().unwrap();
    let paths = AppPaths::under(directory.path());
    fs::create_dir_all(&paths.model_root).unwrap();
    let state = AppState::from_paths(paths.clone()).unwrap();
    let bundled = crate::catalog::bundled_catalog().unwrap();
    let find = |id: &str| {
        bundled
            .video_models
            .iter()
            .find(|model| model.model_id == id)
            .unwrap()
            .clone()
    };
    let (three, seven) = (find("seedvr2_3b_q4"), find("seedvr2_7b_q4"));
    assert_ne!(three.family, seven.family);
    let vae = "ema_vae_fp16.safetensors";
    let three_vae = paths.model_root.join(&three.family).join(vae);
    for bundle in [&three, &seven] {
        let dir = paths.model_root.join(&bundle.family);
        fs::create_dir_all(&dir).unwrap();
        for file in &bundle.files {
            let path = dir.join(&file.filename);
            if file.filename == vae && bundle.family == seven.family {
                // The second family's name for the first family's file.
                fs::hard_link(&three_vae, &path).unwrap();
            } else {
                // Files of their catalog sizes (sparse: no space is used).
                fs::File::create(&path)
                    .unwrap()
                    .set_sparse_len(file.size_bytes)
                    .unwrap();
            }
            if file.filename == vae && bundle.family == three.family {
                fs::OpenOptions::new()
                    .write(true)
                    .open(&path)
                    .unwrap()
                    .write_all(b"vae-bytes")
                    .unwrap();
            }
        }
    }
    state.refresh_catalog().unwrap();
    let shared = state.snapshot().unwrap().shared_model_files;
    let keys = [
        format!("{}/{vae}", three.family),
        format!("{}/{vae}", seven.family),
    ];
    assert_eq!(shared.len(), 2, "{shared:?}");
    for key in &keys {
        assert_eq!(
            shared[key],
            "20678548f420d98d26f11442d3528f8b8c94e57ee046ef93dbb7633da8612ca1"
        );
    }
    let installed = |id: &str| {
        lock(&state.catalog)
            .unwrap()
            .video_models
            .iter()
            .any(|model| model.model_id == id && model.installed)
    };
    assert!(installed("seedvr2_3b_q4") && installed("seedvr2_7b_q4"));

    remove_model_checked(&state, "seedvr2_3b_q4").unwrap();
    assert!(!three_vae.exists());
    assert!(!installed("seedvr2_3b_q4"));
    assert!(installed("seedvr2_7b_q4"), "the other family still works");
    let mut kept = [0_u8; 9];
    fs::File::open(paths.model_root.join(&seven.family).join(vae))
        .unwrap()
        .read_exact(&mut kept)
        .unwrap();
    assert_eq!(&kept, b"vae-bytes");
    // One name left: nothing is shared any more.
    assert!(state.snapshot().unwrap().shared_model_files.is_empty());
}

#[test]
fn remove_model_refuses_uninstalled_or_queued_edit_and_video_bundles_while_allowing_unneeded_sibling(
) {
    let directory = tempfile::tempdir().unwrap();
    let paths = AppPaths::under(directory.path());
    fs::create_dir_all(&paths.model_root).unwrap();
    let state = AppState::from_paths(paths.clone()).unwrap();

    // 1. Removing an uninstalled edit bundle returns "the model is not installed" (not Ok(())).
    let err = remove_model_checked(&state, "qwen_edit_2511_q4_k_m")
        .unwrap_err()
        .to_string();
    assert!(err.contains("not installed"), "{err}");

    // 2. Install both qwen_edit_2511_q4_k_m, qwen_edit_2511_q8_0, and qwen_edit_2511_lightning_4step.
    let edit_entries = crate::editing::entries_in(&paths.model_root).unwrap();
    for id in [
        "qwen_edit_2511_q4_k_m",
        "qwen_edit_2511_q8_0",
        "qwen_edit_2511_lightning_4step",
    ] {
        let entry = edit_entries.iter().find(|m| m.model_id == id).unwrap();
        let dir = paths.model_root.join(&entry.family);
        fs::create_dir_all(&dir).unwrap();
        for file in &entry.files {
            fs::File::create(dir.join(&file.filename))
                .unwrap()
                .set_sparse_len(file.size_bytes)
                .unwrap();
        }
    }

    // Install seedvr2_3b and deepfilternet3 bundles too.
    let bundled = crate::catalog::bundled_catalog().unwrap();
    let seedvr = bundled
        .video_models
        .iter()
        .find(|m| m.model_id == "seedvr2_3b")
        .unwrap();
    let df3 = bundled
        .audio_models
        .iter()
        .find(|m| m.model_id == "deepfilternet3")
        .unwrap();
    for bundle in [seedvr, df3] {
        let dir = paths.model_root.join(&bundle.family);
        fs::create_dir_all(&dir).unwrap();
        for file in &bundle.files {
            fs::File::create(dir.join(&file.filename))
                .unwrap()
                .set_sparse_len(file.size_bytes)
                .unwrap();
        }
    }
    state.refresh_catalog().unwrap();

    let qwen_dir = paths.model_root.join("qwen-image-edit-2511");
    let lora_path = qwen_dir.join("Qwen-Image-Edit-2511-Lightning-4steps-V1.0-bf16.safetensors");
    let seedvr_dir = paths.model_root.join(&seedvr.family);
    let df3_dir = paths.model_root.join(&df3.family);

    {
        let db = lock(&state.database).unwrap();
        db.insert_media("m1", "/in/photo.png", "photo.png", "image")
            .unwrap();
        db.insert_media("m2", "/in/clip.mp4", "clip.mp4", "video")
            .unwrap();
        let edit_req = serde_json::json!({
            "type": "edit_job_request",
            "data": {
                "job_id": "j-edit",
                "image_path": "/in/photo.png",
                "output_path": "/out/photo.png",
                "model_id": "qwen_edit_2511_q4_k_m",
                "bundle_dir": qwen_dir.to_string_lossy(),
                "speed": "lightning",
                "lightning_lora_path": lora_path.to_string_lossy()
            }
        });
        let video_req = serde_json::json!({
            "type": "video_job_request",
            "data": {
                "job_id": "j-video",
                "video_path": "/in/clip.mp4",
                "output_video_path": "/out/clip.mp4",
                "video_model_id": "seedvr2_3b",
                "bundle_dir": seedvr_dir.to_string_lossy(),
                "audio_denoise_bundle_dir": df3_dir.to_string_lossy()
            }
        });
        db.insert_job("j-edit", "m1", &edit_req.to_string())
            .unwrap();
        db.insert_job("j-video", "m2", &video_req.to_string())
            .unwrap();
    }

    // Queued edit job blocks removing q4_k_m and its lightning add-on:
    let err_q4 = remove_model_checked(&state, "qwen_edit_2511_q4_k_m")
        .unwrap_err()
        .to_string();
    assert!(err_q4.contains("queued job"), "{err_q4}");
    let err_lora = remove_model_checked(&state, "qwen_edit_2511_lightning_4step")
        .unwrap_err()
        .to_string();
    assert!(err_lora.contains("queued job"), "{err_lora}");

    // Removing the unneeded sibling q8_0 succeeds and preserves shared text_encoder/vision/vae files!
    remove_model_checked(&state, "qwen_edit_2511_q8_0").unwrap();
    let entries_after = crate::editing::entries_in(&paths.model_root).unwrap();
    assert!(
        entries_after
            .iter()
            .find(|m| m.model_id == "qwen_edit_2511_q4_k_m")
            .unwrap()
            .installed
    );
    assert!(
        !entries_after
            .iter()
            .find(|m| m.model_id == "qwen_edit_2511_q8_0")
            .unwrap()
            .installed
    );

    // Queued video job blocks removing seedvr2_3b and deepfilternet3:
    let err_seedvr = remove_model_checked(&state, "seedvr2_3b")
        .unwrap_err()
        .to_string();
    assert!(err_seedvr.contains("queued job"), "{err_seedvr}");
    let err_df3 = remove_model_checked(&state, "deepfilternet3")
        .unwrap_err()
        .to_string();
    assert!(err_df3.contains("queued job"), "{err_df3}");
}

#[test]
fn terms_gated_models_are_refused_in_queued_jobs_and_try_others_without_acceptance() {
    let directory = tempfile::tempdir().unwrap();
    let (state, ids) = trial_state(directory.path(), 2, upscaler);
    state.grants.grant_output_folder(directory.path());

    // Mark the second candidate as requiring terms acceptance -> Try others must refuse it.
    {
        let mut catalog = lock(&state.catalog).unwrap();
        let gated = catalog
            .models
            .iter_mut()
            .find(|m| m.model_id == ids[1])
            .unwrap();
        gated.terms_acceptance_required = true;
    }
    let mut base = input("upscale");
    base.output_directory = directory.path().to_string_lossy().into_owned();
    base.model_id = ids[0].clone();
    let trial_err = admit_model_trials(&state, "media", &ids, &base)
        .unwrap_err()
        .to_string();
    assert!(
        trial_err.contains("license") || trial_err.contains("terms"),
        "{trial_err}"
    );
    assert!(no_jobs(&state));

    // Stored / queued edit_job_request for FLUX Kommunity without accepted_terms: true is refused.
    let photo = directory.path().join("photo.png");
    let canonical_photo = fs::canonicalize(&photo)
        .unwrap()
        .to_string_lossy()
        .into_owned();
    let flux_dir = state.paths.model_root.join("flux-3-image-klein");
    fs::create_dir_all(&flux_dir).unwrap();
    let edit_unaccepted = serde_json::json!({
        "type": "edit_job_request",
        "data": {
            "job_id": "j-flux-no",
            "image_path": canonical_photo,
            "output_path": directory.path().join("out.png").to_string_lossy(),
            "model_id": "flux3_image_klein_q4_k_m",
            "bundle_dir": flux_dir.to_string_lossy(),
            "accepted_terms": false
        }
    });
    let refusal = check_queued_request(&state, "j-flux-no", &edit_unaccepted.to_string()).err();
    assert!(
        refusal.is_some_and(|msg| msg.contains("license")),
        "expected license refusal, got {refusal:?}"
    );

    let mut edit_accepted = edit_unaccepted.clone();
    edit_accepted["data"]["accepted_terms"] = serde_json::json!(true);
    assert_eq!(
        check_queued_request(&state, "j-flux-no", &edit_accepted.to_string()).err(),
        None
    );

    // Stored 0.6.x edit_job_request where accepted_terms was omitted altogether:
    let legacy_flux_job = serde_json::json!({
        "type": "edit_job_request",
        "data": {
            "job_id": "j-06x",
            "image_path": canonical_photo,
            "output_path": directory.path().join("out2.png").to_string_lossy(),
            "model_id": "flux3_image_klein_q8_0",
            "bundle_dir": flux_dir.to_string_lossy()
        }
    });
    let legacy_refusal = check_queued_request(&state, "j-06x", &legacy_flux_job.to_string()).err();
    assert!(
        legacy_refusal.is_some_and(|msg| msg.contains("license")),
        "expected license refusal on stored 0.6.x job without accepted_terms, got {legacy_refusal:?}"
    );
}
#[cfg(target_os = "macos")]
#[test]
fn hfs_nfc_result_on_hfs_plus_volume_is_authorized_and_not_missing() {
    struct MountedDmg(PathBuf);
    impl Drop for MountedDmg {
        fn drop(&mut self) {
            let _ = std::process::Command::new("hdiutil")
                .args(["detach", "-force"])
                .arg(&self.0)
                .output();
        }
    }

    let root = tempfile::tempdir().unwrap();
    let dmg = root.path().join("hfs_test.dmg");
    let raw_mnt = root.path().join("mnt_hfs");
    fs::create_dir(&raw_mnt).unwrap();

    let created = std::process::Command::new("hdiutil")
        .args([
            "create",
            "-size",
            "10m",
            "-fs",
            "HFS+",
            "-volname",
            "LSR_HFS_RUST",
            "-ov",
        ])
        .arg(&dmg)
        .output()
        .unwrap();
    assert!(created.status.success(), "{created:?}");

    let attached = std::process::Command::new("hdiutil")
        .args(["attach", "-nobrowse", "-mountpoint"])
        .arg(&raw_mnt)
        .arg(&dmg)
        .output()
        .unwrap();
    assert!(attached.status.success(), "{attached:?}");
    let _guard = MountedDmg(raw_mnt.clone());

    let canonical_mnt = fs::canonicalize(&raw_mnt).unwrap();
    let nfc_output = canonical_mnt.join("Caf\u{00e9}_upscaled_4x.png");
    fs::write(&nfc_output, b"\x89PNG\r\n\x1a\nresult").unwrap();
    // HFS+ stores NFD on disk, so fs::canonicalize returns NFD != NFC Path.
    assert_ne!(fs::canonicalize(&nfc_output).unwrap(), nfc_output);

    let state = AppState::from_paths(AppPaths::under(&root.path().join("app"))).unwrap();
    let nfc_str = nfc_output.to_string_lossy().into_owned();
    {
        let db = lock(&state.database).unwrap();
        db.insert_media("m1", "/in/Caf\u{00e9}.png", "Caf\u{00e9}.png", "image")
            .unwrap();
        db.insert_job("j1", "m1", "{}").unwrap();
        db.finish_job("j1", "completed", &nfc_str, "").unwrap();
    }
    lock(&state.runtime).unwrap().last_output_path = nfc_str.clone();

    crate::results::ensure_not_linked(&nfc_output).unwrap();
    assert!(authorized_result(&state, &nfc_str).is_ok());
    assert_eq!(
        lock(&state.database)
            .unwrap()
            .media_result_output("m1", "j1")
            .unwrap(),
        nfc_str
    );

    // Replacing the output on HFS+ with a symlink must still be refused.
    let secret = canonical_mnt.join("secret.png");
    fs::write(&secret, b"secret").unwrap();
    fs::remove_file(&nfc_output).unwrap();
    std::os::unix::fs::symlink(&secret, &nfc_output).unwrap();
    assert!(crate::results::ensure_not_linked(&nfc_output).is_err());
    assert!(authorized_result(&state, &nfc_str).is_err());
}

#[test]
fn hfs_output_and_retry_names_fit_255_bytes_and_hfs_nfd_and_skip_dangling_symlinks() {
    use unicode_normalization::UnicodeNormalization;

    let directory = tempfile::tempdir().unwrap();
    let options = input("upscale");
    let mut reserved = ReservedOutputs::default();

    // U+0390 is 2 UTF-8 bytes in NFC, 3 UTF-16 units in NFD (HFS+).
    let greek_in = format!("/in/{}.png", "\u{0390}".repeat(120));
    let generated = unique_output_path(directory.path(), &greek_in, &options, &mut reserved);
    let gen_name = generated.file_name().unwrap().to_str().unwrap();
    assert!(gen_name.len() <= 255, "utf8 len {}", gen_name.len());
    let nfd_units: usize = gen_name.nfd().map(char::len_utf16).sum();
    assert!(nfd_units <= 255, "nfd utf16 units {nfd_units}");

    // Retry on CPU when original output name is already 255 bytes and exists on disk.
    let max_orig = directory
        .path()
        .join(format!("{}.png", "a".repeat(255 - 4)));
    assert_eq!(max_orig.file_name().unwrap().len(), 255);
    fs::write(&max_orig, b"existing").unwrap();
    let retried = reserve_retry_output(&max_orig, &mut ReservedOutputs::default());
    let retry_name = retried.file_name().unwrap().to_str().unwrap();
    assert_ne!(retried, max_orig);
    assert!(
        retry_name.len() <= 255,
        "retry name exceeded 255 bytes: {} ({retry_name})",
        retry_name.len()
    );

    #[cfg(unix)]
    {
        let sym_dir = directory.path().join("sym");
        fs::create_dir(&sym_dir).unwrap();
        let dangling = sym_dir.join("photo_upscaled_4x.png");
        std::os::unix::fs::symlink(sym_dir.join("nonexistent_target"), &dangling).unwrap();
        assert!(!dangling.exists());
        assert!(fs::symlink_metadata(&dangling).is_ok());

        let chosen = unique_output_path(
            &sym_dir,
            "/in/photo.png",
            &options,
            &mut ReservedOutputs::default(),
        );
        assert_eq!(
            chosen.file_name().unwrap().to_str().unwrap(),
            "photo_upscaled_4x_1.png"
        );

        let retry_sym = reserve_retry_output(&dangling, &mut ReservedOutputs::default());
        assert_eq!(
            retry_sym.file_name().unwrap().to_str().unwrap(),
            "photo_upscaled_4x_1.png"
        );
    }
}

#[test]
fn hfs_removing_media_while_result_is_open_clears_last_output_and_sweeps_preview() {
    use base64::Engine;

    let directory = tempfile::tempdir().unwrap();
    let canonical_root = fs::canonicalize(directory.path()).unwrap();
    let state = AppState::from_paths(AppPaths::under(&canonical_root.join("app"))).unwrap();
    let out_file = canonical_root.join("a_upscaled_4x.png");
    fs::write(&out_file, b"\x89PNG\r\n\x1a\n").unwrap();
    let out_str = out_file.to_string_lossy().into_owned();

    let encoded_jpeg = base64::engine::general_purpose::STANDARD.encode(b"\xff\xd8\xff\xd9test");
    let preview_url =
        crate::preview_cache::save_jpeg_base64(&state.paths.preview_root, &encoded_jpeg).unwrap();

    {
        let db = lock(&state.database).unwrap();
        db.insert_media("m1", "/in/a.png", "a.png", "image")
            .unwrap();
        db.insert_job("j1", "m1", "{}").unwrap();
        db.finish_job("j1", "completed", &out_str, "").unwrap();
    }
    {
        let mut runtime = lock(&state.runtime).unwrap();
        runtime.last_output_path = out_str.clone();
        runtime.result_preview_data_url = preview_url;
        runtime.status_title = "Complete".into();
        runtime.status_detail = "The output was written successfully.".into();
    }
    assert!(authorized_result(&state, &out_str).is_ok());

    remove_media_checked(&state, "m1").unwrap();

    let runtime = lock(&state.runtime).unwrap();
    assert!(
        runtime.last_output_path.is_empty(),
        "last_output_path still set: {}",
        runtime.last_output_path
    );
    assert!(
        runtime.result_preview_data_url.is_empty(),
        "result_preview_data_url still set: {}",
        runtime.result_preview_data_url
    );
    drop(runtime);
    assert!(authorized_result(&state, &out_str).is_err());

    let leftover_jpegs: Vec<_> = fs::read_dir(&state.paths.preview_root)
        .unwrap()
        .filter_map(Result::ok)
        .filter(|e| e.path().extension().is_some_and(|ext| ext == "jpg"))
        .collect();
    assert!(
        leftover_jpegs.is_empty(),
        "preview file leaked after removing media: {leftover_jpegs:?}"
    );
}

#[test]
fn hfs_adding_5000_small_files_and_duplicates_scales_cleanly() {
    let directory = tempfile::tempdir().unwrap();
    let canonical_root = fs::canonicalize(directory.path()).unwrap();
    let state = AppState::from_paths(AppPaths::under(&canonical_root.join("app"))).unwrap();
    let media_dir = canonical_root.join("batch5000");
    fs::create_dir(&media_dir).unwrap();

    let mut explicit_paths = Vec::with_capacity(5000);
    for i in 0..5000 {
        let p = media_dir.join(format!("img_{i:04}.png"));
        fs::write(&p, b"\x89PNG\r\n\x1a\n").unwrap();
        explicit_paths.push(p.to_string_lossy().into_owned());
    }
    let grant_paths: Vec<PathBuf> = explicit_paths.iter().map(PathBuf::from).collect();
    state.grants.grant_media_files(&grant_paths);

    let t0 = std::time::Instant::now();
    let (to_probe, ids) = add_media_with_ids(&state, explicit_paths.clone(), false, false).unwrap();
    let add_elapsed = t0.elapsed();
    assert_eq!(to_probe.len(), 5000);
    assert_eq!(ids.len(), 5000);

    // Adding the same 5,000 files again must add 0 new probes and keep the exact existing IDs.
    let t1 = std::time::Instant::now();
    let (dup_probe, dup_ids) = add_media_with_ids(&state, explicit_paths, false, false).unwrap();
    let dup_elapsed = t1.elapsed();
    assert!(dup_probe.is_empty());
    assert_eq!(dup_ids, ids);
    assert_eq!(
        lock(&state.database).unwrap().list_media().unwrap().len(),
        5000
    );

    let t2 = std::time::Instant::now();
    let snap = state.snapshot().unwrap();
    let snap_json = serde_json::to_vec(&snap).unwrap();
    let snap_elapsed = t2.elapsed();

    #[cfg(unix)]
    let max_rss_bytes = unsafe {
        let mut usage: libc::rusage = std::mem::zeroed();
        libc::getrusage(libc::RUSAGE_SELF, &mut usage);
        usage.ru_maxrss
    };
    #[cfg(not(unix))]
    let max_rss_bytes = 0i64;

    eprintln!(
        "[HFS-5000] add_5000={:?}, dup_5000={:?}, snapshot_5000={:?}, snapshot_bytes={}, max_rss={}",
        add_elapsed,
        dup_elapsed,
        snap_elapsed,
        snap_json.len(),
        max_rss_bytes
    );
    assert!(
        add_elapsed < std::time::Duration::from_millis(2000),
        "adding 5000 files took too long ({add_elapsed:?}) due to per-item autocommit transactions"
    );

    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        let ro_parent = canonical_root.join("ro_parent");
        fs::create_dir(&ro_parent).unwrap();
        state.grants.grant_output_folder(&ro_parent);
        fs::set_permissions(&ro_parent, fs::Permissions::from_mode(0o555)).unwrap();
        let target_out = ro_parent.join("sub");
        let ro_err = prepare_output_directory(&state, &target_out.to_string_lossy())
            .unwrap_err()
            .to_string();
        fs::set_permissions(&ro_parent, fs::Permissions::from_mode(0o755)).unwrap();
        assert!(
            ro_err.contains(&target_out.to_string_lossy().into_owned()),
            "{ro_err}"
        );
        assert!(!ro_err.contains("os error"), "{ro_err}");
    }
}

#[test]
fn c27_hfs_folder_image_sequence_can_start_and_retry_on_cpu() {
    let directory = tempfile::tempdir().unwrap();
    let canonical_root = fs::canonicalize(directory.path()).unwrap();
    let (state, models) = trial_state(&canonical_root.join("app"), 1, upscaler);
    fs::create_dir_all(&state.paths.model_root).unwrap();
    let model_path = state.paths.model_root.join("frame-model.safetensors");
    fs::write(&model_path, b"model fixture").unwrap();
    lock(&state.catalog)
        .unwrap()
        .models
        .iter_mut()
        .find(|model| model.model_id == models[0])
        .unwrap()
        .installed_path = Some(model_path.to_string_lossy().into_owned());

    let seq_dir = canonical_root.join("shot_seq.png");
    fs::create_dir(&seq_dir).unwrap();
    fs::write(seq_dir.join("frame_0001.png"), b"\x89PNG\r\n\x1a\n").unwrap();
    fs::write(seq_dir.join("frame_0002.png"), b"\x89PNG\r\n\x1a\n").unwrap();
    let out_dir = canonical_root.join("seq_out");
    fs::create_dir(&out_dir).unwrap();
    state.grants.grant_output_folder(&out_dir);

    let encoded = insert_image_sequence(&state, &seq_dir).unwrap();
    let media_id = {
        let db = lock(&state.database).unwrap();
        db.update_media_probe(
            &encoded,
            "video",
            64,
            64,
            2,
            24.0,
            2.0 / 24.0,
            "prev",
            "",
            "",
            false,
            "progressive",
        )
        .unwrap();
        db.get_media_by_path(&encoded).unwrap().unwrap().id
    };
    *lock(&state.engine).unwrap() = Some(crate::types::EngineInfo {
        protocol_version: 2,
        minimum_protocol_version: 2,
        engine_id: "test".into(),
        engine_version: "0.7.0".into(),
        features: vec![
            "video_sequence_input".into(),
            "video_sequence_output".into(),
        ],
        model_formats: vec![".safetensors".into(), ".pth".into()],
        video_engines: Vec::new(),
    });
    lock(&state.capabilities).unwrap().devices = vec![
        crate::types::DeviceInfo {
            id: "mps".into(),
            name: "Apple GPU".into(),
            device_type: "mps".into(),
            ..Default::default()
        },
        crate::types::DeviceInfo {
            id: "cpu".into(),
            name: "CPU".into(),
            device_type: "cpu".into(),
            ..Default::default()
        },
    ];

    let mut options = input("video");
    options.media_ids = vec![media_id];
    options.model_id = models[0].clone();
    options.video_model_id = "frame_by_frame".into();
    options.video_container = "sequence".into();
    options.video_codec = "png16".into();
    options.video_bit_depth = 10;
    options.device = "mps".into();
    options.output_directory = out_dir.to_string_lossy().into_owned();

    c27_save_destinations::save_to(&state, "beside", &out_dir, "");
    start_jobs_checked(&state, options.clone()).unwrap();
    let queued = lock(&state.database)
        .unwrap()
        .next_queued_job()
        .unwrap()
        .unwrap();
    let queued_output = lock(&state.database)
        .unwrap()
        .requested_output(&queued.id)
        .unwrap()
        .unwrap();
    assert_eq!(Path::new(&queued_output).parent(), seq_dir.parent());
    let snapshot = serde_json::to_value(state.snapshot().unwrap()).unwrap();
    let folder = snapshot["media"]
        .as_array()
        .unwrap()
        .iter()
        .find(|item| item["path"] == encoded)
        .unwrap();
    assert_eq!(
        folder["beside_folder"].as_str(),
        Path::new(&queued_output).parent().and_then(Path::to_str)
    );
    assert_eq!(Path::new(&queued_output).extension().unwrap(), "frames");
    let mut dispatch: Value = serde_json::from_str(&queued.request_json).unwrap();
    assert!(dispatch["data"]["expected_output_dir_identity"].is_object());
    let mut scratch = crate::cancellation::Cancellation::default();
    scratch.prepare(&queued.id, &mut dispatch).unwrap();
    assert!(dispatch["data"]
        .get("expected_output_dir_identity")
        .is_none());
    fs::create_dir(&queued_output).unwrap();
    fs::write(Path::new(&queued_output).join("frame_0001.png"), b"result").unwrap();
    assert_eq!(fs::read_dir(&queued_output).unwrap().count(), 1);
    fs::remove_dir_all(&queued_output).unwrap();
    assert_eq!(
        Path::new(dispatch["data"]["temporary_directory"].as_str().unwrap()).parent(),
        seq_dir.parent()
    );
    scratch.finish().unwrap();
    {
        let db = lock(&state.database).unwrap();
        db.set_job_status(&queued.id, "running").unwrap();
        db.finish_job(&queued.id, "failed", "", "MPS out of memory")
            .unwrap();
    }
    retry_job_on_cpu_checked(&state, &queued.id).unwrap();
    let retried = lock(&state.database)
        .unwrap()
        .next_queued_job()
        .unwrap()
        .unwrap();
    let parsed: serde_json::Value = serde_json::from_str(&retried.request_json).unwrap();
    assert_eq!(parsed["data"]["device"], "cpu");
    assert_eq!(parsed["data"]["image_sequence"], true);

    {
        let db = lock(&state.database).unwrap();
        db.cancel_queued_jobs().unwrap();
    }
    let first = insert_image_sequence(&state, &seq_dir.join("frame_0001.png")).unwrap();
    let first_id = {
        let db = lock(&state.database).unwrap();
        db.update_media_probe(
            &first,
            "video",
            64,
            64,
            2,
            24.0,
            2.0 / 24.0,
            "prev",
            "",
            "",
            false,
            "progressive",
        )
        .unwrap();
        db.get_media_by_path(&first).unwrap().unwrap().id
    };
    options.media_ids = vec![first_id];
    start_jobs_checked(&state, options).unwrap();
    let dispatch = lock(&state.database)
        .unwrap()
        .next_queued_job()
        .unwrap()
        .unwrap();
    let request: Value = serde_json::from_str(&dispatch.request_json).unwrap();
    let output = Path::new(request["data"]["output_video_path"].as_str().unwrap());
    assert_eq!(output.parent(), seq_dir.parent());
    let snapshot = serde_json::to_value(state.snapshot().unwrap()).unwrap();
    let frame = snapshot["media"]
        .as_array()
        .unwrap()
        .iter()
        .find(|item| item["path"] == first)
        .unwrap();
    assert_eq!(
        frame["beside_folder"].as_str(),
        output.parent().and_then(Path::to_str)
    );
    fs::create_dir(output).unwrap();
    fs::write(output.join("frame_0001.png"), b"result").unwrap();
    assert_eq!(fs::read_dir(output).unwrap().count(), 1);
}

#[test]
fn hfs_empty_and_partially_dangling_folders_import_cleanly() {
    let directory = tempfile::tempdir().unwrap();
    let canonical_root = fs::canonicalize(directory.path()).unwrap();
    let state = AppState::from_paths(AppPaths::under(&canonical_root.join("app"))).unwrap();

    let empty_dir = canonical_root.join("empty_folder");
    fs::create_dir(&empty_dir).unwrap();
    state.grants.grant_media_folder(&empty_dir);
    let (probes, ids) = add_media_with_ids(
        &state,
        vec![empty_dir.to_string_lossy().into_owned()],
        false,
        false,
    )
    .unwrap();
    assert!(probes.is_empty() && ids.is_empty());

    #[cfg(unix)]
    {
        let mixed_dir = canonical_root.join("mixed_folder");
        fs::create_dir(&mixed_dir).unwrap();
        fs::write(mixed_dir.join("valid.png"), b"\x89PNG\r\n\x1a\n").unwrap();
        std::os::unix::fs::symlink(
            mixed_dir.join("gone_target.png"),
            mixed_dir.join("broken_link.png"),
        )
        .unwrap();
        state.grants.grant_media_folder(&mixed_dir);
        let (probes, ids) = add_media_with_ids(
            &state,
            vec![mixed_dir.to_string_lossy().into_owned()],
            false,
            false,
        )
        .unwrap();
        assert_eq!(probes.len(), 1);
        assert_eq!(ids.len(), 1);
    }
}

#[test]
fn hipc_remove_media_cannot_delete_external_files_via_id_traversal() {
    let directory = tempfile::tempdir().unwrap();
    let app_dir = directory.path().join("app");
    let external_dir = directory.path().join("outside");
    std::fs::create_dir_all(&app_dir).unwrap();
    std::fs::create_dir_all(&external_dir).unwrap();
    let state = AppState::from_paths(AppPaths::under(&app_dir)).unwrap();

    let victim_json = external_dir.join("victim.json");
    let victim_bin = external_dir.join("victim.bin");
    std::fs::write(&victim_json, b"{\"secret\":true}").unwrap();
    std::fs::write(&victim_bin, b"binary-data").unwrap();
    let settings_json = state.paths.next_root.join("settings.json");
    std::fs::write(&settings_json, b"{\"keep\":true}").unwrap();

    let victim_stem = external_dir.join("victim").to_string_lossy().into_owned();
    let _ = remove_media_checked(&state, &victim_stem);
    let _ = remove_media_checked(&state, "../settings");

    assert!(
        victim_json.exists(),
        "remove_media deleted external .json file via absolute id"
    );
    assert!(
        victim_bin.exists(),
        "remove_media deleted external .bin file via absolute id"
    );
    assert!(
        settings_json.exists(),
        "remove_media deleted settings.json via ../ traversal id"
    );
}

#[test]
fn hipc_hiding_menu_bar_unpauses_queue_so_queued_jobs_are_not_stranded() {
    let directory = tempfile::tempdir().unwrap();
    let state = AppState::from_paths(AppPaths::under(directory.path())).unwrap();
    crate::worker::set_queue_paused_locked(&state, true);
    assert!(state
        .worker
        .queue_paused
        .load(std::sync::atomic::Ordering::SeqCst));

    apply_preference(&state, "show_in_menu_bar", &json!(false)).unwrap();
    assert!(
        !state
            .worker
            .queue_paused
            .load(std::sync::atomic::Ordering::SeqCst),
        "disabling the menu bar icon must unpause the queue so jobs are not stranded"
    );
    assert!(!lock(&state.runtime).unwrap().queue_paused);
}

#[test]
fn empty_pattern_keeps_every_output_name_byte_for_byte() {
    let directory = tempfile::tempdir().unwrap();
    let date = "2026-12-08";

    let upscale = input("upscale");
    let mut video = input("video");
    video.video_container = "mp4".into();
    let mut frames = input("video");
    frames.video_container = "sequence".into();
    let mut section = video.clone();
    section.video_range = Some(crate::types::VideoRange {
        start_frame: 0,
        end_frame: 24,
    });
    let mut denoise = input("denoise");
    denoise.model_id.clear();
    denoise.step_stages = vec![crate::types::StepStageSelection {
        step: "remove_background".into(),
        params: None,
        mask_path: None,
        model_id: None,
    }];

    for (source, batch) in [
        ("/in/Cliffs.jpg", &upscale),
        ("/in/Cliffs.jpg", &denoise),
        ("/in/Clip.mov", &video),
        ("/in/Clip.mov", &frames),
    ] {
        let mut r1 = ReservedOutputs::default();
        let mut r2 = ReservedOutputs::default();
        assert_eq!(
            unique_output_path_with_pattern(directory.path(), source, batch, &mut r1, "", date),
            unique_output_path(directory.path(), source, batch, &mut r2),
        );
        assert_eq!(
            unique_output_path_with_pattern(directory.path(), source, batch, &mut r1, "", date),
            unique_output_path(directory.path(), source, batch, &mut r2),
        );
    }

    let mut r1 = ReservedOutputs::default();
    let mut r2 = ReservedOutputs::default();
    assert_eq!(
        section_output_path_with_pattern(
            directory.path(),
            "/in/Clip.mov",
            &section,
            &mut r1,
            "1a2b3c4d-0000",
            "",
            date,
        ),
        section_output_path(
            directory.path(),
            "/in/Clip.mov",
            &section,
            &mut r2,
            "1a2b3c4d-0000",
        ),
    );

    let edit_values = crate::name_pattern::PatternValues {
        task: "edit",
        scale: "",
        model: "qwen-edit-2511-q4-k-m",
        date,
        seed: "42",
    };
    let mut r_edit = ReservedOutputs::default();
    assert_eq!(
        edit_output_path_with_pattern(
            directory.path(),
            "/in/Cliffs.jpg",
            "1a2b3c4d-0000",
            "",
            &edit_values,
            &mut r_edit,
            Some(WINDOWS_PATH_LIMIT),
        ),
        edit_output_path(
            directory.path(),
            "/in/Cliffs.jpg",
            "1a2b3c4d-0000",
            Some(WINDOWS_PATH_LIMIT),
        ),
    );
}

#[test]
fn pattern_renders_every_part_across_tasks_and_frames_folders() {
    let directory = tempfile::tempdir().unwrap();
    let date = "2026-12-08";
    let pattern = "{name}_{task}_{scale}_{model}_{date}_{seed}";

    // Upscale with factor
    let mut upscale = input("upscale");
    upscale.model_id = "localsr_quick_x4_v1".into();
    let mut reserved = ReservedOutputs::default();
    let p1 = unique_output_path_with_pattern(
        directory.path(),
        "/in/Cliffs.jpg",
        &upscale,
        &mut reserved,
        pattern,
        date,
    );
    assert_eq!(
        p1.file_name().unwrap().to_str().unwrap(),
        "Cliffs_upscaled_4x_localsr-quick-x4-v1_2026-12-08.png"
    );
    let p2 = unique_output_path_with_pattern(
        directory.path(),
        "/in/Cliffs.jpg",
        &upscale,
        &mut reserved,
        pattern,
        date,
    );
    assert_eq!(
        p2.file_name().unwrap().to_str().unwrap(),
        "Cliffs_upscaled_4x_localsr-quick-x4-v1_2026-12-08_1.png"
    );

    // Upscale with target_size
    let mut sized = upscale.clone();
    sized.target_size = Some(crate::target_size::TargetSizeSetting {
        kind: "width".into(),
        pixels: 3000,
        width: 0.0,
        height: 0.0,
        unit: String::new(),
        ppi: None,
    });
    let sized_path = unique_output_path_with_pattern(
        directory.path(),
        "/in/Cliffs.jpg",
        &sized,
        &mut ReservedOutputs::default(),
        "{name}_{scale}",
        date,
    );
    assert_eq!(
        sized_path.file_name().unwrap().to_str().unwrap(),
        "Cliffs_w3000px.png"
    );

    // Kandinsky 1x enhances at same size (empty scale)
    let mut kandinsky = upscale.clone();
    kandinsky.model_id = "kandinsky_imagesr_2_bf16".into();
    kandinsky.output_scale = 1;
    let kandinsky_path = unique_output_path_with_pattern(
        directory.path(),
        "/in/Cliffs.jpg",
        &kandinsky,
        &mut ReservedOutputs::default(),
        "{name}_{task}_{scale}",
        date,
    );
    assert_eq!(
        kandinsky_path.file_name().unwrap().to_str().unwrap(),
        "Cliffs_enhanced.png"
    );

    // Restore cutout
    let mut cutout = input("denoise");
    cutout.model_id.clear();
    cutout.step_stages = vec![crate::types::StepStageSelection {
        step: "remove_background".into(),
        params: None,
        mask_path: None,
        model_id: None,
    }];
    let cutout_path = unique_output_path_with_pattern(
        directory.path(),
        "/in/Cliffs.jpg",
        &cutout,
        &mut ReservedOutputs::default(),
        "{name}_{task}_{scale}_{seed}",
        date,
    );
    assert_eq!(
        cutout_path.file_name().unwrap().to_str().unwrap(),
        "Cliffs_cutout.png"
    );

    // Video sequence (.frames) with section tag and slow-motion scale
    let mut frames = input("video");
    frames.video_container = "sequence".into();
    frames.video_slow_motion = true;
    frames.video_range = Some(crate::types::VideoRange {
        start_frame: 0,
        end_frame: 24,
    });
    let frames_path = section_output_path_with_pattern(
        directory.path(),
        "/in/Clip.mov",
        &frames,
        &mut ReservedOutputs::default(),
        "abcdef12-3456",
        "{name}_{task}_{scale}",
        date,
    );
    assert_eq!(
        frames_path.file_name().unwrap().to_str().unwrap(),
        "Clip_video_4x_slow_section_abcdef12.frames"
    );

    // Video restore & target resolution
    let mut temporal = input("video");
    temporal.video_model_id = "seedvr2_3b".into();
    temporal.video_target_resolution = 1080;
    let temporal_path = unique_output_path_with_pattern(
        directory.path(),
        "/in/Clip.mov",
        &temporal,
        &mut ReservedOutputs::default(),
        "{name}_{task}_{scale}_{model}",
        date,
    );
    assert_eq!(
        temporal_path.file_name().unwrap().to_str().unwrap(),
        "Clip_video_1080px_seedvr2-3b.mp4"
    );

    // Edit with counter
    let edit_values = crate::name_pattern::PatternValues {
        task: "edit",
        scale: "",
        model: "qwen-edit-2511-q4-k-m",
        date,
        seed: "42",
    };
    let mut edit_reserved = ReservedOutputs::default();
    let e1 = edit_output_path_with_pattern(
        directory.path(),
        "/in/Cliffs.jpg",
        "11111111-0000",
        pattern,
        &edit_values,
        &mut edit_reserved,
        None,
    );
    let e2 = edit_output_path_with_pattern(
        directory.path(),
        "/in/Cliffs.jpg",
        "22222222-0000",
        pattern,
        &edit_values,
        &mut edit_reserved,
        None,
    );
    assert_eq!(
        e1.file_name().unwrap().to_str().unwrap(),
        "Cliffs_edit_qwen-edit-2511-q4-k-m_2026-12-08_42.png"
    );
    assert_eq!(
        e2.file_name().unwrap().to_str().unwrap(),
        "Cliffs_edit_qwen-edit-2511-q4-k-m_2026-12-08_42_1.png"
    );
}

#[test]
fn pattern_with_name_by_model_appends_model_only_when_omitted() {
    let directory = tempfile::tempdir().unwrap();
    let mut trial = input("upscale");
    trial.model_id = "hat_s_x4".into();
    trial.name_by_model = true;

    let without_model = unique_output_path_with_pattern(
        directory.path(),
        "/in/Cliffs.jpg",
        &trial,
        &mut ReservedOutputs::default(),
        "{name}_{task}",
        "2026-12-08",
    );
    assert_eq!(
        without_model.file_name().unwrap().to_str().unwrap(),
        "Cliffs_upscaled_hat-s-x4.png"
    );

    let with_model = unique_output_path_with_pattern(
        directory.path(),
        "/in/Cliffs.jpg",
        &trial,
        &mut ReservedOutputs::default(),
        "{name}_{model}_{task}",
        "2026-12-08",
    );
    assert_eq!(
        with_model.file_name().unwrap().to_str().unwrap(),
        "Cliffs_hat-s-x4_upscaled.png"
    );
}

#[test]
fn pattern_respects_windows_path_limit_and_shortens_name_first() {
    let mut deep = String::from("C:\\Users\\hermes\\Pictures");
    while deep.len() < 150 {
        deep.push_str("\\Holiday");
    }
    let directory = PathBuf::from(deep);
    let source = format!("/in/{}.png", "a".repeat(200));
    let mut reserved = ReservedOutputs::default();
    let mut task = input("upscale");
    task.model_id = "localsr_quick_x4_v1".into();
    let owned_values = batch_pattern_owned_values(&task, "2026-12-08");
    let values = owned_values.as_ref();
    let segments = crate::name_pattern::parse_pattern("{date}_{name}_{model}").unwrap();
    let room = path_room(&directory, WINDOWS_PATH_LIMIT);
    let file_name = crate::name_pattern::render_fitted(
        &segments,
        &"a".repeat(200),
        &values,
        &crate::name_pattern::RenderOptions {
            model_id: &task.model_id,
            name_by_model: false,
            task: "upscale",
            suffix_after_base: ".png",
            room_units: Some(room),
            sanitize_reserved: true,
        },
    );
    let full = directory.join(file_name);
    assert!(path_units(&full) < WINDOWS_PATH_LIMIT, "{}", full.display());
    let leaf = full.file_name().unwrap().to_str().unwrap();
    assert!(leaf.starts_with("2026-12-08_"), "{leaf}");
    assert!(leaf.ends_with("_localsr-quick-x4-v1.png"), "{leaf}");

    // `check_output_room_with_pattern` refuses a folder too deep for a pattern without {name}.
    let cramped = PathBuf::from(format!("C:\\{}", "d".repeat(210)));
    assert!(check_output_room_with_pattern(
        &cramped,
        &task,
        &"x".repeat(40),
        "2026-12-08",
        Some(WINDOWS_PATH_LIMIT),
    )
    .is_err());

    // Empty pattern stays untouched.
    let auto_path = unique_output_path_within(
        &directory,
        &source,
        &task,
        &mut reserved,
        Some(WINDOWS_PATH_LIMIT),
    );
    assert!(path_units(&auto_path) < WINDOWS_PATH_LIMIT);
}

#[test]
fn check_output_room_with_pattern_accounts_for_video_section_job_tag() {
    let mut section = input("video");
    section.video_container = "mp4".into();
    section.video_range = Some(crate::types::VideoRange {
        start_frame: 0,
        end_frame: 120,
    });

    // Pattern without `{name}`: room_check_ending_units + 4 must exceed ENGINE_PATH_BELOW_FOLDER (80)
    // and include the 9-char `_<job id>` tag.
    // `"a".repeat(70)` (70) + `"_section"` (8) + `".mp4"` (4) = 82 (+ 4 = 86 without tag;
    // with the 9-char `_<job id>` tag = 95).
    let nameless = "a".repeat(70);
    let tight_nameless = PathBuf::from(format!("C:\\{}", "d".repeat(165)));
    assert_eq!(path_room(&tight_nameless, WINDOWS_PATH_LIMIT), 90);
    assert!(
        check_output_room_with_pattern(
            &tight_nameless,
            &section,
            &nameless,
            "2026-12-08",
            Some(WINDOWS_PATH_LIMIT),
        )
        .is_err(),
        "nameless pattern must reserve room for the 9-char video section job tag"
    );
    let roomy_nameless = PathBuf::from(format!("C:\\{}", "d".repeat(160)));
    assert_eq!(path_room(&roomy_nameless, WINDOWS_PATH_LIMIT), 95);
    assert!(check_output_room_with_pattern(
        &roomy_nameless,
        &section,
        &nameless,
        "2026-12-08",
        Some(WINDOWS_PATH_LIMIT),
    )
    .is_ok());

    // Pattern with `{name}`: `{name}_` + 56 chars + `_section.mp4` (12) = 69 (+ 16 MIN_STEM + 4 = 89
    // without tag; with 9-char tag = 98).
    let with_name = format!("{{name}}_{}", "m".repeat(56));
    let tight_named = PathBuf::from(format!("C:\\{}", "d".repeat(162)));
    assert_eq!(path_room(&tight_named, WINDOWS_PATH_LIMIT), 93);
    assert!(
        check_output_room_with_pattern(
            &tight_named,
            &section,
            &with_name,
            "2026-12-08",
            Some(WINDOWS_PATH_LIMIT),
        )
        .is_err(),
        "named pattern must reserve room for the 9-char video section job tag"
    );
    let roomy_named = PathBuf::from(format!("C:\\{}", "d".repeat(157)));
    assert_eq!(path_room(&roomy_named, WINDOWS_PATH_LIMIT), 98);
    assert!(check_output_room_with_pattern(
        &roomy_named,
        &section,
        &with_name,
        "2026-12-08",
        Some(WINDOWS_PATH_LIMIT),
    )
    .is_ok());
}

#[test]
fn preview_output_name_renders_and_refuses_invalid_patterns() {
    let directory = tempfile::tempdir().unwrap();
    let state = AppState::from_paths(AppPaths::under(directory.path())).unwrap();
    let photo_path = directory.path().join("Cliffs.jpg");
    std::fs::write(&photo_path, b"not-used").unwrap();
    let media_id = "media-cliffs";
    {
        let db = lock(&state.database).unwrap();
        db.insert_media(
            media_id,
            photo_path.to_str().unwrap(),
            "Cliffs.jpg",
            "image",
        )
        .unwrap();
    }

    // Stand-in Photo when media_id is None, and real Cliffs when media_id is Some.
    {
        let mut settings = lock(&state.settings).unwrap();
        settings.task = "upscale".into();
        settings.output_scale = 4;
        settings.output_format = "png".into();
        settings.selected_model_id = "localsr_quick_x4_v1".into();
    }
    assert_eq!(
        preview_output_name_with_date(&state, "", None, "2026-12-08", None)
            .unwrap()
            .name,
        "Photo_upscaled_4x.png"
    );
    assert_eq!(
        preview_output_name_with_date(&state, "", Some(media_id), "2026-12-08", None)
            .unwrap()
            .name,
        "Cliffs_upscaled_4x.png"
    );
    assert_eq!(
        preview_output_name_with_date(
            &state,
            "{name}_{scale}_{model}_{date}",
            Some(media_id),
            "2026-12-08",
            None,
        )
        .unwrap()
        .name,
        "Cliffs_4x_localsr-quick-x4-v1_2026-12-08.png"
    );

    // Edit preview: automatic has ellipsis, pattern expands seed.
    {
        let mut settings = lock(&state.settings).unwrap();
        settings.task = "edit".into();
        settings.edit_model_id = "qwen_edit_2511_q4_k_m".into();
        settings.edit_seed = 42;
    }
    assert_eq!(
        preview_output_name_with_date(&state, "", Some(media_id), "2026-12-08", None)
            .unwrap()
            .name,
        "Cliffs_localsr_edit_\u{2026}.png"
    );
    assert_eq!(
        preview_output_name_with_date(
            &state,
            "{name}_{task}_{seed}",
            Some(media_id),
            "2026-12-08",
            None,
        )
        .unwrap()
        .name,
        "Cliffs_edit_42.png"
    );

    // Refusals
    assert_eq!(
        preview_output_name_with_date(&state, "{name}_{feature}/{date}", None, "2026-12-08", None)
            .unwrap_err()
            .to_string(),
        "A file name can't contain /"
    );
    assert_eq!(
        preview_output_name_with_date(&state, "{name}_{feature}", None, "2026-12-08", None)
            .unwrap_err()
            .to_string(),
        "{feature} is not a part."
    );
    assert_eq!(
        preview_output_name_with_date(&state, "{name", None, "2026-12-08", None)
            .unwrap_err()
            .to_string(),
        "A part needs both braces, like {name}."
    );
    assert_eq!(
        preview_output_name_with_date(&state, "{name}.", None, "2026-12-08", None)
            .unwrap_err()
            .to_string(),
        "A name can't end with a dot or a space."
    );
    assert_eq!(
        preview_output_name_with_date(&state, "CON", None, "2026-12-08", None)
            .unwrap_err()
            .to_string(),
        "CON is a reserved name on Windows."
    );
    assert_eq!(
        preview_output_name_with_date(&state, &"a".repeat(252), None, "2026-12-08", None)
            .unwrap_err()
            .to_string(),
        "This name is too long."
    );

    // save_settings_checked refuses invalid patterns and stores valid ones.
    let invalid = UiSettings {
        output_name_pattern: "{name}/bad".into(),
        ..UiSettings::default()
    };
    assert!(save_settings_checked(&state, invalid).is_err());
    assert!(lock(&state.settings)
        .unwrap()
        .output_name_pattern
        .is_empty());

    let valid = UiSettings {
        output_name_pattern: "{name}_{date}".into(),
        ..UiSettings::default()
    };
    save_settings_checked(&state, valid).unwrap();
    assert_eq!(
        lock(&state.settings).unwrap().output_name_pattern,
        "{name}_{date}"
    );
}

#[test]
fn save_result_as_copies_authorized_file_adds_missing_extension_and_remembers_copy() {
    let directory = tempfile::tempdir().unwrap();
    let root = fs::canonicalize(directory.path()).unwrap();
    let state = AppState::from_paths(crate::paths::AppPaths::under(&root.join("app"))).unwrap();
    let output_dir = root.join("outputs");
    let copy_dir = root.join("copies");
    fs::create_dir_all(&output_dir).unwrap();
    fs::create_dir_all(&copy_dir).unwrap();
    let result_path = output_dir.join("Cliffs_upscaled_4x.png");
    fs::write(&result_path, b"png-bytes").unwrap();
    lock(&state.runtime).unwrap().last_output_path = result_path.to_string_lossy().into_owned();

    let source = authorize_result_for_copy(&state, &result_path.to_string_lossy()).unwrap();
    let saved = save_result_copy(&state, &source, copy_dir.join("Cliffs at dusk")).unwrap();
    assert_eq!(saved.name, "Cliffs at dusk.png");
    let copied_path = copy_dir.join("Cliffs at dusk.png");
    assert_eq!(fs::read(&copied_path).unwrap(), b"png-bytes");
    assert_eq!(fs::read(&result_path).unwrap(), b"png-bytes");
    assert_eq!(reveal_saved_copy_target(&state).unwrap(), copy_dir);

    // Dotted stems without the result extension still keep the stem and append the extension.
    let dotted = save_result_copy(&state, &source, copy_dir.join("Cliffs 1.2")).unwrap();
    assert_eq!(dotted.name, "Cliffs 1.2.png");
    assert!(copy_dir.join("Cliffs 1.2.png").is_file());

    // A name typed without the ending must not replace the file that has it: the system panel
    // only asked about the typed name.
    let kept = copy_dir.join("Kept.png");
    fs::write(&kept, b"theirs").unwrap();
    assert_eq!(
        save_result_copy(&state, &source, copy_dir.join("Kept"))
            .unwrap_err()
            .to_string(),
        "Kept.png is already there. Choose another name."
    );
    assert_eq!(fs::read(&kept).unwrap(), b"theirs");
    let dotted_kept = copy_dir.join("Kept.v2.png");
    fs::write(&dotted_kept, b"theirs too").unwrap();
    assert!(save_result_copy(&state, &source, copy_dir.join("Kept.v2")).is_err());
    assert_eq!(fs::read(&dotted_kept).unwrap(), b"theirs too");
    assert!(save_result_copy(&state, &source, copy_dir.join("Kept.")).is_err());
    assert_eq!(fs::read(&kept).unwrap(), b"theirs");
    assert!(
        fs::read_dir(&copy_dir).unwrap().all(|entry| !entry
            .unwrap()
            .file_name()
            .to_string_lossy()
            .ends_with(".tmp")),
        "a refused copy leaves no temporary file"
    );

    // Matching extensions (any case) are kept without doubling, and existing non-result files can be replaced.
    let existing = copy_dir.join("Replace.PNG");
    fs::write(&existing, b"old").unwrap();
    let replaced = save_result_copy(&state, &source, existing.clone()).unwrap();
    assert_eq!(replaced.name, "Replace.PNG");
    assert_eq!(fs::read(&existing).unwrap(), b"png-bytes");

    // If the saved copy is removed later, reveal_saved_copy_target reports it clearly.
    fs::remove_file(&existing).unwrap();
    assert_eq!(
        reveal_saved_copy_target(&state).unwrap_err().to_string(),
        "The saved copy is no longer where it was saved."
    );
}

#[test]
fn save_result_copy_does_not_replace_file_created_during_copy_when_extension_added() {
    let directory = tempfile::tempdir().unwrap();
    let root = fs::canonicalize(directory.path()).unwrap();
    let state = AppState::from_paths(crate::paths::AppPaths::under(&root.join("app"))).unwrap();
    let output_dir = root.join("outputs");
    let copy_dir = root.join("copies");
    fs::create_dir_all(&output_dir).unwrap();
    fs::create_dir_all(&copy_dir).unwrap();
    let result_path = output_dir.join("Cliffs_upscaled_4x.png");
    fs::write(&result_path, b"new-copy-bytes").unwrap();
    lock(&state.runtime).unwrap().last_output_path = result_path.to_string_lossy().into_owned();

    let source = authorize_result_for_copy(&state, &result_path.to_string_lossy()).unwrap();
    let raced = copy_dir.join("Raced.png");
    assert!(!raced.exists());
    BEFORE_SAVE_COPY_PUBLISH.with(|cell| {
        cell.set(Some(Box::new(|dest: &Path| {
            fs::write(dest, b"created-during-copy").unwrap();
        })));
    });
    let err = save_result_copy(&state, &source, copy_dir.join("Raced"))
        .expect_err("destination created between pre-check and publish must not be overwritten");
    assert_eq!(
        err.to_string(),
        "Raced.png is already there. Choose another name."
    );
    assert_eq!(fs::read(&raced).unwrap(), b"created-during-copy");
    assert!(
        fs::read_dir(&copy_dir).unwrap().all(|entry| !entry
            .unwrap()
            .file_name()
            .to_string_lossy()
            .ends_with(".tmp")),
        "a refused copy leaves no temporary file"
    );
}

#[test]
fn save_result_as_refuses_unauthorized_missing_sequence_and_self_paths() {
    let directory = tempfile::tempdir().unwrap();
    let root = fs::canonicalize(directory.path()).unwrap();
    let state = AppState::from_paths(crate::paths::AppPaths::under(&root.join("app"))).unwrap();

    // Nothing saved yet.
    assert!(reveal_saved_copy_target(&state).is_err());

    // Unauthorized file is refused.
    let outsider = root.join("private.png");
    fs::write(&outsider, b"secret").unwrap();
    assert_eq!(
        authorize_result_for_copy(&state, &outsider.to_string_lossy())
            .unwrap_err()
            .to_string(),
        "output path was not authorized"
    );

    // Recorded output that was deleted reports the user-facing missing message.
    let missing = root.join("gone.png");
    {
        let database = lock(&state.database).unwrap();
        database
            .insert_media("m", "/in/photo.png", "photo.png", "image")
            .unwrap();
        database.insert_job("j1", "m", "{}").unwrap();
        database
            .finish_job("j1", "completed", &missing.to_string_lossy(), "")
            .unwrap();
    }
    assert_eq!(
        authorize_result_for_copy(&state, &missing.to_string_lossy())
            .unwrap_err()
            .to_string(),
        "The result is no longer where it was saved."
    );

    // Image-sequence folders are refused.
    let sequence = root.join("clip.frames");
    fs::create_dir_all(&sequence).unwrap();
    lock(&state.runtime).unwrap().last_output_path = sequence.to_string_lossy().into_owned();
    assert!(authorize_result_for_copy(&state, &sequence.to_string_lossy()).is_err());

    // Saving over the result itself (directly or via '..') is refused.
    let output_dir = root.join("out");
    fs::create_dir_all(&output_dir).unwrap();
    let result_path = output_dir.join("Cliffs.png");
    fs::write(&result_path, b"data").unwrap();
    lock(&state.runtime).unwrap().last_output_path = result_path.to_string_lossy().into_owned();
    let source = authorize_result_for_copy(&state, &result_path.to_string_lossy()).unwrap();

    assert_eq!(
        save_result_copy(&state, &source, result_path.clone())
            .unwrap_err()
            .to_string(),
        "That is the result itself. Choose another name or folder."
    );
    let via_parent = output_dir.join("sub").join("..").join("Cliffs.png");
    fs::create_dir_all(output_dir.join("sub")).unwrap();
    assert_eq!(
        save_result_copy(&state, &source, via_parent)
            .unwrap_err()
            .to_string(),
        "That is the result itself. Choose another name or folder."
    );

    // A missing destination folder is named (A2-13).
    let missing_folder = root.join("no-such-folder").join("copy.png");
    assert_eq!(
        save_result_copy(&state, &source, missing_folder)
            .unwrap_err()
            .to_string(),
        format!(
            "The folder \"{}\" could not be found (it may have been moved, renamed or ejected).",
            root.join("no-such-folder").display()
        )
    );

    // Disk-full errors map to the room sentence.
    assert_eq!(
        map_save_copy_io_error(
            std::io::Error::from(std::io::ErrorKind::StorageFull),
            &source,
            &root
        )
        .to_string(),
        "There is not enough room on that disk."
    );
    // A read-only disk says so, with the folder, not "may not write" (A2-13).
    assert_eq!(
        map_save_copy_io_error(
            std::io::Error::from(std::io::ErrorKind::ReadOnlyFilesystem),
            &source,
            Path::new("/media/readonly-out")
        )
        .to_string(),
        "LocalSR cannot write in \"/media/readonly-out\" because that disk is read-only. Choose another folder."
    );
}

#[cfg(unix)]
#[test]
fn save_result_as_refuses_symlink_to_result_itself() {
    let directory = tempfile::tempdir().unwrap();
    let root = fs::canonicalize(directory.path()).unwrap();
    let state = AppState::from_paths(crate::paths::AppPaths::under(&root.join("app"))).unwrap();
    let result_path = root.join("Cliffs.png");
    fs::write(&result_path, b"data").unwrap();
    lock(&state.runtime).unwrap().last_output_path = result_path.to_string_lossy().into_owned();
    let source = authorize_result_for_copy(&state, &result_path.to_string_lossy()).unwrap();

    let link_path = root.join("alias.png");
    std::os::unix::fs::symlink(&result_path, &link_path).unwrap();
    assert_eq!(
        save_result_copy(&state, &source, link_path)
            .unwrap_err()
            .to_string(),
        "That is the result itself. Choose another name or folder."
    );
}

#[test]
fn edit_references_add_probe_remove_start_refusals_and_estimate() {
    let dir = tempfile::tempdir().unwrap();
    let state = Arc::new(edit_batches::edit_state(dir.path()));
    lock(&state.engine)
        .unwrap()
        .as_mut()
        .unwrap()
        .features
        .push(EDIT_REFERENCES_FEATURE.into());

    let ref_dir = dir.path().join("refs");
    fs::create_dir_all(&ref_dir).unwrap();
    let sky = ref_dir.join("Evening sky.jpg");
    let jacket = ref_dir.join("Jacket.png");
    let lamp = ref_dir.join("Lamp.jpg");
    let extra = ref_dir.join("Extra.png");
    let bad_txt = ref_dir.join("notes.txt");
    let video = ref_dir.join("clip.mp4");
    for file in [&sky, &jacket, &lamp, &extra, &bad_txt, &video] {
        fs::write(file, b"bytes").unwrap();
    }
    state
        .grants
        .grant_media_files(&[&sky, &jacket, &lamp, &extra, &bad_txt, &video]);

    // Unsupported extension and direct video are refused just like add_media.
    assert!(add_edit_references_checked(&state, vec![bad_txt.to_string_lossy().into()]).is_err());
    assert!(add_edit_references_checked(&state, vec![video.to_string_lossy().into()]).is_err());

    // Dropping 4 photos when catalog max is 3 adds 3 and skips 1; re-adding skips duplicates.
    let (res, to_probe) = add_edit_references_checked(
        &state,
        vec![
            sky.to_string_lossy().into(),
            jacket.to_string_lossy().into(),
            lamp.to_string_lossy().into(),
            extra.to_string_lossy().into(),
        ],
    )
    .unwrap();
    assert_eq!(
        res,
        AddEditReferencesResult {
            added: 3,
            skipped: 1
        }
    );
    assert_eq!(to_probe.len(), 3);
    let (dup_res, dup_probe) =
        add_edit_references_checked(&state, vec![sky.to_string_lossy().into()]).unwrap();
    assert_eq!(
        dup_res,
        AddEditReferencesResult {
            added: 0,
            skipped: 1
        }
    );
    assert!(dup_probe.is_empty());

    let ids: Vec<String> = state
        .snapshot()
        .unwrap()
        .edit
        .references
        .iter()
        .map(|r| r.id.clone())
        .collect();
    assert_eq!(ids.len(), 3);

    // Pending reference blocks start with the exact spec sentence.
    let mut input = edit_batches::edit_input(&["a"]);
    input.reference_ids = vec![ids[0].clone()];
    let err = start_edit_checked(&state, input.clone())
        .unwrap_err()
        .to_string();
    assert_eq!(err, "A reference is still loading.");

    // Probe failure marks the reference failed and blocks start.
    crate::worker::apply_job_envelope(
        &state,
        &crate::types::WorkerEnvelope {
            message_type: "media_probe_failed".into(),
            data: json!({"media_path": to_probe[0], "error_message": "Corrupt header"}),
        },
    )
    .unwrap();
    let snap = state.snapshot().unwrap();
    assert_eq!(snap.edit.references[0].status, "failed");
    assert_eq!(snap.edit.references[0].error, "Corrupt header");
    let err = start_edit_checked(&state, input.clone())
        .unwrap_err()
        .to_string();
    assert_eq!(err, "Image 2 could not be read. Remove it first.");

    // Probe success sets dimensions, preview, and ready status.
    for path in &to_probe {
        crate::worker::apply_job_envelope(
            &state,
            &crate::types::WorkerEnvelope {
                message_type: "media_info".into(),
                data: json!({
                    "media_path": path,
                    "media_kind": "image",
                    "width": 1500,
                    "height": 1000,
                    "frame_count": 1,
                    "fps": 0.0,
                    "duration_seconds": 0.0,
                    "jpeg_base64": "",
                    "hdr_format": "",
                    "audio_warning": "",
                    "has_audio": false,
                    "field_order": ""
                }),
            },
        )
        .unwrap();
    }
    let snap = state.snapshot().unwrap();
    assert!(snap
        .edit
        .references
        .iter()
        .all(|r| r.status == "ready" && r.width == 1500));

    // More than Qwen's 2 references is refused with the exact sentence.
    input.reference_ids = ids.clone();
    let err = start_edit_checked(&state, input.clone())
        .unwrap_err()
        .to_string();
    assert_eq!(err, "This model takes 2 references. Remove one first.");
    assert!(estimate_edit_checked(&state, &input).is_err());

    // Mage-Flow takes no references.
    let mage = crate::editing::catalog_in(&state.model_root())
        .unwrap()
        .into_iter()
        .find(|m| m.family == "mage-flow-edit-turbo")
        .unwrap();
    let folder = state.paths.model_root.join(&mage.family);
    fs::create_dir_all(&folder).unwrap();
    for f in &mage.files {
        fs::File::create(folder.join(&f.filename))
            .unwrap()
            .set_sparse_len(f.size_bytes)
            .unwrap();
    }
    input.model_id = mage.model_id;
    input.reference_ids = vec![ids[0].clone()];
    let err = start_edit_checked(&state, input.clone())
        .unwrap_err()
        .to_string();
    assert_eq!(err, "This model takes no references. Remove them first.");

    // Missing reference file on disk produces the exact sentence with filename.
    input.model_id = "qwen_edit_2511_q2_k".into();
    input.reference_ids = vec![ids[0].clone(), ids[1].clone()];
    fs::remove_file(&sky).unwrap();
    let err = start_edit_checked(&state, input.clone())
        .unwrap_err()
        .to_string();
    assert_eq!(
        err,
        "Evening sky.jpg is no longer where it was. Remove it or add it again."
    );

    // Removing the missing reference allows start with remaining references in order, and
    // queues reference_paths in order; estimate_edit counts reference count.
    remove_edit_references_checked(&state, &[ids[0].clone()]).unwrap();
    assert_eq!(state.snapshot().unwrap().edit.references.len(), 2);
    input.reference_ids = vec![ids[2].clone(), ids[1].clone()];
    start_edit_checked(&state, input.clone()).unwrap();
    let job = lock(&state.database)
        .unwrap()
        .next_queued_job()
        .unwrap()
        .unwrap();
    let wire: Value = serde_json::from_str(&job.request_json).unwrap();
    let sent_refs = wire["data"]["reference_paths"].as_array().unwrap();
    assert_eq!(sent_refs.len(), 2);
    // The edit names copies made when it was queued (EQ H-3), in order, with the same content.
    let copy = |index: usize| PathBuf::from(sent_refs[index].as_str().unwrap());
    assert!(copy(0).starts_with(crate::reference_copies::copies_root(&state.paths.next_root)));
    assert_eq!(fs::read(copy(0)).unwrap(), fs::read(&lamp).unwrap());
    assert!(copy(0).to_string_lossy().ends_with(".jpg"));
    assert_eq!(fs::read(copy(1)).unwrap(), fs::read(&jacket).unwrap());
    assert!(copy(1).to_string_lossy().ends_with(".png"));
}

#[test]
fn save_as_panel_starts_in_the_last_copy_folder_then_the_result_folder() {
    let directory = tempfile::tempdir().unwrap();
    let root = fs::canonicalize(directory.path()).unwrap();
    let output_dir = root.join("outputs");
    let copy_dir = root.join("copies");
    fs::create_dir_all(&output_dir).unwrap();
    fs::create_dir_all(&copy_dir).unwrap();
    let result = output_dir.join("Cliffs_upscaled_4x.png");

    // No copy saved yet: the result's own folder, never the working folder (an AppImage's is read-only).
    assert_eq!(
        save_as_start_folder(None, &result),
        Some(output_dir.clone())
    );
    // After a copy: the folder it went to.
    let copy = copy_dir.join("Cliffs at dusk.png");
    assert_eq!(
        save_as_start_folder(Some(&copy), &result),
        Some(copy_dir.clone())
    );
    // That folder is gone: back to the result's.
    fs::remove_dir_all(&copy_dir).unwrap();
    assert_eq!(save_as_start_folder(Some(&copy), &result), Some(output_dir));
}

#[test]
fn benchmark_export_panel_starts_in_output_folder_then_default_then_home() {
    let directory = tempfile::tempdir().unwrap();
    let root = fs::canonicalize(directory.path()).unwrap();
    let configured_dir = root.join("configured");
    let default_dir = root.join("default");
    let home_dir = root.join("home");
    fs::create_dir_all(&configured_dir).unwrap();
    fs::create_dir_all(&default_dir).unwrap();
    fs::create_dir_all(&home_dir).unwrap();

    // Uses configured output folder when local, absolute, and present.
    assert_eq!(
        benchmark_export_start_folder(
            &configured_dir.to_string_lossy(),
            &default_dir,
            Some(&home_dir),
        ),
        Some(configured_dir.clone())
    );
    // Relative or missing configured folder falls back to default output folder.
    assert_eq!(
        benchmark_export_start_folder("relative/path", &default_dir, Some(&home_dir)),
        Some(default_dir.clone())
    );
    fs::remove_dir_all(&configured_dir).unwrap();
    assert_eq!(
        benchmark_export_start_folder(
            &configured_dir.to_string_lossy(),
            &default_dir,
            Some(&home_dir),
        ),
        Some(default_dir.clone())
    );
    // When default output folder does not exist yet, falls back to home directory.
    fs::remove_dir_all(&default_dir).unwrap();
    assert_eq!(
        benchmark_export_start_folder("", &default_dir, Some(&home_dir)),
        Some(home_dir)
    );
}

#[test]
fn coming_soon_models_are_refused_for_settings_recipes_trials_imports_and_jobs() {
    let dir = tempfile::tempdir().unwrap();
    let paths = AppPaths::under(dir.path());
    let state = AppState::from_paths(paths).unwrap();
    {
        let mut guard = lock(&state.catalog).unwrap();
        let span = guard
            .models
            .iter_mut()
            .find(|m| m.model_id == "span_photo_x4")
            .unwrap();
        span.installed = true;
        span.installed_path = Some("/models/span_photo_x4.pth".into());
    }
    let catalog = lock(&state.catalog).unwrap().clone();
    let job_input = |model_id: &str| StartBatchInput {
        media_ids: vec!["media".into()],
        model_id: model_id.into(),
        ..input("upscale")
    };
    let stand_in_upscaler = catalog
        .models
        .iter()
        .find(|m| m.is_coming_soon() && m.native_scale > 1)
        .unwrap()
        .clone();
    let stand_in_fix = catalog
        .models
        .iter()
        .find(|m| m.is_coming_soon() && m.fixes.iter().any(|f| f == "colour"))
        .unwrap()
        .clone();
    let stand_in_face = catalog
        .models
        .iter()
        .find(|m| m.is_coming_soon() && m.purposes.iter().any(|p| p == "face_recovery"))
        .unwrap()
        .clone();
    let stand_in_video = catalog
        .video_models
        .iter()
        .find(|m| m.is_coming_soon())
        .unwrap()
        .clone();

    let expected = |name: &str| format!("{name} is coming soon and can't be used yet.");

    // Choosing a coming-soon model in settings is refused.
    let bad_settings = UiSettings {
        selected_model_id: stand_in_upscaler.model_id.clone(),
        ..Default::default()
    };
    assert_eq!(
        save_settings_checked(&state, bad_settings)
            .unwrap_err()
            .to_string(),
        expected(&stand_in_upscaler.name)
    );

    let bad_video_settings = UiSettings {
        selected_video_model_id: stand_in_video.model_id.clone(),
        ..Default::default()
    };
    assert_eq!(
        save_settings_checked(&state, bad_video_settings)
            .unwrap_err()
            .to_string(),
        expected(&stand_in_video.name)
    );

    let mut bad_pin_settings = UiSettings::default();
    bad_pin_settings.preset_pins.insert(
        "upscale/photo/best".into(),
        stand_in_upscaler.model_id.clone(),
    );
    assert_eq!(
        save_settings_checked(&state, bad_pin_settings)
            .unwrap_err()
            .to_string(),
        expected(&stand_in_upscaler.name)
    );

    // Saving a recipe naming a coming-soon model is refused.
    let mut bad_recipe: Recipe = serde_json::from_value(serde_json::json!({
        "id": "soon-recipe",
        "name": "Soon",
        "task": "upscale",
        "model_id": stand_in_upscaler.model_id,
        "output_scale": 4,
        "tile_size": 256,
        "halo": 8,
        "precision": "auto",
        "safe_memory": false,
        "output_format": "png"
    }))
    .unwrap();
    assert_eq!(
        save_recipe_checked(&state, bad_recipe.clone())
            .unwrap_err()
            .to_string(),
        expected(&stand_in_upscaler.name)
    );
    bad_recipe.model_id = "span_photo_x4".into();
    bad_recipe.video_model_id = stand_in_video.model_id.clone();
    assert_eq!(
        save_recipe_checked(&state, bad_recipe)
            .unwrap_err()
            .to_string(),
        expected(&stand_in_video.name)
    );

    // Importing a checkpoint for a coming-soon catalog entry is refused.
    let dummy_file = dir.path().join("standin.safetensors");
    fs::write(&dummy_file, b"weights").unwrap();
    assert_eq!(
        import_catalog_model_checked(
            &state,
            &stand_in_upscaler.model_id,
            &dummy_file.to_string_lossy(),
            true,
        )
        .unwrap_err()
        .to_string(),
        expected(&stand_in_upscaler.name)
    );

    // Running a job (upscale, fix stage, step stage, temporal video) naming a stand-in is refused.
    let photo_job = job_input(&stand_in_upscaler.model_id);
    assert_eq!(
        resolve_model_selection(&state, &photo_job)
            .err()
            .unwrap()
            .to_string(),
        expected(&stand_in_upscaler.name)
    );

    let mut fix_job = job_input("span_photo_x4");
    fix_job.fix_stages = vec![crate::types::FixStageSelection {
        fix: "colour".into(),
        model_id: stand_in_fix.model_id.clone(),
        params: None,
        mask_path: None,
    }];
    assert_eq!(
        resolve_model_selection(&state, &fix_job)
            .err()
            .unwrap()
            .to_string(),
        expected(&stand_in_fix.name)
    );

    let mut step_job = job_input("span_photo_x4");
    step_job.step_stages = vec![crate::types::StepStageSelection {
        step: "faces".into(),
        model_id: Some(stand_in_face.model_id.clone()),
        params: None,
        mask_path: None,
    }];
    assert_eq!(
        resolve_model_selection(&state, &step_job)
            .err()
            .unwrap()
            .to_string(),
        expected(&stand_in_face.name)
    );

    let mut video_job = job_input("");
    video_job.task = "video".into();
    video_job.video_model_id = stand_in_video.model_id.clone();
    video_job.output_scale = 2;
    assert_eq!(
        resolve_model_selection(&state, &video_job)
            .err()
            .unwrap()
            .to_string(),
        expected(&stand_in_video.name)
    );

    // Benchmark preset candidates never include coming-soon models.
    assert!(!benchmark_preset_candidates(&catalog.models)
        .iter()
        .any(|(_, model)| model.is_coming_soon()));
}

/// A state with one upscaler selected for an MPS job on the Neural Engine, an engine that
/// prepares, a computer that reports the CPU and the GPU, and the worker's messages.
fn prepare_state(directory: &Path) -> (AppState, Vec<String>, std::sync::mpsc::Receiver<String>) {
    let (state, ids) = trial_state(directory, 1, upscaler);
    {
        let mut settings = lock(&state.settings).unwrap();
        settings.task = "upscale".into();
        settings.selected_model_id = ids[0].clone();
        settings.device_id = "mps".into();
        settings.neural_engine = true;
    }
    {
        let mut capabilities = lock(&state.capabilities).unwrap();
        capabilities.system_ram_total = 32 << 30;
        capabilities.devices = vec![
            crate::types::DeviceInfo {
                id: "mps".into(),
                name: "Apple GPU".into(),
                device_type: "mps".into(),
                free_memory: 24 << 30,
                ..Default::default()
            },
            crate::types::DeviceInfo {
                id: "cpu".into(),
                name: "CPU".into(),
                device_type: "cpu".into(),
                ..Default::default()
            },
        ];
    }
    *lock(&state.engine).unwrap() = Some(crate::types::EngineInfo {
        protocol_version: 1,
        minimum_protocol_version: 1,
        engine_id: "test".into(),
        engine_version: "0".into(),
        features: vec!["model_prepare".into()],
        model_formats: vec![".safetensors".into(), ".pth".into()],
        video_engines: Vec::new(),
    });
    let (sender, receiver) = std::sync::mpsc::channel::<String>();
    *lock(&state.worker.sender).unwrap() = Some(sender);
    (state, ids, receiver)
}

/// The job Start sends for the current settings, as it builds it.
fn started_photo_job(state: &AppState) -> Value {
    let settings = lock(&state.settings).unwrap().clone();
    let mut input = preview_batch_input(state, &settings, None, "upscale").unwrap();
    input.media_ids = vec!["media".into()];
    prepare_start_input(state, &mut input, StartScope::Patch).unwrap();
    let selection = resolve_model_selection(state, &input).unwrap();
    apply_effective_tile_size(state, &mut input, &selection).unwrap();
    let engine = lock(&state.engine).unwrap().clone();
    build_job_message_for_engine(
        "job",
        &plain_image("/in/photo.png"),
        Path::new("/out/photo.png"),
        Path::new("/work"),
        &input,
        &selection,
        engine.as_ref(),
    )
    .unwrap()["data"]
        .clone()
}

/// The prepare names what that job loads, field by field.
fn assert_prepares_the_started_job(state: &AppState) {
    let request = prepare_request(state).unwrap().expect("a model to prepare");
    assert_eq!(request["type"], "prepare_request");
    let job = started_photo_job(state);
    for field in [
        "model_path",
        "device",
        "precision",
        "tile_size",
        "halo",
        "neural_engine",
    ] {
        assert_eq!(request["data"][field], job[field], "{field}");
    }
    assert_eq!(
        request["data"]["approved_checkpoint_sha256"],
        job.get("approved_checkpoint_sha256")
            .cloned()
            .unwrap_or(Value::Null)
    );
}

#[test]
fn an_idle_engine_is_asked_once_to_prepare_the_next_photo_jobs_model() {
    let directory = tempfile::tempdir().unwrap();
    let (state, _ids, receiver) = prepare_state(directory.path());
    let sent = || receiver.try_iter().collect::<Vec<_>>();
    // An engine without the feature is not asked.
    lock(&state.engine)
        .unwrap()
        .as_mut()
        .unwrap()
        .features
        .clear();
    prepare_next_photo_job(&state).unwrap();
    assert!(sent().is_empty());
    lock(&state.engine)
        .unwrap()
        .as_mut()
        .unwrap()
        .features
        .push("model_prepare".into());

    // The request names what the job would load, at the job's device, tile size and precision.
    assert_prepares_the_started_job(&state);

    // Sent once; again for other settings, or a minute later (the engine may have given its
    // idle models back by then).
    prepare_next_photo_job(&state).unwrap();
    prepare_next_photo_job(&state).unwrap();
    assert_eq!(sent().len(), 1);
    {
        let mut last = lock(&state.worker.last_prepare).unwrap();
        let (_, at) = last.as_mut().unwrap();
        *at = at.checked_sub(PREPARE_AGAIN_AFTER).unwrap();
    }
    prepare_next_photo_job(&state).unwrap();
    assert_eq!(sent().len(), 1);
    // Another tile overlap stands for any other setting the request carries.
    lock(&state.settings).unwrap().halo = 16;
    prepare_next_photo_job(&state).unwrap();
    let again = sent();
    assert_eq!(again.len(), 1);
    assert!(again[0].contains("\"halo\":16"));

    // Not while a job runs, not in safe-memory mode, not for video.
    lock(&state.settings).unwrap().halo = 24;
    lock(&state.runtime).unwrap().active_job_id = "job".into();
    prepare_next_photo_job(&state).unwrap();
    assert!(sent().is_empty());
    lock(&state.runtime).unwrap().active_job_id.clear();
    lock(&state.settings).unwrap().safe_memory = true;
    assert!(prepare_request(&state).unwrap().is_none());
    lock(&state.settings).unwrap().safe_memory = false;
    lock(&state.settings).unwrap().task = "video".into();
    assert!(prepare_request(&state).unwrap().is_none());
    // A model the job could not use leaves nothing to prepare.
    lock(&state.settings).unwrap().task = "upscale".into();
    lock(&state.settings).unwrap().selected_model_id = "no_such_model".into();
    assert!(prepare_request(&state).unwrap().is_none());
}

/// EQ H-7: between two jobs the engine is idle, but the next job is already waiting: the
/// engine loads that job's model, so it is not asked to prepare the panel's meanwhile.
#[test]
fn no_model_is_prepared_while_a_job_waits() {
    let directory = tempfile::tempdir().unwrap();
    let (state, _ids, receiver) = prepare_state(directory.path());
    let edit = json!({"type": "edit_job_request", "data": {"job_id": "edit",
        "model_id": "qwen_edit_2511_q2_k", "prompt": "Make the sky warmer"}});
    lock(&state.database)
        .unwrap()
        .insert_job("edit", "media", &edit.to_string())
        .unwrap();
    assert!(lock(&state.runtime).unwrap().active_job_id.is_empty());
    prepare_next_photo_job(&state).unwrap();
    assert_eq!(receiver.try_iter().count(), 0);
    // Once nothing waits, the panel's model is prepared again.
    lock(&state.database)
        .unwrap()
        .finish_job("edit", "completed", "", "")
        .unwrap();
    prepare_next_photo_job(&state).unwrap();
    assert_eq!(receiver.try_iter().count(), 1);
}

/// EQ H-8: the kind and the label of each job in the list, read from its request.
/// EQ C32, C33, EQ-7: the list names a job's model and whether it enhances at the same size,
/// a job refused at its turn carries the code of its reason, and the run names every catalog
/// model its running and waiting jobs use.
#[test]
fn the_job_list_names_models_enhance_and_refusal_codes_and_the_queue_its_models() {
    let directory = tempfile::tempdir().unwrap();
    let state = AppState::from_paths(AppPaths::under(directory.path())).unwrap();
    let hat = json!({"type": "job_request", "data": {"output_scale": 4,
        "stages": [{"kind": "upscale", "model_id": "hat_s_x4", "model_path": "/m/hat.pth"}]}});
    let enhance = json!({"type": "job_request", "data": {"output_scale": 1,
        "stages": [{"kind": "upscale", "model_id": "kandinsky_imagesr_2_q8", "model_path": ""}]}});
    let restore = json!({"type": "job_request", "data": {"output_scale": 1,
        "stages": [{"kind": "restore", "fix": "noise", "model_id": "scunet_color_real_psnr",
                    "model_path": "/m/scunet.pth"}]}});
    let edit = json!({"type": "edit_job_request", "data": {"prompt": "Warmer"}});
    {
        let db = lock(&state.database).unwrap();
        db.insert_media("m", "/in/photo.png", "photo.png", "image")
            .unwrap();
        for (id, request) in [
            ("hat", &hat),
            ("enhance", &enhance),
            ("restore", &restore),
            ("edit", &edit),
            ("moved", &hat),
            ("outside", &hat),
            ("broken", &hat),
            ("other", &hat),
        ] {
            db.insert_job(id, "m", &request.to_string()).unwrap();
        }
        db.finish_job(
            "moved",
            "failed",
            "",
            "photo.png was changed or moved after this job was added. Add it again.",
        )
        .unwrap();
        db.finish_job("outside", "failed", "", QUEUED_PATH_NOT_ALLOWED)
            .unwrap();
        db.finish_job("broken", "failed", "", QUEUED_JOB_CANNOT_RUN)
            .unwrap();
        db.finish_job("other", "failed", "", "The engine stopped.")
            .unwrap();
        // A finished job's models are not in the queue.
        db.finish_job("restore", "completed", "/out/r.png", "")
            .unwrap();
    }
    let snapshot = serde_json::to_value(state.snapshot().unwrap()).unwrap();
    let job = |id: &str| -> Value {
        snapshot["jobs"]
            .as_array()
            .unwrap()
            .iter()
            .find(|job| job["id"] == id)
            .cloned()
            .unwrap()
    };
    assert_eq!(job("hat")["model_name"], job("hat")["model_label"]);
    assert!(job("hat")["model_name"]
        .as_str()
        .is_some_and(|name| !name.is_empty()));
    assert_eq!(job("hat")["enhance"], false);
    assert_eq!(job("enhance")["enhance"], true);
    assert_eq!(job("restore")["enhance"], false);
    assert_eq!(job("edit")["enhance"], Value::Null);
    assert_eq!(job("moved")["error_code"], "source_changed");
    assert_eq!(job("outside")["error_code"], "path_not_allowed");
    assert_eq!(job("broken")["error_code"], "cannot_run");
    assert_eq!(job("other")["error_code"], Value::Null);
    assert_eq!(job("hat")["error_code"], Value::Null);
    assert_eq!(
        snapshot["runtime"]["models_in_queue"],
        json!(["hat_s_x4", "kandinsky_imagesr_2_q8"])
    );
}

#[test]
fn every_job_in_the_list_names_its_kind_and_label() {
    let directory = tempfile::tempdir().unwrap();
    let state = AppState::from_paths(AppPaths::under(directory.path())).unwrap();
    let rows = [
        (
            "up4",
            json!({"type": "job_request", "data": {"output_scale": 4,
            "stages": [{"kind": "upscale", "model_id": "hat_s_x4", "model_path": "/m/hat.pth"}]}}),
        ),
        (
            "up2",
            json!({"type": "job_request", "data": {"output_scale": 2,
            "stages": [{"kind": "upscale", "model_id": "hat_s_x4", "model_path": "/m/hat.pth"}]}}),
        ),
        (
            "target",
            json!({"type": "job_request", "data": {"target_size": {"long_edge": 4000},
            "stages": [{"kind": "upscale", "model_id": "hat_s_x4", "model_path": "/m/hat.pth"}]}}),
        ),
        (
            "restore",
            json!({"type": "job_request", "data": {"output_scale": 1,
            "stages": [{"kind": "restore", "fix": "noise", "model_id": "scunet_color_real_psnr",
                        "model_path": "/m/scunet.pth"}]}}),
        ),
        (
            "video",
            json!({"type": "video_job_request", "data": {"video_model_id": "frame_by_frame"}}),
        ),
        (
            "edit",
            json!({"type": "edit_job_request", "data": {"prompt": "Make the sky warmer"}}),
        ),
    ];
    {
        let db = lock(&state.database).unwrap();
        db.insert_media("m", "/in/photo.png", "photo.png", "image")
            .unwrap();
        for (id, request) in &rows {
            db.insert_job(id, "m", &request.to_string()).unwrap();
        }
    }
    let jobs: Vec<Value> = lock(&state.database)
        .unwrap()
        .list_jobs()
        .unwrap()
        .into_iter()
        .map(|job| serde_json::to_value(job).unwrap())
        .collect();
    let of = |id: &str| -> (String, String) {
        let job = jobs.iter().find(|job| job["id"] == id).unwrap();
        (
            job["kind"].as_str().unwrap_or("missing").to_owned(),
            job["label"].as_str().unwrap_or("missing").to_owned(),
        )
    };
    assert_eq!(of("up4"), ("upscale".into(), "Upscale 4×".into()));
    assert_eq!(of("up2"), ("upscale".into(), "Upscale 2×".into()));
    assert_eq!(of("target"), ("upscale".into(), "Upscale".into()));
    assert_eq!(of("restore"), ("restore".into(), "Restore".into()));
    assert_eq!(of("video"), ("video".into(), "Video".into()));
    assert_eq!(of("edit"), ("edit".into(), "Make the sky warmer".into()));
}

/// EQ H-8: a model trial ("Try others") is listed as a trial, with its upscale's label.
#[test]
fn a_model_trial_is_listed_as_a_trial() {
    let directory = tempfile::tempdir().unwrap();
    let (state, ids) = trial_state(directory.path(), 2, upscaler);
    state.grants.grant_output_folder(directory.path());
    let mut base = input("upscale");
    base.output_directory = directory.path().to_string_lossy().into_owned();
    base.model_id = ids[0].clone();
    admit_model_trials(&state, "media", &ids, &base).unwrap();
    for job in lock(&state.database).unwrap().list_jobs().unwrap() {
        let job = serde_json::to_value(job).unwrap();
        assert_eq!(job["kind"], "trial", "{job}");
        assert_eq!(job["label"], "Upscale 4×", "{job}");
    }
}

#[test]
fn the_prepare_uses_the_device_the_job_falls_back_to() {
    let directory = tempfile::tempdir().unwrap();
    let (state, _ids, _receiver) = prepare_state(directory.path());
    // The saved device is gone (an eGPU unplugged): the job runs on the CPU.
    lock(&state.settings).unwrap().device_id = "cuda:1".into();
    assert_eq!(started_photo_job(&state)["device"], "cpu");
    assert_prepares_the_started_job(&state);
    // While the hardware is still being detected, Start refuses the job: nothing to prepare.
    lock(&state.capabilities).unwrap().system_ram_total = 0;
    assert!(prepare_request(&state).unwrap().is_none());
}

#[test]
fn no_model_is_prepared_that_the_job_would_put_aside() {
    use crate::types::FixStageSelection;

    let directory = tempfile::tempdir().unwrap();
    let (state, _ids, _receiver) = prepare_state(directory.path());
    assert!(prepare_request(&state).unwrap().is_some());

    // A fix runs alone first: the job releases every other model before it.
    let fix_model = {
        let mut catalog = lock(&state.catalog).unwrap();
        let model = catalog
            .models
            .iter_mut()
            .find(|m| {
                m.native_scale == 1
                    && !m.is_coming_soon()
                    && m.fixes.iter().any(|f| f == "noise")
                    && !m.purposes.iter().any(|p| p == "face" || p == "background")
            })
            .expect("a noise fix model");
        model.installed = true;
        model.installed_path = Some(directory.path().join("photo.png").to_string_lossy().into());
        model.model_id.clone()
    };
    lock(&state.settings).unwrap().fix_stages = vec![FixStageSelection {
        fix: "noise".into(),
        model_id: fix_model,
        params: None,
        mask_path: None,
    }];
    let settings = lock(&state.settings).unwrap().clone();
    let input = preview_batch_input(&state, &settings, None, "upscale").unwrap();
    let ModelSelection::Image { preprocess, .. } = resolve_model_selection(&state, &input).unwrap()
    else {
        panic!("an image selection");
    };
    assert_eq!(preprocess.len(), 1, "the recipe runs its fix first");
    assert!(prepare_request(&state).unwrap().is_none());
    lock(&state.settings).unwrap().fix_stages.clear();

    // Kandinsky ImageSR is a bundle folder the engine loads its own way.
    let bundle = directory.path().join("kandinsky_imagesr_2");
    fs::create_dir_all(&bundle).unwrap();
    let bundle_id = {
        let mut catalog = lock(&state.catalog).unwrap();
        let model = catalog
            .photo_models
            .iter_mut()
            .find(|model| model.model_id == "kandinsky_imagesr_2_q8")
            .expect("Kandinsky ImageSR in the catalog");
        model.installed = true;
        model.installed_path = Some(bundle.to_string_lossy().into_owned());
        model.model_id.clone()
    };
    lock(&state.engine)
        .unwrap()
        .as_mut()
        .unwrap()
        .features
        .push(PHOTO_BUNDLE_FEATURE.into());
    {
        let mut settings = lock(&state.settings).unwrap();
        settings.selected_model_id = bundle_id;
        settings.output_scale = 2;
    }
    let settings = lock(&state.settings).unwrap().clone();
    let input = preview_batch_input(&state, &settings, None, "upscale").unwrap();
    assert!(
        resolve_model_selection(&state, &input).is_ok(),
        "the bundle is a model the job can use"
    );
    assert!(prepare_request(&state).unwrap().is_none());
}

#[test]
fn a_photo_selected_again_within_the_minute_reads_no_checkpoint() {
    let directory = tempfile::tempdir().unwrap();
    let (state, _ids, receiver) = prepare_state(directory.path());
    let checkpoint = directory.path().join("own.pth");
    fs::write(&checkpoint, b"weights").unwrap();
    state.grants.grant_model_file(&checkpoint);
    set_custom_checkpoint_consent(&state, &checkpoint, true).unwrap();
    {
        let mut settings = lock(&state.settings).unwrap();
        settings.selected_model_id = "__custom__".into();
        settings.custom_model_path = checkpoint.to_string_lossy().into_owned();
        settings.allow_unsafe_pickle_model = true;
    }
    prepare_next_photo_job(&state).unwrap();
    let first = receiver.try_iter().collect::<Vec<_>>();
    assert_eq!(first.len(), 1);
    // Reading the checkpoint again would find other approved weights and ask again; a photo
    // selected within the minute with the same settings does not read it at all.
    fs::write(&checkpoint, b"other weights").unwrap();
    set_custom_checkpoint_consent(&state, &checkpoint, true).unwrap();
    prepare_next_photo_job(&state).unwrap();
    assert!(receiver.try_iter().next().is_none());
}

#[test]
fn no_model_is_prepared_when_cleanup_uses_the_native_runtime() {
    use crate::types::StepStageSelection;

    let directory = tempfile::tempdir().unwrap();
    let (state, _ids, _receiver) = prepare_state(directory.path());
    assert!(prepare_request(&state).unwrap().is_some());

    // Reflections (native_bundle step in cleanup) releases every model before the upscaler,
    // even when the bundle and feature are present so the job itself would run.
    let model_root = state.model_root();
    let q2 = crate::editing::step_models_in(&model_root)
        .unwrap()
        .into_iter()
        .find(|model| model.model_id == "windowseat_q2")
        .expect("windowseat_q2 in editing catalog");
    let q2_folder = model_root.join(&q2.family);
    fs::create_dir_all(&q2_folder).unwrap();
    for file in &q2.files {
        fs::File::create(q2_folder.join(&file.filename))
            .unwrap()
            .set_sparse_len(file.size_bytes)
            .unwrap();
    }
    lock(&state.engine)
        .unwrap()
        .as_mut()
        .unwrap()
        .features
        .push("image_dereflect".into());
    lock(&state.settings).unwrap().step_stages = vec![StepStageSelection {
        step: "dereflect".into(),
        model_id: Some("windowseat_q2".into()),
        params: None,
        mask_path: None,
    }];
    assert!(prepare_request(&state).unwrap().is_none());

    // Classic and GAN Remove objects keep the upscaler; generative Remove releases every model.
    let remove_selection = |method: &str| StepStageSelection {
        step: "remove".into(),
        model_id: None,
        params: Some(serde_json::Map::from_iter([(
            "remove_method".into(),
            json!(method),
        )])),
        mask_path: None,
    };
    lock(&state.settings).unwrap().step_stages = vec![remove_selection("classic")];
    assert!(prepare_request(&state).unwrap().is_some());
    lock(&state.settings).unwrap().step_stages = vec![remove_selection("gan")];
    assert!(prepare_request(&state).unwrap().is_some());
    lock(&state.settings).unwrap().step_stages = vec![remove_selection("auto")];
    assert!(prepare_request(&state).unwrap().is_some());

    lock(&state.engine)
        .unwrap()
        .as_mut()
        .unwrap()
        .features
        .push(REMOVE_GENERATIVE_FEATURE.into());
    lock(&state.settings).unwrap().step_stages = vec![remove_selection("generative")];
    assert!(
        prepare_request(&state).unwrap().is_none(),
        "generative remove releases every model or refuses without a bundle"
    );
}

#[test]
fn sending_a_job_clears_last_prepare_so_selecting_again_prepares_again() {
    let directory = tempfile::tempdir().unwrap();
    let (state, _ids, receiver) = prepare_state(directory.path());

    prepare_next_photo_job(&state).unwrap();
    assert_eq!(receiver.try_iter().count(), 1);
    prepare_next_photo_job(&state).unwrap();
    assert_eq!(receiver.try_iter().count(), 0);

    crate::worker::send(
        &state,
        &json!({
            "type": "job_request",
            "data": {"job_id": "job-1"},
        }),
    )
    .unwrap();
    assert!(lock(&state.worker.last_prepare).unwrap().is_none());
    let sent: Vec<String> = receiver.try_iter().collect();
    assert_eq!(sent.len(), 1);

    prepare_next_photo_job(&state).unwrap();
    assert_eq!(receiver.try_iter().count(), 1);
}

#[test]
fn failed_prepare_request_resolution_does_not_poison_last_prepare() {
    let directory = tempfile::tempdir().unwrap();
    let (state, _ids, receiver) = prepare_state(directory.path());
    // Mark the selected model uninstalled so prepare_request_for returns None.
    let model_id = lock(&state.settings).unwrap().selected_model_id.clone();
    let saved_path = {
        let mut catalog = lock(&state.catalog).unwrap();
        let model = catalog
            .models
            .iter_mut()
            .find(|m| m.model_id == model_id)
            .unwrap();
        model.installed = false;
        model.installed_path.take()
    };

    prepare_next_photo_job(&state).unwrap();
    assert_eq!(receiver.try_iter().count(), 0);
    assert!(
        lock(&state.worker.last_prepare).unwrap().is_none(),
        "a prepare attempt that sent nothing must not poison the 60 s dedupe slot"
    );

    // Restoring the model (simulating a finished download) must prepare immediately.
    {
        let mut catalog = lock(&state.catalog).unwrap();
        let model = catalog
            .models
            .iter_mut()
            .find(|m| m.model_id == model_id)
            .unwrap();
        model.installed = true;
        model.installed_path = saved_path;
    }
    prepare_next_photo_job(&state).unwrap();
    assert_eq!(receiver.try_iter().count(), 1);
}

#[test]
fn extended_prepare_supports_video_and_generative_photo_bundles() {
    let directory = tempfile::tempdir().unwrap();
    let (state, _ids, _receiver) = prepare_state(directory.path());
    lock(&state.engine)
        .unwrap()
        .as_mut()
        .unwrap()
        .features
        .push("model_prepare_extended".into());
    lock(&state.settings).unwrap().task = "video".into();
    let video_req = prepare_request(&state).unwrap();
    assert!(
        video_req.is_some(),
        "engine with model_prepare_extended should prepare video models"
    );

    // Post-download install_prepare builds a Core ML install-prepare request on Apple Silicon.
    lock(&state.engine)
        .unwrap()
        .as_mut()
        .unwrap()
        .features
        .push("model_install_prepare".into());
    let model_id = lock(&state.settings).unwrap().selected_model_id.clone();
    {
        let mut catalog = lock(&state.catalog).unwrap();
        let model = catalog
            .models
            .iter_mut()
            .find(|m| m.model_id == model_id)
            .unwrap();
        model.architecture = "SPAN".into();
        model.core_ml_units = vec!["CPU_AND_NE".into(), "CPU_AND_GPU".into()];
        model.shared_tile_statistics = false;
    }
    let install_req = install_prepare_request(&state, &model_id).unwrap();
    assert!(
        install_req
            .as_ref()
            .is_some_and(|req| req["data"]["install_prepare"] == true),
        "expected install_prepare request for Core ML eligible checkpoint"
    );

    // The shipped catalog decides: Best (RealPLKSR, Core ML on the Neural Engine) and the face
    // model are compiled at install; the 1x RealPLKSR denoiser and SwinIR (PyTorch) are not.
    {
        let mut catalog = lock(&state.catalog).unwrap();
        for model in &mut catalog.models {
            if matches!(
                model.model_id.as_str(),
                "realplksr_nomoswebphoto_x4"
                    | "localsr_faces_x1"
                    | "denoise_realplksr_1x"
                    | "swinir_m_real_x4_gan"
            ) {
                model.installed = true;
            }
        }
    }
    for (id, prepared) in [
        ("realplksr_nomoswebphoto_x4", true),
        ("localsr_faces_x1", true),
        ("denoise_realplksr_1x", false),
        ("swinir_m_real_x4_gan", false),
    ] {
        let request = install_prepare_request(&state, id).unwrap();
        assert_eq!(request.is_some(), prepared, "{id}");
    }
}

mod own_settings_and_queue_end {
    use super::*;
    use crate::types::EnhanceSettings;

    /// The shared plan of `estimate_input` as one file's own settings.
    fn own_of(scale: u32, fixes: bool) -> EnhanceSettings {
        let shared = estimate_input(scale);
        EnhanceSettings {
            selected_model_id: shared.model_id,
            fix_stages: if fixes { shared.fix_stages } else { Vec::new() },
            output_scale: scale,
            ..Default::default()
        }
    }

    fn batch(ids: &[&str]) -> StartBatchInput {
        StartBatchInput {
            media_ids: ids.iter().map(|id| (*id).to_owned()).collect(),
            batch_mode: true,
            ..estimate_input(4)
        }
    }

    fn requests(state: &AppState) -> Vec<serde_json::Value> {
        let mut requests = Vec::new();
        loop {
            let database = lock(&state.database).unwrap();
            let Some(job) = database.next_queued_job().unwrap() else {
                break;
            };
            database
                .finish_job(&job.id, "completed", "out.png", "")
                .unwrap();
            let mut request: serde_json::Value = serde_json::from_str(&job.request_json).unwrap();
            // The test photos are named after their ids.
            let path = request["data"]["image_path"].as_str().unwrap().to_owned();
            let name = Path::new(&path)
                .file_stem()
                .unwrap()
                .to_string_lossy()
                .into_owned();
            request["media_id"] = name.into();
            requests.push(request);
        }
        requests
    }

    fn scale_of(request: &serde_json::Value) -> u64 {
        request["data"]["output_scale"].as_u64().unwrap()
    }

    fn fix_count(request: &serde_json::Value) -> usize {
        request["data"]["stages"]
            .as_array()
            .unwrap()
            .iter()
            .filter(|stage| stage["fix"].is_string())
            .count()
    }

    #[test]
    fn a_photo_keeps_its_own_settings_and_the_others_do_not() {
        let (_directory, state) = estimate_state();
        set_media_settings_checked(&state, "a", Some(&own_of(2, false))).unwrap();
        let media = lock(&state.database).unwrap().list_media().unwrap();
        assert_eq!(media[0].own_settings, Some(own_of(2, false)));
        assert_eq!(media[1].own_settings, None);
        let snapshot = serde_json::to_value(&media[0]).unwrap();
        assert_eq!(snapshot["own_settings"]["output_scale"], 2);
        assert!(serde_json::to_value(&media[1])
            .unwrap()
            .get("own_settings")
            .is_none());
        set_media_settings_checked(&state, "a", None).unwrap();
        assert_eq!(
            lock(&state.database).unwrap().list_media().unwrap()[0].own_settings,
            None
        );
        assert!(set_media_settings_checked(&state, "missing", Some(&own_of(2, false))).is_err());
    }

    #[test]
    fn settings_that_the_saved_settings_would_refuse_are_refused() {
        let (_directory, state) = estimate_state();
        let mut bad = own_of(2, false);
        bad.output_scale = 0;
        assert!(set_media_settings_checked(&state, "a", Some(&bad)).is_err());
        let mut bad = own_of(2, false);
        bad.quality = "no_such_quality".into();
        assert!(set_media_settings_checked(&state, "a", Some(&bad)).is_err());
        assert_eq!(
            lock(&state.database)
                .unwrap()
                .get_media("a")
                .unwrap()
                .unwrap()
                .own_settings,
            None
        );
    }

    #[test]
    fn a_job_for_the_photo_uses_its_own_settings() {
        let (_directory, state) = estimate_state();
        set_media_settings_checked(&state, "a", Some(&own_of(2, false))).unwrap();
        start_jobs_checked(&state, batch(&["a", "b"])).unwrap();
        let queued = requests(&state);
        assert_eq!(queued.len(), 2);
        let own = queued.iter().find(|r| r["media_id"] == "a").unwrap();
        let shared = queued.iter().find(|r| r["media_id"] == "b").unwrap();
        assert_eq!((scale_of(own), fix_count(own)), (2, 0));
        assert_eq!((scale_of(shared), fix_count(shared)), (4, 2));
    }

    #[test]
    fn a_change_to_the_shared_settings_leaves_the_own_ones_alone() {
        let (_directory, state) = estimate_state();
        set_media_settings_checked(&state, "a", Some(&own_of(2, true))).unwrap();
        let mut shared = batch(&["a", "b"]);
        shared.output_scale = 4;
        shared.fix_stages.clear();
        start_jobs_checked(&state, shared).unwrap();
        let queued = requests(&state);
        let own = queued.iter().find(|r| r["media_id"] == "a").unwrap();
        let other = queued.iter().find(|r| r["media_id"] == "b").unwrap();
        assert_eq!((scale_of(own), fix_count(own)), (2, 2));
        assert_eq!((scale_of(other), fix_count(other)), (4, 0));
    }

    #[test]
    fn an_item_whose_own_settings_name_a_missing_model_blocks_only_itself() {
        let (_directory, state) = estimate_state();
        let mut own = own_of(2, false);
        own.selected_model_id = "no_such_model".into();
        set_media_settings_checked(&state, "a", Some(&own)).unwrap();
        start_jobs_checked(&state, batch(&["a", "b"])).unwrap();
        let queued = requests(&state);
        assert_eq!(queued.len(), 1);
        assert_eq!(queued[0]["media_id"], "b");
        let snapshot = state.snapshot().unwrap();
        let blocked = snapshot.media.iter().find(|m| m.id == "a").unwrap();
        assert!(
            blocked
                .skip_reason
                .as_deref()
                .is_some_and(|r| !r.is_empty()),
            "{:?}",
            blocked.skip_reason
        );
        assert_eq!(
            snapshot
                .media
                .iter()
                .find(|m| m.id == "b")
                .unwrap()
                .skip_reason,
            None
        );
    }

    #[test]
    fn when_every_file_is_blocked_start_fails_with_the_reason() {
        let (_directory, state) = estimate_state();
        let mut own = own_of(2, false);
        own.selected_model_id = "no_such_model".into();
        set_media_settings_checked(&state, "a", Some(&own)).unwrap();
        let error = start_jobs_checked(&state, batch(&["a"])).unwrap_err();
        assert!(error.to_string().contains("unknown image model"), "{error}");
    }

    /// Makes photo "a" 4200 x 3000: at 4x that is 16800 px wide, over WebP's 16383 (the others,
    /// 2000 x 1500, come to 8000).
    fn widen_a(state: &AppState) {
        let database = lock(&state.database).unwrap();
        let path = database.get_media("a").unwrap().unwrap().path;
        database
            .update_media_probe(
                &path, "image", 4200, 3000, 1, 0.0, 0.0, "preview", "", "", true, "",
            )
            .unwrap();
    }

    fn webp_at(scale: u32, ids: &[&str]) -> StartBatchInput {
        StartBatchInput {
            output_format: "webp".into(),
            ..{
                let mut input = batch(ids);
                input.output_scale = scale;
                input
            }
        }
    }

    #[test]
    fn one_photo_too_large_for_the_format_is_skipped_and_the_rest_start() {
        let (_directory, state) = estimate_state();
        widen_a(&state);
        let mut input = webp_at(4, &["a", "b", "c"]);
        input.fix_stages.clear();
        start_jobs_checked(&state, input).unwrap();
        let queued = requests(&state);
        let started: Vec<_> = queued
            .iter()
            .map(|r| r["media_id"].as_str().unwrap())
            .collect();
        assert!(!started.contains(&"a"), "{started:?}");
        assert!(
            started.contains(&"b") && started.contains(&"c"),
            "{started:?}"
        );
        let reason = state
            .snapshot()
            .unwrap()
            .media
            .iter()
            .find(|m| m.id == "a")
            .unwrap()
            .skip_reason
            .clone()
            .unwrap();
        assert!(
            reason.starts_with("A WebP image holds at most 16383 pixels on a side"),
            "{reason}"
        );
        assert!(reason.ends_with('.'), "{reason}");
    }

    #[test]
    fn every_photo_too_large_still_fails_start_with_the_size_message() {
        let (_directory, state) = estimate_state();
        widen_a(&state);
        let mut input = webp_at(4, &["a"]);
        input.fix_stages.clear();
        let error = start_jobs_checked(&state, input).unwrap_err().to_string();
        assert!(
            error.starts_with("Size: a WebP image holds at most"),
            "{error}"
        );
    }

    #[test]
    fn a_skip_reason_goes_away_when_the_file_is_started_again() {
        let (_directory, state) = estimate_state();
        widen_a(&state);
        let mut input = webp_at(4, &["a", "b"]);
        input.fix_stages.clear();
        start_jobs_checked(&state, input.clone()).unwrap();
        requests(&state);
        assert!(state.snapshot().unwrap().media[0].skip_reason.is_some());
        // The same photo, started again at a size that fits, loses its reason.
        input.output_scale = 2;
        input.media_ids = vec!["a".into()];
        start_jobs_checked(&state, input).unwrap();
        assert_eq!(state.snapshot().unwrap().media[0].skip_reason, None);
        // A reason goes with the file.
        widen_a(&state);
        let mut again = webp_at(4, &["a", "b"]);
        again.fix_stages.clear();
        requests(&state);
        start_jobs_checked(&state, again).unwrap();
        requests(&state);
        assert!(lock(&state.skip_reasons).unwrap().contains_key("a"));
        remove_media_checked(&state, "a").unwrap();
        assert!(!lock(&state.skip_reasons).unwrap().contains_key("a"));
    }

    #[test]
    fn the_snapshot_carries_the_summary_once_a_queue_of_two_ends() {
        let (_directory, state) = estimate_state();
        widen_a(&state);
        let mut input = webp_at(4, &["a", "b", "c"]);
        input.fix_stages.clear();
        start_jobs_checked(&state, input).unwrap();
        assert_eq!(state.snapshot().unwrap().runtime.queue_summary, None);
        let ids: Vec<String> = {
            let database = lock(&state.database).unwrap();
            database
                .list_jobs()
                .unwrap()
                .into_iter()
                .map(|job| job.id)
                .collect()
        };
        assert_eq!(ids.len(), 2);
        {
            let database = lock(&state.database).unwrap();
            database
                .finish_job(&ids[0], "completed", "o.png", "")
                .unwrap();
        }
        assert_eq!(state.snapshot().unwrap().runtime.queue_summary, None);
        {
            let database = lock(&state.database).unwrap();
            database.finish_job(&ids[1], "failed", "", "boom").unwrap();
        }
        let summary = state.snapshot().unwrap().runtime.queue_summary.unwrap();
        assert_eq!(
            (
                summary.done,
                summary.failed,
                summary.cancelled,
                summary.skipped
            ),
            (1, 1, 0, 1)
        );
        let json = serde_json::to_value(state.snapshot().unwrap().runtime).unwrap();
        assert_eq!(json["queue_summary"]["skipped"], 1);
    }

    fn enable_remove_background(directory: &Path, state: &AppState) {
        let bg_checkpoint = directory.join("birefnet.safetensors");
        fs::write(&bg_checkpoint, "weights").unwrap();
        for model in &mut lock(&state.catalog).unwrap().models {
            if model.model_id == "birefnet_general" {
                model.installed = true;
                model.installed_path = Some(bg_checkpoint.to_string_lossy().into_owned());
            }
        }
        lock(&state.engine)
            .unwrap()
            .as_mut()
            .unwrap()
            .features
            .push("image_background_removal".into());
    }

    fn remove_bg_stage() -> crate::types::StepStageSelection {
        crate::types::StepStageSelection {
            step: "remove_background".into(),
            model_id: Some("birefnet_general".into()),
            ..Default::default()
        }
    }

    #[test]
    fn independent_photo_keeps_jpeg_when_shared_removes_background_in_either_order() {
        let (directory, state) = estimate_state();
        enable_remove_background(directory.path(), &state);

        // Case 1: shared removes background, "a" is independent ordinary, "b" uses shared.
        set_media_settings_checked(&state, "a", Some(&own_of(2, false))).unwrap();
        for order in [["a", "b"], ["b", "a"]] {
            let mut input = batch(&order);
            input.output_format = "jpg".into();
            input.fix_stages.clear();
            input.step_stages = vec![remove_bg_stage()];
            start_jobs_checked(&state, input).unwrap();
            let queued = requests(&state);
            assert_eq!(queued.len(), 2, "order={order:?}");
            let ordinary = queued.iter().find(|r| r["media_id"] == "a").unwrap();
            let bg = queued.iter().find(|r| r["media_id"] == "b").unwrap();
            assert_eq!(ordinary["data"]["output_format"], "jpg", "order={order:?}");
            assert!(
                ordinary["data"]["output_path"]
                    .as_str()
                    .unwrap()
                    .ends_with(".jpg"),
                "order={order:?} path={}",
                ordinary["data"]["output_path"]
            );
            assert_eq!(bg["data"]["output_format"], "png", "order={order:?}");
            assert!(
                bg["data"]["output_path"]
                    .as_str()
                    .unwrap()
                    .ends_with(".png"),
                "order={order:?} path={}",
                bg["data"]["output_path"]
            );
        }

        // Case 2: shared is ordinary, "a" is independent with background removal, "b" uses shared.
        let mut own_bg = own_of(2, false);
        own_bg.step_stages = vec![remove_bg_stage()];
        set_media_settings_checked(&state, "a", Some(&own_bg)).unwrap();
        for order in [["a", "b"], ["b", "a"]] {
            let mut input = batch(&order);
            input.output_format = "jpg".into();
            input.fix_stages.clear();
            input.step_stages.clear();
            start_jobs_checked(&state, input).unwrap();
            let queued = requests(&state);
            assert_eq!(queued.len(), 2, "order={order:?}");
            let bg = queued.iter().find(|r| r["media_id"] == "a").unwrap();
            let ordinary = queued.iter().find(|r| r["media_id"] == "b").unwrap();
            assert_eq!(bg["data"]["output_format"], "png", "order={order:?}");
            assert!(
                bg["data"]["output_path"]
                    .as_str()
                    .unwrap()
                    .ends_with(".png"),
                "order={order:?} path={}",
                bg["data"]["output_path"]
            );
            assert_eq!(ordinary["data"]["output_format"], "jpg", "order={order:?}");
            assert!(
                ordinary["data"]["output_path"]
                    .as_str()
                    .unwrap()
                    .ends_with(".jpg"),
                "order={order:?} path={}",
                ordinary["data"]["output_path"]
            );
        }
    }

    #[test]
    fn all_independent_batch_starts_with_missing_shared_model_until_shared_row_added() {
        let (_directory, state) = estimate_state();
        let missing_model_id = lock(&state.catalog)
            .unwrap()
            .models
            .iter()
            .find(|model| {
                validate_model_for_task(model, "upscale").is_ok()
                    && model.native_scale >= 4
                    && !model.installed
                    && !model.is_coming_soon()
            })
            .expect("catalog should include an uninstalled 4x upscaler")
            .model_id
            .clone();

        set_media_settings_checked(&state, "a", Some(&own_of(2, false))).unwrap();
        set_media_settings_checked(&state, "b", Some(&own_of(4, false))).unwrap();

        // All rows have installed own models; the unused shared model is not installed.
        let mut independent_only = batch(&["a", "b"]);
        independent_only.model_id = missing_model_id.clone();
        independent_only.fix_stages.clear();
        start_jobs_checked(&state, independent_only.clone()).unwrap();
        let queued = requests(&state);
        assert_eq!(queued.len(), 2);
        let a = queued.iter().find(|r| r["media_id"] == "a").unwrap();
        let b = queued.iter().find(|r| r["media_id"] == "b").unwrap();
        assert_eq!(scale_of(a), 2);
        assert_eq!(scale_of(b), 4);

        // Common checks (device, output folder grant) still apply to an all-independent batch.
        let mut bad_device = independent_only.clone();
        bad_device.device = "no_such_device".into();
        let device_err = start_jobs_checked(&state, bad_device)
            .unwrap_err()
            .to_string();
        assert!(
            device_err.contains("selected device is not available"),
            "{device_err}"
        );

        // Adding a shared row ("c") restores the missing shared model check.
        let mut with_shared = batch(&["a", "b", "c"]);
        with_shared.model_id = missing_model_id;
        with_shared.fix_stages.clear();
        let error = start_jobs_checked(&state, with_shared)
            .unwrap_err()
            .to_string();
        assert!(
            error.contains("download and verify the selected model first"),
            "{error}"
        );
    }
}

fn leaderboard_runtime() -> tokio::runtime::Runtime {
    tokio::runtime::Builder::new_current_thread()
        .enable_all()
        .build()
        .unwrap()
}

#[test]
fn a_leaderboard_error_serializes_as_a_bare_code() {
    assert_eq!(
        serde_json::to_value(LeaderboardError::code("busy")).unwrap(),
        serde_json::json!({ "code": "busy" })
    );
    assert_eq!(
        serde_json::to_value(LeaderboardError {
            code: "refused",
            detail: Some("Rejected: x".into()),
        })
        .unwrap(),
        serde_json::json!({ "code": "refused", "detail": "Rejected: x" })
    );
}

#[test]
fn leaderboard_statuses_map_to_codes() {
    assert_eq!(leaderboard_status_error(429, None).code, "busy");
    assert_eq!(leaderboard_status_error(503, None).code, "refused");
    assert_eq!(
        leaderboard_status_error(422, Some("no".into())).code,
        "refused"
    );
    assert_eq!(leaderboard_status_error(500, None).code, "refused");
}

#[test]
fn a_build_without_a_usable_address_has_no_leaderboard() {
    let rt = leaderboard_runtime();
    let (_dir, state) = estimate_state();
    for endpoint in [
        None,
        Some("http://example.invalid/v1/leaderboard"),
        Some(""),
    ] {
        assert_eq!(
            rt.block_on(fetch_leaderboard_from(endpoint))
                .unwrap_err()
                .code,
            "not_configured"
        );
        assert_eq!(
            rt.block_on(submit_leaderboard_to(endpoint, "{}".into(), &state))
                .unwrap_err()
                .code,
            "not_configured"
        );
    }
}

#[test]
fn an_unreachable_server_is_a_code_never_a_sentence_with_the_raw_error() {
    let rt = leaderboard_runtime();
    let (_dir, state) = estimate_state();
    // Nothing listens on port 1 of the loopback address.
    let endpoint = Some("https://127.0.0.1:1/v1/leaderboard");
    let fetched = rt.block_on(fetch_leaderboard_from(endpoint)).unwrap_err();
    assert_eq!(fetched, LeaderboardError::code("unreachable"));
    let submitted = rt
        .block_on(submit_leaderboard_to(endpoint, "{\"a\":1}".into(), &state))
        .unwrap_err();
    assert_eq!(submitted, LeaderboardError::code("unreachable"));
    let text = serde_json::to_string(&fetched).unwrap();
    assert!(!text.contains("127.0.0.1") && !text.contains("error"));
}

#[test]
fn a_body_that_is_not_a_json_object_is_never_sent() {
    let rt = leaderboard_runtime();
    let (_dir, state) = estimate_state();
    for body in ["", "not json", "[1]", "3"] {
        let error = rt
            .block_on(submit_leaderboard_to(
                Some("https://127.0.0.1:1/v1/leaderboard"),
                body.into(),
                &state,
            ))
            .unwrap_err();
        assert_eq!(error.code, "refused", "{body}");
    }
}

#[test]
fn only_https_addresses_from_the_server_are_kept() {
    assert_eq!(
        sanitize_leaderboard_url(Some(" https://leaderboard.localsr.com/ ")).as_deref(),
        Some("https://leaderboard.localsr.com/")
    );
    assert_eq!(sanitize_leaderboard_url(Some("http://x/")), None);
    assert_eq!(sanitize_leaderboard_url(Some("javascript:alert(1)")), None);
    assert_eq!(sanitize_leaderboard_url(None), None);
}

#[test]
fn only_the_public_boards_own_address_is_opened() {
    assert!(is_public_board_url("https://leaderboard.localsr.com/"));
    assert!(is_public_board_url("https://leaderboard.localsr.com"));
    assert!(is_public_board_url(
        "https://leaderboard.localsr.com/?os=macOS"
    ));
    assert!(!is_public_board_url(
        "https://leaderboard.localsr.com.evil.example/"
    ));
    assert!(!is_public_board_url(
        "https://leaderboard.localsr.com/@evil.example"
    ));
    assert!(!is_public_board_url("http://leaderboard.localsr.com/"));
    assert!(!is_public_board_url("https://example.com/"));
    assert!(!is_public_board_url("file:///etc/passwd"));
}

#[test]
fn a_build_knows_whether_it_has_a_leaderboard_without_asking_anyone() {
    // The address is set when the build is made; this test build has none.
    assert_eq!(
        benchmark_leaderboard_configured(),
        usable_leaderboard_endpoint(leaderboard_endpoint()).is_ok()
    );
    assert!(
        usable_leaderboard_endpoint(Some("https://leaderboard.localsr.com/v1/leaderboard")).is_ok()
    );
    assert!(usable_leaderboard_endpoint(Some("http://leaderboard.localsr.com/")).is_err());
}

mod leaderboard_answers {
    use super::*;
    use futures_util::stream;

    fn chunks(sizes: &[usize]) -> impl futures_util::Stream<Item = Result<Vec<u8>, ()>> {
        stream::iter(
            sizes
                .iter()
                .map(|size| Ok::<_, ()>(vec![b' '; *size]))
                .collect::<Vec<_>>(),
        )
    }

    #[test]
    fn an_answer_is_read_up_to_its_ceiling_and_no_further() {
        let rt = leaderboard_runtime();
        let ok = rt
            .block_on(read_limited_body(chunks(&[100, 100]), 200))
            .unwrap();
        assert_eq!(ok.len(), 200);
        let over = rt
            .block_on(read_limited_body(chunks(&[100, 101]), 200))
            .unwrap_err();
        assert_eq!(over, LeaderboardError::code("refused"));
    }

    #[test]
    fn reading_stops_at_the_first_chunk_past_the_ceiling() {
        let rt = leaderboard_runtime();
        let pulled = std::cell::Cell::new(0usize);
        let source = stream::iter((0..1000).map(|_| {
            pulled.set(pulled.get() + 1);
            Ok::<_, ()>(vec![b'x'; 10])
        }));
        let error = rt.block_on(read_limited_body(source, 35)).unwrap_err();
        assert_eq!(error.code, "refused");
        assert!(pulled.get() <= 5, "pulled {} chunks", pulled.get());
    }

    #[test]
    fn the_board_and_share_answer_have_bounded_sizes() {
        assert_eq!(LEADERBOARD_GET_LIMIT, 16 * 1024 * 1024);
        assert_eq!(LEADERBOARD_POST_LIMIT, 16 * 1024 * 1024);
    }

    #[test]
    fn a_board_that_is_not_json_or_not_a_board_is_refused_never_empty() {
        for body in [
            "",
            "not json",
            "null",
            "3",
            "\"x\"",
            "{}",
            "{\"entries\": 5}",
            "{\"entries\": {\"a\": 1}}",
        ] {
            assert_eq!(
                fetch_answer_from_bytes(body.as_bytes()).unwrap_err(),
                LeaderboardError::code("refused"),
                "{body}"
            );
        }
    }

    #[test]
    fn a_board_in_either_shape_is_kept_and_an_empty_one_is_still_a_board() {
        let a = fetch_answer_from_bytes(b"[{\"id\":\"a\"}]").unwrap();
        assert_eq!(a.entries.as_array().unwrap().len(), 1);
        let b = fetch_answer_from_bytes(
            b"{\"entries\":[],\"total_runs\":0,\"updated_at\":\"2026-12-12T08:00:00Z\"}",
        )
        .unwrap();
        assert_eq!(b.entries.as_array().unwrap().len(), 0);
        assert_eq!(b.status, "ok");
        assert_eq!(b.total_runs, Some(0));
    }

    #[test]
    fn all_entries_reach_the_window() {
        assert_eq!(LEADERBOARD_GET_LIMIT, 16 * 1024 * 1024);
        let rows: Vec<String> = (0..1500).map(|i| format!("{{\"id\":\"r{i}\"}}")).collect();
        let body = format!("{{\"entries\":[{}]}}", rows.join(","));
        let board = fetch_answer_from_bytes(body.as_bytes()).unwrap();
        let kept = board.entries.as_array().unwrap();
        assert_eq!(kept.len(), 1500);
        assert_eq!(kept[0]["id"], "r0");
        let posted = submit_answer_from_bytes(
            format!(
                "{{\"message\":\"ok\",\"rank\":1,\"entries\":[{}]}}",
                rows.join(",")
            )
            .as_bytes(),
        )
        .unwrap();
        assert_eq!(posted.entries.unwrap().as_array().unwrap().len(), 1500);
    }

    #[test]
    fn an_answer_to_a_share_that_is_not_the_expected_shape_is_refused_never_uploaded() {
        for body in [
            "",
            "not json",
            "null",
            "[]",
            "{}",
            "{\"rank\": \"first\"}",
            "{\"message\": \"ok\", \"entries\": 7}",
            "{\"message\": 5}",
        ] {
            assert_eq!(
                submit_answer_from_bytes(body.as_bytes()).unwrap_err(),
                LeaderboardError::code("refused"),
                "{body}"
            );
        }
        let good =
            submit_answer_from_bytes(b"{\"message\":\"Thanks.\",\"rank\":2,\"total_entries\":22}")
                .unwrap();
        assert_eq!(good.status, "uploaded");
        assert_eq!(good.rank, Some(2));
    }
}
#[test]
fn host_estimate_matches_t1_when_two_runs_exist() {
    let (_directory, state) = estimate_state();
    for (media, seconds) in [("a", 12.0), ("b", 4.0)] {
        start_jobs_checked(
            &state,
            StartBatchInput {
                media_ids: vec![media.into()],
                ..estimate_input(4)
            },
        )
        .unwrap();
        let db = lock(&state.database).unwrap();
        let job = db.next_queued_job().unwrap().unwrap();
        db.finish_job(&job.id, "completed", "out.png", "").unwrap();
        db.record_job_duration(&job.id, seconds).unwrap();
    }
    let ids = vec!["c".into()];
    let old = estimate_start_checked(&state, ids.clone(), estimate_input(4)).unwrap();
    let estimate = estimate_start_answer(&state, ids, estimate_input(4))
        .unwrap()
        .unwrap();
    assert_eq!(Some(estimate.seconds), old);
    assert!(estimate.whole_job);
    assert_eq!(estimate.source, crate::estimate::EstimateSource::Job);
    assert!(estimate.measured_at.is_some());
}

#[test]
fn host_estimate_leaves_out_the_photos_start_skips() {
    // A2-06: the time and its count cover only the photos Start queues. A 20000 x 200 px
    // panorama at 4x is larger than LocalSR can write, so Start skips it.
    let (directory, state) = estimate_state();
    let image = directory.path().join("b.png");
    lock(&state.database)
        .unwrap()
        .update_media_probe(
            image.to_str().unwrap(),
            "image",
            20000,
            200,
            1,
            0.0,
            0.0,
            "preview",
            "",
            "",
            true,
            "",
        )
        .unwrap();
    let alone = estimate_start_answer(&state, vec!["a".into()], estimate_input(4))
        .unwrap()
        .unwrap();
    let with_panorama =
        estimate_start_answer(&state, vec!["a".into(), "b".into()], estimate_input(4))
            .unwrap()
            .unwrap();
    assert_eq!(alone.jobs, Some(1));
    assert_eq!(with_panorama.jobs, Some(1));
    assert_eq!(with_panorama.seconds, alone.seconds);
    let both = estimate_start_answer(&state, vec!["a".into(), "c".into()], estimate_input(4))
        .unwrap()
        .unwrap();
    assert_eq!(both.jobs, Some(2));
}

#[test]
fn host_estimate_catalog_only_plan_has_a_range() {
    let (_directory, state) = estimate_state();
    let estimate = estimate_start_answer(&state, vec!["c".into()], estimate_input(4))
        .unwrap()
        .unwrap();
    assert_eq!(estimate.source, crate::estimate::EstimateSource::Catalog);
    assert!(
        0.0 < estimate.low && estimate.low < estimate.seconds && estimate.seconds < estimate.high
    );
    assert_eq!(estimate.parts.len(), 3);
    assert!(estimate.measured_at.is_none());
}

#[test]
fn host_estimate_span_12_mp_png_matches_measured_job() {
    let (_directory, state) = estimate_state();
    let mut media = lock(&state.database)
        .unwrap()
        .get_media("c")
        .unwrap()
        .unwrap();
    (media.width, media.height) = (4000, 3000);
    let request = json!({"type":"job_request","data":{
        "device":"mps", "precision":"auto", "output_scale":4, "output_format":"png",
        "tile_size":256, "halo":16, "neural_engine":false,
        "stages":[{"kind":"upscale","model_id":"span_photo_x4"}]
    }});
    let estimate = crate::estimate::for_jobs(&state, &[(request, &media)], false)
        .unwrap()
        .unwrap();
    assert!(
        (estimate.seconds - 17.6).abs() <= 17.6 * 0.2,
        "{estimate:?}"
    );
}

fn host_probe_state() -> (
    tempfile::TempDir,
    Arc<AppState>,
    std::sync::mpsc::Receiver<String>,
) {
    let (directory, state) = estimate_state();
    lock(&state.engine)
        .unwrap()
        .as_mut()
        .unwrap()
        .features
        .push("speed_probe_v1".into());
    lock(&state.runtime).unwrap().worker = "ready".into();
    let (sender, receiver) = std::sync::mpsc::channel();
    *lock(&state.worker.sender).unwrap() = Some(sender);
    (directory, state, receiver)
}

fn host_probe_scope(model: &str) -> crate::speed_probe::Scope {
    crate::speed_probe::Scope::Model {
        model_id: model.into(),
        device: "cpu".into(),
    }
}

#[test]
fn host_probe_refuses_running_and_waiting_jobs() {
    let (_directory, state, pipe) = host_probe_state();
    lock(&state.runtime)
        .unwrap()
        .begin_active_job("running".into());
    let check = || {
        let error =
            crate::speed_probe::start_checked(&state, &host_probe_scope("hat_s_x4")).unwrap_err();
        assert_eq!(
            serde_json::to_value(error).unwrap(),
            json!({"code":"queue_busy"})
        );
        assert!(pipe.try_recv().is_err());
    };
    check();
    lock(&state.runtime).unwrap().take_active_job();
    lock(&state.database)
        .unwrap()
        .insert_job("waiting", "a", "{}")
        .unwrap();
    check();
}

#[test]
fn host_probe_start_keeps_finished_rows_and_queues_the_job() {
    let (_directory, state, pipe) = host_probe_state();
    crate::speed_probe::start_checked(&state, &host_probe_scope("hat_s_x4")).unwrap();
    let request: Value = serde_json::from_str(&pipe.try_recv().unwrap()).unwrap();
    assert_eq!(request["type"], "speed_probe_request");
    assert_eq!(request["data"]["items"].as_array().unwrap().len(), 1);
    assert_eq!(request["data"]["items"][0]["model_id"], "hat_s_x4");
    let job = request["data"]["job_id"].as_str().unwrap();
    let emit = |kind: &str, data: Value| {
        crate::worker::apply_job_envelope(
            &state,
            &crate::types::WorkerEnvelope {
                message_type: kind.into(),
                data,
            },
        )
        .unwrap()
    };
    emit(
        "speed_probe_item",
        json!({
            "job_id": job, "model_id":"hat_s_x4", "device":"cpu", "backend":"cpu",
            "precision":"fp32", "tile":256, "halo":16, "unit":"out_mp",
            "seconds":0.4, "samples":3, "status":"ok"
        }),
    );
    start_jobs_checked(
        &state,
        StartBatchInput {
            media_ids: vec!["a".into()],
            ..estimate_input(4)
        },
    )
    .unwrap();
    let stop: Value = serde_json::from_str(&pipe.try_recv().unwrap()).unwrap();
    assert_eq!(stop["type"], "cancel_request");
    assert_eq!(stop["data"]["job_id"], job);
    assert_eq!(lock(&state.runtime).unwrap().active_job_id, job);
    emit(
        "speed_probe_done",
        json!({"job_id":job, "items":1, "cancelled":true}),
    );
    let db = lock(&state.database).unwrap();
    assert!(db.next_queued_job().unwrap().is_some());
    let rows = db.speed_rows().unwrap();
    assert_eq!(rows.len(), 1);
    assert_eq!(rows[0].source, crate::speeds::MeasuredSource::Probe);
    assert_eq!(rows[0].seconds, 0.4);
    let runtime = serde_json::to_value(&*lock(&state.runtime).unwrap()).unwrap();
    assert_eq!(runtime["speed_probe"]["state"], "stopped");
    assert_eq!(runtime["speed_probe"]["items"][0]["state"], "measured");
    assert_eq!(runtime["active_job_id"], "");
}

#[test]
fn host_probe_sends_nothing_for_missing_models_or_an_old_engine() {
    let (_directory, state, pipe) = host_probe_state();
    crate::speed_probe::start_checked(&state, &host_probe_scope("span_photo_x4")).unwrap();
    assert!(pipe.try_recv().is_err());
    let runtime = serde_json::to_value(&*lock(&state.runtime).unwrap()).unwrap();
    assert_eq!(runtime["speed_probe"]["items"][0]["state"], "missing");
    assert!(lock(&state.downloads).unwrap().is_empty());
    lock(&state.engine)
        .unwrap()
        .as_mut()
        .unwrap()
        .features
        .clear();
    let error =
        crate::speed_probe::start_checked(&state, &host_probe_scope("hat_s_x4")).unwrap_err();
    assert_eq!(
        serde_json::to_value(error).unwrap(),
        json!({"code":"engine_not_ready"})
    );
    assert!(pipe.try_recv().is_err());
}

#[test]
fn apxh_03_missing_probe_metadata_does_not_drop_later_items() {
    let (_directory, state, pipe) = host_probe_state();
    let id = crate::speed_probe::start_checked(
        &state,
        &crate::speed_probe::Scope::Start {
            media_ids: vec!["a".into()],
            input: Box::new(estimate_input(4)),
        },
    )
    .unwrap();
    let request: Value = serde_json::from_str(&pipe.try_recv().unwrap()).unwrap();
    let items = request["data"]["items"].as_array().unwrap();
    assert_eq!(items.len(), 3);
    for (index, item) in items.iter().enumerate() {
        let mut row = json!({"job_id":id, "model_id":item["model_id"], "device":item["device"]});
        match index {
            0 => row["status"] = json!("missing"),
            1 => {
                row["status"] = json!("route_rejected");
                row["unit"] = json!("out_mp");
                row["tile"] = Value::Null;
                row["reason"] = Value::Null;
            }
            _ => {
                row["status"] = json!("ok");
                row["backend"] = json!("cpu");
                row["precision"] = json!("fp32");
                row["unit"] = json!("out_mp");
                row["seconds"] = json!(0.4);
                row["samples"] = json!(3);
            }
        }
        crate::speed_probe::item(&state, &row).unwrap();
    }
    let mut runtime = lock(&state.runtime).unwrap();
    assert!(crate::speed_probe::done(
        &mut runtime,
        &json!({"job_id":id})
    ));
    let progress = serde_json::to_value(runtime.speed_probe.as_ref().unwrap()).unwrap();
    assert_eq!(progress["done"], 3);
    assert_eq!(progress["state"], "done");
    assert_eq!(progress["items"][0]["state"], "missing");
    assert_eq!(progress["items"][1]["state"], "rejected");
    let rows = lock(&state.database).unwrap().speed_rows().unwrap();
    assert_eq!(rows.len(), 1);
    assert_eq!(
        rows[0].key.model_id.as_str(),
        items[2]["model_id"].as_str().unwrap()
    );
}

#[test]
fn apxh_10_benchmark_lists_only_eligible_neural_engine_routes() {
    let (_directory, state) = estimate_state();
    let app = tauri::test::mock_app();
    app.manage(state.clone());
    lock(&state.capabilities).unwrap().devices = vec![crate::types::DeviceInfo {
        id: "mps".into(),
        device_type: "mps".into(),
        neural_engine: true,
        ..Default::default()
    }];
    for model in &mut lock(&state.catalog).unwrap().models {
        model.installed = matches!(
            model.model_id.as_str(),
            "realplksr_nomoswebphoto_x4" | "span_photo_x4" | "fbcnn_color"
        );
        if model.model_id == "fbcnn_color" {
            model.shared_tile_statistics = true;
        }
    }
    let plan = serde_json::to_value(crate::benchmark_speeds::benchmark_plan(app.state()).unwrap())
        .unwrap();
    let rows = serde_json::to_value(
        crate::benchmark_speeds::speed_rows(app.state(), Some("neural-engine".into())).unwrap(),
    )
    .unwrap();
    // Three installed models on the GPU, plus the Neural Engine for SPAN and Best (RealPLKSR
    // runs there through Core ML); FBCNN shares its tile statistics here, so it gets no route.
    assert_eq!(plan["model_speeds"]["models"], 3);
    assert_eq!(plan["model_speeds"]["estimate"]["seconds"], 35.0);
    let rows = rows.as_array().unwrap();
    assert!(!rows.iter().any(|r| r["model_id"] == "fbcnn_color"));
    assert!(!rows.iter().any(|r| r["model_id"] == "denoise_realplksr_1x"));
    let mut installed: Vec<_> = rows
        .iter()
        .filter(|r| r["installed"] == true)
        .map(|r| r["model_id"].as_str().unwrap())
        .collect();
    installed.sort();
    assert_eq!(
        installed,
        vec!["realplksr_nomoswebphoto_x4", "span_photo_x4"]
    );
}

#[test]
fn apxh_12_stopping_a_probe_clears_the_running_item() {
    let (_directory, state, pipe) = host_probe_state();
    let id = crate::speed_probe::start_checked(
        &state,
        &crate::speed_probe::Scope::Start {
            media_ids: vec!["a".into()],
            input: Box::new(estimate_input(4)),
        },
    )
    .unwrap();
    pipe.try_recv().unwrap();
    start_jobs_checked(
        &state,
        StartBatchInput {
            media_ids: vec!["a".into()],
            ..estimate_input(4)
        },
    )
    .unwrap();
    let cancel: Value = serde_json::from_str(&pipe.try_recv().unwrap()).unwrap();
    assert_eq!(cancel["type"], "cancel_request");
    let mut runtime = lock(&state.runtime).unwrap();
    assert!(crate::speed_probe::done(
        &mut runtime,
        &json!({"job_id":id,"cancelled":true})
    ));
    let progress = serde_json::to_value(runtime.speed_probe.as_ref().unwrap()).unwrap();
    assert_eq!(progress["state"], "stopped");
    assert_eq!(progress["items"][0]["state"], "stopped");
    assert_eq!(progress["items"][1]["state"], "waiting");
    assert_eq!(progress["done"], 0);
}

#[test]
fn apxh_13_model_probe_clamps_the_reference_tile() {
    let (_directory, state, pipe) = host_probe_state();
    lock(&state.settings).unwrap().tile_size = 0;
    crate::speed_probe::start_checked(&state, &host_probe_scope("hat_s_x4")).unwrap();
    let request: Value = serde_json::from_str(&pipe.try_recv().unwrap()).unwrap();
    assert_eq!(request["data"]["items"][0]["tile"], 64);
}

#[test]
fn untiled_step_models_do_not_veto_512_px_tiles_while_unknown_tiled_models_still_do() {
    let catalog = crate::catalog::bundled_catalog().unwrap();
    let upscaler = catalog
        .models
        .iter()
        .find(|m| m.model_id == "localsr_best_x4_v1")
        .unwrap();
    let free_24g = 24u64 * 1024 * 1024 * 1024;

    // The five zero-VRAM untiled step models (and untiled Low light / Faces) must never clamp
    // a known tiled upscaler back to 256 px on a 24 GB card.
    for step_id in [
        "birefnet_general",
        "migan",
        "rawdenoise_treenet",
        "rawdenoise_treenet_xtrans",
        "localsr_diagnosis_v2",
        "cidnet_lowlight",
        "localsr_faces_x1",
    ] {
        let step_model = catalog
            .models
            .iter()
            .find(|m| m.model_id == step_id)
            .unwrap_or_else(|| panic!("missing catalog model {step_id}"));
        assert!(
            large_tile_fits(free_24g, false, 16, &[upscaler, step_model]),
            "untiled step {step_id} must not veto 512 px tiles on 24 GB free"
        );
    }

    // Only untiled steps with no tiled stage at all does not promote tile_size.
    let birefnet = catalog
        .models
        .iter()
        .find(|m| m.model_id == "birefnet_general")
        .unwrap();
    assert!(!large_tile_fits(free_24g, false, 16, &[birefnet]));

    // An unknown tiled stage (vram_estimate_mb == 0 on an upscale/restore model) MUST keep 256 px.
    let mut unknown_tiled = upscaler.clone();
    unknown_tiled.model_id = "custom_unknown_tiled".into();
    unknown_tiled.vram_estimate_mb = 0;
    assert!(!large_tile_fits(
        free_24g,
        false,
        16,
        &[upscaler, &unknown_tiled]
    ));

    // Verify both initial (`apply_effective_tile_size`) and queued (`tile_at_turn`) promotion
    // promote to 512 px when BiRefNet accompanies a known upscaler on 24 GB free.
    let (_directory, state) = estimate_state();
    {
        let mut caps = lock(&state.capabilities).unwrap();
        caps.devices = vec![crate::types::DeviceInfo {
            id: "cuda:0".into(),
            name: "GPU 24 GB".into(),
            device_type: "cuda".into(),
            total_memory: free_24g,
            free_memory: free_24g,
            ..Default::default()
        }];
    }
    let mut input = StartBatchInput {
        device: "cuda:0".into(),
        tile_size: DEFAULT_TILE_SIZE,
        safe_memory: false,
        halo: 16,
        ..estimate_input(4)
    };
    let selection = ModelSelection::Image {
        model_id: "localsr_best_x4_v1".into(),
        path: "/models/localsr_best_x4_v1.safetensors".into(),
        approved_checkpoint_sha256: None,
        preprocess: Vec::new(),
        step_models: vec![ResolvedStepModel {
            step: "remove_background".into(),
            model_id: "birefnet_general".into(),
            path: "/models/birefnet_general.safetensors".into(),
        }],
        native_scale: 4,
        skip_upscale: false,
        interpolation: None,
        audio_denoise: None,
    };
    apply_effective_tile_size(&state, &mut input, &selection).unwrap();
    assert_eq!(input.tile_size, AUTO_LARGE_TILE_SIZE);

    // Queued job (`tile_at_turn`) with BiRefNet step + upscaler promotes to 512 px.
    let queued_with_birefnet = json!({
        "type": "job_request",
        "data": {
            "device": "cuda:0",
            "tile_size": DEFAULT_TILE_SIZE,
            "safe_memory": false,
            "halo": 16,
            "neural_engine": false,
            "stages": [
                { "kind": "remove_background", "step": "remove_background", "model_id": "birefnet_general" },
                { "kind": "upscale", "role": "primary", "model_id": "localsr_best_x4_v1" }
            ]
        }
    });
    let promoted = tile_at_turn(&state, &queued_with_birefnet.to_string())
        .unwrap()
        .expect("queued job with BiRefNet + upscaler must promote to 512 px");
    let promoted_json: Value = serde_json::from_str(&promoted).unwrap();
    assert_eq!(promoted_json["data"]["tile_size"], AUTO_LARGE_TILE_SIZE);

    // Queued job with an unknown tiled stage stays at 256 px.
    let queued_with_unknown = json!({
        "type": "job_request",
        "data": {
            "device": "cuda:0",
            "tile_size": DEFAULT_TILE_SIZE,
            "safe_memory": false,
            "halo": 16,
            "neural_engine": false,
            "stages": [
                { "kind": "upscale", "role": "primary", "model_id": "custom_unlisted_model" }
            ]
        }
    });
    assert!(tile_at_turn(&state, &queued_with_unknown.to_string())
        .unwrap()
        .is_none());
}

#[test]
fn openvino_integrated_gpu_does_not_promote_tile_size_to_512() {
    let free_10g = 10 * 1024 * 1024 * 1024u64;
    let (_directory, state) = estimate_state();
    {
        let mut caps = lock(&state.capabilities).unwrap();
        caps.devices = vec![
            crate::types::DeviceInfo {
                id: "openvino:igpu".into(),
                name: "Intel(R) Graphics (iGPU) (OpenVINO)".into(),
                device_type: "openvino".into(),
                total_memory: 30 * 1024 * 1024 * 1024u64,
                free_memory: free_10g,
                is_integrated: true,
                recommended_tile_sizes: vec![64, 128],
                ..Default::default()
            },
            crate::types::DeviceInfo {
                id: "openvino:dgpu".into(),
                name: "Intel(R) Arc A770 (dGPU) (OpenVINO)".into(),
                device_type: "openvino".into(),
                total_memory: 16 * 1024 * 1024 * 1024u64,
                free_memory: free_10g,
                is_integrated: false,
                recommended_tile_sizes: vec![64, 128, 192, 256],
                ..Default::default()
            },
        ];
    }
    let selection = ModelSelection::Image {
        model_id: "localsr_best_x4_v1".into(),
        path: "/models/localsr_best_x4_v1.safetensors".into(),
        approved_checkpoint_sha256: None,
        preprocess: Vec::new(),
        step_models: Vec::new(),
        native_scale: 4,
        skip_upscale: false,
        interpolation: None,
        audio_denoise: None,
    };

    let mut igpu_input = StartBatchInput {
        device: "openvino:igpu".into(),
        tile_size: DEFAULT_TILE_SIZE,
        safe_memory: false,
        halo: 16,
        ..estimate_input(4)
    };
    apply_effective_tile_size(&state, &mut igpu_input, &selection).unwrap();
    assert_eq!(igpu_input.tile_size, DEFAULT_TILE_SIZE);

    let queued_igpu = json!({
        "type": "job_request",
        "data": {
            "device": "openvino:igpu",
            "tile_size": DEFAULT_TILE_SIZE,
            "safe_memory": false,
            "halo": 16,
            "neural_engine": false,
            "stages": [
                { "kind": "upscale", "role": "primary", "model_id": "localsr_best_x4_v1" }
            ]
        }
    });
    assert!(tile_at_turn(&state, &queued_igpu.to_string())
        .unwrap()
        .is_none());

    // Discrete OpenVINO GPU still promotes normally when memory allows.
    let mut dgpu_input = StartBatchInput {
        device: "openvino:dgpu".into(),
        tile_size: DEFAULT_TILE_SIZE,
        safe_memory: false,
        halo: 16,
        ..estimate_input(4)
    };
    apply_effective_tile_size(&state, &mut dgpu_input, &selection).unwrap();
    assert_eq!(dgpu_input.tile_size, AUTO_LARGE_TILE_SIZE);
}

mod c26_trash;
mod c27_save_destinations;

#[test]
fn open_bug_report_opens_normalized_url_without_tabs_or_newlines() {
    let expected = "https://github.com/HerRei/local-upscale/issues/new?template=bug_report.yml";
    for raw in [
        "https://github.com/HerRei/local-\tupscale/issues/new?template=bug_\nreport.yml",
        "\thttps://github.com/HerRei/local-upscale/issues/new?template=bug_report.yml\n",
    ] {
        let mut opened = None;
        open_bug_report_with(raw, |target| {
            opened = Some(target.to_owned());
            Ok(())
        })
        .unwrap();
        assert_eq!(opened.as_deref(), Some(expected));
        assert!(!opened.unwrap().contains(['\t', '\n', '\r']));
    }

    for invalid in [
        "https://example.com/HerRei/local-upscale/issues/new?template=bug_report.yml",
        "http://github.com/HerRei/local-upscale/issues/new?template=bug_report.yml",
        "https://github.com/HerRei/local-upscale/issues/new?template=other.yml",
        "https://user@github.com/HerRei/local-upscale/issues/new?template=bug_report.yml",
    ] {
        let mut called = false;
        assert!(open_bug_report_with(invalid, |_| {
            called = true;
            Ok(())
        })
        .is_err());
        assert!(!called, "invalid URL should never be opened: {invalid}");
    }
}

#[test]
fn bench_v4_start_request_and_no_installed_model_required() {
    let (_directory, state, pipe) = host_probe_state();
    // Ensure NO model is installed.
    for model in &mut lock(&state.catalog).unwrap().models {
        model.installed = false;
        model.installed_path = None;
    }
    let v4_engine = crate::types::EngineInfo {
        protocol_version: 1,
        minimum_protocol_version: 1,
        engine_id: "test".into(),
        engine_version: "0.8.0".into(),
        features: vec!["benchmark_v1".into(), "benchmark_v4".into()],
        model_formats: vec![],
        video_engines: vec![],
    };
    assert_eq!(benchmark_workload(Some(&v4_engine)).unwrap(), "v4");
    let v4_only_engine = crate::types::EngineInfo {
        features: vec!["benchmark_v4".into()],
        ..v4_engine.clone()
    };
    assert_eq!(benchmark_workload(Some(&v4_only_engine)).unwrap(), "v4");

    *lock(&state.engine).unwrap() = Some(v4_engine);
    start_benchmark_checked(&state, StartBenchmarkInput::default()).unwrap();
    let raw = pipe.try_recv().unwrap();
    let sent: serde_json::Value = serde_json::from_str(&raw).unwrap();
    assert_eq!(sent["type"], "benchmark_request");
    assert_eq!(sent["data"]["workload"], "v4");
    assert_eq!(sent["data"]["estimate_all"], true);
    assert_eq!(sent["data"]["model_id"], "bench_v4_pulse_64x8");
    assert_eq!(sent["data"]["model_name"], "LocalSR Benchmark v4");
    assert_eq!(sent["data"]["device"], "cpu");
    assert!(sent["data"]["model_path"]
        .as_str()
        .is_some_and(|p| !p.is_empty()));
    assert!(sent["data"].get("models").is_none());
    assert!(sent["data"].get("include_kandinsky").is_none());
    assert!(sent["data"].get("skip_model_speeds").is_none());

    // An old caller can still send model_speeds: false; v4 must time model types anyway.
    lock(&state.runtime).unwrap().take_active_job();
    lock(&state.worker.cancellation).unwrap().finish().unwrap();
    start_benchmark_checked(
        &state,
        StartBenchmarkInput {
            device: None,
            model_speeds: Some(false),
            kandinsky: Some(true),
            gpu_only: None,
        },
    )
    .unwrap();
    let raw = pipe.try_recv().unwrap();
    let sent: serde_json::Value = serde_json::from_str(&raw).unwrap();
    assert_eq!(sent["data"]["workload"], "v4");
    assert_eq!(sent["data"]["estimate_all"], true);
    assert!(sent["data"].get("include_kandinsky").is_none());
    assert!(sent["data"].get("gpu_only").is_none());

    // GPU-only is rejected when only a CPU is present, and forwarded when a GPU is available.
    lock(&state.runtime).unwrap().take_active_job();
    lock(&state.worker.cancellation).unwrap().finish().unwrap();
    lock(&state.capabilities).unwrap().devices = vec![crate::types::DeviceInfo {
        id: "cpu".into(),
        device_type: "cpu".into(),
        name: "CPU".into(),
        ..Default::default()
    }];
    assert!(start_benchmark_checked(
        &state,
        StartBenchmarkInput {
            gpu_only: Some(true),
            ..Default::default()
        },
    )
    .is_err());

    lock(&state.capabilities)
        .unwrap()
        .devices
        .push(crate::types::DeviceInfo {
            id: "mps".into(),
            device_type: "mps".into(),
            name: "Apple GPU".into(),
            ..Default::default()
        });
    // An older 0.8.0 engine advertising benchmark_v4 without benchmark_gpu_only must refuse gpu_only.
    assert!(start_benchmark_checked(
        &state,
        StartBenchmarkInput {
            gpu_only: Some(true),
            ..Default::default()
        },
    )
    .is_err());

    lock(&state.engine)
        .unwrap()
        .as_mut()
        .unwrap()
        .features
        .push("benchmark_gpu_only".into());
    start_benchmark_checked(
        &state,
        StartBenchmarkInput {
            gpu_only: Some(true),
            ..Default::default()
        },
    )
    .unwrap();
    let raw = pipe.try_recv().unwrap();
    let sent: serde_json::Value = serde_json::from_str(&raw).unwrap();
    assert_eq!(sent["data"]["gpu_only"], true);
    assert_eq!(
        lock(&state.runtime)
            .unwrap()
            .benchmark
            .as_ref()
            .and_then(|b| b.phases.iter().find(|p| p.id == "cleanup"))
            .map(|p| p.state.as_str()),
        Some("skipped")
    );

    // An engine with only benchmark_v1 keeps v3 and requires an installed preset model.
    lock(&state.runtime).unwrap().take_active_job();
    lock(&state.worker.cancellation).unwrap().finish().unwrap();
    *lock(&state.engine).unwrap() = Some(crate::types::EngineInfo {
        protocol_version: 1,
        minimum_protocol_version: 1,
        engine_id: "test".into(),
        engine_version: "0.7.0".into(),
        features: vec!["benchmark_v1".into()],
        model_formats: vec![],
        video_engines: vec![],
    });
    assert_eq!(
        benchmark_workload(lock(&state.engine).unwrap().as_ref()).unwrap(),
        "v3"
    );
    assert!(start_benchmark_checked(&state, StartBenchmarkInput::default()).is_err());
}

#[test]
fn ffmpeg_check_reads_the_helpers_last_json_line_and_refuses_anything_else() {
    let answer = parse_ffmpeg_check(
        b"a warning first\n{\"ok\": true, \"path\": \"/usr/bin/ffmpeg\", \"version\": \"7.1\", \"h264\": true, \"hevc\": true, \"prores\": false, \"error\": \"\"}\n",
    )
    .unwrap();
    assert_eq!(answer["version"], "7.1");
    assert_eq!(answer["ok"], true);
    let refused =
        parse_ffmpeg_check(b"{\"ok\": false, \"error\": \"no H.264 or HEVC encoder\"}").unwrap();
    assert_eq!(refused["ok"], false);
    assert!(parse_ffmpeg_check(b"").is_err());
    assert!(parse_ffmpeg_check(b"Traceback (most recent call last):\n").is_err());
    assert!(parse_ffmpeg_check(b"{\"path\": \"/usr/bin/ffmpeg\"}").is_err());
}

#[test]
fn ffmpeg_check_runs_only_a_program_the_host_found_or_was_shown() {
    let directory = tempfile::tempdir().unwrap();
    let state = AppState::from_paths(AppPaths::under(directory.path())).unwrap();
    assert!(state.programs.check("/tmp/not-granted/ffmpeg").is_err());
}

/// Kandinsky ImageSR 2.0 Flash (Labs): the 2B one-step photo model, behind the user's switch in
/// Settings › Labs.
mod flash {
    use super::*;
    use crate::catalog::{FLASH_FEATURE, FLASH_LABS_FEATURE};

    const FLASH_MODEL_ID: &str = "kandinsky_imagesr_2_flash_q8";

    /// The estimate state with Flash installed, the engine's features and the switch as given.
    fn flash_state(switch_on: bool) -> (tempfile::TempDir, Arc<AppState>, String) {
        let (directory, state) = estimate_state();
        let bundle = directory.path().join("kandinsky_imagesr_2_flash");
        fs::create_dir_all(&bundle).unwrap();
        let bundle = bundle.to_string_lossy().into_owned();
        for model in &mut lock(&state.catalog).unwrap().photo_models {
            if model.model_id == FLASH_MODEL_ID {
                model.installed = true;
                model.installed_path = Some(bundle.clone());
            }
        }
        {
            let mut engine = lock(&state.engine).unwrap();
            let features = &mut engine.as_mut().unwrap().features;
            features.push(PHOTO_BUNDLE_FEATURE.into());
            features.push(FLASH_FEATURE.into());
        }
        lock(&state.settings).unwrap().photo_flash = switch_on;
        (directory, state, bundle)
    }

    fn photo(scale: u32) -> StartBatchInput {
        StartBatchInput {
            media_ids: vec!["a".into()],
            model_id: FLASH_MODEL_ID.into(),
            output_scale: scale,
            ..input("upscale")
        }
    }

    #[test]
    fn the_catalog_lists_flash_as_its_own_labs_family_with_mit_and_apache_licences() {
        let catalog = crate::catalog::bundled_catalog().unwrap();
        let flash = crate::catalog::photo_model(&catalog, FLASH_MODEL_ID).unwrap();
        assert!(crate::catalog::is_flash(flash));
        assert_eq!(flash.engine_kind, "kandinsky_sr");
        assert!(flash.name.ends_with(" — Labs"));
        assert_eq!(flash.scales, [1, 2, 4]);
        assert_eq!(flash.license_name, "MIT AND Apache-2.0");
        assert_eq!(flash.min_unified_memory_gb, 24);
        assert_eq!(flash.min_vram_gb, 8);
        let q8 = crate::catalog::photo_model(&catalog, "kandinsky_imagesr_2_q8").unwrap();
        assert!(!crate::catalog::is_flash(q8));
    }

    #[test]
    fn a_flash_job_starts_only_once_the_labs_switch_is_on() {
        let (_directory, state, bundle) = flash_state(false);
        let refused = start_jobs_checked(&state, photo(2))
            .unwrap_err()
            .to_string();
        assert!(refused.contains("Settings › Labs"), "{refused}");
        assert!(lock(&state.database)
            .unwrap()
            .next_queued_job()
            .unwrap()
            .is_none());

        lock(&state.settings).unwrap().photo_flash = true;
        start_jobs_checked(&state, photo(2)).unwrap();
        let job = lock(&state.database)
            .unwrap()
            .next_queued_job()
            .unwrap()
            .unwrap();
        let request: serde_json::Value = serde_json::from_str(&job.request_json).unwrap();
        let primary = request["data"]["stages"]
            .as_array()
            .unwrap()
            .iter()
            .find(|stage| stage["role"] == "primary")
            .unwrap()
            .clone();
        assert_eq!(primary["model_id"], FLASH_MODEL_ID);
        assert_eq!(primary["model_path"], bundle.as_str());
    }

    #[test]
    fn the_preview_patch_runs_flash_only_once_the_labs_switch_is_on() {
        let (_directory, state, _bundle) = flash_state(false);
        let media = lock(&state.database)
            .unwrap()
            .get_media("a")
            .unwrap()
            .unwrap();
        let refused = patch_plan(&state, photo(2), &media)
            .err()
            .expect("the patch refuses Flash while its switch is off")
            .to_string();
        assert!(refused.contains("Settings › Labs"), "{refused}");
    }

    #[test]
    fn an_engine_without_flash_refuses_the_job() {
        let (_directory, state, _bundle) = flash_state(true);
        lock(&state.engine)
            .unwrap()
            .as_mut()
            .unwrap()
            .features
            .retain(|feature| feature != FLASH_FEATURE);
        let refused = start_jobs_checked(&state, photo(4))
            .unwrap_err()
            .to_string();
        assert!(
            refused.contains("cannot run Kandinsky ImageSR 2.0 Flash"),
            "{refused}"
        );
    }

    #[test]
    fn the_window_sees_flash_only_while_the_switch_is_on() {
        let (_directory, state, _bundle) = flash_state(false);
        let features = state.snapshot().unwrap().engine.unwrap().features;
        assert!(!features.iter().any(|f| f == FLASH_FEATURE));
        assert!(features.iter().any(|f| f == FLASH_LABS_FEATURE));
        // The 4B keeps its own feature either way.
        assert!(features.iter().any(|f| f == PHOTO_BUNDLE_FEATURE));

        apply_preference(&state, "photo_flash", &serde_json::json!(true)).unwrap();
        let features = state.snapshot().unwrap().engine.unwrap().features;
        assert!(features.iter().any(|f| f == FLASH_FEATURE));
        assert!(features.iter().any(|f| f == FLASH_LABS_FEATURE));

        // An engine that cannot run Flash offers no switch at all.
        lock(&state.engine)
            .unwrap()
            .as_mut()
            .unwrap()
            .features
            .retain(|feature| feature != FLASH_FEATURE);
        let features = state.snapshot().unwrap().engine.unwrap().features;
        assert!(!features
            .iter()
            .any(|f| f == FLASH_FEATURE || f == FLASH_LABS_FEATURE));
    }

    #[test]
    fn saving_settings_keeps_the_flash_switch_the_user_set_in_labs() {
        let (_directory, state, _bundle) = flash_state(false);
        let mut incoming = lock(&state.settings).unwrap().clone();
        incoming.photo_flash = true;
        save_settings_checked(&state, incoming).unwrap();
        assert!(!lock(&state.settings).unwrap().photo_flash);
        apply_preference(&state, "photo_flash", &serde_json::json!(true)).unwrap();
        assert!(lock(&state.settings).unwrap().photo_flash);
        assert!(apply_preference(&state, "photo_flash", &serde_json::json!("yes")).is_err());
        assert!(!UiSettings::default().photo_flash);
    }
}

/// Recover (Labs): SeedVR2-3B Q4 on single photos, behind the user's switch in Settings › Labs.
mod recover {
    use super::*;
    use crate::catalog::{RECOVER_FEATURE, RECOVER_LABS_FEATURE, RECOVER_MODEL_ID};

    /// The estimate state with Recover installed, the engine's feature and the switch as given.
    fn recover_state(switch_on: bool) -> (tempfile::TempDir, Arc<AppState>, String) {
        let (directory, state) = estimate_state();
        let bundle = directory.path().join("seedvr2_3b");
        fs::create_dir_all(&bundle).unwrap();
        let bundle = bundle.to_string_lossy().into_owned();
        for model in &mut lock(&state.catalog).unwrap().photo_models {
            if model.model_id == RECOVER_MODEL_ID {
                model.installed = true;
                model.installed_path = Some(bundle.clone());
            }
        }
        lock(&state.engine)
            .unwrap()
            .as_mut()
            .unwrap()
            .features
            .push(RECOVER_FEATURE.into());
        lock(&state.settings).unwrap().photo_recover = switch_on;
        (directory, state, bundle)
    }

    fn photo(scale: u32) -> StartBatchInput {
        StartBatchInput {
            media_ids: vec!["a".into()],
            model_id: RECOVER_MODEL_ID.into(),
            output_scale: scale,
            ..input("upscale")
        }
    }

    #[test]
    fn the_catalog_lists_recover_as_a_labs_photo_bundle_on_the_video_q4_files() {
        let catalog = crate::catalog::bundled_catalog().unwrap();
        let recover = crate::catalog::photo_model(&catalog, RECOVER_MODEL_ID).unwrap();
        let video = catalog
            .video_models
            .iter()
            .find(|model| model.model_id == "seedvr2_3b_q4")
            .unwrap();
        assert_eq!(recover.engine_kind, crate::catalog::RECOVER_ENGINE_KIND);
        assert_eq!(recover.family, video.family);
        let names = |m: &crate::types::CatalogVideoModel| {
            m.files
                .iter()
                .map(|f| (f.filename.clone(), f.sha256.clone()))
                .collect::<Vec<_>>()
        };
        assert_eq!(names(recover), names(video));
        assert_eq!(recover.scales, [1, 2, 4]);
        assert!(recover.parameters.is_empty());
        assert_eq!(recover.license_name, "Apache-2.0");
        assert!(crate::catalog::photo_model_runs_at_1x(RECOVER_MODEL_ID));
        assert!(!catalog
            .models
            .iter()
            .any(|model| model.model_id == "localsr_recover_klein_x4"));
    }

    #[test]
    fn a_recover_job_starts_only_once_the_labs_switch_is_on() {
        let (_directory, state, bundle) = recover_state(false);
        let refused = start_jobs_checked(&state, photo(2))
            .unwrap_err()
            .to_string();
        assert!(refused.contains("Settings › Labs"), "{refused}");
        assert!(lock(&state.database)
            .unwrap()
            .next_queued_job()
            .unwrap()
            .is_none());

        lock(&state.settings).unwrap().photo_recover = true;
        start_jobs_checked(&state, photo(2)).unwrap();
        let job = lock(&state.database)
            .unwrap()
            .next_queued_job()
            .unwrap()
            .unwrap();
        let request: serde_json::Value = serde_json::from_str(&job.request_json).unwrap();
        let primary = request["data"]["stages"]
            .as_array()
            .unwrap()
            .iter()
            .find(|stage| stage["role"] == "primary")
            .unwrap()
            .clone();
        assert_eq!(primary["model_id"], RECOVER_MODEL_ID);
        assert_eq!(primary["model_path"], bundle.as_str());
    }

    #[test]
    fn an_engine_without_recover_refuses_the_job() {
        let (_directory, state, _bundle) = recover_state(true);
        lock(&state.engine)
            .unwrap()
            .as_mut()
            .unwrap()
            .features
            .retain(|feature| feature != RECOVER_FEATURE);
        let refused = start_jobs_checked(&state, photo(4))
            .unwrap_err()
            .to_string();
        assert!(refused.contains("cannot run Recover"), "{refused}");
    }

    #[test]
    fn the_preview_patch_never_runs_recover() {
        let (_directory, state, _bundle) = recover_state(true);
        let media = lock(&state.database)
            .unwrap()
            .get_media("a")
            .unwrap()
            .unwrap();
        let refused = patch_plan(&state, photo(2), &media)
            .err()
            .expect("the patch refuses Recover")
            .to_string();
        assert!(refused.contains("preview patch"), "{refused}");
    }

    #[test]
    fn the_window_sees_recover_only_while_the_switch_is_on() {
        let (_directory, state, _bundle) = recover_state(false);
        let features = state.snapshot().unwrap().engine.unwrap().features;
        assert!(!features.iter().any(|f| f == RECOVER_FEATURE));
        assert!(features.iter().any(|f| f == RECOVER_LABS_FEATURE));

        apply_preference(&state, "photo_recover", &serde_json::json!(true)).unwrap();
        let features = state.snapshot().unwrap().engine.unwrap().features;
        assert!(features.iter().any(|f| f == RECOVER_FEATURE));
        assert!(features.iter().any(|f| f == RECOVER_LABS_FEATURE));

        // An engine without SeedVR2 offers no switch at all.
        lock(&state.engine)
            .unwrap()
            .as_mut()
            .unwrap()
            .features
            .retain(|feature| feature != RECOVER_FEATURE);
        let features = state.snapshot().unwrap().engine.unwrap().features;
        assert!(!features
            .iter()
            .any(|f| f == RECOVER_FEATURE || f == RECOVER_LABS_FEATURE));
    }

    #[test]
    fn saving_settings_keeps_the_switch_the_user_set_in_labs() {
        let (_directory, state, _bundle) = recover_state(false);
        let mut incoming = lock(&state.settings).unwrap().clone();
        incoming.photo_recover = true;
        save_settings_checked(&state, incoming).unwrap();
        assert!(!lock(&state.settings).unwrap().photo_recover);
        apply_preference(&state, "photo_recover", &serde_json::json!(true)).unwrap();
        assert!(lock(&state.settings).unwrap().photo_recover);
        assert!(apply_preference(&state, "photo_recover", &serde_json::json!("yes")).is_err());
        assert!(!UiSettings::default().photo_recover);
    }

    #[test]
    fn removing_recover_removes_the_files_it_shares_with_seedvr2_q4_unless_fp16_needs_the_vae() {
        for fp16_installed in [false, true] {
            let (_directory, state, _bundle) = recover_state(true);
            let folder = state.model_root().join("seedvr2_3b");
            fs::create_dir_all(&folder).unwrap();
            let dit = folder.join("seedvr2_ema_3b-Q4_K_M.gguf");
            let vae = folder.join("ema_vae_fp16.safetensors");
            for file in [&dit, &vae] {
                fs::write(file, b"model data").unwrap();
            }
            for model in &mut lock(&state.catalog).unwrap().video_models {
                if model.model_id == "seedvr2_3b_q4"
                    || (fp16_installed && model.model_id == "seedvr2_3b")
                {
                    model.installed = true;
                }
            }
            assert!(remove_catalog_bundle(&state, RECOVER_MODEL_ID).unwrap());
            assert!(!dit.exists(), "Recover and SeedVR2-3B Q4 are one install");
            assert_eq!(vae.exists(), fp16_installed, "fp16 {fp16_installed}");
        }
    }

    #[test]
    fn nothing_is_prepared_for_recover_before_a_job() {
        let (_directory, state, _bundle) = recover_state(true);
        {
            let mut settings = lock(&state.settings).unwrap();
            settings.task = "upscale".into();
            settings.quality = "custom".into();
            settings.selected_model_id = RECOVER_MODEL_ID.into();
            settings.output_scale = 2;
        }
        lock(&state.engine)
            .unwrap()
            .as_mut()
            .unwrap()
            .features
            .push("model_prepare_extended".into());
        assert!(prepare_request(&state).unwrap().is_none());
    }
}

/// Live ×2 (Labs): fast 2× video on the Neural Engine, behind its switch in Settings › Labs.
mod live_video {
    use super::*;
    use crate::catalog::{LIVE_ENGINE_KIND, LIVE_LABS_FEATURE};

    const LIVE_MODEL_ID: &str = "localsr_live_x2_v1";

    fn live_input() -> StartBatchInput {
        let mut video = input("video");
        video.video_model_id = LIVE_MODEL_ID.into();
        video
    }

    #[test]
    fn the_catalog_lists_live_as_a_shield_video_bundle_of_the_live_engine() {
        let catalog = crate::catalog::bundled_catalog().unwrap();
        let live = catalog
            .video_models
            .iter()
            .find(|model| model.model_id == LIVE_MODEL_ID)
            .unwrap();
        assert_eq!(live.engine_kind, LIVE_ENGINE_KIND);
        assert_eq!(live.license_name, "PolyForm-Shield-1.0.0");
        assert_eq!(
            LIVE_ENGINE_KIND
                .parse::<crate::protocol::VideoModelKind>()
                .unwrap(),
            crate::protocol::VideoModelKind::LiveAne
        );
    }

    #[test]
    fn a_live_job_starts_only_while_the_switch_is_on() {
        let catalog = crate::catalog::bundled_catalog().unwrap();
        let mut settings = UiSettings::default();
        assert!(!settings.live_video);
        let refused = validate_live_labs(&catalog, &live_input(), &settings)
            .unwrap_err()
            .to_string();
        assert!(refused.contains("Settings › Labs"), "{refused}");
        settings.live_video = true;
        assert!(validate_live_labs(&catalog, &live_input(), &settings).is_ok());
        // Other video models never ask for the switch.
        let mut other = input("video");
        other.video_model_id = "seedvr2_3b".into();
        assert!(validate_live_labs(&catalog, &other, &UiSettings::default()).is_ok());
    }

    #[test]
    fn starting_a_live_job_with_the_switch_off_is_refused() {
        // Start, Try others, the estimate and the preview patch all check through here.
        let (_directory, state) = estimate_state();
        for scope in [StartScope::Job, StartScope::Patch] {
            let refused = prepare_start_input(&state, &mut live_input(), scope)
                .unwrap_err()
                .to_string();
            assert!(refused.contains("Settings › Labs"), "{refused}");
        }
    }

    #[test]
    fn the_window_sees_the_live_engine_only_while_the_switch_is_on() {
        let (_directory, state) = estimate_state();
        lock(&state.engine)
            .unwrap()
            .as_mut()
            .unwrap()
            .video_engines
            .push(LIVE_ENGINE_KIND.into());
        let engine = state.snapshot().unwrap().engine.unwrap();
        assert!(!engine
            .video_engines
            .iter()
            .any(|kind| kind == LIVE_ENGINE_KIND));
        assert!(engine.features.iter().any(|f| f == LIVE_LABS_FEATURE));

        apply_preference(&state, "live_video", &serde_json::json!(true)).unwrap();
        let engine = state.snapshot().unwrap().engine.unwrap();
        assert!(engine
            .video_engines
            .iter()
            .any(|kind| kind == LIVE_ENGINE_KIND));
        assert!(engine.features.iter().any(|f| f == LIVE_LABS_FEATURE));

        // An engine without the live mode (not Apple silicon) offers no switch at all.
        lock(&state.engine)
            .unwrap()
            .as_mut()
            .unwrap()
            .video_engines
            .retain(|kind| kind != LIVE_ENGINE_KIND);
        let engine = state.snapshot().unwrap().engine.unwrap();
        assert!(!engine.features.iter().any(|f| f == LIVE_LABS_FEATURE));
    }

    #[test]
    fn the_window_lists_live_only_while_the_switch_is_on_or_once_installed() {
        let (_directory, state) = estimate_state();
        let listed = |state: &AppState| {
            state
                .snapshot()
                .unwrap()
                .catalog
                .video_models
                .iter()
                .any(|model| model.model_id == LIVE_MODEL_ID)
        };
        assert!(lock(&state.catalog)
            .unwrap()
            .video_models
            .iter()
            .any(|model| model.model_id == LIVE_MODEL_ID));
        assert!(!listed(&state));
        apply_preference(&state, "live_video", &serde_json::json!(true)).unwrap();
        assert!(listed(&state));
        apply_preference(&state, "live_video", &serde_json::json!(false)).unwrap();
        for model in &mut lock(&state.catalog).unwrap().video_models {
            if model.model_id == LIVE_MODEL_ID {
                model.installed = true;
            }
        }
        assert!(listed(&state));
    }

    #[test]
    fn saving_settings_keeps_the_live_switch_the_user_set_in_labs() {
        let (_directory, state) = estimate_state();
        let mut incoming = lock(&state.settings).unwrap().clone();
        incoming.live_video = true;
        save_settings_checked(&state, incoming).unwrap();
        assert!(!lock(&state.settings).unwrap().live_video);
        apply_preference(&state, "live_video", &serde_json::json!(true)).unwrap();
        assert!(lock(&state.settings).unwrap().live_video);
        assert!(apply_preference(&state, "live_video", &serde_json::json!("yes")).is_err());
    }
}

#[test]
fn a_picked_output_folder_with_little_room_says_how_much_a_job_may_use() {
    // A2-12: the window warns at the pick, not first at the start.
    let stick = crate::disk_room::Volume {
        free: 34_000_000,
        total: 33_554_432,
        system: false,
    };
    assert_eq!(output_folder_room_on(&stick), Some(18_000_000));
    let roomy = crate::disk_room::Volume {
        free: 200_000_000_000,
        total: 4_000_000_000_000,
        system: false,
    };
    assert_eq!(output_folder_room_on(&roomy), None);
    let mut system = crate::disk_room::Volume {
        free: 0,
        total: 500_000_000_000,
        system: true,
    };
    system.free = crate::disk_room::reserve(&system) + 300_000_000;
    assert_eq!(output_folder_room_on(&system), Some(300_000_000));
}

#[test]
fn video_comparison_target_resolves_folder_and_first_frame_image_sequences_with_rate() {
    let directory = tempfile::tempdir().unwrap();
    let canonical_root = fs::canonicalize(directory.path()).unwrap();
    let (state, _models) = trial_state(&canonical_root.join("app"), 1, upscaler);

    for (index, use_first_frame) in [false, true].into_iter().enumerate() {
        let seq_dir = canonical_root.join(format!("seq_{index}"));
        fs::create_dir(&seq_dir).unwrap();
        let first = seq_dir.join("frame_0001.png");
        fs::write(&first, b"\x89PNG\r\n\x1a\n").unwrap();
        fs::write(seq_dir.join("frame_0002.png"), b"\x89PNG\r\n\x1a\n").unwrap();
        let source = if use_first_frame {
            first.as_path()
        } else {
            seq_dir.as_path()
        };
        let encoded = insert_image_sequence(&state, source).unwrap();
        let media_id = {
            let db = lock(&state.database).unwrap();
            db.update_media_probe(
                &encoded,
                "video",
                64,
                48,
                2,
                24.0,
                2.0 / 24.0,
                "prev",
                "",
                "",
                false,
                "progressive",
            )
            .unwrap();
            let id = db.get_media_by_path(&encoded).unwrap().unwrap().id;
            db.set_image_sequence_fps(&id, Some(24.0)).unwrap();
            id
        };

        let out_mp4 = canonical_root.join(format!("frame_0001_video_2x_{index}.mp4"));
        fs::write(&out_mp4, b"fake mp4").unwrap();
        let job_id = format!("seq-job-{index}");
        {
            let db = lock(&state.database).unwrap();
            db.insert_job(&job_id, &media_id, "{}").unwrap();
            db.finish_job(&job_id, "completed", &out_mp4.to_string_lossy(), "")
                .unwrap();
        }

        let target = resolve_video_comparison_target(&state, &media_id, Some(&job_id)).unwrap();
        assert_eq!(target.original, fs::canonicalize(source).unwrap());
        assert_eq!(target.enhanced, Some(out_mp4));
        assert!(target.image_sequence);
        assert_eq!(target.sequence_fps, Some(24.0));
    }
}

fn write_valid_safetensors(path: &Path) {
    let header = br#"{"lora_down.weight":{"dtype":"F16","shape":[2,2],"data_offsets":[0,8]}}"#;
    let mut bytes = Vec::with_capacity(8 + header.len() + 8);
    bytes.extend_from_slice(&(header.len() as u64).to_le_bytes());
    bytes.extend_from_slice(header);
    bytes.extend_from_slice(&[0_u8; 8]);
    fs::write(path, bytes).unwrap();
}

#[test]
fn user_loras_validate_grant_deduplicate_cap_and_resolve_for_preview_and_edit() {
    let directory = tempfile::tempdir().unwrap();
    let canonical_root = fs::canonicalize(directory.path()).unwrap();
    let (state, _models) = trial_state(&canonical_root.join("app"), 1, upscaler);

    let lora_dir = canonical_root.join("loras");
    fs::create_dir(&lora_dir).unwrap();
    let mut valid_paths = Vec::new();
    for index in 0..7 {
        let p = lora_dir.join(format!("style_{index}.safetensors"));
        write_valid_safetensors(&p);
        valid_paths.push(p);
    }
    let bad_ext = lora_dir.join("notes.txt");
    fs::write(&bad_ext, b"plain text").unwrap();
    let bad_header = lora_dir.join("corrupt.safetensors");
    fs::write(&bad_header, b"not a safetensors header").unwrap();

    // Mixed selection: rejects wrong extension, invalid header, duplicate, and > 6 cap.
    let result = add_edit_user_loras_checked(
        &state,
        vec![
            valid_paths[0].clone(),
            bad_ext.clone(),
            bad_header.clone(),
            valid_paths[0].clone(),
            valid_paths[1].clone(),
            valid_paths[2].clone(),
            valid_paths[3].clone(),
            valid_paths[4].clone(),
            valid_paths[5].clone(),
            valid_paths[6].clone(),
        ],
    )
    .unwrap();
    assert_eq!(result.added.len(), crate::editing::MAX_USER_LORAS);
    let codes: Vec<&str> = result.errors.iter().map(|e| e.code.as_str()).collect();
    assert_eq!(
        codes,
        vec!["wrong_extension", "invalid", "duplicate", "over_limit"]
    );
    // Error names expose basenames only, never parent directories.
    assert!(result
        .errors
        .iter()
        .all(|e| !e.name.contains(std::path::MAIN_SEPARATOR)));
    assert!(state.grants.check_model_file(&valid_paths[0]).is_ok());

    // Weight update clamps/rounds and persists in session state.
    let first_id = result.added[0].id.clone();
    set_edit_user_lora_weight_checked(&state, &first_id, 0.754).unwrap();
    assert!(set_edit_user_lora_weight_checked(&state, &first_id, 2.5).is_err());
    assert!(set_edit_user_lora_weight_checked(&state, &first_id, -0.1).is_err());
    let snapshot = state.snapshot().unwrap();
    assert_eq!(snapshot.edit.user_loras[0].weight, 0.75);
    assert!(!snapshot.edit.user_loras[0].missing);

    // Preview resolution injects host-owned sizes for sd-cli models and strips them for Kandinsky.
    let models = crate::editing::catalog_in(&state.model_root()).unwrap();
    let mut flux_candidate = serde_json::json!({
        "model_id": "flux2_klein_4b_q4_0",
        "user_lora_ids": [first_id],
        "user_loras": [{"path": "/untrusted/evil.safetensors", "weight": 1.0}]
    });
    user_lora_preview_input(&state, &mut flux_candidate, false, &models).unwrap();
    assert!(flux_candidate.get("user_lora_ids").is_none());
    let preview_loras = flux_candidate["user_loras"].as_array().unwrap();
    assert_eq!(preview_loras.len(), 1);
    assert_eq!(preview_loras[0]["filename"], "style_0.safetensors");
    assert!(preview_loras[0]["size_bytes"].as_u64().unwrap() > 0);

    let mut kandinsky_candidate = serde_json::json!({
        "model_id": "kandinsky_5_i2i_lite_int8",
        "user_lora_ids": [first_id]
    });
    user_lora_preview_input(&state, &mut kandinsky_candidate, false, &models).unwrap();
    assert!(kandinsky_candidate.get("user_loras").is_none());

    // Engine feature gating, Kandinsky refusal, and missing-file refusal.
    let flux_model = models
        .iter()
        .find(|m| m.model_id == "flux2_klein_4b_q4_0")
        .unwrap();
    let kand_model = models
        .iter()
        .find(|m| m.model_id == "kandinsky_5_i2i_lite_int8")
        .unwrap();
    lock(&state.engine)
        .unwrap()
        .replace(crate::types::EngineInfo {
            protocol_version: 1,
            minimum_protocol_version: 1,
            engine_id: "test".into(),
            engine_version: "0.8.1".into(),
            features: vec!["image_edit".into()],
            model_formats: vec![".safetensors".into()],
            video_engines: vec![],
        });
    let req_loras = vec![crate::editing::StartEditLoraInput {
        id: first_id.clone(),
        weight: 0.75,
    }];
    assert!(resolve_edit_user_loras(&state, &req_loras, flux_model).is_err());

    lock(&state.engine)
        .unwrap()
        .as_mut()
        .unwrap()
        .features
        .push(EDIT_USER_LORAS_FEATURE.into());
    assert!(resolve_edit_user_loras(&state, &req_loras, kand_model).is_err());
    let resolved = resolve_edit_user_loras(&state, &req_loras, flux_model).unwrap();
    assert_eq!(resolved.len(), 1);
    assert_eq!(resolved[0].0.weight, 0.75);

    // request_model_paths picks up user_loras paths for grant holds & queue admission.
    let fake_req = serde_json::json!({
        "type": "edit_job_request",
        "data": {
            "user_loras": [{"path": valid_paths[0].to_string_lossy(), "weight": 0.75}]
        }
    });
    assert!(request_model_paths(&fake_req).contains(&valid_paths[0]));
    assert!(queued_engine_refusal(&state, &fake_req).is_none());
    lock(&state.engine)
        .unwrap()
        .as_mut()
        .unwrap()
        .features
        .retain(|f| f != EDIT_USER_LORAS_FEATURE);
    assert_eq!(
        queued_engine_refusal(&state, &fake_req),
        Some(EDIT_USER_LORAS_UNSUPPORTED)
    );

    // Deleting the file marks it missing in snapshot and blocks resolution.
    fs::remove_file(&valid_paths[0]).unwrap();
    let after_delete = state.snapshot().unwrap();
    assert!(after_delete.edit.user_loras[0].missing);
    lock(&state.engine)
        .unwrap()
        .as_mut()
        .unwrap()
        .features
        .push(EDIT_USER_LORAS_FEATURE.into());
    assert!(resolve_edit_user_loras(&state, &req_loras, flux_model).is_err());

    remove_edit_user_lora_checked(&state, &first_id).unwrap();
    assert_eq!(
        state.snapshot().unwrap().edit.user_loras.len(),
        crate::editing::MAX_USER_LORAS - 1
    );
}
