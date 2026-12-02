//! Content-defined chunk store and atomic bundle swapper for macOS `.app` updates
//! (step 2 of `docs/design/delta-updates.md`).
//!
//! Each macOS release publishes a signed, zstd-compressed bundle chunk index
//! (`<stem>.app-chunks.json.zst`) bound by `archive_sha256` to the signed `ReleaseStatement`
//! (and by `engine_files_sha256` to the signed `EngineFileList`), plus one or more pack files
//! (`<stem>.app-chunks.pack-0001`, …) holding zstd-compressed FastCDC chunks.
//!
//! At download time, LocalSR scans the running `.app` bundle and any installed engines read-only,
//! fetches only missing chunks via HTTP 206 Range requests, and builds a fresh candidate `.app`
//! bundle inside `updates/app-delta-build/<version>/`. At install time, it re-verifies every
//! file, mode, and internal symlink against the signed index, copies/clones the bundle beside
//! the running `.app`, checks `codesign --verify --deep --strict`, `TeamIdentifier`, Gatekeeper
//! (`spctl`), and `--headless-update-version`, swaps atomically via `renamex_np(..., RENAME_SWAP)`,
//! re-checks the swapped bundle, and rolls back automatically on failure or crash recovery.
//!
//! Any pre-swap failure or non-writable install folder (or App Translocation) falls back cleanly
//! to step 0 (the signed `.app.tar.gz` archive installed by the Tauri updater) with no privilege
//! escalation.

use std::{
    collections::{HashMap, HashSet},
    fs::{self, File, OpenOptions},
    io::{self, Read, Seek, SeekFrom, Write},
    path::{Component, Path, PathBuf},
    sync::{
        atomic::{AtomicBool, Ordering},
        Arc,
    },
};

use fastcdc::v2020::StreamCDC;
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};

use crate::{
    engine_chunks::{
        self, apply_file_mode, check_no_filesystem_aliases, clone_or_copy_into_new,
        collect_plain_files, decompress_chunk_exact, decompress_zstd_bounded, file_mode_of,
        hex_sha256, is_reparse_or_symlink, is_valid_sha256, plain_folder, prepare_new_file_path,
        validate_packs_and_chunks, AssembleError, ChunkRecord, ChunkingParams, LocalChunkRef,
        LocalInventory, LocalSource, PackMeta, PackRange, PackUrl, COMPRESSION_ZSTD, MAX_CHUNKS,
        MAX_FILES, MAX_INDEX_COMPRESSED, MAX_INDEX_DECOMPRESSED, MAX_PACKS, MAX_PACK_BYTES,
        MAX_STORED_OVERHEAD, MODE_EXEC, MODE_FILE, SPACE_MARGIN_BYTES,
    },
    engine_files::EngineFileList,
    engine_payload::{self, InstalledEngineFile},
    error::AppResult,
    types::PROTOCOL_VERSION,
    update_storage,
    updates::{self, invalid, safe_file_name, safe_id, ReleaseContract},
};

pub const APP_BUNDLE_INDEX_SCHEMA_VERSION: u32 = 1;
pub const MAX_APP_SYMLINKS: usize = 4_096;
pub const MAX_APP_EMPTY_DIRS: usize = 4_096;
pub const MAX_SYMLINK_TARGET_LEN: usize = 512;
pub const MACOS_SWAP_JOURNAL: &str = "macos-bundle-swap-journal.json";

const ENGINE_PREFIX: &str = "Contents/Resources/engine/";
const ENGINE_DIR_REL: &str = "Contents/Resources/engine";

#[derive(Clone, Debug, Deserialize, Serialize, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
pub struct AppBundleFile {
    pub path: String,
    pub size: u64,
    pub sha256: String,
    pub mode: u32,
    pub chunks: Vec<u32>,
}

#[derive(Clone, Debug, Deserialize, Serialize, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
pub struct AppBundleSymlink {
    pub path: String,
    pub target: String,
}

#[derive(Clone, Debug, Deserialize, Serialize, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
pub struct AppBundleChunkIndex {
    pub schema_version: u32,
    pub version: String,
    pub channel: String,
    pub target: String,
    pub os: String,
    pub arch: String,
    pub backend: String,
    pub kind: String,
    pub protocol_version: u32,
    pub engine_id: String,
    pub archive_sha256: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub engine_files_sha256: Option<String>,
    pub bundle_name: String,
    pub executable_relpath: String,
    pub chunking: ChunkingParams,
    pub compression: String,
    pub packs: Vec<PackMeta>,
    pub chunks: Vec<ChunkRecord>,
    pub files: Vec<AppBundleFile>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub symlinks: Vec<AppBundleSymlink>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub empty_dirs: Vec<String>,
}

/// Metadata required by the release-time CLI builder (`engine-chunks build-app`).
#[derive(Clone, Debug)]
pub struct AppBundleBuildMeta {
    pub version: String,
    pub channel: String,
    pub target: String,
    pub os: String,
    pub arch: String,
    pub backend: String,
    pub kind: String,
    pub engine_id: String,
    pub executable_relpath: String,
}

/// Output summary of `build_app_bundle_chunk_store`.
#[derive(Clone, Debug)]
pub struct BuiltAppBundleStore {
    pub index_path: PathBuf,
    pub index_sha256: String,
    pub index_size: u64,
    pub pack_paths: Vec<PathBuf>,
    pub index: AppBundleChunkIndex,
}

fn is_safe_bundle_relpath(path: &str) -> bool {
    if path.is_empty()
        || !engine_payload::safe_relative(Path::new(path))
        || path.contains(['\\', ':', '\0'])
    {
        return false;
    }
    for segment in path.split('/') {
        if segment.is_empty() || segment == "." || segment == ".." || segment.starts_with("._") {
            return false;
        }
    }
    true
}

/// Reject symlinks on structural bundle anchors or anywhere inside `Contents/Resources/engine`.
fn is_forbidden_symlink_path(rel_path: &str) -> bool {
    let lower = rel_path.to_ascii_lowercase();
    lower == "contents"
        || lower == "contents/info.plist"
        || lower == "contents/macos"
        || lower == "contents/resources"
        || lower == "contents/resources/engine"
        || lower.starts_with("contents/resources/engine/")
}

/// Verify that `target` is a strictly relative symlink target whose resolved lexical location
/// from `parent(link_path)` stays strictly inside the `.app` bundle (depth >= 1 at every step).
pub fn validate_bundle_symlink_target(link_path: &str, target: &str) -> AppResult<()> {
    if !is_safe_bundle_relpath(link_path) {
        return Err(invalid(format!(
            "Unsafe symlink path in bundle: {link_path}"
        )));
    }
    if is_forbidden_symlink_path(link_path) {
        return Err(invalid(format!(
            "Symlink is not allowed at protected bundle path: {link_path}"
        )));
    }
    if target.is_empty()
        || target.len() > MAX_SYMLINK_TARGET_LEN
        || target.starts_with('/')
        || target.contains(['\\', ':', '\0'])
    {
        return Err(invalid(format!(
            "Unsafe symlink target for {link_path}: {target}"
        )));
    }
    let parent_depth = link_path.split('/').count().saturating_sub(1);
    let mut depth: isize = parent_depth as isize;
    let mut saw_segment = false;
    for seg in target.split('/') {
        if seg.is_empty() {
            return Err(invalid(format!(
                "Empty path segment in symlink target for {link_path}: {target}"
            )));
        }
        if seg == "." {
            continue;
        }
        if seg == ".." {
            depth -= 1;
            // Never allow `..` to leave `Contents/` or reach the bundle root (`depth == 0`).
            if depth < 1 {
                return Err(invalid(format!(
                    "Symlink target escapes app bundle for {link_path}: {target}"
                )));
            }
        } else {
            depth += 1;
            saw_segment = true;
        }
    }
    if !saw_segment || depth <= 0 {
        return Err(invalid(format!(
            "Symlink target resolves to bundle root or empty path for {link_path}: {target}"
        )));
    }
    Ok(())
}

