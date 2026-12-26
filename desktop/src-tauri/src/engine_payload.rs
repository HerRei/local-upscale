//! Install a frozen worker from verified payload parts: the parts beside the Windows CUDA
//! installer, or an updater's engine package on any edition. This does not download
//! packages or manage a Python environment.
use std::{
    collections::HashSet,
    fs::{self, File},
    io::{self, Read, Seek, SeekFrom},
    path::{Component, Path, PathBuf},
};

use crate::update_storage;
use flate2::read::GzDecoder;
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};

#[derive(Clone, Debug, Deserialize, Serialize, PartialEq, Eq)]
pub struct InstalledEngineFile {
    pub path: String,
    pub size: u64,
    pub sha256: String,
}

#[derive(Clone, Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ManifestPart {
    pub filename: String,
    pub size: u64,
    pub sha256: String,
}

#[derive(Clone, Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ParsedManifest {
    pub schema_version: u32,
    pub format: String,
    pub backend: String,
    #[serde(default)]
    pub version: Option<String>,
    #[serde(default)]
    pub os: Option<String>,
    #[serde(default)]
    pub arch: Option<String>,
    #[serde(default)]
    pub protocol_version: Option<u32>,
    #[serde(default)]
    pub engine_id: Option<String>,
    pub file_count: u64,
    pub unpacked_bytes: u64,
    pub parts: Vec<ManifestPart>,
}

pub fn parse_manifest(manifest: &[u8]) -> io::Result<ParsedManifest> {
    let manifest: ParsedManifest =
        serde_json::from_slice(manifest).map_err(|error| invalid(error.to_string()))?;
    let valid_schema = match manifest.schema_version {
        1 => {
            manifest.version.is_none()
                && manifest.os.is_none()
                && manifest.arch.is_none()
                && manifest.protocol_version.is_none()
                && manifest.engine_id.is_none()
        }
        2 => {
            let valid_version = manifest
                .version
                .as_deref()
                .is_some_and(|v| semver::Version::parse(v).is_ok());
            let valid_os = manifest
                .os
                .as_deref()
                .is_some_and(|o| matches!(o, "windows" | "linux" | "macos"));
            let valid_arch = manifest.arch.as_deref().is_some_and(|a| {
                !a.is_empty() && a.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'_')
            });
            let valid_protocol = manifest.protocol_version.is_some_and(|p| p > 0);
            let valid_engine_id = manifest
                .engine_id
                .as_deref()
                .is_some_and(crate::updates::safe_id);
            valid_version && valid_os && valid_arch && valid_protocol && valid_engine_id
        }
        _ => false,
    };
    if !valid_schema
        || manifest.format != "tar.gz.parts"
        // scripts/prepare_engine_payload.py BACKENDS: one per edition's engine.
        || !matches!(
            manifest.backend.as_str(),
            "CUDA" | "CUDA12" | "ROCM" | "CPU" | "MPS" | "DIRECTML" | "XPU" | "QNN"
        )
        || manifest.parts.is_empty()
        || manifest.parts.len() > 64
        || manifest.file_count == 0
        || manifest.file_count > 100_000
        || manifest.unpacked_bytes == 0
        || manifest.unpacked_bytes > 100 * 1024u64.pow(3)
    {
        return Err(invalid("unsupported or invalid engine payload manifest"));
    }
    let mut names = HashSet::new();
    for part in &manifest.parts {
        let name = Path::new(&part.filename);
        if !safe_relative(name)
            || name.components().count() != 1
            // Case-insensitive volumes read two spellings as one file.
            || !names.insert(part.filename.to_lowercase())
            || part.size == 0
            || part.size >= 2 * 1024u64.pow(3)
            || part.sha256.len() != 64
            || !part
                .sha256
                .bytes()
                .all(|c| c.is_ascii_hexdigit() && !c.is_ascii_uppercase())
        {
            return Err(invalid("invalid or duplicate engine payload part"));
        }
    }
    Ok(manifest)
}

fn invalid(message: impl Into<String>) -> io::Error {
    io::Error::new(io::ErrorKind::InvalidData, message.into())
}

/// The name an archive entry is known by when unpacked: its components in lower case,
/// so `d//f`, `d/./f` and `D/F` are one file and a later entry cannot replace an
/// earlier one under another spelling.
fn entry_key(path: &Path) -> String {
    path.components()
        .map(|part| part.as_os_str().to_string_lossy().to_lowercase())
        .collect::<Vec<_>>()
        .join("/")
}

