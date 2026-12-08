//! Injected into a chunk-capable older release's `updates.rs` by `scripts/upgrade_check.py`.
//!
//! Seeds `LSR_PROBE_NEXT_ROOT` with that release's installed engine (and optional macOS `.app`
//! bundle), starts a local HTTP/1.1 `206 Partial Content` server for the candidate feed's files,
//! runs that release's own delta updater against the candidate, and asserts that:
//! - only missing chunk ranges (plus small signed metadata) are fetched, never the full archive;
//! - the rebuilt engine matches the candidate's signed `EngineFileList` byte for byte;
//! - when running on the target's native OS/architecture, the worker completes a real handshake.
use super::*;
use axum::{
    extract::{Path as AxumPath, State},
    http::{header, HeaderMap, StatusCode},
    response::IntoResponse,
    routing::get,
    Router,
};
use std::collections::{BTreeSet, HashMap};
use std::io::{Seek, SeekFrom};
use std::sync::atomic::AtomicU64;

fn setting(name: &str) -> String {
    std::env::var(name).unwrap_or_else(|_| panic!("{name} is not set"))
}

fn optional_setting(name: &str) -> Option<String> {
    std::env::var(name).ok().filter(|v| !v.is_empty())
}

#[derive(Clone, Debug)]
struct RecordedRange {
    file: String,
    start: u64,
    end_inclusive: u64,
}

#[derive(Clone)]
struct ProbeServerState {
    files_dir: PathBuf,
    meta_bytes: Arc<AtomicU64>,
    meta_requests: Arc<std::sync::atomic::AtomicUsize>,
    range_bytes: Arc<AtomicU64>,
    range_requests: Arc<std::sync::atomic::AtomicUsize>,
    full_archive_requests: Arc<std::sync::atomic::AtomicUsize>,
    packs_fetched: Arc<std::sync::Mutex<BTreeSet<String>>>,
    ranges_fetched: Arc<std::sync::Mutex<Vec<RecordedRange>>>,
}

impl ProbeServerState {
    fn new(files_dir: PathBuf) -> Self {
        Self {
            files_dir,
            meta_bytes: Arc::new(AtomicU64::new(0)),
            meta_requests: Arc::new(std::sync::atomic::AtomicUsize::new(0)),
            range_bytes: Arc::new(AtomicU64::new(0)),
            range_requests: Arc::new(std::sync::atomic::AtomicUsize::new(0)),
            full_archive_requests: Arc::new(std::sync::atomic::AtomicUsize::new(0)),
            packs_fetched: Arc::new(std::sync::Mutex::new(BTreeSet::new())),
            ranges_fetched: Arc::new(std::sync::Mutex::new(Vec::new())),
        }
    }

    fn reset_counters(&self) {
        self.meta_bytes.store(0, Ordering::SeqCst);
        self.meta_requests.store(0, Ordering::SeqCst);
        self.range_bytes.store(0, Ordering::SeqCst);
        self.range_requests.store(0, Ordering::SeqCst);
        self.full_archive_requests.store(0, Ordering::SeqCst);
        self.packs_fetched.lock().unwrap().clear();
        self.ranges_fetched.lock().unwrap().clear();
    }
}

fn is_full_archive_name(name: &str) -> bool {
    name.contains(".engine.tar.gz.part-")
        || name.ends_with(".app.tar.gz")
        || name == "application.update"
}

