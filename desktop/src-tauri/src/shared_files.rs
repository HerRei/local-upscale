//! Files the catalog lists under more than one model family (the same bytes, the same
//! SHA-256): the Qwen3-VL encoder, the FLUX.2 / Qwen Image / SeedVR2 VAEs. The host keeps one
//! folder per family, so a user of both families would store them twice. When a file is about
//! to be downloaded and a verified copy is already in another family's folder, the second
//! family gets a hard link to it (a local copy where the folder's drive cannot link), so the
//! bytes are stored and downloaded once and every family folder still holds the file under
//! its own name. Removing one family removes its name only; the other keeps working.
use std::{
    collections::{HashMap, HashSet},
    path::{Path, PathBuf},
    sync::atomic::{AtomicU64, Ordering},
};

use crate::{
    catalog::{safe_model_filename, verified_file},
    state::{lock, AppState},
    types::{CatalogManifest, ModelFile},
};

/// One file the catalog places in a family folder.
#[derive(Clone, Debug, PartialEq, Eq, PartialOrd, Ord)]
pub(crate) struct KnownFile {
    pub family: String,
    pub filename: String,
    pub size_bytes: u64,
    pub sha256: String,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) enum LinkKind {
    /// Both names are one file on disk.
    Hard,
    /// The drive could not link the two folders, so the bytes were copied on this computer.
    Copy,
}

/// Every family file of the editing catalog and of the catalog's bundles.
pub(crate) fn known_files_in(catalog: &CatalogManifest) -> Vec<KnownFile> {
    let mut known = Vec::new();
    let mut add = |family: &str, file: &ModelFile| {
        if safe_model_filename(family).is_ok() && safe_model_filename(&file.filename).is_ok() {
            known.push(KnownFile {
                family: family.to_owned(),
                filename: file.filename.clone(),
                size_bytes: file.size_bytes,
                sha256: file.sha256.to_ascii_lowercase(),
            });
        }
    };
    if let Ok(entries) = crate::editing::bundled_entries() {
        for model in entries.iter().filter(|model| !model.is_coming_soon()) {
            for file in &model.files {
                add(&model.family, file);
            }
        }
    }
    for bundle in crate::catalog::bundles(catalog) {
        for file in &bundle.files {
            add(&bundle.family, file);
        }
    }
    known.sort();
    known.dedup();
    known
}

/// The paths in other family folders that hold the same file (size and SHA-256) as `file`
/// in `family`. Nothing is read from them here.
pub(crate) fn sources_for(
    model_root: &Path,
    known: &[KnownFile],
    family: &str,
    file: &ModelFile,
) -> Vec<PathBuf> {
    known
        .iter()
        .filter(|other| {
            other.family != family
                && other.size_bytes == file.size_bytes
                && other.sha256.eq_ignore_ascii_case(&file.sha256)
        })
        .map(|other| model_root.join(&other.family).join(&other.filename))
        .collect()
}

/// `sources_for` the file about to be downloaded to `destination`, which must be a family
/// file directly under the model folder (a single-file model has no other family).
pub(crate) fn sources_for_destination(
    state: &AppState,
    destination: &Path,
    size_bytes: u64,
    sha256: &str,
) -> Vec<PathBuf> {
    let model_root = state.model_root();
    let (Some(folder), Some(filename)) = (destination.parent(), destination.file_name()) else {
        return Vec::new();
    };
    let (Some(family), Some(filename)) = (
        folder.file_name().and_then(|name| name.to_str()),
        filename.to_str(),
    ) else {
        return Vec::new();
    };
    if folder.parent() != Some(model_root.as_path()) {
        return Vec::new();
    }
    let Ok(catalog) = lock(&state.catalog) else {
        return Vec::new();
    };
    let known = known_files_in(&catalog);
    let file = ModelFile {
        role: String::new(),
        filename: filename.to_owned(),
        size_bytes,
        sha256: sha256.to_owned(),
        download_url: String::new(),
    };
    sources_for(&model_root, &known, family, &file)
}

fn is_regular_file_of(path: &Path, size_bytes: u64) -> bool {
    std::fs::symlink_metadata(path)
        .is_ok_and(|meta| meta.file_type().is_file() && meta.len() == size_bytes)
}

