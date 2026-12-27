use super::*;
use crate::updates::{worker_executable_name, worker_executable_name_for_os, write_engine_meta};
use base64::Engine;
use std::io::Read;

#[test]
fn use_rejects_engine_without_verified_install_metadata() {
    let root = tempfile::tempdir().unwrap();
    let paths = AppPaths::under(root.path());
    let state = Arc::new(AppState::from_paths(paths.clone()).unwrap());
    let (mut config, ..) = fixture_engine_files("http://127.0.0.1:1");
    config.engine_id.clear();
    let executable = paths
        .next_root
        .join("engines/linux-x86_64-rocm-test/engine")
        .join(worker_executable_name_for_os("linux"));
    fs::create_dir_all(executable.parent().unwrap()).unwrap();
    fs::write(&executable, b"unverified").unwrap();
    let installed = list_installed_engines_for(&paths, &config, None, "linux", "x86_64");
    assert!(installed
        .iter()
        .any(|engine| engine.backend == "rocm" && engine.needs_reinstall));
    let result = use_engine_for(&state, None, &config, "rocm", "linux", "x86_64", |_| {
        panic!("an unverified worker must never be launched")
    });
    assert!(result.is_err());
    assert!(!paths.next_root.join("active-engine.txt").exists());
}

#[test]
fn restoring_backup_invalidates_metadata_for_replaced_engine() {
    let root = tempfile::tempdir().unwrap();
    let engine_root = root.path().join("engines/example");
    let backup = engine_root.join(".backup-123e4567-e89b-42d3-a456-426614174000");
    fs::create_dir_all(&backup).unwrap();
    fs::write(backup.join(worker_executable_name()), b"old worker").unwrap();
    fs::write(engine_root.join("meta.json"), b"metadata for replacement").unwrap();
    recover_interrupted_reimport(root.path(), "example").unwrap();
    assert!(engine_root.join("engine").is_dir());
    assert!(!engine_root.join("meta.json").exists());
}

fn write_replacement_fixture(next_root: &Path, id: &str, content: &[u8]) -> EngineMeta {
    let engine = next_root.join("engines").join(id).join("engine");
    fs::create_dir_all(&engine).unwrap();
    fs::write(engine.join(worker_executable_name()), content).unwrap();
    let meta = EngineMeta {
        id: id.into(),
        backend: "rocm".into(),
        os: std::env::consts::OS.into(),
        arch: std::env::consts::ARCH.into(),
        protocol_version: PROTOCOL_VERSION,
        handshake_passed: true,
        verified_install: true,
        version: String::from_utf8(content.to_vec()).unwrap(),
        files: updates::test_engine_files(next_root, id),
    };
    write_engine_meta(next_root, &meta).unwrap();
    crate::engine_files::test_signing::write_list_for_installed(next_root, id);
    meta
}

#[test]
fn engine_replacement_keeps_the_complete_old_install_until_start() {
    let root = tempfile::tempdir().unwrap();
    let paths = AppPaths::under(root.path());
    let state = Arc::new(AppState::from_paths(paths.clone()).unwrap());
    let id = "gpu";
    let old_meta = write_replacement_fixture(&paths.next_root, id, b"old");
    let source = tempfile::tempdir().unwrap();
    let new_meta = write_replacement_fixture(source.path(), id, b"new");
    let staged = updates::stage_engine_with(
        &paths.next_root,
        id,
        |destination| {
            fs::create_dir(destination)?;
            fs::write(destination.join(worker_executable_name()), b"new")?;
            Ok((
                new_meta.files.clone(),
                crate::engine_files::test_signing::list_of(id, &new_meta.files.clone()),
            ))
        },
        |_| Ok(()),
    )
    .unwrap();
    commit_installed_engine(&state, None, staged, &new_meta).unwrap();
    assert_eq!(read_engine_meta(&paths.next_root, id), Some(new_meta));
    let backup = paths.next_root.join("engines/.previous-gpu");
    assert_eq!(
        fs::read(backup.join("engine").join(worker_executable_name())).unwrap(),
        b"old"
    );
    assert_eq!(
        serde_json::from_slice::<EngineMeta>(&fs::read(backup.join("meta.json")).unwrap()).unwrap(),
        old_meta
    );
    let token = updates::pending_engine_token(&paths.next_root, id).unwrap();
    updates::confirm_engine_start(&paths.next_root, id, "earlier-install").unwrap();
    assert!(backup.is_dir());
    updates::confirm_engine_start(&paths.next_root, id, &token).unwrap();
    assert!(!backup.exists());
    assert!(updates::pending_engine_token(&paths.next_root, id).is_none());
}

#[test]
fn engine_replacement_rollback_leaves_an_already_restored_copy_in_place() {
    let root = tempfile::tempdir().unwrap();
    let paths = AppPaths::under(root.path());
    fs::create_dir_all(&paths.next_root).unwrap();
    let id = "gpu";
    let old = write_replacement_fixture(&paths.next_root, id, b"old");
    let source = tempfile::tempdir().unwrap();
    let new = write_replacement_fixture(source.path(), id, b"new");
    let staged = updates::stage_engine_with(
        &paths.next_root,
        id,
        |destination| {
            fs::create_dir(destination)?;
            fs::write(destination.join(worker_executable_name()), b"new")?;
            Ok((
                new.files.clone(),
                crate::engine_files::test_signing::list_of(id, &new.files.clone()),
            ))
        },
        |_| Ok(()),
    )
    .unwrap();
    let swap = staged.publish(Some(&new), Some("99.0.0")).unwrap();
    // An app-update smoke start can restore the old engine before the
    // updater rolls back the app itself.
    assert!(updates::restore_verified_engine_backup(&paths.next_root, id).unwrap());
    swap.rollback().unwrap();
    assert_eq!(read_engine_meta(&paths.next_root, id), Some(old));
}

#[test]
fn engine_replacement_recovers_verified_files_and_metadata_at_each_step() {
    for (step, expected) in [
        ("partial-stage", b"old"),
        ("complete-stage", b"old"),
        ("old-renamed", b"old"),
        ("new-renamed", b"new"),
        ("new-incomplete", b"old"),
        ("new-same-size-corruption", b"old"),
        ("backup-retired", b"new"),
        ("backup-deleted", b"new"),
        ("app-update-rolled-back", b"old"),
    ] {
        let root = tempfile::tempdir().unwrap();
        let paths = AppPaths::under(root.path());
        let id = "gpu";
        let engines = paths.next_root.join("engines");
        let target = engines.join(id);
        let backup = engines.join(".previous-gpu");
        let retired = engines.join(".retired-123e4567-e89b-42d3-a456-426614174000");
        let staging = engines.join(".import-123e4567-e89b-42d3-a456-426614174000");
        let old = write_replacement_fixture(&paths.next_root, id, b"old");
        let new = write_replacement_fixture(&paths.next_root, "staging", b"new");
        fs::rename(engines.join("staging"), &staging).unwrap();
        let new = EngineMeta {
            id: id.into(),
            ..new
        };
        fs::write(staging.join("meta.json"), serde_json::to_vec(&new).unwrap()).unwrap();
        crate::engine_files::test_signing::list_of(id, &new.files)
            .write_into(&staging)
            .unwrap();
        if step == "partial-stage" {
            fs::remove_file(staging.join("engine").join(worker_executable_name())).unwrap();
        }
        if !matches!(step, "partial-stage" | "complete-stage") {
            fs::rename(&target, &backup).unwrap();
        }
        if !matches!(step, "partial-stage" | "complete-stage" | "old-renamed") {
            fs::rename(&staging, &target).unwrap();
        }
        let worker = target.join("engine").join(worker_executable_name());
        match step {
            "new-incomplete" => fs::remove_file(&worker).unwrap(),
            "new-same-size-corruption" => fs::write(&worker, b"bad").unwrap(),
            "backup-retired" => fs::rename(&backup, &retired).unwrap(),
            "backup-deleted" => fs::remove_dir_all(&backup).unwrap(),
            "app-update-rolled-back" => fs::write(
                target.join(".pending-start.json"),
                br#"{"token":"replacement","app_version":"99.0.0"}"#,
            )
            .unwrap(),
            _ => {}
        }
        fs::write(paths.next_root.join("active-engine.txt"), id).unwrap();
        recover_interrupted_engine_installs(&paths.next_root);
        let mut failed = std::collections::HashSet::new();
        let (choice, verification_failed) =
            updates::verified_worker_engine_choice(&paths, None, &mut failed);
        assert_eq!(choice, Some((worker.clone(), Some(id.into()))), "{step}");
        assert!(!verification_failed, "{step}");
        assert_eq!(fs::read(&worker).unwrap(), expected, "{step}");
        let expected_meta = if expected == b"old" { old } else { new };
        assert_eq!(
            read_engine_meta(&paths.next_root, id),
            Some(expected_meta),
            "{step}"
        );
        assert_eq!(backup.is_dir(), step == "new-renamed", "{step}");
        assert!(!retired.exists(), "{step}");
    }
}

fn assert_linked_engine_folders_are_refused(link: impl Fn(&Path, &Path)) {
    for relative in [
        "engines",
        "engines/gpu",
        "engines/gpu/engine",
        "engines/gpu/engine/unused",
    ] {
        let root = tempfile::tempdir().unwrap();
        let paths = AppPaths::under(root.path());
        let state = Arc::new(AppState::from_paths(paths.clone()).unwrap());
        let (config, ..) = fixture_engine_files("http://127.0.0.1:1");
        let id = "gpu";
        let old_meta = write_replacement_fixture(&paths.next_root, id, b"old");
        fs::create_dir(paths.next_root.join("engines/gpu/engine/unused")).unwrap();
        let linked = paths.next_root.join(relative);
        let external = root.path().join("external");
        fs::rename(&linked, &external).unwrap();
        fs::write(external.join("sentinel"), b"outside engine").unwrap();
        link(&external, &linked);

        let os = std::env::consts::OS;
        let arch = std::env::consts::ARCH;
        assert!(
            !list_installed_engines_for(&paths, &config, None, os, arch)
                .iter()
                .any(|engine| engine.id == id && !engine.needs_reinstall),
            "{relative}"
        );
        let pointer = paths.next_root.join("active-engine.txt");
        fs::write(&pointer, id).unwrap();
        let bundled = root.path().join("bundled-worker");
        let mut failed = std::collections::HashSet::new();
        assert_eq!(
            updates::verified_worker_engine_choice(&paths, Some(bundled.clone()), &mut failed).0,
            Some((bundled, None)),
            "{relative}"
        );
        assert!(
            verify_engine_for(&state, None, &config, id, os, arch).is_err(),
            "{relative}"
        );
        assert!(
            use_engine_for(&state, None, &config, "rocm", os, arch, |_| {
                panic!("linked engine must not be launched")
            })
            .is_err(),
            "{relative}"
        );
        assert!(
            updates::stage_engine_with(
                &paths.next_root,
                id,
                |_| panic!("linked engine must be refused before unpacking"),
                |_| panic!("linked engine must not be launched"),
            )
            .is_err(),
            "{relative}"
        );
        assert!(
            remove_engine_in(&state, None, &config, id).is_err(),
            "{relative}"
        );
        assert_eq!(
            fs::read(external.join("sentinel")).unwrap(),
            b"outside engine"
        );
        if matches!(relative, "engines" | "engines/gpu") {
            let external_meta = if relative == "engines" {
                external.join(id)
            } else {
                external
            };
            assert_eq!(
                serde_json::from_slice::<EngineMeta>(
                    &fs::read(external_meta.join("meta.json")).unwrap()
                )
                .unwrap(),
                old_meta
            );
        }
    }
}

#[cfg(unix)]
#[test]
fn linked_engine_folders_are_refused_on_unix() {
    assert_linked_engine_folders_are_refused(|target, link| {
        std::os::unix::fs::symlink(target, link).unwrap();
    });
}

#[cfg(windows)]
#[test]
fn linked_engine_folders_are_refused_on_windows() {
    assert_linked_engine_folders_are_refused(|target, link| {
        // cmd reads a forward slash as a switch ("engines/gpu" -> "/gpu"); mklink needs
        // backslashes.
        let windows_path = |path: &std::path::Path| path.to_string_lossy().replace('/', "\\");
        let output = std::process::Command::new("cmd")
            .args(["/C", "mklink", "/J"])
            .arg(windows_path(link))
            .arg(windows_path(target))
            .output()
            .unwrap();
        assert!(
            output.status.success(),
            "{}",
            String::from_utf8_lossy(&output.stderr)
        );
    });
}

#[test]
fn legacy_handshake_metadata_does_not_authorize_engine() {
    let root = tempfile::tempdir().unwrap();
    let paths = AppPaths::under(root.path());
    let id = "linux-x86_64-rocm-old";
    let engine = paths.next_root.join("engines").join(id);
    fs::create_dir_all(engine.join("engine")).unwrap();
    fs::write(
        engine.join("engine").join(worker_executable_name()),
        b"worker",
    )
    .unwrap();
    fs::write(
        engine.join("meta.json"),
        serde_json::to_vec(&serde_json::json!({
            "id": id, "backend": "rocm", "os": "linux", "arch": "x86_64",
            "protocol_version": PROTOCOL_VERSION, "handshake_passed": true, "version": "0.5.1-beta"
        }))
        .unwrap(),
    )
    .unwrap();
    fs::write(paths.next_root.join("active-engine.txt"), id).unwrap();
    assert!(updates::active_engine_for_host(&paths, false, id, "linux", "x86_64").is_none());
}

fn release_fixture() -> serde_json::Value {
    serde_json::from_str(include_str!("../../tests/fixtures/update-release.json")).unwrap()
}

fn host_release_fixture() -> serde_json::Value {
    #[cfg(windows)]
    {
        serde_json::from_str(include_str!(
            "../../tests/fixtures/update-release-windows.json"
        ))
        .unwrap()
    }
    #[cfg(not(windows))]
    {
        release_fixture()
    }
}

fn host_test_os() -> &'static str {
    if cfg!(windows) {
        "windows"
    } else {
        "linux"
    }
}

fn host_test_backend() -> &'static str {
    if cfg!(windows) {
        "cuda"
    } else {
        "rocm"
    }
}

fn host_test_engine_id() -> &'static str {
    if cfg!(windows) {
        "windows-x86_64-cuda-0123456789ab"
    } else {
        "linux-x86_64-rocm-0123456789ab"
    }
}

/// The engine fixture's signed file list, as the tests' cache folders hold it.
fn fixture_list_bytes(
    manifest: &[u8],
    part_name: &str,
    part: &[u8],
    id: &str,
    os: &str,
) -> Vec<u8> {
    crate::engine_files::test_signing::package_list_from(
        manifest,
        &[(part_name.to_owned(), part.to_vec())],
        id,
        (os, "x86_64"),
        "",
        "engine-files.json",
    )
    .0
}

fn fixture_engine_files_from(
    value: serde_json::Value,
    base_url: &str,
    backend: &str,
    engine_id: &str,
    config_engine_id: &str,
    list_os: &str,
) -> (
    UpdateConfig,
    String,
    Vec<u8>,
    String,
    Vec<u8>,
    EngineUpdate,
    ReleaseContract,
) {
    let public_key = value["public_key"].as_str().unwrap().to_owned();
    let engine = &value["engine"];
    let manifest_text = engine["manifest"].as_str().unwrap();
    let manifest_bytes = manifest_text.as_bytes().to_vec();
    let part = &engine["parts"][0];
    let part_name = part["name"].as_str().unwrap().to_owned();
    let part_bytes = base64::engine::general_purpose::STANDARD
        .decode(part["data"].as_str().unwrap())
        .unwrap();

    let engine_id = engine_id.to_owned();
    let manifest_file = DownloadFile {
        name: "engine-payload.json".into(),
        url: format!("{base_url}/engine-payload.json"),
        size: manifest_bytes.len() as u64,
        sha256: engine["manifest_sha256"].as_str().unwrap().into(),
        signature: engine["manifest_signature"].as_str().unwrap().into(),
    };
    let part_file = DownloadFile {
        name: part_name.clone(),
        url: format!("{base_url}/{part_name}"),
        size: part_bytes.len() as u64,
        sha256: part["sha256"].as_str().unwrap().into(),
        signature: part["signature"].as_str().unwrap().into(),
    };
    let (_, list_file) = crate::engine_files::test_signing::package_list_from(
        &manifest_bytes,
        &[(part_name.clone(), part_bytes.clone())],
        &engine_id,
        (list_os, "x86_64"),
        base_url,
        "engine-files.json",
    );
    let engine_update = EngineUpdate {
        id: engine_id.clone(),
        manifest: manifest_file,
        parts: vec![part_file],
        files: Some(list_file),
        chunks: None,
        packs: Vec::new(),
    };
    let contract = ReleaseContract {
        channel: "beta".into(),
        backend: backend.into(),
        kind: "native".into(),
        protocol: PROTOCOL_VERSION,
        engine_id,
        size: 21,
        unpacked_size: 1024,
        sha256: value["package"]["sha256"].as_str().unwrap().into(),
        parts: Vec::new(),
        statement_v2: value["statement_v2"].as_str().unwrap().into(),
        statement_v2_signature: value["statement_v2_signature"].as_str().unwrap().into(),
        engine: Some(engine_update.clone()),
        app_chunks: None,
        app_packs: Vec::new(),
        mlx_component: None,
    };
    let config = UpdateConfig {
        public_key,
        feed: base_url.to_owned(),
        backend: "cpu".into(),
        engine_id: config_engine_id.into(),
        kind: "native".into(),
    };
    (
        config,
        manifest_bytes
            .iter()
            .map(|b| *b as char)
            .collect::<String>(),
        manifest_bytes,
        part_name,
        part_bytes,
        engine_update,
        contract,
    )
}

fn fixture_engine_files(
    base_url: &str,
) -> (
    UpdateConfig,
    String,
    Vec<u8>,
    String,
    Vec<u8>,
    EngineUpdate,
    ReleaseContract,
) {
    fixture_engine_files_from(
        release_fixture(),
        base_url,
        "rocm",
        "linux-x86_64-rocm-0123456789ab",
        "linux-x86_64-cpu-000000000000",
        "linux",
    )
}

fn host_fixture_engine_files(
    base_url: &str,
) -> (
    UpdateConfig,
    String,
    Vec<u8>,
    String,
    Vec<u8>,
    EngineUpdate,
    ReleaseContract,
) {
    let config_engine_id = if cfg!(windows) {
        "windows-x86_64-cpu-000000000000"
    } else {
        "linux-x86_64-cpu-000000000000"
    };
    fixture_engine_files_from(
        host_release_fixture(),
        base_url,
        host_test_backend(),
        host_test_engine_id(),
        config_engine_id,
        host_test_os(),
    )
}

fn feed_json_with_host_backend(version: &str, contract: &ReleaseContract) -> serde_json::Value {
    let key = updates::platform_key(host_test_os(), "x86_64", host_test_backend(), "native");
    let package_url = if cfg!(windows) {
        "http://127.0.0.1:1/cuda.exe"
    } else {
        "http://127.0.0.1:1/rocm.AppImage"
    };
    serde_json::json!({
        "version": version,
        "notes": "Test release",
        "platforms": {
            key: {
                "url": package_url,
                "signature": "unused",
                "localsr": serde_json::to_value(contract).unwrap(),
            },
            "darwin-aarch64-mps-native": {
                "url": "http://127.0.0.1:1/mac.app.tar.gz",
                "signature": "unused",
                "localsr": serde_json::to_value(contract).unwrap(),
            }
        }
    })
}

fn feed_json_with_rocm(version: &str, contract: &ReleaseContract) -> serde_json::Value {
    serde_json::json!({
        "version": version,
        "notes": "Test release",
        "platforms": {
            "linux-x86_64-rocm-native": {
                "url": "http://127.0.0.1:1/rocm.AppImage",
                "signature": "unused",
                "localsr": serde_json::to_value(contract).unwrap(),
            },
            "darwin-aarch64-mps-native": {
                "url": "http://127.0.0.1:1/mac.app.tar.gz",
                "signature": "unused",
                "localsr": serde_json::to_value(contract).unwrap(),
            }
        }
    })
}

/// Serve files with HTTP Range (206 Partial Content) support and record `Range:` headers.
fn serve_with_ranges(
    files: Vec<(String, Vec<u8>)>,
    max_requests: usize,
) -> (String, Arc<Mutex<Vec<String>>>, std::thread::JoinHandle<()>) {
    let listener = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
    listener.set_nonblocking(true).unwrap();
    let base = format!("http://{}", listener.local_addr().unwrap());
    let seen_ranges = Arc::new(Mutex::new(Vec::new()));
    let ranges_clone = seen_ranges.clone();
    let server = std::thread::spawn(move || {
        let mut handled = 0;
        let deadline = std::time::Instant::now() + Duration::from_secs(10);
        while handled < max_requests && std::time::Instant::now() < deadline {
            let mut socket = match listener.accept() {
                Ok((socket, _)) => socket,
                Err(error) if error.kind() == std::io::ErrorKind::WouldBlock => {
                    std::thread::sleep(Duration::from_millis(10));
                    continue;
                }
                Err(error) => panic!("{error}"),
            };
            socket.set_nonblocking(false).unwrap();
            handled += 1;
            let mut request = Vec::new();
            let mut buffer = [0u8; 2048];
            while !request.windows(4).any(|w| w == b"\r\n\r\n") {
                let count = socket.read(&mut buffer).unwrap();
                if count == 0 {
                    break;
                }
                request.extend_from_slice(&buffer[..count]);
            }
            let req_text = String::from_utf8_lossy(&request);
            let path = req_text
                .lines()
                .next()
                .and_then(|line| line.split_whitespace().nth(1))
                .unwrap_or("/")
                .trim_start_matches('/');
            let range_header = req_text.lines().find_map(|line| {
                let (name, val) = line.split_once(':')?;
                name.eq_ignore_ascii_case("range")
                    .then(|| val.trim().to_owned())
            });
            if let Some(ref r) = range_header {
                ranges_clone.lock().unwrap().push(r.clone());
            }
            let Some((_, body)) = files.iter().find(|(name, _)| name == path) else {
                let _ = write!(
                    socket,
                    "HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
                );
                continue;
            };
            if let Some(offset) = range_header
                .as_deref()
                .and_then(|r| r.strip_prefix("bytes="))
                .and_then(|r| r.strip_suffix('-'))
                .and_then(|s| s.parse::<usize>().ok())
            {
                if offset < body.len() {
                    let slice = &body[offset..];
                    let end = body.len() - 1;
                    let total = body.len();
                    write!(
                        socket,
                        "HTTP/1.1 206 Partial Content\r\nContent-Range: bytes {offset}-{end}/{total}\r\nContent-Length: {}\r\nConnection: close\r\n\r\n",
                        slice.len()
                    )
                    .unwrap();
                    let _ = socket.write_all(slice);
                } else {
                    let _ = write!(
                        socket,
                        "HTTP/1.1 416 Range Not Satisfiable\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
                    );
                }
            } else {
                write!(
                    socket,
                    "HTTP/1.1 200 OK\r\nContent-Length: {}\r\nConnection: close\r\n\r\n",
                    body.len()
                )
                .unwrap();
                let _ = socket.write_all(body);
            }
        }
    });
    (base, seen_ranges, server)
}

#[test]
fn a_deb_install_downloads_the_engines_of_the_native_feed_entries() {
    // The .deb has no feed entry of its own (apt installs its updates), but GPU engines
    // still come from the signed native entries, into the user's app-data folder.
    let (config, _, _, _, _, _, contract) = fixture_engine_files("http://127.0.0.1:1");
    let feed = feed_json_with_rocm("0.3.7-beta", &contract);
    let deb = UpdateConfig {
        kind: "deb".into(),
        ..config.clone()
    };
    let entries =
        parse_feed_engines_for(&feed, &deb, "beta", "0.3.7-beta", "linux", "x86_64").unwrap();
    assert_eq!(entries.len(), 1);
    assert_eq!(entries[0].backend, "rocm");
    assert_eq!(entries[0].engine_id, "linux-x86_64-rocm-0123456789ab");
}

