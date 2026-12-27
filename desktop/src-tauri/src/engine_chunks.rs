//! Content-defined chunk store for engine packages (step 1 of docs/design/delta-updates.md).
//!
//! Each engine release publishes a signed, zstd-compressed chunk index (`<p>.engine-chunks.json.zst`)
//! bound by SHA-256 to the signed file list (`<p>.engine-files.json`), plus one or more pack files
//! (`<p>.engine-chunks.pack-0001`, …) holding zstd-compressed FastCDC chunks back to back.
//!
//! Trust stays unchanged: chunk digests only decide early which bytes to accept into the cache;
//! every written file is synced and hashed where it lies and must equal the signed `EngineFileList`
//! before anything in the build or staging folder is executed. Any pre-install failure falls back
//! cleanly to the full engine parts download.

use std::{
    collections::{BTreeMap, HashMap, HashSet, VecDeque},
    fs::{self, File, OpenOptions},
    io::{self, BufWriter, Cursor, Read, Seek, SeekFrom, Write},
    path::{Component, Path, PathBuf},
    sync::{
        atomic::{AtomicBool, Ordering},
        mpsc, Arc, Condvar, Mutex as StdMutex,
    },
    thread,
    time::{Duration, Instant},
};

use fastcdc::v2020::StreamCDC;
use futures_util::StreamExt;
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use tokio::sync::{Mutex, Semaphore};
use unicode_normalization::UnicodeNormalization;

use crate::{
    engine_files::EngineFileList,
    engine_payload::{self, InstalledEngineFile},
    error::{AppError, AppResult},
    types::PROTOCOL_VERSION,
    update_storage,
    updates::{self, invalid, safe_file_name, safe_id},
};

pub const CHUNK_INDEX_SCHEMA_VERSION: u32 = 1;
pub const CHUNKING_ALGORITHM: &str = "fastcdc-2020";
pub const COMPRESSION_ZSTD: &str = "zstd";

pub const DEFAULT_MIN_CHUNK: usize = 16 * 1024;
pub const DEFAULT_AVG_CHUNK: usize = 64 * 1024;
pub const DEFAULT_MAX_CHUNK: usize = 256 * 1024;
pub const DEFAULT_ZSTD_LEVEL: i32 = 19;
/// Pack roll-over limit below GitHub's 2 GiB asset cap.
pub const DEFAULT_PACK_TARGET_BYTES: u64 = 1_900 * 1024 * 1024;

pub const MAX_INDEX_COMPRESSED: usize = 64 * 1024 * 1024;
pub const MAX_INDEX_DECOMPRESSED: usize = 256 * 1024 * 1024;
pub const MAX_CHUNKS: usize = 4_000_000;
pub const MAX_FILES: usize = 100_000;
pub const MAX_PACKS: usize = 64;
pub const MAX_PACK_BYTES: u64 = 2 * 1024 * 1024 * 1024;
pub const MIN_ACCEPTED_MIN_CHUNK: usize = 4 * 1024;
pub const MIN_ACCEPTED_AVG_CHUNK: usize = 16 * 1024;
pub const MAX_ACCEPTED_AVG_CHUNK: usize = 1024 * 1024;
pub const MAX_ACCEPTED_MAX_CHUNK: usize = 4 * 1024 * 1024;
pub const MAX_STORED_OVERHEAD: u64 = 1024;

pub const INITIAL_GAP_MERGE_BYTES: u64 = 16 * 1024;
pub const MAX_RANGE_REQUESTS: usize = 2_000;
pub const MAX_MERGED_RANGE_BYTES: u64 = 64 * 1024 * 1024;
pub const MAX_CONCURRENT_RANGES: usize = 4;
pub const DEFAULT_DELTA_FETCH_TIMEOUT: Duration = Duration::from_secs(180);
const REDIRECT_TTL: Duration = Duration::from_secs(45 * 60);
const MAX_REDIRECTS: usize = 10;
pub(crate) const SPACE_MARGIN_BYTES: u64 = 256 * 1024 * 1024;
pub(crate) const MODE_FILE: u32 = 0o644;
pub(crate) const MODE_EXEC: u32 = 0o755;

/// Official GitHub Releases asset CDN hosts that `github.com/.../releases/download/...` redirects to.
pub const GITHUB_RELEASE_REDIRECT_HOSTS: &[&str] = &[
    "objects.githubusercontent.com",
    "release-assets.githubusercontent.com",
    "github-releases.githubusercontent.com",
];

/// Host, redirect, request-budget, and time-budget policy for delta pack range fetches.
#[derive(Clone, Debug)]
pub struct FetchPolicy {
    pub allowed_initial_hosts: Vec<String>,
    pub allowed_redirect_hosts: Vec<String>,
    pub allow_loopback_http: bool,
    pub overall_timeout: Duration,
    pub max_range_requests: usize,
}

impl FetchPolicy {
    /// Policy for production release infrastructure (configured feed host + LocalSR + GitHub
    /// Releases + official GitHub release-asset CDN redirects), with optional loopback HTTP
    /// permitted only for debug/test feeds.
    pub fn for_release(extra_initial_hosts: &[&str], allow_loopback_http: bool) -> Self {
        let mut initial: Vec<String> = vec!["github.com".into(), "localsr.com".into()];
        for host in extra_initial_hosts {
            let lowered = host.trim().to_ascii_lowercase();
            if !lowered.is_empty()
                && !is_loopback_host(&lowered)
                && !initial.iter().any(|h| h == &lowered)
            {
                initial.push(lowered);
            }
        }
        let mut redirects = initial.clone();
        for host in GITHUB_RELEASE_REDIRECT_HOSTS {
            if !redirects.iter().any(|h| h == host) {
                redirects.push((*host).into());
            }
        }
        Self {
            allowed_initial_hosts: initial,
            allowed_redirect_hosts: redirects,
            allow_loopback_http,
            overall_timeout: DEFAULT_DELTA_FETCH_TIMEOUT,
            max_range_requests: MAX_RANGE_REQUESTS,
        }
    }

    #[cfg(test)]
    pub(crate) fn loopback_test() -> Self {
        Self {
            allowed_initial_hosts: Vec::new(),
            allowed_redirect_hosts: Vec::new(),
            allow_loopback_http: true,
            overall_timeout: Duration::from_secs(30),
            max_range_requests: MAX_RANGE_REQUESTS,
        }
    }
}

fn is_loopback_host(host: &str) -> bool {
    matches!(host, "127.0.0.1" | "::1" | "[::1]")
}

#[derive(Clone, Debug, Deserialize, Serialize, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
pub struct ChunkingParams {
    pub algorithm: String,
    pub min: usize,
    pub avg: usize,
    pub max: usize,
}

impl Default for ChunkingParams {
    fn default() -> Self {
        Self {
            algorithm: CHUNKING_ALGORITHM.to_owned(),
            min: DEFAULT_MIN_CHUNK,
            avg: DEFAULT_AVG_CHUNK,
            max: DEFAULT_MAX_CHUNK,
        }
    }
}

impl ChunkingParams {
    pub fn validate(&self) -> AppResult<()> {
        let ok = self.algorithm == CHUNKING_ALGORITHM
            && (MIN_ACCEPTED_AVG_CHUNK..=MAX_ACCEPTED_AVG_CHUNK).contains(&self.avg)
            && (MIN_ACCEPTED_MIN_CHUNK..self.avg).contains(&self.min)
            && self.max > self.avg
            && self.max <= MAX_ACCEPTED_MAX_CHUNK;
        if !ok {
            return Err(invalid("Chunk index has unsupported chunking parameters"));
        }
        Ok(())
    }
}

#[derive(Clone, Debug, Deserialize, Serialize, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
pub struct PackMeta {
    pub name: String,
    pub size: u64,
}

/// Tuple form matching `docs/design/delta-updates.md`:
/// `[data_sha256, data_size, pack_idx, offset, stored_size, stored_sha256]`.
#[derive(Clone, Debug, Deserialize, Serialize, PartialEq, Eq)]
pub struct ChunkRecord(pub String, pub u64, pub u32, pub u64, pub u64, pub String);

impl ChunkRecord {
    pub fn data_sha256(&self) -> &str {
        &self.0
    }
    pub fn data_size(&self) -> u64 {
        self.1
    }
    pub fn pack_index(&self) -> usize {
        self.2 as usize
    }
    pub fn offset(&self) -> u64 {
        self.3
    }
    pub fn stored_size(&self) -> u64 {
        self.4
    }
    pub fn stored_sha256(&self) -> &str {
        &self.5
    }
}

#[derive(Clone, Debug, Deserialize, Serialize, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
pub struct ChunkedFile {
    pub path: String,
    pub mode: u32,
    pub chunks: Vec<u32>,
}

#[derive(Clone, Debug, Deserialize, Serialize, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
pub struct ChunkIndex {
    pub schema_version: u32,
    pub engine_id: String,
    pub version: String,
    pub os: String,
    pub arch: String,
    pub backend: String,
    pub protocol_version: u32,
    pub file_list_sha256: String,
    pub chunking: ChunkingParams,
    pub compression: String,
    pub packs: Vec<PackMeta>,
    pub chunks: Vec<ChunkRecord>,
    pub files: Vec<ChunkedFile>,
}

#[derive(Clone, Debug, Deserialize, Serialize, PartialEq, Eq)]
pub struct PackUrl {
    pub name: String,
    pub url: String,
}

pub fn hex_sha256(bytes: &[u8]) -> String {
    let digest = Sha256::digest(bytes);
    digest.iter().map(|byte| format!("{byte:02x}")).collect()
}

pub fn is_valid_sha256(value: &str) -> bool {
    value.len() == 64
        && value
            .bytes()
            .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}

/// Normalize a path component for collision detection on case-insensitive / NFD filesystems
/// (APFS, NTFS): NFD-normalize and ASCII/Unicode lowercase.
pub(crate) fn filesystem_component_key(component: &str) -> String {
    component.nfd().collect::<String>().to_lowercase()
}

/// Ensure no two paths share a parent directory or file component under different case or
/// Unicode normalization spellings (e.g. `Data/a` vs `data/b` or composed vs decomposed accents).
pub(crate) fn check_no_filesystem_aliases<'a>(
    paths: impl IntoIterator<Item = &'a str>,
) -> AppResult<()> {
    // Map (canonicalized parent key, component key) -> exact spelling seen first.
    let mut dirs: HashMap<(String, String), String> = HashMap::new();
    let mut files: HashSet<String> = HashSet::new();
    for path in paths {
        let parts: Vec<&str> = path.split('/').collect();
        if parts.is_empty()
            || parts
                .iter()
                .any(|p| p.is_empty() || *p == "." || *p == "..")
        {
            return Err(invalid(format!("Unsafe path in chunk index: {path}")));
        }
        let mut parent_key = String::new();
        for component in &parts[..parts.len() - 1] {
            let key = filesystem_component_key(component);
            match dirs.get(&(parent_key.clone(), key.clone())) {
                Some(existing) if existing != component => {
                    return Err(invalid(format!(
                        "Conflicting directory spelling in engine file list: {path}"
                    )));
                }
                None => {
                    dirs.insert((parent_key.clone(), key.clone()), (*component).to_owned());
                }
                Some(_) => {}
            }
            if !parent_key.is_empty() {
                parent_key.push('/');
            }
            parent_key.push_str(&key);
        }
        let file_name_key = filesystem_component_key(parts[parts.len() - 1]);
        if dirs.contains_key(&(parent_key.clone(), file_name_key.clone())) {
            return Err(invalid(format!(
                "File path collides with directory in engine file list: {path}"
            )));
        }
        let full_key = if parent_key.is_empty() {
            file_name_key
        } else {
            format!("{parent_key}/{file_name_key}")
        };
        if !files.insert(full_key) {
            return Err(invalid(format!(
                "Duplicate or case-colliding file path in chunk index: {path}"
            )));
        }
    }
    // Also reject a file seen before a directory with the same normalized key.
    for (parent_key, dir_key) in dirs.keys() {
        let dir_full = if parent_key.is_empty() {
            dir_key.clone()
        } else {
            format!("{parent_key}/{dir_key}")
        };
        if files.contains(&dir_full) {
            return Err(invalid(format!(
                "Directory path collides with file in engine file list: {dir_full}"
            )));
        }
    }
    Ok(())
}

/// Decompress a single zstd stream strictly bounded to `max_bytes`. Fails if the decompressed
/// output would exceed `max_bytes`.
pub fn decompress_zstd_bounded(compressed: &[u8], max_bytes: usize) -> AppResult<Vec<u8>> {
    let mut decoder = zstd::stream::read::Decoder::new(Cursor::new(compressed))
        .map_err(|e| invalid(format!("Invalid zstd stream: {e}")))?;
    let mut out = Vec::new();
    let limit = (max_bytes as u64).saturating_add(1);
    decoder
        .by_ref()
        .take(limit)
        .read_to_end(&mut out)
        .map_err(|e| invalid(format!("Failed to decompress zstd data: {e}")))?;
    if out.len() > max_bytes {
        return Err(invalid("Decompressed zstd stream exceeds size limit"));
    }
    Ok(out)
}

/// Decompress a single stored chunk and require its output to equal `expected_size` exactly.
pub fn decompress_chunk_exact(
    stored: &[u8],
    expected_stored_sha256: &str,
    expected_data_size: u64,
    expected_data_sha256: &str,
) -> AppResult<Vec<u8>> {
    if hex_sha256(stored) != expected_stored_sha256 {
        return Err(invalid("Stored chunk digest mismatch"));
    }
    let target = usize::try_from(expected_data_size)
        .map_err(|_| invalid("Chunk data size overflows addressable memory"))?;
    let decoded = decompress_zstd_bounded(stored, target)?;
    if decoded.len() != target {
        return Err(invalid("Decoded chunk length does not match index"));
    }
    if hex_sha256(&decoded) != expected_data_sha256 {
        return Err(invalid("Decoded chunk digest mismatch"));
    }
    Ok(decoded)
}

/// Parse and strictly validate a zstd-compressed chunk index (already signature-, size-, and
/// SHA-256-verified by the caller) against the release's signed `EngineFileList`.
pub(crate) fn parse_and_verify_index(
    compressed_bytes: &[u8],
    list: &EngineFileList,
) -> AppResult<ChunkIndex> {
    if compressed_bytes.is_empty() || compressed_bytes.len() > MAX_INDEX_COMPRESSED {
        return Err(invalid("Chunk index compressed size out of bounds"));
    }
    let json_bytes = decompress_zstd_bounded(compressed_bytes, MAX_INDEX_DECOMPRESSED)?;
    let index: ChunkIndex = serde_json::from_slice(&json_bytes)
        .map_err(|e| invalid(format!("Chunk index JSON is invalid: {e}")))?;
    validate_index(&index, list)?;
    Ok(index)
}