/// Validate structural invariants of `index` independently of a live release contract (used by
/// both the release verifier CLI and the runtime contract validator).
pub(crate) fn validate_app_bundle_structure(
    index: &AppBundleChunkIndex,
    expected_engine_list: Option<&EngineFileList>,
) -> AppResult<u64> {
    if index.schema_version != APP_BUNDLE_INDEX_SCHEMA_VERSION {
        return Err(invalid("Unsupported app bundle chunk index schema version"));
    }
    if index.compression != COMPRESSION_ZSTD {
        return Err(invalid("Unsupported app bundle chunk index compression"));
    }
    index.chunking.validate()?;
    if index.os != "macos"
        || !safe_id(&index.engine_id)
        || index.protocol_version != PROTOCOL_VERSION
        || semver::Version::parse(&index.version).is_err()
        || !is_valid_sha256(&index.archive_sha256)
    {
        return Err(invalid(
            "App bundle chunk index has invalid identity metadata",
        ));
    }
    if !safe_file_name(&index.bundle_name) || !index.bundle_name.ends_with(".app") {
        return Err(invalid("App bundle chunk index has an invalid bundle name"));
    }
    if !is_safe_bundle_relpath(&index.executable_relpath)
        || !index.executable_relpath.starts_with("Contents/MacOS/")
    {
        return Err(invalid(
            "App bundle chunk index has an invalid executable path",
        ));
    }
    if index.files.is_empty()
        || index.files.len() > MAX_FILES
        || index.symlinks.len() > MAX_APP_SYMLINKS
        || index.empty_dirs.len() > MAX_APP_EMPTY_DIRS
    {
        return Err(invalid(
            "App bundle chunk index exceeds allowed entry count limits",
        ));
    }
    validate_packs_and_chunks(&index.packs, &index.chunks, &index.chunking)?;

    // Check sorted strictly ascending order for files, symlinks, and empty_dirs.
    for pair in index.files.windows(2) {
        if pair[0].path >= pair[1].path {
            return Err(invalid("App bundle file entries are not strictly sorted"));
        }
    }
    for pair in index.symlinks.windows(2) {
        if pair[0].path >= pair[1].path {
            return Err(invalid(
                "App bundle symlink entries are not strictly sorted",
            ));
        }
    }
    for pair in index.empty_dirs.windows(2) {
        if pair[0] >= pair[1] {
            return Err(invalid(
                "App bundle empty_dirs entries are not strictly sorted",
            ));
        }
    }

    // Validate every path and reject any case/Unicode-NFD alias across files, symlinks, and dirs.
    let mut all_paths: Vec<&str> =
        Vec::with_capacity(index.files.len() + index.symlinks.len() + index.empty_dirs.len());
    for f in &index.files {
        if !is_safe_bundle_relpath(&f.path) {
            return Err(invalid(format!(
                "Unsafe file path in app bundle: {}",
                f.path
            )));
        }
        all_paths.push(f.path.as_str());
    }
    for l in &index.symlinks {
        validate_bundle_symlink_target(&l.path, &l.target)?;
        all_paths.push(l.path.as_str());
    }
    for d in &index.empty_dirs {
        if !is_safe_bundle_relpath(d) {
            return Err(invalid(format!("Unsafe empty_dir path in app bundle: {d}")));
        }
        if d == ENGINE_DIR_REL || d.starts_with(ENGINE_PREFIX) {
            return Err(invalid(format!(
                "Empty directory is not allowed inside bundled engine: {d}"
            )));
        }
        all_paths.push(d.as_str());
    }
    check_no_filesystem_aliases(all_paths)?;

    let mut used = vec![false; index.chunks.len()];
    let mut total_unpacked = 0u64;
    let mut saw_executable = false;
    let mut saw_info_plist = false;
    let mut bundled_engine_files: Vec<InstalledEngineFile> = Vec::new();

    for f in &index.files {
        if !is_valid_sha256(&f.sha256) {
            return Err(invalid(format!("Malformed file digest for {}", f.path)));
        }
        if f.mode != MODE_FILE && f.mode != MODE_EXEC {
            return Err(invalid(format!(
                "Unsupported file mode {} for {}",
                f.mode, f.path
            )));
        }
        if f.path == index.executable_relpath {
            if f.mode != MODE_EXEC {
                return Err(invalid("Bundle executable is not marked executable"));
            }
            saw_executable = true;
        }
        if f.path == "Contents/Info.plist" {
            saw_info_plist = true;
        }
        let mut sum = 0u64;
        for &cid in &f.chunks {
            let cidx = cid as usize;
            let Some(chunk) = index.chunks.get(cidx) else {
                return Err(invalid("App bundle file references an out-of-range chunk"));
            };
            used[cidx] = true;
            sum = sum
                .checked_add(chunk.data_size())
                .ok_or_else(|| invalid("App bundle file chunk sum overflow"))?;
        }
        if sum != f.size {
            return Err(invalid(format!(
                "App bundle chunk sizes for {} do not sum to declared file size",
                f.path
            )));
        }
        total_unpacked = total_unpacked
            .checked_add(f.size)
            .ok_or_else(|| invalid("App bundle unpacked size overflow"))?;
        if let Some(rel) = f.path.strip_prefix(ENGINE_PREFIX) {
            bundled_engine_files.push(InstalledEngineFile {
                path: rel.to_owned(),
                size: f.size,
                sha256: f.sha256.clone(),
            });
        }
    }

    if !saw_executable {
        return Err(invalid(
            "App bundle chunk index is missing its declared executable",
        ));
    }
    if !saw_info_plist {
        return Err(invalid(
            "App bundle chunk index is missing Contents/Info.plist",
        ));
    }
    if used.iter().any(|u| !*u) {
        return Err(invalid(
            "App bundle chunk index contains unreferenced chunks",
        ));
    }

    if let Some(list) = expected_engine_list {
        if index.engine_files_sha256.as_deref() != Some(list.sha256().as_str()) {
            return Err(invalid(
                "App bundle chunk index does not match the signed engine file list digest",
            ));
        }
        if index.engine_id != list.engine_id
            || index.version != list.version
            || index.os != list.os
            || index.arch != list.arch
            || !index.backend.eq_ignore_ascii_case(&list.backend)
            || index.protocol_version != list.protocol_version
        {
            return Err(invalid(
                "App bundle chunk index identity does not match the signed engine file list",
            ));
        }
        bundled_engine_files.sort_by(|a, b| a.path.cmp(&b.path));
        updates::require_listed_files(&bundled_engine_files, list)?;
    }

    Ok(total_unpacked)
}

/// Parse and strictly validate a zstd-compressed `AppBundleChunkIndex` (whose bytes have already
/// been signature-, size-, and SHA-256-verified) against the verified `ReleaseContract` and
/// optional `EngineFileList`.
pub(crate) fn parse_and_verify_app_bundle_index(
    compressed_bytes: &[u8],
    contract: &ReleaseContract,
    expected_version: &str,
    expected_target: &str,
    expected_arch: &str,
    expected_engine_list: Option<&EngineFileList>,
) -> AppResult<AppBundleChunkIndex> {
    if compressed_bytes.is_empty() || compressed_bytes.len() > MAX_INDEX_COMPRESSED {
        return Err(invalid(
            "App bundle chunk index compressed size out of bounds",
        ));
    }
    let json_bytes = decompress_zstd_bounded(compressed_bytes, MAX_INDEX_DECOMPRESSED)?;
    let index: AppBundleChunkIndex = serde_json::from_slice(&json_bytes)
        .map_err(|e| invalid(format!("App bundle chunk index JSON is invalid: {e}")))?;

    if index.version != expected_version
        || index.channel != contract.channel
        || index.target != expected_target
        || index.os != "macos"
        || index.arch != expected_arch
        || index.backend != contract.backend
        || index.kind != contract.kind
        || index.protocol_version != contract.protocol
        || index.engine_id != contract.engine_id
        || index.archive_sha256 != contract.sha256
    {
        return Err(invalid(
            "App bundle chunk index does not match the signed release statement",
        ));
    }

    let total_unpacked = validate_app_bundle_structure(&index, expected_engine_list)?;
    if total_unpacked > contract.unpacked_size {
        return Err(invalid(
            "App bundle chunk index unpacked size exceeds the signed release statement",
        ));
    }
    Ok(index)
}

fn sha256_file_streaming(path: &Path) -> AppResult<String> {
    let mut file = File::open(path)?;
    let mut hasher = Sha256::new();
    let mut buf = vec![0u8; 1024 * 1024];
    loop {
        let n = file.read(&mut buf)?;
        if n == 0 {
            break;
        }
        hasher.update(&buf[..n]);
    }
    Ok(hasher
        .finalize()
        .iter()
        .map(|b| format!("{b:02x}"))
        .collect())
}

enum WalkEntry {
    File(String, PathBuf),
    Symlink(String, String),
    EmptyDir(String),
}

/// Strictly walk an `.app` bundle without following symlinks, collecting regular files,
/// internal relative symlinks, and empty directories.
fn walk_app_bundle_strict(root: &Path, dir: &Path, out: &mut Vec<WalkEntry>) -> AppResult<bool> {
    let meta = fs::symlink_metadata(dir)?;
    if is_reparse_or_symlink(dir) || !meta.file_type().is_dir() {
        return Err(invalid(format!(
            "App bundle directory is not a plain folder: {}",
            dir.display()
        )));
    }
    let mut children: Vec<PathBuf> = fs::read_dir(dir)?
        .collect::<io::Result<Vec<_>>>()?
        .into_iter()
        .map(|e| e.path())
        .collect();
    children.sort();
    let mut has_any_child = false;
    for child in children {
        has_any_child = true;
        let rel = child
            .strip_prefix(root)
            .map_err(|_| invalid("Bundle walk path escaped root"))?;
        let rel_str = engine_payload::canonical_relative_path(rel);
        if !is_safe_bundle_relpath(&rel_str) {
            return Err(invalid(format!("Unsafe path inside app bundle: {rel_str}")));
        }
        let cmeta = fs::symlink_metadata(&child)?;
        if cmeta.file_type().is_symlink() {
            let raw_target = fs::read_link(&child)?;
            let target_str = raw_target
                .to_str()
                .ok_or_else(|| invalid(format!("Non-UTF-8 symlink target at {rel_str}")))?
                .to_owned();
            validate_bundle_symlink_target(&rel_str, &target_str)?;
            out.push(WalkEntry::Symlink(rel_str, target_str));
        } else if is_reparse_or_symlink(&child) {
            return Err(invalid(format!(
                "Unsupported reparse point inside app bundle: {rel_str}"
            )));
        } else if cmeta.file_type().is_dir() {
            let sub_non_empty = walk_app_bundle_strict(root, &child, out)?;
            if !sub_non_empty {
                out.push(WalkEntry::EmptyDir(rel_str));
            }
        } else if cmeta.file_type().is_file() {
            out.push(WalkEntry::File(rel_str, child));
        } else {
            return Err(invalid(format!(
                "Non-regular file inside app bundle: {rel_str}"
            )));
        }
    }
    Ok(has_any_child)
}

