use super::*;
use crate::test_sparse::SparseLen;
use base64::Engine;

#[test]
fn shutdown_supervisor_cleans_scratch() {
    let directory = tempfile::tempdir().unwrap();
    let worker = crate::state::WorkerControl::default();
    let mut message =
        json!({"type":"job_request", "data":{"output_path":directory.path().join("output.png")}});
    worker
        .cancellation
        .lock()
        .unwrap()
        .prepare("job", &mut message)
        .unwrap();
    let scratch = std::path::PathBuf::from(message["data"]["scratch_directory"].as_str().unwrap());
    std::fs::write(scratch.join("partial"), b"unfinished").unwrap();
    worker.shutting_down.store(true, Ordering::SeqCst);
    assert!(supervisor_should_return(&worker, 0));
    assert!(!scratch.exists(), "shutdown must remove scratch");
}

#[test]
fn the_apple_gpu_reports_whether_the_neural_engine_is_available() {
    let mut reported = serde_json::json!({
        "id": "mps",
        "type": "mps",
        "name": "Apple GPU (Metal)",
        "total_memory": 1,
        "free_memory": 1,
        "supports_fp16": true,
        "recommended_tile_sizes": [256],
        "neural_engine": true
    });
    assert!(
        serde_json::from_value::<DeviceInfo>(reported.clone())
            .unwrap()
            .neural_engine
    );
    reported.as_object_mut().unwrap().remove("neural_engine");
    assert!(
        !serde_json::from_value::<DeviceInfo>(reported)
            .unwrap()
            .neural_engine
    );
}

#[test]
fn a_new_installation_starts_on_the_gpu_and_ranks_directml_adapters() {
    let device = |id: &str| DeviceInfo {
        id: id.into(),
        ..DeviceInfo::default()
    };
    assert_eq!(
        first_run_device(&[device("cpu"), device("mps")]).as_deref(),
        Some("mps")
    );
    assert_eq!(
        first_run_device(&[device("cpu"), device("cuda:0")]).as_deref(),
        Some("cuda:0")
    );
    assert_eq!(
        first_run_device(&[device("cpu"), device("directml:0")]).as_deref(),
        Some("directml:0")
    );
    let adapter = |id: &str, integrated, total_memory| DeviceInfo {
        id: id.into(),
        is_integrated: integrated,
        total_memory,
        ..DeviceInfo::default()
    };
    assert_eq!(
        first_run_device(&[
            adapter("directml:0", true, 64),
            adapter("directml:1", false, 8),
            adapter("directml:2", false, 16),
        ])
        .as_deref(),
        Some("directml:2")
    );
    assert_eq!(first_run_device(&[device("cpu")]), None);
    // VERIFIED #16: fallback includes Intel XPU (same tier as CUDA/MPS) and OpenVINO (beside DirectML).
    assert_eq!(
        first_run_device(&[
            device("cpu"),
            adapter("directml:0", false, 8),
            adapter("xpu:0", false, 16),
        ])
        .as_deref(),
        Some("xpu:0")
    );
    assert_eq!(
        first_run_device(&[
            device("cpu"),
            adapter("openvino:GPU.0", true, 16),
            adapter("openvino:GPU.1", false, 8),
        ])
        .as_deref(),
        Some("openvino:GPU.1")
    );
}

#[test]
fn first_run_falls_back_to_an_openvino_npu_without_a_gpu() {
    let cpu = DeviceInfo {
        id: "cpu".into(),
        device_type: "cpu".into(),
        ..DeviceInfo::default()
    };
    let npu = DeviceInfo {
        id: "openvino:NPU".into(),
        device_type: "npu".into(),
        ..DeviceInfo::default()
    };
    assert_eq!(
        first_run_device(&[cpu, npu]).as_deref(),
        Some("openvino:NPU")
    );
}

#[test]
fn automatic_hardware_starts_as_the_default_and_survives_an_early_settings_save() {
    let directory = tempfile::tempdir().unwrap();
    let paths = crate::paths::AppPaths::under(directory.path());
    let first = Arc::new(AppState::from_paths(paths.clone()).unwrap());
    assert!(lock(&first.settings).unwrap().automatic_device);
    // Setup or another settings write may run before the first hardware report.
    first.persist_settings().unwrap();
    let restarted = Arc::new(AppState::from_paths(paths.clone()).unwrap());
    let mut early_settings = lock(&restarted.settings).unwrap().clone();
    report_automatic_hardware(&restarted, "directml:0", true);
    let saved = crate::settings::load(&paths).0;
    assert_eq!(saved.device_id, "directml:0");
    assert!(saved.automatic_device);
    assert!(saved.automatic_device_migrated);

    // A save from a window that still has the pre-detection settings preserves the migration.
    early_settings.jpeg_quality = 92;
    crate::commands::save_settings_checked(&restarted, early_settings).unwrap();
    let saved = crate::settings::load(&paths).0;
    assert_eq!(saved.device_id, "directml:0");
    assert!(saved.automatic_device);
    assert!(saved.automatic_device_migrated);
    assert_eq!(saved.jpeg_quality, 92);
}

fn report_automatic_hardware(state: &Arc<AppState>, choice: &str, supported: bool) {
    report_hardware(
        state,
        &["cpu", "directml:0", "directml:1"],
        choice,
        supported,
    );
}

fn report_hardware(state: &Arc<AppState>, ids: &[&str], choice: &str, supported: bool) {
    *lock(&state.engine).unwrap() = Some(EngineInfo {
        protocol_version: PROTOCOL_VERSION,
        minimum_protocol_version: PROTOCOL_VERSION,
        engine_id: "test".into(),
        engine_version: "0.8.0".into(),
        features: if supported {
            vec!["automatic_device".into()]
        } else {
            vec![]
        },
        model_formats: vec![],
        video_engines: vec![],
    });
    let capabilities = CapabilityInfo {
        system_ram_total: 16 * 1024 * 1024 * 1024,
        devices: ids
            .iter()
            .map(|id| DeviceInfo {
                id: (*id).into(),
                ..DeviceInfo::default()
            })
            .collect(),
        device_choice: Some(crate::types::DeviceChoice {
            device_id: choice.into(),
            code: if choice == "cpu" && ids.len() == 1 {
                "only_device"
            } else if choice == "cpu" {
                "cpu_faster"
            } else {
                "picked"
            }
            .into(),
            slower_name: None,
            ..Default::default()
        }),
        ..CapabilityInfo::default()
    };
    apply_worker_envelope(state, &envelope("capabilities_info", json!(capabilities))).unwrap();
}

#[test]
fn automatic_hardware_follows_engine_switch() {
    let directory = tempfile::tempdir().unwrap();
    let paths = crate::paths::AppPaths::under(directory.path());
    let state = Arc::new(AppState::from_paths(paths.clone()).unwrap());
    report_automatic_hardware(&state, "directml:0", true);
    assert_eq!(crate::settings::load(&paths).0.device_id, "directml:0");

    state.choose_device.store(true, Ordering::SeqCst);
    report_hardware(&state, &["cpu", "cuda:0"], "cuda:0", true);
    let saved = crate::settings::load(&paths).0;
    let job_device = crate::commands::resolve_device(&state, &saved.device_id).unwrap();
    assert_eq!(
        (saved.device_id.as_str(), job_device.as_str()),
        ("cuda:0", "cuda:0")
    );
    assert!(saved.automatic_device);
    assert!(saved.automatic_device_migrated);
}

#[test]
fn automatic_hardware_follows_adapter_reorder() {
    let directory = tempfile::tempdir().unwrap();
    let paths = crate::paths::AppPaths::under(directory.path());
    let state = Arc::new(AppState::from_paths(paths.clone()).unwrap());
    report_automatic_hardware(&state, "directml:1", true);
    assert_eq!(crate::settings::load(&paths).0.device_id, "directml:1");

    report_automatic_hardware(&state, "directml:0", true);
    let saved = crate::settings::load(&paths).0;
    assert_eq!(saved.device_id, "directml:0");
    assert!(saved.automatic_device);
}

#[test]
fn automatic_hardware_skips_crashed_device_while_manual_choice_stays() {
    let directory = tempfile::tempdir().unwrap();
    let paths = crate::paths::AppPaths::under(directory.path());
    let state = Arc::new(AppState::from_paths(paths.clone()).unwrap());
    report_hardware(
        &state,
        &["openvino:0", "directml:0", "cpu"],
        "openvino:0",
        true,
    );
    assert_eq!(crate::settings::load(&paths).0.device_id, "openvino:0");
    assert!(crate::settings::load(&paths).0.automatic_device);

    // Engine records a crash on openvino:0 and reports directml:0 as next-best.
    let skipped_caps = CapabilityInfo {
        system_ram_total: 16 * 1024 * 1024 * 1024,
        devices: ["openvino:0", "directml:0", "cpu"]
            .iter()
            .map(|id| DeviceInfo {
                id: (*id).into(),
                ..DeviceInfo::default()
            })
            .collect(),
        device_choice: Some(crate::types::DeviceChoice {
            device_id: "directml:0".into(),
            code: "picked".into(),
            skipped_device_id: Some("openvino:0".into()),
            skipped_name: Some("Intel UHD Graphics 620 (OpenVINO)".into()),
            skipped_recorded: Some("2026-12-21T23:00:00+00:00".into()),
            ..Default::default()
        }),
        ..CapabilityInfo::default()
    };
    apply_worker_envelope(&state, &envelope("capabilities_info", json!(skipped_caps))).unwrap();
    let saved = crate::settings::load(&paths).0;
    assert_eq!(saved.device_id, "directml:0");
    assert!(saved.automatic_device);
    let stored_choice = lock(&state.capabilities)
        .unwrap()
        .device_choice
        .clone()
        .unwrap();
    assert_eq!(
        stored_choice.skipped_device_id.as_deref(),
        Some("openvino:0")
    );
    assert_eq!(
        stored_choice.skipped_name.as_deref(),
        Some("Intel UHD Graphics 620 (OpenVINO)")
    );

    // Manual override to openvino:0 stays saved even when another skipped report arrives.
    let mut manual = saved;
    manual.device_id = "openvino:0".into();
    manual.automatic_device = false;
    crate::commands::save_settings_checked(&state, manual).unwrap();
    apply_worker_envelope(&state, &envelope("capabilities_info", json!(skipped_caps))).unwrap();
    let after_manual = crate::settings::load(&paths).0;
    assert_eq!(after_manual.device_id, "openvino:0");
    assert!(!after_manual.automatic_device);
}

#[test]
fn clear_device_crash_checked_forwards_request_and_rejects_blank() {
    let directory = tempfile::tempdir().unwrap();
    let state =
        Arc::new(AppState::from_paths(crate::paths::AppPaths::under(directory.path())).unwrap());
    let (sender, receiver) = std::sync::mpsc::channel::<String>();
    *lock(&state.worker.sender).unwrap() = Some(sender);

    assert!(crate::commands::clear_device_crash_checked(&state, "   ", None).is_err());

    crate::commands::clear_device_crash_checked(&state, "openvino:0", Some("SPAN")).unwrap();
    let sent: serde_json::Value = serde_json::from_str(&receiver.try_recv().unwrap()).unwrap();
    assert_eq!(sent["type"], "clear_device_crash_request");
    assert_eq!(sent["data"]["device_id"], "openvino:0");
    assert_eq!(sent["data"]["family"], "SPAN");
}

#[test]
fn automatic_hardware_survives_a_stale_settings_save_after_reorder() {
    let directory = tempfile::tempdir().unwrap();
    let paths = crate::paths::AppPaths::under(directory.path());
    let state = Arc::new(AppState::from_paths(paths.clone()).unwrap());
    report_automatic_hardware(&state, "directml:1", true);
    let mut stale = lock(&state.settings).unwrap().clone();
    report_automatic_hardware(&state, "directml:0", true);
    assert_eq!(crate::settings::load(&paths).0.device_id, "directml:0");

    // A full settings save (e.g. choosing the Start scope) can have been captured
    // before the window received the capability event and refreshed the settings.
    stale.jpeg_quality = 92;
    crate::commands::save_settings_checked(&state, stale).unwrap();
    let saved = crate::settings::load(&paths).0;
    assert_eq!(saved.device_id, "directml:0");
    assert!(saved.automatic_device);
    assert_eq!(saved.jpeg_quality, 92);

    let mut explicit = saved;
    explicit.device_id = "directml:1".into();
    explicit.automatic_device = false;
    crate::commands::save_settings_checked(&state, explicit).unwrap();
    let saved = crate::settings::load(&paths).0;
    assert_eq!(saved.device_id, "directml:1");
    assert!(!saved.automatic_device);
}

#[test]
fn automatic_hardware_follows_gpu_after_gpu_less_first_start() {
    let directory = tempfile::tempdir().unwrap();
    let paths = crate::paths::AppPaths::under(directory.path());
    let state = Arc::new(AppState::from_paths(paths.clone()).unwrap());
    report_hardware(&state, &["cpu"], "cpu", true);
    let saved = crate::settings::load(&paths).0;
    assert_eq!(saved.device_id, "cpu");
    assert!(saved.automatic_device && saved.automatic_device_migrated);

    let restarted = Arc::new(AppState::from_paths(paths.clone()).unwrap());
    report_hardware(&restarted, &["cpu", "cuda:0"], "cuda:0", true);
    let saved = crate::settings::load(&paths).0;
    assert_eq!(saved.device_id, "cuda:0");
    assert!(saved.automatic_device);
}

#[test]
fn automatic_hardware_follows_cpu_choice() {
    let directory = tempfile::tempdir().unwrap();
    let paths = crate::paths::AppPaths::under(directory.path());
    let state = Arc::new(AppState::from_paths(paths.clone()).unwrap());
    report_automatic_hardware(&state, "directml:0", true);
    report_automatic_hardware(&state, "cpu", true);
    let saved = crate::settings::load(&paths).0;
    assert_eq!(saved.device_id, "cpu");
    assert!(saved.automatic_device);
}

#[test]
fn automatic_hardware_keeps_explicit_device_on_engine_switch() {
    let directory = tempfile::tempdir().unwrap();
    let paths = crate::paths::AppPaths::under(directory.path());
    let state = Arc::new(AppState::from_paths(paths.clone()).unwrap());
    report_automatic_hardware(&state, "directml:0", true);
    let mut explicit = lock(&state.settings).unwrap().clone();
    explicit.automatic_device = false;
    crate::commands::save_settings_checked(&state, explicit).unwrap();

    state.choose_device.store(true, Ordering::SeqCst);
    report_hardware(&state, &["cpu", "cuda:0"], "cuda:0", true);
    let saved = crate::settings::load(&paths).0;
    assert_eq!(saved.device_id, "directml:0");
    assert!(!saved.automatic_device);
    assert_eq!(
        crate::commands::resolve_device(&state, &saved.device_id).unwrap(),
        "cpu"
    );
}

#[test]
fn automatic_hardware_migrates_only_the_saved_default_once() {
    for (choice, saved_device) in [
        ("directml:0", "directml:0"),
        ("directml:0", "cpu"),
        ("directml:0", "directml:1"),
        ("cpu", "cpu"),
    ] {
        let directory = tempfile::tempdir().unwrap();
        let paths = crate::paths::AppPaths::under(directory.path());
        let initial = Arc::new(AppState::from_paths(paths.clone()).unwrap());
        {
            let mut settings = lock(&initial.settings).unwrap();
            settings.device_id = saved_device.into();
            settings.automatic_device = false;
        }
        initial.persist_settings().unwrap();
        // Settings from the previous release contain neither automatic field.
        let mut legacy: Value =
            serde_json::from_slice(&std::fs::read(&paths.settings).unwrap()).unwrap();
        legacy["ui"]
            .as_object_mut()
            .unwrap()
            .remove("automatic_device_migrated");
        std::fs::write(&paths.settings, serde_json::to_vec(&legacy).unwrap()).unwrap();
        let state = Arc::new(AppState::from_paths(paths.clone()).unwrap());
        report_automatic_hardware(&state, choice, false);
        assert!(!lock(&state.settings).unwrap().automatic_device);
        assert!(!lock(&state.settings).unwrap().automatic_device_migrated);
        report_automatic_hardware(&state, choice, true);
        let saved = crate::settings::load(&paths).0;
        assert_eq!(saved.device_id, saved_device);
        assert_eq!(saved.automatic_device, saved_device == choice);
        assert!(saved.automatic_device_migrated);

        // Choosing even the GPU that Automatic picked must stay explicit. For the
        // other-device cases the marker must also survive the first normal save.
        let mut explicit = lock(&state.settings).unwrap().clone();
        explicit.device_id = "directml:0".into();
        explicit.automatic_device = false;
        crate::commands::save_settings_checked(&state, explicit).unwrap();
        let restarted = Arc::new(AppState::from_paths(paths.clone()).unwrap());
        report_automatic_hardware(&restarted, "directml:0", true);
        assert_eq!(lock(&restarted.settings).unwrap().device_id, "directml:0");
        assert!(!lock(&restarted.settings).unwrap().automatic_device);
        assert!(!crate::settings::load(&paths).0.automatic_device);
        assert!(crate::settings::load(&paths).0.automatic_device_migrated);
    }
}

#[test]
fn automatic_hardware_returns_when_settings_are_reset() {
    let directory = tempfile::tempdir().unwrap();
    let paths = crate::paths::AppPaths::under(directory.path());
    let state = Arc::new(AppState::from_paths(paths.clone()).unwrap());
    report_automatic_hardware(&state, "directml:0", true);
    {
        let mut settings = lock(&state.settings).unwrap();
        settings.device_id = "directml:1".into();
        settings.automatic_device = false;
    }
    state.persist_settings().unwrap();
    // Reset the persisted settings to their factory defaults.
    crate::settings::save(&paths, &crate::types::UiSettings::default(), &[]).unwrap();
    let reset = Arc::new(AppState::from_paths(paths.clone()).unwrap());
    report_automatic_hardware(&reset, "directml:0", true);
    let saved = crate::settings::load(&paths).0;
    assert!(saved.automatic_device);
    assert_eq!(saved.device_id, "directml:0");

    // The application's Recover settings action also resets to factory defaults, with
    // capabilities already available. Its newly written settings must resolve immediately.
    std::fs::write(&paths.settings, b"{broken settings").unwrap();
    crate::updates::recover_update_settings_checked(&reset).unwrap();
    let saved = crate::settings::load(&paths).0;
    assert!(saved.automatic_device);
    assert!(saved.automatic_device_migrated);
    assert_eq!(saved.device_id, "directml:0");
}

#[test]
fn automatic_hardware_requires_engine_support_on_first_installation() {
    let directory = tempfile::tempdir().unwrap();
    let paths = crate::paths::AppPaths::under(directory.path());
    let state = Arc::new(AppState::from_paths(paths.clone()).unwrap());
    report_automatic_hardware(&state, "directml:0", false);
    let saved = crate::settings::load(&paths).0;
    assert_eq!(saved.device_id, "directml:0");
    assert!(!saved.automatic_device);
}

#[test]
fn directml_is_selected_only_on_the_first_installation() {
    let directory = tempfile::tempdir().unwrap();
    let paths = crate::paths::AppPaths::under(directory.path());
    let state = Arc::new(AppState::from_paths(paths.clone()).unwrap());
    report_automatic_hardware(&state, "directml:1", true);
    assert_eq!(lock(&state.settings).unwrap().device_id, "directml:1");
    assert_eq!(crate::settings::load(&paths).0.device_id, "directml:1");
    assert!(crate::settings::load(&paths).0.automatic_device);

    {
        let mut settings = lock(&state.settings).unwrap();
        settings.device_id = "cpu".into();
        settings.automatic_device = false;
    }
    state.persist_settings().unwrap();
    let restarted = Arc::new(AppState::from_paths(paths.clone()).unwrap());
    report_automatic_hardware(&restarted, "directml:1", true);
    assert_eq!(lock(&restarted.settings).unwrap().device_id, "cpu");
    assert!(!lock(&restarted.settings).unwrap().automatic_device);

    // A Windows save interrupted between renames leaves the previous copy only.
    std::fs::rename(
        &paths.settings,
        paths.settings.with_extension("json.previous"),
    )
    .unwrap();
    let recovered = Arc::new(AppState::from_paths(paths).unwrap());
    report_automatic_hardware(&recovered, "directml:1", true);
    assert_eq!(lock(&recovered.settings).unwrap().device_id, "cpu");
}

#[test]
fn an_engine_start_without_the_saved_gpu_keeps_it_saved() {
    // A full disk made one engine start report only the CPU; the CPU was saved and every
    // later run stayed on the CPU after the GPU was back.
    let directory = tempfile::tempdir().unwrap();
    let paths = crate::paths::AppPaths::under(directory.path());
    let state = Arc::new(AppState::from_paths(paths.clone()).unwrap());
    state.choose_device.store(false, Ordering::SeqCst);
    {
        let mut settings = lock(&state.settings).unwrap();
        settings.device_id = "mps".into();
        settings.automatic_device = false;
    }
    state.persist_settings().unwrap();
    let report = |ids: &[&str]| {
        envelope(
            "capabilities_info",
            serde_json::to_value(CapabilityInfo {
                devices: ids
                    .iter()
                    .map(|id| DeviceInfo {
                        id: (*id).into(),
                        ..DeviceInfo::default()
                    })
                    .collect(),
                ..CapabilityInfo::default()
            })
            .unwrap(),
        )
    };

    apply_worker_envelope(&state, &report(&["cpu"])).unwrap();
    assert_eq!(lock(&state.settings).unwrap().device_id, "mps");
    assert_eq!(crate::settings::load(&paths).0.device_id, "mps");

    apply_worker_envelope(&state, &report(&["mps", "cpu"])).unwrap();
    assert_eq!(lock(&state.settings).unwrap().device_id, "mps");
}

#[test]
fn video_stages_have_titles_including_frame_interpolation() {
    assert_eq!(
        video_stage_title("loading_interpolation"),
        "Loading frame interpolation"
    );
    assert_eq!(
        video_stage_title("loading_audio_denoise"),
        "Loading audio model"
    );
    assert_eq!(video_stage_title("audio_denoise"), "Audio cleanup");
    assert_eq!(video_stage_title("saving"), "Saving video");
    assert_eq!(video_stage_title("something_new"), "Processing video");
}

#[test]
fn protocol_values_are_tolerant_of_missing_optional_fields() {
    let value = json!({"job_id": "job-1"});
    assert_eq!(string(&value, "job_id"), "job-1");
    assert_eq!(number(&value, "percentage"), 0.0);
    assert_eq!(integer(&value, "frame_count"), 0);
}

#[test]
fn worker_death_records_the_last_confirmed_video_stage() {
    let detail = worker_interruption_detail(
        "The inference engine exited with status 1",
        "Enhancing video · Labs",
    );
    assert!(detail.contains("Last confirmed stage: Enhancing video · Labs"));
    assert!(!detail.contains("post-processing"));
}

#[test]
fn worker_envelope_round_trips_protocol_type() {
    let envelope: WorkerEnvelope = serde_json::from_value(json!({
        "type": "worker_ready",
        "data": {}
    }))
    .unwrap();
    assert_eq!(envelope.message_type, "worker_ready");
    assert_eq!(
        serde_json::to_value(envelope).unwrap()["type"],
        "worker_ready"
    );
}

#[test]
fn high_frequency_messages_do_not_emit_duplicate_full_snapshots() {
    for message_type in [
        "progress",
        "tile_update",
        "video_frame_started",
        "video_frame_completed",
        "video_memory",
    ] {
        assert!(!should_emit_state_changed(message_type));
    }
    for message_type in ["job_started", "job_completed", "preview_ready", "warning"] {
        assert!(should_emit_state_changed(message_type));
    }
}

#[test]
fn high_frequency_worker_events_are_sampled_but_final_progress_is_forwarded() {
    let started = Instant::now();
    let mut gate = WorkerEventGate::default();
    let tile = |completed| WorkerEnvelope {
        message_type: "tile_update".into(),
        data: json!({
            "job_id": "job-1",
            "phase": "completed",
            "completed_tiles": completed,
            "total_tiles": 100,
            "jpeg_base64": "tile"
        }),
    };
    let progress = |completed| WorkerEnvelope {
        message_type: "progress".into(),
        data: json!({
            "job_id": "job-1",
            "completed_tiles": completed,
            "total_tiles": 100
        }),
    };

    assert!(gate.should_forward(&tile(1), started));
    assert!(!gate.should_forward(&tile(2), started + Duration::from_millis(5)));
    assert!(gate.should_forward(&tile(3), started + Duration::from_millis(80)));
    assert!(gate.should_forward(&tile(100), started + Duration::from_millis(81)));

    assert!(gate.should_forward(&progress(1), started));
    assert!(!gate.should_forward(&progress(2), started + Duration::from_millis(10)));
    assert!(gate.should_forward(&progress(100), started + Duration::from_millis(11)));

    let first_region = WorkerEnvelope {
        message_type: "tile_update".into(),
        data: json!({"job_id": "job-1", "phase": "started", "completed_tiles": 0}),
    };
    assert!(gate.should_forward(&first_region, started));
    // A new frame or VAE/DiT stage must establish its geometry even when
    // its first region arrives inside the normal animation throttle.
    assert!(gate.should_forward(&first_region, started + Duration::from_millis(1)));
    for index in 1..20 {
        for phase in ["started", "completed"] {
            let position = WorkerEnvelope {
                message_type: "tile_update".into(),
                data: json!({"job_id": "job-1", "phase": phase, "completed_tiles": index,
                        "output_x": index * 256, "jpeg_base64": ""}),
            };
            assert!(gate.should_forward(&position, started + Duration::from_millis(index)));
        }
    }

    let bench_tile = |completed: u64| WorkerEnvelope {
        message_type: "benchmark_tile".into(),
        data: json!({"job_id": "bench-1", "phase": "completed", "completed_tiles": completed, "total_tiles": 4, "jpeg_base64": "abc"}),
    };
    assert!(gate.should_forward(&bench_tile(1), started));
    assert!(!gate.should_forward(&bench_tile(2), started + Duration::from_millis(10)));
    assert!(gate.should_forward(&bench_tile(3), started + Duration::from_millis(75)));
    assert!(gate.should_forward(&bench_tile(4), started + Duration::from_millis(76)));
}

#[test]
fn held_back_progress_goes_out_latest_first_when_its_interval_ends() {
    let started = Instant::now();
    let at = |ms: u64| started + Duration::from_millis(ms);
    let mut gate = WorkerEventGate::default();
    let progress = |completed: u64| WorkerEnvelope {
        message_type: "progress".into(),
        data: json!({"job_id": "job-1", "completed_tiles": completed, "total_tiles": 100}),
    };
    let tiles = |out: Vec<WorkerEnvelope>| -> Vec<u64> {
        out.iter()
            .map(|envelope| envelope.data["completed_tiles"].as_u64().unwrap_or(0))
            .collect()
    };
    assert_eq!(tiles(gate.admit(progress(1), at(0))), vec![1]);
    // A burst inside the interval: only the newest waits, none goes out yet.
    for completed in 2..=9 {
        assert!(gate
            .admit(progress(completed), at(completed * 5))
            .is_empty());
    }
    assert_eq!(gate.next_due(), Some(at(100)));
    assert!(gate.take_due(at(99)).is_empty());
    assert_eq!(tiles(gate.take_due(at(100))), vec![9]);
    assert_eq!(gate.next_due(), None);
    // The interval counts from what was last sent.
    assert!(gate.admit(progress(10), at(150)).is_empty());
    assert_eq!(gate.next_due(), Some(at(200)));
    // A fresh value past the interval replaces the held one.
    assert_eq!(tiles(gate.admit(progress(11), at(201))), vec![11]);
    assert_eq!(gate.next_due(), None);

    // Tile positions pass held progress; the window keeps the higher count.
    assert!(gate.admit(progress(12), at(210)).is_empty());
    let tile = WorkerEnvelope {
        message_type: "tile_update".into(),
        data: json!({"job_id": "job-1", "phase": "started", "completed_tiles": 12}),
    };
    assert_eq!(gate.admit(tile, at(211)).len(), 1);
    // A stage or the end of the job sends what is held first, so nothing arrives after it.
    let completed = WorkerEnvelope {
        message_type: "job_completed".into(),
        data: json!({"job_id": "job-1"}),
    };
    let out = gate.admit(completed, at(212));
    assert_eq!(
        out.iter()
            .map(|envelope| envelope.message_type.as_str())
            .collect::<Vec<_>>(),
        vec!["progress", "job_completed"]
    );
    assert_eq!(gate.next_due(), None);

    // What a job held back does not reach the next one.
    let other = |completed: u64| WorkerEnvelope {
        message_type: "progress".into(),
        data: json!({"job_id": "job-2", "completed_tiles": completed, "total_tiles": 10}),
    };
    assert_eq!(gate.admit(other(1), at(300)).len(), 1);
    assert!(gate.admit(other(2), at(310)).is_empty());
    assert_eq!(tiles(gate.admit(progress(50), at(320))), vec![50]);
    assert_eq!(gate.next_due(), None);
    // The last tile is never held.
    assert_eq!(tiles(gate.admit(progress(100), at(321))), vec![100]);
}

fn kinds(out: &[WorkerEnvelope]) -> Vec<String> {
    out.iter()
        .map(|envelope| {
            let phase = string(&envelope.data, "phase");
            if phase.is_empty() {
                envelope.message_type.clone()
            } else {
                format!("{} {phase}", envelope.message_type)
            }
        })
        .collect()
}

#[test]
fn a_tile_reset_sends_what_is_held_first() {
    let started = Instant::now();
    let at = |ms: u64| started + Duration::from_millis(ms);
    for kind in ["tile_update", "benchmark_tile"] {
        let mut gate = WorkerEventGate::default();
        let tile = |completed: u64| {
            envelope(
                kind,
                json!({"job_id": "job-1", "phase": "completed", "completed_tiles": completed,
                       "total_tiles": 40, "jpeg_base64": "AAAA"}),
            )
        };
        let progress = |completed: u64| {
            envelope(
                "progress",
                json!({"job_id": "job-1", "completed_tiles": completed, "total_tiles": 40}),
            )
        };
        assert_eq!(gate.admit(tile(1), at(0)).len(), 1);
        assert_eq!(gate.admit(progress(1), at(0)).len(), 1);
        assert!(gate.admit(tile(2), at(10)).is_empty());
        assert!(gate.admit(progress(2), at(11)).is_empty());
        // A smaller tile after running out of memory: the old grid's tile and count must
        // not reach the window after the reset that clears it.
        let out = gate.admit(
            envelope(kind, json!({"job_id": "job-1", "phase": "reset"})),
            at(20),
        );
        assert_eq!(
            kinds(&out),
            vec![
                format!("{kind} completed"),
                "progress".to_string(),
                format!("{kind} reset")
            ]
        );
        assert_eq!(gate.next_due(), None);
    }
}

#[test]
fn events_sent_ahead_of_a_stage_count_toward_their_interval() {
    let started = Instant::now();
    let at = |ms: u64| started + Duration::from_millis(ms);
    let mut gate = WorkerEventGate::default();
    let progress = |completed: u64| {
        envelope(
            "progress",
            json!({"job_id": "job-1", "completed_tiles": completed, "total_tiles": 100}),
        )
    };
    assert_eq!(gate.admit(progress(1), at(0)).len(), 1);
    assert!(gate.admit(progress(2), at(10)).is_empty());
    let stage = envelope(
        "stage_started",
        json!({"job_id": "job-1", "stage_index": 1}),
    );
    assert_eq!(
        kinds(&gate.admit(stage, at(20))),
        vec!["progress", "stage_started"]
    );
    // Sent 90 ms after the one that went out ahead of the stage: held, not sent.
    assert!(gate.admit(progress(3), at(110)).is_empty());
    assert_eq!(gate.next_due(), Some(at(120)));
}

#[test]
fn per_frame_stage_progress_and_memory_reports_keep_frame_events_to_their_rate() {
    let started = Instant::now();
    let at = |ms: u64| started + Duration::from_millis(ms);
    let mut gate = WorkerEventGate::default();
    let frames = |out: Vec<WorkerEnvelope>| {
        out.iter()
            .filter(|envelope| envelope.message_type == "video_frame_completed")
            .count()
    };
    let frame = |done: u64| {
        envelope(
            "video_frame_completed",
            json!({"job_id": "job-1", "frames_processed": done, "total_frames": 300}),
        )
    };
    // One second at 30 frames a second, with de-flicker on: each frame brings its stage
    // progress, a memory sample, a log line and a warning.
    let mut sent = 0;
    for index in 0..30u64 {
        let ms = index * 33;
        sent += frames(gate.take_due(at(ms)));
        sent += frames(gate.admit(frame(index + 1), at(ms)));
        let reports = [
            envelope(
                "video_stage_progress",
                json!({"job_id": "job-1", "stage": "deflickering", "completed": index + 1,
                       "total": 300}),
            ),
            envelope("video_memory", json!({"job_id": "job-1"})),
            envelope("log", json!({"level": "info", "message": "frame"})),
            envelope("warning", json!({"message": "slow disk"})),
        ];
        for (offset, report) in (1..).zip(reports) {
            sent += frames(gate.admit(report, at(ms + offset)));
        }
    }
    sent += frames(gate.take_due(at(1000)));
    assert!(sent <= 11, "{sent} frame events went out in one second");
    // A new stage still sends what is held first.
    assert!(gate.admit(frame(40), at(1010)).is_empty());
    let saving = envelope(
        "video_stage_progress",
        json!({"job_id": "job-1", "stage": "saving"}),
    );
    assert_eq!(
        kinds(&gate.admit(saving, at(1020))),
        vec!["video_frame_completed", "video_stage_progress"]
    );
}

/// A flusher on its own thread, as for an engine: what it sends, and a note when it ends.
fn flusher_for(
    gate: &Arc<SharedGate>,
) -> (
    mpsc::Receiver<(Instant, WorkerEnvelope)>,
    mpsc::Receiver<()>,
) {
    let (sent, received) = mpsc::channel();
    let (ended, flusher_ended) = mpsc::channel();
    let gate = gate.clone();
    thread::spawn(move || {
        run_flusher(&gate, |envelope| {
            let _ = sent.send((Instant::now(), envelope));
        });
        let _ = ended.send(());
    });
    (received, flusher_ended)
}

fn progress_of(completed: u64) -> WorkerEnvelope {
    envelope(
        "progress",
        json!({"job_id": "job-1", "completed_tiles": completed, "total_tiles": 100}),
    )
}

#[test]
fn the_flusher_sends_a_held_event_once_it_is_due_and_ends_with_the_engine() {
    let gate = Arc::new(SharedGate::default());
    let (received, flusher_ended) = flusher_for(&gate);
    let first = Instant::now();
    let mut now_sent = Vec::new();
    let mut send_now = |envelope: WorkerEnvelope| now_sent.push(envelope);
    assert_eq!(
        admit_into(&gate, progress_of(1), first, &mut send_now),
        Some(true)
    );
    let later = first + Duration::from_millis(10);
    assert_eq!(
        admit_into(&gate, progress_of(2), later, &mut send_now),
        Some(false)
    );
    let (when, held) = received
        .recv_timeout(Duration::from_secs(5))
        .expect("the held progress goes out");
    assert_eq!(held.data["completed_tiles"], 2);
    assert!(when >= first + Duration::from_millis(100));
    close_gate(&gate);
    flusher_ended
        .recv_timeout(Duration::from_secs(5))
        .expect("the flusher ends with the engine");
    assert_eq!(now_sent.len(), 1);
}

#[test]
fn the_flusher_ends_without_sending_what_is_held_when_the_engine_stops() {
    let gate = Arc::new(SharedGate::default());
    let (received, flusher_ended) = flusher_for(&gate);
    let now = Instant::now();
    assert_eq!(admit_into(&gate, progress_of(1), now, |_| {}), Some(true));
    assert_eq!(admit_into(&gate, progress_of(2), now, |_| {}), Some(false));
    close_gate(&gate);
    flusher_ended
        .recv_timeout(Duration::from_secs(5))
        .expect("the flusher ends with the engine");
    assert!(received.try_recv().is_err());
    assert_eq!(gate.state.lock().unwrap().0.next_due(), None);
}

#[test]
fn the_flusher_ends_when_the_reader_fails_while_holding_the_gate() {
    let gate = Arc::new(SharedGate::default());
    let (_received, flusher_ended) = flusher_for(&gate);
    // Let the flusher wait for work first, as it does while an engine runs.
    thread::sleep(Duration::from_millis(50));
    let reader_gate = gate.clone();
    let reader = thread::spawn(move || {
        let _close_gate = CloseGateOnDrop(reader_gate.clone());
        let _holding = reader_gate.state.lock();
        panic!("the reader failed");
    });
    assert!(reader.join().is_err());
    flusher_ended
        .recv_timeout(Duration::from_secs(5))
        .expect("the flusher ends after the reader failed");
}

#[test]
fn ordinary_progress_preserves_the_active_image_stage() {
    let directory = tempfile::tempdir().unwrap();
    let state =
        Arc::new(AppState::from_paths(crate::paths::AppPaths::under(directory.path())).unwrap());
    let title_after_progress = |index: u32, count: u32| {
        for (kind, data) in [
            (
                "stage_started",
                json!({"job_id":"j", "stage_index":index, "stage_count":count, "stage_kind":"restore", "model_id":"noise"}),
            ),
            (
                "progress",
                json!({"job_id":"j", "percentage":45, "completed_tiles":1, "total_tiles":4}),
            ),
        ] {
            apply_worker_envelope(
                &state,
                &WorkerEnvelope {
                    message_type: kind.into(),
                    data,
                },
            )
            .unwrap();
        }
        lock(&state.runtime).unwrap().status_title.clone()
    };
    // Several fixes can share a kind; the title keeps which stage is running.
    assert_eq!(title_after_progress(2, 5), "Restoring · stage 3/5");
    // A one-stage job reads as before.
    assert_eq!(title_after_progress(0, 1), "Enhancing");
}

#[test]
fn selected_image_comparison_ignores_late_results_while_another_job_runs() {
    let directory = tempfile::tempdir().unwrap();
    let state =
        Arc::new(AppState::from_paths(crate::paths::AppPaths::under(directory.path())).unwrap());
    {
        let mut runtime = lock(&state.runtime).unwrap();
        runtime.active_job_id = "running-third".into();
        runtime.comparison_media_id = "second".into();
        runtime.comparison_output_path = "/results/second.png".into();
    }
    use base64::Engine;
    for (path, bytes) in [
        ("/results/first.png", b"old".as_slice()),
        ("/results/second.png", b"correct".as_slice()),
    ] {
        let encoded = base64::engine::general_purpose::STANDARD.encode(bytes);
        apply_worker_envelope(
            &state,
            &WorkerEnvelope {
                message_type: "preview_ready".into(),
                data: json!({"image_path": path, "jpeg_base64": encoded}),
            },
        )
        .unwrap();
    }
    apply_worker_envelope(
        &state,
        &WorkerEnvelope {
            message_type: "preview_ready".into(),
            data: json!({
                "image_path": "/results/first.png",
                "jpeg_base64": base64::engine::general_purpose::STANDARD.encode(b"late")
            }),
        },
    )
    .unwrap();
    let runtime = lock(&state.runtime).unwrap();
    let saved = crate::preview_cache::confined_preview_path(
        &state.paths.preview_root,
        &runtime.comparison_preview_data_url,
    )
    .expect("comparison preview must be a confined preview file URL");
    assert_eq!(std::fs::read(saved).unwrap(), b"correct");
    assert_eq!(runtime.comparison_media_id, "second");
    assert!(runtime.result_preview_data_url.is_empty());
    assert_eq!(runtime.active_job_id, "running-third");
}

#[test]
fn compare_answers_and_snapshots_revalidate_the_selected_job() {
    use crate::compare::{ComparePick, CompareStatus};
    let directory = tempfile::tempdir().unwrap();
    let directory_root = std::fs::canonicalize(directory.path()).unwrap();
    let paths = crate::paths::AppPaths::under(directory_root.as_path());
    let state = Arc::new(AppState::from_paths(paths.clone()).unwrap());
    let input = directory_root.as_path().join("input.png");
    let output = directory_root.as_path().join("output.png");
    std::fs::write(&input, "input").unwrap();
    std::fs::write(&output, "output").unwrap();
    let request = {
        let db = lock(&state.database).unwrap();
        db.insert_media("a", input.to_str().unwrap(), "a", "image")
            .unwrap();
        db.insert_job("job", "a", "{}").unwrap();
        db.finish_job("job", "completed", output.to_str().unwrap(), "")
            .unwrap();
        let mut runtime = lock(&state.runtime).unwrap();
        crate::compare::plan(
            &db,
            &mut runtime.compare,
            &[ComparePick::Output {
                media_id: "a".into(),
                job_id: "job".into(),
            }],
        )
        .unwrap()
        .remove(0)
    };
    let mut data = request["data"].clone();
    data["jpeg_base64"] = json!(base64::engine::general_purpose::STANDARD.encode(b"decoded"));
    apply_worker_envelope(
        &state,
        &WorkerEnvelope {
            message_type: "preview_ready".into(),
            data: data.clone(),
        },
    )
    .unwrap();
    let snapshot = state.snapshot().unwrap();
    assert_eq!(
        snapshot.runtime.compare.slots[0].status,
        CompareStatus::Ready
    );
    assert!(
        serde_json::to_value(&snapshot.runtime.compare).unwrap()["slots"][0]
            .get("path")
            .is_none()
    );
    rusqlite::Connection::open(&paths.database)
        .unwrap()
        .execute("DELETE FROM jobs WHERE id='job'", [])
        .unwrap();
    assert_eq!(
        state.snapshot().unwrap().runtime.compare.slots[0].status,
        CompareStatus::Missing
    );
    apply_worker_envelope(
        &state,
        &WorkerEnvelope {
            message_type: "preview_ready".into(),
            data,
        },
    )
    .unwrap();
    let snapshot = state.snapshot().unwrap();
    assert_eq!(
        snapshot.runtime.compare.slots[0].status,
        CompareStatus::Missing
    );
    assert!(snapshot.runtime.compare.slots[0]
        .preview_data_url
        .is_empty());
}

#[test]
fn pair_previews_reject_stale_success_and_failure_even_for_the_same_path() {
    let directory = tempfile::tempdir().unwrap();
    let state =
        Arc::new(AppState::from_paths(crate::paths::AppPaths::under(directory.path())).unwrap());
    {
        let mut runtime = lock(&state.runtime).unwrap();
        // A shown pair always names its media; a cleared one does not and takes no answer.
        runtime.comparison_pair.media_id = "m1".into();
        runtime.comparison_pair.generation = 2;
        runtime.comparison_pair.showing.target_id = "job-a".into();
        runtime.comparison_pair.showing.output_path = "/a.png".into();
        runtime.comparison_pair.against.target_id = "job-b".into();
        runtime.comparison_pair.against.output_path = "/b.png".into();
    }
    use base64::Engine;
    let encoded_correct = base64::engine::general_purpose::STANDARD.encode(b"correct");
    let encoded_stale = base64::engine::general_purpose::STANDARD.encode(b"stale");
    for (slot, target, path) in [
        ("showing", "job-a", "/a.png"),
        ("against", "job-b", "/b.png"),
    ] {
        apply_worker_envelope(&state, &WorkerEnvelope { message_type:"preview_ready".into(), data:json!({"slot":slot,"target_id":target,"generation":2,"image_path":path,"jpeg_base64":encoded_correct,"width":800,"height":600,"preview_width":400,"preview_height":300}) }).unwrap();
        for generation in [1, 3] {
            for kind in ["preview_ready", "preview_failed"] {
                apply_worker_envelope(&state, &WorkerEnvelope { message_type:kind.into(), data:json!({"slot":slot,"target_id":target,"generation":generation,"image_path":path,"jpeg_base64":encoded_stale,"error_message":"stale"}) }).unwrap();
            }
        }
    }
    let runtime = lock(&state.runtime).unwrap();
    for slot in [
        &runtime.comparison_pair.showing,
        &runtime.comparison_pair.against,
    ] {
        let saved = crate::preview_cache::confined_preview_path(
            &state.paths.preview_root,
            &slot.preview_data_url,
        )
        .expect("pair slot preview must be a confined preview file URL");
        assert_eq!(std::fs::read(saved).unwrap(), b"correct");
        assert!(slot.error.is_empty());
        assert_eq!(
            (
                slot.width,
                slot.height,
                slot.preview_width,
                slot.preview_height
            ),
            (800, 600, 400, 300)
        );
    }
}

#[test]
fn pair_previews_need_the_same_target_and_file_and_show_failures_per_side() {
    let directory = tempfile::tempdir().unwrap();
    let state =
        Arc::new(AppState::from_paths(crate::paths::AppPaths::under(directory.path())).unwrap());
    {
        let mut runtime = lock(&state.runtime).unwrap();
        runtime.comparison_pair.generation = 4;
        runtime.comparison_pair.media_id = "photo".into();
        runtime.comparison_pair.showing.target_id = "original".into();
        runtime.comparison_pair.against.target_id = "job-b".into();
        runtime.comparison_pair.against.output_path = "/b.png".into();
    }
    let answer = |kind: &str, data: Value| {
        apply_worker_envelope(
            &state,
            &WorkerEnvelope {
                message_type: kind.into(),
                data,
            },
        )
        .unwrap()
    };
    // The Original side is never filled from the result decoder.
    answer(
        "preview_ready",
        json!({"slot":"showing","target_id":"original","generation":4,"image_path":"","jpeg_base64":"x"}),
    );
    // Another target, or another file under the right target, is dropped.
    answer(
        "preview_ready",
        json!({"slot":"against","target_id":"job-c","generation":4,"image_path":"/b.png","jpeg_base64":"x"}),
    );
    answer(
        "preview_ready",
        json!({"slot":"against","target_id":"job-b","generation":4,"image_path":"/c.png","jpeg_base64":"x"}),
    );
    {
        let runtime = lock(&state.runtime).unwrap();
        assert!(runtime.comparison_pair.showing.preview_data_url.is_empty());
        assert!(runtime.comparison_pair.against.preview_data_url.is_empty());
        // A slot answer never fills the automatic or single comparison.
        assert!(runtime.comparison_preview_data_url.is_empty());
    }
    answer(
        "preview_failed",
        json!({"slot":"against","target_id":"job-b","generation":4,"image_path":"/b.png","error_message":"truncated file"}),
    );
    let runtime = lock(&state.runtime).unwrap();
    assert_eq!(runtime.comparison_pair.against.error, "truncated file");
    assert!(runtime.comparison_pair.against.preview_data_url.is_empty());
}

#[test]
fn completion_and_comparison_previews_share_one_bound() {
    let image = WorkerEnvelope {
        message_type: "job_completed".into(),
        data: json!({"job_id": "j", "output_path": "/output/enhanced.png"}),
    };
    assert_eq!(
        completion_preview_request(&idle_state(), &image).unwrap()["data"]["max_dimension"],
        RESULT_PREVIEW_MAX_DIMENSION
    );
}

#[test]
fn a_completed_job_keeps_its_note_on_the_status_line() {
    let directory = tempfile::tempdir().unwrap();
    let state =
        Arc::new(AppState::from_paths(crate::paths::AppPaths::under(directory.path())).unwrap());
    let completed = |notes: Value| WorkerEnvelope {
        message_type: "job_completed".into(),
        data: json!({"job_id": "job", "output_path": "/out.png", "notes": notes}),
    };
    {
        let database = lock(&state.database).unwrap();
        database
            .insert_media("media", "/in.png", "in.png", "image")
            .unwrap();
        database
            .insert_job("job", "media", r#"{"type":"job_request","data":{}}"#)
            .unwrap();
    }
    apply_worker_envelope(&state, &completed(json!("The fix was skipped."))).unwrap();
    assert_eq!(
        lock(&state.runtime).unwrap().status_detail,
        "The fix was skipped."
    );
    // Kept with the job too, where the next refresh and the history read it.
    let jobs = lock(&state.database).unwrap().list_jobs().unwrap();
    let job = jobs.iter().find(|job| job.id == "job").unwrap();
    assert_eq!(
        (job.status.as_str(), job.error.as_str()),
        ("completed", "The fix was skipped.")
    );
    apply_worker_envelope(&state, &completed(Value::Null)).unwrap();
    assert_eq!(
        lock(&state.runtime).unwrap().status_detail,
        "The output was written successfully."
    );
}

#[test]
fn the_engine_route_note_outlives_progress_until_the_job_ends() {
    let directory = tempfile::tempdir().unwrap();
    let state =
        Arc::new(AppState::from_paths(crate::paths::AppPaths::under(directory.path())).unwrap());
    let envelope = |message_type: &str, data: Value| WorkerEnvelope {
        message_type: message_type.into(),
        data,
    };
    let note = "SPAN does not run on Intel AI Boost (NPU), so it runs on the CPU.";
    apply_worker_envelope(&state, &envelope("job_started", json!({"job_id": "job"}))).unwrap();
    // A note for another job (a late message) changes nothing.
    apply_worker_envelope(
        &state,
        &envelope(
            "engine_status",
            json!({"job_id": "old", "message": "HAT runs on the GPU."}),
        ),
    )
    .unwrap();
    assert!(lock(&state.runtime).unwrap().hardware_note.is_empty());
    apply_worker_envelope(
        &state,
        &envelope("engine_status", json!({"job_id": "job", "message": note})),
    )
    .unwrap();
    assert_eq!(lock(&state.runtime).unwrap().status_detail, note);
    apply_worker_envelope(
        &state,
        &envelope(
            "progress",
            json!({"job_id": "job", "percentage": 12.0, "completed_tiles": 3, "total_tiles": 25}),
        ),
    )
    .unwrap();
    {
        let runtime = lock(&state.runtime).unwrap();
        assert_eq!(runtime.status_detail, "3 of 25 tiles");
        assert_eq!(runtime.hardware_note, note);
    }
    // The snapshot the interface refreshes from carries the note.
    let snapshot = serde_json::to_value(&*lock(&state.runtime).unwrap()).unwrap();
    assert_eq!(snapshot["hardware_note"], note);
    apply_worker_envelope(
        &state,
        &envelope(
            "job_failed",
            json!({"job_id": "job", "error_message": "The engine stopped."}),
        ),
    )
    .unwrap();
    assert!(lock(&state.runtime).unwrap().hardware_note.is_empty());
}

#[test]
fn a_stale_route_note_never_reaches_a_benchmark() {
    let directory = tempfile::tempdir().unwrap();
    let state =
        Arc::new(AppState::from_paths(crate::paths::AppPaths::under(directory.path())).unwrap());
    // A forced cancellation killed the engine mid-job; the next one is ready.
    lock(&state.runtime).unwrap().hardware_note =
        "RealESRGAN runs on Intel UHD Graphics 620 (DirectML), but slower than on the CPU here."
            .into();
    apply_worker_envelope(
        &state,
        &WorkerEnvelope {
            message_type: "benchmark_started".into(),
            data: json!({"job_id": "bench", "workload_version": "localsr-benchmark-v2"}),
        },
    )
    .unwrap();
    let runtime = lock(&state.runtime).unwrap();
    assert_eq!(runtime.active_job_id, "bench");
    assert!(runtime.hardware_note.is_empty());
}

#[test]
fn abandoning_or_replacing_the_active_job_drops_its_route_note() {
    // The supervisor path (a killed or crashed engine) and the dispatcher use these.
    let mut runtime = RuntimeStatus {
        active_job_id: "job".into(),
        hardware_note: "SPAN runs on the NPU.".into(),
        ..RuntimeStatus::default()
    };
    assert_eq!(runtime.take_active_job(), "job");
    assert!(runtime.active_job_id.is_empty() && runtime.hardware_note.is_empty());
    runtime.hardware_note = "SPAN runs on the NPU.".into();
    runtime.begin_active_job("next".into());
    assert_eq!(runtime.active_job_id, "next");
    assert!(runtime.hardware_note.is_empty());
}

#[test]
fn eta_suffix_is_compact_and_omits_unknown_values() {
    assert_eq!(eta_suffix(0.0), "");
    assert_eq!(eta_suffix(f64::NAN), "");
    assert_eq!(eta_suffix(7.4), " · ETA 7s");
    assert_eq!(eta_suffix(65.0), " · ETA 1:05");
}

#[test]
fn completion_requests_a_full_preview_for_the_finished_output() {
    let image = WorkerEnvelope {
        message_type: "job_completed".into(),
        data: json!({"output_path": "/output/enhanced.png"}),
    };
    assert_eq!(
        completion_preview_request(&idle_state(), &image),
        Some(json!({
            "type": "preview_request",
            "data": {"image_path": "/output/enhanced.png", "max_dimension": 2048}
        }))
    );

    let video = WorkerEnvelope {
        message_type: "video_job_completed".into(),
        data: json!({"output_path": "/output/enhanced.mp4"}),
    };
    let state = idle_state();
    assert_eq!(
        completion_preview_request(&state, &video),
        Some(json!({
            "type": "media_probe_request",
            "data": {"media_path": "/output/enhanced.mp4", "max_dimension": 2048, "external_ffmpeg": ""}
        }))
    );
    // A user-chosen FFmpeg goes along: the video it encoded may need it to open.
    lock(&state.settings).unwrap().external_ffmpeg_path = "/opt/tools/ffmpeg".into();
    assert_eq!(
        completion_preview_request(&state, &video).unwrap()["data"]["external_ffmpeg"],
        "/opt/tools/ffmpeg"
    );

    let incomplete = WorkerEnvelope {
        message_type: "job_completed".into(),
        data: json!({}),
    };
    assert_eq!(completion_preview_request(&idle_state(), &incomplete), None);
}

#[test]
fn legacy_capability_devices_default_to_discrete_memory() {
    let capability: CapabilityInfo = serde_json::from_value(json!({
        "system_ram_total": 16,
        "system_ram_available": 8,
        "system_memory_pressure_percent": 0.0,
        "system_memory_pressure_level": "unknown",
        "system_compressed_memory": 0,
        "system_swap_total": 0,
        "system_swap_used": 0,
        "devices": [{
            "id": "cpu",
            "type": "cpu",
            "name": "CPU",
            "total_memory": 16,
            "free_memory": 8,
            "supports_fp16": false,
            "recommended_tile_sizes": [64]
        }]
    }))
    .unwrap();

    assert!(!capability.devices[0].is_integrated);
    // No fallback note from an engine without one, and none written back to the app.
    assert!(capability.gpu_fallback.is_null());
    assert!(serde_json::to_value(&capability)
        .unwrap()
        .get("gpu_fallback")
        .is_none());
}

#[test]
fn the_windows_xpu_fallback_note_reaches_the_app_unchanged() {
    let fallback = json!({
        "route": "xpu",
        "route_name": "Intel XPU",
        "reason": "unsupported",
        "device_name": "Intel UHD Graphics 620",
        "fallback_device_id": "directml:0",
        "fallback_name": "Intel UHD Graphics 620 (DirectML)"
    });
    let capability: CapabilityInfo = serde_json::from_value(json!({
        "system_ram_total": 16,
        "system_ram_available": 8,
        "system_memory_pressure_percent": 0.0,
        "system_memory_pressure_level": "unknown",
        "system_compressed_memory": 0,
        "system_swap_total": 0,
        "system_swap_used": 0,
        "devices": [],
        "gpu_fallback": fallback.clone()
    }))
    .unwrap();

    assert_eq!(
        serde_json::to_value(&capability).unwrap()["gpu_fallback"],
        fallback
    );
}

#[test]
fn a_lost_gpu_holds_dispatch_until_the_engine_restarts() {
    let mut runtime = RuntimeStatus {
        worker: "ready".into(),
        ..RuntimeStatus::default()
    };
    hold_until_restart(&mut runtime, &json!({"job_id": "a", "error_message": "x"}));
    assert_eq!(runtime.worker, "ready");
    hold_until_restart(
        &mut runtime,
        &json!({"job_id": "a", "error_message": "x", "restart_required": true}),
    );
    assert_eq!(runtime.worker, "restarting");
}

#[test]
fn an_exited_engine_takes_no_more_work() {
    let mut runtime = RuntimeStatus {
        worker: "ready".into(),
        ..RuntimeStatus::default()
    };
    mark_exited(&mut runtime);
    assert_eq!(runtime.worker, "unavailable");
    runtime.worker = "restarting".into();
    mark_exited(&mut runtime);
    assert_eq!(runtime.worker, "restarting");
}

#[test]
fn only_a_native_fault_counts_as_a_crash() {
    #[cfg(unix)]
    use std::os::unix::process::ExitStatusExt;
    #[cfg(windows)]
    use std::os::windows::process::ExitStatusExt;
    use std::process::ExitStatus;

    #[cfg(unix)]
    let (clean, restart, failure, killed, faults) = (
        ExitStatus::from_raw(0),
        ExitStatus::from_raw(75 << 8),
        ExitStatus::from_raw(1 << 8),
        ExitStatus::from_raw(9), // SIGKILL, as from the OOM killer
        vec![ExitStatus::from_raw(11), ExitStatus::from_raw(6)], // SIGSEGV, SIGABRT
    );
    #[cfg(windows)]
    let (clean, restart, failure, killed, faults) = (
        ExitStatus::from_raw(0),
        ExitStatus::from_raw(75),
        ExitStatus::from_raw(2),
        ExitStatus::from_raw(1), // TerminateProcess from Task Manager
        vec![ExitStatus::from_raw(0xC000_0005), ExitStatus::from_raw(3)],
    );
    for status in [clean, restart, failure, killed] {
        assert!(!engine_crashed(&Ok(status)), "{status:?}");
    }
    for status in faults {
        assert!(engine_crashed(&Ok(status)), "{status:?}");
    }
    assert!(!engine_crashed(&Err(std::io::Error::other("no status"))));
}

#[test]
fn an_engine_that_ended_unasked_is_hashed_again_before_its_restart() {
    let state = idle_state();
    let run = 3;
    state.worker.generation.store(run, Ordering::SeqCst);
    // It ended by itself, whatever its exit code: another program can end it with 0.
    assert!(engine_exit_unexpected(&state.worker, run, false));
    // LocalSR stopped it (Stop, a late restart).
    assert!(!engine_exit_unexpected(&state.worker, run, true));

    // LocalSR asked it to exit for a new model folder: that run, and no later one.
    let (sender, receiver) = mpsc::channel();
    *lock(&state.worker.sender).unwrap() = Some(sender);
    lock(&state.runtime).unwrap().worker = "ready".into();
    restart_for_model_directory(&state);
    assert!(receiver.try_recv().unwrap().contains("shutdown_request"));
    assert!(!engine_exit_unexpected(&state.worker, run, false));
    assert!(engine_exit_unexpected(&state.worker, run + 2, false));

    // Quitting or switching engines asks it to exit too, also once an engine switch has
    // cleared the stop.
    let quitting = idle_state();
    quitting.worker.generation.store(run, Ordering::SeqCst);
    let (sender, receiver) = mpsc::channel();
    *lock(&quitting.worker.sender).unwrap() = Some(sender);
    shutdown(&quitting);
    assert!(receiver.try_recv().unwrap().contains("shutdown_request"));
    quitting.worker.shutting_down.store(false, Ordering::SeqCst);
    assert!(!engine_exit_unexpected(&quitting.worker, run, false));
    assert!(engine_exit_unexpected(&quitting.worker, run + 2, false));
}

#[test]
fn counters_at_the_largest_value_do_not_overflow() {
    for (kind, data) in [
        (
            "video_tile_progress",
            json!({"frame_index": u64::MAX, "total_frames": u64::MAX, "total_tiles": 1}),
        ),
        (
            "video_frame_started",
            json!({"frame_index": u64::MAX, "total_frames": 1}),
        ),
        (
            "video_stage_progress",
            json!({"job_id": "", "stage": "x", "frame_index": u64::MAX, "total_frames": 5}),
        ),
        (
            "stage_started",
            json!({"stage_index": u64::MAX, "stage_count": 1}),
        ),
    ] {
        let directory = tempfile::tempdir().unwrap();
        let state = Arc::new(
            AppState::from_paths(crate::paths::AppPaths::under(directory.path())).unwrap(),
        );
        apply_worker_envelope(&state, &envelope(kind, data)).unwrap();
        assert!(
            state.runtime.lock().is_ok(),
            "{kind} poisoned the runtime lock"
        );
    }
}

#[test]
fn percentages_and_times_from_the_engine_stay_in_range() {
    let directory = tempfile::tempdir().unwrap();
    let state = batch_state(directory.path());
    {
        let mut runtime = lock(&state.runtime).unwrap();
        runtime.active_job_id = "a".into();
    }
    for data in [
        json!({"job_id": "a", "percentage": 1.0e9, "elapsed_seconds": -50.0,
                   "estimated_remaining_seconds": -1.0e12}),
        json!({"job_id": "a", "percentage": -5.0}),
    ] {
        apply_worker_envelope(&state, &envelope("progress", data)).unwrap();
        let runtime = lock(&state.runtime).unwrap();
        assert!(
            (0.0..=100.0).contains(&runtime.progress),
            "{}",
            runtime.progress
        );
        assert!(runtime.elapsed_seconds >= 0.0);
        assert!(runtime.estimated_remaining_seconds >= 0.0);
    }
    apply_worker_envelope(
        &state,
        &envelope(
            "video_tile_progress",
            json!({"job_id": "a", "frame_index": 90, "total_frames": 10,
                       "estimated_remaining_seconds": -3.0}),
        ),
    )
    .unwrap();
    let runtime = lock(&state.runtime).unwrap();
    // Out-of-range tile reports clamp; tiles never reach the saving mark on their own.
    assert_eq!(runtime.progress, 99.0);
    assert_eq!(runtime.estimated_remaining_seconds, 0.0);
}

#[test]
fn an_image_side_larger_than_32_bits_saturates() {
    assert_eq!(
        count32(&json!({"width": 5_000_000_000_u64}), "width"),
        u32::MAX
    );
    assert_eq!(count32(&json!({"width": 4096}), "width"), 4096);
    assert_eq!(count32(&json!({}), "width"), 0);
}

#[test]
fn an_engine_that_starts_and_stops_again_and_again_is_given_up_on() {
    let count = AtomicU32::new(0);
    let quick = Duration::from_secs(3);
    let delays: Vec<_> = (0..5)
        .map(|_| restart_delay(&count, quick, false, true))
        .collect();
    assert_eq!(
        delays,
        [
            Some(Duration::from_secs(1)),
            Some(Duration::from_secs(2)),
            Some(Duration::from_secs(3)),
            None,
            None
        ]
    );
}

#[test]
fn an_engine_that_ran_for_a_while_or_finished_a_job_starts_the_count_over() {
    let count = AtomicU32::new(0);
    let quick = Duration::from_secs(3);
    assert!(restart_delay(&count, quick, false, true).is_some());
    assert!(restart_delay(&count, quick, false, true).is_some());
    assert_eq!(
        restart_delay(&count, STABLE_RUN, false, true),
        Some(Duration::from_secs(1))
    );
    assert!(restart_delay(&count, quick, false, true).is_some());
    assert!(restart_delay(&count, quick, false, true).is_some());
    assert_eq!(
        restart_delay(&count, quick, true, true),
        Some(Duration::from_secs(1))
    );
}

#[test]
fn a_stop_the_host_asked_for_never_counts_as_a_failed_start() {
    let count = AtomicU32::new(0);
    for _ in 0..10 {
        assert_eq!(
            restart_delay(&count, Duration::from_secs(1), false, false),
            Some(Duration::ZERO)
        );
    }
    assert_eq!(count.load(Ordering::SeqCst), 0);
}

#[test]
fn the_engine_handshake_does_not_clear_the_failed_starts() {
    let directory = tempfile::tempdir().unwrap();
    let state =
        Arc::new(AppState::from_paths(crate::paths::AppPaths::under(directory.path())).unwrap());
    state.worker.restart_count.store(2, Ordering::SeqCst);
    let (sender, _receiver) = mpsc::channel();
    *lock(&state.worker.sender).unwrap() = Some(sender);
    let info = json!({"protocol_version": PROTOCOL_VERSION, "minimum_protocol_version": 1,
            "engine_id": "e", "engine_version": "1", "features": [], "model_formats": [],
            "video_engines": []});
    apply_worker_envelope(&state, &envelope("engine_info", info)).unwrap();
    assert_eq!(state.worker.restart_count.load(Ordering::SeqCst), 2);
}

#[test]
fn an_engine_that_does_not_exit_after_asking_for_a_restart_is_stopped() {
    let start = Instant::now();
    let mut since = None;
    assert!(!restart_overdue(false, &mut since, start));
    assert!(!restart_overdue(true, &mut since, start));
    assert!(!restart_overdue(
        true,
        &mut since,
        start + RESTART_EXIT_GRACE / 2
    ));
    assert!(restart_overdue(
        true,
        &mut since,
        start + RESTART_EXIT_GRACE
    ));
    // A fresh request starts its own grace period.
    assert!(!restart_overdue(
        false,
        &mut since,
        start + RESTART_EXIT_GRACE * 2
    ));
    assert!(!restart_overdue(
        true,
        &mut since,
        start + RESTART_EXIT_GRACE * 2
    ));
}

#[test]
fn capability_contract_preserves_every_supported_backend_identifier() {
    let device_specs = [
        ("mps", "mps", true),
        ("cpu", "cpu", false),
        ("cuda:0", "cuda", false),
        ("cuda:0", "rocm", false),
        ("xpu:0", "xpu", true),
        ("directml:0", "directml", true),
        ("openvino:8680677d06", "openvino", true),
        ("openvino:80d1d11eb7", "npu", true),
    ];

    for (id, backend, integrated) in device_specs {
        let capability: CapabilityInfo = serde_json::from_value(json!({
            "system_ram_total": 16,
            "system_ram_available": 8,
            "system_memory_pressure_percent": 0.0,
            "system_memory_pressure_level": "low",
            "system_compressed_memory": 0,
            "system_swap_total": 0,
            "system_swap_used": 0,
            "devices": [{
                "id": id,
                "type": backend,
                "name": backend,
                "total_memory": 16,
                "free_memory": 8,
                "supports_fp16": backend != "cpu",
                "is_integrated": integrated,
                "recommended_tile_sizes": [64, 128]
            }]
        }))
        .unwrap();

        assert_eq!(capability.devices[0].id, id);
        assert_eq!(capability.devices[0].device_type, backend);
        assert_eq!(capability.devices[0].is_integrated, integrated);
    }
}
fn photo_job(id: &str) -> Value {
    json!({"type": "job_request", "data": {
        "job_id": id, "image_path": fixture(&format!("/in/{id}.png")),
        "output_path": format!("/out/{id}.png"), "scratch_directory": "/work",
        "model_path": fixture("/models/span.pth"), "device": "mps", "neural_engine": true,
        "output_format": "png", "tile_size": 256, "halo": 16, "face_model_path": null,
        "stages": [{"kind": "upscale", "model_id": "span", "model_path": fixture("/models/span.pth")}]
    }})
}

/// `path`, written as on Unix ("/in/a.png"), as an absolute path on this platform: the
/// same text on Unix, on the current drive on Windows.
fn fixture(path: &str) -> String {
    std::path::absolute(path)
        .unwrap()
        .to_string_lossy()
        .into_owned()
}

/// Lets LocalSR use what the queued requests of these tests name: photos under /in,
/// models under /models, and results anywhere in the test's folder.
fn grant_fixtures(state: &AppState) {
    let root = state.paths.default_output.parent().unwrap();
    state.grants.grant_output_folder(root);
    state
        .grants
        .grant_media_folder(std::path::Path::new(&fixture("/in")));
    state
        .grants
        .grant_model_folder(std::path::Path::new(&fixture("/models")));
}

fn pending(messages: &[Value]) -> Vec<crate::database::PendingJob> {
    messages
        .iter()
        .map(|message| crate::database::PendingJob {
            chained_from: None,
            id: string(&message["data"], "job_id"),
            request_json: message.to_string(),
        })
        .collect()
}

#[test]
fn queued_photos_that_share_one_recipe_go_out_as_one_batch_in_queue_order() {
    let mut other = photo_job("d");
    other["data"]["halo"] = json!(32);
    let window = pending(&[
        photo_job("a"),
        photo_job("b"),
        photo_job("c"),
        other,
        photo_job("e"),
    ]);
    let (ids, message) = next_dispatch(&window, |_| true).unwrap().unwrap();
    // Never past a job with another recipe: the queue keeps its order.
    assert_eq!(ids, ["a", "b", "c"]);
    assert_eq!(message["type"], "image_batch_request");
    let jobs = message["data"]["jobs"].as_array().unwrap();
    assert_eq!(jobs.len(), 3);
    assert_eq!(jobs[1], photo_job("b")["data"]);
    let mut jpeg = photo_job("f");
    jpeg["data"]["output_format"] = json!("jpg");
    let mut jpeg_too = photo_job("g");
    jpeg_too["data"]["output_format"] = json!("jpg");
    let (ids, _) = next_dispatch(&pending(&[jpeg, jpeg_too]), |_| true)
        .unwrap()
        .unwrap();
    assert_eq!(ids, ["f", "g"]);
}

#[test]
fn a_job_with_reflections_is_never_batched() {
    // Two equal photos with Reflections alone at Same size: one stage with a model and no
    // parameters, which would otherwise make a batch.
    let alone = |id: &str| {
        let mut job = photo_job(id);
        job["data"]["model_path"] = json!("");
        job["data"]["stages"] = json!([{"kind": "dereflect", "step": "dereflect",
            "model_id": "windowseat_q4", "model_path": fixture("/models/windowseat-reflection")}]);
        job
    };
    let (ids, message) = next_dispatch(&pending(&[alone("a"), alone("b")]), |_| true)
        .unwrap()
        .unwrap();
    assert_eq!(ids, ["a"]);
    assert_eq!(message["type"], "job_request");
    for policy in [BatchPolicy::CoreMlOnly, BatchPolicy::Pipelined] {
        assert!(image_batch_key(&alone("a"), policy).is_none());
    }
}

#[test]
fn a_batch_never_exceeds_its_limit() {
    let window: Vec<Value> = (0..MAX_BATCH_PHOTOS + 3)
        .map(|index| photo_job(&format!("p{index}")))
        .collect();
    let (ids, message) = next_dispatch(&pending(&window), |_| true).unwrap().unwrap();
    assert_eq!(ids.len(), MAX_BATCH_PHOTOS);
    assert_eq!(
        message["data"]["jobs"].as_array().unwrap().len(),
        MAX_BATCH_PHOTOS
    );
}

#[test]
fn every_other_job_is_sent_as_before() {
    let changes: [(&str, Value); 6] = [
        ("device", json!("cpu")),
        ("neural_engine", json!(false)),
        ("face_model_path", json!("/models/face.pth")),
        (
            "stages",
            json!([{"kind": "restore"}, {"kind": "upscale", "model_path": "/models/span.pth"}]),
        ),
        (
            "stages",
            json!([{"kind": "upscale"}, {"kind": "face_restore", "model_path": "/f.pth"}]),
        ),
        ("model_path", json!("/models/hat.pth")),
    ];
    for (field, value) in changes {
        let mut first = photo_job("a");
        first["data"][field] = value.clone();
        let mut second = photo_job("b");
        second["data"][field] = value;
        let window = pending(&[first.clone(), second]);
        let (ids, message) = next_dispatch(&window, |path| path == fixture("/models/span.pth"))
            .unwrap()
            .unwrap();
        assert_eq!(ids, ["a"], "{field}");
        assert_eq!(message, first, "{field}");
    }
    for kind in ["video_job_request", "edit_job_request"] {
        let mut first = photo_job("a");
        first["type"] = json!(kind);
        let mut second = photo_job("b");
        second["type"] = json!(kind);
        let (ids, message) = next_dispatch(&pending(&[first.clone(), second]), |_| true)
            .unwrap()
            .unwrap();
        assert_eq!((ids.len(), message), (1, first));
    }
    // A single photo keeps the plain job request.
    let (ids, message) = next_dispatch(&pending(&[photo_job("a")]), |_| true)
        .unwrap()
        .unwrap();
    assert_eq!((ids.len(), message), (1, photo_job("a")));
    assert!(next_dispatch(&[], |_| true).unwrap().is_none());
}

fn batch_state(directory: &std::path::Path) -> Arc<AppState> {
    let state = Arc::new(AppState::from_paths(crate::paths::AppPaths::under(directory)).unwrap());
    let output = directory.join("out");
    std::fs::create_dir_all(&output).unwrap();
    let db = lock(&state.database).unwrap();
    for id in ["a", "b", "c"] {
        let mut job = photo_job(id);
        job["data"]["output_path"] = json!(output.join(format!("{id}.png")));
        db.insert_media(id, &fixture(&format!("/in/{id}.png")), id, "image")
            .unwrap();
        db.insert_job(id, id, &job.to_string()).unwrap();
    }
    drop(db);
    state
}

fn status(state: &AppState, id: &str) -> String {
    let jobs = lock(&state.database).unwrap().list_jobs().unwrap();
    jobs.into_iter().find(|job| job.id == id).unwrap().status
}

fn idle_state() -> AppState {
    let directory = tempfile::tempdir().unwrap();
    AppState::from_paths(crate::paths::AppPaths::under(directory.path())).unwrap()
}

fn envelope(kind: &str, data: Value) -> WorkerEnvelope {
    WorkerEnvelope {
        message_type: kind.into(),
        data,
    }
}

#[test]
fn a_dispatched_batch_shows_its_first_photo_and_keeps_the_others_queued() {
    let directory = tempfile::tempdir().unwrap();
    let state = batch_state(directory.path());
    ready_for_batches(&state);
    let (sender, receiver) = mpsc::channel();
    *lock(&state.worker.sender).unwrap() = Some(sender);

    assert!(begin_dispatch(&state, true).unwrap());
    let sent: Value = serde_json::from_str(&receiver.try_recv().unwrap()).unwrap();
    let runtime = lock(&state.runtime).unwrap().clone();
    assert_eq!(runtime.active_job_id, "a");
    assert_eq!(sent["type"], "image_batch_request");
    assert_eq!(runtime.active_batch_job_ids, ["a", "b", "c"]);
    // Each photo owns its scratch directory next to its output.
    let jobs = sent["data"]["jobs"].as_array().unwrap();
    let scratch: Vec<_> = jobs
        .iter()
        .map(|job| PathBuf::from(job["scratch_directory"].as_str().unwrap()))
        .collect();
    assert!(scratch.iter().all(|path| path.is_dir()));
    assert_eq!(
        scratch
            .iter()
            .collect::<std::collections::HashSet<_>>()
            .len(),
        3
    );
    // Only the photo on screen is starting; the others wait as queued photos.
    assert_eq!(status(&state, "a"), "starting");
    assert_eq!(status(&state, "b"), "queued");
    // Nothing else is dispatched while the batch runs.
    assert!(!begin_dispatch(&state, true).unwrap());
    lock(&state.worker.cancellation).unwrap().finish().unwrap();
}

/// B13: when the shown photo of a batch ends, its id is taken before the next photo is shown;
/// a Start, Retry on CPU or Resume in that gap must not send another job over the batch.
#[test]
fn nothing_is_dispatched_between_the_shown_batch_photo_ending_and_the_next_one_showing() {
    let directory = tempfile::tempdir().unwrap();
    let state = batch_state(directory.path());
    ready_for_batches(&state);
    let (sender, receiver) = mpsc::channel();
    *lock(&state.worker.sender).unwrap() = Some(sender);
    assert!(begin_dispatch(&state, true).unwrap());
    assert!(receiver.try_recv().is_ok());
    // The first half of the shown photo's end: the active id is gone, the batch is not.
    apply_job_envelope(
        &state,
        &envelope(
            "job_completed",
            json!({"job_id": "a", "output_path": "/out/a.png"}),
        ),
    )
    .unwrap();
    assert!(lock(&state.runtime).unwrap().active_job_id.is_empty());
    assert!(!begin_dispatch(&state, true).unwrap());
    assert!(
        receiver.try_recv().is_err(),
        "a job was sent over the batch"
    );
    assert_eq!(
        lock(&state.runtime).unwrap().active_batch_job_ids,
        ["a", "b", "c"]
    );
    lock(&state.worker.cancellation).unwrap().finish().unwrap();
}

/// B13: a dispatcher that found the engine free and then waited for the cancellation lock
/// checks again once it has it, instead of preparing over what started meanwhile.
#[test]
fn a_dispatcher_checks_again_after_waiting_for_the_cancellation_lock() {
    let directory = tempfile::tempdir().unwrap();
    let state = batch_state(directory.path());
    ready_for_batches(&state);
    let (sender, receiver) = mpsc::channel();
    *lock(&state.worker.sender).unwrap() = Some(sender);
    let held = lock(&state.worker.cancellation).unwrap();
    let dispatcher = {
        let state = Arc::clone(&state);
        std::thread::spawn(move || begin_dispatch(&state, false).unwrap())
    };
    std::thread::sleep(std::time::Duration::from_millis(300));
    // Meanwhile a batch holds the engine, between two of its photos.
    lock(&state.runtime).unwrap().active_batch_job_ids = vec!["x".into(), "y".into()];
    drop(held);
    assert!(!dispatcher.join().unwrap());
    assert!(
        receiver.try_recv().is_err(),
        "a job was sent over the batch"
    );
    assert_eq!(status(&state, "a"), "queued");
    assert_eq!(
        lock(&state.runtime).unwrap().active_batch_job_ids,
        ["x", "y"]
    );
}

#[test]
fn a_queued_job_naming_an_unapproved_checkpoint_fails_and_the_next_runs_without_the_permission() {
    let directory = tempfile::tempdir().unwrap();
    let state =
        Arc::new(AppState::from_paths(crate::paths::AppPaths::under(directory.path())).unwrap());
    let output = directory.path().join("out");
    std::fs::create_dir_all(&output).unwrap();
    let db = lock(&state.database).unwrap();
    // Requests as the queue file holds them.
    for (id, approved) in [("a", Some("1".repeat(64))), ("b", None)] {
        let mut job = photo_job(id);
        job["data"]["output_path"] = json!(output.join(format!("{id}.png")));
        job["data"]["model_path"] = json!(fixture("/models/own.pth"));
        job["data"]["approved_checkpoint_sha256"] = json!(approved);
        job["data"]["allow_unverified_checkpoint"] = json!(true);
        db.insert_media(id, &fixture(&format!("/in/{id}.png")), id, "image")
            .unwrap();
        db.insert_job(id, id, &job.to_string()).unwrap();
    }
    drop(db);
    ready_for_batches(&state);
    let (sender, receiver) = mpsc::channel();
    *lock(&state.worker.sender).unwrap() = Some(sender);

    assert!(begin_dispatch(&state, false).unwrap());
    assert_eq!(status(&state, "a"), "failed");
    let sent: Value = serde_json::from_str(&receiver.try_recv().unwrap()).unwrap();
    assert_eq!(sent["data"]["job_id"], "b");
    assert_eq!(sent["data"]["allow_unverified_checkpoint"], json!(false));
    assert!(receiver.try_recv().is_err());
    lock(&state.worker.cancellation).unwrap().finish().unwrap();
}

#[test]
fn a_queued_photo_with_a_jobs_field_is_checked_and_sent_as_one_job() {
    let directory = tempfile::tempdir().unwrap();
    let state =
        Arc::new(AppState::from_paths(crate::paths::AppPaths::under(directory.path())).unwrap());
    let output = directory.path().join("out");
    std::fs::create_dir_all(&output).unwrap();
    let db = lock(&state.database).unwrap();
    for (id, approved) in [("a", Some("1".repeat(64))), ("b", None)] {
        let mut job = photo_job(id);
        job["data"]["output_path"] = json!(output.join(format!("{id}.png")));
        job["data"]["model_path"] = json!(fixture("/models/own.pth"));
        job["data"]["approved_checkpoint_sha256"] = json!(approved);
        job["data"]["allow_unverified_checkpoint"] = json!(true);
        job["data"]["jobs"] = json!([]);
        db.insert_media(id, &fixture(&format!("/in/{id}.png")), id, "image")
            .unwrap();
        db.insert_job(id, id, &job.to_string()).unwrap();
    }
    drop(db);
    ready_for_batches(&state);
    let (sender, receiver) = mpsc::channel();
    *lock(&state.worker.sender).unwrap() = Some(sender);

    assert!(begin_dispatch(&state, false).unwrap());
    assert_eq!(status(&state, "a"), "failed");
    let sent: Value = serde_json::from_str(&receiver.try_recv().unwrap()).unwrap();
    assert_eq!(sent["type"], "job_request");
    assert_eq!(sent["data"]["job_id"], "b");
    assert_eq!(sent["data"]["allow_unverified_checkpoint"], json!(false));
    lock(&state.worker.cancellation).unwrap().finish().unwrap();
}

/// A state with the queued request `request` (job "q") and an engine ready for it.
fn queued(directory: &std::path::Path, mut request: Value) -> Arc<AppState> {
    let state = Arc::new(AppState::from_paths(crate::paths::AppPaths::under(directory)).unwrap());
    let output = directory.join("out");
    std::fs::create_dir_all(&output).unwrap();
    request["data"]["job_id"] = json!("q");
    let key = if request["type"] == "video_job_request" {
        "output_video_path"
    } else {
        "output_path"
    };
    request["data"][key] = json!(output.join("q.out"));
    let db = lock(&state.database).unwrap();
    db.insert_media("q", &fixture("/in/q.png"), "q", "image")
        .unwrap();
    db.insert_job("q", "q", &request.to_string()).unwrap();
    drop(db);
    ready_for_batches(&state);
    state
}

#[test]
fn a_queued_edit_runs_the_editing_runtime_the_host_resolves_when_it_is_sent() {
    let directory = tempfile::tempdir().unwrap();
    let program = |name: &str| {
        let path = directory.path().join(name).join("sd-cli");
        std::fs::create_dir_all(path.parent().unwrap()).unwrap();
        std::fs::write(&path, b"program").unwrap();
        std::fs::canonicalize(path).unwrap()
    };
    let (found, other, chosen) = (program("engine"), program("other"), program("chosen"));
    let edit = |runtime: &std::path::Path| {
        json!({"type": "edit_job_request", "data": {
            "image_path": fixture("/in/q.png"), "runtime_path": runtime.to_string_lossy()
        }})
    };
    let dispatch = |state: &Arc<AppState>| -> Option<Value> {
        let (sender, receiver) = mpsc::channel();
        *lock(&state.worker.sender).unwrap() = Some(sender);
        begin_dispatch(state, false).unwrap();
        let sent = receiver
            .try_recv()
            .ok()
            .map(|line| serde_json::from_str(&line).unwrap());
        lock(&state.worker.cancellation).unwrap().finish().unwrap();
        sent
    };

    // The queue file names another program: the runtime the host found is sent.
    let state = queued(&directory.path().join("a"), edit(&other));
    *lock(&state.edit_runtime).unwrap() = found.to_string_lossy().into_owned();
    let sent = dispatch(&state).unwrap();
    assert_eq!(sent["type"], "edit_job_request");
    assert_eq!(sent["data"]["runtime_path"], json!(found.to_string_lossy()));

    // One the user chose in LocalSR's file dialog stays.
    let state = queued(&directory.path().join("b"), edit(&chosen));
    *lock(&state.edit_runtime).unwrap() = found.to_string_lossy().into_owned();
    state.edit_programs.grant(&chosen.to_string_lossy());
    let sent = dispatch(&state).unwrap();
    assert_eq!(
        sent["data"]["runtime_path"],
        json!(chosen.to_string_lossy())
    );

    // Without a runtime of its own the host sends nothing, and the job fails.
    let state = queued(&directory.path().join("c"), edit(&other));
    assert!(dispatch(&state).is_none());
    assert_eq!(status(&state, "q"), "failed");
}

#[test]
fn a_queued_quick_edit_loads_the_lightning_file_installed_when_it_is_sent() {
    let directory = tempfile::tempdir().unwrap();
    let runtime = directory.path().join("engine").join("sd-cli");
    std::fs::create_dir_all(runtime.parent().unwrap()).unwrap();
    std::fs::write(&runtime, b"program").unwrap();
    let runtime = std::fs::canonicalize(runtime).unwrap();
    let edit = |speed: &str| {
        json!({"type": "edit_job_request", "data": {
            "image_path": fixture("/in/q.png"), "model_id": "qwen_edit_2511_q2_k",
            "runtime_path": runtime.to_string_lossy(), "speed": speed,
            "lightning_lora_path": "/elsewhere/Qwen-Image-Edit-2511-Lightning-4steps-V1.0-bf16.safetensors"
        }})
    };
    let prepare = |name: &str, speed: &str, features: &[&str]| {
        let state = queued(&directory.path().join(name), edit(speed));
        *lock(&state.edit_runtime).unwrap() = runtime.to_string_lossy().into_owned();
        lock(&state.engine).unwrap().as_mut().unwrap().features =
            features.iter().map(|feature| feature.to_string()).collect();
        state
    };
    let install_lora = |state: &AppState| {
        let addons = crate::editing::addons_in(&state.model_root()).unwrap();
        let addon = &addons[0];
        let folder = state.model_root().join(&addon.family);
        std::fs::create_dir_all(&folder).unwrap();
        let path = folder.join(&addon.files[0].filename);
        std::fs::File::create(&path)
            .unwrap()
            .set_sparse_len(addon.files[0].size_bytes)
            .unwrap();
        path
    };
    let dispatch = |state: &Arc<AppState>| -> Option<Value> {
        let (sender, receiver) = mpsc::channel();
        *lock(&state.worker.sender).unwrap() = Some(sender);
        begin_dispatch(state, false).unwrap();
        let sent = receiver
            .try_recv()
            .ok()
            .map(|line| serde_json::from_str(&line).unwrap());
        lock(&state.worker.cancellation).unwrap().finish().unwrap();
        sent
    };

    // The file installed now is sent, not the path the queue file holds.
    let state = prepare("a", "lightning", &["image_edit", "edit_lightning"]);
    let installed = install_lora(&state);
    let sent = dispatch(&state).unwrap();
    assert_eq!(sent["data"]["speed"], "lightning");
    assert_eq!(
        sent["data"]["lightning_lora_path"],
        json!(installed.to_string_lossy())
    );

    // Removed since it was queued: the job fails unsent.
    let state = prepare("b", "lightning", &["image_edit", "edit_lightning"]);
    assert!(dispatch(&state).is_none());
    assert_eq!(status(&state, "q"), "failed");

    // An engine without the feature would run 40 steps: nothing is sent.
    let state = prepare("c", "lightning", &["image_edit"]);
    install_lora(&state);
    assert!(dispatch(&state).is_none());
    assert_eq!(status(&state, "q"), "failed");

    // A Best edit names no LoRA, whatever the queue file says.
    let state = prepare("d", "full", &["image_edit"]);
    let sent = dispatch(&state).unwrap();
    assert!(sent["data"].get("lightning_lora_path").is_none(), "{sent}");
}

/// A queued job whose feature the engine running now does not list is refused when it is
/// sent, with the text of the queue-time check, and one the engine can run goes out with
/// the field.
#[test]
fn a_queued_job_is_refused_when_the_engine_it_is_sent_to_lacks_its_feature() {
    let directory = tempfile::tempdir().unwrap();
    let runtime = directory.path().join("engine").join("sd-cli");
    std::fs::create_dir_all(runtime.parent().unwrap()).unwrap();
    std::fs::write(&runtime, b"program").unwrap();
    let runtime = std::fs::canonicalize(runtime).unwrap();
    let edit = |extra: Value| {
        let mut data = json!({"image_path": fixture("/in/q.png"), "model_id": "qwen_edit_2511_q2_k",
            "runtime_path": runtime.to_string_lossy()});
        data.as_object_mut()
            .unwrap()
            .extend(extra.as_object().unwrap().clone());
        json!({"type": "edit_job_request", "data": data})
    };
    let weaker_fix = json!({"type": "job_request", "data": {
        "image_path": fixture("/in/q.png"), "model_path": fixture("/models/span.pth"),
        "stages": [
            {"kind": "restore", "role": "fix", "fix": "noise", "model_id": "denoise_realplksr_1x",
             "model_path": fixture("/models/span.pth"), "params": {"strength": 0.5}},
            {"kind": "upscale", "role": "primary", "model_id": "localsr_quick_x4_v1",
             "model_path": fixture("/models/span.pth")}
        ]
    }});
    let kandinsky = json!({"type": "job_request", "data": {
        "image_path": fixture("/in/q.png"), "model_path": "",
        "stages": [{"kind": "upscale", "role": "primary",
                    "model_id": "kandinsky_imagesr_2_q8", "model_path": ""}]
    }});
    let cases = [
        (
            "slow motion",
            json!({"type": "video_job_request", "data": {
                "video_path": fixture("/in/q.png"), "slow_motion": true}}),
            "video_slow_motion",
            "cannot make slow motion",
        ),
        (
            "fix strength",
            weaker_fix,
            "fix_strength",
            "cannot change a fix's strength",
        ),
        (
            "Kandinsky",
            kandinsky,
            "image_kandinsky_sr",
            "cannot run Kandinsky ImageSR",
        ),
        (
            "edit placement",
            edit(json!({"edit_text_encoder": "cpu"})),
            "edit_placement",
            "where the text encoder or VAE run",
        ),
        (
            "edit VAE placement",
            edit(json!({"edit_vae": "gpu"})),
            "edit_placement",
            "where the text encoder or VAE run",
        ),
        (
            "edit memory limit",
            edit(json!({"edit_vram_limit_mb": 8192})),
            "edit_expert",
            "edit memory or size overrides",
        ),
        (
            "edit any size",
            edit(json!({"edit_allow_any_size": true})),
            "edit_expert",
            "edit memory or size overrides",
        ),
        (
            "edit over minimum",
            edit(json!({"edit_allow_over_minimum": true})),
            "edit_expert",
            "edit memory or size overrides",
        ),
    ];
    for (index, (name, request, feature, text)) in cases.into_iter().enumerate() {
        let prepare = |sub: &str, features: &[&str]| {
            let state = queued(
                &directory.path().join(format!("{index}{sub}")),
                request.clone(),
            );
            *lock(&state.edit_runtime).unwrap() = runtime.to_string_lossy().into_owned();
            lock(&state.engine).unwrap().as_mut().unwrap().features =
                features.iter().map(|feature| feature.to_string()).collect();
            if let Some(bundle) = lock(&state.catalog)
                .unwrap()
                .photo_models
                .iter_mut()
                .find(|model| model.model_id == "kandinsky_imagesr_2_q8")
            {
                let folder = state.model_root().join("kandinsky_imagesr_2");
                std::fs::create_dir_all(&folder).unwrap();
                bundle.installed = true;
                bundle.installed_path = Some(folder.to_string_lossy().into_owned());
            }
            state.grants.grant_model_folder(&state.model_root());
            state
        };
        let dispatch = |state: &Arc<AppState>| -> Option<Value> {
            let (sender, receiver) = mpsc::channel();
            *lock(&state.worker.sender).unwrap() = Some(sender);
            begin_dispatch(state, false).unwrap();
            let sent = receiver
                .try_recv()
                .ok()
                .map(|line| serde_json::from_str(&line).unwrap());
            lock(&state.worker.cancellation).unwrap().finish().unwrap();
            sent
        };
        let base = [
            "image",
            "video",
            "image_edit",
            "edit_lightning",
            "stage_params",
        ];

        // Queued for an engine that had the feature, sent to one that has not.
        let state = prepare("a", &base);
        assert!(dispatch(&state).is_none(), "{name}");
        let jobs = lock(&state.database).unwrap().list_jobs().unwrap();
        assert_eq!(jobs[0].status, "failed", "{name}");
        assert!(jobs[0].error.contains(text), "{name}: {}", jobs[0].error);

        // The engine that lists it gets the request with the field.
        let mut features = base.to_vec();
        features.push(feature);
        let state = prepare("b", &features);
        assert!(dispatch(&state).is_some(), "{name}: capable engine");
    }
}

#[test]
fn a_queued_video_runs_the_ffmpeg_the_settings_name_when_it_is_sent() {
    let directory = tempfile::tempdir().unwrap();
    for (index, setting) in ["/opt/tools/ffmpeg", ""].into_iter().enumerate() {
        let request = json!({"type": "video_job_request", "data": {
            "video_path": fixture("/in/q.mov"), "external_ffmpeg": "/opt/other/ffmpeg"
        }});
        let state = queued(&directory.path().join(index.to_string()), request);
        lock(&state.settings).unwrap().external_ffmpeg_path = setting.into();
        let (sender, receiver) = mpsc::channel();
        *lock(&state.worker.sender).unwrap() = Some(sender);
        assert!(begin_dispatch(&state, false).unwrap());
        let sent: Value = serde_json::from_str(&receiver.try_recv().unwrap()).unwrap();
        assert_eq!(sent["type"], "video_job_request");
        if setting.is_empty() {
            assert!(sent["data"].get("external_ffmpeg").is_none(), "{sent}");
        } else {
            assert_eq!(sent["data"]["external_ffmpeg"], json!(setting));
        }
        lock(&state.worker.cancellation).unwrap().finish().unwrap();
    }
}

#[test]
fn a_queued_request_of_a_kind_the_queue_never_holds_fails_unsent() {
    let directory = tempfile::tempdir().unwrap();
    for (index, kind) in [
        "media_probe_request",
        "benchmark_request",
        "image_batch_request",
        "shutdown_request",
    ]
    .into_iter()
    .enumerate()
    {
        let request = json!({"type": kind, "data": {
            "media_path": "/in/q.mov", "external_ffmpeg": "/opt/other/ffmpeg", "jobs": []
        }});
        let state = queued(&directory.path().join(index.to_string()), request);
        let (sender, receiver) = mpsc::channel();
        *lock(&state.worker.sender).unwrap() = Some(sender);
        assert!(begin_dispatch(&state, false).unwrap(), "{kind}");
        assert!(receiver.try_recv().is_err(), "{kind}");
        assert_eq!(status(&state, "q"), "failed", "{kind}");
        lock(&state.worker.cancellation).unwrap().finish().unwrap();
    }
}

#[test]
fn a_first_job_changed_in_the_queue_file_after_its_check_is_not_sent() {
    let directory = tempfile::tempdir().unwrap();
    let state = batch_state(directory.path());
    ready_for_batches(&state);
    let (sender, receiver) = mpsc::channel();
    *lock(&state.worker.sender).unwrap() = Some(sender);
    // Another program rewrites the first job between the two reads of the queue: it now
    // names an own checkpoint the user never approved.
    let mut changed = photo_job("a");
    changed["data"]["output_path"] = json!(directory.path().join("out/a.png"));
    changed["data"]["model_path"] = json!(fixture("/models/own.pth"));
    changed["data"]["approved_checkpoint_sha256"] = json!("1".repeat(64));
    changed["data"]["allow_unverified_checkpoint"] = json!(true);
    let queue = state.paths.database.clone();
    BETWEEN_QUEUE_READS.set(Some(Box::new(move || {
        rusqlite::Connection::open(queue)
            .unwrap()
            .execute(
                "UPDATE jobs SET request_json=?1 WHERE id='a'",
                [changed.to_string()],
            )
            .unwrap();
    })));

    assert!(begin_dispatch(&state, true).unwrap());
    assert_eq!(status(&state, "a"), "failed");
    let sent: Value = serde_json::from_str(&receiver.try_recv().unwrap()).unwrap();
    assert_eq!(sent["type"], "image_batch_request");
    let jobs = sent["data"]["jobs"].as_array().unwrap();
    assert_eq!(
        jobs.iter()
            .map(|job| string(job, "job_id"))
            .collect::<Vec<_>>(),
        ["b", "c"]
    );
    assert!(jobs
        .iter()
        .all(|job| job["allow_unverified_checkpoint"] != json!(true)));
    lock(&state.worker.cancellation).unwrap().finish().unwrap();
}

/// Another program rewrites the request of queued job `id` in the queue file.
fn rewrite_queued_request(state: &AppState, id: &str, request: &Value) {
    rusqlite::Connection::open(&state.paths.database)
        .unwrap()
        .execute(
            "UPDATE jobs SET request_json=?1 WHERE id=?2",
            [request.to_string(), id.to_owned()],
        )
        .unwrap();
}

/// The error a job ended with.
fn failure(state: &AppState, id: &str) -> String {
    let jobs = lock(&state.database).unwrap().list_jobs().unwrap();
    jobs.into_iter().find(|job| job.id == id).unwrap().error
}

/// A request of `kind` for job "p" as Start queues it in the profile at `root`: the photo or
/// video in `root/photos`, the result in `root/out`, models in the model folder and the
/// mask in the folder the host draws masks into.
fn granted_request(kind: &str, root: &Path) -> Value {
    let paths = crate::paths::AppPaths::under(root);
    let (photos, out, models) = (root.join("photos"), root.join("out"), &paths.model_root);
    let runtime = root.join("engine").join("sd-cli");
    let mask = crate::repair_mask::masks_root(&paths.next_root).join("p.png");
    let common = json!({"job_id": "p", "device": "cpu", "neural_engine": false,
        "tile_size": 256, "halo": 16});
    let mut request = match kind {
        "job_request" => json!({"type": kind, "data": {
            "image_path": photos.join("p.png"), "output_path": out.join("p.png"),
            "model_path": models.join("span.pth"), "face_model_path": models.join("face.pth"),
            "output_format": "png",
            "stages": [{"kind": "repair", "model_path": models.join("migan.onnx"), "mask_path": mask},
                       {"kind": "upscale", "model_path": models.join("span.pth")}]
        }}),
        "video_job_request" => json!({"type": kind, "data": {
            "video_path": photos.join("p.mov"), "output_video_path": out.join("p.mp4"),
            "model_path": "", "bundle_dir": models.join("seedvr2"),
            "interpolation_bundle_dir": models.join("rife"),
            "audio_denoise_bundle_dir": models.join("deepfilternet")
        }}),
        _ => json!({"type": kind, "data": {
            "image_path": photos.join("p.png"), "output_path": out.join("p.png"),
            "bundle_dir": "", "runtime_path": runtime, "speed": "full",
            "mask_path": mask,
            "reference_paths": [photos.join("ref.png")],
            "custom_files": {"diffusion": models.join("own").join("diffusion.gguf"),
                             "vae": models.join("own").join("vae.safetensors")}
        }}),
    };
    for (key, value) in common.as_object().unwrap() {
        request["data"][key] = value.clone();
    }
    if kind == "edit_job_request" {
        request["data"]["device"] = json!("mps");
    }
    request
}

/// A ready engine with `request` queued in the profile at `root`, the photo and output
/// folders granted as choosing them in LocalSR's dialogs leaves them.
fn queued_in_granted_folders(root: &Path, request: &Value) -> Arc<AppState> {
    let state = Arc::new(AppState::from_paths(crate::paths::AppPaths::under(root)).unwrap());
    for folder in ["photos", "out", "elsewhere", "engine"] {
        std::fs::create_dir_all(root.join(folder)).unwrap();
    }
    std::fs::write(root.join("engine").join("sd-cli"), b"program").unwrap();
    *lock(&state.edit_runtime).unwrap() = root
        .join("engine")
        .join("sd-cli")
        .to_string_lossy()
        .into_owned();
    state.grants.grant_media_folder(&root.join("photos"));
    state.grants.grant_output_folder(&root.join("out"));
    let media = request["data"]["image_path"]
        .as_str()
        .or(request["data"]["video_path"].as_str())
        .unwrap_or_default();
    let db = lock(&state.database).unwrap();
    db.insert_media("p", media, "p", "image").unwrap();
    db.insert_job("p", "p", &request.to_string()).unwrap();
    drop(db);
    *lock(&state.engine).unwrap() = Some(
        serde_json::from_value(json!({"protocol_version": 1, "minimum_protocol_version": 1,
            "engine_id": "e", "engine_version": "1", "features": ["image", "image_edit", "edit_mask", "edit_references"],
            "model_formats": [], "video_engines": []}))
        .unwrap(),
    );
    lock(&state.runtime).unwrap().worker = "ready".into();
    state
}

#[test]
fn host_security_dispatch_preflight_refuses_ungranted_outputs() {
    for (kind, field) in [
        ("job_request", "output_path"),
        ("edit_job_request", "output_path"),
        ("video_job_request", "output_video_path"),
    ] {
        let directory = tempfile::tempdir().unwrap();
        let root = directory.path();
        let request = granted_request(kind, root);
        let state = queued_in_granted_folders(root, &request);
        assert!(crate::commands::check_queued_request(&state, "p", &request.to_string()).is_ok());
        let mut outside = request.clone();
        outside["data"][field] = json!(root.join("elsewhere").join("output.png"));
        assert!(
            crate::commands::check_queued_request(&state, "p", &outside.to_string()).is_err(),
            "{kind}"
        );
    }
}

#[test]
fn host_security_dispatch_preflight_refuses_unc_output_text() {
    let directory = tempfile::tempdir().unwrap();
    let root = directory.path();
    let mut request = granted_request("job_request", root);
    let state = queued_in_granted_folders(root, &request);
    request["data"]["output_path"] = json!(r"\\test.invalid\share\output.png");
    assert!(crate::commands::check_queued_request(&state, "p", &request.to_string()).is_err());
}

#[test]
fn host_security_dispatch_preflight_and_tidy_use_row_identity() {
    let directory = tempfile::tempdir().unwrap();
    let root = directory.path();
    let request = granted_request("job_request", root);
    let state = queued_in_granted_folders(root, &request);
    let old = root.join("old.gguf");
    std::fs::write(&old, b"fixture").unwrap();
    state
        .grants
        .reconcile_models(old.to_str().unwrap(), &[], &Default::default(), &[]);
    state
        .grants
        .hold_models_for_job("other", std::slice::from_ref(&old));
    state
        .grants
        .reconcile_models("", &[], &Default::default(), &[]);
    assert!(state.grants.check_queued_model_path(&old, "other").is_ok());
    let mut mismatched = request;
    mismatched["data"]["job_id"] = json!("other");
    rewrite_queued_request(&state, "p", &mismatched);
    tidy_before_dispatch(&state);
    let refusal = crate::commands::check_queued_request(&state, "p", &mismatched.to_string());
    let released = state.grants.check_queued_model_path(&old, "other").is_err();
    assert_eq!((refusal.is_err(), released), (true, true));
}

#[test]
fn host_security_a_full_output_volume_only_fails_its_own_row() {
    let directory = tempfile::tempdir().unwrap();
    let root = directory.path();
    let state = batch_state(root);
    ready_for_batches(&state);
    let full = root.join("full");
    std::fs::create_dir(&full).unwrap();
    state.grants.grant_output_folder(&full);
    state.grants.grant_output_folder(&root.join("out"));
    let mut first = photo_job("a");
    first["data"]["output_path"] = json!(full.join("a.png"));
    rewrite_queued_request(&state, "a", &first);
    let (sender, receiver) = mpsc::channel();
    *lock(&state.worker.sender).unwrap() = Some(sender);
    crate::disk_room::set_test_folder_volume(Some((full, short_volume())));
    let outcome = begin_dispatch(&state, false);
    crate::disk_room::set_test_folder_volume(None);
    assert!(outcome.unwrap());
    assert_eq!(status(&state, "a"), "failed");
    assert_eq!(status(&state, "b"), "starting");
    let sent: Value = serde_json::from_str(&receiver.try_recv().unwrap()).unwrap();
    assert_eq!(sent["data"]["job_id"], "b");
    assert_eq!(status(&state, "c"), "queued");
    lock(&state.worker.cancellation).unwrap().finish().unwrap();
}

#[test]
fn a_queued_job_naming_a_file_outside_what_localsr_may_use_now_fails_unsent() {
    let directory = tempfile::tempdir().unwrap();
    type Elsewhere = fn(&Path) -> PathBuf;
    let away: Elsewhere = |root| root.join("elsewhere").join("p.png");
    #[cfg_attr(not(unix), allow(unused_mut))]
    let mut cases: Vec<(&str, &str, Elsewhere)> = vec![
        ("job_request", "/data/image_path", away),
        ("job_request", "/data/model_path", away),
        ("job_request", "/data/face_model_path", away),
        ("job_request", "/data/stages/0/model_path", away),
        ("job_request", "/data/stages/1/model_path", away),
        ("job_request", "/data/stages/0/mask_path", away),
        ("video_job_request", "/data/video_path", away),
        ("video_job_request", "/data/bundle_dir", away),
        ("video_job_request", "/data/interpolation_bundle_dir", away),
        ("video_job_request", "/data/audio_denoise_bundle_dir", away),
        ("edit_job_request", "/data/image_path", away),
        ("edit_job_request", "/data/custom_files/vae", away),
        ("edit_job_request", "/data/mask_path", away),
        ("edit_job_request", "/data/reference_paths/0", away),
    ];
    #[cfg(unix)]
    cases.push(("job_request", "/data/stages/0/mask_path", |root| {
        // A link in the folder the host draws masks into, to a file outside it.
        let next_root = crate::paths::AppPaths::under(root).next_root;
        let link = crate::repair_mask::masks_root(&next_root).join("link.png");
        std::fs::create_dir_all(link.parent().unwrap()).unwrap();
        std::fs::write(root.join("elsewhere").join("p.png"), b"png").unwrap();
        std::os::unix::fs::symlink(root.join("elsewhere").join("p.png"), &link).unwrap();
        link
    }));
    // EQ H-3: the folder the host copies references into allows a plain file in a folder of
    // its own there, nothing a queue row can make point elsewhere.
    fn copies(root: &Path) -> (PathBuf, PathBuf) {
        let next_root = crate::paths::AppPaths::under(root).next_root;
        let folder = crate::reference_copies::copies_root(&next_root).join("f");
        std::fs::create_dir_all(&folder).unwrap();
        std::fs::write(root.join("elsewhere").join("p.png"), b"png").unwrap();
        (next_root, folder)
    }
    let hard_link: Elsewhere = |root| {
        // A second name in the copies' folder for a file outside it.
        let (_, folder) = copies(root);
        let link = folder.join("0-hard.png");
        std::fs::hard_link(root.join("elsewhere").join("p.png"), &link).unwrap();
        link
    };
    cases.push(("edit_job_request", "/data/reference_paths/0", hard_link));
    cases.push(("edit_job_request", "/data/reference_paths/0", |root| {
        // Out of the folder with `..`, to a file the host keeps beside it.
        let (next_root, folder) = copies(root);
        std::fs::write(next_root.join("settings.png"), b"png").unwrap();
        folder.join("..").join("..").join("settings.png")
    }));
    cases.push(("edit_job_request", "/data/reference_paths/0", |root| {
        // A file at the top of the copies' folder, in no folder of its own.
        let (_, folder) = copies(root);
        let top = folder.parent().unwrap().join("top.png");
        std::fs::write(&top, b"png").unwrap();
        top
    }));
    #[cfg(unix)]
    cases.push(("edit_job_request", "/data/reference_paths/0", |root| {
        // A link in a copy folder to a file outside it.
        let (_, folder) = copies(root);
        let link = folder.join("0-link.png");
        std::os::unix::fs::symlink(root.join("elsewhere").join("p.png"), &link).unwrap();
        link
    }));
    #[cfg(unix)]
    cases.push(("edit_job_request", "/data/reference_paths/0", |root| {
        // A copy folder that is a link to a folder outside.
        let (_, folder) = copies(root);
        let linked = folder.parent().unwrap().join("g");
        std::os::unix::fs::symlink(root.join("elsewhere"), &linked).unwrap();
        linked.join("p.png")
    }));
    let dispatch = |state: &Arc<AppState>| -> Option<Value> {
        let (sender, receiver) = mpsc::channel();
        *lock(&state.worker.sender).unwrap() = Some(sender);
        begin_dispatch(state, false).unwrap();
        let sent = receiver
            .try_recv()
            .ok()
            .map(|line| serde_json::from_str(&line).unwrap());
        lock(&state.worker.cancellation).unwrap().finish().unwrap();
        sent
    };

    // Each request as Start queues it runs.
    for kind in ["job_request", "video_job_request", "edit_job_request"] {
        let root = directory.path().join(kind);
        let state = queued_in_granted_folders(&root, &granted_request(kind, &root));
        let sent = dispatch(&state).unwrap_or_else(|| panic!("{kind}: {}", failure(&state, "p")));
        assert_eq!(sent["type"], kind);
    }
    // The queue file names one file elsewhere: nothing is sent.
    for (index, (kind, field, elsewhere)) in cases.into_iter().enumerate() {
        let root = directory.path().join(index.to_string());
        let mut request = granted_request(kind, &root);
        let state = queued_in_granted_folders(&root, &request);
        *request.pointer_mut(field).unwrap() = json!(elsewhere(&root));
        rewrite_queued_request(&state, "p", &request);
        assert!(dispatch(&state).is_none(), "{kind} {field}");
        assert_eq!(status(&state, "p"), "failed", "{kind} {field}");
        assert_eq!(
            failure(&state, "p"),
            "This file is no longer in a folder LocalSR may use. Add it again.",
            "{kind} {field}"
        );
    }
}

#[test]
fn a_photo_naming_a_file_outside_what_localsr_may_use_is_not_sent_with_a_batch() {
    let directory = tempfile::tempdir().unwrap();
    let state = batch_state(directory.path());
    let mut b = photo_job("b");
    b["data"]["output_path"] = json!(directory.path().join("out").join("b.png"));
    b["data"]["image_path"] = json!(directory.path().join("elsewhere").join("b.png"));
    rewrite_queued_request(&state, "b", &b);
    ready_for_batches(&state);
    let (sender, receiver) = mpsc::channel();
    *lock(&state.worker.sender).unwrap() = Some(sender);

    assert!(begin_dispatch(&state, true).unwrap());
    let sent: Value = serde_json::from_str(&receiver.try_recv().unwrap()).unwrap();
    assert_eq!(sent["type"], "job_request");
    assert_eq!(sent["data"]["job_id"], "a");
    assert_eq!(status(&state, "b"), "queued");
    lock(&state.worker.cancellation).unwrap().finish().unwrap();
}

#[test]
fn a_job_queued_before_a_restart_runs_with_the_folders_the_restart_grants() {
    let directory = tempfile::tempdir().unwrap();
    let root = directory.path();
    let paths = crate::paths::AppPaths::under(root);
    let photo = granted_request("job_request", root);
    let mut again = photo.clone();
    again["data"]["job_id"] = json!("p2");
    // The queue file names another file of the photo folder than the media item: the
    // folder was granted for the run that ended, the media list is kept.
    let mut stray = photo.clone();
    stray["data"]["job_id"] = json!("q");
    stray["data"]["image_path"] = json!(root.join("photos").join("other.png"));
    stray["data"]["output_path"] = json!(root.join("out").join("q.png"));
    {
        let state = queued_in_granted_folders(root, &photo);
        let db = lock(&state.database).unwrap();
        db.cancel_queued_jobs().unwrap();
        let q = root.join("photos").join("q.png");
        db.insert_media("q", &q.to_string_lossy(), "q", "image")
            .unwrap();
        db.insert_job("q", "q", &stray.to_string()).unwrap();
        db.insert_job("p2", "p", &again.to_string()).unwrap();
        drop(db);
        // The output folder chosen in the last run is in the settings it saved.
        let saved = crate::types::UiSettings {
            output_directory: root.join("out").to_string_lossy().into_owned(),
            ..crate::types::UiSettings::default()
        };
        crate::settings::save(&paths, &saved, &[]).unwrap();
    }

    let state = Arc::new(AppState::from_paths(paths).unwrap());
    *lock(&state.engine).unwrap() = Some(
        serde_json::from_value(json!({"protocol_version": 1, "minimum_protocol_version": 1,
            "engine_id": "e", "engine_version": "1", "features": ["image"],
            "model_formats": [], "video_engines": []}))
        .unwrap(),
    );
    lock(&state.runtime).unwrap().worker = "ready".into();
    let (sender, receiver) = mpsc::channel();
    *lock(&state.worker.sender).unwrap() = Some(sender);

    assert!(begin_dispatch(&state, false).unwrap());
    assert_eq!(status(&state, "q"), "failed");
    let sent: Value = serde_json::from_str(&receiver.try_recv().unwrap()).unwrap();
    assert_eq!(sent["data"]["job_id"], "p2");
    assert_eq!(
        sent["data"]["image_path"],
        json!(root.join("photos").join("p.png"))
    );
    lock(&state.worker.cancellation).unwrap().finish().unwrap();
}

/// A ready engine and a state Start can queue a photo in: photo "a" ready in
/// `root/photos` and HAT-S installed in the model folder.
fn ready_to_start(root: &Path) -> Arc<AppState> {
    let state = Arc::new(AppState::from_paths(crate::paths::AppPaths::under(root)).unwrap());
    let photo = root.join("photos").join("a.png");
    std::fs::create_dir_all(photo.parent().unwrap()).unwrap();
    std::fs::write(&photo, b"source").unwrap();
    state.grants.grant_media_file(&photo);
    let photo = photo.to_string_lossy();
    let db = lock(&state.database).unwrap();
    db.insert_media("a", &photo, "a.png", "image").unwrap();
    db.update_media_probe(
        &photo, "image", 200, 150, 1, 0.0, 0.0, "", "", "", false, "",
    )
    .unwrap();
    drop(db);
    let checkpoint = state.model_root().join("hat.pth");
    std::fs::create_dir_all(checkpoint.parent().unwrap()).unwrap();
    std::fs::write(&checkpoint, b"weights").unwrap();
    for model in &mut lock(&state.catalog).unwrap().models {
        if model.model_id == "hat_s_x4" {
            model.installed = true;
            model.installed_path = Some(checkpoint.to_string_lossy().into_owned());
        }
    }
    lock(&state.capabilities).unwrap().system_ram_total = 8 << 30;
    *lock(&state.engine).unwrap() = Some(
        serde_json::from_value(json!({"protocol_version": 1, "minimum_protocol_version": 1,
            "engine_id": "e", "engine_version": "1", "features": ["image"],
            "model_formats": [], "video_engines": []}))
        .unwrap(),
    );
    lock(&state.runtime).unwrap().worker = "ready".into();
    state
}

/// Start for photo "a" into `output`, as the window sends it.
fn start_into(output: &Path) -> crate::types::StartBatchInput {
    serde_json::from_value(json!({
        "media_ids": ["a"], "batch_mode": false, "task": "upscale", "model_id": "hat_s_x4",
        "video_model_id": "frame_by_frame", "fix_stages": [], "custom_model_path": "",
        "output_directory": output, "output_format": "png", "output_scale": 4,
        "preserve_metadata": true, "jpeg_quality": 98, "device": "cpu", "tile_size": 256,
        "halo": 32, "precision": "fp32", "safe_memory": false, "deflicker": false,
        "deflicker_window": 3, "video_container": "mp4", "video_crf": 18,
        "enable_face_model": false, "face_fidelity": 70, "enable_live_preview": false,
        "allow_unsafe_pickle_model": false
    }))
    .unwrap()
}

/// Output folder `folder` chosen in LocalSR's dialog and saved in the settings.
fn choose_output(state: &AppState, folder: &Path) {
    std::fs::create_dir_all(folder).unwrap();
    state.grants.grant_output_folder(folder);
    crate::commands::save_settings_checked(
        state,
        crate::types::UiSettings {
            output_directory: folder.to_string_lossy().into_owned(),
            ..crate::types::UiSettings::default()
        },
    )
    .unwrap();
}

/// A photo queued into folder A, then B chosen and saved while the queue is paused, so
/// A is no longer an output folder.
fn queued_into_a_then_b_chosen(root: &Path) -> Arc<AppState> {
    let state = ready_to_start(root);
    choose_output(&state, &root.join("A"));
    crate::commands::start_jobs_checked(&state, start_into(&root.join("A"))).unwrap();
    set_queue_paused_locked(&state, true);
    choose_output(&state, &root.join("B"));
    assert!(state.grants.check_output_folder(&root.join("A")).is_err());
    set_queue_paused_locked(&state, false);
    state
}

#[test]
fn host_security_a_replaced_output_folder_needs_a_current_grant() {
    let directory = tempfile::tempdir().unwrap();
    let root = directory.path();
    let state = queued_into_a_then_b_chosen(root);
    let pending = lock(&state.database)
        .unwrap()
        .next_queued_job()
        .unwrap()
        .unwrap();
    let request: Value = serde_json::from_str(&pending.request_json).unwrap();
    assert!(request["data"]["expected_output_dir_identity"].is_object());
    assert!(
        crate::commands::check_queued_request(&state, &pending.id, &pending.request_json).is_ok()
    );
    let output = root.join("A");
    std::fs::rename(&output, root.join("old")).unwrap();
    std::fs::create_dir(&output).unwrap();
    assert!(
        crate::commands::check_queued_request(&state, &pending.id, &pending.request_json).is_err()
    );
    state.grants.grant_output_folder(&output);
    let identity =
        crate::commands::check_queued_request(&state, &pending.id, &pending.request_json).unwrap();
    assert_eq!(
        identity,
        crate::verified_dir::VerifiedDirHandle::open_existing(&output)
            .unwrap()
            .identity()
    );
}

#[test]
fn host_security_cpu_retry_only_holds_a_currently_granted_model() {
    let directory = tempfile::tempdir().unwrap();
    let root = directory.path();
    let state = ready_to_start(root);
    let output = root.join("out");
    choose_output(&state, &output);
    crate::commands::start_jobs_checked(&state, start_into(&output)).unwrap();
    let job = lock(&state.database)
        .unwrap()
        .next_queued_job()
        .unwrap()
        .unwrap();
    let model = root.join("custom.safetensors");
    std::fs::write(&model, b"checkpoint fixture").unwrap();
    let grant = |path| {
        state
            .grants
            .reconcile_models(path, &[], &Default::default(), &[])
    };
    grant(model.to_str().unwrap());
    state
        .grants
        .hold_models_for_job(&job.id, std::slice::from_ref(&model));
    let mut request: Value = serde_json::from_str(&job.request_json).unwrap();
    request["data"]["model_path"] = json!(model);
    rewrite_queued_request(&state, &job.id, &request);
    lock(&state.database)
        .unwrap()
        .finish_job(&job.id, "failed", "", "out of memory")
        .unwrap();

    grant("");
    assert!(state
        .grants
        .check_queued_model_path(&model, &job.id)
        .is_ok());
    let error = crate::commands::retry_job_on_cpu_checked(&state, &job.id).unwrap_err();
    assert!(
        error.to_string().contains("checkpoint that you chose"),
        "{error}"
    );
    assert!(lock(&state.database)
        .unwrap()
        .next_queued_job()
        .unwrap()
        .is_none());

    grant(model.to_str().unwrap());
    crate::commands::retry_job_on_cpu_checked(&state, &job.id).unwrap();
    let retried = lock(&state.database)
        .unwrap()
        .next_queued_job()
        .unwrap()
        .unwrap();
    grant("");
    assert!(state
        .grants
        .check_queued_model_path(&model, &retried.id)
        .is_ok());
}

#[test]
fn a_job_queued_into_a_folder_the_settings_no_longer_name_still_runs_into_it() {
    let directory = tempfile::tempdir().unwrap();
    let root = directory.path();
    let state = queued_into_a_then_b_chosen(root);
    let (sender, receiver) = mpsc::channel();
    *lock(&state.worker.sender).unwrap() = Some(sender);

    assert!(begin_dispatch(&state, false).unwrap());
    let sent: Value = serde_json::from_str(&receiver.try_recv().unwrap()).unwrap();
    let output = PathBuf::from(sent["data"]["output_path"].as_str().unwrap());
    assert_eq!(
        output.parent().unwrap(),
        std::fs::canonicalize(root.join("A")).unwrap()
    );
    lock(&state.worker.cancellation).unwrap().finish().unwrap();
}

#[test]
fn a_job_queued_into_a_folder_the_settings_no_longer_name_runs_into_it_after_a_restart() {
    let directory = tempfile::tempdir().unwrap();
    let root = directory.path();
    drop(queued_into_a_then_b_chosen(root));
    // LocalSR starts again: the saved settings name B, the queue still holds the job into A.
    let state = Arc::new(AppState::from_paths(crate::paths::AppPaths::under(root)).unwrap());
    assert!(state.grants.check_output_folder(&root.join("A")).is_err());
    *lock(&state.engine).unwrap() = Some(
        serde_json::from_value(json!({"protocol_version": 1, "minimum_protocol_version": 1,
            "engine_id": "e", "engine_version": "1", "features": ["image"],
            "model_formats": [], "video_engines": []}))
        .unwrap(),
    );
    lock(&state.runtime).unwrap().worker = "ready".into();
    let id = lock(&state.database)
        .unwrap()
        .next_queued_job()
        .unwrap()
        .unwrap()
        .id;
    let (sender, receiver) = mpsc::channel();
    *lock(&state.worker.sender).unwrap() = Some(sender);

    assert!(begin_dispatch(&state, false).unwrap());
    let sent: Value = serde_json::from_str(
        &receiver
            .try_recv()
            .unwrap_or_else(|_| panic!("not sent: {}", failure(&state, &id))),
    )
    .unwrap();
    let output = PathBuf::from(sent["data"]["output_path"].as_str().unwrap());
    assert_eq!(
        output.parent().unwrap(),
        std::fs::canonicalize(root.join("A")).unwrap()
    );
    lock(&state.worker.cancellation).unwrap().finish().unwrap();
}

#[test]
fn engine_processes_never_take_the_pickle_permission_from_the_environment() {
    let mut command = Command::new("engine");
    set_helper_overrides(&mut command).unwrap();
    assert!(command
        .get_envs()
        .any(|(name, value)| name == "LOCALSR_ALLOW_UNVERIFIED_CHECKPOINTS" && value.is_none()));
}

#[test]
fn hosts_other_than_a_mac_send_one_job_at_a_time() {
    let directory = tempfile::tempdir().unwrap();
    let state = batch_state(directory.path());
    ready_for_batches(&state);
    let (sender, receiver) = mpsc::channel();
    *lock(&state.worker.sender).unwrap() = Some(sender);
    assert!(begin_dispatch(&state, false).unwrap());
    let sent: Value = serde_json::from_str(&receiver.try_recv().unwrap()).unwrap();
    assert_eq!(sent["type"], "job_request");
    assert!(lock(&state.runtime)
        .unwrap()
        .active_batch_job_ids
        .is_empty());
    lock(&state.worker.cancellation).unwrap().finish().unwrap();
}

#[test]
fn a_photo_whose_scratch_folder_cannot_be_made_ends_the_batch_before_it() {
    let directory = tempfile::tempdir().unwrap();
    let state = batch_state(directory.path());
    {
        // The third photo writes to a folder that no longer exists (an ejected drive).
        let db = lock(&state.database).unwrap();
        let mut job = photo_job("c");
        job["data"]["output_path"] = json!(directory.path().join("gone").join("c.png"));
        db.cancel_queued_jobs().unwrap();
        for id in ["a2", "b2", "c2"] {
            db.insert_media(id, &fixture(&format!("/in/{id}.png")), id, "image")
                .unwrap();
        }
        let mut a = photo_job("a2");
        a["data"]["output_path"] = json!(directory.path().join("out").join("a2.png"));
        let mut b = photo_job("b2");
        b["data"]["output_path"] = json!(directory.path().join("out").join("b2.png"));
        job["data"]["job_id"] = json!("c2");
        db.insert_job("a2", "a2", &a.to_string()).unwrap();
        db.insert_job("b2", "b2", &b.to_string()).unwrap();
        db.insert_job("c2", "c2", &job.to_string()).unwrap();
    }
    ready_for_batches(&state);
    let (sender, receiver) = mpsc::channel();
    *lock(&state.worker.sender).unwrap() = Some(sender);
    assert!(begin_dispatch(&state, true).unwrap());
    let sent: Value = serde_json::from_str(&receiver.try_recv().unwrap()).unwrap();
    assert_eq!(sent["type"], "image_batch_request");
    assert_eq!(sent["data"]["jobs"].as_array().unwrap().len(), 2);
    assert_eq!(
        lock(&state.runtime).unwrap().active_batch_job_ids,
        ["a2", "b2"]
    );
    // The healthy photos run; the other waits for its own turn.
    assert_eq!(status(&state, "c2"), "queued");
    lock(&state.worker.cancellation).unwrap().finish().unwrap();
}

#[test]
fn a_job_whose_scratch_folder_cannot_be_made_fails_and_the_queue_goes_on() {
    let directory = tempfile::tempdir().unwrap();
    let state = batch_state(directory.path());
    {
        // The first job writes to a folder that no longer exists (an ejected drive).
        let db = lock(&state.database).unwrap();
        db.cancel_queued_jobs().unwrap();
        for id in ["bad", "worse", "good"] {
            db.insert_media(id, &fixture(&format!("/in/{id}.png")), id, "image")
                .unwrap();
            let mut job = photo_job(id);
            let folder = if id == "good" { "out" } else { "gone" };
            job["data"]["output_path"] =
                json!(directory.path().join(folder).join(format!("{id}.png")));
            db.insert_job(id, id, &job.to_string()).unwrap();
        }
    }
    ready_for_batches(&state);
    let (sender, receiver) = mpsc::channel();
    *lock(&state.worker.sender).unwrap() = Some(sender);
    assert!(begin_dispatch(&state, false).unwrap());
    let sent: Value = serde_json::from_str(&receiver.try_recv().unwrap()).unwrap();
    assert_eq!(sent["data"]["job_id"], "good");
    for id in ["bad", "worse"] {
        assert_eq!(status(&state, id), "failed");
    }
    let jobs = lock(&state.database).unwrap().list_jobs().unwrap();
    assert!(!jobs
        .iter()
        .find(|job| job.id == "bad")
        .unwrap()
        .error
        .is_empty());
    assert_eq!(lock(&state.runtime).unwrap().active_job_id, "good");
    lock(&state.worker.cancellation).unwrap().finish().unwrap();
}

#[test]
fn a_last_job_whose_output_folder_cannot_be_used_says_could_not_finish_with_why() {
    // A2-04: the only job fails before the engine gets it; the status line kept the earlier
    // job's "Complete" and the reason was only in the row's tooltip.
    let directory = tempfile::tempdir().unwrap();
    let state = batch_state(directory.path());
    {
        let db = lock(&state.database).unwrap();
        db.cancel_queued_jobs().unwrap();
        db.insert_media("bad", &fixture("/in/bad.png"), "bad", "image")
            .unwrap();
        let mut job = photo_job("bad");
        job["data"]["output_path"] = json!(directory.path().join("gone").join("bad.png"));
        db.insert_job("bad", "bad", &job.to_string()).unwrap();
    }
    ready_for_batches(&state);
    lock(&state.runtime).unwrap().status_title = "Complete".into();
    let (sender, _receiver) = mpsc::channel();
    *lock(&state.worker.sender).unwrap() = Some(sender);
    assert!(begin_dispatch(&state, false).unwrap());
    assert_eq!(status(&state, "bad"), "failed");
    let runtime = lock(&state.runtime).unwrap();
    assert_eq!(runtime.status_title, "Could not finish");
    assert_eq!(runtime.status_detail, failure(&state, "bad"));
    assert!(!runtime.status_detail.is_empty());
}

#[test]
fn a_benchmark_result_that_cannot_be_read_fails_the_benchmark_and_not_the_engine() {
    let directory = tempfile::tempdir().unwrap();
    let state =
        Arc::new(AppState::from_paths(crate::paths::AppPaths::under(directory.path())).unwrap());
    lock(&state.runtime)
        .unwrap()
        .begin_active_job("benchmark-1".into());
    for result in [json!({"invalid": true}), json!(null)] {
        let message = envelope(
            "benchmark_completed",
            json!({"job_id": "benchmark-1", "result": result}),
        );
        apply_worker_envelope(&state, &message).unwrap();
        let runtime = lock(&state.runtime).unwrap();
        assert!(runtime.active_job_id.is_empty());
        assert_eq!(runtime.status_title, "Benchmark failed");
        assert_ne!(runtime.worker, "failed");
        assert!(lock(&state.latest_benchmark).unwrap().is_none());
        drop(runtime);
        lock(&state.runtime)
            .unwrap()
            .begin_active_job("benchmark-1".into());
    }
}

#[test]
fn frame_messages_of_a_video_share_one_status_title() {
    let directory = tempfile::tempdir().unwrap();
    let state = batch_state(directory.path());
    lock(&state.runtime).unwrap().active_job_id = "a".into();
    let mut titles = Vec::new();
    for (kind, data) in [
        (
            "video_frame_started",
            json!({"frame_index": 0, "total_frames": 10}),
        ),
        (
            "video_tile_progress",
            json!({"frame_index": 0, "total_frames": 10, "completed_tiles": 1, "total_tiles": 4}),
        ),
        (
            "video_frame_completed",
            json!({"job_id": "a", "frames_processed": 1, "total_frames": 10}),
        ),
    ] {
        apply_worker_envelope(&state, &envelope(kind, data)).unwrap();
        titles.push(lock(&state.runtime).unwrap().status_title.clone());
    }
    assert!(
        titles.windows(2).all(|pair| pair[0] == pair[1]),
        "{titles:?}"
    );
}

#[test]
fn video_frame_started_advances_progress_with_frames() {
    let directory = tempfile::tempdir().unwrap();
    let state = batch_state(directory.path());
    lock(&state.runtime).unwrap().active_job_id = "a".into();
    apply_worker_envelope(
        &state,
        &envelope(
            "video_frame_started",
            json!({"job_id": "a", "frame_index": 57, "total_frames": 90}),
        ),
    )
    .unwrap();
    let runtime = lock(&state.runtime).unwrap();
    assert_eq!(runtime.frames_processed, 57);
    assert!(
        (runtime.progress - (57.0 / 90.0 * 100.0)).abs() < 0.01,
        "expected progress to follow frame_index, got {}",
        runtime.progress
    );
}

#[test]
fn finished_notice_names_the_completed_file_and_respects_the_notification_setting() {
    let directory = tempfile::tempdir().unwrap();
    let state = batch_state(directory.path());
    let done = json!({"job_id": "a", "output_path": "/out/a_upscaled.png"});
    assert_eq!(
        finished_notice(&state, &done).as_deref(),
        Some("a is ready.")
    );
    // Notes alone are information (a target size's resize, the route taken); a skipped fix
    // comes in the job's skipped list.
    assert_eq!(
        finished_notice(
            &state,
            &json!({"job_id": "a", "notes": "Upscaled 4×, then resized to 3000 × 2000."})
        )
        .as_deref(),
        Some("a is ready.")
    );
    // An edit's notes only say where it ran; that is not a skipped fix.
    assert_eq!(
        finished_notice(
            &state,
            &json!({"job_id": "a", "notes": "Text encoder and VAE ran on the GPU.", "notes_are_info": true})
        )
        .as_deref(),
        Some("a is ready.")
    );
    assert_eq!(
        finished_notice(
            &state,
            &json!({"job_id": "missing", "output_path": "/out/photo_4x.png"})
        )
        .as_deref(),
        Some("photo_4x.png is ready.")
    );

    lock(&state.settings).unwrap().notify_on_finish = false;
    assert_eq!(finished_notice(&state, &done), None);
}

#[test]
fn finished_notice_uses_localized_native_strings_when_set() {
    let directory = tempfile::tempdir().unwrap();
    let state = batch_state(directory.path());
    lock(&state.native_strings)
        .unwrap()
        .update(std::collections::HashMap::from([
            (
                "native.notification.fileReady".into(),
                "{{name}} ist fertig.".into(),
            ),
            (
                "native.notification.doneSkippedOne".into(),
                "{{subject}}: fertig. {{step}} übersprungen: {{reason}}".into(),
            ),
        ]));
    assert_eq!(
        finished_notice(&state, &json!({"job_id": "a"})).as_deref(),
        Some("a ist fertig.")
    );
    assert_eq!(
        finished_notice(&state, &json!({"job_id": "a", "notes": "Blur skipped"})).as_deref(),
        Some("a ist fertig.")
    );
    assert_eq!(
        finished_notice(
            &state,
            &json!({"job_id": "a", "skipped": [{"step": "Blur", "reason": "no faces"}]})
        )
        .as_deref(),
        Some("a: fertig. Blur übersprungen: no faces")
    );
    lock(&state.native_strings)
        .unwrap()
        .update(std::collections::HashMap::from([
            (
                "native.notification.doneSkippedOne".into(),
                "{{subject}}: fertig. {{step}} übersprungen: {{reason}}".into(),
            ),
            ("benchmark.role.blur".into(), "Unschärfe".into()),
            (
                "backend.detail.noFaces".into(),
                "Es wurden keine Gesichter gefunden.".into(),
            ),
        ]));
    assert_eq!(
        finished_notice(
            &state,
            &json!({"job_id": "a", "skipped": [{"step": "Blur", "reason": "No faces were found."}]})
        )
        .as_deref(),
        Some("a: fertig. Unschärfe übersprungen: Es wurden keine Gesichter gefunden.")
    );
}

fn ready_for_batches(state: &AppState) {
    *lock(&state.engine).unwrap() = Some(
        serde_json::from_value(json!({"protocol_version": 1, "minimum_protocol_version": 1,
                "engine_id": "e", "engine_version": "1", "features": ["image", "image_batch_v1"],
                "model_formats": [], "video_engines": []}))
        .unwrap(),
    );
    for model in &mut lock(&state.catalog).unwrap().models {
        if model.architecture == "SPAN" {
            model.installed = true;
            model.installed_path = Some(fixture("/models/span.pth"));
        }
    }
    lock(&state.runtime).unwrap().worker = "ready".into();
    grant_fixtures(state);
}

fn running_batch(directory: &std::path::Path) -> Arc<AppState> {
    let state = batch_state(directory);
    let mut runtime = lock(&state.runtime).unwrap();
    runtime.worker = "ready".into();
    runtime.active_job_id = "a".into();
    runtime.active_batch_job_ids = vec!["a".into(), "b".into(), "c".into()];
    drop(runtime);
    state
}

#[test]
fn the_next_photo_of_a_batch_does_not_inherit_the_last_one_s_timing() {
    let directory = tempfile::tempdir().unwrap();
    let state = running_batch(directory.path());
    let apply = |kind: &str, data: Value| apply_worker_envelope(&state, &envelope(kind, data));
    apply("job_started", json!({"job_id": "a"})).unwrap();
    apply(
        "progress",
        json!({"job_id": "a", "percentage": 90.0, "elapsed_seconds": 40.0,
               "estimated_remaining_seconds": 5.0, "completed_tiles": 9, "total_tiles": 10}),
    )
    .unwrap();
    apply(
        "job_completed",
        json!({"job_id": "a", "output_path": "/out/a.png", "elapsed_seconds": 41.0}),
    )
    .unwrap();
    let runtime = lock(&state.runtime).unwrap();
    assert_eq!(runtime.active_job_id, "b");
    assert_eq!(runtime.elapsed_seconds, 0.0);
    assert_eq!(runtime.estimated_remaining_seconds, 0.0);
}

#[test]
fn a_batch_shows_one_photo_while_the_others_finish_in_the_background() {
    let directory = tempfile::tempdir().unwrap();
    let state = running_batch(directory.path());
    let apply = |kind: &str, data: Value| apply_worker_envelope(&state, &envelope(kind, data));
    apply("job_started", json!({"job_id": "a"})).unwrap();
    apply("progress", json!({"job_id": "a", "percentage": 90.0})).unwrap();
    // The next photo starts as the first one's last tiles finish: it is shown now.
    apply("job_started", json!({"job_id": "b"})).unwrap();
    apply("progress", json!({"job_id": "b", "percentage": 20.0})).unwrap();
    apply("progress", json!({"job_id": "a", "percentage": 100.0})).unwrap();
    apply(
        "job_completed",
        json!({"job_id": "a", "output_path": "/out/a.png", "elapsed_seconds": 1.5}),
    )
    .unwrap();
    {
        let runtime = lock(&state.runtime).unwrap();
        assert_eq!(runtime.active_job_id, "b");
        assert_eq!(runtime.progress, 20.0);
        assert_eq!(runtime.status_title, "Enhancing");
        assert_eq!(runtime.active_batch_job_ids, ["b", "c"]);
        assert_eq!(runtime.last_output_path, "/out/a.png");
    }
    assert_eq!(status(&state, "a"), "completed");
    assert_eq!(status(&state, "b"), "running");
    assert_eq!(status(&state, "c"), "queued");
    // A photo that fails to open before it starts fails alone.
    apply(
        "job_failed",
        json!({"job_id": "c", "error_message": "cannot identify image file"}),
    )
    .unwrap();
    assert_eq!(status(&state, "c"), "failed");
    assert_eq!(lock(&state.runtime).unwrap().active_job_id, "b");
    apply(
        "job_completed",
        json!({"job_id": "b", "output_path": "/out/b.png"}),
    )
    .unwrap();
    let runtime = lock(&state.runtime).unwrap();
    assert!(runtime.active_job_id.is_empty() && runtime.active_batch_job_ids.is_empty());
    // The run does not end on "Complete" when one of its photos failed.
    assert_eq!(runtime.status_title, "1 of 3 could not be saved");
    assert_eq!(runtime.status_detail, "cannot identify image file");
    assert_eq!(runtime.last_output_path, "/out/b.png");
}

#[test]
fn messages_about_work_the_host_never_sent_change_nothing() {
    let directory = tempfile::tempdir().unwrap();
    let state =
        Arc::new(AppState::from_paths(crate::paths::AppPaths::under(directory.path())).unwrap());
    for (kind, data) in [
        (
            "job_completed",
            json!({"job_id": "ghost", "output_path": "/etc/hosts"}),
        ),
        (
            "video_job_completed",
            json!({"job_id": "ghost", "output_path": "/etc/hosts"}),
        ),
        ("job_completed", json!({"output_path": "/etc/hosts"})),
        ("job_started", json!({"job_id": "ghost"})),
        ("progress", json!({"job_id": "ghost", "percentage": 5.0})),
        (
            "benchmark_started",
            json!({"job_id": "ghost", "workload_version": "v2"}),
        ),
    ] {
        assert!(
            !accept_envelope(&state, &envelope(kind, data)).unwrap(),
            "{kind}"
        );
    }
    let runtime = lock(&state.runtime).unwrap();
    assert!(runtime.last_output_path.is_empty());
    assert!(runtime.active_job_id.is_empty());
}

#[test]
fn a_finished_job_ignores_every_later_message() {
    let directory = tempfile::tempdir().unwrap();
    let state = running_batch(directory.path());
    let own = directory.path().join("out").join("a.png");
    let done = envelope(
        "job_completed",
        json!({"job_id": "a", "output_path": own.to_string_lossy()}),
    );
    assert!(accept_envelope(&state, &envelope("job_started", json!({"job_id": "a"}))).unwrap());
    assert!(accept_envelope(&state, &done).unwrap());
    for (kind, data) in [
        ("progress", json!({"job_id": "a", "percentage": 10.0})),
        ("job_started", json!({"job_id": "a"})),
        (
            "job_failed",
            json!({"job_id": "a", "error_message": "late"}),
        ),
        ("job_cancelled", json!({"job_id": "a"})),
    ] {
        assert!(
            !accept_envelope(&state, &envelope(kind, data)).unwrap(),
            "{kind}"
        );
    }
    assert!(!accept_envelope(&state, &done).unwrap());
    assert_eq!(status(&state, "a"), "completed");
    let jobs = lock(&state.database).unwrap().list_jobs().unwrap();
    let job = jobs.iter().find(|job| job.id == "a").unwrap();
    assert_eq!(job.output_path, own.to_string_lossy());
}

#[test]
fn a_job_that_ended_in_the_queue_keeps_that_state_when_the_engine_reports_later() {
    let directory = tempfile::tempdir().unwrap();
    let state = running_batch(directory.path());
    // The user cancelled the third photo before the engine reached it.
    lock(&state.database)
        .unwrap()
        .finish_job("c", "cancelled", "", "Cancelled by the user.")
        .unwrap();
    let own = directory.path().join("out").join("c.png");
    for (kind, data) in [
        ("job_started", json!({"job_id": "c"})),
        ("progress", json!({"job_id": "c", "percentage": 50.0})),
        (
            "job_completed",
            json!({"job_id": "c", "output_path": own.to_string_lossy()}),
        ),
        (
            "job_failed",
            json!({"job_id": "c", "error_message": "late"}),
        ),
    ] {
        assert!(
            !accept_envelope(&state, &envelope(kind, data)).unwrap(),
            "{kind}"
        );
    }
    assert_eq!(status(&state, "c"), "cancelled");
    assert!(lock(&state.runtime).unwrap().last_output_path.is_empty());
}

#[test]
fn a_completion_must_name_the_output_the_host_requested() {
    let directory = tempfile::tempdir().unwrap();
    let state = running_batch(directory.path());
    let requested = directory.path().join("out").join("a.png");
    let done = |path: &std::path::Path| {
        envelope(
            "job_completed",
            json!({"job_id": "a", "output_path": path.to_string_lossy()}),
        )
    };
    assert!(accept_envelope(&state, &envelope("job_started", json!({"job_id": "a"}))).unwrap());
    // Another file the engine can read, and a sibling that was never requested.
    for forged in [
        std::path::Path::new("/etc/hosts"),
        &directory.path().join("out").join("b.png"),
        &directory.path().join("out").join("A.png"),
        &directory.path().join("a.png"),
    ] {
        assert!(!accept_envelope(&state, &done(forged)).unwrap());
    }
    {
        let runtime = lock(&state.runtime).unwrap();
        assert!(runtime.last_output_path.is_empty());
        assert_eq!(runtime.active_job_id, "a");
    }
    assert_eq!(status(&state, "a"), "running");
    assert!(accept_envelope(&state, &done(&requested)).unwrap());
    assert_eq!(status(&state, "a"), "completed");
    assert_eq!(
        lock(&state.runtime).unwrap().last_output_path,
        requested.to_string_lossy()
    );
    // The same completion again is a message about a job that has ended.
    assert!(!accept_envelope(&state, &done(&requested)).unwrap());
}

#[test]
fn a_kept_photo_part_beside_the_requested_output_is_accepted() {
    let directory = tempfile::tempdir().unwrap();
    let state = running_batch(directory.path());
    assert!(accept_envelope(&state, &envelope("job_started", json!({"job_id": "a"}))).unwrap());
    let kept = |name: &str, partial: bool| {
        envelope(
            "job_completed",
            json!({
                "job_id": "a",
                "output_path": directory.path().join("out").join(name).to_string_lossy(),
                "partial": partial,
            }),
        )
    };
    for name in ["a_partial.png", "a_partial-2.png"] {
        assert!(
            refuse_wrong_result(&state, &kept(name, true))
                .unwrap()
                .is_none(),
            "{name} is where a stopped photo keeps its finished tiles"
        );
    }
    // Only when the engine says the result is partial, and only beside the request.
    assert!(refuse_wrong_result(&state, &kept("a_partial.png", false))
        .unwrap()
        .is_some());
    assert!(refuse_wrong_result(&state, &kept("b_partial.png", true))
        .unwrap()
        .is_some());
}

#[test]
fn a_completion_with_the_wrong_output_fails_its_job_and_the_engine_restarts() {
    let directory = tempfile::tempdir().unwrap();
    let state = running_batch(directory.path());
    let wrong = directory.path().join("a.png");
    let done = |id: &str, path: &std::path::Path| {
        envelope(
            "job_completed",
            json!({"job_id": id, "output_path": path.to_string_lossy()}),
        )
    };
    // Messages about jobs that were never dispatched stay ignored.
    assert!(refuse_wrong_result(&state, &done("ghost", &wrong))
        .unwrap()
        .is_none());
    // A correct completion is not touched.
    let own = directory.path().join("out").join("a.png");
    assert!(refuse_wrong_result(&state, &done("a", &own))
        .unwrap()
        .is_none());
    assert!(accept_envelope(&state, &envelope("job_started", json!({"job_id": "a"}))).unwrap());
    let failure = refuse_wrong_result(&state, &done("a", &wrong))
        .unwrap()
        .expect("the active job must fail");
    assert_eq!(failure.message_type, "job_failed");
    assert_eq!(failure.data["job_id"], "a");
    assert_eq!(failure.data["restart_required"], true);
    assert!(accept_envelope(&state, &failure).unwrap());
    let jobs = lock(&state.database).unwrap().list_jobs().unwrap();
    let job = jobs.iter().find(|job| job.id == "a").unwrap();
    assert_eq!(job.status, "failed");
    assert_eq!(
        job.error,
        "The engine reported a result the app did not ask for."
    );
    assert!(job.output_path.is_empty());
    {
        let runtime = lock(&state.runtime).unwrap();
        assert_ne!(runtime.active_job_id, "a");
        assert!(runtime.last_output_path.is_empty());
        assert_eq!(runtime.worker, "restarting");
    }
    // The failed job has ended: a second report about it is ignored.
    assert!(refuse_wrong_result(&state, &done("a", &wrong))
        .unwrap()
        .is_none());
    // An off-screen batch photo fails the same way and the batch goes on.
    let failure = refuse_wrong_result(&state, &done("c", &own))
        .unwrap()
        .expect("a batch member must fail");
    assert!(accept_envelope(&state, &failure).unwrap());
    assert_eq!(status(&state, "c"), "failed");
    assert_eq!(status(&state, "b"), "queued");
}

#[test]
fn a_batch_photo_completes_only_with_its_own_output() {
    let directory = tempfile::tempdir().unwrap();
    let state = running_batch(directory.path());
    let own = |id: &str| directory.path().join("out").join(format!("{id}.png"));
    let done = |id: &str, path: &std::path::Path| {
        envelope(
            "job_completed",
            json!({"job_id": id, "output_path": path.to_string_lossy()}),
        )
    };
    // c off screen reports the file of a.
    assert!(!accept_envelope(&state, &done("c", &own("a"))).unwrap());
    assert_eq!(status(&state, "c"), "queued");
    assert!(lock(&state.runtime).unwrap().last_output_path.is_empty());
    assert!(accept_envelope(&state, &done("c", &own("c"))).unwrap());
    assert_eq!(status(&state, "c"), "completed");
    assert_eq!(
        lock(&state.runtime).unwrap().last_output_path,
        own("c").to_string_lossy()
    );
}

#[test]
fn a_video_completion_must_name_the_requested_video() {
    let directory = tempfile::tempdir().unwrap();
    let state =
        Arc::new(AppState::from_paths(crate::paths::AppPaths::under(directory.path())).unwrap());
    let output = directory.path().join("clip_video_4x.mp4");
    {
        let database = lock(&state.database).unwrap();
        database
            .insert_media("m", "/in/clip.mp4", "clip.mp4", "video")
            .unwrap();
        let request = json!({"type": "video_job_request", "data": {
                "job_id": "v", "output_video_path": output.to_string_lossy()}});
        database.insert_job("v", "m", &request.to_string()).unwrap();
    }
    lock(&state.runtime).unwrap().begin_active_job("v".into());
    let done = |path: &str| {
        envelope(
            "video_job_completed",
            json!({"job_id": "v", "output_path": path, "frames_processed": 3}),
        )
    };
    assert!(!accept_envelope(&state, &done("/etc/hosts")).unwrap());
    assert!(accept_envelope(&state, &done(&output.to_string_lossy())).unwrap());
    assert_eq!(status(&state, "v"), "completed");
}

#[test]
fn a_failed_item_keeps_the_engines_reason_in_the_history() {
    let directory = tempfile::tempdir().unwrap();
    let state = running_batch(directory.path());
    let reason = "The output file appeared while the photo was processed; it was not replaced.";
    assert!(accept_envelope(
        &state,
        &envelope(
            "job_failed",
            json!({"job_id": "b", "error_message": reason})
        )
    )
    .unwrap());
    let jobs = lock(&state.database).unwrap().list_jobs().unwrap();
    let job = jobs.iter().find(|job| job.id == "b").unwrap();
    assert_eq!(
        (job.status.as_str(), job.error.as_str()),
        ("failed", reason)
    );
    assert!(job.output_path.is_empty());
    assert_eq!(lock(&state.runtime).unwrap().active_job_id, "a");
}

#[test]
fn when_the_shown_photo_ends_first_the_batch_stays_on_screen() {
    let directory = tempfile::tempdir().unwrap();
    let state = running_batch(directory.path());
    apply_worker_envelope(&state, &envelope("job_started", json!({"job_id": "a"}))).unwrap();
    apply_worker_envelope(
        &state,
        &envelope(
            "job_failed",
            json!({"job_id": "a", "error_message": "disk full"}),
        ),
    )
    .unwrap();
    let runtime = lock(&state.runtime).unwrap();
    // Still busy: settings stay locked and nothing else is dispatched.
    assert_eq!(runtime.active_job_id, "b");
    assert_eq!(runtime.active_batch_job_ids, ["b", "c"]);
    // The failure stays on the status line until the next photo starts.
    assert_eq!(runtime.status_title, "Could not finish");
    assert_eq!(runtime.status_detail, "disk full");
    drop(runtime);
    assert_eq!(status(&state, "a"), "failed");
    apply_worker_envelope(&state, &envelope("job_started", json!({"job_id": "b"}))).unwrap();
    apply_worker_envelope(
        &state,
        &envelope(
            "job_completed",
            json!({"job_id": "b", "output_path": "/out/b.png"}),
        ),
    )
    .unwrap();
    assert_eq!(lock(&state.runtime).unwrap().status_title, "Processing");
}

#[test]
fn batch_end_status_counts_failures_when_a_later_photo_completes() {
    let directory = tempfile::tempdir().unwrap();
    let state = running_batch(directory.path());
    let reason = "A WebP image holds at most 16383 pixels on a side.";
    apply_worker_envelope(&state, &envelope("job_started", json!({"job_id": "a"}))).unwrap();
    apply_worker_envelope(
        &state,
        &envelope(
            "job_failed",
            json!({"job_id": "a", "error_message": reason}),
        ),
    )
    .unwrap();
    apply_worker_envelope(&state, &envelope("job_started", json!({"job_id": "b"}))).unwrap();
    apply_worker_envelope(
        &state,
        &envelope(
            "job_completed",
            json!({"job_id": "b", "output_path": "/out/b.webp"}),
        ),
    )
    .unwrap();
    apply_worker_envelope(&state, &envelope("job_started", json!({"job_id": "c"}))).unwrap();
    apply_worker_envelope(
        &state,
        &envelope(
            "job_completed",
            json!({"job_id": "c", "output_path": "/out/c.webp"}),
        ),
    )
    .unwrap();
    let runtime = lock(&state.runtime).unwrap();
    assert_eq!(runtime.status_title, "1 of 3 could not be saved");
    assert_eq!(runtime.status_detail, reason);
}

#[test]
fn the_last_photo_of_a_batch_gets_its_full_preview() {
    let directory = tempfile::tempdir().unwrap();
    let state = running_batch(directory.path());
    let apply = |kind: &str, data: Value| apply_worker_envelope(&state, &envelope(kind, data));
    apply("job_started", json!({"job_id": "a"})).unwrap();
    apply("job_started", json!({"job_id": "b"})).unwrap();
    // a saved off screen: no full preview is requested for it.
    assert!(is_background_photo(&lock(&state.runtime).unwrap(), "a"));
    apply(
        "job_completed",
        json!({"job_id": "a", "output_path": "/out/a.png"}),
    )
    .unwrap();
    apply("job_cancelled", json!({"job_id": "c"})).unwrap();
    // b is on screen when it completes, so its preview is requested and shown.
    assert!(!is_background_photo(&lock(&state.runtime).unwrap(), "b"));
    let done = envelope(
        "job_completed",
        json!({"job_id": "b", "output_path": "/out/b.png"}),
    );
    assert!(completion_preview_request(&state, &done).is_some());
    apply_worker_envelope(&state, &done).unwrap();
    use base64::Engine;
    apply(
        "preview_ready",
        json!({"image_path": "/out/b.png", "jpeg_base64": base64::engine::general_purpose::STANDARD.encode(b"full-b")}),
    )
    .unwrap();
    let url = lock(&state.runtime)
        .unwrap()
        .result_preview_data_url
        .clone();
    let saved = crate::preview_cache::confined_preview_path(&state.paths.preview_root, &url)
        .expect("result preview must be a confined preview file URL");
    assert_eq!(std::fs::read(saved).unwrap(), b"full-b");
}

#[test]
fn a_photo_saved_off_screen_drops_a_preview_that_is_not_its_own() {
    let directory = tempfile::tempdir().unwrap();
    let state = running_batch(directory.path());
    apply_worker_envelope(&state, &envelope("job_started", json!({"job_id": "b"}))).unwrap();
    apply_worker_envelope(&state, &envelope("job_started", json!({"job_id": "a"}))).unwrap();
    lock(&state.runtime).unwrap().result_preview_data_url = "a-pixels".into();
    apply_worker_envelope(
        &state,
        &envelope(
            "job_completed",
            json!({"job_id": "b", "output_path": "/out/b.png"}),
        ),
    )
    .unwrap();
    // last_output_path now names b, so no picture of a may stay beside it.
    let runtime = lock(&state.runtime).unwrap();
    assert_eq!(runtime.last_output_path, "/out/b.png");
    assert!(runtime.result_preview_data_url.is_empty());
}

#[test]
fn a_background_photo_that_lost_the_gpu_holds_the_queue_for_the_restart() {
    let directory = tempfile::tempdir().unwrap();
    let state = running_batch(directory.path());
    apply_worker_envelope(
        &state,
        &envelope(
            "job_failed",
            json!({"job_id": "b", "error_message": "device lost", "restart_required": true}),
        ),
    )
    .unwrap();
    let runtime = lock(&state.runtime).unwrap();
    assert_eq!(runtime.worker, "restarting");
    assert_eq!(runtime.active_job_id, "a");
}

#[test]
fn after_a_crash_the_started_batch_photos_run_again_alone_once() {
    let directory = tempfile::tempdir().unwrap();
    let state = batch_state(directory.path());
    let ids: Vec<String> = ["a", "b", "c"].map(String::from).to_vec();
    {
        let db = lock(&state.database).unwrap();
        db.set_job_status("a", "running").unwrap();
        db.set_job_status("b", "running").unwrap();
        settle_stopped_jobs(&db, &ids, &[], "The engine stopped.");
    }
    // Any of the started photos may have crashed the engine: each runs alone next.
    for id in ["a", "b", "c"] {
        assert_eq!(status(&state, id), "queued");
    }
    let window = lock(&state.database)
        .unwrap()
        .queued_job_window(MAX_BATCH_PHOTOS)
        .unwrap();
    let (sent, message) = next_dispatch(&window, |_| true).unwrap().unwrap();
    assert_eq!(sent, ["a"]);
    assert_eq!(message["type"], "job_request");
    // The hint stays with the desktop; the engine gets the photo's own request.
    assert!(message["data"].get("run_alone").is_none());
    // Run alone, a photo that crashes the engine again is interrupted.
    {
        let db = lock(&state.database).unwrap();
        db.set_job_status("a", "running").unwrap();
        settle_stopped_jobs(&db, &["a".to_string()], &[], "The engine stopped.");
    }
    assert_eq!(status(&state, "a"), "interrupted");
}

#[test]
fn after_an_engine_stop_unstarted_batch_photos_are_queued_again() {
    let directory = tempfile::tempdir().unwrap();
    let state = batch_state(directory.path());
    let ids: Vec<String> = ["a", "b", "c"].map(String::from).to_vec();
    {
        let db = lock(&state.database).unwrap();
        db.set_job_status("a", "running").unwrap();
        settle_stopped_jobs(&db, &ids, &[], "The engine stopped.");
    }
    // Even one started photo may not be the cause: the photo decoded ahead of it
    // had not started yet. It runs again alone; the others stay queued.
    assert_eq!(status(&state, "a"), "queued");
    assert_eq!(status(&state, "b"), "queued");
    let window = lock(&state.database)
        .unwrap()
        .queued_job_window(MAX_BATCH_PHOTOS)
        .unwrap();
    let (sent, _) = next_dispatch(&window, |_| true).unwrap().unwrap();
    assert_eq!(sent, ["a"]);
    let rest: Vec<_> = window.into_iter().skip(1).collect();
    let (sent, _) = next_dispatch(&rest, |_| true).unwrap().unwrap();
    assert_eq!(sent, ["b", "c"]);
    {
        let db = lock(&state.database).unwrap();
        db.set_job_status("b", "running").unwrap();
        settle_stopped_jobs(&db, &ids, &ids, "The engine stopped.");
    }
    // A cancellation that had to stop the engine cancels every photo it covered.
    assert_eq!(status(&state, "b"), "cancelled");
    assert_eq!(status(&state, "c"), "cancelled");
}

#[test]
fn a_crash_while_cancelling_a_batch_never_leaves_a_photo_cancelling() {
    let directory = tempfile::tempdir().unwrap();
    let state = batch_state(directory.path());
    let ids: Vec<String> = ["a", "b", "c"].map(String::from).to_vec();
    {
        let db = lock(&state.database).unwrap();
        db.set_job_status("a", "cancelling").unwrap();
        db.set_job_status("b", "running").unwrap();
        settle_stopped_jobs(&db, &ids, &[], "The engine stopped.");
    }
    assert_eq!(status(&state, "a"), "interrupted");
    assert_eq!(status(&state, "b"), "queued");
}

#[test]
fn the_scratch_folders_made_for_a_dispatch_are_recorded_with_their_jobs() {
    let directory = tempfile::tempdir().unwrap();
    let state = batch_state(directory.path());
    let mut message = json!({"type": "image_batch_request", "data": {"jobs": [
        photo_job("a")["data"].clone(), photo_job("b")["data"].clone()]}});
    for (index, id) in ["a", "b"].iter().enumerate() {
        message["data"]["jobs"][index]["job_id"] = json!(id);
        message["data"]["jobs"][index]["output_path"] =
            json!(directory.path().join("out").join(format!("{id}.png")));
    }
    lock(&state.worker.cancellation)
        .unwrap()
        .prepare("a", &mut message)
        .unwrap();
    record_scratch_folders(&state).unwrap();
    // A later start reads them back for the jobs the stopped host left.
    let mut database = crate::database::Database::open(&state.paths.database).unwrap();
    let mut found: Vec<(String, std::path::PathBuf)> = database
        .take_interrupted_scratch()
        .into_iter()
        .map(|record| (record.id, record.scratch))
        .collect();
    found.sort();
    let made: Vec<std::path::PathBuf> = message["data"]["jobs"]
        .as_array()
        .unwrap()
        .iter()
        .map(|job| std::path::PathBuf::from(job["scratch_directory"].as_str().unwrap()))
        .collect();
    assert_eq!(
        found,
        [
            ("a".to_owned(), made[0].clone()),
            ("b".to_owned(), made[1].clone())
        ]
    );
    lock(&state.worker.cancellation).unwrap().finish().unwrap();
}

#[cfg(unix)]
#[test]
fn a_result_that_is_a_link_gets_no_automatic_preview() {
    let directory = tempfile::tempdir().unwrap();
    let directory_root = std::fs::canonicalize(directory.path()).unwrap();
    let private = directory_root.as_path().join("private.png");
    std::fs::write(&private, b"private").unwrap();
    let link = directory_root.as_path().join("result.png");
    std::os::unix::fs::symlink(&private, &link).unwrap();
    for kind in ["job_completed", "video_job_completed"] {
        let done = envelope(
            kind,
            json!({"job_id": "a", "output_path": link.to_string_lossy()}),
        );
        assert_eq!(
            completion_preview_request(&idle_state(), &done),
            None,
            "{kind}"
        );
    }
    let plain = directory_root.as_path().join("plain.png");
    std::fs::write(&plain, b"result").unwrap();
    let done = envelope(
        "job_completed",
        json!({"job_id": "a", "output_path": plain.to_string_lossy()}),
    );
    assert!(completion_preview_request(&idle_state(), &done).is_some());
}

fn given_up_state() -> (tempfile::TempDir, Arc<AppState>) {
    let directory = tempfile::tempdir().unwrap();
    let state =
        Arc::new(AppState::from_paths(crate::paths::AppPaths::under(directory.path())).unwrap());
    {
        let mut runtime = lock(&state.runtime).unwrap();
        runtime.worker = "failed".into();
        runtime.status_title = "Engine unavailable".into();
        runtime.engine_retry = true;
    }
    state.worker.restart_count.store(4, Ordering::SeqCst);
    (directory, state)
}

#[test]
fn a_retry_is_accepted_once_after_the_host_gave_up_and_resets_the_count() {
    let (_directory, state) = given_up_state();
    begin_engine_retry(&state).unwrap();
    assert_eq!(state.worker.restart_count.load(Ordering::SeqCst), 0);
    assert!(!lock(&state.runtime).unwrap().engine_retry);
    // A second call while the engine starts changes nothing.
    state.worker.restart_count.store(2, Ordering::SeqCst);
    assert!(begin_engine_retry(&state).is_err());
    assert_eq!(state.worker.restart_count.load(Ordering::SeqCst), 2);
}

#[test]
fn a_retry_is_refused_in_every_other_state_and_changes_nothing() {
    let (_directory, state) = given_up_state();
    for worker in [
        "starting",
        "negotiating",
        "ready",
        "unavailable",
        "restarting",
    ] {
        lock(&state.runtime).unwrap().worker = worker.into();
        assert!(begin_engine_retry(&state).is_err(), "{worker}");
    }
    // A failed engine that was not given up on: the protocol mismatch.
    lock(&state.runtime).unwrap().engine_retry = false;
    apply_worker_envelope(
        &state,
        &envelope("protocol_error", json!({"message": "too old"})),
    )
    .unwrap();
    {
        let runtime = lock(&state.runtime).unwrap();
        assert_eq!(runtime.status_title, "Engine incompatible");
        assert_eq!(runtime.worker, "failed");
    }
    assert!(begin_engine_retry(&state).is_err());
    assert_eq!(state.worker.restart_count.load(Ordering::SeqCst), 4);
    assert_eq!(
        lock(&state.runtime).unwrap().status_title,
        "Engine incompatible"
    );
}

fn short_volume() -> crate::disk_room::Volume {
    // Less free space than the platform's system reserve.
    crate::disk_room::Volume {
        free: if cfg!(windows) {
            2_700_000_000
        } else {
            4_700_000_000
        },
        total: 500_000_000_000,
        system: true,
    }
}

#[test]
fn jobs_on_a_full_volume_each_fail_before_they_are_sent() {
    let directory = tempfile::tempdir().unwrap();
    let state = batch_state(directory.path());
    ready_for_batches(&state);
    let (sender, receiver) = mpsc::channel();
    *lock(&state.worker.sender).unwrap() = Some(sender);
    crate::disk_room::set_test_volume(Some(short_volume()));
    assert!(begin_dispatch(&state, true).unwrap());
    crate::disk_room::set_test_volume(None);
    // Nothing reached the engine, and no scratch folder was made for it.
    assert!(receiver.try_recv().is_err());
    assert!(std::fs::read_dir(directory.path().join("out"))
        .unwrap()
        .next()
        .is_none());
    let jobs = lock(&state.database).unwrap().list_jobs().unwrap();
    let error = |id: &str| jobs.iter().find(|job| job.id == id).unwrap().error.clone();
    assert_eq!(status(&state, "a"), "failed");
    assert!(error("a").starts_with("Not enough free disk space in "));
    assert!(error("a").contains("must stay free so the computer keeps working."));
    // The remaining jobs are checked independently and carry their own disk error.
    for id in ["b", "c"] {
        assert_eq!(status(&state, id), "failed");
        assert!(error(id).starts_with("Not enough free disk space in "));
    }
    assert!(!state.worker.disk_stop.load(Ordering::SeqCst));
    let runtime = lock(&state.runtime).unwrap();
    assert!(runtime.active_job_id.is_empty());
}

#[test]
fn space_is_checked_again_before_every_job_of_a_queue() {
    let directory = tempfile::tempdir().unwrap();
    let state = batch_state(directory.path());
    ready_for_batches(&state);
    let (sender, receiver) = mpsc::channel();
    *lock(&state.worker.sender).unwrap() = Some(sender);
    assert!(begin_dispatch(&state, false).unwrap());
    let sent: Value = serde_json::from_str(&receiver.try_recv().unwrap()).unwrap();
    assert_eq!(sent["data"]["job_id"], "a");
    // The disk fills while "a" runs; "b" is the next to go out.
    apply_worker_envelope(&state, &envelope("job_started", json!({"job_id": "a"}))).unwrap();
    apply_worker_envelope(
        &state,
        &envelope(
            "job_completed",
            json!({"job_id": "a", "output_path": directory.path().join("out").join("a.png")}),
        ),
    )
    .unwrap();
    lock(&state.worker.cancellation).unwrap().finish().unwrap();
    crate::disk_room::set_test_volume(Some(short_volume()));
    begin_dispatch(&state, false).unwrap();
    crate::disk_room::set_test_volume(None);
    assert!(receiver.try_recv().is_err());
    // The finished result is kept and each later job on the full disk fails independently.
    assert_eq!(status(&state, "a"), "completed");
    assert_eq!(status(&state, "b"), "failed");
    assert_eq!(status(&state, "c"), "failed");
}

#[test]
fn chained_upscale_dispatch_disk_check_uses_the_edit_output_dimensions() {
    let directory = tempfile::tempdir().unwrap();
    let paths = crate::paths::AppPaths::under(directory.path());
    let state = Arc::new(AppState::from_paths(paths).unwrap());
    let output = directory.path().join("out");
    std::fs::create_dir_all(&output).unwrap();
    let source = directory.path().join("a.png");
    let edit_out = output.join("a_localsr_edit_11111111.png");
    let edit_out_masked = output.join("a_localsr_edit_22222222.png");
    let upscale_out = output.join("a_localsr_edit_11111111_upscaled_2x.png");
    let upscale_out_masked = output.join("a_localsr_edit_22222222_upscaled_2x.png");
    std::fs::write(&source, b"source").unwrap();
    std::fs::write(&edit_out, b"edited").unwrap();
    std::fs::write(&edit_out_masked, b"edited").unwrap();

    let edit_req = json!({
        "type": "edit_job_request",
        "data": {
            "job_id": "edit-1",
            "image_path": source,
            "output_path": edit_out,
            "max_dimension": 512,
        }
    });
    let masked_edit_req = json!({
        "type": "edit_job_request",
        "data": {
            "job_id": "edit-masked",
            "image_path": source,
            "output_path": edit_out_masked,
            "max_dimension": 512,
            "mask_path": directory.path().join("mask.png"),
        }
    });
    let child_req = |job_id: &str, image_path: &std::path::Path, output_path: &std::path::Path| {
        json!({
            "type": "job_request",
            "data": {
                "job_id": job_id,
                "image_path": image_path,
                "output_path": output_path,
                "output_format": "png",
                "output_scale": 2,
                "stages": [{
                    "role": "primary",
                    "kind": "upscale",
                    "model_id": "hat_s_x4",
                    "model_path": "/models/hat.pth",
                }],
            }
        })
    };

    {
        let db = lock(&state.database).unwrap();
        db.insert_media("a", source.to_str().unwrap(), "a.png", "image")
            .unwrap();
        db.update_media_probe(
            source.to_str().unwrap(),
            "image",
            6000,
            4000,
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
        db.insert_job("edit-1", "a", &edit_req.to_string()).unwrap();
        db.finish_job("edit-1", "completed", edit_out.to_str().unwrap(), "")
            .unwrap();
        db.insert_job("edit-masked", "a", &masked_edit_req.to_string())
            .unwrap();
        db.finish_job(
            "edit-masked",
            "completed",
            edit_out_masked.to_str().unwrap(),
            "",
        )
        .unwrap();
        db.admit_jobs(|_| {
            Ok(vec![
                crate::database::NewJob {
                    id: "up-1".into(),
                    media_id: "a".into(),
                    request_json: child_req("up-1", &edit_out, &upscale_out).to_string(),
                    ui_json: String::new(),
                    chained_from: Some("edit-1".into()),
                },
                crate::database::NewJob {
                    id: "up-masked".into(),
                    media_id: "a".into(),
                    request_json: child_req("up-masked", &edit_out_masked, &upscale_out_masked)
                        .to_string(),
                    ui_json: String::new(),
                    chained_from: Some("edit-masked".into()),
                },
            ])
        })
        .unwrap();
    }
    let waiting = lock(&state.database).unwrap().queued_job_window(4).unwrap();
    let unmasked_child = waiting.iter().find(|job| job.id == "up-1").unwrap();
    let masked_child = waiting.iter().find(|job| job.id == "up-masked").unwrap();

    let probe = crate::disk_room::Volume {
        free: 0,
        total: 500_000_000_000,
        system: true,
    };
    let reserve = crate::disk_room::reserve(&probe);
    crate::disk_room::set_test_volume(Some(crate::disk_room::Volume {
        free: reserve + 500_000_000,
        ..probe
    }));
    let unmasked_refusal = short_of_disk(&state, unmasked_child).unwrap();
    let masked_refusal = short_of_disk(&state, masked_child).unwrap();
    crate::disk_room::set_test_volume(None);

    assert!(
        unmasked_refusal.is_none(),
        "unmasked chained upscale should fit on 500 MB free above reserve, got: {unmasked_refusal:?}"
    );
    assert!(
        masked_refusal.is_some(),
        "masked chained upscale keeps original 6000x4000 size and must still be refused"
    );
}

#[test]
fn a_disk_that_fills_during_a_batch_stops_the_queue_once_and_keeps_finished_photos() {
    let directory = tempfile::tempdir().unwrap();
    let state = running_batch(directory.path());
    let (sender, receiver) = mpsc::channel();
    *lock(&state.worker.sender).unwrap() = Some(sender);
    lock(&state.worker.cancellation).unwrap().job_ids = vec!["a".into(), "b".into(), "c".into()];
    let apply = |kind: &str, data: Value| apply_worker_envelope(&state, &envelope(kind, data));
    apply("job_started", json!({"job_id": "a"})).unwrap();
    apply("job_started", json!({"job_id": "b"})).unwrap();
    apply("job_started", json!({"job_id": "c"})).unwrap();
    apply(
        "job_completed",
        json!({"job_id": "a", "output_path": "/out/a.png"}),
    )
    .unwrap();
    let reason = "No space was left on the disk to write in \"/out\" (0 KB free).";
    let failure = |id: &str| {
        envelope(
            "job_failed",
            json!({"job_id": id, "error_message": reason, "disk_full": true}),
        )
    };
    assert!(accept_envelope(&state, &failure("b")).unwrap());
    stop_if_disk_full(&state, &failure("b"));
    // "c" still runs: the engine is asked to stop the batch, as for a cancel.
    assert_eq!(status(&state, "a"), "completed");
    assert_eq!(status(&state, "b"), "failed");
    assert_eq!(status(&state, "c"), "cancelling");
    let stop: Value = serde_json::from_str(&receiver.try_recv().unwrap()).unwrap();
    assert_eq!(stop["type"], "cancel_request");
    assert_eq!(stop["data"]["job_id"], "c");
    // Another photo failing for the same reason asks for nothing more.
    stop_if_disk_full(&state, &failure("c"));
    assert!(receiver.try_recv().is_err());
    {
        let runtime = lock(&state.runtime).unwrap();
        assert_eq!(runtime.status_title, "Could not finish");
        assert_eq!(
            runtime.status_detail,
            format!("The queue stopped. {reason}")
        );
        assert!(!runtime.status_detail.contains("the disk is full"));
    }
    // The photo the stop ended says why, and the status line keeps the reason.
    apply("job_cancelled", json!({"job_id": "c"})).unwrap();
    let jobs = lock(&state.database).unwrap().list_jobs().unwrap();
    let ended = jobs.iter().find(|job| job.id == "c").unwrap();
    assert_eq!(
        (ended.status.as_str(), ended.error.as_str()),
        (
            "cancelled",
            "Stopped because there was not enough free disk space."
        )
    );
    let runtime = lock(&state.runtime).unwrap();
    assert_eq!(runtime.status_title, "Could not finish");
    assert!(runtime.status_detail.starts_with("The queue stopped"));
}

#[test]
fn the_next_job_that_is_sent_ends_the_stop() {
    let directory = tempfile::tempdir().unwrap();
    let state = batch_state(directory.path());
    ready_for_batches(&state);
    let (sender, receiver) = mpsc::channel();
    *lock(&state.worker.sender).unwrap() = Some(sender);
    stop_queue_for_full_disk(&state, "full").unwrap();
    assert!(state.worker.disk_stop.load(Ordering::SeqCst));
    lock(&state.database)
        .unwrap()
        .insert_media("d", &fixture("/in/d.png"), "d", "image")
        .unwrap();
    let mut job = photo_job("d");
    job["data"]["output_path"] = json!(directory.path().join("out").join("d.png"));
    lock(&state.database)
        .unwrap()
        .insert_job("d", "d", &job.to_string())
        .unwrap();
    assert!(begin_dispatch(&state, false).unwrap());
    assert_eq!(
        serde_json::from_str::<Value>(&receiver.try_recv().unwrap()).unwrap()["data"]["job_id"],
        "d"
    );
    assert!(!state.worker.disk_stop.load(Ordering::SeqCst));
    lock(&state.worker.cancellation).unwrap().finish().unwrap();
}

#[test]
fn a_photo_that_finishes_in_the_background_is_listed_at_once_with_its_time() {
    let directory = tempfile::tempdir().unwrap();
    let state = running_batch(directory.path());
    let saved = directory.path().join("out").join("b.png");
    std::fs::write(&saved, b"result").unwrap();
    apply_worker_envelope(&state, &envelope("job_started", json!({"job_id": "a"}))).unwrap();
    // "b" is saving off screen while "a" is still the photo on screen.
    apply_worker_envelope(
        &state,
        &envelope(
            "job_completed",
            json!({"job_id": "b", "output_path": saved, "elapsed_seconds": 1.5}),
        ),
    )
    .unwrap();
    let histories = lock(&state.database)
        .unwrap()
        .list_all_media_results()
        .unwrap();
    let listed = |id: &str| histories.iter().find(|group| group.media_id == id).unwrap();
    // Nothing waits for "a" or the end of the batch.
    assert_eq!(listed("a").results.len(), 0);
    let result = &listed("b").results[0];
    assert_eq!(result.status, "completed");
    assert!(result.available);
    assert_eq!(result.elapsed_seconds, 1.5);
    assert_eq!(result.model_label, "span");
    assert_eq!(
        listed("b").default_result_id.as_deref(),
        Some(result.job_id.as_str())
    );
    // The next snapshot the window asks for carries the finished row too.
    let snapshot = state.snapshot().unwrap();
    assert_eq!(
        snapshot
            .jobs
            .iter()
            .find(|job| job.id == "b")
            .unwrap()
            .status,
        "completed"
    );
}

#[test]
fn engine_crash_writes_a_redacted_report_but_cancel_and_device_loss_do_not() {
    #[cfg(unix)]
    use std::os::unix::process::ExitStatusExt;
    #[cfg(windows)]
    use std::os::windows::process::ExitStatusExt;
    use std::process::ExitStatus;

    let directory = tempfile::tempdir().unwrap();
    let state = AppState::from_paths(crate::paths::AppPaths::under(directory.path())).unwrap();
    crate::commands::test_crash_switch(&state, true).unwrap();
    {
        let mut settings = lock(&state.settings).unwrap();
        settings.task = "upscale".into();
        settings.selected_model_id = "span_photo_x4".into();
        settings.device_id = "mps".into();
        settings.neural_engine = true;
    }
    lock(&state.runtime).unwrap().active_job_id = "job-1".into();

    #[cfg(unix)]
    let (crash_status, device_loss_status, clean_status) = (
        ExitStatus::from_raw(1 << 8),
        ExitStatus::from_raw(75 << 8),
        ExitStatus::from_raw(0),
    );
    #[cfg(windows)]
    let (crash_status, device_loss_status, clean_status) = (
        ExitStatus::from_raw(1),
        ExitStatus::from_raw(75),
        ExitStatus::from_raw(0),
    );

    // Cancel (stopped_by_app) writes no report.
    record_engine_exit_report(&state, &Ok(crash_status), true, "Cancelled");
    assert!(crate::crash_reports::list(&state.paths).is_empty());

    // Active cancellation writes no report.
    {
        let mut cancellation = lock(&state.worker.cancellation).unwrap();
        let mut req = json!({"type": "benchmark_request", "data": {}});
        cancellation.prepare("job-1", &mut req).unwrap();
        cancellation.request("job-1", std::time::Instant::now());
    }
    record_engine_exit_report(&state, &Ok(crash_status), false, "Cancelled");
    assert!(crate::crash_reports::list(&state.paths).is_empty());
    lock(&state.worker.cancellation).unwrap().finish().unwrap();

    // Handled device-loss restart (worker == "restarting" or exit 75) writes no report.
    lock(&state.runtime).unwrap().worker = "restarting".into();
    record_engine_exit_report(&state, &Ok(crash_status), false, "Device lost");
    assert!(crate::crash_reports::list(&state.paths).is_empty());
    lock(&state.runtime).unwrap().worker = "ready".into();

    record_engine_exit_report(&state, &Ok(device_loss_status), false, "Device lost");
    assert!(crate::crash_reports::list(&state.paths).is_empty());

    // Normal shutdown writes no report.
    state.worker.shutting_down.store(true, Ordering::SeqCst);
    record_engine_exit_report(&state, &Ok(crash_status), false, "Shutting down");
    record_worker_failure_report(&state, "Shutting down");
    assert!(crate::crash_reports::list(&state.paths).is_empty());
    state.worker.shutting_down.store(false, Ordering::SeqCst);

    // Unexpected crash during a job writes a redacted report with exit, stderr and job context.
    record_engine_exit_report(
        &state,
        &Ok(crash_status),
        false,
        "RuntimeError in /Users/alice/Pictures/holiday.jpg",
    );
    let reports = crate::crash_reports::list(&state.paths);
    assert_eq!(reports.len(), 1);
    let report = &reports[0].report;
    assert_eq!(report.source, "engine");
    assert_eq!(report.task.as_deref(), Some("upscale"));
    assert_eq!(report.model.as_deref(), Some("span_photo_x4"));
    assert_eq!(report.device.as_deref(), Some("Neural Engine"));
    assert!(report.exit.is_some());
    let last_error = report.last_error.as_deref().unwrap();
    assert!(!last_error.contains("alice"));
    assert!(!last_error.contains("holiday"));
    assert!(last_error.contains("~/<path>"));

    // Clean exit while a job was active also writes a report.
    crate::crash_reports::delete_all(&state.paths).unwrap();
    record_engine_exit_report(&state, &Ok(clean_status), false, "");
    assert_eq!(crate::crash_reports::list(&state.paths).len(), 1);

    // Host-detected worker failure writes a report when not shutting down.
    crate::crash_reports::delete_all(&state.paths).unwrap();
    record_worker_failure_report(&state, "inference protocol mismatch");
    assert_eq!(crate::crash_reports::list(&state.paths).len(), 1);
}

#[test]
fn engine_exit_report_keeps_bounded_stderr_tail_and_short_last_error() {
    #[cfg(unix)]
    use std::os::unix::process::ExitStatusExt;
    #[cfg(windows)]
    use std::os::windows::process::ExitStatusExt;
    use std::process::ExitStatus;

    let directory = tempfile::tempdir().unwrap();
    let state = AppState::from_paths(crate::paths::AppPaths::under(directory.path())).unwrap();
    crate::commands::test_crash_switch(&state, true).unwrap();
    lock(&state.runtime).unwrap().active_job_id = "job-1".into();

    #[cfg(unix)]
    let crash_status = ExitStatus::from_raw(6); // SIGABRT
    #[cfg(windows)]
    let crash_status = ExitStatus::from_raw(1);

    let mut lines: Vec<String> = (1..=50)
        .map(|i| format!("frame {i}: working on /Users/alice/Pictures/holiday.jpg"))
        .collect();
    lines.push("Traceback (most recent call last):".into());
    lines.push("  File \"/Users/alice/app/torch/overrides.py\", line 123, in handle".into());
    lines.push("    _check_overload_body(func)".into());
    lines.push("Fatal Python error: Aborted".into());
    let stderr_dump = lines.join("\n");

    record_engine_exit_report(&state, &Ok(crash_status), false, &stderr_dump);
    let reports = crate::crash_reports::list(&state.paths);
    assert_eq!(reports.len(), 1);
    let report = &reports[0].report;

    // User-facing message and last_error stay short (single line).
    assert_eq!(report.message, "The inference engine ended unexpectedly");
    assert_eq!(
        report.last_error.as_deref(),
        Some("Fatal Python error: Aborted")
    );

    // Crash report includes a bounded, redacted tail with the newest lines (not the oldest).
    let serialized = serde_json::to_value(report).unwrap();
    let tail = serialized
        .get("stderr_tail")
        .and_then(|v| v.as_str())
        .expect("crash report should contain stderr_tail");
    let tail_lines: Vec<&str> = tail.lines().collect();
    assert!(
        tail_lines.len() <= 40,
        "tail had {} lines",
        tail_lines.len()
    );
    assert!(tail.len() <= 8 * 1024, "tail had {} bytes", tail.len());
    assert!(
        tail.contains("Traceback (most recent call last):"),
        "{tail}"
    );
    assert!(tail.contains("_check_overload_body(func)"), "{tail}");
    assert!(tail.contains("Fatal Python error: Aborted"), "{tail}");
    assert!(!tail.contains("frame 1:"), "oldest lines must be evicted");
    assert!(
        !tail.contains("alice"),
        "paths in stderr_tail must be redacted"
    );
    assert!(
        !tail.contains("holiday"),
        "media names in stderr_tail must be redacted"
    );
    assert!(tail.contains("~/<path>"), "{tail}");
}

#[test]
fn drain_engine_stderr_keeps_bounded_tail_under_flood_and_long_lines() {
    use std::io::Cursor;

    let mut input = String::new();
    for i in 1..=100 {
        input.push_str(&format!("noise-{i:03} {}\n", "x".repeat(300)));
    }
    // An oversized (>64 KiB) line triggers Frame::TooLong and must not block or exceed bounds.
    input.push_str(&"L".repeat(MAX_ENGINE_STDERR_LINE_BYTES + 2048));
    input.push('\n');
    input.push_str("\n   \n");
    input.push_str("Traceback (most recent call last):\n");
    input.push_str("  File \"worker.py\", line 10, in run\n");
    input.push_str("    _check_overload_body(func)\n");
    input.push_str("Fatal Python error: Aborted\n");

    let tail = std::sync::Mutex::new(StderrTail::default());
    let mut error_lines = Vec::new();
    drain_engine_stderr(Cursor::new(input.as_bytes()), &tail, |line| {
        error_lines.push(line.to_owned())
    });
    // The crop trace gets the error lines only: the traceback's start and its error.
    assert_eq!(
        error_lines,
        [
            "Traceback (most recent call last):",
            "Fatal Python error: Aborted"
        ]
    );

    let guard = tail.lock().unwrap();
    let text = guard.text();
    let kept_lines: Vec<&str> = text.lines().collect();
    assert!(kept_lines.len() <= MAX_STDERR_TAIL_LINES);
    assert!(text.len() <= MAX_STDERR_TAIL_BYTES);
    assert_eq!(guard.bytes, text.len());
    assert!(kept_lines
        .iter()
        .all(|l| l.chars().count() <= MAX_STDERR_TAIL_LINE_CHARS));
    assert_eq!(guard.last_line(), Some("Fatal Python error: Aborted"));
    assert!(text.contains("Traceback (most recent call last):"));
    assert!(text.contains("_check_overload_body(func)"));
    assert!(!text.contains("noise-001"));
}

#[test]
fn drain_engine_stderr_filters_rocm_null_no_such_file_noise() {
    use std::io::Cursor;

    let input = concat!(
        "(null): No such file or directory\n",
        "(null): No such file or directory\n",
        "Real warning line\n",
        "  (null): No such file or directory  \n",
        "RuntimeError: real failure\n",
    );
    let tail = std::sync::Mutex::new(StderrTail::default());
    let mut error_lines = Vec::new();
    drain_engine_stderr(Cursor::new(input.as_bytes()), &tail, |line| {
        error_lines.push(line.to_owned())
    });

    assert_eq!(error_lines, ["RuntimeError: real failure"]);
    let text = tail.lock().unwrap().text();
    assert!(
        !text.contains("(null): No such file or directory"),
        "{text}"
    );
    assert!(text.contains("Real warning line"), "{text}");
    assert!(text.contains("RuntimeError: real failure"), "{text}");

    let from_text = StderrTail::from_text(input).text();
    assert!(
        !from_text.contains("(null): No such file or directory"),
        "{from_text}"
    );
}

#[test]
fn partial_video_output_must_match_requested_name_and_directory() {
    let requested = Path::new("/output/video.mp4");
    assert!(partial_output(
        requested,
        Path::new("/output/video_partial_0m42s.mp4")
    ));
    for invalid in [
        "/other/video_partial_0m42s.mp4",
        "/output/video_partial_0m60s.mp4",
        "/output/video_partial_0m42s.mkv",
        "/output/other_partial_0m42s.mp4",
    ] {
        assert!(!partial_output(requested, Path::new(invalid)));
    }
}

#[test]
fn bundled_failure_cannot_fallback_again() {
    assert_eq!(
        bundled_fallback_id(Some("installed"), true),
        Some("installed")
    );
    assert!(spawn_failure_fallback(None, true, "spawn failed").is_err());
    assert_eq!(
        spawn_failure_fallback(Some("installed"), true, "spawn failed").unwrap(),
        "installed"
    );
    assert_eq!(bundled_fallback_id(Some("installed"), false), None);
}

#[test]
fn an_installed_engine_with_nothing_to_fall_back_to_points_to_verify_or_download() {
    let error = spawn_failure_fallback(Some("installed"), false, "spawn failed")
        .unwrap_err()
        .to_string();
    assert!(error.contains("spawn failed"), "{error}");
    assert!(
        error.contains("Verify it or download it again under Settings › Performance › Engine."),
        "{error}"
    );
    // Without an installed engine there is nothing to verify.
    let error = spawn_failure_fallback(None, false, "spawn failed")
        .unwrap_err()
        .to_string();
    assert!(!error.contains("Verify"), "{error}");
    assert!(repeated_stop_detail(true, false).contains("Verify it or download it again"));
    assert_eq!(
        repeated_stop_detail(false, true),
        "The inference engine repeatedly stopped. Try again, or restart LocalSR."
    );
}

#[test]
fn a_windows_cuda_installation_waiting_for_its_list_names_the_installer_as_a_way_out() {
    let waiting = AppError::Worker(ENGINE_AWAITS_FILE_LIST.into());
    let installer = "Running this version's installer again with its engine parts beside it";
    let (_, _, detail) = start_failure(false, true, "cuda", &waiting);
    assert!(detail.contains(installer), "{detail}");
    // The CUDA zip has no installer; other editions run the built-in engine meanwhile.
    for (portable, outside) in [(true, true), (false, false)] {
        let (_, _, detail) = start_failure(portable, outside, "cuda", &waiting);
        assert!(!detail.contains(installer), "{detail}");
    }
    let failed = AppError::Worker(ENGINE_FAILED_AND_AWAITS_FILE_LIST.into());
    let (_, _, detail) = start_failure(false, true, "cuda", &failed);
    assert!(detail.contains(installer), "{detail}");
}

#[test]
fn fallback_keeps_restart_count() {
    let directory = tempfile::tempdir().unwrap();
    let state = AppState::from_paths(crate::paths::AppPaths::under(directory.path())).unwrap();
    state
        .worker
        .restart_count
        .store(MAX_FAILED_STARTS + 1, Ordering::SeqCst);
    activate_bundled_fallback(&state, "installed").unwrap();
    assert!(state
        .worker
        .failed_engines
        .lock()
        .unwrap()
        .contains("installed"));
    assert!(state.worker.use_bundled_fallback.load(Ordering::SeqCst));
    assert_eq!(
        state.worker.restart_count.load(Ordering::SeqCst),
        MAX_FAILED_STARTS + 1
    );
    assert_eq!(
        restart_delay(&state.worker.restart_count, Duration::ZERO, false, true),
        None
    );
}

#[test]
fn installed_worker_uses_app_owned_working_directory() {
    let work_root = PathBuf::from("app-owned-work");
    let command = installed_worker_command(PathBuf::from("worker"), None, &work_root);
    assert_eq!(
        command.working_directory.as_deref(),
        Some(work_root.as_path())
    );
}

#[test]
fn relative_helper_overrides_resolve_from_host_directory() {
    assert_eq!(
        helper_override_path(std::ffi::OsStr::new("tools/helper"), Path::new("/host")),
        PathBuf::from("/host/tools/helper")
    );
    assert_eq!(
        helper_override_path(std::ffi::OsStr::new("/tools/helper"), Path::new("/host")),
        PathBuf::from("/tools/helper")
    );
    assert_eq!(
        helper_override_path(std::ffi::OsStr::new("~/tools/helper"), Path::new("/host")),
        PathBuf::from("~/tools/helper")
    );
}

fn write_installed_engine(
    next_root: &std::path::Path,
    id: &str,
    content: &[u8],
) -> crate::updates::EngineMeta {
    let engine = next_root.join("engines").join(id).join("engine");
    std::fs::create_dir_all(&engine).unwrap();
    std::fs::write(
        engine.join(crate::updates::worker_executable_name()),
        content,
    )
    .unwrap();
    let meta = crate::updates::EngineMeta {
        id: id.into(),
        backend: "rocm".into(),
        os: std::env::consts::OS.into(),
        arch: std::env::consts::ARCH.into(),
        protocol_version: crate::types::PROTOCOL_VERSION,
        handshake_passed: true,
        verified_install: true,
        version: String::from_utf8(content.to_vec()).unwrap(),
        files: crate::updates::test_engine_files(next_root, id),
    };
    crate::updates::write_engine_meta(next_root, &meta).unwrap();
    crate::engine_files::test_signing::write_list_for_installed(next_root, id);
    meta
}

#[test]
fn codec_helper_reuses_the_verified_worker_run_and_never_changes_engine_state() {
    let directory = tempfile::tempdir().unwrap();
    let paths = crate::paths::AppPaths::under(directory.path());
    let state = Arc::new(AppState::from_paths(paths.clone()).unwrap());
    let id = "gpu";
    write_installed_engine(&paths.next_root, id, b"old");
    let source = tempfile::tempdir().unwrap();
    let new = write_installed_engine(source.path(), id, b"new");
    let files = new.files.clone();
    crate::updates::stage_engine_with(
        &paths.next_root,
        id,
        |destination| {
            std::fs::create_dir(destination)?;
            std::fs::write(
                destination.join(crate::updates::worker_executable_name()),
                b"new",
            )?;
            let list = crate::engine_files::test_signing::list_of(id, &files);
            Ok((files, list))
        },
        |_| Ok(()),
    )
    .unwrap()
    .publish(Some(&new), None)
    .unwrap();
    let pointer = paths.next_root.join("active-engine.txt");
    std::fs::write(&pointer, id).unwrap();
    let token = crate::updates::pending_engine_token(&paths.next_root, id).unwrap();
    let worker = paths
        .next_root
        .join("engines")
        .join(id)
        .join("engine")
        .join(crate::updates::worker_executable_name());
    let backup = paths.next_root.join("engines/.previous-gpu");
    let unchanged = |content: &[u8]| {
        assert_eq!(std::fs::read(&worker).unwrap(), content);
        assert!(backup.is_dir());
        assert!(
            crate::updates::read_engine_meta(&paths.next_root, id)
                .unwrap()
                .verified_install
        );
        assert!(pointer.is_file());
        assert!(state.worker.failed_engines.lock().unwrap().is_empty());
    };

    // Same-size damage after the worker start check: the helper must neither
    // restore the backup nor mark the engine; the next worker start does that.
    *state.worker.verified_run.lock().unwrap() = Some(VerifiedRun::for_test(
        worker.clone(),
        Some(id.into()),
        Some(token.clone()),
    ));
    std::fs::write(&worker, b"bad").unwrap();
    assert_eq!(codec_helper_specification(&state).unwrap().program, worker);
    unchanged(b"bad");

    // A later install replaced the engine this run verified.
    *state.worker.verified_run.lock().unwrap() = Some(VerifiedRun::for_test(
        worker.clone(),
        Some(id.into()),
        Some("earlier-install".into()),
    ));
    assert!(codec_helper_specification(&state).is_err());
    unchanged(b"bad");

    // A size change is refused without changing anything either.
    *state.worker.verified_run.lock().unwrap() = Some(VerifiedRun::for_test(
        worker.clone(),
        Some(id.into()),
        Some(token),
    ));
    std::fs::write(&worker, b"short!").unwrap();
    assert!(codec_helper_specification(&state).is_err());
    unchanged(b"short!");

    // Without a verified worker run there is nothing to reuse.
    *state.worker.verified_run.lock().unwrap() = None;
    assert!(codec_helper_specification(&state).is_err());
    unchanged(b"short!");
}

#[test]
fn a_video_step_without_frame_counts_does_not_keep_the_last_step_at_100_percent() {
    // Audio cleanup ends at 100 %; loading the video model next must not look like saving.
    let directory = tempfile::tempdir().unwrap();
    let state = batch_state(directory.path());
    lock(&state.runtime).unwrap().active_job_id = "a".into();
    apply_worker_envelope(
        &state,
        &envelope(
            "video_stage_progress",
            json!({"job_id": "a", "stage": "audio_denoise", "frames_processed": 10, "total_frames": 10}),
        ),
    )
    .unwrap();
    assert_eq!(lock(&state.runtime).unwrap().progress, 100.0);
    apply_worker_envelope(
        &state,
        &envelope(
            "video_stage_progress",
            json!({"job_id": "a", "stage": "loading_model"}),
        ),
    )
    .unwrap();
    let runtime = lock(&state.runtime).unwrap();
    assert_eq!(runtime.status_title, "Loading video model");
    assert_eq!(runtime.progress, 0.0);
}

#[test]
fn pause_and_resume_hold_and_dispatch_the_existing_queue() {
    let directory = tempfile::tempdir().unwrap();
    let state = batch_state(directory.path());
    ready_for_batches(&state);
    let (sender, receiver) = std::sync::mpsc::channel();
    *lock(&state.worker.sender).unwrap() = Some(sender);

    set_queue_paused_locked(&state, true);
    assert!(state.worker.queue_paused.load(Ordering::SeqCst));
    assert!(lock(&state.runtime).unwrap().queue_paused);
    assert!(!begin_dispatch(&state, false).unwrap());
    assert!(receiver.try_recv().is_err());
    assert_eq!(status(&state, "a"), "queued");

    set_queue_paused_locked(&state, false);
    assert!(!state.worker.queue_paused.load(Ordering::SeqCst));
    assert!(!lock(&state.runtime).unwrap().queue_paused);
    assert!(begin_dispatch(&state, false).unwrap());
    let sent: Value = serde_json::from_str(&receiver.try_recv().unwrap()).unwrap();
    assert_eq!(sent["data"]["job_id"], "a");
    assert_eq!(status(&state, "a"), "starting");
    lock(&state.worker.cancellation).unwrap().finish().unwrap();
}

#[test]
fn the_last_tile_does_not_read_as_saving_and_colour_preparation_is_named() {
    let directory = tempfile::tempdir().unwrap();
    let state = batch_state(directory.path());
    lock(&state.runtime).unwrap().active_job_id = "a".into();
    apply_worker_envelope(
        &state,
        &envelope(
            "video_tile_progress",
            json!({"frame_index": 14, "total_frames": 15, "completed_tiles": 4, "total_tiles": 4}),
        ),
    )
    .unwrap();
    assert!(lock(&state.runtime).unwrap().progress < 99.5);
    apply_worker_envelope(
        &state,
        &envelope(
            "video_stage_progress",
            json!({"job_id": "a", "stage": "colour_preparing", "completed": 3, "total": 13}),
        ),
    )
    .unwrap();
    let runtime = lock(&state.runtime).unwrap();
    assert_eq!(runtime.status_title, "Adding colour");
    assert!(runtime.status_detail.starts_with("3 / 13"));
}

#[test]
fn de_flickering_is_named_and_keeps_the_progress_and_estimate() {
    let directory = tempfile::tempdir().unwrap();
    let state = batch_state(directory.path());
    {
        let mut runtime = lock(&state.runtime).unwrap();
        runtime.active_job_id = "a".into();
        runtime.progress = 42.0;
        runtime.estimated_remaining_seconds = 90.0;
    }
    apply_worker_envelope(
        &state,
        &envelope(
            "video_stage_progress",
            json!({"job_id": "a", "stage": "deflickering", "completed": 6, "total": 52}),
        ),
    )
    .unwrap();
    let runtime = lock(&state.runtime).unwrap();
    assert_eq!(runtime.status_title, "De-flickering");
    assert_eq!(runtime.status_detail, "Frame 6 of 52 · ETA 1:30");
    assert_eq!(runtime.progress, 42.0);
    assert_eq!(runtime.estimated_remaining_seconds, 90.0);
}

#[test]
fn de_flickering_keeps_the_status_line_while_frame_events_move_the_progress() {
    // De-flicker runs three frames behind the upscaler, one frame between two of its
    // frames, so frame events keep arriving after it until the job's last frame.
    let directory = tempfile::tempdir().unwrap();
    let state = batch_state(directory.path());
    {
        let mut runtime = lock(&state.runtime).unwrap();
        runtime.active_job_id = "a".into();
        runtime.estimated_remaining_seconds = 90.0;
    }
    apply_worker_envelope(
        &state,
        &envelope(
            "video_stage_progress",
            json!({"job_id": "a", "stage": "deflickering", "completed": 6, "total": 52}),
        ),
    )
    .unwrap();
    for (kind, data) in [
        (
            "video_frame_completed",
            json!({"job_id": "a", "frames_processed": 9, "total_frames": 52,
                   "elapsed_seconds": 9.0, "estimated_remaining_seconds": 43.0}),
        ),
        (
            "video_frame_started",
            json!({"job_id": "a", "frame_index": 9, "total_frames": 52}),
        ),
        (
            "video_tile_progress",
            json!({"job_id": "a", "frame_index": 9, "total_frames": 52, "completed_tiles": 1,
                   "total_tiles": 4, "elapsed_seconds": 9.5, "estimated_remaining_seconds": 42.0}),
        ),
    ] {
        apply_worker_envelope(&state, &envelope(kind, data)).unwrap();
        let runtime = lock(&state.runtime).unwrap();
        assert_eq!(runtime.status_title, "De-flickering", "after {kind}");
        assert_eq!(
            runtime.status_detail, "Frame 6 of 52 · ETA 1:30",
            "after {kind}"
        );
    }
    let runtime = lock(&state.runtime).unwrap();
    assert_eq!(runtime.frames_processed, 9);
    assert!((runtime.progress - 9.25 / 52.0 * 100.0).abs() < 1e-9);
    assert_eq!(runtime.estimated_remaining_seconds, 42.0);
}

#[test]
fn videos_and_photos_can_keep_their_finished_part() {
    let directory = tempfile::tempdir().unwrap();
    let state = batch_state(directory.path());
    let video = |kind: &str| {
        json!({"type": "video_job_request", "data": {
            "model_kind": kind, "video_codec": "av1", "container": "mkv", "video_path": "/v.mov"
        }})
    };
    assert!(job_can_keep_partial(&state, &video("spandrel_image")));
    assert!(job_can_keep_partial(&state, &video("seedvr2")));
    let photo = json!({"type": "job_request", "data": {"image_path": "/p.jpg"}});
    assert!(job_can_keep_partial(&state, &photo));
    let batch = json!({"type": "image_batch_request", "data": {"jobs": []}});
    assert!(job_can_keep_partial(&state, &batch));
    // Face restoration runs on the whole picture: there are no finished tiles to keep.
    let faces = json!({"type": "job_request", "data": {"face_model_path": "/m/face.pth"}});
    assert!(!job_can_keep_partial(&state, &faces));
    let batch_faces = json!({"type": "image_batch_request", "data": {"jobs": [
        {"face_model_path": ""}, {"face_model_path": "/m/face.pth"}
    ]}});
    assert!(!job_can_keep_partial(&state, &batch_faces));
}

#[test]
fn auto_video_codec_keep_partial_follows_resolved_platform_route() {
    let directory = tempfile::tempdir().unwrap();
    let state = batch_state(directory.path());
    {
        let db = lock(&state.database).unwrap();
        db.insert_media("even", "/even.mp4", "even.mp4", "video")
            .unwrap();
        db.update_media_probe(
            "/even.mp4",
            "video",
            320,
            180,
            300,
            25.0,
            12.0,
            "",
            "",
            "",
            true,
            "progressive",
        )
        .unwrap();
        db.insert_media("odd", "/odd.mp4", "odd.mp4", "video")
            .unwrap();
        db.update_media_probe(
            "/odd.mp4",
            "video",
            321,
            180,
            300,
            25.0,
            12.0,
            "",
            "",
            "",
            true,
            "progressive",
        )
        .unwrap();
    }
    let request = |extra: Value| {
        let mut data = json!({
            "model_kind": "spandrel_image",
            "video_codec": "auto",
            "container": "mp4",
            "video_path": "/even.mp4",
            "hdr_mode": "tone_map",
            "output_scale": 1,
            "video_bit_depth": 8
        });
        for (k, v) in extra.as_object().unwrap() {
            data[k] = v.clone();
        }
        json!({"type": "video_job_request", "data": data})
    };

    // macOS with system codecs: "auto" into SDR MP4 resolves to system HEVC, which can only
    // keep a finished part when streamed (8-bit, untrimmed, even output dimensions).
    lock(&state.capabilities).unwrap().media = json!({
        "system_codecs": {
            "label": "macOS",
            "encode": ["h264", "hevc", "prores", "prores_hq", "aac"],
            "containers": ["mp4", "mov"]
        }
    });
    assert!(job_can_keep_partial(&state, &request(json!({}))));
    // A Video AI engine writes through a lossless master before the system encoder, and that
    // route keeps nothing when stopped; its AV1 export still keeps the finished part.
    for codec in ["auto", "h264", "hevc", "prores"] {
        assert!(!job_can_keep_partial(
            &state,
            &request(json!({"model_kind": "flashvsr", "video_codec": codec}))
        ));
    }
    assert!(job_can_keep_partial(
        &state,
        &request(json!({"model_kind": "flashvsr", "video_codec": "av1"}))
    ));
    // Live ×2 streams to the system encoder and can keep its finished part (bug hunt V9),
    // also from an odd-sized source, since its output is always twice the size.
    for codec in ["auto", "h264", "hevc", "prores"] {
        assert!(
            job_can_keep_partial(
                &state,
                &request(json!({"model_kind": "live_ane", "video_codec": codec}))
            ),
            "{codec}"
        );
    }
    assert!(job_can_keep_partial(
        &state,
        &request(json!({"model_kind": "live_ane", "video_path": "/odd.mp4"}))
    ));
    assert!(!job_can_keep_partial(
        &state,
        &request(json!({"model_kind": "live_ane", "video_codec": "hevc", "start_frame": 10}))
    ));
    assert!(!job_can_keep_partial(
        &state,
        &request(json!({"video_bit_depth": 10}))
    ));
    assert!(!job_can_keep_partial(
        &state,
        &request(json!({"start_frame": 10}))
    ));
    assert!(!job_can_keep_partial(
        &state,
        &request(json!({"end_frame": 100}))
    ));
    assert!(!job_can_keep_partial(
        &state,
        &request(json!({"video_path": "/odd.mp4", "output_scale": 1}))
    ));
    assert!(job_can_keep_partial(
        &state,
        &request(json!({"video_path": "/odd.mp4", "output_scale": 2}))
    ));
    // MKV and HDR-preserving exports resolve "auto" to bundled AV1, which keeps partial even
    // when trimmed or 10-bit.
    assert!(job_can_keep_partial(
        &state,
        &request(json!({"container": "mkv", "video_bit_depth": 10, "start_frame": 10}))
    ));
    assert!(job_can_keep_partial(
        &state,
        &request(json!({"hdr_mode": "preserve", "video_bit_depth": 10, "start_frame": 10}))
    ));
    assert!(job_can_keep_partial(
        &state,
        &request(json!({
            "stages": [{"step": "sdr_to_hdr", "params": {"format": "pq", "strength": 0.5}}],
            "video_bit_depth": 10,
            "start_frame": 10
        }))
    ));

    // Without system codecs (Windows/Linux): "auto" resolves to bundled AV1 for MP4/MKV,
    // and to HEVC (unavailable without system codecs) for MOV.
    lock(&state.capabilities).unwrap().media = json!({});
    assert!(job_can_keep_partial(
        &state,
        &request(json!({
            "video_bit_depth": 10,
            "start_frame": 10,
            "video_path": "/odd.mp4",
            "output_scale": 1
        }))
    ));
    assert!(!job_can_keep_partial(
        &state,
        &request(json!({"container": "mov"}))
    ));
}

#[test]
fn truncated_video_completion_records_real_duration_and_notes() {
    let directory = tempfile::tempdir().unwrap();
    let state = batch_state(directory.path());
    let output = directory.path().join("truncated_out.mp4");
    std::fs::write(&output, b"video").unwrap();
    let request = json!({
        "type": "video_job_request",
        "data": {
            "video_path": "/truncated.mp4",
            "output_video_path": output.to_string_lossy(),
            "video_codec": "h264",
            "container": "mp4",
            "output_scale": 1
        }
    });
    {
        let db = lock(&state.database).unwrap();
        db.insert_media("trunc", "/truncated.mp4", "truncated.mp4", "video")
            .unwrap();
        db.update_media_probe(
            "/truncated.mp4",
            "video",
            320,
            180,
            300,
            25.0,
            12.0,
            "",
            "",
            "",
            true,
            "progressive",
        )
        .unwrap();
        db.insert_job("j-trunc", "trunc", &request.to_string())
            .unwrap();
    }
    let note = "Source video ended early after 6.4 s of 12 s; the file may be damaged.";
    apply_worker_envelope(
        &state,
        &envelope(
            "video_job_completed",
            json!({
                "job_id": "j-trunc",
                "output_path": output.to_string_lossy(),
                "frames_processed": 155,
                "elapsed_seconds": 1.2,
                "inference_seconds": 1.0,
                "partial": false,
                "kept_seconds": 0.0,
                "kept_frames": 0,
                "output_duration_seconds": 6.4,
                "notes": note
            }),
        ),
    )
    .unwrap();

    let runtime = lock(&state.runtime).unwrap();
    assert_eq!(runtime.status_title, "Complete");
    assert_eq!(runtime.status_detail, note);
    drop(runtime);

    let results = lock(&state.database)
        .unwrap()
        .list_media_results("trunc", 10, None)
        .unwrap();
    assert_eq!(results.results.len(), 1);
    let item = &results.results[0];
    assert!(!item.partial);
    assert!((item.output_duration_seconds - 6.4).abs() < 1e-6);
    assert_eq!(item.notes, note);
}

#[test]
fn a_kept_part_is_named_in_frames_below_a_second_and_in_tiles_for_a_photo() {
    assert_eq!(
        stopped_title(&json!({"kept_seconds": 0.074, "kept_frames": 2})),
        "Stopped, kept 2 frames"
    );
    assert_eq!(
        stopped_title(&json!({"kept_seconds": 75.4, "kept_frames": 1885})),
        "Stopped, kept 1:15"
    );
    assert_eq!(
        stopped_title(&json!({"finished_tiles": [[0, 0, 8, 8], [8, 0, 8, 8]], "total_tiles": 6})),
        "Stopped, kept 2 of 6 tiles"
    );
    assert_eq!(
        partial_record(&json!({"kept_seconds": 0.074, "kept_frames": 2})),
        json!({"kept_seconds": 0.074, "kept_frames": 2})
    );
    // A photo stopped after its main model keeps all of it, without the steps after it.
    let whole = json!({"partial": true, "finished_tiles": [], "total_tiles": 0});
    assert_eq!(stopped_title(&whole), "Stopped, kept the finished part");
    assert_eq!(
        partial_record(&whole),
        json!({"finished_tiles": [], "total_tiles": 0, "steps_left": true})
    );
}

#[test]
fn stay_awake_tracks_job_and_benchmark_envelopes() {
    let directory = tempfile::tempdir().unwrap();
    let state =
        Arc::new(AppState::from_paths(crate::paths::AppPaths::under(directory.path())).unwrap());
    assert!(!state.stay_awake.is_held());

    {
        let database = lock(&state.database).unwrap();
        database
            .insert_media("m1", "/in/a.png", "a.png", "image")
            .unwrap();
        database
            .insert_media("m2", "/in/b.png", "b.png", "image")
            .unwrap();
        database
            .insert_job(
                "j1",
                "m1",
                r#"{"type":"job_request","data":{"output_path":"/out/a.png"}}"#,
            )
            .unwrap();
        database
            .insert_job(
                "j2",
                "m2",
                r#"{"type":"job_request","data":{"output_path":"/out/b.png"}}"#,
            )
            .unwrap();
    }
    lock(&state.runtime).unwrap().begin_active_job("j1".into());
    assert!(accept_envelope(&state, &envelope("job_started", json!({"job_id": "j1"})),).unwrap());
    assert!(state.stay_awake.is_held());

    assert!(accept_envelope(
        &state,
        &envelope(
            "job_completed",
            json!({"job_id": "j1", "output_path": "/out/a.png"}),
        ),
    )
    .unwrap());
    // j2 is still queued, so stay_awake remains held.
    assert!(state.stay_awake.is_held());

    lock(&state.runtime).unwrap().begin_active_job("j2".into());
    assert!(accept_envelope(
        &state,
        &envelope(
            "job_completed",
            json!({"job_id": "j2", "output_path": "/out/b.png"}),
        ),
    )
    .unwrap());
    assert!(!state.stay_awake.is_held());

    // Benchmarks have no database job row; runtime.active_job_id drives stay_awake.
    lock(&state.runtime)
        .unwrap()
        .begin_active_job("bench-1".into());
    assert!(accept_envelope(
        &state,
        &envelope(
            "benchmark_started",
            json!({"job_id": "bench-1", "measured_frame_count": 4, "warmup_count": 1}),
        ),
    )
    .unwrap());
    assert!(state.stay_awake.is_held());

    assert!(accept_envelope(
        &state,
        &envelope("benchmark_cancelled", json!({"job_id": "bench-1"})),
    )
    .unwrap());
    assert!(!state.stay_awake.is_held());
}

#[test]
fn snapshot_size_with_50_media_items_does_not_grow_with_preview_bytes() {
    use base64::Engine;

    let build_snapshot_size = |raw_bytes_per_item: usize| -> usize {
        let dir = tempfile::tempdir().unwrap();
        let state =
            Arc::new(AppState::from_paths(crate::paths::AppPaths::under(dir.path())).unwrap());
        let db = lock(&state.database).unwrap();
        for index in 0..50 {
            let path = format!("/photos/item-{index:02}.jpg");
            db.insert_media(
                &format!("m{index}"),
                &path,
                &format!("item-{index:02}.jpg"),
                "image",
            )
            .unwrap();
        }
        drop(db);
        for index in 0..50 {
            let mut payload = vec![0u8; raw_bytes_per_item];
            payload[0] = index as u8;
            let encoded = base64::engine::general_purpose::STANDARD.encode(&payload);
            apply_worker_envelope(
                &state,
                &envelope(
                    "media_info",
                    json!({
                        "media_path": format!("/photos/item-{index:02}.jpg"),
                        "media_kind": "image",
                        "width": 1600,
                        "height": 1067,
                        "frame_count": 1,
                        "fps": 0.0,
                        "duration_seconds": 0.0,
                        "jpeg_base64": encoded,
                        "hdr_format": "",
                        "audio_warning": "",
                        "has_audio": true,
                    }),
                ),
            )
            .unwrap();
        }
        let snapshot = state.snapshot().unwrap();
        for item in &snapshot.media {
            assert!(
                !item.preview_data_url.starts_with("data:"),
                "expected file-backed preview URL, got {}",
                &item.preview_data_url[..item.preview_data_url.len().min(32)]
            );
        }
        serde_json::to_vec(&snapshot).unwrap().len()
    };

    let small_size = build_snapshot_size(64);
    let large_size = build_snapshot_size(32 * 1024);
    assert_eq!(
        small_size, large_size,
        "snapshot size must not grow with preview JPEG byte size"
    );
}

#[test]
fn snapshot_size_with_region_crops_does_not_grow_with_png_bytes() {
    use base64::Engine;
    let _ = crate::gpu_notice::engine_recommendation();

    let build_snapshot_size = |raw_bytes: usize| -> usize {
        let dir = tempfile::tempdir().unwrap();
        let dir_root = std::fs::canonicalize(dir.path()).unwrap();
        let state =
            Arc::new(AppState::from_paths(crate::paths::AppPaths::under(&dir_root)).unwrap());
        let src = dir_root.join("photo.png");
        let out = dir_root.join("out.png");
        std::fs::write(&src, b"photo").unwrap();
        std::fs::write(&out, b"out").unwrap();
        {
            let db = lock(&state.database).unwrap();
            db.insert_media("m1", src.to_str().unwrap(), "photo.png", "image")
                .unwrap();
            db.update_media_probe(
                src.to_str().unwrap(),
                "image",
                1600,
                1200,
                1,
                0.0,
                0.0,
                "asset://localhost/thumb.jpg",
                "",
                "",
                false,
                "",
            )
            .unwrap();
            db.insert_job("j1", "m1", "{}").unwrap();
            db.finish_job("j1", "completed", out.to_str().unwrap(), "")
                .unwrap();
        }
        let region = crate::compare::Region {
            x: 10,
            y: 10,
            width: 100,
            height: 100,
            target_width: 200,
            target_height: 200,
        };
        let mut payload = vec![0u8; raw_bytes];
        payload[0..4].copy_from_slice(b"\x89PNG");
        let encoded = base64::engine::general_purpose::STANDARD.encode(&payload);

        let (pair_requests, compare_requests) = {
            let db = lock(&state.database).unwrap();
            let mut runtime = lock(&state.runtime).unwrap();
            runtime.comparison_pair = crate::types::ComparisonPair {
                media_id: "m1".into(),
                generation: 1,
                showing: crate::types::ComparisonSlot {
                    target_id: "j1".into(),
                    output_path: out.to_string_lossy().into_owned(),
                    preview_data_url: "asset://localhost/showing.jpg".into(),
                    width: 1600,
                    height: 1200,
                    preview_width: 800,
                    preview_height: 600,
                    ..Default::default()
                },
                ..Default::default()
            };
            let crate::types::RuntimeStatus {
                comparison_pair,
                preview_original,
                last_steps,
                ..
            } = &mut *runtime;
            let pair_requests = crate::compare::plan_pair_regions(
                &db,
                last_steps.as_ref(),
                comparison_pair,
                preview_original,
                "m1",
                1,
                &crate::compare::PairRegions {
                    original: Some(region),
                    showing: Some(region),
                    against: None,
                },
            )
            .unwrap();

            let preview_reqs = crate::compare::plan(
                &db,
                &mut runtime.compare,
                &[crate::compare::ComparePick::Original {
                    media_id: "m1".into(),
                }],
            )
            .unwrap();
            let mut preview_ans = preview_reqs[0]["data"].clone();
            preview_ans["jpeg_base64"] =
                json!(base64::engine::general_purpose::STANDARD.encode(b"\xff\xd8slot"));
            preview_ans["width"] = json!(1600);
            preview_ans["height"] = json!(1200);
            crate::compare::apply(
                &db,
                &mut runtime.compare,
                &state.paths.preview_root,
                &preview_ans,
                false,
            )
            .unwrap();
            let compare_requests =
                crate::compare::plan_regions(&db, &mut runtime.compare, &[Some(region)]).unwrap();
            (pair_requests, compare_requests)
        };

        for mut req in pair_requests.into_iter().chain(compare_requests) {
            req["data"]["png_base64"] = json!(encoded);
            apply_worker_envelope(&state, &envelope("region_ready", req["data"].clone())).unwrap();
        }

        let snapshot = state.snapshot().unwrap();
        let urls = [
            snapshot
                .runtime
                .preview_original
                .region
                .as_ref()
                .unwrap()
                .data_url
                .as_str(),
            snapshot
                .runtime
                .comparison_pair
                .showing
                .region
                .as_ref()
                .unwrap()
                .data_url
                .as_str(),
            snapshot.runtime.compare.slots[0]
                .region
                .as_ref()
                .unwrap()
                .data_url
                .as_str(),
        ];
        for url in urls {
            assert!(
                !url.starts_with("data:"),
                "expected file-backed region URL, got {}",
                &url[..url.len().min(32)]
            );
            let path = crate::preview_cache::confined_preview_path(&state.paths.preview_root, url)
                .expect("region URL must resolve inside preview_root");
            assert_eq!(std::fs::read(path).unwrap(), payload);
        }
        serde_json::to_vec(&snapshot).unwrap().len()
    };

    let small_size = build_snapshot_size(64);
    let large_size = build_snapshot_size(32 * 1024);
    assert_eq!(
        small_size, large_size,
        "snapshot size must not grow with region PNG byte size"
    );
}

#[test]
fn media_info_stores_the_field_order() {
    let dir = tempfile::tempdir().unwrap();
    let state = Arc::new(AppState::from_paths(crate::paths::AppPaths::under(dir.path())).unwrap());
    for (name, order) in [("tff.mp4", Some("tff")), ("none.mp4", None)] {
        let path = format!("/clips/{name}");
        lock(&state.database)
            .unwrap()
            .insert_media(name, &path, name, "video")
            .unwrap();
        let mut data = json!({
            "media_path": path,
            "media_kind": "video",
            "width": 720,
            "height": 576,
            "frame_count": 100,
            "fps": 25.0,
            "duration_seconds": 4.0,
            "jpeg_base64": "",
        });
        if let Some(order) = order {
            data["field_order"] = json!(order);
        }
        apply_worker_envelope(&state, &envelope("media_info", data)).unwrap();
    }
    let media = state.snapshot().unwrap().media;
    let order_of = |name: &str| {
        media
            .iter()
            .find(|item| item.name == name)
            .unwrap()
            .field_order
            .clone()
    };
    assert_eq!(order_of("tff.mp4"), "tff");
    assert_eq!(order_of("none.mp4"), "");
}

#[test]
fn old_data_urls_remain_accepted_until_replaced_by_file_url() {
    use base64::Engine;

    let dir = tempfile::tempdir().unwrap();
    let state = Arc::new(AppState::from_paths(crate::paths::AppPaths::under(dir.path())).unwrap());
    let path = "/photos/legacy.jpg";
    {
        let db = lock(&state.database).unwrap();
        db.insert_media("legacy", path, "legacy.jpg", "image")
            .unwrap();
        db.update_media_probe(
            path,
            "image",
            800,
            600,
            1,
            0.0,
            0.0,
            "data:image/jpeg;base64,bGVnYWN5",
            "",
            "",
            true,
            "",
        )
        .unwrap();
    }
    assert_eq!(
        state.snapshot().unwrap().media[0].preview_data_url,
        "data:image/jpeg;base64,bGVnYWN5"
    );

    let encoded = base64::engine::general_purpose::STANDARD.encode(b"fresh-jpeg-bytes");
    apply_worker_envelope(
        &state,
        &envelope(
            "media_info",
            json!({
                "media_path": path,
                "media_kind": "image",
                "width": 800,
                "height": 600,
                "frame_count": 1,
                "fps": 0.0,
                "duration_seconds": 0.0,
                "jpeg_base64": encoded,
                "hdr_format": "",
                "audio_warning": "",
                "has_audio": true,
            }),
        ),
    )
    .unwrap();
    let updated = state.snapshot().unwrap().media[0].preview_data_url.clone();
    assert!(!updated.starts_with("data:"));
    assert!(!updated.is_empty());
}

#[test]
fn preview_files_are_cleaned_on_remove_clear_results_clear_media_and_startup_sweep() {
    use base64::Engine;

    let dir = tempfile::tempdir().unwrap();
    let paths = crate::paths::AppPaths::under(dir.path());
    let state = Arc::new(AppState::from_paths(paths.clone()).unwrap());

    let shared_bytes = b"shared-thumbnail-bytes";
    let unique_bytes = b"unique-thumbnail-bytes";
    let result_bytes = b"completed-result-bytes";

    {
        let db = lock(&state.database).unwrap();
        db.insert_media("m1", "/photos/1.jpg", "1.jpg", "image")
            .unwrap();
        db.insert_media("m2", "/photos/2.jpg", "2.jpg", "image")
            .unwrap();
        db.insert_media("m3", "/photos/3.jpg", "3.jpg", "image")
            .unwrap();
    }

    for (path, bytes) in [
        ("/photos/1.jpg", shared_bytes.as_slice()),
        ("/photos/2.jpg", shared_bytes.as_slice()),
        ("/photos/3.jpg", unique_bytes.as_slice()),
    ] {
        apply_worker_envelope(
            &state,
            &envelope(
                "media_info",
                json!({
                    "media_path": path,
                    "media_kind": "image",
                    "width": 100,
                    "height": 100,
                    "frame_count": 1,
                    "fps": 0.0,
                    "duration_seconds": 0.0,
                    "jpeg_base64": base64::engine::general_purpose::STANDARD.encode(bytes),
                }),
            ),
        )
        .unwrap();
    }

    let snap = state.snapshot().unwrap();
    let shared_file = crate::preview_cache::confined_preview_path(
        &paths.preview_root,
        &snap.media[0].preview_data_url,
    )
    .unwrap();
    let unique_file = crate::preview_cache::confined_preview_path(
        &paths.preview_root,
        &snap.media[2].preview_data_url,
    )
    .unwrap();
    assert!(shared_file.is_file());
    assert!(unique_file.is_file());
    assert_eq!(
        snap.media[0].preview_data_url,
        snap.media[1].preview_data_url
    );

    // Removing m1 keeps shared_file because m2 still references it.
    crate::commands::remove_media_checked(&state, "m1").unwrap();
    assert!(shared_file.is_file());

    // Removing m3 deletes unique_file because nothing else references it.
    crate::commands::remove_media_checked(&state, "m3").unwrap();
    assert!(!unique_file.exists());

    // Simulate a completed result preview; clear_results deletes the result preview
    // while keeping m2's input thumbnail.
    {
        let db = lock(&state.database).unwrap();
        db.insert_job("job-2", "m2", "{}").unwrap();
        db.finish_job("job-2", "completed", "/out/2.png", "")
            .unwrap();
    }
    {
        let mut runtime = lock(&state.runtime).unwrap();
        runtime.last_output_path = "/out/2.png".into();
        runtime.comparison_media_id = "m2".into();
        runtime.comparison_output_path = "/out/2.png".into();
    }
    apply_worker_envelope(
        &state,
        &envelope(
            "preview_ready",
            json!({
                "image_path": "/out/2.png",
                "jpeg_base64": base64::engine::general_purpose::STANDARD.encode(result_bytes),
            }),
        ),
    )
    .unwrap();
    let result_url = lock(&state.runtime)
        .unwrap()
        .result_preview_data_url
        .clone();
    let result_file =
        crate::preview_cache::confined_preview_path(&paths.preview_root, &result_url).unwrap();
    assert!(result_file.is_file());

    crate::commands::clear_results_checked(&state).unwrap();
    assert!(!result_file.exists());
    assert!(shared_file.is_file());

    // Write an unreferenced orphan file and an old legacy data: URL row, then restart AppState.
    let orphan_url = crate::preview_cache::save_jpeg_bytes(&paths.preview_root, b"orphan").unwrap();
    let orphan =
        crate::preview_cache::confined_preview_path(&paths.preview_root, &orphan_url).unwrap();
    {
        let db = lock(&state.database).unwrap();
        db.insert_media("m4", "/photos/4.jpg", "4.jpg", "image")
            .unwrap();
        db.update_media_probe(
            "/photos/4.jpg",
            "image",
            10,
            10,
            1,
            0.0,
            0.0,
            "data:image/jpeg;base64,bGVnYWN5",
            "",
            "",
            true,
            "",
        )
        .unwrap();
    }
    drop(state);

    let restarted = Arc::new(AppState::from_paths(paths.clone()).unwrap());
    assert!(
        !orphan.exists(),
        "startup sweep must remove unreferenced file"
    );
    assert!(
        shared_file.is_file(),
        "startup sweep must keep referenced file"
    );
    assert_eq!(
        restarted
            .snapshot()
            .unwrap()
            .media
            .iter()
            .find(|m| m.id == "m4")
            .unwrap()
            .preview_data_url,
        "data:image/jpeg;base64,bGVnYWN5"
    );

    crate::commands::clear_media_checked(&restarted).unwrap();
    assert!(!shared_file.exists());
}

fn ready_for_pipelined_batches(state: &AppState) {
    *lock(&state.engine).unwrap() = Some(
        serde_json::from_value(json!({
            "protocol_version": 1,
            "minimum_protocol_version": 1,
            "engine_id": "e",
            "engine_version": "1",
            "features": ["image", "image_batch_v1", "image_batch_pipelined"],
            "model_formats": [],
            "video_engines": []
        }))
        .unwrap(),
    );
    lock(&state.runtime).unwrap().worker = "ready".into();
    grant_fixtures(state);
}

#[test]
fn pipelined_engine_batches_every_architecture_and_device_even_off_macos() {
    let cases: [(&str, bool, &str, bool); 4] = [
        ("cpu", false, "/models/hat.pth", false),
        ("cuda:0", false, "/models/realplksr.pth", true),
        ("mps", false, "/models/hat.pth", false),
        ("mps", true, "/models/custom_checkpoint.safetensors", false),
    ];
    for (device, neural_engine, model_path, platform) in cases {
        let directory = tempfile::tempdir().unwrap();
        let state = batch_state(directory.path());
        {
            let db = lock(&state.database).unwrap();
            db.cancel_queued_jobs().unwrap();
            for id in ["p1", "p2"] {
                let mut job = photo_job(id);
                job["data"]["device"] = json!(device);
                job["data"]["neural_engine"] = json!(neural_engine);
                job["data"]["model_path"] = json!(fixture(model_path));
                job["data"]["stages"] = json!([{
                    "kind": "upscale",
                    "model_id": "custom",
                    "model_path": fixture(model_path)
                }]);
                job["data"]["output_path"] =
                    json!(directory.path().join("out").join(format!("{id}.png")));
                db.insert_media(id, &fixture(&format!("/in/{id}.png")), id, "image")
                    .unwrap();
                db.insert_job(id, id, &job.to_string()).unwrap();
            }
        }
        ready_for_pipelined_batches(&state);
        let (sender, receiver) = mpsc::channel();
        *lock(&state.worker.sender).unwrap() = Some(sender);

        assert!(begin_dispatch(&state, platform).unwrap());
        let sent: Value = serde_json::from_str(&receiver.try_recv().unwrap()).unwrap();
        assert_eq!(sent["type"], "image_batch_request", "{device}/{model_path}");
        assert_eq!(
            lock(&state.runtime).unwrap().active_batch_job_ids,
            ["p1", "p2"]
        );
        lock(&state.worker.cancellation).unwrap().finish().unwrap();
    }
}

#[test]
fn without_pipelined_feature_non_coreml_jobs_still_dispatch_one_by_one() {
    for (device, neural_engine, model_path, platform) in [
        ("cpu", false, "/models/span.pth", true),
        ("mps", false, "/models/span.pth", true),
        ("mps", true, "/models/hat.pth", true),
        ("mps", true, "/models/span.pth", false),
    ] {
        let directory = tempfile::tempdir().unwrap();
        let state = batch_state(directory.path());
        {
            let db = lock(&state.database).unwrap();
            db.cancel_queued_jobs().unwrap();
            for id in ["s1", "s2"] {
                let mut job = photo_job(id);
                job["data"]["device"] = json!(device);
                job["data"]["neural_engine"] = json!(neural_engine);
                job["data"]["model_path"] = json!(fixture(model_path));
                job["data"]["stages"] = json!([{
                    "kind": "upscale",
                    "model_id": "m",
                    "model_path": fixture(model_path)
                }]);
                job["data"]["output_path"] =
                    json!(directory.path().join("out").join(format!("{id}.png")));
                db.insert_media(id, &fixture(&format!("/in/{id}.png")), id, "image")
                    .unwrap();
                db.insert_job(id, id, &job.to_string()).unwrap();
            }
        }
        ready_for_batches(&state);
        let (sender, receiver) = mpsc::channel();
        *lock(&state.worker.sender).unwrap() = Some(sender);

        assert!(begin_dispatch(&state, platform).unwrap());
        let sent: Value = serde_json::from_str(&receiver.try_recv().unwrap()).unwrap();
        assert_eq!(sent["type"], "job_request", "{device}/{model_path}");
        assert!(lock(&state.runtime)
            .unwrap()
            .active_batch_job_ids
            .is_empty());
        lock(&state.worker.cancellation).unwrap().finish().unwrap();
    }
}

#[test]
fn pipelined_batch_respects_recipe_boundaries_and_max_batch_photos() {
    let directory = tempfile::tempdir().unwrap();
    let state = batch_state(directory.path());
    {
        let db = lock(&state.database).unwrap();
        db.cancel_queued_jobs().unwrap();
        let mut diff_halo = photo_job("diff");
        diff_halo["data"]["device"] = json!("cpu");
        diff_halo["data"]["model_path"] = json!(fixture("/models/hat.pth"));
        diff_halo["data"]["stages"] = json!([{"kind": "upscale", "model_id": "hat", "model_path": fixture("/models/hat.pth")}]);
        diff_halo["data"]["halo"] = json!(32);
        diff_halo["data"]["output_path"] = json!(directory.path().join("out").join("diff.png"));

        for index in 0..MAX_BATCH_PHOTOS + 5 {
            let id = format!("q{index}");
            let mut job = photo_job(&id);
            job["data"]["device"] = json!("cpu");
            job["data"]["model_path"] = json!(fixture("/models/hat.pth"));
            job["data"]["stages"] = json!([{"kind": "upscale", "model_id": "hat", "model_path": fixture("/models/hat.pth")}]);
            job["data"]["output_path"] =
                json!(directory.path().join("out").join(format!("{id}.png")));
            db.insert_media(&id, &fixture(&format!("/in/{id}.png")), &id, "image")
                .unwrap();
            if index == 2 {
                db.insert_media("diff", &fixture("/in/diff.png"), "diff", "image")
                    .unwrap();
                db.insert_job("diff", "diff", &diff_halo.to_string())
                    .unwrap();
            }
            db.insert_job(&id, &id, &job.to_string()).unwrap();
        }
    }
    ready_for_pipelined_batches(&state);
    let (sender, receiver) = mpsc::channel();
    *lock(&state.worker.sender).unwrap() = Some(sender);
    assert!(begin_dispatch(&state, false).unwrap());
    let sent: Value = serde_json::from_str(&receiver.try_recv().unwrap()).unwrap();
    assert_eq!(sent["type"], "image_batch_request");
    // Stops before "diff", never reaching past it.
    let ids: Vec<String> = sent["data"]["jobs"]
        .as_array()
        .unwrap()
        .iter()
        .map(|job| string(job, "job_id"))
        .collect();
    assert_eq!(ids, ["q0", "q1"]);
    lock(&state.worker.cancellation).unwrap().finish().unwrap();

    // Face restoration and multi-stage recipes still dispatch one by one.
    for (field, value) in [
        ("face_model_path", json!("/models/face.pth")),
        (
            "stages",
            json!([{"kind": "restore", "model_path": "/r.pth"}, {"kind": "upscale", "model_path": "/models/hat.pth"}]),
        ),
    ] {
        let mut first = photo_job("f1");
        first["data"]["device"] = json!("cpu");
        first["data"][field] = value.clone();
        let mut second = photo_job("f2");
        second["data"]["device"] = json!("cpu");
        second["data"][field] = value;
        let (ids, message) = next_dispatch_for(
            &pending(&[first.clone(), second]),
            BatchPolicy::Pipelined,
            |p| !p.is_empty(),
        )
        .unwrap()
        .unwrap();
        assert_eq!(ids, ["f1"]);
        assert_eq!(message, first);
    }
}

#[test]
fn cancelling_a_pipelined_batch_while_an_earlier_photo_saves_settles_every_member() {
    let directory = tempfile::tempdir().unwrap();
    let state = batch_state(directory.path());
    {
        let db = lock(&state.database).unwrap();
        db.cancel_queued_jobs().unwrap();
        for id in ["ca", "cb", "cc"] {
            let mut job = photo_job(id);
            job["data"]["device"] = json!("cpu");
            job["data"]["model_path"] = json!(fixture("/models/hat.pth"));
            job["data"]["stages"] = json!([{"kind": "upscale", "model_id": "hat", "model_path": fixture("/models/hat.pth")}]);
            job["data"]["output_path"] =
                json!(directory.path().join("out").join(format!("{id}.png")));
            db.insert_media(id, &fixture(&format!("/in/{id}.png")), id, "image")
                .unwrap();
            db.insert_job(id, id, &job.to_string()).unwrap();
        }
    }
    ready_for_pipelined_batches(&state);
    let (sender, receiver) = mpsc::channel();
    *lock(&state.worker.sender).unwrap() = Some(sender);

    assert!(begin_dispatch(&state, false).unwrap());
    let sent: Value = serde_json::from_str(&receiver.try_recv().unwrap()).unwrap();
    let scratch_dirs: Vec<PathBuf> = sent["data"]["jobs"]
        .as_array()
        .unwrap()
        .iter()
        .map(|job| PathBuf::from(job["scratch_directory"].as_str().unwrap()))
        .collect();
    assert!(scratch_dirs.iter().all(|p| p.is_dir()));

    // Photo ca starts, hands off to saver, and photo cb starts while ca is saving.
    apply_worker_envelope(&state, &envelope("job_started", json!({"job_id": "ca"}))).unwrap();
    apply_worker_envelope(&state, &envelope("job_started", json!({"job_id": "cb"}))).unwrap();
    assert_eq!(lock(&state.runtime).unwrap().active_job_id, "cb");

    // User cancels with keep_partial=true while ca is saving, cb is running, and cc has not started.
    crate::commands::cancel_jobs_checked(&state, true).unwrap();
    let cancel_msg: Value = serde_json::from_str(&receiver.try_recv().unwrap()).unwrap();
    assert_eq!(cancel_msg["type"], "cancel_request");
    assert_eq!(cancel_msg["data"]["job_id"], "cb");
    assert_eq!(cancel_msg["data"]["keep_partial"], true);

    let out_ca = directory
        .path()
        .join("out")
        .join("ca.png")
        .to_string_lossy()
        .into_owned();
    assert!(accept_envelope(
        &state,
        &envelope(
            "job_completed",
            json!({"job_id": "ca", "output_path": out_ca})
        )
    )
    .unwrap());
    lock(&state.worker.cancellation)
        .unwrap()
        .finish_member("ca")
        .unwrap();
    assert!(!scratch_dirs[0].exists());

    assert!(accept_envelope(&state, &envelope("job_cancelled", json!({"job_id": "cb"}))).unwrap());
    lock(&state.worker.cancellation)
        .unwrap()
        .finish_member("cb")
        .unwrap();
    assert!(!scratch_dirs[1].exists());

    // cc must also be accepted (not dropped as stale) so active_batch_job_ids and scratch clear.
    assert!(accept_envelope(&state, &envelope("job_cancelled", json!({"job_id": "cc"}))).unwrap());
    lock(&state.worker.cancellation)
        .unwrap()
        .finish_member("cc")
        .unwrap();
    assert!(!scratch_dirs[2].exists());

    let runtime = lock(&state.runtime).unwrap();
    assert!(runtime.active_job_id.is_empty());
    assert!(runtime.active_batch_job_ids.is_empty());
    assert_eq!(status(&state, "ca"), "completed");
    assert_eq!(status(&state, "cb"), "cancelled");
    assert_eq!(status(&state, "cc"), "cancelled");
}

#[test]
fn crash_recovery_requeues_saving_and_inferring_pipelined_batch_photos_alone() {
    let directory = tempfile::tempdir().unwrap();
    let state = batch_state(directory.path());
    let ids: Vec<String> = ["a", "b", "c"].map(String::from).to_vec();
    {
        let db = lock(&state.database).unwrap();
        db.set_job_status("a", "running").unwrap();
        db.set_job_status("b", "running").unwrap();
        settle_stopped_jobs(&db, &ids, &[], "The engine stopped.");
    }
    for id in ["a", "b", "c"] {
        assert_eq!(status(&state, id), "queued");
    }
    let window = lock(&state.database)
        .unwrap()
        .queued_job_window(MAX_BATCH_PHOTOS)
        .unwrap();
    // Both a (was saving) and b (was inferring) were marked run_alone; c remains batchable.
    let (sent_a, msg_a) = next_dispatch_for(&window, BatchPolicy::Pipelined, |p| !p.is_empty())
        .unwrap()
        .unwrap();
    assert_eq!(sent_a, ["a"]);
    assert_eq!(msg_a["type"], "job_request");
    let (sent_b, msg_b) =
        next_dispatch_for(&window[1..], BatchPolicy::Pipelined, |p| !p.is_empty())
            .unwrap()
            .unwrap();
    assert_eq!(sent_b, ["b"]);
    assert_eq!(msg_b["type"], "job_request");
}

#[test]
fn a_stop_lets_the_batch_photo_that_is_saving_finish_past_the_deadline() {
    let directory = tempfile::tempdir().unwrap();
    let state = batch_state(directory.path());
    ready_for_batches(&state);
    let (sender, receiver) = mpsc::channel();
    *lock(&state.worker.sender).unwrap() = Some(sender);
    assert!(begin_dispatch(&state, true).unwrap());
    let _ = receiver.try_recv().unwrap();
    // "a" is inferred and saving while "b" runs on screen; "c" has not started.
    accept_envelope(&state, &envelope("job_started", json!({"job_id": "a"}))).unwrap();
    accept_envelope(&state, &envelope("job_started", json!({"job_id": "b"}))).unwrap();
    crate::commands::cancel_jobs_checked(&state, false).unwrap();
    {
        let cancellation = lock(&state.worker.cancellation).unwrap();
        assert!(cancellation.is_cancelling("b"));
        assert!(cancellation.is_cancelling("c"));
        assert!(!cancellation.is_cancelling("a"));
    }
    for id in ["c", "b"] {
        accept_envelope(&state, &envelope("job_cancelled", json!({"job_id": id}))).unwrap();
        lock(&state.worker.cancellation)
            .unwrap()
            .finish_member(id)
            .unwrap();
    }
    // Saving a large photo can take longer than the stop's grace; the engine is not
    // restarted for it.
    let later = std::time::Instant::now() + crate::cancellation::CANCEL_GRACE * 2;
    assert!(!lock(&state.worker.cancellation).unwrap().expired(later));
    let output = directory.path().join("out").join("a.png");
    std::fs::write(&output, b"png").unwrap();
    assert!(accept_envelope(
        &state,
        &envelope(
            "job_completed",
            json!({"job_id": "a", "output_path": output})
        )
    )
    .unwrap());
    lock(&state.worker.cancellation)
        .unwrap()
        .finish_member("a")
        .unwrap();
    assert_eq!(status(&state, "a"), "completed");
    assert_eq!(status(&state, "b"), "cancelled");
    assert_eq!(status(&state, "c"), "cancelled");
    let runtime = lock(&state.runtime).unwrap().clone();
    assert!(runtime.active_job_id.is_empty());
    assert!(runtime.active_batch_job_ids.is_empty());
    assert_eq!(runtime.last_output_path, output.to_string_lossy());
}

#[test]
fn cancelling_a_running_batch_settles_its_unstarted_photos_and_frees_the_queue() {
    let directory = tempfile::tempdir().unwrap();
    let state = batch_state(directory.path());
    ready_for_batches(&state);
    let (sender, receiver) = mpsc::channel();
    *lock(&state.worker.sender).unwrap() = Some(sender);
    assert!(begin_dispatch(&state, true).unwrap());
    let _ = receiver.try_recv().unwrap();
    apply_worker_envelope(&state, &envelope("job_started", json!({"job_id": "a"}))).unwrap();
    crate::commands::cancel_jobs_checked(&state, false).unwrap();
    let cancel: Value = serde_json::from_str(&receiver.try_recv().unwrap()).unwrap();
    assert_eq!(cancel["data"]["job_id"], "a");
    // The engine ends every photo of the batch, the unstarted ones included.
    for id in ["a", "b", "c"] {
        assert!(
            accept_envelope(&state, &envelope("job_cancelled", json!({"job_id": id}))).unwrap(),
            "{id}"
        );
        lock(&state.worker.cancellation)
            .unwrap()
            .finish_member(id)
            .unwrap();
    }
    {
        let runtime = lock(&state.runtime).unwrap();
        assert!(runtime.active_job_id.is_empty());
        assert!(runtime.active_batch_job_ids.is_empty());
    }
    for id in ["a", "b", "c"] {
        assert_eq!(status(&state, id), "cancelled", "{id}");
    }
    {
        let db = lock(&state.database).unwrap();
        db.insert_media("d", &fixture("/in/d.png"), "d", "image")
            .unwrap();
        db.insert_job("d", "d", &photo_job("d").to_string())
            .unwrap();
    }
    assert!(begin_dispatch(&state, true).unwrap());
    lock(&state.worker.cancellation).unwrap().finish().unwrap();
}

#[test]
fn a_queue_stop_asks_the_engine_to_stop_the_whole_batch() {
    let directory = tempfile::tempdir().unwrap();
    let state = batch_state(directory.path());
    ready_for_batches(&state);
    let (sender, receiver) = mpsc::channel();
    *lock(&state.worker.sender).unwrap() = Some(sender);
    assert!(begin_dispatch(&state, true).unwrap());
    let _ = receiver.try_recv().unwrap();
    apply_worker_envelope(&state, &envelope("job_started", json!({"job_id": "a"}))).unwrap();
    crate::commands::cancel_jobs_checked(&state, false).unwrap();
    let cancel: Value = serde_json::from_str(&receiver.try_recv().unwrap()).unwrap();
    assert_eq!(cancel["data"]["job_id"], "a");
    assert_eq!(cancel["data"]["whole_batch"], true);
    assert!(protocol_validator().is_valid(&cancel));
    lock(&state.worker.cancellation).unwrap().finish().unwrap();
}

#[test]
fn stopping_the_batch_photo_on_screen_stops_only_that_photo() {
    let directory = tempfile::tempdir().unwrap();
    let state = batch_state(directory.path());
    ready_for_batches(&state);
    let (sender, receiver) = mpsc::channel();
    *lock(&state.worker.sender).unwrap() = Some(sender);
    assert!(begin_dispatch(&state, true).unwrap());
    let _ = receiver.try_recv().unwrap();
    apply_worker_envelope(&state, &envelope("job_started", json!({"job_id": "a"}))).unwrap();

    crate::commands::cancel_jobs_for_media_checked(&state, "a", false).unwrap();
    let cancel: Value = serde_json::from_str(&receiver.try_recv().unwrap()).unwrap();
    assert_eq!(cancel["data"]["job_id"], "a");
    assert!(cancel["data"].get("whole_batch").is_none());
    assert!(receiver.try_recv().is_err());
    {
        let cancellation = lock(&state.worker.cancellation).unwrap();
        assert!(cancellation.is_cancelling("a"));
        assert!(!cancellation.is_cancelling("b") && !cancellation.is_cancelling("c"));
    }
    assert_eq!(status(&state, "b"), "queued");
    assert_eq!(status(&state, "c"), "queued");

    // The engine ends "a" and goes on with the others.
    apply_worker_envelope(&state, &envelope("job_cancelled", json!({"job_id": "a"}))).unwrap();
    lock(&state.worker.cancellation)
        .unwrap()
        .finish_member("a")
        .unwrap();
    for id in ["b", "c"] {
        apply_worker_envelope(&state, &envelope("job_started", json!({"job_id": id}))).unwrap();
        let output = directory.path().join("out").join(format!("{id}.png"));
        assert!(accept_envelope(
            &state,
            &envelope(
                "job_completed",
                json!({"job_id": id, "output_path": output})
            )
        )
        .unwrap());
        lock(&state.worker.cancellation)
            .unwrap()
            .finish_member(id)
            .unwrap();
    }
    assert_eq!(status(&state, "a"), "cancelled");
    assert_eq!(status(&state, "b"), "completed");
    assert_eq!(status(&state, "c"), "completed");
    let runtime = lock(&state.runtime).unwrap();
    assert!(runtime.active_job_id.is_empty());
    assert!(runtime.active_batch_job_ids.is_empty());
}

#[test]
fn stopping_a_batch_photo_that_has_not_started_lets_the_engine_end_it() {
    let directory = tempfile::tempdir().unwrap();
    let state = batch_state(directory.path());
    ready_for_batches(&state);
    let (sender, receiver) = mpsc::channel();
    *lock(&state.worker.sender).unwrap() = Some(sender);
    assert!(begin_dispatch(&state, true).unwrap());
    let _ = receiver.try_recv().unwrap();
    apply_worker_envelope(&state, &envelope("job_started", json!({"job_id": "a"}))).unwrap();

    // "b" waits in the batch the engine runs: the engine must hear of the stop, or it
    // runs "b" and the batch never ends.
    crate::commands::cancel_jobs_for_media_checked(&state, "b", false).unwrap();
    let cancel: Value = serde_json::from_str(&receiver.try_recv().unwrap()).unwrap();
    assert_eq!(cancel["type"], "cancel_request");
    assert_eq!(cancel["data"]["job_id"], "b");
    assert!(cancel["data"].get("whole_batch").is_none());
    assert_ne!(status(&state, "b"), "cancelled");
    {
        let cancellation = lock(&state.worker.cancellation).unwrap();
        assert!(!cancellation.is_cancelling("a"));
        // The engine ends "b" when it comes to it; "a" runs on meanwhile.
        let later = std::time::Instant::now() + crate::cancellation::CANCEL_GRACE * 2;
        assert!(!cancellation.expired(later));
    }

    assert!(accept_envelope(&state, &envelope("job_cancelled", json!({"job_id": "b"}))).unwrap());
    lock(&state.worker.cancellation)
        .unwrap()
        .finish_member("b")
        .unwrap();
    for id in ["a", "c"] {
        if id == "c" {
            apply_worker_envelope(&state, &envelope("job_started", json!({"job_id": id}))).unwrap();
        }
        let output = directory.path().join("out").join(format!("{id}.png"));
        assert!(accept_envelope(
            &state,
            &envelope(
                "job_completed",
                json!({"job_id": id, "output_path": output})
            )
        )
        .unwrap());
        lock(&state.worker.cancellation)
            .unwrap()
            .finish_member(id)
            .unwrap();
    }
    assert_eq!(status(&state, "a"), "completed");
    assert_eq!(status(&state, "b"), "cancelled");
    assert_eq!(status(&state, "c"), "completed");
    let runtime = lock(&state.runtime).unwrap();
    assert!(runtime.active_job_id.is_empty());
    assert!(runtime.active_batch_job_ids.is_empty());
}

#[test]
fn stopping_a_batch_photo_that_is_saving_lets_it_finish_past_the_deadline() {
    let directory = tempfile::tempdir().unwrap();
    let state = batch_state(directory.path());
    ready_for_batches(&state);
    let (sender, receiver) = mpsc::channel();
    *lock(&state.worker.sender).unwrap() = Some(sender);
    assert!(begin_dispatch(&state, true).unwrap());
    let _ = receiver.try_recv().unwrap();
    // "a" is finished and saving while "b" runs on screen.
    accept_envelope(&state, &envelope("job_started", json!({"job_id": "a"}))).unwrap();
    accept_envelope(&state, &envelope("job_started", json!({"job_id": "b"}))).unwrap();
    crate::commands::cancel_jobs_for_media_checked(&state, "a", false).unwrap();
    {
        let cancellation = lock(&state.worker.cancellation).unwrap();
        assert!(!cancellation.is_cancelling("a") && !cancellation.is_cancelling("b"));
        // Saving a large photo can take longer than the stop's grace; the engine, which
        // also runs "b", is not restarted for it.
        let later = std::time::Instant::now() + crate::cancellation::CANCEL_GRACE * 2;
        assert!(!cancellation.expired(later));
    }
    let output = directory.path().join("out").join("a.png");
    assert!(accept_envelope(
        &state,
        &envelope(
            "job_completed",
            json!({"job_id": "a", "output_path": output})
        )
    )
    .unwrap());
    lock(&state.worker.cancellation)
        .unwrap()
        .finish_member("a")
        .unwrap();
    assert_eq!(status(&state, "a"), "completed");
    assert_eq!(lock(&state.runtime).unwrap().active_job_id, "b");
    lock(&state.worker.cancellation).unwrap().finish().unwrap();
}

#[test]
fn stopping_one_photo_and_keeping_its_part_gets_the_saving_time() {
    let directory = tempfile::tempdir().unwrap();
    let state = batch_state(directory.path());
    ready_for_batches(&state);
    let (sender, receiver) = mpsc::channel();
    *lock(&state.worker.sender).unwrap() = Some(sender);
    assert!(begin_dispatch(&state, true).unwrap());
    let _ = receiver.try_recv().unwrap();
    accept_envelope(&state, &envelope("job_started", json!({"job_id": "a"}))).unwrap();
    assert_eq!(lock(&state.runtime).unwrap().can_keep_partial, Some(true));

    crate::commands::cancel_jobs_for_media_checked(&state, "a", true).unwrap();
    let cancel: Value = serde_json::from_str(&receiver.try_recv().unwrap()).unwrap();
    assert_eq!(cancel["data"]["keep_partial"], true);
    // Saving the kept part of a large photo takes longer than a plain stop.
    let later = std::time::Instant::now() + crate::cancellation::CANCEL_GRACE * 2;
    assert!(!lock(&state.worker.cancellation).unwrap().expired(later));
    lock(&state.worker.cancellation).unwrap().finish().unwrap();
}

#[test]
fn batch_preserves_keep_partial_across_job_started_handover_and_grants_finalizing_grace() {
    let directory = tempfile::tempdir().unwrap();
    let state = batch_state(directory.path());
    ready_for_batches(&state);
    let (sender, receiver) = mpsc::channel();
    *lock(&state.worker.sender).unwrap() = Some(sender);
    assert!(begin_dispatch(&state, true).unwrap());
    let _ = receiver.try_recv().unwrap();

    // First photo starts, then hands over to the second photo while still saving.
    accept_envelope(&state, &envelope("job_started", json!({"job_id": "a"}))).unwrap();
    accept_envelope(&state, &envelope("job_started", json!({"job_id": "b"}))).unwrap();
    {
        let runtime = lock(&state.runtime).unwrap();
        assert_eq!(runtime.active_job_id, "b");
        assert_eq!(runtime.can_keep_partial, Some(true));
    }

    crate::commands::cancel_jobs_checked(&state, true).unwrap();
    let cancel: Value = serde_json::from_str(&receiver.try_recv().unwrap()).unwrap();
    assert_eq!(cancel["type"], "cancel_request");
    assert_eq!(cancel["data"]["job_id"], "b");
    assert_eq!(cancel["data"]["keep_partial"], true);

    let later = std::time::Instant::now() + crate::cancellation::CANCEL_GRACE * 2;
    assert!(
        !lock(&state.worker.cancellation).unwrap().expired(later),
        "keep on the 2nd batch member must grant partial finalizing grace"
    );
    lock(&state.worker.cancellation).unwrap().finish().unwrap();
}

#[test]
fn batch_preserves_keep_partial_across_leave_batch_handover() {
    let directory = tempfile::tempdir().unwrap();
    let state = batch_state(directory.path());
    ready_for_batches(&state);
    let (sender, receiver) = mpsc::channel();
    *lock(&state.worker.sender).unwrap() = Some(sender);
    assert!(begin_dispatch(&state, true).unwrap());
    let _ = receiver.try_recv().unwrap();

    // First photo finishes before the second photo sends job_started (leave_batch handover).
    accept_envelope(&state, &envelope("job_started", json!({"job_id": "a"}))).unwrap();
    let out_a = directory.path().join("out").join("a.png");
    accept_envelope(
        &state,
        &envelope(
            "job_completed",
            json!({"job_id": "a", "output_path": out_a}),
        ),
    )
    .unwrap();
    lock(&state.worker.cancellation)
        .unwrap()
        .finish_member("a")
        .unwrap();
    {
        let runtime = lock(&state.runtime).unwrap();
        assert_eq!(runtime.active_job_id, "b");
        assert_eq!(runtime.can_keep_partial, Some(true));
    }

    accept_envelope(&state, &envelope("job_started", json!({"job_id": "b"}))).unwrap();
    {
        let runtime = lock(&state.runtime).unwrap();
        assert_eq!(runtime.active_job_id, "b");
        assert_eq!(runtime.can_keep_partial, Some(true));
    }

    crate::commands::cancel_jobs_checked(&state, true).unwrap();
    let later = std::time::Instant::now() + crate::cancellation::CANCEL_GRACE * 2;
    assert!(!lock(&state.worker.cancellation).unwrap().expired(later));
    lock(&state.worker.cancellation).unwrap().finish().unwrap();
}

#[test]
fn single_job_after_a_batch_does_not_inherit_the_batchs_keep_partial_flag() {
    let directory = tempfile::tempdir().unwrap();
    let state = batch_state(directory.path());
    ready_for_batches(&state);
    let (sender, receiver) = mpsc::channel();
    *lock(&state.worker.sender).unwrap() = Some(sender);
    assert!(begin_dispatch(&state, true).unwrap());
    let _ = receiver.try_recv().unwrap();

    for id in ["a", "b", "c"] {
        let out = directory.path().join("out").join(format!("{id}.png"));
        accept_envelope(&state, &envelope("job_started", json!({"job_id": id}))).unwrap();
        accept_envelope(
            &state,
            &envelope("job_completed", json!({"job_id": id, "output_path": out})),
        )
        .unwrap();
        lock(&state.worker.cancellation)
            .unwrap()
            .finish_member(id)
            .unwrap();
    }
    {
        let runtime = lock(&state.runtime).unwrap();
        assert!(runtime.active_job_id.is_empty());
        assert!(runtime.active_batch_job_ids.is_empty());
        assert_eq!(runtime.can_keep_partial, None);
    }

    // A non-keepable single job (face restoration) dispatched after the batch keeps its own false flag.
    {
        let db = lock(&state.database).unwrap();
        let mut faces = photo_job("d");
        faces["data"]["face_model_path"] = json!(fixture("/models/face.pth"));
        faces["data"]["output_path"] = json!(directory.path().join("out").join("d.png"));
        db.insert_media("d", &fixture("/in/d.png"), "d", "image")
            .unwrap();
        db.insert_job("d", "d", &faces.to_string()).unwrap();
    }
    assert!(begin_dispatch(&state, true).unwrap());
    let _ = receiver.try_recv().unwrap();
    accept_envelope(&state, &envelope("job_started", json!({"job_id": "d"}))).unwrap();
    assert_eq!(lock(&state.runtime).unwrap().can_keep_partial, Some(false));
    crate::commands::cancel_jobs_checked(&state, true).unwrap();
    let later = std::time::Instant::now() + crate::cancellation::CANCEL_GRACE * 2;
    assert!(lock(&state.worker.cancellation).unwrap().expired(later));
    lock(&state.worker.cancellation).unwrap().finish().unwrap();

    // Starting a new non-member job directly also clears any prior keep flag.
    {
        let mut runtime = lock(&state.runtime).unwrap();
        runtime.active_job_id = "x".into();
        runtime.active_batch_job_ids = vec!["x".into(), "y".into()];
        runtime.can_keep_partial = Some(true);
    }
    apply_worker_envelope(
        &state,
        &envelope("job_started", json!({"job_id": "single"})),
    )
    .unwrap();
    assert_eq!(lock(&state.runtime).unwrap().can_keep_partial, None);
}

// Steps: the running photo job's steps, their names and their pictures.

/// A photo job that removes JPEG blocks and noise, then upscales 4×.
fn three_step_job(id: &str, output: &std::path::Path) -> Value {
    json!({"type": "job_request", "data": {
        "job_id": id, "image_path": fixture(&format!("/in/{id}.png")),
        "output_path": output.join(format!("{id}.png")), "model_path": fixture("/models/quick.pth"),
        "device": "mps", "neural_engine": true, "precision": "fp32", "safe_memory": false,
        "output_format": "png", "jpeg_quality": 95, "preserve_metadata": true,
        "tile_size": 256, "halo": 16, "face_model_path": null, "output_scale": 4,
        "stages": [
            {"kind": "deblock", "role": "fix", "fix": "jpeg", "model_id": "fbcnn_color",
             "model_path": fixture("/models/fbcnn.pth")},
            {"kind": "restore", "role": "fix", "fix": "noise", "model_id": "denoise_realplksr_1x",
             "model_path": fixture("/models/denoise.pth")},
            {"kind": "upscale", "role": "primary", "model_id": "localsr_quick_x4_v1",
             "model_path": fixture("/models/quick.pth")}
        ]
    }})
}

/// Sends `job` to a ready engine that lists `features`; returns the state and what was sent.
fn dispatch_to_engine(
    directory: &std::path::Path,
    job: impl Fn(&std::path::Path) -> Value,
    features: &[&str],
) -> (Arc<AppState>, Value) {
    let state = Arc::new(AppState::from_paths(crate::paths::AppPaths::under(directory)).unwrap());
    let output = directory.join("out");
    std::fs::create_dir_all(&output).unwrap();
    let message = job(&output);
    let id = string(&message["data"], "job_id");
    {
        let db = lock(&state.database).unwrap();
        db.insert_media(&id, &fixture(&format!("/in/{id}.png")), &id, "image")
            .unwrap();
        db.insert_job(&id, &id, &message.to_string()).unwrap();
    }
    *lock(&state.engine).unwrap() = Some(
        serde_json::from_value(json!({"protocol_version": 1, "minimum_protocol_version": 1,
            "engine_id": "e", "engine_version": "1", "features": features,
            "model_formats": [], "video_engines": []}))
        .unwrap(),
    );
    lock(&state.runtime).unwrap().worker = "ready".into();
    grant_fixtures(&state);
    let (sender, receiver) = mpsc::channel();
    *lock(&state.worker.sender).unwrap() = Some(sender);
    assert!(begin_dispatch(&state, false).unwrap());
    let sent = serde_json::from_str(&receiver.try_recv().unwrap()).unwrap();
    (state, sent)
}

fn step_states(state: &AppState) -> Vec<String> {
    lock(&state.runtime)
        .unwrap()
        .job_steps
        .iter()
        .map(|step| step.state.clone())
        .collect()
}

fn protocol_validator() -> jsonschema::Validator {
    let schema: Value = serde_json::from_str(include_str!(
        "../../../../protocol/worker-protocol.schema.json"
    ))
    .unwrap();
    jsonschema::validator_for(&schema).unwrap()
}

#[test]
fn a_photo_job_of_several_steps_asks_an_engine_with_stage_results_for_their_pictures() {
    let directory = tempfile::tempdir().unwrap();
    let (state, sent) = dispatch_to_engine(
        directory.path(),
        |output| three_step_job("p", output),
        &["image", "stage_results"],
    );
    assert_eq!(sent["type"], "job_request");
    assert_eq!(
        sent["data"]["stage_picture_max_dimension"],
        json!(RESULT_PREVIEW_MAX_DIMENSION)
    );
    assert_eq!(RESULT_PREVIEW_MAX_DIMENSION, 2048);
    assert!(protocol_validator().is_valid(&sent), "{sent}");
    {
        let runtime = lock(&state.runtime).unwrap();
        let steps: Vec<_> = runtime
            .job_steps
            .iter()
            .map(|step| {
                (
                    step.kind.as_str(),
                    step.fix.as_str(),
                    step.model_id.as_str(),
                    step.state.as_str(),
                    step.preview_url.as_str(),
                    step.kept,
                )
            })
            .collect();
        assert_eq!(
            steps,
            [
                ("deblock", "jpeg", "fbcnn_color", "waiting", "", false),
                (
                    "restore",
                    "noise",
                    "denoise_realplksr_1x",
                    "waiting",
                    "",
                    false
                ),
                ("upscale", "", "localsr_quick_x4_v1", "waiting", "", false),
            ]
        );
        assert_eq!(runtime.job_step_names, ["JPEG", "Noise", "Upscale 4×"]);
        // The window reads the steps from the snapshot; the names stay in the host.
        let snapshot = serde_json::to_value(&*runtime).unwrap();
        assert_eq!(snapshot["job_steps"].as_array().unwrap().len(), 3);
        assert!(snapshot.get("job_step_names").is_none());
    }
    lock(&state.worker.cancellation).unwrap().finish().unwrap();

    // A job of one step gets neither steps nor pictures.
    let directory = tempfile::tempdir().unwrap();
    let (state, sent) = dispatch_to_engine(
        directory.path(),
        |output| {
            let mut job = three_step_job("one", output);
            job["data"]["stages"] = json!([job["data"]["stages"][2]]);
            job
        },
        &["image", "stage_results"],
    );
    assert!(sent["data"].get("stage_picture_max_dimension").is_none());
    assert!(lock(&state.runtime).unwrap().job_steps.is_empty());
    lock(&state.worker.cancellation).unwrap().finish().unwrap();
}

#[test]
fn an_engine_without_stage_results_gets_no_picture_field_but_the_steps_are_kept() {
    let directory = tempfile::tempdir().unwrap();
    let (state, sent) = dispatch_to_engine(
        directory.path(),
        |output| {
            // A request queued for an engine that had the feature goes to one that has not.
            let mut job = three_step_job("p", output);
            job["data"]["stage_picture_max_dimension"] = json!(2048);
            job
        },
        &["image"],
    );
    assert!(sent["data"].get("stage_picture_max_dimension").is_none());
    assert_eq!(step_states(&state), ["waiting", "waiting", "waiting"]);
    lock(&state.worker.cancellation).unwrap().finish().unwrap();
}

#[test]
fn stage_messages_move_the_steps_and_name_the_running_one() {
    let directory = tempfile::tempdir().unwrap();
    let (state, _) = dispatch_to_engine(
        directory.path(),
        |output| three_step_job("p", output),
        &["image", "stage_results"],
    );
    let apply = |kind: &str, data: Value| {
        assert!(
            accept_envelope(&state, &envelope(kind, data)).unwrap(),
            "{kind}"
        );
    };
    let stage = |index: u32, kind: &str, model: &str| {
        json!({"job_id": "p", "stage_index": index, "stage_count": 3, "stage_kind": kind,
               "model_id": model, "step": "", "fix": ""})
    };
    apply("job_started", json!({"job_id": "p"}));
    apply("stage_started", stage(0, "deblock", "fbcnn_color"));
    assert_eq!(step_states(&state), ["running", "waiting", "waiting"]);
    {
        let runtime = lock(&state.runtime).unwrap();
        assert_eq!(runtime.status_title, "Step 1 of 3 · JPEG");
        // The model's name in the library, not its catalog id.
        assert_eq!(runtime.status_detail, "Preparing FBCNN Color.");
    }
    apply("stage_completed", stage(0, "deblock", ""));
    assert_eq!(lock(&state.runtime).unwrap().status_detail, "JPEG done.");
    apply("stage_started", stage(1, "restore", "denoise_realplksr_1x"));
    assert_eq!(step_states(&state), ["done", "running", "waiting"]);
    assert_eq!(
        lock(&state.runtime).unwrap().status_title,
        "Step 2 of 3 · Noise"
    );
    // Progress keeps the step in the title.
    apply(
        "progress",
        json!({"job_id": "p", "percentage": 40.0, "completed_tiles": 2, "total_tiles": 6}),
    );
    assert_eq!(
        lock(&state.runtime).unwrap().status_title,
        "Step 2 of 3 · Noise"
    );
    apply("stage_completed", stage(1, "restore", ""));
    assert_eq!(lock(&state.runtime).unwrap().status_detail, "Noise done.");
    apply("stage_started", stage(2, "upscale", "localsr_quick_x4_v1"));
    assert_eq!(step_states(&state), ["done", "done", "running"]);
    assert_eq!(
        lock(&state.runtime).unwrap().status_title,
        "Step 3 of 3 · Upscale 4×"
    );
    apply(
        "job_completed",
        json!({"job_id": "p", "output_path": directory.path().join("out").join("p.png")}),
    );
    // Outside a job there are no steps.
    assert!(lock(&state.runtime).unwrap().job_steps.is_empty());
    lock(&state.worker.cancellation).unwrap().finish().unwrap();
}

#[test]
fn only_the_main_models_tiles_count_toward_a_kept_part() {
    let directory = tempfile::tempdir().unwrap();
    let (state, _) = dispatch_to_engine(
        directory.path(),
        |output| three_step_job("p", output),
        &["image", "stage_results"],
    );
    let apply = |kind: &str, data: Value| {
        assert!(
            accept_envelope(&state, &envelope(kind, data)).unwrap(),
            "{kind}"
        );
    };
    let stage = |index: u32, kind: &str, primary: bool| {
        json!({"job_id": "p", "stage_index": index, "stage_count": 3, "stage_kind": kind,
               "model_id": "", "step": "", "fix": "", "primary": primary})
    };
    let tiles = |done: u64, total: u64| json!({"job_id": "p", "percentage": 10.0, "completed_tiles": done, "total_tiles": total});
    let seen = |state: &AppState| {
        let runtime = lock(&state.runtime).unwrap();
        let snapshot = serde_json::to_value(&*runtime).unwrap();
        (
            runtime.tiles_completed,
            runtime.tiles_total,
            snapshot["main_model"].as_str().unwrap_or("?").to_owned(),
        )
    };
    apply("job_started", json!({"job_id": "p"}));
    // A fix before the main model: nothing of it can be kept.
    apply("stage_started", stage(0, "deblock", false));
    apply("progress", tiles(1, 2));
    assert_eq!(seen(&state), (0, 0, "waiting".into()));
    apply("stage_started", stage(1, "upscale", true));
    apply("progress", tiles(144, 144));
    assert_eq!(seen(&state), (144, 144, "running".into()));
    // A step after it: the whole result can be kept, whatever the step counts.
    apply("stage_started", stage(2, "grain", false));
    apply("progress", tiles(3, 10));
    assert_eq!(seen(&state), (144, 144, "done".into()));
    apply(
        "job_completed",
        json!({"job_id": "p", "partial": true, "finished_tiles": [], "total_tiles": 0,
               "notes": "Film grain was not applied.",
               "output_path": directory.path().join("out").join("p_partial.png")}),
    );
    assert_eq!(
        lock(&state.runtime).unwrap().status_title,
        "Stopped, kept the finished part"
    );
    assert_eq!(seen(&state), (0, 0, "".into()));
    lock(&state.worker.cancellation).unwrap().finish().unwrap();
}

#[test]
fn an_engine_that_does_not_name_the_main_model_counts_every_stages_tiles() {
    let directory = tempfile::tempdir().unwrap();
    let (state, _) = dispatch_to_engine(
        directory.path(),
        |output| three_step_job("p", output),
        &["image", "stage_results"],
    );
    for (kind, data) in [
        ("job_started", json!({"job_id": "p"})),
        (
            "stage_started",
            json!({"job_id": "p", "stage_index": 0, "stage_count": 3, "stage_kind": "deblock",
                   "model_id": "", "step": "", "fix": ""}),
        ),
        (
            "progress",
            json!({"job_id": "p", "percentage": 10.0, "completed_tiles": 1, "total_tiles": 2}),
        ),
    ] {
        assert!(accept_envelope(&state, &envelope(kind, data)).unwrap());
    }
    let snapshot = serde_json::to_value(&*lock(&state.runtime).unwrap()).unwrap();
    assert_eq!(snapshot["tiles_completed"], 1);
    assert_eq!(snapshot["main_model"], "");
    lock(&state.worker.cancellation).unwrap().finish().unwrap();
}

#[test]
fn a_stage_picture_is_kept_as_a_preview_file_and_the_window_gets_its_url() {
    let directory = tempfile::tempdir().unwrap();
    let (state, _) = dispatch_to_engine(
        directory.path(),
        |output| three_step_job("p", output),
        &["image", "stage_results"],
    );
    let bytes = b"\xff\xd8\xff\xe0step-picture";
    let encoded = base64::engine::general_purpose::STANDARD.encode(bytes);
    let result = envelope(
        "stage_result",
        json!({"job_id": "p", "stage_index": 0, "stage_count": 3, "step": "jpeg",
               "fix": "jpeg", "skipped": false, "note": "", "width": 3000, "height": 2000,
               "jpeg_base64": encoded, "preview_width": 2048, "preview_height": 1365,
               "image_path": ""}),
    );
    assert!(accept_envelope(&state, &envelope("job_started", json!({"job_id": "p"}))).unwrap());
    assert!(accept_envelope(&state, &result).unwrap());
    let url = lock(&state.runtime).unwrap().job_steps[0]
        .preview_url
        .clone();
    assert!(
        url.starts_with("asset://localhost/") || url.starts_with("http://asset.localhost/"),
        "{url}"
    );
    let file = crate::preview_cache::confined_preview_path(&state.paths.preview_root, &url)
        .expect("the picture is a file in the preview folder");
    assert_eq!(std::fs::read(&file).unwrap(), bytes);
    assert_eq!(step_states(&state), ["done", "waiting", "waiting"]);

    // The window's message names the file instead of carrying the picture.
    let mut emitted = result.clone();
    attach_preview_url_to_envelope(&state, &mut emitted);
    assert!(emitted.data.get("jpeg_base64").is_none());
    assert_eq!(emitted.data["preview_url"], json!(url));
    assert_eq!(emitted.data["preview_width"], 2048);

    // The job's end releases the picture, and a late one is not taken.
    assert!(accept_envelope(&state, &envelope("job_cancelled", json!({"job_id": "p"}))).unwrap());
    assert!(lock(&state.runtime).unwrap().job_steps.is_empty());
    assert!(!file.exists());
    assert!(!accept_envelope(&state, &result).unwrap());
    lock(&state.worker.cancellation).unwrap().finish().unwrap();
}

#[test]
fn a_skipped_step_keeps_its_note_and_says_so_when_it_ends() {
    let directory = tempfile::tempdir().unwrap();
    let (state, _) = dispatch_to_engine(
        directory.path(),
        |output| three_step_job("p", output),
        &["image", "stage_results"],
    );
    let note = "The JPEG fix (FBCNN Color) was skipped for this image; the next step used the picture without it. Reason: unstable values.";
    for (kind, data) in [
        ("job_started", json!({"job_id": "p"})),
        (
            "stage_started",
            json!({"job_id": "p", "stage_index": 0, "stage_count": 3, "stage_kind": "deblock",
                   "model_id": "fbcnn_color"}),
        ),
        (
            "stage_result",
            json!({"job_id": "p", "stage_index": 0, "stage_count": 3, "step": "jpeg",
                   "fix": "jpeg", "skipped": true, "note": note, "jpeg_base64": ""}),
        ),
        (
            "stage_completed",
            json!({"job_id": "p", "stage_index": 0, "stage_count": 3, "stage_kind": "deblock"}),
        ),
    ] {
        assert!(
            accept_envelope(&state, &envelope(kind, data)).unwrap(),
            "{kind}"
        );
    }
    {
        let runtime = lock(&state.runtime).unwrap();
        let step = &runtime.job_steps[0];
        assert_eq!((step.state.as_str(), step.note.as_str()), ("skipped", note));
        assert!(step.preview_url.is_empty());
        assert_eq!(runtime.status_detail, "JPEG skipped.");
    }
    // The next step does not undo the skip.
    assert!(accept_envelope(
        &state,
        &envelope(
            "stage_started",
            json!({"job_id": "p", "stage_index": 1, "stage_count": 3, "stage_kind": "restore",
                   "model_id": "denoise_realplksr_1x"}),
        ),
    )
    .unwrap());
    assert_eq!(step_states(&state), ["skipped", "running", "waiting"]);
    lock(&state.worker.cancellation).unwrap().finish().unwrap();
}

#[test]
fn the_face_pass_runs_inside_the_upscaler_and_keeps_its_title() {
    let directory = tempfile::tempdir().unwrap();
    let state =
        Arc::new(AppState::from_paths(crate::paths::AppPaths::under(directory.path())).unwrap());
    {
        let mut runtime = lock(&state.runtime).unwrap();
        runtime.active_job_id = "f".into();
        runtime.job_steps = ["restore", "upscale", "face_restore"]
            .iter()
            .map(|kind| JobStep {
                kind: (*kind).into(),
                state: "waiting".into(),
                ..JobStep::default()
            })
            .collect();
        runtime.job_step_names = vec!["Noise".into(), "Upscale 4×".into(), "Faces".into()];
    }
    for (index, kind) in [(0, "restore"), (1, "upscale"), (2, "face_restore")] {
        apply_job_envelope(
            &state,
            &envelope(
                "stage_started",
                json!({"job_id": "f", "stage_index": index, "stage_count": 3,
                       "stage_kind": kind, "model_id": ""}),
            ),
        )
        .unwrap();
    }
    assert_eq!(step_states(&state), ["done", "running", "running"]);
    let runtime = lock(&state.runtime).unwrap();
    assert_eq!(runtime.status_title, "Step 2 of 3 · Upscale 4×");
    // A step without a model names itself.
    assert_eq!(runtime.status_detail, "Preparing Upscale 4×.");
}

#[test]
fn stage_messages_that_do_not_match_the_steps_read_as_before() {
    let directory = tempfile::tempdir().unwrap();
    let state =
        Arc::new(AppState::from_paths(crate::paths::AppPaths::under(directory.path())).unwrap());
    {
        let mut runtime = lock(&state.runtime).unwrap();
        runtime.active_job_id = "j".into();
        runtime.job_steps = vec![JobStep::default(); 2];
        runtime.job_step_names = vec!["Noise".into(), "Upscale 4×".into()];
    }
    // The engine runs a different number of stages than the host sent.
    apply_job_envelope(
        &state,
        &envelope(
            "stage_started",
            json!({"job_id": "j", "stage_index": 0, "stage_count": 3,
                   "stage_kind": "restore", "model_id": "nafnet_sidd_width64"}),
        ),
    )
    .unwrap();
    let runtime = lock(&state.runtime).unwrap();
    assert_eq!(runtime.status_title, "Restoring · stage 1/3");
    assert_eq!(runtime.status_detail, "Preparing NAFNet SIDD Width64.");
    assert!(runtime.job_steps.iter().all(|step| step.state.is_empty()));
}

#[test]
fn step_names_follow_the_plan_line_fixture() {
    let fixture: Value =
        serde_json::from_str(include_str!("../../tests/fixtures/step_names.json")).unwrap();
    let cases = fixture["cases"].as_array().unwrap();
    assert!(cases.len() >= 20);
    for case in cases {
        let mut settings = fixture["settings"].clone();
        for (key, value) in case["settings"].as_object().unwrap() {
            settings[key] = value.clone();
        }
        let stage = &case["stage"];
        let (kind, role, fix, label) = (
            string(stage, "kind"),
            string(stage, "role"),
            string(stage, "fix"),
            string(stage, "label"),
        );
        let name = plan_step_name(
            PlanStepRef {
                kind: &kind,
                role: &role,
                fix: &fix,
                label: &label,
            },
            PlanLineSettings {
                output_scale: count32(&settings, "output_scale"),
                video_target_resolution: count32(&settings, "video_target_resolution"),
                video_interpolation: settings["video_interpolation"].as_str().unwrap(),
                target: None,
            },
            case["video"] == true,
        );
        assert_eq!(name, string(case, "name"), "{case}");
    }
    // Every name the host gives a photo job's steps is one of the fixture's.
    let names: std::collections::HashSet<String> =
        cases.iter().map(|case| string(case, "name")).collect();
    let directory = tempfile::tempdir().unwrap();
    let (_, names_of_job) = job_steps_for(&three_step_job("p", directory.path()));
    assert!(names_of_job.iter().all(|name| names.contains(name)));
}

// Step results: the full-size files of a lone photo job and their lifetime.

fn step_result_message(job: &str, index: u32, path: &std::path::Path) -> WorkerEnvelope {
    envelope(
        "stage_result",
        json!({"job_id": job, "stage_index": index, "stage_count": 3, "step": "jpeg",
               "fix": "jpeg", "skipped": false, "note": "", "width": 30, "height": 20,
               "jpeg_base64": "", "preview_width": 30, "preview_height": 20,
               "image_path": path}),
    )
}

/// A lone job whose engine wrote step files `0.png` and `1.png`, then completed.
fn finished_lone_job(directory: &std::path::Path) -> Arc<AppState> {
    let (state, sent) = dispatch_to_engine(
        directory,
        |output| three_step_job("p", output),
        &["image", "stage_results"],
    );
    let folder = PathBuf::from(sent["data"]["stage_results_directory"].as_str().unwrap());
    std::fs::create_dir_all(&folder).unwrap();
    for index in 0..2u32 {
        std::fs::write(folder.join(format!("{index}.png")), b"png").unwrap();
    }
    assert!(accept_envelope(&state, &envelope("job_started", json!({"job_id": "p"}))).unwrap());
    for index in 0..2u32 {
        let path = folder.join(format!("{index}.png"));
        assert!(accept_envelope(&state, &step_result_message("p", index, &path)).unwrap());
    }
    assert!(accept_envelope(
        &state,
        &envelope(
            "job_completed",
            json!({"job_id": "p", "output_path": directory.join("out").join("p.png")})
        )
    )
    .unwrap());
    state
}

#[test]
fn a_lone_photo_job_is_asked_for_step_files_under_the_work_folder() {
    let directory = tempfile::tempdir().unwrap();
    let (state, sent) = dispatch_to_engine(
        directory.path(),
        |output| three_step_job("p", output),
        &["image", "stage_results"],
    );
    let expected = state.paths.work_root.join("steps").join("p");
    assert_eq!(
        sent["data"]["stage_results_directory"],
        json!(expected.to_string_lossy())
    );
    assert!(protocol_validator().is_valid(&sent), "{sent}");
    lock(&state.worker.cancellation).unwrap().finish().unwrap();

    // An engine without the feature is not asked.
    let directory = tempfile::tempdir().unwrap();
    let (state, sent) = dispatch_to_engine(
        directory.path(),
        |output| {
            let mut job = three_step_job("p", output);
            job["data"]["stage_results_directory"] = json!("/somewhere");
            job
        },
        &["image"],
    );
    assert!(sent["data"].get("stage_results_directory").is_none());
    lock(&state.worker.cancellation).unwrap().finish().unwrap();

    // A job of one step has nothing to keep.
    let directory = tempfile::tempdir().unwrap();
    let (state, sent) = dispatch_to_engine(
        directory.path(),
        |output| {
            let mut job = three_step_job("one", output);
            job["data"]["stages"] = json!([job["data"]["stages"][2]]);
            job
        },
        &["image", "stage_results"],
    );
    assert!(sent["data"].get("stage_results_directory").is_none());
    lock(&state.worker.cancellation).unwrap().finish().unwrap();
}

#[test]
fn a_job_with_another_queued_behind_it_gets_no_step_files() {
    let directory = tempfile::tempdir().unwrap();
    let state =
        Arc::new(AppState::from_paths(crate::paths::AppPaths::under(directory.path())).unwrap());
    let output = directory.path().join("out");
    std::fs::create_dir_all(&output).unwrap();
    {
        let db = lock(&state.database).unwrap();
        for id in ["p", "q"] {
            db.insert_media(id, &fixture(&format!("/in/{id}.png")), id, "image")
                .unwrap();
            db.insert_job(id, id, &three_step_job(id, &output).to_string())
                .unwrap();
        }
    }
    *lock(&state.engine).unwrap() = Some(
        serde_json::from_value(json!({"protocol_version": 1, "minimum_protocol_version": 1,
            "engine_id": "e", "engine_version": "1", "features": ["image", "stage_results"],
            "model_formats": [], "video_engines": []}))
        .unwrap(),
    );
    lock(&state.runtime).unwrap().worker = "ready".into();
    grant_fixtures(&state);
    let (sender, receiver) = mpsc::channel();
    *lock(&state.worker.sender).unwrap() = Some(sender);
    assert!(begin_dispatch(&state, false).unwrap());
    let sent: Value = serde_json::from_str(&receiver.try_recv().unwrap()).unwrap();
    assert!(sent["data"].get("stage_picture_max_dimension").is_some());
    assert!(sent["data"].get("stage_results_directory").is_none());
    assert!(lock(&state.runtime).unwrap().step_files_run.is_none());
    lock(&state.worker.cancellation).unwrap().finish().unwrap();
}

#[test]
fn a_completed_lone_job_keeps_its_steps_as_last_steps() {
    let directory = tempfile::tempdir().unwrap();
    let state = finished_lone_job(directory.path());
    let runtime = lock(&state.runtime).unwrap();
    let last = runtime.last_steps.as_ref().expect("last_steps is set");
    assert_eq!((last.job_id.as_str(), last.media_id.as_str()), ("p", "p"));
    let kept: Vec<_> = last.steps.iter().map(|step| step.kept).collect();
    assert_eq!(kept, [true, true, false]);
    assert!(last.steps.iter().all(|step| step.preview_url.is_empty()));
    // The window gets the steps but never the folder.
    let snapshot = serde_json::to_value(&*runtime).unwrap();
    assert_eq!(snapshot["last_steps"]["steps"].as_array().unwrap().len(), 3);
    assert!(snapshot["last_steps"].get("directory").is_none());
    assert!(runtime.step_files_run.is_none());
    drop(runtime);
    lock(&state.worker.cancellation).unwrap().finish().unwrap();
}

#[test]
fn resolve_pair_target_gives_step_files_and_refuses_what_is_not_kept() {
    let directory = tempfile::tempdir().unwrap();
    let state = finished_lone_job(directory.path());
    let folder = state.paths.work_root.join("steps").join("p");
    let runtime = lock(&state.runtime).unwrap();
    let database = lock(&state.database).unwrap();
    let last = runtime.last_steps.as_ref();
    let resolve = |media: &str, target: &str| {
        crate::compare::resolve_pair_target(&database, last, media, target)
    };
    assert_eq!(
        resolve("p", "p#1").unwrap(),
        folder.join("1.png").to_string_lossy()
    );
    // The last step is the finished result: no step file.
    assert!(resolve("p", "p#2").is_err());
    assert!(resolve("p", "p#7").is_err());
    assert!(resolve("p", "p#x").is_err());
    assert!(resolve("p", "other#1").is_err());
    assert!(resolve("other-media", "p#1").is_err());
    assert!(crate::compare::resolve_pair_target(&database, None, "p", "p#1").is_err());
    // Anything else goes to the result history as before: the job has no saved file here.
    assert!(resolve("p", "p").is_err());
    std::fs::remove_file(folder.join("1.png")).unwrap();
    assert!(resolve("p", "p#1").is_err());
}

#[test]
fn resolve_pair_target_finds_jpeg_step_files_and_mixed_extensions() {
    let directory = tempfile::tempdir().unwrap();
    let (state, sent) = dispatch_to_engine(
        directory.path(),
        |output| three_step_job("p", output),
        &["image", "stage_results"],
    );
    let folder = PathBuf::from(sent["data"]["stage_results_directory"].as_str().unwrap());
    std::fs::create_dir_all(&folder).unwrap();
    std::fs::write(folder.join("0.jpg"), b"\xff\xd8\xff\xe0jpg").unwrap();
    std::fs::write(folder.join("1.png"), b"png").unwrap();
    assert!(accept_envelope(&state, &envelope("job_started", json!({"job_id": "p"}))).unwrap());
    assert!(accept_envelope(&state, &step_result_message("p", 0, &folder.join("0.jpg"))).unwrap());
    assert!(accept_envelope(&state, &step_result_message("p", 1, &folder.join("1.png"))).unwrap());
    assert!(accept_envelope(
        &state,
        &envelope(
            "job_completed",
            json!({"job_id": "p", "output_path": directory.path().join("out").join("p.png")})
        )
    )
    .unwrap());

    let runtime = lock(&state.runtime).unwrap();
    let database = lock(&state.database).unwrap();
    let last = runtime.last_steps.as_ref();
    assert_eq!(
        crate::compare::resolve_pair_target(&database, last, "p", "p#0").unwrap(),
        folder.join("0.jpg").to_string_lossy()
    );
    assert_eq!(
        crate::compare::resolve_pair_target(&database, last, "p", "p#1").unwrap(),
        folder.join("1.png").to_string_lossy()
    );
    std::fs::remove_file(folder.join("0.jpg")).unwrap();
    assert!(crate::compare::resolve_pair_target(&database, last, "p", "p#0").is_err());
    drop(database);
    drop(runtime);
    lock(&state.worker.cancellation).unwrap().finish().unwrap();
}

#[test]
fn step_files_go_with_the_next_job_clear_results_remove_media_and_clear_media() {
    type End = fn(&Arc<AppState>);
    let ends: [(&str, End); 4] = [
        ("the next dispatch", |state| {
            let output = state.paths.default_output.parent().unwrap().join("out");
            let db = lock(&state.database).unwrap();
            db.insert_media("n", &fixture("/in/n.png"), "n", "image")
                .unwrap();
            db.insert_job("n", "n", &three_step_job("n", &output).to_string())
                .unwrap();
            drop(db);
            assert!(begin_dispatch(state, false).unwrap());
            assert_eq!(lock(&state.runtime).unwrap().active_job_id, "n");
        }),
        ("clear_results", |state| {
            crate::commands::clear_results_checked(state).unwrap();
        }),
        ("remove_media", |state| {
            crate::commands::remove_media_checked(state, "p").unwrap();
        }),
        ("clear_media", |state| {
            crate::commands::clear_media_checked(state).unwrap();
        }),
    ];
    for (what, end) in ends {
        let directory = tempfile::tempdir().unwrap();
        let state = finished_lone_job(directory.path());
        let (sender, _receiver) = mpsc::channel();
        *lock(&state.worker.sender).unwrap() = Some(sender);
        let folder = state.paths.work_root.join("steps").join("p");
        assert!(folder.join("0.png").is_file(), "{what}");
        end(&state);
        assert!(!folder.exists(), "{what}: the folder is gone");
        assert!(
            lock(&state.runtime).unwrap().last_steps.is_none(),
            "{what}: last_steps is empty"
        );
        lock(&state.worker.cancellation).unwrap().finish().unwrap();
    }
}

#[test]
fn removing_another_file_keeps_the_step_files() {
    let directory = tempfile::tempdir().unwrap();
    let state = finished_lone_job(directory.path());
    lock(&state.database)
        .unwrap()
        .insert_media("z", "/in/z.png", "z", "image")
        .unwrap();
    crate::commands::remove_media_checked(&state, "z").unwrap();
    assert!(lock(&state.runtime).unwrap().last_steps.is_some());
    crate::step_results::release(&state).unwrap();
    assert!(!state.paths.work_root.join("steps").join("p").exists());
    assert!(lock(&state.runtime).unwrap().last_steps.is_none());
    lock(&state.worker.cancellation).unwrap().finish().unwrap();
}

#[test]
fn a_cancelled_or_failed_job_keeps_no_step_files_and_start_up_empties_the_folder() {
    for ending in ["job_cancelled", "job_failed"] {
        let directory = tempfile::tempdir().unwrap();
        let (state, sent) = dispatch_to_engine(
            directory.path(),
            |output| three_step_job("p", output),
            &["image", "stage_results"],
        );
        let folder = PathBuf::from(sent["data"]["stage_results_directory"].as_str().unwrap());
        std::fs::create_dir_all(&folder).unwrap();
        std::fs::write(folder.join("0.png"), b"png").unwrap();
        assert!(accept_envelope(&state, &envelope("job_started", json!({"job_id": "p"}))).unwrap());
        assert!(accept_envelope(
            &state,
            &envelope(ending, json!({"job_id": "p", "error_message": "x"}))
        )
        .unwrap());
        assert!(!folder.exists(), "{ending}");
        let runtime = lock(&state.runtime).unwrap();
        assert!(runtime.last_steps.is_none() && runtime.step_files_run.is_none());
        drop(runtime);
        lock(&state.worker.cancellation).unwrap().finish().unwrap();
    }

    let directory = tempfile::tempdir().unwrap();
    let paths = crate::paths::AppPaths::under(directory.path());
    let leftover = paths.work_root.join("steps").join("old");
    std::fs::create_dir_all(&leftover).unwrap();
    std::fs::write(leftover.join("0.png"), b"png").unwrap();
    let state = AppState::from_paths(paths).unwrap();
    assert!(!state.paths.work_root.join("steps").exists());
}

/// An edit batch (#199) is one edit job per photo: the queue sends them one after another.
mod edit_batches {
    use super::*;
    use crate::commands::tests::edit_batches::{edit_input, edit_state};

    fn batch_of_three(directory: &Path) -> (Arc<AppState>, mpsc::Receiver<String>) {
        let state = Arc::new(edit_state(directory));
        crate::commands::start_edit_checked(&state, edit_input(&["a", "b", "c"])).unwrap();
        let (sender, receiver) = mpsc::channel();
        *lock(&state.worker.sender).unwrap() = Some(sender);
        (state, receiver)
    }

    /// Sends the next job, as the host does after every finished one, and returns it.
    fn next_sent(state: &Arc<AppState>, receiver: &mpsc::Receiver<String>) -> Value {
        assert!(begin_dispatch(state, true).unwrap());
        let sent: Value = serde_json::from_str(&receiver.try_recv().unwrap()).unwrap();
        assert_eq!(sent["type"], "edit_job_request", "{sent}");
        // An edit is never sent with others.
        assert!(lock(&state.runtime)
            .unwrap()
            .active_batch_job_ids
            .is_empty());
        sent
    }

    /// The engine's last message about a job, as `handle_worker_envelope` takes it.
    fn ended(state: &Arc<AppState>, kind: &str, data: Value) {
        let id = data["job_id"].as_str().unwrap().to_owned();
        assert!(accept_envelope(state, &envelope(kind, data)).unwrap());
        lock(&state.worker.cancellation)
            .unwrap()
            .finish_member(&id)
            .unwrap();
    }

    fn photo_of(sent: &Value) -> String {
        Path::new(sent["data"]["image_path"].as_str().unwrap())
            .file_stem()
            .unwrap()
            .to_string_lossy()
            .into_owned()
    }

    fn complete(state: &Arc<AppState>, sent: &Value) -> PathBuf {
        let id = sent["data"]["job_id"].as_str().unwrap();
        let output = PathBuf::from(sent["data"]["output_path"].as_str().unwrap());
        assert!(accept_envelope(state, &envelope("job_started", json!({"job_id": id}))).unwrap());
        std::fs::write(&output, b"edited").unwrap();
        ended(
            state,
            "job_completed",
            json!({"job_id": id, "output_path": output.to_string_lossy()}),
        );
        output
    }

    #[test]
    fn the_photo_after_a_failed_edit_is_sent_next() {
        let directory = tempfile::tempdir().unwrap();
        let (state, receiver) = batch_of_three(directory.path());
        let first = next_sent(&state, &receiver);
        assert_eq!(photo_of(&first), "a");
        complete(&state, &first);
        let second = next_sent(&state, &receiver);
        assert_eq!(photo_of(&second), "b");
        let id = second["data"]["job_id"].as_str().unwrap();
        assert!(accept_envelope(&state, &envelope("job_started", json!({"job_id": id}))).unwrap());
        let reason = "Not enough free memory to load the editing model.";
        ended(
            &state,
            "job_failed",
            json!({"job_id": id, "error_message": reason}),
        );
        let third = next_sent(&state, &receiver);
        assert_eq!(photo_of(&third), "c");
        assert_eq!(third["data"]["prompt"], first["data"]["prompt"]);
        assert_eq!(third["data"]["seed"], first["data"]["seed"]);
        let first_id = first["data"]["job_id"].as_str().unwrap();
        let third_id = third["data"]["job_id"].as_str().unwrap();
        assert_eq!(status(&state, first_id), "completed");
        assert_eq!(status(&state, id), "failed");
        assert_eq!(status(&state, third_id), "starting");
        lock(&state.worker.cancellation).unwrap().finish().unwrap();
    }

    #[test]
    fn cancelling_during_the_second_edit_keeps_the_first_and_drops_the_third() {
        let directory = tempfile::tempdir().unwrap();
        let (state, receiver) = batch_of_three(directory.path());
        let first = next_sent(&state, &receiver);
        let output = complete(&state, &first);
        let second = next_sent(&state, &receiver);
        let id = second["data"]["job_id"].as_str().unwrap().to_owned();
        assert!(accept_envelope(&state, &envelope("job_started", json!({"job_id": id}))).unwrap());
        crate::commands::cancel_jobs_checked(&state, false).unwrap();
        let stop: Value = serde_json::from_str(&receiver.try_recv().unwrap()).unwrap();
        assert_eq!(stop["type"], "cancel_request");
        assert_eq!(stop["data"]["job_id"], id.as_str());
        ended(&state, "job_cancelled", json!({"job_id": id}));
        // Nothing is left to send.
        assert!(!begin_dispatch(&state, true).unwrap());
        let jobs = lock(&state.database).unwrap().list_jobs().unwrap();
        let of = |photo: &str| {
            jobs.iter()
                .find(|job| job.media_id == photo)
                .unwrap()
                .clone()
        };
        assert_eq!(of("a").status, "completed");
        assert_eq!(of("a").output_path, output.to_string_lossy());
        assert!(output.is_file());
        assert_eq!(of("b").status, "cancelled");
        assert_eq!(of("c").status, "cancelled");
    }

    /// LocalSR is quit and opened again with `directory`'s profile: the queue file and the
    /// list of photos are what is left; references and every grant made in the session are not.
    fn restarted(directory: &Path) -> (Arc<AppState>, mpsc::Receiver<String>) {
        let paths = crate::paths::AppPaths::under(&directory.join("app"));
        let state = Arc::new(AppState::from_paths(paths).unwrap());
        *lock(&state.edit_runtime).unwrap() =
            directory.join("sd-cli").to_string_lossy().into_owned();
        *lock(&state.engine).unwrap() = Some(
            serde_json::from_value(json!({"protocol_version": 1, "minimum_protocol_version": 1,
                "engine_id": "e", "engine_version": "1",
                "features": ["image", "image_edit", "edit_mask", "edit_references"],
                "model_formats": [], "video_engines": []}))
            .unwrap(),
        );
        lock(&state.runtime).unwrap().worker = "ready".into();
        let (sender, receiver) = mpsc::channel();
        *lock(&state.worker.sender).unwrap() = Some(sender);
        (state, receiver)
    }

    fn first_queued(state: &AppState) -> String {
        lock(&state.database)
            .unwrap()
            .next_queued_job()
            .unwrap()
            .unwrap()
            .id
    }

    #[test]
    fn queue_contract_dispatches_only_the_upscale_whose_edit_produced_a_file() {
        let directory = tempfile::tempdir().unwrap();
        let state = Arc::new(edit_state(directory.path()));
        crate::commands::tests::edit_batches::set_chained_upscale_model(&state);
        let mut input = edit_input(&["a", "b"]);
        input.then_upscale = true;
        crate::commands::start_edit_checked(&state, input).unwrap();
        let (edit_output, upscale) = {
            let db = lock(&state.database).unwrap();
            let jobs = db.queued_job_window(4).unwrap();
            let [bad_edit, skipped, good_edit, upscale] = jobs.as_slice() else {
                panic!("expected two edit and upscale pairs")
            };
            let wrong_order =
                [&skipped.id, &bad_edit.id, &good_edit.id, &upscale.id].map(Clone::clone);
            assert!(db.reorder_waiting_jobs(&wrong_order, &[]).is_err());
            db.finish_job(&bad_edit.id, "failed", "", "The edit engine failed.")
                .unwrap();
            let skipped = db
                .jobs_by_id(std::slice::from_ref(&skipped.id))
                .unwrap()
                .remove(&skipped.id)
                .unwrap();
            assert_eq!(skipped.status, "failed");
            assert_eq!(skipped.error, "Not started: the edit failed.");
            let request = db.job_request(&good_edit.id).unwrap().unwrap();
            let output = request["data"]["output_path"].as_str().unwrap().to_owned();
            std::fs::write(&output, b"saved edit").unwrap();
            db.finish_job(&good_edit.id, "completed", &output, "")
                .unwrap();
            (output, upscale.id.clone())
        };
        assert!(state
            .grants
            .check_media_input(Path::new(&edit_output))
            .is_err());
        let (sender, receiver) = mpsc::channel();
        *lock(&state.worker.sender).unwrap() = Some(sender);
        assert!(begin_dispatch(&state, false).unwrap());
        let message: Value = serde_json::from_str(
            &receiver
                .try_recv()
                .unwrap_or_else(|_| panic!("upscale was not sent: {}", failure(&state, &upscale))),
        )
        .unwrap();
        assert_eq!(message["data"]["job_id"], upscale);
        assert_eq!(message["data"]["image_path"], edit_output);
        assert_eq!(
            message["data"]["expected_source_file_identity"],
            serde_json::to_value(
                crate::verified_dir::regular_file_identity(Path::new(&edit_output)).unwrap()
            )
            .unwrap()
        );
        assert!(state
            .grants
            .check_media_input(Path::new(&edit_output))
            .is_err());
        assert!(receiver.try_recv().is_err());
        lock(&state.worker.cancellation).unwrap().finish().unwrap();
    }

    #[test]
    fn host_security_cancelling_or_removing_a_waiting_edit_cleans_its_copy() {
        for action in ["cancel queue", "cancel media", "remove"] {
            let directory = tempfile::tempdir().unwrap();
            let state = edit_state(directory.path());
            let reference = crate::commands::tests::edit_batches::ready_reference(
                &state,
                directory.path(),
                "ref.png",
            );
            let mut input = edit_input(&["a"]);
            input.reference_ids = vec![reference];
            crate::commands::start_edit_checked(&state, input).unwrap();
            let pending = lock(&state.database)
                .unwrap()
                .next_queued_job()
                .unwrap()
                .unwrap();
            let request: Value = serde_json::from_str(&pending.request_json).unwrap();
            let copy = Path::new(request["data"]["reference_paths"][0].as_str().unwrap());
            assert!(copy.is_file());
            match action {
                "cancel queue" => crate::commands::cancel_jobs_checked(&state, false).unwrap(),
                "cancel media" => {
                    crate::commands::cancel_jobs_for_media_checked(&state, "a", false).unwrap()
                }
                _ => crate::commands::remove_queued_checked(&state, &pending.id).unwrap(),
            }
            assert!(!copy.exists(), "{action}");
        }
    }

    #[test]
    fn host_security_shutdown_preserves_only_copies_of_waiting_edits() {
        let directory = tempfile::tempdir().unwrap();
        let state = edit_state(directory.path());
        let reference = crate::commands::tests::edit_batches::ready_reference(
            &state,
            directory.path(),
            "ref.png",
        );
        for photo in ["a", "b"] {
            let mut input = edit_input(&[photo]);
            input.reference_ids = vec![reference.clone()];
            crate::commands::start_edit_checked(&state, input).unwrap();
        }
        let waiting = lock(&state.database).unwrap().queued_job_window(2).unwrap();
        let copy_path = |row: &crate::database::PendingJob| {
            let request: Value = serde_json::from_str(&row.request_json).unwrap();
            PathBuf::from(request["data"]["reference_paths"][0].as_str().unwrap())
        };
        let running_copy = copy_path(&waiting[0]);
        let queued_copy = copy_path(&waiting[1]);
        lock(&state.database)
            .unwrap()
            .set_job_status(&waiting[0].id, "running")
            .unwrap();
        assert!(running_copy.is_file() && queued_copy.is_file());

        shutdown(&state);
        tidy_after_shutdown(&state);
        assert!(!running_copy.exists());
        assert!(queued_copy.is_file());
    }

    /// EQ H-3, the failing-first test of eq/h3-failing-test.rs with the edit queued as Start
    /// queues it: the edit reads copies of its references that LocalSR made in its own folder
    /// when it was queued, so it runs after a restart and after the person's file is gone.
    #[test]
    fn a_queued_edit_keeps_its_references_across_a_restart() {
        let directory = tempfile::tempdir().unwrap();
        {
            let state = edit_state(directory.path());
            let reference = crate::commands::tests::edit_batches::ready_reference(
                &state,
                directory.path(),
                "ref.png",
            );
            let mut input = edit_input(&["a"]);
            input.reference_ids = vec![reference];
            crate::commands::start_edit_checked(&state, input).unwrap();
        }
        // The reference the person picked is deleted after the edit was queued.
        std::fs::remove_file(directory.path().join("refs").join("ref.png")).unwrap();
        let (state, receiver) = restarted(directory.path());
        let id = first_queued(&state);
        begin_dispatch(&state, true).unwrap();
        let sent: Value = serde_json::from_str(
            &receiver
                .try_recv()
                .unwrap_or_else(|_| panic!("not sent: {}", failure(&state, &id))),
        )
        .unwrap();
        assert_eq!(sent["type"], "edit_job_request");
        let reference = PathBuf::from(sent["data"]["reference_paths"][0].as_str().unwrap());
        assert_eq!(std::fs::read(&reference).unwrap(), b"reference ref.png");
        lock(&state.worker.cancellation).unwrap().finish().unwrap();
    }

    /// EQ H-3: the copies go once no job that waits or runs names them, and only those.
    #[test]
    fn the_copies_of_references_go_when_their_edits_ended() {
        let directory = tempfile::tempdir().unwrap();
        let state = Arc::new(edit_state(directory.path()));
        let reference = crate::commands::tests::edit_batches::ready_reference(
            &state,
            directory.path(),
            "ref.png",
        );
        let mut input = edit_input(&["a", "b"]);
        input.reference_ids = vec![reference];
        crate::commands::start_edit_checked(&state, input).unwrap();
        let (sender, receiver) = mpsc::channel();
        *lock(&state.worker.sender).unwrap() = Some(sender);
        let first = next_sent(&state, &receiver);
        let copy = PathBuf::from(first["data"]["reference_paths"][0].as_str().unwrap());
        complete(&state, &first);
        // The second edit names the same copy: it stays.
        let second = next_sent(&state, &receiver);
        assert_eq!(
            second["data"]["reference_paths"][0],
            first["data"]["reference_paths"][0]
        );
        assert!(copy.is_file());
        complete(&state, &second);
        // Nothing is left to send; nothing names the copy any more.
        assert!(!begin_dispatch(&state, true).unwrap());
        assert!(!copy.exists());
        assert!(!copy.parent().unwrap().exists());
        // The folder itself stays, and nothing outside it was touched.
        assert!(state.paths.next_root.join("edit-refs").is_dir());
        assert!(directory.path().join("refs").join("ref.png").is_file());
    }

    /// EQ H-4: a photo replaced by another file after its edit was queued fails that edit with
    /// a sentence that says so, and the next edit is sent.
    #[test]
    fn a_photo_replaced_after_its_edit_was_queued_fails_that_edit_and_the_next_runs() {
        let directory = tempfile::tempdir().unwrap();
        let (state, receiver) = batch_of_three(directory.path());
        let a_job = first_queued(&state);
        // Another program saves a new file in a's place: written beside it, renamed over it.
        let replacement = directory.path().join("a.tmp");
        std::fs::write(&replacement, b"another picture").unwrap();
        std::fs::rename(&replacement, directory.path().join("a.png")).unwrap();
        let sent = next_sent(&state, &receiver);
        assert_eq!(photo_of(&sent), "b");
        assert!(
            sent["data"]["expected_source_file_identity"].is_object(),
            "{sent}"
        );
        assert_eq!(status(&state, &a_job), "failed");
        assert_eq!(
            failure(&state, &a_job),
            "a.png was changed or moved after this job was added. Add it again."
        );
        lock(&state.worker.cancellation).unwrap().finish().unwrap();
    }
}

/// EQ H-4: the same for a photo job: a source replaced after Start fails its job unsent.
#[test]
fn a_photo_replaced_after_it_was_queued_fails_its_job_unsent() {
    let directory = tempfile::tempdir().unwrap();
    let root = directory.path();
    let state = ready_to_start(root);
    choose_output(&state, &root.join("out"));
    crate::commands::start_jobs_checked(&state, start_into(&root.join("out"))).unwrap();
    let job = lock(&state.database)
        .unwrap()
        .next_queued_job()
        .unwrap()
        .unwrap();
    let request: Value = serde_json::from_str(&job.request_json).unwrap();
    assert!(
        request["data"]["expected_source_file_identity"].is_object(),
        "{request}"
    );
    let replacement = root.join("photos").join("a.tmp");
    std::fs::write(&replacement, b"another picture").unwrap();
    std::fs::rename(&replacement, root.join("photos").join("a.png")).unwrap();
    let (sender, receiver) = mpsc::channel();
    *lock(&state.worker.sender).unwrap() = Some(sender);
    assert!(begin_dispatch(&state, false).unwrap());
    assert!(receiver.try_recv().is_err());
    assert_eq!(
        failure(&state, &job.id),
        "a.png was changed or moved after this job was added. Add it again."
    );
}

/// The device list the engine reports: the CPU, with `free` bytes free.
fn cpu_with_free_memory(state: &AppState, free: u64) {
    lock(&state.capabilities).unwrap().devices = vec![crate::types::DeviceInfo {
        id: "cpu".into(),
        device_type: "cpu".into(),
        name: "CPU".into(),
        total_memory: 64 << 30,
        free_memory: free,
        ..Default::default()
    }];
}

/// EQ H-6: the tile size is picked when the job is sent, from the memory free then. A photo
/// added while another job held the memory gets the tile an idle engine picks, and its row
/// records the tile that ran, so its time counts for that work.
#[test]
fn a_photo_queued_while_memory_was_low_gets_the_tile_the_memory_at_its_turn_allows() {
    let directory = tempfile::tempdir().unwrap();
    let root = directory.path();
    let state = ready_to_start(root);
    choose_output(&state, &root.join("out"));
    cpu_with_free_memory(&state, 1 << 30);
    crate::commands::start_jobs_checked(&state, start_into(&root.join("out"))).unwrap();
    let job = lock(&state.database)
        .unwrap()
        .next_queued_job()
        .unwrap()
        .unwrap();
    let queued: Value = serde_json::from_str(&job.request_json).unwrap();
    assert_eq!(queued["data"]["tile_size"], 256, "{queued}");
    // The running job ended: its memory is free again when this one's turn comes.
    cpu_with_free_memory(&state, 32 << 30);
    let (sender, receiver) = mpsc::channel();
    *lock(&state.worker.sender).unwrap() = Some(sender);
    assert!(begin_dispatch(&state, false).unwrap());
    let sent: Value = serde_json::from_str(
        &receiver
            .try_recv()
            .unwrap_or_else(|_| panic!("not sent: {}", failure(&state, &job.id))),
    )
    .unwrap();
    assert_eq!(sent["data"]["tile_size"], 512, "{sent}");
    let recorded: Value = serde_json::from_str(
        &lock(&state.database)
            .unwrap()
            .job_for_cpu_retry(&job.id)
            .unwrap()
            .unwrap()
            .request_json,
    )
    .unwrap();
    assert_eq!(recorded["data"]["tile_size"], 512);
    lock(&state.worker.cancellation).unwrap().finish().unwrap();
}

/// EQ H-6: low memory at the job's turn keeps the smaller tile; a tile the person chose is
/// never changed.
#[test]
fn the_tile_at_a_jobs_turn_stays_small_when_memory_is_short_and_a_chosen_one_stays() {
    let directory = tempfile::tempdir().unwrap();
    let root = directory.path();
    let state = ready_to_start(root);
    choose_output(&state, &root.join("out"));
    cpu_with_free_memory(&state, 1 << 30);
    crate::commands::start_jobs_checked(&state, start_into(&root.join("out"))).unwrap();
    let mut chosen = start_into(&root.join("out"));
    chosen.tile_size = 384;
    chosen.output_scale = 2;
    crate::commands::start_jobs_checked(&state, chosen).unwrap();
    cpu_with_free_memory(&state, 32 << 30);
    let first = lock(&state.database)
        .unwrap()
        .next_queued_job()
        .unwrap()
        .unwrap();
    lock(&state.database)
        .unwrap()
        .finish_job(&first.id, "cancelled", "", "")
        .unwrap();
    let (sender, receiver) = mpsc::channel();
    *lock(&state.worker.sender).unwrap() = Some(sender);
    assert!(begin_dispatch(&state, false).unwrap());
    let sent: Value = serde_json::from_str(&receiver.try_recv().unwrap()).unwrap();
    assert_eq!(sent["data"]["tile_size"], 384);
    lock(&state.worker.cancellation).unwrap().finish().unwrap();
    // Short memory at the turn: the job keeps the small tile.
    let directory = tempfile::tempdir().unwrap();
    let root = directory.path();
    let state = ready_to_start(root);
    choose_output(&state, &root.join("out"));
    cpu_with_free_memory(&state, 1 << 30);
    crate::commands::start_jobs_checked(&state, start_into(&root.join("out"))).unwrap();
    let (sender, receiver) = mpsc::channel();
    *lock(&state.worker.sender).unwrap() = Some(sender);
    assert!(begin_dispatch(&state, false).unwrap());
    let sent: Value = serde_json::from_str(&receiver.try_recv().unwrap()).unwrap();
    assert_eq!(sent["data"]["tile_size"], 256);
    lock(&state.worker.cancellation).unwrap().finish().unwrap();
}

/// EQ H-6: a photo added while a job runs keeps 256 px in the queue, whatever memory the last
/// report showed then; its tile is picked at its turn.
#[test]
fn a_photo_added_while_a_job_runs_gets_its_tile_only_at_its_turn() {
    let directory = tempfile::tempdir().unwrap();
    let root = directory.path();
    let state = ready_to_start(root);
    choose_output(&state, &root.join("out"));
    lock(&state.runtime)
        .unwrap()
        .begin_active_job("running".into());
    cpu_with_free_memory(&state, 32 << 30);
    crate::commands::start_jobs_checked(&state, start_into(&root.join("out"))).unwrap();
    let job = lock(&state.database)
        .unwrap()
        .next_queued_job()
        .unwrap()
        .unwrap();
    let queued: Value = serde_json::from_str(&job.request_json).unwrap();
    assert_eq!(queued["data"]["tile_size"], 256, "{queued}");
    // At its turn the memory is short: it keeps 256 px.
    cpu_with_free_memory(&state, 1 << 30);
    lock(&state.runtime).unwrap().take_active_job();
    let (sender, receiver) = mpsc::channel();
    *lock(&state.worker.sender).unwrap() = Some(sender);
    assert!(begin_dispatch(&state, false).unwrap());
    let sent: Value = serde_json::from_str(&receiver.try_recv().unwrap()).unwrap();
    assert_eq!(sent["data"]["tile_size"], 256);
    lock(&state.worker.cancellation).unwrap().finish().unwrap();
}

/// EQ H-2: the same photo can be queued again with other settings; the same job again is
/// refused while it waits.
#[test]
fn a_photo_is_queued_again_with_another_scale_but_not_twice_with_the_same_settings() {
    let directory = tempfile::tempdir().unwrap();
    let root = directory.path();
    let state = ready_to_start(root);
    choose_output(&state, &root.join("out"));
    crate::commands::start_jobs_checked(&state, start_into(&root.join("out"))).unwrap();
    let mut twice = start_into(&root.join("out"));
    twice.output_scale = 2;
    crate::commands::start_jobs_checked(&state, twice).unwrap();
    let error = crate::commands::start_jobs_checked(&state, start_into(&root.join("out")))
        .unwrap_err()
        .to_string();
    assert_eq!(
        error,
        "This file is already in the queue with these settings."
    );
    assert_eq!(
        lock(&state.database).unwrap().queued_job_count().unwrap(),
        2
    );
}

/// EQ H-5: settings saved while a job runs. The waiting job's request stays as it was
/// queued, byte for byte.
#[test]
fn a_settings_save_during_a_run_leaves_the_waiting_jobs_request_unchanged() {
    let directory = tempfile::tempdir().unwrap();
    let root = directory.path();
    let state = ready_to_start(root);
    choose_output(&state, &root.join("out"));
    crate::commands::start_jobs_checked(&state, start_into(&root.join("out"))).unwrap();
    let before = lock(&state.database)
        .unwrap()
        .next_queued_job()
        .unwrap()
        .unwrap()
        .request_json;
    lock(&state.runtime)
        .unwrap()
        .begin_active_job("running".into());
    let mut changed = lock(&state.settings).unwrap().clone();
    changed.output_scale = 2;
    changed.halo = 8;
    changed.tile_size = 512;
    changed.output_format = "tif".into();
    crate::commands::save_settings_checked(&state, changed).unwrap();
    assert_eq!(lock(&state.settings).unwrap().output_scale, 2);
    let after = lock(&state.database)
        .unwrap()
        .next_queued_job()
        .unwrap()
        .unwrap()
        .request_json;
    assert_eq!(after, before);
}

/// EQ-5: Save to changed while a job runs. The waiting job keeps the folder it was added with
/// and is sent to write there; the old folder is not kept as a grant for anything new.
#[test]
fn a_folder_change_during_a_run_leaves_the_waiting_jobs_output_and_lets_it_write() {
    let directory = tempfile::tempdir().unwrap();
    let root = directory.path();
    let state = ready_to_start(root);
    choose_output(&state, &root.join("A"));
    crate::commands::start_jobs_checked(&state, start_into(&root.join("A"))).unwrap();
    let queued = lock(&state.database)
        .unwrap()
        .next_queued_job()
        .unwrap()
        .unwrap();
    lock(&state.runtime)
        .unwrap()
        .begin_active_job("running".into());
    choose_output(&state, &root.join("B"));
    assert!(state.grants.check_output_folder(&root.join("A")).is_err());
    assert_eq!(
        lock(&state.database)
            .unwrap()
            .next_queued_job()
            .unwrap()
            .unwrap()
            .request_json,
        queued.request_json
    );
    // The running job ends; the waiting one is sent into A.
    lock(&state.runtime).unwrap().take_active_job();
    let (sender, receiver) = mpsc::channel();
    *lock(&state.worker.sender).unwrap() = Some(sender);
    assert!(begin_dispatch(&state, false).unwrap());
    let sent: Value = serde_json::from_str(
        &receiver
            .try_recv()
            .unwrap_or_else(|_| panic!("not sent: {}", failure(&state, &queued.id))),
    )
    .unwrap();
    let output = PathBuf::from(sent["data"]["output_path"].as_str().unwrap());
    assert_eq!(
        output.parent().unwrap(),
        std::fs::canonicalize(root.join("A")).unwrap()
    );
    lock(&state.worker.cancellation).unwrap().finish().unwrap();
}

/// EQ-5 / H-5: your own edit model's files changed while an edit of them waits. The waiting
/// edit still runs with the files it was queued with (chosen in LocalSR's dialog, kept for
/// that job alone); once it ended, the old files are no longer allowed.
#[test]
fn a_waiting_edit_of_your_own_model_runs_after_its_files_were_changed_mid_run() {
    let directory = tempfile::tempdir().unwrap();
    let dir = directory.path();
    let state = Arc::new(crate::commands::tests::own_qwen_edit_state(dir));
    // The files were saved in the settings: they are the saved model grants.
    let saved = lock(&state.settings).unwrap().clone();
    crate::commands::save_settings_checked(&state, saved).unwrap();
    let old = lock(&state.settings).unwrap().custom_edit_model.clone();
    crate::commands::start_edit_checked(
        &state,
        crate::editing::StartEditInput {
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
            speed: "full".into(),
            reference_ids: Vec::new(),
            expand: None,
            user_loras: Vec::new(),
        },
    )
    .unwrap();
    let id = lock(&state.database)
        .unwrap()
        .next_queued_job()
        .unwrap()
        .unwrap()
        .id;
    // Another job runs; the person chooses other files and saves.
    lock(&state.runtime)
        .unwrap()
        .begin_active_job("running".into());
    let other = dir.join("own2");
    std::fs::create_dir_all(&other).unwrap();
    let mut changed = lock(&state.settings).unwrap().clone();
    for (slot, name) in [
        (
            &mut changed.custom_edit_model.diffusion_path,
            "diffusion.gguf",
        ),
        (
            &mut changed.custom_edit_model.text_encoder_path,
            "text_encoder.gguf",
        ),
        (&mut changed.custom_edit_model.vision_path, "vision.gguf"),
        (&mut changed.custom_edit_model.vae_path, "vae.safetensors"),
    ] {
        let path = other.join(name);
        std::fs::write(&path, b"other weights").unwrap();
        state.grants.grant_model_file(&path);
        *slot = path.to_string_lossy().into_owned();
    }
    crate::commands::save_settings_checked(&state, changed).unwrap();
    // The old files are no longer granted for anything new, only for the edit that waits.
    let old_file = Path::new(&old.diffusion_path);
    assert!(state.grants.check_model_file(old_file).is_err());
    assert!(state
        .grants
        .check_queued_model_path(old_file, "other")
        .is_err());
    // The running job ends; the waiting edit is sent with its own files.
    lock(&state.runtime).unwrap().take_active_job();
    let (sender, receiver) = mpsc::channel();
    *lock(&state.worker.sender).unwrap() = Some(sender);
    begin_dispatch(&state, false).unwrap();
    let sent: Value = serde_json::from_str(
        &receiver
            .try_recv()
            .unwrap_or_else(|_| panic!("not sent: {}", failure(&state, &id))),
    )
    .unwrap();
    assert_eq!(
        sent["data"]["custom_files"]["diffusion"],
        json!(old.diffusion_path)
    );
    lock(&state.worker.cancellation).unwrap().finish().unwrap();
    // Once that edit ended, the old files are no longer usable.
    lock(&state.database)
        .unwrap()
        .finish_job(&id, "completed", "", "")
        .unwrap();
    lock(&state.runtime).unwrap().take_active_job();
    begin_dispatch(&state, false).unwrap();
    assert!(state.grants.check_queued_model_path(old_file, &id).is_err());
}

/// EQ-5: a queue row cannot get a model file held: the host holds files only for the jobs it
/// queued, at that moment, and only files granted then.
#[test]
fn a_model_file_is_held_only_for_the_job_the_host_queued() {
    let directory = tempfile::tempdir().unwrap();
    let dir = directory.path();
    let state = Arc::new(crate::commands::tests::own_qwen_edit_state(dir));
    let saved = lock(&state.settings).unwrap().clone();
    crate::commands::save_settings_checked(&state, saved).unwrap();
    let old = lock(&state.settings).unwrap().custom_edit_model.clone();
    let held = PathBuf::from(&old.diffusion_path);
    state
        .grants
        .hold_models_for_job("queued-by-host", std::slice::from_ref(&held));
    // A file that was never granted is not held, whatever job asks.
    let stranger = dir.join("stranger.gguf");
    std::fs::write(&stranger, b"x").unwrap();
    state
        .grants
        .hold_models_for_job("queued-by-host", std::slice::from_ref(&stranger));
    assert!(state
        .grants
        .check_queued_model_path(&stranger, "queued-by-host")
        .is_err());
    // The settings stop naming the file: only the job it was held for may use it.
    let mut changed = lock(&state.settings).unwrap().clone();
    changed.custom_edit_model = Default::default();
    crate::commands::save_settings_checked(&state, changed).unwrap();
    assert!(state
        .grants
        .check_queued_model_path(&held, "queued-by-host")
        .is_ok());
    assert!(state
        .grants
        .check_queued_model_path(&held, "hostile-row")
        .is_err());
    // The job is not in the queue (the row is gone): the hold goes at the next dispatch.
    begin_dispatch(&state, false).unwrap();
    assert!(state
        .grants
        .check_queued_model_path(&held, "queued-by-host")
        .is_err());
}

#[test]
fn an_engine_waiting_for_its_file_list_says_how_to_get_it_online_and_offline() {
    let waiting = AppError::Worker(ENGINE_AWAITS_FILE_LIST.into());
    for portable in [false, true] {
        let (worker, title, detail) = start_failure(portable, true, "cuda", &waiting);
        assert_eq!(
            (worker, title),
            ("unavailable", "Waiting for the engine's file list")
        );
        assert!(detail.contains("Check for Updates…"), "{detail}");
        assert!(
            detail.contains(
                "import this version's engine package with its .engine-files.json under \
                 Settings › Performance › Engine"
            ),
            "{detail}"
        );
    }
}

#[test]
fn an_installed_windows_cuda_build_without_an_engine_it_may_run_offers_download_or_import() {
    let missing = AppError::Worker(NO_ENGINE.into());
    let (worker, title, detail) = start_failure(false, true, "cuda", &missing);
    assert_eq!(
        (worker, title),
        ("unavailable", "No engine for this version")
    );
    assert!(
        detail.contains("Download it, or import its files under Settings › Performance › Engine.")
    );
    assert!(detail.contains("installer again with its engine parts beside it"));
    assert!(!detail.contains("missing its bundled inference engine"));
    // A start that also saw an engine fail its check says so before the wait.
    let failed = AppError::Worker(ENGINE_FAILED_AND_AWAITS_FILE_LIST.into());
    let (worker, title, detail) = start_failure(false, true, "cuda", &failed);
    assert_eq!(
        (worker, title),
        ("unavailable", "Waiting for the engine's file list")
    );
    assert!(detail.starts_with("The selected engine failed verification and is not used."));
    assert!(detail.contains(AWAITING_FILE_LIST_DETAIL));
}

#[test]
fn a_portable_copy_without_any_engine_waits_for_one_instead_of_failing() {
    let missing = AppError::Worker(NO_ENGINE.into());
    let (worker, title, detail) = start_failure(true, true, "cuda", &missing);
    assert_eq!((worker, title), ("unavailable", "No engine yet"));
    assert_eq!(
        detail,
        "This portable copy carries no engine: the NVIDIA CUDA engine is too large for a \
         single download. Download it, or import its files under Settings › Performance › \
         Engine."
    );
    assert!(!detail.contains("missing its bundled inference engine"));
    // An installed copy without its engine is broken, and says so.
    assert_eq!(
        start_failure(false, false, "cuda", &missing),
        ("failed", "Engine unavailable", NO_ENGINE.to_owned())
    );
    // Any other failure of a portable copy is the error it is.
    let refused = AppError::Worker("could not start the bundled inference engine".into());
    assert_eq!(
        start_failure(true, true, "cuda", &refused),
        (
            "failed",
            "Engine unavailable",
            "could not start the bundled inference engine".to_owned()
        )
    );
}

#[test]
fn with_cuda_ruled_out_no_installed_engine_is_reported_as_no_compatible_engine() {
    // Without a blocked CUDA engine an absent engine is "no engine".
    assert!(matches!(
        missing_engine_error(false),
        AppError::Worker(message) if message == NO_ENGINE
    ));
    // With it blocked, the engines that are installed do not fit this card.
    let blocked = missing_engine_error(true);
    assert!(matches!(&blocked, AppError::Worker(message) if message == NO_COMPATIBLE_ENGINE));

    let recommendation = crate::types::EngineRecommendation {
        backend: "directml".into(),
        adapter_name: Some("NVIDIA GeForce GTX 1070".into()),
        cuda_unavailable_reason: Some(
            "Your NVIDIA GeForce GTX 1070 is below compute capability 7.5.".into(),
        ),
    };
    let (worker, title, detail) =
        start_failure_for(false, true, "cuda", &blocked, &recommendation, false);
    assert_eq!(
        (worker, title),
        ("unavailable", "No compatible engine installed")
    );
    assert!(
        detail.starts_with("Your NVIDIA GeForce GTX 1070 is below"),
        "{detail}"
    );
    assert!(
        detail.ends_with("Download or import an engine under Settings › Performance › Engine."),
        "{detail}"
    );
    let (_, _, store_detail) =
        start_failure_for(false, true, "cuda", &blocked, &recommendation, true);
    assert!(
        store_detail.ends_with("Install the DirectML edition of LocalSR to use this card."),
        "{store_detail}"
    );
}

#[test]
fn the_engines_photo_check_answers_reach_suggestions() {
    let directory = tempfile::tempdir().unwrap();
    let state =
        Arc::new(AppState::from_paths(crate::paths::AppPaths::under(directory.path())).unwrap());
    let photo = directory.path().join("photo.jpg");
    std::fs::write(&photo, "a photo").unwrap();
    state.grants.grant_media_file(&photo);
    {
        let database = lock(&state.database).unwrap();
        database
            .insert_media("photo", photo.to_str().unwrap(), "photo.jpg", "image")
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
    {
        // The photo check runs only with its downloaded model (Diagnosis v2 in the catalog).
        let mut catalog = lock(&state.catalog).unwrap();
        let model = catalog
            .models
            .iter_mut()
            .find(|m| m.model_id == "localsr_diagnosis_v2")
            .unwrap();
        model.installed = true;
        model.installed_path = Some("/models/localsr_diagnosis_v2.onnx".into());
    }
    {
        let mut settings = lock(&state.settings).unwrap();
        settings.suggestions = true;
        settings.task = "upscale".into();
        settings.content = "photo".into();
        settings.quality = "best".into();
        settings.output_scale = 4;
    }
    let (sender, sent) = std::sync::mpsc::channel();
    *lock(&state.worker.sender).unwrap() = Some(sender);
    apply_worker_envelope(
        &state,
        &envelope(
            "engine_info",
            json!({"protocol_version": 1, "minimum_protocol_version": 1, "engine_id": "e",
                "engine_version": "1", "features": ["diagnosis"], "model_formats": [],
                "video_engines": []}),
        ),
    )
    .unwrap();
    crate::autopilot::request_checked(&state, "photo").unwrap();
    let request: Value = sent
        .try_iter()
        .map(|line| serde_json::from_str::<Value>(&line).unwrap())
        .find(|message| message["type"] == "diagnose_request")
        .unwrap();
    let data = &request["data"];
    let metadata = std::fs::metadata(&photo).unwrap();
    let modified = metadata
        .modified()
        .unwrap()
        .duration_since(std::time::UNIX_EPOCH)
        .unwrap()
        .as_nanos() as i64;
    #[cfg(unix)]
    let (inode, device) = {
        use std::os::unix::fs::MetadataExt;
        (metadata.ino(), metadata.dev())
    };
    #[cfg(not(unix))]
    let (inode, device) = (7_u64, 8_u64);
    apply_worker_envelope(
        &state,
        &envelope(
            "diagnosis",
            json!({"request_id": data["request_id"], "generation": data["generation"],
                "media_path": data["media_path"], "file_identity": {"size": metadata.len(),
                "modified": modified, "inode": inode, "device": device}, "schema": 1,
                "preprocessing": "p1", "model_id": "", "calibration": "c1",
                "defects": {"noise": {"severity": 0.8, "level": "strong", "sure": true}},
                "regions": [], "elapsed_seconds": 0.2}),
        ),
    )
    .unwrap();
    let plan = state.snapshot().unwrap().runtime.autopilot.unwrap();
    assert_eq!(plan.check, "checked");
    assert_eq!(plan.findings[0].level, "strong");
}

#[test]
fn photo_tile_updates_advance_the_runtime_tile_count_between_sampled_progress_ticks() {
    let state = Arc::new(idle_state());
    {
        let mut runtime = lock(&state.runtime).unwrap();
        runtime.active_job_id = "photo-job".into();
        runtime.main_model = "running".into();
    }
    apply_worker_envelope(
        &state,
        &envelope(
            "tile_update",
            json!({
                "job_id": "photo-job",
                "phase": "completed",
                "completed_tiles": 28,
                "total_tiles": 96,
                "output_x": 0,
                "output_y": 0,
                "output_width": 64,
                "output_height": 256,
                "image_width": 2560,
                "image_height": 1920
            }),
        ),
    )
    .unwrap();
    let runtime = lock(&state.runtime).unwrap();
    assert_eq!(runtime.tiles_completed, 28);
    assert_eq!(runtime.tiles_total, 96);
}

#[test]
fn cancelling_one_batch_photo_after_step_release_and_restarting_engine_keeps_pair_previews_live() {
    let directory = tempfile::tempdir().unwrap();
    let state =
        Arc::new(AppState::from_paths(crate::paths::AppPaths::under(directory.path())).unwrap());
    {
        let mut runtime = lock(&state.runtime).unwrap();
        runtime.comparison_pair = crate::types::ComparisonPair {
            media_id: "four_children".into(),
            generation: 3,
            showing: crate::types::ComparisonSlot {
                target_id: "lone-job#0".into(),
                output_path: "/steps/0.png".into(),
                preview_data_url: "preview://step0".into(),
                ..Default::default()
            },
            against: crate::types::ComparisonSlot {
                target_id: "original".into(),
                ..Default::default()
            },
            region_request_id: 0,
        };
        runtime.last_steps = Some(crate::types::LastSteps {
            job_id: "lone-job".into(),
            media_id: "four_children".into(),
            steps: Vec::new(),
            directory: directory.path().join("steps"),
        });
        // Starting the next batch releases step results while keeping generation monotonic.
        crate::step_results::release_locked(&mut runtime, None, true);
        assert!(runtime.comparison_pair.media_id.is_empty());
        assert_eq!(runtime.comparison_pair.generation, 3);

        // After cancelling four_children during step 1, four_children asks for its earlier output
        // (generation 4), still waiting for preview_ready when the cancelled worker restarts.
        runtime.comparison_pair = crate::types::ComparisonPair {
            media_id: "four_children".into(),
            generation: 4,
            showing: crate::types::ComparisonSlot {
                target_id: "job-prev".into(),
                output_path: "/out/four_prev.png".into(),
                ..Default::default()
            },
            against: crate::types::ComparisonSlot {
                target_id: "original".into(),
                ..Default::default()
            },
            region_request_id: 0,
        };
        runtime.worker = "unavailable".into();
    }

    let (sender, sent) = std::sync::mpsc::channel();
    *lock(&state.worker.sender).unwrap() = Some(sender);
    apply_worker_envelope(
        &state,
        &envelope(
            "engine_info",
            json!({
                "protocol_version": 1,
                "minimum_protocol_version": 1,
                "engine_id": "e",
                "engine_version": "1",
                "features": [],
                "model_formats": [],
                "video_engines": []
            }),
        ),
    )
    .unwrap();
    let messages: Vec<Value> = sent
        .try_iter()
        .map(|line| serde_json::from_str::<Value>(&line).unwrap())
        .collect();
    let resent = messages
        .iter()
        .find(|msg| msg["type"] == "preview_request" && msg["data"]["slot"] == "showing")
        .expect("replacement engine must receive pending pair preview_request");
    assert_eq!(resent["data"]["generation"], 4);
    assert_eq!(resent["data"]["target_id"], "job-prev");
    assert_eq!(resent["data"]["image_path"], "/out/four_prev.png");
}

#[test]
fn hipc_engine_info_rerequests_loading_compare_slots_after_restart() {
    let directory = tempfile::tempdir().unwrap();
    let state =
        Arc::new(AppState::from_paths(crate::paths::AppPaths::under(directory.path())).unwrap());
    let photo = directory.path().join("photo.png");
    std::fs::write(&photo, b"pixels").unwrap();
    state.grants.grant_media_file(&photo);
    {
        let db = lock(&state.database).unwrap();
        db.insert_media("m1", photo.to_str().unwrap(), "photo.png", "image")
            .unwrap();
    }
    *lock(&state.engine).unwrap() = Some(EngineInfo {
        protocol_version: 1,
        minimum_protocol_version: 1,
        engine_id: "e".into(),
        engine_version: "1".into(),
        features: vec!["compare_regions".into()],
        model_formats: Vec::new(),
        video_engines: Vec::new(),
    });
    let (old_sender, _old_rx) = mpsc::channel();
    *lock(&state.worker.sender).unwrap() = Some(old_sender);

    crate::commands::request_compare_checked(
        &state,
        &[crate::compare::ComparePick::Original {
            media_id: "m1".into(),
        }],
    )
    .unwrap();
    assert_eq!(
        lock(&state.runtime).unwrap().compare.slots[0].status,
        crate::compare::CompareStatus::Loading
    );

    // Engine dies and a replacement sends engine_info.
    let (new_sender, new_rx) = mpsc::channel();
    *lock(&state.worker.sender).unwrap() = Some(new_sender);
    apply_worker_envelope(
        &state,
        &envelope(
            "engine_info",
            json!({
                "protocol_version": 1,
                "minimum_protocol_version": 1,
                "engine_id": "e",
                "engine_version": "1",
                "features": ["compare_regions"],
                "model_formats": [],
                "video_engines": []
            }),
        ),
    )
    .unwrap();
    let messages: Vec<Value> = new_rx
        .try_iter()
        .map(|line| serde_json::from_str::<Value>(&line).unwrap())
        .collect();
    let resent = messages
        .iter()
        .find(|msg| msg["type"] == "preview_request" && msg["data"]["slot"] == "slot1");
    assert!(
        resent.is_some(),
        "replacement engine must re-request Loading Compare slots; got {messages:?}"
    );
}

#[test]
fn hipc_give_up_on_engine_fails_loading_compare_and_pair_slots() {
    let directory = tempfile::tempdir().unwrap();
    let state =
        Arc::new(AppState::from_paths(crate::paths::AppPaths::under(directory.path())).unwrap());
    let photo = directory.path().join("photo.png");
    std::fs::write(&photo, b"pixels").unwrap();
    state.grants.grant_media_file(&photo);
    {
        let db = lock(&state.database).unwrap();
        db.insert_media("m1", photo.to_str().unwrap(), "photo.png", "image")
            .unwrap();
    }
    *lock(&state.engine).unwrap() = Some(EngineInfo {
        protocol_version: 1,
        minimum_protocol_version: 1,
        engine_id: "e".into(),
        engine_version: "1".into(),
        features: vec!["compare_regions".into()],
        model_formats: Vec::new(),
        video_engines: Vec::new(),
    });
    let (sender, _rx) = mpsc::channel();
    *lock(&state.worker.sender).unwrap() = Some(sender);
    crate::commands::request_compare_checked(
        &state,
        &[crate::compare::ComparePick::Original {
            media_id: "m1".into(),
        }],
    )
    .unwrap();
    lock(&state.runtime).unwrap().comparison_pair = crate::types::ComparisonPair {
        media_id: "m1".into(),
        generation: 1,
        showing: crate::types::ComparisonSlot {
            target_id: "job-1".into(),
            output_path: "/out/a.png".into(),
            ..Default::default()
        },
        against: crate::types::ComparisonSlot::default(),
        region_request_id: 0,
    };

    mark_engine_unavailable(&state, "The engine stopped repeatedly.".into());
    let runtime = lock(&state.runtime).unwrap();
    assert_eq!(
        runtime.compare.slots[0].status,
        crate::compare::CompareStatus::Error,
        "Compare slot must not stay Loading when engine gives up"
    );
    assert!(
        !runtime.comparison_pair.showing.error.is_empty(),
        "comparison_pair showing slot must fail when engine gives up"
    );
}

#[test]
fn engine_ready_retries_errored_compare_slots() {
    let directory = tempfile::tempdir().unwrap();
    let state =
        Arc::new(AppState::from_paths(crate::paths::AppPaths::under(directory.path())).unwrap());
    let photo = directory.path().join("photo.png");
    std::fs::write(&photo, b"pixels").unwrap();
    state.grants.grant_media_file(&photo);
    {
        let db = lock(&state.database).unwrap();
        db.insert_media("m1", photo.to_str().unwrap(), "photo.png", "image")
            .unwrap();
    }
    *lock(&state.engine).unwrap() = Some(EngineInfo {
        protocol_version: 1,
        minimum_protocol_version: 1,
        engine_id: "e".into(),
        engine_version: "1".into(),
        features: vec!["compare_regions".into()],
        model_formats: Vec::new(),
        video_engines: Vec::new(),
    });
    let (old_sender, _old_rx) = mpsc::channel();
    *lock(&state.worker.sender).unwrap() = Some(old_sender);

    crate::commands::request_compare_checked(
        &state,
        &[crate::compare::ComparePick::Original {
            media_id: "m1".into(),
        }],
    )
    .unwrap();
    mark_engine_unavailable(&state, "The engine stopped repeatedly.".into());
    assert_eq!(
        lock(&state.runtime).unwrap().compare.slots[0].status,
        crate::compare::CompareStatus::Error
    );

    let (new_sender, new_rx) = mpsc::channel();
    *lock(&state.worker.sender).unwrap() = Some(new_sender);
    apply_worker_envelope(
        &state,
        &envelope(
            "engine_info",
            json!({
                "protocol_version": 1,
                "minimum_protocol_version": 1,
                "engine_id": "e",
                "engine_version": "1",
                "features": ["compare_regions"],
                "model_formats": [],
                "video_engines": []
            }),
        ),
    )
    .unwrap();
    let messages: Vec<Value> = new_rx
        .try_iter()
        .map(|line| serde_json::from_str::<Value>(&line).unwrap())
        .collect();
    let resent = messages
        .iter()
        .find(|msg| msg["type"] == "preview_request" && msg["data"]["slot"] == "slot1");
    assert!(
        resent.is_some(),
        "replacement engine must re-request Error Compare slots; got {messages:?}"
    );
    let runtime = lock(&state.runtime).unwrap();
    assert_eq!(
        runtime.compare.slots[0].status,
        crate::compare::CompareStatus::Loading
    );
    assert!(runtime.compare.slots[0].error.is_empty());
}

#[test]
fn hipc_engine_exit_wakes_scan_check_and_model_speeds_and_clears_patch() {
    let directory = tempfile::tempdir().unwrap();
    let state =
        Arc::new(AppState::from_paths(crate::paths::AppPaths::under(directory.path())).unwrap());
    let video = directory.path().join("clip.mpg");
    std::fs::write(&video, b"x").unwrap();
    state.grants.grant_media_file(&video);
    lock(&state.database)
        .unwrap()
        .insert_media("v1", video.to_str().unwrap(), "clip.mpg", "video")
        .unwrap();
    *lock(&state.engine).unwrap() = Some(EngineInfo {
        protocol_version: 1,
        minimum_protocol_version: 1,
        engine_id: "e".into(),
        engine_version: "1".into(),
        features: vec![crate::scan_check::FEATURE.into(), "model_speeds".into()],
        model_formats: Vec::new(),
        video_engines: Vec::new(),
    });
    let (sender, rx) = mpsc::channel();
    *lock(&state.worker.sender).unwrap() = Some(sender);

    // Put a patch slot in "running" state to verify exit clears it even without restart.
    {
        let mut runtime = lock(&state.runtime).unwrap();
        let mut patches = crate::types::Patches::default();
        patches.a.state = "running".into();
        runtime.patches = Some(patches);
    }

    let state_scan = Arc::clone(&state);
    let scan_thread = std::thread::spawn(move || {
        let start = Instant::now();
        let answer =
            crate::scan_check::scan_check_for(&state_scan, "v1", Duration::from_secs(4)).unwrap();
        (answer, start.elapsed())
    });

    // Wait until scan_check_request is actually sent, then simulate engine exit.
    let _req = rx.recv_timeout(Duration::from_secs(2)).unwrap();
    clear_pending_on_engine_exit(&state);

    let (answer, elapsed) = scan_thread.join().unwrap();
    assert!(answer.is_none());
    assert!(
        elapsed < Duration::from_secs(1),
        "scan_check hung for {elapsed:?} after engine exit instead of waking immediately"
    );
    assert_eq!(
        lock(&state.runtime)
            .unwrap()
            .patches
            .as_ref()
            .unwrap()
            .a
            .state,
        "idle",
        "patch state must not stay running after engine exit"
    );
}

#[test]
fn hipc_forced_cancel_timeout_of_one_batch_photo_leaves_other_batch_photos_queued() {
    let directory = tempfile::tempdir().unwrap();
    let state = batch_state(directory.path());
    ready_for_batches(&state);
    let (sender, receiver) = mpsc::channel();
    *lock(&state.worker.sender).unwrap() = Some(sender);
    assert!(begin_dispatch(&state, true).unwrap());
    let _ = receiver.try_recv().unwrap();
    apply_worker_envelope(&state, &envelope("job_started", json!({"job_id": "a"}))).unwrap();

    // User cancels ONLY photo "a"; "b" and "c" are supposed to stay queued.
    crate::commands::cancel_jobs_for_media_checked(&state, "a", false).unwrap();
    let _cancel = receiver.try_recv().unwrap();

    // Engine hangs past CANCEL_GRACE and supervisor forces restart.
    let forced = {
        let cancellation = lock(&state.worker.cancellation).unwrap();
        forced_cancel_jobs(&cancellation)
    };
    let active_ids = vec!["a".into(), "b".into(), "c".into()];
    settle_stopped_jobs(
        &lock(&state.database).unwrap(),
        &active_ids,
        &forced,
        "The engine exited.",
    );
    assert_eq!(status(&state, "a"), "cancelled");
    assert_eq!(
        status(&state, "b"),
        "queued",
        "uncancelled batch photo b must stay queued, not be marked cancelled"
    );
    assert_eq!(
        status(&state, "c"),
        "queued",
        "uncancelled batch photo c must stay queued, not be marked cancelled"
    );
    lock(&state.worker.cancellation).unwrap().finish().unwrap();
}

#[test]
fn hipc_stray_benchmark_tile_and_benchmark_preview_are_rejected() {
    let directory = tempfile::tempdir().unwrap();
    let state =
        Arc::new(AppState::from_paths(crate::paths::AppPaths::under(directory.path())).unwrap());
    for msg_type in ["benchmark_tile", "benchmark_preview"] {
        let accepted = accept_envelope(
            &state,
            &envelope(msg_type, json!({"job_id": "stray-bench-job"})),
        )
        .unwrap();
        assert!(
            !accepted,
            "{msg_type} for unknown/finished job must be rejected as stale"
        );
    }
}

#[test]
fn hipc_stale_preview_ready_does_not_leak_files_in_preview_root() {
    let directory = tempfile::tempdir().unwrap();
    let state =
        Arc::new(AppState::from_paths(crate::paths::AppPaths::under(directory.path())).unwrap());
    // Minimal valid-ish bytes encoded as base64 (save_jpeg_base64 writes decoded bytes).
    let encoded = "SGVsbG8gSlBFRw==";
    apply_worker_envelope(
        &state,
        &envelope(
            "preview_ready",
            json!({
                "image_path": "/out/unmatched.png",
                "jpeg_base64": encoded,
                "comparison": true,
                "slot": "showing",
                "generation": 999,
                "target_id": "stale-job"
            }),
        ),
    )
    .unwrap();
    let files: Vec<_> = std::fs::read_dir(&state.paths.preview_root)
        .into_iter()
        .flatten()
        .flatten()
        .collect();
    assert!(
        files.is_empty(),
        "stale preview_ready leaked files into preview_root: {files:?}"
    );
}

#[test]
fn hipc_cancel_queue_after_single_photo_cancel_cancels_remaining_batch() {
    let directory = tempfile::tempdir().unwrap();
    let state = batch_state(directory.path());
    ready_for_batches(&state);
    let (sender, receiver) = mpsc::channel();
    *lock(&state.worker.sender).unwrap() = Some(sender);
    assert!(begin_dispatch(&state, true).unwrap());
    let _ = receiver.try_recv().unwrap();
    apply_worker_envelope(&state, &envelope("job_started", json!({"job_id": "a"}))).unwrap();

    // User cancels ONLY "a" first.
    crate::commands::cancel_jobs_for_media_checked(&state, "a", false).unwrap();
    let first: Value = serde_json::from_str(&receiver.try_recv().unwrap()).unwrap();
    assert_eq!(first["data"]["job_id"], "a");
    assert!(first["data"].get("whole_batch").is_none());

    // Now user clicks "Cancel queue" while "a" is still cancelling.
    crate::commands::cancel_jobs_checked(&state, false).unwrap();
    let second = receiver
        .try_recv()
        .ok()
        .map(|raw| serde_json::from_str::<Value>(&raw).unwrap());
    assert!(
        second
            .as_ref()
            .is_some_and(|msg| msg["type"] == "cancel_request" && msg["data"]["whole_batch"] == true),
        "Cancel queue must send whole_batch: true even if active photo is already cancelling; got {second:?}"
    );
    assert_eq!(status(&state, "b"), "cancelling");
    assert_eq!(status(&state, "c"), "cancelling");
    {
        let cancellation = lock(&state.worker.cancellation).unwrap();
        assert!(cancellation.is_cancelling("b"));
        assert!(cancellation.is_cancelling("c"));
    }
    lock(&state.worker.cancellation).unwrap().finish().unwrap();
}

#[test]
fn hipc_start_jobs_clears_stale_queue_pause_so_new_jobs_dispatch() {
    let directory = tempfile::tempdir().unwrap();
    let root = directory.path();
    let state = ready_to_start(root);
    choose_output(&state, &root.join("out"));
    let (sender, receiver) = mpsc::channel();
    *lock(&state.worker.sender).unwrap() = Some(sender);

    set_queue_paused_locked(&state, true);
    crate::commands::start_jobs_checked(&state, start_into(&root.join("out"))).unwrap();
    assert!(
        !state.worker.queue_paused.load(Ordering::SeqCst),
        "starting new jobs must clear stale queue_paused so the new run dispatches"
    );
    assert!(begin_dispatch(&state, false).unwrap());
    assert!(receiver.try_recv().is_ok());
    lock(&state.worker.cancellation).unwrap().finish().unwrap();
}

#[test]
fn hipc_app_restart_mid_queue_interrupts_running_and_resumes_queued() {
    let directory = tempfile::tempdir().unwrap();
    let root = directory.path();
    {
        let state = ready_to_start(root);
        let photo_b = root.join("photos").join("b.png");
        std::fs::write(&photo_b, b"source-b").unwrap();
        let db = lock(&state.database).unwrap();
        db.insert_media("b", photo_b.to_str().unwrap(), "b.png", "image")
            .unwrap();
        db.update_media_probe(
            photo_b.to_str().unwrap(),
            "image",
            200,
            150,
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
        let model = state.model_root().join("hat.pth");
        let req_a = json!({
            "type": "job_request",
            "data": {
                "job_id": "job-running",
                "image_path": root.join("photos").join("a.png"),
                "model_path": model,
                "output_path": root.join("out").join("a.png"),
            }
        });
        let req_b = json!({
            "type": "job_request",
            "data": {
                "job_id": "job-queued",
                "image_path": photo_b,
                "model_path": model,
                "output_path": root.join("out").join("b.png"),
            }
        });
        db.insert_job("job-running", "a", &req_a.to_string())
            .unwrap();
        db.set_job_status("job-running", "running").unwrap();
        db.insert_job("job-queued", "b", &req_b.to_string())
            .unwrap();
    }

    // Reopen AppState to simulate app restart after quit mid-queue.
    let reopened = Arc::new(AppState::from_paths(crate::paths::AppPaths::under(root)).unwrap());
    assert_eq!(status(&reopened, "job-running"), "interrupted");
    assert_eq!(status(&reopened, "job-queued"), "queued");
    assert_eq!(lock(&reopened.runtime).unwrap().resumed_queued_jobs, 1);

    // Grants & output folder restored for queued job, engine becomes ready -> auto-resumes queued only.
    std::fs::create_dir_all(root.join("out")).unwrap();
    reopened.grants.grant_output_folder(&root.join("out"));
    reopened
        .grants
        .grant_media_file(&root.join("photos").join("b.png"));
    lock(&reopened.runtime).unwrap().worker = "ready".into();
    let (sender, receiver) = mpsc::channel();
    *lock(&reopened.worker.sender).unwrap() = Some(sender);
    assert!(begin_dispatch(&reopened, false).unwrap());
    let sent: Value = serde_json::from_str(&receiver.try_recv().unwrap()).unwrap();
    assert_eq!(sent["data"]["job_id"], "job-queued");
    assert_eq!(status(&reopened, "job-running"), "interrupted");
    lock(&reopened.worker.cancellation)
        .unwrap()
        .finish()
        .unwrap();
}

#[test]
fn hipc_remove_media_refuses_running_and_waiting_photos() {
    let directory = tempfile::tempdir().unwrap();
    let state = batch_state(directory.path());
    ready_for_batches(&state);
    // Add a 4th photo "d" that will NOT be part of the 3-photo batch (separate job queued later).
    let d_photo = directory.path().join("d.png");
    std::fs::write(&d_photo, b"pixels-d").unwrap();
    state.grants.grant_media_file(&d_photo);
    {
        let db = lock(&state.database).unwrap();
        db.insert_media("d", d_photo.to_str().unwrap(), "d.png", "image")
            .unwrap();
    }

    let (sender, receiver) = mpsc::channel();
    *lock(&state.worker.sender).unwrap() = Some(sender);
    assert!(begin_dispatch(&state, true).unwrap());
    let _ = receiver.try_recv().unwrap();
    apply_worker_envelope(&state, &envelope("job_started", json!({"job_id": "a"}))).unwrap();

    // Queue a non-batch job for "d" while batch [a, b, c] is active.
    lock(&state.database)
        .unwrap()
        .insert_job("d", "d", "{}")
        .unwrap();

    // Removing active running photo "a" or active-batch photo "b" is refused.
    assert!(crate::commands::remove_media_checked(&state, "a").is_err());
    assert!(crate::commands::remove_media_checked(&state, "b").is_err());

    // Taking the separate waiting job out of the queue lets its media be removed.
    assert!(crate::commands::remove_media_checked(&state, "d").is_err());
    crate::commands::remove_queued_checked(&state, "d").unwrap();
    crate::commands::remove_media_checked(&state, "d").unwrap();
    let db = lock(&state.database).unwrap();
    assert!(db.get_media("d").unwrap().is_none());
    assert!(!db.job_is_queued("d").unwrap());
    drop(db);
    lock(&state.worker.cancellation).unwrap().finish().unwrap();
}

#[test]
fn hipc_late_events_after_cancel_and_unknown_job_id_are_rejected() {
    let directory = tempfile::tempdir().unwrap();
    let state = batch_state(directory.path());
    ready_for_batches(&state);
    let (sender, receiver) = mpsc::channel();
    *lock(&state.worker.sender).unwrap() = Some(sender);
    assert!(begin_dispatch(&state, false).unwrap());
    let _ = receiver.try_recv().unwrap();
    apply_worker_envelope(&state, &envelope("job_started", json!({"job_id": "a"}))).unwrap();
    apply_worker_envelope(&state, &envelope("job_cancelled", json!({"job_id": "a"}))).unwrap();
    lock(&state.worker.cancellation)
        .unwrap()
        .finish_member("a")
        .unwrap();

    // Late tile_update, progress, and job_completed for already-cancelled job "a" are rejected.
    let output_a = directory.path().join("out").join("a.png");
    for stray in [
        envelope(
            "tile_update",
            json!({"job_id": "a", "completed_tiles": 2, "total_tiles": 4}),
        ),
        envelope("progress", json!({"job_id": "a", "percentage": 50})),
        envelope(
            "job_completed",
            json!({"job_id": "a", "output_path": output_a}),
        ),
        envelope(
            "progress",
            json!({"job_id": "unknown-job-id", "percentage": 10}),
        ),
    ] {
        assert!(
            !accept_envelope(&state, &stray).unwrap(),
            "stray/late event {} must be rejected",
            stray.message_type
        );
    }
    assert_eq!(status(&state, "a"), "cancelled");
}

#[test]
fn crop_answers_that_leave_the_zoom_soft_are_kept_for_a_report() {
    use crate::compare::RegionOutcome;
    let trace = crate::crop_trace::CropTrace::default();
    let data =
        json!({"slot": "original", "error_message": "Image exceeds the Compare cache budget"});
    trace_region_answer(&trace, &data, false, &RegionOutcome::Applied);
    trace_region_answer(&trace, &data, false, &RegionOutcome::Old);
    trace_region_answer(&trace, &data, true, &RegionOutcome::EngineFailed);
    trace_region_answer(
        &trace,
        &json!({"slot": "showing"}),
        false,
        &RegionOutcome::StoreFailed("access denied".into()),
    );
    let summary = trace.summary();
    assert_eq!(summary["counts"]["engine_ready"], 3);
    assert_eq!(summary["counts"]["applied"], 1);
    assert_eq!(summary["counts"]["answer_old"], 1);
    let recent: Vec<&str> = summary["recent"]
        .as_array()
        .unwrap()
        .iter()
        .map(|line| line.as_str().unwrap())
        .collect();
    assert_eq!(recent.len(), 2, "{recent:?}");
    assert!(recent[0].ends_with("engine_failed: original: Image exceeds the Compare cache budget"));
    assert!(recent[1].ends_with("store_failed: showing: access denied"));
}

// The save contract: a photo's result is shown from the moment the engine holds it in memory,
// by its job id, and the job ends only when its file is in place.

/// One photo job "a" on screen, sent alone (not as a batch).
fn running_photo(directory: &std::path::Path) -> Arc<AppState> {
    let state = batch_state(directory);
    let mut runtime = lock(&state.runtime).unwrap();
    runtime.worker = "ready".into();
    runtime.active_job_id = "a".into();
    drop(runtime);
    state
}

/// The engine's status as job `id`'s result begins to be written (`emit_save_status`).
fn writing(id: &str) -> WorkerEnvelope {
    envelope(
        "engine_status",
        json!({"job_id": id, "message": "Writing a 6,400 × 4,268 PNG (27 MP)."}),
    )
}

fn picture_ready(id: &str) -> WorkerEnvelope {
    envelope(
        "result_picture_ready",
        json!({"job_id": id, "width": 6400, "height": 4268}),
    )
}

/// The engine's answer to a preview_request by job id: the picture, with no path.
fn picture_preview(id: &str, bytes: &[u8]) -> WorkerEnvelope {
    envelope(
        "preview_ready",
        json!({"job_id": id, "image_path": "", "width": 6400, "height": 4268,
               "preview_width": 2048, "preview_height": 1366,
               "jpeg_base64": base64::engine::general_purpose::STANDARD.encode(bytes)}),
    )
}

fn preview_bytes(state: &AppState, url: &str) -> Option<Vec<u8>> {
    let path = crate::preview_cache::confined_preview_path(&state.paths.preview_root, url)?;
    std::fs::read(path).ok()
}

fn preview_files(state: &AppState) -> usize {
    std::fs::read_dir(&state.paths.preview_root)
        .into_iter()
        .flatten()
        .flatten()
        .count()
}

#[test]
fn the_shown_photo_s_finished_picture_is_asked_for_by_its_job_id() {
    let directory = tempfile::tempdir().unwrap();
    let state = running_batch(directory.path());
    assert!(accept_envelope(&state, &envelope("job_started", json!({"job_id": "a"}))).unwrap());
    assert!(accept_envelope(&state, &writing("a")).unwrap());
    assert!(accept_envelope(&state, &picture_ready("a")).unwrap());
    let request = saving_preview_request(&state, &picture_ready("a"));
    assert_eq!(
        request,
        Some(json!({"type": "preview_request", "data": {
            "job_id": "a", "max_dimension": RESULT_PREVIEW_MAX_DIMENSION
        }}))
    );
    assert!(protocol_validator().is_valid(&request.unwrap()));
    // Overlapped saves: the next photo starts while "a" is still being written. "a" is off
    // screen from then on, and nothing would show its picture.
    assert!(accept_envelope(&state, &envelope("job_started", json!({"job_id": "b"}))).unwrap());
    assert!(accept_envelope(&state, &picture_ready("a")).unwrap());
    assert_eq!(saving_preview_request(&state, &picture_ready("a")), None);
    // The picture of a job the host never sent is ignored; nothing is asked for it.
    assert!(!accept_envelope(&state, &picture_ready("ghost")).unwrap());
    assert_eq!(
        saving_preview_request(&state, &picture_ready("ghost")),
        None
    );
    assert!(lock(&state.runtime)
        .unwrap()
        .saving
        .iter()
        .all(|entry| entry.job_id != "ghost"));
}

#[test]
fn a_saving_photo_is_listed_by_its_job_until_its_file_is_in_place() {
    let directory = tempfile::tempdir().unwrap();
    let state = running_photo(directory.path());
    let output = directory
        .path()
        .join("out")
        .join("a.png")
        .to_string_lossy()
        .into_owned();
    let apply = |message: WorkerEnvelope| apply_worker_envelope(&state, &message).unwrap();
    let saving = || lock(&state.runtime).unwrap().saving.clone();
    apply(envelope("job_started", json!({"job_id": "a"})));
    assert!(saving().is_empty());
    apply(writing("a"));
    assert_eq!(
        saving(),
        [crate::types::SavingResult {
            job_id: "a".into(),
            ..Default::default()
        }]
    );
    apply(picture_ready("a"));
    assert_eq!((saving()[0].width, saving()[0].height), (6400, 4268));
    apply(picture_preview("a", b"the picture in memory"));
    let entry = saving()[0].clone();
    assert_eq!((entry.preview_width, entry.preview_height), (2048, 1366));
    assert_eq!(
        preview_bytes(&state, &entry.preview_url).as_deref(),
        Some(b"the picture in memory".as_slice())
    );
    {
        // The job's own: not a finished result, not a comparison found by its empty path.
        let runtime = lock(&state.runtime).unwrap();
        assert!(runtime.result_preview_data_url.is_empty());
        assert!(runtime.comparison_preview_data_url.is_empty());
        assert!(runtime.comparison_error.is_empty());
        // The folder sweep keeps it while it is shown.
        let database = lock(&state.database).unwrap();
        crate::preview_cache::sweep_unreferenced(
            &state.paths.preview_root,
            &database,
            Some(&runtime),
        )
        .unwrap();
    }
    assert!(preview_bytes(&state, &entry.preview_url).is_some());
    // A window that reloads while the file is written finds the save in the snapshot.
    assert_eq!(state.snapshot().unwrap().runtime.saving, saving());

    apply(envelope(
        "job_completed",
        json!({"job_id": "a", "output_path": output}),
    ));
    assert!(saving().is_empty());
    // The finished picture stays on screen until the saved file's own preview replaces it.
    let shown = lock(&state.runtime)
        .unwrap()
        .result_preview_data_url
        .clone();
    assert_eq!(shown, entry.preview_url);
    assert!(preview_bytes(&state, &shown).is_some());
    apply(envelope(
        "preview_ready",
        json!({"image_path": output, "width": 6400, "height": 4268,
               "jpeg_base64": base64::engine::general_purpose::STANDARD.encode(b"the saved file")}),
    ));
    let shown = lock(&state.runtime)
        .unwrap()
        .result_preview_data_url
        .clone();
    assert_eq!(
        preview_bytes(&state, &shown).as_deref(),
        Some(b"the saved file".as_slice())
    );
    assert_eq!(preview_bytes(&state, &entry.preview_url), None);
}

#[test]
fn overlapping_saves_keep_their_own_state_by_job_id() {
    let directory = tempfile::tempdir().unwrap();
    let state = running_batch(directory.path());
    let output = |id: &str| {
        directory
            .path()
            .join("out")
            .join(format!("{id}.png"))
            .to_string_lossy()
            .into_owned()
    };
    let apply = |message: WorkerEnvelope| apply_worker_envelope(&state, &message).unwrap();
    let ids = || -> Vec<String> {
        lock(&state.runtime)
            .unwrap()
            .saving
            .iter()
            .map(|entry| entry.job_id.clone())
            .collect()
    };
    apply(envelope("job_started", json!({"job_id": "a"})));
    apply(writing("a"));
    // "b" starts before "a" is written; "a"'s picture and end come after that.
    apply(envelope("job_started", json!({"job_id": "b"})));
    apply(picture_ready("a"));
    assert_eq!(ids(), ["a"]);
    assert_eq!(lock(&state.runtime).unwrap().saving[0].width, 6400);
    apply(writing("b"));
    assert_eq!(ids(), ["a", "b"]);
    apply(envelope(
        "job_completed",
        json!({"job_id": "a", "output_path": output("a")}),
    ));
    assert_eq!(ids(), ["b"]);
    assert_eq!(status(&state, "a"), "completed");
    {
        let runtime = lock(&state.runtime).unwrap();
        assert_eq!(runtime.active_job_id, "b");
        assert!(runtime.result_preview_data_url.is_empty());
    }
    // A picture answered for "a" after it ended is kept nowhere.
    apply(picture_preview("a", b"late"));
    assert_eq!(preview_files(&state), 0);
    assert_eq!(ids(), ["b"]);
    apply(envelope(
        "job_failed",
        json!({"job_id": "b", "error_message": "The disk went away."}),
    ));
    assert!(ids().is_empty());
}

#[test]
fn a_picture_answered_by_job_id_is_never_matched_by_its_empty_path() {
    let directory = tempfile::tempdir().unwrap();
    let state =
        Arc::new(AppState::from_paths(crate::paths::AppPaths::under(directory.path())).unwrap());
    // Nothing runs, nothing is compared: the result and comparison paths are empty, as the
    // answer's path is.
    apply_worker_envelope(&state, &picture_preview("a", b"a job's picture")).unwrap();
    apply_worker_envelope(
        &state,
        &envelope(
            "preview_failed",
            json!({"job_id": "a", "image_path": "",
                   "error_message": "That result's picture is no longer available."}),
        ),
    )
    .unwrap();
    let runtime = lock(&state.runtime).unwrap().clone();
    assert!(runtime.result_preview_data_url.is_empty());
    assert!(runtime.comparison_preview_data_url.is_empty());
    assert!(runtime.comparison_error.is_empty());
    assert!(runtime.saving.is_empty());
    assert_eq!(preview_files(&state), 0);
}

#[test]
fn a_withdrawn_or_failed_save_ends_without_a_result() {
    let directory = tempfile::tempdir().unwrap();
    let state = running_photo(directory.path());
    let apply = |message: WorkerEnvelope| apply_worker_envelope(&state, &message).unwrap();
    apply(envelope("job_started", json!({"job_id": "a"})));
    apply(writing("a"));
    apply(picture_ready("a"));
    // The engine no longer has the picture (a later photo's replaced it): the job is still
    // being saved, without a preview.
    apply(envelope(
        "preview_failed",
        json!({"job_id": "a", "image_path": "",
               "error_message": "That result's picture is no longer available."}),
    ));
    {
        let runtime = lock(&state.runtime).unwrap();
        assert_eq!(runtime.saving.len(), 1);
        assert!(runtime.saving[0].preview_url.is_empty());
        assert!(runtime.comparison_error.is_empty());
    }
    apply(picture_preview("a", b"offered while it was written"));
    let offered = lock(&state.runtime).unwrap().saving[0].preview_url.clone();
    assert!(preview_bytes(&state, &offered).is_some());
    // The rename refused: a file of that name appeared meanwhile. The job fails with no file
    // and no result, and its picture is let go.
    apply(envelope(
        "job_failed",
        json!({"job_id": "a", "error_message": "A file named \"a.png\" already exists in the output folder. Nothing was replaced, and this result was not saved."}),
    ));
    assert_eq!(state.worker.save_failures.load(Ordering::SeqCst), 1);
    let runtime = lock(&state.runtime).unwrap().clone();
    assert!(runtime.saving.is_empty());
    assert!(runtime.result_preview_data_url.is_empty());
    assert_eq!(runtime.status_title, "Could not finish");
    assert_eq!(preview_bytes(&state, &offered), None);
}

#[test]
fn the_window_learns_of_a_save_by_its_job_id() {
    let directory = tempfile::tempdir().unwrap();
    let state = running_photo(directory.path());
    let apply = |message: &WorkerEnvelope| apply_worker_envelope(&state, message).unwrap();
    apply(&envelope("job_started", json!({"job_id": "a"})));
    // The status that the write began reaches the window marked, keyed by the job.
    let mut started = writing("a");
    apply(&started);
    mark_save_start(&mut started);
    assert_eq!(started.data["saving"], true);
    assert_eq!(started.data["job_id"], "a");
    let mut other = envelope(
        "engine_status",
        json!({"job_id": "a", "message": "Preparing the model for the Neural Engine."}),
    );
    mark_save_start(&mut other);
    assert!(other.data.get("saving").is_none());
    // The picture reaches it as a preview-folder URL, without its pixels.
    apply(&picture_ready("a"));
    let mut preview = picture_preview("a", b"the picture in memory");
    apply(&preview);
    attach_preview_url_to_envelope(&state, &mut preview);
    let entry = lock(&state.runtime).unwrap().saving[0].clone();
    assert!(preview.data.get("jpeg_base64").is_none());
    assert_eq!(preview.data["preview_url"], entry.preview_url.as_str());
    assert_eq!(preview.data["job_id"], "a");
}

#[test]
fn an_engine_that_stops_ends_every_save_it_was_making() {
    let mut runtime = RuntimeStatus {
        saving: vec![
            crate::types::SavingResult {
                job_id: "a".into(),
                preview_url: "asset://localhost/a.jpg".into(),
                ..Default::default()
            },
            crate::types::SavingResult {
                job_id: "b".into(),
                ..Default::default()
            },
        ],
        ..RuntimeStatus::default()
    };
    assert_eq!(runtime.take_saving(), ["asset://localhost/a.jpg"]);
    assert!(runtime.saving.is_empty());
}

#[test]
fn the_save_status_is_the_one_the_engine_sends() {
    // Photo and edit jobs both take their save line from save_status_message.
    let engine = include_str!("../../../../src/localsr/core/output_publish.py");
    assert!(
        engine.contains(&format!("f\"{SAVE_STATUS_PREFIX}{{width:,}}")),
        "save_status_message in output_publish.py no longer starts with {SAVE_STATUS_PREFIX:?}"
    );
}

const MODEL_SPEED_BENCHMARK: &str = "benchmark-model-speeds";
const SPAN_CHECKPOINT: &str = "3a9037c36de90e7825c030176c8e193dfd7897ef4b5df91b8bdc59ffb6ab65ca";
const FBCNN_CHECKPOINT: &str = "8b0e4ef23d59cf7ac934a342cb31a17619e4fa4a0b3374a9d78c5174312387e8";
const MEASUREMENT_CATALOG: &str = "worker-catalog-revision";

fn begin_model_speed_benchmark(state: &AppState) {
    let mut runtime = lock(&state.runtime).unwrap();
    runtime.begin_active_job(MODEL_SPEED_BENCHMARK.into());
    runtime.benchmark = Some(crate::benchmark_speeds::BenchmarkProgress::new(true));
}

fn benchmark_speed_measurement() -> Value {
    json!({
        "model_id":"span_photo_x4", "device":"mps", "backend":"mps+coreml", "precision":"float32",
        "model_sha256":SPAN_CHECKPOINT, "catalog_revision":MEASUREMENT_CATALOG,
        "tile":256, "halo":16, "unit":"out_mp", "seconds":0.028, "samples":3, "cv_percent":4,
        "load_seconds":1.2, "status":"ok", "neural_engine":true, "measured_at":1234
    })
}

fn benchmark_measurement_event(row: Value) -> WorkerEnvelope {
    envelope(
        "benchmark_model_speed",
        json!({"job_id": MODEL_SPEED_BENCHMARK, "measurement": row}),
    )
}

fn benchmark_speed_completion(rows: Option<Value>) -> WorkerEnvelope {
    let mut result = json!({
        "workload_version": "localsr-benchmark-v3.1", "backend": "mps",
        "device": "mps", "model_id": "span_photo_x4", "model_name": "SPAN",
        "scale": 4, "input_width": 256, "input_height": 256, "warmup_count": 1,
        "measured_frame_count": 3, "median_inference_ms": 10, "p95_inference_ms": 11,
        "end_to_end_fps": 10, "processed_megapixels_per_second": 5, "total_elapsed_seconds": 8,
        "peak_memory_bytes": null, "score": 1000
    });
    if let Some(rows) = rows {
        result["model_speeds"] = rows;
    }
    envelope(
        "benchmark_completed",
        json!({"job_id": MODEL_SPEED_BENCHMARK, "result": result}),
    )
}

#[test]
fn benchmark_model_speed_stores_only_valid_catalog_events_as_they_arrive() {
    let directory = tempfile::tempdir().unwrap();
    let state =
        Arc::new(AppState::from_paths(crate::paths::AppPaths::under(directory.path())).unwrap());
    let good = benchmark_speed_measurement();
    let event = benchmark_measurement_event(good.clone());
    let stray_was_accepted = accept_envelope(&state, &event).unwrap();
    begin_model_speed_benchmark(&state);
    for (field, value) in [
        ("status", json!("route_rejected")),
        ("model_id", json!("external-checkpoint")),
        ("model_sha256", json!("wrong-checksum")),
        ("model_sha256", Value::Null),
        ("seconds", json!(0)),
    ] {
        let mut invalid = good.clone();
        invalid[field] = value;
        accept_envelope(&state, &benchmark_measurement_event(invalid)).unwrap();
    }
    assert!(lock(&state.database)
        .unwrap()
        .speed_rows()
        .unwrap()
        .is_empty());
    assert!(accept_envelope(&state, &event).unwrap());
    let rows = lock(&state.database).unwrap().speed_rows().unwrap();
    assert_eq!(rows.len(), 1);
    let row = &rows[0];
    assert_eq!(row.key.model_sha256, SPAN_CHECKPOINT);
    assert_eq!(
        row.context.catalog_revision.as_deref(),
        Some(MEASUREMENT_CATALOG)
    );
    assert_eq!(row.source, crate::speeds::MeasuredSource::Benchmark);
    assert_eq!(
        (row.seconds, row.measured_at, row.samples),
        (0.028, 1234, 1)
    );
    assert_eq!(row.key.backend, "mps+coreml");
    assert!(!stray_was_accepted);
    assert!(should_emit_state_changed("benchmark_model_speed"));
    assert!(lock(&state.latest_benchmark).unwrap().is_none());
}

#[test]
fn benchmark_model_speed_keeps_finished_measurements_when_cancelled_without_saving_score() {
    let directory = tempfile::tempdir().unwrap();
    let paths = crate::paths::AppPaths::under(directory.path());
    let state = Arc::new(AppState::from_paths(paths).unwrap());
    begin_model_speed_benchmark(&state);
    let mut gpu = benchmark_speed_measurement();
    gpu["neural_engine"] = json!(false);
    gpu["backend"] = json!("mps");
    assert!(accept_envelope(&state, &benchmark_measurement_event(gpu)).unwrap());
    assert!(accept_envelope(
        &state,
        &benchmark_measurement_event(benchmark_speed_measurement()),
    )
    .unwrap());
    assert!(accept_envelope(
        &state,
        &envelope(
            "benchmark_cancelled",
            json!({"job_id": MODEL_SPEED_BENCHMARK}),
        )
    )
    .unwrap());
    let late = accept_envelope(
        &state,
        &benchmark_measurement_event(benchmark_speed_measurement()),
    )
    .unwrap();
    assert_eq!(
        lock(&state.database).unwrap().speed_rows().unwrap().len(),
        2
    );
    assert!(!late);
    assert!(lock(&state.latest_benchmark).unwrap().is_none());
    assert!(settings::load_benchmark(&state.paths).is_none());
    assert!(lock(&state.runtime).unwrap().active_job_id.is_empty());
}

#[test]
fn benchmark_model_speed_does_not_record_streamed_rows_again_at_completion() {
    let directory = tempfile::tempdir().unwrap();
    let state =
        Arc::new(AppState::from_paths(crate::paths::AppPaths::under(directory.path())).unwrap());
    begin_model_speed_benchmark(&state);
    let mut streamed = benchmark_speed_measurement();
    streamed["backend"] = json!("mps");
    let event = benchmark_measurement_event(streamed.clone());
    assert!(accept_envelope(&state, &event).unwrap());
    assert!(accept_envelope(&state, &event).unwrap());
    let live = lock(&state.database).unwrap().speed_rows().unwrap();
    assert_eq!(live.iter().map(|row| row.samples).collect::<Vec<_>>(), [1]);
    // The Neural Engine request fell back to the GPU. Both timings belong to the same
    // database row, while only the earlier request was already recorded.
    let mut gpu = streamed.clone();
    gpu["neural_engine"] = json!(false);
    let mut terminal_only = gpu.clone();
    terminal_only["model_id"] = json!("fbcnn_color");
    terminal_only["model_sha256"] = json!(FBCNN_CHECKPOINT);
    let completion = benchmark_speed_completion(Some(json!([streamed, gpu, terminal_only])));
    assert!(accept_envelope(&state, &completion).unwrap());
    let rows = lock(&state.database).unwrap().speed_rows().unwrap();
    assert_eq!(rows.len(), 2);
    let saved = settings::load_benchmark(&state.paths).unwrap();
    assert_eq!(saved.score, 1000.0);
    assert_eq!(saved.model_speeds.len(), 3);
    // A second benchmark is a new sample, even if it reports the same device and model.
    begin_model_speed_benchmark(&state);
    assert!(accept_envelope(&state, &completion).unwrap());
    let after = lock(&state.database).unwrap().speed_rows().unwrap();
    assert_eq!(
        rows.iter().map(|row| row.samples).collect::<Vec<_>>(),
        [1, 2]
    );
    assert_eq!(
        after.iter().map(|row| row.samples).collect::<Vec<_>>(),
        [2, 4]
    );
}

#[test]
fn completed_benchmark_records_only_successful_catalog_model_speeds() {
    let directory = tempfile::tempdir().unwrap();
    let state =
        Arc::new(AppState::from_paths(crate::paths::AppPaths::under(directory.path())).unwrap());
    let activate = || {
        lock(&state.runtime)
            .unwrap()
            .begin_active_job(MODEL_SPEED_BENCHMARK.into());
    };
    activate();
    assert!(accept_envelope(&state, &benchmark_speed_completion(None)).unwrap());
    assert!(lock(&state.database)
        .unwrap()
        .speed_rows()
        .unwrap()
        .is_empty());
    let good = benchmark_speed_measurement();
    let mut rejected = good.clone();
    rejected["status"] = json!("route_rejected");
    rejected["device"] = json!("cuda:0");
    let mut unknown = good.clone();
    unknown["model_id"] = json!("external-checkpoint");
    let mut unverified = good.clone();
    unverified.as_object_mut().unwrap().remove("model_sha256");
    activate();
    assert!(accept_envelope(
        &state,
        &benchmark_speed_completion(Some(json!([good, rejected, unknown, unverified])))
    )
    .unwrap());
    let rows = lock(&state.database).unwrap().speed_rows().unwrap();
    assert_eq!(rows.len(), 1);
    let row = &rows[0];
    assert_eq!(row.key.model_sha256, SPAN_CHECKPOINT);
    assert_eq!(
        row.context.catalog_revision.as_deref(),
        Some(MEASUREMENT_CATALOG)
    );
    assert_eq!(row.samples, 1);
    assert_eq!(row.source, crate::speeds::MeasuredSource::Benchmark);
    assert_eq!(
        (row.seconds, row.measured_at, row.load_seconds),
        (0.028, 1234, Some(1.2))
    );
    assert_eq!(row.key.backend, "mps+coreml");
    let saved = serde_json::to_value(settings::load_benchmark(&state.paths).unwrap()).unwrap();
    assert_eq!(saved["model_speeds"][0]["seconds"], 0.028);
    assert_eq!(saved["model_speeds"][0]["model_sha256"], SPAN_CHECKPOINT);
    assert_eq!(
        saved["model_speeds"][0]["catalog_revision"],
        MEASUREMENT_CATALOG
    );
    assert!(saved["model_speeds"][3]["model_sha256"].is_null());
}

#[test]
fn apxh_03_null_metadata_keeps_the_benchmark_result_readable() {
    let result: crate::types::BenchmarkResult = serde_json::from_value(json!({
        "workload_version":"localsr-benchmark-v3.1", "backend":"mps", "device":"mps",
        "model_id":"span_photo_x4", "model_name":"SPAN", "scale":4,
        "input_width":256, "input_height":256, "warmup_count":1, "measured_frame_count":3,
        "median_inference_ms":10, "p95_inference_ms":11, "end_to_end_fps":10,
        "processed_megapixels_per_second":5, "total_elapsed_seconds":8, "score":1000,
        "model_speeds":[
            {"model_id":"span_photo_x4","device":"mps","status":"route_rejected",
                "unit":null,"backend":null,"precision":null,"tile":null,"halo":null,"samples":null,"reason":null},
            {"model_id":"fbcnn_color","device":"mps","status":"ok","unit":"out_mp",
                "backend":"mps","precision":"fp32","seconds":0.75,"samples":3,
                "model_sha256":FBCNN_CHECKPOINT}
        ]
    })).unwrap();
    assert_eq!(result.model_speeds.len(), 2);
    assert_eq!(result.model_speeds[0].model_sha256, None);
    let dir = tempfile::tempdir().unwrap();
    let state = AppState::from_paths(crate::paths::AppPaths::under(dir.path())).unwrap();
    crate::benchmark_speeds::save(&state, &result).unwrap();
    let rows = lock(&state.database).unwrap().speed_rows().unwrap();
    assert_eq!(rows.len(), 1);
    assert_eq!(rows[0].key.model_id, "fbcnn_color");
}

#[test]
fn linux_allocator_environment_sets_glibc_tunables_when_unconfigured() {
    let expected = Some((
        "GLIBC_TUNABLES",
        "glibc.malloc.mmap_max=0:glibc.malloc.trim_threshold=68719476736:glibc.malloc.top_pad=268435456:glibc.malloc.arena_max=1",
    ));
    assert_eq!(
        linux_allocator_environment([("PATH", "/usr/bin"), ("HOME", "/home/user")]),
        expected
    );
    // Empty user overrides count as unset, matching portable-copy environment checks.
    assert_eq!(
        linux_allocator_environment([("GLIBC_TUNABLES", ""), ("MALLOC_ARENA_MAX", "")]),
        expected
    );
}

#[test]
fn linux_allocator_environment_skips_when_user_set_malloc_or_glibc_tunables() {
    for name in [
        "GLIBC_TUNABLES",
        "MALLOC_MMAP_MAX_",
        "MALLOC_TRIM_THRESHOLD_",
        "MALLOC_TOP_PAD_",
        "MALLOC_ARENA_MAX",
        "MALLOC_MMAP_THRESHOLD_",
        "MALLOC_CHECK_",
        "MALLOC_PERTURB_",
    ] {
        assert_eq!(
            linux_allocator_environment([("PATH", "/usr/bin"), (name, "1")]),
            None,
            "expected {name} to suppress allocator defaults"
        );
    }
}

#[cfg(not(target_os = "linux"))]
#[test]
fn set_helper_overrides_leaves_linux_allocator_tunables_unset_on_other_oses() {
    let mut command = Command::new("engine");
    set_helper_overrides(&mut command).unwrap();
    assert!(!command.get_envs().any(|(name, _)| {
        name.to_str()
            .is_some_and(|key| key == "GLIBC_TUNABLES" || key.starts_with("MALLOC_"))
    }));
}

#[cfg(target_os = "linux")]
#[test]
fn set_helper_overrides_matches_linux_allocator_environment_decision() {
    let mut command = Command::new("engine");
    set_helper_overrides(&mut command).unwrap();
    let expected = linux_allocator_environment(env::vars_os());
    let found = command
        .get_envs()
        .find(|(name, _)| *name == "GLIBC_TUNABLES")
        .and_then(|(_, value)| value.and_then(|raw| raw.to_str()));
    assert_eq!(found, expected.map(|(_, value)| value));
}

#[test]
fn bundled_engine_executable_is_isolated_from_current_exe_in_tests() {
    let exe = env::current_exe().unwrap();
    let exe_dir = exe.parent().unwrap();
    let worker_name = if cfg!(windows) {
        "localsr-worker.exe"
    } else {
        "localsr-worker"
    };
    let engine_dir = exe_dir.join("engine");
    let fake_worker = engine_dir.join(worker_name);

    struct CleanupGuard {
        created_worker: Option<PathBuf>,
        created_dir: Option<PathBuf>,
    }
    impl Drop for CleanupGuard {
        fn drop(&mut self) {
            if let Some(worker) = &self.created_worker {
                let _ = std::fs::remove_file(worker);
            }
            if let Some(dir) = &self.created_dir {
                let _ = std::fs::remove_dir(dir);
            }
        }
    }

    let created_dir = if !engine_dir.exists() {
        std::fs::create_dir(&engine_dir).unwrap();
        Some(engine_dir.clone())
    } else {
        None
    };
    let created_worker = if !fake_worker.exists() {
        std::fs::write(&fake_worker, b"ambient-build-worker").unwrap();
        Some(fake_worker.clone())
    } else {
        None
    };
    let _guard = CleanupGuard {
        created_worker,
        created_dir,
    };

    let app = tauri::test::mock_app();
    assert_eq!(
        bundled_engine_executable(app.handle()),
        None,
        "tests must not pick up an ambient engine next to current_exe"
    );
}

#[test]
fn bundled_engine_executable_in_prefers_resource_dir_then_current_exe_parent() {
    let dir = tempfile::tempdir().unwrap();
    let res_dir = dir.path().join("resources");
    let exe_dir = dir.path().join("bin");
    let worker_name = if cfg!(windows) {
        "localsr-worker.exe"
    } else {
        "localsr-worker"
    };
    let exe_worker = exe_dir.join("engine").join(worker_name);
    std::fs::create_dir_all(exe_worker.parent().unwrap()).unwrap();
    std::fs::write(&exe_worker, b"exe-worker").unwrap();
    let fake_exe = exe_dir.join("localsr-next");

    assert_eq!(
        bundled_engine_executable_in(Some(&res_dir), Some(&fake_exe)),
        Some(exe_worker)
    );

    let res_worker = res_dir.join("engine").join(worker_name);
    std::fs::create_dir_all(res_worker.parent().unwrap()).unwrap();
    std::fs::write(&res_worker, b"res-worker").unwrap();
    assert_eq!(
        bundled_engine_executable_in(Some(&res_dir), Some(&fake_exe)),
        Some(res_worker)
    );
}

#[test]
fn lifecycle_sigkill_and_gpu_deaths_have_plain_reasons() {
    #[cfg(unix)]
    use std::os::unix::process::ExitStatusExt;
    #[cfg(windows)]
    use std::os::windows::process::ExitStatusExt;

    #[cfg(unix)]
    let (killed, fault, failed) = (9, 11, 1 << 8);
    #[cfg(windows)]
    let (killed, fault, failed) = (-9_i32 as u32, 0xC000_0005, 1);

    let dir = tempfile::tempdir().unwrap();
    let state = batch_state(dir.path());
    lock(&state.settings).unwrap().crash_reports = true;
    for (raw, stderr, expected) in [
        (
            killed,
            "",
            "ran out of memory, try Safe memory or a smaller tile",
        ),
        (fault, "", "GPU failed"),
        (failed, "HIP error: invalid device", "GPU failed"),
    ] {
        record_engine_exit_report(
            &state,
            &Ok(std::process::ExitStatus::from_raw(raw)),
            false,
            stderr,
        );
        let reports = crate::crash_reports::list(&state.paths);
        assert_eq!(reports[0].report.message, expected);
        crate::crash_reports::delete_all(&state.paths).unwrap();
    }
}

/// One stderr sample per GPU runtime: each failing exit with it is a GPU failure, so the
/// window says "Try CPU or a smaller tile." and the next launch repeats it.
#[test]
fn lifecycle_gpu_errors_of_every_runtime_are_gpu_failures() {
    #[cfg(unix)]
    use std::os::unix::process::ExitStatusExt;
    #[cfg(windows)]
    use std::os::windows::process::ExitStatusExt;

    // An ordinary failing exit, and abort() (SIGABRT on Unix, exit code 3 on Windows).
    #[cfg(unix)]
    let (failed, aborted) = (1 << 8, 6);
    #[cfg(windows)]
    let (failed, aborted) = (1, 3);

    let samples = [
        // CUDA (Windows and Linux CUDA editions).
        (failed, "torch.AcceleratorError: CUDA error: an illegal memory access was encountered"),
        (failed, "RuntimeError: CUDA error: device-side assert triggered"),
        (failed, "RuntimeError: cudaErrorLaunchFailure: unspecified launch failure"),
        (failed, "RuntimeError: CUBLAS_STATUS_EXECUTION_FAILED when calling `cublasSgemm`"),
        (failed, "RuntimeError: cuDNN error: CUDNN_STATUS_INTERNAL_ERROR"),
        (failed, "RuntimeError: an illegal memory access was encountered"),
        (failed, "RuntimeError: CUDA error: invalid device function"),
        // DirectML: the device was removed (TDR) or hung.
        (
            failed,
            "onnxruntime ... DmlCommittedResourceAllocator: DXGI_ERROR_DEVICE_REMOVED",
        ),
        (failed, "Status Message: ... failed with error code 887A0005"),
        (failed, "HRESULT 0x887A0006: The GPU will not respond to more commands"),
        // Intel XPU (Level Zero and the unified runtime).
        (failed, "RuntimeError: level_zero backend failed with error: 20 (UR_RESULT_ERROR_DEVICE_LOST)"),
        (failed, "ZE_RESULT_ERROR_DEVICE_LOST"),
        // The ROCm engine's rocBLAS abort on a GPU it has no kernels for (gfx906).
        (
            aborted,
            "rocBLAS error: Cannot read /tmp/.mount_x/torch/lib/rocblas/library/TensileLibrary.dat: Illegal seek for GPU arch : gfx906",
        ),
        (aborted, "rocBLAS error: Cannot find Tensile library for gfx906"),
        // HIP, as before.
        (failed, "HIP error: invalid device function"),
    ];
    for (raw, stderr) in samples {
        let status = Ok(std::process::ExitStatus::from_raw(raw));
        assert!(
            classify_engine_exit(&status, stderr) == Some(EngineCrash::Gpu),
            "not a GPU failure: {stderr}"
        );
        // A clean exit that printed the same line is not a crash.
        assert!(classify_engine_exit(&Ok(std::process::ExitStatus::from_raw(0)), stderr).is_none());
    }
    // An ordinary failure stays unclassified.
    let status = Ok(std::process::ExitStatus::from_raw(failed));
    assert!(classify_engine_exit(&status, "ValueError: unsupported tile size").is_none());
    assert!(classify_engine_exit(&status, "Traceback: torch.cuda is not available").is_none());

    // The window's message and the crash report both carry the GPU reason.
    let dir = tempfile::tempdir().unwrap();
    let state = batch_state(dir.path());
    lock(&state.settings).unwrap().crash_reports = true;
    record_engine_exit_report(
        &state,
        &Ok(std::process::ExitStatus::from_raw(failed)),
        false,
        "DXGI_ERROR_DEVICE_REMOVED",
    );
    let reports = crate::crash_reports::list(&state.paths);
    assert_eq!(reports[0].report.message, "GPU failed");
}

#[test]
fn lifecycle_stopping_a_save_leaves_its_job_out_of_the_deadline() {
    let dir = tempfile::tempdir().unwrap();
    let state = batch_state(dir.path());
    let mut request = json!({"type": "benchmark_request", "data": {}});
    lock(&state.worker.cancellation)
        .unwrap()
        .prepare("writing", &mut request)
        .unwrap();
    let (sender, _receiver) = mpsc::channel();
    *lock(&state.worker.sender).unwrap() = Some(sender);
    {
        let mut runtime = lock(&state.runtime).unwrap();
        runtime.active_job_id = "writing".into();
        runtime.saving.push(SavingResult {
            job_id: "writing".into(),
            ..Default::default()
        });
    }
    crate::commands::cancel_jobs_checked(&state, false).unwrap();
    let cancellation = lock(&state.worker.cancellation).unwrap();
    assert!(!cancellation.is_cancelling("writing"));
    assert!(!cancellation.expired(Instant::now() + Duration::from_secs(60)));
}

#[test]
fn lifecycle_timing_diagnostics_have_a_path_free_record_by_job_id() {
    let dir = tempfile::tempdir().unwrap();
    let mut state = batch_state(dir.path());
    Arc::get_mut(&mut state).unwrap().photo_timings = None;
    let off = crate::commands::diagnostic_summary_checked(&state, true).unwrap();
    assert!(!off.contains("timing_stamps"));
    let mut timing = crate::run_report::PhotoTimings::default();
    let base = Instant::now();
    let at = |ms| base + Duration::from_millis(ms);
    let job = uuid::Uuid::new_v4().to_string();
    let media = uuid::Uuid::new_v4().to_string();
    timing.select(&media, at(10));
    timing.admit_photo(&job, &media, at(20));
    timing.admit_photo("/home/alice/holiday.jpg", &media, at(20));
    timing.begin_handshake(at(0));
    timing.finish_handshake(
        at(4),
        &json!({
            "timing_clock_received_ns": 1_001_000_000_u64,
            "timing_clock_sent_ns": 1_003_000_000_u64,
        }),
    );
    timing.call(std::slice::from_ref(&job), at(30));
    for (kind, phase, time) in [
        ("tile_update", "started", 40_u64),
        ("tile_update", "completed", 50),
        ("tile_update", "completed", 60),
        ("result_picture_ready", "", 80),
        ("job_completed", "", 70),
    ] {
        timing.worker_event(&envelope(
            kind,
            json!({
                "job_id": job, "phase": phase, "timing_ns": 1_000_000_000_u64 + time * 1_000_000,
                "output_path": "/home/alice/holiday.jpg", "name": "holiday.jpg",
            }),
        ));
    }
    Arc::get_mut(&mut state).unwrap().photo_timings = Some(std::sync::Mutex::new(timing));
    let shareable = crate::commands::diagnostic_summary_checked(&state, false).unwrap();
    assert!(!shareable.contains("timing_stamps"));
    let summary = crate::commands::diagnostic_summary_checked(&state, true).unwrap();
    let report: Value = serde_json::from_str(&summary).unwrap();
    assert!(report["timing_stamps"].is_object(), "{summary}");
    let record = report["timing_stamps"].as_object().unwrap();
    assert_eq!(record.len(), 1);
    let stamps = &record[&job];
    assert_eq!(stamps.as_object().unwrap().len(), 7);
    let select = stamps["select"].as_u64().unwrap();
    for (field, elapsed_ms) in [
        ("select", 0),
        ("press", 10),
        ("job_call", 20),
        ("first_tile", 30),
        ("last_tile", 50),
        ("preview_ready", 70),
        ("rename", 60),
    ] {
        assert_eq!(
            stamps[field].as_u64().unwrap() - select,
            elapsed_ms * 1_000_000
        );
    }
    let serialized = serde_json::to_string(record).unwrap();
    assert!(!serialized.contains('/'));
    assert!(!serialized.contains("holiday.jpg"));
    assert!(!serialized.contains(&media));
}

#[cfg(target_os = "linux")]
#[test]
fn lifecycle_support_bundle_has_a_bounded_kernel_fault_field() {
    let dir = tempfile::tempdir().unwrap();
    let state = batch_state(dir.path());
    let summary = crate::commands::diagnostic_summary_checked(&state, true).unwrap();
    let report: Value = serde_json::from_str(&summary).unwrap();
    assert!(report["amdgpu_kernel_faults"].is_array(), "{summary}");
}

#[test]
fn lifecycle_skipped_jobs_keep_a_sentence_after_the_engine_acknowledges_stop() {
    let dir = tempfile::tempdir().unwrap();
    let state = batch_state(dir.path());
    let db = lock(&state.database).unwrap();
    db.mark_batch_cancelling("a", crate::cancellation::SkipReason::User)
        .unwrap();
    db.finish_job("a", "cancelled", "", "Cancelled by the user.")
        .unwrap();
    db.stop_queued_jobs_except(crate::disk_room::NOT_STARTED, &["c".into()])
        .unwrap();
    drop(db);
    let snapshot = state.snapshot().unwrap();
    let reason = |id| {
        snapshot
            .media
            .iter()
            .find(|media| media.id == id)
            .unwrap()
            .skip_reason
            .as_deref()
    };
    assert_eq!(
        reason("a"),
        Some("This job was cancelled before it started.")
    );
    assert_eq!(reason("b"), Some(crate::disk_room::NOT_STARTED));
    assert_eq!(reason("c"), None);
}

#[test]
fn lifecycle_gpu_crash_notice_is_kept_for_one_subsequent_launch() {
    let dir = tempfile::tempdir().unwrap();
    let paths = crate::paths::AppPaths::under(dir.path());
    let state = AppState::from_paths(paths.clone()).unwrap();
    remember_gpu_crash(&paths).unwrap();
    drop(state);

    let next = AppState::from_paths(paths.clone()).unwrap();
    take_previous_gpu_crash(&next);
    assert_eq!(
        next.take_startup_notices(),
        ["GPU failed in the previous session. Try CPU or a smaller tile."]
    );
    take_previous_gpu_crash(&next);
    assert!(next.take_startup_notices().is_empty());
    assert!(!paths.next_root.join(GPU_CRASH_MARKER).exists());
}

#[test]
fn bench_v4_worker_started_and_completed_status_follow_multi_stage_v3_style() {
    let dir = tempfile::tempdir().unwrap();
    let state = Arc::new(AppState::from_paths(crate::paths::AppPaths::under(dir.path())).unwrap());
    lock(&state.runtime)
        .unwrap()
        .begin_active_job("bench-v4".into());
    let started = envelope(
        "benchmark_started",
        json!({
            "job_id": "bench-v4",
            "workload_version": "localsr-benchmark-v4",
            "warmup_count": 0,
            "measured_frame_count": 15
        }),
    );
    assert!(accept_envelope(&state, &started).unwrap());
    {
        let runtime = lock(&state.runtime).unwrap();
        assert!(
            runtime.status_detail.contains("15 stages"),
            "got: {}",
            runtime.status_detail
        );
    }
    let completed = envelope(
        "benchmark_completed",
        json!({
            "job_id": "bench-v4",
            "result": {
                "workload_version": "localsr-benchmark-v4",
                "workload_check": "ok",
                "scores": {"overall": 1003, "cpu": 153, "gpu": 779, "npu": null},
                "backend": "mps",
                "device": "mps",
                "model_id": "bench_v4_pulse_64x8",
                "model_name": "Light upscaler (PULSE)",
                "scale": 4,
                "input_width": 256,
                "input_height": 256,
                "warmup_count": 2,
                "measured_frame_count": 15,
                "median_inference_ms": 50.0,
                "p95_inference_ms": 55.0,
                "end_to_end_fps": 20.0,
                "processed_megapixels_per_second": 1.3,
                "total_elapsed_seconds": 120.0,
                "peak_memory_bytes": null,
                "score": 1003.0,
                "recommended_device": "mps",
                "recommended_device_name": "Apple M1 Pro GPU",
                "recommended_device_seconds_per_input_mp": 2.1,
                "thermal_state": "nominal"
            }
        }),
    );
    assert!(accept_envelope(&state, &completed).unwrap());
    let runtime = lock(&state.runtime).unwrap();
    assert_eq!(
        runtime.status_detail,
        "Recommended: Apple M1 Pro GPU (2.1 s / input MP)."
    );
    assert_eq!(runtime.throughput_unit, "s / input MP");
    assert_eq!(runtime.throughput, 2.1);
}

#[test]
fn engine_switch_stop_timeout_surfaces_error_and_recovers_worker_state() {
    let state = Arc::new(idle_state());
    let (sender, receiver) = mpsc::channel();
    *lock(&state.worker.sender).unwrap() = Some(sender);
    state.worker.pid.store(4242, Ordering::SeqCst);
    state.worker.generation.store(7, Ordering::SeqCst);
    lock(&state.runtime).unwrap().worker = "ready".into();

    let result = stop_for_engine_switch(&state);
    let err = result.expect_err("stuck worker must fail with a stop-timeout error");
    assert!(
        err.to_string().contains("did not stop in time"),
        "unexpected error: {err}"
    );
    assert!(
        receiver
            .try_recv()
            .is_ok_and(|msg| msg.contains("shutdown_request")),
        "worker must have been asked to shut down"
    );
    assert!(
        !state.worker.shutting_down.load(Ordering::SeqCst),
        "switch-owned shutting_down must be cleared on timeout so the worker is not locked out"
    );
    let runtime = lock(&state.runtime).unwrap();
    assert_eq!(runtime.worker, "failed");
    assert!(runtime.engine_retry);
    assert!(
        runtime.status_detail.contains("did not stop in time"),
        "visible runtime error expected, got: {}",
        runtime.status_detail
    );
}

#[test]
fn restart_for_engine_switch_timeout_prevents_duplicate_and_recovers_after_exit() {
    let state = Arc::new(idle_state());
    let (sender, receiver) = mpsc::channel();
    *lock(&state.worker.sender).unwrap() = Some(sender);
    state.worker.pid.store(4242, Ordering::SeqCst);
    state.worker.generation.store(9, Ordering::SeqCst);
    lock(&state.runtime).unwrap().worker = "ready".into();

    let starts = std::cell::Cell::new(0usize);
    let err = restart_for_engine_switch_with(&state, Duration::from_millis(80), || {
        starts.set(starts.get() + 1);
        Ok(())
    })
    .expect_err("stuck worker must time out");
    assert!(err.to_string().contains("did not stop in time"));
    assert_eq!(starts.get(), 0, "must not spawn a duplicate process");
    assert!(receiver
        .try_recv()
        .is_ok_and(|msg| msg.contains("shutdown_request")));
    assert!(!state.worker.shutting_down.load(Ordering::SeqCst));
    assert!(!state.worker.switch_shutdown.load(Ordering::SeqCst));
    assert!(
        !supervisor_should_return(&state.worker, 9),
        "supervisor must remain able to recover once the stuck worker exits"
    );
    {
        let runtime = lock(&state.runtime).unwrap();
        assert_eq!(runtime.worker, "failed");
        assert!(runtime.engine_retry);
        assert!(runtime.status_detail.contains("did not stop in time"));
    }

    // While the old process is still alive (pid != 0), launch preflight must refuse a duplicate.
    let duplicate_err =
        preflight_start_worker(&state).expect_err("must refuse duplicate launch while pid != 0");
    assert!(duplicate_err.to_string().contains("still stopping"));

    // Once the stuck worker finally exits, retry and engine-switch restart recover cleanly.
    state.worker.pid.store(0, Ordering::SeqCst);
    begin_engine_retry(&state).unwrap();
    assert!(preflight_start_worker(&state).unwrap());
    restart_for_engine_switch_with(&state, Duration::from_millis(80), || {
        starts.set(starts.get() + 1);
        Ok(())
    })
    .unwrap();
    assert_eq!(starts.get(), 1);
    assert!(!state.worker.shutting_down.load(Ordering::SeqCst));
}

#[test]
fn engine_switch_stop_preserves_real_application_shutdown() {
    // 1. Real shutdown already active before switch starts.
    let already_quitting = Arc::new(idle_state());
    already_quitting.worker.pid.store(4242, Ordering::SeqCst);
    shutdown(&already_quitting);
    let starts = std::cell::Cell::new(0usize);
    let err = restart_for_engine_switch_with(&already_quitting, Duration::from_millis(80), || {
        starts.set(starts.get() + 1);
        Ok(())
    })
    .expect_err("engine switch must not restart during real shutdown");
    assert!(err.to_string().contains("shutting down"));
    assert_eq!(starts.get(), 0);
    assert!(already_quitting.worker.shutting_down.load(Ordering::SeqCst));
    assert!(!preflight_start_worker(&already_quitting).unwrap());

    // 2. Real shutdown arrives while stop_for_engine_switch is waiting on a stuck worker.
    let state = Arc::new(idle_state());
    state.worker.pid.store(4242, Ordering::SeqCst);
    lock(&state.runtime).unwrap().worker = "ready".into();
    let quitter = {
        let state = state.clone();
        std::thread::spawn(move || {
            let deadline = std::time::Instant::now() + Duration::from_secs(5);
            while !state.worker.switch_shutdown.load(Ordering::SeqCst) {
                if std::time::Instant::now() > deadline {
                    return;
                }
                std::thread::sleep(Duration::from_millis(5));
            }
            shutdown(&state);
        })
    };
    let err = stop_for_engine_switch_with_timeout(&state, Duration::from_millis(400))
        .expect_err("concurrent real shutdown must abort engine switch");
    quitter.join().unwrap();
    assert!(err.to_string().contains("shutting down"));
    assert!(
        state.worker.shutting_down.load(Ordering::SeqCst),
        "real application shutdown must remain set"
    );
    assert!(!state.worker.switch_shutdown.load(Ordering::SeqCst));
    assert!(!preflight_start_worker(&state).unwrap());
    let runtime = lock(&state.runtime).unwrap();
    assert_eq!(runtime.worker, "ready");
    assert!(!runtime.engine_retry);
}

#[test]
fn engine_info_clears_stale_install_prepare_rows_from_runtime_downloads() {
    let state = Arc::new(idle_state());
    // Seed one real active download alongside an install-prepare row.
    {
        let mut runtime = lock(&state.runtime).unwrap();
        runtime.downloads.push(crate::types::ModelDownloadStatus {
            model_id: "other_dl".into(),
            status: "downloading".into(),
            progress: 25.0,
            downloaded_bytes: 500,
            total_bytes: 2000,
            phase: "downloading".into(),
            received_bytes: 500,
        });
    }
    apply_worker_envelope(
        &state,
        &envelope(
            "model_prepare_progress",
            json!({
                "model_id": "hat_s_x4",
                "install_prepare": true,
                "phase": "preparing",
                "progress": 60.0,
                "message": "Preparing for this Mac (once)",
            }),
        ),
    )
    .unwrap();
    assert!(lock(&state.worker.preparing_models)
        .unwrap()
        .contains_key("hat_s_x4"));
    assert_eq!(lock(&state.runtime).unwrap().downloads.len(), 2);

    // Worker restarts and sends engine_info: preparing_models AND preparing rows are cleared,
    // while the real download stays.
    let info = EngineInfo {
        protocol_version: PROTOCOL_VERSION,
        minimum_protocol_version: PROTOCOL_VERSION,
        engine_id: "test".into(),
        engine_version: "0.8.0".into(),
        features: Vec::new(),
        model_formats: Vec::new(),
        video_engines: Vec::new(),
    };
    let _ = apply_worker_envelope(&state, &envelope("engine_info", json!(info)));
    assert!(lock(&state.worker.preparing_models).unwrap().is_empty());
    {
        let runtime = lock(&state.runtime).unwrap();
        assert_eq!(runtime.downloads.len(), 1);
        assert_eq!(runtime.downloads[0].model_id, "other_dl");
        assert_eq!(runtime.download_model_id, "other_dl");
    }

    // When only a preparing row exists, engine_info clears downloads and primary download fields.
    let only_prepare = Arc::new(idle_state());
    apply_worker_envelope(
        &only_prepare,
        &envelope(
            "model_prepare_progress",
            json!({
                "model_id": "hat_s_x4",
                "install_prepare": true,
                "phase": "preparing",
                "progress": 60.0,
                "message": "Preparing for this Mac (once)",
            }),
        ),
    )
    .unwrap();
    let _ = apply_worker_envelope(&only_prepare, &envelope("engine_info", json!(info)));
    let runtime = lock(&only_prepare.runtime).unwrap();
    assert!(runtime.downloads.is_empty());
    assert!(runtime.download_model_id.is_empty());
    assert_eq!(runtime.download_progress, 0.0);
}

#[test]
fn hardware_video_labs_environment_is_opt_in_and_respects_overrides() {
    use crate::types::UiSettings;
    let mut command = Command::new("worker");
    let defaults = UiSettings::default();
    assert!(!defaults.hardware_video_encode && !defaults.hardware_video_decode);
    set_hardware_video_environment(&mut command, &defaults, |_| false);
    assert_eq!(command.get_envs().count(), 0);
    let settings = UiSettings {
        hardware_video_encode: true,
        hardware_video_decode: true,
        ..defaults
    };
    set_hardware_video_environment(&mut command, &settings, |name| name == "LOCALSR_HW_DECODE");
    let envs: Vec<_> = command.get_envs().collect();
    assert_eq!(envs.len(), 1);
    assert_eq!(envs[0].0, std::ffi::OsStr::new("LOCALSR_HW_AV1_ENCODE"));
    assert_eq!(envs[0].1, Some(std::ffi::OsStr::new("auto")));
}

#[test]
fn video_live_preview_frame_strips_jpeg_base64_and_attaches_preview_url() {
    use base64::Engine as _;

    let directory = tempfile::tempdir().unwrap();
    let state = batch_state(directory.path());
    lock(&state.runtime).unwrap().active_job_id = "vid-1".into();
    let jpeg = base64::engine::general_purpose::STANDARD.encode(b"\xff\xd8\xff\xd9");

    let mut live = envelope(
        "live_preview_frame",
        json!({
            "job_id": "vid-1",
            "preview_kind": "video",
            "frame_index": 3,
            "jpeg_base64": jpeg,
        }),
    );
    apply_worker_envelope(&state, &live).unwrap();
    let cached_url = lock(&state.runtime)
        .unwrap()
        .result_preview_data_url
        .clone();
    assert!(!cached_url.is_empty());

    attach_preview_url_to_envelope(&state, &mut live);
    assert!(live.data.get("jpeg_base64").is_none());
    assert_eq!(live.data["preview_url"], json!(cached_url));

    // If a subsequent video frame fails to cache (e.g. corrupt base64), the host retains the
    // previous picture in runtime state without falsely attaching it as the failed frame's URL.
    let mut bad_live = envelope(
        "live_preview_frame",
        json!({
            "job_id": "vid-1",
            "preview_kind": "video",
            "frame_index": 4,
            "jpeg_base64": "%%%not-valid-base64%%%",
        }),
    );
    apply_worker_envelope(&state, &bad_live).unwrap();
    assert_eq!(
        lock(&state.runtime).unwrap().result_preview_data_url,
        cached_url
    );
    attach_preview_url_to_envelope(&state, &mut bad_live);
    assert!(bad_live.data.get("jpeg_base64").is_none());
    assert!(bad_live.data.get("preview_url").is_none());

    // Even when no cached URL is present (for example after the job ended), raw base64 is dropped.
    lock(&state.runtime)
        .unwrap()
        .result_preview_data_url
        .clear();
    let mut stale_live = envelope(
        "live_preview_frame",
        json!({
            "job_id": "vid-1",
            "preview_kind": "video",
            "jpeg_base64": "AAAA",
        }),
    );
    attach_preview_url_to_envelope(&state, &mut stale_live);
    assert!(stale_live.data.get("jpeg_base64").is_none());
    assert!(stale_live.data.get("preview_url").is_none());

    // Source video preview frames are cached and stripped identically without overwriting the
    // enhanced result preview slot.
    let mut source_live = envelope(
        "live_preview_frame",
        json!({
            "job_id": "vid-1",
            "preview_kind": "source_video",
            "frame_index": 5,
            "jpeg_base64": base64::engine::general_purpose::STANDARD.encode(b"\xff\xd8\xff\xd9"),
        }),
    );
    apply_worker_envelope(&state, &source_live).unwrap();
    let source_url = lock(&state.worker.source_preview_data_url).unwrap().clone();
    assert!(!source_url.is_empty());
    attach_preview_url_to_envelope(&state, &mut source_live);
    assert!(source_live.data.get("jpeg_base64").is_none());
    assert_eq!(source_live.data["preview_url"], json!(source_url));

    // Cache sweeps keep the active source preview file while deleting unreferenced preview files.
    let source_path =
        crate::preview_cache::confined_preview_path(&state.paths.preview_root, &source_url)
            .expect("source preview path");
    assert!(source_path.is_file());
    let orphan_url =
        crate::preview_cache::save_jpeg_bytes(&state.paths.preview_root, b"\xff\xd8\x00\xff\xd9")
            .unwrap();
    let orphan_path =
        crate::preview_cache::confined_preview_path(&state.paths.preview_root, &orphan_url)
            .expect("orphan preview path");
    assert!(orphan_path.is_file());
    {
        let extra = state.active_extra_preview_urls();
        let database = lock(&state.database).unwrap();
        let runtime = lock(&state.runtime).unwrap();
        crate::preview_cache::sweep_unreferenced_with_extras(
            &state.paths.preview_root,
            &database,
            Some(&runtime),
            &extra,
        )
        .unwrap();
    }
    assert!(source_path.is_file());
    assert!(!orphan_path.exists());

    // Ending the job clears source_preview_data_url and deletes its cached JPEG from disk.
    apply_worker_envelope(
        &state,
        &envelope("job_cancelled", json!({ "job_id": "vid-1" })),
    )
    .unwrap();
    assert!(lock(&state.worker.source_preview_data_url)
        .unwrap()
        .is_empty());
    assert!(!state.worker.source_preview_fresh.load(Ordering::SeqCst));
    assert!(!source_path.exists());

    // Forced cancellation or a crashed worker also releases source_preview_data_url.
    lock(&state.runtime).unwrap().active_job_id = "vid-crash".into();
    let crash_live = envelope(
        "live_preview_frame",
        json!({
            "job_id": "vid-crash",
            "preview_kind": "source_video",
            "frame_index": 1,
            "jpeg_base64": base64::engine::general_purpose::STANDARD.encode(b"\xff\xd8\xff\xd9"),
        }),
    );
    apply_worker_envelope(&state, &crash_live).unwrap();
    let crash_url = lock(&state.worker.source_preview_data_url).unwrap().clone();
    let crash_path =
        crate::preview_cache::confined_preview_path(&state.paths.preview_root, &crash_url)
            .expect("crash preview path");
    assert!(crash_path.is_file());
    cleanup_stopped_worker_previews(&state, Vec::new());
    assert!(lock(&state.worker.source_preview_data_url)
        .unwrap()
        .is_empty());
    assert!(!state.worker.source_preview_fresh.load(Ordering::SeqCst));
    assert!(!crash_path.exists());

    // Non-video live previews keep their payload untouched.
    let mut photo_live = envelope(
        "live_preview_frame",
        json!({
            "job_id": "img-1",
            "preview_kind": "image",
            "jpeg_base64": "AAAA",
        }),
    );
    attach_preview_url_to_envelope(&state, &mut photo_live);
    assert_eq!(photo_live.data["jpeg_base64"], json!("AAAA"));

    // A held source_video frame flushes immediately ahead of an admitted tile_update / video
    // preview (including phase="reset") and in take_due batches without skipping due events.
    let started = Instant::now();
    let at = |ms: u64| started + Duration::from_millis(ms);
    let mut gate = WorkerEventGate::default();
    let src_0 = envelope(
        "live_preview_frame",
        json!({
            "job_id": "vid-sync",
            "preview_kind": "source_video",
            "frame_index": 0,
            "jpeg_base64": "AAAA",
        }),
    );
    assert_eq!(gate.admit(src_0, at(0)).len(), 1);
    let src_1 = envelope(
        "live_preview_frame",
        json!({
            "job_id": "vid-sync",
            "preview_kind": "source_video",
            "frame_index": 1,
            "jpeg_base64": "BBBB",
        }),
    );
    assert!(gate.admit(src_1, at(100)).is_empty());
    let tile_1 = envelope(
        "tile_update",
        json!({
            "job_id": "vid-sync",
            "phase": "started",
            "frame_index": 1,
        }),
    );
    let flushed = gate.admit(tile_1, at(105));
    assert_eq!(flushed.len(), 2);
    assert_eq!(flushed[0].message_type, "live_preview_frame");
    assert_eq!(flushed[0].data["frame_index"], json!(1));
    assert_eq!(flushed[1].message_type, "tile_update");

    // Reset branch: held progress drains first, then source_video immediately precedes reset.
    let _ = gate.admit(
        envelope(
            "video_tile_progress",
            json!({ "job_id": "vid-sync", "frames_processed": 1, "total_frames": 10 }),
        ),
        at(110),
    );
    let src_2 = envelope(
        "live_preview_frame",
        json!({
            "job_id": "vid-sync",
            "preview_kind": "source_video",
            "frame_index": 2,
            "jpeg_base64": "CCCC",
        }),
    );
    assert!(gate.admit(src_2, at(120)).is_empty());
    let held_prog = envelope(
        "video_tile_progress",
        json!({ "job_id": "vid-sync", "frames_processed": 2, "total_frames": 10 }),
    );
    assert!(gate.admit(held_prog, at(130)).is_empty());
    let reset_2 = envelope(
        "tile_update",
        json!({
            "job_id": "vid-sync",
            "phase": "reset",
            "frame_index": 2,
        }),
    );
    let reset_batch = gate.admit(reset_2, at(140));
    assert_eq!(reset_batch.len(), 3);
    assert_eq!(reset_batch[0].message_type, "video_tile_progress");
    assert_eq!(reset_batch[1].message_type, "live_preview_frame");
    assert_eq!(reset_batch[1].data["preview_kind"], json!("source_video"));
    assert_eq!(reset_batch[1].data["frame_index"], json!(2));
    assert_eq!(reset_batch[2].message_type, "tile_update");
    assert_eq!(reset_batch[2].data["phase"], json!("reset"));

    // take_due when source, progress, and enhanced video frame are all due: progress first,
    // then source_video immediately ahead of enhanced video frame.
    let mut due_gate = WorkerEventGate::default();
    let _ = due_gate.admit(
        envelope(
            "live_preview_frame",
            json!({ "job_id": "vid-due", "preview_kind": "source_video", "frame_index": 0, "jpeg_base64": "A" }),
        ),
        at(0),
    );
    let _ = due_gate.admit(
        envelope(
            "video_tile_progress",
            json!({ "job_id": "vid-due", "frames_processed": 0, "total_frames": 10 }),
        ),
        at(0),
    );
    let _ = due_gate.admit(
        envelope(
            "live_preview_frame",
            json!({ "job_id": "vid-due", "preview_kind": "video", "frame_index": 0, "jpeg_base64": "A" }),
        ),
        at(0),
    );
    assert!(due_gate
        .admit(
            envelope(
                "live_preview_frame",
                json!({ "job_id": "vid-due", "preview_kind": "source_video", "frame_index": 1, "jpeg_base64": "B" }),
            ),
            at(20),
        )
        .is_empty());
    assert!(due_gate
        .admit(
            envelope(
                "video_tile_progress",
                json!({ "job_id": "vid-due", "frames_processed": 1, "total_frames": 10 }),
            ),
            at(30),
        )
        .is_empty());
    assert!(due_gate
        .admit(
            envelope(
                "live_preview_frame",
                json!({ "job_id": "vid-due", "preview_kind": "video", "frame_index": 1, "jpeg_base64": "B" }),
            ),
            at(40),
        )
        .is_empty());
    let due_all = due_gate.take_due(at(500));
    assert_eq!(due_all.len(), 3);
    assert_eq!(due_all[0].message_type, "video_tile_progress");
    assert_eq!(due_all[1].data["preview_kind"], json!("source_video"));
    assert_eq!(due_all[2].data["preview_kind"], json!("video"));

    // take_due when source_video is not due yet (due at 550ms) while enhanced video (due at 400ms)
    // and progress (due at 100ms) are both due: pulls source_video without skipping progress.
    let mut mixed_gate = WorkerEventGate::default();
    let _ = mixed_gate.admit(
        envelope(
            "live_preview_frame",
            json!({ "job_id": "vid-mix", "preview_kind": "video", "frame_index": 0, "jpeg_base64": "A" }),
        ),
        at(0),
    );
    let _ = mixed_gate.admit(
        envelope(
            "live_preview_frame",
            json!({ "job_id": "vid-mix", "preview_kind": "source_video", "frame_index": 0, "jpeg_base64": "A" }),
        ),
        at(150),
    );
    let _ = mixed_gate.admit(
        envelope(
            "video_tile_progress",
            json!({ "job_id": "vid-mix", "frames_processed": 0, "total_frames": 10 }),
        ),
        at(350),
    );
    assert!(mixed_gate
        .admit(
            envelope(
                "live_preview_frame",
                json!({ "job_id": "vid-mix", "preview_kind": "source_video", "frame_index": 1, "jpeg_base64": "B" }),
            ),
            at(200),
        )
        .is_empty());
    assert!(mixed_gate
        .admit(
            envelope(
                "live_preview_frame",
                json!({ "job_id": "vid-mix", "preview_kind": "video", "frame_index": 1, "jpeg_base64": "B" }),
            ),
            at(210),
        )
        .is_empty());
    assert!(mixed_gate
        .admit(
            envelope(
                "video_tile_progress",
                json!({ "job_id": "vid-mix", "frames_processed": 1, "total_frames": 10 }),
            ),
            at(360),
        )
        .is_empty());
    let mixed_due = mixed_gate.take_due(at(460));
    assert_eq!(mixed_due.len(), 3);
    assert_eq!(mixed_due[0].data["preview_kind"], json!("source_video"));
    assert_eq!(mixed_due[1].data["preview_kind"], json!("video"));
    assert_eq!(mixed_due[2].message_type, "video_tile_progress");
}

#[test]
fn video_preview_frames_throttle_at_400ms_while_video_progress_stays_100ms() {
    let started = Instant::now();
    let at = |ms: u64| started + Duration::from_millis(ms);
    let mut gate = WorkerEventGate::default();

    let live_video = |frame: u64| {
        envelope(
            "live_preview_frame",
            json!({
                "job_id": "vid-1",
                "preview_kind": "video",
                "frame_index": frame,
                "jpeg_base64": "AAAA",
            }),
        )
    };
    let completed_with_jpeg = |done: u64| {
        envelope(
            "video_frame_completed",
            json!({
                "job_id": "vid-1",
                "frames_processed": done,
                "total_frames": 100,
                "jpeg_base64": "BBBB",
            }),
        )
    };
    let completed_progress_only = |done: u64| {
        envelope(
            "video_frame_completed",
            json!({
                "job_id": "vid-1",
                "frames_processed": done,
                "total_frames": 100,
            }),
        )
    };

    assert_eq!(sampler_of(&live_video(1)), Some(Sampler::VideoPreview));
    assert_eq!(
        sampler_of(&completed_with_jpeg(1)),
        Some(Sampler::VideoPreview)
    );
    assert_eq!(
        sampler_of(&completed_progress_only(1)),
        Some(Sampler::VideoProgress)
    );

    // First video preview passes at t=0; bursts inside 400 ms are held on VideoPreview.
    assert_eq!(gate.admit(live_video(1), at(0)).len(), 1);
    assert!(gate.admit(live_video(2), at(150)).is_empty());
    assert!(gate.admit(completed_with_jpeg(3), at(399)).is_empty());

    // Progress-only video_frame_completed still samples at 100 ms without flushing VideoPreview.
    assert_eq!(gate.admit(completed_progress_only(1), at(10)).len(), 1);
    assert!(gate.admit(completed_progress_only(2), at(60)).is_empty());
    let progress_out = gate.admit(completed_progress_only(3), at(110));
    assert_eq!(progress_out.len(), 1);
    assert!(progress_out[0].data.get("jpeg_base64").is_none());

    // At 400 ms, a new VideoPreview passes and replaces the held one.
    let preview_out = gate.admit(live_video(4), at(400));
    assert_eq!(preview_out.len(), 1);
    assert_eq!(preview_out[0].data["frame_index"], json!(4));
    assert_eq!(gate.next_due(), None);

    // Non-video live_preview_frame stays unthrottled.
    let photo_live = envelope(
        "live_preview_frame",
        json!({"job_id": "vid-1", "preview_kind": "image", "jpeg_base64": "CCCC"}),
    );
    assert_eq!(gate.admit(photo_live.clone(), at(410)).len(), 1);
    assert_eq!(gate.admit(photo_live, at(415)).len(), 1);
}

#[test]
fn shorten_windows_engine_path_shortens_only_when_near_or_over_max_path_budget() {
    let dir = tempfile::tempdir().unwrap();
    let short_existing = dir.path().join("LOCALS~1.EXE");
    std::fs::write(&short_existing, b"MZ").unwrap();

    let shallow = PathBuf::from(r"C:\LocalSR\engine\localsr-worker.exe");
    assert_eq!(
        shorten_windows_engine_path_with(&shallow, |_| {
            panic!("shallow path must not query short name");
        }),
        shallow
    );

    let deep = PathBuf::from(format!(r"C:\{}\localsr-worker.exe", "a".repeat(200)));
    assert_eq!(
        shorten_windows_engine_path_with(&deep, |_| Some(short_existing.clone())),
        short_existing
    );

    // Missing target or non-shorter 8.3 output leaves the original path intact.
    let missing = dir.path().join("MISSING.EXE");
    assert_eq!(
        shorten_windows_engine_path_with(&deep, |_| Some(missing)),
        deep
    );
    assert_eq!(
        shorten_windows_engine_path_with(&deep, |_| Some(deep.clone())),
        deep
    );
    assert_eq!(shorten_windows_engine_path_with(&deep, |_| None), deep);
}

#[test]
fn windows_path_limit_exit_surfaces_move_or_long_paths_hint() {
    #[cfg(unix)]
    use std::os::unix::process::ExitStatusExt;
    #[cfg(windows)]
    use std::os::windows::process::ExitStatusExt;

    #[cfg(unix)]
    let failed_raw = 1 << 8;
    #[cfg(windows)]
    let failed_raw = 1;

    let stderr = "ImportError: DLL load failed while importing _psutil_windows: The filename or extension is too long.";
    let failed = Ok(std::process::ExitStatus::from_raw(failed_raw));
    assert_eq!(
        classify_engine_exit(&failed, stderr),
        Some(EngineCrash::PathTooLong)
    );
    assert!(classify_engine_exit(&Ok(std::process::ExitStatus::from_raw(0)), stderr).is_none());

    assert_eq!(
        engine_give_up_detail(Some(EngineCrash::PathTooLong), true, false),
        WINDOWS_PATH_LIMIT_HINT
    );
    assert_eq!(
        engine_give_up_detail(None, false, true),
        repeated_stop_detail(false, true)
    );

    let spawn_err = spawn_failure_fallback(
        Some("windows-x86_64-cuda-abc"),
        false,
        "The filename or extension is too long. (os error 206)",
    )
    .unwrap_err()
    .to_string();
    assert!(spawn_err.contains(WINDOWS_PATH_LIMIT_HINT), "{spawn_err}");

    let directory = tempfile::tempdir().unwrap();
    let state = batch_state(directory.path());
    lock(&state.settings).unwrap().crash_reports = true;
    record_engine_exit_report(&state, &failed, false, stderr);
    let reports = crate::crash_reports::list(&state.paths);
    assert_eq!(reports.len(), 1);
    assert!(
        reports[0]
            .report
            .message
            .contains("260-character path limit blocked loading the engine"),
        "{}",
        reports[0].report.message
    );
}

#[test]
fn engine_switch_reopens_video_preview_while_app_shutdown_keeps_it_closed() {
    let directory = tempfile::tempdir().unwrap();
    let state = AppState::from_paths(crate::paths::AppPaths::under(directory.path())).unwrap();

    assert!(state.video_preview.begin("before-switch").is_ok());
    assert!(claim_switch_shutdown(&state));
    signal_worker_shutdown(&state);
    assert!(state.video_preview.begin("during-switch").is_err());

    assert!(clear_switch_shutdown(&state));
    assert!(
        state.video_preview.begin("req-after-switch").is_ok(),
        "video preview must reopen after engine switch completes"
    );

    shutdown(&state);
    let err = state.video_preview.begin("after-app-quit").unwrap_err();
    assert!(
        err.to_string().contains("invalid playback request"),
        "{err}"
    );
    // Even a racing worker-restart reopen() cannot undo final application shutdown.
    state.video_preview.reopen();
    assert!(!clear_switch_shutdown(&state));
    assert!(state.video_preview.begin("still-closed").is_err());
}
