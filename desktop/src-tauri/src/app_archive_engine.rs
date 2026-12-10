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
/// Maximum size of a single GNU long-name/link or PAX extended header record buffered by `tar`.
/// Capped at stream level before `tar::Archive` allocates memory for the extension payload.
const MAX_TAR_EXTENSION_BYTES: u64 = 1024 * 1024;
/// Hard ceiling on total decoded bytes across the entire `.app.tar.gz` (including skipped host
/// app members and tar headers) to stop gzip bombs before streamed signature completion.
const MAX_ARCHIVE_DECOMPRESSED_BYTES: u64 = 6 * 1024 * 1024 * 1024;
/// Slack above the signed engine's unpacked bytes for host app files and tar headers.
const HOST_APP_BUDGET_SLACK: u64 = 2 * 1024 * 1024 * 1024;
/// Maximum total tar entries across the archive (and tracked directory spellings).
const MAX_ARCHIVE_ENTRIES: usize = 100_000;
/// Maximum UTF-8 byte length of any tar member path in the archive.
const MAX_ARCHIVE_PATH_BYTES: usize = 4096;
const CANCELLED: &str = "Update download cancelled";

fn archive_decompressed_budget(listed_bytes: u64) -> u64 {
    listed_bytes
        .saturating_add(HOST_APP_BUDGET_SLACK)
        .min(MAX_ARCHIVE_DECOMPRESSED_BYTES)
}

/// Offline release-gate verification: stream a macOS `.app.tar.gz` through the exact same
/// bounded tar + gzip trailer + alias + list checks that the desktop updater executes.
pub fn verify_app_archive_against_list_file(
    archive_path: &Path,
    file_list_path: &Path,
) -> AppResult<()> {
    let list_bytes = fs::read(file_list_path)?;
    let list = EngineFileList::parse_unsigned(&list_bytes)?;
    let cancel = AtomicBool::new(false);
    let file = fs::File::open(archive_path)?;
    let listed_bytes: u64 = list.files.iter().map(|f| f.size).sum();
    verify_tar_gz_stream_with_budget(
        file,
        &list,
        &cancel,
        archive_decompressed_budget(listed_bytes),
        MAX_ARCHIVE_ENTRIES,
    )
}

