use std::{
    collections::HashMap,
    fs,
    net::SocketAddr,
    path::{Path, PathBuf},
    sync::{
        atomic::{AtomicBool, AtomicUsize, Ordering},
        Arc, Mutex,
    },
};

use axum::{
    extract::State,
    http::{header, HeaderMap, StatusCode},
    response::IntoResponse,
    routing::get,
    Router,
};
use serde_json::json;

use super::*;
use crate::engine_files::EngineFileList;

fn make_deterministic_bytes(seed: u8, len: usize) -> Vec<u8> {
    let mut out = Vec::with_capacity(len);
    let mut state: u64 = 0x9e37_79b9_7f4a_7c15 ^ u64::from(seed);
    for _ in 0..len {
        state ^= state << 13;
        state ^= state >> 7;
        state ^= state << 17;
        out.push((state & 0xff) as u8);
    }
    out
}

/// Write an engine directory and matching unsigned `engine-files.json`, returning
/// `(list_path, EngineFileList)`.
fn write_engine_fixture(
    root: &Path,
    engine_id: &str,
    version: &str,
    files: &[(&str, &[u8], bool)],
) -> (PathBuf, PathBuf, EngineFileList) {
    let engine_dir = root.join("engine");
    fs::create_dir_all(&engine_dir).unwrap();
    let mut entries = Vec::new();
    for &(rel, bytes, exec) in files {
        let path = engine_dir.join(rel);
        if let Some(parent) = path.parent() {
            fs::create_dir_all(parent).unwrap();
        }
        fs::write(&path, bytes).unwrap();
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            let mode = if exec { 0o755 } else { 0o644 };
            fs::set_permissions(&path, fs::Permissions::from_mode(mode)).unwrap();
        }
        #[cfg(not(unix))]
        let _ = exec;
        entries.push(json!({
            "path": rel,
            "size": bytes.len() as u64,
            "sha256": hex_sha256(bytes),
        }));
    }
    entries.sort_by(|a, b| a["path"].as_str().cmp(&b["path"].as_str()));
    let doc = json!({
        "schema_version": 1,
        "engine_id": engine_id,
        "version": version,
        "os": std::env::consts::OS,
        "arch": "x86_64",
        "backend": "CPU",
        "protocol_version": PROTOCOL_VERSION,
        "parts": [{
            "filename": "engine.tar.gz.part-001",
            "size": 1234,
            "sha256": "0".repeat(64),
        }],
        "files": entries,
    });
    let list_bytes = serde_json::to_vec_pretty(&doc).unwrap();
    let list_path = root.join("engine.engine-files.json");
    fs::write(&list_path, &list_bytes).unwrap();
    let list = EngineFileList::parse_unsigned(&list_bytes).unwrap();
    (engine_dir, list_path, list)
}

fn encode_index(index: &ChunkIndex) -> Vec<u8> {
    let raw = serde_json::to_vec(index).unwrap();
    zstd::bulk::compress(&raw, 3).unwrap()
}

fn build_small_store(root: &Path) -> (PathBuf, PathBuf, EngineFileList, BuiltChunkStore) {
    let a = make_deterministic_bytes(1, 180 * 1024);
    let mut b = a.clone();
    // Keep most chunks shared with `a`, mutate tail.
    b.extend_from_slice(&make_deterministic_bytes(2, 48 * 1024));
    let c = b"hello executable worker\n".to_vec();
    let (engine_dir, list_path, list) = write_engine_fixture(
        root,
        "engine-070-linux-x86_64-cpu",
        "0.7.0-beta",
        &[
            (updates::worker_executable_name(), &c, true),
            ("lib/weights_a.bin", &a, false),
            ("lib/weights_b.bin", &b, false),
            ("lib/empty.txt", b"", false),
        ],
    );
    let out_dir = root.join("out");
    let built = build_chunk_store(
        &engine_dir,
        &list_path,
        &out_dir,
        "LocalSR-test",
        ChunkingParams::default(),
        3,
        120 * 1024, // Force multi-pack rollover.
    )
    .unwrap();
    (engine_dir, list_path, list, built)
}

#[test]
fn build_and_verify_chunk_store_round_trip_with_dedup_and_multi_pack() {
    let tmp = tempfile::tempdir().unwrap();
    let (_engine_dir, list_path, list, built) = build_small_store(tmp.path());
    assert!(
        built.index.packs.len() >= 2,
        "expected multi-pack rollover, got {}",
        built.index.packs.len()
    );
    // Deduplication: `weights_b` shares chunks with `weights_a`.
    let total_refs: usize = built.index.files.iter().map(|f| f.chunks.len()).sum();
    assert!(
        built.index.chunks.len() < total_refs,
        "expected deduplicated chunks ({} < {total_refs})",
        built.index.chunks.len()
    );
    let empty_entry = built
        .index
        .files
        .iter()
        .find(|f| f.path == "lib/empty.txt")
        .unwrap();
    assert!(empty_entry.chunks.is_empty());
    #[cfg(unix)]
    {
        let worker_entry = built
            .index
            .files
            .iter()
            .find(|f| f.path == updates::worker_executable_name())
            .unwrap();
        assert_eq!(worker_entry.mode, 0o755);
        let data_entry = built
            .index
            .files
            .iter()
            .find(|f| f.path == "lib/weights_a.bin")
            .unwrap();
        assert_eq!(data_entry.mode, 0o644);
    }

    let compressed = fs::read(&built.index_path).unwrap();
    let parsed = parse_and_verify_index(&compressed, &list).unwrap();
    assert_eq!(parsed, built.index);

    let verified = verify_chunk_store_files(
        &built.index_path,
        &list_path,
        tmp.path().join("out").as_path(),
    )
    .unwrap();
    assert_eq!(verified.chunks.len(), built.index.chunks.len());

    // Corrupting one byte in pack-0001 must fail verification.
    let mut pack0 = fs::read(&built.pack_paths[0]).unwrap();
    pack0[0] ^= 0xff;
    fs::write(&built.pack_paths[0], &pack0).unwrap();
    assert!(verify_chunk_store_files(
        &built.index_path,
        &list_path,
        tmp.path().join("out").as_path()
    )
    .is_err());
}

