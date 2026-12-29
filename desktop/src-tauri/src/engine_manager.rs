//! In-app engine manager: discover signed engine packages from the update feed,
//! download them with HTTP Range resume, verify signatures and digests, import
//! offline payloads, switch between installed engines and remove unused ones.

use std::{
    collections::{HashMap, HashSet},
    fs::{self, File, OpenOptions},
    io::{self, Read, Write},
    path::{Path, PathBuf},
    sync::{
        atomic::{AtomicBool, AtomicU64, Ordering},
        Arc, Mutex,
    },
    time::Duration,
};

use flate2::read::GzDecoder;
use futures_util::StreamExt;
use reqwest::{header, StatusCode, Url};
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use tauri::{AppHandle, Emitter, State};

use crate::{
    engine_payload,
    error::{AppError, AppResult},
    gpu_notice,
    paths::AppPaths,
    state::{emit_state_changed, lock, AppState},
    types::{
        EngineCatalogEntry, EngineDownloadStatus, EngineManagerSnapshot, EngineRecommendation,
        InstalledEngine, MlxComponentSnapshot, PROTOCOL_VERSION,
    },
    update_storage,
    updates::{
        self, acquire, active_engine_id, channel, engine_executable_path_for_os,
        engine_meta_valid_for_host, invalid, key, read_engine_meta, require_space, safe_file_name,
        safe_id, signature, validate_contract_for_backend, verify_file, verify_statement_for_entry,
        DownloadFile, EngineMeta, EngineUpdate, MlxComponentUpdate, ReleaseContract, UpdateConfig,
    },
    worker,
};

#[derive(Clone, Debug)]
pub struct VerifiedCatalogEntry {
    pub backend: String,
    pub engine_id: String,
    pub version: String,
    pub size: u64,
    pub manifest_url: String,
    pub engine: EngineUpdate,
}

#[derive(Clone, Debug)]
pub struct VerifiedMlxCatalogEntry {
    pub component_id: String,
    pub version: String,
    pub size: u64,
    pub component: MlxComponentUpdate,
}

#[derive(Clone, Debug, Default)]
pub struct MlxDownloadStatus {
    pub stage: String,
    pub component_id: String,
    pub downloaded: u64,
    pub total: u64,
    pub error: Option<String>,
}

#[derive(Default)]
pub struct EngineControl {
    pub busy: AtomicBool,
    pub cancel: AtomicBool,
    status: Mutex<EngineDownloadStatus>,
    catalog: Mutex<Vec<VerifiedCatalogEntry>>,
    catalog_channel: Mutex<Option<String>>,
    catalog_error: Mutex<Option<String>>,
    mlx_catalog: Mutex<Option<VerifiedMlxCatalogEntry>>,
    mlx_catalog_channel: Mutex<Option<String>>,
    pub(crate) channel_generation: AtomicU64,
    mlx_status: Mutex<MlxDownloadStatus>,
    /// Why the last feed read could not give an installed engine its signed file list, by
    /// engine id; the Engine dialog shows it on that engine's row.
    file_list_errors: Mutex<HashMap<String, String>>,
    #[cfg(test)]
    terminal_events: Mutex<Vec<EngineDownloadStatus>>,
    #[cfg(test)]
    status_history: Mutex<Vec<EngineDownloadStatus>>,
}

impl EngineControl {
    pub fn snapshot_status(&self) -> EngineDownloadStatus {
        let mut status = self
            .status
            .lock()
            .map(|guard| guard.clone())
            .unwrap_or_default();
        if status.stage.is_empty() {
            status.stage = "idle".into();
        }
        status
    }

    pub(crate) fn clear_for_channel_change(&self, chosen: &str) {
        self.channel_generation.fetch_add(1, Ordering::SeqCst);
        if let Ok(mut catalog) = self.catalog.lock() {
            catalog.clear();
        }
        if let Ok(mut ch) = self.catalog_channel.lock() {
            *ch = Some(chosen.to_owned());
        }
        if let Ok(mut err) = self.catalog_error.lock() {
            *err = None;
        }
        if let Ok(mut mlx) = self.mlx_catalog.lock() {
            *mlx = None;
        }
        if let Ok(mut ch) = self.mlx_catalog_channel.lock() {
            *ch = Some(chosen.to_owned());
        }
    }

    pub(crate) fn catalog_for_channel(&self, active_channel: &str) -> Vec<VerifiedCatalogEntry> {
        let matches_channel = self
            .catalog_channel
            .lock()
            .ok()
            .is_some_and(|ch| ch.as_deref().unwrap_or("beta") == active_channel);
        if !matches_channel {
            return Vec::new();
        }
        self.catalog
            .lock()
            .map(|guard| guard.clone())
            .unwrap_or_default()
    }

    pub(crate) fn set_catalog_for_channel(
        &self,
        feed_channel: &str,
        entries: Vec<VerifiedCatalogEntry>,
    ) {
        if let Ok(mut ch) = self.catalog_channel.lock() {
            *ch = Some(feed_channel.to_owned());
        }
        if let Ok(mut catalog) = self.catalog.lock() {
            *catalog = entries;
        }
        if let Ok(mut err) = self.catalog_error.lock() {
            *err = None;
        }
    }

    pub(crate) fn mlx_catalog_for_channel(
        &self,
        active_channel: &str,
    ) -> Option<VerifiedMlxCatalogEntry> {
        let matches_channel = self
            .mlx_catalog_channel
            .lock()
            .ok()
            .is_some_and(|ch| ch.as_deref().unwrap_or("beta") == active_channel);
        if !matches_channel {
            return None;
        }
        self.mlx_catalog.lock().ok().and_then(|guard| guard.clone())
    }

    pub(crate) fn set_mlx_catalog_for_channel(
        &self,
        feed_channel: &str,
        entry: Option<VerifiedMlxCatalogEntry>,
    ) {
        if let Ok(mut ch) = self.mlx_catalog_channel.lock() {
            *ch = Some(feed_channel.to_owned());
        }
        if let Ok(mut slot) = self.mlx_catalog.lock() {
            *slot = entry;
        }
    }
}

pub(crate) fn effective_bundled_backend(config: &UpdateConfig) -> String {
    if !config.backend.is_empty() {
        config.backend.clone()
    } else {
        default_bundled_backend(std::env::consts::OS, std::env::consts::ARCH).into()
    }
}

/// The bundled engine's backend when the build names none: Metal on Apple silicon; the
/// processor everywhere else, the Intel Mac edition included (it never runs on MPS).
pub(crate) fn default_bundled_backend(os: &str, arch: &str) -> &'static str {
    if os == "macos" && arch == "aarch64" {
        "mps"
    } else {
        "cpu"
    }
}

fn backend_sort_rank(backend: &str) -> (u8, &str) {
    let rank = match backend {
        "cuda" => 0,
        "cuda12" => 1,
        "rocm" => 2,
        "xpu" => 3,
        "directml" => 4,
        "qnn" => 5,
        "mps" => 6,
        "cpu" => 7,
        _ => 8,
    };
    (rank, backend)
}

/// The engine backends a build for `os`/`arch` can run. On macOS that follows the processor:
/// Metal on Apple silicon, the processor in the Intel Mac edition (`darwin-x86_64-cpu-native`),
/// so an Intel Mac is never offered an arm64 Metal engine and Apple silicon never a CPU one.
pub(crate) fn backend_supported_on_os(os: &str, arch: &str, backend: &str) -> bool {
    match os {
        "windows" => matches!(
            backend,
            // ROCm and XPU are the AMD and Intel Labs editions.
            "cpu" | "directml" | "cuda" | "rocm" | "xpu" | "qnn"
        ),
        "linux" => matches!(backend, "cpu" | "cuda" | "cuda12" | "rocm" | "xpu"),
        "macos" => backend == default_bundled_backend(os, arch),
        _ => backend == "cpu",
    }
}

fn normalized_manifest_backend(value: &str) -> AppResult<String> {
    match value {
        "CUDA" => Ok("cuda".into()),
        "CUDA12" => Ok("cuda12".into()),
        "ROCM" => Ok("rocm".into()),
        "XPU" => Ok("xpu".into()),
        "DIRECTML" => Ok("directml".into()),
        "QNN" => Ok("qnn".into()),
        "CPU" => Ok("cpu".into()),
        "MPS" => Ok("mps".into()),
        _ => Err(invalid("Unsupported engine payload backend")),
    }
}

fn infer_backend_from_id(id: &str) -> Option<String> {
    for backend in [
        "cuda", "cuda12", "rocm", "xpu", "directml", "qnn", "mps", "cpu",
    ] {
        if id.contains(&format!("-{backend}-")) {
            return Some(backend.into());
        }
    }
    None
}

#[cfg(test)]
thread_local! {
    static FREE_SPACE_OVERRIDE: std::cell::Cell<Option<u64>> = const { std::cell::Cell::new(None) };
}

fn available_space(path: &Path) -> AppResult<u64> {
    #[cfg(test)]
    if let Some(bytes) = FREE_SPACE_OVERRIDE.with(|cell| cell.get()) {
        return Ok(bytes);
    }
    Ok(crate::free_space::available(path)?)
}

fn ensure_not_managed_or_busy(state: &AppState) -> AppResult<()> {
    crate::distribution::require_direct_updates()?;
    if state.updates.busy.load(Ordering::SeqCst) || state.updates.installing.load(Ordering::SeqCst)
    {
        return Err(invalid("An app update operation is already running"));
    }
    Ok(())
}

fn ensure_no_running_jobs(state: &AppState) -> AppResult<()> {
    let active = {
        let runtime = lock(&state.runtime)?;
        !runtime.active_job_id.is_empty() || !runtime.active_batch_job_ids.is_empty()
    };
    if active || lock(&state.database)?.has_inflight_jobs()? {
        return Err(invalid(
            "Finish or cancel active jobs before changing the inference engine",
        ));
    }
    Ok(())
}

pub(crate) fn is_allowed_feed_or_download_url(url: &Url, config: &UpdateConfig) -> bool {
    if url.host_str().is_none() {
        return false;
    }
    if url.scheme() == "https" {
        return true;
    }
    (cfg!(debug_assertions) || cfg!(test))
        && config.feed.starts_with("http://127.0.0.1:")
        && url.scheme() == "http"
        && url.host_str() == Some("127.0.0.1")
}

fn http_client(config: &UpdateConfig) -> AppResult<reqwest::Client> {
    let owned = config.clone();
    let policy = reqwest::redirect::Policy::custom(move |attempt| {
        if attempt.previous().len() >= 10 || !is_allowed_feed_or_download_url(attempt.url(), &owned)
        {
            attempt.stop()
        } else {
            attempt.follow()
        }
    });
    Ok(reqwest::Client::builder()
        .user_agent(concat!("LocalSR/", env!("CARGO_PKG_VERSION")))
        .connect_timeout(Duration::from_secs(15))
        .timeout(Duration::from_secs(3600))
        .redirect(policy)
        .build()?)
}

pub(crate) async fn fetch_feed_json(
    config: &UpdateConfig,
    feed_channel: &str,
) -> AppResult<serde_json::Value> {
    if !matches!(feed_channel, "stable" | "beta") {
        return Err(invalid("Unknown update channel"));
    }
    if !config.enabled() {
        return Err(invalid(
            "Signed updates have not been configured for this build",
        ));
    }
    let urls = config.feed_urls(feed_channel)?;
    for url in &urls {
        if !is_allowed_feed_or_download_url(url, config) {
            return Err(invalid("Update feeds require HTTPS"));
        }
    }
    let client = http_client(config)?;
    for url in &urls {
        let Ok(response) = client
            .get(url.clone())
            .timeout(Duration::from_secs(30))
            .send()
            .await
        else {
            continue;
        };
        if !is_allowed_feed_or_download_url(response.url(), config) {
            return Err(invalid("Update feed redirect left HTTPS"));
        }
        let Ok(response) = response.error_for_status() else {
            continue;
        };
        let Ok(bytes) = response.bytes().await else {
            continue;
        };
        if let Ok(parsed) = serde_json::from_slice::<serde_json::Value>(&bytes) {
            return Ok(parsed);
        }
    }
    Err(updates::unreachable_feed_error(updates::feed_host_labels(
        &urls,
    )))
}

/// Extract and signature-verify all engine packages of the feed for `os`/`arch` and
/// `config.kind` (`native` for the .deb, which has no entries of its own). Unlike app
/// updates, entries for any backend of this OS/arch are listed, and
/// `version == installed_version` is accepted alongside newer versions.
pub(crate) fn parse_feed_engines_for(
    raw_json: &serde_json::Value,
    config: &UpdateConfig,
    feed_channel: &str,
    installed_version: &str,
    os: &str,
    arch: &str,
) -> AppResult<Vec<VerifiedCatalogEntry>> {
    let config = &config.feed_config();
    let feed_version = raw_json["version"]
        .as_str()
        .ok_or_else(|| invalid("Update feed is missing a release version"))?;
    let platforms = raw_json["platforms"]
        .as_object()
        .ok_or_else(|| invalid("Update feed is missing platform entries"))?;
    let feed_os = if os == "macos" { "darwin" } else { os };
    let prefix = format!("{feed_os}-{arch}-");
    let suffix = format!("-{}", config.kind);
    let mut entries = Vec::new();
    for (target_key, entry) in platforms {
        let Some(rest) = target_key.strip_prefix(&prefix) else {
            continue;
        };
        let Some(backend) = rest.strip_suffix(&suffix) else {
            continue;
        };
        if backend.is_empty()
            || !backend
                .bytes()
                .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit())
            || !backend_supported_on_os(os, arch, backend)
        {
            continue;
        }
        let localsr = &entry["localsr"];
        if localsr.is_null() {
            continue;
        }
        let contract: ReleaseContract = serde_json::from_value(localsr.clone())?;
        if contract.protocol != PROTOCOL_VERSION {
            continue;
        }
        validate_contract_for_backend(
            config,
            backend,
            feed_channel,
            feed_version,
            &contract,
            true,
        )?;
        verify_statement_for_entry(
            config,
            target_key,
            backend,
            feed_channel,
            feed_version,
            installed_version,
            &contract,
            false,
        )?;
        let Some(engine) = contract.engine else {
            continue;
        };
        let size = engine
            .downloads()
            .try_fold(0u64, |acc, file| acc.checked_add(file.size))
            .ok_or_else(|| invalid("Engine package size overflow"))?;
        entries.push(VerifiedCatalogEntry {
            backend: backend.to_string(),
            engine_id: contract.engine_id,
            version: feed_version.to_string(),
            size,
            manifest_url: engine.manifest.url.clone(),
            engine,
        });
    }
    entries.sort_by(|a, b| backend_sort_rank(&a.backend).cmp(&backend_sort_rank(&b.backend)));
    Ok(entries)
}

/// Read the engine catalog from `raw_json`; returns the entries it now holds, or None when
/// the feed could not be read.
pub(crate) fn update_catalog_from_feed(
    state: &AppState,
    raw_json: &serde_json::Value,
    config: &UpdateConfig,
    feed_channel: &str,
    installed_version: &str,
) -> Option<Vec<VerifiedCatalogEntry>> {
    match parse_feed_engines_for(
        raw_json,
        config,
        feed_channel,
        installed_version,
        std::env::consts::OS,
        std::env::consts::ARCH,
    ) {
        Ok(entries) => {
            if channel(state) == feed_channel {
                state
                    .engines
                    .set_catalog_for_channel(feed_channel, entries.clone());
                if let Ok(mlx_entry) = parse_feed_mlx_component_for(
                    raw_json,
                    config,
                    feed_channel,
                    installed_version,
                    std::env::consts::OS,
                    std::env::consts::ARCH,
                ) {
                    state
                        .engines
                        .set_mlx_catalog_for_channel(feed_channel, mlx_entry);
                }
            }
            Some(entries)
        }
        Err(error) => {
            if channel(state) == feed_channel {
                if let Ok(mut err) = state.engines.catalog_error.lock() {
                    *err = Some(error.to_string());
                }
            }
            None
        }
    }
}

pub(crate) fn list_installed_engines_for(
    paths: &AppPaths,
    config: &UpdateConfig,
    bundled_path: Option<&Path>,
    os: &str,
    arch: &str,
) -> Vec<InstalledEngine> {
    list_installed_engines_with(
        paths,
        config,
        bundled_path,
        os,
        arch,
        updates::quick_verify_engine_files,
    )
}

/// `list_installed_engines_for` for the window's snapshot, with the checks of an unchanged
/// install reused (`updates::quick_verify_engine_files_for_display`). Switching the engine and
/// importing decide on `list_installed_engines_for`.
pub(crate) fn list_installed_engines_for_display(
    paths: &AppPaths,
    config: &UpdateConfig,
    bundled_path: Option<&Path>,
    os: &str,
    arch: &str,
) -> Vec<InstalledEngine> {
    list_installed_engines_with(
        paths,
        config,
        bundled_path,
        os,
        arch,
        updates::quick_verify_engine_files_for_display,
    )
}

