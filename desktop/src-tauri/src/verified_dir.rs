//! Verified directory handles and file identities for launch folders, scratch directories,
//! progress reports, and private plugin request files.
//!
//! Every path descent walks component-by-component without following symlinks or Windows
//! reparse points/junctions, retaining a directory handle and volume+inode/index identity so
//! an ancestor swap cannot redirect directory creation, file creation, or report updates.

use std::{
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
    _dir_handle: File,
    path: PathBuf,
    identity: FileIdentity,
}

impl VerifiedDirHandle {
    /// Open an existing local directory without following symlinks or reparse points.
    pub fn open_existing(path: &Path) -> io::Result<Self> {
        walk_dir(path, false, 0o755)
    }

    /// Open or create a local directory component-by-component without following symlinks or
    /// reparse points. If any existing ancestor is a symlink/junction, fails BEFORE creating
    /// any missing descendants.
    pub fn open_or_create(path: &Path) -> io::Result<Self> {
        walk_dir(path, true, 0o755)
    }

    /// Open or create a private (`0o700` on Unix) directory without following links.
    pub fn open_or_create_private(path: &Path) -> io::Result<Self> {
        walk_dir(path, true, 0o700)
    }

    pub fn path(&self) -> &Path {
        &self.path
    }

    pub fn identity(&self) -> FileIdentity {
        self.identity
    }

