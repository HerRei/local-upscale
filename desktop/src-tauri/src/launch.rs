use std::{
    collections::{BTreeMap, HashSet},
    ffi::OsString,
    path::{Component, Path, PathBuf},
};

use serde::{Deserialize, Serialize};

use crate::{grants, plugin_token::PluginToken};

/// The extension of a run file: a small JSON file that carries a whole launch request, for
/// callers that cannot pass arguments (an operating-system "open this file", a Photoshop
/// plugin). See `docs/design/adobe-plugins.md`.
pub const RUN_FILE_EXTENSION: &str = "localsr-run";

/// What a result file name must end with. The host overwrites the file it names, so only a
/// name made for this purpose is accepted, never an arbitrary file of the user's.
pub const RESULT_FILE_SUFFIX: &str = ".localsr-result.json";

/// The most a run file may hold. A request for 10,000 long paths is far below it.
const MAX_RUN_FILE_BYTES: u64 = 4 * 1024 * 1024;

/// The most files one run file may name, and the most output folders. A run file with more
/// adds nothing.
pub const MAX_RUN_FILE_ENTRIES: usize = 1000;
pub const MAX_RUN_FILE_FOLDERS: usize = 100;

/// Top-level folders that hold the system or other accounts, never an output folder that a
/// launch may choose (outside the home folder and the temporary folder).
#[cfg(windows)]
const SYSTEM_FOLDERS: &[&str] = &[
    "boot",
    "config.msi",
    "documents and settings",
    "efi",
    "perflogs",
    "program files",
    "program files (x86)",
    "programdata",
    "recovery",
    "system volume information",
    "users",
    "windows",
];
#[cfg(not(windows))]
const SYSTEM_FOLDERS: &[&str] = &[
    "applications",
    "bin",
    "boot",
    "cores",
    "dev",
    "etc",
    "home",
    "lib",
    "lib32",
    "lib64",
    "libx32",
    "library",
    "nix",
    "opt",
    "private",
    "proc",
    "root",
    "run",
    "sbin",
    "snap",
    "srv",
    "sys",
    "system",
    "usr",
    "users",
    "var",
];

#[derive(Clone, Debug, Default, Deserialize, PartialEq, Eq, Serialize)]
pub struct LaunchIntent {
    pub files: Vec<String>,
    pub preset: Option<String>,
    pub recipe: Option<String>,
    pub auto_start: bool,
    /// Where the host reports how this launch's files are doing (`run_report.rs`).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub result_file: Option<String>,
    /// The verified folder (`base`) that authorized a relative/beside `result_file`.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub result_file_base: Option<String>,
    /// Optional per-session nonce echoed in progress reports so Adobe plugins reject forged reports.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub session_id: Option<String>,
    /// The folder the results of this launch's files go to, instead of the output folder.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub output_dir: Option<String>,
    /// The same for single files (by the path in `files`); these win over `output_dir`.
    #[serde(default, skip_serializing_if = "BTreeMap::is_empty")]
    pub output_dirs: BTreeMap<String, String>,
    /// A run file without the plugin token was opened: nothing is granted, probed, or added
    /// until the user explicitly approves `untrusted_request_id`.
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub untrusted_run_file: bool,
    /// Host-issued one-shot handle for an awaiting unsigned run file (`approve_untrusted_launch_request`).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub untrusted_request_id: Option<String>,
    /// Set by the host when the launch's output folders wait for its own automatic start,
    /// which names this id (`StartBatchInput::launch_ids`); no other start uses them.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub launch_id: Option<String>,
    /// The request came from a run file: its files are granted as single files only, never
    /// as a folder (`GrantRegistry::grant_media_files`), and added through the photos-only
    /// path (`add_request_media`).
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub from_request_file: bool,
    /// Why a signed request was not taken (an output folder LocalSR refuses): nothing of it
    /// is added or started, and the window says this.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub refused: Option<String>,
}

impl LaunchIntent {
    pub fn is_empty(&self) -> bool {
        self.files.is_empty()
            && self.preset.is_none()
            && self.recipe.is_none()
            && !self.auto_start
            && self.result_file.is_none()
            && self.output_dir.is_none()
            && self.output_dirs.is_empty()
            && !self.untrusted_run_file
            && self.refused.is_none()
    }

    /// A signed request that is not taken, and why.
    pub fn refusal(reason: String) -> Self {
        Self {
            from_request_file: true,
            refused: Some(reason),
            ..Self::default()
        }
    }
}

/// What run files and the folders of a launch are checked against
/// (`docs/design/adobe-plugins.md`, "Security").
#[derive(Clone, Debug, Default)]
pub struct LaunchPolicy {
    /// This profile's plugin token. A run file without it requires explicit user approval.
    pub token: Option<PluginToken>,
    /// The home folder, as named and as resolved.
    pub home: Vec<PathBuf>,
    /// The system's temporary folder, as named and as resolved.
    pub temp: Vec<PathBuf>,
    /// Private directory storing one-use authenticated plugin requests referenced by `request_ref`.
    pub plugin_requests_dir: Option<PathBuf>,
}

impl LaunchPolicy {
    /// The policy of this account, with the profile's token (`None` for a portable copy).
    pub fn current(token: Option<PluginToken>) -> Self {
        fn named_and_resolved(path: Option<PathBuf>) -> Vec<PathBuf> {
            let Some(path) = path else {
                return Vec::new();
            };
            let mut paths = vec![path.clone()];
            if let Ok(resolved) = std::fs::canonicalize(&path) {
                if resolved != path {
                    paths.push(resolved);
                }
            }
            paths
        }
        Self {
            token,
            home: named_and_resolved(
                directories::BaseDirs::new().map(|dirs| dirs.home_dir().to_path_buf()),
            ),
            temp: named_and_resolved(Some(std::env::temp_dir())),
            plugin_requests_dir: crate::plugin_token::account_folder()
                .map(|root| crate::plugin_token::requests_dir(&root)),
        }
    }

    fn trusts(&self, claimed: Option<&str>) -> bool {
        match (&self.token, claimed) {
            (Some(token), Some(claimed)) => token.matches(claimed),
            _ => false,
        }
    }
}

/// The text of `path` split into its parts, for comparing paths; without regard to case
/// on Windows. `None` for a path with `.` or `..` in it.
fn path_key(path: &Path) -> Option<Vec<String>> {
    path.components()
        .map(|component| match component {
            Component::CurDir | Component::ParentDir => None,
            other => {
                let text = other.as_os_str().to_string_lossy();
                Some(if cfg!(windows) {
                    text.to_lowercase()
                } else {
                    text.into_owned()
                })
            }
        })
        .collect()
}

fn is_inside(path: &[String], root: &Path) -> bool {
    path_key(root).is_some_and(|root| path.len() >= root.len() && path[..root.len()] == root[..])
}

/// Whether a launch may send results to `path`, read from its text alone: a local,
/// absolute folder without `.` or `..`, not a drive or the filesystem's root, and not the
/// home folder or a folder above it. Anywhere in the temporary folder; in the home folder
/// when no folder below the home is hidden (a name starting with `.`, or `$` on Windows);
/// elsewhere when no folder is hidden and the first is not a system folder (`SYSTEM_FOLDERS`).
pub fn usable_output_folder(path: &Path, policy: &LaunchPolicy) -> bool {
    if !path.is_absolute()
        || !grants::is_local(&path.to_string_lossy())
        || !grants::is_not_remote_drive(path)
    {
        return false;
    }
    let Some(key) = path_key(path) else {
        return false;
    };
    let names: Vec<String> = path
        .components()
        .filter_map(|component| match component {
            Component::Normal(name) => Some(name.to_string_lossy().into_owned()),
            _ => None,
        })
        .collect();
    let Some(first) = names.first() else {
        return false;
    };
    let home_keys: Vec<Vec<String>> = policy
        .home
        .iter()
        .filter_map(|home| path_key(home))
        .collect();
    if home_keys
        .iter()
        .any(|home| home.len() >= key.len() && home[..key.len()] == key[..])
    {
        return false;
    }
    if policy.temp.iter().any(|temp| is_inside(&key, temp)) {
        return true;
    }
    let hidden = |names: &[String]| {
        names
            .iter()
            .any(|name| name.starts_with('.') || name.starts_with('$'))
    };
    if let Some(home) = home_keys
        .iter()
        .find(|home| key.len() > home.len() && key[..home.len()] == home[..])
    {
        return !hidden(&key[home.len()..]);
    }
    !hidden(&names) && !SYSTEM_FOLDERS.contains(&first.to_lowercase().as_str())
}

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub enum ImmediateAction {
    #[default]
    Run,
    InstallIntegrations,
    UninstallIntegrations,
}

