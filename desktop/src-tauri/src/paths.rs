use std::path::{Path, PathBuf};

use directories::{BaseDirs, UserDirs};

use crate::{
    error::{AppError, AppResult},
    portable_copy::PortableCopy,
};

#[derive(Clone, Debug)]
pub struct AppPaths {
    pub next_root: PathBuf,
    pub model_root: PathBuf,
    pub database: PathBuf,
    pub settings: PathBuf,
    pub benchmark: PathBuf,
    pub work_root: PathBuf,
    pub preview_root: PathBuf,
    /// The clips of video sections (`start_jobs` with a `video_range`). They are caches, so the
    /// cache cleanup removes them (`cache_cleanup::entries`).
    pub sections_root: PathBuf,
    pub legacy_settings: PathBuf,
    pub default_output: PathBuf,
    /// The folder whose `LocalSR` folder holds LocalSR's caches (the previews, the
    /// engine's compiled programs and checks): the account's cache folder, or the
    /// portable data folder's `cache`.
    pub cache_base: PathBuf,
    /// The portable copy this is, when a marker beside the app says so (`portable_copy.rs`).
    pub portable_copy: Option<PortableCopy>,
    #[cfg(debug_assertions)]
    pub repo_root: PathBuf,
}

impl AppPaths {
    pub fn discover() -> AppResult<Self> {
        let base =
            BaseDirs::new().ok_or_else(|| AppError::Config("home directory unavailable".into()))?;
        let default_output = UserDirs::new()
            .and_then(|dirs| dirs.desktop_dir().map(Path::to_path_buf))
            .unwrap_or_else(|| base.home_dir().to_path_buf());
        let copy = crate::portable_copy::current().cloned();
        // A portable copy that cannot write beside itself never uses the account's folders.
        if let Some(reason) = copy.as_ref().and_then(|copy| copy.read_only.as_ref()) {
            return Err(AppError::Config(format!(
                "LocalSR cannot write to its portable folder: {reason}"
            )));
        }
        let paths = Self::laid_out(
            copy,
            base.data_local_dir(),
            base.cache_dir(),
            default_output,
        )?;
        std::fs::create_dir_all(&paths.next_root)?;
        std::fs::create_dir_all(&paths.model_root)?;
        std::fs::create_dir_all(&paths.work_root)?;
        std::fs::create_dir_all(&paths.preview_root)?;
        Ok(paths)
    }

    /// Where every file goes, the one place that decides it. Normally in the account's
    /// folders: `<local data>/LocalSR` (`next`, `models`) and `<cache>/LocalSR`. In a portable
    /// copy the data folder takes the place of `<local data>/LocalSR` and its `cache` the
    /// place of `<cache>`. A portable copy that cannot write to its data folder gets no
    /// paths at all: it stops at start (`portable_copy::start_problem`).
    pub(crate) fn laid_out(
        portable_copy: Option<PortableCopy>,
        data_local: &Path,
        cache: &Path,
        default_output: PathBuf,
    ) -> AppResult<Self> {
        let (shared_root, cache_base) = match portable_copy.as_ref() {
            Some(copy) if !copy.writable() => {
                return Err(AppError::Config(format!(
                    "LocalSR cannot write to its portable folder {}",
                    copy.data.display()
                )))
            }
            Some(copy) => (copy.data.clone(), copy.cache_base()),
            None => (data_local.join("LocalSR"), cache.to_path_buf()),
        };
        let next_root = shared_root.join("next");
        #[cfg(debug_assertions)]
        let repo_root = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
            .parent()
            .and_then(Path::parent)
            .ok_or_else(|| AppError::Config("repository path could not be resolved".into()))?
            .to_path_buf();
        Ok(Self {
            database: next_root.join("queue.sqlite3"),
            settings: next_root.join("settings.json"),
            benchmark: next_root.join("benchmark-latest.json"),
            work_root: next_root.join("work"),
            preview_root: cache_base.join("LocalSR").join("previews"),
            sections_root: cache_base.join("LocalSR").join("sections"),
            legacy_settings: shared_root.join("settings.json"),
            model_root: shared_root.join("models"),
            next_root,
            default_output,
            cache_base,
            portable_copy,
            #[cfg(debug_assertions)]
            repo_root,
        })
    }

