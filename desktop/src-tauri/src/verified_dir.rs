//! Verified directory handles and file identities for launch folders, scratch directories,
//! progress reports, and private plugin request files.
//!
//! Every path descent walks component-by-component without following symlinks or Windows
//! reparse points/junctions, retaining a directory handle and volume+inode/index identity so
//! an ancestor swap cannot redirect directory creation, file creation, private request
//! consumption, recursive cleanup, or report updates.

use std::{
    ffi::OsString,
    fs::{self, File},
    io::{self, Error, ErrorKind},
    path::{Component, Path, PathBuf},
};

use serde::{Deserialize, Serialize};

use crate::grants;

/// Stable filesystem identity of a directory or regular file on the current platform.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Serialize, Deserialize)]
pub struct FileIdentity {
    #[cfg(any(target_os = "macos", target_os = "linux"))]
    pub dev: u64,
    #[cfg(any(target_os = "macos", target_os = "linux"))]
    pub ino: u64,
    #[cfg(windows)]
    pub volume_serial: u32,
    #[cfg(windows)]
    pub file_index: u64,
}

/// An open directory handle verified to have no symlink/reparse-point components from the
/// volume root (modulo immutable macOS root aliases `/var` -> `/private/var`, `/tmp` ->
/// `/private/tmp`, `/etc` -> `/private/etc`).
pub struct VerifiedDirHandle {
    #[cfg(any(target_os = "macos", target_os = "linux"))]
    dir_fd: std::os::fd::OwnedFd,
    #[cfg(windows)]
    dir_handle: File,
    path: PathBuf,
    identity: FileIdentity,
}

impl VerifiedDirHandle {
    /// Open an existing local directory without following symlinks or reparse points.
    pub fn open_existing(path: &Path) -> io::Result<Self> {
        walk_dir(path, false, 0o755, false)
    }

    /// Open an existing directory with the listing access needed by `sweep_children`.
    pub fn open_existing_for_sweep(path: &Path) -> io::Result<Self> {
        walk_dir(path, false, 0o755, true)
    }

    /// Open or create a local directory component-by-component without following symlinks or
    /// reparse points. If any existing ancestor is a symlink/junction, fails BEFORE creating
    /// any missing descendants.
    #[cfg(all(test, unix))]
    pub fn open_or_create(path: &Path) -> io::Result<Self> {
        walk_dir(path, true, 0o755, false)
    }

    /// Open or create a private (`0o700` on Unix) directory without following links.
    pub fn open_or_create_private(path: &Path) -> io::Result<Self> {
        walk_dir(path, true, 0o700, false)
    }

    /// Walk the longest existing non-symlink prefix of `path` without creating any directories,
    /// returning the pinned handle of the deepest existing ancestor and the remaining components.
    /// Fails immediately if any existing component is a symlink/reparse point or non-directory.
    pub fn deepest_existing_ancestor(path: &Path) -> io::Result<(Self, Vec<OsString>)> {
        if !path.is_absolute() || !grants::is_local_volume(path) {
            return Err(Error::new(
                ErrorKind::InvalidInput,
                "directory path must be an absolute local path",
            ));
        }
        for component in path.components() {
            if matches!(component, Component::ParentDir) {
                return Err(Error::new(
                    ErrorKind::InvalidInput,
                    "directory path may not contain parent traversal",
                ));
            }
        }
        let normalized = normalize_os_root_alias(path);
        let mut cursor = normalized.as_path();
        let mut missing: Vec<OsString> = Vec::new();
        loop {
            match Self::open_existing(cursor) {
                Ok(handle) => {
                    missing.reverse();
                    return Ok((handle, missing));
                }
                Err(err) if err.kind() == ErrorKind::NotFound => {
                    let Some(name) = cursor.file_name() else {
                        return Err(err);
                    };
                    missing.push(name.to_os_string());
                    let Some(parent) = cursor.parent() else {
                        return Err(err);
                    };
                    cursor = parent;
                }
                Err(err) => return Err(err),
            }
        }
    }

    pub fn path(&self) -> &Path {
        &self.path
    }

    pub fn identity(&self) -> FileIdentity {
        self.identity
    }

    /// Whether `self` is the exact same directory as `root` or a real non-symlink descendant of
    /// `root`, compared strictly by filesystem identity (never case-folded string prefixes).
    pub fn is_same_or_descendant_of(&self, root: &VerifiedDirHandle) -> io::Result<bool> {
        if self.identity == root.identity {
            return Ok(true);
        }
        let mut cursor = self.path.clone();
        for _ in 0..256 {
            let Some(parent) = cursor.parent() else {
                break;
            };
            if parent == cursor {
                break;
            }
            let parent_handle = Self::open_existing(parent)?;
            if parent_handle.identity == root.identity {
                return Ok(true);
            }
            cursor = parent_handle.path;
        }
        Ok(false)
    }

    /// Open or create each relative `Normal` path component strictly inside `self`'s pinned
    /// directory handle (never re-walking from the filesystem root, so an ancestor swap cannot
    /// redirect creation of missing subdirectories).
    pub fn into_descendants(self, components: &[OsString], mode: u32) -> io::Result<Self> {
        if components.is_empty() {
            return Ok(self);
        }
        #[cfg(any(target_os = "macos", target_os = "linux"))]
        {
            use std::ffi::CString;
            use std::os::fd::{AsRawFd, FromRawFd, OwnedFd};
            let mut cur_fd = self.dir_fd;
            let mut built = self.path;
            for part in components {
                let Some(part_str) = part.to_str() else {
                    return Err(Error::new(
                        ErrorKind::InvalidInput,
                        "non-UTF-8 directory component",
                    ));
                };
                check_single_component(part_str)?;
                let c_part = CString::new(part_str)
                    .map_err(|_| Error::new(ErrorKind::InvalidInput, "NUL in path"))?;
                let mut next = unsafe {
                    libc::openat(
                        cur_fd.as_raw_fd(),
                        c_part.as_ptr(),
                        libc::O_RDONLY | libc::O_DIRECTORY | libc::O_NOFOLLOW | libc::O_CLOEXEC,
                    )
                };
                if next < 0 {
                    let err = Error::last_os_error();
                    if err.kind() == ErrorKind::NotFound {
                        let mk = unsafe {
                            libc::mkdirat(cur_fd.as_raw_fd(), c_part.as_ptr(), mode as libc::mode_t)
                        };
                        if mk != 0 {
                            let mk_err = Error::last_os_error();
                            if mk_err.kind() != ErrorKind::AlreadyExists {
                                return Err(mk_err);
                            }
                        }
                        next = unsafe {
                            libc::openat(
                                cur_fd.as_raw_fd(),
                                c_part.as_ptr(),
                                libc::O_RDONLY
                                    | libc::O_DIRECTORY
                                    | libc::O_NOFOLLOW
                                    | libc::O_CLOEXEC,
                            )
                        };
                        if next < 0 {
                            return Err(Error::last_os_error());
                        }
                    } else {
                        return Err(err);
                    }
                }
                cur_fd = unsafe { OwnedFd::from_raw_fd(next) };
                built.push(part);
            }
            let identity = unix_identity_of_fd(cur_fd.as_raw_fd())?;
            Ok(Self {
                dir_fd: cur_fd,
                path: built,
                identity,
            })
        }
        #[cfg(windows)]
        {
            let _ = mode;
            win::open_or_create_relative_descendants(self, components)
        }
        #[cfg(all(not(any(target_os = "macos", target_os = "linux")), not(windows)))]
        {
            let _ = mode;
            let mut built = self.path;
            for part in components {
                let part_str = part
                    .to_str()
                    .ok_or_else(|| Error::new(ErrorKind::InvalidInput, "invalid component"))?;
                check_single_component(part_str)?;
                built.push(part);
                if !built.is_dir() {
                    fs::create_dir(&built)?;
                }
            }
            Self::open_existing(&built)
        }
    }

    /// Return the canonical local path of an already-open child file without re-resolving its
    /// pathname on disk (via `F_GETPATH` on macOS, `GetFinalPathNameByHandleW` on Windows, or
    /// the verified symlink-free ancestor path on Linux).
    pub fn canonical_path_of_open_file(&self, name: &str, file: &File) -> io::Result<PathBuf> {
        check_single_component(name)?;
        #[cfg(target_os = "macos")]
        {
            use std::os::fd::AsRawFd;
            let mut buf = [0u8; libc::PATH_MAX as usize];
            if unsafe { libc::fcntl(file.as_raw_fd(), libc::F_GETPATH, buf.as_mut_ptr()) } == 0 {
                let nul = buf.iter().position(|&b| b == 0).unwrap_or(buf.len());
                if let Ok(text) = std::str::from_utf8(&buf[..nul]) {
                    if !text.is_empty() {
                        return Ok(PathBuf::from(text));
                    }
                }
            }
            Ok(self.path.join(name))
        }
        #[cfg(target_os = "linux")]
        {
            let _ = file;
            Ok(self.path.join(name))
        }
        #[cfg(windows)]
        {
            let _ = name;
            win::final_path_of_handle(file)
        }
        #[cfg(all(not(any(target_os = "macos", target_os = "linux")), not(windows)))]
        {
            let _ = file;
            Ok(self.path.join(name))
        }
    }

    /// Delete an already-open direct child file created inside `self` without risking unlinking a
    /// replacement entry. On Windows marks the open handle directly for deletion (`FileDispositionInfo`);
    /// on Unix keeps `file` open (preventing inode reuse) while verifying `name` still resolves
    /// to `expected_id` (`nlink == 1`) before calling `unlinkat`.
    pub fn delete_open_file(
        &self,
        name: &str,
        file: File,
        expected_id: FileIdentity,
    ) -> io::Result<()> {
        check_single_component(name)?;
        #[cfg(windows)]
        {
            let _ = expected_id;
            let result = win::delete_open_handle(&file);
            drop(file);
            result
        }
        #[cfg(any(target_os = "macos", target_os = "linux"))]
        {
            let _ = file.set_len(0);
            self.verify_child_regular_file(name, expected_id)?;
            let result = self.unlink_file(name);
            drop(file);
            result
        }
        #[cfg(all(not(any(target_os = "macos", target_os = "linux")), not(windows)))]
        {
            let _ = expected_id;
            drop(file);
            self.unlink_file(name)
        }
    }

    /// Create a brand-new direct child directory inside `self` (failing if it already exists)
    /// and return its verified handle.
    pub fn create_subdir(&self, name: &str, mode: u32) -> io::Result<Self> {
        check_single_component(name)?;
        #[cfg(any(target_os = "macos", target_os = "linux"))]
        {
            use std::ffi::CString;
            use std::os::fd::{AsRawFd, FromRawFd, OwnedFd};
            let c_name = CString::new(name)
                .map_err(|_| Error::new(ErrorKind::InvalidInput, "invalid directory name"))?;
            // SAFETY: `self.dir_fd` is an open directory fd and `c_name` is NUL-terminated.
            if unsafe {
                libc::mkdirat(
                    self.dir_fd.as_raw_fd(),
                    c_name.as_ptr(),
                    mode as libc::mode_t,
                )
            } != 0
            {
                return Err(Error::last_os_error());
            }
            let fd = unsafe {
                libc::openat(
                    self.dir_fd.as_raw_fd(),
                    c_name.as_ptr(),
                    libc::O_RDONLY | libc::O_DIRECTORY | libc::O_NOFOLLOW | libc::O_CLOEXEC,
                )
            };
            if fd < 0 {
                return Err(Error::last_os_error());
            }
            // SAFETY: `fd` was just opened by `openat`.
            let owned = unsafe { OwnedFd::from_raw_fd(fd) };
            let identity = unix_identity_of_fd(owned.as_raw_fd())?;
            Ok(Self {
                dir_fd: owned,
                path: self.path.join(name),
                identity,
            })
        }
        #[cfg(windows)]
        {
            let _ = mode;
            let (child, identity) = win::create_relative_subdir(&self.dir_handle, name)?;
            Ok(Self {
                dir_handle: child,
                path: self.path.join(name),
                identity,
            })
        }
        #[cfg(all(not(any(target_os = "macos", target_os = "linux")), not(windows)))]
        {
            let _ = mode;
            let child = self.path.join(name);
            fs::create_dir(&child)?;
            Self::open_existing(&child)
        }
    }

