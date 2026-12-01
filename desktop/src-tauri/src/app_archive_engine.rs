//! Step 0 of smaller updates (docs/design/delta-updates.md): a Mac update with a changed
//! engine takes that engine from the signed app archive it downloads anyway, instead of
//! downloading the engine package a second time. `release_macos_beta.sh` builds the engine
//! package from the app's `Contents/Resources/engine`, so both hold the same files.
//!
//! Nothing here adds trust. The archive's bytes count only once their size, SHA-256 and
//! signature match what the signed release statement and the updater key vouch for. The
//! engine read from them must then be exactly the new engine's signed file list, the list and
//! the comparison a downloaded engine package must pass (`updates::verified_engine_list`,
//! `updates::require_listed_files`). Staging, the second check of the code files where they
//! lie, the handshake and the swap are those of every engine install
//! (`updates::stage_engine_with`, `StagedEngine::publish`). Whatever does not match makes the
//! update download the engine package, as every version before did.
use std::{
    collections::{HashMap, HashSet},
    fs,
    io::{self, Read},
    path::{Component, Path},
    sync::atomic::{AtomicBool, Ordering},
};

use flate2::read::GzDecoder;
use sha2::{Digest, Sha256};

use crate::{
    engine_files::EngineFileList,
    engine_payload::{self, InstalledEngineFile, ParsedManifest},
    error::{AppError, AppResult},
    update_storage,
    updates::{self, invalid, DownloadFile, EngineUpdate, UnpackedEngine},
};

/// The engine's folder in the app bundle, below the bundle's own folder (the Tauri updater
/// strips the bundle's name from every entry when it installs the app).
const ENGINE_FOLDER: [&str; 3] = ["Contents", "Resources", "engine"];
/// The room an engine install leaves beyond the engine, as `engine_payload::install_parts`.
const SPACE_MARGIN: u64 = 16 * 1024 * 1024;
/// Decoded bytes allowed after the archive's end, as `engine_payload::install_parts`.
const TRAILING: u64 = 1024 * 1024;
const CANCELLED: &str = "Update download cancelled";

/// Whether the app archive the update downloaded (`application`, in `directory`) holds the
/// new engine exactly as its signed file list names it, so the engine package need not be
/// downloaded. The manifest and the list must have been downloaded into `directory`. The
/// archive is read once as a stream; its bytes are held against `application` (size,
/// SHA-256, signature) as they are read, and the answer counts only if they pass. Nothing is
/// written. An error names the reason, and the update then downloads the engine package.
pub(crate) fn check(
    directory: &Path,
    application: &DownloadFile,
    engine: &EngineUpdate,
    public_key: &str,
    (os, arch): (&str, &str),
    cancel: &AtomicBool,
) -> AppResult<()> {
    let (_, list) = signed_list(directory, engine, public_key, os, arch)?;
    let key = updates::key(public_key)?;
    let signature = updates::signature(&application.signature)?;
    let reader = SignedReader {
        file: fs::File::open(directory.join(&application.name))?,
        digest: Sha256::new(),
        verifier: key
            .verify_stream(&signature)
            .map_err(|error| invalid(error.to_string()))?,
        size: 0,
        limit: application.size,
    };
    let mut archive = tar::Archive::new(GzDecoder::new(reader));
    let mut files: HashMap<String, (u64, String)> = HashMap::new();
    let listed_bytes: u64 = list.files.iter().map(|file| file.size).sum();
    let mut read = 0u64;
    walk(&mut archive, cancel, |relative, entry| {
        // The engine cannot hold more than its list: stop early on anything larger.
        read = read
            .checked_add(entry.size())
            .filter(|read| *read <= listed_bytes)
            .ok_or_else(|| invalid("The app archive's engine is larger than its file list"))?;
        // Nor more files, however small: an archive of empty files would otherwise be noted
        // and held name by name without end.
        if files.len() >= list.files.len() {
            return Err(invalid(
                "The app archive's engine holds more files than its file list",
            ));
        }
        files.insert(relative.to_owned(), engine_payload::sha256_reader(entry)?);
        Ok(())
    })?;
    // Read to the end, so the digest and the signature cover every byte.
    let mut decoder = archive.into_inner();
    if io::copy(&mut (&mut decoder).take(TRAILING + 1), &mut io::sink())? > TRAILING {
        return Err(invalid("The app archive has excess data after its end"));
    }
    let mut reader = decoder.into_inner();
    io::copy(&mut reader, &mut io::sink())?;
    reader.finish(application)?;
    let mut found: Vec<InstalledEngineFile> = files
        .into_iter()
        .map(|(path, (size, sha256))| InstalledEngineFile { path, size, sha256 })
        .collect();
    found.sort_by(|a, b| a.path.cmp(&b.path));
    require_list(&found, &list)
}

