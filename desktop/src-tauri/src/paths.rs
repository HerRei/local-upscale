use std::path::{Path, PathBuf};

use directories::{BaseDirs, UserDirs};

use crate::{
    error::{AppError, AppResult},
    portable_copy::PortableCopy,
};

/// Linux and the other Unix systems: macOS keeps `~/Library` 0700 already, and Windows
/// keeps `%LOCALAPPDATA%` to the account.
const OWNER_ONLY_PROFILE: bool = cfg!(all(unix, not(target_os = "macos")));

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
    /// Low-resolution MP4 playback copies of image sequences (`sequence_proxy.rs`, C16).
    /// They are caches, so `Clear cache` removes them.
    pub sequence_proxies_root: PathBuf,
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
        )?
        .create_startup_directories()?;
        if OWNER_ONLY_PROFILE {
            paths.restrict_to_owner();
        }
        Ok(paths)
    }

    fn create_startup_directories(self) -> AppResult<Self> {
        std::fs::create_dir_all(&self.next_root)?;
        std::fs::create_dir_all(&self.model_root)?;
        std::fs::create_dir_all(&self.work_root)?;
        std::fs::create_dir_all(&self.preview_root)?;
        // Sequence proxies are optional; their cache is created when a proxy is requested.
        Ok(self)
    }

    /// The account's `LocalSR` data and cache folders, which hold the queue (with the paths
    /// of the user's pictures), the settings and the previews. Neither for a portable copy: its
    /// folder travels to computers where the same person has another user ID.
    #[cfg_attr(not(unix), allow(dead_code))]
    fn private_roots(&self) -> Vec<PathBuf> {
        if self.is_portable_copy() {
            return Vec::new();
        }
        self.model_root
            .parent()
            .map(Path::to_path_buf)
            .into_iter()
            .chain([self.cache_base.join("LocalSR")])
            .collect()
    }

    /// Make the profile and cache readable by this account only: where home folders can be
    /// entered by other accounts (Debian, older Ubuntu), the umask leaves them 0755. A
    /// folder that cannot be changed is logged and left as it is.
    #[cfg(unix)]
    fn restrict_to_owner(&self) {
        use std::os::unix::fs::PermissionsExt;

        for root in self.private_roots() {
            let result = std::fs::symlink_metadata(&root).and_then(|metadata| {
                if !metadata.is_dir() || metadata.permissions().mode() & 0o077 == 0 {
                    return Ok(());
                }
                std::fs::set_permissions(&root, std::fs::Permissions::from_mode(0o700))
            });
            if let Err(error) = result {
                eprintln!(
                    "LocalSR could not limit {} to this account: {error}",
                    root.display()
                );
            }
        }
    }

    #[cfg(not(unix))]
    fn restrict_to_owner(&self) {}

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
            sequence_proxies_root: cache_base.join("LocalSR").join("sequence-proxies"),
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
    /// that uninstall removes without deleting user data. When another installation copy
    /// remains (`keep_shared`), the shared per-user profile is left completely untouched.
    pub(crate) fn uninstall_cleanup_paths(&self, keep_shared: bool) -> UninstallCleanup {
        if self.is_portable_copy() || keep_shared {
            return UninstallCleanup::default();
        }
        let Some(shared_root) = self.model_root.parent() else {
            return UninstallCleanup::default();
        };
        let cache_root = self.cache_base.join("LocalSR");
        let recursive_dirs = vec![
            self.next_root.join("engines"),
            self.next_root.join("updates"),
            self.work_root.clone(),
            self.preview_root.clone(),
            self.sections_root.clone(),
            self.sequence_proxies_root.clone(),
            cache_root.join("gpu-checks"),
            cache_root.join("coreml"),
        ];
        let files = vec![
            self.next_root.join("active-engine.txt"),
            self.next_root.join("update-pending.json"),
            self.next_root.join("swap-journal.json"),
            self.next_root.join("engine-after-move.txt"),
            self.next_root.join("gpu-verdict.json"),
        ];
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

#[cfg(unix)]
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
struct FileId {
    dev: u64,
    ino: u64,
}

#[cfg(windows)]
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
struct FileId {
    volume_serial: u32,
    index_high: u32,
    index_low: u32,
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

#[derive(Default)]
pub(crate) struct ProtectedSet {
    lexical_paths: Vec<PathBuf>,
    exact_ids: std::collections::HashSet<FileId>,
    ancestor_ids: std::collections::HashSet<FileId>,
}

impl ProtectedSet {
    pub(crate) fn configured_directories(settings: &crate::types::UiSettings) -> Self {
        let mut protected = Self::default();
        for dir in [&settings.output_directory, &settings.model_directory] {
            if !dir.trim().is_empty() {
                protected.insert(PathBuf::from(dir.trim()));
            }
        }
        protected
    }

    /// Cache entries are removed as a whole, so any overlap with a protected folder
    /// rules out deletion. Resolve aliases in either direction, as for uninstall.
    pub(crate) fn overlaps(&self, candidate: &Path) -> bool {
        if self.lexical_paths.is_empty() {
            return false;
        }
        let id = file_id_follow(candidate);
        let overlaps = |path: &Path| {
            self.is_protected_or_inside(path, id) || self.is_ancestor_of_protected(path, id)
        };
        overlaps(candidate)
            || std::fs::canonicalize(candidate).is_ok_and(|path| overlaps(&path))
            || candidate
                .ancestors()
                .skip(1)
                .any(|parent| file_id_follow(parent).is_some_and(|id| self.exact_ids.contains(&id)))
    }

    fn insert(&mut self, path: PathBuf) {
        let cleaned = lexical_clean(&path);
        if cleaned.as_os_str().is_empty() {
            return;
        }
        self.lexical_paths.push(cleaned.clone());
        if let Ok(canon) = std::fs::canonicalize(&path) {
            let canon_clean = lexical_clean(&canon);
            if canon_clean != cleaned {
                self.lexical_paths.push(canon_clean.clone());
            }
            if let Some(fid) = file_id_follow(&canon_clean) {
                self.exact_ids.insert(fid);
            }
            let mut ancestor = canon_clean.parent();
            while let Some(parent) = ancestor {
                if let Some(fid) = file_id_follow(parent) {
                    self.ancestor_ids.insert(fid);
                }
                ancestor = parent.parent();
            }
        } else {
            // Even when a configured output/model folder does not exist yet, resolve its
            // deepest existing ancestor so aliases to that parent cannot be wiped either.
            let mut tail: Vec<std::ffi::OsString> = Vec::new();
            let mut probe = cleaned.as_path();
            while let Some(parent) = probe.parent() {
                if let Some(name) = probe.file_name() {
                    tail.push(name.to_os_string());
                }
                if let Ok(canon_parent) = std::fs::canonicalize(parent) {
                    let mut resolved = lexical_clean(&canon_parent);
                    for part in tail.iter().rev() {
                        resolved.push(part);
                    }
                    if resolved != cleaned {
                        self.lexical_paths.push(resolved);
                    }
                    let mut ancestor = Some(canon_parent.as_path());
                    while let Some(dir) = ancestor {
                        if let Some(fid) = file_id_follow(dir) {
                            self.ancestor_ids.insert(fid);
                        }
                        ancestor = dir.parent();
                    }
                    break;
                }
                probe = parent;
            }
        }
    }

    /// True if `candidate` is identical to or strictly inside any protected location.
    fn is_protected_or_inside(&self, candidate: &Path, id: Option<FileId>) -> bool {
        if id.is_some_and(|fid| self.exact_ids.contains(&fid)) {
            return true;
        }
        self.lexical_paths
            .iter()
            .any(|keep| path_is_same_or_ancestor(keep, candidate))
    }

    /// True if `candidate` strictly contains a protected location (so we may descend to clean
    /// unrelated siblings, but must never remove `candidate` itself).
    fn is_ancestor_of_protected(&self, candidate: &Path, id: Option<FileId>) -> bool {
        if id.is_some_and(|fid| self.ancestor_ids.contains(&fid)) {
            return true;
        }
        self.lexical_paths.iter().any(|keep| {
            path_is_same_or_ancestor(candidate, keep) && !path_is_same_or_ancestor(keep, candidate)
        })
    }
}

#[cfg(unix)]
fn file_id_follow(path: &Path) -> Option<FileId> {
    use std::os::unix::fs::MetadataExt;
    let meta = std::fs::metadata(path).ok()?;
    Some(FileId {
        dev: meta.dev(),
        ino: meta.ino(),
    })
}

#[cfg(unix)]
mod safe_cleanup {
    use super::{FileId, ProtectedSet};
    use std::ffi::{CStr, CString, OsStr};
    use std::os::fd::{AsRawFd, FromRawFd, OwnedFd, RawFd};
    use std::os::unix::ffi::OsStrExt;
    use std::path::{Component, Path, PathBuf};

    fn os_to_cstring(s: &OsStr) -> Result<CString, ()> {
        CString::new(s.as_bytes()).map_err(|_| ())
    }

    fn fstat_fd(fd: RawFd) -> Result<libc::stat, ()> {
        let mut st: libc::stat = unsafe { std::mem::zeroed() };
        if unsafe { libc::fstat(fd, &mut st) } != 0 {
            return Err(());
        }
        Ok(st)
    }

    fn stat_file_id(st: &libc::stat) -> FileId {
        #[allow(clippy::unnecessary_cast)]
        FileId {
            dev: st.st_dev as u64,
            ino: st.st_ino as u64,
        }
    }

    enum OpenDir {
        Opened(OwnedFd),
        NotFound,
        Protected,
    }

    /// Walk every directory component from `/` down to `target` using `openat(..., O_NOFOLLOW |
    /// O_DIRECTORY)` so no ancestor symlink can redirect deletion and no path-based reopen occurs.
    /// Fails closed on any metadata, symlink (`ELOOP`), or permission error.
    fn open_verified_dir(target: &Path, protected: &ProtectedSet) -> Result<OpenDir, ()> {
        if !target.is_absolute() {
            return Err(());
        }
        let root_c = CString::new("/").map_err(|_| ())?;
        let raw_root = unsafe {
            libc::open(
                root_c.as_ptr(),
                libc::O_RDONLY | libc::O_DIRECTORY | libc::O_CLOEXEC,
            )
        };
        if raw_root < 0 {
            return Err(());
        }
        let mut cur_fd = unsafe { OwnedFd::from_raw_fd(raw_root) };
        let _ = fstat_fd(cur_fd.as_raw_fd())?;
        let mut cur_path = PathBuf::from("/");

        for comp in target.components() {
            match comp {
                Component::RootDir | Component::CurDir => continue,
                Component::ParentDir | Component::Prefix(_) => return Err(()),
                Component::Normal(part) => {
                    let cname = os_to_cstring(part)?;
                    let next_raw = unsafe {
                        libc::openat(
                            cur_fd.as_raw_fd(),
                            cname.as_ptr(),
                            libc::O_RDONLY | libc::O_DIRECTORY | libc::O_NOFOLLOW | libc::O_CLOEXEC,
                        )
                    };
                    if next_raw < 0 {
                        let errno = std::io::Error::last_os_error().raw_os_error().unwrap_or(0);
                        if errno == libc::ENOENT {
                            return Ok(OpenDir::NotFound);
                        }
                        return Err(());
                    }
                    let next_fd = unsafe { OwnedFd::from_raw_fd(next_raw) };
                    let next_st = fstat_fd(next_fd.as_raw_fd())?;
                    if (next_st.st_mode & libc::S_IFMT) != libc::S_IFDIR {
                        return Err(());
                    }
                    cur_path.push(part);
                    let fid = stat_file_id(&next_st);
                    if protected.is_protected_or_inside(&cur_path, Some(fid)) {
                        return Ok(OpenDir::Protected);
                    }
                    cur_fd = next_fd;
                }
            }
        }
        Ok(OpenDir::Opened(cur_fd))
    }

    /// Recursively clean all non-protected, non-symlink contents of an already-verified open
    /// directory descriptor. Returns `true` if the directory itself may be unlinked.
    fn clean_dir_fd(
        dir_fd: RawFd,
        dir_fid: FileId,
        dir_path: &Path,
        protected: &ProtectedSet,
        all_clean: &mut bool,
    ) -> bool {
        if protected.is_protected_or_inside(dir_path, Some(dir_fid)) {
            return false;
        }
        let keep_self = protected.is_ancestor_of_protected(dir_path, Some(dir_fid));

        let dup_fd = unsafe { libc::fcntl(dir_fd, libc::F_DUPFD_CLOEXEC, 0) };
        if dup_fd < 0 {
            *all_clean = false;
            return false;
        }
        let dir_ptr = unsafe { libc::fdopendir(dup_fd) };
        if dir_ptr.is_null() {
            unsafe { libc::close(dup_fd) };
            *all_clean = false;
            return false;
        }

        let mut names: Vec<CString> = Vec::new();
        loop {
            let entry = unsafe { libc::readdir(dir_ptr) };
            if entry.is_null() {
                break;
            }
            let cname = unsafe { CStr::from_ptr((*entry).d_name.as_ptr()) };
            let bytes = cname.to_bytes();
            if bytes == b"." || bytes == b".." {
                continue;
            }
            if let Ok(owned) = CString::new(bytes) {
                names.push(owned);
            } else {
                *all_clean = false;
            }
        }
        unsafe { libc::closedir(dir_ptr) };

        let mut any_kept = false;
        for cname in names {
            let mut st: libc::stat = unsafe { std::mem::zeroed() };
            if unsafe { libc::fstatat(dir_fd, cname.as_ptr(), &mut st, libc::AT_SYMLINK_NOFOLLOW) }
                != 0
            {
                let errno = std::io::Error::last_os_error().raw_os_error().unwrap_or(0);
                if errno != libc::ENOENT {
                    *all_clean = false;
                    any_kept = true;
                }
                continue;
            }
            let ftype = st.st_mode & libc::S_IFMT;
            if ftype == libc::S_IFLNK {
                *all_clean = false;
                any_kept = true;
                continue;
            }
            let child_fid = stat_file_id(&st);
            let child_path = dir_path.join(OsStr::from_bytes(cname.as_bytes()));
            if protected.is_protected_or_inside(&child_path, Some(child_fid)) {
                any_kept = true;
                continue;
            }
            if ftype == libc::S_IFDIR {
                let child_raw = unsafe {
                    libc::openat(
                        dir_fd,
                        cname.as_ptr(),
                        libc::O_RDONLY | libc::O_DIRECTORY | libc::O_NOFOLLOW | libc::O_CLOEXEC,
                    )
                };
                if child_raw < 0 {
                    let errno = std::io::Error::last_os_error().raw_os_error().unwrap_or(0);
                    if errno != libc::ENOENT {
                        *all_clean = false;
                        any_kept = true;
                    }
                    continue;
                }
                let child_fd = unsafe { OwnedFd::from_raw_fd(child_raw) };
                let Ok(opened_st) = fstat_fd(child_fd.as_raw_fd()) else {
                    *all_clean = false;
                    any_kept = true;
                    continue;
                };
                if (opened_st.st_mode & libc::S_IFMT) != libc::S_IFDIR {
                    *all_clean = false;
                    any_kept = true;
                    continue;
                }
                let opened_fid = stat_file_id(&opened_st);
                let removable = clean_dir_fd(
                    child_fd.as_raw_fd(),
                    opened_fid,
                    &child_path,
                    protected,
                    all_clean,
                );
                drop(child_fd);
                if removable {
                    if unsafe { libc::unlinkat(dir_fd, cname.as_ptr(), libc::AT_REMOVEDIR) } != 0 {
                        let errno = std::io::Error::last_os_error().raw_os_error().unwrap_or(0);
                        if errno != libc::ENOENT {
                            *all_clean = false;
                            any_kept = true;
                        }
                    }
                } else {
                    any_kept = true;
                }
            } else {
                if protected.is_ancestor_of_protected(&child_path, Some(child_fid)) {
                    any_kept = true;
                    continue;
                }
                if unsafe { libc::unlinkat(dir_fd, cname.as_ptr(), 0) } != 0 {
                    let errno = std::io::Error::last_os_error().raw_os_error().unwrap_or(0);
                    if errno != libc::ENOENT {
                        *all_clean = false;
                        any_kept = true;
                    }
                }
            }
        }
        !keep_self && !any_kept
    }

    pub(super) fn remove_tree_no_reparse(
        root: &Path,
        boundary: &Path,
        protected: &ProtectedSet,
        all_clean: &mut bool,
    ) {
        if !root.starts_with(boundary) {
            *all_clean = false;
            return;
        }
        let (Some(parent), Some(name)) = (root.parent(), root.file_name()) else {
            *all_clean = false;
            return;
        };
        let parent_fd = match open_verified_dir(parent, protected) {
            Ok(OpenDir::Opened(fd)) => fd,
            Ok(OpenDir::NotFound | OpenDir::Protected) => return,
            Err(()) => {
                *all_clean = false;
                return;
            }
        };
        let Ok(cname) = os_to_cstring(name) else {
            *all_clean = false;
            return;
        };
        let mut st: libc::stat = unsafe { std::mem::zeroed() };
        if unsafe {
            libc::fstatat(
                parent_fd.as_raw_fd(),
                cname.as_ptr(),
                &mut st,
                libc::AT_SYMLINK_NOFOLLOW,
            )
        } != 0
        {
            let errno = std::io::Error::last_os_error().raw_os_error().unwrap_or(0);
            if errno != libc::ENOENT {
                *all_clean = false;
            }
            return;
        }
        let ftype = st.st_mode & libc::S_IFMT;
        if ftype == libc::S_IFLNK {
            *all_clean = false;
            return;
        }
        let root_fid = stat_file_id(&st);
        if protected.is_protected_or_inside(root, Some(root_fid)) {
            return;
        }
        if ftype == libc::S_IFDIR {
            let raw = unsafe {
                libc::openat(
                    parent_fd.as_raw_fd(),
                    cname.as_ptr(),
                    libc::O_RDONLY | libc::O_DIRECTORY | libc::O_NOFOLLOW | libc::O_CLOEXEC,
                )
            };
            if raw < 0 {
                let errno = std::io::Error::last_os_error().raw_os_error().unwrap_or(0);
                if errno != libc::ENOENT {
                    *all_clean = false;
                }
                return;
            }
            let dir_fd = unsafe { OwnedFd::from_raw_fd(raw) };
            let Ok(opened_st) = fstat_fd(dir_fd.as_raw_fd()) else {
                *all_clean = false;
                return;
            };
            if (opened_st.st_mode & libc::S_IFMT) != libc::S_IFDIR {
                *all_clean = false;
                return;
            }
            let removable = clean_dir_fd(
                dir_fd.as_raw_fd(),
                stat_file_id(&opened_st),
                root,
                protected,
                all_clean,
            );
            drop(dir_fd);
            if removable
                && unsafe {
                    libc::unlinkat(parent_fd.as_raw_fd(), cname.as_ptr(), libc::AT_REMOVEDIR)
                } != 0
            {
                let errno = std::io::Error::last_os_error().raw_os_error().unwrap_or(0);
                if errno != libc::ENOENT {
                    *all_clean = false;
                }
            }
        } else if !protected.is_ancestor_of_protected(root, Some(root_fid))
            && unsafe { libc::unlinkat(parent_fd.as_raw_fd(), cname.as_ptr(), 0) } != 0
        {
            let errno = std::io::Error::last_os_error().raw_os_error().unwrap_or(0);
            if errno != libc::ENOENT {
                *all_clean = false;
            }
        }
    }

    pub(super) fn remove_file_no_reparse(
        path: &Path,
        boundary: &Path,
        protected: &ProtectedSet,
        all_clean: &mut bool,
    ) {
        if !path.starts_with(boundary) {
            *all_clean = false;
            return;
        }
        let (Some(parent), Some(name)) = (path.parent(), path.file_name()) else {
            *all_clean = false;
            return;
        };
        let parent_fd = match open_verified_dir(parent, protected) {
            Ok(OpenDir::Opened(fd)) => fd,
            Ok(OpenDir::NotFound | OpenDir::Protected) => return,
            Err(()) => {
                *all_clean = false;
                return;
            }
        };
        let Ok(cname) = os_to_cstring(name) else {
            *all_clean = false;
            return;
        };
        let mut st: libc::stat = unsafe { std::mem::zeroed() };
        if unsafe {
            libc::fstatat(
                parent_fd.as_raw_fd(),
                cname.as_ptr(),
                &mut st,
                libc::AT_SYMLINK_NOFOLLOW,
            )
        } != 0
        {
            let errno = std::io::Error::last_os_error().raw_os_error().unwrap_or(0);
            if errno != libc::ENOENT {
                *all_clean = false;
            }
            return;
        }
        let ftype = st.st_mode & libc::S_IFMT;
        if ftype == libc::S_IFLNK {
            *all_clean = false;
            return;
        }
        let fid = stat_file_id(&st);
        if protected.is_protected_or_inside(path, Some(fid))
            || protected.is_ancestor_of_protected(path, Some(fid))
        {
            return;
        }
        if ftype == libc::S_IFREG
            && unsafe { libc::unlinkat(parent_fd.as_raw_fd(), cname.as_ptr(), 0) } != 0
        {
            let errno = std::io::Error::last_os_error().raw_os_error().unwrap_or(0);
            if errno != libc::ENOENT {
                *all_clean = false;
            }
        }
    }

    pub(super) fn remove_empty_dir_no_reparse(
        dir: &Path,
        boundary: &Path,
        protected: &ProtectedSet,
        all_clean: &mut bool,
    ) {
        if !dir.starts_with(boundary) {
            *all_clean = false;
            return;
        }
        let (Some(parent), Some(name)) = (dir.parent(), dir.file_name()) else {
            *all_clean = false;
            return;
        };
        let parent_fd = match open_verified_dir(parent, protected) {
            Ok(OpenDir::Opened(fd)) => fd,
            Ok(OpenDir::NotFound | OpenDir::Protected) => return,
            Err(()) => {
                *all_clean = false;
                return;
            }
        };
        let Ok(cname) = os_to_cstring(name) else {
            *all_clean = false;
            return;
        };
        let mut st: libc::stat = unsafe { std::mem::zeroed() };
        if unsafe {
            libc::fstatat(
                parent_fd.as_raw_fd(),
                cname.as_ptr(),
                &mut st,
                libc::AT_SYMLINK_NOFOLLOW,
            )
        } != 0
        {
            let errno = std::io::Error::last_os_error().raw_os_error().unwrap_or(0);
            if errno != libc::ENOENT {
                *all_clean = false;
            }
            return;
        }
        let ftype = st.st_mode & libc::S_IFMT;
        if ftype == libc::S_IFLNK {
            *all_clean = false;
            return;
        }
        let fid = stat_file_id(&st);
        if protected.is_protected_or_inside(dir, Some(fid))
            || protected.is_ancestor_of_protected(dir, Some(fid))
        {
            return;
        }
        if ftype == libc::S_IFDIR {
            let _ = unsafe {
                libc::unlinkat(parent_fd.as_raw_fd(), cname.as_ptr(), libc::AT_REMOVEDIR)
            };
        }
    }
}

#[cfg(windows)]
fn file_id_follow(path: &Path) -> Option<FileId> {
    safe_cleanup::file_id_follow(path)
}

#[cfg(windows)]
mod safe_cleanup {
    use super::{FileId, ProtectedSet};
    use std::ffi::{c_void, OsString};
    use std::os::windows::ffi::{OsStrExt, OsStringExt};
    use std::path::{Component, Path, PathBuf};

    type Handle = *mut c_void;
    const INVALID_HANDLE_VALUE: Handle = -1isize as Handle;

    const DELETE: u32 = 0x0001_0000;
    const FILE_LIST_DIRECTORY: u32 = 0x0001;
    const FILE_READ_ATTRIBUTES: u32 = 0x0080;
    const FILE_SHARE_READ: u32 = 0x0001;
    const FILE_SHARE_WRITE: u32 = 0x0002;
    const FILE_SHARE_DELETE: u32 = 0x0004;
    const SYNCHRONIZE: u32 = 0x0010_0000;
    const OPEN_EXISTING: u32 = 3;
    const FILE_ATTRIBUTE_DIRECTORY: u32 = 0x0010;
    const FILE_ATTRIBUTE_REPARSE_POINT: u32 = 0x0400;
    const FILE_FLAG_BACKUP_SEMANTICS: u32 = 0x0200_0000;
    const FILE_FLAG_OPEN_REPARSE_POINT: u32 = 0x0020_0000;
    const FILE_DISPOSITION_INFO: i32 = 4;
    const FILE_FULL_DIRECTORY_INFO: i32 = 14;
    const FILE_FULL_DIRECTORY_RESTART_INFO: i32 = 15;

    const OBJ_CASE_INSENSITIVE: u32 = 0x0000_0040;
    const FILE_DIRECTORY_FILE: u32 = 0x0000_0001;
    const FILE_SYNCHRONOUS_IO_NONALERT: u32 = 0x0000_0020;
    const FILE_NON_DIRECTORY_FILE: u32 = 0x0000_0040;
    const FILE_OPEN_REPARSE_POINT: u32 = 0x0020_0000;

    const STATUS_OBJECT_NAME_NOT_FOUND: i32 = 0xC000_0034u32 as i32;
    const STATUS_OBJECT_PATH_NOT_FOUND: i32 = 0xC000_003Au32 as i32;

    const ERROR_NO_MORE_FILES: u32 = 18;
    const ERROR_DIR_NOT_EMPTY: u32 = 145;

    const TOKEN_QUERY: u32 = 0x0008;
    const TOKEN_ELEVATION: u32 = 20;

    #[allow(dead_code)]
    #[repr(C)]
    struct FileTime {
        low: u32,
        high: u32,
    }

    #[allow(dead_code)]
    #[repr(C)]
    struct ByHandleFileInformation {
        file_attributes: u32,
        creation_time: FileTime,
        last_access_time: FileTime,
        last_write_time: FileTime,
        volume_serial_number: u32,
        file_size_high: u32,
        file_size_low: u32,
        number_of_links: u32,
        file_index_high: u32,
        file_index_low: u32,
    }

    #[repr(C)]
    struct FileDispositionInfo {
        delete_file: u8,
    }

    #[allow(dead_code)]
    #[repr(C)]
    struct UnicodeString {
        length: u16,
        maximum_length: u16,
        buffer: *mut u16,
    }

    #[allow(dead_code)]
    #[repr(C)]
    struct ObjectAttributes {
        length: u32,
        root_directory: Handle,
        object_name: *mut UnicodeString,
        attributes: u32,
        security_descriptor: *mut c_void,
        security_quality_of_service: *mut c_void,
    }

    #[allow(dead_code)]
    #[repr(C)]
    struct IoStatusBlock {
        status_or_pointer: *mut c_void,
        information: usize,
    }

    #[allow(dead_code)]
    #[repr(C)]
    struct FileFullDirInfo {
        next_entry_offset: u32,
        file_index: u32,
        creation_time: i64,
        last_access_time: i64,
        last_write_time: i64,
        change_time: i64,
        end_of_file: i64,
        allocation_size: i64,
        file_attributes: u32,
        file_name_length: u32,
        ea_size: u32,
        file_name: [u16; 1],
    }

    #[repr(C)]
    struct TokenElevation {
        token_is_elevated: u32,
    }

    #[link(name = "kernel32")]
    extern "system" {
        fn CreateFileW(
            file_name: *const u16,
            desired_access: u32,
            share_mode: u32,
            security_attributes: *mut c_void,
            creation_disposition: u32,
            flags_and_attributes: u32,
            template_file: Handle,
        ) -> Handle;
        fn CloseHandle(handle: Handle) -> i32;
        fn GetFileInformationByHandle(handle: Handle, info: *mut ByHandleFileInformation) -> i32;
        fn GetFileInformationByHandleEx(
            handle: Handle,
            class: i32,
            info: *mut c_void,
            buffer_size: u32,
        ) -> i32;
        fn SetFileInformationByHandle(
            handle: Handle,
            class: i32,
            info: *const c_void,
            buffer_size: u32,
        ) -> i32;
        fn GetCurrentProcess() -> Handle;
        fn GetLastError() -> u32;
    }

    #[link(name = "ntdll")]
    extern "system" {
        fn NtOpenFile(
            file_handle: *mut Handle,
            desired_access: u32,
            object_attributes: *mut ObjectAttributes,
            io_status_block: *mut IoStatusBlock,
            share_access: u32,
            open_options: u32,
        ) -> i32;
    }

    #[link(name = "advapi32")]
    extern "system" {
        fn OpenProcessToken(
            process_handle: Handle,
            desired_access: u32,
            token_handle: *mut Handle,
        ) -> i32;
        fn GetTokenInformation(
            token_handle: Handle,
            token_information_class: u32,
            token_information: *mut c_void,
            token_information_length: u32,
            return_length: *mut u32,
        ) -> i32;
    }

    struct OwnedHandle(Handle);
    impl Drop for OwnedHandle {
        fn drop(&mut self) {
            if !self.0.is_null() && self.0 != INVALID_HANDLE_VALUE {
                unsafe { CloseHandle(self.0) };
            }
        }
    }

    fn to_wide(path: &Path) -> Vec<u16> {
        path.as_os_str()
            .encode_wide()
            .chain(std::iter::once(0))
            .collect()
    }

    fn info_for_handle(handle: Handle) -> Result<ByHandleFileInformation, ()> {
        let mut info: ByHandleFileInformation = unsafe { std::mem::zeroed() };
        if unsafe { GetFileInformationByHandle(handle, &mut info) } == 0 {
            return Err(());
        }
        Ok(info)
    }

    fn file_id_from_info(info: &ByHandleFileInformation) -> FileId {
        FileId {
            volume_serial: info.volume_serial_number,
            index_high: info.file_index_high,
            index_low: info.file_index_low,
        }
    }

    /// Returns true if the current Windows process holds an elevated token (or if elevation
    /// cannot be verified — fail closed).
    pub(super) fn is_current_process_elevated() -> bool {
        let mut token: Handle = std::ptr::null_mut();
        if unsafe { OpenProcessToken(GetCurrentProcess(), TOKEN_QUERY, &mut token) } == 0 {
            return true;
        }
        let _guard = OwnedHandle(token);
        let mut elevation = TokenElevation {
            token_is_elevated: 0,
        };
        let mut returned = 0u32;
        if unsafe {
            GetTokenInformation(
                token,
                TOKEN_ELEVATION,
                (&mut elevation as *mut TokenElevation).cast::<c_void>(),
                std::mem::size_of::<TokenElevation>() as u32,
                &mut returned,
            )
        } == 0
        {
            return true;
        }
        elevation.token_is_elevated != 0
    }

    pub(super) fn file_id_follow(path: &Path) -> Option<FileId> {
        let wide = to_wide(path);
        let handle = unsafe {
            CreateFileW(
                wide.as_ptr(),
                FILE_READ_ATTRIBUTES,
                FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
                std::ptr::null_mut(),
                OPEN_EXISTING,
                FILE_FLAG_BACKUP_SEMANTICS,
                std::ptr::null_mut(),
            )
        };
        if handle == INVALID_HANDLE_VALUE {
            return None;
        }
        let guard = OwnedHandle(handle);
        info_for_handle(guard.0)
            .ok()
            .map(|info| file_id_from_info(&info))
    }

    /// Open a direct child `name` strictly relative to a verified parent directory handle
    /// using `NtOpenFile` with `FILE_OPEN_REPARSE_POINT`, so no ancestor rename or junction
    /// swap above `parent` can redirect the open.
    fn nt_open_relative(
        parent: Handle,
        name: &std::ffi::OsStr,
        access: u32,
        share: u32,
        open_options: u32,
    ) -> Result<Option<OwnedHandle>, ()> {
        let mut units: Vec<u16> = name.encode_wide().collect();
        if units.is_empty()
            || units
                .iter()
                .any(|&u| u == 0 || u == b'\\' as u16 || u == b'/' as u16)
        {
            return Err(());
        }
        let byte_len = units.len().checked_mul(2).ok_or(())?;
        if byte_len > u16::MAX as usize {
            return Err(());
        }
        let mut unicode = UnicodeString {
            length: byte_len as u16,
            maximum_length: byte_len as u16,
            buffer: units.as_mut_ptr(),
        };
        let mut oa = ObjectAttributes {
            length: std::mem::size_of::<ObjectAttributes>() as u32,
            root_directory: parent,
            object_name: &mut unicode,
            attributes: OBJ_CASE_INSENSITIVE,
            security_descriptor: std::ptr::null_mut(),
            security_quality_of_service: std::ptr::null_mut(),
        };
        let mut iosb = IoStatusBlock {
            status_or_pointer: std::ptr::null_mut(),
            information: 0,
        };
        let mut handle: Handle = std::ptr::null_mut();
        let status = unsafe {
            NtOpenFile(
                &mut handle,
                access,
                &mut oa,
                &mut iosb,
                share,
                open_options | FILE_OPEN_REPARSE_POINT,
            )
        };
        if status >= 0 && !handle.is_null() && handle != INVALID_HANDLE_VALUE {
            return Ok(Some(OwnedHandle(handle)));
        }
        if status == STATUS_OBJECT_NAME_NOT_FOUND || status == STATUS_OBJECT_PATH_NOT_FOUND {
            return Ok(None);
        }
        Err(())
    }

    fn mark_handle_for_deletion(handle: Handle, ignore_not_empty: bool) -> Result<(), ()> {
        let disp = FileDispositionInfo { delete_file: 1 };
        let ok = unsafe {
            SetFileInformationByHandle(
                handle,
                FILE_DISPOSITION_INFO,
                (&disp as *const FileDispositionInfo).cast::<c_void>(),
                std::mem::size_of::<FileDispositionInfo>() as u32,
            )
        };
        if ok == 0 {
            let err = unsafe { GetLastError() };
            if ignore_not_empty && err == ERROR_DIR_NOT_EMPTY {
                return Ok(());
            }
            return Err(());
        }
        Ok(())
    }

    enum VerifiedChain {
        Ready(Vec<OwnedHandle>),
        NotFound,
        Protected,
    }

    /// Open and verify every ancestor directory from the volume root down to `dir` by
    /// opening each component strictly relative to the previously verified parent handle
    /// with `FILE_OPEN_REPARSE_POINT`. Rejects any reparse point or protected identity
    /// (including at the volume root), and pins directories inside `boundary` without
    /// `FILE_SHARE_DELETE`.
    fn verify_dir_chain(
        dir: &Path,
        boundary: &Path,
        protected: &ProtectedSet,
    ) -> Result<VerifiedChain, ()> {
        let mut cur = PathBuf::new();
        let mut handles: Vec<OwnedHandle> = Vec::new();
        let mut reached_root = false;

        for comp in dir.components() {
            match comp {
                Component::Prefix(prefix) => {
                    cur.push(prefix.as_os_str());
                }
                Component::RootDir => {
                    cur.push(comp.as_os_str());
                    reached_root = true;
                    let wide = to_wide(&cur);
                    let handle = unsafe {
                        CreateFileW(
                            wide.as_ptr(),
                            FILE_READ_ATTRIBUTES | SYNCHRONIZE,
                            FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
                            std::ptr::null_mut(),
                            OPEN_EXISTING,
                            FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT,
                            std::ptr::null_mut(),
                        )
                    };
                    if handle == INVALID_HANDLE_VALUE {
                        return Err(());
                    }
                    let guard = OwnedHandle(handle);
                    let info = info_for_handle(guard.0)?;
                    if (info.file_attributes & FILE_ATTRIBUTE_REPARSE_POINT) != 0
                        || (info.file_attributes & FILE_ATTRIBUTE_DIRECTORY) == 0
                    {
                        return Err(());
                    }
                    let fid = file_id_from_info(&info);
                    if protected.is_protected_or_inside(&cur, Some(fid)) {
                        return Ok(VerifiedChain::Protected);
                    }
                    handles.push(guard);
                }
                Component::CurDir => continue,
                Component::ParentDir => return Err(()),
                Component::Normal(part) => {
                    if !reached_root {
                        return Err(());
                    }
                    let Some(parent_handle) = handles.last().map(|h| h.0) else {
                        return Err(());
                    };
                    cur.push(part);
                    let inside_boundary = cur.starts_with(boundary) && cur != boundary;
                    let access = if inside_boundary {
                        FILE_LIST_DIRECTORY | FILE_READ_ATTRIBUTES | SYNCHRONIZE
                    } else {
                        FILE_READ_ATTRIBUTES | SYNCHRONIZE
                    };
                    let share = if inside_boundary {
                        FILE_SHARE_READ | FILE_SHARE_WRITE
                    } else {
                        FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE
                    };
                    let Some(guard) = nt_open_relative(
                        parent_handle,
                        part,
                        access,
                        share,
                        FILE_DIRECTORY_FILE | FILE_SYNCHRONOUS_IO_NONALERT,
                    )?
                    else {
                        return Ok(VerifiedChain::NotFound);
                    };
                    let info = info_for_handle(guard.0)?;
                    if (info.file_attributes & FILE_ATTRIBUTE_REPARSE_POINT) != 0
                        || (info.file_attributes & FILE_ATTRIBUTE_DIRECTORY) == 0
                    {
                        return Err(());
                    }
                    let fid = file_id_from_info(&info);
                    if protected.is_protected_or_inside(&cur, Some(fid)) {
                        return Ok(VerifiedChain::Protected);
                    }
                    handles.push(guard);
                }
            }
        }
        if handles.is_empty() {
            return Err(());
        }
        Ok(VerifiedChain::Ready(handles))
    }

    /// Delete a direct child file or empty directory by opening it strictly relative to the
    /// verified parent directory handle with `FILE_OPEN_REPARSE_POINT`, verifying on the
    /// open handle that it is not a reparse point and not protected, and setting
    /// `FileDispositionInfo` on that handle directly.
    fn delete_child_relative(
        parent: Handle,
        name: &std::ffi::OsStr,
        path: &Path,
        expect_dir: bool,
        protected: &ProtectedSet,
        ignore_not_empty: bool,
    ) -> Result<(), ()> {
        let open_opts = if expect_dir {
            FILE_DIRECTORY_FILE | FILE_SYNCHRONOUS_IO_NONALERT
        } else {
            FILE_NON_DIRECTORY_FILE | FILE_SYNCHRONOUS_IO_NONALERT
        };
        let Some(guard) = nt_open_relative(
            parent,
            name,
            DELETE | FILE_READ_ATTRIBUTES | SYNCHRONIZE,
            FILE_SHARE_READ | FILE_SHARE_WRITE,
            open_opts,
        )?
        else {
            return Ok(());
        };
        let info = info_for_handle(guard.0)?;
        if (info.file_attributes & FILE_ATTRIBUTE_REPARSE_POINT) != 0 {
            return Err(());
        }
        let is_dir = (info.file_attributes & FILE_ATTRIBUTE_DIRECTORY) != 0;
        if is_dir != expect_dir {
            return Err(());
        }
        let fid = file_id_from_info(&info);
        if protected.is_protected_or_inside(path, Some(fid))
            || protected.is_ancestor_of_protected(path, Some(fid))
        {
            return Ok(());
        }
        mark_handle_for_deletion(guard.0, ignore_not_empty)
    }

    fn list_children_by_handle(dir_handle: Handle) -> Result<Vec<(OsString, u32)>, ()> {
        // 8-byte aligned buffer as required by GetFileInformationByHandleEx.
        let mut backing = vec![0u64; 8192];
        let byte_cap = backing.len() * std::mem::size_of::<u64>();
        let name_offset = std::mem::offset_of!(FileFullDirInfo, file_name);
        let mut out = Vec::new();
        let mut class = FILE_FULL_DIRECTORY_RESTART_INFO;

        loop {
            let ok = unsafe {
                GetFileInformationByHandleEx(
                    dir_handle,
                    class,
                    backing.as_mut_ptr().cast::<c_void>(),
                    byte_cap as u32,
                )
            };
            class = FILE_FULL_DIRECTORY_INFO;
            if ok == 0 {
                let err = unsafe { GetLastError() };
                if err == ERROR_NO_MORE_FILES {
                    return Ok(out);
                }
                return Err(());
            }
            let base = backing.as_ptr().cast::<u8>();
            let mut offset = 0usize;
            loop {
                if offset + name_offset > byte_cap {
                    return Err(());
                }
                let entry = unsafe { &*(base.add(offset).cast::<FileFullDirInfo>()) };
                let name_bytes = entry.file_name_length as usize;
                if (name_bytes & 1) != 0 || offset + name_offset + name_bytes > byte_cap {
                    return Err(());
                }
                let units = unsafe {
                    std::slice::from_raw_parts(
                        base.add(offset + name_offset).cast::<u16>(),
                        name_bytes / 2,
                    )
                };
                let name = OsString::from_wide(units);
                if name != "." && name != ".." {
                    out.push((name, entry.file_attributes));
                }
                if entry.next_entry_offset == 0 {
                    break;
                }
                let next = entry.next_entry_offset as usize;
                offset = offset.checked_add(next).ok_or(())?;
                if offset >= byte_cap {
                    return Err(());
                }
            }
        }
    }

    fn clean_pinned_dir(
        dir_handle: Handle,
        dir: &Path,
        dir_fid: FileId,
        protected: &ProtectedSet,
        all_clean: &mut bool,
    ) -> bool {
        if protected.is_protected_or_inside(dir, Some(dir_fid)) {
            return false;
        }
        let keep_self = protected.is_ancestor_of_protected(dir, Some(dir_fid));
        let Ok(children) = list_children_by_handle(dir_handle) else {
            *all_clean = false;
            return false;
        };
        let mut any_kept = false;
        for (name, attrs) in children {
            if (attrs & FILE_ATTRIBUTE_REPARSE_POINT) != 0 {
                *all_clean = false;
                any_kept = true;
                continue;
            }
            let child = dir.join(&name);
            if (attrs & FILE_ATTRIBUTE_DIRECTORY) != 0 {
                let opened = nt_open_relative(
                    dir_handle,
                    &name,
                    DELETE | FILE_LIST_DIRECTORY | FILE_READ_ATTRIBUTES | SYNCHRONIZE,
                    FILE_SHARE_READ | FILE_SHARE_WRITE,
                    FILE_DIRECTORY_FILE | FILE_SYNCHRONOUS_IO_NONALERT,
                );
                let guard = match opened {
                    Ok(Some(guard)) => guard,
                    Ok(None) => continue,
                    Err(()) => {
                        *all_clean = false;
                        any_kept = true;
                        continue;
                    }
                };
                let Ok(info) = info_for_handle(guard.0) else {
                    *all_clean = false;
                    any_kept = true;
                    continue;
                };
                if (info.file_attributes & FILE_ATTRIBUTE_REPARSE_POINT) != 0
                    || (info.file_attributes & FILE_ATTRIBUTE_DIRECTORY) == 0
                {
                    *all_clean = false;
                    any_kept = true;
                    continue;
                }
                let child_fid = file_id_from_info(&info);
                if protected.is_protected_or_inside(&child, Some(child_fid)) {
                    any_kept = true;
                    continue;
                }
                let removable = clean_pinned_dir(guard.0, &child, child_fid, protected, all_clean);
                if removable {
                    if protected.is_ancestor_of_protected(&child, Some(child_fid)) {
                        any_kept = true;
                    } else if mark_handle_for_deletion(guard.0, false).is_err() {
                        *all_clean = false;
                        any_kept = true;
                    }
                } else {
                    any_kept = true;
                }
            } else if delete_child_relative(dir_handle, &name, &child, false, protected, false)
                .is_err()
            {
                *all_clean = false;
                any_kept = true;
            }
        }
        !keep_self && !any_kept
    }

    pub(super) fn remove_tree_no_reparse(
        root: &Path,
        boundary: &Path,
        protected: &ProtectedSet,
        all_clean: &mut bool,
    ) {
        if !root.starts_with(boundary) {
            *all_clean = false;
            return;
        }
        let (Some(parent), Some(leaf)) = (root.parent(), root.file_name()) else {
            *all_clean = false;
            return;
        };
        let parent_handles = match verify_dir_chain(parent, boundary, protected) {
            Ok(VerifiedChain::Ready(handles)) => handles,
            Ok(VerifiedChain::NotFound | VerifiedChain::Protected) => return,
            Err(()) => {
                *all_clean = false;
                return;
            }
        };
        let Some(parent_handle) = parent_handles.last().map(|h| h.0) else {
            *all_clean = false;
            return;
        };
        let guard = match nt_open_relative(
            parent_handle,
            leaf,
            DELETE | FILE_LIST_DIRECTORY | FILE_READ_ATTRIBUTES | SYNCHRONIZE,
            FILE_SHARE_READ | FILE_SHARE_WRITE,
            FILE_SYNCHRONOUS_IO_NONALERT,
        ) {
            Ok(Some(guard)) => guard,
            Ok(None) => return,
            Err(()) => {
                *all_clean = false;
                return;
            }
        };
        let Ok(info) = info_for_handle(guard.0) else {
            *all_clean = false;
            return;
        };
        if (info.file_attributes & FILE_ATTRIBUTE_REPARSE_POINT) != 0 {
            *all_clean = false;
            return;
        }
        let fid = file_id_from_info(&info);
        if protected.is_protected_or_inside(root, Some(fid)) {
            return;
        }
        if (info.file_attributes & FILE_ATTRIBUTE_DIRECTORY) != 0 {
            let removable = clean_pinned_dir(guard.0, root, fid, protected, all_clean);
            if removable
                && !protected.is_ancestor_of_protected(root, Some(fid))
                && mark_handle_for_deletion(guard.0, false).is_err()
            {
                *all_clean = false;
            }
        } else if mark_handle_for_deletion(guard.0, false).is_err() {
            *all_clean = false;
        }
    }

    pub(super) fn remove_file_no_reparse(
        path: &Path,
        boundary: &Path,
        protected: &ProtectedSet,
        all_clean: &mut bool,
    ) {
        if !path.starts_with(boundary) {
            *all_clean = false;
            return;
        }
        let (Some(parent), Some(leaf)) = (path.parent(), path.file_name()) else {
            *all_clean = false;
            return;
        };
        let parent_handles = match verify_dir_chain(parent, boundary, protected) {
            Ok(VerifiedChain::Ready(handles)) => handles,
            Ok(VerifiedChain::NotFound | VerifiedChain::Protected) => return,
            Err(()) => {
                *all_clean = false;
                return;
            }
        };
        let Some(parent_handle) = parent_handles.last().map(|h| h.0) else {
            *all_clean = false;
            return;
        };
        if delete_child_relative(parent_handle, leaf, path, false, protected, false).is_err() {
            *all_clean = false;
        }
    }

    pub(super) fn remove_empty_dir_no_reparse(
        dir: &Path,
        boundary: &Path,
        protected: &ProtectedSet,
        all_clean: &mut bool,
    ) {
        if !dir.starts_with(boundary) {
            *all_clean = false;
            return;
        }
        let (Some(parent), Some(leaf)) = (dir.parent(), dir.file_name()) else {
            *all_clean = false;
            return;
        };
        let parent_handles = match verify_dir_chain(parent, boundary, protected) {
            Ok(VerifiedChain::Ready(handles)) => handles,
            Ok(VerifiedChain::NotFound | VerifiedChain::Protected) => return,
            Err(()) => {
                *all_clean = false;
                return;
            }
        };
        let Some(parent_handle) = parent_handles.last().map(|h| h.0) else {
            *all_clean = false;
            return;
        };
        if delete_child_relative(parent_handle, leaf, dir, true, protected, true).is_err() {
            *all_clean = false;
        }
    }
}

/// Remove LocalSR's per-user runtime payloads and caches safely under the current user's
/// account. Never traverses symlinks or Windows junctions (checked from the volume root down
/// using directory handles), never deletes user-configured output or model directories (even
/// when referenced through an alias), and leaves the shared profile untouched while another
/// live installation remains (`keep_shared`). Returns `true` when cleanup completed without
/// refusal or deletion errors.
pub(crate) fn run_uninstall_cleanup(
    paths: &AppPaths,
    data_local_base: &Path,
    roaming_base: Option<&Path>,
    bundle_id: Option<&str>,
    delete_app_data: bool,
    keep_shared: bool,
) -> bool {
    if paths.is_portable_copy() || keep_shared {
        return true;
    }
    let Some(shared_root) = paths.model_root.parent() else {
        return true;
    };
    let cache_root = paths.cache_base.join("LocalSR");

    // Collect configured output and model folders from settings (including any previous save
    // copy and legacy settings) so finished media and custom model folders stay intact even
    // when pointed inside LocalSR's profile tree or reached through an alias.
    let loaded = crate::settings::load(paths).0;
    let mut protected = ProtectedSet::configured_directories(&loaded);
    protected.insert(paths.default_output.clone());
    let settings_previous = paths.settings.with_extension("json.previous");
    for candidate_file in [&paths.settings, &settings_previous, &paths.legacy_settings] {
        if let Ok(raw) = std::fs::read_to_string(candidate_file) {
            if let Ok(json) = serde_json::from_str::<serde_json::Value>(&raw) {
                for key in ["output_directory", "model_directory"] {
                    for dir in [
                        json.get(key).and_then(|v| v.as_str()),
                        json.get("ui")
                            .and_then(|ui| ui.get(key))
                            .and_then(|v| v.as_str()),
                    ]
                    .into_iter()
                    .flatten()
                    {
                        if !dir.trim().is_empty() {
                            protected.insert(PathBuf::from(dir.trim()));
                        }
                    }
                }
            }
        }
    }
    if !delete_app_data {
        for keep in [
            paths.model_root.clone(),
            paths.settings.clone(),
            settings_previous,
            paths.legacy_settings.clone(),
            paths.database.clone(),
            paths.next_root.join("backups"),
            paths.next_root.join("found"),
            paths.next_root.join("masks"),
        ] {
            protected.insert(keep);
        }
    }

    let mut all_clean = true;
    if delete_app_data {
        safe_cleanup::remove_tree_no_reparse(
            shared_root,
            data_local_base,
            &protected,
            &mut all_clean,
        );
        if cache_root != shared_root {
            safe_cleanup::remove_tree_no_reparse(
                &cache_root,
                &paths.cache_base,
                &protected,
                &mut all_clean,
            );
        }
        if let Some(id) = bundle_id
            .filter(|id| !id.is_empty() && !id.contains(['/', '\\']) && *id != "." && *id != "..")
        {
            safe_cleanup::remove_tree_no_reparse(
                &data_local_base.join(id),
                data_local_base,
                &protected,
                &mut all_clean,
            );
            if let Some(roaming) = roaming_base {
                safe_cleanup::remove_tree_no_reparse(
                    &roaming.join(id),
                    roaming,
                    &protected,
                    &mut all_clean,
                );
            }
        }
        return all_clean;
    }

    let cleanup = paths.uninstall_cleanup_paths(false);
    for dir in &cleanup.recursive_dirs {
        let boundary = if dir.starts_with(shared_root) {
            data_local_base
        } else {
            &paths.cache_base
        };
        safe_cleanup::remove_tree_no_reparse(dir, boundary, &protected, &mut all_clean);
    }
    for file in &cleanup.files {
        safe_cleanup::remove_file_no_reparse(file, data_local_base, &protected, &mut all_clean);
    }
    for dir in &cleanup.empty_dirs {
        let boundary = if dir.starts_with(shared_root) {
            data_local_base
        } else {
            &paths.cache_base
        };
        safe_cleanup::remove_empty_dir_no_reparse(dir, boundary, &protected, &mut all_clean);
    }
    all_clean
}

/// Handle `localsr-next --uninstall-cleanup [--delete-app-data] [--keep-shared] [--bundle-id <id>]`
/// invoked by the non-elevated CurrentUser Windows uninstaller before removing the host binary.
pub(crate) fn run_uninstall_cleanup_arguments(args: &[std::ffi::OsString]) -> Option<i32> {
    if args.get(1).and_then(|arg| arg.to_str()) != Some("--uninstall-cleanup") {
        return None;
    }
    #[cfg(windows)]
    if safe_cleanup::is_current_process_elevated() {
        return Some(1);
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
        return Some(1);
    };
    let default_output = UserDirs::new()
        .and_then(|dirs| dirs.desktop_dir().map(Path::to_path_buf))
        .unwrap_or_else(|| base.home_dir().to_path_buf());
    // Do not create directories during uninstall: lay out paths directly without `discover()`.
    let copy = crate::portable_copy::current().cloned();
    if copy.is_some() {
        return Some(0);
    }
    let Ok(paths) = AppPaths::laid_out(
        None,
        base.data_local_dir(),
        base.cache_dir(),
        default_output,
    ) else {
        return Some(1);
    };
    let clean = run_uninstall_cleanup(
        &paths,
        base.data_local_dir(),
        Some(base.data_dir()),
        bundle_id.as_deref(),
        delete_app_data,
        keep_shared,
    );
    Some(if clean { 0 } else { 1 })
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
            sequence_proxies_root: root.join("LocalSR").join("sequence-proxies"),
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

    #[cfg(unix)]
    #[test]
    fn the_account_profile_and_cache_become_owner_only_but_a_portable_copy_does_not() {
        use std::os::unix::fs::PermissionsExt;

        assert_eq!(OWNER_ONLY_PROFILE, cfg!(target_os = "linux"));
        let mode = |path: &Path| std::fs::metadata(path).unwrap().permissions().mode() & 0o777;
        let dir = tempfile::tempdir().unwrap();
        let paths = AppPaths::laid_out(
            None,
            &dir.path().join("data"),
            &dir.path().join("cache"),
            dir.path().join("output"),
        )
        .unwrap()
        .create_startup_directories()
        .unwrap();
        let data_root = dir.path().join("data/LocalSR");
        let cache_root = dir.path().join("cache/LocalSR");
        assert_eq!(
            paths.private_roots(),
            vec![data_root.clone(), cache_root.clone()]
        );
        // What a umask of 022 left in earlier versions.
        for root in [&data_root, &cache_root] {
            std::fs::set_permissions(root, std::fs::Permissions::from_mode(0o755)).unwrap();
        }
        paths.restrict_to_owner();
        assert_eq!(mode(&data_root), 0o700);
        assert_eq!(mode(&cache_root), 0o700);
        assert!(paths.work_root.is_dir() && paths.preview_root.is_dir());

        let folder = tempfile::tempdir().unwrap();
        let portable = AppPaths::portable_under(folder.path());
        assert!(portable.private_roots().is_empty());
    }

    #[test]
    fn data_loss_discovery_succeeds_without_a_sequence_proxy_directory() {
        let dir = tempfile::tempdir().unwrap();
        let paths = AppPaths::under(dir.path());
        let paths = paths.create_startup_directories().unwrap();
        assert!(!paths.sequence_proxies_root.exists());
        std::fs::write(&paths.sequence_proxies_root, b"existing file").unwrap();
        let paths = paths
            .create_startup_directories()
            .expect("discovery must work without the optional sequence proxy cache");
        assert!(paths.preview_root.is_dir());
        assert!(paths.work_root.is_dir());
        assert_eq!(
            std::fs::read(&paths.sequence_proxies_root).unwrap(),
            b"existing file"
        );
    }

    #[test]
    fn data_loss_startup_asset_scope_survives_unavailable_sequence_cache() {
        let dir = tempfile::tempdir().unwrap();
        let paths = AppPaths::under(dir.path());
        std::fs::create_dir_all(&paths.preview_root).unwrap();
        let preview = paths.preview_root.join("preview.jpg");
        std::fs::write(&preview, b"preview").unwrap();
        let app = tauri::test::mock_app();
        let scope = tauri::scope::fs::Scope::new(
            &app,
            &tauri::utils::config::FsScope::AllowedPaths(Vec::new()),
        )
        .unwrap();
        crate::authorize_asset_caches(&scope, &paths).unwrap();
        assert!(!paths.sequence_proxies_root.exists());
        std::fs::write(&paths.sequence_proxies_root, b"existing file").unwrap();
        crate::authorize_asset_caches(&scope, &paths)
            .expect("startup asset authorization must tolerate an unavailable sequence cache");
        assert!(scope.is_allowed(&preview));
        assert!(!scope.is_allowed(&paths.sequence_proxies_root));
    }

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
        assert_eq!(shared_kept, UninstallCleanup::default());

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
    fn run_uninstall_cleanup_protects_configured_outputs_models_aliases_and_shared_state() {
        let root_tmp = tempfile::tempdir().unwrap();
        let root = std::fs::canonicalize(root_tmp.path()).unwrap();
        let data_local = root.join("AppData/Local");
        let roaming = root.join("AppData/Roaming");
        let paths =
            AppPaths::laid_out(None, &data_local, &data_local, root.join("Desktop")).unwrap();
        let nested_output = paths.preview_root.join("MySavedPhotos");
        let nested_models = paths.sections_root.join("CustomModels");
        std::fs::create_dir_all(&nested_output).unwrap();
        std::fs::create_dir_all(&nested_models).unwrap();
        std::fs::write(nested_output.join("photo.png"), b"keep-output").unwrap();
        std::fs::write(nested_models.join("custom.pth"), b"keep-model").unwrap();
        std::fs::write(paths.preview_root.join("thumb.png"), b"cache").unwrap();
        std::fs::create_dir_all(&paths.work_root).unwrap();
        std::fs::write(paths.work_root.join("job.tmp"), b"active-work").unwrap();
        std::fs::create_dir_all(paths.next_root.join("engines/v1")).unwrap();
        std::fs::write(paths.next_root.join("engines/v1/worker"), b"bin").unwrap();
        std::fs::create_dir_all(&paths.model_root).unwrap();
        std::fs::write(paths.model_root.join("model.pth"), b"weights").unwrap();
        std::fs::write(&paths.database, b"db").unwrap();
        std::fs::write(paths.next_root.join("active-engine.txt"), b"v1").unwrap();

        // Point output_directory through a filesystem alias on Unix to prove identity protection.
        #[cfg(unix)]
        let configured_output = {
            let alias = root.join("AliasToMySavedPhotos");
            std::os::unix::fs::symlink(&nested_output, &alias).unwrap();
            alias
        };
        #[cfg(not(unix))]
        let configured_output = nested_output.clone();

        std::fs::write(
            &paths.settings,
            serde_json::json!({
                "ui": {
                    "output_directory": configured_output.to_string_lossy(),
                    "model_directory": nested_models.to_string_lossy(),
                }
            })
            .to_string(),
        )
        .unwrap();
        std::fs::create_dir_all(roaming.join("com.localsr.app")).unwrap();
        std::fs::write(roaming.join("com.localsr.app/state.json"), b"{}").unwrap();

        // With keep_shared=true (another live copy exists), the shared profile — including
        // next/work, previews, engines, and active-engine.txt — is left completely untouched.
        assert!(run_uninstall_cleanup(
            &paths,
            &data_local,
            Some(&roaming),
            Some("com.localsr.app"),
            false,
            true,
        ));
        assert!(paths.next_root.join("engines/v1/worker").is_file());
        assert!(paths.next_root.join("active-engine.txt").is_file());
        assert!(paths.work_root.join("job.tmp").is_file());
        assert!(paths.preview_root.join("thumb.png").is_file());
        assert!(nested_output.join("photo.png").is_file());
        assert!(nested_models.join("custom.pth").is_file());
        assert!(paths.model_root.join("model.pth").is_file());

        // With keep_shared=false and delete_app_data=false, engines/work/caches go while
        // models, settings, db, configured output (via alias), and configured model_directory stay.
        assert!(run_uninstall_cleanup(
            &paths,
            &data_local,
            Some(&roaming),
            Some("com.localsr.app"),
            false,
            false,
        ));
        assert!(!paths.next_root.join("engines").exists());
        assert!(!paths.next_root.join("active-engine.txt").exists());
        assert!(!paths.work_root.exists());
        assert!(!paths.preview_root.join("thumb.png").exists());
        assert!(paths.model_root.join("model.pth").is_file());
        assert!(paths.settings.is_file());
        assert!(paths.database.is_file());
        assert!(nested_output.join("photo.png").is_file());
        assert!(nested_models.join("custom.pth").is_file());

        // With delete_app_data=true and keep_shared=false, default models/settings/roaming dir go,
        // yet configured output_directory (resolved through alias) and model_directory stay.
        assert!(run_uninstall_cleanup(
            &paths,
            &data_local,
            Some(&roaming),
            Some("com.localsr.app"),
            true,
            false,
        ));
        assert!(!paths.model_root.exists());
        assert!(!paths.settings.exists());
        assert!(!roaming.join("com.localsr.app").exists());
        assert!(nested_output.join("photo.png").is_file());
        assert!(nested_models.join("custom.pth").is_file());
    }

    #[test]
    fn run_uninstall_cleanup_protects_descendants_when_output_dir_is_an_ancestor() {
        let root_tmp = tempfile::tempdir().unwrap();
        let root = std::fs::canonicalize(root_tmp.path()).unwrap();
        let data_local = root.join("AppData/Local");
        let paths =
            AppPaths::laid_out(None, &data_local, &data_local, root.join("Desktop")).unwrap();
        let shared_root = data_local.join("LocalSR");
        std::fs::create_dir_all(&paths.preview_root).unwrap();
        std::fs::write(paths.preview_root.join("user.png"), b"keep").unwrap();
        std::fs::create_dir_all(&paths.next_root).unwrap();
        // User pointed output_directory at the parent LocalSR directory itself.
        std::fs::write(
            &paths.settings,
            serde_json::json!({ "ui": { "output_directory": shared_root.to_string_lossy() } })
                .to_string(),
        )
        .unwrap();

        assert!(run_uninstall_cleanup(
            &paths,
            &data_local,
            None,
            None,
            false,
            false,
        ));
        assert!(paths.preview_root.join("user.png").is_file());
    }

    #[cfg(unix)]
    #[test]
    fn run_uninstall_cleanup_never_traverses_symlinks_or_reparse_ancestors() {
        use std::os::unix::fs::symlink;

        let root_tmp = tempfile::tempdir().unwrap();
        let root = std::fs::canonicalize(root_tmp.path()).unwrap();
        let data_local = root.join("AppData/Local");
        let victim = root.join("victim");
        std::fs::create_dir_all(&victim).unwrap();
        std::fs::write(victim.join("important.txt"), b"do-not-delete").unwrap();

        let paths =
            AppPaths::laid_out(None, &data_local, &data_local, root.join("Desktop")).unwrap();
        std::fs::create_dir_all(paths.next_root.join("engines")).unwrap();
        symlink(&victim, paths.next_root.join("engines/escape")).unwrap();
        // Also plant a symlink as a cleanup root itself (`updates` -> victim).
        symlink(&victim, paths.next_root.join("updates")).unwrap();

        // Refusing symlinks reports incomplete cleanup (`false`) and never touches victim.
        assert!(!run_uninstall_cleanup(
            &paths,
            &data_local,
            None,
            None,
            true,
            false,
        ));
        assert_eq!(
            std::fs::read_to_string(victim.join("important.txt")).unwrap(),
            "do-not-delete"
        );

        // An ancestor symlink ABOVE data_local_base must also fail closed.
        let real_appdata = root.join("RealAppData");
        std::fs::create_dir_all(real_appdata.join("Local/LocalSR/previews")).unwrap();
        std::fs::write(
            real_appdata.join("Local/LocalSR/previews/stay.png"),
            b"do-not-delete",
        )
        .unwrap();
        let link_appdata = root.join("LinkedAppData");
        symlink(&real_appdata, &link_appdata).unwrap();
        let linked_local = link_appdata.join("Local");
        let linked_paths =
            AppPaths::laid_out(None, &linked_local, &linked_local, root.join("Desktop")).unwrap();
        assert!(!run_uninstall_cleanup(
            &linked_paths,
            &linked_local,
            None,
            None,
            false,
            false,
        ));
        assert!(real_appdata
            .join("Local/LocalSR/previews/stay.png")
            .is_file());
    }

    #[cfg(windows)]
    #[test]
    fn run_uninstall_cleanup_never_traverses_windows_junctions() {
        let root_tmp = tempfile::tempdir().unwrap();
        let root = std::fs::canonicalize(root_tmp.path()).unwrap();
        let data_local = root.join("AppData\\Local");
        let victim = root.join("victim");
        std::fs::create_dir_all(&victim).unwrap();
        std::fs::write(victim.join("important.txt"), b"do-not-delete").unwrap();

        let paths =
            AppPaths::laid_out(None, &data_local, &data_local, root.join("Desktop")).unwrap();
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

        assert!(!run_uninstall_cleanup(
            &paths,
            &data_local,
            None,
            None,
            true,
            false,
        ));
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
        let payload = std::fs::read_to_string(
            PathBuf::from(env!("CARGO_MANIFEST_DIR"))
                .join("../../packaging/windows/engine-payload.nsh"),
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
            !payload.contains("RMDir /r"),
            "engine-payload.nsh must not use link-following NSIS RMDir /r"
        );
        assert!(
            !nsi.contains(r#"RmDir /r "$LOCALAPPDATA"#) && !nsi.contains(r#"RmDir /r "$APPDATA"#),
            "installer.nsi must not use NSIS RmDir /r on profile folders"
        );
        assert!(common.contains(r#"${AndIf} $InstallMode == "CurrentUser""#));
        assert!(common.contains("$UninstallerElevated <> 1"));
        assert!(nsi.contains("--uninstall-cleanup"));
        assert!(nsi.contains("--keep-shared"));
        assert!(nsi.contains("--delete-app-data"));
        assert!(nsi.contains("un.RemoveDirNoReparse"));
    }
}