    /// Exclusively create a new read/write regular file inside `self` (`0o600` on Unix; shared
    /// read-only with other processes on Windows so external processes cannot overwrite or
    /// replace it while held open) without following links, returning the open file and identity.
    pub fn create_new_rw_file(&self, name: &str) -> io::Result<(File, FileIdentity)> {
        check_single_component(name)?;
        #[cfg(any(target_os = "macos", target_os = "linux"))]
        {
            use std::ffi::CString;
            use std::os::fd::{AsRawFd, FromRawFd};
            let c_name = CString::new(name)
                .map_err(|_| Error::new(ErrorKind::InvalidInput, "invalid file name"))?;
            let fd = unsafe {
                libc::openat(
                    self.dir_fd.as_raw_fd(),
                    c_name.as_ptr(),
                    libc::O_RDWR
                        | libc::O_CREAT
                        | libc::O_EXCL
                        | libc::O_NOFOLLOW
                        | libc::O_CLOEXEC,
                    0o600 as libc::c_uint,
                )
            };
            if fd < 0 {
                return Err(Error::last_os_error());
            }
            // SAFETY: `fd` was just opened by `openat`.
            let file = unsafe { File::from_raw_fd(fd) };
            let identity = file_identity_of_file(&file)?;
            Ok((file, identity))
        }
        #[cfg(windows)]
        {
            win::create_relative_rw_file(&self.dir_handle, name)
        }
        #[cfg(all(not(any(target_os = "macos", target_os = "linux")), not(windows)))]
        {
            let file = fs::OpenOptions::new()
                .read(true)
                .write(true)
                .create_new(true)
                .open(self.path.join(name))?;
            let identity = file_identity_of_file(&file)?;
            Ok((file, identity))
        }
    }

    /// Rename a file created in this private directory, without reopening the directory by path.
    pub fn rename_child_file(&self, from: &str, file: &File, to: &str) -> io::Result<()> {
        check_single_component(from)?;
        check_single_component(to)?;
        #[cfg(any(target_os = "macos", target_os = "linux"))]
        {
            use std::ffi::CString;
            use std::os::fd::AsRawFd;
            let _ = file;
            let from = CString::new(from).expect("validated child name");
            let to = CString::new(to).expect("validated child name");
            let fd = self.dir_fd.as_raw_fd();
            if unsafe { libc::renameat(fd, from.as_ptr(), fd, to.as_ptr()) } != 0 {
                return Err(Error::last_os_error());
            }
            Ok(())
        }
        #[cfg(windows)]
        {
            win::rename_open_file(&self.dir_handle, file, to)
        }
        #[cfg(all(not(any(target_os = "macos", target_os = "linux")), not(windows)))]
        {
            let _ = file;
            fs::rename(self.path.join(from), self.path.join(to))
        }
    }

    /// Verify that direct child `name` inside `self` is STILL a plain single-link regular file
    /// with identity `expected_id`, without following symlinks or reparse points.
    pub fn verify_child_regular_file(
        &self,
        name: &str,
        expected_id: FileIdentity,
    ) -> io::Result<()> {
        check_single_component(name)?;
        #[cfg(any(target_os = "macos", target_os = "linux"))]
        {
            use std::ffi::CString;
            use std::os::fd::AsRawFd;
            let c_name = CString::new(name)
                .map_err(|_| Error::new(ErrorKind::InvalidInput, "invalid file name"))?;
            let mut st = std::mem::MaybeUninit::<libc::stat>::zeroed();
            if unsafe {
                libc::fstatat(
                    self.dir_fd.as_raw_fd(),
                    c_name.as_ptr(),
                    st.as_mut_ptr(),
                    libc::AT_SYMLINK_NOFOLLOW,
                )
            } != 0
            {
                return Err(Error::last_os_error());
            }
            // SAFETY: `fstatat` succeeded and initialized `st`.
            let st = unsafe { st.assume_init() };
            let is_reg = (st.st_mode & libc::S_IFMT) == libc::S_IFREG;
            #[allow(clippy::unnecessary_cast)]
            let live_id = FileIdentity {
                dev: st.st_dev as u64,
                ino: st.st_ino as u64,
            };
            #[allow(clippy::unnecessary_cast)]
            let nlink = st.st_nlink as u64;
            let owner_ok = st.st_uid == unsafe { libc::geteuid() };
            if !is_reg || nlink != 1 || !owner_ok || live_id != expected_id {
                return Err(Error::new(
                    ErrorKind::PermissionDenied,
                    "target file was replaced or linked",
                ));
            }
            Ok(())
        }
        #[cfg(windows)]
        {
            let live_id = win::stat_relative_plain_file(&self.dir_handle, name)?;
            if live_id != expected_id {
                return Err(Error::new(
                    ErrorKind::PermissionDenied,
                    "target file was replaced or linked",
                ));
            }
            Ok(())
        }
        #[cfg(all(not(any(target_os = "macos", target_os = "linux")), not(windows)))]
        {
            let _ = (name, expected_id);
            Ok(())
        }
    }

    /// Open an existing regular file inside `self` read-only without following symlinks or
    /// blocking on a FIFO, rejecting hardlinked aliases (`nlink != 1`) and non-regular files.
    pub fn open_regular_file_ro(
        &self,
        name: &str,
        require_owner: bool,
    ) -> io::Result<(File, FileIdentity, fs::Metadata)> {
        self.open_file_ro(name, require_owner, true)
    }

    /// Read a user-selected regular file through its verified parent, allowing hard links.
    pub fn open_media_file_ro(&self, name: &str) -> io::Result<File> {
        self.open_file_ro(name, false, false)
            .map(|(file, _, _)| file)
    }

    fn open_file_ro(
        &self,
        name: &str,
        require_owner: bool,
        single_link: bool,
    ) -> io::Result<(File, FileIdentity, fs::Metadata)> {
        check_single_component(name)?;
        #[cfg(any(target_os = "macos", target_os = "linux"))]
        {
            use std::ffi::CString;
            use std::os::fd::{AsRawFd, FromRawFd};
            use std::os::unix::fs::MetadataExt;
            let c_name = CString::new(name)
                .map_err(|_| Error::new(ErrorKind::InvalidInput, "invalid file name"))?;
            let fd = unsafe {
                libc::openat(
                    self.dir_fd.as_raw_fd(),
                    c_name.as_ptr(),
                    libc::O_RDONLY | libc::O_NOFOLLOW | libc::O_NONBLOCK | libc::O_CLOEXEC,
                )
            };
            if fd < 0 {
                return Err(Error::last_os_error());
            }
            // SAFETY: `fd` was just opened by `openat`.
            let file = unsafe { File::from_raw_fd(fd) };
            let meta = file.metadata()?;
            if !meta.file_type().is_file() || (single_link && meta.nlink() != 1) {
                return Err(Error::new(
                    ErrorKind::InvalidInput,
                    "entry is not a plain regular file with the required link count",
                ));
            }
            if require_owner {
                if meta.uid() != unsafe { libc::geteuid() } {
                    return Err(Error::new(
                        ErrorKind::PermissionDenied,
                        "file is not owned by this user",
                    ));
                }
                if (meta.mode() & 0o077) != 0 {
                    return Err(Error::new(
                        ErrorKind::PermissionDenied,
                        "private file is accessible by group or others",
                    ));
                }
            }
            let identity = FileIdentity {
                dev: meta.dev(),
                ino: meta.ino(),
            };
            Ok((file, identity, meta))
        }
        #[cfg(windows)]
        {
            let _ = require_owner;
            win::open_relative_plain_file_ro(&self.dir_handle, name, single_link)
        }
        #[cfg(all(not(any(target_os = "macos", target_os = "linux")), not(windows)))]
        {
            let _ = (require_owner, single_link);
            let file = File::open(self.path.join(name))?;
            let meta = file.metadata()?;
            let identity = file_identity_of_file(&file)?;
            Ok((file, identity, meta))
        }
    }

    /// Atomically claim a direct child regular file `name` by moving it to a fresh unique
    /// `claim_name` inside `self` (so at most one concurrent consumer can ever win), opening the
    /// claimed plain regular file (verifying owner and non-group/world-writable on Unix), and
    /// immediately unlinking `claim_name` — failing closed if either move or unlink fails.
    pub fn claim_and_consume_private_file(
        &self,
        name: &str,
        claim_name: &str,
    ) -> io::Result<(File, FileIdentity, fs::Metadata)> {
        check_single_component(name)?;
        check_single_component(claim_name)?;
        #[cfg(any(target_os = "macos", target_os = "linux"))]
        {
            use std::ffi::CString;
            use std::os::fd::AsRawFd;
            let c_name = CString::new(name)
                .map_err(|_| Error::new(ErrorKind::InvalidInput, "invalid file name"))?;
            let c_claim = CString::new(claim_name)
                .map_err(|_| Error::new(ErrorKind::InvalidInput, "invalid claim name"))?;
            let dir_fd = self.dir_fd.as_raw_fd();
            // Reject non-regular entries (such as symlinks) before renaming them.
            let mut st = std::mem::MaybeUninit::<libc::stat>::zeroed();
            if unsafe {
                libc::fstatat(
                    dir_fd,
                    c_name.as_ptr(),
                    st.as_mut_ptr(),
                    libc::AT_SYMLINK_NOFOLLOW,
                )
            } != 0
            {
                return Err(Error::last_os_error());
            }
            let st = unsafe { st.assume_init() };
            if (st.st_mode & libc::S_IFMT) != libc::S_IFREG {
                return Err(Error::new(
                    ErrorKind::InvalidInput,
                    "private request entry is not a regular file",
                ));
            }
            // Kernel-serialized rename inside `dir_fd`: if two processes race to consume `name`,
            // strictly one rename succeeds and the loser receives ENOENT.
            if unsafe { libc::renameat(dir_fd, c_name.as_ptr(), dir_fd, c_claim.as_ptr()) } != 0 {
                return Err(Error::last_os_error());
            }
            let opened = self.open_regular_file_ro(claim_name, true);
            let unlinked = self.unlink_file(claim_name);
            let (file, id, meta) = opened?;
            unlinked?;
            Ok((file, id, meta))
        }
        #[cfg(windows)]
        {
            win::claim_and_consume_relative_file(&self.dir_handle, name, claim_name)
        }
        #[cfg(all(not(any(target_os = "macos", target_os = "linux")), not(windows)))]
        {
            fs::rename(self.path.join(name), self.path.join(claim_name))?;
            let opened = self.open_regular_file_ro(claim_name, true);
            let unlinked = self.unlink_file(claim_name);
            let (file, id, meta) = opened?;
            unlinked?;
            Ok((file, id, meta))
        }
    }

    /// Remove a direct child file inside `self` without following symlinks.
    pub fn unlink_file(&self, name: &str) -> io::Result<()> {
        check_single_component(name)?;
        #[cfg(any(target_os = "macos", target_os = "linux"))]
        {
            use std::ffi::CString;
            use std::os::fd::AsRawFd;
            let c_name = CString::new(name)
                .map_err(|_| Error::new(ErrorKind::InvalidInput, "invalid file name"))?;
            if unsafe { libc::unlinkat(self.dir_fd.as_raw_fd(), c_name.as_ptr(), 0) } != 0 {
                return Err(Error::last_os_error());
            }
            Ok(())
        }
        #[cfg(windows)]
        {
            win::unlink_relative_file(&self.dir_handle, name)
        }
        #[cfg(all(not(any(target_os = "macos", target_os = "linux")), not(windows)))]
        {
            fs::remove_file(self.path.join(name))
        }
    }

