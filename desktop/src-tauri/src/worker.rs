use std::{
    env,
    io::{BufReader, Write},
    path::{Path, PathBuf},
    process::{Command, Stdio},
    sync::{
        atomic::{AtomicBool, AtomicU32, Ordering},
        mpsc, Arc,
    },
    thread,
    time::{Duration, Instant},
};

use serde_json::{json, Value};
#[cfg(not(test))]
use tauri::Manager;
use tauri::{AppHandle, Emitter};
use tauri_plugin_notification::NotificationExt;

use crate::{
    error::{AppError, AppResult},
    pipe_lines::{read_frame, skip_line, Frame},
    process_tree::{lead_own_group, ProcessTree},
    settings,
    state::{emit_state_changed, lock, AppState},
    types::{
        BenchmarkResult, CapabilityInfo, DeviceInfo, EngineInfo, JobStep, RuntimeStatus,
        SavingResult, StepFilesRun, WorkerEnvelope, PROTOCOL_VERSION,
    },
};

fn helper_override_path(value: &std::ffi::OsStr, host_directory: &Path) -> PathBuf {
    let path = PathBuf::from(value);
    if path.is_absolute() || path.starts_with("~") {
        path
    } else {
        host_directory.join(path)
    }
}

/// glibc allocator settings for the engine on Linux. By default glibc hands every large
/// tensor straight back to the OS and takes it again for the next one, which costs a third
/// to half of the engine's CPU time in page faults. These keep the memory while a job runs
/// (no mmap'd chunks, no trimming, a 256 MiB top pad, one arena because inference runs on
/// a worker thread); the engine returns it with `malloc_trim` when a job ends. They use
/// `GLIBC_TUNABLES`, which glibc 2.26 and later reads for all four settings:
/// https://sourceware.org/glibc/manual/html_node/Memory-Allocation-Tunables.html
/// The legacy `MALLOC_*_` variables do not cover the arena limit under the same name on
/// every version and are not set here. Nothing is returned when the user set
/// `GLIBC_TUNABLES` or any `MALLOC_*` variable: their own tuning wins. Not OS-gated so
/// every platform's tests cover it; the caller applies it on Linux only.
pub(crate) fn linux_allocator_environment<I, K, V>(
    environment: I,
) -> Option<(&'static str, &'static str)>
where
    I: IntoIterator<Item = (K, V)>,
    K: AsRef<std::ffi::OsStr>,
    V: AsRef<std::ffi::OsStr>,
{
    let user_tuned = environment.into_iter().any(|(name, value)| {
        let name = name.as_ref().to_string_lossy();
        (name == "GLIBC_TUNABLES" || name.starts_with("MALLOC_")) && !value.as_ref().is_empty()
    });
    if user_tuned {
        return None;
    }
    Some((
        "GLIBC_TUNABLES",
        "glibc.malloc.mmap_max=0:glibc.malloc.trim_threshold=68719476736:glibc.malloc.top_pad=268435456:glibc.malloc.arena_max=1",
    ))
}

/// The environment of an engine process: helper paths from LocalSR's own environment, the
/// cache folders of a portable copy, and never the general permission to load pickle-based
/// checkpoints, which a job grants only through an approved checkpoint. Every engine
/// process LocalSR starts (the worker, its codec helper, handshakes) gets it here.
pub(crate) fn set_helper_overrides(command: &mut Command) -> std::io::Result<()> {
    command.env_remove("LOCALSR_ALLOW_UNVERIFIED_CHECKPOINTS");
    for name in ["LOCALSR_MEDIA_HELPER", "LOCALSR_EXTERNAL_FFMPEG"] {
        if let Some(value) = env::var_os(name).filter(|value| !value.is_empty()) {
            let path = helper_override_path(&value, &env::current_dir()?);
            command.env(name, path);
        }
    }
    let user_set = |name: &str| env::var_os(name).is_some_and(|value| !value.is_empty());
    let copy = crate::portable_copy::current();
    for (name, folder) in crate::portable_copy::engine_environment(copy, user_set) {
        command.env(name, folder);
    }
    if cfg!(target_os = "linux") {
        if let Some((name, value)) = linux_allocator_environment(env::vars_os()) {
            command.env(name, value);
        }
    }
    Ok(())
}

/// Labs preferences apply to the next engine process. An explicit environment override
/// wins so the coordinator can select a specific adapter/backend for measurement.
fn set_hardware_video_environment(
    command: &mut Command,
    settings: &crate::types::UiSettings,
    user_set: impl Fn(&str) -> bool,
) {
    for (name, enabled) in [
        ("LOCALSR_HW_AV1_ENCODE", settings.hardware_video_encode),
        ("LOCALSR_HW_DECODE", settings.hardware_video_decode),
    ] {
        if enabled && !user_set(name) {
            command.env(name, "auto");
        }
    }
}

#[derive(Clone, Debug, PartialEq)]
struct WorkerCommand {
    program: PathBuf,
    arguments: Vec<String>,
    working_directory: Option<PathBuf>,
    python_path: Option<PathBuf>,
    installed_engine_id: Option<String>,
}

/// The worker command a start verified, and the pending install it ran, if any.
#[derive(Clone, Debug)]
pub(crate) struct VerifiedRun {
    command: WorkerCommand,
    install_token: Option<String>,
}

#[cfg(test)]
impl VerifiedRun {
    pub(crate) fn for_test(
        program: PathBuf,
        installed_engine_id: Option<String>,
        install_token: Option<String>,
    ) -> Self {
        Self {
            command: installed_worker_command(
                program,
                installed_engine_id,
                std::path::Path::new("work"),
            ),
            install_token,
        }
    }
}

/// Which sampler an event goes through; a held event waits per sampler, latest wins.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Sampler {
    Progress,
    Tile,
    BenchmarkTile,
    VideoStarted,
    VideoPreview,
    SourceVideoPreview,
    VideoProgress,
    BenchmarkProgress,
}

/// What happens to an engine event on its way to the window.
#[derive(Debug, PartialEq, Eq)]
enum Pass {
    Now,
    /// Sampled out for now: kept as the newest of its kind until `Instant`.
    Hold(Sampler, Instant),
    Drop,
}

/// Thins the engine's high-frequency events to what the window can show: each kind at most
/// once per interval, the newest value winning. An event held back goes out when its
/// interval ends (`take_due`) unless a newer one of its kind replaces it; a tile reset, a
/// stage or a job starting or ending sends the held ones first (`keeps_held`), so none
/// arrives after it and a job's last progress is never lost.
#[derive(Default)]
struct WorkerEventGate {
    job_id: String,
    last_progress: Option<Instant>,
    last_tile_completed: Option<Instant>,
    last_benchmark_tile_completed: Option<Instant>,
    last_video_started: Option<Instant>,
    last_video_progress: Option<Instant>,
    last_video_preview: Option<Instant>,
    last_source_video_preview: Option<Instant>,
    last_benchmark_progress: Option<Instant>,
    held: Vec<(Sampler, Instant, WorkerEnvelope)>,
    /// The stage of the last `video_stage_progress`: more of the same stage is not a new one.
    video_stage: String,
}

impl WorkerEventGate {
    #[cfg(test)]
    fn should_forward(&mut self, envelope: &WorkerEnvelope, now: Instant) -> bool {
        self.pass(envelope, now) == Pass::Now
    }

    fn pass(&mut self, envelope: &WorkerEnvelope, now: Instant) -> Pass {
        let data = &envelope.data;
        let job_id = string(data, "job_id");
        if !job_id.is_empty() && job_id != self.job_id {
            self.reset_for(job_id);
        }

        match envelope.message_type.as_str() {
            // The following regular progress envelope carries the same bounded
            // percentage and ETA. Keep the typed stage event in the protocol,
            // but do not duplicate a high-frequency webview event.
            "stage_progress" => Pass::Drop,
            "benchmark_stage_progress" => Pass::Drop,
            "progress" => sampled(
                Sampler::Progress,
                &mut self.last_progress,
                now,
                is_last_item(data, "completed_tiles", "total_tiles"),
                Duration::from_millis(100),
            ),
            "tile_update" => match string(data, "phase").as_str() {
                "reset" => Pass::Now,
                // Position and completion metadata must stay paired even for
                // fast models. Only expensive JPEG payloads are sampled.
                "started" => Pass::Now,
                "completed" if string(data, "jpeg_base64").is_empty() => Pass::Now,
                "completed" => sampled(
                    Sampler::Tile,
                    &mut self.last_tile_completed,
                    now,
                    is_last_item(data, "completed_tiles", "total_tiles"),
                    Duration::from_millis(80),
                ),
                _ => Pass::Drop,
            },
            "video_frame_started" => sampled(
                Sampler::VideoStarted,
                &mut self.last_video_started,
                now,
                false,
                Duration::from_millis(120),
            ),
            "video_frame_completed" if !string(data, "jpeg_base64").is_empty() => sampled(
                Sampler::VideoPreview,
                &mut self.last_video_preview,
                now,
                false,
                Duration::from_millis(400),
            ),
            "video_frame_completed" | "video_tile_progress" => sampled(
                Sampler::VideoProgress,
                &mut self.last_video_progress,
                now,
                is_last_item(data, "frames_processed", "total_frames"),
                Duration::from_millis(100),
            ),
            "live_preview_frame"
                if string(data, "preview_kind") == "video"
                    && !string(data, "jpeg_base64").is_empty() =>
            {
                sampled(
                    Sampler::VideoPreview,
                    &mut self.last_video_preview,
                    now,
                    false,
                    Duration::from_millis(400),
                )
            }
            "live_preview_frame"
                if string(data, "preview_kind") == "source_video"
                    && !string(data, "jpeg_base64").is_empty() =>
            {
                sampled(
                    Sampler::SourceVideoPreview,
                    &mut self.last_source_video_preview,
                    now,
                    false,
                    Duration::from_millis(400),
                )
            }
            "live_preview_frame" => Pass::Now,
            // A job's finished picture exists in the engine (the message has no pixels): its
            // preview can be asked for by job_id. Only job_completed says the file is saved.
            "result_picture_ready" => Pass::Now,
            "benchmark_tile" => match string(data, "phase").as_str() {
                "reset" => Pass::Now,
                "started" => Pass::Now,
                "completed" if string(data, "jpeg_base64").is_empty() => Pass::Now,
                "completed" => sampled(
                    Sampler::BenchmarkTile,
                    &mut self.last_benchmark_tile_completed,
                    now,
                    is_last_item(data, "completed_tiles", "total_tiles"),
                    Duration::from_millis(75),
                ),
                _ => Pass::Drop,
            },
            "benchmark_progress" => sampled(
                Sampler::BenchmarkProgress,
                &mut self.last_benchmark_progress,
                now,
                is_last_item(data, "completed_frames", "total_frames"),
                Duration::from_millis(100),
            ),
            "job_completed"
            | "video_job_completed"
            | "job_cancelled"
            | "job_failed"
            | "benchmark_completed"
            | "benchmark_cancelled"
            | "benchmark_failed" => {
                self.job_id.clear();
                Pass::Now
            }
            _ => Pass::Now,
        }
    }

    /// The events to send now for `envelope`, in order: none, the held ones it must follow,
    /// itself. An event the sampler holds back replaces the held one of its kind.
    fn admit(&mut self, envelope: WorkerEnvelope, now: Instant) -> Vec<WorkerEnvelope> {
        let before = self.job_id.clone();
        let pass = self.pass(&envelope, now);
        // A new job: what the last one held back is out of date.
        if self.job_id != before && !self.job_id.is_empty() {
            self.held.clear();
        }
        let same_stage = envelope.message_type == "video_stage_progress" && {
            let stage = string(&envelope.data, "stage");
            let same = stage == self.video_stage;
            self.video_stage = stage;
            same
        };
        match pass {
            Pass::Drop => Vec::new(),
            Pass::Hold(sampler, due) => {
                self.held.retain(|(kind, _, _)| *kind != sampler);
                self.held.push((sampler, due, envelope));
                Vec::new()
            }
            Pass::Now => {
                let sampler = sampler_of(&envelope);
                let mut out = Vec::new();
                if let Some(sampler) = sampler {
                    // This one is newer than the held one of its kind.
                    self.held.retain(|(kind, _, _)| *kind != sampler);
                }
                let held_source = self.take_held_source_for(&envelope, now);
                if !keeps_held(&envelope, same_stage) {
                    let held = std::mem::take(&mut self.held);
                    for (sampler, _, held) in held {
                        // Sent now: the next of its kind waits a whole interval.
                        *self.last_sent(sampler) = Some(now);
                        out.push(held);
                    }
                }
                if let Some(held_source) = held_source {
                    out.push(held_source);
                }
                out.push(envelope);
                out
            }
        }
    }

    /// When the first held event is due, if any is held.
    fn next_due(&self) -> Option<Instant> {
        self.held.iter().map(|(_, due, _)| *due).min()
    }

    /// The held events whose interval has ended, oldest first; each counts as sent now.
    fn take_due(&mut self, now: Instant) -> Vec<WorkerEnvelope> {
        let existing = std::mem::take(&mut self.held);
        let pair_due_source = existing.iter().any(|(kind, due, src)| {
            *kind == Sampler::SourceVideoPreview
                && *due <= now
                && existing.iter().any(|(other_kind, other_due, other)| {
                    *other_kind != Sampler::SourceVideoPreview
                        && *other_due <= now
                        && Self::matches_held_source(src, other)
                })
        });
        let mut due_items = Vec::new();
        for (sampler, due, envelope) in existing {
            if due <= now && !(pair_due_source && sampler == Sampler::SourceVideoPreview) {
                due_items.push((sampler, envelope));
            } else {
                self.held.push((sampler, due, envelope));
            }
        }
        let mut out = Vec::new();
        for (sampler, envelope) in due_items {
            *self.last_sent(sampler) = Some(now);
            if let Some(held_source) = self.take_held_source_for(&envelope, now) {
                out.push(held_source);
            }
            out.push(envelope);
        }
        out
    }

    fn matches_held_source(held_source: &WorkerEnvelope, target: &WorkerEnvelope) -> bool {
        let is_enhanced_frame = matches!(
            target.message_type.as_str(),
            "tile_update" | "live_preview_frame"
        ) && string(&target.data, "preview_kind") != "source_video";
        if !is_enhanced_frame {
            return false;
        }
        let Some(target_frame) = target.data.get("frame_index").and_then(Value::as_u64) else {
            return false;
        };
        held_source
            .data
            .get("frame_index")
            .and_then(Value::as_u64)
            .is_some_and(|frame| frame <= target_frame)
    }

    fn take_held_source_for(
        &mut self,
        envelope: &WorkerEnvelope,
        now: Instant,
    ) -> Option<WorkerEnvelope> {
        let index = self.held.iter().position(|(kind, _, held)| {
            *kind == Sampler::SourceVideoPreview && Self::matches_held_source(held, envelope)
        })?;
        let (_, _, held_source) = self.held.remove(index);
        *self.last_sent(Sampler::SourceVideoPreview) = Some(now);
        Some(held_source)
    }

    fn last_sent(&mut self, sampler: Sampler) -> &mut Option<Instant> {
        match sampler {
            Sampler::Progress => &mut self.last_progress,
            Sampler::Tile => &mut self.last_tile_completed,
            Sampler::BenchmarkTile => &mut self.last_benchmark_tile_completed,
            Sampler::VideoStarted => &mut self.last_video_started,
            Sampler::VideoPreview => &mut self.last_video_preview,
            Sampler::SourceVideoPreview => &mut self.last_source_video_preview,
            Sampler::VideoProgress => &mut self.last_video_progress,
            Sampler::BenchmarkProgress => &mut self.last_benchmark_progress,
        }
    }

    fn reset_for(&mut self, job_id: String) {
        self.job_id = job_id;
        self.last_progress = None;
        self.last_tile_completed = None;
        self.last_benchmark_tile_completed = None;
        self.last_video_started = None;
        self.last_video_progress = None;
        self.last_video_preview = None;
        self.last_source_video_preview = None;
        self.last_benchmark_progress = None;
        self.video_stage.clear();
    }
}

/// The gate between an engine's reader and its flusher, and whether the engine stopped.
#[derive(Default)]
struct SharedGate {
    state: std::sync::Mutex<(WorkerEventGate, bool)>,
    wake: std::sync::Condvar,
}

/// Passes `envelope` through the gate and sends what goes out now, holding the gate so the
/// flusher cannot send in between. Whether anything went out; `None` once the gate broke.
fn admit_into(
    gate: &SharedGate,
    envelope: WorkerEnvelope,
    now: Instant,
    mut send: impl FnMut(WorkerEnvelope),
) -> Option<bool> {
    let mut guard = gate.state.lock().ok()?;
    let due = guard.0.next_due();
    let out = guard.0.admit(envelope, now);
    let sent = !out.is_empty();
    for envelope in out {
        send(envelope);
    }
    // The flusher sleeps until the first held event is due: wake it only when that is sooner.
    if guard
        .0
        .next_due()
        .is_some_and(|next| due.is_none_or(|due| next < due))
    {
        gate.wake.notify_one();
    }
    Some(sent)
}

/// Sends each held event once its interval ends, until the engine stops.
fn run_flusher(gate: &SharedGate, mut send: impl FnMut(WorkerEnvelope)) {
    let Ok(mut guard) = gate.state.lock() else {
        return;
    };
    loop {
        if guard.1 {
            return;
        }
        let now = Instant::now();
        guard = match guard.0.next_due() {
            None => match gate.wake.wait(guard) {
                Ok(guard) => guard,
                Err(_) => return,
            },
            Some(due) if due > now => match gate.wake.wait_timeout(guard, due - now) {
                Ok((guard, _)) => guard,
                Err(_) => return,
            },
            Some(_) => {
                for envelope in guard.0.take_due(now) {
                    send(envelope);
                }
                guard
            }
        };
    }
}

/// The engine stopped: what was held back is out of date, and the flusher ends. A reader
/// that panicked while holding the gate leaves it poisoned; it is closed all the same.
fn close_gate(gate: &SharedGate) {
    let mut guard = gate
        .state
        .lock()
        .unwrap_or_else(std::sync::PoisonError::into_inner);
    guard.0.held.clear();
    guard.1 = true;
    drop(guard);
    gate.wake.notify_all();
}

/// Closes the gate when the reader ends, however it ends.
struct CloseGateOnDrop(Arc<SharedGate>);

impl Drop for CloseGateOnDrop {
    fn drop(&mut self) {
        close_gate(&self.0);
    }
}

/// The sampler a forwarded event belongs to, so a held older one of its kind is dropped.
fn sampler_of(envelope: &WorkerEnvelope) -> Option<Sampler> {
    let jpeg = !string(&envelope.data, "jpeg_base64").is_empty();
    let completed = string(&envelope.data, "phase") == "completed";
    match envelope.message_type.as_str() {
        "progress" => Some(Sampler::Progress),
        "tile_update" if completed && jpeg => Some(Sampler::Tile),
        "benchmark_tile" if completed && jpeg => Some(Sampler::BenchmarkTile),
        "video_frame_started" => Some(Sampler::VideoStarted),
        "video_frame_completed" if jpeg => Some(Sampler::VideoPreview),
        "live_preview_frame" if string(&envelope.data, "preview_kind") == "video" && jpeg => {
            Some(Sampler::VideoPreview)
        }
        "live_preview_frame"
            if string(&envelope.data, "preview_kind") == "source_video" && jpeg =>
        {
            Some(Sampler::SourceVideoPreview)
        }
        "video_frame_completed" | "video_tile_progress" => Some(Sampler::VideoProgress),
        "benchmark_progress" => Some(Sampler::BenchmarkProgress),
        _ => None,
    }
}

/// Whether `envelope` may go out before the events held back: the frequent updates within a
/// stage (`same_stage`: a `video_stage_progress` of the stage already running, as de-flicker
/// sends for each frame). A held event then reaches the window within its interval, after
/// newer events of other kinds; where they share a field (the progress, the frames done) it
/// can set that back by up to one interval until the next event. A tile reset, a new stage,
/// a job starting or ending and anything else send the held events first.
fn keeps_held(envelope: &WorkerEnvelope, same_stage: bool) -> bool {
    match envelope.message_type.as_str() {
        // A reset clears the tiles drawn so far: an older tile must not follow it.
        "tile_update" | "benchmark_tile" => string(&envelope.data, "phase") != "reset",
        "video_stage_progress" => same_stage,
        "progress"
        | "video_frame_started"
        | "video_frame_completed"
        | "video_tile_progress"
        | "benchmark_progress"
        | "live_preview_frame"
        | "video_memory"
        | "log"
        | "warning" => true,
        _ => false,
    }
}

fn sampled(
    sampler: Sampler,
    last: &mut Option<Instant>,
    now: Instant,
    force: bool,
    interval: Duration,
) -> Pass {
    match last {
        Some(previous) if !force && now.duration_since(*previous) < interval => {
            Pass::Hold(sampler, *previous + interval)
        }
        _ => {
            *last = Some(now);
            Pass::Now
        }
    }
}

fn is_last_item(data: &Value, completed_key: &str, total_key: &str) -> bool {
    let completed = integer(data, completed_key);
    let total = integer(data, total_key);
    total > 0 && completed >= total
}

fn bundled_fallback_id(installed_id: Option<&str>, bundled_available: bool) -> Option<&str> {
    installed_id.filter(|_| bundled_available)
}

const WINDOWS_MAX_PATH: usize = 260;
const WINDOWS_ENGINE_LEAF_SLACK: usize = 90;
const WINDOWS_PATH_LIMIT_STDERR: &str = "The filename or extension is too long";
const WINDOWS_PATH_LIMIT_HINT: &str = "Move LocalSR closer to the drive root (for example C:\\LocalSR) or turn on Windows Long Paths: Windows's 260-character path limit blocked loading the engine.";

fn is_windows_path_limit_error(text: &str) -> bool {
    text.contains(WINDOWS_PATH_LIMIT_STDERR)
        || text.contains("WinError 206")
        || text.contains("os error 206")
}

fn shorten_windows_engine_path_with(
    path: &Path,
    shorten: impl FnOnce(&Path) -> Option<PathBuf>,
) -> PathBuf {
    if path.as_os_str().len() + WINDOWS_ENGINE_LEAF_SLACK < WINDOWS_MAX_PATH {
        return path.to_path_buf();
    }
    shorten(path)
        .filter(|short| short.as_os_str().len() < path.as_os_str().len() && short.exists())
        .unwrap_or_else(|| path.to_path_buf())
}

#[cfg(windows)]
fn shorten_windows_engine_path(path: &Path) -> PathBuf {
    use std::{
        ffi::OsString,
        os::windows::ffi::{OsStrExt, OsStringExt},
    };

    #[link(name = "kernel32")]
    extern "system" {
        fn GetShortPathNameW(long_path: *const u16, short_path: *mut u16, buffer_chars: u32)
            -> u32;
    }

    fn query_short(wide: &[u16]) -> Option<Vec<u16>> {
        // SAFETY: `wide` is NUL-terminated; the first call obtains the required UTF-16 buffer
        // length with terminator, and the second writes at most `needed` UTF-16 units.
        unsafe {
            let needed = GetShortPathNameW(wide.as_ptr(), std::ptr::null_mut(), 0);
            if needed == 0 {
                return None;
            }
            let mut buffer = vec![0u16; needed as usize];
            let written = GetShortPathNameW(wide.as_ptr(), buffer.as_mut_ptr(), needed);
            if written == 0 || written >= needed {
                return None;
            }
            buffer.truncate(written as usize);
            Some(buffer)
        }
    }

    shorten_windows_engine_path_with(path, |target| {
        let raw: Vec<u16> = target
            .as_os_str()
            .encode_wide()
            .chain(std::iter::once(0))
            .collect();
        if let Some(short) = query_short(&raw) {
            return Some(PathBuf::from(OsString::from_wide(&short)));
        }
        let text = target.to_string_lossy();
        if !text.starts_with(r"\\?\") {
            let verbatim = if let Some(rest) = text.strip_prefix(r"\\") {
                format!(r"\\?\UNC\{rest}")
            } else {
                format!(r"\\?\{text}")
            };
            let wide: Vec<u16> = std::ffi::OsStr::new(&verbatim)
                .encode_wide()
                .chain(std::iter::once(0))
                .collect();
            if let Some(short) = query_short(&wide) {
                let decoded = String::from_utf16_lossy(&short);
                let stripped = if let Some(rest) = decoded.strip_prefix(r"\\?\UNC\") {
                    format!(r"\\{rest}")
                } else if let Some(rest) = decoded.strip_prefix(r"\\?\") {
                    rest.to_owned()
                } else {
                    decoded
                };
                return Some(PathBuf::from(stripped));
            }
        }
        None
    })
}

#[cfg(not(windows))]
fn shorten_windows_engine_path(path: &Path) -> PathBuf {
    shorten_windows_engine_path_with(path, |_| None)
}

/// Where to turn when an installed engine fails and no engine beside the app may take over
/// (on Windows CUDA, only the one this version's installer named may).
const INSTALLED_ENGINE_FAILED_HINT: &str =
    "Verify it or download it again under Settings › Performance › Engine.";

/// The status after the engine stopped too often: an installed engine with nothing to fall
/// back to points to the Engine settings.
fn repeated_stop_detail(installed_failed: bool, bundled_available: bool) -> String {
    if installed_failed && !bundled_available {
        format!("The installed engine repeatedly stopped. {INSTALLED_ENGINE_FAILED_HINT}")
    } else {
        "The inference engine repeatedly stopped. Try again, or restart LocalSR.".into()
    }
}

fn engine_give_up_detail(
    crash: Option<EngineCrash>,
    installed_failed: bool,
    bundled_available: bool,
) -> String {
    if crash == Some(EngineCrash::PathTooLong) {
        WINDOWS_PATH_LIMIT_HINT.to_owned()
    } else {
        repeated_stop_detail(installed_failed, bundled_available)
    }
}

fn spawn_failure_fallback<'a>(
    installed_id: Option<&'a str>,
    bundled_available: bool,
    error: &str,
) -> AppResult<&'a str> {
    bundled_fallback_id(installed_id, bundled_available).ok_or_else(|| {
        AppError::Worker(if is_windows_path_limit_error(error) {
            format!(
                "could not start the LocalSR inference engine: {error}. \
                 {WINDOWS_PATH_LIMIT_HINT}"
            )
        } else if installed_id.is_some() {
            format!(
                "could not start the LocalSR inference engine: {error}. \
                 {INSTALLED_ENGINE_FAILED_HINT}"
            )
        } else {
            format!("could not start the LocalSR inference engine: {error}")
        })
    })
}

fn confirm_engine_start(state: &AppState, id: &str, token: &str) {
    let retired = {
        let Ok(_engine_files) = lock(&state.worker.engine_files) else {
            return;
        };
        crate::updates::confirm_engine_start(&state.paths.next_root, id, token)
    };
    match retired {
        Ok(Some(retired)) => crate::updates::remove_engine_tree_if_real(&retired),
        Ok(None) => {}
        Err(error) => eprintln!("LocalSR could not retire the previous engine: {error}"),
    }
}

fn activate_bundled_fallback(state: &AppState, failed_id: &str) -> AppResult<()> {
    lock(&state.worker.failed_engines)?.insert(failed_id.to_owned());
    state
        .worker
        .use_bundled_fallback
        .store(true, Ordering::SeqCst);
    Ok(())
}

/// Guard worker launch under `engine_files`: returns `Ok(true)` when a new child may be
/// spawned, `Ok(false)` when the app is shutting down or a worker is already active, and
/// `Err` if a previous worker's channel closed while its OS process is still exiting.
fn preflight_start_worker(state: &AppState) -> AppResult<bool> {
    if state.worker.shutting_down.load(Ordering::SeqCst)
        || state.worker.app_shutting_down.load(Ordering::SeqCst)
        || crate::quit_in_progress(state)
    {
        return Ok(false);
    }
    if lock(&state.worker.sender)?.is_some() {
        return Ok(false);
    }
    if state.worker.pid.load(Ordering::SeqCst) != 0 {
        return Err(AppError::Worker(
            "The previous inference worker is still stopping.".into(),
        ));
    }
    Ok(true)
}