/// Unpack the engine of the app archive `bytes` (the bytes `updates::read_verified` returned)
/// into `engine_dir`, a new folder inside the staging folder of `updates::stage_engine_with`.
/// Every file is hashed where it lies after it was written and synced, and the files must be
/// exactly the signed list, as `updates::install_engine_package_for` requires of the parts.
pub(crate) fn unpack(
    bytes: &[u8],
    directory: &Path,
    engine: &EngineUpdate,
    public_key: &str,
    engine_dir: &Path,
    (os, arch): (&str, &str),
) -> AppResult<UnpackedEngine> {
    let (manifest, list) = signed_list(directory, engine, public_key, os, arch)?;
    let parent = engine_dir
        .parent()
        .ok_or_else(|| invalid("The engine folder has no parent"))?;
    if engine_payload::free_space(parent)? < manifest.unpacked_bytes.saturating_add(SPACE_MARGIN) {
        // The disk's fault, not the archive's: see `is_mismatch`.
        return Err(io::Error::new(
            io::ErrorKind::StorageFull,
            "Not enough free disk space to copy the engine from the app package",
        )
        .into());
    }
    fs::create_dir(engine_dir)?;
    let mut folders = HashSet::from([engine_dir.to_path_buf()]);
    let mut files = Vec::new();
    let mut written = 0u64;
    let mut archive = tar::Archive::new(GzDecoder::new(bytes));
    // Only ever new files: the unpacking must never delete one it wrote (two names that the
    // volume holds as one, such as the composed and decomposed forms of an accent on APFS).
    archive.set_overwrite(false);
    walk(&mut archive, &AtomicBool::new(false), |relative, entry| {
        // Never more than the manifest, whose size the free space was checked for.
        written = written
            .checked_add(entry.size())
            .filter(|written| *written <= manifest.unpacked_bytes)
            .ok_or_else(|| invalid("The app archive's engine exceeds its manifest"))?;
        if files.len() as u64 >= manifest.file_count {
            return Err(invalid("The app archive's engine exceeds its manifest"));
        }
        let destination = new_file(engine_dir, relative, &mut folders)?;
        update_storage::fault("app-engine-entry")?;
        // As `engine_payload::install_parts` unpacks: a new file, its mode and nothing else.
        entry.unpack(&destination)?;
        files.push(written_file(&destination, relative, entry.size())?);
        Ok(())
    })?;
    // The engine is durable before the swap renames it into place.
    for folder in &folders {
        update_storage::sync_dir(folder)?;
    }
    if files.len() as u64 != manifest.file_count || written != manifest.unpacked_bytes {
        return Err(invalid(
            "The app archive's engine differs from its manifest",
        ));
    }
    files.sort_by(|a, b| a.path.cmp(&b.path));
    require_list(&files, &list)?;
    Ok((files, list))
}

/// Whether `error`, from `unpack` or from the checks after it, says that the app archive
/// does not hold the signed engine (a difference from the list or the manifest, an unusable
/// layout or archive), which the parts would not share: the update then takes the parts for
/// the session. A failure of the disk (a full volume, a failed write, a failed sync) is an
/// `Io` error and says nothing of the archive; so the update stops and the next attempt starts
/// from the archive again. A name that already exists is an archive problem, not the disk's.
pub(crate) fn is_mismatch(error: &AppError) -> bool {
    !matches!(error, AppError::Io(io) if io.kind() != io::ErrorKind::AlreadyExists)
}

/// The new engine's verified manifest and signed file list, as every engine install reads
/// them, and its manifest's parts must be the parts the release statement names. No part is
/// downloaded here, so this is what binds the list (`EngineFileList::describes`) to this
/// release rather than to another build with the same engine id.
fn signed_list(
    directory: &Path,
    engine: &EngineUpdate,
    public_key: &str,
    os: &str,
    arch: &str,
) -> AppResult<(ParsedManifest, EngineFileList)> {
    let (_, manifest, list) =
        updates::verified_engine_list(directory, engine, public_key, os, arch)?;
    let stated = manifest.parts.len() == engine.parts.len()
        && manifest
            .parts
            .iter()
            .zip(&engine.parts)
            .all(|(part, file)| {
                part.filename == file.name && part.size == file.size && part.sha256 == file.sha256
            });
    if !stated {
        return Err(invalid(
            "The engine manifest does not list the engine parts of this release",
        ));
    }
    Ok((manifest, list))
}

