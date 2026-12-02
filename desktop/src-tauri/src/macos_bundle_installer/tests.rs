use super::*;
use crate::engine_chunks::{
    ChunkingParams, PackUrl, DEFAULT_AVG_CHUNK, DEFAULT_MAX_CHUNK, DEFAULT_MIN_CHUNK,
    DEFAULT_PACK_TARGET_BYTES,
};
use crate::engine_files::EngineFileList;
use crate::updates::DownloadFile;
use std::sync::atomic::AtomicU64;
use tempfile::TempDir;

fn make_deterministic_bytes(seed: u8, len: usize) -> Vec<u8> {
    let mut state: u64 = 0x9e37_79b9_7f4a_7c15 ^ (seed as u64);
    let mut out = Vec::with_capacity(len);
    for _ in 0..len {
        state = state
            .wrapping_mul(6364136223846793005)
            .wrapping_add(1442695040888963407);
        out.push((state >> 56) as u8);
    }
    out
}

fn write_exec_script(path: &Path, version: &str) {
    fs::create_dir_all(path.parent().unwrap()).unwrap();
    let script = format!("#!/bin/sh\nif [ \"$1\" = \"--headless-update-version\" ]; then\n  echo \"{version}\"\n  exit 0\nfi\nexit 0\n");
    fs::write(path, script).unwrap();
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        fs::set_permissions(path, fs::Permissions::from_mode(0o755)).unwrap();
    }
}

fn create_sample_app_bundle(
    root: &Path,
    version: &str,
    shared_blob: &[u8],
    changing_blob: &[u8],
    with_symlinks: bool,
) -> (PathBuf, PathBuf, PathBuf) {
    let app = root.join("LocalSR.app");
    fs::create_dir_all(app.join("Contents/MacOS")).unwrap();
    fs::create_dir_all(app.join("Contents/Resources/engine/lib")).unwrap();
    fs::create_dir_all(app.join("Contents/Frameworks/Sample.framework/Versions/A")).unwrap();
    fs::create_dir_all(app.join("Contents/PlugIns")).unwrap();

    fs::write(
        app.join("Contents/Info.plist"),
        format!(
            "<?xml version=\"1.0\"?><plist><dict><key>CFBundleShortVersionString</key><string>{version}</string></dict></plist>\n"
        ),
    )
    .unwrap();
    write_exec_script(&app.join("Contents/MacOS/localsr-next"), version);
    fs::write(
        app.join("Contents/Frameworks/Sample.framework/Versions/A/Sample"),
        shared_blob,
    )
    .unwrap();
    fs::write(app.join("Contents/Resources/app.dat"), changing_blob).unwrap();

    // Bundled engine files (regular files only, zero links).
    let worker_path = app.join("Contents/Resources/engine/localsr-worker");
    write_exec_script(&worker_path, version);
    fs::write(
        app.join("Contents/Resources/engine/lib/weights.bin"),
        shared_blob,
    )
    .unwrap();
    fs::write(
        app.join("Contents/Resources/engine/lib/meta.txt"),
        format!("engine-{version}\n"),
    )
    .unwrap();

    #[cfg(unix)]
    if with_symlinks {
        std::os::unix::fs::symlink(
            "A",
            app.join("Contents/Frameworks/Sample.framework/Versions/Current"),
        )
        .unwrap();
        std::os::unix::fs::symlink(
            "Versions/Current/Sample",
            app.join("Contents/Frameworks/Sample.framework/Sample"),
        )
        .unwrap();
    }

    // Write matching archive stub + engine-files.json document.
    let archive = root.join(format!("LocalSR-v{version}-macOS-arm64.app.tar.gz"));
    fs::write(&archive, format!("archive-bytes-{version}")).unwrap();

    let engine_dir = app.join("Contents/Resources/engine");
    let mut engine_entries = Vec::new();
    for rel in ["lib/meta.txt", "lib/weights.bin", "localsr-worker"] {
        let (size, sha256) = engine_payload::sha256_file(&engine_dir.join(rel)).unwrap();
        engine_entries.push(serde_json::json!({
            "path": rel,
            "size": size,
            "sha256": sha256,
        }));
    }
    let engine_files_json = serde_json::json!({
        "schema_version": 1,
        "engine_id": "macos-arm64-mps-0123456789ab",
        "version": version,
        "os": "macos",
        "arch": "aarch64",
        "backend": "MPS",
        "protocol_version": PROTOCOL_VERSION,
        "parts": [{"filename": "engine.tar.gz.part-0001", "size": 123, "sha256": "a".repeat(64)}],
        "files": engine_entries,
    });
    let engine_files = root.join(format!("LocalSR-v{version}-macOS-arm64.engine-files.json"));
    fs::write(
        &engine_files,
        serde_json::to_vec_pretty(&engine_files_json).unwrap(),
    )
    .unwrap();

    (app, archive, engine_files)
}

