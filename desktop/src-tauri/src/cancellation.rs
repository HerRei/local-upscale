//! Image/video work has a host-owned scratch directory so a stalled GPU worker can
//! be stopped without leaving a partial export or touching an existing result.
use std::{
    fs,
    path::PathBuf,
    time::{Duration, Instant},
};

use serde_json::{json, Value};
use uuid::Uuid;

use crate::{database::ScratchRecord, error::AppResult};

pub const CANCEL_GRACE: Duration = Duration::from_secs(8);
const PARTIAL_FINALIZE_GRACE: Duration = Duration::from_secs(600);

#[derive(Clone, Copy)]
pub(crate) enum SkipReason {
    User,
    Disk,
    EditFailed,
}

impl SkipReason {
    pub(crate) fn sentence(self) -> &'static str {
        match self {
            Self::User => "This job was cancelled before it started.",
            Self::Disk => crate::disk_room::NOT_STARTED,
            Self::EditFailed => crate::database::EDIT_FAILED,
        }
    }

    pub(crate) fn from_sentence(sentence: &str) -> Option<Self> {
        if sentence == "Cancelled before starting." {
            return Some(Self::User);
        }
        [Self::User, Self::Disk, Self::EditFailed]
            .into_iter()
            .find(|reason| reason.sentence() == sentence)
    }
}

pub(crate) fn output_dir_error(
    folder: &std::path::Path,
    error: std::io::Error,
) -> crate::error::AppError {
    use std::io::ErrorKind;
    let message = match error.kind() {
        ErrorKind::PermissionDenied => format!(
            "LocalSR cannot write in \"{}\": permission was denied. Choose another output folder or make this one writable.",
            folder.display()
        ),
        ErrorKind::ReadOnlyFilesystem => format!(
            "LocalSR cannot write in \"{}\" because that disk is read-only. Choose another output folder.",
            folder.display()
        ),
        ErrorKind::NotFound => format!(
            "The output folder \"{}\" could not be found (it may have been moved, renamed or ejected).",
            folder.display()
        ),
        _ => format!(
            "LocalSR could not prepare the output folder \"{}\": {}",
            folder.display(),
            error.kind()
        ),
    };
    crate::error::AppError::Validation(message)
}

/// Remove the scratch folders a killed host recorded for its unfinished jobs: it ended
/// without cleaning up (a crash, a power loss) and left them with every partial frame.
/// Only the exact folder recorded for a job goes, and only when it is what the
/// dispatcher made: a plain folder named `.localsr-job-<id>` directly in the output's
/// own folder, neither of them a link. Nothing is removed while an engine of this
/// instance runs. Returns the jobs whose folder is gone, so their records can be dropped.
pub fn sweep_scratch(
    records: &[ScratchRecord],
    worker: &crate::state::WorkerControl,
) -> Vec<String> {
    let mut swept = Vec::new();
    if worker.pid.load(std::sync::atomic::Ordering::SeqCst) != 0 {
        return swept;
    }
    for record in records {
        if provably_ours(record) {
            // Crash recovery only deletes a scratch directory whose recorded directory identity
            // still matches the live directory handle — never an unverified replacement.
            let Some(expected_id) = record.scratch_identity else {
                continue;
            };
            let removed = record
                .scratch
                .parent()
                .zip(record.scratch.file_name().and_then(|n| n.to_str()))
                .ok_or_else(|| {
                    std::io::Error::new(std::io::ErrorKind::InvalidInput, "invalid scratch path")
                })
                .and_then(|(parent, name)| {
                    let parent_handle =
                        crate::verified_dir::VerifiedDirHandle::open_existing(parent)?;
                    parent_handle.remove_child_dir_tree(name, Some(expected_id))
                });
            match removed {
                Ok(()) => swept.push(record.id.clone()),
                Err(error) if error.kind() == std::io::ErrorKind::NotFound => {
                    swept.push(record.id.clone());
                }
                Err(_) => {}
            }
        } else if fs::symlink_metadata(&record.scratch)
            .is_err_and(|error| error.kind() == std::io::ErrorKind::NotFound)
        {
            // Nothing is there to remove.
            swept.push(record.id.clone());
        }
    }
    swept
}

/// Whether the recorded folder is a real folder of the shape the dispatcher makes,
/// beside the output, reached without a link.
fn provably_ours(record: &ScratchRecord) -> bool {
    provably_ours_paths(&record.output, &record.scratch)
}