#[cfg(unix)]
#[test]
fn build_chunks_a_link_inside_the_engine_as_its_target_and_refuses_one_leaving_it() {
    use std::os::unix::fs::{symlink, PermissionsExt};

    // PyInstaller on Linux links `_internal/libfoo.so` to `_internal/foo.libs/libfoo.so`;
    // the engine payload archives the link as that file, so the chunk store must too.
    let tmp = tempfile::tempdir().unwrap();
    let library = make_deterministic_bytes(7, 96 * 1024);
    let worker = b"worker\n".to_vec();
    let (engine_dir, list_path, list) = write_engine_fixture(
        tmp.path(),
        "engine-070-linux-x86_64-cpu",
        "0.7.0-beta",
        &[
            (updates::worker_executable_name(), &worker, true),
            ("_internal/av.libs/libSvtAv1Enc.so.4", &library, true),
            ("_internal/libSvtAv1Enc.so.4", &library, true),
        ],
    );
    let link = engine_dir.join("_internal/libSvtAv1Enc.so.4");
    fs::remove_file(&link).unwrap();
    symlink("av.libs/libSvtAv1Enc.so.4", &link).unwrap();
    let out_dir = tmp.path().join("out");
    let built = build_chunk_store(
        &engine_dir,
        &list_path,
        &out_dir,
        "LocalSR-test",
        ChunkingParams::default(),
        3,
        120 * 1024,
    )
    .unwrap();
    let entry = |path: &str| built.index.files.iter().find(|f| f.path == path).unwrap();
    let linked = entry("_internal/libSvtAv1Enc.so.4");
    let real = entry("_internal/av.libs/libSvtAv1Enc.so.4");
    assert_eq!(linked.chunks, real.chunks);
    assert_eq!(linked.mode, 0o755);
    let compressed = fs::read(&built.index_path).unwrap();
    assert_eq!(
        parse_and_verify_index(&compressed, &list).unwrap(),
        built.index
    );
    verify_chunk_store_files(&built.index_path, &list_path, &out_dir).unwrap();

    // A link to a file outside the engine is still refused, even with matching bytes.
    let outside = tmp.path().join("outside.so");
    fs::write(&outside, &library).unwrap();
    fs::set_permissions(&outside, fs::Permissions::from_mode(0o755)).unwrap();
    fs::remove_file(&link).unwrap();
    symlink(&outside, &link).unwrap();
    let error = build_chunk_store(
        &engine_dir,
        &list_path,
        &tmp.path().join("out2"),
        "LocalSR-test",
        ChunkingParams::default(),
        3,
        120 * 1024,
    )
    .unwrap_err();
    assert!(
        error.to_string().contains("not a plain regular file"),
        "{error}"
    );
}

#[test]
fn index_validation_enforces_every_schema_binding_and_bounds_rule() {
    let tmp = tempfile::tempdir().unwrap();
    let (_engine_dir, _list_path, list, built) = build_small_store(tmp.path());
    let base = built.index;

    // 1. Schema version
    let mut bad = base.clone();
    bad.schema_version = 99;
    assert!(parse_and_verify_index(&encode_index(&bad), &list).is_err());

    // 2. Compression algorithm
    let mut bad = base.clone();
    bad.compression = "gzip".into();
    assert!(parse_and_verify_index(&encode_index(&bad), &list).is_err());

    // 3. Engine identity mismatch (engine_id, version, os, arch, backend, protocol_version)
    let mut bad = base.clone();
    bad.engine_id = "other-engine".into();
    assert!(parse_and_verify_index(&encode_index(&bad), &list).is_err());
    let mut bad = base.clone();
    bad.protocol_version += 1;
    assert!(parse_and_verify_index(&encode_index(&bad), &list).is_err());

    // 4. File list digest binding
    let mut bad = base.clone();
    bad.file_list_sha256 = "a".repeat(64);
    assert!(parse_and_verify_index(&encode_index(&bad), &list).is_err());

    // 5. Chunking parameter bounds
    for bad_params in [
        ChunkingParams {
            algorithm: "rabin".into(),
            ..ChunkingParams::default()
        },
        ChunkingParams {
            min: 1024,
            ..ChunkingParams::default()
        },
        ChunkingParams {
            min: DEFAULT_AVG_CHUNK,
            ..ChunkingParams::default()
        },
        ChunkingParams {
            avg: 8 * 1024,
            min: 4 * 1024,
            max: 64 * 1024,
            algorithm: CHUNKING_ALGORITHM.into(),
        },
        ChunkingParams {
            avg: 2 * 1024 * 1024,
            min: 64 * 1024,
            max: 4 * 1024 * 1024,
            algorithm: CHUNKING_ALGORITHM.into(),
        },
        ChunkingParams {
            max: DEFAULT_AVG_CHUNK,
            ..ChunkingParams::default()
        },
        ChunkingParams {
            max: MAX_ACCEPTED_MAX_CHUNK + 1,
            ..ChunkingParams::default()
        },
    ] {
        let mut bad = base.clone();
        bad.chunking = bad_params;
        assert!(parse_and_verify_index(&encode_index(&bad), &list).is_err());
    }

    // 6. Pack bounds & names
    let mut bad = base.clone();
    bad.packs[0].size = MAX_PACK_BYTES + 1;
    assert!(parse_and_verify_index(&encode_index(&bad), &list).is_err());
    let mut bad = base.clone();
    bad.packs[0].name = "../escape.pack".into();
    assert!(parse_and_verify_index(&encode_index(&bad), &list).is_err());

    // 7. Chunk pack bounds, pack index, stored overhead, invalid sha256
    let mut bad = base.clone();
    bad.chunks[0].2 = 99;
    assert!(parse_and_verify_index(&encode_index(&bad), &list).is_err());
    let mut bad = base.clone();
    bad.chunks[0].3 = bad.packs[bad.chunks[0].pack_index()].size;
    assert!(parse_and_verify_index(&encode_index(&bad), &list).is_err());
    let mut bad = base.clone();
    bad.chunks[0].4 = bad.chunks[0].1 + MAX_STORED_OVERHEAD + 1;
    assert!(parse_and_verify_index(&encode_index(&bad), &list).is_err());
    let mut bad = base.clone();
    bad.chunks[0].0 = "NOTHEX".into();
    assert!(parse_and_verify_index(&encode_index(&bad), &list).is_err());

    // 8. File mode, chunk index out of range, file total size mismatch
    let mut bad = base.clone();
    bad.files[0].mode = 0o777;
    assert!(parse_and_verify_index(&encode_index(&bad), &list).is_err());
    let mut bad = base.clone();
    bad.files[0].chunks.push(999_999);
    assert!(parse_and_verify_index(&encode_index(&bad), &list).is_err());
    let mut bad = base.clone();
    bad.files[1].chunks.pop();
    assert!(parse_and_verify_index(&encode_index(&bad), &list).is_err());

    // 9. Empty and decompressed-overflow streams
    assert!(parse_and_verify_index(&[], &list).is_err());
    let bomb = zstd::bulk::compress(&vec![0u8; 4096], 3).unwrap();
    assert!(decompress_zstd_bounded(&bomb, 1024).is_err());
}

