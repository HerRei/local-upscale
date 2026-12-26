use super::*;
use crate::engine_chunks::PackUrl;
// The chunked install tests run on Unix only.
#[cfg(unix)]
use crate::engine_chunks::{
    ChunkingParams, DEFAULT_AVG_CHUNK, DEFAULT_MAX_CHUNK, DEFAULT_MIN_CHUNK,
    DEFAULT_PACK_TARGET_BYTES,
};
use crate::engine_files::EngineFileList;
use crate::updates::DownloadFile;
#[cfg(unix)]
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

fn write_sample_app_tar_gz(app_dir: &Path, archive_path: &Path) {
    let file = File::create(archive_path).unwrap();
    let gz = flate2::write::GzEncoder::new(file, flate2::Compression::fast());
    let mut builder = tar::Builder::new(gz);
    let bundle_name = app_dir.file_name().unwrap().to_str().unwrap();

    fn append_dir_recursive<W: io::Write>(
        builder: &mut tar::Builder<W>,
        root: &Path,
        dir: &Path,
        bundle_name: &str,
    ) {
        let rel = dir.strip_prefix(root).unwrap();
        let tar_path = if rel.as_os_str().is_empty() {
            bundle_name.to_owned()
        } else {
            format!(
                "{bundle_name}/{}",
                engine_payload::canonical_relative_path(rel)
            )
        };
        let mut dir_hdr = tar::Header::new_gnu();
        dir_hdr.set_entry_type(tar::EntryType::Directory);
        dir_hdr.set_mode(0o755);
        dir_hdr.set_size(0);
        dir_hdr.set_cksum();
        builder
            .append_data(&mut dir_hdr, &tar_path, io::empty())
            .unwrap();

        let mut children: Vec<PathBuf> = fs::read_dir(dir)
            .unwrap()
            .map(|e| e.unwrap().path())
            .collect();
        children.sort();
        for child in children {
            let child_rel = child.strip_prefix(root).unwrap();
            let child_tar = format!(
                "{bundle_name}/{}",
                engine_payload::canonical_relative_path(child_rel)
            );
            let meta = fs::symlink_metadata(&child).unwrap();
            if meta.file_type().is_symlink() {
                let target = fs::read_link(&child).unwrap();
                let mut hdr = tar::Header::new_gnu();
                hdr.set_entry_type(tar::EntryType::Symlink);
                hdr.set_mode(0o777);
                hdr.set_size(0);
                builder.append_link(&mut hdr, &child_tar, &target).unwrap();
            } else if meta.file_type().is_dir() {
                append_dir_recursive(builder, root, &child, bundle_name);
            } else if meta.file_type().is_file() {
                let data = fs::read(&child).unwrap();
                let mode = file_mode_of(&child).unwrap();
                let mut hdr = tar::Header::new_gnu();
                hdr.set_entry_type(tar::EntryType::Regular);
                hdr.set_mode(mode);
                hdr.set_size(data.len() as u64);
                hdr.set_cksum();
                builder
                    .append_data(&mut hdr, &child_tar, data.as_slice())
                    .unwrap();
            }
        }
    }

    append_dir_recursive(&mut builder, app_dir, app_dir, bundle_name);
    let gz = builder.into_inner().unwrap();
    gz.finish().unwrap();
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

    #[cfg(not(unix))]
    let _ = with_symlinks;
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

    // Write a real matching `.app.tar.gz` archive of `app` + engine-files.json document.
    let archive = root.join(format!("LocalSR-v{version}-macOS-arm64.app.tar.gz"));
    write_sample_app_tar_gz(&app, &archive);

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

#[cfg(unix)]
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

#[cfg(unix)]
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
        mlx_component: None,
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

#[cfg(unix)]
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

#[cfg(unix)]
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

#[cfg(unix)]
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
    let policy = FetchPolicy::loopback_test();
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
        &policy,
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
        &policy,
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

        let restored =
            recover_interrupted_macos_swap_with(&journal, &current, |_, _| Ok(())).unwrap();
        let expected_after_recovery = if idx >= commit_index {
            "0.7.1"
        } else {
            "0.7.0"
        };
        let expect_rollback = idx > swap_index && idx < commit_index;
        assert_eq!(
            matches!(
                restored,
                MacosSwapRecovery::RolledBack | MacosSwapRecovery::RolledBackNeedsCleanup
            ),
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

    // 4. A forged journal pointing at an unrelated `.app` bundle must be rejected without
    //    executing anything or modifying either bundle.
    {
        let dir = TempDir::new().unwrap();
        let (running, _built, index, journal) = setup(dir.path());
        let other_root = dir.path().join("Other");
        fs::create_dir_all(&other_root).unwrap();
        let marker = dir.path().join("pwned.txt");
        let other_app = other_root.join("Victim.app");
        let other_exe = other_app.join(&index.executable_relpath);
        fs::create_dir_all(other_exe.parent().unwrap()).unwrap();
        fs::write(
            &other_exe,
            format!("#!/bin/sh\necho pwned > \"{}\"\n", marker.display()),
        )
        .unwrap();
        apply_file_mode(&other_exe, MODE_EXEC).unwrap();
        let forged_staged =
            other_root.join(format!(".Victim.app.new-{}.app", uuid::Uuid::new_v4()));
        fs::create_dir_all(&forged_staged).unwrap();
        let forged = MacosSwapJournal {
            current: other_app.clone(),
            staged: forged_staged.clone(),
            expected_version: "0.7.1".into(),
            executable_relpath: index.executable_relpath.clone(),
            old_bundle_id: bundle_file_id(&other_app).unwrap(),
            new_bundle_id: Some(bundle_file_id(&forged_staged).unwrap()),
            phase: MacosSwapPhase::Swapping,
        };
        fs::write(&journal, serde_json::to_vec(&forged).unwrap()).unwrap();
        assert!(recover_interrupted_macos_swap(&journal, &running).is_err());
        assert!(
            !marker.exists(),
            "recovery must never execute journal paths"
        );
        assert!(other_app.is_dir() && forged_staged.is_dir());

        // Even for the real running bundle, an unauthenticated/unsigned sibling bundle must be
        // refused by production `recover_interrupted_macos_swap` without swapping.
        let unauth_staged = running
            .parent()
            .unwrap()
            .join(format!(".LocalSR.app.new-{}.app", uuid::Uuid::new_v4()));
        fs::create_dir_all(&unauth_staged).unwrap();
        let unauth = MacosSwapJournal {
            current: running.clone(),
            staged: unauth_staged.clone(),
            expected_version: "0.7.1".into(),
            executable_relpath: index.executable_relpath.clone(),
            old_bundle_id: bundle_file_id(&unauth_staged).unwrap(),
            new_bundle_id: Some(bundle_file_id(&running).unwrap()),
            phase: MacosSwapPhase::Swapping,
        };
        fs::write(&journal, serde_json::to_vec(&unauth).unwrap()).unwrap();
        assert!(recover_interrupted_macos_swap(&journal, &running).is_err());
    }

    // 5. If `atomic-sync` fails AFTER Cleaning rename, commit durability is NOT established so
    //    swap returns RecoveryRequired (keeping downloads & journal for startup reconciliation);
    //    whereas a failure AFTER Cleaning is durably synced (`macos-cleanup-old`) returns
    //    CommittedNeedsCleanup!
    {
        let dir = TempDir::new().unwrap();
        let (current, built_bundle, index, journal) = setup(dir.path());
        update_storage::fault::arm(Some((commit_index, update_storage::fault::Mode::Fail)));
        let err = swap_macos_app_bundle_with(
            &current,
            &built_bundle,
            &index,
            &journal,
            updates::require_newer_executable,
            |_cur, staged, idx| default_post_swap_check(staged, idx),
            default_post_swap_check,
        )
        .unwrap_err();
        update_storage::fault::arm(None);
        assert!(matches!(err, MacosSwapError::RecoveryRequired(_)));
        assert!(journal.exists());
        let pending_record: MacosSwapJournal =
            serde_json::from_slice(&fs::read(&journal).unwrap()).unwrap();
        assert_eq!(pending_record.phase, MacosSwapPhase::Cleaning);
        assert!(
            pending_record.staged.exists(),
            "rollback backup must still exist after RecoveryRequired"
        );
        // If establishing Cleaning durability fails during startup recovery, the rollback backup
        // and journal MUST remain intact on disk.
        update_storage::fault::arm(Some((0, update_storage::fault::Mode::Fail)));
        assert!(recover_interrupted_macos_swap_with(&journal, &current, |_, _| Ok(())).is_err());
        update_storage::fault::arm(None);
        assert!(
            journal.exists(),
            "journal must stay when Cleaning sync fails"
        );
        assert!(
            pending_record.staged.exists(),
            "rollback backup must NOT be deleted before Cleaning is durably synced"
        );
        // Once durability sync succeeds, `parent`, `journal`, and `journal_parent` are all
        // synced BEFORE `macos-recovery-cleaning-remove-backup`, and backup + journal are cleaned.
        update_storage::fault::arm(None);
        assert_eq!(
            recover_interrupted_macos_swap_with(&journal, &current, |_, _| Ok(())).unwrap(),
            MacosSwapRecovery::CleanedCommitted
        );
        let steps = update_storage::fault::seen();
        let remove_step = steps
            .iter()
            .position(|&s| s == "macos-recovery-cleaning-remove-backup")
            .unwrap();
        let synced = update_storage::fault::synced();
        let synced_before_remove = |target: &Path| {
            synced
                .iter()
                .any(|(at, p)| *at <= remove_step && p == target)
        };
        assert!(synced_before_remove(current.parent().unwrap()));
        assert!(synced_before_remove(&journal));
        assert!(synced_before_remove(journal.parent().unwrap()));
        assert!(!journal.exists());
        assert!(!pending_record.staged.exists());
    }
    {
        let dir = TempDir::new().unwrap();
        let (current, built_bundle, index, journal) = setup(dir.path());
        let cleanup_old_index = recorded_steps
            .iter()
            .position(|&s| s == "macos-cleanup-old")
            .unwrap();
        update_storage::fault::arm(Some((cleanup_old_index, update_storage::fault::Mode::Fail)));
        let outcome = swap_macos_app_bundle_with(
            &current,
            &built_bundle,
            &index,
            &journal,
            updates::require_newer_executable,
            |_cur, staged, idx| default_post_swap_check(staged, idx),
            default_post_swap_check,
        )
        .unwrap();
        update_storage::fault::arm(None);
        assert_eq!(outcome, MacosSwapOutcome::CommittedNeedsCleanup);
        assert_eq!(
            updates::read_executable_update_version(&current.join(&index.executable_relpath))
                .unwrap(),
            "0.7.1"
        );
        assert_eq!(
            recover_interrupted_macos_swap_with(&journal, &current, |_, _| Ok(())).unwrap(),
            MacosSwapRecovery::CleanedCommitted
        );
        assert!(!journal.exists());
    }
}

/// The new bundle and its update journal, swapped in over an old bundle at `Applications/LocalSR.app`.
#[cfg(target_os = "macos")]
fn swap_fixture(dir: &Path) -> (PathBuf, PathBuf, AppBundleChunkIndex, PathBuf) {
    let shared = make_deterministic_bytes(31, 16 * 1024);
    let apps = dir.join("Applications");
    let build_src = dir.join("build-src");
    fs::create_dir_all(&apps).unwrap();
    fs::create_dir_all(&build_src).unwrap();
    let (current, _, _) = create_sample_app_bundle(
        &apps,
        "0.7.0",
        &shared,
        &make_deterministic_bytes(32, 4096),
        true,
    );
    let (built_bundle, archive, engine_files) = create_sample_app_bundle(
        &build_src,
        "0.7.1",
        &shared,
        &make_deterministic_bytes(33, 4096),
        true,
    );
    let built = build_app_bundle_chunk_store(
        &built_bundle,
        &archive,
        Some(&engine_files),
        &dir.join("store"),
        "LocalSR-v0.7.1-macOS-arm64",
        sample_meta("0.7.1"),
        ChunkingParams::default(),
        3,
        DEFAULT_PACK_TARGET_BYTES,
    )
    .unwrap();
    let data = dir.join("data");
    fs::create_dir_all(&data).unwrap();
    (
        current,
        built_bundle,
        built.index,
        data.join(MACOS_SWAP_JOURNAL),
    )
}

/// An update is committed, but its old bundle holds a folder this user cannot change (copied
/// by another administrator, or locked). The swap still succeeds; deleting the old bundle does
/// not. The next start must keep the new version, leave the old bundle where it is and settle
/// the journal, so LocalSR starts then and at every later launch.
#[cfg(target_os = "macos")]
#[test]
fn committed_update_starts_when_the_old_bundle_cannot_be_deleted() {
    use std::os::unix::fs::PermissionsExt;
    let dir = TempDir::new().unwrap();
    let (current, built_bundle, index, journal) = swap_fixture(dir.path());
    let locked = current.join("Contents/Locked");
    fs::create_dir_all(&locked).unwrap();
    fs::write(locked.join("file"), b"old").unwrap();
    fs::set_permissions(&locked, fs::Permissions::from_mode(0o555)).unwrap();

    let outcome = swap_macos_app_bundle_with(
        &current,
        &built_bundle,
        &index,
        &journal,
        updates::require_newer_executable,
        |_cur, staged, idx| default_post_swap_check(staged, idx),
        default_post_swap_check,
    )
    .unwrap();
    assert_eq!(outcome, MacosSwapOutcome::CommittedNeedsCleanup);
    let record: MacosSwapJournal = serde_json::from_slice(&fs::read(&journal).unwrap()).unwrap();
    assert_eq!(record.phase, MacosSwapPhase::Cleaning);
    let old_locked = record.staged.join("Contents/Locked");
    assert!(old_locked.join("file").exists());

    // The restart into the new version, and the launch after it.
    let first = recover_interrupted_macos_swap_with(&journal, &current, |_, _| Ok(()));
    let first_text = format!("{first:?}");
    let first_stops = macos_swap_recovery_stops_start(&journal, first);
    let journal_after_first = journal.exists();
    let second = recover_interrupted_macos_swap_with(&journal, &current, |_, _| Ok(()));
    let second_text = format!("{second:?}");
    let second_stops = macos_swap_recovery_stops_start(&journal, second);
    let old_file_kept = old_locked.join("file").exists();
    fs::set_permissions(&old_locked, fs::Permissions::from_mode(0o755)).unwrap();

    assert!(
        !first_stops,
        "the first start after the update stopped: {first_text}"
    );
    assert_eq!(first_text, "Ok(CleanedCommitted)");
    assert!(!journal_after_first, "the journal must be settled");
    assert!(!second_stops, "a later start stopped: {second_text}");
    assert_eq!(second_text, "Ok(None)");
    assert!(old_file_kept, "what could not be deleted stays where it is");
    assert_eq!(
        updates::read_executable_update_version(&current.join(&index.executable_relpath)).unwrap(),
        "0.7.1"
    );
}

/// Swap the fixture's new bundle in and end as a force-quit during the post-swap check would:
/// the new bundle is live, the old one beside it, and the journal says Swapping.
#[cfg(target_os = "macos")]
fn quit_during_post_swap_check(
    current: &Path,
    built_bundle: &Path,
    index: &AppBundleChunkIndex,
    journal: &Path,
) -> MacosSwapJournal {
    let crashed = update_storage::fault::crashed(|| {
        let _ = swap_macos_app_bundle_with(
            current,
            built_bundle,
            index,
            journal,
            updates::require_newer_executable,
            |_cur, staged, idx| default_post_swap_check(staged, idx),
            |_, _| -> AppResult<()> {
                std::panic::resume_unwind(Box::new(update_storage::fault::SimulatedCrash))
            },
        );
    });
    assert!(crashed.is_err());
    let record: MacosSwapJournal = serde_json::from_slice(&fs::read(journal).unwrap()).unwrap();
    assert_eq!(record.phase, MacosSwapPhase::Swapping);
    assert_eq!(
        updates::read_executable_update_version(&current.join(&index.executable_relpath)).unwrap(),
        "0.7.1"
    );
    record
}

/// After such a force-quit the user renamed the app or moved it to another folder and opens
/// it there. The journal's bundle is gone from its path, so nothing can be rolled back: the
/// copy the user opened starts, and the old bundle stays beside the old path.
#[cfg(target_os = "macos")]
#[test]
fn an_interrupted_update_of_an_app_the_user_moved_lets_the_moved_copy_start() {
    for moved_to in ["Applications/LocalSR 2.app", "Elsewhere/LocalSR.app"] {
        let dir = TempDir::new().unwrap();
        let (current, built_bundle, index, journal) = swap_fixture(dir.path());
        let record = quit_during_post_swap_check(&current, &built_bundle, &index, &journal);
        let moved = dir.path().join(moved_to);
        fs::create_dir_all(moved.parent().unwrap()).unwrap();
        fs::rename(&current, &moved).unwrap();

        let recovered = recover_interrupted_macos_swap_with(&journal, &moved, |_, _| Ok(()));
        let text = format!("{recovered:?}");
        assert!(
            !macos_swap_recovery_stops_start(&journal, recovered),
            "{moved_to}: the start stopped: {text}"
        );
        assert!(!journal.exists(), "{moved_to}");
        assert_eq!(
            updates::read_executable_update_version(&moved.join(&index.executable_relpath))
                .unwrap(),
            "0.7.1",
            "{moved_to}"
        );
        assert!(record.staged.is_dir(), "{moved_to}");
    }
}

/// After such a force-quit the user dragged a fresh download over the app. Rolling back would
/// put the old bundle over the user's copy: that copy starts instead, and the old bundle the
/// update left beside it is deleted.
#[cfg(target_os = "macos")]
#[test]
fn an_interrupted_update_of_an_app_the_user_replaced_lets_the_replacement_start() {
    let dir = TempDir::new().unwrap();
    let (current, built_bundle, index, journal) = swap_fixture(dir.path());
    let record = quit_during_post_swap_check(&current, &built_bundle, &index, &journal);
    let downloads = dir.path().join("Downloads");
    fs::create_dir_all(&downloads).unwrap();
    let (fresh, _, _) = create_sample_app_bundle(
        &downloads,
        "0.7.2",
        &make_deterministic_bytes(41, 4096),
        &make_deterministic_bytes(42, 4096),
        true,
    );
    fs::remove_dir_all(&current).unwrap();
    fs::rename(&fresh, &current).unwrap();

    let recovered = recover_interrupted_macos_swap_with(&journal, &current, |_, _| {
        panic!("the user's copy must not be rolled back")
    });
    let text = format!("{recovered:?}");
    assert!(
        !macos_swap_recovery_stops_start(&journal, recovered),
        "the start stopped: {text}"
    );
    assert!(!journal.exists());
    assert_eq!(
        updates::read_executable_update_version(&current.join(&index.executable_relpath)).unwrap(),
        "0.7.2"
    );
    assert!(!record.staged.exists());
}

/// Any other recovery error stops one start, so a passing problem can clear, but not every
/// later one. When the same journal fails again at the next start it is settled: the bundle
/// at the app's path starts as it is, and only then is the engine reconciled, with the version
/// that runs. A journal written anew counts from the start again.
#[cfg(target_os = "macos")]
#[test]
fn a_recovery_that_fails_at_two_starts_in_a_row_lets_the_second_start() {
    let dir = TempDir::new().unwrap();
    let (current, built_bundle, index, journal) = swap_fixture(dir.path());
    let record = quit_during_post_swap_check(&current, &built_bundle, &index, &journal);
    // Without the old bundle there is nothing to roll back to: recovery fails closed, each time.
    fs::remove_dir_all(&record.staged).unwrap();
    let next_root = journal.parent().unwrap();
    // The update had switched the engine as well.
    let active = next_root.join("active-engine.txt");
    let previous = next_root.join("previous-active-engine.json");
    fs::write(&active, "engine-new").unwrap();
    fs::write(
        &previous,
        r#"{"target_version":"0.7.1","target_engine_id":"engine-new","previous":{"state":"selected","engine_id":"engine-old"}}"#,
    )
    .unwrap();
    // One start, as `run` does it: recovery, then the engine for the version that runs.
    let start = || {
        let recovered = recover_interrupted_macos_swap_with(&journal, &current, |_, _| Ok(()));
        let stops = macos_swap_recovery_stops_start(&journal, recovered);
        if !stops {
            updates::recover_previous_active_engine(next_root, "0.7.1");
        }
        stops
    };

    assert!(start(), "the first failed start stops");
    assert!(journal.exists());
    // A new update attempt writes a new journal: its first failure stops again.
    let bytes = fs::read(&journal).unwrap();
    fs::remove_file(&journal).unwrap();
    update_storage::write_atomic(&journal, &bytes).unwrap();
    assert!(start(), "the first failure of a new journal stops");
    assert!(journal.exists());
    assert_eq!(fs::read_to_string(&active).unwrap(), "engine-new");
    assert!(
        previous.exists(),
        "no engine state is touched while the journal stands"
    );

    assert!(
        !start(),
        "the second failed start of the same journal goes on"
    );
    assert!(!journal.exists());
    assert_eq!(
        updates::read_executable_update_version(&current.join(&index.executable_relpath)).unwrap(),
        "0.7.1"
    );
    assert_eq!(fs::read_to_string(&active).unwrap(), "engine-new");
    assert!(
        !previous.exists(),
        "the engine of the version that runs is kept"
    );
    assert!(!start(), "later starts are plain");
}

#[test]
fn symlink_graph_validation_rejects_chained_escape_and_cycles() {
    // Intermediate symlink `Up` maps `Contents/Frameworks/A/Up` -> `Contents`, so
    // `Contents/Frameworks/A/Escape` -> `Up/../../etc/passwd` looks depth-safe lexically
    // (`depth 3 -> 4 -> 3 -> 2`) yet escapes the bundle on real POSIX resolution!
    let chained_escape = vec![
        AppBundleSymlink {
            path: "Contents/Frameworks/A/Escape".into(),
            target: "Up/../../etc/passwd".into(),
        },
        AppBundleSymlink {
            path: "Contents/Frameworks/A/Up".into(),
            target: "../..".into(),
        },
    ];
    assert!(
        validate_bundle_symlink_target(&chained_escape[0].path, &chained_escape[0].target).is_ok()
    );
    assert!(validate_bundle_symlink_graph(&chained_escape).is_err());

    // Direct 2-node symlink cycle must also be rejected.
    let cycle = vec![
        AppBundleSymlink {
            path: "Contents/Frameworks/A".into(),
            target: "B".into(),
        },
        AppBundleSymlink {
            path: "Contents/Frameworks/B".into(),
            target: "A".into(),
        },
    ];
    assert!(validate_bundle_symlink_graph(&cycle).is_err());

    // Genuine macOS framework symlink layout (`Versions/Current -> A`, `Foo -> Versions/Current/Foo`)
    // passes full graph resolution cleanly.
    let valid_framework = vec![
        AppBundleSymlink {
            path: "Contents/Frameworks/Foo.framework/Foo".into(),
            target: "Versions/Current/Foo".into(),
        },
        AppBundleSymlink {
            path: "Contents/Frameworks/Foo.framework/Versions/Current".into(),
            target: "A".into(),
        },
    ];
    assert!(validate_bundle_symlink_graph(&valid_framework).is_ok());
}

#[cfg(unix)]
#[test]
fn verify_app_bundle_chunk_store_rejects_archive_mismatch_even_with_matching_archive_hash() {
    let dir = TempDir::new().unwrap();
    let shared = make_deterministic_bytes(71, 32 * 1024);
    let changing = make_deterministic_bytes(72, 8 * 1024);
    let src_a = dir.path().join("src_a");
    let src_b = dir.path().join("src_b");
    fs::create_dir_all(&src_a).unwrap();
    fs::create_dir_all(&src_b).unwrap();

    // Build store from `app_a` while passing `archive_b` (which has a modified host file
    // outside `Contents/Resources/engine/`). `archive_sha256` matches `archive_b`, and
    // `engine-files.json` matches, yet `verify_app_bundle_chunk_store` MUST reject it!
    let (app_a, _archive_a, engine_files_a) =
        create_sample_app_bundle(&src_a, "0.7.1", &shared, &changing, true);
    let (_app_b, archive_b, _engine_files_b) = create_sample_app_bundle(
        &src_b,
        "0.7.1",
        &shared,
        &make_deterministic_bytes(73, 8 * 1024),
        true,
    );

    let store_dir = dir.path().join("store");
    let built = build_app_bundle_chunk_store(
        &app_a,
        &archive_b,
        Some(&engine_files_a),
        &store_dir,
        "LocalSR-v0.7.1-macOS-arm64",
        sample_meta("0.7.1"),
        ChunkingParams::default(),
        3,
        DEFAULT_PACK_TARGET_BYTES,
    )
    .unwrap();

    let err = verify_app_bundle_chunk_store(
        &built.index_path,
        &archive_b,
        Some(&engine_files_a),
        &store_dir,
    )
    .unwrap_err();
    assert!(
        err.to_string()
            .contains("do not match the .app.tar.gz archive"),
        "expected archive equivalence error, got: {err}"
    );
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
        mlx_component: None,
    };
    assert!(!contract.has_app_delta_store());
    contract.app_packs.push(PackUrl {
        name: "LocalSR.app-chunks.pack-0001".into(),
        url: "https://example.com/p1".into(),
    });
    assert!(contract.has_app_delta_store());
}