/// Whether a file of the right size sits in another family's folder (not yet verified).
pub(crate) fn has_candidate(sources: &[PathBuf], size_bytes: u64) -> bool {
    sources
        .iter()
        .any(|source| is_regular_file_of(source, size_bytes))
}

fn nearest_existing_dir(destination: &Path) -> Option<&Path> {
    let mut dir = destination.parent();
    while let Some(candidate) = dir {
        if candidate.is_dir() {
            return Some(candidate);
        }
        dir = candidate.parent();
    }
    None
}

/// Whether `destination` can be hard-linked from an existing candidate in `sources`
/// without allocating a second copy's bytes on disk.
pub(crate) fn can_hard_link(sources: &[PathBuf], destination: &Path, size_bytes: u64) -> bool {
    static PROBE_COUNTER: AtomicU64 = AtomicU64::new(0);
    let Some(probe_dir) = nearest_existing_dir(destination) else {
        return false;
    };
    let pid = std::process::id();
    for source in sources {
        if !is_regular_file_of(source, size_bytes) {
            continue;
        }
        let id = PROBE_COUNTER.fetch_add(1, Ordering::Relaxed);
        let probe = probe_dir.join(format!(".localsr-link-probe-{pid}-{id}"));
        if probe.symlink_metadata().is_ok() {
            continue;
        }
        if try_hard_link(source, &probe).is_ok() {
            let _ = std::fs::remove_file(&probe);
            return true;
        }
    }
    false
}

/// Put a verified copy of the file at `temporary`: a hard link to the first source whose
/// bytes hash to `sha256`, else a local copy of it (copy-on-write where the drive has it)
/// once `check_copy_room` confirms free disk space for the copied bytes.
/// What is left at `temporary` has been hashed after it was made, so it is exactly the file
/// the catalog pins; a source that does not hash to it (damaged, or half written) is left
/// alone and never used. Blocking: it reads the whole file.
pub(crate) fn link_verified_checked<E>(
    sources: &[PathBuf],
    temporary: &Path,
    size_bytes: u64,
    sha256: &str,
    mut check_copy_room: impl FnMut() -> Result<(), E>,
) -> Result<Option<LinkKind>, E> {
    link_verified_inner(
        sources,
        temporary,
        size_bytes,
        sha256,
        |path| std::fs::remove_file(path),
        &mut check_copy_room,
    )
}

#[cfg(test)]
pub(crate) fn link_verified(
    sources: &[PathBuf],
    temporary: &Path,
    size_bytes: u64,
    sha256: &str,
) -> Option<LinkKind> {
    link_verified_with(sources, temporary, size_bytes, sha256, |path| {
        std::fs::remove_file(path)
    })
}

#[cfg(test)]
fn no_hard_link_dirs() -> &'static std::sync::Mutex<Vec<PathBuf>> {
    static DIRS: std::sync::OnceLock<std::sync::Mutex<Vec<PathBuf>>> = std::sync::OnceLock::new();
    DIRS.get_or_init(|| std::sync::Mutex::new(Vec::new()))
}

#[cfg(test)]
pub(crate) fn disable_hard_links_under(root: &Path) {
    no_hard_link_dirs()
        .lock()
        .unwrap_or_else(|poisoned| poisoned.into_inner())
        .push(root.to_path_buf());
}

fn try_hard_link(source: &Path, link: &Path) -> std::io::Result<()> {
    #[cfg(test)]
    {
        let blocked = no_hard_link_dirs()
            .lock()
            .unwrap_or_else(|poisoned| poisoned.into_inner())
            .iter()
            .any(|dir| link.starts_with(dir) || source.starts_with(dir));
        if blocked {
            return Err(std::io::Error::new(
                std::io::ErrorKind::Unsupported,
                "hard links unsupported on test drive",
            ));
        }
    }
    std::fs::hard_link(source, link)
}

#[cfg(test)]
fn link_verified_with(
    sources: &[PathBuf],
    temporary: &Path,
    size_bytes: u64,
    sha256: &str,
    remove: impl Fn(&Path) -> std::io::Result<()>,
) -> Option<LinkKind> {
    let mut allow_copy = || Ok::<(), ()>(());
    link_verified_inner(
        sources,
        temporary,
        size_bytes,
        sha256,
        remove,
        &mut allow_copy,
    )
    .ok()
    .flatten()
}

