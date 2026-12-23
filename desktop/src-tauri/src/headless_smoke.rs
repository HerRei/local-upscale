use std::{
    env,
    io::{BufReader, Read, Write},
    path::{Path, PathBuf},
    process::{Child, ChildStdin, Command, ExitStatus, Stdio},
    sync::mpsc,
    thread,
    time::{Duration, Instant},
};

use serde_json::{json, Value};

use crate::{
    pipe_lines::{read_frame, Frame},
    process_tree::{lead_own_group, ProcessTree},
    types::{EngineInfo, WorkerEnvelope, PROTOCOL_VERSION},
    worker::MAX_ENGINE_LINE_BYTES,
};

const START_TIMEOUT: Duration = Duration::from_secs(180);
const MIN_SHUTDOWN_TIMEOUT: u64 = 15;
const MAX_SHUTDOWN_TIMEOUT: u64 = 120;
const POLL_INTERVAL: Duration = Duration::from_millis(250);
/// How much engine stderr is kept for the failure message; the rest is read and dropped.
const MAX_STDERR_BYTES: usize = 64 * 1024;

pub fn run() -> i32 {
    let timeout = smoke_timeout();
    let worker_path = packaged_worker_path();
    let result = worker_path
        .as_ref()
        .map_err(|error| error.clone())
        .and_then(|path| {
            let paths = crate::paths::AppPaths::discover().map_err(|error| error.to_string())?;
            run_worker_handshake(path, timeout, false, &paths.work_root)
        });

    let (worker, passed, status_title, status_detail, engine) = match result {
        Ok(info) => (
            "ready",
            true,
            "Ready",
            "The installed Rust host completed a protocol handshake with the bundled inference engine."
                .to_owned(),
            Some(info),
        ),
        Err(error) => (
            "failed",
            false,
            "Engine unavailable",
            error,
            None,
        ),
    };
    let report = json!({
        "app": "LocalSR",
        "version": env!("CARGO_PKG_VERSION"),
        "platform": env::consts::OS,
        "architecture": env::consts::ARCH,
        "mode": "headless-installed-host",
        "managed_by_store": crate::distribution::managed_by_store(),
        "package_identity": crate::distribution::package_identity(),
        // Release CI checks that the package carries its updater key and feed target.
        "update": crate::updates::identity_report(),
        // A portable copy's data folder (scripts/make_portable_zip.py smoke checks it).
        "portable_copy": crate::portable_copy::current().map(|copy| copy.info()),
        "worker": worker,
        "worker_path": worker_path.ok().map(|path| path.to_string_lossy().into_owned()),
        "passed": passed,
        "status_title": status_title,
        "status_detail": status_detail,
        "engine_id": engine.as_ref().map(|info| info.engine_id.as_str()),
        "engine_version": engine.as_ref().map(|info| info.engine_version.as_str()),
        "protocol_version": engine.as_ref().map(|info| info.protocol_version),
        // Release CI checks which WebKitGTK a Linux package runs: the AppImages bundle a pinned
        // upstream build (packaging/linux/webkitgtk.json), the .deb uses the system's.
        "webview_version": webview_version(),
        "webview_library": webview_library(),
    });

    if let Some(report_path) = env::var_os("LOCALSR_SMOKE_REPORT") {
        if let Err(error) = write_report(Path::new(&report_path), &report) {
            eprintln!("could not write the installed-host smoke report: {error}");
            return 1;
        }
    }
    match serde_json::to_string_pretty(&report) {
        Ok(encoded) => println!("{encoded}"),
        Err(error) => eprintln!("could not encode the installed-host smoke report: {error}"),
    }
    i32::from(!passed)
}

/// The version of the WebKitGTK library this process loaded (Linux only).
fn webview_version() -> Option<String> {
    #[cfg(target_os = "linux")]
    {
        tauri::webview_version().ok()
    }
    #[cfg(not(target_os = "linux"))]
    {
        None
    }
}