#[cfg(unix)]
#[test]
fn verify_exact_executable_version_requires_exact_match() {
    let dir = TempDir::new().unwrap();
    let exe = dir.path().join("localsr-next");
    fs::write(&exe, "#!/bin/sh\necho 0.7.1\n").unwrap();
    apply_file_mode(&exe, MODE_EXEC).unwrap();
    assert!(verify_exact_executable_version(&exe, "0.7.1", "Reconstructed").is_ok());
    assert!(verify_exact_executable_version(&exe, "0.7.0", "Reconstructed").is_err());
    assert!(verify_exact_executable_version(&exe, "0.7.2", "Reconstructed").is_err());
}

#[test]
fn inspect_app_archive_hashes_full_stream_and_enforces_header_and_compressed_limits() {
    let dir = TempDir::new().unwrap();
    let shared = make_deterministic_bytes(11, 2048);
    let changing = make_deterministic_bytes(22, 1024);
    let (_app, archive_path, _) =
        create_sample_app_bundle(dir.path(), "0.7.1", &shared, &changing, true);

    // Append >8 KiB of trailing bytes after the gzip member: HashingReader::finish must hash
    // every trailing byte so `archive_sha256` matches the full raw file digest.
    let mut padded = fs::read(&archive_path).unwrap();
    let base_len = padded.len() as u64;
    padded.extend(std::iter::repeat_n(0x5au8, 16 * 1024));
    let padded_path = dir.path().join("padded.app.tar.gz");
    fs::write(&padded_path, &padded).unwrap();
    let inv = inspect_app_archive_inventory(&padded_path).unwrap();
    assert_eq!(inv.archive_sha256, hex_sha256(&padded));

    // Stream-enforced compressed limit must reject the padded archive when cap < file len.
    assert!(inspect_app_archive_inventory_with_limits(
        &padded_path,
        base_len,
        MAX_ARCHIVE_DECOMPRESSED_BYTES,
        MAX_ARCHIVE_ENTRIES,
    )
    .is_err());

    // Oversized GNU long-name (`L`) tar extension header (> 1 MiB MAX_TAR_EXTENSION_BYTES)
    // must be rejected by BoundedTarStream on the header block before tar::Archive buffers it.
    let mut raw_tar = Vec::new();
    let mut header = [0u8; 512];
    header[0..10].copy_from_slice(b"././@LongL");
    header[100..107].copy_from_slice(b"0000644");
    header[108..115].copy_from_slice(b"0000000");
    header[116..123].copy_from_slice(b"0000000");
    // Size = 0o4000001 = 1_048_577 bytes (> 1 MiB MAX_TAR_EXTENSION_BYTES).
    header[124..135].copy_from_slice(b"00004000001");
    header[136..147].copy_from_slice(b"00000000000");
    header[148..156].copy_from_slice(b"        ");
    header[156] = b'L';
    header[257..263].copy_from_slice(b"ustar\0");
    header[263..265].copy_from_slice(b"00");
    let sum: u32 = header.iter().map(|&b| u32::from(b)).sum();
    let cksum = format!("{sum:06o}\0 ");
    header[148..156].copy_from_slice(cksum.as_bytes());
    raw_tar.extend_from_slice(&header);
    raw_tar.extend(std::iter::repeat_n(0u8, 1024));

    let bad_ext_path = dir.path().join("huge-ext.app.tar.gz");
    let mut encoder = flate2::write::GzEncoder::new(
        File::create(&bad_ext_path).unwrap(),
        flate2::Compression::fast(),
    );
    encoder.write_all(&raw_tar).unwrap();
    encoder.finish().unwrap();
    let err = inspect_app_archive_inventory(&bad_ext_path)
        .err()
        .expect("oversized tar extension header must fail");
    assert!(
        err.to_string().contains("extension header"),
        "expected tar extension rejection, got: {err}"
    );

    // Global PAX (`g`) header carrying a `size=` override must be rejected.
    let pax_body = b"13 size=1024\n";
    let mut g_tar = Vec::new();
    let mut g_hdr = [0u8; 512];
    g_hdr[0..10].copy_from_slice(b"pax_global");
    g_hdr[100..107].copy_from_slice(b"0000644");
    g_hdr[108..115].copy_from_slice(b"0000000");
    g_hdr[116..123].copy_from_slice(b"0000000");
    let sz_oct = format!("{:011o}", pax_body.len());
    g_hdr[124..135].copy_from_slice(sz_oct.as_bytes());
    g_hdr[136..147].copy_from_slice(b"00000000000");
    g_hdr[148..156].copy_from_slice(b"        ");
    g_hdr[156] = b'g';
    g_hdr[257..263].copy_from_slice(b"ustar\0");
    g_hdr[263..265].copy_from_slice(b"00");
    let g_sum: u32 = g_hdr.iter().map(|&b| u32::from(b)).sum();
    g_hdr[148..156].copy_from_slice(format!("{g_sum:06o}\0 ").as_bytes());
    g_tar.extend_from_slice(&g_hdr);
    g_tar.extend_from_slice(pax_body);
    g_tar.extend(std::iter::repeat_n(0u8, 512 - pax_body.len()));
    g_tar.extend(std::iter::repeat_n(0u8, 1024));
    let global_pax_path = dir.path().join("global-pax-size.app.tar.gz");
    let mut g_enc = flate2::write::GzEncoder::new(
        File::create(&global_pax_path).unwrap(),
        flate2::Compression::fast(),
    );
    g_enc.write_all(&g_tar).unwrap();
    g_enc.finish().unwrap();
    let g_err = inspect_app_archive_inventory(&global_pax_path)
        .err()
        .expect("global PAX size override must fail");
    assert!(
        g_err.to_string().contains("Global PAX"),
        "expected global PAX rejection, got: {g_err}"
    );

    // Base-256 tar size exceeding u64 must return overflow (never silently truncate via shl).
    let mut overflow_field = [0u8; 12];
    overflow_field[0] = 0x80;
    overflow_field[3] = 0x01; // bit 64+ once shifted across remaining 8 bytes
    assert!(parse_tar_field_u64(&overflow_field).is_err());

    // GNU tar (`"ustar  \0"`) timestamp bytes at 345.. must NOT be treated as a USTAR prefix.
    let mut gnu_hdr = [0u8; 512];
    gnu_hdr[0..19].copy_from_slice(b"LocalSR.app/a.txt\0\0");
    gnu_hdr[257..265].copy_from_slice(b"ustar  \0");
    gnu_hdr[345..356].copy_from_slice(b"14700000000");
    assert_eq!(tar_header_path(&gnu_hdr).unwrap(), "LocalSR.app/a.txt");

    // Duplicate local PAX `size` record must be rejected.
    assert!(parse_pax_records(b"11 size=10\n11 size=20\n", false).is_err());
}

