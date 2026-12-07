//! The dust and scratches the engine finds on a photo by itself (engine feature `dust_find`).
//!
//! The engine writes what it found as a packed mask in a folder of the host's; the host keeps
//! it apart from the person's own strokes (repair_mask.rs). The mask the Dust & scratches step
//! gets is the found marks with the strokes drawn over them, so the person can add marks and
//! take found ones out (`step_mask_path` in commands.rs). Finding again replaces the found
//! marks and leaves the strokes alone.

use std::{
    collections::HashMap,
    fs,
    path::{Path, PathBuf},
    sync::{
        atomic::{AtomicU64, Ordering},
        mpsc::{channel, Receiver, Sender},
        Arc, Mutex,
    },
    time::Duration,
};

use base64::Engine as _;
use serde::Serialize;
use serde_json::{json, Value};
use tauri::{AppHandle, State};

use crate::{
    error::{AppError, AppResult},
    repair_mask::encode_grey_png,
    state::{emit_state_changed, lock, AppState},
};

/// The engine feature that answers `dust_find_request`.
pub const FEATURE: &str = "dust_find";
/// The longest a search of one photo may take; a 24 megapixel scan needs seconds.
const ANSWER_TIMEOUT: Duration = Duration::from_secs(900);
/// The packed mask's first four bytes (see core/dust_detect.py, `write_found`).
const MAGIC: &[u8; 4] = b"LSRD";
/// The engine lists at most this many marks.
const MAX_LISTED: usize = 5000;
const DEFAULT_SENSITIVITY: f64 = 0.35;
/// The job id of a `cancel_request` that stops a search (core: worker/dust_find.py `JOB_PREFIX`).
fn cancel_job_id(request_id: u64) -> String {
    format!("dust:{request_id}")
}
/// What a photo with found marks says when their file is gone or is not its size.
pub const FOUND_LOST: &str = "The marks LocalSR found on this photo are no longer saved. Find \
    them again, or clear them.";

/// The folder the host keeps the found marks in, beside the drawn masks.
pub fn found_root(next_root: &Path) -> PathBuf {
    next_root.join("found")
}

fn is_safe_media_id(media_id: &str) -> bool {
    if media_id.is_empty() || media_id.contains(['/', '\\', '\0']) {
        return false;
    }
    let mut components = Path::new(media_id).components();
    matches!(
        (components.next(), components.next()),
        (Some(std::path::Component::Normal(_)), None)
    )
}

fn mask_file(root: &Path, media_id: &str) -> PathBuf {
    root.join(format!("{media_id}.bin"))
}

fn marks_file(root: &Path, media_id: &str) -> PathBuf {
    root.join(format!("{media_id}.json"))
}

/// Deletes a photo's found marks.
pub fn remove_found_of(root: &Path, media_id: &str) {
    if !is_safe_media_id(media_id) {
        return;
    }
    let _ = fs::remove_file(mask_file(root, media_id));
    let _ = fs::remove_file(marks_file(root, media_id));
    let _ = fs::remove_file(root.join(format!("{media_id}.bin.part")));
}

/// Deletes every photo's found marks.
pub fn remove_all_found(root: &Path) {
    let _ = fs::remove_dir_all(root);
}

/// The requests waiting for the engine's answer.
#[derive(Default)]
pub struct FoundBook {
    waiting: Mutex<HashMap<u64, Sender<Result<Value, String>>>>,
    sequence: AtomicU64,
}

impl FoundBook {
    pub(crate) fn register(&self) -> AppResult<(u64, Receiver<Result<Value, String>>)> {
        let id = self.sequence.fetch_add(1, Ordering::SeqCst) + 1;
        let (sender, receiver) = channel();
        lock(&self.waiting)?.insert(id, sender);
        Ok((id, receiver))
    }

    pub(crate) fn forget(&self, id: u64) {
        if let Ok(mut waiting) = lock(&self.waiting) {
            waiting.remove(&id);
        }
    }

    /// The ids of the searches waiting for an answer.
    pub(crate) fn waiting_ids(&self) -> Vec<u64> {
        self.waiting
            .lock()
            .map(|waiting| waiting.keys().copied().collect())
            .unwrap_or_default()
    }