/// Build `<stem>.app-chunks.json.zst` and `<stem>.app-chunks.pack-0001..` from a signed
/// `LocalSR.app` directory, bound to `archive_path` (`.app.tar.gz`) and optional
/// `engine_files_path` (`<stem>.engine-files.json`).
#[allow(clippy::too_many_arguments)]
pub fn build_app_bundle_chunk_store(
    app_dir: &Path,
    archive_path: &Path,
    engine_files_path: Option<&Path>,
    out_dir: &Path,
    stem: &str,
    meta: AppBundleBuildMeta,
    params: ChunkingParams,
    zstd_level: i32,
    pack_target_bytes: u64,
) -> AppResult<BuiltAppBundleStore> {
    params.validate()?;
    if pack_target_bytes == 0 || pack_target_bytes >= MAX_PACK_BYTES {
        return Err(invalid("Pack target size out of bounds"));
    }
    if !safe_file_name(&format!("{stem}.app-chunks.json.zst")) {
        return Err(invalid("Invalid app chunk store filename stem"));
    }
    let bundle_name = app_dir
        .file_name()
        .and_then(|n| n.to_str())
        .ok_or_else(|| invalid("App bundle path has no valid UTF-8 filename"))?
        .to_owned();
    if !safe_file_name(&bundle_name) || !bundle_name.ends_with(".app") {
        return Err(invalid("App bundle directory must end with .app"));
    }

    let archive_sha256 = sha256_file_streaming(archive_path)?;
    let expected_engine_list = match engine_files_path {
        Some(path) => {
            let raw = fs::read(path)?;
            Some(EngineFileList::parse_unsigned(&raw)?)
        }
        None => None,
    };

    let mut walked = Vec::new();
    walk_app_bundle_strict(app_dir, app_dir, &mut walked)?;
    let mut raw_files: Vec<(String, PathBuf)> = Vec::new();
    let mut symlinks: Vec<AppBundleSymlink> = Vec::new();
    let mut empty_dirs: Vec<String> = Vec::new();
    for item in walked {
        match item {
            WalkEntry::File(rel, path) => raw_files.push((rel, path)),
            WalkEntry::Symlink(path, target) => symlinks.push(AppBundleSymlink { path, target }),
            WalkEntry::EmptyDir(path) => empty_dirs.push(path),
        }
    }
    raw_files.sort_by(|a, b| a.0.cmp(&b.0));
    symlinks.sort_by(|a, b| a.path.cmp(&b.path));
    empty_dirs.sort();

    fs::create_dir_all(out_dir)?;

    let mut chunk_lookup: HashMap<String, u32> = HashMap::new();
    let mut chunks: Vec<ChunkRecord> = Vec::new();
    let mut files: Vec<AppBundleFile> = Vec::with_capacity(raw_files.len());
    let mut packs: Vec<PackMeta> = Vec::new();
    let mut pack_paths: Vec<PathBuf> = Vec::new();

    struct OpenPack {
        index: u32,
        file: File,
        offset: u64,
    }
    let mut open_pack: Option<OpenPack> = None;

    let open_next_pack = |packs: &mut Vec<PackMeta>,
                          pack_paths: &mut Vec<PathBuf>,
                          out_dir: &Path,
                          stem: &str|
     -> AppResult<OpenPack> {
        let num = packs.len() + 1;
        if num > MAX_PACKS {
            return Err(invalid("App chunk store exceeds maximum number of packs"));
        }
        let name = format!("{stem}.app-chunks.pack-{num:04}");
        let path = out_dir.join(&name);
        let file = OpenOptions::new()
            .write(true)
            .create(true)
            .truncate(true)
            .open(&path)?;
        packs.push(PackMeta { name, size: 0 });
        pack_paths.push(path);
        Ok(OpenPack {
            index: (num - 1) as u32,
            file,
            offset: 0,
        })
    };

    for (rel_path, full_path) in &raw_files {
        let fmeta = fs::symlink_metadata(full_path)?;
        if !fmeta.file_type().is_file() || is_reparse_or_symlink(full_path) {
            return Err(invalid(format!(
                "Bundle entry is not a plain regular file: {rel_path}"
            )));
        }
        let size = fmeta.len();
        let mode = file_mode_of(full_path)?;
        let mut file_chunks: Vec<u32> = Vec::new();
        let mut file_hasher = Sha256::new();
        let mut total_read = 0u64;

        if size > 0 {
            let reader = File::open(full_path)?;
            let cdc = StreamCDC::new(reader, params.min, params.avg, params.max);
            for item in cdc {
                let piece = item.map_err(|e| invalid(format!("FastCDC error: {e}")))?;
                file_hasher.update(&piece.data);
                total_read = total_read
                    .checked_add(piece.data.len() as u64)
                    .ok_or_else(|| invalid("File size overflow"))?;
                let data_sha = hex_sha256(&piece.data);
                if let Some(&existing_id) = chunk_lookup.get(&data_sha) {
                    file_chunks.push(existing_id);
                    continue;
                }
                if chunks.len() >= MAX_CHUNKS {
                    return Err(invalid("App bundle exceeds maximum chunk count"));
                }
                let compressed = zstd::bulk::compress(&piece.data, zstd_level)
                    .map_err(|e| invalid(format!("zstd compress failed: {e}")))?;
                let stored_size = compressed.len() as u64;
                if stored_size > (piece.data.len() as u64).saturating_add(MAX_STORED_OVERHEAD) {
                    return Err(invalid("Compressed chunk exceeded overhead limit"));
                }
                let stored_sha = hex_sha256(&compressed);

                let need_new = match &open_pack {
                    None => true,
                    Some(pack) => {
                        pack.offset > 0
                            && pack.offset.saturating_add(stored_size) > pack_target_bytes
                    }
                };
                if need_new {
                    if let Some(prev) = open_pack.take() {
                        prev.file.sync_all()?;
                        packs[prev.index as usize].size = prev.offset;
                    }
                    open_pack = Some(open_next_pack(&mut packs, &mut pack_paths, out_dir, stem)?);
                }
                let current = open_pack.as_mut().expect("open pack");
                let offset = current.offset;
                current.file.write_all(&compressed)?;
                current.offset = offset
                    .checked_add(stored_size)
                    .ok_or_else(|| invalid("Pack offset overflow"))?;

                let id = chunks.len() as u32;
                chunks.push(ChunkRecord(
                    data_sha.clone(),
                    piece.data.len() as u64,
                    current.index,
                    offset,
                    stored_size,
                    stored_sha,
                ));
                chunk_lookup.insert(data_sha, id);
                file_chunks.push(id);
            }
        }
        if total_read != size {
            return Err(invalid(format!(
                "File length changed while chunking {rel_path}"
            )));
        }
        let sha256: String = file_hasher
            .finalize()
            .iter()
            .map(|b| format!("{b:02x}"))
            .collect();
        files.push(AppBundleFile {
            path: rel_path.clone(),
            size,
            sha256,
            mode,
            chunks: file_chunks,
        });
    }

    if let Some(last) = open_pack.take() {
        last.file.sync_all()?;
        packs[last.index as usize].size = last.offset;
    }

    let index = AppBundleChunkIndex {
        schema_version: APP_BUNDLE_INDEX_SCHEMA_VERSION,
        version: meta.version,
        channel: meta.channel,
        target: meta.target,
        os: meta.os,
        arch: meta.arch,
        backend: meta.backend,
        kind: meta.kind,
        protocol_version: PROTOCOL_VERSION,
        engine_id: meta.engine_id,
        archive_sha256,
        engine_files_sha256: expected_engine_list.as_ref().map(|list| list.sha256()),
        bundle_name,
        executable_relpath: meta.executable_relpath,
        chunking: params,
        compression: COMPRESSION_ZSTD.to_owned(),
        packs,
        chunks,
        files,
        symlinks,
        empty_dirs,
    };
    validate_app_bundle_structure(&index, expected_engine_list.as_ref())?;

    let json_bytes = serde_json::to_vec(&index)?;
    let index_compressed = zstd::bulk::compress(&json_bytes, zstd_level)
        .map_err(|e| invalid(format!("Failed to compress app bundle chunk index: {e}")))?;
    if index_compressed.len() > MAX_INDEX_COMPRESSED {
        return Err(invalid(
            "Built app bundle chunk index exceeds compressed size limit",
        ));
    }
    let index_path = out_dir.join(format!("{stem}.app-chunks.json.zst"));
    fs::write(&index_path, &index_compressed)?;
    let index_sha256 = hex_sha256(&index_compressed);
    let index_size = index_compressed.len() as u64;

    Ok(BuiltAppBundleStore {
        index_path,
        index_sha256,
        index_size,
        pack_paths,
        index,
    })
}

