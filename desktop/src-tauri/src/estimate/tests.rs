use super::*;
use crate::speeds::{Sample, SpeedKey, SpeedPoint};

fn photo_request() -> Value {
    json!({"type":"job_request","data":{"device":"cpu","output_scale":4,"precision":"auto",
        "stages":[{"kind":"upscale","model_id":"span_photo_x4"}]}})
}

fn photo() -> MediaItem {
    serde_json::from_value(json!({
        "id":"photo", "path":"/in.png", "name":"in.png", "kind":"image",
        "width":1000, "height":1000, "frame_count":1, "fps":0.0, "duration_seconds":0.0,
        "preview_data_url":"", "probe_status":"", "error":"", "selected":true
    }))
    .unwrap()
}

fn catalog() -> CatalogManifest {
    crate::catalog::load_catalog_in(tempfile::tempdir().unwrap().path()).unwrap()
}

fn database() -> (tempfile::TempDir, Database) {
    let dir = tempfile::tempdir().unwrap();
    let db = Database::open(&dir.path().join("queue.db")).unwrap();
    (dir, db)
}

fn sample(catalog: &CatalogManifest, work: &Work, source: MeasuredSource, at: u64) -> Sample {
    Sample {
        key: SpeedKey {
            model_id: work.model_id.clone(),
            model_sha256: speeds::model_digest(catalog, &work.model_id).unwrap(),
            device: work.device.clone(),
            backend: speeds::backend_for_device(&work.device).into(),
            precision: "fp32".into(),
            tile: work.tile,
            halo: work.halo,
            unit: work.unit.into(),
        },
        point: SpeedPoint {
            seconds: 0.5,
            measured_at: at,
            ..Default::default()
        },
        source,
    }
}

#[test]
fn apxh_01_auto_uses_the_precision_observed_on_its_route() {
    let dir = tempfile::tempdir().unwrap();
    let state = AppState::from_paths(crate::paths::AppPaths::under(dir.path())).unwrap();
    lock(&state.capabilities).unwrap().devices = [("cuda:0", "cuda"), ("mps", "mps")]
        .into_iter()
        .map(|(id, device_type)| DeviceInfo {
            id: id.into(),
            device_type: device_type.into(),
            supports_fp16: true,
            ..Default::default()
        })
        .collect();
    lock(&state.database)
        .unwrap()
        .insert_media("photo", "/in.png", "in.png", "image")
        .unwrap();
    for (device, backend, precision, neural) in [
        ("cuda:0", "cuda", "float16", false),
        ("mps", "mps+coreml", "fp16", true),
        ("cuda:0", "cuda", "bf16", false),
    ] {
        let mut request = photo_request();
        request["data"]["device"] = json!(device);
        request["data"]["neural_engine"] = json!(neural);
        let db = lock(&state.database).unwrap();
        db.forget_speeds().unwrap();
        let id = format!("job-{precision}");
        db.insert_job(&id, "photo", &request.to_string()).unwrap();
        drop(db);
        speeds::stage_started(
            &state,
            &json!({"job_id":id,"stage_index":0,"model_id":"span_photo_x4"}),
        );
        speeds::stage_completed(&state, &json!({"job_id":id,"stage_index":0,"stage_kind":"upscale",
            "timing":{"seconds":8.0,"units":16.0,"unit":"out_mp","backend":backend,"precision":precision}})).unwrap();
        let estimate = for_jobs(&state, &[(request.clone(), &photo())], false)
            .unwrap()
            .unwrap();
        assert_eq!(
            estimate.source,
            EstimateSource::Job,
            "{device} / {precision}"
        );
        assert_eq!(estimate.parts[0].seconds, 8.0);
        request["data"]["precision"] = json!("fp32");
        let explicit = for_jobs(&state, &[(request, &photo())], false)
            .unwrap()
            .unwrap();
        assert_eq!(explicit.source, EstimateSource::Catalog);
    }
}

