use std::fs;
use std::path::Path;
use std::sync::atomic::AtomicBool;
use std::sync::Arc;

use serde_json::json;

use crate::{
    commands, engine_manager, estimate, job_plan,
    paths::AppPaths,
    settings, speed_probe,
    state::{lock, AppState},
    types::{DeviceInfo, EngineInfo, StepStageSelection, UiSettings, WorkerEnvelope},
    updates::UpdateConfig,
    video_preview::VideoPreviewControl,
    worker,
};

fn test_state() -> (tempfile::TempDir, Arc<AppState>) {
    let dir = tempfile::tempdir().unwrap();
    let state = Arc::new(AppState::from_paths(AppPaths::under(dir.path())).unwrap());
    (dir, state)
}

#[test]
fn c16_sequence_proxy_fields_and_worker_lifecycle() {
    let (dir, state) = test_state();
    let seq_dir = dir.path().join("shot");
    fs::create_dir_all(&seq_dir).unwrap();
    let encoded = seq_dir.to_string_lossy().into_owned();
    lock(&state.database)
        .unwrap()
        .insert_image_sequence("seq-1", &encoded, "shot", Some(24.0), None)
        .unwrap();
    lock(&state.database)
        .unwrap()
        .update_media_probe(
            &encoded, "video", 640, 480, 24, 24.0, 1.0, "", "", "", false, "",
        )
        .unwrap();

    // Progress and ready envelopes from the engine should populate MediaItem.proxy in snapshot.
    worker::apply_job_envelope(
        &state,
        &WorkerEnvelope {
            message_type: "sequence_proxy_progress".into(),
            data: json!({
                "request_id": 1,
                "media_id": "seq-1",
                "media_path": encoded,
                "completed_frames": 12,
                "total_frames": 24,
                "progress": 0.5,
            }),
        },
    )
    .unwrap();
    let snap = serde_json::to_value(state.snapshot().unwrap()).unwrap();
    let item = &snap["media"][0];
    assert_eq!(item["proxy"]["state"], "making");
    assert_eq!(item["proxy"]["progress"], 50.0);
}

#[test]
fn c17_folder_frames_setting_and_sequence_question() {
    let (_dir, state) = test_state();
    let defaults = serde_json::to_value(UiSettings::default()).unwrap();
    assert_eq!(defaults["folder_frames"], "ask");

    commands::apply_preference(&state, "folder_frames", &json!("sequence")).unwrap();
    let saved = serde_json::to_value(settings::load(&state.paths).0).unwrap();
    assert_eq!(saved["folder_frames"], "sequence");

    assert!(commands::apply_preference(&state, "folder_frames", &json!("invalid")).is_err());
}