    /// Recursively remove a direct child directory `child_name` strictly relative to `self`
    /// without following symlinks or reparse points, verifying `expected_child_id` (when given)
    /// BEFORE deleting anything inside it. Returns `Ok(())` if `child_name` is already absent.
    pub fn remove_child_dir_tree(
        &self,
        child_name: &str,
        expected_child_id: Option<FileIdentity>,
    ) -> io::Result<()> {
        check_single_component(child_name)?;
        #[cfg(any(target_os = "macos", target_os = "linux"))]
        {
            use std::ffi::CString;
            use std::os::fd::{AsRawFd, FromRawFd, OwnedFd};
            let c_name = CString::new(child_name)
                .map_err(|_| Error::new(ErrorKind::InvalidInput, "invalid directory name"))?;
            let fd = unsafe {
                libc::openat(
                    self.dir_fd.as_raw_fd(),
                    c_name.as_ptr(),
                    libc::O_RDONLY | libc::O_DIRECTORY | libc::O_NOFOLLOW | libc::O_CLOEXEC,
                )
            };
            if fd < 0 {
                let err = Error::last_os_error();
                if err.kind() == ErrorKind::NotFound {
                    return Ok(());
                }
                return Err(err);
            }
            let child_fd = unsafe { OwnedFd::from_raw_fd(fd) };
            if let Some(expected) = expected_child_id {
                let actual = unix_identity_of_fd(child_fd.as_raw_fd())?;
                if actual != expected {
                    return Err(Error::new(
                        ErrorKind::PermissionDenied,
                        "scratch directory identity changed before cleanup",
                    ));
                }
            }
            unix_empty_dir_fd(&child_fd)?;
            if let Some(expected) = expected_child_id {
                let check_fd = unsafe {
                    libc::openat(
                        self.dir_fd.as_raw_fd(),
                        c_name.as_ptr(),
                        libc::O_RDONLY | libc::O_DIRECTORY | libc::O_NOFOLLOW | libc::O_CLOEXEC,
                    )
                };
                if check_fd >= 0 {
                    let check_owned = unsafe { OwnedFd::from_raw_fd(check_fd) };
                    if unix_identity_of_fd(check_owned.as_raw_fd())? != expected {
                        return Err(Error::new(
                            ErrorKind::PermissionDenied,
                            "scratch directory identity changed before removal",
                        ));
                    }
                }
            }
            let rmdir_rc = unsafe {
                libc::unlinkat(self.dir_fd.as_raw_fd(), c_name.as_ptr(), libc::AT_REMOVEDIR)
            };
            drop(child_fd);
            if rmdir_rc != 0 {
                let err = Error::last_os_error();
                if err.kind() != ErrorKind::NotFound {
                    return Err(err);
                }
            }
            Ok(())
        }
        #[cfg(windows)]
        {
            win::remove_relative_dir_tree(&self.dir_handle, child_name, expected_child_id)
        }
        #[cfg(all(not(any(target_os = "macos", target_os = "linux")), not(windows)))]
        {
            let _ = expected_child_id;
            match fs::remove_dir_all(self.path.join(child_name)) {
                Err(err) if err.kind() != ErrorKind::NotFound => Err(err),
                _ => Ok(()),
            }
        }
    }

    /// Remove direct children that are not kept, using this directory for both listing and
    /// removal. Open the directory with `open_existing_for_sweep`. Descendants are opened
    /// without following links.
    pub fn sweep_children(&self, keep: &dyn Fn(&std::ffi::OsStr) -> bool) -> io::Result<()> {
        #[cfg(any(target_os = "macos", target_os = "linux"))]
        {
            unix_sweep_dir_fd(&self.dir_fd, keep)
        }
        #[cfg(windows)]
        {
            win::sweep_relative_dir_handle(&self.dir_handle, keep)
        }
        #[cfg(all(not(any(target_os = "macos", target_os = "linux")), not(windows)))]
        {
            for entry in fs::read_dir(&self.path)? {
                let entry = entry?;
                if !keep(&entry.file_name()) {
                    if entry.file_type()?.is_dir() {
                        fs::remove_dir_all(entry.path())?;
                    } else {
                        fs::remove_file(entry.path())?;
                    }
                }
            }
            Ok(())
        }
    }

    /// On Unix, verify that this directory is owned by the current user and inaccessible to
    /// group/others (`mode & 0o077 == 0`). On Windows, returns `Ok(())` (profile dir is user-owned).
    pub fn verify_private_owner(&self) -> io::Result<()> {
        #[cfg(any(target_os = "macos", target_os = "linux"))]
        {
            use std::os::fd::AsRawFd;
            let mut st = std::mem::MaybeUninit::<libc::stat>::zeroed();
            if unsafe { libc::fstat(self.dir_fd.as_raw_fd(), st.as_mut_ptr()) } != 0 {
                return Err(Error::last_os_error());
            }
            // SAFETY: `fstat` succeeded.
            let st = unsafe { st.assume_init() };
            let euid = unsafe { libc::geteuid() };
            if st.st_uid != euid || (st.st_mode & 0o077) != 0 {
                return Err(Error::new(
                    ErrorKind::PermissionDenied,
                    "directory is not private to this user",
                ));
            }
            Ok(())
        }
        #[cfg(not(any(target_os = "macos", target_os = "linux")))]
        {
            Ok(())
        }
    }
}

/// Recursively unlink every entry inside `dir_fd` using strictly `openat(O_NOFOLLOW)` +
/// `unlinkat`, duplicating `dir_fd` for `fdopendir` so the caller keeps the directory pinned
/// open across the whole cleanup. Never traverses symlinks.
#[cfg(any(target_os = "macos", target_os = "linux"))]
fn unix_empty_dir_fd(dir_fd: &std::os::fd::OwnedFd) -> io::Result<()> {
    unix_sweep_dir_fd(dir_fd, &|_| false)
}

#[cfg(any(target_os = "macos", target_os = "linux"))]
fn unix_sweep_dir_fd(
    dir_fd: &std::os::fd::OwnedFd,
    keep: &dyn Fn(&std::ffi::OsStr) -> bool,
) -> io::Result<()> {
    use std::ffi::{CStr, OsStr};
    use std::os::fd::{AsRawFd, FromRawFd, OwnedFd};

    struct DirGuard(*mut libc::DIR);
    impl Drop for DirGuard {
        fn drop(&mut self) {
            if !self.0.is_null() {
                unsafe {
                    libc::closedir(self.0);
                }
            }
        }
    }

    use std::os::unix::ffi::OsStrExt;

    let raw_fd = unsafe {
        libc::openat(
            dir_fd.as_raw_fd(),
            c".".as_ptr(),
            libc::O_RDONLY | libc::O_DIRECTORY | libc::O_CLOEXEC,
        )
    };
    if raw_fd < 0 {
        return Err(Error::last_os_error());
    }
    let dirp = unsafe { libc::fdopendir(raw_fd) };
    if dirp.is_null() {
        let err = Error::last_os_error();
        unsafe {
            libc::close(raw_fd);
        }
        return Err(err);
    }
    let guard = DirGuard(dirp);
    let mut names: Vec<std::ffi::CString> = Vec::new();
    loop {
        let entry = unsafe { libc::readdir(guard.0) };
        if entry.is_null() {
            break;
        }
        let c_name = unsafe { CStr::from_ptr((*entry).d_name.as_ptr()) };
        if c_name.to_bytes() == b"."
            || c_name.to_bytes() == b".."
            || keep(OsStr::from_bytes(c_name.to_bytes()))
        {
            continue;
        }
        names.push(c_name.to_owned());
    }
    let fd = unsafe { libc::dirfd(guard.0) };
    for name in names {
        let mut st = std::mem::MaybeUninit::<libc::stat>::zeroed();
        if unsafe {
            libc::fstatat(
                fd,
                name.as_ptr(),
                st.as_mut_ptr(),
                libc::AT_SYMLINK_NOFOLLOW,
            )
        } != 0
        {
            let err = Error::last_os_error();
            if err.kind() == ErrorKind::NotFound {
                continue;
            }
            return Err(err);
        }
        let st = unsafe { st.assume_init() };
        if (st.st_mode & libc::S_IFMT) == libc::S_IFDIR {
            let sub_fd = unsafe {
                libc::openat(
                    fd,
                    name.as_ptr(),
                    libc::O_RDONLY | libc::O_DIRECTORY | libc::O_NOFOLLOW | libc::O_CLOEXEC,
                )
            };
            if sub_fd < 0 {
                let err = Error::last_os_error();
                if err.kind() == ErrorKind::NotFound {
                    continue;
                }
                return Err(err);
            }
            let sub_owned = unsafe { OwnedFd::from_raw_fd(sub_fd) };
            unix_empty_dir_fd(&sub_owned)?;
            let rmdir_rc = unsafe { libc::unlinkat(fd, name.as_ptr(), libc::AT_REMOVEDIR) };
            drop(sub_owned);
            if rmdir_rc != 0 {
                let err = Error::last_os_error();
                if err.kind() != ErrorKind::NotFound {
                    return Err(err);
                }
            }
        } else if unsafe { libc::unlinkat(fd, name.as_ptr(), 0) } != 0 {
            let err = Error::last_os_error();
            if err.kind() != ErrorKind::NotFound {
                return Err(err);
            }
        }
    }
    let _ = guard.0;
    let _ = fd;
    Ok(())
}

/// Stable filesystem identity of an already-open regular file.
pub fn file_identity_of_file(file: &File) -> io::Result<FileIdentity> {
    #[cfg(any(target_os = "macos", target_os = "linux"))]
    {
        use std::os::unix::fs::MetadataExt;
        let meta = file.metadata()?;
        Ok(FileIdentity {
            dev: meta.dev(),
            ino: meta.ino(),
        })
    }
    #[cfg(windows)]
    {
        win::windows_identity_of_handle(file)
    }
    #[cfg(all(not(any(target_os = "macos", target_os = "linux")), not(windows)))]
    {
        let _ = file;
        Ok(FileIdentity {})
    }
}

/// Verify an already-open regular file still has `nlink == 1` (not hard-linked elsewhere).
pub fn verify_open_file_single_link(file: &File) -> io::Result<()> {
    #[cfg(any(target_os = "macos", target_os = "linux"))]
    {
        use std::os::unix::fs::MetadataExt;
        let meta = file.metadata()?;
        if !meta.file_type().is_file() || meta.nlink() != 1 {
            return Err(Error::new(
                ErrorKind::PermissionDenied,
                "open file is no longer a plain single-link regular file",
            ));
        }
        Ok(())
    }
    #[cfg(windows)]
    {
        win::windows_verify_plain_file(file).map(|_| ())
    }
    #[cfg(all(not(any(target_os = "macos", target_os = "linux")), not(windows)))]
    {
        let _ = file;
        Ok(())
    }
}

/// Open an existing regular file at `path` (refusing non-local volumes and symlinks) and return
/// its `FileIdentity`.
pub fn regular_file_identity(path: &Path) -> io::Result<FileIdentity> {
    if !grants::is_local_volume(path) {
        return Err(Error::new(
            ErrorKind::InvalidInput,
            "file is not on a local volume",
        ));
    }
    let file = crate::regular_file::open(path)?;
    file_identity_of_file(&file)
}

/// A backslash separates path parts only on Windows; on Linux and macOS it is an ordinary
/// character a file name may hold (A2-03), so only Windows refuses it here.
fn check_single_component(name: &str) -> io::Result<()> {
    if name.is_empty()
        || name == "."
        || name == ".."
        || name.contains('\0')
        || name.contains('/')
        || (cfg!(windows) && name.contains('\\'))
    {
        return Err(Error::new(
            ErrorKind::InvalidInput,
            "name must be a single path component",
        ));
    }
    Ok(())
}

/// On macOS, `/var`, `/tmp`, and `/etc` are SIP-protected immutable root symlinks pointing to
/// `/private/var`, `/private/tmp`, and `/private/etc`. Mapping only those top-level aliases lets
/// the rest of the walk enforce strict `O_NOFOLLOW` on every single component.
fn normalize_os_root_alias(path: &Path) -> PathBuf {
    #[cfg(target_os = "macos")]
    {
        for (alias, real) in [
            ("/var", "/private/var"),
            ("/tmp", "/private/tmp"),
            ("/etc", "/private/etc"),
        ] {
            if let Ok(rest) = path.strip_prefix(alias) {
                return if rest.as_os_str().is_empty() {
                    PathBuf::from(real)
                } else {
                    Path::new(real).join(rest)
                };
            }
        }
    }
    path.to_path_buf()
}

#[cfg(any(target_os = "macos", target_os = "linux"))]
fn unix_identity_of_fd(fd: libc::c_int) -> io::Result<FileIdentity> {
    let mut st = std::mem::MaybeUninit::<libc::stat>::zeroed();
    if unsafe { libc::fstat(fd, st.as_mut_ptr()) } != 0 {
        return Err(Error::last_os_error());
    }
    // SAFETY: `fstat` succeeded.
    let st = unsafe { st.assume_init() };
    #[allow(clippy::unnecessary_cast)]
    Ok(FileIdentity {
        dev: st.st_dev as u64,
        ino: st.st_ino as u64,
    })
}

