//! Saved results of one media item, as the preview's result choosers list them.
//!
//! Everything here is read from the job rows. The worker request says which
//! models and settings ran; the separate `ui_json` column says which quality,
//! content and recipe the user had chosen when the job was queued. Older jobs
//! have no `ui_json` and report `ui: None` ("Settings unavailable").

use std::path::Path;

use serde::{Deserialize, Serialize};
use serde_json::Value;

use crate::types::CatalogManifest;

/// Refuse a result that is a link, or that sits below one. A result is a file the
/// engine wrote under a resolved output folder, so its recorded path is already its
/// real path; one that no longer is (the file or a folder above it became a link) could
/// lead anywhere, and resolving it would authorize its target. A file with a second
/// name could be another file the engine never wrote. A path that does not exist is
/// not a link.
pub fn ensure_not_linked(path: &Path) -> crate::error::AppResult<()> {
    use unicode_normalization::UnicodeNormalization;

    let refused = || crate::error::AppError::Validation("output path was not authorized".into());
    let Ok(info) = std::fs::symlink_metadata(path) else {
        return Ok(());
    };
    if info.file_type().is_symlink() {
        return Err(refused());
    }
    let Ok(canonical) = std::fs::canonicalize(path) else {
        return Err(refused());
    };
    if canonical != path {
        let plain_ancestors = path.components().all(|c| {
            !matches!(
                c,
                std::path::Component::CurDir | std::path::Component::ParentDir
            )
        }) && path.ancestors().all(|ancestor| {
            std::fs::symlink_metadata(ancestor).is_ok_and(|meta| !meta.file_type().is_symlink())
        });
        let same_nfd = plain_ancestors
            && path.components().count() == canonical.components().count()
            && path.components().zip(canonical.components()).all(|(a, b)| {
                a == b
                    || match (a.as_os_str().to_str(), b.as_os_str().to_str()) {
                        (Some(left), Some(right)) => left.nfd().eq(right.nfd()),
                        _ => false,
                    }
            });
        if !same_nfd {
            return Err(refused());
        }
    }
    #[cfg(unix)]
    {
        use std::os::unix::fs::MetadataExt;
        if info.is_file() && info.nlink() != 1 {
            return Err(refused());
        }
    }
    Ok(())
}

pub(crate) fn is_sequence_result(path: &Path) -> bool {
    path.extension()
        .is_some_and(|extension| extension == "frames")
        && path.is_dir()
}

/// The columns `summary_from_row` reads, in its order.
pub const SUMMARY_COLUMNS: &str =
    "jobs.id, jobs.updated_at, jobs.status, jobs.output_path, jobs.error, jobs.elapsed_seconds, jobs.request_json, jobs.ui_json, media.fps, media.duration_seconds, jobs.partial_json";
/// The tables `SUMMARY_COLUMNS` reads: a job whose media row is gone still lists (fps and duration NULL).
pub const SUMMARY_FROM: &str = "jobs LEFT JOIN media ON media.id = jobs.media_id";
/// How many columns `SUMMARY_COLUMNS` has: a query that appends its own reads them after.
pub const SUMMARY_COLUMN_COUNT: usize = 11;

/// One fix skipped during a job, with its label and reason (W-12).
#[derive(Clone, Debug, Default, Deserialize, Serialize, PartialEq, Eq)]
pub struct SkippedStep {
    pub step: String,
    pub reason: String,
}

/// Host-only labels recorded when a job is queued. They never enter the worker
/// request, so the protocol and the timing profile stay as they were.
#[derive(Clone, Debug, Default, Deserialize, Serialize, PartialEq)]
pub struct ResultUi {
    #[serde(default)]
    pub quality: String,
    #[serde(default)]
    pub content: String,
    #[serde(default)]
    pub recipe_name: String,
    #[serde(default)]
    pub fixes: Vec<String>,
    /// The result went to an output folder a launch asked for (`run_report.rs`); a retry
    /// never goes there again.
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub launch_folder: bool,
    /// The job was one of a model trial's ("Try others"), listed with the kind `trial`.
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub trial: bool,
    /// Fixes skipped at run time with their reasons (W-12).
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub skipped: Vec<SkippedStep>,
    /// Steps dropped before start (e.g. unpainted `repair`) so `JobStep` can mark them
    /// `skipped_before_start: true` without sending them to the engine (C14).
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub skipped_before_start: Vec<String>,
}

#[derive(Clone, Debug, Serialize, PartialEq)]
pub struct ResultStage {
    pub kind: String,
    pub model_id: String,
    pub model_label: String,
}

#[derive(Clone, Debug, Serialize)]
pub struct ResultSummary {
    pub job_id: String,
    /// When the job reached this status (milliseconds since the epoch).
    pub completed_at: i64,
    /// completed, failed, cancelled or interrupted.
    pub status: String,
    /// upscale, restore, edit or video.
    pub kind: String,
    pub output_path: String,
    pub output_name: String,
    /// Current file size in bytes, or 0 when unavailable.
    pub size_bytes: u64,
    /// Completed and its file exists now.
    pub available: bool,
    pub model_id: String,
    pub model_label: String,
    #[serde(skip)]
    pub checkpoint_filename: String,
    pub output_duration_seconds: f64,
    pub output_fps: f64,
    #[serde(default)]
    pub partial: bool,
    #[serde(default)]
    pub kept_seconds: f64,
    /// Frames of a kept video part (exact, read from the file).
    #[serde(default)]
    pub kept_frames: u64,
    /// The finished tiles of a kept photo part, [x, y, width, height] in its pixels.
    #[serde(default)]
    pub finished_tiles: Vec<[u64; 4]>,
    #[serde(default)]
    pub total_tiles: u64,
    /// The recorded output scale; 0 when the request has none (Edit).
    pub scale: u64,
    /// The written instruction of an Edit; empty for other kinds.
    pub prompt: String,
    /// The longest output edge an Edit was asked for; 0 for other kinds.
    pub max_dimension: u64,
    /// Whether an Edit ran on a painted mask.
    #[serde(default)]
    pub masked: bool,
    /// How many reference images an Edit used; 0 for other kinds or edits without references.
    #[serde(default)]
    pub references: u64,
    /// Every recorded stage, the primary model included.
    pub stages: Vec<ResultStage>,
    /// Completion notes (such as a skipped fix) or the failure reason.
    pub notes: String,
    /// Fixes skipped during the run, each with its label and reason (W-12).
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub skipped: Vec<SkippedStep>,
    /// Run time, including model loading and saving; 0 when unknown.
    pub elapsed_seconds: f64,
    /// Device and Neural Engine preference recorded in the request, not the actual route.
    pub device: String,
    pub neural_engine: bool,
    /// Actual tiled devices reported by a job that used automatic CPU fallback.
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub actual_devices: Vec<String>,
    pub ui: Option<ResultUi>,
    /// The result of a run of a part of a video (`start_jobs` with a `video_range`): a clip in
    /// the cache that previews the settings, not a result of the video itself. It is left out of
    /// the counts and the default result below.
    #[serde(default)]
    pub section: bool,
}

#[derive(Clone, Debug, Serialize)]
pub struct MediaResults {
    pub media_id: String,
    /// Finished attempts, newest first: completed ones and those that failed,
    /// were cancelled or were interrupted.
    pub results: Vec<ResultSummary>,
    /// All finished attempts of this media, also those beyond this page.
    pub total_count: u64,
    pub completed_count: u64,
    /// Completed results whose file exists.
    pub available_count: u64,
    /// The newest completed result whose file exists.
    pub default_result_id: Option<String>,
    /// Pass as `before` for the next page; None on the last page.
    pub next_before: Option<String>,
}