    /// Ends every waiting search with `message`: the engine that was to answer them has stopped
    /// or restarted, and no answer will come.
    pub fn fail_all(&self, message: &str) {
        let senders: Vec<_> = self
            .waiting
            .lock()
            .map(|mut waiting| waiting.drain().map(|(_, sender)| sender).collect())
            .unwrap_or_default();
        for sender in senders {
            let _ = sender.send(Err(message.to_owned()));
        }
    }

    /// The engine's search response or failure message: hands it to the request that asked.
    pub fn deliver(&self, data: &Value, failed: bool) -> AppResult<()> {
        let Some(id) = data["request_id"].as_u64() else {
            return Ok(());
        };
        if let Some(sender) = lock(&self.waiting)?.remove(&id) {
            let answer = if failed {
                Err(data["error_message"]
                    .as_str()
                    .or_else(|| data["message"].as_str())
                    .unwrap_or("The engine could not look for marks.")
                    .to_owned())
            } else {
                Ok(data.clone())
            };
            let _ = sender.send(answer);
        }
        Ok(())
    }
}

/// What a search found, for the window.
#[derive(Debug, Serialize)]
pub struct FoundSummary {
    /// How many marks the engine found.
    pub count: u32,
    /// The marks' boxes, `[left, top, right, bottom, kind, area]`, top to bottom (at most 5000).
    pub marks: Vec<Value>,
    pub seconds: f64,
    /// The photo's paint revision after the search; a view that holds an older one is stale.
    pub rev: u32,
    /// Marks per megapixel, and whether that is many (stars, glints, sand and text are marked
    /// like dust): the window should show the marks before the step fills them.
    pub marks_per_megapixel: f64,
    pub many: bool,
}

/// The packed mask the engine wrote, as one byte per pixel (255 found, 0 not), with its size.
pub fn read_found_mask(path: &Path) -> AppResult<(u32, u32, Vec<u8>)> {
    let blob = fs::read(path)?;
    let bad = || AppError::Validation("The file of found marks cannot be read.".into());
    if blob.len() < 12 || &blob[..4] != MAGIC {
        return Err(bad());
    }
    let width = u32::from_le_bytes(blob[4..8].try_into().map_err(|_| bad())?);
    let height = u32::from_le_bytes(blob[8..12].try_into().map_err(|_| bad())?);
    let pixels = (width as usize)
        .checked_mul(height as usize)
        .filter(|pixels| *pixels > 0)
        .ok_or_else(bad)?;
    let bits = &blob[12..];
    if bits.len() < pixels.div_ceil(8) {
        return Err(bad());
    }
    let mut mask = Vec::with_capacity(pixels);
    for index in 0..pixels {
        let set = bits[index / 8] & (0x80 >> (index % 8)) != 0;
        mask.push(if set { 255 } else { 0 });
    }
    Ok((width, height, mask))
}

/// The found marks of a photo for the mask of the step: `None` for a photo without any. A
/// file that does not match the photo's size is not used.
pub fn found_base(state: &AppState, media_id: &str, width: u32, height: u32) -> Option<Vec<u8>> {
    let root = found_root(&state.paths.next_root);
    let (found_width, found_height, mask) = read_found_mask(&mask_file(&root, media_id)).ok()?;
    ((found_width, found_height) == (width, height)).then_some(mask)
}

pub(crate) fn checked_image_idle(
    state: &AppState,
    media_id: &str,
    unopened_message: &str,
    busy_message: &str,
) -> AppResult<crate::types::MediaItem> {
    crate::updates::ensure_not_installing(state)?;
    let database = lock(&state.database)?;
    let media = database
        .get_media(media_id)?
        .ok_or_else(|| AppError::Validation("that photo is no longer in the queue".into()))?;
    if media.kind != "image" || media.probe_status != "ready" {
        return Err(AppError::Validation(unopened_message.into()));
    }
    if database.has_inflight_jobs()? {
        return Err(AppError::Validation(busy_message.into()));
    }
    Ok(media)
}