fn list_installed_engines_with(
    paths: &AppPaths,
    config: &UpdateConfig,
    bundled_path: Option<&Path>,
    os: &str,
    arch: &str,
    verify: fn(&Path, &str, &EngineMeta) -> bool,
) -> Vec<InstalledEngine> {
    let managed_by_store = crate::distribution::managed_by_store();
    let active_id =
        updates::active_engine_id_with(paths, managed_by_store, &config.engine_id, verify);
    let selected_id = fs::read_to_string(paths.next_root.join("active-engine.txt"))
        .ok()
        .map(|raw| raw.trim().to_owned());
    let bundled_backend = effective_bundled_backend(config);
    let mut installed = Vec::new();
    let engines_root = paths.next_root.join("engines");
    if let Ok(entries) =
        updates::real_engine_directory(&engines_root).and_then(|()| fs::read_dir(&engines_root))
    {
        let mut dirs: Vec<_> = entries.flatten().collect();
        dirs.sort_by_key(|entry| entry.file_name());
        for entry in dirs {
            if updates::real_engine_directory(&entry.path()).is_err() {
                continue;
            }
            let id = entry.file_name().to_string_lossy().into_owned();
            if !safe_id(&id) {
                continue;
            }
            let executable = engine_executable_path_for_os(&paths.next_root, &id, os);
            let meta = read_engine_meta(&paths.next_root, &id);
            let verified = executable.is_some()
                && meta.as_ref().is_some_and(|meta| {
                    engine_meta_valid_for_host(meta, os, arch)
                        && meta.id == id
                        && updates::engine_update_matches_host(&entry.path())
                        && verify(&paths.next_root, &id, meta)
                });
            let backend = meta
                .filter(|meta| meta.id == id)
                .map(|meta| meta.backend)
                .or_else(|| (id == config.engine_id).then(|| config.backend.clone()))
                .or_else(|| infer_backend_from_id(&id));
            let Some(backend) = backend else { continue };
            let awaiting = !verified
                && updates::engine_awaits_file_list(
                    &paths.next_root,
                    &id,
                    &config.engine_id,
                    os,
                    arch,
                );
            installed.push(InstalledEngine {
                active: verified && active_id.as_deref() == Some(id.as_str()),
                selected: awaiting && selected_id.as_deref() == Some(id.as_str()),
                id,
                backend,
                bundled: false,
                path: executable
                    .map(|path| path.to_string_lossy().into_owned())
                    .unwrap_or_default(),
                needs_reinstall: !verified && !awaiting,
                awaiting_file_list: awaiting,
                file_list_error: None,
            });
        }
    }
    let bundled_id = if config.engine_id.is_empty() {
        "bundled".to_string()
    } else {
        config.engine_id.clone()
    };
    let has_bundled_binary = bundled_path.is_some();
    if (has_bundled_binary || cfg!(debug_assertions))
        && !installed
            .iter()
            .any(|item| item.id == bundled_id && item.usable())
    {
        installed.push(InstalledEngine {
            id: bundled_id,
            backend: bundled_backend,
            bundled: true,
            needs_reinstall: false,
            awaiting_file_list: false,
            file_list_error: None,
            selected: false,
            active: active_id.is_none(),
            path: bundled_path
                .map(|path| path.to_string_lossy().into_owned())
                .unwrap_or_default(),
        });
    }
    installed.sort_by(|a, b| {
        backend_sort_rank(&a.backend)
            .cmp(&backend_sort_rank(&b.backend))
            .then_with(|| a.id.cmp(&b.id))
    });
    installed
}

pub(crate) fn snapshot_for(
    state: &AppState,
    config: &UpdateConfig,
    recommendation: EngineRecommendation,
) -> EngineManagerSnapshot {
    let managed_by_store = crate::distribution::managed_by_store();
    let bundled_path = state
        .bundled_engine_path
        .lock()
        .ok()
        .and_then(|guard| guard.clone());
    let mut installed = list_installed_engines_for_display(
        &state.paths,
        config,
        bundled_path.as_deref(),
        std::env::consts::OS,
        std::env::consts::ARCH,
    );
    let host = updates::HostEngine {
        compiled_id: &config.engine_id,
        backend: &config.backend,
        os: std::env::consts::OS,
        arch: std::env::consts::ARCH,
        store: managed_by_store,
        cuda_fallback: recommendation.cuda_fallback(),
    };
    let cuda_blocked = host.cuda_fallback.is_some();
    let worker_choice = state.worker.failed_engines.lock().ok().and_then(|failed| {
        updates::worker_engine_choice_for_display(
            &state.paths,
            bundled_path.clone(),
            &failed,
            &host,
        )
    });
    if cuda_blocked {
        // Keep installed CUDA visible for removal, with no active badge or repair offer.
        for engine in installed
            .iter_mut()
            .filter(|item| !host.allows_backend(&item.backend))
        {
            engine.active = false;
            engine.selected = false;
        }
    }
    if let Some((_, Some(id))) = &worker_choice {
        for engine in &mut installed {
            engine.active = !engine.bundled && engine.id == *id;
        }
    }
    show_file_list_errors(state, &mut installed);
    let bundled_backend = effective_bundled_backend(config);
    let bundled_available = host.compatible_bundle(bundled_path.clone()).is_some();
    let use_bundled = state.worker.use_bundled_fallback.load(Ordering::SeqCst)
        || matches!(worker_choice, Some((_, None)));
    if use_bundled && host.allows_backend(&bundled_backend) {
        for engine in &mut installed {
            engine.active = engine.bundled;
            if !engine.bundled
                && updates::bundled_supersedes_installed_engine(
                    &state.paths,
                    &host,
                    bundled_available,
                    &engine.id,
                    env!("CARGO_PKG_VERSION"),
                )
            {
                engine.selected = false;
            }
        }
        if !installed.iter().any(|engine| engine.bundled) {
            installed.push(InstalledEngine {
                id: "bundled".into(),
                backend: bundled_backend.clone(),
                bundled: true,
                needs_reinstall: false,
                awaiting_file_list: false,
                file_list_error: None,
                selected: false,
                active: true,
                path: bundled_path
                    .as_ref()
                    .map(|path| path.to_string_lossy().into_owned())
                    .unwrap_or_default(),
            });
        }
    }
    let (active_backend, active_engine_id) = installed
        .iter()
        .find(|item| item.active)
        .map(|item| (item.backend.clone(), item.id.clone()))
        .unwrap_or_else(|| {
            if cuda_blocked {
                return (String::new(), String::new());
            }
            (
                bundled_backend.clone(),
                if config.engine_id.is_empty() {
                    "bundled".into()
                } else {
                    config.engine_id.clone()
                },
            )
        });
    let catalog_entries: Vec<EngineCatalogEntry> = state
        .engines
        .catalog_for_channel(&channel(state))
        .iter()
        .filter(|entry| host.allows_backend(&entry.backend))
        .map(|entry| EngineCatalogEntry {
            backend: entry.backend.clone(),
            engine_id: entry.engine_id.clone(),
            version: entry.version.clone(),
            size: entry.size,
            manifest_url: entry.manifest_url.clone(),
            parts_count: entry.engine.parts.len(),
            installed: installed
                .iter()
                .any(|item| item.id == entry.engine_id && item.usable()),
            active: active_engine_id == entry.engine_id,
        })
        .collect();
    let catalog_error = state
        .engines
        .catalog_error
        .lock()
        .ok()
        .and_then(|guard| guard.clone());
    let mlx_component =
        mlx_component_snapshot_for(state, config, std::env::consts::OS, std::env::consts::ARCH);
    let offer_after_move =
        engine_after_move(&state.paths.next_root).filter(|backend| host.allows_backend(backend));
    EngineManagerSnapshot {
        supported: !managed_by_store && !cfg!(target_os = "macos"),
        managed_by_store,
        configured: config.enabled(),
        active_backend,
        active_engine_id,
        bundled_backend,
        installed,
        recommendation,
        catalog: catalog_entries,
        catalog_error,
        download: state.engines.snapshot_status(),
        offer_after_move,
        mlx_component,
    }
}

/// The file that names the kind of graphics engine (`cuda`, `rocm`, `xpu`, `directml`) a portable
/// copy's data folder brought from another version of LocalSR.
const ENGINE_AFTER_MOVE: &str = "engine-after-move.txt";

fn graphics_backend(backend: &str) -> bool {
    matches!(backend, "cuda" | "cuda12" | "rocm" | "xpu" | "directml")
}

/// The first start of this version on a portable copy's data folder that another version
/// used: the user unpacked a new zip and moved `LocalSR-Data` into it. A graphics engine
/// that folder brought belongs to the other version. An in-app update brings the matching
/// engine with the app; a portable copy offers it in the window instead, as the first start
/// offers one, and meanwhile keeps the engine it has where this version can run it. The
/// engine this build was made for, by its id, already is the matching one.
pub(crate) fn note_engine_after_move(paths: &AppPaths, config: &UpdateConfig) {
    let next_root = &paths.next_root;
    let backend = fs::read_to_string(next_root.join("active-engine.txt"))
        .ok()
        .map(|id| id.trim().to_owned())
        .filter(|id| safe_id(id) && *id != config.engine_id)
        .and_then(|id| {
            read_engine_meta(next_root, &id)
                .filter(|meta| meta.id == id)
                .map(|meta| meta.backend)
                .or_else(|| infer_backend_from_id(&id))
        })
        .filter(|backend| graphics_backend(backend));
    let file = next_root.join(ENGINE_AFTER_MOVE);
    let written = match backend {
        Some(backend) => update_storage::write_atomic(&file, backend.as_bytes()),
        None => match fs::remove_file(&file) {
            Err(error) if error.kind() != std::io::ErrorKind::NotFound => Err(error.into()),
            _ => Ok(()),
        },
    };
    if let Err(error) = written {
        eprintln!("LocalSR could not note the engine of the moved data folder: {error}");
    }
}

/// The kind of engine `note_engine_after_move` noted, while its offer stands.
pub(crate) fn engine_after_move(next_root: &Path) -> Option<String> {
    fs::read_to_string(next_root.join(ENGINE_AFTER_MOVE))
        .ok()
        .map(|backend| backend.trim().to_owned())
        .filter(|backend| graphics_backend(backend))
}

/// The offer ends when an engine of its kind is installed (`backend`), or when the user
/// turns it down (None).
pub(crate) fn end_engine_after_move(next_root: &Path, backend: Option<&str>) {
    if backend.is_none_or(|backend| engine_after_move(next_root).as_deref() == Some(backend)) {
        let _ = fs::remove_file(next_root.join(ENGINE_AFTER_MOVE));
    }
}

fn publish_engine_status(state: &AppState, app: Option<&AppHandle>, status: &EngineDownloadStatus) {
    #[cfg(test)]
    {
        state
            .engines
            .status_history
            .lock()
            .unwrap()
            .push(status.clone());
        if matches!(status.stage.as_str(), "error" | "cancelled" | "installed") {
            state
                .engines
                .terminal_events
                .lock()
                .unwrap()
                .push(status.clone());
        }
    }
    if let Ok(mut stored) = state.engines.status.lock() {
        *stored = status.clone();
    }
    if let Some(app) = app {
        let _ = app.emit("engine-status", status.clone());
    }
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
    let (Ok(start), Ok(end), Ok(total)) = (
        start.parse::<u64>(),
        end.parse::<u64>(),
        total.parse::<u64>(),
    ) else {
        return false;
    };
    start == offset && end >= start && end < expected_size && total == expected_size
}

fn file_on_disk_progress(directory: &Path, file: &DownloadFile) -> u64 {
    if !safe_file_name(&file.name) {
        return 0;
    }
    let destination = directory.join(&file.name);
    if destination.is_file() && fs::metadata(&destination).is_ok_and(|m| m.len() == file.size) {
        return file.size;
    }
    let partial = directory.join(format!("{}.part", file.name));
    if fs::symlink_metadata(&partial).is_ok_and(|m| !m.file_type().is_symlink() && m.is_file()) {
        let len = fs::metadata(&partial).map(|m| m.len()).unwrap_or(0);
        if len <= file.size {
            return len;
        }
    }
    0
}

/// Download a file into `<name>.part` in `directory` with HTTP Range resume, verify
/// size, SHA-256 and minisign signature on completion, and atomically rename into place.
/// Leaves `.part` intact on cancellation or transient connection loss so a later run resumes.
pub(crate) async fn download_file_resumable(
    file: &DownloadFile,
    directory: &Path,
    config: &UpdateConfig,
    cancel: &AtomicBool,
    on_progress: &mut impl FnMut(i64),
) -> AppResult<()> {
    if !safe_file_name(&file.name) {
        return Err(invalid("Unsafe engine download filename"));
    }
    let url: Url = file
        .url
        .parse()
        .map_err(|e| invalid(format!("Invalid engine download URL: {e}")))?;
    if !is_allowed_feed_or_download_url(&url, config) {
        return Err(invalid("Engine downloads require HTTPS"));
    }
    let destination = directory.join(&file.name);
    if destination.is_file() && verify_file(&destination, file, &config.public_key).is_ok() {
        return Ok(());
    }
    let partial = directory.join(format!("{}.part", file.name));
    if fs::symlink_metadata(&partial).is_ok_and(|m| m.file_type().is_symlink()) {
        let _ = fs::remove_file(&partial);
    }
    let mut offset = fs::metadata(&partial).map(|m| m.len()).unwrap_or(0);
    if offset > file.size {
        let _ = fs::remove_file(&partial);
        on_progress(-(offset as i64));
        offset = 0;
    } else if offset == file.size {
        if verify_file(&partial, file, &config.public_key).is_ok() {
            fs::rename(&partial, &destination)?;
            return Ok(());
        }
        let _ = fs::remove_file(&partial);
        on_progress(-(offset as i64));
        offset = 0;
    }
    if cancel.load(Ordering::SeqCst) {
        return Err(invalid("Engine download cancelled"));
    }
    let client = http_client(config)?;
    let mut request = client.get(url);
    if offset > 0 {
        request = request.header(header::RANGE, format!("bytes={offset}-"));
    }
    let send_future = request.send();
    tokio::pin!(send_future);
    let response = loop {
        if cancel.load(Ordering::SeqCst) {
            return Err(invalid("Engine download cancelled"));
        }
        match tokio::time::timeout(Duration::from_millis(200), &mut send_future).await {
            Err(_) => continue,
            Ok(response) => break response?,
        }
    };
    if !is_allowed_feed_or_download_url(response.url(), config) {
        return Err(invalid("Engine download redirect left HTTPS"));
    }
    let status = response.status();
    let resume = offset > 0 && status == StatusCode::PARTIAL_CONTENT;
    if resume {
        let valid_range = response
            .headers()
            .get(header::CONTENT_RANGE)
            .and_then(|value| value.to_str().ok())
            .is_some_and(|value| valid_content_range(value, offset, file.size));
        if !valid_range {
            let _ = fs::remove_file(&partial);
            return Err(invalid("Engine server returned an invalid resume range"));
        }
    } else if status == StatusCode::RANGE_NOT_SATISFIABLE {
        let _ = fs::remove_file(&partial);
        return Err(invalid("Engine server rejected the resume offset"));
    } else if !status.is_success() {
        return Err(invalid(format!("Engine server returned HTTP {status}")));
    }

    let mut current_size = if resume {
        offset
    } else {
        if offset > 0 {
            on_progress(-(offset as i64));
        }
        0
    };
    let mut output = if resume {
        OpenOptions::new().append(true).open(&partial)?
    } else {
        let _ = fs::remove_file(&partial);
        OpenOptions::new()
            .write(true)
            .create_new(true)
            .open(&partial)?
    };
    let mut stream = response.bytes_stream();
    loop {
        if cancel.load(Ordering::SeqCst) {
            output.sync_all()?;
            return Err(invalid("Engine download cancelled"));
        }
        let next = tokio::time::timeout(Duration::from_millis(200), stream.next()).await;
        let chunk = match next {
            Err(_) => continue,
            Ok(None) => break,
            Ok(Some(chunk)) => chunk.inspect_err(|_| {
                let _ = output.sync_all();
            })?,
        };
        current_size = current_size.saturating_add(chunk.len() as u64);
        if current_size > file.size {
            drop(output);
            let _ = fs::remove_file(&partial);
            return Err(invalid("Engine download exceeded its declared size"));
        }
        output.write_all(&chunk)?;
        on_progress(chunk.len() as i64);
    }
    output.sync_all()?;
    drop(output);
    if current_size != file.size {
        return Err(invalid(format!(
            "Engine download ended at {current_size} of {} bytes",
            file.size
        )));
    }
    if let Err(error) = verify_file(&partial, file, &config.public_key) {
        let _ = fs::remove_file(&partial);
        return Err(error);
    }
    fs::rename(&partial, &destination)?;
    Ok(())
}

pub(crate) async fn refresh_engine_catalog_in(
    state: &Arc<AppState>,
    app: Option<&AppHandle>,
    config: &UpdateConfig,
    feed_channel: Option<&str>,
    installed_version: &str,
) -> AppResult<Vec<EngineCatalogEntry>> {
    crate::distribution::require_direct_updates()?;
    if !lock(&state.settings)?.privacy_choice_made {
        return Err(invalid("Choose update privacy settings first"));
    }
    let chosen_channel = feed_channel
        .map(str::to_owned)
        .unwrap_or_else(|| channel(state));
    let gen_before = state.engines.channel_generation.load(Ordering::SeqCst);
    let feed_json = fetch_feed_json(config, &chosen_channel).await?;
    let parsed = parse_feed_engines_for(
        &feed_json,
        config,
        &chosen_channel,
        installed_version,
        std::env::consts::OS,
        std::env::consts::ARCH,
    )?;
    if state.engines.channel_generation.load(Ordering::SeqCst) == gen_before
        && channel(state) == chosen_channel
    {
        state
            .engines
            .set_catalog_for_channel(&chosen_channel, parsed.clone());
        if let Ok(mlx_entry) = parse_feed_mlx_component_for(
            &feed_json,
            config,
            &chosen_channel,
            installed_version,
            std::env::consts::OS,
            std::env::consts::ARCH,
        ) {
            state
                .engines
                .set_mlx_catalog_for_channel(&chosen_channel, mlx_entry);
        }
        anchor_from_catalog(state, app, config, &parsed).await;
    }
    let snapshot = snapshot_for(
        state,
        config,
        gpu_notice::engine_recommendation_now().clone(),
    );
    if let Some(app) = app {
        emit_state_changed(app);
    }
    Ok(snapshot.catalog)
}

#[tauri::command]
pub async fn refresh_engine_catalog(
    state: State<'_, Arc<AppState>>,
    app: AppHandle,
    channel: Option<String>,
) -> AppResult<Vec<EngineCatalogEntry>> {
    let config = UpdateConfig::load();
    let version = app.package_info().version.to_string();
    refresh_engine_catalog_in(&state, Some(&app), &config, channel.as_deref(), &version).await
}

pub(crate) async fn install_engine_in(
    state: &Arc<AppState>,
    app: Option<&AppHandle>,
    config: &UpdateConfig,
    backend: &str,
    installed_version: &str,
    handshake: impl FnOnce(&Path) -> AppResult<()> + Send + 'static,
) -> AppResult<()> {
    install_engine_for(
        state,
        app,
        config,
        backend,
        installed_version,
        std::env::consts::OS,
        std::env::consts::ARCH,
        handshake,
    )
    .await
}