#[test]
fn catalog_lists_all_backends_for_current_os_and_arch_while_app_updates_keep_compiled_backend() {
    let (config, _, _, _, _, _, contract) = fixture_engine_files("http://127.0.0.1:1");
    let feed = feed_json_with_rocm("0.3.7-beta", &contract);

    // Compiled backend is "cpu", yet engine catalog on linux/x86_64 lists "rocm" for the current version.
    let entries =
        parse_feed_engines_for(&feed, &config, "beta", "0.3.7-beta", "linux", "x86_64").unwrap();
    assert_eq!(entries.len(), 1);
    assert_eq!(entries[0].backend, "rocm");
    assert_eq!(entries[0].engine_id, "linux-x86_64-rocm-0123456789ab");
    let listed = contract.engine.as_ref().unwrap().files.as_ref().unwrap();
    assert_eq!(entries[0].engine.files.as_ref().unwrap().name, listed.name);
    assert_eq!(entries[0].size, 308 + 195 + listed.size);
    assert_eq!(
        entries[0].manifest_url,
        "http://127.0.0.1:1/engine-payload.json"
    );

    // App update validation STILL rejects the entry whose backend differs from config.backend.
    assert!(updates::validate_contract(&config, "beta", "0.3.7-beta", &contract).is_err());

    // Other OS or arch does not see the linux-x86_64 entry.
    assert!(
        parse_feed_engines_for(&feed, &config, "beta", "0.3.7-beta", "windows", "x86_64")
            .unwrap()
            .is_empty()
    );
    assert!(
        parse_feed_engines_for(&feed, &config, "beta", "0.3.7-beta", "linux", "aarch64")
            .unwrap()
            .is_empty()
    );

    // Older feed version than installed is rejected (rollback protection).
    assert!(parse_feed_engines_for(&feed, &config, "beta", "0.4.0", "linux", "x86_64").is_err());

    // Tampered manifest size or forged statement is rejected.
    let mut tampered = contract.clone();
    tampered.engine.as_mut().unwrap().manifest.size += 1;
    let tampered_feed = feed_json_with_rocm("0.3.7-beta", &tampered);
    assert!(parse_feed_engines_for(
        &tampered_feed,
        &config,
        "beta",
        "0.3.7-beta",
        "linux",
        "x86_64"
    )
    .is_err());
}

#[test]
fn host_runs_active_installed_engine_with_different_id_when_os_arch_and_handshake_match() {
    let root = tempfile::tempdir().unwrap();
    let paths = AppPaths::under(root.path());
    let id = "windows-x86_64-cuda-9999";
    let exe = paths
        .next_root
        .join("engines")
        .join(id)
        .join("engine")
        .join(worker_executable_name_for_os("windows"));
    fs::create_dir_all(exe.parent().unwrap()).unwrap();
    fs::write(&exe, b"cuda-worker").unwrap();
    fs::write(paths.next_root.join("active-engine.txt"), id).unwrap();

    // Without handshake metadata, a host compiled for cpu ignores the different id.
    assert_eq!(
        updates::active_engine_for_host(
            &paths,
            false,
            "windows-x86_64-cpu-1111",
            "windows",
            "x86_64"
        ),
        None
    );

    // Even an id matching the bundle cannot make an unverified directory trusted.
    assert_eq!(
        updates::active_engine_for_host(&paths, false, id, "windows", "x86_64"),
        None
    );

    // Once handshake metadata confirms same OS/arch and protocol, the host runs it.
    let mut meta = EngineMeta {
        id: id.into(),
        backend: "cuda".into(),
        os: "windows".into(),
        arch: "x86_64".into(),
        protocol_version: PROTOCOL_VERSION,
        handshake_passed: true,
        verified_install: true,
        version: "0.5.0-beta".into(),
        files: updates::test_engine_files(&paths.next_root, id),
    };
    write_engine_meta(&paths.next_root, &meta).unwrap();
    crate::engine_files::test_signing::write_list_on(
        &paths.next_root,
        id,
        &meta.files,
        "windows",
        "x86_64",
    );
    assert_eq!(
        updates::active_engine_for_host(
            &paths,
            false,
            "windows-x86_64-cpu-1111",
            "windows",
            "x86_64"
        ),
        Some(exe.clone())
    );

    // Wrong OS, wrong arch, failed handshake, or Store distribution is rejected.
    assert_eq!(
        updates::active_engine_for_host(
            &paths,
            false,
            "windows-x86_64-cpu-1111",
            "linux",
            "x86_64"
        ),
        None
    );
    assert_eq!(
        updates::active_engine_for_host(
            &paths,
            false,
            "windows-x86_64-cpu-1111",
            "windows",
            "aarch64"
        ),
        None
    );
    assert_eq!(
        updates::active_engine_for_host(
            &paths,
            true,
            "windows-x86_64-cpu-1111",
            "windows",
            "x86_64"
        ),
        None
    );
    meta.handshake_passed = false;
    write_engine_meta(&paths.next_root, &meta).unwrap();
    assert_eq!(
        updates::active_engine_for_host(
            &paths,
            false,
            "windows-x86_64-cpu-1111",
            "windows",
            "x86_64"
        ),
        None
    );

    // Bundled CPU engine stays the fallback when active installed engine is missing/deactivated.
    let bundled = Some(PathBuf::from("/app/engine/localsr-worker"));
    assert_eq!(
        updates::choose_engine("windows-x86_64-cpu-1111", bundled.clone(), None),
        bundled
    );
    updates::deactivate_active_engine(&paths).unwrap();
    assert!(!paths.next_root.join("active-engine.txt").exists());
}

#[test]
fn install_engine_resumes_from_partial_file_verifies_signature_and_activates() {
    let (_, _, manifest_bytes, part_name, part_bytes, _, mut contract) =
        host_fixture_engine_files("http://127.0.0.1:1");

    // Spin up a server knowing its exact base URL for beta.json + engine files.
    let listener = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
    listener.set_nonblocking(true).unwrap();
    let base = format!("http://{}", listener.local_addr().unwrap());
    contract.engine.as_mut().unwrap().manifest.url = format!("{base}/engine-payload.json");
    contract.engine.as_mut().unwrap().parts[0].url = format!("{base}/{part_name}");
    contract
        .engine
        .as_mut()
        .unwrap()
        .files
        .as_mut()
        .unwrap()
        .url = format!("{base}/engine-files.json");
    let feed_bytes =
        serde_json::to_vec(&feed_json_with_host_backend("0.3.7-beta", &contract)).unwrap();
    let (mut config, _, _, _, _, _, _) = host_fixture_engine_files(&base);
    config.feed = base.clone();

    let seen_ranges = Arc::new(Mutex::new(Vec::new()));
    let ranges_clone = seen_ranges.clone();
    let list_bytes = fixture_list_bytes(
        &manifest_bytes,
        &part_name,
        &part_bytes,
        host_test_engine_id(),
        host_test_os(),
    );
    let files = [
        ("beta.json".to_owned(), feed_bytes),
        ("engine-payload.json".to_owned(), manifest_bytes),
        ("engine-files.json".to_owned(), list_bytes),
        (part_name.clone(), part_bytes.clone()),
    ];
    let server = std::thread::spawn(move || {
        let mut handled = 0;
        let deadline = std::time::Instant::now() + Duration::from_secs(10);
        while handled < 4 && std::time::Instant::now() < deadline {
            let mut socket = match listener.accept() {
                Ok((s, _)) => s,
                Err(e) if e.kind() == std::io::ErrorKind::WouldBlock => {
                    std::thread::sleep(Duration::from_millis(10));
                    continue;
                }
                Err(e) => panic!("{e}"),
            };
            socket.set_nonblocking(false).unwrap();
            handled += 1;
            let mut req = Vec::new();
            let mut buf = [0u8; 2048];
            while !req.windows(4).any(|w| w == b"\r\n\r\n") {
                let n = socket.read(&mut buf).unwrap();
                if n == 0 {
                    break;
                }
                req.extend_from_slice(&buf[..n]);
            }
            let text = String::from_utf8_lossy(&req);
            let path = text
                .lines()
                .next()
                .and_then(|l| l.split_whitespace().nth(1))
                .unwrap_or("/")
                .trim_start_matches('/');
            let range = text.lines().find_map(|l| {
                let (k, v) = l.split_once(':')?;
                k.eq_ignore_ascii_case("range").then(|| v.trim().to_owned())
            });
            if let Some(ref r) = range {
                ranges_clone.lock().unwrap().push(r.clone());
            }
            let (_, body) = files.iter().find(|(n, _)| n == path).unwrap();
            if let Some(offset) = range
                .as_deref()
                .and_then(|r| r.strip_prefix("bytes="))
                .and_then(|r| r.strip_suffix('-'))
                .and_then(|s| s.parse::<usize>().ok())
            {
                let slice = &body[offset..];
                let end = body.len() - 1;
                let total = body.len();
                write!(
                    socket,
                    "HTTP/1.1 206 Partial Content\r\nContent-Range: bytes {offset}-{end}/{total}\r\nContent-Length: {}\r\nConnection: close\r\n\r\n",
                    slice.len()
                )
                .unwrap();
                socket.write_all(slice).unwrap();
            } else {
                write!(
                    socket,
                    "HTTP/1.1 200 OK\r\nContent-Length: {}\r\nConnection: close\r\n\r\n",
                    body.len()
                )
                .unwrap();
                socket.write_all(body).unwrap();
            }
        }
    });

    let root = tempfile::tempdir().unwrap();
    let paths = AppPaths::under(root.path());
    let state = Arc::new(AppState::from_paths(paths.clone()).unwrap());
    lock(&state.settings).unwrap().privacy_choice_made = true;

    let engine_id = host_test_engine_id();
    // Seed a partial .part file in updates storage as if a prior download stopped after 80 bytes.
    let cache_dir = paths
        .next_root
        .join("updates")
        .join("engine-cache")
        .join(engine_id);
    fs::create_dir_all(&cache_dir).unwrap();
    fs::write(
        cache_dir.join(format!("{part_name}.part")),
        &part_bytes[..80],
    )
    .unwrap();

    let previous = paths
        .next_root
        .join("engines")
        .join(engine_id)
        .join("engine");
    fs::create_dir_all(&previous).unwrap();
    fs::write(
        previous.join(worker_executable_name()),
        b"unverified leftover",
    )
    .unwrap();
    let previous_during_handshake = previous.clone();

    tauri::async_runtime::block_on(install_engine_for(
        &state,
        None,
        &config,
        host_test_backend(),
        "0.3.7-beta",
        host_test_os(),
        "x86_64",
        move |exe| {
            assert_eq!(fs::read(exe).unwrap(), b"worker");
            assert_eq!(
                fs::read(previous_during_handshake.join(worker_executable_name())).unwrap(),
                b"unverified leftover"
            );
            Ok(())
        },
    ))
    .unwrap();
    server.join().unwrap();
    assert_eq!(seen_ranges.lock().unwrap().as_slice(), &["bytes=80-"]);
    assert_eq!(
        fs::read_to_string(paths.next_root.join("active-engine.txt")).unwrap(),
        engine_id
    );
    assert_eq!(
        fs::read(
            paths
                .next_root
                .join("engines")
                .join(engine_id)
                .join("engine")
                .join(worker_executable_name())
        )
        .unwrap(),
        b"worker"
    );
    assert!(!cache_dir.exists());
    assert_eq!(state.engines.snapshot_status().stage, "installed");
}

#[test]
fn download_file_resumable_refuses_wrong_hash_and_preserves_partial_on_cancel() {
    let (mut config, _, _, part_name, mut part_bytes, engine, _) =
        fixture_engine_files("http://127.0.0.1:1");
    let bad_part = {
        let mut corrupted = part_bytes.clone();
        corrupted[100] ^= 0xff;
        corrupted
    };
    let (base, _, server) = serve_with_ranges(vec![(part_name.clone(), bad_part)], 1);
    config.feed = base.clone();
    let mut part = engine.parts[0].clone();
    part.url = format!("{base}/{part_name}");

    let root = tempfile::tempdir().unwrap();
    let partial = root.path().join(format!("{part_name}.part"));
    fs::write(&partial, &part_bytes[..50]).unwrap();
    let cancel = AtomicBool::new(false);
    let err = tauri::async_runtime::block_on(download_file_resumable(
        &part,
        root.path(),
        &config,
        &cancel,
        &mut |_| {},
    ))
    .unwrap_err();
    server.join().unwrap();
    assert!(err.to_string().contains("checksum") || err.to_string().contains("signature"));
    // Untrusted complete file with bad hash must be removed, not kept.
    assert!(!partial.exists());
    assert!(!root.path().join(&part_name).exists());

    // Cancellation before/during transfer keeps .part for later resume.
    part_bytes.truncate(part_bytes.len());
    let (base2, _, server2) = serve_with_ranges(vec![(part_name.clone(), part_bytes.clone())], 1);
    config.feed = base2.clone();
    part.url = format!("{base2}/{part_name}");
    fs::write(&partial, &part_bytes[..40]).unwrap();
    let cancel_now = AtomicBool::new(true);
    let err = tauri::async_runtime::block_on(download_file_resumable(
        &part,
        root.path(),
        &config,
        &cancel_now,
        &mut |_| {},
    ))
    .unwrap_err();
    drop(server2);
    assert!(err.to_string().contains("cancelled"));
    assert_eq!(fs::read(&partial).unwrap(), &part_bytes[..40]);
}

#[test]
fn install_engine_refuses_privacy_unset_running_job_low_space_and_failed_handshake() {
    let (mut config, _, manifest_bytes, part_name, part_bytes, _, mut contract) =
        host_fixture_engine_files("http://127.0.0.1:1");
    let root = tempfile::tempdir().unwrap();
    let paths = AppPaths::under(root.path());
    let state = Arc::new(AppState::from_paths(paths.clone()).unwrap());

    // 1. Before privacy_choice_made -> refused.
    let err = tauri::async_runtime::block_on(install_engine_for(
        &state,
        None,
        &config,
        host_test_backend(),
        "0.3.7-beta",
        host_test_os(),
        "x86_64",
        |_| Ok(()),
    ))
    .unwrap_err();
    assert!(err.to_string().contains("privacy"));

    lock(&state.settings).unwrap().privacy_choice_made = true;

    // 2. While a job runs -> refused.
    lock(&state.runtime).unwrap().active_job_id = "job-1".into();
    let err = tauri::async_runtime::block_on(install_engine_for(
        &state,
        None,
        &config,
        host_test_backend(),
        "0.3.7-beta",
        host_test_os(),
        "x86_64",
        |_| Ok(()),
    ))
    .unwrap_err();
    assert!(err.to_string().contains("active jobs"));
    lock(&state.runtime).unwrap().active_job_id.clear();

    // Pre-populate verified catalog so disk space and handshake tests don't need extra feed fetch.
    let list_bytes = fixture_list_bytes(
        &manifest_bytes,
        &part_name,
        &part_bytes,
        host_test_engine_id(),
        host_test_os(),
    );
    let (base, _, server) = serve_with_ranges(
        vec![
            ("engine-payload.json".into(), manifest_bytes),
            ("engine-files.json".into(), list_bytes),
            (part_name.clone(), part_bytes),
        ],
        3,
    );
    config.feed = base.clone();
    contract.engine.as_mut().unwrap().manifest.url = format!("{base}/engine-payload.json");
    contract.engine.as_mut().unwrap().parts[0].url = format!("{base}/{part_name}");
    contract
        .engine
        .as_mut()
        .unwrap()
        .files
        .as_mut()
        .unwrap()
        .url = format!("{base}/engine-files.json");
    let entries = parse_feed_engines_for(
        &feed_json_with_host_backend("0.3.7-beta", &contract),
        &config,
        "beta",
        "0.3.7-beta",
        host_test_os(),
        "x86_64",
    )
    .unwrap();
    *lock(&state.engines.catalog).unwrap() = entries;

    // 3. Too little disk space -> refused before download.
    FREE_SPACE_OVERRIDE.with(|cell| cell.set(Some(1024)));
    let err = tauri::async_runtime::block_on(install_engine_for(
        &state,
        None,
        &config,
        host_test_backend(),
        "0.3.7-beta",
        host_test_os(),
        "x86_64",
        |_| Ok(()),
    ))
    .unwrap_err();
    FREE_SPACE_OVERRIDE.with(|cell| cell.set(None));
    assert!(err.to_string().contains("disk space"));

    // 4. Failed handshake keeps previous active engine and removes broken install.
    fs::write(paths.next_root.join("active-engine.txt"), b"previous-id").unwrap();
    let err = tauri::async_runtime::block_on(install_engine_for(
        &state,
        None,
        &config,
        host_test_backend(),
        "0.3.7-beta",
        host_test_os(),
        "x86_64",
        |_| Err(AppError::Worker("handshake failed".into())),
    ))
    .unwrap_err();
    server.join().unwrap();
    assert!(err.to_string().contains("handshake failed"));
    assert_eq!(
        fs::read_to_string(paths.next_root.join("active-engine.txt")).unwrap(),
        "previous-id"
    );
    assert!(!paths
        .next_root
        .join("engines")
        .join(host_test_engine_id())
        .exists());
}

#[test]
fn use_engine_and_remove_engine_switch_protect_active_and_remove_inactive() {
    let root = tempfile::tempdir().unwrap();
    let paths = AppPaths::under(root.path());
    let state = Arc::new(AppState::from_paths(paths.clone()).unwrap());
    let config = UpdateConfig {
        public_key: "KEY".into(),
        feed: "https://example.test/updates".into(),
        backend: "cpu".into(),
        engine_id: "linux-x86_64-cpu-v1".into(),
        kind: "native".into(),
    };

    let rocm_id = "linux-x86_64-rocm-v1";
    let rocm_exe = paths
        .next_root
        .join("engines")
        .join(rocm_id)
        .join("engine")
        .join(worker_executable_name_for_os("linux"));
    fs::create_dir_all(rocm_exe.parent().unwrap()).unwrap();
    fs::write(&rocm_exe, b"rocm").unwrap();
    write_engine_meta(
        &paths.next_root,
        &EngineMeta {
            id: rocm_id.into(),
            backend: "rocm".into(),
            os: "linux".into(),
            arch: "x86_64".into(),
            protocol_version: PROTOCOL_VERSION,
            handshake_passed: true,
            verified_install: true,
            version: "0.5.0-beta".into(),
            files: updates::test_engine_files(&paths.next_root, rocm_id),
        },
    )
    .unwrap();
    crate::engine_files::test_signing::write_list_on(
        &paths.next_root,
        rocm_id,
        &updates::test_engine_files(&paths.next_root, rocm_id),
        "linux",
        "x86_64",
    );

    // Switch to installed ROCm engine.
    use_engine_for(&state, None, &config, "rocm", "linux", "x86_64", |_| Ok(())).unwrap();
    assert_eq!(
        fs::read_to_string(paths.next_root.join("active-engine.txt")).unwrap(),
        rocm_id
    );

    // Cannot remove the active engine or "bundled" or missing engine.
    assert!(remove_engine_in(&state, None, &config, rocm_id).is_err());
    assert!(remove_engine_in(&state, None, &config, "bundled").is_err());
    assert!(remove_engine_in(&state, None, &config, "../escape").is_err());

    // Cannot switch to a backend that is not installed.
    assert!(use_engine_for(&state, None, &config, "cuda", "linux", "x86_64", |_| Ok(())).is_err());

    // Switch back to bundled CPU engine.
    use_engine_for(&state, None, &config, "cpu", "linux", "x86_64", |_| Ok(())).unwrap();
    assert!(!paths.next_root.join("active-engine.txt").exists());

    // Now the inactive ROCm engine can be removed.
    remove_engine_in(&state, None, &config, rocm_id).unwrap();
    assert!(!paths.next_root.join("engines").join(rocm_id).exists());
}

#[test]
fn import_engine_verifies_signatures_reuses_install_manifest_and_enforces_grants() {
    let (config, _, manifest_bytes, part_name, part_bytes, engine, _) =
        host_fixture_engine_files("http://127.0.0.1:1");
    let root = tempfile::tempdir().unwrap();
    let paths = AppPaths::under(root.path());
    let state = Arc::new(AppState::from_paths(paths.clone()).unwrap());

    let import_dir = root.path().join("offline-download");
    fs::create_dir_all(&import_dir).unwrap();
    let manifest_path = import_dir.join("LocalSR-test.engine-payload.json");
    let manifest_sig_path = import_dir.join("LocalSR-test.engine-payload.json.sig");
    let part_path = import_dir.join(&part_name);
    let part_sig_path = import_dir.join(format!("{part_name}.sig"));

    fs::write(&manifest_path, &manifest_bytes).unwrap();
    fs::write(&manifest_sig_path, &engine.manifest.signature).unwrap();
    fs::write(&part_path, &part_bytes).unwrap();
    fs::write(&part_sig_path, &engine.parts[0].signature).unwrap();
    write_import_list(&manifest_path, host_test_engine_id(), host_test_os());

    // Grants check: ungranted manifest path is refused, granted path succeeds.
    assert!(state.grants.check_engine_manifest(&manifest_path).is_err());
    state.grants.grant_engine_manifest(&manifest_path);
    assert!(state.grants.check_engine_manifest(&manifest_path).is_ok());

    // Unsupported backend on the other OS (e.g. ROCM on Windows, or CUDA on macOS;
    // on Windows our CUDA fixture is refused on macOS, or we pass "macos" as wrong OS).
    assert!(import_engine_for(
        &state,
        None,
        &config,
        &manifest_path,
        "0.5.1-beta",
        "macos",
        "x86_64",
        |_| Ok(())
    )
    .is_err());

    // Valid import on the host OS installs via install_manifest, passes handshake, and activates.
    let meta = import_engine_for(
        &state,
        None,
        &config,
        &manifest_path,
        "0.5.1-beta",
        host_test_os(),
        "x86_64",
        |exe| {
            assert_eq!(fs::read(exe).unwrap(), b"worker");
            Ok(())
        },
    )
    .unwrap();
    assert_eq!(meta.backend, host_test_backend());
    assert_eq!(
        fs::read_to_string(paths.next_root.join("active-engine.txt")).unwrap(),
        meta.id
    );

    // Without its signed file list, or with one signed by another key, it is refused.
    let list_path = import_dir.join("LocalSR-test.engine-files.json");
    let list_sig_path = import_dir.join("LocalSR-test.engine-files.json.sig");
    let list_signature = fs::read_to_string(&list_sig_path).unwrap();
    let import = || {
        import_engine_for(
            &state,
            None,
            &config,
            &manifest_path,
            "0.5.1-beta",
            host_test_os(),
            "x86_64",
            |_| Ok(()),
        )
    };
    fs::write(
        &list_sig_path,
        crate::engine_files::test_signing::sign_with_another_key(&fs::read(&list_path).unwrap()),
    )
    .unwrap();
    assert!(import().is_err());
    fs::remove_file(&list_sig_path).unwrap();
    assert!(import().is_err());
    fs::write(&list_sig_path, &list_signature).unwrap();
    fs::remove_file(&list_path).unwrap();
    assert!(import().unwrap_err().to_string().contains("file list"));
    write_import_list(&manifest_path, host_test_engine_id(), host_test_os());
    assert!(import().is_ok());

    // Tampered part or missing .sig is refused.
    fs::write(&part_path, b"corrupted").unwrap();
    assert!(import_engine_for(
        &state,
        None,
        &config,
        &manifest_path,
        "0.5.1-beta",
        host_test_os(),
        "x86_64",
        |_| Ok(())
    )
    .is_err());
    fs::write(&part_path, &part_bytes).unwrap();
    fs::remove_file(&manifest_sig_path).unwrap();
    assert!(import_engine_for(
        &state,
        None,
        &config,
        &manifest_path,
        "0.5.1-beta",
        host_test_os(),
        "x86_64",
        |_| Ok(())
    )
    .is_err());
}

fn check_install_failure_status(failure: &'static str) {
    let (config, _, manifest_bytes, part_name, part_bytes, _, contract) =
        host_fixture_engine_files("http://127.0.0.1:1");
    let root = tempfile::tempdir().unwrap();
    let paths = AppPaths::under(root.path());
    let state = Arc::new(AppState::from_paths(paths.clone()).unwrap());
    lock(&state.settings).unwrap().privacy_choice_made = true;
    let entries = parse_feed_engines_for(
        &feed_json_with_host_backend("0.3.7-beta", &contract),
        &config,
        "beta",
        "0.3.7-beta",
        host_test_os(),
        "x86_64",
    )
    .unwrap();
    let meta_path = paths
        .next_root
        .join("engines")
        .join(&entries[0].engine_id)
        .join("meta.json");
    let cache = paths
        .next_root
        .join("updates/engine-cache")
        .join(&entries[0].engine_id);
    fs::create_dir_all(&cache).unwrap();
    fs::write(
        cache.join("engine-files.json"),
        fixture_list_bytes(
            &manifest_bytes,
            &part_name,
            &part_bytes,
            &entries[0].engine_id,
            host_test_os(),
        ),
    )
    .unwrap();
    fs::write(cache.join("engine-payload.json"), manifest_bytes).unwrap();
    fs::write(cache.join(part_name), part_bytes).unwrap();
    *lock(&state.engines.catalog).unwrap() = entries;
    let during = state.clone();
    let result = tauri::async_runtime::block_on(install_engine_for(
        &state,
        None,
        &config,
        host_test_backend(),
        "0.3.7-beta",
        host_test_os(),
        "x86_64",
        move |_| {
            match failure {
                "job" => lock(&during.runtime).unwrap().active_job_id = "job".into(),
                "metadata" => fs::create_dir(meta_path).unwrap(),
                "panic" => panic!("handshake task failed"),
                "late_cancel" => {
                    during.engines.cancel.store(true, Ordering::SeqCst);
                    return Err(AppError::Worker("injected handshake failure".into()));
                }
                _ => unreachable!(),
            }
            Ok(())
        },
    ));
    assert!(result.is_err());
    let events = lock(&state.engines.terminal_events).unwrap();
    assert_eq!(events.len(), 1, "expected one terminal event for {failure}");
    assert_eq!(events[0].stage, "error");
    if failure == "late_cancel" {
        assert!(events[0]
            .error
            .as_deref()
            .unwrap()
            .contains("injected handshake failure"));
    }
}