#[test]
fn c20_probe_error_code_and_w22_slow_mo_saving_eta_and_playback_wording() {
    let (dir, state) = test_state();

    // 1. probe_error_code for audio-only ('no_video') and MP4 renamed to .jpg ('video_as_image')
    let audio_path = dir.path().join("only_sound.mp4");
    fs::write(&audio_path, b"not a video").unwrap();
    let audio_str = audio_path.to_string_lossy().into_owned();
    lock(&state.database)
        .unwrap()
        .insert_media("m-audio", &audio_str, "only_sound.mp4", "video")
        .unwrap();
    worker::apply_job_envelope(
        &state,
        &WorkerEnvelope {
            message_type: "media_probe_failed".into(),
            data: json!({
                "media_path": audio_str,
                "error_message": "only_sound.mp4 has no video.",
            }),
        },
    )
    .unwrap();

    let fake_jpg = dir.path().join("clip.jpg");
    // Minimal ISO BMFF MP4 header ('ftypisom') disguised with a .jpg extension.
    fs::write(
        &fake_jpg,
        b"\x00\x00\x00\x18ftypisom\x00\x00\x02\x00isomiso2",
    )
    .unwrap();
    let fake_jpg_str = fake_jpg.to_string_lossy().into_owned();
    lock(&state.database)
        .unwrap()
        .insert_media("m-fake-jpg", &fake_jpg_str, "clip.jpg", "image")
        .unwrap();
    worker::apply_job_envelope(
        &state,
        &WorkerEnvelope {
            message_type: "media_probe_failed".into(),
            data: json!({
                "media_path": fake_jpg_str,
                "error_message": "clip.jpg is damaged or is not a picture format LocalSR can read.",
            }),
        },
    )
    .unwrap();

    let snap = serde_json::to_value(state.snapshot().unwrap()).unwrap();
    let media = snap["media"].as_array().unwrap();
    let audio_item = media.iter().find(|m| m["id"] == "m-audio").unwrap();
    assert_eq!(audio_item["probe_error_code"], "no_video");
    let jpg_item = media.iter().find(|m| m["id"] == "m-fake-jpg").unwrap();
    assert_eq!(jpg_item["probe_error_code"], "video_as_image");

    // 2. Slow-motion output_fps keeps source frame rate and doubles/quadruples duration.
    let slow_clip = dir.path().join("slow_src.mp4");
    fs::write(&slow_clip, b"video").unwrap();
    let slow_clip_str = slow_clip.to_string_lossy().into_owned();
    let slow_out = dir.path().join("slow_out.mp4");
    fs::write(&slow_out, b"out").unwrap();
    let slow_out_str = slow_out.to_string_lossy().into_owned();
    let slow_request = json!({
        "type": "video_job_request",
        "data": {
            "output_scale": 4,
            "interpolation": "x2",
            "slow_motion": true,
            "model_id": "realesrgan_x4_anime"
        }
    });
    {
        let db = lock(&state.database).unwrap();
        db.insert_media("m-slow", &slow_clip_str, "slow_src.mp4", "video")
            .unwrap();
        db.update_media_probe(
            &slow_clip_str,
            "video",
            1920,
            1080,
            300,
            25.0,
            12.0,
            "",
            "",
            "",
            false,
            "",
        )
        .unwrap();
        db.insert_job("job-slow", "m-slow", &slow_request.to_string())
            .unwrap();
        db.finish_job("job-slow", "completed", &slow_out_str, "")
            .unwrap();
    }
    let summaries = lock(&state.database)
        .unwrap()
        .list_media_results("m-slow", 10, None)
        .unwrap();
    let summary = &summaries.results[0];
    assert_eq!(summary.output_fps, 25.0);
    assert_eq!(summary.output_duration_seconds, 24.0);

    // 3. Suppress ETA during "Saving the result" / saving stage in worker.rs.
    {
        let mut runtime = lock(&state.runtime).unwrap();
        runtime.active_job_id = "job-save".into();
        runtime.estimated_remaining_seconds = 42.0;
    }
    worker::apply_job_envelope(
        &state,
        &WorkerEnvelope {
            message_type: "video_stage_progress".into(),
            data: json!({
                "job_id": "job-save",
                "stage": "saving",
                "estimated_remaining_seconds": 15.0,
            }),
        },
    )
    .unwrap();
    {
        let runtime = lock(&state.runtime).unwrap();
        assert_eq!(runtime.estimated_remaining_seconds, 0.0);
        assert_eq!(runtime.status_detail, "Saving the result…");
        assert!(!runtime.status_detail.contains("ETA"));
    }

    // 4. Updated playback cancellation wording.
    let control = VideoPreviewControl::default();
    let cancel = Arc::new(AtomicBool::new(true));
    let err = control
        .convert(
            Path::new("/nonexistent.mkv"),
            dir.path(),
            std::process::Command::new("true"),
            cancel,
            |_| {},
        )
        .unwrap_err();
    assert_eq!(
        err.to_string(),
        "Stopped making the playback copy. The saved file is not affected."
    );
}

#[test]
fn c21_about_snapshot_and_coded_opener_errors() {
    let (_dir, state) = test_state();
    let snap = serde_json::to_value(state.snapshot().unwrap()).unwrap();
    assert!(
        snap.get("about").is_some() && !snap["about"].is_null(),
        "snapshot must include about metadata"
    );
    assert!(snap["about"]["version"]
        .as_str()
        .is_some_and(|v| !v.is_empty()));
    assert!(snap["about"]["licence_line"]
        .as_str()
        .is_some_and(|s| s.contains("GNU AGPL v3")));
}

#[test]
fn c22_k3_interface_font_black_theme_and_150_scale() {
    let (_dir, state) = test_state();
    commands::apply_preference(&state, "interface_font", &json!("legible")).unwrap();
    commands::apply_preference(&state, "appearance", &json!("black")).unwrap();
    commands::apply_preference(&state, "interface_scale", &json!(150)).unwrap();

    let saved = settings::load(&state.paths).0;
    assert_eq!(saved.appearance, "black");
    assert_eq!(saved.interface_scale, 150);
    let saved_json = serde_json::to_value(&saved).unwrap();
    assert_eq!(saved_json["interface_font"], "legible");

    commands::apply_preference(&state, "interface_font", &json!("lexend")).unwrap();
    let saved_lexend = settings::load(&state.paths).0;
    assert_eq!(saved_lexend.interface_font, "lexend");

    assert!(commands::apply_preference(&state, "interface_font", &json!("comic")).is_err());
    assert!(commands::apply_preference(&state, "interface_scale", &json!(200)).is_err());
}

#[test]
fn c23_update_feed_fallback_and_coded_unreachable_error() {
    let rt = tokio::runtime::Runtime::new().unwrap();
    // Both hosts unreachable -> coded JSON error { code: "unreachable", hosts, portable_url }.
    let bad_config = UpdateConfig {
        public_key: "test-key".into(),
        feed: "http://127.0.0.1:1/updates,http://127.0.0.1:2/updates".into(),
        backend: "cpu".into(),
        engine_id: "localsr-cpu".into(),
        kind: "native".into(),
    };
    let err = rt
        .block_on(engine_manager::fetch_feed_json(&bad_config, "beta"))
        .unwrap_err();
    let serialized = serde_json::to_value(&err).unwrap();
    assert_eq!(serialized["code"], "unreachable");
    assert!(serialized["hosts"]
        .as_array()
        .is_some_and(|hosts| !hosts.is_empty()));
    assert!(serialized["portable_url"]
        .as_str()
        .is_some_and(|u| u.starts_with("https://")));
}