#[allow(clippy::too_many_arguments)]
pub(crate) async fn install_engine_for(
    state: &Arc<AppState>,
    app: Option<&AppHandle>,
    config: &UpdateConfig,
    backend: &str,
    installed_version: &str,
    os: &str,
    arch: &str,
    handshake: impl FnOnce(&Path) -> AppResult<()> + Send + 'static,
) -> AppResult<()> {
    ensure_not_managed_or_busy(state)?;
    if !lock(&state.settings)?.privacy_choice_made {
        return Err(invalid("Choose update privacy settings first"));
    }
    ensure_no_running_jobs(state)?;
    let _busy = updates::acquire_engine_exclusive(state)?;
    state.engines.cancel.store(false, Ordering::SeqCst);

    gpu_notice::ensure_engine_supported(backend)?;
    if !backend_supported_on_os(os, arch, backend) {
        return Err(invalid(format!(
            "The {backend} engine is not available on this platform"
        )));
    }

    let install_channel = channel(state);
    let gen_before = state.engines.channel_generation.load(Ordering::SeqCst);
    let entry = {
        let existing = state
            .engines
            .catalog_for_channel(&install_channel)
            .into_iter()
            .find(|item| item.backend == backend);
        match existing {
            Some(entry) => entry,
            None => {
                let feed_json = fetch_feed_json(config, &install_channel).await?;
                if state.engines.channel_generation.load(Ordering::SeqCst) != gen_before
                    || channel(state) != install_channel
                {
                    return Err(invalid("Update channel changed during engine installation"));
                }
                let parsed = parse_feed_engines_for(
                    &feed_json,
                    config,
                    &install_channel,
                    installed_version,
                    os,
                    arch,
                )?;
                let found = parsed
                    .iter()
                    .find(|item| item.backend == backend)
                    .cloned()
                    .ok_or_else(|| {
                        invalid(format!("No {backend} engine package found in the feed"))
                    })?;
                state
                    .engines
                    .set_catalog_for_channel(&install_channel, parsed);
                found
            }
        }
    };

    let engine = entry.engine.clone();
    let engine_id = entry.engine_id.clone();
    let cache_dir = state
        .paths
        .next_root
        .join("updates")
        .join("engine-cache")
        .join(&engine_id);
    fs::create_dir_all(&cache_dir)?;

    let delta_eligible = engine.has_delta_store();
    let already_present = if delta_eligible {
        file_on_disk_progress(&cache_dir, &engine.manifest)
            .saturating_add(
                engine
                    .files
                    .as_ref()
                    .map_or(0, |file| file_on_disk_progress(&cache_dir, file)),
            )
            .saturating_add(
                engine
                    .chunks
                    .as_ref()
                    .map_or(0, |file| file_on_disk_progress(&cache_dir, file)),
            )
    } else {
        engine
            .downloads()
            .map(|file| file_on_disk_progress(&cache_dir, file))
            .sum::<u64>()
    };
    let total = entry.size;
    let remaining_download = total.saturating_sub(already_present);
    if !delta_eligible {
        require_space(
            available_space(&cache_dir)?,
            remaining_download
                .checked_add(256 * 1024 * 1024)
                .ok_or_else(|| invalid("Engine download size overflow"))?,
        )?;
    }

    let initial_status = EngineDownloadStatus {
        stage: "downloading".into(),
        backend: backend.into(),
        engine_id: engine_id.clone(),
        downloaded: already_present,
        total,
        error: None,
    };
    publish_engine_status(state, app, &initial_status);
    let progress_state = Arc::new(Mutex::new((initial_status, std::time::Instant::now())));

    let record_progress = {
        let progress_state = progress_state.clone();
        move |delta: i64| {
            let mut guard = progress_state.lock().unwrap_or_else(|e| e.into_inner());
            let (st, last_emit) = &mut *guard;
            if delta >= 0 {
                st.downloaded = st.downloaded.saturating_add(delta as u64).min(st.total);
            } else {
                st.downloaded = st.downloaded.saturating_sub((-delta) as u64);
            }
            if last_emit.elapsed() >= Duration::from_millis(100) || st.downloaded >= st.total {
                publish_engine_status(state, app, st);
                *last_emit = std::time::Instant::now();
            }
        }
    };

    let result = async {
        let download_result = async {
            let mut on_progress = |delta: i64| record_progress(delta);

            download_file_resumable(
                &engine.manifest,
                &cache_dir,
                config,
                &state.engines.cancel,
                &mut on_progress,
            )
            .await?;
            let manifest_bytes = updates::read_verified(
                &cache_dir.join(&engine.manifest.name),
                &engine.manifest,
                &config.public_key,
            )?;
            let parsed_manifest = engine_payload::parse_manifest(&manifest_bytes)?;
            if parsed_manifest.schema_version == 2
                && (normalized_manifest_backend(&parsed_manifest.backend)? != backend
                    || parsed_manifest.os.as_deref() != Some(os)
                    || parsed_manifest.arch.as_deref() != Some(arch)
                    || parsed_manifest.protocol_version != Some(PROTOCOL_VERSION)
                    || parsed_manifest.engine_id.as_deref() != Some(engine_id.as_str()))
            {
                return Err(invalid(
                    "Engine payload manifest metadata does not match this platform or engine",
                ));
            }
            let list_file = engine.file_list()?;
            download_file_resumable(
                list_file,
                &cache_dir,
                config,
                &state.engines.cancel,
                &mut on_progress,
            )
            .await?;
            let list = crate::engine_files::EngineFileList::verify(
                &updates::read_verified(
                    &cache_dir.join(&list_file.name),
                    list_file,
                    &config.public_key,
                )?,
                &list_file.signature,
                &config.public_key,
            )?;
            if !list.names(&engine_id, os, arch) || !list.describes(&parsed_manifest) {
                return Err(invalid(
                    "The engine file list does not belong to this engine package or host",
                ));
            }
            let delta_build_dir = cache_dir.join("delta-build").join("engine");
            let mut built_with_delta = false;
            let mut had_delta_attempt = false;
            if let Some(chunks_file) = engine.chunks.as_ref().filter(|_| engine.has_delta_store()) {
                had_delta_attempt = true;
                let meta_bytes = engine
                    .manifest
                    .size
                    .saturating_add(list_file.size)
                    .saturating_add(chunks_file.size);
                let delta_attempt: AppResult<()> = async {
                    download_file_resumable(
                        chunks_file,
                        &cache_dir,
                        config,
                        &state.engines.cancel,
                        &mut on_progress,
                    )
                    .await?;
                    let index_bytes = updates::read_verified(
                        &cache_dir.join(&chunks_file.name),
                        chunks_file,
                        &config.public_key,
                    )?;
                    let bundled_dir = lock(&state.bundled_engine_path).ok().and_then(|p| {
                        p.as_ref()
                            .and_then(|exe| exe.parent().map(Path::to_path_buf))
                    });
                    let local_sources = updates::collect_local_engine_sources(
                        &state.paths.next_root,
                        config,
                        bundled_dir.as_deref(),
                    );
                    let delta_cache = cache_dir.join("delta-cache");
                    let stop = Arc::new(AtomicBool::new(false));
                    let policy = updates::delta_fetch_policy(config);
                    let progress_for_plan = progress_state.clone();
                    let mut on_planned = |cached_pack_bytes: u64, planned_range_bytes: u64| {
                        let mut guard = progress_for_plan.lock().unwrap_or_else(|e| e.into_inner());
                        let (st, last_emit) = &mut *guard;
                        st.stage = "downloading".into();
                        st.downloaded = meta_bytes.saturating_add(cached_pack_bytes);
                        st.total = st.downloaded.saturating_add(planned_range_bytes);
                        publish_engine_status(state, app, st);
                        *last_emit = std::time::Instant::now();
                    };
                    let progress_for_extra = progress_state.clone();
                    let mut on_extra_download = |extra_bytes: u64| {
                        let mut guard =
                            progress_for_extra.lock().unwrap_or_else(|e| e.into_inner());
                        let (st, last_emit) = &mut *guard;
                        st.stage = "downloading".into();
                        st.total = st.total.saturating_add(extra_bytes);
                        publish_engine_status(state, app, st);
                        *last_emit = std::time::Instant::now();
                    };
                    let progress_for_assemble = progress_state.clone();
                    let mut on_assembling = || {
                        let mut guard = progress_for_assemble
                            .lock()
                            .unwrap_or_else(|e| e.into_inner());
                        let (st, last_emit) = &mut *guard;
                        st.stage = "installing".into();
                        st.downloaded = st.total;
                        publish_engine_status(state, app, st);
                        *last_emit = std::time::Instant::now();
                    };
                    let progress_for_stream = progress_state.clone();
                    let state_for_stream = state.clone();
                    let app_for_stream = app.cloned();
                    let mut fut =
                        Box::pin(crate::engine_chunks::download_and_build_delta_engine_with(
                            &index_bytes,
                            &list,
                            &engine.packs,
                            &local_sources,
                            &delta_cache,
                            &delta_build_dir,
                            parsed_manifest.unpacked_bytes,
                            &policy,
                            stop.clone(),
                            crate::engine_chunks::DeltaProgressHooks {
                                on_planned: &mut on_planned,
                                on_extra_download: &mut on_extra_download,
                                on_assembling: &mut on_assembling,
                            },
                            Arc::new(move |n| {
                                let mut guard = progress_for_stream
                                    .lock()
                                    .unwrap_or_else(|e| e.into_inner());
                                let (st, last_emit) = &mut *guard;
                                st.downloaded = st.downloaded.saturating_add(n).min(st.total);
                                if last_emit.elapsed() >= Duration::from_millis(100)
                                    || st.downloaded >= st.total
                                {
                                    publish_engine_status(
                                        &state_for_stream,
                                        app_for_stream.as_ref(),
                                        st,
                                    );
                                    *last_emit = std::time::Instant::now();
                                }
                            }),
                        ));
                    let outcome = loop {
                        if state.engines.cancel.load(Ordering::SeqCst) {
                            stop.store(true, Ordering::SeqCst);
                        }
                        match tokio::time::timeout(Duration::from_millis(200), &mut fut).await {
                            Err(_) => continue,
                            Ok(res) => break res,
                        }
                    };
                    outcome.map(|_| ())
                }
                .await;
                if state.engines.cancel.load(Ordering::SeqCst) {
                    return Err(invalid("Engine download cancelled"));
                }
                match delta_attempt {
                    Ok(()) => built_with_delta = true,
                    Err(error) => {
                        eprintln!(
                            "LocalSR: delta engine install failed ({error}); \
                             falling back to full engine parts"
                        );
                        let _ = fs::remove_dir_all(&delta_build_dir);
                    }
                }
            }
            if !built_with_delta {
                if had_delta_attempt {
                    let fallback_present = engine
                        .downloads()
                        .map(|file| file_on_disk_progress(&cache_dir, file))
                        .sum::<u64>();
                    let mut guard = progress_state.lock().unwrap_or_else(|e| e.into_inner());
                    let (st, last_emit) = &mut *guard;
                    st.stage = "downloading".into();
                    st.total = entry.size;
                    st.downloaded = fallback_present.min(entry.size);
                    publish_engine_status(state, app, st);
                    *last_emit = std::time::Instant::now();
                }
                let parts_remaining = engine
                    .parts
                    .iter()
                    .map(|p| p.size.saturating_sub(file_on_disk_progress(&cache_dir, p)))
                    .sum::<u64>();
                require_space(
                    available_space(&state.paths.next_root)?,
                    parts_remaining
                        .checked_add(parsed_manifest.unpacked_bytes)
                        .and_then(|s| s.checked_add(256 * 1024 * 1024))
                        .ok_or_else(|| invalid("Engine unpacked size overflow"))?,
                )?;
                for part in &engine.parts {
                    download_file_resumable(
                        part,
                        &cache_dir,
                        config,
                        &state.engines.cancel,
                        &mut on_progress,
                    )
                    .await?;
                }
            }
            Ok::<_, AppError>(built_with_delta)
        }
        .await;

        let built_with_delta = download_result?;

        {
            let mut guard = progress_state.lock().unwrap_or_else(|e| e.into_inner());
            let (st, last_emit) = &mut *guard;
            if st.stage != "installing" || st.downloaded != st.total {
                st.stage = "installing".into();
                st.downloaded = st.total;
                publish_engine_status(state, app, st);
                *last_emit = std::time::Instant::now();
            }
        }

        let state_for_commit = state.clone();
        let app_for_commit = app.cloned();
        let progress_for_commit = progress_state.clone();
        let next_root = state.paths.next_root.clone();
        let engine_id_for_install = engine_id.clone();
        let cache_dir_clone = cache_dir.clone();
        let engine_clone = engine.clone();
        let public_key = config.public_key.clone();
        let backend_owned = backend.to_string();
        let os_owned = os.to_string();
        let arch_owned = arch.to_string();
        let version_owned = entry.version;
        let expected_channel = install_channel;
        tauri::async_runtime::spawn_blocking(move || -> AppResult<()> {
            if state_for_commit
                .engines
                .channel_generation
                .load(Ordering::SeqCst)
                != gen_before
                || channel(&state_for_commit) != expected_channel
            {
                return Err(invalid("Update channel changed during engine installation"));
            }
            recover_before_staging(&state_for_commit, &engine_id_for_install)?;
            let handshake_after_staging = {
                let state_for_handshake = state_for_commit.clone();
                let app_for_handshake = app_for_commit.clone();
                move |exe: &Path| -> AppResult<()> {
                    {
                        let mut guard = progress_for_commit
                            .lock()
                            .unwrap_or_else(|e| e.into_inner());
                        let (st, last_emit) = &mut *guard;
                        st.stage = "handshaking".into();
                        st.downloaded = st.total;
                        publish_engine_status(&state_for_handshake, app_for_handshake.as_ref(), st);
                        *last_emit = std::time::Instant::now();
                    }
                    handshake(exe)
                }
            };
            let staged = if built_with_delta {
                let build_dir = cache_dir_clone.join("delta-build").join("engine");
                updates::stage_engine_with(
                    &next_root,
                    &engine_id_for_install,
                    |staged_dir| {
                        let (_, _, list) = updates::verified_engine_list(
                            &cache_dir_clone,
                            &engine_clone,
                            &public_key,
                            &os_owned,
                            &arch_owned,
                        )?;
                        let chunks_file = engine_clone
                            .chunks
                            .as_ref()
                            .ok_or_else(|| invalid("Delta engine install missing chunk index"))?;
                        let index_bytes = updates::read_verified(
                            &cache_dir_clone.join(&chunks_file.name),
                            chunks_file,
                            &public_key,
                        )?;
                        let index =
                            crate::engine_chunks::parse_and_verify_index(&index_bytes, &list)?;
                        let files = crate::engine_chunks::adopt_built_engine(
                            &build_dir,
                            staged_dir,
                            &list,
                            Some(&index),
                        )?;
                        Ok((files, list))
                    },
                    handshake_after_staging,
                )?
            } else {
                updates::stage_verified_engine(
                    &next_root,
                    &engine_id_for_install,
                    &cache_dir_clone,
                    &engine_clone,
                    &public_key,
                    &os_owned,
                    &arch_owned,
                    handshake_after_staging,
                )?
            };
            let meta = EngineMeta {
                id: engine_id_for_install,
                backend: backend_owned,
                os: os_owned,
                arch: arch_owned,
                protocol_version: PROTOCOL_VERSION,
                handshake_passed: true,
                verified_install: true,
                version: version_owned,
                files: staged.files.clone(),
            };
            commit_installed_engine(&state_for_commit, app_for_commit.as_ref(), staged, &meta)
        })
        .await
        .map_err(|e| invalid(e.to_string()))??;

        let _ = fs::remove_dir_all(&cache_dir);

        if backend != "cpu" {
            state.choose_device.store(true, Ordering::SeqCst);
        }

        {
            let mut guard = progress_state.lock().unwrap_or_else(|e| e.into_inner());
            let (st, _) = &mut *guard;
            st.stage = "installed".into();
            st.error = None;
            publish_engine_status(state, app, st);
        }
        if let Some(app) = app {
            emit_state_changed(app);
        }
        Ok::<(), AppError>(())
    }
    .await;
    if let Err(error) = &result {
        let mut guard = progress_state.lock().unwrap_or_else(|e| e.into_inner());
        let (st, _) = &mut *guard;
        st.stage = if matches!(error, AppError::Validation(message) if message == "Engine download cancelled")
        {
            "cancelled".into()
        } else {
            "error".into()
        };
        st.error = Some(error.to_string());
        publish_engine_status(state, app, st);
    }
    result
}

#[tauri::command]
pub async fn install_engine(
    state: State<'_, Arc<AppState>>,
    app: AppHandle,
    backend: String,
) -> AppResult<()> {
    let config = UpdateConfig::load();
    let version = app.package_info().version.to_string();
    let work_root = state.paths.work_root.clone();
    install_engine_in(
        &state,
        Some(&app),
        &config,
        &backend,
        &version,
        move |exe| {
            crate::headless_smoke::run_worker_handshake(
                exe,
                Duration::from_secs(60),
                true,
                &work_root,
            )
            .map(|_| ())
            .map_err(AppError::Worker)
        },
    )
    .await
}

#[tauri::command]
pub fn cancel_engine_install(state: State<'_, Arc<AppState>>) {
    state.engines.cancel.store(true, Ordering::SeqCst);
}

pub(crate) fn use_engine_for(
    state: &Arc<AppState>,
    app: Option<&AppHandle>,
    config: &UpdateConfig,
    backend: &str,
    os: &str,
    arch: &str,
    _handshake: impl FnOnce(&Path) -> AppResult<()>,
) -> AppResult<()> {
    ensure_not_managed_or_busy(state)?;
    gpu_notice::ensure_engine_supported(backend)?;
    let _busy = updates::acquire_engine_exclusive(state)?;
    let _scheduler = lock(&state.scheduler)?;
    ensure_no_running_jobs(state)?;
    let engine_files = lock(&state.worker.engine_files)?;

    let bundled_path = state
        .bundled_engine_path
        .lock()
        .ok()
        .and_then(|guard| guard.clone());
    let installed =
        list_installed_engines_for(&state.paths, config, bundled_path.as_deref(), os, arch);

    let catalog_engine_id = state
        .engines
        .catalog_for_channel(&channel(state))
        .into_iter()
        .find(|entry| entry.backend == backend)
        .map(|entry| entry.engine_id);
    let non_bundled_usable = || {
        installed
            .iter()
            .filter(|item| item.backend == backend && !item.bundled && item.usable())
    };
    let chosen = catalog_engine_id
        .as_deref()
        .and_then(|cid| non_bundled_usable().find(|item| item.id == cid))
        .or_else(|| {
            non_bundled_usable().max_by(|a, b| {
                let ver_a = read_engine_meta(&state.paths.next_root, &a.id)
                    .and_then(|meta| semver::Version::parse(meta.version.trim()).ok());
                let ver_b = read_engine_meta(&state.paths.next_root, &b.id)
                    .and_then(|meta| semver::Version::parse(meta.version.trim()).ok());
                ver_a.cmp(&ver_b).then_with(|| a.id.cmp(&b.id))
            })
        })
        .or_else(|| {
            installed
                .iter()
                .find(|item| item.backend == backend && item.usable())
        })
        .ok_or_else(|| invalid(format!("The {backend} engine is not installed")))?;

    if chosen.bundled {
        updates::deactivate_active_engine(&state.paths)?;
    } else {
        update_storage::write_atomic(
            &state.paths.next_root.join("active-engine.txt"),
            chosen.id.as_bytes(),
        )?;
    }

    lock(&state.worker.failed_engines)?.remove(&chosen.id);
    drop(engine_files);
    if backend != "cpu" {
        state.choose_device.store(true, Ordering::SeqCst);
    }

    if let Some(app) = app {
        worker::restart_for_engine_switch(state, app)?;
        emit_state_changed(app);
    }
    Ok(())
}

