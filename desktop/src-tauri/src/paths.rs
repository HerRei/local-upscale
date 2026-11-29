use std::path::{Path, PathBuf};

use directories::{BaseDirs, UserDirs};

use crate::error::{AppError, AppResult};

#[derive(Clone, Debug)]
pub struct AppPaths {
    pub next_root: PathBuf,
    pub model_root: PathBuf,
    pub database: PathBuf,
    pub settings: PathBuf,
    pub benchmark: PathBuf,
    pub work_root: PathBuf,
    pub preview_root: PathBuf,
    pub legacy_settings: PathBuf,
    pub default_output: PathBuf,
    #[cfg(debug_assertions)]
    pub repo_root: PathBuf,
}

impl AppPaths {
    pub fn discover() -> AppResult<Self> {
        let base =
            BaseDirs::new().ok_or_else(|| AppError::Config("home directory unavailable".into()))?;
        let shared_root = base.data_local_dir().join("LocalSR");
        let next_root = shared_root.join("next");
        let model_root = shared_root.join("models");
        std::fs::create_dir_all(&next_root)?;
        std::fs::create_dir_all(&model_root)?;
        let work_root = next_root.join("work");
        std::fs::create_dir_all(&work_root)?;
        let preview_root = base.cache_dir().join("LocalSR").join("previews");
        std::fs::create_dir_all(&preview_root)?;

        let default_output = default_output_folder(
            crate::distribution::is_flatpak(),
            &shared_root,
            UserDirs::new().and_then(|dirs| dirs.desktop_dir().map(Path::to_path_buf)),
            base.home_dir(),
        );
        if crate::distribution::is_flatpak() {
            std::fs::create_dir_all(&default_output)?;
        }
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
            work_root,
            preview_root,
            legacy_settings: shared_root.join("settings.json"),
            next_root,
            model_root,
            default_output,
            #[cfg(debug_assertions)]
            repo_root,
        })
    }
}

/// Where results go until a folder is chosen. The Desktop folder is outside a Flatpak's
/// sandbox, so there the app's own data folder holds them; the folder picker (a portal)
/// grants any other place.
fn default_output_folder(
    sandboxed: bool,
    shared_root: &Path,
    desktop: Option<PathBuf>,
    home: &Path,
) -> PathBuf {
    if sandboxed {
        return shared_root.join("Output");
    }
    desktop.unwrap_or_else(|| home.to_path_buf())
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
            legacy_settings: shared_root.join("settings.json"),
            model_root: shared_root.join("models"),
            default_output: root.join("output"),
            #[cfg(debug_assertions)]
            repo_root: root.to_path_buf(),
            next_root,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_sandbox_keeps_results_inside_its_own_data_folder() {
        let root = Path::new("/data/LocalSR");
        let home = Path::new("/home/me");
        let desktop = Some(PathBuf::from("/home/me/Desktop"));
        assert_eq!(
            default_output_folder(true, root, desktop.clone(), home),
            root.join("Output")
        );
        assert_eq!(
            default_output_folder(false, root, desktop, home),
            PathBuf::from("/home/me/Desktop")
        );
        assert_eq!(default_output_folder(false, root, None, home), home);
    }
}
