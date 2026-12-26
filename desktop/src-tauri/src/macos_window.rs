//! macOS window-restoration and WKWebView lifecycle safeguards.
//!
//! Tauri creates its `NSWindow` dynamically in Rust without `NSWindowRestoration`.
//! If AppKit's `NSPersistentUIManager` restores a saved Fullscreen Space on login
//! (`_reopenWindowsAsNecessaryIncludingRestorableState:` -> `com.apple.dock.fullscreen`),
//! AppKit allocates an unlinked fullscreen Space (`window=0x0`) that renders as a solid
//! black screen when activated. In addition, if macOS suspends or terminates the
//! `com.apple.WebKit.WebContent` helper while the window is hidden or occluded, the
//! `WKWebView` layer tree must be reloaded or marked dirty on focus.

#[cfg(any(target_os = "macos", test))]
use std::path::{Path, PathBuf};

#[cfg(any(target_os = "macos", test))]
fn saved_state_dir_for(home_dir: &Path, bundle_id: &str) -> Option<PathBuf> {
    let trimmed = bundle_id.trim();
    if trimmed.is_empty()
        || trimmed.contains('/')
        || trimmed.contains('\\')
        || trimmed.contains("..")
    {
        return None;
    }
    Some(
        home_dir
            .join("Library")
            .join("Saved Application State")
            .join(format!("{trimmed}.savedState")),
    )
}

/// Disable AppKit persistent window/fullscreen Space restoration before `NSApplication` starts,
/// and remove any stale `.savedState` archive left by earlier launches.
#[cfg(target_os = "macos")]
pub(crate) fn disable_state_restoration(bundle_id: &str) {
    use directories::BaseDirs;
    use objc2::{
        msg_send,
        runtime::{AnyClass, AnyObject, Bool},
    };
    use objc2_foundation::ns_string;

    if let Some(base) = BaseDirs::new() {
        if let Some(saved_dir) = saved_state_dir_for(base.home_dir(), bundle_id) {
            if saved_dir.exists() {
                let _ = std::fs::remove_dir_all(&saved_dir);
            }
        }
    }

    // SAFETY: `NSUserDefaults.standardUserDefaults` is thread-safe and safe to call before
    // `NSApplication` initializes; keys are static `NSString` literals.
    unsafe {
        if let Some(cls) = AnyClass::get(c"NSUserDefaults") {
            let defaults: *mut AnyObject = msg_send![cls, standardUserDefaults];
            if !defaults.is_null() {
                let _: () = msg_send![defaults, setBool: Bool::YES, forKey: ns_string!("ApplePersistenceIgnoreState")];
                let _: () = msg_send![defaults, setBool: Bool::NO, forKey: ns_string!("NSQuitAlwaysKeepsWindows")];
            }
        }
    }
}

/// Route AppKit's menu and Dock quit through the same Tauri exit request as the tray.
#[cfg(target_os = "macos")]
pub(crate) fn route_native_quit(app: &tauri::AppHandle) {
    use objc2::{
        ffi::class_addMethod,
        msg_send,
        runtime::{AnyClass, AnyObject, Imp, Sel},
        sel,
    };
    use std::sync::OnceLock;

    static APP: OnceLock<tauri::AppHandle> = OnceLock::new();

    unsafe extern "C-unwind" fn should_terminate(_: &AnyObject, _: Sel, _: &AnyObject) -> usize {
        if let Some(app) = APP.get() {
            app.exit(0);
            // The Tauri event loop handles the quit request asynchronously.
            0 // NSTerminateCancel
        } else {
            1 // NSTerminateNow
        }
    }

    // SAFETY: Setup runs on the main thread with Tao's delegate installed. The
    // method uses AppKit's NSUInteger return and its one NSApplication argument.
    unsafe {
        let Some(class) = AnyClass::get(c"NSApplication") else {
            return;
        };
        let application: *mut AnyObject = msg_send![class, sharedApplication];
        let Some(application) = application.as_ref() else {
            return;
        };
        let delegate: *mut AnyObject = msg_send![application, delegate];
        let Some(delegate) = delegate.as_ref() else {
            return;
        };
        let _ = APP.set(app.clone());
        let implementation = std::mem::transmute::<
            unsafe extern "C-unwind" fn(&AnyObject, Sel, &AnyObject) -> usize,
            Imp,
        >(should_terminate);
        if class_addMethod(
            std::ptr::from_ref(delegate.class()).cast_mut(),
            sel!(applicationShouldTerminate:),
            implementation,
            c"Q@:@".as_ptr(),
        )
        .as_bool()
        {
            // Refresh AppKit's cached delegate capabilities. Tao owns the delegate.
            let _: () = msg_send![application, setDelegate: std::ptr::null::<AnyObject>()];
            let _: () = msg_send![application, setDelegate: delegate];
        } else {
            eprintln!("LocalSR could not install the macOS quit guard.");
        }
    }
}

