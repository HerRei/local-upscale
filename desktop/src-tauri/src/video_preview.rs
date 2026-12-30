use std::{
    fs,
    io::{BufReader, Read, Seek, SeekFrom},
    path::{Path, PathBuf},
    process::{Command, Stdio},
    sync::{
        atomic::{AtomicBool, AtomicU32, Ordering},
        Arc, Mutex,
    },
    thread,
    time::{Duration, Instant, UNIX_EPOCH},
};

use crate::{
    error::{AppError, AppResult},
    pipe_lines::{read_frame, Frame},
    process_tree::{lead_own_group, ProcessTree},
    state::lock,
};
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use tempfile::TempDir;

const COPY_LIMIT: u64 = 2 * 1024 * 1024 * 1024;
const CACHE_LIMIT: u64 = 6 * 1024 * 1024 * 1024;
const COMPARE_CACHE_DIR: &str = "compare-playback";
/// User-facing wording when a playback conversion is stopped (W-22).
pub(crate) const PLAYBACK_CANCELLED_MESSAGE: &str =
    "Stopped making the playback copy. The saved file is not affected.";
/// The converter prints one small JSON progress object per line; a line this long is a
/// fault, not progress.
const MAX_CONVERTER_LINE_BYTES: usize = 1024 * 1024;

#[derive(Clone, Debug, PartialEq)]
pub struct ComparePlaybackInput {
    pub path: PathBuf,
    pub kept_frames: Option<u64>,
    pub start_frame: Option<u64>,
    pub end_frame: Option<u64>,
    pub image_sequence: bool,
    pub sequence_fps: Option<f64>,
}

#[derive(Clone, Debug, Deserialize, Serialize, PartialEq)]
struct CompareManifestSlot {
    x: u32,
    y: u32,
    width: u32,
    height: u32,
    fps: f64,
    duration: f64,
    frames: u64,
    #[serde(default)]
    has_audio: bool,
    #[serde(default)]
    audio_file: Option<String>,
}

#[derive(Clone, Debug, Deserialize, Serialize, PartialEq)]
struct ComparePlaybackManifest {
    #[serde(default)]
    video_file: Option<String>,
    width: u32,
    height: u32,
    duration: f64,
    #[serde(default)]
    window_start: Option<f64>,
    #[serde(default)]
    full_duration: Option<f64>,
    slots: Vec<CompareManifestSlot>,
}

#[derive(Clone, Debug, PartialEq)]
pub struct PreparedCompareSlot {
    pub x: u32,
    pub y: u32,
    pub width: u32,
    pub height: u32,
    pub fps: f64,
    pub duration: f64,
    pub frames: u64,
    pub audio_path: Option<PathBuf>,
}

#[derive(Clone, Debug, PartialEq)]
pub struct PreparedComparePlayback {
    pub video_path: PathBuf,
    pub width: u32,
    pub height: u32,
    pub duration: f64,
    pub window_start: Option<f64>,
    pub full_duration: Option<f64>,
    pub slots: Vec<PreparedCompareSlot>,
}

#[derive(Default)]
pub struct VideoPreviewControl {
    active: Mutex<Option<(String, Arc<AtomicBool>)>>,
    gate: Mutex<()>,
    cache: Mutex<Option<TempDir>>,
    closed: AtomicBool,
    permanently_closed: AtomicBool,
    active_pid: AtomicU32,
}

impl VideoPreviewControl {
    pub fn begin(&self, request: &str) -> AppResult<Arc<AtomicBool>> {
        if request.is_empty() || request.len() > 128 {
            return Err(AppError::Validation("invalid playback request".into()));
        }
        let mut active = lock(&self.active)?;
        if self.closed.load(Ordering::SeqCst) || self.permanently_closed.load(Ordering::SeqCst) {
            return Err(AppError::Validation("invalid playback request".into()));
        }
        if let Some((_, cancel)) = active.as_ref() {
            cancel.store(true, Ordering::SeqCst);
        }
        let cancel = Arc::new(AtomicBool::new(false));
        *active = Some((request.into(), Arc::clone(&cancel)));
        Ok(cancel)
    }

    pub fn cancel(&self, request: &str) -> AppResult<()> {
        if let Some((id, cancel)) = lock(&self.active)?.as_ref() {
            if id == request {
                cancel.store(true, Ordering::SeqCst);
            }
        }
        Ok(())
    }

    fn close_internal(&self, permanent: bool) {
        if permanent {
            self.permanently_closed.store(true, Ordering::SeqCst);
        }
        self.closed.store(true, Ordering::SeqCst);
        if let Ok(active) = self.active.lock() {
            if permanent {
                self.permanently_closed.store(true, Ordering::SeqCst);
            }
            self.closed.store(true, Ordering::SeqCst);
            if let Some((_, cancel)) = active.as_ref() {
                cancel.store(true, Ordering::SeqCst);
            }
        }
        // The owned process observes cancellation before its next 100 ms poll.
        // Drop the temporary playback folder only on permanent exit so an already-converted
        // source preview clip stays playable across an in-app engine switch (#322).
        if permanent {
            if let Ok(_guard) = self.gate.lock() {
                if let Ok(mut cache) = self.cache.lock() {
                    *cache = None;
                }
            }
        }
    }

    pub fn shutdown(&self) {
        self.close_internal(false);
    }

    pub fn shutdown_permanently(&self) {
        self.close_internal(true);
    }

    pub fn reopen(&self) {
        if let Ok(_active) = self.active.lock() {
            if !self.permanently_closed.load(Ordering::SeqCst) {
                self.closed.store(false, Ordering::SeqCst);
            }
        }
    }

    pub fn apply_low_priority(&self, low_priority: bool) {
        let pid = self.active_pid.load(Ordering::SeqCst);
        if pid != 0 {
            crate::process_priority::apply_to_pid(pid, low_priority);
        }
    }

    pub fn convert(
        &self,
        source: &Path,
        root: &Path,
        mut command: Command,
        cancel: Arc<AtomicBool>,
        report: impl Fn(serde_json::Value) + Send + 'static,
    ) -> AppResult<PathBuf> {
        let _guard = lock(&self.gate)?;
        check_cancelled(&cancel)?;
        if self.closed.load(Ordering::SeqCst) || self.permanently_closed.load(Ordering::SeqCst) {
            return Err(AppError::Validation(PLAYBACK_CANCELLED_MESSAGE.into()));
        }
        let mut cache = lock(&self.cache)?;
        if cache.is_none() {
            fs::create_dir_all(root)?;
            *cache = Some(
                tempfile::Builder::new()
                    .prefix("playback-")
                    .tempdir_in(root)?,
            );
        }
        let directory = cache.as_ref().expect("playback cache initialized").path();
        let destination = directory.join(cache_key(source)?);
        if destination.is_file() {
            return Ok(destination);
        }
        let used = fs::read_dir(directory)?
            .filter_map(Result::ok)
            .filter_map(|entry| entry.metadata().ok())
            .filter(|m| m.is_file())
            .map(|m| m.len())
            .sum::<u64>();
        if used + COPY_LIMIT > CACHE_LIMIT {
            return Err(AppError::Validation("Playback cache is full. Restart LocalSR to clear temporary playback copies; saved exports remain available.".into()));
        }
        let work = tempfile::Builder::new()
            .prefix("converting-")
            .tempdir_in(directory)?;
        // macOS WKWebView hardware-decodes H.264/AAC MP4 natively via AVFoundation, whereas
        // VP9/Opus WebM stalls or drops frames in WebKit's software media queue.
        let ext = if cfg!(target_os = "macos") {
            "mp4"
        } else {
            "webm"
        };
        let output = work.path().join(format!("preview.{ext}"));
        command
            .arg("--video-playback-preview")
            .arg(source)
            .arg(&output);
        run_conversion_with_pid(
            command,
            work.path(),
            cancel,
            report,
            Duration::from_secs(1800),
            COPY_LIMIT,
            Some(&self.active_pid),
        )?;
        if !output.is_file() || output.metadata()?.len() == 0 {
            return Err(AppError::Worker(
                "Playback converter produced no video.".into(),
            ));
        }
        fs::rename(output, &destination)?;
        Ok(destination)
    }

    pub fn probe_finished_pair(
        &self,
        paths: &[&Path],
        root: &Path,
        mut command: Command,
        cancel: Arc<AtomicBool>,
    ) -> AppResult<Vec<PreviewStreamInfo>> {
        let _guard = lock(&self.gate)?;
        check_cancelled(&cancel)?;
        fs::create_dir_all(root)?;
        let work = tempfile::Builder::new()
            .prefix("preview-probe-")
            .tempdir_in(root)?;
        let output = work.path().join("probe.json");
        command
            .arg("--video-preview-probe")
            .arg(&output)
            .args(paths);
        run_conversion_with_pid(
            command,
            work.path(),
            cancel,
            |_| {},
            Duration::from_secs(30),
            MAX_CONVERTER_LINE_BYTES as u64,
            Some(&self.active_pid),
        )?;
        let output = safe_entry_file(work.path(), "probe.json", true)
            .ok_or_else(|| AppError::Worker("Playback probe returned no metadata".into()))?;
        Ok(serde_json::from_slice(&fs::read(output)?)?)
    }