/// Whether a recorded request ran a part of a video: only a section sends a frame range.
pub fn is_section_request(request: &Value) -> bool {
    let data = &request["data"];
    data["start_frame"].is_number() || data["end_frame"].is_number()
}

/// `is_section_request` on the stored text, reading only the two frame fields instead of
/// building the whole request tree. Text that is not a JSON object is no section. (The probes
/// are map visitors on purpose: a derived struct would also accept a JSON array.)
pub fn is_section_json(request: &str) -> bool {
    use serde::de::{Deserializer, IgnoredAny, MapAccess, Visitor};

    struct Frames(bool);
    struct Probe(bool);

    struct FramesVisitor;
    impl<'de> Visitor<'de> for FramesVisitor {
        type Value = Frames;
        fn expecting(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
            f.write_str("an object")
        }
        fn visit_map<A: MapAccess<'de>>(self, mut map: A) -> Result<Frames, A::Error> {
            // The last of a repeated key wins, as in `serde_json::Value`.
            let (mut start, mut end) = (false, false);
            while let Some(key) = map.next_key::<String>()? {
                match key.as_str() {
                    "start_frame" => start = map.next_value::<Value>()?.is_number(),
                    "end_frame" => end = map.next_value::<Value>()?.is_number(),
                    _ => {
                        map.next_value::<IgnoredAny>()?;
                    }
                }
            }
            Ok(Frames(start || end))
        }
    }
    impl<'de> serde::Deserialize<'de> for Frames {
        fn deserialize<D: Deserializer<'de>>(deserializer: D) -> Result<Self, D::Error> {
            deserializer.deserialize_map(FramesVisitor)
        }
    }

    struct ProbeVisitor;
    impl<'de> Visitor<'de> for ProbeVisitor {
        type Value = Probe;
        fn expecting(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
            f.write_str("an object")
        }
        fn visit_map<A: MapAccess<'de>>(self, mut map: A) -> Result<Probe, A::Error> {
            let mut section = false;
            while let Some(key) = map.next_key::<String>()? {
                if key == "data" {
                    // A `data` that is no object stops the read: no section (as `Value` has no
                    // frame fields there either).
                    section = map.next_value::<Option<Frames>>()?.is_some_and(|f| f.0);
                } else {
                    map.next_value::<IgnoredAny>()?;
                }
            }
            Ok(Probe(section))
        }
    }
    impl<'de> serde::Deserialize<'de> for Probe {
        fn deserialize<D: Deserializer<'de>>(deserializer: D) -> Result<Self, D::Error> {
            deserializer.deserialize_map(ProbeVisitor)
        }
    }
    serde_json::from_str::<Probe>(request).is_ok_and(|probe| probe.0)
}

/// The primary model of a recorded request: its id and a fallback label.
pub fn request_model(request: &Value) -> (String, String) {
    let data = &request["data"];
    let model_path = data["model_path"].as_str().unwrap_or_default();
    let stages = data["stages"].as_array();
    let primary = stages.and_then(|stages| {
        stages
            .iter()
            .find(|stage| !model_path.is_empty() && stage["model_path"] == model_path)
            .or_else(|| {
                stages
                    .iter()
                    .rev()
                    .find(|stage| matches!(stage["kind"].as_str(), Some("upscale" | "restore")))
            })
            .or_else(|| stages.last())
    });
    let id = primary
        .and_then(|stage| stage["model_id"].as_str())
        .or_else(|| data["model_id"].as_str())
        // A video engine job names its engine here and carries no image model.
        .or_else(|| data["video_model_id"].as_str())
        .or_else(|| data["interpolation_model_id"].as_str())
        .or_else(|| {
            data["audio_denoise"]
                .as_bool()
                .filter(|active| *active)
                .and_then(|_| data["audio_denoise_model_id"].as_str())
        })
        .filter(|id| !id.is_empty())
        .unwrap_or_default()
        .to_owned();
    let label = if id.is_empty() || id == "__custom__" {
        Path::new(model_path)
            .file_stem()
            .and_then(|name| name.to_str())
            .filter(|name| !name.is_empty())
            .map(str::to_owned)
            .unwrap_or_else(|| {
                let is_video = request["type"].as_str() == Some("video_job_request");
                if !is_video {
                    let steps = crate::steps::registry();
                    let names: Vec<&str> = stages
                        .into_iter()
                        .flatten()
                        .filter_map(|stage| {
                            stage["step"]
                                .as_str()
                                .and_then(|step_id| steps.step(step_id))
                                .or_else(|| {
                                    stage["kind"].as_str().and_then(|kind| {
                                        steps.step_for_stage(kind, stage["fix"].as_str())
                                    })
                                })
                                .map(|step| step.label.as_str())
                                .filter(|label| !label.is_empty())
                        })
                        .collect();
                    if !names.is_empty() {
                        return names.join(" + ");
                    }
                }
                if data["deflicker"].as_bool() == Some(true) {
                    "De-flicker".into()
                } else if is_video && data["output_scale"].as_u64() == Some(1) {
                    "Video".into()
                } else {
                    "Unknown model".into()
                }
            })
    } else {
        id.clone()
    };
    (id, label)
}

/// The words a queue row shows for a job (EQ H-8): an edit's instruction with its white space
/// made single, cut to 40 characters with "…" when it was longer; else the kind of work,
/// "Upscale 4×" with its scale, "Restore" or "Video".
pub fn job_label(request: &Value, kind: &str) -> String {
    const EDIT_LABEL_CHARACTERS: usize = 40;
    match kind {
        "edit" => {
            let words = request["data"]["prompt"]
                .as_str()
                .unwrap_or_default()
                .split_whitespace()
                .collect::<Vec<_>>()
                .join(" ");
            if words.chars().count() <= EDIT_LABEL_CHARACTERS {
                words
            } else {
                let cut: String = words.chars().take(EDIT_LABEL_CHARACTERS).collect();
                format!("{}…", cut.trim_end())
            }
        }
        "video" => "Video".into(),
        "restore" => "Restore".into(),
        _ => match request["data"]["output_scale"].as_u64() {
            Some(scale) if scale >= 2 => format!("Upscale {scale}×"),
            _ => "Upscale".into(),
        },
    }
}

pub fn request_kind(request: &Value) -> &'static str {
    match request["type"].as_str() {
        Some("edit_job_request") => "edit",
        Some("video_job_request") => "video",
        _ => {
            let primary = request_model(request).0;
            let stages = request["data"]["stages"].as_array();
            let restores =
                stages.into_iter().flatten().any(|stage| {
                    stage["kind"] == "restore" && stage["model_id"] == primary.as_str()
                }) || (request["data"]["output_scale"].as_u64() == Some(1)
                    && stages.is_some_and(|list| {
                        let steps = crate::steps::registry();
                        list.iter().all(|stage| {
                            stage["kind"]
                                .as_str()
                                .is_some_and(|kind| steps.is_fix_stage_kind(kind))
                        })
                    }));
            if restores {
                "restore"
            } else {
                "upscale"
            }
        }
    }
}

/// The name the library shows for a catalog model, without its role suffix.
pub fn catalog_label(catalog: &CatalogManifest, model_id: &str) -> Option<String> {
    let Some(model) = catalog
        .models
        .iter()
        .find(|model| model.model_id == model_id)
    else {
        // Video engines, frame-interpolation, audio and photo bundles: the name before the
        // role suffix (`SeedVR2-3B — Labs` reads `SeedVR2-3B`, as in the window).
        return crate::catalog::bundles(catalog)
            .find(|model| model.model_id == model_id)
            .map(|model| {
                model
                    .name
                    .split(" — ")
                    .next()
                    .unwrap_or(&model.name)
                    .to_owned()
            })
            .or_else(|| {
                crate::catalog::retired_model(model_id).map(|model| model.display_name.to_owned())
            });
    };
    if !model.display_name.is_empty() {
        return Some(model.display_name.clone());
    }
    let name = model.name.split(" — ").next().unwrap_or(&model.name);
    Some(
        name.replace(" 4x ", " ×4 ")
            .replace(" 2x ", " ×2 ")
            .replace(" 1x ", " ×1 "),
    )
}

