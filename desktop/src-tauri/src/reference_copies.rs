//! Copies of the reference images an edit was queued with (EQ H-3).
//!
//! The reference list changes while edits wait: the person adds and removes images, and may
//! move or delete the files. An edit is queued with copies the host makes in a folder of its
//! own, `<next_root>/edit-refs/<one folder per Start>/`, so it runs with the images it was
//! queued with, also after a restart, when the grants of the session are gone.
//!
//! The queue file is not trusted when a job is sent (`commands::queued_paths_allowed`): a
//! reference it names is allowed only as media the person added or as a plain file in such a
//! folder (`is_copy`), never because the queue file names it. Copies are removed by listing
//! this folder (`sweep`); the queue file only says which folders are still needed.

use std::{
    collections::HashSet,
    ffi::OsString,
    fs,
    io::{Read, Write},
    path::{Path, PathBuf},
};

use sha2::{Digest, Sha256};

use crate::error::{AppError, AppResult};

/// The folder the host keeps the copies in.
pub fn copies_root(next_root: &Path) -> PathBuf {
    next_root.join("edit-refs")
}

/// The root, created when missing; an error if it is anything but a real folder (a link to
/// another folder would let the copies and the sweep reach outside LocalSR's own data).
fn real_root(next_root: &Path) -> AppResult<PathBuf> {
    let root = copies_root(next_root);
    fs::create_dir_all(&root)?;
    if fs::symlink_metadata(&root).is_ok_and(|meta| meta.is_dir()) {
        Ok(root)
    } else {
        Err(AppError::Validation(
            "LocalSR's folder for reference copies is not a folder.".into(),
        ))
    }
}

/// Copies `originals` (in order) into a new folder of their own and returns the folder and
/// the copies' paths. The source is opened as a plain file (a link is refused); each copy is
/// named `<index>-<start of the content's SHA-256>.<extension>`, so two copies of the same
/// image at the same place have the same name. Nothing is left behind on an error.
pub fn snapshot(next_root: &Path, originals: &[String]) -> AppResult<(PathBuf, Vec<String>)> {
    let folder = real_root(next_root)?.join(uuid::Uuid::new_v4().to_string());
    private_folder(&folder)?;
    let copied = originals
        .iter()
        .enumerate()
        .map(|(index, original)| copy_one(&folder, index, Path::new(original)))
        .collect::<AppResult<Vec<String>>>();
    if copied.is_err() {
        let _ = fs::remove_dir_all(&folder);
    }
    copied.map(|copies| (folder, copies))
}

/// A new folder only its user can open: the copies are of the person's own images.
#[cfg(unix)]
fn private_folder(folder: &Path) -> std::io::Result<()> {
    use std::os::unix::fs::DirBuilderExt;
    fs::DirBuilder::new().mode(0o700).create(folder)
}

/// On Windows the folder takes the access rules of the folder it is created in.
#[cfg(not(unix))]
fn private_folder(folder: &Path) -> std::io::Result<()> {
    fs::create_dir(folder)
}

fn copy_one(folder: &Path, index: usize, original: &Path) -> AppResult<String> {
    let name = original
        .file_name()
        .map(|name| name.to_string_lossy().into_owned())
        .unwrap_or_default();
    let failed = |error: std::io::Error| {
        AppError::Validation(format!("Could not copy the reference {name}: {error}"))
    };
    let mut source = crate::regular_file::open(original).map_err(failed)?;
    let extension: String = original
        .extension()
        .map(|ext| ext.to_string_lossy().to_ascii_lowercase())
        .filter(|ext| {
            (1..=8).contains(&ext.len()) && ext.chars().all(|c| c.is_ascii_alphanumeric())
        })
        .unwrap_or_else(|| "img".into());
    let partial = folder.join(format!("{index}.part"));
    let mut target = fs::OpenOptions::new()
        .write(true)
        .create_new(true)
        .open(&partial)
        .map_err(failed)?;
    let mut digest = Sha256::new();
    let mut buffer = vec![0; 1 << 20];
    loop {
        let count = source.read(&mut buffer).map_err(failed)?;
        if count == 0 {
            break;
        }
        digest.update(&buffer[..count]);
        target.write_all(&buffer[..count]).map_err(failed)?;
    }
    target.sync_all().map_err(failed)?;
    let short: String = digest.finalize()[..8]
        .iter()
        .map(|byte| format!("{byte:02x}"))
        .collect();
    let copy = folder.join(format!("{index}-{short}.{extension}"));
    fs::rename(&partial, &copy).map_err(failed)?;
    Ok(copy.to_string_lossy().into_owned())
}