/// Validate pack metadata and chunk records shared by both engine chunk indexes (step 1)
/// and macOS app bundle chunk indexes (step 2).
pub(crate) fn validate_packs_and_chunks(
    packs: &[PackMeta],
    chunks: &[ChunkRecord],
    chunking: &ChunkingParams,
) -> AppResult<()> {
    if packs.len() > MAX_PACKS || chunks.len() > MAX_CHUNKS {
        return Err(invalid("Chunk index exceeds allowed count limits"));
    }
    if chunks.is_empty() && !packs.is_empty() {
        return Err(invalid("Chunk index has packs but no chunks"));
    }
    if !chunks.is_empty() && packs.is_empty() {
        return Err(invalid("Chunk index has chunks but no packs"));
    }

    let mut pack_names = HashSet::with_capacity(packs.len());
    for pack in packs {
        if !safe_file_name(&pack.name)
            || pack.size == 0
            || pack.size >= MAX_PACK_BYTES
            || !pack_names.insert(filesystem_component_key(&pack.name))
        {
            return Err(invalid(
                "Chunk index has invalid or duplicate pack metadata",
            ));
        }
    }

    let mut seen_data_digests: HashSet<&str> = HashSet::with_capacity(chunks.len());
    let mut pack_cursors = vec![0u64; packs.len()];
    let max_data = chunking.max as u64;
    for chunk in chunks {
        if !is_valid_sha256(chunk.data_sha256()) || !is_valid_sha256(chunk.stored_sha256()) {
            return Err(invalid("Chunk index contains a malformed chunk digest"));
        }
        if !seen_data_digests.insert(chunk.data_sha256()) {
            return Err(invalid("Chunk index contains duplicate chunk data digests"));
        }
        if chunk.data_size() == 0 || chunk.data_size() > max_data {
            return Err(invalid("Chunk data size out of bounds"));
        }
        let max_stored = chunk.data_size().saturating_add(MAX_STORED_OVERHEAD);
        if chunk.stored_size() == 0 || chunk.stored_size() > max_stored {
            return Err(invalid("Chunk stored size out of bounds"));
        }
        let pack_idx = chunk.pack_index();
        let Some(pack) = packs.get(pack_idx) else {
            return Err(invalid("Chunk references a missing pack"));
        };
        if chunk.offset() < pack_cursors[pack_idx] {
            return Err(invalid("Pack chunks are unsorted or overlapping"));
        }
        let Some(end) = chunk.offset().checked_add(chunk.stored_size()) else {
            return Err(invalid("Chunk offset overflow"));
        };
        if end > pack.size {
            return Err(invalid("Chunk extends past the end of its pack"));
        }
        pack_cursors[pack_idx] = end;
    }
    Ok(())
}

/// Validate every structural invariant, resource limit, and cryptographic binding of `index`
/// against `list`.
pub(crate) fn validate_index(index: &ChunkIndex, list: &EngineFileList) -> AppResult<()> {
    if index.schema_version != CHUNK_INDEX_SCHEMA_VERSION {
        return Err(invalid("Unsupported chunk index schema version"));
    }
    if index.compression != COMPRESSION_ZSTD {
        return Err(invalid("Unsupported chunk index compression"));
    }
    index.chunking.validate()?;
    if !safe_id(&index.engine_id)
        || index.engine_id != list.engine_id
        || index.version != list.version
        || index.os != list.os
        || index.arch != list.arch
        || index.backend != list.backend
        || index.protocol_version != list.protocol_version
        || index.protocol_version != PROTOCOL_VERSION
        || semver::Version::parse(&index.version).is_err()
    {
        return Err(invalid(
            "Chunk index identity does not match the signed file list",
        ));
    }
    if index.file_list_sha256 != list.sha256() {
        return Err(invalid(
            "Chunk index does not match the signed file list digest",
        ));
    }
    if index.files.len() > MAX_FILES {
        return Err(invalid("Chunk index exceeds allowed count limits"));
    }
    validate_packs_and_chunks(&index.packs, &index.chunks, &index.chunking)?;

    // Files must match the signed list in exact order, count, paths, and byte sizes.
    if index.files.len() != list.files.len() {
        return Err(invalid(
            "Chunk index file count does not match the signed file list",
        ));
    }
    check_no_filesystem_aliases(index.files.iter().map(|f| f.path.as_str()))?;

    let mut used = vec![false; index.chunks.len()];
    for (entry, listed) in index.files.iter().zip(&list.files) {
        if entry.path != listed.path {
            return Err(invalid(
                "Chunk index file paths do not match the signed file list",
            ));
        }
        if entry.mode != MODE_FILE && entry.mode != MODE_EXEC {
            return Err(invalid(format!(
                "Unsupported file mode {} for {}",
                entry.mode, entry.path
            )));
        }
        let mut total = 0u64;
        for &cid in &entry.chunks {
            let idx = cid as usize;
            let Some(chunk) = index.chunks.get(idx) else {
                return Err(invalid("File references an out-of-range chunk"));
            };
            used[idx] = true;
            total = total
                .checked_add(chunk.data_size())
                .ok_or_else(|| invalid("File chunk size sum overflow"))?;
        }
        if total != listed.size {
            return Err(invalid(format!(
                "Chunk sizes for {} do not sum to signed file size",
                entry.path
            )));
        }
    }
    if used.iter().any(|u| !*u) {
        return Err(invalid("Chunk index contains unreferenced chunks"));
    }
    Ok(())
}

/// Output summary of `build_chunk_store`.
#[derive(Clone, Debug)]
pub struct BuiltChunkStore {
    pub index_path: PathBuf,
    pub index_sha256: String,
    pub index_size: u64,
    pub pack_paths: Vec<PathBuf>,
    pub index: ChunkIndex,
}

/// Metadata parsed from `<p>.engine-files.json` (used by the release-time CLI builder, which
/// runs before signing).
#[derive(Clone, Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct RawEngineFileListDoc {
    pub schema_version: u32,
    pub engine_id: String,
    pub version: String,
    pub os: String,
    pub arch: String,
    pub backend: String,
    pub protocol_version: u32,
    #[serde(default)]
    pub parts: Vec<serde_json::Value>,
    pub files: Vec<RawListedFile>,
}

#[derive(Clone, Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct RawListedFile {
    pub path: String,
    pub size: u64,
    pub sha256: String,
}

fn file_mode_of_metadata(meta: &fs::Metadata) -> u32 {
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        if (meta.permissions().mode() & 0o111) != 0 {
            MODE_EXEC
        } else {
            MODE_FILE
        }
    }
    #[cfg(not(unix))]
    {
        let _ = meta;
        MODE_FILE
    }
}

pub(crate) fn file_mode_of(path: &Path) -> AppResult<u32> {
    #[cfg(unix)]
    {
        Ok(file_mode_of_metadata(&fs::symlink_metadata(path)?))
    }
    #[cfg(not(unix))]
    {
        let _ = path;
        Ok(MODE_FILE)
    }
}

pub fn default_build_threads() -> usize {
    thread::available_parallelism()
        .map(usize::from)
        .unwrap_or(1)
        .max(1)
}

pub(crate) struct PackedChunkStore {
    pub packs: Vec<PackMeta>,
    pub pack_paths: Vec<PathBuf>,
    pub chunks: Vec<ChunkRecord>,
}

struct OpenPack {
    index: u32,
    file: BufWriter<File>,
    offset: u64,
}

struct ChunkWorkItem {
    seq: u32,
    data_sha: String,
    data: Vec<u8>,
}

struct CompressedChunkItem {
    seq: u32,
    data_sha: String,
    data_len: u64,
    compressed: Vec<u8>,
    stored_sha: String,
}

struct PackWorkQueue {
    items: VecDeque<ChunkWorkItem>,
    closed: bool,
}

struct InFlightBudget {
    dispatched: u64,
    written: u64,
}

fn open_next_pack_file(
    packs: &mut Vec<PackMeta>,
    pack_paths: &mut Vec<PathBuf>,
    out_dir: &Path,
    pack_prefix: &str,
    max_packs_err: &str,
) -> AppResult<OpenPack> {
    let num = packs.len() + 1;
    if num > MAX_PACKS {
        return Err(invalid(max_packs_err));
    }
    let name = format!("{pack_prefix}{num:04}");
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
        file: BufWriter::with_capacity(256 * 1024, file),
        offset: 0,
    })
}

fn finish_open_pack(open_pack: &mut Option<OpenPack>, packs: &mut [PackMeta]) -> AppResult<()> {
    if let Some(mut prev) = open_pack.take() {
        prev.file.flush()?;
        prev.file.get_ref().sync_all()?;
        packs[prev.index as usize].size = prev.offset;
    }
    Ok(())
}

#[allow(clippy::too_many_arguments)]
fn write_compressed_chunk(
    item: CompressedChunkItem,
    packs: &mut Vec<PackMeta>,
    pack_paths: &mut Vec<PathBuf>,
    chunks: &mut Vec<ChunkRecord>,
    open_pack: &mut Option<OpenPack>,
    out_dir: &Path,
    pack_prefix: &str,
    pack_target_bytes: u64,
    max_packs_err: &str,
) -> AppResult<()> {
    let stored_size = item.compressed.len() as u64;
    // Roll to next pack if adding this chunk would exceed pack_target_bytes.
    let need_new = match open_pack {
        None => true,
        Some(pack) => {
            pack.offset > 0 && pack.offset.saturating_add(stored_size) > pack_target_bytes
        }
    };
    if need_new {
        finish_open_pack(open_pack, packs)?;
        *open_pack = Some(open_next_pack_file(
            packs,
            pack_paths,
            out_dir,
            pack_prefix,
            max_packs_err,
        )?);
    }
    let current = open_pack.as_mut().expect("open pack");
    let offset = current.offset;
    current.file.write_all(&item.compressed)?;
    current.offset = offset
        .checked_add(stored_size)
        .ok_or_else(|| invalid("Pack offset overflow"))?;

    chunks.push(ChunkRecord(
        item.data_sha,
        item.data_len,
        current.index,
        offset,
        stored_size,
        item.stored_sha,
    ));
    Ok(())
}

/// Compress and pack unique chunks in deterministic submission order using `threads` workers.
///
/// Chunks are deduplicated on the caller thread so chunk IDs, pack rollover boundaries, and
/// pack byte layouts stay identical to single-threaded packing regardless of `threads`.
#[allow(clippy::too_many_arguments)]
pub(crate) fn pack_chunks_with_threads<T, F>(
    out_dir: &Path,
    pack_prefix: &str,
    zstd_level: i32,
    pack_target_bytes: u64,
    max_chunks_err: &str,
    max_packs_err: &str,
    threads: usize,
    feed: F,
) -> AppResult<(T, PackedChunkStore)>
where
    F: FnOnce(&mut dyn FnMut(Vec<u8>) -> AppResult<u32>) -> AppResult<T>,
{
    let worker_count = threads.max(1);
    if worker_count == 1 {
        let mut chunk_lookup: HashMap<String, u32> = HashMap::new();
        let mut chunks: Vec<ChunkRecord> = Vec::new();
        let mut packs: Vec<PackMeta> = Vec::new();
        let mut pack_paths: Vec<PathBuf> = Vec::new();
        let mut open_pack: Option<OpenPack> = None;
        let mut compressor: Option<zstd::bulk::Compressor<'static>> = None;

        let mut submit = |data: Vec<u8>| -> AppResult<u32> {
            let data_sha = hex_sha256(&data);
            if let Some(&existing_id) = chunk_lookup.get(&data_sha) {
                return Ok(existing_id);
            }
            if chunks.len() >= MAX_CHUNKS {
                return Err(invalid(max_chunks_err));
            }
            let comp = match compressor.as_mut() {
                Some(comp) => comp,
                None => compressor.insert(
                    zstd::bulk::Compressor::new(zstd_level)
                        .map_err(|e| invalid(format!("zstd compress failed: {e}")))?,
                ),
            };
            let compressed = comp
                .compress(&data)
                .map_err(|e| invalid(format!("zstd compress failed: {e}")))?;
            let data_len = data.len() as u64;
            let stored_size = compressed.len() as u64;
            if stored_size > data_len.saturating_add(MAX_STORED_OVERHEAD) {
                return Err(invalid("Compressed chunk exceeded overhead limit"));
            }
            let stored_sha = hex_sha256(&compressed);
            let id = chunks.len() as u32;
            write_compressed_chunk(
                CompressedChunkItem {
                    seq: id,
                    data_sha: data_sha.clone(),
                    data_len,
                    compressed,
                    stored_sha,
                },
                &mut packs,
                &mut pack_paths,
                &mut chunks,
                &mut open_pack,
                out_dir,
                pack_prefix,
                pack_target_bytes,
                max_packs_err,
            )?;
            chunk_lookup.insert(data_sha, id);
            Ok(id)
        };

        let result = feed(&mut submit)?;
        finish_open_pack(&mut open_pack, &mut packs)?;
        return Ok((
            result,
            PackedChunkStore {
                packs,
                pack_paths,
                chunks,
            },
        ));
    }

    let max_in_flight = (worker_count * 8).clamp(16, 128) as u64;
    let aborted = AtomicBool::new(false);
    let queue_lock = StdMutex::new(PackWorkQueue {
        items: VecDeque::new(),
        closed: false,
    });
    let queue_cvar = Condvar::new();
    let budget_lock = StdMutex::new(InFlightBudget {
        dispatched: 0,
        written: 0,
    });
    let budget_cvar = Condvar::new();
    let first_error: StdMutex<Option<AppError>> = StdMutex::new(None);
    let (result_tx, result_rx) = mpsc::channel::<CompressedChunkItem>();

    let record_error = |err: AppError| {
        aborted.store(true, Ordering::Release);
        let mut slot = first_error.lock().unwrap_or_else(|e| e.into_inner());
        if slot.is_none() {
            *slot = Some(err);
        }
        drop(slot);
        queue_cvar.notify_all();
        budget_cvar.notify_all();
    };

    let (feed_result, packed) = thread::scope(|scope| {
        let writer_aborted = &aborted;
        let writer_budget_lock = &budget_lock;
        let writer_budget_cvar = &budget_cvar;
        let writer_record_error = &record_error;
        let writer_handle = scope.spawn(move || -> PackedChunkStore {
            let mut packs: Vec<PackMeta> = Vec::new();
            let mut pack_paths: Vec<PathBuf> = Vec::new();
            let mut chunks: Vec<ChunkRecord> = Vec::new();
            let mut open_pack: Option<OpenPack> = None;
            let mut pending: BTreeMap<u32, CompressedChunkItem> = BTreeMap::new();
            let mut next_seq = 0u32;

            while let Ok(item) = result_rx.recv() {
                if writer_aborted.load(Ordering::Acquire) {
                    break;
                }
                pending.insert(item.seq, item);
                while let Some(ready) = pending.remove(&next_seq) {
                    if let Err(err) = write_compressed_chunk(
                        ready,
                        &mut packs,
                        &mut pack_paths,
                        &mut chunks,
                        &mut open_pack,
                        out_dir,
                        pack_prefix,
                        pack_target_bytes,
                        max_packs_err,
                    ) {
                        writer_record_error(err);
                        break;
                    }
                    next_seq += 1;
                    let mut budget = writer_budget_lock.lock().unwrap_or_else(|e| e.into_inner());
                    budget.written += 1;
                    drop(budget);
                    writer_budget_cvar.notify_all();
                }
                if writer_aborted.load(Ordering::Acquire) {
                    break;
                }
            }
            if !writer_aborted.load(Ordering::Acquire) {
                if let Err(err) = finish_open_pack(&mut open_pack, &mut packs) {
                    writer_record_error(err);
                }
            }
            PackedChunkStore {
                packs,
                pack_paths,
                chunks,
            }
        });

        for _ in 0..worker_count {
            let tx = result_tx.clone();
            let queue_lock = &queue_lock;
            let queue_cvar = &queue_cvar;
            let aborted = &aborted;
            let record_error = &record_error;
            scope.spawn(move || {
                let mut compressor: Option<zstd::bulk::Compressor<'static>> = None;
                loop {
                    let item = {
                        let mut queue = queue_lock.lock().unwrap_or_else(|e| e.into_inner());
                        while queue.items.is_empty()
                            && !queue.closed
                            && !aborted.load(Ordering::Acquire)
                        {
                            queue = queue_cvar.wait(queue).unwrap_or_else(|e| e.into_inner());
                        }
                        if aborted.load(Ordering::Acquire) {
                            return;
                        }
                        match queue.items.pop_front() {
                            Some(item) => item,
                            None => return,
                        }
                    };
                    let comp = match compressor.as_mut() {
                        Some(comp) => comp,
                        None => match zstd::bulk::Compressor::new(zstd_level) {
                            Ok(comp) => compressor.insert(comp),
                            Err(e) => {
                                record_error(invalid(format!("zstd compress failed: {e}")));
                                return;
                            }
                        },
                    };
                    let data_len = item.data.len() as u64;
                    let compressed = match comp.compress(&item.data) {
                        Ok(bytes) => bytes,
                        Err(e) => {
                            record_error(invalid(format!("zstd compress failed: {e}")));
                            return;
                        }
                    };
                    let stored_size = compressed.len() as u64;
                    if stored_size > data_len.saturating_add(MAX_STORED_OVERHEAD) {
                        record_error(invalid("Compressed chunk exceeded overhead limit"));
                        return;
                    }
                    let stored_sha = hex_sha256(&compressed);
                    if tx
                        .send(CompressedChunkItem {
                            seq: item.seq,
                            data_sha: item.data_sha,
                            data_len,
                            compressed,
                            stored_sha,
                        })
                        .is_err()
                    {
                        return;
                    }
                }
            });
        }
        drop(result_tx);

        let mut chunk_lookup: HashMap<String, u32> = HashMap::new();
        let mut next_id = 0u32;
        let mut submit = |data: Vec<u8>| -> AppResult<u32> {
            if aborted.load(Ordering::Acquire) {
                return Err(invalid("Chunk compression aborted"));
            }
            let data_sha = hex_sha256(&data);
            if let Some(&existing_id) = chunk_lookup.get(&data_sha) {
                return Ok(existing_id);
            }
            if (next_id as usize) >= MAX_CHUNKS {
                return Err(invalid(max_chunks_err));
            }
            let id = next_id;
            next_id += 1;
            chunk_lookup.insert(data_sha.clone(), id);

            {
                let mut budget = budget_lock.lock().unwrap_or_else(|e| e.into_inner());
                while budget.dispatched.saturating_sub(budget.written) >= max_in_flight
                    && !aborted.load(Ordering::Acquire)
                {
                    budget = budget_cvar.wait(budget).unwrap_or_else(|e| e.into_inner());
                }
                if aborted.load(Ordering::Acquire) {
                    return Err(invalid("Chunk compression aborted"));
                }
                budget.dispatched += 1;
            }
            {
                let mut queue = queue_lock.lock().unwrap_or_else(|e| e.into_inner());
                queue.items.push_back(ChunkWorkItem {
                    seq: id,
                    data_sha,
                    data,
                });
            }
            queue_cvar.notify_one();
            Ok(id)
        };

        let feed_result = feed(&mut submit);
        if let Err(ref err) = feed_result {
            aborted.store(true, Ordering::Release);
            let mut slot = first_error.lock().unwrap_or_else(|e| e.into_inner());
            if slot.is_none() {
                *slot = Some(invalid(err.to_string()));
            }
            drop(slot);
        }
        {
            let mut queue = queue_lock.lock().unwrap_or_else(|e| e.into_inner());
            queue.closed = true;
        }
        queue_cvar.notify_all();
        budget_cvar.notify_all();

        let packed = writer_handle.join().expect("chunk pack writer thread");
        (feed_result, packed)
    });

    if let Some(err) = first_error.into_inner().unwrap_or_else(|e| e.into_inner()) {
        return Err(err);
    }
    let output = feed_result?;
    Ok((output, packed))
}