pub(crate) fn provably_ours_paths(output: &std::path::Path, scratch: &std::path::Path) -> bool {
    let Some(parent) = output.parent() else {
        return false;
    };
    let named = scratch
        .file_name()
        .and_then(|name| name.to_str())
        .and_then(|name| name.strip_prefix(".localsr-job-"))
        .is_some_and(|id| Uuid::parse_str(id).is_ok());
    if !named || scratch.parent() != Some(parent) {
        return false;
    }
    let plain = |path: &std::path::Path| {
        fs::symlink_metadata(path).is_ok_and(|info| info.is_dir() && !info.file_type().is_symlink())
    };
    if !plain(parent) || !plain(scratch) {
        return false;
    }
    match (fs::canonicalize(parent), fs::canonicalize(scratch)) {
        (Ok(parent), Ok(resolved)) => scratch
            .file_name()
            .is_some_and(|name| resolved == parent.join(name)),
        _ => false,
    }
}

struct ScratchEntry {
    job_id: String,
    path: PathBuf,
    parent: Option<crate::verified_dir::VerifiedDirHandle>,
    child_name: String,
    expected_id: Option<crate::verified_dir::FileIdentity>,
}

impl ScratchEntry {
    fn remove(&self) -> std::io::Result<()> {
        if let Some(parent) = &self.parent {
            parent.remove_child_dir_tree(&self.child_name, self.expected_id)
        } else if let Some(parent_path) = self.path.parent() {
            match crate::verified_dir::VerifiedDirHandle::open_existing(parent_path) {
                Ok(parent_handle) => {
                    parent_handle.remove_child_dir_tree(&self.child_name, self.expected_id)
                }
                Err(err) if err.kind() == std::io::ErrorKind::NotFound => Ok(()),
                Err(err) => Err(err),
            }
        } else {
            remove_folder(&self.path)
        }
    }
}

#[derive(Default)]
pub struct Cancellation {
    pub job_id: String,
    /// When the first cancellation still pending was asked for; the engine is stopped
    /// when it does not answer within `CANCEL_GRACE`.
    pub requested_at: Option<Instant>,
    partial_finalizing: Option<String>,
    /// The jobs a cancellation was asked for and that have not ended.
    requested: Vec<String>,
    pub resetting: bool,
    pub job_ids: Vec<String>,
    scratch: Vec<ScratchEntry>,
}

impl Cancellation {
    pub fn prepare(&mut self, id: &str, message: &mut Value) -> AppResult<()> {
        // What an earlier job left behind and cannot be removed now stays listed for a
        // later try; it does not keep the next job from running.
        if let Err(error) = self.cleanup() {
            eprintln!("LocalSR could not remove an earlier job's temporary folder: {error}");
        }
        self.job_id = id.into();
        self.requested_at = None;
        self.partial_finalizing = None;
        self.requested.clear();
        self.resetting = false;
        if message["type"] == "image_batch_request" {
            let mut jobs = message["data"]["jobs"].take();
            let members = jobs.as_array_mut().map(std::mem::take).unwrap_or_default();
            let mut kept = Vec::with_capacity(members.len());
            for mut data in members {
                let member = data["job_id"].as_str().unwrap_or_default().to_owned();
                if let Err(error) = self.prepare_scratch(&member, &mut data, false) {
                    if kept.is_empty() {
                        self.finish()?;
                        return Err(error);
                    }
                    // A folder that cannot be used (an ejected drive) ends the batch
                    // before that photo; it fails on its own when its turn comes.
                    break;
                }
                self.job_ids.push(member);
                kept.push(data);
            }
            *message = if kept.len() == 1 {
                json!({"type": "job_request", "data": kept.pop()})
            } else {
                json!({"type": "image_batch_request", "data": {"jobs": kept}})
            };
        } else {
            self.job_ids = vec![id.into()];
            let video = message["type"] == "video_job_request";
            if video || message["type"] == "job_request" || message["type"] == "edit_job_request" {
                self.prepare_scratch(id, &mut message["data"], video)?;
            }
        }
        Ok(())
    }

