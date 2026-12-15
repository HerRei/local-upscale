//! Background playback proxy management for image sequences (Contract C16, feature `sequence_proxy`).

use std::{
    collections::HashMap,
    fs,
    path::{Path, PathBuf},
    sync::Arc,
};

use serde_json::json;
use sha2::{Digest, Sha256};
use tauri::{AppHandle, State};

use crate::{
    error::{AppError, AppResult},
    state::{emit_state_changed, lock, AppState},
    types::{SequenceProxyStatus, WorkerEnvelope},
};

/// Engine feature name advertised by the Python worker for `sequence_proxy_request` (C16).
pub const FEATURE: &str = "sequence_proxy";
const PROXY_MAX_DIMENSION: u32 = 960;

#[derive(Clone, Debug)]
struct ProxyEntry {
    request_id: Option<u64>,
    media_path: String,
    output_path: Option<PathBuf>,
    status: SequenceProxyStatus,
}

#[derive(Default)]
pub struct SequenceProxyBook {
    next_id: u64,
    by_media: HashMap<String, ProxyEntry>,
}

impl SequenceProxyBook {
    pub fn status_for(&self, media_id: &str) -> Option<SequenceProxyStatus> {
        let entry = self.by_media.get(media_id)?;
        if entry.status.state == "ready"
            && entry
                .output_path
                .as_ref()
                .is_some_and(|path| !path.is_file())
        {
            return None;
        }
        Some(entry.status.clone())
    }

    pub fn clear_ready(&mut self) {
        self.by_media
            .retain(|_, entry| entry.status.state != "ready");
    }

    pub fn fail_active(&mut self, message: &str) {
        for entry in self.by_media.values_mut() {
            if entry.status.state == "making" {
                entry.request_id = None;
                entry.status = SequenceProxyStatus {
                    state: "failed".into(),
                    progress: 0.0,
                    url: None,
                    message: Some(message.to_owned()),
                };
            }
        }
    }

    fn allocate_id(&mut self) -> u64 {
        self.next_id = self.next_id.saturating_add(1).max(1);
        self.next_id
    }

    fn find_media_id_for_envelope(
        &self,
        request_id: Option<u64>,
        media_id: Option<&str>,
        media_path: &str,
    ) -> Option<String> {
        if let Some(id) = request_id {
            if let Some((mid, _)) = self
                .by_media
                .iter()
                .find(|(_, entry)| entry.request_id == Some(id))
            {
                return Some(mid.clone());
            }
        }
        if let Some(mid) = media_id.filter(|s| !s.is_empty()) {
            return Some(mid.to_owned());
        }
        if !media_path.is_empty() {
            if let Some((mid, _)) = self
                .by_media
                .iter()
                .find(|(_, entry)| entry.media_path == media_path)
            {
                return Some(mid.clone());
            }
        }
        None
    }
}

fn cancel_job_id(request_id: u64) -> String {
    format!("sequence_proxy:{request_id}")
}

fn proxy_output_path(root: &Path, media_id: &str, media_path: &str) -> PathBuf {
    let mut hash = Sha256::new();
    hash.update(format!("sequence-proxy-v1:{media_id}:{media_path}"));
    let hex: String = hash
        .finalize()
        .iter()
        .map(|byte| format!("{byte:02x}"))
        .collect();
    root.join(format!("{hex}.mp4"))
}

fn playback_url_for(state: &AppState, output_path: &Path) -> String {
    #[cfg(any(target_os = "linux", target_os = "macos"))]
    {
        if let Ok(mut guard) = state.media_server.lock() {
            if guard.is_none() {
                if let Ok(server) = crate::media_server::MediaServer::start() {
                    *guard = Some(server);
                }
            }
            if let Some(server) = guard.as_ref() {
                if let Ok(url) = server.url_for(output_path) {
                    return url;
                }
            }
        }
    }
    let _ = state;
    output_path.to_string_lossy().into_owned()
}