fn verify_tar_gz_stream_with_budget<R: Read>(
    reader: R,
    list: &EngineFileList,
    cancel: &AtomicBool,
    max_decompressed_bytes: u64,
    max_entries: usize,
) -> AppResult<()> {
    let bounded = BoundedTarStream::with_limits(
        GzDecoder::new(reader),
        cancel,
        max_decompressed_bytes,
        max_entries,
    );
    let mut archive = tar::Archive::new(bounded);
    let mut files: HashMap<String, (u64, String)> = HashMap::new();
    let listed_bytes: u64 = list.files.iter().map(|file| file.size).sum();
    let mut read = 0u64;
    walk(&mut archive, cancel, max_entries, |relative, entry| {
        read = read
            .checked_add(entry.size())
            .filter(|read| *read <= listed_bytes)
            .ok_or_else(|| invalid("The app archive's engine is larger than its file list"))?;
        if files.len() >= list.files.len() {
            return Err(invalid(
                "The app archive's engine holds more files than its file list",
            ));
        }
        files.insert(relative.to_owned(), engine_payload::sha256_reader(entry)?);
        Ok(())
    })?;
    let mut decoder = archive.into_inner().into_inner();
    if io::copy(&mut (&mut decoder).take(TRAILING + 1), &mut io::sink())? > TRAILING {
        return Err(invalid("The app archive has excess data after its end"));
    }
    let mut inner = decoder.into_inner();
    io::copy(&mut inner, &mut io::sink())?;
    let mut found: Vec<InstalledEngineFile> = files
        .into_iter()
        .map(|(path, (size, sha256))| InstalledEngineFile { path, size, sha256 })
        .collect();
    found.sort_by(|a, b| a.path.cmp(&b.path));
    require_list(&found, list)
}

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
    let listed_bytes: u64 = list.files.iter().map(|file| file.size).sum();
    let bounded = BoundedTarStream::with_limits(
        GzDecoder::new(reader),
        cancel,
        archive_decompressed_budget(listed_bytes),
        MAX_ARCHIVE_ENTRIES,
    );
    let mut archive = tar::Archive::new(bounded);
    let mut files: HashMap<String, (u64, String)> = HashMap::new();
    let mut read = 0u64;
    walk(
        &mut archive,
        cancel,
        MAX_ARCHIVE_ENTRIES,
        |relative, entry| {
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
        },
    )?;
    // Read to the end, so the digest and the signature cover every byte.
    let mut decoder = archive.into_inner().into_inner();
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
    let never_cancel = AtomicBool::new(false);
    let mut archive = tar::Archive::new(BoundedTarStream::with_limits(
        GzDecoder::new(bytes),
        &never_cancel,
        archive_decompressed_budget(manifest.unpacked_bytes),
        MAX_ARCHIVE_ENTRIES,
    ));
    // Only ever new files: the unpacking must never delete one it wrote (two names that the
    // volume holds as one, such as the composed and decomposed forms of an accent on APFS).
    archive.set_overwrite(false);
    walk(
        &mut archive,
        &never_cancel,
        MAX_ARCHIVE_ENTRIES,
        |relative, entry| {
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
        },
    )?;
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
    max_entries: usize,
    mut file: impl FnMut(&str, &mut tar::Entry<'_, R>) -> AppResult<()>,
) -> AppResult<()> {
    let mut bundle = None;
    let mut seen_paths: Vec<String> = Vec::new();
    let mut dir_spellings: HashMap<(String, String), String> = HashMap::new();
    let mut file_keys: HashSet<String> = HashSet::new();
    let mut total_entries = 0usize;
    for entry in archive.entries().map_err(unreadable)? {
        if cancel.load(Ordering::SeqCst) {
            return Err(invalid(CANCELLED));
        }
        total_entries += 1;
        if total_entries > max_entries {
            return Err(invalid("The app archive exceeds the entry count limit"));
        }
        let mut entry = entry.map_err(unreadable)?;
        let kind = entry.header().entry_type();
        // A global pax header describes the archive, not a file.
        if kind.is_pax_global_extensions() {
            continue;
        }
        let path = entry.path().map_err(unreadable)?.into_owned();
        if path.as_os_str().len() > MAX_ARCHIVE_PATH_BYTES {
            return Err(invalid("The app archive has a path exceeding length limit"));
        }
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
            // Track directory entry spellings too so `Data/` and `data/` collide immediately.
            let parts: Vec<&str> = relative.split('/').collect();
            let mut parent_key = String::new();
            for component in parts {
                let key = crate::engine_chunks::filesystem_component_key(component);
                match dir_spellings.get(&(parent_key.clone(), key.clone())) {
                    Some(existing) if existing != component => {
                        return Err(invalid(format!(
                            "The app archive has case- or Unicode-colliding folders: {relative}"
                        )));
                    }
                    None => {
                        if dir_spellings.len() >= max_entries {
                            return Err(invalid(
                                "The app archive exceeds the directory count limit",
                            ));
                        }
                        dir_spellings
                            .insert((parent_key.clone(), key.clone()), component.to_owned());
                    }
                    Some(_) => {}
                }
                if !parent_key.is_empty() {
                    parent_key.push('/');
                }
                parent_key.push_str(&key);
            }
            continue;
        }
        // Reject file duplicates and parent-directory case/NFD aliases incrementally.
        let parts: Vec<&str> = relative.split('/').collect();
        let mut parent_key = String::new();
        for component in &parts[..parts.len() - 1] {
            let key = crate::engine_chunks::filesystem_component_key(component);
            match dir_spellings.get(&(parent_key.clone(), key.clone())) {
                Some(existing) if existing != component => {
                    return Err(invalid(format!(
                        "The app archive has case- or Unicode-colliding folders: {relative}"
                    )));
                }
                None => {
                    if dir_spellings.len() >= max_entries {
                        return Err(invalid("The app archive exceeds the directory count limit"));
                    }
                    dir_spellings
                        .insert((parent_key.clone(), key.clone()), (*component).to_owned());
                }
                Some(_) => {}
            }
            if !parent_key.is_empty() {
                parent_key.push('/');
            }
            parent_key.push_str(&key);
        }
        let leaf_key = crate::engine_chunks::filesystem_component_key(parts[parts.len() - 1]);
        let full_key = if parent_key.is_empty() {
            leaf_key
        } else {
            format!("{parent_key}/{leaf_key}")
        };
        if !file_keys.insert(full_key) {
            return Err(invalid(format!(
                "The app archive names an engine file twice: {relative}"
            )));
        }
        if !kind.is_file() {
            return Err(invalid(format!(
                "The app archive's engine holds a link or a special file: {relative}"
            )));
        }
        seen_paths.push(relative.clone());
        file(&relative, &mut entry)?;
    }
    crate::engine_chunks::check_no_filesystem_aliases(seen_paths.iter().map(String::as_str))?;
    Ok(())
}

