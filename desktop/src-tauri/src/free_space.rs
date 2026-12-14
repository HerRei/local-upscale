//! Volume free-space query.
//!
//! On macOS, `statvfs` (`fs2::available_space`) excludes purgeable space that APFS
//! frees on demand (Time Machine local snapshots, caches). Finder and System Settings
//! report `kCFURLVolumeAvailableCapacityForImportantUsageKey`, which includes that
//! reclaimable space for user-initiated work.

use std::path::Path;

/// Available bytes on the volume holding `path`.
///
/// On macOS this returns the volume's available capacity for important usage when it is
/// larger than `fs2::available_space`, falling back to `fs2::available_space` on any
/// error, non-positive result, or smaller value. On other platforms it delegates to
/// `fs2::available_space`.
pub fn available(path: &Path) -> std::io::Result<u64> {
    let statvfs_free = fs2::available_space(path)?;
    #[cfg(target_os = "macos")]
    let free = combine_available(statvfs_free, macos_important_usage(path));
    #[cfg(not(target_os = "macos"))]
    let free = statvfs_free;
    Ok(free)
}

#[cfg(target_os = "macos")]
fn combine_available(statvfs_free: u64, important: Option<u64>) -> u64 {
    match important.filter(|&n| n > 0) {
        Some(n) => n.max(statvfs_free),
        None => statvfs_free,
    }
}

#[cfg(target_os = "macos")]
fn macos_important_usage(path: &Path) -> Option<u64> {
    use std::ptr;

    use core_foundation::{
        base::{Boolean, CFType, CFTypeRef, TCFType},
        number::CFNumber,
        string::CFStringRef,
        url::{CFURLRef, CFURL},
    };

    extern "C" {
        static kCFURLVolumeAvailableCapacityForImportantUsageKey: CFStringRef;
        fn CFURLCopyResourcePropertyForKey(
            url: CFURLRef,
            key: CFStringRef,
            property_value_type_ref_ptr: *mut CFTypeRef,
            error: *mut CFTypeRef,
        ) -> Boolean;
    }

    let url = CFURL::from_path(path, path.is_dir())?;
    let mut value_ref: CFTypeRef = ptr::null();
    let mut error_ref: CFTypeRef = ptr::null();
    // SAFETY: `url` is a valid CFURL, `kCFURLVolumeAvailableCapacityForImportantUsageKey` is
    // a CoreFoundation constant string (macOS 10.13+), and `value_ref` / `error_ref` follow
    // the Copy/Create rule so any non-null out-pointer is owned and released via `CFType`.
    let ok = unsafe {
        CFURLCopyResourcePropertyForKey(
            url.as_concrete_TypeRef(),
            kCFURLVolumeAvailableCapacityForImportantUsageKey,
            &mut value_ref,
            &mut error_ref,
        )
    };
    if !error_ref.is_null() {
        let _error = unsafe { CFType::wrap_under_create_rule(error_ref) };
    }
    if value_ref.is_null() {
        return None;
    }
    let value = unsafe { CFType::wrap_under_create_rule(value_ref) };
    if ok == 0 {
        return None;
    }
    let bytes = value.downcast::<CFNumber>()?.to_i64()?;
    u64::try_from(bytes).ok().filter(|&n| n > 0)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn test_anchor() -> std::path::PathBuf {
        directories::BaseDirs::new()
            .map(|dirs| dirs.home_dir().to_path_buf())
            .unwrap_or_else(std::env::temp_dir)
    }

    /// Other processes write while the test runs, so the two reads may differ a little.
    const DRIFT: u64 = 1_000_000_000;

    #[test]
    fn available_is_at_least_statvfs() {
        let anchor = test_anchor();
        let statvfs = fs2::available_space(&anchor).expect("statvfs available_space");
        let reported = available(&anchor).expect("free_space::available");
        assert!(
            reported.saturating_add(DRIFT) >= statvfs,
            "free_space::available ({reported}) should be >= fs2::available_space ({statvfs})"
        );
    }

    // Windows answers for the drive the path would be on, so a missing folder still has a
    // free-space figure there; statvfs on macOS and Linux needs the path to exist.
    #[cfg(not(windows))]
    #[test]
    fn missing_path_returns_error() {
        let missing = Path::new("/nonexistent_localsr_free_space_probe_path");
        assert!(available(missing).is_err());
    }

    #[cfg(target_os = "macos")]
    #[test]
    fn combine_available_takes_larger_of_important_and_statvfs() {
        assert_eq!(combine_available(200, Some(100)), 200);
        assert_eq!(combine_available(200, Some(500)), 500);
        assert_eq!(combine_available(200, Some(0)), 200);
        assert_eq!(combine_available(200, None), 200);
    }

    #[cfg(target_os = "macos")]
    #[test]
    fn macos_important_usage_returns_positive_capacity() {
        let anchor = test_anchor();
        let important = macos_important_usage(&anchor).expect("CoreFoundation important usage");
        let reported = available(&anchor).expect("free_space::available");
        let statvfs = fs2::available_space(&anchor).expect("fs2::available_space");
        assert!(important > 0);
        assert!(reported > 0);
        println!(
            "Rust home free space: statvfs={statvfs} ({:.2} GB), available={reported} ({:.2} GB), important_usage={important} ({:.2} GB)",
            statvfs as f64 / 1e9,
            reported as f64 / 1e9,
            important as f64 / 1e9,
        );
    }
}
