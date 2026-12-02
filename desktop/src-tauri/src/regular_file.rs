//! Opening a file that a request or the plugin token names: only a plain (regular) file, never
//! through a link, and never waiting on a FIFO or a device (`docs/design/adobe-plugins.md`,
//! "Security").

use std::{
    fs::{self, File, OpenOptions},
    io::{Error, ErrorKind, Result},
    path::Path,
};

/// `path` opened for reading, when it names a regular file. The name is checked first without
/// following a link, then opened without following one and without waiting (macOS, Linux:
/// `O_NOFOLLOW | O_NONBLOCK`; Windows: the reparse point itself), and the opened file is
/// checked again: a FIFO, a device, a link or a reparse point is refused.
pub fn open(path: &Path) -> Result<File> {
    if !fs::symlink_metadata(path)?.file_type().is_file() {
        return Err(not_regular());
    }
    let mut options = OpenOptions::new();
    options.read(true);
    #[cfg(any(target_os = "macos", target_os = "linux"))]
    {
        use std::os::unix::fs::OpenOptionsExt;
        options.custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK);
    }
    #[cfg(windows)]
    {
        use std::os::windows::fs::OpenOptionsExt;
        const FILE_FLAG_OPEN_REPARSE_POINT: u32 = 0x0020_0000;
        options.custom_flags(FILE_FLAG_OPEN_REPARSE_POINT);
    }
    let file = options.open(path)?;
    let opened = file.metadata()?;
    if !opened.is_file() || is_reparse_point(&opened) {
        return Err(not_regular());
    }
    Ok(file)
}

fn not_regular() -> Error {
    Error::new(ErrorKind::InvalidInput, "not a regular file")
}

#[cfg(windows)]
fn is_reparse_point(metadata: &fs::Metadata) -> bool {
    use std::os::windows::fs::MetadataExt;
    const FILE_ATTRIBUTE_REPARSE_POINT: u32 = 0x400;
    metadata.file_attributes() & FILE_ATTRIBUTE_REPARSE_POINT != 0
}

#[cfg(not(windows))]
fn is_reparse_point(_metadata: &fs::Metadata) -> bool {
    false
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_regular_file_opens_and_a_folder_or_missing_file_does_not() {
        let folder = tempfile::tempdir().unwrap();
        let file = folder.path().join("a.localsr-run");
        fs::write(&file, b"{}").unwrap();
        assert!(open(&file).is_ok());
        assert!(open(folder.path()).is_err());
        assert!(open(&folder.path().join("missing")).is_err());
    }

    #[cfg(unix)]
    #[test]
    fn a_fifo_or_a_link_is_refused_without_waiting() {
        let folder = tempfile::tempdir().unwrap();
        let fifo = folder.path().join("queued.localsr-run");
        let name = std::ffi::CString::new(fifo.to_str().unwrap()).unwrap();
        // SAFETY: a valid C string and mode; mkfifo has no other preconditions.
        assert_eq!(unsafe { libc::mkfifo(name.as_ptr(), 0o600) }, 0);
        let (send, receive) = std::sync::mpsc::channel();
        std::thread::spawn(move || {
            let _ = send.send(open(&fifo).is_err());
        });
        assert_eq!(
            receive.recv_timeout(std::time::Duration::from_secs(5)),
            Ok(true),
            "opening a FIFO waited or succeeded"
        );
        let target = folder.path().join("target");
        fs::write(&target, b"{}").unwrap();
        let link = folder.path().join("link.localsr-run");
        std::os::unix::fs::symlink(&target, &link).unwrap();
        assert!(open(&link).is_err());
    }
}