#[test]
fn apxh_02_fresh_measurement_replaces_stale_stage_speed() {
    let (_dir, db) = database();
    let catalog = catalog();
    let request = photo_request();
    let work = &work_for(&catalog, &request, &photo())[0];
    let capabilities = CapabilityInfo::default();
    let now = speeds::now();
    let mut version = sample(&catalog, work, MeasuredSource::Job, now - 1);
    version.point.context.engine_version = "test old".into();
    let engine = EngineInfo {
        protocol_version: 1,
        minimum_protocol_version: 1,
        engine_id: "test".into(),
        engine_version: "new".into(),
        features: vec![],
        model_formats: vec![],
        video_engines: vec![],
    };
    let aged = sample(&catalog, work, MeasuredSource::Job, now - 121 * 86_400);
    for (stale, expected) in [(aged, Stale::Age), (version, Stale::Version)] {
        for _ in 0..2 {
            db.record_speed(&stale).unwrap();
        }
        let current = Estimator::new(&db, &catalog, &capabilities, Some(&engine), false).unwrap();
        assert_eq!(
            current.model(work, &request["data"]).0.parts[0].stale,
            Some(expected)
        );
        db.record_speed(&sample(&catalog, work, MeasuredSource::Probe, now))
            .unwrap();
        let current = Estimator::new(&db, &catalog, &capabilities, Some(&engine), false).unwrap();
        let estimate = current.model(work, &request["data"]).0;
        assert_eq!(estimate.source, EstimateSource::Probe);
        assert_eq!(estimate.parts[0].stale, None);
        db.forget_speeds().unwrap();
    }
}

#[test]
fn apxh_02_old_whole_job_yields_to_a_fresh_measured_breakdown() {
    let (_dir, db) = database();
    let catalog = catalog();
    let request = photo_request();
    let media = photo();
    let (key, units) =
        crate::queue_timing::work_profile_of(request.clone(), media.width, media.height, 0, "");
    let work = &work_for(&catalog, &request, &media)[0];
    let now = speeds::now();
    let capabilities = CapabilityInfo::default();
    let mut estimator = Estimator::new(&db, &catalog, &capabilities, None, false).unwrap();
    let old = now - 121 * 86_400;
    estimator.runs.insert(
        key.clone(),
        vec![
            WorkRun {
                key: key.clone(),
                units,
                seconds: 20.0,
                measured_at: old
            };
            2
        ],
    );
    let estimate = estimator
        .job(&request, &media, &mut HashSet::new())
        .unwrap();
    assert!(estimate.whole_job);
    assert_eq!(estimate.parts[0].stale, Some(Stale::Age));
    estimator.rows.push({
        db.record_speed(&sample(&catalog, work, MeasuredSource::Benchmark, now))
            .unwrap();
        db.speed_rows().unwrap().pop().unwrap()
    });
    let estimate = estimator
        .job(&request, &media, &mut HashSet::new())
        .unwrap();
    assert_eq!(estimate.source, EstimateSource::Benchmark);
    assert!(!estimate.whole_job);
    assert!(estimate.parts.iter().all(|part| part.stale.is_none()));
}

#[test]
fn apxh_07_video_audio_has_no_unmeasured_whole_job_estimate() {
    let (_dir, db) = database();
    let catalog = catalog();
    let capabilities = CapabilityInfo::default();
    let media = MediaItem {
        kind: "video".into(),
        width: 1920,
        height: 1080,
        has_audio: true,
        frame_count: 18_000,
        fps: 30.0,
        duration_seconds: 600.0,
        ..photo()
    };
    let mut request = json!({"type":"video_job_request","data":{
        "device":"cpu", "model_kind":"temporal", "video_model_id":"seedvr2",
        "output_scale":2, "audio_denoise":true, "audio_denoise_model_id":"deepfilternet3",
        "start_frame":30, "end_frame":89
    }});
    let estimator = Estimator::new(&db, &catalog, &capabilities, None, false).unwrap();
    assert!(estimator
        .job(&request, &media, &mut HashSet::new())
        .is_none());
    request["data"]["audio_denoise"] = json!(false);
    assert!(estimator
        .job(&request, &media, &mut HashSet::new())
        .is_some());
}

#[test]
fn apxh_08_resample_only_legacy_request_skips_inference() {
    let catalog = catalog();
    let request = json!({"type":"job_request","data":{
        "device":"cpu","model_id":"span_photo_x4","model_path":"/models/span.pth",
        "target_size":{"max_width":500}
    }});
    assert!(work_for(&catalog, &request, &photo()).is_empty());
}

#[test]
fn apxh_08_kandinsky_work_uses_the_engine_factor() {
    let catalog = catalog();
    let mut request = json!({"type":"job_request","data":{"device":"mps","output_scale":3,
        "stages":[{"kind":"upscale","model_id":"kandinsky_imagesr_2_q8"}]}});
    for scale in [Some(3), None] {
        request["data"]["output_scale"] = json!(scale);
        let work = &work_for(&catalog, &request, &photo())[0];
        assert_eq!(work.factor, 4);
        assert_eq!(
            work.units,
            crate::queue_timing::photo_bundle_tiles(1000, 1000, 4) as f64
        );
    }
}

