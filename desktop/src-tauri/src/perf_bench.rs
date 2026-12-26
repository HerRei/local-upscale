use std::{
    fs,
    io::{BufReader, Cursor},
    time::Instant,
};

use serde_json::json;

use crate::{
    catalog::bundled_catalog,
    commands::save_settings_checked,
    database::Database,
    job_plan::{plan_job, PlanOptions, StartRequest},
    paths::AppPaths,
    pipe_lines::{read_frame, Frame},
    preview_cache::save_jpeg_bytes,
    repair_mask::{draw_mask_over, encode_grey_png, RepairStroke, StrokeMode},
    state::AppState,
    steps::registry,
    tray::template_icon_from_rgba,
    types::{CapabilityInfo, UiSettings},
    worker::MAX_ENGINE_LINE_BYTES,
};

fn median_ms(samples: &mut [f64]) -> f64 {
    samples.sort_by(f64::total_cmp);
    let mid = samples.len() / 2;
    if samples.len().is_multiple_of(2) {
        (samples[mid - 1] + samples[mid]) * 0.5
    } else {
        samples[mid]
    }
}

fn bench_ms(iterations: usize, mut f: impl FnMut()) -> f64 {
    f();
    let mut samples = Vec::with_capacity(iterations);
    for _ in 0..iterations {
        let start = Instant::now();
        f();
        samples.push(start.elapsed().as_secs_f64() * 1000.0);
    }
    (median_ms(&mut samples) * 1000.0).round() / 1000.0
}

fn seed_populated_db(db: &Database, root: &std::path::Path, media_count: usize, job_count: usize) {
    let out_file = root.join("sample_out.png");
    fs::write(&out_file, b"png-placeholder").unwrap();
    for m in 0..media_count {
        let id = format!("m-{m:03}");
        let path = root.join(format!("in_{m:03}.png"));
        db.insert_media(
            &id,
            &path.to_string_lossy(),
            &format!("in_{m:03}.png"),
            "image",
        )
        .unwrap();
    }
    let out_str = out_file.to_string_lossy().into_owned();
    for j in 0..job_count {
        let mid = format!("m-{:03}", j % media_count);
        let jid = format!("j-{j:04}");
        let req = json!({
            "type": "job_request",
            "data": {
                "job_id": jid,
                "image_path": root.join(format!("in_{:03}.png", j % media_count)).to_string_lossy(),
                "model_path": "/models/span.pth",
                "output_path": out_str,
                "scratch_directory": root.join("scratch").to_string_lossy(),
                "output_format": "png",
                "device": "mps",
                "tile_size": 512,
                "halo": 16,
                "precision": "fp16",
                "jpeg_quality": 98,
                "preserve_metadata": true,
                "safe_memory": true,
                "output_scale": 4,
                "stages": [{"kind": "upscale", "role": "primary", "model_id": "span_photo_x4", "model_path": "/models/span.pth"}]
            }
        })
        .to_string();
        db.insert_job(&jid, &mid, &req).unwrap();
        if j + 5 < job_count {
            db.finish_job(&jid, "completed", &out_str, "").unwrap();
        }
    }
}

