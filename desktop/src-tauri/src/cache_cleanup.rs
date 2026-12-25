use crate::{
    error::{AppError, AppResult},
    paths::ProtectedSet,
    state::{lock, AppState},
};
use std::{
    fs,
    path::{Path, PathBuf},
    time::{Duration, SystemTime},
};
use tauri::State;

const MAX_AGE: Duration = Duration::from_secs(30 * 86400);
const MAX_SIZE: u64 = 5 * 1024 * 1024 * 1024;
/// The clips of video sections have a cap of their own, so one large clip never takes the
/// compiled models and the other cache entries with it (they are measured against `MAX_SIZE`).
const MAX_SECTION_SIZE: u64 = 2 * 1024 * 1024 * 1024;

struct Entry {
    path: PathBuf,
    size: u64,
    used: SystemTime,
    /// A clip of a video section (`LocalSR/sections`).
    section: bool,
}

// Do not follow links, including links nested inside a compiled bundle.
fn inspect(path: &Path) -> AppResult<Entry> {
    let metadata = fs::symlink_metadata(path)?;
    if metadata.file_type().is_symlink() {
        return Err(AppError::Validation(format!(
            "Cache contains a symbolic link: {}",
            path.display()
        )));
    }
    let mut size = if metadata.is_file() {
        metadata.len()
    } else {
        0
    };
    let mut used = metadata.modified().unwrap_or(SystemTime::UNIX_EPOCH);
    // Reading a directory changes its access time, including during this scan.
    // Only files contribute access times; directory modification still counts.
    if metadata.is_file() {
        if let Ok(accessed) = metadata.accessed() {
            used = used.max(accessed);
        }
    }
    if metadata.is_dir() {
        for child in fs::read_dir(path)? {
            let entry = inspect(&child?.path())?;
            size = size.saturating_add(entry.size);
            used = used.max(entry.used);
        }
    } else if !metadata.is_file() {
        return Err(AppError::Validation(format!(
            "Unexpected cache entry: {}",
            path.display()
        )));
    }
    Ok(Entry {
        path: path.to_path_buf(),
        size,
        used,
        section: false,
    })
}

fn children(path: &Path) -> AppResult<Vec<PathBuf>> {
    match fs::symlink_metadata(path) {
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => return Ok(Vec::new()),
        Err(e) => return Err(e.into()),
        Ok(m) if m.file_type().is_symlink() || !m.is_dir() => {
            return Err(AppError::Validation(format!(
                "Unsafe cache folder: {}",
                path.display()
            )))
        }
        Ok(_) => {}
    }
    Ok(fs::read_dir(path)?
        .map(|item| item.map(|entry| entry.path()))
        .collect::<Result<_, _>>()?)
}

// Video section output names end in `_section`, optionally with a job id and/or
// a collision counter. The container is a video file or a `.frames` directory.
fn is_section_entry(path: &Path) -> bool {
    let Some(stem) = path.file_stem().and_then(|stem| stem.to_str()) else {
        return false;
    };
    let Some((prefix, tail)) = stem.rsplit_once("_section") else {
        return false;
    };
    if prefix.is_empty() {
        return false;
    }
    let numbered = |value: &str| !value.is_empty() && value.bytes().all(|b| b.is_ascii_digit());
    let valid_tail = tail.is_empty()
        || tail.strip_prefix('_').is_some_and(|tail| {
            let (tag, counter) = tail
                .split_once('_')
                .map_or((tail, None), |(tag, counter)| (tag, Some(counter)));
            (tag.len() == 8
                && tag.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'-')
                && counter.is_none_or(numbered))
                || numbered(tail)
        });
    if !valid_tail {
        return false;
    }
    fs::symlink_metadata(path).is_ok_and(|meta| {
        match path.extension().and_then(|ext| ext.to_str()) {
            Some("frames") => meta.is_dir(),
            Some("mp4" | "mkv" | "mov") => meta.is_file(),
            _ => false,
        }
    })
}

// The sequence proxy uses a SHA-256 name and either MP4 or WebM. Its writer
// uses `.HASH.mp4.PID.THREAD.tmp.mp4` while encoding.
fn is_sequence_proxy_entry(path: &Path) -> bool {
    let Some(name) = path.file_name().and_then(|name| name.to_str()) else {
        return false;
    };
    let digest = |value: &str| value.len() == 64 && value.bytes().all(|b| b.is_ascii_hexdigit());
    let numbered = |value: &str| !value.is_empty() && value.bytes().all(|b| b.is_ascii_digit());
    let generated = name
        .rsplit_once('.')
        .is_some_and(|(stem, ext)| matches!(ext, "mp4" | "webm") && digest(stem))
        || name
            .strip_prefix('.')
            .and_then(|name| name.strip_suffix(".tmp.mp4"))
            .and_then(|name| name.split_once(".mp4."))
            .is_some_and(|(hash, ids)| {
                digest(hash)
                    && ids
                        .split_once('.')
                        .is_some_and(|(pid, thread)| numbered(pid) && numbered(thread))
            });
    generated && fs::symlink_metadata(path).is_ok_and(|meta| meta.is_file())
}