#[test]
fn filesystem_alias_checker_rejects_case_nfd_and_file_dir_collisions() {
    assert!(check_no_filesystem_aliases(["a/b.txt", "a/c.txt"]).is_ok());
    // Parent dir case collision
    assert!(check_no_filesystem_aliases(["Data/a.txt", "data/b.txt"]).is_err());
    // File case collision
    assert!(check_no_filesystem_aliases(["lib/Foo.so", "lib/foo.so"]).is_err());
    // Unicode NFC vs NFD parent directory collision (`café`)
    assert!(check_no_filesystem_aliases(["caf\u{00e9}/a.txt", "cafe\u{0301}/b.txt"]).is_err());
    // File vs directory collision
    assert!(check_no_filesystem_aliases(["lib/data", "lib/Data/inner.bin"]).is_err());
    assert!(check_no_filesystem_aliases(["lib/Data/inner.bin", "lib/data"]).is_err());
}

#[test]
fn range_planner_dedups_merges_small_gaps_splits_large_gaps_and_caps_request_count() {
    let sha = "1".repeat(64);
    let make_chunk =
        |offset: u64, stored: u64| ChunkRecord(sha.clone(), stored, 0, offset, stored, sha.clone());
    let index = ChunkIndex {
        schema_version: 1,
        engine_id: "e".into(),
        version: "0.7.0".into(),
        os: "linux".into(),
        arch: "x86_64".into(),
        backend: "CPU".into(),
        protocol_version: PROTOCOL_VERSION,
        file_list_sha256: sha.clone(),
        chunking: ChunkingParams::default(),
        compression: COMPRESSION_ZSTD.into(),
        packs: vec![PackMeta {
            name: "p-0001".into(),
            size: 100 * 1024 * 1024,
        }],
        chunks: vec![
            make_chunk(0, 1000),
            make_chunk(1000 + 8_000, 1000), // gap 8 KiB (< 16 KiB) -> merges with #0
            make_chunk(100_000, 1000),      // gap ~90 KiB (>= 16 KiB) -> separate range
        ],
        files: vec![],
    };

    // Pass duplicate and unsorted indices.
    let ranges = plan_ranges(&index, &[2, 0, 1, 0, 2]);
    assert_eq!(ranges.len(), 2);
    assert_eq!(ranges[0].start, 0);
    assert_eq!(ranges[0].end_inclusive, 9999);
    assert_eq!(ranges[0].chunk_indices, vec![0, 1]);
    assert_eq!(ranges[1].start, 100_000);
    assert_eq!(ranges[1].end_inclusive, 100_999);
    assert_eq!(ranges[1].chunk_indices, vec![2]);

    // Exceeding MAX_RANGE_REQUESTS escalates merge gap so total requests stay <= MAX_RANGE_REQUESTS.
    let many_chunks: Vec<ChunkRecord> = (0..2_500u64)
        .map(|i| make_chunk(i * 20_000, 1000)) // 19 KiB gaps (> 16 KiB)
        .collect();
    let big_index = ChunkIndex {
        chunks: many_chunks,
        ..index
    };
    let all_ids: Vec<usize> = (0..2_500).collect();
    let capped = plan_ranges(&big_index, &all_ids);
    assert!(
        capped.len() <= MAX_RANGE_REQUESTS,
        "expected <= {MAX_RANGE_REQUESTS}, got {}",
        capped.len()
    );
}

#[derive(Clone)]
struct PackServerState {
    packs: Arc<HashMap<String, Vec<u8>>>,
    mode: Arc<Mutex<ServerMode>>,
    requests: Arc<AtomicUsize>,
    redirect_hits: Arc<AtomicUsize>,
}

#[derive(Clone, Debug)]
enum ServerMode {
    Normal,
    IgnoreRangeReturn200,
    WrongContentRange,
    TruncateBody,
    CorruptOnceThenGood { corrupted: bool },
    AlwaysCorrupt,
    RedirectWithOne403 { expired_once: bool },
}

async fn handle_pack(
    State(state): State<PackServerState>,
    axum::extract::Path(name): axum::extract::Path<String>,
    headers: HeaderMap,
) -> impl IntoResponse {
    state.requests.fetch_add(1, Ordering::SeqCst);
    let Some(bytes) = state.packs.get(&name) else {
        return (StatusCode::NOT_FOUND, HeaderMap::new(), Vec::new());
    };
    let mut mode_guard = state.mode.lock().unwrap();
    if let ServerMode::RedirectWithOne403 { .. } = *mode_guard {
        let mut resp_headers = HeaderMap::new();
        resp_headers.insert(header::LOCATION, format!("/cdn/{name}").parse().unwrap());
        return (StatusCode::FOUND, resp_headers, Vec::new());
    }
    serve_range_bytes(bytes, &headers, &mut mode_guard)
}

async fn handle_cdn_pack(
    State(state): State<PackServerState>,
    axum::extract::Path(name): axum::extract::Path<String>,
    headers: HeaderMap,
) -> impl IntoResponse {
    state.redirect_hits.fetch_add(1, Ordering::SeqCst);
    let Some(bytes) = state.packs.get(&name) else {
        return (StatusCode::NOT_FOUND, HeaderMap::new(), Vec::new());
    };
    let mut mode_guard = state.mode.lock().unwrap();
    if let ServerMode::RedirectWithOne403 { expired_once } = &mut *mode_guard {
        if !*expired_once {
            *expired_once = true;
            return (StatusCode::FORBIDDEN, HeaderMap::new(), Vec::new());
        }
    }
    serve_range_bytes(bytes, &headers, &mut mode_guard)
}

fn serve_range_bytes(
    bytes: &[u8],
    headers: &HeaderMap,
    mode: &mut ServerMode,
) -> (StatusCode, HeaderMap, Vec<u8>) {
    let total = bytes.len() as u64;
    if matches!(mode, ServerMode::IgnoreRangeReturn200) {
        return (StatusCode::OK, HeaderMap::new(), bytes.to_vec());
    }
    let Some(range_val) = headers.get(header::RANGE).and_then(|v| v.to_str().ok()) else {
        return (StatusCode::BAD_REQUEST, HeaderMap::new(), Vec::new());
    };
    let Some(span) = range_val.strip_prefix("bytes=") else {
        return (StatusCode::BAD_REQUEST, HeaderMap::new(), Vec::new());
    };
    let (s, e) = span.split_once('-').unwrap();
    let start: usize = s.parse().unwrap();
    let end: usize = e.parse().unwrap();
    let mut slice = bytes[start..=end].to_vec();
    let mut resp_headers = HeaderMap::new();

    match mode {
        ServerMode::WrongContentRange => {
            resp_headers.insert(
                header::CONTENT_RANGE,
                format!("bytes {start}-{end}/{}", total + 1)
                    .parse()
                    .unwrap(),
            );
        }
        ServerMode::TruncateBody => {
            resp_headers.insert(
                header::CONTENT_RANGE,
                format!("bytes {start}-{end}/{total}").parse().unwrap(),
            );
            slice.pop();
        }
        ServerMode::CorruptOnceThenGood { corrupted } => {
            resp_headers.insert(
                header::CONTENT_RANGE,
                format!("bytes {start}-{end}/{total}").parse().unwrap(),
            );
            if !*corrupted {
                *corrupted = true;
                slice[0] ^= 0xff;
            }
        }
        ServerMode::AlwaysCorrupt => {
            resp_headers.insert(
                header::CONTENT_RANGE,
                format!("bytes {start}-{end}/{total}").parse().unwrap(),
            );
            slice[0] ^= 0xff;
        }
        ServerMode::Normal
        | ServerMode::IgnoreRangeReturn200
        | ServerMode::RedirectWithOne403 { .. } => {
            resp_headers.insert(
                header::CONTENT_RANGE,
                format!("bytes {start}-{end}/{total}").parse().unwrap(),
            );
        }
    }
    (StatusCode::PARTIAL_CONTENT, resp_headers, slice)
}