#[test]
fn apxh_08_kandinsky_job_speeds_stay_with_the_measured_factor() {
    let dir = tempfile::tempdir().unwrap();
    let state = AppState::from_paths(crate::paths::AppPaths::under(dir.path())).unwrap();
    {
        let db = lock(&state.database).unwrap();
        db.insert_media("photo", "/in.png", "in.png", "image")
            .unwrap();
        db.update_media_probe(
            "/in.png", "image", 1000, 1000, 1, 0.0, 0.0, "", "", "", false, "",
        )
        .unwrap();
    }
    let model = "kandinsky_imagesr_2_q8";
    let mut request = json!({"type":"job_request","data":{"device":"mps","precision":"auto",
        "stages":[{"kind":"upscale","model_id":model}]}});
    for (factor, rate) in [(2, 8.0), (4, 24.0)] {
        request["data"]["output_scale"] = json!(factor);
        let id = format!("job-{factor}");
        lock(&state.database)
            .unwrap()
            .insert_job(&id, "photo", &request.to_string())
            .unwrap();
        speeds::stage_started(
            &state,
            &json!({"job_id":id,"stage_index":0,"model_id":model}),
        );
        speeds::stage_completed(&state, &json!({"job_id":id,"stage_index":0,"stage_kind":"upscale",
            "timing":{"seconds":rate,"units":1.0,"unit":"tile1024","backend":"mps","precision":"float16"}})).unwrap();
    }
    for (factor, rate) in [(2, 8.0), (4, 24.0)] {
        request["data"]["output_scale"] = json!(factor);
        let estimate = for_jobs(&state, &[(request.clone(), &photo())], false)
            .unwrap()
            .unwrap();
        let part = &estimate.parts[0];
        assert_eq!(part.source, EstimateSource::Job);
        assert_eq!(
            part.seconds,
            rate * crate::queue_timing::photo_bundle_tiles(1000, 1000, factor) as f64
        );
    }
}

#[test]
fn apxh_09_rejects_rates_that_underflow_or_overflow() {
    use crate::queue_timing::typical_rate_and_spread;
    for run in [(f64::MAX, f64::MIN_POSITIVE), (f64::MIN_POSITIVE, f64::MAX)] {
        assert_eq!(typical_rate_and_spread(&[run; 2]), None);
    }
    assert_eq!(
        typical_rate_and_spread(&[(f64::MAX, f64::MIN_POSITIVE), (1.0, 2.0), (1.0, 4.0)]),
        Some((2.0, 0.0))
    );
}

#[test]
fn apxh_11_added_step_cancels_the_common_base_range() {
    let (_dir, db) = database();
    let catalog = catalog();
    let request = photo_request();
    let base_work = &work_for(&catalog, &request, &photo())[0];
    let mut added_work = base_work.clone();
    added_work.model_id = "ddcolor_modelscope".into();
    added_work.stage = "colour".into();
    added_work.unit = "run";
    added_work.units = 1.0;
    let mut measured = sample(&catalog, &added_work, MeasuredSource::Probe, speeds::now());
    measured.point.seconds = 1.0;
    db.record_speed(&measured).unwrap();
    let capabilities = CapabilityInfo::default();
    let estimator = Estimator::new(&db, &catalog, &capabilities, None, false).unwrap();
    let base = estimator.model(base_work, &request["data"]).0;
    let added = estimator.model(&added_work, &request["data"]).0;
    assert_eq!(base.source, EstimateSource::Catalog);
    assert_eq!(added.source, EstimateSource::Probe);
    let after = Estimate::sum([base.clone(), added.clone()]).unwrap();
    let delta = after.added_after(Some(base)).unwrap();
    assert_eq!(
        (delta.low, delta.seconds, delta.high),
        (added.low, added.seconds, added.high)
    );
    assert_eq!(delta.source, EstimateSource::Probe);
    assert_eq!(delta.parts.len(), 1);
}