    pub fn is_compare_cached(
        &self,
        inputs: &[ComparePlaybackInput],
        root: &Path,
        prefer_mp4: bool,
        window_start: Option<u64>,
    ) -> AppResult<bool> {
        let (key, slot_to_unique, _) =
            canonicalize_compare_inputs(inputs, prefer_mp4, window_start)?;
        let entry_dir = root.join(COMPARE_CACHE_DIR).join(key);
        Ok(try_load_compare_entry(&entry_dir, &slot_to_unique)
            .ok()
            .flatten()
            .is_some())
    }

    #[allow(clippy::too_many_arguments)]
    pub fn convert_compare(
        &self,
        inputs: &[ComparePlaybackInput],
        root: &Path,
        prefer_mp4: bool,
        window_start: Option<u64>,
        command_builder: impl FnOnce() -> AppResult<Command>,
        cancel: Arc<AtomicBool>,
        report: impl Fn(serde_json::Value) + Send + 'static,
    ) -> AppResult<PreparedComparePlayback> {
        let _guard = lock(&self.gate)?;
        check_cancelled(&cancel)?;
        if self.closed.load(Ordering::SeqCst) {
            return Err(AppError::Validation(PLAYBACK_CANCELLED_MESSAGE.into()));
        }
        let (key, slot_to_unique, canonical) =
            canonicalize_compare_inputs(inputs, prefer_mp4, window_start)?;
        let compare_root = root.join(COMPARE_CACHE_DIR);
        fs::create_dir_all(&compare_root)?;
        sweep_stale_converting_dirs(&compare_root);
        let entry_dir = compare_root.join(&key);
        if let Ok(Some(prepared)) = try_load_compare_entry(&entry_dir, &slot_to_unique) {
            return Ok(prepared);
        }
        // Remove any corrupt/incomplete directory, stale regular file, or symlink at this key.
        remove_cache_entry(&entry_dir);
        evict_compare_cache_if_needed(&compare_root)?;

        let mut command = command_builder()?;
        let work = tempfile::Builder::new()
            .prefix("converting-")
            .tempdir_in(&compare_root)?;
        let fallback_out = work.path().join("combined.webm");
        let video_out = if prefer_mp4 {
            work.path().join("combined.mp4")
        } else {
            fallback_out.clone()
        };
        let manifest_out = work.path().join("manifest.json");
        let request_path = work.path().join("request.json");
        let sources_json: Vec<serde_json::Value> = canonical
            .iter()
            .enumerate()
            .map(|(index, entry)| {
                serde_json::json!({
                    "path": entry.input.path,
                    "kept_frames": entry.input.kept_frames,
                    "start_frame": entry.input.start_frame,
                    "end_frame": entry.input.end_frame,
                    "image_sequence": entry.input.image_sequence,
                    "sequence_fps": entry.input.sequence_fps,
                    "audio_path": work.path().join(format!(
                        "audio-{index}.{}",
                        if prefer_mp4 { "wav" } else { "webm" }
                    )),
                })
            })
            .collect();
        let request_body = serde_json::json!({
            "sources": sources_json,
            "output_video": video_out,
            "fallback_video": fallback_out,
            "output_manifest": manifest_out,
            "window_start": window_start,
        });
        fs::write(&request_path, serde_json::to_vec(&request_body)?)?;

        command.arg("--video-compare-preview").arg(&request_path);
        run_conversion_with_pid(
            command,
            work.path(),
            cancel,
            report,
            Duration::from_secs(1800),
            COPY_LIMIT,
            Some(&self.active_pid),
        )?;

        // Validate manifest and manifest-referenced non-empty video before promoting to cache.
        if try_load_compare_entry(work.path(), &slot_to_unique)?.is_none() {
            return Err(AppError::Worker(
                "Playback converter produced no valid video.".into(),
            ));
        }
        let _ = fs::remove_file(&request_path);
        let work_path = work.keep();
        remove_cache_entry(&entry_dir);
        if let Err(rename_err) = fs::rename(&work_path, &entry_dir) {
            let _ = fs::remove_dir_all(&work_path);
            if let Ok(Some(prepared)) = try_load_compare_entry(&entry_dir, &slot_to_unique) {
                return Ok(prepared);
            }
            return Err(rename_err.into());
        }
        try_load_compare_entry(&entry_dir, &slot_to_unique)?.ok_or_else(|| {
            AppError::Worker("Compare playback manifest is missing or invalid.".into())
        })
    }
}

#[derive(Clone, Debug)]
struct CanonicalCompareEntry {
    input: ComparePlaybackInput,
    len: u64,
    modified_nanos: u128,
}

fn canonicalize_compare_inputs(
    inputs: &[ComparePlaybackInput],
    prefer_mp4: bool,
    window_start: Option<u64>,
) -> AppResult<(String, Vec<usize>, Vec<CanonicalCompareEntry>)> {
    if inputs.is_empty() || inputs.len() > 4 {
        return Err(AppError::Validation(
            "Compare playback requires 1 to 4 videos.".into(),
        ));
    }
    let mut entries = Vec::with_capacity(inputs.len());
    for input in inputs {
        let metadata = input.path.metadata()?;
        let mut modified_nanos = metadata
            .modified()?
            .duration_since(UNIX_EPOCH)
            .unwrap_or_default()
            .as_nanos();
        let mut len = metadata.len();
        if input.image_sequence {
            let folder = if input.path.is_dir() {
                Some(input.path.as_path())
            } else {
                input.path.parent()
            };
            if let Some(dir) = folder {
                if let Ok(dir_meta) = dir.metadata() {
                    modified_nanos = modified_nanos.max(
                        dir_meta
                            .modified()
                            .ok()
                            .and_then(|t| t.duration_since(UNIX_EPOCH).ok())
                            .unwrap_or_default()
                            .as_nanos(),
                    );
                }
                if let Ok(sidecar_meta) = dir.join("sequence.json").metadata() {
                    len = len.wrapping_add(sidecar_meta.len());
                    modified_nanos = modified_nanos.max(
                        sidecar_meta
                            .modified()
                            .ok()
                            .and_then(|t| t.duration_since(UNIX_EPOCH).ok())
                            .unwrap_or_default()
                            .as_nanos(),
                    );
                }
            }
        }
        entries.push(CanonicalCompareEntry {
            input: input.clone(),
            len,
            modified_nanos,
        });
    }
    let mut order: Vec<usize> = (0..entries.len()).collect();
    order.sort_by(|&a, &b| {
        let ea = &entries[a];
        let eb = &entries[b];
        (
            ea.input.path.as_os_str(),
            ea.input.image_sequence,
            ea.input.sequence_fps.map(f64::to_bits),
            ea.input.kept_frames,
            ea.input.start_frame,
            ea.input.end_frame,
            ea.len,
            ea.modified_nanos,
        )
            .cmp(&(
                eb.input.path.as_os_str(),
                eb.input.image_sequence,
                eb.input.sequence_fps.map(f64::to_bits),
                eb.input.kept_frames,
                eb.input.start_frame,
                eb.input.end_frame,
                eb.len,
                eb.modified_nanos,
            ))
    });
    let mut canonical: Vec<CanonicalCompareEntry> = Vec::with_capacity(entries.len());
    let mut slot_to_unique = vec![0_usize; entries.len()];
    for idx in order {
        let entry = &entries[idx];
        let matches_last = canonical.last().is_some_and(|prev| {
            prev.input.path == entry.input.path
                && prev.input.image_sequence == entry.input.image_sequence
                && prev.input.sequence_fps.map(f64::to_bits)
                    == entry.input.sequence_fps.map(f64::to_bits)
                && prev.input.kept_frames == entry.input.kept_frames
                && prev.input.start_frame == entry.input.start_frame
                && prev.input.end_frame == entry.input.end_frame
                && prev.len == entry.len
                && prev.modified_nanos == entry.modified_nanos
        });
        if matches_last {
            slot_to_unique[idx] = canonical.len() - 1;
        } else {
            slot_to_unique[idx] = canonical.len();
            canonical.push(entry.clone());
        }
    }
    let mut hash = Sha256::new();
    if prefer_mp4 {
        hash.update(b"compare-playback-v4-mp4:");
    } else {
        hash.update(b"compare-playback-v3-webm:");
    }
    if let Some(start) = window_start {
        hash.update(b"finished-preview-window-v1:");
        hash.update(start.to_le_bytes());
    }
    for entry in &canonical {
        let path_bytes = entry.input.path.as_os_str().as_encoded_bytes();
        hash.update((path_bytes.len() as u64).to_le_bytes());
        hash.update(path_bytes);
        let opt = |value: Option<u64>| value.map_or_else(|| "-".to_owned(), |v| v.to_string());
        let seq_tag = if entry.input.image_sequence {
            format!("|seq:{}", opt(entry.input.sequence_fps.map(f64::to_bits)))
        } else {
            String::new()
        };
        hash.update(
            format!(
                "|{}|{}|{}|{}|{}{};",
                entry.len,
                entry.modified_nanos,
                opt(entry.input.kept_frames),
                opt(entry.input.start_frame),
                opt(entry.input.end_frame),
                seq_tag,
            )
            .as_bytes(),
        );
    }
    let hex: String = hash
        .finalize()
        .iter()
        .map(|byte| format!("{byte:02x}"))
        .collect();
    Ok((hex, slot_to_unique, canonical))
}