fn video_checkpoint_id<'a>(catalog: &'a CatalogManifest, filename: &str) -> Option<&'a str> {
    if filename.is_empty() {
        return None;
    }
    catalog
        .models
        .iter()
        .find(|model| !model.is_coming_soon() && model.filename == filename)
        .map(|model| model.model_id.as_str())
}

fn video_timing(request: &Value, source_fps: f64, source_duration: f64) -> (f64, f64) {
    if request_kind(request) != "video" {
        return (0.0, 0.0);
    }
    let data = &request["data"];
    let fps = data["fps"]
        .as_f64()
        .filter(|n| *n > 0.0)
        .unwrap_or(source_fps);
    let duration = if data["start_frame"].is_number() || data["end_frame"].is_number() {
        if source_fps <= 0.0 {
            0.0
        } else {
            let start = data["start_frame"].as_u64().unwrap_or(0) as f64 / source_fps;
            let end = data["end_frame"]
                .as_u64()
                .map(|n| (n + 1) as f64 / source_fps)
                .unwrap_or(source_duration);
            if source_duration > 0.0 {
                (end.min(source_duration) - start).max(0.0)
            } else if data["end_frame"].is_number() {
                (end - start).max(0.0)
            } else {
                0.0
            }
        }
    } else {
        source_duration
    };
    let slow_motion = data["slow_motion"].as_bool().unwrap_or(false);
    let interpolation = data["interpolation"].as_str().unwrap_or("off");
    let (duration, output_fps) = if slow_motion && matches!(interpolation, "x2" | "x4") {
        // Slow motion writes the extra frames at the source frame rate (080-list.md:113).
        let factor = if interpolation == "x4" { 4.0 } else { 2.0 };
        (duration * factor, fps)
    } else {
        let output_fps = match interpolation {
            "x2" => fps * 2.0,
            "x4" => fps * 4.0,
            "fps60" if fps > 0.0 && fps < 59.4 => 60.0,
            "fps120" if fps > 0.0 && fps < 118.8 => 120.0,
            _ => fps,
        };
        (duration, output_fps)
    };
    (duration.max(0.0), output_fps.max(0.0))
}

/// Replace model ids with catalog names where the catalog knows them.
pub fn label_summary(catalog: &CatalogManifest, summary: &mut ResultSummary) {
    if summary.kind == "video" && summary.model_id.is_empty() {
        if let Some(id) = video_checkpoint_id(catalog, &summary.checkpoint_filename) {
            summary.model_id = id.to_owned();
        }
    }
    let primary = if summary.kind == "edit" {
        crate::editing::model_name(&summary.model_id)
    } else {
        catalog_label(catalog, &summary.model_id)
    };
    if let Some(label) = primary {
        summary.model_label = label;
    }
    for stage in &mut summary.stages {
        if let Some(label) = catalog_label(catalog, &stage.model_id) {
            stage.model_label = label;
        }
    }
}

/// An Edit has no `ui_json`; its quality (Quick or Best) is read from the request, and only
/// for a model that had the choice.
fn edit_quality(request: &Value, kind: &str) -> Option<ResultUi> {
    if kind != "edit" {
        return None;
    }
    let data = &request["data"];
    let quality = crate::editing::result_quality(
        data["model_id"].as_str().unwrap_or_default(),
        data["speed"].as_str(),
    );
    (!quality.is_empty()).then(|| ResultUi {
        quality: quality.into(),
        ..ResultUi::default()
    })
}

/// A field only an Edit request carries; the default for any other kind.
fn edit_field<T: Default>(request: &Value, name: &str, read: impl Fn(&Value) -> Option<T>) -> T {
    if request_kind(request) != "edit" {
        return T::default();
    }
    read(&request["data"][name]).unwrap_or_default()
}

fn stage_label(id: &str, path: Option<&str>) -> String {
    if id == "__custom__" {
        if let Some(stem) = path
            .and_then(|value| Path::new(value).file_stem())
            .and_then(|name| name.to_str())
            .filter(|name| !name.is_empty())
        {
            return stem.to_owned();
        }
    }
    if id.is_empty() {
        "Unknown model".into()
    } else {
        id.to_owned()
    }
}

fn request_stages(request: &Value) -> Vec<ResultStage> {
    let data = &request["data"];
    let mut stages: Vec<ResultStage> = data["stages"]
        .as_array()
        .into_iter()
        .flatten()
        .map(|stage| {
            let id = stage["model_id"].as_str().unwrap_or_default();
            let path = stage["model_path"]
                .as_str()
                .or_else(|| data["model_path"].as_str());
            ResultStage {
                kind: stage["kind"].as_str().unwrap_or_default().to_owned(),
                model_id: id.to_owned(),
                model_label: stage_label(id, path),
            }
        })
        .collect();
    if request["type"].as_str() == Some("video_job_request") {
        if stages.is_empty() {
            if let Some(id) = data["video_model_id"]
                .as_str()
                .filter(|id| !id.is_empty() && *id != "frame_by_frame")
            {
                stages.push(ResultStage {
                    kind: "video".into(),
                    model_id: id.to_owned(),
                    model_label: id.to_owned(),
                });
            }
        }
        let interpolation = data["interpolation"].as_str().unwrap_or("off");
        if !interpolation.is_empty() && interpolation != "off" {
            if let Some(id) = data["interpolation_model_id"]
                .as_str()
                .filter(|id| !id.is_empty())
            {
                let stage = ResultStage {
                    kind: "interpolate".into(),
                    model_id: id.to_owned(),
                    model_label: id.to_owned(),
                };
                if data["interpolation_order"].as_str() == Some("before_upscale") {
                    stages.insert(0, stage);
                } else {
                    stages.push(stage);
                }
            }
        }
        if data["audio_denoise"].as_bool() == Some(true) {
            if let Some(id) = data["audio_denoise_model_id"]
                .as_str()
                .filter(|id| !id.is_empty())
            {
                stages.push(ResultStage {
                    kind: "audio_denoise".into(),
                    model_id: id.to_owned(),
                    model_label: id.to_owned(),
                });
            }
        }
    }
    stages
}

const MAX_FILE_NAME_BYTES: usize = 255;

fn fit_partial_stem<'a>(stem: &'a str, ending: &str) -> &'a str {
    use unicode_normalization::UnicodeNormalization;

    let mut end = MAX_FILE_NAME_BYTES
        .saturating_sub(ending.len())
        .min(stem.len());
    while !stem.is_char_boundary(end) {
        end -= 1;
    }
    let byte_trimmed = &stem[..end];
    let nfd_ending_units: usize = ending.nfd().map(char::len_utf16).sum();
    let unit_limit = MAX_FILE_NAME_BYTES.saturating_sub(nfd_ending_units);
    let mut nfd_units = 0usize;
    for (index, ch) in byte_trimmed.char_indices() {
        nfd_units += ch.nfd().map(char::len_utf16).sum::<usize>();
        if nfd_units > unit_limit {
            return &byte_trimmed[..index];
        }
    }
    byte_trimmed
}

fn partial_extension_with_dot(path: &Path) -> String {
    match path.extension().and_then(|ext| ext.to_str()) {
        Some(ext) if !ext.is_empty() => format!(".{ext}"),
        _ => String::new(),
    }
}