/// Inspect tar headers as bytes flow from `GzDecoder` into `tar::Archive`:
/// - checks cancellation on every read,
/// - enforces an archive-wide decompressed byte budget and header entry limit across ALL
///   members (including skipped host-app entries and extension records),
/// - caps GNU long-name/link (`L`/`K`) and PAX (`x`/`g`) extension headers at
///   `MAX_TAR_EXTENSION_BYTES` before `tar` buffers them,
/// - rejects GNU sparse (`S`) and PAX `GNU.sparse.*` headers deterministically even if the raw
///   entry bytes would otherwise look normal.
pub(crate) struct BoundedTarStream<'a, R> {
    inner: R,
    cancel: &'a AtomicBool,
    block: [u8; 512],
    block_pos: usize,
    block_len: usize,
    payload_remaining: u64,
    inspect_pax: bool,
    pax_is_global: bool,
    pax_bytes: Vec<u8>,
    pending_pax_size: Option<u64>,
    total_decompressed: u64,
    max_decompressed: u64,
    header_entries: usize,
    max_header_entries: usize,
}

impl<'a, R: Read> BoundedTarStream<'a, R> {
    pub(crate) fn with_limits(
        inner: R,
        cancel: &'a AtomicBool,
        max_decompressed: u64,
        max_entries: usize,
    ) -> Self {
        Self {
            inner,
            cancel,
            block: [0u8; 512],
            block_pos: 0,
            block_len: 0,
            payload_remaining: 0,
            inspect_pax: false,
            pax_is_global: false,
            pax_bytes: Vec::new(),
            pending_pax_size: None,
            total_decompressed: 0,
            max_decompressed,
            header_entries: 0,
            // Allow up to 3x `max_entries` header blocks to cover GNU longname / PAX prefixes.
            max_header_entries: max_entries.saturating_mul(3),
        }
    }

    pub(crate) fn into_inner(self) -> R {
        self.inner
    }

    fn account_decompressed(&mut self, n: usize) -> io::Result<()> {
        self.total_decompressed = self.total_decompressed.saturating_add(n as u64);
        if self.total_decompressed > self.max_decompressed {
            return Err(io::Error::new(
                io::ErrorKind::InvalidData,
                "The app archive exceeds the decompressed size budget",
            ));
        }
        Ok(())
    }