fn sample_meta(version: &str) -> AppBundleBuildMeta {
    AppBundleBuildMeta {
        version: version.to_owned(),
        channel: "beta".to_owned(),
        target: "darwin-aarch64-mps-native".to_owned(),
        os: "macos".to_owned(),
        arch: "aarch64".to_owned(),
        backend: "mps".to_owned(),
        kind: "native".to_owned(),
        engine_id: "macos-arm64-mps-0123456789ab".to_owned(),
        executable_relpath: "Contents/MacOS/localsr-next".to_owned(),
    }
}

fn sample_contract(archive_path: &Path, unpacked_size: u64) -> ReleaseContract {
    let (size, sha256) = engine_payload::sha256_file(archive_path).unwrap();
    ReleaseContract {
        channel: "beta".into(),
        backend: "mps".into(),
        kind: "native".into(),
        protocol: PROTOCOL_VERSION,
        engine_id: "macos-arm64-mps-0123456789ab".into(),
        size,
        unpacked_size,
        sha256,
        parts: Vec::new(),
        statement_v2: String::new(),
        statement_v2_signature: String::new(),
        engine: None,
        app_chunks: None,
        app_packs: Vec::new(),
    }
}

#[test]
fn symlink_validation_accepts_internal_relative_and_rejects_escapes_and_engine_links() {
    validate_bundle_symlink_target("Contents/Frameworks/Foo.framework/Versions/Current", "A")
        .unwrap();
    validate_bundle_symlink_target(
        "Contents/Frameworks/Foo.framework/Foo",
        "Versions/Current/Foo",
    )
    .unwrap();
    validate_bundle_symlink_target("Contents/Frameworks/A/B/link", "../C/target").unwrap();

    // Escaping bundle root.
    assert!(validate_bundle_symlink_target("Contents/MacOS/evil", "../../etc/passwd").is_err());
    assert!(validate_bundle_symlink_target("Contents/MacOS/evil", "../../../etc/passwd").is_err());
    assert!(validate_bundle_symlink_target("Contents/MacOS/evil", "../..").is_err());
    // Absolute or malformed target.
    assert!(
        validate_bundle_symlink_target("Contents/Frameworks/x", "/usr/lib/libfoo.dylib").is_err()
    );
    assert!(validate_bundle_symlink_target("Contents/Frameworks/x", "").is_err());
    assert!(validate_bundle_symlink_target("Contents/Frameworks/x", "a//b").is_err());
    assert!(validate_bundle_symlink_target("Contents/Frameworks/x", "a\\b").is_err());
    // Protected bundle paths and bundled engine.
    assert!(validate_bundle_symlink_target("Contents/Info.plist", "Other.plist").is_err());
    assert!(validate_bundle_symlink_target("Contents/Resources", "Other").is_err());
    assert!(validate_bundle_symlink_target("Contents/Resources/engine", "other").is_err());
    assert!(
        validate_bundle_symlink_target("Contents/Resources/engine/lib/a.dylib", "b.dylib").is_err()
    );
}

