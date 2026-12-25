//! A portable copy (#200). A marker file beside the app, `LocalSR-portable.txt`, keeps every
//! file LocalSR writes for itself in a `LocalSR-Data` folder beside the app instead of the
//! account's folders: settings, the queue, model approvals, models, engines, crash
//! reports, caches, scratch, the engine's caches and, on Windows and Linux, the window's
//! web data. `AppPaths` lays the folders out from it (`paths.rs`).
//!
//! This is a state found at start, not an update kind: the update kind `portable` is the
//! unpacked Linux host that replaces its own executable (docs/updates.md), and is unrelated.
//!
//! Beside the app means beside `LocalSR.exe` on Windows; beside the AppImage file on Linux,
//! or beside the executable when it does not run from an AppImage; beside `LocalSR.app` on
//! macOS, never inside the signed bundle. macOS runs a downloaded app that was not moved
//! in the Finder from a random read-only copy (App Translocation); LocalSR then looks
//! beside the original. When it cannot tell where the original is, the copy is not
//! portable. Store and .deb installs are never portable: Windows and apt own their files.
//!
//! At start LocalSR checks that it can create and remove a file in the data folder. When
//! it cannot, it says so in a system message before any window and ends; it never falls
//! back to the account's folders (`start_problem`). The texts the host shows for a portable
//! copy are here, with their tests.
use std::{
    fs,
    io::Write,
    path::{Component, Path, PathBuf},
    sync::OnceLock,
};

use serde::{Deserialize, Serialize};

/// The file beside the app that makes the copy portable. Its contents are not read.
pub(crate) const MARKER_FILE: &str = "LocalSR-portable.txt";
/// The folder beside the app that holds LocalSR's files in a portable copy.
pub(crate) const DATA_FOLDER: &str = "LocalSR-Data";
/// The download page's section for the portable zips.
pub(crate) const DOWNLOAD_PAGE_URL: &str = "https://localsr.com/download/#portable";

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct PortableCopy {
    /// The `LocalSR-Data` folder beside the app.
    pub data: PathBuf,
    /// Why LocalSR cannot write to `data`, found at start; None when it can. A copy in this
    /// state does not start (`start_problem`).
    pub read_only: Option<String>,
}

impl PortableCopy {
    /// Whether the profile can live in the data folder.
    pub(crate) fn writable(&self) -> bool {
        self.read_only.is_none()
    }

    /// The folder that plays the part of the account's cache folder: LocalSR's caches
    /// are in its `LocalSR` folder, as they are in the account's.
    pub(crate) fn cache_base(&self) -> PathBuf {
        self.data.join("cache")
    }

    /// The root of the folders Tauri resolves for the app (`app_local_data_dir` and the
    /// others), which holds the window's web data on Windows and Linux.
    pub(crate) fn webview_root(&self) -> PathBuf {
        self.data.join("webview")
    }

    /// The folder the app is in, where the marker is.
    pub(crate) fn app_folder(&self) -> &Path {
        self.data.parent().unwrap_or(&self.data)
    }

    pub(crate) fn info(&self) -> PortableInfo {
        PortableInfo {
            data_directory: self.data.to_string_lossy().into_owned(),
            folder_name: DATA_FOLDER.into(),
            free_bytes: crate::free_space::available(&self.data).ok(),
        }
    }
}

/// What the window shows of a portable copy (`AppSnapshot::portable`).
#[derive(Clone, Debug, Default, PartialEq, Eq, Deserialize, Serialize)]
pub struct PortableInfo {
    /// The data folder's whole path.
    pub data_directory: String,
    /// The data folder's name, for the texts that name it.
    pub folder_name: String,
    /// Free space on the data folder's drive; None when it cannot be read.
    pub free_bytes: Option<u64>,
}

static CURRENT: OnceLock<Option<PortableCopy>> = OnceLock::new();

/// The portable copy this process is, found once. Tests never run as one.
pub(crate) fn current() -> Option<&'static PortableCopy> {
    CURRENT.get_or_init(detect_here).as_ref()
}

#[cfg(test)]
fn detect_here() -> Option<PortableCopy> {
    None
}

#[cfg(not(test))]
fn detect_here() -> Option<PortableCopy> {
    if crate::distribution::managed_by_store() || crate::updates::installed_by_package_manager() {
        return None;
    }
    let executable = std::env::current_exe().ok()?;
    let executable = plain_path(fs::canonicalize(&executable).unwrap_or(executable));
    #[cfg(target_os = "linux")]
    let appimage = crate::updates::running_appimage(
        std::env::var_os("APPIMAGE").map(PathBuf::from),
        std::env::var_os("APPDIR").map(PathBuf::from),
        &executable,
    );
    #[cfg(not(target_os = "linux"))]
    let appimage: Option<PathBuf> = None;
    #[cfg(target_os = "macos")]
    let resolve = translocation::original_bundle;
    #[cfg(not(target_os = "macos"))]
    let resolve = |_: &Path| -> Translocation { Ok(None) };
    let folder = app_folder(
        std::env::consts::OS,
        &executable,
        appimage.as_deref(),
        resolve,
    );
    match folder {
        Ok(folder) => detect_in(&folder),
        Err(reason) => {
            eprintln!("LocalSR runs as an ordinary copy: {reason}");
            None
        }
    }
}

/// A path without the verbatim prefix `\\?\` that `canonicalize` adds on Windows to a drive
/// path, so the data folder reads `E:\LocalSR\LocalSR-Data` in the window and compares with
/// the folders the user chooses. Other paths, and paths on other systems, stay as they are.
pub(crate) fn plain_path(path: PathBuf) -> PathBuf {
    plain_path_on(cfg!(windows), path)
}

