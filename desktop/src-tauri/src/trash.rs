//! Native OS Trash helpers for C26 (`#248`).
//!
//! No code path in this module ever silently deletes a user file: if the system Trash rejects
//! the move or is unavailable on the volume, the file stays where it is. On Windows, if the
//! user explicitly confirms the shell's "permanently delete?" prompt, the outcome is reported
//! as `TrashOutcome::Deleted` rather than `TrashOutcome::Moved`.

use std::path::Path;

#[derive(Clone, Debug, PartialEq, Eq)]
pub(crate) enum TrashOutcome {
    Moved,
    #[cfg_attr(not(target_os = "windows"), allow(dead_code))]
    Deleted,
    NoTrash,
    InUse,
    Failed(String),
}

/// Move a regular file or image-sequence folder to the operating system's Trash / Recycle Bin.
/// On Windows, `owner_hwnd` (the main window's HWND) owns any Recycle Bin permanent-delete prompt.
pub(crate) fn move_to_trash(path: &Path, owner_hwnd: usize) -> TrashOutcome {
    #[cfg(target_os = "macos")]
    {
        let _ = owner_hwnd;
        macos::move_to_trash(path)
    }
    #[cfg(target_os = "linux")]
    {
        let _ = owner_hwnd;
        linux::move_to_trash(path)
    }
    #[cfg(target_os = "windows")]
    {
        windows::move_batch_to_trash(&[path], owner_hwnd)
            .into_iter()
            .next()
            .unwrap_or(TrashOutcome::NoTrash)
    }
    #[cfg(not(any(target_os = "macos", target_os = "linux", target_os = "windows")))]
    {
        let _ = (path, owner_hwnd);
        TrashOutcome::NoTrash
    }
}

/// Move a batch of regular files or image-sequence folders to the operating system's Trash /
/// Recycle Bin. On Windows this runs a single `SHFileOperationW` call owned by `owner_hwnd` so
/// any "permanently delete?" prompt is shown at most once for the whole batch.
pub(crate) fn move_batch_to_trash(paths: &[&Path], owner_hwnd: usize) -> Vec<TrashOutcome> {
    #[cfg(target_os = "macos")]
    {
        let _ = owner_hwnd;
        paths
            .iter()
            .map(|path| macos::move_to_trash(path))
            .collect()
    }
    #[cfg(target_os = "linux")]
    {
        let _ = owner_hwnd;
        paths
            .iter()
            .map(|path| linux::move_to_trash(path))
            .collect()
    }
    #[cfg(target_os = "windows")]
    {
        windows::move_batch_to_trash(paths, owner_hwnd)
    }
    #[cfg(not(any(target_os = "macos", target_os = "linux", target_os = "windows")))]
    {
        let _ = owner_hwnd;
        vec![TrashOutcome::NoTrash; paths.len()]
    }
}

#[cfg(any(target_os = "macos", test))]
fn classify_macos_error(domain: &str, code: isize, description: &str) -> TrashOutcome {
    // NSCocoaErrorDomain NSFeatureUnsupportedError (3328) is returned by NSFileManager
    // trashItemAtURL: when the volume has no Trash.
    if domain == "NSCocoaErrorDomain" && code == 3328 {
        return TrashOutcome::NoTrash;
    }
    // NSPOSIXErrorDomain: ENOTSUP (45), EXDEV (18), EROFS (30), EBUSY (16).
    if domain == "NSPOSIXErrorDomain" {
        match code {
            45 | 18 | 30 => return TrashOutcome::NoTrash,
            16 => return TrashOutcome::InUse,
            _ => {}
        }
    }
    let message = if description.trim().is_empty() {
        format!("macOS Trash failed ({domain} {code})")
    } else {
        description.trim().to_owned()
    };
    TrashOutcome::Failed(message)
}

#[cfg(target_os = "macos")]
mod macos {
    use std::path::Path;

    use objc2::{
        msg_send,
        rc::autoreleasepool,
        runtime::{AnyClass, AnyObject, Bool},
    };
    use objc2_foundation::NSString;

    use super::{classify_macos_error, TrashOutcome};