#[test]
fn install_reports_error_when_job_starts_during_handshake() {
    check_install_failure_status("job");
}

#[test]
fn install_reports_metadata_and_handshake_task_errors() {
    check_install_failure_status("metadata");
    check_install_failure_status("panic");
}

#[test]
fn late_cancel_does_not_reclassify_handshake_failure() {
    check_install_failure_status("late_cancel");
}

#[test]
fn reimport_handshake_failure_preserves_active_engine() {
    let (config, _, manifest_bytes, part_name, part_bytes, engine, _) =
        host_fixture_engine_files("http://127.0.0.1:1");
    let root = tempfile::tempdir().unwrap();
    let paths = AppPaths::under(root.path());
    let state = Arc::new(AppState::from_paths(paths.clone()).unwrap());
    let import_dir = root.path().join("import");
    fs::create_dir_all(&import_dir).unwrap();
    let manifest = import_dir.join("payload.json");
    fs::write(&manifest, &manifest_bytes).unwrap();
    fs::write(
        import_dir.join("payload.json.sig"),
        &engine.manifest.signature,
    )
    .unwrap();
    fs::write(import_dir.join(&part_name), &part_bytes).unwrap();
    fs::write(
        import_dir.join(format!("{part_name}.sig")),
        &engine.parts[0].signature,
    )
    .unwrap();
    write_import_list(&manifest, host_test_engine_id(), host_test_os());
    let meta = import_engine_for(
        &state,
        None,
        &config,
        &manifest,
        "0.5.1-beta",
        host_test_os(),
        "x86_64",
        |_| Ok(()),
    )
    .unwrap();
    let exe = paths
        .next_root
        .join("engines")
        .join(&meta.id)
        .join("engine")
        .join(worker_executable_name());
    assert!(import_engine_for(
        &state,
        None,
        &config,
        &manifest,
        "0.5.1-beta",
        host_test_os(),
        "x86_64",
        |_| Err(AppError::Worker("failed".into()))
    )
    .is_err());
    assert_eq!(fs::read(exe).unwrap(), b"worker");
    assert_eq!(
        fs::read_to_string(paths.next_root.join("active-engine.txt")).unwrap(),
        meta.id
    );
    lock(&state.worker.failed_engines)
        .unwrap()
        .insert(meta.id.clone());
    import_engine_for(
        &state,
        None,
        &config,
        &manifest,
        "0.5.1-beta",
        host_test_os(),
        "x86_64",
        |_| Ok(()),
    )
    .unwrap();
    assert!(!lock(&state.worker.failed_engines)
        .unwrap()
        .contains(&meta.id));
}

#[test]
fn app_updates_keep_the_users_chosen_backend() {
    let (config, _, _, _, _, _, rocm_contract) = fixture_engine_files("http://127.0.0.1:1");
    let root = tempfile::tempdir().unwrap();
    let paths = AppPaths::under(root.path());
    let state = Arc::new(AppState::from_paths(paths.clone()).unwrap());

    // Pretend the user installed an older ROCm engine on a Linux host whose compiled backend is "cpu".
    let old_rocm = "linux-x86_64-rocm-old";
    let old_exe = paths
        .next_root
        .join("engines")
        .join(old_rocm)
        .join("engine")
        .join(worker_executable_name_for_os("linux"));
    fs::create_dir_all(old_exe.parent().unwrap()).unwrap();
    fs::write(&old_exe, b"old-rocm").unwrap();
    write_engine_meta(
        &paths.next_root,
        &EngineMeta {
            id: old_rocm.into(),
            backend: "rocm".into(),
            os: "linux".into(),
            arch: "x86_64".into(),
            protocol_version: PROTOCOL_VERSION,
            handshake_passed: true,
            verified_install: true,
            version: "0.3.6-beta".into(),
            files: updates::test_engine_files(&paths.next_root, old_rocm),
        },
    )
    .unwrap();
    crate::engine_files::test_signing::write_list_on(
        &paths.next_root,
        old_rocm,
        &updates::test_engine_files(&paths.next_root, old_rocm),
        "linux",
        "x86_64",
    );
    fs::write(paths.next_root.join("active-engine.txt"), old_rocm).unwrap();
    assert_eq!(
        updates::chosen_backend_for(&paths, &config, "linux", "x86_64"),
        "rocm"
    );

    // A new release feed has both cpu and rocm entries; the update resolves the rocm engine.
    let mut cpu_contract = rocm_contract.clone();
    cpu_contract.backend = "cpu".into();
    cpu_contract.engine_id = "linux-x86_64-cpu-new".into();
    let feed = serde_json::json!({
        "version": "0.3.7-beta",
        "platforms": {
            updates::platform_key("linux", "x86_64", "cpu", "native"): {
                "localsr": serde_json::to_value(&cpu_contract).unwrap(),
            },
            updates::platform_key("linux", "x86_64", "rocm", "native"): {
                "localsr": serde_json::to_value(&rocm_contract).unwrap(),
            }
        }
    });

    let resolved = updates::resolve_update_engine_for_backend_on(
        &feed,
        &config,
        &cpu_contract,
        "beta",
        "0.3.7-beta",
        "0.3.6-beta",
        &paths,
        "linux",
        "x86_64",
    )
    .unwrap();
    assert_eq!(resolved.backend, "rocm");
    assert_eq!(resolved.engine_id, "linux-x86_64-rocm-0123456789ab");

    // Switching back to bundled CPU makes updates follow "cpu" again.
    use_engine_for(&state, None, &config, "cpu", "linux", "x86_64", |_| Ok(())).unwrap();
    assert_eq!(
        updates::chosen_backend_for(&paths, &config, "linux", "x86_64"),
        "cpu"
    );
    let resolved_cpu = updates::resolve_update_engine_for_backend_on(
        &feed,
        &config,
        &cpu_contract,
        "beta",
        "0.3.7-beta",
        "0.3.6-beta",
        &paths,
        "linux",
        "x86_64",
    )
    .unwrap();
    assert_eq!(resolved_cpu.backend, "cpu");
    assert_eq!(resolved_cpu.engine_id, "linux-x86_64-cpu-new");
}

#[cfg(unix)]
#[test]
fn real_worker_handshake_passes_and_fails_with_executable_script() {
    use std::os::unix::fs::PermissionsExt;

    let root = tempfile::tempdir().unwrap();
    let good_worker = root.path().join("good-worker");
    fs::write(
        &good_worker,
        r#"#!/bin/sh
printf '{"type":"worker_ready","data":{}}\n'
IFS= read -r _handshake
printf '{"type":"engine_info","data":{"protocol_version":1,"minimum_protocol_version":1,"engine_id":"localsr.pytorch-spandrel","engine_version":"0.5.0","features":[],"model_formats":[],"video_engines":[]}}\n'
IFS= read -r _shutdown
exit 0
"#,
    )
    .unwrap();
    fs::set_permissions(&good_worker, fs::Permissions::from_mode(0o755)).unwrap();
    let info = crate::headless_smoke::run_worker_handshake(
        &good_worker,
        Duration::from_secs(10),
        true,
        root.path(),
    )
    .unwrap();
    assert_eq!(info.engine_id, "localsr.pytorch-spandrel");

    let bad_worker = root.path().join("bad-worker");
    fs::write(&bad_worker, "#!/bin/sh\nexit 1\n").unwrap();
    fs::set_permissions(&bad_worker, fs::Permissions::from_mode(0o755)).unwrap();
    assert!(crate::headless_smoke::run_worker_handshake(
        &bad_worker,
        Duration::from_secs(10),
        true,
        root.path()
    )
    .is_err());
}

#[test]
fn snapshot_exposes_engine_manager_state_with_snake_case_wire_names() {
    let root = tempfile::tempdir().unwrap();
    let paths = AppPaths::under(root.path());
    let state = AppState::from_paths(paths).unwrap();
    let snapshot = state.snapshot().unwrap();
    let json = serde_json::to_value(&snapshot).unwrap();
    let engines = json.get("engines").unwrap();
    for field in [
        "supported",
        "managed_by_store",
        "configured",
        "active_backend",
        "active_engine_id",
        "bundled_backend",
        "installed",
        "recommendation",
        "catalog",
        "download",
    ] {
        assert!(engines.get(field).is_some(), "missing engines.{field}");
    }
    assert!(engines["recommendation"].get("backend").is_some());
    assert_eq!(engines["download"]["stage"], "idle");
}

#[test]
fn fallback_marks_bundled_active_and_allows_removing_failed_compiled_engine() {
    let root = tempfile::tempdir().unwrap();
    let paths = AppPaths::under(root.path());
    let state = AppState::from_paths(paths.clone()).unwrap();
    let (mut config, ..) = fixture_engine_files("http://127.0.0.1:1");
    config.engine_id = "compiled".into();
    let worker = paths
        .next_root
        .join("engines/compiled/engine")
        .join(worker_executable_name());
    fs::create_dir_all(worker.parent().unwrap()).unwrap();
    fs::write(&worker, b"worker").unwrap();
    state
        .worker
        .use_bundled_fallback
        .store(true, Ordering::SeqCst);
    let snapshot = snapshot_for(&state, &config, EngineRecommendation::default());
    assert!(snapshot
        .installed
        .iter()
        .any(|engine| engine.id == "compiled" && !engine.active));
    assert!(snapshot
        .installed
        .iter()
        .any(|engine| engine.bundled && engine.active));
    remove_engine_in(&state, None, &config, "compiled").unwrap();
    assert!(!worker.exists());
}

#[test]
fn explicit_use_allows_previously_failed_engine() {
    let root = tempfile::tempdir().unwrap();
    let paths = AppPaths::under(root.path());
    let state = Arc::new(AppState::from_paths(paths.clone()).unwrap());
    let (config, ..) = fixture_engine_files("http://127.0.0.1:1");
    let id = "windows-x86_64-cuda-repaired";
    let exe = paths
        .next_root
        .join("engines")
        .join(id)
        .join("engine")
        .join(worker_executable_name_for_os("windows"));
    fs::create_dir_all(exe.parent().unwrap()).unwrap();
    fs::write(&exe, b"worker").unwrap();
    write_engine_meta(
        &paths.next_root,
        &EngineMeta {
            id: id.into(),
            backend: "cuda".into(),
            os: "windows".into(),
            arch: "x86_64".into(),
            protocol_version: PROTOCOL_VERSION,
            handshake_passed: true,
            verified_install: true,
            version: String::new(),
            files: updates::test_engine_files(&paths.next_root, id),
        },
    )
    .unwrap();
    crate::engine_files::test_signing::write_list_on(
        &paths.next_root,
        id,
        &updates::test_engine_files(&paths.next_root, id),
        "windows",
        "x86_64",
    );
    lock(&state.worker.failed_engines)
        .unwrap()
        .insert(id.into());
    use_engine_for(&state, None, &config, "cuda", "windows", "x86_64", |_| {
        Ok(())
    })
    .unwrap();
    assert!(!lock(&state.worker.failed_engines).unwrap().contains(id));
}

#[test]
fn interrupted_reimport_restores_active_engine_at_startup_and_retry() {
    let (config, _, manifest_bytes, part_name, part_bytes, engine, _) =
        host_fixture_engine_files("http://127.0.0.1:1");
    let root = tempfile::tempdir().unwrap();
    let paths = AppPaths::under(root.path());
    let state = Arc::new(AppState::from_paths(paths.clone()).unwrap());
    let import_dir = root.path().join("import");
    fs::create_dir_all(&import_dir).unwrap();
    let manifest = import_dir.join("payload.json");
    fs::write(&manifest, &manifest_bytes).unwrap();
    fs::write(
        import_dir.join("payload.json.sig"),
        &engine.manifest.signature,
    )
    .unwrap();
    fs::write(import_dir.join(&part_name), &part_bytes).unwrap();
    fs::write(
        import_dir.join(format!("{part_name}.sig")),
        &engine.parts[0].signature,
    )
    .unwrap();
    write_import_list(&manifest, host_test_engine_id(), host_test_os());
    let meta = import_engine_for(
        &state,
        None,
        &config,
        &manifest,
        "0.5.1-beta",
        host_test_os(),
        "x86_64",
        |_| Ok(()),
    )
    .unwrap();
    let engine_root = paths.next_root.join("engines").join(&meta.id);
    let engine_dir = engine_root.join("engine");
    fs::rename(
        &engine_dir,
        engine_root.join(".backup-123e4567-e89b-42d3-a456-426614174000"),
    )
    .unwrap();
    drop(state);
    let state = Arc::new(AppState::from_paths(paths.clone()).unwrap());
    let mut failed = std::collections::HashSet::new();
    assert_eq!(
        updates::verify_active_engine_at_start_for(&paths, &mut failed, host_test_os(), "x86_64"),
        None
    );
    assert_eq!(read_engine_meta(&paths.next_root, &meta.id), Some(meta));
    assert_eq!(
        fs::read(engine_dir.join(worker_executable_name())).unwrap(),
        b"worker"
    );
    fs::rename(
        &engine_dir,
        engine_root.join(".backup-123e4567-e89b-42d3-a456-426614174000"),
    )
    .unwrap();
    assert!(import_engine_for(
        &state,
        None,
        &config,
        &manifest,
        "0.5.1-beta",
        host_test_os(),
        "x86_64",
        |_| Err(AppError::Worker("handshake failed".into()))
    )
    .is_err());
    assert_eq!(
        fs::read(engine_dir.join(worker_executable_name())).unwrap(),
        b"worker"
    );
}

#[test]
fn snapshot_reports_worker_choice_when_active_id_is_excluded() {
    let root = tempfile::tempdir().unwrap();
    let paths = AppPaths::under(root.path());
    let state = Arc::new(AppState::from_paths(paths.clone()).unwrap());
    let (mut config, ..) = fixture_engine_files("http://127.0.0.1:1");
    config.engine_id.clear();
    config.backend = "cpu".into();
    let id = "failed-engine";
    let exe = paths
        .next_root
        .join("engines")
        .join(id)
        .join("engine")
        .join(worker_executable_name());
    fs::create_dir_all(exe.parent().unwrap()).unwrap();
    fs::write(&exe, b"worker").unwrap();
    write_engine_meta(
        &paths.next_root,
        &EngineMeta {
            id: id.into(),
            backend: "cuda".into(),
            os: std::env::consts::OS.into(),
            arch: std::env::consts::ARCH.into(),
            protocol_version: PROTOCOL_VERSION,
            handshake_passed: true,
            verified_install: true,
            version: String::new(),
            files: updates::test_engine_files(&paths.next_root, id),
        },
    )
    .unwrap();
    crate::engine_files::test_signing::write_list_on(
        &paths.next_root,
        id,
        &updates::test_engine_files(&paths.next_root, id),
        std::env::consts::OS,
        std::env::consts::ARCH,
    );
    fs::write(paths.next_root.join("active-engine.txt"), id).unwrap();
    let bundled = root.path().join("bundled-worker");
    fs::write(&bundled, b"bundled").unwrap();
    *lock(&state.bundled_engine_path).unwrap() = Some(bundled.clone());
    lock(&state.worker.failed_engines)
        .unwrap()
        .insert(id.into());
    let selected = updates::worker_engine_choice(
        &paths,
        Some(bundled.clone()),
        &lock(&state.worker.failed_engines).unwrap(),
    )
    .unwrap();
    assert!(selected.1.is_none());
    let snapshot = snapshot_for(&state, &config, EngineRecommendation::default());
    assert_eq!(snapshot.active_backend, "cpu");
    assert!(snapshot
        .installed
        .iter()
        .any(|engine| engine.bundled && engine.active));
    use_engine_for(
        &state,
        None,
        &config,
        "cuda",
        std::env::consts::OS,
        std::env::consts::ARCH,
        |_| Ok(()),
    )
    .unwrap();
    let selected = updates::worker_engine_choice(
        &paths,
        Some(bundled),
        &lock(&state.worker.failed_engines).unwrap(),
    )
    .unwrap();
    let expected_backend = if selected.1.is_some() { "cuda" } else { "cpu" };
    assert_eq!(
        snapshot_for(&state, &config, EngineRecommendation::default()).active_backend,
        expected_backend
    );
    *lock(&state.bundled_engine_path).unwrap() = None;
    let selected =
        updates::worker_engine_choice(&paths, None, &lock(&state.worker.failed_engines).unwrap())
            .unwrap();
    assert_eq!(selected.1.as_deref(), Some(id));
    assert_eq!(
        snapshot_for(&state, &config, EngineRecommendation::default()).active_engine_id,
        id
    );
}

#[test]
fn reimport_recovery_keeps_ambiguous_backups_and_removes_obsolete_ones() {
    let root = tempfile::tempdir().unwrap();
    let engine_root = root.path().join("engines/example");
    let engine = engine_root.join("engine");
    let first = engine_root.join(".backup-123e4567-e89b-42d3-a456-426614174000");
    let second = engine_root.join(".backup-123e4567-e89b-42d3-a456-426614174001");
    fs::create_dir_all(&engine).unwrap();
    fs::create_dir_all(&first).unwrap();
    recover_interrupted_reimport(root.path(), "example").unwrap();
    assert!(engine.is_dir());
    assert!(!first.exists());
    fs::remove_dir(&engine).unwrap();
    fs::create_dir_all(&first).unwrap();
    fs::create_dir_all(&second).unwrap();
    assert!(recover_interrupted_reimport(root.path(), "example").is_err());
    assert!(first.is_dir() && second.is_dir());
}

/// The signed file list an offline download keeps beside `manifest_path`, for engine
/// `id` on `os` unless the manifest names its platform and engine.
fn write_import_list(manifest_path: &Path, id: &str, os: &str) {
    let manifest = fs::read(manifest_path).unwrap();
    let parsed = engine_payload::parse_manifest(&manifest).unwrap();
    let directory = manifest_path.parent().unwrap();
    let parts: Vec<(String, Vec<u8>)> = parsed
        .parts
        .iter()
        .map(|part| {
            (
                part.filename.clone(),
                fs::read(directory.join(&part.filename)).unwrap(),
            )
        })
        .collect();
    let id = parsed.engine_id.as_deref().unwrap_or(id);
    let os = parsed.os.as_deref().unwrap_or(os);
    let arch = parsed.arch.as_deref().unwrap_or("x86_64");
    let (bytes, file) = crate::engine_files::test_signing::package_list_from(
        &manifest,
        &parts,
        id,
        (os, arch),
        "",
        "engine-files.json",
    );
    let list = imported_list_path(manifest_path);
    fs::write(&list, bytes).unwrap();
    fs::write(format!("{}.sig", list.display()), file.signature).unwrap();
}

fn schema2_fixture() -> serde_json::Value {
    #[cfg(windows)]
    {
        serde_json::from_str(include_str!(
            "../../tests/fixtures/engine-schema2-windows.json"
        ))
        .unwrap()
    }
    #[cfg(not(windows))]
    {
        serde_json::from_str(include_str!("../../tests/fixtures/engine-schema2.json")).unwrap()
    }
}

fn write_schema2_case(dir: &Path, fixture: &serde_json::Value, case: &str) -> PathBuf {
    let part = &fixture["part"];
    let part_name = part["name"].as_str().unwrap();
    let part_bytes = base64::engine::general_purpose::STANDARD
        .decode(part["data"].as_str().unwrap())
        .unwrap();
    let manifest_path = dir.join(format!("{case}.engine-payload.json"));
    let entry = &fixture["cases"][case];
    fs::write(
        &manifest_path,
        entry["manifest"].as_str().unwrap().as_bytes(),
    )
    .unwrap();
    fs::write(
        dir.join(format!("{case}.engine-payload.json.sig")),
        entry["manifest_signature"].as_str().unwrap(),
    )
    .unwrap();
    fs::write(dir.join(part_name), part_bytes).unwrap();
    fs::write(
        dir.join(format!("{part_name}.sig")),
        part["signature"].as_str().unwrap(),
    )
    .unwrap();
    write_import_list(&manifest_path, host_test_engine_id(), host_test_os());
    manifest_path
}

#[test]
fn import_schema2_checks_os_arch_protocol_and_refuses_older_versions() {
    let fixture = schema2_fixture();
    let (mut config, ..) = host_fixture_engine_files("http://127.0.0.1:1");
    config.public_key = fixture["public_key"].as_str().unwrap().to_owned();
    let root = tempfile::tempdir().unwrap();
    let paths = AppPaths::under(root.path());
    let state = Arc::new(AppState::from_paths(paths.clone()).unwrap());
    let import_dir = root.path().join("import");
    fs::create_dir_all(&import_dir).unwrap();
    let os = host_test_os();
    let (v2_case, older_case, newer_case, expected_id) = if cfg!(windows) {
        ("cuda_052", "cuda_051", "cuda_053", "windows-x86_64-cuda-v2")
    } else {
        ("rocm_052", "rocm_051", "rocm_053", "linux-x86_64-rocm-v2")
    };

    // Wrong OS, arch, and protocol are refused.
    for case in ["wrong_os", "wrong_arch", "wrong_protocol"] {
        let manifest = write_schema2_case(&import_dir, &fixture, case);
        assert!(
            import_engine_for(
                &state,
                None,
                &config,
                &manifest,
                "0.5.1-beta",
                os,
                "x86_64",
                |_| Ok(()),
            )
            .is_err(),
            "expected {case} to be refused"
        );
    }

    // Importing an engine older than the bundled CPU version is refused.
    let old_cpu = write_schema2_case(&import_dir, &fixture, "cpu_051");
    assert!(import_engine_for(
        &state,
        None,
        &config,
        &old_cpu,
        "0.5.2-beta",
        os,
        "x86_64",
        |_| Ok(()),
    )
    .is_err());

    // Valid schema 2 import succeeds, sets version/id/files, and rejects older 0.5.1-beta.
    let v2_manifest = write_schema2_case(&import_dir, &fixture, v2_case);
    let meta = import_engine_for(
        &state,
        None,
        &config,
        &v2_manifest,
        "0.5.2-beta",
        os,
        "x86_64",
        |_| Ok(()),
    )
    .unwrap();
    assert_eq!(meta.id, expected_id);
    assert_eq!(meta.version, "0.5.2-beta");
    assert!(!meta.files.is_empty());

    let older_gpu = write_schema2_case(&import_dir, &fixture, older_case);
    assert!(import_engine_for(
        &state,
        None,
        &config,
        &older_gpu,
        "0.5.2-beta",
        os,
        "x86_64",
        |_| Ok(()),
    )
    .is_err());

    // Same version (0.5.2-beta) and newer version (0.5.3-beta) are allowed.
    let meta_same = import_engine_for(
        &state,
        None,
        &config,
        &v2_manifest,
        "0.5.2-beta",
        os,
        "x86_64",
        |_| Ok(()),
    )
    .unwrap();
    assert_eq!(meta_same.version, "0.5.2-beta");
    let newer_gpu = write_schema2_case(&import_dir, &fixture, newer_case);
    let meta_newer = import_engine_for(
        &state,
        None,
        &config,
        &newer_gpu,
        "0.5.2-beta",
        os,
        "x86_64",
        |_| Ok(()),
    )
    .unwrap();
    assert_eq!(meta_newer.version, "0.5.3-beta");
}