pub(crate) fn plain_path_on(windows: bool, path: PathBuf) -> PathBuf {
    if windows {
        if let Some(rest) = path.to_str().and_then(|text| text.strip_prefix(r"\\?\")) {
            if rest.as_bytes().get(1) == Some(&b':') {
                return PathBuf::from(rest);
            }
        }
    }
    path
}

/// Where a translocated bundle really is: Ok(None) when it is not translocated,
/// Ok(Some(original bundle)) when it is, Err when that cannot be told.
pub(crate) type Translocation = Result<Option<PathBuf>, String>;

/// The folder the user sees the app in, where the marker and the data folder go: the
/// folder of the AppImage file or of the `.app` bundle (its original, when macOS runs a
/// translocated copy; `original` resolves that), or else of the executable. An error
/// means the copy cannot be portable.
pub(crate) fn app_folder(
    os: &str,
    executable: &Path,
    appimage: Option<&Path>,
    original: impl FnOnce(&Path) -> Translocation,
) -> Result<PathBuf, String> {
    let beside = |path: &Path| {
        path.parent()
            .map(Path::to_path_buf)
            .ok_or_else(|| format!("{} has no folder", path.display()))
    };
    match (os, appimage, enclosing_bundle(executable)) {
        ("linux", Some(image), _) => beside(image),
        ("macos", _, Some(bundle)) => match original(&bundle)? {
            Some(original) => beside(&original),
            None => beside(&bundle),
        },
        _ => beside(executable),
    }
}

/// The `.app` bundle whose `Contents/MacOS` holds `executable`.
fn enclosing_bundle(executable: &Path) -> Option<PathBuf> {
    let macos = executable.parent()?;
    let contents = macos.parent()?;
    let bundle = contents.parent()?;
    (macos.file_name()? == "MacOS"
        && contents.file_name()? == "Contents"
        && bundle.extension()? == "app")
        .then(|| bundle.to_path_buf())
}

/// The portable copy of an app in `folder`: one when the marker is there, with the result
/// of the write check of its data folder.
pub(crate) fn detect_in(folder: &Path) -> Option<PortableCopy> {
    if !folder.join(MARKER_FILE).is_file() {
        return None;
    }
    let data = folder.join(DATA_FOLDER);
    let read_only = writable(&data).err();
    Some(PortableCopy { data, read_only })
}

/// Make the data folder if needed and create and remove a small file in it.
fn writable(data: &Path) -> Result<(), String> {
    fs::create_dir_all(data).map_err(|error| error.to_string())?;
    let probe = data.join(format!(".write-check-{}", std::process::id()));
    let written = fs::File::create(&probe)
        .and_then(|mut file| file.write_all(b"LocalSR").and_then(|()| file.sync_all()));
    let removed = fs::remove_file(&probe);
    written.and(removed).map_err(|error| error.to_string())
}

/// The variables that point the engine's caches into a writable data folder: LocalSR's
/// own, which the engine reads (`output_writer.py`, `coreml_runtime.py`, `gpu_guard.py`,
/// `speed_table.py`, `media_features.py`, `benchmark_v4.py`), and the GPU libraries' caches the engine would otherwise keep in the
/// account's folders (Triton, MIOpen, CUDA). A library variable the user has set is left
/// as it is (`is_set`). The model folder is always passed (`LOCALSR_MODEL_DIR`, worker.rs).
pub(crate) fn engine_environment(
    copy: Option<&PortableCopy>,
    is_set: impl Fn(&str) -> bool,
) -> Vec<(&'static str, PathBuf)> {
    let Some(copy) = copy.filter(|copy| copy.writable()) else {
        return Vec::new();
    };
    let cache = copy.cache_base();
    let own = cache.join("LocalSR");
    let mut variables = vec![
        ("LOCALSR_WORK_DIR", own.join("work")),
        ("LOCALSR_COREML_CACHE", own.join("coreml")),
        ("LOCALSR_ONNX_GATE_CACHE", own.join("gpu-checks")),
        ("LOCALSR_SPEED_TABLE", own.join("speeds.json")),
        ("LOCALSR_PROBE_CACHE", own.join("media-runtime.json")),
        ("LOCALSR_BENCHMARK_CACHE", own.join("benchmark").join("v4")),
    ];
    for (name, folder) in [
        ("TRITON_CACHE_DIR", cache.join("triton")),
        ("MIOPEN_USER_DB_PATH", cache.join("miopen").join("db")),
        (
            "MIOPEN_CUSTOM_CACHE_DIR",
            cache.join("miopen").join("cache"),
        ),
        ("CUDA_CACHE_PATH", cache.join("nvidia-compute-cache")),
    ] {
        if !is_set(name) {
            variables.push((name, folder));
        }
    }
    variables
}

/// How the settings file keeps a folder the user chose (the Save to folder, the model
/// folder): one inside the portable folder, the folder of the app with the marker and the
/// data folder, relative to the data folder with `/` between its parts, so that the copy
/// finds it again when the stick is another drive letter or the folder is copied
/// elsewhere. Any other path is kept as it is, in full.
pub(crate) fn stored_path(copy: &PortableCopy, path: &str) -> String {
    let full = Path::new(path);
    if !full.is_absolute() {
        return path.to_owned();
    }
    let full = lexical(full);
    let parts = |rest: &Path| {
        rest.components()
            .map(|part| part.as_os_str().to_string_lossy().into_owned())
            .collect::<Vec<_>>()
    };
    if let Ok(rest) = full.strip_prefix(&copy.data) {
        let parts = parts(rest);
        return if parts.is_empty() {
            ".".into()
        } else {
            parts.join("/")
        };
    }
    if let Ok(rest) = full.strip_prefix(copy.app_folder()) {
        return std::iter::once("..".to_owned())
            .chain(parts(rest))
            .collect::<Vec<_>>()
            .join("/");
    }
    path.to_owned()
}

fn has_windows_prefix(path: &str) -> bool {
    path.starts_with(r"\\")
        || matches!(path.as_bytes(), [drive, b':', ..] if drive.is_ascii_alphabetic())
}

fn has_unix_root(path: &str) -> bool {
    path.starts_with('/') && !path.starts_with("//")
}

/// The full path on this computer of a folder the settings file keeps (`stored_path`): a
/// relative one lies in the portable folder, wherever it is now.
pub(crate) fn resolved_path(copy: &PortableCopy, stored: &str) -> String {
    let relative = !stored.is_empty()
        && !has_windows_prefix(stored)
        && !stored.starts_with('/')
        && Path::new(stored)
            .components()
            .all(|part| !matches!(part, Component::Prefix(_) | Component::RootDir));
    if !relative {
        return stored.to_owned();
    }
    let mut full = copy.data.clone();
    for part in stored.split(['/', '\\']) {
        match part {
            "" | "." => {}
            ".." => {
                full.pop();
            }
            name => full.push(name),
        }
    }
    full.to_string_lossy().into_owned()
}

/// Map a path recorded inside an earlier `LocalSR-Data` folder (`<earlier>/LocalSR-Data/...`)
/// to the same relative entry inside `copy.data` when that entry exists here now.
pub(crate) fn relocated_in_data(copy: &PortableCopy, path: &str) -> Option<PathBuf> {
    if path.is_empty() || path.contains('\0') {
        return None;
    }
    let parts: Vec<&str> = path.split(['/', '\\']).collect();
    let marker_pos = parts.iter().rposition(|part| *part == DATA_FOLDER)?;
    let tail = &parts[marker_pos + 1..];
    if tail.is_empty()
        || tail
            .iter()
            .any(|part| part.is_empty() || *part == "." || *part == ".." || part.contains(':'))
    {
        return None;
    }
    let candidate = tail
        .iter()
        .fold(copy.data.clone(), |acc, part| acc.join(part));
    candidate.exists().then_some(candidate)
}

/// `path` with `.` left out and `..` taken back, without asking the file system.
fn lexical(path: &Path) -> PathBuf {
    let mut out = PathBuf::new();
    for part in path.components() {
        match part {
            Component::CurDir => {}
            Component::ParentDir => {
                out.pop();
            }
            other => out.push(other.as_os_str()),
        }
    }
    out
}

/// A Save to folder that is not on this computer: neither it nor the folder it would be
/// made in exists (another drive letter, another user's Desktop, an unplugged drive). A
/// folder LocalSR makes on the first save, such as `LocalSR Results` beside the photos,
/// has its parent.
pub(crate) fn output_folder_missing(path: &str) -> bool {
    output_folder_missing_on(cfg!(windows), path)
}

fn output_folder_missing_on(windows: bool, path: &str) -> bool {
    if path.is_empty() {
        return false;
    }
    if windows && has_unix_root(path) {
        return true;
    }
    if !windows && has_windows_prefix(path) {
        return true;
    }
    let path = Path::new(path);
    path.is_absolute() && !path.is_dir() && !path.parent().is_some_and(Path::is_dir)
}

/// A portable copy's Save to folder that is not on this computer: results go to the
/// default folder for this session, and the settings file keeps the chosen folder for the
/// next start on a computer that has it, until the user chooses another one.
#[derive(Clone, Debug, PartialEq, Eq)]
pub(crate) struct OutputFallback {
    /// The folder the settings name, in full.
    pub stored: String,
    /// The default folder used instead.
    pub session: String,
}

impl OutputFallback {
    /// The fallback for `settings` in a portable copy, which it puts in place.
    pub(crate) fn apply(
        copy: Option<&PortableCopy>,
        settings: &mut crate::types::UiSettings,
        default_output: &Path,
    ) -> Option<Self> {
        copy?;
        if settings.output_location.unwrap_or_default() != crate::types::OutputLocation::Folder
            || !output_folder_missing(&settings.output_directory)
        {
            return None;
        }
        let session = default_output.to_string_lossy().into_owned();
        let stored = std::mem::replace(&mut settings.output_directory, session.clone());
        Some(Self { stored, session })
    }

    /// The start-up notice, in the words of the missing model folder note.
    pub(crate) fn notice(&self) -> String {
        format!(
            "Save to folder not found: {}. Until LocalSR quits, results are saved to {}. \
             Reconnect the drive or choose another folder.",
            self.stored, self.session
        )
    }

    /// The settings as the file keeps them: the chosen folder while the default stands in
    /// for it.
    pub(crate) fn restore(&self, settings: &mut crate::types::UiSettings) {
        if settings.output_directory == self.session {
            settings.output_directory = self.stored.clone();
        }
    }
}

/// The host's message for a new version in a portable copy, and its refusal to download or
/// install one.
pub(crate) fn update_message() -> String {
    format!(
        "This is a portable copy of LocalSR. Download the new zip from the download page and \
         move the folder {DATA_FOLDER} into it."
    )
}

/// The first line of the macOS About panel's credits in a portable copy.
#[cfg_attr(not(any(target_os = "macos", test)), allow(dead_code))]
pub(crate) fn about_line() -> String {
    format!("Portable copy. Its data is in the folder {DATA_FOLDER} beside the app.")
}

/// What keeps LocalSR from opening its window.
#[derive(Clone, Debug, PartialEq, Eq)]
pub(crate) enum StartProblem {
    /// A portable copy that cannot write to its data folder.
    ReadOnly { data: PathBuf, app_folder: PathBuf },
    /// Windows: the executable was started from inside the zip, alone in a temporary folder.
    InsideZip,
}

pub(crate) const SHOW_FOLDER: &str = "Show Folder";
pub(crate) const QUIT: &str = "Quit";

impl StartProblem {
    pub(crate) fn title(&self) -> &'static str {
        match self {
            Self::ReadOnly { .. } => "LocalSR cannot write to its folder",
            Self::InsideZip => "Unpack the zip first",
        }
    }

    pub(crate) fn text(&self) -> String {
        match self {
            Self::ReadOnly { data, .. } => format!(
                "This is a portable copy. It keeps its settings, queue and models in the folder \
                 {DATA_FOLDER} beside the app, and that place cannot be written to:\n\n{}\n\n\
                 Copy the LocalSR folder to a drive you can write to, or switch off the write \
                 protection, and start LocalSR again. Nothing was changed.",
                data.display()
            ),
            Self::InsideZip => "LocalSR was started from inside the zip file, so its other files \
                 are missing. Right-click the zip, choose Extract All…, and start LocalSR from \
                 the unpacked folder."
                .into(),
        }
    }

    /// The folder `Show Folder` opens; None when the message has only `Quit`.
    pub(crate) fn folder(&self) -> Option<&Path> {
        match self {
            Self::ReadOnly { data, app_folder } => {
                Some(if data.is_dir() { data } else { app_folder })
            }
            Self::InsideZip => None,
        }
    }
}