    pub(super) fn move_to_trash(path: &Path) -> TrashOutcome {
        let Some(raw_path) = path.to_str() else {
            return TrashOutcome::Failed("output path is not valid UTF-8".into());
        };
        autoreleasepool(|_| {
            let ns_path = NSString::from_str(raw_path);
            // SAFETY: NSURL and NSFileManager are thread-safe Foundation classes; `ns_path`
            // stays alive for the duration of `fileURLWithPath:`, and autoreleased return values
            // are drained by the enclosing `autoreleasepool`.
            unsafe {
                let Some(url_cls) = AnyClass::get(c"NSURL") else {
                    return TrashOutcome::Failed("NSURL class is unavailable".into());
                };
                let url: *mut AnyObject = msg_send![url_cls, fileURLWithPath: &*ns_path];
                if url.is_null() {
                    return TrashOutcome::Failed("could not build file URL for Trash".into());
                }
                let Some(fm_cls) = AnyClass::get(c"NSFileManager") else {
                    return TrashOutcome::Failed("NSFileManager class is unavailable".into());
                };
                let fm: *mut AnyObject = msg_send![fm_cls, defaultManager];
                if fm.is_null() {
                    return TrashOutcome::Failed(
                        "NSFileManager.defaultManager is unavailable".into(),
                    );
                }
                let mut err: *mut AnyObject = std::ptr::null_mut();
                let ok: Bool = msg_send![
                    fm,
                    trashItemAtURL: url,
                    resultingItemURL: std::ptr::null_mut::<*mut AnyObject>(),
                    error: &mut err
                ];
                if ok.as_bool() {
                    return TrashOutcome::Moved;
                }
                if err.is_null() {
                    return TrashOutcome::Failed("macOS Trash failed with no error details".into());
                }
                let domain_ptr: *const NSString = msg_send![err, domain];
                let code: isize = msg_send![err, code];
                let desc_ptr: *const NSString = msg_send![err, localizedDescription];
                let domain = if domain_ptr.is_null() {
                    String::new()
                } else {
                    (*domain_ptr).to_string()
                };
                let description = if desc_ptr.is_null() {
                    String::new()
                } else {
                    (*desc_ptr).to_string()
                };
                classify_macos_error(&domain, code, &description)
            }
        })
    }
}

#[cfg(any(target_os = "linux", all(unix, test)))]
mod freedesktop {
    use std::{
        fs,
        io::Write,
        os::unix::fs::MetadataExt,
        path::Path,
        time::{SystemTime, UNIX_EPOCH},
    };

    use super::TrashOutcome;

    #[cfg(target_os = "linux")]
    pub(super) fn home_trash_dir() -> Option<std::path::PathBuf> {
        use std::path::PathBuf;
        if let Some(xdg) = std::env::var_os("XDG_DATA_HOME").filter(|v| !v.is_empty()) {
            let base = PathBuf::from(xdg);
            if base.is_absolute() {
                return Some(base.join("Trash"));
            }
        }
        std::env::var_os("HOME")
            .filter(|v| !v.is_empty())
            .map(|home| {
                PathBuf::from(home)
                    .join(".local")
                    .join("share")
                    .join("Trash")
            })
    }

    pub(super) fn encode_trashinfo_path(path: &Path) -> String {
        use std::os::unix::ffi::OsStrExt;
        let mut out = String::new();
        for &byte in path.as_os_str().as_bytes() {
            let safe =
                byte.is_ascii_alphanumeric() || matches!(byte, b'/' | b'-' | b'_' | b'.' | b'~');
            if safe {
                out.push(byte as char);
            } else {
                use std::fmt::Write as _;
                let _ = write!(&mut out, "%{byte:02X}");
            }
        }
        out
    }