/// Whether `head` is the stem the engine gives a kept part of `stem` that ends in `ending`
/// beside `requested` (`output_publish.fit_output_stem`): cut to the file-name limit, then,
/// where Windows' classic `path_limit` applies, to the room the folder leaves in the path
/// (`commands::path_room`, the rule the host's own result name follows). The engine makes
/// no path cut where Windows long paths are on, so the name cut only to the file-name limit
/// is the engine's as well.
fn is_engine_partial_stem(
    requested: &Path,
    stem: &str,
    ending: &str,
    head: &str,
    path_limit: Option<usize>,
) -> bool {
    let named = fit_partial_stem(stem, ending);
    if head == named {
        return true;
    }
    let (Some(limit), Some(folder)) = (path_limit, requested.parent()) else {
        return false;
    };
    let room =
        crate::commands::path_room(folder, limit).saturating_sub(ending.encode_utf16().count());
    head == crate::commands::fit_stem_units(named, room)
}

pub(crate) fn partial_output_seconds(requested: &Path, reported: &Path) -> Option<u64> {
    partial_output_seconds_within(requested, reported, crate::commands::platform_path_limit())
}

fn partial_output_seconds_within(
    requested: &Path,
    reported: &Path,
    path_limit: Option<usize>,
) -> Option<u64> {
    if requested.parent() != reported.parent() || requested.extension() != reported.extension() {
        return None;
    }
    let (Some(stem), Some(name)) = (
        requested.file_stem().and_then(|s| s.to_str()),
        reported.file_stem().and_then(|s| s.to_str()),
    ) else {
        return None;
    };
    let (head, duration) = name.rsplit_once("_partial_")?;
    let suffix = partial_extension_with_dot(requested);
    let ending = format!("_partial_{duration}{suffix}");
    if !is_engine_partial_stem(requested, stem, &ending, head, path_limit) {
        return None;
    }
    parse_minutes_seconds(without_copy_number(duration), 'm', 's')
}

/// `<name>_partial.<ext>` or `<name>_partial-N.<ext>` beside the requested photo: where the
/// engine saves the finished tiles of a stopped photo (`partial_image.partial_output_path`).
pub(crate) fn is_partial_photo_output(requested: &Path, reported: &Path) -> bool {
    is_partial_photo_output_within(requested, reported, crate::commands::platform_path_limit())
}

fn is_partial_photo_output_within(
    requested: &Path,
    reported: &Path,
    path_limit: Option<usize>,
) -> bool {
    if requested.parent() != reported.parent() || requested.extension() != reported.extension() {
        return false;
    }
    let (Some(stem), Some(name)) = (
        requested.file_stem().and_then(|s| s.to_str()),
        reported.file_stem().and_then(|s| s.to_str()),
    ) else {
        return false;
    };
    let Some((head, rest)) = name.rsplit_once("_partial") else {
        return false;
    };
    if !(rest.is_empty() || without_copy_number(rest).is_empty()) {
        return false;
    }
    let suffix = partial_extension_with_dot(requested);
    let ending = format!("_partial{rest}{suffix}");
    is_engine_partial_stem(requested, stem, &ending, head, path_limit)
}

/// Drops the `-N` the engine appends when a kept part's name is already taken.
fn without_copy_number(text: &str) -> &str {
    match text.rsplit_once('-') {
        Some((head, number))
            if !number.is_empty() && number.bytes().all(|c| c.is_ascii_digit()) =>
        {
            head
        }
        _ => text,
    }
}

fn parse_minutes_seconds(text: &str, sep: char, suffix: char) -> Option<u64> {
    let body = if suffix == '\0' {
        text
    } else {
        text.strip_suffix(suffix)?
    };
    let (minutes, seconds) = body.split_once(sep)?;
    if minutes.is_empty()
        || !minutes.bytes().all(|c| c.is_ascii_digit())
        || seconds.len() != 2
        || !seconds.bytes().all(|c| c.is_ascii_digit())
    {
        return None;
    }
    let minutes = minutes.parse::<u64>().ok()?;
    let seconds = seconds.parse::<u64>().ok()?;
    if seconds >= 60 {
        return None;
    }
    Some(minutes.saturating_mul(60).saturating_add(seconds))
}

fn stopped_kept_seconds(notes: &str) -> Option<u64> {
    let rest = notes.strip_prefix("Stopped, kept ")?;
    let time = rest.split(['.', ' ']).next()?;
    parse_minutes_seconds(time, ':', '\0')
}

/// An automatic Remove objects step that filled every object with Classic ran no model, so
/// its stage loses the model the request named (MI-GAN or a generative bundle) and the result
/// is labelled as an explicit Classic removal is.
fn without_unused_removal_model(request: &mut Value, kept: &Value) {
    if kept["remove_method"].as_str() != Some("classic") {
        return;
    }
    let Some(data) = request.get_mut("data").and_then(Value::as_object_mut) else {
        return;
    };
    let mut unused_paths = Vec::new();
    let stages = data.get_mut("stages").and_then(Value::as_array_mut);
    for stage in stages
        .into_iter()
        .flatten()
        .filter_map(Value::as_object_mut)
    {
        if stage.get("kind").and_then(Value::as_str) == Some("remove") {
            stage.remove("model_id");
            if let Some(Value::String(path)) = stage.remove("model_path") {
                unused_paths.push(path);
            }
        }
    }
    if data
        .get("model_path")
        .and_then(Value::as_str)
        .is_some_and(|path| !path.is_empty() && unused_paths.iter().any(|unused| unused == path))
    {
        data.insert("model_path".into(), Value::String(String::new()));
    }
}

