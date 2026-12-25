//! What the host does when the window's web content process dies: WebKitGTK on Linux (GUI test
//! R2 A2-01, A2-02), WKWebView's WebContent process on macOS, WebView2's renderer on Windows
//! (platform audit PA-03). Each then leaves an empty or error page; Tauri has a hook only on
//! macOS (`on_web_content_process_terminate`), so Linux and Windows connect to the web view.
//!
//! - The first time, the host saves a crash report and reloads the page once.
//! - If the reloaded page dies again within `RELOAD_WINDOW`, the host stops reloading and says
//!   so in a native message: the same queue would only crash it again.
//! - On Windows, when WebView2's browser process itself ends, the page cannot be reloaded: the
//!   host says to open LocalSR again.
//! - On Linux it then also remembers that this version's window crashed in a loop. The next start of the
//!   same version shows colour fonts in black and white (a fontconfig rule for this process and
//!   the web process it starts), because a colour glyph (Fedora's COLRv1 emoji font with the
//!   pinned WebKitGTK's Skia) is the crash we know, and a queued file name or a saved name
//!   pattern would draw it again on every start. The next update starts normally again.
#![cfg_attr(not(target_os = "linux"), allow(dead_code))]

use serde::{Deserialize, Serialize};
use std::path::{Path, PathBuf};
use std::sync::Mutex;
use std::time::{Duration, Instant};

/// A crash this soon after the reload it caused counts as a loop.
pub const RELOAD_WINDOW: Duration = Duration::from_secs(60);
/// In the profile's `next` folder: which version's window crashed in a loop.
const MARKER: &str = "webview-crash.json";
/// In the profile's `next` folder: the fontconfig file the safe start uses.
const SAFE_FONTS_CONF: &str = "webview-safe-fonts.conf";
const SYSTEM_FONTS_CONF: &str = "/etc/fonts/fonts.conf";

/// Why the web process ended, as the web view reports it.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Termination {
    Crashed,
    OutOfMemory,
    /// The host asked for it (`webkit_web_view_terminate_web_process`); nothing to recover.
    ByHost,
    /// WebView2's browser process ended (Windows): the web view is gone, not only its page.
    #[cfg_attr(not(windows), allow(dead_code))]
    BrowserExited,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Response {
    /// Reload the page and tell the user it was reloaded.
    Reload,
    /// Leave the page and tell the user why: it died again right after a reload.
    GiveUp,
    /// Nothing can be reloaded; tell the user to open LocalSR again.
    Restart,
}

/// Decides, crash by crash, whether to reload. Lives as long as the window.
#[derive(Debug, Default)]
pub struct CrashGuard {
    last_reload: Option<Instant>,
    gave_up: bool,
}

/// The guard of the main window, the only web view LocalSR opens.
static MAIN_WINDOW: Mutex<CrashGuard> = Mutex::new(CrashGuard::new());

impl CrashGuard {
    pub const fn new() -> Self {
        Self {
            last_reload: None,
            gave_up: false,
        }
    }

    /// None for a termination that needs nothing (the host's own, or one during quit).
    pub fn on_termination(
        &mut self,
        reason: Termination,
        quitting: bool,
        now: Instant,
    ) -> Option<Response> {
        if quitting || reason == Termination::ByHost {
            return None;
        }
        if reason == Termination::BrowserExited {
            self.gave_up = true;
            return Some(Response::Restart);
        }
        if self
            .last_reload
            .is_some_and(|at| now.saturating_duration_since(at) < RELOAD_WINDOW)
        {
            self.gave_up = true;
            return Some(Response::GiveUp);
        }
        self.last_reload = Some(now);
        self.gave_up = false;
        Some(Response::Reload)
    }

    /// Whether the host left the page empty on purpose: nothing else may reload it then.
    pub fn gave_up(&self) -> bool {
        self.gave_up
    }
}

/// Whether the main window's page was left empty after a crash loop (macOS's focus repaint
/// must not reload it again).
#[cfg_attr(not(target_os = "macos"), allow(dead_code))]
pub fn main_window_gave_up() -> bool {
    MAIN_WINDOW
        .lock()
        .unwrap_or_else(|e| e.into_inner())
        .gave_up()
}