#[tauri::command]
pub async fn use_engine(
    state: State<'_, Arc<AppState>>,
    app: AppHandle,
    backend: String,
) -> AppResult<()> {
    let state = state.inner().clone();
    let config = UpdateConfig::load();
    tauri::async_runtime::spawn_blocking(move || {
        use_engine_for(
            &state,
            Some(&app),
            &config,
            &backend,
            std::env::consts::OS,
            std::env::consts::ARCH,
            |exe| {
                crate::headless_smoke::run_worker_handshake(
                    exe,
                    Duration::from_secs(60),
                    true,
                    &state.paths.work_root,
                )
                .map(|_| ())
                .map_err(AppError::Worker)
            },
        )
    })
    .await
    .map_err(|e| invalid(e.to_string()))?
}

pub(crate) fn remove_engine_in(
    state: &AppState,
    app: Option<&AppHandle>,
    config: &UpdateConfig,
    id: &str,
) -> AppResult<()> {
    ensure_not_managed_or_busy(state)?;
    let _busy = updates::acquire_engine_exclusive(state)?;
    let _scheduler = lock(&state.scheduler)?;
    ensure_no_running_jobs(state)?;

    if id == "bundled" || !safe_id(id) {
        return Err(invalid("Cannot remove the bundled or invalid engine"));
    }
    let cuda_blocked = engine_id_blocked_for_hardware(&state.paths.next_root, id, config);
    let managed_by_store = crate::distribution::managed_by_store();
    let superseded_by_bundled = bundled_supersedes_engine_id(
        state,
        config,
        std::env::consts::OS,
        std::env::consts::ARCH,
        id,
    );
    let active_file_id = fs::read_to_string(state.paths.next_root.join("active-engine.txt"))
        .ok()
        .map(|s| s.trim().to_owned());
    if hardware_fallback_is_running(state, id)
        || (!cuda_blocked
            && !superseded_by_bundled
            && (active_file_id.as_deref() == Some(id)
                || (!state.worker.use_bundled_fallback.load(Ordering::SeqCst)
                    && active_engine_id(&state.paths, managed_by_store, &config.engine_id)
                        .as_deref()
                        == Some(id))))
    {
        return Err(invalid(
            "Cannot remove the currently active engine. Switch to another engine first.",
        ));
    }
    let _engine_files = lock(&state.worker.engine_files)?;
    let engine_root = updates::engine_install_root(&state.paths.next_root, id)?;
    let backup = updates::engine_backup_path(&state.paths.next_root.join("engines"), id);
    let has_backup = updates::engine_directory_exists(&backup)?;
    updates::check_engine_tree_is_real(&engine_root)?;
    if has_backup {
        updates::check_engine_tree_is_real(&backup)?;
        fs::remove_dir_all(&backup)?;
    }
    fs::remove_dir_all(&engine_root)?;
    if active_file_id.as_deref() == Some(id) {
        updates::deactivate_active_engine(&state.paths)?;
    }
    note_file_list_error(state, id, None);
    let updates_root = state.paths.next_root.join("updates");
    let cache_root = updates_root.join("engine-cache");
    let cache = cache_root.join(id);
    if updates::real_engine_directory(&updates_root).is_ok()
        && updates::real_engine_directory(&cache_root).is_ok()
        && updates::check_engine_tree_is_real(&cache).is_ok()
    {
        let _ = fs::remove_dir_all(cache);
    }
    if let Some(app) = app {
        emit_state_changed(app);
    }
    Ok(())
}

#[tauri::command]
pub async fn remove_engine(
    state: State<'_, Arc<AppState>>,
    app: AppHandle,
    id: String,
) -> AppResult<()> {
    let state = state.inner().clone();
    let config = UpdateConfig::load();
    tauri::async_runtime::spawn_blocking(move || remove_engine_in(&state, Some(&app), &config, &id))
        .await
        .map_err(|error| invalid(error.to_string()))?
}

pub(crate) fn verify_engine_for(
    state: &Arc<AppState>,
    app: Option<&AppHandle>,
    config: &UpdateConfig,
    id: &str,
    os: &str,
    arch: &str,
) -> AppResult<()> {
    ensure_not_managed_or_busy(state)?;
    let _busy = updates::acquire_engine_exclusive(state)?;
    let _scheduler = lock(&state.scheduler)?;
    ensure_no_running_jobs(state)?;
    if id == "bundled" || !safe_id(id) {
        return Err(invalid("Cannot verify the bundled or invalid engine"));
    }
    let active_file_id = fs::read_to_string(state.paths.next_root.join("active-engine.txt"))
        .ok()
        .map(|s| s.trim().to_owned());
    let was_active = hardware_fallback_is_running(state, id)
        || active_file_id.as_deref() == Some(id)
        || (!state.worker.use_bundled_fallback.load(Ordering::SeqCst)
            && active_engine_id(
                &state.paths,
                crate::distribution::managed_by_store(),
                &config.engine_id,
            )
            .as_deref()
                == Some(id));
    // A worker start can restore a backup over this engine; read, check and mark
    // one copy. Lock order: scheduler, then engine_files, as in use_engine_for.
    let engine_files = lock(&state.worker.engine_files)?;
    if updates::engine_lacks_file_list(&state.paths.next_root, id) {
        return Err(invalid(
            "This engine was installed by an earlier version of LocalSR. Check for updates to download its signed file list, or install it again.",
        ));
    }
    let verification = match read_engine_meta(&state.paths.next_root, id) {
        Some(meta) if engine_meta_valid_for_host(&meta, os, arch) && meta.id == id => {
            updates::full_verify_engine_files(&state.paths.next_root, id, &meta)
        }
        _ => Err(invalid(
            "Engine verification metadata is missing or invalid",
        )),
    };
    let Err(error) = verification else {
        return Ok(());
    };
    // Like a worker start, fall back to a verified previous copy of this id. A
    // worker started from the folder stops first: Windows locks it.
    let engines = state.paths.next_root.join("engines");
    let mut stopped = false;
    let mut restored = false;
    if updates::engine_directory_exists(&updates::engine_backup_path(&engines, id))? {
        stopped = worker::last_run_engine_id(state).as_deref() == Some(id);
        if stopped {
            worker::stop_for_engine_switch(state)?;
        }
        restored = updates::restore_verified_engine_backup(&state.paths.next_root, id)
            .unwrap_or_else(|restore| {
                eprintln!("LocalSR could not restore the previous engine copy: {restore}");
                false
            });
    }
    if !restored {
        updates::mark_engine_needs_reinstall(&state.paths.next_root, id);
    }
    let fall_back = !restored && was_active;
    if fall_back {
        // Report, but carry on: a worker stopped above must be started again.
        if let Err(deactivate) = updates::deactivate_active_engine(&state.paths) {
            eprintln!("LocalSR could not deactivate the failed engine: {deactivate}");
        }
        if let Ok(mut failed) = state.worker.failed_engines.lock() {
            failed.insert(id.to_owned());
        }
    }
    // Starting the worker takes engine_files itself.
    drop(engine_files);
    if stopped {
        worker::clear_switch_shutdown(state);
    }
    if let Some(app) = app {
        if fall_back {
            if let Ok(mut runtime) = state.runtime.lock() {
                runtime.status_title = "Switched to bundled engine".into();
                runtime.status_detail =
                    "The installed engine failed verification; using the bundled engine instead."
                        .into();
            }
        }
        if fall_back || stopped {
            let _ = worker::restart_for_engine_switch(state, app);
        }
        emit_state_changed(app);
    } else if fall_back {
        state
            .worker
            .use_bundled_fallback
            .store(true, Ordering::SeqCst);
    }
    if restored {
        return Err(invalid(format!(
            "{error}. The previous working copy of this engine was restored."
        )));
    }
    Err(error)
}

#[tauri::command]
pub async fn verify_engine(
    state: State<'_, Arc<AppState>>,
    app: AppHandle,
    id: String,
) -> AppResult<()> {
    let state = state.inner().clone();
    let config = UpdateConfig::load();
    tauri::async_runtime::spawn_blocking(move || {
        verify_engine_for(
            &state,
            Some(&app),
            &config,
            &id,
            std::env::consts::OS,
            std::env::consts::ARCH,
        )
    })
    .await
    .map_err(|e| invalid(e.to_string()))?
}

#[tauri::command]
pub async fn choose_engine_manifest(
    app: AppHandle,
    state: State<'_, Arc<AppState>>,
) -> AppResult<Option<String>> {
    use tauri_plugin_dialog::DialogExt;

    let Some(_dialog_guard) = state.try_acquire_file_dialog() else {
        return Ok(None);
    };
    let strings = state.native_strings_snapshot();
    let dialog = app
        .dialog()
        .file()
        .set_title(strings.get(
            "native.dialog.chooseEngineManifestTitle",
            "Choose engine payload manifest",
        ))
        .add_filter(
            strings.get(
                "native.dialog.engineManifestFilter",
                "Engine payload manifest",
            ),
            &["json"],
        );
    let picked = tauri::async_runtime::spawn_blocking(move || dialog.blocking_pick_file())
        .await
        .map_err(|error| AppError::Config(format!("the file dialog failed: {error}")))?;
    let Some(picked) = picked else {
        return Ok(None);
    };
    let path = picked
        .into_path()
        .map_err(|error| AppError::Validation(format!("that is not a file path: {error}")))?;
    state.grants.grant_engine_manifest(&path);
    Ok(Some(path.to_string_lossy().into_owned()))
}

fn sha256_hex(bytes: &[u8]) -> String {
    Sha256::digest(bytes)
        .iter()
        .map(|b| format!("{b:02x}"))
        .collect()
}

fn read_signature_file(path: &Path) -> AppResult<String> {
    let sig_path = PathBuf::from(format!("{}.sig", path.display()));
    let meta = fs::symlink_metadata(&sig_path)
        .map_err(|_| invalid(format!("Missing signature file: {}", sig_path.display())))?;
    if meta.file_type().is_symlink() || !meta.file_type().is_file() || meta.len() > 64 * 1024 {
        return Err(invalid(format!(
            "Invalid signature file: {}",
            sig_path.display()
        )));
    }
    Ok(fs::read_to_string(sig_path)?.trim().to_owned())
}

/// Where an offline package keeps its file list: `<package>.engine-files.json` beside
/// `<package>.engine-payload.json`, or `engine-files.json` beside a manifest of another name.
fn imported_list_path(manifest_path: &Path) -> PathBuf {
    let name = manifest_path
        .file_name()
        .map(|name| name.to_string_lossy().into_owned())
        .unwrap_or_default();
    let list = name.strip_suffix(".engine-payload.json").map_or_else(
        || "engine-files.json".to_owned(),
        |stem| format!("{stem}.engine-files.json"),
    );
    manifest_path.with_file_name(list)
}

fn read_imported_list(path: &Path) -> AppResult<Vec<u8>> {
    let meta = fs::symlink_metadata(path)
        .map_err(|_| invalid(format!("Missing engine file list: {}", path.display())))?;
    if meta.file_type().is_symlink() || !meta.file_type().is_file() || meta.len() > 32 * 1024 * 1024
    {
        return Err(invalid(format!(
            "Invalid engine file list: {}",
            path.display()
        )));
    }
    Ok(fs::read(path)?)
}

/// Check the offline package's signatures. Returns the id of the catalog entry it matches,
/// if any, and its signed file list.
fn verify_imported_files(
    manifest_path: &Path,
    manifest_bytes: &[u8],
    parsed: &engine_payload::ParsedManifest,
    source_dir: &Path,
    public_key: &str,
    catalog: &[VerifiedCatalogEntry],
    backend: &str,
) -> AppResult<(Option<String>, crate::engine_files::EngineFileList)> {
    if public_key.is_empty() {
        return Err(invalid(
            "Signature verification key is not configured for this build",
        ));
    }
    let manifest_sha = sha256_hex(manifest_bytes);
    let manifest_sig_path = PathBuf::from(format!("{}.sig", manifest_path.display()));
    if manifest_sig_path.exists() {
        let sig_text = read_signature_file(manifest_path)?;
        key(public_key)?
            .verify(manifest_bytes, &signature(&sig_text)?, false)
            .map_err(|e| {
                invalid(format!(
                    "Engine manifest signature verification failed: {e}"
                ))
            })?;
        for part in &parsed.parts {
            if !safe_file_name(&part.filename) {
                return Err(invalid("Invalid part filename in engine manifest"));
            }
            let part_path = source_dir.join(&part.filename);
            let part_sig = read_signature_file(&part_path)?;
            let expected = DownloadFile {
                name: part.filename.clone(),
                url: String::new(),
                size: part.size,
                sha256: part.sha256.clone(),
                signature: part_sig,
            };
            verify_file(&part_path, &expected, public_key)?;
        }
        let matching_id = catalog
            .iter()
            .find(|entry| entry.backend == backend && entry.engine.manifest.sha256 == manifest_sha)
            .map(|entry| entry.engine_id.clone());
        let list_path = imported_list_path(manifest_path);
        let list = crate::engine_files::EngineFileList::verify(
            &read_imported_list(&list_path)?,
            &read_signature_file(&list_path)?,
            public_key,
        )?;
        return Ok((matching_id, list));
    }

    // Fallback when .sig files are absent: match a verified catalog entry's manifest & part signatures.
    let Some(entry) = catalog.iter().find(|entry| {
        entry.backend == backend
            && entry.engine.manifest.sha256 == manifest_sha
            && entry.engine.manifest.size == manifest_bytes.len() as u64
            && entry.engine.parts.len() == parsed.parts.len()
    }) else {
        return Err(invalid(
            "Missing .sig signature files beside the engine payload manifest",
        ));
    };
    let manifest_file = DownloadFile {
        name: entry.engine.manifest.name.clone(),
        url: String::new(),
        size: manifest_bytes.len() as u64,
        sha256: manifest_sha,
        signature: entry.engine.manifest.signature.clone(),
    };
    verify_file(manifest_path, &manifest_file, public_key)?;
    for (part, signed_part) in parsed.parts.iter().zip(&entry.engine.parts) {
        if part.filename != signed_part.name
            || part.size != signed_part.size
            || part.sha256 != signed_part.sha256
        {
            return Err(invalid(
                "Engine payload parts do not match the signed catalog entry",
            ));
        }
        verify_file(&source_dir.join(&part.filename), signed_part, public_key)?;
    }
    let list_file = entry.engine.file_list()?;
    if !safe_file_name(&list_file.name) {
        return Err(invalid("Invalid engine file list name in the catalog"));
    }
    let list = crate::engine_files::EngineFileList::verify(
        &updates::read_verified(&source_dir.join(&list_file.name), list_file, public_key)?,
        &list_file.signature,
        public_key,
    )?;
    Ok((Some(entry.engine_id.clone()), list))
}

pub(crate) fn recover_interrupted_reimport(next_root: &Path, id: &str) -> AppResult<()> {
    recover_engine_copy(next_root, id).map(|_| ())
}

/// Finish an interrupted install of `id`. Returns whether recovery itself
/// hash-checked the copy that is now installed, so a start need not hash it again.
pub(crate) fn recover_engine_copy(next_root: &Path, id: &str) -> AppResult<bool> {
    recover_engine_copy_for(next_root, id, std::env::consts::OS, std::env::consts::ARCH)
}

pub(crate) fn recover_engine_copy_for(
    next_root: &Path,
    id: &str,
    os: &str,
    arch: &str,
) -> AppResult<bool> {
    if !safe_id(id) {
        return Ok(false);
    }
    let engines = next_root.join("engines");
    if !updates::engine_directory_exists(&engines)? {
        return Ok(false);
    }
    let root = engines.join(id);
    let root_exists = updates::engine_directory_exists(&root)?;
    if updates::engine_directory_exists(&updates::engine_backup_path(&engines, id))? {
        let ready = read_engine_meta(next_root, id).is_some_and(|meta| {
            meta.id == id
                && engine_meta_valid_for_host(&meta, os, arch)
                && updates::engine_update_matches_host(&root)
                && updates::quick_verify_engine_files(next_root, id, &meta)
        });
        if !ready {
            return updates::restore_verified_engine_backup_for(next_root, id, os, arch);
        }
        return Ok(false);
    }
    if !root_exists {
        return Ok(false);
    }
    let mut backups = Vec::new();
    for entry in fs::read_dir(&root)? {
        let entry = entry?;
        let name = entry.file_name();
        let name = name.to_string_lossy();
        if name
            .strip_prefix(".backup-")
            .is_some_and(|suffix| uuid::Uuid::parse_str(suffix).is_ok())
        {
            let backup = entry.path();
            updates::check_engine_tree_is_real(&backup)?;
            backups.push(backup);
        }
    }
    let engine = root.join("engine");
    if backups.is_empty() {
        return Ok(false);
    }
    // Older versions backed up only the payload. Use its old metadata if it
    // still verifies the copy that will occupy the installed path.
    // This chooses the copy that stays; starting it still needs the signed list. An
    // engine an earlier version installed has none yet and is compared with its metadata.
    let verifies = |directory: &Path| {
        read_engine_meta(next_root, id).is_some_and(|meta| {
            let files = if updates::engine_lacks_file_list(next_root, id) {
                Some(meta.files.clone())
            } else {
                updates::signed_engine_files(&root, id, os, arch)
            };
            meta.id == id
                && engine_meta_valid_for_host(&meta, os, arch)
                && files.is_some_and(|files| {
                    updates::check_engine_directory_files(directory, &files, true)
                })
        })
    };
    let existing = updates::engine_directory_exists(&engine)?;
    let engine_verified = existing && verifies(&engine);
    let restore = if existing {
        !engine_verified && backups.len() == 1 && verifies(&backups[0])
    } else {
        backups.len() == 1
    };
    let verified = match (restore, existing) {
        (true, true) => true,
        (true, false) => verifies(&backups[0]),
        (false, _) => engine_verified,
    };
    if !verified {
        match fs::remove_file(root.join("meta.json")) {
            Ok(()) => (),
            Err(error) if error.kind() == std::io::ErrorKind::NotFound => (),
            Err(error) => return Err(error.into()),
        }
    }
    if restore {
        if existing {
            let retired = root.join(format!(".retired-{}", uuid::Uuid::new_v4()));
            updates::rename_engine_directory(&engine, &retired)?;
            updates::rename_engine_directory(&backups[0], &engine)?;
            if updates::check_engine_tree_is_real(&retired).is_ok() {
                let _ = fs::remove_dir_all(retired);
            }
        } else {
            updates::rename_engine_directory(&backups[0], &engine)?;
        }
    } else if existing {
        // Leftovers do not affect the installed copy; a failed removal is
        // retried at the next start.
        for backup in backups {
            if let Err(error) = fs::remove_dir_all(&backup) {
                eprintln!(
                    "LocalSR could not remove the old engine backup {}: {error}",
                    backup.display()
                );
            }
        }
    } else if backups.len() > 1 {
        return Err(invalid("Multiple engine backups need manual recovery"));
    }
    Ok(verified)
}