async fn start_pack_server(
    built: &BuiltChunkStore,
    mode: ServerMode,
) -> (SocketAddr, PackServerState) {
    let mut map = HashMap::new();
    for (meta, path) in built.index.packs.iter().zip(&built.pack_paths) {
        map.insert(meta.name.clone(), fs::read(path).unwrap());
    }
    let state = PackServerState {
        packs: Arc::new(map),
        mode: Arc::new(Mutex::new(mode)),
        requests: Arc::new(AtomicUsize::new(0)),
        redirect_hits: Arc::new(AtomicUsize::new(0)),
    };
    let app = Router::new()
        .route("/packs/{name}", get(handle_pack))
        .route("/cdn/{name}", get(handle_cdn_pack))
        .with_state(state.clone());
    let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let addr = listener.local_addr().unwrap();
    tokio::spawn(async move {
        axum::serve(listener, app).await.unwrap();
    });
    (addr, state)
}

fn pack_urls_for(addr: SocketAddr, built: &BuiltChunkStore) -> Vec<PackUrl> {
    built
        .index
        .packs
        .iter()
        .map(|p| PackUrl {
            name: p.name.clone(),
            url: format!("http://{addr}/packs/{}", p.name),
        })
        .collect()
}

#[tokio::test]
async fn delta_download_reuses_local_files_and_chunks_and_adopts_verified_engine() {
    let tmp = tempfile::tempdir().unwrap();
    // Old installed engine shares `weights_a.bin` identically and 80% of `weights_b.bin`.
    let a = make_deterministic_bytes(1, 180 * 1024);
    let mut b_old = a.clone();
    b_old.extend_from_slice(&make_deterministic_bytes(9, 48 * 1024));
    let mut b_new = a.clone();
    b_new.extend_from_slice(&make_deterministic_bytes(2, 48 * 1024));
    let worker_old = b"old worker\n".to_vec();
    let worker_new = b"new worker\n".to_vec();

    let old_root = tmp.path().join("old");
    let (old_dir, _old_list_path, old_list) = write_engine_fixture(
        &old_root,
        "engine-064-linux-x86_64-cpu",
        "0.6.4-beta",
        &[
            (updates::worker_executable_name(), &worker_old, true),
            ("lib/weights_a.bin", &a, false),
            ("lib/weights_b.bin", &b_old, false),
        ],
    );

    let new_root = tmp.path().join("new");
    let (_new_dir, new_list_path, new_list) = write_engine_fixture(
        &new_root,
        "engine-070-linux-x86_64-cpu",
        "0.7.0-beta",
        &[
            (updates::worker_executable_name(), &worker_new, true),
            ("lib/weights_a.bin", &a, false),
            ("lib/weights_b.bin", &b_new, false),
            ("lib/empty.txt", b"", false),
        ],
    );
    let built = build_chunk_store(
        &new_root.join("engine"),
        &new_list_path,
        &tmp.path().join("packs"),
        "LocalSR-070",
        ChunkingParams::default(),
        3,
        DEFAULT_PACK_TARGET_BYTES,
    )
    .unwrap();
    let total_pack_bytes: u64 = built.index.packs.iter().map(|p| p.size).sum();

    let (addr, _server) = start_pack_server(&built, ServerMode::Normal).await;
    let urls = pack_urls_for(addr, &built);
    let index_zst = fs::read(&built.index_path).unwrap();
    let cache_dir = tmp.path().join("cache");
    let build_dir = tmp.path().join("build/engine");
    let staging_dir = tmp.path().join("staging/engine");
    fs::create_dir_all(staging_dir.parent().unwrap()).unwrap();
    let progress = Arc::new(AtomicUsize::new(0));
    let progress_cb = progress.clone();

    let policy = FetchPolicy::loopback_test();
    let fetched = download_and_build_delta_engine(
        &index_zst,
        &new_list,
        &urls,
        &[LocalSource {
            engine_dir: old_dir.clone(),
            signed_list: Some(old_list),
        }],
        &cache_dir,
        &build_dir,
        new_list.files.iter().map(|f| f.size).sum(),
        &policy,
        Arc::new(AtomicBool::new(false)),
        Arc::new(move |n| {
            progress_cb.fetch_add(n as usize, Ordering::SeqCst);
        }),
    )
    .await
    .unwrap();

    // Local reuse must fetch substantially less than the full pack size.
    assert!(
        fetched < total_pack_bytes / 2,
        "expected < half of {total_pack_bytes}, fetched {fetched}"
    );
    assert!(progress.load(Ordering::SeqCst) > 0);

    // Adopt built engine into staging and confirm exact files & executable mode.
    let adopted =
        adopt_built_engine(&build_dir, &staging_dir, &new_list, Some(&built.index)).unwrap();
    assert_eq!(adopted, new_list.files);
    assert!(!build_dir.exists());
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        let wmode = fs::metadata(staging_dir.join(updates::worker_executable_name()))
            .unwrap()
            .permissions()
            .mode();
        assert_eq!(wmode & 0o777, 0o755);
        let dmode = fs::metadata(staging_dir.join("lib/weights_a.bin"))
            .unwrap()
            .permissions()
            .mode();
        assert_eq!(dmode & 0o777, 0o644);
    }

    // Re-running against warm cache with no local sources should issue zero HTTP requests.
    let build_dir2 = tmp.path().join("build2/engine");
    let (addr2, server2) = start_pack_server(&built, ServerMode::Normal).await;
    let urls2 = pack_urls_for(addr2, &built);
    // Warm the entire cache first, then run again and confirm 0 requests.
    download_and_build_delta_engine(
        &index_zst,
        &new_list,
        &urls2,
        &[],
        &cache_dir,
        &build_dir2,
        new_list.files.iter().map(|f| f.size).sum(),
        &policy,
        Arc::new(AtomicBool::new(false)),
        Arc::new(|_| {}),
    )
    .await
    .unwrap();
    let reqs_after_warm = server2.requests.load(Ordering::SeqCst);
    let build_dir3 = tmp.path().join("build3/engine");
    let fetched_warm = download_and_build_delta_engine(
        &index_zst,
        &new_list,
        &urls2,
        &[],
        &cache_dir,
        &build_dir3,
        new_list.files.iter().map(|f| f.size).sum(),
        &policy,
        Arc::new(AtomicBool::new(false)),
        Arc::new(|_| {}),
    )
    .await
    .unwrap();
    assert_eq!(fetched_warm, 0);
    assert_eq!(server2.requests.load(Ordering::SeqCst), reqs_after_warm);
}

