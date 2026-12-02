//! Explicit, signed updates for every direct edition. A build checks a feed only when
//! it was compiled with an update identity: the public verification key, its backend,
//! its package kind and its engine id (scripts/release_targets.py --update-env).
//! The .deb (kind `deb`) is the exception that only reports updates: apt owns its files.
use crate::{
    error::{AppError, AppResult},
    state::{lock, AppState},
    types::PROTOCOL_VERSION,
    update_storage, worker,
};
use base64::Engine;
use futures_util::StreamExt;
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::{
    collections::{HashMap, HashSet},
    fs,
    io::{self, Read, Write},
    path::{Path, PathBuf},
    sync::{
        atomic::{AtomicBool, Ordering},
        Arc,
    },
    time::Duration,
};
use tauri::{AppHandle, Emitter, State};
use tauri_plugin_updater::UpdaterExt;

/// The package kind of the .deb. apt installs, upgrades and removes its files under /usr,
/// so LocalSR never replaces them. It has no feed entry of its own: it reads the signed
/// `native` entry of the edition whose engine it ships, to report new versions and to
/// download engines into the user's app-data folder.
pub(crate) const DEBIAN_PACKAGE_KIND: &str = "deb";
const PACKAGE_MANAGER_UPDATES: &str =
    "This copy of LocalSR was installed as a .deb package. Download the new .deb from the download page and install it with apt.";

#[derive(Clone, Deserialize, Serialize)]
pub struct UpdateConfig {
    pub public_key: String,
    pub feed: String,
    pub backend: String,
    pub engine_id: String,
    pub kind: String,
}
impl UpdateConfig {
    pub(crate) fn load() -> Self {
        #[cfg(debug_assertions)]
        if let Ok(path) = std::env::var("LOCALSR_TEST_UPDATE_CONFIG") {
            if let Ok(bytes) = fs::read(path) {
                if let Ok(config) = serde_json::from_slice::<Self>(&bytes) {
                    if config.feed.starts_with("http://127.0.0.1:") {
                        return config;
                    }
                }
            }
        }
        Self {
            public_key: option_env!("LOCALSR_UPDATE_PUBLIC_KEY")
                .unwrap_or("")
                .into(),
            feed: option_env!("LOCALSR_UPDATE_FEED")
                .unwrap_or("https://localsr.com/updates")
                .into(),
            backend: option_env!("LOCALSR_UPDATE_BACKEND").unwrap_or("").into(),
            engine_id: option_env!("LOCALSR_ENGINE_ID").unwrap_or("").into(),
            kind: option_env!("LOCALSR_UPDATE_KIND")
                .unwrap_or("native")
                .into(),
        }
    }
    /// Whether apt, not LocalSR, installs this build's updates.
    pub(crate) fn installed_by_package_manager(&self) -> bool {
        self.kind == DEBIAN_PACKAGE_KIND
    }
    /// The identity this build looks up in the feed: its own, or for the .deb the
    /// `native` edition with the same key, backend and engine.
    pub(crate) fn feed_config(&self) -> Self {
        let mut config = self.clone();
        if config.installed_by_package_manager() {
            config.kind = "native".into();
        }
        config
    }
    pub(crate) fn target(&self) -> String {
        platform_key(
            std::env::consts::OS,
            std::env::consts::ARCH,
            &self.backend,
            &self.kind,
        )
    }
    pub(crate) fn enabled(&self) -> bool {
        !self.public_key.is_empty() && !self.backend.is_empty() && !self.engine_id.is_empty()
    }
}

/// The feed's platform key, `<os>-<arch>-<backend>-<kind>`, with "darwin" for macOS:
/// `windows-x86_64-cuda-native`, `linux-x86_64-rocm-native`, `darwin-aarch64-mps-native`.
/// scripts/release_targets.py writes the feed entries under the same keys.
pub(crate) fn platform_key(os: &str, arch: &str, backend: &str, kind: &str) -> String {
    let os = if os == "macos" { "darwin" } else { os };
    format!("{os}-{arch}-{backend}-{kind}")
}

/// Whether this build checks a signed update feed itself: a direct build with an updater
/// key, not a Store build. Only then do the launch check and the count exist.
fn checks_feed(config: &UpdateConfig, managed_by_store: bool) -> bool {
    config.enabled() && !managed_by_store
}

/// Whether this build is the .deb (compiled with `LOCALSR_UPDATE_KIND=deb`).
pub fn installed_by_package_manager() -> bool {
    UpdateConfig::load().installed_by_package_manager()
}

/// Downloading and installing an app update replaces the installed files, which apt owns
/// for the .deb, and which a portable copy keeps beside its data folder.
fn require_self_update(config: &UpdateConfig, portable: bool) -> AppResult<()> {
    if config.installed_by_package_manager() {
        return Err(invalid(PACKAGE_MANAGER_UPDATES));
    }
    // A portable copy (`portable_copy.rs`) never replaces itself: the Windows installer
    // would install a second copy elsewhere, and a half-replaced folder on a stick has no
    // installer to repair it. The new zip comes from the download page.
    if portable {
        return Err(invalid(crate::portable_copy::update_message()));
    }
    Ok(())
}

/// A newer signed release, for a build that apt updates or a portable copy: nothing to
/// download in the app. apt's message wins for a .deb, which is never portable.
fn show_report_only_update(status: &mut UpdateStatus, deb: bool) {
    status.stage = "available".into();
    status.size = 0;
    status.message = if deb {
        PACKAGE_MANAGER_UPDATES.into()
    } else {
        crate::portable_copy::update_message()
    };
}

/// The compiled update identity, for the installed-package smoke report: release CI
/// checks it, so a package built without its updater key cannot be published.
pub fn identity_report() -> serde_json::Value {
    identity(
        &UpdateConfig::load(),
        crate::distribution::managed_by_store(),
    )
}

fn identity(config: &UpdateConfig, managed_by_store: bool) -> serde_json::Value {
    serde_json::json!({
        "enabled": checks_feed(config, managed_by_store),
        "target": config.target(),
        "backend": config.backend,
        "kind": config.kind,
        "engine_id": config.engine_id,
    })
}
#[derive(Clone, Debug, Deserialize, Serialize)]
pub struct DownloadFile {
    pub name: String,
    pub url: String,
    pub size: u64,
    pub sha256: String,
    pub signature: String,
}
#[derive(Clone, Debug, Deserialize, Serialize)]
pub struct EngineUpdate {
    pub id: String,
    pub manifest: DownloadFile,
    pub parts: Vec<DownloadFile>,
    /// The signed list of the files the package unpacks (engine_files.rs). It is not part
    /// of the release statement, whose fields older clients require exactly; its own
    /// signature and the engine identity it states bind it.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub files: Option<DownloadFile>,
}

impl EngineUpdate {
    /// Every file of the package, the file list included.
    pub(crate) fn downloads(&self) -> impl Iterator<Item = &DownloadFile> {
        std::iter::once(&self.manifest)
            .chain(&self.parts)
            .chain(self.files.as_ref())
    }

    pub(crate) fn file_list(&self) -> AppResult<&DownloadFile> {
        self.files
            .as_ref()
            .ok_or_else(|| invalid("This engine package has no signed file list"))
    }
}
#[derive(Clone, Deserialize, Serialize)]
pub struct ReleaseContract {
    pub channel: String,
    pub backend: String,
    pub kind: String,
    pub protocol: u32,
    pub engine_id: String,
    pub size: u64,
    pub unpacked_size: u64,
    pub sha256: String,
    /// A package above GitHub's 2 GiB file limit (the CUDA and ROCm AppImages) comes as
    /// signed parts that join to the signed package; empty for a single file.
    #[serde(default)]
    pub parts: Vec<DownloadFile>,
    /// The release statement, format 2 (base64 JSON), and its signature. Only these, not
    /// the feed, vouch for the version, channel, edition, protocol, engine id, sizes,
    /// digests and the names of every file. A feed also carries `statement` (format 1)
    /// for clients before 0.3.8; this client ignores it and refuses an entry without
    /// format 2 (docs/updates.md).
    #[serde(default)]
    pub statement_v2: String,
    #[serde(default)]
    pub statement_v2_signature: String,
    #[serde(default)]
    pub engine: Option<EngineUpdate>,
}

/// Name, size and digest of a file, as the signed statement lists it.
#[derive(Debug, Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
struct StatedFile {
    name: String,
    size: u64,
    sha256: String,
}
impl From<&DownloadFile> for StatedFile {
    fn from(file: &DownloadFile) -> Self {
        Self {
            name: file.name.clone(),
            size: file.size,
            sha256: file.sha256.clone(),
        }
    }
}

/// The signed release statement format 2 (scripts/beta_update_signing.py,
/// release_statement_v2). Every field is required, except that `engine_manifest` may be
/// left out where it would be null (an entry without an engine package); a statement
/// lacking any other field is not format 2 and the client refuses the release.
#[derive(Debug, Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
struct ReleaseStatement {
    schema_version: u32,
    version: String,
    channel: String,
    target: String,
    backend: String,
    kind: String,
    protocol: u32,
    engine_id: String,
    size: u64,
    unpacked_size: u64,
    sha256: String,
    parts: Vec<StatedFile>,
    engine_manifest: Option<StatedFile>,
    engine_parts: Vec<StatedFile>,
}
#[derive(Clone, Default, Serialize)]
pub struct UpdateStatus {
    pub configured: bool,
    pub managed_by_store: bool,
    /// The .deb: apt installs updates, the app only reports them.
    pub managed_by_package_manager: bool,
    /// A portable copy: the app only reports updates, and the new portable .zip comes from
    /// the download page.
    pub portable: bool,
    pub channel: String,
    pub target: String,
    pub stage: String,
    pub version: String,
    pub notes: String,
    pub discover_url: String,
    pub skipped_version: String,
    pub size: u64,
    pub downloaded: u64,
    pub message: String,
    pub settings_recovery: bool,
}
struct CheckedUpdate {
    update: tauri_plugin_updater::Update,
    contract: ReleaseContract,
    config: UpdateConfig,
    engine_backend: String,
    engine_id: String,
    engine_package: Option<EngineUpdate>,
    engine_unpacked_size: u64,
    #[cfg(target_os = "windows")]
    windows_install_dir: Option<PathBuf>,
    #[cfg(target_os = "windows")]
    windows_update_token: String,
}
#[derive(Default)]
pub struct UpdateControl {
    checked: std::sync::Mutex<Option<CheckedUpdate>>,
    pub busy: AtomicBool,
    pub installing: AtomicBool,
    pub cancel: AtomicBool,
    status: std::sync::Mutex<UpdateStatus>,
    staged: std::sync::Mutex<Option<PathBuf>>,
}
pub(crate) struct Busy<'a>(&'a AtomicBool);
impl Drop for Busy<'_> {
    fn drop(&mut self) {
        self.0.store(false, Ordering::SeqCst);
    }
}
pub(crate) fn acquire(flag: &AtomicBool) -> AppResult<Busy<'_>> {
    flag.compare_exchange(false, true, Ordering::SeqCst, Ordering::SeqCst)
        .map_err(|_| invalid("An update operation is already running"))?;
    Ok(Busy(flag))
}
pub(crate) fn invalid(message: impl Into<String>) -> AppError {
    AppError::Validation(message.into())
}
pub(crate) fn key(value: &str) -> AppResult<minisign_verify::PublicKey> {
    let decoded = base64::engine::general_purpose::STANDARD
        .decode(value)
        .map_err(|e| invalid(e.to_string()))?;
    minisign_verify::PublicKey::decode(
        std::str::from_utf8(&decoded).map_err(|e| invalid(e.to_string()))?,
    )
    .map_err(|e| invalid(e.to_string()))
}
pub(crate) fn signature(value: &str) -> AppResult<minisign_verify::Signature> {
    let decoded = base64::engine::general_purpose::STANDARD
        .decode(value)
        .map_err(|e| invalid(e.to_string()))?;
    minisign_verify::Signature::decode(
        std::str::from_utf8(&decoded).map_err(|e| invalid(e.to_string()))?,
    )
    .map_err(|e| invalid(e.to_string()))
}
pub fn validate_contract(
    config: &UpdateConfig,
    channel: &str,
    version: &str,
    contract: &ReleaseContract,
) -> AppResult<()> {
    validate_contract_for_backend(config, &config.backend, channel, version, contract, false)?;
    if contract.engine_id != config.engine_id && contract.engine.is_none() {
        return Err(invalid("This release needs a different inference engine but supplies no compatible engine package"));
    }
    Ok(())
}

pub(crate) fn validate_contract_for_backend(
    config: &UpdateConfig,
    expected_backend: &str,
    channel: &str,
    version: &str,
    contract: &ReleaseContract,
    require_engine_package: bool,
) -> AppResult<()> {
    let version = semver::Version::parse(version).map_err(|e| invalid(e.to_string()))?;
    if !matches!(channel, "stable" | "beta")
        || contract.channel != channel
        || channel == "stable" && !version.pre.is_empty()
        || contract.backend != expected_backend
        || contract.kind != config.kind
        || contract.protocol != PROTOCOL_VERSION
        || contract.engine_id.is_empty()
        || contract.size == 0
        || contract.size > 32 * 1024u64.pow(3)
        || contract.unpacked_size == 0
        || contract.sha256.len() != 64
    {
        return Err(invalid(
            "This release does not match the installed backend, channel or worker protocol",
        ));
    }
    if !safe_id(&contract.engine_id)
        || !contract.sha256.bytes().all(|b| b.is_ascii_hexdigit())
        || contract.unpacked_size > 128 * 1024u64.pow(3)
    {
        return Err(invalid("Invalid update size, digest or engine identity"));
    }
    if !contract.parts.is_empty() {
        let mut names = std::collections::HashSet::new();
        let total = contract
            .parts
            .iter()
            .try_fold(0u64, |total, part| total.checked_add(part.size));
        if !(2..=64).contains(&contract.parts.len())
            || total != Some(contract.size)
            || contract.parts.iter().any(|part| {
                part.size == 0
                    || part.size >= 2 * 1024u64.pow(3)
                    || part.name == APPLICATION_FILE
                    || !safe_file_name(&part.name)
                    || !names.insert(part.name.as_str())
            })
        {
            return Err(invalid("Invalid split application package"));
        }
    }
    if let Some(engine) = &contract.engine {
        // Every downloaded file lands in one folder: the names must not collide with the
        // application package, its parts or a partial download.
        let mut names: std::collections::HashSet<&str> = contract
            .parts
            .iter()
            .map(|part| part.name.as_str())
            .chain([APPLICATION_FILE])
            .collect();
        if engine.parts.len() > 64
            || engine.manifest.size == 0
            || engine.manifest.size > 1024 * 1024
            || engine
                .files
                .as_ref()
                .is_some_and(|files| files.size == 0 || files.size > 32 * 1024 * 1024)
            || engine.downloads().any(|file| {
                !safe_file_name(&file.name)
                    || file.name.ends_with(".partial")
                    || file.name.ends_with(".part")
                    || !names.insert(file.name.as_str())
            })
            || engine
                .parts
                .iter()
                .any(|p| p.size == 0 || p.size >= 2 * 1024u64.pow(3))
        {
            return Err(invalid("Invalid split engine package"));
        }
    } else if require_engine_package {
        return Err(invalid("This release supplies no engine package"));
    }
    if contract
        .engine
        .as_ref()
        .is_some_and(|engine| engine.id != contract.engine_id)
    {
        return Err(invalid(
            "The engine package does not carry the release's engine id",
        ));
    }
    Ok(())
}
/// Trust the entry only as far as its signed release statement agrees with it and with
/// this build, and only for a version newer than the installed one.
fn verify_statement(
    config: &UpdateConfig,
    target: &str,
    channel: &str,
    version: &str,
    installed: &str,
    contract: &ReleaseContract,
) -> AppResult<()> {
    verify_statement_for_entry(
        config,
        target,
        &config.backend,
        channel,
        version,
        installed,
        contract,
        true,
    )
}

#[allow(clippy::too_many_arguments)]
pub(crate) fn verify_statement_for_entry(
    config: &UpdateConfig,
    target: &str,
    expected_backend: &str,
    channel: &str,
    version: &str,
    installed: &str,
    contract: &ReleaseContract,
    require_strictly_newer: bool,
) -> AppResult<()> {
    let unsigned = || invalid("This release has no valid signed release statement");
    let bytes = base64::engine::general_purpose::STANDARD
        .decode(&contract.statement_v2)
        .map_err(|_| unsigned())?;
    key(&config.public_key)?
        .verify(&bytes, &signature(&contract.statement_v2_signature)?, false)
        .map_err(|_| unsigned())?;
    let statement: ReleaseStatement = serde_json::from_slice(&bytes).map_err(|_| unsigned())?;
    let expected = ReleaseStatement {
        schema_version: 2,
        version: version.into(),
        channel: channel.into(),
        target: target.into(),
        backend: expected_backend.into(),
        kind: config.kind.clone(),
        protocol: PROTOCOL_VERSION,
        engine_id: contract.engine_id.clone(),
        size: contract.size,
        unpacked_size: contract.unpacked_size,
        sha256: contract.sha256.clone(),
        parts: contract.parts.iter().map(StatedFile::from).collect(),
        engine_manifest: contract.engine.as_ref().map(|e| (&e.manifest).into()),
        engine_parts: contract
            .engine
            .as_ref()
            .map_or_else(Vec::new, |e| e.parts.iter().map(StatedFile::from).collect()),
    };
    if statement != expected {
        return Err(invalid(
            "The signed release statement does not match this update or this build",
        ));
    }
    let parsed_version = semver::Version::parse(version).map_err(|e| invalid(e.to_string()))?;
    let parsed_installed = semver::Version::parse(installed).map_err(|e| invalid(e.to_string()))?;
    let valid_version = if require_strictly_newer {
        parsed_version > parsed_installed
    } else {
        parsed_version >= parsed_installed
    };
    if !valid_version {
        return Err(invalid(
            "This release is not newer than the installed version",
        ));
    }
    Ok(())
}
pub(crate) fn channel(state: &AppState) -> String {
    fs::read_to_string(state.paths.next_root.join("update-channel.json"))
        .ok()
        .filter(|s| matches!(s.as_str(), "stable" | "beta"))
        .unwrap_or("beta".into())
}
fn attach_status_metadata(state: &AppState, status: &mut UpdateStatus) {
    status.managed_by_package_manager = installed_by_package_manager();
    status.portable = state.paths.is_portable_copy();
    if let Ok(settings) = state.settings.lock() {
        status.skipped_version = settings.skipped_update_version.clone();
    }
    status.settings_recovery = crate::settings::needs_recovery(&state.paths);
}
fn publish(state: &AppState, app: &AppHandle, status: &mut UpdateStatus) {
    attach_status_metadata(state, status);
    if let Ok(mut stored) = state.updates.status.lock() {
        *stored = status.clone();
    }
    let _ = app.emit("update-status", status.clone());
}
#[tauri::command]
pub fn update_status(state: State<'_, Arc<AppState>>) -> AppResult<UpdateStatus> {
    if crate::distribution::managed_by_store() {
        return Ok(UpdateStatus {
            managed_by_store: true,
            stage: "store".into(),
            message:
                "App and inference engine updates are provided together through Microsoft Store."
                    .into(),
            settings_recovery: crate::settings::needs_recovery(&state.paths),
            ..Default::default()
        });
    }
    let config = UpdateConfig::load();
    let mut status = lock(&state.updates.status)?.clone();
    status.configured = config.enabled();
    status.managed_by_package_manager = config.installed_by_package_manager();
    status.portable = state.paths.is_portable_copy();
    status.skipped_version = lock(&state.settings)?.skipped_update_version.clone();
    status.settings_recovery = crate::settings::needs_recovery(&state.paths);
    if status.channel.is_empty() {
        status.channel = channel(&state);
        status.target = config.target();
        status.stage = "idle".into();
    }
    if !config.enabled() {
        status.message = "Updates are not published for this preview yet. This build needs a signed update feed and a matching backend package.".into();
    }
    Ok(status)
}

/// The release notes, generated with every release (the old whats-new page was not).
const DISCOVER_URL: &str = "https://localsr.com/release-notes/";