pub(crate) fn canonical_relative_path(path: &Path) -> String {
    path.components()
        .map(|part| part.as_os_str().to_string_lossy().into_owned())
        .collect::<Vec<_>>()
        .join("/")
}

pub(crate) fn safe_relative(path: &Path) -> bool {
    !path.as_os_str().is_empty()
        && path
            .components()
            .all(|part| matches!(part, Component::Normal(_)))
        && !path.to_string_lossy().contains(['\\', ':'])
}

// Hash exactly the bytes supplied to gzip/tar, and finish every part before
// publishing extraction. An open descriptor alone does not stop in-place writes.
struct VerifiedPart {
    file: File,
    expected: ManifestPart,
    digest: Sha256,
    bytes: u64,
}
impl Read for VerifiedPart {
    fn read(&mut self, buffer: &mut [u8]) -> io::Result<usize> {
        if buffer.is_empty() {
            return Ok(0);
        }
        let count = self.file.read(buffer)?;
        self.digest.update(&buffer[..count]);
        self.bytes += count as u64;
        if self.bytes > self.expected.size {
            return Err(invalid(format!(
                "engine payload exceeds its manifest: {}",
                self.expected.filename
            )));
        }
        if count == 0 {
            let actual: String = self
                .digest
                .clone()
                .finalize()
                .iter()
                .map(|byte| format!("{byte:02x}"))
                .collect();
            if self.bytes != self.expected.size || actual != self.expected.sha256 {
                return Err(invalid(format!(
                    "engine payload checksum mismatch: {}",
                    self.expected.filename
                )));
            }
        }
        Ok(count)
    }
}
struct PartsReader {
    files: std::vec::IntoIter<VerifiedPart>,
    current: Option<VerifiedPart>,
}

impl Read for PartsReader {
    fn read(&mut self, buffer: &mut [u8]) -> io::Result<usize> {
        if buffer.is_empty() {
            return Ok(0);
        }
        loop {
            if self.current.is_none() {
                self.current = self.files.next();
            }
            let Some(current) = self.current.as_mut() else {
                return Ok(0);
            };
            let count = current.read(buffer)?;
            if count != 0 {
                return Ok(count);
            }
            self.current = None;
        }
    }
}

#[cfg(test)]
thread_local! {
    static AFTER_PART_VERIFICATION: std::cell::RefCell<Option<Box<dyn FnOnce()>>> = const { std::cell::RefCell::new(None) };
}

#[cfg(test)]
thread_local! {
    /// Pretend the engine's volume has this much free space.
    pub(crate) static FREE_SPACE: std::cell::Cell<Option<u64>> = const { std::cell::Cell::new(None) };
}

pub(crate) fn free_space(folder: &Path) -> io::Result<u64> {
    #[cfg(test)]
    if let Some(bytes) = FREE_SPACE.with(|bytes| bytes.get()) {
        return Ok(bytes);
    }
    crate::free_space::available(folder)
}

/// Whether `name` is `<prefix><process id>`, a folder an installation names.
fn installation_folder(name: &str, kind: &str) -> bool {
    name.strip_prefix(&format!("engine.{kind}-"))
        .is_some_and(|pid| !pid.is_empty() && pid.bytes().all(|byte| byte.is_ascii_digit()))
}

/// The folder an engine folder sits in. For a bare name such as `engine` that is the
/// current folder: `Path::parent` gives an empty path there, which no call accepts.
fn parent_folder(destination: &Path) -> Option<&Path> {
    destination.parent().map(|parent| {
        if parent.as_os_str().is_empty() {
            Path::new(".")
        } else {
            parent
        }
    })
}

/// Whether `folder` holds the worker of a whole engine.
fn has_worker(folder: &Path) -> bool {
    ["localsr-worker.exe", "localsr-worker"]
        .iter()
        .any(|name| fs::symlink_metadata(folder.join(name)).is_ok_and(|meta| meta.is_file()))
}

/// The installer-written id identifies newer engines; legacy payloads have only the
/// distinctive frozen-worker executable. Require a real directory and a regular marker
/// or worker file before treating a previous folder as a LocalSR engine.
fn recognizable_engine(folder: &Path) -> bool {
    let Ok(meta) = fs::symlink_metadata(folder) else {
        return false;
    };
    #[cfg(windows)]
    {
        use std::os::windows::fs::MetadataExt;
        if meta.file_attributes() & 0x400 != 0 {
            return false;
        }
    }
    meta.is_dir() && (bundled_engine_id(folder).is_some() || has_worker(folder))
}

