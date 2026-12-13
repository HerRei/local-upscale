use super::*;
use std::io::Write;

pub(super) fn save_to(state: &AppState, mode: &str, folder: &Path, pattern: &str) {
    let mut settings = serde_json::to_value(lock(&state.settings).unwrap().clone()).unwrap();
    settings["output_location"] = json!(mode);
    settings["output_directory"] = json!(folder);
    settings["output_name_pattern"] = json!(pattern);
    save_settings_checked(state, serde_json::from_value(settings).unwrap()).unwrap();
}

fn add_photo(state: &AppState, id: &str, path: &Path, width: u32, height: u32) {
    fs::create_dir_all(path.parent().unwrap()).unwrap();
    fs::write(path, id.as_bytes()).unwrap();
    state.grants.grant_media_file(path);
    let path = path.canonicalize().unwrap();
    let path = path.to_str().unwrap();
    let database = lock(&state.database).unwrap();
    database.insert_media(id, path, id, "image").unwrap();
    database
        .update_media_probe(
            path, "image", width, height, 1, 0.0, 0.0, "", "", "", false, "",
        )
        .unwrap();
}

fn batch(ids: &[&str], folder: &Path) -> StartBatchInput {
    StartBatchInput {
        media_ids: ids.iter().map(|id| (*id).into()).collect(),
        batch_mode: ids.len() > 1,
        output_directory: folder.to_string_lossy().into_owned(),
        ..estimate_input(4)
    }
}

fn queued_paths(state: &AppState) -> Vec<(String, PathBuf)> {
    let db = lock(&state.database).unwrap();
    db.queued_job_window(30)
        .unwrap()
        .into_iter()
        .map(|job| {
            let path = db.requested_output(&job.id).unwrap().unwrap();
            (job.id, PathBuf::from(path))
        })
        .collect()
}

fn write_results(state: &AppState, jobs: &[(String, PathBuf)]) {
    for (id, path) in jobs {
        let mut request = lock(&state.database)
            .unwrap()
            .job_request(id)
            .unwrap()
            .unwrap();
        let mut cancellation = crate::cancellation::Cancellation::default();
        cancellation.prepare(id, &mut request).unwrap();
        fs::OpenOptions::new()
            .create_new(true)
            .write(true)
            .open(path)
            .unwrap()
            .write_all(b"result")
            .unwrap();
        cancellation.finish().unwrap();
        lock(&state.database)
            .unwrap()
            .finish_job(id, "completed", path.to_str().unwrap(), "")
            .unwrap();
    }
}

#[test]
fn each_photo_uses_its_own_folder_and_a_format_round_trip_preserves_every_original() {
    let (temp, state) = estimate_state();
    let root = temp.path().canonicalize().unwrap();
    let default = &state.paths.default_output;
    let first = root.join("card-a/Photo.PNG");
    let second = root.join("card-a/photo_1.png");
    let third = root.join("card-b/photo.png");
    let fourth = root.join("card-c/photo.png");
    let photos = [
        ("first", &first),
        ("second", &second),
        ("third", &third),
        ("fourth", &fourth),
    ];
    for (id, path) in photos {
        add_photo(&state, id, path, 32, 32);
    }
    save_to(&state, "beside", default, "{name}");
    start_jobs_checked(
        &state,
        batch(&["first", "second", "third", "fourth"], default),
    )
    .unwrap();
    let jobs = queued_paths(&state);
    assert_eq!(jobs[0].1, root.join("card-a/Photo_2.png"));
    assert_eq!(jobs[1].1, root.join("card-a/photo_1_1.png"));
    assert_eq!(jobs[2].1, root.join("card-b/photo_1.png"));
    assert_eq!(jobs[3].1, root.join("card-c/photo_1.png"));
    write_results(&state, &jobs);
    for (id, path) in photos {
        assert_eq!(fs::read(path).unwrap(), id.as_bytes());
        assert!(state
            .grants
            .check_output_folder(path.parent().unwrap())
            .is_err());
    }
}

