//! MSIX installs update the host and engine together through Windows.
//! Detect package identity as well as the build feature so wrapping a direct
//! build in MSIX cannot accidentally enable its external updater.
//!
//! A Flatpak is managed the same way: Flathub updates the host and the engine
//! together, the sandbox is read-only below `/app`, and downloading executables
//! (the GPU engines, an in-app updater) is not offered inside it.

use std::ffi::OsStr;

/// The sandbox Flatpak sets up: `FLATPAK_ID` in the environment, and `/.flatpak-info`
/// in the root. Either is enough; both are absent everywhere else.
fn flatpak_from(app_id: Option<&OsStr>, info_file_exists: bool) -> bool {
    app_id.is_some_and(|id| !id.is_empty()) || info_file_exists
}

pub fn is_flatpak() -> bool {
    cfg!(target_os = "linux")
        && flatpak_from(
            std::env::var_os("FLATPAK_ID").as_deref(),
            std::path::Path::new("/.flatpak-info").exists(),
        )
}

/// The application ID Flatpak gave this process, when it runs in one.
pub fn flatpak_app_id() -> Option<String> {
    if !is_flatpak() {
        return None;
    }
    std::env::var("FLATPAK_ID").ok().filter(|id| !id.is_empty())
}

/// Any one of these hands app and engine updates to a store: the Store build, an MSIX
/// package identity, or a Flatpak sandbox.
fn managed_from(store_build: bool, package_identity: bool, flatpak: bool) -> bool {
    store_build || package_identity || flatpak
}

pub fn managed_by_store() -> bool {
    managed_from(
        cfg!(feature = "microsoft-store"),
        package_identity().is_some(),
        is_flatpak(),
    )
}

/// What the person sees as the place that updates this installation.
pub fn store_name() -> &'static str {
    if is_flatpak() {
        "Flathub"
    } else {
        "Microsoft Store"
    }
}

/// The page that opens for "updates". Flatpak updates arrive through the software
/// centre, which this sandbox cannot start, so the app's Flathub page opens in the
/// browser through the OpenURI portal.
pub fn store_updates_target() -> String {
    updates_target_for(flatpak_app_id().as_deref())
}

fn updates_target_for(flatpak_id: Option<&str>) -> String {
    match flatpak_id {
        Some(id) => format!("https://flathub.org/apps/{id}"),
        None => "ms-windows-store://downloadsandupdates".into(),
    }
}

pub fn profile_version() -> String {
    let version = env!("CARGO_PKG_VERSION");
    // A Store package may update its engine without changing the UI version.
    // Its full identity includes the four-part package version.
    package_identity().map_or_else(
        || version.into(),
        |identity| format!("{version}@{identity}"),
    )
}

#[cfg(not(windows))]
pub fn package_identity() -> Option<String> {
    None
}

#[cfg(windows)]
pub fn package_identity() -> Option<String> {
    #[link(name = "kernel32")]
    extern "system" {
        fn GetCurrentPackageFullName(length: *mut u32, name: *mut u16) -> i32;
    }
    let mut length = 0;
    // The first call obtains the UTF-16 buffer size, including its terminator.
    if unsafe { GetCurrentPackageFullName(&mut length, std::ptr::null_mut()) } != 122 || length == 0
    {
        return None;
    }
    let mut name = vec![0u16; length as usize];
    if unsafe { GetCurrentPackageFullName(&mut length, name.as_mut_ptr()) } != 0 {
        return None;
    }
    Some(String::from_utf16_lossy(
        &name[..length.saturating_sub(1) as usize],
    ))
}

pub fn require_direct_updates() -> crate::error::AppResult<()> {
    if managed_by_store() {
        return Err(crate::error::AppError::Validation(format!(
            "This installation receives app and engine updates through {}.",
            store_name()
        )));
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use std::ffi::OsStr;

    #[test]
    fn flatpak_is_the_environment_id_or_the_info_file() {
        assert!(super::flatpak_from(
            Some(OsStr::new("com.localsr.LocalSR")),
            false
        ));
        assert!(super::flatpak_from(None, true));
        assert!(!super::flatpak_from(None, false));
        assert!(!super::flatpak_from(Some(OsStr::new("")), false));
    }

    #[test]
    fn a_flatpak_is_managed_like_a_store_install() {
        assert!(super::managed_from(false, false, true));
        assert!(super::managed_from(true, false, false));
        assert!(super::managed_from(false, true, false));
        assert!(!super::managed_from(false, false, false));
    }

    #[test]
    fn flatpak_updates_open_the_flathub_page_and_never_a_store_scheme() {
        assert_eq!(
            super::updates_target_for(Some("com.localsr.LocalSR")),
            "https://flathub.org/apps/com.localsr.LocalSR"
        );
        assert!(super::updates_target_for(None).starts_with("ms-windows-store:"));
    }

    #[test]
    fn a_direct_install_is_not_flatpak() {
        // Test hosts are not Flatpak sandboxes.
        if std::env::var_os("FLATPAK_ID").is_none()
            && !std::path::Path::new("/.flatpak-info").exists()
        {
            assert!(!super::is_flatpak());
            assert!(super::flatpak_app_id().is_none());
            assert_eq!(super::store_name(), "Microsoft Store");
        }
    }
    #[test]
    fn store_build_rejects_direct_updates_even_without_package_identity() {
        if cfg!(feature = "microsoft-store") {
            assert!(super::managed_by_store());
            assert!(super::require_direct_updates().is_err());
        } else if super::package_identity().is_none() {
            assert!(!super::managed_by_store());
            assert!(super::require_direct_updates().is_ok());
        }
    }
}