/// Build `<stem>.engine-chunks.json.zst` and `<stem>.engine-chunks.pack-0001..` from an
/// unpacked `engine_dir` and its `<stem>.engine-files.json` document.
pub fn build_chunk_store(
    engine_dir: &Path,
    file_list_path: &Path,
    out_dir: &Path,
    stem: &str,
    params: ChunkingParams,
    zstd_level: i32,
    pack_target_bytes: u64,
) -> AppResult<BuiltChunkStore> {
    build_chunk_store_with_threads(
        engine_dir,
        file_list_path,
        out_dir,
        stem,
        params,
        zstd_level,
        pack_target_bytes,
        default_build_threads(),
    )
}

/// Build `<stem>.engine-chunks.json.zst` and `<stem>.engine-chunks.pack-0001..` using
/// `threads` worker threads for chunk compression. Output is byte-identical across thread counts.
#[allow(clippy::too_many_arguments)]
pub fn build_chunk_store_with_threads(
    engine_dir: &Path,
    file_list_path: &Path,
    out_dir: &Path,
    stem: &str,
    params: ChunkingParams,
    zstd_level: i32,
    pack_target_bytes: u64,
    threads: usize,
) -> AppResult<BuiltChunkStore> {
    params.validate()?;
    if pack_target_bytes == 0 || pack_target_bytes >= MAX_PACK_BYTES {
        return Err(invalid("Pack target size out of bounds"));
    }
    if !safe_file_name(&format!("{stem}.engine-chunks.json.zst")) {
        return Err(invalid("Invalid chunk store filename stem"));
    }
    let list_bytes = fs::read(file_list_path)?;
    let list_sha256 = hex_sha256(&list_bytes);
    let mut doc: RawEngineFileListDoc = serde_json::from_slice(&list_bytes)
        .map_err(|e| invalid(format!("Invalid engine-files.json: {e}")))?;
    doc.files.sort_by(|a, b| a.path.cmp(&b.path));
    check_no_filesystem_aliases(doc.files.iter().map(|f| f.path.as_str()))?;
    fs::create_dir_all(out_dir)?;

    let engine_root = VerifiedReadDir::open_existing(engine_dir)?;
    let pack_prefix = format!("{stem}.engine-chunks.pack-");
    let (files, packed) = pack_chunks_with_threads(
        out_dir,
        &pack_prefix,
        zstd_level,
        pack_target_bytes,
        "Engine exceeds maximum chunk count",
        "Chunk store exceeds maximum number of packs",
        threads,
        |submit_chunk| {
            let mut files: Vec<ChunkedFile> = Vec::with_capacity(doc.files.len());
            for listed in &doc.files {
                let (reader, meta) = engine_root.open_engine_entry(&listed.path)?;
                if meta.len() != listed.size {
                    return Err(invalid(format!(
                        "File size mismatch while building chunks for {}",
                        listed.path
                    )));
                }
                let mode = file_mode_of_metadata(&meta);
                let mut file_chunks: Vec<u32> = Vec::new();
                let mut file_hasher = Sha256::new();
                let mut total_read = 0u64;

                if listed.size > 0 {
                    let cdc = StreamCDC::new(reader, params.min, params.avg, params.max);
                    for item in cdc {
                        let piece = item.map_err(|e| invalid(format!("FastCDC error: {e}")))?;
                        file_hasher.update(&piece.data);
                        total_read = total_read
                            .checked_add(piece.data.len() as u64)
                            .ok_or_else(|| invalid("File size overflow"))?;
                        file_chunks.push(submit_chunk(piece.data)?);
                    }
                }

                let actual_sha: String = file_hasher
                    .finalize()
                    .iter()
                    .map(|b| format!("{b:02x}"))
                    .collect();
                if total_read != listed.size || actual_sha != listed.sha256 {
                    return Err(invalid(format!(
                        "File digest mismatch while chunking {}",
                        listed.path
                    )));
                }
                files.push(ChunkedFile {
                    path: listed.path.clone(),
                    mode,
                    chunks: file_chunks,
                });
            }
            Ok(files)
        },
    )?;

    let index = ChunkIndex {
        schema_version: CHUNK_INDEX_SCHEMA_VERSION,
        engine_id: doc.engine_id,
        version: doc.version,
        os: doc.os,
        arch: doc.arch,
        backend: doc.backend,
        protocol_version: doc.protocol_version,
        file_list_sha256: list_sha256,
        chunking: params,
        compression: COMPRESSION_ZSTD.to_owned(),
        packs: packed.packs,
        chunks: packed.chunks,
        files,
    };

    let json_bytes = serde_json::to_vec(&index)?;
    let index_compressed = zstd::bulk::compress(&json_bytes, zstd_level)
        .map_err(|e| invalid(format!("Failed to compress chunk index: {e}")))?;
    if index_compressed.len() > MAX_INDEX_COMPRESSED {
        return Err(invalid("Built chunk index exceeds compressed size limit"));
    }
    let index_path = out_dir.join(format!("{stem}.engine-chunks.json.zst"));
    fs::write(&index_path, &index_compressed)?;
    let index_sha256 = hex_sha256(&index_compressed);
    let index_size = index_compressed.len() as u64;

    Ok(BuiltChunkStore {
        index_path,
        index_sha256,
        index_size,
        pack_paths: packed.pack_paths,
        index,
    })
}

/// Verify an existing built chunk store (compressed index + packs) against a raw file-list
/// document by decoding every chunk, verifying both stored and decoded digests, and checking
/// every reconstructed file's size and SHA-256.
pub fn verify_chunk_store_files(
    index_zst_path: &Path,
    file_list_path: &Path,
    packs_dir: &Path,
) -> AppResult<ChunkIndex> {
    let list_bytes = fs::read(file_list_path)?;
    let expected_list = EngineFileList::parse_unsigned(&list_bytes)?;

    let compressed = fs::read(index_zst_path)?;
    let index = parse_and_verify_index(&compressed, &expected_list)?;

    let packs_root = VerifiedReadDir::open_existing(packs_dir)?;
    let mut pack_files: Vec<File> = Vec::with_capacity(index.packs.len());
    for pack in &index.packs {
        let (file, meta) = packs_root
            .open_plain_file_nofollow(&pack.name)
            .map_err(|_| invalid(format!("Pack file size mismatch: {}", pack.name)))?;
        if meta.len() != pack.size {
            return Err(invalid(format!("Pack file size mismatch: {}", pack.name)));
        }
        pack_files.push(file);
    }

    // Verify every chunk in pack order.
    let mut verified_chunks: Vec<bool> = vec![false; index.chunks.len()];
    for (idx, chunk) in index.chunks.iter().enumerate() {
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
        verified_chunks[idx] = true;
    }

    // Verify every file's reconstructed SHA-256 against engine-files.json.
    if index.files.len() != expected_list.files.len() {
        return Err(invalid(
            "Chunk index file count does not match engine-files.json",
        ));
    }
    for (entry, listed) in index.files.iter().zip(&expected_list.files) {
        if entry.path != listed.path {
            return Err(invalid("Chunk index file path mismatch"));
        }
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
        if total != listed.size || digest != listed.sha256 {
            return Err(invalid(format!(
                "Reconstructed file mismatch for {}",
                listed.path
            )));
        }
    }
    Ok(index)
}

/// Reference to a chunk located inside a local read-only installed engine file.
#[derive(Clone, Debug)]
pub struct LocalChunkRef {
    pub path: PathBuf,
    pub offset: u64,
    pub size: u64,
}

/// Local read-only inventory discovered across installed engines.
#[derive(Clone, Debug, Default)]
pub struct LocalInventory {
    /// Whole files matched by SHA-256 from a local engine's verified signed list.
    pub whole_files: HashMap<String, PathBuf>,
    /// Individual chunks matched by `data_sha256`.
    pub chunks: HashMap<String, LocalChunkRef>,
}

/// One local engine root to scan read-only, plus its optional verified signed list (which
/// allows instant whole-file hash lookup before cutting into chunks).
pub(crate) struct LocalSource {
    pub(crate) engine_dir: PathBuf,
    pub(crate) signed_list: Option<EngineFileList>,
}

pub(crate) fn is_reparse_or_symlink(path: &Path) -> bool {
    let Ok(meta) = fs::symlink_metadata(path) else {
        return false;
    };
    #[cfg(windows)]
    {
        use std::os::windows::fs::MetadataExt;
        const FILE_ATTRIBUTE_REPARSE_POINT: u32 = 0x0400;
        meta.file_type().is_symlink()
            || (meta.file_attributes() & FILE_ATTRIBUTE_REPARSE_POINT) != 0
    }
    #[cfg(not(windows))]
    {
        meta.file_type().is_symlink()
    }
}

/// Strict walk used when adopting a staged engine directory: rejects any symlink, reparse point,
/// or non-regular entry instead of skipping it.
pub(crate) fn collect_strict_plain_files(root: &Path, out: &mut Vec<PathBuf>) -> AppResult<()> {
    let meta = fs::symlink_metadata(root)?;
    if is_reparse_or_symlink(root) || !meta.file_type().is_dir() {
        return Err(invalid(
            "Staged engine directory contains an unexpected link or non-directory",
        ));
    }
    let mut children: Vec<PathBuf> = fs::read_dir(root)?
        .collect::<io::Result<Vec<_>>>()?
        .into_iter()
        .map(|e| e.path())
        .collect();
    children.sort();
    for child in children {
        let cmeta = fs::symlink_metadata(&child)?;
        if is_reparse_or_symlink(&child) {
            return Err(invalid(format!(
                "Staged engine contains a symlink or reparse point: {}",
                child.display()
            )));
        }
        if cmeta.file_type().is_dir() {
            collect_strict_plain_files(&child, out)?;
        } else if cmeta.file_type().is_file() {
            out.push(child);
        } else {
            return Err(invalid(format!(
                "Staged engine contains a non-regular file: {}",
                child.display()
            )));
        }
    }
    Ok(())
}

/// Walk `root` read-only, yielding every plain regular file without ever following symlinks or
/// Windows junctions.
pub(crate) fn collect_plain_files(root: &Path, out: &mut Vec<PathBuf>) {
    if is_reparse_or_symlink(root) {
        return;
    }
    let Ok(meta) = fs::symlink_metadata(root) else {
        return;
    };
    if !meta.file_type().is_dir() {
        return;
    }
    let Ok(entries) = fs::read_dir(root) else {
        return;
    };
    let mut children: Vec<PathBuf> = entries.flatten().map(|e| e.path()).collect();
    children.sort();
    for child in children {
        if is_reparse_or_symlink(&child) {
            continue;
        }
        let Ok(cmeta) = fs::symlink_metadata(&child) else {
            continue;
        };
        if cmeta.file_type().is_dir() {
            collect_plain_files(&child, out);
        } else if cmeta.file_type().is_file() {
            out.push(child);
        }
    }
}