#[cfg(unix)]
#[test]
fn a_read_only_source_uses_the_stored_folder_and_its_neighbors_can_finish() {
    use std::os::unix::fs::PermissionsExt;
    let (temp, state) = estimate_state();
    let root = temp.path().canonicalize().unwrap();
    let fallback = root.join("saved");
    state.grants.grant_output_folder(&fallback);
    let left = root.join("left/left.png");
    let locked = root.join("locked/locked.png");
    let right = root.join("right/right.png");
    for (id, path) in [("left", &left), ("locked", &locked), ("right", &right)] {
        add_photo(&state, id, path, 32, 32);
    }
    save_to(&state, "beside", &fallback, "");
    let locked_folder = locked.parent().unwrap();
    fs::set_permissions(locked_folder, fs::Permissions::from_mode(0o555)).unwrap();
    let started = start_jobs_checked(&state, batch(&["left", "locked", "right"], &fallback));
    fs::set_permissions(locked_folder, fs::Permissions::from_mode(0o755)).unwrap();
    started.unwrap();
    let jobs = queued_paths(&state);
    assert_eq!(jobs[0].1.parent(), left.parent());
    assert_eq!(jobs[1].1.parent(), Some(fallback.as_path()));
    assert_eq!(jobs[2].1.parent(), right.parent());
    let snapshot = serde_json::to_value(state.snapshot().unwrap()).unwrap();
    assert_eq!(
        snapshot["runtime"]["output_fallbacks"][0]["message"],
        format!(
            "1 photo can't be saved next to its original, so it goes to {}.",
            fallback.display()
        )
    );
    write_results(&state, &jobs);
    assert_eq!(
        state
            .snapshot()
            .unwrap()
            .runtime
            .queue_summary
            .unwrap()
            .done,
        3
    );
    assert_eq!(fs::read(locked).unwrap(), b"locked");
}

#[test]
fn fresh_and_older_settings_keep_folder_semantics_and_modes_round_trip_with_the_folder() {
    let temp = tempfile::tempdir().unwrap();
    let paths = AppPaths::under(temp.path());
    let state = AppState::from_paths(paths.clone()).unwrap();
    let fresh = lock(&state.settings).unwrap().clone();
    assert_eq!(Path::new(&fresh.output_directory), paths.default_output);
    let state = AppState::from_paths(paths.clone()).unwrap();
    let saved = temp.path().join("old-folder");
    state.grants.grant_output_folder(&saved);
    let mut legacy = serde_json::to_value(fresh).unwrap();
    legacy.as_object_mut().unwrap().remove("output_location");
    legacy["output_directory"] = json!(saved);
    save_settings_checked(&state, serde_json::from_value(legacy).unwrap()).unwrap();
    let reloaded = AppState::from_paths(paths.clone()).unwrap();
    assert_eq!(
        Path::new(&lock(&reloaded.settings).unwrap().output_directory),
        saved
    );
    assert!(
        serde_json::to_value(lock(&reloaded.settings).unwrap().clone()).unwrap()["output_location"]
            .is_null()
    );
    for mode in ["folder", "beside", "ask"] {
        save_to(&state, mode, &saved, "");
        let reopened = AppState::from_paths(paths.clone()).unwrap();
        let settings = serde_json::to_value(lock(&reopened.settings).unwrap().clone()).unwrap();
        assert_eq!(settings["output_location"], mode);
        assert_eq!(settings["output_directory"], json!(saved));
    }
}

#[test]
fn disk_preflight_checks_the_second_destination_before_queuing_anything() {
    let (temp, state) = estimate_state();
    let root = temp.path().canonicalize().unwrap();
    let small = root.join("roomy/small.png");
    let large = root.join("second/large.png");
    add_photo(&state, "small", &small, 32, 32);
    add_photo(&state, "large", &large, 6000, 4000);
    let default = &state.paths.default_output;
    save_to(&state, "beside", default, "");
    crate::disk_room::set_test_volume(Some(crate::disk_room::Volume {
        free: 1_500_000_000,
        total: 50_000_000_000,
        system: false,
    }));
    let started = start_jobs_checked(&state, batch(&["small", "large"], default));
    crate::disk_room::set_test_volume(None);
    let error = started.unwrap_err().to_string();
    assert!(error.contains("Not enough free disk space"), "{error}");
    assert!(
        error.contains(large.parent().unwrap().to_str().unwrap()),
        "{error}"
    );
    assert!(queued_paths(&state).is_empty());
}

