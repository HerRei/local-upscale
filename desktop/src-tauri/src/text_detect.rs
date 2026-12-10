//! Finding lines of text on a photo on demand (engine feature `text_detect`), for the Text mask.
//!
//! Unlike dust detection, the lines are not kept on disk: they are returned to the window for the
//! session while the person's own strokes (`step_paint`) are stored in the database and drawn
//! as an edit mask when a job starts.

use std::{path::Path, sync::Arc, time::Duration};

use serde::Serialize;
use serde_json::json;
use tauri::State;

use crate::{
    error::{AppError, AppResult},
    found_marks::{await_search_answer, checked_image_idle, engine_has_feature},
    state::AppState,
};

/// The engine feature that answers `text_detect_request`.
pub const FEATURE: &str = "text_detect";
const ANSWER_TIMEOUT: Duration = Duration::from_secs(900);
const DEFAULT_SENSITIVITY: f64 = 0.5;

fn cancel_job_id(request_id: u64) -> String {
    format!("text:{request_id}")
}

/// The lines of text the engine found on a photo, in the photo's pixels.
#[derive(Debug, Serialize)]
pub struct TextLines {
    /// Four corners of each line `[x0, y0, x1, y1, x2, y2, x3, y3]`, top to bottom.
    pub lines: Vec<Vec<f64>>,
    pub width: u32,
    pub height: u32,
}

pub fn text_detect_checked(
    state: &AppState,
    media_id: &str,
    sensitivity: Option<f64>,
) -> AppResult<TextLines> {
    text_detect_waiting(state, media_id, sensitivity, ANSWER_TIMEOUT)
}