#[test]
fn build_and_verify_app_bundle_chunk_store_round_trip_and_tamper_rejection() {
    let dir = TempDir::new().unwrap();
    let shared = make_deterministic_bytes(1, 256 * 1024);
    let changing = make_deterministic_bytes(2, 96 * 1024);
    let (app, archive, engine_files) =
        create_sample_app_bundle(dir.path(), "0.7.0", &shared, &changing, cfg!(unix));

    let out_dir = dir.path().join("store");
    let built = build_app_bundle_chunk_store(
        &app,
        &archive,
        Some(&engine_files),
        &out_dir,
        "LocalSR-v0.7.0-macOS-arm64",
        sample_meta("0.7.0"),
        ChunkingParams {
            min: DEFAULT_MIN_CHUNK,
            avg: DEFAULT_AVG_CHUNK,
            max: DEFAULT_MAX_CHUNK,
            ..ChunkingParams::default()
        },
        3,
        DEFAULT_PACK_TARGET_BYTES,
    )
    .unwrap();

    assert!(built.index_path.is_file());
    assert_eq!(built.pack_paths.len(), 1);
    assert!(built
        .index
        .empty_dirs
        .contains(&"Contents/PlugIns".to_owned()));
    if cfg!(unix) {
        assert_eq!(built.index.symlinks.len(), 2);
    }

    let verified =
        verify_app_bundle_chunk_store(&built.index_path, &archive, Some(&engine_files), &out_dir)
            .unwrap();
    assert_eq!(verified.version, "0.7.0");
    assert_eq!(verified.files.len(), built.index.files.len());

    // Tampered archive breaks archive_sha256 binding.
    let bad_archive = dir.path().join("wrong.app.tar.gz");
    fs::write(&bad_archive, b"different-archive").unwrap();
    assert!(verify_app_bundle_chunk_store(
        &built.index_path,
        &bad_archive,
        Some(&engine_files),
        &out_dir,
    )
    .is_err());

    // Tampered pack byte fails chunk digest check.
    let mut pack_bytes = fs::read(&built.pack_paths[0]).unwrap();
    let mid = pack_bytes.len() / 2;
    pack_bytes[mid] ^= 0xff;
    fs::write(&built.pack_paths[0], &pack_bytes).unwrap();
    assert!(verify_app_bundle_chunk_store(
        &built.index_path,
        &archive,
        Some(&engine_files),
        &out_dir,
    )
    .is_err());
}

#[test]
fn parse_and_verify_rejects_mismatched_contract_and_case_aliases() {
    let dir = TempDir::new().unwrap();
    let shared = make_deterministic_bytes(3, 64 * 1024);
    let changing = make_deterministic_bytes(4, 32 * 1024);
    let (app, archive, engine_files) =
        create_sample_app_bundle(dir.path(), "0.7.1", &shared, &changing, false);
    let out_dir = dir.path().join("store");
    let built = build_app_bundle_chunk_store(
        &app,
        &archive,
        Some(&engine_files),
        &out_dir,
        "LocalSR-v0.7.1-macOS-arm64",
        sample_meta("0.7.1"),
        ChunkingParams::default(),
        3,
        DEFAULT_PACK_TARGET_BYTES,
    )
    .unwrap();
    let compressed = fs::read(&built.index_path).unwrap();
    let list = EngineFileList::parse_unsigned(&fs::read(&engine_files).unwrap()).unwrap();
    let total_unpacked: u64 = built.index.files.iter().map(|f| f.size).sum();
    let contract = sample_contract(&archive, total_unpacked + 1024);

    // Valid contract passes.
    parse_and_verify_app_bundle_index(
        &compressed,
        &contract,
        "0.7.1",
        "darwin-aarch64-mps-native",
        "aarch64",
        Some(&list),
    )
    .unwrap();

    // Wrong version fails.
    assert!(parse_and_verify_app_bundle_index(
        &compressed,
        &contract,
        "0.7.2",
        "darwin-aarch64-mps-native",
        "aarch64",
        Some(&list),
    )
    .is_err());

    // Wrong archive_sha256 fails.
    let mut bad_contract = contract.clone();
    bad_contract.sha256 = "0".repeat(64);
    assert!(parse_and_verify_app_bundle_index(
        &compressed,
        &bad_contract,
        "0.7.1",
        "darwin-aarch64-mps-native",
        "aarch64",
        Some(&list),
    )
    .is_err());

    // Case-colliding symlink and empty_dir rejected by validate_app_bundle_structure.
    let mut bad_index = built.index.clone();
    bad_index.empty_dirs.push("Contents/plugins".to_owned());
    bad_index.empty_dirs.sort();
    assert!(validate_app_bundle_structure(&bad_index, Some(&list)).is_err());
}