#[test]
fn recorded_file_list_catches_size_change_at_start_and_hash_change_on_verify() {
    let (config, _, manifest_bytes, part_name, part_bytes, engine, _) =
        host_fixture_engine_files("http://127.0.0.1:1");
    let root = tempfile::tempdir().unwrap();
    let paths = AppPaths::under(root.path());
    let state = Arc::new(AppState::from_paths(paths.clone()).unwrap());
    let import_dir = root.path().join("import");
    fs::create_dir_all(&import_dir).unwrap();
    let manifest = import_dir.join("payload.json");
    fs::write(&manifest, &manifest_bytes).unwrap();
    fs::write(
        import_dir.join("payload.json.sig"),
        &engine.manifest.signature,
    )
    .unwrap();
    fs::write(import_dir.join(&part_name), &part_bytes).unwrap();
    fs::write(
        import_dir.join(format!("{part_name}.sig")),
        &engine.parts[0].signature,
    )
    .unwrap();
    write_import_list(&manifest, host_test_engine_id(), host_test_os());
    let os = host_test_os();
    let meta = import_engine_for(
        &state,
        None,
        &config,
        &manifest,
        "0.5.2-beta",
        os,
        "x86_64",
        |_| Ok(()),
    )
    .unwrap();
    assert!(meta
        .files
        .iter()
        .any(|f| f.path == worker_executable_name()));

    // Clean full verification passes.
    verify_engine_for(&state, None, &config, &meta.id, os, "x86_64").unwrap();

    // Same-size byte corruption passes quick size check, but fails full verify_engine_for,
    // marks the engine needs_reinstall, deactivates it, and falls back to bundled.
    let worker_file = paths
        .next_root
        .join("engines")
        .join(&meta.id)
        .join("engine")
        .join(worker_executable_name());
    let original = fs::read(&worker_file).unwrap();
    let mut tampered = original.clone();
    tampered[0] ^= 0xff;
    assert_eq!(tampered.len(), original.len());
    fs::write(&worker_file, &tampered).unwrap();
    assert!(verify_engine_for(&state, None, &config, &meta.id, os, "x86_64").is_err());
    assert!(!paths.next_root.join("active-engine.txt").exists());
    assert!(state.worker.use_bundled_fallback.load(Ordering::SeqCst));
    let listed = list_installed_engines_for(&paths, &config, None, os, "x86_64");
    assert!(listed
        .iter()
        .any(|item| item.id == meta.id && item.needs_reinstall && !item.active));
    assert!(listed.iter().any(|item| item.bundled && item.active));

    // Reimport restores valid files, then changing file size is caught at worker start quick check.
    state
        .worker
        .use_bundled_fallback
        .store(false, Ordering::SeqCst);
    import_engine_for(
        &state,
        None,
        &config,
        &manifest,
        "0.5.2-beta",
        os,
        "x86_64",
        |_| Ok(()),
    )
    .unwrap();
    fs::write(&worker_file, b"short").unwrap();
    let mut failed = lock(&state.worker.failed_engines).unwrap();
    let quick_failed =
        updates::verify_active_engine_at_start_for(&paths, &mut failed, os, "x86_64");
    drop(failed);
    assert_eq!(quick_failed.as_deref(), Some(meta.id.as_str()));
    assert!(!paths.next_root.join("active-engine.txt").exists());
    let listed_after_quick = list_installed_engines_for(&paths, &config, None, os, "x86_64");
    assert!(listed_after_quick
        .iter()
        .any(|item| item.id == meta.id && item.needs_reinstall && !item.active));
    let bundled = root.path().join("bundled-worker");
    fs::write(&bundled, b"bundled").unwrap();
    let choice = updates::worker_engine_choice(
        &paths,
        Some(bundled.clone()),
        &lock(&state.worker.failed_engines).unwrap(),
    );
    assert_eq!(choice, Some((bundled, None)));
}

#[test]
fn same_id_reinstall_keeps_backup_until_activation_and_holds_scheduler_lock() {
    let (config, _, manifest_bytes, part_name, part_bytes, _, contract) =
        host_fixture_engine_files("http://127.0.0.1:1");
    let root = tempfile::tempdir().unwrap();
    let paths = AppPaths::under(root.path());
    let state = Arc::new(AppState::from_paths(paths.clone()).unwrap());
    lock(&state.settings).unwrap().privacy_choice_made = true;
    let os = host_test_os();
    let backend = host_test_backend();
    let entries = parse_feed_engines_for(
        &feed_json_with_host_backend("0.3.7-beta", &contract),
        &config,
        "beta",
        "0.3.7-beta",
        os,
        "x86_64",
    )
    .unwrap();
    let id = entries[0].engine_id.clone();
    let cache = paths.next_root.join("updates/engine-cache").join(&id);
    fs::create_dir_all(&cache).unwrap();
    fs::write(cache.join("engine-payload.json"), &manifest_bytes).unwrap();
    fs::write(cache.join(&part_name), &part_bytes).unwrap();
    fs::write(
        cache.join("engine-files.json"),
        fixture_list_bytes(&manifest_bytes, &part_name, &part_bytes, &id, os),
    )
    .unwrap();
    *lock(&state.engines.catalog).unwrap() = entries.clone();

    // Install initial copy of `id`, then replace its worker bytes with a sentinel.
    tauri::async_runtime::block_on(install_engine_for(
        &state,
        None,
        &config,
        backend,
        "0.3.7-beta",
        os,
        "x86_64",
        |_| Ok(()),
    ))
    .unwrap();
    let engine_root = paths.next_root.join("engines").join(&id);
    let worker_file = engine_root.join("engine").join(worker_executable_name());
    fs::write(&worker_file, b"previous-copy").unwrap();
    let mut old_meta = read_engine_meta(&paths.next_root, &id).unwrap();
    old_meta.version = "0.3.6-beta".into();
    old_meta.files = updates::test_engine_files(&paths.next_root, &id);
    write_engine_meta(&paths.next_root, &old_meta).unwrap();

    // Repopulate cache and block activation by making meta.json a directory.
    // The backup must keep and restore the previous copy when activation fails.
    fs::create_dir_all(&cache).unwrap();
    fs::write(cache.join("engine-payload.json"), &manifest_bytes).unwrap();
    fs::write(cache.join(&part_name), &part_bytes).unwrap();
    fs::write(
        cache.join("engine-files.json"),
        fixture_list_bytes(&manifest_bytes, &part_name, &part_bytes, &id, os),
    )
    .unwrap();
    let meta_path = engine_root.join("meta.json");
    fs::remove_file(&meta_path).unwrap();
    fs::create_dir(&meta_path).unwrap();
    let failed = tauri::async_runtime::block_on(install_engine_for(
        &state,
        None,
        &config,
        backend,
        "0.3.7-beta",
        os,
        "x86_64",
        |_| Ok(()),
    ));
    assert!(failed.is_err());
    assert_eq!(fs::read(&worker_file).unwrap(), b"previous-copy");
    assert_eq!(
        fs::read_to_string(paths.next_root.join("active-engine.txt")).unwrap(),
        id
    );
    fs::remove_dir(&meta_path).unwrap();
    write_engine_meta(&paths.next_root, &old_meta).unwrap();

    // A job starting while the scheduler lock is held cannot race mid-swap; if a job
    // becomes active before swap starts, reinstall aborts and leaves the previous copy intact.
    fs::create_dir_all(&cache).unwrap();
    fs::write(cache.join("engine-payload.json"), &manifest_bytes).unwrap();
    fs::write(cache.join(&part_name), &part_bytes).unwrap();
    fs::write(
        cache.join("engine-files.json"),
        fixture_list_bytes(&manifest_bytes, &part_name, &part_bytes, &id, os),
    )
    .unwrap();
    let state_for_job = state.clone();
    let during_handshake_res = tauri::async_runtime::block_on(install_engine_for(
        &state,
        None,
        &config,
        backend,
        "0.3.7-beta",
        os,
        "x86_64",
        move |_| {
            let _scheduler = lock(&state_for_job.scheduler)?;
            lock(&state_for_job.runtime)?.active_job_id = "job-1".into();
            Ok(())
        },
    ));
    assert!(during_handshake_res.is_err());
    assert_eq!(fs::read(&worker_file).unwrap(), b"previous-copy");
    assert_eq!(
        read_engine_meta(&paths.next_root, &id).unwrap().version,
        "0.3.6-beta"
    );
}

const LEFTOVER: &str = "123e4567-e89b-42d3-a456-426614174000";

fn engine_worker(next_root: &Path, id: &str) -> PathBuf {
    next_root
        .join("engines")
        .join(id)
        .join("engine")
        .join(worker_executable_name())
}

fn stage_fixture(
    next_root: &Path,
    id: &str,
    content: &'static [u8],
) -> (updates::StagedEngine, EngineMeta) {
    let source = tempfile::tempdir().unwrap();
    let meta = write_replacement_fixture(source.path(), id, content);
    let files = meta.files.clone();
    let staged = updates::stage_engine_with(
        next_root,
        id,
        |destination| {
            fs::create_dir(destination)?;
            fs::write(destination.join(worker_executable_name()), content)?;
            let list = crate::engine_files::test_signing::list_of(id, &files);
            Ok((files, list))
        },
        |_| Ok(()),
    )
    .unwrap();
    (staged, meta)
}

fn retired_folders(next_root: &Path) -> Vec<PathBuf> {
    fs::read_dir(next_root.join("engines"))
        .unwrap()
        .flatten()
        .filter(|entry| entry.file_name().to_string_lossy().starts_with(".retired-"))
        .map(|entry| entry.path())
        .collect()
}

#[test]
fn same_size_swap_of_an_extensionless_executable_is_rejected_at_start() {
    let mut cases = vec![
        ("localsr-media", b"\x7fELF media 1".to_vec()),
        (
            "_internal/torch/bin/torch_shm_manager",
            b"\xcf\xfa\xed\xfe shm 1".to_vec(),
        ),
        ("_internal/helper", b"MZ helper 1".to_vec()),
        ("_internal/universal", b"\xca\xfe\xba\xbe fat 1".to_vec()),
    ];
    if cfg!(unix) {
        cases.push(("_internal/protoc", b"#!/bin/sh\necho 1\n".to_vec()));
    }
    for swapped in [None, Some(0), Some(1), Some(2), Some(3), Some(4)] {
        if swapped.is_some_and(|index| index >= cases.len()) {
            continue;
        }
        let root = tempfile::tempdir().unwrap();
        let paths = AppPaths::under(root.path());
        let id = "gpu";
        let engine = paths.next_root.join("engines").join(id).join("engine");
        fs::create_dir_all(&engine).unwrap();
        fs::write(engine.join(worker_executable_name()), b"worker").unwrap();
        for (relative, content) in &cases {
            let path = engine.join(relative);
            fs::create_dir_all(path.parent().unwrap()).unwrap();
            fs::write(&path, content).unwrap();
            #[cfg(unix)]
            if relative.ends_with("protoc") {
                use std::os::unix::fs::PermissionsExt;
                fs::set_permissions(&path, fs::Permissions::from_mode(0o755)).unwrap();
            }
        }
        write_engine_meta(
            &paths.next_root,
            &EngineMeta {
                id: id.into(),
                backend: "rocm".into(),
                os: std::env::consts::OS.into(),
                arch: std::env::consts::ARCH.into(),
                protocol_version: PROTOCOL_VERSION,
                handshake_passed: true,
                verified_install: true,
                version: "1".into(),
                files: updates::test_engine_files(&paths.next_root, id),
            },
        )
        .unwrap();
        crate::engine_files::test_signing::write_list_on(
            &paths.next_root,
            id,
            &updates::test_engine_files(&paths.next_root, id),
            std::env::consts::OS,
            std::env::consts::ARCH,
        );
        fs::write(paths.next_root.join("active-engine.txt"), id).unwrap();
        if let Some(index) = swapped {
            let (relative, content) = &cases[index];
            let mut changed = content.clone();
            *changed
                .iter_mut()
                .rev()
                .find(|byte| **byte == b'1')
                .unwrap() = b'2';
            // Writing keeps the executable bit of the existing file.
            fs::write(engine.join(relative), changed).unwrap();
        }
        let mut failed = std::collections::HashSet::new();
        let (choice, verification_failed) =
            updates::verified_worker_engine_choice(&paths, None, &mut failed);
        if let Some(index) = swapped {
            assert_eq!(choice, None, "{}", cases[index].0);
            assert!(verification_failed, "{}", cases[index].0);
        } else {
            assert_eq!(
                choice,
                Some((engine.join(worker_executable_name()), Some(id.into())))
            );
            assert!(!verification_failed);
        }
    }
}

#[test]
fn verification_waits_for_engine_file_changes_before_marking() {
    let root = tempfile::tempdir().unwrap();
    let paths = AppPaths::under(root.path());
    let state = Arc::new(AppState::from_paths(paths.clone()).unwrap());
    let (config, ..) = fixture_engine_files("http://127.0.0.1:1");
    let id = "gpu";
    write_replacement_fixture(&paths.next_root, id, b"good");
    let pointer = paths.next_root.join("active-engine.txt");
    fs::write(&pointer, id).unwrap();
    let worker = engine_worker(&paths.next_root, id);
    fs::write(&worker, b"bad!").unwrap();
    // A start check that restores the good copy holds `engine_files`.
    let engine_files = lock(&state.worker.engine_files).unwrap();
    let verifying = {
        let state = state.clone();
        std::thread::spawn(move || {
            verify_engine_for(
                &state,
                None,
                &config,
                id,
                std::env::consts::OS,
                std::env::consts::ARCH,
            )
        })
    };
    std::thread::sleep(Duration::from_millis(300));
    fs::write(&worker, b"good").unwrap();
    drop(engine_files);
    verifying.join().unwrap().unwrap();
    assert!(
        read_engine_meta(&paths.next_root, id)
            .unwrap()
            .verified_install
    );
    assert!(pointer.is_file());
    assert!(lock(&state.worker.failed_engines).unwrap().is_empty());
}

#[cfg(unix)]
#[test]
fn an_undeletable_legacy_backup_does_not_mark_a_verified_engine() {
    use std::os::unix::fs::PermissionsExt;
    let root = tempfile::tempdir().unwrap();
    let paths = AppPaths::under(root.path());
    let id = "gpu";
    write_replacement_fixture(&paths.next_root, id, b"good");
    let pointer = paths.next_root.join("active-engine.txt");
    fs::write(&pointer, id).unwrap();
    let leftover = paths
        .next_root
        .join("engines")
        .join(id)
        .join(format!(".backup-{LEFTOVER}"));
    let locked = leftover.join("locked");
    fs::create_dir_all(&locked).unwrap();
    fs::write(locked.join("file"), b"left by 0.5.x").unwrap();
    fs::set_permissions(&locked, fs::Permissions::from_mode(0o555)).unwrap();
    let mut failed = std::collections::HashSet::new();
    let (choice, verification_failed) =
        updates::verified_worker_engine_choice(&paths, None, &mut failed);
    let meta = read_engine_meta(&paths.next_root, id);
    fs::set_permissions(&locked, fs::Permissions::from_mode(0o755)).unwrap();
    assert_eq!(
        choice,
        Some((engine_worker(&paths.next_root, id), Some(id.into())))
    );
    assert!(!verification_failed);
    assert!(meta.unwrap().verified_install);
    assert!(pointer.is_file());
    assert!(leftover.is_dir());
    // The next start retries the cleanup.
    let (choice, _) = updates::verified_worker_engine_choice(&paths, None, &mut failed);
    assert!(choice.is_some());
    assert!(!leftover.exists());
}

#[test]
fn startup_removes_abandoned_import_staging_unless_an_install_runs() {
    let root = tempfile::tempdir().unwrap();
    let paths = AppPaths::under(root.path());
    let state = Arc::new(AppState::from_paths(paths.clone()).unwrap());
    let engines = paths.next_root.join("engines");
    let staging = engines.join(format!(".import-{LEFTOVER}"));
    fs::create_dir_all(staging.join("engine/_internal")).unwrap();
    fs::write(staging.join("engine/_internal/part"), b"partial").unwrap();
    let not_staging = engines.join(".import-notes");
    fs::create_dir_all(&not_staging).unwrap();
    #[cfg(unix)]
    let (linked, external) = {
        let external = root.path().join("external");
        fs::create_dir_all(&external).unwrap();
        fs::write(external.join("sentinel"), b"outside").unwrap();
        let linked = engines.join(".import-223e4567-e89b-42d3-a456-426614174000");
        std::os::unix::fs::symlink(&external, &linked).unwrap();
        (linked, external)
    };
    for flag in [&state.engines.busy, &state.updates.busy] {
        let _busy = updates::acquire(flag).unwrap();
        recover_engine_files_at_startup(&state);
        assert!(staging.is_dir());
    }
    recover_engine_files_at_startup(&state);
    assert!(!staging.exists());
    assert!(not_staging.is_dir());
    #[cfg(unix)]
    {
        assert!(fs::symlink_metadata(&linked)
            .unwrap()
            .file_type()
            .is_symlink());
        assert_eq!(fs::read(external.join("sentinel")).unwrap(), b"outside");
    }
}

#[test]
fn a_second_install_keeps_the_confirmed_copy_or_a_verified_backup_as_the_fallback() {
    for case in ["confirmed-target", "damaged-backup", "verified-backup"] {
        let root = tempfile::tempdir().unwrap();
        let paths = AppPaths::under(root.path());
        let id = "gpu";
        let engines = paths.next_root.join("engines");
        let target = engines.join(id);
        let backup = updates::engine_backup_path(&engines, id);
        write_replacement_fixture(&paths.next_root, id, b"cur");
        let previous = write_replacement_fixture(&paths.next_root, "prev", b"old");
        fs::rename(engines.join("prev"), &backup).unwrap();
        let previous = EngineMeta {
            id: id.into(),
            ..previous
        };
        fs::write(
            backup.join("meta.json"),
            serde_json::to_vec(&previous).unwrap(),
        )
        .unwrap();
        crate::engine_files::test_signing::list_of(id, &previous.files)
            .write_into(&backup)
            .unwrap();
        if case != "confirmed-target" {
            fs::write(
                target.join(".pending-start.json"),
                br#"{"token":"first","app_version":null}"#,
            )
            .unwrap();
        }
        if case == "damaged-backup" {
            fs::remove_file(backup.join("engine").join(worker_executable_name())).unwrap();
        }
        let (staged, new) = stage_fixture(&paths.next_root, id, b"new");
        staged.publish(Some(&new), None).unwrap();
        let expected: &[u8] = if case == "verified-backup" {
            b"old"
        } else {
            b"cur"
        };
        assert_eq!(
            fs::read(backup.join("engine").join(worker_executable_name())).unwrap(),
            expected,
            "{case}"
        );
        assert_eq!(
            fs::read(engine_worker(&paths.next_root, id)).unwrap(),
            b"new",
            "{case}"
        );
        assert!(retired_folders(&paths.next_root).is_empty(), "{case}");
    }
}

#[test]
fn reinstalling_the_running_engine_stops_the_worker_before_moving_its_folder() {
    let root = tempfile::tempdir().unwrap();
    let paths = AppPaths::under(root.path());
    let state = Arc::new(AppState::from_paths(paths.clone()).unwrap());
    let id = "gpu";
    write_replacement_fixture(&paths.next_root, id, b"old");
    let (staged, new) = stage_fixture(&paths.next_root, id, b"new");
    let worker = engine_worker(&paths.next_root, id);
    *lock(&state.worker.verified_run).unwrap() = Some(worker::VerifiedRun::for_test(
        worker.clone(),
        Some(id.into()),
        None,
    ));
    state.worker.pid.store(4242, Ordering::SeqCst);
    let observer = {
        let state = state.clone();
        let worker = worker.clone();
        std::thread::spawn(move || {
            let deadline = std::time::Instant::now() + Duration::from_secs(5);
            while !state.worker.shutting_down.load(Ordering::SeqCst) {
                if std::time::Instant::now() > deadline {
                    return None;
                }
                std::thread::sleep(Duration::from_millis(5));
            }
            // The worker still runs from the old folder when it is asked to stop.
            let seen = fs::read(&worker).ok();
            state.worker.pid.store(0, Ordering::SeqCst);
            seen
        })
    };
    commit_installed_engine(&state, None, staged, &new).unwrap();
    assert_eq!(observer.join().unwrap(), Some(b"old".to_vec()));
    assert_eq!(fs::read(&worker).unwrap(), b"new");
}

#[test]
fn confirming_a_start_leaves_backup_deletion_to_another_thread_and_the_next_start() {
    let root = tempfile::tempdir().unwrap();
    let paths = AppPaths::under(root.path());
    let state = Arc::new(AppState::from_paths(paths.clone()).unwrap());
    let id = "gpu";
    write_replacement_fixture(&paths.next_root, id, b"old");
    let (staged, new) = stage_fixture(&paths.next_root, id, b"new");
    staged.publish(Some(&new), None).unwrap();
    let token = updates::pending_engine_token(&paths.next_root, id).unwrap();
    let _ = updates::confirm_engine_start(&paths.next_root, id, &token).unwrap();
    assert!(!updates::engine_backup_path(&paths.next_root.join("engines"), id).exists());
    assert!(updates::pending_engine_token(&paths.next_root, id).is_none());
    let retired = retired_folders(&paths.next_root);
    assert_eq!(retired.len(), 1);
    // A crash in the middle of the deletion leaves part of the tree behind.
    fs::remove_file(retired[0].join("meta.json")).unwrap();
    recover_engine_files_at_startup(&state);
    assert!(!retired[0].exists());
    assert_eq!(
        fs::read(engine_worker(&paths.next_root, id)).unwrap(),
        b"new"
    );
}

fn published_replacement(
    next_root: &Path,
    id: &str,
) -> (updates::EngineSwap, EngineMeta, EngineMeta) {
    let old = write_replacement_fixture(next_root, id, b"old");
    let (staged, new) = stage_fixture(next_root, id, b"new");
    let swap = staged.publish(Some(&new), None).unwrap();
    (swap, old, new)
}

#[cfg(unix)]
#[test]
fn confirming_a_start_keeps_the_backup_until_the_new_copy_is_committed() {
    use std::os::unix::fs::PermissionsExt;
    let root = tempfile::tempdir().unwrap();
    let paths = AppPaths::under(root.path());
    let id = "gpu";
    published_replacement(&paths.next_root, id);
    let token = updates::pending_engine_token(&paths.next_root, id).unwrap();
    // The marker cannot be removed: the commit point is not reached.
    let target = paths.next_root.join("engines").join(id);
    fs::set_permissions(&target, fs::Permissions::from_mode(0o555)).unwrap();
    let result = updates::confirm_engine_start(&paths.next_root, id, &token);
    fs::set_permissions(&target, fs::Permissions::from_mode(0o755)).unwrap();
    assert!(result.is_err());
    assert!(updates::pending_engine_token(&paths.next_root, id).is_some());
    assert!(updates::engine_backup_path(&paths.next_root.join("engines"), id).is_dir());
}

#[test]
fn rollback_keeps_the_installed_copy_when_its_backup_is_gone() {
    let root = tempfile::tempdir().unwrap();
    let paths = AppPaths::under(root.path());
    let id = "gpu";
    let (swap, ..) = published_replacement(&paths.next_root, id);
    fs::remove_dir_all(updates::engine_backup_path(
        &paths.next_root.join("engines"),
        id,
    ))
    .unwrap();
    assert!(swap.rollback().is_err());
    assert_eq!(
        fs::read(engine_worker(&paths.next_root, id)).unwrap(),
        b"new"
    );
}

#[test]
fn an_install_whose_engine_does_not_start_restores_the_previous_selection() {
    let root = tempfile::tempdir().unwrap();
    let paths = AppPaths::under(root.path());
    let state = Arc::new(AppState::from_paths(paths.clone()).unwrap());
    write_replacement_fixture(&paths.next_root, "other", b"other");
    let pointer = paths.next_root.join("active-engine.txt");
    fs::write(&pointer, "other").unwrap();
    let id = "gpu";
    let (staged, new) = stage_fixture(&paths.next_root, id, b"new");
    let starts = std::sync::atomic::AtomicUsize::new(0);
    let bundled = root.path().join("bundled-worker");
    // The worker start falls back to the bundled engine and still reports success.
    let restart = || -> AppResult<()> {
        let selected = fs::read_to_string(&pointer).ok();
        let started = if starts.fetch_add(1, Ordering::SeqCst) == 0 {
            worker::VerifiedRun::for_test(bundled.clone(), None, None)
        } else {
            let id = selected.unwrap();
            worker::VerifiedRun::for_test(engine_worker(&paths.next_root, &id), Some(id), None)
        };
        *lock(&state.worker.verified_run)? = Some(started);
        Ok(())
    };
    assert!(commit_installed_engine_with(&state, staged, &new, Some(&restart)).is_err());
    assert_eq!(fs::read_to_string(&pointer).unwrap(), "other");
    assert_eq!(starts.load(Ordering::SeqCst), 2);
    assert!(!paths.next_root.join("engines").join(id).exists());
}

#[test]
fn backups_for_another_host_are_not_restored() {
    let root = tempfile::tempdir().unwrap();
    let paths = AppPaths::under(root.path());
    let id = "gpu";
    let (_, old, _) = published_replacement(&paths.next_root, id);
    let backup = updates::engine_backup_path(&paths.next_root.join("engines"), id);
    let foreign = EngineMeta {
        os: "plan9".into(),
        ..old
    };
    fs::write(
        backup.join("meta.json"),
        serde_json::to_vec(&foreign).unwrap(),
    )
    .unwrap();
    fs::write(engine_worker(&paths.next_root, id), b"bad").unwrap();
    assert!(!updates::restore_verified_engine_backup(&paths.next_root, id).unwrap());
    assert_eq!(
        fs::read(engine_worker(&paths.next_root, id)).unwrap(),
        b"bad"
    );
}

#[test]
fn failed_verification_of_an_unconfirmed_replacement_restores_the_verified_backup() {
    let root = tempfile::tempdir().unwrap();
    let paths = AppPaths::under(root.path());
    let state = Arc::new(AppState::from_paths(paths.clone()).unwrap());
    let (config, ..) = fixture_engine_files("http://127.0.0.1:1");
    let id = "gpu";
    let (_, old, _) = published_replacement(&paths.next_root, id);
    let pointer = paths.next_root.join("active-engine.txt");
    fs::write(&pointer, id).unwrap();
    fs::write(engine_worker(&paths.next_root, id), b"bad").unwrap();
    let os = std::env::consts::OS;
    let arch = std::env::consts::ARCH;
    assert!(verify_engine_for(&state, None, &config, id, os, arch).is_err());
    assert_eq!(
        fs::read(engine_worker(&paths.next_root, id)).unwrap(),
        b"old"
    );
    assert_eq!(read_engine_meta(&paths.next_root, id), Some(old));
    assert_eq!(fs::read_to_string(&pointer).unwrap(), id);
    assert!(!state.worker.use_bundled_fallback.load(Ordering::SeqCst));
}