/// What stops this start, if anything: a portable copy that cannot write to its data
/// folder, or a Windows executable started from inside its zip (`inside_zip`).
pub(crate) fn start_problem(copy: Option<&PortableCopy>, inside_zip: bool) -> Option<StartProblem> {
    if let Some(copy) = copy.filter(|copy| !copy.writable()) {
        return Some(StartProblem::ReadOnly {
            data: copy.data.clone(),
            app_folder: copy.app_folder().to_path_buf(),
        });
    }
    inside_zip.then_some(StartProblem::InsideZip)
}

/// Whether a Windows executable in `executable_folder` runs alone from a temporary folder
/// (`temporary`), where Explorer or an archiver puts a file it starts from inside a zip:
/// its resources, which every package has beside it, are missing.
#[cfg_attr(not(any(all(windows, not(debug_assertions)), test)), allow(dead_code))]
pub(crate) fn started_inside_zip(executable_folder: &Path, temporary: &Path) -> bool {
    executable_folder.starts_with(temporary)
        && !executable_folder.join("THIRD_PARTY_NOTICES.md").is_file()
}

/// Before the window: when this start cannot go on, show the system message and return the
/// exit code. Show Folder opens the folder; either button ends LocalSR.
pub(crate) fn stop_at_start() -> Option<i32> {
    #[cfg(all(windows, not(debug_assertions)))]
    let inside_zip = std::env::current_exe()
        .ok()
        .and_then(|exe| exe.parent().map(Path::to_path_buf))
        .is_some_and(|folder| {
            let temporary = fs::canonicalize(std::env::temp_dir()).unwrap_or(std::env::temp_dir());
            let folder = fs::canonicalize(&folder).unwrap_or(folder);
            started_inside_zip(&folder, &temporary)
        });
    #[cfg(not(all(windows, not(debug_assertions))))]
    let inside_zip = false;
    let problem = start_problem(current(), inside_zip)?;
    eprintln!("{}: {}", problem.title(), problem.text());
    let dialog = rfd::MessageDialog::new()
        .set_level(rfd::MessageLevel::Error)
        .set_title(problem.title())
        .set_description(problem.text());
    match problem.folder() {
        Some(folder) => {
            // rfd cannot choose the default button; closing the box is Quit.
            let answer = dialog
                .set_buttons(rfd::MessageButtons::OkCancelCustom(
                    SHOW_FOLDER.into(),
                    QUIT.into(),
                ))
                .show();
            if answer == rfd::MessageDialogResult::Custom(SHOW_FOLDER.into()) {
                if let Err(error) = crate::host_open::that_detached(folder) {
                    eprintln!("LocalSR could not show {}: {error}", folder.display());
                }
            }
        }
        None => {
            dialog
                .set_buttons(rfd::MessageButtons::OkCustom(QUIT.into()))
                .show();
        }
    }
    Some(1)
}