#[test]
fn apxh_11_mixed_whole_job_delta_keeps_the_weakest_source() {
    let before = Estimate::rough("upscale", 20.0);
    let mut after = Estimate::rough("job", 25.0);
    after.source = EstimateSource::Job;
    after.parts[0].source = EstimateSource::Job;
    after.whole_job = true;
    let delta = after.added_after(Some(before)).unwrap();
    assert_eq!(delta.source, EstimateSource::Catalog);
    assert!(!delta.whole_job);
    assert_eq!(delta.low, 0.0);
    assert!(delta.high > delta.seconds);
}

#[test]
fn apple_m1_pro_chip_matches_pro_tier_and_vosr_has_calibrated_tile_rate() {
    let (_dir, db) = database();
    let catalog = catalog();
    let gib = 1024u64.pow(3);
    let m1_pro: DeviceInfo = serde_json::from_value(json!({
        "id": "mps",
        "type": "mps",
        "name": "Apple GPU (Metal)",
        "chip": "Apple M1 Pro",
        "total_memory": 12 * gib,
        "free_memory": 8 * gib,
        "supports_fp16": true,
        "is_integrated": true,
        "recommended_tile_sizes": [256, 512],
        "neural_engine": true,
    }))
    .unwrap();
    let rx9060: DeviceInfo = serde_json::from_value(json!({
        "id": "cuda:0",
        "type": "rocm",
        "name": "AMD Radeon RX 9060 XT (ROCm)",
        "total_memory": 16 * gib,
        "free_memory": 14 * gib,
        "supports_fp16": true,
        "is_integrated": false,
        "recommended_tile_sizes": [512],
    }))
    .unwrap();
    let caps = CapabilityInfo {
        system_ram_total: 16 * gib,
        devices: vec![m1_pro, rx9060],
        ..CapabilityInfo::default()
    };
    let estimator = Estimator::new(&db, &catalog, &caps, None, false).unwrap();

    // Apple M1 Pro must hit the 1.0 Pro tier, not fall back to the 1.45 base tier (VERIFIED #8).
    let settings = crate::types::UiSettings::default();
    let mps_work = reference_work(
        &catalog,
        &settings,
        "kandinsky_imagesr_2_q8",
        "mps",
        None,
        Some(false),
    );
    let (m1_class, m1_ratio) = estimator.hardware(&mps_work);
    // A class id, not English: the window translates it (GUI round 2, D2-07).
    assert_eq!(m1_class, "apple_m1_pro");
    let cpu_work = reference_work(
        &catalog,
        &settings,
        "kandinsky_imagesr_2_q8",
        "cpu",
        None,
        Some(false),
    );
    assert_eq!(estimator.hardware(&cpu_work).0, "cpu");
    assert!(
        (m1_ratio - 1.0).abs() < 1e-6,
        "expected Apple M1 Pro ratio 1.0, got {m1_ratio}"
    );

    // VOSR 2.0 on RX 9060 XT (16 GB, ratio 0.38) for 1 MP -> 16 MP (25 tiles) was measured at ~34.7 s,
    // not Kandinsky's ~272 s (VERIFIED #8, SPEC §12).
    let vosr_work = reference_work(
        &catalog,
        &settings,
        crate::catalog::VOSR_MODEL_ID,
        "cuda:0",
        None,
        Some(false),
    );
    let kandinsky_work = reference_work(
        &catalog,
        &settings,
        "kandinsky_imagesr_2_q8",
        "cuda:0",
        None,
        Some(false),
    );
    let vosr_est = estimator.model(&vosr_work, &Value::Null).0;
    let kandinsky_est = estimator.model(&kandinsky_work, &Value::Null).0;
    assert!(
        (vosr_est.seconds - 34.7).abs() < 3.0,
        "expected VOSR 4096^2 estimate near 34.7 s on RX 9060 XT, got {}",
        vosr_est.seconds
    );
    assert!(
        kandinsky_est.seconds > 200.0,
        "expected Kandinsky estimate unchanged (>200 s), got {}",
        kandinsky_est.seconds
    );
}

