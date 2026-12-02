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
    /// that the Windows uninstaller removes without deleting user data.
    #[cfg(any(target_os = "windows", test))]
    pub(crate) fn uninstall_cleanup_paths(&self) -> UninstallCleanup {
        if self.is_portable_copy() {
            return UninstallCleanup::default();
        }
        let Some(shared_root) = self.model_root.parent() else {
            return UninstallCleanup::default();
        };
        let cache_root = self.cache_base.join("LocalSR");
        let mut empty_dirs = vec![self.next_root.clone(), shared_root.to_path_buf()];
        if cache_root != shared_root {
            empty_dirs.push(cache_root.clone());
        }
        UninstallCleanup {
            recursive_dirs: vec![
                self.next_root.join("engines"),
                self.next_root.join("updates"),
                self.work_root.clone(),
                self.preview_root.clone(),
                self.sections_root.clone(),
                cache_root.join("gpu-checks"),
                cache_root.join("coreml"),
            ],
            files: vec![
                self.next_root.join("active-engine.txt"),
                self.next_root.join("update-pending.json"),
                self.next_root.join("swap-journal.json"),
                self.next_root.join("engine-after-move.txt"),
                self.next_root.join("gpu-verdict.json"),
            ],
            empty_dirs,
        }
    }
}

#[cfg(any(target_os = "windows", test))]
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub(crate) struct UninstallCleanup {
    pub recursive_dirs: Vec<PathBuf>,
    pub files: Vec<PathBuf>,
    pub empty_dirs: Vec<PathBuf>,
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

        let cleanup = paths.uninstall_cleanup_paths();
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
            portable.uninstall_cleanup_paths(),
            UninstallCleanup::default()
        );
    }

    #[test]
    fn windows_uninstaller_hook_matches_cleanup_list_and_stays_inside_localsr() {
        let root = tempfile::tempdir().unwrap();
        let data_local = root.path().join("AppData/Local");
        let paths = AppPaths::laid_out(None, &data_local, &data_local, root.path().join("Desktop"))
            .unwrap();
        let localsr_root = data_local.join("LocalSR");
        let cleanup = paths.uninstall_cleanup_paths();

        let common = std::fs::read_to_string(
            PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../../packaging/windows/common.nsh"),
        )
        .unwrap();
        let post = common
            .split("!macro NSIS_HOOK_POSTUNINSTALL")
            .nth(1)
            .unwrap()
            .split("!macroend")
            .next()
            .unwrap();
        assert!(post.contains(r#"${If} $LOCALAPPDATA != """#));
        let keep_data_branch = post
            .split("${Else}")
            .nth(1)
            .expect("common.nsh should clean app caches when DeleteAppData is unchecked");

        let windows_rel = |path: &Path| -> String {
            path.strip_prefix(&localsr_root)
                .unwrap()
                .to_string_lossy()
                .replace('/', r"\")
        };
        for dir in &cleanup.recursive_dirs {
            let expected = format!(r#"RMDir /r "$LOCALAPPDATA\LocalSR\{}""#, windows_rel(dir));
            assert!(
                keep_data_branch.contains(&expected),
                "missing in common.nsh: {expected}"
            );
        }
        for file in &cleanup.files {
            let expected = format!(r#"Delete "$LOCALAPPDATA\LocalSR\{}""#, windows_rel(file));
            assert!(
                keep_data_branch.contains(&expected),
                "missing in common.nsh: {expected}"
            );
        }
        for dir in &cleanup.empty_dirs {
            let rel = windows_rel(dir);
            let expected = if rel.is_empty() {
                r#"RMDir "$LOCALAPPDATA\LocalSR""#.to_owned()
            } else {
                format!(r#"RMDir "$LOCALAPPDATA\LocalSR\{rel}""#)
            };
            assert!(
                keep_data_branch.contains(&expected),
                "missing in common.nsh: {expected}"
            );
        }

        assert!(!keep_data_branch.contains(r#"RMDir /r "$LOCALAPPDATA\LocalSR""#));
        assert!(!keep_data_branch.contains("models"));
        assert!(!keep_data_branch.contains("settings.json"));
        assert!(!keep_data_branch.contains("queue.sqlite3"));
        assert!(!keep_data_branch.contains("backups"));
        assert!(!keep_data_branch.contains("found"));
        assert!(!keep_data_branch.contains("masks"));
    }
}