fn walk_dir(
    raw_path: &Path,
    create_missing: bool,
    mode: u32,
    _list_final: bool,
) -> io::Result<VerifiedDirHandle> {
    if !raw_path.is_absolute() || !grants::is_local_volume(raw_path) {
        return Err(Error::new(
            ErrorKind::InvalidInput,
            "directory path must be an absolute local path",
        ));
    }
    for component in raw_path.components() {
        if matches!(component, Component::ParentDir) {
            return Err(Error::new(
                ErrorKind::InvalidInput,
                "directory path may not contain parent traversal",
            ));
        }
    }
    let path = normalize_os_root_alias(raw_path);

    #[cfg(any(target_os = "macos", target_os = "linux"))]
    {
        use std::ffi::CString;
        use std::os::fd::{AsRawFd, FromRawFd, OwnedFd};
        let root_c = CString::new("/").unwrap();
        let root_fd = unsafe {
            libc::open(
                root_c.as_ptr(),
                libc::O_RDONLY | libc::O_DIRECTORY | libc::O_NOFOLLOW | libc::O_CLOEXEC,
            )
        };
        if root_fd < 0 {
            return Err(Error::last_os_error());
        }
        let mut cur_fd = unsafe { OwnedFd::from_raw_fd(root_fd) };
        let mut built = PathBuf::from("/");

        for component in path.components() {
            match component {
                Component::RootDir | Component::CurDir => continue,
                Component::ParentDir | Component::Prefix(_) => {
                    return Err(Error::new(
                        ErrorKind::InvalidInput,
                        "invalid directory component",
                    ));
                }
                Component::Normal(part) => {
                    let Some(part_str) = part.to_str() else {
                        return Err(Error::new(
                            ErrorKind::InvalidInput,
                            "non-UTF-8 directory component",
                        ));
                    };
                    let c_part = CString::new(part_str)
                        .map_err(|_| Error::new(ErrorKind::InvalidInput, "NUL in path"))?;
                    let mut next = unsafe {
                        libc::openat(
                            cur_fd.as_raw_fd(),
                            c_part.as_ptr(),
                            libc::O_RDONLY | libc::O_DIRECTORY | libc::O_NOFOLLOW | libc::O_CLOEXEC,
                        )
                    };
                    if next < 0 {
                        let err = Error::last_os_error();
                        if create_missing && err.kind() == ErrorKind::NotFound {
                            let mk = unsafe {
                                libc::mkdirat(
                                    cur_fd.as_raw_fd(),
                                    c_part.as_ptr(),
                                    mode as libc::mode_t,
                                )
                            };
                            if mk != 0 {
                                let mk_err = Error::last_os_error();
                                if mk_err.kind() != ErrorKind::AlreadyExists {
                                    return Err(mk_err);
                                }
                            }
                            next = unsafe {
                                libc::openat(
                                    cur_fd.as_raw_fd(),
                                    c_part.as_ptr(),
                                    libc::O_RDONLY
                                        | libc::O_DIRECTORY
                                        | libc::O_NOFOLLOW
                                        | libc::O_CLOEXEC,
                                )
                            };
                            if next < 0 {
                                return Err(Error::last_os_error());
                            }
                        } else {
                            return Err(err);
                        }
                    }
                    cur_fd = unsafe { OwnedFd::from_raw_fd(next) };
                    built.push(part);
                }
            }
        }
        let identity = unix_identity_of_fd(cur_fd.as_raw_fd())?;
        Ok(VerifiedDirHandle {
            dir_fd: cur_fd,
            path: built,
            identity,
        })
    }

    #[cfg(windows)]
    {
        let _ = mode;
        win::windows_walk_dir(&path, create_missing, _list_final)
    }

    #[cfg(all(not(any(target_os = "macos", target_os = "linux")), not(windows)))]
    {
        let _ = mode;
        if create_missing {
            fs::create_dir_all(&path)?;
        }
        if !path.is_dir() {
            return Err(Error::new(ErrorKind::NotFound, "not a directory"));
        }
        Ok(VerifiedDirHandle {
            path,
            identity: FileIdentity {},
        })
    }
}

#[cfg(any(windows, test))]
const WIN32_ERROR_INVALID_FUNCTION: i32 = 1;
#[cfg(any(windows, test))]
const WIN32_ERROR_ACCESS_DENIED: i32 = 5;
#[cfg(any(windows, test))]
const WIN32_ERROR_SHARING_VIOLATION: i32 = 32;
#[cfg(any(windows, test))]
const WIN32_ERROR_LOCK_VIOLATION: i32 = 33;
#[cfg(any(windows, test))]
const WIN32_ERROR_NOT_SUPPORTED: i32 = 50;
#[cfg(any(windows, test))]
const WIN32_ERROR_INVALID_PARAMETER: i32 = 87;
#[cfg(any(windows, test))]
const WIN32_ERROR_DIR_NOT_EMPTY: i32 = 145;

#[cfg(any(windows, test))]
const WINDOWS_CLEANUP_RETRY_DELAYS_MS: [u64; 5] = [15, 30, 60, 100, 150];

#[cfg(any(windows, test))]
fn is_transient_windows_cleanup_error(err: &Error) -> bool {
    matches!(
        err.raw_os_error(),
        Some(
            WIN32_ERROR_ACCESS_DENIED
                | WIN32_ERROR_SHARING_VIOLATION
                | WIN32_ERROR_LOCK_VIOLATION
                | WIN32_ERROR_DIR_NOT_EMPTY
        )
    )
}

#[cfg(any(windows, test))]
fn should_fallback_to_classic_disposition(err: &Error) -> bool {
    matches!(
        err.raw_os_error(),
        Some(
            WIN32_ERROR_INVALID_FUNCTION
                | WIN32_ERROR_NOT_SUPPORTED
                | WIN32_ERROR_INVALID_PARAMETER
        )
    )
}

#[cfg(any(windows, test))]
fn retry_transient_cleanup_with_sleep<T, F, S>(
    delays_ms: &[u64],
    mut op: F,
    mut sleep: S,
) -> io::Result<T>
where
    F: FnMut() -> io::Result<T>,
    S: FnMut(std::time::Duration),
{
    let mut attempt = 0usize;
    loop {
        match op() {
            Ok(value) => return Ok(value),
            Err(err) if attempt < delays_ms.len() && is_transient_windows_cleanup_error(&err) => {
                sleep(std::time::Duration::from_millis(delays_ms[attempt]));
                attempt += 1;
            }
            Err(err) => return Err(err),
        }
    }
}

#[cfg(windows)]
fn retry_transient_cleanup<T, F>(op: F) -> io::Result<T>
where
    F: FnMut() -> io::Result<T>,
{
    retry_transient_cleanup_with_sleep(&WINDOWS_CLEANUP_RETRY_DELAYS_MS, op, std::thread::sleep)
}

#[cfg(windows)]
mod win {
    use super::*;
    use std::ffi::OsStr;
    use std::os::windows::{
        ffi::OsStrExt,
        fs::OpenOptionsExt,
        io::{AsRawHandle, FromRawHandle, RawHandle},
    };

    const FILE_ATTRIBUTE_READONLY: u32 = 0x1;
    const FILE_ATTRIBUTE_DIRECTORY: u32 = 0x10;
    const FILE_ATTRIBUTE_NORMAL: u32 = 0x80;
    const FILE_ATTRIBUTE_REPARSE_POINT: u32 = 0x400;
    const FILE_FLAG_BACKUP_SEMANTICS: u32 = 0x0200_0000;
    const FILE_FLAG_OPEN_REPARSE_POINT: u32 = 0x0020_0000;
    const OBJ_CASE_INSENSITIVE: u32 = 0x0000_0040;
    const DELETE: u32 = 0x0001_0000;
    const SYNCHRONIZE: u32 = 0x0010_0000;
    const FILE_LIST_DIRECTORY: u32 = 0x0000_0001;
    const FILE_TRAVERSE: u32 = 0x0000_0020;
    const FILE_READ_ATTRIBUTES: u32 = 0x0000_0080;
    const FILE_WRITE_ATTRIBUTES: u32 = 0x0000_0100;
    const FILE_GENERIC_READ: u32 = 0x0012_0089;
    const FILE_GENERIC_WRITE: u32 = 0x0012_0116;
    const FILE_SHARE_READ: u32 = 0x1;
    const FILE_SHARE_WRITE: u32 = 0x2;
    const FILE_SHARE_DELETE: u32 = 0x4;
    const FILE_OPEN: u32 = 0x0000_0001;
    const FILE_CREATE: u32 = 0x0000_0002;
    const FILE_OPEN_IF: u32 = 0x0000_0003;
    const FILE_DIRECTORY_FILE: u32 = 0x0000_0001;
    const FILE_SYNCHRONOUS_IO_NONALERT: u32 = 0x0000_0020;
    const FILE_NON_DIRECTORY_FILE: u32 = 0x0000_0040;
    const FILE_OPEN_REPARSE_POINT_OPT: u32 = 0x0020_0000;
    const FILE_BASIC_INFO: i32 = 0;
    const FILE_DISPOSITION_INFO: i32 = 4;
    const FILE_DISPOSITION_INFO_EX: i32 = 21;
    const FILE_DISPOSITION_FLAG_DELETE: u32 = 0x0000_0001;
    const FILE_DISPOSITION_FLAG_POSIX_SEMANTICS: u32 = 0x0000_0002;
    const FILE_RENAME_INFORMATION: u32 = 10;
    const FILE_NAMES_INFORMATION: u32 = 12;
    const STATUS_ACCESS_DENIED: i32 = 0xC000_0022_u32 as i32;
    const STATUS_OBJECT_NAME_NOT_FOUND: i32 = -1_073_741_772;
    const STATUS_OBJECT_NAME_COLLISION: i32 = -1_073_741_771;
    const STATUS_SHARING_VIOLATION: i32 = 0xC000_0043_u32 as i32;
    const STATUS_FILE_LOCK_CONFLICT: i32 = 0xC000_0054_u32 as i32;
    const STATUS_LOCK_NOT_GRANTED: i32 = 0xC000_0055_u32 as i32;
    const STATUS_DELETE_PENDING: i32 = 0xC000_0056_u32 as i32;
    const STATUS_DIRECTORY_NOT_EMPTY: i32 = 0xC000_0101_u32 as i32;
    const STATUS_CANNOT_DELETE: i32 = 0xC000_0121_u32 as i32;
    const STATUS_NO_MORE_FILES: i32 = -2_147_483_642;

    #[repr(C)]
    pub(super) struct FileBasicInfo {
        creation_time: i64,
        last_access_time: i64,
        last_write_time: i64,
        change_time: i64,
        file_attributes: u32,
        _padding: u32,
    }

    #[repr(C)]
    pub(super) struct FileDispositionInfoEx {
        flags: u32,
    }

    #[repr(C)]
    struct Filetime {
        dw_low_date_time: u32,
        dw_high_date_time: u32,
    }

    #[repr(C)]
    struct ByHandleFileInformation {
        dw_file_attributes: u32,
        ft_creation_time: Filetime,
        ft_last_access_time: Filetime,
        ft_last_write_time: Filetime,
        dw_volume_serial_number: u32,
        n_file_size_high: u32,
        n_file_size_low: u32,
        n_number_of_links: u32,
        n_file_index_high: u32,
        n_file_index_low: u32,
    }

    #[repr(C)]
    struct UnicodeString {
        length: u16,
        maximum_length: u16,
        buffer: *mut u16,
    }

    #[repr(C)]
    struct ObjectAttributes {
        length: u32,
        root_directory: *mut core::ffi::c_void,
        object_name: *mut UnicodeString,
        attributes: u32,
        security_descriptor: *mut core::ffi::c_void,
        security_quality_of_service: *mut core::ffi::c_void,
    }

    #[repr(C)]
    struct IoStatusBlock {
        status_or_ptr: usize,
        information: usize,
    }

    #[repr(C)]
    pub(super) struct FileRenameInfoHeader {
        replace_if_exists: u8,
        root_directory: *mut core::ffi::c_void,
        file_name_length: u32,
        pub(super) file_name: [u16; 1],
    }

    #[repr(C)]
    pub(super) struct FileNamesInfoHeader {
        next_entry_offset: u32,
        file_index: u32,
        file_name_length: u32,
    }

    #[link(name = "kernel32")]
    extern "system" {
        fn GetFileInformationByHandle(
            h_file: *mut core::ffi::c_void,
            lp_file_information: *mut ByHandleFileInformation,
        ) -> i32;
        fn SetFileInformationByHandle(
            h_file: *mut core::ffi::c_void,
            file_information_class: i32,
            lp_file_information: *const core::ffi::c_void,
            dw_buffer_size: u32,
        ) -> i32;
        fn GetFinalPathNameByHandleW(
            h_file: *mut core::ffi::c_void,
            lpsz_file_path: *mut u16,
            cch_file_path: u32,
            dw_flags: u32,
        ) -> u32;
        fn ReOpenFile(
            h_original_file: *mut core::ffi::c_void,
            dw_desired_access: u32,
            dw_share_mode: u32,
            dw_flags_and_attributes: u32,
        ) -> *mut core::ffi::c_void;
    }