#[test]
fn cold_load_overhead_is_omitted_once_model_is_warm_in_worker() {
    let dir = tempfile::tempdir().unwrap();
    let state = AppState::from_paths(crate::paths::AppPaths::under(dir.path())).unwrap();
    lock(&state.database)
        .unwrap()
        .insert_media("photo", "/in.png", "in.png", "image")
        .unwrap();
    let request = photo_request();
    let catalog = lock(&state.catalog).unwrap().clone();
    let work = &work_for(&catalog, &request, &photo())[0];
    let mut measured = sample(&catalog, work, MeasuredSource::Job, speeds::now());
    measured.point.seconds = 0.25;
    measured.point.load_seconds = Some(6.0);
    lock(&state.database)
        .unwrap()
        .record_speed(&measured)
        .unwrap();

    let cold = for_jobs(&state, &[(request.clone(), &photo())], false)
        .unwrap()
        .unwrap();
    // Simulate a finished stage on this worker so the model is now resident/warm.
    lock(&state.database)
        .unwrap()
        .insert_job("warm-1", "photo", &request.to_string())
        .unwrap();
    speeds::stage_started(
        &state,
        &json!({"job_id": "warm-1", "stage_index": 0, "model_id": "span_photo_x4"}),
    );
    speeds::stage_completed(
        &state,
        &json!({
            "job_id": "warm-1",
            "stage_index": 0,
            "stage_kind": "upscale",
            "timing": {
                "seconds": 4.0,
                "units": 16.0,
                "unit": "out_mp",
                "backend": "cpu",
                "precision": "fp32",
                "load_seconds": 6.0
            }
        }),
    )
    .unwrap();

    let warm = for_jobs(&state, &[(request, &photo())], false)
        .unwrap()
        .unwrap();
    assert!(
        cold.seconds - warm.seconds >= 5.0,
        "expected warm estimate ({:.2}s) to omit cold load overhead from cold estimate ({:.2}s)",
        warm.seconds,
        cold.seconds
    );
}