    fn format_deletion_date(now: SystemTime) -> String {
        // UTC civil date/time (Howard Hinnant's algorithm), avoiding external date crates.
        let secs = now.duration_since(UNIX_EPOCH).unwrap_or_default().as_secs();
        let days = (secs / 86_400) as i64;
        let rem = secs % 86_400;
        let hour = rem / 3600;
        let minute = (rem % 3600) / 60;
        let second = rem % 60;

        let z = days + 719_468;
        let era = if z >= 0 { z } else { z - 146_096 } / 146_097;
        let doe = (z - era * 146_097) as u64;
        let yoe = (doe - doe / 1460 + doe / 36524 - doe / 146_096) / 365;
        let y = yoe as i64 + era * 400;
        let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
        let mp = (5 * doy + 2) / 153;
        let d = doy - (153 * mp + 2) / 5 + 1;
        let m = if mp < 10 { mp + 3 } else { mp - 9 };
        let year = if m <= 2 { y + 1 } else { y };
        format!("{year:04}-{m:02}-{d:02}T{hour:02}:{minute:02}:{second:02}")
    }

    fn ensure_real_dir(dir: &Path) -> std::io::Result<()> {
        fs::create_dir_all(dir)?;
        let meta = fs::symlink_metadata(dir)?;
        if meta.file_type().is_symlink() || !meta.is_dir() {
            return Err(std::io::Error::new(
                std::io::ErrorKind::InvalidInput,
                "trash folder is not a real directory",
            ));
        }
        Ok(())
    }

    fn candidate_name(base: &str, attempt: u32) -> String {
        if attempt == 0 {
            return base.to_owned();
        }
        match base.rsplit_once('.') {
            Some((stem, ext)) if !stem.is_empty() && !ext.is_empty() => {
                format!("{stem}.{attempt}.{ext}")
            }
            _ => format!("{base}.{attempt}"),
        }
    }

    /// Move `path` into `trash_dir` following the FreeDesktop.org Trash 1.0 layout (`files/`
    /// and `info/<name>.trashinfo`). Refuses cross-device moves with `NoTrash` so nothing is
    /// ever copied and unlinked.
    pub(super) fn move_into_trash_dir(path: &Path, trash_dir: &Path) -> TrashOutcome {
        let src_meta = match fs::symlink_metadata(path) {
            Ok(meta) => meta,
            Err(error) => return TrashOutcome::Failed(error.to_string()),
        };
        let files_dir = trash_dir.join("files");
        let info_dir = trash_dir.join("info");
        if ensure_real_dir(trash_dir).is_err()
            || ensure_real_dir(&files_dir).is_err()
            || ensure_real_dir(&info_dir).is_err()
        {
            return TrashOutcome::NoTrash;
        }
        let files_meta = match fs::symlink_metadata(&files_dir) {
            Ok(meta) => meta,
            Err(_) => return TrashOutcome::NoTrash,
        };
        if src_meta.dev() != files_meta.dev() {
            return TrashOutcome::NoTrash;
        }
        let base_name = path
            .file_name()
            .and_then(|name| name.to_str())
            .filter(|name| !name.is_empty() && !name.contains('/'))
            .unwrap_or("item");

        let info_body = format!(
            "[Trash Info]\nPath={}\nDeletionDate={}\n",
            encode_trashinfo_path(path),
            format_deletion_date(SystemTime::now())
        );

        // Atomically reserve `<candidate>.trashinfo` before renaming the payload so two
        // concurrent moves never collide.
        for attempt in 0..10_000u32 {
            let name = candidate_name(base_name, attempt);
            let info_path = info_dir.join(format!("{name}.trashinfo"));
            let dest_path = files_dir.join(&name);
            if dest_path.exists() {
                continue;
            }
            let mut info_file = match fs::OpenOptions::new()
                .write(true)
                .create_new(true)
                .open(&info_path)
            {
                Ok(file) => file,
                Err(error) if error.kind() == std::io::ErrorKind::AlreadyExists => continue,
                Err(error) => return TrashOutcome::Failed(error.to_string()),
            };
            if let Err(error) = info_file.write_all(info_body.as_bytes()) {
                drop(info_file);
                let _ = fs::remove_file(&info_path);
                return TrashOutcome::Failed(error.to_string());
            }
            drop(info_file);
            match fs::rename(path, &dest_path) {
                Ok(()) => return TrashOutcome::Moved,
                Err(error) => {
                    // Clean up only the .trashinfo metadata we created; never touch `path`.
                    let _ = fs::remove_file(&info_path);
                    return match error.raw_os_error() {
                        Some(libc::EXDEV | libc::ENOTSUP | libc::EROFS) => TrashOutcome::NoTrash,
                        Some(libc::EBUSY) => TrashOutcome::InUse,
                        _ => TrashOutcome::Failed(error.to_string()),
                    };
                }
            }
        }
        TrashOutcome::Failed("could not allocate a free name in the Trash".into())
    }
}