/// The file the WebKitGTK library was loaded from, so CI can tell the AppImage's own copy from
/// the system's (Linux only).
fn webview_library() -> Option<String> {
    #[cfg(target_os = "linux")]
    {
        let maps = std::fs::read_to_string("/proc/self/maps").ok()?;
        webview_library_in_maps(&maps)
    }
    #[cfg(not(target_os = "linux"))]
    {
        None
    }
}

#[cfg_attr(not(any(target_os = "linux", test)), allow(dead_code))]
fn webview_library_in_maps(maps: &str) -> Option<String> {
    maps.lines()
        .filter_map(|line| line.split_whitespace().nth(5))
        .find(|path| {
            Path::new(path)
                .file_name()
                .and_then(|name| name.to_str())
                .is_some_and(|name| name.starts_with("libwebkit2gtk-4.1.so"))
        })
        .map(str::to_owned)
}

fn packaged_worker_path() -> Result<PathBuf, String> {
    let executable = env::current_exe()
        .map_err(|error| format!("could not locate the installed desktop host: {error}"))?;
    let worker_name = if cfg!(windows) {
        "localsr-worker.exe"
    } else {
        "localsr-worker"
    };
    let appdir = trusted_appimage_dir(&executable);
    // The beta, preview and stable bundle overlays can use different product
    // names. Use the same compiled configuration as Tauri's resource resolver.
    let context = crate::compiled_context();
    let product_name = &context.package_info().name;
    // Apply the same compatibility and identity checks as a normal worker start.
    let bundled = crate::updates::compatible_bundled_engine(
        worker_candidates(&executable, worker_name, appdir.as_deref(), product_name)
            .into_iter()
            .find(|path| path.is_file()),
    );
    let (selected, awaiting) = match crate::paths::AppPaths::discover() {
        Ok(paths) => {
            let start = crate::updates::verified_worker_engine_start(
                &paths,
                bundled,
                &mut std::collections::HashSet::new(),
            );
            (start.choice.map(|(path, _)| path), start.awaiting_file_list)
        }
        Err(_) => (bundled, false),
    };
    selected.ok_or_else(|| {
        if awaiting {
            "the installed engine waits for its signed file list".to_owned()
        } else {
            "the installed desktop host has no inference engine of its version it may run"
                .to_owned()
        }
    })
}

fn trusted_appimage_dir(executable: &Path) -> Option<PathBuf> {
    let appdir = env::var_os("APPDIR").map(PathBuf::from)?;
    let canonical_appdir = appdir.canonicalize().ok()?;
    let canonical_executable = executable.canonicalize().ok()?;
    canonical_executable
        .starts_with(&canonical_appdir)
        .then_some(canonical_appdir)
}

fn worker_candidates(
    executable: &Path,
    worker_name: &str,
    appdir: Option<&Path>,
    product_name: &str,
) -> Vec<PathBuf> {
    let Some(parent) = executable.parent() else {
        return Vec::new();
    };
    let mut candidates = vec![
        parent.join("engine").join(worker_name),
        parent.join("resources").join("engine").join(worker_name),
        parent.join(worker_name),
    ];
    // A macOS executable lives in App.app/Contents/MacOS while Tauri resources
    // live in App.app/Contents/Resources. Keeping this candidate also makes the
    // headless path useful for local package diagnostics on macOS.
    if let Some(contents) = parent.parent() {
        candidates.push(contents.join("Resources").join("engine").join(worker_name));
    }
    // A system package (.deb) installs the host in /usr/bin and Tauri's resources in
    // /usr/lib/<productName>, the same layout an AppImage has below APPDIR.
    if parent.file_name().is_some_and(|name| name == "bin") {
        if let Some(prefix) = parent.parent() {
            candidates.push(
                prefix
                    .join("lib")
                    .join(product_name)
                    .join("engine")
                    .join(worker_name),
            );
        }
    }
    if let Some(appdir) = appdir {
        // Tauri stores AppImage resources in APPDIR/usr/lib/<productName>.
        // Keep the Cargo package name as a compatibility fallback for locally
        // produced bundles whose package metadata predates productName.
        candidates.push(
            appdir
                .join("usr")
                .join("lib")
                .join(product_name)
                .join("engine")
                .join(worker_name),
        );
        candidates.push(
            appdir
                .join("usr")
                .join("lib")
                .join(env!("CARGO_PKG_NAME"))
                .join("engine")
                .join(worker_name),
        );
    }
    candidates
}