fn link_verified_inner<E>(
    sources: &[PathBuf],
    temporary: &Path,
    size_bytes: u64,
    sha256: &str,
    remove: impl Fn(&Path) -> std::io::Result<()>,
    check_copy_room: &mut dyn FnMut() -> Result<(), E>,
) -> Result<Option<LinkKind>, E> {
    let mut copy_candidates = Vec::new();
    for source in sources {
        if !is_regular_file_of(source, size_bytes) {
            continue;
        }
        let _ = remove(temporary);
        if temporary.symlink_metadata().is_ok() {
            // A leftover that cannot be removed may itself be a hard link to another family's
            // copy; copying onto it would truncate that copy. Fall back to a normal download.
            return Ok(None);
        }
        if try_hard_link(source, temporary).is_ok() {
            if verified_file(temporary, size_bytes, sha256) {
                return Ok(Some(LinkKind::Hard));
            }
            let _ = std::fs::remove_file(temporary);
        } else {
            copy_candidates.push(source);
        }
    }
    if copy_candidates.is_empty() {
        return Ok(None);
    }
    // No link to be had (another drive, a drive without links): require room for the copied
    // bytes before copying, and only copy from a source whose contents hash to `sha256`.
    check_copy_room()?;
    for source in copy_candidates {
        if !verified_file(source, size_bytes, sha256) {
            continue;
        }
        let _ = remove(temporary);
        if temporary.symlink_metadata().is_ok() {
            return Ok(None);
        }
        if reflink_copy::reflink_or_copy(source, temporary).is_err() {
            let _ = std::fs::remove_file(temporary);
            continue;
        }
        if verified_file(temporary, size_bytes, sha256) {
            return Ok(Some(LinkKind::Copy));
        }
        let _ = std::fs::remove_file(temporary);
    }
    Ok(None)
}

/// The installed catalog files that are one file on disk under more than one family folder:
/// `family/filename` to the SHA-256. The window counts each of these files once.
pub(crate) fn linked_files(model_root: &Path, known: &[KnownFile]) -> HashMap<String, String> {
    let mut families_of: HashMap<(&str, u64), HashSet<&str>> = HashMap::new();
    for file in known {
        families_of
            .entry((file.sha256.as_str(), file.size_bytes))
            .or_default()
            .insert(file.family.as_str());
    }
    let mut by_file: HashMap<(&str, u64), Vec<(String, same_file::Handle)>> = HashMap::new();
    for file in known {
        if families_of[&(file.sha256.as_str(), file.size_bytes)].len() < 2 {
            continue;
        }
        let path = model_root.join(&file.family).join(&file.filename);
        if !is_regular_file_of(&path, file.size_bytes) {
            continue;
        }
        let Ok(handle) = same_file::Handle::from_path(&path) else {
            continue;
        };
        by_file
            .entry((file.sha256.as_str(), file.size_bytes))
            .or_default()
            .push((format!("{}/{}", file.family, file.filename), handle));
    }
    let mut linked = HashMap::new();
    for ((sha256, _), paths) in by_file {
        for (index, (key, handle)) in paths.iter().enumerate() {
            let shared = paths
                .iter()
                .enumerate()
                .any(|(other, (_, candidate))| other != index && candidate == handle);
            if shared {
                linked.insert(key.clone(), sha256.to_owned());
            }
        }
    }
    linked
}

#[cfg(test)]
mod tests {
    use super::*;
    use sha2::{Digest, Sha256};

    fn sha(bytes: &[u8]) -> String {
        Sha256::digest(bytes)
            .iter()
            .map(|b| format!("{b:02x}"))
            .collect()
    }

    fn known(family: &str, name: &str, bytes: &[u8]) -> KnownFile {
        KnownFile {
            family: family.into(),
            filename: name.into(),
            size_bytes: bytes.len() as u64,
            sha256: sha(bytes),
        }
    }