/// Where What's New opens: the feed's own link, else the offered version's release notes.
fn discover_url_for(raw: &serde_json::Value, version: &str) -> String {
    match raw["discover_url"].as_str() {
        Some(link) => validated_discover_url(Some(link)),
        None if !version.is_empty()
            && version
                .bytes()
                .all(|byte| byte.is_ascii_alphanumeric() || matches!(byte, b'.' | b'-' | b'+')) =>
        {
            format!("{DISCOVER_URL}#release-v{version}")
        }
        None => DISCOVER_URL.into(),
    }
}

fn validated_discover_url(value: Option<&str>) -> String {
    value
        .filter(|value| value.len() <= 2048)
        .and_then(|value| reqwest::Url::parse(value).ok())
        .filter(|url| {
            url.scheme() == "https"
                && url.username().is_empty()
                && url.password().is_none()
                && url.port_or_known_default() == Some(443)
                && (matches!(url.host_str(), Some("localsr.com" | "herrei.github.io"))
                    || (url.host_str() == Some("github.com") && url.path().starts_with("/HerRei/")))
        })
        .map(|url| url.to_string())
        .unwrap_or_else(|| DISCOVER_URL.into())
}

#[tauri::command]
pub fn open_update_discover(state: State<'_, Arc<AppState>>) -> AppResult<()> {
    let status = lock(&state.updates.status)?;
    open::that_detached(validated_discover_url(Some(&status.discover_url)))?;
    Ok(())
}

fn store_skipped_version(state: &AppState, version: &str) -> AppResult<()> {
    let _io = lock(&state.settings_io)?;
    let previous = {
        let mut settings = lock(&state.settings)?;
        std::mem::replace(&mut settings.skipped_update_version, version.to_string())
    };
    if let Err(error) = state.write_settings() {
        lock(&state.settings)?.skipped_update_version = previous;
        return Err(error);
    }
    Ok(())
}

#[tauri::command]
pub fn skip_update(state: State<'_, Arc<AppState>>, app: AppHandle) -> AppResult<UpdateStatus> {
    let _busy = acquire(&state.updates.busy)?;
    let mut status = lock(&state.updates.status)?.clone();
    if status.stage != "available" || semver::Version::parse(&status.version).is_err() {
        return Err(invalid("No available update to skip"));
    }
    store_skipped_version(&state, &status.version)?;
    status.skipped_version = status.version.clone();
    publish(&state, &app, &mut status);
    crate::state::emit_state_changed(&app);
    Ok(status)
}

#[tauri::command]
pub fn open_store_updates(state: State<'_, Arc<AppState>>) -> AppResult<()> {
    if !crate::distribution::managed_by_store() {
        return Err(invalid(
            "This installation is not managed by Microsoft Store",
        ));
    }
    if !lock(&state.runtime)?.active_job_id.is_empty() {
        return Err(invalid(
            "Finish or cancel processing before opening Store updates",
        ));
    }
    open::that_detached("ms-windows-store://downloadsandupdates")?;
    Ok(())
}
fn launch_check_allowed(settings: &crate::types::UiSettings) -> bool {
    settings.privacy_choice_made && settings.check_updates_at_launch
}

#[tauri::command]
pub async fn check_update_at_launch(
    state: State<'_, Arc<AppState>>,
    app: AppHandle,
    channel: String,
) -> AppResult<UpdateStatus> {
    {
        let settings = lock(&state.settings)?;
        if !launch_check_allowed(&settings) {
            return Err(invalid("Automatic update checks are disabled"));
        }
    }
    check_update(state, app, channel).await
}

/// Reject reserved Windows DOS device names (with or without extension) because removing a
/// verbatim `\\?\` prefix changes how Win32 interprets them.
#[cfg(any(target_os = "windows", test))]
fn is_windows_reserved_device_name(component: &str) -> bool {
    let stem = component.split('.').next().unwrap_or(component);
    matches!(
        stem.to_ascii_uppercase().as_str(),
        "CON"
            | "PRN"
            | "AUX"
            | "NUL"
            | "COM1"
            | "COM2"
            | "COM3"
            | "COM4"
            | "COM5"
            | "COM6"
            | "COM7"
            | "COM8"
            | "COM9"
            | "LPT1"
            | "LPT2"
            | "LPT3"
            | "LPT4"
            | "LPT5"
            | "LPT6"
            | "LPT7"
            | "LPT8"
            | "LPT9"
    )
}

#[cfg(any(target_os = "windows", test))]
fn is_safe_windows_component(part: &str) -> bool {
    !part.is_empty()
        && part != "."
        && part != ".."
        && !part.ends_with([' ', '.'])
        && !is_windows_reserved_device_name(part)
}