#[test]
fn folder_changes_apply_to_added_jobs_and_the_waiting_job_can_still_write() {
    let (temp, state) = estimate_state();
    let root = temp.path().canonicalize().unwrap();
    let old = root.join("old");
    let new = root.join("new");
    state.grants.grant_output_folder(&old);
    state.grants.grant_output_folder(&new);
    save_to(&state, "folder", &old, "");
    start_jobs_checked(&state, batch(&["a"], &old)).unwrap();
    let first = queued_paths(&state);
    save_to(&state, "folder", &new, "");
    assert!(state.grants.check_output_folder(&old).is_err());
    start_jobs_checked(&state, batch(&["b"], &new)).unwrap();
    let jobs = queued_paths(&state);
    assert_eq!(jobs[0], first[0]);
    assert_eq!(jobs[1].1.parent(), Some(new.as_path()));
    let snapshot = state.snapshot().unwrap();
    for (id, path) in &jobs {
        let job = snapshot.jobs.iter().find(|job| &job.id == id).unwrap();
        assert_eq!(job.planned_output_path.as_deref(), path.to_str());
    }
    write_results(&state, &jobs);
}

fn start_with_simulated_ask(
    state: &AppState,
    ids: &[&str],
    stored: &Path,
    picked: Option<&Path>,
) -> AppResult<()> {
    let mut input = serde_json::to_value(batch(ids, stored)).unwrap();
    if let Some(folder) = accept_output_pick(state, picked.map(Path::to_path_buf)) {
        input["ask_output_directory"] = json!(folder);
        input["output_directory"] = json!(folder);
    }
    start_jobs_checked(state, serde_json::from_value(input).unwrap())
}

#[test]
fn ask_cancellation_leaves_the_queue_and_settings_untouched() {
    let (_temp, state) = estimate_state();
    let stored = &state.paths.default_output;
    save_to(&state, "ask", stored, "");
    let before = fs::read(&state.paths.settings).unwrap();
    assert!(start_with_simulated_ask(&state, &["a"], stored, None).is_err());
    assert!(queued_paths(&state).is_empty());
    assert_eq!(fs::read(&state.paths.settings).unwrap(), before);
    assert!(!stored.exists());
}

#[test]
fn a_busy_ask_append_prefers_the_active_ask_run_choice_and_needs_no_picker() {
    let (temp, state) = estimate_state();
    let root = temp.path().canonicalize().unwrap();
    let picked = root.join("picked");
    let stored = root.join("stored");
    let latest = root.join("latest");
    let ignored = root.join("late-picker-response");
    for folder in [&stored, &latest] {
        state.grants.grant_output_folder(folder);
    }
    save_to(&state, "ask", &stored, "");
    start_with_simulated_ask(&state, &["a"], &stored, Some(&picked)).unwrap();
    let settings = lock(&state.settings).unwrap().clone();
    assert_eq!(Path::new(&settings.output_directory), picked);
    let first = queued_paths(&state);
    save_to(&state, "ask", &latest, "");
    let snapshot = serde_json::to_value(state.snapshot().unwrap()).unwrap();
    assert_eq!(
        snapshot["runtime"]["active_ask_output_directory"],
        json!(picked)
    );
    start_with_simulated_ask(&state, &["b"], &latest, None).unwrap();
    start_with_simulated_ask(&state, &["c"], &latest, Some(&ignored)).unwrap();
    let jobs = queued_paths(&state);
    assert_eq!(jobs[0], first[0]);
    assert_eq!(jobs[1].1.parent(), Some(picked.as_path()));
    assert_eq!(jobs[2].1.parent(), Some(picked.as_path()));
    assert!(!ignored.exists());
    write_results(&state, &jobs);
    let snapshot = serde_json::to_value(state.snapshot().unwrap()).unwrap();
    assert!(snapshot["runtime"]["active_ask_output_directory"].is_null());
}

#[test]
fn an_ask_append_to_an_ordinary_run_uses_the_stored_folder() {
    let (temp, state) = estimate_state();
    let stored = temp.path().canonicalize().unwrap().join("stored");
    state.grants.grant_output_folder(&stored);
    start_jobs_checked(&state, batch(&["a"], &state.paths.default_output)).unwrap();
    save_to(&state, "ask", &stored, "");
    start_with_simulated_ask(&state, &["b"], &stored, None).unwrap();
    assert_eq!(queued_paths(&state)[1].1.parent(), Some(stored.as_path()));
}