#[cfg(target_os = "linux")]
mod linux {
    use std::path::Path;

    use super::{freedesktop, TrashOutcome};

    pub(super) fn move_to_trash(path: &Path) -> TrashOutcome {
        match crate::host_open::host_command("gio")
            .args(["trash", "--"])
            .arg(path)
            .output()
        {
            Ok(output) if output.status.success() => return TrashOutcome::Moved,
            Ok(output) => {
                let stderr = String::from_utf8_lossy(&output.stderr).trim().to_owned();
                let lower = stderr.to_ascii_lowercase();
                if lower.contains("not supported")
                    || lower.contains("unable to find or create trash")
                {
                    if let Some(trash_dir) = freedesktop::home_trash_dir() {
                        return freedesktop::move_into_trash_dir(path, &trash_dir);
                    }
                    return TrashOutcome::NoTrash;
                }
                // Try the FreeDesktop Trash v1.0 fallback when gio cannot reach a session/gvfs.
                if let Some(trash_dir) = freedesktop::home_trash_dir() {
                    let fallback = freedesktop::move_into_trash_dir(path, &trash_dir);
                    if !matches!(fallback, TrashOutcome::Failed(_)) {
                        return fallback;
                    }
                }
                return TrashOutcome::Failed(if stderr.is_empty() {
                    format!("gio trash exited with {}", output.status)
                } else {
                    stderr
                });
            }
            Err(error) if error.kind() == std::io::ErrorKind::NotFound => {}
            Err(error) => return TrashOutcome::Failed(error.to_string()),
        }
        let Some(trash_dir) = freedesktop::home_trash_dir() else {
            return TrashOutcome::NoTrash;
        };
        freedesktop::move_into_trash_dir(path, &trash_dir)
    }
}

// SHFileOperationW flags for "Move to Trash" on Windows. FOF_NOCONFIRMATION alone would make
// Windows silently answer "Yes" when a file cannot be recycled (bigger than the Recycle Bin's
// limit, or the bin turned off for the drive) and delete it for good while reporting success.
// FOF_WANTNUKEWARNING overrides that one confirmation: the user is asked before anything is
// destroyed, and "No" ends as an aborted operation (Failed), so the file stays where it is.
#[cfg(any(target_os = "windows", test))]
const WIN_FOF_SILENT: u16 = 0x0004;
#[cfg(any(target_os = "windows", test))]
const WIN_FOF_NOCONFIRMATION: u16 = 0x0010;
#[cfg(any(target_os = "windows", test))]
const WIN_FOF_ALLOWUNDO: u16 = 0x0040;
#[cfg(any(target_os = "windows", test))]
const WIN_FOF_NOERRORUI: u16 = 0x0400;
#[cfg(any(target_os = "windows", test))]
const WIN_FOF_WANTNUKEWARNING: u16 = 0x4000;
#[cfg(any(target_os = "windows", test))]
const WIN_TRASH_FLAGS: u16 = WIN_FOF_ALLOWUNDO
    | WIN_FOF_NOCONFIRMATION
    | WIN_FOF_SILENT
    | WIN_FOF_NOERRORUI
    | WIN_FOF_WANTNUKEWARNING;

#[cfg(any(target_os = "windows", test))]
fn classify_windows_error(code: i32, aborted: bool) -> TrashOutcome {
    if code == 0 && !aborted {
        return TrashOutcome::Moved;
    }
    match code {
        // ERROR_SHARING_VIOLATION (32), ERROR_LOCK_VIOLATION (33)
        32 | 33 => TrashOutcome::InUse,
        // ERROR_NOT_SUPPORTED (50)
        50 => TrashOutcome::NoTrash,
        _ if aborted => TrashOutcome::Failed("Recycle Bin operation was aborted".into()),
        _ => TrashOutcome::Failed(format!("Windows Recycle Bin failed (code 0x{code:x})")),
    }
}