    fn prepare_scratch(&mut self, id: &str, data: &mut Value, video: bool) -> AppResult<()> {
        if let Some(output) = data[if video {
            "output_video_path"
        } else {
            "output_path"
        }]
        .as_str()
        {
            let output = PathBuf::from(output);
            if let Some(parent) = output.parent() {
                let scratch_name = format!(".localsr-job-{}", Uuid::new_v4());
                let (scratch, verified_parent, scratch_id) = if let Some(expected_val) =
                    data.get("expected_output_dir_identity")
                {
                    if !expected_val.is_null() {
                        let expected_id: crate::verified_dir::FileIdentity =
                            serde_json::from_value(expected_val.clone()).map_err(|_| {
                                crate::error::AppError::Validation(
                                    "Invalid expected output folder identity.".into(),
                                )
                            })?;
                        // Walk `parent` without following symlinks/junctions, verify its live
                        // filesystem identity matches the folder authorized for this job, and create
                        // the scratch child directly inside that verified handle. Keep
                        // `parent_handle` open for handle-relative cleanup when the job ends.
                        let parent_handle = crate::verified_dir::VerifiedDirHandle::open_existing(
                            parent,
                        )
                        .map_err(|_| {
                            crate::error::AppError::Validation(format!(
                                "The output folder {} is no longer a plain local directory.",
                                parent.display()
                            ))
                        })?;
                        if parent_handle.identity() != expected_id {
                            return Err(crate::error::AppError::Validation(format!(
                                "The output folder {} changed after this job was queued.",
                                parent.display()
                            )));
                        }
                        let created = parent_handle
                            .create_subdir(&scratch_name, 0o700)
                            .map_err(|error| output_dir_error(parent, error))?;
                        let id_val = created.identity();
                        let created_path = created.path().to_path_buf();
                        (created_path, Some(parent_handle), Some(id_val))
                    } else {
                        let scratch = parent.join(&scratch_name);
                        fs::create_dir(&scratch)
                            .map_err(|error| output_dir_error(parent, error))?;
                        let parent_handle =
                            crate::verified_dir::VerifiedDirHandle::open_existing(parent).ok();
                        let id_val =
                            crate::verified_dir::VerifiedDirHandle::open_existing(&scratch)
                                .ok()
                                .map(|handle| handle.identity());
                        (scratch, parent_handle, id_val)
                    }
                } else {
                    let scratch = parent.join(&scratch_name);
                    fs::create_dir(&scratch).map_err(|error| output_dir_error(parent, error))?;
                    let parent_handle =
                        crate::verified_dir::VerifiedDirHandle::open_existing(parent).ok();
                    let id_val = crate::verified_dir::VerifiedDirHandle::open_existing(&scratch)
                        .ok()
                        .map(|handle| handle.identity());
                    (scratch, parent_handle, id_val)
                };
                if let Some(id_val) = scratch_id {
                    data["expected_scratch_dir_identity"] = serde_json::to_value(id_val)?;
                }
                if video {
                    // The queued video record can pin a Beside folder for scratch
                    // creation. The video worker's wire request needs only the scratch path.
                    if let Some(fields) = data.as_object_mut() {
                        fields.remove("expected_output_dir_identity");
                    }
                    data["temporary_directory"] = scratch.to_string_lossy().into_owned().into();
                } else {
                    data["scratch_directory"] = scratch.to_string_lossy().into_owned().into();
                    data["output_temporary_directory"] =
                        scratch.to_string_lossy().into_owned().into();
                }
                self.scratch.push(ScratchEntry {
                    job_id: id.into(),
                    path: scratch,
                    parent: verified_parent,
                    child_name: scratch_name,
                    expected_id: scratch_id,
                });
            }
        }
        Ok(())
    }

    /// The scratch folder and its verified directory identity made for each job of the dispatch.
    pub fn scratch_folders(
        &self,
    ) -> Vec<(String, PathBuf, Option<crate::verified_dir::FileIdentity>)> {
        self.scratch
            .iter()
            .map(|entry| (entry.job_id.clone(), entry.path.clone(), entry.expected_id))
            .collect()
    }

    pub fn finish_member(&mut self, id: &str) -> AppResult<()> {
        // A folder that cannot be removed stays listed, for a later try; the member
        // leaves the batch either way.
        let mut failure = None;
        if let Some(index) = self.scratch.iter().position(|entry| entry.job_id == id) {
            match self.scratch[index].remove() {
                Ok(()) => {
                    self.scratch.remove(index);
                }
                Err(error) => failure = Some(error),
            }
        }
        self.job_ids.retain(|member| member != id);
        // A cancellation ends with the job it was asked for: the photos after it are
        // not being cancelled and must not be stopped by its deadline.
        self.requested.retain(|member| member != id);
        if self.partial_finalizing.as_deref() == Some(id) {
            self.partial_finalizing = None;
        }
        if self.requested.is_empty() {
            self.requested_at = None;
        }
        let finished = if self.job_ids.is_empty() {
            self.finish()
        } else {
            self.job_id = self.job_ids[0].clone();
            Ok(())
        };
        match failure {
            Some(error) => Err(error.into()),
            None => finished,
        }
    }