#[test]
fn c24_and_c25_capabilities_and_build_info_in_snapshot() {
    let (_dir, state) = test_state();
    worker::apply_job_envelope(
        &state,
        &WorkerEnvelope {
            message_type: "capabilities_info".into(),
            data: json!({
                "system_ram_total": 16_000_000_000u64,
                "system_ram_available": 8_000_000_000u64,
                "system_memory_pressure_percent": 25.0,
                "system_memory_pressure_level": "normal",
                "system_compressed_memory": 0,
                "system_swap_total": 0,
                "system_swap_used": 0,
                "devices": [
                    {
                        "id": "cpu",
                        "type": "cpu",
                        "name": "CPU",
                        "total_memory": 16_000_000_000u64,
                        "free_memory": 8_000_000_000u64,
                        "supports_fp16": false,
                        "recommended_tile_sizes": [256]
                    }
                ],
                "npu_hint": { "name": "Intel AI Boost", "missing": "compiler", "distro": "fedora" },
                "npu_architectures": ["SPAN", "PULSE", "NAFNet"],
                "device_choice": { "device_id": "cpu", "code": "cpu_faster", "slower_name": "GT 1030" }
            }),
        },
    )
    .unwrap();

    let snap = serde_json::to_value(state.snapshot().unwrap()).unwrap();
    // C24
    assert_eq!(snap["capabilities"]["npu_hint"]["distro"], "fedora");
    assert_eq!(
        snap["capabilities"]["npu_architectures"],
        json!(["SPAN", "PULSE", "NAFNet"])
    );
    assert_eq!(snap["capabilities"]["device_choice"]["code"], "cpu_faster");
    assert_eq!(
        snap["capabilities"]["device_choice"]["slower_name"],
        "GT 1030"
    );
    // C25
    assert!(
        snap.get("build").is_some() && !snap["build"].is_null(),
        "snapshot must include C25 build info"
    );
    assert!(matches!(
        snap["build"]["arch"].as_str(),
        Some("x64" | "arm64")
    ));
    assert!(snap["build"]["labs"].is_boolean());
    assert!(snap["build"]["emulated"].is_boolean());
}

