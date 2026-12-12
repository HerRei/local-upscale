use super::*;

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