#[test]
fn edits_follow_beside_and_keep_their_captured_folder_when_it_changes() {
    let temp = tempfile::tempdir().unwrap();
    let root = temp.path().canonicalize().unwrap();
    let state = edit_batches::edit_state(&root);
    let captured = root.join("captured");
    let later = root.join("later");
    for folder in [&captured, &later] {
        state.grants.grant_output_folder(folder);
    }
    save_to(&state, "beside", &captured, "");
    let mut first = edit_batches::edit_input(&["a"]);
    first.output_directory = captured.to_str().unwrap().to_owned();
    start_edit_checked(&state, first).unwrap();
    let queued = queued_paths(&state);
    assert_eq!(queued[0].1.parent(), Some(root.as_path()));

    save_to(&state, "folder", &captured, "");
    let mut second = edit_batches::edit_input(&["b"]);
    second.output_directory = captured.to_str().unwrap().to_owned();
    start_edit_checked(&state, second).unwrap();
    let queued = queued_paths(&state);
    assert_eq!(queued[1].1.parent(), Some(captured.as_path()));
    save_to(&state, "folder", &later, "");
    assert_eq!(queued_paths(&state), queued);
    write_results(&state, &queued);
}

#[test]
fn an_automatic_open_without_its_own_folder_uses_the_stored_folder_in_ask_and_beside() {
    let (temp, state) = estimate_state();
    let root = temp.path().canonicalize().unwrap();
    let stored = root.join("saved");
    state.grants.grant_output_folder(&stored);
    for mode in ["ask", "beside"] {
        save_to(&state, mode, &stored, "");
        let source = temp.path().join(format!("opened-{mode}.png"));
        fs::write(&source, b"source").unwrap();
        let launch = crate::launch::LaunchIntent {
            files: vec![source.to_string_lossy().into_owned()],
            auto_start: true,
            ..Default::default()
        };
        let launch =
            crate::accept_launch_intent(&state, launch, &crate::launch::LaunchPolicy::default());
        let (probes, ids) = add_media_with_ids(&state, launch.files, false, false).unwrap();
        lock(&state.database)
            .unwrap()
            .update_media_probe(
                &probes[0], "image", 32, 32, 1, 0.0, 0.0, "", "", "", false, "",
            )
            .unwrap();
        let mut request = batch(&[&ids[0]], &root.join("irrelevant"));
        request.launch_ids = vec![launch.launch_id.unwrap()];
        start_jobs_checked(&state, request).unwrap();
        let jobs = queued_paths(&state);
        assert_eq!(jobs[0].1.parent(), Some(stored.as_path()));
        write_results(&state, &jobs);
    }
}

#[test]
fn folder_scan_excludes_recorded_results_and_only_offers_to_change_idle_folder_mode() {
    let (temp, state) = estimate_state();
    let root = temp.path().canonicalize().unwrap();
    let card = root.join("card");
    let original = card.join("boat.png");
    let unrelated = card.join("other_upscaled_4x.png");
    add_photo(&state, "boat", &original, 32, 32);
    fs::write(&unrelated, b"other app").unwrap();
    state.grants.grant_media_folder(&card);
    let folder = &state.paths.default_output;
    save_to(&state, "beside", folder, "");
    start_jobs_checked(&state, batch(&["boat"], folder)).unwrap();
    let jobs = queued_paths(&state);
    let scan = || scan_media_folder_details(&state, card.to_str().unwrap()).unwrap();
    let before = scan();
    assert_eq!(before.results_left_out, 0);
    assert!(before.output_directory.is_none());
    write_results(&state, &jobs);
    let after = scan();
    assert_eq!(after.results_left_out, 1);
    assert_eq!(
        after.paths,
        [&original, &unrelated].map(|path| path.to_string_lossy().into_owned())
    );
    assert!(after.output_directory.is_none());

    save_to(&state, "folder", folder, "");
    let ordinary = scan();
    assert_eq!(
        ordinary.output_directory,
        Some(card.join("LocalSR Results"))
    );
    assert_eq!(ordinary.results_left_out, 0);
    assert_eq!(ordinary.paths.len(), 3);
    start_jobs_checked(&state, batch(&["a"], folder)).unwrap();
    assert!(scan().output_directory.is_none());
}