    fn read_header_block(&mut self) -> io::Result<usize> {
        let mut filled = 0usize;
        while filled < 512 {
            if self.cancel.load(Ordering::SeqCst) {
                return Err(io::Error::new(io::ErrorKind::Interrupted, CANCELLED));
            }
            let n = self.inner.read(&mut self.block[filled..512])?;
            if n == 0 {
                break;
            }
            self.account_decompressed(n)?;
            filled += n;
        }
        self.block_pos = 0;
        self.block_len = filled;
        if filled < 512 || self.block.iter().all(|&b| b == 0) {
            self.pending_pax_size = None;
            return Ok(filled);
        }
        self.header_entries += 1;
        if self.header_entries > self.max_header_entries {
            return Err(io::Error::new(
                io::ErrorKind::InvalidData,
                "The app archive exceeds the header entry count limit",
            ));
        }
        let typeflag = self.block[156];
        let header_size = parse_tar_size(&self.block[124..136])?;
        if !verify_tar_checksum(&self.block) {
            return Err(io::Error::new(
                io::ErrorKind::InvalidData,
                "Invalid tar header checksum",
            ));
        }
        if typeflag == b'S' {
            return Err(io::Error::new(
                io::ErrorKind::InvalidData,
                "Sparse tar entries are not allowed",
            ));
        }
        let is_ext = matches!(typeflag, b'L' | b'K' | b'x' | b'g');
        let size = if is_ext {
            if header_size > MAX_TAR_EXTENSION_BYTES {
                return Err(io::Error::new(
                    io::ErrorKind::InvalidData,
                    "Tar extension header exceeds size limit",
                ));
            }
            header_size
        } else {
            self.pending_pax_size.take().unwrap_or(header_size)
        };
        let padded = size
            .checked_add(511)
            .map(|v| (v / 512) * 512)
            .ok_or_else(|| io::Error::new(io::ErrorKind::InvalidData, "Tar size overflow"))?;
        self.payload_remaining = padded;
        self.inspect_pax = matches!(typeflag, b'x' | b'g');
        self.pax_is_global = typeflag == b'g';
        self.pax_bytes.clear();
        Ok(filled)
    }
}

fn verify_tar_checksum(block: &[u8; 512]) -> bool {
    let Ok(expected) = parse_tar_size(&block[148..156]) else {
        return false;
    };
    let mut unsigned_sum: u64 = 0;
    let mut signed_sum: i64 = 0;
    for (idx, &byte) in block.iter().enumerate() {
        let v = if (148..156).contains(&idx) {
            b' '
        } else {
            byte
        };
        unsigned_sum += u64::from(v);
        signed_sum += i64::from(v as i8);
    }
    expected == unsigned_sum || (signed_sum >= 0 && expected == signed_sum as u64)
}

fn extract_pax_size(pax_bytes: &[u8], is_global: bool) -> io::Result<Option<u64>> {
    let mut pos = 0usize;
    let mut found = None;
    let mut seen_path = false;
    let mut seen_linkpath = false;
    while pos < pax_bytes.len() {
        let rest = &pax_bytes[pos..];
        let Some(sp) = rest.iter().position(|&b| b == b' ') else {
            return Err(io::Error::new(
                io::ErrorKind::InvalidData,
                "Malformed PAX record header",
            ));
        };
        let len_str = std::str::from_utf8(&rest[..sp])
            .map_err(|_| io::Error::new(io::ErrorKind::InvalidData, "Invalid PAX record length"))?;
        let rec_len: usize = len_str
            .parse()
            .map_err(|_| io::Error::new(io::ErrorKind::InvalidData, "Invalid PAX record length"))?;
        if rec_len <= sp + 2
            || pos
                .checked_add(rec_len)
                .is_none_or(|end| end > pax_bytes.len())
        {
            return Err(io::Error::new(
                io::ErrorKind::InvalidData,
                "Out-of-bounds PAX record length",
            ));
        }
        let rec = &pax_bytes[pos + sp + 1..pos + rec_len];
        if rec.last() != Some(&b'\n') {
            return Err(io::Error::new(
                io::ErrorKind::InvalidData,
                "Unterminated PAX record",
            ));
        }
        let body = &rec[..rec.len() - 1];
        if let Some(eq) = body.iter().position(|&b| b == b'=') {
            let key = &body[..eq];
            let val = &body[eq + 1..];
            if key == b"size" {
                if is_global {
                    return Err(io::Error::new(
                        io::ErrorKind::InvalidData,
                        "Global PAX size overrides are not allowed",
                    ));
                }
                if found.is_some() {
                    return Err(io::Error::new(
                        io::ErrorKind::InvalidData,
                        "Duplicate PAX size record",
                    ));
                }
                let text = std::str::from_utf8(val).map_err(|_| {
                    io::Error::new(io::ErrorKind::InvalidData, "Invalid PAX size value")
                })?;
                let parsed: u64 = text.parse().map_err(|_| {
                    io::Error::new(io::ErrorKind::InvalidData, "Invalid PAX size value")
                })?;
                found = Some(parsed);
            } else if key == b"path" {
                if is_global {
                    return Err(io::Error::new(
                        io::ErrorKind::InvalidData,
                        "Global PAX path overrides are not allowed",
                    ));
                }
                if seen_path {
                    return Err(io::Error::new(
                        io::ErrorKind::InvalidData,
                        "Duplicate PAX path record",
                    ));
                }
                seen_path = true;
            } else if key == b"linkpath" {
                if is_global {
                    return Err(io::Error::new(
                        io::ErrorKind::InvalidData,
                        "Global PAX linkpath overrides are not allowed",
                    ));
                }
                if seen_linkpath {
                    return Err(io::Error::new(
                        io::ErrorKind::InvalidData,
                        "Duplicate PAX linkpath record",
                    ));
                }
                seen_linkpath = true;
            }
        }
        pos += rec_len;
    }
    Ok(found)
}

