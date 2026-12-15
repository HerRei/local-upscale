//! What a launch with a result file or an output folder asks of the host, for callers that
//! start LocalSR and then wait for it: the Lightroom Classic and Photoshop plugins
//! (`docs/design/adobe-plugins.md`).
//!
//! - `--output-dir` (or `output_dir` in a run file) sends the results of those files to that
//!   folder, but only in the launch's own automatic start, which names the launch
//!   (`LaunchIntent::launch_id`). Any other start of those files, or removing them, forgets
//!   the folder, so a run by hand goes where the user set. The folder is made only when that
//!   start begins, and nothing else may write there (no grant in `GrantRegistry`).
//! - `--result-file` (or `result_file`) names a JSON file that the host keeps up to date
//!   while those files are processed: written at once ("the request arrived"), again when
//!   anything changes, last when every file has ended. The caller reads it to show progress
//!   and to find the results. The host only reads the queue to write it; it starts nothing.

use std::{
    collections::{BTreeMap, HashMap, VecDeque},
    fs::{self, File},
    io::{self, Seek, SeekFrom, Write},
    path::{Path, PathBuf},
    sync::{Arc, Mutex},
    time::{Duration, Instant},
};

use serde::Serialize;

use crate::{
    database::RunJob,
    grants,
    launch::{self, LaunchIntent, LaunchPolicy},
    state::{lock, AppState},
    verified_dir::{FileIdentity, VerifiedDirHandle},
};

/// Photo timings, in nanoseconds on the host's monotonic clock since startup.
#[derive(Default, Serialize)]
struct PhotoStamps {
    select: Option<u64>,
    press: Option<u64>,
    job_call: Option<u64>,
    first_tile: Option<u64>,
    last_tile: Option<u64>,
    preview_ready: Option<u64>,
    rename: Option<u64>,
}

const MAX_TIMING_JOBS: usize = 1024;

pub(crate) struct PhotoTimings {
    origin: Instant,
    selections: BTreeMap<uuid::Uuid, u64>,
    order: VecDeque<uuid::Uuid>,
    jobs: BTreeMap<uuid::Uuid, PhotoStamps>,
    handshake: Option<Instant>,
    engine_offset: Option<i128>,
}

impl Default for PhotoTimings {
    fn default() -> Self {
        Self {
            origin: Instant::now(),
            selections: BTreeMap::new(),
            order: VecDeque::new(),
            jobs: BTreeMap::new(),
            handshake: None,
            engine_offset: None,
        }
    }
}

impl PhotoTimings {
    fn nanos(&self, at: Instant) -> u64 {
        at.saturating_duration_since(self.origin).as_nanos() as u64
    }

    pub(crate) fn select(&mut self, id: &str, at: Instant) {
        if let Ok(id) = uuid::Uuid::parse_str(id) {
            if self.selections.len() == MAX_TIMING_JOBS {
                if let Some(oldest) = self
                    .selections
                    .iter()
                    .min_by_key(|(_, stamp)| *stamp)
                    .map(|(id, _)| *id)
                {
                    self.selections.remove(&oldest);
                }
            }
            self.selections.insert(id, self.nanos(at));
        }
    }

    pub(crate) fn admit_photo(&mut self, id: &str, media_id: &str, press: Instant) {
        let Ok(id) = uuid::Uuid::parse_str(id) else {
            return;
        };
        if self.order.len() == MAX_TIMING_JOBS {
            if let Some(oldest) = self.order.pop_front() {
                self.jobs.remove(&oldest);
            }
        }
        self.order.push_back(id);
        let select = uuid::Uuid::parse_str(media_id)
            .ok()
            .and_then(|id| self.selections.get(&id).copied());
        self.jobs.insert(
            id,
            PhotoStamps {
                select,
                press: Some(self.nanos(press)),
                ..PhotoStamps::default()
            },
        );
    }

    pub(crate) fn call(&mut self, ids: &[String], at: Instant) {
        let time = self.nanos(at);
        for id in ids.iter().filter_map(|id| uuid::Uuid::parse_str(id).ok()) {
            if let Some(job) = self.jobs.get_mut(&id) {
                // A photo retried in a new worker gets the new inference and save stamps.
                *job = PhotoStamps {
                    select: job.select,
                    press: job.press,
                    job_call: Some(time),
                    ..PhotoStamps::default()
                };
            }
        }
    }

    pub(crate) fn begin_handshake(&mut self, at: Instant) {
        self.handshake = Some(at);
        self.engine_offset = None;
    }

    pub(crate) fn finish_handshake(&mut self, at: Instant, data: &serde_json::Value) {
        let Some(begin) = self.handshake.take() else {
            return;
        };
        let Some(rx) = data["timing_clock_received_ns"].as_u64() else {
            return;
        };
        let Some(tx) = data["timing_clock_sent_ns"].as_u64() else {
            return;
        };
        if tx >= rx {
            // Match the midpoints, excluding the time the engine spent preparing its reply.
            let host = i128::from(self.nanos(begin)) + i128::from(self.nanos(at));
            let engine = i128::from(rx) + i128::from(tx);
            self.engine_offset = Some((host - engine) / 2);
        }
    }

    pub(crate) fn worker_event(&mut self, envelope: &crate::types::WorkerEnvelope) {
        let data = &envelope.data;
        let Some(stamp) = self
            .engine_offset
            .zip(data["timing_ns"].as_u64())
            .and_then(|(offset, time)| u64::try_from(offset + i128::from(time)).ok())
        else {
            return;
        };
        let Some(job) = data["job_id"]
            .as_str()
            .and_then(|id| uuid::Uuid::parse_str(id).ok())
            .and_then(|id| self.jobs.get_mut(&id))
        else {
            return;
        };
        if job.job_call.is_none() {
            return;
        }
        match envelope.message_type.as_str() {
            "tile_update" if data["phase"] == "started" => {
                job.first_tile.get_or_insert(stamp);
            }
            "tile_update" if data["phase"] == "completed" => {
                job.last_tile = Some(job.last_tile.map_or(stamp, |previous| previous.max(stamp)));
            }
            "result_picture_ready" => job.preview_ready = Some(stamp),
            "job_completed" => job.rename = Some(stamp),
            _ => {}
        }
    }

    pub(crate) fn diagnostics(&self) -> serde_json::Value {
        serde_json::to_value(&self.jobs).expect("only UUIDs and numeric timestamps")
    }
}

/// The file format version. A caller that does not know the version must not read the file.
const REPORT_VERSION: u32 = 1;

/// How often the queue is read for a report.
const POLL: Duration = Duration::from_secs(1);

/// A report that never finishes (the files were never started) stops being kept after this.
const WATCH_LIMIT: Duration = Duration::from_secs(12 * 60 * 60);

/// A launch's output folder that its own start never used is forgotten after this, so the
/// list cannot grow without end. No other start could use it in the meantime.
const OUTPUT_DIR_LIFETIME: Duration = WATCH_LIMIT;

/// One file of the request, as the caller named it and as the queue knows it.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Source {
    pub given: String,
    /// The path the queue stores (`None`: the file does not exist).
    pub canonical: Option<String>,
    /// Filesystem identity captured at intake so a later symlink retargeting or in-place swap
    /// cannot redirect admission or bypass the launch's output folder.
    pub file_id: Option<FileIdentity>,
}

impl Source {
    pub fn new(given: &str) -> Self {
        // Check volume locality before touching disk; resolve once and capture file identity.
        let path = Path::new(given);
        if !grants::is_local_volume(path) {
            return Self {
                given: given.to_owned(),
                canonical: None,
                file_id: None,
            };
        }
        let resolved = fs::canonicalize(path)
            .ok()
            .filter(|canon| grants::is_local_volume(canon) && canon.is_file());
        let (canonical, file_id) = match resolved {
            Some(canon) => match crate::verified_dir::regular_file_identity(&canon) {
                Ok(id) => (canon.to_str().map(str::to_owned), Some(id)),
                Err(_) => (None, None),
            },
            None => (None, None),
        };
        Self {
            given: given.to_owned(),
            canonical,
            file_id,
        }
    }
}

#[derive(Clone, Debug, PartialEq, Serialize)]
pub struct ReportItem {
    pub source: String,
    /// `waiting` (no job yet), `queued`, `running`, `completed`, `failed`, `cancelled` or
    /// `interrupted`.
    pub status: &'static str,
    pub progress: f64,
    pub output: String,
    /// Lowercase SHA-256 hex digest computed by the worker on the verified published output handle.
    #[serde(default, skip_serializing_if = "String::is_empty")]
    pub output_sha256: String,
    pub error: String,
    /// The job was stopped and `output` holds only what it had finished.
    pub partial: bool,
}