#[test]
fn bench_v4_arch_row_estimates_uninstalled_model_yields_to_direct_and_checks_digest_and_ne() {
    let (_dir, db) = database();
    let digest = "a1b2c3d4e5f60718".repeat(4);
    let mut manifest = serde_json::to_value(catalog()).unwrap();
    for model in manifest["models"].as_array_mut().unwrap() {
        model["installed"] = json!(false);
        if model["model_id"] == "span_photo_x4" {
            model["bench_profile"] = json!("span_48x6_x4");
            model["bench_profile_digest"] = json!(digest);
        }
    }
    let cat: CatalogManifest = serde_json::from_value(manifest).unwrap();
    let capabilities = CapabilityInfo {
        devices: vec![DeviceInfo {
            id: "mps".into(),
            name: "Apple M1 Pro GPU".into(),
            device_type: "mps".into(),
            supports_fp16: true,
            neural_engine: true,
            ..Default::default()
        }],
        ..Default::default()
    };
    let mut req = photo_request();
    req["data"]["device"] = json!("mps");
    req["data"]["neural_engine"] = json!(false);
    let work = &work_for(&cat, &req, &photo())[0];

    let ctx = speeds::SpeedContext {
        requested_precision: "auto".into(),
        ..Default::default()
    };

    // 1. Mismatched digest arch row is ignored (falls back to catalog).
    let wrong_arch = Sample {
        key: SpeedKey {
            model_id: "arch-span_48x6_x4".into(),
            model_sha256: "f".repeat(64),
            device: "mps".into(),
            backend: "mps".into(),
            precision: "float16".into(),
            tile: 256,
            halo: 16,
            unit: "out_mp".into(),
        },
        point: SpeedPoint {
            seconds: 0.25,
            measured_at: speeds::now(),
            spread: 0.02,
            context: ctx.clone(),
            ..Default::default()
        },
        source: MeasuredSource::Benchmark,
    };
    db.record_speed(&wrong_arch).unwrap();
    let est = Estimator::new(&db, &cat, &capabilities, None, false)
        .unwrap()
        .model(work, &req["data"])
        .0;
    assert_eq!(serde_json::to_value(est.source).unwrap(), json!("catalog"));

    // 2. Matching digest arch row gives Arch estimate for not-downloaded model,
    // with tile/halo overhead scaling and spread >= 0.15.
    db.forget_speeds().unwrap();
    let good_arch = Sample {
        key: SpeedKey {
            model_sha256: digest.clone(),
            ..wrong_arch.key.clone()
        },
        ..wrong_arch
    };
    db.record_speed(&good_arch).unwrap();
    let est = Estimator::new(&db, &cat, &capabilities, None, false)
        .unwrap()
        .model(work, &req["data"])
        .0;
    assert_eq!(serde_json::to_value(est.source).unwrap(), json!("arch"));
    let overhead =
        |tile: u32, halo: u32| (1.0 + 2.0 * f64::from(halo) / f64::from(tile.max(1))).powi(2);
    let expected = 0.25 * work.units * (overhead(work.tile, work.halo) / overhead(256, 16));
    assert!((est.seconds - expected).abs() < 1e-6);
    assert!((est.low - expected * 0.85).abs() < 1e-6);
    assert!((est.high - expected * 1.15).abs() < 1e-6);

    // 3. Direct row (even 1-sample Job) always outranks the arch row.
    let direct = Sample {
        key: SpeedKey {
            model_id: work.model_id.clone(),
            model_sha256: speeds::model_digest(&cat, &work.model_id).unwrap(),
            device: "mps".into(),
            backend: "mps".into(),
            precision: "float16".into(),
            tile: 256,
            halo: 16,
            unit: "out_mp".into(),
        },
        point: SpeedPoint {
            seconds: 0.10,
            measured_at: speeds::now(),
            context: ctx.clone(),
            ..Default::default()
        },
        source: MeasuredSource::Job,
    };
    db.record_speed(&direct).unwrap();
    let est = Estimator::new(&db, &cat, &capabilities, None, false)
        .unwrap()
        .model(work, &req["data"])
        .0;
    assert_eq!(serde_json::to_value(est.source).unwrap(), json!("job"));

    // 4. Neural Engine route works with an NE arch row.
    db.forget_speeds().unwrap();
    let ne_arch = Sample {
        key: SpeedKey {
            model_id: "arch-span_48x6_x4".into(),
            model_sha256: digest,
            device: "mps".into(),
            backend: "mps+coreml".into(),
            precision: "float16".into(),
            tile: 256,
            halo: 16,
            unit: "out_mp".into(),
        },
        point: SpeedPoint {
            seconds: 0.05,
            measured_at: speeds::now(),
            spread: 0.03,
            context: ctx,
            ..Default::default()
        },
        source: MeasuredSource::Benchmark,
    };
    db.record_speed(&ne_arch).unwrap();
    let mut ne_req = photo_request();
    ne_req["data"]["device"] = json!("neural-engine");
    ne_req["data"]["neural_engine"] = json!(true);
    let ne_work = &work_for(&cat, &ne_req, &photo())[0];
    assert!(ne_work.neural_engine);
    // Finest never takes the Core ML route (core/speed_modes.py uses_neural_engine).
    let mut finest_req = ne_req.clone();
    finest_req["data"]["speed_mode"] = json!("finest");
    assert!(!work_for(&cat, &finest_req, &photo())[0].neural_engine);
    let est = Estimator::new(&db, &cat, &capabilities, None, false)
        .unwrap()
        .model(ne_work, &ne_req["data"])
        .0;
    assert_eq!(serde_json::to_value(est.source).unwrap(), json!("arch"));
    let expected_ne =
        0.05 * ne_work.units * (overhead(ne_work.tile, ne_work.halo) / overhead(256, 16));
    assert!((est.seconds - expected_ne).abs() < 1e-6);

    // 5. part_rank ordering: Job>=2 (0) < Probe/Benchmark (1) < Job 1 (2) < Arch (3) < Anchor (4) < Shared (5) < Catalog (6).
    let part = |source, samples| EstimatePart {
        model_id: "m".into(),
        stage: "upscale".into(),
        seconds: 1.0,
        source,
        measured_at: None,
        samples,
        stale: None,
        anchor_model_id: None,
        work: None,
        bounds: (0.0, 0.0),
    };
    assert_eq!(part_rank(&part(EstimateSource::Job, Some(2))), 0);
    assert_eq!(part_rank(&part(EstimateSource::Probe, None)), 1);
    assert_eq!(part_rank(&part(EstimateSource::Benchmark, None)), 1);
    assert_eq!(part_rank(&part(EstimateSource::Job, Some(1))), 2);
    assert_eq!(part_rank(&part(EstimateSource::Arch, None)), 3);
    assert_eq!(part_rank(&part(EstimateSource::Anchor, None)), 4);
    assert_eq!(part_rank(&part(EstimateSource::Shared, None)), 5);
    assert_eq!(part_rank(&part(EstimateSource::Catalog, None)), 6);
}