/// Validate and normalize the running Windows executable's parent directory for NSIS `/D=`.
/// Refuses drive roots (`C:\`), UNC share roots (`\\server\share`), verbatim device/volume-GUID
/// paths (`\\?\Volume{...}`), components whose meaning changes when stripping `\\?\` (trailing
/// spaces/dots, `.` / `..`, reserved DOS device names, forward slashes under `\\?\`), quotes,
/// and control characters so NSIS never misinterprets or silently drops `/D=`.
#[cfg(any(target_os = "windows", test))]
fn windows_install_dir_from_exe_str(exe: &str) -> Option<String> {
    if exe.is_empty() || exe.chars().any(|c| c == '"' || c.is_control()) {
        return None;
    }
    let was_verbatim = exe.starts_with(r"\\?\");
    if was_verbatim && exe.contains('/') {
        // Verbatim paths treat `/` literally, whereas NSIS/Win32 treat `/` as a separator.
        return None;
    }
    let normalized = if let Some(unc) = exe
        .strip_prefix(r"\\?\UNC\")
        .or_else(|| exe.strip_prefix(r"\\?\unc\"))
    {
        std::borrow::Cow::Owned(format!(r"\\{unc}"))
    } else if let Some(rest) = exe.strip_prefix(r"\\?\") {
        let bytes = rest.as_bytes();
        if bytes.len() < 3
            || !bytes[0].is_ascii_alphabetic()
            || bytes[1] != b':'
            || bytes[2] != b'\\'
        {
            return None;
        }
        std::borrow::Cow::Borrowed(rest)
    } else if exe.starts_with(r"\\.\") {
        return None;
    } else {
        std::borrow::Cow::Borrowed(exe)
    };
    let sep = normalized.rfind(['\\', '/'])?;
    let parent = &normalized[..sep];
    if parent.is_empty() || parent == r"\\" || parent == r"\" {
        return None;
    }
    let trimmed = parent.trim_end_matches(['\\', '/']);
    if trimmed.is_empty() {
        return None;
    }
    let canonical = if let Some(rest) = trimmed.strip_prefix(r"\\") {
        // Require `\\server\share\<subdir>...`: reject bare `\\server` and UNC share roots
        // `\\server\share`, as well as empty/traversal/dot-trailing/reserved components.
        let parts: Vec<&str> = rest.split(['\\', '/']).collect();
        if parts.len() < 3 || parts.iter().any(|part| !is_safe_windows_component(part)) {
            return None;
        }
        format!(r"\\{}", parts.join(r"\"))
    } else {
        let bytes = trimmed.as_bytes();
        // Reject drive roots (`C:` / `C:\`) and malformed prefixes.
        if bytes.len() < 3
            || !bytes[0].is_ascii_alphabetic()
            || bytes[1] != b':'
            || (bytes[2] != b'\\' && bytes[2] != b'/')
        {
            return None;
        }
        let rest = &trimmed[3..];
        let parts: Vec<&str> = rest.split(['\\', '/']).collect();
        if parts.is_empty() || parts.iter().any(|part| !is_safe_windows_component(part)) {
            return None;
        }
        format!(r"{}:\{}", &trimmed[..1], parts.join(r"\"))
    };
    // Keep `/D=<dir>` well inside Win32 MAX_PATH / NSIS 1024-char `$CMDLINE` limits.
    if canonical.len() > 240 {
        return None;
    }
    Some(canonical)
}

#[cfg(target_os = "windows")]
fn same_windows_directory_identity(left: &Path, right: &Path) -> bool {
    use std::ffi::c_void;
    use std::os::windows::ffi::OsStrExt;

    type Handle = *mut c_void;
    const INVALID_HANDLE_VALUE: Handle = -1isize as Handle;
    const FILE_READ_ATTRIBUTES: u32 = 0x0080;
    const FILE_SHARE_ALL: u32 = 0x0001 | 0x0002 | 0x0004;
    const OPEN_EXISTING: u32 = 3;
    const FILE_FLAG_BACKUP_SEMANTICS: u32 = 0x0200_0000;

    #[allow(dead_code)]
    #[repr(C)]
    struct FileTime {
        low: u32,
        high: u32,
    }
    #[allow(dead_code)]
    #[repr(C)]
    struct ByHandleFileInformation {
        file_attributes: u32,
        creation_time: FileTime,
        last_access_time: FileTime,
        last_write_time: FileTime,
        volume_serial_number: u32,
        file_size_high: u32,
        file_size_low: u32,
        number_of_links: u32,
        file_index_high: u32,
        file_index_low: u32,
    }
    #[link(name = "kernel32")]
    extern "system" {
        fn CreateFileW(
            file_name: *const u16,
            desired_access: u32,
            share_mode: u32,
            security_attributes: *mut c_void,
            creation_disposition: u32,
            flags_and_attributes: u32,
            template_file: Handle,
        ) -> Handle;
        fn GetFileInformationByHandle(handle: Handle, info: *mut ByHandleFileInformation) -> i32;
        fn CloseHandle(handle: Handle) -> i32;
    }

    let id_of = |path: &Path| -> Option<(u32, u32, u32)> {
        let wide: Vec<u16> = path
            .as_os_str()
            .encode_wide()
            .chain(std::iter::once(0))
            .collect();
        let handle = unsafe {
            CreateFileW(
                wide.as_ptr(),
                FILE_READ_ATTRIBUTES,
                FILE_SHARE_ALL,
                std::ptr::null_mut(),
                OPEN_EXISTING,
                FILE_FLAG_BACKUP_SEMANTICS,
                std::ptr::null_mut(),
            )
        };
        if handle == INVALID_HANDLE_VALUE {
            return None;
        }
        let mut info: ByHandleFileInformation = unsafe { std::mem::zeroed() };
        let ok = unsafe { GetFileInformationByHandle(handle, &mut info) };
        unsafe { CloseHandle(handle) };
        if ok == 0 {
            return None;
        }
        Some((
            info.volume_serial_number,
            info.file_index_high,
            info.file_index_low,
        ))
    };

    match (id_of(left), id_of(right)) {
        (Some(a), Some(b)) => a == b,
        _ => false,
    }
}

#[cfg(any(target_os = "windows", test))]
fn windows_install_dir_from_exe(exe: &Path) -> Option<PathBuf> {
    let text = exe.to_str()?;
    windows_install_dir_from_exe_str(text).map(PathBuf::from)
}

#[cfg(target_os = "windows")]
fn windows_install_dir() -> Option<PathBuf> {
    let exe = std::env::current_exe().ok()?;
    let resolved = windows_install_dir_from_exe(&exe)?;
    if exe.to_str().is_some_and(|raw| raw.starts_with(r"\\?\")) {
        let original_parent = exe.parent()?;
        if !same_windows_directory_identity(original_parent, &resolved) {
            return None;
        }
    }
    Some(resolved)
}

#[cfg(any(target_os = "windows", test))]
fn windows_updater_installer_args_os(
    install_dir: &Path,
    update_token: &str,
) -> Vec<std::ffi::OsString> {
    // Tauri's automatic `restart_after_install` appends `/R /ARGS <current_args>`, which can
    // break NSIS option parsing if an opened file path contains spaces or an apostrophe.
    // We disable Tauri's argument replay and pass `/R` explicitly before `/D=`.
    let mut args = vec![
        std::ffi::OsString::from("/R"),
        std::ffi::OsString::from("/LOCALSR_ENGINE_MANAGED=1"),
    ];
    if !update_token.is_empty()
        && update_token
            .chars()
            .all(|ch| ch.is_ascii_alphanumeric() || ch == '-')
    {
        args.push(std::ffi::OsString::from(format!(
            "/LOCALSR_UPDATE_TOKEN={update_token}"
        )));
    }
    // NSIS requires /D=<dir> to be unquoted and last on the command line so paths with
    // spaces are parsed in full instead of falling back to %LOCALAPPDATA%\LocalSR.
    if !install_dir.as_os_str().is_empty() {
        let mut arg = std::ffi::OsString::from("/D=");
        arg.push(install_dir.as_os_str());
        args.push(arg);
    }
    args
}

#[cfg(test)]
fn windows_updater_installer_args(install_dir: &str, update_token: &str) -> Vec<String> {
    windows_updater_installer_args_os(Path::new(install_dir), update_token)
        .into_iter()
        .map(|arg| arg.to_string_lossy().into_owned())
        .collect()
}

#[tauri::command]
pub async fn check_update(
    state: State<'_, Arc<AppState>>,
    app: AppHandle,
    channel: String,
) -> AppResult<UpdateStatus> {
    if !lock(&state.settings)?.privacy_choice_made {
        return Err(invalid("Choose update privacy settings first"));
    }
    crate::distribution::require_direct_updates()?;
    let _busy = acquire(&state.updates.busy)?;
    if !matches!(channel.as_str(), "stable" | "beta") {
        return Err(invalid("Unknown update channel"));
    }
    let config = UpdateConfig::load();
    if !config.enabled() {
        return Err(invalid(
            "Signed updates have not been configured for this build",
        ));
    }
    if lock(&state.updates.staged)?.is_some() {
        return Err(invalid(
            "Discard the downloaded update before changing channels",
        ));
    }
    // The .deb reads the native entry of its edition; status and count keep its own target.
    let installed = config;
    let config = installed.feed_config();
    let endpoint = format!("{}/{}.json", config.feed.trim_end_matches('/'), channel);
    let mut status = UpdateStatus {
        configured: true,
        channel: channel.clone(),
        target: installed.target(),
        stage: "checking".into(),
        ..Default::default()
    };
    let portable = state.paths.is_portable_copy();
    #[cfg(target_os = "windows")]
    let (windows_install_dir, windows_update_token) =
        (windows_install_dir(), uuid::Uuid::new_v4().to_string());
    publish(&state, &app, &mut status);
    let result = async {
        let builder = app
            .updater_builder()
            .pubkey(&config.public_key)
            .target(config.target());
        #[cfg(target_os = "windows")]
        let builder = {
            let builder = builder.restart_after_install(false);
            if let Some(dir) = windows_install_dir.as_deref() {
                builder.installer_args(windows_updater_installer_args_os(
                    dir,
                    &windows_update_token,
                ))
            } else {
                builder
            }
        };
        builder
            .endpoints(vec![endpoint
                .parse()
                .map_err(|e| invalid(format!("Invalid update URL: {e}")))?])
            .map_err(|e| invalid(e.to_string()))?
            .timeout(Duration::from_secs(30))
            .build()
            .map_err(|e| invalid(e.to_string()))?
            .check()
            .await
            .map_err(|e| invalid(e.to_string()))
    }
    .await;
    if result.is_ok() && !config.feed.starts_with("http://127.0.0.1:") {
        send_usage_ping(&state, &app, &installed, &channel);
    }
    let update = match result {
        Ok(update) => update,
        Err(error) => {
            status.stage = "error".into();
            status.message = error.to_string();
            publish(&state, &app, &mut status);
            return Err(error);
        }
    };
    *lock(&state.updates.checked)? = None;
    let catalog_config = config.clone();
    // The engine catalog this check read from the feed, if it could.
    let mut catalog_read = None;
    let validated = (|| -> AppResult<()> {
        if let Some(update) = update {
            let contract: ReleaseContract = serde_json::from_value(
                update.raw_json["platforms"][config.target()]["localsr"].clone(),
            )?;
            validate_contract(&config, &channel, &update.version, &contract)?;
            let installed_version = app.package_info().version.to_string();
            verify_statement(
                &config,
                &config.target(),
                &channel,
                &update.version,
                &installed_version,
                &contract,
            )?;
            if installed.installed_by_package_manager() || portable {
                // apt installs it, or the user replaces the portable app: report the signed
                // release, keep the engine catalog current, and keep nothing to download
                // or install.
                catalog_read = crate::engine_manager::update_catalog_from_feed(
                    &state,
                    &update.raw_json,
                    &config,
                    &channel,
                    &installed_version,
                );
                status.version = update.version.clone();
                status.notes = update.body.clone().unwrap_or_default();
                status.discover_url = discover_url_for(&update.raw_json, &update.version);
                status.managed_by_package_manager = installed.installed_by_package_manager();
                status.portable = portable;
                show_report_only_update(&mut status, installed.installed_by_package_manager());
                return update_storage::write_atomic(
                    &state.paths.next_root.join("update-channel.json"),
                    channel.as_bytes(),
                );
            }
            let resolved_engine = resolve_update_engine_for_backend(
                &update.raw_json,
                &config,
                &contract,
                &channel,
                &update.version,
                &installed_version,
                &state.paths,
            )?;
            catalog_read = crate::engine_manager::update_catalog_from_feed(
                &state,
                &update.raw_json,
                &config,
                &channel,
                &installed_version,
            );
            status.version = update.version.clone();
            status.notes = update.body.clone().unwrap_or_default();
            status.discover_url = discover_url_for(&update.raw_json, &update.version);
            status.size = contract.size
                + resolved_engine
                    .engine
                    .as_ref()
                    .filter(|e| {
                        engine_needs_package_for(
                            &state.paths.next_root,
                            &config,
                            &e.id,
                            &resolved_engine.backend,
                        )
                    })
                    .map_or(0, |e| e.downloads().map(|file| file.size).sum::<u64>());
            status.stage = "available".into();
            status.message = "A compatible signed update is available.".into();
            // The install checks the entry against this file: write it first, so a
            // failed write never leaves an update that no longer matches its channel.
            update_storage::write_atomic(
                &state.paths.next_root.join("update-channel.json"),
                channel.as_bytes(),
            )?;
            *lock(&state.updates.checked)? = Some(CheckedUpdate {
                update,
                contract,
                config,
                engine_backend: resolved_engine.backend,
                engine_id: resolved_engine.engine_id,
                engine_package: resolved_engine.engine,
                engine_unpacked_size: resolved_engine.unpacked_size,
                #[cfg(target_os = "windows")]
                windows_install_dir,
                #[cfg(target_os = "windows")]
                windows_update_token,
            });
        } else {
            status.stage = "current".into();
            status.message = "No newer compatible release is available in this channel.".into();
            update_storage::write_atomic(
                &state.paths.next_root.join("update-channel.json"),
                channel.as_bytes(),
            )?;
        }
        Ok(())
    })();
    if let Err(error) = validated {
        status.stage = "error".into();
        status.message = error.to_string();
        publish(&state, &app, &mut status);
        return Err(error);
    }
    if status.stage == "current" {
        if let Ok(feed_json) =
            crate::engine_manager::fetch_feed_json(&catalog_config, &channel).await
        {
            catalog_read = crate::engine_manager::update_catalog_from_feed(
                &state,
                &feed_json,
                &catalog_config,
                &channel,
                &app.package_info().version.to_string(),
            );
        }
    }
    publish(&state, &app, &mut status);
    // Installed engines without a signed list take the one their catalog entry names.
    if let Some(entries) = catalog_read {
        crate::engine_manager::anchor_from_catalog(
            state.inner(),
            Some(&app),
            &catalog_config,
            &entries,
        )
        .await;
    }
    Ok(status)
}

const USAGE_PING: &str = "https://macmini-ci.tail34a4e0.ts.net/ping/update-check";

/// Only the version, build target and channel: no install ID and no cookies.
fn usage_ping_url(base: &str, version: &str, target: &str, channel: &str) -> Option<reqwest::Url> {
    let valid = |value: &str| {
        (1..=80).contains(&value.len())
            && value
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || b"._+-".contains(&b))
    };
    if ![version, target, channel].into_iter().all(valid) {
        return None;
    }
    let mut url = reqwest::Url::parse(base)
        .ok()
        .filter(|url| url.scheme() == "https")?;
    url.set_query(None);
    url.query_pairs_mut()
        .append_pair("v", version)
        .append_pair("t", target)
        .append_pair("c", channel);
    Some(url)
}

fn send_usage_ping(state: &AppState, app: &AppHandle, config: &UpdateConfig, channel: &str) {
    let enabled = lock(&state.settings).is_ok_and(|settings| settings.anonymous_update_count);
    if !enabled || crate::distribution::managed_by_store() {
        return;
    }
    let Some(url) = usage_ping_url(
        option_env!("LOCALSR_USAGE_PING").unwrap_or(USAGE_PING),
        &app.package_info().version.to_string(),
        &config.target(),
        channel,
    ) else {
        return;
    };
    tauri::async_runtime::spawn(async move {
        let Ok(client) = reqwest::Client::builder()
            .https_only(true)
            .redirect(reqwest::redirect::Policy::none())
            .timeout(Duration::from_secs(5))
            .user_agent(concat!("LocalSR/", env!("CARGO_PKG_VERSION")))
            .build()
        else {
            return;
        };
        let _ = client.get(url).send().await;
    });
}

pub fn verify_file(path: &Path, file: &DownloadFile, public_key: &str) -> AppResult<()> {
    let public_key = key(public_key)?;
    let sig = signature(&file.signature)?;
    let mut verifier = public_key
        .verify_stream(&sig)
        .map_err(|e| invalid(e.to_string()))?;
    let mut reader = fs::File::open(path)?;
    let mut digest = Sha256::new();
    let mut buffer = vec![0; 1024 * 1024];
    let mut size = 0;
    loop {
        let count = reader.read(&mut buffer)?;
        if count == 0 {
            break;
        }
        size += count as u64;
        digest.update(&buffer[..count]);
        verifier.update(&buffer[..count]);
    }
    if size != file.size
        || digest
            .finalize()
            .iter()
            .map(|b| format!("{b:02x}"))
            .collect::<String>()
            != file.sha256
    {
        return Err(invalid("Update size or checksum verification failed"));
    }
    verifier
        .finalize()
        .map_err(|e| invalid(format!("Update signature verification failed: {e}")))
}
/// The downloaded application package, whether it came as one file or as parts.
const APPLICATION_FILE: &str = "application.update";

pub(crate) fn safe_file_name(name: &str) -> bool {
    !name.is_empty()
        && Path::new(name).components().count() == 1
        && !name.contains(['/', '\\', ':'])
        && name != ".."
        && name != "."
}
fn verify_bytes(bytes: &[u8], file: &DownloadFile, public_key: &str) -> AppResult<()> {
    let digest: String = Sha256::digest(bytes)
        .iter()
        .map(|b| format!("{b:02x}"))
        .collect();
    if bytes.len() as u64 != file.size || digest != file.sha256 {
        return Err(invalid("Update size or checksum verification failed"));
    }
    key(public_key)?
        .verify(bytes, &signature(&file.signature)?, false)
        .map_err(|e| invalid(format!("Update signature verification failed: {e}")))
}

/// Read a downloaded file and verify those bytes: they are what gets installed.
pub(crate) fn read_verified(
    path: &Path,
    file: &DownloadFile,
    public_key: &str,
) -> AppResult<Vec<u8>> {
    if fs::metadata(path)?.len() != file.size {
        return Err(invalid("Update size or checksum verification failed"));
    }
    let bytes = fs::read(path)?;
    verify_bytes(&bytes, file, public_key)?;
    Ok(bytes)
}

/// Copy a downloaded file into a new file only this process created, then verify the
/// copy: it is what gets installed, so a download replaced after its check never is.
fn stage_verified(
    source: &Path,
    staged: &Path,
    file: &DownloadFile,
    public_key: &str,
) -> AppResult<()> {
    update_storage::copy_new(source, staged)?;
    if let Err(error) = verify_file(staged, file, public_key) {
        let _ = fs::remove_file(staged);
        return Err(error);
    }
    Ok(())
}

/// Install an engine package from the manifest bytes that were verified; the engine
/// installer hashes every part against that manifest on the handles it unpacks from.
/// The package's signed file list must name this engine and host, and the files unpacked
/// must be exactly the files it lists.
pub(crate) fn install_engine_package_for(
    directory: &Path,
    engine: &EngineUpdate,
    public_key: &str,
    engine_dir: &Path,
    expected_os: &str,
    expected_arch: &str,
) -> AppResult<(
    Vec<crate::engine_payload::InstalledEngineFile>,
    crate::engine_files::EngineFileList,
)> {
    let manifest = read_verified(
        &directory.join(&engine.manifest.name),
        &engine.manifest,
        public_key,
    )?;
    let parsed = crate::engine_payload::parse_manifest(&manifest)
        .map_err(|error| invalid(error.to_string()))?;
    if parsed.schema_version == 2
        && (parsed.os.as_deref() != Some(expected_os)
            || parsed.arch.as_deref() != Some(expected_arch)
            || parsed.protocol_version != Some(PROTOCOL_VERSION)
            || parsed.engine_id.as_deref() != Some(engine.id.as_str()))
    {
        return Err(invalid(
            "Engine package manifest metadata does not match this host or update entry",
        ));
    }
    let list_file = engine.file_list()?;
    let list = crate::engine_files::EngineFileList::verify(
        &read_verified(&directory.join(&list_file.name), list_file, public_key)?,
        &list_file.signature,
        public_key,
    )?;
    if !list.names(&engine.id, expected_os, expected_arch) || !list.describes(&parsed) {
        return Err(invalid(
            "The engine file list does not belong to this engine package or host",
        ));
    }
    for part in &engine.parts {
        verify_file(&directory.join(&part.name), part, public_key)?;
    }
    let files =
        crate::engine_payload::install_manifest_with_files(&manifest, directory, engine_dir)?;
    require_listed_files(&files, &list)?;
    Ok((files, list))
}

/// The unpacked files must be the signed list's, path for path, size and digest.
pub(crate) fn require_listed_files(
    files: &[crate::engine_payload::InstalledEngineFile],
    list: &crate::engine_files::EngineFileList,
) -> AppResult<()> {
    if files != list.files.as_slice() {
        return Err(invalid(
            "The unpacked engine differs from its signed file list",
        ));
    }
    Ok(())
}

#[cfg(test)]
pub(crate) fn install_engine_package(
    directory: &Path,
    engine: &EngineUpdate,
    public_key: &str,
    engine_dir: &Path,
) -> AppResult<()> {
    install_engine_package_for(
        directory,
        engine,
        public_key,
        engine_dir,
        std::env::consts::OS,
        std::env::consts::ARCH,
    )
    .map(|_| ())
}

/// A temporary file of our own: a leftover (or a planted link) is removed, never followed.
fn create_temporary(path: &Path) -> AppResult<fs::File> {
    let _ = fs::remove_file(path);
    Ok(fs::OpenOptions::new()
        .write(true)
        .create_new(true)
        .open(path)?)
}
async fn download_file(
    file: &DownloadFile,
    directory: &Path,
    config: &UpdateConfig,
    cancel: &AtomicBool,
    progress: &mut impl FnMut(u64),
) -> AppResult<()> {
    if !safe_file_name(&file.name) {
        return Err(invalid("Unsafe update filename"));
    }
    let url: reqwest::Url = file
        .url
        .parse()
        .map_err(|e| invalid(format!("Invalid download URL: {e}")))?;
    let local = cfg!(debug_assertions)
        && config.feed.starts_with("http://127.0.0.1:")
        && url.host_str() == Some("127.0.0.1");
    if url.scheme() != "https" && !local {
        return Err(invalid("Update downloads require HTTPS"));
    }
    let path = directory.join(&file.name);
    if path.is_file() && verify_file(&path, file, &config.public_key).is_ok() {
        progress(file.size);
        return Ok(());
    }
    let temporary = directory.join(format!("{}.partial", file.name));
    let result = async {
        let client = reqwest::Client::builder()
            .https_only(!local)
            .connect_timeout(Duration::from_secs(15))
            .timeout(Duration::from_secs(3600))
            .build()?;
        let request = client.get(url).send();
        tokio::pin!(request);
        let response = loop {
            if cancel.load(Ordering::SeqCst) {
                return Err(invalid("Update download cancelled"));
            }
            match tokio::time::timeout(Duration::from_millis(200), &mut request).await {
                Err(_) => continue,
                Ok(response) => break response?.error_for_status()?,
            }
        };
        let mut stream = response.bytes_stream();
        let mut output = create_temporary(&temporary)?;
        let mut size = 0;
        loop {
            if cancel.load(Ordering::SeqCst) {
                return Err(invalid("Update download cancelled"));
            }
            let next = tokio::time::timeout(Duration::from_millis(200), stream.next()).await;
            let chunk = match next {
                Err(_) => continue,
                Ok(None) => break,
                Ok(Some(chunk)) => chunk?,
            };
            size += chunk.len() as u64;
            if size > file.size {
                return Err(invalid("Update exceeded its declared download size"));
            }
            output.write_all(&chunk)?;
            progress(chunk.len() as u64);
        }
        output.sync_all()?;
        drop(output);
        if cancel.load(Ordering::SeqCst) {
            return Err(invalid("Update download cancelled"));
        }
        verify_file(&temporary, file, &config.public_key)?;
        fs::rename(&temporary, &path)?;
        Ok(())
    }
    .await;
    if result.is_err() {
        let _ = fs::remove_file(&temporary);
    }
    result
}
/// Join verified parts into the package and verify it as one signed file. Each part is
/// removed once copied, so the parts and the package never need twice the space.
fn join_parts(
    parts: &[DownloadFile],
    directory: &Path,
    whole: &DownloadFile,
    public_key: &str,
) -> AppResult<()> {
    let path = directory.join(&whole.name);
    let temporary = directory.join(format!("{}.partial", whole.name));
    let result = (|| -> AppResult<()> {
        let mut output = create_temporary(&temporary)?;
        for part in parts {
            let source = directory.join(&part.name);
            std::io::copy(&mut fs::File::open(&source)?, &mut output)?;
            fs::remove_file(&source)?;
        }
        output.sync_all()?;
        drop(output);
        verify_file(&temporary, whole, public_key)?;
        fs::rename(&temporary, &path)?;
        Ok(())
    })();
    if result.is_err() {
        let _ = fs::remove_file(&temporary);
    }
    result
}

/// Download the application package: one file, or its parts joined into one.
async fn download_application(
    file: &DownloadFile,
    parts: &[DownloadFile],
    directory: &Path,
    config: &UpdateConfig,
    cancel: &AtomicBool,
    progress: &mut impl FnMut(u64),
) -> AppResult<()> {
    if parts.is_empty() {
        return download_file(file, directory, config, cancel, progress).await;
    }
    let path = directory.join(&file.name);
    if path.is_file() && verify_file(&path, file, &config.public_key).is_ok() {
        progress(file.size);
        return Ok(());
    }
    for part in parts {
        download_file(part, directory, config, cancel, progress).await?;
    }
    if cancel.load(Ordering::SeqCst) {
        return Err(invalid("Update download cancelled"));
    }
    let (parts, directory, file) = (parts.to_vec(), directory.to_path_buf(), file.clone());
    let public_key = config.public_key.clone();
    tauri::async_runtime::spawn_blocking(move || join_parts(&parts, &directory, &file, &public_key))
        .await
        .map_err(|e| invalid(e.to_string()))?
}
#[tauri::command]
pub async fn download_update(state: State<'_, Arc<AppState>>, app: AppHandle) -> AppResult<()> {
    crate::distribution::require_direct_updates()?;
    require_self_update(&UpdateConfig::load(), state.paths.is_portable_copy())?;
    if state.engines.busy.load(Ordering::SeqCst) {
        return Err(invalid("An engine installation is already running"));
    }
    let _busy = acquire(&state.updates.busy)?;
    state.updates.cancel.store(false, Ordering::SeqCst);
    let (file, config, contract, engine_backend, engine_package, engine_unpacked_size) = {
        let checked = lock(&state.updates.checked)?;
        let checked = checked
            .as_ref()
            .ok_or_else(|| invalid("Check for updates first"))?;
        (
            DownloadFile {
                name: APPLICATION_FILE.into(),
                url: checked.update.download_url.to_string(),
                size: checked.contract.size,
                sha256: checked.contract.sha256.clone(),
                signature: checked.update.signature.clone(),
            },
            checked.config.clone(),
            checked.contract.clone(),
            checked.engine_backend.clone(),
            checked.engine_package.clone(),
            checked.engine_unpacked_size,
        )
    };
    let directory = state.paths.next_root.join("updates");
    fs::create_dir_all(&directory)?;
    let mut status = lock(&state.updates.status)?.clone();
    // While split parts are joined, one part exists twice.
    let joining = contract
        .parts
        .iter()
        .map(|part| part.size)
        .max()
        .unwrap_or(0);
    // Files an earlier attempt left complete are on the disk already: the free space
    // measured now no longer includes them.
    let engine_files = engine_package
        .iter()
        .filter(|engine| {
            engine_needs_package_for(&state.paths.next_root, &config, &engine.id, &engine_backend)
        })
        .flat_map(EngineUpdate::downloads);
    let present = already_downloaded(&directory, std::iter::once(&file).chain(engine_files));
    let unpacked_need = contract.unpacked_size.max(engine_unpacked_size);
    let needed = status
        .size
        .saturating_sub(present)
        .checked_add(unpacked_need)
        .and_then(|s| s.checked_add(joining))
        .and_then(|s| s.checked_add(256 * 1024 * 1024))
        .ok_or_else(|| invalid("Update size overflow"))?;
    require_space(fs2::available_space(&directory)?, needed)?;
    status.stage = "downloading".into();
    status.downloaded = 0;
    publish(&state, &app, &mut status);
    let result = async {
        let mut progress = |count| {
            status.downloaded += count;
            publish(&state, &app, &mut status);
        };
        download_application(
            &file,
            &contract.parts,
            &directory,
            &config,
            &state.updates.cancel,
            &mut progress,
        )
        .await?;
        if let Some(engine) = engine_package.filter(|e| {
            engine_needs_package_for(&state.paths.next_root, &config, &e.id, &engine_backend)
        }) {
            engine.file_list()?;
            for file in engine.downloads() {
                download_file(
                    file,
                    &directory,
                    &config,
                    &state.updates.cancel,
                    &mut progress,
                )
                .await?;
            }
        }
        Ok::<_, AppError>(())
    }
    .await;
    status.stage = if result.is_ok() {
        "downloaded"
    } else {
        "available"
    }
    .into();
    status.message = if let Err(error) = &result {
        error.to_string()
    } else {
        "Signature verified. Install when your queue has finished.".into()
    };
    if result.is_ok() {
        *lock(&state.updates.staged)? = Some(directory);
    }
    publish(&state, &app, &mut status);
    result
}
#[tauri::command]
pub fn cancel_update(state: State<'_, Arc<AppState>>) {
    state.updates.cancel.store(true, Ordering::SeqCst);
}
#[tauri::command]
pub fn discard_update(state: State<'_, Arc<AppState>>) -> AppResult<()> {
    crate::distribution::require_direct_updates()?;
    if state.engines.busy.load(Ordering::SeqCst) {
        return Err(invalid("An engine installation is already running"));
    }
    let _busy = acquire(&state.updates.busy)?;
    let directory = state.paths.next_root.join("updates");
    if directory.exists() {
        for entry in fs::read_dir(&directory)? {
            let entry = entry?;
            if entry.file_name() == "engine-cache" {
                continue;
            }
            let path = entry.path();
            if fs::symlink_metadata(&path)?.file_type().is_dir() {
                fs::remove_dir_all(&path)?;
            } else {
                fs::remove_file(&path)?;
            }
        }
    }
    *lock(&state.updates.staged)? = None;
    *lock(&state.updates.checked)? = None;
    *lock(&state.updates.status)? = UpdateStatus::default();
    Ok(())
}
#[tauri::command]
pub fn recover_update_settings(state: State<'_, Arc<AppState>>, app: AppHandle) -> AppResult<()> {
    if !lock(&state.runtime)?.active_job_id.is_empty() {
        return Err(invalid("Finish or cancel processing before recovery"));
    }
    {
        // One settings writer at a time, from moving the broken file aside to writing the
        // recovered one: a switch saved meanwhile waits and then applies on top.
        let _io = lock(&state.settings_io)?;
        crate::settings::recover_defaults(&state.paths)?;
        let (settings, recipes) = crate::settings::load(&state.paths);
        state.grants.reconcile_outputs(&settings.output_directory);
        state.grants.reconcile_models(
            &settings.custom_model_path,
            &settings.custom_models,
            &settings.custom_edit_model,
            &recipes,
        );
        *lock(&state.settings)? = settings;
        *lock(&state.recipes)? = recipes;
        state.write_settings()?;
    }
    crate::native_menu::reconcile(&app);
    crate::state::emit_state_changed(&app);
    Ok(())
}

pub fn ensure_not_installing(state: &AppState) -> AppResult<()> {
    if state.updates.installing.load(Ordering::SeqCst) {
        return Err(invalid("An update is being installed"));
    }
    Ok(())
}
/// The bytes of those files that already exist in `directory` at their full size.
fn already_downloaded<'a>(directory: &Path, files: impl Iterator<Item = &'a DownloadFile>) -> u64 {
    files
        .filter(|file| {
            safe_file_name(&file.name)
                && fs::metadata(directory.join(&file.name)).is_ok_and(|m| m.len() == file.size)
        })
        .map(|file| file.size)
        .sum()
}
pub(crate) fn require_space(available: u64, needed: u64) -> AppResult<()> {
    if available < needed {
        return Err(invalid(
            "Not enough free disk space to download and install this update",
        ));
    }
    Ok(())
}
pub(crate) fn safe_id(id: &str) -> bool {
    !id.is_empty()
        && id.len() <= 128
        && id
            .bytes()
            .all(|c| c.is_ascii_alphanumeric() || c == b'-' || c == b'_')
}

pub(crate) fn worker_executable_name() -> &'static str {
    if cfg!(windows) {
        "localsr-worker.exe"
    } else {
        "localsr-worker"
    }
}

#[derive(Clone, Debug, Deserialize, Serialize, PartialEq, Eq)]
pub(crate) struct EngineMeta {
    pub id: String,
    pub backend: String,
    pub os: String,
    pub arch: String,
    pub protocol_version: u32,
    pub handshake_passed: bool,
    #[serde(default)]
    pub verified_install: bool,
    #[serde(default)]
    pub version: String,
    #[serde(default)]
    pub files: Vec<crate::engine_payload::InstalledEngineFile>,
}

fn plain_engine_metadata(path: &Path) -> io::Result<fs::Metadata> {
    let meta = fs::symlink_metadata(path)?;
    // On Windows, std reads the reparse tag (FileAttributeTagInfo) and reports
    // `is_symlink` exactly for name surrogates: symbolic links, junctions and
    // mount points. Compressed (WOF), cloud placeholder and deduplicated files
    // are reparse points too, but plain files or folders, and stay allowed.
    if meta.file_type().is_symlink() {
        return Err(io::Error::new(
            io::ErrorKind::InvalidData,
            "Linked engine path",
        ));
    }
    Ok(meta)
}

pub(crate) fn real_engine_directory(path: &Path) -> io::Result<()> {
    if plain_engine_metadata(path)?.is_dir() {
        Ok(())
    } else {
        Err(io::Error::new(
            io::ErrorKind::InvalidData,
            "Invalid engine folder",
        ))
    }
}

pub(crate) fn engine_directory_exists(path: &Path) -> AppResult<bool> {
    match real_engine_directory(path) {
        Ok(()) => Ok(true),
        Err(error) if error.kind() == io::ErrorKind::NotFound => Ok(false),
        Err(error) => Err(error.into()),
    }
}

pub(crate) fn engine_install_root(next_root: &Path, id: &str) -> AppResult<PathBuf> {
    if !safe_id(id) {
        return Err(invalid("Invalid engine identity"));
    }
    let engines = next_root.join("engines");
    real_engine_directory(&engines)?;
    let root = engines.join(id);
    real_engine_directory(&root)?;
    Ok(root)
}

pub(crate) fn read_engine_meta(next_root: &Path, id: &str) -> Option<EngineMeta> {
    read_engine_meta_in(&engine_install_root(next_root, id).ok()?)
}

fn read_engine_meta_in(root: &Path) -> Option<EngineMeta> {
    real_engine_directory(root).ok()?;
    let path = root.join("meta.json");
    if !plain_engine_metadata(&path).ok()?.is_file() {
        return None;
    }
    let bytes = fs::read(path).ok()?;
    serde_json::from_slice(&bytes).ok()
}

pub(crate) fn write_engine_meta(next_root: &Path, meta: &EngineMeta) -> AppResult<()> {
    let root = engine_install_root(next_root, &meta.id)?;
    update_storage::write_atomic(&root.join("meta.json"), &serde_json::to_vec_pretty(meta)?)
}

pub(crate) fn mark_engine_needs_reinstall(next_root: &Path, id: &str) {
    if let Some(mut meta) = read_engine_meta(next_root, id) {
        if meta.verified_install {
            meta.verified_install = false;
            let _ = write_engine_meta(next_root, &meta);
        }
    }
}

pub(crate) fn valid_engine_file_list(files: &[crate::engine_payload::InstalledEngineFile]) -> bool {
    if files.is_empty() {
        return false;
    }
    let worker_name = worker_executable_name();
    let mut seen = HashSet::new();
    let mut has_worker = false;
    for entry in files {
        let path = Path::new(&entry.path);
        if !crate::engine_payload::safe_relative(path)
            || entry.path != crate::engine_payload::canonical_relative_path(path)
            || entry.sha256.len() != 64
            || !entry
                .sha256
                .bytes()
                .all(|c| c.is_ascii_hexdigit() && !c.is_ascii_uppercase())
            || !seen.insert(entry.path.to_lowercase())
        {
            return false;
        }
        if entry.path == worker_name {
            has_worker = true;
        }
    }
    has_worker
}

fn inspect_engine_tree(
    root: &Path,
    mut inspect_file: impl FnMut(&Path, &fs::Metadata) -> AppResult<()>,
) -> AppResult<()> {
    let mut folders = vec![root.to_path_buf()];
    while let Some(directory) = folders.pop() {
        real_engine_directory(&directory)?;
        for entry in fs::read_dir(&directory)? {
            let path = entry?.path();
            let meta = plain_engine_metadata(&path)?;
            if meta.is_dir() {
                folders.push(path);
            } else if meta.is_file() {
                inspect_file(&path, &meta)?;
            } else {
                return Err(invalid(format!("Invalid engine file: {}", path.display())));
            }
        }
    }
    Ok(())
}

pub(crate) fn check_engine_tree_is_real(root: &Path) -> AppResult<()> {
    inspect_engine_tree(root, |_, _| Ok(()))
}

/// Read-only check of an installed engine: host metadata, no links and sizes.
pub(crate) fn installed_engine_looks_intact(next_root: &Path, id: &str) -> bool {
    read_engine_meta(next_root, id).is_some_and(|meta| {
        meta.id == id
            && engine_meta_valid_for_host(&meta, std::env::consts::OS, std::env::consts::ARCH)
            && engine_update_matches_host(&next_root.join("engines").join(id))
            && quick_verify_engine_files(next_root, id, &meta)
    })
}

pub(crate) fn quick_verify_engine_files(next_root: &Path, id: &str, meta: &EngineMeta) -> bool {
    check_engine_files(next_root, id, meta, false)
}

/// How long the window's engine list trusts the last size check of an installed engine whose
/// install did not change.
const DISPLAY_CHECK_TTL: std::time::Duration = std::time::Duration::from_secs(5);

/// What tells a changed or replaced install without walking it: the engine's folder, the
/// folder of its files, its signed file list and its metadata. Each stamp has the file
/// number and change time, which a rewrite with a restored modification time still moves.
#[derive(PartialEq, Eq)]
struct InstallStamp([Option<EngineFileStamp>; 4]);

impl InstallStamp {
    fn of(root: &Path) -> Self {
        let stamp = |path: PathBuf| {
            fs::symlink_metadata(path)
                .ok()
                .and_then(|meta| EngineFileStamp::from_metadata(&meta).ok())
        };
        Self([
            stamp(root.to_path_buf()),
            stamp(root.join("engine")),
            stamp(root.join(crate::engine_files::SIGNED_LIST_FILE)),
            stamp(root.join("meta.json")),
        ])
    }
}

struct DisplayCheck {
    stamp: InstallStamp,
    checked_at: std::time::Instant,
    ok: bool,
}

// Per-process: the size check each window refresh made of every installed engine, which walks
// all of its files (thousands) on the thread that answers the window.
type DisplayCheckKey = (PathBuf, String, String);
static DISPLAY_CHECKS: std::sync::LazyLock<
    std::sync::Mutex<HashMap<DisplayCheckKey, DisplayCheck>>,
> = std::sync::LazyLock::new(|| std::sync::Mutex::new(HashMap::new()));

/// `quick_verify_engine_files` for what the window shows (the engine list, the engine the
/// next start would pick). The answer of an earlier check is reused for up to
/// `DISPLAY_CHECK_TTL` while the install is unchanged (`InstallStamp`); a file of the engine
/// that changed in place inside that time shows at the next check. Starting a worker, switching
/// the engine and importing never use this: they check the files themselves.
pub(crate) fn quick_verify_engine_files_for_display(
    next_root: &Path,
    id: &str,
    meta: &EngineMeta,
) -> bool {
    display_check_at(
        next_root,
        id,
        meta,
        std::time::Instant::now(),
        DISPLAY_CHECK_TTL,
        || quick_verify_engine_files(next_root, id, meta),
    )
}

fn display_check_at(
    next_root: &Path,
    id: &str,
    meta: &EngineMeta,
    now: std::time::Instant,
    ttl: std::time::Duration,
    check: impl FnOnce() -> bool,
) -> bool {
    let Ok(root) = engine_install_root(next_root, id) else {
        return false;
    };
    let key = (root.clone(), meta.os.clone(), meta.arch.clone());
    let stamp = InstallStamp::of(&root);
    if let Ok(checks) = DISPLAY_CHECKS.lock() {
        if let Some(last) = checks.get(&key) {
            if last.stamp == stamp && now.saturating_duration_since(last.checked_at) < ttl {
                return last.ok;
            }
        }
    }
    let ok = check();
    if let Ok(mut checks) = DISPLAY_CHECKS.lock() {
        checks.insert(
            key,
            DisplayCheck {
                stamp,
                checked_at: now,
                ok,
            },
        );
    }
    ok
}

fn engine_code_file(relative: &str) -> bool {
    let path = Path::new(relative);
    let Some(name) = path.file_name().and_then(|name| name.to_str()) else {
        return false;
    };
    let name = name.to_ascii_lowercase();
    // The worker contains the PYZ archive. The bootloader also imports from
    // base_library.zip, and the frozen importer can load modules from disk. Packages
    // load the modules their distribution's entry_points.txt names.
    matches!(
        name.as_str(),
        "localsr-worker"
            | "localsr-worker.pkg"
            | "sd-cli"
            | "python"
            | "base_library.zip"
            | "entry_points.txt"
    ) || matches!(
        Path::new(&name).extension().and_then(|ext| ext.to_str()),
        Some(
            "exe"
                | "dll"
                | "pyd"
                | "so"
                | "dylib"
                | "pyz"
                | "py"
                | "pyw"
                | "pyc"
                | "pth"
                | "manifest"
        )
    ) || name.rsplit_once(".so.").is_some_and(|(_, version)| {
        version
            .split('.')
            .all(|part| !part.is_empty() && part.bytes().all(|byte| byte.is_ascii_digit()))
    }) || path.ancestors().skip(1).any(|dir| {
        dir.extension()
            .is_some_and(|ext| ext.eq_ignore_ascii_case("framework"))
            && dir
                .file_stem()
                .is_some_and(|stem| stem.eq_ignore_ascii_case(&name))
    })
}

/// A file a file manager writes into a folder someone looked at, by its exact name:
/// Finder's `.DS_Store` and its `._` companions on volumes without extended attributes,
/// Explorer's `Thumbs.db` and `desktop.ini`, Dolphin's `.directory`.
fn folder_view_file(path: &Path) -> bool {
    path.file_name()
        .and_then(|name| name.to_str())
        .is_some_and(|name| {
            matches!(
                name,
                ".DS_Store" | "Thumbs.db" | "desktop.ini" | ".directory"
            ) || name.starts_with("._")
        })
}

/// Whether a file is a program by its permissions or contents: helpers such as
/// `localsr-media`, `torch_shm_manager` or `protoc` have no extension.
fn executable_content(path: &Path, stat: &fs::Metadata) -> bool {
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        if stat.permissions().mode() & 0o111 != 0 {
            return true;
        }
    }
    #[cfg(not(unix))]
    let _ = stat;
    let mut magic = [0_u8; 4];
    let read = fs::File::open(path).and_then(|mut file| {
        let mut filled = 0;
        while filled < magic.len() {
            match file.read(&mut magic[filled..])? {
                0 => break,
                count => filled += count,
            }
        }
        Ok(filled)
    });
    let Ok(read) = read else {
        // Unreadable: hash it, which then fails.
        return true;
    };
    let magic = &magic[..read];
    magic.starts_with(b"MZ")
        || magic.starts_with(b"#!")
        || matches!(
            magic,
            [0x7f, b'E', b'L', b'F']
                | [0xfe, 0xed, 0xfa, 0xce]
                | [0xfe, 0xed, 0xfa, 0xcf]
                | [0xce, 0xfa, 0xed, 0xfe]
                | [0xcf, 0xfa, 0xed, 0xfe]
                | [0xca, 0xfe, 0xba, 0xbe]
                | [0xca, 0xfe, 0xba, 0xbf]
        )
}

#[derive(Clone, Copy)]
enum EngineCheck {
    Sizes,
    Code,
    Full,
}

/// The key engine file lists are signed with: the update key this build was compiled
/// with. Tests use the release tooling's disposable test key, or the one the upgrade
/// check names.
pub(crate) fn release_public_key() -> String {
    #[cfg(test)]
    {
        std::env::var("LSR_PROBE_PUBLIC_KEY")
            .unwrap_or_else(|_| crate::engine_files::test_signing::public_key())
    }
    #[cfg(not(test))]
    {
        UpdateConfig::load().public_key
    }
}

/// The files the engine folder `root` must hold for engine `id`: its release-signed
/// list. The list in meta.json is not consulted.
pub(crate) fn signed_engine_files(
    root: &Path,
    id: &str,
    os: &str,
    arch: &str,
) -> Option<Vec<crate::engine_payload::InstalledEngineFile>> {
    match crate::engine_files::installed(root, id, os, arch, &release_public_key()) {
        crate::engine_files::Installed::Signed(list) => Some(list.files),
        _ => None,
    }
}

/// Whether engine `id` has no file list at all, as an engine installed by a version
/// before signed lists has; such an engine is kept but not started until its list is
/// fetched (engine_manager::anchor_installed_engines).
pub(crate) fn engine_lacks_file_list(next_root: &Path, id: &str) -> bool {
    engine_install_root(next_root, id).is_ok_and(|root| {
        matches!(
            fs::symlink_metadata(root.join(crate::engine_files::SIGNED_LIST_FILE)),
            Err(error) if error.kind() == io::ErrorKind::NotFound
        )
    })
}

/// Whether engine `id` is one an earlier version installed that waits for its signed file
/// list and can take one: it has a worker and either valid host metadata or, for the id
/// this host was built for, no metadata at all (the updaters of 0.4.0 to 0.5.0 wrote none).
/// An engine marked for reinstallation does not wait.
pub(crate) fn engine_awaits_file_list(
    next_root: &Path,
    id: &str,
    compiled_id: &str,
    os: &str,
    arch: &str,
) -> bool {
    if !safe_id(id)
        || !engine_lacks_file_list(next_root, id)
        || engine_executable_path(next_root, id).is_none()
    {
        return false;
    }
    let recorded = read_engine_meta(next_root, id)
        .is_some_and(|meta| meta.id == id && engine_meta_valid_for_host(&meta, os, arch));
    let unrecorded = engine_install_root(next_root, id).is_ok_and(|root| {
        matches!(
            fs::symlink_metadata(root.join("meta.json")),
            Err(error) if error.kind() == io::ErrorKind::NotFound
        )
    });
    recorded || (unrecorded && id == compiled_id)
}

fn check_engine_files(next_root: &Path, id: &str, meta: &EngineMeta, hash_code: bool) -> bool {
    engine_install_root(next_root, id).is_ok_and(|root| {
        signed_engine_files(&root, id, &meta.os, &meta.arch).is_some_and(|files| {
            check_engine_directory_files(&root.join("engine"), &files, hash_code)
        })
    })
}

pub(crate) fn check_engine_directory_files(
    engine_dir: &Path,
    files: &[crate::engine_payload::InstalledEngineFile],
    hash_code: bool,
) -> bool {
    let check = if hash_code {
        EngineCheck::Code
    } else {
        EngineCheck::Sizes
    };
    verify_engine_directory(engine_dir, files, check).is_ok()
}

pub(crate) fn full_verify_engine_files(
    next_root: &Path,
    id: &str,
    meta: &EngineMeta,
) -> AppResult<()> {
    let root = engine_install_root(next_root, id)?;
    let files = signed_engine_files(&root, id, &meta.os, &meta.arch)
        .ok_or_else(|| invalid("The engine has no valid signed file list"))?;
    verify_engine_directory(&root.join("engine"), &files, EngineCheck::Full)
}

#[cfg(test)]
std::thread_local! {
    static ENGINE_FILE_HASH_COUNT: std::cell::Cell<usize> = const { std::cell::Cell::new(0) };
}

#[cfg(test)]
fn reset_engine_file_hash_count() {
    ENGINE_FILE_HASH_COUNT.with(|count| count.set(0));
}

#[cfg(test)]
fn engine_file_hash_count() -> usize {
    ENGINE_FILE_HASH_COUNT.with(std::cell::Cell::get)
}

#[cfg(test)]
fn record_engine_file_hash() {
    ENGINE_FILE_HASH_COUNT.with(|count| count.set(count.get() + 1));
}

#[derive(Clone, PartialEq, Eq)]
struct EngineFileStamp {
    len: u64,
    modified: std::time::SystemTime,
    #[cfg(unix)]
    dev: u64,
    #[cfg(unix)]
    ino: u64,
    #[cfg(unix)]
    ctime: i64,
    #[cfg(unix)]
    ctime_nsec: i64,
    #[cfg(windows)]
    creation_time: u64,
    #[cfg(windows)]
    last_write_time: u64,
}

impl EngineFileStamp {
    fn from_metadata(meta: &fs::Metadata) -> io::Result<Self> {
        #[cfg(unix)]
        use std::os::unix::fs::MetadataExt;
        #[cfg(windows)]
        use std::os::windows::fs::MetadataExt;

        Ok(Self {
            len: meta.len(),
            modified: meta.modified()?,
            #[cfg(unix)]
            dev: meta.dev(),
            #[cfg(unix)]
            ino: meta.ino(),
            #[cfg(unix)]
            ctime: meta.ctime(),
            #[cfg(unix)]
            ctime_nsec: meta.ctime_nsec(),
            #[cfg(windows)]
            creation_time: meta.creation_time(),
            #[cfg(windows)]
            last_write_time: meta.last_write_time(),
        })
    }
}

#[derive(Clone)]
struct CachedCodeFile {
    expected_sha256: String,
    stamp: EngineFileStamp,
}

// Per-process cache of engine code files that passed their checksum. The engine restarts
// after every Stop; a file is hashed again whenever its stamp or expected checksum changes.
static ENGINE_CODE_HASH_CACHE: std::sync::LazyLock<
    std::sync::Mutex<HashMap<PathBuf, CachedCodeFile>>,
> = std::sync::LazyLock::new(|| std::sync::Mutex::new(HashMap::new()));

fn code_cache_key(path: &Path) -> Option<PathBuf> {
    std::path::absolute(path).ok()
}

fn remove_cached_code_key(key: &Option<PathBuf>) {
    let Some(key) = key else {
        return;
    };
    if let Ok(mut cache) = ENGINE_CODE_HASH_CACHE.lock() {
        cache.remove(key);
    }
}

/// Hash every code file of engine `id` again at its next start, rather than trusting the
/// stamps recorded when they last passed: after its worker ended in a way LocalSR did not
/// ask for.
pub(crate) fn forget_verified_engine_code(next_root: &Path, id: &str) {
    let Some(engine) = code_cache_key(&next_root.join("engines").join(id).join("engine")) else {
        return;
    };
    if let Ok(mut cache) = ENGINE_CODE_HASH_CACHE.lock() {
        cache.retain(|path, _| !path.starts_with(&engine));
    }
}

fn hash_opened_engine_file(file: &mut fs::File) -> io::Result<(u64, String)> {
    #[cfg(test)]
    record_engine_file_hash();
    crate::engine_payload::sha256_reader(file)
}

fn hash_engine_file(path: &Path) -> io::Result<(u64, String)> {
    let mut file = fs::File::open(path)?;
    hash_opened_engine_file(&mut file)
}

fn verify_code_file_cached(path: &Path, expected_size: u64, expected_sha256: &str) -> bool {
    let key = code_cache_key(path);
    let Ok(mut file) = fs::File::open(path) else {
        remove_cached_code_key(&key);
        return false;
    };
    // Read the stamp from the opened handle so it always describes the same file
    // whose bytes are hashed on a miss.
    let Ok(meta) = file.metadata() else {
        remove_cached_code_key(&key);
        return false;
    };
    if !meta.is_file() {
        remove_cached_code_key(&key);
        return false;
    }
    let stamp = EngineFileStamp::from_metadata(&meta).ok();

    if let (Some(key), Some(stamp)) = (&key, &stamp) {
        if let Ok(cache) = ENGINE_CODE_HASH_CACHE.lock() {
            if stamp.len == expected_size
                && cache.get(key).is_some_and(|entry| {
                    entry.expected_sha256 == expected_sha256 && &entry.stamp == stamp
                })
            {
                return true;
            }
        }
    }

    let ok = hash_opened_engine_file(&mut file)
        .is_ok_and(|(size, digest)| size == expected_size && digest == expected_sha256);

    if let Some(key) = key {
        if let Ok(mut cache) = ENGINE_CODE_HASH_CACHE.lock() {
            if ok {
                if let Some(stamp) = stamp {
                    cache.insert(
                        key,
                        CachedCodeFile {
                            expected_sha256: expected_sha256.to_owned(),
                            stamp,
                        },
                    );
                } else {
                    cache.remove(&key);
                }
            } else {
                cache.remove(&key);
            }
        }
    }
    ok
}

fn verify_engine_directory(
    engine_dir: &Path,
    files: &[crate::engine_payload::InstalledEngineFile],
    check: EngineCheck,
) -> AppResult<()> {
    if !valid_engine_file_list(files) {
        return Err(invalid(
            "Engine verification metadata is missing or invalid",
        ));
    }
    let mut expected: HashMap<_, _> = files
        .iter()
        .map(|entry| (entry.path.as_str(), entry))
        .collect();
    inspect_engine_tree(engine_dir, |path, stat| {
        let relative = path
            .strip_prefix(engine_dir)
            .expect("file is inside the engine");
        let relative = crate::engine_payload::canonical_relative_path(relative);
        let code = || engine_code_file(&relative) || executable_content(path, stat);
        // The signed list names every file of the engine.
        let Some(entry) = expected.remove(relative.as_str()) else {
            // Never a file that could be code, whatever its name.
            if folder_view_file(path) && !code() {
                return Ok(());
            }
            if matches!(check, EngineCheck::Code) {
                remove_cached_code_key(&code_cache_key(path));
            }
            return Err(invalid(format!(
                "Engine file is not on its list: {relative}"
            )));
        };
        if stat.len() != entry.size {
            if matches!(check, EngineCheck::Code) {
                remove_cached_code_key(&code_cache_key(path));
            }
            return Err(invalid(format!(
                "Engine file has the wrong size: {relative}"
            )));
        }
        let hash_matches = match check {
            EngineCheck::Sizes => true,
            EngineCheck::Code => {
                !code() || verify_code_file_cached(path, entry.size, &entry.sha256)
            }
            EngineCheck::Full => hash_engine_file(path)
                .is_ok_and(|(size, digest)| size == entry.size && digest == entry.sha256),
        };
        if !hash_matches {
            return Err(invalid(format!(
                "Engine file failed checksum verification: {relative}"
            )));
        }
        Ok(())
    })?;
    if let Some(path) = expected.keys().next() {
        return Err(invalid(format!("Engine file is missing: {path}")));
    }
    Ok(())
}

pub(crate) fn engine_meta_valid_for_host(meta: &EngineMeta, os: &str, arch: &str) -> bool {
    meta.handshake_passed
        && meta.verified_install
        && meta.os == os
        && meta.arch == arch
        && meta.protocol_version == PROTOCOL_VERSION
        && safe_id(&meta.id)
}

#[cfg(test)]
pub(crate) fn test_engine_files(
    next_root: &Path,
    id: &str,
) -> Vec<crate::engine_payload::InstalledEngineFile> {
    fn walk(root: &Path, dir: &Path, out: &mut Vec<crate::engine_payload::InstalledEngineFile>) {
        let Ok(entries) = fs::read_dir(dir) else {
            return;
        };
        for entry in entries.flatten() {
            let path = entry.path();
            if path.is_dir() {
                walk(root, &path, out);
            } else if path.is_file() {
                if let (Ok(rel), Ok((size, sha256))) = (
                    path.strip_prefix(root),
                    crate::engine_payload::sha256_file(&path),
                ) {
                    out.push(crate::engine_payload::InstalledEngineFile {
                        path: crate::engine_payload::canonical_relative_path(rel),
                        size,
                        sha256,
                    });
                }
            }
        }
    }
    let engine_dir = next_root.join("engines").join(id).join("engine");
    let mut files = Vec::new();
    walk(&engine_dir, &engine_dir, &mut files);
    files.sort_by(|a, b| a.path.cmp(&b.path));
    files
}

/// Keep the signed list `list` with installed engine `id`, which an earlier version of
/// LocalSR installed without one, once its files match the list.
///
/// An engine with valid host metadata (installed by 0.5.2 to 0.6) gets the list beside it
/// and metadata that names the listed files. An engine without metadata, which the
/// updaters of 0.4.0 to 0.5.0 install under the new release's id, is recorded only for the
/// id this host was built for and only after a handshake. An engine that already has a
/// list, is being installed, or whose metadata marks it for reinstallation is left alone.
#[allow(clippy::too_many_arguments)]
pub(crate) fn anchor_installed_engine(
    next_root: &Path,
    id: &str,
    list: &crate::engine_files::EngineFileList,
    compiled_id: &str,
    os: &str,
    arch: &str,
    handshake: impl FnOnce(&Path) -> bool,
) -> AppResult<()> {
    let root = engine_install_root(next_root, id)?;
    if !list.names(id, os, arch) {
        return Err(invalid("The engine file list names another engine or host"));
    }
    if !engine_lacks_file_list(next_root, id) {
        return Err(invalid("The engine already has a file list"));
    }
    let engine = root.join("engine");
    let meta = match fs::symlink_metadata(root.join("meta.json")) {
        Err(error) if error.kind() == io::ErrorKind::NotFound => None,
        Ok(_) => Some(
            read_engine_meta_in(&root)
                .filter(|meta| meta.id == id && engine_meta_valid_for_host(meta, os, arch))
                .ok_or_else(|| invalid("The installed engine needs to be installed again"))?,
        ),
        Err(error) => return Err(error.into()),
    };
    // Files that differ from the release's list never match it: the engine is marked for
    // reinstallation, so that it is not checked against the feed again.
    let check_files = || {
        verify_engine_directory(&engine, &list.files, EngineCheck::Code).inspect_err(|error| {
            if files_differ(error) {
                mark_engine_without_list_for_reinstall(next_root, id, &list.backend, os, arch);
            }
        })
    };
    let meta = match meta {
        Some(meta) => {
            check_files()?;
            EngineMeta {
                files: list.files.clone(),
                ..meta
            }
        }
        None => {
            if id != compiled_id || pending_engine_start(&root).is_some() {
                return Err(invalid("The installed engine has no metadata"));
            }
            let executable = engine_executable_path(next_root, id)
                .ok_or_else(|| invalid("The installed engine has no worker"))?;
            check_files()?;
            if !handshake(&executable) {
                return Err(invalid("The installed engine did not start"));
            }
            EngineMeta {
                id: id.to_owned(),
                backend: list.backend.to_ascii_lowercase(),
                os: os.into(),
                arch: arch.into(),
                protocol_version: PROTOCOL_VERSION,
                handshake_passed: true,
                verified_install: true,
                version: list.version.clone(),
                files: list.files.clone(),
            }
        }
    };
    // The list first: until meta.json names these files, older metadata stays as it was.
    list.write_into(&root)?;
    write_engine_meta(next_root, &meta)
}

/// Whether a failed check of an engine folder against a list says that its files differ
/// from the list (one changed, missing, unlisted or linked), rather than that the folder
/// could not be read.
fn files_differ(error: &AppError) -> bool {
    match error {
        AppError::Validation(_) => true,
        AppError::Io(error) => error.kind() == io::ErrorKind::InvalidData,
        _ => false,
    }
}

/// Mark an engine an earlier version installed, which has no signed list and cannot take
/// one (the feed does not name it, or its files differ from the list), for reinstallation:
/// it is then neither started nor checked against the feed again. One without metadata
/// gets metadata that says so.
pub(crate) fn mark_engine_without_list_for_reinstall(
    next_root: &Path,
    id: &str,
    backend: &str,
    os: &str,
    arch: &str,
) {
    let Ok(root) = engine_install_root(next_root, id) else {
        return;
    };
    if !engine_lacks_file_list(next_root, id) {
        return;
    }
    match fs::symlink_metadata(root.join("meta.json")) {
        Err(error) if error.kind() == io::ErrorKind::NotFound => {
            let meta = EngineMeta {
                id: id.to_owned(),
                backend: backend.to_ascii_lowercase(),
                os: os.into(),
                arch: arch.into(),
                protocol_version: PROTOCOL_VERSION,
                handshake_passed: false,
                verified_install: false,
                version: String::new(),
                files: Vec::new(),
            };
            if let Err(error) = write_engine_meta(next_root, &meta) {
                eprintln!("LocalSR could not mark engine {id} for reinstallation: {error}");
            }
        }
        _ => mark_engine_needs_reinstall(next_root, id),
    }
}

pub(crate) fn engine_executable_path(next_root: &Path, id: &str) -> Option<PathBuf> {
    let engine = engine_install_root(next_root, id).ok()?.join("engine");
    real_engine_directory(&engine).ok()?;
    let executable = engine.join(worker_executable_name());
    plain_engine_metadata(&executable)
        .ok()?
        .is_file()
        .then_some(executable)
}

pub(crate) fn deactivate_active_engine(paths: &crate::paths::AppPaths) -> AppResult<()> {
    match fs::remove_file(paths.next_root.join("active-engine.txt")) {
        Ok(()) => Ok(()),
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => Ok(()),
        Err(error) => Err(error.into()),
    }
}

pub(crate) fn active_engine_id(
    paths: &crate::paths::AppPaths,
    managed_by_store: bool,
    bundled_engine_id: &str,
) -> Option<String> {
    active_engine_id_with(
        paths,
        managed_by_store,
        bundled_engine_id,
        quick_verify_engine_files,
    )
}

/// `active_engine_id` with the check of the engine's files chosen by the caller
/// (`quick_verify_engine_files_for_display` for the window's list).
pub(crate) fn active_engine_id_with(
    paths: &crate::paths::AppPaths,
    managed_by_store: bool,
    bundled_engine_id: &str,
    verify: fn(&Path, &str, &EngineMeta) -> bool,
) -> Option<String> {
    active_engine_entry_with(
        paths,
        managed_by_store,
        bundled_engine_id,
        std::env::consts::OS,
        std::env::consts::ARCH,
        verify,
    )
    .map(|(id, _)| id)
}

pub(crate) fn chosen_backend_for(
    paths: &crate::paths::AppPaths,
    config: &UpdateConfig,
    os: &str,
    arch: &str,
) -> String {
    chosen_backend_for_host(
        paths,
        &HostEngine {
            compiled_id: &config.engine_id,
            backend: &config.backend,
            os,
            arch,
            store: crate::distribution::managed_by_store(),
            cuda_fallback: crate::gpu_notice::engine_recommendation().cuda_fallback(),
        },
    )
}

fn chosen_backend_for_host(paths: &crate::paths::AppPaths, host: &HostEngine) -> String {
    let installed_id = if host.cuda_fallback.is_some() {
        let (ids, _) = worker_candidate_ids(paths, host, host.allows_backend(host.backend));
        installed_engine_candidates(paths, host, ids)
            .into_iter()
            .next()
            .map(|(id, _)| id)
    } else {
        active_engine_entry(paths, host.store, host.compiled_id, host.os, host.arch)
            .map(|(id, _)| id)
    };
    if let Some(meta) = installed_id
        .and_then(|id| read_engine_meta(&paths.next_root, &id))
        .filter(|meta| !meta.backend.is_empty())
    {
        return meta.backend;
    }
    if host.backend == "cuda" {
        if let Some(fallback) = host.cuda_fallback {
            return fallback.to_owned();
        }
    }
    host.backend.to_owned()
}

/// The engine this host runs, given the one it ships and the one an update installed.
/// A host built for an engine id runs the installed engine of that id (`installed`
/// already honours the id) and falls back to the one it ships. A host without an id,
/// a development or preview build, runs the engine it ships: the installed one belongs
/// to whatever release last updated this computer and can be older than the host.
pub fn choose_engine(
    compiled_engine_id: &str,
    bundled: Option<PathBuf>,
    installed: Option<PathBuf>,
) -> Option<PathBuf> {
    if compiled_engine_id.is_empty() {
        bundled.or(installed)
    } else {
        installed.or(bundled)
    }
}

/// Choose from already validated installed engines, excluding failures in this session.
fn choose_installed_engine(
    installed: &[(String, PathBuf)],
    active: Option<&str>,
    compiled_id: &str,
    failed: &HashSet<String>,
) -> Option<(String, PathBuf)> {
    [active, (!compiled_id.is_empty()).then_some(compiled_id)]
        .into_iter()
        .flatten()
        .filter(|id| !failed.contains(*id))
        .find_map(|id| {
            installed
                .iter()
                .find(|(candidate, _)| candidate == id)
                .cloned()
        })
}

fn configured_engine_ids(
    paths: &crate::paths::AppPaths,
    host: &HostEngine,
) -> (Vec<String>, Option<String>) {
    if host.store {
        return (Vec::new(), None);
    }
    let active = fs::read_to_string(paths.next_root.join("active-engine.txt"))
        .ok()
        .map(|raw| raw.trim().to_owned());
    let ids = [
        active.as_deref(),
        (active.as_deref() != Some(host.compiled_id)).then_some(host.compiled_id),
    ]
    .into_iter()
    .flatten()
    .filter(|id| safe_id(id))
    .map(str::to_owned)
    .collect();
    (ids, active)
}

fn engine_id_allows_start(paths: &crate::paths::AppPaths, host: &HostEngine, id: &str) -> bool {
    if host.cuda_fallback.is_none() {
        return true;
    }
    if let Some(meta) = read_engine_meta(&paths.next_root, id) {
        return host.allows_backend(&meta.backend);
    }
    if id == host.compiled_id {
        return host.allows_backend(host.backend);
    }
    !id.contains("-cuda-")
}

fn worker_candidate_ids(
    paths: &crate::paths::AppPaths,
    host: &HostEngine,
    bundled_available: bool,
) -> (Vec<String>, Option<String>) {
    let (mut ids, active) = configured_engine_ids(paths, host);
    let Some(fallback) = host.cuda_fallback.filter(|_| {
        !host.store
            && (host.backend == "cuda"
                || active
                    .as_deref()
                    .is_some_and(|id| !engine_id_allows_start(paths, host, id)))
    }) else {
        return (ids, active);
    };

    // A compatible engine beside the app can take over. On Windows, a verified
    // DirectML download can also take over from a blocked CUDA selection.
    if fallback == "directml" && host.backend == "cpu" {
        ids.retain(|id| id != host.compiled_id || active.as_deref() == Some(id));
    }
    let mut alternatives: Vec<_> = fs::read_dir(paths.next_root.join("engines"))
        .into_iter()
        .flatten()
        .filter_map(Result::ok)
        .filter_map(|entry| entry.file_name().into_string().ok())
        .filter(|id| !ids.contains(id))
        .filter_map(|id| {
            let meta = read_engine_meta(&paths.next_root, &id)?;
            let rank = if meta.backend == fallback {
                0
            } else if meta.backend == "cpu" && !(bundled_available && host.backend == fallback) {
                1
            } else {
                return None;
            };
            Some((rank, id))
        })
        .collect();
    alternatives.sort_unstable();
    ids.extend(alternatives.into_iter().map(|(_, id)| id));
    (ids, active)
}

fn installed_engine_candidates(
    paths: &crate::paths::AppPaths,
    host: &HostEngine,
    ids: Vec<String>,
) -> Vec<(String, PathBuf)> {
    installed_engine_candidates_with(paths, host, ids, quick_verify_engine_files)
}

fn installed_engine_candidates_with(
    paths: &crate::paths::AppPaths,
    host: &HostEngine,
    ids: Vec<String>,
    verify: fn(&Path, &str, &EngineMeta) -> bool,
) -> Vec<(String, PathBuf)> {
    ids.into_iter()
        .filter_map(|id| {
            let executable = engine_executable_path(&paths.next_root, &id)?;
            let valid = read_engine_meta(&paths.next_root, &id).is_some_and(|meta| {
                host.allows_backend(&meta.backend)
                    && engine_meta_valid_for_host(&meta, host.os, host.arch)
                    && meta.id == id
                    && engine_update_matches_host(&paths.next_root.join("engines").join(&id))
                    && verify(&paths.next_root, &id, &meta)
            });
            valid.then_some((id, executable))
        })
        .collect()
}

/// Select a worker from validated installed engines and the bundled executable.
fn choose_worker_executable(
    installed: &[(String, PathBuf)],
    active: Option<&str>,
    compiled_id: &str,
    failed: &HashSet<String>,
    bundled: Option<PathBuf>,
) -> Option<(PathBuf, Option<String>)> {
    let selected = choose_installed_engine(installed, active, compiled_id, failed);
    let selected_path = selected.as_ref().map(|(_, path)| path.clone());
    let path = choose_engine(compiled_id, bundled.clone(), selected_path)?;
    let id = selected
        .filter(|(_, candidate)| *candidate == path && bundled.as_ref() != Some(&path))
        .map(|(id, _)| id);
    Some((path, id))
}

fn choose_worker_for_host(
    installed: &[(String, PathBuf)],
    active: Option<&str>,
    host: &HostEngine,
    failed: &HashSet<String>,
    bundled: Option<PathBuf>,
) -> Option<(PathBuf, Option<String>)> {
    if host.cuda_fallback.is_some() {
        installed
            .iter()
            .find(|(id, _)| !failed.contains(id))
            .map(|(id, path)| (path.clone(), Some(id.clone())))
            .or_else(|| bundled.map(|path| (path, None)))
    } else {
        choose_worker_executable(installed, active, host.compiled_id, failed, bundled)
    }
}

fn active_engine_entry(
    paths: &crate::paths::AppPaths,
    managed_by_store: bool,
    bundled_engine_id: &str,
    os: &str,
    arch: &str,
) -> Option<(String, PathBuf)> {
    active_engine_entry_with(
        paths,
        managed_by_store,
        bundled_engine_id,
        os,
        arch,
        quick_verify_engine_files,
    )
}

fn active_engine_entry_with(
    paths: &crate::paths::AppPaths,
    managed_by_store: bool,
    bundled_engine_id: &str,
    os: &str,
    arch: &str,
    verify: fn(&Path, &str, &EngineMeta) -> bool,
) -> Option<(String, PathBuf)> {
    let host = HostEngine {
        compiled_id: bundled_engine_id,
        backend: "",
        os,
        arch,
        store: managed_by_store,
        cuda_fallback: None,
    };
    let (ids, active) = configured_engine_ids(paths, &host);
    let installed = installed_engine_candidates_with(paths, &host, ids, verify);
    choose_installed_engine(
        &installed,
        active.as_deref(),
        bundled_engine_id,
        &HashSet::new(),
    )
}

/// The engine id and backend this host was built for (`release_targets.py --update-env`);
/// both empty in a development build.
fn compiled_engine() -> (&'static str, &'static str) {
    (
        option_env!("LOCALSR_ENGINE_ID").unwrap_or(""),
        option_env!("LOCALSR_UPDATE_BACKEND").unwrap_or(""),
    )
}

fn compiled_host() -> HostEngine<'static> {
    let (compiled_id, backend) = compiled_engine();
    HostEngine {
        compiled_id,
        backend,
        os: std::env::consts::OS,
        arch: std::env::consts::ARCH,
        store: crate::distribution::managed_by_store(),
        cuda_fallback: crate::gpu_notice::engine_recommendation().cuda_fallback(),
    }
}

#[cfg(test)]
pub(crate) fn worker_engine_choice(
    paths: &crate::paths::AppPaths,
    bundled: Option<PathBuf>,
    failed: &HashSet<String>,
) -> Option<(PathBuf, Option<String>)> {
    worker_engine_choice_for(paths, bundled, failed, &compiled_host())
}

/// Whether the engine beside the app must name the engine it is (`--install-engine` writes
/// `engine_payload::BUNDLED_ENGINE_ID_FILE`) before a host built for `compiled_id` runs it.
/// Every package carries its engine and an update replaces it, except the Windows CUDA
/// installer (`external_engine` in ci/tauri-targets.json): it installs its engine from
/// separate parts, and an update the updater manages keeps the folder as an earlier version
/// left it (packaging/windows/engine-payload.nsh). A development build (no id) runs what it
/// ships.
/// A Microsoft Store package (`store`) carries its engine and the Store replaces the package
/// whole (scripts/prepare_windows_msix.py), so it never needs the name.
pub(crate) fn bundled_engine_needs_name(
    compiled_id: &str,
    backend: &str,
    os: &str,
    store: bool,
) -> bool {
    !store && !compiled_id.is_empty() && os == "windows" && backend == "cuda"
}

/// Whether `executable`, the engine beside the app, is the engine this host was built for.
/// On Windows CUDA only an engine this version's installer named with the host's id is: an
/// unnamed one was left by an earlier installer, one with another id by another version.
pub(crate) fn bundled_engine_is_hosts(executable: &Path, host: &HostEngine) -> bool {
    !bundled_engine_needs_name(host.compiled_id, host.backend, host.os, host.store)
        || executable
            .parent()
            .and_then(crate::engine_payload::bundled_engine_id)
            .is_some_and(|id| id == host.compiled_id)
}

/// The engine beside the app if this host may run it (`bundled_engine_is_hosts`). Every
/// start, the fallback after an installed engine failed, and the window use this.
pub(crate) fn trusted_bundled_engine(executable: Option<PathBuf>) -> Option<PathBuf> {
    let (compiled_id, backend) = compiled_engine();
    let host = HostEngine {
        compiled_id,
        backend,
        os: std::env::consts::OS,
        arch: std::env::consts::ARCH,
        store: crate::distribution::managed_by_store(),
        cuda_fallback: None,
    };
    executable.filter(|path| bundled_engine_is_hosts(path, &host))
}

/// Whether the active engine or the one this host was built for waits for its signed file
/// list (`engine_awaits_file_list`).
fn start_waits_for_file_list(paths: &crate::paths::AppPaths, host: &HostEngine) -> bool {
    let (ids, _) = configured_engine_ids(paths, host);
    ids.iter().any(|id| {
        engine_id_allows_start(paths, host, id)
            && engine_awaits_file_list(&paths.next_root, id, host.compiled_id, host.os, host.arch)
    })
}

/// The build and computer an engine is chosen for.
pub(crate) struct HostEngine<'a> {
    pub compiled_id: &'a str,
    pub backend: &'a str,
    pub os: &'a str,
    pub arch: &'a str,
    /// A Microsoft Store package: its engine comes with the package, never named.
    pub store: bool,
    pub cuda_fallback: Option<&'a str>,
}

impl HostEngine<'_> {
    fn allows_backend(&self, backend: &str) -> bool {
        backend != "cuda" || self.cuda_fallback.is_none()
    }

    fn compatible_bundle(&self, bundled: Option<PathBuf>) -> Option<PathBuf> {
        bundled
            .filter(|path| self.allows_backend(self.backend) && bundled_engine_is_hosts(path, self))
    }
}

pub(crate) fn compatible_bundled_engine(bundled: Option<PathBuf>) -> Option<PathBuf> {
    compiled_host().compatible_bundle(bundled)
}

#[cfg(test)]
pub(crate) fn worker_engine_choice_for(
    paths: &crate::paths::AppPaths,
    bundled: Option<PathBuf>,
    failed: &HashSet<String>,
    host: &HostEngine,
) -> Option<(PathBuf, Option<String>)> {
    worker_engine_choice_with(paths, bundled, failed, host, quick_verify_engine_files)
}

/// `worker_engine_choice_for` for the window's snapshot, with the checks of an unchanged install
/// reused (`quick_verify_engine_files_for_display`).
pub(crate) fn worker_engine_choice_for_display(
    paths: &crate::paths::AppPaths,
    bundled: Option<PathBuf>,
    failed: &HashSet<String>,
    host: &HostEngine,
) -> Option<(PathBuf, Option<String>)> {
    worker_engine_choice_with(
        paths,
        bundled,
        failed,
        host,
        quick_verify_engine_files_for_display,
    )
}

fn worker_engine_choice_with(
    paths: &crate::paths::AppPaths,
    bundled: Option<PathBuf>,
    failed: &HashSet<String>,
    host: &HostEngine,
    verify: fn(&Path, &str, &EngineMeta) -> bool,
) -> Option<(PathBuf, Option<String>)> {
    let bundled = host.compatible_bundle(bundled);
    let (ids, active) = worker_candidate_ids(paths, host, bundled.is_some());
    let installed = installed_engine_candidates_with(paths, host, ids, verify);
    choose_worker_for_host(&installed, active.as_deref(), host, failed, bundled)
}

/// What a worker start found: the engine to run (none at all), whether an installed engine
/// failed its check on the way, and whether nothing runs while an installed engine waits
/// for its signed file list.
#[derive(Debug, PartialEq, Eq)]
pub(crate) struct EngineStart {
    pub choice: Option<(PathBuf, Option<String>)>,
    pub verification_failed: bool,
    pub awaiting_file_list: bool,
}

#[cfg(test)]
pub(crate) fn verified_worker_engine_choice(
    paths: &crate::paths::AppPaths,
    bundled: Option<PathBuf>,
    failed: &mut HashSet<String>,
) -> (Option<(PathBuf, Option<String>)>, bool) {
    let start = verified_worker_engine_start(paths, bundled, failed);
    (start.choice, start.verification_failed)
}

pub(crate) fn verified_worker_engine_start(
    paths: &crate::paths::AppPaths,
    bundled: Option<PathBuf>,
    failed: &mut HashSet<String>,
) -> EngineStart {
    verified_worker_engine_start_for(paths, bundled, failed, &compiled_host())
}

pub(crate) fn verified_worker_engine_start_for(
    paths: &crate::paths::AppPaths,
    bundled: Option<PathBuf>,
    failed: &mut HashSet<String>,
    host: &HostEngine,
) -> EngineStart {
    let bundled = host.compatible_bundle(bundled);
    let (ids, active) = worker_candidate_ids(paths, host, bundled.is_some());
    let (installed, failed_id) =
        start_engine_candidates(paths, failed, host, ids, active.as_deref());
    let choice = choose_worker_for_host(&installed, active.as_deref(), host, failed, bundled);
    EngineStart {
        awaiting_file_list: choice.is_none() && start_waits_for_file_list(paths, host),
        choice,
        verification_failed: failed_id.is_some(),
    }
}

#[cfg(test)]
pub(crate) fn verify_active_engine_at_start(
    paths: &crate::paths::AppPaths,
    failed: &mut HashSet<String>,
) -> Option<String> {
    verify_active_engine_at_start_for(paths, failed, std::env::consts::OS, std::env::consts::ARCH)
}

#[cfg(test)]
pub(crate) fn verify_active_engine_at_start_for(
    paths: &crate::paths::AppPaths,
    failed: &mut HashSet<String>,
    os: &str,
    arch: &str,
) -> Option<String> {
    let host = HostEngine {
        compiled_id: option_env!("LOCALSR_ENGINE_ID").unwrap_or(""),
        backend: "",
        os,
        arch,
        store: crate::distribution::managed_by_store(),
        cuda_fallback: None,
    };
    let (ids, active) = configured_engine_ids(paths, &host);
    start_engine_candidates(paths, failed, &host, ids, active.as_deref()).1
}

/// Check sizes and code hashes before returning any installed worker for launch.
/// Failed copies are deactivated and skipped for the rest of the session.
fn start_engine_candidates(
    paths: &crate::paths::AppPaths,
    failed: &mut HashSet<String>,
    host: &HostEngine,
    ids: Vec<String>,
    active: Option<&str>,
) -> (Vec<(String, PathBuf)>, Option<String>) {
    let (os, arch) = (host.os, host.arch);
    let mut installed = Vec::new();
    let mut failed_id = None;
    for id in ids {
        let id = id.as_str();
        if failed.contains(id) || !engine_id_allows_start(paths, host, id) {
            continue;
        }
        let next_root = &paths.next_root;
        // A recovery error concerns leftovers or the backup; the hash check
        // below decides whether the installed copy itself is good.
        let recovered = crate::engine_manager::recover_engine_copy_for(next_root, id, os, arch)
            .unwrap_or_else(|error| {
                eprintln!("LocalSR could not finish recovering engine {id}: {error}");
                false
            });
        let host_meta = || {
            read_engine_meta(next_root, id).filter(|meta| {
                meta.id == id
                    && host.allows_backend(&meta.backend)
                    && engine_meta_valid_for_host(meta, os, arch)
            })
        };
        let Some(meta) = host_meta() else {
            continue;
        };
        // Installed by an earlier version: kept as it is until its signed list is fetched.
        if engine_lacks_file_list(next_root, id) {
            continue;
        }
        let root = next_root.join("engines").join(id);
        let verified = engine_update_matches_host(&root)
            && (recovered || check_engine_files(next_root, id, &meta, true));
        if verified
            || (restore_verified_engine_backup_for(next_root, id, os, arch).unwrap_or(false)
                && host_meta().is_some())
        {
            if let Some(path) = engine_executable_path(next_root, id) {
                installed.push((id.to_owned(), path));
                break;
            }
        }
        mark_engine_needs_reinstall(&paths.next_root, id);
        if active == Some(id) {
            let _ = deactivate_active_engine(paths);
        }
        failed.insert(id.to_owned());
        if failed_id.is_none() {
            failed_id = Some(id.to_owned());
        }
    }
    (installed, failed_id)
}

/// The engine an in-app update or engine manager installed, if valid for this host.
///
/// An installed engine with verified host metadata (same OS/arch and passed handshake)
/// is used even when its id differs from `bundled_engine_id`. Without metadata, a host
/// with a compiled engine id selects only the matching installed engine.
#[cfg(test)]
pub(crate) fn active_engine_for_distribution(
    paths: &crate::paths::AppPaths,
    managed_by_store: bool,
    bundled_engine_id: &str,
) -> Option<PathBuf> {
    active_engine_entry(
        paths,
        managed_by_store,
        bundled_engine_id,
        std::env::consts::OS,
        std::env::consts::ARCH,
    )
    .map(|(_, path)| path)
}

#[cfg(test)]
pub(crate) fn active_engine_for_host(
    paths: &crate::paths::AppPaths,
    managed_by_store: bool,
    bundled_engine_id: &str,
    os: &str,
    arch: &str,
) -> Option<PathBuf> {
    active_engine_entry(paths, managed_by_store, bundled_engine_id, os, arch).map(|(_, path)| path)
}
#[tauri::command]
pub async fn install_update(state: State<'_, Arc<AppState>>, app: AppHandle) -> AppResult<()> {
    crate::distribution::require_direct_updates()?;
    require_self_update(&UpdateConfig::load(), state.paths.is_portable_copy())?;
    if state.engines.busy.load(Ordering::SeqCst) {
        return Err(invalid("An engine installation is already running"));
    }
    let state = state.inner().clone();
    tauri::async_runtime::spawn_blocking(move || {
        // A second request while one runs must not rewrite the first one's status.
        let _busy = acquire(&state.updates.busy)?;
        let result = install_checked(&state, &app);
        if let Err(error) = &result {
            let mut status = lock(&state.updates.status)?.clone();
            status.stage = if lock(&state.updates.staged)?.is_some() {
                "downloaded"
            } else {
                "error"
            }
            .into();
            status.message = error.to_string();
            publish(&state, &app, &mut status);
        }
        result
    })
    .await
    .map_err(|e| invalid(e.to_string()))?
}

pub(crate) struct ResolvedUpdateEngine {
    pub backend: String,
    pub engine_id: String,
    pub engine: Option<EngineUpdate>,
    pub unpacked_size: u64,
}

pub(crate) fn resolve_update_engine_for_backend(
    raw_json: &serde_json::Value,
    config: &UpdateConfig,
    base_contract: &ReleaseContract,
    channel: &str,
    version: &str,
    installed_version: &str,
    paths: &crate::paths::AppPaths,
) -> AppResult<ResolvedUpdateEngine> {
    resolve_update_engine_for_backend_on(
        raw_json,
        config,
        base_contract,
        channel,
        version,
        installed_version,
        paths,
        std::env::consts::OS,
        std::env::consts::ARCH,
    )
}

#[allow(clippy::too_many_arguments)]
pub(crate) fn resolve_update_engine_for_backend_on(
    raw_json: &serde_json::Value,
    config: &UpdateConfig,
    base_contract: &ReleaseContract,
    channel: &str,
    version: &str,
    installed_version: &str,
    paths: &crate::paths::AppPaths,
    os: &str,
    arch: &str,
) -> AppResult<ResolvedUpdateEngine> {
    let chosen = chosen_backend_for(paths, config, os, arch);
    if chosen.is_empty() || chosen == config.backend {
        return Ok(ResolvedUpdateEngine {
            backend: config.backend.clone(),
            engine_id: base_contract.engine_id.clone(),
            engine: base_contract.engine.clone(),
            unpacked_size: base_contract.unpacked_size,
        });
    }
    let target = platform_key(os, arch, &chosen, &config.kind);
    let chosen_value = &raw_json["platforms"][&target]["localsr"];
    if chosen_value.is_null() {
        return Err(invalid(format!(
            "This release does not include the {chosen} engine for this platform"
        )));
    }
    let chosen_contract: ReleaseContract = serde_json::from_value(chosen_value.clone())?;
    validate_contract_for_backend(config, &chosen, channel, version, &chosen_contract, false)?;
    verify_statement_for_entry(
        config,
        &target,
        &chosen,
        channel,
        version,
        installed_version,
        &chosen_contract,
        true,
    )?;
    if engine_needs_package_for_host(
        &paths.next_root,
        config,
        &chosen_contract.engine_id,
        &chosen,
        os,
        arch,
    ) && chosen_contract.engine.is_none()
    {
        return Err(invalid(format!(
            "The {chosen} release entry supplies no compatible engine package"
        )));
    }
    Ok(ResolvedUpdateEngine {
        backend: chosen,
        engine_id: chosen_contract.engine_id,
        engine: chosen_contract.engine,
        unpacked_size: base_contract
            .unpacked_size
            .max(chosen_contract.unpacked_size),
    })
}

/// Whether the update must bring the engine package. A different engine id always does.
/// The same id does not, unless an earlier update delivered this engine as a versioned
/// engine (`active-engine.txt` names it) and that engine is gone: the bundle may then
/// still hold the older engine, which the handshake cannot tell apart.
#[cfg(test)]
fn engine_needs_package(next_root: &Path, config: &UpdateConfig, engine_id: &str) -> bool {
    engine_needs_package_for(next_root, config, engine_id, &config.backend)
}

fn engine_needs_package_for(
    next_root: &Path,
    config: &UpdateConfig,
    engine_id: &str,
    engine_backend: &str,
) -> bool {
    engine_needs_package_for_host(
        next_root,
        config,
        engine_id,
        engine_backend,
        std::env::consts::OS,
        std::env::consts::ARCH,
    )
}

fn engine_needs_package_for_host(
    next_root: &Path,
    config: &UpdateConfig,
    engine_id: &str,
    engine_backend: &str,
    os: &str,
    arch: &str,
) -> bool {
    let installed_ok = |id: &str| {
        engine_executable_path(next_root, id).is_some()
            && read_engine_meta(next_root, id).is_some_and(|meta| {
                meta.id == id
                    && engine_meta_valid_for_host(&meta, os, arch)
                    && quick_verify_engine_files(next_root, id, &meta)
            })
    };
    if !engine_backend.is_empty() && engine_backend != config.backend {
        return !installed_ok(engine_id);
    }
    if engine_id != config.engine_id {
        return true;
    }
    let delivered = fs::read_to_string(next_root.join("active-engine.txt"))
        .is_ok_and(|active| active.trim() == engine_id);
    delivered && !installed_ok(engine_id)
}

#[cfg(test)]
fn prepare_update_engine(
    config: &UpdateConfig,
    contract: &ReleaseContract,
    directory: &Path,
    next_root: &Path,
    installed_worker: impl FnOnce() -> AppResult<PathBuf>,
) -> AppResult<PathBuf> {
    prepare_update_engine_for(
        config,
        &contract.engine_id,
        &contract.backend,
        contract.engine.as_ref(),
        directory,
        next_root,
        installed_worker,
        |_| Ok(()),
        |_| None,
        None,
        || Ok(()),
    )
    .map(|(executable, _)| executable)
}

const ENGINE_PENDING_START: &str = ".pending-start.json";

#[derive(Serialize, Deserialize)]
struct PendingEngineStart {
    token: String,
    app_version: Option<String>,
}

fn pending_engine_start(root: &Path) -> Option<PendingEngineStart> {
    let marker = root.join(ENGINE_PENDING_START);
    if !plain_engine_metadata(&marker).ok()?.is_file() {
        return None;
    }
    serde_json::from_slice(&fs::read(marker).ok()?).ok()
}

pub(crate) fn engine_update_matches_host(root: &Path) -> bool {
    pending_engine_start(root)
        .and_then(|pending| pending.app_version)
        .is_none_or(|version| version == env!("CARGO_PKG_VERSION"))
}

pub(crate) fn engine_backup_path(root: &Path, id: &str) -> PathBuf {
    root.join(format!(".previous-{id}"))
}

pub(crate) fn rename_engine_directory(from: &Path, to: &Path) -> AppResult<()> {
    let parent = from.parent().expect("engine directory has a parent");
    debug_assert_eq!(to.parent(), Some(parent));
    real_engine_directory(parent)?;
    real_engine_directory(from)?;
    if engine_directory_exists(to)? {
        return Err(invalid("The engine destination already exists"));
    }
    #[cfg(not(windows))]
    fs::rename(from, to)?;
    #[cfg(windows)]
    {
        use std::os::windows::ffi::OsStrExt;

        #[link(name = "kernel32")]
        unsafe extern "system" {
            fn MoveFileExW(from: *const u16, to: *const u16, flags: u32) -> i32;
        }

        const MOVEFILE_WRITE_THROUGH: u32 = 0x8;
        let absolute = fs::canonicalize(parent)?;
        let wide = |path: &Path| {
            absolute
                .join(path.file_name().expect("engine directory has a name"))
                .as_os_str()
                .encode_wide()
                .chain(Some(0))
                .collect::<Vec<_>>()
        };
        let from = wide(from);
        let to = wide(to);
        // Antivirus or the indexer can hold a file open for a moment.
        const ERROR_ACCESS_DENIED: i32 = 5;
        const ERROR_SHARING_VIOLATION: i32 = 32;
        const ERROR_LOCK_VIOLATION: i32 = 33;
        let mut attempt = 1;
        loop {
            // Both paths are null-terminated, remain live for the call and are on
            // the same volume. Write-through makes the rename durable on Windows.
            if unsafe { MoveFileExW(from.as_ptr(), to.as_ptr(), MOVEFILE_WRITE_THROUGH) } != 0 {
                break;
            }
            let error = std::io::Error::last_os_error();
            let transient = matches!(
                error.raw_os_error(),
                Some(ERROR_ACCESS_DENIED | ERROR_SHARING_VIOLATION | ERROR_LOCK_VIOLATION)
            );
            if !transient || attempt == 5 {
                return Err(error.into());
            }
            attempt += 1;
            std::thread::sleep(std::time::Duration::from_millis(500));
        }
    }
    update_storage::sync_dir(parent)
}

fn engine_backup_verifies(backup: &Path, id: &str, os: &str, arch: &str) -> bool {
    read_engine_meta_in(backup).is_some_and(|meta| {
        meta.id == id
            && engine_meta_valid_for_host(&meta, os, arch)
            && engine_update_matches_host(backup)
            && signed_engine_files(backup, id, os, arch).is_some_and(|files| {
                verify_engine_directory(&backup.join("engine"), &files, EngineCheck::Full).is_ok()
            })
    })
}

pub(crate) fn restore_verified_engine_backup(next_root: &Path, id: &str) -> AppResult<bool> {
    restore_verified_engine_backup_for(next_root, id, std::env::consts::OS, std::env::consts::ARCH)
}

pub(crate) fn restore_verified_engine_backup_for(
    next_root: &Path,
    id: &str,
    os: &str,
    arch: &str,
) -> AppResult<bool> {
    if !safe_id(id) {
        return Err(invalid("Invalid engine identity"));
    }
    let engines = next_root.join("engines");
    if !engine_directory_exists(&engines)? {
        return Ok(false);
    }
    let backup = engine_backup_path(&engines, id);
    if !engine_backup_verifies(&backup, id, os, arch) {
        return Ok(false);
    }
    EngineSwap {
        target: engines.join(id),
        backup,
        token: None,
        replaced: true,
    }
    .rollback()?;
    Ok(true)
}

pub(crate) fn pending_engine_token(next_root: &Path, id: &str) -> Option<String> {
    let root = engine_install_root(next_root, id).ok()?;
    pending_engine_start(&root).map(|pending| pending.token)
}

/// Accept the installation whose worker just completed its handshake. Returns the
/// retired backup, which the caller deletes outside the `engine_files` lock; a
/// crash before that finishes leaves it to the sweep at the next start.
pub(crate) fn confirm_engine_start(
    next_root: &Path,
    id: &str,
    token: &str,
) -> AppResult<Option<PathBuf>> {
    let engines = next_root.join("engines");
    let root = engine_install_root(next_root, id)?;
    // The worker that just became ready may belong to an earlier installation.
    if !pending_engine_start(&root).is_some_and(|pending| pending.token == token) {
        return Ok(None);
    }
    // Removing the marker is the commit point. Until then the backup stays where
    // recovery and rollback find it; a leftover backup after a crash here is
    // replaced at the next install.
    fs::remove_file(root.join(ENGINE_PENDING_START))?;
    update_storage::sync_dir(&root)?;
    let backup = engine_backup_path(&engines, id);
    if !engine_directory_exists(&backup)? {
        return Ok(None);
    }
    // Remove the backup from recovery before deleting any of its files.
    let retired = engines.join(format!(".retired-{}", uuid::Uuid::new_v4()));
    rename_engine_directory(&backup, &retired)?;
    Ok(Some(retired))
}

pub(crate) struct StagedEngine {
    staging: PathBuf,
    target: PathBuf,
    pub files: Vec<crate::engine_payload::InstalledEngineFile>,
    /// Published with the engine; every later check reads it.
    pub list: crate::engine_files::EngineFileList,
}

pub(crate) fn remove_engine_tree_if_real(path: &Path) {
    if path
        .parent()
        .is_some_and(|parent| real_engine_directory(parent).is_ok())
        && check_engine_tree_is_real(path).is_ok()
    {
        let _ = fs::remove_dir_all(path);
    }
}

impl Drop for StagedEngine {
    fn drop(&mut self) {
        remove_engine_tree_if_real(&self.staging);
    }
}

pub(crate) struct EngineSwap {
    target: PathBuf,
    backup: PathBuf,
    token: Option<String>,
    /// The swap replaced an earlier copy, so a rollback needs its backup.
    replaced: bool,
}

impl EngineSwap {
    fn executable(&self) -> PathBuf {
        self.target.join("engine").join(worker_executable_name())
    }

    pub(crate) fn rollback(&self) -> AppResult<()> {
        real_engine_directory(self.target.parent().expect("engine has a parent"))?;
        let has_backup = engine_directory_exists(&self.backup)?;
        let retired = self
            .target
            .with_file_name(format!(".retired-{}", uuid::Uuid::new_v4()));
        if engine_directory_exists(&self.target)? {
            if self.token.as_ref().is_some_and(|token| {
                !pending_engine_start(&self.target).is_some_and(|pending| &pending.token == token)
            }) {
                // Recovery or a later install has already moved this copy out.
                return Ok(());
            }
            if self.replaced && !has_backup {
                // Without its backup, the installed copy is the only one left.
                return Err(invalid(
                    "The previous engine copy is missing; the installed one was kept",
                ));
            }
            rename_engine_directory(&self.target, &retired)?;
        }
        if has_backup {
            rename_engine_directory(&self.backup, &self.target)?;
        }
        remove_engine_tree_if_real(&retired);
        Ok(())
    }
}

impl StagedEngine {
    /// Publish the payload and its metadata together. Until the worker completes a
    /// handshake, the previous installation remains available for recovery.
    pub(crate) fn publish(
        self,
        meta: Option<&EngineMeta>,
        app_version: Option<&str>,
    ) -> AppResult<EngineSwap> {
        let parent = self.target.parent().expect("engine has a parent");
        let id = self
            .target
            .file_name()
            .and_then(|name| name.to_str())
            .expect("engine has a valid id");
        let pending = meta.map(|_| PendingEngineStart {
            token: uuid::Uuid::new_v4().to_string(),
            app_version: app_version.map(str::to_owned),
        });
        real_engine_directory(parent)?;
        real_engine_directory(&self.staging)?;
        let target_exists = engine_directory_exists(&self.target)?;
        let swap = EngineSwap {
            target: self.target.clone(),
            backup: engine_backup_path(parent, id),
            token: pending.as_ref().map(|pending| pending.token.clone()),
            replaced: target_exists,
        };
        let backup_exists = engine_directory_exists(&swap.backup)?;
        if target_exists {
            match plain_engine_metadata(&swap.target.join("meta.json")) {
                Ok(stat) if stat.is_file() => {}
                Err(error) if error.kind() == io::ErrorKind::NotFound => {}
                _ => return Err(invalid("The installed engine metadata is invalid")),
            }
        }
        self.list.write_into(&self.staging)?;
        if let Some(meta) = meta {
            update_storage::write_atomic(
                &self.staging.join("meta.json"),
                &serde_json::to_vec_pretty(meta)?,
            )?;
        }
        if let Some(pending) = pending {
            update_storage::write_atomic(
                &self.staging.join(ENGINE_PENDING_START),
                &serde_json::to_vec(&pending)?,
            )?;
        }
        update_storage::sync_dir(&self.staging)?;
        update_storage::sync_dir(parent)?;
        let mut retired = None;
        if target_exists {
            // A second reinstall before the first has started keeps the last
            // working copy in the backup. A confirmed target, or a backup that
            // no longer verifies, makes the current copy the fallback instead.
            let keep_backup = backup_exists
                && pending_engine_start(&swap.target).is_some()
                && engine_backup_verifies(
                    &swap.backup,
                    id,
                    std::env::consts::OS,
                    std::env::consts::ARCH,
                );
            if keep_backup {
                let path = parent.join(format!(".retired-{}", uuid::Uuid::new_v4()));
                if let Err(error) = rename_engine_directory(&swap.target, &path) {
                    if engine_directory_exists(&path).unwrap_or(false) {
                        let _ = rename_engine_directory(&path, &swap.target);
                    }
                    return Err(error);
                }
                retired = Some(path);
            } else {
                if backup_exists {
                    let path = parent.join(format!(".retired-{}", uuid::Uuid::new_v4()));
                    rename_engine_directory(&swap.backup, &path)?;
                    retired = Some(path);
                }
                if let Err(error) = rename_engine_directory(&swap.target, &swap.backup) {
                    if engine_directory_exists(&swap.backup).unwrap_or(false) {
                        let _ = rename_engine_directory(&swap.backup, &swap.target);
                    }
                    if let Some(path) = &retired {
                        let _ = rename_engine_directory(path, &swap.backup);
                    }
                    return Err(error);
                }
            }
        }
        if let Err(error) = rename_engine_directory(&self.staging, &swap.target) {
            let _ = swap.rollback();
            return Err(error);
        }
        if let Some(retired) = retired {
            remove_engine_tree_if_real(&retired);
        }
        Ok(swap)
    }
}

/// What unpacking an engine package yields: its files and its signed list, which name
/// the same files.
pub(crate) type UnpackedEngine = (
    Vec<crate::engine_payload::InstalledEngineFile>,
    crate::engine_files::EngineFileList,
);

pub(crate) fn stage_engine_with(
    next_root: &Path,
    engine_id: &str,
    unpack: impl FnOnce(&Path) -> AppResult<UnpackedEngine>,
    handshake: impl FnOnce(&Path) -> AppResult<()>,
) -> AppResult<StagedEngine> {
    if !safe_id(engine_id) {
        return Err(invalid("Invalid engine identity"));
    }
    // Callers finish an interrupted install of this id under `engine_files` first.
    let root = next_root.join("engines");
    if !engine_directory_exists(&root)? {
        fs::create_dir(&root)?;
    }
    real_engine_directory(&root)?;
    let target = root.join(engine_id);
    if engine_directory_exists(&target)? {
        check_engine_tree_is_real(&target)?;
    }
    update_storage::sync_dir(next_root)?;
    let staging = root.join(format!(".import-{}", uuid::Uuid::new_v4()));
    let result = (|| -> AppResult<UnpackedEngine> {
        fs::create_dir(&staging)?;
        let engine = staging.join("engine");
        let (files, list) = unpack(&engine)?;
        if list.engine_id != engine_id {
            return Err(invalid("The engine file list names another engine"));
        }
        require_listed_files(&files, &list)?;
        verify_engine_directory(&engine, &list.files, EngineCheck::Code)?;
        let executable = engine.join(worker_executable_name());
        handshake(&executable)?;
        Ok((files, list))
    })();
    match result {
        Ok((files, list)) => Ok(StagedEngine {
            staging,
            target,
            files,
            list,
        }),
        Err(error) => {
            remove_engine_tree_if_real(&staging);
            Err(error)
        }
    }
}

#[allow(clippy::too_many_arguments)]
pub(crate) fn stage_verified_engine(
    next_root: &Path,
    engine_id: &str,
    directory: &Path,
    engine: &EngineUpdate,
    public_key: &str,
    os: &str,
    arch: &str,
    handshake: impl FnOnce(&Path) -> AppResult<()>,
) -> AppResult<StagedEngine> {
    stage_engine_with(
        next_root,
        engine_id,
        |staged| install_engine_package_for(directory, engine, public_key, staged, os, arch),
        handshake,
    )
}

#[cfg(test)]
pub(crate) fn install_verified_engine(
    next_root: &Path,
    engine_id: &str,
    directory: &Path,
    engine: &EngineUpdate,
    public_key: &str,
    handshake: impl FnOnce(&Path) -> AppResult<()>,
) -> AppResult<PathBuf> {
    stage_verified_engine(
        next_root,
        engine_id,
        directory,
        engine,
        public_key,
        std::env::consts::OS,
        std::env::consts::ARCH,
        handshake,
    )?
    .publish(None, None)
    .map(|swap| swap.executable())
}

fn stop_running_engine_for_publish(
    state: &AppState,
    engine_id: &str,
    stopped: &mut bool,
) -> AppResult<()> {
    if !*stopped && worker::last_run_engine_id(state).as_deref() == Some(engine_id) {
        *stopped = true;
        worker::stop_for_engine_switch(state)?;
    }
    Ok(())
}

#[allow(clippy::too_many_arguments)]
fn prepare_update_engine_for(
    config: &UpdateConfig,
    engine_id: &str,
    engine_backend: &str,
    engine_package: Option<&EngineUpdate>,
    directory: &Path,
    next_root: &Path,
    installed_worker: impl FnOnce() -> AppResult<PathBuf>,
    handshake: impl FnOnce(&Path) -> AppResult<()>,
    installed_meta: impl FnOnce(&[crate::engine_payload::InstalledEngineFile]) -> Option<EngineMeta>,
    app_version: Option<&str>,
    mut stop_before_publish: impl FnMut() -> AppResult<()>,
) -> AppResult<(PathBuf, Option<EngineSwap>)> {
    if !engine_needs_package_for(next_root, config, engine_id, engine_backend) {
        if engine_backend != config.backend && !engine_backend.is_empty() {
            if let Some(executable) = engine_executable_path(next_root, engine_id) {
                if !read_engine_meta(next_root, engine_id)
                    .is_some_and(|meta| check_engine_files(next_root, engine_id, &meta, true))
                {
                    mark_engine_needs_reinstall(next_root, engine_id);
                    return Err(invalid("The installed engine failed verification"));
                }
                handshake(&executable)?;
                return Ok((executable, None));
            }
        }
        // The new application carries the same engine. Keep the existing versioned
        // engine, or use the bundle; no payload, adoption or activation is needed.
        let executable = installed_worker()?;
        handshake(&executable)?;
        return Ok((executable, None));
    }
    let engine = engine_package.ok_or_else(|| invalid("The changed engine has no package"))?;
    // The caller holds `engine_files`. If a backup needs restoration over the target
    // folder, stop any worker running from it first so Windows does not lock it.
    if engine_directory_exists(&engine_backup_path(&next_root.join("engines"), engine_id))? {
        stop_before_publish()?;
    }
    crate::engine_manager::recover_interrupted_reimport(next_root, engine_id)?;
    let staged = stage_verified_engine(
        next_root,
        engine_id,
        directory,
        engine,
        &config.public_key,
        std::env::consts::OS,
        std::env::consts::ARCH,
        handshake,
    )?;
    stop_before_publish()?;
    let meta = installed_meta(&staged.files);
    let swap = staged.publish(meta.as_ref(), app_version)?;
    Ok((swap.executable(), Some(swap)))
}

/// The caller holds `updates.busy`.
fn install_checked(state: &Arc<AppState>, app: &AppHandle) -> AppResult<()> {
    let _installing = acquire(&state.updates.installing)?;
    // Scheduling and new settings/media mutations are blocked for the complete
    // transaction. Cancellation must have really finished, not merely been sent.
    let _scheduler = lock(&state.scheduler)?;
    if !lock(&state.runtime)?.active_job_id.is_empty()
        || lock(&state.database)?.has_inflight_jobs()?
        || !lock(&state.downloads)?.is_empty()
    {
        return Err(invalid(
            "Finish processing, cancellation and model downloads before installing",
        ));
    }
    let directory = lock(&state.updates.staged)?
        .clone()
        .ok_or_else(|| invalid("Download and verify the update first"))?;
    let checked = lock(&state.updates.checked)?;
    let checked = checked
        .as_ref()
        .ok_or_else(|| invalid("Check for updates first"))?;
    let config = &checked.config;
    let contract = &checked.contract;
    validate_contract(config, &channel(state), &checked.update.version, contract)?;
    verify_statement(
        config,
        &config.target(),
        &channel(state),
        &checked.update.version,
        &app.package_info().version.to_string(),
        contract,
    )?;
    let file = DownloadFile {
        name: APPLICATION_FILE.into(),
        url: checked.update.download_url.to_string(),
        size: contract.size,
        sha256: contract.sha256.clone(),
        signature: checked.update.signature.clone(),
    };
    verify_file(&directory.join(&file.name), &file, &config.public_key)?;
    require_space(
        fs2::available_space(&directory)?,
        contract.unpacked_size.max(checked.engine_unpacked_size) + 256 * 1024 * 1024,
    )?;
    state.persist_settings()?;
    let backup = update_storage::backup_profile(&state.paths, "before-install")?;
    let mut status = lock(&state.updates.status)?.clone();
    status.stage = "installing".into();
    status.message = "Backing up data and preparing the verified update…".into();
    publish(state, app, &mut status);
    let engine_files = lock(&state.worker.engine_files)?;
    let mut stopped_for_engine = false;
    let prepared = prepare_update_engine_for(
        config,
        &checked.engine_id,
        &checked.engine_backend,
        checked.engine_package.as_ref(),
        &directory,
        &state.paths.next_root,
        || worker::installed_worker_path(state, app),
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
        |files| {
            Some(EngineMeta {
                id: checked.engine_id.clone(),
                backend: checked.engine_backend.clone(),
                os: std::env::consts::OS.into(),
                arch: std::env::consts::ARCH.into(),
                protocol_version: PROTOCOL_VERSION,
                handshake_passed: true,
                verified_install: true,
                version: checked.update.version.clone(),
                files: files.to_vec(),
            })
        },
        Some(&checked.update.version),
        || stop_running_engine_for_publish(state, &checked.engine_id, &mut stopped_for_engine),
    );
    let (_, engine_swap) = match prepared {
        Ok(prepared) => prepared,
        Err(error) => {
            drop(engine_files);
            if stopped_for_engine {
                if let Err(resume) = resume_after_failed_install(
                    state,
                    || Ok(()),
                    || worker::start_worker(state.clone(), app.clone()),
                ) {
                    eprintln!("LocalSR: could not resume after the failed update: {resume}");
                }
            }
            return Err(error);
        }
    };
    let active_file = state.paths.next_root.join("active-engine.txt");
    let previous_engine = fs::read(&active_file).ok();
    let result = (|| -> AppResult<()> {
        worker::shutdown(state);
        let start = std::time::Instant::now();
        while state.worker.pid.load(Ordering::SeqCst) != 0 {
            if start.elapsed() > Duration::from_secs(10) {
                return Err(invalid(
                    "The inference worker did not stop; update was not installed",
                ));
            }
            std::thread::sleep(Duration::from_millis(100));
        }
        lock(&state.database)?.close_for_update()?;
        let pending_engine_id =
            if checked.engine_id != config.engine_id || checked.engine_backend != config.backend {
                Some(checked.engine_id.as_str())
            } else {
                None
            };
        // On macOS and Linux the package replacement runs synchronously inside this process,
        // so `active-engine.txt` can be switched now and rolled back immediately on failure.
        // On Windows the NSIS installer runs asynchronously after exit, so activation is
        // deferred into `update-pending.json` until the updated binary confirms completion.
        #[cfg(not(windows))]
        if let Some(engine_id) = pending_engine_id {
            update_storage::write_atomic(&active_file, engine_id.as_bytes())?;
        }
        if config.kind == "portable" && cfg!(target_os = "linux") {
            // Unpack only a copy of our own that was verified after it was made.
            let verified = directory.join("application.verified");
            let _ = fs::remove_file(&verified);
            stage_verified(
                &directory.join(&file.name),
                &verified,
                &file,
                &config.public_key,
            )?;
            let unpacked = directory.join("unpacked");
            if unpacked.exists() {
                fs::remove_dir_all(&unpacked)?;
            }
            update_storage::extract_portable(&verified, &unpacked, contract.unpacked_size)?;
            // The path this process started from: after a swap /proc/self/exe reads
            // "... (deleted)", so it is never asked again.
            replace_portable_host(
                &tauri::utils::platform::current_exe()?,
                &unpacked.join("localsr-next"),
                &state.paths.next_root.join(SWAP_JOURNAL),
                &checked.update.version,
                |path| update_storage::smoke(path, Duration::from_secs(60)),
            )
        } else {
            install_package(
                state,
                app,
                checked,
                &file,
                &directory,
                &backup,
                pending_engine_id,
            )
        }
    })();
    if let Err(error) = result {
        if let Some(swap) = engine_swap {
            if let Err(restore) = swap.rollback() {
                eprintln!("LocalSR: could not roll back the replaced engine: {restore}");
            }
        }
        let restored_engine = match previous_engine {
            Some(bytes) => update_storage::write_atomic(&active_file, &bytes),
            None => match fs::remove_file(&active_file) {
                Err(error) if error.kind() != std::io::ErrorKind::NotFound => Err(error.into()),
                _ => Ok(()),
            },
        };
        if let Err(restore) = restored_engine {
            eprintln!("LocalSR: could not restore the active engine: {restore}");
        }
        drop(engine_files);
        if let Err(resume) = resume_after_failed_install(
            state,
            || {
                *lock(&state.database)? = crate::database::Database::open(&state.paths.database)?;
                Ok(())
            },
            || worker::start_worker(state.clone(), app.clone()),
        ) {
            eprintln!("LocalSR: could not resume after the failed update: {resume}");
        }
        // On Windows the downloads are gone once the installer was handed over.
        status.stage = if lock(&state.updates.staged)?.is_some() {
            "downloaded"
        } else {
            "available"
        }
        .into();
        status.message = format!("Update failed; previous version restored. {error}");
        publish(state, app, &mut status);
        return Err(error);
    }
    // The new application is in place and this process has stopped its worker and closed
    // its database: from here it only leaves, whatever the cleanup or restart says.
    // `app.exit` returns before the process ends: keep `installing` set so no engine
    // command restarts the worker against the engine published for the new version.
    std::mem::forget(_installing);
    if let Err(error) = finish_install(&backup, &checked.update.version, &directory) {
        eprintln!("LocalSR: could not clean up after the update: {error}");
    }
    restart_application(app)
}

/// Take the application back to work after an install failed before it was handed over.
/// The worker is only started again when the old one really ended: a worker that did not
/// stop within the wait must not get a second one beside it. Every step runs, and the
/// flag that blocks new workers is cleared first, so one failure cannot leave the worker
/// disabled for the rest of the session.
fn resume_after_failed_install(
    state: &AppState,
    reopen_database: impl FnOnce() -> AppResult<()>,
    start_worker: impl FnOnce() -> AppResult<()>,
) -> AppResult<()> {
    let database = reopen_database();
    state.worker.shutting_down.store(false, Ordering::SeqCst);
    let worker = if state.worker.pid.load(Ordering::SeqCst) == 0 {
        start_worker()
    } else {
        Ok(())
    };
    database.and(worker)
}

/// Keep profile backups; discard only downloaded/staged update material.
fn finish_install(backup: &Path, version: &str, downloads: &Path) -> AppResult<()> {
    update_storage::fault("confirm-version")?;
    fs::write(backup.join("installed-version.txt"), version)?;
    update_storage::fault("confirm-downloads")?;
    match fs::remove_dir_all(downloads) {
        Ok(()) => Ok(()),
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => Ok(()),
        Err(error) => Err(error.into()),
    }
}

/// Hand the verified package to the platform. macOS replaces the app bundle through the
/// Tauri updater; Windows runs the NSIS installer, which ends this process; LocalSR swaps
/// an AppImage itself, streaming from disk and checking the new image before it keeps it.
/// Only bytes verified where they are installed from are handed over.
fn install_package(
    state: &AppState,
    app: &AppHandle,
    checked: &CheckedUpdate,
    file: &DownloadFile,
    downloads: &Path,
    backup: &Path,
    pending_engine_id: Option<&str>,
) -> AppResult<()> {
    let package = downloads.join(&file.name);
    #[cfg(target_os = "linux")]
    {
        let _ = (backup, pending_engine_id);
        let env = tauri::Manager::env(app);
        let appimage = running_appimage(
            env.appimage.map(PathBuf::from),
            env.appdir.map(PathBuf::from),
            &std::env::current_exe()?,
        )
        .ok_or_else(|| {
            invalid(
                "This copy of LocalSR does not run from its AppImage, so the update cannot \
                 replace it. Download the new version from the website.",
            )
        })?;
        replace_appimage(
            &appimage,
            &package,
            file,
            &checked.config.public_key,
            &state.paths.next_root.join(SWAP_JOURNAL),
            &checked.update.version,
            |path| update_storage::smoke(path, Duration::from_secs(120)),
        )
    }
    #[cfg(not(target_os = "linux"))]
    {
        let _ = app;
        let bytes = read_verified(&package, file, &checked.config.public_key)?;
        #[cfg(windows)]
        {
            // NSIS writes the new files in place, on the install folder's own volume.
            // Use the exact validated folder resolved during `check_update` and refuse to
            // hand over an installer if it could not be represented safely for `/D=`.
            let folder = checked.windows_install_dir.as_deref().ok_or_else(|| {
                invalid(
                    "This installation folder cannot be updated in place; download the new \
                     installer from the website.",
                )
            })?;
            require_space(
                fs2::available_space(folder)?,
                checked.contract.unpacked_size + 256 * 1024 * 1024,
            )?;
            // The installer runs after this process exits: the next start confirms the
            // new version, install folder, and completion token before activating the new
            // engine and discarding downloads, leaving `active-engine.txt` untouched on cancel.
            record_pending_install_with_context(
                &state.paths.next_root,
                &checked.update.version,
                downloads,
                backup,
                Some(folder),
                Some(checked.windows_update_token.as_str()),
                pending_engine_id,
                None,
            )?;
            let handed_over = checked
                .update
                .install(bytes)
                .map_err(|e| invalid(e.to_string()));
            // Reached only when the installer could not be started.
            let _ = fs::remove_file(state.paths.next_root.join(PENDING_INSTALL));
            handed_over
        }
        #[cfg(not(windows))]
        {
            let _ = (state, backup, downloads, pending_engine_id);
            checked
                .update
                .install(bytes)
                .map_err(|e| invalid(e.to_string()))
        }
    }
}

const SWAP_JOURNAL: &str = "swap-journal.json";
const PENDING_INSTALL: &str = "update-pending.json";
const UPDATE_COMPLETED_MARKER: &str = ".update-completed";

/// Explicit representation of a prior `active-engine.txt` state so "was absent" serializes
/// distinctly (`{"state":"absent"}`) instead of collapsing into JSON `null`. Also accepts
/// legacy plain-string values (`"engine-id"`) when deserializing older journals.
#[derive(Clone, Debug, Serialize, PartialEq, Eq)]
#[serde(tag = "state", content = "engine_id", rename_all = "snake_case")]
enum PreviousEngineState {
    Absent,
    Selected(String),
}

impl<'de> serde::Deserialize<'de> for PreviousEngineState {
    fn deserialize<D: serde::Deserializer<'de>>(deserializer: D) -> Result<Self, D::Error> {
        #[derive(Deserialize)]
        #[serde(tag = "state", content = "engine_id", rename_all = "snake_case")]
        enum Tagged {
            Absent,
            Selected(String),
        }
        #[derive(Deserialize)]
        #[serde(untagged)]
        enum Repr {
            Tagged(Tagged),
            LegacySelected(String),
        }
        match Repr::deserialize(deserializer)? {
            Repr::Tagged(Tagged::Absent) => Ok(Self::Absent),
            Repr::Tagged(Tagged::Selected(id)) | Repr::LegacySelected(id) => Ok(Self::Selected(id)),
        }
    }
}