    #[link(name = "ntdll")]
    extern "system" {
        fn NtCreateFile(
            file_handle: *mut *mut core::ffi::c_void,
            desired_access: u32,
            object_attributes: *mut ObjectAttributes,
            io_status_block: *mut IoStatusBlock,
            allocation_size: *mut i64,
            file_attributes: u32,
            share_access: u32,
            create_disposition: u32,
            create_options: u32,
            ea_buffer: *mut core::ffi::c_void,
            ea_length: u32,
        ) -> i32;
        fn NtSetInformationFile(
            file_handle: *mut core::ffi::c_void,
            io_status_block: *mut IoStatusBlock,
            file_information: *mut core::ffi::c_void,
            length: u32,
            file_information_class: u32,
        ) -> i32;
        fn NtQueryDirectoryFile(
            file_handle: *mut core::ffi::c_void,
            event: *mut core::ffi::c_void,
            apc_routine: *mut core::ffi::c_void,
            apc_context: *mut core::ffi::c_void,
            io_status_block: *mut IoStatusBlock,
            file_information: *mut core::ffi::c_void,
            length: u32,
            file_information_class: u32,
            return_single_entry: u8,
            file_name: *mut UnicodeString,
            restart_scan: u8,
        ) -> i32;
    }

    fn ntstatus_to_io_error(status: i32, context: &str) -> Error {
        match status {
            STATUS_OBJECT_NAME_NOT_FOUND => Error::new(ErrorKind::NotFound, context),
            STATUS_OBJECT_NAME_COLLISION => Error::new(ErrorKind::AlreadyExists, context),
            STATUS_ACCESS_DENIED | STATUS_CANNOT_DELETE | STATUS_DELETE_PENDING => {
                Error::from_raw_os_error(WIN32_ERROR_ACCESS_DENIED)
            }
            STATUS_SHARING_VIOLATION => Error::from_raw_os_error(WIN32_ERROR_SHARING_VIOLATION),
            STATUS_FILE_LOCK_CONFLICT | STATUS_LOCK_NOT_GRANTED => {
                Error::from_raw_os_error(WIN32_ERROR_LOCK_VIOLATION)
            }
            STATUS_DIRECTORY_NOT_EMPTY => Error::from_raw_os_error(WIN32_ERROR_DIR_NOT_EMPTY),
            other => Error::other(format!("{context} (NTSTATUS 0x{:08x})", other as u32)),
        }
    }

    fn info_of(file: &File) -> io::Result<ByHandleFileInformation> {
        let mut info = std::mem::MaybeUninit::<ByHandleFileInformation>::zeroed();
        // SAFETY: `file` is an open Win32 handle and `info` is valid writable memory.
        if unsafe { GetFileInformationByHandle(file.as_raw_handle(), info.as_mut_ptr()) } == 0 {
            return Err(Error::last_os_error());
        }
        // SAFETY: `GetFileInformationByHandle` succeeded.
        Ok(unsafe { info.assume_init() })
    }

    fn to_identity(info: &ByHandleFileInformation) -> FileIdentity {
        FileIdentity {
            volume_serial: info.dw_volume_serial_number,
            file_index: ((info.n_file_index_high as u64) << 32) | (info.n_file_index_low as u64),
        }
    }

    pub(super) fn windows_identity_of_handle(file: &File) -> io::Result<FileIdentity> {
        Ok(to_identity(&info_of(file)?))
    }

    pub(super) fn windows_verify_plain_file(file: &File) -> io::Result<FileIdentity> {
        verify_regular_file(file, true)
    }

    fn verify_regular_file(file: &File, single_link: bool) -> io::Result<FileIdentity> {
        let info = info_of(file)?;
        if (info.dw_file_attributes & FILE_ATTRIBUTE_REPARSE_POINT) != 0
            || (info.dw_file_attributes & FILE_ATTRIBUTE_DIRECTORY) != 0
        {
            return Err(Error::new(
                ErrorKind::InvalidInput,
                "entry is a reparse point or directory",
            ));
        }
        if single_link && info.n_number_of_links != 1 {
            return Err(Error::new(
                ErrorKind::InvalidInput,
                "file has multiple hard links",
            ));
        }
        Ok(to_identity(&info))
    }

    fn verify_dir_handle(dir: &File) -> io::Result<FileIdentity> {
        let info = info_of(dir)?;
        if (info.dw_file_attributes & FILE_ATTRIBUTE_REPARSE_POINT) != 0
            || (info.dw_file_attributes & FILE_ATTRIBUTE_DIRECTORY) == 0
        {
            return Err(Error::new(
                ErrorKind::PermissionDenied,
                "directory component is a reparse point or not a directory",
            ));
        }
        Ok(to_identity(&info))
    }

    fn open_root_no_reparse(path: &Path) -> io::Result<(File, FileIdentity)> {
        let file = fs::OpenOptions::new()
            .read(true)
            .custom_flags(FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT)
            .open(path)?;
        let id = verify_dir_handle(&file)?;
        Ok((file, id))
    }

    #[allow(clippy::too_many_arguments)]
    fn nt_create_relative_wide(
        parent_handle: &File,
        wide_name: &[u16],
        desired_access: u32,
        file_attributes: u32,
        share_access: u32,
        disposition: u32,
        create_options: u32,
    ) -> Result<File, i32> {
        if wide_name.is_empty() || wide_name.contains(&0) {
            return Err(-1);
        }
        let byte_len = u16::try_from(wide_name.len() * 2).map_err(|_| -1)?;
        let mut wide = wide_name.to_vec();
        let mut uname = UnicodeString {
            length: byte_len,
            maximum_length: byte_len,
            buffer: wide.as_mut_ptr(),
        };
        let mut obj_attr = ObjectAttributes {
            length: std::mem::size_of::<ObjectAttributes>() as u32,
            root_directory: parent_handle.as_raw_handle(),
            object_name: &mut uname,
            attributes: OBJ_CASE_INSENSITIVE,
            security_descriptor: std::ptr::null_mut(),
            security_quality_of_service: std::ptr::null_mut(),
        };
        let mut io_status = IoStatusBlock {
            status_or_ptr: 0,
            information: 0,
        };
        let mut out_handle: *mut core::ffi::c_void = std::ptr::null_mut();
        let status = unsafe {
            NtCreateFile(
                &mut out_handle,
                desired_access,
                &mut obj_attr,
                &mut io_status,
                std::ptr::null_mut(),
                file_attributes,
                share_access,
                disposition,
                create_options,
                std::ptr::null_mut(),
                0,
            )
        };
        if status < 0 {
            return Err(status);
        }
        Ok(unsafe { File::from_raw_handle(out_handle as RawHandle) })
    }

    fn nt_open_relative_dir_wide(
        parent: &File,
        wide: &[u16],
        desired_access: u32,
        disposition: u32,
    ) -> Result<File, i32> {
        nt_create_relative_wide(
            parent,
            wide,
            desired_access,
            FILE_ATTRIBUTE_DIRECTORY,
            FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
            disposition,
            FILE_DIRECTORY_FILE | FILE_OPEN_REPARSE_POINT_OPT | FILE_SYNCHRONOUS_IO_NONALERT,
        )
    }

    fn set_delete_on_close(file: &File) -> io::Result<()> {
        // Prefer POSIX delete semantics so entries leave the directory namespace immediately
        // on handle close even while AV or cloud-sync filters still hold a scan handle.
        let info = FileDispositionInfoEx {
            flags: FILE_DISPOSITION_FLAG_DELETE | FILE_DISPOSITION_FLAG_POSIX_SEMANTICS,
        };
        if unsafe {
            SetFileInformationByHandle(
                file.as_raw_handle(),
                FILE_DISPOSITION_INFO_EX,
                (&info as *const FileDispositionInfoEx).cast(),
                std::mem::size_of::<FileDispositionInfoEx>() as u32,
            )
        } != 0
        {
            return Ok(());
        }
        let err = Error::last_os_error();
        if !should_fallback_to_classic_disposition(&err) {
            return Err(err);
        }
        let delete_flag: u8 = 1;
        if unsafe {
            SetFileInformationByHandle(
                file.as_raw_handle(),
                FILE_DISPOSITION_INFO,
                (&delete_flag as *const u8).cast(),
                1,
            )
        } == 0
        {
            return Err(Error::last_os_error());
        }
        Ok(())
    }

    fn clear_readonly_on_writable_handle(handle: &File, current_attrs: u32) -> io::Result<()> {
        let cleared = current_attrs & !FILE_ATTRIBUTE_READONLY;
        let basic = FileBasicInfo {
            creation_time: 0,
            last_access_time: 0,
            last_write_time: 0,
            change_time: 0,
            // Zero tells `FileBasicInfo` to leave attributes untouched; pass
            // `FILE_ATTRIBUTE_NORMAL` when clearing the last set attribute bit.
            file_attributes: if cleared == 0 {
                FILE_ATTRIBUTE_NORMAL
            } else {
                cleared
            },
            _padding: 0,
        };
        if unsafe {
            SetFileInformationByHandle(
                handle.as_raw_handle(),
                FILE_BASIC_INFO,
                (&basic as *const FileBasicInfo).cast(),
                std::mem::size_of::<FileBasicInfo>() as u32,
            )
        } == 0
        {
            return Err(Error::last_os_error());
        }
        Ok(())
    }

    fn clear_readonly_on_handle(file: &File, is_dir: bool) -> io::Result<bool> {
        let info = info_of(file)?;
        if (info.dw_file_attributes & FILE_ATTRIBUTE_READONLY) == 0
            || (info.dw_file_attributes & FILE_ATTRIBUTE_REPARSE_POINT) != 0
        {
            return Ok(false);
        }
        let flags = if is_dir {
            FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT
        } else {
            FILE_FLAG_OPEN_REPARSE_POINT
        };
        let writable = reopen_handle(file, FILE_WRITE_ATTRIBUTES, flags)?;
        clear_readonly_on_writable_handle(&writable, info.dw_file_attributes)?;
        Ok(true)
    }

    fn try_clear_readonly_relative(
        parent: &File,
        wide: &[u16],
        is_dir: bool,
        expected_id: Option<FileIdentity>,
    ) -> io::Result<bool> {
        let create_options = if is_dir {
            FILE_DIRECTORY_FILE | FILE_OPEN_REPARSE_POINT_OPT | FILE_SYNCHRONOUS_IO_NONALERT
        } else {
            FILE_OPEN_REPARSE_POINT_OPT | FILE_SYNCHRONOUS_IO_NONALERT
        };
        let handle = match nt_create_relative_wide(
            parent,
            wide,
            FILE_READ_ATTRIBUTES | FILE_WRITE_ATTRIBUTES | SYNCHRONIZE,
            if is_dir {
                FILE_ATTRIBUTE_DIRECTORY
            } else {
                FILE_ATTRIBUTE_NORMAL
            },
            FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
            FILE_OPEN,
            create_options,
        ) {
            Ok(h) => h,
            Err(_) => return Ok(false),
        };
        if let Some(expected) = expected_id {
            let actual = verify_dir_handle(&handle)?;
            if actual != expected {
                return Err(Error::new(
                    ErrorKind::PermissionDenied,
                    "scratch directory identity changed before cleanup",
                ));
            }
        }
        let info = info_of(&handle)?;
        if (info.dw_file_attributes & FILE_ATTRIBUTE_READONLY) == 0
            || (info.dw_file_attributes & FILE_ATTRIBUTE_REPARSE_POINT) != 0
        {
            return Ok(false);
        }
        clear_readonly_on_writable_handle(&handle, info.dw_file_attributes)?;
        Ok(true)
    }

    fn set_delete_on_close_clearing_readonly(file: &File, is_dir: bool) -> io::Result<()> {
        match set_delete_on_close(file) {
            Ok(()) => Ok(()),
            Err(err) if err.raw_os_error() == Some(WIN32_ERROR_ACCESS_DENIED) => {
                if clear_readonly_on_handle(file, is_dir).unwrap_or(false) {
                    set_delete_on_close(file)
                } else {
                    Err(err)
                }
            }
            Err(err) => Err(err),
        }
    }

    fn run_cleanup_op<T, F>(retry: bool, mut op: F) -> io::Result<T>
    where
        F: FnMut() -> io::Result<T>,
    {
        if retry {
            retry_transient_cleanup(op)
        } else {
            op()
        }
    }