#[derive(Clone, Debug, PartialEq, Serialize)]
pub struct Report {
    pub version: u32,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub session_id: Option<String>,
    /// `waiting` (no file has a job yet), `running`, or `finished` (every file has ended).
    pub state: &'static str,
    pub items: Vec<ReportItem>,
    /// Lowercase hex HMAC-SHA256 keyed by `plugin_token` over the canonical report payload.
    /// Prevents a process that can read and replace the report file from reusing `session_id`
    /// to forge outputs or states.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub auth: Option<String>,
}

fn item_status(status: &str) -> &'static str {
    match status {
        "queued" | "starting" => "queued",
        "running" | "cancelling" => "running",
        "completed" => "completed",
        "failed" => "failed",
        "cancelled" => "cancelled",
        _ => "interrupted",
    }
}

fn has_ended(status: &str) -> bool {
    matches!(status, "completed" | "failed" | "cancelled" | "interrupted")
}

/// The report for `sources` given the newest job of each file in the queue.
#[cfg(test)]
pub fn compose(sources: &[Source], jobs: &HashMap<String, RunJob>) -> Report {
    compose_with_session(sources, jobs, None)
}

fn normalize_progress(value: f64) -> f64 {
    if value.is_finite() {
        (value.clamp(0.0, 100.0) * 100.0).round() / 100.0
    } else {
        0.0
    }
}

fn progress_basis_points(value: f64) -> u32 {
    if value.is_finite() {
        (value.clamp(0.0, 100.0) * 100.0).round() as u32
    } else {
        0
    }
}

/// Canonical length-prefixed payload authenticated by `Report.auth` (shared across Rust,
/// Photoshop JS, and Lightroom Lua).
pub fn canonical_report_payload(report: &Report) -> Vec<u8> {
    use std::fmt::Write as _;
    fn push_field(out: &mut String, text: &str) {
        let _ = write!(out, "{}:{text}", text.len());
    }
    let session_id = report.session_id.as_deref().unwrap_or("");
    let mut out = String::new();
    let _ = writeln!(&mut out, "localsr-report-v1");
    let _ = writeln!(&mut out, "version={}", report.version);
    out.push_str("session_id=");
    push_field(&mut out, session_id);
    out.push('\n');
    out.push_str("state=");
    push_field(&mut out, report.state);
    out.push('\n');
    let _ = writeln!(&mut out, "items={}", report.items.len());
    for item in &report.items {
        push_field(&mut out, &item.source);
        out.push('|');
        push_field(&mut out, item.status);
        out.push('|');
        let _ = write!(&mut out, "{}", progress_basis_points(item.progress));
        out.push('|');
        push_field(&mut out, &item.output);
        out.push('|');
        push_field(&mut out, &item.error);
        out.push('|');
        out.push(if item.partial { '1' } else { '0' });
        out.push('|');
        push_field(&mut out, &item.output_sha256);
        out.push('\n');
    }
    out.into_bytes()
}

/// The report for `sources` carrying an optional per-session nonce and optional HMAC-SHA256
/// authentication keyed by `plugin_token` so Adobe plugins reject forged/substituted reports.
pub fn compose_signed(
    sources: &[Source],
    jobs: &HashMap<String, RunJob>,
    session_id: Option<String>,
    token: Option<&crate::plugin_token::PluginToken>,
) -> Report {
    let items: Vec<ReportItem> = sources
        .iter()
        .map(|source| {
            let Some(canonical) = &source.canonical else {
                return ReportItem {
                    source: source.given.clone(),
                    status: "failed",
                    progress: 0.0,
                    output: String::new(),
                    output_sha256: String::new(),
                    error: "The file was not found.".into(),
                    partial: false,
                };
            };
            match jobs.get(canonical) {
                None => ReportItem {
                    source: source.given.clone(),
                    status: "waiting",
                    progress: 0.0,
                    output: String::new(),
                    output_sha256: String::new(),
                    error: String::new(),
                    partial: false,
                },
                Some(job) => ReportItem {
                    source: source.given.clone(),
                    status: item_status(&job.status),
                    progress: normalize_progress(job.progress),
                    output: if job.status == "completed" {
                        job.output_path.clone()
                    } else {
                        String::new()
                    },
                    output_sha256: if job.status == "completed" {
                        job.output_sha256.clone()
                    } else {
                        String::new()
                    },
                    error: job.error.clone(),
                    partial: job.partial,
                },
            }
        })
        .collect();
    let all_ended = items.iter().all(|item| has_ended(item.status));
    let any_started = items.iter().any(|item| item.status != "waiting");
    let mut report = Report {
        version: REPORT_VERSION,
        session_id,
        state: if all_ended {
            "finished"
        } else if any_started {
            "running"
        } else {
            "waiting"
        },
        items,
        auth: None,
    };
    if let (Some(token), Some(_)) = (token, report.session_id.as_ref()) {
        let payload = canonical_report_payload(&report);
        report.auth = Some(token.sign_hmac_sha256_hex(&payload));
    }
    report
}

/// The report for `sources` carrying an optional per-session nonce (unsigned helper for tests).
#[cfg(test)]
pub fn compose_with_session(
    sources: &[Source],
    jobs: &HashMap<String, RunJob>,
    session_id: Option<String>,
) -> Report {
    compose_signed(sources, jobs, session_id, None)
}

/// Stateful per-launch report writer anchored to a verified non-symlink parent directory handle.
/// The first publish exclusively creates the report file and retains its open file descriptor;
/// every subsequent update verifies that the directory entry still points to our exact
/// `owned_identity` (`nlink == 1`) and writes strictly through the retained file handle — so it
/// can never overwrite a substituted file or symlink even under a concurrent rename race.
pub struct ReportWriter {
    parent: VerifiedDirHandle,
    file_name: String,
    owned_file: Option<File>,
    owned_identity: Option<FileIdentity>,
}

impl ReportWriter {
    /// Validate that `path` has the required suffix and that its existing parent directory matches
    /// either `base` or `policy.temp` by real non-symlink directory identity (no temp-dir symlink
    /// traversal, no case-folded Windows sibling aliasing).
    pub fn open_for_launch(
        path: &Path,
        base: Option<&Path>,
        policy: &LaunchPolicy,
    ) -> io::Result<Self> {
        let path_text = path
            .to_str()
            .ok_or_else(|| io::Error::new(io::ErrorKind::InvalidInput, "invalid UTF-8 path"))?;
        if launch::has_parent_traversal(path_text) || !launch::plain_path(path_text) {
            return Err(io::Error::new(
                io::ErrorKind::InvalidInput,
                "invalid result file path",
            ));
        }
        let file_name = path
            .file_name()
            .and_then(|n| n.to_str())
            .filter(|n| {
                n.len() > launch::RESULT_FILE_SUFFIX.len()
                    && n.to_ascii_lowercase().ends_with(launch::RESULT_FILE_SUFFIX)
            })
            .ok_or_else(|| io::Error::new(io::ErrorKind::InvalidInput, "invalid result file name"))?
            .to_owned();
        let parent_path = path
            .parent()
            .ok_or_else(|| io::Error::new(io::ErrorKind::InvalidInput, "no parent folder"))?;
        let parent =
            launch::verify_result_parent_dir(parent_path, base, policy).ok_or_else(|| {
                io::Error::new(
                    io::ErrorKind::PermissionDenied,
                    "result file parent directory failed identity verification",
                )
            })?;
        Ok(Self {
            parent,
            file_name,
            owned_file: None,
            owned_identity: None,
        })
    }

    #[cfg(test)]
    pub fn open_unchecked_dir(path: &Path) -> io::Result<Self> {
        let file_name = path
            .file_name()
            .and_then(|n| n.to_str())
            .ok_or_else(|| io::Error::new(io::ErrorKind::InvalidInput, "no file name"))?
            .to_owned();
        let parent_path = path
            .parent()
            .ok_or_else(|| io::Error::new(io::ErrorKind::InvalidInput, "no parent folder"))?;
        let parent = VerifiedDirHandle::open_existing(parent_path)?;
        Ok(Self {
            parent,
            file_name,
            owned_file: None,
            owned_identity: None,
        })
    }