pub fn summary_from_row(row: &rusqlite::Row<'_>) -> rusqlite::Result<ResultSummary> {
    let mut request: Value = serde_json::from_str(&row.get::<_, String>(6)?).unwrap_or_default();
    // Recorded when a stop kept the finished part (worker.rs partial_record), or with facts
    // about a whole result; older rows and queries without the column have none.
    let kept: Value = row
        .get::<_, Option<String>>(10)
        .ok()
        .flatten()
        .filter(|text| !text.is_empty())
        .and_then(|text| serde_json::from_str(&text).ok())
        .unwrap_or(Value::Null);
    without_unused_removal_model(&mut request, &kept);
    let data = &request["data"];
    let status: String = row.get(2)?;
    let output_path: String = row.get(3)?;
    let notes: String = row.get(4)?;
    let kind = request_kind(&request);
    let resized_only = kind != "video" && notes.contains("no model ran.");
    let (model_id, model_label) = if resized_only {
        (String::new(), "Resized".into())
    } else {
        request_model(&request)
    };
    let ui_json: String = row.get(7)?;
    let (output_duration_seconds, output_fps) = video_timing(
        &request,
        row.get::<_, Option<f64>>(8)?.unwrap_or(0.0),
        row.get::<_, Option<f64>>(9)?.unwrap_or(0.0),
    );
    let partial_seconds = if kind == "video" && status == "completed" && !output_path.is_empty() {
        data["output_video_path"]
            .as_str()
            .filter(|path| !path.is_empty())
            .and_then(|requested| {
                partial_output_seconds(Path::new(requested), Path::new(&output_path))
            })
            .or_else(|| stopped_kept_seconds(&notes))
    } else {
        None
    };
    let finished_tiles: Vec<[u64; 4]> = kept["finished_tiles"]
        .as_array()
        .map(|tiles| {
            tiles
                .iter()
                .filter_map(|tile| {
                    let values: Vec<u64> =
                        tile.as_array()?.iter().filter_map(Value::as_u64).collect();
                    <[u64; 4]>::try_from(values).ok()
                })
                .collect()
        })
        .unwrap_or_default();
    let total_tiles = kept["total_tiles"].as_u64().unwrap_or(0);
    let recorded_seconds = kept["kept_seconds"].as_f64().filter(|s| *s > 0.0);
    let output_duration_seconds = kept["output_duration_seconds"]
        .as_f64()
        .filter(|s| s.is_finite() && *s > 0.0)
        .unwrap_or(output_duration_seconds);
    // One stat per row: it answers both "is it a file" and the size.
    let output_info = if output_path.is_empty() {
        None
    } else {
        std::fs::metadata(&output_path).ok()
    };
    let ui: Option<ResultUi> = {
        let mut ui: Option<ResultUi> = if ui_json.is_empty() {
            edit_quality(&request, kind)
        } else {
            serde_json::from_str(&ui_json).ok()
        };
        if resized_only {
            if let Some(ui) = &mut ui {
                ui.quality.clear();
            }
        }
        ui
    };
    let skipped = ui.as_ref().map(|u| u.skipped.clone()).unwrap_or_default();
    Ok(ResultSummary {
        job_id: row.get(0)?,
        completed_at: row.get(1)?,
        available: status == "completed"
            && !output_path.is_empty()
            && (output_info.as_ref().is_some_and(std::fs::Metadata::is_file)
                || (data["container"] == "sequence"
                    && is_sequence_result(Path::new(&output_path)))),
        status,
        kind: kind.into(),
        output_name: Path::new(&output_path)
            .file_name()
            .and_then(|name| name.to_str())
            .unwrap_or_default()
            .to_owned(),
        size_bytes: output_info.map_or(0, |m| m.len()),
        output_path,
        model_id,
        model_label,
        checkpoint_filename: Path::new(data["model_path"].as_str().unwrap_or_default())
            .file_name()
            .and_then(|n| n.to_str())
            .unwrap_or_default()
            .to_owned(),
        output_duration_seconds,
        output_fps,
        partial: partial_seconds.is_some()
            || recorded_seconds.is_some()
            || total_tiles > 0
            || kept["steps_left"] == true,
        kept_seconds: recorded_seconds
            .or(partial_seconds.map(|s| s as f64))
            .unwrap_or(0.0),
        kept_frames: kept["kept_frames"].as_u64().unwrap_or(0),
        finished_tiles,
        total_tiles,
        scale: data["output_scale"].as_u64().unwrap_or(0),
        prompt: edit_field(&request, "prompt", |value| {
            value.as_str().map(str::to_owned)
        }),
        max_dimension: edit_field(&request, "max_dimension", Value::as_u64),
        masked: edit_field(&request, "mask_path", |value| {
            value.as_str().map(|path| !path.is_empty())
        }),
        references: edit_field(&request, "reference_paths", |value| {
            value.as_array().map(|paths| paths.len() as u64)
        }),
        stages: if resized_only {
            Vec::new()
        } else {
            request_stages(&request)
        },
        notes,
        skipped,
        elapsed_seconds: row.get(5)?,
        device: data["device"].as_str().unwrap_or_default().to_owned(),
        neural_engine: data["neural_engine"].as_bool().unwrap_or(false),
        actual_devices: serde_json::from_value(kept["actual_devices"].clone()).unwrap_or_default(),
        ui,
        section: is_section_request(&request),
    })
}

#[cfg(test)]
mod tests {
    /// The kept-part names the engine makes on Windows (`tests/test_partial_names_windows.py`
    /// checks the engine against the same file): the host accepts each, also when the name
    /// fills the 260-character path, and refuses a stem cut one character further.
    #[test]
    fn kept_parts_named_by_the_engines_windows_path_rule_are_recognised() {
        use super::{is_partial_photo_output_within, partial_output_seconds_within};
        use std::path::PathBuf;

        let cases: serde_json::Value = serde_json::from_str(include_str!(
            "../../../tests/fixtures/partial_name_cases.json"
        ))
        .unwrap();
        let limit = Some(cases["path_limit"].as_u64().unwrap() as usize);
        let on_this_system = |folder: &str, name: &str| {
            PathBuf::from(folder.replace('\\', std::path::MAIN_SEPARATOR_STR)).join(name)
        };
        for case in cases["cases"].as_array().unwrap() {
            let text = |key: &str| case[key].as_str().unwrap();
            let requested = on_this_system(text("folder"), text("requested"));
            let partial = text("partial");
            let reported = on_this_system(text("folder"), partial);
            let (head, ending) = partial.split_at(partial.rfind("_partial").unwrap());
            let mut shorter = head.to_owned();
            shorter.pop();
            let cut = on_this_system(text("folder"), &format!("{shorter}{ending}"));
            if case["kind"] == "photo" {
                assert!(
                    is_partial_photo_output_within(&requested, &reported, limit),
                    "{}",
                    case["name"]
                );
                assert!(!is_partial_photo_output_within(&requested, &cut, limit));
            } else {
                let seconds = case["seconds"].as_f64().unwrap() as u64;
                assert_eq!(
                    partial_output_seconds_within(&requested, &reported, limit),
                    Some(seconds),
                    "{}",
                    case["name"]
                );
                assert_eq!(partial_output_seconds_within(&requested, &cut, limit), None);
            }
        }
    }

    #[test]
    fn kept_parts_with_a_copy_number_are_recognised() {
        use crate::results::{is_partial_photo_output, partial_output_seconds};
        use std::path::Path;
        let video = Path::new("/out/clip_x4.mp4");
        assert_eq!(
            partial_output_seconds(video, Path::new("/out/clip_x4_partial_0m07s-2.mp4")),
            partial_output_seconds(video, Path::new("/out/clip_x4_partial_0m07s.mp4"))
        );
        assert!(
            partial_output_seconds(video, Path::new("/out/clip_x4_partial_0m07s.mp4")).is_some()
        );
        let photo = Path::new("/out/photo_x4.png");
        assert!(is_partial_photo_output(
            photo,
            Path::new("/out/photo_x4_partial.png")
        ));
        assert!(is_partial_photo_output(
            photo,
            Path::new("/out/photo_x4_partial-3.png")
        ));
        assert!(!is_partial_photo_output(
            photo,
            Path::new("/out/photo_x4_partial.jpg")
        ));
        assert!(!is_partial_photo_output(
            photo,
            Path::new("/elsewhere/photo_x4_partial.png")
        ));
        assert!(!is_partial_photo_output(
            photo,
            Path::new("/out/photo_x4_partialx.png")
        ));
        assert!(!is_partial_photo_output(
            photo,
            Path::new("/out/other_partial.png")
        ));
    }

    #[test]
    fn kept_parts_with_trimmed_long_stems_are_recognised() {
        use crate::results::{is_partial_photo_output, partial_output_seconds};
        use std::path::PathBuf;

        let ascii_stem = "a".repeat(251);
        let photo = PathBuf::from(format!("/out/{ascii_stem}.png"));
        let trimmed_photo = PathBuf::from(format!("/out/{}_partial.png", "a".repeat(243)));
        let trimmed_photo_2 = PathBuf::from(format!("/out/{}_partial-2.png", "a".repeat(241)));
        assert!(is_partial_photo_output(&photo, &trimmed_photo));
        assert!(is_partial_photo_output(&photo, &trimmed_photo_2));
        assert!(!is_partial_photo_output(
            &photo,
            &PathBuf::from(format!("/out/{}_partial.png", "b".repeat(243)))
        ));

        let multi_stem = format!("{}x", "ü".repeat(125)); // 251 UTF-8 bytes
        let multi_photo = PathBuf::from(format!("/out/{multi_stem}.png"));
        let multi_partial = PathBuf::from(format!("/out/{}_partial.png", "ü".repeat(121))); // 242 + 12 = 254 bytes
        assert!(is_partial_photo_output(&multi_photo, &multi_partial));

        let video = PathBuf::from(format!("/out/{ascii_stem}.mp4"));
        let trimmed_video = PathBuf::from(format!("/out/{}_partial_0m12s.mp4", "a".repeat(237)));
        let trimmed_video_2 =
            PathBuf::from(format!("/out/{}_partial_0m12s-2.mp4", "a".repeat(235)));
        assert_eq!(partial_output_seconds(&video, &trimmed_video), Some(12));
        assert_eq!(partial_output_seconds(&video, &trimmed_video_2), Some(12));
        assert_eq!(
            partial_output_seconds(
                &video,
                &PathBuf::from(format!("/out/{}_partial_0m12s.mp4", "b".repeat(237)))
            ),
            None
        );
    }