/// Scan local read-only engine sources in priority order for whole-file matches and wanted
/// chunks. Never modifies any local source.
pub(crate) fn scan_local_sources(
    sources: &[LocalSource],
    index: &ChunkIndex,
    list: &EngineFileList,
    cancel: &AtomicBool,
) -> AppResult<LocalInventory> {
    let mut inv = LocalInventory::default();
    let wanted_file_shas: HashMap<&str, u64> = list
        .files
        .iter()
        .map(|f| (f.sha256.as_str(), f.size))
        .collect();
    let mut wanted_chunks: HashSet<&str> = index.chunks.iter().map(|c| c.data_sha256()).collect();
    let mut matched_whole_paths: HashSet<PathBuf> = HashSet::new();

    // Pass 1: instant whole-file matching using each local engine's verified signed list.
    for source in sources {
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

    // Determine which chunks are still needed (chunks belonging to files without a whole match).
    let mut needed_chunks: HashSet<&str> = HashSet::new();
    for (entry, listed) in index.files.iter().zip(&list.files) {
        if inv.whole_files.contains_key(&listed.sha256) {
            continue;
        }
        for &cid in &entry.chunks {
            needed_chunks.insert(index.chunks[cid as usize].data_sha256());
        }
    }
    if needed_chunks.is_empty() {
        return Ok(inv);
    }

    // Pass 2: FastCDC-scan remaining local files (preferring non-whole-matched files first,
    // then whole-matched files only if needed chunks remain).
    let mut non_whole_files = Vec::new();
    let mut whole_files_list = Vec::new();
    for source in sources {
        let mut all = Vec::new();
        collect_plain_files(&source.engine_dir, &mut all);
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
    let _ = &mut wanted_chunks;
    Ok(inv)
}

/// A contiguous byte range `[start, end_inclusive]` within one pack covering one or more chunks.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct PackRange {
    pub pack_index: usize,
    pub start: u64,
    /// Inclusive HTTP `Range: bytes=start-end_inclusive` end offset.
    pub end_inclusive: u64,
    pub chunk_indices: Vec<usize>,
}

impl PackRange {
    pub fn len(&self) -> u64 {
        self.end_inclusive - self.start + 1
    }

    pub fn is_empty(&self) -> bool {
        self.chunk_indices.is_empty()
    }
}

/// Plan HTTP byte ranges for `missing_chunk_indices`, merging gaps below `INITIAL_GAP_MERGE_BYTES`
/// and growing the merge gap only if total requests would exceed `MAX_RANGE_REQUESTS`.
pub fn plan_ranges(index: &ChunkIndex, missing_chunk_indices: &[usize]) -> Vec<PackRange> {
    plan_ranges_for(&index.packs, &index.chunks, missing_chunk_indices)
}

pub fn plan_ranges_for(
    packs: &[PackMeta],
    chunks: &[ChunkRecord],
    missing_chunk_indices: &[usize],
) -> Vec<PackRange> {
    if missing_chunk_indices.is_empty() {
        return Vec::new();
    }
    let mut by_pack: Vec<Vec<usize>> = vec![Vec::new(); packs.len()];
    let mut seen = HashSet::with_capacity(missing_chunk_indices.len());
    for &idx in missing_chunk_indices {
        if seen.insert(idx) {
            if let Some(chunk) = chunks.get(idx) {
                by_pack[chunk.pack_index()].push(idx);
            }
        }
    }
    for list in &mut by_pack {
        list.sort_by_key(|&idx| chunks[idx].offset());
    }

    let build_with_gap = |gap_limit: u64| -> Vec<PackRange> {
        let mut ranges = Vec::new();
        for (pack_index, cids) in by_pack.iter().enumerate() {
            let mut current: Option<PackRange> = None;
            for &cid in cids {
                let chunk = &chunks[cid];
                let start = chunk.offset();
                let end_inc = start + chunk.stored_size() - 1;
                match &mut current {
                    Some(r)
                        if start <= r.end_inclusive.saturating_add(1).saturating_add(gap_limit)
                            && end_inc.saturating_sub(r.start).saturating_add(1)
                                <= MAX_MERGED_RANGE_BYTES =>
                    {
                        r.end_inclusive = r.end_inclusive.max(end_inc);
                        r.chunk_indices.push(cid);
                    }
                    Some(_) => {
                        ranges.push(current.take().unwrap());
                        current = Some(PackRange {
                            pack_index,
                            start,
                            end_inclusive: end_inc,
                            chunk_indices: vec![cid],
                        });
                    }
                    None => {
                        current = Some(PackRange {
                            pack_index,
                            start,
                            end_inclusive: end_inc,
                            chunk_indices: vec![cid],
                        });
                    }
                }
            }
            if let Some(r) = current {
                ranges.push(r);
            }
        }
        ranges
    };

    let mut gap = INITIAL_GAP_MERGE_BYTES;
    loop {
        let planned = build_with_gap(gap);
        if planned.len() <= MAX_RANGE_REQUESTS || gap >= MAX_MERGED_RANGE_BYTES {
            return planned;
        }
        gap = gap.saturating_mul(2);
    }
}

/// Verified private cache directory handle that opens descendant `<pack>.cache` files strictly
/// relative to a retained directory handle (walked component-by-component without following
/// symlinks, junctions, or hardlinked aliases).
pub(crate) struct VerifiedCacheDir {
    #[cfg(unix)]
    dir_fd: std::os::fd::OwnedFd,
    #[cfg(windows)]
    dir_handle: File,
    #[cfg(all(not(unix), not(windows)))]
    path: PathBuf,
}

#[cfg(unix)]
fn normalize_macos_root_alias(path: &Path) -> PathBuf {
    #[cfg(target_os = "macos")]
    {
        for (alias, real) in [
            ("/var", "/private/var"),
            ("/tmp", "/private/tmp"),
            ("/etc", "/private/etc"),
        ] {
            if let Ok(rest) = path.strip_prefix(alias) {
                return if rest.as_os_str().is_empty() {
                    PathBuf::from(real)
                } else {
                    Path::new(real).join(rest)
                };
            }
        }
    }
    path.to_path_buf()
}

#[cfg(unix)]
fn walk_unix_cache_dir(cache_dir: &Path, create_missing: bool) -> AppResult<std::os::fd::OwnedFd> {
    use std::ffi::CString;
    use std::os::fd::{AsRawFd, FromRawFd, OwnedFd};
    use std::os::unix::ffi::OsStrExt;
    use std::path::Component;

    let abs = if cache_dir.is_absolute() {
        cache_dir.to_path_buf()
    } else {
        std::env::current_dir()?.join(cache_dir)
    };
    let normalized = normalize_macos_root_alias(&abs);
    let root_c = CString::new("/").unwrap();
    let root_fd = unsafe {
        libc::open(
            root_c.as_ptr(),
            libc::O_RDONLY | libc::O_DIRECTORY | libc::O_NOFOLLOW | libc::O_CLOEXEC,
        )
    };
    if root_fd < 0 {
        return Err(io::Error::last_os_error().into());
    }
    let mut cur_fd = unsafe { OwnedFd::from_raw_fd(root_fd) };
    let mut created_leaf = false;
    for component in normalized.components() {
        match component {
            Component::RootDir | Component::CurDir => continue,
            Component::ParentDir | Component::Prefix(_) => {
                return Err(invalid("Pack cache path contains traversal component"));
            }
            Component::Normal(part) => {
                let c_part = CString::new(part.as_bytes())
                    .map_err(|_| invalid("Pack cache path contains NUL"))?;
                let mut next = unsafe {
                    libc::openat(
                        cur_fd.as_raw_fd(),
                        c_part.as_ptr(),
                        libc::O_RDONLY | libc::O_DIRECTORY | libc::O_NOFOLLOW | libc::O_CLOEXEC,
                    )
                };
                if next < 0 {
                    let err = io::Error::last_os_error();
                    if create_missing && err.kind() == io::ErrorKind::NotFound {
                        let mk = unsafe {
                            libc::mkdirat(
                                cur_fd.as_raw_fd(),
                                c_part.as_ptr(),
                                0o700 as libc::mode_t,
                            )
                        };
                        if mk != 0 {
                            let mk_err = io::Error::last_os_error();
                            if mk_err.kind() != io::ErrorKind::AlreadyExists {
                                return Err(mk_err.into());
                            }
                        } else {
                            created_leaf = true;
                        }
                        next = unsafe {
                            libc::openat(
                                cur_fd.as_raw_fd(),
                                c_part.as_ptr(),
                                libc::O_RDONLY
                                    | libc::O_DIRECTORY
                                    | libc::O_NOFOLLOW
                                    | libc::O_CLOEXEC,
                            )
                        };
                        if next < 0 {
                            return Err(io::Error::last_os_error().into());
                        }
                    } else {
                        return Err(err.into());
                    }
                } else {
                    created_leaf = false;
                }
                cur_fd = unsafe { OwnedFd::from_raw_fd(next) };
            }
        }
    }
    let mut st: libc::stat = unsafe { std::mem::zeroed() };
    if unsafe { libc::fstat(cur_fd.as_raw_fd(), &mut st) } != 0 {
        return Err(io::Error::last_os_error().into());
    }
    if (st.st_mode & libc::S_IFMT) != libc::S_IFDIR {
        return Err(invalid("Pack cache path is not a directory"));
    }
    let euid = unsafe { libc::geteuid() };
    if st.st_uid != euid {
        return Err(invalid("Pack cache directory is not owned by this user"));
    }
    if created_leaf && (st.st_mode & 0o777) != 0o700 {
        let _ = unsafe { libc::fchmod(cur_fd.as_raw_fd(), 0o700 as libc::mode_t) };
    }
    Ok(cur_fd)
}

impl VerifiedCacheDir {
    /// Ensure `cache_dir` exists as a non-symlink directory (walking and creating components one
    /// by one from the volume root without following links) and retain a verified directory handle.
    pub(crate) fn open_or_create(cache_dir: &Path) -> AppResult<Self> {
        #[cfg(unix)]
        {
            let dir_fd = walk_unix_cache_dir(cache_dir, true)?;
            Ok(Self { dir_fd })
        }
        #[cfg(windows)]
        {
            let dir_handle = win_handle::walk_windows_cache_dir(cache_dir, true)?;
            Ok(Self { dir_handle })
        }
        #[cfg(all(not(unix), not(windows)))]
        {
            fs::create_dir_all(cache_dir)?;
            plain_folder(cache_dir, false)?;
            Ok(Self {
                path: cache_dir.to_path_buf(),
            })
        }
    }

    pub(crate) fn open_existing(cache_dir: &Path) -> AppResult<Self> {
        #[cfg(unix)]
        {
            let dir_fd = walk_unix_cache_dir(cache_dir, false)?;
            Ok(Self { dir_fd })
        }
        #[cfg(windows)]
        {
            let dir_handle = win_handle::walk_windows_cache_dir(cache_dir, false)?;
            Ok(Self { dir_handle })
        }
        #[cfg(all(not(unix), not(windows)))]
        {
            if is_reparse_or_symlink(cache_dir) {
                return Err(invalid("Pack cache directory is a link"));
            }
            Ok(Self {
                path: cache_dir.to_path_buf(),
            })
        }
    }

    /// Open (or create) `<pack_name>.cache` strictly inside this retained directory handle,
    /// refusing symlinks, special files, foreign ownership, and hardlinked aliases (`nlink > 1`).
    pub(crate) fn open_pack_rw(&self, pack_name: &str) -> AppResult<File> {
        if !safe_file_name(pack_name) {
            return Err(invalid("Invalid pack cache filename"));
        }
        let leaf = format!("{pack_name}.cache");
        #[cfg(unix)]
        {
            use std::ffi::CString;
            use std::os::fd::{AsRawFd, FromRawFd};
            use std::os::unix::fs::MetadataExt;
            let c_leaf =
                CString::new(leaf.as_bytes()).map_err(|_| invalid("Pack filename contains NUL"))?;
            let fd = unsafe {
                libc::openat(
                    self.dir_fd.as_raw_fd(),
                    c_leaf.as_ptr(),
                    libc::O_RDWR | libc::O_CREAT | libc::O_NOFOLLOW | libc::O_CLOEXEC,
                    0o600 as libc::c_uint,
                )
            };
            if fd < 0 {
                return Err(io::Error::last_os_error().into());
            }
            let file = unsafe { File::from_raw_fd(fd) };
            let meta = file.metadata()?;
            if !meta.file_type().is_file() {
                return Err(invalid("Pack cache entry is not a regular file"));
            }
            if meta.nlink() != 1 {
                return Err(invalid("Pack cache file has multiple hard links"));
            }
            if meta.uid() != unsafe { libc::geteuid() } {
                return Err(invalid("Pack cache file is not owned by this user"));
            }
            Ok(file)
        }
        #[cfg(windows)]
        {
            win_handle::open_relative_pack_rw(&self.dir_handle, &leaf)
        }
        #[cfg(all(not(unix), not(windows)))]
        {
            let path = self.path.join(&leaf);
            if is_reparse_or_symlink(&path) {
                return Err(invalid("Pack cache path is a link"));
            }
            Ok(OpenOptions::new()
                .create(true)
                .read(true)
                .write(true)
                .truncate(false)
                .open(&path)?)
        }
    }

    /// Open an existing `<pack_name>.cache` read-only strictly inside this retained directory
    /// handle without following symlinks or hardlinks.
    pub(crate) fn open_pack_ro(&self, pack_name: &str) -> AppResult<Option<File>> {
        if !safe_file_name(pack_name) {
            return Err(invalid("Invalid pack cache filename"));
        }
        let leaf = format!("{pack_name}.cache");
        #[cfg(unix)]
        {
            use std::ffi::CString;
            use std::os::fd::{AsRawFd, FromRawFd};
            use std::os::unix::fs::MetadataExt;
            let c_leaf =
                CString::new(leaf.as_bytes()).map_err(|_| invalid("Pack filename contains NUL"))?;
            let fd = unsafe {
                libc::openat(
                    self.dir_fd.as_raw_fd(),
                    c_leaf.as_ptr(),
                    libc::O_RDONLY | libc::O_NOFOLLOW | libc::O_CLOEXEC,
                )
            };
            if fd < 0 {
                let err = io::Error::last_os_error();
                if err.kind() == io::ErrorKind::NotFound {
                    return Ok(None);
                }
                return Err(err.into());
            }
            let file = unsafe { File::from_raw_fd(fd) };
            let meta = file.metadata()?;
            if !meta.file_type().is_file()
                || meta.nlink() != 1
                || meta.uid() != unsafe { libc::geteuid() }
            {
                return Err(invalid("Pack cache file failed handle verification"));
            }
            Ok(Some(file))
        }
        #[cfg(windows)]
        {
            win_handle::open_relative_pack_ro(&self.dir_handle, &leaf)
        }
        #[cfg(all(not(unix), not(windows)))]
        {
            let path = self.path.join(&leaf);
            if is_reparse_or_symlink(&path) {
                return Err(invalid("Pack cache path is a link"));
            }
            match File::open(&path) {
                Ok(file) => Ok(Some(file)),
                Err(err) if err.kind() == io::ErrorKind::NotFound => Ok(None),
                Err(err) => Err(err.into()),
            }
        }
    }
}

/// Verified read-only directory handle for chunk-store building and verification.
///
/// Walks every ancestor component without following symlinks or reparse points, and opens child
/// subdirectories and files strictly relative to the pinned handle so a path swap between check
/// and open (or a symlinked parent directory) is impossible.
struct VerifiedReadDir {
    #[cfg(unix)]
    dir_fd: std::os::fd::OwnedFd,
    #[cfg(unix)]
    root_path: PathBuf,
    #[cfg(windows)]
    dir_handle: File,
    #[cfg(all(not(unix), not(windows)))]
    path: PathBuf,
}

#[cfg(unix)]
fn readlinkat_path(dir_fd: libc::c_int, c_name: &std::ffi::CString) -> io::Result<PathBuf> {
    use std::ffi::OsString;
    use std::os::unix::ffi::OsStringExt;

    let mut buf = vec![0u8; 4096];
    loop {
        let n = unsafe {
            libc::readlinkat(
                dir_fd,
                c_name.as_ptr(),
                buf.as_mut_ptr().cast::<libc::c_char>(),
                buf.len(),
            )
        };
        if n < 0 {
            return Err(io::Error::last_os_error());
        }
        let len = n as usize;
        if len < buf.len() {
            buf.truncate(len);
            return Ok(PathBuf::from(OsString::from_vec(buf)));
        }
        if buf.len() >= 64 * 1024 {
            return Err(io::Error::new(
                io::ErrorKind::InvalidData,
                "symlink target too long",
            ));
        }
        buf.resize(buf.len() * 2, 0);
    }
}

#[cfg(unix)]
fn resolve_intra_engine_symlink(
    root_path: &Path,
    current_dir: &[String],
    target: &Path,
) -> Option<Vec<String>> {
    let mut stack: Vec<String>;
    let components_source: PathBuf;
    if target.is_absolute() {
        let normalized = normalize_macos_root_alias(target);
        let stripped = normalized.strip_prefix(root_path).ok()?;
        stack = Vec::new();
        components_source = stripped.to_path_buf();
    } else {
        stack = current_dir.to_vec();
        components_source = target.to_path_buf();
    }
    for comp in components_source.components() {
        match comp {
            Component::CurDir => continue,
            Component::ParentDir => {
                stack.pop()?;
            }
            Component::Normal(part) => {
                let text = part.to_str()?;
                if text.is_empty() || text.contains('\0') {
                    return None;
                }
                stack.push(text.to_owned());
            }
            Component::RootDir | Component::Prefix(_) => return None,
        }
    }
    (!stack.is_empty()).then_some(stack)
}

#[cfg(unix)]
fn walk_unix_read_dir(dir: &Path) -> AppResult<(std::os::fd::OwnedFd, PathBuf)> {
    use std::ffi::CString;
    use std::os::fd::{AsRawFd, FromRawFd, OwnedFd};
    use std::os::unix::ffi::OsStrExt;

    let abs = if dir.is_absolute() {
        dir.to_path_buf()
    } else {
        std::env::current_dir()?.join(dir)
    };
    let normalized = normalize_macos_root_alias(&abs);
    let root_c = CString::new("/").unwrap();
    let root_fd = unsafe {
        libc::open(
            root_c.as_ptr(),
            libc::O_RDONLY | libc::O_DIRECTORY | libc::O_NOFOLLOW | libc::O_CLOEXEC,
        )
    };
    if root_fd < 0 {
        return Err(io::Error::last_os_error().into());
    }
    let mut cur_fd = unsafe { OwnedFd::from_raw_fd(root_fd) };
    let mut built = PathBuf::from("/");
    for component in normalized.components() {
        match component {
            Component::RootDir | Component::CurDir => continue,
            Component::ParentDir | Component::Prefix(_) => {
                return Err(invalid("Directory path contains traversal component"));
            }
            Component::Normal(part) => {
                let c_part = CString::new(part.as_bytes())
                    .map_err(|_| invalid("Directory path contains NUL"))?;
                let next = unsafe {
                    libc::openat(
                        cur_fd.as_raw_fd(),
                        c_part.as_ptr(),
                        libc::O_RDONLY | libc::O_DIRECTORY | libc::O_NOFOLLOW | libc::O_CLOEXEC,
                    )
                };
                if next < 0 {
                    let err = io::Error::last_os_error();
                    return Err(invalid(format!(
                        "Directory path component is not a plain directory (possible symlink): {err}"
                    )));
                }
                cur_fd = unsafe { OwnedFd::from_raw_fd(next) };
                built.push(part);
            }
        }
    }
    let mut st: libc::stat = unsafe { std::mem::zeroed() };
    if unsafe { libc::fstat(cur_fd.as_raw_fd(), &mut st) } != 0 {
        return Err(io::Error::last_os_error().into());
    }
    if (st.st_mode & libc::S_IFMT) != libc::S_IFDIR {
        return Err(invalid("Path is not a plain directory"));
    }
    Ok((cur_fd, built))
}

fn split_relative_entry_parts(rel_path: &str) -> AppResult<Vec<String>> {
    let parts: Vec<String> = rel_path.split('/').map(str::to_owned).collect();
    if parts.is_empty()
        || parts
            .iter()
            .any(|p| p.is_empty() || p == "." || p == ".." || p.contains('\0'))
    {
        return Err(invalid(format!(
            "Engine entry is not a plain regular file: {rel_path}"
        )));
    }
    Ok(parts)
}

impl VerifiedReadDir {
    fn open_existing(dir: &Path) -> AppResult<Self> {
        #[cfg(unix)]
        {
            let (dir_fd, root_path) = walk_unix_read_dir(dir)?;
            Ok(Self { dir_fd, root_path })
        }
        #[cfg(windows)]
        {
            let dir_handle = win_handle::walk_windows_cache_dir(dir, false)?;
            Ok(Self { dir_handle })
        }
        #[cfg(all(not(unix), not(windows)))]
        {
            if is_reparse_or_symlink(dir) || !dir.is_dir() {
                return Err(invalid("Directory path is a symlink or non-directory"));
            }
            Ok(Self {
                path: dir.to_path_buf(),
            })
        }
    }

    fn open_plain_file_nofollow(&self, name: &str) -> AppResult<(File, fs::Metadata)> {
        if !safe_file_name(name) {
            return Err(invalid(format!("Unsafe filename: {name}")));
        }
        #[cfg(unix)]
        {
            use std::ffi::CString;
            use std::os::fd::{AsRawFd, FromRawFd};

            let c_name =
                CString::new(name.as_bytes()).map_err(|_| invalid("Filename contains NUL"))?;
            let fd = unsafe {
                libc::openat(
                    self.dir_fd.as_raw_fd(),
                    c_name.as_ptr(),
                    libc::O_RDONLY | libc::O_NOFOLLOW | libc::O_NONBLOCK | libc::O_CLOEXEC,
                )
            };
            if fd < 0 {
                return Err(io::Error::last_os_error().into());
            }
            let file = unsafe { File::from_raw_fd(fd) };
            let meta = file.metadata()?;
            if !meta.file_type().is_file() {
                return Err(invalid(format!(
                    "Entry is not a plain regular file: {name}"
                )));
            }
            Ok((file, meta))
        }
        #[cfg(windows)]
        {
            let file = win_handle::open_relative_plain_file_ro_any_links(&self.dir_handle, name)?;
            let meta = file.metadata()?;
            Ok((file, meta))
        }
        #[cfg(all(not(unix), not(windows)))]
        {
            let path = self.path.join(name);
            if is_reparse_or_symlink(&path) {
                return Err(invalid(format!("Entry is a symlink: {name}")));
            }
            let file = File::open(&path)?;
            let meta = file.metadata()?;
            if !meta.file_type().is_file() {
                return Err(invalid(format!(
                    "Entry is not a plain regular file: {name}"
                )));
            }
            Ok((file, meta))
        }
    }

    /// Open `rel_path` strictly through verified `O_NOFOLLOW` directory handles under `self`.
    /// Rejects any symlinked parent directory; allows a leaf symlink only when its resolved target
    /// stays inside `self` and traverses no symlinked parent directories (matching PyInstaller's
    /// `_internal/libfoo.so` links on Linux).
    fn open_engine_entry(&self, rel_path: &str) -> AppResult<(File, fs::Metadata)> {
        let parts = split_relative_entry_parts(rel_path)?;
        let not_plain = || {
            invalid(format!(
                "Engine entry is not a plain regular file: {rel_path}"
            ))
        };

        #[cfg(unix)]
        {
            use std::ffi::CString;
            use std::os::fd::{AsRawFd, FromRawFd, OwnedFd};

            // Only this branch follows intra-engine symlinks by replacing the parts.
            let mut parts = parts;
            const MAX_SYMLINK_HOPS: usize = 8;
            for _ in 0..=MAX_SYMLINK_HOPS {
                let mut owned_dir: Option<OwnedFd> = None;
                let parent_parts = &parts[..parts.len() - 1];
                for part in parent_parts {
                    let c_part = CString::new(part.as_bytes()).map_err(|_| not_plain())?;
                    let cur_fd = owned_dir
                        .as_ref()
                        .map_or(self.dir_fd.as_raw_fd(), AsRawFd::as_raw_fd);
                    let next = unsafe {
                        libc::openat(
                            cur_fd,
                            c_part.as_ptr(),
                            libc::O_RDONLY | libc::O_DIRECTORY | libc::O_NOFOLLOW | libc::O_CLOEXEC,
                        )
                    };
                    if next < 0 {
                        return Err(not_plain());
                    }
                    owned_dir = Some(unsafe { OwnedFd::from_raw_fd(next) });
                }
                let parent_fd = owned_dir
                    .as_ref()
                    .map_or(self.dir_fd.as_raw_fd(), AsRawFd::as_raw_fd);
                let leaf = &parts[parts.len() - 1];
                let c_leaf = CString::new(leaf.as_bytes()).map_err(|_| not_plain())?;
                let fd = unsafe {
                    libc::openat(
                        parent_fd,
                        c_leaf.as_ptr(),
                        libc::O_RDONLY | libc::O_NOFOLLOW | libc::O_NONBLOCK | libc::O_CLOEXEC,
                    )
                };
                if fd >= 0 {
                    let file = unsafe { File::from_raw_fd(fd) };
                    let meta = file.metadata()?;
                    if !meta.file_type().is_file() {
                        return Err(not_plain());
                    }
                    return Ok((file, meta));
                }
                let err = io::Error::last_os_error();
                if err.raw_os_error() == Some(libc::ELOOP) {
                    let target = readlinkat_path(parent_fd, &c_leaf).map_err(|_| not_plain())?;
                    parts = resolve_intra_engine_symlink(&self.root_path, parent_parts, &target)
                        .ok_or_else(not_plain)?;
                    continue;
                }
                return Err(not_plain());
            }
            Err(not_plain())
        }
        #[cfg(windows)]
        {
            let mut owned_dir: Option<File> = None;
            for part in &parts[..parts.len() - 1] {
                let cur = owned_dir.as_ref().unwrap_or(&self.dir_handle);
                let next =
                    win_handle::open_relative_existing_dir(cur, part).map_err(|_| not_plain())?;
                owned_dir = Some(next);
            }
            let parent = owned_dir.as_ref().unwrap_or(&self.dir_handle);
            let leaf = &parts[parts.len() - 1];
            let file = win_handle::open_relative_plain_file_ro_any_links(parent, leaf)
                .map_err(|_| not_plain())?;
            let meta = file.metadata()?;
            Ok((file, meta))
        }
        #[cfg(all(not(unix), not(windows)))]
        {
            let mut cursor = self.path.clone();
            for part in &parts[..parts.len() - 1] {
                cursor.push(part);
                if is_reparse_or_symlink(&cursor) || !cursor.is_dir() {
                    return Err(not_plain());
                }
            }
            cursor.push(&parts[parts.len() - 1]);
            if is_reparse_or_symlink(&cursor) {
                return Err(not_plain());
            }
            let file = File::open(&cursor).map_err(|_| not_plain())?;
            let meta = file.metadata()?;
            if !meta.file_type().is_file() {
                return Err(not_plain());
            }
            Ok((file, meta))
        }
    }
}

#[cfg(windows)]
mod win_handle {
    use std::{
        ffi::OsStr,
        fs::{self, File},
        io,
        os::windows::{
            ffi::OsStrExt,
            fs::OpenOptionsExt,
            io::{AsRawHandle, FromRawHandle, RawHandle},
        },
        path::{Component, Path, PathBuf},
    };

    use crate::{error::AppResult, updates::invalid};

    #[repr(C)]
    struct Filetime {
        dw_low_date_time: u32,
        dw_high_date_time: u32,
    }

    #[repr(C)]
    struct ByHandleFileInformation {
        dw_file_attributes: u32,
        ft_creation_time: Filetime,
        ft_last_access_time: Filetime,
        ft_last_write_time: Filetime,
        dw_volume_serial_number: u32,
        n_file_size_high: u32,
        n_file_size_low: u32,
        n_number_of_links: u32,
        n_file_index_high: u32,
        n_file_index_low: u32,
    }

    #[repr(C)]
    struct UnicodeString {
        length: u16,
        maximum_length: u16,
        buffer: *mut u16,
    }

    #[repr(C)]
    struct ObjectAttributes {
        length: u32,
        root_directory: *mut core::ffi::c_void,
        object_name: *mut UnicodeString,
        attributes: u32,
        security_descriptor: *mut core::ffi::c_void,
        security_quality_of_service: *mut core::ffi::c_void,
    }

    #[repr(C)]
    struct IoStatusBlock {
        status_or_ptr: usize,
        information: usize,
    }

    #[link(name = "kernel32")]
    extern "system" {
        fn GetFileInformationByHandle(
            h_file: *mut core::ffi::c_void,
            lp_file_information: *mut ByHandleFileInformation,
        ) -> i32;
    }

    #[link(name = "ntdll")]
    extern "system" {
        fn NtCreateFile(
            file_handle: *mut *mut core::ffi::c_void,
            desired_access: u32,
            object_attributes: *mut ObjectAttributes,
            io_status_block: *mut IoStatusBlock,
            allocation_size: *mut i64,
            file_attributes: u32,
            share_access: u32,
            create_disposition: u32,
            create_options: u32,
            ea_buffer: *mut core::ffi::c_void,
            ea_length: u32,
        ) -> i32;
    }

    const FILE_ATTRIBUTE_DIRECTORY: u32 = 0x10;
    const FILE_ATTRIBUTE_NORMAL: u32 = 0x80;
    const FILE_ATTRIBUTE_REPARSE_POINT: u32 = 0x400;
    const FILE_FLAG_BACKUP_SEMANTICS: u32 = 0x0200_0000;
    const FILE_FLAG_OPEN_REPARSE_POINT: u32 = 0x0020_0000;
    const OBJ_CASE_INSENSITIVE: u32 = 0x0000_0040;
    const FILE_TRAVERSE: u32 = 0x0000_0020;
    const FILE_READ_ATTRIBUTES: u32 = 0x0000_0080;
    const SYNCHRONIZE: u32 = 0x0010_0000;
    const FILE_GENERIC_READ: u32 = 0x0012_0089;
    const FILE_GENERIC_WRITE: u32 = 0x0012_0116;
    const FILE_SHARE_READ: u32 = 0x1;
    const FILE_SHARE_WRITE: u32 = 0x2;
    const FILE_SHARE_DELETE: u32 = 0x4;
    const FILE_OPEN: u32 = 0x0000_0001;
    const FILE_OPEN_IF: u32 = 0x0000_0003;
    const FILE_DIRECTORY_FILE: u32 = 0x0000_0001;
    const FILE_SYNCHRONOUS_IO_NONALERT: u32 = 0x0000_0020;
    const FILE_NON_DIRECTORY_FILE: u32 = 0x0000_0040;
    const FILE_OPEN_REPARSE_POINT_OPT: u32 = 0x0020_0000;
    const STATUS_OBJECT_NAME_NOT_FOUND: i32 = -1_073_741_772;

    fn file_info(file: &File) -> io::Result<ByHandleFileInformation> {
        let mut info = std::mem::MaybeUninit::<ByHandleFileInformation>::zeroed();
        let ok = unsafe { GetFileInformationByHandle(file.as_raw_handle(), info.as_mut_ptr()) };
        if ok == 0 {
            return Err(io::Error::last_os_error());
        }
        Ok(unsafe { info.assume_init() })
    }

    fn verify_windows_dir_handle(dir: &File) -> io::Result<()> {
        let info = file_info(dir)?;
        if (info.dw_file_attributes & FILE_ATTRIBUTE_REPARSE_POINT) != 0
            || (info.dw_file_attributes & FILE_ATTRIBUTE_DIRECTORY) == 0
        {
            return Err(io::Error::new(
                io::ErrorKind::PermissionDenied,
                "Pack cache directory component is a reparse point or non-directory",
            ));
        }
        Ok(())
    }

    fn open_windows_root_no_reparse(path: &Path) -> io::Result<File> {
        let dir = fs::OpenOptions::new()
            .read(true)
            .custom_flags(FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT)
            .open(path)?;
        verify_windows_dir_handle(&dir)?;
        Ok(dir)
    }

    fn nt_open_relative_dir(
        parent_handle: &File,
        component: &OsStr,
        disposition: u32,
    ) -> Result<File, i32> {
        let mut wide: Vec<u16> = component.encode_wide().collect();
        if wide.is_empty() || wide.contains(&0) {
            return Err(-1);
        }
        let byte_len = u16::try_from(wide.len() * 2).map_err(|_| -1)?;
        let mut uname = UnicodeString {
            length: byte_len,
            maximum_length: byte_len,
            buffer: wide.as_mut_ptr(),
        };
        let mut obj_attr = ObjectAttributes {
            length: std::mem::size_of::<ObjectAttributes>() as u32,
            root_directory: parent_handle.as_raw_handle(),
            object_name: &mut uname,
            attributes: OBJ_CASE_INSENSITIVE,
            security_descriptor: std::ptr::null_mut(),
            security_quality_of_service: std::ptr::null_mut(),
        };
        let mut io_status = IoStatusBlock {
            status_or_ptr: 0,
            information: 0,
        };
        let mut out_handle: *mut core::ffi::c_void = std::ptr::null_mut();
        let status = unsafe {
            NtCreateFile(
                &mut out_handle,
                FILE_READ_ATTRIBUTES | FILE_TRAVERSE | SYNCHRONIZE,
                &mut obj_attr,
                &mut io_status,
                std::ptr::null_mut(),
                FILE_ATTRIBUTE_DIRECTORY,
                FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
                disposition,
                FILE_DIRECTORY_FILE | FILE_OPEN_REPARSE_POINT_OPT | FILE_SYNCHRONOUS_IO_NONALERT,
                std::ptr::null_mut(),
                0,
            )
        };
        if status < 0 {
            return Err(status);
        }
        Ok(unsafe { File::from_raw_handle(out_handle as RawHandle) })
    }

    pub(super) fn walk_windows_cache_dir(
        cache_dir: &Path,
        create_missing: bool,
    ) -> AppResult<File> {
        let abs = if cache_dir.is_absolute() {
            cache_dir.to_path_buf()
        } else {
            std::env::current_dir()?.join(cache_dir)
        };
        let mut root_path = PathBuf::new();
        let mut handle: Option<File> = None;
        for component in abs.components() {
            match component {
                Component::Prefix(prefix) => root_path.push(prefix.as_os_str()),
                Component::RootDir => {
                    root_path.push(Component::RootDir.as_os_str());
                    handle = Some(open_windows_root_no_reparse(&root_path)?);
                }
                Component::CurDir => continue,
                Component::ParentDir => {
                    return Err(invalid("Pack cache path contains traversal component"));
                }
                Component::Normal(part) => {
                    let parent = handle
                        .as_ref()
                        .ok_or_else(|| invalid("Pack cache path has no root directory"))?;
                    let child = match nt_open_relative_dir(parent, part, FILE_OPEN) {
                        Ok(dir) => dir,
                        Err(STATUS_OBJECT_NAME_NOT_FOUND) if create_missing => {
                            nt_open_relative_dir(parent, part, FILE_OPEN_IF).map_err(|status| {
                                invalid(format!(
                                    "Could not create pack cache directory component relative to handle (NTSTATUS 0x{:08x})",
                                    status as u32
                                ))
                            })?
                        }
                        Err(STATUS_OBJECT_NAME_NOT_FOUND) => {
                            return Err(io::Error::from(io::ErrorKind::NotFound).into());
                        }
                        Err(status) => {
                            return Err(invalid(format!(
                                "Could not open pack cache directory component relative to handle (NTSTATUS 0x{:08x})",
                                status as u32
                            )));
                        }
                    };
                    verify_windows_dir_handle(&child)?;
                    handle = Some(child);
                }
            }
        }
        handle.ok_or_else(|| invalid("Pack cache path is empty"))
    }

    fn verify_windows_plain_file_handle(file: &File) -> AppResult<()> {
        let info = file_info(file)?;
        if (info.dw_file_attributes & FILE_ATTRIBUTE_REPARSE_POINT) != 0
            || (info.dw_file_attributes & FILE_ATTRIBUTE_DIRECTORY) != 0
        {
            return Err(invalid("Pack cache entry is a reparse point or directory"));
        }
        if info.n_number_of_links != 1 {
            return Err(invalid("Pack cache file has multiple hard links"));
        }
        Ok(())
    }

    fn nt_open_relative(
        dir_handle: &File,
        leaf: &str,
        desired_access: u32,
        disposition: u32,
    ) -> Result<File, i32> {
        let mut wide: Vec<u16> = OsStr::new(leaf).encode_wide().collect();
        let byte_len = u16::try_from(wide.len() * 2).map_err(|_| -1)?;
        let mut uname = UnicodeString {
            length: byte_len,
            maximum_length: byte_len,
            buffer: wide.as_mut_ptr(),
        };
        let mut obj_attr = ObjectAttributes {
            length: std::mem::size_of::<ObjectAttributes>() as u32,
            root_directory: dir_handle.as_raw_handle(),
            object_name: &mut uname,
            attributes: OBJ_CASE_INSENSITIVE,
            security_descriptor: std::ptr::null_mut(),
            security_quality_of_service: std::ptr::null_mut(),
        };
        let mut io_status = IoStatusBlock {
            status_or_ptr: 0,
            information: 0,
        };
        let mut out_handle: *mut core::ffi::c_void = std::ptr::null_mut();
        let status = unsafe {
            NtCreateFile(
                &mut out_handle,
                desired_access,
                &mut obj_attr,
                &mut io_status,
                std::ptr::null_mut(),
                FILE_ATTRIBUTE_NORMAL,
                FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
                disposition,
                FILE_SYNCHRONOUS_IO_NONALERT
                    | FILE_NON_DIRECTORY_FILE
                    | FILE_OPEN_REPARSE_POINT_OPT,
                std::ptr::null_mut(),
                0,
            )
        };
        if status < 0 {
            return Err(status);
        }
        Ok(unsafe { File::from_raw_handle(out_handle as RawHandle) })
    }

    pub(super) fn open_relative_pack_rw(dir_handle: &File, leaf: &str) -> AppResult<File> {
        let file = nt_open_relative(
            dir_handle,
            leaf,
            FILE_GENERIC_READ | FILE_GENERIC_WRITE,
            FILE_OPEN_IF,
        )
        .map_err(|status| {
            invalid(format!(
                "Could not open pack cache file relative to handle (NTSTATUS 0x{:08x})",
                status as u32
            ))
        })?;
        verify_windows_plain_file_handle(&file)?;
        Ok(file)
    }

    pub(super) fn open_relative_pack_ro(dir_handle: &File, leaf: &str) -> AppResult<Option<File>> {
        match nt_open_relative(dir_handle, leaf, FILE_GENERIC_READ, FILE_OPEN) {
            Ok(file) => {
                verify_windows_plain_file_handle(&file)?;
                Ok(Some(file))
            }
            Err(STATUS_OBJECT_NAME_NOT_FOUND) => Ok(None),
            Err(status) => Err(invalid(format!(
                "Could not open pack cache file relative to handle (NTSTATUS 0x{:08x})",
                status as u32
            ))),
        }
    }

    pub(super) fn open_relative_existing_dir(parent_handle: &File, name: &str) -> AppResult<File> {
        let dir =
            nt_open_relative_dir(parent_handle, OsStr::new(name), FILE_OPEN).map_err(|status| {
                invalid(format!(
                    "Could not open directory component relative to handle (NTSTATUS 0x{:08x})",
                    status as u32
                ))
            })?;
        verify_windows_dir_handle(&dir)?;
        Ok(dir)
    }

    pub(super) fn open_relative_plain_file_ro_any_links(
        dir_handle: &File,
        leaf: &str,
    ) -> AppResult<File> {
        let file =
            nt_open_relative(dir_handle, leaf, FILE_GENERIC_READ, FILE_OPEN).map_err(|status| {
                invalid(format!(
                    "Could not open regular file relative to handle (NTSTATUS 0x{:08x})",
                    status as u32
                ))
            })?;
        let info = file_info(&file)?;
        if (info.dw_file_attributes & FILE_ATTRIBUTE_REPARSE_POINT) != 0
            || (info.dw_file_attributes & FILE_ATTRIBUTE_DIRECTORY) != 0
        {
            return Err(invalid("Entry is a reparse point or directory"));
        }
        Ok(file)
    }
}

/// Check which chunks are already present and digest-verified in `cache_dir/<pack>.cache`,
/// returning the subset of `needed_chunk_indices` still missing from the cache.
pub fn missing_from_cache(
    index: &ChunkIndex,
    cache_dir: &Path,
    needed_chunk_indices: &[usize],
) -> Vec<usize> {
    missing_from_cache_for(&index.packs, &index.chunks, cache_dir, needed_chunk_indices)
}

pub fn missing_from_cache_for(
    packs: &[PackMeta],
    chunks: &[ChunkRecord],
    cache_dir: &Path,
    needed_chunk_indices: &[usize],
) -> Vec<usize> {
    let Ok(verified_dir) = VerifiedCacheDir::open_existing(cache_dir) else {
        return needed_chunk_indices.to_vec();
    };
    let mut open_caches: HashMap<usize, Option<File>> = HashMap::new();
    let mut missing = Vec::new();
    for &cid in needed_chunk_indices {
        let chunk = &chunks[cid];
        let pack_idx = chunk.pack_index();
        let cache_file = open_caches.entry(pack_idx).or_insert_with(|| {
            verified_dir
                .open_pack_ro(&packs[pack_idx].name)
                .ok()
                .flatten()
        });
        let cached_ok = if let Some(file) = cache_file.as_mut() {
            let mut buf = vec![0u8; chunk.stored_size() as usize];
            file.seek(SeekFrom::Start(chunk.offset())).is_ok()
                && file.read_exact(&mut buf).is_ok()
                && hex_sha256(&buf) == chunk.stored_sha256()
        } else {
            false
        };
        if !cached_ok {
            missing.push(cid);
        }
    }
    missing
}

/// Parse an HTTP `Content-Range: bytes <start>-<end>/<total>` header strictly.
pub fn parse_content_range(header: &str) -> Option<(u64, u64, u64)> {
    let rest = header.trim().strip_prefix("bytes ")?;
    let (span, total_str) = rest.split_once('/')?;
    let (start_str, end_str) = span.split_once('-')?;
    let start: u64 = start_str.parse().ok()?;
    let end: u64 = end_str.parse().ok()?;
    let total: u64 = total_str.parse().ok()?;
    if start > end || end >= total {
        return None;
    }
    Some((start, end, total))
}

fn url_allowed_by_policy(
    url: &reqwest::Url,
    policy: &FetchPolicy,
    is_redirect: bool,
    started_loopback: bool,
) -> bool {
    let Some(host) = url.host_str() else {
        return false;
    };
    let lowered = host.to_ascii_lowercase();
    if url.scheme() == "http" {
        return policy.allow_loopback_http
            && is_loopback_host(&lowered)
            && (!is_redirect || started_loopback);
    }
    if url.scheme() != "https" || started_loopback || is_loopback_host(&lowered) {
        return false;
    }
    let allowed = if is_redirect {
        &policy.allowed_redirect_hosts
    } else {
        &policy.allowed_initial_hosts
    };
    allowed.iter().any(|h| h == &lowered)
}

struct ResolvedPackUrl {
    url: reqwest::Url,
    resolved_at: Instant,
}

/// Shared request-count and absolute-deadline budget enforced across all HTTP sends (initial
/// requests, redirect hops, retries, and assembly refetches) of a single delta download.
pub struct FetchBudget {
    remaining_requests: std::sync::atomic::AtomicUsize,
    deadline: tokio::time::Instant,
}

impl FetchBudget {
    pub fn new(policy: &FetchPolicy) -> Arc<Self> {
        Arc::new(Self {
            remaining_requests: std::sync::atomic::AtomicUsize::new(policy.max_range_requests),
            deadline: tokio::time::Instant::now() + policy.overall_timeout,
        })
    }

    pub fn deadline(&self) -> tokio::time::Instant {
        self.deadline
    }

    pub fn try_charge(&self) -> AppResult<()> {
        if tokio::time::Instant::now() >= self.deadline {
            return Err(invalid("Delta pack fetch exceeded overall time budget"));
        }
        let mut current = self.remaining_requests.load(Ordering::SeqCst);
        loop {
            let Some(next) = current.checked_sub(1) else {
                return Err(invalid(
                    "Delta pack fetch exceeded maximum HTTP request budget",
                ));
            };
            match self.remaining_requests.compare_exchange_weak(
                current,
                next,
                Ordering::SeqCst,
                Ordering::SeqCst,
            ) {
                Ok(_) => return Ok(()),
                Err(actual) => current = actual,
            }
        }
    }
}

/// Fetch all `ranges` from `pack_urls` (up to `MAX_CONCURRENT_RANGES` at a time), strictly
/// requiring HTTP `206` + exact `Content-Range` + exact pack total, verifying every chunk's
/// stored and decoded digests, and persisting verified ranges to `cache_dir/<pack>.cache`.
/// Enforces `policy` host allowlists (initial + redirects), shared request budget (charging every
/// HTTP send including redirects and retries), shared deadline, and immediate cancellation of
/// sibling tasks on first terminal failure.
#[allow(clippy::too_many_arguments)]
pub async fn fetch_ranges_into_cache(
    index: &ChunkIndex,
    pack_urls: &[PackUrl],
    ranges: &[PackRange],
    cache_dir: &Path,
    policy: &FetchPolicy,
    cancel: Arc<AtomicBool>,
    on_progress: Arc<dyn Fn(u64) + Send + Sync>,
) -> AppResult<()> {
    let budget = FetchBudget::new(policy);
    fetch_ranges_into_cache_for_with_budget(
        &index.packs,
        &index.chunks,
        pack_urls,
        ranges,
        cache_dir,
        policy,
        budget,
        cancel,
        on_progress,
    )
    .await
}

#[allow(clippy::too_many_arguments)]
pub async fn fetch_ranges_into_cache_for(
    packs: &[PackMeta],
    chunks: &[ChunkRecord],
    pack_urls: &[PackUrl],
    ranges: &[PackRange],
    cache_dir: &Path,
    policy: &FetchPolicy,
    cancel: Arc<AtomicBool>,
    on_progress: Arc<dyn Fn(u64) + Send + Sync>,
) -> AppResult<()> {
    let budget = FetchBudget::new(policy);
    fetch_ranges_into_cache_for_with_budget(
        packs,
        chunks,
        pack_urls,
        ranges,
        cache_dir,
        policy,
        budget,
        cancel,
        on_progress,
    )
    .await
}

#[allow(clippy::too_many_arguments)]
pub async fn fetch_ranges_into_cache_for_with_budget(
    packs: &[PackMeta],
    chunks: &[ChunkRecord],
    pack_urls: &[PackUrl],
    ranges: &[PackRange],
    cache_dir: &Path,
    policy: &FetchPolicy,
    budget: Arc<FetchBudget>,
    cancel: Arc<AtomicBool>,
    on_progress: Arc<dyn Fn(u64) + Send + Sync>,
) -> AppResult<()> {
    if ranges.is_empty() {
        return Ok(());
    }
    if ranges.len() > policy.max_range_requests {
        return Err(invalid(format!(
            "Delta update requires {} range requests, exceeding budget {}",
            ranges.len(),
            policy.max_range_requests
        )));
    }
    // Map pack name -> URL from feed and validate every initial host against `policy`.
    let url_map: HashMap<&str, &str> = pack_urls
        .iter()
        .map(|p| (p.name.as_str(), p.url.as_str()))
        .collect();
    let mut base_urls: Vec<reqwest::Url> = Vec::with_capacity(packs.len());
    for pack in packs {
        let raw = url_map
            .get(pack.name.as_str())
            .ok_or_else(|| invalid(format!("Feed is missing URL for pack {}", pack.name)))?;
        let parsed = reqwest::Url::parse(raw)
            .map_err(|e| invalid(format!("Invalid pack URL for {}: {e}", pack.name)))?;
        if !url_allowed_by_policy(&parsed, policy, false, false) {
            return Err(invalid(format!(
                "Pack URL host or scheme is not allowed for {}",
                pack.name
            )));
        }
        base_urls.push(parsed);
    }

    let verified_cache = Arc::new(VerifiedCacheDir::open_or_create(cache_dir)?);
    let client = reqwest::Client::builder()
        .redirect(reqwest::redirect::Policy::none())
        .connect_timeout(Duration::from_secs(15))
        .timeout(Duration::from_secs(60))
        .build()
        .map_err(|e| invalid(format!("Could not create HTTP client: {e}")))?;

    let resolved_cache: Arc<Vec<Mutex<Option<ResolvedPackUrl>>>> =
        Arc::new((0..packs.len()).map(|_| Mutex::new(None)).collect());
    let file_locks: Arc<Vec<Mutex<()>>> =
        Arc::new((0..packs.len()).map(|_| Mutex::new(())).collect());
    let sem = Arc::new(Semaphore::new(MAX_CONCURRENT_RANGES));
    let base_urls = Arc::new(base_urls);
    let packs_arc: Arc<[PackMeta]> = Arc::from(packs);
    let chunks_arc: Arc<[ChunkRecord]> = Arc::from(chunks);
    let policy_arc = Arc::new(policy.clone());
    let abort_flag = Arc::new(AtomicBool::new(false));
    let deadline = budget.deadline();

    let mut join_set = tokio::task::JoinSet::new();
    for range in ranges.iter().cloned() {
        let sem = sem.clone();
        let client = client.clone();
        let base_urls = base_urls.clone();
        let resolved_cache = resolved_cache.clone();
        let file_locks = file_locks.clone();
        let packs_arc = packs_arc.clone();
        let chunks_arc = chunks_arc.clone();
        let verified_cache = verified_cache.clone();
        let policy_arc = policy_arc.clone();
        let budget = budget.clone();
        let cancel = cancel.clone();
        let abort_flag = abort_flag.clone();
        let on_progress = on_progress.clone();

        join_set.spawn(async move {
            let _permit = tokio::time::timeout_at(deadline, sem.acquire())
                .await
                .map_err(|_| invalid("Delta pack fetch exceeded overall time budget"))?
                .map_err(|_| invalid("Range fetch semaphore closed"))?;
            let mut last_err = None;
            for attempt in 0..2 {
                if cancel.load(Ordering::SeqCst) {
                    return Err(invalid("Update download cancelled"));
                }
                if abort_flag.load(Ordering::SeqCst) {
                    return Err(invalid("Delta pack fetch aborted after sibling failure"));
                }
                match fetch_one_range(
                    &client,
                    &packs_arc[range.pack_index],
                    &chunks_arc,
                    &base_urls[range.pack_index],
                    &resolved_cache[range.pack_index],
                    &file_locks[range.pack_index],
                    &range,
                    &verified_cache,
                    &policy_arc,
                    &budget,
                    attempt > 0,
                    &cancel,
                    &abort_flag,
                    &on_progress,
                )
                .await
                {
                    Ok(()) => return Ok(()),
                    Err(err) => {
                        if cancel.load(Ordering::SeqCst) {
                            return Err(invalid("Update download cancelled"));
                        }
                        if abort_flag.load(Ordering::SeqCst)
                            || tokio::time::Instant::now() >= deadline
                        {
                            return Err(err);
                        }
                        last_err = Some(err);
                    }
                }
            }
            Err(last_err.unwrap_or_else(|| invalid("Range fetch failed")))
        });
    }

    loop {
        match tokio::time::timeout_at(deadline, join_set.join_next()).await {
            Err(_) => {
                abort_flag.store(true, Ordering::SeqCst);
                join_set.abort_all();
                return Err(invalid("Delta pack fetch exceeded overall time budget"));
            }
            Ok(None) => return Ok(()),
            Ok(Some(Ok(Ok(())))) => {}
            Ok(Some(Ok(Err(err)))) => {
                abort_flag.store(true, Ordering::SeqCst);
                join_set.abort_all();
                return Err(err);
            }
            Ok(Some(Err(join_err))) => {
                abort_flag.store(true, Ordering::SeqCst);
                join_set.abort_all();
                return Err(invalid(format!("Range fetch task failed: {join_err}")));
            }
        }
    }
}

#[allow(clippy::too_many_arguments)]
async fn fetch_one_range(
    client: &reqwest::Client,
    pack: &PackMeta,
    chunks: &[ChunkRecord],
    base_url: &reqwest::Url,
    resolved_slot: &Mutex<Option<ResolvedPackUrl>>,
    file_lock: &Mutex<()>,
    range: &PackRange,
    verified_cache: &VerifiedCacheDir,
    policy: &FetchPolicy,
    budget: &FetchBudget,
    force_resolve: bool,
    cancel: &AtomicBool,
    abort_flag: &AtomicBool,
    on_progress: &Arc<dyn Fn(u64) + Send + Sync>,
) -> AppResult<()> {
    let deadline = budget.deadline();
    let range_header = format!("bytes={}-{}", range.start, range.end_inclusive);
    let expected_len =
        usize::try_from(range.len()).map_err(|_| invalid("Range length overflows memory"))?;
    let started_loopback = base_url.scheme() == "http"
        && base_url
            .host_str()
            .is_some_and(|h| is_loopback_host(&h.to_ascii_lowercase()));

    // Check cached resolved redirect URL unless forced to re-resolve.
    let cached_url = if force_resolve {
        *resolved_slot.lock().await = None;
        None
    } else {
        let guard = resolved_slot.lock().await;
        guard
            .as_ref()
            .filter(|r| r.resolved_at.elapsed() < REDIRECT_TTL)
            .map(|r| r.url.clone())
    };

    let mut target_url = cached_url.clone().unwrap_or_else(|| base_url.clone());
    let mut retried_expired = false;

    let response = loop {
        let mut hops = 0usize;
        let mut current_url = target_url.clone();
        let resp = loop {
            if cancel.load(Ordering::SeqCst) {
                return Err(invalid("Update download cancelled"));
            }
            if abort_flag.load(Ordering::SeqCst) {
                return Err(invalid("Delta pack fetch aborted"));
            }
            budget.try_charge()?;
            let r = tokio::time::timeout_at(
                deadline,
                client
                    .get(current_url.clone())
                    .header(reqwest::header::RANGE, &range_header)
                    .send(),
            )
            .await
            .map_err(|_| invalid("Delta pack fetch exceeded overall time budget"))?
            .map_err(|e| invalid(format!("Pack range request failed: {e}")))?;
            if r.status().is_redirection() {
                hops += 1;
                if hops > MAX_REDIRECTS {
                    return Err(invalid("Too many redirects while fetching pack range"));
                }
                let loc = r
                    .headers()
                    .get(reqwest::header::LOCATION)
                    .and_then(|v| v.to_str().ok())
                    .ok_or_else(|| invalid("Redirect missing Location header"))?;
                let next = current_url
                    .join(loc)
                    .map_err(|e| invalid(format!("Invalid redirect URL: {e}")))?;
                if !url_allowed_by_policy(&next, policy, true, started_loopback) {
                    return Err(invalid("Redirect to disallowed scheme or host"));
                }
                current_url = next;
                continue;
            }
            break r;
        };

        // If a cached signed CDN URL expired (403), clear it and resolve from base_url once.
        if resp.status() == reqwest::StatusCode::FORBIDDEN
            && cached_url.is_some()
            && !retried_expired
        {
            *resolved_slot.lock().await = None;
            target_url = base_url.clone();
            retried_expired = true;
            continue;
        }

        if resp.status() != reqwest::StatusCode::PARTIAL_CONTENT {
            return Err(invalid(format!(
                "Pack server returned HTTP {} instead of 206 Partial Content",
                resp.status().as_u16()
            )));
        }

        // Cache the resolved CDN URL when a redirect occurred.
        if current_url != *base_url {
            *resolved_slot.lock().await = Some(ResolvedPackUrl {
                url: current_url,
                resolved_at: Instant::now(),
            });
        }
        break resp;
    };

    let cr_header = response
        .headers()
        .get(reqwest::header::CONTENT_RANGE)
        .and_then(|v| v.to_str().ok())
        .ok_or_else(|| invalid("206 response missing Content-Range header"))?;
    let Some((cr_start, cr_end, cr_total)) = parse_content_range(cr_header) else {
        return Err(invalid(format!(
            "Malformed Content-Range header: {cr_header}"
        )));
    };
    if cr_start != range.start || cr_end != range.end_inclusive || cr_total != pack.size {
        return Err(invalid(format!(
            "Content-Range {cr_header} does not match requested {range_header}/{}",
            pack.size
        )));
    }

    // Read strictly up to `expected_len` bytes, checking cancellation and overall deadline.
    let mut body = Vec::with_capacity(expected_len);
    let mut stream = response.bytes_stream();
    while let Some(part) = tokio::time::timeout_at(deadline, stream.next())
        .await
        .map_err(|_| invalid("Delta pack fetch exceeded overall time budget"))?
    {
        if cancel.load(Ordering::SeqCst) {
            return Err(invalid("Update download cancelled"));
        }
        if abort_flag.load(Ordering::SeqCst) {
            return Err(invalid("Delta pack fetch aborted"));
        }
        let bytes = part.map_err(|e| invalid(format!("Pack stream read failed: {e}")))?;
        if body.len().saturating_add(bytes.len()) > expected_len {
            return Err(invalid(
                "Pack range response exceeded declared Content-Range length",
            ));
        }
        body.extend_from_slice(&bytes);
        on_progress(bytes.len() as u64);
    }
    if body.len() != expected_len {
        return Err(invalid("Pack range response was truncated"));
    }

    // Verify EVERY chunk covered by this range before writing into the pack cache.
    for &cid in &range.chunk_indices {
        let chunk = &chunks[cid];
        let rel_start = usize::try_from(chunk.offset() - range.start)
            .map_err(|_| invalid("Chunk offset out of range"))?;
        let rel_end = rel_start
            .checked_add(chunk.stored_size() as usize)
            .ok_or_else(|| invalid("Chunk slice overflow"))?;
        let slice = body
            .get(rel_start..rel_end)
            .ok_or_else(|| invalid("Chunk outside fetched range body"))?;
        let _ = decompress_chunk_exact(
            slice,
            chunk.stored_sha256(),
            chunk.data_size(),
            chunk.data_sha256(),
        )?;
    }

    // Persist verified bytes at their exact pack offsets through the retained cache dir handle.
    let _guard = file_lock.lock().await;
    update_storage::fault("delta-cache-write")?;
    let mut cache_file = verified_cache.open_pack_rw(&pack.name)?;
    cache_file.seek(SeekFrom::Start(range.start))?;
    cache_file.write_all(&body)?;
    cache_file.sync_data()?;
    Ok(())
}

/// Ensure `folder` is a real directory (never a symlink/junction), creating it if `create`.
pub(crate) fn plain_folder(folder: &Path, create: bool) -> AppResult<()> {
    match fs::symlink_metadata(folder) {
        Ok(meta) if meta.file_type().is_dir() && !is_reparse_or_symlink(folder) => Ok(()),
        Ok(_) => Err(invalid(
            "Build folder holds a link or non-directory where a folder belongs",
        )),
        Err(err) if create && err.kind() == io::ErrorKind::NotFound => {
            fs::create_dir(folder)?;
            Ok(())
        }
        Err(err) => Err(err.into()),
    }
}

pub(crate) fn prepare_new_file_path(
    engine_dir: &Path,
    relative: &str,
    created_dirs: &mut HashSet<PathBuf>,
) -> AppResult<PathBuf> {
    if !engine_payload::safe_relative(Path::new(relative)) {
        return Err(invalid(format!("Unsafe relative path: {relative}")));
    }
    let rel_path = Path::new(relative);
    let parent = rel_path
        .parent()
        .ok_or_else(|| invalid("Engine file path has no parent"))?;
    let mut cur = engine_dir.to_path_buf();
    plain_folder(&cur, false)?;
    for comp in parent.components() {
        match comp {
            Component::Normal(name) => {
                cur.push(name);
                plain_folder(&cur, true)?;
                created_dirs.insert(cur.clone());
            }
            _ => return Err(invalid(format!("Unsafe path component in {relative}"))),
        }
    }
    Ok(engine_dir.join(relative))
}

pub(crate) fn apply_file_mode(path: &Path, mode: u32) -> AppResult<()> {
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        fs::set_permissions(path, fs::Permissions::from_mode(mode))?;
    }
    #[cfg(not(unix))]
    {
        let _ = (path, mode);
    }
    Ok(())
}

