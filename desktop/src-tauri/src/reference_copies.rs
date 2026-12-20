//! Copies of the reference images an edit was queued with (EQ H-3).
//!
//! The reference list changes while edits wait: the person adds and removes images, and may
//! move or delete the files. An edit is queued with copies the host makes in a folder of its
//! own, `<next_root>/edit-refs/<one folder per Start>/`, so it runs with the images it was
//! queued with, also after a restart, when the grants of the session are gone.
//!
//! The queue file is not trusted when a job is sent (`commands::check_queued_request`): a
//! reference it names is allowed only as media the person added or as a plain file in such a
//! folder (`is_copy`), never because the queue file names it. Copies are removed by listing
//! this folder (`sweep`); the queue file only says which folders are still needed.

use std::{
    collections::HashSet,
    ffi::{OsStr, OsString},
    fs,
    io::{self, Read, Write},
    path::{Path, PathBuf},
    sync::Mutex,
};

use sha2::{Digest, Sha256};

use crate::{
    error::{AppError, AppResult},
    state::lock,
    verified_dir::{FileIdentity, VerifiedDirHandle},
};

/// The folder the host keeps the copies in.
pub fn copies_root(next_root: &Path) -> PathBuf {
    next_root.join("edit-refs")
}

/// Snapshots being copied or awaiting queue admission. Sweep holds this lock for the
/// directory walk, but the copy itself holds neither this lock nor the scheduler lock.
#[derive(Default)]
pub struct ReferenceCopies {
    pending: Mutex<HashSet<OsString>>,
}

pub struct Snapshot<'a> {
    pending: &'a Mutex<HashSet<OsString>>,
    root: VerifiedDirHandle,
    name: String,
    folder_identity: FileIdentity,
    pub paths: Vec<String>,
    admitted: bool,
}

impl Snapshot<'_> {
    pub fn admit(mut self) {
        self.admitted = true;
    }
}

impl Drop for Snapshot<'_> {
    fn drop(&mut self) {
        if !self.admitted {
            if let Err(error) = self
                .root
                .remove_child_dir_tree(&self.name, Some(self.folder_identity))
            {
                eprintln!("LocalSR could not remove unfinished reference copies: {error}");
            }
        }
        if let Ok(mut pending) = self.pending.lock() {
            pending.remove(OsStr::new(&self.name));
        }
    }
}

impl ReferenceCopies {
    /// Copy the authorized originals in order into a private folder. The caller keeps this
    /// reservation until the queue transaction succeeds; on error the folder is removed.
    pub fn snapshot(
        &self,
        next_root: &Path,
        originals: &[(PathBuf, fs::File)],
    ) -> AppResult<Snapshot<'_>> {
        let path = copies_root(next_root);
        let root = VerifiedDirHandle::open_or_create_private(&path)?;
        let name = uuid::Uuid::new_v4().to_string();
        let folder = {
            let mut pending = lock(&self.pending)?;
            let folder = root.create_subdir(&name, 0o700)?;
            pending.insert(OsString::from(&name));
            folder
        };
        let mut snapshot = Snapshot {
            pending: &self.pending,
            root,
            name,
            folder_identity: folder.identity(),
            paths: Vec::with_capacity(originals.len()),
            admitted: false,
        };
        let written_folder = path.join(&snapshot.name);
        for (index, (original, source)) in originals.iter().enumerate() {
            let name = copy_one(&folder, index, original, source)?;
            snapshot
                .paths
                .push(written_folder.join(name).to_string_lossy().into_owned());
        }
        Ok(snapshot)
    }

    /// Use one no-follow handle for the root and keep any snapshots still being admitted.
    pub fn sweep(&self, next_root: &Path, keep: &HashSet<OsString>) {
        let Ok(pending) = self.pending.lock() else {
            return;
        };
        let root = copies_root(next_root);
        let Ok(directory) = VerifiedDirHandle::open_existing_for_sweep(&root) else {
            return;
        };
        if let Err(error) =
            directory.sweep_children(&|name| keep.contains(name) || pending.contains(name))
        {
            eprintln!("LocalSR could not sweep reference copies in {root:?}: {error}");
        }
    }
}

/// Open the authorized path through a no-follow parent handle. The snapshot reads from the
/// same descriptor even if the file or directory moves before the copy finishes.
pub fn open_original(original: &Path) -> io::Result<(PathBuf, fs::File)> {
    let invalid = || io::Error::new(io::ErrorKind::InvalidInput, "invalid reference path");
    let parent = original.parent().ok_or_else(invalid)?;
    let name = original
        .file_name()
        .and_then(OsStr::to_str)
        .ok_or_else(invalid)?;
    let directory = VerifiedDirHandle::open_existing(parent)?;
    let file = directory.open_media_file_ro(name)?;
    let canonical = directory.canonical_path_of_open_file(name, &file)?;
    Ok((canonical, file))
}