fn remove_cache_entry(path: &Path) {
    let Ok(meta) = fs::symlink_metadata(path) else {
        return;
    };
    if meta.file_type().is_dir() {
        let _ = fs::remove_dir_all(path);
    } else {
        let _ = fs::remove_file(path);
    }
}

fn safe_entry_file(entry_dir: &Path, name: &str, require_non_empty: bool) -> Option<PathBuf> {
    let mut components = Path::new(name).components();
    let Some(std::path::Component::Normal(_)) = components.next() else {
        return None;
    };
    if components.next().is_some() {
        return None;
    }
    let path = entry_dir.join(name);
    let meta = fs::symlink_metadata(&path).ok()?;
    if !meta.file_type().is_file() {
        return None;
    }
    if require_non_empty && meta.len() == 0 {
        return None;
    }
    Some(path)
}

fn try_load_compare_entry(
    entry_dir: &Path,
    slot_to_unique: &[usize],
) -> AppResult<Option<PreparedComparePlayback>> {
    let Ok(dir_meta) = fs::symlink_metadata(entry_dir) else {
        return Ok(None);
    };
    if !dir_meta.file_type().is_dir() {
        return Ok(None);
    }
    let Some(manifest_path) = safe_entry_file(entry_dir, "manifest.json", true) else {
        return Ok(None);
    };
    let raw = match fs::read(&manifest_path) {
        Ok(bytes) => bytes,
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => return Ok(None),
        Err(error) => return Err(error.into()),
    };
    let manifest: ComparePlaybackManifest = serde_json::from_slice(&raw)
        .map_err(|error| AppError::Worker(format!("Invalid Compare manifest: {error}")))?;
    let video_name = manifest.video_file.as_deref().unwrap_or("combined.webm");
    let Some(video_path) = safe_entry_file(entry_dir, video_name, true) else {
        return Ok(None);
    };
    let mut slots = Vec::with_capacity(slot_to_unique.len());
    for &unique_idx in slot_to_unique {
        let slot = manifest.slots.get(unique_idx).ok_or_else(|| {
            AppError::Worker("Compare playback manifest is missing a slot.".into())
        })?;
        let audio_path = slot
            .audio_file
            .as_deref()
            .and_then(|name| safe_entry_file(entry_dir, name, true));
        slots.push(PreparedCompareSlot {
            x: slot.x,
            y: slot.y,
            width: slot.width,
            height: slot.height,
            fps: slot.fps,
            duration: slot.duration,
            frames: slot.frames,
            audio_path,
        });
    }
    Ok(Some(PreparedComparePlayback {
        video_path,
        width: manifest.width,
        height: manifest.height,
        duration: manifest.duration,
        window_start: manifest.window_start,
        full_duration: manifest.full_duration,
        slots,
    }))
}

fn sweep_stale_converting_dirs(compare_root: &Path) {
    let Ok(entries) = fs::read_dir(compare_root) else {
        return;
    };
    for entry in entries.filter_map(Result::ok) {
        let name = entry.file_name();
        if name.to_string_lossy().starts_with("converting-")
            && entry.file_type().is_ok_and(|kind| kind.is_dir())
        {
            let _ = fs::remove_dir_all(entry.path());
        }
    }
}

fn evict_compare_cache_if_needed(compare_root: &Path) -> AppResult<()> {
    let mut entries = Vec::new();
    let mut used = 0_u64;
    for entry in fs::read_dir(compare_root)?.filter_map(Result::ok) {
        if !entry.file_type().is_ok_and(|kind| kind.is_dir()) {
            continue;
        }
        let bytes = tree_bytes(&entry.path());
        used = used.saturating_add(bytes);
        let modified = entry
            .metadata()
            .and_then(|m| m.modified())
            .unwrap_or(UNIX_EPOCH);
        entries.push((modified, bytes, entry.path()));
    }
    if used + COPY_LIMIT <= CACHE_LIMIT {
        return Ok(());
    }
    entries.sort_by_key(|(modified, _, _)| *modified);
    for (_, bytes, path) in entries {
        if used + COPY_LIMIT <= CACHE_LIMIT {
            break;
        }
        if fs::remove_dir_all(&path).is_ok() {
            used = used.saturating_sub(bytes);
        }
    }
    if used + COPY_LIMIT > CACHE_LIMIT {
        return Err(AppError::Validation(
            "Playback cache is full. Saved exports remain available.".into(),
        ));
    }
    Ok(())
}

/// Shared descriptor for single preview and each authorised Compare slot.
pub fn sources(
    original: PathBuf,
    enhanced: Option<PathBuf>,
    original_url: Option<String>,
    enhanced_url: Option<String>,
    converted: bool,
) -> crate::types::VideoComparisonSources {
    crate::types::VideoComparisonSources {
        original_path: original.to_string_lossy().into_owned(),
        enhanced_path: enhanced
            .map(|path| path.to_string_lossy().into_owned())
            .unwrap_or_default(),
        original_url,
        enhanced_url,
        playback_note: if converted {
            "Compatible SDR playback copy · up to 1280 px. Source and saved export are unchanged."
                .into()
        } else {
            String::new()
        },
        combined: None,
        window_start: None,
        full_duration: None,
    }
}

pub fn is_native_playback_container(path: &Path) -> bool {
    matches!(
        path.extension()
            .and_then(|v| v.to_str())
            .unwrap_or("")
            .to_ascii_lowercase()
            .as_str(),
        "mp4" | "mov" | "m4v"
    )
}

#[derive(Debug, Deserialize)]
pub struct PreviewStreamInfo {
    pub codec: String,
    pub fps: f64,
    pub frames: u64,
    pub duration: f64,
}

fn bmff_video_codec(path: &Path) -> Option<&'static str> {
    let moov = read_moov(path)?;
    let mut codec = None;
    iter_bmff_boxes(&moov, |kind, track| {
        kind == *b"trak"
            && iter_bmff_boxes(track, |kind, media| {
                kind == *b"mdia"
                    && iter_bmff_boxes(media, |kind, minf| {
                        kind == *b"minf"
                            && iter_bmff_boxes(minf, |kind, stbl| {
                                kind == *b"stbl"
                                    && iter_bmff_boxes(stbl, |kind, stsd| {
                                        kind == *b"stsd"
                                            && stsd.len() >= 8
                                            && iter_bmff_boxes(&stsd[8..], |tag, _| {
                                                codec = match &tag {
                                                    b"avc1" | b"avc3" => Some("h264"),
                                                    b"hvc1" | b"hev1" => Some("hevc"),
                                                    b"av01" => Some("av1"),
                                                    b"apch" | b"apcn" | b"apcs" | b"apco"
                                                    | b"ap4h" | b"ap4x" => Some("prores"),
                                                    _ => None,
                                                };
                                                codec.is_some()
                                            })
                                    })
                            })
                    })
            })
    });
    codec
}

pub fn supports_direct_playback(
    path: &Path,
    info: &PreviewStreamInfo,
    capabilities: &[String],
) -> bool {
    if info.fps <= 0.0 || info.frames == 0 || info.duration <= 0.0 || has_clean_aperture_crop(path)
    {
        return false;
    }
    // A bundled LGPL runtime can demux H.264/HEVC/ProRes but has no codec
    // context for them. Read the actual ISO BMFF sample entry instead.
    let codec = if is_native_playback_container(path) {
        let family = if path
            .extension()
            .is_some_and(|ext| ext.eq_ignore_ascii_case("mov"))
        {
            "mov"
        } else {
            "mp4"
        };
        bmff_video_codec(path).map(|codec| format!("{family}:{codec}"))
    } else {
        Some(info.codec.clone())
    };
    codec.is_some_and(|codec| capabilities.contains(&codec))
}

/// Playback copies cover this many seconds of the timeline (`prepare_compare_playback`).
pub const PREVIEW_WINDOW_SECONDS: u64 = 10;