pub fn start_worker(state: Arc<AppState>, app: AppHandle) -> AppResult<()> {
    let engine_files = lock(&state.worker.engine_files)?;
    if !preflight_start_worker(&state)? {
        return Ok(());
    }

    let low_priority = effective_low_priority(&state);
    *lock(&state.edit_runtime)? = String::new();
    let specification = resolve_worker_command(&state, &app)?;
    let pending_start = specification.installed_engine_id.as_ref().and_then(|id| {
        crate::updates::pending_engine_token(&state.paths.next_root, id)
            .map(|token| (id.clone(), token))
    });
    state.worker.using_installed_engine.store(
        specification.installed_engine_id.is_some(),
        Ordering::SeqCst,
    );
    state
        .worker
        .engine_ready_seen
        .store(false, Ordering::SeqCst);
    if !app_shutdown_active(&state) {
        state.video_preview.reopen();
    }
    let program = shorten_windows_engine_path(&specification.program);
    *lock(&state.edit_runtime)? = crate::editing::runtime_path(&state.paths, program.parent());
    let mut command = Command::new(&program);
    command.args(&specification.arguments);
    set_helper_overrides(&mut command)?;
    {
        let settings = lock(&state.settings)?;
        set_hardware_video_environment(&mut command, &settings, |name| {
            env::var_os(name).is_some_and(|value| !value.is_empty())
        });
    }
    crate::process_priority::configure_command(&mut command, low_priority);
    command
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    // The engine starts FFmpeg and the system media helper. Stopping the engine has
    // to stop them too, so they stay in its process group (or Job Object).
    lead_own_group(&mut command);
    if let Some(directory) = &specification.working_directory {
        command.current_dir(shorten_windows_engine_path(directory));
    }
    if let Some(path) = &specification.python_path {
        command.env("PYTHONPATH", path);
        command.env("PYTHONUTF8", "1");
    }
    command.env("PYTHONUNBUFFERED", "1");
    command.env("LOCALSR_MODEL_DIR", state.model_root());
    command.env(
        "LOCALSR_NVIDIA_PACK_DIR",
        state.paths.next_root.join("nvidia-pack"),
    );
    if let Some(edition) = crate::types::BuildInfo::current().edition {
        command.env("LOCALSR_EDITION", edition);
    } else {
        command.env_remove("LOCALSR_EDITION");
    }
    if let Some(mlx_dir) = crate::engine_manager::installed_mlx_runtime_dir(&state.paths.next_root)
    {
        command.env("LOCALSR_MLX_DIR", mlx_dir);
    } else {
        command.env_remove("LOCALSR_MLX_DIR");
    }
    #[cfg(feature = "devdiag")]
    {
        command.env("LOCALSR_DEVDIAG", "1");
        command.env("LOCALSR_DEVDIAG_DIR", state.paths.next_root.join("devdiag"));
    }
    crate::devdiag::record!(
        "worker_spawn",
        "engine",
        "installed" => specification.installed_engine_id.is_some()
    );
    let crashed_engine = state.worker.crashed_engine.swap(0, Ordering::SeqCst);
    if crashed_engine != 0 {
        command.env("LOCALSR_CRASHED_ENGINE", crashed_engine.to_string());
    }
    let hung_engine = state.worker.hung_engine.swap(0, Ordering::SeqCst);
    if hung_engine != 0 {
        command.env("LOCALSR_HUNG_ENGINE", hung_engine.to_string());
    }

    let mut child = match command.spawn() {
        Ok(child) => child,
        Err(error) => {
            // The next attempt still has to tell its engine which one crashed.
            if crashed_engine != 0 {
                state
                    .worker
                    .crashed_engine
                    .store(crashed_engine, Ordering::SeqCst);
            }
            if hung_engine != 0 {
                state
                    .worker
                    .hung_engine
                    .store(hung_engine, Ordering::SeqCst);
            }
            if specification
                .installed_engine_id
                .as_deref()
                .is_some_and(|id| {
                    crate::updates::restore_verified_engine_backup(&state.paths.next_root, id)
                        .unwrap_or(false)
                })
            {
                drop(engine_files);
                return start_worker(state, app);
            }
            let id = spawn_failure_fallback(
                specification.installed_engine_id.as_deref(),
                compatible_bundled_engine_executable(&app).is_some(),
                &error.to_string(),
            )?;
            activate_bundled_fallback(&state, id)?;
            let _ = crate::updates::deactivate_active_engine(&state.paths);
            state
                .worker
                .using_installed_engine
                .store(false, Ordering::SeqCst);
            if let Ok(mut runtime) = state.runtime.lock() {
                runtime.status_title = "Switched to bundled engine".into();
                runtime.status_detail =
                    "The installed engine failed to start; using the bundled engine instead."
                        .into();
            }
            emit_state_changed(&app);
            drop(engine_files);
            return start_worker(state, app);
        }
    };
    state.worker.pid.store(child.id(), Ordering::SeqCst);
    let tree = ProcessTree::new(&child);
    let stdin = child
        .stdin
        .take()
        .ok_or_else(|| AppError::Worker("worker stdin was not available".into()))?;
    let stdout = child
        .stdout
        .take()
        .ok_or_else(|| AppError::Worker("worker stdout was not available".into()))?;
    let stderr = child
        .stderr
        .take()
        .ok_or_else(|| AppError::Worker("worker stderr was not available".into()))?;

    let generation = state.worker.generation.fetch_add(1, Ordering::SeqCst) + 1;
    state.worker.finished_job.store(false, Ordering::SeqCst);
    let (sender, receiver) = mpsc::channel::<String>();
    *lock(&state.worker.sender)? = Some(sender);
    *lock(&state.worker.verified_run)? = Some(VerifiedRun {
        command: specification.clone(),
        install_token: pending_start.as_ref().map(|(_, token)| token.clone()),
    });
    drop(engine_files);
    let unsaved = {
        let mut runtime = lock(&state.runtime)?;
        runtime.worker = "starting".into();
        runtime.status_title = "Starting engine".into();
        runtime.status_detail = "The inference process is loading.".into();
        // A new engine has run nothing yet.
        runtime.hardware_note.clear();
        runtime.engine_retry = false;
        runtime.take_saving()
    };
    cleanup_stopped_worker_previews(&state, unsaved);
    crate::patch_preview::engine_started(&state);
    crate::autopilot::engine_started(&state);
    emit_state_changed(&app);

    thread::spawn(move || {
        let mut writer = stdin;
        for message in receiver {
            if writeln!(writer, "{message}")
                .and_then(|_| writer.flush())
                .is_err()
            {
                break;
            }
        }
    });

    let reader_state = state.clone();
    let reader_app = app.clone();
    let drained = Arc::new(AtomicBool::new(false));
    let reader_drained = drained.clone();
    let overflowed = Arc::new(AtomicBool::new(false));
    let reader_overflowed = overflowed.clone();
    let starting_install = pending_start.clone();
    // The gate and the thread that sends what it held back once its interval ends. Both
    // threads send while holding the gate, so events reach the window in order.
    let gate = Arc::new(SharedGate::default());
    let flusher_gate = gate.clone();
    let flusher_state = state.clone();
    let flusher_app = app.clone();
    thread::spawn(move || {
        run_flusher(&flusher_gate, |envelope| {
            handle_worker_envelope(&flusher_state, &flusher_app, envelope, generation)
        })
    });
    thread::spawn(move || {
        // However the reader ends, even in a panic, the flusher ends with it.
        let close_gate = CloseGateOnDrop(gate.clone());
        let mut pending_start = pending_start;
        let mut reader = BufReader::new(stdout);
        let mut line = Vec::new();
        loop {
            match read_frame(&mut reader, MAX_ENGINE_LINE_BYTES, &mut line) {
                Ok(Frame::Line) => {}
                Ok(Frame::End) | Err(_) => break,
                Ok(Frame::TooLong) => {
                    // An engine that sends a message this long is faulty. The
                    // supervisor stops it and the usual restart takes over.
                    eprintln!("LocalSR stopped the inference engine: a message passed {MAX_ENGINE_LINE_BYTES} bytes");
                    reader_overflowed.store(true, Ordering::SeqCst);
                    break;
                }
            }
            match serde_json::from_slice::<WorkerEnvelope>(&line) {
                Ok(envelope) => {
                    if reader_state.worker.generation.load(Ordering::SeqCst) != generation {
                        break;
                    }
                    if matches!(
                        envelope.message_type.as_str(),
                        "tile_update" | "result_picture_ready"
                    ) {
                        if let Some(mut timing) = reader_state
                            .photo_timings
                            .as_ref()
                            .and_then(|timing| timing.lock().ok())
                        {
                            timing.worker_event(&envelope);
                        }
                    }
                    let Some(sent) = admit_into(&gate, envelope, Instant::now(), |envelope| {
                        handle_worker_envelope(&reader_state, &reader_app, envelope, generation)
                    }) else {
                        break;
                    };
                    if sent && reader_state.worker.engine_ready_seen.load(Ordering::SeqCst) {
                        if let Some((id, token)) = pending_start.take() {
                            // Deleting the backup takes a while; the reader keeps
                            // forwarding worker messages meanwhile.
                            let confirm_state = reader_state.clone();
                            thread::spawn(move || {
                                confirm_engine_start(&confirm_state, &id, &token)
                            });
                        }
                    }
                }
                Err(_) => {
                    let warning = WorkerEnvelope {
                        message_type: "warning".into(),
                        data: json!({"message": "The inference engine sent an invalid response."}),
                    };
                    let _ = reader_app.emit("worker-message", warning);
                }
            }
            // One large preview must not keep its buffer for the rest of the session.
            line.shrink_to(READ_BUFFER_KEEP_BYTES);
        }
        // The engine stopped: what was held back is out of date.
        drop(close_gate);
        reader_drained.store(true, Ordering::SeqCst);
    });

    let engine_stderr = Arc::new(std::sync::Mutex::new(StderrTail::default()));
    let stderr_tail = engine_stderr.clone();
    let stderr_drained = Arc::new(AtomicBool::new(false));
    let stderr_reader_drained = stderr_drained.clone();
    let stderr_state = state.clone();
    thread::spawn(move || {
        drain_engine_stderr(stderr, &stderr_tail, |line| {
            stderr_state.crop_trace.engine_error_line(line)
        });
        stderr_reader_drained.store(true, Ordering::SeqCst);
    });

    thread::spawn(move || {
        // The jobs a cancellation covered when it had to stop the engine.
        let mut forced_jobs: Vec<String> = Vec::new();
        let mut restart_requested: Option<Instant> = None;
        let engine_pid = child.id();
        let engine_started = Instant::now();
        let mut stopped_by_app = false;
        let status = loop {
            match tree.try_wait(&mut child) {
                Ok(Some(status)) => break Ok(status),
                Err(error) => break Err(error),
                Ok(None) => {}
            }
            if state.worker.shutting_down.load(Ordering::SeqCst) {
                stopped_by_app = true;
                tree.terminate();
                let _ = child.kill();
                break tree.wait(&mut child);
            }
            if overflowed.load(Ordering::SeqCst) {
                // Not an app-requested stop: the engine failed, and the restart
                // counter says so.
                tree.terminate();
                let _ = child.kill();
                break tree.wait(&mut child);
            }
            let restarting = state
                .runtime
                .lock()
                .map(|runtime| runtime.worker == "restarting")
                .unwrap_or(false);
            if restart_overdue(restarting, &mut restart_requested, Instant::now()) {
                // The engine asked for a restart but has not exited, for example because
                // freeing a lost GPU hangs; the queue waits for its replacement.
                state.worker.hung_engine.store(engine_pid, Ordering::SeqCst);
                stopped_by_app = true;
                tree.terminate();
                let _ = child.kill();
                break tree.wait(&mut child);
            }
            if let Ok(mut cancellation) = state.worker.cancellation.lock() {
                if cancellation.expired(Instant::now())
                    && state
                        .runtime
                        .lock()
                        .is_ok_and(|runtime| runtime.saving.is_empty())
                {
                    // This lock also protects terminal envelopes: a completion
                    // cannot dispatch another job while its process is killed.
                    cancellation.resetting = true;
                    forced_jobs = forced_cancel_jobs(&cancellation);
                    if let Ok(mut runtime) = state.runtime.lock() {
                        runtime.status_title = "Cancelling".into();
                        runtime.status_detail =
                            "Stopping the inference engine and releasing memory…".into();
                    }
                    emit_state_changed(&app);
                    stopped_by_app = true;
                    tree.terminate();
                    let _ = child.kill();
                    break tree.wait(&mut child);
                }
            }
            thread::sleep(Duration::from_millis(100));
        };
        // Whatever ended the engine, nothing it started may outlive it: a helper
        // would keep writing into scratch the host removes next.
        tree.terminate();
        if !stopped_by_app && engine_crashed(&status) {
            state
                .worker
                .crashed_engine
                .store(engine_pid, Ordering::SeqCst);
        }
        if state.worker.generation.load(Ordering::SeqCst) == generation {
            if let Ok(mut runtime) = state.runtime.lock() {
                mark_exited(&mut runtime);
            }
        }
        if forced_jobs.is_empty() && !state.worker.shutting_down.load(Ordering::SeqCst) {
            // Read what the engine wrote before it exited, such as the failure that asks
            // for this restart, before its messages stop counting. Bounded: a helper
            // process that still holds the pipe must not hold up recovery.
            let deadline = Instant::now() + OUTPUT_DRAIN_LIMIT;
            while (!drained.load(Ordering::SeqCst) || !stderr_drained.load(Ordering::SeqCst))
                && Instant::now() < deadline
            {
                thread::sleep(Duration::from_millis(20));
            }
        }
        let stderr_text = engine_stderr
            .lock()
            .ok()
            .map(|tail| tail.text())
            .unwrap_or_default();
        let crash = (!stopped_by_app && !state.worker.shutting_down.load(Ordering::SeqCst))
            .then(|| classify_engine_exit(&status, &stderr_text))
            .flatten();
        if crash == Some(EngineCrash::Gpu) {
            state
                .worker
                .crashed_engine
                .store(engine_pid, Ordering::SeqCst);
            if let Err(error) = remember_gpu_crash(&state.paths) {
                eprintln!("LocalSR could not remember the GPU failure: {error}");
            }
        }
        record_engine_exit_report(&state, &status, stopped_by_app, &stderr_text);
        clear_pending_on_engine_exit(&state);
        if supervisor_should_return(&state.worker, generation) {
            let _ = state.worker.pid.compare_exchange(
                engine_pid,
                0,
                Ordering::SeqCst,
                Ordering::SeqCst,
            );
            return;
        }
        let _ =
            state
                .worker
                .pid
                .compare_exchange(engine_pid, 0, Ordering::SeqCst, Ordering::SeqCst);
        state.worker.generation.fetch_add(1, Ordering::SeqCst);
        if let Ok(mut sender) = state.worker.sender.lock() {
            *sender = None;
        }
        let _ = state.worker.run_job_ids.lock().map(|mut ids| ids.clear());
        let mut stopping = forced_jobs.clone();
        let cleanup_error = lock(&state.worker.cancellation)
            .and_then(|mut cancellation| {
                stopping = cancellation.requested_ids();
                cancellation.finish()
            })
            .err();
        let mut requested_restart = false;
        // Jobs to settle in the database once `runtime` is released: `snapshot()`
        // locks `database` before `runtime`, so taking both here in the other
        // order could deadlock.
        let mut to_settle = None;
        let mut stale_steps = Vec::new();
        if let Ok(mut preparing) = state.worker.preparing_models.lock() {
            preparing.clear();
        }
        if let Ok(mut runtime) = state.runtime.lock() {
            clear_preparing_downloads(&mut runtime);
            // The killed or crashed engine's job ends here, its route note with it.
            let active = runtime.take_active_job();
            stale_steps = runtime.take_job_steps();
            // The engine wrote these; whatever it had not renamed into place is gone.
            if !runtime.saving.is_empty() {
                state.worker.save_failures.fetch_add(1, Ordering::SeqCst);
            }
            stale_steps.extend(runtime.take_saving());
            if let Some(run) = runtime.step_files_run.take() {
                let _ = std::fs::remove_dir_all(run.directory);
            }
            // A batch's unfinished photos, or the one active job.
            let mut active_ids = std::mem::take(&mut runtime.active_batch_job_ids);
            if active_ids.is_empty() && !active.is_empty() {
                active_ids.push(active);
            }
            requested_restart = runtime.worker == "restarting" && forced_jobs.is_empty();
            let last_confirmed_stage = runtime.status_title.clone();
            let exit_summary = match &status {
                Ok(exit) => format!("The inference engine exited with {exit}"),
                Err(error) => {
                    format!("The inference engine could not report its exit status: {error}")
                }
            };
            let interruption = match crash {
                Some(EngineCrash::Memory) => EngineCrash::Memory.reason().to_owned(),
                Some(EngineCrash::Gpu) => {
                    format!("{}. {GPU_CRASH_HINT}", EngineCrash::Gpu.reason())
                }
                Some(EngineCrash::PathTooLong) => WINDOWS_PATH_LIMIT_HINT.to_owned(),
                None => worker_interruption_detail(&exit_summary, &last_confirmed_stage),
            };
            runtime.worker = "unavailable".into();
            if crash == Some(EngineCrash::Gpu) {
                runtime.status_title = EngineCrash::Gpu.reason().into();
            } else if requested_restart {
                // Keep the failure that asked for the restart on screen; it already says
                // that the engine restarts.
            } else {
                runtime.status_title = if forced_jobs.is_empty() {
                    "Engine stopped"
                } else {
                    "Cancelled"
                }
                .into();
            }
            runtime.status_detail = if crash.is_some() {
                interruption.clone()
            } else if requested_restart {
                std::mem::take(&mut runtime.status_detail)
            } else if forced_jobs.is_empty() {
                format!("{interruption} Restarting…")
            } else if let Some(error) = cleanup_error {
                format!("Work stopped. Could not remove its temporary directory: {error}. Restarting engine…")
            } else {
                "Work stopped; temporary output removed. Restarting engine…".into()
            };
            runtime.estimated_remaining_seconds = 0.0;
            to_settle = Some((active_ids, stopping, interruption));
        }
        if let Some((active_ids, forced, interruption)) = to_settle {
            if let Ok(database) = state.database.lock() {
                settle_stopped_jobs(&database, &active_ids, &forced, &interruption);
            }
        }
        cleanup_stopped_worker_previews(&state, stale_steps);
        crate::stay_awake::sync(&state);
        emit_state_changed(&app);

        let failed = forced_jobs.is_empty() && !requested_restart;
        let failed_to_start = specification
            .installed_engine_id
            .as_deref()
            .filter(|_| !state.worker.engine_ready_seen.load(Ordering::SeqCst));
        let finished_job = state.worker.finished_job.swap(false, Ordering::SeqCst);
        let bundled_available = compatible_bundled_engine_executable(&app).is_some();
        if let Some(delay) = restart_delay(
            &state.worker.restart_count,
            engine_started.elapsed(),
            finished_job,
            failed,
        ) {
            thread::sleep(delay);
            if let Err(error) = start_worker(state.clone(), app.clone()) {
                give_up_on_engine(&state, &app, error.to_string());
            }
        } else if failed_to_start.is_some()
            && starting_install.as_ref().is_some_and(|(id, token)| {
                let Ok(_engine_files) = lock(&state.worker.engine_files) else {
                    return false;
                };
                crate::updates::pending_engine_token(&state.paths.next_root, id).as_ref()
                    == Some(token)
                    && crate::updates::restore_verified_engine_backup(&state.paths.next_root, id)
                        .unwrap_or(false)
            })
        {
            state.worker.restart_count.store(0, Ordering::SeqCst);
            if let Err(error) = start_worker(state.clone(), app.clone()) {
                give_up_on_engine(&state, &app, error.to_string());
            }
        } else if let Some(id) = bundled_fallback_id(failed_to_start, bundled_available) {
            if let Err(error) = activate_bundled_fallback(&state, id) {
                give_up_on_engine(&state, &app, error.to_string());
                return;
            }
            let _ = crate::updates::deactivate_active_engine(&state.paths);
            state
                .worker
                .using_installed_engine
                .store(false, Ordering::SeqCst);
            if let Ok(mut runtime) = state.runtime.lock() {
                runtime.status_title = "Switched to bundled engine".into();
                runtime.status_detail =
                    "The installed engine failed to start; using the bundled engine instead."
                        .into();
            }
            emit_state_changed(&app);
            if let Err(error) = start_worker(state.clone(), app.clone()) {
                give_up_on_engine(&state, &app, error.to_string());
            }
        } else {
            give_up_on_engine(
                &state,
                &app,
                engine_give_up_detail(
                    crash,
                    specification.installed_engine_id.is_some(),
                    bundled_available,
                ),
            );
        }
    });

    Ok(())
}

/// The priority the engine runs at now: the choice made in Advanced, else the default.
pub fn effective_low_priority(state: &AppState) -> bool {
    let chosen = state
        .run_low_priority
        .lock()
        .ok()
        .and_then(|choice| *choice);
    chosen.unwrap_or_else(|| {
        state
            .settings
            .lock()
            .map(|settings| settings.low_priority)
            .unwrap_or(false)
    })
}

pub fn apply_low_priority(state: &AppState, low_priority: bool) {
    let pid = state.worker.pid.load(Ordering::SeqCst);
    if pid != 0 {
        crate::process_priority::apply_to_pid(pid, low_priority);
    }
    state.video_preview.apply_low_priority(low_priority);
    let _ = send(
        state,
        &json!({
            "type": "set_low_priority",
            "data": {"low_priority": low_priority}
        }),
    );
}

pub fn send(state: &AppState, message: &Value) -> AppResult<()> {
    let encoded = serde_json::to_string(message)?;
    {
        let guard = lock(&state.worker.sender)?;
        let sender = guard.as_ref().ok_or_else(|| {
            AppError::coded(
                "errors.host.engineNotReady",
                "The inference engine is not ready.",
            )
        })?;
        sender
            .send(encoded)
            .map_err(|_| AppError::Worker("the inference engine connection closed".into()))?;
    }
    if matches!(
        message["type"].as_str(),
        Some(
            "job_request"
                | "image_batch_request"
                | "video_job_request"
                | "edit_job_request"
                | "benchmark_request"
        )
    ) {
        *lock(&state.worker.last_prepare)? = None;
    }
    Ok(())
}

/// The most queued photos one image batch request carries (the engine's limit too).
const MAX_BATCH_PHOTOS: usize = 64;
/// Catalog architectures the Neural Engine runs (SPAN, RRDBNet under both catalog names,
/// FBCNN). The engine checks again and runs any photo it cannot batch as an ordinary job.
const BATCH_ARCHITECTURES: [&str; 4] = ["SPAN", "ESRGAN", "RealESRGAN", "FBCNN"];

#[derive(Clone, Copy)]
enum BatchPolicy {
    CoreMlOnly,
    Pipelined,
}

enum BatchSupport {
    None,
    CoreMlOnly(Vec<String>),
    Pipelined,
}

/// The recipe the photos of one batch share: the whole request apart from each
/// photo's identity and paths. Under `CoreMlOnly`, restricted to Apple's GPU with
/// the Neural Engine on; under `Pipelined`, allowed on every device.
fn image_batch_key(message: &Value, policy: BatchPolicy) -> Option<Value> {
    let data = &message["data"];
    let face = data["face_model_path"]
        .as_str()
        .is_some_and(|path| !path.is_empty());
    let stages = data["stages"].as_array();
    let coreml_only = matches!(policy, BatchPolicy::CoreMlOnly);
    if message["type"] != "job_request"
        || (coreml_only && (data["device"] != "mps" || data["neural_engine"] == false))
        || data["run_alone"] == true
        || face
        || stages.is_some_and(|stages| {
            stages.len() != 1
                || stages[0]["kind"] == "face_restore"
                // Reflections takes most of the graphics memory in the editing runtime: each
                // photo with it is a job of its own.
                || stages[0]["step"] == "dereflect"
                || stages[0].get("params").is_some_and(|v| !v.is_null())
                || stages[0].get("mask_path").is_some_and(|v| !v.is_null())
                || stages[0]["model_path"].as_str().is_none_or(str::is_empty)
        })
    {
        return None;
    }
    let mut key = data.as_object()?.clone();
    for field in [
        "job_id",
        "image_path",
        "output_path",
        "scratch_directory",
        "output_temporary_directory",
        "expected_output_dir_identity",
        "expected_scratch_dir_identity",
        "expected_source_file_identity",
    ] {
        key.remove(field);
    }
    Some(Value::Object(key))
}

#[cfg(test)]
fn next_dispatch(
    window: &[crate::database::PendingJob],
    batch_model: impl Fn(&str) -> bool,
) -> AppResult<Option<(Vec<String>, Value)>> {
    next_dispatch_for(window, BatchPolicy::CoreMlOnly, batch_model)
}

/// What to send next: the first queued job, alone or with the queued photos right
/// behind it that share its recipe; a batch never reaches past a different job.
fn next_dispatch_for(
    window: &[crate::database::PendingJob],
    policy: BatchPolicy,
    batch_model: impl Fn(&str) -> bool,
) -> AppResult<Option<(Vec<String>, Value)>> {
    let Some(first) = window.first() else {
        return Ok(None);
    };
    let message: Value = serde_json::from_str(&first.request_json)?;
    let mut ids = vec![first.id.clone()];
    let mut jobs = vec![message["data"].clone()];
    if let Some(key) = image_batch_key(&message, policy)
        .filter(|_| batch_model(message["data"]["model_path"].as_str().unwrap_or_default()))
    {
        for job in window.iter().skip(1).take(MAX_BATCH_PHOTOS - 1) {
            let Ok(next) = serde_json::from_str::<Value>(&job.request_json) else {
                break;
            };
            if image_batch_key(&next, policy).as_ref() != Some(&key) {
                break;
            }
            ids.push(job.id.clone());
            jobs.push(next["data"].clone());
        }
    }
    if ids.len() == 1 {
        let mut message = message;
        if let Some(data) = message["data"].as_object_mut() {
            data.remove("run_alone");
        }
        return Ok(Some((ids, message)));
    }
    let batch = json!({"type": "image_batch_request", "data": {"jobs": jobs}});
    Ok(Some((ids, batch)))
}

/// How this engine supports photo batches on this platform.
fn batch_support(state: &AppState, platform: bool) -> AppResult<BatchSupport> {
    let (pipelined, v1) = lock(&state.engine)?
        .as_ref()
        .map_or((false, false), |engine| {
            (
                engine.features.iter().any(|f| f == "image_batch_pipelined"),
                engine.features.iter().any(|f| f == "image_batch_v1"),
            )
        });
    if pipelined {
        return Ok(BatchSupport::Pipelined);
    }
    if !(platform && v1) {
        return Ok(BatchSupport::None);
    }
    let paths = lock(&state.catalog)?
        .models
        .iter()
        .filter(|model| BATCH_ARCHITECTURES.contains(&model.architecture.as_str()))
        .filter_map(|model| model.installed_path.clone())
        .collect();
    Ok(BatchSupport::CoreMlOnly(paths))
}

pub fn dispatch_next(state: &Arc<AppState>, app: &AppHandle) -> AppResult<()> {
    let _scheduler = lock(&state.scheduler)?;
    dispatch_next_locked(state, app)
}

pub fn pause_queue(state: &AppState, app: &AppHandle) {
    let Ok(_scheduler) = lock(&state.scheduler) else {
        return;
    };
    set_queue_paused_locked(state, true);
    crate::stay_awake::sync(state);
    emit_state_changed(app);
}

pub fn resume_queue(state: &Arc<AppState>, app: &AppHandle) -> AppResult<()> {
    let _scheduler = lock(&state.scheduler)?;
    set_queue_paused_locked(state, false);
    emit_state_changed(app);
    dispatch_next_locked(state, app)
}

pub(crate) fn set_queue_paused_locked(state: &AppState, paused: bool) {
    state.worker.queue_paused.store(paused, Ordering::SeqCst);
    if let Ok(mut runtime) = state.runtime.lock() {
        runtime.queue_paused = paused;
    }
}

pub fn dispatch_next_locked(state: &Arc<AppState>, app: &AppHandle) -> AppResult<()> {
    if begin_dispatch(state, cfg!(target_os = "macos"))? {
        emit_state_changed(app);
    }
    Ok(())
}

/// Send the next job or photo batch (batches only where `batches` holds: on a Mac);
/// true when something was sent or a job was failed, so the window needs to know.
fn begin_dispatch(state: &Arc<AppState>, batches: bool) -> AppResult<bool> {
    tidy_before_dispatch(state);
    let mut changed = false;
    let outcome = loop {
        match dispatch_once(state, batches)? {
            Dispatch::Sent => break Ok(true),
            Dispatch::Idle => break Ok(changed),
            // The job at the head of the queue failed; the next one is looked at.
            Dispatch::Failed => changed = true,
        }
    };
    if changed {
        tidy_before_dispatch(state);
    }
    crate::stay_awake::sync(state);
    outcome
}

/// Release copies and model holds as soon as their jobs leave the queue. Callers hold
/// the scheduler so cleanup sees either the pending snapshot or the committed queue rows.
pub(crate) fn tidy_before_dispatch(state: &AppState) {
    tidy_queue(state, false);
}

/// Once the engine has exited, only jobs waiting for the next session need their copies.
pub(crate) fn tidy_after_shutdown(state: &AppState) {
    if let Ok(_scheduler) = lock(&state.scheduler) {
        tidy_queue(state, state.worker.pid.load(Ordering::SeqCst) == 0);
    }
}

fn tidy_queue(state: &AppState, queued_only: bool) {
    let Ok((jobs, failed_jobs)) = lock(&state.database).and_then(|database| {
        Ok((
            database.unfinished_jobs(queued_only)?,
            database.visible_failed_jobs()?,
        ))
    }) else {
        return;
    };
    let requests: Vec<Value> = jobs
        .iter()
        .chain(&failed_jobs)
        .filter_map(|job| {
            serde_json::from_str::<Value>(&job.request_json)
                .ok()
                .filter(|request| request["data"]["job_id"].as_str() == Some(job.id.as_str()))
        })
        .collect();
    let keep = crate::reference_copies::named_folders(&requests);
    state.reference_copies.sweep(&state.paths.next_root, &keep);
    let waiting_or_running = jobs.into_iter().map(|job| job.id).collect();
    state.grants.release_model_holds(&waiting_or_running);
}

enum Dispatch {
    Sent,
    Idle,
    Failed,
}