pub(crate) fn recover_interrupted_engine_installs(next_root: &Path) {
    let engines = next_root.join("engines");
    let Ok(entries) =
        updates::real_engine_directory(&engines).and_then(|()| fs::read_dir(&engines))
    else {
        return;
    };
    for entry in entries.flatten() {
        let name = entry.file_name();
        let Some(name) = name.to_str() else {
            continue;
        };
        if let Some(id) = name.strip_prefix(".previous-") {
            if let Err(error) = recover_interrupted_reimport(next_root, id) {
                eprintln!("LocalSR could not recover engine {id}: {error}");
            }
        } else if name
            .strip_prefix(".retired-")
            .is_some_and(|suffix| uuid::Uuid::parse_str(suffix).is_ok())
        {
            updates::remove_engine_tree_if_real(&entry.path());
        }
    }
}

/// Finish an interrupted install of `id` under `engine_files`, so it cannot race a
/// worker start doing the same.
fn recover_before_staging(state: &AppState, id: &str) -> AppResult<()> {
    let _engine_files = lock(&state.worker.engine_files)?;
    recover_interrupted_reimport(&state.paths.next_root, id)
}

/// Startup recovery: finish interrupted swaps, delete retired copies and, while
/// no install or import runs, staging folders a stopped install left behind.
pub(crate) fn recover_engine_files_at_startup(state: &AppState) {
    let Ok(_engine_files) = lock(&state.worker.engine_files) else {
        return;
    };
    recover_interrupted_engine_installs(&state.paths.next_root);
    let Ok(_gate) = lock(&state.updates.busy_gate) else {
        return;
    };
    if let (Ok(_engines), Ok(_updates)) =
        (acquire(&state.engines.busy), acquire(&state.updates.busy))
    {
        remove_abandoned_engine_staging(&state.paths.next_root);
    }
}

pub(crate) fn remove_abandoned_engine_staging(next_root: &Path) {
    let engines = next_root.join("engines");
    let Ok(entries) =
        updates::real_engine_directory(&engines).and_then(|()| fs::read_dir(&engines))
    else {
        return;
    };
    for entry in entries.flatten() {
        let staging = entry
            .file_name()
            .to_str()
            .and_then(|name| name.strip_prefix(".import-"))
            .is_some_and(|suffix| uuid::Uuid::parse_str(suffix).is_ok());
        // A linked folder is left alone; remove_dir_all does not follow links
        // inside a real one.
        if staging && updates::real_engine_directory(&entry.path()).is_ok() {
            if let Err(error) = fs::remove_dir_all(entry.path()) {
                eprintln!(
                    "LocalSR could not remove the unfinished engine install {}: {error}",
                    entry.path().display()
                );
            }
        }
    }
}

fn commit_installed_engine(
    state: &Arc<AppState>,
    app: Option<&AppHandle>,
    staged: updates::StagedEngine,
    meta: &EngineMeta,
) -> AppResult<()> {
    let restart = app.map(|app| move || worker::restart_for_engine_switch(state, app));
    commit_installed_engine_with(
        state,
        staged,
        meta,
        restart
            .as_ref()
            .map(|restart| restart as &dyn Fn() -> AppResult<()>),
    )
}

/// `restart` stops any worker and starts the selected engine; `None` without an app.
fn commit_installed_engine_with(
    state: &Arc<AppState>,
    staged: updates::StagedEngine,
    meta: &EngineMeta,
    restart: Option<&dyn Fn() -> AppResult<()>>,
) -> AppResult<()> {
    let _scheduler = lock(&state.scheduler)?;
    ensure_not_managed_or_busy(state)?;
    ensure_no_running_jobs(state)?;
    // Windows cannot rename a folder whose worker or libraries are in use, so a
    // worker started from the target stops before the swap. Deciding under
    // engine_files means no start can slip in between; a supervisor waiting to
    // restart that engine sees shutting_down and stays off until the restart
    // below or the rollback starts it again. A dying worker sets pid 0 without
    // taking engine_files.
    let engine_files = lock(&state.worker.engine_files)?;
    let stopped = worker::last_run_engine_id(state).as_deref() == Some(meta.id.as_str());
    let stop = if stopped {
        worker::stop_for_engine_switch(state)
    } else {
        Ok(())
    };
    let pointer = state.paths.next_root.join("active-engine.txt");
    let old_pointer = fs::read(&pointer).ok();
    let swap = match stop.and_then(|()| staged.publish(Some(meta), None)) {
        Ok(swap) => swap,
        Err(error) => {
            drop(engine_files);
            if stopped {
                worker::clear_switch_shutdown(state);
                if let Some(restart) =
                    restart.filter(|_| state.worker.pid.load(Ordering::SeqCst) == 0)
                {
                    if let Err(error) = restart() {
                        eprintln!("LocalSR could not restart the previous engine: {error}");
                    }
                }
            }
            return Err(error);
        }
    };
    let activate = update_storage::write_atomic(&pointer, meta.id.as_bytes()).and_then(|()| {
        lock(&state.worker.failed_engines)?.remove(&meta.id);
        Ok(())
    });
    drop(engine_files);
    let result = activate.and_then(|()| {
        if let Some(restart) = restart {
            restart()?;
            // A start that cannot use the new engine falls back to another one
            // and still succeeds; the previous selection is restored instead.
            if worker::last_run_engine_id(state).as_deref() != Some(meta.id.as_str()) {
                return Err(invalid(
                    "The new engine did not start; the previous engine was restored",
                ));
            }
        } else if stopped {
            worker::clear_switch_shutdown(state);
        }
        Ok(())
    });
    if let Err(error) = result {
        {
            let _engine_files = lock(&state.worker.engine_files)?;
            if let Err(restore) = swap.rollback() {
                eprintln!("LocalSR could not restore the previous engine: {restore}");
            }
            let restored_pointer = if let Some(bytes) = old_pointer {
                update_storage::write_atomic(&pointer, &bytes)
            } else {
                updates::deactivate_active_engine(&state.paths)
            };
            if let Err(restore) = restored_pointer {
                eprintln!("LocalSR could not restore the active engine selection: {restore}");
            }
        }
        worker::clear_switch_shutdown(state);
        // Restart whatever runs: it may be a fallback chosen for the new engine.
        if let Some(restart) = restart.filter(|_| state.worker.pid.load(Ordering::SeqCst) == 0) {
            if let Err(error) = restart() {
                eprintln!("LocalSR could not restart the previous engine: {error}");
            }
        }
        return Err(error);
    }
    // This version's engine of the kind a moved portable folder brought is in place.
    end_engine_after_move(&state.paths.next_root, Some(&meta.backend));
    Ok(())
}

#[allow(clippy::too_many_arguments)]
fn ensure_import_not_older(
    paths: &AppPaths,
    config: &UpdateConfig,
    bundled_path: Option<&Path>,
    backend: &str,
    os: &str,
    arch: &str,
    imported: &semver::Version,
    installed_app_version: &str,
) -> AppResult<()> {
    let installed = list_installed_engines_for(paths, config, bundled_path, os, arch);
    for item in installed {
        if item.backend != backend || !item.usable() {
            continue;
        }
        let current_version = if item.bundled {
            if bundled_path.is_none() && config.engine_id.is_empty() {
                continue;
            }
            installed_app_version.to_owned()
        } else {
            read_engine_meta(&paths.next_root, &item.id)
                .map(|meta| meta.version)
                .unwrap_or_default()
        };
        if let Ok(current) = semver::Version::parse(current_version.trim()) {
            if imported < &current {
                return Err(invalid(format!(
                    "Cannot import {backend} engine {imported}: version {current} is already installed"
                )));
            }
        }
    }
    Ok(())
}

#[allow(clippy::too_many_arguments)]
pub(crate) fn import_engine_for(
    state: &Arc<AppState>,
    app: Option<&AppHandle>,
    config: &UpdateConfig,
    manifest_path: &Path,
    installed_version: &str,
    os: &str,
    arch: &str,
    handshake: impl FnOnce(&Path) -> AppResult<()>,
) -> AppResult<EngineMeta> {
    ensure_not_managed_or_busy(state)?;
    ensure_no_running_jobs(state)?;
    let _busy = updates::acquire_engine_exclusive(state)?;

    let meta_fs = fs::symlink_metadata(manifest_path)
        .map_err(|_| invalid("The selected engine manifest does not exist"))?;
    if meta_fs.file_type().is_symlink() || !meta_fs.file_type().is_file() {
        return Err(invalid("Engine manifest must be a regular file"));
    }
    if meta_fs.len() == 0 || meta_fs.len() > 1024 * 1024 {
        return Err(invalid("Engine manifest size is invalid"));
    }
    let source_dir = manifest_path
        .parent()
        .ok_or_else(|| invalid("Engine manifest has no parent folder"))?;
    let manifest_bytes = fs::read(manifest_path)?;
    let parsed =
        engine_payload::parse_manifest(&manifest_bytes).map_err(|e| invalid(e.to_string()))?;
    let backend = normalized_manifest_backend(&parsed.backend)?;
    let catalog_snapshot = state.engines.catalog_for_channel(&channel(state));
    let (catalog_id, list) = verify_imported_files(
        manifest_path,
        &manifest_bytes,
        &parsed,
        source_dir,
        &config.public_key,
        &catalog_snapshot,
        &backend,
    )?;
    gpu_notice::ensure_engine_supported(&backend)?;
    if !backend_supported_on_os(os, arch, &backend) {
        return Err(invalid(format!(
            "The {backend} engine payload is not supported on {os}"
        )));
    }
    if parsed.schema_version == 2 {
        let manifest_os = parsed.os.as_deref().unwrap_or("");
        if manifest_os != os {
            return Err(invalid(format!(
                "This engine package is for {manifest_os}, not {os}"
            )));
        }
        let manifest_arch = parsed.arch.as_deref().unwrap_or("");
        if manifest_arch != arch {
            return Err(invalid(format!(
                "This engine package is for {manifest_arch}, not {arch}"
            )));
        }
        if parsed.protocol_version != Some(PROTOCOL_VERSION) {
            return Err(invalid(
                "This engine package uses an incompatible worker protocol version",
            ));
        }
        if parsed.version.is_none() {
            return Err(invalid("Engine payload manifest is missing a version"));
        }
        if let (Some(cid), Some(mid)) = (&catalog_id, &parsed.engine_id) {
            if cid != mid {
                return Err(invalid(
                    "Engine manifest id does not match the signed catalog entry",
                ));
            }
        }
    }
    // The signed list names the engine and version; the manifest and a matching catalog entry agree.
    let engine_id = list.engine_id.clone();
    if catalog_id.as_ref().is_some_and(|cid| *cid != engine_id)
        || !parsed
            .version
            .as_deref()
            .is_none_or(|version| version == list.version)
        || !list.names(&engine_id, os, arch)
        || !list.describes(&parsed)
    {
        return Err(invalid(
            "The engine file list does not belong to this engine package or host",
        ));
    }
    let imported_version =
        semver::Version::parse(list.version.trim()).map_err(|e| invalid(e.to_string()))?;
    let bundled_path = state
        .bundled_engine_path
        .lock()
        .ok()
        .and_then(|guard| guard.clone());
    ensure_import_not_older(
        &state.paths,
        config,
        bundled_path.as_deref(),
        &backend,
        os,
        arch,
        &imported_version,
        installed_version,
    )?;
    let version_str = list.version.clone();

    let source_dir_owned = source_dir.to_path_buf();
    let manifest_bytes_owned = manifest_bytes;
    recover_before_staging(state, &engine_id)?;
    let staged = updates::stage_engine_with(
        &state.paths.next_root,
        &engine_id,
        |staged| {
            let files = engine_payload::install_manifest_with_files(
                &manifest_bytes_owned,
                &source_dir_owned,
                staged,
            )
            .map_err(|error| invalid(error.to_string()))?;
            Ok((files, list))
        },
        handshake,
    )?;
    let meta = EngineMeta {
        id: engine_id,
        backend: backend.clone(),
        os: os.to_string(),
        arch: arch.to_string(),
        protocol_version: PROTOCOL_VERSION,
        handshake_passed: true,
        verified_install: true,
        version: version_str,
        files: staged.files.clone(),
    };
    commit_installed_engine(state, app, staged, &meta)?;
    if backend != "cpu" {
        state.choose_device.store(true, Ordering::SeqCst);
    }
    if let Some(app) = app {
        emit_state_changed(app);
    }
    Ok(meta)
}

#[tauri::command]
pub async fn import_engine(
    state: State<'_, Arc<AppState>>,
    app: AppHandle,
    path: String,
) -> AppResult<()> {
    let granted = state.grants.check_engine_manifest(Path::new(&path))?;
    let state = state.inner().clone();
    let config = UpdateConfig::load();
    let version = app.package_info().version.to_string();
    tauri::async_runtime::spawn_blocking(move || {
        import_engine_for(
            &state,
            Some(&app),
            &config,
            &granted,
            &version,
            std::env::consts::OS,
            std::env::consts::ARCH,
            |exe| {
                crate::headless_smoke::run_worker_handshake(
                    exe,
                    Duration::from_secs(60),
                    true,
                    &state.paths.work_root,
                )
                .map(|_| ())
                .map_err(AppError::Worker)
            },
        )
        .map(|_| ())
    })
    .await
    .map_err(|e| invalid(e.to_string()))?
}

/// Installed engines that an earlier version of LocalSR left without a signed file list
/// and that can take one: those with valid host metadata, and the engine this host was
/// built for when it has no metadata (installed by the updaters of 0.4.0 to 0.5.0).
pub(crate) fn engines_without_file_list(
    next_root: &Path,
    compiled_id: &str,
    os: &str,
    arch: &str,
) -> Vec<String> {
    let engines = next_root.join("engines");
    let Ok(entries) =
        updates::real_engine_directory(&engines).and_then(|()| fs::read_dir(&engines))
    else {
        return Vec::new();
    };
    let mut ids = Vec::new();
    for entry in entries.flatten() {
        let id = entry.file_name().to_string_lossy().into_owned();
        if updates::engine_awaits_file_list(next_root, &id, compiled_id, os, arch) {
            ids.push(id);
        }
    }
    ids.sort();
    ids
}

/// Each engine that waits for its signed file list names why the last feed read did not
/// give it one.
pub(crate) fn show_file_list_errors(state: &AppState, installed: &mut [InstalledEngine]) {
    if let Ok(errors) = state.engines.file_list_errors.lock() {
        for engine in installed
            .iter_mut()
            .filter(|engine| engine.awaiting_file_list)
        {
            engine.file_list_error = errors.get(&engine.id).cloned();
        }
    }
}

/// Remember (or, with `None`, forget) why engine `id` did not get its signed file list.
fn note_file_list_error(state: &AppState, id: &str, error: Option<String>) {
    if let Ok(mut errors) = state.engines.file_list_errors.lock() {
        match error {
            Some(error) => errors.insert(id.to_owned(), error),
            None => errors.remove(id),
        };
    }
}