/// The start of the window that holds `playhead` (seconds on the shared timeline).
pub fn preview_window_start(playhead: f64) -> u64 {
    let playhead = if playhead.is_finite() {
        playhead.max(0.0)
    } else {
        0.0
    };
    ((playhead / PREVIEW_WINDOW_SECONDS as f64).floor() as u64)
        .saturating_mul(PREVIEW_WINDOW_SECONDS)
}

/// The window a Compare workspace request plays: always one, so no request copies whole clips.
pub fn compare_preview_window(playhead: Option<f64>) -> Option<u64> {
    Some(preview_window_start(playhead.unwrap_or(0.0)))
}

/// How a video without a result (the source alone) plays.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum SourcePreview {
    /// The real file, as it is.
    AsIs,
    /// A playback copy of the 10 s window around the playhead (issue #269: never the whole clip).
    Window,
}

/// `directly_playable`: this webview's codec probe accepts the file as it is. MP4 and MOV
/// need that answer too (PA-07): WebView2 without the HEVC Video Extensions, and the Linux
/// AppImage for H.264/HEVC, open such a file and play its sound over a black picture.
pub fn source_preview_plan(
    path: &Path,
    force_compatible: bool,
    directly_playable: bool,
) -> SourcePreview {
    if !force_compatible && directly_playable && may_play_directly(path) {
        SourcePreview::AsIs
    } else {
        SourcePreview::Window
    }
}

/// Whether the codec probe can name this file's format for the webview at all: MP4, MOV and
/// WebM (`preview_stream_info`); a clean-aperture crop always needs a copy.
pub fn may_play_directly(path: &Path) -> bool {
    let webm = path
        .extension()
        .is_some_and(|ext| ext.eq_ignore_ascii_case("webm"));
    (webm || is_native_playback_container(path)) && !has_clean_aperture_crop(path)
}

pub fn finished_preview_needs_combined(has_result: bool, both_supported: bool) -> bool {
    has_result && !both_supported
}

/// Whether a failed combined (frame-paired) conversion of a finished pair falls back to the two
/// files played side by side, as before windowed playback. A stopped conversion does not, and
/// neither does a pair the webview cannot open as it is: the dual path would copy each such
/// file whole (issue #269), which is what the 10 s window is there to avoid. Each file comes
/// with the codec probe's answer for it: an MP4 or MOV the webview cannot decode would play
/// with no picture (PA-07).
pub fn combined_preview_falls_back(
    error: &AppError,
    force_compatible: bool,
    files: &[(&Path, bool)],
) -> bool {
    let text = error.to_string();
    !(text.contains("cancelled") || text == PLAYBACK_CANCELLED_MESSAGE)
        && !force_compatible
        && files
            .iter()
            .all(|(path, playable)| *playable && !needs_conversion(path))
}

pub fn needs_conversion(path: &Path) -> bool {
    !is_native_playback_container(path) || has_clean_aperture_crop(path)
}

const MAX_MOOV_INSPECT_BYTES: u64 = 32 * 1024 * 1024;

/// Detects QuickTime / ISO BMFF Clean Aperture (`clap` or `tapt` `clef != enof`) crops,
/// such as iPhone `.mov` overscan stabilization margins that AVFoundation crops in `<video>`
/// while FFmpeg decodes the full encoded frame.
pub fn has_clean_aperture_crop(path: &Path) -> bool {
    read_moov(path).is_some_and(|moov| moov_has_clean_aperture_crop(&moov))
}

fn read_moov(path: &Path) -> Option<Vec<u8>> {
    let Ok(mut file) = fs::File::open(path) else {
        return None;
    };
    let Ok(file_len) = file.metadata().map(|m| m.len()) else {
        return None;
    };
    let mut pos = 0_u64;
    let mut header = [0_u8; 16];
    while pos + 8 <= file_len {
        if file.seek(SeekFrom::Start(pos)).is_err() {
            return None;
        }
        if file.read_exact(&mut header[..8]).is_err() {
            return None;
        }
        let raw_size = u32::from_be_bytes([header[0], header[1], header[2], header[3]]) as u64;
        let kind = [header[4], header[5], header[6], header[7]];
        let (box_size, header_len) = if raw_size == 1 {
            if pos + 16 > file_len || file.read_exact(&mut header[8..16]).is_err() {
                return None;
            }
            let large = u64::from_be_bytes([
                header[8], header[9], header[10], header[11], header[12], header[13], header[14],
                header[15],
            ]);
            (large, 16_u64)
        } else if raw_size == 0 {
            (file_len - pos, 8_u64)
        } else {
            (raw_size, 8_u64)
        };
        if box_size < header_len || pos.saturating_add(box_size) > file_len {
            return None;
        }
        if &kind == b"moov" {
            let payload_len = box_size - header_len;
            if payload_len > MAX_MOOV_INSPECT_BYTES {
                return None;
            }
            let mut moov = vec![0_u8; payload_len as usize];
            if file.read_exact(&mut moov).is_err() {
                return None;
            }
            return Some(moov);
        }
        pos = pos.saturating_add(box_size);
    }
    None
}

fn iter_bmff_boxes(mut buf: &[u8], mut visit: impl FnMut([u8; 4], &[u8]) -> bool) -> bool {
    while buf.len() >= 8 {
        let raw_size = u32::from_be_bytes([buf[0], buf[1], buf[2], buf[3]]) as usize;
        let kind = [buf[4], buf[5], buf[6], buf[7]];
        let (box_size, header_len) = if raw_size == 1 {
            if buf.len() < 16 {
                return false;
            }
            let large = u64::from_be_bytes([
                buf[8], buf[9], buf[10], buf[11], buf[12], buf[13], buf[14], buf[15],
            ]);
            let Ok(sz) = usize::try_from(large) else {
                return false;
            };
            (sz, 16)
        } else if raw_size == 0 {
            (buf.len(), 8)
        } else {
            (raw_size, 8)
        };
        if box_size < header_len || box_size > buf.len() {
            return false;
        }
        if visit(kind, &buf[header_len..box_size]) {
            return true;
        }
        buf = &buf[box_size..];
    }
    false
}

fn moov_has_clean_aperture_crop(moov: &[u8]) -> bool {
    iter_bmff_boxes(moov, |kind, payload| {
        if &kind == b"trak" {
            trak_has_clean_aperture_crop(payload)
        } else {
            false
        }
    })
}

fn trak_has_clean_aperture_crop(trak: &[u8]) -> bool {
    iter_bmff_boxes(trak, |kind, payload| match &kind {
        b"tapt" => tapt_has_crop(payload),
        b"mdia" => iter_bmff_boxes(payload, |mk, mp| {
            &mk == b"minf"
                && iter_bmff_boxes(mp, |ik, ip| {
                    &ik == b"stbl"
                        && iter_bmff_boxes(ip, |sk, sp| &sk == b"stsd" && stsd_has_clap_crop(sp))
                })
        }),
        _ => false,
    })
}

fn tapt_has_crop(tapt: &[u8]) -> bool {
    let mut clef: Option<(u32, u32)> = None;
    let mut enof: Option<(u32, u32)> = None;
    iter_bmff_boxes(tapt, |kind, payload| {
        if payload.len() >= 12 {
            let w = u32::from_be_bytes([payload[4], payload[5], payload[6], payload[7]]);
            let h = u32::from_be_bytes([payload[8], payload[9], payload[10], payload[11]]);
            if &kind == b"clef" {
                clef = Some((w, h));
            } else if &kind == b"enof" {
                enof = Some((w, h));
            }
        }
        false
    });
    match (clef, enof) {
        (Some((cw, ch)), Some((ew, eh))) if cw > 0 && ch > 0 && ew > 0 && eh > 0 => {
            cw.abs_diff(ew) > 32768 || ch.abs_diff(eh) > 32768
        }
        _ => false,
    }
}