#[cfg(test)]
std::thread_local! {
    /// Runs once between the two reads of the queue in `dispatch_once`.
    static BETWEEN_QUEUE_READS: std::cell::Cell<Option<Box<dyn FnOnce()>>> =
        const { std::cell::Cell::new(None) };
}

/// Whether a job or photo batch holds the engine. A batch's ids stay set while the shown
/// photo has ended and the next is not yet shown (`take_active_job`, then `leave_batch`).
fn engine_busy(runtime: &RuntimeStatus) -> bool {
    !runtime.active_job_id.is_empty() || !runtime.active_batch_job_ids.is_empty()
}

/// A job that fails before the engine gets it (its output folder is read-only, gone, or
/// full) fails on its own, and the status line says so with the reason, as for a job the
/// engine could not finish. It kept the last job's "Complete" before (A2-04).
fn fail_before_start(state: &AppState, id: &str, reason: &str) -> AppResult<Dispatch> {
    lock(&state.database)?.finish_job(id, "failed", "", reason)?;
    let mut runtime = lock(&state.runtime)?;
    runtime.status_title = "Could not finish".into();
    runtime.status_detail = reason.into();
    runtime.estimated_remaining_seconds = 0.0;
    Ok(Dispatch::Failed)
}

fn dispatch_once(state: &Arc<AppState>, batches: bool) -> AppResult<Dispatch> {
    if state.worker.shutting_down.load(Ordering::SeqCst)
        || crate::quit_in_progress(state)
        || engine_busy(&*lock(&state.runtime)?)
    {
        return Ok(Dispatch::Idle);
    }
    if state.worker.queue_paused.load(Ordering::SeqCst) {
        return Ok(Dispatch::Idle);
    }
    let Some(pending) = lock(&state.database)?.next_queued_job()? else {
        lock(&state.runtime)?.resumed_queued_jobs = 0;
        return Ok(Dispatch::Idle);
    };
    if lock(&state.runtime)?.worker != "ready" {
        return Ok(Dispatch::Idle);
    }
    // A queued job comes from the queue file: one it may not hold, or one that lets the
    // engine load a pickle-based checkpoint without an approval the user still holds, fails;
    // so does one whose photo was replaced since it was queued.
    let check = |job: &crate::database::PendingJob| {
        let identities = crate::commands::check_pending_job(state, job).map_err(str::to_owned)?;
        if let Some(reason) = crate::commands::queued_source_changed(&job.request_json) {
            return Err(reason);
        }
        Ok(identities)
    };
    let fail = |id: &str, reason: &str| fail_before_start(state, id, reason);
    if let Err(reason) = check(&pending) {
        return fail(&pending.id, &reason);
    }
    let support = batch_support(state, batches)?;
    let mut window = Vec::new();
    if !matches!(support, BatchSupport::None) {
        #[cfg(test)]
        if let Some(change) = BETWEEN_QUEUE_READS.take() {
            change();
        }
        window = lock(&state.database)?.queued_job_window(MAX_BATCH_PHOTOS)?;
    }
    if window.first().map(|job| &job.id) != Some(&pending.id) {
        window = vec![pending];
    }
    // Each request is sent as it was checked: the window read the first job again, and a
    // later photo goes with it only once it has been checked the same way.
    let mut output_identities = Vec::with_capacity(window.len());
    for job in &window {
        let checked = check(job).and_then(|identity| {
            match short_of_disk(state, job).map_err(|error| error.to_string())? {
                Some(reason) => Err(reason),
                None => Ok(identity),
            }
        });
        match checked {
            Ok(identity) => output_identities.push(identity),
            Err(reason) if output_identities.is_empty() => return fail(&job.id, &reason),
            Err(_) => break,
        }
    }
    window.truncate(output_identities.len());
    // The tile is picked when a job is sent, from the memory free then (EQ H-6); the row keeps
    // the tile that runs, so its time counts for that work.
    for job in &mut window {
        if let Some(retiled) = crate::commands::tile_at_turn(state, &job.request_json)? {
            lock(&state.database)?.set_queued_request(&job.id, &retiled)?;
            job.request_json = retiled;
        }
    }
    let dispatch = match &support {
        BatchSupport::None => next_dispatch_for(&window, BatchPolicy::CoreMlOnly, |_| false)?,
        BatchSupport::CoreMlOnly(paths) => {
            next_dispatch_for(&window, BatchPolicy::CoreMlOnly, |path| {
                paths.iter().any(|p| p == path)
            })?
        }
        BatchSupport::Pipelined => {
            next_dispatch_for(&window, BatchPolicy::Pipelined, |path| !path.is_empty())?
        }
    };
    let Some((ids, mut message)) = dispatch else {
        return Ok(Dispatch::Idle);
    };
    let automatic_device_supported = lock(&state.engine)?
        .as_ref()
        .is_some_and(|engine| engine.features.iter().any(|f| f == "automatic_device"));
    let pin_paths = |data: &mut Value, (output, source)| -> AppResult<()> {
        if !automatic_device_supported {
            if let Some(data) = data.as_object_mut() {
                data.remove("automatic_device");
            }
        }
        data["expected_output_dir_identity"] = serde_json::to_value(output)?;
        if let Some(source) = source {
            data["expected_source_file_identity"] = serde_json::to_value(source)?;
        }
        Ok(())
    };
    if message["type"] == "image_batch_request" {
        if let Some(jobs) = message["data"]["jobs"].as_array_mut() {
            for (job, identity) in jobs.iter_mut().zip(output_identities) {
                pin_paths(job, identity)?;
            }
        }
    } else {
        pin_paths(&mut message["data"], output_identities[0])?;
    }
    if let Err(error) = crate::commands::use_current_programs(state, &mut message) {
        return fail(&ids[0], &error.to_string());
    }
    crate::commands::withdraw_unapproved_checkpoint_permission(&mut message);
    let first = ids[0].clone();
    let prepared = {
        // Lock order: cancellation before runtime. The engine reader may hold `cancellation`
        // while a job ends; once it lets go, a job or batch may hold the engine again, and
        // `prepare` would replace that run's scratch bookkeeping.
        let mut cancellation = lock(&state.worker.cancellation)?;
        if engine_busy(&*lock(&state.runtime)?) {
            return Ok(Dispatch::Idle);
        }
        cancellation.prepare(&first, &mut message)
    };
    if let Err(error) = prepared {
        // The first job's output folder cannot be used (an ejected drive, a folder
        // that is read-only): that job fails on its own and must not hold up the queue.
        record_run_jobs(state, std::slice::from_ref(&first))?;
        return fail_before_start(state, &first, &error.to_string());
    }
    if let Err(error) = record_scratch_folders(state) {
        // Without the record a crash would leave the folder behind for good.
        lock(&state.worker.cancellation)?.finish()?;
        record_run_jobs(state, std::slice::from_ref(&first))?;
        return fail_before_start(state, &first, &error.to_string());
    }
    // Preparing can end a batch early, before a photo whose folder cannot be used.
    let ids: Vec<String> = match message["data"]["jobs"].as_array() {
        Some(jobs) if message["type"] == "image_batch_request" => {
            jobs.iter().map(|job| string(job, "job_id")).collect()
        }
        _ => vec![first.clone()],
    };
    let skipped_before_start = lock(&state.database)?
        .job_ui(&first)?
        .map(|ui| ui.skipped_before_start)
        .unwrap_or_default();
    let (job_steps, job_step_names) = job_steps_for_with_skipped(&message, &skipped_before_start);
    let has_active_steps = job_steps.iter().filter(|s| !s.skipped_before_start).count() >= 2;
    let offered = offer_stage_pictures(state, &mut message, has_active_steps)?;
    let step_files_run = offer_step_files(state, &mut message, offered, &first, ids.len())?;
    let run_ids = ids.clone();
    {
        let can_keep_partial = job_can_keep_partial(state, &message);
        let mut runtime = lock(&state.runtime)?;
        if runtime.worker != "ready" {
            // The engine stopped meanwhile. Nothing was sent, so the folders made for it go.
            drop(runtime);
            lock(&state.worker.cancellation)?.finish()?;
            return Ok(Dispatch::Idle);
        }
        runtime.begin_active_job(first.clone());
        runtime.can_keep_partial = Some(can_keep_partial);
        runtime.active_batch_job_ids = if ids.len() > 1 { ids } else { Vec::new() };
        runtime.status_title = "Queued".into();
        runtime.status_detail = "Sending the next item to the inference engine.".into();
        runtime.progress = 0.0;
        let mut stale = runtime.take_job_steps();
        runtime.job_steps = job_steps;
        runtime.job_step_names = job_step_names;
        stale.push(std::mem::take(&mut runtime.result_preview_data_url));
        stale.extend(state.take_source_preview_url());
        // The earlier job's step pictures end here, a new job having started.
        stale.extend(crate::step_results::release_locked(
            &mut runtime,
            None,
            true,
        ));
        runtime.step_files_run = step_files_run;
        drop(runtime);
        cleanup_stale_previews(state, stale)?;
    }
    // The engine takes the job after the patch it may be running, so that one stops first.
    crate::patch_preview::job_dispatched(state);
    // A job being sent ends any earlier stop for a full disk.
    state.worker.disk_stop.store(false, Ordering::SeqCst);
    record_run_jobs(state, &run_ids)?;
    // The other photos of a batch stay queued until the engine starts each one.
    lock(&state.database)?.set_job_status(&first, "starting")?;
    if let Some(mut timing) = state
        .photo_timings
        .as_ref()
        .and_then(|timing| timing.lock().ok())
    {
        timing.call(&run_ids, Instant::now());
    }
    if let Err(error) = send(state, &message) {
        lock(&state.worker.cancellation)?.finish()?;
        lock(&state.database)?.finish_job(&first, "failed", "", &error.to_string())?;
        let mut runtime = lock(&state.runtime)?;
        runtime.take_active_job();
        // Nothing ran, so no step has a picture yet.
        runtime.take_job_steps();
        runtime.step_files_run = None;
        runtime.active_batch_job_ids.clear();
        return Err(error);
    }
    Ok(Dispatch::Sent)
}

/// Asks the engine for each step's picture at the size of a finished result's preview,
/// when the job has steps and the engine sends them; an older engine refuses the field.
fn offer_stage_pictures(state: &AppState, message: &mut Value, has_steps: bool) -> AppResult<bool> {
    let photo = message["type"] == "job_request";
    let supported = lock(&state.engine)?
        .as_ref()
        .is_some_and(|engine| engine.features.iter().any(|f| f == "stage_results"));
    let offered = photo && has_steps && supported;
    if let Some(data) = message["data"].as_object_mut().filter(|_| photo) {
        if offered {
            data.insert(
                "stage_picture_max_dimension".into(),
                json!(RESULT_PREVIEW_MAX_DIMENSION),
            );
        } else {
            data.remove("stage_picture_max_dimension");
        }
    }
    Ok(offered)
}

/// A photo job that is alone (not one of a batch, nothing else queued) keeps each step's
/// full-size picture in a folder of its own; any other job gets no folder, and a request
/// queued for another engine loses the field.
fn offer_step_files(
    state: &AppState,
    message: &mut Value,
    offered: bool,
    job_id: &str,
    jobs_sent: usize,
) -> AppResult<Option<StepFilesRun>> {
    let lone = offered
        && message["type"] == "job_request"
        && jobs_sent == 1
        && lock(&state.database)?.queued_job_count()? <= 1;
    let Some(data) = message["data"].as_object_mut() else {
        return Ok(None);
    };
    if !lone {
        data.remove("stage_results_directory");
        return Ok(None);
    }
    let directory = crate::step_results::folder_of(&state.paths.work_root, job_id);
    data.insert(
        "stage_results_directory".into(),
        json!(directory.to_string_lossy()),
    );
    let media_id = lock(&state.database)?
        .job_media_id(job_id)?
        .unwrap_or_default();
    Ok(Some(StepFilesRun {
        job_id: job_id.to_owned(),
        media_id,
        directory,
    }))
}

/// The status line after a stop that kept the finished part.
fn stopped_title(data: &Value) -> String {
    let tiles = integer(data, "total_tiles");
    if tiles > 0 {
        let done = data["finished_tiles"].as_array().map_or(0, Vec::len);
        return format!("Stopped, kept {done} of {tiles} tiles");
    }
    if kept_after_main_model(data) {
        return "Stopped, kept the finished part".into();
    }
    let kept = seconds(data, "kept_seconds");
    let frames = integer(data, "kept_frames");
    if kept < 1.0 && frames > 0 {
        return format!(
            "Stopped, kept {frames} {}",
            if frames == 1 { "frame" } else { "frames" }
        );
    }
    let duration = kept.floor() as u64;
    format!("Stopped, kept {}:{:02}", duration / 60, duration % 60)
}

/// A photo stopped after its main model: all of it is kept, without the steps after it.
/// A video's completion says what it kept in seconds and frames.
fn kept_after_main_model(data: &Value) -> bool {
    integer(data, "total_tiles") == 0
        && data.get("kept_seconds").is_none()
        && data.get("kept_frames").is_none()
}

/// What results.rs shows of a kept part, from the completion message.
fn partial_record(data: &Value) -> Value {
    if integer(data, "total_tiles") > 0 {
        json!({
            "finished_tiles": data["finished_tiles"].clone(),
            "total_tiles": integer(data, "total_tiles"),
        })
    } else if kept_after_main_model(data) {
        json!({"finished_tiles": [], "total_tiles": 0, "steps_left": true})
    } else {
        json!({
            "kept_seconds": seconds(data, "kept_seconds"),
            "kept_frames": integer(data, "kept_frames"),
        })
    }
}

fn job_can_keep_partial(state: &AppState, message: &Value) -> bool {
    // A photo keeps its finished tiles (the worker saves them only once one is done), on
    // its own or in a batch, where one stop's choice holds for every photo.
    if matches!(
        message["type"].as_str(),
        Some("job_request" | "image_batch_request")
    ) {
        // Face restoration works on the whole picture at once: nothing to keep.
        let with_faces = |job: &Value| {
            job["face_model_path"]
                .as_str()
                .is_some_and(|path| !path.is_empty())
        };
        let data = &message["data"];
        return match data["jobs"].as_array() {
            Some(jobs) => !jobs.iter().any(with_faces),
            None => !with_faces(data),
        };
    }
    if message["type"].as_str() != Some("video_job_request") {
        return false;
    }
    let data = &message["data"];
    let container = data["container"].as_str().unwrap_or("mp4");
    let hdr_mode = data["hdr_mode"].as_str().unwrap_or("reject");
    let video_path = data["video_path"].as_str().unwrap_or_default();
    let media = lock(&state.database)
        .ok()
        .and_then(|db| db.get_media_by_path(video_path).ok().flatten());
    let source_is_hdr = media
        .as_ref()
        .is_some_and(|item| !item.hdr_format.is_empty());
    let has_sdr_to_hdr = data["stages"].as_array().is_some_and(|stages| {
        stages.iter().any(|stage| {
            stage["step"].as_str() == Some("sdr_to_hdr")
                || stage["kind"].as_str() == Some("sdr_to_hdr")
        })
    });
    let effective_hdr_mode = if has_sdr_to_hdr && !source_is_hdr {
        "preserve"
    } else {
        hdr_mode
    };
    let caps = lock(&state.capabilities).ok();
    let system = caps
        .as_ref()
        .and_then(|info| info.media.get("system_codecs"))
        .filter(|value| !value.is_null());
    let system_supports = |target_codec: &str, target_container: &str| {
        let Some(system) = system else {
            return false;
        };
        let has_codec = system["encode"].as_array().is_some_and(|list| {
            list.iter()
                .any(|entry| entry.as_str() == Some(target_codec))
        });
        let has_container = system["containers"].as_array().is_some_and(|list| {
            list.iter()
                .any(|entry| entry.as_str() == Some(target_container))
        });
        has_codec && has_container
    };
    let requested_codec = data["video_codec"].as_str().unwrap_or("av1");
    let codec = if requested_codec == "auto" {
        if (effective_hdr_mode != "preserve" && system_supports("hevc", container))
            || container == "mov"
        {
            "hevc"
        } else {
            "av1"
        }
    } else {
        requested_codec
    };
    if matches!(codec, "av1" | "vp9" | "ffv1") {
        return true;
    }
    if data["video_bit_depth"].as_u64() == Some(10) || !matches!(codec, "h264" | "hevc" | "prores")
    {
        return false;
    }
    // A Video AI engine writes a lossless master first and converts it at the end, so a
    // stopped job has nothing to keep on the system encoders. Live ×2 streams straight to
    // the system encoder, as the frame-by-frame engine does.
    let live = data["model_kind"].as_str() == Some(crate::catalog::LIVE_ENGINE_KIND);
    if data["model_kind"]
        .as_str()
        .is_some_and(|kind| kind != "spandrel_image")
        && !live
    {
        return false;
    }
    if !data["start_frame"].is_null()
        || !data["end_frame"].is_null()
        || data["fps"].as_f64().is_some_and(|v| v > 0.0)
    {
        return false;
    }
    if effective_hdr_mode == "preserve" && (source_is_hdr || has_sdr_to_hdr) {
        return false;
    }
    if let Some(item) = media.as_ref() {
        // Live ×2 always doubles, so its output is always even.
        let scale = if live {
            2
        } else {
            u32::try_from(data["output_scale"].as_u64().unwrap_or(1)).unwrap_or(1)
        };
        let out_w = item.width.saturating_mul(scale);
        let out_h = item.height.saturating_mul(scale);
        if out_w % 2 != 0 || out_h % 2 != 0 {
            return false;
        }
    }
    system_supports(codec, container)
}

/// Why the job stored as `request_json` cannot be written, or None when it fits.
fn short_of_disk(state: &AppState, job: &crate::database::PendingJob) -> AppResult<Option<String>> {
    let request: Value = serde_json::from_str(&job.request_json)?;
    let data = &request["data"];
    let source = data["image_path"]
        .as_str()
        .or_else(|| data["video_path"].as_str())
        .unwrap_or_default();
    let media = {
        let db = lock(&state.database)?;
        if let Some(parent_id) = job.chained_from.as_deref() {
            let mut item = db
                .job_media_id(&job.id)?
                .map(|id| db.get_media(&id))
                .transpose()?
                .flatten();
            if let Some(item) = item.as_mut() {
                if let Some(edit_request) = db.job_request(parent_id)? {
                    let (width, height) =
                        crate::disk_room::edit_request_output_dimensions(&edit_request, item);
                    item.width = width;
                    item.height = height;
                }
            }
            item
        } else {
            db.get_media_by_path(source)?
        }
    };
    let (model_id, _) = crate::results::request_model(&request);
    let native = lock(&state.catalog)?
        .models
        .iter()
        .find(|model| model.model_id == model_id)
        .map_or(0, |model| u64::from(model.native_scale));
    let native = native.max(data["output_scale"].as_u64().unwrap_or(1));
    Ok(
        crate::disk_room::request_need(&request, media.as_ref(), native)
            .and_then(|(folder, need)| crate::disk_room::check(&folder, need)),
    )
}

/// The engine failed a job for lack of disk space: the rest of the queue is stopped.
fn stop_if_disk_full(state: &Arc<AppState>, envelope: &WorkerEnvelope) {
    if envelope.message_type == "job_failed" && envelope.data["disk_full"] == true {
        if let Err(error) =
            stop_queue_for_full_disk(state, &string(&envelope.data, "error_message"))
        {
            eprintln!("LocalSR could not stop the queue after the disk filled: {error}");
        }
    }
}

/// The engine ran out of disk space during a job. End waiting jobs as not started
/// and ask an active photo batch to stop, keeping the finished results.
pub(crate) fn stop_queue_for_full_disk(state: &Arc<AppState>, reason: &str) -> AppResult<()> {
    let _scheduler = lock(&state.scheduler)?;
    stop_queue_locked(state, reason)
}

/// `stop_queue_for_full_disk` for a caller that holds the scheduler.
fn stop_queue_locked(state: &Arc<AppState>, reason: &str) -> AppResult<()> {
    if !state.worker.disk_stop.swap(true, Ordering::SeqCst) {
        let mut cancellation = lock(&state.worker.cancellation)?;
        let batch_ids = cancellation.job_ids.clone();
        lock(&state.database)?
            .stop_queued_jobs_except(crate::disk_room::NOT_STARTED, &batch_ids)?;
        let (active, saving) = {
            let runtime = lock(&state.runtime)?;
            let active = runtime.active_job_id.clone();
            let saving = runtime.saving.iter().any(|save| save.job_id == active);
            (active, saving)
        };
        if !active.is_empty() {
            let now = Instant::now();
            if !saving {
                cancellation.request(&active, now);
            }
            let db = lock(&state.database)?;
            // A photo saving its result is left to finish; see cancel_jobs_checked.
            for id in &batch_ids {
                if db.job_is_queued(id)? {
                    cancellation.request(id, now);
                }
            }
            for id in cancellation.requested_ids() {
                db.mark_batch_cancelling(&id, crate::cancellation::SkipReason::Disk)?;
            }
            drop(db);
            let _ = send(
                state,
                &json!({"type": "cancel_request", "data": {"job_id": active, "keep_partial": false, "whole_batch": true}}),
            );
        }
    }
    {
        let mut runtime = lock(&state.runtime)?;
        runtime.status_title = "Could not finish".into();
        runtime.status_detail = format!("The queue stopped. {reason}");
    }
    tidy_before_dispatch(state);
    crate::stay_awake::sync(state);
    Ok(())
}

/// What a job ended by a low-disk stop says in its row.
fn cancelled_reason(state: &AppState) -> &'static str {
    if state.worker.disk_stop.load(Ordering::SeqCst) {
        "Stopped because there was not enough free disk space."
    } else {
        "Cancelled by the user."
    }
}

/// Record the folders just made for this dispatch with their jobs, before the engine
/// can write into them: a later start removes exactly these after a crash.
fn record_scratch_folders(state: &AppState) -> AppResult<()> {
    let folders = lock(&state.worker.cancellation)?.scratch_folders();
    let database = lock(&state.database)?;
    for (id, folder, identity) in folders {
        database.record_scratch_with_identity(&id, &folder, identity)?;
    }
    Ok(())
}

/// The rows of the jobs a stopped engine was running. A cancellation that had to
/// stop it cancels the jobs it covered; otherwise a started job is interrupted
/// (the started photos of a batch first run again alone) and a batch photo that
/// never started stays queued for the next engine.
fn settle_stopped_jobs(
    database: &crate::database::Database,
    active: &[String],
    forced: &[String],
    interruption: &str,
) {
    // When an engine running a batch stops on its own, any photo it had started,
    // or the one it was decoding ahead, may have caused it: the started ones run
    // again alone, once (a batch never holds a photo marked to run alone), so a
    // repeat stop names the photo. A photo that stops the engine alone is
    // interrupted.
    let batch = forced.is_empty() && active.len() > 1;
    for id in active {
        let _ = if batch {
            // A photo the user was already cancelling is interrupted instead.
            database
                .requeue_alone(id)
                .and_then(|()| database.interrupt_active_job(id, interruption))
        } else if forced.contains(id) {
            database.finish_job(
                id,
                "cancelled",
                "",
                "The inference engine stopped while this job was being cancelled.",
            )
        } else {
            database.interrupt_active_job(id, interruption)
        };
    }
}

fn supervisor_should_return(worker: &crate::state::WorkerControl, generation: u64) -> bool {
    if worker.generation.load(Ordering::SeqCst) != generation {
        return true;
    }
    if worker.shutting_down.load(Ordering::SeqCst) {
        if let Err(error) =
            lock(&worker.cancellation).and_then(|mut cancellation| cancellation.finish())
        {
            eprintln!("LocalSR could not clean up job scratch: {error}");
        }
        return true;
    }
    false
}

const ENGINE_SWITCH_STOP_TIMEOUT: Duration = Duration::from_secs(10);

fn signal_worker_shutdown(state: &AppState) {
    state.video_preview.shutdown();
    state.stay_awake.release();
    request_engine_exit(&state.worker);
    let _ = send(state, &json!({"type": "shutdown_request", "data": {}}));
    if let Ok(mut sender) = state.worker.sender.lock() {
        *sender = None;
    }
}

pub fn shutdown(state: &AppState) {
    state.worker.app_shutting_down.store(true, Ordering::SeqCst);
    state.worker.switch_shutdown.store(false, Ordering::SeqCst);
    state.worker.shutting_down.store(true, Ordering::SeqCst);
    state.video_preview.shutdown_permanently();
    signal_worker_shutdown(state);
}

fn app_shutdown_active(state: &AppState) -> bool {
    state.worker.app_shutting_down.load(Ordering::SeqCst) || crate::quit_in_progress(state)
}

fn claim_switch_shutdown(state: &AppState) -> bool {
    if app_shutdown_active(state) {
        state.worker.switch_shutdown.store(false, Ordering::SeqCst);
        return false;
    }
    if state.worker.shutting_down.swap(true, Ordering::SeqCst) {
        if !state.worker.switch_shutdown.load(Ordering::SeqCst) || app_shutdown_active(state) {
            return false;
        }
        return true;
    }
    state.worker.switch_shutdown.store(true, Ordering::SeqCst);
    if app_shutdown_active(state) {
        state.worker.switch_shutdown.store(false, Ordering::SeqCst);
        return false;
    }
    true
}

/// Release `shutting_down` only when an engine switch owns it and no real application
/// shutdown has started. Returns `true` when switch-owned shutdown was cleared.
pub(crate) fn clear_switch_shutdown(state: &AppState) -> bool {
    if app_shutdown_active(state) {
        state.worker.switch_shutdown.store(false, Ordering::SeqCst);
        return false;
    }
    if state.worker.switch_shutdown.swap(false, Ordering::SeqCst) {
        state.worker.shutting_down.store(false, Ordering::SeqCst);
        if app_shutdown_active(state) {
            state.worker.shutting_down.store(true, Ordering::SeqCst);
            return false;
        }
        state.video_preview.reopen();
        return true;
    }
    false
}

/// The installed engine the last worker was started from, running or not.
pub(crate) fn last_run_engine_id(state: &AppState) -> Option<String> {
    state
        .worker
        .verified_run
        .lock()
        .ok()?
        .as_ref()?
        .command
        .installed_engine_id
        .clone()
}

/// Stop the running worker and wait until it has exited. `shutting_down` stays
/// set while switch-owned so nothing restarts it until the caller does; on timeout,
/// switch-owned shutdown state is recovered so the worker is not locked out.
pub(crate) fn stop_for_engine_switch(state: &AppState) -> AppResult<()> {
    stop_for_engine_switch_with_timeout(state, ENGINE_SWITCH_STOP_TIMEOUT)
}

fn stop_for_engine_switch_with_timeout(state: &AppState, timeout: Duration) -> AppResult<()> {
    if !claim_switch_shutdown(state) {
        return Err(AppError::Worker(
            "The inference worker cannot be restarted while LocalSR is shutting down.".into(),
        ));
    }
    signal_worker_shutdown(state);
    let start = Instant::now();
    while state.worker.pid.load(Ordering::SeqCst) != 0 {
        if app_shutdown_active(state) {
            state.worker.switch_shutdown.store(false, Ordering::SeqCst);
            return Err(AppError::Worker(
                "The inference worker cannot be restarted while LocalSR is shutting down.".into(),
            ));
        }
        if start.elapsed() > timeout {
            let error = AppError::Worker(
                "The inference worker did not stop in time to switch engines.".into(),
            );
            if clear_switch_shutdown(state) {
                mark_engine_unavailable(state, error.to_string());
            }
            return Err(error);
        }
        thread::sleep(Duration::from_millis(50));
    }
    if app_shutdown_active(state) {
        state.worker.switch_shutdown.store(false, Ordering::SeqCst);
        return Err(AppError::Worker(
            "The inference worker cannot be restarted while LocalSR is shutting down.".into(),
        ));
    }
    Ok(())
}

fn restart_for_engine_switch_with(
    state: &Arc<AppState>,
    timeout: Duration,
    start: impl FnOnce() -> AppResult<()>,
) -> AppResult<()> {
    stop_for_engine_switch_with_timeout(state, timeout)?;
    if !clear_switch_shutdown(state) {
        return Err(AppError::Worker(
            "The inference worker cannot be restarted while LocalSR is shutting down.".into(),
        ));
    }
    state.worker.restart_count.store(0, Ordering::SeqCst);
    state
        .worker
        .use_bundled_fallback
        .store(false, Ordering::SeqCst);
    *lock(&state.engine)? = None;
    *lock(&state.capabilities)? = CapabilityInfo::detecting();
    start()
}

/// Stop the running worker and start a new one after switching engines.
pub fn restart_for_engine_switch(state: &Arc<AppState>, app: &AppHandle) -> AppResult<()> {
    let result = restart_for_engine_switch_with(state, ENGINE_SWITCH_STOP_TIMEOUT, || {
        start_worker(state.clone(), app.clone())
    });
    if result.is_err() {
        emit_state_changed(app);
    }
    result
}

/// Ask a running worker to exit and respawn so it picks up the new `LOCALSR_MODEL_DIR`.
pub fn restart_for_model_directory(state: &AppState) {
    let has_sender = state
        .worker
        .sender
        .lock()
        .map(|guard| guard.is_some())
        .unwrap_or(false);
    if !has_sender {
        return;
    }
    if let Ok(mut runtime) = state.runtime.lock() {
        if runtime.worker == "unavailable" || runtime.worker == "failed" {
            return;
        }
        runtime.worker = "restarting".into();
        runtime.status_detail = "Reloading engine for the new model folder…".into();
    }
    request_engine_exit(&state.worker);
    let _ = send(state, &json!({"type": "shutdown_request", "data": {}}));
}