#[test]
fn the_portable_default_substitutes_for_a_missing_folder_only_in_folder_mode() {
    use crate::types::OutputLocation;
    let temp = tempfile::tempdir().unwrap();
    let root = temp.path().canonicalize().unwrap();
    let paths = AppPaths::portable_under(&root);
    let missing = root.join("unplugged").join("results");
    let saved = UiSettings {
        output_directory: missing.to_str().unwrap().into(),
        ..Default::default()
    };
    crate::settings::save(&paths, &saved, &[]).unwrap();
    let state = AppState::from_paths(paths.clone()).unwrap();
    let mut current = lock(&state.settings).unwrap().clone();
    assert_eq!(Path::new(&current.output_directory), paths.default_output);
    current.output_location = Some(OutputLocation::Beside);
    save_settings_checked(&state, current).unwrap();
    assert_eq!(
        Path::new(&lock(&state.settings).unwrap().output_directory),
        missing
    );
    assert_eq!(
        Path::new(&crate::settings::load(&paths).0.output_directory),
        missing
    );
    for mode in ["beside", "ask"] {
        save_to(&state, mode, &missing, "");
        let reloaded = AppState::from_paths(paths.clone()).unwrap();
        assert_eq!(
            Path::new(&lock(&reloaded.settings).unwrap().output_directory),
            missing
        );
        assert!(reloaded.take_startup_notices().is_empty());
    }
}

#[cfg(unix)]
#[test]
fn beside_results_skip_links_and_unicode_twins_and_go_next_to_the_real_file() {
    use std::os::unix::fs::symlink;
    use unicode_normalization::UnicodeNormalization;
    let (temp, state) = estimate_state();
    let root = temp.path().canonicalize().unwrap();
    let default = &state.paths.default_output;
    let real = root.join("real");
    let elsewhere = root.join("elsewhere");
    let unicode = root.join("unicode");
    for folder in [&real, &elsewhere, &unicode] {
        fs::create_dir_all(folder).unwrap();
    }
    // A photo opened through a linked folder; links already hold its first two result names.
    symlink(&real, root.join("card")).unwrap();
    add_photo(&state, "through", &root.join("card/IMG.jpg"), 32, 32);
    fs::write(elsewhere.join("victim.txt"), b"victim").unwrap();
    symlink(elsewhere.join("victim.txt"), real.join("IMG.png")).unwrap();
    symlink(elsewhere.join("missing.png"), real.join("IMG_1.png")).unwrap();
    // A linked photo: its result belongs next to the file it points to.
    add_photo(&state, "target", &elsewhere.join("target.jpg"), 32, 32);
    symlink(elsewhere.join("target.jpg"), real.join("linked.jpg")).unwrap();
    state.grants.grant_media_file(&real.join("linked.jpg"));
    // Composed and decomposed spellings of one name.
    let composed = unicode.join("Caf\u{e9}.jpg");
    let decomposed = unicode.join("Caf\u{e9}.tif".nfd().collect::<String>());
    add_photo(&state, "composed", &composed, 32, 32);
    add_photo(&state, "decomposed", &decomposed, 32, 32);
    let older = unicode.join("\u{d1}.png".nfd().collect::<String>());
    fs::write(&older, b"older result").unwrap();
    add_photo(&state, "older", &unicode.join("\u{d1}.jpg"), 32, 32);
    let originals: Vec<(PathBuf, Vec<u8>)> = [
        elsewhere.join("victim.txt"),
        elsewhere.join("target.jpg"),
        real.join("IMG.jpg"),
        composed.clone(),
        decomposed.clone(),
        older.clone(),
    ]
    .into_iter()
    .map(|path| {
        let bytes = fs::read(&path).unwrap();
        (path, bytes)
    })
    .collect();

    save_to(&state, "beside", default, "{name}");
    start_jobs_checked(
        &state,
        batch(
            &["through", "target", "composed", "decomposed", "older"],
            default,
        ),
    )
    .unwrap();
    let jobs = queued_paths(&state);
    assert_eq!(jobs[0].1, real.join("IMG_2.png"));
    assert_eq!(jobs[1].1, elsewhere.join("target.png"));
    let twins: Vec<String> = jobs[2..4]
        .iter()
        .map(|(_, path)| path.file_name().unwrap().to_str().unwrap().nfc().collect())
        .collect();
    assert_eq!(twins, ["Caf\u{e9}.png", "Caf\u{e9}_1.png"]);
    #[cfg(target_os = "macos")]
    assert_eq!(
        jobs[4].1.file_name().unwrap().to_str().unwrap(),
        "\u{d1}_1.png"
    );
    write_results(&state, &jobs);
    for (path, bytes) in &originals {
        assert_eq!(&fs::read(path).unwrap(), bytes, "{}", path.display());
    }
    assert!(fs::symlink_metadata(real.join("IMG_1.png"))
        .unwrap()
        .file_type()
        .is_symlink());
    assert!(!elsewhere.join("missing.png").exists());
}