    fn model_file(name: &str, bytes: &[u8]) -> ModelFile {
        ModelFile {
            role: "vae".into(),
            filename: name.into(),
            size_bytes: bytes.len() as u64,
            sha256: sha(bytes),
            download_url: String::new(),
        }
    }

    #[test]
    fn a_verified_file_in_another_family_is_linked_and_the_link_is_hashed() {
        let root = tempfile::tempdir().unwrap();
        let bytes = b"shared vae weights";
        std::fs::create_dir_all(root.path().join("a")).unwrap();
        std::fs::write(root.path().join("a/vae.bin"), bytes).unwrap();
        let known = vec![known("a", "vae.bin", bytes), known("b", "vae.bin", bytes)];
        let sources = sources_for(root.path(), &known, "b", &model_file("vae.bin", bytes));
        assert_eq!(sources, vec![root.path().join("a/vae.bin")]);
        assert!(has_candidate(&sources, bytes.len() as u64));
        std::fs::create_dir_all(root.path().join("b")).unwrap();
        let temporary = root.path().join("b/vae.bin.link");
        let kind = link_verified(&sources, &temporary, bytes.len() as u64, &sha(bytes));
        assert_eq!(kind, Some(LinkKind::Hard));
        assert_eq!(std::fs::read(&temporary).unwrap(), bytes);
        assert!(same_file::is_same_file(&temporary, root.path().join("a/vae.bin")).unwrap());
    }

    #[test]
    fn a_corrupt_source_is_never_linked() {
        let root = tempfile::tempdir().unwrap();
        let bytes = b"shared vae weights";
        std::fs::create_dir_all(root.path().join("a")).unwrap();
        std::fs::create_dir_all(root.path().join("b")).unwrap();
        // Same size, other bytes.
        std::fs::write(root.path().join("a/vae.bin"), b"shared vae weighTS").unwrap();
        let sources = vec![root.path().join("a/vae.bin")];
        let temporary = root.path().join("b/vae.bin.link");
        assert_eq!(
            link_verified(&sources, &temporary, bytes.len() as u64, &sha(bytes)),
            None
        );
        assert!(!temporary.exists());
        // The corrupt source itself is left alone.
        assert_eq!(
            std::fs::read(root.path().join("a/vae.bin")).unwrap(),
            b"shared vae weighTS"
        );
    }

    #[test]
    fn a_missing_wrong_sized_or_linked_part_file_is_no_source() {
        let root = tempfile::tempdir().unwrap();
        let bytes = b"abcdef";
        std::fs::create_dir_all(root.path().join("a")).unwrap();
        std::fs::write(root.path().join("a/short.bin"), b"abc").unwrap();
        let known = vec![
            known("a", "short.bin", b"abcdef"),
            known("a", "gone.bin", b"abcdef"),
            known("b", "x.bin", bytes),
        ];
        let sources = sources_for(root.path(), &known, "b", &model_file("x.bin", bytes));
        assert!(!has_candidate(&sources, bytes.len() as u64));
        let temporary = root.path().join("b/x.bin.link");
        std::fs::create_dir_all(root.path().join("b")).unwrap();
        assert_eq!(
            link_verified(&sources, &temporary, bytes.len() as u64, &sha(bytes)),
            None
        );
    }

    #[test]
    fn only_files_that_are_one_file_on_disk_are_reported_as_linked() {
        let root = tempfile::tempdir().unwrap();
        let bytes = b"0123456789";
        for family in ["a", "b", "c"] {
            std::fs::create_dir_all(root.path().join(family)).unwrap();
        }
        std::fs::write(root.path().join("a/v.bin"), bytes).unwrap();
        std::fs::hard_link(root.path().join("a/v.bin"), root.path().join("b/v.bin")).unwrap();
        // An older install: its own copy, not a link.
        std::fs::write(root.path().join("c/v.bin"), bytes).unwrap();
        let all = vec![
            known("a", "v.bin", bytes),
            known("b", "v.bin", bytes),
            known("c", "v.bin", bytes),
        ];
        let keys = |files: &[KnownFile]| {
            let mut keys: Vec<String> = linked_files(root.path(), files).into_keys().collect();
            keys.sort();
            keys
        };
        assert_eq!(keys(&all[..2]), vec!["a/v.bin", "b/v.bin"]);
        // The separate copy is its own file: it costs its own space.
        assert_eq!(keys(&all), vec!["a/v.bin", "b/v.bin"]);
        assert!(keys(&[all[0].clone(), all[2].clone()]).is_empty());
    }