async fn serve_probe_file(
    State(state): State<ProbeServerState>,
    AxumPath(name): AxumPath<String>,
    headers: HeaderMap,
) -> impl IntoResponse {
    if !safe_file_name(&name) {
        return (StatusCode::BAD_REQUEST, HeaderMap::new(), Vec::new());
    }
    let path = state.files_dir.join(&name);
    let Ok(meta) = fs::metadata(&path) else {
        return (StatusCode::NOT_FOUND, HeaderMap::new(), Vec::new());
    };
    let total = meta.len();
    if let Some(range_val) = headers.get(header::RANGE).and_then(|v| v.to_str().ok()) {
        let Some(span) = range_val.strip_prefix("bytes=") else {
            return (StatusCode::BAD_REQUEST, HeaderMap::new(), Vec::new());
        };
        let Some((s, e)) = span.split_once('-') else {
            return (StatusCode::BAD_REQUEST, HeaderMap::new(), Vec::new());
        };
        let (Ok(start), Ok(end)) = (s.parse::<u64>(), e.parse::<u64>()) else {
            return (StatusCode::BAD_REQUEST, HeaderMap::new(), Vec::new());
        };
        if start > end || end >= total {
            return (
                StatusCode::RANGE_NOT_SATISFIABLE,
                HeaderMap::new(),
                Vec::new(),
            );
        }
        let len = usize::try_from(end - start + 1).expect("range fits in memory");
        let mut file = fs::File::open(&path).expect("open pack file");
        file.seek(SeekFrom::Start(start)).expect("seek pack file");
        let mut slice = vec![0u8; len];
        file.read_exact(&mut slice).expect("read pack range");
        let mut resp_headers = HeaderMap::new();
        resp_headers.insert(
            header::CONTENT_RANGE,
            format!("bytes {start}-{end}/{total}").parse().unwrap(),
        );
        state.range_requests.fetch_add(1, Ordering::SeqCst);
        state.range_bytes.fetch_add(len as u64, Ordering::SeqCst);
        state.packs_fetched.lock().unwrap().insert(name.clone());
        state.ranges_fetched.lock().unwrap().push(RecordedRange {
            file: name,
            start,
            end_inclusive: end,
        });
        return (StatusCode::PARTIAL_CONTENT, resp_headers, slice);
    }

    if is_full_archive_name(&name) {
        state.full_archive_requests.fetch_add(1, Ordering::SeqCst);
    }
    let bytes = fs::read(&path).expect("read served file");
    state.meta_requests.fetch_add(1, Ordering::SeqCst);
    state
        .meta_bytes
        .fetch_add(bytes.len() as u64, Ordering::SeqCst);
    (StatusCode::OK, HeaderMap::new(), bytes)
}

async fn start_probe_server(files_dir: PathBuf) -> (String, ProbeServerState) {
    let state = ProbeServerState::new(files_dir);
    let app = Router::new()
        .route("/{name}", get(serve_probe_file))
        .with_state(state.clone());
    let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let base = format!("http://{}", listener.local_addr().unwrap());
    tokio::spawn(async move {
        axum::serve(listener, app).await.unwrap();
    });
    (base, state)
}

fn collect_local_engine_sources_for(
    next_root: &Path,
    public_key: &str,
    target_os: &str,
    target_arch: &str,
    bundled_engine_dir: Option<&Path>,
) -> Vec<crate::engine_chunks::LocalSource> {
    let mut sources = Vec::new();
    let mut seen_dirs = HashSet::new();
    let engines_root = next_root.join("engines");
    let active_id = fs::read_to_string(next_root.join("active-engine.txt"))
        .ok()
        .map(|s| s.trim().to_owned())
        .filter(|s| safe_id(s));

    let mut ids: Vec<String> = Vec::new();
    if let Some(id) = active_id {
        ids.push(id);
    }
    if let Ok(entries) = fs::read_dir(&engines_root) {
        let mut others: Vec<String> = entries
            .flatten()
            .filter_map(|e| e.file_name().to_str().map(str::to_owned))
            .filter(|name| safe_id(name) && !ids.contains(name))
            .collect();
        others.sort();
        others.reverse();
        ids.extend(others);
    }
    for id in ids {
        let root = engines_root.join(&id);
        let engine_dir = root.join("engine");
        if !engine_dir.is_dir() || !seen_dirs.insert(engine_dir.clone()) {
            continue;
        }
        let signed_list =
            match crate::engine_files::installed(&root, &id, target_os, target_arch, public_key) {
                crate::engine_files::Installed::Signed(list) => Some(*list),
                _ => None,
            };
        sources.push(crate::engine_chunks::LocalSource {
            engine_dir,
            signed_list,
        });
    }
    if let Some(bundled) = bundled_engine_dir {
        if bundled.is_dir() && seen_dirs.insert(bundled.to_path_buf()) {
            sources.push(crate::engine_chunks::LocalSource {
                engine_dir: bundled.to_path_buf(),
                signed_list: None,
            });
        }
    }
    sources
}