    /// The data folder of a portable copy, where its profile lives. Then the model-approval
    /// key follows the rules for a folder that travels (`checkpoint_approvals`).
    pub(crate) fn portable_data(&self) -> Option<&Path> {
        self.portable_copy.as_ref().map(|copy| copy.data.as_path())
    }

    /// Whether this is a portable copy, which never replaces itself with an update.
    pub(crate) fn is_portable_copy(&self) -> bool {
        self.portable_copy.is_some()
    }

    /// App-managed payloads, caches, and staged updates under `%LOCALAPPDATA%\LocalSR`
    /// that uninstall removes without deleting user data.
    pub(crate) fn uninstall_cleanup_paths(&self, keep_shared: bool) -> UninstallCleanup {
        if self.is_portable_copy() {
            return UninstallCleanup::default();
        }
        let Some(shared_root) = self.model_root.parent() else {
            return UninstallCleanup::default();
        };
        let cache_root = self.cache_base.join("LocalSR");
        let mut recursive_dirs = vec![
            self.work_root.clone(),
            self.preview_root.clone(),
            self.sections_root.clone(),
            cache_root.join("gpu-checks"),
            cache_root.join("coreml"),
        ];
        let mut files = Vec::new();
        if !keep_shared {
            recursive_dirs.insert(0, self.next_root.join("updates"));
            recursive_dirs.insert(0, self.next_root.join("engines"));
            files.extend([
                self.next_root.join("active-engine.txt"),
                self.next_root.join("update-pending.json"),
                self.next_root.join("swap-journal.json"),
                self.next_root.join("engine-after-move.txt"),
                self.next_root.join("gpu-verdict.json"),
            ]);
        }
        let mut empty_dirs = vec![self.next_root.clone(), shared_root.to_path_buf()];
        if cache_root != shared_root {
            empty_dirs.push(cache_root);
        }
        UninstallCleanup {
            recursive_dirs,
            files,
            empty_dirs,
        }
    }
}

#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub(crate) struct UninstallCleanup {
    pub recursive_dirs: Vec<PathBuf>,
    pub files: Vec<PathBuf>,
    pub empty_dirs: Vec<PathBuf>,
}

/// Returns true if `path` is a symlink or (on Windows) any reparse point such as a directory
/// junction or mount point. Never follows `path`.
fn is_reparse_or_symlink(path: &Path) -> bool {
    let Ok(meta) = std::fs::symlink_metadata(path) else {
        return false;
    };
    if meta.file_type().is_symlink() {
        return true;
    }
    #[cfg(windows)]
    {
        use std::os::windows::fs::MetadataExt;
        const FILE_ATTRIBUTE_REPARSE_POINT: u32 = 0x0400;
        if (meta.file_attributes() & FILE_ATTRIBUTE_REPARSE_POINT) != 0 {
            return true;
        }
    }
    false
}

/// Normalize path components lexically (without following symlinks) for containment checks.
fn lexical_clean(path: &Path) -> PathBuf {
    use std::path::Component;
    let mut out = PathBuf::new();
    for component in path.components() {
        match component {
            Component::CurDir => {}
            Component::ParentDir => {
                out.pop();
            }
            other => out.push(other.as_os_str()),
        }
    }
    out
}

/// Case-insensitive on Windows, exact on Unix.
fn path_is_same_or_ancestor(candidate: &Path, target: &Path) -> bool {
    let cand = lexical_clean(candidate);
    let targ = lexical_clean(target);
    #[cfg(windows)]
    {
        let c: Vec<String> = cand
            .components()
            .map(|part| part.as_os_str().to_string_lossy().to_lowercase())
            .collect();
        let t: Vec<String> = targ
            .components()
            .map(|part| part.as_os_str().to_string_lossy().to_lowercase())
            .collect();
        !c.is_empty() && t.len() >= c.len() && t[..c.len()] == c[..]
    }
    #[cfg(not(windows))]
    {
        !cand.as_os_str().is_empty() && targ.starts_with(&cand)
    }
}

/// Verify that no component between `boundary` (exclusive) and `path` (inclusive) is a
/// symlink or Windows reparse point.
fn ancestors_inside_boundary_are_real(boundary: &Path, path: &Path) -> bool {
    let Ok(rel) = path.strip_prefix(boundary) else {
        return false;
    };
    let mut current = boundary.to_path_buf();
    if is_reparse_or_symlink(&current) {
        return false;
    }
    for component in rel.components() {
        current.push(component.as_os_str());
        if is_reparse_or_symlink(&current) {
            return false;
        }
    }
    true
}