/// The engine read from the archive must be exactly the signed list, by the comparison every
/// engine install makes. The error names the first difference, for the log.
fn require_list(found: &[InstalledEngineFile], list: &EngineFileList) -> AppResult<()> {
    updates::require_listed_files(found, list).map_err(|error| {
        let listed: HashMap<&str, &InstalledEngineFile> = list
            .files
            .iter()
            .map(|file| (file.path.as_str(), file))
            .collect();
        let present: HashSet<&str> = found.iter().map(|file| file.path.as_str()).collect();
        let reason = found
            .iter()
            .find_map(|file| match listed.get(file.path.as_str()) {
                None => Some(format!("not on the list: {}", file.path)),
                Some(entry) if *entry != file => Some(format!("different: {}", file.path)),
                Some(_) => None,
            })
            .or_else(|| {
                list.files
                    .iter()
                    .find(|file| !present.contains(file.path.as_str()))
                    .map(|file| format!("missing: {}", file.path))
            });
        match reason {
            Some(reason) => invalid(format!("{error} ({reason})")),
            None => error,
        }
    })
}

/// A new file `relative` in `engine_dir`, with its folders, which are noted for the sync. The
/// folders are made one at a time and each must be a real folder, never a link (as the parts
/// path's `unpack_in` checks that the parent lies inside the destination): a link planted in
/// the staging folder would otherwise take the write anywhere.
fn new_file(
    engine_dir: &Path,
    relative: &str,
    folders: &mut HashSet<std::path::PathBuf>,
) -> AppResult<std::path::PathBuf> {
    let destination = engine_dir.join(relative);
    let names = Path::new(relative)
        .parent()
        .ok_or_else(|| invalid("An engine file has no folder"))?;
    let mut folder = engine_dir.to_path_buf();
    plain_folder(&folder, false)?;
    for name in names.components() {
        folder.push(name);
        plain_folder(&folder, true)?;
        folders.insert(folder.clone());
    }
    Ok(destination)
}

/// `folder` is a real folder (no link), made if it is missing and `create` is set.
fn plain_folder(folder: &Path, create: bool) -> AppResult<()> {
    match fs::symlink_metadata(folder) {
        Ok(metadata) if metadata.is_dir() => Ok(()),
        Ok(_) => Err(invalid(
            "The engine folder being written holds a link or a file where a folder belongs",
        )),
        Err(error) if create && error.kind() == io::ErrorKind::NotFound => {
            fs::create_dir(folder)?;
            Ok(())
        }
        Err(error) => Err(error.into()),
    }
}

/// A file just written: synced, then hashed where it lies.
fn written_file(path: &Path, relative: &str, expected: u64) -> AppResult<InstalledEngineFile> {
    update_storage::sync_file(path)?;
    let (size, sha256) = engine_payload::sha256_file(path)?;
    if size != expected {
        return Err(invalid("An unpacked engine file has the wrong size"));
    }
    Ok(InstalledEngineFile {
        path: relative.to_owned(),
        size,
        sha256,
    })
}

/// Where an archive entry lies, seen from the engine.
enum Place {
    /// Outside the engine folder: the rest of the app.
    App,
    /// The bundle, `Contents`, `Resources` or the engine folder itself.
    Above,
    /// In the engine folder, by its path there.
    Engine(String),
}