fn text_detect_waiting(
    state: &AppState,
    media_id: &str,
    sensitivity: Option<f64>,
    timeout: Duration,
) -> AppResult<TextLines> {
    let sensitivity = sensitivity.unwrap_or(DEFAULT_SENSITIVITY);
    if !sensitivity.is_finite() || !(0.0..=1.0).contains(&sensitivity) {
        return Err(AppError::Validation(
            "The sensitivity must be between 0 and 1.".into(),
        ));
    }
    let media = checked_image_idle(
        state,
        media_id,
        "Text can be found on a photo that has been opened.",
        "Text can be searched when the queue is done.",
    )?;
    if !engine_has_feature(state, FEATURE) {
        return Err(AppError::Validation(
            "This engine cannot look for text.".into(),
        ));
    }
    state.grants.check_media_input(Path::new(&media.path))?;
    let (id, receiver) = state.text_detect.register()?;
    let sent = crate::worker::send(
        state,
        &json!({"type": "text_detect_request", "data": {
            "request_id": id,
            "image_path": media.path,
            "sensitivity": sensitivity,
        }}),
    );
    let data = await_search_answer(
        state,
        &state.text_detect,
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
    let lines: Vec<Vec<f64>> = data["lines"]
        .as_array()
        .map(|items| {
            items
                .iter()
                .filter_map(|line| {
                    line.as_array()
                        .map(|coords| coords.iter().filter_map(|value| value.as_f64()).collect())
                })
                .collect()
        })
        .unwrap_or_default();
    Ok(TextLines {
        lines,
        width: media.width,
        height: media.height,
    })
}

/// Finds the lines of text on a photo and returns their corners in photo pixels.
#[tauri::command]
pub async fn text_detect(
    state: State<'_, Arc<AppState>>,
    media_id: String,
    sensitivity: Option<f64>,
) -> AppResult<TextLines> {
    let shared = Arc::clone(&state);
    tauri::async_runtime::spawn_blocking(move || {
        text_detect_checked(&shared, &media_id, sensitivity)
    })
    .await
    .map_err(|error| AppError::Config(format!("Could not look for text: {error}")))?
}

/// Stops the text searches that are running. Each one answers as failed ("Stopped.").
#[tauri::command]
pub fn cancel_text_detect(state: State<'_, Arc<AppState>>) {
    for id in state.text_detect.waiting_ids() {
        let _ = crate::worker::send(
            &state,
            &json!({"type": "cancel_request", "data": {"job_id": cancel_job_id(id)}}),
        );
    }
}

#[cfg(test)]
mod tests {
    use std::{fs, sync::mpsc};

    use serde_json::Value;

    use super::*;
    use crate::{paths::AppPaths, state::lock, types::EngineInfo};

    const WIDTH: u32 = 200;
    const HEIGHT: u32 = 120;

    struct Harness {
        _directory: tempfile::TempDir,
        state: Arc<AppState>,
        sent: mpsc::Receiver<String>,
    }

    impl Harness {
        fn new(features: &[&str]) -> Self {
            let directory = tempfile::tempdir().unwrap();
            let state = Arc::new(AppState::from_paths(AppPaths::under(directory.path())).unwrap());
            *lock(&state.engine).unwrap() = Some(EngineInfo {
                protocol_version: 1,
                minimum_protocol_version: 1,
                engine_id: "test".into(),
                engine_version: "0".into(),
                features: features.iter().map(|f| (*f).to_owned()).collect(),
                model_formats: Vec::new(),
                video_engines: Vec::new(),
            });
            let (sender, sent) = mpsc::channel();
            *lock(&state.worker.sender).unwrap() = Some(sender);
            let photo = directory.path().join("page.png");
            fs::write(&photo, "pixels").unwrap();
            state.grants.grant_media_file(&photo);
            {
                let database = lock(&state.database).unwrap();
                database
                    .insert_media("page", photo.to_str().unwrap(), "page.png", "image")
                    .unwrap();
                database
                    .update_media_probe(
                        photo.to_str().unwrap(),
                        "image",
                        WIDTH,
                        HEIGHT,
                        1,
                        0.0,
                        0.0,
                        "preview",
                        "",
                        "",
                        true,
                        "",
                    )
                    .unwrap();
            }
            Self {
                _directory: directory,
                state,
                sent,
            }
        }
    }

    #[test]
    fn without_the_feature_the_engine_is_not_asked() {
        let harness = Harness::new(&["image"]);
        let error = text_detect_waiting(&harness.state, "page", None, Duration::from_millis(50))
            .unwrap_err()
            .to_string();
        assert!(error.contains("cannot look for text"), "{error}");
        assert!(harness.sent.try_recv().is_err());
    }

    #[test]
    fn text_detect_asks_with_default_or_given_sensitivity_and_returns_lines() {
        let harness = Harness::new(&[FEATURE]);
        let state = Arc::clone(&harness.state);
        let (sender, receiver) = mpsc::channel();
        *lock(&state.worker.sender).unwrap() = Some(sender);
        let engine = std::thread::spawn(move || {
            let line = receiver.recv_timeout(Duration::from_secs(5)).unwrap();
            let request: Value = serde_json::from_str(&line).unwrap();
            state
                .text_detect
                .deliver(
                    &json!({
                        "request_id": request["data"]["request_id"],
                        "width": WIDTH,
                        "height": HEIGHT,
                        "lines": [[10.0, 20.0, 90.0, 20.0, 90.0, 36.0, 10.0, 36.0]]
                    }),
                    false,
                )
                .unwrap();
            request
        });
        let found =
            text_detect_waiting(&harness.state, "page", None, Duration::from_secs(5)).unwrap();
        let request = engine.join().unwrap();
        assert_eq!(request["type"], "text_detect_request");
        assert_eq!(request["data"]["sensitivity"], 0.5);
        assert_eq!((found.width, found.height), (WIDTH, HEIGHT));
        assert_eq!(
            found.lines,
            vec![vec![10.0, 20.0, 90.0, 20.0, 90.0, 36.0, 10.0, 36.0]]
        );
    }

    #[test]
    fn a_stopped_or_failed_search_returns_the_engines_message() {
        let harness = Harness::new(&[FEATURE]);
        let state = Arc::clone(&harness.state);
        let (sender, receiver) = mpsc::channel();
        *lock(&state.worker.sender).unwrap() = Some(sender);
        let engine = std::thread::spawn(move || {
            let line = receiver.recv_timeout(Duration::from_secs(5)).unwrap();
            let request: Value = serde_json::from_str(&line).unwrap();
            state
                .text_detect
                .deliver(
                    &json!({
                        "request_id": request["data"]["request_id"],
                        "error_message": "Stopped."
                    }),
                    true,
                )
                .unwrap();
        });
        let error = text_detect_waiting(&harness.state, "page", Some(0.75), Duration::from_secs(5))
            .unwrap_err()
            .to_string();
        engine.join().unwrap();
        assert_eq!(error, "Stopped.");
    }

    #[test]
    fn text_detect_is_refused_while_a_job_runs_or_waits() {
        let harness = Harness::new(&[FEATURE]);
        lock(&harness.state.database)
            .unwrap()
            .insert_job("job-1", "page", "{}")
            .unwrap();
        let error = text_detect_waiting(&harness.state, "page", None, Duration::from_millis(50))
            .unwrap_err()
            .to_string();
        assert!(error.contains("when the queue is done"), "{error}");
        assert!(harness.sent.try_recv().is_err());
    }

    #[test]
    fn cancel_text_detect_sends_cancel_for_waiting_requests() {
        let harness = Harness::new(&[FEATURE]);
        let state = Arc::clone(&harness.state);
        let waiting = std::thread::spawn(move || {
            text_detect_waiting(&state, "page", None, Duration::from_secs(5))
        });
        let line = harness.sent.recv_timeout(Duration::from_secs(5)).unwrap();
        let request: Value = serde_json::from_str(&line).unwrap();
        let id = request["data"]["request_id"].as_u64().unwrap();
        for waiting_id in harness.state.text_detect.waiting_ids() {
            crate::worker::send(
                &harness.state,
                &json!({"type": "cancel_request", "data": {"job_id": cancel_job_id(waiting_id)}}),
            )
            .unwrap();
        }
        let cancel: Value =
            serde_json::from_str(&harness.sent.recv_timeout(Duration::from_secs(5)).unwrap())
                .unwrap();
        assert_eq!(cancel["type"], "cancel_request");
        assert_eq!(cancel["data"]["job_id"], format!("text:{id}"));
        harness
            .state
            .text_detect
            .deliver(
                &json!({"request_id": id, "error_message": "Stopped."}),
                true,
            )
            .unwrap();
        let error = waiting.join().unwrap().unwrap_err().to_string();
        assert_eq!(error, "Stopped.");
    }
}