fn count_chunks_covered(
    packs: &[crate::engine_chunks::PackMeta],
    chunks: &[crate::engine_chunks::ChunkRecord],
    ranges: &[RecordedRange],
) -> usize {
    let mut by_pack: HashMap<&str, Vec<(u64, u64)>> = HashMap::new();
    for r in ranges {
        by_pack
            .entry(r.file.as_str())
            .or_default()
            .push((r.start, r.end_inclusive));
    }
    chunks
        .iter()
        .filter(|chunk| {
            let Some(pack) = packs.get(chunk.pack_index()) else {
                return false;
            };
            let c_start = chunk.offset();
            let c_end = c_start + chunk.stored_size() - 1;
            by_pack
                .get(pack.name.as_str())
                .is_some_and(|spans| spans.iter().any(|&(rs, re)| c_start >= rs && c_end <= re))
        })
        .count()
}

fn rewrite_contract_urls(contract: &mut ReleaseContract, base_url: &str) {
    if let Some(engine) = contract.engine.as_mut() {
        engine.manifest.url = format!("{base_url}/{}", engine.manifest.name);
        for part in &mut engine.parts {
            part.url = format!("{base_url}/{}", part.name);
        }
        if let Some(files) = engine.files.as_mut() {
            files.url = format!("{base_url}/{}", files.name);
        }
        if let Some(chunks) = engine.chunks.as_mut() {
            chunks.url = format!("{base_url}/{}", chunks.name);
        }
        for pack in &mut engine.packs {
            pack.url = format!("{base_url}/{}", pack.name);
        }
    }
    if let Some(app_chunks) = contract.app_chunks.as_mut() {
        app_chunks.url = format!("{base_url}/{}", app_chunks.name);
    }
    for pack in &mut contract.app_packs {
        pack.url = format!("{base_url}/{}", pack.name);
    }
}