    /// Re-verify that `self.path` still resolves component-by-component (without following links)
    /// to this exact directory identity.
    #[cfg(any(target_os = "macos", windows))]
    pub fn verify_live_identity(&self) -> io::Result<()> {
        let live = Self::open_existing(&self.path)?;
        if live.identity != self.identity {
            return Err(Error::new(
                ErrorKind::PermissionDenied,
                "directory identity changed",
            ));
        }
        Ok(())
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
            self.verify_live_identity()?;
            let child = self.path.join(name);
            windows_create_dir(&child)?;
            let handle = Self::open_existing(&child)?;
            Ok(handle)
        }
        #[cfg(all(not(any(target_os = "macos", target_os = "linux")), not(windows)))]
        {
            let _ = mode;
            let child = self.path.join(name);
            fs::create_dir(&child)?;
            Self::open_existing(&child)
        }
    }

    /// Exclusively create a new regular file inside `self` (`0o600` on Unix) without following
    /// links, returning the open file and its filesystem identity.
    pub fn create_new_file(&self, name: &str) -> io::Result<(File, FileIdentity)> {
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
                    libc::O_WRONLY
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
            use std::os::windows::fs::OpenOptionsExt;
            const FILE_FLAG_OPEN_REPARSE_POINT: u32 = 0x0020_0000;
            self.verify_live_identity()?;
            let target = self.path.join(name);
            let file = fs::OpenOptions::new()
                .write(true)
                .create_new(true)
                .custom_flags(FILE_FLAG_OPEN_REPARSE_POINT)
                .open(&target)?;
            let identity = windows_verify_plain_file(&file)?;
            Ok((file, identity))
        }
        #[cfg(all(not(any(target_os = "macos", target_os = "linux")), not(windows)))]
        {
            let file = fs::OpenOptions::new()
                .write(true)
                .create_new(true)
                .open(self.path.join(name))?;
            let identity = file_identity_of_file(&file)?;
            Ok((file, identity))
        }
    }

    /// Open an existing regular file inside `self` read-only without following symlinks or
    /// blocking on a FIFO, rejecting hardlinked aliases (`nlink != 1`) and non-regular files.
    pub fn open_regular_file_ro(
        &self,
        name: &str,
        require_owner: bool,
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
            if !meta.file_type().is_file() || meta.nlink() != 1 {
                return Err(Error::new(
                    ErrorKind::InvalidInput,
                    "entry is not a plain single-link regular file",
                ));
            }
            if require_owner && meta.uid() != unsafe { libc::geteuid() } {
                return Err(Error::new(
                    ErrorKind::PermissionDenied,
                    "file is not owned by this user",
                ));
            }
            let identity = FileIdentity {
                dev: meta.dev(),
                ino: meta.ino(),
            };
            Ok((file, identity, meta))
        }
        #[cfg(windows)]
        {
            use std::os::windows::fs::OpenOptionsExt;
            const FILE_FLAG_OPEN_REPARSE_POINT: u32 = 0x0020_0000;
            let _ = require_owner;
            self.verify_live_identity()?;
            let target = self.path.join(name);
            let file = fs::OpenOptions::new()
                .read(true)
                .custom_flags(FILE_FLAG_OPEN_REPARSE_POINT)
                .open(&target)?;
            let identity = windows_verify_plain_file(&file)?;
            let meta = file.metadata()?;
            Ok((file, identity, meta))
        }
        #[cfg(all(not(any(target_os = "macos", target_os = "linux")), not(windows)))]
        {
            let _ = require_owner;
            let file = File::open(self.path.join(name))?;
            let meta = file.metadata()?;
            let identity = file_identity_of_file(&file)?;
            Ok((file, identity, meta))
        }
    }

    /// Publish `tmp_name` to `target_name` inside `self` WITHOUT ever replacing an existing
    /// entry at `target_name`. Removes `tmp_name` on success.
    pub fn publish_file_exclusive(&self, tmp_name: &str, target_name: &str) -> io::Result<()> {
        check_single_component(tmp_name)?;
        check_single_component(target_name)?;
        #[cfg(any(target_os = "macos", target_os = "linux"))]
        {
            use std::ffi::CString;
            use std::os::fd::AsRawFd;
            let c_tmp = CString::new(tmp_name)
                .map_err(|_| Error::new(ErrorKind::InvalidInput, "invalid temp name"))?;
            let c_target = CString::new(target_name)
                .map_err(|_| Error::new(ErrorKind::InvalidInput, "invalid target name"))?;
            let dir_fd = self.dir_fd.as_raw_fd();
            // SAFETY: `dir_fd` is valid and both names are NUL-terminated single components.
            let linked =
                unsafe { libc::linkat(dir_fd, c_tmp.as_ptr(), dir_fd, c_target.as_ptr(), 0) };
            if linked == 0 {
                let _ = unsafe { libc::unlinkat(dir_fd, c_tmp.as_ptr(), 0) };
                return Ok(());
            }
            let err = Error::last_os_error();
            if err.kind() == ErrorKind::AlreadyExists {
                return Err(err);
            }
            // Fallback for filesystems without hard links (e.g. exFAT): native no-replace rename.
            #[cfg(target_os = "linux")]
            {
                const RENAME_NOREPLACE: libc::c_uint = 1;
                let rc = unsafe {
                    libc::syscall(
                        libc::SYS_renameat2,
                        dir_fd,
                        c_tmp.as_ptr(),
                        dir_fd,
                        c_target.as_ptr(),
                        RENAME_NOREPLACE,
                    )
                };
                if rc == 0 {
                    return Ok(());
                }
                Err(Error::last_os_error())
            }
            #[cfg(target_os = "macos")]
            {
                extern "C" {
                    fn renamex_np(
                        from: *const libc::c_char,
                        to: *const libc::c_char,
                        flags: libc::c_uint,
                    ) -> libc::c_int;
                }
                const RENAME_EXCL: libc::c_uint = 0x4;
                self.verify_live_identity()?;
                let full_tmp =
                    CString::new(self.path.join(tmp_name).as_os_str().as_encoded_bytes())
                        .map_err(|_| Error::new(ErrorKind::InvalidInput, "invalid temp path"))?;
                let full_target =
                    CString::new(self.path.join(target_name).as_os_str().as_encoded_bytes())
                        .map_err(|_| Error::new(ErrorKind::InvalidInput, "invalid target path"))?;
                if unsafe { renamex_np(full_tmp.as_ptr(), full_target.as_ptr(), RENAME_EXCL) } == 0
                {
                    return Ok(());
                }
                Err(Error::last_os_error())
            }
        }
        #[cfg(windows)]
        {
            self.verify_live_identity()?;
            windows_move_file(
                &self.path.join(tmp_name),
                &self.path.join(target_name),
                false,
            )
        }
        #[cfg(all(not(any(target_os = "macos", target_os = "linux")), not(windows)))]
        {
            fs::hard_link(self.path.join(tmp_name), self.path.join(target_name))?;
            let _ = fs::remove_file(self.path.join(tmp_name));
            Ok(())
        }
    }

    /// Atomically replace `target_name` inside `self` with `tmp_name`, ONLY if `target_name`
    /// currently exists as a plain regular file with identity `expected_id`.
    pub fn replace_owned_file(
        &self,
        tmp_name: &str,
        target_name: &str,
        expected_id: FileIdentity,
    ) -> io::Result<()> {
        check_single_component(tmp_name)?;
        check_single_component(target_name)?;
        #[cfg(any(target_os = "macos", target_os = "linux"))]
        {
            use std::ffi::CString;
            use std::os::fd::AsRawFd;
            let c_tmp = CString::new(tmp_name)
                .map_err(|_| Error::new(ErrorKind::InvalidInput, "invalid temp name"))?;
            let c_target = CString::new(target_name)
                .map_err(|_| Error::new(ErrorKind::InvalidInput, "invalid target name"))?;
            let dir_fd = self.dir_fd.as_raw_fd();
            let mut st = std::mem::MaybeUninit::<libc::stat>::zeroed();
            if unsafe {
                libc::fstatat(
                    dir_fd,
                    c_target.as_ptr(),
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
            if !is_reg || live_id != expected_id {
                return Err(Error::new(
                    ErrorKind::PermissionDenied,
                    "report file was replaced by another entry",
                ));
            }
            if unsafe { libc::renameat(dir_fd, c_tmp.as_ptr(), dir_fd, c_target.as_ptr()) } != 0 {
                return Err(Error::last_os_error());
            }
            Ok(())
        }
        #[cfg(windows)]
        {
            let tmp_path = self.path.join(tmp_name);
            let target_path = self.path.join(target_name);
            let mut last_err = None;
            for attempt in 0..10 {
                if attempt > 0 {
                    std::thread::sleep(std::time::Duration::from_millis(50));
                }
                self.verify_live_identity()?;
                let (_file, live_id, _) = self.open_regular_file_ro(target_name, false)?;
                if live_id != expected_id {
                    return Err(Error::new(
                        ErrorKind::PermissionDenied,
                        "report file was replaced by another entry",
                    ));
                }
                drop(_file);
                match windows_move_file(&tmp_path, &target_path, true) {
                    Ok(()) => return Ok(()),
                    Err(err) => last_err = Some(err),
                }
            }
            Err(last_err.unwrap_or_else(|| Error::other("could not update report")))
        }
        #[cfg(all(not(any(target_os = "macos", target_os = "linux")), not(windows)))]
        {
            let _ = expected_id;
            fs::rename(self.path.join(tmp_name), self.path.join(target_name))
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
            self.verify_live_identity()?;
            fs::remove_file(self.path.join(name))
        }
        #[cfg(all(not(any(target_os = "macos", target_os = "linux")), not(windows)))]
        {
            fs::remove_file(self.path.join(name))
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
        windows_identity_of_handle(file)
    }
    #[cfg(all(not(any(target_os = "macos", target_os = "linux")), not(windows)))]
    {
        let _ = file;
        Ok(FileIdentity {})
    }
}

/// Open an existing regular file at `path` (following a symlink only on the leaf? NO — if
/// `follow_leaf_link` is false, refuses symlinks; otherwise resolves through `regular_file`
/// semantics after checking volume locality) and return its `FileIdentity`.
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

fn check_single_component(name: &str) -> io::Result<()> {
    if name.is_empty()
        || name == "."
        || name == ".."
        || name.contains('\0')
        || name.contains('/')
        || name.contains('\\')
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

fn walk_dir(raw_path: &Path, create_missing: bool, mode: u32) -> io::Result<VerifiedDirHandle> {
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
        windows_walk_dir(&path, create_missing)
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

#[cfg(windows)]
mod win {
    use super::*;
    use std::ffi::OsStr;
    use std::os::windows::{ffi::OsStrExt, fs::OpenOptionsExt, io::AsRawHandle};

    const FILE_ATTRIBUTE_DIRECTORY: u32 = 0x10;
    const FILE_ATTRIBUTE_REPARSE_POINT: u32 = 0x400;
    const FILE_FLAG_BACKUP_SEMANTICS: u32 = 0x0200_0000;
    const FILE_FLAG_OPEN_REPARSE_POINT: u32 = 0x0020_0000;
    const MOVEFILE_REPLACE_EXISTING: u32 = 0x1;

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

    #[link(name = "kernel32")]
    extern "system" {
        fn GetFileInformationByHandle(
            h_file: *mut core::ffi::c_void,
            lp_file_information: *mut ByHandleFileInformation,
        ) -> i32;
        fn CreateDirectoryW(
            lp_path_name: *const u16,
            lp_security_attributes: *mut core::ffi::c_void,
        ) -> i32;
        fn MoveFileExW(
            lp_existing_file_name: *const u16,
            lp_new_file_name: *const u16,
            dw_flags: u32,
        ) -> i32;
    }

    fn to_wide(path: &OsStr) -> Vec<u16> {
        path.encode_wide().chain(std::iter::once(0)).collect()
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
        let info = info_of(file)?;
        if (info.dw_file_attributes & FILE_ATTRIBUTE_REPARSE_POINT) != 0
            || (info.dw_file_attributes & FILE_ATTRIBUTE_DIRECTORY) != 0
        {
            return Err(Error::new(
                ErrorKind::InvalidInput,
                "entry is a reparse point or directory",
            ));
        }
        if info.n_number_of_links != 1 {
            return Err(Error::new(
                ErrorKind::InvalidInput,
                "file has multiple hard links",
            ));
        }
        Ok(to_identity(&info))
    }

    fn open_dir_no_reparse(path: &Path) -> io::Result<(File, FileIdentity)> {
        let file = fs::OpenOptions::new()
            .read(true)
            .custom_flags(FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT)
            .open(path)?;
        let info = info_of(&file)?;
        if (info.dw_file_attributes & FILE_ATTRIBUTE_REPARSE_POINT) != 0
            || (info.dw_file_attributes & FILE_ATTRIBUTE_DIRECTORY) == 0
        {
            return Err(Error::new(
                ErrorKind::PermissionDenied,
                "directory component is a reparse point or not a directory",
            ));
        }
        Ok((file, to_identity(&info)))
    }

    pub(super) fn windows_create_dir(path: &Path) -> io::Result<()> {
        let wide = to_wide(path.as_os_str());
        // SAFETY: `wide` is NUL-terminated UTF-16.
        if unsafe { CreateDirectoryW(wide.as_ptr(), std::ptr::null_mut()) } == 0 {
            return Err(Error::last_os_error());
        }
        Ok(())
    }

    pub(super) fn windows_move_file(from: &Path, to: &Path, replace: bool) -> io::Result<()> {
        let w_from = to_wide(from.as_os_str());
        let w_to = to_wide(to.as_os_str());
        let flags = if replace {
            MOVEFILE_REPLACE_EXISTING
        } else {
            0
        };
        // SAFETY: both strings are NUL-terminated UTF-16.
        if unsafe { MoveFileExW(w_from.as_ptr(), w_to.as_ptr(), flags) } == 0 {
            return Err(Error::last_os_error());
        }
        Ok(())
    }

    pub(super) fn windows_walk_dir(
        path: &Path,
        create_missing: bool,
    ) -> io::Result<VerifiedDirHandle> {
        let mut built = PathBuf::new();
        let mut last_handle: Option<(File, FileIdentity)> = None;
        for component in path.components() {
            match component {
                Component::Prefix(prefix) => {
                    built.push(prefix.as_os_str());
                }
                Component::RootDir => {
                    built.push(Component::RootDir.as_os_str());
                    last_handle = Some(open_dir_no_reparse(&built)?);
                }
                Component::CurDir => continue,
                Component::ParentDir => {
                    return Err(Error::new(
                        ErrorKind::InvalidInput,
                        "directory path may not contain parent traversal",
                    ));
                }
                Component::Normal(part) => {
                    built.push(part);
                    match open_dir_no_reparse(&built) {
                        Ok(pair) => last_handle = Some(pair),
                        Err(err) if create_missing && err.kind() == ErrorKind::NotFound => {
                            if let Err(mk_err) = windows_create_dir(&built) {
                                if mk_err.kind() != ErrorKind::AlreadyExists {
                                    return Err(mk_err);
                                }
                            }
                            last_handle = Some(open_dir_no_reparse(&built)?);
                        }
                        Err(err) => return Err(err),
                    }
                }
            }
        }
        let Some((dir_handle, identity)) = last_handle else {
            return Err(Error::new(ErrorKind::InvalidInput, "empty directory path"));
        };
        Ok(VerifiedDirHandle {
            _dir_handle: dir_handle,
            path: built,
            identity,
        })
    }
}

#[cfg(windows)]
use win::{
    windows_create_dir, windows_identity_of_handle, windows_move_file, windows_verify_plain_file,
    windows_walk_dir,
};

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::Write;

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
    fn publish_file_exclusive_refuses_existing_target_and_replace_verifies_identity() {
        let root = tempfile::tempdir().unwrap();
        let dir = VerifiedDirHandle::open_existing(root.path()).unwrap();
        fs::write(root.path().join("existing.localsr-result.json"), b"keep").unwrap();

        let (mut tmp, _) = dir.create_new_file(".tmp1").unwrap();
        tmp.write_all(b"new").unwrap();
        drop(tmp);
        assert!(dir
            .publish_file_exclusive(".tmp1", "existing.localsr-result.json")
            .is_err());
        let _ = dir.unlink_file(".tmp1");
        assert_eq!(
            fs::read(root.path().join("existing.localsr-result.json")).unwrap(),
            b"keep"
        );

        // Fresh report succeeds exclusively.
        let (mut tmp2, id1) = dir.create_new_file(".tmp2").unwrap();
        tmp2.write_all(b"v1").unwrap();
        drop(tmp2);
        dir.publish_file_exclusive(".tmp2", "mine.localsr-result.json")
            .unwrap();
        assert_eq!(
            fs::read(root.path().join("mine.localsr-result.json")).unwrap(),
            b"v1"
        );

        // Updating our owned file succeeds.
        let (mut tmp3, id2) = dir.create_new_file(".tmp3").unwrap();
        tmp3.write_all(b"v2").unwrap();
        drop(tmp3);
        dir.replace_owned_file(".tmp3", "mine.localsr-result.json", id1)
            .unwrap();
        assert_eq!(
            fs::read(root.path().join("mine.localsr-result.json")).unwrap(),
            b"v2"
        );

        // If another file replaces it (new identity), update is refused!
        fs::remove_file(root.path().join("mine.localsr-result.json")).unwrap();
        fs::write(root.path().join("mine.localsr-result.json"), b"foreign").unwrap();
        let (mut tmp4, _) = dir.create_new_file(".tmp4").unwrap();
        tmp4.write_all(b"v3").unwrap();
        drop(tmp4);
        assert!(dir
            .replace_owned_file(".tmp4", "mine.localsr-result.json", id2)
            .is_err());
        let _ = dir.unlink_file(".tmp4");
        assert_eq!(
            fs::read(root.path().join("mine.localsr-result.json")).unwrap(),
            b"foreign"
        );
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
}