fn copy_one(
    folder: &VerifiedDirHandle,
    index: usize,
    original: &Path,
    mut source: &fs::File,
) -> AppResult<String> {
    let name = original.file_name().unwrap_or_default().to_string_lossy();
    let failed = |error: io::Error| {
        AppError::Validation(format!("Could not copy the reference {name}: {error}"))
    };
    let extension: String = original
        .extension()
        .map(|ext| ext.to_string_lossy().to_ascii_lowercase())
        .filter(|ext| {
            (1..=8).contains(&ext.len()) && ext.chars().all(|c| c.is_ascii_alphanumeric())
        })
        .unwrap_or_else(|| "img".into());
    let partial = format!("{index}.part");
    let (mut target, _) = folder.create_new_rw_file(&partial).map_err(failed)?;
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
    let name = format!("{index}-{short}.{extension}");
    folder
        .rename_child_file(&partial, &target, &name)
        .map_err(failed)?;
    Ok(name)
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

/// Collect only folder names to keep, including requests from a portable drive whose
/// mount path has changed. Deletion is anchored to the verified snapshot root.
pub fn named_folders<'a>(
    requests: impl IntoIterator<Item = &'a serde_json::Value>,
) -> HashSet<OsString> {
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
            (folder.parent()?.file_name()? == OsStr::new("edit-refs"))
                .then(|| folder.file_name().map(ToOwned::to_owned))
                .flatten()
        })
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn snapshot(next: &Path, originals: &[String]) -> AppResult<(PathBuf, Vec<String>)> {
        let originals = originals
            .iter()
            .map(|original| open_original(Path::new(original)))
            .collect::<io::Result<Vec<_>>>()?;
        let copies = ReferenceCopies::default();
        let snapshot = copies.snapshot(next, &originals)?;
        let folder = copies_root(next).join(&snapshot.name);
        let paths = snapshot.paths.clone();
        snapshot.admit();
        Ok((folder, paths))
    }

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
        let readable = open_original(&good).unwrap();
        let write_only = directory.path().join("write-only.png");
        let unreadable = fs::File::create(&write_only).unwrap();
        let copies = ReferenceCopies::default();
        let error = copies
            .snapshot(&next, &[readable, (write_only, unreadable)])
            .err()
            .unwrap()
            .to_string();
        assert!(
            error.starts_with("Could not copy the reference write-only.png"),
            "{error}"
        );
        assert_eq!(fs::read_dir(copies_root(&next)).unwrap().count(), 0);
    }

    #[cfg(unix)]
    #[test]
    fn host_security_snapshot_reads_the_open_original_after_it_moves() {
        let directory = tempfile::tempdir().unwrap();
        let original = directory.path().join("image.png");
        fs::write(&original, b"selected photo").unwrap();
        let opened = open_original(&original).unwrap();
        fs::rename(&original, directory.path().join("renamed.png")).unwrap();

        let copies = ReferenceCopies::default();
        let snapshot = copies.snapshot(directory.path(), &[opened]).unwrap();
        assert_eq!(fs::read(&snapshot.paths[0]).unwrap(), b"selected photo");
    }

    #[test]
    fn dropping_an_unadmitted_snapshot_removes_its_copies() {
        let directory = tempfile::tempdir().unwrap();
        let next = directory.path().join("next");
        let original = directory.path().join("a.png");
        fs::write(&original, b"a").unwrap();
        let opened = open_original(&original).unwrap();
        let copies = ReferenceCopies::default();
        let snapshot = copies.snapshot(&next, &[opened]).unwrap();
        copies.sweep(&next, &HashSet::new());
        assert!(Path::new(&snapshot.paths[0]).is_file());
        drop(snapshot);
        assert_eq!(fs::read_dir(copies_root(&next)).unwrap().count(), 0);
    }

    #[test]
    fn sweep_removes_unreferenced_snapshots_and_keeps_named_ones() {
        let directory = tempfile::tempdir().unwrap();
        let next = directory.path().join("next");
        let photo = directory.path().join("a.png");
        fs::write(&photo, b"a").unwrap();
        let originals = [photo.to_string_lossy().into_owned()];
        let (kept, paths) = snapshot(&next, &originals).unwrap();
        let (gone, _) = snapshot(&next, &originals).unwrap();
        let request = serde_json::json!({"data": {"reference_paths": paths}});
        ReferenceCopies::default().sweep(&next, &named_folders([&request]));
        assert!(Path::new(paths[0].as_str()).is_file());
        assert!(!gone.exists());
        assert!(kept.is_dir());
        assert_eq!(fs::read(photo).unwrap(), b"a");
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
    fn host_security_sweep_leaves_a_linked_root_and_its_target_alone() {
        let directory = tempfile::tempdir().unwrap();
        let target = directory.path().join("elsewhere");
        fs::create_dir(&target).unwrap();
        fs::write(target.join("keep.png"), b"keep").unwrap();
        let root = copies_root(directory.path());
        std::os::unix::fs::symlink(&target, &root).unwrap();
        ReferenceCopies::default().sweep(directory.path(), &HashSet::new());
        assert!(fs::symlink_metadata(root).unwrap().is_symlink());
        assert_eq!(fs::read(target.join("keep.png")).unwrap(), b"keep");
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
        ReferenceCopies::default().sweep(&next, &named_folders([&request, &hostile]));
        assert!(kept.is_dir());
        assert!(!gone.exists());
        assert!(!root.join("link").exists());
        assert!(!root.join("stray").exists());
        assert_eq!(fs::read(outside.join("keep.png")).unwrap(), b"mine");
        // A root that is a link to another folder is neither swept nor used.
        let other_next = directory.path().join("other-next");
        fs::create_dir_all(&other_next).unwrap();
        std::os::unix::fs::symlink(&outside, copies_root(&other_next)).unwrap();
        ReferenceCopies::default().sweep(&other_next, &HashSet::new());
        assert!(outside.join("keep.png").is_file());
        assert!(!is_copy(&other_next, &outside.join("keep.png")));
        assert!(snapshot(&other_next, &[photo.to_string_lossy().into_owned()]).is_err());
    }
}
