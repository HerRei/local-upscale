use std::{
    collections::BTreeMap,
    ffi::OsString,
    path::{Path, PathBuf},
};

use serde::{Deserialize, Serialize};

/// The extension of a run file: a small JSON file that carries a whole launch request, for
/// callers that cannot pass arguments (an operating-system "open this file", a Photoshop
/// plugin). See `docs/design/adobe-plugins.md`.
pub const RUN_FILE_EXTENSION: &str = "localsr-run";

/// What a result file name must end with. The host overwrites the file it names, so only a
/// name made for this purpose is accepted, never an arbitrary file of the user's.
pub const RESULT_FILE_SUFFIX: &str = ".localsr-result.json";

/// The most a run file may hold. A request for 10,000 long paths is far below it.
const MAX_RUN_FILE_BYTES: u64 = 4 * 1024 * 1024;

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
    }
}

/// A file of a run file: its path, or its path and the folder its result goes to.
#[derive(Debug, Deserialize)]
#[serde(untagged)]
enum RunFileEntry {
    Path(String),
    WithFolder { path: String, output_dir: String },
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

pub fn parse_os_arguments<I>(arguments: I, cwd: &Path) -> ParsedLaunch
where
    I: IntoIterator<Item = OsString>,
{
    let values: Vec<String> = arguments
        .into_iter()
        .map(|value| value.to_string_lossy().into_owned())
        .collect();
    parse_arguments(&values, cwd)
}

pub fn parse_arguments(arguments: &[String], cwd: &Path) -> ParsedLaunch {
    let mut parsed = ParsedLaunch::default();
    let mut index = 0;
    let mut positional_only = false;
    while index < arguments.len() {
        let value = &arguments[index];
        if positional_only {
            push_file(&mut parsed.intent, value, cwd);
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
                    set_result_file(&mut parsed.intent, &arguments[index], cwd);
                }
                "--output-dir" if index + 1 < arguments.len() => {
                    index += 1;
                    set_output_dir(&mut parsed.intent, &arguments[index], cwd);
                }
                value if value.starts_with('-') => {}
                value => push_file(&mut parsed.intent, value, cwd),
            }
        }
        index += 1;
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

fn set_result_file(intent: &mut LaunchIntent, value: &str, base: &Path) {
    let path = absolute(value, base);
    let named_for_it = path
        .file_name()
        .and_then(|name| name.to_str())
        .is_some_and(|name| {
            name.len() > RESULT_FILE_SUFFIX.len()
                && name.to_ascii_lowercase().ends_with(RESULT_FILE_SUFFIX)
        });
    if !value.trim().is_empty() && named_for_it {
        intent.result_file = Some(path.to_string_lossy().into_owned());
    }
}

fn set_output_dir(intent: &mut LaunchIntent, value: &str, base: &Path) {
    if !value.trim().is_empty() {
        intent.output_dir = Some(absolute(value, base).to_string_lossy().into_owned());
    }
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
/// not JSON or is of another version adds nothing: the request is then empty, and LocalSR
/// only comes to the front.
fn apply_run_file(intent: &mut LaunchIntent, path: &Path) {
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
    if run.version != 1 {
        return;
    }
    // Relative paths in the file are relative to the file, not to the working directory.
    let base = path.parent().unwrap_or_else(|| Path::new("."));
    for entry in &run.files {
        match entry {
            RunFileEntry::Path(path) => {
                push_plain_file(intent, path, base);
            }
            RunFileEntry::WithFolder { path, output_dir } => {
                if let Some(file) = push_plain_file(intent, path, base) {
                    if !output_dir.trim().is_empty() {
                        intent.output_dirs.insert(
                            file,
                            absolute(output_dir, base).to_string_lossy().into_owned(),
                        );
                    }
                }
            }
        }
    }
    if let Some(preset) = &run.preset {
        set_preset(intent, preset);
    }
    if let Some(recipe) = &run.recipe {
        set_recipe(intent, recipe);
    }
    if let Some(result_file) = &run.result_file {
        set_result_file(intent, result_file, base);
    }
    if let Some(output_dir) = &run.output_dir {
        set_output_dir(intent, output_dir, base);
    }
    intent.auto_start |= run.auto_start;
}

/// The request for files the system opened with LocalSR (macOS hands them over as events,
/// without arguments).
#[cfg(any(target_os = "macos", test))]
pub fn intent_for_opened_paths(paths: &[PathBuf]) -> LaunchIntent {
    let mut intent = LaunchIntent::default();
    for path in paths {
        push_file(&mut intent, &path.to_string_lossy(), Path::new("/"));
    }
    intent
}

fn push_file(intent: &mut LaunchIntent, value: &str, cwd: &Path) {
    let path = absolute(value, cwd);
    if is_run_file(&path) {
        apply_run_file(intent, &path);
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
        );
        assert_eq!(parsed.action, ImmediateAction::InstallIntegrations);
        assert!(parsed.smoke_test);
        assert!(parsed.headless_smoke_test);
    }

    /// The paths in these cases are Unix paths: a Windows path needs a drive letter.
    #[cfg(unix)]
    mod run_requests {
        use super::*;

        fn strings(values: &[&str]) -> Vec<String> {
            values.iter().map(|value| (*value).to_owned()).collect()
        }

        #[test]
        fn result_file_and_output_dir_arguments_are_made_absolute() {
            let parsed = parse_arguments(
                &strings(&[
                    "--result-file",
                    "run/done.localsr-result.json",
                    "--output-dir",
                    "/results",
                    "a.tif",
                ]),
                Path::new("/work"),
            );
            assert_eq!(
                parsed.intent.result_file.as_deref(),
                Some(
                    Path::new("/work")
                        .join("run/done.localsr-result.json")
                        .to_string_lossy()
                        .as_ref()
                )
            );
            assert_eq!(parsed.intent.output_dir.as_deref(), Some("/results"));
            assert_eq!(parsed.intent.files.len(), 1);
        }

        #[test]
        fn a_result_file_must_have_the_name_the_host_may_overwrite() {
            for name in [
                "/home/u/.zshrc",
                "/tmp/report.json",
                "/tmp/.localsr-result.json",
                "/tmp/a.localsr-result.json.bak",
            ] {
                let parsed = parse_arguments(&strings(&["--result-file", name]), Path::new("/"));
                assert_eq!(parsed.intent.result_file, None, "{name}");
            }
            let parsed = parse_arguments(
                &strings(&["--result-file", "/tmp/A.LocalSR-Result.JSON"]),
                Path::new("/"),
            );
            assert!(parsed.intent.result_file.is_some());
        }

        #[test]
        fn a_missing_value_after_the_new_flags_is_ignored_like_the_old_ones() {
            let parsed = parse_arguments(&strings(&["a.png", "--output-dir"]), Path::new("/w"));
            assert_eq!(parsed.intent.output_dir, None);
            assert_eq!(parsed.intent.files.len(), 1);
            let parsed = parse_arguments(&strings(&["--result-file"]), Path::new("/w"));
            assert!(parsed.intent.is_empty());
        }

        #[test]
        fn the_new_fields_make_an_intent_non_empty() {
            for arguments in [
                ["--result-file", "/t/x.localsr-result.json"],
                ["--output-dir", "/t/out"],
            ] {
                let parsed = parse_arguments(&strings(&arguments), Path::new("/"));
                assert!(!parsed.intent.is_empty(), "{arguments:?}");
            }
        }

        fn write_run_file(directory: &Path, name: &str, contents: &str) -> String {
            let path = directory.join(name);
            std::fs::write(&path, contents).unwrap();
            path.to_string_lossy().into_owned()
        }

        #[test]
        fn a_run_file_carries_the_whole_request() {
            let folder = tempfile::tempdir().unwrap();
            let run = write_run_file(
                folder.path(),
                "job.localsr-run",
                r#"{"version":1,"files":["/photos/a b.tif","rel/c.tif"],"preset":"BEST",
                "recipe":" Portraits ","auto_start":true,
                "result_file":"out.localsr-result.json","output_dir":"results","future":1}"#,
            );
            let parsed = parse_arguments(&[run], Path::new("/elsewhere"));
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
                    output_dirs: BTreeMap::new(),
                }
            );
            assert_eq!(parsed.action, ImmediateAction::Run);
        }

        #[test]
        fn a_run_file_is_found_by_its_extension_in_any_case_and_beside_other_arguments() {
            let folder = tempfile::tempdir().unwrap();
            let run = write_run_file(
                folder.path(),
                "JOB.LOCALSR-RUN",
                r#"{"version":1,"files":["/p/a.png"],"auto_start":true}"#,
            );
            let parsed = parse_arguments(
                &["--preset".into(), "quick".into(), run, "/p/b.png".into()],
                Path::new("/"),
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
                    r#"{"version":2,"files":["/p/a.png"]}"#.into(),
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
                let parsed = parse_arguments(&[run], Path::new("/"));
                assert!(parsed.intent.is_empty(), "{name}");
            }
            let missing = folder.path().join("gone.localsr-run");
            let parsed = parse_arguments(&[missing.to_string_lossy().into_owned()], Path::new("/"));
            assert!(parsed.intent.is_empty());
        }

        #[test]
        fn a_run_file_cannot_name_another_run_file_or_a_foreign_result_file() {
            let folder = tempfile::tempdir().unwrap();
            let inner = write_run_file(
                folder.path(),
                "inner.localsr-run",
                r#"{"version":1,"files":["/p/secret.png"]}"#,
            );
            let outer = write_run_file(
                folder.path(),
                "outer.localsr-run",
                &format!(
                    r#"{{"version":1,"files":[{}],"result_file":"/home/u/.profile"}}"#,
                    serde_json::to_string(&inner).unwrap()
                ),
            );
            let parsed = parse_arguments(&[outer], Path::new("/"));
            // The inner file is only a path to look at as media; it is not read as a request.
            assert_eq!(parsed.intent.files, vec![inner]);
            assert_eq!(parsed.intent.result_file, None);
        }

        /// The example the plugins' tests also use (`integrations/contract`): the file the
        /// host reads is the file they write.
        #[test]
        fn the_example_run_file_of_the_plugins_is_read_as_documented() {
            let example = Path::new(env!("CARGO_MANIFEST_DIR"))
                .join("../../integrations/contract/example.localsr-run");
            let parsed = parse_arguments(&[example.to_string_lossy().into_owned()], Path::new("/"));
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
                }
            );
        }

        #[test]
        fn files_opened_by_the_system_include_run_files() {
            let folder = tempfile::tempdir().unwrap();
            let run = write_run_file(
                folder.path(),
                "x.localsr-run",
                r#"{"version":1,"files":["/p/a.png"],"auto_start":true}"#,
            );
            let intent = intent_for_opened_paths(&[PathBuf::from(run), PathBuf::from("/p/b.png")]);
            assert_eq!(intent.files, vec!["/p/a.png", "/p/b.png"]);
            assert!(intent.auto_start);
        }
    }
}