fn overlaps_any_protected(candidate: &Path, protected: &[PathBuf]) -> bool {
    protected
        .iter()
        .any(|keep| path_is_same_or_ancestor(candidate, keep))
}

/// Remove a directory tree bottom-up without ever descending into a symlink or Windows
/// reparse point (junction/mount point) and without removing any path that equals or contains
/// a protected location.
fn remove_tree_no_reparse(root: &Path, boundary: &Path, protected: &[PathBuf]) {
    if !ancestors_inside_boundary_are_real(boundary, root) {
        return;
    }
    if overlaps_any_protected(root, protected) {
        // Descend only when `root` itself is an ancestor of a protected path (e.g. cleaning
        // `LocalSR` while keeping a user-configured output directory inside it).
        let Ok(meta) = std::fs::symlink_metadata(root) else {
            return;
        };
        if !meta.file_type().is_dir() || is_reparse_or_symlink(root) {
            return;
        }
        if let Ok(entries) = std::fs::read_dir(root) {
            for entry in entries.flatten() {
                let child = entry.path();
                if is_reparse_or_symlink(&child) {
                    continue;
                }
                if protected
                    .iter()
                    .any(|keep| path_is_same_or_ancestor(keep, &child))
                {
                    // Child is at or inside a protected directory: never delete.
                    continue;
                }
                remove_tree_no_reparse(&child, boundary, protected);
            }
        }
        return;
    }
    let Ok(meta) = std::fs::symlink_metadata(root) else {
        return;
    };
    if is_reparse_or_symlink(root) {
        return;
    }
    if meta.file_type().is_dir() {
        if let Ok(entries) = std::fs::read_dir(root) {
            for entry in entries.flatten() {
                let child = entry.path();
                if is_reparse_or_symlink(&child) {
                    continue;
                }
                remove_tree_no_reparse(&child, boundary, protected);
            }
        }
        let _ = std::fs::remove_dir(root);
    } else {
        let _ = std::fs::remove_file(root);
    }
}

fn remove_file_no_reparse(path: &Path, boundary: &Path, protected: &[PathBuf]) {
    if !ancestors_inside_boundary_are_real(boundary, path) {
        return;
    }
    if protected
        .iter()
        .any(|keep| path_is_same_or_ancestor(path, keep) || path_is_same_or_ancestor(keep, path))
    {
        return;
    }
    if let Ok(meta) = std::fs::symlink_metadata(path) {
        if meta.file_type().is_file() && !is_reparse_or_symlink(path) {
            let _ = std::fs::remove_file(path);
        }
    }
}

fn remove_empty_dir_no_reparse(dir: &Path, boundary: &Path) {
    if !ancestors_inside_boundary_are_real(boundary, dir) {
        return;
    }
    if let Ok(meta) = std::fs::symlink_metadata(dir) {
        if meta.file_type().is_dir() && !is_reparse_or_symlink(dir) {
            let _ = std::fs::remove_dir(dir);
        }
    }
}