#[test]
fn path_files_fat_binaries_and_scripts_are_hashed_at_start() {
    for (relative, content) in [
        (
            "_internal/site-packages/startup.pth",
            b"import os # 1".as_slice(),
        ),
        (
            "_internal/universal64",
            b"\xca\xfe\xba\xbf fat 1".as_slice(),
        ),
        ("_internal/launcher", b"#!/bin/sh\necho 1\n".as_slice()),
    ] {
        let root = tempfile::tempdir().unwrap();
        let paths = AppPaths::under(root.path());
        let id = "gpu";
        let engine = paths.next_root.join("engines").join(id).join("engine");
        fs::create_dir_all(engine.join("_internal/site-packages")).unwrap();
        fs::write(engine.join(worker_executable_name()), b"worker").unwrap();
        fs::write(engine.join(relative), content).unwrap();
        write_engine_meta(
            &paths.next_root,
            &EngineMeta {
                id: id.into(),
                backend: "rocm".into(),
                os: std::env::consts::OS.into(),
                arch: std::env::consts::ARCH.into(),
                protocol_version: PROTOCOL_VERSION,
                handshake_passed: true,
                verified_install: true,
                version: "1".into(),
                files: updates::test_engine_files(&paths.next_root, id),
            },
        )
        .unwrap();
        crate::engine_files::test_signing::write_list_on(
            &paths.next_root,
            id,
            &updates::test_engine_files(&paths.next_root, id),
            std::env::consts::OS,
            std::env::consts::ARCH,
        );
        fs::write(paths.next_root.join("active-engine.txt"), id).unwrap();
        let mut changed = content.to_vec();
        *changed
            .iter_mut()
            .rev()
            .find(|byte| **byte == b'1')
            .unwrap() = b'2';
        fs::write(engine.join(relative), changed).unwrap();
        let mut failed = std::collections::HashSet::new();
        let (choice, verification_failed) =
            updates::verified_worker_engine_choice(&paths, None, &mut failed);
        assert_eq!(choice, None, "{relative}");
        assert!(verification_failed, "{relative}");
    }
}

#[test]
fn a_worker_started_just_before_a_reinstall_is_stopped_before_the_swap() {
    let root = tempfile::tempdir().unwrap();
    let paths = AppPaths::under(root.path());
    let state = Arc::new(AppState::from_paths(paths.clone()).unwrap());
    let id = "gpu";
    write_replacement_fixture(&paths.next_root, id, b"old");
    let (staged, new) = stage_fixture(&paths.next_root, id, b"new");
    let worker = engine_worker(&paths.next_root, id);
    // The supervisor is between two starts of this engine: no process yet.
    *lock(&state.worker.verified_run).unwrap() = Some(worker::VerifiedRun::for_test(
        worker.clone(),
        Some(id.into()),
        None,
    ));
    let engine_files = lock(&state.worker.engine_files).unwrap();
    let committing = {
        let state = state.clone();
        std::thread::spawn(move || commit_installed_engine(&state, None, staged, &new))
    };
    std::thread::sleep(Duration::from_millis(200));
    // The supervisor starts it again under engine_files while the install waits.
    state.worker.pid.store(4242, Ordering::SeqCst);
    drop(engine_files);
    let deadline = std::time::Instant::now() + Duration::from_secs(5);
    let mut seen = None;
    while std::time::Instant::now() < deadline {
        if state.worker.shutting_down.load(Ordering::SeqCst) {
            seen = fs::read(&worker).ok();
            state.worker.pid.store(0, Ordering::SeqCst);
            break;
        }
        std::thread::sleep(Duration::from_millis(5));
    }
    state.worker.pid.store(0, Ordering::SeqCst);
    committing.join().unwrap().unwrap();
    assert_eq!(seen, Some(b"old".to_vec()));
}

#[test]
fn staging_leaves_recovery_to_callers_that_hold_engine_files() {
    let root = tempfile::tempdir().unwrap();
    let paths = AppPaths::under(root.path());
    let state = Arc::new(AppState::from_paths(paths.clone()).unwrap());
    let id = "gpu";
    published_replacement(&paths.next_root, id);
    // The new copy is damaged, so recovery would restore the backup.
    fs::write(engine_worker(&paths.next_root, id), b"short!").unwrap();
    let _engine_files = lock(&state.worker.engine_files).unwrap();
    let (staged, _) = stage_fixture(&paths.next_root, id, b"next");
    assert_eq!(
        fs::read(engine_worker(&paths.next_root, id)).unwrap(),
        b"short!"
    );
    assert!(updates::engine_backup_path(&paths.next_root.join("engines"), id).is_dir());
    drop(staged);
}

/// An engine as 0.5.2 to 0.6 leave it: files, meta.json, active-engine.txt, no list.
fn engine_from_an_earlier_version(next_root: &Path, id: &str, os: &str) -> PathBuf {
    let engine = next_root.join("engines").join(id).join("engine");
    fs::create_dir_all(engine.join("_internal")).unwrap();
    let worker_name = worker_executable_name_for_os(os);
    fs::write(engine.join(worker_name), b"worker").unwrap();
    fs::write(engine.join("_internal/library.so"), b"library").unwrap();
    write_engine_meta(
        next_root,
        &EngineMeta {
            id: id.into(),
            backend: "rocm".into(),
            os: os.into(),
            arch: "x86_64".into(),
            protocol_version: PROTOCOL_VERSION,
            handshake_passed: true,
            verified_install: true,
            version: "0.6.3-beta".into(),
            files: updates::test_engine_files(next_root, id),
        },
    )
    .unwrap();
    fs::write(next_root.join("active-engine.txt"), id).unwrap();
    engine.join(worker_name)
}

fn catalog_entry_with_list(id: &str, list: DownloadFile) -> VerifiedCatalogEntry {
    let unused = DownloadFile {
        name: "unused.engine-update.json".into(),
        url: "https://example.test/unused".into(),
        size: 1,
        sha256: "0".repeat(64),
        signature: String::new(),
    };
    VerifiedCatalogEntry {
        backend: "rocm".into(),
        engine_id: id.into(),
        version: "0.7.0-beta".into(),
        size: 1,
        manifest_url: unused.url.clone(),
        engine: EngineUpdate {
            id: id.into(),
            manifest: unused,
            parts: Vec::new(),
            files: Some(list),
            chunks: None,
            packs: Vec::new(),
        },
    }
}

fn served_list(
    bytes: Vec<u8>,
    signature: String,
) -> (DownloadFile, std::thread::JoinHandle<()>, String) {
    let digest = sha256_hex(&bytes);
    let size = bytes.len() as u64;
    let (base, _, server) = serve_with_ranges(vec![("engine-files.json".into(), bytes)], 1);
    let file = DownloadFile {
        name: "engine-files.json".into(),
        url: format!("{base}/engine-files.json"),
        size,
        sha256: digest,
        signature,
    };
    (file, server, base)
}

#[test]
fn an_engine_an_earlier_version_installed_takes_its_signed_list_from_the_feed() {
    use crate::engine_files::test_signing;
    let root = tempfile::tempdir().unwrap();
    let paths = AppPaths::under(root.path());
    let state = Arc::new(AppState::from_paths(paths.clone()).unwrap());
    let os = host_test_os();
    let id = "linux-x86_64-rocm-070";
    let worker = engine_from_an_earlier_version(&paths.next_root, id, os);
    // It waits for its list: not chosen, not marked.
    assert_eq!(
        updates::active_engine_for_host(&paths, false, "compiled", os, "x86_64"),
        None
    );
    assert_eq!(
        engines_without_file_list(&paths.next_root, "compiled", os, "x86_64"),
        vec![id.to_owned()]
    );
    let part = engine_payload::ManifestPart {
        filename: "engine.tar.gz.part-0001".into(),
        size: 1,
        sha256: "0".repeat(64),
    };
    let files = updates::test_engine_files(&paths.next_root, id);
    let (bytes, signature) = test_signing::signed_list(id, os, "x86_64", "ROCM", &[part], &files);
    let anchor = |file: DownloadFile, base: &str| {
        let config = UpdateConfig {
            public_key: test_signing::public_key(),
            feed: base.to_owned(),
            backend: "cpu".into(),
            engine_id: "compiled".into(),
            kind: "native".into(),
        };
        tauri::async_runtime::block_on(anchor_installed_engines(
            &state,
            None,
            &config,
            &[catalog_entry_with_list(id, file)],
            vec![id.to_owned()],
            os,
            "x86_64",
            |_| panic!("an engine with metadata needs no handshake"),
        ))
    };

    // A list signed by another key is not kept, and the engine waits for the right one.
    let (file, server, base) =
        served_list(bytes.clone(), test_signing::sign_with_another_key(&bytes));
    assert!(anchor(file, &base).is_empty());
    server.join().unwrap();
    assert!(updates::engine_lacks_file_list(&paths.next_root, id));
    assert_eq!(
        engines_without_file_list(&paths.next_root, "compiled", os, "x86_64"),
        vec![id.to_owned()]
    );

    // With the files it names, the engine keeps it and is started again.
    let (file, server, base) = served_list(bytes, signature);
    assert_eq!(anchor(file, &base), vec![id.to_owned()]);
    server.join().unwrap();
    assert!(!updates::engine_lacks_file_list(&paths.next_root, id));
    assert!(!paths
        .next_root
        .join("updates/engine-cache")
        .join(id)
        .exists());
    assert_eq!(
        updates::active_engine_for_host(&paths, false, "compiled", os, "x86_64"),
        Some(worker)
    );
    assert!(engines_without_file_list(&paths.next_root, "compiled", os, "x86_64").is_empty());
}

#[test]
fn an_engine_the_feed_cannot_vouch_for_is_marked_for_reinstallation_and_no_longer_named() {
    use crate::engine_files::test_signing;
    let root = tempfile::tempdir().unwrap();
    let paths = AppPaths::under(root.path());
    let state = Arc::new(AppState::from_paths(paths.clone()).unwrap());
    let os = host_test_os();
    let config = UpdateConfig {
        public_key: test_signing::public_key(),
        feed: "http://127.0.0.1:1/feed.json".into(),
        backend: "cpu".into(),
        engine_id: "compiled".into(),
        kind: "native".into(),
    };
    let waiting = || engines_without_file_list(&paths.next_root, "compiled", os, "x86_64");
    let verified = |id: &str| {
        read_engine_meta(&paths.next_root, id)
            .unwrap()
            .verified_install
    };
    let anchor = |entries: Vec<VerifiedCatalogEntry>, id: &str| {
        tauri::async_runtime::block_on(anchor_installed_engines(
            &state,
            None,
            &config,
            &entries,
            vec![id.to_owned()],
            os,
            "x86_64",
            |_| panic!("an engine with metadata needs no handshake"),
        ))
    };
    {
        let mut settings = lock(&state.settings).unwrap();
        settings.privacy_choice_made = true;
        settings.check_updates_at_launch = false;
    }
    let id = "linux-x86_64-rocm-063";
    let worker = engine_from_an_earlier_version(&paths.next_root, id, os);
    assert!(engine_waiting_notice(&state, &config, os, "x86_64").is_some());

    // The list cannot be fetched: the engine waits for it.
    let unreachable = DownloadFile {
        name: "engine-files.json".into(),
        url: "http://127.0.0.1:1/engine-files.json".into(),
        size: 1,
        sha256: "0".repeat(64),
        signature: String::new(),
    };
    state
        .worker
        .awaiting_file_list
        .store(true, Ordering::SeqCst);
    assert!(anchor(vec![catalog_entry_with_list(id, unreachable)], id).is_empty());
    assert!(verified(id));
    assert_eq!(waiting(), vec![id.to_owned()]);
    // The row says why, and the start tries again (and says why it still cannot).
    let listed = |id: &str| {
        let mut listed = list_installed_engines_for(&paths, &config, None, os, "x86_64");
        show_file_list_errors(&state, &mut listed);
        listed.into_iter().find(|engine| engine.id == id).unwrap()
    };
    let row = listed(id);
    assert!(row.awaiting_file_list, "{row:?}");
    assert!(
        row.file_list_error
            .as_deref()
            .is_some_and(|error| error.starts_with("Could not download its file list")),
        "{row:?}"
    );
    assert!(!state.worker.awaiting_file_list.load(Ordering::SeqCst));

    // The feed it was read from names no such engine.
    assert!(anchor(
        vec![catalog_entry_with_list("linux-x86_64-rocm-070", {
            DownloadFile {
                name: "engine-files.json".into(),
                url: "http://127.0.0.1:1/engine-files.json".into(),
                size: 1,
                sha256: "0".repeat(64),
                signature: String::new(),
            }
        })],
        id
    )
    .is_empty());
    assert!(!verified(id));
    assert!(waiting().is_empty());
    assert_eq!(engine_waiting_notice(&state, &config, os, "x86_64"), None);
    assert_eq!(
        updates::active_engine_for_host(&paths, false, "compiled", os, "x86_64"),
        None
    );
    // Marked for reinstallation: no longer waiting, and its error is gone with the wait.
    let row = listed(id);
    assert!(
        row.needs_reinstall && row.file_list_error.is_none(),
        "{row:?}"
    );

    // The release's list, while a file differs from it.
    let id = "linux-x86_64-rocm-070";
    let worker_070 = engine_from_an_earlier_version(&paths.next_root, id, os);
    let part = engine_payload::ManifestPart {
        filename: "engine.tar.gz.part-0001".into(),
        size: 1,
        sha256: "0".repeat(64),
    };
    let files = updates::test_engine_files(&paths.next_root, id);
    let (bytes, signature) = test_signing::signed_list(id, os, "x86_64", "ROCM", &[part], &files);
    fs::write(
        worker_070.parent().unwrap().join("_internal/library.so"),
        b"LIBRARY",
    )
    .unwrap();
    assert_eq!(waiting(), vec![id.to_owned()]);
    let (file, server, _) = served_list(bytes, signature);
    assert!(anchor(vec![catalog_entry_with_list(id, file)], id).is_empty());
    server.join().unwrap();
    assert!(!verified(id));
    assert!(updates::engine_lacks_file_list(&paths.next_root, id));
    assert!(waiting().is_empty());
    assert_eq!(engine_waiting_notice(&state, &config, os, "x86_64"), None);
    assert!(worker.is_file());
}

#[test]
fn an_engine_waiting_for_its_list_is_named_at_start_while_launch_checks_are_off() {
    let root = tempfile::tempdir().unwrap();
    let paths = AppPaths::under(root.path());
    let state = AppState::from_paths(paths.clone()).unwrap();
    let os = host_test_os();
    let config = UpdateConfig {
        public_key: crate::engine_files::test_signing::public_key(),
        feed: "https://example.test/feed.json".into(),
        backend: "cpu".into(),
        engine_id: "compiled".into(),
        kind: "native".into(),
    };
    let notice = || engine_waiting_notice(&state, &config, os, "x86_64");
    // Nothing waits.
    lock(&state.settings).unwrap().privacy_choice_made = true;
    assert_eq!(notice(), None);

    engine_from_an_earlier_version(&paths.next_root, "linux-x86_64-rocm-070", os);
    lock(&state.settings).unwrap().check_updates_at_launch = false;
    assert!(notice().is_some_and(|text| text.contains("Check for Updates")));
    // The start reads the feed for it itself.
    lock(&state.settings).unwrap().check_updates_at_launch = true;
    assert_eq!(notice(), None);
    // The first start asks about the feed before anything else.
    let mut settings = lock(&state.settings).unwrap();
    settings.check_updates_at_launch = false;
    settings.privacy_choice_made = false;
    drop(settings);
    assert_eq!(notice(), None);
}

#[test]
fn a_verify_request_leaves_an_engine_without_a_list_as_it_is() {
    let root = tempfile::tempdir().unwrap();
    let paths = AppPaths::under(root.path());
    let state = Arc::new(AppState::from_paths(paths.clone()).unwrap());
    let (config, ..) = fixture_engine_files("http://127.0.0.1:1");
    let id = "linux-x86_64-rocm-070";
    engine_from_an_earlier_version(&paths.next_root, id, "linux");
    let error = verify_engine_for(&state, None, &config, id, "linux", "x86_64").unwrap_err();
    assert!(error.to_string().contains("earlier version"), "{error}");
    let meta = read_engine_meta(&paths.next_root, id).unwrap();
    assert!(meta.verified_install);
    assert!(paths.next_root.join("active-engine.txt").exists());
}

#[test]
fn an_engine_in_a_moved_portable_folder_is_checked_again_against_its_signed_list() {
    let folder = tempfile::tempdir().unwrap();
    let paths = AppPaths::portable_under(folder.path());
    let id = "gpu";
    write_replacement_fixture(&paths.next_root, id, b"engine");
    // The folder on another computer, at another path; nothing of the check travels but
    // the signed list in the engine's folder.
    let elsewhere = tempfile::tempdir().unwrap();
    crate::portable_copy::copy_tree(folder.path(), elsewhere.path());
    let moved = AppPaths::portable_under(elsewhere.path());
    fs::write(moved.next_root.join("active-engine.txt"), id).unwrap();
    let meta = read_engine_meta(&moved.next_root, id).unwrap();
    assert!(updates::full_verify_engine_files(&moved.next_root, id, &meta).is_ok());
    // The start hashes its code against the list before it uses the engine.
    let start = |paths: &AppPaths| {
        updates::verified_worker_engine_choice(paths, None, &mut std::collections::HashSet::new())
            .0
            .and_then(|(_, installed)| installed)
    };
    assert_eq!(start(&moved), Some(id.to_owned()));
    // A changed engine file of the same size fails the list's digest there.
    let worker = moved
        .next_root
        .join("engines")
        .join(id)
        .join("engine")
        .join(worker_executable_name());
    // The start hashes code files unconditionally, catching same-tick writes without sleeping.
    fs::write(&worker, b"enginf").unwrap();
    assert!(updates::full_verify_engine_files(&moved.next_root, id, &meta).is_err());
    assert_eq!(start(&moved), None);
}

/// The engine a start picks among the installed ones, before the bundled one.
fn installed_engine_at_start(paths: &AppPaths) -> Option<String> {
    updates::verified_worker_engine_choice(paths, None, &mut std::collections::HashSet::new())
        .0
        .and_then(|(_, installed)| installed)
}

#[test]
fn a_portable_folder_moved_from_another_version_offers_its_graphics_engine_again() {
    let folder = tempfile::tempdir().unwrap();
    let paths = AppPaths::portable_under(folder.path());
    fs::create_dir_all(&paths.next_root).unwrap();
    let id = "linux-x86_64-rocm-old";
    let old = write_replacement_fixture(&paths.next_root, id, b"engine");
    assert_eq!(old.backend, "rocm");
    fs::write(paths.next_root.join("active-engine.txt"), id).unwrap();
    // The data folder of an earlier version, moved into this version's zip.
    fs::write(paths.next_root.join("data-version.json"), "0.6.9-beta").unwrap();
    let state = Arc::new(AppState::from_paths(paths.clone()).unwrap());
    let offer = |state: &AppState| state.snapshot().unwrap().engines.offer_after_move;
    assert_eq!(offer(&state).as_deref(), Some("rocm"));
    // Meanwhile the engine it has keeps working where this version can run it.
    assert_eq!(installed_engine_at_start(&paths).as_deref(), Some(id));
    // A later start of the same version keeps offering it.
    drop(state);
    let state = Arc::new(AppState::from_paths(paths.clone()).unwrap());
    assert_eq!(offer(&state).as_deref(), Some("rocm"));
    // Installing another kind of engine leaves the offer; this version's engine of its kind
    // ends it.
    end_engine_after_move(&paths.next_root, Some("directml"));
    assert_eq!(offer(&state).as_deref(), Some("rocm"));
    let new_id = "linux-x86_64-rocm-new";
    let source = tempfile::tempdir().unwrap();
    let new_meta = write_replacement_fixture(source.path(), new_id, b"new");
    let staged = updates::stage_engine_with(
        &paths.next_root,
        new_id,
        |destination| {
            fs::create_dir(destination)?;
            fs::write(destination.join(worker_executable_name()), b"new")?;
            Ok((
                new_meta.files.clone(),
                crate::engine_files::test_signing::list_of(new_id, &new_meta.files.clone()),
            ))
        },
        |_| Ok(()),
    )
    .unwrap();
    commit_installed_engine(&state, None, staged, &new_meta).unwrap();
    assert_eq!(offer(&state), None);
    assert!(!paths.next_root.join("engine-after-move.txt").exists());

    // Not now ends the offer too.
    note_engine_after_move(&paths, &UpdateConfig::load());
    assert_eq!(offer(&state).as_deref(), Some("rocm"));
    end_engine_after_move(&paths.next_root, None);
    assert_eq!(offer(&state), None);
}

#[test]
fn only_a_moved_portable_folder_with_another_graphics_engine_gets_the_offer() {
    let setup = |portable: bool, recorded: Option<&str>| {
        let folder = tempfile::tempdir().unwrap();
        let paths = if portable {
            AppPaths::portable_under(folder.path())
        } else {
            AppPaths::under(folder.path())
        };
        fs::create_dir_all(&paths.next_root).unwrap();
        write_replacement_fixture(&paths.next_root, "linux-x86_64-rocm-old", b"engine");
        fs::write(
            paths.next_root.join("active-engine.txt"),
            "linux-x86_64-rocm-old",
        )
        .unwrap();
        if let Some(version) = recorded {
            fs::write(paths.next_root.join("data-version.json"), version).unwrap();
        }
        (folder, paths)
    };
    let offered = |paths: &AppPaths| {
        AppState::from_paths(paths.clone())
            .unwrap()
            .snapshot()
            .unwrap()
            .engines
            .offer_after_move
    };
    let this_version = crate::distribution::profile_version();
    // The same version again, a first start, and an installed copy after an update (which
    // brought its engine with it): no offer.
    for (portable, recorded) in [
        (true, Some(this_version.as_str())),
        (true, None),
        (false, Some("0.6.9-beta")),
    ] {
        let (_folder, paths) = setup(portable, recorded);
        assert_eq!(offered(&paths), None, "{portable} {recorded:?}");
    }
    // The processor's engine, or none chosen, needs no offer.
    let (_folder, paths) = setup(true, Some("0.6.9-beta"));
    let mut meta = read_engine_meta(&paths.next_root, "linux-x86_64-rocm-old").unwrap();
    meta.backend = "cpu".into();
    write_engine_meta(&paths.next_root, &meta).unwrap();
    assert_eq!(offered(&paths), None);
    let (_folder, paths) = setup(true, Some("0.6.9-beta"));
    fs::remove_file(paths.next_root.join("active-engine.txt")).unwrap();
    assert_eq!(offered(&paths), None);
    // The engine this build was made for is the matching one; a note from an earlier move
    // goes.
    let (_folder, paths) = setup(true, Some("0.6.9-beta"));
    note_engine_after_move(&paths, &UpdateConfig::load());
    assert_eq!(engine_after_move(&paths.next_root).as_deref(), Some("rocm"));
    let built_for = UpdateConfig {
        engine_id: "linux-x86_64-rocm-old".into(),
        ..UpdateConfig::load()
    };
    note_engine_after_move(&paths, &built_for);
    assert_eq!(engine_after_move(&paths.next_root), None);
}

#[test]
fn an_engine_waiting_for_its_list_is_listed_as_waiting_not_as_needing_a_reinstall() {
    let root = tempfile::tempdir().unwrap();
    let paths = AppPaths::under(root.path());
    let os = host_test_os();
    let config = UpdateConfig {
        public_key: crate::engine_files::test_signing::public_key(),
        feed: "https://example.test/feed.json".into(),
        backend: "cpu".into(),
        engine_id: "compiled".into(),
        kind: "native".into(),
    };
    let id = "linux-x86_64-rocm-070";
    engine_from_an_earlier_version(&paths.next_root, id, os);
    let listed = |paths: &AppPaths| {
        list_installed_engines_for(paths, &config, None, os, "x86_64")
            .into_iter()
            .find(|engine| engine.id == id)
            .unwrap()
    };
    let engine = listed(&paths);
    assert!(!engine.needs_reinstall, "{engine:?}");
    assert!(engine.awaiting_file_list && !engine.usable() && !engine.active);
    // The bundled engine is still listed: it is the one that runs meanwhile.
    let bundled = list_installed_engines_for(
        &paths,
        &config,
        Some(Path::new("/app/engine/worker")),
        os,
        "x86_64",
    );
    assert!(bundled.iter().any(|engine| engine.bundled && engine.active));

    // Once its files fail their list, or the feed names no such engine, it needs a reinstall.
    updates::mark_engine_without_list_for_reinstall(&paths.next_root, id, "rocm", os, "x86_64");
    let engine = listed(&paths);
    assert!(
        engine.needs_reinstall && !engine.awaiting_file_list,
        "{engine:?}"
    );

    // An engine without metadata waits only when it is the one this host was built for.
    let other = tempfile::tempdir().unwrap();
    let paths = AppPaths::under(other.path());
    let executable = paths
        .next_root
        .join("engines/linux-x86_64-rocm-070/engine")
        .join(worker_executable_name());
    fs::create_dir_all(executable.parent().unwrap()).unwrap();
    fs::write(&executable, b"worker").unwrap();
    assert!(listed(&paths).needs_reinstall);
    let compiled = UpdateConfig {
        engine_id: id.into(),
        ..config.clone()
    };
    let engine = list_installed_engines_for(&paths, &compiled, None, os, "x86_64")
        .into_iter()
        .find(|engine| engine.id == id)
        .unwrap();
    assert!(
        engine.awaiting_file_list && !engine.needs_reinstall,
        "{engine:?}"
    );
}