    /// Write `report`: exclusively creates the file on the first write (refusing any existing
    /// file), and on subsequent writes updates strictly through our retained open file handle
    /// after verifying the live directory entry still resolves to `owned_identity` (`nlink == 1`).
    pub fn write(&mut self, report: &Report) -> io::Result<()> {
        let bytes = serde_json::to_vec_pretty(report)?;
        match (&mut self.owned_file, self.owned_identity) {
            (None, None) => {
                let (mut file, id) = self.parent.create_new_rw_file(&self.file_name)?;
                let written = file
                    .write_all(&bytes)
                    .and_then(|()| file.sync_all())
                    .and_then(|()| crate::verified_dir::verify_open_file_single_link(&file));
                if let Err(error) = written {
                    let _ = self.parent.delete_open_file(&self.file_name, file, id);
                    return Err(error);
                }
                self.owned_file = Some(file);
                self.owned_identity = Some(id);
                Ok(())
            }
            (Some(file), Some(expected_id)) => {
                self.parent
                    .verify_child_regular_file(&self.file_name, expected_id)?;
                crate::verified_dir::verify_open_file_single_link(file)?;
                file.seek(SeekFrom::Start(0))?;
                file.write_all(&bytes)?;
                file.set_len(bytes.len() as u64)?;
                file.sync_all()?;
                Ok(())
            }
            _ => Err(io::Error::other("inconsistent report writer state")),
        }
    }
}

/// Write a fresh `report` exclusively (refusing any pre-existing target file or symlinked
/// parent directory).
#[cfg(test)]
pub fn write_report(path: &Path, report: &Report) -> io::Result<()> {
    let mut writer = ReportWriter::open_unchecked_dir(path)?;
    writer.write(report)
}

/// Output folder vetted at launch intake, pinned to its exact directory identity (when it already
/// exists at intake) and its deepest existing non-symlink ancestor identity (so an ordinary
/// directory replacement between intake and Start is detected and refused).
#[derive(Clone, Debug)]
pub struct ApprovedFolder {
    pub path: PathBuf,
    pub intake_identity: Option<FileIdentity>,
    pub ancestor_path: PathBuf,
    pub ancestor_identity: FileIdentity,
    pub missing_components: Vec<std::ffi::OsString>,
}

impl ApprovedFolder {
    pub fn capture_from_path(resolved: PathBuf) -> Option<Self> {
        let (ancestor, missing_components) =
            VerifiedDirHandle::deepest_existing_ancestor(&resolved).ok()?;
        let intake_identity = missing_components.is_empty().then_some(ancestor.identity());
        Some(Self {
            path: resolved,
            intake_identity,
            ancestor_path: ancestor.path().to_path_buf(),
            ancestor_identity: ancestor.identity(),
            missing_components,
        })
    }

    /// Re-verify the pinned deepest ancestor and create or open any missing suffix strictly
    /// relative to that pinned ancestor handle (never re-walking from the filesystem root),
    /// then verify the intake directory identity when it already existed at intake.
    pub fn open_verified(&self) -> Result<VerifiedDirHandle, String> {
        let live_ancestor = VerifiedDirHandle::open_existing(&self.ancestor_path).map_err(|_| {
            format!(
                "The parent of output folder {} is no longer a plain local folder. Start the photos again from the plugin.",
                self.path.display()
            )
        })?;
        if live_ancestor.identity() != self.ancestor_identity {
            return Err(format!(
                "The output folder {} changed after this plugin launch was accepted. Start the photos again from the plugin.",
                self.path.display()
            ));
        }
        let handle = live_ancestor
            .into_descendants(&self.missing_components, 0o755)
            .map_err(|_| {
                format!(
                    "The output folder {} that the plugin asked for is no longer a plain local folder. Start the photos again from the plugin.",
                    self.path.display()
                )
            })?;
        if let Some(expected_intake_id) = self.intake_identity {
            if handle.identity() != expected_intake_id {
                return Err(format!(
                    "The output folder {} was replaced after this plugin launch was accepted. Start the photos again from the plugin.",
                    self.path.display()
                ));
            }
        }
        Ok(handle)
    }
}

/// Approved per-media launch binding returned by `RunOutputs::validate_for_media`.
#[derive(Clone, Debug)]
pub struct ApprovedLaunchBinding {
    pub folder: Option<ApprovedFolder>,
    pub source_file_id: Option<FileIdentity>,
}

#[derive(Clone, Debug)]
struct ApprovedSource {
    canonical: String,
    file_id: Option<FileIdentity>,
    folder: Option<ApprovedFolder>,
}

struct LaunchOutputPlan {
    requires_explicit_folder: bool,
    by_canonical: HashMap<String, ApprovedSource>,
    bound_by_media_id: HashMap<String, ApprovedSource>,
    at: Instant,
}

/// The output folders and approved sources that launches asked for, bound to each launch and
/// (once imported) directly to each admitted media ID so a source swap or expired/missing plan
/// cannot redirect or fall back to the user's saved destination.
#[derive(Default)]
pub struct RunOutputs(Mutex<HashMap<String, LaunchOutputPlan>>);

impl RunOutputs {
    fn register_launch(
        &self,
        launch_id: &str,
        requires_explicit_folder: bool,
        sources: &[Source],
        folders_by_given: &HashMap<String, ApprovedFolder>,
        default_folder: Option<&ApprovedFolder>,
    ) {
        if let Ok(mut map) = self.0.lock() {
            map.retain(|_, plan| plan.at.elapsed() < OUTPUT_DIR_LIFETIME);
            let mut by_canonical = HashMap::new();
            for source in sources {
                let Some(canonical) = &source.canonical else {
                    continue;
                };
                let folder = folders_by_given
                    .get(&source.given)
                    .or(default_folder)
                    .cloned();
                by_canonical.insert(
                    canonical.clone(),
                    ApprovedSource {
                        canonical: canonical.clone(),
                        file_id: source.file_id,
                        folder,
                    },
                );
            }
            map.insert(
                launch_id.to_owned(),
                LaunchOutputPlan {
                    requires_explicit_folder,
                    by_canonical,
                    bound_by_media_id: HashMap::new(),
                    at: Instant::now(),
                },
            );
        }
    }

    #[cfg(test)]
    fn register(&self, launch_id: &str, source: &Source, folder: &Path) {
        let Some(canonical) = &source.canonical else {
            return;
        };
        let approved = ApprovedFolder::capture_from_path(folder.to_path_buf())
            .expect("test launch folder must have an existing local ancestor");
        if let Ok(mut map) = self.0.lock() {
            map.retain(|_, plan| plan.at.elapsed() < OUTPUT_DIR_LIFETIME);
            let plan = map
                .entry(launch_id.to_owned())
                .or_insert_with(|| LaunchOutputPlan {
                    requires_explicit_folder: true,
                    by_canonical: HashMap::new(),
                    bound_by_media_id: HashMap::new(),
                    at: Instant::now(),
                });
            plan.requires_explicit_folder = true;
            plan.by_canonical.insert(
                canonical.clone(),
                ApprovedSource {
                    canonical: canonical.clone(),
                    file_id: source.file_id,
                    folder: Some(approved),
                },
            );
        }
    }

    #[cfg(test)]
    pub fn register_for_test(&self, launch_id: &str, source: &Source, folder: &Path) {
        self.register(launch_id, source, folder);
    }

    /// Look up the pre-resolved approved source (`canonical`, `file_id`) for `launch_id` without
    /// re-resolving any symlink supplied by the request.
    pub fn approved_source(
        &self,
        launch_id: &str,
        canonical_path: &str,
    ) -> Option<(String, Option<FileIdentity>)> {
        let map = self.0.lock().ok()?;
        let plan = map.get(launch_id)?;
        if plan.at.elapsed() >= OUTPUT_DIR_LIFETIME {
            return None;
        }
        plan.by_canonical
            .get(canonical_path)
            .map(|s| (s.canonical.clone(), s.file_id))
    }

    /// Bind an admitted `media_id` directly to the launch's approved source and output folder.
    pub fn bind_media(&self, launch_id: &str, media_id: &str, canonical_path: &str) {
        if let Ok(mut map) = self.0.lock() {
            if let Some(plan) = map.get_mut(launch_id) {
                if let Some(approved) = plan.by_canonical.get(canonical_path).cloned() {
                    plan.bound_by_media_id.insert(media_id.to_owned(), approved);
                }
            }
        }
    }