    #[test]
    fn hfs_partial_stem_matches_engine_on_hfs_nfd_expansion() {
        use crate::results::{is_partial_photo_output, partial_output_seconds};
        use std::path::PathBuf;

        // U+0390 is 2 UTF-8 bytes in NFC, 3 UTF-16 units in NFD (HFS+).
        // 83 * U+0390 + ".png" = 170 UTF-8 bytes, 253 NFD UTF-16 units (fits 255).
        // Adding "_partial.png" (12 units) trims stem to floor((255 - 12) / 3) = 81 * U+0390.
        let req_photo = PathBuf::from(format!("/out/{}.png", "\u{0390}".repeat(83)));
        let rep_photo = PathBuf::from(format!("/out/{}_partial.png", "\u{0390}".repeat(81)));
        assert!(is_partial_photo_output(&req_photo, &rep_photo));

        // Adding "_partial_0m07s.mp4" (18 units) trims stem to floor((255 - 18) / 3) = 79 * U+0390.
        let req_video = PathBuf::from(format!("/out/{}.mp4", "\u{0390}".repeat(83)));
        let rep_video = PathBuf::from(format!("/out/{}_partial_0m07s.mp4", "\u{0390}".repeat(79)));
        assert_eq!(partial_output_seconds(&req_video, &rep_video), Some(7));
    }

    use serde_json::json;

    #[test]
    fn an_edit_result_reads_quick_or_best_only_when_the_model_had_the_choice() {
        let db = rusqlite::Connection::open_in_memory().unwrap();
        let quality = |request: serde_json::Value| {
            db.query_row(
                "SELECT 'job', 1, 'completed', '', '', 1.0, ?1, '', 0.0, 0.0, ''",
                [request.to_string()],
                super::summary_from_row,
            )
            .unwrap()
            .ui
            .map(|ui| ui.quality)
        };
        let qwen = |speed: Option<&str>| {
            let mut data = json!({"model_id": "qwen_edit_2511_q2_k"});
            if let Some(speed) = speed {
                data["speed"] = json!(speed);
            }
            json!({"type": "edit_job_request", "data": data})
        };
        assert_eq!(quality(qwen(Some("lightning"))).as_deref(), Some("quick"));
        assert_eq!(quality(qwen(None)).as_deref(), Some("best"));
        let klein =
            json!({"type": "edit_job_request", "data": {"model_id": "flux2_klein_4b_q4_0"}});
        assert_eq!(quality(klein), None);
        let own = json!({"type": "edit_job_request", "data": {"model_id": "__custom__"}});
        assert_eq!(quality(own), None);
        let upscale = json!({"type": "job_request", "data": {"speed": "lightning"}});
        assert_eq!(quality(upscale), None);
    }

    #[test]
    fn a_kept_part_reports_its_exact_frames_seconds_and_tiles() {
        let db = rusqlite::Connection::open_in_memory().unwrap();
        let read = |request: &str, output: &str, partial: &str| {
            db.query_row(
                "SELECT 'job', 1, 'completed', ?2, '', 0.0, ?1, '', 30.0, 2.0, ?3",
                [request, output, partial],
                super::summary_from_row,
            )
            .unwrap()
        };
        let video =
            r#"{"type":"video_job_request","data":{"output_video_path":"/o/clip_video_4x.mkv"}}"#;
        let kept = read(
            video,
            "/o/clip_video_4x_partial_0m00s.mkv",
            r#"{"kept_seconds":0.074,"kept_frames":2}"#,
        );
        assert!(kept.partial);
        assert_eq!(kept.kept_frames, 2);
        assert!((kept.kept_seconds - 0.074).abs() < 1e-9);
        let photo = r#"{"type":"job_request","data":{"output_path":"/o/p_upscaled_4x.png"}}"#;
        let tiles = read(
            photo,
            "/o/p_upscaled_4x_partial.png",
            r#"{"finished_tiles":[[0,0,512,512],[512,0,512,512]],"total_tiles":6}"#,
        );
        assert!(tiles.partial);
        assert_eq!(tiles.total_tiles, 6);
        assert_eq!(
            tiles.finished_tiles,
            vec![[0, 0, 512, 512], [512, 0, 512, 512]]
        );
        // A finished photo without a record is not partial.
        assert!(!read(photo, "/o/p_upscaled_4x.png", "").partial);
        // A photo stopped after its main model: all of it, without the steps after it.
        let whole = read(
            photo,
            "/o/p_upscaled_4x_partial.png",
            r#"{"finished_tiles":[],"total_tiles":0,"steps_left":true}"#,
        );
        assert!(whole.partial);
        assert_eq!(whole.total_tiles, 0);
        assert!(whole.finished_tiles.is_empty());
    }

