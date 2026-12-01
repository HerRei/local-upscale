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
}