#[cfg(any(target_os = "windows", test))]
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
struct WindowsShellOpResult {
    code: i32,
    aborted: bool,
}

#[cfg(any(target_os = "windows", test))]
fn parse_windows_drive_path(raw: &str) -> Option<(u8, String)> {
    // UNC shares have no Recycle Bin; refuse before calling SHFileOperationW so it can
    // never fall back to permanent deletion.
    if raw.starts_with(r"\\?\UNC\") || (raw.starts_with(r"\\") && !raw.starts_with(r"\\?\")) {
        return None;
    }
    let cleaned = raw.strip_prefix(r"\\?\").unwrap_or(raw);
    let drive_letter = cleaned.as_bytes().first().copied()?;
    if !drive_letter.is_ascii_alphabetic() || cleaned.as_bytes().get(1) != Some(&b':') {
        return None;
    }
    Some((drive_letter.to_ascii_uppercase(), cleaned.to_owned()))
}

#[cfg(any(target_os = "windows", test))]
fn encode_windows_from_list(paths: &[String]) -> Vec<u16> {
    let mut wide = Vec::new();
    for path in paths {
        wide.extend(path.encode_utf16());
        wide.push(0);
    }
    wide.push(0);
    wide
}

#[cfg(any(target_os = "windows", test))]
fn run_windows_batch<FQuery, FOp, FGone>(
    paths: &[&Path],
    owner_hwnd: usize,
    mut query_recycle_bin: FQuery,
    mut shell_delete: FOp,
    mut is_gone: FGone,
) -> Vec<TrashOutcome>
where
    FQuery: FnMut(u8) -> Option<i64>,
    FOp: FnMut(usize, &[String], &[u16]) -> WindowsShellOpResult,
    FGone: FnMut(&Path) -> bool,
{
    let mut outcomes: Vec<Option<TrashOutcome>> = vec![None; paths.len()];
    let mut before_by_drive = std::collections::HashMap::<u8, Option<i64>>::new();
    let mut valid_items: Vec<(usize, u8)> = Vec::new();
    let mut valid_cleaned = Vec::new();

    for (idx, path) in paths.iter().enumerate() {
        let raw = path.to_string_lossy();
        let Some((drive, cleaned)) = parse_windows_drive_path(&raw) else {
            outcomes[idx] = Some(TrashOutcome::NoTrash);
            continue;
        };
        let before = *before_by_drive
            .entry(drive)
            .or_insert_with(|| query_recycle_bin(drive));
        if before.is_none() {
            outcomes[idx] = Some(TrashOutcome::NoTrash);
            continue;
        }
        valid_items.push((idx, drive));
        valid_cleaned.push(cleaned);
    }

    if !valid_items.is_empty() {
        let from_wide = encode_windows_from_list(&valid_cleaned);
        let op_res = shell_delete(owner_hwnd, &valid_cleaned, &from_wide);
        let mut gone_by_drive = std::collections::HashMap::<u8, Vec<usize>>::new();
        for &(idx, drive) in &valid_items {
            if is_gone(paths[idx]) {
                gone_by_drive.entry(drive).or_default().push(idx);
            } else if op_res.code == 0 && !op_res.aborted {
                outcomes[idx] = Some(TrashOutcome::Failed(
                    "Windows Recycle Bin left the file in place".into(),
                ));
            } else {
                outcomes[idx] = Some(classify_windows_error(op_res.code, op_res.aborted));
            }
        }
        for (drive, gone_indices) in gone_by_drive {
            let before = before_by_drive.get(&drive).copied().flatten().unwrap_or(0);
            let moved_quota = match query_recycle_bin(drive) {
                Some(after) => after.saturating_sub(before).max(0) as usize,
                None => gone_indices.len(),
            };
            for (pos, idx) in gone_indices.into_iter().enumerate() {
                outcomes[idx] = Some(if pos < moved_quota {
                    TrashOutcome::Moved
                } else {
                    TrashOutcome::Deleted
                });
            }
        }
    }

    outcomes
        .into_iter()
        .map(|o| o.unwrap_or(TrashOutcome::NoTrash))
        .collect()
}

#[cfg(target_os = "windows")]
mod windows {
    use std::{ffi::c_void, path::Path};

    use super::{run_windows_batch, TrashOutcome, WindowsShellOpResult, WIN_TRASH_FLAGS};

    const FO_DELETE: u32 = 0x0003;
    const DRIVE_FIXED: u32 = 3;

    #[repr(C)]
    #[cfg_attr(target_pointer_width = "32", repr(packed(1)))]
    struct ShFileOpStructW {
        hwnd: *mut c_void,
        w_func: u32,
        p_from: *const u16,
        p_to: *const u16,
        f_flags: u16,
        f_any_operations_aborted: i32,
        h_name_mappings: *mut c_void,
        lpsz_progress_title: *const u16,
    }

    #[repr(C)]
    struct ShQueryRbInfo {
        cb_size: u32,
        i64_size: i64,
        i64_num_items: i64,
    }

    #[link(name = "shell32")]
    extern "system" {
        fn SHFileOperationW(lp_file_op: *mut ShFileOpStructW) -> i32;
        fn SHQueryRecycleBinW(
            psz_root_path: *const u16,
            p_sh_query_rb_info: *mut ShQueryRbInfo,
        ) -> i32;
    }

    #[link(name = "kernel32")]
    extern "system" {
        fn GetDriveTypeW(lp_root_path_name: *const u16) -> u32;
    }

    fn query_drive_recycle_bin_items(drive: u8) -> Option<i64> {
        let root_str = format!("{}:\\", drive as char);
        let root_wide: Vec<u16> = root_str.encode_utf16().chain(std::iter::once(0)).collect();
        // SAFETY: `root_wide` is NUL-terminated UTF-16; `rb_info` is initialized with its size.
        unsafe {
            if GetDriveTypeW(root_wide.as_ptr()) != DRIVE_FIXED {
                return None;
            }
            let mut rb_info = ShQueryRbInfo {
                cb_size: std::mem::size_of::<ShQueryRbInfo>() as u32,
                i64_size: 0,
                i64_num_items: 0,
            };
            if SHQueryRecycleBinW(root_wide.as_ptr(), &mut rb_info) != 0 {
                return None;
            }
            Some(rb_info.i64_num_items)
        }
    }

    pub(super) fn move_batch_to_trash(paths: &[&Path], owner_hwnd: usize) -> Vec<TrashOutcome> {
        run_windows_batch(
            paths,
            owner_hwnd,
            query_drive_recycle_bin_items,
            |hwnd, _cleaned, from_wide| {
                let mut op = ShFileOpStructW {
                    hwnd: hwnd as *mut c_void,
                    w_func: FO_DELETE,
                    p_from: from_wide.as_ptr(),
                    p_to: std::ptr::null(),
                    f_flags: WIN_TRASH_FLAGS,
                    f_any_operations_aborted: 0,
                    h_name_mappings: std::ptr::null_mut(),
                    lpsz_progress_title: std::ptr::null(),
                };
                // SAFETY: `from_wide` is double-NUL terminated UTF-16 and outlives `SHFileOperationW`.
                let code = unsafe { SHFileOperationW(&mut op) };
                WindowsShellOpResult {
                    code,
                    aborted: op.f_any_operations_aborted != 0,
                }
            },
            |path| {
                matches!(
                    std::fs::symlink_metadata(path),
                    Err(error) if error.kind() == std::io::ErrorKind::NotFound
                )
            },
        )
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn windows_trash_never_silently_deletes_for_good() {
        // Recycling must be requested, and Windows must ask before it would destroy a file
        // that cannot be recycled instead of answering "Yes" by itself.
        assert_ne!(WIN_TRASH_FLAGS & WIN_FOF_ALLOWUNDO, 0);
        assert_ne!(WIN_TRASH_FLAGS & WIN_FOF_WANTNUKEWARNING, 0);
        assert_eq!(WIN_FOF_WANTNUKEWARNING, 0x4000);
        // A "No" to that question comes back as an aborted operation: never Moved.
        assert!(matches!(
            classify_windows_error(0, true),
            TrashOutcome::Failed(_)
        ));
    }

    #[test]
    fn error_classifiers_map_no_trash_and_in_use_consistently() {
        assert_eq!(
            classify_macos_error("NSCocoaErrorDomain", 3328, "not supported"),
            TrashOutcome::NoTrash
        );
        assert_eq!(
            classify_macos_error("NSPOSIXErrorDomain", 45, "ENOTSUP"),
            TrashOutcome::NoTrash
        );
        assert_eq!(
            classify_macos_error("NSPOSIXErrorDomain", 16, "EBUSY"),
            TrashOutcome::InUse
        );
        assert!(matches!(
            classify_macos_error("NSCocoaErrorDomain", 513, "Permission denied"),
            TrashOutcome::Failed(msg) if msg.contains("Permission denied")
        ));

        assert_eq!(classify_windows_error(0, false), TrashOutcome::Moved);
        assert_eq!(classify_windows_error(32, false), TrashOutcome::InUse);
        assert_eq!(classify_windows_error(33, false), TrashOutcome::InUse);
        assert_eq!(classify_windows_error(50, false), TrashOutcome::NoTrash);
        assert!(matches!(
            classify_windows_error(0, true),
            TrashOutcome::Failed(_)
        ));
    }

    #[cfg(unix)]
    #[test]
    fn freedesktop_trash_moves_files_and_folders_with_valid_trashinfo_and_collision_suffix() {
        let dir = tempfile::tempdir().unwrap();
        let root = std::fs::canonicalize(dir.path()).unwrap();
        let trash_dir = root.join("Trash");

        let file1 = root.join("my photo.png");
        std::fs::write(&file1, b"first-copy").unwrap();
        assert_eq!(
            freedesktop::move_into_trash_dir(&file1, &trash_dir),
            TrashOutcome::Moved
        );
        assert!(!file1.exists());
        assert_eq!(
            std::fs::read(trash_dir.join("files/my photo.png")).unwrap(),
            b"first-copy"
        );
        let info1 = std::fs::read_to_string(trash_dir.join("info/my photo.png.trashinfo")).unwrap();
        assert!(info1.starts_with("[Trash Info]\nPath="), "{info1}");
        assert!(info1.contains("my%20photo.png"), "{info1}");
        assert!(info1.contains("\nDeletionDate="), "{info1}");

        // Trashing another file with the same name keeps both copies in Trash.
        std::fs::write(&file1, b"second-copy").unwrap();
        assert_eq!(
            freedesktop::move_into_trash_dir(&file1, &trash_dir),
            TrashOutcome::Moved
        );
        assert!(!file1.exists());
        assert_eq!(
            std::fs::read(trash_dir.join("files/my photo.png")).unwrap(),
            b"first-copy"
        );
        assert_eq!(
            std::fs::read(trash_dir.join("files/my photo.1.png")).unwrap(),
            b"second-copy"
        );
        assert!(trash_dir.join("info/my photo.1.png.trashinfo").is_file());

        // Image sequence folder moves intact as a single Trash entry.
        let seq = root.join("clip_4x.frames");
        std::fs::create_dir(&seq).unwrap();
        std::fs::write(seq.join("frame_000001.png"), b"frame1").unwrap();
        assert_eq!(
            freedesktop::move_into_trash_dir(&seq, &trash_dir),
            TrashOutcome::Moved
        );
        assert!(!seq.exists());
        assert_eq!(
            std::fs::read(trash_dir.join("files/clip_4x.frames/frame_000001.png")).unwrap(),
            b"frame1"
        );
    }

    #[cfg(unix)]
    #[test]
    fn freedesktop_trash_refuses_symlinked_trash_dir_and_leaves_source_untouched() {
        let dir = tempfile::tempdir().unwrap();
        let root = std::fs::canonicalize(dir.path()).unwrap();
        let real_target = root.join("elsewhere");
        std::fs::create_dir(&real_target).unwrap();
        let fake_trash = root.join("Trash");
        std::os::unix::fs::symlink(&real_target, &fake_trash).unwrap();

        let src = root.join("keep.png");
        std::fs::write(&src, b"untouched").unwrap();
        assert_eq!(
            freedesktop::move_into_trash_dir(&src, &fake_trash),
            TrashOutcome::NoTrash
        );
        assert_eq!(std::fs::read(&src).unwrap(), b"untouched");
    }

    #[test]
    fn windows_batch_passes_owner_hwnd_and_calls_shell_once_for_all_valid_paths() {
        let p1 = Path::new(r"\\?\C:\out\one.png");
        let p2 = Path::new(r"\\server\share\unc.png");
        let p3 = Path::new(r"C:\out\two.png");
        let expected_hwnd: usize = 0x1234_5678;

        let mut shell_calls = 0usize;
        let mut seen_hwnd = 0usize;
        let mut seen_paths: Vec<String> = Vec::new();
        let mut seen_from_wide: Vec<u16> = Vec::new();
        let c_items = std::cell::Cell::new(4i64);

        let outcomes = run_windows_batch(
            &[p1, p2, p3],
            expected_hwnd,
            |drive| (drive == b'C').then(|| c_items.get()),
            |hwnd, cleaned, from_wide| {
                shell_calls += 1;
                seen_hwnd = hwnd;
                seen_paths = cleaned.to_vec();
                seen_from_wide = from_wide.to_vec();
                c_items.set(c_items.get() + 2);
                WindowsShellOpResult {
                    code: 0,
                    aborted: false,
                }
            },
            |path| path == p1 || path == p3,
        );

        assert_eq!(
            shell_calls, 1,
            "Move all must prompt at most once per batch"
        );
        assert_eq!(seen_hwnd, expected_hwnd, "owner HWND must be forwarded");
        assert_eq!(
            seen_paths,
            vec![r"C:\out\one.png".to_owned(), r"C:\out\two.png".to_owned()]
        );
        // Double-NUL terminated UTF-16 pFrom list.
        assert!(seen_from_wide.ends_with(&[0, 0]));
        assert_eq!(
            outcomes,
            vec![
                TrashOutcome::Moved,
                TrashOutcome::NoTrash,
                TrashOutcome::Moved,
            ]
        );
    }

    #[test]
    fn windows_batch_single_abort_leaves_batch_failed_without_second_prompt() {
        let p1 = Path::new(r"D:\out\one.png");
        let p2 = Path::new(r"D:\out\two.png");
        let mut shell_calls = 0usize;

        let outcomes = run_windows_batch(
            &[p1, p2],
            0xABCD,
            |_| Some(0),
            |_hwnd, _cleaned, _from_wide| {
                shell_calls += 1;
                WindowsShellOpResult {
                    code: 0,
                    aborted: true,
                }
            },
            |_path| false,
        );

        assert_eq!(shell_calls, 1);
        assert!(outcomes
            .iter()
            .all(|o| matches!(o, TrashOutcome::Failed(msg) if msg.contains("aborted"))));
    }

    #[test]
    fn windows_permanent_delete_reports_deleted_not_moved() {
        let p_recycled = Path::new(r"C:\out\recycled.png");
        let p_nuked_1 = Path::new(r"D:\out\nuked1.png");
        let p_nuked_2 = Path::new(r"D:\out\nuked2.png");
        let c_items = std::cell::Cell::new(10i64);
        let d_items = 0i64;

        let outcomes = run_windows_batch(
            &[p_recycled, p_nuked_1, p_nuked_2],
            0x9999,
            |drive| match drive {
                b'C' => Some(c_items.get()),
                b'D' => Some(d_items),
                _ => None,
            },
            |_hwnd, _cleaned, _from_wide| {
                // C: grew by 1 item (recycled); D: stayed at 0 (permanently deleted after "Yes").
                c_items.set(c_items.get() + 1);
                WindowsShellOpResult {
                    code: 0,
                    aborted: false,
                }
            },
            |_path| true,
        );

        assert_eq!(
            outcomes,
            vec![
                TrashOutcome::Moved,
                TrashOutcome::Deleted,
                TrashOutcome::Deleted,
            ]
        );
    }
}