/// Fetch the signed file lists that the verified catalog `entries`, read from the feed just
/// now, name for the installed engines `ids`, and keep each with its engine once the
/// engine's files match it (updates::anchor_installed_engine). An engine the entries do
/// not name, or whose files differ from its list, is marked for reinstallation; one whose
/// list could not be fetched waits for the next read. Returns the engines that now have
/// their list.
#[allow(clippy::too_many_arguments)]
pub(crate) async fn anchor_installed_engines(
    state: &Arc<AppState>,
    app: Option<&AppHandle>,
    config: &UpdateConfig,
    entries: &[VerifiedCatalogEntry],
    ids: Vec<String>,
    os: &str,
    arch: &str,
    handshake: impl Fn(&Path) -> bool + Clone + Send + 'static,
) -> Vec<String> {
    let mut anchored = Vec::new();
    for id in ids {
        if engine_id_blocked_for_hardware(&state.paths.next_root, &id, config) {
            continue;
        }
        let Some(entry) = entries.iter().find(|entry| entry.engine_id == id) else {
            let backend = Some(config.backend.clone())
                .filter(|backend| !backend.is_empty())
                .or_else(|| infer_backend_from_id(&id))
                .unwrap_or_default();
            if let (Ok(_busy), Ok(_engine_files)) = (
                updates::acquire_engine_exclusive(state),
                lock(&state.worker.engine_files),
            ) {
                updates::mark_engine_without_list_for_reinstall(
                    &state.paths.next_root,
                    &id,
                    &backend,
                    os,
                    arch,
                );
            }
            note_file_list_error(state, &id, None);
            continue;
        };
        if gpu_notice::ensure_engine_supported(&entry.backend).is_err() {
            continue;
        }
        let Some(file) = entry.engine.files.clone() else {
            continue;
        };
        let cache = state
            .paths
            .next_root
            .join("updates")
            .join("engine-cache")
            .join(&id);
        let fetched = async {
            fs::create_dir_all(&cache)?;
            download_file_resumable(&file, &cache, config, &AtomicBool::new(false), &mut |_| {})
                .await?;
            let bytes = updates::read_verified(&cache.join(&file.name), &file, &config.public_key);
            let _ = fs::remove_file(cache.join(&file.name));
            let _ = fs::remove_dir(&cache);
            crate::engine_files::EngineFileList::verify(
                &bytes?,
                &file.signature,
                &config.public_key,
            )
        }
        .await;
        let list = match fetched {
            Ok(list) => list,
            Err(error) => {
                eprintln!("LocalSR could not fetch the file list of engine {id}: {error}");
                note_file_list_error(
                    state,
                    &id,
                    Some(format!("Could not download its file list: {error}")),
                );
                continue;
            }
        };
        let state_for_check = state.clone();
        let id_for_check = id.clone();
        let compiled_id = config.engine_id.clone();
        let (os_owned, arch_owned) = (os.to_owned(), arch.to_owned());
        let handshake = handshake.clone();
        // Hashing runs off the async threads, under the lock a worker start takes.
        let checked = tauri::async_runtime::spawn_blocking(move || -> AppResult<()> {
            let _busy = updates::acquire_engine_exclusive(&state_for_check)?;
            let _engine_files = lock(&state_for_check.worker.engine_files)?;
            updates::anchor_installed_engine(
                &state_for_check.paths.next_root,
                &id_for_check,
                &list,
                &compiled_id,
                &os_owned,
                &arch_owned,
                handshake,
            )
        })
        .await
        .map_err(|error| invalid(error.to_string()))
        .and_then(|result| result);
        match checked {
            Ok(()) => {
                note_file_list_error(state, &id, None);
                anchored.push(id);
            }
            Err(error) => {
                eprintln!(
                    "LocalSR could not check engine {id} against its signed file list: {error}"
                );
                note_file_list_error(
                    state,
                    &id,
                    Some(format!("Could not check it against its file list: {error}")),
                );
            }
        }
    }
    if let Some(app) = app {
        emit_state_changed(app);
    }
    // Kept lists and engines marked for reinstallation alike settle a start that waited.
    worker::start_after_file_list(state, app);
    anchored
}

fn start_handshake(work_root: PathBuf) -> impl Fn(&Path) -> bool + Clone + Send + 'static {
    move |executable| {
        crate::headless_smoke::run_worker_handshake(
            executable,
            Duration::from_secs(60),
            true,
            &work_root,
        )
        .is_ok()
    }
}

/// After the catalog `entries` were read from the feed: every installed engine without a
/// signed list gets the one its catalog entry names.
pub(crate) async fn anchor_from_catalog(
    state: &Arc<AppState>,
    app: Option<&AppHandle>,
    config: &UpdateConfig,
    entries: &[VerifiedCatalogEntry],
) {
    if crate::distribution::managed_by_store() || !config.enabled() {
        return;
    }
    let (os, arch) = (std::env::consts::OS, std::env::consts::ARCH);
    let ids = engines_without_file_list(&state.paths.next_root, &config.engine_id, os, arch);
    if ids.is_empty() {
        return;
    }
    let handshake = start_handshake(state.paths.work_root.clone());
    anchor_installed_engines(state, app, config, entries, ids, os, arch, handshake).await;
}

fn hardware_fallback_is_running(state: &AppState, id: &str) -> bool {
    gpu_notice::engine_recommendation()
        .cuda_fallback()
        .is_some()
        && worker::last_run_engine_id(state).as_deref() == Some(id)
}

fn engine_id_blocked_for_hardware(next_root: &Path, id: &str, config: &UpdateConfig) -> bool {
    let fallback = gpu_notice::engine_recommendation().cuda_fallback();
    if fallback.is_none() {
        return false;
    }
    let backend = read_engine_meta(next_root, id)
        .map(|meta| meta.backend)
        .or_else(|| (id == config.engine_id).then(|| config.backend.clone()))
        .or_else(|| infer_backend_from_id(id));
    backend.is_some_and(|backend| crate::types::nvidia_backend_blocked(&backend, fallback))
}

/// The installed engines a start would check against the signed lists the update feed
/// names (the active one and the one this host was built for, when an earlier version
/// installed them), and whether this start may read the feed for them.
fn bundled_supersedes_engine_id(
    state: &AppState,
    config: &UpdateConfig,
    os: &str,
    arch: &str,
    id: &str,
) -> bool {
    let host = updates::HostEngine {
        compiled_id: &config.engine_id,
        backend: &config.backend,
        os,
        arch,
        store: crate::distribution::managed_by_store(),
        cuda_fallback: crate::gpu_notice::engine_recommendation().cuda_fallback(),
    };
    let bundled_available = state
        .bundled_engine_path
        .lock()
        .ok()
        .and_then(|guard| guard.clone())
        .is_some_and(|bundled| host.compatible_bundle(Some(bundled)).is_some());
    updates::bundled_supersedes_installed_engine(
        &state.paths,
        &host,
        bundled_available,
        id,
        env!("CARGO_PKG_VERSION"),
    )
}

fn engines_to_anchor_at_start(
    state: &AppState,
    config: &UpdateConfig,
    os: &str,
    arch: &str,
) -> (Vec<String>, bool) {
    let next_root = &state.paths.next_root;
    let active = fs::read_to_string(next_root.join("active-engine.txt"))
        .ok()
        .map(|raw| raw.trim().to_owned());
    let ids: Vec<String> = engines_without_file_list(next_root, &config.engine_id, os, arch)
        .into_iter()
        .filter(|id| active.as_deref() == Some(id.as_str()) || *id == config.engine_id)
        .filter(|id| !engine_id_blocked_for_hardware(next_root, id, config))
        .filter(|id| !bundled_supersedes_engine_id(state, config, os, arch, id))
        .collect();
    let allowed = lock(&state.settings).is_ok_and(|settings| {
        settings.privacy_choice_made
            && (settings.check_updates_at_launch
                || ids
                    .iter()
                    .any(|id| updates::pending_engine_token(next_root, id).is_some()))
    });
    (ids, allowed)
}

/// The start-up notice while an engine an earlier version installed waits for its signed
/// file list because LocalSR does not read the update feed at launch.
pub(crate) fn engine_waiting_notice(
    state: &AppState,
    config: &UpdateConfig,
    os: &str,
    arch: &str,
) -> Option<String> {
    if crate::distribution::managed_by_store() || !config.enabled() {
        return None;
    }
    let (ids, allowed) = engines_to_anchor_at_start(state, config, os, arch);
    let asked = lock(&state.settings).is_ok_and(|settings| settings.privacy_choice_made);
    (!ids.is_empty() && !allowed && asked).then(|| {
        "LocalSR checks the engine you installed earlier against its signed file list once \
         before it uses that engine again. Choose Check for Updates… once, then restart \
         LocalSR. Offline, import this version's engine package with its .engine-files.json \
         under Settings › Performance › Engine."
            .to_owned()
    })
}

/// At start, before an engine is chosen. An engine an earlier version installed (the
/// update that just ran, for one) has no signed file list yet and is not started without
/// one. Its list is fetched from the update feed when LocalSR may read the feed at launch,
/// or when that engine was installed by the update the user just ran.
pub(crate) fn anchor_installed_engines_at_start(state: &Arc<AppState>, app: &AppHandle) {
    let config = UpdateConfig::load();
    if crate::distribution::managed_by_store() || !config.enabled() {
        return;
    }
    let (os, arch) = (std::env::consts::OS, std::env::consts::ARCH);
    let (ids, allowed) = engines_to_anchor_at_start(state, &config, os, arch);
    if ids.is_empty() || !allowed {
        return;
    }
    if let Ok(mut runtime) = state.runtime.lock() {
        runtime.status_title = "Checking the inference engine".into();
        runtime.status_detail =
            "LocalSR downloads the signed file list of the installed engine and checks it once."
                .into();
    }
    emit_state_changed(app);
    let feed_channel = channel(state);
    let version = app.package_info().version.to_string();
    let handshake = start_handshake(state.paths.work_root.clone());
    let fetched = tauri::async_runtime::block_on(async {
        tokio::time::timeout(Duration::from_secs(60), async {
            let feed = fetch_feed_json(&config, &feed_channel).await?;
            let entries =
                parse_feed_engines_for(&feed, &config, &feed_channel, &version, os, arch)?;
            Ok::<_, AppError>(
                anchor_installed_engines(
                    state,
                    Some(app),
                    &config,
                    &entries,
                    ids,
                    os,
                    arch,
                    handshake,
                )
                .await,
            )
        })
        .await
    });
    match fetched {
        Ok(Ok(_)) => {}
        Ok(Err(error)) => {
            eprintln!("LocalSR could not read the update feed for engine file lists: {error}")
        }
        Err(_) => eprintln!("LocalSR stopped waiting for the update feed's engine file lists"),
    }
}

// --- On-demand macOS arm64 MLX runtime component (FIX-PLAN P6) -----------------------------

const MLX_COMPONENT_SCHEMA: u32 = 1;
const MLX_SIGNED_MANIFEST_FILE: &str = "mlx-component.signed.json";
const MLX_ACTIVE_FILE: &str = "active.txt";
const MAX_MLX_MANIFEST_BYTES: usize = 32 * 1024 * 1024;
const MAX_MLX_UNPACKED_BYTES: u64 = 4 * 1024 * 1024 * 1024;
const REQUIRED_MLX_FILES: [&str; 2] = ["mlx/lib/libmlx.dylib", "mlx/lib/mlx.metallib"];

#[derive(Clone, Debug, Deserialize, Serialize, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
pub struct MlxComponentArchiveSpec {
    pub filename: String,
    pub size: u64,
    pub sha256: String,
}

#[derive(Clone, Debug, Deserialize, Serialize, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
pub struct MlxComponentManifest {
    pub schema_version: u32,
    pub component: String,
    pub format: String,
    pub version: String,
    pub mlx_version: String,
    pub python_abi: String,
    pub os: String,
    pub arch: String,
    pub protocol_version: u32,
    pub component_id: String,
    pub archive: MlxComponentArchiveSpec,
    pub file_count: u64,
    pub unpacked_bytes: u64,
    pub files: Vec<engine_payload::InstalledEngineFile>,
}