    #[test]
    fn saved_results_expose_the_requested_device_when_recorded() {
        let db = rusqlite::Connection::open_in_memory().unwrap();
        let read = |request: &str| {
            db.query_row(
                "SELECT 'job', 1, 'completed', '', '', 0.0, ?1, '', NULL, NULL",
                [request],
                super::summary_from_row,
            )
            .unwrap()
        };
        assert_eq!(
            read(r#"{"data":{"device":"cuda:0","neural_engine":false}}"#).device,
            "cuda:0"
        );
        assert_eq!(read(r#"{"data":{}}"#).device, "");
        assert!(read(r#"{"data":{"device":"mps","neural_engine":true}}"#).neural_engine);
    }

    #[test]
    fn an_automatic_removal_that_filled_with_classic_is_not_labelled_with_its_model() {
        use serde_json::json;
        let directory = tempfile::tempdir().unwrap();
        let catalog =
            crate::catalog::load_catalog(&crate::paths::AppPaths::under(directory.path())).unwrap();
        let db = rusqlite::Connection::open_in_memory().unwrap();
        let request = json!({
            "type": "job_request",
            "data": {
                "model_path": "",
                "output_scale": 1,
                "stages": [{
                    "kind": "remove",
                    "step": "remove",
                    "model_id": "migan",
                    "model_path": "/models/migan.onnx",
                    "params": {"remove_method": "auto"}
                }]
            }
        })
        .to_string();
        let read = |completion: &str| {
            let mut summary = db
                .query_row(
                    "SELECT 'job', 1, 'completed', '/out/p.png', '', 1.0, ?1, '', NULL, NULL, ?2",
                    [request.as_str(), completion],
                    super::summary_from_row,
                )
                .unwrap();
            super::label_summary(&catalog, &mut summary);
            summary
        };
        let gan = read(r#"{"remove_method":"gan"}"#);
        assert_eq!(gan.stages[0].model_id, "migan");
        assert_ne!(gan.model_label, "Remove objects");

        let classic = read(r#"{"remove_method":"classic"}"#);
        assert_eq!(classic.model_id, "");
        assert_eq!(classic.model_label, "Remove objects");
        assert_eq!(classic.stages[0].model_id, "");
        assert!(!classic.stages[0].model_label.contains("MI-GAN"));
        assert!(!classic.partial);
    }

    #[test]
    fn saved_results_expose_the_actual_devices_after_automatic_fallback() {
        let db = rusqlite::Connection::open_in_memory().unwrap();
        let result = db
            .query_row(
                "SELECT 'job', 1, 'completed', '', '', 0.0, ?1, '', NULL, NULL, ?2",
                [
                    r#"{"data":{"device":"directml:0","automatic_device":true}}"#,
                    r#"{"actual_devices":["cpu"]}"#,
                ],
                super::summary_from_row,
            )
            .unwrap();
        assert_eq!(result.actual_devices, vec!["cpu"]);
        assert!(!result.partial);
    }

    #[test]
    fn video_results_include_interpolation_and_audio_models_in_order() {
        let db = rusqlite::Connection::open_in_memory().unwrap();
        let read = |order: &str| {
            let request = json!({"type":"video_job_request", "data": {
                "interpolation":"x2", "interpolation_order": order,
                "interpolation_model_id":"rife", "audio_denoise":true,
                "audio_denoise_model_id":"audio", "stages":[{"kind":"upscale", "model_id":"image"}]
            }})
            .to_string();
            db.query_row(
                "SELECT 'job', 1, 'completed', '', '', 0.0, ?1, '', NULL, NULL",
                [request],
                super::summary_from_row,
            )
            .unwrap()
        };
        let ids = |order| {
            read(order)
                .stages
                .into_iter()
                .map(|s| s.model_id)
                .collect::<Vec<_>>()
        };
        assert_eq!(ids("before_upscale"), ["rife", "image", "audio"]);
        assert_eq!(ids("after_upscale"), ["image", "rife", "audio"]);
    }

    #[test]
    fn temporal_video_and_custom_checkpoint_stages_keep_their_labels() {
        let db = rusqlite::Connection::open_in_memory().unwrap();
        let read = |request: serde_json::Value| {
            db.query_row(
                "SELECT 'job', 1, 'completed', '', '', 0.0, ?1, '', NULL, NULL",
                [request.to_string()],
                super::summary_from_row,
            )
            .unwrap()
        };
        let temporal = read(json!({"type":"video_job_request", "data": {
            "video_model_id": "seedvr2_3b", "audio_denoise": true,
            "audio_denoise_model_id": "deepfilternet3"
        }}));
        assert_eq!(
            temporal
                .stages
                .iter()
                .map(|s| s.model_id.as_str())
                .collect::<Vec<_>>(),
            ["seedvr2_3b", "deepfilternet3"]
        );
        let custom = read(json!({"type":"job_request", "data": {
            "model_path": "/models/my-fine.safetensors",
            "stages": [{"kind":"upscale", "model_id":"__custom__", "model_path":"/models/my-fine.safetensors"}]
        }}));
        assert_eq!(custom.stages[0].model_label, "my-fine");
    }

    #[test]
    fn video_engine_jobs_are_labelled_with_the_engine_name() {
        let directory = tempfile::tempdir().unwrap();
        let catalog =
            crate::catalog::load_catalog(&crate::paths::AppPaths::under(directory.path())).unwrap();
        let engine = &catalog.video_models[0];
        let request = json!({"type": "video_job_request", "data": {
            "model_path": "", "video_model_id": engine.model_id}});
        let (id, _) = super::request_model(&request);
        assert_eq!(id, engine.model_id);
        // The catalog name carries a role suffix (`SeedVR2-3B — Labs`); the label does not.
        let plain = |name: &str| name.split(" — ").next().unwrap_or(name).to_owned();
        assert_eq!(
            super::catalog_label(&catalog, &id),
            Some(plain(&engine.name))
        );
        let interpolation = &catalog.interpolation_models[0];
        assert_eq!(
            super::catalog_label(&catalog, &interpolation.model_id),
            Some(plain(&interpolation.name))
        );
        for bundle in crate::catalog::bundles(&catalog) {
            let label = super::catalog_label(&catalog, &bundle.model_id).unwrap();
            assert!(
                !label.contains(" — "),
                "{} keeps its suffix: {label}",
                bundle.model_id
            );
        }
        assert_eq!(super::catalog_label(&catalog, "no-such-model"), None);
    }

    #[test]
    fn custom_labels_use_the_checkpoint_name_and_primary_stages_match_the_recorded_path() {
        assert_eq!(
            super::request_model(
                &json!({"data":{"model_path":"/models/my-fine.safetensors","stages":[
                    {"kind":"restore","model_path":"/models/fix.pth","model_id":"fix"},
                    {"kind":"upscale","model_path":"/models/my-fine.safetensors","model_id":"__custom__"}
                ]}})
            ),
            ("__custom__".into(), "my-fine".into())
        );
        assert_eq!(
            super::request_model(&serde_json::Value::Null),
            (String::new(), "Unknown model".into())
        );
    }

    #[test]
    fn video_timing_uses_source_and_interpolation() {
        let request = json!({"type":"video_job_request","data":{"interpolation":"fps60"}});
        assert_eq!(super::video_timing(&request, 15.0, 16.4), (16.4, 60.0));
        assert_eq!(super::video_timing(&request, 59.94, 16.4), (16.4, 59.94));
        let plain = json!({"type":"video_job_request","data":{}});
        assert_eq!(super::video_timing(&plain, 15.0, 16.4), (16.4, 15.0));
        let trimmed = json!({"type":"video_job_request","data":{"start_frame":15,"end_frame":75}});
        assert!((super::video_timing(&trimmed, 15.0, 16.4).0 - 61.0 / 15.0).abs() < 1e-9);
    }

    #[test]
    fn video_checkpoint_matches_catalog_filename() {
        let directory = tempfile::tempdir().unwrap();
        let catalog =
            crate::catalog::load_catalog(&crate::paths::AppPaths::under(directory.path())).unwrap();
        let model = &catalog.models[0];
        assert_eq!(
            super::video_checkpoint_id(&catalog, &model.filename),
            Some(model.model_id.as_str())
        );
        assert_eq!(super::video_checkpoint_id(&catalog, "custom.pth"), None);
    }

    #[test]
    fn kinds_tell_restore_from_upscale_and_edit_by_the_primary_stage() {
        let restore = json!({"type":"job_request","data":{"model_path":"/n.pth","stages":[
            {"kind":"restore","model_id":"nafnet","model_path":"/n.pth"}]}});
        let fixed_upscale = json!({"type":"job_request","data":{"model_path":"/u.pth","stages":[
            {"kind":"restore","model_id":"nafnet","model_path":"/n.pth"},
            {"kind":"upscale","model_id":"swinir","model_path":"/u.pth"}]}});
        let edit = json!({"type":"edit_job_request","data":{"model_id":"qwen_edit"}});
        assert_eq!(super::request_kind(&restore), "restore");
        assert_eq!(super::request_kind(&fixed_upscale), "upscale");
        assert_eq!(super::request_model(&fixed_upscale).0, "swinir");
        assert_eq!(super::request_kind(&edit), "edit");
        assert_eq!(super::request_model(&edit).0, "qwen_edit");
    }

    #[test]
    fn partial_video_results_are_flagged_with_kept_duration() {
        let db = rusqlite::Connection::open_in_memory().unwrap();
        let req = json!({
            "type": "video_job_request",
            "data": {"output_video_path": "/out/clip.mp4"}
        })
        .to_string();
        let partial = db
            .query_row(
                "SELECT 'job-partial', 1, 'completed', '/out/clip_partial_0m42s.mp4', 'Stopped, kept 0:42', 12.0, ?1, '', 24.0, 90.0",
                [&req],
                super::summary_from_row,
            )
            .unwrap();
        assert!(partial.partial);
        assert_eq!(partial.kept_seconds, 42.0);
        assert_eq!(partial.output_duration_seconds, 90.0);

        let complete = db
            .query_row(
                "SELECT 'job-full', 1, 'completed', '/out/clip.mp4', '', 20.0, ?1, '', 24.0, 90.0",
                [&req],
                super::summary_from_row,
            )
            .unwrap();
        assert!(!complete.partial);
        assert_eq!(complete.kept_seconds, 0.0);
    }

    #[test]
    fn masked_edit_results_set_masked_flag_only_when_mask_path_is_present() {
        let db = rusqlite::Connection::open_in_memory().unwrap();
        let masked_req = json!({
            "type": "edit_job_request",
            "data": {"model_id": "qwen_edit", "mask_path": "/masks/paint-a-edit-1.png"}
        })
        .to_string();
        let plain_req = json!({
            "type": "edit_job_request",
            "data": {"model_id": "qwen_edit"}
        })
        .to_string();
        let masked = db
            .query_row(
                "SELECT 'job-m', 1, 'completed', '/out/a.png', '', 5.0, ?1, '', NULL, NULL",
                [&masked_req],
                super::summary_from_row,
            )
            .unwrap();
        let plain = db
            .query_row(
                "SELECT 'job-p', 1, 'completed', '/out/b.png', '', 5.0, ?1, '', NULL, NULL",
                [&plain_req],
                super::summary_from_row,
            )
            .unwrap();
        assert!(masked.masked);
        assert!(!plain.masked);
        assert_eq!(masked.references, 0);
        assert_eq!(plain.references, 0);

        let with_refs = json!({
            "type": "edit_job_request",
            "data": {
                "model_id": "qwen_edit",
                "mask_path": "/masks/paint-a-edit-1.png",
                "reference_paths": ["/refs/sky.jpg", "/refs/jacket.jpg"]
            }
        })
        .to_string();
        let refs_summary = db
            .query_row(
                "SELECT 'job-r', 1, 'completed', '/out/r.png', '', 5.0, ?1, '', NULL, NULL",
                [&with_refs],
                super::summary_from_row,
            )
            .unwrap();
        assert!(refs_summary.masked);
        assert_eq!(refs_summary.references, 2);
    }

    #[test]
    fn non_model_photo_steps_use_step_labels_while_videos_keep_video_labels() {
        let directory = tempfile::tempdir().unwrap();
        let catalog =
            crate::catalog::load_catalog(&crate::paths::AppPaths::under(directory.path())).unwrap();
        let db = rusqlite::Connection::open_in_memory().unwrap();
        let summary_label = |request: serde_json::Value| {
            let mut summary = db
                .query_row(
                    "SELECT 'job', 1, 'completed', '/out/p.png', '', 1.0, ?1, '', NULL, NULL",
                    [request.to_string()],
                    super::summary_from_row,
                )
                .unwrap();
            super::label_summary(&catalog, &mut summary);
            summary.model_label
        };

        let grain = json!({
            "type": "job_request",
            "data": {
                "output_scale": 1,
                "stages": [{"kind": "grain", "step": "grain"}]
            }
        });
        assert_eq!(
            super::request_model(&grain),
            (String::new(), "Film grain".into())
        );
        assert_eq!(summary_label(grain), "Film grain");

        let dehalo_sharpen = json!({
            "type": "job_request",
            "data": {
                "output_scale": 1,
                "stages": [
                    {"kind": "dehalo", "step": "dehalo"},
                    {"kind": "sharpen", "step": "sharpen"}
                ]
            }
        });
        assert_eq!(
            super::request_model(&dehalo_sharpen),
            (String::new(), "Dehalo + Natural sharpen".into())
        );
        assert_eq!(summary_label(dehalo_sharpen), "Dehalo + Natural sharpen");

        let video_steps = json!({
            "type": "video_job_request",
            "data": {
                "output_scale": 1,
                "stages": [{"kind": "grain", "step": "grain"}]
            }
        });
        assert_eq!(
            super::request_model(&video_steps),
            (String::new(), "Video".into())
        );
        let video_deflicker = json!({
            "type": "video_job_request",
            "data": {"output_scale": 1, "deflicker": true}
        });
        assert_eq!(
            super::request_model(&video_deflicker),
            (String::new(), "De-flicker".into())
        );
    }

    #[test]
    fn completed_v064_faces_results_show_readable_stage_labels() {
        let dir = tempfile::tempdir().unwrap();
        let paths = crate::paths::AppPaths::under(dir.path());
        std::fs::create_dir_all(&paths.next_root).unwrap();
        let out_file = dir.path().join("portrait_out.png");
        std::fs::write(&out_file, b"\x89PNG\r\n\x1a\n").unwrap();

        let (db, _) = crate::database::Database::open_or_set_aside(&paths.database).unwrap();
        db.insert_media("m1", "/tmp/portrait.png", "portrait.png", "image")
            .unwrap();
        for (job_id, primary_id, face_id) in [
            ("j1", "hat_s_x4", "hat_s_x4_face"),
            ("j2", "hat_l_x4_imagenet", "hat_l_x4_face"),
        ] {
            let req = json!({
                "type": "job_request",
                "data": {
                    "model_path": "/models/HAT.pth",
                    "output_path": out_file.to_string_lossy(),
                    "output_scale": 4,
                    "device": "mps",
                    "stages": [
                        {"kind": "upscale", "model_id": primary_id, "model_path": "/models/HAT.pth"},
                        {"kind": "face_restore", "model_id": face_id, "model_path": "/models/face.pth"}
                    ]
                }
            });
            db.insert_job(job_id, "m1", &req.to_string()).unwrap();
            db.set_job_status(job_id, "running").unwrap();
            db.finish_job(job_id, "completed", &out_file.to_string_lossy(), "")
                .unwrap();
        }

        let catalog = crate::catalog::bundled_catalog().unwrap();
        let mut history = db.list_media_results("m1", 10, None).unwrap();
        for summary in &mut history.results {
            super::label_summary(&catalog, summary);
        }
        let by_job = |id: &str| {
            history
                .results
                .iter()
                .find(|r| r.job_id == id)
                .unwrap()
                .stages[1]
                .model_label
                .as_str()
        };
        assert_eq!(by_job("j1"), "HAT-S ×4 Face");
        assert_eq!(by_job("j2"), "HAT-L ×4 Face");
    }

    #[test]
    fn resize_only_photo_results_read_resized_and_clear_quality() {
        let directory = tempfile::tempdir().unwrap();
        let catalog =
            crate::catalog::load_catalog(&crate::paths::AppPaths::under(directory.path())).unwrap();
        let db = rusqlite::Connection::open_in_memory().unwrap();
        let read_summary = |request: serde_json::Value, notes: &str| {
            let ui_json = r#"{"quality":"quick","content":"photo","recipe_name":"","fixes":[]}"#;
            let mut summary = db
                .query_row(
                    "SELECT 'job', 1, 'completed', '/out/p.png', ?1, 0.1, ?2, ?3, NULL, NULL",
                    rusqlite::params![notes, request.to_string(), ui_json],
                    super::summary_from_row,
                )
                .unwrap();
            super::label_summary(&catalog, &mut summary);
            summary
        };

        let lone_resize = json!({
            "type": "job_request",
            "data": {
                "target_size": {"max_width": 10, "max_height": 5},
                "stages": []
            }
        });
        let lone = read_summary(lone_resize, "Resized to 10 × 5 px; no model ran.");
        assert_eq!(lone.model_id, "");
        assert_eq!(lone.model_label, "Resized");
        assert!(lone.stages.is_empty());
        assert_eq!(lone.ui.as_ref().map(|ui| ui.quality.as_str()), Some(""));

        let batch_resize = json!({
            "type": "job_request",
            "data": {
                "model_path": "/models/span.safetensors",
                "target_size": {"max_width": 10, "max_height": 5},
                "stages": [{"kind": "upscale", "model_id": "localsr_quick_x4_v1", "model_path": "/models/span.safetensors"}]
            }
        });
        let mixed = read_summary(batch_resize, "Resized to 10 × 5 px; no model ran.");
        assert_eq!(mixed.model_id, "");
        assert_eq!(mixed.model_label, "Resized");
        assert!(mixed.stages.is_empty());
        assert_eq!(mixed.ui.as_ref().map(|ui| ui.quality.as_str()), Some(""));
    }
}