#[test]
#[ignore = "host performance baseline benchmark"]
fn host_baseline_timings() {
    let empty_dir = tempfile::tempdir().unwrap();
    let empty_paths = AppPaths::under(empty_dir.path());
    let init_empty_ms = bench_ms(5, || {
        let dir = tempfile::tempdir().unwrap();
        let state = AppState::from_paths(AppPaths::under(dir.path())).unwrap();
        std::hint::black_box(state);
    });
    let empty_state = AppState::from_paths(empty_paths).unwrap();
    let mut empty_snapshot_bytes = 0usize;
    let snapshot_empty_build_ms = bench_ms(15, || {
        let snap = empty_state.snapshot().unwrap();
        let bytes = serde_json::to_vec(&snap).unwrap();
        empty_snapshot_bytes = bytes.len();
        std::hint::black_box(bytes);
    });
    let empty_snap = empty_state.snapshot().unwrap();
    let snapshot_empty_serde_ms = bench_ms(15, || {
        let bytes = serde_json::to_vec(&empty_snap).unwrap();
        std::hint::black_box(bytes);
    });

    let pop_dir = tempfile::tempdir().unwrap();
    let pop_paths = AppPaths::under(pop_dir.path());
    {
        let db = Database::open(&pop_paths.database).unwrap();
        seed_populated_db(&db, pop_dir.path(), 50, 200);
    }
    let init_populated_ms = bench_ms(5, || {
        let state = AppState::from_paths(pop_paths.clone()).unwrap();
        std::hint::black_box(state);
    });
    let pop_state = AppState::from_paths(pop_paths.clone()).unwrap();
    let mut pop_snapshot_bytes = 0usize;
    let snapshot_pop_build_ms = bench_ms(15, || {
        let snap = pop_state.snapshot().unwrap();
        let bytes = serde_json::to_vec(&snap).unwrap();
        pop_snapshot_bytes = bytes.len();
        std::hint::black_box(bytes);
    });
    let pop_snap = pop_state.snapshot().unwrap();
    let snapshot_pop_serde_ms = bench_ms(15, || {
        let bytes = serde_json::to_vec(&pop_snap).unwrap();
        std::hint::black_box(bytes);
    });

    let db = Database::open(&pop_paths.database).unwrap();
    let list_jobs_ms = bench_ms(15, || {
        let jobs = db.list_jobs().unwrap();
        std::hint::black_box(jobs);
    });
    let mut list_all_results_bytes = 0usize;
    let list_all_media_results_ms = bench_ms(15, || {
        let res = db.list_all_media_results().unwrap();
        list_all_results_bytes = serde_json::to_vec(&res).unwrap().len();
        std::hint::black_box(res);
    });
    let list_media_results_ms = bench_ms(25, || {
        let res = db.list_media_results("m-000", 50, None).unwrap();
        std::hint::black_box(res);
    });
    let list_media_ms = bench_ms(25, || {
        let media = db.list_media().unwrap();
        std::hint::black_box(media);
    });
    let queued_job_count_ms = bench_ms(25, || {
        let count = db.queued_job_count().unwrap();
        std::hint::black_box(count);
    });
    let active_job_tray_info_ms = bench_ms(25, || {
        let info = db.active_job_tray_info("j-0199").unwrap();
        std::hint::black_box(info);
    });

    let update_progress_sync_full_ms = bench_ms(15, || {
        db.update_job_progress("j-0199", 42.5).unwrap();
    });

    let catalog = bundled_catalog().unwrap();
    let steps = registry();
    let caps = CapabilityInfo::detecting();
    let settings = UiSettings::default();
    let options = PlanOptions {
        source_sizes: vec![(6000, 4000)],
        ..PlanOptions::default()
    };
    let req = StartRequest {
        media_ids: vec!["m-000".into()],
        task: "upscale",
        batch_mode: false,
        recipe_name: "",
    };
    let plan_job_ms = bench_ms(50, || {
        let plan = plan_job(&catalog, steps, &caps, &settings, &options, &req);
        std::hint::black_box(plan);
    });

    let save_settings_ms = bench_ms(15, || {
        save_settings_checked(&pop_state, settings.clone()).unwrap();
    });

    let preview_dir = tempfile::tempdir().unwrap();
    let jpeg_160kb = vec![0xABu8; 160 * 1024];
    let preview_jpeg_miss_ms = bench_ms(5, || {
        let dir = tempfile::tempdir().unwrap();
        let url = save_jpeg_bytes(dir.path(), &jpeg_160kb).unwrap();
        std::hint::black_box(url);
    });
    let _ = save_jpeg_bytes(preview_dir.path(), &jpeg_160kb).unwrap();
    let preview_jpeg_hit_ms = bench_ms(25, || {
        let url = save_jpeg_bytes(preview_dir.path(), &jpeg_160kb).unwrap();
        std::hint::black_box(url);
    });
    let mut png_1mb = Vec::with_capacity(1024 * 1024);
    png_1mb.extend_from_slice(b"\x89PNG\r\n\x1a\n");
    png_1mb.resize(1024 * 1024, 0xCD);
    let preview_png_miss_ms = bench_ms(5, || {
        let dir = tempfile::tempdir().unwrap();
        let url = save_jpeg_bytes(dir.path(), &png_1mb).unwrap();
        std::hint::black_box(url);
    });

    let strokes: Vec<RepairStroke> = (0..20)
        .map(|i| RepairStroke {
            mode: StrokeMode::Paint,
            size: 32.0,
            points: vec![
                100.0 + f64::from(i) * 50.0,
                100.0 + f64::from(i) * 30.0,
                350.0 + f64::from(i) * 50.0,
                280.0 + f64::from(i) * 30.0,
            ],
        })
        .collect();
    let repair_mask_draw_24mp_ms = bench_ms(5, || {
        let mask = draw_mask_over(None, &strokes, 6000, 4000);
        std::hint::black_box(mask);
    });
    let mask_24mp = draw_mask_over(None, &strokes, 6000, 4000);
    let repair_mask_encode_grey_png_24mp_ms = bench_ms(5, || {
        let png = encode_grey_png(&mask_24mp, 6000, 4000).unwrap();
        std::hint::black_box(png);
    });

    let rgba_1024 = vec![200u8; 1024 * 1024 * 4];
    let tray_template_icon_1024_ms = bench_ms(10, || {
        let icon = template_icon_from_rgba(&rgba_1024, 1024, 1024);
        std::hint::black_box(icon);
    });

    let mut pipe_payload = Vec::new();
    for i in 0..500 {
        pipe_payload.extend_from_slice(
            format!("{{\"type\":\"progress\",\"data\":{{\"done\":{i}}}}}\n").as_bytes(),
        );
    }
    let pipe_read_500_lines_ms = bench_ms(25, || {
        let mut reader = BufReader::with_capacity(64 * 1024, Cursor::new(&pipe_payload));
        let mut line = Vec::with_capacity(1024);
        while matches!(
            read_frame(&mut reader, MAX_ENGINE_LINE_BYTES, &mut line).unwrap(),
            Frame::Line | Frame::TooLong
        ) {}
    });

    let payload = json!({
        "init_empty_ms_median": init_empty_ms,
        "init_populated_ms_median": init_populated_ms,
        "snapshot_empty_total_ms_median": snapshot_empty_build_ms,
        "snapshot_empty_serde_ms_median": snapshot_empty_serde_ms,
        "snapshot_empty_bytes": empty_snapshot_bytes,
        "snapshot_pop_total_ms_median": snapshot_pop_build_ms,
        "snapshot_pop_serde_ms_median": snapshot_pop_serde_ms,
        "snapshot_pop_bytes": pop_snapshot_bytes,
        "list_jobs_ms_median": list_jobs_ms,
        "list_all_media_results_ms_median": list_all_media_results_ms,
        "list_all_media_results_bytes": list_all_results_bytes,
        "list_media_results_ms_median": list_media_results_ms,
        "list_media_ms_median": list_media_ms,
        "queued_job_count_ms_median": queued_job_count_ms,
        "active_job_tray_info_ms_median": active_job_tray_info_ms,
        "update_job_progress_ms_median": update_progress_sync_full_ms,
        "plan_job_ms_median": plan_job_ms,
        "save_settings_ms_median": save_settings_ms,
        "preview_save_jpeg_160kb_miss_ms_median": preview_jpeg_miss_ms,
        "preview_save_jpeg_160kb_hit_ms_median": preview_jpeg_hit_ms,
        "preview_save_png_1mb_miss_ms_median": preview_png_miss_ms,
        "repair_mask_draw_24mp_20strokes_ms_median": repair_mask_draw_24mp_ms,
        "repair_mask_encode_grey_png_24mp_ms_median": repair_mask_encode_grey_png_24mp_ms,
        "tray_template_icon_1024_ms_median": tray_template_icon_1024_ms,
        "pipe_read_500_lines_ms_median": pipe_read_500_lines_ms,
    });
    println!("PERF_JSON:{payload}");
}