fn stsd_has_clap_crop(stsd: &[u8]) -> bool {
    if stsd.len() < 8 {
        return false;
    }
    iter_bmff_boxes(&stsd[8..], |_entry_kind, entry_payload| {
        // VisualSampleEntry payload (after 8-byte box header) is 78 bytes:
        // width is at offset 24..26, height at 26..28, child extension boxes at 78..
        if entry_payload.len() < 78 {
            return false;
        }
        let encoded_w = u16::from_be_bytes([entry_payload[24], entry_payload[25]]);
        let encoded_h = u16::from_be_bytes([entry_payload[26], entry_payload[27]]);
        if encoded_w == 0 || encoded_h == 0 {
            return false;
        }
        iter_bmff_boxes(&entry_payload[78..], |ext_kind, ext_payload| {
            if &ext_kind != b"clap" || ext_payload.len() < 32 {
                return false;
            }
            let wn = i32::from_be_bytes([
                ext_payload[0],
                ext_payload[1],
                ext_payload[2],
                ext_payload[3],
            ]);
            let wd = u32::from_be_bytes([
                ext_payload[4],
                ext_payload[5],
                ext_payload[6],
                ext_payload[7],
            ]);
            let hn = i32::from_be_bytes([
                ext_payload[8],
                ext_payload[9],
                ext_payload[10],
                ext_payload[11],
            ]);
            let hd = u32::from_be_bytes([
                ext_payload[12],
                ext_payload[13],
                ext_payload[14],
                ext_payload[15],
            ]);
            let hon = i32::from_be_bytes([
                ext_payload[16],
                ext_payload[17],
                ext_payload[18],
                ext_payload[19],
            ]);
            let hod = u32::from_be_bytes([
                ext_payload[20],
                ext_payload[21],
                ext_payload[22],
                ext_payload[23],
            ]);
            let von = i32::from_be_bytes([
                ext_payload[24],
                ext_payload[25],
                ext_payload[26],
                ext_payload[27],
            ]);
            let vod = u32::from_be_bytes([
                ext_payload[28],
                ext_payload[29],
                ext_payload[30],
                ext_payload[31],
            ]);
            if wd == 0 || hd == 0 || hod == 0 || vod == 0 || wn <= 0 || hn <= 0 {
                return false;
            }
            let clean_w = f64::from(wn) / f64::from(wd);
            let clean_h = f64::from(hn) / f64::from(hd);
            let h_off = f64::from(hon) / f64::from(hod);
            let v_off = f64::from(von) / f64::from(vod);
            (clean_w - f64::from(encoded_w)).abs() > 0.5
                || (clean_h - f64::from(encoded_h)).abs() > 0.5
                || h_off.abs() > 0.5
                || v_off.abs() > 0.5
        })
    })
}

fn check_cancelled(cancel: &AtomicBool) -> AppResult<()> {
    if cancel.load(Ordering::SeqCst) {
        Err(AppError::Validation(PLAYBACK_CANCELLED_MESSAGE.into()))
    } else {
        Ok(())
    }
}

fn cache_key(source: &Path) -> AppResult<String> {
    let metadata = source.metadata()?;
    let modified = metadata
        .modified()?
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_nanos();
    let mut hash = Sha256::new();
    hash.update(format!(
        "playback-v2:{}:{}:{}",
        source.display(),
        metadata.len(),
        modified
    ));
    let hex: String = hash
        .finalize()
        .iter()
        .map(|byte| format!("{byte:02x}"))
        .collect();
    let ext = if cfg!(target_os = "macos") {
        "mp4"
    } else {
        "webm"
    };
    Ok(format!("{hex}.{ext}"))
}

/// The size of every file below `work`, however deep the converter put it. Links are
/// not followed: a link to a large file or to a folder above is not data the
/// conversion wrote, and a link back up cannot make the count run for ever.
fn tree_bytes(work: &Path) -> u64 {
    let mut total = 0_u64;
    let mut folders = vec![work.to_path_buf()];
    while let Some(folder) = folders.pop() {
        let Ok(entries) = fs::read_dir(&folder) else {
            continue;
        };
        for entry in entries.filter_map(Result::ok) {
            let Ok(kind) = entry.file_type() else {
                continue;
            };
            if kind.is_dir() {
                folders.push(entry.path());
            } else if kind.is_file() {
                total = total.saturating_add(entry.metadata().map_or(0, |m| m.len()));
            }
        }
    }
    total
}

#[cfg(all(test, unix))]
fn run_conversion(
    command: Command,
    work: &Path,
    cancel: Arc<AtomicBool>,
    report: impl Fn(serde_json::Value) + Send + 'static,
    timeout: Duration,
    size_limit: u64,
) -> AppResult<()> {
    run_conversion_with_pid(command, work, cancel, report, timeout, size_limit, None)
}

