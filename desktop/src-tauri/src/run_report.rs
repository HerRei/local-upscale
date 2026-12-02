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
    collections::HashMap,
    fs,
    io::{self, Write},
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

/// The report for `sources` carrying an optional per-session nonce so Adobe plugins can reject
/// substituted reports.
pub fn compose_with_session(
    sources: &[Source],
    jobs: &HashMap<String, RunJob>,
    session_id: Option<String>,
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
                    error: String::new(),
                    partial: false,
                },
                Some(job) => ReportItem {
                    source: source.given.clone(),
                    status: item_status(&job.status),
                    progress: job.progress.clamp(0.0, 100.0),
                    output: if job.status == "completed" {
                        job.output_path.clone()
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
    Report {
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
    }
}

/// Stateful per-launch report writer anchored to a verified non-symlink parent directory handle.
/// The first publish is strictly exclusive (never replacing a pre-existing file); subsequent
/// updates verify the live target file still has the exact `FileIdentity` created by this launch.
pub struct ReportWriter {
    parent: VerifiedDirHandle,
    file_name: String,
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
            owned_identity: None,
        })
    }

    /// Write `report`: exclusively on the first write (refusing to overwrite any existing file),
    /// and updating only our own `owned_identity` file on subsequent writes through `self.parent`.
    pub fn write(&mut self, report: &Report) -> io::Result<()> {
        let tmp_name = format!(".{}.{}.tmp", self.file_name, uuid::Uuid::new_v4().simple());
        let (mut file, new_id) = self.parent.create_new_file(&tmp_name)?;
        let written = serde_json::to_vec_pretty(report)
            .map_err(io::Error::from)
            .and_then(|bytes| file.write_all(&bytes))
            .and_then(|()| file.sync_all());
        drop(file);
        if let Err(error) = written {
            let _ = self.parent.unlink_file(&tmp_name);
            return Err(error);
        }
        let published = match self.owned_identity {
            None => self
                .parent
                .publish_file_exclusive(&tmp_name, &self.file_name),
            Some(expected_id) => {
                self.parent
                    .replace_owned_file(&tmp_name, &self.file_name, expected_id)
            }
        };
        if let Err(error) = published {
            let _ = self.parent.unlink_file(&tmp_name);
            return Err(error);
        }
        self.owned_identity = Some(new_id);
        Ok(())
    }
}

/// Write a fresh `report` exclusively (refusing any pre-existing target file or symlinked
/// parent directory).
#[cfg(test)]
pub fn write_report(path: &Path, report: &Report) -> io::Result<()> {
    let mut writer = ReportWriter::open_unchecked_dir(path)?;
    writer.write(report)
}

#[derive(Clone, Debug)]
struct ApprovedSource {
    canonical: String,
    file_id: Option<FileIdentity>,
    folder: Option<PathBuf>,
}

struct LaunchOutputPlan {
    requires_explicit_folder: bool,
    by_canonical: HashMap<String, ApprovedSource>,
    bound_by_media_id: HashMap<String, ApprovedSource>,
    at: Instant,
}

/// The output folders and approved sources that launches asked for, bound to each launch and
/// (once imported) directly to each admitted media ID so a source swap cannot redirect or fall
/// back to the user's saved destination.
#[derive(Default)]
pub struct RunOutputs(Mutex<HashMap<String, LaunchOutputPlan>>);