    /// Validate (without consuming) the launch output folders and source identities for a batch
    /// of `(media_id, media_path)` items under `launch_ids`.
    ///
    /// - A manual start (`launch_ids.is_empty()`) returns an empty map; call `consume_for_media`
    ///   after job admission succeeds to drop any pending launch plans for those files.
    /// - A plugin/launch start (`!launch_ids.is_empty()`) requires EVERY named `launch_id` to
    ///   still exist and be unexpired, requires EVERY `(media_id, path)` item to match an active
    ///   plan (never falling back to the user's saved output folder when a plan expired, was
    ///   removed, or was already used), and verifies live source `FileIdentity` on disk.
    pub fn validate_for_media(
        &self,
        launch_ids: &[String],
        media: &[(String, String)],
    ) -> Result<HashMap<String, ApprovedLaunchBinding>, String> {
        if launch_ids.is_empty() {
            return Ok(HashMap::new());
        }
        let Ok(map) = self.0.lock() else {
            return Err("Could not inspect active plugin launch plans.".into());
        };
        for lid in launch_ids {
            let Some(plan) = map.get(lid) else {
                return Err(
                    "The output folder plan for this plugin launch is no longer active; start it again from the plugin."
                        .into(),
                );
            };
            if plan.at.elapsed() >= OUTPUT_DIR_LIFETIME {
                return Err(
                    "The output folder requested by this plugin launch has expired; start it again from the plugin."
                        .into(),
                );
            }
        }
        let mut matched_counts: HashMap<&str, usize> = HashMap::new();
        let mut validated: HashMap<String, ApprovedLaunchBinding> = HashMap::new();
        for (media_id, path) in media {
            let mut matched: Option<(&str, &ApprovedSource, bool)> = None;
            for lid in launch_ids {
                let Some(plan) = map.get(lid) else {
                    continue;
                };
                if let Some(bound) = plan.bound_by_media_id.get(media_id) {
                    matched = Some((lid.as_str(), bound, plan.requires_explicit_folder));
                    break;
                }
                if let Some(by_path) = plan.by_canonical.get(path) {
                    matched = Some((lid.as_str(), by_path, plan.requires_explicit_folder));
                    break;
                }
            }
            let Some((lid, approved, requires_explicit)) = matched else {
                return Err(
                    "The output folder requested by this plugin launch is no longer bound to the selected photo; start it again from the plugin."
                        .into(),
                );
            };
            *matched_counts.entry(lid).or_insert(0) += 1;
            if approved.canonical != *path {
                return Err(
                    "The selected photo no longer matches the file approved for this plugin launch."
                        .into(),
                );
            }
            if let Some(expected_id) = approved.file_id {
                let live_id =
                    crate::verified_dir::regular_file_identity(Path::new(path)).map_err(|_| {
                        "The photo approved for this plugin launch is no longer a plain local file."
                            .to_owned()
                    })?;
                if live_id != expected_id {
                    return Err(
                        "The photo was replaced after this plugin launch was accepted; start it again from the plugin."
                            .into(),
                    );
                }
            }
            if requires_explicit && approved.folder.is_none() {
                return Err(
                    "The output folder requested by this plugin launch is missing for one of the photos."
                        .into(),
                );
            }
            validated.insert(
                media_id.clone(),
                ApprovedLaunchBinding {
                    folder: approved.folder.clone(),
                    source_file_id: approved.file_id,
                },
            );
        }
        for lid in launch_ids {
            if matched_counts.get(lid.as_str()).copied().unwrap_or(0) == 0 {
                return Err(
                    "The output folder requested by this plugin launch is no longer bound to the selected photo; start it again from the plugin."
                        .into(),
                );
            }
        }
        Ok(validated)
    }

    /// Consume launch plan entries ONLY after jobs have been admitted into the queue (or drop
    /// waiting launch folders on a manual start so later launches never reuse them).
    pub fn consume_for_media(&self, launch_ids: &[String], media: &[(String, String)]) {
        let Ok(mut map) = self.0.lock() else {
            return;
        };
        if launch_ids.is_empty() {
            for (media_id, path) in media {
                for plan in map.values_mut() {
                    plan.bound_by_media_id.remove(media_id);
                    plan.by_canonical.remove(path);
                }
            }
            map.retain(|_, plan| {
                !plan.bound_by_media_id.is_empty() || !plan.by_canonical.is_empty()
            });
            return;
        }
        for (media_id, path) in media {
            for lid in launch_ids {
                if let Some(plan) = map.get_mut(lid) {
                    if let Some(bound) = plan.bound_by_media_id.remove(media_id) {
                        plan.by_canonical.remove(&bound.canonical);
                        break;
                    }
                    if plan.by_canonical.remove(path).is_some() {
                        break;
                    }
                }
            }
        }
        for lid in launch_ids {
            if let Some(plan) = map.get(lid) {
                if plan.bound_by_media_id.is_empty() && plan.by_canonical.is_empty() {
                    map.remove(lid);
                }
            }
        }
    }

    /// The folders for the start of `paths` that names `launch_ids`, by path; each is used
    /// once. Retained for unit tests operating directly on paths.
    #[cfg(test)]
    pub fn take(&self, launch_ids: &[String], paths: &[String]) -> HashMap<String, PathBuf> {
        let Ok(mut map) = self.0.lock() else {
            return HashMap::new();
        };
        let mut taken = HashMap::new();
        for path in paths {
            if launch_ids.is_empty() {
                for plan in map.values_mut() {
                    plan.by_canonical.remove(path);
                    plan.bound_by_media_id
                        .retain(|_, item| item.canonical != *path);
                }
                continue;
            }
            for launch_id in launch_ids {
                if let Some(plan) = map.get_mut(launch_id) {
                    if plan.at.elapsed() < OUTPUT_DIR_LIFETIME {
                        if let Some(asked) = plan.by_canonical.remove(path) {
                            if let Some(folder) = asked.folder {
                                taken.entry(path.clone()).or_insert(folder.path);
                            }
                        }
                    }
                }
            }
        }
        taken
    }

    /// A file left the media list: its folders are no longer asked for.
    pub fn forget(&self, path: &str) {
        if let Ok(mut map) = self.0.lock() {
            for plan in map.values_mut() {
                plan.by_canonical.remove(path);
                plan.bound_by_media_id
                    .retain(|_, item| item.canonical != *path);
            }
            map.retain(|_, plan| {
                !plan.bound_by_media_id.is_empty() || !plan.by_canonical.is_empty()
            });
        }
    }

    pub fn clear(&self) {
        if let Ok(mut map) = self.0.lock() {
            map.clear();
        }
    }
}

/// An output folder a launch asked for, checked by its text (`launch::usable_output_folder`),
/// verified with every link resolved, and pinned to its live directory/ancestor `FileIdentity`
/// RIGHT AT INTAKE so an ordinary directory replacement between intake and Start is refused.
pub fn vetted_output_folder(folder: &str, policy: &LaunchPolicy) -> Option<ApprovedFolder> {
    let path = Path::new(folder);
    if launch::has_parent_traversal(folder)
        || !launch::usable_output_folder(path, policy)
        || !grants::is_local_volume(path)
    {
        return None;
    }
    let resolved = grants::resolve_path(path).ok()?;
    if !grants::is_local_volume(&resolved) || !launch::usable_output_folder(&resolved, policy) {
        return None;
    }
    ApprovedFolder::capture_from_path(resolved)
}

