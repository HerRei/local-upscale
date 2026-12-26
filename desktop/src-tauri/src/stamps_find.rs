//! Finding date stamps and text lines on a photo on demand (Contract C13, feature `remove_find`),
//! for Remove objects' `Find…` popover.

use std::{path::Path, sync::Arc, time::Duration};

use serde::{Deserialize, Serialize};
use serde_json::json;
use tauri::State;

use crate::{
    error::{AppError, AppResult},
    found_marks::{await_search_answer, checked_image_idle, engine_has_feature},
    state::AppState,
};

/// The feature name exposed by both the engine and host for `find_stamps_request` (C13).
pub const FEATURE: &str = "remove_find";
const ANSWER_TIMEOUT: Duration = Duration::from_secs(900);
const DEFAULT_SENSITIVITY: f64 = 0.5;

fn cancel_job_id(request_id: u64) -> String {
    format!("stamps:{request_id}")
}

/// One classified region returned by `find_stamps`: `kind` (`date` or `text`) and its 4 corners.
#[derive(Clone, Debug, Deserialize, Serialize, PartialEq)]
pub struct StampRegion {
    pub kind: String,
    pub corners: Vec<f64>,
}

/// The answer to `find_stamps`: classified regions and photo dimensions in source pixels (C13).
#[derive(Clone, Debug, Deserialize, Serialize, PartialEq)]
pub struct FoundStamps {
    pub regions: Vec<StampRegion>,
    pub width: u32,
    pub height: u32,
}

fn normalize_kinds(kinds: &[String]) -> AppResult<Vec<String>> {
    let mut normalized = Vec::new();
    for kind in kinds {
        let k = kind.trim().to_ascii_lowercase();
        if !matches!(k.as_str(), "text" | "date") {
            return Err(AppError::Validation(format!(
                "Unsupported stamp search kind: {kind}"
            )));
        }
        if !normalized.contains(&k) {
            normalized.push(k);
        }
    }
    if normalized.is_empty() {
        return Err(AppError::Validation(
            "Choose at least one kind to look for (date stamp or text).".into(),
        ));
    }
    Ok(normalized)
}

pub fn find_stamps_checked(
    state: &AppState,
    media_id: &str,
    kinds: &[String],
    sensitivity: Option<f64>,
) -> AppResult<FoundStamps> {
    find_stamps_waiting(state, media_id, kinds, sensitivity, ANSWER_TIMEOUT)
}

pub(crate) fn find_stamps_waiting(
    state: &AppState,
    media_id: &str,
    kinds: &[String],
    sensitivity: Option<f64>,
    timeout: Duration,
) -> AppResult<FoundStamps> {
    let kinds = normalize_kinds(kinds)?;
    let sensitivity = sensitivity.unwrap_or(DEFAULT_SENSITIVITY);
    if !sensitivity.is_finite() || !(0.0..=1.0).contains(&sensitivity) {
        return Err(AppError::Validation(
            "The sensitivity must be between 0 and 1.".into(),
        ));
    }
    let media = checked_image_idle(
        state,
        media_id,
        "Date stamps and text can be found on a photo that has been opened.",
        "Date stamps and text can be searched when the queue is done.",
    )?;
    if !engine_has_feature(state, FEATURE) {
        return Err(AppError::Validation(
            "This engine cannot look for date stamps or text.".into(),
        ));
    }
    state.grants.check_media_input(Path::new(&media.path))?;
    let (id, receiver) = state.stamps_find.register()?;
    let sent = crate::worker::send(
        state,
        &json!({"type": "find_stamps_request", "data": {
            "request_id": id,
            "image_path": media.path,
            "kinds": kinds,
            "sensitivity": sensitivity,
            "media_id": media_id,
        }}),
    );
    let data = await_search_answer(
        state,
        &state.stamps_find,
        id,
        receiver,
        sent,
        &cancel_job_id(id),
        timeout,
    )?;
    if (data["width"].as_u64(), data["height"].as_u64())
        != (Some(u64::from(media.width)), Some(u64::from(media.height)))
    {
        return Err(AppError::Worker(
            "The engine saw the photo at another size than LocalSR knows it.".into(),
        ));
    }
    let regions: Vec<StampRegion> = data["regions"]
        .as_array()
        .map(|items| {
            items
                .iter()
                .filter_map(|item| serde_json::from_value::<StampRegion>(item.clone()).ok())
                .collect()
        })
        .unwrap_or_default();
    Ok(FoundStamps {
        regions,
        width: media.width,
        height: media.height,
    })
}

/// Finds date stamps and text lines on a photo for Remove objects (C13).
#[tauri::command]
pub async fn find_stamps(
    state: State<'_, Arc<AppState>>,
    media_id: String,
    kinds: Vec<String>,
    sensitivity: Option<f64>,
) -> AppResult<FoundStamps> {
    let shared = Arc::clone(&state);
    tauri::async_runtime::spawn_blocking(move || {
        find_stamps_checked(&shared, &media_id, &kinds, sensitivity)
    })
    .await
    .map_err(|error| AppError::Config(format!("Could not look for stamps: {error}")))?
}

/// Stops any running `find_stamps` searches. Each answers as failed ("Stopped.").
#[tauri::command]
pub fn cancel_find_stamps(state: State<'_, Arc<AppState>>) {
    for id in state.stamps_find.waiting_ids() {
        let _ = crate::worker::send(
            &state,
            &json!({"type": "cancel_request", "data": {"job_id": cancel_job_id(id)}}),
        );
    }
}