#[test]
fn the_waiting_notice_names_the_offline_import() {
    let root = tempfile::tempdir().unwrap();
    let paths = AppPaths::under(root.path());
    let state = AppState::from_paths(paths.clone()).unwrap();
    let os = host_test_os();
    let config = UpdateConfig {
        public_key: crate::engine_files::test_signing::public_key(),
        feed: "https://example.test/feed.json".into(),
        backend: "cpu".into(),
        engine_id: "compiled".into(),
        kind: "native".into(),
    };
    {
        let mut settings = lock(&state.settings).unwrap();
        settings.privacy_choice_made = true;
        settings.check_updates_at_launch = false;
    }
    engine_from_an_earlier_version(&paths.next_root, "linux-x86_64-rocm-070", os);
    let notice = engine_waiting_notice(&state, &config, os, "x86_64").unwrap();
    assert!(notice.contains("Check for Updates…"), "{notice}");
    assert!(
        notice.contains(
            "Offline, import this version's engine package with its .engine-files.json under \
             Settings › Performance › Engine."
        ),
        "{notice}"
    );
}

#[test]
fn a_waiting_engine_that_is_not_selected_can_be_removed_and_the_selected_one_cannot() {
    let root = tempfile::tempdir().unwrap();
    let paths = AppPaths::under(root.path());
    let state = AppState::from_paths(paths.clone()).unwrap();
    let os = host_test_os();
    let config = UpdateConfig {
        public_key: crate::engine_files::test_signing::public_key(),
        feed: "https://example.test/feed.json".into(),
        backend: "cpu".into(),
        engine_id: "compiled".into(),
        kind: "native".into(),
    };
    // Two engines an earlier version installed; the second is the one now selected.
    engine_from_an_earlier_version(&paths.next_root, "linux-x86_64-rocm-064", os);
    engine_from_an_earlier_version(&paths.next_root, "linux-x86_64-rocm-070", os);
    let listed = list_installed_engines_for(&paths, &config, None, os, "x86_64");
    let entry = |id: &str| {
        listed
            .iter()
            .find(|engine| engine.id == id)
            .unwrap()
            .clone()
    };
    assert!(entry("linux-x86_64-rocm-064").awaiting_file_list);
    assert!(!entry("linux-x86_64-rocm-064").selected);
    assert!(entry("linux-x86_64-rocm-070").selected);

    remove_engine_in(&state, None, &config, "linux-x86_64-rocm-064").unwrap();
    assert!(!paths
        .next_root
        .join("engines/linux-x86_64-rocm-064")
        .exists());
    let error = remove_engine_in(&state, None, &config, "linux-x86_64-rocm-070")
        .unwrap_err()
        .to_string();
    assert!(error.contains("currently active engine"), "{error}");
    assert!(paths
        .next_root
        .join("engines/linux-x86_64-rocm-070")
        .exists());
}

#[test]
fn older_nvidia_snapshot_omits_cuda_offers_and_marks_no_compatible_engine() {
    let root = tempfile::tempdir().unwrap();
    let paths = AppPaths::under(root.path());
    let state = AppState::from_paths(paths.clone()).unwrap();
    let (mut config, _, _, _, _, engine, contract) = fixture_engine_files("http://127.0.0.1:1");
    config.backend = "cuda".into();
    config.engine_id = "windows-x86_64-cuda-070".into();
    fs::write(paths.next_root.join(ENGINE_AFTER_MOVE), "cuda").unwrap();

    state
        .engines
        .catalog
        .lock()
        .unwrap()
        .push(VerifiedCatalogEntry {
            backend: "cuda".into(),
            engine_id: config.engine_id.clone(),
            size: contract.size,
            version: "0.7.0-beta".into(),
            manifest_url: engine.manifest.url.clone(),
            engine,
        });

    let recommendation = EngineRecommendation {
        backend: "directml".into(),
        cuda_unavailable_reason: Some("This card needs DirectML.".into()),
        ..EngineRecommendation::default()
    };
    let snapshot = snapshot_for(&state, &config, recommendation.clone());
    assert_eq!(snapshot.offer_after_move, None);
    assert!(snapshot.catalog.is_empty());
    assert_eq!(snapshot.recommendation, recommendation);
    assert!(snapshot.active_backend.is_empty());
    assert!(snapshot.active_engine_id.is_empty());
    assert!(snapshot.installed.iter().all(|engine| !engine.active));
}

fn build_test_mlx_component_archive(
    entries: &[(&str, &[u8])],
) -> (
    Vec<u8>,
    Vec<crate::engine_payload::InstalledEngineFile>,
    u64,
) {
    let mut encoder = flate2::write::GzEncoder::new(Vec::new(), flate2::Compression::fast());
    let mut files = Vec::new();
    let mut unpacked_bytes = 0u64;
    {
        let mut tar = tar::Builder::new(&mut encoder);
        for (path, data) in entries {
            let mut header = tar::Header::new_gnu();
            header.set_entry_type(tar::EntryType::Regular);
            header.set_size(data.len() as u64);
            header.set_mode(0o644);
            header.set_cksum();
            tar.append_data(&mut header, path, *data).unwrap();
            unpacked_bytes += data.len() as u64;
            files.push(crate::engine_payload::InstalledEngineFile {
                path: (*path).to_owned(),
                size: data.len() as u64,
                sha256: sha256_hex(data),
            });
        }
        tar.finish().unwrap();
    }
    files.sort_by(|a, b| a.path.cmp(&b.path));
    (encoder.finish().unwrap(), files, unpacked_bytes)
}

#[test]
fn mlx_component_manifest_verification_checks_signature_platform_and_required_files() {
    let public_key = crate::engine_files::test_signing::public_key();
    let (archive, files, unpacked_bytes) = build_test_mlx_component_archive(&[
        ("mlx/core.cpython-311-darwin.so", b"core-so"),
        ("mlx/lib/libmlx.dylib", b"libmlx-dylib"),
        ("mlx/lib/mlx.metallib", b"MTLB-metallib"),
    ]);
    let manifest_json =
        |component_id: &str,
         os: &str,
         arch: &str,
         listed: &[crate::engine_payload::InstalledEngineFile]| {
            serde_json::to_vec(&serde_json::json!({
                "schema_version": 1,
                "component": "mlx",
                "format": "tar.gz",
                "version": "0.8.0-rc2",
                "mlx_version": "0.32.4",
                "python_abi": "cp311",
                "os": os,
                "arch": arch,
                "protocol_version": PROTOCOL_VERSION,
                "component_id": component_id,
                "archive": {
                    "filename": "LocalSR-v0.8.0-rc2-macOS-arm64-mlx.tar.gz",
                    "size": archive.len() as u64,
                    "sha256": sha256_hex(&archive),
                },
                "file_count": listed.len() as u64,
                "unpacked_bytes": listed.iter().map(|f| f.size).sum::<u64>(),
                "files": listed,
            }))
            .unwrap()
        };

    let valid_bytes = manifest_json("mlx-0324-cp311-macos-aarch64", "macos", "aarch64", &files);
    let valid_sig = crate::engine_files::test_signing::sign(&valid_bytes);
    let verified =
        verify_mlx_component_manifest(&valid_bytes, &valid_sig, &public_key, "macos", "aarch64")
            .unwrap();
    assert_eq!(
        verified.manifest.component_id,
        "mlx-0324-cp311-macos-aarch64"
    );
    assert_eq!(verified.manifest.unpacked_bytes, unpacked_bytes);

    // Wrong key signature is refused.
    let bad_sig = crate::engine_files::test_signing::sign_with_another_key(&valid_bytes);
    assert!(
        verify_mlx_component_manifest(&valid_bytes, &bad_sig, &public_key, "macos", "aarch64",)
            .is_err()
    );

    // Wrong OS/arch is refused.
    assert!(verify_mlx_component_manifest(
        &valid_bytes,
        &valid_sig,
        &public_key,
        "linux",
        "x86_64",
    )
    .is_err());

    // Path traversal component_id is refused.
    let traversal = manifest_json("../escape", "macos", "aarch64", &files);
    let traversal_sig = crate::engine_files::test_signing::sign(&traversal);
    assert!(verify_mlx_component_manifest(
        &traversal,
        &traversal_sig,
        &public_key,
        "macos",
        "aarch64",
    )
    .is_err());

    // Missing required mlx.metallib is refused.
    let without_metallib: Vec<_> = files
        .iter()
        .filter(|file| !file.path.ends_with("mlx.metallib"))
        .cloned()
        .collect();
    let missing = manifest_json(
        "mlx-missing-metallib",
        "macos",
        "aarch64",
        &without_metallib,
    );
    let missing_sig = crate::engine_files::test_signing::sign(&missing);
    assert!(
        verify_mlx_component_manifest(&missing, &missing_sig, &public_key, "macos", "aarch64",)
            .is_err()
    );
}

#[test]
fn mlx_component_install_isolates_path_and_reuses_offline() {
    let root = tempfile::tempdir().unwrap();
    let paths = AppPaths::under(root.path());
    let state = Arc::new(AppState::from_paths(paths.clone()).unwrap());
    {
        let mut settings = lock(&state.settings).unwrap();
        settings.privacy_choice_made = true;
    }
    let public_key = crate::engine_files::test_signing::public_key();
    let component_id = "mlx-0324-cp311-macos-aarch64-test";
    let (archive_bytes, files, unpacked_bytes) = build_test_mlx_component_archive(&[
        ("mlx/core.cpython-311-darwin.so", b"core-so-payload"),
        ("mlx/lib/libmlx.dylib", b"libmlx-dylib-payload"),
        ("mlx/lib/mlx.metallib", b"MTLB-metallib-payload"),
        ("mlx/utils.py", b"VALUE = 1\n"),
    ]);
    let archive_name = "LocalSR-v0.8.0-rc2-macOS-arm64-mlx.tar.gz";
    let manifest_name = "LocalSR-v0.8.0-rc2-macOS-arm64-mlx.mlx-component.json";
    let manifest_bytes = serde_json::to_vec(&serde_json::json!({
        "schema_version": 1,
        "component": "mlx",
        "format": "tar.gz",
        "version": "0.8.0-rc2",
        "mlx_version": "0.32.4",
        "python_abi": "cp311",
        "os": "macos",
        "arch": "aarch64",
        "protocol_version": PROTOCOL_VERSION,
        "component_id": component_id,
        "archive": {
            "filename": archive_name,
            "size": archive_bytes.len() as u64,
            "sha256": sha256_hex(&archive_bytes),
        },
        "file_count": files.len() as u64,
        "unpacked_bytes": unpacked_bytes,
        "files": files,
    }))
    .unwrap();
    let manifest_sig = crate::engine_files::test_signing::sign(&manifest_bytes);
    let archive_sig = crate::engine_files::test_signing::sign(&archive_bytes);

    let source_dir = tempfile::tempdir().unwrap();
    fs::write(source_dir.path().join(manifest_name), &manifest_bytes).unwrap();
    fs::write(
        source_dir.path().join(format!("{manifest_name}.sig")),
        &manifest_sig,
    )
    .unwrap();
    fs::write(source_dir.path().join(archive_name), &archive_bytes).unwrap();
    fs::write(
        source_dir.path().join(format!("{archive_name}.sig")),
        &archive_sig,
    )
    .unwrap();

    let config = UpdateConfig {
        public_key: public_key.clone(),
        feed: "http://127.0.0.1:1/unreachable-offline.json".into(),
        backend: "mps".into(),
        engine_id: "macos-arm64-mps-test".into(),
        kind: "native".into(),
    };

    // Install from verified local manifest + archive (isolated from engines/ and models/).
    let installed_runtime = install_mlx_component_from_dir_for(
        &state,
        None,
        &config,
        &source_dir.path().join(manifest_name),
        "macos",
        "aarch64",
    )
    .unwrap();

    let expected_runtime = paths
        .next_root
        .join("components")
        .join("mlx")
        .join(component_id)
        .join("runtime");
    assert_eq!(installed_runtime, expected_runtime);
    assert!(expected_runtime.join("mlx/lib/libmlx.dylib").is_file());
    assert!(expected_runtime.join("mlx/lib/mlx.metallib").is_file());
    // Install path isolation: engines/ and models/ remain untouched.
    assert!(!paths.next_root.join("engines").join(component_id).exists());
    assert!(!paths.model_root.join(component_id).exists());
    let listed_engines = list_installed_engines_for(&paths, &config, None, "macos", "aarch64");
    assert!(listed_engines.iter().all(|item| item.id != component_id));

    // Offline reuse: with an unreachable feed URL, resolving and ensuring MLX succeeds
    // completely offline without any network call.
    let reused =
        resolve_installed_mlx_runtime_dir_for(&paths.next_root, &public_key, "macos", "aarch64");
    assert_eq!(reused.as_deref(), Some(expected_runtime.as_path()));
    let ensured = tauri::async_runtime::block_on(ensure_mlx_component_for(
        &state,
        None,
        &config,
        "0.8.0-rc2",
        "macos",
        "aarch64",
    ))
    .unwrap();
    assert_eq!(ensured, expected_runtime);

    // Tampering with an installed file (even same-size corruption) invalidates offline reuse.
    fs::write(
        expected_runtime.join("mlx/lib/libmlx.dylib"),
        b"Xibmlx-dylib-payload",
    )
    .unwrap();
    assert_eq!(
        resolve_installed_mlx_runtime_dir_for(&paths.next_root, &public_key, "macos", "aarch64"),
        None
    );

    // Removal cleans up components/mlx cleanly without touching engines/ or models/.
    remove_mlx_component_in(&state, None).unwrap();
    assert!(!paths.next_root.join("components/mlx").exists());
}

#[test]
fn mlx_component_online_download_verifies_and_isolates_from_engines() {
    let root = tempfile::tempdir().unwrap();
    let paths = AppPaths::under(root.path());
    let state = Arc::new(AppState::from_paths(paths.clone()).unwrap());
    {
        let mut settings = lock(&state.settings).unwrap();
        settings.privacy_choice_made = true;
    }
    let public_key = crate::engine_files::test_signing::public_key();
    let component_id = "mlx-0324-cp311-macos-aarch64-http";
    let (archive_bytes, files, unpacked_bytes) = build_test_mlx_component_archive(&[
        ("mlx/core.cpython-311-darwin.so", b"http-core-so"),
        ("mlx/lib/libmlx.dylib", b"http-libmlx-dylib"),
        ("mlx/lib/mlx.metallib", b"MTLB-http-metallib"),
    ]);
    let archive_name = "LocalSR-v0.8.0-rc2-macOS-arm64-mlx.tar.gz";
    let manifest_name = "LocalSR-v0.8.0-rc2-macOS-arm64-mlx.mlx-component.json";
    let manifest_bytes = serde_json::to_vec(&serde_json::json!({
        "schema_version": 1,
        "component": "mlx",
        "format": "tar.gz",
        "version": "0.8.0-rc2",
        "mlx_version": "0.32.4",
        "python_abi": "cp311",
        "os": "macos",
        "arch": "aarch64",
        "protocol_version": PROTOCOL_VERSION,
        "component_id": component_id,
        "archive": {
            "filename": archive_name,
            "size": archive_bytes.len() as u64,
            "sha256": sha256_hex(&archive_bytes),
        },
        "file_count": files.len() as u64,
        "unpacked_bytes": unpacked_bytes,
        "files": files,
    }))
    .unwrap();
    let manifest_sig = crate::engine_files::test_signing::sign(&manifest_bytes);
    let archive_sig = crate::engine_files::test_signing::sign(&archive_bytes);

    let (base, _seen_ranges, server) = serve_with_ranges(
        vec![
            (manifest_name.to_owned(), manifest_bytes.clone()),
            (archive_name.to_owned(), archive_bytes.clone()),
        ],
        2,
    );

    let config = UpdateConfig {
        public_key: public_key.clone(),
        feed: format!("{base}/beta.json"),
        backend: "mps".into(),
        engine_id: "macos-arm64-mps-test".into(),
        kind: "native".into(),
    };
    *lock(&state.engines.mlx_catalog).unwrap() = Some(VerifiedMlxCatalogEntry {
        component_id: component_id.into(),
        version: "0.8.0-rc2".into(),
        size: (manifest_bytes.len() + archive_bytes.len()) as u64,
        component: MlxComponentUpdate {
            id: component_id.into(),
            manifest: DownloadFile {
                name: manifest_name.into(),
                url: format!("{base}/{manifest_name}"),
                size: manifest_bytes.len() as u64,
                sha256: sha256_hex(&manifest_bytes),
                signature: manifest_sig,
            },
            archive: DownloadFile {
                name: archive_name.into(),
                url: format!("{base}/{archive_name}"),
                size: archive_bytes.len() as u64,
                sha256: sha256_hex(&archive_bytes),
                signature: archive_sig,
            },
        },
    });

    let runtime_dir = tauri::async_runtime::block_on(install_mlx_component_for(
        &state,
        None,
        &config,
        "0.8.0-rc2",
        "macos",
        "aarch64",
    ))
    .unwrap();
    server.join().unwrap();

    assert_eq!(
        runtime_dir,
        paths
            .next_root
            .join("components")
            .join("mlx")
            .join(component_id)
            .join("runtime")
    );
    // Server has stopped: a second ensure call succeeds completely offline.
    let offline_dir = tauri::async_runtime::block_on(ensure_mlx_component_for(
        &state,
        None,
        &config,
        "0.8.0-rc2",
        "macos",
        "aarch64",
    ))
    .unwrap();
    assert_eq!(offline_dir, runtime_dir);

    let snap = mlx_component_snapshot_for(&state, &config, "macos", "aarch64").unwrap();
    assert!(snap.installed);
    assert!(snap.available);
    assert_eq!(snap.component_id.as_deref(), Some(component_id));
    assert_eq!(snap.stage, "installed");
    // Non-macOS returns None.
    assert!(mlx_component_snapshot_for(&state, &config, "linux", "x86_64").is_none());
}

#[test]
fn mlx_component_install_defers_without_stopping_worker_when_job_admitted_during_download() {
    let root = tempfile::tempdir().unwrap();
    let paths = AppPaths::under(root.path());
    let state = Arc::new(AppState::from_paths(paths.clone()).unwrap());
    {
        let mut settings = lock(&state.settings).unwrap();
        settings.privacy_choice_made = true;
    }
    let (worker_tx, worker_rx) = std::sync::mpsc::channel::<String>();
    *lock(&state.worker.sender).unwrap() = Some(worker_tx);
    state.worker.pid.store(4242, Ordering::SeqCst);
    lock(&state.runtime).unwrap().worker = "ready".into();

    let public_key = crate::engine_files::test_signing::public_key();
    let component_id = "mlx-0324-cp311-macos-aarch64-race";
    let (archive_bytes, files, unpacked_bytes) = build_test_mlx_component_archive(&[
        ("mlx/core.cpython-311-darwin.so", b"race-core-so"),
        ("mlx/lib/libmlx.dylib", b"race-libmlx-dylib"),
        ("mlx/lib/mlx.metallib", b"MTLB-race-metallib"),
    ]);
    let archive_name = "LocalSR-v0.8.0-rc2-macOS-arm64-mlx.tar.gz";
    let manifest_name = "LocalSR-v0.8.0-rc2-macOS-arm64-mlx.mlx-component.json";
    let manifest_bytes = serde_json::to_vec(&serde_json::json!({
        "schema_version": 1,
        "component": "mlx",
        "format": "tar.gz",
        "version": "0.8.0-rc2",
        "mlx_version": "0.32.4",
        "python_abi": "cp311",
        "os": "macos",
        "arch": "aarch64",
        "protocol_version": PROTOCOL_VERSION,
        "component_id": component_id,
        "archive": {
            "filename": archive_name,
            "size": archive_bytes.len() as u64,
            "sha256": sha256_hex(&archive_bytes),
        },
        "file_count": files.len() as u64,
        "unpacked_bytes": unpacked_bytes,
        "files": files,
    }))
    .unwrap();
    let manifest_sig = crate::engine_files::test_signing::sign(&manifest_bytes);
    let archive_sig = crate::engine_files::test_signing::sign(&archive_bytes);

    let (archive_paused_tx, archive_paused_rx) = std::sync::mpsc::channel::<()>();
    let (resume_archive_tx, resume_archive_rx) = std::sync::mpsc::channel::<()>();
    let listener = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
    let base = format!("http://{}", listener.local_addr().unwrap());
    let server_manifest = manifest_bytes.clone();
    let server_archive = archive_bytes.clone();
    let server = std::thread::spawn(move || {
        for _ in 0..2 {
            let (mut socket, _) = listener.accept().unwrap();
            let mut request = Vec::new();
            let mut buffer = [0u8; 2048];
            while !request.windows(4).any(|w| w == b"\r\n\r\n") {
                let count = socket.read(&mut buffer).unwrap();
                if count == 0 {
                    break;
                }
                request.extend_from_slice(&buffer[..count]);
            }
            let req_text = String::from_utf8_lossy(&request);
            let path = req_text
                .lines()
                .next()
                .and_then(|line| line.split_whitespace().nth(1))
                .unwrap_or("/")
                .trim_start_matches('/');
            let body = if path == manifest_name {
                &server_manifest
            } else if path == archive_name {
                archive_paused_tx.send(()).unwrap();
                resume_archive_rx
                    .recv_timeout(Duration::from_secs(10))
                    .unwrap();
                &server_archive
            } else {
                let _ = write!(
                    socket,
                    "HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
                );
                continue;
            };
            write!(
                socket,
                "HTTP/1.1 200 OK\r\nContent-Length: {}\r\nConnection: close\r\n\r\n",
                body.len()
            )
            .unwrap();
            socket.write_all(body).unwrap();
        }
    });

    let config = UpdateConfig {
        public_key: public_key.clone(),
        feed: format!("{base}/beta.json"),
        backend: "mps".into(),
        engine_id: "macos-arm64-mps-test".into(),
        kind: "native".into(),
    };
    *lock(&state.engines.mlx_catalog).unwrap() = Some(VerifiedMlxCatalogEntry {
        component_id: component_id.into(),
        version: "0.8.0-rc2".into(),
        size: (manifest_bytes.len() + archive_bytes.len()) as u64,
        component: MlxComponentUpdate {
            id: component_id.into(),
            manifest: DownloadFile {
                name: manifest_name.into(),
                url: format!("{base}/{manifest_name}"),
                size: manifest_bytes.len() as u64,
                sha256: sha256_hex(&manifest_bytes),
                signature: manifest_sig,
            },
            archive: DownloadFile {
                name: archive_name.into(),
                url: format!("{base}/{archive_name}"),
                size: archive_bytes.len() as u64,
                sha256: sha256_hex(&archive_bytes),
                signature: archive_sig,
            },
        },
    });

    let install_state = state.clone();
    let install_config = config.clone();
    let restart_calls = Arc::new(std::sync::atomic::AtomicUsize::new(0));
    let restart_counter = restart_calls.clone();
    let restart_state = state.clone();
    let restart_hook: RestartHook = Arc::new(move || {
        restart_counter.fetch_add(1, Ordering::SeqCst);
        assert!(
            restart_state.worker.engine_files.try_lock().is_ok(),
            "engine_files must be released before restarting the worker"
        );
        assert!(
            restart_state.scheduler.try_lock().is_err(),
            "scheduler must stay held across commit and restart"
        );
        worker::stop_for_engine_switch(&restart_state)?;
        assert!(worker::clear_switch_shutdown(&restart_state));
        Ok(())
    });
    let first_restart = restart_hook.clone();
    let installer = std::thread::spawn(move || {
        tauri::async_runtime::block_on(install_mlx_component_with(
            &install_state,
            None,
            &install_config,
            "0.8.0-rc2",
            "macos",
            "aarch64",
            Some(first_restart),
        ))
    });

    // Wait until the initial idle check has passed and the archive download is suspended.
    archive_paused_rx
        .recv_timeout(Duration::from_secs(10))
        .unwrap();

    // Admit an active job under the scheduler while MLX is downloading.
    {
        let _scheduler = lock(&state.scheduler).unwrap();
        lock(&state.runtime).unwrap().active_job_id = "job-active".into();
    }

    // Resume the download and let the installer reach commit/restart.
    resume_archive_tx.send(()).unwrap();
    let result = installer.join().unwrap();
    server.join().unwrap();

    assert!(
        result.is_err(),
        "MLX installation must not commit while an active job is running: {result:?}"
    );
    assert_eq!(
        restart_calls.load(Ordering::SeqCst),
        0,
        "restart must not run while a job is active"
    );
    assert_eq!(
        resolve_installed_mlx_runtime_dir_for(&paths.next_root, &public_key, "macos", "aarch64"),
        None,
        "MLX component must remain uncommitted while a job is active"
    );
    assert!(
        !state.worker.shutting_down.load(Ordering::SeqCst),
        "active worker must not be marked shutting_down"
    );
    assert!(
        worker_rx.try_recv().is_err(),
        "active worker must not receive shutdown_request"
    );
    let cache_dir = paths
        .next_root
        .join("updates")
        .join("component-cache")
        .join("mlx")
        .join(component_id);
    assert!(
        cache_dir.join(manifest_name).is_file() && cache_dir.join(archive_name).is_file(),
        "verified downloaded files must be retained in cache_dir when deferred"
    );

    // Once the job ends, retrying uses the retained verified cache without contacting the stopped
    // server, commits MLX, releases engine_files before restart, and stops the idle worker cleanly.
    lock(&state.runtime).unwrap().active_job_id.clear();
    let worker_exiter = {
        let state = state.clone();
        std::thread::spawn(move || {
            let deadline = std::time::Instant::now() + Duration::from_secs(5);
            while !state.worker.shutting_down.load(Ordering::SeqCst) {
                if std::time::Instant::now() > deadline {
                    return;
                }
                std::thread::sleep(Duration::from_millis(5));
            }
            state.worker.pid.store(0, Ordering::SeqCst);
        })
    };
    let installed_dir = tauri::async_runtime::block_on(install_mlx_component_with(
        &state,
        None,
        &config,
        "0.8.0-rc2",
        "macos",
        "aarch64",
        Some(restart_hook),
    ))
    .unwrap();
    worker_exiter.join().unwrap();
    assert_eq!(restart_calls.load(Ordering::SeqCst), 1);
    assert_eq!(
        resolve_installed_mlx_runtime_dir_for(&paths.next_root, &public_key, "macos", "aarch64")
            .as_deref(),
        Some(installed_dir.as_path())
    );
    assert!(!state.worker.shutting_down.load(Ordering::SeqCst));
}