    pub fn request(&mut self, id: &str, now: Instant) {
        if self.job_ids.iter().any(|member| member == id) {
            if !self.requested.iter().any(|member| member == id) {
                self.requested.push(id.to_owned());
            }
            self.requested_at.get_or_insert(now);
        }
    }

    /// Whether a cancellation was asked for this job and it has not ended yet.
    pub fn is_cancelling(&self, id: &str) -> bool {
        self.requested.iter().any(|member| member == id)
    }

    /// The jobs whose cancellation was explicitly requested and has not finished yet.
    pub fn requested_ids(&self) -> Vec<String> {
        self.requested.clone()
    }

    pub fn partial_finalizing(&mut self, id: &str) {
        if self.is_cancelling(id) {
            self.partial_finalizing.get_or_insert_with(|| id.to_owned());
        }
    }

    pub fn is_finishing_partial(&self, id: &str) -> bool {
        self.partial_finalizing.as_deref() == Some(id)
    }

    pub fn expired(&self, now: Instant) -> bool {
        let grace = if self.partial_finalizing.is_some() {
            PARTIAL_FINALIZE_GRACE
        } else {
            CANCEL_GRACE
        };
        self.requested_at
            .is_some_and(|at| now.saturating_duration_since(at) >= grace)
    }

    /// Remove every scratch folder. One that cannot be removed does not stop the rest;
    /// it stays listed and the first such error is returned.
    pub fn cleanup(&mut self) -> AppResult<()> {
        let mut failure = None;
        self.scratch.retain(|entry| match entry.remove() {
            Ok(()) => false,
            Err(error) => {
                failure.get_or_insert(error);
                true
            }
        });
        self.job_ids.clear();
        match failure {
            Some(error) => Err(error.into()),
            None => Ok(()),
        }
    }

    /// End all work: remove the folders and forget the jobs, even when a folder cannot
    /// be removed (the error is returned; the state is reset regardless).
    pub fn finish(&mut self) -> AppResult<()> {
        let result = self.cleanup();
        *self = Self::default();
        result
    }
}