/// Verify an existing built app bundle chunk store (`<stem>.app-chunks.json.zst` + packs)
/// against `archive_path` (`.app.tar.gz`) and optional `engine_files_path` by decoding every
/// chunk, verifying both stored and data SHA-256 digests, and reconstructing every file's digest.
pub fn verify_app_bundle_chunk_store(
    index_zst_path: &Path,
    archive_path: &Path,
    engine_files_path: Option<&Path>,
    packs_dir: &Path,
) -> AppResult<AppBundleChunkIndex> {
    let expected_archive_sha = sha256_file_streaming(archive_path)?;
    let expected_engine_list = match engine_files_path {
        Some(path) => {
            let raw = fs::read(path)?;
            Some(EngineFileList::parse_unsigned(&raw)?)
        }
        None => None,
    };

    let compressed = fs::read(index_zst_path)?;
    if compressed.is_empty() || compressed.len() > MAX_INDEX_COMPRESSED {
        return Err(invalid(
            "App bundle chunk index compressed size out of bounds",
        ));
    }
    let json_bytes = decompress_zstd_bounded(&compressed, MAX_INDEX_DECOMPRESSED)?;
    let index: AppBundleChunkIndex = serde_json::from_slice(&json_bytes)
        .map_err(|e| invalid(format!("App bundle chunk index JSON is invalid: {e}")))?;
    if index.archive_sha256 != expected_archive_sha {
        return Err(invalid(
            "App bundle chunk index archive_sha256 does not match the .app.tar.gz archive",
        ));
    }
    validate_app_bundle_structure(&index, expected_engine_list.as_ref())?;

    let mut pack_files: Vec<File> = Vec::with_capacity(index.packs.len());
    for pack in &index.packs {
        let path = packs_dir.join(&pack.name);
        let meta = fs::symlink_metadata(&path)?;
        if !meta.file_type().is_file() || is_reparse_or_symlink(&path) || meta.len() != pack.size {
            return Err(invalid(format!(
                "App pack file size mismatch: {}",
                pack.name
            )));
        }
        pack_files.push(File::open(&path)?);
    }

    for chunk in &index.chunks {
        let pack = &mut pack_files[chunk.pack_index()];
        pack.seek(SeekFrom::Start(chunk.offset()))?;
        let mut stored = vec![0u8; chunk.stored_size() as usize];
        pack.read_exact(&mut stored)?;
        let _ = decompress_chunk_exact(
            &stored,
            chunk.stored_sha256(),
            chunk.data_size(),
            chunk.data_sha256(),
        )?;
    }

    for entry in &index.files {
        let mut hasher = Sha256::new();
        let mut total = 0u64;
        for &cid in &entry.chunks {
            let chunk = &index.chunks[cid as usize];
            let pack = &mut pack_files[chunk.pack_index()];
            pack.seek(SeekFrom::Start(chunk.offset()))?;
            let mut stored = vec![0u8; chunk.stored_size() as usize];
            pack.read_exact(&mut stored)?;
            let data = decompress_chunk_exact(
                &stored,
                chunk.stored_sha256(),
                chunk.data_size(),
                chunk.data_sha256(),
            )?;
            hasher.update(&data);
            total += data.len() as u64;
        }
        let digest: String = hasher
            .finalize()
            .iter()
            .map(|b| format!("{b:02x}"))
            .collect();
        if total != entry.size || digest != entry.sha256 {
            return Err(invalid(format!(
                "Reconstructed app bundle file mismatch for {}",
                entry.path
            )));
        }
    }

    Ok(index)
}

/// Locate the `.app` bundle directory containing `current_exe`, refusing symlinks and macOS
/// App Translocation paths.
pub fn running_macos_app_bundle(current_exe: &Path) -> AppResult<PathBuf> {
    let exe = fs::canonicalize(current_exe)?;
    let macos_dir = exe
        .parent()
        .ok_or_else(|| invalid("Running executable has no MacOS folder"))?;
    if macos_dir.file_name().and_then(|n| n.to_str()) != Some("MacOS") {
        return Err(invalid(
            "Running executable is not inside a .app/Contents/MacOS folder",
        ));
    }
    let contents_dir = macos_dir
        .parent()
        .ok_or_else(|| invalid("Running executable has no Contents folder"))?;
    if contents_dir.file_name().and_then(|n| n.to_str()) != Some("Contents") {
        return Err(invalid(
            "Running executable is not inside a .app/Contents folder",
        ));
    }
    let bundle = contents_dir
        .parent()
        .ok_or_else(|| invalid("Running executable has no .app bundle folder"))?;
    let name = bundle
        .file_name()
        .and_then(|n| n.to_str())
        .ok_or_else(|| invalid("Running .app bundle has no valid UTF-8 name"))?;
    if !name.ends_with(".app") || !safe_file_name(name) {
        return Err(invalid("Running directory is not a valid .app bundle"));
    }
    if is_reparse_or_symlink(bundle) || !fs::symlink_metadata(bundle)?.file_type().is_dir() {
        return Err(invalid("Running .app bundle is a link or not a directory"));
    }
    if bundle.to_string_lossy().contains("/AppTranslocation/") {
        return Err(invalid(
            "App Translocation bundle cannot be updated in place via delta swap",
        ));
    }
    Ok(bundle.to_path_buf())
}

/// Probe whether `parent` (e.g. `/Applications` or `~/Applications`) is a real directory writable
/// by the current user without any privilege escalation.
pub fn can_write_bundle_parent(parent: &Path) -> bool {
    if is_reparse_or_symlink(parent) {
        return false;
    }
    let Ok(meta) = fs::symlink_metadata(parent) else {
        return false;
    };
    if !meta.file_type().is_dir() {
        return false;
    }
    let probe = parent.join(format!(".localsr-write-check-{}", uuid::Uuid::new_v4()));
    match OpenOptions::new().write(true).create_new(true).open(&probe) {
        Ok(file) => {
            drop(file);
            let _ = fs::remove_file(&probe);
            true
        }
        Err(_) => false,
    }
}

/// Check whether the currently running macOS `.app` can be updated via Step 2 delta swap
/// (inside a real non-translocated `.app` whose parent folder is directly writable by this user).
pub fn can_delta_swap_bundle(current_exe: &Path) -> AppResult<PathBuf> {
    let bundle = running_macos_app_bundle(current_exe)?;
    let parent = bundle
        .parent()
        .ok_or_else(|| invalid("App bundle has no parent directory"))?;
    if !can_write_bundle_parent(parent) {
        return Err(invalid(
            "App bundle parent folder is not writable without administrator rights",
        ));
    }
    Ok(bundle)
}

/// Scan the running `.app` bundle (if any) and local installed engines read-only for whole-file
/// and chunk matches. Never modifies any local source.
pub(crate) fn scan_local_bundle_sources(
    running_bundle: Option<&Path>,
    engine_sources: &[LocalSource],
    index: &AppBundleChunkIndex,
    cancel: &AtomicBool,
) -> AppResult<LocalInventory> {
    let mut inv = LocalInventory::default();
    let wanted_file_shas: HashMap<&str, u64> = index
        .files
        .iter()
        .map(|f| (f.sha256.as_str(), f.size))
        .collect();
    let wanted_chunks: HashSet<&str> = index.chunks.iter().map(|c| c.data_sha256()).collect();
    let mut matched_whole_paths: HashSet<PathBuf> = HashSet::new();

    // Pass 1a: check same-relative-path files inside the running `.app` bundle first (typically
    // matches ~99% of unchanged files with a single sequential hash and zero FastCDC work).
    if let Some(bundle) = running_bundle {
        if !is_reparse_or_symlink(bundle) && bundle.is_dir() {
            for entry in &index.files {
                if cancel.load(Ordering::SeqCst) {
                    return Err(invalid("Update download cancelled"));
                }
                if inv.whole_files.contains_key(&entry.sha256) {
                    continue;
                }
                let candidate = bundle.join(&entry.path);
                if is_reparse_or_symlink(&candidate) {
                    continue;
                }
                let Ok(meta) = fs::symlink_metadata(&candidate) else {
                    continue;
                };
                if !meta.file_type().is_file() || meta.len() != entry.size {
                    continue;
                }
                if let Ok((size, sha)) = engine_payload::sha256_file(&candidate) {
                    if size == entry.size && sha == entry.sha256 {
                        inv.whole_files.insert(sha, candidate.clone());
                        matched_whole_paths.insert(candidate);
                    }
                }
            }
        }
    }

    // Pass 1b: instant whole-file matching from local engines' verified signed lists.
    for source in engine_sources {
        if cancel.load(Ordering::SeqCst) {
            return Err(invalid("Update download cancelled"));
        }
        if is_reparse_or_symlink(&source.engine_dir) {
            continue;
        }
        if let Some(ref signed) = source.signed_list {
            for f in &signed.files {
                if let Some(&expected_size) = wanted_file_shas.get(f.sha256.as_str()) {
                    if f.size != expected_size || inv.whole_files.contains_key(&f.sha256) {
                        continue;
                    }
                    let path = source.engine_dir.join(&f.path);
                    if !is_reparse_or_symlink(&path) {
                        if let Ok(meta) = fs::symlink_metadata(&path) {
                            if meta.file_type().is_file() && meta.len() == expected_size {
                                inv.whole_files.insert(f.sha256.clone(), path.clone());
                                matched_whole_paths.insert(path);
                            }
                        }
                    }
                }
            }
        }
    }

    // Determine which chunks remain needed for files without a whole-file match.
    let mut needed_chunks: HashSet<&str> = HashSet::new();
    for entry in &index.files {
        if inv.whole_files.contains_key(&entry.sha256) {
            continue;
        }
        for &cid in &entry.chunks {
            needed_chunks.insert(index.chunks[cid as usize].data_sha256());
        }
    }
    if needed_chunks.is_empty() {
        return Ok(inv);
    }

    // Pass 2: FastCDC-scan remaining local files (non-whole-matched files first, preferring the
    // running bundle before older engines).
    let mut non_whole_files = Vec::new();
    let mut whole_files_list = Vec::new();
    let mut scan_roots: Vec<&Path> = Vec::new();
    if let Some(bundle) = running_bundle {
        scan_roots.push(bundle);
    }
    for source in engine_sources {
        scan_roots.push(&source.engine_dir);
    }
    for root in scan_roots {
        let mut all = Vec::new();
        collect_plain_files(root, &mut all);
        for path in all {
            if matched_whole_paths.contains(&path) {
                whole_files_list.push(path);
            } else {
                non_whole_files.push(path);
            }
        }
    }

    let params = &index.chunking;
    for path in non_whole_files.into_iter().chain(whole_files_list) {
        if needed_chunks.is_empty() {
            break;
        }
        if cancel.load(Ordering::SeqCst) {
            return Err(invalid("Update download cancelled"));
        }
        let Ok(file) = File::open(&path) else {
            continue;
        };
        let cdc = StreamCDC::new(file, params.min, params.avg, params.max);
        for item in cdc {
            if cancel.load(Ordering::SeqCst) {
                return Err(invalid("Update download cancelled"));
            }
            let Ok(piece) = item else {
                break;
            };
            let sha = hex_sha256(&piece.data);
            if wanted_chunks.contains(sha.as_str()) && !inv.chunks.contains_key(&sha) {
                inv.chunks.insert(
                    sha.clone(),
                    LocalChunkRef {
                        path: path.clone(),
                        offset: piece.offset,
                        size: piece.data.len() as u64,
                    },
                );
                needed_chunks.remove(sha.as_str());
                if needed_chunks.is_empty() {
                    break;
                }
            }
        }
    }
    Ok(inv)
}