#[test]
fn mlx_component_install_and_remove_propagate_restart_failures() {
    let root = tempfile::tempdir().unwrap();
    let paths = AppPaths::under(root.path());
    let state = Arc::new(AppState::from_paths(paths.clone()).unwrap());
    {
        let mut settings = lock(&state.settings).unwrap();
        settings.privacy_choice_made = true;
    }

    let public_key = crate::engine_files::test_signing::public_key();
    let component_id = "mlx-0324-cp311-macos-aarch64-restart-err";
    let (archive_bytes, files, unpacked_bytes) = build_test_mlx_component_archive(&[
        ("mlx/core.cpython-311-darwin.so", b"err-core-so"),
        ("mlx/lib/libmlx.dylib", b"err-libmlx-dylib"),
        ("mlx/lib/mlx.metallib", b"MTLB-err-metallib"),
    ]);
    let archive_name = "LocalSR-v0.8.0-rc2-macOS-arm64-mlx.tar.gz";
    let manifest_name = "LocalSR-v0.8.0-rc2-macOS-arm64-mlx.mlx-component.json";
    let manifest_bytes = serde_json::to_vec(&serde_json::json!({
        "schema_version": 1,
        "component": "mlx",
        "format": "tar.gz",
        "version": "0.8.0-rc2",
        "mlx_version": "0.32.4",
        "python_abi": "cp311",
        "os": "macos",
        "arch": "aarch64",
        "protocol_version": PROTOCOL_VERSION,
        "component_id": component_id,
        "archive": {
            "filename": archive_name,
            "size": archive_bytes.len() as u64,
            "sha256": sha256_hex(&archive_bytes),
        },
        "file_count": files.len() as u64,
        "unpacked_bytes": unpacked_bytes,
        "files": files,
    }))
    .unwrap();
    let manifest_sig = crate::engine_files::test_signing::sign(&manifest_bytes);
    let archive_sig = crate::engine_files::test_signing::sign(&archive_bytes);

    let (base, _seen_ranges, server) = serve_with_ranges(
        vec![
            (manifest_name.to_owned(), manifest_bytes.clone()),
            (archive_name.to_owned(), archive_bytes.clone()),
        ],
        2,
    );
    let config = UpdateConfig {
        public_key: public_key.clone(),
        feed: format!("{base}/beta.json"),
        backend: "mps".into(),
        engine_id: "macos-arm64-mps-test".into(),
        kind: "native".into(),
    };
    *lock(&state.engines.mlx_catalog).unwrap() = Some(VerifiedMlxCatalogEntry {
        component_id: component_id.into(),
        version: "0.8.0-rc2".into(),
        size: (manifest_bytes.len() + archive_bytes.len()) as u64,
        component: MlxComponentUpdate {
            id: component_id.into(),
            manifest: DownloadFile {
                name: manifest_name.into(),
                url: format!("{base}/{manifest_name}"),
                size: manifest_bytes.len() as u64,
                sha256: sha256_hex(&manifest_bytes),
                signature: manifest_sig,
            },
            archive: DownloadFile {
                name: archive_name.into(),
                url: format!("{base}/{archive_name}"),
                size: archive_bytes.len() as u64,
                sha256: sha256_hex(&archive_bytes),
                signature: archive_sig,
            },
        },
    });

    let install_state = state.clone();
    let failing_install_restart: RestartHook = Arc::new(move || {
        assert!(
            install_state.worker.engine_files.try_lock().is_ok(),
            "engine_files must be released before install restart"
        );
        Err(AppError::Worker("simulated install restart timeout".into()))
    });
    let install_err = tauri::async_runtime::block_on(install_mlx_component_with(
        &state,
        None,
        &config,
        "0.8.0-rc2",
        "macos",
        "aarch64",
        Some(failing_install_restart),
    ))
    .expect_err("install must propagate worker restart failure");
    server.join().unwrap();
    assert!(install_err
        .to_string()
        .contains("simulated install restart timeout"));
    let status = lock(&state.engines.mlx_status).unwrap().clone();
    assert_eq!(status.stage, "error");
    assert!(status
        .error
        .as_deref()
        .is_some_and(|msg| msg.contains("simulated install restart timeout")));

    let remove_state = state.clone();
    let failing_remove_restart = move || -> AppResult<()> {
        assert!(
            remove_state.worker.engine_files.try_lock().is_ok(),
            "engine_files must be released before removal restart"
        );
        Err(AppError::Worker("simulated remove restart timeout".into()))
    };
    let remove_err = remove_mlx_component_with(&state, None, Some(&failing_remove_restart))
        .expect_err("removal must propagate worker restart failure");
    assert!(remove_err
        .to_string()
        .contains("simulated remove restart timeout"));
    assert!(!paths.next_root.join("components/mlx").exists());
}

#[test]
fn nvidia_pack_actions_require_the_current_licence_consent() {
    assert!(validate_nvidia_pack_action("install", None).is_err());
    assert!(validate_nvidia_pack_action("install", Some("old-version")).is_err());
    assert!(validate_nvidia_pack_action("install", Some("TensorRT-SLA-10.16.1.11")).is_ok());
    assert!(validate_nvidia_pack_action("remove", None).is_ok());
    assert!(validate_nvidia_pack_action("status", None).is_err());
}

#[cfg(unix)]
fn nvidia_helper(script: &str) -> std::process::Command {
    let mut command = std::process::Command::new("sh");
    command.args(["-c", script]);
    command
}

#[cfg(unix)]
#[test]
fn nvidia_pack_download_runs_without_the_scheduler_lock_and_swaps_with_the_engine_stopped() {
    let root = tempfile::tempdir().unwrap();
    let state = Arc::new(AppState::from_paths(AppPaths::under(root.path())).unwrap());
    let events = Mutex::new(Vec::<&str>::new());
    let mut progress = Vec::new();
    install_nvidia_pack_with(
        &state,
        &|step| {
            Ok(match step {
                "fetch" => nvidia_helper(
                    r#"echo '{"downloaded":0,"total":10}'; sleep 0.2; echo 'not json'; echo '{"downloaded":10,"total":10}'"#,
                ),
                "activate" => {
                    events.lock().unwrap().push("activate");
                    nvidia_helper("exit 0")
                }
                other => panic!("unexpected helper step {other}"),
            })
        },
        &mut |step| {
            // Clicking a photo, saving settings or quitting takes this lock on the main
            // thread; the multi-GB download must not hold it.
            assert!(
                state.scheduler.try_lock().is_ok(),
                "the scheduler is held during the download"
            );
            assert!(
                events.lock().unwrap().is_empty(),
                "the engine was stopped before the download finished"
            );
            progress.push(step);
        },
        &|| {
            assert!(state.scheduler.try_lock().is_err(), "swap without the scheduler");
            events.lock().unwrap().push("stop");
            Ok(())
        },
        &|| {
            events.lock().unwrap().push("restart");
            Ok(())
        },
    )
    .unwrap();
    assert_eq!(
        progress,
        vec![
            NvidiaPackProgress {
                downloaded: 0,
                total: 10
            },
            NvidiaPackProgress {
                downloaded: 10,
                total: 10
            }
        ]
    );
    assert_eq!(*events.lock().unwrap(), vec!["activate", "stop", "restart"]);
}

#[cfg(unix)]
#[test]
fn nvidia_pack_download_can_be_cancelled_without_touching_the_engine() {
    let root = tempfile::tempdir().unwrap();
    let state = Arc::new(AppState::from_paths(AppPaths::under(root.path())).unwrap());
    let started = std::time::Instant::now();
    let error = install_nvidia_pack_with(
        &state,
        &|step| {
            assert_eq!(step, "fetch", "no swap after a cancel");
            Ok(nvidia_helper(
                r#"echo '{"downloaded":1,"total":10}'; exec sleep 30"#,
            ))
        },
        &mut |_| state.engines.cancel.store(true, Ordering::SeqCst),
        &|| -> AppResult<()> { panic!("engine stopped for a cancelled download") },
        &|| -> AppResult<()> { panic!("engine restarted for a cancelled download") },
    )
    .unwrap_err();
    assert!(error.to_string().contains("cancelled"), "{error}");
    assert!(started.elapsed() < Duration::from_secs(10));
}