fn run_conversion_with_pid(
    mut command: Command,
    work: &Path,
    cancel: Arc<AtomicBool>,
    report: impl Fn(serde_json::Value) + Send + 'static,
    timeout: Duration,
    size_limit: u64,
    active_pid: Option<&AtomicU32>,
) -> AppResult<()> {
    command
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    // The converter starts FFmpeg or the system media helper. They run in its group,
    // so stopping the conversion stops them too.
    lead_own_group(&mut command);
    let mut child = command.spawn()?;
    if let Some(slot) = active_pid {
        slot.store(child.id(), Ordering::SeqCst);
    }
    let tree = ProcessTree::new(&child);
    let stdout = child.stdout.take().expect("piped converter stdout");
    let stderr = child.stderr.take().expect("piped converter stderr");
    let overflowed = Arc::new(AtomicBool::new(false));
    let progress_overflowed = Arc::clone(&overflowed);
    let progress = thread::spawn(move || {
        let mut reader = BufReader::new(stdout);
        let mut line = Vec::new();
        loop {
            match read_frame(&mut reader, MAX_CONVERTER_LINE_BYTES, &mut line) {
                Ok(Frame::Line) => {}
                Ok(Frame::End) | Err(_) => break,
                Ok(Frame::TooLong) => {
                    progress_overflowed.store(true, Ordering::SeqCst);
                    break;
                }
            }
            if let Ok(value) = serde_json::from_slice(&line) {
                report(value);
            }
        }
    });
    let errors = thread::spawn(move || {
        let mut reader = BufReader::new(stderr);
        let mut message = String::new();
        let _ = reader.by_ref().take(8192).read_to_string(&mut message);
        let _ = std::io::copy(&mut reader, &mut std::io::sink());
        message
    });
    let started = Instant::now();
    let result = loop {
        let bytes = tree_bytes(work);
        let problem = if cancel.load(Ordering::SeqCst) {
            Some(PLAYBACK_CANCELLED_MESSAGE)
        } else if started.elapsed() > timeout {
            Some("Playback conversion exceeded 30 minutes. Open the saved video in an external player.")
        } else if overflowed.load(Ordering::SeqCst) {
            Some("The playback converter sent a message that is too long.")
        } else if bytes > size_limit {
            Some("Playback copy exceeded its disk budget. Open the saved video in an external player.")
        } else {
            None
        };
        if let Some(message) = problem {
            tree.terminate();
            let _ = child.kill();
            let _ = tree.wait(&mut child);
            break Err(AppError::Validation(message.into()));
        }
        match tree.try_wait(&mut child) {
            Ok(Some(status)) => {
                break if status.success() {
                    Ok(())
                } else {
                    Err(AppError::Worker("Playback conversion failed".into()))
                }
            }
            Ok(None) => thread::sleep(Duration::from_millis(20)),
            Err(error) => {
                tree.terminate();
                let _ = child.kill();
                let _ = tree.wait(&mut child);
                break Err(error.into());
            }
        }
    };
    // Whatever ended the converter, nothing it started may keep the pipes or the
    // work folder.
    tree.terminate();
    if let Some(slot) = active_pid {
        slot.store(0, Ordering::SeqCst);
    }
    let _ = progress.join();
    let message = errors.join().unwrap_or_default();
    match result {
        Err(AppError::Worker(_)) => Err(AppError::Worker(format!(
            "Could not create a compatible playback copy: {}",
            message.trim()
        ))),
        other => other,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn cancellation_is_owned_by_the_request() {
        let control = VideoPreviewControl::default();
        let old = control.begin("old").unwrap();
        let new = control.begin("new").unwrap();
        assert!(old.load(Ordering::SeqCst));
        control.cancel("old").unwrap();
        assert!(!new.load(Ordering::SeqCst));
        control.cancel("new").unwrap();
        assert!(new.load(Ordering::SeqCst));
    }

    #[test]
    fn legacy_containers_need_a_playback_copy() {
        for name in ["old.AVI", "tape.MPG", "capture.wmv", "result.mkv"] {
            assert!(needs_conversion(Path::new(name)));
        }
        assert!(!needs_conversion(Path::new("export.MP4")));
    }

    #[test]
    fn playback_copies_use_platform_container() {
        let directory = tempfile::tempdir().unwrap();
        let source = directory.path().join("clip.mkv");
        fs::write(&source, b"video").unwrap();
        let expected = if cfg!(target_os = "macos") {
            ".mp4"
        } else {
            ".webm"
        };
        assert!(cache_key(&source).unwrap().ends_with(expected));
    }

    #[test]
    fn changed_source_has_a_new_cache_key() {
        let directory = tempfile::tempdir().unwrap();
        let path = directory.path().join("source.avi");
        fs::write(&path, "old").unwrap();
        let first = cache_key(&path).unwrap();
        fs::write(&path, "new content").unwrap();
        assert_ne!(first, cache_key(&path).unwrap());
    }

    #[cfg(unix)]
    #[test]
    fn cancellation_stops_the_owned_process_and_cleans_its_work() {
        let directory = tempfile::tempdir().unwrap();
        let cancel = Arc::new(AtomicBool::new(false));
        let signal = Arc::clone(&cancel);
        let mut command = Command::new("/bin/sh");
        command.args(["-c", "echo '{\"frame\":1}'; exec sleep 30"]);
        let started = Instant::now();
        let result = run_conversion(
            command,
            directory.path(),
            cancel,
            move |_| {
                signal.store(true, Ordering::SeqCst);
            },
            Duration::from_secs(5),
            1024,
        );
        assert_eq!(result.unwrap_err().to_string(), PLAYBACK_CANCELLED_MESSAGE);
        assert!(started.elapsed() < Duration::from_secs(3));
    }

    #[cfg(unix)]
    #[test]
    fn a_line_that_never_ends_stops_the_converter() {
        let directory = tempfile::tempdir().unwrap();
        let mut command = Command::new("/bin/sh");
        command.args(["-c", "exec tr '\\0' x < /dev/zero"]);
        let started = Instant::now();
        let result = run_conversion(
            command,
            directory.path(),
            Arc::new(AtomicBool::new(false)),
            |_| {},
            Duration::from_secs(20),
            1024,
        );
        assert!(result.unwrap_err().to_string().contains("too long"));
        assert!(started.elapsed() < Duration::from_secs(10));
    }

    #[cfg(unix)]
    fn wait_until_stopped(pid: u32) -> bool {
        // 15 s, not 5: a loaded CI runner once needed just over 5 s to end the helper
        // (12-12: gone by the time the message was built). A missed kill still fails,
        // because the helper sleeps for 60 s.
        let deadline = Instant::now() + Duration::from_secs(15);
        while crate::process_tree::process_is_running(pid) && Instant::now() < deadline {
            thread::sleep(Duration::from_millis(20));
        }
        !crate::process_tree::process_is_running(pid)
    }

    #[cfg(unix)]
    #[test]
    fn cancelling_a_conversion_ends_the_helpers_it_started() {
        let work = tempfile::tempdir().unwrap();
        let pids = tempfile::tempdir().unwrap();
        let pid_file = pids.path().join("helper.pid");
        let cancel = Arc::new(AtomicBool::new(false));
        let signal = Arc::clone(&cancel);
        let started = Instant::now();
        let mut command = Command::new("/bin/sh");
        // Like FFmpeg under the Python converter: a helper that outlives a kill of
        // its parent unless the whole tree is ended.
        command
            .arg("-c")
            .arg("sleep 60 & echo $! > \"$1\"; echo '{\"frame\":1}'; wait")
            .arg("sh")
            .arg(&pid_file);
        let result = run_conversion(
            command,
            work.path(),
            cancel,
            move |_| signal.store(true, Ordering::SeqCst),
            Duration::from_secs(20),
            1 << 30,
        );
        assert_eq!(result.unwrap_err().to_string(), PLAYBACK_CANCELLED_MESSAGE);
        // The helper holds the converter's output pipe; ending it frees the reader.
        assert!(started.elapsed() < Duration::from_secs(10));
        let helper: u32 = fs::read_to_string(&pid_file)
            .unwrap()
            .trim()
            .parse()
            .unwrap();
        // Failed once on a Linux runner (2026-11-25) and never locally: say what the helper
        // was doing, so the next failure tells a missed kill from a slow one.
        assert!(
            wait_until_stopped(helper),
            "the helper still runs: {}",
            fs::read_to_string(format!("/proc/{helper}/stat"))
                .unwrap_or_else(|_| "no /proc".into())
        );
    }

    #[cfg(unix)]
    #[test]
    fn every_way_a_conversion_ends_ends_its_helpers() {
        let pids = tempfile::tempdir().unwrap();
        for (index, how) in ["exit 0", "exit 1", "sleep 30"].into_iter().enumerate() {
            let work = tempfile::tempdir().unwrap();
            let pid_file = pids.path().join(format!("helper-{index}.pid"));
            let mut command = Command::new("/bin/sh");
            command
                .arg("-c")
                .arg(format!(
                    "sleep 60 > /dev/null 2>&1 & echo $! > \"$1\"; {how}"
                ))
                .arg("sh")
                .arg(&pid_file);
            let _ = run_conversion(
                command,
                work.path(),
                Arc::new(AtomicBool::new(false)),
                |_| {},
                Duration::from_millis(300),
                1 << 30,
            );
            let helper: u32 = fs::read_to_string(&pid_file)
                .unwrap()
                .trim()
                .parse()
                .unwrap();
            assert!(wait_until_stopped(helper), "{how}: the helper still runs");
        }
    }

    #[cfg(unix)]
    #[test]
    fn intermediates_in_subfolders_count_against_the_disk_budget() {
        let directory = tempfile::tempdir().unwrap();
        let mut command = Command::new("/bin/sh");
        command.current_dir(directory.path()).args([
            "-c",
            "mkdir -p deep/er; printf 'sixteen bytes...' > deep/er/partial.tmp; exec sleep 30",
        ]);
        let started = Instant::now();
        let result = run_conversion(
            command,
            directory.path(),
            Arc::new(AtomicBool::new(false)),
            |_| {},
            Duration::from_secs(5),
            8,
        );
        assert!(result.unwrap_err().to_string().contains("disk budget"));
        assert!(started.elapsed() < Duration::from_secs(3));
    }

    #[cfg(unix)]
    #[test]
    fn the_disk_budget_counts_files_and_never_follows_links() {
        let outside = tempfile::tempdir().unwrap();
        fs::write(outside.path().join("big.bin"), vec![0_u8; 4096]).unwrap();
        fs::create_dir(outside.path().join("folder")).unwrap();
        fs::write(
            outside.path().join("folder").join("big.bin"),
            vec![0_u8; 4096],
        )
        .unwrap();
        let work = tempfile::tempdir().unwrap();
        std::os::unix::fs::symlink(outside.path().join("big.bin"), work.path().join("file"))
            .unwrap();
        std::os::unix::fs::symlink(outside.path().join("folder"), work.path().join("folder"))
            .unwrap();
        // A loop must not make the count run for ever.
        std::os::unix::fs::symlink(work.path(), work.path().join("loop")).unwrap();
        fs::create_dir_all(work.path().join("a").join("b")).unwrap();
        fs::write(work.path().join("a").join("b").join("one"), vec![0_u8; 100]).unwrap();
        fs::write(work.path().join("two"), vec![0_u8; 50]).unwrap();
        assert_eq!(tree_bytes(work.path()), 150);
    }

    #[cfg(unix)]
    #[test]
    fn disk_and_time_limits_stop_the_converter() {
        for disk_limit in [true, false] {
            let directory = tempfile::tempdir().unwrap();
            let mut command = Command::new("/bin/sh");
            command.current_dir(directory.path()).args([
                "-c",
                "printf 'sixteen bytes...' > partial.tmp; exec sleep 30",
            ]);
            let started = Instant::now();
            let result = run_conversion(
                command,
                directory.path(),
                Arc::new(AtomicBool::new(false)),
                |_| {},
                if disk_limit {
                    Duration::from_secs(5)
                } else {
                    Duration::from_millis(50)
                },
                if disk_limit { 8 } else { 1024 },
            );
            let error = result.unwrap_err().to_string();
            assert!(error.contains(if disk_limit {
                "disk budget"
            } else {
                "exceeded"
            }));
            assert!(started.elapsed() < Duration::from_secs(3));
        }
    }

    #[cfg(unix)]
    #[test]
    fn failed_conversion_removes_partial_files_and_shutdown_clears_cache() {
        let directory = tempfile::tempdir().unwrap();
        let source = directory.path().join("source.avi");
        fs::write(&source, "source unchanged").unwrap();
        let work = directory.path().join("work");
        let control = VideoPreviewControl::default();
        let mut command = Command::new("/bin/sh");
        command.args([
            "-c",
            "printf partial > \"$2\"; echo conversion-failed >&2; exit 1",
        ]);
        let result = control.convert(
            &source,
            &work,
            command,
            control.begin("test").unwrap(),
            |_| {},
        );
        assert!(result
            .unwrap_err()
            .to_string()
            .contains("conversion-failed"));
        let cache = fs::read_dir(&work).unwrap().next().unwrap().unwrap().path();
        assert_eq!(fs::read_dir(&cache).unwrap().count(), 0);
        assert_eq!(fs::read_to_string(&source).unwrap(), "source unchanged");
        control.shutdown();
        assert!(cache.exists());
        control.shutdown_permanently();
        assert!(!cache.exists());
    }

    #[test]
    fn compare_cache_key_is_stable_across_swaps_and_sensitive_to_kept_frames_and_contents() {
        let dir = tempfile::tempdir().unwrap();
        let a = dir.path().join("a.mp4");
        let b = dir.path().join("b.mp4");
        fs::write(&a, b"alpha").unwrap();
        fs::write(&b, b"bravo").unwrap();
        let in_a = ComparePlaybackInput {
            path: a.clone(),
            kept_frames: None,
            start_frame: None,
            end_frame: None,
            image_sequence: false,
            sequence_fps: None,
        };
        let in_b = ComparePlaybackInput {
            path: b.clone(),
            kept_frames: Some(30),
            start_frame: None,
            end_frame: None,
            image_sequence: false,
            sequence_fps: None,
        };
        let (key_ab, map_ab, uniq_ab) =
            canonicalize_compare_inputs(&[in_a.clone(), in_b.clone()], false, None).unwrap();
        let (key_ba, map_ba, uniq_ba) =
            canonicalize_compare_inputs(&[in_b.clone(), in_a.clone()], false, None).unwrap();
        let (key_ab_mp4, _, _) =
            canonicalize_compare_inputs(&[in_a.clone(), in_b.clone()], true, None).unwrap();
        assert_eq!(key_ab, key_ba);
        assert_ne!(key_ab, key_ab_mp4);
        assert_eq!(uniq_ab.len(), 2);
        assert_eq!(uniq_ba.len(), 2);
        assert_eq!(map_ab, vec![0, 1]);
        assert_eq!(map_ba, vec![1, 0]);

        let in_b_more = ComparePlaybackInput {
            path: b.clone(),
            kept_frames: Some(45),
            start_frame: None,
            end_frame: None,
            image_sequence: false,
            sequence_fps: None,
        };
        let (key_diff_kept, _, _) =
            canonicalize_compare_inputs(&[in_a.clone(), in_b_more], false, None).unwrap();
        assert_ne!(key_ab, key_diff_kept);

        fs::write(&b, b"bravo-changed").unwrap();
        let (key_diff_bytes, _, _) =
            canonicalize_compare_inputs(&[in_a, in_b], false, None).unwrap();
        assert_ne!(key_ab, key_diff_bytes);
    }

    #[cfg(unix)]
    #[test]
    fn compare_playback_cache_persists_across_sessions_and_cleans_failed_work() {
        let dir = tempfile::tempdir().unwrap();
        let a = dir.path().join("a.mp4");
        let b = dir.path().join("b.mp4");
        fs::write(&a, b"one").unwrap();
        fs::write(&b, b"two").unwrap();
        let work = dir.path().join("work");
        let inputs = vec![
            ComparePlaybackInput {
                path: a.clone(),
                kept_frames: None,
                start_frame: None,
                end_frame: None,
                image_sequence: false,
                sequence_fps: None,
            },
            ComparePlaybackInput {
                path: b.clone(),
                kept_frames: Some(24),
                start_frame: None,
                end_frame: None,
                image_sequence: false,
                sequence_fps: None,
            },
        ];

        let mut fail_cmd = Command::new("/bin/sh");
        fail_cmd.args(["-c", "echo boom >&2; exit 1"]);
        let control = VideoPreviewControl::default();
        let err = control
            .convert_compare(
                &inputs,
                &work,
                false,
                None,
                || Ok(fail_cmd),
                control.begin("fail").unwrap(),
                |_| {},
            )
            .unwrap_err();
        assert!(err.to_string().contains("boom"));
        assert!(!control
            .is_compare_cached(&inputs, &work, false, None)
            .unwrap());

        let mut ok_cmd = Command::new("/bin/sh");
        ok_cmd.args([
            "-c",
            r#"
            req="$1"
            dir=$(dirname "$req")
            printf 'webm-bytes' > "$dir/combined.webm"
            printf 'audio-bytes' > "$dir/audio-0.webm"
            cat > "$dir/manifest.json" <<'EOF'
{"width":128,"height":148,"duration":1.0,"slots":[{"x":0,"y":0,"width":128,"height":72,"fps":30.0,"duration":3.0,"frames":90,"has_audio":true,"audio_file":"audio-0.webm"},{"x":0,"y":76,"width":128,"height":72,"fps":24.0,"duration":1.0,"frames":24,"has_audio":false,"audio_file":null}]}
EOF
            "#,
        ]);
        let prepared = control
            .convert_compare(
                &inputs,
                &work,
                false,
                None,
                || Ok(ok_cmd),
                control.begin("ok").unwrap(),
                |_| {},
            )
            .unwrap();
        assert_eq!(prepared.width, 128);
        assert_eq!(prepared.slots.len(), 2);
        assert!(prepared.video_path.is_file());
        assert!(prepared.slots[0].audio_path.as_ref().unwrap().is_file());
        assert!(prepared.slots[1].audio_path.is_none());

        // Shutdown must keep the content-stable compare cache intact for the next session.
        control.shutdown();
        assert!(prepared.video_path.is_file());

        let next_session = VideoPreviewControl::default();
        assert!(next_session
            .is_compare_cached(&inputs, &work, false, None)
            .unwrap());
        assert!(!next_session
            .is_compare_cached(&inputs, &work, true, None)
            .unwrap());
        // Swapped order hits the same cached combined video and remaps slot rects without even building a command.
        let swapped = vec![inputs[1].clone(), inputs[0].clone()];
        let cached = next_session
            .convert_compare(
                &swapped,
                &work,
                false,
                None,
                || {
                    Err(AppError::Worker(
                        "helper should not be needed on cache hit".into(),
                    ))
                },
                next_session.begin("hit").unwrap(),
                |_| {},
            )
            .unwrap();
        assert_eq!(cached.video_path, prepared.video_path);
        assert_eq!(cached.slots[0].y, 76);
        assert_eq!(cached.slots[1].y, 0);
        assert!(cached.slots[0].audio_path.is_none());
        assert!(cached.slots[1].audio_path.is_some());
    }

    #[test]
    fn failed_combined_preview_falls_back_to_two_sources_unless_cancelled() {
        let mp4 = [
            (Path::new("original.mp4"), true),
            (Path::new("result.mp4"), true),
        ];
        // An odd stream or a helper error still leaves the two real files to play side by side.
        assert!(combined_preview_falls_back(
            &AppError::Worker("compare conversion failed: unsupported stream".into()),
            false,
            &mp4
        ));
        assert!(combined_preview_falls_back(
            &AppError::Validation("The preview source has no frame rate.".into()),
            false,
            &mp4
        ));
        // A stopped conversion stays stopped.
        assert!(!combined_preview_falls_back(
            &AppError::Validation(PLAYBACK_CANCELLED_MESSAGE.into()),
            false,
            &mp4
        ));
        assert!(!combined_preview_falls_back(
            &AppError::Worker("video job cancelled".into()),
            false,
            &mp4
        ));
    }

    #[test]
    fn failed_preview_window_never_falls_back_to_a_whole_clip_copy() {
        // Issue #269: the dual sources convert every file the webview cannot open as a whole
        // clip (WebM on Windows and Linux, a 30-minute limit). After a failed 10 s window only
        // files that play as they are may fall back; anything else reports the window's error.
        let error = AppError::Worker("compare conversion failed: helper seek".into());
        let mkv = [
            (Path::new("original.mkv"), true),
            (Path::new("result.mp4"), true),
        ];
        assert!(!combined_preview_falls_back(&error, false, &mkv));
        let webm = [
            (Path::new("original.mp4"), true),
            (Path::new("result.webm"), true),
        ];
        assert!(!combined_preview_falls_back(&error, false, &webm));
        // A compatible copy was asked for: the real files are what failed to play.
        let mp4 = [
            (Path::new("original.mp4"), true),
            (Path::new("result.mp4"), true),
        ];
        assert!(!combined_preview_falls_back(&error, true, &mp4));
        assert!(combined_preview_falls_back(&error, false, &mp4));
    }

    #[test]
    fn failed_preview_window_falls_back_only_to_files_the_probe_accepts() {
        // PA-07: a HEVC source MP4 the webview cannot decode (WebView2 without the HEVC Video
        // Extensions) would play its sound over a black picture beside the result.
        let error = AppError::Worker("compare conversion failed: helper seek".into());
        let hevc_source = [
            (Path::new("original.mp4"), false),
            (Path::new("result.mp4"), true),
        ];
        assert!(!combined_preview_falls_back(&error, false, &hevc_source));
        let mov_result = [
            (Path::new("original.mp4"), true),
            (Path::new("result.mov"), false),
        ];
        assert!(!combined_preview_falls_back(&error, false, &mov_result));
    }

    #[test]
    fn source_preview_never_copies_a_whole_clip() {
        // Issue #269 follow-up (lane 437): before a result exists, a source the webview
        // cannot open as it is plays from a 10 s window, never from a whole-clip copy.
        let mkv = Path::new("original.mkv");
        let mp4 = Path::new("original.mp4");
        assert_eq!(
            source_preview_plan(mkv, false, false),
            SourcePreview::Window
        );
        assert_eq!(source_preview_plan(mp4, true, false), SourcePreview::Window);
        assert_eq!(source_preview_plan(mkv, true, true), SourcePreview::Window);
        // A file this webview plays (its codec probe said so) needs no copy at all.
        let webm = Path::new("original.webm");
        assert_eq!(source_preview_plan(webm, false, true), SourcePreview::AsIs);
        assert_eq!(source_preview_plan(mp4, false, true), SourcePreview::AsIs);
        // Only formats the codec probe can name are worth probing.
        assert!(may_play_directly(webm));
        assert!(!may_play_directly(mkv));
        assert!(!may_play_directly(Path::new("original.avi")));
    }

    #[test]
    fn source_mp4_or_mov_plays_as_is_only_when_the_probe_accepts_it() {
        // PA-07: an MP4 or MOV shown alone was played as it is without asking the codec probe.
        // A HEVC MP4 in WebView2 without the HEVC Video Extensions, or H.264 in the Linux
        // AppImage (no GStreamer decoder), then played its sound over a black picture.
        for name in ["original.mp4", "original.mov", "original.m4v"] {
            let path = Path::new(name);
            assert_eq!(
                source_preview_plan(path, false, false),
                SourcePreview::Window,
                "{name}"
            );
            assert_eq!(
                source_preview_plan(path, false, true),
                SourcePreview::AsIs,
                "{name}"
            );
        }
        // A probe answer cannot make a format the probe does not name play as it is.
        assert_eq!(
            source_preview_plan(Path::new("original.mkv"), false, true),
            SourcePreview::Window
        );
    }

    #[test]
    fn compare_workspace_plays_the_window_around_its_playhead() {
        // The Compare workspace makes the same 10 s windows as the preview, not whole clips.
        assert_eq!(compare_preview_window(None), Some(0));
        assert_eq!(compare_preview_window(Some(9.99)), Some(0));
        assert_eq!(compare_preview_window(Some(1205.5)), Some(1200));
        assert_eq!(compare_preview_window(Some(-3.0)), Some(0));
        assert_eq!(compare_preview_window(Some(f64::NAN)), Some(0));
        assert_eq!(preview_window_start(29.0), 20);
    }

    #[test]
    fn long_supported_h264_result_should_play_directly() {
        // A 31-minute H.264 MP4 pair supported by WebView2 or WebKitGTK must
        // bypass the full combined conversion, regardless of clip length.
        assert!(!finished_preview_needs_combined(true, true));
        let dir = tempfile::tempdir().unwrap();
        let source = dir.path().join("original.mp4");
        let result = dir.path().join("result.mp4");
        let mut entry = vec![0_u8; 8];
        entry.extend(bmff_box(b"avc1", &[0; 78]));
        let movie = bmff_box(
            b"moov",
            &bmff_box(
                b"trak",
                &bmff_box(
                    b"mdia",
                    &bmff_box(b"minf", &bmff_box(b"stbl", &bmff_box(b"stsd", &entry))),
                ),
            ),
        );
        fs::write(&source, &movie).unwrap();
        fs::write(&result, &movie).unwrap();
        let probe = PreviewStreamInfo {
            // In the shipped LGPL helper the H.264 codec context is absent.
            codec: "mp4:".into(),
            fps: 30.0,
            frames: 31 * 60 * 30,
            duration: 31.0 * 60.0,
        };
        let codecs = vec!["mp4:h264".into()];
        let supported = [&source, &result]
            .iter()
            .all(|path| supports_direct_playback(path, &probe, &codecs));
        assert!(!finished_preview_needs_combined(true, supported));
        assert!(finished_preview_needs_combined(
            true,
            supports_direct_playback(&result, &probe, &[])
        ));
    }

    #[test]
    fn preview_window_cache_separates_playheads_and_preserves_swap_hits() {
        let directory = tempfile::tempdir().unwrap();
        let a = directory.path().join("a.mp4");
        let b = directory.path().join("b.mp4");
        fs::write(&a, b"a").unwrap();
        fs::write(&b, b"b").unwrap();
        let inputs = [a, b].map(|path| ComparePlaybackInput {
            path,
            kept_frames: None,
            start_frame: None,
            end_frame: None,
            image_sequence: false,
            sequence_fps: None,
        });
        let key = |inputs: &[ComparePlaybackInput], start| {
            canonicalize_compare_inputs(inputs, false, start).unwrap().0
        };
        assert_ne!(key(&inputs, None), key(&inputs, Some(0)));
        assert_ne!(key(&inputs, Some(0)), key(&inputs, Some(1200)));
        assert_eq!(
            key(&inputs, Some(1200)),
            key(&[inputs[1].clone(), inputs[0].clone()], Some(1200))
        );
    }

    fn bmff_box(kind: &[u8; 4], payload: &[u8]) -> Vec<u8> {
        let size = (8 + payload.len()) as u32;
        let mut out = Vec::with_capacity(size as usize);
        out.extend_from_slice(&size.to_be_bytes());
        out.extend_from_slice(kind);
        out.extend_from_slice(payload);
        out
    }

    #[test]
    fn quicktime_clean_aperture_crops_require_playback_normalization() {
        let directory = tempfile::tempdir().unwrap();

        // Build an ISO BMFF visual sample entry (960 x 720) with a centered 872 x 654 `clap` box.
        let mut clap = Vec::new();
        for &(n, d) in &[(872_i32, 1_u32), (654, 1), (0, 1), (0, 1)] {
            clap.extend_from_slice(&n.to_be_bytes());
            clap.extend_from_slice(&d.to_be_bytes());
        }
        let clap_box = bmff_box(b"clap", &clap);
        let mut avc1_payload = vec![0_u8; 78];
        avc1_payload[24..26].copy_from_slice(&960_u16.to_be_bytes());
        avc1_payload[26..28].copy_from_slice(&720_u16.to_be_bytes());
        avc1_payload.extend_from_slice(&clap_box);
        let avc1 = bmff_box(b"avc1", &avc1_payload);
        let mut stsd_payload = vec![0_u8; 8];
        stsd_payload[4..8].copy_from_slice(&1_u32.to_be_bytes());
        stsd_payload.extend_from_slice(&avc1);
        let stsd = bmff_box(b"stsd", &stsd_payload);
        let stbl = bmff_box(b"stbl", &stsd);
        let minf = bmff_box(b"minf", &stbl);
        let mdia = bmff_box(b"mdia", &minf);
        let trak = bmff_box(b"trak", &mdia);
        let moov = bmff_box(b"moov", &trak);

        let cropped_mov = directory.path().join("iphone_stabilised.mov");
        let mut file_bytes = bmff_box(b"ftyp", b"qt  \0\0\x02\0qt  ");
        file_bytes.extend_from_slice(&moov);
        fs::write(&cropped_mov, &file_bytes).unwrap();
        assert!(has_clean_aperture_crop(&cropped_mov));
        assert!(needs_conversion(&cropped_mov));

        // Identity `clap` (960 x 720 inside 960 x 720, zero offset) needs no conversion.
        let mut same_clap = Vec::new();
        for &(n, d) in &[(960_i32, 1_u32), (720, 1), (0, 1), (0, 1)] {
            same_clap.extend_from_slice(&n.to_be_bytes());
            same_clap.extend_from_slice(&d.to_be_bytes());
        }
        let mut plain_avc1 = vec![0_u8; 78];
        plain_avc1[24..26].copy_from_slice(&960_u16.to_be_bytes());
        plain_avc1[26..28].copy_from_slice(&720_u16.to_be_bytes());
        plain_avc1.extend_from_slice(&bmff_box(b"clap", &same_clap));
        let mut plain_stsd = vec![0_u8; 8];
        plain_stsd[4..8].copy_from_slice(&1_u32.to_be_bytes());
        plain_stsd.extend_from_slice(&bmff_box(b"avc1", &plain_avc1));
        let plain_moov = bmff_box(
            b"moov",
            &bmff_box(
                b"trak",
                &bmff_box(
                    b"mdia",
                    &bmff_box(b"minf", &bmff_box(b"stbl", &bmff_box(b"stsd", &plain_stsd))),
                ),
            ),
        );
        let plain_mp4 = directory.path().join("plain.mp4");
        fs::write(&plain_mp4, plain_moov).unwrap();
        assert!(!has_clean_aperture_crop(&plain_mp4));
        assert!(!needs_conversion(&plain_mp4));
    }

    #[test]
    fn shutdown_closes_begin_until_reopen_restores_it() {
        let control = VideoPreviewControl::default();
        assert!(control.begin("before-switch").is_ok());
        control.shutdown();
        let err = control.begin("during-switch").unwrap_err();
        assert!(
            err.to_string().contains("invalid playback request"),
            "{err}"
        );
        control.reopen();
        let cancel = control
            .begin("after-switch")
            .expect("reopen restores playback");
        assert!(!cancel.load(Ordering::SeqCst));
    }
}