/// Note that LocalSR asks the running engine to exit, before it asks.
fn request_engine_exit(worker: &crate::state::WorkerControl) {
    worker
        .exit_requested
        .store(worker.generation.load(Ordering::SeqCst), Ordering::SeqCst);
}

fn handle_worker_envelope(
    state: &Arc<AppState>,
    app: &AppHandle,
    envelope: WorkerEnvelope,
    generation: u64,
) {
    let Ok(mut cancellation) = state.worker.cancellation.lock() else {
        return;
    };
    if cancellation.resetting || state.worker.generation.load(Ordering::SeqCst) != generation {
        return;
    }
    let job_id = string(&envelope.data, "job_id");
    let terminal = matches!(
        envelope.message_type.as_str(),
        "job_completed"
            | "video_job_completed"
            | "job_cancelled"
            | "job_failed"
            | "benchmark_completed"
            | "benchmark_cancelled"
            | "benchmark_failed"
            | "speed_probe_done"
    );
    if envelope.message_type == "video_stage_progress"
        && string(&envelope.data, "stage") == "partial_finalizing"
    {
        cancellation.partial_finalizing(&job_id);
    }
    // Once cancelling, late progress must not restore "Enhancing" or enable
    // controls. Measurements may still update while the GPU drains.
    if cancellation.is_cancelling(&job_id)
        && !terminal
        && !matches!(
            envelope.message_type.as_str(),
            "video_memory" | "speed_probe_item" | "benchmark_model_speed"
        )
        && !(is_save_start(&envelope) && !cancellation.is_finishing_partial(&job_id))
        && envelope.message_type != "result_picture_ready"
    {
        return;
    }
    // A photo saved off screen needs no full preview: nothing would show it.
    let background = state
        .runtime
        .lock()
        .map(|runtime| is_background_photo(&runtime, &job_id))
        .unwrap_or(false);
    let envelope = match refuse_wrong_result(state, &envelope) {
        Ok(Some(failure)) => {
            eprintln!("LocalSR failed a job: the engine reported a result the app did not ask for");
            failure
        }
        _ => envelope,
    };
    let result = accept_envelope(state, &envelope);
    if matches!(result, Ok(false)) {
        return;
    }
    let result = result.map(|_| ());
    if terminal && cancellation.job_ids.contains(&job_id) {
        if let Err(error) = cancellation.finish_member(&job_id) {
            if let Ok(mut runtime) = state.runtime.lock() {
                runtime.status_detail =
                    format!("Work stopped. Temporary output cleanup failed: {error}");
            }
        }
    }
    drop(cancellation);
    if let Err(error) = result {
        set_worker_failure(state, app, error.to_string());
        return;
    }
    stop_if_disk_full(state, &envelope);
    // The window learns with the start whether this job's finished part can be kept;
    // the host decided that when it sent the job.
    let mut envelope = envelope;
    if envelope.message_type == "job_started" {
        let keep = state
            .runtime
            .lock()
            .ok()
            .and_then(|runtime| runtime.can_keep_partial);
        if let (Some(keep), Some(data)) = (keep, envelope.data.as_object_mut()) {
            data.insert("can_keep_partial".into(), Value::Bool(keep));
        }
    }
    attach_preview_url_to_envelope(state, &mut envelope);
    mark_save_start(&mut envelope);
    // Apply native state first so a frontend callback can immediately issue a
    // command against the state represented by this envelope.
    let _ = app.emit("worker-message", envelope.clone());
    if should_emit_state_changed(&envelope.message_type) {
        emit_state_changed(app);
    } else if matches!(
        envelope.message_type.as_str(),
        "progress"
            | "video_stage_progress"
            | "video_frame_started"
            | "video_frame_completed"
            | "video_tile_progress"
            | "benchmark_progress"
    ) {
        crate::tray::sync(app);
    }

    // The shown photo's finished picture, while its file is written.
    if let Some(request) = saving_preview_request(state, &envelope) {
        if let Err(error) = send(state, &request) {
            if cfg!(debug_assertions) {
                eprintln!("Could not request the finished picture: {error}");
            }
        }
    }
    // Request the final full-image preview after updating native state.
    if let Some(request) = completion_preview_request(state, &envelope).filter(|_| !background) {
        if let Err(error) = send(state, &request) {
            if cfg!(debug_assertions) {
                eprintln!("Could not request completed preview: {error}");
            }
        }
    }

    match envelope.message_type.as_str() {
        "job_completed" | "video_job_completed" => {
            if let Some(body) = finished_notice(state, &envelope.data) {
                let strings = state.native_strings_snapshot();
                let title = strings.get("native.notification.finishedTitle", "LocalSR finished");
                let builder = app.notification().builder().title(title).body(body);
                let builder = with_completion_sound(state, builder);
                let _ = builder.show();
            }
        }
        "job_failed" if failed_notice_allowed(state) => {
            let strings = state.native_strings_snapshot();
            let title = strings.get(
                "native.notification.failedTitle",
                "LocalSR could not finish",
            );
            let body = strings.get(
                "native.notification.failedBody",
                "Open LocalSR to review the error and diagnostics.",
            );
            let builder = app.notification().builder().title(title).body(body);
            let builder = with_completion_sound(state, builder);
            let _ = builder.show();
        }
        _ => {}
    }

    if envelope.message_type == "engine_info" {
        if let Err(error) = dispatch_next(state, app) {
            set_worker_failure(state, app, error.to_string());
        }
    }
    if matches!(
        envelope.message_type.as_str(),
        "job_completed"
            | "video_job_completed"
            | "job_cancelled"
            | "job_failed"
            | "benchmark_completed"
            | "benchmark_cancelled"
            | "benchmark_failed"
            | "speed_probe_done"
    ) {
        if let Err(error) = dispatch_next(state, app) {
            set_worker_failure(state, app, error.to_string());
        }
    }
}

/// A worker that lost its GPU device exits after its failure message; until its
/// replacement is ready, no queued job may be sent to it.
/// An engine that has exited takes no more work, even while its last messages are read:
/// a completion read then must not send the next job to it. A requested restart keeps
/// its state, which tells the exit handler that the stop was expected.
fn mark_exited(runtime: &mut RuntimeStatus) {
    if runtime.worker != "restarting" {
        runtime.worker = "unavailable".into();
    }
}

/// The longest line the engine may send. A line must fit the largest message, a
/// Compare crop: a PNG of at most 2048 x 2048 pixels (12.6 MB when the pixels are
/// noise), in base64 (16.8 MB), inside its JSON. Previews, thumbnails and tiles are
/// JPEGs of at most 2048 pixels on the long side and stay far below that. The limit
/// leaves about twice the largest message and still keeps the host's memory bounded.
pub(crate) const MAX_ENGINE_LINE_BYTES: usize = 32 * 1024 * 1024;

/// The longest engine stderr line kept. Stderr is a diagnostic stream: the start of a
/// line is enough, and the rest is dropped as it arrives.
const MAX_ENGINE_STDERR_LINE_BYTES: usize = 64 * 1024;
/// Bounded tail of worker stderr kept for crash reports.
const MAX_STDERR_TAIL_LINES: usize = 40;
const MAX_STDERR_TAIL_BYTES: usize = 8 * 1024;
const MAX_STDERR_TAIL_LINE_CHARS: usize = 500;

#[derive(Default)]
struct StderrTail {
    lines: std::collections::VecDeque<String>,
    bytes: usize,
}

impl StderrTail {
    fn push(&mut self, raw: &str) {
        if raw.trim().is_empty() || is_ignorable_engine_stderr_line(raw) {
            return;
        }
        let line: String = raw
            .trim_end()
            .chars()
            .take(MAX_STDERR_TAIL_LINE_CHARS)
            .collect();
        if !self.lines.is_empty() {
            self.bytes += 1;
        }
        self.bytes += line.len();
        self.lines.push_back(line);
        while self.lines.len() > 1
            && (self.lines.len() > MAX_STDERR_TAIL_LINES || self.bytes > MAX_STDERR_TAIL_BYTES)
        {
            if let Some(removed) = self.lines.pop_front() {
                self.bytes = self.bytes.saturating_sub(removed.len() + 1);
            }
        }
    }

    fn from_text(text: &str) -> Self {
        let mut tail = Self::default();
        for line in text.lines() {
            tail.push(line);
        }
        tail
    }

    fn last_line(&self) -> Option<&str> {
        self.lines.back().map(|line| line.trim())
    }

    fn text(&self) -> String {
        self.lines
            .iter()
            .map(String::as_str)
            .collect::<Vec<_>>()
            .join("\n")
    }
}

/// Known benign stderr noise from bundled libraries (torch's bundled libdrm_amdgpu.so
/// prints this when /opt/amdgpu/share/libdrm/amdgpu.ids does not exist on the host).
fn is_ignorable_engine_stderr_line(text: &str) -> bool {
    text.trim() == "(null): No such file or directory"
}

/// Whether an engine stderr line reports an error: a Python traceback, its exception, or a
/// thread that stopped on one. The crop trace keeps these (#230).
fn is_engine_error_line(text: &str) -> bool {
    ["Traceback", "Error", "Exception", "error:"]
        .iter()
        .any(|word| text.contains(word))
}

fn drain_engine_stderr<R: std::io::Read>(
    stderr: R,
    tail: &std::sync::Mutex<StderrTail>,
    mut on_error_line: impl FnMut(&str),
) {
    let mut reader = BufReader::new(stderr);
    let mut line = Vec::new();
    loop {
        match read_frame(&mut reader, MAX_ENGINE_STDERR_LINE_BYTES, &mut line) {
            Ok(Frame::Line) => {}
            Ok(Frame::End) | Err(_) => break,
            // Only the start of a long line is kept; the rest is read and dropped
            // so the engine never blocks on a full pipe.
            Ok(Frame::TooLong) => {
                if skip_line(&mut reader).is_err() {
                    break;
                }
            }
        }
        let text = String::from_utf8_lossy(&line);
        if is_ignorable_engine_stderr_line(&text) {
            line.shrink_to(MAX_STDERR_TAIL_BYTES);
            continue;
        }
        if !text.trim().is_empty() {
            if let Ok(mut guard) = tail.lock() {
                guard.push(&text);
            }
            if is_engine_error_line(&text) {
                on_error_line(&text);
            }
        }
        if cfg!(debug_assertions) {
            eprintln!("LocalSR engine: {text}");
        }
        line.shrink_to(MAX_STDERR_TAIL_BYTES);
    }
}

/// What the line buffer keeps between messages; a larger one is released.
const READ_BUFFER_KEEP_BYTES: usize = 1024 * 1024;

/// How long the app reads an exited engine's remaining output before moving on.
const OUTPUT_DRAIN_LIMIT: Duration = Duration::from_secs(2);

/// How long an engine that asked for a restart may take to exit before it is stopped.
const RESTART_EXIT_GRACE: Duration = Duration::from_secs(15);

/// Whether engine run `generation` ended without LocalSR asking for it: LocalSR neither
/// stopped it (`stopped_by_app`) nor asked it to exit. Its exit code does not count, as
/// another program can end it with any code. Its code files are then hashed again before
/// it starts once more.
#[cfg(test)]
fn engine_exit_unexpected(
    worker: &crate::state::WorkerControl,
    generation: u64,
    stopped_by_app: bool,
) -> bool {
    !stopped_by_app
        && !worker.shutting_down.load(Ordering::SeqCst)
        && worker.exit_requested.load(Ordering::SeqCst) != generation
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum EngineCrash {
    Memory,
    Gpu,
    PathTooLong,
}

impl EngineCrash {
    fn reason(self) -> &'static str {
        match self {
            Self::Memory => "ran out of memory, try Safe memory or a smaller tile",
            Self::Gpu => "GPU failed",
            Self::PathTooLong => "Windows's 260-character path limit blocked loading the engine",
        }
    }
}

const GPU_CRASH_HINT: &str = "Try CPU or a smaller tile.";
const GPU_CRASH_MARKER: &str = "previous-gpu-crash";

fn remember_gpu_crash(paths: &crate::paths::AppPaths) -> std::io::Result<()> {
    tempfile::NamedTempFile::new_in(&paths.next_root)?
        .persist(paths.next_root.join(GPU_CRASH_MARKER))?;
    Ok(())
}

pub(crate) fn take_previous_gpu_crash(state: &AppState) {
    if std::fs::remove_file(state.paths.next_root.join(GPU_CRASH_MARKER)).is_ok() {
        state.add_startup_notice(format!(
            "{} in the previous session. {GPU_CRASH_HINT}",
            EngineCrash::Gpu.reason()
        ));
    }
}

/// Lowercase fragments of the errors a GPU runtime prints when it fails, one family per line:
/// HIP and ROCm; rocBLAS aborting on a GPU it has no kernels for (Radeon VII, then SIGABRT);
/// CUDA and its libraries; DirectML's removed or hung device (TDR, `DXGI_ERROR_DEVICE_*`,
/// HRESULT 887A0005-7); Intel's Level Zero and unified runtime (XPU).
const GPU_ERROR_FRAGMENTS: &[&str] = &[
    "hiperror",
    "hip error",
    "hip runtime error",
    "rocm error",
    "hsa_status_error",
    "rocblas error",
    "rocblas_status_",
    "tensilelibrary",
    "cannot find tensile",
    "cuda error",
    "cudaerror",
    "cuda_error_",
    "cublas_status_",
    "cudnn_status_",
    "illegal memory access",
    "device-side assert",
    "invalid device function",
    "dxgi_error_device_removed",
    "dxgi_error_device_hung",
    "dxgi_error_device_reset",
    "887a0005",
    "887a0006",
    "887a0007",
    "ur_result_error",
    "ze_result_error",
];

fn classify_engine_exit(
    status: &std::io::Result<std::process::ExitStatus>,
    stderr: &str,
) -> Option<EngineCrash> {
    let exit = status.as_ref().ok()?;
    #[cfg(unix)]
    let signal = {
        use std::os::unix::process::ExitStatusExt;
        exit.signal()
    };
    #[cfg(not(unix))]
    let signal = None;

    if signal == Some(9) || exit.code() == Some(-9) {
        return Some(EngineCrash::Memory);
    }
    if !exit.success() && is_windows_path_limit_error(stderr) {
        return Some(EngineCrash::PathTooLong);
    }
    let gpu_error = stderr.lines().any(|line| {
        let lower = line.to_ascii_lowercase();
        GPU_ERROR_FRAGMENTS
            .iter()
            .any(|fragment| lower.contains(fragment))
    });
    let access_violation = cfg!(windows) && exit.code() == Some(0xC000_0005_u32 as i32);
    if signal == Some(11) || access_violation || (!exit.success() && gpu_error) {
        return Some(EngineCrash::Gpu);
    }
    None
}

/// Whether an engine that ended on its own died of a fault in native code, such as an
/// access violation in a graphics driver. A kill (the OOM killer, Task Manager) or an
/// ordinary failing exit is not one: the engine then cannot blame the GPU it was using.
fn engine_crashed(status: &std::io::Result<std::process::ExitStatus>) -> bool {
    let Ok(exit) = status else {
        return false;
    };
    #[cfg(unix)]
    {
        use std::os::unix::process::ExitStatusExt;

        // SIGILL, SIGABRT, SIGFPE, SIGSEGV and SIGBUS (7 on Linux, 10 on macOS).
        let bus = if cfg!(target_os = "linux") { 7 } else { 10 };
        exit.signal()
            .is_some_and(|signal| [4, 6, 8, 11, bus].contains(&signal))
    }
    #[cfg(windows)]
    {
        // NTSTATUS error codes (0xC0000005 access violation, 0xC0000409 fast fail, ...)
        // and 3, the exit code of abort().
        exit.code()
            .is_some_and(|code| code == 3 || code as u32 >= 0xC000_0000)
    }
}

/// An engine that stayed up this long, or finished a job, did work: its stopping
/// starts the count of failed starts over.
/// The title while frames of a video are enhanced; every message of that stage uses it, so
/// the status line does not alternate between two wordings.
const VIDEO_FRAMES_TITLE: &str = "Enhancing video";

/// De-flicker runs three frames behind the upscaler, one frame between two of its frames, so
/// frame events keep coming after it until the last frame. Once it names the status line,
/// they move the counts and the progress but leave the line to it: otherwise the title
/// would switch back and forth with every frame.
fn frames_name_the_status(runtime: &RuntimeStatus) -> bool {
    runtime.status_title != video_stage_title("deflickering")
}

const STABLE_RUN: Duration = Duration::from_secs(60);
/// Failed starts in a row after which the host gives up and shows the failure.
const MAX_FAILED_STARTS: u32 = 3;

/// How long to wait before starting the engine again after it stopped, or None when
/// it has failed too often. A start counts as failed when the engine stopped on its
/// own; its handshake does not clear the count, only a stable run or a finished job.
/// A stop the host asked for restarts at once.
fn restart_delay(
    failed_starts: &AtomicU32,
    ran: Duration,
    finished_job: bool,
    failed: bool,
) -> Option<Duration> {
    if ran >= STABLE_RUN || finished_job {
        failed_starts.store(0, Ordering::SeqCst);
    }
    if !failed {
        return Some(Duration::ZERO);
    }
    let attempt = failed_starts.fetch_add(1, Ordering::SeqCst) + 1;
    (attempt <= MAX_FAILED_STARTS).then(|| Duration::from_secs(u64::from(attempt)))
}

fn restart_overdue(restarting: bool, since: &mut Option<Instant>, now: Instant) -> bool {
    if !restarting {
        *since = None;
        return false;
    }
    now.duration_since(*since.get_or_insert(now)) >= RESTART_EXIT_GRACE
}

fn hold_until_restart(runtime: &mut RuntimeStatus, data: &Value) {
    if data.get("restart_required").and_then(Value::as_bool) == Some(true) {
        runtime.worker = "restarting".into();
    }
}

/// Whether an envelope belongs to a photo of the running batch that is not on screen.
fn is_background_photo(runtime: &RuntimeStatus, id: &str) -> bool {
    !id.is_empty()
        && id != runtime.active_job_id
        && runtime.active_batch_job_ids.iter().any(|m| m == id)
}

/// Apply an engine message, unless it reports on work the host never sent. False
/// when it was ignored: nothing more may be done with it.
fn accept_envelope(state: &Arc<AppState>, envelope: &WorkerEnvelope) -> AppResult<bool> {
    if let Some(reason) = rejection(state, envelope)? {
        eprintln!("LocalSR ignored an engine message: {reason}");
        return Ok(false);
    }
    apply_worker_envelope(state, envelope)?;
    if matches!(
        envelope.message_type.as_str(),
        "job_completed" | "video_job_completed" | "job_cancelled" | "job_failed"
    ) {
        lock(&state.worker.timed_stages)?.remove(&string(&envelope.data, "job_id"));
    }
    if matches!(
        envelope.message_type.as_str(),
        "job_completed" | "video_job_completed"
    ) {
        state.worker.finished_job.store(true, Ordering::SeqCst);
    }
    if matches!(
        envelope.message_type.as_str(),
        "job_started"
            | "job_completed"
            | "video_job_completed"
            | "job_cancelled"
            | "job_failed"
            | "benchmark_started"
            | "benchmark_completed"
            | "benchmark_cancelled"
            | "benchmark_failed"
            | "speed_probe_done"
    ) {
        crate::stay_awake::sync(state);
    }
    Ok(true)
}

/// The failure that settles a completion naming a job the host dispatched, still
/// active, with a result path the host did not ask for. Left alone the job would stay
/// active and hold up the queue; the engine's state can no longer be trusted, so it is
/// restarted. Messages about unknown or ended jobs get None and stay ignored.
fn refuse_wrong_result(
    state: &AppState,
    envelope: &WorkerEnvelope,
) -> AppResult<Option<WorkerEnvelope>> {
    if stale_reason(state, envelope)?.is_some() || wrong_output(state, envelope)?.is_none() {
        return Ok(None);
    }
    Ok(Some(WorkerEnvelope {
        message_type: "job_failed".into(),
        data: json!({
            "job_id": string(&envelope.data, "job_id"),
            "error_message": "The engine reported a result the app did not ask for.",
            "restart_required": true,
        }),
    }))
}

/// Messages that report on one job or benchmark. The engine only ever sends them
/// for work the host sent it.
fn is_job_scoped(message_type: &str) -> bool {
    matches!(
        message_type,
        "job_started"
            | "stage_started"
            | "stage_progress"
            | "stage_completed"
            | "stage_result"
            | "progress"
            | "tile_update"
            | "live_preview_frame"
            | "live_preview_warning"
            | "engine_status"
            | "result_picture_ready"
            | "job_completed"
            | "video_job_completed"
            | "job_cancelled"
            | "job_failed"
            | "video_memory"
            | "video_stage_progress"
            | "video_frame_started"
            | "video_frame_completed"
            | "video_tile_progress"
            | "benchmark_started"
            | "benchmark_stage_started"
            | "benchmark_stage_progress"
            | "benchmark_stage_completed"
            | "benchmark_progress"
            | "benchmark_tile"
            | "benchmark_preview"
            | "benchmark_model_speed"
            | "benchmark_completed"
            | "benchmark_cancelled"
            | "benchmark_failed"
            | "speed_probe_done"
            | "speed_probe_item"
    )
}

/// Why a message must be ignored, or None when the host may act on it: it has to
/// name a job the host dispatched and that has not ended, and a completion has to
/// report the output file the host asked for. A job's id and result path decide
/// what the host records, previews and later lets the user open, so neither is
/// taken from the engine's word alone.
fn rejection(state: &AppState, envelope: &WorkerEnvelope) -> AppResult<Option<String>> {
    match stale_reason(state, envelope)? {
        Some(reason) => Ok(Some(reason)),
        None => wrong_output(state, envelope),
    }
}

/// A job-scoped message that names no job the host dispatched, or one that ended.
fn stale_reason(state: &AppState, envelope: &WorkerEnvelope) -> AppResult<Option<String>> {
    let kind = envelope.message_type.as_str();
    if !is_job_scoped(kind) {
        return Ok(None);
    }
    let id = string(&envelope.data, "job_id");
    let dispatched = {
        let runtime = lock(&state.runtime)?;
        !id.is_empty()
            && if kind == "benchmark_model_speed" {
                runtime.active_job_id == id && runtime.benchmark.is_some()
            } else {
                runtime.active_job_id == id || runtime.active_batch_job_ids.contains(&id)
            }
    };
    if !dispatched {
        let shown: String = id.chars().take(64).collect();
        return Ok(Some(format!(
            "{kind} for job {shown:?}, which the host has not dispatched or has already ended"
        )));
    }
    if lock(&state.database)?.job_has_ended(&id)? {
        let shown: String = id.chars().take(64).collect();
        return Ok(Some(format!(
            "{kind} for job {shown:?}, which already ended"
        )));
    }
    Ok(None)
}

/// A completion that reports another file than the output the host requested.
fn wrong_output(state: &AppState, envelope: &WorkerEnvelope) -> AppResult<Option<String>> {
    let kind = envelope.message_type.as_str();
    if !matches!(kind, "job_completed" | "video_job_completed") {
        return Ok(None);
    }
    let id = string(&envelope.data, "job_id");
    let reported = string(&envelope.data, "output_path");
    let requested = lock(&state.database)?.requested_output(&id)?;
    // The engine writes the file the request names and reports that same path.
    if requested.as_deref().map(Path::new) == Some(Path::new(&reported)) {
        return Ok(None);
    }
    let partial = envelope.data.get("partial").and_then(Value::as_bool) == Some(true);
    if kind == "video_job_completed"
        && partial
        && requested
            .as_deref()
            .is_some_and(|path| partial_output(Path::new(path), Path::new(&reported)))
    {
        return Ok(None);
    }
    // A photo stopped with "keep the finished part" saves its finished tiles beside it.
    if kind == "job_completed"
        && partial
        && requested.as_deref().is_some_and(|path| {
            crate::results::is_partial_photo_output(Path::new(path), Path::new(&reported))
        })
    {
        return Ok(None);
    }
    let shown: String = reported.chars().take(256).collect();
    Ok(Some(format!(
        "{kind} for job {id} reports {shown:?}, which is not the output the host requested"
    )))
}

fn partial_output(requested: &Path, reported: &Path) -> bool {
    crate::results::partial_output_seconds(requested, reported).is_some()
}

fn record_run_jobs(state: &AppState, ids: &[String]) -> AppResult<()> {
    let mut tracked = lock(&state.worker.run_job_ids)?;
    for id in ids {
        if !id.is_empty() && !tracked.iter().any(|existing| existing == id) {
            tracked.push(id.clone());
        }
    }
    Ok(())
}

/// When a multi-item batch or queue run finishes and any item failed, replace the last
/// item's completion status with a failure count and the first failure's reason.
fn finalize_run_status(state: &AppState, message_type: &str) -> AppResult<()> {
    if engine_busy(&*lock(&state.runtime)?) {
        return Ok(());
    }
    if lock(&state.database)?.queued_job_count()? > 0 {
        return Ok(());
    }
    let run_ids = std::mem::take(&mut *lock(&state.worker.run_job_ids)?);
    if run_ids.len() <= 1
        || message_type == "job_cancelled"
        || state.worker.disk_stop.load(Ordering::SeqCst)
    {
        return Ok(());
    }
    let failed_errors: Vec<String> = {
        let jobs = lock(&state.database)?.list_jobs()?;
        run_ids
            .iter()
            .filter_map(|id| jobs.iter().find(|job| job.id == *id))
            .filter(|job| job.status == "failed")
            .map(|job| job.error.clone())
            .collect()
    };
    if failed_errors.is_empty() {
        return Ok(());
    }
    let mut runtime = lock(&state.runtime)?;
    if runtime.worker != "restarting" {
        runtime.status_title = format!(
            "{} of {} could not be saved",
            failed_errors.len(),
            run_ids.len()
        );
        runtime.status_detail = failed_errors
            .into_iter()
            .find(|error| !error.trim().is_empty())
            .unwrap_or_else(|| "One or more items could not be saved.".into());
    }
    Ok(())
}

fn apply_worker_envelope(state: &Arc<AppState>, envelope: &WorkerEnvelope) -> AppResult<()> {
    if envelope.message_type == "edit_memory_preview" {
        let request = string(&envelope.data, "request_id");
        if let Some(sender) = lock(&state.edit_previews)?.remove(&request) {
            let _ = sender.send(envelope.data.clone());
        }
        return Ok(());
    }
    if track_saving(state, envelope)? {
        return Ok(());
    }
    apply_job_messages(state, envelope)?;
    end_saving(state, envelope)?;
    if envelope.message_type == "job_completed" {
        if let Some(mut timing) = state
            .photo_timings
            .as_ref()
            .and_then(|timing| timing.lock().ok())
        {
            timing.worker_event(envelope);
        }
    }
    Ok(())
}

fn pixels(data: &Value, key: &str) -> u32 {
    u32::try_from(integer(data, key)).unwrap_or(0)
}

/// The save of a photo's result, kept by job id: from the status that its write began, or
/// its `result_picture_ready`, until its job ends. Returns
/// true for a picture answered by job id. It belongs to that job's save only; its empty path
/// must never be matched by the result and comparison previews, which are found by path.
fn track_saving(state: &AppState, envelope: &WorkerEnvelope) -> AppResult<bool> {
    let data = &envelope.data;
    let id = string(data, "job_id");
    if id.is_empty() {
        return Ok(false);
    }
    let entry = |runtime: &mut RuntimeStatus| -> usize {
        if let Some(at) = runtime.saving.iter().position(|entry| entry.job_id == id) {
            return at;
        }
        runtime.saving.push(SavingResult {
            job_id: id.clone(),
            ..SavingResult::default()
        });
        runtime.saving.len() - 1
    };
    match envelope.message_type.as_str() {
        "engine_status" if is_save_start(envelope) => {
            let mut runtime = lock(&state.runtime)?;
            entry(&mut runtime);
            Ok(false)
        }
        "result_picture_ready" => {
            let mut runtime = lock(&state.runtime)?;
            let at = entry(&mut runtime);
            runtime.saving[at].width = pixels(data, "width");
            runtime.saving[at].height = pixels(data, "height");
            Ok(false)
        }
        "preview_ready" => {
            let encoded = string(data, "jpeg_base64");
            let url = if encoded.is_empty() {
                None
            } else {
                crate::preview_cache::save_jpeg_base64(&state.paths.preview_root, &encoded).ok()
            };
            let stale = {
                let mut runtime = lock(&state.runtime)?;
                match runtime.saving.iter_mut().find(|entry| entry.job_id == id) {
                    // The answer for a job that ended meanwhile is kept nowhere.
                    None => url.unwrap_or_default(),
                    Some(saving) => match url {
                        None => String::new(),
                        Some(url) => {
                            saving.preview_width = pixels(data, "preview_width");
                            saving.preview_height = pixels(data, "preview_height");
                            std::mem::replace(&mut saving.preview_url, url)
                        }
                    },
                }
            };
            cleanup_stale_previews(state, vec![stale])?;
            Ok(true)
        }
        // The engine no longer holds the picture; the save goes on without it.
        "preview_failed" => Ok(true),
        _ => Ok(false),
    }
}