#[cfg(target_os = "macos")]
#[test]
fn macos_recovery_binds_rollback_candidate_and_fails_closed_on_unreadable_journal() {
    use std::os::unix::fs::PermissionsExt;

    let dir = TempDir::new().unwrap();
    let app_parent = dir.path().join("Apps");
    fs::create_dir_all(&app_parent).unwrap();
    let running = app_parent.join("LocalSR.app");
    let staged = app_parent.join(format!(".LocalSR.app.new-{}.app", uuid::Uuid::new_v4()));
    let make_bundle = |root: &Path, version: &str| {
        let exe = root.join("Contents/MacOS/localsr-next");
        fs::create_dir_all(exe.parent().unwrap()).unwrap();
        fs::write(&exe, format!("#!/bin/sh\necho {version}\n")).unwrap();
        apply_file_mode(&exe, MODE_EXEC).unwrap();
    };
    make_bundle(&running, "0.7.1");
    make_bundle(&staged, "0.7.0");

    let journal_dir = dir.path().join("data");
    fs::create_dir_all(&journal_dir).unwrap();
    let journal = journal_dir.join(MACOS_SWAP_JOURNAL);
    let record = MacosSwapJournal {
        current: running.clone(),
        staged: staged.clone(),
        expected_version: "0.7.1".into(),
        executable_relpath: "Contents/MacOS/localsr-next".into(),
        old_bundle_id: bundle_file_id(&staged).unwrap(),
        new_bundle_id: Some(bundle_file_id(&running).unwrap()),
        phase: MacosSwapPhase::Swapping,
    };
    fs::write(&journal, serde_json::to_vec(&record).unwrap()).unwrap();

    // 1. If a rival process replaces `staged` during signature verification, recovery detects
    //    the inode mismatch before `renameatx_np` and leaves `running` untouched.
    let decoy = app_parent.join("Decoy.app");
    make_bundle(&decoy, "0.1.0");
    let moved_orig = app_parent.join("MovedOrig.app");
    let swap_res = recover_interrupted_macos_swap_with(&journal, &running, |_cur, cand| {
        fs::rename(cand, &moved_orig).unwrap();
        fs::rename(&decoy, cand).unwrap();
        Ok(())
    });
    assert!(swap_res.is_err());
    assert_eq!(
        updates::read_executable_update_version(&running.join("Contents/MacOS/localsr-next"))
            .unwrap(),
        "0.7.1"
    );
    // Restore original `staged` for test #2.
    fs::remove_dir_all(&staged).unwrap();
    fs::rename(&moved_orig, &staged).unwrap();

    // 2. If post-exchange verification fails, recovery swaps `running` back and returns Err.
    let calls = std::sync::atomic::AtomicUsize::new(0);
    let post_fail = recover_interrupted_macos_swap_with(&journal, &running, |_a, _b| {
        if calls.fetch_add(1, Ordering::SeqCst) == 0 {
            Ok(())
        } else {
            Err(invalid("tampered after exchange"))
        }
    });
    assert!(post_fail.is_err());
    assert_eq!(
        updates::read_executable_update_version(&running.join("Contents/MacOS/localsr-next"))
            .unwrap(),
        "0.7.1"
    );

    // 3. If a rival replaces `current` DURING post-exchange verification, the post-verify
    //    identity re-check detects it, leaves the journal in place, and returns Err.
    let decoy2 = app_parent.join("Decoy2.app");
    make_bundle(&decoy2, "0.2.0");
    let moved_after = app_parent.join("MovedAfter.app");
    let calls2 = std::sync::atomic::AtomicUsize::new(0);
    let post_swap_tamper = recover_interrupted_macos_swap_with(&journal, &running, |_a, cur| {
        if calls2.fetch_add(1, Ordering::SeqCst) == 1 {
            fs::rename(cur, &moved_after).unwrap();
            fs::rename(&decoy2, cur).unwrap();
        }
        Ok(())
    });
    assert!(post_swap_tamper.is_err());
    assert!(
        journal.exists(),
        "journal must remain on post-verify tamper"
    );
    // Restore original pre-swap layout (`running` = new_id, `staged` = old_bundle_id).
    fs::remove_dir_all(&running).unwrap();
    fs::rename(&staged, &running).unwrap();
    fs::rename(&moved_after, &staged).unwrap();

    // 4. An unreadable journal must fail closed (never Ok(None)) and block engine recovery.
    fs::set_permissions(&journal, fs::Permissions::from_mode(0o000)).unwrap();
    assert!(!is_macos_swap_journal_absent(&journal));
    let unreadable = recover_interrupted_macos_swap_with(&journal, &running, |_, _| Ok(()));
    fs::set_permissions(&journal, fs::Permissions::from_mode(0o600)).unwrap();
    assert!(
        unreadable.is_err(),
        "unreadable journal must error instead of returning None"
    );

    // 5. Missing staged backup while uncommitted `new_id` is at `running` must fail closed and
    //    NOT clear the journal.
    fs::remove_dir_all(&staged).unwrap();
    assert!(recover_interrupted_macos_swap_with(&journal, &running, |_, _| Ok(())).is_err());
    assert!(
        journal.exists(),
        "journal must NOT be cleared when staged backup vanished while uncommitted bundle is live"
    );
}