/// The folder of the copy that a second start came from, when it is another copy than this
/// one: the single-instance plugin hands the first copy the second's arguments and folder
/// (`argv`, `cwd`). None for this copy itself, or when the second's executable cannot be
/// found (started by name from PATH), which keeps today's behaviour. Used on Windows and
/// macOS; on Linux an AppImage runs from a new mount each time, so the path says nothing,
/// and portable copies get single-instance names of their own (`single_instance_name`).
#[cfg_attr(target_os = "linux", allow(dead_code))]
pub(crate) fn other_copy(argv: &[String], cwd: &Path, own_executable: &Path) -> Option<PathBuf> {
    let first = PathBuf::from(argv.first()?);
    let other = fs::canonicalize(cwd.join(first)).ok()?;
    let own = fs::canonicalize(own_executable).ok()?;
    let folder = |executable: &Path| {
        enclosing_bundle(executable)
            .and_then(|bundle| bundle.parent().map(Path::to_path_buf))
            .or_else(|| executable.parent().map(Path::to_path_buf))
    };
    (other != own).then(|| folder(&other)).flatten()
}

/// The single-instance name of a portable copy on Linux: the app's identifier with a digest
/// of the data folder, so that it never hands a start to an installed copy or to another
/// portable copy, nor they to it. None for an installed copy (the plugin's default name).
#[cfg_attr(not(any(target_os = "linux", test)), allow(dead_code))]
pub(crate) fn single_instance_name(
    identifier: &str,
    copy: Option<&PortableCopy>,
) -> Option<String> {
    use sha2::{Digest, Sha256};
    let copy = copy?;
    let digest = Sha256::digest(copy.data.to_string_lossy().as_bytes());
    let short: String = digest[..8]
        .iter()
        .map(|byte| format!("{byte:02x}"))
        .collect();
    Some(format!("{identifier}.portable_{short}"))
}

/// App Translocation: macOS runs a quarantined app that was not moved in the Finder from a
/// random read-only mount. The Security framework names the original. Its functions are not
/// in the SDK's headers, so they are looked up at run time (as Sparkle does), and the build
/// never links against them.
#[cfg(target_os = "macos")]
#[cfg_attr(test, allow(dead_code))]
mod translocation {
    use std::{ffi::c_void, path::Path, ptr};