/// The web view that runs the window's page on this system.
const WEB_ENGINE: &str = if cfg!(target_os = "macos") {
    "WKWebView"
} else if cfg!(windows) {
    "WebView2"
} else {
    "WebKitGTK"
};

pub fn report_message(reason: Termination) -> String {
    match reason {
        Termination::Crashed => format!("The window's web content process crashed ({WEB_ENGINE})."),
        Termination::OutOfMemory => {
            format!("The window's web content process went over its memory limit ({WEB_ENGINE}).")
        }
        Termination::ByHost => "The window's web content process was ended by LocalSR.".into(),
        Termination::BrowserExited => {
            format!("The window's browser process ended ({WEB_ENGINE}).")
        }
    }
}

/// What a WebView2 `ProcessFailed` event means for the window. The kinds are
/// `COREWEBVIEW2_PROCESS_FAILED_KIND`: 0 browser process exited, 1 render process exited. The
/// others (an unresponsive page, a frame's, the GPU's or a utility process) WebView2 handles
/// by itself, or they leave the page running.
#[cfg(any(windows, test))]
pub fn webview2_termination(kind: i32) -> Option<Termination> {
    match kind {
        0 => Some(Termination::BrowserExited),
        1 => Some(Termination::Crashed),
        _ => None,
    }
}

#[derive(Debug, Default, Deserialize, Serialize)]
struct Marker {
    /// The app version whose window crashed again right after a reload.
    safe_fonts_for: String,
    /// Whether a start has told the user about the safe start yet.
    #[serde(default)]
    told: bool,
}

fn read_marker(next_root: &Path) -> Option<Marker> {
    serde_json::from_slice(&std::fs::read(next_root.join(MARKER)).ok()?).ok()
}

/// After a crash loop: the next start of this version uses the safe fonts.
pub fn remember_loop(next_root: &Path, version: &str) -> std::io::Result<()> {
    let marker = Marker {
        safe_fonts_for: version.to_owned(),
        told: false,
    };
    std::fs::write(
        next_root.join(MARKER),
        serde_json::to_vec(&marker).map_err(std::io::Error::other)?,
    )
}

/// Whether this start of `version` uses the safe fonts, and whether it should say so (the first
/// such start only). A marker from another version is removed: an update may have fixed it.
pub fn safe_start(next_root: &Path, version: &str) -> (bool, bool) {
    let Some(mut marker) = read_marker(next_root) else {
        return (false, false);
    };
    if marker.safe_fonts_for != version {
        let _ = std::fs::remove_file(next_root.join(MARKER));
        let _ = std::fs::remove_file(next_root.join(SAFE_FONTS_CONF));
        return (false, false);
    }
    let tell = !marker.told;
    if tell {
        marker.told = true;
        if let Ok(bytes) = serde_json::to_vec(&marker) {
            let _ = std::fs::write(next_root.join(MARKER), bytes);
        }
    }
    (true, tell)
}

/// The fontconfig file of a safe start: the configuration in use, without colour fonts.
pub fn safe_fonts_conf(base: &str) -> String {
    let base = base
        .replace('&', "&amp;")
        .replace('<', "&lt;")
        .replace('>', "&gt;");
    format!(
        "<?xml version=\"1.0\"?>\n\
         <!DOCTYPE fontconfig SYSTEM \"urn:fontconfig:fonts.dtd\">\n\
         <!-- Written by LocalSR after its window crashed twice in a row: colour fonts stay off\n     \
         until the next LocalSR version. -->\n\
         <fontconfig>\n  \
         <include ignore_missing=\"yes\">{base}</include>\n  \
         <selectfont>\n    \
         <rejectfont>\n      \
         <pattern><patelt name=\"color\"><bool>true</bool></patelt></pattern>\n    \
         </rejectfont>\n  \
         </selectfont>\n\
         </fontconfig>\n"
    )
}