/// The command that starts the engine at `path` with the pipes of the protocol. With
/// `own_group` the engine leads a process group, so that everything it starts ends with
/// it. The smoke check of a host passes false: an updater that stops that host kills its
/// group, and an engine in a group of its own would be left running.
fn engine_command(path: &Path, own_group: bool, work_root: &Path) -> Command {
    let mut command = Command::new(path);
    command.current_dir(work_root);
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;

        const CREATE_NO_WINDOW: u32 = 0x0800_0000;
        command.creation_flags(CREATE_NO_WINDOW);
    }
    command
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .env("PYTHONUNBUFFERED", "1");
    if own_group {
        lead_own_group(&mut command);
    }
    command
}

pub(crate) fn run_worker_handshake(
    path: &Path,
    timeout: Duration,
    own_group: bool,
    work_root: &Path,
) -> Result<EngineInfo, String> {
    let mut command = engine_command(path, own_group, work_root);
    crate::worker::set_helper_overrides(&mut command).map_err(|error| error.to_string())?;
    let mut child = command.spawn().map_err(|error| {
        format!(
            "could not start the bundled inference engine at {}: {error}",
            path.display()
        )
    })?;
    let tree = if own_group {
        ProcessTree::new(&child)
    } else {
        ProcessTree::without_group(&child)
    };
    let mut stdin = child
        .stdin
        .take()
        .ok_or_else(|| "the bundled inference engine did not expose stdin".to_owned())?;
    let stdout = child
        .stdout
        .take()
        .ok_or_else(|| "the bundled inference engine did not expose stdout".to_owned())?;
    let mut stderr = child
        .stderr
        .take()
        .ok_or_else(|| "the bundled inference engine did not expose stderr".to_owned())?;

    let (sender, receiver) = mpsc::channel::<Result<WorkerEnvelope, String>>();
    let stdout_thread = thread::spawn(move || {
        let mut reader = BufReader::new(stdout);
        let mut line = Vec::new();
        loop {
            let (envelope, last) = match read_frame(&mut reader, MAX_ENGINE_LINE_BYTES, &mut line) {
                Ok(Frame::Line) => (
                    serde_json::from_slice::<WorkerEnvelope>(&line).map_err(|error| {
                        format!("the inference engine sent an invalid JSON response: {error}")
                    }),
                    false,
                ),
                Ok(Frame::End) => break,
                Ok(Frame::TooLong) => (
                    Err("the inference engine sent a message that is too long".to_owned()),
                    true,
                ),
                Err(error) => (
                    Err(format!(
                        "could not read the inference engine response: {error}"
                    )),
                    true,
                ),
            };
            if sender.send(envelope).is_err() || last {
                break;
            }
        }
    });
    let stderr_thread = thread::spawn(move || {
        // The end of a long diagnostic is what explains a failure.
        let mut output = Vec::new();
        let mut chunk = [0_u8; 8192];
        while let Ok(read) = stderr.read(&mut chunk) {
            if read == 0 {
                break;
            }
            output.extend_from_slice(&chunk[..read]);
            if output.len() > 2 * MAX_STDERR_BYTES {
                output.drain(..output.len() - MAX_STDERR_BYTES);
            }
        }
        String::from_utf8_lossy(&output).into_owned()
    });

    let handshake = wait_for_handshake(&mut child, &tree, &mut stdin, &receiver, timeout);
    let shutdown = send_message(&mut stdin, &json!({"type": "shutdown_request", "data": {}}));
    drop(stdin);
    let exit_status = wait_for_exit(&mut child, &tree, shutdown_timeout(timeout));
    tree.terminate();
    let _ = stdout_thread.join();
    let stderr = stderr_thread.join().unwrap_or_default();

    let result = handshake
        .and_then(|info| shutdown.map(|()| info))
        .and_then(|info| match exit_status {
            Ok(status) if status.success() => Ok(info),
            Ok(status) => Err(format!(
                "the bundled inference engine exited with {status} after the handshake"
            )),
            Err(error) => Err(error),
        });
    result.map_err(|error| append_stderr(error, &stderr))
}