fn kept_engine_path(parent: &Path) -> PathBuf {
    parent.join(format!("engine.kept-{}", uuid::Uuid::new_v4()))
}

/// Undo what a killed installation left in the engine's folder: a half-unpacked
/// `engine.installing-*` and a half-deleted `engine.deleting-*` go, and an engine that
/// was moved aside but not replaced (`engine.previous-*` with no `engine`) takes its
/// place again. Only folders of those names are touched. Older installers could move a
/// foreign folder to `previous`, so keep it aside if it cannot be recognized as ours.
/// A previous engine without its worker is never put in place.
pub fn recover_install(destination: &Path) -> io::Result<()> {
    let Some(parent) = parent_folder(destination) else {
        return Ok(());
    };
    let mut previous = Vec::new();
    for entry in fs::read_dir(parent)? {
        let entry = entry?;
        let name = entry.file_name().to_string_lossy().into_owned();
        let kind = if installation_folder(&name, "previous") {
            "previous"
        } else if installation_folder(&name, "installing") || installation_folder(&name, "deleting")
        {
            "leftover"
        } else {
            continue;
        };
        let path = entry.path();
        // Previous entries might contain a user's files. A plain file or link under
        // installing/deleting is removed itself, never followed.
        if kind == "previous" {
            previous.push(path);
        } else if !fs::symlink_metadata(&path)?.file_type().is_dir() {
            fs::remove_file(&path)?;
        } else {
            fs::remove_dir_all(&path)?;
        }
    }
    let mut restored = fs::symlink_metadata(destination).is_ok();
    for path in previous {
        if !recognizable_engine(&path) {
            let kept = kept_engine_path(parent);
            crate::commands::rename_no_replace(&path, &kept)?;
            eprintln!("Kept the existing engine folder at {}", kept.display());
        } else if !restored && has_worker(&path) {
            fs::rename(path, destination)?;
            restored = true;
        } else {
            fs::remove_dir_all(path)?;
        }
    }
    Ok(())
}

/// At start: put back the engine that a killed installation moved aside beside the
/// executable (the Windows installer's `engine` folder), so the application never starts
/// without one until the next installation.
pub fn recover_beside(executable: &Path) {
    if let Some(parent) = executable.parent() {
        let _ = recover_install(&parent.join("engine"));
    }
}

pub(crate) fn sha256_file(path: &Path) -> io::Result<(u64, String)> {
    let mut file = File::open(path)?;
    sha256_reader(&mut file)
}

pub(crate) fn sha256_reader(reader: &mut impl Read) -> io::Result<(u64, String)> {
    let mut digest = Sha256::new();
    let mut buffer = vec![0u8; 1024 * 1024];
    let mut size = 0u64;
    loop {
        let count = reader.read(&mut buffer)?;
        if count == 0 {
            break;
        }
        digest.update(&buffer[..count]);
        size = size
            .checked_add(count as u64)
            .ok_or_else(|| invalid("file size overflow"))?;
    }
    let hex = digest
        .finalize()
        .iter()
        .map(|byte| format!("{byte:02x}"))
        .collect();
    Ok((size, hex))
}

/// The file in an engine folder the installer unpacked (`--install-engine`) that names the
/// engine id of its manifest. A Windows CUDA host runs the engine beside it only when this
/// names the engine the host was built for (`updates::bundled_engine_is_hosts`): an update
/// the updater manages keeps that folder as an earlier version left it. Every install swaps
/// the whole folder, so an install that writes no name (an older version's) drops it.
pub const BUNDLED_ENGINE_ID_FILE: &str = "localsr-engine-id.txt";

/// The engine id the installer wrote into `engine_dir`, if it wrote one.
pub fn bundled_engine_id(engine_dir: &Path) -> Option<String> {
    let path = engine_dir.join(BUNDLED_ENGINE_ID_FILE);
    let metadata = fs::symlink_metadata(&path).ok()?;
    if !metadata.is_file() || metadata.len() > 512 {
        return None;
    }
    let id = fs::read_to_string(path).ok()?.trim().to_owned();
    crate::updates::safe_id(&id).then_some(id)
}