fn create_bundle_symlink(
    bundle_root: &Path,
    link: &AppBundleSymlink,
    created_dirs: &mut HashSet<PathBuf>,
) -> AppResult<()> {
    validate_bundle_symlink_target(&link.path, &link.target)?;
    let dest = prepare_new_file_path(bundle_root, &link.path, created_dirs)?;
    if fs::symlink_metadata(&dest).is_ok() {
        return Err(invalid(format!(
            "Symlink destination already exists in built bundle: {}",
            link.path
        )));
    }
    #[cfg(unix)]
    {
        std::os::unix::fs::symlink(&link.target, &dest)?;
        Ok(())
    }
    #[cfg(not(unix))]
    {
        let _ = dest;
        Err(invalid(
            "Creating macOS bundle symlinks is supported only on Unix",
        ))
    }
}

fn create_bundle_empty_dir(
    bundle_root: &Path,
    rel_dir: &str,
    created_dirs: &mut HashSet<PathBuf>,
) -> AppResult<()> {
    if !is_safe_bundle_relpath(rel_dir) {
        return Err(invalid(format!("Unsafe empty_dir path: {rel_dir}")));
    }
    let mut cur = bundle_root.to_path_buf();
    plain_folder(&cur, false)?;
    for comp in Path::new(rel_dir).components() {
        match comp {
            Component::Normal(name) => {
                cur.push(name);
                plain_folder(&cur, true)?;
                created_dirs.insert(cur.clone());
            }
            _ => return Err(invalid(format!("Unsafe empty_dir component in {rel_dir}"))),
        }
    }
    Ok(())
}

/// Assemble the target `.app` bundle inside a fresh `build_bundle_dir` from `inventory` +
/// `cache_dir`, verifying every chunk and re-hashing every written file where it lies.
/// Regular files are written first, then empty dirs, then strictly internal symlinks.
pub(crate) fn assemble_app_bundle(
    index: &AppBundleChunkIndex,
    inventory: &LocalInventory,
    cache_dir: &Path,
    build_bundle_dir: &Path,
    cancel: &AtomicBool,
) -> Result<(), AssembleError> {
    if fs::symlink_metadata(build_bundle_dir).is_ok() {
        fs::remove_dir_all(build_bundle_dir)?;
    }
    fs::create_dir_all(build_bundle_dir)?;
    let mut created_dirs = HashSet::new();
    created_dirs.insert(build_bundle_dir.to_path_buf());

    let mut open_caches: HashMap<usize, File> = HashMap::new();
    let mut missing_from_changed_local: Vec<usize> = Vec::new();

    for entry in &index.files {
        if cancel.load(Ordering::SeqCst) {
            return Err(AssembleError::Other(invalid("Update download cancelled")));
        }
        update_storage::fault("app-delta-build-file")?;
        let dest = prepare_new_file_path(build_bundle_dir, &entry.path, &mut created_dirs)?;

        let mut built_whole = false;
        if let Some(src_path) = inventory.whole_files.get(&entry.sha256) {
            if clone_or_copy_into_new(src_path, &dest).is_ok() {
                let _ = apply_file_mode(&dest, entry.mode);
                let _ = update_storage::sync_file(&dest);
                if let Ok((size, sha)) = engine_payload::sha256_file(&dest) {
                    if size == entry.size && sha == entry.sha256 {
                        built_whole = true;
                    }
                }
                if !built_whole {
                    let _ = fs::remove_file(&dest);
                }
            }
        }
        if built_whole {
            continue;
        }

        let mut out = OpenOptions::new()
            .write(true)
            .create_new(true)
            .open(&dest)?;
        let mut file_missing = false;
        for &cid in &entry.chunks {
            let cidx = cid as usize;
            let chunk = &index.chunks[cidx];
            let mut wrote = false;

            if let Some(local_ref) = inventory.chunks.get(chunk.data_sha256()) {
                if !is_reparse_or_symlink(&local_ref.path) {
                    if let Ok(mut f) = File::open(&local_ref.path) {
                        let mut buf = vec![0u8; chunk.data_size() as usize];
                        if f.seek(SeekFrom::Start(local_ref.offset)).is_ok()
                            && f.read_exact(&mut buf).is_ok()
                            && hex_sha256(&buf) == chunk.data_sha256()
                        {
                            out.write_all(&buf)?;
                            wrote = true;
                        }
                    }
                }
            }

            if !wrote {
                let pack_idx = chunk.pack_index();
                let cache_path = cache_dir.join(format!("{}.cache", index.packs[pack_idx].name));
                if !open_caches.contains_key(&pack_idx)
                    && !is_reparse_or_symlink(&cache_path)
                    && cache_path.is_file()
                {
                    if let Ok(f) = File::open(&cache_path) {
                        open_caches.insert(pack_idx, f);
                    }
                }
                if let Some(cache_file) = open_caches.get_mut(&pack_idx) {
                    let mut stored = vec![0u8; chunk.stored_size() as usize];
                    if cache_file.seek(SeekFrom::Start(chunk.offset())).is_ok()
                        && cache_file.read_exact(&mut stored).is_ok()
                    {
                        if let Ok(decoded) = decompress_chunk_exact(
                            &stored,
                            chunk.stored_sha256(),
                            chunk.data_size(),
                            chunk.data_sha256(),
                        ) {
                            out.write_all(&decoded)?;
                            wrote = true;
                        }
                    }
                }
            }

            if !wrote {
                missing_from_changed_local.push(cidx);
                file_missing = true;
            }
        }
        drop(out);
        if file_missing {
            let _ = fs::remove_file(&dest);
            continue;
        }
        apply_file_mode(&dest, entry.mode)?;
        update_storage::sync_file(&dest)?;
        let (size, sha) = engine_payload::sha256_file(&dest)?;
        if size != entry.size || sha != entry.sha256 {
            return Err(AssembleError::Other(invalid(format!(
                "Rebuilt app bundle file {} does not match signed index",
                entry.path
            ))));
        }
    }

    if !missing_from_changed_local.is_empty() {
        let _ = fs::remove_dir_all(build_bundle_dir);
        return Err(AssembleError::MissingLocalChunks(
            missing_from_changed_local,
        ));
    }

    for empty_dir in &index.empty_dirs {
        create_bundle_empty_dir(build_bundle_dir, empty_dir, &mut created_dirs)?;
    }
    for link in &index.symlinks {
        create_bundle_symlink(build_bundle_dir, link, &mut created_dirs)?;
    }
    for dir in &created_dirs {
        update_storage::sync_dir(dir)?;
    }
    verify_built_app_bundle(build_bundle_dir, index)?;
    Ok(())
}