fn smoke_timeout() -> Duration {
    std::env::var("LOCALSR_SMOKE_TIMEOUT_SECONDS")
        .ok()
        .and_then(|value| value.parse::<u64>().ok())
        .map(|seconds| Duration::from_secs(seconds.clamp(30, 1800)))
        .unwrap_or(START_TIMEOUT)
}

fn shutdown_timeout(smoke_timeout: Duration) -> Duration {
    let seconds = (smoke_timeout.as_secs() / 10).clamp(MIN_SHUTDOWN_TIMEOUT, MAX_SHUTDOWN_TIMEOUT);
    Duration::from_secs(seconds)
}

fn wait_for_handshake(
    child: &mut Child,
    tree: &ProcessTree,
    stdin: &mut ChildStdin,
    receiver: &mpsc::Receiver<Result<WorkerEnvelope, String>>,
    timeout: Duration,
) -> Result<EngineInfo, String> {
    let deadline = Instant::now() + timeout;
    let mut requested_handshake = false;
    loop {
        if let Some(status) = tree
            .try_wait(child)
            .map_err(|error| format!("could not inspect the inference engine: {error}"))?
        {
            return Err(format!(
                "the bundled inference engine exited with {status} before completing the handshake"
            ));
        }
        let remaining = deadline.saturating_duration_since(Instant::now());
        if remaining.is_zero() {
            return Err(format!(
                "the bundled inference engine did not complete protocol negotiation within {} seconds",
                timeout.as_secs()
            ));
        }
        match receiver.recv_timeout(remaining.min(POLL_INTERVAL)) {
            Ok(Ok(envelope)) if envelope.message_type == "worker_ready" => {
                if !requested_handshake {
                    send_message(
                        stdin,
                        &json!({
                            "type": "handshake_request",
                            "data": {
                                "client_name": "LocalSR",
                                "client_version": env!("CARGO_PKG_VERSION"),
                                "protocol_version": PROTOCOL_VERSION,
                            }
                        }),
                    )?;
                    requested_handshake = true;
                }
            }
            Ok(Ok(envelope)) if envelope.message_type == "engine_info" => {
                if !requested_handshake {
                    return Err(
                        "the inference engine answered before receiving a handshake request".into(),
                    );
                }
                let info = serde_json::from_value::<EngineInfo>(envelope.data)
                    .map_err(|error| format!("the engine_info response was invalid: {error}"))?;
                validate_engine_info(&info)?;
                return Ok(info);
            }
            Ok(Ok(envelope)) if envelope.message_type == "protocol_error" => {
                let detail = envelope
                    .data
                    .get("message")
                    .and_then(Value::as_str)
                    .unwrap_or("the bundled inference engine rejected the protocol handshake");
                return Err(detail.to_owned());
            }
            Ok(Ok(_)) => {}
            Ok(Err(error)) => return Err(error),
            Err(mpsc::RecvTimeoutError::Timeout) => {}
            Err(mpsc::RecvTimeoutError::Disconnected) => {
                return Err("the inference engine closed stdout before the handshake".into());
            }
        }
    }
}