#[tokio::test]
async fn range_fetcher_handles_http_errors_corrupt_retries_and_403_redirect_refresh() {
    let tmp = tempfile::tempdir().unwrap();
    let (_engine_dir, _list_path, _list, built) = build_small_store(tmp.path());
    let all_chunks: Vec<usize> = (0..built.index.chunks.len()).collect();
    let ranges = plan_ranges(&built.index, &all_chunks);
    let policy = FetchPolicy::loopback_test();

    // 1. Server ignoring Range (`200 OK`) must be rejected immediately.
    let (addr, _st) = start_pack_server(&built, ServerMode::IgnoreRangeReturn200).await;
    let err = fetch_ranges_into_cache(
        &built.index,
        &pack_urls_for(addr, &built),
        &ranges,
        &tmp.path().join("c200"),
        &policy,
        Arc::new(AtomicBool::new(false)),
        Arc::new(|_| {}),
    )
    .await
    .unwrap_err();
    assert!(err.to_string().contains("206"), "unexpected error: {err}");

    // 2. Wrong `Content-Range` rejected.
    let (addr, _st) = start_pack_server(&built, ServerMode::WrongContentRange).await;
    assert!(fetch_ranges_into_cache(
        &built.index,
        &pack_urls_for(addr, &built),
        &ranges,
        &tmp.path().join("crange"),
        &policy,
        Arc::new(AtomicBool::new(false)),
        Arc::new(|_| {}),
    )
    .await
    .is_err());

    // 3. Truncated body rejected.
    let (addr, _st) = start_pack_server(&built, ServerMode::TruncateBody).await;
    assert!(fetch_ranges_into_cache(
        &built.index,
        &pack_urls_for(addr, &built),
        &ranges,
        &tmp.path().join("ctrunc"),
        &policy,
        Arc::new(AtomicBool::new(false)),
        Arc::new(|_| {}),
    )
    .await
    .is_err());

    // 4. Corrupt once -> automatic retry succeeds.
    let (addr, _st) =
        start_pack_server(&built, ServerMode::CorruptOnceThenGood { corrupted: false }).await;
    fetch_ranges_into_cache(
        &built.index,
        &pack_urls_for(addr, &built),
        &ranges,
        &tmp.path().join("cretry"),
        &policy,
        Arc::new(AtomicBool::new(false)),
        Arc::new(|_| {}),
    )
    .await
    .unwrap();

    // 5. Always corrupt -> fails after retry.
    let (addr, _st) = start_pack_server(&built, ServerMode::AlwaysCorrupt).await;
    assert!(fetch_ranges_into_cache(
        &built.index,
        &pack_urls_for(addr, &built),
        &ranges,
        &tmp.path().join("cbad"),
        &policy,
        Arc::new(AtomicBool::new(false)),
        Arc::new(|_| {}),
    )
    .await
    .is_err());

    // 6. Redirected URL returning 403 -> refreshes redirect from base URL and succeeds.
    let (addr, st) = start_pack_server(
        &built,
        ServerMode::RedirectWithOne403 {
            expired_once: false,
        },
    )
    .await;
    fetch_ranges_into_cache(
        &built.index,
        &pack_urls_for(addr, &built),
        &ranges,
        &tmp.path().join("c403"),
        &policy,
        Arc::new(AtomicBool::new(false)),
        Arc::new(|_| {}),
    )
    .await
    .unwrap();
    assert!(st.redirect_hits.load(Ordering::SeqCst) >= 2);
}

#[tokio::test]
async fn changed_local_source_mid_build_triggers_targeted_refetch_and_succeeds() {
    let tmp = tempfile::tempdir().unwrap();
    let (_engine_dir, _list_path, list, built) = build_small_store(tmp.path());
    let local_copy = tmp.path().join("local_copy");
    fs::create_dir_all(local_copy.join("bin")).unwrap();
    fs::create_dir_all(local_copy.join("lib")).unwrap();
    for f in &list.files {
        fs::copy(
            tmp.path().join("engine").join(&f.path),
            local_copy.join(&f.path),
        )
        .unwrap();
    }
    let cancel = AtomicBool::new(false);
    let inv = scan_local_sources(
        &[LocalSource {
            engine_dir: local_copy.clone(),
            signed_list: Some(list.clone()),
        }],
        &built.index,
        &list,
        &cancel,
    )
    .unwrap();

    // Mutate one local file AFTER scan so whole-file copy AND local chunk hash fail.
    fs::write(
        local_copy.join(updates::worker_executable_name()),
        b"corrupted local",
    )
    .unwrap();

    let cache_dir = tmp.path().join("cache");
    let build_dir = tmp.path().join("build");
    let err = assemble_engine_dir(&built.index, &list, &inv, &cache_dir, &build_dir, &cancel)
        .unwrap_err();
    let missing_ids = match err {
        AssembleError::MissingLocalChunks(ids) => ids,
        AssembleError::Other(other) => panic!("expected MissingLocalChunks, got {other}"),
    };
    assert!(!missing_ids.is_empty());

    // Fetch ONLY the missing chunks and reassemble using the same `inv` for all intact files.
    let (addr, _st) = start_pack_server(&built, ServerMode::Normal).await;
    let extra_ranges = plan_ranges(&built.index, &missing_ids);
    let policy = FetchPolicy::loopback_test();
    fetch_ranges_into_cache(
        &built.index,
        &pack_urls_for(addr, &built),
        &extra_ranges,
        &cache_dir,
        &policy,
        Arc::new(AtomicBool::new(false)),
        Arc::new(|_| {}),
    )
    .await
    .unwrap();
    let built_files =
        assemble_engine_dir(&built.index, &list, &inv, &cache_dir, &build_dir, &cancel).unwrap();
    assert_eq!(built_files, list.files);
}