/// Mark the main `NSWindow` non-restorable and opt `NSApplication` out of `loginwindow`
/// auto-relaunch so reboots never spawn an orphaned fullscreen Space.
#[cfg(target_os = "macos")]
pub(crate) fn configure_main_window(app: &tauri::AppHandle) {
    use objc2::{
        msg_send,
        runtime::{AnyClass, AnyObject, Bool},
    };
    use tauri::Manager;

    // SAFETY: `.setup(...)` runs on the macOS main thread after `NSApplication` exists.
    unsafe {
        if let Some(app_cls) = AnyClass::get(c"NSApplication") {
            let ns_app: *mut AnyObject = msg_send![app_cls, sharedApplication];
            if !ns_app.is_null() {
                let _: () = msg_send![ns_app, disableRelaunchOnLogin];
            }
        }
        if let Some(window) = app.get_webview_window("main") {
            if let Ok(ns_window_ptr) = window.ns_window() {
                let ns_window = ns_window_ptr.cast::<AnyObject>();
                if !ns_window.is_null() {
                    let _: () = msg_send![ns_window, setRestorable: Bool::NO];
                }
            }
        }
    }
}

/// Ensure the main `WKWebView` repaints after occlusion/sleep and reloads if its
/// `WebContent` process died and left an empty page.
#[cfg(target_os = "macos")]
pub(crate) fn recover_or_repaint_main_webview(app: &tauri::AppHandle) {
    use objc2::{
        msg_send,
        runtime::{AnyObject, Bool},
    };
    use objc2_foundation::NSString;
    use tauri::Manager;

    let Some(window) = app.get_webview_window("main") else {
        return;
    };
    let _ = window.with_webview(|webview| {
        // SAFETY: `with_webview` executes on the main thread with valid `WKWebView` and `NSWindow` pointers.
        unsafe {
            let wk_webview = webview.inner().cast::<AnyObject>();
            if !wk_webview.is_null() {
                let loading: Bool = msg_send![wk_webview, isLoading];
                // After a crash loop the page stays empty on purpose (webview_recovery.rs).
                if !loading.as_bool() && !crate::webview_recovery::main_window_gave_up() {
                    let url: *mut AnyObject = msg_send![wk_webview, URL];
                    let title: *const NSString = msg_send![wk_webview, title];
                    let title_empty = title.is_null() || (*title).is_empty();
                    if url.is_null() || title_empty {
                        eprintln!("LocalSR webview had empty document on focus; reloading");
                        let _: *mut AnyObject = msg_send![wk_webview, reload];
                        return;
                    }
                }
                let _: () = msg_send![wk_webview, setNeedsDisplay: Bool::YES];
            }
            let ns_window = webview.ns_window().cast::<AnyObject>();
            if !ns_window.is_null() {
                let _: () = msg_send![ns_window, displayIfNeeded];
            }
        }
    });
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn resolves_saved_state_directory_safely() {
        let home = Path::new("/Users/tester");
        assert_eq!(
            saved_state_dir_for(home, "com.localsr.desktop.next"),
            Some(PathBuf::from(
                "/Users/tester/Library/Saved Application State/com.localsr.desktop.next.savedState"
            ))
        );
        assert_eq!(saved_state_dir_for(home, ""), None);
        assert_eq!(saved_state_dir_for(home, "../escape"), None);
        assert_eq!(saved_state_dir_for(home, "bad/id"), None);
    }
}