fn checked_photo(state: &AppState, media_id: &str) -> AppResult<crate::types::MediaItem> {
    checked_image_idle(
        state,
        media_id,
        "Marks can be found on a photo that has been opened.",
        "Marks can be changed when the queue is done.",
    )
}

pub(crate) fn engine_has_feature(state: &AppState, target: &str) -> bool {
    lock(&state.engine)
        .ok()
        .and_then(|engine| {
            engine
                .as_ref()
                .map(|info| info.features.iter().any(|feature| feature == target))
        })
        .unwrap_or(false)
}

pub(crate) fn await_search_answer(
    state: &AppState,
    book: &FoundBook,
    id: u64,
    receiver: Receiver<Result<Value, String>>,
    sent: AppResult<()>,
    cancel_id: &str,
    timeout: Duration,
) -> AppResult<Value> {
    let answer = match sent {
        Ok(()) => receiver.recv_timeout(timeout).map_err(|_| {
            // No answer in time (or the book was dropped): the search must not go on.
            let _ = crate::worker::send(
                state,
                &json!({"type": "cancel_request", "data": {"job_id": cancel_id}}),
            );
            AppError::Worker("The engine did not answer in time.".into())
        }),
        Err(error) => Err(error),
    };
    book.forget(id);
    answer?.map_err(AppError::Worker)
}

/// Asks the engine for the marks of a photo, keeps them, and returns what it found. Blocks
/// until the engine has answered.
pub fn find_marks_checked(
    state: &AppState,
    media_id: &str,
    sensitivity: Option<f64>,
) -> AppResult<FoundSummary> {
    find_marks_waiting(state, media_id, sensitivity, ANSWER_TIMEOUT)
}

fn find_marks_waiting(
    state: &AppState,
    media_id: &str,
    sensitivity: Option<f64>,
    timeout: Duration,
) -> AppResult<FoundSummary> {
    let sensitivity = sensitivity.unwrap_or(DEFAULT_SENSITIVITY);
    if !(0.0..=1.0).contains(&sensitivity) {
        return Err(AppError::Validation(
            "The sensitivity must be between 0 and 1.".into(),
        ));
    }
    let media = checked_photo(state, media_id)?;
    if !engine_has_feature(state, FEATURE) {
        return Err(AppError::Validation(
            "This engine cannot look for dust and scratches.".into(),
        ));
    }
    state.grants.check_media_input(Path::new(&media.path))?;
    let root = found_root(&state.paths.next_root);
    fs::create_dir_all(&root)?;
    let output = mask_file(&root, media_id);
    let (id, receiver) = state.found_marks.register()?;
    let sent = crate::worker::send(
        state,
        &json!({"type": "dust_find_request", "data": {
            "request_id": id,
            "image_path": media.path,
            "output_path": output.to_string_lossy(),
            "sensitivity": sensitivity,
        }}),
    );
    let data = await_search_answer(
        state,
        &state.found_marks,
        id,
        receiver,
        sent,
        &cancel_job_id(id),
        timeout,
    )?;
    if (data["width"].as_u64(), data["height"].as_u64())
        != (Some(u64::from(media.width)), Some(u64::from(media.height)))
    {
        remove_found_of(&root, media_id);
        return Err(AppError::Worker(
            "The engine saw the photo at another size than LocalSR knows it.".into(),
        ));
    }
    let count = u32::try_from(data["count"].as_u64().unwrap_or(0)).unwrap_or(u32::MAX);
    let marks: Vec<Value> = data["marks"]
        .as_array()
        .map(|marks| marks.iter().take(MAX_LISTED).cloned().collect())
        .unwrap_or_default();
    fs::write(marks_file(&root, media_id), serde_json::to_vec(&marks)?)?;
    let rev = lock(&state.database)?
        .set_found_marks(media_id, count)?
        .ok_or_else(|| AppError::Validation("that photo is no longer in the queue".into()))?;
    Ok(FoundSummary {
        count,
        marks,
        seconds: data["seconds"].as_f64().unwrap_or(0.0),
        rev,
        marks_per_megapixel: data["marks_per_megapixel"].as_f64().unwrap_or(0.0),
        many: data["many"].as_bool().unwrap_or(false),
    })
}