/// One rule with the engine (coreml_runtime.catalog_coreml_units, exported as the catalog's
/// `core_ml_units`): the job estimate counts a model as running on the Neural Engine exactly
/// when Core ML takes it there first and it does not share the photo's tile statistics.
#[test]
fn neural_engine_routes_follow_the_engines_core_ml_rule() {
    let cat = catalog();
    let model = |id: &str| cat.models.iter().find(|m| m.model_id == id).unwrap();
    for id in [
        "span_photo_x4",
        "realplksr_nomoswebphoto_x4",
        "realesrgan_x4plus",
        "localsr_faces_x1",
    ] {
        assert!(supports_neural_engine(model(id)), "{id}");
    }
    for id in ["denoise_realplksr_1x", "hat_s_x4", "nafnet_sidd_width64"] {
        assert!(!supports_neural_engine(model(id)), "{id}");
    }
    // Best's job on the Apple GPU with the Neural Engine on is a Neural Engine job, so its own
    // Core ML speed rows count; the 1x denoiser's stays a GPU job.
    for (id, neural) in [
        ("realplksr_nomoswebphoto_x4", true),
        ("denoise_realplksr_1x", false),
    ] {
        let mut request = photo_request();
        request["data"]["device"] = json!("mps");
        request["data"]["neural_engine"] = json!(true);
        request["data"]["stages"] = json!([{"kind":"upscale","model_id":id}]);
        let work = work_for(&cat, &request, &photo());
        assert_eq!(work[0].neural_engine, neural, "{id}");
    }
}

/// Recover (Labs): seconds per output MP from the measured T4, Radeon VII and M1 Pro runs
/// (M1 Pro, lane 441: 1 MP in ~64 s, 12 MP in 601 s), plus the model load that every photo
/// pays.
#[test]
fn recover_estimates_its_megapixels_from_the_measured_rates_and_its_load() {
    let (_dir, db) = database();
    let catalog = catalog();
    let gib = 1024u64.pow(3);
    let device = |id: &str, kind: &str, name: &str, chip: Option<&str>, gb: u64| -> DeviceInfo {
        serde_json::from_value(json!({
            "id": id, "type": kind, "name": name, "chip": chip,
            "total_memory": gb * gib, "free_memory": gb * gib,
            "supports_fp16": true, "is_integrated": kind == "mps",
            "recommended_tile_sizes": [512],
        }))
        .unwrap()
    };
    let request = |device: &str, scale: u32| {
        json!({"type":"job_request","data":{"device":device,"output_scale":scale,
            "precision":"auto","stages":[{"kind":"upscale","role":"primary",
            "model_id":crate::catalog::RECOVER_MODEL_ID}]}})
    };
    for (kind, name, chip, gb, per_mp) in [
        ("cuda", "Tesla T4", None, 15, 10.5),
        ("rocm", "AMD Radeon VII (ROCm)", None, 16, 22.0),
        ("mps", "Apple GPU (Metal)", Some("Apple M1 Pro"), 16, 50.0),
    ] {
        let id = if kind == "mps" { "mps" } else { "cuda:0" };
        let caps = CapabilityInfo {
            system_ram_total: 16 * gib,
            devices: vec![device(id, kind, name, chip, gb)],
            ..CapabilityInfo::default()
        };
        let estimator = Estimator::new(&db, &catalog, &caps, None, false).unwrap();
        // A 1 MP photo at 2×: 4 MP of result.
        let works = work_for(&catalog, &request(id, 2), &photo());
        assert_eq!(works.len(), 1, "{kind}");
        let work = &works[0];
        assert_eq!(
            (work.unit, work.units, work.factor),
            ("out_mp", 4.0, 2),
            "{kind}"
        );
        let estimate = estimator.model(work, &Value::Null).0;
        assert_eq!(
            estimate.source,
            EstimateSource::Catalog,
            "{kind}: a rough guess"
        );
        let expected = 25.0 + 4.0 * per_mp;
        assert!(
            (estimate.seconds - expected).abs() < 0.5,
            "{kind}: expected {expected} s, got {}",
            estimate.seconds
        );
        // Recover runs at the same size too: the stage stays in the work.
        let same = work_for(&catalog, &request(id, 1), &photo());
        assert_eq!((same[0].units, same[0].factor), (1.0, 1), "{kind}");
        let (_, units) = crate::queue_timing::work_profile_of(request(id, 1), 1000, 1000, 1, "");
        assert!((units - 1.0).abs() < 1e-9, "{kind}: {units}");
    }
}

