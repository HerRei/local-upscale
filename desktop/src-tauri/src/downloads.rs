use std::{
    collections::HashMap,
    path::{Path, PathBuf},
    sync::{
        atomic::{AtomicBool, Ordering},
        Arc, Weak,
    },
    time::Duration,
};

use futures_util::StreamExt;
use reqwest::{header, Client, StatusCode, Url};
use serde_json::json;
use tauri::{AppHandle, Emitter};
use tokio::{
    fs,
    io::{AsyncWriteExt, BufWriter},
    sync::{Mutex as AsyncMutex, Notify, Semaphore, SemaphorePermit},
};

use crate::{
    catalog::{safe_model_filename, sha256_file, verified_file},
    error::{AppError, AppResult},
    state::{emit_state_changed, lock, AppState},
    types::{
        CatalogManifest, CatalogModel, CatalogVideoModel, ModelDownloadStatus, ModelFile,
        WorkerEnvelope,
    },
};

pub const MAX_CONCURRENT_DOWNLOADS: usize = 3;
static DOWNLOAD_CLEANUP_NOTIFY: Notify = Notify::const_new();

#[derive(Clone, Debug)]
pub(crate) struct PlannedFile {
    pub destination: PathBuf,
    pub partial: PathBuf,
    pub expected_size: u64,
    /// A verified-looking copy of this file sits in another family's folder, so it is linked,
    /// not downloaded (`shared_files`): it needs no free space for its bytes.
    pub linkable: bool,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) enum DownloadPhase {
    Queued,
    Downloading,
}

pub(crate) struct DownloadEntry {
    pub order: u64,
    pub status: DownloadPhase,
    pub progress: f64,
    pub downloaded_bytes: u64,
    pub total_bytes: u64,
    pub received_bytes: u64,
    pub phase: &'static str,
    pub planned_files: Vec<PlannedFile>,
    pub cancellation: Arc<AtomicBool>,
    pub cancel_notify: Arc<Notify>,
}

#[derive(Clone, Copy, Default)]
struct DownloadEnv {
    #[cfg(test)]
    allow_local_http: bool,
    #[cfg(test)]
    available_space_override: Option<u64>,
    #[cfg(test)]
    retry_clock: Option<&'static dyn RetryClock>,
    #[cfg(test)]
    progress_interval: Option<Duration>,
}

#[cfg(test)]
trait RetryClock: Send + Sync {
    fn now(&self) -> Duration;
    fn sleep(
        &self,
        duration: Duration,
    ) -> std::pin::Pin<Box<dyn std::future::Future<Output = ()> + Send + '_>>;
}

impl DownloadEnv {
    async fn retry_sleep(
        self,
        duration: Duration,
        cancellation: &AtomicBool,
        notify: &Notify,
    ) -> AppResult<()> {
        let notified = notify.notified();
        tokio::pin!(notified);
        check_cancel(cancellation)?;
        #[cfg(test)]
        if let Some(clock) = self.retry_clock {
            tokio::select! { _ = clock.sleep(duration) => {}, _ = &mut notified => {} }
            return check_cancel(cancellation);
        }
        tokio::select! { _ = tokio::time::sleep(duration) => {}, _ = &mut notified => {} }
        check_cancel(cancellation)
    }

    fn retry_now(self, start: tokio::time::Instant) -> Duration {
        #[cfg(test)]
        if let Some(clock) = self.retry_clock {
            return clock.now();
        }
        start.elapsed()
    }

    fn progress_publish_interval(self) -> Duration {
        #[cfg(test)]
        if let Some(interval) = self.progress_interval {
            return interval;
        }
        Duration::from_secs(1)
    }

    fn is_allowed_url(self, parsed: &Url) -> bool {
        if parsed.host_str().is_none() {
            return false;
        }
        if parsed.scheme() == "https" {
            return true;
        }
        #[cfg(test)]
        if self.allow_local_http
            && parsed.scheme() == "http"
            && parsed.host_str() == Some("127.0.0.1")
        {
            return true;
        }
        false
    }

    fn available_space(self, path: &Path) -> AppResult<u64> {
        #[cfg(test)]
        if let Some(bytes) = self.available_space_override {
            return Ok(bytes);
        }
        Ok(crate::free_space::available(path)?)
    }

    fn client(self) -> AppResult<Client> {
        let policy = reqwest::redirect::Policy::custom(move |attempt| {
            let allowed = self.is_allowed_url(attempt.url());
            if attempt.previous().len() >= 10 || !allowed {
                attempt.stop()
            } else {
                attempt.follow()
            }
        });
        Ok(Client::builder()
            .user_agent(concat!("LocalSR/", env!("CARGO_PKG_VERSION")))
            .connect_timeout(Duration::from_secs(20))
            .tcp_keepalive(Duration::from_secs(15))
            .redirect(policy)
            .build()?)
    }
}

/// A multi-file bundle by id: a video engine, a frame-interpolation or audio model, or a
/// photo bundle (Kandinsky ImageSR).
fn bundle_model(catalog: &CatalogManifest, model_id: &str) -> Option<CatalogVideoModel> {
    crate::catalog::bundles(catalog)
        .find(|model| model.model_id == model_id)
        .cloned()
}

pub async fn download_model(
    state: Arc<AppState>,
    app: AppHandle,
    model_id: String,
    accepted_terms: bool,
) -> AppResult<()> {
    let result = download_model_with_env(
        state.clone(),
        app.clone(),
        model_id.clone(),
        accepted_terms,
        DownloadEnv::default(),
    )
    .await;
    if result.is_ok() {
        let is_flashvsr = lock(&state.catalog).ok().is_some_and(|catalog| {
            bundle_model(&catalog, &model_id).is_some_and(|model| model.engine_kind == "flashvsr")
        });
        if is_flashvsr {
            crate::engine_manager::queue_mlx_component_install_for_flashvsr(
                state.clone(),
                app.clone(),
            );
        }
        crate::commands::trigger_post_download_prepare(&state, &model_id);
    }
    result
}

async fn download_model_with_env<R: tauri::Runtime>(
    state: Arc<AppState>,
    app: AppHandle<R>,
    model_id: String,
    accepted_terms: bool,
    env: DownloadEnv,
) -> AppResult<()> {
    if state.moving_models.load(Ordering::SeqCst) {
        return Err(AppError::Download(
            "wait for the model folder move to finish before downloading".into(),
        ));
    }
    if state.model_root_missing() {
        return Err(AppError::Download(
            "the model folder is unavailable; reconnect the drive, choose another folder, or reset to the default"
                .into(),
        ));
    }
    let target = resolve_target(&state, &model_id)?;
    let model_name = target.display_name();
    target
        .validate_policy(accepted_terms)
        .map_err(|error| with_model_name(error, &model_name))?;
    let planned_files = target
        .planned_files(&state, env)
        .map_err(|error| with_model_name(error, &model_name))?;
    let total_bytes: u64 = planned_files.iter().map(|file| file.expected_size).sum();

    let cancellation = Arc::new(AtomicBool::new(false));
    let cancel_notify = Arc::new(Notify::new());
    loop {
        let notified = DOWNLOAD_CLEANUP_NOTIFY.notified();
        tokio::pin!(notified);
        let wait_for_cancelled = {
            crate::updates::ensure_not_installing(&state)?;
            let _scheduler = lock(&state.scheduler)?;
            crate::updates::ensure_not_installing(&state)?;
            let mut downloads = lock(&state.downloads)?;
            if let Some(existing) = downloads.get(&model_id) {
                if !existing.cancellation.load(Ordering::SeqCst) {
                    return Err(with_model_name(
                        AppError::Download("this model is already downloading".into()),
                        &model_name,
                    ));
                }
                notified.as_mut().enable();
                true
            } else {
                let order = state.download_sequence.fetch_add(1, Ordering::Relaxed);
                downloads.insert(
                    model_id.clone(),
                    DownloadEntry {
                        order,
                        status: DownloadPhase::Queued,
                        progress: 0.0,
                        downloaded_bytes: 0,
                        total_bytes,
                        received_bytes: 0,
                        phase: "downloading",
                        planned_files: planned_files.clone(),
                        cancellation: cancellation.clone(),
                        cancel_notify: cancel_notify.clone(),
                    },
                );
                false
            }
        };
        if !wait_for_cancelled {
            break;
        }
        let _ = tokio::time::timeout(Duration::from_millis(50), &mut notified).await;
    }
    let slot = DownloadSlot::new(&state, &model_id);
    sync_runtime_downloads(&state, None);
    emit_download_event(
        &app,
        "download-queued",
        json!({"model_id": model_id, "total_bytes": total_bytes}),
    );
    emit_state_changed(&app);

    let result = match acquire_download_slot(
        &state.download_semaphore,
        cancellation.as_ref(),
        cancel_notify.as_ref(),
    )
    .await
    {
        Ok(permit) => {
            let start_check = begin_running_download(&state, &model_id, &planned_files, env).await;
            let outcome = match start_check {
                Ok(()) => {
                    sync_runtime_downloads(&state, None);
                    emit_download_event(
                        &app,
                        "download-started",
                        json!({"model_id": model_id, "total_bytes": total_bytes}),
                    );
                    emit_state_changed(&app);
                    target
                        .download(
                            &state,
                            &app,
                            &model_id,
                            cancellation.as_ref(),
                            cancel_notify.as_ref(),
                            env,
                        )
                        .await
                }
                Err(error) => Err(error),
            };
            drop(permit);
            outcome
        }
        Err(error) => Err(error),
    };
    let result = if result.is_err() && cancellation.load(Ordering::SeqCst) {
        Err(AppError::Download("download cancelled".into()))
    } else {
        result
    };
    let reason = result
        .as_ref()
        .err()
        .filter(|error| !is_cancelled(error))
        .map(failure_reason);
    let result = match result {
        Err(error) if !is_cancelled(&error) => Err(with_model_name(error, &model_name)),
        other => other,
    };

    let kept_bytes = planned_files
        .iter()
        .map(|file| {
            if std::fs::metadata(&file.destination)
                .is_ok_and(|m| m.is_file() && m.len() == file.expected_size)
            {
                file.expected_size
            } else {
                std::fs::metadata(&file.partial)
                    .map(|m| m.len().min(file.expected_size))
                    .unwrap_or(0)
            }
        })
        .sum::<u64>();
    if is_cancelled_error(&result) {
        // Cancel keeps the part, so the next start only fetches the rest. Emit before
        // releasing the slot so an immediate restart always queues after download-cancelled.
        emit_download_event(
            &app,
            "download-cancelled",
            json!({"model_id": model_id, "downloaded_bytes": kept_bytes, "total_bytes": total_bytes}),
        );
    }
    drop(slot);
    sync_runtime_downloads(&state, Some(&result));
    if result.is_ok() {
        // The file is installed and verified; a failed catalog refresh must not
        // leave its row stuck at 100%, so report completion first.
        let refreshed = state.refresh_catalog();
        emit_download_event(&app, "download-completed", json!({"model_id": model_id}));
        if let Err(error) = refreshed {
            emit_state_changed(&app);
            return Err(error);
        }
    } else if !is_cancelled_error(&result) {
        if let Err(error) = &result {
            emit_download_event(
                &app,
                "download-failed",
                json!({"model_id": model_id, "error_message": error.to_string(), "reason": reason.unwrap_or("other"), "downloaded_bytes": kept_bytes, "total_bytes": total_bytes}),
            );
        }
    }
    emit_state_changed(&app);
    result
}

fn resolve_target(state: &AppState, model_id: &str) -> AppResult<DownloadTarget> {
    let catalog = lock(&state.catalog)?;
    if let Some(model) = catalog
        .models
        .iter()
        .chain(&catalog.step_downloads)
        .find(|model| model.model_id == model_id)
    {
        Ok(DownloadTarget::Image(Box::new(model.clone())))
    } else if let Some(model) = bundle_model(&catalog, model_id) {
        Ok(DownloadTarget::Video(Box::new(model)))
    } else if let Some(model) = crate::editing::entries_in(&state.model_root())?
        .into_iter()
        .find(|model| model.model_id == model_id)
    {
        Ok(DownloadTarget::Edit(Box::new(model)))
    } else {
        Err(AppError::Validation("unknown model identifier".into()))
    }
}

fn is_cancelled(error: &AppError) -> bool {
    matches!(error, AppError::Download(message) if message == "download cancelled")
}

fn with_model_name(error: AppError, model_name: &str) -> AppError {
    if model_name.is_empty() || is_cancelled(&error) {
        return error;
    }
    let text = error.to_string();
    if text.contains(model_name) {
        return error;
    }
    let prefixed = format!("{model_name}: {text}");
    match error {
        AppError::Validation(_) => AppError::Validation(prefixed),
        AppError::Config(_) => AppError::Config(prefixed),
        _ => AppError::Download(prefixed),
    }
}

fn is_disk_full_io(error: &std::io::Error) -> bool {
    if error.kind() == std::io::ErrorKind::StorageFull {
        return true;
    }
    #[cfg(unix)]
    if matches!(error.raw_os_error(), Some(libc::ENOSPC | libc::EDQUOT)) {
        return true;
    }
    #[cfg(windows)]
    if matches!(error.raw_os_error(), Some(39 | 112)) {
        return true;
    }
    false
}

fn map_storage_io_error(error: std::io::Error) -> AppError {
    if is_disk_full_io(&error) {
        AppError::Download("not enough disk space to finish downloading".into())
    } else if matches!(
        error.kind(),
        std::io::ErrorKind::PermissionDenied | std::io::ErrorKind::ReadOnlyFilesystem
    ) {
        AppError::Download(
            "the model folder cannot be written to; check its permissions or choose another folder"
                .into(),
        )
    } else if error.kind() == std::io::ErrorKind::NotFound {
        AppError::Download(
            "the model folder is unavailable; reconnect the drive, choose another folder, or reset to the default"
                .into(),
        )
    } else {
        AppError::Io(error)
    }
}

fn failure_reason(error: &AppError) -> &'static str {
    if let AppError::Io(io_error) = error {
        if is_disk_full_io(io_error) {
            return "disk_full";
        }
        if matches!(
            io_error.kind(),
            std::io::ErrorKind::PermissionDenied
                | std::io::ErrorKind::ReadOnlyFilesystem
                | std::io::ErrorKind::NotFound
        ) {
            return "folder";
        }
    }
    let message = error.to_string();
    if message.starts_with("not enough disk space") {
        "disk_full"
    } else if message.starts_with("download checksum mismatch")
        || message.starts_with("download size mismatch")
        || message.starts_with("model server sent more data than expected")
    {
        "damaged"
    } else if message.starts_with("the model folder ")
        || message.starts_with("wait for the model folder move")
    {
        "folder"
    } else if (message.starts_with("download did not complete")
        && (message.contains("HTTP 4") || message.contains("HTTP 5")))
        || message.starts_with("model server returned HTTP ")
        || message.starts_with("model server returned an invalid resume range")
    {
        "server"
    } else if message.starts_with("download did not complete") {
        "connection"
    } else {
        "other"
    }
}

fn is_cancelled_error(result: &AppResult<()>) -> bool {
    matches!(result, Err(error) if is_cancelled(error))
}

async fn acquire_download_slot<'a>(
    semaphore: &'a Semaphore,
    cancellation: &AtomicBool,
    cancel_notify: &Notify,
) -> AppResult<SemaphorePermit<'a>> {
    loop {
        let notified = cancel_notify.notified();
        tokio::pin!(notified);
        check_cancel(cancellation)?;
        tokio::select! {
            permit = semaphore.acquire() => {
                let permit = permit.map_err(|_| AppError::Download("download queue closed".into()))?;
                check_cancel(cancellation)?;
                return Ok(permit);
            }
            _ = &mut notified => {
                check_cancel(cancellation)?;
            }
        }
    }
}

async fn begin_running_download(
    state: &AppState,
    model_id: &str,
    planned_files: &[PlannedFile],
    env: DownloadEnv,
) -> AppResult<()> {
    for file in planned_files {
        if let Some(parent) = file.destination.parent() {
            fs::create_dir_all(parent)
                .await
                .map_err(map_storage_io_error)?;
        }
    }
    let model_root = state.model_root();
    let check_dir = planned_files
        .first()
        .and_then(|file| file.destination.parent())
        .unwrap_or(&model_root);
    let mut downloads = lock(&state.downloads)?;
    if let Some(entry) = downloads.get(model_id) {
        check_cancel(entry.cancellation.as_ref())?;
    }
    check_summed_disk_space_locked(&downloads, planned_files, check_dir, env)?;
    if let Some(entry) = downloads.get_mut(model_id) {
        entry.status = DownloadPhase::Downloading;
    }
    Ok(())
}

fn check_summed_disk_space(
    state: &AppState,
    fallback_file: &PlannedFile,
    check_dir: &Path,
    env: DownloadEnv,
) -> AppResult<()> {
    let downloads = lock(&state.downloads)?;
    check_summed_disk_space_locked(
        &downloads,
        std::slice::from_ref(fallback_file),
        check_dir,
        env,
    )
}

fn check_summed_disk_space_locked(
    downloads: &HashMap<String, DownloadEntry>,
    extra_files: &[PlannedFile],
    check_dir: &Path,
    env: DownloadEnv,
) -> AppResult<()> {
    let running_files = downloads
        .values()
        .filter(|entry| entry.status == DownloadPhase::Downloading)
        .flat_map(|entry| entry.planned_files.iter());
    if let Some(refusal) = extra_files
        .iter()
        .find_map(|file| crate::disk_room::fat_refusal(check_dir, file.expected_size))
    {
        return Err(AppError::Download(refusal.into()));
    }
    let mut unique: HashMap<&Path, &PlannedFile> = HashMap::new();
    // One file planned twice counts once, and as a download when any plan downloads it: a
    // bundle file planned as a link whose link then failed is downloaded by its fallback plan,
    // which a running entry's `linkable: true` copy must not hide (bug hunt F9).
    for file in running_files.chain(extra_files.iter()) {
        unique
            .entry(file.destination.as_path())
            .and_modify(|kept| {
                if kept.linkable && !file.linkable {
                    *kept = file;
                }
            })
            .or_insert(file);
    }
    let mut total_remaining: u64 = 0;
    for file in unique.into_values() {
        let installed = file
            .destination
            .metadata()
            .is_ok_and(|metadata| metadata.is_file() && metadata.len() == file.expected_size);
        if installed || file.linkable {
            continue;
        }
        let partial_size = std::fs::metadata(&file.partial)
            .map(|metadata| metadata.len())
            .ok()
            .filter(|size| *size <= file.expected_size)
            .unwrap_or(0);
        total_remaining =
            total_remaining.saturating_add(file.expected_size.saturating_sub(partial_size));
    }
    let available = env.available_space(check_dir)?;
    let needed = total_remaining.saturating_mul(115) / 100;
    if available < needed {
        return Err(AppError::Download(format!(
            "not enough disk space: the download needs about {} MB free, but only {} MB is available",
            needed / 1_000_000,
            available / 1_000_000
        )));
    }
    Ok(())
}