#[test]
fn adopt_engine_from_bundle_dir_verifies_and_rejects_tamper() {
    let dir = TempDir::new().unwrap();
    let shared = make_deterministic_bytes(5, 64 * 1024);
    let changing = make_deterministic_bytes(6, 16 * 1024);
    let (app, _archive, engine_files) =
        create_sample_app_bundle(dir.path(), "0.7.0", &shared, &changing, false);
    let list = EngineFileList::parse_unsigned(&fs::read(&engine_files).unwrap()).unwrap();

    let staged = dir.path().join("staged-engine");
    let adopted =
        adopt_engine_from_bundle_dir(&app.join("Contents/Resources/engine"), &staged, &list)
            .unwrap();
    assert_eq!(adopted.len(), 3);

    // Mutate one file inside the bundle engine and verify adoption refuses it.
    fs::write(
        app.join("Contents/Resources/engine/lib/meta.txt"),
        b"tampered",
    )
    .unwrap();
    let staged2 = dir.path().join("staged-engine-2");
    assert!(
        adopt_engine_from_bundle_dir(&app.join("Contents/Resources/engine"), &staged2, &list)
            .is_err()
    );
}

#[test]
fn running_bundle_and_parent_writability_checks() {
    let dir = TempDir::new().unwrap();
    let bundle = dir.path().join("LocalSR.app");
    let exe = bundle.join("Contents/MacOS/localsr-next");
    write_exec_script(&exe, "0.7.0");

    let found = running_macos_app_bundle(&exe).unwrap();
    assert_eq!(found, fs::canonicalize(&bundle).unwrap());
    assert!(can_delta_swap_bundle(&exe).is_ok());

    // Non-.app path rejected.
    let plain_exe = dir.path().join("plain/localsr-next");
    write_exec_script(&plain_exe, "0.7.0");
    assert!(running_macos_app_bundle(&plain_exe).is_err());

    // App Translocation path rejected.
    let transloc_exe = dir
        .path()
        .join("AppTranslocation/ABC/d/LocalSR.app/Contents/MacOS/localsr-next");
    write_exec_script(&transloc_exe, "0.7.0");
    assert!(running_macos_app_bundle(&transloc_exe).is_err());

    // Non-writable parent rejected (when not running as root).
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        let ro_parent = dir.path().join("ro-apps");
        let ro_bundle = ro_parent.join("LocalSR.app");
        let ro_exe = ro_bundle.join("Contents/MacOS/localsr-next");
        write_exec_script(&ro_exe, "0.7.0");
        fs::set_permissions(&ro_parent, fs::Permissions::from_mode(0o555)).unwrap();
        let writable = can_write_bundle_parent(&ro_parent);
        fs::set_permissions(&ro_parent, fs::Permissions::from_mode(0o755)).unwrap();
        if unsafe { libc::geteuid() } != 0 {
            assert!(!writable);
        }
    }
}