impl RunOutputs {
    fn register_launch(
        &self,
        launch_id: &str,
        requires_explicit_folder: bool,
        sources: &[Source],
        folders_by_given: &HashMap<String, PathBuf>,
        default_folder: Option<&PathBuf>,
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
                    folder: Some(folder.to_path_buf()),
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

    /// Take the output folders for a batch of `(media_id, media_path)` items under `launch_ids`.
    ///
    /// - A manual start (`launch_ids.is_empty()`) forgets any launch folders waiting for those
    ///   files so they go where the user chose.
    /// - A launch start binds strictly via `media_id` first (or canonical path when no explicit
    ///   `bind_media` ran, e.g. CLI/unit tests), verifies any captured `FileIdentity` still
    ///   matches the live file on disk, and **rejects with `Err`** if ANY launch in `launch_ids`
    ///   requested an explicit output folder override that is missing for an admitted item (never
    ///   silently falling back to the user's saved output folder).
    pub fn take_for_media(
        &self,
        launch_ids: &[String],
        media: &[(String, String)],
    ) -> Result<HashMap<String, PathBuf>, String> {
        let Ok(mut map) = self.0.lock() else {
            return Ok(HashMap::new());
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
            return Ok(HashMap::new());
        }
        for lid in launch_ids {
            if let Some(plan) = map.get(lid) {
                if plan.requires_explicit_folder && plan.at.elapsed() >= OUTPUT_DIR_LIFETIME {
                    return Err(
                        "The output folder requested by this plugin launch has expired; start it again from the plugin."
                            .into(),
                    );
                }
            }
        }
        let mut matched_counts: HashMap<&str, usize> = HashMap::new();
        let mut unmatched_media = false;
        let mut taken: HashMap<String, PathBuf> = HashMap::new();
        for (media_id, path) in media {
            let mut matched: Option<(&str, ApprovedSource, bool)> = None;
            for lid in launch_ids {
                let Some(plan) = map.get_mut(lid) else {
                    continue;
                };
                if plan.at.elapsed() >= OUTPUT_DIR_LIFETIME {
                    continue;
                }
                if let Some(bound) = plan.bound_by_media_id.remove(media_id) {
                    plan.by_canonical.remove(&bound.canonical);
                    matched = Some((lid.as_str(), bound, plan.requires_explicit_folder));
                    break;
                }
                if let Some(by_path) = plan.by_canonical.remove(path) {
                    matched = Some((lid.as_str(), by_path, plan.requires_explicit_folder));
                    break;
                }
            }
            if let Some((lid, approved, requires_explicit)) = matched {
                *matched_counts.entry(lid).or_insert(0) += 1;
                if approved.canonical != *path {
                    return Err(
                        "The selected photo no longer matches the file approved for this plugin launch."
                            .into(),
                    );
                }
                if let Some(expected_id) = approved.file_id {
                    let live_id = crate::verified_dir::regular_file_identity(Path::new(path))
                        .map_err(|_| {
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
                if let Some(folder) = approved.folder {
                    taken.insert(media_id.clone(), folder);
                } else if requires_explicit {
                    return Err(
                        "The output folder requested by this plugin launch is missing for one of the photos."
                            .into(),
                    );
                }
            } else {
                unmatched_media = true;
            }
        }
        for lid in launch_ids {
            if let Some(plan) = map.get(lid) {
                if plan.requires_explicit_folder {
                    let matched_any = matched_counts.get(lid.as_str()).copied().unwrap_or(0) > 0;
                    let has_remaining =
                        !plan.bound_by_media_id.is_empty() || !plan.by_canonical.is_empty();
                    if !matched_any || (unmatched_media && has_remaining) {
                        return Err(
                            "The output folder requested by this plugin launch is no longer bound to the selected photo; start it again from the plugin."
                                .into(),
                        );
                    }
                }
            }
        }
        // Clean up fully consumed launch plans.
        for lid in launch_ids {
            if let Some(plan) = map.get(lid) {
                if plan.bound_by_media_id.is_empty() && plan.by_canonical.is_empty() {
                    map.remove(lid);
                }
            }
        }
        Ok(taken)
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
                                taken.entry(path.clone()).or_insert(folder);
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

/// An output folder a launch asked for, checked by its text (`launch::usable_output_folder`)
/// and again with every link in it resolved. Rejects mapped network drives and symlink escapes.
pub fn vetted_output_folder(folder: &str, policy: &LaunchPolicy) -> Option<PathBuf> {
    let path = Path::new(folder);
    if launch::has_parent_traversal(folder)
        || !launch::usable_output_folder(path, policy)
        || !grants::is_local_volume(path)
    {
        return None;
    }
    let resolved = grants::resolve_path(path).ok()?;
    (grants::is_local_volume(&resolved) && launch::usable_output_folder(&resolved, policy))
        .then_some(resolved)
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
        return;
    }
    // Every folder is checked again with its links resolved; one that fails refuses the request
    // (a request file's results must not go elsewhere).
    let mut vetted: HashMap<String, PathBuf> = HashMap::new();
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
    let sources: Vec<Source> = intent.files.iter().map(|file| Source::new(file)).collect();
    // Validate and exclusively publish the initial report BEFORE registering output folders or
    // arming auto-start, so a symlinked temp parent or pre-existing file at `result_file` is
    // refused cleanly without overwriting anything or starting orphaned jobs.
    let mut initial_report_writer: Option<(ReportWriter, Report)> = None;
    if let Some(result_file) = &intent.result_file {
        let base_path = intent.result_file_base.as_deref().map(PathBuf::from);
        match ReportWriter::open_for_launch(Path::new(result_file), base_path.as_deref(), policy) {
            Ok(mut writer) => {
                let initial =
                    compose_with_session(&sources, &HashMap::new(), intent.session_id.clone());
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
    if wants_folders || (intent.from_request_file && intent.auto_start) {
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
            let report = compose_with_session(&request.sources, &jobs, request.session_id.clone());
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
        let outputs = RunOutputs::default();
        outputs.register("L1", &source("a", Some("/a")), Path::new("/results"));
        outputs.register("L1", &source("b", Some("/b")), Path::new("/other"));
        outputs.register("L2", &source("c", Some("/c")), Path::new("/third"));
        // The launch's own start: its files get their folders; a file of another launch
        // gets nothing, and that launch keeps its folder for its own start.
        let taken = outputs.take(
            &["L1".into()],
            &["/a".into(), "/b".into(), "/c".into(), "/z".into()],
        );
        assert_eq!(
            taken,
            HashMap::from([
                ("/a".to_owned(), PathBuf::from("/results")),
                ("/b".to_owned(), PathBuf::from("/other")),
            ])
        );
        assert_eq!(
            outputs.take(
                &["L1".into(), "L2".into()],
                &["/a".into(), "/b".into(), "/c".into()]
            ),
            HashMap::from([("/c".to_owned(), PathBuf::from("/third"))])
        );
    }

    #[test]
    fn two_launches_naming_one_photo_keep_their_own_folders() {
        let outputs = RunOutputs::default();
        outputs.register("A", &source("a", Some("/a")), Path::new("/folder-a"));
        outputs.register("B", &source("a", Some("/a")), Path::new("/folder-b"));
        assert_eq!(
            outputs.take(&["A".into()], &["/a".into()]),
            HashMap::from([("/a".to_owned(), PathBuf::from("/folder-a"))])
        );
        assert_eq!(
            outputs.take(&["B".into()], &["/a".into()]),
            HashMap::from([("/a".to_owned(), PathBuf::from("/folder-b"))])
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
        let outputs = RunOutputs::default();
        outputs.register("L1", &source("a", Some("/a")), Path::new("/results"));
        assert!(outputs.take(&[], &["/a".into()]).is_empty());
        // The launch's own start comes too late: the folder is gone.
        assert!(outputs.take(&["L1".into()], &["/a".into()]).is_empty());
    }

    #[test]
    fn removing_the_media_drops_the_folder() {
        let outputs = RunOutputs::default();
        outputs.register("L1", &source("a", Some("/a")), Path::new("/results"));
        outputs.register("L1", &source("b", Some("/b")), Path::new("/results"));
        outputs.forget("/a");
        assert_eq!(
            outputs
                .take(&["L1".into()], &["/a".into(), "/b".into()])
                .len(),
            1
        );
        outputs.register("L1", &source("a", Some("/a")), Path::new("/results"));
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
                .take_for_media(std::slice::from_ref(&launch_id), &[("mb".into(), canon_b)])
                .unwrap_err();
            assert!(err.contains("output folder"), "{err}");

            // Replacing the approved photo in place is also detected via FileIdentity.
            let canon_a = canonical(&launch.photo);
            fs::remove_file(&launch.photo).unwrap();
            fs::write(&launch.photo, b"replaced").unwrap();
            let err2 = launch
                .state
                .run_outputs
                .take_for_media(&[launch_id], &[("ma".into(), canon_a)])
                .unwrap_err();
            assert!(err2.contains("replaced"), "{err2}");
        }
    }
}
