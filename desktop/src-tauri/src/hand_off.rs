//! What start-up does when the single-instance plugin cannot pass this launch to the
//! instance that holds its D-Bus name (#203).
//!
//! The plugin only fails this way on Linux: the name is taken, but forwarding the
//! arguments fails, most often with `NoReply` because the owner died during the call.
//! The app cannot simply be built again in the same process: Tauri creates the GTK
//! event loop before it initialises plugins, and a second event loop fails because the
//! first one already exported `org.gtk.Application` on the session bus. So this process
//! starts its own executable again, once, in place. By then a dead owner has lost the
//! name, and the new process either becomes the instance or hands off normally.
//!
//! If the restarted process fails the same way, the name has an owner again that does
//! not take the hand-off. Starting without the plugin would then run two hosts on one
//! profile, and the second one marks the first one's running jobs as interrupted when it
//! opens the queue. So it stops with a message instead.

use std::ffi::OsStr;

/// Set on the restarted process only, and removed again before anything else runs.
const RESTARTED: &str = "LOCALSR_HAND_OFF_RESTARTED";

#[derive(Debug, PartialEq, Eq)]
pub enum Recovery {
    /// Start this executable again in place of this process.
    Restart,
    /// Stop without opening the profile.
    Stop,
}

/// Whether a build error is the plugin failing to reach the instance that holds the name.
pub fn is_hand_off_failure(error: &tauri::Error) -> bool {
    matches!(error, tauri::Error::PluginInitialization(plugin, _) if plugin == "single-instance")
}

/// Restart once where a restart is possible; a second failure stops.
pub fn recovery(can_restart: bool, restarted: bool) -> Recovery {
    if can_restart && !restarted {
        Recovery::Restart
    } else {
        Recovery::Stop
    }
}

/// Whether this process is the restart. Removes the marker, so that nothing this process
/// starts later (the engine, an updated LocalSR) inherits it.
pub fn take_restarted_marker() -> bool {
    let restarted = is_marker(std::env::var_os(RESTARTED).as_deref());
    std::env::remove_var(RESTARTED);
    restarted
}

fn is_marker(value: Option<&OsStr>) -> bool {
    value.is_some_and(|value| value == "1")
}

/// The same executable with the same arguments, working directory and environment, plus
/// the marker. Inside an AppImage the executable is `$APPDIR/usr/bin/…` and the
/// environment already holds what AppRun set (LD_LIBRARY_PATH, the GTK and GStreamer
/// hooks), so it is run directly rather than through AppRun or the AppImage file.
#[cfg(unix)]
#[cfg_attr(not(target_os = "linux"), allow(dead_code))]
fn restart_command(
    executable: &std::path::Path,
    arguments: &[std::ffi::OsString],
) -> std::process::Command {
    use std::os::unix::process::CommandExt;

    let mut command = std::process::Command::new(executable);
    if let Some((first, rest)) = arguments.split_first() {
        command.arg0(first).args(rest);
    }
    command.env(RESTARTED, "1");
    command
}

/// Replace this process with a fresh start of LocalSR. Returns only if that fails.
///
/// `exec` keeps the process ID, so an AppImage's runtime, which waits for this process
/// before it unmounts the image, keeps `$APPDIR` mounted.
#[cfg(target_os = "linux")]
pub fn restart() -> std::io::Error {
    use std::os::unix::process::CommandExt;

    // `/proc/self/exe` still runs a binary an update replaced, but would name the
    // process "exe"; the resolved path keeps its name while it exists.
    let executable = std::env::current_exe()
        .ok()
        .filter(|path| path.is_file())
        .unwrap_or_else(|| "/proc/self/exe".into());
    let arguments = std::env::args_os().collect::<Vec<_>>();
    restart_command(&executable, &arguments).exec()
}

#[cfg(not(target_os = "linux"))]
pub fn restart() -> std::io::Error {
    std::io::Error::new(
        std::io::ErrorKind::Unsupported,
        "LocalSR restarts itself only on Linux",
    )
}

/// Only Linux reaches this: elsewhere the plugin never returns an error.
pub const CAN_RESTART: bool = cfg!(target_os = "linux");

#[cfg(test)]
mod tests {
    use super::*;
    #[cfg(unix)]
    use std::ffi::OsString;

    fn plugin_error(plugin: &str) -> tauri::Error {
        tauri::Error::PluginInitialization(
            plugin.into(),
            "failed to forward arguments to the running instance: \
             org.freedesktop.DBus.Error.NoReply: Remote peer disconnected"
                .into(),
        )
    }

    #[test]
    fn only_the_single_instance_plugin_counts_as_a_failed_hand_off() {
        assert!(is_hand_off_failure(&plugin_error("single-instance")));
        assert!(!is_hand_off_failure(&plugin_error("dialog")));
        assert!(!is_hand_off_failure(&tauri::Error::FailedToReceiveMessage));
    }

    #[test]
    fn the_first_failed_hand_off_restarts_the_process_instead_of_building_again() {
        assert_eq!(recovery(true, false), Recovery::Restart);
    }

    #[test]
    fn a_restarted_process_that_fails_again_stops_instead_of_starting_a_second_host() {
        assert_eq!(recovery(true, true), Recovery::Stop);
    }

    #[test]
    fn without_a_restart_a_failed_hand_off_stops() {
        assert_eq!(recovery(false, false), Recovery::Stop);
        assert_eq!(recovery(false, true), Recovery::Stop);
    }

    #[test]
    fn only_the_value_the_restart_sets_marks_a_restarted_process() {
        assert!(is_marker(Some(OsStr::new("1"))));
        assert!(!is_marker(None));
        assert!(!is_marker(Some(OsStr::new(""))));
        assert!(!is_marker(Some(OsStr::new("0"))));
    }

    #[cfg(unix)]
    #[test]
    fn the_restart_keeps_the_arguments_and_adds_the_marker() {
        let arguments =
            ["/tmp/.mount_x/AppRun", "--preset", "best", "a photo.png"].map(OsString::from);
        let command = restart_command(
            std::path::Path::new("/tmp/.mount_x/usr/bin/localsr-next"),
            &arguments,
        );
        assert_eq!(command.get_program(), "/tmp/.mount_x/usr/bin/localsr-next");
        assert_eq!(
            command.get_args().collect::<Vec<_>>(),
            ["--preset", "best", "a photo.png"]
        );
        let envs = command.get_envs().collect::<Vec<_>>();
        assert_eq!(envs, [(OsStr::new(RESTARTED), Some(OsStr::new("1")))]);
        assert!(is_marker(envs[0].1));
    }
}