#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct ParsedLaunch {
    /// The files and flags of the command line itself.
    pub intent: LaunchIntent,
    /// One request per run file, never merged with the command line or with each other.
    pub requests: Vec<LaunchIntent>,
    pub action: ImmediateAction,
    pub smoke_test: bool,
    pub headless_smoke_test: bool,
}

impl ParsedLaunch {
    /// Every request of the launch that asks for something: the command line's, then one
    /// per run file.
    pub fn intents(self) -> Vec<LaunchIntent> {
        std::iter::once(self.intent)
            .chain(self.requests)
            .filter(|intent| !intent.is_empty())
            .collect()
    }
}

/// Parse native OS launch arguments without lossily mangling invalid UTF-8 filenames into
/// U+FFFD (``): any argument that cannot be faithfully represented as UTF-8 is rejected
/// instead of silently aliasing a sibling file.
pub fn parse_os_arguments<I>(arguments: I, cwd: &Path, policy: &LaunchPolicy) -> ParsedLaunch
where
    I: IntoIterator<Item = OsString>,
{
    let raw: Vec<OsString> = arguments.into_iter().collect();
    let mut parsed = ParsedLaunch::default();
    let mut index = 0;
    let mut positional_only = false;
    while index < raw.len() {
        let Some(value) = raw[index].to_str() else {
            index += 1;
            continue;
        };
        if positional_only {
            push_file(&mut parsed, value, cwd, policy);
        } else {
            match value {
                "--" => positional_only = true,
                "--auto-start" => parsed.intent.auto_start = true,
                "--install-integrations" => parsed.action = ImmediateAction::InstallIntegrations,
                "--uninstall-integrations" => {
                    parsed.action = ImmediateAction::UninstallIntegrations
                }
                "--smoke-test" => parsed.smoke_test = true,
                "--headless-smoke-test" => parsed.headless_smoke_test = true,
                "--preset" if index + 1 < raw.len() => {
                    index += 1;
                    if let Some(arg) = raw[index].to_str() {
                        set_preset(&mut parsed.intent, arg);
                    }
                }
                "--recipe" if index + 1 < raw.len() => {
                    index += 1;
                    if let Some(arg) = raw[index].to_str() {
                        set_recipe(&mut parsed.intent, arg);
                    }
                }
                "--result-file" if index + 1 < raw.len() => {
                    index += 1;
                    if let Some(arg) = raw[index].to_str() {
                        set_result_file(&mut parsed.intent, arg, cwd, policy);
                    }
                }
                "--output-dir" if index + 1 < raw.len() => {
                    index += 1;
                    if let Some(arg) = raw[index].to_str() {
                        if let Some(folder) = output_folder(arg, cwd, policy) {
                            parsed.intent.output_dir = Some(folder);
                        }
                    }
                }
                flag if flag.starts_with('-') => {}
                file => push_file(&mut parsed, file, cwd, policy),
            }
        }
        index += 1;
    }
    parsed
}

/// The request in a command line. The flags are trusted as the command line is (whoever
/// can start a program can do more than this) and apply to its own files only. Each run file
/// among the arguments is a request of its own (`ParsedLaunch::requests`), trusted only with
/// the plugin token in `policy`.
#[cfg(test)]
pub fn parse_arguments(arguments: &[String], cwd: &Path, policy: &LaunchPolicy) -> ParsedLaunch {
    parse_os_arguments(arguments.iter().map(OsString::from), cwd, policy)
}

fn set_preset(intent: &mut LaunchIntent, value: &str) {
    let preset = value.to_ascii_lowercase();
    if matches!(preset.as_str(), "quick" | "best") {
        intent.preset = Some(preset);
    }
}

fn set_recipe(intent: &mut LaunchIntent, value: &str) {
    let recipe = value.trim();
    if !recipe.is_empty() {
        intent.recipe = Some(recipe.chars().take(60).collect());
    }
}

fn set_session_id(intent: &mut LaunchIntent, value: &str) {
    let trimmed = value.trim();
    if !trimmed.is_empty()
        && trimmed.len() <= 128
        && trimmed
            .bytes()
            .all(|byte| byte.is_ascii_alphanumeric() || byte == b'-' || byte == b'_')
    {
        intent.session_id = Some(trimmed.to_owned());
    }
}

/// Whether `value` contains any `..` parent traversal segment in either slash style.
pub(crate) fn has_parent_traversal(value: &str) -> bool {
    value.split(['/', '\\']).any(|segment| segment == "..")
        || Path::new(value)
            .components()
            .any(|component| matches!(component, Component::ParentDir))
}

/// Exact-case path components without `.` or `..` (never folds case on case-sensitive siblings).
fn exact_path_components(path: &Path) -> Option<Vec<String>> {
    path.components()
        .map(|component| match component {
            Component::CurDir | Component::ParentDir => None,
            other => other.as_os_str().to_str().map(str::to_owned),
        })
        .collect()
}

/// Verify that `parent` is either the exact `base` directory or inside `policy.temp`.
/// When `parent` exists on disk, verifies by real non-symlink directory handle identity
/// (`VerifiedDirHandle`) so temp-directory symlinks and case-sensitive Windows siblings cannot
/// alias an allowed location.
pub(crate) fn verify_result_parent_dir(
    parent: &Path,
    base: Option<&Path>,
    policy: &LaunchPolicy,
) -> Option<crate::verified_dir::VerifiedDirHandle> {
    let parent_handle = crate::verified_dir::VerifiedDirHandle::open_existing(parent).ok()?;
    if let Some(base) = base {
        if let Ok(base_handle) = crate::verified_dir::VerifiedDirHandle::open_existing(base) {
            if parent_handle.identity() == base_handle.identity() {
                return Some(parent_handle);
            }
        }
    }
    for temp in &policy.temp {
        if let Ok(temp_handle) = crate::verified_dir::VerifiedDirHandle::open_existing(temp) {
            if parent_handle
                .is_same_or_descendant_of(&temp_handle)
                .unwrap_or(false)
            {
                return Some(parent_handle);
            }
        }
    }
    None
}

/// A result file: a local file named for it (`RESULT_FILE_SUFFIX`), in `base` itself (the
/// run file's folder, or the working folder of a command line) or in the temporary folder.
fn set_result_file(intent: &mut LaunchIntent, value: &str, base: &Path, policy: &LaunchPolicy) {
    if value.trim().is_empty()
        || has_parent_traversal(value)
        || !grants::is_local(value)
        || !grants::is_not_remote_drive(Path::new(value))
    {
        return;
    }
    let Some(path) = absolute_utf8(value, base) else {
        return;
    };
    let Some(path_text) = path.to_str() else {
        return;
    };
    if !plain_path(path_text)
        || has_parent_traversal(path_text)
        || !grants::is_not_remote_drive(&path)
    {
        return;
    }
    let named_for_it = path
        .file_name()
        .and_then(|name| name.to_str())
        .is_some_and(|name| {
            name.len() > RESULT_FILE_SUFFIX.len()
                && name.to_ascii_lowercase().ends_with(RESULT_FILE_SUFFIX)
        });
    let Some(parent) = path.parent() else {
        return;
    };
    if !named_for_it {
        return;
    }
    // If the parent directory already exists on disk, verify by real non-symlink directory
    // identity immediately (refusing symlinked temp-dir parents and case-sensitive aliases).
    let placed = if std::fs::symlink_metadata(parent).is_ok() {
        verify_result_parent_dir(parent, Some(base), policy).is_some()
    } else {
        let Some(folder) = exact_path_components(parent) else {
            return;
        };
        exact_path_components(base).is_some_and(|base_parts| base_parts == folder)
            || policy.temp.iter().any(|temp| {
                exact_path_components(temp).is_some_and(|temp_parts| {
                    folder.len() >= temp_parts.len() && folder[..temp_parts.len()] == temp_parts[..]
                })
            })
    };
    if placed {
        intent.result_file = Some(path_text.to_owned());
        intent.result_file_base = base.to_str().map(str::to_owned);
    }
}