    use core_foundation::{base::TCFType, url::CFURL};

    type IsTranslocated = unsafe extern "C" fn(*const c_void, *mut bool, *mut *mut c_void) -> u8;
    type OriginalPath = unsafe extern "C" fn(*const c_void, *mut *mut c_void) -> *const c_void;

    pub(super) fn original_bundle(bundle: &Path) -> super::Translocation {
        let url = CFURL::from_path(bundle, true)
            .ok_or_else(|| format!("{} is not a file URL", bundle.display()))?;
        // SAFETY: dlopen of a system framework this process already links; dlsym returns
        // null for a missing function, which is checked before any call. The functions
        // take a CFURL and out-pointers that may be null, and the original path follows the
        // Create rule, so it is released when the CFURL is dropped.
        unsafe {
            let library = libc::dlopen(
                c"/System/Library/Frameworks/Security.framework/Security".as_ptr(),
                libc::RTLD_LAZY,
            );
            if library.is_null() {
                return Err("the Security framework could not be opened".into());
            }
            let is_translocated = libc::dlsym(library, c"SecTranslocateIsTranslocatedURL".as_ptr());
            let original_path =
                libc::dlsym(library, c"SecTranslocateCreateOriginalPathForURL".as_ptr());
            if is_translocated.is_null() || original_path.is_null() {
                return Err("macOS does not say where a translocated app is".into());
            }
            let is_translocated: IsTranslocated = std::mem::transmute(is_translocated);
            let original_path: OriginalPath = std::mem::transmute(original_path);
            let reference = url.as_concrete_TypeRef().cast::<c_void>();
            let mut translocated = false;
            if is_translocated(reference, &mut translocated, ptr::null_mut()) == 0 {
                return Err("macOS could not tell whether the app is translocated".into());
            }
            if !translocated {
                return Ok(None);
            }
            let original = original_path(reference, ptr::null_mut());
            if original.is_null() {
                return Err("macOS did not name the translocated app's original".into());
            }
            CFURL::wrap_under_create_rule(original.cast())
                .to_path()
                .map(Some)
                .ok_or_else(|| "the translocated app's original is not a path".into())
        }
    }
}