fn sync_runtime_downloads(state: &AppState, finished: Option<&AppResult<()>>) {
    let mut statuses = {
        let downloads = state
            .downloads
            .lock()
            .unwrap_or_else(|poisoned| poisoned.into_inner());
        let mut entries: Vec<(&String, &DownloadEntry)> = downloads.iter().collect();
        entries.sort_by_key(|(_, entry)| entry.order);
        entries
            .into_iter()
            .map(|(model_id, entry)| ModelDownloadStatus {
                model_id: model_id.clone(),
                status: match entry.status {
                    DownloadPhase::Queued => "queued".into(),
                    DownloadPhase::Downloading => "downloading".into(),
                },
                progress: entry.progress,
                downloaded_bytes: entry.downloaded_bytes,
                total_bytes: entry.total_bytes,
                phase: entry.phase.into(),
                received_bytes: entry.received_bytes,
            })
            .collect::<Vec<_>>()
    };
    if let Ok(preparing) = state.worker.preparing_models.lock() {
        for (model_id, (progress, _message)) in preparing.iter() {
            if !statuses.iter().any(|item| item.model_id == *model_id) {
                statuses.push(ModelDownloadStatus {
                    model_id: model_id.clone(),
                    status: "downloading".into(),
                    progress: *progress,
                    downloaded_bytes: 0,
                    total_bytes: 0,
                    phase: "preparing".into(),
                    received_bytes: 0,
                });
            }
        }
    }

    let mut runtime = state
        .runtime
        .lock()
        .unwrap_or_else(|poisoned| poisoned.into_inner());
    let primary = statuses
        .iter()
        .find(|item| item.status == "downloading")
        .or_else(|| statuses.first());
    runtime.download_model_id = primary
        .map(|item| item.model_id.clone())
        .unwrap_or_default();
    runtime.download_progress = primary.map(|item| item.progress).unwrap_or(0.0);
    runtime.downloads = statuses;

    // A running job owns the status line; per-model rows show download progress.
    if !runtime.active_job_id.is_empty() {
        return;
    }
    if runtime.downloads.is_empty() {
        if let Some(outcome) = finished {
            match outcome {
                Ok(()) => {
                    runtime.download_progress = 100.0;
                    runtime.status_title = "Model ready".into();
                    runtime.status_detail = "Downloaded and checked.".into();
                }
                Err(error) if is_cancelled(error) => {
                    runtime.download_progress = 0.0;
                    runtime.status_title = "Download stopped".into();
                    runtime.status_detail =
                        "What was downloaded is kept. The next download continues from there."
                            .into();
                }
                Err(error) => {
                    runtime.download_progress = 0.0;
                    runtime.status_title = "Download failed".into();
                    runtime.status_detail = error.to_string();
                }
            }
        }
    } else if runtime.downloads.len() == 1 {
        runtime.status_title = "Downloading model".into();
        if runtime.download_progress > 0.0 {
            runtime.status_detail =
                format!("Verified download · {:.1}%", runtime.download_progress);
        } else {
            runtime.status_detail = "Downloads are pinned and verified before installation.".into();
        }
    } else {
        let active_count = runtime
            .downloads
            .iter()
            .filter(|item| item.status == "downloading")
            .count();
        let queued_count = runtime.downloads.len().saturating_sub(active_count);
        runtime.status_title = format!("Downloading {} models", active_count.max(1));
        runtime.status_detail = if queued_count > 0 {
            format!("{active_count} active · {queued_count} waiting")
        } else {
            format!("{active_count} active · pinned and verified before installation")
        };
    }
}

/// A model's place among the running downloads. Dropping it frees the place however
/// the download ended, so a failure or a panic never blocks the next download.
struct DownloadSlot<'a> {
    state: &'a AppState,
    model_id: &'a str,
}

impl<'a> DownloadSlot<'a> {
    fn new(state: &'a AppState, model_id: &'a str) -> Self {
        Self { state, model_id }
    }
}

impl Drop for DownloadSlot<'_> {
    fn drop(&mut self) {
        {
            let mut downloads = self
                .state
                .downloads
                .lock()
                .unwrap_or_else(|poisoned| poisoned.into_inner());
            downloads.remove(self.model_id);
        }
        sync_runtime_downloads(self.state, None);
        DOWNLOAD_CLEANUP_NOTIFY.notify_waiters();
    }
}

pub fn cancel_download(state: &AppState, model_id: &str) -> AppResult<()> {
    let downloads = lock(&state.downloads)?;
    let entry = downloads.get(model_id).ok_or_else(|| {
        AppError::coded(
            "errors.host.modelNotDownloading",
            "That model is not being downloaded.",
        )
    })?;
    entry.cancellation.store(true, Ordering::SeqCst);
    entry.cancel_notify.notify_waiters();
    Ok(())
}

fn file_lock_for(state: &AppState, destination: &Path) -> AppResult<Arc<AsyncMutex<()>>> {
    let mut locks = lock(&state.download_file_locks)?;
    locks.retain(|_, weak| weak.strong_count() > 0);
    if let Some(existing) = locks.get(destination).and_then(Weak::upgrade) {
        return Ok(existing);
    }
    let created = Arc::new(AsyncMutex::new(()));
    locks.insert(destination.to_path_buf(), Arc::downgrade(&created));
    Ok(created)
}

async fn lock_file_with_cancel<'a>(
    mutex: &'a AsyncMutex<()>,
    cancellation: &AtomicBool,
    cancel_notify: &Notify,
) -> AppResult<tokio::sync::MutexGuard<'a, ()>> {
    loop {
        let notified = cancel_notify.notified();
        tokio::pin!(notified);
        check_cancel(cancellation)?;
        tokio::select! {
            guard = mutex.lock() => {
                check_cancel(cancellation)?;
                return Ok(guard);
            }
            _ = &mut notified => {
                check_cancel(cancellation)?;
            }
        }
    }
}

enum DownloadTarget {
    Image(Box<CatalogModel>),
    Video(Box<CatalogVideoModel>),
    Edit(Box<crate::editing::EditModel>),
}

impl DownloadTarget {
    fn display_name(&self) -> String {
        match self {
            Self::Image(model) => {
                if !model.display_name.is_empty() {
                    model.display_name.clone()
                } else {
                    let name = model.name.split(" — ").next().unwrap_or(&model.name);
                    name.replace(" 4x ", " ×4 ")
                        .replace(" 2x ", " ×2 ")
                        .replace(" 1x ", " ×1 ")
                }
            }
            Self::Video(model) => model
                .name
                .split(" — ")
                .next()
                .unwrap_or(&model.name)
                .to_owned(),
            Self::Edit(model) => {
                crate::editing::model_name(&model.model_id).unwrap_or_else(|| model.name.clone())
            }
        }
    }

    fn validate_policy(&self, accepted_terms: bool) -> AppResult<()> {
        let coming_soon_name = match self {
            Self::Image(model) if model.is_coming_soon() => Some(model.name.as_str()),
            Self::Video(model) if model.is_coming_soon() => Some(model.name.as_str()),
            Self::Edit(model) if model.is_coming_soon() => Some(model.name.as_str()),
            _ => None,
        };
        if let Some(name) = coming_soon_name {
            return Err(AppError::Validation(
                crate::types::coming_soon_error_message(name),
            ));
        }
        let (allowed, terms_required) = match self {
            Self::Image(model) => (
                model.automated_download_allowed,
                model.terms_acceptance_required,
            ),
            Self::Video(model) => (
                model.automated_download_allowed,
                model.terms_acceptance_required,
            ),
            Self::Edit(model) => (
                model.automated_download_allowed,
                model.terms_acceptance_required,
            ),
        };
        if !allowed {
            return Err(AppError::Validation(
                "this model requires a manual upstream download because its terms are unclear"
                    .into(),
            ));
        }
        if terms_required && !accepted_terms {
            return Err(AppError::Validation(
                "review and accept the model-specific license before downloading".into(),
            ));
        }
        Ok(())
    }

    fn planned_files(&self, state: &AppState, env: DownloadEnv) -> AppResult<Vec<PlannedFile>> {
        match self {
            Self::Image(model) => {
                safe_model_filename(&model.filename)?;
                validate_artifact_metadata_with_env(
                    &model.download_url,
                    model.size_bytes,
                    &model.sha256,
                    env,
                )?;
                let destination = state.model_root().join(&model.filename);
                Ok(vec![PlannedFile {
                    partial: partial_path(&destination),
                    destination,
                    expected_size: model.size_bytes,
                    linkable: false,
                }])
            }
            Self::Video(model) => planned_bundle_files(state, &model.family, &model.files, env),
            Self::Edit(model) => planned_bundle_files(state, &model.family, &model.files, env),
        }
    }

    async fn download<R: tauri::Runtime>(
        &self,
        state: &Arc<AppState>,
        app: &AppHandle<R>,
        model_id: &str,
        cancellation: &AtomicBool,
        cancel_notify: &Notify,
        env: DownloadEnv,
    ) -> AppResult<()> {
        let client = env.client()?;
        match self {
            Self::Image(model) => {
                safe_model_filename(&model.filename)?;
                let destination = state.model_root().join(&model.filename);
                download_one(
                    &client,
                    app,
                    state,
                    model_id,
                    &model.download_url,
                    &destination,
                    model.size_bytes,
                    &model.sha256,
                    0,
                    model.size_bytes,
                    cancellation,
                    cancel_notify,
                    env,
                )
                .await
            }
            Self::Video(model) => {
                download_bundle(
                    &client,
                    state,
                    app,
                    model_id,
                    &model.family,
                    &model.files,
                    cancellation,
                    cancel_notify,
                    env,
                )
                .await
            }
            Self::Edit(model) => {
                download_bundle(
                    &client,
                    state,
                    app,
                    model_id,
                    &model.family,
                    &model.files,
                    cancellation,
                    cancel_notify,
                    env,
                )
                .await
            }
        }
    }
}

fn planned_bundle_files(
    state: &AppState,
    family: &str,
    files: &[ModelFile],
    env: DownloadEnv,
) -> AppResult<Vec<PlannedFile>> {
    safe_model_filename(family)?;
    let mut planned = Vec::with_capacity(files.len());
    for file in files {
        safe_model_filename(&file.filename)?;
        validate_artifact_metadata_with_env(
            &file.download_url,
            file.size_bytes,
            &file.sha256,
            env,
        )?;
        let destination = state.model_root().join(family).join(&file.filename);
        let sources = crate::shared_files::sources_for_destination(
            state,
            &destination,
            file.size_bytes,
            &file.sha256,
        );
        let linkable = crate::shared_files::can_hard_link(&sources, &destination, file.size_bytes);
        planned.push(PlannedFile {
            partial: partial_path(&destination),
            destination,
            expected_size: file.size_bytes,
            linkable,
        });
    }
    Ok(planned)
}

fn partial_path(destination: &Path) -> PathBuf {
    destination.with_extension(format!(
        "{}.part",
        destination
            .extension()
            .and_then(|value| value.to_str())
            .unwrap_or("download")
    ))
}

fn set_verifying<R: tauri::Runtime>(
    state: &AppState,
    app: &AppHandle<R>,
    model_id: &str,
    value: bool,
    downloaded: u64,
    total: u64,
) {
    set_download_phase(
        state,
        model_id,
        if value { "verifying" } else { "downloading" },
    );
    publish_progress(state, app, model_id, downloaded, total);
}

fn set_download_phase(state: &AppState, model_id: &str, phase: &'static str) -> bool {
    if let Ok(mut entries) = state.downloads.lock() {
        if let Some(entry) = entries.get_mut(model_id) {
            let changed = entry.phase != phase;
            entry.phase = phase;
            return changed;
        }
    }
    false
}

#[allow(clippy::too_many_arguments)]
async fn tracked_verify<R: tauri::Runtime>(
    state: &AppState,
    app: &AppHandle<R>,
    model_id: &str,
    path: &Path,
    size: u64,
    sha: &str,
    downloaded: u64,
    total: u64,
) -> AppResult<bool> {
    if !fs::metadata(path)
        .await
        .is_ok_and(|m| m.is_file() && m.len() == size)
    {
        return Ok(false);
    }
    set_verifying(state, app, model_id, true, downloaded, total);
    let result = verified_file_async(path, size, sha).await;
    set_verifying(state, app, model_id, false, downloaded, total);
    result
}

#[allow(clippy::too_many_arguments)]
async fn download_bundle<R: tauri::Runtime>(
    client: &Client,
    state: &Arc<AppState>,
    app: &AppHandle<R>,
    model_id: &str,
    family: &str,
    files: &[ModelFile],
    cancellation: &AtomicBool,
    cancel_notify: &Notify,
    env: DownloadEnv,
) -> AppResult<()> {
    safe_model_filename(family)?;
    let total = files.iter().map(|file| file.size_bytes).sum();
    let mut completed = 0;
    for file in files {
        check_cancel(cancellation)?;
        safe_model_filename(&file.filename)?;
        let destination = state.model_root().join(family).join(&file.filename);
        if tracked_verify(
            state,
            app,
            model_id,
            &destination,
            file.size_bytes,
            &file.sha256,
            completed,
            total,
        )
        .await?
        {
            completed += file.size_bytes;
            publish_progress(state, app, model_id, completed, total);
            continue;
        }
        download_one(
            client,
            app,
            state,
            model_id,
            &file.download_url,
            &destination,
            file.size_bytes,
            &file.sha256,
            completed,
            total,
            cancellation,
            cancel_notify,
            env,
        )
        .await?;
        completed += file.size_bytes;
        publish_progress(state, app, model_id, completed, total);
    }
    Ok(())
}

#[allow(clippy::too_many_arguments)]
async fn download_one<R: tauri::Runtime>(
    client: &Client,
    app: &AppHandle<R>,
    state: &Arc<AppState>,
    model_id: &str,
    url: &str,
    destination: &Path,
    expected_size: u64,
    expected_sha256: &str,
    completed_before: u64,
    overall_total: u64,
    cancellation: &AtomicBool,
    cancel_notify: &Notify,
    env: DownloadEnv,
) -> AppResult<()> {
    validate_artifact_metadata_with_env(url, expected_size, expected_sha256, env)?;
    // One download of a file at a time, whichever family folder it goes to: the second
    // family then finds the first one's verified copy and links it.
    let content_mutex = file_lock_for(state, &PathBuf::from(format!("sha256:{expected_sha256}")))?;
    let _content_guard = lock_file_with_cancel(&content_mutex, cancellation, cancel_notify).await?;
    let file_mutex = file_lock_for(state, destination)?;
    let _file_guard = lock_file_with_cancel(&file_mutex, cancellation, cancel_notify).await?;
    if tracked_verify(
        state,
        app,
        model_id,
        destination,
        expected_size,
        expected_sha256,
        completed_before,
        overall_total,
    )
    .await?
    {
        return Ok(());
    }
    let partial = partial_path(destination);
    let parent = destination
        .parent()
        .ok_or_else(|| AppError::Validation("model destination has no parent".into()))?;
    fs::create_dir_all(parent)
        .await
        .map_err(map_storage_io_error)?;
    let complete_partial = fs::metadata(&partial)
        .await
        .is_ok_and(|m| m.is_file() && m.len() == expected_size);
    if complete_partial {
        set_verifying(
            state,
            app,
            model_id,
            true,
            completed_before + expected_size,
            overall_total,
        );
    }
    let reused =
        reuse_complete_partial(&partial, destination, expected_size, expected_sha256).await;
    if complete_partial {
        set_verifying(
            state,
            app,
            model_id,
            false,
            completed_before
                + if reused.as_ref().is_ok_and(|v| *v) {
                    expected_size
                } else {
                    0
                },
            overall_total,
        );
    }
    if reused? {
        return Ok(());
    }
    if link_shared_file(
        state,
        app,
        model_id,
        destination,
        parent,
        expected_size,
        expected_sha256,
        completed_before,
        overall_total,
        env,
    )
    .await?
    {
        // The half-fetched copy of this file, if any, is of no use now.
        let _ = fs::remove_file(&partial).await;
        return Ok(());
    }
    let fallback = PlannedFile {
        destination: destination.to_path_buf(),
        partial: partial.clone(),
        expected_size,
        linkable: false,
    };
    check_summed_disk_space(state, &fallback, parent, env)?;

    let clock_start = tokio::time::Instant::now();
    let mut outage_started = env.retry_now(clock_start);
    let mut failures = 0_u32;
    let mut server_attempts = 0_u32;
    let mut trickle_reconnects = 0_u32;
    let mut range_restarts = 0_u32;
    loop {
        check_cancel(cancellation)?;
        let before = fs::metadata(&partial).await.map(|m| m.len()).unwrap_or(0);
        let mut saw_healthy_burst = false;
        let result = download_attempt(
            client,
            app,
            state,
            model_id,
            url,
            &partial,
            expected_size,
            completed_before,
            overall_total,
            cancellation,
            env,
            trickle_reconnects < MAX_CONSECUTIVE_TRICKLE_RECONNECTS,
            &mut saw_healthy_burst,
        )
        .await;
        let error = match result {
            Ok(()) => break,
            Err(error) if is_cancelled(&error) => return Err(error),
            Err(error) => error,
        };
        let message = error.to_string();
        if message.starts_with("model server sent more data than expected") {
            return Err(error);
        }
        if message == RANGE_RESTART_ERROR {
            range_restarts += 1;
            if range_restarts > 1 {
                return Err(AppError::Download(format!(
                    "download size mismatch: the model server's file ends before the expected \
                     {expected_size} bytes; the partial file was removed"
                )));
            }
        }
        let is_trickle = message.starts_with(TRICKLE_ERROR);
        let after = fs::metadata(&partial).await.map(|m| m.len()).unwrap_or(0);
        let made_progress = after > before;
        if is_trickle {
            if saw_healthy_burst && made_progress {
                trickle_reconnects = 0;
            } else {
                trickle_reconnects = trickle_reconnects.saturating_add(1);
            }
            outage_started = env.retry_now(clock_start);
            failures = 0;
            env.retry_sleep(Duration::from_secs(1), cancellation, cancel_notify)
                .await?;
            continue;
        }
        if saw_healthy_burst && made_progress {
            trickle_reconnects = 0;
        }
        if made_progress {
            server_attempts = 0;
        }
        let is_retryable_server = message.contains("model server returned HTTP 408")
            || message.contains("model server returned HTTP 429")
            || message.contains("model server returned HTTP 5");
        let connection = matches!(error, AppError::Network(_))
            || message.starts_with("connection ended")
            || message.starts_with("the model server stopped sending data");
        if !connection && !is_retryable_server {
            return Err(error);
        }
        if is_retryable_server {
            server_attempts += 1;
            if server_attempts >= 6 {
                return Err(AppError::Download(format!(
                    "download did not complete after {server_attempts} attempts: {error}"
                )));
            }
            let backoff = match server_attempts {
                1 => 2,
                2 => 5,
                3 => 12,
                4 => 25,
                _ => 45,
            };
            if set_download_phase(state, model_id, "downloading") {
                publish_progress(
                    state,
                    app,
                    model_id,
                    completed_before.saturating_add(after),
                    overall_total,
                );
            }
            env.retry_sleep(Duration::from_secs(backoff), cancellation, cancel_notify)
                .await?;
            continue;
        }
        let after = fs::metadata(&partial).await.map(|m| m.len()).unwrap_or(0);
        let now = env.retry_now(clock_start);
        if after > before {
            outage_started = now;
            failures = 0;
        }
        let elapsed = now.saturating_sub(outage_started);
        if elapsed >= Duration::from_secs(600) {
            return Err(AppError::Download(format!(
                "download did not complete after connection retries: {error}"
            )));
        }
        let delay = Duration::from_secs(match failures {
            0 => 5,
            1 => 10,
            2 => 20,
            3 => 40,
            _ => 60,
        });
        failures = failures.saturating_add(1);
        // Keep reporting the connection wait through subsequent attempts until bytes arrive.
        set_download_phase(state, model_id, "waiting_for_connection");
        publish_progress(
            state,
            app,
            model_id,
            completed_before.saturating_add(after),
            overall_total,
        );
        env.retry_sleep(
            delay.min(Duration::from_secs(600) - elapsed),
            cancellation,
            cancel_notify,
        )
        .await?;
    }

    let actual_size = fs::metadata(&partial)
        .await
        .map_err(map_storage_io_error)?
        .len();
    if actual_size != expected_size {
        let _ = fs::remove_file(&partial).await;
        return Err(AppError::Download(format!(
            "download size mismatch: expected {expected_size}, received {actual_size}"
        )));
    }
    set_verifying(
        state,
        app,
        model_id,
        true,
        completed_before + expected_size,
        overall_total,
    );
    let partial_for_hash = partial.clone();
    let actual_sha256 = tokio::task::spawn_blocking(move || sha256_file(&partial_for_hash))
        .await
        .map_err(|error| AppError::Download(format!("checksum task failed: {error}")))?;
    set_verifying(
        state,
        app,
        model_id,
        false,
        completed_before + expected_size,
        overall_total,
    );
    let actual_sha256 = actual_sha256?;
    if !actual_sha256.eq_ignore_ascii_case(expected_sha256) {
        let _ = fs::remove_file(&partial).await;
        return Err(AppError::Download(
            "download checksum mismatch; the untrusted partial file was removed".into(),
        ));
    }
    check_cancel(cancellation)?;

    install_atomically(&partial, destination).await?;
    Ok(())
}