/// Strictly verify an on-disk `.app` bundle directory against a verified `AppBundleChunkIndex`:
/// exact file set (size, SHA-256, mode), exact symlink set (`read_link` targets), exact empty
/// dirs, and zero extra entries.
pub fn verify_built_app_bundle(bundle_dir: &Path, index: &AppBundleChunkIndex) -> AppResult<()> {
    let mut walked = Vec::new();
    walk_app_bundle_strict(bundle_dir, bundle_dir, &mut walked)?;

    let mut found_files: Vec<(String, PathBuf)> = Vec::new();
    let mut found_symlinks: Vec<AppBundleSymlink> = Vec::new();
    let mut found_empty_dirs: Vec<String> = Vec::new();
    for item in walked {
        match item {
            WalkEntry::File(rel, path) => found_files.push((rel, path)),
            WalkEntry::Symlink(path, target) => {
                found_symlinks.push(AppBundleSymlink { path, target })
            }
            WalkEntry::EmptyDir(path) => found_empty_dirs.push(path),
        }
    }
    found_files.sort_by(|a, b| a.0.cmp(&b.0));
    found_symlinks.sort_by(|a, b| a.path.cmp(&b.path));
    found_empty_dirs.sort();

    if found_files.len() != index.files.len() {
        return Err(invalid(
            "Built app bundle file count does not match signed index",
        ));
    }
    for ((rel, path), expected) in found_files.iter().zip(&index.files) {
        if rel != &expected.path {
            return Err(invalid(format!(
                "Built app bundle file mismatch: expected {}, found {rel}",
                expected.path
            )));
        }
        let (size, sha) = engine_payload::sha256_file(path)?;
        if size != expected.size || sha != expected.sha256 {
            return Err(invalid(format!(
                "Built app bundle file digest mismatch for {rel}"
            )));
        }
        #[cfg(unix)]
        {
            let actual_mode = file_mode_of(path)?;
            if actual_mode != expected.mode {
                return Err(invalid(format!(
                    "Built app bundle file mode mismatch for {rel}"
                )));
            }
        }
    }
    if found_symlinks != index.symlinks {
        return Err(invalid(
            "Built app bundle symlinks do not match signed index",
        ));
    }
    if found_empty_dirs != index.empty_dirs {
        return Err(invalid(
            "Built app bundle empty directories do not match signed index",
        ));
    }
    Ok(())
}

/// High-level end-to-end download and assembly helper for macOS `.app` bundle delta updates:
/// 1. Validates the signed `AppBundleChunkIndex` against `contract` and optional `EngineFileList`.
/// 2. Scans the running `.app` and local engines read-only.
/// 3. Computes missing chunks (minus verified cache), checks free space, plans merged ranges,
///    notifies `on_planned_bytes(range_bytes)`, and fetches ranges into `cache_dir`.
/// 4. Assembles and strictly verifies `build_bundle_dir` (with one refetch retry if a local
///    source file changed mid-build).
#[allow(clippy::too_many_arguments)]
pub(crate) async fn download_and_build_app_bundle(
    index_compressed: &[u8],
    contract: &ReleaseContract,
    expected_version: &str,
    expected_target: &str,
    expected_arch: &str,
    expected_engine_list: Option<&EngineFileList>,
    pack_urls: &[PackUrl],
    running_bundle: Option<&Path>,
    engine_sources: &[LocalSource],
    cache_dir: &Path,
    build_bundle_root: &Path,
    allow_loopback_http: bool,
    cancel: Arc<AtomicBool>,
    on_planned_bytes: impl FnOnce(u64),
    on_progress: Arc<dyn Fn(u64) + Send + Sync>,
) -> AppResult<(AppBundleChunkIndex, PathBuf, u64)> {
    let index = parse_and_verify_app_bundle_index(
        index_compressed,
        contract,
        expected_version,
        expected_target,
        expected_arch,
        expected_engine_list,
    )?;
    let inventory = scan_local_bundle_sources(running_bundle, engine_sources, &index, &cancel)?;

    let mut needed_set: HashSet<usize> = HashSet::new();
    for entry in &index.files {
        if inventory.whole_files.contains_key(&entry.sha256) {
            continue;
        }
        for &cid in &entry.chunks {
            let cidx = cid as usize;
            if !inventory
                .chunks
                .contains_key(index.chunks[cidx].data_sha256())
            {
                needed_set.insert(cidx);
            }
        }
    }
    let needed: Vec<usize> = needed_set.into_iter().collect();
    let missing =
        engine_chunks::missing_from_cache_for(&index.packs, &index.chunks, cache_dir, &needed);
    let missing_stored_bytes: u64 = missing
        .iter()
        .map(|&cid| index.chunks[cid].stored_size())
        .sum();

    let space_root = build_bundle_root.parent().unwrap_or(cache_dir);
    fs::create_dir_all(space_root)?;
    let required_space = missing_stored_bytes
        .checked_add(contract.unpacked_size)
        .and_then(|s| s.checked_add(SPACE_MARGIN_BYTES))
        .ok_or_else(|| invalid("App delta update space estimate overflow"))?;
    if engine_payload::free_space(space_root)? < required_space {
        return Err(invalid(
            "Not enough free disk space to build the macOS delta update",
        ));
    }

    let ranges = engine_chunks::plan_ranges_for(&index.packs, &index.chunks, &missing);
    let fetched_bytes: u64 = ranges.iter().map(PackRange::len).sum();
    on_planned_bytes(fetched_bytes);

    engine_chunks::fetch_ranges_into_cache_for(
        &index.packs,
        &index.chunks,
        pack_urls,
        &ranges,
        cache_dir,
        allow_loopback_http,
        cancel.clone(),
        on_progress.clone(),
    )
    .await?;

    let build_bundle_dir = build_bundle_root.join(&index.bundle_name);
    match assemble_app_bundle(&index, &inventory, cache_dir, &build_bundle_dir, &cancel) {
        Ok(()) => Ok((index, build_bundle_dir, fetched_bytes)),
        Err(AssembleError::MissingLocalChunks(extra_missing)) => {
            let extra_ranges =
                engine_chunks::plan_ranges_for(&index.packs, &index.chunks, &extra_missing);
            let extra_bytes: u64 = extra_ranges.iter().map(PackRange::len).sum();
            engine_chunks::fetch_ranges_into_cache_for(
                &index.packs,
                &index.chunks,
                pack_urls,
                &extra_ranges,
                cache_dir,
                allow_loopback_http,
                cancel.clone(),
                on_progress,
            )
            .await?;
            assemble_app_bundle(&index, &inventory, cache_dir, &build_bundle_dir, &cancel)
                .map_err(|e| match e {
                    AssembleError::Other(err) => err,
                    AssembleError::MissingLocalChunks(_) => {
                        invalid("macOS delta bundle assembly still missing chunks after refetch")
                    }
                })?;
            Ok((
                index,
                build_bundle_dir,
                fetched_bytes.saturating_add(extra_bytes),
            ))
        }
        Err(AssembleError::Other(err)) => Err(err),
    }
}

/// Adopt `Contents/Resources/engine/` from an already verified built `.app` bundle directory
/// into a fresh `staging_engine_dir` via copy/CoW reflink and re-hash every file against `list`.
pub(crate) fn adopt_engine_from_bundle_dir(
    bundle_engine_dir: &Path,
    staging_engine_dir: &Path,
    list: &EngineFileList,
) -> AppResult<Vec<InstalledEngineFile>> {
    if !bundle_engine_dir.is_dir() || is_reparse_or_symlink(bundle_engine_dir) {
        return Err(invalid(
            "Built app bundle engine folder is missing or invalid",
        ));
    }
    let mut raw_paths = Vec::new();
    engine_chunks::collect_strict_plain_files(bundle_engine_dir, &mut raw_paths)?;
    fs::create_dir_all(staging_engine_dir)?;
    let mut created_dirs = HashSet::new();
    created_dirs.insert(staging_engine_dir.to_path_buf());

    let mut files = Vec::with_capacity(raw_paths.len());
    for full in raw_paths {
        let rel = full
            .strip_prefix(bundle_engine_dir)
            .map_err(|_| invalid("Bundle engine file escaped root"))?;
        let relative = engine_payload::canonical_relative_path(rel);
        let dest = prepare_new_file_path(staging_engine_dir, &relative, &mut created_dirs)?;
        clone_or_copy_into_new(&full, &dest)?;
        let mode = file_mode_of(&full)?;
        apply_file_mode(&dest, mode)?;
        update_storage::sync_file(&dest)?;
        let (size, sha256) = engine_payload::sha256_file(&dest)?;
        files.push(InstalledEngineFile {
            path: relative,
            size,
            sha256,
        });
    }
    for dir in &created_dirs {
        update_storage::sync_dir(dir)?;
    }
    files.sort_by(|a, b| a.path.cmp(&b.path));
    updates::require_listed_files(&files, list)?;
    Ok(files)
}

#[derive(Clone, Copy, Debug, Deserialize, Serialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
enum MacosSwapPhase {
    Preparing,
    Swapping,
    Cleaning,
}

#[derive(Clone, Debug, Deserialize, Serialize, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
struct MacosSwapJournal {
    current: PathBuf,
    staged: PathBuf,
    expected_version: String,
    executable_relpath: String,
    phase: MacosSwapPhase,
}

fn write_macos_swap_journal(journal: &Path, record: &MacosSwapJournal) -> AppResult<()> {
    let step = match record.phase {
        MacosSwapPhase::Preparing => "macos-journal-prepare",
        MacosSwapPhase::Swapping => "macos-journal-swapping",
        MacosSwapPhase::Cleaning => "macos-journal-cleaning",
    };
    update_storage::fault(step)?;
    update_storage::write_atomic(journal, &serde_json::to_vec(record)?)
}