// Each root and intermediate directory is checked before listing it. Only known,
// regenerable program files are selected; verdicts and crash records stay intact.
fn entries(base: &Path, protected: &ProtectedSet) -> AppResult<Vec<Entry>> {
    let mut paths = Vec::new();
    let mut section_paths = Vec::new();
    let localsr = base.join("LocalSR");
    if children(base)?.contains(&localsr) {
        let local_children = children(&localsr)?;
        let coreml = localsr.join("coreml");
        if local_children.contains(&coreml) {
            for program in children(&coreml)? {
                for item in children(&program)? {
                    if item
                        .file_name()
                        .is_some_and(|name| name == "model.mlmodelc")
                    {
                        paths.push(item);
                    }
                }
            }
        }
        let gpu = localsr.join("gpu-checks");
        if local_children.contains(&gpu) {
            let npu = gpu.join("npu-cache");
            if children(&gpu)?.contains(&npu) {
                paths.extend(children(&npu)?);
            }
        }
        let previews = localsr.join("previews");
        if local_children.contains(&previews) {
            paths.extend(children(&previews)?.into_iter().filter(|path| {
                crate::preview_cache::is_generated_preview_name(path)
                    && fs::symlink_metadata(path).is_ok_and(|meta| meta.is_file())
            }));
        }
        // The clips of video sections: a throw-away preview of a part of a video.
        let sections = localsr.join("sections");
        if local_children.contains(&sections) {
            section_paths.extend(
                children(&sections)?
                    .into_iter()
                    .filter(|path| is_section_entry(path)),
            );
        }
        // Low-resolution playback proxies of image sequences (C16).
        let sequence_proxies = localsr.join("sequence-proxies");
        if local_children.contains(&sequence_proxies) {
            section_paths.extend(
                children(&sequence_proxies)?
                    .into_iter()
                    .filter(|path| is_sequence_proxy_entry(path)),
            );
        }
    }
    #[cfg(target_os = "macos")]
    {
        let worker = base.join("localsr-worker");
        if children(base)?.contains(&worker) {
            let apple = worker.join("com.apple.e5rt.e5bundlecache");
            if children(&worker)?.contains(&apple) {
                for version in children(&apple)? {
                    paths.extend(children(&version)?);
                }
            }
        }
    }
    let mut found = paths
        .into_iter()
        .filter(|path| !protected.overlaps(path))
        .map(|path| inspect(&path))
        .collect::<AppResult<Vec<_>>>()?;
    for path in section_paths
        .into_iter()
        .filter(|path| !protected.overlaps(path))
    {
        found.push(Entry {
            section: true,
            ..inspect(&path)?
        });
    }
    Ok(found)
}

/// The age rule for every entry, the size rule for the section clips against their own cap and
/// for everything else against `limit`.
fn clean_cache(
    entries: Vec<Entry>,
    now: SystemTime,
    age: Duration,
    limit: u64,
    section_limit: u64,
) -> AppResult<()> {
    let (sections, others): (Vec<Entry>, Vec<Entry>) =
        entries.into_iter().partition(|entry| entry.section);
    clean_entries(others, now, age, limit)?;
    clean_entries(sections, now, age, section_limit)
}

fn clean_entries(
    mut entries: Vec<Entry>,
    now: SystemTime,
    age: Duration,
    limit: u64,
) -> AppResult<()> {
    entries.sort_by_key(|entry| entry.used);
    let mut total: u64 = entries.iter().map(|entry| entry.size).sum();
    for entry in entries {
        if age != Duration::ZERO
            && now.duration_since(entry.used).unwrap_or_default() <= age
            && total <= limit
        {
            continue;
        }
        // Recheck before removing, so links found in the entry are refused.
        inspect(&entry.path)?;
        let metadata = fs::symlink_metadata(&entry.path)?;
        if metadata.is_dir() {
            fs::remove_dir_all(&entry.path)?;
        } else {
            fs::remove_file(&entry.path)?;
        }
        total = total.saturating_sub(entry.size);
    }
    Ok(())
}