#[cfg(unix)]
#[test]
fn nvidia_pack_failed_download_or_new_job_leaves_the_engine_running() {
    let root = tempfile::tempdir().unwrap();
    let state = Arc::new(AppState::from_paths(AppPaths::under(root.path())).unwrap());
    let never = || -> AppResult<()> { panic!("engine stopped or restarted") };
    let error = install_nvidia_pack_with(
        &state,
        &|step| {
            assert_eq!(step, "fetch");
            Ok(nvidia_helper(
                "echo 'NVIDIA wheel size or hash mismatch' >&2; exit 1",
            ))
        },
        &mut |_| {},
        &never,
        &never,
    )
    .unwrap_err();
    assert!(error.to_string().contains("hash mismatch"), "{error}");

    // A job started during the download keeps the engine; the staged download stays for
    // the next Install click.
    let error = install_nvidia_pack_with(
        &state,
        &|step| {
            assert_eq!(step, "fetch");
            Ok(nvidia_helper(r#"echo '{"downloaded":10,"total":10}'"#))
        },
        &mut |_| lock(&state.runtime).unwrap().active_job_id = "job-1".into(),
        &never,
        &never,
    )
    .unwrap_err();
    assert!(error.to_string().contains("Finish or cancel"), "{error}");
}

#[test]
fn linux_xpu_backend_is_supported_parsed_normalized_and_inferred() {
    use crate::engine_files::test_signing;
    use base64::Engine;

    assert!(backend_supported_on_os("linux", "x86_64", "xpu"));
    // The Windows Intel XPU (windows-x86_64-xpu) and AMD ROCm (windows-x86_64-rocm) Labs
    // editions update through their own feed entries.
    assert!(backend_supported_on_os("windows", "x86_64", "xpu"));
    assert!(backend_supported_on_os("windows", "x86_64", "rocm"));
    assert_eq!(
        infer_backend_from_id("windows-x86_64-xpu-0123456789ab").as_deref(),
        Some("xpu")
    );
    assert!(!backend_supported_on_os("macos", "aarch64", "rocm"));
    assert!(!backend_supported_on_os("macos", "x86_64", "rocm"));
    assert!(!backend_supported_on_os("macos", "aarch64", "xpu"));
    assert!(!backend_supported_on_os("macos", "x86_64", "xpu"));
    assert_eq!(normalized_manifest_backend("XPU").unwrap(), "xpu");
    assert_eq!(
        infer_backend_from_id("linux-x86_64-xpu-0123456789ab").as_deref(),
        Some("xpu")
    );
    assert!(graphics_backend("xpu"));
    assert!(backend_sort_rank("xpu") < backend_sort_rank("cpu"));
    // The Linux CUDA 12 (Legacy) edition's engine (Pascal and Volta).
    assert!(backend_supported_on_os("linux", "x86_64", "cuda12"));
    assert!(!backend_supported_on_os("windows", "x86_64", "cuda12"));
    assert!(!backend_supported_on_os("macos", "aarch64", "cuda12"));
    assert!(!backend_supported_on_os("macos", "x86_64", "cuda12"));
    assert_eq!(normalized_manifest_backend("CUDA12").unwrap(), "cuda12");
    assert_eq!(
        infer_backend_from_id("linux-x86_64-cuda12-legacy-0123456789ab").as_deref(),
        Some("cuda12")
    );
    assert!(graphics_backend("cuda12"));
    assert!(backend_sort_rank("cuda12") < backend_sort_rank("rocm"));

    let base_url = "http://127.0.0.1:1";
    let version = "0.8.0-beta";
    let engine_id = "linux-x86_64-xpu-0123456789ab";
    let manifest_bytes = b"{\"schema_version\":2,\"backend\":\"XPU\"}";
    let part_bytes = b"xpu-part";
    let manifest_sha = sha256_hex(manifest_bytes);
    let part_sha = sha256_hex(part_bytes);
    let pkg_sha = sha256_hex(b"xpu-package");
    let manifest_file = DownloadFile {
        name: "engine-payload.json".into(),
        url: format!("{base_url}/engine-payload.json"),
        size: manifest_bytes.len() as u64,
        sha256: manifest_sha.clone(),
        signature: test_signing::sign(manifest_bytes),
    };
    let part_file = DownloadFile {
        name: "engine-part-00.tar.gz".into(),
        url: format!("{base_url}/engine-part-00.tar.gz"),
        size: part_bytes.len() as u64,
        sha256: part_sha.clone(),
        signature: test_signing::sign(part_bytes),
    };
    let statement_json = serde_json::to_vec(&serde_json::json!({
        "schema_version": 2,
        "version": version,
        "channel": "beta",
        "target": "linux-x86_64-xpu-native",
        "backend": "xpu",
        "kind": "native",
        "protocol": PROTOCOL_VERSION,
        "engine_id": engine_id,
        "size": 21u64,
        "unpacked_size": 1024u64,
        "sha256": pkg_sha,
        "parts": [],
        "engine_manifest": {
            "name": manifest_file.name,
            "size": manifest_file.size,
            "sha256": manifest_sha,
        },
        "engine_parts": [{
            "name": part_file.name,
            "size": part_file.size,
            "sha256": part_sha,
        }],
    }))
    .unwrap();
    let contract = ReleaseContract {
        channel: "beta".into(),
        backend: "xpu".into(),
        kind: "native".into(),
        protocol: PROTOCOL_VERSION,
        engine_id: engine_id.into(),
        size: 21,
        unpacked_size: 1024,
        sha256: pkg_sha,
        parts: Vec::new(),
        statement_v2: base64::engine::general_purpose::STANDARD.encode(&statement_json),
        statement_v2_signature: test_signing::sign(&statement_json),
        engine: Some(EngineUpdate {
            id: engine_id.into(),
            manifest: manifest_file,
            parts: vec![part_file],
            files: None,
            chunks: None,
            packs: Vec::new(),
        }),
        app_chunks: None,
        app_packs: Vec::new(),
        mlx_component: None,
    };
    let config = UpdateConfig {
        public_key: test_signing::public_key(),
        feed: base_url.into(),
        backend: "cpu".into(),
        engine_id: "linux-x86_64-cpu-000000000000".into(),
        kind: "native".into(),
    };
    let feed = serde_json::json!({
        "version": version,
        "notes": "Test release",
        "platforms": {
            "linux-x86_64-xpu-native": {
                "url": "http://127.0.0.1:1/xpu.AppImage",
                "signature": "unused",
                "localsr": serde_json::to_value(&contract).unwrap(),
            }
        }
    });
    let entries =
        parse_feed_engines_for(&feed, &config, "beta", version, "linux", "x86_64").unwrap();
    assert_eq!(entries.len(), 1);
    assert_eq!(entries[0].backend, "xpu");
    assert_eq!(entries[0].engine_id, engine_id);
}

#[test]
fn macos_engines_follow_the_processor() {
    // The Intel Mac edition's own engine (feed key darwin-x86_64-cpu-native) is a CPU
    // engine; Apple silicon runs Metal. Neither is offered the other's engine.
    assert!(backend_supported_on_os("macos", "x86_64", "cpu"));
    assert!(!backend_supported_on_os("macos", "x86_64", "mps"));
    assert!(backend_supported_on_os("macos", "aarch64", "mps"));
    assert!(!backend_supported_on_os("macos", "aarch64", "cpu"));
    for backend in ["cuda", "rocm", "directml", "qnn", "xpu"] {
        assert!(
            !backend_supported_on_os("macos", "x86_64", backend),
            "{backend}"
        );
        assert!(
            !backend_supported_on_os("macos", "aarch64", backend),
            "{backend}"
        );
    }
    // Windows and Linux do not depend on the processor.
    assert!(backend_supported_on_os("windows", "aarch64", "qnn"));
    assert!(backend_supported_on_os("linux", "x86_64", "cpu"));
}

#[test]
fn an_unnamed_bundled_backend_is_mps_only_on_apple_silicon() {
    assert_eq!(default_bundled_backend("macos", "aarch64"), "mps");
    // The Intel Mac edition runs on the processor only (BuildInfo::allows_mps).
    assert_eq!(default_bundled_backend("macos", "x86_64"), "cpu");
    assert_eq!(default_bundled_backend("windows", "x86_64"), "cpu");
    assert_eq!(default_bundled_backend("linux", "x86_64"), "cpu");
}

#[test]
fn the_tensorrt_pack_needs_a_fast_fp16_card_and_never_comes_to_the_cuda_12_edition() {
    let device = |device_type: &str, supports_fp16: bool| crate::types::DeviceInfo {
        id: format!("{device_type}:0"),
        device_type: device_type.into(),
        supports_fp16,
        ..Default::default()
    };
    let v100 = [device("cpu", false), device("cuda", true)];
    assert!(nvidia_pack_hardware_for(&v100, "cuda"));
    assert!(nvidia_pack_hardware_for(&v100, ""));
    assert!(!nvidia_pack_hardware_for(&v100, "cuda12"));
    // A GTX 1080's FP16 is slow (supports_fp16 false): no pack in any edition.
    assert!(!nvidia_pack_hardware_for(&[device("cuda", false)], "cuda"));
    assert!(!nvidia_pack_hardware_for(&[device("rocm", true)], "rocm"));
}

#[test]
fn import_schema1_refuses_downgrade_and_checks_signatures_before_manifest_metadata() {
    let (config, _, manifest_bytes, part_name, part_bytes, engine, _) =
        host_fixture_engine_files("http://127.0.0.1:1");
    let root = tempfile::tempdir().unwrap();
    let paths = AppPaths::under(root.path());
    let state = Arc::new(AppState::from_paths(paths.clone()).unwrap());
    let os = host_test_os();

    // First verify that an unsigned/forged schema-2 manifest with wrong OS fails on
    // signature verification before trusting or reporting manifest OS metadata.
    let unsigned_dir = root.path().join("unsigned");
    fs::create_dir_all(&unsigned_dir).unwrap();
    let forged_manifest = unsigned_dir.join("forged.engine-payload.json");
    fs::write(
        &forged_manifest,
        serde_json::to_vec(&serde_json::json!({
            "schema_version": 2,
            "format": "tar.gz.parts",
            "backend": host_test_backend().to_ascii_uppercase(),
            "version": "9.9.9-beta",
            "os": if os == "windows" { "linux" } else { "windows" },
            "arch": "x86_64",
            "protocol_version": PROTOCOL_VERSION,
            "engine_id": "forged-engine-id",
            "file_count": 2,
            "unpacked_bytes": 20,
            "parts": [{
                "filename": part_name,
                "size": part_bytes.len(),
                "sha256": engine.parts[0].sha256,
            }],
        }))
        .unwrap(),
    )
    .unwrap();
    let forged_err = import_engine_for(
        &state,
        None,
        &config,
        &forged_manifest,
        "0.5.1-beta",
        os,
        "x86_64",
        |_| Ok(()),
    )
    .unwrap_err()
    .to_string();
    assert!(
        forged_err.contains("signature") || forged_err.contains(".sig"),
        "expected signature error before trusting metadata, got: {forged_err}"
    );

    // Install a newer engine (2.0.0-beta) for the same backend, then try to import a
    // validly-signed schema-1 .engine-update.json whose signed file list is 1.2.3-beta.
    let newer_id = format!("{}-{}-newer", os, host_test_backend());
    let newer_dir = paths
        .next_root
        .join("engines")
        .join(&newer_id)
        .join("engine");
    fs::create_dir_all(&newer_dir).unwrap();
    fs::write(newer_dir.join(worker_executable_name_for_os(os)), b"newer").unwrap();
    let newer_files = vec![engine_payload::InstalledEngineFile {
        path: worker_executable_name_for_os(os).into(),
        size: 5,
        sha256: sha256_hex(b"newer"),
    }];
    let newer_meta = EngineMeta {
        id: newer_id.clone(),
        backend: host_test_backend().into(),
        os: os.into(),
        arch: "x86_64".into(),
        protocol_version: PROTOCOL_VERSION,
        handshake_passed: true,
        verified_install: true,
        version: "2.0.0-beta".into(),
        files: newer_files.clone(),
    };
    write_engine_meta(&paths.next_root, &newer_meta).unwrap();
    crate::engine_files::test_signing::write_list_on(
        &paths.next_root,
        &newer_id,
        &newer_files,
        os,
        "x86_64",
    );
    fs::write(paths.next_root.join("active-engine.txt"), &newer_id).unwrap();

    let import_dir = root.path().join("schema1-downgrade");
    fs::create_dir_all(&import_dir).unwrap();
    let s1_manifest = import_dir.join("LocalSR-old.engine-update.json");
    fs::write(&s1_manifest, &manifest_bytes).unwrap();
    fs::write(
        import_dir.join("LocalSR-old.engine-update.json.sig"),
        &engine.manifest.signature,
    )
    .unwrap();
    fs::write(import_dir.join(&part_name), &part_bytes).unwrap();
    fs::write(
        import_dir.join(format!("{part_name}.sig")),
        &engine.parts[0].signature,
    )
    .unwrap();
    write_import_list(&s1_manifest, host_test_engine_id(), os);

    let downgrade = import_engine_for(
        &state,
        None,
        &config,
        &s1_manifest,
        "2.0.0-beta",
        os,
        "x86_64",
        |_| Ok(()),
    );
    assert!(
        downgrade.is_err(),
        "schema-1 offline import must not bypass downgrade protection"
    );
    assert_eq!(
        fs::read_to_string(paths.next_root.join("active-engine.txt")).unwrap(),
        newer_id
    );
}

#[test]
fn use_engine_prefers_catalog_id_else_highest_semver_over_lexical_id() {
    let root = tempfile::tempdir().unwrap();
    let paths = AppPaths::under(root.path());
    let state = Arc::new(AppState::from_paths(paths.clone()).unwrap());
    let (mut config, ..) = host_fixture_engine_files("http://127.0.0.1:1");
    config.engine_id.clear();
    let os = host_test_os();
    let backend = host_test_backend();

    let install_fake = |id: &str, version: &str| {
        let dir = paths.next_root.join("engines").join(id).join("engine");
        fs::create_dir_all(&dir).unwrap();
        fs::write(
            dir.join(worker_executable_name_for_os(os)),
            version.as_bytes(),
        )
        .unwrap();
        let files = vec![engine_payload::InstalledEngineFile {
            path: worker_executable_name_for_os(os).into(),
            size: version.len() as u64,
            sha256: sha256_hex(version.as_bytes()),
        }];
        let meta = EngineMeta {
            id: id.into(),
            backend: backend.into(),
            os: os.into(),
            arch: "x86_64".into(),
            protocol_version: PROTOCOL_VERSION,
            handshake_passed: true,
            verified_install: true,
            version: version.into(),
            files: files.clone(),
        };
        write_engine_meta(&paths.next_root, &meta).unwrap();
        crate::engine_files::test_signing::write_list_on(
            &paths.next_root,
            id,
            &files,
            os,
            "x86_64",
        );
    };

    // Older release has an ID that sorts lexically BEFORE the newer release's ID.
    let older_id = format!("{os}-x86_64-{backend}-000older");
    let newer_id = format!("{os}-x86_64-{backend}-zzznewer");
    install_fake(&older_id, "0.7.4-beta");
    install_fake(&newer_id, "0.8.0-beta");

    use_engine_for(&state, None, &config, backend, os, "x86_64", |_| Ok(())).unwrap();
    assert_eq!(
        fs::read_to_string(paths.next_root.join("active-engine.txt")).unwrap(),
        newer_id
    );

    // When the active channel's signed catalog names a specific installed engine_id, it wins.
    let (_, _, _, _, _, engine_upd, _) = host_fixture_engine_files("http://127.0.0.1:1");
    state.engines.set_catalog_for_channel(
        "beta",
        vec![VerifiedCatalogEntry {
            backend: backend.into(),
            engine_id: older_id.clone(),
            version: "0.7.4-beta".into(),
            size: 100,
            manifest_url: "https://example.invalid/manifest.json".into(),
            engine: engine_upd,
        }],
    );
    use_engine_for(&state, None, &config, backend, os, "x86_64", |_| Ok(())).unwrap();
    assert_eq!(
        fs::read_to_string(paths.next_root.join("active-engine.txt")).unwrap(),
        older_id
    );
}

#[test]
fn changing_update_channel_clears_cached_engine_and_mlx_catalogs() {
    let (config, _, _, _, _, _, contract) = host_fixture_engine_files("http://127.0.0.1:1");
    let root = tempfile::tempdir().unwrap();
    let paths = AppPaths::under(root.path());
    let state = Arc::new(AppState::from_paths(paths).unwrap());
    let entries = parse_feed_engines_for(
        &feed_json_with_host_backend("0.3.7-beta", &contract),
        &config,
        "beta",
        "0.3.7-beta",
        host_test_os(),
        "x86_64",
    )
    .unwrap();
    *lock(&state.engines.catalog).unwrap() = entries;
    let fake_dl = DownloadFile {
        name: "mlx.json".into(),
        url: "https://example.invalid/mlx.json".into(),
        size: 10,
        sha256: "a".repeat(64),
        signature: "sig".into(),
    };
    *lock(&state.engines.mlx_catalog).unwrap() = Some(VerifiedMlxCatalogEntry {
        component_id: "mlx-beta".into(),
        version: "0.3.7-beta".into(),
        size: 20,
        component: MlxComponentUpdate {
            id: "mlx-beta".into(),
            manifest: fake_dl.clone(),
            archive: fake_dl,
        },
    });

    updates::set_update_channel_checked(&state, "stable").unwrap();
    assert!(lock(&state.engines.catalog).unwrap().is_empty());
    assert!(lock(&state.engines.mlx_catalog).unwrap().is_none());
}

#[test]
fn commit_installed_engine_refuses_when_app_update_is_busy_or_installing() {
    let root = tempfile::tempdir().unwrap();
    let paths = AppPaths::under(root.path());
    let state = Arc::new(AppState::from_paths(paths.clone()).unwrap());
    let id = "gpu";
    let meta = write_replacement_fixture(&paths.next_root, id, b"new");
    let staged = updates::stage_engine_with(
        &paths.next_root,
        id,
        |destination| {
            fs::create_dir(destination)?;
            fs::write(destination.join(worker_executable_name()), b"new")?;
            Ok((
                meta.files.clone(),
                crate::engine_files::test_signing::list_of(id, &meta.files.clone()),
            ))
        },
        |_| Ok(()),
    )
    .unwrap();
    state.updates.installing.store(true, Ordering::SeqCst);
    let res = commit_installed_engine(&state, None, staged, &meta);
    state.updates.installing.store(false, Ordering::SeqCst);
    assert!(
        res.is_err(),
        "commit_installed_engine must refuse when an app update is running"
    );
}

#[test]
fn exclusive_busy_guards_and_active_cuda12_nvidia_pack_guard() {
    let root = tempfile::tempdir().unwrap();
    let paths = AppPaths::under(root.path());
    let state = Arc::new(AppState::from_paths(paths.clone()).unwrap());

    // Mutual exclusion between app update and engine operations under busy_gate.
    {
        let _u = updates::acquire_update_exclusive_owned(&state).unwrap();
        assert!(updates::acquire_engine_exclusive(&state).is_err());
        assert!(updates::acquire_update_exclusive(&state).is_err());
    }
    {
        let _e = updates::acquire_engine_exclusive(&state).unwrap();
        assert!(updates::acquire_update_exclusive(&state).is_err());
        assert!(updates::acquire_update_exclusive_owned(&state).is_err());
    }

    // Channel-mismatched cached catalog entries are rejected even without set_update_channel_checked.
    let (config, _, _, _, _, _, contract) = host_fixture_engine_files("http://127.0.0.1:1");
    let entries = parse_feed_engines_for(
        &feed_json_with_host_backend("0.3.7-beta", &contract),
        &config,
        "beta",
        "0.3.7-beta",
        host_test_os(),
        "x86_64",
    )
    .unwrap();
    state.engines.set_catalog_for_channel("beta", entries);
    assert_eq!(state.engines.catalog_for_channel("beta").len(), 1);
    assert!(state.engines.catalog_for_channel("stable").is_empty());

    // Active cuda12 installed engine disables CUDA 13 TensorRT pack even on a non-cuda12 build.
    lock(&state.capabilities).unwrap().devices = vec![crate::types::DeviceInfo {
        id: "cuda:0".into(),
        device_type: "cuda".into(),
        supports_fp16: true,
        ..Default::default()
    }];
    let os = std::env::consts::OS;
    let arch = std::env::consts::ARCH;
    let cuda12_id = "linux-x86_64-cuda12-legacy-test";
    let dir = paths
        .next_root
        .join("engines")
        .join(cuda12_id)
        .join("engine");
    fs::create_dir_all(&dir).unwrap();
    fs::write(dir.join(worker_executable_name_for_os(os)), b"cuda12").unwrap();
    let files = vec![engine_payload::InstalledEngineFile {
        path: worker_executable_name_for_os(os).into(),
        size: 6,
        sha256: sha256_hex(b"cuda12"),
    }];
    let meta = EngineMeta {
        id: cuda12_id.into(),
        backend: "cuda12".into(),
        os: os.into(),
        arch: arch.into(),
        protocol_version: PROTOCOL_VERSION,
        handshake_passed: true,
        verified_install: true,
        version: "0.8.0-beta".into(),
        files: files.clone(),
    };
    write_engine_meta(&paths.next_root, &meta).unwrap();
    crate::engine_files::test_signing::write_list_on(&paths.next_root, cuda12_id, &files, os, arch);
    fs::write(paths.next_root.join("active-engine.txt"), cuda12_id).unwrap();
    assert_eq!(active_nvidia_pack_backend(&state), "cuda12");
    assert_eq!(
        nvidia_pack_hardware_in(&state).unwrap(),
        (false, "cuda12".to_owned())
    );
}

#[test]
fn delta_install_engine_updates_total_to_actual_bytes_and_stages_before_handshaking() {
    use crate::engine_chunks::{
        build_chunk_store, hex_sha256, plan_ranges, ChunkingParams, PackRange, PackUrl,
        DEFAULT_PACK_TARGET_BYTES,
    };
    use crate::engine_files::test_signing;
    use axum::{
        extract::{Path as AxumPath, State as AxumState},
        http::{header, HeaderMap, StatusCode},
        routing::get,
        Router,
    };

    let make_bytes = |seed: u8, len: usize| -> Vec<u8> {
        let mut out = Vec::with_capacity(len);
        let mut s: u64 = 0x9e37_79b9_7f4a_7c15 ^ u64::from(seed);
        for _ in 0..len {
            s ^= s << 13;
            s ^= s >> 7;
            s ^= s << 17;
            out.push((s & 0xff) as u8);
        }
        out
    };

    let os = host_test_os();
    let backend = host_test_backend();
    let worker_name = worker_executable_name_for_os(os);
    // Keep incompressible deterministic chunks so shared CPU bytes reduce delta total well below
    // the full `.tar.gz` package size (~70% network download, matching real CUDA delta installs).
    let shared_runtime = make_bytes(31, 180 * 1024);
    let gpu_only_libs = make_bytes(32, 360 * 1024);
    let cpu_worker = b"bundled-cpu-worker\n".to_vec();
    let gpu_worker = b"installed-gpu-worker\n".to_vec();

    let root = tempfile::tempdir().unwrap();
    let paths = AppPaths::under(root.path());
    let state = Arc::new(AppState::from_paths(paths.clone()).unwrap());
    lock(&state.settings).unwrap().privacy_choice_made = true;

    // Seed bundled CPU engine sharing `lib/shared_runtime.bin` with the target GPU engine.
    let bundled_dir = root.path().join("bundled-cpu-engine");
    fs::create_dir_all(bundled_dir.join("lib")).unwrap();
    fs::write(bundled_dir.join(worker_name), &cpu_worker).unwrap();
    fs::write(bundled_dir.join("lib/shared_runtime.bin"), &shared_runtime).unwrap();
    *lock(&state.bundled_engine_path).unwrap() = Some(bundled_dir.join(worker_name));

    // Build target GPU engine directory, `.tar.gz` part, manifest, signed file list, and chunks.
    let src_engine_dir = root.path().join("gpu-src/engine");
    fs::create_dir_all(src_engine_dir.join("lib")).unwrap();
    fs::write(src_engine_dir.join(worker_name), &gpu_worker).unwrap();
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        fs::set_permissions(
            src_engine_dir.join(worker_name),
            fs::Permissions::from_mode(0o755),
        )
        .unwrap();
    }
    fs::write(
        src_engine_dir.join("lib/shared_runtime.bin"),
        &shared_runtime,
    )
    .unwrap();
    fs::write(src_engine_dir.join("lib/gpu_kernels.bin"), &gpu_only_libs).unwrap();

    let part_name = "engine.tar.gz.part-0001";
    let part_bytes = {
        let mut gz = flate2::write::GzEncoder::new(Vec::new(), flate2::Compression::none());
        {
            let mut tar = tar::Builder::new(&mut gz);
            for (rel, data, mode) in [
                (worker_name, gpu_worker.as_slice(), 0o755u32),
                ("lib/shared_runtime.bin", shared_runtime.as_slice(), 0o644),
                ("lib/gpu_kernels.bin", gpu_only_libs.as_slice(), 0o644),
            ] {
                let mut hdr = tar::Header::new_gnu();
                hdr.set_entry_type(tar::EntryType::Regular);
                hdr.set_size(data.len() as u64);
                hdr.set_mode(mode);
                hdr.set_cksum();
                tar.append_data(&mut hdr, rel, data).unwrap();
            }
            tar.finish().unwrap();
        }
        gz.finish().unwrap()
    };

    let engine_id = format!("{os}-x86_64-{backend}-delta081");
    let version = "0.8.1-beta";
    let unpacked_bytes = (gpu_worker.len() + shared_runtime.len() + gpu_only_libs.len()) as u64;
    let manifest_bytes = serde_json::to_vec(&serde_json::json!({
        "schema_version": 2,
        "format": "tar.gz.parts",
        "backend": backend.to_ascii_uppercase(),
        "version": version,
        "os": os,
        "arch": "x86_64",
        "protocol_version": PROTOCOL_VERSION,
        "engine_id": engine_id,
        "file_count": 3,
        "unpacked_bytes": unpacked_bytes,
        "parts": [{
            "filename": part_name,
            "size": part_bytes.len() as u64,
            "sha256": hex_sha256(&part_bytes),
        }],
    }))
    .unwrap();
    let (list_bytes, mut list_file) = test_signing::package_list_from(
        &manifest_bytes,
        &[(part_name.to_owned(), part_bytes.clone())],
        &engine_id,
        (os, "x86_64"),
        "",
        "engine-files.json",
    );
    let raw_list_path = root.path().join("gpu-src/engine-files.json");
    fs::write(&raw_list_path, &list_bytes).unwrap();
    let chunks_out = root.path().join("chunks-out");
    let built = build_chunk_store(
        &src_engine_dir,
        &raw_list_path,
        &chunks_out,
        "LocalSR-delta",
        ChunkingParams::default(),
        3,
        DEFAULT_PACK_TARGET_BYTES,
    )
    .unwrap();
    let chunks_zst = fs::read(&built.index_path).unwrap();

    // Compute exact expected missing range bytes when shared_runtime chunks come from bundled CPU.
    let shared_chunk_ids: std::collections::HashSet<u32> = built
        .index
        .files
        .iter()
        .find(|f| f.path == "lib/shared_runtime.bin")
        .unwrap()
        .chunks
        .iter()
        .copied()
        .collect();
    assert!(!shared_chunk_ids.is_empty());
    let missing_ids: Vec<usize> = (0..built.index.chunks.len())
        .filter(|&idx| !shared_chunk_ids.contains(&(idx as u32)))
        .collect();
    let expected_range_bytes: u64 = plan_ranges(&built.index, &missing_ids)
        .iter()
        .map(PackRange::len)
        .sum();

    let mut served: HashMap<String, Vec<u8>> = HashMap::new();
    served.insert("engine-payload.json".into(), manifest_bytes.clone());
    served.insert("engine-files.json".into(), list_bytes.clone());
    let chunks_name = built
        .index_path
        .file_name()
        .unwrap()
        .to_string_lossy()
        .into_owned();
    served.insert(chunks_name.clone(), chunks_zst.clone());
    for (meta, path) in built.index.packs.iter().zip(&built.pack_paths) {
        served.insert(meta.name.clone(), fs::read(path).unwrap());
    }
    let served = Arc::new(served);

    let rt = tokio::runtime::Builder::new_multi_thread()
        .worker_threads(2)
        .enable_all()
        .build()
        .unwrap();
    let base_url = rt.block_on(async {
        let app = Router::new()
            .route(
                "/{name}",
                get(
                    |AxumState(files): AxumState<Arc<HashMap<String, Vec<u8>>>>,
                     AxumPath(name): AxumPath<String>,
                     headers: HeaderMap| async move {
                        let Some(body) = files.get(&name) else {
                            return (StatusCode::NOT_FOUND, HeaderMap::new(), Vec::new());
                        };
                        if let Some(range) = headers
                            .get(header::RANGE)
                            .and_then(|v| v.to_str().ok())
                            .and_then(|v| v.strip_prefix("bytes="))
                        {
                            let (s, e) = range.split_once('-').unwrap();
                            let start: usize = s.parse().unwrap();
                            let end: usize = if e.is_empty() {
                                body.len() - 1
                            } else {
                                e.parse().unwrap()
                            };
                            let mut resp_headers = HeaderMap::new();
                            resp_headers.insert(
                                header::CONTENT_RANGE,
                                format!("bytes {start}-{end}/{}", body.len())
                                    .parse()
                                    .unwrap(),
                            );
                            return (
                                StatusCode::PARTIAL_CONTENT,
                                resp_headers,
                                body[start..=end].to_vec(),
                            );
                        }
                        (StatusCode::OK, HeaderMap::new(), body.clone())
                    },
                ),
            )
            .with_state(served);
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let addr = listener.local_addr().unwrap();
        tokio::spawn(async move {
            axum::serve(listener, app).await.unwrap();
        });
        format!("http://{addr}")
    });

    list_file.url = format!("{base_url}/engine-files.json");
    let manifest_file = DownloadFile {
        name: "engine-payload.json".into(),
        url: format!("{base_url}/engine-payload.json"),
        size: manifest_bytes.len() as u64,
        sha256: hex_sha256(&manifest_bytes),
        signature: test_signing::sign(&manifest_bytes),
    };
    let part_file = DownloadFile {
        name: part_name.into(),
        url: format!("{base_url}/{part_name}"),
        size: part_bytes.len() as u64,
        sha256: hex_sha256(&part_bytes),
        signature: test_signing::sign(&part_bytes),
    };
    let chunks_file = DownloadFile {
        name: chunks_name.clone(),
        url: format!("{base_url}/{chunks_name}"),
        size: chunks_zst.len() as u64,
        sha256: hex_sha256(&chunks_zst),
        signature: test_signing::sign(&chunks_zst),
    };
    let pack_urls: Vec<PackUrl> = built
        .index
        .packs
        .iter()
        .map(|p| PackUrl {
            name: p.name.clone(),
            url: format!("{base_url}/{}", p.name),
        })
        .collect();
    let full_entry_size = manifest_file.size + list_file.size + part_file.size;
    let expected_delta_total =
        manifest_file.size + list_file.size + chunks_file.size + expected_range_bytes;
    assert!(
        expected_delta_total < full_entry_size,
        "expected delta total {expected_delta_total} < full tarball size {full_entry_size}"
    );

    let config = UpdateConfig {
        public_key: test_signing::public_key(),
        feed: format!("{base_url}/beta.json"),
        backend: "cpu".into(),
        engine_id: format!("{os}-x86_64-cpu-081"),
        kind: "native".into(),
    };
    state.engines.set_catalog_for_channel(
        "beta",
        vec![VerifiedCatalogEntry {
            backend: backend.into(),
            engine_id: engine_id.clone(),
            version: version.into(),
            size: full_entry_size,
            manifest_url: manifest_file.url.clone(),
            engine: EngineUpdate {
                id: engine_id.clone(),
                manifest: manifest_file,
                parts: vec![part_file],
                files: Some(list_file),
                chunks: Some(chunks_file),
                packs: pack_urls,
            },
        }],
    );

    let delta_build_dir = paths
        .next_root
        .join("updates")
        .join("engine-cache")
        .join(&engine_id)
        .join("delta-build")
        .join("engine");
    let state_for_handshake = state.clone();
    let delta_build_for_handshake = delta_build_dir.clone();
    rt.block_on(install_engine_for(
        &state,
        None,
        &config,
        backend,
        version,
        os,
        "x86_64",
        move |exe| {
            let current = state_for_handshake.engines.snapshot_status();
            assert_eq!(current.stage, "handshaking");
            assert_eq!(current.downloaded, expected_delta_total);
            assert_eq!(current.total, expected_delta_total);
            assert!(
                !delta_build_for_handshake.exists(),
                "adopt_built_engine must complete before handshaking is published"
            );
            assert_eq!(fs::read(exe).unwrap(), gpu_worker);
            Ok(())
        },
    ))
    .unwrap();

    let history = state.engines.status_history.lock().unwrap().clone();
    assert!(!history.is_empty());
    assert_eq!(history[0].stage, "downloading");
    assert_eq!(history[0].total, full_entry_size);
    for event in &history {
        assert!(
            event.downloaded <= event.total,
            "downloaded {} exceeded total {} in {event:?}",
            event.downloaded,
            event.total
        );
    }

    // Once delta ranges are planned, downloading events report `expected_delta_total` and reach 100%.
    let planned_downloads: Vec<_> = history
        .iter()
        .filter(|e| e.stage == "downloading" && e.total == expected_delta_total)
        .collect();
    assert!(
        !planned_downloads.is_empty(),
        "expected downloading status with delta total {expected_delta_total}, got {history:?}"
    );
    assert_eq!(
        planned_downloads.last().unwrap().downloaded,
        expected_delta_total,
        "delta download progress must reach 100% of planned bytes"
    );

    // Stage order must strictly proceed: downloading -> installing -> handshaking -> installed.
    let mut dedup_stages: Vec<String> = Vec::new();
    for event in &history {
        if dedup_stages.last() != Some(&event.stage) {
            dedup_stages.push(event.stage.clone());
        }
    }
    assert_eq!(
        dedup_stages,
        vec!["downloading", "installing", "handshaking", "installed"],
        "unexpected stage transitions: {history:?}"
    );
    let installing_event = history.iter().find(|e| e.stage == "installing").unwrap();
    assert_eq!(installing_event.downloaded, expected_delta_total);
    assert_eq!(installing_event.total, expected_delta_total);
}

#[test]
fn tarball_install_engine_keeps_installing_stage_until_extraction_finishes() {
    let (mut config, _, manifest_bytes, part_name, part_bytes, _, mut contract) =
        host_fixture_engine_files("http://127.0.0.1:1");
    let root = tempfile::tempdir().unwrap();
    let paths = AppPaths::under(root.path());
    let state = Arc::new(AppState::from_paths(paths.clone()).unwrap());
    lock(&state.settings).unwrap().privacy_choice_made = true;

    let list_bytes = fixture_list_bytes(
        &manifest_bytes,
        &part_name,
        &part_bytes,
        host_test_engine_id(),
        host_test_os(),
    );
    let (base, _, server) = serve_with_ranges(
        vec![
            ("engine-payload.json".into(), manifest_bytes),
            ("engine-files.json".into(), list_bytes),
            (part_name.clone(), part_bytes),
        ],
        3,
    );
    config.feed = base.clone();
    contract.engine.as_mut().unwrap().manifest.url = format!("{base}/engine-payload.json");
    contract.engine.as_mut().unwrap().parts[0].url = format!("{base}/{part_name}");
    contract
        .engine
        .as_mut()
        .unwrap()
        .files
        .as_mut()
        .unwrap()
        .url = format!("{base}/engine-files.json");
    let entries = parse_feed_engines_for(
        &feed_json_with_host_backend("0.3.7-beta", &contract),
        &config,
        "beta",
        "0.3.7-beta",
        host_test_os(),
        "x86_64",
    )
    .unwrap();
    let expected_total = entries[0].size;
    state.engines.set_catalog_for_channel("beta", entries);

    // Inside `handshake`, extraction and code verification have already completed (`exe` exists in
    // `.import-*/engine`), `commit_installed_engine` has not written `active-engine.txt` yet, and
    // `handshaking` was just published after `installing`.
    let active_pointer = paths.next_root.join("active-engine.txt");
    let pointer_for_handshake = active_pointer.clone();
    let state_for_handshake = state.clone();

    tauri::async_runtime::block_on(install_engine_for(
        &state,
        None,
        &config,
        host_test_backend(),
        "0.3.7-beta",
        host_test_os(),
        "x86_64",
        move |exe| {
            let st = state_for_handshake.engines.snapshot_status();
            assert_eq!(st.stage, "handshaking");
            assert_eq!(st.downloaded, expected_total);
            assert_eq!(st.total, expected_total);
            assert_eq!(fs::read(exe).unwrap(), b"worker");
            assert!(
                !pointer_for_handshake.exists(),
                "handshaking must fire before commit_installed_engine activates the engine"
            );
            Ok(())
        },
    ))
    .unwrap();
    server.join().unwrap();
    assert!(active_pointer.is_file());

    let history = state.engines.status_history.lock().unwrap().clone();
    let mut dedup_stages: Vec<String> = Vec::new();
    for event in &history {
        if dedup_stages.last() != Some(&event.stage) {
            dedup_stages.push(event.stage.clone());
        }
    }
    assert_eq!(
        dedup_stages,
        vec!["downloading", "installing", "handshaking", "installed"],
        "unexpected tarball stage transitions: {history:?}"
    );

    // If staging/extraction fails before handshake (e.g. a symlink planted at `engines` blocks
    // `stage_verified_engine`), `installing` is published and `handshaking` never appears.
    #[cfg(unix)]
    {
        let root2 = tempfile::tempdir().unwrap();
        let paths2 = AppPaths::under(root2.path());
        let state2 = Arc::new(AppState::from_paths(paths2.clone()).unwrap());
        lock(&state2.settings).unwrap().privacy_choice_made = true;
        let entries2 = parse_feed_engines_for(
            &feed_json_with_host_backend("0.3.7-beta", &contract),
            &config,
            "beta",
            "0.3.7-beta",
            host_test_os(),
            "x86_64",
        )
        .unwrap();
        let cache2 = paths2
            .next_root
            .join("updates/engine-cache")
            .join(&entries2[0].engine_id);
        fs::create_dir_all(&cache2).unwrap();
        let (_, _, mb2, pn2, pb2, _, _) = host_fixture_engine_files("http://127.0.0.1:1");
        fs::write(cache2.join("engine-payload.json"), &mb2).unwrap();
        fs::write(cache2.join(&pn2), &pb2).unwrap();
        fs::write(
            cache2.join("engine-files.json"),
            fixture_list_bytes(&mb2, &pn2, &pb2, &entries2[0].engine_id, host_test_os()),
        )
        .unwrap();
        state2.engines.set_catalog_for_channel("beta", entries2);

        let ext_dir = root2.path().join("ext");
        fs::create_dir_all(&ext_dir).unwrap();
        let engines_link = paths2.next_root.join("engines");
        let _ = fs::remove_dir_all(&engines_link);
        std::os::unix::fs::symlink(&ext_dir, &engines_link).unwrap();

        let err = tauri::async_runtime::block_on(install_engine_for(
            &state2,
            None,
            &config,
            host_test_backend(),
            "0.3.7-beta",
            host_test_os(),
            "x86_64",
            |_| panic!("handshake must not run when staging fails"),
        ));
        assert!(err.is_err());
        let stages2: Vec<String> = state2
            .engines
            .status_history
            .lock()
            .unwrap()
            .iter()
            .map(|e| e.stage.clone())
            .collect();
        assert!(stages2.contains(&"installing".to_owned()), "{stages2:?}");
        assert!(
            !stages2.contains(&"handshaking".to_owned()),
            "handshaking must not be published before staging finishes: {stages2:?}"
        );
        assert_eq!(stages2.last().map(String::as_str), Some("error"));
    }
}