#[tokio::test]
async fn end_to_end_http_range_delta_bundle_download_and_server_200_fallback() {
    use axum::{
        body::Body,
        extract::{Path as AxumPath, State},
        http::{header, HeaderMap, StatusCode},
        response::Response,
        routing::get,
        Router,
    };

    let dir = TempDir::new().unwrap();
    // 1 MiB shared payload (identical across v1 and v2) + 32 KiB changing payload.
    let shared = make_deterministic_bytes(11, 1024 * 1024);
    let changing_v1 = make_deterministic_bytes(12, 32 * 1024);
    let changing_v2 = make_deterministic_bytes(13, 32 * 1024);

    let v1_root = dir.path().join("v1");
    let v2_root = dir.path().join("v2");
    fs::create_dir_all(&v1_root).unwrap();
    fs::create_dir_all(&v2_root).unwrap();
    let (v1_app, _, _) =
        create_sample_app_bundle(&v1_root, "0.7.0", &shared, &changing_v1, cfg!(unix));
    let (v2_app, v2_archive, v2_engine_files) =
        create_sample_app_bundle(&v2_root, "0.7.1", &shared, &changing_v2, cfg!(unix));

    let store_dir = dir.path().join("store");
    let built = build_app_bundle_chunk_store(
        &v2_app,
        &v2_archive,
        Some(&v2_engine_files),
        &store_dir,
        "LocalSR-v0.7.1-macOS-arm64",
        sample_meta("0.7.1"),
        ChunkingParams::default(),
        3,
        DEFAULT_PACK_TARGET_BYTES,
    )
    .unwrap();
    let pack_total: u64 = built.index.packs.iter().map(|p| p.size).sum();

    #[derive(Clone)]
    struct ServerState {
        store_dir: PathBuf,
        bytes_served: Arc<AtomicU64>,
        force_200: Arc<AtomicBool>,
    }

    async fn serve_pack(
        AxumPath(name): AxumPath<String>,
        State(st): State<ServerState>,
        headers: HeaderMap,
    ) -> Response {
        let data = fs::read(st.store_dir.join(&name)).unwrap();
        if st.force_200.load(Ordering::SeqCst) {
            return Response::builder()
                .status(StatusCode::OK)
                .body(Body::from(data))
                .unwrap();
        }
        let range = headers
            .get(header::RANGE)
            .and_then(|v| v.to_str().ok())
            .unwrap();
        let span = range.strip_prefix("bytes=").unwrap();
        let (s, e) = span.split_once('-').unwrap();
        let start: usize = s.parse().unwrap();
        let end: usize = e.parse().unwrap();
        let slice = data[start..=end].to_vec();
        st.bytes_served
            .fetch_add(slice.len() as u64, Ordering::SeqCst);
        Response::builder()
            .status(StatusCode::PARTIAL_CONTENT)
            .header(
                header::CONTENT_RANGE,
                format!("bytes {start}-{end}/{}", data.len()),
            )
            .body(Body::from(slice))
            .unwrap()
    }

    let state = ServerState {
        store_dir: store_dir.clone(),
        bytes_served: Arc::new(AtomicU64::new(0)),
        force_200: Arc::new(AtomicBool::new(false)),
    };
    let app = Router::new()
        .route("/packs/{name}", get(serve_pack))
        .with_state(state.clone());
    let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let addr = listener.local_addr().unwrap();
    let server = tokio::spawn(async move {
        axum::serve(listener, app).await.unwrap();
    });

    let pack_urls: Vec<PackUrl> = built
        .index
        .packs
        .iter()
        .map(|p| PackUrl {
            name: p.name.clone(),
            url: format!("http://{addr}/packs/{}", p.name),
        })
        .collect();
    let index_bytes = fs::read(&built.index_path).unwrap();
    let list = EngineFileList::parse_unsigned(&fs::read(&v2_engine_files).unwrap()).unwrap();
    let total_unpacked: u64 = built.index.files.iter().map(|f| f.size).sum();
    let contract = sample_contract(&v2_archive, total_unpacked + 4096);

    let cache_dir = dir.path().join("cache");
    let build_root = dir.path().join("build");
    let planned = Arc::new(AtomicU64::new(0));
    let planned_cb = planned.clone();
    let (_, built_bundle, fetched) = download_and_build_app_bundle(
        &index_bytes,
        &contract,
        "0.7.1",
        "darwin-aarch64-mps-native",
        "aarch64",
        Some(&list),
        &pack_urls,
        Some(&v1_app),
        &[],
        &cache_dir,
        &build_root,
        true,
        Arc::new(AtomicBool::new(false)),
        move |n| planned_cb.store(n, Ordering::SeqCst),
        Arc::new(|_| {}),
    )
    .await
    .unwrap();

    // Must transfer far less than the full pack size (only the ~32 KiB changing file + metadata).
    let served = state.bytes_served.load(Ordering::SeqCst);
    assert_eq!(served, fetched);
    assert_eq!(planned.load(Ordering::SeqCst), fetched);
    assert!(
        fetched * 4 < pack_total,
        "expected delta download ({fetched}) to be <25% of full pack ({pack_total})"
    );
    verify_built_app_bundle(&built_bundle, &built.index).unwrap();

    // Second attempt with empty cache against a server returning HTTP 200 (ignoring Range)
    // must fail cleanly so the updater falls back to Step 0 `.app.tar.gz`.
    state.force_200.store(true, Ordering::SeqCst);
    let cache2 = dir.path().join("cache2");
    let build2 = dir.path().join("build2");
    let err = download_and_build_app_bundle(
        &index_bytes,
        &contract,
        "0.7.1",
        "darwin-aarch64-mps-native",
        "aarch64",
        Some(&list),
        &pack_urls,
        Some(&v1_app),
        &[],
        &cache2,
        &build2,
        true,
        Arc::new(AtomicBool::new(false)),
        |_| {},
        Arc::new(|_| {}),
    )
    .await;
    assert!(err.is_err());

    server.abort();
}