pub(crate) fn make_sequence_proxy_checked(
    state: &AppState,
    media_id: &str,
) -> AppResult<SequenceProxyStatus> {
    crate::updates::ensure_not_installing(state)?;
    let media = lock(&state.database)?
        .get_media(media_id)?
        .ok_or_else(|| AppError::Validation("That media item is unavailable.".into()))?;
    if !media.image_sequence {
        return Err(AppError::Validation(
            "Playback copies are only made for image sequences.".into(),
        ));
    }
    if media.probe_status == "ready" && media.frame_count < 2 {
        let status = SequenceProxyStatus {
            state: "none".into(),
            progress: 0.0,
            url: None,
            message: None,
        };
        return Ok(status);
    }
    state.grants.check_media_input(Path::new(&media.path))?;
    let supported = lock(&state.engine)?
        .as_ref()
        .is_some_and(|engine| engine.features.iter().any(|f| f == FEATURE));
    if !supported {
        return Err(AppError::Validation(
            "This engine cannot build a playback copy for an image sequence.".into(),
        ));
    }

    let output_path = proxy_output_path(&state.paths.sequence_proxies_root, media_id, &media.path);
    {
        let mut book = lock(&state.sequence_proxies)?;
        if let Some(existing) = book.by_media.get(media_id) {
            if existing.status.state == "making" {
                return Ok(existing.status.clone());
            }
            if existing.status.state == "ready" && output_path.is_file() {
                return Ok(existing.status.clone());
            }
        }
        if output_path.is_file() && output_path.metadata().is_ok_and(|m| m.len() > 0) {
            let status = SequenceProxyStatus {
                state: "ready".into(),
                progress: 100.0,
                url: Some(playback_url_for(state, &output_path)),
                message: None,
            };
            book.by_media.insert(
                media_id.to_owned(),
                ProxyEntry {
                    request_id: None,
                    media_path: media.path.clone(),
                    output_path: Some(output_path),
                    status: status.clone(),
                },
            );
            return Ok(status);
        }
    }

    fs::create_dir_all(&state.paths.sequence_proxies_root)?;
    let external_ffmpeg = {
        let path = lock(&state.settings)?.external_ffmpeg_path.clone();
        (!path.trim().is_empty()).then_some(path)
    };
    let (request_id, status) = {
        let mut book = lock(&state.sequence_proxies)?;
        let id = book.allocate_id();
        let status = SequenceProxyStatus {
            state: "making".into(),
            progress: 0.0,
            url: None,
            message: None,
        };
        book.by_media.insert(
            media_id.to_owned(),
            ProxyEntry {
                request_id: Some(id),
                media_path: media.path.clone(),
                output_path: Some(output_path.clone()),
                status: status.clone(),
            },
        );
        (id, status)
    };

    let mut payload = serde_json::Map::new();
    payload.insert("request_id".into(), json!(request_id));
    payload.insert("media_path".into(), json!(media.path));
    payload.insert(
        "output_path".into(),
        json!(output_path.to_string_lossy().into_owned()),
    );
    payload.insert("max_dimension".into(), json!(PROXY_MAX_DIMENSION));
    payload.insert("media_id".into(), json!(media_id));
    if let Some(fps) = media.sequence_fps {
        payload.insert("sequence_fps".into(), json!(fps));
    }
    if let Some(ffmpeg) = external_ffmpeg {
        payload.insert("external_ffmpeg".into(), json!(ffmpeg));
    }
    if let Err(error) = crate::worker::send(
        state,
        &json!({ "type": "sequence_proxy_request", "data": payload }),
    ) {
        if let Ok(mut book) = lock(&state.sequence_proxies) {
            if let Some(entry) = book.by_media.get_mut(media_id) {
                if entry.request_id == Some(request_id) {
                    entry.request_id = None;
                    entry.status = SequenceProxyStatus {
                        state: "failed".into(),
                        progress: 0.0,
                        url: None,
                        message: Some(error.to_string()),
                    };
                }
            }
        }
        return Err(error);
    }
    Ok(status)
}

pub(crate) fn cancel_sequence_proxy_checked(state: &AppState, media_id: &str) -> AppResult<()> {
    let cancel_id = {
        let mut book = lock(&state.sequence_proxies)?;
        let Some(entry) = book.by_media.get_mut(media_id) else {
            return Ok(());
        };
        let active = if entry.status.state == "making" {
            entry.request_id.take()
        } else {
            None
        };
        entry.status = SequenceProxyStatus {
            state: "none".into(),
            progress: 0.0,
            url: None,
            message: None,
        };
        active
    };
    if let Some(id) = cancel_id {
        let _ = crate::worker::send(
            state,
            &json!({
                "type": "cancel_request",
                "data": { "job_id": cancel_job_id(id) }
            }),
        );
    }
    Ok(())
}

/// Start building a low-resolution MP4 playback copy for an image sequence (C16).
#[tauri::command]
pub fn make_sequence_proxy(
    state: State<'_, Arc<AppState>>,
    app: AppHandle,
    media_id: String,
) -> AppResult<SequenceProxyStatus> {
    let status = make_sequence_proxy_checked(&state, &media_id)?;
    emit_state_changed(&app);
    Ok(status)
}