/// Clone `src_path` into a brand-new regular file at `dst_path` (using APFS `fclonefileat` on
/// macOS or `reflink_file` elsewhere), falling back to a size-bounded streaming copy that removes
/// any incomplete destination on error so callers can safely fall back to `create_new`.
pub(crate) fn clone_or_copy_into_new(
    src_path: &Path,
    dst_path: &Path,
    expected_size: u64,
) -> AppResult<()> {
    fn copy_bounded(src: &mut File, dst: &mut File, expected_size: u64) -> AppResult<()> {
        let mut bounded = src.take(expected_size.saturating_add(1));
        let copied = io::copy(&mut bounded, dst)?;
        if copied != expected_size {
            return Err(invalid("Local source file size changed during copy"));
        }
        Ok(())
    }

    #[cfg(target_os = "macos")]
    {
        use std::ffi::CString;
        use std::os::fd::{AsRawFd, FromRawFd, OwnedFd};
        use std::os::unix::ffi::OsStrExt;
        const CLONE_NOFOLLOW: u32 = 0x0001;

        let c_src = CString::new(src_path.as_os_str().as_bytes())
            .map_err(|_| invalid("Local source path contains NUL"))?;
        let src_fd = unsafe {
            libc::open(
                c_src.as_ptr(),
                libc::O_RDONLY | libc::O_NOFOLLOW | libc::O_CLOEXEC,
            )
        };
        if src_fd < 0 {
            return Err(io::Error::last_os_error().into());
        }
        let mut src = unsafe { File::from_raw_fd(src_fd) };
        let src_meta = src.metadata()?;
        if !src_meta.file_type().is_file() || src_meta.len() != expected_size {
            return Err(invalid(
                "Local source is not a regular file of the expected size",
            ));
        }

        let dst_parent = dst_path
            .parent()
            .ok_or_else(|| invalid("Destination file has no parent directory"))?;
        let dst_name = dst_path
            .file_name()
            .ok_or_else(|| invalid("Destination file has no filename"))?;
        let c_parent = CString::new(dst_parent.as_os_str().as_bytes())
            .map_err(|_| invalid("Destination parent contains NUL"))?;
        let c_name = CString::new(dst_name.as_bytes())
            .map_err(|_| invalid("Destination filename contains NUL"))?;
        let dir_fd_raw = unsafe {
            libc::open(
                c_parent.as_ptr(),
                libc::O_RDONLY | libc::O_DIRECTORY | libc::O_NOFOLLOW | libc::O_CLOEXEC,
            )
        };
        if dir_fd_raw < 0 {
            return Err(io::Error::last_os_error().into());
        }
        let dir_fd = unsafe { OwnedFd::from_raw_fd(dir_fd_raw) };

        // Genuine APFS CoW clone from verified source fd into verified destination directory fd.
        let rc = unsafe {
            libc::fclonefileat(
                src.as_raw_fd(),
                dir_fd.as_raw_fd(),
                c_name.as_ptr(),
                CLONE_NOFOLLOW,
            )
        };
        if rc == 0 {
            return Ok(());
        }
        let err = io::Error::last_os_error();
        let fallback_allowed = matches!(
            err.raw_os_error(),
            Some(libc::EXDEV | libc::ENOTSUP | libc::EOPNOTSUPP | libc::EINVAL)
        );
        if !fallback_allowed {
            return Err(err.into());
        }
        let dst_fd = unsafe {
            libc::openat(
                dir_fd.as_raw_fd(),
                c_name.as_ptr(),
                libc::O_WRONLY | libc::O_CREAT | libc::O_EXCL | libc::O_NOFOLLOW | libc::O_CLOEXEC,
                0o600 as libc::c_uint,
            )
        };
        if dst_fd < 0 {
            return Err(io::Error::last_os_error().into());
        }
        let mut dst = unsafe { File::from_raw_fd(dst_fd) };
        let copy_res = copy_bounded(&mut src, &mut dst, expected_size);
        drop(dst);
        if copy_res.is_err() {
            let _ = unsafe { libc::unlinkat(dir_fd.as_raw_fd(), c_name.as_ptr(), 0) };
        }
        copy_res
    }
    #[cfg(not(target_os = "macos"))]
    {
        if is_reparse_or_symlink(src_path) {
            return Err(invalid("Local source file is a link"));
        }
        let mut src = File::open(src_path)?;
        let src_meta = src.metadata()?;
        if !src_meta.file_type().is_file() || src_meta.len() != expected_size {
            return Err(invalid(
                "Local source is not a regular file of the expected size",
            ));
        }
        let mut dst = OpenOptions::new()
            .write(true)
            .create_new(true)
            .open(dst_path)?;
        // Try zero-copy reflink between verified open handles first; fall back to bounded copy
        // and clean up the created destination on any post-create error (including seek).
        let write_res: AppResult<()> = if reflink_copy::reflink_file(&src, &dst).is_ok() {
            Ok(())
        } else {
            src.seek(SeekFrom::Start(0))
                .map_err(AppError::from)
                .and_then(|_| copy_bounded(&mut src, &mut dst, expected_size))
        };
        drop(dst);
        if write_res.is_err() {
            let _ = fs::remove_file(dst_path);
        }
        write_res
    }
}