    #[test]
    fn a_leftover_link_that_cannot_be_removed_never_truncates_its_source() {
        let root = tempfile::tempdir().unwrap();
        let bytes = b"shared vae bytes";
        std::fs::create_dir_all(root.path().join("a")).unwrap();
        std::fs::create_dir_all(root.path().join("b")).unwrap();
        let source = root.path().join("a/v.bin");
        std::fs::write(&source, bytes).unwrap();
        // A crash left b/v.bin.link as a hard link to a/v.bin, and removing it fails (a
        // read-only folder, a file in use): copying onto it would truncate a/v.bin.
        let temporary = root.path().join("b/v.bin.link");
        std::fs::hard_link(&source, &temporary).unwrap();
        let outcome = link_verified_with(
            std::slice::from_ref(&source),
            &temporary,
            bytes.len() as u64,
            &sha(bytes),
            |_| Err(std::io::Error::other("cannot remove")),
        );
        assert_eq!(outcome, None);
        assert_eq!(std::fs::read(&source).unwrap(), bytes);
        assert_eq!(std::fs::read(&temporary).unwrap(), bytes);
    }

    #[test]
    fn removing_one_family_keeps_the_other_family_file_working() {
        let root = tempfile::tempdir().unwrap();
        let bytes = b"encoder bytes";
        std::fs::create_dir_all(root.path().join("a")).unwrap();
        std::fs::create_dir_all(root.path().join("b")).unwrap();
        std::fs::write(root.path().join("a/e.bin"), bytes).unwrap();
        let sources = vec![root.path().join("a/e.bin")];
        let temporary = root.path().join("b/e.bin.link");
        assert!(link_verified(&sources, &temporary, bytes.len() as u64, &sha(bytes)).is_some());
        std::fs::rename(&temporary, root.path().join("b/e.bin")).unwrap();
        std::fs::remove_file(root.path().join("a/e.bin")).unwrap();
        assert!(verified_file(
            &root.path().join("b/e.bin"),
            bytes.len() as u64,
            &sha(bytes)
        ));
        // And the other way round.
        std::fs::write(root.path().join("a/e.bin"), bytes).unwrap();
        let sources = vec![root.path().join("b/e.bin")];
        std::fs::remove_file(root.path().join("a/e.bin")).unwrap();
        let again = root.path().join("a/e.bin.link");
        assert!(link_verified(&sources, &again, bytes.len() as u64, &sha(bytes)).is_some());
        std::fs::remove_file(root.path().join("b/e.bin")).unwrap();
        assert_eq!(std::fs::read(&again).unwrap(), bytes);
    }

    #[test]
    fn copy_fallback_checks_disk_room_before_writing_to_a_drive_without_hard_links() {
        let root = tempfile::tempdir().unwrap();
        let bytes = b"shared vae bytes on exfat";
        std::fs::create_dir_all(root.path().join("a")).unwrap();
        std::fs::create_dir_all(root.path().join("b")).unwrap();
        let source = root.path().join("a/vae.bin");
        let destination = root.path().join("b/vae.bin");
        let temporary = root.path().join("b/vae.bin.link");
        std::fs::write(&source, bytes).unwrap();
        let sources = vec![source];

        assert!(can_hard_link(&sources, &destination, bytes.len() as u64));
        disable_hard_links_under(root.path());
        assert!(!can_hard_link(&sources, &destination, bytes.len() as u64));

        let refused = link_verified_checked(
            &sources,
            &temporary,
            bytes.len() as u64,
            &sha(bytes),
            || Err("not enough disk space"),
        );
        assert_eq!(refused, Err("not enough disk space"));
        assert!(!temporary.exists());

        let copied = link_verified_checked(
            &sources,
            &temporary,
            bytes.len() as u64,
            &sha(bytes),
            || Ok::<(), &'static str>(()),
        );
        assert_eq!(copied, Ok(Some(LinkKind::Copy)));
        assert_eq!(std::fs::read(&temporary).unwrap(), bytes);
    }
}