#[allow(clippy::too_many_arguments)]
async fn download_attempt<R: tauri::Runtime>(
    client: &Client,
    app: &AppHandle<R>,
    state: &Arc<AppState>,
    model_id: &str,
    url: &str,
    partial: &Path,
    expected_size: u64,
    completed_before: u64,
    overall_total: u64,
    cancellation: &AtomicBool,
    env: DownloadEnv,
    allow_trickle_reconnect: bool,
    saw_healthy_burst: &mut bool,
) -> AppResult<()> {
    let existing = fs::metadata(partial)
        .await
        .map(|metadata| metadata.len())
        .unwrap_or(0);
    let offset = if existing <= expected_size {
        existing
    } else {
        0
    };
    if existing > expected_size {
        fs::remove_file(partial)
            .await
            .map_err(map_storage_io_error)?;
    }
    if offset == expected_size {
        return Ok(());
    }
    let mut request = client.get(url);
    if offset > 0 {
        request = request.header(header::RANGE, format!("bytes={offset}-"));
    }
    let response = until_data(request.send(), cancellation, STALL_LIMIT).await??;
    if !env.is_allowed_url(response.url()) {
        return Err(AppError::Download("model redirect left HTTPS".into()));
    }
    let status = response.status();
    if offset > 0 && status == StatusCode::RANGE_NOT_SATISFIABLE {
        // Stale or mismatched partial file: discard and retry cleanly from byte 0.
        let _ = fs::remove_file(partial).await;
        return Err(AppError::Download(RANGE_RESTART_ERROR.into()));
    }
    if !status.is_success() {
        return Err(AppError::Download(format!(
            "model server returned HTTP {status}"
        )));
    }
    let resume = offset > 0 && status == StatusCode::PARTIAL_CONTENT;
    if resume {
        let valid_range = response
            .headers()
            .get(header::CONTENT_RANGE)
            .and_then(|value| value.to_str().ok())
            .is_some_and(|value| valid_content_range(value, offset, expected_size));
        if !valid_range {
            let _ = fs::remove_file(partial).await;
            return Err(AppError::Download(
                "model server returned an invalid resume range".into(),
            ));
        }
    }
    let accept_ranges_bytes = response
        .headers()
        .get(header::ACCEPT_RANGES)
        .and_then(|value| value.to_str().ok())
        .is_some_and(|value| value.eq_ignore_ascii_case("bytes"));
    // Only trust Accept-Ranges on an initial full GET; if a ranged GET got 200 OK instead of
    // 206 Partial Content, the server ignored Range and reconnecting would restart from byte 0.
    let can_resume = resume || (offset == 0 && accept_ranges_bytes);
    let mut downloaded = if resume { offset } else { 0 };
    let mut last_published = downloaded;
    let mut last_published_at = tokio::time::Instant::now();
    let mut trickle = TrickleGuard::new(tokio::time::Instant::now());
    let file = if resume {
        fs::OpenOptions::new()
            .create(true)
            .append(true)
            .open(partial)
            .await
            .map_err(map_storage_io_error)?
    } else {
        fs::File::create(partial)
            .await
            .map_err(map_storage_io_error)?
    };
    let mut output = BufWriter::with_capacity(256 * 1024, file);
    let mut stream = response.bytes_stream();
    loop {
        let next = match until_data(stream.next(), cancellation, STALL_LIMIT).await {
            Ok(item) => item,
            Err(error) => {
                let _ = output.flush().await;
                return Err(error);
            }
        };
        let Some(chunk) = next else {
            break;
        };
        let chunk = match chunk {
            Ok(bytes) => bytes,
            Err(error) => {
                let _ = output.flush().await;
                return Err(error.into());
            }
        };
        downloaded = downloaded.saturating_add(chunk.len() as u64);
        if downloaded > expected_size {
            drop(output);
            let _ = fs::remove_file(partial).await;
            return Err(AppError::Download(
                "model server sent more data than expected".into(),
            ));
        }
        output
            .write_all(&chunk)
            .await
            .map_err(map_storage_io_error)?;
        let mut connection_recovered = false;
        if let Ok(mut entries) = state.downloads.lock() {
            if let Some(entry) = entries.get_mut(model_id) {
                entry.received_bytes = entry.received_bytes.saturating_add(chunk.len() as u64);
                if entry.phase == "waiting_for_connection" && !chunk.is_empty() {
                    entry.phase = "downloading";
                    connection_recovered = true;
                }
            }
        }
        if connection_recovered
            || last_published_at.elapsed() >= env.progress_publish_interval()
            || downloaded.saturating_sub(last_published) >= 4 * 1024 * 1024
            || downloaded == expected_size
        {
            publish_progress(
                state,
                app,
                model_id,
                completed_before.saturating_add(downloaded),
                overall_total,
            );
            last_published = downloaded;
            last_published_at = tokio::time::Instant::now();
        }
        let slowed = trickle.record(chunk.len() as u64, tokio::time::Instant::now());
        if trickle.saw_healthy_burst() {
            *saw_healthy_burst = true;
        }
        if allow_trickle_reconnect && can_resume && slowed && downloaded < expected_size {
            output.flush().await.map_err(map_storage_io_error)?;
            return Err(AppError::Download(TRICKLE_ERROR.into()));
        }
    }
    output.flush().await.map_err(map_storage_io_error)?;
    output
        .into_inner()
        .sync_all()
        .await
        .map_err(map_storage_io_error)?;
    if downloaded != expected_size {
        return Err(AppError::Download(format!(
            "connection ended at {downloaded} of {expected_size} bytes"
        )));
    }
    Ok(())
}

async fn verified_file_async(
    path: &Path,
    expected_size: u64,
    expected_sha256: &str,
) -> AppResult<bool> {
    let path = path.to_path_buf();
    let expected_sha256 = expected_sha256.to_owned();
    tokio::task::spawn_blocking(move || verified_file(&path, expected_size, &expected_sha256))
        .await
        .map_err(|error| AppError::Download(format!("verification task failed: {error}")))
}

#[cfg(test)]
fn validate_artifact_metadata(url: &str, size: u64, sha256: &str) -> AppResult<()> {
    validate_artifact_metadata_with_env(url, size, sha256, DownloadEnv::default())
}

fn validate_artifact_metadata_with_env(
    url: &str,
    size: u64,
    sha256: &str,
    env: DownloadEnv,
) -> AppResult<()> {
    let parsed = Url::parse(url)
        .map_err(|_| AppError::Validation("model catalog contains an invalid URL".into()))?;
    if !env.is_allowed_url(&parsed) {
        return Err(AppError::Validation("model downloads require HTTPS".into()));
    }
    if !parsed.username().is_empty() || parsed.password().is_some() {
        return Err(AppError::Validation(
            "model download URLs must not contain credentials".into(),
        ));
    }
    if parsed
        .path_segments()
        .into_iter()
        .flatten()
        .any(|segment| segment == "revision-not-set")
    {
        return Err(AppError::Validation(
            "this model is not available for download yet in this build".into(),
        ));
    }
    if size == 0 || sha256.len() != 64 || !sha256.bytes().all(|byte| byte.is_ascii_hexdigit()) {
        return Err(AppError::Validation(
            "model catalog is missing a valid size or SHA-256 digest".into(),
        ));
    }
    Ok(())
}

/// A partial that already has the full length was cut off before its check. A sound one is
/// installed; a corrupt one is removed so this download starts over instead of failing.
async fn reuse_complete_partial(
    partial: &Path,
    destination: &Path,
    expected_size: u64,
    expected_sha256: &str,
) -> AppResult<bool> {
    let complete = fs::metadata(partial)
        .await
        .is_ok_and(|metadata| metadata.len() == expected_size);
    if !complete {
        return Ok(false);
    }
    let partial_for_hash = partial.to_path_buf();
    let actual_sha256 = tokio::task::spawn_blocking(move || sha256_file(&partial_for_hash))
        .await
        .map_err(|error| AppError::Download(format!("checksum task failed: {error}")))??;
    if actual_sha256.eq_ignore_ascii_case(expected_sha256) {
        install_atomically(partial, destination).await?;
        return Ok(true);
    }
    fs::remove_file(partial)
        .await
        .map_err(map_storage_io_error)?;
    Ok(false)
}

/// Link `destination` to the verified copy of the same file in another family's folder.
/// False when there is none (or none that hashes right): the caller downloads it.
#[allow(clippy::too_many_arguments)]
async fn link_shared_file<R: tauri::Runtime>(
    state: &Arc<AppState>,
    app: &AppHandle<R>,
    model_id: &str,
    destination: &Path,
    parent: &Path,
    expected_size: u64,
    expected_sha256: &str,
    completed_before: u64,
    overall_total: u64,
    env: DownloadEnv,
) -> AppResult<bool> {
    let sources = crate::shared_files::sources_for_destination(
        state,
        destination,
        expected_size,
        expected_sha256,
    );
    if !crate::shared_files::has_candidate(&sources, expected_size) {
        return Ok(false);
    }
    let temporary = appended_path(destination, ".link");
    set_verifying(
        state,
        app,
        model_id,
        true,
        completed_before + expected_size,
        overall_total,
    );
    let (hash_temporary, hash_sha256) = (temporary.clone(), expected_sha256.to_owned());
    let check_state = Arc::clone(state);
    let fallback = PlannedFile {
        destination: destination.to_path_buf(),
        partial: partial_path(destination),
        expected_size,
        linkable: false,
    };
    let check_parent = parent.to_path_buf();
    let linked = tokio::task::spawn_blocking(move || {
        crate::shared_files::link_verified_checked(
            &sources,
            &hash_temporary,
            expected_size,
            &hash_sha256,
            || check_summed_disk_space(&check_state, &fallback, &check_parent, env),
        )
    })
    .await
    .map_err(|error| AppError::Download(format!("link task failed: {error}")))?;
    set_verifying(state, app, model_id, false, completed_before, overall_total);
    if linked?.is_none() {
        return Ok(false);
    }
    install_atomically(&temporary, destination).await?;
    Ok(true)
}

async fn install_atomically(partial: &Path, destination: &Path) -> AppResult<()> {
    let backup = appended_path(destination, ".replaced");
    let had_destination = fs::metadata(destination).await.is_ok();
    if had_destination {
        if fs::metadata(&backup).await.is_ok() {
            fs::remove_file(&backup)
                .await
                .map_err(map_storage_io_error)?;
        }
        fs::rename(destination, &backup)
            .await
            .map_err(map_storage_io_error)?;
    }
    if let Err(error) = fs::rename(partial, destination).await {
        if had_destination {
            let _ = fs::rename(&backup, destination).await;
        }
        return Err(map_storage_io_error(error));
    }
    // The copy a crash between the two renames left behind is as stale as the one
    // just replaced.
    let _ = fs::remove_file(backup).await;
    Ok(())
}

fn appended_path(path: &Path, suffix: &str) -> PathBuf {
    let mut value = path.as_os_str().to_os_string();
    value.push(suffix);
    PathBuf::from(value)
}

fn valid_content_range(value: &str, offset: u64, expected_size: u64) -> bool {
    let Some(value) = value.strip_prefix("bytes ") else {
        return false;
    };
    let Some((range, total)) = value.split_once('/') else {
        return false;
    };
    let Some((start, end)) = range.split_once('-') else {
        return false;
    };
    let Ok(start) = start.parse::<u64>() else {
        return false;
    };
    let Ok(end) = end.parse::<u64>() else {
        return false;
    };
    let Ok(total) = total.parse::<u64>() else {
        return false;
    };
    start == offset && end >= start && end < expected_size && total == expected_size
}

fn publish_progress<R: tauri::Runtime>(
    state: &AppState,
    app: &AppHandle<R>,
    model_id: &str,
    downloaded: u64,
    total: u64,
) {
    let progress = if total > 0 {
        (downloaded as f64 / total as f64 * 100.0).clamp(0.0, 100.0)
    } else {
        0.0
    };
    let mut phase = "downloading";
    let mut received_bytes = 0;
    if let Ok(mut downloads) = state.downloads.lock() {
        if let Some(entry) = downloads.get_mut(model_id) {
            phase = entry.phase;
            received_bytes = entry.received_bytes;
            entry.progress = progress;
            entry.downloaded_bytes = downloaded;
            entry.total_bytes = total;
        }
    }
    sync_runtime_downloads(state, None);
    emit_download_event(
        app,
        "download-progress",
        json!({
            "model_id": model_id,
            "downloaded_bytes": downloaded,
            "total_bytes": total,
            "progress": progress,
            "phase": phase,
            "received_bytes": received_bytes
        }),
    );
}

fn emit_download_event<R: tauri::Runtime>(
    app: &AppHandle<R>,
    message_type: &str,
    data: serde_json::Value,
) {
    let _ = app.emit(
        "worker-message",
        WorkerEnvelope {
            message_type: message_type.into(),
            data,
        },
    );
}

/// How long a server may stay silent, before it answers and between two pieces of the
/// file, before the attempt is given up. The attempt can resume from the partial file.
const STALL_LIMIT: Duration = Duration::from_secs(45);
/// Sustained low-speed reconnect window for resumable downloads: if a stream stays under
/// 100 KB/s for 30 s, reopen with `Range` resume so a throttled CDN connection recovers.
const TRICKLE_WINDOW: Duration = Duration::from_secs(30);
const TRICKLE_MIN_BYTES_PER_SEC: u64 = 100 * 1024;
const HEALTHY_BURST_BYTES: u64 = 5 * 1024 * 1024;
const HEALTHY_BYTES_PER_SEC: u64 = 250 * 1024;
const MAX_CONSECUTIVE_TRICKLE_RECONNECTS: u32 = 2;
const TRICKLE_ERROR: &str = "the model server connection slowed to a trickle";
/// A ranged GET answered 416: the partial file was removed and the download starts again from
/// byte 0, once. A second 416 means the server's file ends before the catalog size, so a
/// restart can only download the same short file again (bug hunt F8).
const RANGE_RESTART_ERROR: &str = "connection ended before resume range could be satisfied";
/// How often a wait for the server looks at the cancel flag.
const CANCEL_POLL: Duration = Duration::from_millis(250);

struct TrickleGuard {
    window_start: tokio::time::Instant,
    window_bytes: u64,
    healthy_burst: bool,
}

impl TrickleGuard {
    fn new(now: tokio::time::Instant) -> Self {
        Self {
            window_start: now,
            window_bytes: 0,
            healthy_burst: false,
        }
    }

    fn saw_healthy_burst(&self) -> bool {
        self.healthy_burst
    }

    /// Record `bytes` received at `now`; returns true when a full `TRICKLE_WINDOW` averaged
    /// below `TRICKLE_MIN_BYTES_PER_SEC`.
    fn record(&mut self, bytes: u64, now: tokio::time::Instant) -> bool {
        self.window_bytes = self.window_bytes.saturating_add(bytes);
        let elapsed = now.saturating_duration_since(self.window_start);
        let elapsed_ms = elapsed.as_millis().max(1) as u64;
        let bytes_per_sec = self.window_bytes.saturating_mul(1000) / elapsed_ms;
        if self.window_bytes >= HEALTHY_BURST_BYTES && bytes_per_sec >= HEALTHY_BYTES_PER_SEC {
            self.healthy_burst = true;
        }
        if elapsed < TRICKLE_WINDOW {
            return false;
        }
        self.window_start = now;
        self.window_bytes = 0;
        bytes_per_sec < TRICKLE_MIN_BYTES_PER_SEC
    }
}

/// Wait for `data`, but end the wait when the user cancels or the server has been
/// silent for `stall_limit`. A dead connection never answers, so without this a
/// cancel would be seen only after the next piece of data.
async fn until_data<T>(
    data: impl std::future::Future<Output = T>,
    cancellation: &AtomicBool,
    stall_limit: Duration,
) -> AppResult<T> {
    let mut data = std::pin::pin!(data);
    let started = tokio::time::Instant::now();
    loop {
        check_cancel(cancellation)?;
        let silent = started.elapsed();
        if silent >= stall_limit {
            return Err(AppError::Download(
                "the model server stopped sending data".into(),
            ));
        }
        let wait = CANCEL_POLL.min(stall_limit - silent);
        if let Ok(value) = tokio::time::timeout(wait, data.as_mut()).await {
            check_cancel(cancellation)?;
            return Ok(value);
        }
    }
}