#[test]
fn estimates_detectors_zero_extra_alignment_and_non_photo_probe_guard() {
    // 1. Distinguish 0 extra time from unknown in estimate.rs:433.
    let base = estimate::Estimate::rough("upscale", 10.0);
    let same = estimate::Estimate::rough("upscale", 10.0);
    let zero_delta = same
        .added_after(Some(base.clone()))
        .expect("equal estimates must return a zero-extra estimate, not None (unknown)");
    assert_eq!(zero_delta.seconds, 0.0);
    assert_eq!(zero_delta.low, 0.0);
    assert_eq!(zero_delta.high, 0.0);

    let unknown = estimate::Estimate::rough("upscale", f64::NAN);
    assert!(unknown.added_after(Some(base)).is_none());

    // 2. Align whole-job Start and library per-model estimates for the open photo.
    let (dir, state) = test_state();
    let photo_path = dir.path().join("photo.png");
    fs::write(&photo_path, b"placeholder").unwrap();
    let photo_str = photo_path.to_string_lossy().into_owned();
    {
        let db = lock(&state.database).unwrap();
        db.insert_media("p1", &photo_str, "photo.png", "image")
            .unwrap();
        db.update_media_probe(
            &photo_str, "image", 1000, 1000, 1, 0.0, 0.0, "", "", "", false, "",
        )
        .unwrap();
    }
    state.grants.grant_media_file(&photo_path);
    lock(&state.capabilities).unwrap().devices = vec![DeviceInfo {
        id: "cpu".into(),
        device_type: "cpu".into(),
        name: "CPU".into(),
        chip: None,
        total_memory: 16 << 30,
        free_memory: 8 << 30,
        supports_fp16: false,
        is_integrated: false,
        recommended_tile_sizes: vec![256],
        neural_engine: false,
        identity: None,
        speed_modes: None,
    }];
    lock(&state.engine).unwrap().replace(EngineInfo {
        protocol_version: 1,
        minimum_protocol_version: 1,
        engine_id: "test".into(),
        engine_version: "0.8.0".into(),
        features: vec!["speed_probe_v1".into()],
        model_formats: vec!["pth".into()],
        video_engines: vec![],
    });
    lock(&state.runtime).unwrap().worker = "ready".into();

    let mut ui = lock(&state.settings).unwrap().clone();
    ui.task = "upscale".into();
    ui.device_id = "cpu".into();
    ui.selected_model_id = "span_photo_x4".into();
    ui.output_scale = 4;
    ui.output_format = "png".into();
    ui.safe_memory = false;
    *lock(&state.settings).unwrap() = ui.clone();

    let input = commands::preview_batch_input(&state, &ui, None, "upscale").unwrap();
    let start_est = commands::estimate_start_answer(&state, vec!["p1".into()], input)
        .unwrap()
        .expect("start estimate available");
    let lib_times =
        estimate::model_times_for(&state, "cpu".into(), Some("p1".into()), None).unwrap();
    let lib_est = lib_times
        .into_iter()
        .find(|m| m.model_id == "span_photo_x4")
        .and_then(|m| m.estimate)
        .expect("library estimate available");
    assert!(
        (start_est.seconds - lib_est.seconds).abs() < 1e-6,
        "whole-job Start ({}) and library per-model ({}) estimates must align for the open photo",
        start_est.seconds,
        lib_est.seconds
    );

    // 3. Guard non-photo scope in speed_probe.rs:196 (video/interpolation model scope refused cleanly).
    let video_model_id = lock(&state.catalog)
        .unwrap()
        .video_models
        .first()
        .map(|m| m.model_id.clone())
        .expect("catalog has a video model");
    let probe_result = speed_probe::start_checked(
        &state,
        &speed_probe::Scope::Model {
            model_id: video_model_id,
            device: "cpu".into(),
        },
    );
    assert!(
        probe_result.is_err(),
        "non-photo speed probe scope must be explicitly guarded with an error"
    );

    // 4. Detector bytes (face 3.8 MB + text 4.7 MB) counted in job_plan.rs.
    let mut detector_ui = ui;
    detector_ui.step_stages = vec![
        StepStageSelection {
            step: "faces".into(),
            params: None,
            mask_path: None,
            model_id: Some("localsr_faces_x1".into()),
        },
        StepStageSelection {
            step: "text".into(),
            params: None,
            mask_path: None,
            model_id: None,
        },
    ];
    let catalog = lock(&state.catalog).unwrap().clone();
    let plan = job_plan::resolve_plan(
        &catalog,
        crate::steps::registry(),
        &detector_ui,
        &job_plan::PlanOptions {
            features: vec!["image_faces".into(), "image_text".into()],
            ..Default::default()
        },
    );
    let text_stage = plan.iter().find(|s| s.kind == "text").unwrap();
    assert_eq!(text_stage.size_bytes, 4_745_517);
    let faces_stage = plan.iter().find(|s| s.kind == "faces").unwrap();
    assert!(faces_stage.size_bytes >= 3_758_596);
    assert!(job_plan::total_download_bytes(&plan) >= 3_758_596 + 4_745_517);
}

fn minimal_png_header(width: u32, height: u32) -> Vec<u8> {
    let mut bytes = Vec::with_capacity(33);
    bytes.extend_from_slice(b"\x89PNG\r\n\x1a\n");
    bytes.extend_from_slice(&13u32.to_be_bytes());
    bytes.extend_from_slice(b"IHDR");
    bytes.extend_from_slice(&width.to_be_bytes());
    bytes.extend_from_slice(&height.to_be_bytes());
    bytes.extend_from_slice(&[8, 2, 0, 0, 0]); // bit depth 8, RGB, deflate/filter/interlace
    bytes.extend_from_slice(&[0u8; 4]); // placeholder CRC (header parser checks signature+IHDR+w/h)
    bytes
}

