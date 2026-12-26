//! Starting the user's own programs (browser, file manager, terminal) with the system's
//! environment, not the AppImage's.
//!
//! AppRun puts `$APPDIR/usr/lib` first on `LD_LIBRARY_PATH` and points PATH, XDG_DATA_DIRS,
//! GTK, GIO and GStreamer into the mounted image. A browser or file manager LocalSR starts
//! keeps running after LocalSR quits and the image is unmounted, with those entries still in
//! its environment: another account can then create the same `/tmp/.mount_…` folder and plant
//! libraries that load into it. A system program that loads the image's libraries may also
//! not start at all (#264). So these programs get the environment without any entry inside
//! `$APPDIR`, the rule the engine applies to the user's FFmpeg
//! (`child_processes.native_environment`); so do the system tools the host runs
//! (`host_command`). LocalSR's own children (the engine, WebKit's helpers) keep the
//! AppImage's environment.

use std::{ffi::OsStr, io};

#[cfg(unix)]
use std::{ffi::OsString, path::Path, process::Command};

/// The process environment without the AppImage's entries; None outside an AppImage or
/// when nothing would change.
#[cfg(unix)]
#[cfg_attr(not(target_os = "linux"), allow(dead_code))]
pub(crate) fn host_environment() -> Option<Vec<(OsString, OsString)>> {
    let appdir = std::env::var_os("APPDIR")?;
    without_bundle_entries(std::env::vars_os(), Path::new(&appdir))
}

/// `environment` with every `:`-separated entry inside `bundle` removed, from every
/// variable; a variable left empty goes. None when no entry is inside `bundle`.
#[cfg(unix)]
#[cfg_attr(not(target_os = "linux"), allow(dead_code))]
pub(crate) fn without_bundle_entries(
    environment: impl IntoIterator<Item = (OsString, OsString)>,
    bundle: &Path,
) -> Option<Vec<(OsString, OsString)>> {
    use std::os::unix::ffi::{OsStrExt, OsStringExt};

    // Never treat `/` or a relative folder as the image: that would empty every path.
    if !bundle.is_absolute() || bundle.parent().is_none() {
        return None;
    }
    let inside = |entry: &[u8]| {
        let entry = Path::new(OsStr::from_bytes(entry));
        entry.is_absolute() && entry.starts_with(bundle)
    };
    let mut changed = false;
    let mut cleaned = Vec::new();
    for (key, value) in environment {
        if key == "GST_REGISTRY_1_0" && crate::appimage_gstreamer::is_injected_registry(&value) {
            changed = true;
            continue;
        }
        let entries: Vec<&[u8]> = value.as_bytes().split(|byte| *byte == b':').collect();
        if !entries.iter().any(|entry| inside(entry)) {
            cleaned.push((key, value));
            continue;
        }
        changed = true;
        // An empty entry is the working folder on LD_LIBRARY_PATH: none is kept.
        let kept: Vec<&[u8]> = entries
            .into_iter()
            .filter(|entry| !entry.is_empty() && !inside(entry))
            .collect();
        if !kept.is_empty() {
            cleaned.push((key, OsString::from_vec(kept.join(&b':'))));
        }
    }
    changed.then_some(cleaned)
}

/// Run `command` with exactly `environment`.
#[cfg(unix)]
#[cfg_attr(not(target_os = "linux"), allow(dead_code))]
pub(crate) fn with_environment<'a>(
    command: &'a mut Command,
    environment: &[(OsString, OsString)],
) -> &'a mut Command {
    command
        .env_clear()
        .envs(environment.iter().map(|(key, value)| (key, value)))
}

/// A system tool the host runs (gio, gsettings, journalctl, systemctl, lspci, …), with the
/// system's environment inside an AppImage: with the image's library path first, a system
/// program can load the image's older libraries and fail (#264, `gio trash`).
pub(crate) fn host_command(program: impl AsRef<OsStr>) -> std::process::Command {
    #[cfg(target_os = "linux")]
    {
        command_with(program, host_environment().as_deref())
    }
    #[cfg(not(target_os = "linux"))]
    {
        std::process::Command::new(program)
    }
}

/// `program` with exactly `environment`, or with the inherited one when there is none.
#[cfg(target_os = "linux")]
fn command_with(
    program: impl AsRef<OsStr>,
    environment: Option<&[(OsString, OsString)]>,
) -> Command {
    let mut command = Command::new(program);
    if let Some(environment) = environment {
        with_environment(&mut command, environment);
    }
    command
}