/// Remove LocalSR's per-user runtime payloads and caches safely under the current user's
/// account. Never traverses symlinks or Windows junctions, never deletes user-configured
/// output or model directories, and preserves shared runtime state when `keep_shared` is set.
pub(crate) fn run_uninstall_cleanup(
    paths: &AppPaths,
    data_local_base: &Path,
    roaming_base: Option<&Path>,
    bundle_id: Option<&str>,
    delete_app_data: bool,
    keep_shared: bool,
) {
    if paths.is_portable_copy() {
        return;
    }
    let Some(shared_root) = paths.model_root.parent() else {
        return;
    };
    let cache_root = paths.cache_base.join("LocalSR");

    // Collect configured output folder from settings.json (and legacy settings.json) if present
    // so even a user who pointed outputs inside LocalSR's cache tree never loses finished media.
    let mut protected = vec![paths.default_output.clone()];
    let loaded = crate::settings::load(paths).0;
    if !loaded.output_directory.trim().is_empty() {
        protected.push(PathBuf::from(loaded.output_directory.trim()));
    }
    for candidate_file in [&paths.settings, &paths.legacy_settings] {
        if let Ok(raw) = std::fs::read_to_string(candidate_file) {
            if let Ok(json) = serde_json::from_str::<serde_json::Value>(&raw) {
                for dir in [
                    json.get("output_directory").and_then(|v| v.as_str()),
                    json.get("ui")
                        .and_then(|ui| ui.get("output_directory"))
                        .and_then(|v| v.as_str()),
                ]
                .into_iter()
                .flatten()
                {
                    if !dir.trim().is_empty() {
                        protected.push(PathBuf::from(dir.trim()));
                    }
                }
            }
        }
    }
    if !delete_app_data || keep_shared {
        protected.extend([
            paths.model_root.clone(),
            paths.settings.clone(),
            paths.legacy_settings.clone(),
            paths.database.clone(),
            paths.next_root.join("backups"),
            paths.next_root.join("found"),
            paths.next_root.join("masks"),
        ]);
    }

    if delete_app_data && !keep_shared {
        remove_tree_no_reparse(shared_root, data_local_base, &protected);
        if cache_root != shared_root {
            remove_tree_no_reparse(&cache_root, &paths.cache_base, &protected);
        }
        if let Some(id) = bundle_id
            .filter(|id| !id.is_empty() && !id.contains(['/', '\\']) && *id != "." && *id != "..")
        {
            remove_tree_no_reparse(&data_local_base.join(id), data_local_base, &protected);
            if let Some(roaming) = roaming_base {
                remove_tree_no_reparse(&roaming.join(id), roaming, &protected);
            }
        }
        return;
    }

    let cleanup = paths.uninstall_cleanup_paths(keep_shared);
    for dir in &cleanup.recursive_dirs {
        let boundary = if dir.starts_with(shared_root) {
            data_local_base
        } else {
            &paths.cache_base
        };
        remove_tree_no_reparse(dir, boundary, &protected);
    }
    for file in &cleanup.files {
        remove_file_no_reparse(file, data_local_base, &protected);
    }
    for dir in &cleanup.empty_dirs {
        let boundary = if dir.starts_with(shared_root) {
            data_local_base
        } else {
            &paths.cache_base
        };
        remove_empty_dir_no_reparse(dir, boundary);
    }
}

/// Handle `localsr-next --uninstall-cleanup [--delete-app-data] [--keep-shared] [--bundle-id <id>]`
/// invoked by the non-elevated CurrentUser Windows uninstaller before removing the host binary.
pub(crate) fn run_uninstall_cleanup_arguments(args: &[std::ffi::OsString]) -> Option<i32> {
    if args.get(1).and_then(|arg| arg.to_str()) != Some("--uninstall-cleanup") {
        return None;
    }
    let mut delete_app_data = false;
    let mut keep_shared = false;
    let mut bundle_id: Option<String> = None;
    let mut index = 2;
    while index < args.len() {
        match args[index].to_str() {
            Some("--delete-app-data") => delete_app_data = true,
            Some("--keep-shared") => keep_shared = true,
            Some("--bundle-id") => {
                if let Some(value) = args.get(index + 1).and_then(|v| v.to_str()) {
                    bundle_id = Some(value.to_owned());
                    index += 1;
                }
            }
            _ => {}
        }
        index += 1;
    }
    let Some(base) = BaseDirs::new() else {
        return Some(0);
    };
    let default_output = UserDirs::new()
        .and_then(|dirs| dirs.desktop_dir().map(Path::to_path_buf))
        .unwrap_or_else(|| base.home_dir().to_path_buf());
    // Do not create directories during uninstall: lay out paths directly without `discover()`.
    let copy = crate::portable_copy::current().cloned();
    if copy.is_some() {
        return Some(0);
    }
    if let Ok(paths) = AppPaths::laid_out(
        None,
        base.data_local_dir(),
        base.cache_dir(),
        default_output,
    ) {
        run_uninstall_cleanup(
            &paths,
            base.data_local_dir(),
            Some(base.data_dir()),
            bundle_id.as_deref(),
            delete_app_data,
            keep_shared,
        );
    }
    Some(0)
}

#[cfg(test)]
impl AppPaths {
    pub fn under(root: &Path) -> Self {
        let shared_root = root.join("LocalSR");
        let next_root = shared_root.join("next");
        Self {
            database: next_root.join("queue.sqlite3"),
            settings: next_root.join("settings.json"),
            benchmark: next_root.join("benchmark-latest.json"),
            work_root: next_root.join("work"),
            preview_root: shared_root.join("previews"),
            sections_root: root.join("LocalSR").join("sections"),
            legacy_settings: shared_root.join("settings.json"),
            model_root: shared_root.join("models"),
            default_output: root.join("output"),
            cache_base: root.to_path_buf(),
            portable_copy: None,
            #[cfg(debug_assertions)]
            repo_root: root.to_path_buf(),
            next_root,
        }
    }