#[derive(Clone, Debug)]
pub struct VerifiedMlxComponentManifest {
    pub manifest: MlxComponentManifest,
    pub document: String,
    pub signature: String,
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct StoredMlxComponentManifest {
    document: String,
    signature: String,
}

fn is_valid_sha256_hex(value: &str) -> bool {
    value.len() == 64
        && value
            .bytes()
            .all(|byte| byte.is_ascii_hexdigit() && !byte.is_ascii_uppercase())
}

fn mlx_supported_on(os: &str, arch: &str) -> bool {
    os == "macos" && arch == "aarch64"
}

pub(crate) fn mlx_components_root(next_root: &Path) -> PathBuf {
    next_root.join("components").join("mlx")
}

fn ensure_real_dir_if_exists(path: &Path) -> AppResult<bool> {
    match fs::symlink_metadata(path) {
        Ok(meta) => {
            if meta.file_type().is_symlink() || !meta.file_type().is_dir() {
                return Err(invalid(format!(
                    "MLX component path is not a regular directory: {}",
                    path.display()
                )));
            }
            Ok(true)
        }
        Err(error) if error.kind() == io::ErrorKind::NotFound => Ok(false),
        Err(error) => Err(error.into()),
    }
}

fn ensure_real_component_parents(next_root: &Path) -> AppResult<PathBuf> {
    let components = next_root.join("components");
    if !ensure_real_dir_if_exists(&components)? {
        fs::create_dir(&components)?;
    }
    let mlx_root = components.join("mlx");
    if !ensure_real_dir_if_exists(&mlx_root)? {
        fs::create_dir(&mlx_root)?;
    }
    Ok(mlx_root)
}

pub(crate) fn mlx_component_install_root(
    next_root: &Path,
    component_id: &str,
) -> AppResult<PathBuf> {
    if !safe_id(component_id) {
        return Err(invalid("Invalid MLX component identifier"));
    }
    let components = next_root.join("components");
    let _ = ensure_real_dir_if_exists(&components)?;
    let mlx_root = components.join("mlx");
    let _ = ensure_real_dir_if_exists(&mlx_root)?;
    Ok(mlx_root.join(component_id))
}

/// Verify the minisign signature, schema, target platform, required MLX assets, and file
/// listing of an MLX component manifest.
pub(crate) fn verify_mlx_component_manifest(
    bytes: &[u8],
    signature_text: &str,
    public_key: &str,
    expected_os: &str,
    expected_arch: &str,
) -> AppResult<VerifiedMlxComponentManifest> {
    let refused = || invalid("The MLX component manifest is not signed by this release's key");
    if bytes.is_empty() || bytes.len() > MAX_MLX_MANIFEST_BYTES || public_key.is_empty() {
        return Err(refused());
    }
    key(public_key)?
        .verify(bytes, &signature(signature_text)?, false)
        .map_err(|_| refused())?;
    let document = std::str::from_utf8(bytes)
        .map_err(|_| invalid("The MLX component manifest is not valid UTF-8"))?;
    let manifest: MlxComponentManifest = serde_json::from_str(document)
        .map_err(|error| invalid(format!("The MLX component manifest is invalid: {error}")))?;
    if manifest.schema_version != MLX_COMPONENT_SCHEMA
        || manifest.component != "mlx"
        || manifest.format != "tar.gz"
        || !mlx_supported_on(&manifest.os, &manifest.arch)
        || manifest.os != expected_os
        || manifest.arch != expected_arch
        || manifest.protocol_version != PROTOCOL_VERSION
        || semver::Version::parse(manifest.version.trim()).is_err()
        || manifest.mlx_version.trim().is_empty()
        || manifest.python_abi.trim().is_empty()
        || !safe_id(&manifest.component_id)
        || !safe_file_name(&manifest.archive.filename)
        || manifest.archive.size == 0
        || manifest.archive.size >= 2 * 1024u64.pow(3)
        || !is_valid_sha256_hex(&manifest.archive.sha256)
        || manifest.file_count == 0
        || manifest.file_count > 50_000
        || manifest.unpacked_bytes == 0
        || manifest.unpacked_bytes > MAX_MLX_UNPACKED_BYTES
        || manifest.files.len() as u64 != manifest.file_count
    {
        return Err(invalid(
            "MLX component manifest metadata does not match this platform or schema",
        ));
    }
    crate::engine_chunks::check_no_filesystem_aliases(
        manifest.files.iter().map(|entry| entry.path.as_str()),
    )?;
    let mut total_size = 0u64;
    let mut listed_paths = HashSet::with_capacity(manifest.files.len());
    for entry in &manifest.files {
        let rel = Path::new(&entry.path);
        if !engine_payload::safe_relative(rel)
            || engine_payload::canonical_relative_path(rel) != entry.path
            || !is_valid_sha256_hex(&entry.sha256)
            || !listed_paths.insert(entry.path.as_str())
        {
            return Err(invalid(
                "MLX component manifest contains an invalid file entry",
            ));
        }
        total_size = total_size
            .checked_add(entry.size)
            .ok_or_else(|| invalid("MLX component unpacked size overflow"))?;
    }
    if total_size != manifest.unpacked_bytes {
        return Err(invalid(
            "MLX component manifest file sizes do not match unpacked_bytes",
        ));
    }
    for required in REQUIRED_MLX_FILES {
        if !listed_paths.contains(required) {
            return Err(invalid(format!(
                "MLX component manifest is missing required runtime file {required}"
            )));
        }
    }
    Ok(VerifiedMlxComponentManifest {
        manifest,
        document: document.to_owned(),
        signature: signature_text.trim().to_owned(),
    })
}

fn verify_mlx_runtime_files(
    runtime_dir: &Path,
    expected_files: &[engine_payload::InstalledEngineFile],
) -> AppResult<()> {
    if !ensure_real_dir_if_exists(runtime_dir)? {
        return Err(invalid("MLX component runtime directory is missing"));
    }
    let mut expected: HashMap<&str, &engine_payload::InstalledEngineFile> = expected_files
        .iter()
        .map(|entry| (entry.path.as_str(), entry))
        .collect();
    let mut stack = vec![runtime_dir.to_path_buf()];
    while let Some(dir) = stack.pop() {
        for entry in fs::read_dir(&dir)? {
            let entry = entry?;
            let path = entry.path();
            let meta = fs::symlink_metadata(&path)?;
            if meta.file_type().is_symlink() {
                return Err(invalid("MLX component contains a symbolic link"));
            }
            if meta.file_type().is_dir() {
                stack.push(path);
                continue;
            }
            if !meta.file_type().is_file() {
                return Err(invalid("MLX component contains a non-regular file"));
            }
            let relative = path
                .strip_prefix(runtime_dir)
                .map_err(|_| invalid("MLX component file escaped runtime directory"))?;
            let canonical = engine_payload::canonical_relative_path(relative);
            let Some(expected_entry) = expected.remove(canonical.as_str()) else {
                return Err(invalid(format!(
                    "Unexpected file in MLX component runtime: {canonical}"
                )));
            };
            if meta.len() != expected_entry.size {
                return Err(invalid(format!(
                    "MLX component file size mismatch: {canonical}"
                )));
            }
            let (actual_size, actual_sha) = engine_payload::sha256_file(&path)?;
            if actual_size != expected_entry.size || actual_sha != expected_entry.sha256 {
                return Err(invalid(format!(
                    "MLX component file checksum mismatch: {canonical}"
                )));
            }
        }
    }
    if !expected.is_empty() {
        return Err(invalid("MLX component runtime is missing signed files"));
    }
    Ok(())
}

fn read_verified_installed_mlx(
    next_root: &Path,
    public_key: &str,
    os: &str,
    arch: &str,
) -> Option<(VerifiedMlxComponentManifest, PathBuf)> {
    if !mlx_supported_on(os, arch) || public_key.is_empty() {
        return None;
    }
    if !ensure_real_dir_if_exists(&next_root.join("components")).ok()? {
        return None;
    }
    let mlx_root = mlx_components_root(next_root);
    if !ensure_real_dir_if_exists(&mlx_root).ok()? {
        return None;
    }
    let active_path = mlx_root.join(MLX_ACTIVE_FILE);
    let active_meta = fs::symlink_metadata(&active_path).ok()?;
    if active_meta.file_type().is_symlink()
        || !active_meta.file_type().is_file()
        || active_meta.len() > 256
    {
        return None;
    }
    let id = fs::read_to_string(&active_path).ok()?.trim().to_owned();
    if !safe_id(&id) {
        return None;
    }
    let install_root = mlx_root.join(&id);
    if !ensure_real_dir_if_exists(&install_root).ok()? {
        return None;
    }
    let signed_path = install_root.join(MLX_SIGNED_MANIFEST_FILE);
    let signed_meta = fs::symlink_metadata(&signed_path).ok()?;
    if signed_meta.file_type().is_symlink()
        || !signed_meta.file_type().is_file()
        || signed_meta.len() > 2 * MAX_MLX_MANIFEST_BYTES as u64
    {
        return None;
    }
    let stored: StoredMlxComponentManifest =
        serde_json::from_slice(&fs::read(&signed_path).ok()?).ok()?;
    let verified = verify_mlx_component_manifest(
        stored.document.as_bytes(),
        &stored.signature,
        public_key,
        os,
        arch,
    )
    .ok()?;
    if verified.manifest.component_id != id {
        return None;
    }
    let runtime_dir = install_root.join("runtime");
    verify_mlx_runtime_files(&runtime_dir, &verified.manifest.files).ok()?;
    Some((verified, runtime_dir))
}

/// Resolve an already-installed, release-signed MLX runtime folder completely offline.
pub(crate) fn resolve_installed_mlx_runtime_dir_for(
    next_root: &Path,
    public_key: &str,
    os: &str,
    arch: &str,
) -> Option<PathBuf> {
    read_verified_installed_mlx(next_root, public_key, os, arch).map(|(_, dir)| dir)
}

pub(crate) fn installed_mlx_runtime_dir(next_root: &Path) -> Option<PathBuf> {
    let config = UpdateConfig::load();
    resolve_installed_mlx_runtime_dir_for(
        next_root,
        &config.public_key,
        std::env::consts::OS,
        std::env::consts::ARCH,
    )
}

pub(crate) fn parse_feed_mlx_component_for(
    raw_json: &serde_json::Value,
    config: &UpdateConfig,
    feed_channel: &str,
    installed_version: &str,
    os: &str,
    arch: &str,
) -> AppResult<Option<VerifiedMlxCatalogEntry>> {
    if !mlx_supported_on(os, arch) {
        return Ok(None);
    }
    let config = &config.feed_config();
    let feed_version = raw_json["version"]
        .as_str()
        .ok_or_else(|| invalid("Update feed is missing a release version"))?;
    let platforms = raw_json["platforms"]
        .as_object()
        .ok_or_else(|| invalid("Update feed is missing platform entries"))?;
    let target_key = format!("darwin-aarch64-mps-{}", config.kind);
    let Some(entry) = platforms.get(&target_key) else {
        return Ok(None);
    };
    let localsr = &entry["localsr"];
    if localsr.is_null() {
        return Ok(None);
    }
    let contract: ReleaseContract = serde_json::from_value(localsr.clone())?;
    if contract.protocol != PROTOCOL_VERSION {
        return Ok(None);
    }
    validate_contract_for_backend(config, "mps", feed_channel, feed_version, &contract, true)?;
    verify_statement_for_entry(
        config,
        &target_key,
        "mps",
        feed_channel,
        feed_version,
        installed_version,
        &contract,
        false,
    )?;
    let Some(component) = contract.mlx_component else {
        return Ok(None);
    };
    if !safe_id(&component.id) {
        return Err(invalid("Invalid MLX component id in update feed"));
    }
    let size = component
        .manifest
        .size
        .checked_add(component.archive.size)
        .ok_or_else(|| invalid("MLX component size overflow"))?;
    Ok(Some(VerifiedMlxCatalogEntry {
        component_id: component.id.clone(),
        version: feed_version.to_owned(),
        size,
        component,
    }))
}

fn publish_mlx_status(state: &AppState, app: Option<&AppHandle>, status: &MlxDownloadStatus) {
    if let Ok(mut stored) = state.engines.mlx_status.lock() {
        *stored = status.clone();
    }
    if let Some(app) = app {
        let _ = app.emit(
            "mlx-component-status",
            serde_json::json!({
                "stage": status.stage,
                "component_id": status.component_id,
                "downloaded": status.downloaded,
                "total": status.total,
                "error": status.error,
            }),
        );
    }
}

fn mlx_component_snapshot_for(
    state: &AppState,
    config: &UpdateConfig,
    os: &str,
    arch: &str,
) -> Option<MlxComponentSnapshot> {
    if !mlx_supported_on(os, arch) {
        return None;
    }
    let installed_info =
        read_verified_installed_mlx(&state.paths.next_root, &config.public_key, os, arch);
    let catalog_entry = state.engines.mlx_catalog_for_channel(&channel(state));
    let status = state
        .engines
        .mlx_status
        .lock()
        .map(|guard| guard.clone())
        .unwrap_or_default();
    let stage = if status.stage.is_empty() {
        if installed_info.is_some() {
            "installed".to_owned()
        } else {
            "idle".to_owned()
        }
    } else {
        status.stage
    };
    let installed = installed_info.is_some();
    let component_id = installed_info
        .as_ref()
        .map(|(verified, _)| verified.manifest.component_id.clone())
        .or_else(|| {
            catalog_entry
                .as_ref()
                .map(|entry| entry.component_id.clone())
        })
        .or_else(|| (!status.component_id.is_empty()).then_some(status.component_id));
    let version = installed_info
        .as_ref()
        .map(|(verified, _)| verified.manifest.mlx_version.clone())
        .or_else(|| catalog_entry.as_ref().map(|entry| entry.version.clone()));
    let size = catalog_entry
        .as_ref()
        .map(|entry| entry.size)
        .or_else(|| {
            installed_info
                .as_ref()
                .map(|(verified, _)| verified.manifest.unpacked_bytes)
        })
        .unwrap_or(0);
    Some(MlxComponentSnapshot {
        installed,
        available: catalog_entry.is_some(),
        component_id,
        version,
        size,
        stage,
        downloaded: status.downloaded,
        total: status.total,
        error: status.error,
    })
}

fn extract_and_commit_mlx_component(
    next_root: &Path,
    verified: &VerifiedMlxComponentManifest,
    archive_path: &Path,
) -> AppResult<PathBuf> {
    let manifest = &verified.manifest;
    let archive_meta = fs::symlink_metadata(archive_path)
        .map_err(|_| invalid("MLX component archive does not exist"))?;
    if archive_meta.file_type().is_symlink() || !archive_meta.file_type().is_file() {
        return Err(invalid("MLX component archive must be a regular file"));
    }
    let (archive_size, archive_sha) = engine_payload::sha256_file(archive_path)?;
    if archive_size != manifest.archive.size || archive_sha != manifest.archive.sha256 {
        return Err(invalid("MLX component archive checksum or size mismatch"));
    }

    let mlx_root = ensure_real_component_parents(next_root)?;
    require_space(
        available_space(&mlx_root)?,
        manifest
            .unpacked_bytes
            .checked_add(32 * 1024 * 1024)
            .ok_or_else(|| invalid("MLX component unpacked size overflow"))?,
    )?;

    let staging = mlx_root.join(format!(".staging-{}", uuid::Uuid::new_v4()));
    let runtime_staging = staging.join("runtime");
    fs::create_dir_all(&runtime_staging)?;

    let unpack_result: AppResult<()> = (|| {
        let file = File::open(archive_path)?;
        let mut archive = tar::Archive::new(GzDecoder::new(file));
        archive.set_overwrite(false);
        let mut expected: HashMap<&str, &engine_payload::InstalledEngineFile> = manifest
            .files
            .iter()
            .map(|entry| (entry.path.as_str(), entry))
            .collect();
        let mut count = 0u64;
        let mut total_bytes = 0u64;
        let mut seen_lower = HashSet::with_capacity(manifest.files.len());
        let mut folders = HashSet::from([staging.clone(), runtime_staging.clone()]);
        for entry in archive.entries()? {
            let mut entry = entry?;
            let relative = entry.path()?.into_owned();
            if !engine_payload::safe_relative(&relative) || !entry.header().entry_type().is_file() {
                return Err(invalid(
                    "MLX component archive contains an unsafe or non-file entry",
                ));
            }
            let canonical = engine_payload::canonical_relative_path(&relative);
            if !seen_lower.insert(canonical.to_lowercase()) {
                return Err(invalid("MLX component archive contains duplicate entries"));
            }
            let Some(expected_file) = expected.remove(canonical.as_str()) else {
                return Err(invalid(format!(
                    "MLX component archive contains an unlisted file: {canonical}"
                )));
            };
            let entry_size = entry.size();
            count += 1;
            total_bytes = total_bytes
                .checked_add(entry_size)
                .ok_or_else(|| invalid("MLX component unpacked size overflow"))?;
            if count > manifest.file_count || total_bytes > manifest.unpacked_bytes {
                return Err(invalid("MLX component archive exceeds its manifest"));
            }
            if !entry.unpack_in(&runtime_staging)? {
                return Err(invalid(
                    "MLX component archive entry escaped staging directory",
                ));
            }
            let unpacked = runtime_staging.join(&relative);
            update_storage::sync_file(&unpacked)?;
            let (actual_size, actual_sha) = engine_payload::sha256_file(&unpacked)?;
            if actual_size != expected_file.size || actual_sha != expected_file.sha256 {
                return Err(invalid(format!(
                    "MLX component unpacked file digest mismatch: {canonical}"
                )));
            }
            let mut cursor = unpacked.parent();
            while let Some(parent) = cursor.filter(|p| p.starts_with(&runtime_staging)) {
                if !folders.insert(parent.to_path_buf()) {
                    break;
                }
                cursor = parent.parent();
            }
        }
        let mut decoded = archive.into_inner();
        let mut tail = (&mut decoded).take(1024 * 1024 + 1);
        if io::copy(&mut tail, &mut io::sink())? > 1024 * 1024 {
            return Err(invalid("MLX component archive has excess trailing data"));
        }
        if count != manifest.file_count
            || total_bytes != manifest.unpacked_bytes
            || !expected.is_empty()
        {
            return Err(invalid("MLX component archive is incomplete"));
        }
        let stored = StoredMlxComponentManifest {
            document: verified.document.clone(),
            signature: verified.signature.clone(),
        };
        update_storage::write_atomic(
            &staging.join(MLX_SIGNED_MANIFEST_FILE),
            &serde_json::to_vec(&stored)?,
        )?;
        for folder in &folders {
            update_storage::sync_dir(folder)?;
        }
        Ok(())
    })();

    if let Err(error) = unpack_result {
        let _ = fs::remove_dir_all(&staging);
        return Err(error);
    }

    let destination = mlx_component_install_root(next_root, &manifest.component_id)?;
    let retired = mlx_root.join(format!(".retired-{}", uuid::Uuid::new_v4()));
    let had_existing = ensure_real_dir_if_exists(&destination)?;
    if had_existing {
        fs::rename(&destination, &retired)?;
    }
    if let Err(error) = fs::rename(&staging, &destination) {
        if had_existing {
            let _ = fs::rename(&retired, &destination);
        }
        let _ = fs::remove_dir_all(&staging);
        return Err(error.into());
    }
    update_storage::sync_dir(&mlx_root)?;
    if had_existing {
        let _ = fs::remove_dir_all(&retired);
    }
    update_storage::write_atomic(
        &mlx_root.join(MLX_ACTIVE_FILE),
        manifest.component_id.as_bytes(),
    )?;
    Ok(destination.join("runtime"))
}

fn commit_mlx_component_with(
    state: &Arc<AppState>,
    verified: &VerifiedMlxComponentManifest,
    archive_path: &Path,
    restart: Option<&dyn Fn() -> AppResult<()>>,
) -> AppResult<PathBuf> {
    let _scheduler = lock(&state.scheduler)?;
    ensure_not_managed_or_busy(state)?;
    ensure_no_running_jobs(state)?;
    if state.engines.cancel.load(Ordering::SeqCst) {
        return Err(invalid("Engine download cancelled"));
    }
    let engine_files = lock(&state.worker.engine_files)?;
    let runtime_dir =
        extract_and_commit_mlx_component(&state.paths.next_root, verified, archive_path)?;
    drop(engine_files);
    if let Some(restart) = restart {
        restart()?;
    }
    Ok(runtime_dir)
}

/// Install an MLX component from a local folder containing the signed manifest and archive
/// (offline import and test helper).
#[cfg(test)]
pub(crate) fn install_mlx_component_from_dir_for(
    state: &Arc<AppState>,
    app: Option<&AppHandle>,
    config: &UpdateConfig,
    manifest_path: &Path,
    os: &str,
    arch: &str,
) -> AppResult<PathBuf> {
    if !mlx_supported_on(os, arch) {
        return Err(invalid(
            "The MLX component is only available on Apple Silicon Macs",
        ));
    }
    ensure_not_managed_or_busy(state)?;
    ensure_no_running_jobs(state)?;
    let _busy = updates::acquire_engine_exclusive(state)?;
    state.engines.cancel.store(false, Ordering::SeqCst);

    let meta_fs = fs::symlink_metadata(manifest_path)
        .map_err(|_| invalid("The selected MLX component manifest does not exist"))?;
    if meta_fs.file_type().is_symlink() || !meta_fs.file_type().is_file() {
        return Err(invalid("MLX component manifest must be a regular file"));
    }
    if meta_fs.len() == 0 || meta_fs.len() > MAX_MLX_MANIFEST_BYTES as u64 {
        return Err(invalid("MLX component manifest size is invalid"));
    }
    let source_dir = manifest_path
        .parent()
        .ok_or_else(|| invalid("MLX component manifest has no parent folder"))?;
    let manifest_bytes = fs::read(manifest_path)?;
    let manifest_sig = read_signature_file(manifest_path)?;
    let verified = verify_mlx_component_manifest(
        &manifest_bytes,
        &manifest_sig,
        &config.public_key,
        os,
        arch,
    )?;
    let archive_path = source_dir.join(&verified.manifest.archive.filename);
    let archive_sig = read_signature_file(&archive_path)?;
    let archive_spec = DownloadFile {
        name: verified.manifest.archive.filename.clone(),
        url: String::new(),
        size: verified.manifest.archive.size,
        sha256: verified.manifest.archive.sha256.clone(),
        signature: archive_sig,
    };
    verify_file(&archive_path, &archive_spec, &config.public_key)?;

    let restart = app.map(|app| move || worker::restart_for_engine_switch(state, app));
    let runtime_dir = commit_mlx_component_with(
        state,
        &verified,
        &archive_path,
        restart
            .as_ref()
            .map(|restart| restart as &dyn Fn() -> AppResult<()>),
    )?;
    if let Some(app) = app {
        emit_state_changed(app);
    }
    Ok(runtime_dir)
}

type RestartHook = Arc<dyn Fn() -> AppResult<()> + Send + Sync>;

/// Download, verify, and install the signed on-demand MLX component from the update feed.
pub(crate) async fn install_mlx_component_for(
    state: &Arc<AppState>,
    app: Option<&AppHandle>,
    config: &UpdateConfig,
    installed_version: &str,
    os: &str,
    arch: &str,
) -> AppResult<PathBuf> {
    let restart: Option<RestartHook> = app.map(|app| {
        let state = state.clone();
        let app = app.clone();
        Arc::new(move || worker::restart_for_engine_switch(&state, &app)) as RestartHook
    });
    install_mlx_component_with(state, app, config, installed_version, os, arch, restart).await
}

async fn install_mlx_component_with(
    state: &Arc<AppState>,
    app: Option<&AppHandle>,
    config: &UpdateConfig,
    installed_version: &str,
    os: &str,
    arch: &str,
    restart: Option<RestartHook>,
) -> AppResult<PathBuf> {
    if !mlx_supported_on(os, arch) {
        return Err(invalid(
            "The MLX component is only available on Apple Silicon Macs",
        ));
    }
    ensure_not_managed_or_busy(state)?;
    if !lock(&state.settings)?.privacy_choice_made {
        return Err(invalid("Choose update privacy settings first"));
    }
    ensure_no_running_jobs(state)?;
    let _busy = updates::acquire_engine_exclusive(state)?;
    state.engines.cancel.store(false, Ordering::SeqCst);

    let install_channel = channel(state);
    let gen_before = state.engines.channel_generation.load(Ordering::SeqCst);
    let entry = {
        let existing = state.engines.mlx_catalog_for_channel(&install_channel);
        match existing {
            Some(entry) => entry,
            None => {
                let feed_json = fetch_feed_json(config, &install_channel).await?;
                if state.engines.channel_generation.load(Ordering::SeqCst) != gen_before
                    || channel(state) != install_channel
                {
                    return Err(invalid("Update channel changed during MLX installation"));
                }
                let parsed = parse_feed_mlx_component_for(
                    &feed_json,
                    config,
                    &install_channel,
                    installed_version,
                    os,
                    arch,
                )?
                .ok_or_else(|| {
                    invalid("No signed MLX component package was found in the update feed")
                })?;
                state
                    .engines
                    .set_mlx_catalog_for_channel(&install_channel, Some(parsed.clone()));
                parsed
            }
        }
    };

    if let Some((installed, runtime_dir)) =
        read_verified_installed_mlx(&state.paths.next_root, &config.public_key, os, arch)
    {
        if installed.manifest.component_id == entry.component_id {
            let status = MlxDownloadStatus {
                stage: "installed".into(),
                component_id: entry.component_id,
                downloaded: entry.size,
                total: entry.size,
                error: None,
            };
            publish_mlx_status(state, app, &status);
            return Ok(runtime_dir);
        }
    }

    let component = entry.component.clone();
    let component_id = entry.component_id.clone();
    let cache_dir = state
        .paths
        .next_root
        .join("updates")
        .join("component-cache")
        .join("mlx")
        .join(&component_id);
    fs::create_dir_all(&cache_dir)?;

    let already_present = file_on_disk_progress(&cache_dir, &component.manifest)
        .saturating_add(file_on_disk_progress(&cache_dir, &component.archive));
    let total = entry.size;
    let remaining = total.saturating_sub(already_present);
    require_space(
        available_space(&cache_dir)?,
        remaining
            .checked_add(128 * 1024 * 1024)
            .ok_or_else(|| invalid("MLX component download size overflow"))?,
    )?;

    let mut status = MlxDownloadStatus {
        stage: "downloading".into(),
        component_id: component_id.clone(),
        downloaded: already_present,
        total,
        error: None,
    };
    publish_mlx_status(state, app, &status);

    let result: AppResult<PathBuf> = async {
        let mut last_emit = std::time::Instant::now();
        let mut on_progress = |delta: i64| {
            if delta >= 0 {
                status.downloaded = status.downloaded.saturating_add(delta as u64).min(total);
            } else {
                status.downloaded = status.downloaded.saturating_sub((-delta) as u64);
            }
            if last_emit.elapsed() >= Duration::from_millis(100) || status.downloaded >= total {
                publish_mlx_status(state, app, &status);
                last_emit = std::time::Instant::now();
            }
        };

        download_file_resumable(
            &component.manifest,
            &cache_dir,
            config,
            &state.engines.cancel,
            &mut on_progress,
        )
        .await?;
        let manifest_bytes = updates::read_verified(
            &cache_dir.join(&component.manifest.name),
            &component.manifest,
            &config.public_key,
        )?;
        let verified = verify_mlx_component_manifest(
            &manifest_bytes,
            &component.manifest.signature,
            &config.public_key,
            os,
            arch,
        )?;
        if verified.manifest.component_id != component_id
            || verified.manifest.archive.filename != component.archive.name
            || verified.manifest.archive.size != component.archive.size
            || verified.manifest.archive.sha256 != component.archive.sha256
        {
            return Err(invalid(
                "MLX component manifest does not match the signed feed entry",
            ));
        }

        download_file_resumable(
            &component.archive,
            &cache_dir,
            config,
            &state.engines.cancel,
            &mut on_progress,
        )
        .await?;

        status.stage = "installing".into();
        status.downloaded = total;
        publish_mlx_status(state, app, &status);

        let archive_path = cache_dir.join(&component.archive.name);
        let state_for_commit = state.clone();
        let restart_for_commit = restart.clone();
        let expected_channel = install_channel;
        let runtime_dir = tauri::async_runtime::spawn_blocking(move || -> AppResult<PathBuf> {
            if state_for_commit
                .engines
                .channel_generation
                .load(Ordering::SeqCst)
                != gen_before
                || channel(&state_for_commit) != expected_channel
            {
                return Err(invalid("Update channel changed during MLX installation"));
            }
            commit_mlx_component_with(
                &state_for_commit,
                &verified,
                &archive_path,
                restart_for_commit
                    .as_deref()
                    .map(|restart| restart as &dyn Fn() -> AppResult<()>),
            )
        })
        .await
        .map_err(|error| invalid(error.to_string()))??;

        let _ = fs::remove_dir_all(&cache_dir);
        status.stage = "installed".into();
        status.error = None;
        publish_mlx_status(state, app, &status);

        if let Some(app) = app {
            emit_state_changed(app);
        }
        Ok(runtime_dir)
    }
    .await;

    if let Err(error) = &result {
        status.stage = if matches!(error, AppError::Validation(message) if message == "Engine download cancelled")
        {
            "cancelled".into()
        } else {
            "error".into()
        };
        status.error = Some(error.to_string());
        publish_mlx_status(state, app, &status);
        if let Some(app) = app {
            emit_state_changed(app);
        }
    }
    result
}

/// Reuse an already-installed verified MLX component offline when present, or download and
/// install it via the signed feed when absent.
pub(crate) async fn ensure_mlx_component_for(
    state: &Arc<AppState>,
    app: Option<&AppHandle>,
    config: &UpdateConfig,
    installed_version: &str,
    os: &str,
    arch: &str,
) -> AppResult<PathBuf> {
    if let Some(runtime_dir) =
        resolve_installed_mlx_runtime_dir_for(&state.paths.next_root, &config.public_key, os, arch)
    {
        return Ok(runtime_dir);
    }
    install_mlx_component_for(state, app, config, installed_version, os, arch).await
}

pub(crate) fn remove_mlx_component_in(
    state: &Arc<AppState>,
    app: Option<&AppHandle>,
) -> AppResult<()> {
    let restart = app.map(|app| move || worker::restart_for_engine_switch(state, app));
    remove_mlx_component_with(
        state,
        app,
        restart
            .as_ref()
            .map(|restart| restart as &dyn Fn() -> AppResult<()>),
    )
}

fn remove_mlx_component_with(
    state: &Arc<AppState>,
    app: Option<&AppHandle>,
    restart: Option<&dyn Fn() -> AppResult<()>>,
) -> AppResult<()> {
    ensure_not_managed_or_busy(state)?;
    let _busy = updates::acquire_engine_exclusive(state)?;
    let _scheduler = lock(&state.scheduler)?;
    ensure_no_running_jobs(state)?;
    let engine_files = lock(&state.worker.engine_files)?;

    let mlx_root = mlx_components_root(&state.paths.next_root);
    if ensure_real_dir_if_exists(&mlx_root)? {
        fs::remove_dir_all(&mlx_root)?;
    }
    let cache = state
        .paths
        .next_root
        .join("updates")
        .join("component-cache")
        .join("mlx");
    if ensure_real_dir_if_exists(&cache).unwrap_or(false) {
        let _ = fs::remove_dir_all(&cache);
    }
    drop(engine_files);
    publish_mlx_status(state, app, &MlxDownloadStatus::default());
    let restart_result = if let Some(restart) = restart {
        restart()
    } else {
        Ok(())
    };
    if let Some(app) = app {
        emit_state_changed(app);
    }
    restart_result
}

/// Queue the verified MLX component download when FlashVSR is installed on an Apple Silicon
/// Mac whose default worker does not bundle MLX (and no verified MLX component is on disk).
pub(crate) fn queue_mlx_component_install_for_flashvsr(state: Arc<AppState>, app: AppHandle) {
    if !mlx_supported_on(std::env::consts::OS, std::env::consts::ARCH) {
        return;
    }
    if crate::distribution::managed_by_store() {
        return;
    }
    let already_has_flashvsr = lock(&state.engine)
        .ok()
        .and_then(|engine| {
            engine
                .as_ref()
                .map(|info| info.video_engines.iter().any(|k| k == "flashvsr"))
        })
        .unwrap_or(false);
    if already_has_flashvsr {
        return;
    }
    let config = UpdateConfig::load();
    if resolve_installed_mlx_runtime_dir_for(
        &state.paths.next_root,
        &config.public_key,
        std::env::consts::OS,
        std::env::consts::ARCH,
    )
    .is_some()
    {
        return;
    }
    if !config.enabled() {
        return;
    }
    let privacy_ok = lock(&state.settings)
        .ok()
        .is_some_and(|settings| settings.privacy_choice_made);
    if !privacy_ok || state.engines.busy.load(Ordering::SeqCst) {
        return;
    }
    let version = app.package_info().version.to_string();
    tauri::async_runtime::spawn(async move {
        if let Err(error) = ensure_mlx_component_for(
            &state,
            Some(&app),
            &config,
            &version,
            std::env::consts::OS,
            std::env::consts::ARCH,
        )
        .await
        {
            eprintln!(
                "LocalSR could not install the on-demand MLX component for FlashVSR: {error}"
            );
        }
    });
}

#[tauri::command]
pub async fn install_mlx_component(
    state: State<'_, Arc<AppState>>,
    app: AppHandle,
) -> AppResult<()> {
    let config = UpdateConfig::load();
    let version = app.package_info().version.to_string();
    ensure_mlx_component_for(
        &state,
        Some(&app),
        &config,
        &version,
        std::env::consts::OS,
        std::env::consts::ARCH,
    )
    .await
    .map(|_| ())
}

#[tauri::command]
pub fn cancel_mlx_component_install(state: State<'_, Arc<AppState>>) {
    state.engines.cancel.store(true, Ordering::SeqCst);
}

#[tauri::command]
pub async fn remove_mlx_component(
    state: State<'_, Arc<AppState>>,
    app: AppHandle,
) -> AppResult<()> {
    let state = state.inner().clone();
    tauri::async_runtime::spawn_blocking(move || remove_mlx_component_in(&state, Some(&app)))
        .await
        .map_err(|error| invalid(error.to_string()))?
}

/// Run the frozen worker's small, standard-library-only pack helper.
fn nvidia_pack_command(
    state: &AppState,
    app: &AppHandle,
    action: &str,
    consent: Option<&str>,
) -> AppResult<std::process::Command> {
    let mut command = worker::codec_helper_command(state, app)?;
    command.env(
        "LOCALSR_NVIDIA_PACK_DIR",
        state.paths.next_root.join("nvidia-pack"),
    );
    command.args(["--nvidia-pack", action]);
    if let Some(consent) = consent {
        command.arg(consent);
    }
    Ok(command)
}

fn check_nvidia_pack_output(output: std::process::Output) -> AppResult<Vec<u8>> {
    if !output.status.success() {
        return Err(invalid(format!(
            "NVIDIA acceleration pack: {}",
            String::from_utf8_lossy(&output.stderr).trim()
        )));
    }
    Ok(output.stdout)
}

/// Active inference backend for the TensorRT pack eligibility check: prefers the running
/// worker's installed engine metadata, falling back to `snapshot_for`'s resolved active backend.
pub(crate) fn active_nvidia_pack_backend(state: &AppState) -> String {
    let config = UpdateConfig::load();
    if let Some(id) = worker::last_run_engine_id(state) {
        if let Some(backend) = read_engine_meta(&state.paths.next_root, &id)
            .filter(|meta| meta.id == id)
            .map(|meta| meta.backend)
            .or_else(|| {
                (id == config.engine_id && !config.backend.is_empty())
                    .then(|| config.backend.clone())
            })
            .or_else(|| infer_backend_from_id(&id))
        {
            return backend;
        }
    }
    if let Ok(run) = state.worker.verified_run.lock() {
        if run.is_some() {
            return effective_bundled_backend(&config);
        }
    }
    snapshot_for(
        state,
        &config,
        gpu_notice::engine_recommendation_now().clone(),
    )
    .active_backend
}

/// A CUDA card with fast FP16 that the TensorRT pack's CUDA 13 wheels can run with the
/// active engine: never when the active chosen backend is CUDA 12 (Legacy).
fn nvidia_pack_hardware_in(state: &AppState) -> AppResult<(bool, String)> {
    let active_backend = active_nvidia_pack_backend(state);
    let supported = nvidia_pack_hardware_for(&lock(&state.capabilities)?.devices, &active_backend);
    Ok((supported, active_backend))
}

fn nvidia_pack_hardware_for(devices: &[crate::types::DeviceInfo], active_backend: &str) -> bool {
    active_backend != gpu_notice::CUDA12_BACKEND
        && devices
            .iter()
            .any(|device| device.device_type == "cuda" && device.supports_fp16)
}

#[tauri::command]
pub async fn nvidia_pack_status(
    state: State<'_, Arc<AppState>>,
    app: AppHandle,
) -> AppResult<serde_json::Value> {
    let state = state.inner().clone();
    tauri::async_runtime::spawn_blocking(move || {
        let present = state.paths.next_root.join("nvidia-pack").exists();
        let (cuda, active_backend) = nvidia_pack_hardware_in(&state)?;
        if !present && !cuda {
            return Ok(serde_json::json!({
                "supported": false, "present": false, "installed": false,
                "size": 0, "consent": ""
            }));
        }
        let _files = lock(&state.worker.engine_files)?;
        let output = nvidia_pack_command(&state, &app, "status", None)?.output()?;
        let mut status: serde_json::Value =
            serde_json::from_slice(&check_nvidia_pack_output(output)?)
                .map_err(|e| invalid(e.to_string()))?;
        if crate::distribution::managed_by_store() || active_backend == gpu_notice::CUDA12_BACKEND {
            status["supported"] = serde_json::Value::Bool(false);
        }
        Ok(status)
    })
    .await
    .map_err(|e| invalid(e.to_string()))?
}

fn validate_nvidia_pack_action(action: &str, consent: Option<&str>) -> AppResult<()> {
    match (action, consent) {
        ("install", Some("TensorRT-SLA-10.16.1.11")) | ("remove", None) => Ok(()),
        _ => Err(invalid(
            "Accept the NVIDIA TensorRT licence before installing",
        )),
    }
}

#[derive(Clone, Copy, Debug, Default, Deserialize, Serialize, PartialEq, Eq)]
pub(crate) struct NvidiaPackProgress {
    pub downloaded: u64,
    pub total: u64,
}

/// Run the helper's `fetch` step: download, verify and extract into a staging folder
/// while the engine keeps running. Progress lines go to `on_progress`; `cancel` stops it.
fn run_nvidia_pack_fetch(
    mut command: std::process::Command,
    cancel: &AtomicBool,
    on_progress: &mut dyn FnMut(NvidiaPackProgress),
) -> AppResult<()> {
    use std::io::BufRead;
    use std::sync::mpsc::RecvTimeoutError;

    command
        .stdin(std::process::Stdio::null())
        .stdout(std::process::Stdio::piped())
        .stderr(std::process::Stdio::piped());
    let mut child = command.spawn()?;
    let stdout = child.stdout.take();
    let stderr = child.stderr.take();
    let (sender, receiver) = std::sync::mpsc::channel::<String>();
    let reader = std::thread::spawn(move || {
        if let Some(stdout) = stdout {
            for line in io::BufReader::new(stdout).lines().map_while(Result::ok) {
                if sender.send(line).is_err() {
                    break;
                }
            }
        }
    });
    let errors = std::thread::spawn(move || {
        let mut text = Vec::new();
        if let Some(mut stderr) = stderr {
            let _ = stderr.read_to_end(&mut text);
        }
        text
    });
    let mut report = |line: &str| {
        if let Ok(progress) = serde_json::from_str::<NvidiaPackProgress>(line) {
            on_progress(progress);
        }
    };
    let status = loop {
        if cancel.load(Ordering::SeqCst) {
            // The helper's temporary folder is swept by the next install or by Remove. The
            // reader threads end on their own once the pipes close.
            let _ = child.kill();
            let _ = child.wait();
            return Err(invalid("NVIDIA acceleration pack download cancelled"));
        }
        match receiver.recv_timeout(Duration::from_millis(200)) {
            Ok(line) => {
                report(&line);
                continue;
            }
            Err(RecvTimeoutError::Timeout) => {}
            Err(RecvTimeoutError::Disconnected) => std::thread::sleep(Duration::from_millis(50)),
        }
        if let Some(status) = child.try_wait()? {
            break status;
        }
    };
    let _ = reader.join();
    for line in receiver.try_iter() {
        report(&line);
    }
    let stderr = errors.join().unwrap_or_default();
    check_nvidia_pack_output(std::process::Output {
        status,
        stdout: Vec::new(),
        stderr,
    })
    .map(|_| ())
}

/// Install the pack. The multi-GB download runs without the scheduler lock and with the
/// engine running, so quick commands (select_media, save_settings, quit) stay responsive;
/// the scheduler is taken and the engine stopped only for the folder swap.
fn install_nvidia_pack_with(
    state: &AppState,
    command_for: &dyn Fn(&str) -> AppResult<std::process::Command>,
    on_progress: &mut dyn FnMut(NvidiaPackProgress),
    stop: &dyn Fn() -> AppResult<()>,
    restart: &dyn Fn() -> AppResult<()>,
) -> AppResult<()> {
    run_nvidia_pack_fetch(command_for("fetch")?, &state.engines.cancel, on_progress)?;
    let _scheduler = lock(&state.scheduler)?;
    ensure_not_managed_or_busy(state)?;
    // A job started during the download keeps the engine; the verified download stays
    // staged, so the next Install only swaps it in.
    ensure_no_running_jobs(state)?;
    if state.engines.cancel.load(Ordering::SeqCst) {
        return Err(invalid("NVIDIA acceleration pack download cancelled"));
    }
    let mut command = command_for("activate")?;
    // Windows keeps imported DLLs open. Stop the inference process before replacing the
    // pack, and restore it even if the swap fails.
    stop()?;
    let result = command
        .output()
        .map_err(AppError::from)
        .and_then(check_nvidia_pack_output);
    let restarted = restart();
    result?;
    restarted
}

#[tauri::command]
pub async fn change_nvidia_pack(
    state: State<'_, Arc<AppState>>,
    app: AppHandle,
    action: String,
    consent: Option<String>,
) -> AppResult<()> {
    validate_nvidia_pack_action(&action, consent.as_deref())?;
    let state = state.inner().clone();
    tauri::async_runtime::spawn_blocking(move || {
        ensure_not_managed_or_busy(&state)?;
        let _busy = updates::acquire_engine_exclusive(&state)?;
        state.engines.cancel.store(false, Ordering::SeqCst);
        if action == "install" {
            ensure_no_running_jobs(&state)?;
            if !nvidia_pack_hardware_in(&state)?.0 {
                return Err(invalid("NVIDIA CUDA hardware is required"));
            }
            let mut last_emit: Option<std::time::Instant> = None;
            let mut on_progress = |progress: NvidiaPackProgress| {
                if progress.downloaded >= progress.total
                    || last_emit.is_none_or(|at| at.elapsed() >= Duration::from_millis(100))
                {
                    let _ = app.emit("nvidia-pack-progress", progress);
                    last_emit = Some(std::time::Instant::now());
                }
            };
            let result = install_nvidia_pack_with(
                &state,
                &|step| {
                    let consent = (step == "fetch").then_some(consent.as_deref()).flatten();
                    nvidia_pack_command(&state, &app, step, consent)
                },
                &mut on_progress,
                &|| worker::stop_for_engine_switch(&state),
                &|| worker::restart_for_engine_switch(&state, &app),
            );
            emit_state_changed(&app);
            return result;
        }
        let _scheduler = lock(&state.scheduler)?;
        ensure_no_running_jobs(&state)?;
        let mut command = nvidia_pack_command(&state, &app, &action, consent.as_deref())?;
        // Windows keeps imported DLLs open. Stop the inference process before
        // removing a pack, and restore it even if the helper fails.
        worker::stop_for_engine_switch(&state)?;
        let result = command
            .output()
            .map_err(AppError::from)
            .and_then(check_nvidia_pack_output);
        let restart = worker::restart_for_engine_switch(&state, &app);
        emit_state_changed(&app);
        result?;
        restart
    })
    .await
    .map_err(|e| invalid(e.to_string()))?
}

#[tauri::command]
pub fn cancel_nvidia_pack_install(state: State<'_, Arc<AppState>>) {
    state.engines.cancel.store(true, Ordering::SeqCst);
}

#[cfg(test)]
mod tests;