/// `open::that`, with the system's environment inside an AppImage.
pub(crate) fn that(target: impl AsRef<OsStr>) -> io::Result<()> {
    #[cfg(target_os = "linux")]
    {
        if let Some(environment) = host_environment() {
            return run_launchers(open::commands(target), &environment, false);
        }
    }
    open::that(target)
}

/// `open::that_detached`, with the system's environment inside an AppImage.
pub(crate) fn that_detached(target: impl AsRef<OsStr>) -> io::Result<()> {
    #[cfg(target_os = "linux")]
    {
        if let Some(environment) = host_environment() {
            return run_launchers(open::commands(target), &environment, true);
        }
    }
    open::that_detached(target)
}

/// The `open` crate's Linux policy for its launchers (xdg-open, gio, …), with an environment:
/// the first one that runs and succeeds wins, a missing or failing one passes to the next.
/// `detached` returns once a launcher has run for a moment without failing, in its own
/// session, as `open::that_detached` does.
#[cfg(any(target_os = "linux", all(test, target_os = "macos")))]
fn run_launchers(
    launchers: Vec<Command>,
    environment: &[(OsString, OsString)],
    detached: bool,
) -> io::Result<()> {
    use std::process::Stdio;

    let mut first_failure = None;
    let mut last_start_error = None;
    for mut command in launchers {
        with_environment(&mut command, environment)
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null());
        let outcome = if detached {
            start_detached(&mut command)
        } else {
            command.status().map(Some)
        };
        match outcome {
            Ok(None) => return Ok(()),
            Ok(Some(status)) if status.success() => return Ok(()),
            Ok(Some(status)) => {
                first_failure.get_or_insert_with(|| {
                    io::Error::other(format!(
                        "{} failed with {status}",
                        command.get_program().to_string_lossy()
                    ))
                });
            }
            Err(error) => last_start_error = Some(error),
        }
    }
    Err(first_failure
        .or(last_start_error)
        .unwrap_or_else(|| io::Error::new(io::ErrorKind::NotFound, "no program to open it with")))
}

/// Start `command` in its own session and watch it for a quarter second: its exit status
/// when it ended by then, None when it still runs (a thread then reaps it).
#[cfg(any(target_os = "linux", all(test, target_os = "macos")))]
fn start_detached(command: &mut Command) -> io::Result<Option<std::process::ExitStatus>> {
    use std::{
        os::unix::process::CommandExt,
        time::{Duration, Instant},
    };

    // SAFETY: setsid is async-signal-safe and touches no memory of this process.
    unsafe {
        command.pre_exec(|| {
            if libc::setsid() == -1 {
                return Err(io::Error::last_os_error());
            }
            Ok(())
        });
    }
    let mut child = command.spawn()?;
    let deadline = Instant::now() + Duration::from_millis(250);
    loop {
        if let Some(status) = child.try_wait()? {
            return Ok(Some(status));
        }
        if Instant::now() >= deadline {
            std::thread::spawn(move || {
                let _ = child.wait();
            });
            return Ok(None);
        }
        std::thread::sleep(Duration::from_millis(10));
    }
}

#[cfg(all(test, unix))]
mod tests {
    use super::*;

    fn pairs(items: &[(&str, &str)]) -> Vec<(OsString, OsString)> {
        items
            .iter()
            .map(|(key, value)| (OsString::from(key), OsString::from(value)))
            .collect()
    }

