use super::*;

#[test]
fn a_request_that_is_not_json_does_not_block_the_rest_of_the_queue() {
    let directory = tempfile::tempdir().unwrap();
    let db = Database::open(&directory.path().join("queue.db")).unwrap();
    db.insert_media("m", "/tmp/m.png", "m", "image").unwrap();
    db.insert_job("bad", "m", "{ not json").unwrap();
    db.insert_job(
            "good",
            "m",
            r#"{"type":"job_request","data":{"output_path":"/out/a.png","model_path":"/models/x.pth"}}"#,
        )
        .unwrap();
    assert_eq!(
        db.unfinished_output_paths().unwrap(),
        [std::path::PathBuf::from("/out/a.png")]
    );
    assert!(db
        .unfinished_job_needs_model(Path::new("/models/x.pth"))
        .unwrap());
}

#[test]
fn a_stored_image_side_out_of_range_does_not_fail_the_media_list() {
    let directory = tempfile::tempdir().unwrap();
    let db = Database::open(&directory.path().join("queue.db")).unwrap();
    db.connection
            .execute(
                "INSERT INTO media (id, path, name, kind, width, height, created_at) VALUES ('m','/p','n','image', 9999999999, -4, 1)",
                [],
            )
            .unwrap();
    let media = db.list_media().unwrap();
    assert_eq!((media[0].width, media[0].height), (u32::MAX, 0));
}

#[test]
fn a_job_that_has_ended_cannot_be_changed_by_later_updates() {
    let directory = tempfile::tempdir().unwrap();
    let db = Database::open(&directory.path().join("queue.db")).unwrap();
    db.insert_media("m", "/tmp/m.png", "m", "image").unwrap();
    for (id, status) in [
        ("done", "completed"),
        ("broken", "failed"),
        ("stopped", "cancelled"),
    ] {
        db.insert_job(id, "m", "{}").unwrap();
        db.finish_job(id, status, "/out/first.png", "first")
            .unwrap();
        db.set_job_status(id, "running").unwrap();
        db.update_job_progress(id, 40.0).unwrap();
        db.finish_job(id, "failed", "/out/second.png", "second")
            .unwrap();
        let job = db
            .list_jobs()
            .unwrap()
            .into_iter()
            .find(|job| job.id == id)
            .unwrap();
        assert_eq!(job.status, status);
        assert_eq!(job.output_path, "/out/first.png");
        assert_eq!(job.error, "first");
    }
    assert!(db.job_has_ended("done").unwrap());
    db.insert_job("open", "m", "{}").unwrap();
    assert!(!db.job_has_ended("open").unwrap());
    assert!(!db.job_has_ended("unknown").unwrap());
}

#[test]
fn a_job_that_is_being_cancelled_stays_so_when_a_late_start_or_progress_arrives() {
    let directory = tempfile::tempdir().unwrap();
    let db = Database::open(&directory.path().join("queue.db")).unwrap();
    db.insert_media("m", "/tmp/m.png", "m", "image").unwrap();
    db.insert_job("j", "m", "{}").unwrap();
    db.set_job_status("j", "running").unwrap();
    db.mark_cancelling("j").unwrap();
    db.set_job_status("j", "running").unwrap();
    db.update_job_progress("j", 30.0).unwrap();
    let job = db.list_jobs().unwrap().remove(0);
    assert_eq!(job.status, "cancelling");
    db.finish_job("j", "cancelled", "", "Cancelled by the user.")
        .unwrap();
    assert_eq!(db.list_jobs().unwrap().remove(0).status, "cancelled");
}

#[test]
fn a_job_record_says_whether_it_ran_a_section_of_a_video() {
    let directory = tempfile::tempdir().unwrap();
    let db = Database::open(&directory.path().join("queue.db")).unwrap();
    db.insert_media("m", "/tmp/m.mp4", "m", "video").unwrap();
    let section = r#"{"type":"video_job_request","data":{"start_frame":3,"end_frame":9}}"#;
    let whole = r#"{"type":"video_job_request","data":{"start_frame":null,"end_frame":null}}"#;
    db.insert_job("section", "m", section).unwrap();
    db.insert_job("whole", "m", whole).unwrap();
    db.insert_job("other", "m", "{}").unwrap();
    // A failed preview leaves no clip; the flag comes from the recorded request alone.
    db.finish_job("section", "failed", "", "boom").unwrap();
    let jobs = db.list_jobs().unwrap();
    let flag = |id: &str| jobs.iter().find(|job| job.id == id).unwrap().section;
    assert!(flag("section"));
    assert!(!flag("whole"));
    assert!(!flag("other"));
}

#[test]
fn a_file_that_is_not_a_database_is_moved_aside_and_a_new_queue_made() {
    let directory = tempfile::tempdir().unwrap();
    let path = directory.path().join("queue.sqlite3");
    std::fs::write(&path, b"cut off by a sync tool\n".repeat(50)).unwrap();
    let (db, moved) = Database::open_or_set_aside(&path).unwrap();
    let moved = moved.unwrap();
    assert!(moved
        .file_name()
        .unwrap()
        .to_string_lossy()
        .starts_with("queue.damaged-"));
    assert!(moved.to_string_lossy().ends_with(".sqlite3"));
    assert_eq!(
        std::fs::read(&moved).unwrap(),
        b"cut off by a sync tool\n".repeat(50)
    );
    assert!(db.list_media().unwrap().is_empty());
    db.insert_media("m", "/tmp/m.png", "m", "image").unwrap();
}

#[test]
fn a_sound_queue_is_opened_as_it_is() {
    let directory = tempfile::tempdir().unwrap();
    let path = directory.path().join("queue.sqlite3");
    drop(Database::open(&path).unwrap());
    {
        let db = Database::open(&path).unwrap();
        db.insert_media("m", "/tmp/m.png", "m", "image").unwrap();
    }
    let (db, moved) = Database::open_or_set_aside(&path).unwrap();
    assert!(moved.is_none());
    assert_eq!(db.list_media().unwrap().len(), 1);
}

#[test]
fn a_queue_whose_tables_do_not_fit_is_moved_aside() {
    let directory = tempfile::tempdir().unwrap();
    let path = directory.path().join("queue.sqlite3");
    Connection::open(&path)
        .unwrap()
        .execute_batch("CREATE TABLE jobs (id TEXT); CREATE TABLE media (id TEXT);")
        .unwrap();
    let (db, moved) = Database::open_or_set_aside(&path).unwrap();
    assert!(moved.unwrap().is_file());
    assert!(db.list_jobs().unwrap().is_empty());
}

#[test]
fn a_queue_that_cannot_be_opened_for_another_reason_is_left_where_it_is() {
    let directory = tempfile::tempdir().unwrap();
    let path = directory.path().join("queue.sqlite3");
    std::fs::create_dir(&path).unwrap();
    assert!(Database::open_or_set_aside(&path).is_err());
    assert!(path.is_dir());
    assert_eq!(std::fs::read_dir(directory.path()).unwrap().count(), 1);
}

#[test]
fn only_the_newest_damaged_copies_are_kept() {
    let directory = tempfile::tempdir().unwrap();
    let path = directory.path().join("queue.sqlite3");
    let mut moved = Vec::new();
    for round in 0..5 {
        std::fs::write(&path, format!("damaged {round}")).unwrap();
        moved.push(Database::open_or_set_aside(&path).unwrap().1.unwrap());
    }
    let kept: Vec<_> = moved.iter().filter(|file| file.exists()).collect();
    assert_eq!(kept.len(), KEPT_DAMAGED_FILES);
    assert!(moved[4].exists() && !moved[0].exists());
    assert_eq!(std::fs::read(&moved[4]).unwrap(), b"damaged 4");
}

fn job(id: &str, media: &str, request: &str, ui: &str) -> NewJob {
    NewJob {
        chained_from: None,
        id: id.into(),
        media_id: media.into(),
        request_json: request.into(),
        ui_json: ui.into(),
    }
}