/// Where `path` lies. Every entry must have plain names only and sit in the one bundle the
/// archive holds, as `release_macos_beta.sh` checks before it signs the archive.
fn place(path: &Path, bundle: &mut Option<String>) -> AppResult<Place> {
    let names = path
        .components()
        .map(|component| match component {
            Component::Normal(name) => name.to_str(),
            _ => None,
        })
        .collect::<Option<Vec<_>>>()
        .filter(|names| !names.is_empty())
        .ok_or_else(|| invalid("The app archive has an entry with an unsafe path"))?;
    match bundle {
        Some(bundle) if bundle != names[0] => {
            return Err(invalid("The app archive holds more than one bundle"));
        }
        Some(_) => {}
        None => *bundle = Some(names[0].to_owned()),
    }
    let rest = &names[1..];
    let shared = rest
        .iter()
        .zip(ENGINE_FOLDER)
        .take_while(|(name, folder)| **name == *folder)
        .count();
    if shared == rest.len() {
        return Ok(Place::Above);
    }
    if shared < ENGINE_FOLDER.len() {
        return Ok(Place::App);
    }
    let relative = rest[ENGINE_FOLDER.len()..].join("/");
    if !engine_payload::safe_relative(Path::new(&relative)) {
        return Err(invalid(
            "The app archive has an engine file with an unsafe path",
        ));
    }
    Ok(Place::Engine(relative))
}

/// Read the app archive and hand every regular file of its engine folder to `file`, by its
/// path in the engine. Folders are skipped (`file` creates the ones a file needs). Anything
/// else in the engine folder is refused, as the engine package and every updater since 0.4.0
/// refuse it: a link of either kind (wherever it points), a special file, a name that repeats
/// (in any case, as on a case-insensitive volume) and an unsafe path; so are a second bundle
/// and anything but a folder at the bundle, `Contents`, `Resources` or `engine`. The Tauri
/// bundler copies the engine into the app file by file, following links, so a released
/// archive holds none there.
fn walk<R: Read>(
    archive: &mut tar::Archive<R>,
    cancel: &AtomicBool,
    mut file: impl FnMut(&str, &mut tar::Entry<'_, R>) -> AppResult<()>,
) -> AppResult<()> {
    let mut bundle = None;
    let mut names = HashSet::new();
    for entry in archive.entries().map_err(unreadable)? {
        if cancel.load(Ordering::SeqCst) {
            return Err(invalid(CANCELLED));
        }
        let mut entry = entry.map_err(unreadable)?;
        let kind = entry.header().entry_type();
        // A global pax header describes the archive, not a file.
        if kind.is_pax_global_extensions() {
            continue;
        }
        let path = entry.path().map_err(unreadable)?.into_owned();
        let relative = match place(&path, &mut bundle)? {
            Place::App => continue,
            Place::Above if kind.is_dir() => continue,
            Place::Above => {
                return Err(invalid(
                    "The app archive's engine folder is not a plain folder",
                ));
            }
            Place::Engine(relative) => relative,
        };
        if kind.is_dir() {
            continue;
        }
        if !names.insert(relative.to_lowercase()) {
            return Err(invalid(format!(
                "The app archive names an engine file twice: {relative}"
            )));
        }
        if !kind.is_file() {
            return Err(invalid(format!(
                "The app archive's engine holds a link or a special file: {relative}"
            )));
        }
        file(&relative, &mut entry)?;
    }
    Ok(())
}

/// A tar header the reader cannot make sense of is the archive's layout, whatever the reader
/// calls it (`is_mismatch`).
fn unreadable(error: io::Error) -> AppError {
    invalid(format!(
        "The app archive cannot be read as an archive: {error}"
    ))
}

/// The downloaded archive, hashed and checked against its signature as it is read.
struct SignedReader<'a> {
    file: fs::File,
    digest: Sha256,
    verifier: minisign_verify::StreamVerifier<'a>,
    size: u64,
    limit: u64,
}

impl Read for SignedReader<'_> {
    fn read(&mut self, buffer: &mut [u8]) -> io::Result<usize> {
        let count = self.file.read(buffer)?;
        self.size += count as u64;
        if self.size > self.limit {
            return Err(io::Error::new(
                io::ErrorKind::InvalidData,
                "The app archive is larger than its signed size",
            ));
        }
        self.digest.update(&buffer[..count]);
        self.verifier.update(&buffer[..count]);
        Ok(count)
    }
}

impl SignedReader<'_> {
    /// Whether every byte read is the signed file's.
    fn finish(&mut self, file: &DownloadFile) -> AppResult<()> {
        let digest: String = self
            .digest
            .clone()
            .finalize()
            .iter()
            .map(|byte| format!("{byte:02x}"))
            .collect();
        if self.size != file.size || digest != file.sha256 {
            return Err(invalid("Update size or checksum verification failed"));
        }
        self.verifier
            .finalize()
            .map_err(|error| invalid(format!("Update signature verification failed: {error}")))
    }
}

#[cfg(test)]
pub(crate) mod test_fixture;

#[cfg(test)]
mod tests;