/// Copy a folder with everything in it, as a user carries a portable folder elsewhere.
#[cfg(test)]
pub(crate) fn copy_tree(from: &Path, to: &Path) {
    fs::create_dir_all(to).unwrap();
    for entry in fs::read_dir(from).unwrap() {
        let entry = entry.unwrap();
        let target = to.join(entry.file_name());
        if entry.file_type().unwrap().is_dir() {
            copy_tree(&entry.path(), &target);
        } else {
            fs::copy(entry.path(), target).unwrap();
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn not_translocated(_: &Path) -> Translocation {
        Ok(None)
    }

    #[test]
    fn the_app_folder_is_beside_the_executable_the_appimage_or_the_bundle() {
        let exe = Path::new("/portable/LocalSR.exe");
        assert_eq!(
            app_folder("windows", exe, None, not_translocated),
            Ok(PathBuf::from("/portable"))
        );
        // An AppImage: beside the image file, not beside its mount.
        let host = Path::new("/tmp/.mount_LocalSR/usr/bin/localsr-next");
        let image = Path::new("/media/stick/LocalSR/LocalSR.AppImage");
        assert_eq!(
            app_folder("linux", host, Some(image), not_translocated),
            Ok(PathBuf::from("/media/stick/LocalSR"))
        );
        assert_eq!(
            app_folder(
                "linux",
                Path::new("/opt/localsr/localsr-next"),
                None,
                not_translocated
            ),
            Ok(PathBuf::from("/opt/localsr"))
        );
        // Beside the bundle, never inside it; a bare executable keeps its own folder.
        let bundled = Path::new("/Volumes/Stick/LocalSR/LocalSR.app/Contents/MacOS/localsr-next");
        assert_eq!(
            app_folder("macos", bundled, None, not_translocated),
            Ok(PathBuf::from("/Volumes/Stick/LocalSR"))
        );
        let bare = Path::new("/work/target/release/localsr-next");
        assert_eq!(
            app_folder("macos", bare, None, |_| panic!("not a bundle")),
            Ok(PathBuf::from("/work/target/release"))
        );
        let not_a_bundle = Path::new("/x/LocalSR/Contents/MacOS/localsr-next");
        assert_eq!(
            app_folder("macos", not_a_bundle, None, not_translocated),
            Ok(PathBuf::from("/x/LocalSR/Contents/MacOS"))
        );
    }

    #[test]
    fn a_translocated_mac_app_finds_its_marker_beside_the_original() {
        let original = tempfile::tempdir().unwrap();
        let bundle = original.path().join("LocalSR.app");
        fs::write(original.path().join(MARKER_FILE), b"").unwrap();
        let running = Path::new(
            "/private/var/folders/x/T/AppTranslocation/0A1B/d/LocalSR.app/Contents/MacOS/localsr-next",
        );
        let folder = app_folder("macos", running, None, |seen| {
            assert_eq!(
                seen,
                Path::new("/private/var/folders/x/T/AppTranslocation/0A1B/d/LocalSR.app")
            );
            Ok(Some(bundle.clone()))
        })
        .unwrap();
        assert_eq!(folder, original.path());
        let copy = detect_in(&folder).unwrap();
        assert_eq!(copy.data, original.path().join(DATA_FOLDER));
        assert!(copy.writable());
    }

    /// The real Security framework functions: present on this macOS, and a bundle that was
    /// never quarantined is not translocated.
    #[cfg(target_os = "macos")]
    #[test]
    fn macos_says_an_ordinary_bundle_is_not_translocated() {
        let folder = tempfile::tempdir().unwrap();
        let bundle = folder.path().join("LocalSR.app");
        fs::create_dir_all(bundle.join("Contents/MacOS")).unwrap();
        assert_eq!(translocation::original_bundle(&bundle), Ok(None));
    }

    #[test]
    fn a_mac_app_whose_original_cannot_be_found_is_not_portable() {
        let running = Path::new("/private/var/folders/x/AppTranslocation/0A1B/d/LocalSR.app/Contents/MacOS/localsr-next");
        let missing = app_folder("macos", running, None, |_| {
            Err("macOS does not say where a translocated app is".into())
        });
        assert_eq!(
            missing,
            Err("macOS does not say where a translocated app is".into())
        );
    }

    #[test]
    fn the_marker_makes_the_copy_portable_and_the_data_folder_beside_it() {
        let folder = tempfile::tempdir().unwrap();
        assert_eq!(detect_in(folder.path()), None);
        assert!(!folder.path().join(DATA_FOLDER).exists());
        // A folder named like the marker is no marker.
        fs::create_dir(folder.path().join(MARKER_FILE)).unwrap();
        assert_eq!(detect_in(folder.path()), None);
        fs::remove_dir(folder.path().join(MARKER_FILE)).unwrap();
        fs::write(folder.path().join(MARKER_FILE), b"").unwrap();
        let copy = detect_in(folder.path()).unwrap();
        assert_eq!(copy.data, folder.path().join(DATA_FOLDER));
        assert_eq!(copy.app_folder(), folder.path());
        assert!(copy.writable());
        assert!(copy.data.is_dir());
        // The write check leaves nothing behind.
        assert_eq!(fs::read_dir(&copy.data).unwrap().count(), 0);
        let info = copy.info();
        assert_eq!(info.data_directory, copy.data.to_string_lossy());
        assert_eq!(info.folder_name, "LocalSR-Data");
        assert!(info.free_bytes.is_some());
        assert_eq!(start_problem(Some(&copy), false), None);
    }

    #[test]
    fn a_data_folder_that_cannot_be_written_stops_the_start_with_its_message() {
        let folder = tempfile::tempdir().unwrap();
        fs::write(folder.path().join(MARKER_FILE), b"").unwrap();
        // A file where the folder belongs cannot hold anything.
        fs::write(folder.path().join(DATA_FOLDER), b"not a folder").unwrap();
        let copy = detect_in(folder.path()).unwrap();
        assert!(!copy.writable());
        assert!(engine_environment(Some(&copy), |_| false).is_empty());
        let problem = start_problem(Some(&copy), false).unwrap();
        let data = folder.path().join(DATA_FOLDER);
        assert_eq!(problem.title(), "LocalSR cannot write to its folder");
        assert_eq!(
            problem.text(),
            format!(
                "This is a portable copy. It keeps its settings, queue and models in the folder \
                 LocalSR-Data beside the app, and that place cannot be written to:\n\n{}\n\n\
                 Copy the LocalSR folder to a drive you can write to, or switch off the write \
                 protection, and start LocalSR again. Nothing was changed.",
                data.display()
            )
        );
        // Show Folder opens the app's folder while the data folder is not a folder.
        assert_eq!(problem.folder(), Some(folder.path()));
        // A read-only copy started from a zip still says why it cannot write.
        assert_eq!(start_problem(Some(&copy), true), Some(problem));
    }

    #[cfg(unix)]
    #[test]
    fn a_write_protected_data_folder_is_found_at_start_and_left_as_it_was() {
        use std::os::unix::fs::PermissionsExt;
        let folder = tempfile::tempdir().unwrap();
        fs::write(folder.path().join(MARKER_FILE), b"").unwrap();
        let data = folder.path().join(DATA_FOLDER);
        fs::create_dir(&data).unwrap();
        fs::set_permissions(&data, fs::Permissions::from_mode(0o555)).unwrap();
        let copy = detect_in(folder.path()).unwrap();
        let left = fs::read_dir(&data).unwrap().count();
        fs::set_permissions(&data, fs::Permissions::from_mode(0o755)).unwrap();
        assert!(!copy.writable(), "the check wrote to a read-only folder");
        assert_eq!(left, 0);
        assert_eq!(
            start_problem(Some(&copy), false).unwrap().folder(),
            Some(data.as_path())
        );
    }

    #[test]
    fn an_executable_alone_in_the_temporary_folder_was_started_from_its_zip() {
        let temporary = tempfile::tempdir().unwrap();
        let alone = temporary.path().join("Temp1_LocalSR-portable.zip/LocalSR");
        fs::create_dir_all(&alone).unwrap();
        assert!(started_inside_zip(&alone, temporary.path()));
        let problem = start_problem(None, true).unwrap();
        assert_eq!(problem.title(), "Unpack the zip first");
        assert_eq!(
            problem.text(),
            "LocalSR was started from inside the zip file, so its other files are missing. \
             Right-click the zip, choose Extract All…, and start LocalSR from the unpacked folder."
        );
        assert_eq!(problem.folder(), None);
        // Unpacked, its resources are beside it; outside the temporary folder it is a build.
        fs::write(alone.join("THIRD_PARTY_NOTICES.md"), b"").unwrap();
        assert!(!started_inside_zip(&alone, temporary.path()));
        let elsewhere = tempfile::tempdir().unwrap();
        assert!(!started_inside_zip(elsewhere.path(), temporary.path()));
        assert_eq!(start_problem(None, false), None);
    }

    #[test]
    fn the_portable_texts_name_the_data_folder() {
        assert_eq!(
            update_message(),
            "This is a portable copy of LocalSR. Download the new zip from the download page and \
             move the folder LocalSR-Data into it."
        );
        assert_eq!(
            about_line(),
            "Portable copy. Its data is in the folder LocalSR-Data beside the app."
        );
        assert_eq!(DOWNLOAD_PAGE_URL, "https://localsr.com/download/#portable");
    }

    #[test]
    fn a_second_start_from_another_place_names_that_copy_and_one_from_here_does_not() {
        let own = tempfile::tempdir().unwrap();
        let other = tempfile::tempdir().unwrap();
        let own_exe = own.path().join("LocalSR.exe");
        let other_exe = other.path().join("LocalSR.exe");
        fs::write(&own_exe, b"").unwrap();
        fs::write(&other_exe, b"").unwrap();
        let args = |exe: &Path| vec![exe.to_string_lossy().into_owned(), "photo.png".into()];
        assert_eq!(
            other_copy(&args(&other_exe), Path::new("/"), &own_exe),
            Some(fs::canonicalize(other.path()).unwrap())
        );
        assert_eq!(other_copy(&args(&own_exe), Path::new("/"), &own_exe), None);
        // Relative to the folder it was started in.
        assert_eq!(
            other_copy(&["LocalSR.exe".into()], own.path(), &own_exe),
            None
        );
        // Started by name from PATH: nothing to compare, as today.
        assert_eq!(
            other_copy(&["LocalSR".into()], Path::new("/"), &own_exe),
            None
        );
        assert_eq!(other_copy(&[], Path::new("/"), &own_exe), None);
    }

    #[test]
    fn a_portable_copy_has_a_single_instance_name_of_its_own() {
        let copy = |data: &str| PortableCopy {
            data: PathBuf::from(data),
            read_only: None,
        };
        let id = "com.localsr.desktop.next";
        assert_eq!(single_instance_name(id, None), None);
        let stick = single_instance_name(id, Some(&copy("/media/a/LocalSR-Data"))).unwrap();
        assert!(stick.starts_with("com.localsr.desktop.next.portable_"));
        assert_eq!(
            Some(stick.clone()),
            single_instance_name(id, Some(&copy("/media/a/LocalSR-Data")))
        );
        assert_ne!(
            Some(stick),
            single_instance_name(id, Some(&copy("/media/b/LocalSR-Data")))
        );
    }

    #[test]
    fn the_data_folder_has_no_verbatim_prefix_on_windows() {
        assert_eq!(
            plain_path_on(true, PathBuf::from(r"\\?\E:\LocalSR\LocalSR.exe")),
            PathBuf::from(r"E:\LocalSR\LocalSR.exe")
        );
        // A share keeps its prefix: without it the path would name another place.
        assert_eq!(
            plain_path_on(true, PathBuf::from(r"\\?\UNC\nas\share\LocalSR.exe")),
            PathBuf::from(r"\\?\UNC\nas\share\LocalSR.exe")
        );
        assert_eq!(
            plain_path_on(false, PathBuf::from(r"\\?\E:\x")),
            PathBuf::from(r"\\?\E:\x")
        );
        let here = PathBuf::from("/Volumes/Stick/LocalSR/LocalSR");
        assert_eq!(plain_path(here.clone()), here);
    }

    #[cfg(not(windows))]
    #[test]
    fn folders_in_the_portable_folder_are_kept_relative_to_the_data_folder() {
        let copy = PortableCopy {
            data: PathBuf::from("/media/stick/LocalSR/LocalSR-Data"),
            read_only: None,
        };
        let stored = |path: &str| stored_path(&copy, path);
        assert_eq!(stored("/media/stick/LocalSR/LocalSR-Data/models"), "models");
        assert_eq!(
            stored("/media/stick/LocalSR/LocalSR-Data/models/big ones"),
            "models/big ones"
        );
        assert_eq!(stored("/media/stick/LocalSR/LocalSR-Data"), ".");
        assert_eq!(stored("/media/stick/LocalSR/Results"), "../Results");
        assert_eq!(
            stored("/media/stick/LocalSR/LocalSR-Data/../Results/./2026"),
            "../Results/2026"
        );
        assert_eq!(stored("/media/stick/LocalSR"), "..");
        // Outside the portable folder a path stays in full, also on the same drive.
        for outside in [
            "/media/stick/Photos/out",
            "/media/stick/LocalSR-old/Results",
            "/home/anna/Desktop",
            "",
        ] {
            assert_eq!(stored(outside), outside);
        }

        // The folder copied elsewhere finds them there; full paths stay as they were.
        let moved = PortableCopy {
            data: PathBuf::from("/Volumes/OTHER/Copy/LocalSR-Data"),
            read_only: None,
        };
        for (stored, full) in [
            ("models", "/Volumes/OTHER/Copy/LocalSR-Data/models"),
            (
                "models/big ones",
                "/Volumes/OTHER/Copy/LocalSR-Data/models/big ones",
            ),
            (".", "/Volumes/OTHER/Copy/LocalSR-Data"),
            ("../Results", "/Volumes/OTHER/Copy/Results"),
            (r"..\Results\2026", "/Volumes/OTHER/Copy/Results/2026"),
            ("..", "/Volumes/OTHER/Copy"),
            ("/media/stick/Photos/out", "/media/stick/Photos/out"),
            ("", ""),
        ] {
            assert_eq!(
                Path::new(&resolved_path(&moved, stored)),
                Path::new(full),
                "{stored}"
            );
        }
        for path in [
            "/media/stick/LocalSR/LocalSR-Data/models",
            "/media/stick/LocalSR/Results",
            "/media/stick/Photos/out",
        ] {
            assert_eq!(resolved_path(&copy, &stored(path)), path);
        }
    }

    #[cfg(windows)]
    #[test]
    fn a_stick_with_another_drive_letter_keeps_its_folders_on_windows() {
        let copy = PortableCopy {
            data: PathBuf::from(r"E:\LocalSR\LocalSR-Data"),
            read_only: None,
        };
        assert_eq!(
            stored_path(&copy, r"E:\LocalSR\LocalSR-Data\models"),
            "models"
        );
        assert_eq!(stored_path(&copy, r"E:\LocalSR\Results"), "../Results");
        assert_eq!(stored_path(&copy, r"D:\Photos"), r"D:\Photos");
        let moved = PortableCopy {
            data: PathBuf::from(r"F:\LocalSR\LocalSR-Data"),
            read_only: None,
        };
        assert_eq!(resolved_path(&moved, "../Results"), r"F:\LocalSR\Results");
        assert_eq!(
            resolved_path(&moved, "models"),
            r"F:\LocalSR\LocalSR-Data\models"
        );
        assert_eq!(resolved_path(&moved, r"D:\Photos"), r"D:\Photos");
    }

    #[test]
    fn a_save_to_folder_is_missing_when_neither_it_nor_its_parent_is_here() {
        let folder = tempfile::tempdir().unwrap();
        let here = folder.path().to_string_lossy().into_owned();
        assert!(!output_folder_missing(&here));
        // Made on the first save beside the photos.
        let beside = folder.path().join("LocalSR Results");
        assert!(!output_folder_missing(&beside.to_string_lossy()));
        let gone = folder.path().join("Anna").join("Desktop");
        assert!(output_folder_missing(&gone.to_string_lossy()));
        assert!(!output_folder_missing(""));

        let mut settings = crate::types::UiSettings {
            output_directory: gone.to_string_lossy().into_owned(),
            ..Default::default()
        };
        let copy = PortableCopy {
            data: folder.path().join(DATA_FOLDER),
            read_only: None,
        };
        let desktop = folder.path().join("Desktop");
        // An installed copy keeps its folder: a job then says what is wrong.
        assert_eq!(OutputFallback::apply(None, &mut settings, &desktop), None);
        assert_eq!(settings.output_directory, gone.to_string_lossy());
        let fallback = OutputFallback::apply(Some(&copy), &mut settings, &desktop).unwrap();
        assert_eq!(settings.output_directory, desktop.to_string_lossy());
        assert_eq!(
            fallback.notice(),
            format!(
                "Save to folder not found: {}. Until LocalSR quits, results are saved to {}. \
                 Reconnect the drive or choose another folder.",
                gone.display(),
                desktop.display()
            )
        );
        let mut saved = settings.clone();
        fallback.restore(&mut saved);
        assert_eq!(saved.output_directory, gone.to_string_lossy());
        saved.output_directory = "/chosen".into();
        fallback.restore(&mut saved);
        assert_eq!(saved.output_directory, "/chosen");
        let mut present = crate::types::UiSettings {
            output_directory: here.clone(),
            ..Default::default()
        };
        assert_eq!(
            OutputFallback::apply(Some(&copy), &mut present, &desktop),
            None
        );
        assert_eq!(present.output_directory, here);
    }

    #[test]
    fn the_engine_caches_go_into_the_data_folder_and_user_settings_win() {
        let copy = PortableCopy {
            data: PathBuf::from("/stick/LocalSR-Data"),
            read_only: None,
        };
        let cache = Path::new("/stick/LocalSR-Data/cache");
        let variables = engine_environment(Some(&copy), |name| name == "CUDA_CACHE_PATH");
        let get = |name: &str| {
            variables
                .iter()
                .find(|(variable, _)| *variable == name)
                .map(|(_, path)| path.clone())
        };
        assert_eq!(
            get("LOCALSR_WORK_DIR"),
            Some(cache.join("LocalSR").join("work"))
        );
        assert_eq!(
            get("LOCALSR_COREML_CACHE"),
            Some(cache.join("LocalSR").join("coreml"))
        );
        assert_eq!(
            get("LOCALSR_ONNX_GATE_CACHE"),
            Some(cache.join("LocalSR").join("gpu-checks"))
        );
        assert_eq!(
            get("LOCALSR_SPEED_TABLE"),
            Some(cache.join("LocalSR").join("speeds.json"))
        );
        assert_eq!(
            get("LOCALSR_PROBE_CACHE"),
            Some(cache.join("LocalSR").join("media-runtime.json"))
        );
        assert_eq!(
            get("LOCALSR_BENCHMARK_CACHE"),
            Some(cache.join("LocalSR").join("benchmark").join("v4"))
        );
        assert_eq!(get("TRITON_CACHE_DIR"), Some(cache.join("triton")));
        assert_eq!(get("CUDA_CACHE_PATH"), None);
        assert!(variables.iter().all(|(_, path)| path.starts_with(cache)));
        assert!(engine_environment(None, |_| false).is_empty());
    }

    #[test]
    fn cross_os_full_paths_stay_intact_and_fall_back_when_missing() {
        let folder = tempfile::tempdir().unwrap();
        let copy = PortableCopy {
            data: folder.path().join(DATA_FOLDER),
            read_only: None,
        };
        #[cfg(not(windows))]
        let desktop = folder.path().join("Desktop");

        for win_path in [r"D:\Results", r"D:\", r"D:/Results", r"\\nas\share\Results"] {
            assert_eq!(resolved_path(&copy, win_path), win_path);
            assert_eq!(
                stored_path(&copy, &resolved_path(&copy, win_path)),
                win_path
            );
            assert!(output_folder_missing_on(false, win_path), "{win_path}");
        }
        for unix_path in ["/Users/alice/Desktop", "/home/anna/Results"] {
            assert!(output_folder_missing_on(true, unix_path), "{unix_path}");
        }
        assert!(!output_folder_missing_on(true, ""));
        assert!(!output_folder_missing_on(false, ""));

        #[cfg(not(windows))]
        {
            let mut settings = crate::types::UiSettings {
                output_directory: r"D:\Results".into(),
                ..Default::default()
            };
            let fallback = OutputFallback::apply(Some(&copy), &mut settings, &desktop)
                .expect("Windows drive path on Unix should fall back to default output");
            assert_eq!(fallback.stored, r"D:\Results");
            assert_eq!(settings.output_directory, desktop.to_string_lossy());
            fallback.restore(&mut settings);
            assert_eq!(settings.output_directory, r"D:\Results");
        }
    }
}