/// A job's end ends its save. Only `job_completed` says the file is in place: the shown
/// photo's picture then stays on screen until the saved file's own preview, asked for by its
/// path, replaces it. Any other end lets the picture go.
fn end_saving(state: &AppState, envelope: &WorkerEnvelope) -> AppResult<()> {
    let kind = envelope.message_type.as_str();
    if !matches!(kind, "job_completed" | "job_failed" | "job_cancelled") {
        return Ok(());
    }
    let data = &envelope.data;
    let id = string(data, "job_id");
    let stale = {
        let mut runtime = lock(&state.runtime)?;
        let Some(at) = runtime.saving.iter().position(|entry| entry.job_id == id) else {
            return Ok(());
        };
        if kind != "job_completed" {
            state.worker.save_failures.fetch_add(1, Ordering::SeqCst);
        }
        let url = runtime.saving.remove(at).preview_url;
        let shown = kind == "job_completed"
            && !data
                .get("partial")
                .and_then(Value::as_bool)
                .unwrap_or(false)
            && runtime.active_job_id.is_empty()
            && runtime.last_output_path == string(data, "output_path")
            && runtime.result_preview_data_url.is_empty();
        if shown {
            runtime.result_preview_data_url = url;
            String::new()
        } else {
            url
        }
    };
    cleanup_stale_previews(state, vec![stale])
}

fn apply_job_messages(state: &Arc<AppState>, envelope: &WorkerEnvelope) -> AppResult<()> {
    match envelope.message_type.as_str() {
        "stage_started" => crate::speeds::stage_started(state, &envelope.data),
        "stage_completed" => {
            if let Err(error) = crate::speeds::stage_completed(state, &envelope.data) {
                eprintln!("LocalSR could not save a stage speed: {error}");
            }
        }
        _ => {}
    }
    let id = string(&envelope.data, "job_id");
    let (member, background, batch_keep, batch_ids) = {
        let runtime = lock(&state.runtime)?;
        (
            runtime.active_batch_job_ids.contains(&id),
            is_background_photo(&runtime, &id),
            runtime.can_keep_partial,
            runtime.active_batch_job_ids.clone(),
        )
    };
    let terminal_job = matches!(
        envelope.message_type.as_str(),
        "job_completed" | "video_job_completed" | "job_failed" | "job_cancelled"
    );
    if !batch_ids.is_empty() {
        record_run_jobs(state, &batch_ids)?;
    }
    if !id.is_empty() && (terminal_job || envelope.message_type == "job_started") {
        record_run_jobs(state, std::slice::from_ref(&id))?;
    }
    if !member {
        apply_job_envelope(state, envelope)?;
        if terminal_job {
            finalize_run_status(state, envelope.message_type.as_str())?;
        }
        return Ok(());
    }
    // A photo that starts is the one the window shows from then on.
    if background && envelope.message_type != "job_started" {
        apply_background_photo(state, envelope)?;
    } else {
        apply_job_envelope(state, envelope)?;
    }
    if matches!(
        envelope.message_type.as_str(),
        "job_completed" | "job_failed" | "job_cancelled"
    ) {
        let failed = envelope.message_type == "job_failed";
        let stale = {
            let mut runtime = lock(&state.runtime)?;
            leave_batch(&mut runtime, &id, failed, batch_keep)
        };
        cleanup_stale_previews(state, stale)?;
        finalize_run_status(state, envelope.message_type.as_str())?;
    }
    Ok(())
}

/// A batch photo off screen (saving, or not started yet) updates its own row only;
/// the shown photo keeps its progress, status and preview.
fn apply_background_photo(state: &Arc<AppState>, envelope: &WorkerEnvelope) -> AppResult<()> {
    let data = &envelope.data;
    let id = string(data, "job_id");
    match envelope.message_type.as_str() {
        "progress" => {
            lock(&state.database)?.update_job_progress(&id, percentage(data, "percentage"))?;
        }
        "job_completed" => {
            let output = string(data, "output_path");
            let partial = data
                .get("partial")
                .and_then(Value::as_bool)
                .unwrap_or(false);
            // A kept part says so with its notes, as the shown photo's do.
            let notes = match (partial, string(data, "notes")) {
                (false, notes) => notes,
                (true, notes) if notes.is_empty() => stopped_title(data),
                (true, notes) => format!("{}. {notes}", stopped_title(data)),
            };
            let database = lock(&state.database)?;
            database.finish_job_with_sha256(
                &id,
                "completed",
                &output,
                &notes,
                &string(data, "output_sha256"),
            )?;
            database.record_job_duration(&id, seconds(data, "elapsed_seconds"))?;
            if partial {
                database.record_partial(&id, &partial_record(data))?;
            }
            drop(database);
            let stale = {
                let mut runtime = lock(&state.runtime)?;
                // The result shown after the batch belongs to last_output_path.
                runtime.last_output_path = output;
                std::mem::take(&mut runtime.result_preview_data_url)
            };
            cleanup_stale_previews(state, vec![stale])?;
        }
        "job_failed" => {
            lock(&state.database)?.finish_job(&id, "failed", "", &string(data, "error_message"))?;
            hold_until_restart(&mut *lock(&state.runtime)?, data);
        }
        "job_cancelled" => {
            lock(&state.database)?.finish_job(&id, "cancelled", "", cancelled_reason(state))?;
        }
        _ => {}
    }
    Ok(())
}

/// A batch photo has ended. While others remain, the batch stays active: when the
/// shown photo ended before the next one started, the window shows the batch.
fn leave_batch(
    runtime: &mut RuntimeStatus,
    id: &str,
    failed: bool,
    can_keep_partial: Option<bool>,
) -> Vec<String> {
    runtime.active_batch_job_ids.retain(|member| member != id);
    let Some(next) = runtime.active_batch_job_ids.first().cloned() else {
        return Vec::new();
    };
    if !runtime.active_job_id.is_empty() && runtime.active_job_id != id {
        return Vec::new();
    }
    runtime.active_job_id = next;
    // take_active_job cleared can_keep_partial when the shown photo ended; restore it
    // for the remaining batch members.
    runtime.can_keep_partial = can_keep_partial;
    runtime.progress = 0.0;
    runtime.elapsed_seconds = 0.0;
    runtime.estimated_remaining_seconds = 0.0;
    runtime.throughput = 0.0;
    let stale = std::mem::take(&mut runtime.result_preview_data_url);
    // A failure stays on the status line until the next photo starts.
    if runtime.worker != "restarting" && !failed {
        runtime.status_title = "Processing".into();
        runtime.status_detail = "Finishing the other photos of this batch.".into();
    }
    vec![stale]
}

