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
    collections::{HashMap, HashSet, VecDeque},
    fs::{self, File, OpenOptions},
    io::{self, Read, Seek, SeekFrom, Write},
    path::{Component, Path, PathBuf},
    sync::{
        atomic::{AtomicBool, Ordering},
        Arc,
    },
};

use fastcdc::v2020::StreamCDC;
use flate2::read::GzDecoder;
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};

use crate::{
    engine_chunks::{
        self, apply_file_mode, check_no_filesystem_aliases, clone_or_copy_into_new,
        collect_plain_files, decompress_chunk_exact, decompress_zstd_bounded, file_mode_of,
        filesystem_component_key, hex_sha256, is_reparse_or_symlink, is_valid_sha256, plain_folder,
        prepare_new_file_path, validate_packs_and_chunks, AssembleError, ChunkRecord,
        ChunkingParams, FetchPolicy, LocalChunkRef, LocalInventory, LocalSource, PackMeta,
        PackRange, PackUrl, VerifiedCacheDir, COMPRESSION_ZSTD, MAX_CHUNKS, MAX_FILES,
        MAX_INDEX_COMPRESSED, MAX_INDEX_DECOMPRESSED, MAX_PACKS, MAX_PACK_BYTES,
        MAX_STORED_OVERHEAD, MODE_EXEC, MODE_FILE, SPACE_MARGIN_BYTES,
    },
    engine_files::EngineFileList,
    engine_payload::{self, InstalledEngineFile},
    error::{AppError, AppResult},
    types::PROTOCOL_VERSION,
    update_storage,
    updates::{self, invalid, safe_file_name, safe_id, ReleaseContract},
};

pub const APP_BUNDLE_INDEX_SCHEMA_VERSION: u32 = 1;
pub const MAX_APP_SYMLINKS: usize = 4_096;
pub const MAX_APP_EMPTY_DIRS: usize = 4_096;
pub const MAX_SYMLINK_TARGET_LEN: usize = 512;
pub const MAX_SYMLINK_EXPANSIONS: usize = 32;
pub const MACOS_SWAP_JOURNAL: &str = "macos-bundle-swap-journal.json";
/// Beside the journal: which journal file failed to recover at the previous start.
#[cfg(target_os = "macos")]
const MACOS_SWAP_RECOVERY_FAILED: &str = "macos-bundle-swap-recovery-failed.txt";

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

fn normalized_relpath_key(components: &[String]) -> String {
    components
        .iter()
        .map(|c| filesystem_component_key(c))
        .collect::<Vec<_>>()
        .join("/")
}