/// Cancel an in-progress image sequence playback proxy build (C16).
#[tauri::command]
pub fn cancel_sequence_proxy(
    state: State<'_, Arc<AppState>>,
    app: AppHandle,
    media_id: String,
) -> AppResult<()> {
    cancel_sequence_proxy_checked(&state, &media_id)?;
    emit_state_changed(&app);
    Ok(())
}

/// Apply `sequence_proxy_progress`, `sequence_proxy_ready`, or `sequence_proxy_failed` from the worker.
pub(crate) fn apply_message(state: &AppState, envelope: &WorkerEnvelope) -> AppResult<()> {
    let data = &envelope.data;
    let request_id = data.get("request_id").and_then(serde_json::Value::as_u64);
    let explicit_media_id = data.get("media_id").and_then(serde_json::Value::as_str);
    let media_path = data
        .get("media_path")
        .and_then(serde_json::Value::as_str)
        .unwrap_or("");

    let resolved_id = {
        let book = lock(&state.sequence_proxies)?;
        book.find_media_id_for_envelope(request_id, explicit_media_id, media_path)
    }
    .or_else(|| {
        if media_path.is_empty() {
            None
        } else {
            lock(&state.database)
                .ok()
                .and_then(|db| db.get_media_by_path(media_path).ok().flatten())
                .map(|m| m.id)
        }
    });

    let Some(media_id) = resolved_id else {
        return Ok(());
    };

    match envelope.message_type.as_str() {
        "sequence_proxy_progress" => {
            let raw = data
                .get("progress")
                .and_then(serde_json::Value::as_f64)
                .filter(|v| v.is_finite())
                .unwrap_or(0.0);
            let pct = if raw <= 1.0 { raw * 100.0 } else { raw }.clamp(0.0, 100.0);
            let mut book = lock(&state.sequence_proxies)?;
            if let Some(entry) = book.by_media.get_mut(&media_id) {
                if request_id.is_some()
                    && entry.request_id.is_some()
                    && entry.request_id != request_id
                {
                    return Ok(());
                }
                entry.status = SequenceProxyStatus {
                    state: "making".into(),
                    progress: pct,
                    url: None,
                    message: None,
                };
            } else {
                book.by_media.insert(
                    media_id,
                    ProxyEntry {
                        request_id,
                        media_path: media_path.to_owned(),
                        output_path: None,
                        status: SequenceProxyStatus {
                            state: "making".into(),
                            progress: pct,
                            url: None,
                            message: None,
                        },
                    },
                );
            }
        }
        "sequence_proxy_ready" => {
            let output_str = data
                .get("output_path")
                .and_then(serde_json::Value::as_str)
                .unwrap_or("");
            let output_path = PathBuf::from(output_str);
            let url = if output_str.is_empty() {
                None
            } else {
                Some(playback_url_for(state, &output_path))
            };
            let mut book = lock(&state.sequence_proxies)?;
            if let Some(entry) = book.by_media.get_mut(&media_id) {
                if request_id.is_some()
                    && entry.request_id.is_some()
                    && entry.request_id != request_id
                {
                    return Ok(());
                }
                entry.request_id = None;
                entry.output_path = (!output_str.is_empty()).then_some(output_path);
                entry.status = SequenceProxyStatus {
                    state: "ready".into(),
                    progress: 100.0,
                    url,
                    message: None,
                };
            } else {
                book.by_media.insert(
                    media_id,
                    ProxyEntry {
                        request_id: None,
                        media_path: media_path.to_owned(),
                        output_path: (!output_str.is_empty()).then_some(output_path),
                        status: SequenceProxyStatus {
                            state: "ready".into(),
                            progress: 100.0,
                            url,
                            message: None,
                        },
                    },
                );
            }
        }
        "sequence_proxy_failed" => {
            let cancelled = data
                .get("cancelled")
                .and_then(serde_json::Value::as_bool)
                .unwrap_or(false);
            let message = data
                .get("error_message")
                .and_then(serde_json::Value::as_str)
                .unwrap_or("Could not make a playback copy.")
                .to_owned();
            let mut book = lock(&state.sequence_proxies)?;
            if let Some(entry) = book.by_media.get_mut(&media_id) {
                if request_id.is_some()
                    && entry.request_id.is_some()
                    && entry.request_id != request_id
                {
                    return Ok(());
                }
                entry.request_id = None;
                entry.status = if cancelled {
                    SequenceProxyStatus {
                        state: "none".into(),
                        progress: 0.0,
                        url: None,
                        message: None,
                    }
                } else {
                    SequenceProxyStatus {
                        state: "failed".into(),
                        progress: 0.0,
                        url: None,
                        message: Some(message),
                    }
                };
            }
        }
        _ => {}
    }
    Ok(())
}