/// An output folder that passes `usable_output_folder`, made absolute against `base`.
fn output_folder(value: &str, base: &Path, policy: &LaunchPolicy) -> Option<String> {
    if value.trim().is_empty()
        || has_parent_traversal(value)
        || !grants::is_local(value)
        || !grants::is_not_remote_drive(Path::new(value))
    {
        return None;
    }
    let path = absolute_utf8(value, base)?;
    let path_text = path.to_str()?;
    (plain_path(path_text)
        && !has_parent_traversal(path_text)
        && usable_output_folder(&path, policy))
    .then(|| path_text.to_owned())
}

fn absolute_utf8(value: &str, base: &Path) -> Option<PathBuf> {
    let path = PathBuf::from(value);
    if path.is_absolute() {
        Some(path)
    } else {
        base.to_str()?;
        Some(base.join(path))
    }
}

fn is_run_file(path: &Path) -> bool {
    path.extension()
        .is_some_and(|extension| extension.eq_ignore_ascii_case(RUN_FILE_EXTENSION))
}

/// Whether a path from a request names a plain local file or folder by its text alone, so that
/// nothing reaches the filesystem for one that does not: no network share or device prefix
/// (`grants::is_local`), no drive-relative path (`C:photo.tif`), no `:` after the drive (an
/// alternate data stream), no name ending in a dot or a space, and no reserved Windows device
/// name (`CON`, `NUL`, `COM1`, `LPT1`, …, also with an extension). Checked on every platform,
/// as the same request file can be read on either.
pub fn plain_path(text: &str) -> bool {
    if text.is_empty() || text.contains('\0') || !grants::is_local(text) {
        return false;
    }
    let rest = text.strip_prefix(r"\\?\").unwrap_or(text);
    let bytes = rest.as_bytes();
    let rest = if bytes.len() >= 2 && bytes[0].is_ascii_alphabetic() && bytes[1] == b':' {
        if !matches!(bytes.get(2), Some(b'\\' | b'/')) {
            return false;
        }
        &rest[2..]
    } else {
        rest
    };
    rest.split(['/', '\\'])
        .filter(|name| !name.is_empty() && *name != "." && *name != "..")
        .all(|name| {
            !name.contains(':') && !name.ends_with(['.', ' ']) && !reserved_device_name(name)
        })
}

fn reserved_device_name(name: &str) -> bool {
    let stem = name
        .split('.')
        .next()
        .unwrap_or_default()
        .trim_end_matches(' ')
        .to_uppercase();
    matches!(
        stem.as_str(),
        "CON" | "PRN" | "AUX" | "NUL" | "CONIN$" | "CONOUT$"
    ) || ["COM", "LPT"].iter().any(|prefix| {
        stem.strip_prefix(prefix).is_some_and(|number| {
            matches!(
                number,
                "0" | "1"
                    | "2"
                    | "3"
                    | "4"
                    | "5"
                    | "6"
                    | "7"
                    | "8"
                    | "9"
                    | "\u{b9}"
                    | "\u{b2}"
                    | "\u{b3}"
            )
        })
    })
}

/// The bytes of a run file, read once from one open file and never more than the limit: a
/// file that grows while it is read is refused like a large one.
fn read_run_file(path: &Path) -> Option<Vec<u8>> {
    use std::io::Read;
    let file = crate::regular_file::open(path).ok()?;
    let mut bytes = Vec::new();
    file.take(MAX_RUN_FILE_BYTES + 1)
        .read_to_end(&mut bytes)
        .ok()?;
    (bytes.len() as u64 <= MAX_RUN_FILE_BYTES).then_some(bytes)
}

/// The request a run file holds, as a request of its own. A file that cannot be read, is too
/// large, is not JSON, is of another version, or names too many files or folders asks for
/// nothing: LocalSR only comes to the front.
///
/// The version, the files and the token are read first; the other fields only with the token,
/// each on its own, so a field of the wrong type is ignored, not the request. Without the
/// plugin token (`policy`) only the files are added, as if they had been opened with
/// LocalSR: no recipe or preset, no output folder, no result file, no start
/// (`push_request_entry` says which files).
fn request_of_run_file(path: &Path, policy: &LaunchPolicy) -> LaunchIntent {
    let mut intent = LaunchIntent {
        from_request_file: true,
        ..LaunchIntent::default()
    };
    let Some(path_text) = path.to_str() else {
        return LaunchIntent::default();
    };
    if !plain_path(path_text) || !grants::is_local_volume(path) {
        return LaunchIntent::default();
    }
    let Some(stub) = read_run_file(path)
        .and_then(|bytes| serde_json::from_slice::<serde_json::Value>(&bytes).ok())
    else {
        return LaunchIntent::default();
    };
    if stub["version"].as_u64() != Some(1) {
        return LaunchIntent::default();
    }
    // One-use private reference stub: the OS file association only ever sees `request_ref`
    // (never `plugin_token`), while the authenticated request waits in private storage and is
    // atomically unlinked on first read.
    let (run, from_private_ref) = if let Some(reference) = stub["request_ref"].as_str() {
        let Some(requests_dir) = policy.plugin_requests_dir.as_deref() else {
            return LaunchIntent::default();
        };
        let Some(private_bytes) = crate::plugin_token::consume_private_request(
            requests_dir,
            reference,
            MAX_RUN_FILE_BYTES,
        ) else {
            return LaunchIntent::default();
        };
        let Ok(private_run) = serde_json::from_slice::<serde_json::Value>(&private_bytes) else {
            return LaunchIntent::default();
        };
        if private_run["version"].as_u64() != Some(1) {
            return LaunchIntent::default();
        }
        (private_run, true)
    } else {
        (stub, false)
    };
    let Some(entries) = run["files"].as_array() else {
        return LaunchIntent::default();
    };
    if entries.len() > MAX_RUN_FILE_ENTRIES {
        return LaunchIntent::default();
    }
    // A file is a path, or an object with the path and the folder its result goes to.
    let mut has_malformed_output_dir = false;
    let entries: Vec<(Option<&str>, Option<&str>)> = entries
        .iter()
        .map(|entry| match entry {
            serde_json::Value::String(path) => (Some(path.as_str()), None),
            other => {
                if let Some(dir_val) = other.get("output_dir").filter(|v| !v.is_null()) {
                    if !dir_val.is_string() {
                        has_malformed_output_dir = true;
                    }
                }
                (other["path"].as_str(), other["output_dir"].as_str())
            }
        })
        .collect();
    // Relative paths in the file are relative to the file, not to the working directory.
    let base = path.parent().unwrap_or_else(|| Path::new("."));
    if !policy.trusts(run["plugin_token"].as_str()) {
        if from_private_ref {
            return LaunchIntent::default();
        }
        // Unsigned run file: collect validated candidate photo paths with ZERO filesystem I/O
        // (no metadata, no grants, no probing) until the user explicitly approves them.
        intent.untrusted_run_file = true;
        for (file, _) in &entries {
            if let Some(file) = file {
                push_request_entry(&mut intent, file, base);
            }
        }
        if !intent.files.is_empty() {
            intent.untrusted_request_id = Some(uuid::Uuid::new_v4().to_string());
        }
        return intent;
    }
    if has_malformed_output_dir {
        return LaunchIntent::refusal(
            "LocalSR refused a malformed output folder. Nothing from this request was added."
                .into(),
        );
    }
    let folders: HashSet<&str> = entries
        .iter()
        .filter_map(|(_, folder)| *folder)
        .chain(run["output_dir"].as_str())
        .collect();
    if folders.len() > MAX_RUN_FILE_FOLDERS {
        return LaunchIntent::default();
    }
    // A folder LocalSR refuses refuses the request: its results must not go elsewhere.
    for folder in &folders {
        if output_folder(folder, base, policy).is_none() {
            return LaunchIntent::refusal(refused_folder(folder));
        }
    }
    for (file, folder) in &entries {
        let Some(file) = file.and_then(|file| push_request_entry(&mut intent, file, base)) else {
            continue;
        };
        if let Some(folder) = folder.and_then(|folder| output_folder(folder, base, policy)) {
            intent.output_dirs.insert(file, folder);
        }
    }
    // A request none of whose files can be used asks for nothing: it must not start or
    // set up what is selected now.
    if intent.files.is_empty() {
        return LaunchIntent::default();
    }
    if let Some(preset) = run["preset"].as_str() {
        set_preset(&mut intent, preset);
    }
    if let Some(recipe) = run["recipe"].as_str() {
        set_recipe(&mut intent, recipe);
    }
    if let Some(session_id) = run["session_id"].as_str() {
        set_session_id(&mut intent, session_id);
    }
    if let Some(result_value) = run.get("result_file").filter(|value| !value.is_null()) {
        let Some(result_file) = result_value.as_str() else {
            return LaunchIntent::refusal(
                "LocalSR refused a malformed progress report location. Nothing from this request was added."
                    .into(),
            );
        };
        if !result_file.trim().is_empty() {
            set_result_file(&mut intent, result_file, base, policy);
            if intent.result_file.is_none() {
                return LaunchIntent::refusal(format!(
                    "LocalSR refused the progress report location \"{result_file}\". Nothing from this request was added."
                ));
            }
        }
    }
    if let Some(folder_value) = run.get("output_dir").filter(|value| !value.is_null()) {
        let Some(folder) = folder_value.as_str() else {
            return LaunchIntent::refusal(
                "LocalSR refused a malformed output folder. Nothing from this request was added."
                    .into(),
            );
        };
        if let Some(folder) = output_folder(folder, base, policy) {
            intent.output_dir = Some(folder);
        }
    }
    intent.auto_start = run["auto_start"].as_bool().unwrap_or(false);
    intent
}

/// Why a signed request is refused for one of its output folders.
pub fn refused_folder(folder: &str) -> String {
    format!(
        "A plugin asked LocalSR to save results in {folder}, a folder LocalSR does not write to \
         (a network or device path, the home folder, a hidden or a system folder). Nothing from \
         this request was added. Choose another folder in the plugin."
    )
}

/// A file named in a run file: a plain local path (`plain_path`, no `..`, non-remote drive) to a
/// photo (by its extension), never a folder.
///
/// For unsigned requests (`intent.untrusted_run_file`), NO filesystem I/O occurs here at all:
/// candidate paths are held for explicit user approval before any stat, grant, or probe.
/// For trusted requests, parent locality is checked without following symlinks onto remote
/// volumes before verifying the entry is not a directory.
fn push_request_entry(intent: &mut LaunchIntent, value: &str, base: &Path) -> Option<String> {
    if has_parent_traversal(value) || !plain_path(value) {
        return None;
    }
    let path = absolute_utf8(value, base)?;
    let path_text = path.to_str()?;
    if has_parent_traversal(path_text)
        || !plain_path(path_text)
        || !grants::is_not_remote_drive(&path)
    {
        return None;
    }
    if crate::commands::media_kind(&path) != Some("image") {
        return None;
    }
    if intent.untrusted_run_file {
        // Zero target filesystem I/O before user consent.
        return push_plain_file(intent, value, base);
    }
    // Check volume locality and non-linked parent before touching the target entry.
    if !grants::is_local_volume(&path) {
        return None;
    }
    if let Some(parent) = path.parent() {
        if std::fs::symlink_metadata(parent).is_ok()
            && crate::verified_dir::VerifiedDirHandle::open_existing(parent).is_err()
        {
            // A linked parent is only accepted if its canonical target stays on a local volume.
            let resolved_parent = std::fs::canonicalize(parent).ok()?;
            if !grants::is_local_volume(&resolved_parent) {
                return None;
            }
        }
    }
    let usable = match std::fs::symlink_metadata(&path) {
        Ok(meta) if meta.file_type().is_symlink() => std::fs::canonicalize(&path)
            .is_ok_and(|resolved| grants::is_local_volume(&resolved) && resolved.is_file()),
        Ok(meta) => meta.is_file(),
        Err(_) => true,
    };
    if !usable {
        return None;
    }
    push_plain_file(intent, value, base)
}

/// The requests for files the system opened with LocalSR (macOS hands them over as events,
/// without arguments): the plain files together, each run file on its own. Non-UTF-8 paths are
/// rejected rather than mangled with replacement characters.
#[cfg(any(target_os = "macos", all(test, unix)))]
pub fn intents_for_opened_paths(paths: &[PathBuf], policy: &LaunchPolicy) -> Vec<LaunchIntent> {
    let mut parsed = ParsedLaunch::default();
    for path in paths {
        let Some(text) = path.to_str() else {
            continue;
        };
        push_file(&mut parsed, text, Path::new("/"), policy);
    }
    parsed.intents()
}

fn push_file(parsed: &mut ParsedLaunch, value: &str, cwd: &Path, policy: &LaunchPolicy) {
    let Some(path) = absolute_utf8(value, cwd) else {
        return;
    };
    if is_run_file(&path) {
        parsed.requests.push(request_of_run_file(&path, policy));
    } else {
        push_plain_file(&mut parsed.intent, value, cwd);
    }
}

/// Add one file to the request; its absolute path, or `None` when it was not added.
fn push_plain_file(intent: &mut LaunchIntent, value: &str, cwd: &Path) -> Option<String> {
    if intent.files.len() >= 10_000 || value.trim().is_empty() {
        return None;
    }
    let path = absolute_utf8(value, cwd)?;
    let file = path.to_str()?.to_owned();
    intent.files.push(file.clone());
    Some(file)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_files_presets_recipes_and_auto_start_without_treating_flags_as_files() {
        let parsed = parse_arguments(
            &[
                "image.png".into(),
                "--preset".into(),
                "quick".into(),
                "--auto-start".into(),
                "--unknown".into(),
                "--recipe".into(),
                "Portraits".into(),
                "clip.mp4".into(),
            ],
            Path::new("/work"),
            &LaunchPolicy::default(),
        );

        assert_eq!(
            parsed.intent.files,
            vec![
                Path::new("/work")
                    .join("image.png")
                    .to_string_lossy()
                    .into_owned(),
                Path::new("/work")
                    .join("clip.mp4")
                    .to_string_lossy()
                    .into_owned(),
            ]
        );
        assert_eq!(parsed.intent.preset.as_deref(), Some("quick"));
        assert_eq!(parsed.intent.recipe.as_deref(), Some("Portraits"));
        assert!(parsed.intent.auto_start);
    }

    #[test]
    fn recognizes_explicit_integration_and_smoke_commands() {
        let parsed = parse_arguments(
            &[
                "--install-integrations".into(),
                "--smoke-test".into(),
                "--headless-smoke-test".into(),
            ],
            Path::new("/"),
            &LaunchPolicy::default(),
        );
        assert_eq!(parsed.action, ImmediateAction::InstallIntegrations);
        assert!(parsed.smoke_test);
        assert!(parsed.headless_smoke_test);
    }

    /// The paths in these cases are Unix paths: a Windows path needs a drive letter.
    #[cfg(unix)]
    mod run_requests {
        use super::*;

        const TOKEN: &str = "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef";

        fn strings(values: &[&str]) -> Vec<String> {
            values.iter().map(|value| (*value).to_owned()).collect()
        }

        /// The policy of a profile whose token is `TOKEN`, whose home is `/Users/me`, and
        /// whose temporary folders are the system's and `/tmp`.
        fn trusted() -> LaunchPolicy {
            let mut policy = LaunchPolicy::current(Some(PluginToken::for_test(TOKEN)));
            policy.home = vec![PathBuf::from("/Users/me")];
            policy.temp.push(PathBuf::from("/tmp"));
            policy
        }

        fn parse(arguments: &[String], cwd: &str) -> ParsedLaunch {
            parse_arguments(arguments, Path::new(cwd), &trusted())
        }

        /// The one request of a launch that opened one run file (empty when it asked nothing).
        fn request(parsed: ParsedLaunch) -> LaunchIntent {
            assert!(parsed.intent.is_empty(), "{:?}", parsed.intent);
            assert_eq!(parsed.requests.len(), 1);
            parsed.requests.into_iter().next().unwrap()
        }

        fn request_of(run: &str) -> LaunchIntent {
            request(parse(&[run.to_owned()], "/"))
        }

        fn write_run_file(directory: &Path, name: &str, contents: &str) -> String {
            let path = directory.join(name);
            std::fs::write(&path, contents).unwrap();
            path.to_string_lossy().into_owned()
        }

        /// A run file with the token and `fields` (a JSON object's inside, after a comma).
        fn trusted_run(directory: &Path, name: &str, fields: &str) -> String {
            write_run_file(
                directory,
                name,
                &format!(r#"{{"version":1,"plugin_token":"{TOKEN}",{fields}}}"#),
            )
        }

        fn photo(directory: &Path, name: &str) -> String {
            let path = directory.join(name);
            std::fs::create_dir_all(path.parent().unwrap()).unwrap();
            std::fs::write(&path, b"x").unwrap();
            path.to_string_lossy().into_owned()
        }

        fn trusted_intent(files: &[&str]) -> LaunchIntent {
            LaunchIntent {
                files: files.iter().map(|file| (*file).to_owned()).collect(),
                from_request_file: true,
                ..LaunchIntent::default()
            }
        }

        #[test]
        fn result_file_and_output_dir_arguments_are_made_absolute() {
            let parsed = parse(
                &strings(&[
                    "--result-file",
                    "done.localsr-result.json",
                    "--output-dir",
                    "/Users/me/results",
                    "a.tif",
                ]),
                "/work",
            );
            assert_eq!(
                parsed.intent.result_file.as_deref(),
                Some("/work/done.localsr-result.json")
            );
            assert_eq!(
                parsed.intent.output_dir.as_deref(),
                Some("/Users/me/results")
            );
            assert_eq!(parsed.intent.files.len(), 1);
        }

        #[test]
        fn a_result_file_must_have_the_name_the_host_may_overwrite() {
            for name in [
                "/tmp/.zshrc",
                "/tmp/report.json",
                "/tmp/.localsr-result.json",
                "/tmp/a.localsr-result.json.bak",
            ] {
                let parsed = parse(&strings(&["--result-file", name]), "/");
                assert_eq!(parsed.intent.result_file, None, "{name}");
            }
            let parsed = parse(
                &strings(&["--result-file", "/tmp/A.LocalSR-Result.JSON"]),
                "/",
            );
            assert!(parsed.intent.result_file.is_some());
        }

        #[test]
        fn a_missing_value_after_the_new_flags_is_ignored_like_the_old_ones() {
            let parsed = parse(&strings(&["a.png", "--output-dir"]), "/w");
            assert_eq!(parsed.intent.output_dir, None);
            assert_eq!(parsed.intent.files.len(), 1);
            let parsed = parse(&strings(&["--result-file"]), "/w");
            assert!(parsed.intents().is_empty());
        }

        #[test]
        fn the_new_fields_make_an_intent_non_empty() {
            for arguments in [
                ["--result-file", "/tmp/x.localsr-result.json"],
                ["--output-dir", "/Users/me/out"],
            ] {
                let parsed = parse(&strings(&arguments), "/");
                assert!(!parsed.intent.is_empty(), "{arguments:?}");
            }
        }

        #[test]
        fn a_run_file_with_the_token_carries_the_whole_request() {
            let folder = tempfile::tempdir().unwrap();
            let run = trusted_run(
                folder.path(),
                "job.localsr-run",
                r#""files":["/photos/a b.tif","rel/c.tif"],"preset":"BEST",
                "recipe":" Portraits ","auto_start":true,
                "result_file":"out.localsr-result.json","output_dir":"results","future":1"#,
            );
            let parsed = parse(&[run], "/elsewhere");
            let base = folder.path();
            assert_eq!(parsed.action, ImmediateAction::Run);
            assert_eq!(
                request(parsed),
                LaunchIntent {
                    files: vec![
                        "/photos/a b.tif".to_owned(),
                        base.join("rel/c.tif").to_string_lossy().into_owned(),
                    ],
                    preset: Some("best".into()),
                    recipe: Some("Portraits".into()),
                    auto_start: true,
                    result_file: Some(
                        base.join("out.localsr-result.json")
                            .to_string_lossy()
                            .into_owned()
                    ),
                    result_file_base: Some(base.to_string_lossy().into_owned()),
                    output_dir: Some(base.join("results").to_string_lossy().into_owned()),
                    ..trusted_intent(&[])
                }
            );
        }

        /// A downloaded run file cannot traverse parents or probe disk before user consent;
        /// privileged fields are stripped and a pending approval id is issued.
        #[test]
        fn a_run_file_without_the_token_only_adds_its_files() {
            let home = tempfile::tempdir().unwrap();
            let downloads = home.path().join("Downloads");
            std::fs::create_dir(&downloads).unwrap();
            photo(home.path(), "Pictures/a.tif");
            photo(&downloads, "b.tif");
            let fields = r#""files":["../Pictures/a.tif",{"path":"b.tif","output_dir":"../Dropbox/Shared"},"missing.tif"],
                "preset":"best","recipe":"Portraits","auto_start":true,
                "result_file":"r.localsr-result.json","output_dir":"../Dropbox/Shared""#;
            let cases = [
                write_run_file(
                    &downloads,
                    "none.localsr-run",
                    &format!(r#"{{"version":1,{fields}}}"#),
                ),
                write_run_file(
                    &downloads,
                    "wrong.localsr-run",
                    &format!(
                        r#"{{"version":1,"plugin_token":"{}",{fields}}}"#,
                        TOKEN.replace('0', "1")
                    ),
                ),
                write_run_file(
                    &downloads,
                    "short.localsr-run",
                    &format!(r#"{{"version":1,"plugin_token":"0123",{fields}}}"#),
                ),
                // A token of the wrong type, and privileged fields of the wrong type.
                write_run_file(
                    &downloads,
                    "typed.localsr-run",
                    r#"{"version":1,"plugin_token":7,"files":["../Pictures/a.tif",{"path":"b.tif","output_dir":3},"missing.tif"],
                    "auto_start":"yes","preset":["best"],"result_file":{}}"#,
                ),
            ];
            for run in cases {
                let mut got = request_of(&run);
                assert!(got.untrusted_request_id.take().is_some(), "{run}");
                assert_eq!(
                    got,
                    LaunchIntent {
                        // `../Pictures/a.tif` is refused before any filesystem access;
                        // `missing.tif` is kept unprobed until the user explicitly approves.
                        files: vec![
                            downloads.join("b.tif").to_string_lossy().into_owned(),
                            downloads.join("missing.tif").to_string_lossy().into_owned(),
                        ],
                        untrusted_run_file: true,
                        ..trusted_intent(&[])
                    },
                    "{run}"
                );
            }
        }

        #[test]
        fn an_unsigned_request_whose_files_cannot_be_added_still_says_so() {
            let folder = tempfile::tempdir().unwrap();
            let run = write_run_file(
                folder.path(),
                "x.localsr-run",
                r#"{"version":1,"files":["../escape.tif","document.pdf"],"auto_start":true}"#,
            );
            let intent = request_of(&run);
            assert!(intent.files.is_empty());
            assert!(intent.untrusted_run_file);
            assert!(intent.untrusted_request_id.is_none());
            assert!(!intent.is_empty());
        }

        #[test]
        fn private_request_ref_consumes_once_and_keeps_token_out_of_associated_file() {
            let folder = tempfile::tempdir().unwrap();
            let requests_dir = crate::plugin_token::ensure_requests_dir(folder.path()).unwrap();
            let req_id = "0123456789abcdef0123456789abcdef";
            let private_path = requests_dir.join(format!("{req_id}.json"));
            let result_file = folder.path().join("progress.localsr-result.json");
            let out_dir = folder.path().join("results");
            let private_body = format!(
                r#"{{"version":1,"plugin_token":"{TOKEN}","session_id":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","files":["/photos/a.tif"],"auto_start":true,"preset":"best","result_file":{},"output_dir":{}}}"#,
                serde_json::to_string(&result_file.to_string_lossy().into_owned()).unwrap(),
                serde_json::to_string(&out_dir.to_string_lossy().into_owned()).unwrap(),
            );
            std::fs::write(&private_path, private_body).unwrap();
            #[cfg(unix)]
            {
                use std::os::unix::fs::PermissionsExt;
                std::fs::set_permissions(&private_path, std::fs::Permissions::from_mode(0o600))
                    .unwrap();
            }
            let stub = write_run_file(
                folder.path(),
                "stub.localsr-run",
                &format!(r#"{{"version":1,"request_ref":"{req_id}"}}"#),
            );
            let mut policy = trusted();
            policy.plugin_requests_dir = Some(requests_dir.clone());
            policy.home = vec![folder.path().to_path_buf()];
            policy.temp = vec![folder.path().to_path_buf()];

            let first = request(parse_arguments(
                std::slice::from_ref(&stub),
                Path::new("/"),
                &policy,
            ));
            assert!(!first.untrusted_run_file);
            assert!(first.auto_start);
            assert_eq!(
                first.session_id.as_deref(),
                Some("aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa")
            );
            assert_eq!(first.files, vec!["/photos/a.tif"]);
            assert!(
                !private_path.exists(),
                "private request must be unlinked on first read"
            );

            // Replaying the associated stub file yields nothing because the private request is gone.
            let replay = request(parse_arguments(&[stub], Path::new("/"), &policy));
            assert!(replay.is_empty());
        }

        #[cfg(unix)]
        #[test]
        fn invalid_utf8_os_arguments_are_rejected_without_lossy_replacement() {
            use std::ffi::OsString;
            use std::os::unix::ffi::OsStringExt;
            let bad = OsString::from_vec(vec![
                b'/', b't', b'm', b'p', b'/', 0xff, b'.', b'p', b'n', b'g',
            ]);
            let parsed = parse_os_arguments([bad.clone()], Path::new("/"), &trusted());
            assert!(parsed.intent.files.is_empty());
            assert!(intents_for_opened_paths(&[bad.into()], &trusted()).is_empty());
        }

        #[test]
        fn a_profile_without_a_token_trusts_no_run_file() {
            let folder = tempfile::tempdir().unwrap();
            let file = photo(folder.path(), "a.tif");
            let run = trusted_run(
                folder.path(),
                "job.localsr-run",
                &format!(r#""files":[{}],"auto_start":true"#, serde_json::json!(file)),
            );
            let mut policy = trusted();
            policy.token = None;
            let intent = request(parse_arguments(&[run], Path::new("/"), &policy));
            assert!(intent.untrusted_run_file);
            assert!(!intent.auto_start);
        }

        #[test]
        fn each_run_file_is_a_request_of_its_own_and_never_joins_the_command_line() {
            let folder = tempfile::tempdir().unwrap();
            let a = trusted_run(
                folder.path(),
                "a.localsr-run",
                r#""files":["/p/a.tif"],"auto_start":true,"output_dir":"/Users/me/A""#,
            );
            let b = trusted_run(folder.path(), "b.localsr-run", r#""files":["/p/b.tif"]"#);
            let unsigned = write_run_file(
                folder.path(),
                "c.localsr-run",
                &format!(
                    r#"{{"version":1,"files":[{}]}}"#,
                    serde_json::json!(photo(folder.path(), "c.tif"))
                ),
            );
            let parsed = parse(
                &[
                    "--auto-start".into(),
                    "--output-dir".into(),
                    "/Users/me/CLI".into(),
                    a,
                    b,
                    unsigned,
                    "/p/d.tif".into(),
                ],
                "/",
            );
            assert_eq!(parsed.intent.files, ["/p/d.tif"]);
            assert!(parsed.intent.auto_start);
            let requests = parsed.requests;
            assert_eq!(requests.len(), 3);
            assert_eq!(requests[0].files, ["/p/a.tif"]);
            assert!(requests[0].auto_start);
            assert_eq!(requests[0].output_dir.as_deref(), Some("/Users/me/A"));
            assert_eq!(requests[1], trusted_intent(&["/p/b.tif"]));
            assert!(requests[2].untrusted_run_file && !requests[2].auto_start);
            assert_eq!(requests[2].output_dir, None);
        }

        #[test]
        fn network_and_device_paths_are_dropped_everywhere_in_a_run_file() {
            let folder = tempfile::tempdir().unwrap();
            let run = trusted_run(
                folder.path(),
                "net.localsr-run",
                r#""files":["//server/share/a.tif","\\\\server\\share\\b.tif","//./pipe/x.tif","/p/c.tif"],
                "auto_start":true"#,
            );
            let intent = request_of(&run);
            assert_eq!(intent.files, ["/p/c.tif"]);
            assert_eq!(intent.result_file, None);
            // A result_file or output folder on a share refuses the entire signed request so a
            // plugin never auto-starts without its required report or output destination.
            for fields in [
                r#""files":["/p/c.tif"],"result_file":"//server/share/x.localsr-result.json","auto_start":true"#,
                r#""files":[{"path":"/p/c.tif","output_dir":"//server/share/out"}]"#,
                r#""files":["/p/c.tif"],"output_dir":"\\\\?\\UNC\\server\\share\\out""#,
            ] {
                let run = trusted_run(folder.path(), "share.localsr-run", fields);
                let refused = request_of(&run);
                assert!(refused.refused.is_some(), "{fields}");
                assert!(!refused.auto_start, "{fields}");
                assert_eq!(refused.result_file, None, "{fields}");
            }

            // A run file that is itself on a share is not read at all.
            assert!(request_of("//server/share/job.localsr-run").is_empty());
        }

        #[test]
        fn device_names_drive_relative_paths_streams_and_trailing_dots_are_refused() {
            for refused in [
                "NUL.tif",
                "con",
                "Aux.png",
                "COM1.jpg",
                "lpt9.tif",
                "com\u{b9}.tif",
                "nul .tif",
                "C:foo.tif",
                "a.tif:stream",
                "/p/a.tif:Zone.Identifier",
                "dir. /c.tif",
                "d.tif ",
                "e.tif.",
                r"\\.\pipe\x",
                r"\\?\UNC\server\share\a.tif",
                "/p/a\0.tif",
            ] {
                assert!(!plain_path(refused), "{refused:?}");
            }
            for allowed in [
                "/Users/me/a.tif",
                "../Pictures/a.tif",
                "./a.tif",
                r"C:\Photos\a.tif",
                "C:/Photos/a.tif",
                r"\\?\C:\Photos\a.tif",
                "/p/console.tif",
                "/p/COM10.tif",
                "/p/NULL.tif",
                "/p/.hidden.tif",
            ] {
                assert!(plain_path(allowed), "{allowed:?}");
            }
            let folder = tempfile::tempdir().unwrap();
            let run = trusted_run(
                folder.path(),
                "p1.localsr-run",
                r#""files":["NUL.tif","con","COM1.jpg","C:foo.tif","a.tif:stream","dir. /c.tif","d.tif ",
                    "/p/ok.tif"]"#,
            );
            let intent = request_of(&run);
            assert_eq!(intent.files, ["/p/ok.tif"]);
            assert_eq!(intent.result_file, None);
            let bad_report = trusted_run(
                folder.path(),
                "p2.localsr-run",
                r#""files":["/p/ok.tif"],"result_file":"nul.localsr-result.json""#,
            );
            let refused = request_of(&bad_report);
            assert!(refused.refused.is_some());
            assert_eq!(refused.result_file, None);
        }

        #[test]
        fn a_folder_in_a_run_file_is_not_added() {
            let folder = tempfile::tempdir().unwrap();
            for run in [
                trusted_run(folder.path(), "t.localsr-run", r#""files":["/","."]"#),
                write_run_file(
                    folder.path(),
                    "u.localsr-run",
                    r#"{"version":1,"files":["/","."]}"#,
                ),
            ] {
                assert!(request_of(&run).files.is_empty(), "{run}");
            }
        }

        /// The request's files are granted one by one: one that has become a folder since
        /// grants nothing below it.
        #[test]
        fn a_request_entry_that_becomes_a_folder_grants_nothing_inside_it() {
            let folder = tempfile::tempdir().unwrap();
            let root = std::fs::canonicalize(folder.path()).unwrap();
            let entry = photo(&root, "photo.tif");
            let run = write_run_file(
                &root,
                "p6.localsr-run",
                &format!(r#"{{"version":1,"files":[{}]}}"#, serde_json::json!(entry)),
            );
            let intent = request_of(&run);
            assert!(intent.from_request_file);
            std::fs::remove_file(&entry).unwrap();
            std::fs::create_dir(&entry).unwrap();
            let secret = Path::new(&entry).join("secret.png");
            std::fs::write(&secret, b"x").unwrap();
            let registry = crate::grants::GrantRegistry::default();
            registry.grant_media_files(&intent.files);
            assert!(registry.check_media_input(&secret).is_err());
            assert!(registry.check_media_folder(Path::new(&entry)).is_err());
        }

        #[test]
        fn a_signed_request_none_of_whose_files_can_be_used_asks_for_nothing() {
            let folder = tempfile::tempdir().unwrap();
            let run = trusted_run(
                folder.path(),
                "p10.localsr-run",
                r#""files":["//server/share/a.tif","/"],"auto_start":true,"preset":"best""#,
            );
            assert!(request_of(&run).is_empty());
            let parsed = parse(&[run], "/");
            assert!(parsed.intents().is_empty());
        }

        #[test]
        fn a_result_file_goes_only_beside_the_run_file_or_in_the_temporary_folder() {
            let folder = tempfile::tempdir().unwrap();
            let temp_root = tempfile::tempdir().unwrap();
            // The run file's folder does not count as temporary here; only `temp_root` does
            // (a dedicated folder avoids colliding with `/tmp` on Linux, where `tempdir()` lives).
            let mut policy = trusted();
            policy.temp = vec![temp_root.path().to_path_buf()];
            let result_of = |value: &str| {
                let run = trusted_run(
                    folder.path(),
                    "r.localsr-run",
                    &format!(
                        r#""files":["/p/a.tif"],"result_file":{}"#,
                        serde_json::json!(value)
                    ),
                );
                request(parse_arguments(&[run], Path::new("/"), &policy)).result_file
            };
            let beside = folder.path().join("p.localsr-result.json");
            assert_eq!(
                result_of("p.localsr-result.json").as_deref(),
                Some(beside.to_string_lossy().as_ref())
            );
            let inside_temp = temp_root.path().join("LocalSR-1/p.localsr-result.json");
            let inside_temp_str = inside_temp.to_string_lossy().into_owned();
            assert_eq!(
                result_of(&inside_temp_str).as_deref(),
                Some(inside_temp_str.as_str())
            );
            let escaped_temp = format!(
                "{}/../Users/me/p.localsr-result.json",
                temp_root.path().to_string_lossy()
            );
            for refused in [
                "/Users/me/Documents/p.localsr-result.json",
                "../p.localsr-result.json",
                "sub/p.localsr-result.json",
                escaped_temp.as_str(),
            ] {
                assert_eq!(result_of(refused), None, "{refused}");
            }
        }

        #[test]
        fn root_home_hidden_and_system_folders_are_never_output_folders() {
            let policy = trusted();
            for refused in [
                "/",
                "/Users",
                "/Users/me",
                "/Users/me/.ssh",
                "/Users/me/Pictures/.hidden/x",
                "/Users/me/Pictures/../.ssh",
                "/etc",
                "/usr/local/share",
                "/System/Library",
                "/Library/LaunchDaemons",
                "/private/etc",
                "/var/db",
                "/Users/other/Pictures",
                "/home/other",
                "relative/folder",
                "//server/share/out",
            ] {
                assert!(
                    !usable_output_folder(Path::new(refused), &policy),
                    "{refused}"
                );
            }
            for allowed in [
                "/Users/me/Pictures/2026",
                "/Users/me/Pictures/LocalSR Results",
                "/Volumes/Photos/2026",
                "/mnt/disk/photos",
                "/tmp/LocalSR-1/results",
            ] {
                assert!(
                    usable_output_folder(Path::new(allowed), &policy),
                    "{allowed}"
                );
            }
            // The temporary folder may lie below a system folder (macOS: /var/folders).
            let temp = policy.temp[0].join("LocalSR-1").join("results");
            assert!(usable_output_folder(&temp, &policy), "{}", temp.display());
        }

        #[test]
        fn a_refused_output_folder_refuses_the_whole_request_with_a_reason() {
            let folder = tempfile::tempdir().unwrap();
            for (name, fields) in [
                (
                    "root",
                    r#""files":[{"path":"/p/a.tif","output_dir":"/"},"/p/b.tif"],"auto_start":true"#,
                ),
                (
                    "ssh",
                    r#""files":[{"path":"/p/a.tif","output_dir":"/Users/me/.ssh"}],"auto_start":true"#,
                ),
                (
                    "etc",
                    r#""files":["/p/a.tif"],"output_dir":"/etc","auto_start":true"#,
                ),
                (
                    "dot",
                    r#""files":["/p/a.tif"],"output_dir":"/Users/me/out.","auto_start":true"#,
                ),
                (
                    "share",
                    r#""files":["/p/a.tif"],"output_dir":"//server/share/out","auto_start":true"#,
                ),
            ] {
                let run = trusted_run(folder.path(), &format!("{name}.localsr-run"), fields);
                let intent = request_of(&run);
                assert!(intent.files.is_empty(), "{name}");
                assert!(!intent.auto_start, "{name}");
                assert!(
                    intent.output_dirs.is_empty() && intent.output_dir.is_none(),
                    "{name}"
                );
                assert!(
                    intent
                        .refused
                        .as_deref()
                        .is_some_and(|reason| reason.contains("does not write to")),
                    "{name}: {:?}",
                    intent.refused
                );
                assert!(!intent.is_empty(), "the window must hear about it");
            }
            let run = trusted_run(
                folder.path(),
                "ok.localsr-run",
                r#""files":[{"path":"/p/c.tif","output_dir":"/Users/me/Pictures"}],"auto_start":true"#,
            );
            let intent = request_of(&run);
            assert_eq!(intent.refused, None);
            assert_eq!(
                intent.output_dirs,
                BTreeMap::from([("/p/c.tif".to_owned(), "/Users/me/Pictures".to_owned())])
            );
        }

        #[test]
        fn a_request_names_photos_only() {
            let folder = tempfile::tempdir().unwrap();
            let video = photo(folder.path(), "clip.mp4");
            let text = photo(folder.path(), "notes.txt");
            let image = photo(folder.path(), "a.jpg");
            let run = write_run_file(
                folder.path(),
                "v.localsr-run",
                &serde_json::json!({ "version": 1, "files": [video, text, image] }).to_string(),
            );
            assert_eq!(request_of(&run).files, [image]);
        }

        #[test]
        fn a_fifo_in_place_of_a_run_file_is_refused_without_waiting() {
            let folder = tempfile::tempdir().unwrap();
            let fifo = folder.path().join("queued.localsr-run");
            let name = std::ffi::CString::new(fifo.to_str().unwrap()).unwrap();
            // SAFETY: a valid C string and mode; mkfifo has no other preconditions.
            assert_eq!(unsafe { libc::mkfifo(name.as_ptr(), 0o600) }, 0);
            let (send, receive) = std::sync::mpsc::channel();
            std::thread::spawn(move || {
                let _ = send.send(read_run_file(&fifo));
            });
            assert_eq!(
                receive.recv_timeout(std::time::Duration::from_secs(5)),
                Ok(None)
            );
        }

        #[test]
        fn a_run_file_with_too_many_files_or_folders_adds_nothing() {
            let folder = tempfile::tempdir().unwrap();
            let files: Vec<String> = (0..=MAX_RUN_FILE_ENTRIES)
                .map(|index| format!("/p/{index}.tif"))
                .collect();
            let run = trusted_run(
                folder.path(),
                "many.localsr-run",
                &format!(r#""files":{},"auto_start":true"#, serde_json::json!(files)),
            );
            assert!(request_of(&run).is_empty());
            let untrusted = write_run_file(
                folder.path(),
                "many-untrusted.localsr-run",
                &serde_json::json!({ "version": 1, "files": files }).to_string(),
            );
            assert!(request_of(&untrusted).is_empty());

            let folders: Vec<serde_json::Value> = (0..=MAX_RUN_FILE_FOLDERS)
                .map(|index| {
                    serde_json::json!({
                        "path": format!("/p/{index}.tif"),
                        "output_dir": format!("/Users/me/out/{index}"),
                    })
                })
                .collect();
            let run = trusted_run(
                folder.path(),
                "folders.localsr-run",
                &format!(
                    r#""files":{},"auto_start":true"#,
                    serde_json::json!(folders)
                ),
            );
            assert!(request_of(&run).is_empty());

            let enough: Vec<String> = (0..MAX_RUN_FILE_ENTRIES)
                .map(|index| format!("/p/{index}.tif"))
                .collect();
            let run = trusted_run(
                folder.path(),
                "enough.localsr-run",
                &format!(r#""files":{}"#, serde_json::json!(enough)),
            );
            assert_eq!(request_of(&run).files.len(), MAX_RUN_FILE_ENTRIES);
        }

        #[test]
        fn a_run_file_is_found_by_its_extension_in_any_case() {
            let folder = tempfile::tempdir().unwrap();
            let run = trusted_run(
                folder.path(),
                "JOB.LOCALSR-RUN",
                r#""files":["/p/a.png"],"auto_start":true"#,
            );
            let intent = request_of(&run);
            assert_eq!(intent.files, vec!["/p/a.png"]);
            assert!(intent.auto_start);
        }

        #[test]
        fn a_run_file_that_cannot_be_used_adds_nothing() {
            let folder = tempfile::tempdir().unwrap();
            let cases = [
                ("not-json.localsr-run", "this is not json".to_owned()),
                (
                    "v2.localsr-run",
                    format!(r#"{{"version":2,"plugin_token":"{TOKEN}","files":["/p/a.png"]}}"#),
                ),
                ("nover.localsr-run", r#"{"files":["/p/a.png"]}"#.into()),
                ("array.localsr-run", "[1,2]".into()),
                (
                    "nofiles.localsr-run",
                    format!(r#"{{"version":1,"plugin_token":"{TOKEN}","files":"/p/a.png"}}"#),
                ),
                (
                    "huge.localsr-run",
                    format!(
                        r#"{{"version":1,"files":["/p/a.png"],"pad":"{}"}}"#,
                        "x".repeat(usize::try_from(MAX_RUN_FILE_BYTES).unwrap())
                    ),
                ),
            ];
            for (name, contents) in cases {
                let run = write_run_file(folder.path(), name, &contents);
                assert!(request_of(&run).is_empty(), "{name}");
            }
            let missing = folder.path().join("gone.localsr-run");
            assert!(request_of(&missing.to_string_lossy()).is_empty());
        }

        #[test]
        fn a_run_file_is_read_up_to_the_limit_and_no_further() {
            let folder = tempfile::tempdir().unwrap();
            let exact = folder.path().join("exact");
            std::fs::write(
                &exact,
                vec![b' '; usize::try_from(MAX_RUN_FILE_BYTES).unwrap()],
            )
            .unwrap();
            assert_eq!(
                read_run_file(&exact).map(|bytes| bytes.len() as u64),
                Some(MAX_RUN_FILE_BYTES)
            );
            let over = folder.path().join("over");
            std::fs::write(
                &over,
                vec![b' '; usize::try_from(MAX_RUN_FILE_BYTES).unwrap() + 1],
            )
            .unwrap();
            assert_eq!(read_run_file(&over), None);
            // Not a regular file (a device that never ends): refused before reading.
            assert_eq!(read_run_file(Path::new("/dev/zero")), None);
        }

        #[test]
        fn a_run_file_cannot_name_another_run_file_or_a_foreign_result_file() {
            let folder = tempfile::tempdir().unwrap();
            let inner = trusted_run(
                folder.path(),
                "inner.localsr-run",
                r#""files":["/p/secret.png"],"auto_start":true"#,
            );
            let outer = trusted_run(
                folder.path(),
                "outer.localsr-run",
                &format!(
                    r#""files":[{}],"result_file":"/home/u/.profile""#,
                    serde_json::to_string(&inner).unwrap()
                ),
            );
            // The inner file is not read as a request, and it is no photo to add either: the
            // outer request asks for nothing.
            assert!(request_of(&outer).is_empty());
        }

        /// The example the plugins' tests also use (`integrations/contract`): the file the
        /// host reads is the file they write.
        #[test]
        fn the_example_run_file_of_the_plugins_is_read_as_documented() {
            let example = Path::new(env!("CARGO_MANIFEST_DIR"))
                .join("../../integrations/contract/example.localsr-run");
            assert_eq!(
                request_of(&example.to_string_lossy()),
                LaunchIntent {
                    preset: Some("best".into()),
                    recipe: None,
                    auto_start: true,
                    result_file: Some("/tmp/LocalSR-1/progress.localsr-result.json".into()),
                    result_file_base: example
                        .parent()
                        .map(|parent| parent.to_string_lossy().into_owned()),
                    output_dir: Some("/Users/me/Pictures/LocalSR Results".into()),
                    output_dirs: BTreeMap::from([(
                        "/tmp/LocalSR-1/IMG_0002.tif".to_owned(),
                        "/Users/me/Pictures/2026".to_owned()
                    )]),
                    ..trusted_intent(&[
                        "/Users/me/Pictures/2026/IMG_0001.tif",
                        "/tmp/LocalSR-1/IMG_0002.tif"
                    ])
                }
            );
        }

        #[test]
        fn files_opened_by_the_system_keep_each_run_file_apart() {
            let folder = tempfile::tempdir().unwrap();
            let run = trusted_run(
                folder.path(),
                "x.localsr-run",
                r#""files":["/p/a.png"],"auto_start":true"#,
            );
            let untrusted = write_run_file(
                folder.path(),
                "y.localsr-run",
                &format!(
                    r#"{{"version":1,"files":[{}],"auto_start":true}}"#,
                    serde_json::json!(photo(folder.path(), "c.png"))
                ),
            );
            let intents = intents_for_opened_paths(
                &[
                    PathBuf::from(run),
                    PathBuf::from("/p/b.png"),
                    PathBuf::from(untrusted),
                ],
                &trusted(),
            );
            assert_eq!(intents.len(), 3);
            assert_eq!(intents[0].files, vec!["/p/b.png"]);
            assert!(!intents[0].from_request_file);
            assert_eq!(intents[1].files, vec!["/p/a.png"]);
            assert!(intents[1].auto_start);
            assert!(intents[2].untrusted_run_file && !intents[2].auto_start);
        }

        #[test]
        fn signed_request_with_non_string_result_file_or_output_dir_is_refused() {
            let folder = tempfile::tempdir().unwrap();
            let photo_path = photo(folder.path(), "a.tif");
            for bad in [
                format!(
                    r#"{{"version":1,"plugin_token":"{TOKEN}","files":[{}],"result_file":{{}},"auto_start":true}}"#,
                    serde_json::json!(photo_path)
                ),
                format!(
                    r#"{{"version":1,"plugin_token":"{TOKEN}","files":[{}],"result_file":123,"auto_start":true}}"#,
                    serde_json::json!(photo_path)
                ),
                format!(
                    r#"{{"version":1,"plugin_token":"{TOKEN}","files":[{}],"output_dir":123,"auto_start":true}}"#,
                    serde_json::json!(photo_path)
                ),
                format!(
                    r#"{{"version":1,"plugin_token":"{TOKEN}","files":[{{"path":{},"output_dir":[]}}],"auto_start":true}}"#,
                    serde_json::json!(photo_path)
                ),
            ] {
                let run = write_run_file(folder.path(), "bad.localsr-run", &bad);
                let intent = request_of(&run);
                assert!(intent.refused.is_some(), "expected refusal for {bad}");
                assert!(intent.files.is_empty(), "expected no files for {bad}");
                assert!(!intent.auto_start, "expected no auto_start for {bad}");
            }
        }
    }

    #[cfg(windows)]
    #[test]
    fn windows_drives_system_folders_and_other_accounts_are_never_output_folders() {
        let policy = LaunchPolicy {
            token: None,
            // As named, and as `fs::canonicalize` writes it.
            home: vec![
                PathBuf::from(r"C:\Users\me"),
                PathBuf::from(r"\\?\C:\Users\me"),
            ],
            temp: vec![PathBuf::from(r"C:\Users\me\AppData\Local\Temp")],
            plugin_requests_dir: None,
        };
        for refused in [
            r"C:\",
            r"D:\",
            r"C:\Users",
            r"C:\Users\me",
            r"c:\users\ME",
            r"C:\Users\other\Pictures",
            r"C:\Windows\System32",
            r"C:\Program Files\LocalSR",
            r"C:\ProgramData\x",
            r"D:\$Recycle.Bin\x",
            r"\\server\share\out",
            r"\\?\UNC\server\share\out",
            r"\\.\pipe\x",
        ] {
            assert!(
                !usable_output_folder(Path::new(refused), &policy),
                "{refused}"
            );
        }
        for allowed in [
            r"C:\Users\me\Pictures\2026",
            r"c:\users\me\Pictures",
            r"D:\Photos\2026",
            r"C:\Photos",
            r"C:\Users\me\AppData\Local\Temp\LocalSR-1\results",
            r"\\?\C:\Users\me\Pictures",
        ] {
            assert!(
                usable_output_folder(Path::new(allowed), &policy),
                "{allowed}"
            );
        }
    }
}