    #[test]
    fn the_appimage_entries_leave_every_variable_and_the_rest_stays() {
        let environment = pairs(&[
            (
                "LD_LIBRARY_PATH",
                "/tmp/.mount_Ab12/usr/lib::/usr/lib/extra",
            ),
            ("PATH", "/tmp/.mount_Ab12/usr/bin:/usr/local/bin:/usr/bin"),
            ("GIO_EXTRA_MODULES", "/tmp/.mount_Ab12/usr/lib/gio/modules"),
            ("XDG_DATA_DIRS", "/tmp/.mount_Ab12/usr/share/:/usr/share"),
            ("APPDIR", "/tmp/.mount_Ab12"),
            ("APPIMAGE", "/home/user/LocalSR.AppImage"),
            ("NEIGHBOUR", "/tmp/.mount_Ab123/usr/lib"),
            ("DISPLAY", ":0"),
            ("DBUS_SESSION_BUS_ADDRESS", "unix:path=/run/user/1000/bus"),
            ("HOME", "/home/user"),
        ]);
        let cleaned = without_bundle_entries(environment, Path::new("/tmp/.mount_Ab12")).unwrap();
        assert_eq!(
            cleaned,
            pairs(&[
                ("LD_LIBRARY_PATH", "/usr/lib/extra"),
                ("PATH", "/usr/local/bin:/usr/bin"),
                ("XDG_DATA_DIRS", "/usr/share"),
                ("APPIMAGE", "/home/user/LocalSR.AppImage"),
                ("NEIGHBOUR", "/tmp/.mount_Ab123/usr/lib"),
                ("DISPLAY", ":0"),
                ("DBUS_SESSION_BUS_ADDRESS", "unix:path=/run/user/1000/bus"),
                ("HOME", "/home/user"),
            ])
        );
    }

    #[test]
    fn outside_an_appimage_nothing_changes() {
        let environment = pairs(&[("PATH", "/usr/bin"), ("LD_LIBRARY_PATH", "/opt/lib")]);
        assert_eq!(
            without_bundle_entries(environment.clone(), Path::new("/tmp/.mount_Ab12")),
            None
        );
        assert_eq!(
            without_bundle_entries(environment.clone(), Path::new("/")),
            None
        );
        assert_eq!(
            without_bundle_entries(environment, Path::new("relative")),
            None
        );
    }

    #[cfg(any(target_os = "linux", target_os = "macos"))]
    #[test]
    fn launchers_get_only_the_cleaned_environment_and_fall_through_failures() {
        for detached in [false, true] {
            let folder = tempfile::tempdir().unwrap();
            let seen = folder.path().join("seen");
            let mut missing = Command::new(folder.path().join("no-such-launcher"));
            missing.arg("x");
            let mut failing = Command::new("/bin/sh");
            failing.args(["-c", "exit 3"]);
            let mut working = Command::new("/bin/sh");
            working.args([
                "-c",
                "printf '%s|%s|%s' \"${LD_LIBRARY_PATH-unset}\" \"$KEPT\" \"$#\" > \"$0\"",
            ]);
            working.arg(&seen);
            working.env("LD_LIBRARY_PATH", "/tmp/.mount_Ab12/usr/lib");
            let environment = pairs(&[("KEPT", "yes"), ("PATH", "/usr/bin:/bin")]);

            run_launchers(vec![missing, failing, working], &environment, detached).unwrap();
            let deadline = std::time::Instant::now() + std::time::Duration::from_secs(5);
            while !seen.exists() && std::time::Instant::now() < deadline {
                std::thread::sleep(std::time::Duration::from_millis(20));
            }
            assert_eq!(std::fs::read_to_string(&seen).unwrap(), "unset|yes|0");

            let mut only_failing = Command::new("/bin/sh");
            only_failing.args(["-c", "exit 3"]);
            let error = run_launchers(vec![only_failing], &environment, detached).unwrap_err();
            assert!(error.to_string().contains("failed"), "{error}");
        }
    }

    /// Every program LocalSR opens for the user goes through this module, so none keeps the
    /// AppImage's library path (BD-6).
    #[test]
    fn no_opener_bypasses_the_host_environment() {
        let source = Path::new(env!("CARGO_MANIFEST_DIR")).join("src");
        let mut offenders = Vec::new();
        let mut folders = vec![source];
        while let Some(folder) = folders.pop() {
            for entry in std::fs::read_dir(&folder).unwrap() {
                let path = entry.unwrap().path();
                if path.is_dir() {
                    folders.push(path);
                } else if path.extension().is_some_and(|ext| ext == "rs")
                    && !path.ends_with("host_open.rs")
                {
                    let text = std::fs::read_to_string(&path).unwrap();
                    for (number, line) in text.lines().enumerate() {
                        if line.contains("open::that") && !line.contains("host_open::that") {
                            offenders.push(format!("{}:{}", path.display(), number + 1));
                        }
                    }
                }
            }
        }
        assert!(offenders.is_empty(), "{offenders:#?}");
    }

