//! The Windows system folder (System32). Programs that LocalSR hands to cmd.exe or
//! to Explorer are named by their full path in it, so neither searches the folder
//! LocalSR was started from (a double-clicked video's folder) for a planted copy.

#[cfg(any(target_os = "windows", test))]
use std::ffi::OsString;
#[cfg(any(target_os = "windows", test))]
use std::path::PathBuf;

/// The default when Windows answers neither the API call nor `%SystemRoot%`.
#[cfg(any(target_os = "windows", test))]
const DEFAULT_SYSTEM_DIRECTORY: &str = r"C:\Windows\System32";

/// A plain local drive path such as `C:\Windows\System32`: a drive letter, a
/// colon and a backslash, and no `..` part. Relative, UNC and device paths are
/// not accepted, since a search there is what this module avoids.
#[cfg(any(target_os = "windows", test))]
fn is_local_drive_path(text: &str) -> bool {
    let bytes = text.as_bytes();
    bytes.len() > 3
        && bytes[0].is_ascii_alphabetic()
        && bytes[1] == b':'
        && (bytes[2] == b'\\' || bytes[2] == b'/')
        && !text.split(['\\', '/']).any(|part| part == "..")
}

/// System32 from the API answer, else `%SystemRoot%\System32`, else
/// `C:\Windows\System32`. Anything that is not a plain drive path is skipped.
#[cfg(any(target_os = "windows", test))]
pub(crate) fn system_directory_from(
    api: Option<OsString>,
    system_root: Option<OsString>,
) -> PathBuf {
    if let Some(text) = api.as_ref().and_then(|value| value.to_str()) {
        if is_local_drive_path(text) {
            return PathBuf::from(text.trim_end_matches(['\\', '/']));
        }
    }
    if let Some(text) = system_root.as_ref().and_then(|value| value.to_str()) {
        if is_local_drive_path(text) {
            return PathBuf::from(format!(r"{}\System32", text.trim_end_matches(['\\', '/'])));
        }
    }
    PathBuf::from(DEFAULT_SYSTEM_DIRECTORY)
}

/// This machine's System32 folder (`GetSystemDirectoryW`).
#[cfg(target_os = "windows")]
pub(crate) fn system_directory() -> PathBuf {
    use std::os::windows::ffi::OsStringExt;
    #[link(name = "kernel32")]
    unsafe extern "system" {
        fn GetSystemDirectoryW(buffer: *mut u16, size: u32) -> u32;
    }
    let mut buffer = vec![0_u16; 1024];
    // SAFETY: the buffer holds `buffer.len()` UTF-16 units and the call writes at
    // most that many; a larger answer (the size it needs) is treated as no answer.
    let written = unsafe { GetSystemDirectoryW(buffer.as_mut_ptr(), buffer.len() as u32) };
    let written = written as usize;
    let api =
        (written > 0 && written < buffer.len()).then(|| OsString::from_wide(&buffer[..written]));
    system_directory_from(api, std::env::var_os("SystemRoot"))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_api_answer_wins_and_loses_its_trailing_slash() {
        assert_eq!(
            system_directory_from(Some(r"D:\Win\System32\".into()), Some(r"C:\Windows".into())),
            PathBuf::from(r"D:\Win\System32")
        );
    }

    #[test]
    fn system_root_is_the_fallback_and_relative_or_unc_values_are_refused() {
        assert_eq!(
            system_directory_from(None, Some(r"E:\Windows".into())),
            PathBuf::from(r"E:\Windows\System32")
        );
        for refused in [
            "System32",
            r".\System32",
            r"\\server\share\Windows",
            r"\\?\C:\Windows",
            r"C:\Users\me\..\..\Windows",
            "C:",
            "",
        ] {
            assert_eq!(
                system_directory_from(Some(refused.into()), Some(refused.into())),
                PathBuf::from(DEFAULT_SYSTEM_DIRECTORY),
                "{refused}"
            );
        }
    }
}