fn validate_engine_info(info: &EngineInfo) -> Result<(), String> {
    if info.minimum_protocol_version > PROTOCOL_VERSION || info.protocol_version < PROTOCOL_VERSION
    {
        return Err(format!(
            "inference protocol mismatch: app {}, engine {}–{}",
            PROTOCOL_VERSION, info.minimum_protocol_version, info.protocol_version
        ));
    }
    if info.engine_id != "localsr.pytorch-spandrel" {
        return Err(format!(
            "unexpected bundled inference engine identity: {}",
            info.engine_id
        ));
    }
    Ok(())
}

fn send_message(stdin: &mut ChildStdin, message: &Value) -> Result<(), String> {
    let encoded = serde_json::to_string(message)
        .map_err(|error| format!("could not encode a worker request: {error}"))?;
    writeln!(stdin, "{encoded}")
        .and_then(|()| stdin.flush())
        .map_err(|error| format!("could not write to the bundled inference engine: {error}"))
}

fn wait_for_exit(
    child: &mut Child,
    tree: &ProcessTree,
    timeout: Duration,
) -> Result<ExitStatus, String> {
    let deadline = Instant::now() + timeout;
    loop {
        if let Some(status) = tree
            .try_wait(child)
            .map_err(|error| format!("could not inspect the inference engine: {error}"))?
        {
            return Ok(status);
        }
        if Instant::now() >= deadline {
            tree.terminate();
            let _ = child.kill();
            let _ = tree.wait(child);
            return Err(format!(
                "the bundled inference engine did not stop within {} seconds",
                timeout.as_secs()
            ));
        }
        thread::sleep(POLL_INTERVAL);
    }
}

fn append_stderr(error: String, stderr: &str) -> String {
    let stderr = stderr.trim();
    if stderr.is_empty() {
        return error;
    }
    let tail = if stderr.chars().count() > 2_000 {
        stderr
            .char_indices()
            .rev()
            .nth(1_999)
            .map_or(stderr, |(index, _)| &stderr[index..])
    } else {
        stderr
    };
    format!("{error}. Engine stderr: {tail}")
}