    fn delete_dir_after_sweep<R>(dir: &File, mut resweep: R) -> io::Result<()>
    where
        R: FnMut(),
    {
        let mut need_resweep = false;
        retry_transient_cleanup(|| {
            if need_resweep {
                resweep();
            }
            match set_delete_on_close_clearing_readonly(dir, true) {
                Ok(()) => Ok(()),
                Err(err) => {
                    need_resweep = err.raw_os_error() == Some(WIN32_ERROR_DIR_NOT_EMPTY);
                    Err(err)
                }
            }
        })
    }

    fn reopen_handle(file: &File, access: u32, flags: u32) -> io::Result<File> {
        let reopened = unsafe {
            ReOpenFile(
                file.as_raw_handle(),
                access,
                FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
                flags,
            )
        };
        if reopened.is_null() || reopened == (-1isize as *mut core::ffi::c_void) {
            return Err(Error::last_os_error());
        }
        Ok(unsafe { File::from_raw_handle(reopened as RawHandle) })
    }

    pub(super) fn delete_open_handle(file: &File) -> io::Result<()> {
        retry_transient_cleanup(|| {
            let reopened = reopen_handle(file, DELETE, 0)?;
            set_delete_on_close_clearing_readonly(&reopened, false)
        })
    }

    pub(super) fn rename_open_file(parent: &File, file: &File, name: &str) -> io::Result<()> {
        rename_relative_no_replace(&reopen_handle(file, DELETE, 0)?, parent, name)
    }

    pub(super) fn final_path_of_handle(file: &File) -> io::Result<PathBuf> {
        use std::os::windows::ffi::OsStringExt;
        let mut buf = vec![0u16; 260];
        loop {
            let len = unsafe {
                GetFinalPathNameByHandleW(
                    file.as_raw_handle(),
                    buf.as_mut_ptr(),
                    buf.len() as u32,
                    0,
                )
            };
            if len == 0 {
                return Err(Error::last_os_error());
            }
            if (len as usize) >= buf.len() {
                buf.resize(len as usize + 1, 0);
                continue;
            }
            return Ok(PathBuf::from(OsString::from_wide(&buf[..len as usize])));
        }
    }

    pub(super) fn open_or_create_relative_descendants(
        base: VerifiedDirHandle,
        components: &[OsString],
    ) -> io::Result<VerifiedDirHandle> {
        let mut cur_handle = base.dir_handle;
        let mut built = base.path;
        let mut identity = base.identity;
        let access = FILE_READ_ATTRIBUTES | FILE_TRAVERSE | SYNCHRONIZE;
        for part in components {
            let Some(part_str) = part.to_str() else {
                return Err(Error::new(
                    ErrorKind::InvalidInput,
                    "non-UTF-8 directory component",
                ));
            };
            check_single_component(part_str)?;
            let wide: Vec<u16> = part.encode_wide().collect();
            let child = match nt_open_relative_dir_wide(&cur_handle, &wide, access, FILE_OPEN) {
                Ok(dir) => dir,
                Err(STATUS_OBJECT_NAME_NOT_FOUND) => {
                    nt_open_relative_dir_wide(&cur_handle, &wide, access, FILE_OPEN_IF).map_err(
                        |s| {
                            ntstatus_to_io_error(s, "could not create relative directory component")
                        },
                    )?
                }
                Err(s) => {
                    return Err(ntstatus_to_io_error(
                        s,
                        "could not open relative directory component",
                    ));
                }
            };
            identity = verify_dir_handle(&child)?;
            built.push(part);
            cur_handle = child;
        }
        Ok(VerifiedDirHandle {
            dir_handle: cur_handle,
            path: built,
            identity,
        })
    }

    fn rename_relative_no_replace(
        file: &File,
        dst_dir_handle: &File,
        new_name: &str,
    ) -> io::Result<()> {
        let wide: Vec<u16> = OsStr::new(new_name).encode_wide().collect();
        let name_bytes = wide.len() * 2;
        let name_offset = std::mem::offset_of!(FileRenameInfoHeader, file_name);
        let total_len = std::cmp::max(
            std::mem::size_of::<FileRenameInfoHeader>(),
            name_offset + name_bytes,
        );
        let mut buf = vec![0u8; total_len];
        let header = FileRenameInfoHeader {
            replace_if_exists: 0,
            root_directory: dst_dir_handle.as_raw_handle(),
            file_name_length: name_bytes as u32,
            file_name: [0],
        };
        unsafe {
            std::ptr::copy_nonoverlapping(
                (&header as *const FileRenameInfoHeader).cast::<u8>(),
                buf.as_mut_ptr(),
                name_offset,
            );
            std::ptr::copy_nonoverlapping(
                wide.as_ptr().cast::<u8>(),
                buf.as_mut_ptr().add(name_offset),
                name_bytes,
            );
        }
        let mut io_status = IoStatusBlock {
            status_or_ptr: 0,
            information: 0,
        };
        let status = unsafe {
            NtSetInformationFile(
                file.as_raw_handle(),
                &mut io_status,
                buf.as_mut_ptr().cast(),
                buf.len() as u32,
                FILE_RENAME_INFORMATION,
            )
        };
        if status < 0 {
            return Err(ntstatus_to_io_error(status, "relative file rename failed"));
        }
        Ok(())
    }

    pub(super) fn create_relative_subdir(
        parent: &File,
        name: &str,
    ) -> io::Result<(File, FileIdentity)> {
        let wide: Vec<u16> = OsStr::new(name).encode_wide().collect();
        let child = nt_open_relative_dir_wide(
            parent,
            &wide,
            FILE_READ_ATTRIBUTES | FILE_TRAVERSE | SYNCHRONIZE,
            FILE_CREATE,
        )
        .map_err(|s| ntstatus_to_io_error(s, "could not create relative subdirectory"))?;
        let id = verify_dir_handle(&child)?;
        Ok((child, id))
    }

    pub(super) fn create_relative_rw_file(
        parent: &File,
        name: &str,
    ) -> io::Result<(File, FileIdentity)> {
        let wide: Vec<u16> = OsStr::new(name).encode_wide().collect();
        // Omit `DELETE` from the retained writer handle so standard Windows CRT readers (like
        // Lightroom's `io.open`, which uses `FILE_SHARE_READ | FILE_SHARE_WRITE` without
        // `FILE_SHARE_DELETE`) can read the live report without a sharing violation; error-path
        // deletion upgrades this exact open handle via `ReOpenFile(..., DELETE, ...)`.
        let file = nt_create_relative_wide(
            parent,
            &wide,
            FILE_GENERIC_READ | FILE_GENERIC_WRITE,
            FILE_ATTRIBUTE_NORMAL,
            FILE_SHARE_READ | FILE_SHARE_DELETE,
            FILE_CREATE,
            FILE_NON_DIRECTORY_FILE | FILE_OPEN_REPARSE_POINT_OPT | FILE_SYNCHRONOUS_IO_NONALERT,
        )
        .map_err(|s| ntstatus_to_io_error(s, "could not create relative file"))?;
        let id = windows_verify_plain_file(&file)?;
        Ok((file, id))
    }

    pub(super) fn stat_relative_plain_file(parent: &File, name: &str) -> io::Result<FileIdentity> {
        let wide: Vec<u16> = OsStr::new(name).encode_wide().collect();
        let file = nt_create_relative_wide(
            parent,
            &wide,
            FILE_READ_ATTRIBUTES | SYNCHRONIZE,
            FILE_ATTRIBUTE_NORMAL,
            FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
            FILE_OPEN,
            FILE_NON_DIRECTORY_FILE | FILE_OPEN_REPARSE_POINT_OPT | FILE_SYNCHRONOUS_IO_NONALERT,
        )
        .map_err(|s| ntstatus_to_io_error(s, "could not inspect relative file"))?;
        windows_verify_plain_file(&file)
    }

    pub(super) fn open_relative_plain_file_ro(
        parent: &File,
        name: &str,
        single_link: bool,
    ) -> io::Result<(File, FileIdentity, fs::Metadata)> {
        let wide: Vec<u16> = OsStr::new(name).encode_wide().collect();
        let file = nt_create_relative_wide(
            parent,
            &wide,
            FILE_GENERIC_READ,
            FILE_ATTRIBUTE_NORMAL,
            FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
            FILE_OPEN,
            FILE_NON_DIRECTORY_FILE | FILE_OPEN_REPARSE_POINT_OPT | FILE_SYNCHRONOUS_IO_NONALERT,
        )
        .map_err(|s| ntstatus_to_io_error(s, "could not open relative file"))?;
        let id = verify_regular_file(&file, single_link)?;
        let meta = file.metadata()?;
        Ok((file, id, meta))
    }

    pub(super) fn unlink_relative_file(parent: &File, name: &str) -> io::Result<()> {
        let wide: Vec<u16> = OsStr::new(name).encode_wide().collect();
        retry_transient_cleanup(|| {
            let open = || {
                nt_create_relative_wide(
                    parent,
                    &wide,
                    DELETE | FILE_READ_ATTRIBUTES | SYNCHRONIZE,
                    FILE_ATTRIBUTE_NORMAL,
                    FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
                    FILE_OPEN,
                    FILE_NON_DIRECTORY_FILE
                        | FILE_OPEN_REPARSE_POINT_OPT
                        | FILE_SYNCHRONOUS_IO_NONALERT,
                )
            };
            let file = match open() {
                Ok(file) => file,
                Err(STATUS_ACCESS_DENIED)
                    if try_clear_readonly_relative(parent, &wide, false, None)? =>
                {
                    open().map_err(|s| {
                        ntstatus_to_io_error(s, "could not open relative file for deletion")
                    })?
                }
                Err(s) => {
                    return Err(ntstatus_to_io_error(
                        s,
                        "could not open relative file for deletion",
                    ));
                }
            };
            set_delete_on_close_clearing_readonly(&file, false)
        })
    }

    pub(super) fn claim_and_consume_relative_file(
        parent: &File,
        name: &str,
        claim_name: &str,
    ) -> io::Result<(File, FileIdentity, fs::Metadata)> {
        let wide: Vec<u16> = OsStr::new(name).encode_wide().collect();
        // Open exclusively without sharing delete/write so only one consumer can rename & delete.
        let file = nt_create_relative_wide(
            parent,
            &wide,
            FILE_GENERIC_READ | DELETE | SYNCHRONIZE,
            FILE_ATTRIBUTE_NORMAL,
            0,
            FILE_OPEN,
            FILE_NON_DIRECTORY_FILE | FILE_OPEN_REPARSE_POINT_OPT | FILE_SYNCHRONOUS_IO_NONALERT,
        )
        .map_err(|s| ntstatus_to_io_error(s, "could not claim private request file"))?;
        let id = windows_verify_plain_file(&file)?;
        rename_relative_no_replace(&file, parent, claim_name)?;
        let meta = file.metadata()?;
        set_delete_on_close(&file)?;
        Ok((file, id, meta))
    }

    pub(super) fn sweep_relative_dir_handle(
        dir: &File,
        keep: &dyn Fn(&OsStr) -> bool,
    ) -> io::Result<()> {
        sweep_relative_dir_handle_inner(dir, keep, true)
    }

