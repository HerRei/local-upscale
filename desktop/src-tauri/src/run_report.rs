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
}

impl Source {
    pub fn new(given: &str) -> Self {
        // A network or device path is never touched here (run files cannot name one).
        let canonical = grants::is_local(given)
            .then(|| fs::canonicalize(given).ok())
            .flatten()
            .filter(|path| path.is_file())
            .map(|path| path.to_string_lossy().into_owned());
        Self {
            given: given.to_owned(),
            canonical,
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
pub fn compose(sources: &[Source], jobs: &HashMap<String, RunJob>) -> Report {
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

/// Write `report` so that a reader never sees half of it: a new file with a random name
/// beside the result file, renamed over it. No link is ever followed: the new file is
/// created, never opened if something is there, and a result file that is a link or anything
/// but a plain file is refused. Windows refuses a rename over a file that a reader has open,
/// so that is tried a few times.
pub fn write_report(path: &Path, report: &Report) -> io::Result<()> {
    match fs::symlink_metadata(path) {
        Ok(metadata) if !metadata.file_type().is_file() => {
            return Err(io::Error::new(
                io::ErrorKind::InvalidInput,
                "the result file is a link or not a plain file",
            ));
        }
        Ok(_) => {}
        Err(error) if error.kind() == io::ErrorKind::NotFound => {}
        Err(error) => return Err(error),
    }
    let name = path
        .file_name()
        .ok_or_else(|| io::Error::new(io::ErrorKind::InvalidInput, "no file name"))?;
    let mut temporary_name = std::ffi::OsString::from(".");
    temporary_name.push(name);
    temporary_name.push(format!(".{}.tmp", uuid::Uuid::new_v4().simple()));
    publish(path, report, &path.with_file_name(temporary_name))
}

/// Write `report` to `temporary`, made new here, and rename it over `path`. The temporary
/// file is removed on a failure only when this call made it.
fn publish(path: &Path, report: &Report, temporary: &Path) -> io::Result<()> {
    let mut file = create_new_file(temporary)?;
    let written = serde_json::to_vec_pretty(report)
        .map_err(io::Error::from)
        .and_then(|bytes| file.write_all(&bytes))
        .and_then(|()| file.sync_all());
    drop(file);
    if let Err(error) = written {
        let _ = fs::remove_file(temporary);
        return Err(error);
    }
    let mut result = fs::rename(temporary, path);
    for _ in 0..10 {
        if result.is_ok() {
            break;
        }
        std::thread::sleep(Duration::from_millis(50));
        result = fs::rename(temporary, path);
    }
    if result.is_err() {
        let _ = fs::remove_file(temporary);
    }
    result
}

/// A file that did not exist, readable only by the user on macOS and Linux. Never through a
/// link at its name: `create_new` refuses any existing entry, and the flags say so again.
fn create_new_file(path: &Path) -> io::Result<fs::File> {
    let mut options = fs::OpenOptions::new();
    options.write(true).create_new(true);
    #[cfg(any(target_os = "macos", target_os = "linux"))]
    {
        use std::os::unix::fs::OpenOptionsExt;
        options.mode(0o600).custom_flags(libc::O_NOFOLLOW);
    }
    #[cfg(windows)]
    {
        use std::os::windows::fs::OpenOptionsExt;
        const FILE_FLAG_OPEN_REPARSE_POINT: u32 = 0x0020_0000;
        options.custom_flags(FILE_FLAG_OPEN_REPARSE_POINT);
    }
    options.open(path)
}

struct AskedFolder {
    folder: PathBuf,
    at: Instant,
}

/// The output folders that launches asked for, by launch and the canonical path of each file:
/// two launches that name the same photo keep their own folders.
#[derive(Default)]
pub struct RunOutputs(Mutex<HashMap<(String, String), AskedFolder>>);

impl RunOutputs {
    fn register(&self, launch_id: &str, source: &Source, folder: &Path) {
        let Some(canonical) = &source.canonical else {
            return;
        };
        if let Ok(mut map) = self.0.lock() {
            map.retain(|_, asked| asked.at.elapsed() < OUTPUT_DIR_LIFETIME);
            map.insert(
                (launch_id.to_owned(), canonical.clone()),
                AskedFolder {
                    folder: folder.to_path_buf(),
                    at: Instant::now(),
                },
            );
        }
    }

    #[cfg(test)]
    pub fn register_for_test(&self, launch_id: &str, source: &Source, folder: &Path) {
        self.register(launch_id, source, folder);
    }

    /// The folders for the start of `paths` that names `launch_ids`, by path; each is used
    /// once. A start by hand (no launch) forgets every folder asked for its files, so they go
    /// where the user set; a launch's start takes only its own.
    pub fn take(&self, launch_ids: &[String], paths: &[String]) -> HashMap<String, PathBuf> {
        let Ok(mut map) = self.0.lock() else {
            return HashMap::new();
        };
        let mut taken = HashMap::new();
        for path in paths {
            if launch_ids.is_empty() {
                map.retain(|(_, asked), _| asked != path);
            }
            for launch_id in launch_ids {
                if let Some(asked) = map.remove(&(launch_id.clone(), path.clone())) {
                    if asked.at.elapsed() < OUTPUT_DIR_LIFETIME {
                        taken.entry(path.clone()).or_insert(asked.folder);
                    }
                }
            }
        }
        taken
    }

    /// A file left the media list: its folders are no longer asked for.
    pub fn forget(&self, path: &str) {
        if let Ok(mut map) = self.0.lock() {
            map.retain(|(_, asked), _| asked != path);
        }
    }

    pub fn clear(&self) {
        if let Ok(mut map) = self.0.lock() {
            map.clear();
        }
    }
}

/// An output folder a launch asked for, checked by its text (`launch::usable_output_folder`)
/// and again with every link in it resolved. The resolved folder, which need not exist yet.
pub fn vetted_output_folder(folder: &str, policy: &LaunchPolicy) -> Option<PathBuf> {
    let path = Path::new(folder);
    if !launch::usable_output_folder(path, policy) {
        return None;
    }
    let resolved = grants::resolve_path(path).ok()?;
    launch::usable_output_folder(&resolved, policy).then_some(resolved)
}

/// Act on the report and the output folders of a launch: remember the folders for the
/// launch's own automatic start (which `intent.launch_id` then names), and keep the result
/// file up to date. A launch that does not start by itself gets no output folder.
pub fn handle_launch(state: &Arc<AppState>, intent: &mut LaunchIntent, policy: &LaunchPolicy) {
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
    // The launch's own start names it; its report covers only the jobs that start admitted.
    let launch_id = uuid::Uuid::new_v4().to_string();
    if wants_folders {
        for source in &sources {
            let resolved = intent
                .output_dirs
                .get(&source.given)
                .or(intent.output_dir.as_ref())
                .and_then(|folder| vetted.get(folder));
            if let Some(resolved) = resolved {
                state.run_outputs.register(&launch_id, source, resolved);
            }
        }
    }
    if intent.auto_start {
        intent.launch_id = Some(launch_id.clone());
    }
    if let Some(result_file) = &intent.result_file {
        let request = ReportRequest {
            result_file: PathBuf::from(result_file),
            sources,
            launch_id,
        };
        let state = state.clone();
        let spawned = std::thread::Builder::new()
            .name("localsr-result-file".into())
            .spawn(move || keep_report(&state, &request));
        if let Err(error) = spawned {
            eprintln!("LocalSR could not start the result file writer: {error}");
        }
    }
}

struct ReportRequest {
    result_file: PathBuf,
    sources: Vec<Source>,
    launch_id: String,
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

fn keep_report(state: &AppState, request: &ReportRequest) {
    let started = Instant::now();
    let mut last: Option<Report> = None;
    loop {
        let jobs = launch_jobs(state, &request.launch_id);
        if let Ok(jobs) = jobs {
            let report = compose(&request.sources, &jobs);
            if last.as_ref() != Some(&report) {
                if let Err(error) = write_report(&request.result_file, &report) {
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
        write_report(&path, &waiting).unwrap();
        let first: serde_json::Value = serde_json::from_slice(&fs::read(&path).unwrap()).unwrap();
        assert_eq!(first["state"], "waiting");
        let done = compose(
            &[source("/a", Some("/a"))],
            &HashMap::from([("/a".to_owned(), job("completed", "/o/a.png"))]),
        );
        write_report(&path, &done).unwrap();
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
    fn a_temporary_file_this_writer_did_not_make_is_left_alone() {
        let folder = tempfile::tempdir().unwrap();
        let path = folder.path().join("r.localsr-result.json");
        let temporary = folder.path().join(".r.localsr-result.json.someone.tmp");
        fs::write(&temporary, b"not ours").unwrap();
        assert!(publish(&path, &compose(&[], &HashMap::new()), &temporary).is_err());
        assert_eq!(fs::read(&temporary).unwrap(), b"not ours");
        assert!(!path.exists());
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
    }
}