/// The configuration the safe one includes: the user's `FONTCONFIG_FILE` if it is absolute,
/// otherwise the system's.
pub fn base_fonts_conf(configured: Option<&std::ffi::OsStr>) -> String {
    configured
        .map(PathBuf::from)
        .filter(|path| path.is_absolute())
        .and_then(|path| path.to_str().map(str::to_owned))
        .unwrap_or_else(|| SYSTEM_FONTS_CONF.to_owned())
}

pub const SAFE_START_NOTICE: &str = "LocalSR's window stopped working twice in a row last time. \
To keep that from happening again, LocalSR shows emoji and other colour symbols in black and \
white until the next update.";

/// The English of `native.webviewCrash.reloaded`, `.gaveUp`, `.gaveUpReopen` and
/// `.browserExited` (en.json).
pub const RELOADED_MESSAGE: &str =
    "LocalSR's window stopped working, so LocalSR reloaded it. Your queue was not changed.";
/// Linux: the next start uses the safe fonts (`apply_safe_start`).
pub const GAVE_UP_MESSAGE: &str = "LocalSR's window stopped working again right after it was \
reloaded, so LocalSR left it empty. Your queue was not changed. A colour emoji in a file name or \
a text field can cause this. Quit LocalSR and open it again: it then shows emoji in black and \
white until the next update.";
/// macOS and Windows, which have no safe start.
pub const GAVE_UP_REOPEN_MESSAGE: &str = "LocalSR's window stopped working again right after it \
was reloaded, so LocalSR left it empty. Your queue was not changed. Quit LocalSR and open it \
again.";
pub const BROWSER_EXITED_MESSAGE: &str = "LocalSR's window stopped working and cannot be \
reloaded. Your queue was not changed. Quit LocalSR and open it again.";

/// Run before anything starts GTK, WebKitGTK or another thread: on a safe start, point
/// fontconfig at the safe file. Returns the notice to show, on the first such start.
#[cfg(target_os = "linux")]
pub fn apply_safe_start(next_root: &Path) -> Option<String> {
    let (safe, tell) = safe_start(next_root, env!("CARGO_PKG_VERSION"));
    if !safe {
        return None;
    }
    let path = next_root.join(SAFE_FONTS_CONF);
    let configured = std::env::var_os("FONTCONFIG_FILE");
    // A second start would include its own file.
    let configured = configured.filter(|value| Path::new(value) != path);
    let conf = safe_fonts_conf(&base_fonts_conf(configured.as_deref()));
    if let Err(error) = std::fs::write(&path, conf) {
        eprintln!("LocalSR could not write {}: {error}", path.display());
        return None;
    }
    std::env::set_var("FONTCONFIG_FILE", &path);
    tell.then(|| SAFE_START_NOTICE.to_owned())
}

/// What the host does about one termination of the main window's web process: decide with
/// the window's guard, keep a crash report, then reload (`reload`) or say why it did not.
fn respond(
    app: &tauri::AppHandle,
    state: &crate::state::AppState,
    reason: Termination,
    reload: impl FnOnce(),
) {
    let quitting = state
        .worker
        .shutting_down
        .load(std::sync::atomic::Ordering::SeqCst);
    let response = MAIN_WINDOW
        .lock()
        .unwrap_or_else(|e| e.into_inner())
        .on_termination(reason, quitting, Instant::now());
    let Some(response) = response else {
        return;
    };
    let message = report_message(reason);
    eprintln!("LocalSR: {message} ({response:?})");
    let report = crate::crash_reports::CrashReport::new("web view", &message).with_job(state);
    crate::crash_reports::record(state, report);
    if response == Response::Reload {
        reload();
    }
    // The next start of this version draws no colour glyphs (`apply_safe_start`).
    #[cfg(target_os = "linux")]
    if response == Response::GiveUp {
        if let Err(error) = remember_loop(&state.paths.next_root, env!("CARGO_PKG_VERSION")) {
            eprintln!("LocalSR could not note the window crash: {error}");
        }
    }
    tell(app, state, response);
}