fn guarded_cleanup(state: &AppState, bases: &[PathBuf], clear: bool) -> AppResult<u64> {
    let _scheduler = lock(&state.scheduler)?;
    let runtime = lock(&state.runtime)?;
    if !runtime.active_job_id.is_empty() || !runtime.active_batch_job_ids.is_empty() {
        return Err(AppError::Validation(
            "Wait for the running job to finish before clearing the cache.".into(),
        ));
    }
    drop(runtime);
    let protected = {
        let settings = lock(&state.settings)?;
        ProtectedSet::configured_directories(&settings)
    };
    let mut found = Vec::new();
    for base in bases {
        found.extend(entries(base, &protected)?);
    }
    let keep = if clear {
        // Clear cache removes media previews and other caches, but keeps thumbnails of
        // currently attached Edit references intact so reference cards do not break.
        state
            .edit_reference_preview_urls()
            .iter()
            .filter_map(|url| {
                crate::preview_cache::confined_preview_path(&state.paths.preview_root, url)
            })
            .collect::<std::collections::HashSet<_>>()
    } else {
        // The start-up rule (age, size) never takes a preview the media list or the window
        // still shows: unreferenced ones were swept when the app opened, so the rule would
        // only ever hit thumbnails in use.
        let extra = state.edit_reference_preview_urls();
        let database = lock(&state.database)?;
        let runtime = lock(&state.runtime)?;
        crate::preview_cache::referenced_paths_with_extras(
            &state.paths.preview_root,
            &database,
            Some(&runtime),
            &extra,
        )?
    };
    if !keep.is_empty() {
        found.retain(|entry| !fs::canonicalize(&entry.path).is_ok_and(|path| keep.contains(&path)));
    }
    clean_cache(
        found,
        SystemTime::now(),
        if clear { Duration::ZERO } else { MAX_AGE },
        if clear { 0 } else { MAX_SIZE },
        if clear { 0 } else { MAX_SECTION_SIZE },
    )?;
    crate::preview_cache::prune_missing_references(state)?;
    if clear {
        if let Ok(mut proxies) = lock(&state.sequence_proxies) {
            proxies.clear_ready();
        }
    }
    let mut remaining = 0u64;
    for base in bases {
        remaining = remaining.saturating_add(
            entries(base, &protected)?
                .iter()
                .map(|entry| entry.size)
                .sum(),
        );
    }
    Ok(remaining)
}

/// The account's cache folder, or the portable data folder's (`AppPaths::cache_base`).
pub(crate) fn cleanup_at_start(state: &AppState) -> AppResult<()> {
    cleanup_at_start_in(state, std::slice::from_ref(&state.paths.cache_base))
}

fn cleanup_at_start_in(state: &AppState, bases: &[PathBuf]) -> AppResult<()> {
    if !lock(&state.settings)?.auto_cache_cleanup {
        return Ok(());
    }
    guarded_cleanup(state, bases, false).map(|_| ())
}

#[tauri::command]
pub fn cache_size(state: State<'_, std::sync::Arc<AppState>>) -> AppResult<u64> {
    let protected = {
        let settings = lock(&state.settings)?;
        ProtectedSet::configured_directories(&settings)
    };
    Ok(entries(&state.paths.cache_base, &protected)?
        .iter()
        .map(|entry| entry.size)
        .sum())
}