    /// The profile of a portable copy of an app in `folder`.
    pub fn portable_under(folder: &Path) -> Self {
        std::fs::write(folder.join(crate::portable_copy::MARKER_FILE), b"").unwrap();
        let copy = crate::portable_copy::detect_in(folder).unwrap();
        Self::laid_out(
            Some(copy),
            &folder.join("account-data"),
            &folder.join("account-cache"),
            folder.join("output"),
        )
        .unwrap()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_account_folders_hold_everything_outside_portable_mode() {
        let paths = AppPaths::laid_out(
            None,
            Path::new("/home/u/.local/share"),
            Path::new("/home/u/.cache"),
            PathBuf::from("/home/u/Desktop"),
        )
        .unwrap();
        let shared = Path::new("/home/u/.local/share/LocalSR");
        assert_eq!(paths.next_root, shared.join("next"));
        assert_eq!(paths.model_root, shared.join("models"));
        assert_eq!(paths.database, shared.join("next/queue.sqlite3"));
        assert_eq!(paths.settings, shared.join("next/settings.json"));
        assert_eq!(paths.work_root, shared.join("next/work"));
        assert_eq!(paths.legacy_settings, shared.join("settings.json"));
        assert_eq!(paths.cache_base, Path::new("/home/u/.cache"));
        assert_eq!(
            paths.preview_root,
            Path::new("/home/u/.cache/LocalSR/previews")
        );
        assert!(!paths.is_portable_copy());
        assert_eq!(paths.portable_data(), None);
    }

    #[test]
    fn a_portable_profile_keeps_every_folder_inside_the_data_folder() {
        let folder = tempfile::tempdir().unwrap();
        let paths = AppPaths::portable_under(folder.path());
        let data = folder.path().join(crate::portable_copy::DATA_FOLDER);
        assert!(paths.is_portable_copy());
        assert_eq!(paths.portable_data(), Some(data.as_path()));
        for path in [
            &paths.next_root,
            &paths.model_root,
            &paths.database,
            &paths.settings,
            &paths.benchmark,
            &paths.work_root,
            &paths.preview_root,
            &paths.legacy_settings,
            &paths.cache_base,
        ] {
            assert!(path.starts_with(&data), "{} is outside", path.display());
        }
        assert_eq!(paths.next_root, data.join("next"));
        assert_eq!(paths.model_root, data.join("models"));
        assert_eq!(paths.preview_root, data.join("cache/LocalSR/previews"));
        // The output folder is the user's choice of where results go, not LocalSR's data.
        assert_eq!(paths.default_output, folder.path().join("output"));
    }

    #[test]
    fn a_portable_copy_that_cannot_write_gets_no_paths_and_never_the_account_folders() {
        let folder = tempfile::tempdir().unwrap();
        std::fs::write(folder.path().join(crate::portable_copy::MARKER_FILE), b"").unwrap();
        std::fs::write(
            folder.path().join(crate::portable_copy::DATA_FOLDER),
            b"a file",
        )
        .unwrap();
        let copy = crate::portable_copy::detect_in(folder.path()).unwrap();
        let account = tempfile::tempdir().unwrap();
        let error = AppPaths::laid_out(
            Some(copy),
            &account.path().join("data"),
            &account.path().join("cache"),
            account.path().join("Desktop"),
        )
        .unwrap_err();
        assert!(error.to_string().contains("cannot write"));
        assert_eq!(std::fs::read_dir(account.path()).unwrap().count(), 0);
    }

    #[test]
    fn uninstall_cleanup_paths_remove_runtime_payloads_and_caches_and_never_user_data_or_outputs() {
        let root = tempfile::tempdir().unwrap();
        let data_local = root.path().join("AppData/Local");
        let cache = root.path().join("AppData/Local");
        let user_output = root.path().join("Pictures/LocalSR Outputs");
        let paths = AppPaths::laid_out(None, &data_local, &cache, user_output.clone()).unwrap();
        let shared = data_local.join("LocalSR");

        let cleanup = paths.uninstall_cleanup_paths(false);
        assert!(cleanup
            .recursive_dirs
            .contains(&paths.next_root.join("engines")));
        assert!(cleanup
            .recursive_dirs
            .contains(&paths.next_root.join("updates")));
        assert!(cleanup.recursive_dirs.contains(&paths.work_root));
        assert!(cleanup.recursive_dirs.contains(&paths.preview_root));
        assert!(cleanup.recursive_dirs.contains(&paths.sections_root));
        assert!(cleanup.recursive_dirs.contains(&shared.join("gpu-checks")));
        assert!(cleanup
            .files
            .contains(&paths.next_root.join("active-engine.txt")));
        assert!(cleanup.empty_dirs.contains(&paths.next_root));
        assert!(cleanup.empty_dirs.contains(&shared));

        let shared_kept = paths.uninstall_cleanup_paths(true);
        assert!(!shared_kept
            .recursive_dirs
            .contains(&paths.next_root.join("engines")));
        assert!(!shared_kept
            .recursive_dirs
            .contains(&paths.next_root.join("updates")));
        assert!(shared_kept.files.is_empty());

        let protected = [
            paths.settings.as_path(),
            paths.legacy_settings.as_path(),
            paths.database.as_path(),
            paths.model_root.as_path(),
            paths.default_output.as_path(),
            user_output.as_path(),
        ];
        for candidate in cleanup
            .recursive_dirs
            .iter()
            .chain(&cleanup.files)
            .chain(&cleanup.empty_dirs)
        {
            assert!(
                candidate.starts_with(&shared) || candidate.starts_with(cache.join("LocalSR")),
                "{} escaped LocalSR folders",
                candidate.display()
            );
            for keep in protected {
                assert!(
                    !keep.starts_with(candidate) || cleanup.empty_dirs.contains(candidate),
                    "{} would delete protected path {}",
                    candidate.display(),
                    keep.display()
                );
                assert_ne!(
                    candidate.as_path(),
                    keep,
                    "{} is protected",
                    candidate.display()
                );
            }
        }

        let portable = AppPaths::portable_under(root.path());
        assert_eq!(
            portable.uninstall_cleanup_paths(false),
            UninstallCleanup::default()
        );
    }

    #[test]
    fn run_uninstall_cleanup_protects_configured_outputs_shared_state_and_user_data() {
        let root = tempfile::tempdir().unwrap();
        let data_local = root.path().join("AppData/Local");
        let roaming = root.path().join("AppData/Roaming");
        let paths = AppPaths::laid_out(None, &data_local, &data_local, root.path().join("Desktop"))
            .unwrap();
        let nested_output = paths.preview_root.join("MySavedPhotos");
        std::fs::create_dir_all(&nested_output).unwrap();
        std::fs::write(nested_output.join("photo.png"), b"keep-output").unwrap();
        std::fs::write(paths.preview_root.join("thumb.png"), b"cache").unwrap();
        std::fs::create_dir_all(paths.next_root.join("engines/v1")).unwrap();
        std::fs::write(paths.next_root.join("engines/v1/worker"), b"bin").unwrap();
        std::fs::create_dir_all(&paths.model_root).unwrap();
        std::fs::write(paths.model_root.join("model.pth"), b"weights").unwrap();
        std::fs::write(&paths.database, b"db").unwrap();
        std::fs::write(paths.next_root.join("active-engine.txt"), b"v1").unwrap();
        std::fs::write(
            &paths.settings,
            serde_json::json!({ "ui": { "output_directory": nested_output.to_string_lossy() } })
                .to_string(),
        )
        .unwrap();
        std::fs::create_dir_all(roaming.join("com.localsr.app")).unwrap();
        std::fs::write(roaming.join("com.localsr.app/state.json"), b"{}").unwrap();

        // With keep_shared=true (another copy installed), engines and active-engine.txt stay,
        // cache files go, and nested user outputs stay untouched.
        run_uninstall_cleanup(
            &paths,
            &data_local,
            Some(&roaming),
            Some("com.localsr.app"),
            false,
            true,
        );
        assert!(paths.next_root.join("engines/v1/worker").is_file());
        assert!(paths.next_root.join("active-engine.txt").is_file());
        assert!(!paths.preview_root.join("thumb.png").exists());
        assert!(nested_output.join("photo.png").is_file());
        assert!(paths.model_root.join("model.pth").is_file());

        // With keep_shared=false and delete_app_data=false, engines go while models/settings/db
        // and the nested output folder remain.
        run_uninstall_cleanup(
            &paths,
            &data_local,
            Some(&roaming),
            Some("com.localsr.app"),
            false,
            false,
        );
        assert!(!paths.next_root.join("engines").exists());
        assert!(!paths.next_root.join("active-engine.txt").exists());
        assert!(paths.model_root.join("model.pth").is_file());
        assert!(paths.settings.is_file());
        assert!(paths.database.is_file());
        assert!(nested_output.join("photo.png").is_file());

        // With delete_app_data=true and keep_shared=false, models/settings/roaming bundle dir go,
        // yet configured output_directory inside LocalSR\previews is STILL preserved.
        run_uninstall_cleanup(
            &paths,
            &data_local,
            Some(&roaming),
            Some("com.localsr.app"),
            true,
            false,
        );
        assert!(!paths.model_root.exists());
        assert!(!paths.settings.exists());
        assert!(!roaming.join("com.localsr.app").exists());
        assert!(nested_output.join("photo.png").is_file());
    }

    #[cfg(unix)]
    #[test]
    fn run_uninstall_cleanup_never_traverses_symlinks_or_reparse_ancestors() {
        use std::os::unix::fs::symlink;

        let root = tempfile::tempdir().unwrap();
        let data_local = root.path().join("AppData/Local");
        let victim = root.path().join("victim");
        std::fs::create_dir_all(&victim).unwrap();
        std::fs::write(victim.join("important.txt"), b"do-not-delete").unwrap();

        let paths = AppPaths::laid_out(None, &data_local, &data_local, root.path().join("Desktop"))
            .unwrap();
        std::fs::create_dir_all(paths.next_root.join("engines")).unwrap();
        symlink(&victim, paths.next_root.join("engines/escape")).unwrap();
        // Also plant a symlink as a cleanup root itself (`updates` -> victim).
        symlink(&victim, paths.next_root.join("updates")).unwrap();

        run_uninstall_cleanup(&paths, &data_local, None, None, true, false);
        assert_eq!(
            std::fs::read_to_string(victim.join("important.txt")).unwrap(),
            "do-not-delete"
        );
    }

    #[cfg(windows)]
    #[test]
    fn run_uninstall_cleanup_never_traverses_windows_junctions() {
        let root = tempfile::tempdir().unwrap();
        let data_local = root.path().join("AppData\\Local");
        let victim = root.path().join("victim");
        std::fs::create_dir_all(&victim).unwrap();
        std::fs::write(victim.join("important.txt"), b"do-not-delete").unwrap();

        let paths = AppPaths::laid_out(None, &data_local, &data_local, root.path().join("Desktop"))
            .unwrap();
        std::fs::create_dir_all(paths.next_root.join("engines")).unwrap();
        let nested_link = paths.next_root.join("engines\\escape");
        let root_link = paths.next_root.join("updates");
        for link in [&nested_link, &root_link] {
            let status = std::process::Command::new("cmd")
                .args(["/C", "mklink", "/J"])
                .arg(link)
                .arg(&victim)
                .status()
                .expect("mklink /J should run on Windows");
            assert!(status.success(), "mklink /J failed for {}", link.display());
        }

        run_uninstall_cleanup(&paths, &data_local, None, None, true, false);
        assert_eq!(
            std::fs::read_to_string(victim.join("important.txt")).unwrap(),
            "do-not-delete"
        );
    }

    #[test]
    fn windows_uninstaller_never_runs_elevated_profile_rmdir_and_delegates_to_safe_cleanup() {
        let common = std::fs::read_to_string(
            PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../../packaging/windows/common.nsh"),
        )
        .unwrap();
        let nsi = std::fs::read_to_string(
            PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../../packaging/windows/installer.nsi"),
        )
        .unwrap();
        assert!(
            !common.contains("RMDir /r"),
            "common.nsh must not use NSIS RMDir /r on profile folders"
        );
        assert!(
            !nsi.contains(r#"RmDir /r "$LOCALAPPDATA"#) && !nsi.contains(r#"RmDir /r "$APPDATA"#),
            "installer.nsi must not use NSIS RmDir /r on profile folders"
        );
        assert!(common.contains(r#"${AndIf} $InstallMode == "CurrentUser""#));
        assert!(nsi.contains("--uninstall-cleanup"));
        assert!(nsi.contains("--keep-shared"));
        assert!(nsi.contains("--delete-app-data"));
    }
}
