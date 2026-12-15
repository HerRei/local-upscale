//! Weight-free photo bundle memory admission preview answered by the inference worker
//! (`photo_plan_request` -> `photo_plan`, feature `photo_plan_preview`).

use std::{
    collections::HashMap,
    sync::{
        atomic::{AtomicU64, Ordering},
        mpsc::{channel, Receiver, Sender},
        Arc, Mutex,
    },
    time::Duration,
};

use serde::Serialize;
use serde_json::{json, Value};

use crate::{
    error::{AppError, AppResult},
    state::{lock, AppState},
};

/// The engine feature that answers `photo_plan_request`.
pub const FEATURE: &str = "photo_plan_preview";
const ANSWER_TIMEOUT: Duration = Duration::from_secs(4);

#[derive(Default)]
pub struct PhotoPlanBook {
    waiting: Mutex<HashMap<u64, Sender<Value>>>,
    sequence: AtomicU64,
}

impl PhotoPlanBook {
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

    /// Wakes every waiting photo plan request when the engine exits.
    pub fn clear_all(&self) {
        if let Ok(mut waiting) = self.waiting.lock() {
            waiting.clear();
        }
    }

    /// Hands the worker's `photo_plan` payload to the caller waiting on `request_id`.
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

#[derive(Clone, Debug, Default, PartialEq, Serialize)]
pub struct PhotoPlanAnswer {
    pub available: bool,
    pub device: String,
    pub busy: bool,
    pub models: Vec<Value>,
}

pub fn photo_plan_for(
    state: &AppState,
    device: &str,
    output_width: Option<u32>,
    output_height: Option<u32>,
) -> AppResult<PhotoPlanAnswer> {
    photo_plan_waiting(state, device, output_width, output_height, ANSWER_TIMEOUT)
}

fn photo_plan_waiting(
    state: &AppState,
    device: &str,
    output_width: Option<u32>,
    output_height: Option<u32>,
    timeout: Duration,
) -> AppResult<PhotoPlanAnswer> {
    let fallback = PhotoPlanAnswer {
        available: false,
        device: device.to_string(),
        busy: false,
        models: Vec::new(),
    };
    if device.trim().is_empty() {
        return Ok(fallback);
    }
    let precision = match lock(&state.settings) {
        Ok(settings) => settings.precision.clone(),
        Err(_) => return Ok(fallback),
    };
    let listed = lock(&state.engine)
        .ok()
        .and_then(|engine| {
            engine
                .as_ref()
                .map(|info| info.features.iter().any(|feature| feature == FEATURE))
        })
        .unwrap_or(false);
    if !listed {
        return Ok(fallback);
    }
    let Ok((id, receiver)) = state.photo_plan.register() else {
        return Ok(fallback);
    };
    let mut payload = json!({
        "request_id": id,
        "device": device,
        "precision": precision,
    });
    if let Some(width) = output_width.filter(|&v| v > 0 && v <= 65536) {
        payload["output_width"] = json!(width);
    }
    if let Some(height) = output_height.filter(|&v| v > 0 && v <= 65536) {
        payload["output_height"] = json!(height);
    }
    let sent = crate::worker::send(
        state,
        &json!({
            "type": "photo_plan_request",
            "data": payload,
        }),
    );
    let reply = match sent {
        Ok(()) => receiver.recv_timeout(timeout).ok(),
        Err(_) => None,
    };
    state.photo_plan.forget(id);
    let Some(data) = reply else {
        return Ok(fallback);
    };
    let models = data
        .get("models")
        .and_then(Value::as_array)
        .cloned()
        .unwrap_or_default();
    let busy = data.get("busy").and_then(Value::as_bool).unwrap_or(false);
    let reply_device = data
        .get("device")
        .and_then(Value::as_str)
        .unwrap_or(device)
        .to_string();
    Ok(PhotoPlanAnswer {
        available: true,
        device: reply_device,
        busy,
        models,
    })
}

#[tauri::command]
pub async fn photo_plan_preview(
    state: tauri::State<'_, Arc<AppState>>,
    device: String,
    output_width: Option<u32>,
    output_height: Option<u32>,
) -> AppResult<PhotoPlanAnswer> {
    let state = Arc::clone(&state);
    tauri::async_runtime::spawn_blocking(move || {
        photo_plan_for(&state, &device, output_width, output_height)
    })
    .await
    .map_err(|error| AppError::Worker(format!("photo plan preview task failed: {error}")))?
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn book_delivers_matching_request_and_clears_on_exit() {
        let book = PhotoPlanBook::default();
        let (id, rx) = book.register().unwrap();
        book.deliver(&json!({
            "request_id": id,
            "device": "cuda:0",
            "busy": false,
            "models": [{"model_id": "kandinsky_imagesr_2_q8", "admitted": true}],
        }))
        .unwrap();
        let got = rx.recv_timeout(Duration::from_secs(1)).unwrap();
        assert_eq!(got["device"], "cuda:0");
        assert_eq!(got["models"][0]["model_id"], "kandinsky_imagesr_2_q8");

        let (_id2, rx2) = book.register().unwrap();
        book.clear_all();
        assert!(rx2.recv_timeout(Duration::from_millis(20)).is_err());
    }
}