/// The installer's install (`--install-engine`): the engine, named by its manifest's id.
pub fn install(manifest_path: &Path, source: &Path, destination: &Path) -> io::Result<()> {
    install_parts(&fs::read(manifest_path)?, source, destination, true).map(|_| ())
}

/// Install from manifest bytes the caller has verified, so a manifest file replaced
/// after verification is never read.
pub fn install_manifest_with_files(
    manifest: &[u8],
    source: &Path,
    destination: &Path,
) -> io::Result<Vec<InstalledEngineFile>> {
    install_parts(manifest, source, destination, false)
}

fn install_parts(
    manifest: &[u8],
    source: &Path,
    destination: &Path,
    name_engine: bool,
) -> io::Result<Vec<InstalledEngineFile>> {
    let manifest = parse_manifest(manifest)?;
    let parent = parent_folder(destination).ok_or_else(|| invalid("missing engine parent"))?;
    if destination.file_name().is_none_or(|name| name != "engine") {
        return Err(invalid("engine destination must be an engine directory"));
    }
    if free_space(parent)? < manifest.unpacked_bytes + 16 * 1024 * 1024 {
        return Err(invalid(
            "not enough free space to install the inference engine",
        ));
    }
    let mut files = Vec::new();
    let mut problems = Vec::new();
    for part in &manifest.parts {
        let name = Path::new(&part.filename);
        let mut file = match File::open(source.join(name)) {
            Ok(file) => file,
            Err(error) => {
                problems.push(format!("{}: {error}", part.filename));
                continue;
            }
        };
        if file.metadata()?.len() != part.size {
            problems.push(format!("incomplete payload: {}", part.filename));
            continue;
        }
        let mut digest = Sha256::new();
        let mut buffer = vec![0u8; 1024 * 1024];
        loop {
            let count = file.read(&mut buffer)?;
            if count == 0 {
                break;
            }
            digest.update(&buffer[..count]);
        }
        let actual: String = digest
            .finalize()
            .iter()
            .map(|byte| format!("{byte:02x}"))
            .collect();
        if actual != part.sha256 {
            problems.push(format!(
                "engine payload checksum mismatch: {}",
                part.filename
            ));
            continue;
        }
        file.seek(SeekFrom::Start(0))?;
        files.push(VerifiedPart {
            file,
            expected: ManifestPart {
                filename: part.filename.clone(),
                size: part.size,
                sha256: part.sha256.clone(),
            },
            digest: Sha256::new(),
            bytes: 0,
        });
    }
    if !problems.is_empty() {
        return Err(invalid(problems.join("; ")));
    }
    #[cfg(test)]
    AFTER_PART_VERIFICATION.with(|hook| {
        if let Some(hook) = hook.borrow_mut().take() {
            hook();
        }
    });
    recover_install(destination)?;
    let staging = parent.join(format!("engine.installing-{}", std::process::id()));
    let deleting = parent.join(format!("engine.deleting-{}", std::process::id()));
    update_storage::fault("staging-create")?;
    fs::create_dir(&staging)?;
    let result = (|| {
        let reader = PartsReader {
            files: files.into_iter(),
            current: None,
        };
        let mut archive = tar::Archive::new(GzDecoder::new(reader));
        // Only new files: an entry must never delete a file already unpacked and hashed
        // (two names the volume holds as one, such as an accent composed and decomposed).
        archive.set_overwrite(false);
        let mut count = 0u64;
        let mut bytes = 0u64;
        let mut paths = HashSet::new();
        let mut installed_files = Vec::new();
        // The folders that now hold unpacked files, to be made durable with them.
        let mut folders = HashSet::from([staging.clone()]);
        for entry in archive.entries()? {
            let mut entry = entry?;
            let relative = entry.path()?.into_owned();
            if !safe_relative(&relative)
                || !entry.header().entry_type().is_file()
                || !paths.insert(entry_key(&relative))
            {
                return Err(invalid(
                    "unsafe, duplicate, or non-file engine archive entry",
                ));
            }
            let expected_size = entry.size();
            bytes = bytes
                .checked_add(expected_size)
                .ok_or_else(|| invalid("engine size overflow"))?;
            count += 1;
            if bytes > manifest.unpacked_bytes || count > manifest.file_count {
                return Err(invalid("engine archive exceeds its manifest"));
            }
            update_storage::fault("extract-entry")?;
            if !entry.unpack_in(&staging)? {
                return Err(invalid("engine archive escaped its destination"));
            }
            let unpacked = staging.join(&relative);
            update_storage::sync_file(&unpacked)?;
            let (actual_size, sha256) = sha256_file(&unpacked)?;
            if actual_size != expected_size {
                return Err(invalid("unpacked engine file size mismatch"));
            }
            installed_files.push(InstalledEngineFile {
                path: canonical_relative_path(&relative),
                size: actual_size,
                sha256,
            });
            let mut folder = unpacked.parent();
            while let Some(path) = folder.filter(|path| path.starts_with(&staging)) {
                if !folders.insert(path.to_path_buf()) {
                    break;
                }
                folder = path.parent();
            }
        }
        // Finish decoding to verify the gzip checksum, with a bounded padding allowance.
        let mut decoded = archive.into_inner();
        let mut tail = (&mut decoded).take(1024 * 1024 + 1);
        if io::copy(&mut tail, &mut io::sink())? > 1024 * 1024 {
            return Err(invalid("excess trailing engine archive data"));
        }
        // gzip can finish without another underlying read: explicitly reach EOF on
        // the compressed parts so the final part's digest is checked as well.
        io::copy(&mut decoded.into_inner(), &mut io::sink())?;
        if count != manifest.file_count || bytes != manifest.unpacked_bytes || !has_worker(&staging)
        {
            return Err(invalid("engine archive is incomplete"));
        }
        if let Some(id) = manifest.engine_id.as_deref().filter(|_| name_engine) {
            let marker = staging.join(BUNDLED_ENGINE_ID_FILE);
            if fs::symlink_metadata(&marker).is_ok() {
                return Err(invalid("the engine archive names its own engine id file"));
            }
            fs::write(&marker, id)?;
            update_storage::sync_file(&marker)?;
        }
        // The new engine is on disk before it is renamed into place and the old one goes.
        for folder in &folders {
            update_storage::sync_dir(folder)
                .map_err(|error| io::Error::other(error.to_string()))?;
        }
        let had_destination = fs::symlink_metadata(destination).is_ok();
        // A manual install can target a directory chosen by the user. Move an unknown
        // engine aside under a name recovery will never delete, even if the install crashes.
        let preserve_backup = name_engine && had_destination && !recognizable_engine(destination);
        let backup = if preserve_backup {
            kept_engine_path(parent)
        } else {
            parent.join(format!("engine.previous-{}", std::process::id()))
        };
        if had_destination {
            update_storage::fault("backup-rename")?;
            if preserve_backup {
                crate::commands::rename_no_replace(destination, &backup)?;
            } else {
                fs::rename(destination, &backup)?;
            }
        }
        let installed = update_storage::fault("install-rename")
            .and_then(|()| fs::rename(&staging, destination));
        if let Err(error) = installed {
            if had_destination {
                fs::rename(&backup, destination)?;
            }
            return Err(error);
        }
        // Both renames are durable before the old engine goes.
        update_storage::sync_dir(parent).map_err(|error| io::Error::other(error.to_string()))?;
        update_storage::fault("backup-remove")?;
        if preserve_backup {
            eprintln!("Kept the existing engine folder at {}", backup.display());
        } else if backup.exists() {
            // Deleting is not atomic: under its own name a half-deleted engine is never
            // mistaken for the engine that was moved aside.
            fs::rename(&backup, &deleting)?;
            update_storage::fault("backup-delete")?;
            fs::remove_dir_all(&deleting)?;
        }
        installed_files.sort_by(|a, b| a.path.cmp(&b.path));
        Ok(installed_files)
    })();
    if staging.exists() {
        let _ = fs::remove_dir_all(&staging);
    }
    result
}

pub fn run_arguments(arguments: &[std::ffi::OsString]) -> Option<i32> {
    if arguments
        .get(1)
        .is_none_or(|argument| argument != "--install-engine")
    {
        return None;
    }
    if let Err(error) = crate::distribution::require_direct_updates() {
        eprintln!("{error}");
        return Some(1);
    }
    if arguments.len() != 5 {
        eprintln!("expected --install-engine MANIFEST PAYLOAD_DIRECTORY ENGINE_DIRECTORY");
        return Some(1);
    }
    Some(
        match install(
            Path::new(&arguments[2]),
            Path::new(&arguments[3]),
            Path::new(&arguments[4]),
        ) {
            Ok(()) => 0,
            Err(error) => {
                eprintln!("Engine installation failed: {error}");
                1
            }
        },
    )
}

#[cfg(test)]
mod tests;