/// Resolve the complete bundle symlink graph using POSIX intermediate-symlink expansion with
/// cycle/depth limits (`MAX_SYMLINK_EXPANSIONS`), guaranteeing that no symlink or chain of
/// symlinks can escape `Contents/` (even when an intermediate symlink points to a shallower
/// directory before subsequent `..` segments).
pub fn validate_bundle_symlink_graph(symlinks: &[AppBundleSymlink]) -> AppResult<()> {
    let mut link_map: HashMap<String, &str> = HashMap::with_capacity(symlinks.len());
    for link in symlinks {
        validate_bundle_symlink_target(&link.path, &link.target)?;
        let comps: Vec<String> = link.path.split('/').map(str::to_owned).collect();
        let key = normalized_relpath_key(&comps);
        if link_map.insert(key, link.target.as_str()).is_some() {
            return Err(invalid(format!(
                "Duplicate or colliding symlink path in bundle: {}",
                link.path
            )));
        }
    }

    for link in symlinks {
        let mut current: Vec<String> = link.path.split('/').map(str::to_owned).collect();
        current.pop(); // start from parent directory of link
        let mut queue: VecDeque<String> = link.target.split('/').map(str::to_owned).collect();
        let mut expansions = 0usize;
        let mut steps = 0usize;
        const MAX_STEPS: usize = 512;

        while let Some(seg) = queue.pop_front() {
            steps += 1;
            if steps > MAX_STEPS {
                return Err(invalid(format!(
                    "Symlink resolution exceeded step limit for {}",
                    link.path
                )));
            }
            if seg == "." {
                continue;
            }
            if seg == ".." {
                // Depth 1 is `Contents/`; popping from depth <= 1 reaches bundle root or escapes.
                if current.len() <= 1 {
                    return Err(invalid(format!(
                        "Symlink chain escapes app bundle for {}: {}",
                        link.path, link.target
                    )));
                }
                current.pop();
                continue;
            }
            current.push(seg);
            let key = normalized_relpath_key(&current);
            if let Some(&next_target) = link_map.get(&key) {
                expansions += 1;
                if expansions > MAX_SYMLINK_EXPANSIONS {
                    return Err(invalid(format!(
                        "Symlink chain exceeds expansion limit or forms a cycle for {}",
                        link.path
                    )));
                }
                current.pop();
                for part in next_target.split('/').rev() {
                    queue.push_front(part.to_owned());
                }
            }
        }

        if current.is_empty() || filesystem_component_key(&current[0]) != "contents" {
            return Err(invalid(format!(
                "Symlink chain resolves outside Contents/ for {}: {}",
                link.path, link.target
            )));
        }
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
    validate_bundle_symlink_graph(&index.symlinks)?;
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

struct HashingReader<R> {
    inner: R,
    hasher: Sha256,
}

impl<R: Read> HashingReader<R> {
    fn new(inner: R) -> Self {
        Self {
            inner,
            hasher: Sha256::new(),
        }
    }

    fn finish(mut self) -> io::Result<String> {
        io::copy(&mut self, &mut io::sink())?;
        Ok(self
            .hasher
            .finalize()
            .iter()
            .map(|b| format!("{b:02x}"))
            .collect())
    }
}

impl<R: Read> Read for HashingReader<R> {
    fn read(&mut self, buf: &mut [u8]) -> io::Result<usize> {
        let n = self.inner.read(buf)?;
        if n > 0 {
            self.hasher.update(&buf[..n]);
        }
        Ok(n)
    }
}

#[derive(Debug, PartialEq, Eq)]
struct ArchiveFileMeta {
    path: String,
    size: u64,
    sha256: String,
    mode: u32,
}

struct ArchiveInventory {
    archive_sha256: String,
    bundle_name: String,
    files: Vec<ArchiveFileMeta>,
    symlinks: Vec<AppBundleSymlink>,
    empty_dirs: Vec<String>,
}

/// Stream a `.app.tar.gz` archive once, computing its raw SHA-256 and extracting the complete
/// bundle inventory (regular files with size/SHA-256/normalized mode, symlinks, and empty dirs)
/// so `verify-app` proves true archive equivalence rather than index self-consistency alone.
/// Bounds enforced while streaming `.app.tar.gz` during release inventory verification
/// (aligned with `app_archive_engine.rs` limits so a crafted archive cannot exhaust memory/CPU).
const MAX_ARCHIVE_COMPRESSED_BYTES: u64 = 4 * 1024 * 1024 * 1024;
const MAX_ARCHIVE_DECOMPRESSED_BYTES: u64 = 6 * 1024 * 1024 * 1024;
const MAX_ARCHIVE_ENTRIES: usize = 100_000;
const MAX_ARCHIVE_PATH_BYTES: usize = 4096;
const MAX_ARCHIVE_PAX_BYTES: u64 = 64 * 1024;

struct BoundedCompressedReader<R> {
    inner: R,
    remaining: u64,
    error_message: &'static str,
}

impl<R> BoundedCompressedReader<R> {
    fn new(inner: R, limit: u64, error_message: &'static str) -> Self {
        Self {
            inner,
            remaining: limit,
            error_message,
        }
    }

    fn into_inner(self) -> R {
        self.inner
    }
}

impl<R: Read> Read for BoundedCompressedReader<R> {
    fn read(&mut self, buf: &mut [u8]) -> io::Result<usize> {
        if buf.is_empty() {
            return Ok(0);
        }
        if self.remaining == 0 {
            let mut probe = [0u8; 1];
            if self.inner.read(&mut probe)? > 0 {
                return Err(io::Error::new(
                    io::ErrorKind::InvalidData,
                    self.error_message,
                ));
            }
            return Ok(0);
        }
        let max_now = (buf.len() as u64).min(self.remaining) as usize;
        let n = self.inner.read(&mut buf[..max_now])?;
        self.remaining -= n as u64;
        Ok(n)
    }
}

fn parse_tar_field_u64(field: &[u8]) -> AppResult<u64> {
    if field.is_empty() {
        return Ok(0);
    }
    if (field[0] & 0x80) != 0 {
        if (field[0] & 0x40) != 0 {
            return Err(invalid("Negative tar numeric field"));
        }
        let mut value = u64::from(field[0] & 0x3f);
        for &byte in &field[1..] {
            value = value
                .checked_mul(256)
                .ok_or_else(|| invalid("Tar numeric field overflow"))?
                | u64::from(byte);
        }
        return Ok(value);
    }
    let trimmed = std::str::from_utf8(field)
        .map_err(|_| invalid("Invalid tar octal field"))?
        .trim_matches(|c: char| c == '\0' || c == ' ');
    if trimmed.is_empty() {
        return Ok(0);
    }
    u64::from_str_radix(trimmed, 8).map_err(|_| invalid("Invalid tar octal field"))
}

fn verify_tar_header_checksum(block: &[u8; 512]) -> bool {
    let Ok(expected) = parse_tar_field_u64(&block[148..156]) else {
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

fn tar_cstr(field: &[u8]) -> AppResult<String> {
    let end = field.iter().position(|&b| b == 0).unwrap_or(field.len());
    std::str::from_utf8(&field[..end])
        .map(str::to_owned)
        .map_err(|_| invalid("Non-UTF-8 tar header field in app archive"))
}

fn tar_header_path(block: &[u8; 512]) -> AppResult<String> {
    let name = tar_cstr(&block[0..100])?;
    // Only true POSIX USTAR (`"ustar\0"` + `"00"`) uses bytes 345..500 as a path prefix;
    // GNU tar (`"ustar  \0"`) stores timestamps in that region.
    if &block[257..263] == b"ustar\0" && &block[263..265] == b"00" {
        let prefix = tar_cstr(&block[345..500])?;
        if !prefix.is_empty() {
            return Ok(format!("{prefix}/{name}"));
        }
    }
    Ok(name)
}

fn read_exact_or_eof(reader: &mut impl Read, buf: &mut [u8]) -> io::Result<usize> {
    let mut filled = 0;
    while filled < buf.len() {
        let n = reader.read(&mut buf[filled..])?;
        if n == 0 {
            break;
        }
        filled += n;
    }
    Ok(filled)
}

fn skip_exact(reader: &mut impl Read, count: u64) -> AppResult<()> {
    if count == 0 {
        return Ok(());
    }
    let copied = io::copy(&mut reader.take(count), &mut io::sink())?;
    if copied != count {
        return Err(invalid("Truncated tar entry in app archive"));
    }
    Ok(())
}

#[derive(Default)]
struct PaxOverrides {
    path: Option<String>,
    linkpath: Option<String>,
    size: Option<u64>,
}

fn parse_pax_records(data: &[u8], is_global: bool) -> AppResult<PaxOverrides> {
    let mut out = PaxOverrides::default();
    let mut pos = 0usize;
    while pos < data.len() {
        let rest = &data[pos..];
        let sp = rest
            .iter()
            .position(|&b| b == b' ')
            .ok_or_else(|| invalid("Malformed PAX record in app archive"))?;
        let len_str = std::str::from_utf8(&rest[..sp])
            .map_err(|_| invalid("Invalid PAX record length in app archive"))?;
        let rec_len: usize = len_str
            .parse()
            .map_err(|_| invalid("Invalid PAX record length in app archive"))?;
        if rec_len <= sp + 2 || pos.checked_add(rec_len).is_none_or(|end| end > data.len()) {
            return Err(invalid("Out-of-bounds PAX record length in app archive"));
        }
        let rec = &data[pos + sp + 1..pos + rec_len];
        if rec.last() != Some(&b'\n') {
            return Err(invalid("Unterminated PAX record in app archive"));
        }
        let body = &rec[..rec.len() - 1];
        let eq = body
            .iter()
            .position(|&b| b == b'=')
            .ok_or_else(|| invalid("Malformed PAX key/value in app archive"))?;
        let key = &body[..eq];
        let val = &body[eq + 1..];
        if key.starts_with(b"GNU.sparse.") {
            return Err(invalid("Sparse entries are not allowed in app archive"));
        }
        if key == b"size" {
            if is_global {
                return Err(invalid(
                    "Global PAX size overrides are not allowed in app archive",
                ));
            }
            if out.size.is_some() {
                return Err(invalid("Duplicate PAX size record in app archive"));
            }
            let text = std::str::from_utf8(val)
                .map_err(|_| invalid("Invalid PAX size value in app archive"))?;
            let parsed: u64 = text
                .parse()
                .map_err(|_| invalid("Invalid PAX size value in app archive"))?;
            out.size = Some(parsed);
        } else if key == b"path" {
            if is_global {
                return Err(invalid(
                    "Global PAX path overrides are not allowed in app archive",
                ));
            }
            if out.path.is_some() {
                return Err(invalid("Duplicate PAX path record in app archive"));
            }
            if val.len() > MAX_ARCHIVE_PATH_BYTES {
                return Err(invalid("App archive entry path exceeds maximum length"));
            }
            out.path = Some(
                std::str::from_utf8(val)
                    .map_err(|_| invalid("Non-UTF-8 PAX path in app archive"))?
                    .to_owned(),
            );
        } else if key == b"linkpath" {
            if is_global {
                return Err(invalid(
                    "Global PAX linkpath overrides are not allowed in app archive",
                ));
            }
            if out.linkpath.is_some() {
                return Err(invalid("Duplicate PAX linkpath record in app archive"));
            }
            if val.len() > MAX_ARCHIVE_PATH_BYTES {
                return Err(invalid("App archive symlink target exceeds maximum length"));
            }
            out.linkpath = Some(
                std::str::from_utf8(val)
                    .map_err(|_| invalid("Non-UTF-8 PAX linkpath in app archive"))?
                    .to_owned(),
            );
        }
        pos += rec_len;
    }
    Ok(out)
}

fn inspect_app_archive_inventory(archive_path: &Path) -> AppResult<ArchiveInventory> {
    inspect_app_archive_inventory_with_limits(
        archive_path,
        MAX_ARCHIVE_COMPRESSED_BYTES,
        MAX_ARCHIVE_DECOMPRESSED_BYTES,
        MAX_ARCHIVE_ENTRIES,
    )
}

/// Single-parser streaming tar+gzip inspector: enforces compressed cap, decompressed cap,
/// per-extension header cap BEFORE allocation, checksum validation, sparse rejection, and full
/// raw stream SHA-256 without dual-parser offset divergence.
fn inspect_app_archive_inventory_with_limits(
    archive_path: &Path,
    max_compressed_bytes: u64,
    max_decompressed_bytes: u64,
    max_entries: usize,
) -> AppResult<ArchiveInventory> {
    let meta = fs::symlink_metadata(archive_path)?;
    if !meta.file_type().is_file() || meta.len() > max_compressed_bytes {
        return Err(invalid(
            "App archive is not a regular file or exceeds compressed size limit",
        ));
    }
    let file = File::open(archive_path)?;
    let open_meta = file.metadata()?;
    if !open_meta.file_type().is_file() || open_meta.len() > max_compressed_bytes {
        return Err(invalid(
            "App archive is not a regular file or exceeds compressed size limit",
        ));
    }
    let bounded_compressed = BoundedCompressedReader::new(
        file,
        max_compressed_bytes,
        "App archive exceeds maximum compressed size limit",
    );
    let hashing = HashingReader::new(bounded_compressed);
    let mut stream = BoundedCompressedReader::new(
        GzDecoder::new(hashing),
        max_decompressed_bytes,
        "App archive exceeds maximum decompressed size budget",
    );

    let mut bundle_name: Option<String> = None;
    let mut files: Vec<ArchiveFileMeta> = Vec::new();
    let mut symlinks: Vec<AppBundleSymlink> = Vec::new();
    let mut declared_dirs: HashSet<String> = HashSet::new();
    let mut non_empty_dirs: HashSet<String> = HashSet::new();
    let mut entry_count: usize = 0;
    let mut header_count: usize = 0;
    let max_headers = max_entries.saturating_mul(3);

    let mut pending_gnu_path: Option<String> = None;
    let mut pending_gnu_link: Option<String> = None;
    let mut pending_pax: Option<PaxOverrides> = None;

    let mark_ancestors_non_empty = |rel: &str, non_empty: &mut HashSet<String>| {
        let mut cur = rel;
        while let Some((parent, _)) = cur.rsplit_once('/') {
            non_empty.insert(parent.to_owned());
            cur = parent;
        }
    };

    let mut block = [0u8; 512];
    loop {
        let n = read_exact_or_eof(&mut stream, &mut block)?;
        if n == 0 {
            break;
        }
        if n < 512 {
            return Err(invalid("Truncated tar header block in app archive"));
        }
        if block.iter().all(|&b| b == 0) {
            break;
        }
        header_count += 1;
        if header_count > max_headers {
            return Err(invalid("App archive exceeds maximum entry count"));
        }
        if !verify_tar_header_checksum(&block) {
            return Err(invalid("Invalid tar header checksum in app archive"));
        }
        let typeflag = block[156];
        let header_size = parse_tar_field_u64(&block[124..136])?;
        if typeflag == b'S' {
            return Err(invalid("Sparse entries are not allowed in app archive"));
        }
        match typeflag {
            b'L' | b'K' => {
                if header_size > (MAX_ARCHIVE_PATH_BYTES + 1) as u64 {
                    return Err(invalid("Tar extension header exceeds size limit"));
                }
                let mut payload = vec![0u8; header_size as usize];
                stream.read_exact(&mut payload)?;
                let pad = (512 - (header_size % 512)) % 512;
                skip_exact(&mut stream, pad)?;
                while payload.last() == Some(&0) {
                    payload.pop();
                }
                if payload.len() > MAX_ARCHIVE_PATH_BYTES {
                    return Err(invalid("App archive entry path exceeds maximum length"));
                }
                let text = String::from_utf8(payload)
                    .map_err(|_| invalid("Non-UTF-8 GNU long name/link in app archive"))?;
                if typeflag == b'L' {
                    pending_gnu_path = Some(text);
                } else {
                    pending_gnu_link = Some(text);
                }
                continue;
            }
            b'x' | b'g' => {
                if header_size > MAX_ARCHIVE_PAX_BYTES {
                    return Err(invalid("Tar extension header exceeds size limit"));
                }
                let mut payload = vec![0u8; header_size as usize];
                stream.read_exact(&mut payload)?;
                let pad = (512 - (header_size % 512)) % 512;
                skip_exact(&mut stream, pad)?;
                let parsed = parse_pax_records(&payload, typeflag == b'g')?;
                if typeflag == b'x' {
                    pending_pax = Some(parsed);
                }
                continue;
            }
            _ => {}
        }

        entry_count += 1;
        if entry_count > max_entries {
            return Err(invalid("App archive exceeds maximum entry count"));
        }
        let pax = pending_pax.take().unwrap_or_default();
        let entry_size = pax.size.unwrap_or(header_size);
        let raw_path_str = pax
            .path
            .or_else(|| pending_gnu_path.take())
            .map_or_else(|| tar_header_path(&block), Ok)?;
        let raw_link_opt = pax.linkpath.or_else(|| pending_gnu_link.take());
        if raw_path_str.len() > MAX_ARCHIVE_PATH_BYTES {
            return Err(invalid("App archive entry path exceeds maximum length"));
        }
        let raw_path = Path::new(&raw_path_str);
        let components: Vec<String> = raw_path
            .components()
            .map(|c| match c {
                Component::Normal(s) => s.to_str().map(str::to_owned),
                _ => None,
            })
            .collect::<Option<Vec<_>>>()
            .filter(|v| !v.is_empty())
            .ok_or_else(|| invalid("Unsafe path inside app archive"))?;

        match &bundle_name {
            Some(existing) if existing != &components[0] => {
                return Err(invalid(
                    "App archive contains more than one top-level bundle",
                ));
            }
            Some(_) => {}
            None => {
                if !safe_file_name(&components[0]) || !components[0].ends_with(".app") {
                    return Err(invalid("App archive top-level folder is not a valid .app"));
                }
                bundle_name = Some(components[0].clone());
            }
        }
        let is_dir = typeflag == b'5' || (typeflag == 0 && raw_path_str.ends_with('/'));
        let is_symlink = typeflag == b'2';
        let is_file = (typeflag == b'0' || typeflag == 0) && !is_dir;

        if components.len() == 1 {
            if !is_dir || entry_size != 0 {
                return Err(invalid("App archive top-level entry is not a directory"));
            }
            continue;
        }
        let rel = components[1..].join("/");
        if !is_safe_bundle_relpath(&rel) {
            return Err(invalid(format!("Unsafe path inside app archive: {rel}")));
        }

        if is_dir {
            if entry_size != 0 {
                return Err(invalid(format!(
                    "Directory tar entry has non-zero size in app archive: {rel}"
                )));
            }
            declared_dirs.insert(rel.clone());
            mark_ancestors_non_empty(&rel, &mut non_empty_dirs);
        } else if is_symlink {
            if entry_size != 0 {
                return Err(invalid(format!(
                    "Symlink tar entry has non-zero size in app archive: {rel}"
                )));
            }
            let target = match raw_link_opt {
                Some(t) => t,
                None => tar_cstr(&block[157..257])?,
            };
            if target.is_empty() {
                return Err(invalid(format!(
                    "Missing symlink target in app archive: {rel}"
                )));
            }
            validate_bundle_symlink_target(&rel, &target)?;
            mark_ancestors_non_empty(&rel, &mut non_empty_dirs);
            symlinks.push(AppBundleSymlink { path: rel, target });
        } else if is_file {
            let raw_mode = parse_tar_field_u64(&block[100..108])? as u32;
            let mode = if (raw_mode & 0o111) != 0 {
                MODE_EXEC
            } else {
                MODE_FILE
            };
            let (size, sha256) =
                engine_payload::sha256_reader(&mut (&mut stream).take(entry_size))?;
            if size != entry_size {
                return Err(invalid(format!(
                    "Truncated regular file entry in app archive: {rel}"
                )));
            }
            let pad = (512 - (entry_size % 512)) % 512;
            skip_exact(&mut stream, pad)?;
            mark_ancestors_non_empty(&rel, &mut non_empty_dirs);
            files.push(ArchiveFileMeta {
                path: rel,
                size,
                sha256,
                mode,
            });
        } else {
            return Err(invalid(format!(
                "Unsupported tar entry type in app archive: {rel}"
            )));
        }
    }

    if pending_gnu_path.is_some() || pending_gnu_link.is_some() || pending_pax.is_some() {
        return Err(invalid(
            "Dangling tar extension header at end of app archive",
        ));
    }

    const TRAILING_LIMIT: u64 = 1024 * 1024;
    if io::copy(&mut (&mut stream).take(TRAILING_LIMIT + 1), &mut io::sink())? > TRAILING_LIMIT {
        return Err(invalid("App archive has excess trailing data"));
    }
    let archive_sha256 = stream.into_inner().into_inner().finish()?;
    let bundle_name =
        bundle_name.ok_or_else(|| invalid("App archive does not contain an .app bundle"))?;

    files.sort_by(|a, b| a.path.cmp(&b.path));
    symlinks.sort_by(|a, b| a.path.cmp(&b.path));
    let mut empty_dirs: Vec<String> = declared_dirs
        .into_iter()
        .filter(|d| !non_empty_dirs.contains(d))
        .collect();
    empty_dirs.sort();

    Ok(ArchiveInventory {
        archive_sha256,
        bundle_name,
        files,
        symlinks,
        empty_dirs,
    })
}

/// Verify an existing built app bundle chunk store (`<stem>.app-chunks.json.zst` + packs)
/// against `archive_path` (`.app.tar.gz`) and optional `engine_files_path` by:
/// 1. Checking raw `archive_sha256` AND full tar inventory equivalence (bundle name, every file's
///    path/size/SHA-256/Unix mode, every symlink, and every empty directory) against `.app.tar.gz`.
/// 2. Decoding every chunk from packs, verifying stored & decoded digests, and reconstructing
///    every file's digest.
pub fn verify_app_bundle_chunk_store(
    index_zst_path: &Path,
    archive_path: &Path,
    engine_files_path: Option<&Path>,
    packs_dir: &Path,
) -> AppResult<AppBundleChunkIndex> {
    let archive_inv = inspect_app_archive_inventory(archive_path)?;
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
    if index.archive_sha256 != archive_inv.archive_sha256 {
        return Err(invalid(
            "App bundle chunk index archive_sha256 does not match the .app.tar.gz archive",
        ));
    }
    if index.bundle_name != archive_inv.bundle_name {
        return Err(invalid(format!(
            "App bundle chunk index bundle_name ({}) does not match archive ({})",
            index.bundle_name, archive_inv.bundle_name
        )));
    }
    validate_app_bundle_structure(&index, expected_engine_list.as_ref())?;

    // Verify complete 1-to-1 equivalence between the chunk index and `.app.tar.gz` inventory.
    let index_files: Vec<ArchiveFileMeta> = index
        .files
        .iter()
        .map(|f| ArchiveFileMeta {
            path: f.path.clone(),
            size: f.size,
            sha256: f.sha256.clone(),
            mode: f.mode,
        })
        .collect();
    if index_files != archive_inv.files {
        return Err(invalid(
            "App bundle chunk index files/modes/digests do not match the .app.tar.gz archive",
        ));
    }
    if index.symlinks != archive_inv.symlinks {
        return Err(invalid(
            "App bundle chunk index symlinks do not match the .app.tar.gz archive",
        ));
    }
    if index.empty_dirs != archive_inv.empty_dirs {
        return Err(invalid(
            "App bundle chunk index empty directories do not match the .app.tar.gz archive",
        ));
    }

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

/// Reconstruct a complete `.app` bundle from `packs_dir` into a temporary directory, run
/// `verify_built_app_bundle`, and when `expected_team_id` is supplied verify production macOS
/// code signing against that independent Team ID + Gatekeeper BEFORE running
/// `--headless-update-version` (used by `release_macos_beta.sh`).
pub fn verify_reconstructed_app_bundle_from_packs(
    index: &AppBundleChunkIndex,
    packs_dir: &Path,
    expected_team_id: Option<&str>,
) -> AppResult<()> {
    let temp = tempfile::tempdir()?;
    let bundle_dir = temp.path().join(&index.bundle_name);
    fs::create_dir(&bundle_dir)?;
    let mut created_dirs = HashSet::from([bundle_dir.clone()]);
    let mut pack_files: Vec<File> = Vec::with_capacity(index.packs.len());
    for pack in &index.packs {
        pack_files.push(File::open(packs_dir.join(&pack.name))?);
    }
    for entry in &index.files {
        let dest = prepare_new_file_path(&bundle_dir, &entry.path, &mut created_dirs)?;
        let mut out = OpenOptions::new()
            .write(true)
            .create_new(true)
            .open(&dest)?;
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
            out.write_all(&data)?;
        }
        drop(out);
        apply_file_mode(&dest, entry.mode)?;
    }
    for empty_dir in &index.empty_dirs {
        create_bundle_empty_dir(&bundle_dir, empty_dir, &mut created_dirs)?;
    }
    for link in &index.symlinks {
        create_bundle_symlink(&bundle_dir, link, &mut created_dirs)?;
    }
    verify_built_app_bundle(&bundle_dir, index)?;
    if let Some(team_id) = expected_team_id {
        // Verify independent release TeamIdentifier + Gatekeeper strictly BEFORE execution.
        verify_macos_bundle_codesign_with_team(&bundle_dir, team_id)?;
        let exe = bundle_dir.join(&index.executable_relpath);
        verify_exact_executable_version(&exe, &index.version, "Reconstructed")?;
    }
    Ok(())
}

fn verify_exact_executable_version(
    exe: &Path,
    expected_version: &str,
    label: &str,
) -> AppResult<()> {
    let reported = updates::read_executable_update_version(exe)?;
    if reported != expected_version {
        return Err(invalid(format!(
            "{label} app bundle reported version {reported} instead of {expected_version}"
        )));
    }
    Ok(())
}

fn is_app_translocation_path(path: &Path) -> bool {
    path.components()
        .any(|c| matches!(c, std::path::Component::Normal(name) if name == "AppTranslocation"))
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
    if is_app_translocation_path(bundle) {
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

    let verified_cache = VerifiedCacheDir::open_existing(cache_dir).ok();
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
            if clone_or_copy_into_new(src_path, &dest, entry.size).is_ok() {
                let whole_res = (|| -> AppResult<bool> {
                    apply_file_mode(&dest, entry.mode)?;
                    update_storage::sync_file(&dest)?;
                    let (size, sha) = engine_payload::sha256_file(&dest)?;
                    Ok(size == entry.size && sha == entry.sha256)
                })();
                match whole_res {
                    Ok(true) => built_whole = true,
                    Ok(false) => {
                        let _ = fs::remove_file(&dest);
                    }
                    Err(err) => {
                        let _ = fs::remove_file(&dest);
                        return Err(AssembleError::Other(err));
                    }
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
                if let std::collections::hash_map::Entry::Vacant(slot) = open_caches.entry(pack_idx)
                {
                    if let Some(vc) = verified_cache.as_ref() {
                        if let Ok(Some(f)) = vc.open_pack_ro(&index.packs[pack_idx].name) {
                            slot.insert(f);
                        }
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
    validate_bundle_symlink_graph(&found_symlinks)?;
    // Verify real on-volume symlink resolution stays strictly inside `<bundle>/Contents/`.
    let canon_bundle = fs::canonicalize(bundle_dir)?;
    let canon_contents = canon_bundle.join("Contents");
    for link in &found_symlinks {
        let link_full = bundle_dir.join(&link.path);
        match fs::canonicalize(&link_full) {
            Ok(resolved) => {
                if !resolved.starts_with(&canon_contents) {
                    return Err(invalid(format!(
                        "Built app bundle symlink resolves outside Contents/: {}",
                        link.path
                    )));
                }
            }
            Err(err) if err.kind() == io::ErrorKind::NotFound => {
                // Dangling internal symlink (graph validation already verified lexical + chained
                // resolution stays inside Contents/); still confirm parent sits inside Contents/.
                let parent = link_full
                    .parent()
                    .ok_or_else(|| invalid("Symlink has no parent"))?;
                if !fs::canonicalize(parent)?.starts_with(&canon_contents) {
                    return Err(invalid(format!(
                        "Built app bundle symlink parent lies outside Contents/: {}",
                        link.path
                    )));
                }
            }
            Err(err) => {
                return Err(invalid(format!(
                    "Built app bundle symlink {} failed on-volume resolution: {err}",
                    link.path
                )));
            }
        }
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
    policy: &FetchPolicy,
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
    let budget = engine_chunks::FetchBudget::new(policy);

    engine_chunks::fetch_ranges_into_cache_for_with_budget(
        &index.packs,
        &index.chunks,
        pack_urls,
        &ranges,
        cache_dir,
        policy,
        budget.clone(),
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
            engine_chunks::fetch_ranges_into_cache_for_with_budget(
                &index.packs,
                &index.chunks,
                pack_urls,
                &extra_ranges,
                cache_dir,
                policy,
                budget,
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

    let expected_sizes: HashMap<&str, u64> = list
        .files
        .iter()
        .map(|f| (f.path.as_str(), f.size))
        .collect();
    let mut files = Vec::with_capacity(raw_paths.len());
    for full in raw_paths {
        let rel = full
            .strip_prefix(bundle_engine_dir)
            .map_err(|_| invalid("Bundle engine file escaped root"))?;
        let relative = engine_payload::canonical_relative_path(rel);
        let expected_size = expected_sizes
            .get(relative.as_str())
            .copied()
            .ok_or_else(|| {
                invalid(format!(
                    "Unexpected engine file inside built bundle: {relative}"
                ))
            })?;
        let dest = prepare_new_file_path(staging_engine_dir, &relative, &mut created_dirs)?;
        clone_or_copy_into_new(&full, &dest, expected_size)?;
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

#[derive(Clone, Copy, Debug, Deserialize, Serialize, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
struct BundleFileId {
    dev: u64,
    ino: u64,
}

#[cfg(unix)]
fn bundle_file_id(path: &Path) -> AppResult<BundleFileId> {
    use std::os::unix::fs::MetadataExt;
    let meta = fs::symlink_metadata(path)?;
    if !meta.file_type().is_dir() || is_reparse_or_symlink(path) {
        return Err(invalid("Bundle path is not a plain directory"));
    }
    Ok(BundleFileId {
        dev: meta.dev(),
        ino: meta.ino(),
    })
}

#[cfg(not(unix))]
fn bundle_file_id(_path: &Path) -> AppResult<BundleFileId> {
    Err(invalid(
        "Bundle identity tracking is supported only on Unix",
    ))
}

#[derive(Clone, Debug, Deserialize, Serialize, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
struct MacosSwapJournal {
    current: PathBuf,
    staged: PathBuf,
    expected_version: String,
    executable_relpath: String,
    old_bundle_id: BundleFileId,
    new_bundle_id: Option<BundleFileId>,
    phase: MacosSwapPhase,
}

/// Outcome of a committed macOS `.app` bundle swap. Both variants mean the new `.app` bundle is
/// installed and committed; callers MUST NOT roll back the engine after either variant.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum MacosSwapOutcome {
    /// New bundle committed and backup + journal removed cleanly.
    Committed,
    /// New bundle committed (`Cleaning` reached disk), but trailing cleanup/sync was interrupted
    /// and will finish automatically on the next startup.
    CommittedNeedsCleanup,
}

/// Failure outcome of a macOS `.app` bundle swap distinguishing guaranteed rollback from an
/// unrecovered swap that requires startup recovery (so engine rollback stays aligned).
#[derive(Debug)]
pub enum MacosSwapError {
    /// Guaranteed: original `.app` bundle is in place and the swap journal has been cleared.
    RolledBack(AppError),
    /// The exchange occurred and rollback could not complete; swap journal remains on disk and
    /// startup recovery must reconcile both app and engine before resuming.
    RecoveryRequired(AppError),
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
        clone_or_copy_into_new(&src, &dest, entry.size)?;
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

/// Verify macOS code signature (`codesign --verify --deep --strict`), an explicit non-empty
/// `TeamIdentifier`, and Gatekeeper assessment (`spctl --assess --type execute`).
#[cfg(target_os = "macos")]
pub fn verify_macos_bundle_codesign_with_team(
    staged_bundle: &Path,
    expected_team: &str,
) -> AppResult<()> {
    use std::process::{Command, Stdio};
    let expected_team = expected_team.trim();
    if expected_team.is_empty() || expected_team == "not set" {
        return Err(invalid(
            "Expected macOS TeamIdentifier must be non-empty for signed verification",
        ));
    }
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
            "App bundle failed macOS code signature verification: {}",
            detail.trim()
        )));
    }
    let staged_team = read_codesign_team_id(staged_bundle)?;
    if staged_team.as_deref() != Some(expected_team) {
        return Err(invalid(
            "App bundle TeamIdentifier does not match the expected release signer",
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
            "App bundle failed macOS Gatekeeper assessment: {}",
            detail.trim()
        )));
    }
    Ok(())
}

#[cfg(not(target_os = "macos"))]
pub fn verify_macos_bundle_codesign_with_team(
    _staged_bundle: &Path,
    _expected_team: &str,
) -> AppResult<()> {
    Err(invalid("macOS codesign verification runs only on macOS"))
}

/// Verify macOS code signature (`codesign --verify --deep --strict`), matching `TeamIdentifier`
/// against the running bundle (for Developer ID signed builds), and Gatekeeper assessment
/// (`spctl --assess --type execute`) before swapping.
#[cfg(target_os = "macos")]
pub fn verify_macos_bundle_codesign(current_bundle: &Path, staged_bundle: &Path) -> AppResult<()> {
    use std::process::{Command, Stdio};
    let current_team = read_codesign_team_id(current_bundle)?;
    if let Some(expected_team) = current_team {
        return verify_macos_bundle_codesign_with_team(staged_bundle, &expected_team);
    }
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
    Ok(())
}

/// Strict authentication used by startup rollback recovery: BOTH the running bundle and the
/// candidate previous bundle must carry a valid non-empty matching `TeamIdentifier` and pass
/// `codesign --verify --deep --strict` + Gatekeeper before any bundle exchange occurs.
#[cfg(target_os = "macos")]
fn verify_macos_bundle_codesign_strict(
    running_bundle: &Path,
    candidate_bundle: &Path,
) -> AppResult<()> {
    let running_team = read_codesign_team_id(running_bundle)?.ok_or_else(|| {
        invalid(
            "Running app bundle has no Developer ID TeamIdentifier; refusing automated rollback",
        )
    })?;
    verify_macos_bundle_codesign_with_team(running_bundle, &running_team)?;
    verify_macos_bundle_codesign_with_team(candidate_bundle, &running_team)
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
/// durable swap journal with filesystem `(dev, ino)` identities, pre-swap and post-swap
/// verification, atomic `renamex_np(RENAME_SWAP)`, and immediate rollback on any post-swap
/// failure.
pub fn swap_macos_app_bundle(
    current_bundle: &Path,
    built_bundle: &Path,
    index: &AppBundleChunkIndex,
    journal: &Path,
) -> Result<MacosSwapOutcome, MacosSwapError> {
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
) -> Result<MacosSwapOutcome, MacosSwapError> {
    let rb = MacosSwapError::RolledBack;
    if is_reparse_or_symlink(current_bundle)
        || !fs::symlink_metadata(current_bundle)
            .map_err(|e| rb(e.into()))?
            .file_type()
            .is_dir()
    {
        return Err(rb(invalid(
            "Installed .app bundle is a link or not a directory",
        )));
    }
    if is_app_translocation_path(current_bundle) {
        return Err(rb(invalid("Refused to swap an App Translocation bundle")));
    }
    let parent = current_bundle
        .parent()
        .ok_or_else(|| rb(invalid("Installed .app bundle has no parent directory")))?;
    let name = current_bundle
        .file_name()
        .and_then(|n| n.to_str())
        .ok_or_else(|| rb(invalid("Installed .app bundle has no valid filename")))?;
    if !safe_file_name(name) || !name.ends_with(".app") {
        return Err(rb(invalid("Installed .app bundle has an invalid name")));
    }
    if !can_write_bundle_parent(parent) {
        return Err(rb(invalid(
            "App bundle parent folder is not writable without administrator rights",
        )));
    }
    let journal_parent = journal
        .parent()
        .ok_or_else(|| rb(invalid("macOS swap journal has no parent directory")))?;

    let _journal_lock = update_storage::lock_folder(journal_parent).map_err(rb)?;
    let _app_lock = if journal_parent.canonicalize().map_err(|e| rb(e.into()))?
        != parent.canonicalize().map_err(|e| rb(e.into()))?
    {
        Some(update_storage::lock_folder(parent).map_err(rb)?)
    } else {
        None
    };

    if fs::symlink_metadata(journal).is_ok() {
        return Err(rb(invalid(
            "An interrupted macOS bundle update requires recovery first",
        )));
    }

    // Re-verify the downloaded build before staging onto the target volume.
    verify_built_app_bundle(built_bundle, index).map_err(rb)?;
    let bundle_bytes: u64 = index.files.iter().map(|f| f.size).sum();
    let required = bundle_bytes
        .checked_add(SPACE_MARGIN_BYTES)
        .ok_or_else(|| rb(invalid("Target volume space calculation overflow")))?;
    if engine_payload::free_space(parent).map_err(|e| rb(e.into()))? < required {
        return Err(rb(invalid(
            "Not enough free disk space on the application volume to swap the update",
        )));
    }

    let old_bundle_id = bundle_file_id(current_bundle).map_err(rb)?;
    let id = uuid::Uuid::new_v4();
    let mut record = MacosSwapJournal {
        current: current_bundle.to_path_buf(),
        // Keep the `.app` suffix so codesign and Gatekeeper (`spctl`) inspect the staged
        // sibling as a full application bundle before swapping.
        staged: parent.join(format!(".{name}.new-{id}.app")),
        expected_version: index.version.clone(),
        executable_relpath: index.executable_relpath.clone(),
        old_bundle_id,
        new_bundle_id: None,
        phase: MacosSwapPhase::Preparing,
    };

    // Under the lock, prevent a surviving old process from downgrading a newer installed copy.
    let current_exe = current_bundle.join(&index.executable_relpath);
    check_newer(&current_exe, &index.version).map_err(rb)?;

    let mut swapped = false;
    let swap_result = (|| -> AppResult<()> {
        write_macos_swap_journal(journal, &record)?;
        update_storage::fault("macos-stage")?;
        stage_bundle_beside_target(built_bundle, &record.staged, index)?;
        record.new_bundle_id = Some(bundle_file_id(&record.staged)?);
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

    let rollback_after_swap = |error: AppError| -> MacosSwapError {
        if let Err(rb_err) = atomic_swap_bundles(&record.staged, current_bundle)
            .and_then(|()| update_storage::sync_dir(parent))
        {
            eprintln!("LocalSR: macOS bundle rollback failed ({rb_err}); leaving journal for startup recovery");
            return MacosSwapError::RecoveryRequired(error);
        }
        let _ = remove_staged_bundle_safely(&record.staged, current_bundle);
        let _ = fs::remove_file(journal);
        let _ = update_storage::sync_dir(journal_parent);
        MacosSwapError::RolledBack(error)
    };

    if let Err(error) = swap_result {
        if swapped {
            return Err(rollback_after_swap(error));
        }
        let _ = remove_staged_bundle_safely(&record.staged, current_bundle);
        let _ = fs::remove_file(journal);
        let _ = update_storage::sync_dir(journal_parent);
        return Err(MacosSwapError::RolledBack(error));
    }

    // Commit point: mark journal Cleaning durably (atomic rename + parent directory fsync).
    // If writing or syncing Cleaning fails for ANY reason (including `atomic-sync` after rename),
    // commit durability is NOT established — leave the transaction pending as `RecoveryRequired`
    // so downloads and engine recovery stay intact until the next startup reconciles durably.
    record.phase = MacosSwapPhase::Cleaning;
    if let Err(error) = write_macos_swap_journal(journal, &record) {
        return Err(MacosSwapError::RecoveryRequired(error));
    }
    touch_bundle(current_bundle);

    if update_storage::fault("macos-cleanup-old").is_err()
        || remove_staged_bundle_safely(&record.staged, current_bundle).is_err()
        || update_storage::fault("macos-cleanup-journal").is_err()
        || fs::remove_file(journal).is_err()
        || update_storage::sync_dir(journal_parent).is_err()
    {
        return Ok(MacosSwapOutcome::CommittedNeedsCleanup);
    }
    Ok(MacosSwapOutcome::Committed)
}

/// Outcome of macOS startup swap recovery. Separates the rollback decision from trailing
/// cleanup so normal startup NEVER continues or confirms an engine after a rollback or
/// unresolved recovery state.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum MacosSwapRecovery {
    /// No interrupted macOS bundle swap needed rollback (or pre-swap leftovers were cleaned).
    None,
    /// A previously committed `Cleaning` swap finished removing its backup and journal.
    CleanedCommitted,
    /// An unaccepted swap was rolled back to the authenticated previous `.app` bundle cleanly;
    /// the current process must exit without launching any executable or confirming engines.
    RolledBack,
    /// The authenticated previous `.app` bundle was swapped back in place, but trailing cleanup
    /// or sync failed; the current process must still exit without confirming engines.
    RolledBackNeedsCleanup,
}

/// Recover an interrupted macOS `.app` bundle swap at startup before anything else runs.
/// Bound strictly to `running_bundle`, verifies any rollback candidate independently with
/// `codesign --verify --deep --strict` + matching non-empty `TeamIdentifier` + Gatekeeper,
/// NEVER executes any executable, and no-ops on non-macOS platforms.
#[cfg(target_os = "macos")]
pub fn recover_interrupted_macos_swap(
    journal: &Path,
    running_bundle: &Path,
) -> AppResult<MacosSwapRecovery> {
    recover_interrupted_macos_swap_with(
        journal,
        running_bundle,
        verify_macos_bundle_codesign_strict,
    )
}

/// Returns `true` ONLY when `path` is confirmed absent (`ErrorKind::NotFound`).
/// Any other metadata error (permission denied, I/O error, non-directory parent, etc.)
/// is treated as unresolved so startup and engine recovery fail closed.
pub(crate) fn is_macos_swap_journal_absent(path: &Path) -> bool {
    matches!(fs::symlink_metadata(path), Err(err) if err.kind() == io::ErrorKind::NotFound)
}

/// Whether startup must stop after `recovered`: the outcome of recovering an interrupted macOS
/// bundle swap, or the error that kept recovery from running (no running `.app` bundle).
#[cfg(target_os = "macos")]
pub(crate) fn macos_swap_recovery_stops_start(
    journal: &Path,
    recovered: AppResult<MacosSwapRecovery>,
) -> bool {
    let failed_note = journal.with_file_name(MACOS_SWAP_RECOVERY_FAILED);
    match recovered {
        Ok(MacosSwapRecovery::None | MacosSwapRecovery::CleanedCommitted) => {
            let _ = fs::remove_file(failed_note);
            false
        }
        Ok(MacosSwapRecovery::RolledBack | MacosSwapRecovery::RolledBackNeedsCleanup) => {
            let _ = fs::remove_file(failed_note);
            // Never automatically execute any journal-selected path; exit this
            // unaccepted process cleanly so normal startup does not confirm the
            // wrong engine and the user reopens the restored app bundle.
            eprintln!(
                "LocalSR restored the previous version after an interrupted update; reopen LocalSR."
            );
            true
        }
        Err(error) => {
            if is_macos_swap_journal_absent(journal) {
                let _ = fs::remove_file(failed_note);
                return false;
            }
            eprintln!("LocalSR: could not recover an interrupted macOS bundle update: {error}");
            // Stop normal startup unless the macOS swap journal is confirmed NotFound so
            // engine recovery cannot confirm the wrong version: once, as a passing problem may
            // clear by the next start, but not at every start.
            !give_up_after_second_failure(journal, &failed_note)
        }
    }
}

/// After recovering `journal` failed at this start: note that, or, when it failed at the
/// previous start too, give the journal up and return true so this start goes on. The bundle
/// at the app's path then stays as it is: no later rollback can swap it out from under an
/// engine that startup reconciled with the running version, which happens only now that the
/// journal is gone.
#[cfg(target_os = "macos")]
fn give_up_after_second_failure(journal: &Path, failed_note: &Path) -> bool {
    use std::os::unix::fs::MetadataExt;
    let Some(folder) = journal.parent() else {
        return false;
    };
    // Another LocalSR holds the lock while it recovers the journal: that is not a failure.
    let Ok(_lock) = update_storage::lock_folder(folder) else {
        return false;
    };
    let meta = match fs::symlink_metadata(journal) {
        Ok(meta) => meta,
        Err(err) => return err.kind() == io::ErrorKind::NotFound,
    };
    // The journal file, not its contents: an update writes a new file, which counts anew.
    let this_journal = format!(
        "{}:{}:{}:{}.{}",
        meta.dev(),
        meta.ino(),
        meta.len(),
        meta.mtime(),
        meta.mtime_nsec()
    );
    if fs::read_to_string(failed_note).ok().as_deref() != Some(this_journal.as_str()) {
        if let Err(error) = update_storage::write_atomic(failed_note, this_journal.as_bytes()) {
            eprintln!("LocalSR: could not note the failed update recovery: {error}");
        }
        return false;
    }
    match fs::remove_file(journal) {
        Ok(()) => {}
        Err(err) if err.kind() == io::ErrorKind::NotFound => {}
        Err(error) => {
            eprintln!("LocalSR: could not give up the interrupted update: {error}");
            return false;
        }
    }
    let _ = update_storage::sync_dir(folder);
    let _ = fs::remove_file(failed_note);
    eprintln!(
        "LocalSR: an interrupted macOS update could not be recovered at two starts in a row; it is given up and the installed app starts as it is"
    );
    true
}

#[cfg(target_os = "macos")]
fn open_dir_nofollow(path: &Path) -> io::Result<std::os::fd::OwnedFd> {
    use std::ffi::CString;
    use std::os::fd::FromRawFd;
    use std::os::unix::ffi::OsStrExt;
    let c_path = CString::new(path.as_os_str().as_bytes())
        .map_err(|_| io::Error::new(io::ErrorKind::InvalidInput, "Path contains NUL"))?;
    let fd = unsafe {
        libc::open(
            c_path.as_ptr(),
            libc::O_RDONLY | libc::O_DIRECTORY | libc::O_NOFOLLOW | libc::O_CLOEXEC,
        )
    };
    if fd < 0 {
        return Err(io::Error::last_os_error());
    }
    Ok(unsafe { std::os::fd::OwnedFd::from_raw_fd(fd) })
}

#[cfg(target_os = "macos")]
fn open_dir_at_nofollow(
    parent_fd: std::os::fd::RawFd,
    name: &std::ffi::CStr,
) -> io::Result<std::os::fd::OwnedFd> {
    use std::os::fd::FromRawFd;
    let fd = unsafe {
        libc::openat(
            parent_fd,
            name.as_ptr(),
            libc::O_RDONLY | libc::O_DIRECTORY | libc::O_NOFOLLOW | libc::O_CLOEXEC,
        )
    };
    if fd < 0 {
        return Err(io::Error::last_os_error());
    }
    Ok(unsafe { std::os::fd::OwnedFd::from_raw_fd(fd) })
}

#[cfg(target_os = "macos")]
fn fd_bundle_id(fd: std::os::fd::RawFd) -> io::Result<BundleFileId> {
    let mut stat = std::mem::MaybeUninit::<libc::stat>::zeroed();
    if unsafe { libc::fstat(fd, stat.as_mut_ptr()) } != 0 {
        return Err(io::Error::last_os_error());
    }
    let stat = unsafe { stat.assume_init() };
    if (stat.st_mode & libc::S_IFMT) != libc::S_IFDIR {
        return Err(io::Error::new(
            io::ErrorKind::InvalidData,
            "Bundle descriptor is not a directory",
        ));
    }
    Ok(BundleFileId {
        dev: stat.st_dev as u64,
        ino: stat.st_ino,
    })
}

#[cfg(target_os = "macos")]
fn fstatat_bundle_id(
    parent_fd: std::os::fd::RawFd,
    name: &std::ffi::CStr,
) -> io::Result<BundleFileId> {
    let mut stat = std::mem::MaybeUninit::<libc::stat>::zeroed();
    if unsafe {
        libc::fstatat(
            parent_fd,
            name.as_ptr(),
            stat.as_mut_ptr(),
            libc::AT_SYMLINK_NOFOLLOW,
        )
    } != 0
    {
        return Err(io::Error::last_os_error());
    }
    let stat = unsafe { stat.assume_init() };
    if (stat.st_mode & libc::S_IFMT) != libc::S_IFDIR {
        return Err(io::Error::new(
            io::ErrorKind::InvalidData,
            "Bundle entry is not a directory",
        ));
    }
    Ok(BundleFileId {
        dev: stat.st_dev as u64,
        ino: stat.st_ino,
    })
}

#[cfg(target_os = "macos")]
fn atomic_swap_bundles_at(
    parent_fd: std::os::fd::RawFd,
    a_name: &std::ffi::CStr,
    b_name: &std::ffi::CStr,
) -> AppResult<()> {
    let rc = unsafe {
        libc::renameatx_np(
            parent_fd,
            a_name.as_ptr(),
            parent_fd,
            b_name.as_ptr(),
            libc::RENAME_SWAP,
        )
    };
    if rc != 0 {
        return Err(io::Error::last_os_error().into());
    }
    Ok(())
}

#[cfg(target_os = "macos")]
pub(crate) fn recover_interrupted_macos_swap_with(
    journal: &Path,
    running_bundle: &Path,
    verify_rollback_bundle: impl Fn(&Path, &Path) -> AppResult<()>,
) -> AppResult<MacosSwapRecovery> {
    use std::ffi::CString;
    use std::os::fd::AsRawFd;
    use std::os::unix::ffi::OsStrExt;

    let journal_parent = journal
        .parent()
        .ok_or_else(|| invalid("macOS swap journal has no parent directory"))?;
    match fs::metadata(journal_parent) {
        Ok(meta) if meta.is_dir() => {}
        Ok(_) => {
            return Err(invalid(
                "macOS swap journal parent exists and is not a directory",
            ));
        }
        Err(err) if err.kind() == io::ErrorKind::NotFound => {
            return Ok(MacosSwapRecovery::None);
        }
        Err(err) => return Err(err.into()),
    }
    let _journal_lock = update_storage::lock_folder(journal_parent)?;
    update_storage::remove_stale_temporaries(journal);
    match fs::symlink_metadata(journal) {
        Ok(meta) => {
            if !meta.file_type().is_file() {
                return Err(invalid("macOS swap journal is not a regular file"));
            }
        }
        Err(err) if err.kind() == io::ErrorKind::NotFound => {
            return Ok(MacosSwapRecovery::None);
        }
        Err(err) => return Err(err.into()),
    }
    let bytes = match fs::read(journal) {
        Ok(bytes) => bytes,
        Err(err) if err.kind() == io::ErrorKind::NotFound => {
            return Ok(MacosSwapRecovery::None);
        }
        Err(err) => return Err(err.into()),
    };
    let record: MacosSwapJournal = serde_json::from_slice(&bytes)
        .map_err(|e| invalid(format!("Corrupt macOS swap journal: {e}")))?;

    // The user moved, renamed or deleted the bundle this journal names: nothing at its path can
    // be rolled back or cleaned up, and the running copy is another one. Forget the journal so
    // that copy starts; the bundle the journal left beside the old path stays there.
    if matches!(fs::symlink_metadata(&record.current), Err(err) if err.kind() == io::ErrorKind::NotFound)
    {
        eprintln!(
            "LocalSR: the app of an interrupted update is no longer at {}; the update is given up",
            record.current.display()
        );
        fs::remove_file(journal)?;
        update_storage::sync_dir(journal_parent)?;
        return Ok(MacosSwapRecovery::None);
    }

    let cur_name_ok = record
        .current
        .file_name()
        .and_then(|n| n.to_str())
        .is_some_and(|n| safe_file_name(n) && n.ends_with(".app"));
    if !cur_name_ok
        || is_reparse_or_symlink(&record.current)
        || is_reparse_or_symlink(running_bundle)
        || !is_our_staged_bundle(&record.staged, running_bundle)
        || !is_safe_bundle_relpath(&record.executable_relpath)
    {
        return Err(invalid(
            "macOS swap journal contains an invalid bundle path",
        ));
    }

    // Bind strictly to the actual running bundle (canonical parent + exact bundle name).
    let canon_running = fs::canonicalize(running_bundle)?;
    let canon_record = fs::canonicalize(&record.current)?;
    if canon_running != canon_record {
        return Err(invalid(
            "macOS swap journal does not match the running application bundle",
        ));
    }

    let parent = running_bundle
        .parent()
        .ok_or_else(|| invalid("Running .app bundle has no parent directory"))?;
    let _app_lock = if journal_parent.canonicalize()? != parent.canonicalize()? {
        Some(update_storage::lock_folder(parent)?)
    } else {
        None
    };

    // Re-read journal under both locks in case a rival start already completed recovery.
    let bytes = match fs::read(journal) {
        Ok(bytes) => bytes,
        Err(err) if err.kind() == io::ErrorKind::NotFound => {
            return Ok(MacosSwapRecovery::None);
        }
        Err(err) => return Err(err.into()),
    };
    let record: MacosSwapJournal = serde_json::from_slice(&bytes)
        .map_err(|e| invalid(format!("Corrupt macOS swap journal: {e}")))?;
    if fs::canonicalize(&record.current)? != canon_running
        || !is_our_staged_bundle(&record.staged, running_bundle)
    {
        return Err(invalid(
            "macOS swap journal changed unexpectedly under lock",
        ));
    }

    #[derive(Clone, Copy, PartialEq, Eq)]
    enum BundleIdProbe {
        Present(BundleFileId),
        Absent,
    }

    fn probe_bundle_file_id(path: &Path) -> AppResult<BundleIdProbe> {
        match fs::symlink_metadata(path) {
            Ok(meta) => {
                if !meta.file_type().is_dir() {
                    return Err(invalid("Bundle path is a symlink or not a directory"));
                }
                Ok(BundleIdProbe::Present(bundle_file_id(path)?))
            }
            Err(err) if err.kind() == io::ErrorKind::NotFound => Ok(BundleIdProbe::Absent),
            Err(err) => Err(err.into()),
        }
    }

    let cur_id = probe_bundle_file_id(&record.current)?;
    let staged_id = probe_bundle_file_id(&record.staged)?;

    match record.phase {
        MacosSwapPhase::Preparing => {
            if cur_id == BundleIdProbe::Present(record.old_bundle_id)
                && matches!(staged_id, BundleIdProbe::Present(id) if record.new_bundle_id.is_none() || Some(id) == record.new_bundle_id)
            {
                remove_staged_bundle_safely(&record.staged, running_bundle)?;
            }
            fs::remove_file(journal)?;
            update_storage::sync_dir(journal_parent)?;
            Ok(MacosSwapRecovery::None)
        }
        MacosSwapPhase::Cleaning => {
            // Establish durability of the swapped bundle parent directory AND the Cleaning
            // journal file + journal parent directory BEFORE deleting the rollback backup.
            // Without this, a Cleaning record whose rename was visible without its parent
            // fsync could cause startup to delete the backup before Cleaning is durable.
            update_storage::fault("macos-recovery-cleaning-sync")?;
            update_storage::sync_dir(parent)?;
            update_storage::sync_file(journal)?;
            update_storage::sync_dir(journal_parent)?;
            update_storage::fault("macos-recovery-cleaning-remove-backup")?;
            if matches!(cur_id, BundleIdProbe::Present(id) if Some(id) == record.new_bundle_id)
                && staged_id == BundleIdProbe::Present(record.old_bundle_id)
            {
                // The update is committed. An old bundle this user cannot delete (files of
                // another account, a locked folder) stays where it is: retrying at every start
                // would stop LocalSR from starting at all.
                if let Err(error) = remove_staged_bundle_safely(&record.staged, running_bundle) {
                    eprintln!(
                        "LocalSR: could not delete the previous version at {} after the update; it stays there: {error}",
                        record.staged.display()
                    );
                }
            }
            fs::remove_file(journal)?;
            update_storage::sync_dir(journal_parent)?;
            Ok(MacosSwapRecovery::CleanedCommitted)
        }
        MacosSwapPhase::Swapping => {
            let Some(new_id) = record.new_bundle_id else {
                return Err(invalid(
                    "macOS swap journal in swapping phase is missing staged bundle identity",
                ));
            };
            if cur_id == BundleIdProbe::Present(new_id)
                && staged_id == BundleIdProbe::Present(record.old_bundle_id)
            {
                let canon_parent = canon_running
                    .parent()
                    .ok_or_else(|| invalid("Canonical running bundle has no parent directory"))?;
                let cur_name = record
                    .current
                    .file_name()
                    .ok_or_else(|| invalid("Current bundle path has no filename"))?;
                let staged_name = record
                    .staged
                    .file_name()
                    .ok_or_else(|| invalid("Staged bundle path has no filename"))?;
                let c_cur = CString::new(cur_name.as_bytes())
                    .map_err(|_| invalid("Current bundle filename contains NUL"))?;
                let c_staged = CString::new(staged_name.as_bytes())
                    .map_err(|_| invalid("Staged bundle filename contains NUL"))?;

                // Pin parent, current, and staged directory handles across signature verification
                // and `renameatx_np` so the kernel cannot recycle either bundle's inode while
                // we verify identity before and after the exchange.
                let parent_fd = open_dir_nofollow(canon_parent)?;
                let cur_fd = open_dir_at_nofollow(parent_fd.as_raw_fd(), &c_cur)?;
                let staged_fd = open_dir_at_nofollow(parent_fd.as_raw_fd(), &c_staged)?;
                if fd_bundle_id(cur_fd.as_raw_fd())? != new_id
                    || fd_bundle_id(staged_fd.as_raw_fd())? != record.old_bundle_id
                {
                    return Err(invalid(
                        "macOS swap bundle identities changed while pinning handles",
                    ));
                }

                // Independently authenticate the candidate previous bundle BEFORE exchanging it
                // onto `running_bundle` — never trust unsigned journal identities alone.
                verify_rollback_bundle(&record.current, &record.staged)?;

                // Re-confirm the pinned directory objects are still at their exact directory
                // entries immediately before `renameatx_np`.
                if fstatat_bundle_id(parent_fd.as_raw_fd(), &c_cur)? != new_id
                    || fstatat_bundle_id(parent_fd.as_raw_fd(), &c_staged)? != record.old_bundle_id
                {
                    return Err(invalid(
                        "macOS rollback candidate changed before bundle exchange",
                    ));
                }

                atomic_swap_bundles_at(parent_fd.as_raw_fd(), &c_staged, &c_cur)?;

                // While `cur_fd` and `staged_fd` are STILL open (preventing inode reuse), prove
                // that the exact authenticated `old_bundle_id` directory landed at `current`,
                // re-verify the now-live bundle's signature against the displaced `new_id` bundle,
                // AND confirm the pinned identities did NOT change during pathname-based signing
                // verification before allowing cleanup.
                let post_ids_before_verify = fstatat_bundle_id(parent_fd.as_raw_fd(), &c_cur)
                    .is_ok_and(|id| id == record.old_bundle_id)
                    && fstatat_bundle_id(parent_fd.as_raw_fd(), &c_staged)
                        .is_ok_and(|id| id == new_id);
                let post_verify_res = if post_ids_before_verify {
                    verify_rollback_bundle(&record.staged, &record.current)
                } else {
                    Err(invalid(
                        "macOS rollback bundle identity mismatch immediately after exchange",
                    ))
                };
                let post_ids_after_verify = fstatat_bundle_id(parent_fd.as_raw_fd(), &c_cur)
                    .is_ok_and(|id| id == record.old_bundle_id)
                    && fstatat_bundle_id(parent_fd.as_raw_fd(), &c_staged)
                        .is_ok_and(|id| id == new_id);
                if post_verify_res.is_err() || !post_ids_after_verify {
                    let mut detail = match post_verify_res {
                        Err(err) => err.to_string(),
                        Ok(()) => {
                            "macOS rollback bundle identity changed during post-exchange verification"
                                .into()
                        }
                    };
                    let cur_now = fstatat_bundle_id(parent_fd.as_raw_fd(), &c_cur).ok();
                    let staged_now = fstatat_bundle_id(parent_fd.as_raw_fd(), &c_staged).ok();
                    if cur_now == Some(record.old_bundle_id) && staged_now == Some(new_id) {
                        if let Err(revert_err) =
                            atomic_swap_bundles_at(parent_fd.as_raw_fd(), &c_staged, &c_cur)
                                .and_then(|()| update_storage::sync_dir(parent))
                        {
                            detail.push_str(&format!(
                                "; reverse exchange or sync failed: {revert_err}"
                            ));
                        }
                    } else {
                        detail.push_str(
                            "; skipped reverse exchange because bundle identities changed unexpectedly",
                        );
                    }
                    return Err(invalid(format!(
                        "macOS rollback bundle failed post-exchange check: {detail}"
                    )));
                }
                drop(cur_fd);
                drop(staged_fd);
                drop(parent_fd);

                // Rollback decision is now live on disk: separate trailing cleanup from the
                // rollback outcome so a cleanup error never allows normal startup to continue.
                touch_bundle(&record.current);
                let cleanup_ok = update_storage::sync_dir(parent).is_ok()
                    && remove_staged_bundle_safely(&record.staged, running_bundle).is_ok()
                    && fs::remove_file(journal).is_ok()
                    && update_storage::sync_dir(journal_parent).is_ok();
                if cleanup_ok {
                    Ok(MacosSwapRecovery::RolledBack)
                } else {
                    Ok(MacosSwapRecovery::RolledBackNeedsCleanup)
                }
            } else if cur_id == BundleIdProbe::Present(record.old_bundle_id)
                && staged_id == BundleIdProbe::Present(new_id)
            {
                // Crash occurred before renamex_np ran: current is still the working old bundle.
                remove_staged_bundle_safely(&record.staged, running_bundle)?;
                fs::remove_file(journal)?;
                update_storage::sync_dir(journal_parent)?;
                Ok(MacosSwapRecovery::None)
            } else if cur_id == BundleIdProbe::Present(record.old_bundle_id)
                && staged_id == BundleIdProbe::Absent
            {
                // Confirmed swap never ran and staged copy is genuinely absent: safe to clear.
                fs::remove_file(journal)?;
                update_storage::sync_dir(journal_parent)?;
                Ok(MacosSwapRecovery::None)
            } else if matches!(cur_id, BundleIdProbe::Present(id) if id != new_id && id != record.old_bundle_id)
            {
                // The user replaced the app with another copy (a fresh download, say), and that
                // copy is the one running: a rollback would put the old bundle over it. Forget
                // the journal; the bundle it left beside the app is ours and no longer needed.
                if matches!(staged_id, BundleIdProbe::Present(id) if id == new_id || id == record.old_bundle_id)
                {
                    if let Err(error) = remove_staged_bundle_safely(&record.staged, running_bundle)
                    {
                        eprintln!(
                            "LocalSR: could not delete {} after the app was replaced: {error}",
                            record.staged.display()
                        );
                    }
                }
                fs::remove_file(journal)?;
                update_storage::sync_dir(journal_parent)?;
                Ok(MacosSwapRecovery::None)
            } else {
                Err(invalid(
                    "macOS swap journal bundle identities do not match directories on disk",
                ))
            }
        }
    }
}

#[cfg(not(target_os = "macos"))]
pub fn recover_interrupted_macos_swap(
    _journal: &Path,
    _running_bundle: &Path,
) -> AppResult<MacosSwapRecovery> {
    Ok(MacosSwapRecovery::None)
}

#[cfg(test)]
mod tests;