#[cfg(unix)]
#[test]
fn adopt_built_engine_rejects_planted_symlinks_corrupted_bytes_and_mode_mismatch() {
    use std::os::unix::fs::{symlink, PermissionsExt};

    let tmp = tempfile::tempdir().unwrap();
    let (engine_dir, _list_path, list, built) = build_small_store(tmp.path());

    // Plant a symlink inside a staged copy -> adopt must refuse.
    let bad_build = tmp.path().join("bad_build");
    fs::create_dir_all(bad_build.join("bin")).unwrap();
    fs::create_dir_all(bad_build.join("lib")).unwrap();
    for f in &list.files {
        fs::copy(engine_dir.join(&f.path), bad_build.join(&f.path)).unwrap();
    }
    symlink("/etc/hosts", bad_build.join("lib/escape")).unwrap();
    let staging = tmp.path().join("staging_symlink");
    assert!(adopt_built_engine(&bad_build, &staging, &list, Some(&built.index)).is_err());

    // Corrupt a file byte -> adopt must re-hash and refuse.
    let bad_bytes = tmp.path().join("bad_bytes");
    fs::create_dir_all(bad_bytes.join("bin")).unwrap();
    fs::create_dir_all(bad_bytes.join("lib")).unwrap();
    for f in &list.files {
        fs::copy(engine_dir.join(&f.path), bad_bytes.join(&f.path)).unwrap();
    }
    fs::write(
        bad_bytes.join(updates::worker_executable_name()),
        b"tampered",
    )
    .unwrap();
    let staging2 = tmp.path().join("staging_tampered");
    assert!(adopt_built_engine(&bad_bytes, &staging2, &list, Some(&built.index)).is_err());

    // Strip execute bit from worker binary -> adopt must reject indexed mode mismatch.
    let bad_mode = tmp.path().join("bad_mode");
    fs::create_dir_all(bad_mode.join("bin")).unwrap();
    fs::create_dir_all(bad_mode.join("lib")).unwrap();
    for f in &list.files {
        fs::copy(engine_dir.join(&f.path), bad_mode.join(&f.path)).unwrap();
    }
    fs::set_permissions(
        bad_mode.join(updates::worker_executable_name()),
        fs::Permissions::from_mode(0o644),
    )
    .unwrap();
    let staging3 = tmp.path().join("staging_bad_mode");
    assert!(adopt_built_engine(&bad_mode, &staging3, &list, Some(&built.index)).is_err());

    // World-writable 0o777 executable must also be rejected against indexed 0o755 mode.
    let wide_mode = tmp.path().join("wide_mode");
    fs::create_dir_all(wide_mode.join("bin")).unwrap();
    fs::create_dir_all(wide_mode.join("lib")).unwrap();
    for f in &list.files {
        fs::copy(engine_dir.join(&f.path), wide_mode.join(&f.path)).unwrap();
    }
    fs::set_permissions(
        wide_mode.join(updates::worker_executable_name()),
        fs::Permissions::from_mode(0o777),
    )
    .unwrap();
    let staging4 = tmp.path().join("staging_wide_mode");
    assert!(adopt_built_engine(&wide_mode, &staging4, &list, Some(&built.index)).is_err());
}

#[tokio::test]
async fn delta_fault_injection_points_fail_cleanly_and_retry_succeeds() {
    use update_storage::fault::{self, Mode};

    let tmp = tempfile::tempdir().unwrap();
    let (_engine_dir, _list_path, list, built) = build_small_store(tmp.path());
    let (addr, _st) = start_pack_server(&built, ServerMode::Normal).await;
    let urls = pack_urls_for(addr, &built);
    let index_zst = fs::read(&built.index_path).unwrap();
    let policy = FetchPolicy::loopback_test();

    // First discover the fault points reached in a complete delta download + adopt run.
    let cache = tmp.path().join("fault_discover/cache");
    let build = tmp.path().join("fault_discover/build");
    let stage = tmp.path().join("fault_discover/stage");
    fault::arm(None);
    download_and_build_delta_engine(
        &index_zst,
        &list,
        &urls,
        &[],
        &cache,
        &build,
        list.files.iter().map(|f| f.size).sum(),
        &policy,
        Arc::new(AtomicBool::new(false)),
        Arc::new(|_| {}),
    )
    .await
    .unwrap();
    adopt_built_engine(&build, &stage, &list, Some(&built.index)).unwrap();
    let seen = fault::seen();
    for expected in [
        "delta-cache-write",
        "delta-build-file",
        "delta-adopt-rename",
    ] {
        assert!(
            seen.contains(&expected),
            "missing fault point {expected} in {seen:?}"
        );
    }

    // Fail/crash at each delta fault point, then confirm clean recovery on retry.
    for target in [
        "delta-cache-write",
        "delta-build-file",
        "delta-adopt-rename",
    ] {
        let idx = seen.iter().position(|&s| s == target).unwrap();
        let run_root = tmp.path().join(format!("fault_{target}"));
        let cdir = run_root.join("cache");
        let bdir = run_root.join("build");
        let sdir = run_root.join("stage");
        let mode = if target == "delta-cache-write" {
            Mode::Crash
        } else {
            Mode::Fail
        };
        fault::arm(Some((idx, mode)));
        let faulted = if mode == Mode::Crash {
            use futures_util::FutureExt;
            let fut = std::panic::AssertUnwindSafe(async {
                download_and_build_delta_engine(
                    &index_zst,
                    &list,
                    &urls,
                    &[],
                    &cdir,
                    &bdir,
                    list.files.iter().map(|f| f.size).sum(),
                    &policy,
                    Arc::new(AtomicBool::new(false)),
                    Arc::new(|_| {}),
                )
                .await
            });
            matches!(fut.catch_unwind().await, Err(_) | Ok(Err(_)))
        } else {
            let res = async {
                download_and_build_delta_engine(
                    &index_zst,
                    &list,
                    &urls,
                    &[],
                    &cdir,
                    &bdir,
                    list.files.iter().map(|f| f.size).sum(),
                    &policy,
                    Arc::new(AtomicBool::new(false)),
                    Arc::new(|_| {}),
                )
                .await?;
                adopt_built_engine(&bdir, &sdir, &list, Some(&built.index))?;
                AppResult::Ok(())
            }
            .await;
            res.is_err()
        };
        fault::arm(None);
        assert!(faulted, "expected injected fault at {target}");

        // Retry with faults cleared must succeed cleanly using any partial cache already persisted.
        if sdir.exists() {
            fs::remove_dir_all(&sdir).unwrap();
        }
        download_and_build_delta_engine(
            &index_zst,
            &list,
            &urls,
            &[],
            &cdir,
            &bdir,
            list.files.iter().map(|f| f.size).sum(),
            &policy,
            Arc::new(AtomicBool::new(false)),
            Arc::new(|_| {}),
        )
        .await
        .unwrap();
        let adopted = adopt_built_engine(&bdir, &sdir, &list, Some(&built.index)).unwrap();
        assert_eq!(adopted, list.files);
    }
}

