use super::*;
use crate::{
    trash::TrashOutcome,
    types::{TrashAllResult, TrashCode, TrashResult},
};

fn completed_output_setup(
    dir: &Path,
    job_id: &str,
    media_id: &str,
    out_name: &str,
    content: &[u8],
) -> (AppState, PathBuf) {
    let root = fs::canonicalize(dir).unwrap();
    let state = AppState::from_paths(AppPaths::under(&root.join("app"))).unwrap();
    let out_file = root.join(out_name);
    fs::write(&out_file, content).unwrap();
    let out_str = out_file.to_string_lossy().into_owned();
    let db = lock(&state.database).unwrap();
    db.insert_media(media_id, "/in/orig.png", "orig.png", "image")
        .unwrap();
    db.insert_job(job_id, media_id, r#"{"type":"job_request","data":{}}"#)
        .unwrap();
    db.finish_job(job_id, "completed", &out_str, "").unwrap();
    drop(db);
    (state, out_file)
}

#[test]
fn c26_unrecorded_job_id_is_refused() {
    let dir = tempfile::tempdir().unwrap();
    let (state, out_file) = completed_output_setup(dir.path(), "j1", "m1", "out.png", b"real");
    let mut called = false;
    let err = trash_result_with(&state, "no-such-job", |_| {
        called = true;
        TrashOutcome::Moved
    })
    .unwrap_err();
    assert!(!called);
    assert!(err.to_string().contains("not authorized"), "{err}");
    assert_eq!(fs::read(&out_file).unwrap(), b"real");
}

#[cfg(unix)]
#[test]
fn c26_symlink_output_is_refused_and_target_stays_untouched() {
    let dir = tempfile::tempdir().unwrap();
    let root = fs::canonicalize(dir.path()).unwrap();
    let state = AppState::from_paths(AppPaths::under(&root.join("app"))).unwrap();
    let secret = root.join("secret.png");
    fs::write(&secret, b"secret-bytes").unwrap();
    let link = root.join("out_link.png");
    std::os::unix::fs::symlink(&secret, &link).unwrap();
    let link_str = link.to_string_lossy().into_owned();
    {
        let db = lock(&state.database).unwrap();
        db.insert_media("m1", "/in/orig.png", "orig.png", "image")
            .unwrap();
        db.insert_job("j1", "m1", r#"{"type":"job_request","data":{}}"#)
            .unwrap();
        db.finish_job("j1", "completed", &link_str, "").unwrap();
    }
    let mut called = false;
    let err = trash_result_with(&state, "j1", |_| {
        called = true;
        TrashOutcome::Moved
    })
    .unwrap_err();
    assert!(!called, "trash helper must never be called for a symlink");
    assert!(err.to_string().contains("not authorized"), "{err}");
    assert_eq!(fs::read(&secret).unwrap(), b"secret-bytes");
    assert!(fs::symlink_metadata(&link)
        .unwrap()
        .file_type()
        .is_symlink());
}

#[test]
fn c26_missing_file_returns_missing_and_deletes_nothing() {
    let dir = tempfile::tempdir().unwrap();
    let (state, out_file) = completed_output_setup(dir.path(), "j1", "m1", "out.png", b"data");
    let sibling = out_file.parent().unwrap().join("sibling.png");
    fs::write(&sibling, b"keep-sibling").unwrap();
    fs::remove_file(&out_file).unwrap();

    let mut called = false;
    let res = trash_result_with(&state, "j1", |_| {
        called = true;
        TrashOutcome::Moved
    })
    .unwrap();
    assert_eq!(
        res,
        TrashResult {
            code: TrashCode::Missing
        }
    );
    assert!(!called);
    assert_eq!(fs::read(&sibling).unwrap(), b"keep-sibling");
    // Row stays visible so UI can offer Remove from list (hide_result).
    let listed = lock(&state.database)
        .unwrap()
        .list_media_results("m1", 20, None)
        .unwrap();
    assert_eq!(listed.results.len(), 1);
}

#[test]
fn c26_result_also_in_inputs_returns_blocked() {
    let dir = tempfile::tempdir().unwrap();
    let (state, out_file) = completed_output_setup(dir.path(), "j1", "m1", "out.png", b"keep-me");
    let out_str = out_file.to_string_lossy().into_owned();
    let (_new_id, _) = add_result_as_input(&state, &out_str).unwrap();

    let mut called = false;
    let res = trash_result_with(&state, "j1", |_| {
        called = true;
        TrashOutcome::Moved
    })
    .unwrap();
    assert_eq!(
        res,
        TrashResult {
            code: TrashCode::Blocked
        }
    );
    assert!(!called);
    assert_eq!(fs::read(&out_file).unwrap(), b"keep-me");
}

#[test]
fn c26_result_used_by_queued_or_chained_job_returns_blocked() {
    let dir = tempfile::tempdir().unwrap();
    let (state, out_file) = completed_output_setup(dir.path(), "j_edit", "m1", "edit.png", b"edit");
    let out_str = out_file.to_string_lossy().into_owned();
    {
        let db = lock(&state.database).unwrap();
        let req = serde_json::json!({
            "type": "job_request",
            "data": {
                "job_id": "j_chain",
                "image_path": out_str,
                "output_path": out_file.with_file_name("final.png").to_string_lossy(),
            }
        })
        .to_string();
        db.admit_jobs(|_| {
            Ok(vec![crate::database::NewJob {
                id: "j_chain".into(),
                media_id: "m1".into(),
                request_json: req,
                ui_json: String::new(),
                chained_from: Some("j_edit".into()),
            }])
        })
        .unwrap();
    }

    let mut called = false;
    let res = trash_result_with(&state, "j_edit", |_| {
        called = true;
        TrashOutcome::Moved
    })
    .unwrap();
    assert_eq!(
        res,
        TrashResult {
            code: TrashCode::Blocked
        }
    );
    assert!(!called);
    assert_eq!(fs::read(&out_file).unwrap(), b"edit");
}

#[test]
fn c26_failed_trash_leaves_file_byte_identical_and_row_visible() {
    let dir = tempfile::tempdir().unwrap();
    let payload = b"\x89PNG\r\n\x1a\nexact-payload-bytes-0123456789";
    let (state, out_file) = completed_output_setup(dir.path(), "j1", "m1", "out.png", payload);

    let no_trash = trash_result_with(&state, "j1", |_| TrashOutcome::NoTrash).unwrap();
    assert_eq!(
        no_trash,
        TrashResult {
            code: TrashCode::NoTrash
        }
    );
    assert_eq!(fs::read(&out_file).unwrap(), payload);

    let in_use = trash_result_with(&state, "j1", |_| TrashOutcome::InUse).unwrap();
    assert_eq!(
        in_use,
        TrashResult {
            code: TrashCode::InUse
        }
    );
    assert_eq!(fs::read(&out_file).unwrap(), payload);

    let err =
        trash_result_with(&state, "j1", |_| TrashOutcome::Failed("disk busy".into())).unwrap_err();
    assert!(err.to_string().contains("disk busy"), "{err}");
    assert_eq!(fs::read(&out_file).unwrap(), payload);

    let listed = lock(&state.database)
        .unwrap()
        .list_media_results("m1", 20, None)
        .unwrap();
    assert_eq!(listed.results.len(), 1);
    assert_eq!(listed.results[0].job_id, "j1");
}

#[test]
fn c26_hide_result_hides_only_that_single_row() {
    let dir = tempfile::tempdir().unwrap();
    let (state, out1) = completed_output_setup(dir.path(), "j1", "m1", "out1.png", b"one");
    let out2 = out1.with_file_name("out2.png");
    fs::write(&out2, b"two").unwrap();
    {
        let db = lock(&state.database).unwrap();
        db.insert_job("j2", "m1", r#"{"type":"job_request","data":{}}"#)
            .unwrap();
        db.finish_job("j2", "completed", out2.to_str().unwrap(), "")
            .unwrap();
    }

    hide_result_checked(&state, "j1").unwrap();

    // Neither file on disk was touched.
    assert_eq!(fs::read(&out1).unwrap(), b"one");
    assert_eq!(fs::read(&out2).unwrap(), b"two");
    // Only j1 was hidden; j2 stays listed.
    let listed = lock(&state.database)
        .unwrap()
        .list_media_results("m1", 20, None)
        .unwrap();
    assert_eq!(listed.results.len(), 1);
    assert_eq!(listed.results[0].job_id, "j2");
}

#[test]
fn c26_trash_all_results_moves_eligible_and_counts_stayed() {
    let dir = tempfile::tempdir().unwrap();
    let (state, out1) = completed_output_setup(dir.path(), "j1", "m1", "out1.png", b"one");
    let out2 = out1.with_file_name("out2.png");
    let out3 = out1.with_file_name("out3.png");
    fs::write(&out2, b"two").unwrap();
    fs::write(&out3, b"three").unwrap();
    {
        let db = lock(&state.database).unwrap();
        db.insert_job("j2", "m1", r#"{"type":"job_request","data":{}}"#)
            .unwrap();
        db.finish_job("j2", "completed", out2.to_str().unwrap(), "")
            .unwrap();
        db.insert_job("j3", "m1", r#"{"type":"job_request","data":{}}"#)
            .unwrap();
        db.finish_job("j3", "completed", out3.to_str().unwrap(), "")
            .unwrap();
    }
    // Put out3 in Inputs so it is blocked.
    add_result_as_input(&state, out3.to_str().unwrap()).unwrap();

    let summary =
        trash_all_results_with(&state, &["j1".into(), "j2".into(), "j3".into()], |path| {
            if path == out1 {
                fs::remove_file(path).unwrap();
                TrashOutcome::Moved
            } else {
                TrashOutcome::NoTrash
            }
        })
        .unwrap();
    assert_eq!(
        summary,
        TrashAllResult {
            moved: 1,
            deleted: 0,
            stayed: 1
        }
    );
    assert!(!out1.exists());
    assert_eq!(fs::read(&out2).unwrap(), b"two");
    assert_eq!(fs::read(&out3).unwrap(), b"three");
}

#[test]
fn c26_image_sequence_folder_moves_as_one_item() {
    let dir = tempfile::tempdir().unwrap();
    let root = fs::canonicalize(dir.path()).unwrap();
    let state = AppState::from_paths(AppPaths::under(&root.join("app"))).unwrap();
    let seq_dir = root.join("clip_4x.frames");
    fs::create_dir(&seq_dir).unwrap();
    fs::write(seq_dir.join("frame_000001.png"), b"frame-1").unwrap();
    let seq_str = seq_dir.to_string_lossy().into_owned();
    {
        let db = lock(&state.database).unwrap();
        db.insert_media("m1", "/in/clip.mp4", "clip.mp4", "video")
            .unwrap();
        db.insert_job("j1", "m1", r#"{"type":"video_job_request","data":{}}"#)
            .unwrap();
        db.finish_job("j1", "completed", &seq_str, "").unwrap();
    }

    let mut trashed_path = None;
    let res = trash_result_with(&state, "j1", |path| {
        trashed_path = Some(path.to_path_buf());
        fs::remove_dir_all(path).unwrap();
        TrashOutcome::Moved
    })
    .unwrap();
    assert_eq!(
        res,
        TrashResult {
            code: TrashCode::Moved
        }
    );
    assert_eq!(trashed_path.as_deref(), Some(seq_dir.as_path()));
    assert!(!seq_dir.exists());
    let listed = lock(&state.database)
        .unwrap()
        .list_media_results("m1", 20, None)
        .unwrap();
    assert!(listed.results.is_empty());
}

#[test]
fn c26_trash_result_clears_compare_pick_and_viewer_state() {
    let dir = tempfile::tempdir().unwrap();
    let (state, out_file) = completed_output_setup(dir.path(), "j1", "m1", "out.png", b"img");
    let out_str = out_file.to_string_lossy().into_owned();
    {
        let db = lock(&state.database).unwrap();
        let mut runtime = lock(&state.runtime).unwrap();
        let reqs = crate::compare::plan(
            &db,
            &mut runtime.compare,
            &[crate::compare::ComparePick::Output {
                media_id: "m1".into(),
                job_id: "j1".into(),
            }],
        )
        .unwrap();
        assert_eq!(reqs.len(), 1);
        runtime.last_output_path = out_str.clone();
        runtime.result_preview_data_url = "asset://localhost/fake.jpg".into();
        runtime.comparison_output_path = out_str.clone();
        runtime.comparison_pair.showing.target_id = "j1".into();
    }

    let res = trash_result_with(&state, "j1", |path| {
        fs::remove_file(path).unwrap();
        TrashOutcome::Moved
    })
    .unwrap();
    assert_eq!(
        res,
        TrashResult {
            code: TrashCode::Moved
        }
    );

    let runtime = lock(&state.runtime).unwrap();
    assert_eq!(
        runtime.compare.slots[0].status,
        crate::compare::CompareStatus::Missing
    );
    assert!(runtime.last_output_path.is_empty());
    assert!(runtime.result_preview_data_url.is_empty());
    assert!(runtime.comparison_output_path.is_empty());
    assert!(runtime.comparison_pair.showing.target_id.is_empty());
}

#[test]
fn c26_trash_all_results_refuses_while_a_job_is_running() {
    let dir = tempfile::tempdir().unwrap();
    let (state, out_file) = completed_output_setup(dir.path(), "j1", "m1", "out.png", b"keep");
    {
        let db = lock(&state.database).unwrap();
        db.insert_job("j_run", "m1", r#"{"type":"job_request","data":{}}"#)
            .unwrap();
        db.set_job_status("j_run", "running").unwrap();
    }
    let mut called = false;
    let err = trash_all_results_with(&state, &["j1".into()], |_| {
        called = true;
        TrashOutcome::Moved
    })
    .unwrap_err();
    assert!(!called);
    assert!(err.to_string().contains("running"), "{err}");
    assert_eq!(fs::read(&out_file).unwrap(), b"keep");
}

#[test]
fn c26_trash_result_json_contract_uses_snake_case_codes() {
    for (code, expected) in [
        (TrashCode::Moved, "moved"),
        (TrashCode::Deleted, "deleted"),
        (TrashCode::Missing, "missing"),
        (TrashCode::NoTrash, "no_trash"),
        (TrashCode::InUse, "in_use"),
        (TrashCode::Blocked, "blocked"),
    ] {
        let json = serde_json::to_value(TrashResult { code }).unwrap();
        assert_eq!(json, serde_json::json!({ "code": expected }));
    }
    let all = serde_json::to_value(TrashAllResult {
        moved: 3,
        deleted: 1,
        stayed: 2,
    })
    .unwrap();
    assert_eq!(
        all,
        serde_json::json!({ "moved": 3, "deleted": 1, "stayed": 2 })
    );
}

#[test]
fn c26_trash_all_results_skips_video_section_clips() {
    let dir = tempfile::tempdir().unwrap();
    let root = fs::canonicalize(dir.path()).unwrap();
    let state = AppState::from_paths(AppPaths::under(&root.join("app"))).unwrap();
    let normal_out = root.join("clip_4x.mp4");
    let section_out = root.join("clip_section.mp4");
    fs::write(&normal_out, b"normal-video").unwrap();
    fs::write(&section_out, b"section-preview-clip").unwrap();
    {
        let db = lock(&state.database).unwrap();
        db.insert_media("v1", "/in/clip.mp4", "clip.mp4", "video")
            .unwrap();
        db.insert_job(
            "j_normal",
            "v1",
            r#"{"type":"video_job_request","data":{}}"#,
        )
        .unwrap();
        db.finish_job("j_normal", "completed", normal_out.to_str().unwrap(), "")
            .unwrap();
        db.insert_job(
            "j_section",
            "v1",
            r#"{"type":"video_job_request","data":{"start_frame":0,"end_frame":30}}"#,
        )
        .unwrap();
        db.finish_job("j_section", "completed", section_out.to_str().unwrap(), "")
            .unwrap();
    }

    let mut trashed = Vec::new();
    let summary =
        trash_all_results_with(&state, &["j_normal".into(), "j_section".into()], |path| {
            trashed.push(path.to_path_buf());
            fs::remove_file(path).unwrap();
            TrashOutcome::Moved
        })
        .unwrap();

    assert_eq!(
        summary,
        TrashAllResult {
            moved: 1,
            deleted: 0,
            stayed: 0
        }
    );
    assert_eq!(trashed, vec![normal_out.clone()]);
    assert!(!normal_out.exists());
    assert_eq!(fs::read(&section_out).unwrap(), b"section-preview-clip");
}

#[test]
fn c26_trash_all_results_moves_only_requested_job_ids_with_authorization() {
    let dir = tempfile::tempdir().unwrap();
    let (state, out1) = completed_output_setup(dir.path(), "j1", "m1", "out1.png", b"one");
    let out2 = out1.with_file_name("out2.png");
    fs::write(&out2, b"two").unwrap();
    {
        let db = lock(&state.database).unwrap();
        db.insert_job("j2", "m1", r#"{"type":"job_request","data":{}}"#)
            .unwrap();
        db.finish_job("j2", "completed", out2.to_str().unwrap(), "")
            .unwrap();
    }

    let mut trashed = Vec::new();
    let summary = trash_all_results_with(
        &state,
        &["j1".into(), "j1".into(), "no-such-job".into()],
        |path| {
            trashed.push(path.to_path_buf());
            fs::remove_file(path).unwrap();
            TrashOutcome::Moved
        },
    )
    .unwrap();

    assert_eq!(
        summary,
        TrashAllResult {
            moved: 1,
            deleted: 0,
            stayed: 0
        }
    );
    assert_eq!(trashed, vec![out1.clone()]);
    assert!(!out1.exists());
    assert_eq!(fs::read(&out2).unwrap(), b"two");
    let listed = lock(&state.database)
        .unwrap()
        .list_media_results("m1", 20, None)
        .unwrap();
    assert_eq!(listed.results.len(), 1);
    assert_eq!(listed.results[0].job_id, "j2");
}

#[test]
fn c26_trash_all_results_batches_eligible_paths_into_one_call() {
    let dir = tempfile::tempdir().unwrap();
    let (state, out1) = completed_output_setup(dir.path(), "j1", "m1", "out1.png", b"one");
    let out2 = out1.with_file_name("out2.png");
    let out3 = out1.with_file_name("out3.png");
    fs::write(&out2, b"two").unwrap();
    fs::write(&out3, b"three").unwrap();
    {
        let db = lock(&state.database).unwrap();
        db.insert_job("j2", "m1", r#"{"type":"job_request","data":{}}"#)
            .unwrap();
        db.finish_job("j2", "completed", out2.to_str().unwrap(), "")
            .unwrap();
        db.insert_job("j3", "m1", r#"{"type":"job_request","data":{}}"#)
            .unwrap();
        db.finish_job("j3", "completed", out3.to_str().unwrap(), "")
            .unwrap();
    }
    // Block out3 so only out1 and out2 are eligible.
    add_result_as_input(&state, out3.to_str().unwrap()).unwrap();

    let mut batch_calls = 0usize;
    let mut received: Vec<PathBuf> = Vec::new();
    let summary =
        trash_all_results_with_batch(&state, &["j1".into(), "j2".into(), "j3".into()], |paths| {
            batch_calls += 1;
            received = paths.iter().map(|p| p.to_path_buf()).collect();
            for p in paths {
                fs::remove_file(p).unwrap();
            }
            vec![TrashOutcome::Moved; paths.len()]
        })
        .unwrap();

    assert_eq!(batch_calls, 1);
    assert_eq!(received.len(), 2);
    assert!(received.contains(&out1) && received.contains(&out2));
    assert_eq!(summary.moved, 2);
    assert_eq!(summary.stayed, 0);
}

#[test]
fn c26_trash_result_and_batch_report_permanent_deletion_separately_from_moved() {
    let dir = tempfile::tempdir().unwrap();
    let (state, out1) = completed_output_setup(dir.path(), "j1", "m1", "out1.png", b"one");
    let out2 = out1.with_file_name("out2.png");
    let out3 = out1.with_file_name("out3.png");
    fs::write(&out2, b"two").unwrap();
    fs::write(&out3, b"three").unwrap();
    {
        let db = lock(&state.database).unwrap();
        db.insert_job("j2", "m1", r#"{"type":"job_request","data":{}}"#)
            .unwrap();
        db.finish_job("j2", "completed", out2.to_str().unwrap(), "")
            .unwrap();
        db.insert_job("j3", "m1", r#"{"type":"job_request","data":{}}"#)
            .unwrap();
        db.finish_job("j3", "completed", out3.to_str().unwrap(), "")
            .unwrap();
    }

    let single = trash_result_with(&state, "j1", |path| {
        fs::remove_file(path).unwrap();
        TrashOutcome::Deleted
    })
    .unwrap();
    assert_eq!(
        single,
        TrashResult {
            code: TrashCode::Deleted
        }
    );
    assert_eq!(
        serde_json::to_value(&single).unwrap(),
        serde_json::json!({ "code": "deleted" })
    );

    let batch = trash_all_results_with_batch(&state, &["j2".into(), "j3".into()], |paths| {
        paths
            .iter()
            .map(|path| {
                if *path == out2 {
                    fs::remove_file(path).unwrap();
                    TrashOutcome::Moved
                } else {
                    fs::remove_file(path).unwrap();
                    TrashOutcome::Deleted
                }
            })
            .collect()
    })
    .unwrap();
    assert_eq!(
        batch,
        TrashAllResult {
            moved: 1,
            deleted: 1,
            stayed: 0
        }
    );
    let listed = lock(&state.database)
        .unwrap()
        .list_media_results("m1", 20, None)
        .unwrap();
    assert!(listed.results.is_empty());
}