#[test]
fn recover_reference_work_is_megapixels_not_kandinsky_tiles() {
    let catalog = catalog();
    let settings = crate::types::UiSettings::default();
    let work = reference_work(
        &catalog,
        &settings,
        crate::catalog::RECOVER_MODEL_ID,
        "cuda:0",
        None,
        Some(false),
    );
    assert_eq!((work.unit, work.units, work.factor), ("out_mp", 16.0, 4));
}

#[test]
fn klein_on_the_cpu_route_has_a_fixed_part_and_a_part_per_pixel() {
    // Q8_0 took 2.8 times as long at 1024 px as at 512 px on the measured run, not 4 times.
    assert_eq!(klein_cpu_seconds("flux2_klein_4b_q4_0", 512), 180.0);
    assert_eq!(klein_cpu_seconds("flux2_klein_4b_q8_0", 512), 210.0);
    let ratio = klein_cpu_seconds("flux2_klein_4b_q8_0", 1024)
        / klein_cpu_seconds("flux2_klein_4b_q8_0", 512);
    assert!((ratio - 2.8).abs() < 1e-9, "{ratio}");
    assert!((klein_cpu_seconds("flux2_klein_4b_q4_0", 768) - 315.0).abs() < 1e-9);
}

/// One CPU job of `span_photo_x4` measured by the engine: `units` output MP in `seconds`.
fn record_cpu_stage(state: &AppState, id: &str, seconds: f64, units: f64) {
    let db = lock(&state.database).unwrap();
    db.insert_job(id, "photo", &photo_request().to_string())
        .unwrap();
    drop(db);
    speeds::stage_started(
        state,
        &json!({"job_id":id,"stage_index":0,"model_id":"span_photo_x4"}),
    );
    speeds::stage_completed(
        state,
        &json!({"job_id":id,"stage_index":0,"stage_kind":"upscale",
            "timing":{"seconds":seconds,"units":units,"unit":"out_mp","backend":"cpu",
                "precision":"float32"}}),
    )
    .unwrap();
}

#[test]
fn a2_06_tiny_photos_do_not_set_the_speed_of_large_ones() {
    // A2-06 "8 h 10 min" for a 13 s job: a 1 x 1 photo's stage is all fixed cost. Its
    // seconds per output MP are thousands of times a real photo's, and three of them in a
    // row replaced the measured window.
    let dir = tempfile::tempdir().unwrap();
    let state = AppState::from_paths(crate::paths::AppPaths::under(dir.path())).unwrap();
    lock(&state.database)
        .unwrap()
        .insert_media("photo", "/in.png", "in.png", "image")
        .unwrap();
    record_cpu_stage(&state, "big", 8.0, 16.0);
    for index in 0..4 {
        // 1 x 1 -> 4 x 4 px in 0.2 s: 12 500 s per output MP.
        record_cpu_stage(&state, &format!("tiny-{index}"), 0.2, 16.0 / 1e6);
    }
    let estimate = for_jobs(&state, &[(photo_request(), &photo())], false)
        .unwrap()
        .unwrap();
    assert_eq!(estimate.source, EstimateSource::Job);
    assert_eq!(estimate.parts[0].seconds, 8.0, "{estimate:?}");
}

#[test]
fn a2_06_whole_job_time_is_not_stretched_far_past_the_runs_it_has_seen() {
    // Two 64 x 64 px runs are one tile each, mostly fixed cost: their seconds per tile must
    // not be multiplied by the 16 tiles of a 1000 x 1000 px photo.
    let dir = tempfile::tempdir().unwrap();
    let state = AppState::from_paths(crate::paths::AppPaths::under(dir.path())).unwrap();
    let db = lock(&state.database).unwrap();
    db.insert_media("small", "/small.png", "small.png", "image")
        .unwrap();
    db.update_media_probe(
        "/small.png",
        "image",
        64,
        64,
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
    for (id, seconds) in [("s1", 2.0), ("s2", 2.2)] {
        db.insert_job(id, "small", &photo_request().to_string())
            .unwrap();
        db.finish_job(id, "completed", "out.png", "").unwrap();
        db.record_job_duration(id, seconds).unwrap();
    }
    drop(db);
    let mut small = photo();
    (small.width, small.height) = (64, 64);
    let same_size = for_jobs(&state, &[(photo_request(), &small)], false)
        .unwrap()
        .unwrap();
    assert!(same_size.whole_job, "{same_size:?}");
    let large = for_jobs(&state, &[(photo_request(), &photo())], false)
        .unwrap()
        .unwrap();
    assert!(!large.whole_job, "{large:?}");
}