#[test]
fn cross_host_windows_engine_file_list_and_chunk_store_verify_on_any_host() {
    let tmp = tempfile::tempdir().unwrap();
    let engine_dir = tmp.path().join("win_engine");
    fs::create_dir_all(&engine_dir).unwrap();
    let worker_bytes = b"MZ-fake-windows-worker-payload";
    fs::write(engine_dir.join("localsr-worker.exe"), worker_bytes).unwrap();
    let list_doc = serde_json::json!({
        "schema_version": 1,
        "engine_id": "win_cuda_v1",
        "version": "0.7.0-beta.1",
        "os": "windows",
        "arch": "x86_64",
        "backend": "CUDA",
        "protocol_version": PROTOCOL_VERSION,
        "parts": [{ "filename": "engine.part-0001", "size": 1024, "sha256": "0".repeat(64) }],
        "files": [{
            "path": "localsr-worker.exe",
            "size": worker_bytes.len(),
            "sha256": hex_sha256(worker_bytes),
        }],
    });
    let list_path = tmp.path().join("win.engine-files.json");
    fs::write(&list_path, serde_json::to_vec(&list_doc).unwrap()).unwrap();

    let out_dir = tmp.path().join("out");
    let built = build_chunk_store(
        &engine_dir,
        &list_path,
        &out_dir,
        "LocalSR-v0.7.0-beta.1-Windows-x64",
        ChunkingParams::default(),
        3,
        DEFAULT_PACK_TARGET_BYTES,
    )
    .unwrap();
    verify_chunk_store_files(&built.index_path, &list_path, &out_dir).unwrap();
}

#[tokio::test]
async fn fetch_policy_blocks_disallowed_hosts_redirects_budgets_and_hardlinked_cache() {
    let tmp = tempfile::tempdir().unwrap();
    let (_engine_dir, _list_path, _list, built) = build_small_store(tmp.path());
    let all_chunks: Vec<usize> = (0..built.index.chunks.len()).collect();
    let ranges = plan_ranges(&built.index, &all_chunks);

    // 1. Disallowed HTTPS host rejected on initial URL.
    let prod_policy = FetchPolicy::for_release(&[], false);
    let evil_urls: Vec<PackUrl> = built
        .index
        .packs
        .iter()
        .map(|p| PackUrl {
            name: p.name.clone(),
            url: format!("https://evil.example.invalid/packs/{}", p.name),
        })
        .collect();
    assert!(fetch_ranges_into_cache(
        &built.index,
        &evil_urls,
        &ranges,
        &tmp.path().join("c_evil"),
        &prod_policy,
        Arc::new(AtomicBool::new(false)),
        Arc::new(|_| {}),
    )
    .await
    .is_err());

    // 2. Request budget enforced before spawning HTTP requests.
    let mut tight_budget = FetchPolicy::loopback_test();
    tight_budget.max_range_requests = 0;
    let (addr, _st) = start_pack_server(&built, ServerMode::Normal).await;
    assert!(fetch_ranges_into_cache(
        &built.index,
        &pack_urls_for(addr, &built),
        &ranges,
        &tmp.path().join("c_budget"),
        &tight_budget,
        Arc::new(AtomicBool::new(false)),
        Arc::new(|_| {}),
    )
    .await
    .is_err());

    // 3. Hardlinked pack-cache file rejected before writing.
    let hl_cache = tmp.path().join("c_hardlink");
    fs::create_dir_all(&hl_cache).unwrap();
    let victim = tmp.path().join("victim.txt");
    fs::write(&victim, b"do not overwrite").unwrap();
    fs::hard_link(
        &victim,
        hl_cache.join(format!("{}.cache", built.index.packs[0].name)),
    )
    .unwrap();
    assert!(fetch_ranges_into_cache(
        &built.index,
        &pack_urls_for(addr, &built),
        &ranges,
        &hl_cache,
        &FetchPolicy::loopback_test(),
        Arc::new(AtomicBool::new(false)),
        Arc::new(|_| {}),
    )
    .await
    .is_err());
    assert_eq!(fs::read(&victim).unwrap(), b"do not overwrite");
}

#[test]
fn build_chunk_store_with_threads_is_byte_identical_across_thread_counts() {
    let tmp = tempfile::tempdir().unwrap();
    let shared = make_deterministic_bytes(11, 220 * 1024);
    let mut derived = shared.clone();
    derived.extend_from_slice(&make_deterministic_bytes(12, 95 * 1024));
    let compressible = b"LocalSR chunk parity fixture line 0123456789\n".repeat(4_000);
    let extra = make_deterministic_bytes(13, 310 * 1024);
    let worker = b"#!/bin/sh\necho worker\n".to_vec();

    let (engine_dir, list_path, _list) = write_engine_fixture(
        tmp.path(),
        "engine-080-linux-x86_64-rocm",
        "0.8.0-beta",
        &[
            (updates::worker_executable_name(), &worker, true),
            ("lib/shared_a.bin", &shared, false),
            ("lib/shared_b.bin", &derived, false),
            ("lib/text_table.dat", &compressible, false),
            ("lib/weights.bin", &extra, false),
            ("lib/empty.txt", b"", false),
        ],
    );

    let snapshot_hashes = |dir: &Path| -> Vec<(String, String)> {
        let mut entries: Vec<(String, String)> = fs::read_dir(dir)
            .unwrap()
            .map(|entry| {
                let path = entry.unwrap().path();
                let name = path.file_name().unwrap().to_string_lossy().into_owned();
                let digest = hex_sha256(&fs::read(&path).unwrap());
                (name, digest)
            })
            .collect();
        entries.sort();
        entries
    };

    let out_single = tmp.path().join("out-1");
    let built_single = build_chunk_store_with_threads(
        &engine_dir,
        &list_path,
        &out_single,
        "LocalSR-parity",
        ChunkingParams::default(),
        19,
        150 * 1024,
        1,
    )
    .unwrap();
    assert!(built_single.index.packs.len() >= 2);
    let hashes_single = snapshot_hashes(&out_single);

    for threads in [2usize, 4, 8] {
        let out_par = tmp.path().join(format!("out-{threads}"));
        let built_par = build_chunk_store_with_threads(
            &engine_dir,
            &list_path,
            &out_par,
            "LocalSR-parity",
            ChunkingParams::default(),
            19,
            150 * 1024,
            threads,
        )
        .unwrap();
        assert_eq!(built_par.index_sha256, built_single.index_sha256);
        assert_eq!(built_par.index, built_single.index);
        assert_eq!(
            snapshot_hashes(&out_par),
            hashes_single,
            "parallel build with {threads} threads must stay byte-identical to single-threaded build"
        );
        verify_chunk_store_files(&built_par.index_path, &list_path, &out_par).unwrap();
    }
}