/// Act on the report and the output folders of a launch: remember the approved sources & folders
/// for the launch's own automatic start (which `intent.launch_id` then names), and keep the
/// result file up to date through a verified non-symlink parent handle.
pub fn handle_launch(state: &Arc<AppState>, intent: &mut LaunchIntent, policy: &LaunchPolicy) {
    if intent.untrusted_run_file {
        return;
    }
    let wants_folders =
        intent.auto_start && (intent.output_dir.is_some() || !intent.output_dirs.is_empty());
    if intent.result_file.is_none() && !wants_folders {
        // Folder mode can keep coalescing plain native auto-starts as before. In
        // the other modes a named launch must be distinguishable from a manual
        // press so its files use the saved folder without a picker.
        let needs_destination_binding = intent.auto_start
            && !intent.files.is_empty()
            && state.settings.lock().is_ok_and(|settings| {
                settings.output_location.unwrap_or_default() != crate::types::OutputLocation::Folder
            });
        if !needs_destination_binding {
            return;
        }
    }
    // Every folder is checked again with its links resolved and pinned by directory identity;
    // one that fails refuses the request (a request file's results must not go elsewhere).
    let mut vetted: HashMap<String, ApprovedFolder> = HashMap::new();
    if wants_folders {
        for folder in intent.output_dirs.values().chain(intent.output_dir.iter()) {
            match vetted_output_folder(folder, policy) {
                Some(resolved) => {
                    vetted.insert(folder.clone(), resolved);
                }
                None if intent.from_request_file => {
                    *intent = LaunchIntent::refusal(launch::refused_folder(folder));
                    return;
                }
                None => {}
            }
        }
    }
    let native_without_output =
        !intent.from_request_file && !wants_folders && intent.result_file.is_none();
    let sources: Vec<Source> = intent
        .files
        .iter()
        .map(|file| {
            let mut source = Source::new(file);
            if native_without_output && source.canonical.is_none() {
                // A plain Open With already granted this input, possibly on a share.
                // Its launch can use the stored folder without a plugin's local-folder privilege.
                source.canonical = state
                    .grants
                    .check_media_input(Path::new(file))
                    .ok()
                    .filter(|path| path.is_file())
                    .and_then(|path| path.into_os_string().into_string().ok());
            }
            source
        })
        .collect();
    // Validate and exclusively publish the initial report BEFORE registering output folders or
    // arming auto-start, so a symlinked temp parent or pre-existing file at `result_file` is
    // refused cleanly without overwriting anything or starting orphaned jobs.
    let report_auth_token = if intent.from_request_file && intent.session_id.is_some() {
        policy.token.clone()
    } else {
        None
    };
    let mut initial_report_writer: Option<(ReportWriter, Report)> = None;
    if let Some(result_file) = &intent.result_file {
        let base_path = intent.result_file_base.as_deref().map(PathBuf::from);
        match ReportWriter::open_for_launch(Path::new(result_file), base_path.as_deref(), policy) {
            Ok(mut writer) => {
                let initial = compose_signed(
                    &sources,
                    &HashMap::new(),
                    intent.session_id.clone(),
                    report_auth_token.as_ref(),
                );
                match writer.write(&initial) {
                    Ok(()) => initial_report_writer = Some((writer, initial)),
                    Err(error) => {
                        eprintln!("LocalSR refused result file {result_file}: {error}");
                        if intent.from_request_file {
                            *intent = LaunchIntent::refusal(format!(
                                "LocalSR refused to write the report file \"{result_file}\"."
                            ));
                            return;
                        }
                    }
                }
            }
            Err(error) => {
                eprintln!("LocalSR refused result file {result_file}: {error}");
                if intent.from_request_file {
                    *intent = LaunchIntent::refusal(format!(
                        "LocalSR refused to write the report file \"{result_file}\"."
                    ));
                    return;
                }
            }
        }
    }
    // Freeze the approved canonical paths into `intent.files` for request files so subsequent
    // import (`add_request_media`) never re-resolves an attacker-retargetable symlink.
    if intent.from_request_file {
        intent.files = sources
            .iter()
            .filter_map(|source| source.canonical.clone())
            .collect();
    }
    // The launch's own start names it; its report covers only the jobs that start admitted.
    let launch_id = uuid::Uuid::new_v4().to_string();
    if wants_folders || intent.auto_start {
        let mut folders_by_given = HashMap::new();
        for (given, raw_folder) in &intent.output_dirs {
            if let Some(resolved) = vetted.get(raw_folder) {
                folders_by_given.insert(given.clone(), resolved.clone());
            }
        }
        let default_folder = intent
            .output_dir
            .as_ref()
            .and_then(|folder| vetted.get(folder));
        let requires_explicit =
            wants_folders && (!folders_by_given.is_empty() || default_folder.is_some());
        state.run_outputs.register_launch(
            &launch_id,
            requires_explicit,
            &sources,
            &folders_by_given,
            default_folder,
        );
    }
    if intent.auto_start {
        intent.launch_id = Some(launch_id.clone());
    }
    if let (Some(result_file), Some((writer, initial))) =
        (&intent.result_file, initial_report_writer)
    {
        if initial.state == "finished" {
            return;
        }
        let request = ReportRequest {
            result_file: PathBuf::from(result_file),
            sources,
            launch_id,
            session_id: intent.session_id.clone(),
            auth_token: report_auth_token,
        };
        let state = state.clone();
        let spawned = std::thread::Builder::new()
            .name("localsr-result-file".into())
            .spawn(move || keep_report(&state, &request, writer, Some(initial)));
        if let Err(error) = spawned {
            eprintln!("LocalSR could not start the result file writer: {error}");
        }
    }
}

struct ReportRequest {
    result_file: PathBuf,
    sources: Vec<Source>,
    launch_id: String,
    session_id: Option<String>,
    auth_token: Option<crate::plugin_token::PluginToken>,
}

/// The jobs each launch's own start admitted, by launch and the canonical path of each file.
/// A launch's report covers these and nothing else (not a later job for the same photo).
#[derive(Default)]
pub struct RunJobs(Mutex<HashMap<String, LaunchJobs>>);

/// The jobs of one launch, by path, and when its start admitted them.
type LaunchJobs = (HashMap<String, String>, Instant);

impl RunJobs {
    /// The start that names `launch_ids` admitted `admitted` (path, job id).
    pub fn record(&self, launch_ids: &[String], admitted: &[(String, String)]) {
        if let Ok(mut map) = self.0.lock() {
            map.retain(|_, (_, at)| at.elapsed() < WATCH_LIMIT);
            for launch_id in launch_ids {
                let (jobs, _) = map
                    .entry(launch_id.clone())
                    .or_insert_with(|| (HashMap::new(), Instant::now()));
                jobs.extend(admitted.iter().cloned());
            }
        }
    }

    /// The jobs of `launch_id`, by path.
    pub fn of(&self, launch_id: &str) -> HashMap<String, String> {
        self.0
            .lock()
            .ok()
            .and_then(|map| map.get(launch_id).map(|(jobs, _)| jobs.clone()))
            .unwrap_or_default()
    }
}

/// The newest state of the jobs `launch_id` admitted, by path.
fn launch_jobs(
    state: &AppState,
    launch_id: &str,
) -> crate::error::AppResult<HashMap<String, RunJob>> {
    let ids = state.run_jobs.of(launch_id);
    let jobs = lock(&state.database)?.jobs_by_id(&ids.values().cloned().collect::<Vec<_>>())?;
    Ok(ids
        .into_iter()
        .filter_map(|(path, id)| jobs.get(&id).map(|job| (path, job.clone())))
        .collect())
}