/// Whether `path` is a copy in the host's folder: written as `<root>/<folder>/<file>` (the
/// engine opens the path as written, so a link elsewhere that resolves into the root does not
/// count), on a local volume, inside the real root exactly one folder down once links are
/// resolved, and a plain file with no other name (a hard link to a file elsewhere is refused).
pub fn is_copy(next_root: &Path, path: &Path) -> bool {
    let root = copies_root(next_root);
    let written_in_root = path.strip_prefix(&root).is_ok_and(|rest| {
        rest.components().count() == 2
            && rest
                .components()
                .all(|part| matches!(part, std::path::Component::Normal(_)))
    });
    written_in_root
        && fs::symlink_metadata(&root).is_ok_and(|meta| meta.is_dir())
        && crate::grants::is_local(&path.to_string_lossy())
        && matches!(
            (crate::grants::resolve_path(path), crate::grants::resolve_path(&root)),
            (Ok(path), Ok(root)) if path
                .strip_prefix(&root)
                .is_ok_and(|rest| rest.components().count() == 2)
        )
        && crate::regular_file::open(path)
            .and_then(|file| crate::verified_dir::verify_open_file_single_link(&file))
            .is_ok()
}

/// The copy folders `requests` name: the folder of each reference path whose folder sits in
/// a folder named like the root. Only used to keep folders, never to find what to delete.
pub fn named_folders<'a>(
    requests: impl IntoIterator<Item = &'a serde_json::Value>,
) -> HashSet<OsString> {
    let root_name = copies_root(Path::new("")).into_os_string();
    requests
        .into_iter()
        .flat_map(|request| {
            request["data"]["reference_paths"]
                .as_array()
                .into_iter()
                .flatten()
        })
        .filter_map(serde_json::Value::as_str)
        .filter_map(|path| {
            let folder = Path::new(path).parent()?;
            (folder.parent()?.file_name()? == root_name.as_os_str())
                .then(|| folder.file_name().map(ToOwned::to_owned))
                .flatten()
        })
        .collect()
}