fn is_our_staged_bundle(staged: &Path, current: &Path) -> bool {
    let (Some(parent), Some(cur_parent), Some(cur_name), Some(staged_name)) = (
        staged.parent(),
        current.parent(),
        current.file_name().and_then(|n| n.to_str()),
        staged.file_name().and_then(|n| n.to_str()),
    ) else {
        return false;
    };
    if parent != cur_parent {
        return false;
    }
    let prefix = format!(".{cur_name}.new-");
    staged_name
        .strip_prefix(&prefix)
        .and_then(|rest| rest.strip_suffix(".app"))
        .is_some_and(|id| uuid::Uuid::try_parse(id).is_ok())
}

fn remove_staged_bundle_safely(staged: &Path, current: &Path) -> AppResult<()> {
    if !is_our_staged_bundle(staged, current) {
        return Err(invalid("Refused to remove unexpected staged bundle path"));
    }
    match fs::symlink_metadata(staged) {
        Ok(meta) if meta.file_type().is_dir() && !is_reparse_or_symlink(staged) => {
            fs::remove_dir_all(staged)?;
            if let Some(parent) = staged.parent() {
                update_storage::sync_dir(parent)?;
            }
            Ok(())
        }
        Ok(_) => Err(invalid("Staged bundle path is not a plain directory")),
        Err(err) if err.kind() == io::ErrorKind::NotFound => Ok(()),
        Err(err) => Err(err.into()),
    }
}

/// Copy/reflink a verified built bundle into a brand-new sibling `staged` directory beside
/// `current`, then re-verify every file, mode, and symlink where it lies on the target volume.
fn stage_bundle_beside_target(
    built_bundle: &Path,
    staged: &Path,
    index: &AppBundleChunkIndex,
) -> AppResult<()> {
    if fs::symlink_metadata(staged).is_ok() {
        return Err(invalid("Staged macOS bundle path already exists"));
    }
    fs::create_dir(staged)?;
    let mut created_dirs = HashSet::new();
    created_dirs.insert(staged.to_path_buf());

    for entry in &index.files {
        let src = built_bundle.join(&entry.path);
        let dest = prepare_new_file_path(staged, &entry.path, &mut created_dirs)?;
        clone_or_copy_into_new(&src, &dest)?;
        apply_file_mode(&dest, entry.mode)?;
        update_storage::sync_file(&dest)?;
    }
    for empty_dir in &index.empty_dirs {
        create_bundle_empty_dir(staged, empty_dir, &mut created_dirs)?;
    }
    for link in &index.symlinks {
        create_bundle_symlink(staged, link, &mut created_dirs)?;
    }
    for dir in &created_dirs {
        update_storage::sync_dir(dir)?;
    }
    verify_built_app_bundle(staged, index)?;
    Ok(())
}

/// Atomically exchange two directory entries on macOS via `renamex_np(..., RENAME_SWAP)`.
#[cfg(target_os = "macos")]
pub(crate) fn atomic_swap_bundles(a: &Path, b: &Path) -> AppResult<()> {
    use std::ffi::CString;
    use std::os::unix::ffi::OsStrExt;
    let c_a = CString::new(a.as_os_str().as_bytes())
        .map_err(|_| invalid("Bundle path contains an interior NUL byte"))?;
    let c_b = CString::new(b.as_os_str().as_bytes())
        .map_err(|_| invalid("Bundle path contains an interior NUL byte"))?;
    let rc = unsafe { libc::renamex_np(c_a.as_ptr(), c_b.as_ptr(), libc::RENAME_SWAP) };
    if rc != 0 {
        return Err(io::Error::last_os_error().into());
    }
    Ok(())
}

#[cfg(not(target_os = "macos"))]
pub(crate) fn atomic_swap_bundles(_a: &Path, _b: &Path) -> AppResult<()> {
    Err(invalid(
        "Atomic .app bundle swap is supported only on macOS",
    ))
}

/// Touch bundle modification time after swap so macOS Finder / LaunchServices refreshes metadata.
#[cfg(unix)]
fn touch_bundle(path: &Path) {
    use std::ffi::CString;
    use std::os::unix::ffi::OsStrExt;
    if let Ok(c_path) = CString::new(path.as_os_str().as_bytes()) {
        unsafe {
            let _ = libc::utimes(c_path.as_ptr(), std::ptr::null());
        }
    }
}

#[cfg(not(unix))]
fn touch_bundle(_path: &Path) {}

#[cfg(target_os = "macos")]
fn read_codesign_team_id(bundle: &Path) -> AppResult<Option<String>> {
    use std::process::{Command, Stdio};
    let output = Command::new("/usr/bin/codesign")
        .args(["-dvv"])
        .arg(bundle)
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .output()?;
    if !output.status.success() {
        return Err(invalid(format!(
            "Could not inspect bundle code signature for {}",
            bundle.display()
        )));
    }
    let text = String::from_utf8_lossy(&output.stderr);
    for line in text.lines() {
        if let Some(val) = line.strip_prefix("TeamIdentifier=") {
            let trimmed = val.trim();
            if trimmed.is_empty() || trimmed == "not set" {
                return Ok(None);
            }
            return Ok(Some(trimmed.to_owned()));
        }
    }
    Ok(None)
}

/// Verify macOS code signature (`codesign --verify --deep --strict`), matching `TeamIdentifier`
/// against the running bundle (for Developer ID signed builds), and Gatekeeper assessment
/// (`spctl --assess --type execute`) before swapping.
#[cfg(target_os = "macos")]
pub fn verify_macos_bundle_codesign(current_bundle: &Path, staged_bundle: &Path) -> AppResult<()> {
    use std::process::{Command, Stdio};
    let verify = Command::new("/usr/bin/codesign")
        .args(["--verify", "--deep", "--strict", "--verbose=2"])
        .arg(staged_bundle)
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::piped())
        .output()?;
    if !verify.status.success() {
        let detail = String::from_utf8_lossy(&verify.stderr);
        return Err(invalid(format!(
            "New app bundle failed macOS code signature verification: {}",
            detail.trim()
        )));
    }
    let current_team = read_codesign_team_id(current_bundle)?;
    let staged_team = read_codesign_team_id(staged_bundle)?;
    if let Some(expected_team) = current_team {
        if staged_team.as_deref() != Some(expected_team.as_str()) {
            return Err(invalid(
                "New app bundle TeamIdentifier does not match the installed application",
            ));
        }
        let assess = Command::new("/usr/sbin/spctl")
            .args(["--assess", "--type", "execute", "--verbose=2"])
            .arg(staged_bundle)
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::piped())
            .output()?;
        if !assess.status.success() {
            let detail = String::from_utf8_lossy(&assess.stderr);
            return Err(invalid(format!(
                "New app bundle failed macOS Gatekeeper assessment: {}",
                detail.trim()
            )));
        }
    }
    Ok(())
}

#[cfg(not(target_os = "macos"))]
pub fn verify_macos_bundle_codesign(
    _current_bundle: &Path,
    _staged_bundle: &Path,
) -> AppResult<()> {
    Err(invalid("macOS codesign verification runs only on macOS"))
}

/// Default pre-swap verifier: checks codesign/TeamIdentifier/Gatekeeper and verifies the staged
/// bundle executable answers `--headless-update-version` with `index.version`.
pub fn default_pre_swap_check(
    current_bundle: &Path,
    staged_bundle: &Path,
    index: &AppBundleChunkIndex,
) -> AppResult<()> {
    verify_macos_bundle_codesign(current_bundle, staged_bundle)?;
    let staged_exe = staged_bundle.join(&index.executable_relpath);
    let reported = updates::read_executable_update_version(&staged_exe)?;
    if reported != index.version {
        return Err(invalid(format!(
            "Staged app bundle reported version {reported} instead of {}",
            index.version
        )));
    }
    Ok(())
}

/// Default post-swap verifier: confirms the swapped bundle at its final installed path starts
/// and reports `index.version` via `--headless-update-version`.
pub fn default_post_swap_check(
    installed_bundle: &Path,
    index: &AppBundleChunkIndex,
) -> AppResult<()> {
    let installed_exe = installed_bundle.join(&index.executable_relpath);
    let reported = updates::read_executable_update_version(&installed_exe)?;
    if reported != index.version {
        return Err(invalid(format!(
            "Installed app bundle reported version {reported} instead of {}",
            index.version
        )));
    }
    Ok(())
}

/// Transactionally swap `current_bundle` with `built_bundle` using a sibling staging copy,
/// durable swap journal, pre-swap and post-swap verification, atomic `renamex_np(RENAME_SWAP)`,
/// and immediate rollback on any post-swap check failure.
pub fn swap_macos_app_bundle(
    current_bundle: &Path,
    built_bundle: &Path,
    index: &AppBundleChunkIndex,
    journal: &Path,
) -> AppResult<()> {
    swap_macos_app_bundle_with(
        current_bundle,
        built_bundle,
        index,
        journal,
        updates::require_newer_executable,
        default_pre_swap_check,
        default_post_swap_check,
    )
}