    /// The system tools the host runs on Linux start through `host_command`, so none loads
    /// the AppImage's libraries (BD-6, #264): `gio trash` would fail and leave the file.
    #[test]
    fn no_system_tool_bypasses_the_host_environment() {
        const TOOLS: [&str; 9] = [
            "gio",
            "gsettings",
            "update-desktop-database",
            "systemd-inhibit",
            "journalctl",
            "systemctl",
            "lspci",
            "nvidia-smi",
            "uname",
        ];
        // The sites that pass the tool's name or path in a variable.
        const BY_VARIABLE: [&str; 2] = ["stay_awake.rs", "gpu_notice.rs"];
        let source = Path::new(env!("CARGO_MANIFEST_DIR")).join("src");
        let mut offenders = Vec::new();
        let mut folders = vec![source];
        while let Some(folder) = folders.pop() {
            for entry in std::fs::read_dir(&folder).unwrap() {
                let path = entry.unwrap().path();
                if path.is_dir() {
                    folders.push(path);
                    continue;
                }
                if path.extension().is_none_or(|ext| ext != "rs") || path.ends_with("host_open.rs")
                {
                    continue;
                }
                let by_variable = BY_VARIABLE.iter().any(|name| path.ends_with(name));
                let text = std::fs::read_to_string(&path).unwrap();
                for (number, line) in text.lines().enumerate() {
                    let direct = TOOLS
                        .iter()
                        .any(|tool| line.contains(&format!("Command::new(\"{tool}\")")));
                    if direct || (by_variable && line.contains("Command::new(program)")) {
                        offenders.push(format!("{}:{}", path.display(), number + 1));
                    }
                }
            }
        }
        assert!(offenders.is_empty(), "{offenders:#?}");
    }

    #[test]
    fn without_bundle_entries_strips_injected_gst_registry_and_keeps_user_gst_registry() {
        let injected = pairs(&[
            ("PATH", "/usr/bin"),
            (
                "GST_REGISTRY_1_0",
                "/home/user/.cache/LocalSR/gstreamer-1.0/registry.x86_64.bin",
            ),
        ]);
        let cleaned = without_bundle_entries(injected, Path::new("/tmp/.mount_Ab12")).unwrap();
        assert_eq!(cleaned, pairs(&[("PATH", "/usr/bin")]));

        let user_custom = pairs(&[
            ("PATH", "/tmp/.mount_Ab12/usr/bin:/usr/bin"),
            ("GST_REGISTRY_1_0", "/tmp/my-custom-registry.bin"),
        ]);
        let cleaned_custom =
            without_bundle_entries(user_custom, Path::new("/tmp/.mount_Ab12")).unwrap();
        assert_eq!(
            cleaned_custom,
            pairs(&[
                ("PATH", "/usr/bin"),
                ("GST_REGISTRY_1_0", "/tmp/my-custom-registry.bin"),
            ])
        );
    }

    #[test]
    fn update_and_edit_probes_use_host_command() {
        let src = Path::new(env!("CARGO_MANIFEST_DIR")).join("src");
        for (file, forbidden) in [
            ("updates.rs", "Command::new(restored)"),
            ("updates.rs", "Command::new(executable)"),
            ("update_storage.rs", "Command::new(executable)"),
            ("editing.rs", "Command::new(runtime)"),
        ] {
            let text = std::fs::read_to_string(src.join(file)).unwrap();
            assert!(
                !text.contains(forbidden),
                "{file} still bypasses host_command with `{forbidden}`"
            );
        }
    }

    #[cfg(target_os = "linux")]
    #[test]
    fn a_host_command_inside_an_appimage_gets_the_system_environment() {
        // Only the environment matters here; the program itself never starts.
        let environment = without_bundle_entries(
            pairs(&[
                ("LD_LIBRARY_PATH", "/tmp/.mount_Ab12/usr/lib"),
                ("PATH", "/tmp/.mount_Ab12/usr/bin:/usr/bin"),
                ("HOME", "/home/user"),
            ]),
            Path::new("/tmp/.mount_Ab12"),
        );
        let command = command_with("gio", environment.as_deref());
        let envs: Vec<_> = command
            .get_envs()
            .map(|(key, value)| (key.to_owned(), value.map(OsStr::to_owned)))
            .collect();
        assert!(envs.contains(&(OsString::from("PATH"), Some(OsString::from("/usr/bin")))));
        assert!(!envs.iter().any(|(key, _)| key == "LD_LIBRARY_PATH"));
        assert_eq!(command.get_program(), "gio");
        assert_eq!(command_with("gio", None).get_envs().count(), 0);
    }
}