    fn sweep_relative_dir_handle_inner(
        dir: &File,
        keep: &dyn Fn(&OsStr) -> bool,
        retry: bool,
    ) -> io::Result<()> {
        use std::os::windows::ffi::OsStringExt;

        let mut child_names: Vec<Vec<u16>> = Vec::new();
        let mut buf = vec![0u8; 64 * 1024];
        let mut restart = 1u8;
        loop {
            let mut io_status = IoStatusBlock {
                status_or_ptr: 0,
                information: 0,
            };
            let status = unsafe {
                NtQueryDirectoryFile(
                    dir.as_raw_handle(),
                    std::ptr::null_mut(),
                    std::ptr::null_mut(),
                    std::ptr::null_mut(),
                    &mut io_status,
                    buf.as_mut_ptr().cast(),
                    buf.len() as u32,
                    FILE_NAMES_INFORMATION,
                    0,
                    std::ptr::null_mut(),
                    restart,
                )
            };
            restart = 0;
            if status == STATUS_NO_MORE_FILES {
                break;
            }
            if status < 0 {
                return Err(ntstatus_to_io_error(
                    status,
                    "could not enumerate scratch directory",
                ));
            }
            let mut offset = 0usize;
            while offset + std::mem::size_of::<FileNamesInfoHeader>() <= io_status.information {
                let hdr = unsafe {
                    std::ptr::read_unaligned(buf.as_ptr().add(offset).cast::<FileNamesInfoHeader>())
                };
                let name_start = offset + std::mem::size_of::<FileNamesInfoHeader>();
                let name_bytes = hdr.file_name_length as usize;
                if name_start + name_bytes <= io_status.information && name_bytes % 2 == 0 {
                    let count = name_bytes / 2;
                    let mut wide = Vec::with_capacity(count);
                    for idx in 0..count {
                        let lo = buf[name_start + idx * 2];
                        let hi = buf[name_start + idx * 2 + 1];
                        wide.push(u16::from_le_bytes([lo, hi]));
                    }
                    let is_dot = wide == [b'.' as u16] || wide == [b'.' as u16, b'.' as u16];
                    if !is_dot && !wide.is_empty() && !keep(&OsString::from_wide(&wide)) {
                        child_names.push(wide);
                    }
                }
                if hdr.next_entry_offset == 0 {
                    break;
                }
                offset += hdr.next_entry_offset as usize;
            }
        }
        for wide in child_names {
            // Request only `DELETE | FILE_READ_ATTRIBUTES | SYNCHRONIZE` initially so regular
            // files are not opened with `FILE_READ_DATA | FILE_EXECUTE` (which share bit values
            // with `FILE_LIST_DIRECTORY | FILE_TRAVERSE` and can trigger AV/ACL denials).
            let Some(child) = run_cleanup_op(retry, || {
                let open = || {
                    nt_create_relative_wide(
                        dir,
                        &wide,
                        DELETE | FILE_READ_ATTRIBUTES | SYNCHRONIZE,
                        FILE_ATTRIBUTE_NORMAL,
                        FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
                        FILE_OPEN,
                        FILE_OPEN_REPARSE_POINT_OPT | FILE_SYNCHRONOUS_IO_NONALERT,
                    )
                };
                match open() {
                    Ok(h) => Ok(Some(h)),
                    Err(STATUS_OBJECT_NAME_NOT_FOUND) => Ok(None),
                    Err(STATUS_ACCESS_DENIED)
                        if try_clear_readonly_relative(dir, &wide, false, None)? =>
                    {
                        match open() {
                            Ok(h) => Ok(Some(h)),
                            Err(STATUS_OBJECT_NAME_NOT_FOUND) => Ok(None),
                            Err(s) => Err(ntstatus_to_io_error(s, "could not open scratch entry")),
                        }
                    }
                    Err(s) => Err(ntstatus_to_io_error(s, "could not open scratch entry")),
                }
            })?
            else {
                continue;
            };
            let info = info_of(&child)?;
            let is_real_dir = (info.dw_file_attributes & FILE_ATTRIBUTE_DIRECTORY) != 0
                && (info.dw_file_attributes & FILE_ATTRIBUTE_REPARSE_POINT) == 0;
            if is_real_dir {
                let child_id = to_identity(&info);
                let Some(list_handle) =
                    run_cleanup_op(retry, || {
                        match nt_open_relative_dir_wide(
                            dir,
                            &wide,
                            FILE_READ_ATTRIBUTES
                                | FILE_LIST_DIRECTORY
                                | FILE_TRAVERSE
                                | SYNCHRONIZE,
                            FILE_OPEN,
                        ) {
                            Ok(h) => Ok(Some(h)),
                            Err(STATUS_OBJECT_NAME_NOT_FOUND) => Ok(None),
                            Err(s) => Err(ntstatus_to_io_error(
                                s,
                                "could not list scratch subdirectory",
                            )),
                        }
                    })?
                else {
                    continue;
                };
                if verify_dir_handle(&list_handle)? != child_id {
                    return Err(Error::new(
                        ErrorKind::PermissionDenied,
                        "scratch subdirectory identity changed before cleanup",
                    ));
                }
                sweep_relative_dir_handle_inner(&list_handle, &|_| false, retry)?;
                drop(list_handle);
                if retry {
                    delete_dir_after_sweep(&child, || {
                        if let Ok(relist) = nt_open_relative_dir_wide(
                            dir,
                            &wide,
                            FILE_READ_ATTRIBUTES
                                | FILE_LIST_DIRECTORY
                                | FILE_TRAVERSE
                                | SYNCHRONIZE,
                            FILE_OPEN,
                        ) {
                            if verify_dir_handle(&relist).ok() == Some(child_id) {
                                let _ = sweep_relative_dir_handle_inner(&relist, &|_| false, false);
                            }
                        }
                    })?;
                } else {
                    set_delete_on_close_clearing_readonly(&child, true)?;
                }
            } else {
                run_cleanup_op(retry, || {
                    set_delete_on_close_clearing_readonly(&child, false)
                })?;
            }
        }
        Ok(())
    }

    pub(super) fn remove_relative_dir_tree(
        parent: &File,
        child_name: &str,
        expected_child_id: Option<FileIdentity>,
    ) -> io::Result<()> {
        let wide: Vec<u16> = OsStr::new(child_name).encode_wide().collect();
        let Some(child) = retry_transient_cleanup(|| {
            let open = || {
                nt_open_relative_dir_wide(
                    parent,
                    &wide,
                    DELETE
                        | FILE_READ_ATTRIBUTES
                        | FILE_LIST_DIRECTORY
                        | FILE_TRAVERSE
                        | SYNCHRONIZE,
                    FILE_OPEN,
                )
            };
            match open() {
                Ok(h) => Ok(Some(h)),
                Err(STATUS_OBJECT_NAME_NOT_FOUND) => Ok(None),
                Err(STATUS_ACCESS_DENIED)
                    if try_clear_readonly_relative(parent, &wide, true, expected_child_id)? =>
                {
                    match open() {
                        Ok(h) => Ok(Some(h)),
                        Err(STATUS_OBJECT_NAME_NOT_FOUND) => Ok(None),
                        Err(s) => Err(ntstatus_to_io_error(s, "could not open scratch directory")),
                    }
                }
                Err(s) => Err(ntstatus_to_io_error(s, "could not open scratch directory")),
            }
        })?
        else {
            return Ok(());
        };
        let actual = verify_dir_handle(&child)?;
        if let Some(expected) = expected_child_id {
            if actual != expected {
                return Err(Error::new(
                    ErrorKind::PermissionDenied,
                    "scratch directory identity changed before cleanup",
                ));
            }
        }
        sweep_relative_dir_handle(&child, &|_| false)?;
        delete_dir_after_sweep(&child, || {
            let _ = sweep_relative_dir_handle_inner(&child, &|_| false, false);
        })
    }