#[derive(Deserialize, Serialize)]
struct PendingInstall {
    version: String,
    downloads: PathBuf,
    backup: PathBuf,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    install_dir: Option<PathBuf>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    attempt_id: Option<String>,
    /// Engine ID to activate once the updated binary confirms matching installer completion.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    activate_engine_id: Option<String>,
    /// Explicit prior `active-engine.txt` state if an earlier handoff switched before exit.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    previous_engine: Option<PreviousEngineState>,
}

/// Remember a Windows installation that the installer finishes after LocalSR exits.
#[cfg(test)]
fn record_pending_install(
    next_root: &Path,
    version: &str,
    downloads: &Path,
    backup: &Path,
) -> AppResult<()> {
    record_pending_install_with_context(
        next_root, version, downloads, backup, None, None, None, None,
    )
}

#[cfg_attr(not(windows), allow(dead_code))]
#[allow(clippy::too_many_arguments)]
fn record_pending_install_with_context(
    next_root: &Path,
    version: &str,
    downloads: &Path,
    backup: &Path,
    install_dir: Option<&Path>,
    attempt_id: Option<&str>,
    activate_engine_id: Option<&str>,
    previous_engine: Option<PreviousEngineState>,
) -> AppResult<()> {
    let pending = PendingInstall {
        version: version.into(),
        downloads: downloads.into(),
        backup: backup.into(),
        install_dir: install_dir.map(Path::to_path_buf),
        attempt_id: attempt_id.map(str::to_owned),
        activate_engine_id: activate_engine_id.map(str::to_owned),
        previous_engine,
    };
    update_storage::write_atomic(
        &next_root.join(PENDING_INSTALL),
        &serde_json::to_vec(&pending)?,
    )
}