#[allow(clippy::too_many_arguments)]
pub(crate) fn swap_macos_app_bundle_with(
    current_bundle: &Path,
    built_bundle: &Path,
    index: &AppBundleChunkIndex,
    journal: &Path,
    check_newer: impl FnOnce(&Path, &str) -> AppResult<()>,
    pre_swap_check: impl FnOnce(&Path, &Path, &AppBundleChunkIndex) -> AppResult<()>,
    post_swap_check: impl FnOnce(&Path, &AppBundleChunkIndex) -> AppResult<()>,
) -> AppResult<()> {
    if is_reparse_or_symlink(current_bundle)
        || !fs::symlink_metadata(current_bundle)?.file_type().is_dir()
    {
        return Err(invalid(
            "Installed .app bundle is a link or not a directory",
        ));
    }
    if current_bundle
        .to_string_lossy()
        .contains("/AppTranslocation/")
    {
        return Err(invalid("Refused to swap an App Translocation bundle"));
    }
    let parent = current_bundle
        .parent()
        .ok_or_else(|| invalid("Installed .app bundle has no parent directory"))?;
    let name = current_bundle
        .file_name()
        .and_then(|n| n.to_str())
        .ok_or_else(|| invalid("Installed .app bundle has no valid filename"))?;
    if !safe_file_name(name) || !name.ends_with(".app") {
        return Err(invalid("Installed .app bundle has an invalid name"));
    }
    if !can_write_bundle_parent(parent) {
        return Err(invalid(
            "App bundle parent folder is not writable without administrator rights",
        ));
    }
    let journal_parent = journal
        .parent()
        .ok_or_else(|| invalid("macOS swap journal has no parent directory"))?;

    let _journal_lock = update_storage::lock_folder(journal_parent)?;
    let _app_lock = if journal_parent.canonicalize()? != parent.canonicalize()? {
        Some(update_storage::lock_folder(parent)?)
    } else {
        None
    };

    if fs::symlink_metadata(journal).is_ok() {
        return Err(invalid(
            "An interrupted macOS bundle update requires recovery first",
        ));
    }

    // Re-verify the downloaded build before staging onto the target volume.
    verify_built_app_bundle(built_bundle, index)?;
    let bundle_bytes: u64 = index.files.iter().map(|f| f.size).sum();
    let required = bundle_bytes
        .checked_add(SPACE_MARGIN_BYTES)
        .ok_or_else(|| invalid("Target volume space calculation overflow"))?;
    if engine_payload::free_space(parent)? < required {
        return Err(invalid(
            "Not enough free disk space on the application volume to swap the update",
        ));
    }

    let id = uuid::Uuid::new_v4();
    let mut record = MacosSwapJournal {
        current: current_bundle.to_path_buf(),
        // Keep the `.app` suffix so codesign and Gatekeeper (`spctl`) inspect the staged
        // sibling as a full application bundle before swapping.
        staged: parent.join(format!(".{name}.new-{id}.app")),
        expected_version: index.version.clone(),
        executable_relpath: index.executable_relpath.clone(),
        phase: MacosSwapPhase::Preparing,
    };

    // Under the lock, prevent a surviving old process from downgrading a newer installed copy.
    let current_exe = current_bundle.join(&index.executable_relpath);
    check_newer(&current_exe, &index.version)?;

    let mut swapped = false;
    let swap_result = (|| -> AppResult<()> {
        write_macos_swap_journal(journal, &record)?;
        update_storage::fault("macos-stage")?;
        stage_bundle_beside_target(built_bundle, &record.staged, index)?;
        update_storage::fault("macos-pre-swap-check")?;
        pre_swap_check(current_bundle, &record.staged, index)?;
        update_storage::sync_dir(parent)?;

        record.phase = MacosSwapPhase::Swapping;
        write_macos_swap_journal(journal, &record)?;
        update_storage::fault("macos-swap-renamex")?;
        atomic_swap_bundles(&record.staged, current_bundle)?;
        swapped = true;
        update_storage::fault("macos-swap-sync")?;
        update_storage::sync_dir(parent)?;

        update_storage::fault("macos-post-swap-check")?;
        post_swap_check(current_bundle, index)?;
        Ok(())
    })();

    if let Err(error) = swap_result {
        if swapped {
            // Roll back atomically; keep journal + backup intact if rollback itself fails.
            atomic_swap_bundles(&record.staged, current_bundle)?;
            update_storage::sync_dir(parent)?;
        }
        let _ = remove_staged_bundle_safely(&record.staged, current_bundle);
        let _ = fs::remove_file(journal);
        let _ = update_storage::sync_dir(journal_parent);
        return Err(error);
    }

    // Commit point: mark journal Cleaning so any crash during old-bundle deletion finishes
    // cleanup rather than rolling back an accepted installation.
    record.phase = MacosSwapPhase::Cleaning;
    write_macos_swap_journal(journal, &record)?;
    touch_bundle(current_bundle);

    update_storage::fault("macos-cleanup-old")?;
    let _ = remove_staged_bundle_safely(&record.staged, current_bundle);
    update_storage::fault("macos-cleanup-journal")?;
    let _ = fs::remove_file(journal);
    let _ = update_storage::sync_dir(journal_parent);
    Ok(())
}

/// Recover an interrupted macOS `.app` bundle swap at startup before anything else runs.
/// Returns `Ok(Some(restored_executable))` if a rollback restored the previous `.app` bundle
/// (so the caller can relaunch it if this process is running the unaccepted copy).
pub fn recover_interrupted_macos_swap(journal: &Path) -> AppResult<Option<PathBuf>> {
    recover_interrupted_macos_swap_with(journal, updates::read_executable_update_version)
}

pub(crate) fn recover_interrupted_macos_swap_with(
    journal: &Path,
    read_version: impl Fn(&Path) -> AppResult<String>,
) -> AppResult<Option<PathBuf>> {
    update_storage::remove_stale_temporaries(journal);
    if fs::symlink_metadata(journal).is_err() {
        return Ok(None);
    }
    let journal_parent = journal
        .parent()
        .ok_or_else(|| invalid("macOS swap journal has no parent directory"))?;
    let _journal_lock = update_storage::lock_folder(journal_parent)?;
    let Ok(bytes) = fs::read(journal) else {
        return Ok(None);
    };
    let record: MacosSwapJournal = serde_json::from_slice(&bytes)
        .map_err(|e| invalid(format!("Corrupt macOS swap journal: {e}")))?;

    let cur_name_ok = record
        .current
        .file_name()
        .and_then(|n| n.to_str())
        .is_some_and(|n| safe_file_name(n) && n.ends_with(".app"));
    if !cur_name_ok
        || is_reparse_or_symlink(&record.current)
        || !is_our_staged_bundle(&record.staged, &record.current)
        || !is_safe_bundle_relpath(&record.executable_relpath)
    {
        return Err(invalid(
            "macOS swap journal contains an invalid bundle path",
        ));
    }
    let parent = record
        .current
        .parent()
        .ok_or_else(|| invalid("Journalled .app bundle has no parent directory"))?;
    let _app_lock = if journal_parent.canonicalize()? != parent.canonicalize()? {
        Some(update_storage::lock_folder(parent)?)
    } else {
        None
    };

    // Re-read journal under both locks in case a rival start already completed recovery.
    let Ok(bytes) = fs::read(journal) else {
        return Ok(None);
    };
    let record: MacosSwapJournal = serde_json::from_slice(&bytes)
        .map_err(|e| invalid(format!("Corrupt macOS swap journal: {e}")))?;

    match record.phase {
        MacosSwapPhase::Preparing | MacosSwapPhase::Cleaning => {
            remove_staged_bundle_safely(&record.staged, &record.current)?;
            fs::remove_file(journal)?;
            update_storage::sync_dir(journal_parent)?;
            Ok(None)
        }
        MacosSwapPhase::Swapping => {
            let staged_present = fs::symlink_metadata(&record.staged)
                .is_ok_and(|m| m.file_type().is_dir() && !is_reparse_or_symlink(&record.staged));
            if !staged_present {
                fs::remove_file(journal)?;
                update_storage::sync_dir(journal_parent)?;
                return Ok(None);
            }
            let current_exe = record.current.join(&record.executable_relpath);
            let staged_exe = record.staged.join(&record.executable_relpath);
            let current_is_new = read_version(&current_exe)
                .map(|v| v == record.expected_version)
                .unwrap_or_else(|_| {
                    // If the new binary crashed/failed to report, check whether staged holds a
                    // working older version (meaning swap already occurred!).
                    read_version(&staged_exe).is_ok_and(|v| v != record.expected_version)
                });
            if current_is_new {
                atomic_swap_bundles(&record.staged, &record.current)?;
                update_storage::sync_dir(parent)?;
                touch_bundle(&record.current);
                remove_staged_bundle_safely(&record.staged, &record.current)?;
                fs::remove_file(journal)?;
                update_storage::sync_dir(journal_parent)?;
                Ok(Some(record.current.join(&record.executable_relpath)))
            } else {
                // Crash occurred before renamex_np ran: current is still the working old bundle.
                remove_staged_bundle_safely(&record.staged, &record.current)?;
                fs::remove_file(journal)?;
                update_storage::sync_dir(journal_parent)?;
                Ok(None)
            }
        }
    }
}

#[cfg(test)]
mod tests;