fn parse_tar_size(field: &[u8]) -> io::Result<u64> {
    if field.is_empty() {
        return Ok(0);
    }
    if (field[0] & 0x80) != 0 {
        // GNU base-256 positive integer encoding.
        if (field[0] & 0x40) != 0 {
            return Err(io::Error::new(
                io::ErrorKind::InvalidData,
                "Negative tar size",
            ));
        }
        let mut value = u64::from(field[0] & 0x3f);
        for &byte in &field[1..] {
            value = value
                .checked_mul(256)
                .ok_or_else(|| io::Error::new(io::ErrorKind::InvalidData, "Tar size overflow"))?
                | u64::from(byte);
        }
        return Ok(value);
    }
    let trimmed = std::str::from_utf8(field)
        .map_err(|_| io::Error::new(io::ErrorKind::InvalidData, "Invalid tar octal size"))?
        .trim_matches(|c: char| c == '\0' || c == ' ');
    if trimmed.is_empty() {
        return Ok(0);
    }
    u64::from_str_radix(trimmed, 8)
        .map_err(|_| io::Error::new(io::ErrorKind::InvalidData, "Invalid tar octal size"))
}

fn contains_bytes(haystack: &[u8], needle: &[u8]) -> bool {
    !needle.is_empty() && haystack.windows(needle.len()).any(|w| w == needle)
}

impl<R: Read> Read for BoundedTarStream<'_, R> {
    fn read(&mut self, buf: &mut [u8]) -> io::Result<usize> {
        if buf.is_empty() {
            return Ok(0);
        }
        if self.cancel.load(Ordering::SeqCst) {
            return Err(io::Error::new(io::ErrorKind::Interrupted, CANCELLED));
        }
        if self.block_pos < self.block_len {
            let avail = self.block_len - self.block_pos;
            let n = avail.min(buf.len());
            buf[..n].copy_from_slice(&self.block[self.block_pos..self.block_pos + n]);
            self.block_pos += n;
            return Ok(n);
        }
        if self.payload_remaining > 0 {
            let want = (self.payload_remaining as usize).min(buf.len());
            let n = self.inner.read(&mut buf[..want])?;
            self.account_decompressed(n)?;
            self.payload_remaining -= n as u64;
            if self.inspect_pax && n > 0 {
                self.pax_bytes.extend_from_slice(&buf[..n]);
                if contains_bytes(&self.pax_bytes, b"GNU.sparse.") {
                    return Err(io::Error::new(
                        io::ErrorKind::InvalidData,
                        "PAX sparse tar entries are not allowed",
                    ));
                }
            }
            if self.payload_remaining == 0 && self.inspect_pax {
                let raw_size = self.pax_bytes.len();
                let trimmed = self
                    .pax_bytes
                    .iter()
                    .rposition(|&b| b != 0)
                    .map_or(0, |idx| idx + 1);
                let _ = raw_size;
                if let Some(sz) = extract_pax_size(&self.pax_bytes[..trimmed], self.pax_is_global)?
                {
                    self.pending_pax_size = Some(sz);
                }
                self.inspect_pax = false;
                self.pax_is_global = false;
                self.pax_bytes.clear();
            }
            return Ok(n);
        }
        let filled = self.read_header_block()?;
        if filled == 0 {
            return Ok(0);
        }
        let n = filled.min(buf.len());
        buf[..n].copy_from_slice(&self.block[..n]);
        self.block_pos = n;
        Ok(n)
    }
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
