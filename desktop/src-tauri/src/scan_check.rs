//! The scan check of one video: the engine runs FFmpeg's idet on its first frames, and again
//! after fieldmatch, and says whether it is film (a 3:2 pulldown), interlaced or progressive,
//! whatever its flags say. The window can then offer Film or Deinterlace for a file whose
//! flags say nothing.

use std::{
    collections::HashMap,
    path::Path,
    sync::{
        atomic::{AtomicU64, Ordering},
        mpsc::{channel, Receiver, Sender},
        Arc, Mutex,
    },
    time::Duration,
};

use serde_json::{json, Value};

use crate::{
    error::{AppError, AppResult},
    state::{lock, AppState},
};

/// The engine feature that answers `scan_check_request` and runs the Deinterlace step's
/// `film` and `detect` modes.
pub const FEATURE: &str = "video_inverse_telecine";
/// The check decodes about four seconds of video; a running job holds it back until it ends.
const ANSWER_TIMEOUT: Duration = Duration::from_secs(90);

/// The checks waiting for the engine's answer.
#[derive(Default)]
pub struct ScanBook {
    waiting: Mutex<HashMap<u64, Sender<Value>>>,
    sequence: AtomicU64,
}

impl ScanBook {
    fn register(&self) -> AppResult<(u64, Receiver<Value>)> {
        let id = self.sequence.fetch_add(1, Ordering::SeqCst) + 1;
        let (sender, receiver) = channel();
        lock(&self.waiting)?.insert(id, sender);
        Ok((id, receiver))
    }

    fn forget(&self, id: u64) {
        if let Ok(mut waiting) = lock(&self.waiting) {
            waiting.remove(&id);
        }
    }

    /// Wakes every waiting scan check without an answer when the engine exits.
    pub fn clear_all(&self) {
        if let Ok(mut waiting) = self.waiting.lock() {
            waiting.clear();
        }
    }

    /// The engine's `scan_check` message: hands the answer to the check that asked.
    pub fn deliver(&self, data: &Value) -> AppResult<()> {
        let Some(id) = data["request_id"].as_u64() else {
            return Ok(());
        };
        if let Some(sender) = lock(&self.waiting)?.remove(&id) {
            let _ = sender.send(data.clone());
        }
        Ok(())
    }
}

/// The engine's answer for one of the user's videos: `scan` (`film`, `interlaced`,
/// `progressive` or `unknown`), `field_order`, the counts behind it and a `reason` when the
/// check could not run. `None` when the engine cannot check (no such feature, no worker, no
/// answer in time).
pub fn scan_check_for(
    state: &AppState,
    media_id: &str,
    timeout: Duration,
) -> AppResult<Option<Value>> {
    let media = lock(&state.database)?
        .get_media(media_id)?
        .ok_or_else(|| AppError::Validation("That video is no longer in the list.".into()))?;
    if media.kind != "video" {
        return Err(AppError::Validation(
            "Only a video has a scan to check.".into(),
        ));
    }
    state.grants.check_media_input(Path::new(&media.path))?;
    let listed = lock(&state.engine)?
        .as_ref()
        .is_some_and(|info| info.features.iter().any(|feature| feature == FEATURE));
    if !listed {
        return Ok(None);
    }
    let external = lock(&state.settings)?.external_ffmpeg_path.clone();
    let (id, receiver) = state.scan_checks.register()?;
    let sent = crate::worker::send(
        state,
        &json!({"type": "scan_check_request", "data": {
            "request_id": id,
            "media_path": media.path,
            "external_ffmpeg": external,
        }}),
    );
    let answer = match sent {
        Ok(()) => receiver.recv_timeout(timeout).ok(),
        Err(_) => None,
    };
    state.scan_checks.forget(id);
    Ok(answer)
}

#[tauri::command]
pub async fn scan_check(
    state: tauri::State<'_, Arc<AppState>>,
    media_id: String,
) -> AppResult<Option<Value>> {
    let state = Arc::clone(&state);
    tauri::async_runtime::spawn_blocking(move || scan_check_for(&state, &media_id, ANSWER_TIMEOUT))
        .await
        .map_err(|error| AppError::Config(format!("Could not check the video: {error}")))?
}

#[cfg(test)]
mod tests;