#[cfg(target_os = "macos")]
#[test]
fn real_macos_atomic_bundle_swap_rollback_and_crash_recovery_matrix() {
    let setup = |dir: &Path| -> (PathBuf, PathBuf, AppBundleChunkIndex, PathBuf) {
        let shared = make_deterministic_bytes(21, 64 * 1024);
        let c1 = make_deterministic_bytes(22, 8 * 1024);
        let c2 = make_deterministic_bytes(23, 8 * 1024);
        let apps = dir.join("Applications");
        let build_src = dir.join("build-src");
        let store = dir.join("store");
        fs::create_dir_all(&apps).unwrap();
        fs::create_dir_all(&build_src).unwrap();

        let (v1_app, _, _) = create_sample_app_bundle(&apps, "0.7.0", &shared, &c1, true);
        let (v2_app, v2_archive, v2_engine_files) =
            create_sample_app_bundle(&build_src, "0.7.1", &shared, &c2, true);
        let built = build_app_bundle_chunk_store(
            &v2_app,
            &v2_archive,
            Some(&v2_engine_files),
            &store,
            "LocalSR-v0.7.1-macOS-arm64",
            sample_meta("0.7.1"),
            ChunkingParams::default(),
            3,
            DEFAULT_PACK_TARGET_BYTES,
        )
        .unwrap();
        let journal = dir.join(MACOS_SWAP_JOURNAL);
        (v1_app, v2_app, built.index, journal)
    };

    // 1. Happy path atomic swap via real libc::renamex_np(RENAME_SWAP).
    {
        let dir = TempDir::new().unwrap();
        let (current, built_bundle, index, journal) = setup(dir.path());
        swap_macos_app_bundle_with(
            &current,
            &built_bundle,
            &index,
            &journal,
            updates::require_newer_executable,
            |_cur, staged, idx| default_post_swap_check(staged, idx),
            default_post_swap_check,
        )
        .unwrap();
        assert_eq!(
            updates::read_executable_update_version(&current.join(&index.executable_relpath))
                .unwrap(),
            "0.7.1"
        );
        assert!(!journal.exists());
        // No leftover `.LocalSR.app.new-*` sibling directory.
        let leftovers: Vec<_> = fs::read_dir(current.parent().unwrap())
            .unwrap()
            .flatten()
            .filter(|e| {
                e.file_name()
                    .to_string_lossy()
                    .starts_with(".LocalSR.app.new-")
            })
            .collect();
        assert!(leftovers.is_empty());

        // Downgrade / replay guard refuses re-swapping same version over 0.7.1.
        assert!(swap_macos_app_bundle_with(
            &current,
            &built_bundle,
            &index,
            &journal,
            updates::require_newer_executable,
            |_cur, staged, idx| default_post_swap_check(staged, idx),
            default_post_swap_check,
        )
        .is_err());
    }

    // 2. Post-swap check failure rolls back immediately via renamex_np(RENAME_SWAP).
    {
        let dir = TempDir::new().unwrap();
        let (current, built_bundle, index, journal) = setup(dir.path());
        let res = swap_macos_app_bundle_with(
            &current,
            &built_bundle,
            &index,
            &journal,
            updates::require_newer_executable,
            |_cur, staged, idx| default_post_swap_check(staged, idx),
            |_installed, _idx| Err(invalid("injected post-swap smoke failure")),
        );
        assert!(res.is_err());
        assert_eq!(
            updates::read_executable_update_version(&current.join(&index.executable_relpath))
                .unwrap(),
            "0.7.0"
        );
        assert!(!journal.exists());
    }

    // 3. Exhaustive fault-injection crash matrix across EVERY durable step + startup recovery.
    let recorded_steps = {
        let dir = TempDir::new().unwrap();
        let (current, built_bundle, index, journal) = setup(dir.path());
        update_storage::fault::arm(None);
        swap_macos_app_bundle_with(
            &current,
            &built_bundle,
            &index,
            &journal,
            updates::require_newer_executable,
            |_cur, staged, idx| default_post_swap_check(staged, idx),
            default_post_swap_check,
        )
        .unwrap();
        update_storage::fault::seen()
    };
    assert!(
        recorded_steps.contains(&"macos-swap-renamex")
            && recorded_steps.contains(&"macos-journal-cleaning"),
        "expected macos swap steps in trace: {recorded_steps:?}"
    );
    // Commit point is the atomic rename inside `write_macos_swap_journal(Cleaning)`:
    // `macos-journal-cleaning` (+0) -> `atomic-rename` (+1, before rename) -> `atomic-sync` (+2, after rename).
    let commit_index = recorded_steps
        .iter()
        .position(|&s| s == "macos-journal-cleaning")
        .unwrap()
        + 2;
    let swap_index = recorded_steps
        .iter()
        .position(|&s| s == "macos-swap-renamex")
        .unwrap();

    for (idx, step) in recorded_steps.iter().enumerate() {
        let dir = TempDir::new().unwrap();
        let (current, built_bundle, index, journal) = setup(dir.path());

        update_storage::fault::arm(Some((idx, update_storage::fault::Mode::Crash)));
        let outcome = update_storage::fault::crashed(|| {
            let _ = swap_macos_app_bundle_with(
                &current,
                &built_bundle,
                &index,
                &journal,
                updates::require_newer_executable,
                |_cur, staged, idx| default_post_swap_check(staged, idx),
                default_post_swap_check,
            );
        });
        update_storage::fault::arm(None);
        assert!(
            outcome.is_err(),
            "expected injected crash at #{idx} ({step})"
        );

        let restored = recover_interrupted_macos_swap(&journal).unwrap();
        let expected_after_recovery = if idx >= commit_index {
            "0.7.1"
        } else {
            "0.7.0"
        };
        let expect_rollback = idx > swap_index && idx < commit_index;
        assert_eq!(
            restored.is_some(),
            expect_rollback,
            "unexpected rollback flag after crash at #{idx} ({step})"
        );
        assert_eq!(
            updates::read_executable_update_version(&current.join(&index.executable_relpath))
                .unwrap(),
            expected_after_recovery,
            "wrong version after recovery from crash at #{idx} ({step})"
        );
        assert!(
            !journal.exists(),
            "journal was not removed after recovery from crash at #{idx} ({step})"
        );
        let leftovers: Vec<_> = fs::read_dir(current.parent().unwrap())
            .unwrap()
            .flatten()
            .filter(|e| {
                e.file_name()
                    .to_string_lossy()
                    .starts_with(".LocalSR.app.new-")
            })
            .collect();
        assert!(
            leftovers.is_empty(),
            "leftover staged bundle after recovery from crash at #{idx} ({step})"
        );
    }
}

#[test]
fn validate_contract_rejects_half_configured_or_colliding_app_chunks() {
    let mut contract = ReleaseContract {
        channel: "beta".into(),
        backend: "mps".into(),
        kind: "native".into(),
        protocol: PROTOCOL_VERSION,
        engine_id: "macos-arm64-mps-0123456789ab".into(),
        size: 100,
        unpacked_size: 200,
        sha256: "a".repeat(64),
        parts: Vec::new(),
        statement_v2: String::new(),
        statement_v2_signature: String::new(),
        engine: None,
        app_chunks: Some(DownloadFile {
            name: "LocalSR.app-chunks.json.zst".into(),
            url: "https://example.com/a".into(),
            size: 50,
            sha256: "b".repeat(64),
            signature: "sig".into(),
        }),
        app_packs: Vec::new(),
    };
    assert!(!contract.has_app_delta_store());
    contract.app_packs.push(PackUrl {
        name: "LocalSR.app-chunks.pack-0001".into(),
        url: "https://example.com/p1".into(),
    });
    assert!(contract.has_app_delta_store());
}