pub(crate) fn apply_job_envelope(
    state: &Arc<AppState>,
    envelope: &WorkerEnvelope,
) -> AppResult<()> {
    let data = &envelope.data;
    if matches!(
        envelope.message_type.as_str(),
        "progress"
            | "video_tile_progress"
            | "video_frame_started"
            | "video_frame_completed"
            | "video_stage_progress"
    ) {
        let mut runtime = lock(&state.runtime)?;
        if runtime.hardware_note.contains(" s so far;") {
            runtime.hardware_note.clear();
        }
    }
    match envelope.message_type.as_str() {
        "worker_ready" => {
            {
                let mut runtime = lock(&state.runtime)?;
                runtime.worker = "negotiating".into();
                runtime.status_title = "Checking engine".into();
                runtime.status_detail = "Negotiating a compatible inference protocol.".into();
            }
            if let Some(mut timing) = state
                .photo_timings
                .as_ref()
                .and_then(|timing| timing.lock().ok())
            {
                timing.begin_handshake(Instant::now());
            }
            send(
                state,
                &json!({
                    "type": "handshake_request",
                    "data": {
                        "client_name": "LocalSR",
                        "client_version": env!("CARGO_PKG_VERSION"),
                        "protocol_version": PROTOCOL_VERSION
                    }
                }),
            )?;
        }
        "engine_info" => {
            let info: EngineInfo = serde_json::from_value(data.clone())?;
            if info.minimum_protocol_version > PROTOCOL_VERSION
                || info.protocol_version < PROTOCOL_VERSION
            {
                return Err(AppError::Worker(format!(
                    "inference protocol mismatch: app {}, engine {}–{}",
                    PROTOCOL_VERSION, info.minimum_protocol_version, info.protocol_version
                )));
            }
            if let Some(mut timing) = state
                .photo_timings
                .as_ref()
                .and_then(|timing| timing.lock().ok())
            {
                timing.finish_handshake(Instant::now(), data);
            }
            state.worker.engine_ready_seen.store(true, Ordering::SeqCst);
            // A new engine has no model loaded yet.
            *lock(&state.worker.last_prepare)? = None;
            lock(&state.worker.warm_models)?.clear();
            lock(&state.worker.preparing_models)?.clear();
            crate::autopilot::engine_ready(state, &info);
            let compare_shortfall = crate::compare::engine_shortfall(&info.features);
            *lock(&state.engine)? = Some(info);
            {
                let mut runtime = lock(&state.runtime)?;
                clear_preparing_downloads(&mut runtime);
                runtime.worker = "ready".into();
                runtime.status_title = "Ready".into();
                runtime.status_detail = "The isolated inference engine is ready.".into();
            }
            // Always the current value: the switch may have changed while the
            // engine was starting, before its pid and pipe existed.
            apply_low_priority(state, effective_low_priority(state));
            send(state, &json!({"type": "capabilities_request", "data": {}}))?;
            let (pair, compare_requests) = {
                let mut runtime = lock(&state.runtime)?;
                let pair = runtime.comparison_pair.clone();
                let compare_requests = match compare_shortfall {
                    Some(reason) => {
                        crate::compare::fail_loading(&mut runtime.compare, reason);
                        Vec::new()
                    }
                    None => crate::compare::pending_preview_requests(&mut runtime.compare),
                };
                (pair, compare_requests)
            };
            for (slot_name, slot) in [("showing", &pair.showing), ("against", &pair.against)] {
                if !slot.target_id.is_empty()
                    && slot.target_id != "original"
                    && slot.preview_data_url.is_empty()
                    && !slot.output_path.is_empty()
                {
                    send(
                        state,
                        &json!({"type": "preview_request", "data": {
                            "image_path": slot.output_path, "max_dimension": RESULT_PREVIEW_MAX_DIMENSION,
                            "comparison": true, "slot": slot_name, "generation": pair.generation,
                            "target_id": slot.target_id
                        }}),
                    )?;
                }
            }
            for request in compare_requests {
                send(state, &request)?;
            }
            let pending = lock(&state.database)?.pending_probe_paths()?;
            let pending_refs: Vec<String> = lock(&state.edit_references)?
                .iter()
                .filter(|entry| entry.status == "pending")
                .map(|entry| entry.path.clone())
                .collect();
            for path in pending {
                send(state, &media_probe_request(state, &path))?;
            }
            for path in pending_refs {
                send(state, &media_probe_request(state, &path))?;
            }
        }
        "capabilities_info" => {
            let mut capabilities = serde_json::from_value::<CapabilityInfo>(data.clone())?;
            sanitize_capabilities_for_build(&mut capabilities, &crate::types::BuildInfo::current());
            let _io = lock(&state.settings_io)?;
            adopt_automatic_hardware(state, &capabilities)?;
            state.programs.grant_reported(&capabilities.media);
            *lock(&state.capabilities)? = capabilities;
        }
        "media_info" => {
            let path = string(data, "media_path");
            let media_kind = string(data, "media_kind");
            let width = count32(data, "width");
            let height = count32(data, "height");
            let encoded = string(data, "jpeg_base64");
            let preview = if encoded.is_empty() {
                String::new()
            } else {
                crate::preview_cache::save_jpeg_base64(&state.paths.preview_root, &encoded)
                    .unwrap_or_default()
            };
            let thumbnail = if encoded.is_empty() {
                String::new()
            } else {
                crate::preview_cache::save_thumbnail_base64(&state.paths.preview_root, &encoded)
                    .unwrap_or_default()
            };
            let mut stale = Vec::new();
            let old_media_preview = lock(&state.database)?.get_media_preview_by_path(&path)?;
            if let Some(old) = old_media_preview {
                if old != preview {
                    stale.push(old);
                }
            }
            let old_media_thumbnail = lock(&state.database)?.get_media_thumbnail_by_path(&path)?;
            if let Some(old) = old_media_thumbnail {
                if !old.is_empty() && old != thumbnail {
                    stale.push(old);
                }
            }
            {
                let db = lock(&state.database)?;
                db.update_media_probe(
                    &path,
                    &media_kind,
                    width,
                    height,
                    integer(data, "frame_count"),
                    number(data, "fps"),
                    number(data, "duration_seconds"),
                    &preview,
                    &string(data, "hdr_format"),
                    &string(data, "audio_warning"),
                    data.get("has_audio")
                        .and_then(Value::as_bool)
                        .unwrap_or(true),
                    &string(data, "field_order"),
                )?;
                db.set_media_thumbnail(&path, &thumbnail)?;
                let source_format = data.get("source_format").and_then(Value::as_str);
                let bits = data
                    .get("bits")
                    .and_then(Value::as_u64)
                    .and_then(|v| u8::try_from(v).ok());
                let raw_cfa = data.get("raw_cfa").and_then(Value::as_str);
                let fits = data
                    .get("fits")
                    .and_then(|v| serde_json::from_value::<crate::types::FitsInfo>(v.clone()).ok());
                if source_format.is_some() || bits.is_some() || raw_cfa.is_some() || fits.is_some()
                {
                    db.update_media_probe_details(
                        &path,
                        source_format,
                        bits,
                        raw_cfa,
                        fits.as_ref(),
                    )?;
                }
            }
            let mut used_by_ref = false;
            {
                let mut edit_refs = lock(&state.edit_references)?;
                for entry in edit_refs.iter_mut() {
                    if entry.path == path {
                        if !entry.preview_data_url.is_empty() && entry.preview_data_url != preview {
                            stale.push(entry.preview_data_url.clone());
                        }
                        if media_kind != "image" {
                            entry.status = "failed".into();
                            entry.error = "Reference images must be photos.".into();
                            entry.preview_data_url.clear();
                        } else {
                            entry.width = width;
                            entry.height = height;
                            entry.preview_data_url = preview.clone();
                            entry.status = "ready".into();
                            entry.error.clear();
                            used_by_ref = true;
                        }
                    }
                }
            }
            if lock(&state.database)?.get_media_by_path(&path)?.is_none() && !preview.is_empty() {
                let mut runtime = lock(&state.runtime)?;
                if runtime.active_job_id.is_empty() && runtime.last_output_path == path {
                    let old =
                        std::mem::replace(&mut runtime.result_preview_data_url, preview.clone());
                    stale.push(old);
                } else if !used_by_ref {
                    stale.push(preview);
                }
            }
            cleanup_stale_previews(state, stale)?;
            if media_kind == "image" {
                // A photo was added: an idle engine gets the next job's model ready. A
                // failure here only leaves the job to load it, so it is not passed on.
                if let Err(error) = crate::commands::prepare_next_photo_job(state) {
                    eprintln!("Could not ask the engine to prepare the model: {error}");
                }
            }
        }
        "media_probe_failed" => {
            let path = string(data, "media_path");
            let error_message = string(data, "error_message");
            let explicit_code = data
                .get("probe_error_code")
                .or_else(|| data.get("error_code"))
                .and_then(Value::as_str)
                .filter(|s| !s.is_empty())
                .map(str::to_owned);
            let probe_error_code =
                explicit_code.or_else(|| classify_probe_error_code(&path, &error_message, data));
            lock(&state.database)?.fail_media_probe_with_code(
                &path,
                &error_message,
                probe_error_code.as_deref(),
            )?;
            for entry in lock(&state.edit_references)?.iter_mut() {
                if entry.path == path {
                    entry.status = "failed".into();
                    entry.error = error_message.clone();
                }
            }
        }
        "sequence_proxy_progress" | "sequence_proxy_ready" | "sequence_proxy_failed" => {
            crate::sequence_proxy::apply_message(state, envelope)?;
        }
        "model_speeds" => state.model_speeds.deliver(data)?,
        "photo_plan" => state.photo_plan.deliver(data)?,
        "scan_check" => state.scan_checks.deliver(data)?,
        "plan_preview_info" => {}
        "dust_found" | "dust_find_failed" => state
            .found_marks
            .deliver(data, envelope.message_type == "dust_find_failed")?,
        "text_detected" | "text_detect_failed" => state
            .text_detect
            .deliver(data, envelope.message_type == "text_detect_failed")?,
        "stamps_found" | "find_stamps_failed" => state
            .stamps_find
            .deliver(data, envelope.message_type == "find_stamps_failed")?,
        "patch_started" | "patch_stage" | "patch_completed" | "patch_failed"
        | "patch_cancelled" => {
            crate::patch_preview::apply_message(state, envelope)?;
        }
        "diagnosis" | "diagnosis_failed" | "diagnosis_cancelled" => {
            crate::autopilot::apply_message(state, envelope)?;
        }
        "region_ready" | "region_failed" => {
            let failed = envelope.message_type == "region_failed";
            let (stale, outcome) = {
                let database = lock(&state.database)?;
                let mut runtime = lock(&state.runtime)?;
                match data["slot"].as_str() {
                    Some("original" | "showing" | "against") => {
                        let before = crate::compare::pair_region_urls(
                            &runtime.comparison_pair,
                            &runtime.preview_original,
                        );
                        let crate::types::RuntimeStatus {
                            comparison_pair,
                            preview_original,
                            last_steps,
                            ..
                        } = &mut *runtime;
                        let outcome = crate::compare::apply_pair_region(
                            &database,
                            last_steps.as_ref(),
                            comparison_pair,
                            preview_original,
                            &state.paths.preview_root,
                            data,
                            failed,
                        )?;
                        (before, outcome)
                    }
                    _ => {
                        let before = crate::compare::compare_region_urls(&runtime.compare);
                        let outcome = crate::compare::apply_region(
                            &database,
                            &mut runtime.compare,
                            &state.paths.preview_root,
                            data,
                            failed,
                        )?;
                        (before, outcome)
                    }
                }
            };
            trace_region_answer(&state.crop_trace, data, failed, &outcome);
            // A crop file Windows still holds cannot be removed yet. That must not stop the
            // engine: the error used to mark it unavailable. The startup sweep removes it.
            if let Err(error) = cleanup_stale_previews(state, stale) {
                eprintln!("LocalSR could not remove an earlier preview crop: {error}");
                state.crop_trace.note("cleanup_failed", &error.to_string());
            }
        }
        "preview_ready" => {
            let path = string(data, "image_path");
            let encoded = string(data, "jpeg_base64");
            let preview_url = if encoded.is_empty() {
                None
            } else {
                crate::preview_cache::save_jpeg_base64(&state.paths.preview_root, &encoded).ok()
            };
            let mut stale = Vec::new();
            if let Some(url) = &preview_url {
                // remove_if_unreferenced keeps the file if any slot accepted it below, and
                // removes it immediately when the preview was stale or unmatched.
                stale.push(url.clone());
            }
            {
                let database = lock(&state.database)?;
                let mut runtime = lock(&state.runtime)?;
                crate::compare::apply(
                    &database,
                    &mut runtime.compare,
                    &state.paths.preview_root,
                    data,
                    false,
                )?;
            }
            {
                let mut runtime = lock(&state.runtime)?;
                stale.extend(apply_pair_preview(
                    &mut runtime,
                    data,
                    false,
                    preview_url.as_deref(),
                ));
                if let Some(url) = preview_url {
                    // A selection without pair slots (the fallback when the
                    // result history is unavailable) is matched by its path.
                    if string(data, "slot").is_empty() && runtime.comparison_output_path == path {
                        stale.push(std::mem::replace(
                            &mut runtime.comparison_preview_data_url,
                            url.clone(),
                        ));
                        runtime.comparison_error.clear();
                    }
                    if runtime.active_job_id.is_empty() && runtime.last_output_path == path {
                        stale.push(std::mem::replace(&mut runtime.result_preview_data_url, url));
                    }
                }
            }
            cleanup_stale_previews(state, stale)?;
        }
        "preview_failed" => {
            {
                let database = lock(&state.database)?;
                let mut runtime = lock(&state.runtime)?;
                crate::compare::apply(
                    &database,
                    &mut runtime.compare,
                    &state.paths.preview_root,
                    data,
                    true,
                )?;
            }
            let stale = {
                let mut runtime = lock(&state.runtime)?;
                let mut stale = apply_pair_preview(&mut runtime, data, true, None);
                if string(data, "slot").is_empty()
                    && runtime.comparison_output_path == string(data, "image_path")
                {
                    stale.push(std::mem::take(&mut runtime.comparison_preview_data_url));
                    runtime.comparison_error = string(data, "error_message");
                }
                stale
            };
            cleanup_stale_previews(state, stale)?;
        }
        "job_started" => {
            let id = string(data, "job_id");
            lock(&state.database)?.set_job_status(&id, "running")?;
            let stale = {
                let mut runtime = lock(&state.runtime)?;
                runtime.begin_active_job(id);
                runtime.video_memory = None;
                runtime.status_title = "Processing".into();
                runtime.status_detail = "Preparing the selected model.".into();
                runtime.elapsed_seconds = 0.0;
                runtime.estimated_remaining_seconds = 0.0;
                runtime.throughput = 0.0;
                runtime.throughput_unit = "tiles/s".into();
                runtime.active_tile_size = 0;
                let mut stale = vec![std::mem::take(&mut runtime.result_preview_data_url)];
                stale.extend(state.take_source_preview_url());
                stale
            };
            cleanup_stale_previews(state, stale)?;
        }
        "engine_status" => {
            // The engine's word on the hardware route. The next progress tick replaces the
            // detail line, so the note keeps it for the rest of the job.
            let mut runtime = lock(&state.runtime)?;
            if !runtime.active_job_id.is_empty() && runtime.active_job_id == string(data, "job_id")
            {
                runtime.status_detail = string(data, "message");
                runtime.hardware_note = runtime.status_detail.clone();
            }
        }
        "model_prepare_progress" => {
            let model_id = string(data, "model_id");
            let phase = string(data, "phase");
            let progress = data["progress"].as_f64().unwrap_or(0.0).clamp(0.0, 100.0);
            let message = string(data, "message");
            let install_prepare = data["install_prepare"].as_bool().unwrap_or(false);
            if message == "released" {
                lock(&state.worker.warm_models)?.clear();
            } else if phase == "ready" && !install_prepare && !model_id.is_empty() {
                let device = string(data, "device");
                let precision = string(data, "precision");
                let neural_engine = data["neural_engine"].as_bool().unwrap_or(true);
                lock(&state.worker.warm_models)?.insert((
                    model_id.clone(),
                    device,
                    precision,
                    neural_engine,
                ));
            }
            if install_prepare && !model_id.is_empty() {
                if phase == "preparing" {
                    lock(&state.worker.preparing_models)?
                        .insert(model_id.clone(), (progress, message));
                    let mut runtime = lock(&state.runtime)?;
                    if let Some(existing) = runtime
                        .downloads
                        .iter_mut()
                        .find(|item| item.model_id == model_id)
                    {
                        existing.progress = progress;
                        existing.phase = "preparing".into();
                    } else {
                        runtime.downloads.push(crate::types::ModelDownloadStatus {
                            model_id,
                            status: "downloading".into(),
                            progress,
                            downloaded_bytes: 0,
                            total_bytes: 0,
                            phase: "preparing".into(),
                            received_bytes: 0,
                        });
                    }
                    sync_primary_download_fields(&mut runtime);
                } else {
                    lock(&state.worker.preparing_models)?.remove(&model_id);
                    let mut runtime = lock(&state.runtime)?;
                    runtime
                        .downloads
                        .retain(|item| !(item.model_id == model_id && item.phase == "preparing"));
                    sync_primary_download_fields(&mut runtime);
                }
            }
        }
        "stage_started" => {
            let kind = string(data, "stage_kind");
            let model_id = string(data, "model_id");
            // The name the library shows, not the catalog id; an edit model reports its name.
            let model_name = {
                let catalog = lock(&state.catalog)?;
                crate::results::catalog_label(&catalog, &model_id).unwrap_or(model_id)
            };
            let mut runtime = lock(&state.runtime)?;
            // Only the main model's finished tiles can be kept; after it, the whole result
            // can. An engine that does not say which stage is the main model counts all.
            if let Some(primary) = data.get("primary").and_then(Value::as_bool) {
                if runtime.active_job_id == string(data, "job_id") {
                    let after = matches!(runtime.main_model.as_str(), "running" | "done");
                    runtime.main_model = match (primary, after) {
                        (true, _) => "running",
                        (false, true) => "done",
                        (false, false) => "waiting",
                    }
                    .into();
                    if runtime.main_model != "done" {
                        runtime.tiles_completed = 0;
                        runtime.tiles_total = 0;
                    }
                }
            }
            let Some(at) = job_step_index(&runtime, data) else {
                let stage = stage_label(&kind);
                let index = integer(data, "stage_index").saturating_add(1);
                let count = integer(data, "stage_count");
                runtime.status_title = format!("{stage} · stage {index}/{count}");
                runtime.status_detail = format!("Preparing {model_name}.");
                return Ok(());
            };
            runtime.job_steps[at].state = "running".into();
            // The face pass starts with the upscaler and runs inside it: the title stays
            // on the upscaler, which is still running.
            if kind == "face_restore" {
                return Ok(());
            }
            for step in &mut runtime.job_steps[..at] {
                if matches!(step.state.as_str(), "waiting" | "running") {
                    step.state = "done".into();
                }
            }
            let name = runtime.job_step_names[at].clone();
            let active_count = runtime
                .job_steps
                .iter()
                .filter(|step| !step.skipped_before_start)
                .count();
            let active_pos = runtime.job_steps[..=at]
                .iter()
                .filter(|step| !step.skipped_before_start)
                .count();
            runtime.status_title = format!("Step {active_pos} of {active_count} · {name}");
            runtime.status_detail = if model_name.is_empty() {
                format!("Preparing {name}.")
            } else {
                format!("Preparing {model_name}.")
            };
        }
        "stage_completed" => {
            let mut runtime = lock(&state.runtime)?;
            let Some(at) = job_step_index(&runtime, data) else {
                let stage = stage_label(&string(data, "stage_kind"));
                runtime.status_detail = format!("{stage} stage complete.");
                return Ok(());
            };
            let name = runtime.job_step_names[at].clone();
            let step = &mut runtime.job_steps[at];
            runtime.status_detail = if step.state == "skipped" {
                format!("{name} skipped.")
            } else {
                step.state = "done".into();
                format!("{name} done.")
            };
        }
        "stage_result" => {
            let at = {
                let runtime = lock(&state.runtime)?;
                job_step_index(&runtime, data)
            };
            let Some(at) = at else {
                return Ok(());
            };
            let skipped = data.get("skipped").and_then(Value::as_bool) == Some(true);
            let encoded = string(data, "jpeg_base64");
            // Written outside the runtime lock: the window reads snapshots meanwhile.
            let preview_url = if skipped || encoded.is_empty() {
                String::new()
            } else {
                crate::preview_cache::save_jpeg_base64(&state.paths.preview_root, &encoded)
                    .unwrap_or_default()
            };
            let stale = {
                let mut runtime = lock(&state.runtime)?;
                if job_step_index(&runtime, data) == Some(at) {
                    let has_run = runtime.step_files_run.is_some();
                    let step = &mut runtime.job_steps[at];
                    if skipped {
                        step.state = "skipped".into();
                        step.note = string(data, "note");
                    } else if matches!(step.state.as_str(), "waiting" | "running") {
                        step.state = "done".into();
                    }
                    // The engine names the file it wrote; the host builds the path itself.
                    step.kept = !skipped && !string(data, "image_path").is_empty() && has_run;
                    if preview_url.is_empty() || preview_url == step.preview_url {
                        String::new()
                    } else {
                        std::mem::replace(&mut step.preview_url, preview_url)
                    }
                } else {
                    // The job ended while the picture was written; nothing shows it.
                    preview_url
                }
            };
            cleanup_stale_previews(state, vec![stale])?;
        }
        "progress" => {
            let id = string(data, "job_id");
            let progress = percentage(data, "percentage");
            lock(&state.database)?.update_job_progress(&id, progress)?;
            let mut runtime = lock(&state.runtime)?;
            runtime.progress = progress;
            let editing = string(data, "unit") == "steps";
            let main_model = matches!(runtime.main_model.as_str(), "" | "running");
            if !editing && main_model && data.get("completed_tiles").is_some() {
                runtime.tiles_completed = runtime
                    .tiles_completed
                    .max(integer(data, "completed_tiles"));
                runtime.tiles_total = integer(data, "total_tiles");
            }
            // In a job of several stages the title keeps which one runs (two fixes can
            // both be "Restoring"); a one-stage job reads "Enhancing".
            let staged = (!runtime.job_steps.is_empty()
                && runtime.status_title.starts_with("Step "))
                || (runtime.status_title.contains(" · stage ")
                    && !runtime.status_title.ends_with(" 1/1"));
            if editing {
                runtime.status_title = "Editing".into();
            } else if !staged {
                runtime.status_title = "Enhancing".into();
            }
            let remaining = seconds(data, "estimated_remaining_seconds");
            // Editing spends most of its time outside the sampling steps; the
            // worker then names the phase it is in.
            let detail = string(data, "detail");
            runtime.status_detail = if detail.is_empty() {
                format!(
                    "{} of {} {}{}",
                    integer(data, "completed_tiles"),
                    integer(data, "total_tiles"),
                    if editing { "steps" } else { "tiles" },
                    eta_suffix(remaining)
                )
            } else {
                detail
            };
            runtime.elapsed_seconds = seconds(data, "elapsed_seconds");
            runtime.estimated_remaining_seconds = seconds(data, "estimated_remaining_seconds");
            let completed = integer(data, "completed_tiles") as f64;
            runtime.throughput = if runtime.elapsed_seconds > 0.0 {
                completed / runtime.elapsed_seconds
            } else {
                0.0
            };
            runtime.throughput_unit = if editing { "steps/s" } else { "tiles/s" }.into();
            runtime.active_tile_size = count32(data, "active_tile_size");
            runtime.device_free_memory = integer(data, "device_free_memory");
            runtime.device_allocated_memory = integer(data, "device_allocated_memory");
            runtime.live_system_ram_available = integer(data, "system_ram_available");
            runtime.live_memory_pressure_percent = number(data, "system_memory_pressure_percent");
        }
        // Tile JPEGs are coordinates plus pixels, not complete images. The
        // webview composites them into its bounded live canvas.
        "tile_update" => {
            let mut runtime = lock(&state.runtime)?;
            if runtime.active_job_id == string(data, "job_id")
                && string(data, "phase") == "completed"
                && matches!(runtime.main_model.as_str(), "" | "running")
                && data.get("completed_tiles").is_some()
            {
                runtime.tiles_completed = runtime
                    .tiles_completed
                    .max(integer(data, "completed_tiles"));
                if data.get("total_tiles").is_some() {
                    runtime.tiles_total = integer(data, "total_tiles");
                }
            }
        }
        "video_memory" => {
            let mut runtime = lock(&state.runtime)?;
            if runtime.active_job_id == string(data, "job_id") {
                runtime.video_memory = Some(data.clone());
                if data
                    .get("gpu_sample_available")
                    .and_then(Value::as_bool)
                    .unwrap_or(false)
                {
                    runtime.device_free_memory = integer(data, "device_free_memory");
                    runtime.device_allocated_memory = integer(data, "device_allocated_memory");
                }
                runtime.live_system_ram_available = integer(data, "system_ram_available");
            }
        }
        "video_stage_progress" if string(data, "stage") == "deflickering" => {
            // Between two upscaled frames: the progress and the estimate stay as they are.
            let mut runtime = lock(&state.runtime)?;
            if runtime.active_job_id == string(data, "job_id") {
                runtime.status_title = video_stage_title("deflickering").into();
                runtime.status_detail = format!(
                    "Frame {} of {}{}",
                    integer(data, "completed"),
                    integer(data, "total"),
                    eta_suffix(runtime.estimated_remaining_seconds)
                );
            }
        }
        "video_stage_progress" => {
            let mut runtime = lock(&state.runtime)?;
            if runtime.active_job_id == string(data, "job_id") {
                runtime.status_title = video_stage_title(&string(data, "stage")).into();
                let frames_done = number(data, "frames_processed");
                let frames_total = number(data, "total_frames");
                if data.get("frames_processed").is_some() {
                    runtime.frames_processed = integer(data, "frames_processed");
                }
                if data.get("total_frames").is_some() {
                    runtime.total_frames = integer(data, "total_frames");
                }
                if frames_total > 0.0 {
                    runtime.progress = (frames_done / frames_total * 100.0).clamp(0.0, 100.0);
                } else {
                    // A step without frame counts (loading a model, reading frames) starts
                    // fresh; the last step's 100 % would otherwise read as saving.
                    runtime.progress = 0.0;
                }
                runtime.estimated_remaining_seconds = seconds(data, "estimated_remaining_seconds");
                let steps = if integer(data, "total") > 0 {
                    format!(
                        "{} / {} · ",
                        integer(data, "completed"),
                        integer(data, "total")
                    )
                } else {
                    String::new()
                };
                let frames = if integer(data, "total_frames") > 0 {
                    format!(
                        "From frame {} of {} · ",
                        integer(data, "frame_index").saturating_add(1),
                        integer(data, "total_frames")
                    )
                } else {
                    String::new()
                };
                let eta = if runtime.estimated_remaining_seconds > 0.0 {
                    eta_suffix(runtime.estimated_remaining_seconds)
                        .trim_start_matches(" · ")
                        .to_string()
                } else {
                    "ETA: measuring first clip…".into()
                };
                runtime.status_detail = format!("{steps}{frames}{eta}");
                let stage = string(data, "stage");
                if stage == "audio_denoise" {
                    let done = integer(data, "completed");
                    let total = integer(data, "total");
                    if total > 0 {
                        runtime.progress =
                            ((done as f64) / (total as f64) * 100.0).clamp(0.0, 100.0);
                    }
                    let chunks = if total > 0 {
                        format!("Chunk {done} of {total}")
                    } else {
                        "Cleaning speech audio".into()
                    };
                    let suffix = eta_suffix(runtime.estimated_remaining_seconds);
                    runtime.status_detail = format!("{chunks}{suffix}");
                    runtime.throughput_unit = String::new();
                } else {
                    if stage == "saving" {
                        runtime.estimated_remaining_seconds = 0.0;
                        runtime.status_detail = "Saving the result…".into();
                    } else if stage == "partial_finalizing" {
                        runtime.estimated_remaining_seconds = 0.0;
                        runtime.status_detail = "Saving the finished part…".into();
                    }
                    runtime.throughput_unit = "frames/s".into();
                }
                runtime.elapsed_seconds = seconds(data, "elapsed_seconds");
            }
        }
        "video_frame_started" => {
            let frame = integer(data, "frame_index");
            let total = integer(data, "total_frames");
            let mut runtime = lock(&state.runtime)?;
            runtime.total_frames = total;
            runtime.frames_processed = runtime.frames_processed.max(frame);
            if total > 0 {
                let floor =
                    (runtime.frames_processed as f64 / total as f64 * 100.0).clamp(0.0, 99.0);
                runtime.progress = runtime.progress.max(floor);
            }
            if frames_name_the_status(&runtime) {
                runtime.status_title = VIDEO_FRAMES_TITLE.into();
                runtime.status_detail = format!(
                    "Frame {} of {}{}",
                    frame.saturating_add(1),
                    total,
                    if runtime.estimated_remaining_seconds > 0.0 {
                        eta_suffix(runtime.estimated_remaining_seconds)
                    } else {
                        " · ETA: measuring first tile…".into()
                    }
                );
            }
        }
        "video_tile_progress" => {
            let frame = integer(data, "frame_index") as f64;
            let done = integer(data, "completed_tiles") as f64;
            let count = integer(data, "total_tiles") as f64;
            let total = integer(data, "total_frames") as f64;
            let fraction = frame + if count > 0.0 { done / count } else { 0.0 };
            let mut runtime = lock(&state.runtime)?;
            runtime.total_frames = integer(data, "total_frames");
            // Tiles finish a frame, not the job: interpolation, de-flicker and the
            // encoder still follow, so tile progress stops short of the saving mark.
            runtime.progress = if total > 0.0 {
                (fraction / total * 100.0).clamp(0.0, 99.0)
            } else {
                0.0
            };
            runtime.elapsed_seconds = seconds(data, "elapsed_seconds");
            runtime.estimated_remaining_seconds = seconds(data, "estimated_remaining_seconds");
            runtime.active_tile_size = count32(data, "active_tile_size");
            if frames_name_the_status(&runtime) {
                runtime.status_title = VIDEO_FRAMES_TITLE.into();
                runtime.status_detail = format!(
                    "Frame {} of {}{}{}",
                    (frame as u64).saturating_add(1),
                    total as u64,
                    if count > 1.0 && done > 0.0 {
                        format!(
                            " · Tile {} / {}",
                            (done as u64).min(count as u64),
                            count as u64
                        )
                    } else {
                        String::new()
                    },
                    if runtime.estimated_remaining_seconds > 0.0 {
                        eta_suffix(runtime.estimated_remaining_seconds)
                    } else if fraction == 0.0 {
                        " · ETA: measuring first tile…".into()
                    } else {
                        " · Finishing frame".into()
                    }
                );
            }
        }
        "video_frame_completed" => {
            let id = string(data, "job_id");
            let completed = integer(data, "frames_processed") as f64;
            let total = integer(data, "total_frames") as f64;
            let progress = if total > 0.0 {
                (completed / total * 100.0).clamp(0.0, 100.0)
            } else {
                0.0
            };
            lock(&state.database)?.update_job_progress(&id, progress)?;
            let encoded = string(data, "jpeg_base64");
            let had_jpeg = !encoded.is_empty();
            let preview_url = if !had_jpeg {
                None
            } else {
                crate::preview_cache::save_jpeg_base64(&state.paths.preview_root, &encoded).ok()
            };
            let mut runtime = lock(&state.runtime)?;
            runtime.frames_processed = integer(data, "frames_processed");
            runtime.total_frames = integer(data, "total_frames");
            runtime.progress = progress;
            let elapsed = seconds(data, "elapsed_seconds");
            let remaining = seconds(data, "estimated_remaining_seconds");
            if frames_name_the_status(&runtime) {
                runtime.status_title = VIDEO_FRAMES_TITLE.into();
                runtime.status_detail = format!(
                    "Frame {} of {}{}",
                    integer(data, "frames_processed"),
                    integer(data, "total_frames"),
                    eta_suffix(remaining)
                );
            }
            if completed > 0.0 && elapsed > 0.0 {
                runtime.elapsed_seconds = elapsed;
                runtime.estimated_remaining_seconds = remaining;
                runtime.throughput = completed / elapsed;
                runtime.throughput_unit = "frames/s".into();
            }
            if had_jpeg {
                state
                    .worker
                    .result_preview_fresh
                    .store(preview_url.is_some(), Ordering::SeqCst);
            }
            let stale = preview_url
                .map(|url| std::mem::replace(&mut runtime.result_preview_data_url, url))
                .unwrap_or_default();
            drop(runtime);
            cleanup_stale_previews(state, vec![stale])?;
        }
        "live_preview_frame" => {
            let id = string(data, "job_id");
            let encoded = string(data, "jpeg_base64");
            let preview_kind = string(data, "preview_kind");
            let is_video_kind = preview_kind == "video" || preview_kind == "source_video";
            let active_matches = {
                let runtime = lock(&state.runtime)?;
                let matches = id == runtime.active_job_id && is_video_kind && !encoded.is_empty();
                if preview_kind == "video" {
                    state
                        .worker
                        .result_preview_fresh
                        .store(false, Ordering::SeqCst);
                } else if preview_kind == "source_video" {
                    state
                        .worker
                        .source_preview_fresh
                        .store(false, Ordering::SeqCst);
                }
                matches
            };
            if active_matches {
                if let Ok(url) =
                    crate::preview_cache::save_jpeg_base64(&state.paths.preview_root, &encoded)
                {
                    let stale = if preview_kind == "video" {
                        let mut runtime = lock(&state.runtime)?;
                        if id == runtime.active_job_id {
                            state
                                .worker
                                .result_preview_fresh
                                .store(true, Ordering::SeqCst);
                            std::mem::replace(&mut runtime.result_preview_data_url, url)
                        } else {
                            url
                        }
                    } else {
                        let active = lock(&state.runtime)?.active_job_id == id;
                        if active {
                            let mut slot = lock(&state.worker.source_preview_data_url)?;
                            state
                                .worker
                                .source_preview_fresh
                                .store(true, Ordering::SeqCst);
                            std::mem::replace(&mut *slot, url)
                        } else {
                            url
                        }
                    };
                    cleanup_stale_previews(state, vec![stale])?;
                }
            }
        }
        "speed_probe_item" => crate::speed_probe::item(state, data)?,
        "speed_probe_done" => {
            let mut runtime = lock(&state.runtime)?;
            if crate::speed_probe::done(&mut runtime, data) {
                hold_until_restart(&mut runtime, data);
            }
        }
        "benchmark_started" => {
            let mut runtime = lock(&state.runtime)?;
            runtime.begin_active_job(string(data, "job_id"));
            let version = string(data, "workload_version");
            let is_multi_stage = version.starts_with("localsr-benchmark-v2")
                || version.starts_with("localsr-benchmark-v3")
                || version.starts_with("localsr-benchmark-v4");
            runtime.status_title = "Benchmark running".into();
            runtime.status_detail = if is_multi_stage {
                format!(
                    "Benchmark · {} stages · warming up.",
                    integer(data, "measured_frame_count")
                )
            } else {
                format!(
                    "Warming up {} iteration(s), then measuring {} frames.",
                    integer(data, "warmup_count"),
                    integer(data, "measured_frame_count")
                )
            };
            runtime.progress = 0.0;
            runtime.estimated_remaining_seconds = 0.0;
            runtime.throughput = 0.0;
            runtime.throughput_unit = "frames/s".into();
        }
        "benchmark_progress" => {
            let stage = string(data, "stage");
            let mut runtime = lock(&state.runtime)?;
            runtime.progress = percentage(data, "percentage");
            runtime.status_title = "Benchmark running".into();
            runtime.status_detail = if stage.is_empty() {
                format!(
                    "Measured {} of {} frames.",
                    integer(data, "completed_frames"),
                    integer(data, "total_frames")
                )
            } else {
                format!(
                    "Phase {stage} · {} of {}.",
                    integer(data, "completed_frames"),
                    integer(data, "total_frames")
                )
            };
        }
        "benchmark_stage_started" | "benchmark_stage_progress" | "benchmark_stage_completed" => {
            let event = envelope.message_type.trim_start_matches("benchmark_stage_");
            let stage = string(data, "stage").replace(':', " · ");
            let completed_units = integer(data, "completed_units");
            let total_units = integer(data, "total_units");
            let mut runtime = lock(&state.runtime)?;
            runtime.progress = percentage(data, "percentage");
            if let Some(benchmark) = runtime.benchmark.as_mut() {
                benchmark.stage(
                    &string(data, "stage"),
                    integer(data, "stage_index"),
                    integer(data, "stage_count"),
                    event == "completed",
                );
            }
            runtime.status_title = "Benchmark running".into();
            runtime.status_detail = if event == "progress" && completed_units > 0 {
                if total_units > 0 {
                    format!("{stage} · iteration {completed_units} of {total_units}.")
                } else {
                    format!("{stage} · iteration {completed_units}.")
                }
            } else {
                format!("{stage} · {event}.")
            };
        }
        "benchmark_model_speed" => {
            if let Err(error) = crate::benchmark_speeds::item(state, data) {
                eprintln!("LocalSR could not save a benchmark speed measurement: {error}");
            }
        }
        "benchmark_completed" => {
            let Ok(mut result) = serde_json::from_value::<BenchmarkResult>(data["result"].clone())
            else {
                // The engine is alive; only this answer is unusable.
                let mut runtime = lock(&state.runtime)?;
                runtime.take_active_job();
                runtime.progress = 0.0;
                runtime.status_title = "Benchmark failed".into();
                runtime.status_detail =
                    "The engine's benchmark result could not be read. Nothing was saved.".into();
                return Ok(());
            };
            result.retain_device_scores(
                lock(&state.latest_benchmark)?.as_ref(),
                std::time::SystemTime::now()
                    .duration_since(std::time::UNIX_EPOCH)
                    .unwrap_or_default()
                    .as_secs(),
            );
            settings::save_benchmark(&state.paths, &result)?;
            if let Err(error) = crate::benchmark_speeds::save(state, &result) {
                eprintln!("LocalSR could not save benchmark speed measurements: {error}");
            }
            *lock(&state.latest_benchmark)? = Some(result.clone());
            let mut runtime = lock(&state.runtime)?;
            runtime.take_active_job();
            runtime.progress = 100.0;
            runtime.status_title = "Benchmark complete".into();
            runtime.status_detail = if result.is_v3() || result.is_v4() {
                if let (Some(name), Some(sec)) = (
                    result.recommended_device_name.as_deref(),
                    result.recommended_device_seconds_per_input_mp,
                ) {
                    format!("Recommended: {name} ({sec:.1} s / input MP).")
                } else {
                    "Benchmark complete · no device passed verification.".into()
                }
            } else if result.is_v2() {
                if result.cv_percent.is_none() {
                    "Measurements saved. Too few repetitions to assess consistency on this device."
                        .into()
                } else if result.stable {
                    if let Some(system_score) = result.system_score {
                        format!(
                            "GPU score {:.2} output MP/s · stable ({:.1}% spread).",
                            system_score,
                            result.cv_percent.unwrap_or_default()
                        )
                    } else {
                        format!(
                            "CPU score {:.2} output MP/s · stable ({:.1}% spread).",
                            result.cpu_score.unwrap_or_default(),
                            result.cv_percent.unwrap_or_default()
                        )
                    }
                } else {
                    format!(
                        "Unstable run ({:.1}% spread) — close background apps and retry.",
                        result.cv_percent.unwrap_or_default()
                    )
                }
            } else {
                format!(
                    "Score {:.2} · {:.2} frames/s · local result saved.",
                    result.score, result.end_to_end_fps
                )
            };
            runtime.elapsed_seconds = result.total_elapsed_seconds;
            if result.is_v3() || result.is_v4() {
                runtime.throughput = result
                    .recommended_device_seconds_per_input_mp
                    .unwrap_or_default();
                runtime.throughput_unit = "s / input MP".into();
                runtime.thermal_status = result.thermal_state.clone();
            } else if result.is_v2() {
                runtime.throughput = result.system_score.or(result.cpu_score).unwrap_or_default();
                runtime.throughput_unit = "output MP/s".into();
                runtime.thermal_status = result.thermal_state.clone();
            } else {
                runtime.throughput = result.end_to_end_fps;
                runtime.throughput_unit = "frames/s".into();
            }
        }
        "benchmark_cancelled" => {
            let mut runtime = lock(&state.runtime)?;
            runtime.take_active_job();
            runtime.progress = 0.0;
            runtime.status_title = "Benchmark cancelled".into();
            runtime.status_detail = "The benchmark score was discarded.".into();
        }
        "benchmark_failed" => {
            let mut runtime = lock(&state.runtime)?;
            runtime.take_active_job();
            hold_until_restart(&mut runtime, data);
            runtime.progress = 0.0;
            runtime.status_title = "Benchmark failed".into();
            runtime.status_detail = string(data, "error_message");
        }
        "job_completed" | "video_job_completed" => {
            let id = string(data, "job_id");
            let output = string(data, "output_path");
            // What the user should know about the finished job, such as a skipped fix;
            // kept with the job and on the status line.
            let mut notes = string(data, "notes");
            let partial = data
                .get("partial")
                .and_then(Value::as_bool)
                .unwrap_or(false);
            let stopped = if partial {
                stopped_title(data)
            } else {
                String::new()
            };
            if partial {
                notes = if notes.is_empty() {
                    stopped.clone()
                } else {
                    format!("{stopped}. {notes}")
                };
            }
            let skipped_steps = collect_skipped_steps(state, &id, data, &notes);
            {
                let database = lock(&state.database)?;
                database.finish_job_with_sha256(
                    &id,
                    "completed",
                    &output,
                    &notes,
                    &string(data, "output_sha256"),
                )?;
                if !skipped_steps.is_empty() {
                    database.record_job_skipped(&id, &skipped_steps)?;
                }
                database.record_job_duration(&id, seconds(data, "elapsed_seconds"))?;
                let mut completion = if partial {
                    partial_record(data)
                } else if let Some(duration) = data["output_duration_seconds"]
                    .as_f64()
                    .filter(|s| s.is_finite() && *s > 0.0)
                {
                    json!({ "output_duration_seconds": duration })
                } else {
                    json!({})
                };
                if data["actual_devices"]
                    .as_array()
                    .is_some_and(|devices| !devices.is_empty())
                {
                    completion["actual_devices"] = data["actual_devices"].clone();
                }
                if let Some(method) = data["remove_method"].as_str().filter(|m| !m.is_empty()) {
                    completion["remove_method"] = json!(method);
                }
                if completion
                    .as_object()
                    .is_some_and(|fields| !fields.is_empty())
                {
                    database.record_partial(&id, &completion)?;
                }
            }
            let (stale, unkept) = {
                let mut runtime = lock(&state.runtime)?;
                runtime.take_active_job();
                // The steps become `last_steps` before they are cleared; a stop that kept
                // only the finished part keeps no step pictures.
                let unkept = if partial {
                    runtime.step_files_run.take().map(|run| run.directory)
                } else {
                    crate::step_results::keep_run(&mut runtime, &id)
                };
                let mut stale = runtime.take_job_steps();
                // A video frame thumbnail is a live preview, not a completed
                // before/after result. The full-output request issued by the host
                // will populate this again only after it has decoded successfully;
                // until then a photo shows the picture its file was written from
                // (`end_saving`).
                stale.push(std::mem::take(&mut runtime.result_preview_data_url));
                stale.extend(state.take_source_preview_url());
                runtime.progress = 100.0;
                runtime.last_output_path = output;
                runtime.status_title = if partial { stopped } else { "Complete".into() };
                runtime.status_detail = if notes.is_empty() {
                    "The output was written successfully.".into()
                } else {
                    notes
                };
                runtime.elapsed_seconds =
                    seconds(data, "inference_seconds").max(seconds(data, "elapsed_seconds"));
                runtime.estimated_remaining_seconds = 0.0;
                (stale, unkept)
            };
            crate::step_results::remove_kept_folder(unkept);
            cleanup_stale_previews(state, stale)?;
            // Refresh catalog metadata in case the engine fetched a step detector on first use.
            let _ = state.refresh_catalog();
        }
        "job_cancelled" => {
            let id = string(data, "job_id");
            lock(&state.database)?.finish_job(&id, "cancelled", "", cancelled_reason(state))?;
            let stale = {
                let mut runtime = lock(&state.runtime)?;
                runtime.take_active_job();
                // A stop for a full disk keeps its reason on the status line.
                if !state.worker.disk_stop.load(Ordering::SeqCst) {
                    runtime.status_title = "Cancelled".into();
                    runtime.status_detail = "Temporary output was cleaned up.".into();
                }
                runtime.estimated_remaining_seconds = 0.0;
                let mut stale = runtime.take_job_steps();
                stale.extend(state.take_source_preview_url());
                stale
            };
            crate::step_results::drop_run(state)?;
            cleanup_stale_previews(state, stale)?;
        }
        "job_failed" => {
            let id = string(data, "job_id");
            let error = string(data, "error_message");
            if data["edit_plan_changed"] == true {
                set_queue_paused_locked(state, true);
            }
            lock(&state.database)?.finish_job(&id, "failed", "", &error)?;
            let stale = {
                let mut runtime = lock(&state.runtime)?;
                runtime.take_active_job();
                runtime.status_title = "Could not finish".into();
                runtime.status_detail = error;
                runtime.estimated_remaining_seconds = 0.0;
                hold_until_restart(&mut runtime, data);
                let mut stale = runtime.take_job_steps();
                stale.extend(state.take_source_preview_url());
                stale
            };
            crate::step_results::drop_run(state)?;
            cleanup_stale_previews(state, stale)?;
        }
        "protocol_error" => {
            let mut runtime = lock(&state.runtime)?;
            runtime.worker = "failed".into();
            runtime.status_title = "Engine incompatible".into();
            runtime.status_detail = string(data, "message");
        }
        _ => {}
    }
    Ok(())
}

/// A side of the selected pair takes an answer only when the slot, the request
/// generation, the target and the decoded file all match. Late answers for an
/// earlier pair, another media or another side are dropped, cache hits too.
fn apply_pair_preview(
    runtime: &mut RuntimeStatus,
    data: &Value,
    failed: bool,
    preview_url: Option<&str>,
) -> Vec<String> {
    let pair = &mut runtime.comparison_pair;
    if pair.media_id.is_empty()
        || data["generation"].as_u64() != Some(pair.generation)
        || pair.generation == 0
    {
        return Vec::new();
    }
    let slot = match data["slot"].as_str() {
        Some("showing") => &mut pair.showing,
        Some("against") => &mut pair.against,
        _ => return Vec::new(),
    };
    if slot.target_id == "original"
        || slot.target_id != string(data, "target_id")
        || slot.output_path != string(data, "image_path")
    {
        return Vec::new();
    }
    if failed {
        let stale = std::mem::take(&mut slot.preview_data_url);
        slot.error = string(data, "error_message");
        if slot.error.is_empty() {
            slot.error = "The preview could not be decoded. The saved file is unchanged.".into();
        }
        return vec![stale];
    }
    let Some(url) = preview_url else {
        return Vec::new();
    };
    let stale = std::mem::replace(&mut slot.preview_data_url, url.to_owned());
    slot.error.clear();
    slot.width = u32::try_from(integer(data, "width")).unwrap_or_default();
    slot.height = u32::try_from(integer(data, "height")).unwrap_or_default();
    slot.preview_width = u32::try_from(integer(data, "preview_width")).unwrap_or_default();
    slot.preview_height = u32::try_from(integer(data, "preview_height")).unwrap_or_default();
    vec![stale]
}

/// Records what became of an engine's crop answer (#230): routine outcomes are counted, the
/// ones that leave the zoom soft are kept with their detail.
fn trace_region_answer(
    trace: &crate::crop_trace::CropTrace,
    data: &Value,
    failed: bool,
    outcome: &crate::compare::RegionOutcome,
) {
    use crate::compare::RegionOutcome;
    let slot = data["slot"].as_str().unwrap_or("?");
    if failed {
        trace.note(
            "engine_failed",
            &format!("{slot}: {}", data["error_message"].as_str().unwrap_or("")),
        );
    } else {
        trace.count("engine_ready");
    }
    match outcome {
        RegionOutcome::Applied => trace.count("applied"),
        RegionOutcome::Old => trace.count("answer_old"),
        RegionOutcome::NotWaiting => trace.count("answer_not_waiting"),
        RegionOutcome::EngineFailed => {}
        RegionOutcome::Changed => trace.note("answer_file_changed", slot),
        RegionOutcome::Empty => trace.note("answer_empty", slot),
        RegionOutcome::StoreFailed(error) => {
            trace.note("store_failed", &format!("{slot}: {error}"))
        }
    }
}

pub(crate) fn cleanup_stopped_worker_previews(state: &AppState, mut stale: Vec<String>) {
    stale.extend(state.take_source_preview_url());
    let _ = cleanup_stale_previews(state, stale);
}

pub(crate) fn cleanup_stale_previews(state: &AppState, stale: Vec<String>) -> AppResult<()> {
    if stale.iter().all(String::is_empty) {
        return Ok(());
    }
    let extra = state.active_extra_preview_urls();
    let database = lock(&state.database)?;
    let runtime = lock(&state.runtime)?;
    let refs: Vec<&str> = stale.iter().map(String::as_str).collect();
    crate::preview_cache::remove_if_unreferenced_with_extras(
        &state.paths.preview_root,
        &database,
        Some(&runtime),
        &extra,
        &refs,
    )
}

fn attach_preview_url_to_envelope(state: &AppState, envelope: &mut WorkerEnvelope) {
    match envelope.message_type.as_str() {
        "media_info" => {
            let path = string(&envelope.data, "media_path");
            let url = state
                .database
                .lock()
                .ok()
                .and_then(|db| db.get_media_preview_by_path(&path).ok().flatten())
                .filter(|url| !url.is_empty())
                .or_else(|| {
                    state.edit_references.lock().ok().and_then(|refs| {
                        refs.iter()
                            .find(|entry| entry.path == path && !entry.preview_data_url.is_empty())
                            .map(|entry| entry.preview_data_url.clone())
                    })
                })
                .or_else(|| {
                    state.runtime.lock().ok().and_then(|runtime| {
                        (runtime.last_output_path == path
                            && !runtime.result_preview_data_url.is_empty())
                        .then(|| runtime.result_preview_data_url.clone())
                    })
                });
            if let Some(data) = envelope.data.as_object_mut() {
                data.remove("jpeg_base64");
                if let Some(url) = url {
                    data.insert("preview_url".into(), Value::String(url));
                }
            }
        }
        "video_frame_completed" => {
            let had_jpeg = !string(&envelope.data, "jpeg_base64").is_empty();
            let fresh = state.worker.result_preview_fresh.load(Ordering::SeqCst);
            let url = state
                .runtime
                .lock()
                .ok()
                .filter(|_| !had_jpeg || fresh)
                .map(|runtime| runtime.result_preview_data_url.clone())
                .filter(|url| !url.is_empty());
            if let Some(data) = envelope.data.as_object_mut() {
                data.remove("jpeg_base64");
                if let Some(url) = url {
                    data.insert("preview_url".into(), Value::String(url));
                }
            }
        }
        "live_preview_frame" if string(&envelope.data, "preview_kind") == "video" => {
            let fresh = state.worker.result_preview_fresh.load(Ordering::SeqCst);
            let url = state
                .runtime
                .lock()
                .ok()
                .filter(|_| fresh)
                .map(|runtime| runtime.result_preview_data_url.clone())
                .filter(|url| !url.is_empty());
            if let Some(data) = envelope.data.as_object_mut() {
                data.remove("jpeg_base64");
                if let Some(url) = url {
                    data.insert("preview_url".into(), Value::String(url));
                }
            }
        }
        "live_preview_frame" if string(&envelope.data, "preview_kind") == "source_video" => {
            let fresh = state.worker.source_preview_fresh.load(Ordering::SeqCst);
            let url = state
                .worker
                .source_preview_data_url
                .lock()
                .ok()
                .filter(|_| fresh)
                .map(|slot| slot.clone())
                .filter(|url| !url.is_empty());
            if let Some(data) = envelope.data.as_object_mut() {
                data.remove("jpeg_base64");
                if let Some(url) = url {
                    data.insert("preview_url".into(), Value::String(url));
                }
            }
        }
        // A saving photo's picture, answered by job id: in the preview folder now.
        "preview_ready" if !string(&envelope.data, "job_id").is_empty() => {
            let id = string(&envelope.data, "job_id");
            let url = state.runtime.lock().ok().and_then(|runtime| {
                runtime
                    .saving
                    .iter()
                    .find(|entry| entry.job_id == id)
                    .map(|entry| entry.preview_url.clone())
                    .filter(|url| !url.is_empty())
            });
            if let Some(data) = envelope.data.as_object_mut() {
                data.remove("jpeg_base64");
                if let Some(url) = url {
                    data.insert("preview_url".into(), Value::String(url));
                }
            }
        }
        // The picture is in the preview folder now; the window loads it by its URL.
        "stage_result" => {
            let url = state.runtime.lock().ok().and_then(|runtime| {
                job_step_index(&runtime, &envelope.data)
                    .map(|at| runtime.job_steps[at].preview_url.clone())
                    .filter(|url| !url.is_empty())
            });
            if let Some(data) = envelope.data.as_object_mut() {
                data.remove("jpeg_base64");
                if let Some(url) = url {
                    data.insert("preview_url".into(), Value::String(url));
                }
            }
        }
        "patch_stage" => {
            let url = crate::patch_preview::step_url(
                state,
                &string(&envelope.data, "patch_id"),
                integer(&envelope.data, "stage_index"),
            );
            if let Some(data) = envelope.data.as_object_mut() {
                data.remove("png_base64");
                if let Some(url) = url {
                    data.insert("preview_url".into(), Value::String(url));
                }
            }
        }
        _ => {}
    }
}