#[test]
fn upgrade_delta_probe() {
    if std::env::var_os("LSR_PROBE_FEED").is_none() {
        return;
    }
    let feed: serde_json::Value =
        serde_json::from_slice(&fs::read(setting("LSR_PROBE_FEED")).unwrap()).unwrap();
    let key = setting("LSR_PROBE_KEY");
    let version = feed["version"].as_str().unwrap().to_owned();
    let mut contract: ReleaseContract =
        serde_json::from_value(feed["platforms"][&key]["localsr"].clone())
            .unwrap_or_else(|error| panic!("PROBE FAILED: the feed entry: {error}"));
    let files_dir = PathBuf::from(setting("LSR_PROBE_FILES"));
    let (base_url, server) = tauri::async_runtime::block_on(start_probe_server(files_dir));
    rewrite_contract_urls(&mut contract, &base_url);

    let config = UpdateConfig {
        public_key: setting("LSR_PROBE_PUBLIC_KEY"),
        feed: base_url.clone(),
        backend: contract.backend.clone(),
        engine_id: setting("LSR_PROBE_OLD_ENGINE_ID"),
        kind: contract.kind.clone(),
    };
    validate_contract(&config, &contract.channel, &version, &contract)
        .unwrap_or_else(|error| panic!("PROBE FAILED: validate_contract: {error}"));
    verify_statement(
        &config,
        &key,
        &contract.channel,
        &version,
        &setting("LSR_PROBE_INSTALLED"),
        &contract,
    )
    .unwrap_or_else(|error| panic!("PROBE FAILED: verify_statement: {error}"));

    let target_os = setting("LSR_PROBE_TARGET_OS");
    let target_arch = setting("LSR_PROBE_TARGET_ARCH");
    let native_host = target_os == std::env::consts::OS && target_arch == std::env::consts::ARCH;
    let next_root = PathBuf::from(setting("LSR_PROBE_NEXT_ROOT"));
    let bundled_engine = optional_setting("LSR_PROBE_BUNDLED_ENGINE").map(PathBuf::from);
    let app_bundle_seed = optional_setting("LSR_PROBE_APP_BUNDLE").map(PathBuf::from);
    let test_engine_delta = optional_setting("LSR_PROBE_TEST_ENGINE_DELTA").as_deref() == Some("1");

    let mut report = serde_json::json!({
        "target_os": target_os,
        "target_arch": target_arch,
        "native_host": native_host,
        "installed_version": setting("LSR_PROBE_INSTALLED"),
        "candidate_version": version,
    });

    if target_os != "macos" || test_engine_delta {
        server.reset_counters();
        let engine = contract
            .engine
            .as_ref()
            .unwrap_or_else(|| panic!("PROBE FAILED: candidate contract has no engine"));
        assert!(
            engine.has_delta_store(),
            "PROBE FAILED: candidate engine has no delta chunk store"
        );
        let selected_source = engine_source_with_delta(
            &target_os,
            &config,
            &contract.backend,
            target_os == "macos",
            engine.has_delta_store(),
            false,
        );
        assert_eq!(
            selected_source,
            EngineSource::DeltaChunks,
            "PROBE FAILED: updater chose {selected_source:?} instead of DeltaChunks"
        );
        assert!(
            engine_needs_package_for_host(
                &next_root,
                &config,
                &engine.id,
                &contract.backend,
                &target_os,
                &target_arch,
            ),
            "PROBE FAILED: updater did not detect changed engine"
        );

        let local_sources = if native_host {
            collect_local_engine_sources(&next_root, &config, bundled_engine.as_deref())
        } else {
            collect_local_engine_sources_for(
                &next_root,
                &config.public_key,
                &target_os,
                &target_arch,
                bundled_engine.as_deref(),
            )
        };
        assert!(
            !local_sources.is_empty(),
            "PROBE FAILED: no local engine sources seeded under {}",
            next_root.display()
        );

        let downloads_dir = next_root.join("updates");
        fs::create_dir_all(&downloads_dir).unwrap();
        let cancel = AtomicBool::new(false);
        let mut counted = 0u64;
        let app_stub = DownloadFile {
            name: APPLICATION_FILE.into(),
            url: format!("{base_url}/{APPLICATION_FILE}"),
            size: contract.size,
            sha256: contract.sha256.clone(),
            signature: String::new(),
        };

        let list = if native_host {
            let chosen = tauri::async_runtime::block_on(download_engine(
                engine,
                EngineSource::DeltaChunks,
                &app_stub,
                &downloads_dir,
                &config,
                &local_sources,
                contract.unpacked_size,
                &cancel,
                &mut |bytes| counted += bytes,
                |error| {
                    Err(invalid(format!(
                        "PROBE FAILED: delta updater fell back to full parts: {error}"
                    )))
                },
            ))
            .unwrap_or_else(|error| panic!("PROBE FAILED: download_engine: {error}"));
            assert_eq!(chosen, EngineSource::DeltaChunks);
            let (_, _, list) = verified_engine_list(
                &downloads_dir,
                engine,
                &config.public_key,
                &target_os,
                &target_arch,
            )
            .unwrap_or_else(|error| panic!("PROBE FAILED: verified_engine_list: {error}"));
            list
        } else {
            for file in engine_downloads(engine, EngineSource::DeltaChunks) {
                tauri::async_runtime::block_on(download_file(
                    file,
                    &downloads_dir,
                    &config,
                    &cancel,
                    &mut |bytes| counted += bytes,
                ))
                .unwrap_or_else(|error| {
                    panic!("PROBE FAILED: download_file {}: {error}", file.name)
                });
            }
            let (_, _, list) = verified_engine_list(
                &downloads_dir,
                engine,
                &config.public_key,
                &target_os,
                &target_arch,
            )
            .unwrap_or_else(|error| panic!("PROBE FAILED: verified_engine_list: {error}"));
            let chunks_file = engine.chunks.as_ref().unwrap();
            let index_bytes = read_verified(
                &downloads_dir.join(&chunks_file.name),
                chunks_file,
                &config.public_key,
            )
            .unwrap_or_else(|error| panic!("PROBE FAILED: read_verified chunks: {error}"));
            let cache_dir = delta_cache_dir(&downloads_dir, &engine.id);
            let build_dir = delta_build_engine_dir(&downloads_dir, &engine.id);
            let policy = delta_fetch_policy(&config);
            tauri::async_runtime::block_on(crate::engine_chunks::download_and_build_delta_engine(
                &index_bytes,
                &list,
                &engine.packs,
                &local_sources,
                &cache_dir,
                &build_dir,
                contract.unpacked_size,
                &policy,
                Arc::new(AtomicBool::new(false)),
                Arc::new(|_| {}),
            ))
            .unwrap_or_else(|error| {
                panic!("PROBE FAILED: download_and_build_delta_engine: {error}")
            });
            list
        };

        let chunks_file = engine.chunks.as_ref().unwrap();
        let index_bytes = read_verified(
            &downloads_dir.join(&chunks_file.name),
            chunks_file,
            &config.public_key,
        )
        .unwrap();
        let index = crate::engine_chunks::parse_and_verify_index(&index_bytes, &list)
            .unwrap_or_else(|error| panic!("PROBE FAILED: parse_and_verify_index: {error}"));
        let build_dir = delta_build_engine_dir(&downloads_dir, &engine.id);

        let full_archive_size: u64 = engine.parts.iter().map(|p| p.size).sum();
        let total_pack_bytes: u64 = index.packs.iter().map(|p| p.size).sum();
        let meta_bytes = server.meta_bytes.load(Ordering::SeqCst);
        let range_bytes = server.range_bytes.load(Ordering::SeqCst);
        let bytes_downloaded = meta_bytes + range_bytes;
        let range_requests = server.range_requests.load(Ordering::SeqCst);
        let full_archive_requests = server.full_archive_requests.load(Ordering::SeqCst);
        let packs_fetched = server.packs_fetched.lock().unwrap().len();
        let ranges_snapshot = server.ranges_fetched.lock().unwrap().clone();
        let chunks_fetched = count_chunks_covered(&index.packs, &index.chunks, &ranges_snapshot);
        let chunks_total = index.chunks.len();
        let chunks_reused = chunks_total.saturating_sub(chunks_fetched);

        assert_eq!(
            full_archive_requests, 0,
            "PROBE FAILED: delta update requested full archive parts ({full_archive_requests} requests)"
        );
        assert!(
            chunks_reused > 0,
            "PROBE FAILED: expected local chunk reuse, got chunks_reused=0/{chunks_total}"
        );
        assert!(
            bytes_downloaded < full_archive_size,
            "PROBE FAILED: downloaded {bytes_downloaded} bytes >= full archive {full_archive_size} bytes"
        );
        assert!(
            range_bytes < total_pack_bytes,
            "PROBE FAILED: range bytes {range_bytes} >= total pack bytes {total_pack_bytes}"
        );

        let handshake_result: String;
        let final_engine_dir: PathBuf;
        if native_host {
            let refused = std::cell::Cell::new(false);
            let work_tmp = tempfile::tempdir().unwrap();
            let mut hs_msg = String::from("not run");
            let (executable, _swap) = prepare_update_engine_for(
                &config,
                &engine.id,
                &contract.backend,
                Some(engine),
                EngineFrom::DeltaBuild {
                    build_dir: &build_dir,
                    refused: &refused,
                },
                &downloads_dir,
                &next_root,
                || Err(invalid("PROBE FAILED: wanted bundled worker")),
                |exe| {
                    let res = crate::headless_smoke::run_worker_handshake(
                        exe,
                        Duration::from_secs(300),
                        true,
                        work_tmp.path(),
                    );
                    hs_msg = match &res {
                        Ok(info) => format!("passed: {info:?}"),
                        Err(err) => format!("failed: {err}"),
                    };
                    res.map(|_| ()).map_err(AppError::Worker)
                },
                |files| {
                    Some(EngineMeta {
                        id: engine.id.clone(),
                        backend: contract.backend.clone(),
                        os: target_os.clone(),
                        arch: target_arch.clone(),
                        protocol_version: PROTOCOL_VERSION,
                        handshake_passed: true,
                        verified_install: true,
                        version: version.clone(),
                        files: files.to_vec(),
                    })
                },
                Some(&version),
                || Ok(()),
            )
            .unwrap_or_else(|error| panic!("PROBE FAILED: prepare_update_engine_for: {error}"));
            assert!(
                !refused.get(),
                "PROBE FAILED: delta build refused during adoption"
            );
            final_engine_dir = executable.parent().unwrap().to_path_buf();
            handshake_result = hs_msg;
        } else {
            let target_root = next_root.join("engines").join(&engine.id);
            fs::create_dir_all(&target_root).unwrap();
            let staging_engine_dir = target_root.join("engine");
            let adopted = crate::engine_chunks::adopt_built_engine(
                &build_dir,
                &staging_engine_dir,
                &list,
                Some(&index),
            )
            .unwrap_or_else(|error| panic!("PROBE FAILED: adopt_built_engine: {error}"));
            require_listed_files(&adopted, &list)
                .unwrap_or_else(|error| panic!("PROBE FAILED: require_listed_files: {error}"));
            list.write_into(&target_root).unwrap();
            final_engine_dir = staging_engine_dir;
            handshake_result = "skipped (cross-os target)".to_owned();
        }

        verify_engine_directory(&final_engine_dir, &list.files, EngineCheck::Full).unwrap_or_else(
            |error| panic!("PROBE FAILED: resulting engine failed full signed list check: {error}"),
        );

        report["engine_delta"] = serde_json::json!({
            "bytes_downloaded": bytes_downloaded,
            "meta_bytes": meta_bytes,
            "pack_range_bytes": range_bytes,
            "full_archive_size": full_archive_size,
            "total_pack_bytes": total_pack_bytes,
            "chunks_total": chunks_total,
            "chunks_fetched": chunks_fetched,
            "chunks_reused": chunks_reused,
            "packs_fetched": packs_fetched,
            "range_requests": range_requests,
            "full_archive_requests": full_archive_requests,
            "verified": true,
            "handshake": handshake_result,
        });
    }

    #[cfg(target_os = "macos")]
    if let (Some(running_bundle), Some(app_chunks)) =
        (app_bundle_seed.as_ref(), contract.app_chunks.as_ref())
    {
        server.reset_counters();
        let app_next_root = next_root
            .parent()
            .unwrap_or(&next_root)
            .join("next-app-delta");
        fs::create_dir_all(&app_next_root).unwrap();
        let downloads_dir = app_next_root.join("updates");
        fs::create_dir_all(&downloads_dir).unwrap();
        let cancel = AtomicBool::new(false);
        let mut counted = 0u64;
        let _ = counted;
        tauri::async_runtime::block_on(download_file(
            app_chunks,
            &downloads_dir,
            &config,
            &cancel,
            &mut |bytes| counted += bytes,
        ))
        .unwrap_or_else(|error| panic!("PROBE FAILED: download app_chunks: {error}"));

        let expected_list = if let Some(engine) = contract.engine.as_ref() {
            let list_file = engine.file_list().unwrap();
            tauri::async_runtime::block_on(download_file(
                &engine.manifest,
                &downloads_dir,
                &config,
                &cancel,
                &mut |bytes| counted += bytes,
            ))
            .unwrap_or_else(|error| panic!("PROBE FAILED: download engine manifest: {error}"));
            tauri::async_runtime::block_on(download_file(
                list_file,
                &downloads_dir,
                &config,
                &cancel,
                &mut |bytes| counted += bytes,
            ))
            .unwrap_or_else(|error| panic!("PROBE FAILED: download engine list: {error}"));
            let (_, _, list) = verified_engine_list(
                &downloads_dir,
                engine,
                &config.public_key,
                &target_os,
                &target_arch,
            )
            .unwrap_or_else(|error| panic!("PROBE FAILED: verified_engine_list: {error}"));
            Some(list)
        } else {
            None
        };

        let index_bytes = read_verified(
            &downloads_dir.join(&app_chunks.name),
            app_chunks,
            &config.public_key,
        )
        .unwrap_or_else(|error| panic!("PROBE FAILED: read_verified app_chunks: {error}"));
        let local_sources =
            collect_local_engine_sources(&app_next_root, &config, bundled_engine.as_deref());
        let cache_dir = app_delta_cache_dir(&downloads_dir, &version).unwrap();
        let build_root = app_delta_build_root(&downloads_dir, &version).unwrap();
        let policy = delta_fetch_policy(&config);

        let (app_index, built_bundle, _fetched) = tauri::async_runtime::block_on(
            crate::macos_bundle_installer::download_and_build_app_bundle(
                &index_bytes,
                &contract,
                &version,
                &key,
                &target_arch,
                expected_list.as_ref(),
                &contract.app_packs,
                Some(running_bundle.as_path()),
                &local_sources,
                &cache_dir,
                &build_root,
                &policy,
                Arc::new(AtomicBool::new(false)),
                |_| {},
                Arc::new(|_| {}),
            ),
        )
        .unwrap_or_else(|error| panic!("PROBE FAILED: download_and_build_app_bundle: {error}"));

        let exe_in_bundle = running_bundle.join(&app_index.executable_relpath);
        assert!(
            crate::macos_bundle_installer::can_delta_swap_bundle(&exe_in_bundle).is_ok(),
            "PROBE FAILED: seeded bundle is not delta-swap eligible at {}",
            exe_in_bundle.display()
        );
        crate::macos_bundle_installer::verify_built_app_bundle(&built_bundle, &app_index)
            .unwrap_or_else(|error| panic!("PROBE FAILED: verify_built_app_bundle: {error}"));

        let mut app_handshake = String::from("not run");
        if let (Some(engine), Some(list)) = (contract.engine.as_ref(), expected_list.as_ref()) {
            let adopted_dir = app_next_root
                .join("engines")
                .join(&engine.id)
                .join("engine");
            let refused = std::cell::Cell::new(false);
            let work_tmp = tempfile::tempdir().unwrap();
            let (executable, _swap) = prepare_update_engine_for(
                &config,
                &engine.id,
                &contract.backend,
                Some(engine),
                EngineFrom::AppBundleDir {
                    engine_dir: &built_bundle.join("Contents/Resources/engine"),
                    refused: &refused,
                },
                &downloads_dir,
                &app_next_root,
                || Err(invalid("PROBE FAILED: wanted bundled worker")),
                |exe| {
                    let res = crate::headless_smoke::run_worker_handshake(
                        exe,
                        Duration::from_secs(300),
                        true,
                        work_tmp.path(),
                    );
                    app_handshake = match &res {
                        Ok(info) => format!("passed: {info:?}"),
                        Err(err) => format!("failed: {err}"),
                    };
                    res.map(|_| ()).map_err(AppError::Worker)
                },
                |files| {
                    Some(EngineMeta {
                        id: engine.id.clone(),
                        backend: contract.backend.clone(),
                        os: target_os.clone(),
                        arch: target_arch.clone(),
                        protocol_version: PROTOCOL_VERSION,
                        handshake_passed: true,
                        verified_install: true,
                        version: version.clone(),
                        files: files.to_vec(),
                    })
                },
                Some(&version),
                || Ok(()),
            )
            .unwrap_or_else(|error| {
                panic!("PROBE FAILED: prepare_update_engine_for (AppBundleDir): {error}")
            });
            assert!(!refused.get());
            verify_engine_directory(
                executable.parent().unwrap_or(&adopted_dir),
                &list.files,
                EngineCheck::Full,
            )
            .unwrap_or_else(|error| {
                panic!("PROBE FAILED: macOS app-delta engine failed signed list check: {error}")
            });
        }

        let total_pack_bytes: u64 = app_index.packs.iter().map(|p| p.size).sum();
        let meta_bytes = server.meta_bytes.load(Ordering::SeqCst);
        let range_bytes = server.range_bytes.load(Ordering::SeqCst);
        let bytes_downloaded = meta_bytes + range_bytes;
        let range_requests = server.range_requests.load(Ordering::SeqCst);
        let full_archive_requests = server.full_archive_requests.load(Ordering::SeqCst);
        let packs_fetched = server.packs_fetched.lock().unwrap().len();
        let ranges_snapshot = server.ranges_fetched.lock().unwrap().clone();
        let chunks_fetched =
            count_chunks_covered(&app_index.packs, &app_index.chunks, &ranges_snapshot);
        let chunks_total = app_index.chunks.len();
        let chunks_reused = chunks_total.saturating_sub(chunks_fetched);

        assert_eq!(
            full_archive_requests, 0,
            "PROBE FAILED: macOS app delta requested full archive ({full_archive_requests} requests)"
        );
        assert!(
            chunks_reused > 0,
            "PROBE FAILED: expected local bundle chunk reuse, got chunks_reused=0/{chunks_total}"
        );
        assert!(
            bytes_downloaded < contract.size,
            "PROBE FAILED: macOS app delta downloaded {bytes_downloaded} >= full app archive {}",
            contract.size
        );
        assert!(
            range_bytes < total_pack_bytes,
            "PROBE FAILED: macOS app range bytes {range_bytes} >= total pack bytes {total_pack_bytes}"
        );

        report["app_delta"] = serde_json::json!({
            "bytes_downloaded": bytes_downloaded,
            "meta_bytes": meta_bytes,
            "pack_range_bytes": range_bytes,
            "full_archive_size": contract.size,
            "total_pack_bytes": total_pack_bytes,
            "chunks_total": chunks_total,
            "chunks_fetched": chunks_fetched,
            "chunks_reused": chunks_reused,
            "packs_fetched": packs_fetched,
            "range_requests": range_requests,
            "full_archive_requests": full_archive_requests,
            "verified": true,
            "handshake": app_handshake,
        });
    }

    #[cfg(not(target_os = "macos"))]
    let _ = app_bundle_seed;

    println!("LSR_DELTA_PROBE_RESULT={report}");
}