fn check_cancel(cancellation: &AtomicBool) -> AppResult<()> {
    if cancellation.load(Ordering::SeqCst) {
        Err(AppError::Download("download cancelled".into()))
    } else {
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use std::sync::atomic::AtomicUsize;

    use axum::{
        body::Body,
        extract::{Path as AxumPath, State as AxumState},
        http::{header as http_header, StatusCode as AxumStatus},
        response::Response,
        routing::get,
        Router,
    };
    use sha2::{Digest, Sha256};

    use super::*;

    /// A file of the right size whose bytes changed and whose modification time was put back
    /// is not the file that was verified: a restarted download hashes it, so it downloads
    /// again. Any "already verified" shortcut must keep this true.
    #[test]
    fn a_present_file_with_other_bytes_and_a_restored_mtime_is_not_verified() {
        use std::io::Write;
        let directory = tempfile::tempdir().unwrap();
        let path = directory.path().join("model.bin");
        std::fs::write(&path, vec![7_u8; 4096]).unwrap();
        let hash = sha256_file(&path).unwrap();
        let modified = std::fs::metadata(&path).unwrap().modified().unwrap();
        assert!(verified_file(&path, 4096, &hash));
        let mut file = std::fs::OpenOptions::new().write(true).open(&path).unwrap();
        file.write_all(b"different").unwrap();
        file.set_modified(modified).unwrap();
        drop(file);
        let meta = std::fs::metadata(&path).unwrap();
        assert_eq!((meta.len(), meta.modified().unwrap()), (4096, modified));
        assert!(!verified_file(&path, 4096, &hash));
    }

    /// The check a restarted bundle download makes of each file already in place.
    #[test]
    #[ignore = "manual timing benchmark; run with --ignored --nocapture"]
    fn benchmark_present_file_verification() {
        use std::io::Write;
        let directory = tempfile::tempdir().unwrap();
        let path = directory.path().join("model.bin");
        let mut file = std::fs::File::create(&path).unwrap();
        let mut block = vec![0_u8; 1024 * 1024];
        for (i, byte) in block.iter_mut().enumerate() {
            *byte = (i * 31 % 251) as u8;
        }
        for _ in 0..256 {
            file.write_all(&block).unwrap();
        }
        drop(file);
        let (size, hash) = {
            let hash = sha256_file(&path).unwrap();
            (std::fs::metadata(&path).unwrap().len(), hash)
        };
        for _ in 0..9 {
            let start = std::time::Instant::now();
            assert!(verified_file(&path, size, &hash));
            println!(
                "verified_file_256mb_ms={:.3}",
                start.elapsed().as_secs_f64() * 1000.0
            );
        }
    }

    #[test]
    fn the_lightning_add_on_downloads_like_an_edit_bundle_into_its_family_folder() {
        let directory = tempfile::tempdir().unwrap();
        let state = AppState::from_paths(crate::paths::AppPaths::under(directory.path())).unwrap();
        let target = resolve_target(&state, "qwen_edit_2511_lightning_4step").unwrap();
        assert!(matches!(&target, DownloadTarget::Edit(model) if model.kind.is_some()));
        target.validate_policy(false).unwrap();
        let planned = target
            .planned_files(&state, DownloadEnv::default())
            .unwrap();
        assert_eq!(planned.len(), 1);
        assert_eq!(
            planned[0].destination,
            state
                .model_root()
                .join("qwen-image-edit-2511")
                .join("Qwen-Image-Edit-2511-Lightning-4steps-V1.0-bf16.safetensors")
        );
        assert_eq!(planned[0].expected_size, 849_608_296);
    }

    fn current_thread_runtime() -> tokio::runtime::Runtime {
        tokio::runtime::Builder::new_current_thread()
            .enable_all()
            .build()
            .unwrap()
    }

    fn multi_thread_runtime() -> tokio::runtime::Runtime {
        tokio::runtime::Builder::new_multi_thread()
            .worker_threads(4)
            .enable_all()
            .build()
            .unwrap()
    }

    fn sha256_hex(bytes: &[u8]) -> String {
        use std::fmt::Write as _;
        let mut digest = Sha256::new();
        digest.update(bytes);
        let mut out = String::with_capacity(64);
        for byte in digest.finalize() {
            write!(&mut out, "{byte:02x}").unwrap();
        }
        out
    }

    fn test_image_model(id: &str, filename: &str, bytes: &[u8], url: String) -> CatalogModel {
        let mut model: CatalogModel = serde_json::from_value(
            serde_json::to_value(
                serde_json::from_str::<CatalogManifest>(include_str!(
                    "../resources/model-catalog.json"
                ))
                .unwrap()
                .models[0]
                    .clone(),
            )
            .unwrap(),
        )
        .unwrap();
        model.model_id = id.into();
        model.name = id.into();
        model.filename = filename.into();
        model.size_bytes = bytes.len() as u64;
        model.sha256 = sha256_hex(bytes);
        model.download_url = url;
        model.automated_download_allowed = true;
        model.terms_acceptance_required = false;
        model.installed = false;
        model.installed_path = None;
        model
    }

    fn test_video_bundle(id: &str, family: &str, files: Vec<ModelFile>) -> CatalogVideoModel {
        let mut model = serde_json::from_str::<CatalogManifest>(include_str!(
            "../resources/model-catalog.json"
        ))
        .unwrap()
        .video_models[0]
            .clone();
        model.model_id = id.into();
        model.name = id.into();
        model.family = family.into();
        model.total_size_bytes = files.iter().map(|f| f.size_bytes).sum();
        model.files = files;
        model.automated_download_allowed = true;
        model.terms_acceptance_required = false;
        model.installed = false;
        model.installed_path = None;
        model
    }

    #[test]
    fn coming_soon_models_refuse_download_with_the_engines_message() {
        let catalog = serde_json::from_str::<CatalogManifest>(include_str!(
            "../resources/model-catalog.json"
        ))
        .unwrap();
        let photo = catalog
            .models
            .iter()
            .find(|m| m.is_coming_soon())
            .unwrap()
            .clone();
        let video = catalog
            .video_models
            .iter()
            .find(|m| m.is_coming_soon())
            .unwrap()
            .clone();
        let photo_err = DownloadTarget::Image(Box::new(photo.clone()))
            .validate_policy(true)
            .unwrap_err()
            .to_string();
        assert_eq!(
            photo_err,
            format!("{} is coming soon and can't be used yet.", photo.name)
        );
        let video_err = DownloadTarget::Video(Box::new(video.clone()))
            .validate_policy(true)
            .unwrap_err()
            .to_string();
        assert_eq!(
            video_err,
            format!("{} is coming soon and can't be used yet.", video.name)
        );
    }

    #[test]
    fn an_old_copy_left_by_an_interrupted_install_is_removed_by_the_next_install() {
        let directory = tempfile::tempdir().unwrap();
        let destination = directory.path().join("model.bin");
        let leftover = directory.path().join("model.bin.replaced");
        std::fs::write(&leftover, b"old").unwrap();
        let partial = directory.path().join("model.bin.part");
        std::fs::write(&partial, b"new").unwrap();
        current_thread_runtime()
            .block_on(install_atomically(&partial, &destination))
            .unwrap();
        assert_eq!(std::fs::read(&destination).unwrap(), b"new");
        assert!(!leftover.exists());
    }

    #[test]
    fn a_silent_server_ends_the_wait_after_the_stall_limit() {
        let cancel = AtomicBool::new(false);
        let started = std::time::Instant::now();
        let outcome = current_thread_runtime().block_on(until_data(
            std::future::pending::<()>(),
            &cancel,
            Duration::from_millis(60),
        ));
        assert!(
            matches!(outcome, Err(AppError::Download(message)) if message.contains("stopped sending"))
        );
        assert!(started.elapsed() < Duration::from_secs(3));
    }

    #[test]
    fn a_cancel_ends_the_wait_for_a_silent_server_within_a_second() {
        let cancel = Arc::new(AtomicBool::new(false));
        let flag = cancel.clone();
        std::thread::spawn(move || {
            std::thread::sleep(Duration::from_millis(20));
            flag.store(true, Ordering::SeqCst);
        });
        let started = std::time::Instant::now();
        let outcome = current_thread_runtime().block_on(until_data(
            std::future::pending::<()>(),
            cancel.as_ref(),
            Duration::from_secs(600),
        ));
        assert!(
            matches!(outcome, Err(AppError::Download(message)) if message == "download cancelled")
        );
        assert!(started.elapsed() < Duration::from_secs(1));
    }

    #[test]
    fn data_that_arrives_in_time_is_returned_unchanged() {
        let cancel = AtomicBool::new(false);
        let outcome = current_thread_runtime().block_on(until_data(
            async {
                tokio::time::sleep(Duration::from_millis(20)).await;
                7
            },
            &cancel,
            Duration::from_secs(5),
        ));
        assert_eq!(outcome.unwrap(), 7);
    }

    #[test]
    fn a_download_gives_up_its_place_on_every_way_out() {
        let directory = tempfile::tempdir().unwrap();
        let state =
            crate::state::AppState::from_paths(crate::paths::AppPaths::under(directory.path()))
                .unwrap();
        let register = |id: &str| {
            state.downloads.lock().unwrap().insert(
                id.into(),
                DownloadEntry {
                    order: 0,
                    status: DownloadPhase::Downloading,
                    progress: 0.0,
                    downloaded_bytes: 0,
                    total_bytes: 10,
                    received_bytes: 0,
                    phase: "downloading",
                    planned_files: Vec::new(),
                    cancellation: Arc::new(AtomicBool::new(false)),
                    cancel_notify: Arc::new(Notify::new()),
                },
            );
        };
        register("finished");
        drop(DownloadSlot::new(&state, "finished"));
        register("panicked");
        let outcome = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
            let _slot = DownloadSlot::new(&state, "panicked");
            panic!("the download task failed");
        }));
        assert!(outcome.is_err());
        assert!(state.downloads.lock().unwrap().is_empty());
    }

    #[test]
    fn a_complete_partial_is_installed_when_sound_and_downloaded_again_when_corrupt() {
        let directory = tempfile::tempdir().unwrap();
        let destination = directory.path().join("model.pth");
        let partial = directory.path().join("model.pth.part");
        let content = b"twelve bytes";
        let sound = sha256_file(&{
            std::fs::write(&partial, content).unwrap();
            partial.clone()
        })
        .unwrap();
        let runtime = tokio::runtime::Builder::new_current_thread()
            .enable_all()
            .build()
            .unwrap();
        let reuse = |sha: &str| {
            runtime.block_on(reuse_complete_partial(
                &partial,
                &destination,
                content.len() as u64,
                sha,
            ))
        };
        // Corrupt (another hash): removed, so the download starts over.
        assert!(!reuse(&"0".repeat(64)).unwrap());
        assert!(!partial.exists() && !destination.exists());
        // Sound: installed without a request.
        std::fs::write(&partial, content).unwrap();
        assert!(reuse(&sound).unwrap());
        assert_eq!(std::fs::read(&destination).unwrap(), content);
        // A shorter partial is left to resume.
        std::fs::write(&partial, b"short").unwrap();
        assert!(!reuse(&sound).unwrap());
        assert!(partial.exists());
    }

    #[test]
    fn interpolation_models_download_as_verified_bundles() {
        let manifest: crate::types::CatalogManifest =
            serde_json::from_str(include_str!("../resources/model-catalog.json")).unwrap();
        let rife = bundle_model(&manifest, "rife_4_26").unwrap();
        assert_eq!(rife.engine_kind, "rife");
        assert!(rife.automated_download_allowed);
        assert!(!rife.terms_acceptance_required);
        for file in &rife.files {
            assert!(
                validate_artifact_metadata(&file.download_url, file.size_bytes, &file.sha256)
                    .is_ok()
            );
        }
        assert!(DownloadTarget::Video(Box::new(rife))
            .validate_policy(false)
            .is_ok());
        assert_eq!(
            bundle_model(&manifest, "seedvr2_3b").unwrap().engine_kind,
            "seedvr2"
        );
        let df3 = bundle_model(&manifest, "deepfilternet3").unwrap();
        assert_eq!(df3.engine_kind, "deepfilternet3");
        assert!(df3.automated_download_allowed);
        assert!(!df3.terms_acceptance_required);
        for file in &df3.files {
            assert!(
                validate_artifact_metadata(&file.download_url, file.size_bytes, &file.sha256)
                    .is_ok()
            );
        }
        assert!(DownloadTarget::Video(Box::new(df3))
            .validate_policy(false)
            .is_ok());
        let dpdf = bundle_model(&manifest, "dpdfnet8_48khz_hr").unwrap();
        assert_eq!(dpdf.engine_kind, "dpdfnet");
        assert!(dpdf.automated_download_allowed);
        assert!(!dpdf.terms_acceptance_required);
        for file in &dpdf.files {
            assert!(
                validate_artifact_metadata(&file.download_url, file.size_bytes, &file.sha256)
                    .is_ok()
            );
        }
        assert!(DownloadTarget::Video(Box::new(dpdf))
            .validate_policy(false)
            .is_ok());
        assert!(bundle_model(&manifest, "span_photo_x4").is_none());
    }

    #[test]
    fn kandinsky_downloads_as_a_verified_bundle_that_shares_its_vae() {
        let manifest: crate::types::CatalogManifest =
            serde_json::from_str(include_str!("../resources/model-catalog.json")).unwrap();
        let q8 = bundle_model(&manifest, "kandinsky_imagesr_2_q8").unwrap();
        let bf16 = bundle_model(&manifest, "kandinsky_imagesr_2_bf16").unwrap();
        let int8 = bundle_model(&manifest, "kandinsky_imagesr_2_int8").unwrap();
        for model in [&q8, &bf16, &int8] {
            assert_eq!(model.engine_kind, "kandinsky_sr");
            assert_eq!(model.family, "kandinsky_imagesr_2");
            assert!(model.automated_download_allowed);
            assert!(!model.terms_acceptance_required);
            for file in &model.files {
                assert!(
                    validate_artifact_metadata(&file.download_url, file.size_bytes, &file.sha256)
                        .is_ok(),
                    "{}",
                    file.filename
                );
            }
            assert!(DownloadTarget::Video(Box::new(model.clone()))
                .validate_policy(false)
                .is_ok());
        }
        assert_eq!(q8.files[1].filename, bf16.files[1].filename);
        assert_eq!(q8.files[1].filename, int8.files[1].filename);
        assert_ne!(q8.files[0].filename, bf16.files[0].filename);
        assert_ne!(q8.files[0].filename, int8.files[0].filename);
    }

    #[test]
    fn steppe_downloads_as_a_verified_bundle_that_shares_its_ayvae() {
        let manifest: crate::types::CatalogManifest =
            serde_json::from_str(include_str!("../resources/model-catalog.json")).unwrap();
        let m20 = bundle_model(&manifest, "steppe_2_1_recursive_20m").unwrap();
        let m100 = bundle_model(&manifest, "steppe_2_1_recursive_100m").unwrap();
        let m500 = bundle_model(&manifest, "steppe_2_1_recursive_500m").unwrap();
        for model in [&m20, &m100, &m500] {
            assert_eq!(model.engine_kind, crate::catalog::STEPPE_ENGINE_KIND);
            assert_eq!(model.family, crate::catalog::STEPPE_FAMILY);
            assert!(model.automated_download_allowed);
            assert!(!model.terms_acceptance_required);
            assert_eq!(model.files.len(), 2);
            assert_eq!(model.files[1].filename, "ayvae_2d.safetensors");
            for file in &model.files {
                assert!(
                    validate_artifact_metadata(&file.download_url, file.size_bytes, &file.sha256)
                        .is_ok(),
                    "{}",
                    file.filename
                );
            }
            assert!(DownloadTarget::Video(Box::new(model.clone()))
                .validate_policy(false)
                .is_ok());
        }
        assert_eq!(m20.files[1].sha256, m100.files[1].sha256);
        assert_eq!(m20.files[1].sha256, m500.files[1].sha256);
        assert_ne!(m20.files[0].filename, m100.files[0].filename);
        assert_ne!(m20.files[0].filename, m500.files[0].filename);
        assert_ne!(m100.files[0].filename, m500.files[0].filename);
    }

    #[test]
    fn declared_cc_by_downloads_are_policy_valid_and_no_weights_have_unresolved_rights() {
        let manifest: crate::types::CatalogManifest =
            serde_json::from_str(include_str!("../resources/model-catalog.json")).unwrap();
        for id in ["realplksr_hfa2k_anime_x4", "realplksr_nomoswebphoto_x4"] {
            let model = manifest.models.iter().find(|m| m.model_id == id).unwrap();
            assert_eq!(model.commercial_use_allowed, Some(true));
            assert_eq!(
                model.license_url,
                "https://creativecommons.org/licenses/by/4.0/"
            );
            assert!(model
                .source_url
                .starts_with("https://huggingface.co/Phips/"));
            assert!(DownloadTarget::Image(Box::new(model.clone()))
                .validate_policy(false)
                .is_ok());
        }
        // No checkpoint with unresolved rights ships in the catalog.
        for model in &manifest.models {
            assert!(
                model.commercial_use_allowed.is_some(),
                "{} has unresolved rights",
                model.model_id
            );
            assert!(!model.model_id.ends_with("_face"), "{}", model.model_id);
        }
    }

    #[test]
    fn rejects_unpinned_or_insecure_downloads() {
        let digest = "a".repeat(64);
        assert!(validate_artifact_metadata("http://example.com/model", 1, &digest).is_err());
        assert!(
            validate_artifact_metadata("https://user:secret@example.com/model", 1, &digest)
                .is_err()
        );
        assert!(validate_artifact_metadata("https://example.com/model", 0, &digest).is_err());
        assert!(validate_artifact_metadata("https://example.com/model", 1, "placeholder").is_err());
        assert!(validate_artifact_metadata("https://example.com/model", 1, &digest).is_ok());
    }

    #[test]
    fn progress_chunks_emit_download_progress_but_no_state_changed() {
        use tauri::Listener;

        let directory = tempfile::tempdir().unwrap();
        let state = AppState::from_paths(crate::paths::AppPaths::under(directory.path())).unwrap();
        let app = tauri::test::mock_app();
        let handle = app.handle().clone();
        let state_changes = Arc::new(AtomicUsize::new(0));
        let progress_events = Arc::new(AtomicUsize::new(0));
        {
            let state_changes = state_changes.clone();
            handle.listen("state-changed", move |_| {
                state_changes.fetch_add(1, Ordering::SeqCst);
            });
            let progress_events = progress_events.clone();
            handle.listen("worker-message", move |event| {
                if event.payload().contains("download-progress") {
                    progress_events.fetch_add(1, Ordering::SeqCst);
                }
            });
        }

        for step in 1..=5 {
            publish_progress(&state, &handle, "model", step * 4 * 1024 * 1024, 100 << 20);
        }

        assert_eq!(progress_events.load(Ordering::SeqCst), 5);
        assert_eq!(state_changes.load(Ordering::SeqCst), 0);
    }

    #[test]
    fn progress_event_includes_phase_and_received_bytes() {
        use tauri::Listener;
        let directory = tempfile::tempdir().unwrap();
        let state = AppState::from_paths(crate::paths::AppPaths::under(directory.path())).unwrap();
        let app = tauri::test::mock_app();
        let events = Arc::new(std::sync::Mutex::new(Vec::new()));
        let captured = events.clone();
        app.handle().listen("worker-message", move |event| {
            captured
                .lock()
                .unwrap()
                .push(serde_json::from_str::<serde_json::Value>(event.payload()).unwrap());
        });
        publish_progress(&state, app.handle(), "model", 10, 20);
        let events = events.lock().unwrap();
        assert_eq!(events[0]["data"]["phase"], "downloading");
        assert_eq!(events[0]["data"]["received_bytes"], 0);
    }

    #[test]
    fn finished_download_status_uses_plain_language() {
        let directory = tempfile::tempdir().unwrap();
        let state = AppState::from_paths(crate::paths::AppPaths::under(directory.path())).unwrap();
        sync_runtime_downloads(&state, Some(&Ok(())));
        assert_eq!(
            state.runtime.lock().unwrap().status_detail,
            "Downloaded and checked."
        );
        sync_runtime_downloads(
            &state,
            Some(&Err(AppError::Download("download cancelled".into()))),
        );
        let runtime = state.runtime.lock().unwrap();
        assert_eq!(runtime.status_title, "Download stopped");
        assert_eq!(
            runtime.status_detail,
            "What was downloaded is kept. The next download continues from there."
        );
    }

    #[test]
    fn failure_reasons_cover_host_errors() {
        for (message, expected) in [
            ("not enough disk space: the download needs about 1 MB free, but only 0 MB is available", "disk_full"),
            ("download checksum mismatch; the untrusted partial file was removed", "damaged"),
            ("download size mismatch: expected 2, received 1", "damaged"),
            ("model server sent more data than expected", "damaged"),
            ("the model folder is unavailable; reconnect the drive, choose another folder, or reset to the default", "folder"),
            ("wait for the model folder move to finish before downloading", "folder"),
            ("download did not complete after four attempts: model server returned HTTP 503 Service Unavailable", "server"),
            ("download did not complete after connection retries: connection ended at 1 of 2 bytes", "connection"),
            ("checksum task failed: error", "other"),
        ] { assert_eq!(failure_reason(&AppError::Download(message.into())), expected, "{message}"); }
    }

    #[derive(Default)]
    struct FakeRetryClock {
        elapsed: std::sync::Mutex<Duration>,
        waits: std::sync::Mutex<Vec<Duration>>,
        on_sleep: Option<Box<dyn Fn() + Send + Sync>>,
    }
    impl RetryClock for FakeRetryClock {
        fn now(&self) -> Duration {
            *self.elapsed.lock().unwrap()
        }
        fn sleep(
            &self,
            duration: Duration,
        ) -> std::pin::Pin<Box<dyn std::future::Future<Output = ()> + Send + '_>> {
            Box::pin(async move {
                if let Some(on_sleep) = &self.on_sleep {
                    on_sleep();
                }
                self.waits.lock().unwrap().push(duration);
                *self.elapsed.lock().unwrap() += duration;
            })
        }
    }

    #[test]
    fn offline_download_reports_connection_wait_before_each_retry_sleep() {
        use tauri::Listener;
        multi_thread_runtime().block_on(async {
            let directory = tempfile::tempdir().unwrap();
            let state = Arc::new(
                AppState::from_paths(crate::paths::AppPaths::under(directory.path())).unwrap(),
            );
            let app = tauri::test::mock_app();
            let events = Arc::new(std::sync::Mutex::new(Vec::<serde_json::Value>::new()));
            let captured = events.clone();
            app.handle().listen("worker-message", move |event| {
                captured
                    .lock()
                    .unwrap()
                    .push(serde_json::from_str(event.payload()).unwrap());
            });
            let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
            let addr = listener.local_addr().unwrap();
            let server = tokio::spawn(async move {
                while let Ok((connection, _)) = listener.accept().await {
                    drop(connection);
                }
            });
            state.catalog.lock().unwrap().models = vec![test_image_model(
                "m",
                "model.bin",
                &[42; 8],
                format!("http://{addr}/model.bin"),
            )];
            let retry_state = state.clone();
            let clock = Box::leak(Box::new(FakeRetryClock {
                on_sleep: Some(Box::new(move || {
                    let events = events.lock().unwrap();
                    let last = events
                        .iter()
                        .rev()
                        .find(|e| e["type"] == "download-progress");
                    assert_eq!(
                        last.map(|e| &e["data"]["phase"]),
                        Some(&json!("waiting_for_connection"))
                    );
                    let runtime = retry_state.runtime.lock().unwrap();
                    assert_eq!(runtime.downloads[0].phase, "waiting_for_connection");
                    assert_eq!(runtime.downloads[0].downloaded_bytes, 0);
                })),
                ..Default::default()
            }));
            let result = download_model_with_env(
                state,
                app.handle().clone(),
                "m".into(),
                false,
                DownloadEnv {
                    allow_local_http: true,
                    available_space_override: Some(10_000_000),
                    retry_clock: Some(clock),
                    progress_interval: None,
                },
            )
            .await;
            assert!(result
                .unwrap_err()
                .to_string()
                .contains("connection retries"));
            assert_eq!(clock.now(), Duration::from_secs(600));
            assert_eq!(
                &clock.waits.lock().unwrap()[..5],
                &[5, 10, 20, 40, 60].map(Duration::from_secs)
            );
            server.abort();
        });
    }

    #[test]
    fn dropped_connections_resume_and_eventually_give_up_with_kept_bytes() {
        use tauri::Listener;
        multi_thread_runtime().block_on(async {
            for recover in [true, false] {
                let directory = tempfile::tempdir().unwrap();
                let state = Arc::new(
                    AppState::from_paths(crate::paths::AppPaths::under(directory.path())).unwrap(),
                );
                let app = tauri::test::mock_app();
                let events = Arc::new(std::sync::Mutex::new(Vec::<serde_json::Value>::new()));
                let captured = events.clone();
                app.handle().listen("worker-message", move |event| {
                    captured
                        .lock()
                        .unwrap()
                        .push(serde_json::from_str(event.payload()).unwrap())
                });
                let payload = vec![42_u8; 2 * 1024 * 1024];
                let hits = Arc::new(AtomicUsize::new(0));
                let ranges = Arc::new(std::sync::Mutex::new(Vec::<String>::new()));
                let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
                let addr = listener.local_addr().unwrap();
                let body = payload.clone();
                let counts = hits.clone();
                let recorded = ranges.clone();
                let router = Router::new().route(
                    "/model.bin",
                    get(move |headers: axum::http::HeaderMap| {
                        let body = body.clone();
                        let counts = counts.clone();
                        let recorded = recorded.clone();
                        async move {
                            let hit = counts.fetch_add(1, Ordering::SeqCst);
                            let range = headers
                                .get(http_header::RANGE)
                                .and_then(|v| v.to_str().ok())
                                .unwrap_or("")
                                .to_owned();
                            recorded.lock().unwrap().push(range.clone());
                            if recover && hit >= 1 {
                                assert_eq!(range, "bytes=1048576-");
                                Response::builder()
                                    .status(AxumStatus::PARTIAL_CONTENT)
                                    .header(
                                        http_header::CONTENT_RANGE,
                                        "bytes 1048576-2097151/2097152",
                                    )
                                    .header(http_header::CONTENT_LENGTH, 1048576)
                                    .body(Body::from(body[1048576..].to_vec()))
                                    .unwrap()
                            } else {
                                let bytes = if range.is_empty() {
                                    body[..1048576].to_vec()
                                } else {
                                    Vec::new()
                                };
                                let flush_wait = if range.is_empty() {
                                    Some(Duration::from_millis(10))
                                } else {
                                    None
                                };
                                let stream = futures_util::stream::once(async move {
                                    Ok::<_, std::io::Error>(bytes)
                                })
                                .chain(
                                    futures_util::stream::once(async move {
                                        if let Some(wait) = flush_wait {
                                            tokio::time::sleep(wait).await;
                                        }
                                        Err::<Vec<u8>, _>(std::io::Error::other(
                                            "connection dropped",
                                        ))
                                    }),
                                );
                                Response::builder()
                                    .status(if range.is_empty() {
                                        AxumStatus::OK
                                    } else {
                                        AxumStatus::PARTIAL_CONTENT
                                    })
                                    .header(
                                        http_header::CONTENT_RANGE,
                                        "bytes 1048576-2097151/2097152",
                                    )
                                    .header(
                                        http_header::CONTENT_LENGTH,
                                        if range.is_empty() { 2097152 } else { 1048576 },
                                    )
                                    .body(Body::from_stream(stream))
                                    .unwrap()
                            }
                        }
                    }),
                );
                let server = tokio::spawn(async move {
                    axum::serve(listener, router).await.unwrap();
                });
                state.catalog.lock().unwrap().models = vec![test_image_model(
                    "m",
                    "model.bin",
                    &payload,
                    format!("http://{addr}/model.bin"),
                )];
                let clock = Box::leak(Box::new(FakeRetryClock::default()));
                let env = DownloadEnv {
                    allow_local_http: true,
                    available_space_override: Some(10_000_000),
                    retry_clock: Some(clock),
                    progress_interval: None,
                };
                let result = download_model_with_env(
                    state.clone(),
                    app.handle().clone(),
                    "m".into(),
                    false,
                    env,
                )
                .await;
                let events = events.lock().unwrap();
                if recover {
                    result.unwrap();
                    assert_eq!(
                        std::fs::read(state.model_root().join("model.bin")).unwrap(),
                        payload
                    );
                    assert_eq!(ranges.lock().unwrap()[1], "bytes=1048576-");
                    let progress: Vec<_> = events
                        .iter()
                        .filter(|e| e["type"] == "download-progress")
                        .collect();
                    let waiting = progress
                        .iter()
                        .position(|e| e["data"]["phase"] == "waiting_for_connection")
                        .unwrap();
                    assert_eq!(progress[waiting]["data"]["downloaded_bytes"], 1048576);
                    assert_eq!(progress[waiting + 1]["data"]["phase"], "downloading");
                    assert!(
                        progress[waiting + 1]["data"]["received_bytes"]
                            .as_u64()
                            .unwrap()
                            > 1048576
                    );
                    assert!(progress.iter().any(|e| e["data"]["phase"] == "verifying"));
                    assert_eq!(progress.last().unwrap()["data"]["received_bytes"], 2097152);
                } else {
                    assert!(result.is_err());
                    let failed = events
                        .iter()
                        .find(|e| e["type"] == "download-failed")
                        .unwrap();
                    assert_eq!(failed["data"]["reason"], "connection");
                    assert_eq!(failed["data"]["downloaded_bytes"], 1048576);
                    assert_eq!(failed["data"]["total_bytes"], 2097152);
                    assert_eq!(clock.now(), Duration::from_secs(600));
                    assert_eq!(
                        &clock.waits.lock().unwrap()[..5],
                        &[5, 10, 20, 40, 60].map(Duration::from_secs)
                    );
                }
                server.abort();
            }
        });
    }

    /// A server file shorter than the catalog size: the full GET ends early, the resume gets
    /// 416, the part is removed and the download starts once more from byte 0. The second 416
    /// fails with a size error instead of downloading the short file every ~10 s forever.
    #[test]
    fn a_server_file_shorter_than_the_catalog_restarts_once_then_fails_as_damaged() {
        use tauri::Listener;
        multi_thread_runtime().block_on(async {
            let directory = tempfile::tempdir().unwrap();
            let state = Arc::new(
                AppState::from_paths(crate::paths::AppPaths::under(directory.path())).unwrap(),
            );
            let app = tauri::test::mock_app();
            let events = Arc::new(std::sync::Mutex::new(Vec::<serde_json::Value>::new()));
            let captured = events.clone();
            app.handle().listen("worker-message", move |event| {
                captured
                    .lock()
                    .unwrap()
                    .push(serde_json::from_str(event.payload()).unwrap())
            });
            let payload = vec![42_u8; 2 * 1024 * 1024];
            let short = payload[..1024 * 1024].to_vec();
            let ranges = Arc::new(std::sync::Mutex::new(Vec::<String>::new()));
            let recorded = ranges.clone();
            let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
            let addr = listener.local_addr().unwrap();
            let router = Router::new().route(
                "/model.bin",
                get(move |headers: axum::http::HeaderMap| {
                    let short = short.clone();
                    let recorded = recorded.clone();
                    async move {
                        let range = headers
                            .get(http_header::RANGE)
                            .and_then(|v| v.to_str().ok())
                            .unwrap_or("")
                            .to_owned();
                        recorded.lock().unwrap().push(range.clone());
                        if range.is_empty() {
                            Response::builder()
                                .status(AxumStatus::OK)
                                .header(http_header::CONTENT_LENGTH, short.len())
                                .body(Body::from(short))
                                .unwrap()
                        } else {
                            Response::builder()
                                .status(AxumStatus::RANGE_NOT_SATISFIABLE)
                                .header(http_header::CONTENT_RANGE, "bytes */1048576")
                                .body(Body::empty())
                                .unwrap()
                        }
                    }
                }),
            );
            let server = tokio::spawn(async move {
                axum::serve(listener, router).await.unwrap();
            });
            state.catalog.lock().unwrap().models = vec![test_image_model(
                "m",
                "model.bin",
                &payload,
                format!("http://{addr}/model.bin"),
            )];
            let clock = Box::leak(Box::new(FakeRetryClock::default()));
            let result = download_model_with_env(
                state.clone(),
                app.handle().clone(),
                "m".into(),
                false,
                DownloadEnv {
                    allow_local_http: true,
                    available_space_override: Some(10_000_000),
                    retry_clock: Some(clock),
                    progress_interval: None,
                },
            )
            .await;
            let error = result.unwrap_err().to_string();
            assert!(error.contains("download size mismatch"), "{error}");
            assert_eq!(
                *ranges.lock().unwrap(),
                ["", "bytes=1048576-", "", "bytes=1048576-"]
            );
            let events = events.lock().unwrap();
            let failed = events
                .iter()
                .find(|e| e["type"] == "download-failed")
                .unwrap();
            assert_eq!(failed["data"]["reason"], "damaged");
            assert_eq!(failed["data"]["downloaded_bytes"], 0);
            assert!(!state.model_root().join("model.bin").exists());
            server.abort();
        });
    }

    #[test]
    fn slow_download_publishes_each_second_and_verifies_in_order() {
        use tauri::Listener;
        multi_thread_runtime().block_on(async {
            let directory = tempfile::tempdir().unwrap();
            let state = Arc::new(
                AppState::from_paths(crate::paths::AppPaths::under(directory.path())).unwrap(),
            );
            let app = tauri::test::mock_app();
            let events = Arc::new(std::sync::Mutex::new(Vec::<(
                std::time::Instant,
                serde_json::Value,
            )>::new()));
            let captured = events.clone();
            app.handle().listen("worker-message", move |event| {
                captured.lock().unwrap().push((
                    std::time::Instant::now(),
                    serde_json::from_str(event.payload()).unwrap(),
                ))
            });
            let changes = Arc::new(AtomicUsize::new(0));
            let observed = changes.clone();
            app.handle().listen("state-changed", move |_| {
                observed.fetch_add(1, Ordering::SeqCst);
            });
            let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
            let addr = listener.local_addr().unwrap();
            let router = Router::new().route(
                "/slow",
                get(|| async {
                    let stream = futures_util::stream::unfold(0, |i| async move {
                        if i == 10 {
                            None
                        } else {
                            tokio::time::sleep(Duration::from_millis(25)).await;
                            Some((Ok::<_, std::io::Error>(vec![7_u8; 65536]), i + 1))
                        }
                    });
                    Response::builder()
                        .header(http_header::CONTENT_LENGTH, 10 * 65536)
                        .body(Body::from_stream(stream))
                        .unwrap()
                }),
            );
            let server = tokio::spawn(async move {
                axum::serve(listener, router).await.unwrap();
            });
            state.catalog.lock().unwrap().models = vec![test_image_model(
                "slow",
                "slow.bin",
                &vec![7_u8; 10 * 65536],
                format!("http://{addr}/slow"),
            )];
            let env = DownloadEnv {
                allow_local_http: true,
                available_space_override: Some(10_000_000),
                retry_clock: None,
                progress_interval: Some(Duration::from_millis(75)),
            };
            download_model_with_env(state, app.handle().clone(), "slow".into(), false, env)
                .await
                .unwrap();
            let events = events.lock().unwrap();
            let started = events
                .iter()
                .position(|(_, e)| e["type"] == "download-started")
                .unwrap();
            let completed = events
                .iter()
                .position(|(_, e)| e["type"] == "download-completed")
                .unwrap();
            let downloading: Vec<_> = events
                .iter()
                .enumerate()
                .filter(|(_, (_, e))| {
                    e["type"] == "download-progress" && e["data"]["phase"] == "downloading"
                })
                .collect();
            let verifying = events
                .iter()
                .position(|(_, e)| {
                    e["type"] == "download-progress" && e["data"]["phase"] == "verifying"
                })
                .unwrap();
            assert!(downloading.len() >= 3);
            assert!(
                started < downloading[0].0 && downloading[0].0 < verifying && verifying < completed
            );
            // The cadence is the gap between progress events while bytes arrive. The last
            // `downloading` event comes after the checksum (fsync + a debug-build SHA-256 sit
            // between it and the previous one), so it is not part of the once-per-second claim.
            let during_download: Vec<_> = downloading
                .iter()
                .filter(|(index, _)| *index < verifying)
                .map(|(_, (at, _))| *at)
                .collect();
            assert!(during_download.len() >= 3);
            assert!(during_download
                .windows(2)
                .all(|pair| pair[1].duration_since(pair[0]) <= Duration::from_millis(500)));
            assert_eq!(changes.load(Ordering::SeqCst), 3);
            server.abort();
        });
    }

    #[test]
    fn resume_counts_only_new_network_bytes_and_checksum_failure_reports_zero() {
        use tauri::Listener;
        multi_thread_runtime().block_on(async {
            for damaged in [false, true] {
                let directory = tempfile::tempdir().unwrap();
                let state = Arc::new(
                    AppState::from_paths(crate::paths::AppPaths::under(directory.path())).unwrap(),
                );
                let app = tauri::test::mock_app();
                let events = Arc::new(std::sync::Mutex::new(Vec::<serde_json::Value>::new()));
                let captured = events.clone();
                app.handle().listen("worker-message", move |event| {
                    captured
                        .lock()
                        .unwrap()
                        .push(serde_json::from_str(event.payload()).unwrap())
                });
                let payload = vec![3_u8; 3 * 1024 * 1024];
                let sent = if damaged {
                    vec![4_u8; payload.len()]
                } else {
                    payload.clone()
                };
                let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
                let addr = listener.local_addr().unwrap();
                let router = Router::new().route(
                    "/file",
                    get(move |headers: axum::http::HeaderMap| {
                        let sent = sent.clone();
                        async move {
                            let offset = if headers.contains_key(http_header::RANGE) {
                                1048576
                            } else {
                                0
                            };
                            let mut response = Response::builder().status(if offset > 0 {
                                AxumStatus::PARTIAL_CONTENT
                            } else {
                                AxumStatus::OK
                            });
                            if offset > 0 {
                                response = response.header(
                                    http_header::CONTENT_RANGE,
                                    "bytes 1048576-3145727/3145728",
                                );
                            }
                            response.body(Body::from(sent[offset..].to_vec())).unwrap()
                        }
                    }),
                );
                let server = tokio::spawn(async move {
                    axum::serve(listener, router).await.unwrap();
                });
                state.catalog.lock().unwrap().models = vec![test_image_model(
                    "m",
                    "m.bin",
                    &payload,
                    format!("http://{addr}/file"),
                )];
                if !damaged {
                    std::fs::create_dir_all(state.model_root()).unwrap();
                    std::fs::write(state.model_root().join("m.bin.part"), &payload[..1048576])
                        .unwrap();
                }
                let env = DownloadEnv {
                    allow_local_http: true,
                    available_space_override: Some(10_000_000),
                    retry_clock: None,
                    progress_interval: None,
                };
                let result =
                    download_model_with_env(state, app.handle().clone(), "m".into(), false, env)
                        .await;
                let events = events.lock().unwrap();
                if damaged {
                    assert!(result.is_err());
                    let event = events
                        .iter()
                        .find(|e| e["type"] == "download-failed")
                        .unwrap();
                    assert_eq!(event["data"]["reason"], "damaged");
                    assert_eq!(event["data"]["downloaded_bytes"], 0);
                } else {
                    result.unwrap();
                    let event = events
                        .iter()
                        .rev()
                        .find(|e| e["type"] == "download-progress")
                        .unwrap();
                    assert_eq!(event["data"]["downloaded_bytes"], 3145728);
                    assert_eq!(event["data"]["received_bytes"], 2097152);
                }
                server.abort();
            }
        });
    }

    #[test]
    fn installed_bundle_file_is_verified_before_network_data() {
        use tauri::Listener;
        multi_thread_runtime().block_on(async {
            let directory = tempfile::tempdir().unwrap();
            let state = Arc::new(
                AppState::from_paths(crate::paths::AppPaths::under(directory.path())).unwrap(),
            );
            let app = tauri::test::mock_app();
            let events = Arc::new(std::sync::Mutex::new(Vec::<serde_json::Value>::new()));
            let captured = events.clone();
            app.handle().listen("worker-message", move |event| {
                captured
                    .lock()
                    .unwrap()
                    .push(serde_json::from_str(event.payload()).unwrap())
            });
            let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
            let addr = listener.local_addr().unwrap();
            let router = Router::new().route("/file", get(|| async { Body::from("second") }));
            let server = tokio::spawn(async move {
                axum::serve(listener, router).await.unwrap();
            });
            let make_file = |name: &str, bytes: &[u8]| ModelFile {
                role: name.into(),
                filename: name.into(),
                size_bytes: bytes.len() as u64,
                sha256: sha256_hex(bytes),
                download_url: format!("http://{addr}/file"),
            };
            state.catalog.lock().unwrap().video_models = vec![test_video_bundle(
                "bundle",
                "family",
                vec![
                    make_file("first.bin", b"first"),
                    make_file("second.bin", b"second"),
                ],
            )];
            let folder = state.model_root().join("family");
            std::fs::create_dir_all(&folder).unwrap();
            std::fs::write(folder.join("first.bin"), b"first").unwrap();
            let env = DownloadEnv {
                allow_local_http: true,
                available_space_override: Some(10_000_000),
                retry_clock: None,
                progress_interval: None,
            };
            download_model_with_env(state, app.handle().clone(), "bundle".into(), false, env)
                .await
                .unwrap();
            let events = events.lock().unwrap();
            let progress: Vec<_> = events
                .iter()
                .filter(|e| e["type"] == "download-progress")
                .collect();
            assert_eq!(progress[0]["data"]["phase"], "verifying");
            assert_eq!(progress[0]["data"]["received_bytes"], 0);
            assert!(progress
                .iter()
                .any(|e| e["data"]["downloaded_bytes"] == 5 && e["data"]["received_bytes"] == 0));
            server.abort();
        });
    }

    #[test]
    fn validates_the_complete_resume_range() {
        assert!(valid_content_range("bytes 10-99/100", 10, 100));
        assert!(!valid_content_range("bytes 9-99/100", 10, 100));
        assert!(!valid_content_range("bytes 10-99/101", 10, 100));
        assert!(!valid_content_range("bytes 10-100/100", 10, 100));
        assert!(!valid_content_range("items 10-99/100", 10, 100));
    }

    #[test]
    fn runs_up_to_three_downloads_at_once_and_queues_the_fourth() {
        multi_thread_runtime().block_on(async {
            let directory = tempfile::tempdir().unwrap();
            let state = Arc::new(
                AppState::from_paths(crate::paths::AppPaths::under(directory.path())).unwrap(),
            );
            let app = tauri::test::mock_app();
            let handle = app.handle().clone();

            let active_now = Arc::new(AtomicUsize::new(0));
            let peak_active = Arc::new(AtomicUsize::new(0));
            let first_three_gate = Arc::new(Notify::new());
            let release_gate = Arc::new(AtomicBool::new(false));
            let payloads: HashMap<String, Vec<u8>> = (1..=4)
                .map(|i| {
                    (
                        format!("m{i}.bin"),
                        format!("payload-{i}-data").into_bytes(),
                    )
                })
                .collect();

            #[derive(Clone)]
            struct ServerState {
                payloads: HashMap<String, Vec<u8>>,
                active_now: Arc<AtomicUsize>,
                peak_active: Arc<AtomicUsize>,
                first_three_gate: Arc<Notify>,
                release_gate: Arc<AtomicBool>,
            }

            let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
            let addr = listener.local_addr().unwrap();
            let router = Router::new()
                .route(
                    "/{name}",
                    get(
                        |AxumPath(name): AxumPath<String>,
                         AxumState(srv): AxumState<ServerState>| async move {
                            let now = srv.active_now.fetch_add(1, Ordering::SeqCst) + 1;
                            srv.peak_active.fetch_max(now, Ordering::SeqCst);
                            if now == 3 {
                                srv.first_three_gate.notify_waiters();
                            }
                            while !srv.release_gate.load(Ordering::SeqCst) {
                                tokio::time::sleep(Duration::from_millis(10)).await;
                            }
                            srv.active_now.fetch_sub(1, Ordering::SeqCst);
                            let body = srv.payloads.get(&name).cloned().unwrap();
                            Response::builder()
                                .status(AxumStatus::OK)
                                .header(http_header::CONTENT_LENGTH, body.len())
                                .body(Body::from(body))
                                .unwrap()
                        },
                    ),
                )
                .with_state(ServerState {
                    payloads: payloads.clone(),
                    active_now: active_now.clone(),
                    peak_active: peak_active.clone(),
                    first_three_gate: first_three_gate.clone(),
                    release_gate: release_gate.clone(),
                });
            let server = tokio::spawn(async move {
                axum::serve(listener, router).await.unwrap();
            });

            {
                let mut catalog = state.catalog.lock().unwrap();
                catalog.models = (1..=4)
                    .map(|i| {
                        let name = format!("m{i}.bin");
                        test_image_model(
                            &format!("m{i}"),
                            &name,
                            &payloads[&name],
                            format!("http://{addr}/{name}"),
                        )
                    })
                    .collect();
            }

            let env = DownloadEnv {
                allow_local_http: true,
                available_space_override: Some(10_000_000),
                retry_clock: None,
                progress_interval: None,
            };
            let mut tasks = Vec::new();
            for i in 1..=3 {
                let s = state.clone();
                let h = handle.clone();
                tasks.push(tokio::spawn(async move {
                    download_model_with_env(s, h, format!("m{i}"), false, env).await
                }));
            }

            tokio::time::timeout(Duration::from_secs(5), async {
                while active_now.load(Ordering::SeqCst) < 3 {
                    tokio::time::sleep(Duration::from_millis(10)).await;
                }
            })
            .await
            .unwrap();

            let s4 = state.clone();
            let h4 = handle.clone();
            let t4 = tokio::spawn(async move {
                download_model_with_env(s4, h4, "m4".into(), false, env).await
            });

            tokio::time::timeout(Duration::from_secs(5), async {
                loop {
                    let downloads = state.runtime.lock().unwrap().downloads.clone();
                    if downloads.len() == 4 {
                        assert_eq!(
                            downloads
                                .iter()
                                .filter(|d| d.status == "downloading")
                                .count(),
                            3
                        );
                        assert_eq!(downloads.iter().filter(|d| d.status == "queued").count(), 1);
                        assert_eq!(downloads[3].model_id, "m4");
                        break;
                    }
                    tokio::time::sleep(Duration::from_millis(10)).await;
                }
            })
            .await
            .unwrap();

            assert_eq!(active_now.load(Ordering::SeqCst), 3);

            // A 5th download can also be cancelled while still queued without touching the active 3.
            {
                let mut catalog = state.catalog.lock().unwrap();
                catalog.models.push(test_image_model(
                    "m5",
                    "m5.bin",
                    b"m5",
                    format!("http://{addr}/m1.bin"),
                ));
            }
            let t5 = tokio::spawn(download_model_with_env(
                state.clone(),
                handle.clone(),
                "m5".into(),
                false,
                env,
            ));
            tokio::time::timeout(Duration::from_secs(5), async {
                loop {
                    if state.downloads.lock().unwrap().contains_key("m5") {
                        break;
                    }
                    tokio::time::sleep(Duration::from_millis(10)).await;
                }
            })
            .await
            .unwrap();
            cancel_download(&state, "m5").unwrap();
            assert!(is_cancelled_error(&t5.await.unwrap()));
            assert_eq!(active_now.load(Ordering::SeqCst), 3);

            release_gate.store(true, Ordering::SeqCst);
            for task in tasks {
                task.await.unwrap().unwrap();
            }
            t4.await.unwrap().unwrap();

            assert_eq!(peak_active.load(Ordering::SeqCst), 3);
            assert!(state.downloads.lock().unwrap().is_empty());
            assert!(state.runtime.lock().unwrap().downloads.is_empty());
            for i in 1..=4 {
                assert_eq!(
                    std::fs::read(state.paths.model_root.join(format!("m{i}.bin"))).unwrap(),
                    payloads[&format!("m{i}.bin")]
                );
            }
            server.abort();
        });
    }

    #[test]
    fn cancelling_one_download_keeps_others_running_and_leaves_partial_uninstalled() {
        multi_thread_runtime().block_on(async {
            let directory = tempfile::tempdir().unwrap();
            let state = Arc::new(
                AppState::from_paths(crate::paths::AppPaths::under(directory.path())).unwrap(),
            );
            let app = tauri::test::mock_app();
            let handle = app.handle().clone();

            let payloads: HashMap<String, Vec<u8>> = [
                ("keep1.bin".into(), vec![b'a'; 128]),
                ("drop.bin".into(), vec![b'b'; 128]),
                ("keep2.bin".into(), vec![b'c'; 128]),
            ]
            .into_iter()
            .collect();
            let drop_started = Arc::new(Notify::new());
            let release_keeps = Arc::new(AtomicBool::new(false));

            #[derive(Clone)]
            struct ServerState {
                payloads: HashMap<String, Vec<u8>>,
                drop_started: Arc<Notify>,
                release_keeps: Arc<AtomicBool>,
            }

            let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
            let addr = listener.local_addr().unwrap();
            let router = Router::new()
                .route(
                    "/{name}",
                    get(
                        |AxumPath(name): AxumPath<String>,
                         AxumState(srv): AxumState<ServerState>| async move {
                            let data = srv.payloads.get(&name).cloned().unwrap();
                            if name == "drop.bin" {
                                srv.drop_started.notify_waiters();
                                let stream = futures_util::stream::unfold(0usize, move |step| {
                                    let chunk = data[..16].to_vec();
                                    async move {
                                        if step == 0 {
                                            Some((Ok::<_, std::io::Error>(bytes_chunk(chunk)), 1))
                                        } else {
                                            tokio::time::sleep(Duration::from_secs(30)).await;
                                            None
                                        }
                                    }
                                });
                                return Response::builder()
                                    .status(AxumStatus::OK)
                                    .header(http_header::CONTENT_LENGTH, 128)
                                    .body(Body::from_stream(stream))
                                    .unwrap();
                            }
                            while !srv.release_keeps.load(Ordering::SeqCst) {
                                tokio::time::sleep(Duration::from_millis(10)).await;
                            }
                            Response::builder()
                                .status(AxumStatus::OK)
                                .header(http_header::CONTENT_LENGTH, data.len())
                                .body(Body::from(data))
                                .unwrap()
                        },
                    ),
                )
                .with_state(ServerState {
                    payloads: payloads.clone(),
                    drop_started: drop_started.clone(),
                    release_keeps: release_keeps.clone(),
                });
            let server = tokio::spawn(async move {
                axum::serve(listener, router).await.unwrap();
            });

            {
                let mut catalog = state.catalog.lock().unwrap();
                catalog.models = vec![
                    test_image_model(
                        "keep1",
                        "keep1.bin",
                        &payloads["keep1.bin"],
                        format!("http://{addr}/keep1.bin"),
                    ),
                    test_image_model(
                        "drop",
                        "drop.bin",
                        &payloads["drop.bin"],
                        format!("http://{addr}/drop.bin"),
                    ),
                    test_image_model(
                        "keep2",
                        "keep2.bin",
                        &payloads["keep2.bin"],
                        format!("http://{addr}/keep2.bin"),
                    ),
                ];
            }

            let env = DownloadEnv {
                allow_local_http: true,
                available_space_override: Some(10_000_000),
                retry_clock: None,
                progress_interval: None,
            };
            let t_keep1 = tokio::spawn(download_model_with_env(
                state.clone(),
                handle.clone(),
                "keep1".into(),
                false,
                env,
            ));
            let t_drop = tokio::spawn(download_model_with_env(
                state.clone(),
                handle.clone(),
                "drop".into(),
                false,
                env,
            ));
            let t_keep2 = tokio::spawn(download_model_with_env(
                state.clone(),
                handle.clone(),
                "keep2".into(),
                false,
                env,
            ));

            tokio::time::timeout(Duration::from_secs(5), drop_started.notified())
                .await
                .unwrap();
            tokio::time::sleep(Duration::from_millis(50)).await;
            cancel_download(&state, "drop").unwrap();

            let drop_outcome = t_drop.await.unwrap();
            assert!(is_cancelled_error(&drop_outcome));
            assert!(!state.paths.model_root.join("drop.bin").exists());
            assert!(state.paths.model_root.join("drop.bin.part").exists());

            // Other downloads are still running and complete normally.
            assert_eq!(state.downloads.lock().unwrap().len(), 2);
            release_keeps.store(true, Ordering::SeqCst);
            t_keep1.await.unwrap().unwrap();
            t_keep2.await.unwrap().unwrap();
            assert!(state.paths.model_root.join("keep1.bin").is_file());
            assert!(state.paths.model_root.join("keep2.bin").is_file());
            server.abort();
        });
    }

    #[test]
    fn disk_space_is_checked_for_the_sum_of_running_downloads() {
        multi_thread_runtime().block_on(async {
            let directory = tempfile::tempdir().unwrap();
            let state = Arc::new(
                AppState::from_paths(crate::paths::AppPaths::under(directory.path())).unwrap(),
            );
            let app = tauri::test::mock_app();
            let handle = app.handle().clone();

            let data_a = vec![b'x'; 1000];
            let data_b = vec![b'y'; 1000];
            let a_started = Arc::new(Notify::new());
            let release_a = Arc::new(AtomicBool::new(false));

            #[derive(Clone)]
            struct ServerState {
                data_a: Vec<u8>,
                a_started: Arc<Notify>,
                release_a: Arc<AtomicBool>,
            }

            let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
            let addr = listener.local_addr().unwrap();
            let router = Router::new()
                .route(
                    "/a.bin",
                    get(|AxumState(srv): AxumState<ServerState>| async move {
                        srv.a_started.notify_waiters();
                        while !srv.release_a.load(Ordering::SeqCst) {
                            tokio::time::sleep(Duration::from_millis(10)).await;
                        }
                        Response::builder()
                            .status(AxumStatus::OK)
                            .header(http_header::CONTENT_LENGTH, srv.data_a.len())
                            .body(Body::from(srv.data_a))
                            .unwrap()
                    }),
                )
                .with_state(ServerState {
                    data_a: data_a.clone(),
                    a_started: a_started.clone(),
                    release_a: release_a.clone(),
                });
            let server = tokio::spawn(async move {
                axum::serve(listener, router).await.unwrap();
            });

            {
                let mut catalog = state.catalog.lock().unwrap();
                catalog.models = vec![
                    test_image_model("a", "a.bin", &data_a, format!("http://{addr}/a.bin")),
                    test_image_model("b", "b.bin", &data_b, format!("http://{addr}/b.bin")),
                ];
            }

            // Enough for one 1000-byte download (needs 1150), NOT enough for two (needs 2300).
            let env = DownloadEnv {
                allow_local_http: true,
                available_space_override: Some(1500),
                retry_clock: None,
                progress_interval: None,
            };
            let t_a = tokio::spawn(download_model_with_env(
                state.clone(),
                handle.clone(),
                "a".into(),
                false,
                env,
            ));

            tokio::time::timeout(Duration::from_secs(5), a_started.notified())
                .await
                .unwrap();

            let err_b =
                download_model_with_env(state.clone(), handle.clone(), "b".into(), false, env)
                    .await
                    .unwrap_err();
            assert!(
                err_b.to_string().contains("not enough disk space"),
                "unexpected error: {err_b}"
            );

            release_a.store(true, Ordering::SeqCst);
            t_a.await.unwrap().unwrap();
            assert!(state.paths.model_root.join("a.bin").is_file());
            assert!(!state.paths.model_root.join("b.bin").exists());
            server.abort();
        });
    }

    #[test]
    fn disk_space_sum_deduplicates_shared_bundle_components() {
        let directory = tempfile::tempdir().unwrap();
        let family_dir = directory.path().join("family");
        let shared = PlannedFile {
            destination: family_dir.join("shared.safetensors"),
            linkable: false,
            partial: family_dir.join("shared.safetensors.part"),
            expected_size: 800,
        };
        let unique_a = PlannedFile {
            destination: family_dir.join("a.safetensors"),
            partial: family_dir.join("a.safetensors.part"),
            expected_size: 400,
            linkable: false,
        };
        let unique_b = PlannedFile {
            destination: family_dir.join("b.safetensors"),
            partial: family_dir.join("b.safetensors.part"),
            expected_size: 400,
            linkable: false,
        };
        let mut downloads = HashMap::new();
        downloads.insert(
            "bundle_a".into(),
            DownloadEntry {
                order: 0,
                status: DownloadPhase::Downloading,
                progress: 0.0,
                downloaded_bytes: 0,
                total_bytes: 1200,
                received_bytes: 0,
                phase: "downloading",
                planned_files: vec![shared.clone(), unique_a],
                cancellation: Arc::new(AtomicBool::new(false)),
                cancel_notify: Arc::new(Notify::new()),
            },
        );
        // Unique files across bundle_a + bundle_b total 800 + 400 + 400 = 1600 bytes (1840 with 15% margin).
        // Without deduplicating `shared`, the sum would be 2400 (2760 needed) and fail against 1900.
        let env = DownloadEnv {
            allow_local_http: true,
            available_space_override: Some(1900),
            retry_clock: None,
            progress_interval: None,
        };
        assert!(check_summed_disk_space_locked(
            &downloads,
            &[shared.clone(), unique_b.clone()],
            directory.path(),
            env,
        )
        .is_ok());

        let too_tight = DownloadEnv {
            allow_local_http: true,
            available_space_override: Some(1800),
            retry_clock: None,
            progress_interval: None,
        };
        assert!(check_summed_disk_space_locked(
            &downloads,
            &[shared, unique_b],
            directory.path(),
            too_tight
        )
        .is_err());
    }

    #[test]
    fn a_link_that_fell_back_to_a_download_counts_its_bytes() {
        let directory = tempfile::tempdir().unwrap();
        let linked = PlannedFile {
            destination: directory.path().join("shared.safetensors"),
            partial: directory.path().join("shared.safetensors.part"),
            expected_size: 1000,
            linkable: true,
        };
        let fallback = PlannedFile {
            linkable: false,
            ..linked.clone()
        };
        let mut downloads = HashMap::new();
        downloads.insert(
            "bundle".into(),
            DownloadEntry {
                order: 0,
                status: DownloadPhase::Downloading,
                progress: 0.0,
                downloaded_bytes: 0,
                total_bytes: 1000,
                received_bytes: 0,
                phase: "downloading",
                planned_files: vec![linked.clone()],
                cancellation: Arc::new(AtomicBool::new(false)),
                cancel_notify: Arc::new(Notify::new()),
            },
        );
        let env = |space| DownloadEnv {
            allow_local_http: true,
            available_space_override: Some(space),
            retry_clock: None,
            progress_interval: None,
        };
        // 1000 bytes to download need 1150 with the margin: 500 free is refused up front.
        assert!(check_summed_disk_space_locked(
            &downloads,
            std::slice::from_ref(&fallback),
            directory.path(),
            env(500)
        )
        .is_err());
        assert!(check_summed_disk_space_locked(
            &downloads,
            &[fallback],
            directory.path(),
            env(1200)
        )
        .is_ok());
        // A plan that still links needs no room.
        assert!(
            check_summed_disk_space_locked(&downloads, &[linked], directory.path(), env(0)).is_ok()
        );
    }

    #[test]
    fn a_file_over_4_gb_is_refused_on_a_fat32_drive_before_the_download_starts() {
        let directory = tempfile::tempdir().unwrap();
        let file = |size: u64| PlannedFile {
            destination: directory.path().join("edit.gguf"),
            partial: directory.path().join("edit.gguf.part"),
            expected_size: size,
            linkable: false,
        };
        let env = DownloadEnv {
            allow_local_http: true,
            available_space_override: Some(u64::MAX / 2),
            retry_clock: None,
            progress_interval: None,
        };
        let check = |size: u64| {
            check_summed_disk_space_locked(&HashMap::new(), &[file(size)], directory.path(), env)
        };
        crate::disk_room::set_test_fat(true);
        let refused = check(12_000_000_000).unwrap_err().to_string();
        let small = check(crate::disk_room::FAT32_FILE_LIMIT);
        crate::disk_room::set_test_fat(false);
        assert!(
            refused.contains(
                "This drive is formatted as FAT32 and cannot hold a file over 4 GB. Format it \
                 as exFAT, or choose a model folder on another drive under Settings › Storage."
            ),
            "{refused}"
        );
        assert!(small.is_ok());
        // exFAT, NTFS and the others hold it.
        assert!(check(12_000_000_000).is_ok());
    }

    /// A server that counts the requests for each file name.
    async fn counting_server(
        files: Vec<(&'static str, Vec<u8>)>,
    ) -> (
        std::net::SocketAddr,
        Arc<std::sync::Mutex<HashMap<String, usize>>>,
        tokio::task::JoinHandle<()>,
    ) {
        #[derive(Clone)]
        struct Served {
            files: Arc<Vec<(&'static str, Vec<u8>)>>,
            hits: Arc<std::sync::Mutex<HashMap<String, usize>>>,
        }
        let hits = Arc::new(std::sync::Mutex::new(HashMap::new()));
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let addr = listener.local_addr().unwrap();
        let router = Router::new()
            .route(
                "/{name}",
                get(
                    |AxumPath(name): AxumPath<String>, AxumState(served): AxumState<Served>| async move {
                        *served.hits.lock().unwrap().entry(name.clone()).or_insert(0) += 1;
                        let body = served
                            .files
                            .iter()
                            .find(|(file, _)| *file == name)
                            .map(|(_, bytes)| bytes.clone())
                            .unwrap();
                        Response::builder()
                            .status(AxumStatus::OK)
                            .header(http_header::CONTENT_LENGTH, body.len())
                            .body(Body::from(body))
                            .unwrap()
                    },
                ),
            )
            .with_state(Served {
                files: Arc::new(files),
                hits: hits.clone(),
            });
        let server = tokio::spawn(async move {
            axum::serve(listener, router).await.unwrap();
        });
        (addr, hits, server)
    }

    fn pinned(addr: std::net::SocketAddr, name: &str, bytes: &[u8]) -> ModelFile {
        ModelFile {
            role: name.into(),
            filename: name.into(),
            size_bytes: bytes.len() as u64,
            sha256: sha256_hex(bytes),
            download_url: format!("http://{addr}/{name}"),
        }
    }

    const LINK_ENV: DownloadEnv = DownloadEnv {
        allow_local_http: true,
        available_space_override: Some(10_000_000),
        retry_clock: None,
        progress_interval: None,
    };

    #[test]
    fn a_second_family_links_the_file_it_shares_instead_of_downloading_it() {
        multi_thread_runtime().block_on(async {
            let directory = tempfile::tempdir().unwrap();
            let state = Arc::new(
                AppState::from_paths(crate::paths::AppPaths::under(directory.path())).unwrap(),
            );
            let app = tauri::test::mock_app();
            let shared = b"the vae both families use".to_vec();
            let (addr, hits, server) = counting_server(vec![
                ("vae.bin", shared.clone()),
                ("a.bin", b"family a".to_vec()),
                ("b.bin", b"family b".to_vec()),
            ])
            .await;
            let vae = pinned(addr, "vae.bin", &shared);
            state.catalog.lock().unwrap().video_models = vec![
                test_video_bundle(
                    "bundle_a",
                    "family_a",
                    vec![vae.clone(), pinned(addr, "a.bin", b"family a")],
                ),
                test_video_bundle(
                    "bundle_b",
                    "family_b",
                    vec![vae, pinned(addr, "b.bin", b"family b")],
                ),
            ];
            let handle = app.handle().clone();
            download_model_with_env(
                state.clone(),
                handle.clone(),
                "bundle_a".into(),
                false,
                LINK_ENV,
            )
            .await
            .unwrap();
            assert_eq!(hits.lock().unwrap().get("vae.bin"), Some(&1));
            download_model_with_env(state.clone(), handle, "bundle_b".into(), false, LINK_ENV)
                .await
                .unwrap();

            // No second request for the shared file, one for the file only family B has.
            assert_eq!(hits.lock().unwrap().get("vae.bin"), Some(&1));
            assert_eq!(hits.lock().unwrap().get("b.bin"), Some(&1));
            let a = state.paths.model_root.join("family_a/vae.bin");
            let b = state.paths.model_root.join("family_b/vae.bin");
            assert_eq!(std::fs::read(&b).unwrap(), shared);
            assert!(same_file::is_same_file(&a, &b).unwrap(), "one file on disk");
            // The result is the file the catalog pins.
            assert!(verified_file(&b, shared.len() as u64, &sha256_hex(&shared)));
            // Nothing was left beside it.
            let names: Vec<String> = std::fs::read_dir(state.paths.model_root.join("family_b"))
                .unwrap()
                .map(|entry| entry.unwrap().file_name().to_string_lossy().into_owned())
                .collect();
            assert_eq!(names.len(), 2, "{names:?}");

            // Removing family A's name leaves family B's file whole, and the other way round.
            std::fs::remove_file(&a).unwrap();
            assert!(verified_file(&b, shared.len() as u64, &sha256_hex(&shared)));
            server.abort();
        });
    }

    #[test]
    fn a_damaged_copy_in_another_family_is_not_linked_and_is_left_alone() {
        multi_thread_runtime().block_on(async {
            let directory = tempfile::tempdir().unwrap();
            let state = Arc::new(
                AppState::from_paths(crate::paths::AppPaths::under(directory.path())).unwrap(),
            );
            let app = tauri::test::mock_app();
            let shared = b"the vae both families use".to_vec();
            let (addr, hits, server) = counting_server(vec![("vae.bin", shared.clone())]).await;
            let vae = pinned(addr, "vae.bin", &shared);
            state.catalog.lock().unwrap().video_models = vec![
                test_video_bundle("bundle_a", "family_a", vec![vae.clone()]),
                test_video_bundle("bundle_b", "family_b", vec![vae]),
            ];
            // Family A holds a file of the right size with other bytes.
            let damaged = vec![b'x'; shared.len()];
            let a = state.paths.model_root.join("family_a/vae.bin");
            std::fs::create_dir_all(a.parent().unwrap()).unwrap();
            std::fs::write(&a, &damaged).unwrap();
            // And a half-downloaded copy of the whole file: never a source either.
            std::fs::write(a.with_extension("bin.part"), &shared).unwrap();

            download_model_with_env(
                state.clone(),
                app.handle().clone(),
                "bundle_b".into(),
                false,
                LINK_ENV,
            )
            .await
            .unwrap();
            let b = state.paths.model_root.join("family_b/vae.bin");
            assert_eq!(hits.lock().unwrap().get("vae.bin"), Some(&1), "downloaded");
            assert_eq!(std::fs::read(&b).unwrap(), shared);
            assert!(!same_file::is_same_file(&a, &b).unwrap());
            assert_eq!(std::fs::read(&a).unwrap(), damaged);
            server.abort();
        });
    }

    #[test]
    fn a_linked_file_needs_no_free_space_for_its_bytes() {
        multi_thread_runtime().block_on(async {
            let directory = tempfile::tempdir().unwrap();
            let state = Arc::new(
                AppState::from_paths(crate::paths::AppPaths::under(directory.path())).unwrap(),
            );
            let app = tauri::test::mock_app();
            let shared = vec![7_u8; 50_000];
            let (addr, _hits, server) = counting_server(vec![
                ("vae.bin", shared.clone()),
                ("b.bin", b"family b".to_vec()),
            ])
            .await;
            let vae = pinned(addr, "vae.bin", &shared);
            state.catalog.lock().unwrap().video_models = vec![
                test_video_bundle("bundle_a", "family_a", vec![vae.clone()]),
                test_video_bundle(
                    "bundle_b",
                    "family_b",
                    vec![vae, pinned(addr, "b.bin", b"family b")],
                ),
            ];
            download_model_with_env(
                state.clone(),
                app.handle().clone(),
                "bundle_a".into(),
                false,
                LINK_ENV,
            )
            .await
            .unwrap();
            // 1 000 bytes free: far short of the 50 000-byte file, enough for the 8 bytes
            // family B still has to fetch.
            let tight = DownloadEnv {
                available_space_override: Some(1_000),
                ..LINK_ENV
            };
            download_model_with_env(
                state.clone(),
                app.handle().clone(),
                "bundle_b".into(),
                false,
                tight,
            )
            .await
            .unwrap();
            assert!(verified_file(
                &state.paths.model_root.join("family_b/vae.bin"),
                shared.len() as u64,
                &sha256_hex(&shared)
            ));
            server.abort();
        });
    }

    #[test]
    fn a_shared_file_on_a_drive_without_hard_links_budgets_disk_space_before_copying() {
        multi_thread_runtime().block_on(async {
            let directory = tempfile::tempdir().unwrap();
            let state = Arc::new(
                AppState::from_paths(crate::paths::AppPaths::under(directory.path())).unwrap(),
            );
            let app = tauri::test::mock_app();
            let shared = vec![7_u8; 50_000];
            let (addr, hits, server) = counting_server(vec![
                ("vae.bin", shared.clone()),
                ("b.bin", b"family b".to_vec()),
            ])
            .await;
            let vae = pinned(addr, "vae.bin", &shared);
            state.catalog.lock().unwrap().video_models = vec![
                test_video_bundle("bundle_a", "family_a", vec![vae.clone()]),
                test_video_bundle(
                    "bundle_b",
                    "family_b",
                    vec![vae, pinned(addr, "b.bin", b"family b")],
                ),
            ];
            download_model_with_env(
                state.clone(),
                app.handle().clone(),
                "bundle_a".into(),
                false,
                LINK_ENV,
            )
            .await
            .unwrap();
            assert_eq!(hits.lock().unwrap().get("vae.bin"), Some(&1));

            // Simulate an exFAT model drive without hard-link support: copying `vae.bin` needs
            // 50 000 bytes on disk, so 1 000 bytes free must be refused before copying.
            crate::shared_files::disable_hard_links_under(&state.paths.model_root);
            let tight = DownloadEnv {
                available_space_override: Some(1_000),
                ..LINK_ENV
            };
            let refused = download_model_with_env(
                state.clone(),
                app.handle().clone(),
                "bundle_b".into(),
                false,
                tight,
            )
            .await
            .unwrap_err();
            assert!(
                refused.to_string().contains("not enough disk space"),
                "expected disk-space refusal before local copy, got: {refused}"
            );
            assert!(!state.paths.model_root.join("family_b/vae.bin").exists());
            assert_eq!(hits.lock().unwrap().get("vae.bin"), Some(&1));
            assert_eq!(hits.lock().unwrap().get("b.bin"), None);

            // With enough free space for the copy, family B copies locally without re-downloading.
            let roomy = DownloadEnv {
                available_space_override: Some(100_000),
                ..LINK_ENV
            };
            download_model_with_env(
                state.clone(),
                app.handle().clone(),
                "bundle_b".into(),
                false,
                roomy,
            )
            .await
            .unwrap();
            let a = state.paths.model_root.join("family_a/vae.bin");
            let b = state.paths.model_root.join("family_b/vae.bin");
            assert!(verified_file(&b, shared.len() as u64, &sha256_hex(&shared)));
            assert!(!same_file::is_same_file(&a, &b).unwrap());
            assert_eq!(hits.lock().unwrap().get("vae.bin"), Some(&1));
            assert_eq!(hits.lock().unwrap().get("b.bin"), Some(&1));
            server.abort();
        });
    }

    #[test]
    fn shared_bundle_component_is_downloaded_only_once() {
        multi_thread_runtime().block_on(async {
            let directory = tempfile::tempdir().unwrap();
            let state = Arc::new(
                AppState::from_paths(crate::paths::AppPaths::under(directory.path())).unwrap(),
            );
            let app = tauri::test::mock_app();
            let handle = app.handle().clone();

            let shared_bytes = b"shared-vae-weights-payload".to_vec();
            let unique_a = b"unique-bundle-a".to_vec();
            let unique_b = b"unique-bundle-b".to_vec();
            let shared_hits = Arc::new(AtomicUsize::new(0));
            let shared_entered = Arc::new(Notify::new());
            let release_shared = Arc::new(AtomicBool::new(false));

            #[derive(Clone)]
            struct ServerState {
                shared_bytes: Vec<u8>,
                unique_a: Vec<u8>,
                unique_b: Vec<u8>,
                shared_hits: Arc<AtomicUsize>,
                shared_entered: Arc<Notify>,
                release_shared: Arc<AtomicBool>,
            }

            let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
            let addr = listener.local_addr().unwrap();
            let router = Router::new()
                .route(
                    "/{name}",
                    get(
                        |AxumPath(name): AxumPath<String>,
                         AxumState(srv): AxumState<ServerState>| async move {
                            let body = match name.as_str() {
                                "shared.safetensors" => {
                                    srv.shared_hits.fetch_add(1, Ordering::SeqCst);
                                    srv.shared_entered.notify_waiters();
                                    while !srv.release_shared.load(Ordering::SeqCst) {
                                        tokio::time::sleep(Duration::from_millis(10)).await;
                                    }
                                    srv.shared_bytes
                                }
                                "a.safetensors" => srv.unique_a,
                                "b.safetensors" => srv.unique_b,
                                _ => unreachable!(),
                            };
                            Response::builder()
                                .status(AxumStatus::OK)
                                .header(http_header::CONTENT_LENGTH, body.len())
                                .body(Body::from(body))
                                .unwrap()
                        },
                    ),
                )
                .with_state(ServerState {
                    shared_bytes: shared_bytes.clone(),
                    unique_a: unique_a.clone(),
                    unique_b: unique_b.clone(),
                    shared_hits: shared_hits.clone(),
                    shared_entered: shared_entered.clone(),
                    release_shared: release_shared.clone(),
                });
            let server = tokio::spawn(async move {
                axum::serve(listener, router).await.unwrap();
            });

            let shared_file = ModelFile {
                role: "vae".into(),
                filename: "shared.safetensors".into(),
                size_bytes: shared_bytes.len() as u64,
                sha256: sha256_hex(&shared_bytes),
                download_url: format!("http://{addr}/shared.safetensors"),
            };
            let bundle_a = test_video_bundle(
                "bundle_a",
                "shared_family",
                vec![
                    shared_file.clone(),
                    ModelFile {
                        role: "dit".into(),
                        filename: "a.safetensors".into(),
                        size_bytes: unique_a.len() as u64,
                        sha256: sha256_hex(&unique_a),
                        download_url: format!("http://{addr}/a.safetensors"),
                    },
                ],
            );
            let bundle_b = test_video_bundle(
                "bundle_b",
                "shared_family",
                vec![
                    shared_file,
                    ModelFile {
                        role: "dit".into(),
                        filename: "b.safetensors".into(),
                        size_bytes: unique_b.len() as u64,
                        sha256: sha256_hex(&unique_b),
                        download_url: format!("http://{addr}/b.safetensors"),
                    },
                ],
            );

            {
                let mut catalog = state.catalog.lock().unwrap();
                catalog.video_models = vec![bundle_a, bundle_b];
            }

            let env = DownloadEnv {
                allow_local_http: true,
                available_space_override: Some(10_000_000),
                retry_clock: None,
                progress_interval: None,
            };
            let t_a = tokio::spawn(download_model_with_env(
                state.clone(),
                handle.clone(),
                "bundle_a".into(),
                false,
                env,
            ));
            let t_b = tokio::spawn(download_model_with_env(
                state.clone(),
                handle.clone(),
                "bundle_b".into(),
                false,
                env,
            ));

            tokio::time::timeout(Duration::from_secs(5), shared_entered.notified())
                .await
                .unwrap();
            tokio::time::sleep(Duration::from_millis(80)).await;
            assert_eq!(shared_hits.load(Ordering::SeqCst), 1);

            release_shared.store(true, Ordering::SeqCst);
            t_a.await.unwrap().unwrap();
            t_b.await.unwrap().unwrap();

            assert_eq!(shared_hits.load(Ordering::SeqCst), 1);
            let dir = state.paths.model_root.join("shared_family");
            assert_eq!(
                std::fs::read(dir.join("shared.safetensors")).unwrap(),
                shared_bytes
            );
            assert_eq!(std::fs::read(dir.join("a.safetensors")).unwrap(), unique_a);
            assert_eq!(std::fs::read(dir.join("b.safetensors")).unwrap(), unique_b);
            server.abort();
        });
    }

    #[test]
    fn failed_verification_of_one_download_does_not_affect_the_others() {
        multi_thread_runtime().block_on(async {
            let directory = tempfile::tempdir().unwrap();
            let state = Arc::new(
                AppState::from_paths(crate::paths::AppPaths::under(directory.path())).unwrap(),
            );
            let app = tauri::test::mock_app();
            let handle = app.handle().clone();

            let good1 = b"good-checkpoint-1".to_vec();
            let good2 = b"good-checkpoint-2".to_vec();
            let bad_expected = b"expected-checkpoint".to_vec();
            let bad_actual = b"tampered-checkpoint".to_vec();
            assert_eq!(bad_expected.len(), bad_actual.len());

            #[derive(Clone)]
            struct ServerState {
                good1: Vec<u8>,
                good2: Vec<u8>,
                bad_actual: Vec<u8>,
            }

            let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
            let addr = listener.local_addr().unwrap();
            let router = Router::new()
                .route(
                    "/{name}",
                    get(
                        |AxumPath(name): AxumPath<String>,
                         AxumState(srv): AxumState<ServerState>| async move {
                            let body = match name.as_str() {
                                "good1.bin" => srv.good1,
                                "good2.bin" => srv.good2,
                                "bad.bin" => srv.bad_actual,
                                _ => unreachable!(),
                            };
                            Response::builder()
                                .status(AxumStatus::OK)
                                .header(http_header::CONTENT_LENGTH, body.len())
                                .body(Body::from(body))
                                .unwrap()
                        },
                    ),
                )
                .with_state(ServerState {
                    good1: good1.clone(),
                    good2: good2.clone(),
                    bad_actual,
                });
            let server = tokio::spawn(async move {
                axum::serve(listener, router).await.unwrap();
            });

            {
                let mut catalog = state.catalog.lock().unwrap();
                catalog.models = vec![
                    test_image_model(
                        "good1",
                        "good1.bin",
                        &good1,
                        format!("http://{addr}/good1.bin"),
                    ),
                    test_image_model(
                        "bad",
                        "bad.bin",
                        &bad_expected,
                        format!("http://{addr}/bad.bin"),
                    ),
                    test_image_model(
                        "good2",
                        "good2.bin",
                        &good2,
                        format!("http://{addr}/good2.bin"),
                    ),
                ];
            }

            let env = DownloadEnv {
                allow_local_http: true,
                available_space_override: Some(10_000_000),
                retry_clock: None,
                progress_interval: None,
            };
            let (r1, r_bad, r2) = tokio::join!(
                download_model_with_env(state.clone(), handle.clone(), "good1".into(), false, env),
                download_model_with_env(state.clone(), handle.clone(), "bad".into(), false, env),
                download_model_with_env(state.clone(), handle.clone(), "good2".into(), false, env),
            );

            assert!(r1.is_ok());
            assert!(r2.is_ok());
            assert!(r_bad.unwrap_err().to_string().contains("checksum mismatch"));
            assert!(state.paths.model_root.join("good1.bin").is_file());
            assert!(state.paths.model_root.join("good2.bin").is_file());
            assert!(!state.paths.model_root.join("bad.bin").exists());
            assert!(!state.paths.model_root.join("bad.bin.part").exists());
            server.abort();
        });
    }

    #[cfg(unix)]
    #[test]
    fn downloads_work_in_a_custom_and_symlinked_model_folder_and_refuse_when_missing() {
        use std::os::unix::fs::symlink;

        multi_thread_runtime().block_on(async {
            let directory = tempfile::tempdir().unwrap();
            let paths = crate::paths::AppPaths::under(directory.path());
            let target = directory.path().join("external-models");
            let linked = directory.path().join("linked-models");
            fs::create_dir_all(&target).await.unwrap();
            symlink(&target, &linked).unwrap();

            let payload = b"symlinked-download-payload".to_vec();
            let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
            let addr = listener.local_addr().unwrap();
            let body = payload.clone();
            let router = Router::new().route(
                "/linked.bin",
                get(move || {
                    let body = body.clone();
                    async move {
                        Response::builder()
                            .status(AxumStatus::OK)
                            .header(http_header::CONTENT_LENGTH, body.len())
                            .body(Body::from(body))
                            .unwrap()
                    }
                }),
            );
            let server = tokio::spawn(async move {
                axum::serve(listener, router).await.unwrap();
            });

            let saved = crate::types::UiSettings {
                model_directory: linked.to_string_lossy().into_owned(),
                ..crate::types::UiSettings::default()
            };
            crate::settings::save(&paths, &saved, &[]).unwrap();

            let state = Arc::new(AppState::from_paths(paths.clone()).unwrap());
            {
                let mut catalog = state.catalog.lock().unwrap();
                catalog.models = vec![test_image_model(
                    "linked_m",
                    "linked.bin",
                    &payload,
                    format!("http://{addr}/linked.bin"),
                )];
            }

            let app = tauri::test::mock_app();
            let env = DownloadEnv {
                allow_local_http: true,
                available_space_override: Some(10_000_000),
                retry_clock: None,
                progress_interval: None,
            };
            download_model_with_env(
                state.clone(),
                app.handle().clone(),
                "linked_m".into(),
                false,
                env,
            )
            .await
            .unwrap();

            assert_eq!(std::fs::read(target.join("linked.bin")).unwrap(), payload);
            assert!(state.catalog.lock().unwrap().models[0].installed);
            assert!(state
                .grants
                .is_app_owned(&target.join("linked.bin"))
                .unwrap());

            // Unplugging the drive (removing the target) makes the symlink dangling and refuses downloads.
            std::fs::remove_dir_all(&target).unwrap();
            assert!(state.model_root_missing());
            let err = download_model_with_env(
                state.clone(),
                app.handle().clone(),
                "linked_m".into(),
                false,
                env,
            )
            .await
            .unwrap_err();
            assert!(err.to_string().contains("model folder is unavailable"));

            server.abort();
        });
    }

    #[test]
    fn trickle_guard_flags_sustained_slow_streams_and_tracks_healthy_bursts() {
        let start = tokio::time::Instant::now();
        let mut guard = TrickleGuard::new(start);
        // 6 MB in 5 seconds (~1.2 MB/s) is healthy and marks saw_healthy_burst.
        assert!(!guard.record(6 * 1024 * 1024, start + Duration::from_secs(5)));
        assert!(guard.saw_healthy_burst());
        // Full 30 s window ending above threshold resets without triggering.
        assert!(!guard.record(1024, start + TRICKLE_WINDOW));
        // Next 30 s window with only 30 KB/s triggers a trickle reconnect.
        assert!(!guard.record(500 * 1024, start + TRICKLE_WINDOW + Duration::from_secs(15)));
        assert!(guard.record(400 * 1024, start + TRICKLE_WINDOW * 2));
    }

    fn bytes_chunk(bytes: Vec<u8>) -> Vec<u8> {
        bytes
    }

    #[test]
    fn download_failure_names_the_model_and_user_cancellation_never_reports_failure() {
        use tauri::Listener;

        multi_thread_runtime().block_on(async {
            let directory = tempfile::tempdir().unwrap();
            let state = Arc::new(
                AppState::from_paths(crate::paths::AppPaths::under(directory.path())).unwrap(),
            );
            let app = tauri::test::mock_app();
            let events = Arc::new(std::sync::Mutex::new(Vec::<serde_json::Value>::new()));
            let captured = events.clone();
            app.handle().listen("worker-message", move |event| {
                captured
                    .lock()
                    .unwrap()
                    .push(serde_json::from_str(event.payload()).unwrap());
            });

            let arrived = Arc::new(Notify::new());
            let proceed = Arc::new(Notify::new());
            let arrived_srv = arrived.clone();
            let proceed_srv = proceed.clone();

            let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
            let addr = listener.local_addr().unwrap();
            let router = Router::new()
                .route(
                    "/missing.bin",
                    get(|| async {
                        Response::builder()
                            .status(AxumStatus::NOT_FOUND)
                            .body(Body::empty())
                            .unwrap()
                    }),
                )
                .route(
                    "/cancelled-404.bin",
                    get(move || {
                        let arrived = arrived_srv.clone();
                        let proceed = proceed_srv.clone();
                        async move {
                            arrived.notify_waiters();
                            proceed.notified().await;
                            Response::builder()
                                .status(AxumStatus::NOT_FOUND)
                                .body(Body::empty())
                                .unwrap()
                        }
                    }),
                );
            let server = tokio::spawn(async move {
                axum::serve(listener, router).await.unwrap();
            });

            let payload = b"0123456789abcdef".to_vec();
            let mut missing_model = test_image_model(
                "span_photo_x4",
                "span.bin",
                &payload,
                format!("http://{addr}/missing.bin"),
            );
            missing_model.display_name = "SPAN ×4 NomosUni".into();
            let mut cancel_model = test_image_model(
                "span_cancel",
                "span_cancel.bin",
                &payload,
                format!("http://{addr}/cancelled-404.bin"),
            );
            cancel_model.display_name = "SPAN ×4 Cancel".into();
            state.catalog.lock().unwrap().models = vec![missing_model, cancel_model];

            let env = DownloadEnv {
                allow_local_http: true,
                available_space_override: Some(10_000_000),
                retry_clock: None,
                progress_interval: None,
            };

            let err = download_model_with_env(
                state.clone(),
                app.handle().clone(),
                "span_photo_x4".into(),
                false,
                env,
            )
            .await
            .unwrap_err();
            assert!(
                err.to_string().contains("SPAN ×4 NomosUni")
                    && err.to_string().contains("HTTP 404"),
                "expected model name and HTTP 404 in error, got: {err}"
            );
            {
                let runtime = state.runtime.lock().unwrap();
                assert_eq!(runtime.status_title, "Download failed");
                assert!(
                    runtime.status_detail.contains("SPAN ×4 NomosUni"),
                    "expected model name in status_detail, got: {}",
                    runtime.status_detail
                );
            }
            {
                let recorded = events.lock().unwrap();
                let failed = recorded
                    .iter()
                    .find(|e| {
                        e["type"] == "download-failed" && e["data"]["model_id"] == "span_photo_x4"
                    })
                    .expect("expected download-failed event");
                let msg = failed["data"]["error_message"].as_str().unwrap_or("");
                assert!(
                    msg.contains("SPAN ×4 NomosUni") && msg.contains("HTTP 404"),
                    "expected model name in download-failed error_message, got: {msg}"
                );
            }

            // Now start a download and cancel it right as the server answers with 404.
            let state_run = state.clone();
            let handle_run = app.handle().clone();
            let task = tokio::spawn(async move {
                download_model_with_env(state_run, handle_run, "span_cancel".into(), false, env)
                    .await
            });
            tokio::time::timeout(Duration::from_secs(5), arrived.notified())
                .await
                .unwrap();
            cancel_download(&state, "span_cancel").unwrap();
            proceed.notify_waiters();

            let cancel_err = task.await.unwrap().unwrap_err();
            assert!(
                is_cancelled(&cancel_err),
                "cancelled download must report cancellation, got: {cancel_err}"
            );
            {
                let runtime = state.runtime.lock().unwrap();
                assert_eq!(runtime.status_title, "Download stopped");
                assert!(!runtime.status_detail.contains("404"));
            }
            {
                let recorded = events.lock().unwrap();
                assert!(
                    recorded.iter().any(|e| {
                        e["type"] == "download-cancelled" && e["data"]["model_id"] == "span_cancel"
                    }),
                    "expected download-cancelled event for span_cancel"
                );
                assert!(
                    !recorded.iter().any(|e| {
                        e["type"] == "download-failed" && e["data"]["model_id"] == "span_cancel"
                    }),
                    "cancelled download must never emit download-failed"
                );
            }

            server.abort();
        });
    }

    #[test]
    fn oversized_response_and_bad_resume_range_remove_partial_file_and_report_clean_reason() {
        use tauri::Listener;

        multi_thread_runtime().block_on(async {
            let directory = tempfile::tempdir().unwrap();
            let state = Arc::new(
                AppState::from_paths(crate::paths::AppPaths::under(directory.path())).unwrap(),
            );
            let app = tauri::test::mock_app();
            let events = Arc::new(std::sync::Mutex::new(Vec::<serde_json::Value>::new()));
            let captured = events.clone();
            app.handle().listen("worker-message", move |event| {
                captured
                    .lock()
                    .unwrap()
                    .push(serde_json::from_str(event.payload()).unwrap());
            });

            let payload: Vec<u8> = (0_u8..128).collect();
            let mode = Arc::new(AtomicUsize::new(0));
            let mode_srv = mode.clone();
            let body_srv = payload.clone();
            let ranges = Arc::new(std::sync::Mutex::new(Vec::<String>::new()));
            let ranges_srv = ranges.clone();

            let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
            let addr = listener.local_addr().unwrap();
            let router = Router::new().route(
                "/item.bin",
                get(move |headers: axum::http::HeaderMap| {
                    let mode = mode_srv.load(Ordering::SeqCst);
                    let body = body_srv.clone();
                    let range = headers
                        .get(http_header::RANGE)
                        .and_then(|v| v.to_str().ok())
                        .unwrap_or("")
                        .to_owned();
                    ranges_srv.lock().unwrap().push(range);
                    async move {
                        if mode == 0 {
                            // Two chunks: first 64 bytes written to .part, second 100 bytes exceeds 128.
                            let stream = futures_util::stream::iter(vec![
                                Ok::<_, std::io::Error>(vec![9_u8; 64]),
                                Ok::<_, std::io::Error>(vec![9_u8; 100]),
                            ]);
                            Response::builder()
                                .status(AxumStatus::OK)
                                .body(Body::from_stream(stream))
                                .unwrap()
                        } else if mode == 1 {
                            // Invalid 206 Content-Range when resuming from offset 64.
                            Response::builder()
                                .status(AxumStatus::PARTIAL_CONTENT)
                                .header(http_header::CONTENT_RANGE, "bytes 0-127/128")
                                .header(http_header::CONTENT_LENGTH, 128)
                                .body(Body::from(body))
                                .unwrap()
                        } else {
                            Response::builder()
                                .status(AxumStatus::OK)
                                .header(http_header::CONTENT_LENGTH, body.len())
                                .body(Body::from(body))
                                .unwrap()
                        }
                    }
                }),
            );
            let server = tokio::spawn(async move {
                axum::serve(listener, router).await.unwrap();
            });

            state.catalog.lock().unwrap().models = vec![test_image_model(
                "item_m",
                "item.bin",
                &payload,
                format!("http://{addr}/item.bin"),
            )];
            let env = DownloadEnv {
                allow_local_http: true,
                available_space_override: Some(10_000_000),
                retry_clock: None,
                progress_interval: None,
            };
            let dest = state.model_root().join("item.bin");
            let part = partial_path(&dest);

            // 1. Oversized stream removes .part and reports 0 kept bytes with "damaged".
            let err = download_model_with_env(
                state.clone(),
                app.handle().clone(),
                "item_m".into(),
                false,
                env,
            )
            .await
            .unwrap_err();
            assert!(err.to_string().contains("more data than expected"));
            assert!(
                !part.exists(),
                "oversized stream must remove untrusted .part"
            );
            {
                let recorded = events.lock().unwrap();
                let failed = recorded
                    .iter()
                    .rfind(|e| e["type"] == "download-failed")
                    .unwrap();
                assert_eq!(failed["data"]["reason"], "damaged");
                assert_eq!(failed["data"]["downloaded_bytes"], 0);
            }

            // 2. Invalid 206 Content-Range removes stale .part and classifies as "server".
            std::fs::create_dir_all(state.model_root()).unwrap();
            std::fs::write(&part, &payload[..64]).unwrap();
            mode.store(1, Ordering::SeqCst);
            let err = download_model_with_env(
                state.clone(),
                app.handle().clone(),
                "item_m".into(),
                false,
                env,
            )
            .await
            .unwrap_err();
            assert!(err.to_string().contains("invalid resume range"));
            assert!(
                !part.exists(),
                "invalid resume range must discard stale .part so the next attempt starts cleanly"
            );
            {
                let recorded = events.lock().unwrap();
                let failed = recorded
                    .iter()
                    .rfind(|e| e["type"] == "download-failed")
                    .unwrap();
                assert_eq!(failed["data"]["reason"], "server");
                assert_eq!(failed["data"]["downloaded_bytes"], 0);
            }

            // 3. Subsequent download starts cleanly from byte 0 (no Range header) and installs.
            mode.store(2, Ordering::SeqCst);
            download_model_with_env(
                state.clone(),
                app.handle().clone(),
                "item_m".into(),
                false,
                env,
            )
            .await
            .unwrap();
            assert_eq!(ranges.lock().unwrap().last().unwrap(), "");
            assert_eq!(std::fs::read(&dest).unwrap(), payload);

            server.abort();
        });
    }

    #[test]
    fn http_404_is_classified_as_server_and_unset_revision_refuses_before_network() {
        assert_eq!(
            failure_reason(&AppError::Download(
                "model server returned HTTP 404 Not Found".into()
            )),
            "server"
        );
        assert_eq!(
            failure_reason(&AppError::Download(
                "model server returned HTTP 403 Forbidden".into()
            )),
            "server"
        );

        // No model of the shipped catalogs has an unset revision any more (held models stay out
        // of them), so the check is held to the address a held model would have.
        let err = validate_artifact_metadata(
            "https://github.com/HerRei/localsr-models/releases/download/revision-not-set/4xLocalSRFilm_PULSE-64x8.safetensors",
            1,
            &"0".repeat(64),
        )
        .unwrap_err();
        assert!(
            err.to_string()
                .contains("not available for download yet in this build"),
            "expected plain unpublished message, got: {err}"
        );
    }

    #[cfg(unix)]
    #[test]
    fn storage_io_errors_report_disk_full_and_read_only_folder_plainly() {
        use std::os::unix::fs::PermissionsExt;
        use tauri::Listener;

        let enospc = AppError::Io(std::io::Error::from_raw_os_error(libc::ENOSPC));
        assert_eq!(failure_reason(&enospc), "disk_full");

        multi_thread_runtime().block_on(async {
            let directory = tempfile::tempdir().unwrap();
            let paths = crate::paths::AppPaths::under(directory.path());
            let state = Arc::new(AppState::from_paths(paths).unwrap());
            let app = tauri::test::mock_app();
            let events = Arc::new(std::sync::Mutex::new(Vec::<serde_json::Value>::new()));
            let captured = events.clone();
            app.handle().listen("worker-message", move |event| {
                captured
                    .lock()
                    .unwrap()
                    .push(serde_json::from_str(event.payload()).unwrap());
            });

            let payload = b"readonly-test-bytes".to_vec();
            let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
            let addr = listener.local_addr().unwrap();
            let body = payload.clone();
            let router = Router::new().route(
                "/ro.bin",
                get(move || {
                    let body = body.clone();
                    async move {
                        Response::builder()
                            .status(AxumStatus::OK)
                            .header(http_header::CONTENT_LENGTH, body.len())
                            .body(Body::from(body))
                            .unwrap()
                    }
                }),
            );
            let server = tokio::spawn(async move {
                axum::serve(listener, router).await.unwrap();
            });

            state.catalog.lock().unwrap().models = vec![test_image_model(
                "ro_m",
                "ro.bin",
                &payload,
                format!("http://{addr}/ro.bin"),
            )];
            let root = state.model_root();
            std::fs::create_dir_all(&root).unwrap();
            std::fs::set_permissions(&root, std::fs::Permissions::from_mode(0o555)).unwrap();

            let env = DownloadEnv {
                allow_local_http: true,
                available_space_override: Some(10_000_000),
                retry_clock: None,
                progress_interval: None,
            };
            let result = download_model_with_env(
                state.clone(),
                app.handle().clone(),
                "ro_m".into(),
                false,
                env,
            )
            .await;
            std::fs::set_permissions(&root, std::fs::Permissions::from_mode(0o755)).unwrap();

            let err = result.unwrap_err();
            assert!(
                err.to_string()
                    .contains("the model folder cannot be written to"),
                "expected plain folder permission message, got: {err}"
            );
            let recorded = events.lock().unwrap();
            let failed = recorded
                .iter()
                .rfind(|e| e["type"] == "download-failed")
                .unwrap();
            assert_eq!(failed["data"]["reason"], "folder");

            server.abort();
        });
    }

    #[test]
    fn cancel_then_immediate_restart_waits_for_cleanup_and_resumes_in_order() {
        use tauri::Listener;

        multi_thread_runtime().block_on(async {
            let directory = tempfile::tempdir().unwrap();
            let state = Arc::new(
                AppState::from_paths(crate::paths::AppPaths::under(directory.path())).unwrap(),
            );
            let app = tauri::test::mock_app();
            let events = Arc::new(std::sync::Mutex::new(Vec::<serde_json::Value>::new()));
            let captured = events.clone();
            app.handle().listen("worker-message", move |event| {
                captured
                    .lock()
                    .unwrap()
                    .push(serde_json::from_str(event.payload()).unwrap());
            });

            let payload = vec![55_u8; 131_072];
            let first_chunk_sent = Arc::new(Notify::new());
            let first_chunk_srv = first_chunk_sent.clone();
            let hits = Arc::new(AtomicUsize::new(0));
            let hits_srv = hits.clone();
            let body_srv = payload.clone();

            let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
            let addr = listener.local_addr().unwrap();
            let router = Router::new().route(
                "/restart.bin",
                get(move |headers: axum::http::HeaderMap| {
                    let hit = hits_srv.fetch_add(1, Ordering::SeqCst);
                    let body = body_srv.clone();
                    let sent = first_chunk_srv.clone();
                    let range = headers
                        .get(http_header::RANGE)
                        .and_then(|v| v.to_str().ok())
                        .unwrap_or("")
                        .to_owned();
                    async move {
                        if hit == 0 {
                            let half = body[..65_536].to_vec();
                            let stream = futures_util::stream::once(async move {
                                sent.notify_waiters();
                                Ok::<_, std::io::Error>(half)
                            })
                            .chain(futures_util::stream::once(async {
                                tokio::time::sleep(Duration::from_secs(10)).await;
                                Ok::<_, std::io::Error>(vec![55_u8; 65_536])
                            }));
                            Response::builder()
                                .status(AxumStatus::OK)
                                .header(http_header::ACCEPT_RANGES, "bytes")
                                .header(http_header::CONTENT_LENGTH, body.len())
                                .body(Body::from_stream(stream))
                                .unwrap()
                        } else if range == "bytes=65536-" {
                            Response::builder()
                                .status(AxumStatus::PARTIAL_CONTENT)
                                .header(http_header::CONTENT_RANGE, "bytes 65536-131071/131072")
                                .header(http_header::CONTENT_LENGTH, 65_536)
                                .body(Body::from(body[65_536..].to_vec()))
                                .unwrap()
                        } else {
                            Response::builder()
                                .status(AxumStatus::OK)
                                .header(http_header::CONTENT_LENGTH, body.len())
                                .body(Body::from(body))
                                .unwrap()
                        }
                    }
                }),
            );
            let server = tokio::spawn(async move {
                axum::serve(listener, router).await.unwrap();
            });

            state.catalog.lock().unwrap().models = vec![test_image_model(
                "restart_m",
                "restart.bin",
                &payload,
                format!("http://{addr}/restart.bin"),
            )];
            let env = DownloadEnv {
                allow_local_http: true,
                available_space_override: Some(10_000_000),
                retry_clock: None,
                progress_interval: None,
            };

            let state_first = state.clone();
            let handle_first = app.handle().clone();
            let first_task = tokio::spawn(async move {
                download_model_with_env(state_first, handle_first, "restart_m".into(), false, env)
                    .await
            });

            tokio::time::timeout(Duration::from_secs(5), first_chunk_sent.notified())
                .await
                .unwrap();
            // Give BufWriter/stream one brief moment to receive the chunk while task #1 is still in until_data.
            tokio::time::sleep(Duration::from_millis(20)).await;

            // Cancel and IMMEDIATELY start again before task #1 unwinds its 250ms cancel poll!
            cancel_download(&state, "restart_m").unwrap();
            download_model_with_env(
                state.clone(),
                app.handle().clone(),
                "restart_m".into(),
                false,
                env,
            )
            .await
            .unwrap();

            let first_err = first_task.await.unwrap().unwrap_err();
            assert!(is_cancelled(&first_err));
            assert_eq!(
                std::fs::read(state.model_root().join("restart.bin")).unwrap(),
                payload
            );
            assert!(state.catalog.lock().unwrap().models[0].installed);

            // Event ordering: download-cancelled for task #1 must precede task #2's download-queued/completed!
            let recorded = events.lock().unwrap();
            let types: Vec<&str> = recorded
                .iter()
                .filter(|e| e["data"]["model_id"] == "restart_m")
                .filter_map(|e| e["type"].as_str())
                .collect();
            let cancel_idx = types
                .iter()
                .position(|t| *t == "download-cancelled")
                .expect("expected download-cancelled");
            let second_queue_idx = types
                .iter()
                .rposition(|t| *t == "download-queued")
                .expect("expected second download-queued");
            let complete_idx = types
                .iter()
                .position(|t| *t == "download-completed")
                .expect("expected download-completed");
            assert!(
                cancel_idx < second_queue_idx && second_queue_idx < complete_idx,
                "expected cancelled before second queued before completed, got: {types:?}"
            );

            server.abort();
        });
    }
}