/// A media probe carries the user's optional FFmpeg for formats LocalSR omits, plus any verified
/// source file identity pinned when a launch or approved unsigned request admitted `path`.
pub(crate) fn media_probe_request(state: &AppState, path: &str) -> serde_json::Value {
    let (external, fits_stretch) = state
        .settings
        .lock()
        .map(|settings| {
            (
                settings.external_ffmpeg_path.clone(),
                settings.fits_stretch.clone(),
            )
        })
        .unwrap_or_else(|_| (String::new(), "auto".into()));
    let mut data = json!({"media_path": path, "max_dimension": 2048, "external_ffmpeg": external});
    let supports_fits = state
        .engine
        .lock()
        .ok()
        .and_then(|engine| {
            engine
                .as_ref()
                .map(|info| info.features.iter().any(|f| f == "image_fits"))
        })
        .unwrap_or(false);
    if supports_fits && fits_stretch != "auto" {
        data["fits_stretch"] = json!(fits_stretch);
    }
    if let Some(media) = lock(&state.database)
        .ok()
        .and_then(|database| database.get_media_by_path(path).ok().flatten())
        .filter(|media| media.image_sequence)
    {
        data["image_sequence"] = json!(true);
        data["sequence_fps"] = json!(media.sequence_fps);
    }
    if let Some(identity) = state
        .verified_media_identities
        .lock()
        .ok()
        .and_then(|identities| identities.get(path).copied())
    {
        if let Ok(value) = serde_json::to_value(identity) {
            data["expected_source_file_identity"] = value;
        }
    }
    json!({"type": "media_probe_request", "data": data})
}

/// The command of the current worker run, which its start verified. Read-only:
/// restoring a backup or marking an engine is left to the next worker start.
fn codec_helper_specification(state: &AppState) -> AppResult<WorkerCommand> {
    let run = lock(&state.worker.verified_run)?.clone().ok_or_else(|| {
        AppError::coded(
            "errors.host.engineNotStarted",
            "The inference engine has not started yet. Try again shortly.",
        )
    })?;
    if let Some(id) = &run.command.installed_engine_id {
        let next_root = &state.paths.next_root;
        // The marker disappears when this run confirms its install; any other
        // token belongs to an install published after this run started.
        let token = crate::updates::pending_engine_token(next_root, id);
        let same_install = token.is_none() || token == run.install_token;
        if !same_install || !crate::updates::installed_engine_looks_intact(next_root, id) {
            return Err(AppError::Worker(
                "The inference engine is being replaced. Try again when it has started.".into(),
            ));
        }
    }
    Ok(run.command)
}

pub(crate) fn codec_helper_command(state: &AppState, _app: &AppHandle) -> AppResult<Command> {
    let specification = codec_helper_specification(state)?;
    let program = shorten_windows_engine_path(&specification.program);
    let mut command = Command::new(program);
    command.args(specification.arguments);
    set_helper_overrides(&mut command)?;
    let low_priority = if let Ok(settings) = state.settings.lock() {
        set_hardware_video_environment(&mut command, &settings, |name| {
            env::var_os(name).is_some_and(|value| !value.is_empty())
        });
        if !settings.external_ffmpeg_path.is_empty() {
            let path = helper_override_path(
                std::ffi::OsStr::new(&settings.external_ffmpeg_path),
                &env::current_dir()?,
            );
            command.env("LOCALSR_EXTERNAL_FFMPEG", path);
        }
        let chosen = state
            .run_low_priority
            .lock()
            .ok()
            .and_then(|choice| *choice);
        chosen.unwrap_or(settings.low_priority)
    } else {
        false
    };
    if let Some(directory) = specification.working_directory {
        command.current_dir(shorten_windows_engine_path(&directory));
    }
    if let Some(path) = specification.python_path {
        command.env("PYTHONPATH", path);
        command.env("PYTHONUTF8", "1");
    }
    command.env("PYTHONUNBUFFERED", "1");
    if let Some(mlx_dir) = crate::engine_manager::installed_mlx_runtime_dir(&state.paths.next_root)
    {
        command.env("LOCALSR_MLX_DIR", mlx_dir);
    } else {
        command.env_remove("LOCALSR_MLX_DIR");
    }
    crate::process_priority::configure_command(&mut command, low_priority);
    Ok(command)
}

pub fn installed_worker_path(state: &AppState, app: &AppHandle) -> AppResult<PathBuf> {
    Ok(resolve_worker_command(state, app)?.program)
}

#[cfg(not(test))]
pub(crate) fn bundled_engine_executable<R: tauri::Runtime>(
    app: &tauri::AppHandle<R>,
) -> Option<PathBuf> {
    bundled_engine_executable_in(
        app.path().resource_dir().ok().as_deref(),
        env::current_exe().ok().as_deref(),
    )
}

#[cfg(test)]
pub(crate) fn bundled_engine_executable<R: tauri::Runtime>(
    _app: &tauri::AppHandle<R>,
) -> Option<PathBuf> {
    // Tests never pick up an ambient bundled engine left beside `current_exe` (such as
    // `target/release/engine` from a local app build).
    None
}

pub(crate) fn bundled_engine_executable_in(
    resource_dir: Option<&Path>,
    current_exe: Option<&Path>,
) -> Option<PathBuf> {
    let executable_name = if cfg!(windows) {
        "localsr-worker.exe"
    } else {
        "localsr-worker"
    };
    let mut candidates = Vec::new();
    if let Some(resources) = resource_dir {
        candidates.push(resources.join("engine").join(executable_name));
        candidates.push(resources.join("localsr-worker").join(executable_name));
    }
    if let Some(parent) = current_exe.and_then(Path::parent) {
        candidates.push(parent.join("engine").join(executable_name));
        candidates.push(parent.join(executable_name));
    }
    // On Windows CUDA, only the engine this version's installer named as the host's own.
    crate::updates::trusted_bundled_engine(candidates.into_iter().find(|path| path.is_file()))
}

fn compatible_bundled_engine_executable(app: &AppHandle) -> Option<PathBuf> {
    crate::updates::compatible_bundled_engine(bundled_engine_executable(app))
}

fn installed_worker_command(
    program: PathBuf,
    installed_engine_id: Option<String>,
    work_root: &Path,
) -> WorkerCommand {
    WorkerCommand {
        program,
        arguments: Vec::new(),
        working_directory: Some(work_root.to_path_buf()),
        python_path: None,
        installed_engine_id,
    }
}

fn resolve_worker_command(state: &AppState, app: &AppHandle) -> AppResult<WorkerCommand> {
    #[cfg(debug_assertions)]
    {
        if let Some(path) =
            env::var_os("LOCALSR_WORKER").filter(|_| !crate::distribution::managed_by_store())
        {
            let path = PathBuf::from(path);
            if path.is_file() {
                return Ok(WorkerCommand {
                    program: path,
                    arguments: Vec::new(),
                    working_directory: None,
                    python_path: None,
                    installed_engine_id: None,
                });
            }
            return Err(AppError::Worker(
                "LOCALSR_WORKER does not point to a file".into(),
            ));
        }
    }
    // After any explicit development worker, choose an engine or Python sources.
    let bundled = compatible_bundled_engine_executable(app);
    let cuda_blocked = crate::gpu_notice::engine_recommendation()
        .cuda_fallback()
        .is_some();
    let use_bundled = state.worker.use_bundled_fallback.load(Ordering::SeqCst);
    if use_bundled && bundled.is_none() && !cuda_blocked {
        return Err(missing_engine_error(false));
    }
    let selected = if use_bundled && bundled.is_some() {
        bundled.map(|path| (path, None))
    } else {
        let mut failed = lock(&state.worker.failed_engines)?.clone();
        let start =
            crate::updates::verified_worker_engine_start(&state.paths, bundled, &mut failed);
        lock(&state.worker.failed_engines)?.extend(failed);
        state
            .worker
            .awaiting_file_list
            .store(start.awaiting_file_list, Ordering::SeqCst);
        if start.awaiting_file_list {
            // The check that just failed is named too, as the fallback below names it.
            return Err(AppError::Worker(
                if start.verification_failed {
                    ENGINE_FAILED_AND_AWAITS_FILE_LIST
                } else {
                    ENGINE_AWAITS_FILE_LIST
                }
                .into(),
            ));
        }
        let (choice, verification_failed) = (start.choice, start.verification_failed);
        if verification_failed && matches!(choice, Some((_, None))) {
            if let Ok(mut runtime) = state.runtime.lock() {
                runtime.status_title = "Switched to bundled engine".into();
                runtime.status_detail =
                    "The installed engine failed verification; using the bundled engine instead."
                        .into();
            }
            emit_state_changed(app);
        }
        choice
    };
    if let Some((program, installed_engine_id)) = selected {
        return Ok(installed_worker_command(
            program,
            installed_engine_id,
            &state.paths.work_root,
        ));
    }

    if cuda_blocked {
        return Err(missing_engine_error(true));
    }
    #[cfg(not(debug_assertions))]
    return Err(missing_engine_error(false));

    #[cfg(debug_assertions)]
    {
        if crate::distribution::managed_by_store() {
            return Err(AppError::Worker(
                "the Store application is missing its bundled inference engine".into(),
            ));
        }
        let python_candidates = if cfg!(windows) {
            vec![
                state
                    .paths
                    .repo_root
                    .join(".venv")
                    .join("Scripts")
                    .join("python.exe"),
                state
                    .paths
                    .repo_root
                    .join(".venv311")
                    .join("Scripts")
                    .join("python.exe"),
            ]
        } else {
            vec![
                state
                    .paths
                    .repo_root
                    .join(".venv")
                    .join("bin")
                    .join("python"),
                state
                    .paths
                    .repo_root
                    .join(".venv311")
                    .join("bin")
                    .join("python"),
            ]
        };
        let program = python_candidates
            .into_iter()
            .find(|path| path.is_file())
            .unwrap_or_else(|| PathBuf::from(if cfg!(windows) { "python" } else { "python3" }));
        let source = state.paths.repo_root.join("src");
        if !source.is_dir() {
            return Err(AppError::Worker(
                "the bundled inference engine is missing; rebuild the desktop package".into(),
            ));
        }
        Ok(WorkerCommand {
            program,
            arguments: vec!["-u".into(), "-m".into(), "localsr.worker".into()],
            working_directory: Some(state.paths.repo_root.clone()),
            python_path: Some(source),
            installed_engine_id: None,
        })
    }
}

fn record_engine_exit_report(
    state: &AppState,
    status: &std::io::Result<std::process::ExitStatus>,
    stopped_by_app: bool,
    stderr_text: &str,
) {
    if stopped_by_app || state.worker.shutting_down.load(Ordering::SeqCst) {
        return;
    }
    let crash = classify_engine_exit(status, stderr_text);
    if crash.is_none() && status.as_ref().ok().and_then(|exit| exit.code()) == Some(75) {
        return;
    }
    let cancelling = state
        .worker
        .cancellation
        .lock()
        .map(|c| c.resetting || c.requested_at.is_some())
        .unwrap_or(false);
    if cancelling {
        return;
    }
    let (active_job, restarting) = state
        .runtime
        .lock()
        .map(|r| {
            (
                !r.active_job_id.is_empty() || !r.active_batch_job_ids.is_empty(),
                r.worker == "restarting",
            )
        })
        .unwrap_or((false, false));
    if restarting && crash.is_none() {
        return;
    }
    let failed_exit = status.as_ref().map(|s| !s.success()).unwrap_or(true);
    if !active_job && !failed_exit {
        return;
    }
    let mut report = crate::crash_reports::CrashReport::new(
        "engine",
        crash.map_or(
            "The inference engine ended unexpectedly",
            EngineCrash::reason,
        ),
    )
    .with_job(state);
    report.exit = Some(match status {
        Ok(exit) => format!("{exit}"),
        Err(_) => "Exit status unavailable".into(),
    });
    let tail = StderrTail::from_text(stderr_text);
    if let Some(last) = tail.last_line() {
        report.last_error = Some(last.to_owned());
    }
    let full_tail = tail.text();
    if !full_tail.is_empty() {
        report.stderr_tail = Some(full_tail);
    }
    crate::crash_reports::record(state, report);
}

fn record_worker_failure_report(state: &AppState, detail: &str) {
    if state.worker.shutting_down.load(Ordering::SeqCst) {
        return;
    }
    let report = crate::crash_reports::CrashReport::new("engine", detail).with_job(state);
    crate::crash_reports::record(state, report);
}

fn set_worker_failure(state: &AppState, app: &AppHandle, detail: String) {
    record_worker_failure_report(state, &detail);
    if let Ok(mut runtime) = state.runtime.lock() {
        runtime.worker = "failed".into();
        runtime.status_title = "Engine unavailable".into();
        runtime.status_detail = detail;
        runtime.engine_retry = false;
    }
    crate::stay_awake::sync(state);
    emit_state_changed(app);
}

/// A start that found neither a bundled nor an installed engine.
pub(crate) const NO_ENGINE: &str =
    "the packaged application is missing its bundled inference engine";

const NO_COMPATIBLE_ENGINE: &str = "no installed engine can run on this computer";

/// No engine can be started: with the CUDA engine ruled out for this computer's graphics
/// card, none that is installed fits, which is not the same as having none.
fn missing_engine_error(cuda_blocked: bool) -> AppError {
    AppError::Worker(
        if cuda_blocked {
            NO_COMPATIBLE_ENGINE
        } else {
            NO_ENGINE
        }
        .into(),
    )
}

/// A start that runs nothing while the engine an update installed waits for its signed
/// file list, and nothing else here may run (`updates::verified_worker_engine_start`).
pub(crate) const ENGINE_AWAITS_FILE_LIST: &str =
    "the installed engine waits for its signed file list";

/// The same, after another installed engine failed its check at this start.
pub(crate) const ENGINE_FAILED_AND_AWAITS_FILE_LIST: &str =
    "an installed engine failed verification, and the other waits for its signed file list";

/// What the window says while the engine waits for its file list: online, the next read of
/// the update feed fetches it and starts the engine; offline, an import brings it.
pub(crate) const AWAITING_FILE_LIST_DETAIL: &str =
    "LocalSR checks the engine this update installed against its signed file list before it \
     starts it. Choose Check for Updates… while online. Offline, import this version's \
     engine package with its .engine-files.json under Settings › Performance › Engine.";

/// The status bar after the engine could not start when LocalSR opened: the worker state,
/// the title and the detail. Without any engine to start, a copy whose engine does not come
/// in its package waits for one, which the window offers to download and the Engine dialog
/// imports, and is not broken: the Windows CUDA zip (`portable`), whose engine is larger
/// than one download may be, and an installed Windows CUDA build (`engine_outside_package`)
/// that has no engine of its version it may run.
pub(crate) fn start_failure(
    portable: bool,
    engine_outside_package: bool,
    backend: &str,
    error: &AppError,
) -> (&'static str, &'static str, String) {
    start_failure_for(
        portable,
        engine_outside_package,
        backend,
        error,
        crate::gpu_notice::engine_recommendation(),
        crate::distribution::managed_by_store(),
    )
}

fn start_failure_for(
    portable: bool,
    engine_outside_package: bool,
    backend: &str,
    error: &AppError,
    recommendation: &crate::types::EngineRecommendation,
    managed_by_store: bool,
) -> (&'static str, &'static str, String) {
    match error {
        AppError::Worker(message) if message == NO_COMPATIBLE_ENGINE => {
            let reason = recommendation
                .cuda_unavailable_reason
                .as_deref()
                .unwrap_or_default();
            let action = if managed_by_store {
                if recommendation.backend == "directml" {
                    "Install the DirectML edition of LocalSR to use this card."
                } else {
                    "Install the CPU edition of LocalSR for this computer."
                }
            } else {
                "Download or import an engine under Settings › Performance › Engine."
            };
            (
                "unavailable",
                "No compatible engine installed",
                format!("{reason} {action}"),
            )
        }
        AppError::Worker(message) if portable && message == NO_ENGINE => (
            "unavailable",
            "No engine yet",
            format!(
                "This portable copy carries no engine: the {} engine is too large for a \
                 single download. Download it, or import its files under Settings › \
                 Performance › Engine.",
                backend_name(backend)
            ),
        ),
        AppError::Worker(message) if engine_outside_package && message == NO_ENGINE => (
            "unavailable",
            "No engine for this version",
            format!(
                "LocalSR has no {} engine of this version that it can start. Download it, or \
                 import its files under Settings › Performance › Engine. Running this \
                 version's installer again with its engine parts beside it installs it too.",
                backend_name(backend)
            ),
        ),
        AppError::Worker(message)
            if message == ENGINE_AWAITS_FILE_LIST
                || message == ENGINE_FAILED_AND_AWAITS_FILE_LIST =>
        {
            let failed = if message == ENGINE_FAILED_AND_AWAITS_FILE_LIST {
                "The selected engine failed verification and is not used. "
            } else {
                ""
            };
            // Only an installed Windows CUDA build has an installer that brings its engine;
            // elsewhere the engine that came with the app runs meanwhile.
            let installer = if engine_outside_package && !portable {
                " Running this version's installer again with its engine parts beside it \
                 installs the engine too."
            } else {
                ""
            };
            (
                "unavailable",
                "Waiting for the engine's file list",
                format!("{failed}{AWAITING_FILE_LIST_DETAIL}{installer}"),
            )
        }
        other => ("failed", "Engine unavailable", other.to_string()),
    }
}

/// Start the engine and, when it cannot start, say why in the status bar, as LocalSR does
/// when it opens.
pub(crate) fn start_or_report(state: &Arc<AppState>, app: &AppHandle) {
    if let Err(error) = start_worker(state.clone(), app.clone()) {
        let config = crate::updates::UpdateConfig::load();
        let (worker, title, detail) = start_failure(
            state.paths.is_portable_copy(),
            crate::updates::bundled_engine_needs_name(
                &config.engine_id,
                &config.backend,
                std::env::consts::OS,
                crate::distribution::managed_by_store(),
            ),
            &config.backend,
            &error,
        );
        if let Ok(mut runtime) = state.runtime.lock() {
            runtime.worker = worker.into();
            runtime.status_title = title.into();
            runtime.status_detail = detail;
        }
        emit_state_changed(app);
    }
}

/// A feed read settled the engines that waited for their signed file lists (kept a list, or
/// marked an engine for reinstallation). A start that waited starts now, and says why if it
/// still cannot; an engine already running keeps running until its next start.
pub(crate) fn start_after_file_list(state: &Arc<AppState>, app: Option<&AppHandle>) {
    if !state
        .worker
        .awaiting_file_list
        .swap(false, Ordering::SeqCst)
    {
        return;
    }
    if let Some(app) = app {
        let (state, app) = (state.clone(), app.clone());
        tauri::async_runtime::spawn_blocking(move || start_or_report(&state, &app));
    }
}

/// The name of an engine kind as the window writes it (`engineDisplayName`).
fn backend_name(backend: &str) -> &'static str {
    match backend {
        "cuda" => "NVIDIA CUDA",
        "cuda12" => "NVIDIA CUDA 12",
        "rocm" => "AMD ROCm",
        "xpu" => "Intel XPU",
        "directml" => "DirectML",
        "mps" => "Apple Silicon (MPS)",
        _ => "CPU",
    }
}

/// The restart limit is reached: the failure stays, and the user may try again.
fn forced_cancel_jobs(cancellation: &crate::cancellation::Cancellation) -> Vec<String> {
    cancellation.requested_ids()
}

fn clear_pending_on_engine_exit(state: &AppState) {
    // Any in-flight synchronous or UI request waiting on this engine will never be answered.
    state
        .found_marks
        .fail_all("The engine stopped before it answered.");
    state
        .text_detect
        .fail_all("The engine stopped before it answered.");
    state
        .stamps_find
        .fail_all("The engine stopped before it answered.");
    if let Ok(mut proxies) = state.sequence_proxies.lock() {
        proxies.fail_active("The engine stopped while making a playback copy.");
    }
    state.scan_checks.clear_all();
    state.model_speeds.clear_all();
    state.photo_plan.clear_all();
    crate::speed_probe::engine_exited(state);
    if let Ok(mut stages) = state.worker.timed_stages.lock() {
        stages.clear();
    }
    crate::patch_preview::engine_started(state);
    crate::autopilot::engine_started(state);
}

fn mark_engine_unavailable(state: &AppState, detail: String) {
    if let Ok(mut runtime) = state.runtime.lock() {
        runtime.worker = "failed".into();
        runtime.status_title = "Engine unavailable".into();
        crate::compare::fail_loading(&mut runtime.compare, &detail);
        let pair = &mut runtime.comparison_pair;
        for slot in [&mut pair.showing, &mut pair.against] {
            slot.requested_region = None;
            if !slot.target_id.is_empty()
                && slot.target_id != "original"
                && slot.preview_data_url.is_empty()
                && slot.error.is_empty()
            {
                slot.error = detail.clone();
            }
        }
        runtime.preview_original.requested_region = None;
        runtime.status_detail = detail;
        runtime.engine_retry = true;
    }
}

fn give_up_on_engine(state: &AppState, app: &AppHandle, detail: String) {
    mark_engine_unavailable(state, detail);
    crate::stay_awake::sync(state);
    emit_state_changed(app);
}

/// Accepts a retry only after the host gave up restarting the engine: resets the
/// restart count and takes the offer back, so a second call is refused until it
/// gives up again.
fn begin_engine_retry(state: &AppState) -> AppResult<()> {
    let mut runtime = lock(&state.runtime)?;
    if runtime.worker != "failed" || !runtime.engine_retry {
        return Err(AppError::Worker(
            "the inference engine is not waiting to be tried again".into(),
        ));
    }
    runtime.engine_retry = false;
    state.worker.restart_count.store(0, Ordering::SeqCst);
    Ok(())
}

/// Starts the engine again after the host gave up on it. It runs through the normal
/// start, so a new failure takes the usual attempts and ends here again.
pub fn retry_engine(state: &Arc<AppState>, app: &AppHandle) -> AppResult<()> {
    begin_engine_retry(state)?;
    if let Err(error) = start_worker(state.clone(), app.clone()) {
        give_up_on_engine(state, app, error.to_string());
        return Err(error);
    }
    Ok(())
}

fn string(value: &Value, key: &str) -> String {
    value
        .get(key)
        .and_then(Value::as_str)
        .unwrap_or_default()
        .to_owned()
}

fn integer(value: &Value, key: &str) -> u64 {
    value.get(key).and_then(Value::as_u64).unwrap_or_default()
}

fn number(value: &Value, key: &str) -> f64 {
    value.get(key).and_then(Value::as_f64).unwrap_or_default()
}

/// A percentage the engine reported, kept within 0 to 100 for the progress bar.
fn percentage(value: &Value, key: &str) -> f64 {
    number(value, key).clamp(0.0, 100.0)
}

/// A time span the engine reported; a negative one counts as none.
fn seconds(value: &Value, key: &str) -> f64 {
    number(value, key).max(0.0)
}

/// A count that has to fit 32 bits, such as an image side; a larger one saturates
/// instead of wrapping around to a small number.
fn count32(value: &Value, key: &str) -> u32 {
    u32::try_from(integer(value, key)).unwrap_or(u32::MAX)
}

fn eta_suffix(seconds: f64) -> String {
    if !seconds.is_finite() || seconds <= 0.0 {
        return String::new();
    }
    let total = seconds.round() as u64;
    if total >= 86400 {
        format!(" · ETA ≈ {}d {}h", total / 86400, total % 86400 / 3600)
    } else if total >= 3600 {
        format!(" · ETA ≈ {}h {}m", total / 3600, total % 3600 / 60)
    } else if total >= 60 {
        format!(" · ETA {}:{:02}", total / 60, total % 60)
    } else {
        format!(" · ETA {total}s")
    }
}

fn worker_interruption_detail(exit_summary: &str, last_confirmed_stage: &str) -> String {
    let stage = last_confirmed_stage.trim();
    if stage.is_empty() || matches!(stage, "Ready" | "Starting" | "Checking engine") {
        format!("{exit_summary} before the worker confirmed a processing stage.")
    } else {
        format!("{exit_summary}. Last confirmed stage: {stage}.")
    }
}

fn video_stage_title(stage: &str) -> &'static str {
    match stage {
        "verifying_model" => "Checking model files",
        "external_decode" => "Converting the source with your FFmpeg",
        "external_encode" => "Encoding with your FFmpeg",
        "loading_audio_denoise" => "Loading audio model",
        "audio_denoise" => "Audio cleanup",
        "loading_model" => "Loading video model",
        "colour_preparing" => "Adding colour",
        "deflickering" => "De-flickering",
        "partial_finalizing" => "Saving the finished part",
        "loading_interpolation" => "Loading frame interpolation",
        "reading_frames" => "Reading video frames",
        "preparing_clip" => "Preparing clip",
        "encoding" => "Encoding clip",
        "enhancing" => "Enhancing clip",
        "decoding" => "Decoding enhanced clip",
        "finishing" => "Finishing clip",
        "saving" => "Saving video",
        _ => "Processing video",
    }
}

fn stage_label(kind: &str) -> &'static str {
    crate::steps::registry().stage_label(kind)
}

/// A step as the plan line names it: its kind, the plan's role (`fix`, `primary`,
/// `face`, `step`, ...), the problem it fixes and the row's label.
#[derive(Clone, Copy)]
struct PlanStepRef<'a> {
    kind: &'a str,
    role: &'a str,
    fix: &'a str,
    label: &'a str,
}

/// The settings a step's name depends on.
#[derive(Clone, Copy)]
struct PlanLineSettings<'a> {
    output_scale: u32,
    video_target_resolution: u32,
    video_interpolation: &'a str,
    /// A photo's target size as the job names it (`Upscale to 3000 px`); it has no output scale.
    target: Option<&'a str>,
}

/// The plan line's short name of a step (`stageStepName`, src/lib/planLine.ts), so the
/// status title and the panel foot use the same words. tests/fixtures/step_names.json
/// holds both tables to one list.
fn plan_step_name(
    stage: PlanStepRef<'_>,
    settings: PlanLineSettings<'_>,
    is_video: bool,
) -> String {
    if stage.role == "fix" || (stage.role == "primary" && !stage.fix.is_empty()) {
        return match stage.fix {
            "jpeg" if is_video => "Compression",
            "jpeg" => "JPEG",
            "blur" => "Blur",
            "noise" => "Noise",
            "colour" => "Colour",
            _ => stage.label,
        }
        .into();
    }
    if stage.role == "primary" && matches!(stage.kind, "upscale" | "video") {
        if stage.kind == "video" && settings.video_target_resolution > 0 {
            return format!("Upscale to {} px", settings.video_target_resolution);
        }
        if let Some(target) = settings.target {
            return format!("Upscale to {target}");
        }
        return format!("Upscale {}×", settings.output_scale);
    }
    if stage.role == "primary" && stage.kind == "restore" {
        return "Fix".into();
    }
    match stage.kind {
        "edit" => "Edit",
        "deflicker" => "De-flicker",
        "interpolate" => match settings.video_interpolation {
            "x2" => "2× frames",
            "x4" => "4× frames",
            "fps60" => "60 fps",
            "fps120" => "120 fps",
            _ => match stage.label {
                "Interpolate 2×" => "2× frames",
                "Interpolate 4×" => "4× frames",
                "Interpolate to 60 fps" => "60 fps",
                "Interpolate to 120 fps" => "120 fps",
                label => label,
            },
        },
        "audio_denoise" => "Audio noise",
        "face_restore" => "Faces",
        _ => stage.label,
    }
    .into()
}