#[tauri::command]
pub fn clear_cache(
    state: State<'_, std::sync::Arc<AppState>>,
    app: tauri::AppHandle,
) -> AppResult<u64> {
    let bytes = guarded_cleanup(&state, std::slice::from_ref(&state.paths.cache_base), true)?;
    crate::state::emit_state_changed(&app);
    Ok(bytes)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::test_sparse::SparseLen;
    use std::fs;
    use std::time::{Duration, SystemTime};

    fn age_cache_entry(path: &Path) {
        let old = SystemTime::now() - Duration::from_secs(40 * 86400);
        #[cfg(windows)]
        let file = {
            use std::os::windows::fs::OpenOptionsExt;
            // FILE_WRITE_ATTRIBUTES and FILE_FLAG_BACKUP_SEMANTICS also allow aging directories.
            fs::OpenOptions::new()
                .access_mode(0x100)
                .custom_flags(0x02000000)
                .open(path)
                .unwrap()
        };
        #[cfg(not(windows))]
        let file = fs::File::open(path).unwrap();
        file.set_times(fs::FileTimes::new().set_accessed(old).set_modified(old))
            .unwrap();
    }

    #[test]
    fn data_loss_startup_keeps_output_inside_previews() {
        let dir = tempfile::tempdir().unwrap();
        let paths = crate::paths::AppPaths::under(dir.path());
        let state = AppState::from_paths(paths.clone()).unwrap();
        let output = paths.preview_root.join("SavedPhotos");
        fs::create_dir_all(&output).unwrap();
        let result = output.join("holiday_x4.png");
        fs::write(&result, b"finished photo").unwrap();
        age_cache_entry(&result);
        age_cache_entry(&output);
        let url =
            crate::preview_cache::save_jpeg_bytes(&paths.preview_root, b"old preview").unwrap();
        let old = crate::preview_cache::confined_preview_path(&paths.preview_root, &url).unwrap();
        age_cache_entry(&old);
        {
            let mut settings = lock(&state.settings).unwrap();
            settings.output_directory = output.to_string_lossy().into_owned();
            settings.auto_cache_cleanup = true;
        }
        cleanup_at_start(&state).unwrap();
        assert!(result.exists(), "configured Save-to result was deleted");
        assert!(!old.exists(), "expired LocalSR preview was not cleaned");
    }

    #[test]
    fn data_loss_startup_keeps_models_inside_section_entry() {
        let dir = tempfile::tempdir().unwrap();
        let paths = crate::paths::AppPaths::under(dir.path());
        let state = AppState::from_paths(paths.clone()).unwrap();
        let section = paths.sections_root.join("clip_video_4x_section.frames");
        let models = section.join("CustomModels");
        fs::create_dir_all(&models).unwrap();
        let checkpoint = models.join("my_model.pth");
        fs::File::create(&checkpoint)
            .unwrap()
            .set_sparse_len(MAX_SECTION_SIZE + 1)
            .unwrap();
        let old = paths.sections_root.join("old_video_4x_section.mp4");
        fs::write(&old, b"cache clip").unwrap();
        age_cache_entry(&old);
        {
            let mut settings = lock(&state.settings).unwrap();
            settings.model_directory = models.to_string_lossy().into_owned();
            settings.auto_cache_cleanup = true;
        }
        cleanup_at_start(&state).unwrap();
        assert!(
            checkpoint.exists(),
            "configured model inside a section entry was deleted"
        );
        assert!(!old.exists(), "expired LocalSR section was not cleaned");
    }

    #[test]
    fn data_loss_startup_keeps_proxies_inside_configured_output_root() {
        let dir = tempfile::tempdir().unwrap();
        let paths = crate::paths::AppPaths::under(dir.path());
        let state = AppState::from_paths(paths.clone()).unwrap();
        fs::create_dir_all(&paths.sequence_proxies_root).unwrap();
        let file = paths
            .sequence_proxies_root
            .join(format!("{}.mp4", "a".repeat(64)));
        fs::write(&file, b"user video").unwrap();
        age_cache_entry(&file);
        {
            let mut settings = lock(&state.settings).unwrap();
            settings.output_directory = paths.sequence_proxies_root.to_string_lossy().into_owned();
            settings.auto_cache_cleanup = true;
        }
        cleanup_at_start(&state).unwrap();
        assert!(
            file.exists(),
            "a file inside the configured output directory was deleted"
        );
    }

    #[test]
    fn data_loss_startup_keeps_foreign_cache_entries() {
        let dir = tempfile::tempdir().unwrap();
        let paths = crate::paths::AppPaths::under(dir.path());
        let state = AppState::from_paths(paths.clone()).unwrap();
        for root in [
            &paths.preview_root,
            &paths.sections_root,
            &paths.sequence_proxies_root,
        ] {
            fs::create_dir_all(root).unwrap();
            let notes = root.join("NOTES.txt");
            fs::write(&notes, b"my notes").unwrap();
            age_cache_entry(&notes);
        }
        let proxy = paths
            .sequence_proxies_root
            .join(format!("{}.webm", "b".repeat(64)));
        fs::write(&proxy, b"old proxy").unwrap();
        age_cache_entry(&proxy);
        let models = paths.sequence_proxies_root.join("CustomModels");
        fs::create_dir(&models).unwrap();
        let checkpoint = models.join("my_model.pth");
        fs::write(&checkpoint, b"checkpoint").unwrap();
        age_cache_entry(&checkpoint);
        age_cache_entry(&models);
        {
            let mut settings = lock(&state.settings).unwrap();
            settings.model_directory = models.to_string_lossy().into_owned();
            settings.auto_cache_cleanup = true;
        }
        cleanup_at_start(&state).unwrap();
        assert!(!proxy.exists(), "expired LocalSR proxy was not cleaned");
        assert_eq!(fs::read(&checkpoint).unwrap(), b"checkpoint");
        for root in [
            &paths.preview_root,
            &paths.sections_root,
            &paths.sequence_proxies_root,
        ] {
            assert!(
                root.join("NOTES.txt").exists(),
                "foreign file was deleted in {}",
                root.display()
            );
        }
    }

    #[test]
    fn data_loss_startup_preview_sweep_protects_a_configured_preview_root() {
        let dir = tempfile::tempdir().unwrap();
        let paths = crate::paths::AppPaths::under(dir.path());
        fs::create_dir_all(&paths.preview_root).unwrap();
        let photo = paths.preview_root.join(format!("{}.jpg", "c".repeat(64)));
        let notes = paths.preview_root.join("NOTES.txt");
        for path in [&photo, &notes] {
            fs::write(path, b"user data").unwrap();
            age_cache_entry(path);
        }
        let settings = crate::types::UiSettings {
            output_directory: paths.preview_root.to_string_lossy().into_owned(),
            auto_cache_cleanup: true,
            ..Default::default()
        };
        crate::settings::save(&paths, &settings, &[]).unwrap();
        let state = AppState::from_paths(paths).unwrap();
        cleanup_at_start(&state).unwrap();
        assert_eq!(fs::read(&photo).unwrap(), b"user data");
        assert_eq!(fs::read(&notes).unwrap(), b"user data");
    }

    #[cfg(unix)]
    #[test]
    fn data_loss_clear_cache_keeps_a_model_folder_reached_through_an_alias() {
        let dir = tempfile::tempdir().unwrap();
        let paths = crate::paths::AppPaths::under(dir.path());
        let state = AppState::from_paths(paths.clone()).unwrap();
        let models = paths.sections_root.join("clip_section_a1b2c3d4.frames");
        fs::create_dir_all(&models).unwrap();
        fs::write(models.join("model.pth"), b"checkpoint").unwrap();
        let alias = dir.path().join("models-alias");
        std::os::unix::fs::symlink(&models, &alias).unwrap();
        lock(&state.settings).unwrap().model_directory = alias.to_string_lossy().into_owned();
        let disposable = paths.sections_root.join("clip_section_a1b2c3d4_1.mp4");
        fs::write(&disposable, b"old section").unwrap();
        guarded_cleanup(&state, &[paths.cache_base], true).unwrap();
        assert_eq!(fs::read(models.join("model.pth")).unwrap(), b"checkpoint");
        assert!(!disposable.exists());
    }

    #[test]
    fn removes_expired_and_oldest_entries_to_fit_the_limit() {
        let dir = tempfile::tempdir().unwrap();
        let old = dir.path().join("old");
        let middle = dir.path().join("middle");
        let fresh = dir.path().join("fresh");
        for path in [&old, &middle, &fresh] {
            fs::write(path, b"1234").unwrap();
        }
        let now = SystemTime::now();
        let entries = vec![
            Entry {
                path: old.clone(),
                size: 4,
                used: now - Duration::from_secs(40 * 86400),
                section: false,
            },
            Entry {
                path: middle.clone(),
                size: 4,
                used: now - Duration::from_secs(20 * 86400),
                section: false,
            },
            Entry {
                path: fresh.clone(),
                size: 4,
                used: now,
                section: false,
            },
        ];
        clean_entries(entries, now, Duration::from_secs(30 * 86400), 4).unwrap();
        assert!(!old.exists());
        assert!(!middle.exists());
        assert!(fresh.exists());
    }

    #[cfg(unix)]
    #[test]
    fn refuses_symlinked_roots_and_entries() {
        use std::os::unix::fs::symlink;
        let dir = tempfile::tempdir().unwrap();
        let outside = tempfile::tempdir().unwrap();
        fs::write(outside.path().join("keep"), b"keep").unwrap();
        symlink(outside.path(), dir.path().join("link")).unwrap();
        assert!(inspect(&dir.path().join("link")).is_err());
        let nested = dir.path().join("nested");
        fs::create_dir(&nested).unwrap();
        symlink(outside.path(), nested.join("link")).unwrap();
        assert!(inspect(&nested).is_err());
        assert!(outside.path().join("keep").exists());
    }

    #[test]
    fn selects_programs_without_deleting_verdicts_or_crash_records() {
        let dir = tempfile::tempdir().unwrap();
        let coreml = dir.path().join("LocalSR/coreml/program");
        let gpu = dir.path().join("LocalSR/gpu-checks");
        fs::create_dir_all(coreml.join("model.mlmodelc")).unwrap();
        fs::create_dir_all(gpu.join("npu-cache")).unwrap();
        fs::write(coreml.join("model.mlmodelc/program"), b"model").unwrap();
        fs::write(coreml.join("verdicts.json"), b"verdict").unwrap();
        fs::write(gpu.join("crashes.json"), b"crash").unwrap();
        fs::write(gpu.join("npu-cache/program.blob"), b"blob").unwrap();
        let found = entries(dir.path(), &ProtectedSet::default()).unwrap();
        assert_eq!(found.len(), 2);
        clean_entries(found, SystemTime::now(), Duration::ZERO, 0).unwrap();
        assert!(coreml.join("verdicts.json").exists());
        assert!(gpu.join("crashes.json").exists());
        assert!(!coreml.join("model.mlmodelc").exists());
        assert!(!gpu.join("npu-cache/program.blob").exists());
    }

    #[test]
    fn the_clips_of_video_sections_are_cache() {
        let dir = tempfile::tempdir().unwrap();
        let sections = dir.path().join("LocalSR/sections");
        fs::create_dir_all(sections.join("clip_section.frames")).unwrap();
        fs::write(sections.join("clip_video_4x_section.mp4"), b"clip").unwrap();
        fs::write(
            sections.join("clip_section.frames/frame_000001.png"),
            b"frame",
        )
        .unwrap();
        let other = dir.path().join("LocalSR/other/keep");
        fs::create_dir_all(other.parent().unwrap()).unwrap();
        fs::write(&other, b"keep").unwrap();
        let found = entries(dir.path(), &ProtectedSet::default()).unwrap();
        assert_eq!(found.iter().map(|entry| entry.size).sum::<u64>(), 9);
        // Old clips go with the age rule, all of them with Clear cache.
        let old = SystemTime::now() + Duration::from_secs(40 * 86400);
        clean_cache(
            found,
            old,
            Duration::from_secs(30 * 86400),
            u64::MAX,
            u64::MAX,
        )
        .unwrap();
        assert!(!sections.join("clip_video_4x_section.mp4").exists());
        assert!(!sections.join("clip_section.frames").exists());
        assert!(other.exists());
    }

    #[test]
    fn a_large_section_clip_never_takes_other_cache_entries_with_it() {
        let dir = tempfile::tempdir().unwrap();
        let model = dir.path().join("LocalSR/coreml/program/model.mlmodelc");
        let blob = dir.path().join("LocalSR/gpu-checks/npu-cache/program.blob");
        let sections = dir.path().join("LocalSR/sections");
        fs::create_dir_all(&model).unwrap();
        fs::create_dir_all(blob.parent().unwrap()).unwrap();
        fs::create_dir_all(&sections).unwrap();
        fs::write(model.join("program"), [0_u8; 10]).unwrap();
        fs::write(&blob, [0_u8; 10]).unwrap();
        let clip = sections.join("clip_video_4x_section.mp4");
        let small = sections.join("small_video_4x_section.mp4");
        fs::write(&clip, [0_u8; 100]).unwrap();
        fs::write(&small, [0_u8; 5]).unwrap();
        // The models are the oldest entries, the big clip the newest.
        let long_ago = SystemTime::now() - Duration::from_secs(5 * 86400);
        for path in [model.join("program"), blob.clone()] {
            fs::File::options()
                .write(true)
                .open(path)
                .unwrap()
                .set_times(
                    fs::FileTimes::new()
                        .set_accessed(long_ago)
                        .set_modified(long_ago),
                )
                .unwrap();
        }
        let found = entries(dir.path(), &ProtectedSet::default()).unwrap();
        // Everything beside the clips fits its limit of 50 bytes; the clips are over their cap
        // of 50 bytes (105 in all): the big clip goes, the models stay.
        clean_cache(
            found,
            SystemTime::now(),
            Duration::from_secs(30 * 86400),
            50,
            50,
        )
        .unwrap();
        assert!(model.exists(), "a compiled model was deleted for a clip");
        assert!(blob.exists());
        assert!(!clip.exists(), "the clip over the cap stays");
    }

    #[cfg(target_os = "macos")]
    #[test]
    fn selects_only_apple_worker_bundle_entries() {
        let dir = tempfile::tempdir().unwrap();
        let bundle = dir
            .path()
            .join("localsr-worker/com.apple.e5rt.e5bundlecache/build/hash");
        let other = dir.path().join("localsr-worker/other/keep");
        fs::create_dir_all(&bundle).unwrap();
        fs::create_dir_all(other.parent().unwrap()).unwrap();
        fs::write(bundle.join("program"), b"bundle").unwrap();
        fs::write(&other, b"keep").unwrap();
        let found = entries(dir.path(), &ProtectedSet::default()).unwrap();
        assert_eq!(found.len(), 1);
        clean_entries(found, SystemTime::now(), Duration::ZERO, 0).unwrap();
        assert!(!bundle.exists());
        assert!(other.exists());
    }

    #[test]
    fn rejects_cleanup_during_a_job() {
        let dir = tempfile::tempdir().unwrap();
        let state =
            crate::state::AppState::from_paths(crate::paths::AppPaths::under(dir.path())).unwrap();
        let program = dir.path().join("LocalSR/gpu-checks/npu-cache/program.blob");
        fs::create_dir_all(program.parent().unwrap()).unwrap();
        fs::write(&program, b"program").unwrap();
        crate::state::lock(&state.runtime).unwrap().active_job_id = "running".into();
        assert!(guarded_cleanup(&state, &[dir.path().to_path_buf()], true).is_err());
        assert!(program.exists());
    }

    #[test]
    fn startup_cleanup_respects_auto_cache_cleanup_but_manual_clear_always_clears() {
        let dir = tempfile::tempdir().unwrap();
        let state =
            crate::state::AppState::from_paths(crate::paths::AppPaths::under(dir.path())).unwrap();
        let program = dir.path().join("LocalSR/gpu-checks/npu-cache/program.blob");
        fs::create_dir_all(program.parent().unwrap()).unwrap();
        {
            let file = fs::File::create(&program).unwrap();
            use std::io::Write;
            (&file).write_all(b"program").unwrap();
            let old = SystemTime::now() - Duration::from_secs(40 * 86400);
            file.set_times(fs::FileTimes::new().set_accessed(old).set_modified(old))
                .unwrap();
        }

        crate::state::lock(&state.settings)
            .unwrap()
            .auto_cache_cleanup = false;
        cleanup_at_start_in(&state, &[dir.path().to_path_buf()]).unwrap();
        assert!(program.exists());

        // Manual clear still clears when automatic cleanup is off.
        let remaining = guarded_cleanup(&state, &[dir.path().to_path_buf()], true).unwrap();
        assert_eq!(remaining, 0);
        assert!(!program.exists());

        // With automatic cleanup on, an expired entry is removed at startup.
        {
            let file = fs::File::create(&program).unwrap();
            use std::io::Write;
            (&file).write_all(b"program").unwrap();
            let old = SystemTime::now() - Duration::from_secs(40 * 86400);
            file.set_times(fs::FileTimes::new().set_accessed(old).set_modified(old))
                .unwrap();
        }
        crate::state::lock(&state.settings)
            .unwrap()
            .auto_cache_cleanup = true;
        cleanup_at_start_in(&state, &[dir.path().to_path_buf()]).unwrap();
        assert!(!program.exists());
    }

    /// B5: the start-up cleanup keeps a preview the media list still uses, however old, and
    /// removes an old one nothing uses; Clear cache still removes both.
    #[test]
    fn startup_cleanup_keeps_previews_still_in_use() {
        let dir = tempfile::tempdir().unwrap();
        let paths = crate::paths::AppPaths::under(dir.path());
        let state = crate::state::AppState::from_paths(paths.clone()).unwrap();
        let old = SystemTime::now() - Duration::from_secs(40 * 86400);
        let mut saved = Vec::new();
        for bytes in [b"used-thumb".as_slice(), b"loose-thumb".as_slice()] {
            let url = crate::preview_cache::save_jpeg_bytes(&paths.preview_root, bytes).unwrap();
            let file =
                crate::preview_cache::confined_preview_path(&paths.preview_root, &url).unwrap();
            fs::File::options()
                .write(true)
                .open(&file)
                .unwrap()
                .set_times(fs::FileTimes::new().set_accessed(old).set_modified(old))
                .unwrap();
            saved.push((url, file));
        }
        let (used_url, used_file) = &saved[0];
        let (_, loose_file) = &saved[1];
        {
            let db = crate::state::lock(&state.database).unwrap();
            db.insert_media("m1", "/a.png", "a.png", "image").unwrap();
            db.update_media_probe(
                "/a.png", "image", 100, 100, 1, 0.0, 0.0, used_url, "", "", true, "",
            )
            .unwrap();
        }
        crate::state::lock(&state.settings)
            .unwrap()
            .auto_cache_cleanup = true;
        cleanup_at_start_in(&state, &[dir.path().to_path_buf()]).unwrap();
        assert!(used_file.exists(), "a preview in use was deleted at start");
        assert!(!loose_file.exists());
        assert_eq!(
            crate::state::lock(&state.database)
                .unwrap()
                .get_media("m1")
                .unwrap()
                .unwrap()
                .preview_data_url,
            *used_url
        );

        let remaining = guarded_cleanup(&state, &[dir.path().to_path_buf()], true).unwrap();
        assert_eq!(remaining, 0);
        assert!(!used_file.exists());
    }

    #[test]
    fn manual_clear_removes_preview_files_and_clears_stale_file_urls() {
        let dir = tempfile::tempdir().unwrap();
        let paths = crate::paths::AppPaths::under(dir.path());
        let state = crate::state::AppState::from_paths(paths.clone()).unwrap();
        let preview_url =
            crate::preview_cache::save_jpeg_bytes(&paths.preview_root, b"thumb-bytes").unwrap();
        let preview_file =
            crate::preview_cache::confined_preview_path(&paths.preview_root, &preview_url).unwrap();
        {
            let db = crate::state::lock(&state.database).unwrap();
            db.insert_media("m1", "/a.png", "a.png", "image").unwrap();
            db.update_media_probe(
                "/a.png",
                "image",
                100,
                100,
                1,
                0.0,
                0.0,
                &preview_url,
                "",
                "",
                true,
                "",
            )
            .unwrap();
            db.insert_media("m2", "/b.png", "b.png", "image").unwrap();
            db.update_media_probe(
                "/b.png",
                "image",
                100,
                100,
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
        assert!(!entries(dir.path(), &ProtectedSet::default())
            .unwrap()
            .is_empty());
        let remaining = guarded_cleanup(&state, &[dir.path().to_path_buf()], true).unwrap();
        assert_eq!(remaining, 0);
        assert!(!preview_file.exists());
        let db = crate::state::lock(&state.database).unwrap();
        assert!(db
            .get_media("m1")
            .unwrap()
            .unwrap()
            .preview_data_url
            .is_empty());
        assert_eq!(
            db.get_media("m2").unwrap().unwrap().preview_data_url,
            "data:image/jpeg;base64,bGVnYWN5"
        );
    }

    #[test]
    fn manual_clear_keeps_attached_edit_reference_thumbnails() {
        let dir = tempfile::tempdir().unwrap();
        let paths = crate::paths::AppPaths::under(dir.path());
        let state = crate::state::AppState::from_paths(paths.clone()).unwrap();
        let ref_url =
            crate::preview_cache::save_jpeg_bytes(&paths.preview_root, b"ref-thumb-bytes").unwrap();
        let ref_file =
            crate::preview_cache::confined_preview_path(&paths.preview_root, &ref_url).unwrap();
        let media_url =
            crate::preview_cache::save_jpeg_bytes(&paths.preview_root, b"media-thumb-bytes")
                .unwrap();
        let media_file =
            crate::preview_cache::confined_preview_path(&paths.preview_root, &media_url).unwrap();
        {
            let db = crate::state::lock(&state.database).unwrap();
            db.insert_media("m1", "/a.png", "a.png", "image").unwrap();
            db.update_media_probe(
                "/a.png", "image", 100, 100, 1, 0.0, 0.0, &media_url, "", "", true, "",
            )
            .unwrap();
        }
        crate::state::lock(&state.edit_references).unwrap().push(
            crate::editing::StoredEditReference {
                id: "ref-1".into(),
                path: "/refs/sky.png".into(),
                name: "sky.png".into(),
                width: 512,
                height: 512,
                preview_data_url: ref_url.clone(),
                status: "ready".into(),
                error: String::new(),
            },
        );

        let remaining = guarded_cleanup(&state, &[dir.path().to_path_buf()], true).unwrap();
        assert!(
            ref_file.exists(),
            "attached edit-reference thumbnail must survive Clear cache"
        );
        assert!(
            !media_file.exists(),
            "ordinary media thumbnails are cleared"
        );
        assert_eq!(state.edit_reference_preview_urls(), vec![ref_url]);
        assert_eq!(remaining, ref_file.metadata().unwrap().len());
    }

    #[test]
    fn cache_cleanup_tracks_and_clears_96px_media_thumbnails() {
        use flate2::{write::ZlibEncoder, Compression};
        use std::io::Write;

        let dir = tempfile::tempdir().unwrap();
        let paths = crate::paths::AppPaths::under(dir.path());
        let state = crate::state::AppState::from_paths(paths.clone()).unwrap();

        // Build a minimal 160x160 PNG to generate a <= 96 px JPEG thumbnail.
        let mut row = Vec::with_capacity(1 + 160 * 3);
        row.push(0);
        for _ in 0..160u32 {
            row.extend_from_slice(&[64, 128, 192]);
        }
        let mut raw = Vec::with_capacity(row.len() * 160);
        for _ in 0..160u32 {
            raw.extend_from_slice(&row);
        }
        let mut enc = ZlibEncoder::new(Vec::new(), Compression::fast());
        enc.write_all(&raw).unwrap();
        let idat = enc.finish().unwrap();
        let mut png = Vec::from(b"\x89PNG\r\n\x1a\n".as_slice());
        for (kind, data) in [
            (
                *b"IHDR",
                [
                    160u32.to_be_bytes().as_slice(),
                    160u32.to_be_bytes().as_slice(),
                    &[8, 2, 0, 0, 0],
                ]
                .concat(),
            ),
            (*b"IDAT", idat),
            (*b"IEND", Vec::new()),
        ] {
            png.extend_from_slice(&(data.len() as u32).to_be_bytes());
            png.extend_from_slice(&kind);
            png.extend_from_slice(&data);
            let mut crc: u32 = 0xFFFF_FFFF;
            for &b in kind.iter().chain(data.iter()) {
                crc ^= u32::from(b);
                for _ in 0..8 {
                    crc = if crc & 1 != 0 {
                        (crc >> 1) ^ 0xEDB8_8320
                    } else {
                        crc >> 1
                    };
                }
            }
            png.extend_from_slice(&(!crc).to_be_bytes());
        }

        let thumb_url =
            crate::preview_cache::save_thumbnail_bytes(&paths.preview_root, &png).unwrap();
        let thumb_file =
            crate::preview_cache::confined_preview_path(&paths.preview_root, &thumb_url).unwrap();
        assert!(thumb_file.is_file());
        {
            let db = crate::state::lock(&state.database).unwrap();
            db.insert_media("m1", "/a.png", "a.png", "image").unwrap();
            db.set_media_thumbnail("/a.png", &thumb_url).unwrap();
        }
        // Make the thumbnail look old: startup cleanup must keep it while referenced.
        let old = SystemTime::now() - Duration::from_secs(40 * 86400);
        fs::File::options()
            .write(true)
            .open(&thumb_file)
            .unwrap()
            .set_times(fs::FileTimes::new().set_accessed(old).set_modified(old))
            .unwrap();
        crate::state::lock(&state.settings)
            .unwrap()
            .auto_cache_cleanup = true;
        cleanup_at_start_in(&state, &[dir.path().to_path_buf()]).unwrap();
        assert!(
            thumb_file.exists(),
            "referenced 96 px thumbnail must survive startup cleanup"
        );

        // Manual clear removes the thumbnail file and clears thumbnail_data_url in DB.
        let remaining = guarded_cleanup(&state, &[dir.path().to_path_buf()], true).unwrap();
        assert_eq!(remaining, 0);
        assert!(!thumb_file.exists());
        let db = crate::state::lock(&state.database).unwrap();
        assert!(db
            .get_media("m1")
            .unwrap()
            .unwrap()
            .thumbnail_data_url
            .is_empty());
    }
}
