//! Test helper: give a file a model-sized length without using disk.
//!
//! On Linux and macOS `File::set_len` makes a sparse file. On NTFS it reserves the real
//! clusters, so a few GB per test state fills a hosted runner when tests run in parallel.
//! The code under test checks only the metadata length, so on Windows the file is marked
//! sparse first (FSCTL_SET_SPARSE).

use std::fs::File;
use std::io;

pub(crate) trait SparseLen {
    fn set_sparse_len(&self, size: u64) -> io::Result<()>;
}

impl SparseLen for File {
    fn set_sparse_len(&self, size: u64) -> io::Result<()> {
        #[cfg(windows)]
        mark_sparse(self)?;
        self.set_len(size)
    }
}

#[cfg(windows)]
fn mark_sparse(file: &File) -> io::Result<()> {
    use std::os::windows::io::AsRawHandle;

    unsafe extern "system" {
        fn DeviceIoControl(
            device: *mut core::ffi::c_void,
            code: u32,
            input: *const core::ffi::c_void,
            input_len: u32,
            output: *mut core::ffi::c_void,
            output_len: u32,
            returned: *mut u32,
            overlapped: *mut core::ffi::c_void,
        ) -> i32;
    }
    const FSCTL_SET_SPARSE: u32 = 0x0009_00C4;

    let mut returned = 0u32;
    // SAFETY: the handle is valid for the lifetime of `file`; a null input buffer means
    // "set sparse" (the default FILE_SET_SPARSE_BUFFER value is TRUE); no overlapped I/O.
    let ok = unsafe {
        DeviceIoControl(
            file.as_raw_handle(),
            FSCTL_SET_SPARSE,
            core::ptr::null(),
            0,
            core::ptr::null_mut(),
            0,
            &mut returned,
            core::ptr::null_mut(),
        )
    };
    if ok == 0 {
        return Err(io::Error::last_os_error());
    }
    Ok(())
}
