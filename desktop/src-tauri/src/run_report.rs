//! What a launch with a result file or an output folder asks of the host, for callers that
//! start LocalSR and then wait for it: the Lightroom Classic and Photoshop plugins
//! (`docs/design/adobe-plugins.md`).
//!
//! - `--output-dir` (or `output_dir` in a run file) sends the results of those files to that
//!   folder. The folder is used by the next start that covers exactly those files and is
//!   then forgotten, so a later run of the same file by hand goes where the user set.
//! - `--result-file` (or `result_file`) names a JSON file that the host keeps up to date
//!   while those files are processed: written at once ("the request arrived"), again when
//!   anything changes, last when every file has ended. The caller reads it to show progress
//!   and to find the results. The host only reads the queue to write it; it starts nothing.

use std::{
    collections::HashMap,
    fs,
    path::{Path, PathBuf},
    sync::{Arc, Mutex},
    time::{Duration, Instant},
};

use serde::Serialize;

use crate::{
    database::{now_millis, RunJob},
    launch::LaunchIntent,
    state::{lock, AppState},
};

/// The file format version. A caller that does not know the version must not read the file.
const REPORT_VERSION: u32 = 1;

/// How often the queue is read for a report.
const POLL: Duration = Duration::from_secs(1);

/// A report that never finishes (the files were never started) stops being kept after this.
const WATCH_LIMIT: Duration = Duration::from_secs(12 * 60 * 60);

/// An output folder that no start used within this time is forgotten.
const OUTPUT_DIR_LIFETIME: Duration = Duration::from_secs(6 * 60 * 60);

/// One file of the request, as the caller named it and as the queue knows it.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Source {
    pub given: String,
    /// The path the queue stores (`None`: the file does not exist).
    pub canonical: Option<String>,
}

impl Source {
    pub fn new(given: &str) -> Self {
        Self {
            given: given.to_owned(),
            canonical: fs::canonicalize(given)
                .ok()
                .filter(|path| path.is_file())
                .map(|path| path.to_string_lossy().into_owned()),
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

/// Write `report` so that a reader never sees half of it: a sibling file, renamed over the
/// result file. Windows refuses a rename over a file that a reader has open, so that is
/// tried a few times.
pub fn write_report(path: &Path, report: &Report) -> std::io::Result<()> {
    let mut name = path.file_name().unwrap_or_default().to_os_string();
    name.push(".tmp");
    let temporary = path.with_file_name(name);
    fs::write(&temporary, serde_json::to_vec_pretty(report)?)?;
    let mut result = fs::rename(&temporary, path);
    for _ in 0..10 {
        if result.is_ok() {
            break;
        }
        std::thread::sleep(Duration::from_millis(50));
        result = fs::rename(&temporary, path);
    }
    if result.is_err() {
        let _ = fs::remove_file(&temporary);
    }
    result
}

/// The output folders that launches asked for, by the canonical path of each file.
#[derive(Default)]
pub struct RunOutputs(Mutex<HashMap<String, (PathBuf, Instant)>>);

impl RunOutputs {
    fn register(&self, source: &Source, directory: &Path) {
        let Some(canonical) = &source.canonical else {
            return;
        };
        if let Ok(mut map) = self.0.lock() {
            map.retain(|_, (_, at)| at.elapsed() < OUTPUT_DIR_LIFETIME);
            map.insert(canonical.clone(), (directory.to_path_buf(), Instant::now()));
        }
    }

    #[cfg(test)]
    pub fn register_for_test(&self, source: &Source, directory: &Path) {
        self.register(source, directory);
    }

    /// The folders asked for among `paths`, by path. A start uses each once, so they are
    /// forgotten here: a later run of the same file by hand goes where the user set.
    pub fn take(&self, paths: &[String]) -> HashMap<String, PathBuf> {
        let Ok(mut map) = self.0.lock() else {
            return HashMap::new();
        };
        let mut taken = HashMap::new();
        for path in paths {
            if let Some((directory, at)) = map.remove(path) {
                if at.elapsed() < OUTPUT_DIR_LIFETIME {
                    taken.insert(path.clone(), directory);
                }
            }
        }
        taken
    }
}

/// Act on the report and the output folder of a launch: allow and remember the folder, and
/// keep the result file up to date. Does nothing for a launch that asked for neither.
pub fn handle_launch(state: &Arc<AppState>, intent: &LaunchIntent) {
    if intent.result_file.is_none() && intent.output_dir.is_none() && intent.output_dirs.is_empty()
    {
        return;
    }
    let sources: Vec<Source> = intent.files.iter().map(|file| Source::new(file)).collect();
    for source in &sources {
        let Some(directory) = intent
            .output_dirs
            .get(&source.given)
            .or(intent.output_dir.as_ref())
        else {
            continue;
        };
        let directory = Path::new(directory);
        // The caller asked for this folder in the launch itself, as it asks for the files;
        // the grant is the same kind (`GrantRegistry::grant_launch_files`).
        if fs::create_dir_all(directory).is_ok() {
            state.grants.grant_output_folder(directory);
            state.run_outputs.register(source, directory);
        }
    }
    if let Some(result_file) = &intent.result_file {
        let request = ReportRequest {
            result_file: PathBuf::from(result_file),
            sources,
            since: now_millis(),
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
    since: i64,
}

fn keep_report(state: &AppState, request: &ReportRequest) {
    let started = Instant::now();
    let mut last: Option<Report> = None;
    loop {
        let jobs =
            lock(&state.database).and_then(|database| database.newest_jobs_since(request.since));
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
    fn an_output_folder_is_used_once_by_the_start_that_covers_its_file() {
        let outputs = RunOutputs::default();
        outputs.register(&source("a", Some("/a")), Path::new("/results"));
        outputs.register(&source("b", Some("/b")), Path::new("/other"));
        // A file nobody asked for gets nothing; the others get their own folder.
        let taken = outputs.take(&["/a".into(), "/b".into(), "/z".into()]);
        assert_eq!(
            taken,
            HashMap::from([
                ("/a".to_owned(), PathBuf::from("/results")),
                ("/b".to_owned(), PathBuf::from("/other")),
            ])
        );
        // Used once: a later run of the same file goes where the user set.
        assert!(outputs.take(&["/a".into(), "/b".into()]).is_empty());
    }

    #[test]
    fn a_file_that_does_not_exist_gets_no_output_folder() {
        let outputs = RunOutputs::default();
        outputs.register(&source("a", None), Path::new("/results"));
        assert!(outputs.take(&["a".into()]).is_empty());
    }
}