/// Watch the main window's web view for a dead web process.
#[cfg(target_os = "linux")]
pub fn watch_main_webview(app: &tauri::AppHandle, state: std::sync::Arc<crate::state::AppState>) {
    use tauri::Manager;
    use webkit2gtk::{WebProcessTerminationReason, WebViewExt};

    let Some(window) = app.get_webview_window("main") else {
        return;
    };
    let app = app.clone();
    let _ = window.with_webview(move |platform| {
        platform
            .inner()
            .connect_web_process_terminated(move |webview, reason| {
                let reason = match reason {
                    WebProcessTerminationReason::ExceededMemoryLimit => Termination::OutOfMemory,
                    WebProcessTerminationReason::TerminatedByApi => Termination::ByHost,
                    _ => Termination::Crashed,
                };
                respond(&app, &state, reason, || webview.reload());
            });
    });
}

/// Watch the main window's WebView2 for a renderer or browser process that ended.
#[cfg(windows)]
pub fn watch_main_webview(app: &tauri::AppHandle, state: std::sync::Arc<crate::state::AppState>) {
    use tauri::Manager;
    use webview2_com::{
        Microsoft::Web::WebView2::Win32::COREWEBVIEW2_PROCESS_FAILED_KIND,
        ProcessFailedEventHandler,
    };

    let Some(window) = app.get_webview_window("main") else {
        return;
    };
    let app = app.clone();
    let _ = window.with_webview(move |platform| {
        // SAFETY: `with_webview` runs this on the UI thread that owns the WebView2 objects,
        // and the handler WebView2 calls back runs on that thread too.
        let core = match unsafe { platform.controller().CoreWebView2() } {
            Ok(core) => core,
            Err(error) => {
                eprintln!("LocalSR could not watch the window's web view: {error}");
                return;
            }
        };
        let handler = ProcessFailedEventHandler::create(Box::new(move |webview, args| {
            let Some(args) = args else {
                return Ok(());
            };
            let mut kind = COREWEBVIEW2_PROCESS_FAILED_KIND::default();
            // SAFETY: `args` is the live event argument WebView2 passed in; `kind` outlives the call.
            unsafe { args.ProcessFailedKind(&mut kind)? };
            if let Some(reason) = webview2_termination(kind.0) {
                respond(&app, &state, reason, || {
                    if let Some(webview) = &webview {
                        // SAFETY: the web view that raised the event, on its own UI thread.
                        if let Err(error) = unsafe { webview.Reload() } {
                            eprintln!("LocalSR could not reload the window: {error}");
                        }
                    }
                });
            }
            Ok(())
        }));
        let mut token = 0_i64;
        // SAFETY: `core` and `handler` are live COM objects on the UI thread; `token` outlives
        // the call. The handler stays registered for the window's lifetime.
        if let Err(error) = unsafe { core.add_ProcessFailed(&handler, &mut token) } {
            eprintln!("LocalSR could not watch the window's web view: {error}");
        }
    });
}

/// macOS: Tauri's `on_web_content_process_terminate` hook, for the WebContent process.
#[cfg(target_os = "macos")]
pub fn web_content_terminated(webview: &tauri::Webview) {
    use tauri::Manager;

    let reload = || {
        if let Err(error) = webview.reload() {
            eprintln!("LocalSR could not reload the window: {error}");
        }
    };
    let app = webview.app_handle();
    match app.try_state::<std::sync::Arc<crate::state::AppState>>() {
        Some(state) => respond(app, &state, Termination::Crashed, reload),
        // Before setup has made the state: nothing to report or say yet, the guard still holds.
        None => {
            let response = MAIN_WINDOW
                .lock()
                .unwrap_or_else(|e| e.into_inner())
                .on_termination(Termination::Crashed, false, Instant::now());
            eprintln!(
                "LocalSR: {} ({response:?})",
                report_message(Termination::Crashed)
            );
            if response == Some(Response::Reload) {
                reload();
            }
        }
    }
}