pub(crate) fn write_report(path: &Path, report: &Value) -> std::io::Result<()> {
    if let Some(parent) = path.parent() {
        std::fs::create_dir_all(parent)?;
    }
    std::fs::write(path, serde_json::to_vec_pretty(report).unwrap_or_default())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn webview_library_is_read_from_the_process_maps() {
        let maps = "\
7f0000000000-7f0000001000 r--p 00000000 08:01 1 /tmp/.mount_LocalSabc/usr/lib/libgtk-3.so.0
7f0000002000-7f0000003000 r-xp 00001000 08:01 2 /tmp/.mount_LocalSabc/usr/lib/libwebkit2gtk-4.1.so.0
7f0000004000-7f0000005000 rw-p 00000000 00:00 0 
";
        assert_eq!(
            webview_library_in_maps(maps).as_deref(),
            Some("/tmp/.mount_LocalSabc/usr/lib/libwebkit2gtk-4.1.so.0")
        );
        assert_eq!(
            webview_library_in_maps(
                "7f00-7f01 r--p 0 08:01 1 /usr/lib/libjavascriptcoregtk-4.1.so.0\n"
            ),
            None
        );
    }

    #[test]
    fn packaged_worker_candidates_cover_windows_and_macos_bundle_layouts() {
        let candidates = worker_candidates(
            Path::new("/install/LocalSR.exe"),
            "localsr-worker.exe",
            None,
            "LocalSR Beta",
        );
        assert_eq!(
            candidates[0],
            Path::new("/install/engine/localsr-worker.exe")
        );

        let candidates = worker_candidates(
            Path::new("/Applications/LocalSR.app/Contents/MacOS/localsr-next"),
            "localsr-worker",
            None,
            "LocalSR Beta",
        );
        assert!(candidates.contains(&PathBuf::from(
            "/Applications/LocalSR.app/Contents/Resources/engine/localsr-worker"
        )));
    }

    #[test]
    fn packaged_worker_candidates_cover_tauri_appimage_layout() {
        let candidates = worker_candidates(
            Path::new("/tmp/.mount_LocalSR/usr/bin/localsr-next"),
            "localsr-worker",
            Some(Path::new("/tmp/.mount_LocalSR")),
            "LocalSR Beta",
        );
        assert!(candidates.contains(&PathBuf::from(
            "/tmp/.mount_LocalSR/usr/lib/LocalSR Beta/engine/localsr-worker"
        )));
        assert!(candidates.contains(&PathBuf::from(
            "/tmp/.mount_LocalSR/usr/lib/localsr-next/engine/localsr-worker"
        )));
    }

    #[test]
    fn packaged_worker_candidates_cover_a_system_package_layout() {
        let candidates = worker_candidates(
            Path::new("/usr/bin/localsr-next"),
            "localsr-worker",
            None,
            "LocalSR",
        );
        assert!(candidates.contains(&PathBuf::from("/usr/lib/LocalSR/engine/localsr-worker")));
    }

    #[test]
    fn rejects_an_unexpected_or_incompatible_worker() {
        let valid = EngineInfo {
            protocol_version: PROTOCOL_VERSION,
            minimum_protocol_version: PROTOCOL_VERSION,
            engine_id: "localsr.pytorch-spandrel".into(),
            engine_version: "0.0.9a0".into(),
            features: vec!["image".into()],
            model_formats: vec![".safetensors".into()],
            video_engines: Vec::new(),
        };
        assert!(validate_engine_info(&valid).is_ok());

        let mut wrong_identity = valid.clone();
        wrong_identity.engine_id = "unexpected.worker".into();
        assert!(validate_engine_info(&wrong_identity).is_err());

        let mut incompatible = valid;
        incompatible.minimum_protocol_version = PROTOCOL_VERSION + 1;
        assert!(validate_engine_info(&incompatible).is_err());
    }

    #[test]
    fn shutdown_timeout_scales_with_smoke_timeout_inside_bounds() {
        assert_eq!(
            shutdown_timeout(Duration::from_secs(30)),
            Duration::from_secs(MIN_SHUTDOWN_TIMEOUT)
        );
        assert_eq!(
            shutdown_timeout(Duration::from_secs(600)),
            Duration::from_secs(60)
        );
        assert_eq!(
            shutdown_timeout(Duration::from_secs(1800)),
            Duration::from_secs(MAX_SHUTDOWN_TIMEOUT)
        );
    }

    #[test]
    fn handshake_uses_app_owned_working_directory() {
        let work_root = Path::new("/app/work");
        assert_eq!(
            engine_command(Path::new("worker"), true, work_root).get_current_dir(),
            Some(work_root)
        );
    }

    #[cfg(unix)]
    #[test]
    fn the_smoke_engine_stays_in_the_hosts_group_and_the_updated_engine_leads_its_own() {
        use std::os::unix::fs::PermissionsExt;

        extern "C" {
            fn getpgid(pid: i32) -> i32;
            fn getpgrp() -> i32;
        }
        let directory = tempfile::tempdir().unwrap();
        let engine = directory.path().join("engine");
        std::fs::write(&engine, "#!/bin/sh\nexec sleep 20\n").unwrap();
        std::fs::set_permissions(&engine, std::fs::Permissions::from_mode(0o755)).unwrap();
        let group_of = |own_group: bool| {
            let mut child = engine_command(&engine, own_group, directory.path())
                .spawn()
                .unwrap();
            let pid = i32::try_from(child.id()).unwrap();
            // SAFETY: plain queries about live processes.
            let group = unsafe { (getpgid(pid), getpgrp()) };
            let _ = child.kill();
            let _ = child.wait();
            (pid, group)
        };
        // The updater ends a smoke host by its group: its engine has to be in it.
        let (_, (group, own)) = group_of(false);
        assert_eq!(group, own);
        let (pid, (group, own)) = group_of(true);
        assert_eq!(group, pid);
        assert_ne!(group, own);
    }
}