fn normalized_dir_equal(left: &Path, right: &Path) -> bool {
    let norm = |p: &Path| {
        let s = p.to_string_lossy().replace('/', r"\");
        let trimmed = s.trim_end_matches('\\');
        if cfg!(windows) {
            trimmed.to_lowercase()
        } else {
            trimmed.to_owned()
        }
    };
    norm(left) == norm(right)
}

#[cfg(target_os = "windows")]
fn live_registered_windows_install_dirs() -> Vec<PathBuf> {
    use std::ffi::{c_void, OsString};
    use std::os::windows::ffi::{OsStrExt, OsStringExt};
    use windows_sys::Win32::Foundation::ERROR_SUCCESS;
    use windows_sys::Win32::System::Registry::{
        RegGetValueW, HKEY, HKEY_CURRENT_USER, HKEY_LOCAL_MACHINE, RRF_RT_REG_SZ,
    };

    fn read_reg_sz(root: HKEY, sub_key: &str, value_name: &str) -> Option<String> {
        let sub_w: Vec<u16> = std::ffi::OsStr::new(sub_key)
            .encode_wide()
            .chain(std::iter::once(0))
            .collect();
        let val_w: Vec<u16> = std::ffi::OsStr::new(value_name)
            .encode_wide()
            .chain(std::iter::once(0))
            .collect();
        let mut bytes: u32 = 0;
        let status = unsafe {
            RegGetValueW(
                root,
                sub_w.as_ptr(),
                val_w.as_ptr(),
                RRF_RT_REG_SZ,
                std::ptr::null_mut(),
                std::ptr::null_mut(),
                &mut bytes,
            )
        };
        if status != ERROR_SUCCESS || !(2..=65_536).contains(&bytes) {
            return None;
        }
        let mut buf = vec![0u16; (bytes as usize).div_ceil(2)];
        let status = unsafe {
            RegGetValueW(
                root,
                sub_w.as_ptr(),
                val_w.as_ptr(),
                RRF_RT_REG_SZ,
                std::ptr::null_mut(),
                buf.as_mut_ptr().cast::<c_void>(),
                &mut bytes,
            )
        };
        if status != ERROR_SUCCESS {
            return None;
        }
        let end = buf.iter().position(|&c| c == 0).unwrap_or(buf.len());
        let text = OsString::from_wide(&buf[..end])
            .to_string_lossy()
            .trim()
            .to_owned();
        if text.is_empty() {
            None
        } else {
            Some(text)
        }
    }

    let mut live: Vec<PathBuf> = Vec::new();
    for root in [HKEY_CURRENT_USER, HKEY_LOCAL_MACHINE] {
        let has_uninstall = read_reg_sz(
            root,
            r"Software\Microsoft\Windows\CurrentVersion\Uninstall\LocalSR",
            "UninstallString",
        )
        .is_some();
        if !has_uninstall {
            continue;
        }
        let Some(dir_str) = read_reg_sz(root, r"Software\LocalSR\LocalSR", "") else {
            continue;
        };
        let dir = PathBuf::from(dir_str.trim_matches('"'));
        if (dir.join("localsr-next.exe").is_file() || dir.join("uninstall.exe").is_file())
            && !live.iter().any(|seen| normalized_dir_equal(seen, &dir))
        {
            live.push(dir);
        }
    }
    live
}

/// At start: when the version the installer was given is the one running (from the intended
/// install directory, with independent completion evidence in `.update-completed`), activate
/// any deferred engine selection and finish its bookkeeping. If the previous version starts
/// instead (UAC cancelled or installer failed), restore any explicitly journaled previous
/// engine selection and keep the downloads for another try.
pub fn confirm_pending_install(next_root: &Path, running_version: &str) -> bool {
    #[cfg(target_os = "windows")]
    {
        let running_dir = windows_install_dir();
        let live_dirs = live_registered_windows_install_dirs();
        confirm_pending_install_with_live_dirs(
            next_root,
            running_version,
            running_dir.as_deref(),
            Some(&live_dirs),
        )
    }
    #[cfg(not(target_os = "windows"))]
    {
        let running_dir: Option<PathBuf> = std::env::current_exe()
            .ok()
            .and_then(|exe| exe.parent().map(Path::to_path_buf));
        confirm_pending_install_with_live_dirs(
            next_root,
            running_version,
            running_dir.as_deref(),
            None,
        )
    }
}

#[cfg(test)]
pub(crate) fn confirm_pending_install_at(
    next_root: &Path,
    running_version: &str,
    running_install_dir: Option<&Path>,
) -> bool {
    confirm_pending_install_with_live_dirs(next_root, running_version, running_install_dir, None)
}

pub(crate) fn confirm_pending_install_with_live_dirs(
    next_root: &Path,
    running_version: &str,
    running_install_dir: Option<&Path>,
    live_registered_dirs: Option<&[PathBuf]>,
) -> bool {
    let marker = next_root.join(PENDING_INSTALL);
    // A crash while the marker was written leaves a temporary file.
    update_storage::remove_stale_temporaries(&marker);
    let Ok(bytes) = fs::read(&marker) else {
        return false;
    };
    let Ok(mut pending) = serde_json::from_slice::<PendingInstall>(&bytes) else {
        return false;
    };
    // Only LocalSR's own folders are ever removed.
    if pending.downloads != next_root.join("updates")
        || pending.backup.parent() != Some(next_root.join("backups").as_path())
    {
        return false;
    }
    if let Some(expected_dir) = pending.install_dir.as_deref() {
        if !running_install_dir.is_some_and(|actual| normalized_dir_equal(actual, expected_dir)) {
            return false;
        }
    }
    if pending.version != running_version {
        // If an older journal had already modified `active-engine.txt`, restore its recorded
        // prior state once. New Windows journals defer activation until confirmation, so
        // restarting the old binary during a pending UAC prompt leaves state intact.
        if let Some(prior) = pending.previous_engine.take() {
            let active_file = next_root.join("active-engine.txt");
            let restored = match prior {
                PreviousEngineState::Selected(engine_id) => {
                    update_storage::write_atomic(&active_file, engine_id.as_bytes())
                }
                PreviousEngineState::Absent => match fs::remove_file(&active_file) {
                    Err(error) if error.kind() != std::io::ErrorKind::NotFound => Err(error.into()),
                    _ => Ok(()),
                },
            };
            if restored.is_ok() {
                if let Ok(updated) = serde_json::to_vec(&pending) {
                    let _ = update_storage::write_atomic(&marker, &updated);
                }
            }
        }
        return false;
    }
    // Always require independent installer completion evidence (`$INSTDIR\.update-completed`),
    // matching either the per-attempt token (0.7.0+) or `version:<ver>` (legacy 0.6.4 hop).
    let Some(install_dir) = pending.install_dir.as_deref().or(running_install_dir) else {
        return false;
    };
    let completed_path = install_dir.join(UPDATE_COMPLETED_MARKER);
    let expected_evidence = match pending.attempt_id.as_deref() {
        Some(token) => token.to_owned(),
        None => {
            // A legacy 0.6.4 journal has neither destination nor token: require both a
            // uniquely identified live registered copy matching `install_dir` (when live
            // registrations are known) and a fresh `.update-completed` written no earlier
            // than `update-pending.json`. Keep staged downloads otherwise.
            if let Some(live_dirs) = live_registered_dirs {
                if live_dirs.len() != 1 || !normalized_dir_equal(&live_dirs[0], install_dir) {
                    return false;
                }
            }
            let Ok(pending_mtime) = fs::metadata(&marker).and_then(|m| m.modified()) else {
                return false;
            };
            let Ok(completed_mtime) = fs::metadata(&completed_path).and_then(|m| m.modified())
            else {
                return false;
            };
            if completed_mtime < pending_mtime {
                return false;
            }
            format!("version:{}", pending.version)
        }
    };
    let completed = fs::read_to_string(&completed_path)
        .ok()
        .map(|text| text.trim().to_owned());
    if completed.as_deref() != Some(expected_evidence.as_str()) {
        return false;
    }
    if let Some(engine_id) = pending.activate_engine_id.as_deref() {
        let active_file = next_root.join("active-engine.txt");
        if update_storage::write_atomic(&active_file, engine_id.as_bytes()).is_err() {
            return false;
        }
    }
    if finish_install(&pending.backup, &pending.version, &pending.downloads).is_err() {
        return false;
    }
    update_storage::fault("confirm-marker").is_ok() && fs::remove_file(marker).is_ok()
}

/// Before anything else at start: roll back an executable swap that a crash interrupted,
/// and start the restored executable when it is the one this process runs. Returns
/// whether this process should exit for it.
pub fn recover_interrupted_update() -> bool {
    let Ok(paths) = crate::paths::AppPaths::discover() else {
        return false;
    };
    match update_storage::recover_swap(&paths.next_root.join(SWAP_JOURNAL)) {
        Ok(Some(restored)) => {
            let running = std::env::var_os("APPIMAGE")
                .map(PathBuf::from)
                .or_else(|| std::env::current_exe().ok());
            if !running.is_some_and(|running| same_file(&running, &restored)) {
                return false;
            }
            match restart_service() {
                Ok(true) => true,
                Ok(false) => relaunch(&restored),
                Err(error) => {
                    eprintln!("LocalSR: restored the previous version; reopen LocalSR: {error}");
                    // Exit the unaccepted process even when the service manager failed.
                    true
                }
            }
        }
        Ok(None) => false,
        Err(error) => {
            eprintln!("LocalSR: could not roll back an interrupted update: {error}");
            false
        }
    }
}

/// Whether two paths name one file, also through links.
fn same_file(a: &Path, b: &Path) -> bool {
    match (a.canonicalize(), b.canonicalize()) {
        (Ok(a), Ok(b)) => a == b,
        _ => a == b,
    }
}

/// Start the restored executable. This process is the unaccepted one and exits either
/// way: a failed start leaves the user to reopen LocalSR, never to keep it running.
fn relaunch(restored: &Path) -> bool {
    if let Err(error) = std::process::Command::new(restored)
        .args(std::env::args_os().skip(1))
        .spawn()
    {
        eprintln!("LocalSR: restored the previous version; reopen LocalSR: {error}");
    }
    true
}

/// The AppImage file this process runs from: $APPIMAGE, when this executable really
/// lives inside the image's mount ($APPDIR). Anything else is no AppImage to replace.
#[cfg(any(target_os = "linux", test))]
pub(crate) fn running_appimage(
    appimage: Option<PathBuf>,
    appdir: Option<PathBuf>,
    executable: &Path,
) -> Option<PathBuf> {
    // The file itself, not a link to it: the swap renames over this path.
    let appimage = appimage
        .filter(|path| path.is_absolute() && path.is_file())?
        .canonicalize()
        .ok()?;
    let appdir = appdir?.canonicalize().ok()?;
    executable
        .canonicalize()
        .ok()?
        .starts_with(appdir)
        .then_some(appimage)
}

/// Read the version at the destination under the swap lock. A surviving old
/// process must not replace a newer release another process already installed.
// Compiled everywhere because the portable branch that calls it is; it only runs for the
// Linux AppImage.
fn require_newer_executable(executable: &Path, candidate: &str) -> AppResult<()> {
    use std::io::{Seek, SeekFrom};
    use std::process::{Command, Stdio};
    let mut output = tempfile::tempfile()?;
    let mut command = Command::new(executable);
    command
        .arg("--headless-update-version")
        .stdin(Stdio::null())
        .stdout(output.try_clone()?)
        .stderr(Stdio::null());
    crate::process_tree::lead_own_group(&mut command);
    let mut child = command.spawn()?;
    let tree = crate::process_tree::ProcessTree::new(&child);
    let start = std::time::Instant::now();
    loop {
        if let Some(status) = tree.try_wait(&mut child)? {
            if !status.success() {
                return Err(invalid("Could not read the installed application version"));
            }
            break;
        }
        if start.elapsed() >= Duration::from_secs(10) {
            tree.terminate();
            let _ = child.kill();
            let _ = tree.wait(&mut child);
            return Err(invalid("The installed application version check timed out"));
        }
        std::thread::sleep(Duration::from_millis(20));
    }
    output.seek(SeekFrom::Start(0))?;
    let mut installed = String::new();
    output.take(256).read_to_string(&mut installed)?;
    let installed = semver::Version::parse(installed.trim()).map_err(|e| invalid(e.to_string()))?;
    let candidate = semver::Version::parse(candidate).map_err(|e| invalid(e.to_string()))?;
    if candidate <= installed {
        return Err(invalid(
            "This release is not newer than the application installed at this path",
        ));
    }
    Ok(())
}

/// Replace the unpacked Linux host at `current` with `new_host`, which the caller has
/// unpacked from a verified package. `current` is also where the installed version is read
/// under the swap lock.
fn replace_portable_host(
    current: &Path,
    new_host: &Path,
    journal: &Path,
    version: &str,
    smoke: impl Fn(&Path) -> AppResult<()>,
) -> AppResult<()> {
    update_storage::replace_executable(
        current,
        journal,
        |staged| {
            require_newer_executable(current, version)?;
            update_storage::copy_new(new_host, staged)
        },
        smoke,
    )
}

/// Swap the AppImage for a verified copy of the update made next to it, run the new
/// image's startup check, and restore the previous image if that fails. The running image
/// stays mounted, so replacing its file does not disturb this process.
#[cfg(any(target_os = "linux", all(test, unix)))]
fn replace_appimage(
    appimage: &Path,
    update: &Path,
    file: &DownloadFile,
    public_key: &str,
    journal: &Path,
    version: &str,
    smoke: impl Fn(&Path) -> AppResult<()>,
) -> AppResult<()> {
    let parent = appimage
        .parent()
        .ok_or_else(|| invalid("The AppImage has no folder"))?;
    require_space(fs2::available_space(parent)?, file.size + 256 * 1024 * 1024)?;
    update_storage::replace_executable(
        appimage,
        journal,
        |staged| {
            require_newer_executable(appimage, version)?;
            stage_verified(update, staged, file, public_key)
        },
        smoke,
    )
}

fn restart_service() -> AppResult<bool> {
    #[cfg(target_os = "linux")]
    if let Ok(cgroup) = fs::read_to_string("/proc/self/cgroup") {
        if let Some(unit) = cgroup
            .lines()
            .filter_map(|line| line.rsplit('/').next())
            .find(|unit| {
                unit.starts_with("localsr-")
                    && unit.ends_with(".service")
                    && !unit.contains([' ', '\n'])
            })
        {
            // A normal child relaunch is killed when a systemd service's main
            // process exits. Ask the user manager to restart this exact unit.
            let status = std::process::Command::new("systemctl")
                .args(["--user", "--no-block", "restart", unit])
                .status()?;
            if status.success() {
                return Ok(true);
            }
            return Err(invalid(
                "Update installed. The desktop service could not restart; open LocalSR again.",
            ));
        }
    }
    Ok(false)
}

#[derive(Debug, PartialEq)]
enum RestartPlan {
    /// The service manager restarts LocalSR, or only the user can: this process exits.
    Exit,
    /// Start the application again ourselves.
    Respawn,
}

fn restart_plan(service: AppResult<bool>) -> RestartPlan {
    match service {
        Ok(false) => RestartPlan::Respawn,
        Ok(true) => RestartPlan::Exit,
        Err(error) => {
            // The update is installed: a process with a stopped worker and a closed
            // database must not carry on, so it exits and the user reopens LocalSR.
            eprintln!("LocalSR: {error}");
            RestartPlan::Exit
        }
    }
}

fn restart_application(app: &AppHandle) -> AppResult<()> {
    match restart_plan(restart_service()) {
        RestartPlan::Exit => {
            app.exit(0);
            Ok(())
        }
        RestartPlan::Respawn => app.restart(),
    }
}

#[cfg(test)]
mod tests;