#[test]
fn c16_make_and_cancel_sequence_proxy_forward_to_engine_and_track_ready() {
    let (dir, state) = test_state();
    let seq_dir = dir.path().join("frames");
    fs::create_dir_all(&seq_dir).unwrap();
    let encoded = seq_dir.to_string_lossy().into_owned();
    state.grants.grant_media_file(&seq_dir);
    lock(&state.database)
        .unwrap()
        .insert_image_sequence("seq-cmd", &encoded, "frames", Some(24.0), None)
        .unwrap();
    lock(&state.database)
        .unwrap()
        .update_media_probe(
            &encoded, "video", 640, 480, 12, 24.0, 0.5, "", "", "", false, "",
        )
        .unwrap();
    lock(&state.engine).unwrap().replace(EngineInfo {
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

    let making = crate::sequence_proxy::make_sequence_proxy_checked(&state, "seq-cmd").unwrap();
    assert_eq!(making.state, "making");
    assert_eq!(making.progress, 0.0);

    let sent_req: serde_json::Value = serde_json::from_str(&rx.recv().unwrap()).unwrap();
    assert_eq!(sent_req["type"], "sequence_proxy_request");
    let req_id = sent_req["data"]["request_id"].as_u64().unwrap();
    let out_path = sent_req["data"]["output_path"].as_str().unwrap().to_owned();
    assert_eq!(sent_req["data"]["media_id"], "seq-cmd");

    // Cancel sends cancel_request with sequence_proxy:<id> and resets state to none.
    crate::sequence_proxy::cancel_sequence_proxy_checked(&state, "seq-cmd").unwrap();
    let sent_cancel: serde_json::Value = serde_json::from_str(&rx.recv().unwrap()).unwrap();
    assert_eq!(sent_cancel["type"], "cancel_request");
    assert_eq!(
        sent_cancel["data"]["job_id"],
        format!("sequence_proxy:{req_id}")
    );
    let snap = state.snapshot().unwrap();
    assert_eq!(snap.media[0].proxy.as_ref().unwrap().state, "none");

    // Rebuild and complete with sequence_proxy_ready -> state ready + url.
    let _ = crate::sequence_proxy::make_sequence_proxy_checked(&state, "seq-cmd").unwrap();
    let sent_req2: serde_json::Value = serde_json::from_str(&rx.recv().unwrap()).unwrap();
    let req_id2 = sent_req2["data"]["request_id"].as_u64().unwrap();
    fs::write(&out_path, b"mp4bytes").unwrap();
    worker::apply_job_envelope(
        &state,
        &WorkerEnvelope {
            message_type: "sequence_proxy_ready".into(),
            data: json!({
                "request_id": req_id2,
                "media_path": encoded,
                "output_path": out_path,
                "width": 640,
                "height": 480,
                "frame_count": 12,
                "fps": 24.0,
                "duration_seconds": 0.5,
            }),
        },
    )
    .unwrap();
    let snap = state.snapshot().unwrap();
    let proxy = snap.media[0].proxy.as_ref().unwrap();
    assert_eq!(proxy.state, "ready");
    assert_eq!(proxy.progress, 100.0);
    let url = proxy.url.as_deref().expect("ready proxy must expose a URL");
    #[cfg(any(target_os = "linux", target_os = "macos"))]
    assert!(
        url.starts_with("http://127.0.0.1:"),
        "unix proxy must keep loopback HTTP playback URL, got {url}"
    );
    #[cfg(not(any(target_os = "linux", target_os = "macos")))]
    assert_eq!(
        Path::new(url),
        // Windows playback exposes a plain drive path for the WebView asset URL.
        crate::portable_copy::plain_path(fs::canonicalize(&out_path).unwrap()).as_path()
    );

    // An envelope pointing outside the generated-proxy cache must be rejected.
    let outside_path = dir.path().join("outside.mp4");
    fs::write(&outside_path, b"not-a-proxy").unwrap();
    let nested_dir = state.paths.sequence_proxies_root.join("nested");
    fs::create_dir_all(&nested_dir).unwrap();
    let nested_path = nested_dir.join("nested.mp4");
    fs::write(&nested_path, b"nested-not-a-proxy").unwrap();
    for bad_path in [&outside_path, &nested_path] {
        worker::apply_job_envelope(
            &state,
            &WorkerEnvelope {
                message_type: "sequence_proxy_ready".into(),
                data: json!({
                    "request_id": req_id2,
                    "media_path": encoded,
                    "output_path": bad_path,
                    "width": 640,
                    "height": 480,
                    "frame_count": 12,
                    "fps": 24.0,
                    "duration_seconds": 0.5,
                }),
            },
        )
        .unwrap();
        let rejected = state.snapshot().unwrap();
        let rejected_proxy = rejected.media[0].proxy.as_ref().unwrap();
        assert_eq!(
            rejected_proxy.state,
            "failed",
            "unverified proxy path {} must not become ready",
            bad_path.display()
        );
        assert!(
            rejected_proxy.url.is_none(),
            "unverified proxy path {} must not expose a URL",
            bad_path.display()
        );
    }

    // Startup asset-protocol scope authorizes generated proxies nonrecursively, keeping
    // subdirectories and unrelated user files outside the scope.
    let app = tauri::test::mock_app();
    let scope = tauri::scope::fs::Scope::new(
        &app,
        &tauri::utils::config::FsScope::AllowedPaths(Vec::new()),
    )
    .unwrap();
    fs::create_dir_all(&state.paths.preview_root).unwrap();
    let preview_file = state.paths.preview_root.join("thumb.jpg");
    fs::write(&preview_file, b"jpg").unwrap();
    crate::authorize_asset_caches(&scope, &state.paths).unwrap();
    assert!(scope.is_allowed(&out_path));
    assert!(scope.is_allowed(&preview_file));
    assert!(!scope.is_allowed(&nested_path));
    assert!(!scope.is_allowed(&outside_path));
    assert!(!scope.is_allowed(&seq_dir));
}

#[test]
fn c17_add_folder_asks_for_consecutive_same_size_frames_and_remembers_choice() {
    let (dir, state) = test_state();
    let seq_folder = dir.path().join("render_shot");
    fs::create_dir_all(&seq_folder).unwrap();
    for i in 1..=10u32 {
        fs::write(
            seq_folder.join(format!("shot_{i:04}.png")),
            minimal_png_header(320, 240),
        )
        .unwrap();
    }
    state.grants.grant_media_folder(&seq_folder);
    let folder_str = seq_folder.to_string_lossy().into_owned();

    // Default folder_frames == 'ask' returns the sequence question without adding media.
    let (reply, to_probe) = commands::add_folder_checked(&state, &folder_str, false).unwrap();
    assert!(to_probe.is_empty());
    let reply_json = serde_json::to_value(&reply).unwrap();
    assert_eq!(reply_json["question"], "sequence");
    assert_eq!(reply_json["count"], 10);
    assert_eq!(reply_json["first"], "shot_0001.png");
    assert_eq!(reply_json["last"], "shot_0010.png");
    assert!(lock(&state.database)
        .unwrap()
        .list_media()
        .unwrap()
        .is_empty());

    // Choosing 'sequence' with remember=true persists folder_frames='sequence' and inserts 1 sequence.
    let (added, probe_paths) =
        commands::add_folder_as_checked(&state, &folder_str, "sequence", true, false).unwrap();
    assert_eq!(added.mode, "sequence");
    assert_eq!(added.media_ids.len(), 1);
    assert_eq!(probe_paths.len(), 1);
    assert_eq!(settings::load(&state.paths).0.folder_frames, "sequence");
    let media = lock(&state.database).unwrap().list_media().unwrap();
    assert_eq!(media.len(), 1);
    assert!(media[0].image_sequence);

    // Folders with fewer than 8 frames or mismatched sizes are not treated as sequences.
    let mixed_folder = dir.path().join("mixed_sizes");
    fs::create_dir_all(&mixed_folder).unwrap();
    for i in 1..=8u32 {
        let dims = if i == 5 { (640, 480) } else { (320, 240) };
        fs::write(
            mixed_folder.join(format!("frame_{i:04}.png")),
            minimal_png_header(dims.0, dims.1),
        )
        .unwrap();
    }
    assert!(commands::detect_folder_sequence(&mixed_folder).is_none());

    let gapped_folder = dir.path().join("gapped");
    fs::create_dir_all(&gapped_folder).unwrap();
    for i in [1u32, 2, 3, 4, 6, 7, 8, 9, 10] {
        fs::write(
            gapped_folder.join(format!("frame_{i:04}.png")),
            minimal_png_header(320, 240),
        )
        .unwrap();
    }
    assert!(commands::detect_folder_sequence(&gapped_folder).is_none());
}

#[test]
fn c21_coded_no_handler_opener_error_and_gtk_dialog_guard() {
    let (_dir, state) = test_state();

    // Missing desktop handler maps to { code: "no_handler", path_or_url }.
    let gio_err =
        std::io::Error::other(r#"Launcher "gio" "open" "/tmp/out.png" failed with status 4"#);
    let coded = commands::open_target_error(&gio_err, "/tmp/out.png", "could not open the output");
    let json = serde_json::to_value(&coded).unwrap();
    assert_eq!(json["code"], "no_handler");
    assert_eq!(json["path_or_url"], "/tmp/out.png");

    // Non-handler error (e.g. permission denied) remains a plain string error.
    let perm_err = std::io::Error::new(std::io::ErrorKind::PermissionDenied, "permission denied");
    let plain = commands::open_target_error(&perm_err, "/tmp/out.png", "could not open the output");
    let plain_json = serde_json::to_value(&plain).unwrap();
    assert!(plain_json.is_string());

    // GTK concurrent file-picker dialog guard prevents a second simultaneous picker.
    let guard = state
        .try_acquire_file_dialog()
        .expect("first dialog acquires guard");
    assert!(
        state.try_acquire_file_dialog().is_none(),
        "concurrent dialog must be blocked while first dialog is open"
    );
    drop(guard);
    assert!(
        state.try_acquire_file_dialog().is_some(),
        "dropping first guard allows the next dialog"
    );
}

#[test]
fn c22_k3_black_theme_maps_to_native_dark_chrome() {
    assert_eq!(
        commands::native_window_theme("black"),
        Some(tauri::Theme::Dark)
    );
    assert_eq!(
        commands::native_window_theme("dark"),
        Some(tauri::Theme::Dark)
    );
    assert_eq!(
        commands::native_window_theme("light"),
        Some(tauri::Theme::Light)
    );
    assert_eq!(commands::native_window_theme("system"), None);
}

#[test]
fn c23_secondary_feed_fallback_succeeds_and_excludes_herrei_github_io() {
    use std::io::{Read, Write};
    use std::net::TcpListener;

    // Production default feed includes a fallback and NEVER uses herrei.github.io.
    let prod = UpdateConfig {
        public_key: "key".into(),
        feed: crate::updates::DEFAULT_PRIMARY_FEED.into(),
        backend: "cpu".into(),
        engine_id: "localsr-cpu".into(),
        kind: "native".into(),
    };
    let bases = prod.feed_bases();
    assert!(
        bases.len() >= 2,
        "default feed must include a fallback host"
    );
    assert!(
        bases
            .iter()
            .all(|url| !url.to_ascii_lowercase().contains("herrei.github.io")),
        "fallback must never use herrei.github.io (301s to localsr.com)"
    );

    // Spin up a failing primary (503) and a working secondary serving JSON.
    let primary = TcpListener::bind("127.0.0.1:0").unwrap();
    let primary_addr = primary.local_addr().unwrap();
    let secondary = TcpListener::bind("127.0.0.1:0").unwrap();
    let secondary_addr = secondary.local_addr().unwrap();

    let t1 = std::thread::spawn(move || {
        if let Ok((mut stream, _)) = primary.accept() {
            let mut buf = [0u8; 512];
            let _ = stream.read(&mut buf);
            let _ = stream.write_all(
                b"HTTP/1.1 503 Service Unavailable\r\nContent-Length: 0\r\nConnection: close\r\n\r\n",
            );
        }
    });
    let body = r#"{"version":"0.8.0-beta","platforms":{}}"#;
    let t2 = std::thread::spawn(move || {
        if let Ok((mut stream, _)) = secondary.accept() {
            let mut buf = [0u8; 512];
            let _ = stream.read(&mut buf);
            let response = format!(
                "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{}",
                body.len(),
                body
            );
            let _ = stream.write_all(response.as_bytes());
        }
    });

    let config = UpdateConfig {
        public_key: "test-key".into(),
        feed: format!("http://{primary_addr}/updates,http://{secondary_addr}/updates"),
        backend: "cpu".into(),
        engine_id: "localsr-cpu".into(),
        kind: "native".into(),
    };
    let rt = tokio::runtime::Runtime::new().unwrap();
    let fetched = rt
        .block_on(engine_manager::fetch_feed_json(&config, "beta"))
        .expect("secondary fallback host must answer silently when primary returns 503");
    assert_eq!(fetched["version"], "0.8.0-beta");
    let _ = t1.join();
    let _ = t2.join();
}

#[test]
fn c25_build_info_labs_marker_and_windows_arm64_emulation_detection() {
    use crate::types::{is_arm64_emulated, BuildInfo};

    let arm_labs = BuildInfo::from_parts("aarch64", Some("1"), false);
    assert_eq!(arm_labs.arch, "arm64");
    assert!(arm_labs.labs);
    assert!(!arm_labs.emulated);

    let x64_emulated =
        BuildInfo::from_parts("x86_64", None, is_arm64_emulated("x86_64", Some(0xAA64)));
    assert_eq!(x64_emulated.arch, "x64");
    assert!(!x64_emulated.labs);
    assert!(x64_emulated.emulated);

    assert!(!is_arm64_emulated("aarch64", Some(0xAA64)));
    assert!(!is_arm64_emulated("x86_64", Some(0x8664)));
    assert!(!is_arm64_emulated("x86_64", None));
}

#[test]
fn l3_intel_mac_build_info_rosetta_cpu_only_and_checkpoint_approval_drop() {
    use crate::types::{is_macos_rosetta_emulated, BuildInfo, CapabilityInfo, DeviceChoice};

    let intel_native = BuildInfo::from_target(
        "macos",
        "x86_64",
        Some("1"),
        Some("cpu"),
        is_macos_rosetta_emulated("x86_64", Some(0)),
    );
    assert_eq!(intel_native.arch, "x64");
    assert!(intel_native.labs);
    assert!(!intel_native.emulated);
    assert_eq!(intel_native.edition.as_deref(), Some("macos-intel"));
    assert!(intel_native.is_intel_mac());
    assert!(!intel_native.allows_mps());
    assert!(!intel_native.allows_unverified_checkpoint_approval());

    let intel_rosetta = BuildInfo::from_target(
        "macos",
        "x86_64",
        Some("1"),
        Some("cpu"),
        is_macos_rosetta_emulated("x86_64", Some(1)),
    );
    assert!(intel_rosetta.emulated);
    assert_eq!(intel_rosetta.edition.as_deref(), Some("macos-intel"));
    assert!(!is_macos_rosetta_emulated("aarch64", Some(1)));
    assert!(!is_macos_rosetta_emulated("x86_64", None));

    let apple_silicon = BuildInfo::from_target("macos", "aarch64", None, Some("mps"), false);
    assert_eq!(apple_silicon.arch, "arm64");
    assert!(!apple_silicon.labs);
    assert!(!apple_silicon.emulated);
    assert_eq!(apple_silicon.edition, None);
    assert!(!apple_silicon.is_intel_mac());
    assert!(apple_silicon.allows_mps());
    assert!(apple_silicon.allows_unverified_checkpoint_approval());

    let win_arm = BuildInfo::from_target("windows", "aarch64", Some("1"), Some("qnn"), false);
    assert_eq!(win_arm.edition.as_deref(), Some("windows-arm"));
    assert!(win_arm.allows_mps());

    let linux_xpu = BuildInfo::from_target("linux", "x86_64", Some("1"), Some("xpu"), false);
    assert_eq!(linux_xpu.edition.as_deref(), Some("linux-xpu"));

    let windows_xpu = BuildInfo::from_target("windows", "x86_64", Some("1"), Some("xpu"), false);
    assert_eq!(windows_xpu.edition.as_deref(), Some("windows-xpu"));
    assert!(windows_xpu.labs);
    // The x64 DirectML edition is no Labs edition and keeps no edition name.
    let directml = BuildInfo::from_target("windows", "x86_64", None, Some("directml"), false);
    assert_eq!(directml.edition, None);

    // CPU-only device rule: MPS is stripped from capabilities and reset from saved settings.
    let mut caps = CapabilityInfo {
        system_ram_total: 16 * 1024 * 1024 * 1024,
        system_ram_available: 10 * 1024 * 1024 * 1024,
        devices: vec![
            DeviceInfo {
                id: "mps".into(),
                name: "Apple GPU (Metal)".into(),
                device_type: "mps".into(),
                total_memory: 12 * 1024 * 1024 * 1024,
                free_memory: 8 * 1024 * 1024 * 1024,
                supports_fp16: true,
                is_integrated: true,
                recommended_tile_sizes: vec![256],
                neural_engine: false,
                identity: None,
                chip: None,
                speed_modes: None,
            },
            DeviceInfo {
                id: "cpu".into(),
                name: "CPU".into(),
                device_type: "cpu".into(),
                total_memory: 16 * 1024 * 1024 * 1024,
                free_memory: 10 * 1024 * 1024 * 1024,
                supports_fp16: false,
                is_integrated: false,
                recommended_tile_sizes: vec![128],
                neural_engine: false,
                identity: None,
                chip: None,
                speed_modes: None,
            },
        ],
        device_choice: Some(DeviceChoice {
            device_id: "mps".into(),
            code: "picked".into(),
            slower_name: None,
            ..Default::default()
        }),
        ..Default::default()
    };
    let mut arm_caps = caps.clone();
    worker::sanitize_capabilities_for_build(&mut arm_caps, &apple_silicon);
    assert_eq!(arm_caps.devices.len(), 2);

    worker::sanitize_capabilities_for_build(&mut caps, &intel_native);
    assert_eq!(
        caps.devices
            .iter()
            .map(|d| d.id.as_str())
            .collect::<Vec<_>>(),
        vec!["cpu"]
    );
    assert_eq!(
        caps.device_choice.as_ref().map(|c| c.device_id.as_str()),
        Some("cpu")
    );

    let mut ui_settings = UiSettings {
        device_id: "mps".into(),
        ..Default::default()
    };
    worker::resolve_automatic_hardware_for_build(
        &mut ui_settings,
        &caps,
        true,
        false,
        &intel_native,
    );
    assert_eq!(ui_settings.device_id, "cpu");

    // Host device resolution refuses explicit "mps" on Intel Mac even if capabilities carried it.
    let (dir, state) = test_state();
    *lock(&state.capabilities).unwrap() = arm_caps;
    assert_eq!(
        commands::resolve_device_for_build(&state, "mps", &apple_silicon).unwrap(),
        "mps"
    );
    assert!(commands::resolve_device_for_build(&state, "mps", &intel_native).is_err());
    assert_eq!(
        commands::resolve_device_for_build(&state, "cpu", &intel_native).unwrap(),
        "cpu"
    );

    // Unverified pickle checkpoint approval path is dropped on Intel Mac.
    let model = dir.path().join("custom.pth");
    fs::write(&model, b"fake checkpoint").unwrap();
    state.grants.grant_model_file(&model);
    let err =
        commands::set_custom_checkpoint_consent_for_build(&state, &model, true, &intel_native)
            .unwrap_err();
    assert!(
        err.to_string().contains("Intel Mac"),
        "unexpected error: {err}"
    );
    assert!(
        !commands::checkpoint_approved_for_build(&state, &"a".repeat(64), &intel_native).unwrap()
    );
    assert_eq!(
        commands::INTEL_MAC_HELP_URL,
        "https://localsr.com/help/#intel-mac"
    );
}

#[test]
fn intel_mac_edit_refusal_names_the_edition_not_an_update() {
    use crate::commands::edit_unsupported_message;
    use crate::types::BuildInfo;

    let intel = BuildInfo::from_target("macos", "x86_64", Some("1"), Some("cpu"), false);
    assert_eq!(
        edit_unsupported_message(&intel),
        "Editing is not in the Intel Mac edition. Use Fix."
    );
    let apple_silicon = BuildInfo::from_target("macos", "aarch64", None, Some("mps"), false);
    assert_eq!(
        edit_unsupported_message(&apple_silicon),
        "This worker does not support editing. Update LocalSR."
    );
    // The Windows on ARM edition has no editing runtime either (DEFERRED T21).
    let windows_arm = BuildInfo::from_target("windows", "aarch64", Some("1"), Some("cpu"), false);
    assert_eq!(
        edit_unsupported_message(&windows_arm),
        "Editing is not in the Windows on ARM edition. Use Fix."
    );
}