/// Assemble the target engine inside a fresh `build_engine_dir` from `inventory` (local read-only
/// sources) + `cache_dir` (fetched pack caches), verifying every chunk as read and hashing every
/// written file where it lies against `list`.
///
/// If a local source file changed or vanished since `scan_local_sources` and the needed chunk is
/// not yet in `cache_dir`, returns `Err(AssembleError::MissingLocalChunks(vec))` so the caller
/// can fetch just those chunks from the packs and retry assembly once.
#[derive(Debug)]
pub enum AssembleError {
    MissingLocalChunks(Vec<usize>),
    Other(AppError),
}

impl From<AppError> for AssembleError {
    fn from(value: AppError) -> Self {
        Self::Other(value)
    }
}

impl From<io::Error> for AssembleError {
    fn from(value: io::Error) -> Self {
        Self::Other(value.into())
    }
}

pub(crate) fn assemble_engine_dir(
    index: &ChunkIndex,
    list: &EngineFileList,
    inventory: &LocalInventory,
    cache_dir: &Path,
    build_engine_dir: &Path,
    cancel: &AtomicBool,
) -> Result<Vec<InstalledEngineFile>, AssembleError> {
    if build_engine_dir.exists() {
        fs::remove_dir_all(build_engine_dir)?;
    }
    fs::create_dir_all(build_engine_dir)?;
    let mut created_dirs = HashSet::new();
    created_dirs.insert(build_engine_dir.to_path_buf());

    let verified_cache = VerifiedCacheDir::open_existing(cache_dir).ok();
    let mut open_caches: HashMap<usize, File> = HashMap::new();
    let mut missing_from_changed_local: Vec<usize> = Vec::new();
    let mut written_files: Vec<InstalledEngineFile> = Vec::with_capacity(index.files.len());

    for (entry, listed) in index.files.iter().zip(&list.files) {
        if cancel.load(Ordering::SeqCst) {
            return Err(AssembleError::Other(invalid("Update download cancelled")));
        }
        update_storage::fault("delta-build-file")?;
        let dest = prepare_new_file_path(build_engine_dir, &entry.path, &mut created_dirs)?;

        // Fast path: clone/copy whole unchanged file from a verified local source, propagate
        // permission/durability errors, and re-hash where it lies to guard against a local file
        // that changed after scan.
        let mut built_whole = false;
        if let Some(src_path) = inventory.whole_files.get(&listed.sha256) {
            if clone_or_copy_into_new(src_path, &dest, listed.size).is_ok() {
                let whole_res = (|| -> AppResult<Option<(u64, String)>> {
                    apply_file_mode(&dest, entry.mode)?;
                    update_storage::sync_file(&dest)?;
                    let (size, sha) = engine_payload::sha256_file(&dest)?;
                    if size == listed.size && sha == listed.sha256 {
                        Ok(Some((size, sha)))
                    } else {
                        Ok(None)
                    }
                })();
                match whole_res {
                    Ok(Some((size, sha))) => {
                        written_files.push(InstalledEngineFile {
                            path: entry.path.clone(),
                            size,
                            sha256: sha,
                        });
                        built_whole = true;
                    }
                    Ok(None) => {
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

        // Chunk-by-chunk assembly into a brand-new regular file (`create_new`).
        let mut out = OpenOptions::new()
            .write(true)
            .create_new(true)
            .open(&dest)?;
        let mut file_missing = false;
        for &cid in &entry.chunks {
            let cidx = cid as usize;
            let chunk = &index.chunks[cidx];
            let mut wrote = false;

            // Try local chunk source first, re-hashing every byte read.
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
                // Fall back to fetched pack cache via verified directory handle.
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
        if size != listed.size || sha != listed.sha256 {
            return Err(AssembleError::Other(invalid(format!(
                "Rebuilt engine file {} does not match signed list",
                entry.path
            ))));
        }
        written_files.push(InstalledEngineFile {
            path: entry.path.clone(),
            size,
            sha256: sha,
        });
    }

    if !missing_from_changed_local.is_empty() {
        let _ = fs::remove_dir_all(build_engine_dir);
        return Err(AssembleError::MissingLocalChunks(
            missing_from_changed_local,
        ));
    }

    for dir in &created_dirs {
        update_storage::sync_dir(dir)?;
    }
    written_files.sort_by(|a, b| a.path.cmp(&b.path));
    updates::require_listed_files(&written_files, list)?;
    Ok(written_files)
}

pub(crate) struct DeltaProgressHooks<'a> {
    /// Invoked once missing pack ranges are planned: `(cached_pack_bytes, planned_range_bytes)`.
    pub on_planned: &'a mut (dyn FnMut(u64, u64) + Send),
    /// Invoked if a changed local source requires fetching extra pack ranges.
    pub on_extra_download: &'a mut (dyn FnMut(u64) + Send),
    /// Invoked right before `assemble_engine_dir` starts unpacking files on disk.
    pub on_assembling: &'a mut (dyn FnMut() + Send),
}

/// High-level end-to-end delta download & build helper used by both `updates::download_engine`
/// and `engine_manager::install_engine_for`:
/// 1. Validates the signed chunk index against `list`.
/// 2. Scans read-only local sources for unchanged files and chunks.
/// 3. Computes missing chunks (excluding chunks already verified in `cache_dir`), checks disk
///    space, plans merged ranges, and fetches missing ranges into `cache_dir`.
/// 4. Assembles `build_engine_dir` and verifies every file against `list` (with one automatic
///    pack fetch retry if a local source file changed mid-build).
#[allow(clippy::too_many_arguments)]
pub(crate) async fn download_and_build_delta_engine(
    index_compressed: &[u8],
    list: &EngineFileList,
    pack_urls: &[PackUrl],
    local_sources: &[LocalSource],
    cache_dir: &Path,
    build_engine_dir: &Path,
    unpacked_bytes: u64,
    policy: &FetchPolicy,
    cancel: Arc<AtomicBool>,
    on_progress: Arc<dyn Fn(u64) + Send + Sync>,
) -> AppResult<u64> {
    let mut on_planned = |_, _| {};
    let mut on_extra_download = |_| {};
    let mut on_assembling = || {};
    download_and_build_delta_engine_with(
        index_compressed,
        list,
        pack_urls,
        local_sources,
        cache_dir,
        build_engine_dir,
        unpacked_bytes,
        policy,
        cancel,
        DeltaProgressHooks {
            on_planned: &mut on_planned,
            on_extra_download: &mut on_extra_download,
            on_assembling: &mut on_assembling,
        },
        on_progress,
    )
    .await
}

#[allow(clippy::too_many_arguments)]
pub(crate) async fn download_and_build_delta_engine_with(
    index_compressed: &[u8],
    list: &EngineFileList,
    pack_urls: &[PackUrl],
    local_sources: &[LocalSource],
    cache_dir: &Path,
    build_engine_dir: &Path,
    unpacked_bytes: u64,
    policy: &FetchPolicy,
    cancel: Arc<AtomicBool>,
    hooks: DeltaProgressHooks<'_>,
    on_progress: Arc<dyn Fn(u64) + Send + Sync>,
) -> AppResult<u64> {
    let index = parse_and_verify_index(index_compressed, list)?;
    let inventory = scan_local_sources(local_sources, &index, list, &cancel)?;

    let mut needed_set: HashSet<usize> = HashSet::new();
    for (entry, listed) in index.files.iter().zip(&list.files) {
        if inventory.whole_files.contains_key(&listed.sha256) {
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
    let missing = missing_from_cache(&index, cache_dir, &needed);
    let missing_set: HashSet<usize> = missing.iter().copied().collect();
    let cached_stored_bytes: u64 = needed
        .iter()
        .filter(|cid| !missing_set.contains(cid))
        .map(|&cid| index.chunks[cid].stored_size())
        .sum();
    let missing_stored_bytes: u64 = missing
        .iter()
        .map(|&cid| index.chunks[cid].stored_size())
        .sum();

    let space_root = build_engine_dir.parent().unwrap_or(cache_dir);
    fs::create_dir_all(space_root)?;
    let required_space = missing_stored_bytes
        .checked_add(unpacked_bytes)
        .and_then(|s| s.checked_add(SPACE_MARGIN_BYTES))
        .ok_or_else(|| invalid("Delta engine space estimate overflow"))?;
    if engine_payload::free_space(space_root)? < required_space {
        return Err(invalid(
            "Not enough free disk space to build the delta engine update",
        ));
    }

    let ranges = plan_ranges(&index, &missing);
    let fetched_bytes: u64 = ranges.iter().map(PackRange::len).sum();
    (hooks.on_planned)(cached_stored_bytes, fetched_bytes);
    let budget = FetchBudget::new(policy);
    fetch_ranges_into_cache_for_with_budget(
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

    (hooks.on_assembling)();
    match assemble_engine_dir(
        &index,
        list,
        &inventory,
        cache_dir,
        build_engine_dir,
        &cancel,
    ) {
        Ok(_) => Ok(fetched_bytes),
        Err(AssembleError::MissingLocalChunks(extra_missing)) => {
            // A local engine changed between scan and read: fetch only the affected chunks from
            // the packs under the SAME shared request budget and deadline, then reassemble once.
            let extra_ranges = plan_ranges(&index, &extra_missing);
            let extra_bytes: u64 = extra_ranges.iter().map(PackRange::len).sum();
            (hooks.on_extra_download)(extra_bytes);
            fetch_ranges_into_cache_for_with_budget(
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
            (hooks.on_assembling)();
            assemble_engine_dir(
                &index,
                list,
                &inventory,
                cache_dir,
                build_engine_dir,
                &cancel,
            )
            .map_err(|e| match e {
                AssembleError::Other(err) => err,
                AssembleError::MissingLocalChunks(_) => {
                    invalid("Delta engine assembly still missing chunks after refetch")
                }
            })?;
            Ok(fetched_bytes.saturating_add(extra_bytes))
        }
        Err(AssembleError::Other(err)) => Err(err),
    }
}

/// Adopt a previously built `build_engine_dir` into the staging folder `staging_engine_dir` by
/// renaming it, syncing every file and directory, validating indexed Unix modes (when provided),
/// and re-hashing every single file where it lies.
pub(crate) fn adopt_built_engine(
    build_engine_dir: &Path,
    staging_engine_dir: &Path,
    list: &EngineFileList,
    index: Option<&ChunkIndex>,
) -> AppResult<Vec<InstalledEngineFile>> {
    update_storage::fault("delta-adopt-rename")?;
    if !build_engine_dir.is_dir() || is_reparse_or_symlink(build_engine_dir) {
        return Err(invalid("Built delta engine folder is missing or invalid"));
    }
    let expected_modes: Option<HashMap<&str, u32>> = index.map(|idx| {
        idx.files
            .iter()
            .map(|f| (f.path.as_str(), f.mode))
            .collect()
    });
    fs::rename(build_engine_dir, staging_engine_dir)?;
    let mut files = Vec::new();
    let mut raw_paths = Vec::new();
    collect_strict_plain_files(staging_engine_dir, &mut raw_paths)?;
    let mut dirs_to_sync: HashSet<PathBuf> = HashSet::from([staging_engine_dir.to_path_buf()]);
    for full in raw_paths {
        let rel = full
            .strip_prefix(staging_engine_dir)
            .map_err(|_| invalid("Staged engine file escaped staging root"))?;
        let relative = engine_payload::canonical_relative_path(rel);
        if let Some(parent) = full.parent() {
            let mut cur = parent.to_path_buf();
            while cur.starts_with(staging_engine_dir) && dirs_to_sync.insert(cur.clone()) {
                let Some(up) = cur.parent() else {
                    break;
                };
                cur = up.to_path_buf();
            }
        }
        #[cfg(unix)]
        if let Some(modes) = expected_modes.as_ref() {
            use std::os::unix::fs::PermissionsExt;
            let expected_mode = modes.get(relative.as_str()).copied().ok_or_else(|| {
                invalid(format!(
                    "Adopted engine file missing from index: {relative}"
                ))
            })?;
            let actual_mode = fs::symlink_metadata(&full)?.permissions().mode() & 0o777;
            if actual_mode != expected_mode {
                return Err(invalid(format!(
                    "Adopted engine file mode mismatch for {relative} (got {actual_mode:o}, expected {expected_mode:o})"
                )));
            }
        }
        #[cfg(not(unix))]
        let _ = &expected_modes;
        update_storage::sync_file(&full)?;
        let (size, sha256) = engine_payload::sha256_file(&full)?;
        files.push(InstalledEngineFile {
            path: relative,
            size,
            sha256,
        });
    }
    for dir in &dirs_to_sync {
        update_storage::sync_dir(dir)?;
    }
    files.sort_by(|a, b| a.path.cmp(&b.path));
    updates::require_listed_files(&files, list)?;
    Ok(files)
}

#[cfg(test)]
mod tests;