/// The steps of a photo job of two or more stages, as the engine will run them, with
/// their plan-line names. Any other job has none.
#[cfg_attr(not(test), allow(dead_code))]
fn job_steps_for(message: &Value) -> (Vec<JobStep>, Vec<String>) {
    job_steps_for_with_skipped(message, &[])
}

/// Like `job_steps_for`, also inserting steps known not to run before start (unpainted `repair`,
/// C14) marked `skipped_before_start: true` so they are shown without being counted in `Step x of y`.
pub(crate) fn job_steps_for_with_skipped(
    message: &Value,
    skipped_before_start: &[String],
) -> (Vec<JobStep>, Vec<String>) {
    let data = &message["data"];
    let stages = match data["stages"].as_array() {
        Some(stages)
            if message["type"] == "job_request"
                && (stages.len() >= 2
                    || (!stages.is_empty() && !skipped_before_start.is_empty())) =>
        {
            stages
        }
        _ => return (Vec::new(), Vec::new()),
    };
    let target_name =
        serde_json::from_value::<crate::target_size::TargetBox>(data["target_size"].clone())
            .ok()
            .map(|target| target.describe());
    let settings = PlanLineSettings {
        output_scale: u32::try_from(integer(data, "output_scale"))
            .unwrap_or(1)
            .max(1),
        video_target_resolution: 0,
        video_interpolation: "off",
        target: target_name.as_deref(),
    };
    let steps = crate::steps::registry();
    let (mut job_steps, mut names): (Vec<JobStep>, Vec<String>) = stages
        .iter()
        .map(|stage| {
            let kind = string(stage, "kind");
            let fix = string(stage, "fix");
            let step = string(stage, "step");
            let role = match string(stage, "role").as_str() {
                role @ ("fix" | "primary") => role.to_owned(),
                _ if kind == "face_restore" => "face".into(),
                _ => "step".into(),
            };
            let label = steps
                .step(if step.is_empty() { &kind } else { &step })
                .map_or(kind.as_str(), |definition| definition.label.as_str());
            let name = plan_step_name(
                PlanStepRef {
                    kind: &kind,
                    role: &role,
                    fix: &fix,
                    label,
                },
                settings,
                false,
            );
            let job_step = JobStep {
                model_id: string(stage, "model_id"),
                state: "waiting".into(),
                kind,
                fix,
                ..JobStep::default()
            };
            (job_step, name)
        })
        .unzip();
    for skipped_id in skipped_before_start {
        if skipped_id == "repair" && !job_steps.iter().any(|s| s.kind == "repair") {
            let label = steps
                .step("repair")
                .map_or("Dust & scratches", |definition| definition.label.as_str())
                .to_owned();
            job_steps.insert(
                0,
                JobStep {
                    kind: "repair".into(),
                    fix: String::new(),
                    model_id: String::new(),
                    state: "skipped".into(),
                    note: "No marks painted on this photo.".into(),
                    preview_url: String::new(),
                    kept: false,
                    skipped_before_start: true,
                },
            );
            names.insert(0, label);
        }
    }
    (job_steps, names)
}

/// The position in `job_steps` of the stage a message reports, when the steps describe
/// the stages the engine runs. Steps with `skipped_before_start` were never sent to the
/// engine and are skipped when mapping `stage_index`.
fn job_step_index(runtime: &RuntimeStatus, data: &Value) -> Option<usize> {
    let count = usize::try_from(integer(data, "stage_count")).ok()?;
    let index = usize::try_from(integer(data, "stage_index")).ok()?;
    if runtime.active_job_id != string(data, "job_id") || index >= count {
        return None;
    }
    let active_indices: Vec<usize> = runtime
        .job_steps
        .iter()
        .enumerate()
        .filter_map(|(i, step)| (!step.skipped_before_start).then_some(i))
        .collect();
    if active_indices.len() != count {
        return None;
    }
    active_indices.get(index).copied()
}

/// High-frequency inference messages are already delivered through the typed
/// `worker-message` event. Emitting a second full snapshot for every tile used
/// to make the webview copy and deserialize the entire catalog thousands of
/// times during one image, which could leave zoom and pan controls unresponsive.
fn should_emit_state_changed(message_type: &str) -> bool {
    !matches!(
        message_type,
        "progress"
            | "media_probe_progress"
            | "stage_progress"
            | "tile_update"
            | "video_frame_started"
            | "video_stage_progress"
            | "video_memory"
            | "video_frame_completed"
            | "benchmark_progress"
            | "benchmark_stage_progress"
            | "benchmark_preview"
            | "benchmark_tile"
            | "live_preview_frame"
            | "video_tile_progress"
    )
}

/// One bound for every result preview, the automatic one after a job and both
/// sides of a comparison, so a finished result is decoded once and then served
/// from the decoder's cache.
pub const RESULT_PREVIEW_MAX_DIMENSION: u32 = 2048;

/// The text of the "finished" notice, or None while more work is queued: the notice says
/// LocalSR is done, which a photo of a long batch is not.
/// The system's default notification sound, when the user turned it on.
fn with_completion_sound<R: tauri::Runtime>(
    state: &AppState,
    builder: tauri_plugin_notification::NotificationBuilder<R>,
) -> tauri_plugin_notification::NotificationBuilder<R> {
    if !lock(&state.settings).is_ok_and(|settings| settings.completion_sound) {
        return builder;
    }
    builder.sound(if cfg!(target_os = "macos") {
        "NSUserNotificationDefaultSoundName"
    } else if cfg!(windows) {
        "Default"
    } else {
        "message-new-instant"
    })
}

fn parse_skipped_array(data: &Value) -> Vec<crate::results::SkippedStep> {
    data.get("skipped")
        .and_then(Value::as_array)
        .map(|items| {
            items
                .iter()
                .filter_map(|item| {
                    let step = item.get("step").and_then(Value::as_str)?.trim();
                    let reason = item
                        .get("reason")
                        .and_then(Value::as_str)
                        .unwrap_or("")
                        .trim();
                    (!step.is_empty()).then(|| crate::results::SkippedStep {
                        step: step.to_owned(),
                        reason: if reason.is_empty() {
                            "could not run".into()
                        } else {
                            reason.to_owned()
                        },
                    })
                })
                .collect()
        })
        .unwrap_or_default()
}

fn collect_skipped_steps(
    state: &AppState,
    job_id: &str,
    data: &Value,
    notes: &str,
) -> Vec<crate::results::SkippedStep> {
    let from_payload = parse_skipped_array(data);
    if !from_payload.is_empty() {
        return from_payload;
    }
    let Ok(runtime) = state.runtime.lock() else {
        return Vec::new();
    };
    if runtime.active_job_id != job_id {
        return Vec::new();
    }
    let steps_reg = crate::steps::registry();
    let mut skipped = Vec::new();
    for (idx, step) in runtime.job_steps.iter().enumerate() {
        if step.state != "skipped" || step.skipped_before_start {
            continue;
        }
        let label = runtime
            .job_step_names
            .get(idx)
            .filter(|name| !name.is_empty())
            .cloned()
            .unwrap_or_else(|| {
                let id = if !step.fix.is_empty() {
                    step.fix.as_str()
                } else {
                    step.kind.as_str()
                };
                steps_reg
                    .step(id)
                    .map_or_else(|| id.to_owned(), |def| def.label.clone())
            });
        let reason = step.note.trim();
        let reason = if !reason.is_empty() {
            reason.to_owned()
        } else if !notes.trim().is_empty() {
            notes.trim().to_owned()
        } else {
            "could not run".into()
        };
        skipped.push(crate::results::SkippedStep {
            step: label,
            reason,
        });
    }
    skipped
}

/// Failure notifications follow the same switch as finish notifications ("Notify when a file
/// finishes"): with it off, a failed job shows only in the window.
pub(crate) fn failed_notice_allowed(state: &AppState) -> bool {
    lock(&state.settings).is_ok_and(|settings| settings.notify_on_finish)
}

pub(crate) fn finished_notice(state: &AppState, data: &Value) -> Option<String> {
    if !lock(&state.settings).is_ok_and(|settings| settings.notify_on_finish) {
        return None;
    }
    let job_id = string(data, "job_id");
    let file_name = (!job_id.is_empty())
        .then(|| {
            state
                .database
                .lock()
                .ok()
                .and_then(|database| database.job_media_name(&job_id).ok())
                .flatten()
        })
        .flatten()
        .or_else(|| {
            let output_path = string(data, "output_path");
            Path::new(&output_path)
                .file_name()
                .and_then(|name| name.to_str())
                .map(str::to_owned)
        })
        .filter(|name| !name.is_empty());
    let mut skipped = parse_skipped_array(data);
    if skipped.is_empty() && !job_id.is_empty() {
        skipped = state
            .database
            .lock()
            .ok()
            .and_then(|database| database.job_ui(&job_id).ok().flatten())
            .map(|ui| ui.skipped)
            .unwrap_or_default();
    }
    let notes_are_info = data
        .get("notes_are_info")
        .and_then(Value::as_bool)
        .unwrap_or(false);
    let strings = state.native_strings_snapshot();
    if !notes_are_info && !skipped.is_empty() {
        let default_subject =
            strings.get("native.notification.defaultSubject", "Your enhanced media");
        let subject = file_name.as_deref().unwrap_or(default_subject);
        return Some(if skipped.len() == 1 {
            strings.format(
                "native.notification.doneSkippedOne",
                "{{subject}}: done. {{step}} was skipped: {{reason}}",
                &[
                    ("subject", subject),
                    (
                        "step",
                        crate::tray::localized_action_label(&skipped[0].step, &strings),
                    ),
                    (
                        "reason",
                        match skipped[0].reason.as_str() {
                            "No faces were found." => {
                                strings.get("backend.detail.noFaces", &skipped[0].reason)
                            }
                            "No marks painted on this photo." => {
                                strings.get("backend.detail.noMarks", &skipped[0].reason)
                            }
                            "could not run" => {
                                strings.get("backend.detail.couldNotRun", &skipped[0].reason)
                            }
                            _ => skipped[0].reason.as_str(),
                        },
                    ),
                ],
            )
        } else {
            let count = skipped.len().to_string();
            strings.format(
                "native.notification.doneSkippedMany",
                "{{subject}}: done. {{count}} fixes were skipped; the Outputs card lists them.",
                &[("subject", subject), ("count", count.as_str())],
            )
        });
    }
    let base = match file_name {
        Some(name) => strings.format(
            "native.notification.fileReady",
            "{{name}} is ready.",
            &[("name", name.as_str())],
        ),
        None => strings
            .get(
                "native.notification.mediaReady",
                "Your enhanced media is ready.",
            )
            .to_owned(),
    };
    // Notes without a skipped step are information (a target size's resize, the route taken).
    Some(base)
}

/// The start of the status the engine sends as a photo's or an edit's result begins to be
/// written (`save_status_message` in src/localsr/core/output_publish.py), e.g. "Writing a
/// 6,400 × 4,268 PNG (27 MP).".
const SAVE_STATUS_PREFIX: &str = "Writing a ";

fn is_save_start(envelope: &WorkerEnvelope) -> bool {
    envelope.message_type == "engine_status"
        && string(&envelope.data, "message").starts_with(SAVE_STATUS_PREFIX)
}

/// The shown photo's finished picture, asked for by its job id as soon as the engine holds it
/// (`result_picture_ready`), while its file is still being written. A photo off screen (a
/// batch photo saved while the next one runs) is not asked for: nothing would show it.
fn saving_preview_request(state: &AppState, envelope: &WorkerEnvelope) -> Option<Value> {
    if envelope.message_type != "result_picture_ready" {
        return None;
    }
    let id = string(&envelope.data, "job_id");
    let runtime = state.runtime.lock().ok()?;
    let saving = runtime.saving.iter().any(|entry| entry.job_id == id);
    (saving && runtime.active_job_id == id).then(|| {
        json!({"type": "preview_request", "data": {
            "job_id": id,
            "max_dimension": RESULT_PREVIEW_MAX_DIMENSION,
        }})
    })
}

/// The window learns that a photo's write began from the engine's status, marked so that it
/// need not read the status text.
fn mark_save_start(envelope: &mut WorkerEnvelope) {
    if is_save_start(envelope) {
        if let Some(data) = envelope.data.as_object_mut() {
            data.insert("saving".into(), Value::Bool(true));
        }
    }
}

/// A completed comparison must come from the full output file, never from the
/// last progressive tile or video frame. Keep this request in the native host
/// so it cannot race the completion state applied above.
fn completion_preview_request(state: &AppState, envelope: &WorkerEnvelope) -> Option<Value> {
    let output_path = string(&envelope.data, "output_path");
    // A result that is a link could show another file's pixels.
    if output_path.is_empty()
        || crate::results::ensure_not_linked(std::path::Path::new(&output_path)).is_err()
    {
        return None;
    }
    match envelope.message_type.as_str() {
        "job_completed" => Some(json!({
            "type": "preview_request",
            "data": {"image_path": output_path, "max_dimension": RESULT_PREVIEW_MAX_DIMENSION}
        })),
        // The probe carries the user's FFmpeg too: a video it encoded may need it to open.
        "video_job_completed" => Some(media_probe_request(state, &output_path)),
        _ => None,
    }
}

/// Classify a probe failure into a stable UI code (`no_video` or `video_as_image`, C20).
pub(crate) fn classify_probe_error_code(
    path: &str,
    error_message: &str,
    data: &Value,
) -> Option<String> {
    let reason = data.get("reason").and_then(Value::as_str).unwrap_or("");
    let lower = error_message.to_ascii_lowercase();
    if reason == "no_video"
        || lower.contains("has no video")
        || lower.contains("has no picture, only sound")
        || lower.contains("no video stream")
        || lower.contains("no video track")
    {
        return Some("no_video".into());
    }
    if reason == "video_as_image"
        || (lower.contains("not a picture") && looks_like_video_container(Path::new(path)))
    {
        return Some("video_as_image".into());
    }
    None
}

/// Sniff the first bytes of a file to tell whether a video container was renamed with a picture
/// extension (C20 / W-22). Never treats HEIF/HEIC/AVIF ISO BMFF images as video.
fn looks_like_video_container(path: &Path) -> bool {
    use std::io::Read;

    let Ok(mut file) = std::fs::File::open(path) else {
        return false;
    };
    let mut header = [0u8; 16];
    let Ok(read) = file.read(&mut header) else {
        return false;
    };
    if read < 12 {
        return false;
    }
    // ISO BMFF (`ftyp` at offset 4): MP4/MOV/M4V/3GP brands (excluding HEIF/HEIC/AVIF images).
    if &header[4..8] == b"ftyp" {
        let brand = &header[8..12];
        let image_brand = matches!(
            brand,
            b"heic"
                | b"heix"
                | b"hevc"
                | b"hevx"
                | b"heim"
                | b"heis"
                | b"mif1"
                | b"msf1"
                | b"avif"
                | b"avis"
        );
        return !image_brand;
    }
    // Matroska / WebM EBML header.
    if header.starts_with(&[0x1A, 0x45, 0xDF, 0xA3]) {
        return true;
    }
    // AVI (`RIFF....AVI `).
    if &header[0..4] == b"RIFF" && &header[8..12] == b"AVI " {
        return true;
    }
    // FLV (`FLV\x01`).
    if header.starts_with(b"FLV\x01") {
        return true;
    }
    // Ogg container (`OggS`).
    if header.starts_with(b"OggS") {
        return true;
    }
    // ASF / WMV GUID.
    if header.starts_with(&[
        0x30, 0x26, 0xB2, 0x75, 0x8E, 0x66, 0xCF, 0x11, 0xA6, 0xD9, 0x00, 0xAA,
    ]) {
        return true;
    }
    false
}

/// Follow the engine's device choice in Automatic and adopt a pre-Automatic saved default
/// once. An explicitly selected GPU stays saved if it is temporarily missing.
/// The caller holds settings_io through publishing the capability report.
fn adopt_automatic_hardware(state: &AppState, capabilities: &CapabilityInfo) -> AppResult<()> {
    let supported = lock(&state.engine)?
        .as_ref()
        .is_some_and(|engine| engine.features.iter().any(|f| f == "automatic_device"));
    let choose_device = state.choose_device.swap(false, Ordering::SeqCst);
    let mut settings = lock(&state.settings)?;
    let previous = (
        settings.device_id.clone(),
        settings.automatic_device,
        settings.automatic_device_migrated,
        settings.device_identity.clone(),
        settings.device_pick_lost.clone(),
    );
    // A DirectML pick follows its adapter to the index Windows gives it now, or falls
    // back to Automatic with a note, before Automatic resolves its device.
    crate::device_identity::reconcile_device_identity(&mut settings, capabilities);
    resolve_automatic_hardware(&mut settings, capabilities, supported, choose_device);
    let changed = previous.0 != settings.device_id
        || previous.1 != settings.automatic_device
        || previous.2 != settings.automatic_device_migrated
        || previous.3 != settings.device_identity
        || previous.4 != settings.device_pick_lost;
    drop(settings);
    if changed {
        if let Err(error) = state.write_settings() {
            let mut settings = lock(&state.settings)?;
            (
                settings.device_id,
                settings.automatic_device,
                settings.automatic_device_migrated,
                settings.device_identity,
                settings.device_pick_lost,
            ) = previous;
            eprintln!("Could not save the selected device: {error}");
        }
    }
    Ok(())
}

/// Strip MPS from worker capabilities on editions where Metal is off (Intel Mac Labs).
pub(crate) fn sanitize_capabilities_for_build(
    capabilities: &mut CapabilityInfo,
    build: &crate::types::BuildInfo,
) {
    if build.allows_mps() {
        return;
    }
    capabilities
        .devices
        .retain(|device| device.id != "mps" && device.device_type != "mps");
    if let Some(choice) = capabilities.device_choice.as_mut() {
        if choice.device_id == "mps" {
            choice.device_id = "cpu".into();
            choice.code = "only_device".into();
        }
    }
}

/// Also used when a settings recovery restores factory defaults with known hardware.
pub(crate) fn resolve_automatic_hardware(
    settings: &mut crate::types::UiSettings,
    capabilities: &CapabilityInfo,
    supported: bool,
    choose_device: bool,
) {
    resolve_automatic_hardware_for_build(
        settings,
        capabilities,
        supported,
        choose_device,
        &crate::types::BuildInfo::current(),
    );
}

pub(crate) fn resolve_automatic_hardware_for_build(
    settings: &mut crate::types::UiSettings,
    capabilities: &CapabilityInfo,
    supported: bool,
    choose_device: bool,
    build: &crate::types::BuildInfo,
) {
    if !build.allows_mps() && settings.device_id == "mps" {
        settings.device_id = "cpu".into();
    }
    let default_device = first_run_device_for(capabilities).unwrap_or_else(|| "cpu".into());
    // CPU is the placeholder in fresh factory defaults, including defaults saved before
    // hardware detection. The legacy engine-install flow also selected an available GPU.
    let legacy_engine_switch = choose_device && !supported && !settings.automatic_device_migrated;
    if settings.automatic_device || settings.device_id == "cpu" && legacy_engine_switch {
        settings.device_id.clone_from(&default_device);
    }
    if !settings.automatic_device_migrated {
        if supported {
            settings.automatic_device |= settings.device_id == default_device;
            settings.automatic_device_migrated = true;
        } else {
            settings.automatic_device = false;
        }
    }
}

/// Choose the first-run device, honouring C24 `device_choice` when the engine reports it.
fn first_run_device_for(capabilities: &CapabilityInfo) -> Option<String> {
    if let Some(choice) = &capabilities.device_choice {
        if choice.code == "cpu_faster" || choice.device_id == "cpu" {
            return None;
        }
        if !choice.device_id.is_empty()
            && capabilities
                .devices
                .iter()
                .any(|device| device.id == choice.device_id)
        {
            return Some(choice.device_id.clone());
        }
    }
    first_run_device(&capabilities.devices)
}

/// The device a new installation starts on. DirectML and OpenVINO GPU adapters are ranked by
/// dedicated memory, preferring discrete cards over integrated graphics.
fn first_run_device(devices: &[DeviceInfo]) -> Option<String> {
    devices
        .iter()
        .find(|device| {
            device.id == "mps"
                || device.id == "cuda"
                || device.id.starts_with("cuda:")
                || device.id == "xpu"
                || device.id.starts_with("xpu:")
        })
        .or_else(|| {
            devices
                .iter()
                .filter(|device| {
                    device.device_type != "npu"
                        && (device.id.starts_with("directml:")
                            || device.id.starts_with("openvino:"))
                })
                .max_by_key(|device| (!device.is_integrated, device.total_memory))
        })
        .or_else(|| {
            devices
                .iter()
                .filter(|device| device.device_type == "npu" && device.id.starts_with("openvino:"))
                .max_by_key(|device| device.total_memory)
        })
        .map(|device| device.id.clone())
}

#[cfg(test)]
mod tests;

fn sync_primary_download_fields(runtime: &mut crate::types::RuntimeStatus) {
    let primary = runtime
        .downloads
        .iter()
        .find(|item| item.status == "downloading")
        .or_else(|| runtime.downloads.first());
    runtime.download_model_id = primary
        .map(|item| item.model_id.clone())
        .unwrap_or_default();
    runtime.download_progress = primary.map(|item| item.progress).unwrap_or(0.0);
}

fn clear_preparing_downloads(runtime: &mut crate::types::RuntimeStatus) {
    let before = runtime.downloads.len();
    runtime.downloads.retain(|item| item.phase != "preparing");
    if runtime.downloads.len() != before {
        sync_primary_download_fields(runtime);
    }
}

#[cfg(test)]
mod lane553_queue_tests {
    use std::{fs, path::PathBuf, sync::Arc};

    use serde_json::{json, Value};
    use uuid::Uuid;

    use super::*;
    use crate::paths::AppPaths;

    #[test]
    fn failed_edit_retains_reference_copies_for_retry_until_hidden_or_cleared() {
        let directory = tempfile::tempdir().unwrap();
        let state = Arc::new(crate::commands::tests::edit_batches::edit_state(
            directory.path(),
        ));
        let reference = crate::commands::tests::edit_batches::ready_reference(
            &state,
            directory.path(),
            "ref.png",
        );
        let mut input = crate::commands::tests::edit_batches::edit_input(&["a", "b"]);
        input.reference_ids = vec![reference];
        crate::commands::start_edit_checked(&state, input).unwrap();

        // Remove the user's original reference file so retry relies solely on edit-refs.
        fs::remove_file(directory.path().join("refs").join("ref.png")).unwrap();

        let jobs = lock(&state.database)
            .unwrap()
            .unfinished_jobs(false)
            .unwrap();
        assert_eq!(jobs.len(), 2);
        let first_id = jobs[0].id.clone();
        let second_id = jobs[1].id.clone();
        let first_req: Value = serde_json::from_str(&jobs[0].request_json).unwrap();
        let copy = PathBuf::from(first_req["data"]["reference_paths"][0].as_str().unwrap());
        assert!(copy.is_file());

        {
            let db = lock(&state.database).unwrap();
            db.set_job_status(&first_id, "running").unwrap();
            db.finish_job(&first_id, "failed", "", "GPU memory spike")
                .unwrap();
            db.set_job_status(&second_id, "running").unwrap();
            db.finish_job(&second_id, "completed", "/tmp/done.png", "")
                .unwrap();
        }

        // Neither dispatch tidying nor shutdown tidying may delete a visible failed edit's refs.
        tidy_before_dispatch(&state);
        assert!(copy.is_file());
        tidy_after_shutdown(&state);
        assert!(copy.is_file());

        // Clicking Try again on the failed edit queues a new job that passes check_pending_job.
        crate::commands::retry_job_checked(
            &state,
            &first_id,
            Some(crate::commands::RetryJobOptions::default()),
        )
        .unwrap();
        let retried = lock(&state.database)
            .unwrap()
            .next_queued_job()
            .unwrap()
            .expect("retried edit queued");
        assert!(crate::commands::check_pending_job(&state, &retried).is_ok());

        // Finish the retried edit; copy stays while the original failed row is still visible.
        {
            let db = lock(&state.database).unwrap();
            db.set_job_status(&retried.id, "running").unwrap();
            db.finish_job(&retried.id, "completed", "/tmp/retried.png", "")
                .unwrap();
        }
        tidy_before_dispatch(&state);
        assert!(copy.is_file());

        // Hiding the failed result immediately sweeps its reference copy folder.
        crate::commands::hide_result_checked(&state, &first_id).unwrap();
        assert!(!copy.exists());

        // Also verify clear_results_checked sweeps visible failed edit reference copies.
        let reference2 = crate::commands::tests::edit_batches::ready_reference(
            &state,
            directory.path(),
            "ref2.png",
        );
        let mut input2 = crate::commands::tests::edit_batches::edit_input(&["c"]);
        input2.reference_ids = vec![reference2];
        crate::commands::start_edit_checked(&state, input2).unwrap();
        let job_c = lock(&state.database)
            .unwrap()
            .next_queued_job()
            .unwrap()
            .unwrap();
        let req_c: Value = serde_json::from_str(&job_c.request_json).unwrap();
        let copy2 = PathBuf::from(req_c["data"]["reference_paths"][0].as_str().unwrap());
        {
            let db = lock(&state.database).unwrap();
            db.set_job_status(&job_c.id, "running").unwrap();
            db.finish_job(&job_c.id, "failed", "", "GPU memory spike")
                .unwrap();
        }
        tidy_before_dispatch(&state);
        assert!(copy2.is_file());
        crate::commands::clear_results_checked(&state).unwrap();
        assert!(!copy2.exists());
    }

    #[test]
    fn retry_job_on_cpu_clears_automatic_device_resets_speed_mode_and_refreshes_source_identity() {
        let dir = tempfile::tempdir().unwrap();
        let photo = dir.path().join("photo.png");
        let replacement = dir.path().join("photo-replaced.png");
        let out_dir = dir.path().join("out");
        fs::write(&photo, b"original-bytes").unwrap();
        fs::create_dir_all(&out_dir).unwrap();

        let paths = AppPaths::under(&dir.path().join("app"));
        let state = AppState::from_paths(paths).unwrap();
        state.grants.grant_media_file(&photo);
        state.grants.grant_output_folder(&out_dir);
        {
            let mut caps = lock(&state.capabilities).unwrap();
            caps.system_ram_total = 16 << 30;
            caps.devices = vec![
                crate::types::DeviceInfo {
                    id: "mps".into(),
                    device_type: "mps".into(),
                    name: "Apple GPU".into(),
                    ..Default::default()
                },
                crate::types::DeviceInfo {
                    id: "cpu".into(),
                    device_type: "cpu".into(),
                    name: "CPU".into(),
                    ..Default::default()
                },
            ];
        }

        fs::create_dir_all(&state.paths.model_root).unwrap();
        let model = state.paths.model_root.join("span.safetensors");
        fs::write(&model, b"model").unwrap();

        let stale_identity = crate::verified_dir::regular_file_identity(&photo).unwrap();
        // Replace photo via atomic rename so its inode / file identity changes before retry.
        fs::write(&replacement, b"updated-photo-bytes").unwrap();
        fs::remove_file(&photo).unwrap();
        fs::rename(&replacement, &photo).unwrap();
        let fresh_identity = crate::verified_dir::regular_file_identity(&photo).unwrap();
        assert_ne!(stale_identity, fresh_identity);

        let media_id = Uuid::new_v4().to_string();
        let failed_job_id = Uuid::new_v4().to_string();
        let out_file = out_dir.join("photo_upscaled_2x.png");
        let request_json = json!({
            "type": "job_request",
            "data": {
                "job_id": failed_job_id,
                "image_path": photo.to_string_lossy(),
                "expected_source_file_identity": stale_identity,
                "model_path": model,
                "output_path": out_file.to_string_lossy(),
                "output_format": "png",
                "device": "mps",
                "automatic_device": true,
                "speed_mode": "faster",
                "neural_engine": true,
                "output_scale": 2
            }
        })
        .to_string();

        {
            let db = lock(&state.database).unwrap();
            let photo_str = photo.to_str().unwrap();
            db.insert_media(&media_id, photo_str, "photo.png", "image")
                .unwrap();
            db.update_media_probe(
                photo_str, "image", 64, 64, 1, 0.0, 0.0, "preview", "", "", false, "",
            )
            .unwrap();
            db.insert_job(&failed_job_id, &media_id, &request_json)
                .unwrap();
            db.finish_job(&failed_job_id, "failed", "", "GPU lost")
                .unwrap();
        }

        crate::commands::retry_job_on_cpu_checked(&state, &failed_job_id).unwrap();

        let queued = lock(&state.database)
            .unwrap()
            .next_queued_job()
            .unwrap()
            .expect("retried job should be queued");
        assert_eq!(
            crate::commands::queued_source_changed(&queued.request_json),
            None
        );

        let parsed: Value = serde_json::from_str(&queued.request_json).unwrap();
        assert_eq!(parsed["data"]["device"], "cpu");
        assert_eq!(parsed["data"]["automatic_device"], false);
        assert_eq!(parsed["data"]["speed_mode"], "balanced");
        assert_eq!(parsed["data"]["neural_engine"], false);
        assert_eq!(
            parsed["data"]["expected_source_file_identity"],
            serde_json::to_value(fresh_identity).unwrap()
        );
    }
}