/// Takes the found marks off a photo; the person's strokes stay.
pub fn clear_found_checked(state: &AppState, media_id: &str) -> AppResult<()> {
    checked_photo(state, media_id)?;
    let rev = lock(&state.database)?.set_found_marks(media_id, 0)?;
    if rev.is_none() {
        return Err(AppError::Validation(
            "that photo is no longer in the queue".into(),
        ));
    }
    remove_found_of(&found_root(&state.paths.next_root), media_id);
    Ok(())
}

/// The boxes of the marks found on a photo, as the last search listed them.
pub fn found_marks_checked(state: &AppState, media_id: &str) -> AppResult<Vec<Value>> {
    let found = lock(&state.database)?
        .get_media(media_id)?
        .ok_or_else(|| AppError::Validation("that photo is no longer in the queue".into()))?
        .repair_found;
    if found == 0 {
        return Ok(Vec::new());
    }
    let listed = fs::read(marks_file(&found_root(&state.paths.next_root), media_id))
        .ok()
        .and_then(|bytes| serde_json::from_slice(&bytes).ok());
    Ok(listed.unwrap_or_default())
}

/// The found marks as a PNG data URL, the photo's size (white where a mark was found), for the
/// window to lay over the photo; `None` when the photo has none.
pub fn found_mask_png_checked(state: &AppState, media_id: &str) -> AppResult<Option<String>> {
    let media = lock(&state.database)?
        .get_media(media_id)?
        .ok_or_else(|| AppError::Validation("that photo is no longer in the queue".into()))?;
    if media.repair_found == 0 {
        return Ok(None);
    }
    let Some(mask) = found_base(state, media_id, media.width, media.height) else {
        return Err(AppError::Validation(FOUND_LOST.into()));
    };
    let png = encode_grey_png(&mask, media.width, media.height)?;
    Ok(Some(format!(
        "data:image/png;base64,{}",
        base64::engine::general_purpose::STANDARD.encode(png)
    )))
}

/// Looks for the dust and scratches of a photo and keeps what it finds beside the person's
/// strokes. `sensitivity` runs from 0 (few, sure marks) to 1 (many, some doubtful); the
/// default is 0.5. Replaces the marks an earlier search found.
#[tauri::command]
pub async fn find_marks(
    state: State<'_, Arc<AppState>>,
    app: AppHandle,
    media_id: String,
    sensitivity: Option<f64>,
) -> AppResult<FoundSummary> {
    let shared = Arc::clone(&state);
    let summary = tauri::async_runtime::spawn_blocking(move || {
        find_marks_checked(&shared, &media_id, sensitivity)
    })
    .await
    .map_err(|error| AppError::Config(format!("Could not look for marks: {error}")))??;
    emit_state_changed(&app);
    Ok(summary)
}

/// Stops the searches that are running. Each one answers as a failed search ("Stopped.").
#[tauri::command]
pub fn cancel_find_marks(state: State<'_, Arc<AppState>>) {
    for id in state.found_marks.waiting_ids() {
        let _ = crate::worker::send(
            &state,
            &json!({"type": "cancel_request", "data": {"job_id": cancel_job_id(id)}}),
        );
    }
}

/// Takes the found marks off a photo and leaves the person's strokes.
#[tauri::command]
pub fn clear_found_marks(
    state: State<'_, Arc<AppState>>,
    app: AppHandle,
    media_id: String,
) -> AppResult<()> {
    clear_found_checked(&state, &media_id)?;
    emit_state_changed(&app);
    Ok(())
}

/// The boxes of the marks found on a photo.
#[tauri::command]
pub fn get_found_marks(state: State<'_, Arc<AppState>>, media_id: String) -> AppResult<Vec<Value>> {
    found_marks_checked(&state, &media_id)
}

/// The found marks as a PNG data URL, or nothing.
#[tauri::command]
pub fn get_found_mask(
    state: State<'_, Arc<AppState>>,
    media_id: String,
) -> AppResult<Option<String>> {
    found_mask_png_checked(&state, &media_id)
}

#[cfg(test)]
mod tests;