fn keep_report(
    state: &AppState,
    request: &ReportRequest,
    mut writer: ReportWriter,
    mut last: Option<Report>,
) {
    let started = Instant::now();
    loop {
        let jobs = launch_jobs(state, &request.launch_id);
        if let Ok(jobs) = jobs {
            let report = compose_signed(
                &request.sources,
                &jobs,
                request.session_id.clone(),
                request.auth_token.as_ref(),
            );
            if last.as_ref() != Some(&report) {
                if let Err(error) = writer.write(&report) {
                    eprintln!(
                        "LocalSR could not write {}: {error}",
                        request.result_file.display()
                    );
                    return;
                }
                last = Some(report);
            }
            if last
                .as_ref()
                .is_some_and(|report| report.state == "finished")
            {
                return;
            }
        }
        if started.elapsed() >= WATCH_LIMIT {
            return;
        }
        std::thread::sleep(POLL);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn source(given: &str, canonical: Option<&str>) -> Source {
        Source {
            given: given.into(),
            canonical: canonical.map(str::to_owned),
            file_id: None,
        }
    }

    fn job(status: &str, output: &str) -> RunJob {
        RunJob {
            status: status.into(),
            progress: if status == "completed" { 100.0 } else { 40.0 },
            output_path: output.into(),
            output_sha256: String::new(),
            error: String::new(),
            partial: false,
        }
    }

    #[test]
    fn a_request_without_jobs_waits_and_keeps_the_names_the_caller_gave() {
        let sources = [source("/tmp/a.tif", Some("/private/tmp/a.tif"))];
        let report = compose(&sources, &HashMap::new());
        assert_eq!(report.state, "waiting");
        assert_eq!(report.items[0].source, "/tmp/a.tif");
        assert_eq!(report.items[0].status, "waiting");
    }

    #[test]
    fn jobs_are_found_by_the_queue_path_and_report_their_stage() {
        let sources = [
            source("/tmp/a.tif", Some("/private/tmp/a.tif")),
            source("/tmp/b.tif", Some("/private/tmp/b.tif")),
            source("/tmp/c.tif", Some("/private/tmp/c.tif")),
        ];
        let jobs = HashMap::from([
            (
                "/private/tmp/a.tif".to_owned(),
                job("completed", "/o/a_upscaled_4x.png"),
            ),
            ("/private/tmp/b.tif".to_owned(), job("starting", "")),
        ]);
        let report = compose(&sources, &jobs);
        assert_eq!(report.state, "running");
        let statuses: Vec<_> = report.items.iter().map(|item| item.status).collect();
        assert_eq!(statuses, ["completed", "queued", "waiting"]);
        assert_eq!(report.items[0].output, "/o/a_upscaled_4x.png");
        assert_eq!(report.items[1].output, "");
    }

    #[test]
    fn the_report_is_finished_when_every_file_has_ended_however_it_ended() {
        let sources = [
            source("/a", Some("/a")),
            source("/b", Some("/b")),
            source("/c", Some("/c")),
            source("/d", None),
        ];
        let mut failed = job("failed", "");
        failed.error = "Out of memory".into();
        let jobs = HashMap::from([
            ("/a".to_owned(), job("completed", "/o/a.png")),
            ("/b".to_owned(), failed),
            ("/c".to_owned(), job("cancelled", "")),
        ]);
        let report = compose(&sources, &jobs);
        assert_eq!(report.state, "finished");
        assert_eq!(report.items[1].error, "Out of memory");
        assert_eq!(report.items[3].status, "failed");
        assert_eq!(report.items[3].error, "The file was not found.");
    }

    #[test]
    fn a_stopped_job_that_kept_its_finished_part_is_marked_partial() {
        let mut stopped = job("completed", "/o/a_partial.png");
        stopped.partial = true;
        let report = compose(
            &[source("/a", Some("/a"))],
            &HashMap::from([("/a".to_owned(), stopped)]),
        );
        assert!(report.items[0].partial);
        assert_eq!(report.items[0].output, "/o/a_partial.png");
    }

    #[test]
    fn a_failed_job_never_reports_an_output() {
        let mut failed = job("failed", "/o/maybe.png");
        failed.error = "x".into();
        let report = compose(
            &[source("/a", Some("/a"))],
            &HashMap::from([("/a".to_owned(), failed)]),
        );
        assert_eq!(report.items[0].output, "");
    }

    #[test]
    fn an_empty_request_is_finished_at_once() {
        assert_eq!(compose(&[], &HashMap::new()).state, "finished");
    }

    #[test]
    fn the_report_serializes_to_the_documented_shape() {
        let report = compose(
            &[source("/a", Some("/a"))],
            &HashMap::from([("/a".to_owned(), job("running", ""))]),
        );
        let value = serde_json::to_value(&report).unwrap();
        assert_eq!(value["version"], 1);
        assert_eq!(value["state"], "running");
        assert_eq!(
            value["items"][0],
            serde_json::json!({
                "source": "/a", "status": "running", "progress": 40.0,
                "output": "", "error": "", "partial": false
            })
        );
    }

    /// The example the plugins' tests also read (`integrations/contract`).
    #[test]
    fn the_example_result_file_of_the_plugins_is_what_the_host_writes() {
        let sources = [
            source("/Users/me/Pictures/2026/IMG_0001.tif", Some("/q/1")),
            source("/tmp/LocalSR-1/IMG_0002.tif", Some("/q/2")),
        ];
        let mut failed = job("failed", "");
        failed.error = "Out of memory".into();
        let jobs = HashMap::from([
            (
                "/q/1".to_owned(),
                job(
                    "completed",
                    "/Users/me/Pictures/LocalSR Results/IMG_0001_upscaled_4x.png",
                ),
            ),
            ("/q/2".to_owned(), failed),
        ]);
        let written = serde_json::to_value(compose(&sources, &jobs)).unwrap();
        let example = fs::read(
            Path::new(env!("CARGO_MANIFEST_DIR"))
                .join("../../integrations/contract/example-finished.localsr-result.json"),
        )
        .unwrap();
        assert_eq!(
            written,
            serde_json::from_slice::<serde_json::Value>(&example).unwrap()
        );
    }

    #[test]
    fn the_report_is_replaced_whole_and_leaves_no_temporary_file() {
        let folder = tempfile::tempdir().unwrap();
        let path = folder.path().join("r.localsr-result.json");
        let waiting = compose(&[source("/a", Some("/a"))], &HashMap::new());
        let mut writer = ReportWriter::open_unchecked_dir(&path).unwrap();
        writer.write(&waiting).unwrap();
        let first: serde_json::Value = serde_json::from_slice(&fs::read(&path).unwrap()).unwrap();
        assert_eq!(first["state"], "waiting");
        // A second independent writer MUST refuse to overwrite the existing report file.
        assert!(write_report(&path, &waiting).is_err());
        let done = compose(
            &[source("/a", Some("/a"))],
            &HashMap::from([("/a".to_owned(), job("completed", "/o/a.png"))]),
        );
        writer.write(&done).unwrap();
        let second: serde_json::Value = serde_json::from_slice(&fs::read(&path).unwrap()).unwrap();
        assert_eq!(second["state"], "finished");
        let names: Vec<_> = fs::read_dir(folder.path())
            .unwrap()
            .map(|entry| entry.unwrap().file_name())
            .collect();
        assert_eq!(names, ["r.localsr-result.json"]);
    }

    #[test]
    fn a_report_that_cannot_be_written_is_an_error_not_a_panic() {
        let folder = tempfile::tempdir().unwrap();
        let path = folder.path().join("missing").join("r.localsr-result.json");
        assert!(write_report(&path, &compose(&[], &HashMap::new())).is_err());
    }

    #[test]
    fn a_source_that_exists_gets_its_queue_path_and_one_that_does_not_gets_none() {
        let folder = tempfile::tempdir().unwrap();
        let file = folder.path().join("a.tif");
        fs::write(&file, b"x").unwrap();
        let known = Source::new(&file.to_string_lossy());
        assert_eq!(
            known.canonical.as_deref(),
            Some(fs::canonicalize(&file).unwrap().to_string_lossy().as_ref())
        );
        assert_eq!(known.given, file.to_string_lossy());
        // A folder is not a file to report on.
        assert_eq!(
            Source::new(&folder.path().to_string_lossy()).canonical,
            None
        );
        assert_eq!(Source::new("/definitely/not/here.tif").canonical, None);
    }

    #[test]
    fn an_output_folder_is_used_only_by_the_start_of_its_own_launch_and_only_once() {
        let root = tempfile::tempdir().unwrap();
        let results = root.path().join("results");
        let other = root.path().join("other");
        let third = root.path().join("third");
        let outputs = RunOutputs::default();
        outputs.register("L1", &source("a", Some("/a")), &results);
        outputs.register("L1", &source("b", Some("/b")), &other);
        outputs.register("L2", &source("c", Some("/c")), &third);
        // The launch's own start: its files get their folders; a file of another launch
        // gets nothing, and that launch keeps its folder for its own start.
        let taken = outputs.take(
            &["L1".into()],
            &["/a".into(), "/b".into(), "/c".into(), "/z".into()],
        );
        assert_eq!(
            taken,
            HashMap::from([("/a".to_owned(), results), ("/b".to_owned(), other)])
        );
        assert_eq!(
            outputs.take(
                &["L1".into(), "L2".into()],
                &["/a".into(), "/b".into(), "/c".into()]
            ),
            HashMap::from([("/c".to_owned(), third)])
        );
    }

    #[test]
    fn two_launches_naming_one_photo_keep_their_own_folders() {
        let root = tempfile::tempdir().unwrap();
        let folder_a = root.path().join("folder-a");
        let folder_b = root.path().join("folder-b");
        let outputs = RunOutputs::default();
        outputs.register("A", &source("a", Some("/a")), &folder_a);
        outputs.register("B", &source("a", Some("/a")), &folder_b);
        assert_eq!(
            outputs.take(&["A".into()], &["/a".into()]),
            HashMap::from([("/a".to_owned(), folder_a)])
        );
        assert_eq!(
            outputs.take(&["B".into()], &["/a".into()]),
            HashMap::from([("/a".to_owned(), folder_b)])
        );
    }

    #[test]
    fn a_preexisting_result_file_or_substituted_report_is_never_overwritten() {
        let folder = tempfile::tempdir().unwrap();
        let path = folder.path().join("r.localsr-result.json");
        fs::write(&path, b"not ours").unwrap();
        // First publish is exclusive and refuses to replace an existing regular file.
        let mut writer = ReportWriter::open_unchecked_dir(&path).unwrap();
        assert!(writer.write(&compose(&[], &HashMap::new())).is_err());
        assert_eq!(fs::read(&path).unwrap(), b"not ours");

        // Fresh publish succeeds, and once replaced by another file, further updates stop.
        let own = folder.path().join("own.localsr-result.json");
        let mut owned = ReportWriter::open_unchecked_dir(&own).unwrap();
        owned.write(&compose(&[], &HashMap::new())).unwrap();
        // A second update while we still own the file succeeds.
        owned
            .write(&compose_with_session(
                &[],
                &HashMap::new(),
                Some("s1".into()),
            ))
            .unwrap();
        // If someone replaces the file out from under us, the next update refuses to clobber it.
        fs::remove_file(&own).unwrap();
        fs::write(&own, b"substituted").unwrap();
        assert!(owned.write(&compose(&[], &HashMap::new())).is_err());
        assert_eq!(fs::read(&own).unwrap(), b"substituted");
    }

    #[test]
    fn a_start_by_hand_drops_the_folder_a_launch_asked_for() {
        let root = tempfile::tempdir().unwrap();
        let results = root.path().join("results");
        let outputs = RunOutputs::default();
        outputs.register("L1", &source("a", Some("/a")), &results);
        assert!(outputs.take(&[], &["/a".into()]).is_empty());
        // The launch's own start comes too late: the folder is gone.
        assert!(outputs.take(&["L1".into()], &["/a".into()]).is_empty());
    }

    #[test]
    fn removing_the_media_drops_the_folder() {
        let root = tempfile::tempdir().unwrap();
        let results = root.path().join("results");
        let outputs = RunOutputs::default();
        outputs.register("L1", &source("a", Some("/a")), &results);
        outputs.register("L1", &source("b", Some("/b")), &results);
        outputs.forget("/a");
        assert_eq!(
            outputs
                .take(&["L1".into()], &["/a".into(), "/b".into()])
                .len(),
            1
        );
        outputs.register("L1", &source("a", Some("/a")), &results);
        outputs.clear();
        assert!(outputs.take(&["L1".into()], &["/a".into()]).is_empty());
    }

    #[test]
    fn a_file_that_does_not_exist_gets_no_output_folder() {
        let outputs = RunOutputs::default();
        outputs.register("L1", &source("a", None), Path::new("/results"));
        assert!(outputs.take(&["L1".into()], &["a".into()]).is_empty());
    }

    #[cfg(unix)]
    #[test]
    fn a_link_where_the_temporary_file_used_to_be_is_never_written_through() {
        let folder = tempfile::tempdir().unwrap();
        let victim = folder.path().join("victim.txt");
        fs::write(&victim, b"precious").unwrap();
        let path = folder.path().join("r.localsr-result.json");
        // The old fixed name of the temporary file, and the new pattern with a guess.
        std::os::unix::fs::symlink(&victim, folder.path().join("r.localsr-result.json.tmp"))
            .unwrap();
        std::os::unix::fs::symlink(&victim, folder.path().join(".r.localsr-result.json.tmp"))
            .unwrap();
        write_report(&path, &compose(&[], &HashMap::new())).unwrap();
        assert_eq!(fs::read(&victim).unwrap(), b"precious");
        let written: serde_json::Value = serde_json::from_slice(&fs::read(&path).unwrap()).unwrap();
        assert_eq!(written["state"], "finished");
    }

    #[cfg(unix)]
    #[test]
    fn a_result_file_that_is_a_link_or_a_folder_is_refused_and_left_alone() {
        let folder = tempfile::tempdir().unwrap();
        let victim = folder.path().join("victim.txt");
        fs::write(&victim, b"precious").unwrap();
        let link = folder.path().join("l.localsr-result.json");
        std::os::unix::fs::symlink(&victim, &link).unwrap();
        assert!(write_report(&link, &compose(&[], &HashMap::new())).is_err());
        assert!(fs::symlink_metadata(&link)
            .unwrap()
            .file_type()
            .is_symlink());
        assert_eq!(fs::read(&victim).unwrap(), b"precious");
        let dangling = folder.path().join("d.localsr-result.json");
        std::os::unix::fs::symlink(folder.path().join("new-file"), &dangling).unwrap();
        assert!(write_report(&dangling, &compose(&[], &HashMap::new())).is_err());
        assert!(!folder.path().join("new-file").exists());
        let directory = folder.path().join("f.localsr-result.json");
        fs::create_dir(&directory).unwrap();
        assert!(write_report(&directory, &compose(&[], &HashMap::new())).is_err());
        // Nothing is left behind.
        let mut names: Vec<_> = fs::read_dir(folder.path())
            .unwrap()
            .map(|entry| entry.unwrap().file_name().to_string_lossy().into_owned())
            .collect();
        names.sort();
        assert_eq!(
            names,
            [
                "d.localsr-result.json",
                "f.localsr-result.json",
                "l.localsr-result.json",
                "victim.txt"
            ]
        );
    }

    #[cfg(unix)]
    #[test]
    fn only_the_user_can_read_the_result_file() {
        use std::os::unix::fs::PermissionsExt;
        let folder = tempfile::tempdir().unwrap();
        let path = folder.path().join("r.localsr-result.json");
        write_report(&path, &compose(&[], &HashMap::new())).unwrap();
        assert_eq!(
            fs::metadata(&path).unwrap().permissions().mode() & 0o777,
            0o600
        );
    }

    mod launches {
        use super::*;
        use crate::paths::AppPaths;

        struct Launch {
            _directory: tempfile::TempDir,
            root: PathBuf,
            state: Arc<AppState>,
            photo: PathBuf,
            policy: LaunchPolicy,
        }

        /// A profile in a temporary folder whose home is that folder too.
        fn launch() -> Launch {
            let directory = tempfile::tempdir().unwrap();
            let root = fs::canonicalize(directory.path()).unwrap();
            let state = Arc::new(AppState::from_paths(AppPaths::under(&root.join("app"))).unwrap());
            let photo = root.join("photo.tif");
            fs::write(&photo, b"x").unwrap();
            let policy = LaunchPolicy {
                token: None,
                home: vec![root.clone()],
                temp: Vec::new(),
                plugin_requests_dir: None,
            };
            Launch {
                _directory: directory,
                root,
                state,
                photo,
                policy,
            }
        }

        fn intent(photo: &Path, output_dir: &Path, auto_start: bool) -> LaunchIntent {
            LaunchIntent {
                files: vec![photo.to_string_lossy().into_owned()],
                auto_start,
                output_dir: Some(output_dir.to_string_lossy().into_owned()),
                ..LaunchIntent::default()
            }
        }

        fn canonical(path: &Path) -> String {
            fs::canonicalize(path)
                .unwrap()
                .to_string_lossy()
                .into_owned()
        }

        #[test]
        fn a_launch_makes_no_folder_and_grants_nothing_for_the_session() {
            let launch = launch();
            let folder = launch.root.join("made").join("deeper");
            let mut intent = intent(&launch.photo, &folder, true);
            handle_launch(&launch.state, &mut intent, &launch.policy);
            assert!(!launch.root.join("made").exists());
            assert!(launch.state.grants.check_output_folder(&folder).is_err());
            assert!(launch
                .state
                .grants
                .check_output_folder(&folder.join("sub"))
                .is_err());
            let launch_id = intent.launch_id.clone().unwrap();
            let taken = launch
                .state
                .run_outputs
                .take(&[launch_id], &[canonical(&launch.photo)]);
            assert_eq!(taken[&canonical(&launch.photo)], folder);
        }

        /// A report covers the jobs its own launch's start admitted, not a later job for the
        /// same photo.
        #[test]
        fn a_report_follows_only_the_jobs_its_launch_admitted() {
            let launch = launch();
            let photo = canonical(&launch.photo);
            {
                let database = lock(&launch.state.database).unwrap();
                database
                    .insert_media("m", &photo, "photo.tif", "image")
                    .unwrap();
                database.insert_job("ours", "m", "{}").unwrap();
                database.finish_job("ours", "failed", "", "boom").unwrap();
                database.insert_job("later", "m", "{}").unwrap();
                database.set_job_status("later", "running").unwrap();
            }
            launch
                .state
                .run_jobs
                .record(&["L".into()], &[(photo.clone(), "ours".into())]);
            let jobs = launch_jobs(&launch.state, "L").unwrap();
            assert_eq!(jobs.len(), 1);
            assert_eq!(jobs[&photo].status, "failed");
            assert!(launch_jobs(&launch.state, "other").unwrap().is_empty());
        }

        #[cfg(unix)]
        #[test]
        fn a_request_file_whose_folder_turns_out_to_be_refused_is_refused() {
            let launch = launch();
            std::os::unix::fs::symlink("/etc", launch.root.join("to-etc")).unwrap();
            let mut intent = intent(&launch.photo, &launch.root.join("to-etc"), true);
            intent.from_request_file = true;
            handle_launch(&launch.state, &mut intent, &launch.policy);
            assert!(intent.files.is_empty() && !intent.auto_start);
            assert!(intent.refused.is_some());
            assert_eq!(intent.launch_id, None);
        }

        #[test]
        fn a_launch_that_does_not_start_by_itself_gets_no_folder() {
            let launch = launch();
            let mut intent = intent(&launch.photo, &launch.root.join("results"), false);
            handle_launch(&launch.state, &mut intent, &launch.policy);
            assert_eq!(intent.launch_id, None);
            assert!(launch
                .state
                .run_outputs
                .take(&[], &[canonical(&launch.photo)])
                .is_empty());
        }

        #[cfg(unix)]
        #[test]
        fn root_and_a_link_to_a_system_or_hidden_folder_are_refused_at_launch() {
            let launch = launch();
            let hidden = launch.root.join(".ssh");
            fs::create_dir(&hidden).unwrap();
            std::os::unix::fs::symlink("/etc", launch.root.join("to-etc")).unwrap();
            std::os::unix::fs::symlink(&hidden, launch.root.join("to-ssh")).unwrap();
            for folder in [
                PathBuf::from("/"),
                launch.root.clone(),
                hidden.clone(),
                launch.root.join("to-etc"),
                launch.root.join("to-etc").join("new"),
                launch.root.join("to-ssh"),
            ] {
                let mut intent = intent(&launch.photo, &folder, true);
                handle_launch(&launch.state, &mut intent, &launch.policy);
                let taken = launch
                    .state
                    .run_outputs
                    .take(&[intent.launch_id.unwrap()], &[canonical(&launch.photo)]);
                assert!(taken.is_empty(), "{}", folder.display());
                assert!(launch
                    .state
                    .grants
                    .check_output_folder(Path::new("/usr/local"))
                    .is_err());
            }
        }

        #[cfg(unix)]
        #[test]
        fn a_result_file_under_a_temp_symlink_or_replacing_an_existing_file_is_refused() {
            let launch = launch();
            let temp_dir = launch.root.join("tmp");
            let outside = launch.root.join("outside");
            fs::create_dir(&temp_dir).unwrap();
            fs::create_dir(&outside).unwrap();
            std::os::unix::fs::symlink(&outside, temp_dir.join("escape")).unwrap();
            let mut policy = launch.policy.clone();
            policy.temp = vec![temp_dir.clone()];

            // 1. Report beneath a symlink inside temp is refused before any write.
            let linked_report = temp_dir.join("escape/r.localsr-result.json");
            let mut intent_symlink = LaunchIntent {
                files: vec![launch.photo.to_string_lossy().into_owned()],
                auto_start: true,
                from_request_file: true,
                result_file: Some(linked_report.to_string_lossy().into_owned()),
                ..LaunchIntent::default()
            };
            handle_launch(&launch.state, &mut intent_symlink, &policy);
            assert!(intent_symlink.refused.is_some());
            assert!(!outside.join("r.localsr-result.json").exists());

            // 2. Pre-existing regular file with required suffix is refused and left untouched.
            let existing = temp_dir.join("existing.localsr-result.json");
            fs::write(&existing, b"keep-me").unwrap();
            let mut intent_existing = LaunchIntent {
                files: vec![launch.photo.to_string_lossy().into_owned()],
                auto_start: true,
                from_request_file: true,
                result_file: Some(existing.to_string_lossy().into_owned()),
                ..LaunchIntent::default()
            };
            handle_launch(&launch.state, &mut intent_existing, &policy);
            assert!(intent_existing.refused.is_some());
            assert_eq!(fs::read(&existing).unwrap(), b"keep-me");
        }

        #[test]
        fn a_source_swap_or_missing_explicit_override_is_rejected() {
            let launch = launch();
            let photo_b = launch.root.join("photo_b.tif");
            fs::write(&photo_b, b"b").unwrap();
            let canon_b = canonical(&photo_b);
            let folder = launch.root.join("results");
            let mut intent = intent(&launch.photo, &folder, true);
            intent.from_request_file = true;
            handle_launch(&launch.state, &mut intent, &launch.policy);
            let launch_id = intent.launch_id.clone().unwrap();

            // Starting a different photo under this launch's ID refuses instead of falling back.
            let err = launch
                .state
                .run_outputs
                .validate_for_media(std::slice::from_ref(&launch_id), &[("mb".into(), canon_b)])
                .unwrap_err();
            assert!(err.contains("output folder"), "{err}");

            // Replacing the approved photo in place is also detected via FileIdentity.
            // Create the replacement before renaming so Linux filesystems cannot immediately
            // reuse the unlinked file's inode.
            let canon_a = canonical(&launch.photo);
            let replacement = launch.root.join("photo_replacement.tif");
            fs::write(&replacement, b"replaced").unwrap();
            fs::rename(&replacement, &launch.photo).unwrap();
            let err2 = launch
                .state
                .run_outputs
                .validate_for_media(std::slice::from_ref(&launch_id), &[("ma".into(), canon_a)])
                .unwrap_err();
            assert!(err2.contains("replaced"), "{err2}");

            // A missing/expired launch_id refuses instead of silently falling back.
            let err3 = launch
                .state
                .run_outputs
                .validate_for_media(
                    &["missing-launch".into()],
                    &[("ma".into(), canonical(&launch.photo))],
                )
                .unwrap_err();
            assert!(err3.contains("no longer active"), "{err3}");
        }

        #[test]
        fn intake_folder_replacement_between_intake_and_start_is_refused() {
            let launch = launch();
            let folder = launch.root.join("results");
            fs::create_dir(&folder).unwrap();
            let approved = vetted_output_folder(folder.to_str().unwrap(), &launch.policy)
                .expect("existing folder captured");
            assert!(approved.open_verified().is_ok());

            // Ordinary directory replacement (same pathname, different inode/FileId).
            let moved = launch.root.join("results-old");
            fs::rename(&folder, &moved).unwrap();
            fs::create_dir(&folder).unwrap();
            let err = approved
                .open_verified()
                .err()
                .expect("replacement must fail");
            assert!(err.contains("replaced") || err.contains("changed"), "{err}");
        }

        #[test]
        fn report_writer_refuses_to_overwrite_a_substituted_report_file() {
            let folder = tempfile::tempdir().unwrap();
            let report_path = folder.path().join("progress.localsr-result.json");
            let mut writer = ReportWriter::open_unchecked_dir(&report_path).unwrap();
            let first = Report {
                version: REPORT_VERSION,
                session_id: Some("11111111111111111111111111111111".into()),
                state: "waiting",
                items: Vec::new(),
                auth: None,
            };
            writer.write(&first).unwrap();

            // Replace the report file with another regular file at the same pathname.
            fs::remove_file(&report_path).unwrap();
            fs::write(&report_path, b"attacker-file").unwrap();

            let second = Report {
                state: "finished",
                ..first
            };
            assert!(writer.write(&second).is_err());
            assert_eq!(fs::read(&report_path).unwrap(), b"attacker-file");
        }

        #[test]
        fn compose_signed_attaches_deterministic_hmac_sha256_auth() {
            let token = crate::plugin_token::PluginToken::for_test(&"0123456789abcdef".repeat(4));
            let report = Report {
                version: 1,
                session_id: Some("11111111111111111111111111111111".into()),
                state: "finished",
                items: vec![ReportItem {
                    source: "/tmp/s/Holiday.tif".into(),
                    status: "completed",
                    progress: 100.0,
                    output: "/tmp/s/results/Holiday_upscaled_4x.png".into(),
                    output_sha256: "b".repeat(64),
                    error: String::new(),
                    partial: false,
                }],
                auth: None,
            };
            let payload = canonical_report_payload(&report);
            assert_eq!(
                std::str::from_utf8(&payload).unwrap(),
                format!(
                    concat!(
                        "localsr-report-v1\n",
                        "version=1\n",
                        "session_id=32:11111111111111111111111111111111\n",
                        "state=8:finished\n",
                        "items=1\n",
                        "18:/tmp/s/Holiday.tif|9:completed|10000|38:/tmp/s/results/Holiday_upscaled_4x.png|0:|0|64:{}\n",
                    ),
                    "b".repeat(64)
                )
            );
            let mac = token.sign_hmac_sha256_hex(&payload);
            assert_eq!(mac.len(), 64);
            // Cross-language reference vector verified identically in Python, Photoshop JS, and Lightroom Lua.
            assert_eq!(
                mac,
                "e4dabad6f3e833191aed69833bbdf5af52f011a80bf11bcc331345c3b0b50299"
            );
            // Also verify `compose_signed` populates `auth` when token + session_id are present.
            let source = Source {
                given: "/tmp/s/Holiday.tif".into(),
                canonical: Some("/tmp/s/Holiday.tif".into()),
                file_id: None,
            };
            let mut jobs = HashMap::new();
            jobs.insert(
                "/tmp/s/Holiday.tif".into(),
                RunJob {
                    status: "completed".into(),
                    progress: 100.0,
                    output_path: "/tmp/s/results/Holiday_upscaled_4x.png".into(),
                    output_sha256: "b".repeat(64),
                    error: String::new(),
                    partial: false,
                },
            );
            let signed = compose_signed(
                &[source],
                &jobs,
                Some("11111111111111111111111111111111".into()),
                Some(&token),
            );
            assert_eq!(signed.auth.as_deref(), Some(mac.as_str()));
        }
    }
}