#[cfg(unix)]
#[test]
fn build_rejects_symlinked_parent_directory() {
    use std::os::unix::fs::symlink;

    let tmp = tempfile::tempdir().unwrap();
    let payload = make_deterministic_bytes(11, 32 * 1024);
    let worker = b"worker\n".to_vec();
    let (engine_dir, list_path, _list) = write_engine_fixture(
        tmp.path(),
        "engine-080-linux-x86_64-cpu",
        "0.8.0-beta",
        &[
            (updates::worker_executable_name(), &worker, true),
            ("_internal/sub/libfoo.so", &payload, true),
        ],
    );

    // Replace parent directory `_internal/sub` with a symlink to a real directory inside the engine.
    let real_sub = engine_dir.join("_internal/real_sub");
    fs::rename(engine_dir.join("_internal/sub"), &real_sub).unwrap();
    symlink("real_sub", engine_dir.join("_internal/sub")).unwrap();

    let err = build_chunk_store(
        &engine_dir,
        &list_path,
        &tmp.path().join("out-symlink-parent"),
        "LocalSR-test",
        ChunkingParams::default(),
        3,
        120 * 1024,
    )
    .unwrap_err();
    assert!(
        err.to_string().contains("not a plain regular file") || err.to_string().contains("symlink"),
        "expected symlinked parent directory to be rejected, got: {err}"
    );

    // Restore real `_internal/sub`, then test passing a symlinked engine_dir root.
    fs::remove_file(engine_dir.join("_internal/sub")).unwrap();
    fs::rename(&real_sub, engine_dir.join("_internal/sub")).unwrap();
    let engine_link = tmp.path().join("engine-link");
    symlink(&engine_dir, &engine_link).unwrap();
    let root_err = build_chunk_store(
        &engine_link,
        &list_path,
        &tmp.path().join("out-symlink-root"),
        "LocalSR-test",
        ChunkingParams::default(),
        3,
        120 * 1024,
    )
    .unwrap_err();
    assert!(
        root_err.to_string().contains("symlink")
            || root_err.to_string().contains("not a plain regular file")
            || root_err
                .to_string()
                .contains("Too many levels of symbolic links")
            || root_err.to_string().contains("loop"),
        "expected symlinked engine root to be rejected, got: {root_err}"
    );

    // A leaf symlink whose target passes through a symlinked parent directory must also fail.
    let (engine_dir2, list_path2, _list2) = write_engine_fixture(
        tmp.path().join("case3").as_path(),
        "engine-080-linux-x86_64-cpu",
        "0.8.0-beta",
        &[
            (updates::worker_executable_name(), &worker, true),
            ("_internal/real_libs/libfoo.so", &payload, true),
            ("_internal/libfoo.so", &payload, true),
        ],
    );
    symlink("real_libs", engine_dir2.join("_internal/sym_libs")).unwrap();
    fs::remove_file(engine_dir2.join("_internal/libfoo.so")).unwrap();
    symlink(
        "sym_libs/libfoo.so",
        engine_dir2.join("_internal/libfoo.so"),
    )
    .unwrap();
    let indirect_err = build_chunk_store(
        &engine_dir2,
        &list_path2,
        &tmp.path().join("out-symlink-indirect"),
        "LocalSR-test",
        ChunkingParams::default(),
        3,
        120 * 1024,
    )
    .unwrap_err();
    assert!(
        indirect_err
            .to_string()
            .contains("not a plain regular file"),
        "expected leaf symlink traversing symlinked parent dir to be rejected, got: {indirect_err}"
    );
}

#[tokio::test]
async fn delta_progress_hooks_report_planned_bytes_and_switch_to_assembling_before_unpack() {
    let tmp = tempfile::tempdir().unwrap();
    let shared = make_deterministic_bytes(21, 180 * 1024);
    let cpu_only = make_deterministic_bytes(22, 64 * 1024);
    let cuda_only = make_deterministic_bytes(23, 240 * 1024);
    let worker_cpu = b"cpu-worker\n".to_vec();
    let worker_cuda = b"cuda-worker\n".to_vec();

    let (cpu_dir, _cpu_list_path, cpu_list) = write_engine_fixture(
        &tmp.path().join("cpu"),
        "engine-080-windows-x86_64-cpu",
        "0.8.0-beta",
        &[
            (updates::worker_executable_name(), &worker_cpu, true),
            ("lib/shared_torch.bin", &shared, false),
            ("lib/cpu_kernels.bin", &cpu_only, false),
        ],
    );
    let (_cuda_dir, cuda_list_path, cuda_list) = write_engine_fixture(
        &tmp.path().join("cuda"),
        "engine-080-windows-x86_64-cuda",
        "0.8.0-beta",
        &[
            (updates::worker_executable_name(), &worker_cuda, true),
            ("lib/shared_torch.bin", &shared, false),
            ("lib/cuda_kernels.bin", &cuda_only, false),
        ],
    );
    let built = build_chunk_store(
        &tmp.path().join("cuda/engine"),
        &cuda_list_path,
        &tmp.path().join("packs"),
        "LocalSR-080-cuda",
        ChunkingParams::default(),
        3,
        DEFAULT_PACK_TARGET_BYTES,
    )
    .unwrap();
    let total_pack_bytes: u64 = built.index.packs.iter().map(|p| p.size).sum();

    let (addr, _server) = start_pack_server(&built, ServerMode::Normal).await;
    let urls = pack_urls_for(addr, &built);
    let index_zst = fs::read(&built.index_path).unwrap();
    let cache_dir = tmp.path().join("cache");
    let build_dir = tmp.path().join("build/engine");
    let policy = FetchPolicy::loopback_test();

    let streamed = Arc::new(AtomicUsize::new(0));
    let streamed_cb = streamed.clone();
    let mut planned_seen: Option<(u64, u64)> = None;
    let mut assembling_seen_at_bytes: Option<usize> = None;
    let mut build_dir_existed_before_assembling = true;
    let build_dir_check = build_dir.clone();

    let mut on_planned = |cached: u64, planned: u64| {
        assert!(!build_dir_check.exists());
        planned_seen = Some((cached, planned));
    };
    let mut on_extra = |_extra: u64| {
        panic!("no local source mutated during build");
    };
    let mut on_assembling = || {
        build_dir_existed_before_assembling = build_dir_check.exists();
        assembling_seen_at_bytes = Some(streamed.load(Ordering::SeqCst));
    };

    let fetched = download_and_build_delta_engine_with(
        &index_zst,
        &cuda_list,
        &urls,
        &[LocalSource {
            engine_dir: cpu_dir,
            signed_list: Some(cpu_list),
        }],
        &cache_dir,
        &build_dir,
        cuda_list.files.iter().map(|f| f.size).sum(),
        &policy,
        Arc::new(AtomicBool::new(false)),
        DeltaProgressHooks {
            on_planned: &mut on_planned,
            on_extra_download: &mut on_extra,
            on_assembling: &mut on_assembling,
        },
        Arc::new(move |n| {
            streamed_cb.fetch_add(n as usize, Ordering::SeqCst);
        }),
    )
    .await
    .unwrap();

    let (cached_bytes, planned_bytes) = planned_seen.expect("on_planned must fire");
    assert_eq!(cached_bytes, 0);
    assert_eq!(planned_bytes, fetched);
    assert!(
        planned_bytes < total_pack_bytes,
        "delta plan {planned_bytes} should reuse shared CPU chunks (< {total_pack_bytes})"
    );
    assert_eq!(
        assembling_seen_at_bytes,
        Some(planned_bytes as usize),
        "all planned network bytes must arrive before switching to assembling"
    );
    assert!(
        !build_dir_existed_before_assembling,
        "on_assembling must fire before build_engine_dir unpacks files on disk"
    );
    assert!(build_dir.is_dir());
}