/// The native message for `response`, in the window's language.
pub fn notice(response: Response) -> (&'static str, &'static str) {
    match response {
        Response::Reload => ("native.webviewCrash.reloaded", RELOADED_MESSAGE),
        Response::GiveUp if cfg!(target_os = "linux") => {
            ("native.webviewCrash.gaveUp", GAVE_UP_MESSAGE)
        }
        Response::GiveUp => ("native.webviewCrash.gaveUpReopen", GAVE_UP_REOPEN_MESSAGE),
        Response::Restart => ("native.webviewCrash.browserExited", BROWSER_EXITED_MESSAGE),
    }
}

fn tell(app: &tauri::AppHandle, state: &crate::state::AppState, response: Response) {
    use tauri_plugin_dialog::{DialogExt, MessageDialogKind};

    let (key, english) = notice(response);
    let message = state.native_strings_snapshot().get(key, english).to_owned();
    app.dialog()
        .message(message)
        .title("LocalSR")
        .kind(if response == Response::Reload {
            MessageDialogKind::Warning
        } else {
            MessageDialogKind::Error
        })
        .show(|_| {});
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_native_messages_default_to_their_english_catalog_text() {
        let en: serde_json::Value =
            serde_json::from_str(include_str!("../../src/locales/en.json")).unwrap();
        for response in [Response::Reload, Response::GiveUp, Response::Restart] {
            let (key, english) = notice(response);
            assert_eq!(en[key], english, "{key}");
        }
        assert_eq!(en["native.webviewCrash.gaveUp"], GAVE_UP_MESSAGE);
        assert_eq!(
            en["native.webviewCrash.gaveUpReopen"],
            GAVE_UP_REOPEN_MESSAGE
        );
    }

    #[test]
    fn a_reload_after_giving_up_clears_the_given_up_state() {
        let start = Instant::now();
        let mut guard = CrashGuard::new();
        assert!(!guard.gave_up());
        guard.on_termination(Termination::Crashed, false, start);
        assert!(!guard.gave_up());
        guard.on_termination(Termination::Crashed, false, start + Duration::from_secs(1));
        assert!(guard.gave_up());
        let later = start + RELOAD_WINDOW + Duration::from_secs(1);
        assert_eq!(
            guard.on_termination(Termination::Crashed, false, later),
            Some(Response::Reload)
        );
        assert!(!guard.gave_up());
    }

    #[test]
    fn a_lost_webview2_browser_process_asks_for_a_restart_and_reloads_nothing() {
        let now = Instant::now();
        let mut guard = CrashGuard::new();
        assert_eq!(
            guard.on_termination(Termination::BrowserExited, false, now),
            Some(Response::Restart)
        );
        assert!(guard.gave_up());
        assert_eq!(
            guard.on_termination(Termination::BrowserExited, true, now),
            None
        );
    }

    #[test]
    fn webview2_renderer_and_browser_exits_count_and_the_other_kinds_do_not() {
        assert_eq!(webview2_termination(0), Some(Termination::BrowserExited));
        assert_eq!(webview2_termination(1), Some(Termination::Crashed));
        // Unresponsive, frame renderer, utility, sandbox helper, GPU, plugin, unknown.
        for kind in 2..=9 {
            assert_eq!(webview2_termination(kind), None, "{kind}");
        }
    }

    #[test]
    fn the_report_names_this_systems_web_view() {
        let engine = if cfg!(target_os = "macos") {
            "WKWebView"
        } else if cfg!(windows) {
            "WebView2"
        } else {
            "WebKitGTK"
        };
        assert_eq!(
            report_message(Termination::Crashed),
            format!("The window's web content process crashed ({engine}).")
        );
    }

    #[test]
    fn the_first_crash_reloads_and_a_crash_right_after_the_reload_gives_up() {
        let start = Instant::now();
        let mut guard = CrashGuard::default();
        assert_eq!(
            guard.on_termination(Termination::Crashed, false, start),
            Some(Response::Reload)
        );
        assert_eq!(
            guard.on_termination(Termination::Crashed, false, start + Duration::from_secs(2)),
            Some(Response::GiveUp)
        );
        // It keeps giving up while the crashes come that fast; the reload time does not move.
        assert_eq!(
            guard.on_termination(
                Termination::OutOfMemory,
                false,
                start + Duration::from_secs(59)
            ),
            Some(Response::GiveUp)
        );
    }

    #[test]
    fn a_crash_long_after_the_reload_reloads_again() {
        let start = Instant::now();
        let mut guard = CrashGuard::default();
        assert_eq!(
            guard.on_termination(Termination::Crashed, false, start),
            Some(Response::Reload)
        );
        let later = start + RELOAD_WINDOW;
        assert_eq!(
            guard.on_termination(Termination::Crashed, false, later),
            Some(Response::Reload)
        );
        assert_eq!(
            guard.on_termination(Termination::Crashed, false, later + Duration::from_secs(1)),
            Some(Response::GiveUp)
        );
    }

    #[test]
    fn the_hosts_own_termination_and_one_during_quit_need_nothing() {
        let now = Instant::now();
        let mut guard = CrashGuard::default();
        assert_eq!(guard.on_termination(Termination::ByHost, false, now), None);
        assert_eq!(guard.on_termination(Termination::Crashed, true, now), None);
        // Neither counted as a reload.
        assert_eq!(
            guard.on_termination(Termination::Crashed, false, now),
            Some(Response::Reload)
        );
    }

    #[test]
    fn a_crash_loop_makes_the_next_start_of_that_version_safe_and_tells_once() {
        let dir = tempfile::tempdir().unwrap();
        assert_eq!(safe_start(dir.path(), "0.8.0"), (false, false));
        remember_loop(dir.path(), "0.8.0").unwrap();
        assert_eq!(safe_start(dir.path(), "0.8.0"), (true, true));
        assert_eq!(safe_start(dir.path(), "0.8.0"), (true, false));
        // Another loop tells again.
        remember_loop(dir.path(), "0.8.0").unwrap();
        assert_eq!(safe_start(dir.path(), "0.8.0"), (true, true));
    }

    #[test]
    fn another_version_starts_normally_and_drops_the_marker() {
        let dir = tempfile::tempdir().unwrap();
        remember_loop(dir.path(), "0.8.0").unwrap();
        std::fs::write(dir.path().join(SAFE_FONTS_CONF), "old").unwrap();
        assert_eq!(safe_start(dir.path(), "0.8.1"), (false, false));
        assert!(!dir.path().join(MARKER).exists());
        assert!(!dir.path().join(SAFE_FONTS_CONF).exists());
        assert_eq!(safe_start(dir.path(), "0.8.0"), (false, false));
    }

    #[test]
    fn a_damaged_marker_starts_normally() {
        let dir = tempfile::tempdir().unwrap();
        std::fs::write(dir.path().join(MARKER), "{not json").unwrap();
        assert_eq!(safe_start(dir.path(), "0.8.0"), (false, false));
    }

    // Fontconfig paths are Unix paths: on Windows "/nix/..." is not absolute, and the safe fonts
    // file is only written on Linux.
    #[cfg(unix)]
    #[test]
    fn the_safe_fonts_file_includes_the_configuration_in_use_and_rejects_colour_fonts() {
        assert_eq!(base_fonts_conf(None), "/etc/fonts/fonts.conf");
        assert_eq!(
            base_fonts_conf(Some(std::ffi::OsStr::new("relative.conf"))),
            "/etc/fonts/fonts.conf"
        );
        assert_eq!(
            base_fonts_conf(Some(std::ffi::OsStr::new("/nix/store/a&b/fonts.conf"))),
            "/nix/store/a&b/fonts.conf"
        );
        let conf = safe_fonts_conf("/nix/store/a&b/fonts.conf");
        assert!(conf
            .contains("<include ignore_missing=\"yes\">/nix/store/a&amp;b/fonts.conf</include>"));
        assert!(conf.contains(
            "<rejectfont>\n      <pattern><patelt name=\"color\"><bool>true</bool></patelt></pattern>"
        ));
        assert!(conf.starts_with("<?xml version=\"1.0\"?>\n<!DOCTYPE fontconfig"));
    }
}