/// Removes every entry of the root that `keep` does not name. What is removed comes from
/// listing the real root, so the queue file cannot point this at anything else; a link in
/// the root is removed itself, never what it points to.
pub fn sweep(next_root: &Path, keep: &HashSet<OsString>) {
    let root = copies_root(next_root);
    if !fs::symlink_metadata(&root).is_ok_and(|meta| meta.is_dir()) {
        return;
    }
    let Ok(entries) = fs::read_dir(&root) else {
        return;
    };
    for entry in entries.flatten() {
        if keep.contains(&entry.file_name()) {
            continue;
        }
        let path = entry.path();
        let removed = match fs::symlink_metadata(&path) {
            Ok(meta) if meta.is_dir() => fs::remove_dir_all(&path),
            Ok(_) => fs::remove_file(&path),
            Err(error) => Err(error),
        };
        if let Err(error) = removed {
            eprintln!("LocalSR could not remove the reference copies {path:?}: {error}");
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn copies_keep_the_extension_and_name_the_content() {
        let directory = tempfile::tempdir().unwrap();
        let original = directory.path().join("Sky.JPG");
        fs::write(&original, b"sky").unwrap();
        let next = directory.path().join("next");
        let (folder, copies) = snapshot(&next, &[original.to_string_lossy().into_owned()]).unwrap();
        assert_eq!(folder.parent().unwrap(), copies_root(&next));
        let copy = Path::new(&copies[0]);
        assert_eq!(copy.parent().unwrap(), folder);
        let name = copy.file_name().unwrap().to_string_lossy().into_owned();
        assert!(name.starts_with("0-") && name.ends_with(".jpg"), "{name}");
        assert_eq!(fs::read(copy).unwrap(), b"sky");
        assert!(is_copy(&next, copy));
        // Another Start of the same image gets a folder of its own, with the same name in it.
        let (other, again) = snapshot(&next, &[original.to_string_lossy().into_owned()]).unwrap();
        assert_ne!(other, folder);
        assert_eq!(
            Path::new(&again[0]).file_name(),
            Path::new(&copies[0]).file_name()
        );
    }

    #[test]
    fn a_failed_copy_leaves_no_folder_behind() {
        let directory = tempfile::tempdir().unwrap();
        let next = directory.path().join("next");
        let good = directory.path().join("a.png");
        fs::write(&good, b"a").unwrap();
        let missing = directory.path().join("gone.png");
        let error = snapshot(
            &next,
            &[
                good.to_string_lossy().into_owned(),
                missing.to_string_lossy().into_owned(),
            ],
        )
        .unwrap_err()
        .to_string();
        assert!(
            error.starts_with("Could not copy the reference gone.png"),
            "{error}"
        );
        assert_eq!(fs::read_dir(copies_root(&next)).unwrap().count(), 0);
    }

    #[test]
    fn only_a_plain_file_one_folder_down_is_a_copy() {
        let directory = tempfile::tempdir().unwrap();
        let next = directory.path().join("next");
        let outside = directory.path().join("outside.png");
        fs::write(&outside, b"secret").unwrap();
        let photo = directory.path().join("a.png");
        fs::write(&photo, b"a").unwrap();
        let (folder, copies) = snapshot(&next, &[photo.to_string_lossy().into_owned()]).unwrap();
        assert!(is_copy(&next, Path::new(&copies[0])));
        // At the top of the root, or deeper than one folder.
        let top = copies_root(&next).join("top.png");
        fs::write(&top, b"x").unwrap();
        assert!(!is_copy(&next, &top));
        fs::create_dir_all(folder.join("deeper")).unwrap();
        fs::write(folder.join("deeper").join("x.png"), b"x").unwrap();
        assert!(!is_copy(&next, &folder.join("deeper").join("x.png")));
        // Out of the root with `..`, and a second name for a file outside it.
        fs::write(next.join("beside.png"), b"x").unwrap();
        assert!(!is_copy(
            &next,
            &folder.join("..").join("..").join("beside.png")
        ));
        let hard = folder.join("1-hard.png");
        fs::hard_link(&outside, &hard).unwrap();
        assert!(!is_copy(&next, &hard));
        // A copy that someone gave a second name elsewhere is no longer one either.
        fs::hard_link(&copies[0], directory.path().join("second-name.png")).unwrap();
        assert!(!is_copy(&next, Path::new(&copies[0])));
        assert!(!is_copy(&next, &outside));
    }

    #[cfg(unix)]
    #[test]
    fn a_link_is_never_a_copy() {
        let directory = tempfile::tempdir().unwrap();
        let next = directory.path().join("next");
        let outside = directory.path().join("outside");
        fs::create_dir_all(&outside).unwrap();
        fs::write(outside.join("secret.png"), b"secret").unwrap();
        let photo = directory.path().join("a.png");
        fs::write(&photo, b"a").unwrap();
        let (folder, _) = snapshot(&next, &[photo.to_string_lossy().into_owned()]).unwrap();
        let link = folder.join("1-link.png");
        std::os::unix::fs::symlink(outside.join("secret.png"), &link).unwrap();
        assert!(!is_copy(&next, &link));
        let linked_folder = copies_root(&next).join("g");
        std::os::unix::fs::symlink(&outside, &linked_folder).unwrap();
        assert!(!is_copy(&next, &linked_folder.join("secret.png")));
    }

    /// The engine opens the path as written, later: a link elsewhere that points into the
    /// folder resolves to a real copy now, but its owner can point it at another file before
    /// the engine reads it, so only the host's own spelling of the path counts.
    #[cfg(unix)]
    #[test]
    fn a_copy_reached_through_a_link_outside_the_folder_is_not_a_copy() {
        let directory = tempfile::tempdir().unwrap();
        let next = directory.path().join("next");
        let photo = directory.path().join("a.png");
        fs::write(&photo, b"a").unwrap();
        let (_, copies) = snapshot(&next, &[photo.to_string_lossy().into_owned()]).unwrap();
        let copy = Path::new(&copies[0]);
        assert!(is_copy(&next, copy));
        let elsewhere = directory.path().join("elsewhere");
        fs::create_dir_all(&elsewhere).unwrap();
        std::os::unix::fs::symlink(copies_root(&next), elsewhere.join("edit-refs")).unwrap();
        let rest = copy.strip_prefix(copies_root(&next)).unwrap();
        let through_link = elsewhere.join("edit-refs").join(rest);
        assert_eq!(fs::read(&through_link).unwrap(), b"a");
        assert!(!is_copy(&next, &through_link));
        let dotted = copies_root(&next).join("x").join("..").join(rest);
        assert!(!is_copy(&next, &dotted));
    }

    #[cfg(unix)]
    #[test]
    fn a_copy_folder_is_private_to_its_user() {
        use std::os::unix::fs::PermissionsExt;
        let directory = tempfile::tempdir().unwrap();
        let next = directory.path().join("next");
        let photo = directory.path().join("a.png");
        fs::write(&photo, b"a").unwrap();
        let (folder, _) = snapshot(&next, &[photo.to_string_lossy().into_owned()]).unwrap();
        let mode = fs::metadata(&folder).unwrap().permissions().mode();
        assert_eq!(mode & 0o777, 0o700, "{mode:o}");
    }

    #[cfg(unix)]
    #[test]
    fn a_linked_source_is_not_copied() {
        let directory = tempfile::tempdir().unwrap();
        let secret = directory.path().join("secret.png");
        fs::write(&secret, b"secret").unwrap();
        let link = directory.path().join("link.png");
        std::os::unix::fs::symlink(&secret, &link).unwrap();
        let next = directory.path().join("next");
        assert!(snapshot(&next, &[link.to_string_lossy().into_owned()]).is_err());
    }

    #[cfg(unix)]
    #[test]
    fn the_sweep_removes_what_nothing_names_and_never_follows_a_link() {
        let directory = tempfile::tempdir().unwrap();
        let next = directory.path().join("next");
        let outside = directory.path().join("outside");
        fs::create_dir_all(&outside).unwrap();
        fs::write(outside.join("keep.png"), b"mine").unwrap();
        let photo = directory.path().join("a.png");
        fs::write(&photo, b"a").unwrap();
        let (kept, copies) = snapshot(&next, &[photo.to_string_lossy().into_owned()]).unwrap();
        let (gone, _) = snapshot(&next, &[photo.to_string_lossy().into_owned()]).unwrap();
        let root = copies_root(&next);
        std::os::unix::fs::symlink(&outside, root.join("link")).unwrap();
        fs::write(root.join("stray"), b"x").unwrap();
        let request = serde_json::json!({"type": "edit_job_request",
            "data": {"reference_paths": copies}});
        // A queue row naming a folder outside keeps nothing there and removes nothing there.
        let hostile = serde_json::json!({"type": "edit_job_request",
            "data": {"reference_paths": [outside.join("keep.png")]}});
        sweep(&next, &named_folders([&request, &hostile]));
        assert!(kept.is_dir());
        assert!(!gone.exists());
        assert!(!root.join("link").exists());
        assert!(!root.join("stray").exists());
        assert_eq!(fs::read(outside.join("keep.png")).unwrap(), b"mine");
        // A root that is a link to another folder is neither swept nor used.
        let other_next = directory.path().join("other-next");
        fs::create_dir_all(&other_next).unwrap();
        std::os::unix::fs::symlink(&outside, copies_root(&other_next)).unwrap();
        sweep(&other_next, &HashSet::new());
        assert!(outside.join("keep.png").is_file());
        assert!(!is_copy(&other_next, &outside.join("keep.png")));
        assert!(snapshot(&other_next, &[photo.to_string_lossy().into_owned()]).is_err());
    }
}