#[test]
fn result_outputs_are_authorized_for_their_own_media_only() {
    let directory = tempfile::tempdir().unwrap();
    let directory_root = std::fs::canonicalize(directory.path()).unwrap();
    let db = Database::open(&directory_root.as_path().join("queue.db")).unwrap();
    let path = directory_root.as_path().join("output.png");
    std::fs::write(&path, "preview").unwrap();
    let path = path.to_str().unwrap();
    for media in ["m", "other"] {
        db.insert_media(media, &format!("/tmp/{media}.png"), media, "image")
            .unwrap();
    }
    db.insert_job("done", "m", r#"{"type":"job_request"}"#)
        .unwrap();
    db.finish_job("done", "completed", path, "").unwrap();
    db.insert_job(
        "edit",
        "m",
        r#"{"type":"edit_job_request","data":{"model_id":"qwen"}}"#,
    )
    .unwrap();
    db.finish_job("edit", "completed", path, "").unwrap();
    db.insert_job("failed", "m", "{}").unwrap();
    db.finish_job("failed", "failed", "", "broken").unwrap();
    db.insert_job("queued", "m", "{}").unwrap();
    assert_eq!(db.media_result_output("m", "done").unwrap(), path);
    // An Edit result can be shown on its own; the UI decides about a split.
    assert_eq!(db.media_result_output("m", "edit").unwrap(), path);
    for (media, job) in [
        ("other", "done"),
        ("m", "failed"),
        ("m", "queued"),
        ("m", "nope"),
    ] {
        assert!(db.media_result_output(media, job).is_err(), "{media}/{job}");
    }
    std::fs::remove_file(path).unwrap();
    assert!(db.media_result_output("m", "done").is_err());
}

#[cfg(unix)]
#[test]
fn a_result_replaced_by_a_link_is_no_longer_available() {
    let directory = tempfile::tempdir().unwrap();
    let directory_root = std::fs::canonicalize(directory.path()).unwrap();
    let db = Database::open(&directory_root.as_path().join("queue.db")).unwrap();
    let output = directory_root.as_path().join("output.png");
    let private = directory_root.as_path().join("private.png");
    std::fs::write(&output, "result").unwrap();
    std::fs::write(&private, "private").unwrap();
    db.insert_media("m", "/tmp/m.png", "m", "image").unwrap();
    db.insert_job("done", "m", "{}").unwrap();
    db.finish_job("done", "completed", output.to_str().unwrap(), "")
        .unwrap();
    assert!(db.media_result_output("m", "done").is_ok());
    std::fs::remove_file(&output).unwrap();
    std::os::unix::fs::symlink(&private, &output).unwrap();
    assert!(db.media_result_output("m", "done").is_err());
}

#[test]
fn all_media_results_include_unavailable_and_older_outputs() {
    let directory = tempfile::tempdir().unwrap();
    let db = Database::open(&directory.path().join("queue.db")).unwrap();
    for media in ["m", "other"] {
        db.insert_media(media, &format!("/tmp/{media}.png"), media, "image")
            .unwrap();
    }
    let path = directory.path().join("kept.png");
    std::fs::write(&path, "pixels").unwrap();
    for index in 0..55 {
        let id = format!("job-{index}");
        db.insert_job(&id, "m", "{}").unwrap();
        db.finish_job(
            &id,
            "completed",
            if index == 0 {
                path.to_str().unwrap()
            } else {
                "/missing.png"
            },
            "",
        )
        .unwrap();
    }
    let groups = db.list_all_media_results().unwrap();
    let group = groups.iter().find(|g| g.media_id == "m").unwrap();
    assert_eq!(group.results.len(), 55);
    assert_eq!(group.available_count, 1);
    assert_eq!(group.default_result_id.as_deref(), Some("job-0"));
    assert!(groups
        .iter()
        .any(|g| g.media_id == "other" && g.results.is_empty()));
    std::fs::remove_file(path).unwrap();
    assert_eq!(
        db.list_all_media_results()
            .unwrap()
            .iter()
            .find(|g| g.media_id == "m")
            .unwrap()
            .available_count,
        0
    );
}

#[test]
fn history_is_paginated_independently_of_the_bounded_snapshot() {
    let directory = tempfile::tempdir().unwrap();
    let db = Database::open(&directory.path().join("queue.db")).unwrap();
    db.insert_media("m", "/tmp/history.png", "history.png", "image")
        .unwrap();
    let kept = directory.path().join("kept.png");
    std::fs::write(&kept, "pixels").unwrap();
    db.durable(|| {
        let tx = db.connection.unchecked_transaction()?;
        for index in 0..250 {
            let id = format!("result-{index:03}");
            db.insert_job(&id, "m", r#"{"type":"job_request","data":{"output_scale":2,"model_path":"/models/swinir.pth","stages":[{"kind":"upscale","model_id":"swinir","model_path":"/models/swinir.pth"}]}}"#)?;
            let output = if index == 3 {
                kept.to_str().unwrap()
            } else {
                "/tmp/no-such-output.png"
            };
            db.finish_job(&id, "completed", output, "Blur fix skipped")?;
        }
        tx.commit()?;
        Ok(())
    })
    .unwrap();
    // Every job finished in the same millisecond: insertion order decides,
    // not the job id (result-249 sorts after result-25 as text).
    db.connection
        .execute("UPDATE jobs SET updated_at=100", [])
        .unwrap();
    let first = db.list_media_results("m", 50, None).unwrap();
    assert_eq!(first.total_count, 250);
    assert_eq!(first.completed_count, 250);
    assert_eq!(first.available_count, 1);
    assert_eq!(first.results.len(), 50);
    assert_eq!(first.results[0].job_id, "result-249");
    assert_eq!(first.results[0].notes, "Blur fix skipped");
    assert_eq!(first.results[0].kind, "upscale");
    assert_eq!(first.results[0].scale, 2);
    assert!(first.results[0].ui.is_none());
    assert!(!first.results[0].available);
    // The default is the newest result whose file exists, beyond this page.
    assert_eq!(first.default_result_id.as_deref(), Some("result-003"));
    let second = db
        .list_media_results("m", 50, first.next_before.as_deref())
        .unwrap();
    assert_eq!(second.results[0].job_id, "result-199");
    let mut before = second.next_before;
    let mut pages = 2;
    while let Some(cursor) = before {
        let page = db.list_media_results("m", 50, Some(&cursor)).unwrap();
        before = page.next_before;
        pages += 1;
    }
    assert_eq!(pages, 5);
    assert_eq!(db.list_jobs().unwrap().len(), 200);
}

#[test]
fn history_lists_failed_attempts_with_their_reason_but_never_as_default() {
    let directory = tempfile::tempdir().unwrap();
    let db = Database::open(&directory.path().join("queue.db")).unwrap();
    db.insert_media("m", "/tmp/a.png", "a.png", "image")
        .unwrap();
    let output = directory.path().join("a_upscaled_4x.png");
    std::fs::write(&output, "pixels").unwrap();
    db.insert_job("done", "m", "{}").unwrap();
    db.finish_job("done", "completed", output.to_str().unwrap(), "")
        .unwrap();
    db.insert_job("broken", "m", "{}").unwrap();
    db.finish_job("broken", "failed", "", "Out of memory")
        .unwrap();
    db.insert_job("running", "m", "{}").unwrap();
    db.set_job_status("running", "running").unwrap();
    let history = db.list_media_results("m", 50, None).unwrap();
    assert_eq!(
        history
            .results
            .iter()
            .map(|r| (r.job_id.as_str(), r.status.as_str(), r.notes.as_str()))
            .collect::<Vec<_>>(),
        vec![
            ("broken", "failed", "Out of memory"),
            ("done", "completed", "")
        ]
    );
    assert_eq!(history.default_result_id.as_deref(), Some("done"));
    assert_eq!((history.total_count, history.completed_count), (2, 1));
}

#[test]
fn admission_keeps_ui_metadata_out_of_worker_requests_and_rolls_back() {
    let directory = tempfile::tempdir().unwrap();
    let db = Database::open(&directory.path().join("queue.db")).unwrap();
    db.insert_media("m", "/tmp/a.png", "a.png", "image")
        .unwrap();
    let request =
        r#"{"type":"job_request","data":{"model_path":"swinir.pth","output_path":"/out/a.png"}}"#;
    let ui = r#"{"quality":"custom","content":"photo","recipe_name":"My recipe","fixes":["blur"]}"#;
    // A failing insert (a duplicate id) leaves nothing behind.
    assert!(db
        .admit_jobs(|_| Ok(vec![
            job("one", "m", request, ui),
            job("one", "m", request, ui)
        ]))
        .is_err());
    assert!(db.list_jobs().unwrap().is_empty());
    // A failing build leaves nothing behind either.
    assert!(db
        .admit_jobs(|_| Err(AppError::Validation("no".into())))
        .is_err());
    db.admit_jobs(|reserved| {
        assert!(reserved.contains(Path::new("/tmp/a.png")));
        assert!(!reserved.contains(Path::new("/out/a.png")));
        Ok(vec![job("one", "m", request, ui)])
    })
    .unwrap();
    assert_eq!(db.next_queued_job().unwrap().unwrap().request_json, request);
    assert_eq!(db.list_jobs().unwrap()[0].model_label, "swinir");
    // The check for the same job in the queue is part of the same admission.
    assert_eq!(
        db.admit_jobs(|_| Ok(vec![job("two", "m", request, ui)]))
            .unwrap_err()
            .to_string(),
        "This file is already in the queue with these settings."
    );
    db.insert_media("n", "/tmp/n.png", "n.png", "image")
        .unwrap();
    db.admit_jobs(|reserved| {
        assert!(reserved.contains(Path::new("/out/a.png")));
        Ok(vec![])
    })
    .unwrap();
    db.finish_job("one", "failed", "", "broken").unwrap();
    let row = db
        .list_media_results("m", 50, None)
        .unwrap()
        .results
        .remove(0);
    assert_eq!(row.ui.unwrap().recipe_name, "My recipe");
    assert_eq!(row.status, "failed");
    assert_eq!(row.notes, "broken");
}

#[test]
fn ui_metadata_leaves_the_timing_profile_alone() {
    let directory = tempfile::tempdir().unwrap();
    let db = Database::open(&directory.path().join("queue.db")).unwrap();
    for media in ["a", "b"] {
        db.insert_media(media, &format!("/tmp/{media}.png"), media, "image")
            .unwrap();
        db.update_media_probe(
            &format!("/tmp/{media}.png"),
            "image",
            512,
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
    }
    let request = |media: &str| {
        format!(
            r#"{{"type":"job_request","data":{{"job_id":"{media}","image_path":"/tmp/{media}.png","output_path":"/out/{media}.png","model_path":"m.pth","device":"cpu","tile_size":256}}}}"#
        )
    };
    db.admit_jobs(|_| Ok(vec![job("a", "a", &request("a"), r#"{"quality":"best"}"#)]))
        .unwrap();
    db.admit_jobs(|_| {
        Ok(vec![job(
            "b",
            "b",
            &request("b"),
            r#"{"quality":"quick","recipe_name":"Mine"}"#,
        )])
    })
    .unwrap();
    let jobs = db.list_jobs().unwrap();
    assert!(!jobs[0].work_key.is_empty());
    assert_eq!(jobs[0].work_key, jobs[1].work_key);
    assert_eq!(jobs[0].work_units, jobs[1].work_units);
}

#[test]
fn trials_estimate_only_measured_matching_requests() {
    let directory = tempfile::tempdir().unwrap();
    let db = Database::open(&directory.path().join("queue.db")).unwrap();
    db.insert_media("m", "/tmp/a.png", "a.png", "image")
        .unwrap();
    db.update_media_probe(
        "/tmp/a.png",
        "image",
        512,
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
    let request = r#"{"type":"job_request","data":{"model_path":"model.pth","device":"cpu","tile_size":256}}"#;
    let media = db.get_media("m").unwrap().unwrap();
    assert!(db
        .estimate_request_seconds(request, &media)
        .unwrap()
        .is_none());
    db.insert_job("j", "m", request).unwrap();
    db.finish_job("j", "completed", "out.png", "").unwrap();
    db.record_job_duration("j", 12.0).unwrap();
    // One run may have loaded the model: no estimate from it alone.
    assert!(db
        .estimate_request_seconds(request, &media)
        .unwrap()
        .is_none());
    db.insert_job("k", "m", request).unwrap();
    db.finish_job("k", "completed", "out2.png", "").unwrap();
    db.record_job_duration("k", 4.0).unwrap();
    assert_eq!(
        db.estimate_request_seconds(request, &media).unwrap(),
        Some(4.0)
    );
    assert!(db
        .estimate_request_seconds(&request.replace("cpu", "mps"), &media)
        .unwrap()
        .is_none());
    // Several candidates at once answer as each would alone, in order, whatever their
    // profiles: measured, never measured, and a request with no work profile at all.
    let candidates = vec![
        request.to_string(),
        request.replace("cpu", "mps"),
        "{}".to_string(),
        request.to_string(),
    ];
    let each = db.estimate_each_seconds(&candidates, &media).unwrap();
    let alone: Vec<_> = candidates
        .iter()
        .map(|candidate| db.estimate_request_seconds(candidate, &media).unwrap())
        .collect();
    assert_eq!(each, alone);
    assert_eq!(each, vec![Some(4.0), None, None, Some(4.0)]);
    assert!(db.estimate_each_seconds(&[], &media).unwrap().is_empty());
}

#[test]
#[ignore = "manual timing benchmark; run with --ignored --nocapture"]
fn benchmark_trial_estimates() {
    let directory = tempfile::tempdir().unwrap();
    let db = Database::open(&directory.path().join("queue.db")).unwrap();
    db.insert_media("m", "/bench/a.png", "a.png", "image")
        .unwrap();
    db.update_media_probe(
        "/bench/a.png",
        "image",
        4032,
        3024,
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
    let request = r#"{"type":"job_request","data":{"model_path":"model.pth","device":"cpu","tile_size":256}}"#;
    let media = db.get_media("m").unwrap().unwrap();
    for i in 0..2000 {
        let id = format!("bench-{i}");
        db.insert_job(&id, "m", request).unwrap();
        db.finish_job(&id, "completed", "out.png", "").unwrap();
        db.record_job_duration(&id, (i % 50 + 1) as f64).unwrap();
    }
    let requests = [request; 12];
    let requests_owned: Vec<String> = requests.iter().map(|request| request.to_string()).collect();
    for _ in 0..9 {
        let started = std::time::Instant::now();
        let each: Vec<_> = requests
            .iter()
            .map(|request| db.estimate_request_seconds(request, &media).unwrap())
            .collect();
        let each_ms = started.elapsed().as_secs_f64() * 1000.0;
        let started = std::time::Instant::now();
        let once = db.estimate_each_seconds(&requests_owned, &media).unwrap();
        let once_ms = started.elapsed().as_secs_f64() * 1000.0;
        assert!(each.iter().all(Option::is_some));
        assert_eq!(each, once);
        println!("per_candidate_ms={each_ms:.3} read_once_ms={once_ms:.3}");
    }
}

#[test]
fn cancel_media_preserves_other_media_and_completed_outputs() {
    let directory = tempfile::tempdir().unwrap();
    let db = Database::open(&directory.path().join("queue.db")).unwrap();
    for media in ["m", "other"] {
        db.insert_media(media, &format!("/tmp/{media}.png"), media, "image")
            .unwrap();
    }
    for (id, media) in [
        ("done", "m"),
        ("active", "m"),
        ("pending", "m"),
        ("unrelated", "other"),
    ] {
        db.insert_job(id, media, "{}").unwrap();
    }
    db.finish_job("done", "completed", "/tmp/done.png", "")
        .unwrap();
    db.set_job_status("active", "running").unwrap();
    assert_eq!(
        db.cancel_jobs_for_media("m", &[]).unwrap().as_deref(),
        Some("active")
    );
    let jobs = db.list_jobs().unwrap();
    for (id, status) in [
        ("done", "completed"),
        ("active", "cancelling"),
        ("pending", "cancelled"),
        ("unrelated", "queued"),
    ] {
        assert_eq!(jobs.iter().find(|job| job.id == id).unwrap().status, status);
    }
    assert_eq!(db.next_queued_job().unwrap().unwrap().id, "unrelated");
    // A media without an active job has nothing to signal; asking twice
    // still names the job that is cancelling.
    assert_eq!(db.cancel_jobs_for_media("other", &[]).unwrap(), None);
    assert!(db.next_queued_job().unwrap().is_none());
    assert_eq!(
        db.cancel_jobs_for_media("m", &[]).unwrap().as_deref(),
        Some("active")
    );
}

#[test]
fn queued_multi_fix_snapshot_protects_each_stage_after_reopening() {
    let directory = tempfile::tempdir().unwrap();
    let path = directory.path().join("queue.db");
    let mut request = serde_json::json!({"data":{"stages":[
        {"model_path":"/models/blur"}, {"model_path":"/models/jpeg"}, {"model_path":"/models/noise"}, {"model_path":"/models/main"}, {"model_path":"/models/face"}
    ]}});
    {
        let db = Database::open(&path).unwrap();
        db.insert_media("m", "/tmp/a.png", "a.png", "image")
            .unwrap();
        db.insert_job("j", "m", &request.to_string()).unwrap();
    }
    request["data"]["stages"][0]["model_path"] = serde_json::json!("/models/changed");
    let db = Database::open(&path).unwrap();
    for model in ["blur", "jpeg", "noise", "main", "face"] {
        assert!(db
            .unfinished_job_needs_model(Path::new(&format!("/models/{model}")))
            .unwrap());
    }
    assert!(!db
        .unfinished_job_needs_model(Path::new("/models/changed"))
        .unwrap());
    assert_eq!(
        db.unfinished_requests().unwrap()[0]["data"]["stages"][0]["model_path"],
        "/models/blur"
    );
}

#[test]
fn the_queue_window_is_in_order_and_cancelling_spares_photos_that_never_started() {
    let directory = tempfile::tempdir().unwrap();
    let db = Database::open(&directory.path().join("queue.db")).unwrap();
    db.insert_media("m", "/tmp/a.png", "a.png", "image")
        .unwrap();
    for id in ["a", "b", "c", "d"] {
        db.insert_job(id, "m", "{}").unwrap();
    }
    db.set_job_status("a", "running").unwrap();
    let window: Vec<String> = db
        .queued_job_window(2)
        .unwrap()
        .into_iter()
        .map(|job| job.id)
        .collect();
    assert_eq!(window, ["b", "c"]);
    db.cancel_queued_jobs().unwrap();
    for id in ["a", "b"] {
        db.mark_cancelling(id).unwrap();
    }
    let status = |id: &str| {
        db.list_jobs()
            .unwrap()
            .into_iter()
            .find(|job| job.id == id)
            .unwrap()
            .status
    };
    assert_eq!(status("a"), "cancelling");
    assert_eq!(status("b"), "cancelled");
}

#[test]
fn unfinished_jobs_protect_all_model_paths() {
    let directory = tempfile::tempdir().unwrap();
    let db = Database::open(&directory.path().join("queue.db")).unwrap();
    db.insert_media("m", "/tmp/a.png", "a.png", "image")
        .unwrap();
    db.insert_job("j", "m", r#"{"data":{"model_path":"/models/main","face_model_path":"/models/face","stages":[{"model_path":"/models/stage"}]}}"#).unwrap();
    for path in ["/models/main", "/models/face", "/models/stage"] {
        assert!(
            db.unfinished_job_needs_model(Path::new(path)).unwrap(),
            "unfinished job must protect {path}"
        );
    }
    assert!(!db
        .unfinished_job_needs_model(Path::new("/models/other"))
        .unwrap());
    db.set_job_status("j", "completed").unwrap();
    assert!(!db
        .unfinished_job_needs_model(Path::new("/models/main"))
        .unwrap());
}

#[test]
fn hdr_migration_preserves_old_queue_and_retry_clears_failure() {
    let directory = tempfile::tempdir().unwrap();
    let path = directory.path().join("queue.sqlite3");
    let db = Database::open(&path).unwrap();
    db.insert_media("m1", "/tmp/portrait.mov", "portrait.mov", "video")
        .unwrap();
    db.insert_job("j1", "m1", r#"{"type":"video_job_request"}"#)
        .unwrap();
    // Recreate the pre-HDR schema with a real queued job and selected source.
    db.connection
        .execute("ALTER TABLE media DROP COLUMN hdr_format", [])
        .unwrap();
    db.connection
        .execute("ALTER TABLE media DROP COLUMN audio_warning", [])
        .unwrap();
    drop(db);
    let migrated = Database::open(&path).unwrap();
    assert_eq!(migrated.next_queued_job().unwrap().unwrap().id, "j1");
    let old = migrated.get_media("m1").unwrap().unwrap();
    assert!(old.selected);
    assert_eq!(old.hdr_format, "");
    migrated
        .fail_media_probe(&old.path, "Previous import failed")
        .unwrap();
    migrated.start_media_probe(&old.path).unwrap();
    let pending = migrated.get_media("m1").unwrap().unwrap();
    assert_eq!(pending.probe_status, "pending");
    assert!(pending.error.is_empty());
    migrated
        .update_media_probe(
            &old.path,
            "video",
            2160,
            3840,
            14047,
            59.94,
            234.33,
            "data:image/jpeg;base64,test",
            "HLG",
            "Standard audio will be kept.",
            false,
            "",
        )
        .unwrap();
    drop(migrated);
    let reopened = Database::open(&path).unwrap();
    let media = reopened.list_media().unwrap().remove(0);
    assert_eq!(media.hdr_format, "HLG");
    assert_eq!(media.audio_warning, "Standard audio will be kept.");
    assert!(!media.has_audio);
    assert_eq!(media.probe_status, "ready");
    assert_eq!((media.width, media.height), (2160, 3840));
    assert_eq!(
        reopened
            .get_media_by_path(&media.path)
            .unwrap()
            .unwrap()
            .hdr_format,
        "HLG"
    );
}

#[test]
fn queue_is_fifo_and_interrupted_jobs_are_recoverable() {
    let directory = tempfile::tempdir().unwrap();
    let db = Database::open(&directory.path().join("queue.sqlite3")).unwrap();
    db.insert_media("m1", "/tmp/a.png", "a.png", "image")
        .unwrap();
    db.insert_media("m2", "/tmp/b.png", "b.png", "image")
        .unwrap();
    db.insert_job("j1", "m1", r#"{"type":"job_request"}"#)
        .unwrap();
    db.insert_job("j2", "m2", r#"{"type":"job_request"}"#)
        .unwrap();
    assert_eq!(db.next_queued_job().unwrap().unwrap().id, "j1");
    db.set_job_status("j1", "running").unwrap();
    assert_eq!(db.next_queued_job().unwrap().unwrap().id, "j2");
    drop(db);

    let reopened = Database::open(&directory.path().join("queue.sqlite3")).unwrap();
    let jobs = reopened.list_jobs().unwrap();
    assert_eq!(
        jobs.iter().find(|job| job.id == "j1").unwrap().status,
        "interrupted"
    );
    assert_eq!(reopened.next_queued_job().unwrap().unwrap().id, "j2");
}

#[test]
fn queue_timings_migrate_and_large_batches_keep_all_pending_and_owned_results() {
    let directory = tempfile::tempdir().unwrap();
    let path = directory.path().join("queue.sqlite3");
    let db = Database::open(&path).unwrap();
    db.insert_media("old", "/tmp/old.png", "old.png", "image")
        .unwrap();
    db.insert_media("batch", "/tmp/batch.png", "batch.png", "image")
        .unwrap();
    db.insert_job("finished", "old", r#"{"type":"job_request","data":{}}"#)
        .unwrap();
    db.finish_job("finished", "completed", "/tmp/result.png", "")
        .unwrap();
    db.durable(|| {
        let tx = db.connection.unchecked_transaction()?;
        for index in 0..250 {
            db.insert_job(
                &format!("pending-{index}"),
                "batch",
                r#"{"type":"job_request","data":{}}"#,
            )?;
        }
        tx.commit()?;
        Ok(())
    })
    .unwrap();
    db.connection
        .execute("ALTER TABLE jobs DROP COLUMN elapsed_seconds", [])
        .unwrap();
    drop(db);
    let db = Database::open(&path).unwrap();
    let jobs = db.list_jobs().unwrap();
    assert_eq!(
        jobs.iter().filter(|job| job.status == "queued").count(),
        250
    );
    assert!(jobs
        .iter()
        .any(|job| job.id == "finished" && job.output_path == "/tmp/result.png"));
    assert!(db.is_completed_output("/tmp/result.png").unwrap());
    assert!(!db.is_completed_output("/tmp/batch.png").unwrap());
    assert!(!db.is_completed_output("").unwrap());
    assert_eq!(db.next_queued_job().unwrap().unwrap().id, "pending-0");
    db.record_job_duration("finished", 24.5).unwrap();
    db.record_job_duration("finished", f64::NAN).unwrap();
    db.record_job_duration("pending-0", 3.0).unwrap();
    drop(db);
    let jobs = Database::open(&path).unwrap().list_jobs().unwrap();
    assert_eq!(
        jobs.iter()
            .find(|job| job.id == "finished")
            .unwrap()
            .elapsed_seconds,
        24.5
    );
    assert_eq!(
        jobs.iter()
            .find(|job| job.id == "pending-0")
            .unwrap()
            .elapsed_seconds,
        0.0
    );
}

#[test]
fn queued_jobs_carry_the_typical_speed_of_their_comparable_runs() {
    let directory = tempfile::tempdir().unwrap();
    let db = Database::open(&directory.path().join("queue.db")).unwrap();
    db.insert_media("m", "/tmp/a.png", "a.png", "image")
        .unwrap();
    db.update_media_probe(
        "/tmp/a.png",
        "image",
        512,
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
    let request = r#"{"type":"job_request","data":{"model_path":"model.pth","device":"cpu","tile_size":256}}"#;
    // The first run loaded the model (340 s for 4 tiles), the others are warm.
    for (id, seconds) in [("first", 340.0), ("second", 4.0), ("third", 4.4)] {
        db.insert_job(id, "m", request).unwrap();
        db.finish_job(id, "completed", &format!("{id}.png"), "")
            .unwrap();
        db.record_job_duration(id, seconds).unwrap();
    }
    db.insert_job("next", "m", request).unwrap();
    let jobs = db.list_jobs().unwrap();
    let next = jobs.iter().find(|job| job.id == "next").unwrap();
    assert!((next.seconds_per_unit - 1.0).abs() < 0.11);
    let other = request.replace("cpu", "mps");
    db.insert_job("other", "m", &other).unwrap();
    let jobs = db.list_jobs().unwrap();
    assert_eq!(
        jobs.iter()
            .find(|job| job.id == "other")
            .unwrap()
            .seconds_per_unit,
        0.0
    );
}

#[test]
fn only_the_scratch_folders_recorded_for_unfinished_jobs_come_back_after_a_stop() {
    let directory = tempfile::tempdir().unwrap();
    let path = directory.path().join("queue.db");
    let request = |name: &str| {
        format!(r#"{{"type":"job_request","data":{{"output_path":"/out/{name}.png"}}}}"#)
    };
    {
        let db = Database::open(&path).unwrap();
        db.insert_media("m", "/tmp/m.png", "m", "image").unwrap();
        for id in ["running", "unrecorded", "done", "waiting"] {
            db.insert_job(id, "m", &request(id)).unwrap();
        }
        db.set_job_status("running", "running").unwrap();
        db.set_job_status("unrecorded", "running").unwrap();
        db.record_scratch("running", Path::new("/out/.localsr-job-1"))
            .unwrap();
        db.record_scratch("done", Path::new("/out/.localsr-job-2"))
            .unwrap();
        db.record_scratch("waiting", Path::new("/out/.localsr-job-3"))
            .unwrap();
        db.finish_job("done", "completed", "/out/done.png", "")
            .unwrap();
        // The host stops here.
    }
    let mut db = Database::open(&path).unwrap();
    let mut found: Vec<(String, String, String)> = db
        .take_interrupted_scratch()
        .into_iter()
        .map(|record| {
            (
                record.id,
                record.output.to_string_lossy().into_owned(),
                record.scratch.to_string_lossy().into_owned(),
            )
        })
        .collect();
    found.sort();
    assert_eq!(
        found,
        [
            (
                "running".into(),
                "/out/running.png".into(),
                "/out/.localsr-job-1".into()
            ),
            (
                "waiting".into(),
                "/out/waiting.png".into(),
                "/out/.localsr-job-3".into()
            ),
        ]
    );
    assert!(db.take_interrupted_scratch().is_empty());
    db.forget_scratch("running").unwrap();
    drop(db);
    let mut db = Database::open(&path).unwrap();
    let ids: Vec<String> = db
        .take_interrupted_scratch()
        .into_iter()
        .map(|record| record.id)
        .collect();
    assert_eq!(ids, ["waiting"]);
}

fn queue_of_four(db: &Database) {
    for n in 1..=4 {
        db.insert_media(&format!("m{n}"), &format!("/tmp/m{n}.png"), "m", "image")
            .unwrap();
    }
    db.insert_job("j1", "m1", "{}").unwrap();
    db.finish_job("j1", "completed", "/out/1.png", "").unwrap();
    db.insert_job("j2", "m2", "{}").unwrap();
    db.set_job_status("j2", "running").unwrap();
    db.insert_job("j3", "m3", "{}").unwrap();
}

#[test]
fn a_waiting_picture_stays_until_its_job_is_taken_out_of_the_queue() {
    let directory = tempfile::tempdir().unwrap();
    let db = Database::open(&directory.path().join("queue.db")).unwrap();
    queue_of_four(&db);
    db.insert_job("j4", "m4", "{}").unwrap();
    assert!(db.remove_media_guarded("m3", &[]).is_err());
    assert_eq!(db.next_queued_job().unwrap().unwrap().id, "j3");
    assert!(db.remove_waiting_job("j3").unwrap());
    assert!(db.get_media("m3").unwrap().is_some());
    assert_eq!(db.next_queued_job().unwrap().unwrap().id, "j4");
    assert!(!db.list_jobs().unwrap().iter().any(|job| job.id == "j3"));
}

#[test]
fn removing_a_finished_picture_keeps_the_run_going() {
    let directory = tempfile::tempdir().unwrap();
    let db = Database::open(&directory.path().join("queue.db")).unwrap();
    queue_of_four(&db);
    db.remove_media_guarded("m1", &[]).unwrap();
    let jobs = db.list_jobs().unwrap();
    assert!(jobs
        .iter()
        .any(|job| job.id == "j2" && job.status == "running"));
    assert!(jobs
        .iter()
        .any(|job| job.id == "j3" && job.status == "queued"));
    assert!(db.has_inflight_jobs().unwrap());
}

#[test]
fn removing_a_running_picture_is_refused_with_the_sentence() {
    let directory = tempfile::tempdir().unwrap();
    let db = Database::open(&directory.path().join("queue.db")).unwrap();
    queue_of_four(&db);
    let error = db.remove_media_guarded("m2", &[]).unwrap_err();
    assert_eq!(
        error.to_string(),
        "Cannot remove while it is running. Cancel the run instead."
    );
    assert!(db.get_media("m2").unwrap().is_some());
}

#[test]
fn a_queued_photo_the_engine_already_holds_is_not_removed() {
    let directory = tempfile::tempdir().unwrap();
    let db = Database::open(&directory.path().join("queue.db")).unwrap();
    queue_of_four(&db);
    assert!(db
        .remove_media_guarded("m3", &["j2".to_string(), "j3".to_string()])
        .is_err());
    assert!(db.get_media("m3").unwrap().is_some());
}

#[test]
fn removal_never_leaves_a_job_for_a_missing_picture_and_selects_the_running_one() {
    let directory = tempfile::tempdir().unwrap();
    let db = Database::open(&directory.path().join("queue.db")).unwrap();
    queue_of_four(&db);
    db.select_media("m3").unwrap();
    assert!(db.remove_waiting_job("j3").unwrap());
    db.remove_media_guarded("m3", &[]).unwrap();
    let orphans: i64 = db
        .connection
        .query_row(
            "SELECT COUNT(*) FROM jobs WHERE media_id NOT IN (SELECT id FROM media)",
            [],
            |row| row.get(0),
        )
        .unwrap();
    assert_eq!(orphans, 0);
    let selected: Vec<String> = db
        .list_media()
        .unwrap()
        .into_iter()
        .filter(|media| media.selected)
        .map(|media| media.id)
        .collect();
    assert_eq!(selected, ["m2"]);
}

#[test]
fn removing_selected_media_prefers_same_kind_neighbor_then_falls_back_to_remaining_item() {
    let directory = tempfile::tempdir().unwrap();
    let db = Database::open(&directory.path().join("queue.db")).unwrap();
    db.insert_media("photo", "/tmp/DSCF4325.jpg", "DSCF4325.jpg", "image")
        .unwrap();
    db.insert_media("clip1", "/tmp/clip1.mov", "clip1.mov", "video")
        .unwrap();
    db.insert_media("clip2", "/tmp/clip2.mov", "clip2.mov", "video")
        .unwrap();
    db.select_media("clip1").unwrap();

    db.remove_media_guarded("clip1", &[]).unwrap();
    let selected: Vec<String> = db
        .list_media()
        .unwrap()
        .into_iter()
        .filter(|media| media.selected)
        .map(|media| media.id)
        .collect();
    assert_eq!(selected, ["clip2"]);

    db.remove_media_guarded("clip2", &[]).unwrap();
    let selected_after_last_video: Vec<String> = db
        .list_media()
        .unwrap()
        .into_iter()
        .filter(|media| media.selected)
        .map(|media| media.id)
        .collect();
    assert_eq!(selected_after_last_video, ["photo"]);
}

#[test]
fn a_finished_edit_is_listed_with_the_results_of_its_image() {
    let directory = tempfile::tempdir().unwrap();
    let db = Database::open(&directory.path().join("queue.db")).unwrap();
    db.insert_media("m", "/tmp/m.png", "m", "image").unwrap();
    let output = directory.path().join("m_localsr_edit_1234abcd.png");
    std::fs::write(&output, "pixels").unwrap();
    let request = serde_json::json!({"type": "edit_job_request", "data": {
        "job_id": "edit", "image_path": "/tmp/m.png", "output_path": output,
        "model_id": "flux2_klein_4b", "prompt": "make it dusk", "max_dimension": 512}});
    db.insert_job("edit", "m", &request.to_string()).unwrap();
    db.finish_job("edit", "completed", output.to_str().unwrap(), "")
        .unwrap();
    db.record_job_duration("edit", 48.0).unwrap();
    let groups = db.list_all_media_results().unwrap();
    let group = groups.iter().find(|g| g.media_id == "m").unwrap();
    assert_eq!(group.results.len(), 1);
    assert_eq!(group.results[0].kind, "edit");
    assert_eq!(group.results[0].prompt, "make it dusk");
    assert_eq!(group.results[0].max_dimension, 512);
    assert_eq!(group.results[0].elapsed_seconds, 48.0);
    assert_eq!(group.completed_count, 1);
    assert_eq!(group.available_count, 1);
}

#[test]
fn clearing_the_results_hides_them_for_good_and_keeps_files_and_speed_history() {
    let directory = tempfile::tempdir().unwrap();
    let path = directory.path().join("queue.db");
    let output = directory.path().join("kept.png");
    std::fs::write(&output, "pixels").unwrap();
    {
        let db = Database::open(&path).unwrap();
        db.insert_media("m", "/tmp/m.png", "m", "image").unwrap();
        db.insert_job("done", "m", r#"{"type":"job_request"}"#)
            .unwrap();
        db.finish_job("done", "completed", output.to_str().unwrap(), "")
            .unwrap();
        db.record_job_duration("done", 12.0).unwrap();
        db.hide_all_results(&[]).unwrap();
        let group = &db.list_all_media_results().unwrap()[0];
        assert!(group.results.is_empty() && group.default_result_id.is_none());
        let page = db.list_media_results("m", 50, None).unwrap();
        assert!(page.results.is_empty());
        assert_eq!((page.completed_count, page.total_count), (0, 0));
        assert!(db.media_result_output("m", "done").is_err());
        // The speed history reads the same job and is untouched.
        let jobs = db.list_jobs().unwrap();
        assert_eq!(jobs.len(), 1);
        assert_eq!(jobs[0].elapsed_seconds, 12.0);
    }
    assert!(output.is_file());
    // Still hidden after the list is read again from the file.
    let db = Database::open(&path).unwrap();
    assert!(db.list_all_media_results().unwrap()[0].results.is_empty());
    // A later result shows up as usual.
    db.insert_job("next", "m", "{}").unwrap();
    db.finish_job("next", "completed", output.to_str().unwrap(), "")
        .unwrap();
    assert_eq!(db.list_all_media_results().unwrap()[0].results.len(), 1);
}

#[test]
fn clearing_results_keeps_queued_jobs_visible_when_they_finish() {
    let directory = tempfile::tempdir().unwrap();
    let db = Database::open(&directory.path().join("queue.db")).unwrap();
    db.insert_media("m", "/tmp/m.png", "m", "image").unwrap();
    db.insert_job("queued", "m", "{}").unwrap();
    db.hide_all_results(&[]).unwrap();
    let hidden: i64 = db
        .connection
        .query_row("SELECT hidden FROM jobs WHERE id='queued'", [], |row| {
            row.get(0)
        })
        .unwrap();
    assert_eq!(hidden, 0);
    db.finish_job("queued", "completed", "/out/result.png", "")
        .unwrap();
    assert_eq!(db.list_all_media_results().unwrap()[0].results.len(), 1);
}

#[test]
fn results_are_not_cleared_while_a_picture_is_being_worked_on() {
    let directory = tempfile::tempdir().unwrap();
    let db = Database::open(&directory.path().join("queue.db")).unwrap();
    db.insert_media("m", "/tmp/m.png", "m", "image").unwrap();
    db.insert_job("old", "m", "{}").unwrap();
    db.finish_job("old", "completed", "/x.png", "").unwrap();
    db.insert_job("now", "m", "{}").unwrap();
    db.set_job_status("now", "running").unwrap();
    let error = db.hide_all_results(&[]).unwrap_err().to_string();
    assert!(
        error.contains("Cannot remove while it is running"),
        "{error}"
    );
    assert_eq!(db.list_all_media_results().unwrap()[0].results.len(), 1);
    // A photo the engine still holds counts, whatever its row says.
    db.finish_job("now", "completed", "/y.png", "").unwrap();
    assert!(db.hide_all_results(&["now".to_owned()]).is_err());
    db.hide_all_results(&[]).unwrap();
}

#[test]
fn finished_video_is_in_bulk_history() {
    let directory = tempfile::tempdir().unwrap();
    let directory_root = std::fs::canonicalize(directory.path()).unwrap();
    let db = Database::open(&directory_root.as_path().join("queue.db")).unwrap();
    db.insert_media("v", "/tmp/v.mp4", "v", "video").unwrap();
    let output = directory_root.as_path().join("out.mp4");
    std::fs::write(&output, "video").unwrap();
    db.insert_job("j", "v", r#"{"type":"video_job_request"}"#)
        .unwrap();
    db.finish_job("j", "completed", output.to_str().unwrap(), "")
        .unwrap();
    let groups = db.list_all_media_results().unwrap();
    assert_eq!(groups[0].media_id, "v");
    assert_eq!(groups[0].results[0].job_id, "j");
    assert_eq!(groups[0].results[0].size_bytes, 5);
    assert_eq!(groups[0].available_count, 1);
    assert_eq!(
        db.media_result_output("v", "j").unwrap(),
        output.to_str().unwrap()
    );
    assert!(db.media_result_output("other", "j").is_err());
    db.remove_media_guarded("v", &[]).unwrap();
    assert!(db.list_all_media_results().unwrap().is_empty());
    assert!(db.media_result_output("v", "j").is_err());
    assert!(output.is_file());
}

#[test]
fn video_history_reads_source_timing_for_both_result_queries() {
    let directory = tempfile::tempdir().unwrap();
    let db = Database::open(&directory.path().join("queue.db")).unwrap();
    db.insert_media("v", "/tmp/v.mp4", "v", "video").unwrap();
    db.connection
        .execute(
            "UPDATE media SET fps=15, duration_seconds=16.4 WHERE id='v'",
            [],
        )
        .unwrap();
    for (id, request) in [
        (
            "interpolated",
            r#"{"type":"video_job_request","data":{"interpolation":"fps60"}}"#,
        ),
        ("plain", r#"{"type":"video_job_request","data":{}}"#),
    ] {
        db.insert_job(id, "v", request).unwrap();
        db.finish_job(id, "completed", "/tmp/out.mp4", "").unwrap();
    }
    for history in [
        db.list_media_results("v", 50, None).unwrap(),
        db.list_all_media_results().unwrap().remove(0),
    ] {
        for result in history.results {
            assert_eq!(result.output_duration_seconds, 16.4);
            assert_eq!(
                result.output_fps,
                if result.job_id == "interpolated" {
                    60.0
                } else {
                    15.0
                }
            );
        }
    }
}

#[test]
fn old_0_6_1_requests_recover_after_crash_and_deserialize_into_typed_requests() {
    let directory = tempfile::tempdir().unwrap();
    let db_path = directory.path().join("queue.db");
    let scratch = directory.path().join(".localsr-job-061");
    std::fs::create_dir_all(&scratch).unwrap();

    let running_061 = r#"{"type":"job_request","data":{"job_id":"061-running","image_path":"/in/a.png","model_path":"/models/span.pth","output_path":"/out/a_upscaled_4x.png","scratch_directory":"/work/061","output_format":"png","device":"mps","tile_size":256,"halo":32,"precision":"fp32","jpeg_quality":98,"preserve_metadata":true,"safe_memory":false,"neural_engine":true,"preview_enabled":true,"preview_max_fps":2.0,"preview_max_dimension":320,"output_scale":4,"face_model_path":null,"face_fidelity":0.7,"stages":[{"kind":"upscale","role":"primary","fix":null,"model_id":"span_photo_x4","model_path":"/models/span.pth"}],"allow_unverified_checkpoint":false,"approved_checkpoint_sha256":null}}"#;
    let queued_061 = r#"{"type":"video_job_request","data":{"job_id":"061-queued","video_path":"/in/clip.mp4","hdr_mode":"tone_map","model_path":"/models/span.pth","output_video_path":"/out/clip_video_4x.mp4","container":"mp4","video_codec":"av1","external_ffmpeg":"","crf":18,"fps":null,"device":"cpu","tile_size":256,"halo":32,"precision":"fp32","safe_memory":false,"neural_engine":true,"keyframe_interval":null,"start_frame":null,"end_frame":null,"face_model_path":null,"face_fidelity":0.7,"deflicker":false,"deflicker_window":3,"model_kind":"spandrel_image","bundle_dir":null,"temporal_window":0,"temporal_overlap":0,"target_resolution":0,"output_scale":4,"stages":[{"kind":"upscale","role":"primary","fix":null,"model_id":"span_photo_x4","model_path":"/models/span.pth"}],"allow_unverified_checkpoint":false,"approved_checkpoint_sha256":null,"preview_enabled":true,"preview_max_fps":2.0,"preview_max_dimension":320,"interpolation":"off","interpolation_order":"after_upscale","interpolation_model_id":null,"interpolation_bundle_dir":null,"audio_denoise":false,"audio_denoise_model_id":null,"audio_denoise_bundle_dir":null,"run_alone":true}}"#;

    {
        let db = Database::open(&db_path).unwrap();
        db.insert_media("m1", "/in/a.png", "a.png", "image")
            .unwrap();
        db.insert_media("m2", "/in/clip.mp4", "clip.mp4", "video")
            .unwrap();
        db.insert_job("061-running", "m1", running_061).unwrap();
        db.set_job_status("061-running", "running").unwrap();
        db.record_scratch("061-running", &scratch).unwrap();
        db.insert_job("061-queued", "m2", queued_061).unwrap();
    }

    // Reopening the database recovers stale scratch and preserves queued 0.6.1 requests.
    let mut reopened = Database::open(&db_path).unwrap();
    let stale = reopened.take_interrupted_scratch();
    assert_eq!(stale.len(), 1);
    assert_eq!(stale[0].id, "061-running");
    assert_eq!(
        stale[0].output,
        std::path::Path::new("/out/a_upscaled_4x.png")
    );
    assert_eq!(stale[0].scratch, scratch);

    let unfinished = reopened.unfinished_requests().unwrap();
    assert_eq!(unfinished.len(), 1);
    let queued = reopened.next_queued_job().unwrap().unwrap();
    assert_eq!(queued.id, "061-queued");
    assert_eq!(
        reopened.unfinished_output_paths().unwrap(),
        [std::path::PathBuf::from("/out/clip_video_4x.mp4")]
    );
    assert!(reopened
        .unfinished_job_needs_model(std::path::Path::new("/models/span.pth"))
        .unwrap());

    let parsed_running: crate::protocol::WorkerJobRequest =
        serde_json::from_str(running_061).unwrap();
    let parsed_queued: crate::protocol::WorkerJobRequest =
        serde_json::from_str(&queued.request_json).unwrap();
    assert!(matches!(
        parsed_running,
        crate::protocol::WorkerJobRequest::Job(_)
    ));
    assert!(matches!(
        parsed_queued,
        crate::protocol::WorkerJobRequest::Video(_)
    ));
}

#[test]
fn media_keep_the_field_order_and_old_databases_gain_the_column() {
    let directory = tempfile::tempdir().unwrap();
    let path = directory.path().join("queue.db");
    let db = Database::open(&path).unwrap();
    db.insert_media("m1", "/tmp/clip.avi", "clip.avi", "video")
        .unwrap();
    db.update_media_probe(
        "/tmp/clip.avi",
        "video",
        720,
        576,
        100,
        25.0,
        4.0,
        "",
        "",
        "",
        true,
        "bff",
    )
    .unwrap();
    assert_eq!(db.get_media("m1").unwrap().unwrap().field_order, "bff");
    db.connection
        .execute("ALTER TABLE media DROP COLUMN field_order", [])
        .unwrap();
    drop(db);
    let reopened = Database::open(&path).unwrap();
    assert_eq!(reopened.get_media("m1").unwrap().unwrap().field_order, "");
}

#[test]
fn paint_is_kept_per_photo_and_step_in_one_table() {
    let directory = tempfile::tempdir().unwrap();
    let db = Database::open(&directory.path().join("queue.db")).unwrap();
    db.insert_media("m1", "/tmp/a.png", "a.png", "image")
        .unwrap();
    assert_eq!(
        db.step_strokes("m1", "repair").unwrap().as_deref(),
        Some("")
    );
    assert_eq!(db.step_strokes("missing", "repair").unwrap(), None);
    assert_eq!(
        db.set_step_strokes("m1", "repair", "[]", 2).unwrap(),
        Some(1)
    );
    assert_eq!(
        db.set_step_strokes("m1", "repair", "[]", 3).unwrap(),
        Some(2)
    );
    assert_eq!(
        db.set_step_strokes("missing", "repair", "[]", 1).unwrap(),
        None
    );
    // Remove objects, and the area of any other step, keep their own paint beside it.
    assert_eq!(
        db.set_step_strokes("m1", "remove", "[]", 5).unwrap(),
        Some(1)
    );
    assert_eq!(
        db.set_step_strokes("m1", "noise", "[1]", 4).unwrap(),
        Some(1)
    );
    assert_eq!(
        db.set_step_strokes("m1", "noise", "[2]", 6).unwrap(),
        Some(2)
    );
    let media = db.get_media("m1").unwrap().unwrap();
    assert_eq!((media.repair_marks, media.repair_rev), (3, 2));
    assert_eq!((media.remove_marks, media.remove_rev), (5, 1));
    assert_eq!(media.step_areas, [("noise".to_owned(), 6)].into());
    assert_eq!(
        db.step_paint("m1", "noise").unwrap(),
        Some(StepPaint {
            strokes: "[2]".into(),
            marks: 6,
            rev: 2
        })
    );
    assert_eq!(
        db.step_paint("m1", "blur").unwrap(),
        Some(StepPaint::default())
    );
    // Finding marks changes the paint's revision and nothing else of it.
    assert_eq!(db.set_found_marks("m1", 7).unwrap(), Some(3));
    let media = db.get_media("m1").unwrap().unwrap();
    assert_eq!((media.repair_found, media.repair_rev), (7, 3));
    assert_eq!(media.repair_marks, 3 + 7);
    assert_eq!(db.step_strokes("m1", "repair").unwrap().unwrap(), "[]");
    // A photo that never had paint gets its first revision from a search.
    db.insert_media("m2", "/tmp/b.png", "b.png", "image")
        .unwrap();
    assert_eq!(db.set_found_marks("m2", 2).unwrap(), Some(1));
    assert_eq!(db.set_found_marks("missing", 2).unwrap(), None);
    // Removing a photo takes its paint with it.
    db.connection
        .execute("DELETE FROM media WHERE id='m1'", [])
        .unwrap();
    let left: i64 = db
        .connection
        .query_row(
            "SELECT COUNT(*) FROM step_paint WHERE media_id='m1'",
            [],
            |row| row.get(0),
        )
        .unwrap();
    assert_eq!(left, 0);
}

/// The queue file as the build before `step_paint` wrote it: three paint columns on the media
/// table for each of Dust & scratches and Remove objects.
fn queue_with_paint_columns(path: &Path) {
    let old = rusqlite::Connection::open(path).unwrap();
    old.execute_batch(
        "
        CREATE TABLE media (
            id TEXT PRIMARY KEY,
            path TEXT NOT NULL UNIQUE,
            name TEXT NOT NULL,
            kind TEXT NOT NULL,
            width INTEGER NOT NULL DEFAULT 0,
            height INTEGER NOT NULL DEFAULT 0,
            frame_count INTEGER NOT NULL DEFAULT 0,
            fps REAL NOT NULL DEFAULT 0,
            duration_seconds REAL NOT NULL DEFAULT 0,
            preview_data_url TEXT NOT NULL DEFAULT '',
            probe_status TEXT NOT NULL DEFAULT 'pending',
            error TEXT NOT NULL DEFAULT '',
            selected INTEGER NOT NULL DEFAULT 0,
            created_at INTEGER NOT NULL,
            hdr_format TEXT NOT NULL DEFAULT '',
            audio_warning TEXT NOT NULL DEFAULT '',
            field_order TEXT NOT NULL DEFAULT '',
            repair_strokes TEXT NOT NULL DEFAULT '',
            repair_marks INTEGER NOT NULL DEFAULT 0,
            repair_rev INTEGER NOT NULL DEFAULT 0,
            remove_strokes TEXT NOT NULL DEFAULT '',
            remove_marks INTEGER NOT NULL DEFAULT 0,
            remove_rev INTEGER NOT NULL DEFAULT 0,
            image_sequence INTEGER NOT NULL DEFAULT 0,
            sequence_fps REAL,
            repair_found INTEGER NOT NULL DEFAULT 0,
            has_audio INTEGER NOT NULL DEFAULT 1
        );
        CREATE TABLE jobs (
            id TEXT PRIMARY KEY,
            media_id TEXT NOT NULL REFERENCES media(id) ON DELETE CASCADE,
            status TEXT NOT NULL,
            request_json TEXT NOT NULL,
            progress REAL NOT NULL DEFAULT 0,
            output_path TEXT NOT NULL DEFAULT '',
            error TEXT NOT NULL DEFAULT '',
            created_at INTEGER NOT NULL,
            updated_at INTEGER NOT NULL
        );
        CREATE TABLE patch_timings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            model_id TEXT NOT NULL,
            device TEXT NOT NULL,
            elapsed_seconds REAL NOT NULL
        );
        INSERT INTO media (id, path, name, kind, created_at, repair_strokes, repair_marks, repair_rev,
                           remove_strokes, remove_marks, remove_rev, repair_found)
            VALUES ('both', '/p/both.png', 'both.png', 'image', 1,
                    '[{\"mode\":\"paint\",\"size\":9.0,\"points\":[1.0,2.0]}]', 3, 4,
                    '[{\"mode\":\"erase\",\"size\":5.0,\"points\":[3.0,4.0]}]', 2, 6, 11);
        INSERT INTO media (id, path, name, kind, created_at, repair_rev, repair_found)
            VALUES ('found', '/p/found.png', 'found.png', 'image', 2, 5, 8);
        INSERT INTO media (id, path, name, kind, created_at, remove_strokes, remove_marks, remove_rev)
            VALUES ('removed', '/p/removed.png', 'removed.png', 'image', 3, '[]', 0, 1);
        INSERT INTO media (id, path, name, kind, created_at)
            VALUES ('plain', '/p/plain.png', 'plain.png', 'image', 4);
        ",
    )
    .unwrap();
}

#[test]
fn a_queue_with_the_old_paint_columns_has_its_paint_copied_losslessly() {
    let directory = tempfile::tempdir().unwrap();
    let path = directory.path().join("queue.db");
    queue_with_paint_columns(&path);
    let db = Database::open(&path).unwrap();
    let both = db.get_media("both").unwrap().unwrap();
    // The counts and revisions are as they were (the revision names the mask file).
    assert_eq!((both.repair_marks, both.repair_rev), (3 + 11, 4));
    assert_eq!(both.repair_found, 11);
    assert_eq!((both.remove_marks, both.remove_rev), (2, 6));
    assert!(both.step_areas.is_empty());
    assert_eq!(
        db.step_strokes("both", "repair").unwrap().as_deref(),
        Some("[{\"mode\":\"paint\",\"size\":9.0,\"points\":[1.0,2.0]}]")
    );
    assert_eq!(
        db.step_strokes("both", "remove").unwrap().as_deref(),
        Some("[{\"mode\":\"erase\",\"size\":5.0,\"points\":[3.0,4.0]}]")
    );
    // A photo with only a search's revision keeps it; one with only a cleared Remove paint too.
    let found = db.get_media("found").unwrap().unwrap();
    assert_eq!((found.repair_marks, found.repair_rev), (8, 5));
    assert_eq!(
        db.step_strokes("found", "repair").unwrap().as_deref(),
        Some("")
    );
    let removed = db.get_media("removed").unwrap().unwrap();
    assert_eq!((removed.remove_marks, removed.remove_rev), (0, 1));
    assert_eq!(
        db.step_strokes("removed", "remove").unwrap().as_deref(),
        Some("[]")
    );
    // A photo without paint gets no row.
    let rows: i64 = db
        .connection
        .query_row(
            "SELECT COUNT(*) FROM step_paint WHERE media_id='plain'",
            [],
            |row| row.get(0),
        )
        .unwrap();
    assert_eq!(rows, 0);
    // The old columns stay (a build that still reads them keeps working), and the new paint
    // continues the old revisions.
    for column in [
        "repair_strokes",
        "repair_marks",
        "repair_rev",
        "remove_strokes",
        "remove_marks",
        "remove_rev",
    ] {
        assert!(
            has_column(&db.connection, "media", column).unwrap(),
            "{column} was dropped"
        );
    }
    assert_eq!(
        db.set_step_strokes("both", "repair", "[]", 1).unwrap(),
        Some(5)
    );
    assert_eq!(
        db.set_step_strokes("plain", "noise", "[]", 1).unwrap(),
        Some(1)
    );
    drop(db);
    // Opening it again changes nothing.
    let again = Database::open(&path).unwrap();
    let both = again.get_media("both").unwrap().unwrap();
    assert_eq!((both.repair_marks, both.repair_rev), (1 + 11, 5));
    assert_eq!((both.remove_marks, both.remove_rev), (2, 6));
}

#[test]
fn the_copy_never_overwrites_paint_nor_carries_an_older_builds_edits_back() {
    let directory = tempfile::tempdir().unwrap();
    let path = directory.path().join("queue.db");
    queue_with_paint_columns(&path);
    drop(Database::open(&path).unwrap());
    // An older build paints on after the copy, in the old columns; a photo it has painted that
    // the copy did not know gets its paint copied on the next start, one that has a row keeps it.
    let old = rusqlite::Connection::open(&path).unwrap();
    old.execute_batch(
        "UPDATE media SET repair_strokes='[1]', repair_marks=9, repair_rev=40 WHERE id='both';
         UPDATE media SET remove_strokes='[2]', remove_marks=3, remove_rev=2 WHERE id='plain';",
    )
    .unwrap();
    drop(old);
    let db = Database::open(&path).unwrap();
    let both = db.get_media("both").unwrap().unwrap();
    assert_eq!((both.repair_marks, both.repair_rev), (3 + 11, 4));
    let plain = db.get_media("plain").unwrap().unwrap();
    assert_eq!((plain.remove_marks, plain.remove_rev), (3, 2));
    // New paint made here is not replaced by the old columns on later starts.
    db.set_step_strokes("both", "repair", "[7]", 6).unwrap();
    drop(db);
    let db = Database::open(&path).unwrap();
    let both = db.get_media("both").unwrap().unwrap();
    assert_eq!((both.repair_marks, both.repair_rev), (6 + 11, 5));
    assert_eq!(
        db.step_strokes("both", "repair").unwrap().as_deref(),
        Some("[7]")
    );
}

#[test]
fn null_in_an_old_paint_column_does_not_stop_the_copy() {
    let directory = tempfile::tempdir().unwrap();
    let path = directory.path().join("queue.db");
    let old = rusqlite::Connection::open(&path).unwrap();
    old.execute_batch(
        "CREATE TABLE media (id TEXT PRIMARY KEY, path TEXT NOT NULL UNIQUE, name TEXT NOT NULL,
            kind TEXT NOT NULL, created_at INTEGER NOT NULL,
            repair_strokes TEXT, repair_marks INTEGER, repair_rev INTEGER);
         INSERT INTO media VALUES ('n', '/p/n.png', 'n.png', 'image', 1, NULL, NULL, 3);
         INSERT INTO media VALUES ('m', '/p/m.png', 'm.png', 'image', 2, '[]', 1, 2);",
    )
    .unwrap();
    drop(old);
    let db = Database::open(&path).unwrap();
    let n = db.step_paint("n", "repair").unwrap().unwrap();
    assert_eq!((n.marks, n.rev, n.strokes.as_str()), (0, 3, ""));
    let m = db.step_paint("m", "repair").unwrap().unwrap();
    assert_eq!((m.marks, m.rev, m.strokes.as_str()), (1, 2, "[]"));
}

#[test]
fn a_failing_copy_never_moves_the_queue_aside() {
    let directory = tempfile::tempdir().unwrap();
    let path = directory.path().join("queue.db");
    queue_with_paint_columns(&path);
    // A trigger that fails with the generic SQLite error (code 1) when the copy inserts.
    let old = rusqlite::Connection::open(&path).unwrap();
    old.execute_batch(
        "CREATE TABLE step_paint (
            media_id TEXT NOT NULL REFERENCES media(id) ON DELETE CASCADE,
            step TEXT NOT NULL,
            strokes TEXT NOT NULL DEFAULT '',
            marks INTEGER NOT NULL DEFAULT 0,
            rev INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (media_id, step)
        );
        CREATE TRIGGER broken BEFORE INSERT ON step_paint
        BEGIN INSERT INTO no_such_table VALUES (1); END;",
    )
    .unwrap();
    drop(old);
    let (db, aside) = Database::open_or_set_aside(&path).unwrap();
    assert_eq!(aside, None, "the queue was moved aside");
    assert!(path.is_file());
    let damaged: Vec<_> = std::fs::read_dir(directory.path())
        .unwrap()
        .filter_map(|entry| entry.unwrap().file_name().into_string().ok())
        .filter(|name| name.contains(".damaged-"))
        .collect();
    assert!(damaged.is_empty(), "{damaged:?}");
    // The photos are all there and the queue is usable, with no paint copied.
    assert!(db.get_media("both").unwrap().is_some());
    assert!(db.get_media("plain").unwrap().is_some());
    assert_eq!(db.step_paint("both", "repair").unwrap().unwrap().rev, 0);
    db.insert_media("fresh", "/p/fresh.png", "fresh.png", "image")
        .unwrap();
}

#[test]
fn a_queue_that_only_ever_had_the_repair_paint_has_it_copied_too() {
    let directory = tempfile::tempdir().unwrap();
    let path = directory.path().join("queue.db");
    queue_with_paint_columns(&path);
    let old = rusqlite::Connection::open(&path).unwrap();
    for column in ["remove_strokes", "remove_marks", "remove_rev"] {
        old.execute(&format!("ALTER TABLE media DROP COLUMN {column}"), [])
            .unwrap();
    }
    drop(old);
    let db = Database::open(&path).unwrap();
    let both = db.get_media("both").unwrap().unwrap();
    assert_eq!((both.repair_marks, both.repair_rev), (3 + 11, 4));
    assert_eq!((both.remove_marks, both.remove_rev), (0, 0));
}

#[test]
fn finding_marks_changes_the_count_and_the_revision_together_or_not_at_all() {
    let directory = tempfile::tempdir().unwrap();
    let db = Database::open(&directory.path().join("queue.db")).unwrap();
    db.insert_media("m1", "/tmp/a.png", "a.png", "image")
        .unwrap();
    assert_eq!(db.set_found_marks("m1", 4).unwrap(), Some(1));
    // The revision's write fails (a trigger with the generic error): the count must stay.
    db.connection
        .execute_batch(
            "CREATE TRIGGER broken BEFORE UPDATE ON step_paint
             BEGIN INSERT INTO no_such_table VALUES (1); END;",
        )
        .unwrap();
    assert!(db.set_found_marks("m1", 9).is_err());
    let media = db.get_media("m1").unwrap().unwrap();
    assert_eq!((media.repair_found, media.repair_rev), (4, 1));
}

#[test]
fn a_photo_probed_at_another_size_gets_new_paint_revisions() {
    let directory = tempfile::tempdir().unwrap();
    let db = Database::open(&directory.path().join("queue.db")).unwrap();
    db.insert_media("m1", "/tmp/a.png", "a.png", "image")
        .unwrap();
    db.insert_media("m2", "/tmp/b.png", "b.png", "image")
        .unwrap();
    let probe = |path: &str, width: u32, height: u32| {
        db.update_media_probe(
            path, "image", width, height, 1, 0.0, 0.0, "", "", "", true, "",
        )
        .unwrap();
    };
    probe("/tmp/a.png", 400, 300);
    probe("/tmp/b.png", 400, 300);
    db.set_step_strokes("m1", "repair", "[]", 1).unwrap();
    db.set_step_strokes("m1", "noise", "[]", 1).unwrap();
    db.set_step_strokes("m2", "noise", "[]", 1).unwrap();
    // The same size again changes nothing.
    probe("/tmp/a.png", 400, 300);
    assert_eq!(db.step_paint("m1", "repair").unwrap().unwrap().rev, 1);
    // Another size moves every paint of that photo on, and only that photo's.
    probe("/tmp/a.png", 800, 600);
    assert_eq!(db.step_paint("m1", "repair").unwrap().unwrap().rev, 2);
    assert_eq!(db.step_paint("m1", "noise").unwrap().unwrap().rev, 2);
    assert_eq!(db.step_paint("m2", "noise").unwrap().unwrap().rev, 1);
}

#[test]
fn unfinished_and_failed_jobs_keep_their_requests_for_the_mask_cleanup() {
    let directory = tempfile::tempdir().unwrap();
    let db = Database::open(&directory.path().join("queue.db")).unwrap();
    db.insert_media("m1", "/tmp/a.png", "a.png", "image")
        .unwrap();
    for (id, status) in [
        ("queued", "queued"),
        ("failed", "failed"),
        ("running", "running"),
        ("done", "completed"),
        ("cancelled", "cancelled"),
    ] {
        db.insert_job(id, "m1", id).unwrap();
        db.connection
            .execute("UPDATE jobs SET status=?2 WHERE id=?1", [id, status])
            .unwrap();
    }
    let mut kept = db.retained_job_requests("m1").unwrap();
    kept.sort();
    assert_eq!(kept, ["failed", "queued", "running"]);
}

#[test]
fn a_sections_result_is_never_a_photos_latest_result() {
    let directory = tempfile::tempdir().unwrap();
    let db = Database::open(&directory.path().join("queue.db")).unwrap();
    db.insert_media("v", "/tmp/v.mp4", "v.mp4", "video")
        .unwrap();
    let whole = r#"{"type":"video_job_request","data":{"start_frame":null,"end_frame":null}}"#;
    let section = r#"{"type":"video_job_request","data":{"start_frame":3,"end_frame":9}}"#;
    db.insert_job("whole", "v", whole).unwrap();
    db.finish_job("whole", "completed", "/tmp/whole.mp4", "")
        .unwrap();
    // Newer sections, more than the job list's window of recent jobs.
    db.durable(|| {
        let tx = db.connection.unchecked_transaction()?;
        for index in 0..205 {
            let id = format!("section-{index}");
            db.insert_job(&id, "v", section)?;
            db.finish_job(&id, "completed", &format!("/tmp/{id}.mp4"), "")?;
        }
        tx.commit()?;
        Ok(())
    })
    .unwrap();
    assert_eq!(
        db.latest_completed_output_for_media("v")
            .unwrap()
            .as_deref(),
        Some("/tmp/whole.mp4")
    );
    let listed = db.list_jobs().unwrap();
    assert!(
        listed.iter().any(|job| job.id == "whole"),
        "the video's own newest result left the job list"
    );
}

#[test]
fn jobs_are_found_by_their_ids_and_unknown_ids_are_skipped() {
    let directory = tempfile::tempdir().unwrap();
    let db = Database::open(&directory.path().join("queue.db")).unwrap();
    db.insert_media("a", "/p/a.tif", "a", "image").unwrap();
    db.insert_job("first", "a", "{}").unwrap();
    db.finish_job("first", "failed", "", "boom").unwrap();
    db.insert_job("second", "a", "{}").unwrap();
    db.set_job_status("second", "running").unwrap();
    db.connection
        .execute(
            "UPDATE jobs SET partial_json='{\"tiles\":3}' WHERE id='first'",
            [],
        )
        .unwrap();
    let jobs = db.jobs_by_id(&["first".into(), "gone".into()]).unwrap();
    assert_eq!(jobs.len(), 1);
    assert_eq!(jobs["first"].status, "failed");
    assert_eq!(jobs["first"].error, "boom");
    assert!(jobs["first"].partial);
}

#[test]
fn a_whole_video_with_its_written_length_is_not_reported_as_kept_part() {
    let directory = tempfile::tempdir().unwrap();
    let db = Database::open(&directory.path().join("queue.db")).unwrap();
    db.insert_media("v", "/p/v.mp4", "v", "video").unwrap();
    db.insert_job("whole", "v", "{}").unwrap();
    db.finish_job("whole", "completed", "/tmp/whole.mp4", "")
        .unwrap();
    db.record_partial(
        "whole",
        &serde_json::json!({"output_duration_seconds": 6.36}),
    )
    .unwrap();
    db.insert_job("kept", "v", "{}").unwrap();
    db.finish_job("kept", "completed", "/tmp/kept.mp4", "")
        .unwrap();
    db.record_partial(
        "kept",
        &serde_json::json!({"kept_seconds": 2.0, "kept_frames": 60}),
    )
    .unwrap();
    let jobs = db.jobs_by_id(&["whole".into(), "kept".into()]).unwrap();
    assert!(!jobs["whole"].partial);
    assert!(jobs["kept"].partial);
}

#[test]
fn automatic_cpu_fallback_metadata_does_not_mark_a_whole_result_as_partial() {
    assert!(!kept_part(r#"{"actual_devices":["cpu"]}"#));
    assert!(!kept_part(
        r#"{"output_duration_seconds":6.36,"actual_devices":["cpu"]}"#
    ));
    assert!(kept_part(r#"{"kept_frames":60,"actual_devices":["cpu"]}"#));
}

#[test]
fn image_sequence_result_does_not_claim_file_is_no_longer_available() {
    let directory = tempfile::tempdir().unwrap();
    let db = Database::open(&directory.path().join("queue.db")).unwrap();
    let seq_dir = directory.path().join("clip_x2.frames");
    std::fs::create_dir(&seq_dir).unwrap();
    let seq_str = std::fs::canonicalize(&seq_dir)
        .unwrap()
        .to_string_lossy()
        .into_owned();
    db.insert_media("v", "/p/v.mkv", "v.mkv", "video").unwrap();
    db.insert_job("seq", "v", "{}").unwrap();
    db.finish_job("seq", "completed", &seq_str, "").unwrap();
    let err = db.media_video_result("v", Some("seq")).unwrap_err();
    let message = err.to_string();
    assert!(
        !message.contains("no longer available"),
        "sequence folder exists and must not be reported as missing: {message}"
    );
    assert!(
        message.contains("frame folder") || message.contains("Image sequence"),
        "expected sequence folder explanation, got: {message}"
    );
}

fn admit(db: &Database, ids: &[&str]) -> Vec<String> {
    let mut jobs = Vec::new();
    db.admit_jobs(|_| {
        Ok(ids
            .iter()
            .map(|media| {
                let id = format!("job-{media}-{}", uuid::Uuid::new_v4());
                jobs.push(id.clone());
                NewJob {
                    chained_from: None,
                    id,
                    media_id: (*media).to_owned(),
                    request_json: r#"{"type":"job_request","data":{}}"#.into(),
                    ui_json: String::new(),
                }
            })
            .collect())
    })
    .unwrap();
    jobs
}

fn database_with(media: &[&str]) -> (tempfile::TempDir, Database) {
    let directory = tempfile::tempdir().unwrap();
    let db = Database::open(&directory.path().join("queue.db")).unwrap();
    for id in media {
        db.insert_media(id, &format!("/tmp/{id}.png"), id, "image")
            .unwrap();
    }
    (directory, db)
}

#[test]
fn a_file_keeps_its_own_settings_until_they_are_dropped_or_the_file_goes() {
    let (_directory, db) = database_with(&["a", "b"]);
    let own = crate::types::EnhanceSettings {
        quality: "best".into(),
        output_scale: 2,
        ..Default::default()
    };
    assert!(db.set_own_settings("a", Some(&own)).unwrap());
    assert_eq!(
        db.get_media("a").unwrap().unwrap().own_settings,
        Some(own.clone())
    );
    assert_eq!(db.get_media("b").unwrap().unwrap().own_settings, None);
    let listed = db.list_media().unwrap();
    assert_eq!(listed[0].own_settings, Some(own.clone()));
    assert_eq!(listed[1].own_settings, None);
    // A second save replaces the first.
    let newer = crate::types::EnhanceSettings {
        output_scale: 4,
        ..own.clone()
    };
    db.set_own_settings("a", Some(&newer)).unwrap();
    assert_eq!(
        db.get_media("a").unwrap().unwrap().own_settings,
        Some(newer)
    );
    db.set_own_settings("a", None).unwrap();
    assert_eq!(db.get_media("a").unwrap().unwrap().own_settings, None);
    // An unknown id is not stored.
    assert!(!db.set_own_settings("zzz", Some(&own)).unwrap());
    // The settings go with the file.
    db.set_own_settings("b", Some(&own)).unwrap();
    db.remove_media_guarded("b", &[]).unwrap();
    let rows: i64 = db
        .connection
        .query_row("SELECT COUNT(*) FROM media_settings", [], |row| row.get(0))
        .unwrap();
    assert_eq!(rows, 0);
}

#[test]
fn a_clips_scan_choice_comes_from_its_own_deinterlace_step() {
    let (_directory, db) = database_with(&[]);
    db.insert_media("tape", "/tmp/tape.mp4", "Tape", "video")
        .unwrap();
    db.insert_media("other", "/tmp/other.mp4", "Other", "video")
        .unwrap();
    let own = serde_json::from_value(serde_json::json!({
        "step_stages": [{"step": "deinterlace", "params": {"mode": "field", "parity": "tff"}}]
    }))
    .unwrap();
    assert!(db.set_own_settings("tape", Some(&own)).unwrap());

    let listed = db.list_media().unwrap();
    assert_eq!(listed[0].scan.as_deref(), Some("field:tff"));
    assert!(listed[1].scan.is_none());
    let saved = db.get_media("tape").unwrap().unwrap();
    assert_eq!(serde_json::to_value(saved).unwrap()["scan"], "field:tff");

    assert!(db.set_own_settings("tape", None).unwrap());
    let automatic = db.get_media("tape").unwrap().unwrap();
    assert!(serde_json::to_value(automatic)
        .unwrap()
        .get("scan")
        .is_none());
}

#[test]
fn own_settings_that_no_longer_read_leave_the_file_on_the_shared_ones() {
    let (_directory, db) = database_with(&["a"]);
    db.connection
        .execute(
            "INSERT INTO media_settings (media_id, settings) VALUES ('a', '[1,2')",
            [],
        )
        .unwrap();
    assert_eq!(db.get_media("a").unwrap().unwrap().own_settings, None);
    assert_eq!(db.list_media().unwrap()[0].own_settings, None);
}

#[test]
fn a_queue_of_three_ends_with_one_summary() {
    let (_directory, db) = database_with(&["a", "b", "c"]);
    assert_eq!(db.queue_summary().unwrap(), None, "no queue yet");
    let jobs = admit(&db, &["a", "b", "c"]);
    db.note_skipped(2);
    assert_eq!(db.queue_summary().unwrap(), None, "still running");
    db.finish_job(&jobs[0], "completed", "o.png", "").unwrap();
    db.finish_job(&jobs[1], "failed", "", "boom").unwrap();
    assert_eq!(db.queue_summary().unwrap(), None, "one job is still queued");
    db.finish_job(&jobs[2], "cancelled", "", "").unwrap();
    let summary = db.queue_summary().unwrap().unwrap();
    assert_eq!(
        (
            summary.done,
            summary.failed,
            summary.cancelled,
            summary.skipped
        ),
        (1, 1, 1, 2)
    );
    assert!(summary.seconds >= 0.0);
    // The next queue starts clean.
    let next = admit(&db, &["a"]);
    assert_eq!(db.queue_summary().unwrap(), None);
    db.finish_job(&next[0], "completed", "o.png", "").unwrap();
    assert_eq!(db.queue_summary().unwrap(), None, "one job is not a queue");
}

#[test]
fn jobs_added_while_a_queue_runs_belong_to_its_summary() {
    let (_directory, db) = database_with(&["a", "b"]);
    let first = admit(&db, &["a"]);
    let second = admit(&db, &["b"]);
    db.finish_job(&first[0], "completed", "o.png", "").unwrap();
    assert_eq!(db.queue_summary().unwrap(), None);
    db.finish_job(&second[0], "completed", "o.png", "").unwrap();
    assert_eq!(db.queue_summary().unwrap().unwrap().done, 2);
}

// ---- Host list calls: the same results before and after the cost work, and what they cost ----

/// A queue with every shape of row the result lists read: photos, videos, edits, video sections,
/// hidden rows, kept parts, a frame folder, a vanished file. `files` makes the output files of
/// the completed rows (the others point at nothing). Nothing depends on the clock or on chance.
fn seed_history(db: &Database, root: &Path, media_count: usize, job_count: usize, files: bool) {
    let transaction = db.connection.unchecked_transaction().unwrap();
    for m in 0..media_count {
        transaction
            .execute(
                "INSERT INTO media (id, path, name, kind, width, height, frame_count, fps, duration_seconds, created_at)
                 VALUES (?1, ?2, ?3, ?4, 640, 480, ?5, 24.0, ?6, ?7)",
                params![
                    format!("m{m}"),
                    format!("/src/m{m}"),
                    format!("clip{m}"),
                    if m % 2 == 0 { "image" } else { "video" },
                    if m % 2 == 0 { 0 } else { 240 },
                    if m % 2 == 0 { 0.0 } else { 10.0 },
                    m as i64
                ],
            )
            .unwrap();
    }
    let sequence_dir = root.join("seq.frames");
    if files {
        std::fs::create_dir_all(&sequence_dir).unwrap();
        std::fs::write(sequence_dir.join("00001.png"), b"x").unwrap();
    }
    for j in 0..job_count {
        let media = format!("m{}", j % media_count);
        let output = root.join(format!("out{j}.png"));
        let (status, hidden) = match j % 9 {
            0..=4 => ("completed", j % 11 == 0),
            5 => ("failed", false),
            6 => ("cancelled", false),
            7 => ("interrupted", j % 5 == 0),
            _ => ("completed", false),
        };
        let kind = j % 4;
        let request = match kind {
            0 => serde_json::json!({"type":"job_request","data":{
                "model_path":"/models/a.pth","model_id":"model_a","output_scale":4,
                "tile_size":256,"device":"mps","stages":[{"kind":"upscale","model_id":"model_a","model_path":"/models/a.pth"}],
                "output_path":output}}),
            1 => serde_json::json!({"type":"video_job_request","data":{
                "model_path":"/models/v.pth","video_model_id":"vid","output_scale":2,
                "output_video_path":output,"container": if j == 1 { "sequence" } else { "mp4" }}}),
            2 => serde_json::json!({"type":"edit_job_request","data":{
                "model_id":"qwen_edit_2511_q2_k","prompt":format!("make it {j}"),"max_dimension":2048,
                "mask_path": if j % 8 == 2 { "/m.png" } else { "" },"reference_paths":["/r.png"],
                "output_path":output}}),
            _ => serde_json::json!({"type":"video_job_request","data":{
                "model_path":"/models/v.pth","video_model_id":"vid","output_scale":2,
                "start_frame":10,"end_frame":50,"output_video_path":output}}),
        };
        let output_text = if status == "completed" && j % 3 != 0 {
            if files {
                std::fs::write(&output, vec![b'x'; j % 50 + 1]).unwrap();
            }
            if j == 1 && files {
                sequence_dir.display().to_string()
            } else {
                output.display().to_string()
            }
        } else if status == "completed" {
            String::new()
        } else {
            // a failed or stopped row can still name a file
            output.display().to_string()
        };
        let partial = if status == "completed" && j % 13 == 0 {
            r#"{"finished_tiles":[[0,0,256,256]],"total_tiles":4,"kept_seconds":2.5,"kept_frames":60}"#
        } else {
            ""
        };
        let ui = if j % 6 == 0 {
            r#"{"quality":"best","content":"photo","recipe_name":"r","fixes":["a"]}"#
        } else {
            ""
        };
        let at = 1_000_000 + (j as i64 / 2) * 10;
        transaction
            .execute(
                "INSERT INTO jobs (id, media_id, status, request_json, progress, output_path, error, created_at, updated_at, hidden, partial_json, ui_json, elapsed_seconds)
                 VALUES (?1, ?2, ?3, ?4, 0, ?5, ?6, ?7, ?8, ?9, ?10, ?11, ?12)",
                params![
                    format!("j{j:05}"),
                    media,
                    status,
                    request.to_string(),
                    output_text,
                    if status == "failed" { "boom" } else { "" },
                    at - 5,
                    at,
                    i32::from(hidden),
                    partial,
                    ui,
                    (j % 40) as f64 + 1.0
                ],
            )
            .unwrap();
    }
    transaction.commit().unwrap();
}

/// Everything the window reads from the history, as JSON with the temporary folder named `{DIR}`.
fn history_snapshot(db: &Database, root: &Path, media_count: usize) -> String {
    let mut all = serde_json::json!({
        "jobs": db.list_jobs().unwrap(),
        "all_results": db.list_all_media_results().unwrap(),
    });
    let mut pages = Vec::new();
    for m in 0..media_count {
        let media = format!("m{m}");
        let first = db.list_media_results(&media, 7, None).unwrap();
        let next = first.next_before.clone();
        pages.push(serde_json::to_value(&first).unwrap());
        if let Some(before) = next {
            pages.push(
                serde_json::to_value(db.list_media_results(&media, 7, Some(&before)).unwrap())
                    .unwrap(),
            );
        }
    }
    all["pages"] = pages.into();
    portable_paths(&mut all, &root.display().to_string());
    serde_json::to_string_pretty(&all)
        .unwrap()
        .replace(&root.display().to_string(), "{DIR}")
}

/// The golden file must match on every OS: paths become "{DIR}/name" (Windows writes backslashes, which JSON
/// escapes, so a plain text replace misses them), and a folder's own size (96 bytes on APFS, 4096 on ext4) becomes
/// "{FOLDER}".
fn portable_paths(value: &mut serde_json::Value, root: &str) {
    match value {
        serde_json::Value::String(text) => {
            if let Some(rest) = text.strip_prefix(root) {
                *text = format!("{{DIR}}{}", rest.replace('\\', "/"));
            }
        }
        serde_json::Value::Array(items) => {
            items.iter_mut().for_each(|item| portable_paths(item, root))
        }
        serde_json::Value::Object(map) => {
            let folder = map
                .get("output_path")
                .and_then(|path| path.as_str())
                .is_some_and(|path| Path::new(path).is_dir());
            if folder {
                if let Some(size) = map.get_mut("size_bytes") {
                    *size = serde_json::json!("{FOLDER}");
                }
            }
            map.values_mut().for_each(|item| portable_paths(item, root));
        }
        _ => {}
    }
}

#[test]
fn the_history_lists_return_the_same_values_as_before_the_cost_work() {
    let directory = tempfile::tempdir().unwrap();
    let db = Database::open(&directory.path().join("queue.db")).unwrap();
    seed_history(&db, directory.path(), 4, 60, true);
    let snapshot = history_snapshot(&db, directory.path(), 4);
    let golden = include_str!("history_golden.json");
    if std::env::var_os("LOCALSR_WRITE_GOLDEN").is_some() {
        std::fs::write(
            Path::new(env!("CARGO_MANIFEST_DIR")).join("src/database/history_golden.json"),
            &snapshot,
        )
        .unwrap();
        return;
    }
    assert_eq!(snapshot.trim(), golden.trim());
}

#[test]
fn the_typed_section_probe_agrees_with_the_value_probe() {
    for request in [
        r#"{"data":{"start_frame":10}}"#,
        r#"{"data":{"end_frame":0}}"#,
        r#"{"data":{"start_frame":1.5,"end_frame":"x"}}"#,
        r#"{"data":{"start_frame":"3"}}"#,
        r#"{"data":{"start_frame":null,"end_frame":null}}"#,
        r#"{"data":{}}"#,
        r#"{"data":"text"}"#,
        r#"{"data":[1,2]}"#,
        r#"[{"start_frame":1}]"#,
        r#"{"data":{"start_frame":1,"start_frame":"x"}}"#,
        r#"{"data":{"start_frame":"x","start_frame":2}}"#,
        r#"{"x":{"data":{"start_frame":1}},"data":{"other":[{"start_frame":1}]}}"#,
        r#"{"data":null}"#,
        r#"{"type":"job_request"}"#,
        r#"[]"#,
        r#"7"#,
        r#"not json"#,
        "",
    ] {
        assert_eq!(
            crate::results::is_section_json(request),
            crate::results::is_section_request(&serde_json::from_str(request).unwrap_or_default()),
            "{request}"
        );
    }
}

fn plan_of(db: &Database, sql: &str) -> String {
    let mut statement = db
        .connection
        .prepare(&format!("EXPLAIN QUERY PLAN {sql}"))
        .unwrap();
    let unbound = std::iter::repeat_n(rusqlite::types::Null, statement.parameter_count());
    statement
        .query_map(rusqlite::params_from_iter(unbound), |row| {
            row.get::<_, String>(3)
        })
        .unwrap()
        .map(Result::unwrap)
        .collect::<Vec<_>>()
        .join("\n")
}

#[test]
fn the_history_queries_use_the_history_index_and_join_media() {
    let directory = tempfile::tempdir().unwrap();
    let db = Database::open(&directory.path().join("queue.db")).unwrap();
    seed_history(&db, directory.path(), 4, 400, false);
    db.connection.execute_batch("ANALYZE").unwrap();
    let plan = plan_of(&db, &super::all_results_sql());
    assert!(plan.contains("jobs_history_idx"), "plan:\n{plan}");
    assert!(!plan.contains("CORRELATED"), "plan:\n{plan}");
    let per_media = [
        super::MEDIA_COUNT_SQL.to_owned(),
        super::MEDIA_COMPLETED_SQL.to_owned(),
        super::media_page_sql(),
    ]
    .map(|sql| plan_of(&db, &sql))
    .join("\n");
    // Each of the three names the media index (a plain scan or the history index would walk every job).
    assert_eq!(
        per_media.matches("jobs_media_results_idx").count(),
        3,
        "{per_media}"
    );
    assert!(!per_media.contains("jobs_history_idx"), "{per_media}");
    assert!(!per_media.contains("SCAN jobs"), "plan:\n{per_media}");
}

#[test]
fn an_existing_database_gets_the_history_index_and_keeps_its_results() {
    let directory = tempfile::tempdir().unwrap();
    let path = directory.path().join("queue.db");
    let before = {
        let db = Database::open(&path).unwrap();
        seed_history(&db, directory.path(), 4, 60, true);
        // What a database from before this index looks like.
        db.connection
            .execute_batch("DROP INDEX jobs_history_idx")
            .unwrap();
        let gone: i64 = db
            .connection
            .query_row(
                "SELECT COUNT(*) FROM sqlite_master WHERE name='jobs_history_idx'",
                [],
                |row| row.get(0),
            )
            .unwrap();
        assert_eq!(gone, 0);
        history_snapshot(&db, directory.path(), 4)
    };
    let db = Database::open(&path).unwrap();
    let present: i64 = db
        .connection
        .query_row(
            "SELECT COUNT(*) FROM sqlite_master WHERE type='index' AND name='jobs_history_idx'",
            [],
            |row| row.get(0),
        )
        .unwrap();
    assert_eq!(present, 1);
    assert_eq!(history_snapshot(&db, directory.path(), 4), before);
}

fn pragma_number(db: &Database, name: &str) -> i64 {
    db.connection
        .query_row(&format!("PRAGMA {name}"), [], |row| row.get(0))
        .unwrap()
}

#[test]
fn the_queue_is_a_wal_database_that_does_not_wait_for_the_disk_on_every_commit() {
    let directory = tempfile::tempdir().unwrap();
    let db = Database::open(&directory.path().join("queue.db")).unwrap();
    let mode: String = db
        .connection
        .query_row("PRAGMA journal_mode", [], |row| row.get(0))
        .unwrap();
    assert_eq!(mode, "wal");
    assert_eq!(pragma_number(&db, "synchronous"), 1, "NORMAL");
}

#[test]
fn a_durable_write_syncs_fully_and_goes_back_to_normal() {
    let directory = tempfile::tempdir().unwrap();
    let db = Database::open(&directory.path().join("queue.db")).unwrap();
    let seen = db
        .durable(|| {
            let outer = pragma_number(&db, "synchronous");
            let inner = db.durable(|| Ok(pragma_number(&db, "synchronous")))?;
            // The inner call ended; the outer write is still the durable one.
            Ok((outer, inner, pragma_number(&db, "synchronous")))
        })
        .unwrap();
    assert_eq!(seen, (2, 2, 2), "FULL while any durable write is open");
    assert_eq!(pragma_number(&db, "synchronous"), 1);
    let failed: AppResult<()> = db.durable(|| Err(AppError::Validation("no".into())));
    assert!(failed.is_err());
    assert_eq!(pragma_number(&db, "synchronous"), 1, "also after an error");
}

#[test]
fn only_the_writes_that_must_survive_a_power_cut_ask_for_a_full_sync() {
    let directory = tempfile::tempdir().unwrap();
    let db = Database::open(&directory.path().join("queue.db")).unwrap();
    let calls = |db: &Database| db.durable_calls.get();
    let request =
        r#"{"type":"job_request","data":{"output_path":"/out/a.png","model_path":"/m.pth"}}"#;
    type Write = Box<dyn Fn(&Database)>;
    let mut durable_writes: Vec<(&str, Write)> = vec![
        (
            "insert_media",
            Box::new(|db| {
                db.insert_media("m", "/a.png", "a", "image").unwrap();
            }),
        ),
        (
            "admit_jobs",
            Box::new(|db| {
                db.admit_jobs(|_| {
                    Ok(vec![NewJob {
                        chained_from: None,
                        id: "j2".into(),
                        media_id: "m".into(),
                        request_json: request.into(),
                        ui_json: String::new(),
                    }])
                })
                .unwrap();
            }),
        ),
        (
            "insert_job",
            Box::new(|db| db.insert_job("j1", "m", request).unwrap()),
        ),
        (
            "set_own_settings",
            Box::new(|db| {
                db.set_own_settings("m", None).unwrap();
            }),
        ),
        (
            "record_scratch",
            Box::new(|db| db.record_scratch("j1", Path::new("/s")).unwrap()),
        ),
        (
            "forget_scratch",
            Box::new(|db| db.forget_scratch("j1").unwrap()),
        ),
        (
            "set_step_strokes",
            Box::new(|db| {
                db.set_step_strokes("m", "repair", "[]", 0).unwrap();
            }),
        ),
        (
            "finish_job",
            Box::new(|db| db.finish_job("j1", "completed", "/out/a.png", "").unwrap()),
        ),
        (
            "record_job_duration",
            Box::new(|db| db.record_job_duration("j1", 2.0).unwrap()),
        ),
        (
            "record_partial",
            Box::new(|db| db.record_partial("j1", &serde_json::json!({})).unwrap()),
        ),
        (
            "stop_queued_jobs",
            Box::new(|db| db.stop_queued_jobs("x").unwrap()),
        ),
        (
            "cancel_jobs_for_media",
            Box::new(|db| {
                db.cancel_jobs_for_media("m", &[]).unwrap();
            }),
        ),
        (
            "hide_all_results",
            Box::new(|db| db.hide_all_results(&[]).unwrap()),
        ),
        (
            "remove_media_guarded",
            Box::new(|db| db.remove_media_guarded("m", &[]).unwrap()),
        ),
    ];
    for (name, write) in durable_writes.drain(..) {
        let before = calls(&db);
        write(&db);
        assert!(calls(&db) > before, "{name} must be durable");
    }
    db.insert_media("n", "/n.png", "n", "image").unwrap();
    db.insert_job("j3", "n", request).unwrap();
    let before = calls(&db);
    db.update_job_progress("j3", 10.0).unwrap();
    db.set_job_status("j3", "running").unwrap();
    db.start_media_probe("/n.png").unwrap();
    db.select_media("n").unwrap();
    db.clear_media_preview("n").unwrap();
    db.record_patch_seconds("a", "cpu", 1.0).unwrap();
    assert_eq!(
        calls(&db),
        before,
        "progress and caches may lose their last write"
    );
}

fn median_ms(mut run: impl FnMut(), repeats: usize) -> f64 {
    let mut times: Vec<f64> = (0..repeats)
        .map(|_| {
            let start = std::time::Instant::now();
            run();
            start.elapsed().as_secs_f64() * 1000.0
        })
        .collect();
    times.sort_by(|a, b| a.partial_cmp(b).unwrap());
    times[times.len() / 2]
}

/// `cargo test --release --lib host_cost_bench -- --ignored --nocapture`. The same code runs
/// before and after each change; the numbers go to the report.
#[test]
#[ignore = "micro-benchmark: run in release mode by hand"]
fn host_cost_bench() {
    let directory = tempfile::tempdir().unwrap();
    let db = Database::open(&directory.path().join("queue.db")).unwrap();
    seed_history(&db, directory.path(), 40, 4000, true);
    let list_jobs = median_ms(|| drop(db.list_jobs().unwrap()), 15);
    let all = median_ms(|| drop(db.list_all_media_results().unwrap()), 15);
    let one = median_ms(
        || {
            for m in 0..40 {
                drop(db.list_media_results(&format!("m{m}"), 50, None).unwrap());
            }
        },
        15,
    ) / 40.0;
    let mut n = 0.0;
    let progress = median_ms(
        || {
            n += 0.01;
            db.update_job_progress("j00005", n).ok();
        },
        2000,
    );
    // progress needs a running job: make one
    db.connection
        .execute("UPDATE jobs SET status='running' WHERE id='j00007'", [])
        .unwrap();
    let mut n = 0.0;
    let progress_running = median_ms(
        || {
            n += 0.01;
            db.update_job_progress("j00007", n).unwrap();
        },
        2000,
    );
    let mut finish = 0usize;
    for j in 0..300 {
        db.connection
            .execute(
                "UPDATE jobs SET status='running' WHERE id=?1",
                [format!("j{:05}", 3000 + j * 3)],
            )
            .unwrap();
    }
    let finish_ms = median_ms(
        || {
            db.finish_job(
                &format!("j{:05}", 3000 + finish * 3),
                "completed",
                "/out/x.png",
                "",
            )
            .unwrap();
            finish += 1;
        },
        300,
    );
    println!(
        "HOSTBENCH list_jobs={list_jobs:.3}ms list_all_media_results={all:.3}ms \
         list_media_results(per media)={one:.3}ms progress(noop)={progress:.4}ms \
         progress(running)={progress_running:.4}ms finish_job={finish_ms:.4}ms"
    );
}

fn host_speed_key(device: &str, backend: &str) -> crate::speeds::SpeedKey {
    crate::speeds::SpeedKey {
        model_id: "span_photo_x4".into(),
        model_sha256: "current-checkpoint".into(),
        device: device.into(),
        backend: backend.into(),
        precision: "fp32".into(),
        tile: 256,
        halo: 16,
        unit: "out_mp".into(),
    }
}

fn host_record_speed(db: &Database, device: &str, backend: &str, seconds: f64, at: u64) {
    db.record_speed(&crate::speeds::Sample {
        key: host_speed_key(device, backend),
        point: crate::speeds::SpeedPoint {
            seconds,
            measured_at: at,
            ..Default::default()
        },
        source: crate::speeds::MeasuredSource::Job,
    })
    .unwrap();
}

#[test]
fn host_speed_uses_the_lower_middle_of_the_newest_five() {
    let dir = tempfile::tempdir().unwrap();
    let db = Database::open(&dir.path().join("queue.db")).unwrap();
    for (i, seconds) in [10.0, 6.0, 8.0, 9.0, 7.0, 5.0].into_iter().enumerate() {
        host_record_speed(&db, "mps", "mps", seconds, i as u64 + 1);
        if i == 3 {
            assert_eq!(db.speed_rows().unwrap()[0].seconds, 8.0);
        }
    }
    let row = &db.speed_rows().unwrap()[0];
    assert_eq!((row.seconds, row.samples, row.measured_at), (7.0, 5, 6));
    assert_eq!(row.spread, 1.0 / 7.0);
}

#[test]
fn host_speed_three_consecutive_outliers_replace_the_row() {
    let dir = tempfile::tempdir().unwrap();
    let db = Database::open(&dir.path().join("queue.db")).unwrap();
    for (i, seconds) in [3.0, 3.0, 3.0, 20.0, 21.0, 3.0, 22.0, 20.0, 21.0]
        .into_iter()
        .enumerate()
    {
        host_record_speed(&db, "mps", "mps", seconds, i as u64 + 1);
        if i == 4 || i == 7 {
            let row = &db.speed_rows().unwrap()[0];
            assert_eq!(row.seconds, 3.0);
            assert_eq!(row.measured_at, if i == 4 { 3 } else { 6 });
        }
    }
    let row = &db.speed_rows().unwrap()[0];
    assert_eq!((row.seconds, row.samples, row.measured_at), (21.0, 3, 9));
}

#[test]
fn host_speed_neural_engine_samples_never_mix_with_gpu_samples() {
    let dir = tempfile::tempdir().unwrap();
    let db = Database::open(&dir.path().join("queue.db")).unwrap();
    host_record_speed(&db, "mps", "mps", 3.0, 1);
    host_record_speed(&db, "mps", "coreml", 1.0, 2);
    let rows = db.speed_rows().unwrap();
    assert_eq!(rows.len(), 2);
    for row in rows {
        assert_eq!(row.samples, 1);
        assert_eq!(
            row.seconds,
            if row.key.backend == "coreml" {
                1.0
            } else {
                3.0
            }
        );
    }
}

#[test]
fn host_speed_seeds_once_even_after_forgetting_and_reopening() {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("queue.db");
    let db = Database::open(&path).unwrap();
    let catalog = crate::catalog::load_catalog_in(dir.path()).unwrap();
    db.save_engine_speeds(
        "mps|auto|true",
        &[serde_json::json!({
            "model_id": "span_photo_x4", "unit": "megapixel", "backend": "coreml",
            "seconds": 1.25, "updated": 531.5
        })],
    )
    .unwrap();
    db.seed_speeds(&catalog, None).unwrap();
    let rows = db.speed_rows().unwrap();
    assert_eq!(rows.len(), 1);
    assert_eq!(
        (rows[0].seconds, rows[0].samples, rows[0].measured_at),
        (1.25, 1, 531)
    );
    assert_eq!(rows[0].key.backend, "coreml");
    db.forget_speeds().unwrap();
    drop(db);
    let db = Database::open(&path).unwrap();
    db.seed_speeds(&catalog, None).unwrap();
    assert!(db.speed_rows().unwrap().is_empty());
}

#[test]
fn apxh_05_new_samples_survive_a_clock_rollback() {
    let dir = tempfile::tempdir().unwrap();
    let db = Database::open(&dir.path().join("queue.db")).unwrap();
    host_record_speed(&db, "mps", "mps", 10.0, u64::MAX);
    host_record_speed(&db, "mps", "mps", 8.0, 1000);
    let rows = db.speed_rows().unwrap();
    assert_eq!((rows[0].samples, rows[0].measured_at), (2, 1000));
    assert_eq!(rows[0].seconds, 8.0);
}

#[test]
fn apxh_13_invalid_legacy_benchmark_cv_does_not_corrupt_windows() {
    use serde_json::json;
    for cv in [f64::INFINITY, -5.0] {
        let dir = tempfile::tempdir().unwrap();
        let db = Database::open(&dir.path().join("queue.db")).unwrap();
        let catalog = crate::catalog::load_catalog_in(dir.path()).unwrap();
        let mut benchmark: crate::types::BenchmarkResult = serde_json::from_value(json!({
            "workload_version":"localsr-benchmark-v3", "backend":"mps", "device":"mps",
            "model_id":"span_photo_x4", "model_name":"SPAN", "scale":4,
            "input_width":256, "input_height":256, "warmup_count":1, "measured_frame_count":3,
            "median_inference_ms":10, "p95_inference_ms":11, "end_to_end_fps":10,
            "processed_megapixels_per_second":5, "total_elapsed_seconds":8, "score":1000,
            "device_results":[{"device":"mps","device_type":"mps","device_name":"M1",
                "model_id":"span_photo_x4","thermal_state":"","warmup_iterations":1,"stable":true,
                "seconds_per_input_mp":8.0,"scenes":[]}]
        }))
        .unwrap();
        benchmark.device_results[0].cv_percent = Some(cv);
        db.seed_speeds(&catalog, Some(&benchmark)).unwrap();
        let row = db.speed_rows().unwrap().pop().unwrap();
        db.record_speed(&crate::speeds::Sample {
            key: row.key,
            source: row.source,
            point: crate::speeds::SpeedPoint {
                seconds: 0.5,
                measured_at: 2,
                ..Default::default()
            },
        })
        .unwrap();
        let row = db.speed_rows().unwrap().pop().unwrap();
        assert_eq!((row.seconds, row.samples, row.spread), (0.5, 2, 0.0));
    }
}

fn upgrade_fixture_dir(release: &str) -> std::path::PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("../../tests/upgrade_data")
        .join(release)
}

fn assert_table_exists(db: &Database, table: &str) {
    let exists: bool = db
        .connection
        .query_row(
            "SELECT EXISTS(SELECT 1 FROM sqlite_master WHERE type='table' AND name=?1)",
            [table],
            |row| row.get(0),
        )
        .unwrap();
    assert!(exists, "expected migrated table {table} to exist");
}

fn assert_column_exists(db: &Database, table: &str, column: &str) {
    let query = format!("SELECT EXISTS(SELECT 1 FROM pragma_table_info('{table}') WHERE name=?1)");
    let exists: bool = db
        .connection
        .query_row(&query, [column], |row| row.get(0))
        .unwrap();
    assert!(exists, "expected migrated column {table}.{column} to exist");
}

#[test]
fn t7_v064_user_data_migrates_history_settings_and_recipes_without_data_loss() {
    let fixture = upgrade_fixture_dir("v0.6.4");
    let temp = tempfile::tempdir().unwrap();
    let paths = crate::paths::AppPaths::under(temp.path());
    std::fs::create_dir_all(paths.database.parent().unwrap()).unwrap();
    std::fs::create_dir_all(paths.settings.parent().unwrap()).unwrap();
    std::fs::copy(fixture.join("queue.db"), &paths.database).unwrap();
    std::fs::copy(fixture.join("settings.json"), &paths.settings).unwrap();

    // Opening the 0.6.4 SQLite database must migrate in place without setting aside as corrupt.
    let (db, set_aside) = Database::open_or_set_aside(&paths.database).unwrap();
    assert!(
        set_aside.is_none(),
        "v0.6.4 database was unexpectedly set aside as corrupt"
    );

    for table in [
        "patch_timings",
        "step_paint",
        "media_settings",
        "saved_model_runs",
        "saved_engine_speeds",
    ] {
        assert_table_exists(&db, table);
    }
    for col in [
        "field_order",
        "image_sequence",
        "beside_folder",
        "thumbnail_data_url",
        "source_format",
        "bits",
        "raw_cfa",
        "fits_json",
        "probe_error_code",
    ] {
        assert_column_exists(&db, "media", col);
    }
    for col in [
        "queue_position",
        "chained_from",
        "scratch_identity_json",
        "output_sha256",
    ] {
        assert_column_exists(&db, "jobs", col);
    }

    // All media rows preserved with exact metadata.
    let media = db.list_media().unwrap();
    assert_eq!(media.len(), 2);
    let photo = media.iter().find(|m| m.id == "m064-photo").unwrap();
    assert_eq!(
        (
            photo.name.as_str(),
            photo.width,
            photo.height,
            photo.selected
        ),
        ("portrait.png", 1280, 960, true)
    );
    let video = media.iter().find(|m| m.id == "m064-video").unwrap();
    assert_eq!(
        (
            video.name.as_str(),
            video.width,
            video.height,
            video.hdr_format.as_str(),
            video.has_audio
        ),
        ("holiday.mp4", 640, 360, "HLG", true)
    );

    // Job history preserved: completed jobs keep outputs/partial metadata; stale running job becomes interrupted.
    let jobs = db.list_jobs().unwrap();
    assert_eq!(jobs.len(), 3);
    let done_photo = jobs.iter().find(|j| j.id == "j064-photo-done").unwrap();
    assert_eq!(done_photo.status, "completed");
    assert_eq!(
        done_photo.output_path,
        "/synthetic/v064/out/portrait_4x.png"
    );
    let done_video = jobs.iter().find(|j| j.id == "j064-video-partial").unwrap();
    assert_eq!(done_video.status, "completed");
    assert_eq!(done_video.output_path, "/synthetic/v064/out/holiday_2x.mp4");
    let run_map = db.jobs_by_id(&["j064-video-partial".to_owned()]).unwrap();
    assert!(
        run_map["j064-video-partial"].partial,
        "kept partial_json metadata must survive migration"
    );
    let interrupted = jobs.iter().find(|j| j.id == "j064-stale-running").unwrap();
    assert_eq!(interrupted.status, "interrupted");

    // Completed 0.6.4 jobs are backfilled into saved_model_runs.
    let saved_runs: i64 = db
        .connection
        .query_row("SELECT COUNT(*) FROM saved_model_runs", [], |row| {
            row.get(0)
        })
        .unwrap();
    assert!(
        saved_runs >= 2,
        "expected completed 0.6.4 jobs backfilled into saved_model_runs"
    );

    // Re-opening is idempotent.
    drop(db);
    let (reopened, second_aside) = Database::open_or_set_aside(&paths.database).unwrap();
    assert!(second_aside.is_none());
    assert_eq!(reopened.list_media().unwrap().len(), 2);
    assert_eq!(reopened.list_jobs().unwrap().len(), 3);

    // Settings v1 + recipes migrate cleanly with zero data loss.
    let (settings, recipes, faces_notice) = crate::settings::load_at_start(&paths);
    assert_eq!(settings.output_directory, "/synthetic/v064/exports");
    assert_eq!(settings.selected_model_id, "localsr_quick_x4_v1");
    assert_eq!(
        (
            settings.output_scale,
            settings.tile_size,
            settings.halo,
            settings.jpeg_quality
        ),
        (4, 256, 16, 92)
    );
    assert_eq!(settings.fix_stages.len(), 1);
    assert_eq!(settings.fix_stages[0].fix, "noise");
    assert_eq!(settings.fix_stages[0].model_id, "denoise_realplksr_1x");
    assert_eq!(settings.video_codec, "auto");
    assert!(settings.automatic_video_format);
    assert!(
        faces_notice.is_some(),
        "expected old fused Faces migration notice"
    );

    assert_eq!(recipes.len(), 2);
    let portrait = recipes.iter().find(|r| r.id == "r064-portrait").unwrap();
    assert_eq!(portrait.name, "Portrait Cleanup");
    assert_eq!(portrait.output_scale, 4);
    assert!(
        !portrait.fixes.iter().any(|f| f == "faces")
            && !portrait.stages.iter().any(|s| s.kind == "face_restore"),
        "legacy fused face_restore stage should be removed while keeping noise fix"
    );
    assert!(portrait
        .stages
        .iter()
        .any(|s| s.fix.as_deref() == Some("noise")));
    let clip = recipes.iter().find(|r| r.id == "r064-clip").unwrap();
    assert_eq!(
        (
            clip.name.as_str(),
            clip.task.as_str(),
            clip.video_codec.as_str()
        ),
        ("Quick Clip 2x", "video", "hevc")
    );
    assert_eq!(settings.recipe_pins, vec!["r064-portrait", "r064-clip"]);

    // Saving migrated settings and reloading round-trips cleanly.
    crate::settings::save(&paths, &settings, &recipes).unwrap();
    let (reloaded_settings, reloaded_recipes, reloaded_notice) =
        crate::settings::load_at_start(&paths);
    assert!(reloaded_notice.is_none());
    assert_eq!(reloaded_settings.fix_stages, settings.fix_stages);
    assert_eq!(
        reloaded_settings.output_directory,
        settings.output_directory
    );
    assert_eq!(reloaded_recipes.len(), 2);
}

#[test]
fn t7_v074_user_data_migrates_history_paint_settings_and_recipes_without_data_loss() {
    let fixture = upgrade_fixture_dir("v0.7.4");
    let temp = tempfile::tempdir().unwrap();
    let paths = crate::paths::AppPaths::under(temp.path());
    std::fs::create_dir_all(paths.database.parent().unwrap()).unwrap();
    std::fs::create_dir_all(paths.settings.parent().unwrap()).unwrap();
    std::fs::copy(fixture.join("queue.db"), &paths.database).unwrap();
    std::fs::copy(fixture.join("settings.json"), &paths.settings).unwrap();

    let (db, set_aside) = Database::open_or_set_aside(&paths.database).unwrap();
    assert!(
        set_aside.is_none(),
        "v0.7.4 database was unexpectedly set aside as corrupt"
    );

    assert_table_exists(&db, "media_settings");
    assert_column_exists(&db, "step_paint", "largest_share");
    assert_column_exists(&db, "jobs", "queue_position");
    assert_column_exists(&db, "jobs", "chained_from");
    for col in [
        "beside_folder",
        "thumbnail_data_url",
        "source_format",
        "bits",
        "raw_cfa",
        "fits_json",
        "probe_error_code",
    ] {
        assert_column_exists(&db, "media", col);
    }

    // Media + step_paint marks/rev preserved.
    let media = db.list_media().unwrap();
    assert_eq!(media.len(), 2);
    let photo = media.iter().find(|m| m.id == "m074-photo").unwrap();
    assert_eq!(
        (photo.repair_marks, photo.repair_rev, photo.repair_found),
        (5, 4, 3) // 2 painted marks in step_paint + 3 engine-found marks in media.repair_found
    );
    let paint = db.step_paint("m074-photo", "repair").unwrap().unwrap();
    assert_eq!((paint.marks, paint.rev), (2, 4));
    assert!(
        paint.strokes.contains("\"mode\":\"paint\"")
            || paint.strokes.contains("\"mode\": \"paint\"")
    );

    // Job history + output_sha256 + queued job queue_position backfill preserved.
    let jobs = db.list_jobs().unwrap();
    assert_eq!(jobs.len(), 3);
    let photo_job = jobs.iter().find(|j| j.id == "j074-photo-done").unwrap();
    assert_eq!(photo_job.status, "completed");
    assert_eq!(photo_job.output_path, "/synthetic/v074/out/scan_01_4x.tif");
    let run_map = db
        .jobs_by_id(&["j074-photo-done".to_owned(), "j074-video-done".to_owned()])
        .unwrap();
    assert_eq!(run_map["j074-photo-done"].output_sha256, "a".repeat(64));

    let video_job = jobs.iter().find(|j| j.id == "j074-video-done").unwrap();
    assert_eq!(video_job.status, "completed");
    assert!(
        !run_map["j074-video-done"].partial,
        "output_duration_seconds alone must not mark video as partial"
    );

    let positions: Vec<i64> = db
        .connection
        .prepare("SELECT queue_position FROM jobs ORDER BY created_at, rowid")
        .unwrap()
        .query_map([], |row| row.get(0))
        .unwrap()
        .map(Result::unwrap)
        .collect();
    assert_eq!(positions, vec![1, 2, 3]);

    // Existing patch_timings & saved_engine_speeds rows preserved.
    let patch_count: i64 = db
        .connection
        .query_row("SELECT COUNT(*) FROM patch_timings", [], |row| row.get(0))
        .unwrap();
    assert_eq!(patch_count, 1);
    let speed_count: i64 = db
        .connection
        .query_row("SELECT COUNT(*) FROM saved_engine_speeds", [], |row| {
            row.get(0)
        })
        .unwrap();
    assert_eq!(speed_count, 1);

    // Settings v2 + 0.7.x shims + recipes preserved with zero data loss.
    let (settings, recipes, faces_notice) = crate::settings::load_at_start(&paths);
    assert!(faces_notice.is_none());
    assert_eq!(settings.precision, "auto");
    assert_eq!(settings.content, "film");
    assert_eq!(settings.output_format, "dng");
    assert_eq!(settings.output_directory, "/synthetic/v074/exports");
    assert_eq!(settings.fix_stages.len(), 1);
    assert_eq!(settings.fix_stages[0].fix, "blur");
    assert_eq!(settings.fix_stages[0].model_id, "nafnet_gopro_deblur");
    assert_eq!(settings.step_stages.len(), 1);
    assert_eq!(settings.step_stages[0].step, "grain");
    assert_eq!(settings.recipe_pins, vec!["r074-film-scan"]);
    assert_eq!(
        settings.recipe_recent,
        vec!["r074-archive-video", "r074-film-scan"]
    );
    assert!(
        settings.suggestions
            && settings.photo_recover
            && settings.photo_flash
            && settings.live_video
            && settings.expand
            && settings.labs_v081_defaults_adopted
    );
    assert!(
        !settings.auto_recipe_on_open
            && !settings.hardware_video_encode
            && !settings.hardware_video_decode
    );

    assert_eq!(recipes.len(), 2);
    let film = recipes.iter().find(|r| r.id == "r074-film-scan").unwrap();
    assert_eq!(
        (
            film.name.as_str(),
            film.precision.as_str(),
            film.content.as_str(),
            film.output_format.as_str()
        ),
        ("35mm Film Scan", "auto", "film", "dng")
    );
    let target = film.target_size.as_ref().expect("target_size preserved");
    assert_eq!(
        (target.kind.as_str(), target.pixels, target.ppi),
        ("long_edge", 4096, Some(300))
    );
    assert_eq!(film.step_stages.len(), 1);
    assert_eq!(film.step_stages[0].step, "grain");
    let archive = recipes
        .iter()
        .find(|r| r.id == "r074-archive-video")
        .unwrap();
    assert_eq!(
        (
            archive.name.as_str(),
            archive.video_container.as_str(),
            archive.video_codec.as_str(),
            archive.video_hdr_mode.as_str()
        ),
        ("Archive Video Master", "mkv", "ffv1", "preserve")
    );

    // Save + reload round-trip preserves everything.
    crate::settings::save(&paths, &settings, &recipes).unwrap();
    let (reloaded_settings, reloaded_recipes, _) = crate::settings::load_at_start(&paths);
    assert_eq!(reloaded_settings.precision, "auto");
    assert_eq!(reloaded_settings.content, "film");
    assert_eq!(reloaded_settings.output_format, "dng");
    assert_eq!(reloaded_settings.step_stages, settings.step_stages);
    assert_eq!(reloaded_recipes.len(), 2);
}

#[derive(Debug, PartialEq, Eq, PartialOrd, Ord)]
struct ColumnInfo {
    name: String,
    col_type: String,
    notnull: i64,
    dflt_value: Option<String>,
    pk: i64,
}

#[derive(Debug, PartialEq, Eq, PartialOrd, Ord)]
struct IndexInfo {
    name: String,
    unique: i64,
    origin: String,
    partial: i64,
    columns: Vec<(Option<String>, i64, String)>,
}

#[derive(Debug, PartialEq, Eq)]
struct TableSchema {
    columns: std::collections::BTreeSet<ColumnInfo>,
    indexes: std::collections::BTreeSet<IndexInfo>,
}

fn database_schema(db: &Database) -> std::collections::BTreeMap<String, TableSchema> {
    let tables: Vec<String> = db
        .connection
        .prepare(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name",
        )
        .unwrap()
        .query_map([], |row| row.get(0))
        .unwrap()
        .map(Result::unwrap)
        .collect();

    let mut schema = std::collections::BTreeMap::new();
    for table in tables {
        let escaped_table = table.replace('\'', "''");
        let columns: std::collections::BTreeSet<ColumnInfo> = db
            .connection
            .prepare(&format!(
                "SELECT name, type, \"notnull\", dflt_value, pk FROM pragma_table_info('{escaped_table}')"
            ))
            .unwrap()
            .query_map([], |row| {
                Ok(ColumnInfo {
                    name: row.get(0)?,
                    col_type: row.get(1)?,
                    notnull: row.get(2)?,
                    dflt_value: row.get(3)?,
                    pk: row.get(4)?,
                })
            })
            .unwrap()
            .map(Result::unwrap)
            .collect();

        let index_rows: Vec<(String, i64, String, i64)> = db
            .connection
            .prepare(&format!(
                "SELECT name, \"unique\", origin, partial FROM pragma_index_list('{escaped_table}')"
            ))
            .unwrap()
            .query_map([], |row| {
                Ok((row.get(0)?, row.get(1)?, row.get(2)?, row.get(3)?))
            })
            .unwrap()
            .map(Result::unwrap)
            .collect();

        let mut indexes = std::collections::BTreeSet::new();
        for (name, unique, origin, partial) in index_rows {
            let escaped_index = name.replace('\'', "''");
            let index_columns: Vec<(Option<String>, i64, String)> = db
                .connection
                .prepare(&format!(
                    "SELECT name, desc, coll FROM pragma_index_xinfo('{escaped_index}') WHERE key = 1 ORDER BY seqno"
                ))
                .unwrap()
                .query_map([], |row| Ok((row.get(0)?, row.get(1)?, row.get(2)?)))
                .unwrap()
                .map(Result::unwrap)
                .collect();
            indexes.insert(IndexInfo {
                name,
                unique,
                origin,
                partial,
                columns: index_columns,
            });
        }

        schema.insert(table, TableSchema { columns, indexes });
    }
    schema
}

fn table_row_counts(
    db: &Database,
    tables: impl IntoIterator<Item = String>,
) -> std::collections::BTreeMap<String, i64> {
    tables
        .into_iter()
        .map(|table| {
            let quoted = table.replace('"', "\"\"");
            let count: i64 = db
                .connection
                .query_row(&format!("SELECT COUNT(*) FROM \"{quoted}\""), [], |row| {
                    row.get(0)
                })
                .unwrap();
            (table, count)
        })
        .collect()
}

#[test]
fn a_migrated_database_has_the_same_schema_as_a_fresh_one() {
    let temp = tempfile::tempdir().unwrap();
    let fresh = Database::open(&temp.path().join("fresh.db")).unwrap();
    let fresh_schema = database_schema(&fresh);
    assert!(!fresh_schema.is_empty(), "fresh database must have tables");

    for release in ["v0.6.4", "v0.7.4"] {
        let fixture = upgrade_fixture_dir(release);
        let migrated_path = temp.path().join(format!("{release}-queue.db"));
        std::fs::copy(fixture.join("queue.db"), &migrated_path).unwrap();

        let (migrated, set_aside) = Database::open_or_set_aside(&migrated_path).unwrap();
        assert!(
            set_aside.is_none(),
            "{release} database was unexpectedly set aside as corrupt"
        );

        let migrated_schema = database_schema(&migrated);
        let fresh_tables: std::collections::BTreeSet<&String> = fresh_schema.keys().collect();
        let migrated_tables: std::collections::BTreeSet<&String> = migrated_schema.keys().collect();
        assert_eq!(
            migrated_tables, fresh_tables,
            "{release} migrated table list differs from fresh database"
        );
        for (table, expected) in &fresh_schema {
            let actual = &migrated_schema[table];
            assert_eq!(
                actual.columns, expected.columns,
                "{release} migrated columns for table `{table}` differ from fresh database"
            );
            assert_eq!(
                actual.indexes, expected.indexes,
                "{release} migrated indexes for table `{table}` differ from fresh database"
            );
        }

        let first_open_counts = table_row_counts(&migrated, fresh_schema.keys().cloned());
        drop(migrated);

        // Re-opening the migrated database must be idempotent for both row counts and schema.
        let (reopened, second_aside) = Database::open_or_set_aside(&migrated_path).unwrap();
        assert!(
            second_aside.is_none(),
            "{release} database was unexpectedly set aside on second open"
        );
        let second_open_counts = table_row_counts(&reopened, fresh_schema.keys().cloned());
        assert_eq!(
            second_open_counts, first_open_counts,
            "{release} table row counts changed on second open"
        );
        let reopened_schema = database_schema(&reopened);
        assert_eq!(
            reopened_schema, fresh_schema,
            "{release} schema changed on second open"
        );
    }
}