fn remove_folder(path: &std::path::Path) -> std::io::Result<()> {
    match fs::remove_dir_all(path) {
        Err(error) if error.kind() != std::io::ErrorKind::NotFound => Err(error),
        _ => Ok(()),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn a_keep_stop_gets_the_saving_time_from_the_start() {
        let now = Instant::now();
        let mut control = Cancellation {
            job_id: "photo".into(),
            job_ids: vec!["photo".into()],
            ..Cancellation::default()
        };
        control.request("photo", now);
        control.partial_finalizing("photo");
        assert!(!control.expired(now + CANCEL_GRACE * 4));
        assert!(control.expired(now + PARTIAL_FINALIZE_GRACE));
    }

    #[test]
    fn partial_finalization_has_its_own_bounded_deadline() {
        let now = Instant::now();
        let mut control = Cancellation {
            job_id: "video".into(),
            job_ids: vec!["video".into()],
            ..Cancellation::default()
        };
        control.request("video", now);
        control.partial_finalizing("video");
        control.partial_finalizing("video");
        assert!(!control.expired(now + CANCEL_GRACE));
        assert!(control.expired(now + PARTIAL_FINALIZE_GRACE));
    }

    #[test]
    fn deadline_does_not_extend_on_repeated_cancel_or_target_the_next_job() {
        let directory = tempfile::tempdir().unwrap();
        let output = directory.path().join("output.mp4");
        fs::write(&output, b"existing result").unwrap();
        let mut message = json!({"type":"video_job_request", "data":{"output_video_path":output}});
        let mut control = Cancellation::default();
        control.prepare("first", &mut message).unwrap();
        let scratch = PathBuf::from(message["data"]["temporary_directory"].as_str().unwrap());
        fs::write(scratch.join("partial.tmp"), b"unfinished video").unwrap();
        let now = Instant::now();
        control.request("other", now);
        assert!(!control.expired(now + CANCEL_GRACE));
        control.request("first", now);
        control.request("first", now + CANCEL_GRACE / 2);
        assert!(!control.expired(now + CANCEL_GRACE / 2));
        assert!(control.expired(now + CANCEL_GRACE));
        control.finish().unwrap();
        assert!(!scratch.exists());
        assert_eq!(fs::read(&output).unwrap(), b"existing result");
        control.prepare("second", &mut message).unwrap();
        assert!(!control.expired(now + CANCEL_GRACE * 2));
        control.finish().unwrap();
    }

    #[test]
    fn image_and_benchmark_cancellation_have_a_bounded_deadline_too() {
        let directory = tempfile::tempdir().unwrap();
        let output = directory.path().join("existing.png");
        fs::write(&output, b"original result").unwrap();
        let mut message = json!({"type":"job_request","data":{"output_path":output}});
        let mut control = Cancellation::default();
        control.prepare("image", &mut message).unwrap();
        let scratch = PathBuf::from(message["data"]["scratch_directory"].as_str().unwrap());
        assert_eq!(
            message["data"]["scratch_directory"],
            message["data"]["output_temporary_directory"]
        );
        fs::write(scratch.join("partial.tmp"), b"partial").unwrap();
        let now = Instant::now();
        control.request("image", now);
        assert!(control.expired(now + CANCEL_GRACE));
        control.finish().unwrap();
        assert!(!scratch.exists());
        assert_eq!(fs::read(output).unwrap(), b"original result");
        control
            .prepare(
                "benchmark",
                &mut json!({"type":"benchmark_request","data":{}}),
            )
            .unwrap();
        control.request("benchmark", now);
        assert!(control.expired(now + CANCEL_GRACE));
        control.finish().unwrap();
        assert!(!control.expired(now + CANCEL_GRACE));
    }

    #[test]
    fn edit_cancellation_cleans_only_owned_scratch_and_preserves_existing_images() {
        let directory = tempfile::tempdir().unwrap();
        let output = directory.path().join("existing.png");
        fs::write(&output, b"existing image").unwrap();
        let mut message = json!({"type":"edit_job_request","data":{"output_path":output}});
        let mut control = Cancellation::default();
        control.prepare("edit", &mut message).unwrap();
        let scratch = PathBuf::from(message["data"]["scratch_directory"].as_str().unwrap());
        fs::write(scratch.join("reference.png"), b"temporary reference").unwrap();
        control.finish().unwrap();
        assert!(!scratch.exists());
        assert_eq!(fs::read(output).unwrap(), b"existing image");
    }
    #[test]
    fn batch_scratch_and_deadline_survive_an_early_member_completion() {
        let directory = tempfile::tempdir().unwrap();
        let mut message = json!({"type":"image_batch_request", "data":{"jobs":[
            {"job_id":"a", "output_path":directory.path().join("a.png")},
            {"job_id":"b", "output_path":directory.path().join("b.png")}
        ]}});
        let mut control = Cancellation::default();
        control.prepare("a", &mut message).unwrap();
        let paths: Vec<PathBuf> = message["data"]["jobs"]
            .as_array()
            .unwrap()
            .iter()
            .map(|job| PathBuf::from(job["scratch_directory"].as_str().unwrap()))
            .collect();
        let now = Instant::now();
        control.request("b", now);
        control.finish_member("a").unwrap();
        assert!(!paths[0].exists());
        assert!(paths[1].exists());
        assert!(control.expired(now + CANCEL_GRACE));
        control.finish().unwrap();
        assert!(!paths[1].exists());
    }

    #[test]
    fn cancelling_one_photo_of_a_batch_never_stops_the_engine_for_the_next() {
        let directory = tempfile::tempdir().unwrap();
        let mut message = json!({"type":"image_batch_request", "data":{"jobs":[
            {"job_id":"a", "output_path":directory.path().join("a.png")},
            {"job_id":"b", "output_path":directory.path().join("b.png")}
        ]}});
        let mut control = Cancellation::default();
        control.prepare("a", &mut message).unwrap();
        let now = Instant::now();
        control.request("a", now);
        assert!(control.is_cancelling("a"));
        assert!(!control.is_cancelling("b"));
        control.finish_member("a").unwrap();
        // The second photo runs on; the first one's deadline is over with it.
        assert!(!control.is_cancelling("a"));
        assert!(!control.expired(now + CANCEL_GRACE * 2));
        // Cancelling it later starts its own deadline.
        control.request("b", now + CANCEL_GRACE);
        assert!(control.is_cancelling("b"));
        assert!(!control.expired(now + CANCEL_GRACE));
        assert!(control.expired(now + CANCEL_GRACE * 2));
        control.finish().unwrap();
    }

    #[test]
    fn a_member_whose_folder_cannot_be_removed_still_leaves_the_batch() {
        let directory = tempfile::tempdir().unwrap();
        let mut control = Cancellation::default();
        // A file where a scratch folder should be cannot be removed as a folder.
        let stuck = directory.path().join("stuck");
        fs::write(&stuck, b"x").unwrap();
        control.job_ids = vec!["a".into(), "b".into()];
        control.scratch.push(ScratchEntry {
            job_id: "a".into(),
            child_name: "stuck".into(),
            path: stuck,
            parent: None,
            expected_id: None,
        });
        assert!(control.finish_member("a").is_err());
        assert_eq!(control.job_ids, ["b"]);
        // The last one resets the state, and still reports the folder that stays.
        assert!(control.finish_member("b").is_err());
        assert!(control.job_ids.is_empty());
        assert!(control.job_id.is_empty());
    }

    #[test]
    fn the_next_job_is_prepared_although_an_earlier_folder_cannot_be_removed() {
        let directory = tempfile::tempdir().unwrap();
        let mut control = Cancellation::default();
        let stuck = directory.path().join("stuck");
        fs::write(&stuck, b"x").unwrap();
        control.scratch.push(ScratchEntry {
            job_id: "earlier".into(),
            child_name: "stuck".into(),
            path: stuck,
            parent: None,
            expected_id: None,
        });
        let mut message =
            json!({"type":"job_request","data":{"output_path":directory.path().join("o.png")}});
        control.prepare("next", &mut message).unwrap();
        assert!(message["data"]["scratch_directory"].is_string());
        control.finish().ok();
    }

    fn record(id: &str, output: &std::path::Path, scratch: &std::path::Path) -> ScratchRecord {
        let scratch_identity = crate::verified_dir::VerifiedDirHandle::open_existing(scratch)
            .ok()
            .map(|handle| handle.identity());
        ScratchRecord {
            id: id.into(),
            output: output.into(),
            scratch: scratch.into(),
            scratch_identity,
        }
    }

    #[test]
    fn a_replaced_scratch_folder_with_mismatched_identity_is_refused() {
        let directory = tempfile::tempdir().unwrap();
        let output = directory.path().join("clip.mp4");
        let ours = directory.path().join(scratch_name());
        fs::create_dir(&ours).unwrap();
        let original = record("job", &output, &ours);
        assert!(original.scratch_identity.is_some());
        // Replace the directory at the same path with a brand-new directory holding user data.
        // Moving the original aside keeps its inode/file-index live so the replacement gets a fresh one.
        let moved_aside = directory.path().join("moved-aside-scratch");
        fs::rename(&ours, &moved_aside).unwrap();
        fs::create_dir(&ours).unwrap();
        fs::write(ours.join("keep.txt"), b"important").unwrap();
        // Also verify a record missing any identity is refused while the folder exists.
        let unverified = ScratchRecord {
            scratch_identity: None,
            ..original.clone()
        };
        let worker = crate::state::WorkerControl::default();
        assert!(sweep_scratch(&[original], &worker).is_empty());
        assert!(sweep_scratch(&[unverified], &worker).is_empty());
        assert_eq!(fs::read(ours.join("keep.txt")).unwrap(), b"important");
    }

    fn scratch_name() -> String {
        format!(".localsr-job-{}", Uuid::new_v4())
    }

    #[test]
    fn only_the_recorded_scratch_folder_is_swept() {
        let directory = tempfile::tempdir().unwrap();
        let output = directory.path().join("clip.mp4");
        let ours = directory.path().join(scratch_name());
        fs::create_dir(&ours).unwrap();
        fs::write(ours.join("frame-000001.png"), b"partial frame").unwrap();
        // Folders that look like ours but were not recorded for a job stay, whoever
        // made them.
        let keep = [
            directory.path().join(".localsr-job-not-an-id"),
            directory.path().join("holiday"),
            directory.path().join(scratch_name()),
        ];
        for folder in &keep {
            fs::create_dir(folder).unwrap();
            fs::write(folder.join("file"), b"x").unwrap();
        }
        let done = sweep_scratch(
            &[record("job", &output, &ours)],
            &crate::state::WorkerControl::default(),
        );
        assert_eq!(done, ["job"]);
        assert!(!ours.exists());
        assert!(keep.iter().all(|folder| folder.join("file").is_file()));
    }

    #[test]
    fn a_recorded_name_that_the_dispatcher_could_not_have_made_is_refused() {
        let directory = tempfile::tempdir().unwrap();
        let other = tempfile::tempdir().unwrap();
        let output = directory.path().join("clip.mp4");
        let worker = crate::state::WorkerControl::default();
        let holiday = directory.path().join("holiday");
        let elsewhere = other.path().join(scratch_name());
        let nested = directory.path().join("sub").join(scratch_name());
        for folder in [&holiday, &elsewhere, &nested] {
            fs::create_dir_all(folder).unwrap();
            fs::write(folder.join("file"), b"x").unwrap();
        }
        let records: Vec<ScratchRecord> = [&holiday, &elsewhere, &nested]
            .iter()
            .map(|folder| record("job", &output, folder))
            .collect();
        for one in &records {
            assert!(sweep_scratch(std::slice::from_ref(one), &worker).is_empty());
        }
        for folder in [&holiday, &elsewhere, &nested] {
            assert!(folder.join("file").is_file());
        }
    }

    #[test]
    fn a_folder_that_is_gone_counts_as_swept() {
        let directory = tempfile::tempdir().unwrap();
        let output = directory.path().join("clip.mp4");
        let gone = directory.path().join(scratch_name());
        let done = sweep_scratch(
            &[record("job", &output, &gone)],
            &crate::state::WorkerControl::default(),
        );
        assert_eq!(done, ["job"]);
    }

    #[test]
    fn nothing_is_swept_while_an_engine_of_this_instance_runs() {
        let directory = tempfile::tempdir().unwrap();
        let output = directory.path().join("clip.mp4");
        let ours = directory.path().join(scratch_name());
        fs::create_dir(&ours).unwrap();
        fs::write(ours.join("frame"), b"in use").unwrap();
        let worker = crate::state::WorkerControl::default();
        worker.pid.store(4242, std::sync::atomic::Ordering::SeqCst);
        assert!(sweep_scratch(&[record("job", &output, &ours)], &worker).is_empty());
        assert!(ours.join("frame").is_file());
    }

    #[cfg(unix)]
    #[test]
    fn a_redirected_output_folder_or_scratch_folder_is_refused() {
        use std::os::unix::fs::symlink;

        let directory = tempfile::tempdir().unwrap();
        let worker = crate::state::WorkerControl::default();
        // The output's folder was replaced by a link to another folder.
        let real = directory.path().join("real");
        fs::create_dir(&real).unwrap();
        let name = scratch_name();
        fs::create_dir(real.join(&name)).unwrap();
        fs::write(real.join(&name).join("file"), b"x").unwrap();
        let link = directory.path().join("out");
        symlink(&real, &link).unwrap();
        let swept = sweep_scratch(
            &[record("job", &link.join("clip.mp4"), &link.join(&name))],
            &worker,
        );
        assert!(swept.is_empty());
        assert!(real.join(&name).join("file").is_file());
        // The scratch folder itself is a link to a folder of the user's.
        let precious = directory.path().join("precious");
        fs::create_dir(&precious).unwrap();
        fs::write(precious.join("file"), b"keep").unwrap();
        let folder = directory.path().join("folder");
        fs::create_dir(&folder).unwrap();
        let name = scratch_name();
        symlink(&precious, folder.join(&name)).unwrap();
        let swept = sweep_scratch(
            &[record("job", &folder.join("clip.mp4"), &folder.join(&name))],
            &worker,
        );
        assert!(swept.is_empty());
        assert!(precious.join("file").is_file());
    }

    #[test]
    fn a_member_without_a_scratch_folder_ends_the_batch_before_it() {
        let directory = tempfile::tempdir().unwrap();
        let at = |name: &str| directory.path().join(name);
        let mut message = json!({"type":"image_batch_request", "data":{"jobs":[
            {"job_id":"a", "output_path":at("a.png")},
            {"job_id":"b", "output_path":at("b.png")},
            {"job_id":"c", "output_path":at("gone/c.png")},
            {"job_id":"d", "output_path":at("d.png")}
        ]}});
        let mut control = Cancellation::default();
        control.prepare("a", &mut message).unwrap();
        // The photos before it still run together; c and later wait in the queue.
        assert_eq!(control.job_ids, ["a", "b"]);
        let jobs = message["data"]["jobs"].as_array().unwrap();
        assert_eq!(jobs.len(), 2);
        assert!(PathBuf::from(jobs[1]["scratch_directory"].as_str().unwrap()).is_dir());
        control.finish().unwrap();

        let mut message = json!({"type":"image_batch_request", "data":{"jobs":[
            {"job_id":"a", "output_path":at("a.png")},
            {"job_id":"b", "output_path":at("gone/b.png")}
        ]}});
        control.prepare("a", &mut message).unwrap();
        // One photo left is an ordinary job request.
        assert_eq!(message["type"], "job_request");
        assert_eq!(message["data"]["job_id"], "a");
        assert!(message["data"]["scratch_directory"].is_string());
        assert_eq!(control.job_ids, ["a"]);
        control.finish().unwrap();

        let mut message = json!({"type":"image_batch_request", "data":{"jobs":[
            {"job_id":"a", "output_path":at("gone/a.png")},
            {"job_id":"b", "output_path":at("b.png")}
        ]}});
        assert!(control.prepare("a", &mut message).is_err());
        assert!(control.job_ids.is_empty());
    }

    #[test]
    fn hfs_renaming_output_folder_during_job_still_removes_scratch_folder() {
        let root = tempfile::tempdir().unwrap();
        let canonical_root = fs::canonicalize(root.path()).unwrap();
        let out_dir = canonical_root.join("out_before");
        let renamed_dir = canonical_root.join("out_renamed");
        fs::create_dir(&out_dir).unwrap();

        let mut message = json!({
            "type": "job_request",
            "data": {"job_id": "job-1", "output_path": out_dir.join("res.png")}
        });
        let mut control = Cancellation::default();
        control.prepare("job-1", &mut message).unwrap();
        let scratch = PathBuf::from(message["data"]["scratch_directory"].as_str().unwrap());
        let scratch_name = scratch.file_name().unwrap().to_os_string();
        fs::write(scratch.join("localsr-output-test.dat"), b"memmap").unwrap();

        fs::rename(&out_dir, &renamed_dir).unwrap();
        assert!(renamed_dir.join(&scratch_name).is_dir());

        control.finish_member("job-1").unwrap();
        assert!(
            !renamed_dir.join(&scratch_name).exists(),
            "scratch folder stayed in renamed output folder"
        );
    }

    #[cfg(unix)]
    #[test]
    fn hfs_readonly_or_missing_output_folder_reports_plain_error_naming_folder() {
        use std::os::unix::fs::PermissionsExt;

        let root = tempfile::tempdir().unwrap();
        let canonical_root = fs::canonicalize(root.path()).unwrap();
        let ro_dir = canonical_root.join("readonly_exports");
        fs::create_dir(&ro_dir).unwrap();
        fs::set_permissions(&ro_dir, fs::Permissions::from_mode(0o555)).unwrap();

        let mut ro_msg = json!({
            "type": "job_request",
            "data": {"job_id": "job-ro", "output_path": ro_dir.join("res.png")}
        });
        let mut control = Cancellation::default();
        let ro_err = control
            .prepare("job-ro", &mut ro_msg)
            .unwrap_err()
            .to_string();
        fs::set_permissions(&ro_dir, fs::Permissions::from_mode(0o755)).unwrap();

        assert!(
            ro_err.contains(&ro_dir.to_string_lossy().into_owned()),
            "error did not name folder: {ro_err}"
        );
        assert!(!ro_err.contains(".localsr-job-"), "{ro_err}");
        assert!(!ro_err.contains("os error"), "{ro_err}");

        let gone_dir = canonical_root.join("deleted_exports");
        let mut gone_msg = json!({
            "type": "job_request",
            "data": {"job_id": "job-gone", "output_path": gone_dir.join("res.png")}
        });
        let gone_err = control
            .prepare("job-gone", &mut gone_msg)
            .unwrap_err()
            .to_string();
        assert!(
            gone_err.contains(&gone_dir.to_string_lossy().into_owned()),
            "error did not name missing folder: {gone_err}"
        );
        assert!(!gone_err.contains(".localsr-job-"), "{gone_err}");
        assert!(!gone_err.contains("os error"), "{gone_err}");
    }
}