    pub(super) fn windows_walk_dir(
        path: &Path,
        create_missing: bool,
        list_final: bool,
    ) -> io::Result<VerifiedDirHandle> {
        let mut built = PathBuf::new();
        let mut last_handle: Option<(File, FileIdentity)> = None;
        let mut components = path.components().peekable();
        while let Some(component) = components.next() {
            match component {
                Component::Prefix(prefix) => {
                    built.push(prefix.as_os_str());
                }
                Component::RootDir => {
                    built.push(Component::RootDir.as_os_str());
                    last_handle = Some(open_root_no_reparse(&built)?);
                }
                Component::CurDir => continue,
                Component::ParentDir => {
                    return Err(Error::new(
                        ErrorKind::InvalidInput,
                        "directory path may not contain parent traversal",
                    ));
                }
                Component::Normal(part) => {
                    let (parent, _) = last_handle.as_ref().ok_or_else(|| {
                        Error::new(ErrorKind::InvalidInput, "directory path has no root")
                    })?;
                    let wide: Vec<u16> = part.encode_wide().collect();
                    let mut access = FILE_READ_ATTRIBUTES | FILE_TRAVERSE | SYNCHRONIZE;
                    // Request listing access on the pinned sweep root at the initial open.
                    // ReOpenFile on the traversal-only directory handle can fail on Windows.
                    if list_final && components.peek().is_none() {
                        access |= FILE_LIST_DIRECTORY;
                    }
                    let child = match nt_open_relative_dir_wide(parent, &wide, access, FILE_OPEN) {
                        Ok(dir) => dir,
                        Err(STATUS_OBJECT_NAME_NOT_FOUND) if create_missing => {
                            nt_open_relative_dir_wide(parent, &wide, access, FILE_OPEN_IF).map_err(
                                |s| {
                                    ntstatus_to_io_error(
                                        s,
                                        "could not create relative directory component",
                                    )
                                },
                            )?
                        }
                        Err(s) => {
                            return Err(ntstatus_to_io_error(
                                s,
                                "could not open relative directory component",
                            ));
                        }
                    };
                    let id = verify_dir_handle(&child)?;
                    built.push(part);
                    last_handle = Some((child, id));
                }
            }
        }
        let Some((dir_handle, identity)) = last_handle else {
            return Err(Error::new(ErrorKind::InvalidInput, "empty directory path"));
        };
        Ok(VerifiedDirHandle {
            dir_handle,
            path: built,
            identity,
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::{Seek, SeekFrom, Write};

    #[cfg(unix)]
    #[test]
    fn a_backslash_is_an_ordinary_file_name_character_on_unix() {
        // A2-03: `back\slash_like.png` is a legal Linux/macOS name.
        let root = tempfile::tempdir().unwrap();
        fs::write(root.path().join("back\\slash_like.png"), b"photo").unwrap();
        let dir = VerifiedDirHandle::open_existing(root.path()).unwrap();
        let mut file = dir.open_media_file_ro("back\\slash_like.png").unwrap();
        let mut bytes = Vec::new();
        std::io::Read::read_to_end(&mut file, &mut bytes).unwrap();
        assert_eq!(bytes, b"photo");
        assert!(check_single_component("a/b.png").is_err());
        assert!(check_single_component("..").is_err());
    }

    #[cfg(windows)]
    #[test]
    fn a_backslash_is_a_separator_on_windows() {
        assert!(check_single_component("back\\slash.png").is_err());
    }

    #[cfg(unix)]
    #[test]
    fn open_or_create_refuses_symlinked_ancestor_before_creating_descendants() {
        let root = tempfile::tempdir().unwrap();
        let outside = root.path().join("outside");
        fs::create_dir(&outside).unwrap();
        let link = root.path().join("alias");
        std::os::unix::fs::symlink(&outside, &link).unwrap();

        let target = link.join("nested").join("output");
        assert!(VerifiedDirHandle::open_or_create(&target).is_err());
        assert!(
            !outside.join("nested").exists(),
            "descendant must never be created through a symlinked ancestor"
        );
    }

    #[test]
    fn exclusive_rw_file_and_identity_verification_refuse_replacement() {
        let root = tempfile::tempdir().unwrap();
        let dir = VerifiedDirHandle::open_existing(root.path()).unwrap();
        fs::write(root.path().join("existing.localsr-result.json"), b"keep").unwrap();

        // Exclusive creation refuses any existing file.
        assert!(dir
            .create_new_rw_file("existing.localsr-result.json")
            .is_err());
        assert_eq!(
            fs::read(root.path().join("existing.localsr-result.json")).unwrap(),
            b"keep"
        );

        // Fresh report succeeds exclusively and updates through its own handle.
        let (mut file, id1) = dir.create_new_rw_file("mine.localsr-result.json").unwrap();
        file.write_all(b"v1").unwrap();
        file.sync_all().unwrap();
        dir.verify_child_regular_file("mine.localsr-result.json", id1)
            .unwrap();
        file.seek(SeekFrom::Start(0)).unwrap();
        file.write_all(b"v2").unwrap();
        file.set_len(2).unwrap();
        file.sync_all().unwrap();
        assert_eq!(
            fs::read(root.path().join("mine.localsr-result.json")).unwrap(),
            b"v2"
        );

        #[cfg(unix)]
        {
            // If another file replaces it (new identity), verification fails and foreign stays intact.
            fs::remove_file(root.path().join("mine.localsr-result.json")).unwrap();
            fs::write(root.path().join("mine.localsr-result.json"), b"foreign").unwrap();
            assert!(dir
                .verify_child_regular_file("mine.localsr-result.json", id1)
                .is_err());
            assert_eq!(
                fs::read(root.path().join("mine.localsr-result.json")).unwrap(),
                b"foreign"
            );
        }
    }

    #[test]
    fn claim_and_consume_private_file_is_single_use_and_removes_file() {
        let root = tempfile::tempdir().unwrap();
        let dir = VerifiedDirHandle::open_existing(root.path()).unwrap();
        let req_path = root.path().join("req.json");
        fs::write(&req_path, b"{\"ok\":true}").unwrap();
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            fs::set_permissions(&req_path, fs::Permissions::from_mode(0o600)).unwrap();
        }
        let (mut f, _, _) = dir
            .claim_and_consume_private_file("req.json", ".req.claimed")
            .unwrap();
        assert!(!req_path.exists());
        #[cfg(unix)]
        assert!(!root.path().join(".req.claimed").exists());
        let mut text = String::new();
        std::io::Read::read_to_string(&mut f, &mut text).unwrap();
        assert_eq!(text, "{\"ok\":true}");
        drop(f);
        assert!(!root.path().join(".req.claimed").exists());
        assert!(dir
            .claim_and_consume_private_file("req.json", ".req2.claimed")
            .is_err());
    }

    #[test]
    fn remove_child_dir_tree_verifies_identity_and_cleans_nested_contents() {
        let root = tempfile::tempdir().unwrap();
        let dir = VerifiedDirHandle::open_existing(root.path()).unwrap();
        let sub = dir.create_subdir("scratch-1", 0o700).unwrap();
        let nested = sub.create_subdir("inner", 0o700).unwrap();
        let (mut f, _) = nested.create_new_rw_file("tmp.bin").unwrap();
        f.write_all(b"abc").unwrap();
        drop(f);
        let sub_id = sub.identity();
        drop(nested);
        drop(sub);

        dir.remove_child_dir_tree("scratch-1", Some(sub_id))
            .unwrap();
        assert!(!root.path().join("scratch-1").exists());
    }

    #[cfg(unix)]
    #[test]
    fn descendant_check_uses_directory_identity_and_refuses_symlinks() {
        let root = tempfile::tempdir().unwrap();
        let temp_base = root.path().join("temp");
        let outside = root.path().join("outside");
        fs::create_dir(&temp_base).unwrap();
        fs::create_dir(&outside).unwrap();
        let sub = temp_base.join("sub");
        fs::create_dir(&sub).unwrap();
        let link = temp_base.join("escape");
        std::os::unix::fs::symlink(&outside, &link).unwrap();

        let root_h = VerifiedDirHandle::open_existing(&temp_base).unwrap();
        let sub_h = VerifiedDirHandle::open_existing(&sub).unwrap();
        assert!(sub_h.is_same_or_descendant_of(&root_h).unwrap());
        assert!(VerifiedDirHandle::open_existing(&link).is_err());
    }

    #[test]
    fn into_descendants_creates_missing_children_strictly_inside_pinned_handle() {
        let root = tempfile::tempdir().unwrap();
        let base = root.path().join("base");
        fs::create_dir(&base).unwrap();
        let pinned = VerifiedDirHandle::open_existing(&base).unwrap();
        #[cfg(unix)]
        {
            // Rename `base` away and put a different directory at `base` after opening `pinned`.
            let moved = root.path().join("moved_base");
            fs::rename(&base, &moved).unwrap();
            fs::create_dir(&base).unwrap();
            let created = pinned
                .into_descendants(&[OsString::from("sub"), OsString::from("out")], 0o755)
                .unwrap();
            assert!(moved.join("sub").join("out").is_dir());
            assert!(
                !base.join("sub").exists(),
                "descendants must be created in the pinned handle, never in a replacement"
            );
            let _ = created;
        }
        #[cfg(not(unix))]
        {
            let created = pinned
                .into_descendants(&[OsString::from("sub"), OsString::from("out")], 0o755)
                .unwrap();
            assert!(base.join("sub").join("out").is_dir());
            assert_eq!(created.path(), base.join("sub").join("out"));
        }
    }

    #[test]
    fn delete_open_file_removes_original_and_refuses_replacement() {
        let root = tempfile::tempdir().unwrap();
        let dir = VerifiedDirHandle::open_existing(root.path()).unwrap();
        let (file, id) = dir.create_new_rw_file("mine.tmp").unwrap();
        dir.delete_open_file("mine.tmp", file, id).unwrap();
        assert!(!root.path().join("mine.tmp").exists());

        #[cfg(unix)]
        {
            let (file2, id2) = dir.create_new_rw_file("raced.tmp").unwrap();
            fs::remove_file(root.path().join("raced.tmp")).unwrap();
            fs::write(root.path().join("raced.tmp"), b"replacement").unwrap();
            assert!(dir.delete_open_file("raced.tmp", file2, id2).is_err());
            assert_eq!(
                fs::read(root.path().join("raced.tmp")).unwrap(),
                b"replacement"
            );
        }
    }

    #[test]
    fn transient_windows_cleanup_error_classifier_matches_expected_codes() {
        for code in [
            WIN32_ERROR_ACCESS_DENIED,
            WIN32_ERROR_SHARING_VIOLATION,
            WIN32_ERROR_LOCK_VIOLATION,
            WIN32_ERROR_DIR_NOT_EMPTY,
        ] {
            assert!(is_transient_windows_cleanup_error(
                &Error::from_raw_os_error(code)
            ));
        }
        for code in [
            WIN32_ERROR_INVALID_FUNCTION,
            2,
            3,
            WIN32_ERROR_NOT_SUPPORTED,
            WIN32_ERROR_INVALID_PARAMETER,
        ] {
            assert!(!is_transient_windows_cleanup_error(
                &Error::from_raw_os_error(code)
            ));
        }
        let identity_mismatch = Error::new(
            ErrorKind::PermissionDenied,
            "scratch directory identity changed before cleanup",
        );
        assert!(!is_transient_windows_cleanup_error(&identity_mismatch));
    }

    #[test]
    fn classic_disposition_fallback_classifier_matches_unsupported_codes() {
        for code in [
            WIN32_ERROR_INVALID_FUNCTION,
            WIN32_ERROR_NOT_SUPPORTED,
            WIN32_ERROR_INVALID_PARAMETER,
        ] {
            assert!(should_fallback_to_classic_disposition(
                &Error::from_raw_os_error(code)
            ));
        }
        for code in [
            WIN32_ERROR_ACCESS_DENIED,
            WIN32_ERROR_SHARING_VIOLATION,
            WIN32_ERROR_LOCK_VIOLATION,
            WIN32_ERROR_DIR_NOT_EMPTY,
        ] {
            assert!(!should_fallback_to_classic_disposition(
                &Error::from_raw_os_error(code)
            ));
        }
        assert!(!should_fallback_to_classic_disposition(&Error::new(
            ErrorKind::PermissionDenied,
            "denied",
        )));
    }

    #[test]
    fn retry_transient_cleanup_succeeds_after_transient_errors_with_expected_backoff() {
        let mut sequence = vec![
            Err(Error::from_raw_os_error(WIN32_ERROR_ACCESS_DENIED)),
            Err(Error::from_raw_os_error(WIN32_ERROR_SHARING_VIOLATION)),
            Err(Error::from_raw_os_error(WIN32_ERROR_DIR_NOT_EMPTY)),
            Ok("cleaned"),
        ]
        .into_iter();
        let mut sleeps = Vec::new();
        let mut calls = 0usize;

        let result = retry_transient_cleanup_with_sleep(
            &WINDOWS_CLEANUP_RETRY_DELAYS_MS,
            || {
                calls += 1;
                sequence.next().unwrap()
            },
            |delay| sleeps.push(delay.as_millis() as u64),
        );

        assert_eq!(result.unwrap(), "cleaned");
        assert_eq!(calls, 4);
        assert_eq!(sleeps, vec![15, 30, 60]);
    }

    #[test]
    fn retry_transient_cleanup_exhausts_six_attempts_with_bounded_backoff() {
        let mut sleeps = Vec::new();
        let mut calls = 0usize;

        let err = retry_transient_cleanup_with_sleep(
            &WINDOWS_CLEANUP_RETRY_DELAYS_MS,
            || -> io::Result<()> {
                calls += 1;
                Err(Error::from_raw_os_error(WIN32_ERROR_ACCESS_DENIED))
            },
            |delay| sleeps.push(delay.as_millis() as u64),
        )
        .unwrap_err();

        assert_eq!(err.raw_os_error(), Some(WIN32_ERROR_ACCESS_DENIED));
        assert_eq!(calls, 6);
        assert_eq!(sleeps, vec![15, 30, 60, 100, 150]);
        assert_eq!(sleeps.iter().sum::<u64>(), 355);
    }

    #[test]
    fn retry_transient_cleanup_does_not_retry_non_transient_errors() {
        let mut sleeps = Vec::new();
        let mut calls = 0usize;

        let err = retry_transient_cleanup_with_sleep(
            &WINDOWS_CLEANUP_RETRY_DELAYS_MS,
            || -> io::Result<()> {
                calls += 1;
                Err(Error::new(
                    ErrorKind::PermissionDenied,
                    "scratch directory identity changed before cleanup",
                ))
            },
            |delay| sleeps.push(delay.as_millis() as u64),
        )
        .unwrap_err();

        assert_eq!(err.kind(), ErrorKind::PermissionDenied);
        assert_eq!(calls, 1);
        assert!(sleeps.is_empty());
    }

    #[cfg(windows)]
    #[test]
    fn windows_file_rename_info_header_matches_abi_offset() {
        let expected_offset = if usize::BITS == 64 { 20 } else { 12 };
        assert_eq!(
            std::mem::offset_of!(win::FileRenameInfoHeader, file_name),
            expected_offset
        );
        assert_eq!(std::mem::size_of::<win::FileNamesInfoHeader>(), 12);
        assert_eq!(std::mem::size_of::<win::FileDispositionInfoEx>(), 4);
        assert_eq!(std::mem::size_of::<win::FileBasicInfo>(), 40);
    }

    #[cfg(windows)]
    #[test]
    fn windows_remove_child_dir_tree_removes_readonly_nested_files() {
        let root = tempfile::tempdir().unwrap();
        let dir = VerifiedDirHandle::open_existing(root.path()).unwrap();
        let sub = dir.create_subdir("scratch-ro", 0o700).unwrap();
        let nested = sub.create_subdir("inner", 0o700).unwrap();
        let (mut f, _) = nested.create_new_rw_file("readonly.tmp").unwrap();
        f.write_all(b"partial").unwrap();
        drop(f);
        let file_path = root
            .path()
            .join("scratch-ro")
            .join("inner")
            .join("readonly.tmp");
        let mut perms = fs::metadata(&file_path).unwrap().permissions();
        perms.set_readonly(true);
        fs::set_permissions(&file_path, perms).unwrap();
        let sub_id = sub.identity();
        drop(nested);
        drop(sub);

        dir.remove_child_dir_tree("scratch-ro", Some(sub_id))
            .unwrap();
        assert!(!root.path().join("scratch-ro").exists());
    }

    #[cfg(windows)]
    #[test]
    fn windows_remove_child_dir_tree_unlinks_entry_while_shared_reader_handle_is_open() {
        use std::os::windows::fs::OpenOptionsExt;

        let root = tempfile::tempdir().unwrap();
        let dir = VerifiedDirHandle::open_existing(root.path()).unwrap();
        let sub = dir.create_subdir("scratch-shared", 0o700).unwrap();
        let (mut f, _) = sub.create_new_rw_file("frame.tmp").unwrap();
        f.write_all(b"partial frame").unwrap();
        drop(f);
        let sub_id = sub.identity();
        drop(sub);

        // Hold a shared read handle like AV or cloud-sync scanners do during job cancellation.
        let reader = fs::OpenOptions::new()
            .read(true)
            .share_mode(0x1 | 0x2 | 0x4)
            .open(root.path().join("scratch-shared").join("frame.tmp"))
            .unwrap();

        dir.remove_child_dir_tree("scratch-shared", Some(sub_id))
            .unwrap();
        assert!(!root.path().join("scratch-shared").exists());
        drop(reader);
    }

    #[cfg(windows)]
    #[test]
    fn windows_retained_rw_file_allows_crt_read_sharing_and_reopen_delete() {
        use std::io::{Read, Write};
        use std::os::windows::fs::OpenOptionsExt;

        let root = tempfile::tempdir().unwrap();
        let dir = VerifiedDirHandle::open_existing(root.path()).unwrap();
        let (mut writer, id) = dir.create_new_rw_file("live.localsr-result.json").unwrap();
        writer.write_all(br#"{"version":1}"#).unwrap();
        writer.sync_all().unwrap();

        // Simulate Windows CRT `io.open(path, "rb")`: `FILE_SHARE_READ | FILE_SHARE_WRITE` only
        // (no `FILE_SHARE_DELETE`). Must succeed while `writer` remains open.
        let mut reader = fs::OpenOptions::new()
            .read(true)
            .share_mode(0x1 | 0x2)
            .open(root.path().join("live.localsr-result.json"))
            .expect("CRT-style reader without FILE_SHARE_DELETE must read live report");
        let mut text = String::new();
        reader.read_to_string(&mut text).unwrap();
        assert_eq!(text, r#"{"version":1}"#);
        drop(reader);

        dir.delete_open_file("live.localsr-result.json", writer, id)
            .unwrap();
        assert!(!root.path().join("live.localsr-result.json").exists());
    }
}
