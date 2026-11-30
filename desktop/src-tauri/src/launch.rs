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
    /// The folder the results of this launch's files go to, instead of the output folder.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub output_dir: Option<String>,
    /// The same for single files (by the path in `files`); these win over `output_dir`.
    #[serde(default, skip_serializing_if = "BTreeMap::is_empty")]
    pub output_dirs: BTreeMap<String, String>,
    /// A run file without the plugin token was opened: only its files were added, and the
    /// window says so.
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub untrusted_run_file: bool,
    /// Set by the host when the launch's output folders wait for its own automatic start,
    /// which names this id (`StartBatchInput::launch_ids`); no other start uses them.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub launch_id: Option<String>,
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
    }
}

/// What run files and the folders of a launch are checked against
/// (`docs/design/adobe-plugins.md`, "Security").
#[derive(Clone, Debug, Default)]
pub struct LaunchPolicy {
    /// This profile's plugin token. A run file without it only adds its files.
    pub token: Option<PluginToken>,
    /// The home folder, as named and as resolved.
    pub home: Vec<PathBuf>,
    /// The system's temporary folder, as named and as resolved.
    pub temp: Vec<PathBuf>,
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
    if !path.is_absolute() || !grants::is_local(&path.to_string_lossy()) {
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

/// A file of a run file: its path, or its path and the folder its result goes to.
#[derive(Debug, Deserialize)]
#[serde(untagged)]
enum RunFileEntry {
    Path(String),
    WithFolder { path: String, output_dir: String },
}

impl RunFileEntry {
    fn path(&self) -> &str {
        match self {
            Self::Path(path) | Self::WithFolder { path, .. } => path,
        }
    }

    fn output_dir(&self) -> Option<&str> {
        match self {
            Self::Path(_) => None,
            Self::WithFolder { output_dir, .. } => Some(output_dir),
        }
    }
}

/// The content of a run file. Unknown fields are ignored, so a later version can add some.
#[derive(Debug, Default, Deserialize)]
struct RunFile {
    version: u32,
    #[serde(default)]
    files: Vec<RunFileEntry>,
    #[serde(default)]
    preset: Option<String>,
    #[serde(default)]
    recipe: Option<String>,
    #[serde(default)]
    auto_start: bool,
    #[serde(default)]
    result_file: Option<String>,
    #[serde(default)]
    output_dir: Option<String>,
    /// The profile's plugin token (`plugin_token.rs`), copied in by a plugin.
    #[serde(default)]
    plugin_token: Option<String>,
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
    pub intent: LaunchIntent,
    pub action: ImmediateAction,
    pub smoke_test: bool,
    pub headless_smoke_test: bool,
}

pub fn parse_os_arguments<I>(arguments: I, cwd: &Path, policy: &LaunchPolicy) -> ParsedLaunch
where
    I: IntoIterator<Item = OsString>,
{
    let values: Vec<String> = arguments
        .into_iter()
        .map(|value| value.to_string_lossy().into_owned())
        .collect();
    parse_arguments(&values, cwd, policy)
}

/// The request in a command line. The flags are trusted as the command line is (whoever
/// can start a program can do more than this); a run file among the arguments is trusted
/// only with the plugin token in `policy`. A launch that opened a run file without it never
/// starts by itself.
pub fn parse_arguments(arguments: &[String], cwd: &Path, policy: &LaunchPolicy) -> ParsedLaunch {
    let mut parsed = ParsedLaunch::default();
    let mut index = 0;
    let mut positional_only = false;
    while index < arguments.len() {
        let value = &arguments[index];
        if positional_only {
            push_file(&mut parsed.intent, value, cwd, policy);
        } else {
            match value.as_str() {
                "--" => positional_only = true,
                "--auto-start" => parsed.intent.auto_start = true,
                "--install-integrations" => parsed.action = ImmediateAction::InstallIntegrations,
                "--uninstall-integrations" => {
                    parsed.action = ImmediateAction::UninstallIntegrations
                }
                "--smoke-test" => parsed.smoke_test = true,
                "--headless-smoke-test" => parsed.headless_smoke_test = true,
                "--preset" if index + 1 < arguments.len() => {
                    index += 1;
                    set_preset(&mut parsed.intent, &arguments[index]);
                }
                "--recipe" if index + 1 < arguments.len() => {
                    index += 1;
                    set_recipe(&mut parsed.intent, &arguments[index]);
                }
                "--result-file" if index + 1 < arguments.len() => {
                    index += 1;
                    set_result_file(&mut parsed.intent, &arguments[index], cwd, policy);
                }
                "--output-dir" if index + 1 < arguments.len() => {
                    index += 1;
                    if let Some(folder) = output_folder(&arguments[index], cwd, policy) {
                        parsed.intent.output_dir = Some(folder);
                    }
                }
                value if value.starts_with('-') => {}
                value => push_file(&mut parsed.intent, value, cwd, policy),
            }
        }
        index += 1;
    }
    if parsed.intent.untrusted_run_file {
        parsed.intent.auto_start = false;
    }
    parsed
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

/// A result file: a local file named for it (`RESULT_FILE_SUFFIX`), in `base` itself (the
/// run file's folder, or the working folder of a command line) or in the temporary folder.
fn set_result_file(intent: &mut LaunchIntent, value: &str, base: &Path, policy: &LaunchPolicy) {
    if value.trim().is_empty() || !grants::is_local(value) {
        return;
    }
    let path = absolute(value, base);
    let named_for_it = path
        .file_name()
        .and_then(|name| name.to_str())
        .is_some_and(|name| {
            name.len() > RESULT_FILE_SUFFIX.len()
                && name.to_ascii_lowercase().ends_with(RESULT_FILE_SUFFIX)
        });
    let Some(folder) = path.parent().and_then(path_key) else {
        return;
    };
    let placed = path_key(base).is_some_and(|base| base == folder)
        || policy.temp.iter().any(|temp| is_inside(&folder, temp));
    if named_for_it && placed {
        intent.result_file = Some(path.to_string_lossy().into_owned());
    }
}

/// An output folder that passes `usable_output_folder`, made absolute against `base`.
fn output_folder(value: &str, base: &Path, policy: &LaunchPolicy) -> Option<String> {
    if value.trim().is_empty() || !grants::is_local(value) {
        return None;
    }
    let path = absolute(value, base);
    usable_output_folder(&path, policy).then(|| path.to_string_lossy().into_owned())
}

fn absolute(value: &str, base: &Path) -> PathBuf {
    let path = PathBuf::from(value);
    if path.is_absolute() {
        path
    } else {
        base.join(path)
    }
}

fn is_run_file(path: &Path) -> bool {
    path.extension()
        .is_some_and(|extension| extension.eq_ignore_ascii_case(RUN_FILE_EXTENSION))
}

/// Add what a run file asks for to `intent`. A file that cannot be read, is too large, is
/// not JSON, is of another version or names too many files or folders adds nothing: the
/// request is then empty, and LocalSR only comes to the front.
///
/// Without the plugin token (`policy`) only its files are added, as if they had been opened
/// with LocalSR: no recipe or preset, no output folder, no result file, no start. A network
/// or device path is dropped from its text, before anything touches it, and so is a folder.
fn apply_run_file(intent: &mut LaunchIntent, path: &Path, policy: &LaunchPolicy) {
    if !grants::is_local(&path.to_string_lossy()) {
        return;
    }
    let Ok(metadata) = std::fs::metadata(path) else {
        return;
    };
    if !metadata.is_file() || metadata.len() > MAX_RUN_FILE_BYTES {
        return;
    }
    let Ok(bytes) = std::fs::read(path) else {
        return;
    };
    let Ok(run) = serde_json::from_slice::<RunFile>(&bytes) else {
        return;
    };
    if run.version != 1 || run.files.len() > MAX_RUN_FILE_ENTRIES {
        return;
    }
    // Relative paths in the file are relative to the file, not to the working directory.
    let base = path.parent().unwrap_or_else(|| Path::new("."));
    if !policy.trusts(run.plugin_token.as_deref()) {
        intent.untrusted_run_file = true;
        for entry in &run.files {
            push_run_file_entry(intent, entry.path(), base);
        }
        return;
    }
    let folders: HashSet<&str> = run
        .files
        .iter()
        .filter_map(RunFileEntry::output_dir)
        .chain(run.output_dir.as_deref())
        .collect();
    if folders.len() > MAX_RUN_FILE_FOLDERS {
        return;
    }
    for entry in &run.files {
        let Some(file) = push_run_file_entry(intent, entry.path(), base) else {
            continue;
        };
        if let Some(folder) = entry
            .output_dir()
            .and_then(|folder| output_folder(folder, base, policy))
        {
            intent.output_dirs.insert(file, folder);
        }
    }
    if let Some(preset) = &run.preset {
        set_preset(intent, preset);
    }
    if let Some(recipe) = &run.recipe {
        set_recipe(intent, recipe);
    }
    if let Some(result_file) = &run.result_file {
        set_result_file(intent, result_file, base, policy);
    }
    if let Some(folder) = run
        .output_dir
        .as_deref()
        .and_then(|folder| output_folder(folder, base, policy))
    {
        intent.output_dir = Some(folder);
    }
    intent.auto_start |= run.auto_start;
}

/// A file named in a run file: a local path that is not a folder.
fn push_run_file_entry(intent: &mut LaunchIntent, value: &str, base: &Path) -> Option<String> {
    if !grants::is_local(value) || absolute(value, base).is_dir() {
        return None;
    }
    push_plain_file(intent, value, base)
}

/// The request for files the system opened with LocalSR (macOS hands them over as events,
/// without arguments).
#[cfg(any(target_os = "macos", test))]
pub fn intent_for_opened_paths(paths: &[PathBuf], policy: &LaunchPolicy) -> LaunchIntent {
    let mut intent = LaunchIntent::default();
    for path in paths {
        push_file(&mut intent, &path.to_string_lossy(), Path::new("/"), policy);
    }
    if intent.untrusted_run_file {
        intent.auto_start = false;
    }
    intent
}

fn push_file(intent: &mut LaunchIntent, value: &str, cwd: &Path, policy: &LaunchPolicy) {
    let path = absolute(value, cwd);
    if is_run_file(&path) {
        apply_run_file(intent, &path, policy);
    } else {
        push_plain_file(intent, value, cwd);
    }
}

/// Add one file to the request; its absolute path, or `None` when it was not added.
fn push_plain_file(intent: &mut LaunchIntent, value: &str, cwd: &Path) -> Option<String> {
    if intent.files.len() >= 10_000 || value.trim().is_empty() {
        return None;
    }
    let file = absolute(value, cwd).to_string_lossy().into_owned();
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
            assert!(parsed.intent.is_empty());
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
            assert_eq!(
                parsed.intent,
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
                    output_dir: Some(base.join("results").to_string_lossy().into_owned()),
                    ..LaunchIntent::default()
                }
            );
            assert_eq!(parsed.action, ImmediateAction::Run);
        }

        /// A downloaded run file names the user's own folders relative to Downloads.
        #[test]
        fn a_run_file_without_the_token_only_adds_its_files() {
            let folder = tempfile::tempdir().unwrap();
            let fields = r#""files":["../Pictures/a.tif",{"path":"b.tif","output_dir":"../Dropbox/Shared"}],
                "preset":"best","recipe":"Portraits","auto_start":true,
                "result_file":"r.localsr-result.json","output_dir":"../Dropbox/Shared""#;
            let cases = [
                write_run_file(
                    folder.path(),
                    "none.localsr-run",
                    &format!(r#"{{"version":1,{fields}}}"#),
                ),
                write_run_file(
                    folder.path(),
                    "wrong.localsr-run",
                    &format!(
                        r#"{{"version":1,"plugin_token":"{}",{fields}}}"#,
                        TOKEN.replace('0', "1")
                    ),
                ),
                write_run_file(
                    folder.path(),
                    "short.localsr-run",
                    &format!(r#"{{"version":1,"plugin_token":"0123",{fields}}}"#),
                ),
            ];
            for run in cases {
                let parsed = parse(std::slice::from_ref(&run), "/");
                let base = folder.path();
                assert_eq!(
                    parsed.intent,
                    LaunchIntent {
                        files: vec![
                            base.join("../Pictures/a.tif")
                                .to_string_lossy()
                                .into_owned(),
                            base.join("b.tif").to_string_lossy().into_owned(),
                        ],
                        untrusted_run_file: true,
                        ..LaunchIntent::default()
                    },
                    "{run}"
                );
            }
        }

        #[test]
        fn a_profile_without_a_token_trusts_no_run_file() {
            let folder = tempfile::tempdir().unwrap();
            let run = trusted_run(
                folder.path(),
                "job.localsr-run",
                r#""files":["/p/a.tif"],"auto_start":true"#,
            );
            let mut policy = trusted();
            policy.token = None;
            let parsed = parse_arguments(&[run], Path::new("/"), &policy);
            assert!(parsed.intent.untrusted_run_file);
            assert!(!parsed.intent.auto_start);
        }

        #[test]
        fn a_run_file_without_the_token_also_stops_a_start_asked_for_on_the_command_line() {
            let folder = tempfile::tempdir().unwrap();
            let run = write_run_file(
                folder.path(),
                "x.localsr-run",
                r#"{"version":1,"files":["/p/a.tif"]}"#,
            );
            let parsed = parse(&["--auto-start".into(), run, "/p/b.tif".into()], "/");
            assert_eq!(parsed.intent.files, ["/p/a.tif", "/p/b.tif"]);
            assert!(!parsed.intent.auto_start);
            assert!(parsed.intent.untrusted_run_file);
        }

        #[test]
        fn network_and_device_paths_are_dropped_everywhere_in_a_run_file() {
            let folder = tempfile::tempdir().unwrap();
            let run = trusted_run(
                folder.path(),
                "net.localsr-run",
                r#""files":["//server/share/a.tif","\\\\server\\share\\b.tif","//./pipe/x.tif",
                    {"path":"/p/c.tif","output_dir":"//server/share/out"}],
                "output_dir":"\\\\?\\UNC\\server\\share\\out",
                "result_file":"//server/share/x.localsr-result.json","auto_start":true"#,
            );
            let parsed = parse(&[run], "/");
            assert_eq!(parsed.intent.files, ["/p/c.tif"]);
            assert_eq!(parsed.intent.output_dir, None);
            assert!(parsed.intent.output_dirs.is_empty());
            assert_eq!(parsed.intent.result_file, None);

            // A run file that is itself on a share is not read at all.
            let parsed = parse(&["//server/share/job.localsr-run".into()], "/");
            assert!(parsed.intent.is_empty());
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
                assert!(
                    parse(std::slice::from_ref(&run), "/")
                        .intent
                        .files
                        .is_empty(),
                    "{run}"
                );
            }
        }

        #[test]
        fn a_result_file_goes_only_beside_the_run_file_or_in_the_temporary_folder() {
            let folder = tempfile::tempdir().unwrap();
            // The run file's folder does not count as temporary here; `/tmp` does.
            let mut policy = trusted();
            policy.temp = vec![PathBuf::from("/tmp")];
            let result_of = |value: &str| {
                let run = trusted_run(
                    folder.path(),
                    "r.localsr-run",
                    &format!(
                        r#""files":["/p/a.tif"],"result_file":{}"#,
                        serde_json::json!(value)
                    ),
                );
                parse_arguments(&[run], Path::new("/"), &policy)
                    .intent
                    .result_file
            };
            let beside = folder.path().join("p.localsr-result.json");
            assert_eq!(
                result_of("p.localsr-result.json").as_deref(),
                Some(beside.to_string_lossy().as_ref())
            );
            assert_eq!(
                result_of("/tmp/LocalSR-1/p.localsr-result.json").as_deref(),
                Some("/tmp/LocalSR-1/p.localsr-result.json")
            );
            for refused in [
                "/Users/me/Documents/p.localsr-result.json",
                "../p.localsr-result.json",
                "sub/p.localsr-result.json",
                "/tmp/../Users/me/p.localsr-result.json",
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
        fn refused_output_folders_in_a_run_file_are_dropped_and_the_files_kept() {
            let folder = tempfile::tempdir().unwrap();
            let run = trusted_run(
                folder.path(),
                "o.localsr-run",
                r#""files":[{"path":"/p/a.tif","output_dir":"/"},
                    {"path":"/p/b.tif","output_dir":"/Users/me/.ssh"},
                    {"path":"/p/c.tif","output_dir":"/Users/me/Pictures"}],
                "output_dir":"/etc","auto_start":true"#,
            );
            let parsed = parse(&[run], "/");
            assert_eq!(parsed.intent.files.len(), 3);
            assert_eq!(parsed.intent.output_dir, None);
            assert_eq!(
                parsed.intent.output_dirs,
                BTreeMap::from([("/p/c.tif".to_owned(), "/Users/me/Pictures".to_owned())])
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
            assert!(parse(&[run], "/").intent.is_empty());
            let untrusted = write_run_file(
                folder.path(),
                "many-untrusted.localsr-run",
                &serde_json::json!({ "version": 1, "files": files }).to_string(),
            );
            assert!(parse(&[untrusted], "/").intent.is_empty());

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
            assert!(parse(&[run], "/").intent.is_empty());

            let enough: Vec<String> = (0..MAX_RUN_FILE_ENTRIES)
                .map(|index| format!("/p/{index}.tif"))
                .collect();
            let run = trusted_run(
                folder.path(),
                "enough.localsr-run",
                &format!(r#""files":{}"#, serde_json::json!(enough)),
            );
            assert_eq!(parse(&[run], "/").intent.files.len(), MAX_RUN_FILE_ENTRIES);
        }

        #[test]
        fn a_run_file_is_found_by_its_extension_in_any_case_and_beside_other_arguments() {
            let folder = tempfile::tempdir().unwrap();
            let run = trusted_run(
                folder.path(),
                "JOB.LOCALSR-RUN",
                r#""files":["/p/a.png"],"auto_start":true"#,
            );
            let parsed = parse(
                &["--preset".into(), "quick".into(), run, "/p/b.png".into()],
                "/",
            );
            assert_eq!(parsed.intent.files, vec!["/p/a.png", "/p/b.png"]);
            assert_eq!(parsed.intent.preset.as_deref(), Some("quick"));
            assert!(parsed.intent.auto_start);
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
                    "huge.localsr-run",
                    format!(
                        r#"{{"version":1,"files":["/p/a.png"],"pad":"{}"}}"#,
                        "x".repeat(usize::try_from(MAX_RUN_FILE_BYTES).unwrap())
                    ),
                ),
            ];
            for (name, contents) in cases {
                let run = write_run_file(folder.path(), name, &contents);
                let parsed = parse(&[run], "/");
                assert!(parsed.intent.is_empty(), "{name}");
            }
            let missing = folder.path().join("gone.localsr-run");
            let parsed = parse(&[missing.to_string_lossy().into_owned()], "/");
            assert!(parsed.intent.is_empty());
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
            let parsed = parse(&[outer], "/");
            // The inner file is only a path to look at as media; it is not read as a request.
            assert_eq!(parsed.intent.files, vec![inner]);
            assert_eq!(parsed.intent.result_file, None);
            assert!(!parsed.intent.auto_start);
        }

        /// The example the plugins' tests also use (`integrations/contract`): the file the
        /// host reads is the file they write.
        #[test]
        fn the_example_run_file_of_the_plugins_is_read_as_documented() {
            let example = Path::new(env!("CARGO_MANIFEST_DIR"))
                .join("../../integrations/contract/example.localsr-run");
            let parsed = parse(&[example.to_string_lossy().into_owned()], "/");
            assert_eq!(
                parsed.intent,
                LaunchIntent {
                    files: vec![
                        "/Users/me/Pictures/2026/IMG_0001.tif".to_owned(),
                        "/tmp/LocalSR-1/IMG_0002.tif".to_owned()
                    ],
                    preset: Some("best".into()),
                    recipe: None,
                    auto_start: true,
                    result_file: Some("/tmp/LocalSR-1/progress.localsr-result.json".into()),
                    output_dir: Some("/Users/me/Pictures/LocalSR Results".into()),
                    output_dirs: BTreeMap::from([(
                        "/tmp/LocalSR-1/IMG_0002.tif".to_owned(),
                        "/Users/me/Pictures/2026".to_owned()
                    )]),
                    ..LaunchIntent::default()
                }
            );
        }

        #[test]
        fn files_opened_by_the_system_include_run_files() {
            let folder = tempfile::tempdir().unwrap();
            let run = trusted_run(
                folder.path(),
                "x.localsr-run",
                r#""files":["/p/a.png"],"auto_start":true"#,
            );
            let intent = intent_for_opened_paths(
                &[PathBuf::from(run), PathBuf::from("/p/b.png")],
                &trusted(),
            );
            assert_eq!(intent.files, vec!["/p/a.png", "/p/b.png"]);
            assert!(intent.auto_start);

            let untrusted = write_run_file(
                folder.path(),
                "y.localsr-run",
                r#"{"version":1,"files":["/p/c.png"],"auto_start":true}"#,
            );
            let intent = intent_for_opened_paths(&[PathBuf::from(untrusted)], &trusted());
            assert_eq!(intent.files, vec!["/p/c.png"]);
            assert!(!intent.auto_start);
            assert!(intent.untrusted_run_file);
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
