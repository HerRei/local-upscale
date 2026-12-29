use super::*;
use proptest::prelude::*;

fn write_test_engine_meta(next_root: &Path, id: &str) {
    write_engine_meta(
        next_root,
        &EngineMeta {
            id: id.into(),
            backend: "cpu".into(),
            os: std::env::consts::OS.into(),
            arch: std::env::consts::ARCH.into(),
            protocol_version: PROTOCOL_VERSION,
            handshake_passed: true,
            verified_install: true,
            version: String::new(),
            files: test_engine_files(next_root, id),
        },
    )
    .unwrap();
    crate::engine_files::test_signing::write_list_for_installed(next_root, id);
}

fn arbitrary_json() -> impl Strategy<Value = serde_json::Value> {
    let leaf = prop_oneof![
        Just(serde_json::Value::Null),
        any::<bool>().prop_map(serde_json::Value::from),
        any::<i64>().prop_map(serde_json::Value::from),
        ".*".prop_map(serde_json::Value::from),
    ];
    leaf.prop_recursive(3, 32, 5, |inner| {
        prop_oneof![
            prop::collection::vec(inner.clone(), 0..5).prop_map(serde_json::Value::Array),
            prop::collection::btree_map(".*", inner, 0..5)
                .prop_map(|fields| { serde_json::Value::Object(fields.into_iter().collect()) }),
        ]
    })
}

proptest! {
    #![proptest_config(ProptestConfig { cases: 64, rng_seed: proptest::test_runner::RngSeed::Fixed(0x038), .. ProptestConfig::default() })]

    #[test]
    fn arbitrary_json_never_panics(bytes in prop::collection::vec(any::<u8>(), 0..4096)) {
        let result = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
            let _ = serde_json::from_slice::<ReleaseContract>(&bytes);
            let _ = serde_json::from_slice::<ReleaseStatement>(&bytes);
        }));
        prop_assert!(result.is_ok());
    }

    #[test]
    fn generated_json_values_never_panic(value in arbitrary_json()) {
        let bytes = serde_json::to_vec(&value).unwrap();
        let result = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
            let _ = serde_json::from_slice::<ReleaseContract>(&bytes);
            let _ = serde_json::from_slice::<ReleaseStatement>(&bytes);
        }));
        prop_assert!(result.is_ok());
    }

    #[test]
    fn changing_any_signed_release_field_is_rejected(field in 0u8..10) {
        let (mut config, mut contract) = statement_contract();
        let mut target = "linux-x86_64-rocm-native".to_owned();
        let mut channel = "beta".to_owned();
        let mut version = "0.3.7-beta".to_owned();
        match field {
            0 => version = "0.3.8-beta".into(),
            1 => channel = "stable".into(),
            2 => target = "linux-x86_64-cuda-native".into(),
            3 => config.backend = "cuda".into(),
            4 => config.kind = "portable".into(),
            5 => contract.protocol += 1,
            6 => contract.engine_id.push('x'),
            7 => contract.sha256 = "f".repeat(64),
            8 => contract.unpacked_size += 1,
            _ => contract.engine.as_mut().unwrap().manifest.sha256 = "f".repeat(64),
        }
        prop_assert!(validate_contract(&config, &channel, &version, &contract).is_err()
            || verify_statement(
                &config, &target, &channel, &version, "0.3.6-beta", &contract
            ).is_err());
    }

    #[test]
    fn mutating_any_signed_statement_field_is_rejected(field in 0u8..12) {
        let (config, mut contract) = statement_contract();
        let bytes = base64::engine::general_purpose::STANDARD
            .decode(&contract.statement_v2)
            .unwrap();
        let mut statement: serde_json::Value = serde_json::from_slice(&bytes).unwrap();
        let field = match field {
            0 => "schema_version",
            1 => "version",
            2 => "channel",
            3 => "target",
            4 => "backend",
            5 => "kind",
            6 => "protocol",
            7 => "engine_id",
            8 => "sha256",
            9 => "engine_manifest",
            10 => "size",
            _ => "unpacked_size",
        };
        statement[field] = match field {
            "schema_version" | "protocol" | "size" | "unpacked_size" => serde_json::json!(0),
            "engine_manifest" => serde_json::Value::Null,
            _ => serde_json::json!("mutated"),
        };
        contract.statement_v2 = base64::engine::general_purpose::STANDARD
            .encode(serde_json::to_vec(&statement).unwrap());
        prop_assert!(verify_statement(
            &config,
            "linux-x86_64-rocm-native",
            "beta",
            "0.3.7-beta",
            "0.3.6-beta",
            &contract,
        ).is_err());
    }

    #[test]
    fn release_versions_follow_semver_precedence(
        major in 0u32..5,
        minor in 0u32..20,
        patch in 0u32..20,
        prerelease in prop::sample::select(vec!["", "-alpha", "-beta", "-beta.1", "-rc.1"]),
    ) {
        let (config, contract) = statement_contract();
        let installed = format!("{major}.{minor}.{patch}{prerelease}");
        let expected = semver::Version::parse("0.3.7-beta").unwrap()
            > semver::Version::parse(&installed).unwrap();
        prop_assert_eq!(
            verify_statement(
                &config, "linux-x86_64-rocm-native", "beta", "0.3.7-beta", &installed, &contract
            ).is_ok(),
            expected,
        );
    }
}

#[test]
fn store_install_ignores_a_previous_direct_install_engine() {
    let root = tempfile::tempdir().unwrap();
    let paths = crate::paths::AppPaths::under(root.path());
    let engine = paths
        .next_root
        .join("engines/previous/engine")
        .join(if cfg!(windows) {
            "localsr-worker.exe"
        } else {
            "localsr-worker"
        });
    fs::create_dir_all(engine.parent().unwrap()).unwrap();
    fs::write(&engine, b"previous engine").unwrap();
    write_test_engine_meta(&paths.next_root, "previous");
    fs::write(paths.next_root.join("active-engine.txt"), b"previous").unwrap();
    assert_eq!(
        active_engine_for_distribution(&paths, false, "previous"),
        Some(engine.clone())
    );
    assert_eq!(
        active_engine_for_distribution(&paths, true, "previous"),
        None
    );
    assert_eq!(fs::read(engine).unwrap(), b"previous engine");
}

#[test]
fn installed_engine_requires_valid_handshake_metadata_for_every_host() {
    let root = tempfile::tempdir().unwrap();
    let paths = crate::paths::AppPaths::under(root.path());
    let id = "macos-arm64-mps-old";
    let engine = paths
        .next_root
        .join("engines")
        .join(id)
        .join("engine")
        .join(worker_executable_name());
    fs::create_dir_all(engine.parent().unwrap()).unwrap();
    fs::write(&engine, b"old engine").unwrap();
    fs::write(paths.next_root.join("active-engine.txt"), id).unwrap();
    for bundled_id in ["macos-arm64-mps-new", id, ""] {
        assert_eq!(
            active_engine_for_distribution(&paths, false, bundled_id),
            None
        );
    }
    write_engine_meta(
        &paths.next_root,
        &EngineMeta {
            id: id.into(),
            backend: "mps".into(),
            os: std::env::consts::OS.into(),
            arch: std::env::consts::ARCH.into(),
            protocol_version: PROTOCOL_VERSION,
            handshake_passed: true,
            verified_install: true,
            version: String::new(),
            files: test_engine_files(&paths.next_root, id),
        },
    )
    .unwrap();
    // meta.json alone does not vouch for the files: the release-signed list does.
    for bundled_id in ["macos-arm64-mps-new", id, ""] {
        assert_eq!(
            active_engine_for_distribution(&paths, false, bundled_id),
            None
        );
    }
    crate::engine_files::test_signing::write_list_for_installed(&paths.next_root, id);
    for bundled_id in ["macos-arm64-mps-new", id, ""] {
        assert_eq!(
            active_engine_for_distribution(&paths, false, bundled_id),
            Some(engine.clone())
        );
    }
}

#[test]
fn a_host_without_an_engine_id_runs_the_engine_it_ships_before_an_installed_one() {
    let shipped = Some(PathBuf::from("/app/engine/localsr-worker"));
    let installed = Some(PathBuf::from("/data/engines/old/engine/localsr-worker"));
    assert_eq!(
        choose_engine("", shipped.clone(), installed.clone()),
        shipped
    );
    assert_eq!(choose_engine("", None, installed.clone()), installed);
    assert_eq!(choose_engine("", shipped.clone(), None), shipped);
    assert_eq!(choose_engine("", None, None), None);
    // A host built for an engine id keeps running the installed engine of that id.
    assert_eq!(
        choose_engine("macos-arm64-mps-new", shipped.clone(), installed.clone()),
        installed
    );
    assert_eq!(
        choose_engine("macos-arm64-mps-new", shipped.clone(), None),
        shipped
    );
}

#[test]
fn usage_ping_carries_only_valid_version_target_and_channel() {
    let url = super::usage_ping_url(
        "https://stats.example/ping/update-check?old=1",
        "0.1.1-beta",
        "darwin-aarch64-mps-native",
        "beta",
    )
    .unwrap();
    assert_eq!(
        url.as_str(),
        "https://stats.example/ping/update-check?v=0.1.1-beta&t=darwin-aarch64-mps-native&c=beta"
    );
    assert!(super::usage_ping_url("http://stats.example/p", "1.0", "t", "beta").is_none());
    assert!(super::usage_ping_url(super::USAGE_PING, "1.0 x", "t", "beta").is_none());
    assert!(super::usage_ping_url(super::USAGE_PING, "1.0", "", "beta").is_none());
    assert!(super::usage_ping_url(super::USAGE_PING, &"1".repeat(81), "t", "beta").is_none());
}

fn fixture() -> (Vec<u8>, DownloadFile, UpdateConfig) {
    let value: serde_json::Value =
        serde_json::from_str(include_str!("../../tests/fixtures/update-signature.json")).unwrap();
    let data = value["data"].as_str().unwrap().as_bytes().to_vec();
    let file = DownloadFile {
        name: "app.update".into(),
        url: "https://example.test/update".into(),
        size: data.len() as u64,
        sha256: value["sha256"].as_str().unwrap().into(),
        signature: value["signature"].as_str().unwrap().into(),
    };
    let config = UpdateConfig {
        public_key: value["public_key"].as_str().unwrap().into(),
        feed: "http://127.0.0.1:1".into(),
        backend: "rocm".into(),
        engine_id: "abc".into(),
        kind: "portable".into(),
    };
    (data, file, config)
}
#[test]
fn insufficient_space_stops_before_installation() {
    assert!(require_space(1024, 1025).is_err());
    assert!(require_space(1025, 1025).is_ok());
}
#[test]
fn signed_artifact_rejects_corruption_even_with_a_recomputed_hash() {
    let (mut bytes, mut file, config) = fixture();
    let root = tempfile::tempdir().unwrap();
    let path = root.path().join(&file.name);
    fs::write(&path, &bytes).unwrap();
    verify_file(&path, &file, &config.public_key).unwrap();
    bytes[0] ^= 1;
    fs::write(&path, &bytes).unwrap();
    assert!(verify_file(&path, &file, &config.public_key).is_err());
    file.sha256 = Sha256::digest(&bytes)
        .iter()
        .map(|b| format!("{b:02x}"))
        .collect();
    assert!(verify_file(&path, &file, &config.public_key)
        .unwrap_err()
        .to_string()
        .contains("signature"));
    fs::write(&path, &bytes[..2]).unwrap();
    assert!(verify_file(&path, &file, &config.public_key).is_err());
}
#[test]
fn release_contract_separates_channels_backends_and_engine_versions() {
    let (_, file, config) = fixture();
    let mut contract = ReleaseContract {
        channel: "beta".into(),
        backend: "rocm".into(),
        kind: "portable".into(),
        protocol: PROTOCOL_VERSION,
        engine_id: "abc".into(),
        size: file.size,
        unpacked_size: 1024,
        sha256: file.sha256,
        parts: Vec::new(),
        statement_v2: String::new(),
        statement_v2_signature: String::new(),
        engine: None,
        app_chunks: None,
        app_packs: Vec::new(),
        mlx_component: None,
    };
    validate_contract(&config, "beta", "0.0.13-beta.1", &contract).unwrap();
    assert!(validate_contract(&config, "stable", "0.0.13-beta.1", &contract).is_err());
    contract.backend = "cuda".into();
    assert!(validate_contract(&config, "beta", "0.0.13-beta.1", &contract).is_err());
    contract.backend = "rocm".into();
    contract.protocol += 1;
    assert!(validate_contract(&config, "beta", "0.0.13-beta.1", &contract).is_err());
    contract.protocol = PROTOCOL_VERSION;
    contract.engine_id = "different".into();
    assert!(validate_contract(&config, "beta", "0.0.13-beta.1", &contract).is_err());
}
#[test]
fn interrupted_and_cancelled_downloads_never_become_installable() {
    for cancel_requested in [false, true] {
        let (bytes, mut file, config) = fixture();
        let root = tempfile::tempdir().unwrap();
        let listener = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
        file.url = format!("http://{}/app", listener.local_addr().unwrap());
        let length = bytes.len();
        listener.set_nonblocking(true).unwrap();
        let done = Arc::new(AtomicBool::new(false));
        let server_done = Arc::clone(&done);
        let server = std::thread::spawn(move || {
            let start = std::time::Instant::now();
            let mut socket = loop {
                if server_done.load(Ordering::SeqCst) {
                    return;
                }
                match listener.accept() {
                    Ok((socket, _)) => break socket,
                    Err(error) if error.kind() == std::io::ErrorKind::WouldBlock => {
                        if start.elapsed() > Duration::from_secs(2) {
                            return;
                        }
                        std::thread::sleep(Duration::from_millis(5));
                    }
                    Err(error) => panic!("{error}"),
                }
            };
            let mut request = [0; 2048];
            let _ = socket.read(&mut request);
            write!(
                socket,
                "HTTP/1.1 200 OK\r\nContent-Length: {length}\r\n\r\n"
            )
            .unwrap();
            let _ = socket.write_all(&bytes[..2]);
        });
        let cancel = AtomicBool::new(cancel_requested);
        let result = tauri::async_runtime::block_on(download_file(
            &file,
            root.path(),
            &config,
            &cancel,
            &mut |_| {},
        ));
        done.store(true, Ordering::SeqCst);
        assert!(result.is_err());
        assert!(!root.path().join(&file.name).exists());
        assert!(!root.path().join(format!("{}.partial", file.name)).exists());
        server.join().unwrap();
    }
}

#[test]
fn every_edition_looks_up_its_own_feed_entry() {
    assert_eq!(
        platform_key("macos", "aarch64", "mps", "native"),
        "darwin-aarch64-mps-native"
    );
    assert_eq!(
        platform_key("windows", "x86_64", "cuda", "native"),
        "windows-x86_64-cuda-native"
    );
    assert_eq!(
        platform_key("windows", "x86_64", "directml", "native"),
        "windows-x86_64-directml-native"
    );
    assert_eq!(
        platform_key("linux", "x86_64", "rocm", "native"),
        "linux-x86_64-rocm-native"
    );
    assert_eq!(
        platform_key("linux", "x86_64", "cpu", "portable"),
        "linux-x86_64-cpu-portable"
    );
    let (_, _, config) = fixture();
    assert_eq!(
        config.target(),
        platform_key(
            std::env::consts::OS,
            std::env::consts::ARCH,
            "rocm",
            "portable"
        )
    );
}

fn configured(public_key: &str, backend: &str) -> UpdateConfig {
    UpdateConfig {
        public_key: public_key.into(),
        feed: "https://localsr.com/updates".into(),
        backend: backend.into(),
        engine_id: "windows-x86_64-cuda-0123456789ab".into(),
        kind: "native".into(),
    }
}

#[test]
fn a_windows_or_linux_build_with_its_identity_checks_its_feed() {
    // checks_for_updates() is this with the compiled identity: true means the launch
    // check, the anonymous count and both menu switches exist.
    assert!(checks_feed(&configured("KEY", "cuda"), false));
    assert!(!checks_feed(&configured("", "cuda"), false));
    assert!(!checks_feed(&configured("KEY", ""), false));
    let mut no_engine = configured("KEY", "cuda");
    no_engine.engine_id.clear();
    assert!(!checks_feed(&no_engine, false));
    // Store builds update through the Store.
    assert!(!checks_feed(&configured("KEY", "cuda"), true));
}

#[test]
fn the_installed_smoke_report_states_the_compiled_update_identity() {
    let config = configured("KEY", "cuda");
    assert_eq!(
        identity(&config, false),
        serde_json::json!({
            "enabled": true,
            "target": config.target(),
            "backend": "cuda",
            "kind": "native",
            "engine_id": "windows-x86_64-cuda-0123456789ab",
        })
    );
    assert_eq!(identity(&config, true)["enabled"], false);
    assert_eq!(identity(&configured("", "cuda"), false)["enabled"], false);
}

fn part(name: &str, size: u64) -> DownloadFile {
    DownloadFile {
        name: name.into(),
        url: format!("https://example.test/{name}"),
        size,
        sha256: "a".repeat(64),
        signature: "signature".into(),
    }
}

#[test]
fn a_split_package_must_add_up_and_keep_every_part_below_the_file_limit() {
    let (_, file, config) = fixture();
    let gib = 1024u64.pow(3);
    let mut contract = ReleaseContract {
        channel: "beta".into(),
        backend: "rocm".into(),
        kind: "portable".into(),
        protocol: PROTOCOL_VERSION,
        engine_id: "abc".into(),
        size: 3 * gib,
        unpacked_size: 4 * gib,
        sha256: file.sha256,
        parts: vec![
            part("a.AppImage.part-0001", 2 * gib - 1),
            part("a.AppImage.part-0002", gib + 1),
        ],
        statement_v2: String::new(),
        statement_v2_signature: String::new(),
        engine: None,
        app_chunks: None,
        app_packs: Vec::new(),
        mlx_component: None,
    };
    validate_contract(&config, "beta", "0.3.7-beta", &contract).unwrap();
    contract.parts[1].size -= 1;
    assert!(validate_contract(&config, "beta", "0.3.7-beta", &contract).is_err());
    contract.parts = vec![
        part("a.AppImage.part-0001", 2 * gib),
        part("a.AppImage.part-0002", gib),
    ];
    assert!(validate_contract(&config, "beta", "0.3.7-beta", &contract).is_err());
    for names in [
        ["a.part-0001", "a.part-0001"],
        ["application.update", "a.part-0002"],
        ["../a.part-0001", "a.part-0002"],
    ] {
        contract.parts = vec![part(names[0], 2 * gib - 1), part(names[1], gib + 1)];
        assert!(validate_contract(&config, "beta", "0.3.7-beta", &contract).is_err());
    }
    contract.parts = vec![part("a.part-0001", 3 * gib)];
    assert!(validate_contract(&config, "beta", "0.3.7-beta", &contract).is_err());
    contract.parts = (0..65)
        .map(|index| part(&format!("a.part-{index:04}"), 1))
        .collect();
    contract.size = 65;
    assert!(validate_contract(&config, "beta", "0.3.7-beta", &contract).is_err());
}

/// Two signed parts and the signed whole file they join to, with a disposable key.
fn split_fixture() -> (UpdateConfig, DownloadFile, Vec<DownloadFile>, Vec<Vec<u8>>) {
    let value: serde_json::Value =
        serde_json::from_str(include_str!("../../tests/fixtures/update-parts.json")).unwrap();
    let file = |item: &serde_json::Value, name: &str| {
        let data = item["data"].as_str().unwrap().as_bytes().to_vec();
        (
            DownloadFile {
                name: name.into(),
                url: format!("https://example.test/{name}"),
                size: data.len() as u64,
                sha256: item["sha256"].as_str().unwrap().into(),
                signature: item["signature"].as_str().unwrap().into(),
            },
            data,
        )
    };
    let (whole, _) = file(&value["whole"], "application.update");
    let mut parts = Vec::new();
    let mut data = Vec::new();
    for (index, item) in value["parts"].as_array().unwrap().iter().enumerate() {
        let (part, bytes) = file(item, &format!("LocalSR.AppImage.part-{:04}", index + 1));
        parts.push(part);
        data.push(bytes);
    }
    let config = UpdateConfig {
        public_key: value["public_key"].as_str().unwrap().into(),
        feed: "http://127.0.0.1:1".into(),
        backend: "rocm".into(),
        engine_id: "linux-x86_64-rocm-0123456789ab".into(),
        kind: "native".into(),
    };
    (config, whole, parts, data)
}

#[test]
fn a_split_package_is_joined_and_verified_as_one_signed_file() {
    let (config, whole, parts, data) = split_fixture();
    let root = tempfile::tempdir().unwrap();
    for (part, bytes) in parts.iter().zip(&data) {
        fs::write(root.path().join(&part.name), bytes).unwrap();
    }
    join_parts(&parts, root.path(), &whole, &config.public_key).unwrap();
    let joined = root.path().join(&whole.name);
    assert_eq!(fs::read(&joined).unwrap(), data.concat());
    verify_file(&joined, &whole, &config.public_key).unwrap();
    for part in &parts {
        assert!(!root.path().join(&part.name).exists());
    }

    // Parts in the wrong order are each intact, but never become an installable file.
    let root = tempfile::tempdir().unwrap();
    for (part, bytes) in parts.iter().zip(data.iter().rev()) {
        fs::write(root.path().join(&part.name), bytes).unwrap();
    }
    assert!(join_parts(&parts, root.path(), &whole, &config.public_key).is_err());
    assert!(!root.path().join(&whole.name).exists());
    assert!(!root.path().join(format!("{}.partial", whole.name)).exists());
}

/// Serve each named file once over plain HTTP on the loopback interface.
fn serve(files: Vec<(String, Vec<u8>)>) -> (String, std::thread::JoinHandle<()>) {
    let listener = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
    let base = format!("http://{}", listener.local_addr().unwrap());
    let server = std::thread::spawn(move || {
        for _ in 0..files.len() {
            let (mut socket, _) = listener.accept().unwrap();
            let mut request = Vec::new();
            let mut buffer = [0; 1024];
            while !request.windows(4).any(|bytes| bytes == b"\r\n\r\n") {
                let count = socket.read(&mut buffer).unwrap();
                assert!(count > 0);
                request.extend_from_slice(&buffer[..count]);
            }
            let line = String::from_utf8_lossy(&request);
            let path = line
                .split_whitespace()
                .nth(1)
                .unwrap()
                .trim_start_matches('/');
            let (_, body) = files.iter().find(|(name, _)| name == path).unwrap();
            write!(
                socket,
                "HTTP/1.1 200 OK\r\nContent-Length: {}\r\nConnection: close\r\n\r\n",
                body.len()
            )
            .unwrap();
            socket.write_all(body).unwrap();
        }
    });
    (base, server)
}

#[test]
fn a_split_package_downloads_its_parts_and_is_reused_once_joined() {
    let (config, whole, mut parts, data) = split_fixture();
    let (base, server) = serve(
        parts
            .iter()
            .zip(&data)
            .map(|(part, bytes)| (part.name.clone(), bytes.clone()))
            .collect(),
    );
    for part in &mut parts {
        part.url = format!("{base}/{}", part.name);
    }
    let root = tempfile::tempdir().unwrap();
    let cancel = AtomicBool::new(false);
    let mut downloaded = 0;
    tauri::async_runtime::block_on(download_application(
        &whole,
        &parts,
        root.path(),
        &config,
        &cancel,
        &mut |bytes| downloaded += bytes,
    ))
    .unwrap();
    server.join().unwrap();
    assert_eq!(downloaded, whole.size);
    verify_file(&root.path().join(&whole.name), &whole, &config.public_key).unwrap();
    // A later download after another check needs no network: the joined file verifies.
    downloaded = 0;
    tauri::async_runtime::block_on(download_application(
        &whole,
        &parts,
        root.path(),
        &config,
        &cancel,
        &mut |bytes| downloaded += bytes,
    ))
    .unwrap();
    assert_eq!(downloaded, whole.size);
}

/// A package, an engine package and the signed release statement that binds them,
/// signed with a disposable key.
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

fn signed_package() -> (Vec<u8>, DownloadFile, String) {
    let value = release_fixture();
    let data = value["package"]["data"]
        .as_str()
        .unwrap()
        .as_bytes()
        .to_vec();
    let file = DownloadFile {
        name: APPLICATION_FILE.into(),
        url: "https://example.test/package".into(),
        size: data.len() as u64,
        sha256: value["package"]["sha256"].as_str().unwrap().into(),
        signature: value["package"]["signature"].as_str().unwrap().into(),
    };
    (data, file, value["public_key"].as_str().unwrap().into())
}

#[cfg(unix)]
const OLD_IMAGE: &[u8] = b"#!/bin/sh\nprintf '0.3.6-beta\\n'\n";

#[cfg(unix)]
struct SwapFixture {
    root: tempfile::TempDir,
    applications: PathBuf,
    appimage: PathBuf,
    update: PathBuf,
    journal: PathBuf,
    file: DownloadFile,
    public_key: String,
    data: Vec<u8>,
}

#[cfg(unix)]
impl SwapFixture {
    fn new() -> Self {
        use std::os::unix::fs::PermissionsExt;
        let (data, file, public_key) = signed_package();
        let root = tempfile::tempdir().unwrap();
        let applications = root.path().join("Applications");
        let updates = root.path().join("updates");
        fs::create_dir_all(&applications).unwrap();
        fs::create_dir_all(&updates).unwrap();
        let appimage = applications.join("LocalSR.AppImage");
        fs::write(&appimage, OLD_IMAGE).unwrap();
        fs::set_permissions(&appimage, fs::Permissions::from_mode(0o755)).unwrap();
        let update = updates.join(APPLICATION_FILE);
        fs::write(&update, &data).unwrap();
        fs::set_permissions(&update, fs::Permissions::from_mode(0o600)).unwrap();
        let journal = root.path().join("swap-journal.json");
        Self {
            root,
            applications,
            appimage,
            update,
            journal,
            file,
            public_key,
            data,
        }
    }
    fn replace(&self, smoke: impl Fn(&Path) -> AppResult<()>) -> AppResult<()> {
        replace_appimage(
            &self.appimage,
            &self.update,
            &self.file,
            &self.public_key,
            &self.journal,
            "0.3.7-beta",
            smoke,
        )
    }
    fn leftovers(&self) -> Vec<String> {
        fs::read_dir(&self.applications)
            .unwrap()
            .map(|entry| entry.unwrap().file_name().into_string().unwrap())
            .filter(|name| name != "LocalSR.AppImage")
            .collect()
    }
}

#[cfg(unix)]
#[test]
fn an_appimage_update_swaps_the_image_and_restores_it_when_the_new_one_fails() {
    use std::os::unix::fs::PermissionsExt;
    let swap = SwapFixture::new();
    let failed = swap.replace(|path| {
        assert_eq!(fs::read(path).unwrap(), swap.data);
        Err(AppError::Worker("startup failed".into()))
    });
    assert!(failed.is_err());
    assert_eq!(fs::read(&swap.appimage).unwrap(), OLD_IMAGE);
    assert!(swap.leftovers().is_empty(), "{:?}", swap.leftovers());
    assert!(!swap.journal.exists());

    swap.replace(|path| {
        // The new image runs its startup check with the old image's permissions.
        assert_eq!(
            fs::metadata(path).unwrap().permissions().mode() & 0o777,
            0o755
        );
        Ok(())
    })
    .unwrap();
    assert_eq!(fs::read(&swap.appimage).unwrap(), swap.data);
    assert!(swap.leftovers().is_empty(), "{:?}", swap.leftovers());
    assert!(!swap.journal.exists());
}

#[cfg(unix)]
#[test]
fn a_surviving_old_process_cannot_downgrade_the_installed_appimage() {
    let swap = SwapFixture::new();
    let newer = b"#!/bin/sh\nprintf '0.4.0\\n'\n";
    fs::write(&swap.appimage, newer).unwrap();
    assert!(swap.replace(|_| Ok(())).is_err());
    assert_eq!(fs::read(&swap.appimage).unwrap(), newer);
    assert!(swap.leftovers().is_empty());
    assert!(!swap.journal.exists());
}

// the bytes installed are the bytes verified, also when the download
// is replaced after the first verification.
#[cfg(unix)]
#[test]
fn an_appimage_update_verifies_the_copy_it_installs() {
    let swap = SwapFixture::new();
    fs::write(&swap.update, b"unsigned bytes swapped in after the check").unwrap();
    let result = swap.replace(|_| panic!("an unverified image must never run"));
    assert!(result.unwrap_err().to_string().contains("verification"));
    assert_eq!(fs::read(&swap.appimage).unwrap(), OLD_IMAGE);
    assert!(swap.leftovers().is_empty(), "{:?}", swap.leftovers());
}

#[test]
fn windows_and_macos_install_the_bytes_they_verified() {
    let (data, file, public_key) = signed_package();
    let root = tempfile::tempdir().unwrap();
    let path = root.path().join(APPLICATION_FILE);
    fs::write(&path, &data).unwrap();
    assert_eq!(read_verified(&path, &file, &public_key).unwrap(), data);
    fs::write(&path, b"swapped after the download was verified").unwrap();
    assert!(read_verified(&path, &file, &public_key).is_err());
}

fn engine_fixture_from(
    value: &serde_json::Value,
    id: &str,
    directory: &Path,
) -> (EngineUpdate, String) {
    let engine = &value["engine"];
    let manifest = engine["manifest"].as_str().unwrap();
    fs::write(directory.join("engine-payload.json"), manifest).unwrap();
    let mut parts = Vec::new();
    for part in engine["parts"].as_array().unwrap() {
        let name = part["name"].as_str().unwrap();
        let bytes = base64::engine::general_purpose::STANDARD
            .decode(part["data"].as_str().unwrap())
            .unwrap();
        fs::write(directory.join(name), &bytes).unwrap();
        parts.push(DownloadFile {
            name: name.into(),
            url: format!("https://example.test/{name}"),
            size: bytes.len() as u64,
            sha256: part["sha256"].as_str().unwrap().into(),
            signature: part["signature"].as_str().unwrap().into(),
        });
    }
    let files = Some(crate::engine_files::test_signing::package_list(
        directory,
        manifest.as_bytes(),
        id,
        "engine-files.json",
    ));
    let update = EngineUpdate {
        id: id.into(),
        manifest: DownloadFile {
            name: "engine-payload.json".into(),
            url: "https://example.test/engine-payload.json".into(),
            size: manifest.len() as u64,
            sha256: engine["manifest_sha256"].as_str().unwrap().into(),
            signature: engine["manifest_signature"].as_str().unwrap().into(),
        },
        parts,
        files,
        chunks: None,
        packs: Vec::new(),
    };
    (update, value["public_key"].as_str().unwrap().into())
}

fn engine_fixture(directory: &Path) -> (EngineUpdate, String) {
    let value = host_release_fixture();
    let id = if cfg!(windows) {
        "windows-x86_64-cuda-0123456789ab"
    } else {
        "linux-x86_64-rocm-0123456789ab"
    };
    engine_fixture_from(&value, id, directory)
}

#[test]
fn an_engine_package_is_installed_from_the_manifest_bytes_that_were_verified() {
    let root = tempfile::tempdir().unwrap();
    let (engine, public_key) = engine_fixture(root.path());
    let destination = root.path().join("engines/new/engine");
    fs::create_dir_all(destination.parent().unwrap()).unwrap();
    install_engine_package(root.path(), &engine, &public_key, &destination).unwrap();
    assert_eq!(
        fs::read(destination.join(worker_executable_name())).unwrap(),
        b"worker"
    );

    // A manifest swapped in after the download is never parsed.
    let root = tempfile::tempdir().unwrap();
    let (engine, public_key) = engine_fixture(root.path());
    let manifest = root.path().join("engine-payload.json");
    let swapped = fs::read_to_string(&manifest)
        .unwrap()
        .replace("\"file_count\": 2", "\"file_count\": 1");
    fs::write(&manifest, swapped).unwrap();
    let destination = root.path().join("engines/new/engine");
    fs::create_dir_all(destination.parent().unwrap()).unwrap();
    assert!(install_engine_package(root.path(), &engine, &public_key, &destination).is_err());
    assert!(!destination.exists());
}

#[test]
fn an_engine_package_installs_only_with_its_signed_file_list_and_keeps_it() {
    use crate::engine_files::test_signing;
    let install = |engine: &EngineUpdate, directory: &Path, public_key: &str| {
        let next_root = directory.join("next");
        fs::create_dir_all(&next_root).unwrap();
        stage_verified_engine(
            &next_root,
            &engine.id,
            directory,
            engine,
            public_key,
            std::env::consts::OS,
            std::env::consts::ARCH,
            |_| Ok(()),
        )
        .map(|staged| {
            let swap = staged.publish(None, None).unwrap();
            drop(swap);
            next_root.join("engines").join(&engine.id)
        })
    };

    // Installed with its list, which later checks read.
    let root = tempfile::tempdir().unwrap();
    let (engine, public_key) = engine_fixture(root.path());
    let installed = install(&engine, root.path(), &public_key).unwrap();
    let os = std::env::consts::OS;
    let arch = std::env::consts::ARCH;
    assert!(matches!(
        crate::engine_files::installed(&installed, &engine.id, os, arch, &public_key),
        crate::engine_files::Installed::Signed(_)
    ));
    assert!(signed_engine_files(&installed, &engine.id, os, arch).is_some());

    // No list in the entry.
    let root = tempfile::tempdir().unwrap();
    let (mut engine, public_key) = engine_fixture(root.path());
    engine.files = None;
    let error = install(&engine, root.path(), &public_key).err().unwrap();
    assert!(error.to_string().contains("no signed file list"), "{error}");

    // A list signed by another key, even with the digest the entry states.
    let root = tempfile::tempdir().unwrap();
    let (mut engine, public_key) = engine_fixture(root.path());
    let listed = engine.files.as_mut().unwrap();
    let bytes = fs::read(root.path().join(&listed.name)).unwrap();
    listed.signature = test_signing::sign_with_another_key(&bytes);
    assert!(install(&engine, root.path(), &public_key).is_err());

    // A signed list for this package that names other file contents.
    let root = tempfile::tempdir().unwrap();
    let (mut engine, public_key) = engine_fixture(root.path());
    let listed = engine.files.as_mut().unwrap();
    let path = root.path().join(&listed.name);
    let mut document: serde_json::Value =
        serde_json::from_slice(&fs::read(&path).unwrap()).unwrap();
    document["files"][0]["sha256"] = serde_json::json!("0".repeat(64));
    let bytes = serde_json::to_vec(&document).unwrap();
    fs::write(&path, &bytes).unwrap();
    listed.size = bytes.len() as u64;
    listed.sha256 = Sha256::digest(&bytes)
        .iter()
        .map(|byte| format!("{byte:02x}"))
        .collect();
    listed.signature = test_signing::sign(&bytes);
    let error = install(&engine, root.path(), &public_key).err().unwrap();
    assert!(error.to_string().contains("signed file list"), "{error}");
    assert!(!root.path().join("next/engines").join(&engine.id).exists());

    // A signed list of another engine id.
    let root = tempfile::tempdir().unwrap();
    let (mut engine, public_key) = engine_fixture(root.path());
    let manifest = fs::read(root.path().join(&engine.manifest.name)).unwrap();
    engine.files = Some(test_signing::package_list(
        root.path(),
        &manifest,
        "linux-x86_64-rocm-another",
        "engine-files.json",
    ));
    assert!(install(&engine, root.path(), &public_key).is_err());
}

// a planted link at a temporary name never redirects a write.
#[cfg(unix)]
#[test]
fn a_planted_partial_link_never_redirects_a_download_or_a_join() {
    let (config, whole, mut parts, data) = split_fixture();
    let (base, server) = serve(
        parts
            .iter()
            .zip(&data)
            .map(|(part, bytes)| (part.name.clone(), bytes.clone()))
            .collect(),
    );
    for part in &mut parts {
        part.url = format!("{base}/{}", part.name);
    }
    let root = tempfile::tempdir().unwrap();
    let victim = root.path().join("LocalSR.AppImage");
    fs::write(&victim, b"working image").unwrap();
    for part in &parts {
        std::os::unix::fs::symlink(&victim, root.path().join(format!("{}.partial", part.name)))
            .unwrap();
    }
    std::os::unix::fs::symlink(&victim, root.path().join(format!("{}.partial", whole.name)))
        .unwrap();
    let cancel = AtomicBool::new(false);
    tauri::async_runtime::block_on(download_application(
        &whole,
        &parts,
        root.path(),
        &config,
        &cancel,
        &mut |_| {},
    ))
    .unwrap();
    server.join().unwrap();
    assert_eq!(fs::read(&victim).unwrap(), b"working image");
    verify_file(&root.path().join(&whole.name), &whole, &config.public_key).unwrap();
}

// a second installation never interleaves with the first.
#[cfg(unix)]
#[test]
fn a_second_appimage_install_waits_for_the_first() {
    use fs2::FileExt;
    let swap = SwapFixture::new();
    let held = fs::File::open(&swap.applications).unwrap();
    held.lock_exclusive().unwrap();
    {
        // Only while this test holds the rival lock: the refused swap took the journal
        // folder's lock for a moment, and a child another test thread forked then keeps it
        // until its exec, so the swap below must keep the usual wait for that.
        let _immediate = update_storage::fault::immediate_lock_check();
        let result = swap.replace(|_| panic!("the swap must not start while another runs"));
        assert!(result.unwrap_err().to_string().contains("Another"));
    }
    assert_eq!(fs::read(&swap.appimage).unwrap(), OLD_IMAGE);
    assert!(swap.leftovers().is_empty(), "{:?}", swap.leftovers());
    assert!(!swap.journal.exists());
    held.unlock().unwrap();
    // A backup an older version left under the fixed name neither blocks nor is touched.
    let stale = swap.applications.join(".LocalSR.AppImage.before-update");
    fs::write(&stale, b"stale").unwrap();
    swap.replace(|_| Ok(())).unwrap();
    assert_eq!(fs::read(&stale).unwrap(), b"stale");
}

// A failure or a crash at any step of the AppImage install (verified staging, backup,
// journal, swap, startup check, clean-up) leaves exactly one working image at its path
// after the next start's recovery: the old one until the new one was accepted.
#[cfg(unix)]
#[test]
fn the_appimage_install_survives_a_failure_or_a_crash_at_every_step() {
    use fault::Mode;
    use std::os::unix::fs::PermissionsExt;
    use update_storage::fault;
    for accept in [true, false] {
        fault::arm(None);
        let steps = {
            let swap = SwapFixture::new();
            let ran = swap.replace(|_| {
                if accept {
                    Ok(())
                } else {
                    Err(AppError::Worker("startup failed".into()))
                }
            });
            assert_eq!(ran.is_ok(), accept);
            fault::seen()
        };
        let accepted_at = steps.iter().position(|step| *step == "backup-remove");
        assert_eq!(accepted_at.is_some(), accept, "{steps:?}");
        let _skip_sync = fault::skip_os_sync();
        for (index, step) in steps.iter().enumerate() {
            for mode in [Mode::Fail, Mode::Crash] {
                let why = format!("{step} #{index} {mode:?} accept={accept}");
                let swap = SwapFixture::new();
                fault::arm(Some((index, mode)));
                let _ = fault::crashed(|| {
                    swap.replace(|_| {
                        if accept {
                            Ok(())
                        } else {
                            Err(AppError::Worker("startup failed".into()))
                        }
                    })
                });
                fault::arm(None);
                fault::recover_swap(&swap.journal)
                    .unwrap_or_else(|error| panic!("{why}: recovery failed: {error}"));
                let kept = accepted_at.is_some_and(|at| index > at);
                let expected = if kept { &swap.data[..] } else { OLD_IMAGE };
                assert_eq!(fs::read(&swap.appimage).unwrap(), expected, "{why}");
                let mode_bits = fs::metadata(&swap.appimage).unwrap().permissions().mode();
                assert_eq!(mode_bits & 0o111, 0o111, "{why}: not executable");
                assert!(!swap.journal.exists(), "{why}: journal left");
                assert!(swap.leftovers().is_empty(), "{why}: {:?}", swap.leftovers());
            }
        }
    }
}

// the working image keeps its name, and an interrupted swap is rolled
// back at the next start.
#[cfg(unix)]
#[test]
fn the_working_image_keeps_its_name_while_the_new_one_is_checked() {
    let swap = SwapFixture::new();
    swap.replace(|path| {
        assert_eq!(path, swap.appimage.as_path());
        // The journal names a backup that still holds the old image.
        let journal: serde_json::Value =
            serde_json::from_slice(&fs::read(&swap.journal).unwrap()).unwrap();
        let backup = PathBuf::from(journal["backup"].as_str().unwrap());
        assert_eq!(fs::read(backup).unwrap(), OLD_IMAGE);
        Err(AppError::Worker("startup failed".into()))
    })
    .unwrap_err();
    assert_eq!(fs::read(&swap.appimage).unwrap(), OLD_IMAGE);
}

#[cfg(unix)]
#[test]
fn an_interrupted_appimage_swap_is_rolled_back_at_the_next_start() {
    let swap = SwapFixture::new();
    let backup = swap
        .applications
        .join(".LocalSR.AppImage.before-update-test");
    let staged = swap.applications.join(".LocalSR.AppImage.update-test");
    let journal = serde_json::json!({
        "current": swap.appimage, "backup": backup, "staged": staged,
    });
    fs::write(&swap.journal, journal.to_string()).unwrap();
    // Killed after the new image took the name, before it was accepted.
    fs::hard_link(&swap.appimage, &backup).unwrap();
    fs::write(&staged, &swap.data).unwrap();
    fs::rename(&staged, &swap.appimage).unwrap();
    assert_eq!(
        update_storage::fault::recover_swap(&swap.journal).unwrap(),
        Some(swap.appimage.clone())
    );
    assert_eq!(fs::read(&swap.appimage).unwrap(), OLD_IMAGE);
    assert!(swap.leftovers().is_empty(), "{:?}", swap.leftovers());
    assert!(!swap.journal.exists());

    // Killed while staging: only the staged copy is removed.
    fs::write(&swap.journal, journal.to_string()).unwrap();
    fs::write(&staged, b"half").unwrap();
    assert_eq!(
        update_storage::fault::recover_swap(&swap.journal).unwrap(),
        None
    );
    assert_eq!(fs::read(&swap.appimage).unwrap(), OLD_IMAGE);
    assert!(swap.leftovers().is_empty(), "{:?}", swap.leftovers());

    // A journal naming files outside the image's folder is refused untouched.
    let outside = swap.root.path().join("other");
    fs::write(&outside, b"other").unwrap();
    let foreign = serde_json::json!({
        "current": swap.appimage, "backup": outside, "staged": staged,
    });
    fs::write(&swap.journal, foreign.to_string()).unwrap();
    assert!(update_storage::fault::recover_swap(&swap.journal).is_err());
    assert_eq!(fs::read(&outside).unwrap(), b"other");
    assert_eq!(fs::read(&swap.appimage).unwrap(), OLD_IMAGE);
}

#[test]
fn only_a_running_appimage_is_replaced() {
    let root = tempfile::tempdir().unwrap();
    let image = root.path().join("LocalSR.AppImage");
    let mount = root.path().join(".mount_LocalSR");
    let executable = mount.join("usr/bin/localsr-next");
    fs::create_dir_all(executable.parent().unwrap()).unwrap();
    fs::write(&image, b"image").unwrap();
    fs::write(&executable, b"host").unwrap();
    let elsewhere = root.path().join("localsr-next");
    fs::write(&elsewhere, b"host").unwrap();
    // The result is the canonical path (macOS temp folders sit behind a /var link).
    assert_eq!(
        running_appimage(Some(image.clone()), Some(mount.clone()), &executable),
        Some(image.canonicalize().unwrap())
    );
    // An APPIMAGE variable alone, a host outside the mount, a relative or missing
    // image: nothing to replace.
    assert_eq!(
        running_appimage(Some(image.clone()), None, &executable),
        None
    );
    assert_eq!(
        running_appimage(Some(image.clone()), Some(mount.clone()), &elsewhere),
        None
    );
    assert_eq!(
        running_appimage(
            Some(PathBuf::from("LocalSR.AppImage")),
            Some(mount.clone()),
            &executable
        ),
        None
    );
    assert_eq!(
        running_appimage(Some(root.path().join("gone")), Some(mount), &executable),
        None
    );
}

#[test]
fn finishing_an_install_records_the_version_and_drops_only_the_downloads() {
    let root = tempfile::tempdir().unwrap();
    let backup = root.path().join("backups/before-install");
    let downloads = root.path().join("updates");
    fs::create_dir_all(&backup).unwrap();
    fs::create_dir_all(&downloads).unwrap();
    fs::write(downloads.join("application.update"), b"installer").unwrap();
    fs::write(backup.join("settings.json"), b"{}").unwrap();
    finish_install(&backup, "0.3.7-beta", &downloads).unwrap();
    assert_eq!(
        fs::read_to_string(backup.join("installed-version.txt")).unwrap(),
        "0.3.7-beta"
    );
    assert!(backup.join("settings.json").is_file());
    assert!(!downloads.exists());
}

// Windows records success only once the new version runs with installer completion evidence.
#[test]
fn a_windows_install_is_confirmed_by_the_version_that_starts_next() {
    let root = tempfile::tempdir().unwrap();
    let next = root.path().join("next");
    let backup = next.join("backups/before-install");
    let downloads = next.join("updates");
    let install_dir = root.path().join("install");
    fs::create_dir_all(&backup).unwrap();
    fs::create_dir_all(&downloads).unwrap();
    fs::create_dir_all(&install_dir).unwrap();
    fs::write(downloads.join(APPLICATION_FILE), b"installer").unwrap();
    record_pending_install(&next, "0.3.7-beta", &downloads, &backup).unwrap();
    // The installer has not run yet: nothing is recorded or removed.
    assert!(downloads.join(APPLICATION_FILE).is_file());
    assert!(!backup.join("installed-version.txt").exists());

    // The old version starts again: the installer failed or was cancelled.
    assert!(!confirm_pending_install_at(
        &next,
        "0.3.6-beta",
        Some(&install_dir)
    ));
    assert!(downloads.join(APPLICATION_FILE).is_file());
    assert!(!backup.join("installed-version.txt").exists());
    assert!(next.join(PENDING_INSTALL).exists());

    // Even for a legacy journal (no attempt_id, e.g. 0.6.4 -> 0.7.0), a partial install
    // without `.update-completed` must not confirm or delete downloads.
    assert!(!confirm_pending_install_at(
        &next,
        "0.3.7-beta",
        Some(&install_dir)
    ));
    assert!(downloads.join(APPLICATION_FILE).is_file());
    assert!(!backup.join("installed-version.txt").exists());

    // Once the installer records `version:<ver>` completion evidence after the pending
    // journal was written, confirmation succeeds.
    fs::write(
        install_dir.join(UPDATE_COMPLETED_MARKER),
        b"version:0.3.7-beta",
    )
    .unwrap();
    assert!(confirm_pending_install_at(
        &next,
        "0.3.7-beta",
        Some(&install_dir)
    ));
    assert_eq!(
        fs::read_to_string(backup.join("installed-version.txt")).unwrap(),
        "0.3.7-beta"
    );
    assert!(!downloads.exists());
    assert!(!confirm_pending_install_at(
        &next,
        "0.3.7-beta",
        Some(&install_dir)
    ));
}

// A crash or a failure at any step of recording or confirming a Windows install
// leaves either a retry (marker and downloads kept) or the confirmed state; the next
// starts always reach the confirmed state once the new version runs.
#[test]
fn every_crash_point_of_the_windows_install_marker_retries_or_confirms() {
    use update_storage::fault::{self, Mode};
    struct Folders {
        _root: tempfile::TempDir,
        next: PathBuf,
        backup: PathBuf,
        downloads: PathBuf,
        install_dir: PathBuf,
    }
    let folders = || {
        let root = tempfile::tempdir().unwrap();
        let next = root.path().join("next");
        let backup = next.join("backups/before-install");
        let downloads = next.join("updates");
        let install_dir = root.path().join("install");
        fs::create_dir_all(&backup).unwrap();
        fs::create_dir_all(&downloads).unwrap();
        fs::create_dir_all(&install_dir).unwrap();
        fs::write(downloads.join(APPLICATION_FILE), b"installer").unwrap();
        Folders {
            _root: root,
            next,
            backup,
            downloads,
            install_dir,
        }
    };
    let record = |f: &Folders| {
        record_pending_install(&f.next, "0.3.8-beta", &f.downloads, &f.backup)?;
        fs::write(
            f.install_dir.join(UPDATE_COMPLETED_MARKER),
            b"version:0.3.8-beta",
        )?;
        Ok::<(), AppError>(())
    };
    let confirmed = |f: &Folders| {
        fs::read_to_string(f.backup.join("installed-version.txt")).ok() == Some("0.3.8-beta".into())
            && !f.downloads.exists()
            && !f.next.join(PENDING_INSTALL).exists()
    };
    let retry = |f: &Folders| {
        f.downloads.join(APPLICATION_FILE).is_file()
            && !f.backup.join("installed-version.txt").exists()
    };
    let stray = |f: &Folders| {
        fs::read_dir(&f.next)
            .unwrap()
            .map(|e| e.unwrap().file_name().into_string().unwrap())
            .filter(|name| name != "backups" && name != "updates" && name != PENDING_INSTALL)
            .collect::<Vec<_>>()
    };

    // Record, then confirm: the steps of a whole successful install.
    let whole = folders();
    fault::arm(None);
    record(&whole).unwrap();
    assert!(confirm_pending_install_at(
        &whole.next,
        "0.3.8-beta",
        Some(&whole.install_dir)
    ));
    let steps = fault::seen();
    for expected in [
        "atomic-rename",
        "confirm-version",
        "confirm-downloads",
        "confirm-marker",
    ] {
        assert!(steps.contains(&expected), "{steps:?} lacks {expected}");
    }
    assert!(confirmed(&whole));
    for (index, step) in steps.iter().enumerate() {
        for mode in [Mode::Fail, Mode::Crash] {
            let why = format!("{step} #{index} {mode:?}");
            let f = folders();
            fault::arm(Some((index, mode)));
            let _ = fault::crashed(|| {
                let recorded = record(&f);
                if recorded.is_ok() {
                    // The old version is still running: the installer did not finish.
                    assert!(!confirm_pending_install_at(
                        &f.next,
                        "0.3.7-beta",
                        Some(&f.install_dir)
                    ));
                    confirm_pending_install_at(&f.next, "0.3.8-beta", Some(&f.install_dir));
                }
            });
            fault::arm(None);
            let marker = f.next.join(PENDING_INSTALL);
            if confirmed(&f) {
                // Nothing left to do.
            } else if marker.exists() {
                // A marker is always a whole, valid one.
                assert!(
                    serde_json::from_slice::<PendingInstall>(&fs::read(&marker).unwrap()).is_ok(),
                    "{why}"
                );
                // The downloads may already be gone: confirming again is harmless.
            } else {
                // Recording never finished: the downloads wait for another try.
                assert!(retry(&f), "{why}: neither a retry nor confirmed");
            }
            // The old version starts again, then the new one: a retry stays a
            // retry, and the confirmation completes.
            let old_start = confirm_pending_install_at(&f.next, "0.3.7-beta", Some(&f.install_dir));
            assert!(!old_start || confirmed(&f), "{why}");
            if marker.exists() {
                if !f.install_dir.join(UPDATE_COMPLETED_MARKER).exists() {
                    fs::write(
                        f.install_dir.join(UPDATE_COMPLETED_MARKER),
                        b"version:0.3.8-beta",
                    )
                    .unwrap();
                }
                assert!(
                    confirm_pending_install_at(&f.next, "0.3.8-beta", Some(&f.install_dir))
                        || confirmed(&f),
                    "{why}"
                );
                assert!(confirmed(&f), "{why}");
            }
            assert_eq!(stray(&f), Vec::<String>::new(), "{why}");
        }
    }
}

#[test]
fn round2_confirmation_retries_failed_cleanup() {
    let root = tempfile::tempdir().unwrap();
    let next = root.path();
    let backup = next.join("backups/before-install");
    let downloads = next.join("updates");
    let install_dir = next.join("install");
    fs::create_dir_all(&backup).unwrap();
    fs::create_dir_all(&install_dir).unwrap();
    fs::write(&downloads, b"blocks directory removal").unwrap();
    record_pending_install(next, "0.3.7-beta", &downloads, &backup).unwrap();
    fs::write(
        install_dir.join(UPDATE_COMPLETED_MARKER),
        b"version:0.3.7-beta",
    )
    .unwrap();
    assert!(!confirm_pending_install_at(
        next,
        "0.3.7-beta",
        Some(&install_dir)
    ));
    assert!(next.join(PENDING_INSTALL).exists());
    fs::remove_file(&downloads).unwrap();
    fs::create_dir(&downloads).unwrap();
    assert!(confirm_pending_install_at(
        next,
        "0.3.7-beta",
        Some(&install_dir)
    ));
}

#[test]
fn round2_install_space_is_authenticated() {
    let (config, mut contract) = statement_contract();
    contract.unpacked_size = 1;
    assert!(verify_statement(
        &config,
        "linux-x86_64-rocm-native",
        "beta",
        "0.3.7-beta",
        "0.3.6-beta",
        &contract
    )
    .is_err());
}

#[test]
fn round4_a_missing_versioned_engine_is_fetched_again_not_replaced_by_the_bundle() {
    let (mut config, contract) = statement_contract();
    config.engine_id.clone_from(&contract.engine_id);
    let id = contract.engine_id.clone();
    let root = tempfile::tempdir().unwrap();
    let downloads = root.path().join("downloads");
    fs::create_dir_all(&downloads).unwrap();
    let (engine, _) = engine_fixture_from(&host_release_fixture(), &id, &downloads);
    let contract = ReleaseContract {
        engine: Some(EngineUpdate {
            id: id.clone(),
            ..engine
        }),
        ..contract
    };
    // An earlier update delivered this engine; its folder is gone and only an older
    // bundled engine is left, which would pass the handshake.
    fs::write(root.path().join("active-engine.txt"), &id).unwrap();
    assert!(engine_needs_package(root.path(), &config, &id));
    let worker = prepare_update_engine(&config, &contract, &downloads, root.path(), || {
        panic!("the bundled engine must not stand in for the delivered one")
    })
    .unwrap();
    assert_eq!(fs::read(&worker).unwrap(), b"worker");
    assert!(worker.starts_with(root.path().join("engines").join(&id)));
    // An extracted directory without verified metadata is not trusted.
    assert!(engine_needs_package(root.path(), &config, &id));
    write_engine_meta(
        root.path(),
        &EngineMeta {
            id: id.clone(),
            backend: config.backend.clone(),
            os: std::env::consts::OS.into(),
            arch: std::env::consts::ARCH.into(),
            protocol_version: PROTOCOL_VERSION,
            handshake_passed: true,
            verified_install: true,
            version: String::new(),
            files: test_engine_files(root.path(), &id),
        },
    )
    .unwrap();
    assert!(!engine_needs_package(root.path(), &config, &id));
    fs::remove_file(&worker).unwrap();
    fs::remove_file(root.path().join("active-engine.txt")).unwrap();
    assert!(!engine_needs_package(root.path(), &config, &id));
}

#[test]
fn unchanged_engine_does_not_install_or_copy_any_engine_files() {
    let (mut config, contract) = statement_contract();
    config.engine_id.clone_from(&contract.engine_id);
    let root = tempfile::tempdir().unwrap();
    let worker = root.path().join("bundled/localsr-worker");
    assert_eq!(
        prepare_update_engine(
            &config,
            &contract,
            &root.path().join("missing-downloads"),
            root.path(),
            || Ok(worker.clone())
        )
        .unwrap(),
        worker
    );
    assert!(!root.path().join("engines").exists());
    let mut incompatible = contract.clone();
    incompatible.protocol += 1;
    assert!(validate_contract(&config, "beta", "0.3.7-beta", &incompatible).is_err());
}

fn statement_contract() -> (UpdateConfig, ReleaseContract) {
    let value = release_fixture();
    let config = UpdateConfig {
        public_key: value["public_key"].as_str().unwrap().into(),
        feed: "https://localsr.com/updates".into(),
        backend: "rocm".into(),
        engine_id: "linux-x86_64-rocm-old".into(),
        kind: "native".into(),
    };
    let root = tempfile::tempdir().unwrap();
    let (engine, _) = engine_fixture_from(&value, "linux-x86_64-rocm-0123456789ab", root.path());
    let contract = ReleaseContract {
        channel: "beta".into(),
        backend: "rocm".into(),
        kind: "native".into(),
        protocol: PROTOCOL_VERSION,
        engine_id: "linux-x86_64-rocm-0123456789ab".into(),
        size: 21,
        unpacked_size: 1024,
        sha256: value["package"]["sha256"].as_str().unwrap().into(),
        parts: Vec::new(),
        statement_v2: value["statement_v2"].as_str().unwrap().into(),
        statement_v2_signature: value["statement_v2_signature"].as_str().unwrap().into(),
        engine: Some(engine),
        app_chunks: None,
        app_packs: Vec::new(),
        mlx_component: None,
    };
    (config, contract)
}

// the feed's own fields count only when the signed statement says so.
#[test]
fn a_signed_release_statement_binds_what_the_feed_says() {
    let target = "linux-x86_64-rocm-native";
    let check = |config: &UpdateConfig,
                 target: &str,
                 channel: &str,
                 version: &str,
                 installed: &str,
                 contract: &ReleaseContract| {
        verify_statement(config, target, channel, version, installed, contract)
    };
    let (config, contract) = statement_contract();
    check(
        &config,
        target,
        "beta",
        "0.3.7-beta",
        "0.3.6-beta",
        &contract,
    )
    .unwrap();
    // A relabelled version, channel or edition.
    assert!(check(
        &config,
        target,
        "beta",
        "0.3.8-beta",
        "0.3.6-beta",
        &contract
    )
    .is_err());
    assert!(check(
        &config,
        target,
        "stable",
        "0.3.7-beta",
        "0.3.6-beta",
        &contract
    )
    .is_err());
    assert!(check(
        &config,
        "linux-x86_64-cuda-native",
        "beta",
        "0.3.7-beta",
        "0.3.6-beta",
        &contract
    )
    .is_err());
    let mut other = config.clone();
    other.backend = "cuda".into();
    assert!(check(
        &other,
        target,
        "beta",
        "0.3.7-beta",
        "0.3.6-beta",
        &contract
    )
    .is_err());
    let mut other = config.clone();
    other.kind = "portable".into();
    assert!(check(
        &other,
        target,
        "beta",
        "0.3.7-beta",
        "0.3.6-beta",
        &contract
    )
    .is_err());
    // An older or other package or engine.
    for change in 0..4 {
        let mut changed = contract.clone();
        match change {
            0 => changed.engine_id = "linux-x86_64-rocm-ffffffffffff".into(),
            1 => changed.sha256 = "f".repeat(64),
            2 => changed.engine.as_mut().unwrap().manifest.sha256 = "f".repeat(64),
            _ => changed.engine = None,
        }
        assert!(check(
            &config,
            target,
            "beta",
            "0.3.7-beta",
            "0.3.6-beta",
            &changed
        )
        .is_err());
    }
    // Not newer than what is installed.
    assert!(check(
        &config,
        target,
        "beta",
        "0.3.7-beta",
        "0.3.7-beta",
        &contract
    )
    .is_err());
    assert!(check(&config, target, "beta", "0.3.7-beta", "0.4.0", &contract).is_err());
    // A rewritten statement under the old signature, or none at all.
    let mut forged = contract.clone();
    let text = String::from_utf8(
        base64::engine::general_purpose::STANDARD
            .decode(&contract.statement_v2)
            .unwrap(),
    )
    .unwrap()
    .replace("0.3.7-beta", "0.3.9-beta");
    forged.statement_v2 = base64::engine::general_purpose::STANDARD.encode(text);
    assert!(check(&config, target, "beta", "0.3.9-beta", "0.3.6-beta", &forged).is_err());
    let mut unsigned = contract.clone();
    unsigned.statement_v2.clear();
    unsigned.statement_v2_signature.clear();
    assert!(check(
        &config,
        target,
        "beta",
        "0.3.7-beta",
        "0.3.6-beta",
        &unsigned
    )
    .is_err());
}

/// The fixture's package split into two parts, with the matching signed statement.
fn split_statement_contract() -> (UpdateConfig, ReleaseContract) {
    let (config, mut contract) = statement_contract();
    let split = &release_fixture()["split"];
    contract.parts = split["parts"]
        .as_array()
        .unwrap()
        .iter()
        .map(|part| DownloadFile {
            name: part["name"].as_str().unwrap().into(),
            url: format!("https://example.test/{}", part["name"].as_str().unwrap()),
            size: part["size"].as_u64().unwrap(),
            sha256: part["sha256"].as_str().unwrap().into(),
            signature: String::new(),
        })
        .collect();
    contract.statement_v2 = split["statement_v2"].as_str().unwrap().into();
    contract.statement_v2_signature = split["statement_v2_signature"].as_str().unwrap().into();
    (config, contract)
}

// The signed statement also covers the package size and every part's name, size and
// digest, so a feed that inflates them is refused when it is read, before any download.
#[test]
fn a_changed_signed_size_or_part_list_is_refused_before_any_download() {
    let check = |config: &UpdateConfig, contract: &ReleaseContract| {
        verify_statement(
            config,
            "linux-x86_64-rocm-native",
            "beta",
            "0.3.7-beta",
            "0.3.6-beta",
            contract,
        )
    };
    let (config, contract) = statement_contract();
    check(&config, &contract).unwrap();
    let (_, split) = split_statement_contract();
    check(&config, &split).unwrap();
    for case in 0..20 {
        let mut changed = if case < 9 {
            contract.clone()
        } else {
            split.clone()
        };
        match case {
            0 => changed.size += 1,
            1 => changed.engine.as_mut().unwrap().manifest.name.push('x'),
            2 => changed.engine.as_mut().unwrap().manifest.size += 1,
            3 => changed.engine.as_mut().unwrap().parts[0].name.push('x'),
            4 => changed.engine.as_mut().unwrap().parts[0].size += 1,
            5 => changed.engine.as_mut().unwrap().parts[0].sha256 = "0".repeat(64),
            6 => {
                let engine = changed.engine.as_mut().unwrap();
                engine.parts.push(engine.parts[0].clone());
            }
            7 => changed.engine.as_mut().unwrap().parts.clear(),
            // The unsplit package gains a part it was not signed with.
            8 => changed.parts = split.parts.clone(),
            9 => changed.parts[0].name.push('x'),
            10 => changed.parts[0].size += 1,
            11 => changed.parts[1].size -= 1,
            12 => changed.parts[1].sha256 = "0".repeat(64),
            13 => changed.parts.swap(0, 1),
            14 => changed.parts.push(changed.parts[1].clone()),
            15 => {
                changed.parts.pop();
            }
            16 => changed.parts.clear(),
            17 => changed.size += 1,
            18 => changed.sha256 = "f".repeat(64),
            _ => changed.engine = None,
        }
        assert!(
            check(&config, &changed).is_err(),
            "case {case} was accepted"
        );
    }
}

// Statements of the old format, or none, are no longer enough: the entry must carry
// the format 2 statement.
#[test]
fn a_release_without_the_format_2_statement_is_refused() {
    let (config, contract) = statement_contract();
    let check = |contract: &ReleaseContract| {
        verify_statement(
            &config,
            "linux-x86_64-rocm-native",
            "beta",
            "0.3.7-beta",
            "0.3.6-beta",
            contract,
        )
    };
    let mut missing = contract.clone();
    missing.statement_v2.clear();
    assert!(check(&missing).is_err());
    let mut unsigned = contract.clone();
    unsigned.statement_v2_signature.clear();
    assert!(check(&unsigned).is_err());
    // Statements signed by the right key that are not format 2: the format 1 statement
    // of an old feed, one with a field this client does not know, one lacking a field.
    // Each must be refused for what it says, not for a bad signature.
    let rejected = &release_fixture()["rejected"];
    for name in ["format_1", "extra_field", "missing_parts"] {
        let mut other = contract.clone();
        other.statement_v2 = rejected[name]["statement"].as_str().unwrap().into();
        other.statement_v2_signature = rejected[name]["signature"].as_str().unwrap().into();
        let bytes = base64::engine::general_purpose::STANDARD
            .decode(&other.statement_v2)
            .unwrap();
        key(&config.public_key)
            .unwrap()
            .verify(
                &bytes,
                &signature(&other.statement_v2_signature).unwrap(),
                false,
            )
            .unwrap();
        assert!(check(&other).is_err(), "{name} was accepted");
    }
}

// An engine package that names another id than the signed engine id is refused even
// when the installed engine is unchanged, since that id decides what is downloaded.
#[test]
fn an_engine_package_must_carry_the_signed_engine_id() {
    let (mut config, mut contract) = statement_contract();
    config.engine_id.clone_from(&contract.engine_id);
    validate_contract(&config, "beta", "0.3.7-beta", &contract).unwrap();
    contract.engine.as_mut().unwrap().id = "linux-x86_64-rocm-ffffffffffff".into();
    assert!(validate_contract(&config, "beta", "0.3.7-beta", &contract).is_err());
    config.engine_id = "linux-x86_64-rocm-old".into();
    assert!(validate_contract(&config, "beta", "0.3.7-beta", &contract).is_err());
}

/// Run explicitly against the retained, production-signed CPU AppImage.
/// Uses the app's actual downloader/verifier without replacing an installed app.
#[test]
#[ignore = "requires LOCALSR_SIGNED_ACCEPTANCE_ARTIFACT and its production signature"]
fn production_candidate_download_and_tamper_rejection() {
    let artifact = PathBuf::from(std::env::var_os("LOCALSR_SIGNED_ACCEPTANCE_ARTIFACT").unwrap());
    let public_key = include_str!("../../../../packaging/updates/production.pub").trim();
    let signature = fs::read_to_string(format!("{}.sig", artifact.display())).unwrap();
    let size = fs::metadata(&artifact).unwrap().len();
    let mut hasher = Sha256::new();
    let mut input = fs::File::open(&artifact).unwrap();
    let mut buffer = vec![0; 1024 * 1024];
    loop {
        let count = input.read(&mut buffer).unwrap();
        if count == 0 {
            break;
        }
        hasher.update(&buffer[..count]);
    }
    let digest: String = hasher
        .finalize()
        .iter()
        .map(|b| format!("{b:02x}"))
        .collect();
    for interrupted in [false, true] {
        let listener = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
        let mut file = DownloadFile {
            name: "candidate.AppImage".into(),
            url: format!("http://{}/candidate", listener.local_addr().unwrap()),
            size,
            sha256: digest.clone(),
            signature: signature.trim().into(),
        };
        let config = UpdateConfig {
            public_key: public_key.into(),
            feed: file.url.clone(),
            backend: "cpu".into(),
            engine_id: "linux-x86_64-cpu-beta1-20260913".into(),
            kind: "native".into(),
        };
        let source = artifact.clone();
        let server = std::thread::spawn(move || {
            let (mut socket, _) = listener.accept().unwrap();
            socket
                .set_read_timeout(Some(Duration::from_secs(30)))
                .unwrap();
            socket
                .set_write_timeout(Some(Duration::from_secs(30)))
                .unwrap();
            let mut request = [0; 4096];
            let mut received = 0;
            while !request[..received]
                .windows(4)
                .any(|bytes| bytes == b"\r\n\r\n")
            {
                assert!(
                    received < request.len(),
                    "HTTP request headers exceed test limit"
                );
                let count = socket.read(&mut request[received..]).unwrap();
                assert!(
                    count > 0,
                    "HTTP client closed before sending complete headers"
                );
                received += count;
            }
            write!(
                socket,
                "HTTP/1.1 200 OK\r\nContent-Length: {size}\r\nConnection: close\r\n\r\n"
            )
            .unwrap();
            let input = fs::File::open(source).unwrap();
            if interrupted {
                std::io::copy(&mut input.take(1024), &mut socket).unwrap();
            } else {
                std::io::copy(&mut std::io::BufReader::new(input), &mut socket).unwrap();
            }
        });
        let root = tempfile::tempdir().unwrap();
        let cancel = AtomicBool::new(false);
        let mut downloaded = 0;
        let result = tauri::async_runtime::block_on(download_file(
            &file,
            root.path(),
            &config,
            &cancel,
            &mut |bytes| downloaded += bytes,
        ));
        server.join().unwrap();
        if interrupted {
            assert!(result.is_err());
            assert!(!root.path().join(&file.name).exists());
            assert!(!root.path().join(format!("{}.partial", file.name)).exists());
        } else {
            result.unwrap();
            assert_eq!(downloaded, size);
            let path = root.path().join(&file.name);
            verify_file(&path, &file, public_key).unwrap();
            // Recompute the digest of substituted data; the production
            // signature must still prevent treating it as an update.
            let replacement = b"substituted update";
            fs::write(&path, replacement).unwrap();
            file.size = replacement.len() as u64;
            file.sha256 = Sha256::digest(replacement)
                .iter()
                .map(|b| format!("{b:02x}"))
                .collect();
            assert!(verify_file(&path, &file, public_key)
                .unwrap_err()
                .to_string()
                .contains("signature"));
        }
    }
}

// a cancelled installer leaves the next engine's id in the shared
// file; the host still runs the engine it was built for.
#[test]
fn round3_a_cancelled_update_does_not_hide_the_engine_this_host_was_built_for() {
    let root = tempfile::tempdir().unwrap();
    let paths = crate::paths::AppPaths::under(root.path());
    let worker = |id: &str| {
        let path = paths
            .next_root
            .join("engines")
            .join(id)
            .join("engine")
            .join(if cfg!(windows) {
                "localsr-worker.exe"
            } else {
                "localsr-worker"
            });
        fs::create_dir_all(path.parent().unwrap()).unwrap();
        fs::write(&path, b"engine").unwrap();
        path
    };
    let current = worker("windows-x86_64-cuda-e2");
    write_test_engine_meta(&paths.next_root, "windows-x86_64-cuda-e2");
    fs::write(
        paths.next_root.join("active-engine.txt"),
        b"windows-x86_64-cuda-e3",
    )
    .unwrap();
    assert_eq!(
        active_engine_for_distribution(&paths, false, "windows-x86_64-cuda-e2"),
        Some(current)
    );
    // The engine of a release that never started is not this host's engine.
    assert_eq!(
        active_engine_for_distribution(&paths, false, "windows-x86_64-cuda-e4"),
        None
    );
    // The identity is a file name, never a path.
    assert_eq!(
        active_engine_for_distribution(&paths, false, "../escape"),
        None
    );
}

// every engine file the feed names is a plain, distinct name that
// cannot replace the application package or a partial download.
#[test]
fn round3_engine_file_names_are_safe_distinct_and_never_the_application_file() {
    let (_, file, config) = fixture();
    let contract = |manifest: &str, parts: &[&str]| ReleaseContract {
        channel: "beta".into(),
        backend: "rocm".into(),
        kind: "portable".into(),
        protocol: PROTOCOL_VERSION,
        engine_id: "abc".into(),
        size: file.size,
        unpacked_size: 1024,
        sha256: file.sha256.clone(),
        parts: Vec::new(),
        statement_v2: String::new(),
        statement_v2_signature: String::new(),
        engine: Some(EngineUpdate {
            id: "abc".into(),
            manifest: part(manifest, 100),
            parts: parts.iter().map(|name| part(name, 10)).collect(),
            files: None,
            chunks: None,
            packs: Vec::new(),
        }),
        app_chunks: None,
        app_packs: Vec::new(),
        mlx_component: None,
    };
    let valid = |manifest: &str, parts: &[&str]| {
        validate_contract(&config, "beta", "0.0.13-beta.1", &contract(manifest, parts)).is_ok()
    };
    assert!(valid(
        "m.engine-payload.json",
        &["m.part-0001", "m.part-0002"]
    ));
    assert!(!valid("m.engine-payload.json", &[APPLICATION_FILE]));
    assert!(!valid(APPLICATION_FILE, &["m.part-0001"]));
    // The file list is one more file in the same folder, under a name of its own.
    let with_list = |list: &str, size: u64| {
        let mut contract = contract("m.engine-payload.json", &["m.part-0001"]);
        contract.engine.as_mut().unwrap().files = Some(part(list, size));
        validate_contract(&config, "beta", "0.0.13-beta.1", &contract).is_ok()
    };
    assert!(with_list("m.engine-files.json", 100));
    assert!(!with_list("m.part-0001", 100));
    assert!(!with_list("m.engine-payload.json", 100));
    assert!(!with_list(APPLICATION_FILE, 100));
    assert!(!with_list("../m.engine-files.json", 100));
    assert!(!with_list("m.engine-files.json", 33 * 1024 * 1024));
    assert!(!valid(
        "m.engine-payload.json",
        &["m.part-0001", "m.part-0001"]
    ));
    assert!(!valid("m.part-0001", &["m.part-0001"]));
    assert!(!valid("m.engine-payload.json", &["../m.part-0001"]));
    assert!(!valid("m.engine-payload.json", &["m.part-0001.partial"]));
    let mut empty_manifest = contract("m.engine-payload.json", &["m.part-0001"]);
    empty_manifest.engine.as_mut().unwrap().manifest.size = 0;
    assert!(validate_contract(&config, "beta", "0.0.13-beta.1", &empty_manifest).is_err());
    // Application parts and engine files share one folder and so one namespace.
    let mut clash = contract("m.engine-payload.json", &["app.part-0001"]);
    clash.parts = vec![
        part("app.part-0001", file.size / 2 + 1),
        part("app.part-0002", file.size / 2),
    ];
    clash.size = file.size / 2 + 1 + file.size / 2;
    assert!(validate_contract(&config, "beta", "0.0.13-beta.1", &clash).is_err());
}

// a link in $APPIMAGE is followed, so the swap replaces the image
// and not the link.
#[cfg(unix)]
#[test]
fn round3_a_symlinked_appimage_variable_names_the_file_it_points_to() {
    let root = tempfile::tempdir().unwrap();
    let root_path = root.path().canonicalize().unwrap();
    let image = root_path.join("LocalSR.AppImage");
    let link = root_path.join("localsr");
    let mount = root_path.join(".mount_LocalSR");
    let executable = mount.join("usr/bin/localsr-next");
    fs::create_dir_all(executable.parent().unwrap()).unwrap();
    fs::write(&image, b"image").unwrap();
    fs::write(&executable, b"host").unwrap();
    std::os::unix::fs::symlink(&image, &link).unwrap();
    assert_eq!(
        running_appimage(Some(link), Some(mount), &executable),
        Some(image)
    );
}

// the process of an interrupted swap exits after its rollback,
// also when the restored executable cannot be started.
#[test]
fn round3_the_unaccepted_process_exits_even_when_the_restored_one_will_not_start() {
    let root = tempfile::tempdir().unwrap();
    assert!(relaunch(&root.path().join("missing")));
}

#[cfg(unix)]
#[test]
fn round3_a_link_to_the_restored_executable_is_the_restored_executable() {
    let root = tempfile::tempdir().unwrap();
    let image = root.path().join("LocalSR.AppImage");
    let link = root.path().join("localsr");
    fs::write(&image, b"image").unwrap();
    std::os::unix::fs::symlink(&image, &link).unwrap();
    assert!(same_file(&link, &image));
    assert!(!same_file(&root.path().join("other"), &image));
}

// once the new application is in place, a failed service restart
// ends this process instead of returning into a session without worker or database.
#[test]
fn round3_a_failed_service_restart_after_the_swap_exits_the_process() {
    assert_eq!(restart_plan(Ok(true)), RestartPlan::Exit);
    assert_eq!(restart_plan(Ok(false)), RestartPlan::Respawn);
    assert_eq!(
        restart_plan(Err(invalid("systemctl failed"))),
        RestartPlan::Exit
    );
}

// a failed install resumes the worker only when the old one ended,
// and always clears the flag that blocks workers.
#[test]
fn the_active_engine_is_found_when_its_file_ends_with_a_line_break() {
    let root = tempfile::tempdir().unwrap();
    let paths = crate::paths::AppPaths::under(root.path());
    let engine = paths
        .next_root
        .join("engines/edited/engine")
        .join(if cfg!(windows) {
            "localsr-worker.exe"
        } else {
            "localsr-worker"
        });
    fs::create_dir_all(engine.parent().unwrap()).unwrap();
    fs::write(&engine, b"engine").unwrap();
    write_test_engine_meta(&paths.next_root, "edited");
    fs::write(paths.next_root.join("active-engine.txt"), b"edited\r\n").unwrap();
    assert_eq!(
        active_engine_for_distribution(&paths, false, ""),
        Some(engine)
    );
}

#[test]
fn round3_resuming_after_a_failed_install_never_doubles_the_worker() {
    let root = tempfile::tempdir().unwrap();
    let state = AppState::from_paths(crate::paths::AppPaths::under(root.path())).unwrap();
    let started = std::cell::Cell::new(0);
    state.worker.shutting_down.store(true, Ordering::SeqCst);
    state.worker.pid.store(4242, Ordering::SeqCst);
    resume_after_failed_install(
        &state,
        || Ok(()),
        || {
            started.set(started.get() + 1);
            Ok(())
        },
    )
    .unwrap();
    assert_eq!(started.get(), 0, "the old worker is still alive");
    assert!(!state.worker.shutting_down.load(Ordering::SeqCst));

    state.worker.shutting_down.store(true, Ordering::SeqCst);
    state.worker.pid.store(0, Ordering::SeqCst);
    let failed = resume_after_failed_install(
        &state,
        || Err(invalid("database")),
        || {
            started.set(started.get() + 1);
            Ok(())
        },
    );
    assert!(failed.is_err());
    assert_eq!(
        started.get(),
        1,
        "a database error must not skip the worker"
    );
    assert!(!state.worker.shutting_down.load(Ordering::SeqCst));
}

// the portable swap reads the installed version at the path it
// replaces, not at whatever /proc/self/exe says by then.
#[cfg(unix)]
#[test]
fn round3_a_portable_host_is_replaced_at_the_one_path_it_was_given() {
    use std::os::unix::fs::PermissionsExt;
    let root = tempfile::tempdir().unwrap();
    let current = root.path().join("localsr-next");
    let new_host = root.path().join("unpacked-localsr-next");
    let journal = root.path().join("swap-journal.json");
    fs::write(&current, OLD_IMAGE).unwrap();
    fs::set_permissions(&current, fs::Permissions::from_mode(0o755)).unwrap();
    fs::write(&new_host, b"#!/bin/sh\nprintf '0.3.7-beta\\n'\n").unwrap();
    replace_portable_host(&current, &new_host, &journal, "0.3.5-beta", |_| Ok(())).unwrap_err();
    replace_portable_host(&current, &new_host, &journal, "0.3.7-beta", |_| Ok(())).unwrap();
    assert_eq!(fs::read(&current).unwrap(), fs::read(&new_host).unwrap());
    assert!(!journal.exists());
}

// a retry is not charged again for what is already downloaded.
#[test]
fn round3_a_retry_is_not_charged_for_files_it_already_holds() {
    let root = tempfile::tempdir().unwrap();
    let complete = part("complete", 5);
    let short = part("short", 5);
    let absent = part("absent", 7);
    fs::write(root.path().join("complete"), b"12345").unwrap();
    fs::write(root.path().join("short"), b"123").unwrap();
    assert_eq!(
        already_downloaded(root.path(), [&complete, &short, &absent].into_iter()),
        5
    );
}

#[test]
fn launch_check_requires_a_choice_and_automatic_checks() {
    let mut settings = crate::types::UiSettings::default();
    assert!(!launch_check_allowed(&settings));
    settings.privacy_choice_made = true;
    settings.check_updates_at_launch = false;
    assert!(!launch_check_allowed(&settings));
    settings.check_updates_at_launch = true;
    assert!(launch_check_allowed(&settings));
}

#[test]
fn skipped_version_is_saved_and_can_be_replaced() {
    let root = tempfile::tempdir().unwrap();
    let paths = crate::paths::AppPaths::under(root.path());
    let state = AppState::from_paths(paths.clone()).unwrap();
    store_skipped_version(&state, "99.0.0-beta").unwrap();
    assert_eq!(
        crate::settings::load(&paths).0.skipped_update_version,
        "99.0.0-beta"
    );
    store_skipped_version(&state, "99.1.0-beta").unwrap();
    assert_eq!(
        crate::settings::load(&paths).0.skipped_update_version,
        "99.1.0-beta"
    );
}

#[test]
fn attach_status_metadata_populates_skipped_version_for_return_values() {
    let root = tempfile::tempdir().unwrap();
    let paths = crate::paths::AppPaths::under(root.path());
    let state = AppState::from_paths(paths).unwrap();
    store_skipped_version(&state, "0.5.1-beta").unwrap();
    let mut status = UpdateStatus {
        configured: true,
        stage: "available".into(),
        version: "0.5.1-beta".into(),
        ..Default::default()
    };
    attach_status_metadata(&state, &mut status);
    assert_eq!(status.skipped_version, "0.5.1-beta");
    assert!(!status.settings_recovery);
}

#[test]
fn future_schema_settings_do_not_trigger_settings_recovery_or_block_persist() {
    let root = tempfile::tempdir().unwrap();
    let paths = crate::paths::AppPaths::under(root.path());
    fs::create_dir_all(&paths.next_root).unwrap();
    let original = r#"{"schema_version":3,"ui":{"output_scale":4},"recipes":[]}"#;
    fs::write(&paths.settings, original).unwrap();
    let state = AppState::from_paths(paths.clone()).unwrap();
    let mut status = UpdateStatus {
        configured: true,
        stage: "downloaded".into(),
        version: "0.7.0-beta".into(),
        ..Default::default()
    };
    attach_status_metadata(&state, &mut status);
    assert!(!status.settings_recovery);
    assert!(state.persist_settings().is_ok());
    assert_eq!(fs::read_to_string(&paths.settings).unwrap(), original);
}

#[test]
fn every_engine_start_rejects_same_size_changes_to_code_files() {
    for name in [
        worker_executable_name(),
        "_internal/helper.EXE",
        "_internal/library.DlL",
        "_internal/extension.pyd",
        "_internal/libpython.so",
        "_internal/libpython.So.1.2",
        "_internal/libcompat.so.bridge.so.1",
        "_internal/library.dylib",
        "_internal/base_library.zip",
        "_internal/PYZ-00.pyz",
        "_internal/module.py",
        "_internal/module.pyc",
        "_internal/script.PYW",
        "_internal/torch-2.14.0.dist-info/entry_points.txt",
        "_internal/edit/sd-cli",
    ] {
        let root = tempfile::tempdir().unwrap();
        let paths = crate::paths::AppPaths::under(root.path());
        let id = "gpu";
        let engine = paths.next_root.join("engines/gpu/engine");
        fs::create_dir_all(engine.join("_internal/edit")).unwrap();
        fs::create_dir_all(engine.join(name).parent().unwrap()).unwrap();
        fs::write(engine.join(worker_executable_name()), b"good").unwrap();
        fs::write(engine.join(name), b"good").unwrap();
        fs::write(engine.join("model.safetensors"), b"good").unwrap();
        fs::write(engine.join("data.zip"), b"good").unwrap();
        write_test_engine_meta(&paths.next_root, id);
        fs::write(paths.next_root.join("active-engine.txt"), id).unwrap();

        let mut failed = HashSet::new();
        fs::write(engine.join("model.safetensors"), b"data").unwrap();
        fs::write(engine.join("data.zip"), b"data").unwrap();
        assert_eq!(verify_active_engine_at_start(&paths, &mut failed), None);
        fs::write(engine.join(name), b"edit").unwrap();
        assert_eq!(
            verify_active_engine_at_start(&paths, &mut failed).as_deref(),
            Some(id),
            "{name}"
        );
        assert!(failed.contains(id));
        assert!(
            !read_engine_meta(&paths.next_root, id)
                .unwrap()
                .verified_install
        );
        assert!(!paths.next_root.join("active-engine.txt").exists());
    }
}

#[test]
fn same_mtime_same_size_code_file_tamper_is_hashed_and_rejected() {
    let root = tempfile::tempdir().unwrap();
    let id = "gpu";
    let (paths, engine) = setup_cached_check_engine(root.path(), id);
    let mut failed = HashSet::new();

    // First verification passes and hashes both code files.
    reset_engine_file_hash_count();
    assert_eq!(verify_active_engine_at_start(&paths, &mut failed), None);
    assert_eq!(engine_file_hash_count(), 2);

    // A second start check must still hash code files rather than trusting a same-tick
    // mtime+size shortcut.
    reset_engine_file_hash_count();
    assert_eq!(verify_active_engine_at_start(&paths, &mut failed), None);
    assert_eq!(engine_file_hash_count(), 2);

    // Same-size overwrite with the original mtime restored (no sleep) is caught immediately.
    let lib = engine.join("_internal/library.dylib");
    let orig_mtime = fs::metadata(&lib).unwrap().modified().unwrap();
    let mut file = fs::OpenOptions::new().write(true).open(&lib).unwrap();
    file.write_all(b"evil1").unwrap();
    file.set_modified(orig_mtime).unwrap();
    drop(file);
    assert_eq!(fs::metadata(&lib).unwrap().len(), 5);
    assert_eq!(fs::metadata(&lib).unwrap().modified().unwrap(), orig_mtime);

    assert_eq!(
        verify_active_engine_at_start(&paths, &mut failed).as_deref(),
        Some(id)
    );
    assert!(failed.contains(id));
}

#[test]
fn an_engine_whose_files_and_recorded_list_were_both_changed_is_not_started() {
    let root = tempfile::tempdir().unwrap();
    let paths = crate::paths::AppPaths::under(root.path());
    let id = "gpu";
    let engine = paths.next_root.join("engines/gpu/engine");
    fs::create_dir_all(&engine).unwrap();
    fs::write(engine.join(worker_executable_name()), b"worker").unwrap();
    write_test_engine_meta(&paths.next_root, id);
    fs::write(paths.next_root.join("active-engine.txt"), id).unwrap();

    // Other code in the folder, and meta.json rewritten to list it.
    fs::write(engine.join(worker_executable_name()), b"other!").unwrap();
    let mut meta = read_engine_meta(&paths.next_root, id).unwrap();
    meta.files = test_engine_files(&paths.next_root, id);
    write_engine_meta(&paths.next_root, &meta).unwrap();

    assert!(full_verify_engine_files(&paths.next_root, id, &meta).is_err());
    let mut failed = HashSet::new();
    assert_eq!(
        verify_active_engine_at_start(&paths, &mut failed).as_deref(),
        Some(id)
    );
}

#[test]
fn engine_start_rejects_code_without_an_installed_checksum() {
    let root = tempfile::tempdir().unwrap();
    let paths = crate::paths::AppPaths::under(root.path());
    let id = "gpu";
    let engine = paths.next_root.join("engines/gpu/engine");
    fs::create_dir_all(engine.join("_internal")).unwrap();
    fs::write(engine.join(worker_executable_name()), b"worker").unwrap();
    write_test_engine_meta(&paths.next_root, id);
    fs::write(paths.next_root.join("active-engine.txt"), id).unwrap();
    fs::write(engine.join("_internal/unlisted.pyd"), b"extra").unwrap();

    let mut failed = HashSet::new();
    assert_eq!(
        verify_active_engine_at_start(&paths, &mut failed).as_deref(),
        Some(id)
    );
}

#[test]
fn engine_start_refuses_every_file_its_list_does_not_name() {
    let install = |root: &Path| {
        let paths = crate::paths::AppPaths::under(root);
        let engine = paths.next_root.join("engines/gpu/engine");
        fs::create_dir_all(engine.join("_internal")).unwrap();
        fs::write(engine.join(worker_executable_name()), b"worker").unwrap();
        write_test_engine_meta(&paths.next_root, "gpu");
        fs::write(paths.next_root.join("active-engine.txt"), "gpu").unwrap();
        (paths, engine)
    };
    for name in [
        "_internal/script.pyw",
        "_internal/torch-2.14.0.dist-info/entry_points.txt",
        "_internal/notes.txt",
        "_internal/.ds_store",
        "_internal/.Directory",
        "_internal/.nfs000000000000001a00000001",
        // A name of the kind a file manager leaves is still refused when it is code.
        "_internal/._library.dylib",
        "_internal/._script.py",
        "_internal/cache/index.json",
    ] {
        let root = tempfile::tempdir().unwrap();
        let (paths, engine) = install(root.path());
        let path = engine.join(name);
        fs::create_dir_all(path.parent().unwrap()).unwrap();
        fs::write(&path, b"extra").unwrap();

        // Reported as an engine whose files changed.
        assert!(
            !installed_engine_looks_intact(&paths.next_root, "gpu"),
            "{name}"
        );
        let mut failed = HashSet::new();
        assert_eq!(
            verify_active_engine_at_start(&paths, &mut failed).as_deref(),
            Some("gpu"),
            "{name}"
        );
        assert!(
            !read_engine_meta(&paths.next_root, "gpu")
                .unwrap()
                .verified_install
        );
        assert!(!paths.next_root.join("active-engine.txt").exists());
    }

    // What file managers leave in a folder that was opened, and empty folders, do not count.
    let root = tempfile::tempdir().unwrap();
    let (paths, engine) = install(root.path());
    fs::write(engine.join(".DS_Store"), b"finder").unwrap();
    fs::write(engine.join("_internal/Thumbs.db"), b"explorer").unwrap();
    fs::write(engine.join("_internal/desktop.ini"), b"explorer").unwrap();
    fs::write(engine.join(".directory"), b"[Desktop Entry]").unwrap();
    fs::write(
        engine.join("_internal/._model.safetensors"),
        b"\x00\x05\x16\x07apple double",
    )
    .unwrap();
    fs::create_dir_all(engine.join("_internal/empty")).unwrap();
    assert!(installed_engine_looks_intact(&paths.next_root, "gpu"));
    let mut failed = HashSet::new();
    assert_eq!(verify_active_engine_at_start(&paths, &mut failed), None);

    // Such a name with a program's permissions or contents counts.
    for (name, contents) in [
        ("_internal/._helper", b"\x7fELF-helper".as_slice()),
        ("._Thumbs", b"MZ-program".as_slice()),
    ] {
        let root = tempfile::tempdir().unwrap();
        let (paths, engine) = install(root.path());
        fs::write(engine.join(name), contents).unwrap();
        assert!(
            !installed_engine_looks_intact(&paths.next_root, "gpu"),
            "{name}"
        );
    }
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        let root = tempfile::tempdir().unwrap();
        let (paths, engine) = install(root.path());
        let helper = engine.join("._tool");
        fs::write(&helper, b"#!/bin/sh").unwrap();
        fs::set_permissions(&helper, fs::Permissions::from_mode(0o755)).unwrap();
        assert!(!installed_engine_looks_intact(&paths.next_root, "gpu"));
    }
}

fn setup_cached_check_engine(root: &Path, id: &str) -> (crate::paths::AppPaths, PathBuf) {
    let paths = crate::paths::AppPaths::under(root);
    let engine = paths.next_root.join("engines").join(id).join("engine");
    fs::create_dir_all(engine.join("_internal")).unwrap();
    fs::write(engine.join(worker_executable_name()), b"worker-bin").unwrap();
    fs::write(engine.join("_internal/library.dylib"), b"lib-1").unwrap();
    fs::write(engine.join("model.safetensors"), b"weights").unwrap();
    write_test_engine_meta(&paths.next_root, id);
    fs::write(paths.next_root.join("active-engine.txt"), id).unwrap();
    (paths, engine)
}

#[test]
fn the_window_reuses_the_size_check_of_an_unchanged_install_for_a_few_seconds() {
    use std::cell::Cell;
    use std::time::{Duration, Instant};

    let root = tempfile::tempdir().unwrap();
    let id = "gpu";
    let (paths, engine) = setup_cached_check_engine(root.path(), id);
    let meta = read_engine_meta(&paths.next_root, id).unwrap();
    let ttl = Duration::from_secs(5);
    let start = Instant::now();
    let walks = Cell::new(0);
    let at = |seconds: u64, after: &Cell<usize>| {
        display_check_at(
            &paths.next_root,
            id,
            &meta,
            start + Duration::from_secs(seconds),
            ttl,
            || {
                after.set(after.get() + 1);
                quick_verify_engine_files(&paths.next_root, id, &meta)
            },
        )
    };
    assert!(at(0, &walks));
    assert!(at(1, &walks));
    assert!(at(4, &walks));
    assert_eq!(walks.get(), 1, "an unchanged install is not walked again");
    assert!(at(5, &walks));
    assert_eq!(walks.get(), 2, "after the time it is checked again");

    // A file of the engine changed in place: not seen until the time is up, and then seen.
    fs::write(engine.join("model.safetensors"), b"other weights, longer").unwrap();
    assert!(at(6, &walks), "inside the time the earlier answer shows");
    assert_eq!(walks.get(), 2);
    assert!(!at(10, &walks));
    assert_eq!(walks.get(), 3);
    // What decides (start, switch, import) never reads the earlier answer.
    assert!(!quick_verify_engine_files(&paths.next_root, id, &meta));
}

#[test]
fn a_replaced_or_changed_install_is_checked_at_once_whatever_the_time() {
    use std::cell::Cell;
    use std::time::{Duration, Instant};

    let root = tempfile::tempdir().unwrap();
    let id = "gpu";
    let (paths, engine) = setup_cached_check_engine(root.path(), id);
    let install = paths.next_root.join("engines").join(id);
    let meta = read_engine_meta(&paths.next_root, id).unwrap();
    let ttl = Duration::from_secs(3600);
    let now = Instant::now();
    let walks = Cell::new(0);
    let check = |meta: &EngineMeta| {
        display_check_at(&paths.next_root, id, meta, now, ttl, || {
            walks.set(walks.get() + 1);
            quick_verify_engine_files(&paths.next_root, id, meta)
        })
    };
    assert!(check(&meta));
    assert!(check(&meta));
    assert_eq!(walks.get(), 1);

    let wait_ntfs_tick = || {
        #[cfg(windows)]
        std::thread::sleep(Duration::from_millis(25));
    };

    // A new signed file list (an install or a repair writes one) with the same files.
    let list = install.join(crate::engine_files::SIGNED_LIST_FILE);
    let bytes = fs::read(&list).unwrap();
    wait_ntfs_tick();
    fs::remove_file(&list).unwrap();
    fs::write(&list, &bytes).unwrap();
    assert!(check(&meta));
    assert_eq!(walks.get(), 2, "a rewritten list is checked again");

    // The list is lost: the engine no longer verifies, and the window learns it at once.
    wait_ntfs_tick();
    fs::remove_file(&list).unwrap();
    assert!(!check(&meta));
    assert_eq!(walks.get(), 3);
    wait_ntfs_tick();
    fs::write(&list, &bytes).unwrap();
    assert!(check(&meta));
    assert_eq!(walks.get(), 4, "a restored list is checked again");

    // Rewritten metadata.
    wait_ntfs_tick();
    write_test_engine_meta(&paths.next_root, id);
    assert!(check(&meta));
    assert_eq!(walks.get(), 5, "rewritten metadata is checked again");

    // A file added to the engine's top folder, and a file removed from it.
    wait_ntfs_tick();
    fs::write(engine.join("extra.bin"), b"x").unwrap();
    assert!(
        !check(&meta),
        "a new file in the engine folder shows at once"
    );
    assert_eq!(walks.get(), 6);
    wait_ntfs_tick();
    fs::remove_file(engine.join("extra.bin")).unwrap();
    assert!(check(&meta));
    assert_eq!(walks.get(), 7);

    // The whole install replaced by a copy of it: another folder with the same contents.
    fn copy(from: &Path, to: &Path) {
        fs::create_dir_all(to).unwrap();
        for entry in fs::read_dir(from).unwrap() {
            let entry = entry.unwrap();
            let target = to.join(entry.file_name());
            if entry.path().is_dir() {
                copy(&entry.path(), &target);
            } else {
                fs::copy(entry.path(), target).unwrap();
            }
        }
    }
    let copied = root.path().join("copy");
    copy(&install, &copied);
    fs::rename(&install, root.path().join("old")).unwrap();
    assert!(!check(&meta), "a missing install is not shown as intact");
    fs::rename(&copied, &install).unwrap();
    let before = walks.get();
    assert!(check(&meta));
    assert_eq!(
        walks.get(),
        before + 1,
        "a reinstalled folder is checked again"
    );
}

#[test]
fn the_snapshot_lists_and_chooses_engines_as_the_exact_checks_do() {
    let root = tempfile::tempdir().unwrap();
    let id = "gpu";
    let (paths, engine) = setup_cached_check_engine(root.path(), id);
    let config = UpdateConfig {
        public_key: String::new(),
        feed: String::new(),
        backend: "cpu".into(),
        engine_id: String::new(),
        kind: String::new(),
    };
    let host = compiled_host();
    let failed = HashSet::new();
    let listed = |display: bool| {
        let list = if display {
            crate::engine_manager::list_installed_engines_for_display
        } else {
            crate::engine_manager::list_installed_engines_for
        };
        list(
            &paths,
            &config,
            None,
            std::env::consts::OS,
            std::env::consts::ARCH,
        )
        .into_iter()
        .map(|engine| (engine.id, engine.needs_reinstall, engine.active))
        .collect::<Vec<_>>()
    };
    let chosen = |display: bool| {
        if display {
            worker_engine_choice_for_display(&paths, None, &failed, &host)
        } else {
            worker_engine_choice_for(&paths, None, &failed, &host)
        }
    };
    assert_eq!(listed(true), listed(false));
    assert_eq!(chosen(true), chosen(false));
    assert!(chosen(true).is_some());
    // A file that is not on the list, in a nested folder of a changed install: both see it
    // once the earlier answer is not used (a changed top folder here).
    fs::write(engine.join("stray.bin"), b"stray").unwrap();
    assert_eq!(listed(true), listed(false));
    assert!(listed(true)
        .iter()
        .any(|(id, reinstall, _)| id == "gpu" && *reinstall));
    assert_eq!(chosen(true), chosen(false));
    assert!(chosen(true).is_none());
}

/// The engine checks one window refresh makes: the installed-engine list and the worker
/// choice each check every installed engine's files against its signed list (sizes only).
#[test]
#[ignore = "manual timing benchmark; run with --ignored --nocapture"]
fn benchmark_engine_snapshot_checks() {
    let root = tempfile::tempdir().unwrap();
    let id = "gpu";
    let (paths, engine) = setup_cached_check_engine(root.path(), id);
    for dir in 0..300 {
        fs::create_dir_all(engine.join(format!("_internal/pkg{dir}"))).unwrap();
    }
    for i in 0..4_411 {
        fs::write(
            engine.join(format!("_internal/pkg{}/resource-{i}", i % 300)),
            b"x",
        )
        .unwrap();
    }
    write_test_engine_meta(&paths.next_root, id);
    let config = UpdateConfig {
        public_key: String::new(),
        feed: String::new(),
        backend: "cpu".into(),
        engine_id: String::new(),
        kind: String::new(),
    };
    let host = compiled_host();
    let failed = HashSet::new();
    let run = |display: bool| {
        let start = std::time::Instant::now();
        let listed = if display {
            crate::engine_manager::list_installed_engines_for_display(
                &paths,
                &config,
                None,
                std::env::consts::OS,
                std::env::consts::ARCH,
            )
        } else {
            crate::engine_manager::list_installed_engines_for(
                &paths,
                &config,
                None,
                std::env::consts::OS,
                std::env::consts::ARCH,
            )
        };
        let choice = if display {
            worker_engine_choice_for_display(&paths, None, &failed, &host)
        } else {
            worker_engine_choice_for(&paths, None, &failed, &host)
        };
        assert!(listed
            .iter()
            .any(|engine| engine.id == id && !engine.needs_reinstall));
        assert!(choice.is_some());
        start.elapsed().as_secs_f64() * 1000.0
    };
    run(true);
    for _ in 0..9 {
        let exact = run(false);
        let display = run(true);
        println!("exact_ms={exact:.3} display_ms={display:.3}");
    }
    // Where the exact time goes, for one engine.
    for _ in 0..3 {
        let start = std::time::Instant::now();
        let meta = read_engine_meta(&paths.next_root, id).unwrap();
        let meta_ms = start.elapsed().as_secs_f64() * 1000.0;
        let start = std::time::Instant::now();
        let root = engine_install_root(&paths.next_root, id).unwrap();
        let files = signed_engine_files(&root, id, &meta.os, &meta.arch).unwrap();
        let list_ms = start.elapsed().as_secs_f64() * 1000.0;
        let start = std::time::Instant::now();
        assert!(check_engine_directory_files(
            &root.join("engine"),
            &files,
            false
        ));
        let walk_ms = start.elapsed().as_secs_f64() * 1000.0;
        println!("meta_ms={meta_ms:.3} signed_list_ms={list_ms:.3} walk_ms={walk_ms:.3}");
    }
}

#[test]
fn second_start_check_of_unchanged_engine_still_hashes_code_files() {
    let root = tempfile::tempdir().unwrap();
    let id = "gpu";
    let (paths, _engine) = setup_cached_check_engine(root.path(), id);
    let mut failed = HashSet::new();

    reset_engine_file_hash_count();
    assert_eq!(verify_active_engine_at_start(&paths, &mut failed), None);
    assert_eq!(engine_file_hash_count(), 2);

    // Every start hashes code files again rather than trusting a same-tick mtime+size shortcut.
    reset_engine_file_hash_count();
    let (choice, verification_failed) = verified_worker_engine_choice(&paths, None, &mut failed);
    assert!(!verification_failed);
    assert_eq!(choice.and_then(|(_, chosen)| chosen).as_deref(), Some(id));
    assert_eq!(engine_file_hash_count(), 2);
}

#[test]
fn changing_code_file_bytes_with_same_length_and_restored_mtime_rehashes_and_fails() {
    let root = tempfile::tempdir().unwrap();
    let id = "gpu";
    let (paths, engine) = setup_cached_check_engine(root.path(), id);
    let mut failed = HashSet::new();

    reset_engine_file_hash_count();
    assert_eq!(verify_active_engine_at_start(&paths, &mut failed), None);
    assert_eq!(engine_file_hash_count(), 2);

    let lib = engine.join("_internal/library.dylib");
    let orig_mtime = fs::metadata(&lib).unwrap().modified().unwrap();

    let mut file = fs::OpenOptions::new().write(true).open(&lib).unwrap();
    file.write_all(b"evil1").unwrap();
    file.set_modified(orig_mtime).unwrap();
    drop(file);

    assert_eq!(fs::metadata(&lib).unwrap().len(), 5);
    assert_eq!(fs::metadata(&lib).unwrap().modified().unwrap(), orig_mtime);

    reset_engine_file_hash_count();
    assert_eq!(
        verify_active_engine_at_start(&paths, &mut failed).as_deref(),
        Some(id)
    );
    assert!(engine_file_hash_count() >= 1);
}

#[test]
fn replacing_code_file_by_rename_hashes_again() {
    let root = tempfile::tempdir().unwrap();
    let id = "gpu";
    let (paths, engine) = setup_cached_check_engine(root.path(), id);
    let mut failed = HashSet::new();

    reset_engine_file_hash_count();
    assert_eq!(verify_active_engine_at_start(&paths, &mut failed), None);
    assert_eq!(engine_file_hash_count(), 2);

    let replacement = root.path().join("replacement.dylib");
    fs::write(&replacement, b"lib-1").unwrap();
    fs::rename(&replacement, engine.join("_internal/library.dylib")).unwrap();

    reset_engine_file_hash_count();
    assert_eq!(verify_active_engine_at_start(&paths, &mut failed), None);
    assert_eq!(engine_file_hash_count(), 2);
}

#[test]
fn full_check_after_code_check_still_hashes_everything() {
    let root = tempfile::tempdir().unwrap();
    let id = "gpu";
    let (paths, _engine) = setup_cached_check_engine(root.path(), id);
    let meta = read_engine_meta(&paths.next_root, id).unwrap();
    let mut failed = HashSet::new();

    reset_engine_file_hash_count();
    full_verify_engine_files(&paths.next_root, id, &meta).unwrap();
    assert_eq!(engine_file_hash_count(), 3);

    reset_engine_file_hash_count();
    assert_eq!(verify_active_engine_at_start(&paths, &mut failed), None);
    assert_eq!(engine_file_hash_count(), 2);

    reset_engine_file_hash_count();
    full_verify_engine_files(&paths.next_root, id, &meta).unwrap();
    assert_eq!(engine_file_hash_count(), 3);

    reset_engine_file_hash_count();
    assert_eq!(verify_active_engine_at_start(&paths, &mut failed), None);
    assert_eq!(engine_file_hash_count(), 2);
}

#[test]
fn changed_expected_sha256_in_metadata_does_not_trust_prior_check() {
    let root = tempfile::tempdir().unwrap();
    let id = "gpu";
    let (paths, _engine) = setup_cached_check_engine(root.path(), id);
    let original_meta = read_engine_meta(&paths.next_root, id).unwrap();
    let mut failed = HashSet::new();

    reset_engine_file_hash_count();
    assert_eq!(verify_active_engine_at_start(&paths, &mut failed), None);
    assert_eq!(engine_file_hash_count(), 2);

    let mut changed = original_meta.files.clone();
    let lib_entry = changed
        .iter_mut()
        .find(|entry| entry.path == "_internal/library.dylib")
        .unwrap();
    lib_entry.sha256 = "0".repeat(64);
    // meta.json is not what the start checks: a changed digest there changes nothing.
    write_engine_meta(
        &paths.next_root,
        &EngineMeta {
            files: changed.clone(),
            ..original_meta.clone()
        },
    )
    .unwrap();
    reset_engine_file_hash_count();
    assert_eq!(verify_active_engine_at_start(&paths, &mut failed), None);
    assert_eq!(engine_file_hash_count(), 2);

    // A signed list with another digest fails immediately.
    crate::engine_files::test_signing::write_list(&paths.next_root, id, &changed);
    reset_engine_file_hash_count();
    assert_eq!(
        verify_active_engine_at_start(&paths, &mut failed).as_deref(),
        Some(id)
    );
    assert!(engine_file_hash_count() >= 1);

    // Restoring the original list verifies and hashes code files again.
    failed.clear();
    write_engine_meta(&paths.next_root, &original_meta).unwrap();
    crate::engine_files::test_signing::write_list(&paths.next_root, id, &original_meta.files);
    fs::write(paths.next_root.join("active-engine.txt"), id).unwrap();

    reset_engine_file_hash_count();
    assert_eq!(verify_active_engine_at_start(&paths, &mut failed), None);
    assert_eq!(engine_file_hash_count(), 2);
}

#[test]
fn failed_installed_compiled_engine_is_not_selected_again() {
    let installed = vec![("compiled".to_owned(), PathBuf::from("/installed/worker"))];
    let failed = HashSet::from(["compiled".to_owned()]);
    assert_eq!(
        choose_installed_engine(&installed, Some("compiled"), "compiled", &failed),
        None
    );
    assert_eq!(
        choose_installed_engine(&installed, None, "compiled", &failed),
        None
    );
    let bundled = PathBuf::from("/bundle/worker");
    assert_eq!(
        choose_worker_executable(&installed, None, "compiled", &failed, Some(bundled.clone())),
        Some((bundled, None))
    );
    assert_eq!(
        choose_worker_executable(&installed, Some("compiled"), "compiled", &failed, None),
        None
    );
}

#[test]
fn a_damaged_compiled_copy_keeps_the_valid_selected_engine() {
    let installed = vec![
        ("cuda".to_owned(), PathBuf::from("/engines/cuda/worker")),
        (
            "compiled".to_owned(),
            PathBuf::from("/engines/compiled/worker"),
        ),
    ];
    let failed = HashSet::from(["compiled".to_owned()]);
    assert_eq!(
        choose_worker_executable(
            &installed,
            Some("cuda"),
            "compiled",
            &failed,
            Some(PathBuf::from("/bundle/worker"))
        ),
        Some((
            PathBuf::from("/engines/cuda/worker"),
            Some("cuda".to_owned())
        ))
    );
}

#[test]
fn staged_engine_verifies_before_replacing_existing_engine() {
    let root = tempfile::tempdir().unwrap();
    let (engine, public_key) = engine_fixture(root.path());
    let existing = root.path().join("engines").join(&engine.id).join("engine");
    fs::create_dir_all(&existing).unwrap();
    fs::write(existing.join("old"), b"previous").unwrap();
    let failed = install_verified_engine(
        root.path(),
        &engine.id,
        root.path(),
        &engine,
        &public_key,
        |exe| {
            assert_eq!(fs::read(exe).unwrap(), b"worker");
            assert_eq!(fs::read(existing.join("old")).unwrap(), b"previous");
            Err(invalid("handshake failed"))
        },
    );
    assert!(failed.is_err());
    assert_eq!(fs::read(existing.join("old")).unwrap(), b"previous");
    let installed = install_verified_engine(
        root.path(),
        &engine.id,
        root.path(),
        &engine,
        &public_key,
        |exe| {
            assert_eq!(fs::read(exe).unwrap(), b"worker");
            assert_eq!(fs::read(existing.join("old")).unwrap(), b"previous");
            Ok(())
        },
    )
    .unwrap();
    assert_eq!(fs::read(installed).unwrap(), b"worker");
    assert!(!existing.join("old").exists());
}

#[test]
fn app_update_replacing_running_same_id_engine_stops_worker_before_moving_its_folder() {
    let root = tempfile::tempdir().unwrap();
    let paths = crate::paths::AppPaths::under(root.path());
    let state = Arc::new(AppState::from_paths(paths.clone()).unwrap());
    let downloads = root.path().join("downloads");
    fs::create_dir_all(&downloads).unwrap();
    let (engine, public_key) = engine_fixture(&downloads);
    let id = engine.id.clone();
    let backend = if cfg!(windows) { "cuda" } else { "rocm" };
    let config = UpdateConfig {
        public_key,
        feed: "https://localsr.com/updates".into(),
        backend: backend.into(),
        engine_id: id.clone(),
        kind: "native".into(),
    };
    let worker = paths
        .next_root
        .join("engines")
        .join(&id)
        .join("engine")
        .join(worker_executable_name());
    fs::create_dir_all(worker.parent().unwrap()).unwrap();
    fs::write(&worker, b"old").unwrap();
    write_engine_meta(
        &paths.next_root,
        &EngineMeta {
            id: id.clone(),
            backend: backend.into(),
            os: std::env::consts::OS.into(),
            arch: std::env::consts::ARCH.into(),
            protocol_version: PROTOCOL_VERSION,
            handshake_passed: true,
            verified_install: true,
            version: "0.3.6-beta".into(),
            files: test_engine_files(&paths.next_root, &id),
        },
    )
    .unwrap();
    // Corrupt the size of the installed file while keeping it active so the same-id
    // update must replace `engines/<id>` while the worker is still running from it.
    fs::write(&worker, b"old-corrupt").unwrap();
    fs::write(paths.next_root.join("active-engine.txt"), &id).unwrap();
    *lock(&state.worker.verified_run).unwrap() = Some(worker::VerifiedRun::for_test(
        worker.clone(),
        Some(id.clone()),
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
            // The old folder is still in place when the running worker is asked to stop.
            let seen = fs::read(&worker).ok();
            state.worker.pid.store(0, Ordering::SeqCst);
            seen
        })
    };

    let _engine_files = lock(&state.worker.engine_files).unwrap();
    let mut stopped_for_engine = false;
    let (_, swap) = prepare_update_engine_for(
        &config,
        &id,
        backend,
        Some(&engine),
        EngineFrom::Parts,
        &downloads,
        &paths.next_root,
        || panic!("damaged active same-id engine must be replaced from the update package"),
        |_| Ok(()),
        |files| {
            Some(EngineMeta {
                id: id.clone(),
                backend: backend.into(),
                os: std::env::consts::OS.into(),
                arch: std::env::consts::ARCH.into(),
                protocol_version: PROTOCOL_VERSION,
                handshake_passed: true,
                verified_install: true,
                version: "0.3.7-beta".into(),
                files: files.to_vec(),
            })
        },
        Some("0.3.7-beta"),
        || stop_running_engine_for_publish(&state, &id, &mut stopped_for_engine),
    )
    .unwrap();
    assert!(stopped_for_engine);
    assert_eq!(observer.join().unwrap(), Some(b"old-corrupt".to_vec()));
    assert_eq!(fs::read(&worker).unwrap(), b"worker");
    swap.unwrap().rollback().unwrap();
    assert_eq!(fs::read(&worker).unwrap(), b"old-corrupt");
}

fn debian(config: UpdateConfig) -> UpdateConfig {
    UpdateConfig {
        kind: "deb".into(),
        ..config
    }
}

#[test]
fn a_deb_reads_its_native_edition_in_the_feed_but_never_updates_itself() {
    let deb = debian(configured("KEY", "cpu"));
    assert!(deb.installed_by_package_manager());
    assert!(require_self_update(&deb, false).is_err());
    let feed = deb.feed_config();
    assert_eq!(feed.kind, "native");
    assert!(!feed.installed_by_package_manager());
    assert_eq!(
        (&feed.public_key, &feed.backend, &feed.engine_id, &feed.feed),
        (&deb.public_key, &deb.backend, &deb.engine_id, &deb.feed)
    );
    // The installed identity stays the .deb's own: release CI and the count report it.
    assert!(deb.target().ends_with("-cpu-deb"));
    assert_eq!(identity(&deb, false)["kind"], "deb");
    assert_eq!(identity(&deb, false)["enabled"], true);
    for kind in ["native", "portable"] {
        let config = UpdateConfig {
            kind: kind.into(),
            ..configured("KEY", "cpu")
        };
        assert!(!config.installed_by_package_manager());
        assert!(require_self_update(&config, false).is_ok());
        assert_eq!(config.feed_config().kind, kind);
    }
}

#[test]
fn a_deb_trusts_only_the_signed_native_entry_it_reads() {
    let (native, contract) = statement_contract();
    let deb = debian(native);
    let target = "linux-x86_64-rocm-native";
    // As itself the .deb matches no signed entry: the feed has none for `deb`.
    assert!(validate_contract(&deb, "beta", "0.3.7-beta", &contract).is_err());
    assert!(verify_statement(&deb, target, "beta", "0.3.7-beta", "0.3.6-beta", &contract).is_err());
    let feed = deb.feed_config();
    validate_contract(&feed, "beta", "0.3.7-beta", &contract).unwrap();
    verify_statement(&feed, target, "beta", "0.3.7-beta", "0.3.6-beta", &contract).unwrap();
}

#[test]
fn a_deb_shows_a_newer_release_without_anything_to_download() {
    let mut status = UpdateStatus {
        size: 300,
        ..Default::default()
    };
    show_report_only_update(&mut status, true);
    assert_eq!(status.stage, "available");
    assert_eq!(status.size, 0);
    assert!(status.message.contains("apt"), "{}", status.message);
}

#[test]
fn a_portable_copy_reports_a_newer_release_and_never_downloads_or_installs_it() {
    // Every edition's kind, the existing `portable` kind (the unpacked Linux host) too: a
    // portable copy is a state found at start, not an update kind.
    for kind in ["native", "portable"] {
        let config = UpdateConfig {
            kind: kind.into(),
            ..configured("KEY", "cpu")
        };
        let refusal = require_self_update(&config, true).unwrap_err().to_string();
        assert!(
            refusal.contains(
                "This is a portable copy of LocalSR. Download the new zip from the download \
                 page and move the folder LocalSR-Data into it."
            ),
            "{refusal}"
        );
        // It reads the same signed entry as an installed copy of its edition.
        assert_eq!(config.feed_config().kind, kind);
    }
    let mut status = UpdateStatus {
        size: 300,
        portable: true,
        ..Default::default()
    };
    show_report_only_update(&mut status, false);
    assert_eq!(status.stage, "available");
    assert_eq!(status.size, 0);
    assert_eq!(status.message, crate::portable_copy::update_message());
    assert_eq!(serde_json::to_value(&status).unwrap()["portable"], true);
}

/// An engine as an updater of 0.4.0 to 0.5.0 leaves it: files under engines/<id>/engine,
/// active-engine.txt naming it, no meta.json (the 0.5.2 Windows CUDA incident).
fn engine_from_older_updater(next_root: &Path, id: &str) -> PathBuf {
    let engine = next_root.join("engines").join(id).join("engine");
    fs::create_dir_all(engine.join("_internal")).unwrap();
    fs::write(engine.join(worker_executable_name()), b"worker").unwrap();
    fs::write(engine.join("_internal/torch_cuda.dll"), b"library").unwrap();
    fs::write(next_root.join("active-engine.txt"), id).unwrap();
    engine
}

/// The signed list a release publishes for the files now in engine `id`'s folder.
fn release_list_for(
    next_root: &Path,
    id: &str,
    backend: &str,
) -> crate::engine_files::EngineFileList {
    use crate::engine_files::test_signing;
    let part = crate::engine_payload::ManifestPart {
        filename: "engine.tar.gz.part-0001".into(),
        size: 1,
        sha256: "0".repeat(64),
    };
    let (bytes, signature) = test_signing::signed_list(
        id,
        std::env::consts::OS,
        std::env::consts::ARCH,
        backend,
        &[part],
        &test_engine_files(next_root, id),
    );
    crate::engine_files::EngineFileList::verify(&bytes, &signature, &test_signing::public_key())
        .unwrap()
}

fn anchor(
    next_root: &Path,
    id: &str,
    list: &crate::engine_files::EngineFileList,
    compiled: &str,
    handshake: bool,
) -> AppResult<()> {
    anchor_installed_engine(
        next_root,
        id,
        list,
        compiled,
        std::env::consts::OS,
        std::env::consts::ARCH,
        |_| handshake,
    )
}

#[test]
fn an_engine_installed_by_an_older_updater_is_recorded_after_a_handshake_and_then_used() {
    let root = tempfile::tempdir().unwrap();
    let paths = crate::paths::AppPaths::under(root.path());
    let id = "windows-x86_64-cuda-new";
    let engine = engine_from_older_updater(&paths.next_root, id);
    // Without metadata a host ignores it: with no bundled engine, nothing would run.
    assert_eq!(active_engine_for_distribution(&paths, false, id), None);
    let list = release_list_for(&paths.next_root, id, "CUDA");

    let mut checked = None;
    anchor_installed_engine(
        &paths.next_root,
        id,
        &list,
        id,
        std::env::consts::OS,
        std::env::consts::ARCH,
        |executable| {
            checked = Some(executable.to_path_buf());
            true
        },
    )
    .unwrap();
    assert_eq!(checked, Some(engine.join(worker_executable_name())));
    let meta = read_engine_meta(&paths.next_root, id).unwrap();
    assert!(meta.handshake_passed && meta.verified_install);
    assert_eq!(meta.backend, "cuda");
    assert_eq!(meta.files, list.files);
    assert_eq!(
        active_engine_for_distribution(&paths, false, id),
        Some(engine.join(worker_executable_name()))
    );
    // Once it has a list it is not recorded again.
    assert!(anchor(&paths.next_root, id, &list, id, true).is_err());
}

#[test]
fn adoption_leaves_alone_what_it_cannot_vouch_for() {
    let root = tempfile::tempdir().unwrap();
    let paths = crate::paths::AppPaths::under(root.path());
    let id = "windows-x86_64-cuda-new";
    engine_from_older_updater(&paths.next_root, id);
    let list = release_list_for(&paths.next_root, id, "CUDA");
    let unlisted = || {
        read_engine_meta(&paths.next_root, id).is_none()
            && engine_lacks_file_list(&paths.next_root, id)
    };

    // A failed handshake records nothing.
    assert!(anchor(&paths.next_root, id, &list, id, false).is_err());
    assert!(unlisted());
    // Another id than the one this host was built for, or a host without one.
    assert!(anchor(
        &paths.next_root,
        id,
        &list,
        "windows-x86_64-cuda-other",
        true
    )
    .is_err());
    assert!(anchor(&paths.next_root, id, &list, "", true).is_err());
    assert!(unlisted());
    // A list of another engine.
    let other = release_list_for(&paths.next_root, id, "CUDA");
    let foreign = {
        let other_id = "windows-x86_64-cuda-other";
        let mut moved = other.clone();
        moved.engine_id = other_id.into();
        moved
    };
    assert!(anchor(&paths.next_root, id, &foreign, id, true).is_err());
    assert!(unlisted());
    // An engine with metadata, even invalid, is not recorded anew.
    fs::write(
        paths.next_root.join("engines").join(id).join("meta.json"),
        b"{}",
    )
    .unwrap();
    assert!(anchor(&paths.next_root, id, &list, id, true).is_err());
    assert!(engine_lacks_file_list(&paths.next_root, id));
}

#[cfg(unix)]
#[test]
fn adoption_refuses_an_engine_with_a_link() {
    let root = tempfile::tempdir().unwrap();
    let paths = crate::paths::AppPaths::under(root.path());
    let id = "linux-x86_64-cuda-new";
    let engine = engine_from_older_updater(&paths.next_root, id);
    let list = release_list_for(&paths.next_root, id, "CUDA");
    std::os::unix::fs::symlink("/etc/passwd", engine.join("_internal/linked")).unwrap();
    assert!(anchor(&paths.next_root, id, &list, id, true).is_err());
    // Its files cannot match a list: it is marked for reinstallation, not recorded.
    let meta = read_engine_meta(&paths.next_root, id).unwrap();
    assert!(!meta.verified_install && !meta.handshake_passed);
    assert!(engine_lacks_file_list(&paths.next_root, id));
    assert_eq!(active_engine_for_distribution(&paths, false, id), None);
}

#[test]
fn an_engine_whose_files_differ_from_its_signed_list_is_marked_for_reinstallation() {
    let offered = |paths: &crate::paths::AppPaths, compiled: &str| {
        crate::engine_manager::engines_without_file_list(
            &paths.next_root,
            compiled,
            std::env::consts::OS,
            std::env::consts::ARCH,
        )
    };
    // Without metadata, as an updater of 0.4.0 to 0.5.0 left it.
    let root = tempfile::tempdir().unwrap();
    let paths = crate::paths::AppPaths::under(root.path());
    let id = "windows-x86_64-cuda-new";
    let engine = engine_from_older_updater(&paths.next_root, id);
    let list = release_list_for(&paths.next_root, id, "CUDA");
    fs::write(engine.join("_internal/torch_cuda.dll"), b"changed").unwrap();
    assert_eq!(offered(&paths, id), vec![id.to_owned()]);
    assert!(anchor_installed_engine(
        &paths.next_root,
        id,
        &list,
        id,
        std::env::consts::OS,
        std::env::consts::ARCH,
        |_| panic!("an engine whose files differ is not started"),
    )
    .is_err());
    let meta = read_engine_meta(&paths.next_root, id).unwrap();
    assert!(!meta.verified_install && !meta.handshake_passed);
    assert_eq!((meta.id.as_str(), meta.backend.as_str()), (id, "cuda"));
    assert!(engine_lacks_file_list(&paths.next_root, id));
    assert!(offered(&paths, id).is_empty());
    assert_eq!(active_engine_for_distribution(&paths, false, id), None);
    // Its files put back, it stays marked until it is installed again.
    fs::write(engine.join("_internal/torch_cuda.dll"), b"library").unwrap();
    assert!(anchor(&paths.next_root, id, &list, id, true).is_err());
    assert!(engine_lacks_file_list(&paths.next_root, id));
    assert_eq!(active_engine_for_distribution(&paths, false, id), None);

    // With metadata, as 0.5.2 to 0.6 wrote it: a file of the list is missing.
    let recorded = |next_root: &Path, id: &str| {
        write_engine_meta(
            next_root,
            &EngineMeta {
                id: id.into(),
                backend: "cuda".into(),
                os: std::env::consts::OS.into(),
                arch: std::env::consts::ARCH.into(),
                protocol_version: PROTOCOL_VERSION,
                handshake_passed: true,
                verified_install: true,
                version: "0.6.3-beta".into(),
                files: test_engine_files(next_root, id),
            },
        )
        .unwrap();
    };
    let root = tempfile::tempdir().unwrap();
    let paths = crate::paths::AppPaths::under(root.path());
    let id = "gpu";
    let engine = paths.next_root.join("engines/gpu/engine");
    fs::create_dir_all(engine.join("_internal")).unwrap();
    fs::write(engine.join(worker_executable_name()), b"worker").unwrap();
    fs::write(engine.join("_internal/library.dll"), b"library").unwrap();
    recorded(&paths.next_root, id);
    let list = release_list_for(&paths.next_root, id, "CUDA");
    fs::remove_file(engine.join("_internal/library.dll")).unwrap();
    assert_eq!(offered(&paths, "other"), vec![id.to_owned()]);
    assert!(anchor(&paths.next_root, id, &list, "other", true).is_err());
    let meta = read_engine_meta(&paths.next_root, id).unwrap();
    assert!(!meta.verified_install);
    assert_eq!(meta.backend, "cuda");
    assert!(engine_lacks_file_list(&paths.next_root, id));
    assert!(offered(&paths, "other").is_empty());

    // A list that names another engine says nothing about these files: it waits.
    let root = tempfile::tempdir().unwrap();
    let paths = crate::paths::AppPaths::under(root.path());
    let engine = paths.next_root.join("engines/gpu/engine");
    fs::create_dir_all(&engine).unwrap();
    fs::write(engine.join(worker_executable_name()), b"worker").unwrap();
    recorded(&paths.next_root, id);
    let mut foreign = release_list_for(&paths.next_root, id, "CUDA");
    foreign.engine_id = "other".into();
    assert!(anchor(&paths.next_root, id, &foreign, "other", true).is_err());
    assert!(
        read_engine_meta(&paths.next_root, id)
            .unwrap()
            .verified_install
    );
    assert_eq!(offered(&paths, "other"), vec![id.to_owned()]);
}

#[test]
fn an_engine_recorded_by_an_earlier_version_waits_for_its_signed_list_and_is_then_started() {
    let root = tempfile::tempdir().unwrap();
    let paths = crate::paths::AppPaths::under(root.path());
    let id = "gpu";
    let engine = paths.next_root.join("engines/gpu/engine");
    fs::create_dir_all(engine.join("_internal")).unwrap();
    fs::write(engine.join(worker_executable_name()), b"worker").unwrap();
    fs::write(engine.join("_internal/library.dll"), b"library").unwrap();
    // meta.json as 0.5.2 to 0.6 write it, and no list.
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
            version: "0.6.3-beta".into(),
            files: test_engine_files(&paths.next_root, id),
        },
    )
    .unwrap();
    fs::write(paths.next_root.join("active-engine.txt"), id).unwrap();

    // Not started, and neither marked for reinstallation nor deactivated.
    let mut failed = HashSet::new();
    assert_eq!(verify_active_engine_at_start(&paths, &mut failed), None);
    assert!(failed.is_empty());
    assert_eq!(active_engine_for_distribution(&paths, false, id), None);
    assert!(
        read_engine_meta(&paths.next_root, id)
            .unwrap()
            .verified_install
    );
    assert!(paths.next_root.join("active-engine.txt").exists());

    // With the files the list names it is recorded, and started from then on.
    let list = release_list_for(&paths.next_root, id, "CUDA");
    anchor(&paths.next_root, id, &list, "other", false).unwrap();
    assert!(!engine_lacks_file_list(&paths.next_root, id));
    assert_eq!(
        read_engine_meta(&paths.next_root, id).unwrap().files,
        list.files
    );
    assert_eq!(
        active_engine_for_distribution(&paths, false, id),
        Some(engine.join(worker_executable_name()))
    );
    assert_eq!(verify_active_engine_at_start(&paths, &mut failed), None);
    assert!(full_verify_engine_files(
        &paths.next_root,
        id,
        &read_engine_meta(&paths.next_root, id).unwrap()
    )
    .is_ok());
}

#[test]
fn a_removed_or_replaced_list_does_not_make_a_changed_engine_start() {
    let root = tempfile::tempdir().unwrap();
    let paths = crate::paths::AppPaths::under(root.path());
    let id = "gpu";
    let engine = paths.next_root.join("engines/gpu/engine");
    fs::create_dir_all(&engine).unwrap();
    fs::write(engine.join(worker_executable_name()), b"worker").unwrap();
    write_test_engine_meta(&paths.next_root, id);
    fs::write(paths.next_root.join("active-engine.txt"), id).unwrap();
    let list_path = paths
        .next_root
        .join("engines/gpu")
        .join(crate::engine_files::SIGNED_LIST_FILE);

    // A list for these files signed by another key.
    fs::write(engine.join(worker_executable_name()), b"other!").unwrap();
    let mut meta = read_engine_meta(&paths.next_root, id).unwrap();
    meta.files = test_engine_files(&paths.next_root, id);
    write_engine_meta(&paths.next_root, &meta).unwrap();
    let (bytes, _) = crate::engine_files::test_signing::signed_list(
        id,
        std::env::consts::OS,
        std::env::consts::ARCH,
        "CPU",
        &[crate::engine_payload::ManifestPart {
            filename: "engine.tar.gz.part-0001".into(),
            size: 1,
            sha256: "0".repeat(64),
        }],
        &meta.files,
    );
    fs::write(
        &list_path,
        serde_json::to_vec(&serde_json::json!({
            "document": String::from_utf8(bytes.clone()).unwrap(),
            "signature": crate::engine_files::test_signing::sign_with_another_key(&bytes),
        }))
        .unwrap(),
    )
    .unwrap();
    assert!(full_verify_engine_files(&paths.next_root, id, &meta).is_err());
    let mut failed = HashSet::new();
    assert_eq!(
        verify_active_engine_at_start(&paths, &mut failed).as_deref(),
        Some(id)
    );

    // Without its list a recorded engine is not started either, and a later list from the
    // release does not match the changed file.
    fs::remove_file(&list_path).unwrap();
    let mut failed = HashSet::new();
    assert_eq!(verify_active_engine_at_start(&paths, &mut failed), None);
    assert_eq!(active_engine_for_distribution(&paths, false, id), None);
}

/// The new host's half of `scripts/upgrade_check.py`: after an older release's own updater
/// installed this release's engine under `LSR_PROBE_ROOT`, the host must check it against
/// the signed file list the feed names (which that updater ignored), record it, start it
/// (a real handshake) and choose it.
#[test]
#[ignore = "run by scripts/upgrade_check.py on an engine an older updater installed"]
fn upgrade_check_the_new_host_records_and_starts_the_engine_an_older_updater_installed() {
    let setting = |name: &str| std::env::var(name).unwrap_or_else(|_| panic!("{name} is not set"));
    let paths = crate::paths::AppPaths::under(Path::new(&setting("LSR_PROBE_ROOT")));
    let id = setting("LSR_PROBE_ENGINE_ID");
    let public_key = setting("LSR_PROBE_PUBLIC_KEY");
    let feed: serde_json::Value =
        serde_json::from_slice(&fs::read(setting("LSR_PROBE_FEED")).unwrap()).unwrap();
    let contract: ReleaseContract =
        serde_json::from_value(feed["platforms"][setting("LSR_PROBE_KEY")]["localsr"].clone())
            .unwrap_or_else(|error| panic!("PROBE FAILED: the feed entry: {error}"));
    let file = contract
        .engine
        .as_ref()
        .and_then(|engine| engine.files.clone())
        .unwrap_or_else(|| panic!("PROBE FAILED: the feed names no engine file list"));
    let list = read_verified(
        &Path::new(&setting("LSR_PROBE_FILES")).join(&file.name),
        &file,
        &public_key,
    )
    .and_then(|bytes| {
        crate::engine_files::EngineFileList::verify(&bytes, &file.signature, &public_key)
    })
    .unwrap_or_else(|error| panic!("PROBE FAILED: the engine file list: {error}"));
    let work = tempfile::tempdir().unwrap();
    let mut handshake = String::from("not run");
    if engine_lacks_file_list(&paths.next_root, &id) {
        let recorded = anchor_installed_engine(
            &paths.next_root,
            &id,
            &list,
            &id,
            std::env::consts::OS,
            std::env::consts::ARCH,
            |executable| {
                let result = crate::headless_smoke::run_worker_handshake(
                    executable,
                    Duration::from_secs(300),
                    true,
                    work.path(),
                );
                handshake = match &result {
                    Ok(info) => format!("passed: {info:?}"),
                    Err(error) => format!("failed: {error}"),
                };
                result.is_ok()
            },
        );
        assert!(
            recorded.is_ok(),
            "PROBE FAILED: the host did not record the engine ({recorded:?}); handshake {handshake}"
        );
    } else {
        // 0.7.0+ updaters write `engine-files.signed.json` themselves at publish time.
        let engine_root = engine_install_root(&paths.next_root, &id).unwrap();
        let installed = crate::engine_files::installed(
            &engine_root,
            &id,
            std::env::consts::OS,
            std::env::consts::ARCH,
            &public_key,
        );
        match installed {
            crate::engine_files::Installed::Signed(installed_list) => {
                assert_eq!(
                    installed_list.files, list.files,
                    "PROBE FAILED: installed signed file list differs from candidate feed list"
                );
            }
            _ => panic!("PROBE FAILED: installed engine file list failed verification"),
        }
        let engine_dir = engine_root.join("engine");
        verify_engine_directory(&engine_dir, &list.files, EngineCheck::Full)
            .unwrap_or_else(|error| panic!("PROBE FAILED: engine file check failed: {error}"));
        let executable = engine_executable_path(&paths.next_root, &id)
            .unwrap_or_else(|| panic!("PROBE FAILED: installed engine has no worker"));
        let result = crate::headless_smoke::run_worker_handshake(
            &executable,
            Duration::from_secs(300),
            true,
            work.path(),
        );
        handshake = match &result {
            Ok(info) => format!("passed: {info:?}"),
            Err(error) => format!("failed: {error}"),
        };
        assert!(
            result.is_ok(),
            "PROBE FAILED: worker handshake failed: {handshake}"
        );
        if read_engine_meta(&paths.next_root, &id).is_none() {
            write_engine_meta(
                &paths.next_root,
                &EngineMeta {
                    id: id.clone(),
                    backend: list.backend.to_ascii_lowercase(),
                    os: std::env::consts::OS.into(),
                    arch: std::env::consts::ARCH.into(),
                    protocol_version: PROTOCOL_VERSION,
                    handshake_passed: true,
                    verified_install: true,
                    version: list.version.clone(),
                    files: list.files.clone(),
                },
            )
            .unwrap();
        }
    }
    let chosen = active_engine_for_distribution(&paths, false, &id);
    assert_eq!(
        chosen,
        engine_executable_path(&paths.next_root, &id),
        "PROBE FAILED: the host does not choose the recorded engine"
    );
    println!("LSR_PROBE_HOST=engine {id} recorded and chosen; handshake {handshake}");
}

#[test]
fn whats_new_opens_the_offered_versions_release_notes() {
    // A tester found the old link on a page about 0.4.
    assert_eq!(
        discover_url_for(&serde_json::json!({}), "0.6.0-beta"),
        "https://localsr.com/release-notes/#release-v0.6.0-beta"
    );
    assert_eq!(
        discover_url_for(&serde_json::json!({}), ""),
        "https://localsr.com/release-notes/"
    );
    assert_eq!(
        discover_url_for(&serde_json::json!({}), "0.6.0\"><script>"),
        "https://localsr.com/release-notes/"
    );
    for page in [
        "https://localsr.com/somewhere/",
        "https://herrei.github.io/localsr/somewhere/",
    ] {
        assert_eq!(
            discover_url_for(&serde_json::json!({"discover_url": page}), "0.6.0-beta"),
            page
        );
    }
    assert_eq!(
        discover_url_for(
            &serde_json::json!({"discover_url": "https://localsr.com.example/somewhere/"}),
            "0.6.0-beta"
        ),
        "https://localsr.com/release-notes/"
    );
}

/// What a 0.6 updater leaves for engine `id`: the engine with the metadata 0.5.2 to 0.6
/// write, active, and no signed file list.
fn engine_from_a_0_6_update(next_root: &Path, id: &str, backend: &str, os: &str) {
    let engine = next_root.join("engines").join(id).join("engine");
    fs::create_dir_all(engine.join("_internal")).unwrap();
    fs::write(engine.join(worker_executable_name_for_os(os)), b"worker").unwrap();
    fs::write(engine.join("_internal/library.dll"), b"library").unwrap();
    write_engine_meta(
        next_root,
        &EngineMeta {
            id: id.into(),
            backend: backend.into(),
            os: os.into(),
            arch: "x86_64".into(),
            protocol_version: PROTOCOL_VERSION,
            handshake_passed: true,
            verified_install: true,
            version: "0.7.0-beta".into(),
            files: test_engine_files(next_root, id),
        },
    )
    .unwrap();
    fs::write(next_root.join("active-engine.txt"), id).unwrap();
}

#[test]
fn a_windows_cuda_host_does_not_run_the_engine_beside_it_while_its_own_waits_for_its_list() {
    // After a 0.6 update on Windows CUDA, the engine beside the app is the one the 0.6
    // installer put there; this version's engine waits for its signed file list.
    let root = tempfile::tempdir().unwrap();
    let paths = crate::paths::AppPaths::under(root.path());
    let id = "windows-x86_64-cuda-070";
    engine_from_a_0_6_update(&paths.next_root, id, "cuda", "windows");
    let bundled = root
        .path()
        .join("app/engine")
        .join(worker_executable_name());
    let host = HostEngine {
        compiled_id: id,
        backend: "cuda",
        os: "windows",
        arch: "x86_64",
        store: false,
        cuda_fallback: None,
    };
    let start =
        verified_worker_engine_start_for(&paths, Some(bundled.clone()), &mut HashSet::new(), &host);
    assert_eq!(
        start,
        EngineStart {
            choice: None,
            verification_failed: false,
            awaiting_file_list: true,
        }
    );
    assert_eq!(
        worker_engine_choice_for(&paths, Some(bundled.clone()), &HashSet::new(), &host),
        None
    );
    // Neither marked for reinstallation nor deactivated: it waits.
    assert!(engine_lacks_file_list(&paths.next_root, id));
    assert!(
        read_engine_meta(&paths.next_root, id)
            .unwrap()
            .verified_install
    );
    assert!(paths.next_root.join("active-engine.txt").exists());

    // An active CUDA engine of an earlier download waits the same way.
    let root = tempfile::tempdir().unwrap();
    let paths = crate::paths::AppPaths::under(root.path());
    engine_from_a_0_6_update(
        &paths.next_root,
        "windows-x86_64-cuda-064",
        "cuda",
        "windows",
    );
    let start =
        verified_worker_engine_start_for(&paths, Some(bundled.clone()), &mut HashSet::new(), &host);
    assert!(start.choice.is_none() && start.awaiting_file_list);
}

#[test]
fn every_other_host_runs_the_engine_its_package_carries_while_an_engine_waits() {
    // The package carries the engine it was built with and an update replaces it.
    for (backend, os) in [
        ("cpu", "windows"),
        ("directml", "windows"),
        ("cpu", "linux"),
        ("cuda", "linux"),
        ("rocm", "linux"),
        ("mps", "macos"),
    ] {
        let root = tempfile::tempdir().unwrap();
        let paths = crate::paths::AppPaths::under(root.path());
        let id = format!("{os}-x86_64-{backend}-070");
        engine_from_a_0_6_update(&paths.next_root, &id, backend, os);
        let bundled = root
            .path()
            .join("app/engine")
            .join(worker_executable_name());
        let host = HostEngine {
            compiled_id: &id,
            backend,
            os,
            arch: "x86_64",
            store: false,
            cuda_fallback: None,
        };
        let start = verified_worker_engine_start_for(
            &paths,
            Some(bundled.clone()),
            &mut HashSet::new(),
            &host,
        );
        assert_eq!(
            start.choice,
            Some((bundled.clone(), None)),
            "{backend} {os}"
        );
        assert!(!start.awaiting_file_list, "{backend} {os}");
    }
    // A development build runs what it ships.
    let root = tempfile::tempdir().unwrap();
    let paths = crate::paths::AppPaths::under(root.path());
    engine_from_a_0_6_update(
        &paths.next_root,
        "windows-x86_64-cuda-070",
        "cuda",
        "windows",
    );
    let bundled = root.path().join("worker");
    let host = HostEngine {
        compiled_id: "",
        backend: "",
        os: "windows",
        arch: "x86_64",
        store: false,
        cuda_fallback: None,
    };
    let start =
        verified_worker_engine_start_for(&paths, Some(bundled.clone()), &mut HashSet::new(), &host);
    assert_eq!(start.choice, Some((bundled, None)));
}

#[test]
fn a_windows_cuda_host_with_its_own_engine_beside_it_runs_it_when_nothing_else_can() {
    // A fresh install: nothing installed beside the data folder; the installer's engine runs.
    let root = tempfile::tempdir().unwrap();
    let paths = crate::paths::AppPaths::under(root.path());
    let bundled = engine_beside_the_app(root.path(), Some(CUDA_HOST.compiled_id));
    let start = verified_worker_engine_start_for(
        &paths,
        Some(bundled.clone()),
        &mut HashSet::new(),
        &CUDA_HOST,
    );
    assert_eq!(start.choice, Some((bundled.clone(), None)));
    assert!(!start.awaiting_file_list);
    // An engine marked for reinstallation no longer waits: the installer's engine runs.
    engine_from_a_0_6_update(&paths.next_root, CUDA_HOST.compiled_id, "cuda", "windows");
    mark_engine_without_list_for_reinstall(
        &paths.next_root,
        CUDA_HOST.compiled_id,
        "cuda",
        "windows",
        "x86_64",
    );
    let start = verified_worker_engine_start_for(
        &paths,
        Some(bundled.clone()),
        &mut HashSet::new(),
        &CUDA_HOST,
    );
    assert_eq!(start.choice, Some((bundled.clone(), None)));
    assert!(!start.awaiting_file_list);
    // A 0.7.x update the updater manages keeps the folder: trusted while the id is the same.
    let next = HostEngine {
        compiled_id: "windows-x86_64-cuda-071",
        ..CUDA_HOST
    };
    assert!(bundled_engine_is_hosts(&bundled, &CUDA_HOST));
    assert!(!bundled_engine_is_hosts(&bundled, &next));
}

#[test]
fn only_the_editions_marked_external_engine_need_their_engine_named() {
    let registry: serde_json::Value =
        serde_json::from_str(include_str!("../../../../ci/tauri-targets.json")).unwrap();
    let targets = registry["targets"].as_array().unwrap();
    assert!(!targets.is_empty());
    for target in targets {
        let os = target["platform"].as_str().unwrap();
        let backend = target["update"]["backend"].as_str().unwrap();
        let external = target["external_engine"].as_bool().unwrap_or(false);
        assert_eq!(
            bundled_engine_needs_name("some-id", backend, os, false),
            external,
            "{}",
            target["id"]
        );
    }
}

/// The engine folder an installer left beside the app, named `id` as 0.7.0's
/// `--install-engine` names it, or unnamed as every earlier installer left it.
fn engine_beside_the_app(root: &Path, id: Option<&str>) -> PathBuf {
    let engine = root.join("app").join("engine");
    fs::create_dir_all(&engine).unwrap();
    let worker = engine.join(worker_executable_name());
    fs::write(&worker, b"worker").unwrap();
    if let Some(id) = id {
        fs::write(engine.join("localsr-engine-id.txt"), id).unwrap();
    }
    worker
}

const CUDA_HOST: HostEngine<'static> = HostEngine {
    compiled_id: "windows-x86_64-cuda-070",
    backend: "cuda",
    os: "windows",
    arch: "x86_64",
    store: false,
    cuda_fallback: None,
};

#[test]
fn older_nvidia_updates_carry_the_compatible_engine() {
    let root = tempfile::tempdir().unwrap();
    let paths = crate::paths::AppPaths::under(root.path());
    let host = HostEngine {
        cuda_fallback: Some("directml"),
        ..CUDA_HOST
    };
    assert_eq!(chosen_backend_for_host(&paths, &host), "directml");
    assert_eq!(chosen_backend_for_host(&paths, &CUDA_HOST), "cuda");
}

#[test]
fn older_nvidia_skips_installed_and_bundled_cuda_and_runs_a_verified_fallback() {
    for (os, fallback) in [("windows", "directml"), ("linux", "cpu")] {
        let root = tempfile::tempdir().unwrap();
        let paths = crate::paths::AppPaths::under(root.path());
        let compiled_id = format!("{os}-x86_64-cuda-070");
        let host = HostEngine {
            compiled_id: &compiled_id,
            backend: "cuda",
            os,
            arch: "x86_64",
            store: false,
            cuda_fallback: Some(fallback),
        };
        let bundled = engine_beside_the_app(root.path(), Some(host.compiled_id));
        let fallback_id = format!("{os}-x86_64-{fallback}-070");
        for (id, backend) in [(fallback_id.as_str(), fallback), (host.compiled_id, "cuda")] {
            engine_from_a_0_6_update(&paths.next_root, id, backend, os);
            crate::engine_files::test_signing::write_list_on(
                &paths.next_root,
                id,
                &test_engine_files(&paths.next_root, id),
                os,
                host.arch,
            );
        }
        let expected = Some((
            engine_executable_path_for_os(&paths.next_root, &fallback_id, os).unwrap(),
            Some(fallback_id.clone()),
        ));
        let launch = |host: &HostEngine<'_>| {
            verified_worker_engine_start_for(
                &paths,
                Some(bundled.clone()),
                &mut HashSet::new(),
                host,
            )
        };
        let start = launch(&host);
        assert_eq!(start.choice, expected, "{os}");
        assert!(!start.verification_failed && !start.awaiting_file_list);
        assert_eq!(
            worker_engine_choice_for(&paths, Some(bundled.clone()), &HashSet::new(), &host),
            expected
        );
        let active = paths.next_root.join("active-engine.txt");
        assert_eq!(fs::read_to_string(&active).unwrap(), host.compiled_id);
        assert_eq!(
            launch(&HostEngine {
                cuda_fallback: None,
                ..host
            })
            .choice
            .unwrap()
            .1
            .as_deref(),
            Some(host.compiled_id)
        );

        // The bundle must be skipped even when no downloaded alternative can start.
        fs::remove_dir_all(paths.next_root.join("engines").join(&fallback_id)).unwrap();
        assert_eq!(launch(&host).choice, None);
        assert!(!launch(&host).awaiting_file_list);

        if os == "windows" {
            let cpu_id = "windows-x86_64-cpu-070";
            engine_from_a_0_6_update(&paths.next_root, cpu_id, "cpu", os);
            crate::engine_files::test_signing::write_list_on(
                &paths.next_root,
                cpu_id,
                &test_engine_files(&paths.next_root, cpu_id),
                os,
                host.arch,
            );
            fs::write(&active, host.compiled_id).unwrap();
            assert_eq!(launch(&host).choice.unwrap().1.as_deref(), Some(cpu_id));
        }
    }
}

#[test]
fn the_cuda_12_legacy_host_runs_its_engine_on_pascal_and_volta_and_falls_back_below() {
    let root = tempfile::tempdir().unwrap();
    let paths = crate::paths::AppPaths::under(root.path());
    let legacy = HostEngine {
        compiled_id: "linux-x86_64-cuda12-legacy-080",
        backend: "cuda12",
        os: "linux",
        arch: "x86_64",
        store: false,
        cuda_fallback: None,
    };
    let bundled = engine_beside_the_app(root.path(), Some(legacy.compiled_id));
    let launch = |host: &HostEngine<'_>| {
        verified_worker_engine_start_for(&paths, Some(bundled.clone()), &mut HashSet::new(), host)
    };
    // Pascal or Volta: the main CUDA engine is ruled out, the CUDA 12 one is the one to use.
    let pascal = HostEngine {
        cuda_fallback: Some("cuda12"),
        ..legacy
    };
    for host in [&legacy, &pascal] {
        assert!(host.allows_backend("cuda12"));
        assert_eq!(launch(host).choice, Some((bundled.clone(), None)));
        assert_eq!(chosen_backend_for_host(&paths, host), "cuda12");
    }
    assert!(!pascal.allows_backend("cuda") && legacy.allows_backend("cuda"));
    assert!(engine_id_allows_start(
        &paths,
        &pascal,
        "linux-x86_64-cuda12-legacy-079"
    ));
    assert!(!engine_id_allows_start(
        &paths,
        &pascal,
        "linux-x86_64-cuda-080"
    ));

    // Kepler or Maxwell, or a driver before 525: the CPU engine, never the bundled CUDA 12 one.
    let kepler = HostEngine {
        cuda_fallback: Some("cpu"),
        ..legacy
    };
    assert!(!kepler.allows_backend("cuda12"));
    assert!(!engine_id_allows_start(
        &paths,
        &kepler,
        "linux-x86_64-cuda12-legacy-079"
    ));
    assert_eq!(launch(&kepler).choice, None);
    assert_eq!(chosen_backend_for_host(&paths, &kepler), "cpu");
    let cpu_id = "linux-x86_64-cpu-080";
    engine_from_a_0_6_update(&paths.next_root, cpu_id, "cpu", "linux");
    crate::engine_files::test_signing::write_list_on(
        &paths.next_root,
        cpu_id,
        &test_engine_files(&paths.next_root, cpu_id),
        "linux",
        "x86_64",
    );
    assert_eq!(launch(&kepler).choice.unwrap().1.as_deref(), Some(cpu_id));

    // The main CUDA host on Pascal keeps its CPU fallback and never starts a CUDA 12 engine.
    let main = HostEngine {
        compiled_id: "linux-x86_64-cuda-080",
        backend: "cuda",
        cuda_fallback: Some("cpu"),
        ..legacy
    };
    assert!(!main.allows_backend("cuda") && !main.allows_backend("cuda12"));
    assert!(main.allows_backend("cpu") && main.allows_backend("rocm"));
}

#[test]
fn a_windows_cuda_host_runs_the_engine_its_own_installer_put_beside_it() {
    // A manual reinstall of 0.7.0 over a copy whose active engine is an older list-less
    // download: the installer's engine is this host's, and it runs.
    let root = tempfile::tempdir().unwrap();
    let paths = crate::paths::AppPaths::under(root.path());
    engine_from_a_0_6_update(
        &paths.next_root,
        "windows-x86_64-cuda-064",
        "cuda",
        "windows",
    );
    let bundled = engine_beside_the_app(root.path(), Some(CUDA_HOST.compiled_id));
    let start = verified_worker_engine_start_for(
        &paths,
        Some(bundled.clone()),
        &mut HashSet::new(),
        &CUDA_HOST,
    );
    assert_eq!(start.choice, Some((bundled.clone(), None)));
    assert!(!start.awaiting_file_list);
    assert_eq!(
        worker_engine_choice_for(&paths, Some(bundled.clone()), &HashSet::new(), &CUDA_HOST),
        Some((bundled, None))
    );
}

#[test]
fn a_windows_cuda_host_never_runs_an_engine_beside_it_that_its_installer_did_not_name() {
    for name in [None, Some("windows-x86_64-cuda-064")] {
        // Nothing installed beside the data folder, an engine marked for reinstallation:
        // the unnamed or older engine beside the app stays unused all the same.
        let root = tempfile::tempdir().unwrap();
        let paths = crate::paths::AppPaths::under(root.path());
        let bundled = engine_beside_the_app(root.path(), name);
        let start = verified_worker_engine_start_for(
            &paths,
            Some(bundled.clone()),
            &mut HashSet::new(),
            &CUDA_HOST,
        );
        assert_eq!(start.choice, None, "{name:?}");
        assert!(!start.awaiting_file_list, "{name:?}");
        engine_from_a_0_6_update(&paths.next_root, CUDA_HOST.compiled_id, "cuda", "windows");
        mark_engine_without_list_for_reinstall(
            &paths.next_root,
            CUDA_HOST.compiled_id,
            "cuda",
            "windows",
            "x86_64",
        );
        let start = verified_worker_engine_start_for(
            &paths,
            Some(bundled.clone()),
            &mut HashSet::new(),
            &CUDA_HOST,
        );
        assert_eq!(start.choice, None, "{name:?}");
        assert_eq!(
            worker_engine_choice_for(&paths, Some(bundled), &HashSet::new(), &CUDA_HOST),
            None
        );
    }
}

#[test]
fn a_store_package_runs_its_own_unnamed_engine() {
    // scripts/prepare_windows_msix.py copies the engine into the package as it is built; the
    // Store installs and updates the package whole, so nothing is left from another version.
    let root = tempfile::tempdir().unwrap();
    let bundled = engine_beside_the_app(root.path(), None);
    let store = HostEngine {
        store: true,
        ..CUDA_HOST
    };
    assert!(bundled_engine_is_hosts(&bundled, &store));
    assert!(!bundled_engine_is_hosts(&bundled, &CUDA_HOST));
}

#[test]
fn windows_install_dir_detection_preserves_custom_and_default_locations_and_strips_verbatim_prefix()
{
    assert_eq!(
        windows_install_dir_from_exe_str(r"D:\LocalSR\localsr-next.exe").as_deref(),
        Some(r"D:\LocalSR")
    );
    assert_eq!(
        windows_install_dir_from_exe_str(r"E:\Apps\My LocalSR\localsr-next.exe").as_deref(),
        Some(r"E:\Apps\My LocalSR")
    );
    assert_eq!(
        windows_install_dir_from_exe_str(r"C:\Users\alice\AppData\Local\LocalSR\localsr-next.exe")
            .as_deref(),
        Some(r"C:\Users\alice\AppData\Local\LocalSR")
    );
    assert_eq!(
        windows_install_dir_from_exe_str(r"\\?\D:\Games\LocalSR\localsr-next.exe").as_deref(),
        Some(r"D:\Games\LocalSR")
    );
    assert_eq!(
        windows_install_dir_from_exe_str(r"\\?\UNC\fileserver\apps\LocalSR\localsr-next.exe")
            .as_deref(),
        Some(r"\\fileserver\apps\LocalSR")
    );
    // Drive roots, UNC share roots, verbatim paths whose semantics change on stripping
    // (trailing dots/spaces, `.` / `..`, DOS device names, forward slashes under `\\?\`),
    // volume-GUID paths, device paths, quotes, and overlong paths are rejected.
    assert_eq!(
        windows_install_dir_from_exe_str(r"D:\localsr-next.exe"),
        None
    );
    assert_eq!(
        windows_install_dir_from_exe_str(r"\\fileserver\share\localsr-next.exe"),
        None
    );
    assert_eq!(
        windows_install_dir_from_exe_str(r"\\?\UNC\fileserver\share\localsr-next.exe"),
        None
    );
    assert_eq!(
        windows_install_dir_from_exe_str(r"\\?\D:\LocalSR.\localsr-next.exe"),
        None
    );
    assert_eq!(
        windows_install_dir_from_exe_str(r"\\?\D:\LocalSR \localsr-next.exe"),
        None
    );
    assert_eq!(
        windows_install_dir_from_exe_str(r"\\?\D:\CON\LocalSR\localsr-next.exe"),
        None
    );
    assert_eq!(
        windows_install_dir_from_exe_str(r"\\?\D:\Apps\..\LocalSR\localsr-next.exe"),
        None
    );
    assert_eq!(
        windows_install_dir_from_exe_str(r"\\?\D:\Apps/LocalSR\localsr-next.exe"),
        None
    );
    assert_eq!(
        windows_install_dir_from_exe_str(
            r"\\?\Volume{01234567-89ab-cdef-0123-456789abcdef}\LocalSR\localsr-next.exe"
        ),
        None
    );
    assert_eq!(
        windows_install_dir_from_exe_str(r"\\.\C:\LocalSR\localsr-next.exe"),
        None
    );
    assert_eq!(
        windows_install_dir_from_exe_str("D:\\Bad\"Dir\\localsr-next.exe"),
        None
    );
    let overlong = format!(r"D:\{}\localsr-next.exe", "a".repeat(245));
    assert_eq!(windows_install_dir_from_exe_str(&overlong), None);
    assert_eq!(windows_install_dir_from_exe_str("localsr-next.exe"), None);
    assert_eq!(windows_install_dir_from_exe_str(""), None);

    assert_eq!(
        windows_install_dir_from_exe(Path::new(r"\\?\E:\Apps\My LocalSR\localsr-next.exe")),
        Some(PathBuf::from(r"E:\Apps\My LocalSR"))
    );
    assert_eq!(
        windows_install_dir_from_exe(Path::new(
            r"\\?\UNC\fileserver\apps\LocalSR\localsr-next.exe"
        )),
        Some(PathBuf::from(r"\\fileserver\apps\LocalSR"))
    );
    assert_eq!(
        windows_install_dir_from_exe(Path::new("localsr-next.exe")),
        None
    );
}

#[test]
fn windows_updater_installer_args_pass_restart_engine_managed_token_and_unquoted_dir_last() {
    let args = windows_updater_installer_args(r"D:\Program Files\LocalSR", "tok-1234");
    assert_eq!(
        args,
        vec![
            "/R".to_owned(),
            "/LOCALSR_ENGINE_MANAGED=1".to_owned(),
            "/LOCALSR_UPDATE_TOKEN=tok-1234".to_owned(),
            r"/D=D:\Program Files\LocalSR".to_owned(),
        ]
    );
    // Reject tokens with spaces/quotes so they cannot break NSIS option parsing.
    let bad_token = windows_updater_installer_args(r"D:\LocalSR", "bad token'");
    assert_eq!(
        bad_token,
        vec![
            "/R".to_owned(),
            "/LOCALSR_ENGINE_MANAGED=1".to_owned(),
            r"/D=D:\LocalSR".to_owned(),
        ]
    );
}

#[test]
fn windows_pending_install_defers_engine_activation_and_restores_explicit_absent_state() {
    let root = tempfile::tempdir().unwrap();
    let next = root.path().join("next");
    let backup = next.join("backups/before-install");
    let downloads = next.join("updates");
    let intended_dir = root.path().join("Program Files/LocalSR");
    let other_dir = root.path().join("Other/LocalSR");
    fs::create_dir_all(&backup).unwrap();
    fs::create_dir_all(&downloads).unwrap();
    fs::create_dir_all(&intended_dir).unwrap();
    fs::create_dir_all(&other_dir).unwrap();
    fs::write(downloads.join(APPLICATION_FILE), b"installer").unwrap();
    fs::write(next.join("active-engine.txt"), b"prev-engine-id").unwrap();

    record_pending_install_with_context(
        &next,
        "0.7.0-beta",
        &downloads,
        &backup,
        Some(&intended_dir),
        Some("attempt-42"),
        Some("new-engine-id"),
        None,
    )
    .unwrap();

    // Another copy running the target version must not confirm or activate the new engine.
    assert!(!confirm_pending_install_at(
        &next,
        "0.7.0-beta",
        Some(&other_dir)
    ));
    assert!(downloads.join(APPLICATION_FILE).is_file());
    assert_eq!(
        fs::read_to_string(next.join("active-engine.txt")).unwrap(),
        "prev-engine-id"
    );

    // Partial install (executable copied, POSTINSTALL aborted before writing completion token)
    // must not confirm or activate the new engine.
    assert!(!confirm_pending_install_at(
        &next,
        "0.7.0-beta",
        Some(&intended_dir)
    ));
    assert!(downloads.join(APPLICATION_FILE).is_file());
    assert_eq!(
        fs::read_to_string(next.join("active-engine.txt")).unwrap(),
        "prev-engine-id"
    );

    // Restarting the old version while a UAC prompt is pending leaves the prior engine active
    // AND retains the deferred `activate_engine_id` so the installer can still complete.
    assert!(!confirm_pending_install_at(
        &next,
        "0.6.4-beta",
        Some(&intended_dir)
    ));
    assert_eq!(
        fs::read_to_string(next.join("active-engine.txt")).unwrap(),
        "prev-engine-id"
    );
    assert!(downloads.join(APPLICATION_FILE).is_file());

    // Wrong completion token is rejected.
    fs::write(intended_dir.join(UPDATE_COMPLETED_MARKER), b"wrong-token").unwrap();
    assert!(!confirm_pending_install_at(
        &next,
        "0.7.0-beta",
        Some(&intended_dir)
    ));

    // Matching install folder + matching completion token activates the new engine, confirms,
    // and cleans up downloads.
    fs::write(
        intended_dir.join(UPDATE_COMPLETED_MARKER),
        b"attempt-42\r\n",
    )
    .unwrap();
    assert!(confirm_pending_install_at(
        &next,
        "0.7.0-beta",
        Some(&intended_dir)
    ));
    assert_eq!(
        fs::read_to_string(next.join("active-engine.txt")).unwrap(),
        "new-engine-id"
    );
    assert_eq!(
        fs::read_to_string(backup.join("installed-version.txt")).unwrap(),
        "0.7.0-beta"
    );
    assert!(!downloads.exists());
    assert!(!next.join(PENDING_INSTALL).exists());

    // Explicit `PreviousEngineState::Absent` serializes distinctly (never JSON `null`) and
    // removes `active-engine.txt` when the old version restarts after an early switch.
    fs::create_dir_all(&downloads).unwrap();
    fs::write(next.join("active-engine.txt"), b"switched-early").unwrap();
    record_pending_install_with_context(
        &next,
        "0.7.1-beta",
        &downloads,
        &backup,
        Some(&intended_dir),
        Some("attempt-99"),
        None,
        Some(PreviousEngineState::Absent),
    )
    .unwrap();
    assert!(!confirm_pending_install_at(
        &next,
        "0.7.0-beta",
        Some(&intended_dir)
    ));
    assert!(!next.join("active-engine.txt").exists());
}

#[test]
fn legacy_pending_install_requires_fresh_evidence_unique_target_and_accepts_string_previous_engine()
{
    let temp = tempfile::tempdir().unwrap();
    let next = temp.path().join("next");
    let downloads = next.join("updates");
    let backup = next.join("backups").join("before-0.7.0-beta");
    let copy_a = temp.path().join("CopyA");
    let copy_b = temp.path().join("CopyB");
    fs::create_dir_all(&downloads).unwrap();
    fs::create_dir_all(&backup).unwrap();
    fs::create_dir_all(&copy_a).unwrap();
    fs::create_dir_all(&copy_b).unwrap();
    fs::write(downloads.join(APPLICATION_FILE), b"staged").unwrap();

    // Round-2 journal carrying a plain string `previous_engine` still deserializes and restores.
    fs::write(next.join("active-engine.txt"), b"new-early").unwrap();
    let legacy_prev = serde_json::json!({
        "version": "0.7.0-beta",
        "downloads": downloads,
        "backup": backup,
        "previous_engine": "legacy-old-engine"
    });
    fs::write(
        next.join(PENDING_INSTALL),
        serde_json::to_vec(&legacy_prev).unwrap(),
    )
    .unwrap();
    assert!(!confirm_pending_install_with_live_dirs(
        &next,
        "0.6.4-beta",
        Some(&copy_a),
        Some(std::slice::from_ref(&copy_a)),
    ));
    assert_eq!(
        fs::read_to_string(next.join("active-engine.txt")).unwrap(),
        "legacy-old-engine"
    );

    // Pre-existing `.update-completed` written earlier than `update-pending.json` must NOT
    // confirm a legacy 0.6.4 journal (stale evidence cannot be reused across attempts).
    let marker = copy_a.join(UPDATE_COMPLETED_MARKER);
    fs::write(&marker, b"version:0.7.0-beta").unwrap();
    let old_time = std::time::SystemTime::now() - std::time::Duration::from_secs(120);
    let marker_file = fs::OpenOptions::new().write(true).open(&marker).unwrap();
    marker_file.set_modified(old_time).unwrap();
    drop(marker_file);

    record_pending_install(&next, "0.7.0-beta", &downloads, &backup).unwrap();
    assert!(!confirm_pending_install_with_live_dirs(
        &next,
        "0.7.0-beta",
        Some(&copy_a),
        Some(std::slice::from_ref(&copy_a)),
    ));
    assert!(downloads.join(APPLICATION_FILE).is_file());

    // Fresh `.update-completed` still fails when multiple live copies exist (ambiguous target).
    fs::write(&marker, b"version:0.7.0-beta").unwrap();
    assert!(!confirm_pending_install_with_live_dirs(
        &next,
        "0.7.0-beta",
        Some(&copy_a),
        Some(&[copy_a.clone(), copy_b.clone()]),
    ));
    assert!(downloads.join(APPLICATION_FILE).is_file());

    // Fresh `.update-completed` fails when the unique live target is another directory.
    assert!(!confirm_pending_install_with_live_dirs(
        &next,
        "0.7.0-beta",
        Some(&copy_a),
        Some(std::slice::from_ref(&copy_b)),
    ));
    assert!(downloads.join(APPLICATION_FILE).is_file());

    // Fresh `.update-completed` matching the unique live target confirms and cleans downloads.
    assert!(confirm_pending_install_with_live_dirs(
        &next,
        "0.7.0-beta",
        Some(&copy_a),
        Some(std::slice::from_ref(&copy_a)),
    ));
    assert!(!downloads.exists());
    assert!(!next.join(PENDING_INSTALL).exists());
}

#[cfg(target_os = "windows")]
#[test]
fn windows_install_dir_resolves_running_executable_folder_for_updater_args() {
    let exe = std::env::current_exe().unwrap();
    let resolved = windows_install_dir().expect("current_exe has an install folder");
    assert_eq!(Some(resolved.clone()), windows_install_dir_from_exe(&exe));
    assert!(resolved.is_dir(), "{} should exist", resolved.display());
    assert!(
        !resolved.to_string_lossy().starts_with(r"\\?\"),
        "verbatim prefix should be stripped: {}",
        resolved.display()
    );
    assert!(fs2::available_space(&resolved).unwrap() > 0);

    let args = windows_updater_installer_args_os(&resolved, "tok-win");
    assert_eq!(args.len(), 4);
    assert_eq!(args[0], std::ffi::OsStr::new("/R"));
    assert_eq!(args[1], std::ffi::OsStr::new("/LOCALSR_ENGINE_MANAGED=1"));
    assert_eq!(
        args[2],
        std::ffi::OsStr::new("/LOCALSR_UPDATE_TOKEN=tok-win")
    );
    let mut expected_dir_arg = std::ffi::OsString::from("/D=");
    expected_dir_arg.push(resolved.as_os_str());
    assert_eq!(args[3], expected_dir_arg);

    // Non-UTF-8 paths cannot be validated cleanly for NSIS /D= and return None.
    let wide_dir = [u16::from(b'D'), u16::from(b':'), u16::from(b'\\'), 0xD800];
    let mut wide_exe = wide_dir.to_vec();
    wide_exe.extend(r"\localsr-next.exe".encode_utf16());
    let non_utf8_exe = PathBuf::from(
        <std::ffi::OsString as std::os::windows::ffi::OsStringExt>::from_wide(&wide_exe),
    );
    assert_eq!(windows_install_dir_from_exe(&non_utf8_exe), None);
}

// Step 0 of smaller updates (docs/design/delta-updates.md): a Mac update takes a changed
// engine from the app archive.

mod engine_from_app_archive {
    use super::*;
    use crate::app_archive_engine::test_fixture::{
        app_entries, engine_files, matching_release, release, Release, APPLICATION, ID,
    };
    use crate::engine_files::test_signing;
    use update_storage::fault;

    fn mac_config(feed: &str) -> UpdateConfig {
        UpdateConfig {
            public_key: test_signing::public_key(),
            feed: feed.into(),
            backend: "mps".into(),
            engine_id: "macos-arm64-mps-installed".into(),
            kind: "native".into(),
        }
    }

    #[test]
    fn only_a_mac_update_of_its_own_backend_takes_the_engine_from_the_app_archive() {
        let mac = mac_config("https://localsr.com/updates");
        assert_eq!(
            engine_source_for("macos", &mac, "mps", false),
            EngineSource::AppArchive
        );
        // Once it failed for that engine in this session, the parts.
        assert_eq!(
            engine_source_for("macos", &mac, "mps", true),
            EngineSource::Parts
        );
        assert_eq!(
            engine_source_for("macos", &mac, "cpu", false),
            EngineSource::Parts
        );
        let portable = UpdateConfig {
            kind: "portable".into(),
            ..mac.clone()
        };
        assert_eq!(
            engine_source_for("macos", &portable, "mps", false),
            EngineSource::Parts
        );
        // Windows and Linux are unchanged in this step: their packages are an installer and
        // an AppImage, from which the engine is not read.
        for (os, backend) in [
            ("windows", "cuda"),
            ("windows", "cpu"),
            ("windows", "directml"),
            ("linux", "cpu"),
            ("linux", "cuda"),
            ("linux", "rocm"),
        ] {
            let config = UpdateConfig {
                backend: backend.into(),
                ..mac.clone()
            };
            assert_eq!(
                engine_source_for(os, &config, backend, false),
                EngineSource::Parts,
                "{os} {backend}"
            );
        }
        let release = matching_release();
        let names = |source| -> Vec<String> {
            engine_downloads(&release.engine, source)
                .iter()
                .map(|file| file.name.clone())
                .collect()
        };
        assert_eq!(
            names(EngineSource::AppArchive),
            [
                release.engine.manifest.name.clone(),
                release.engine.files.clone().unwrap().name
            ]
        );
        assert_eq!(
            names(EngineSource::Parts),
            release
                .engine
                .downloads()
                .map(|file| file.name.clone())
                .collect::<Vec<_>>()
        );
    }

    /// The install reads the app package once, only when the changed engine comes from it,
    /// and only as it was signed: a package changed after its download is refused before any
    /// engine is prepared, as the install refuses it today.
    #[test]
    fn the_install_reads_the_app_package_once_and_only_as_it_was_signed() {
        let release = matching_release();
        let directory = tempfile::tempdir().unwrap();
        let path = directory.path().join(APPLICATION);
        fs::write(&path, &release.archive).unwrap();
        let key = test_signing::public_key();
        let read = |source, changed| {
            verified_app_archive(source, changed, &path, &release.application, &key)
        };
        assert_eq!(
            read(EngineSource::AppArchive, true).unwrap().as_deref(),
            Some(release.archive.as_slice())
        );
        assert!(read(EngineSource::Parts, true).unwrap().is_none());
        assert!(read(EngineSource::AppArchive, false).unwrap().is_none());
        let mut changed = release.archive.clone();
        let last = changed.len() - 1;
        changed[last] ^= 1;
        fs::write(&path, &changed).unwrap();
        assert!(read(EngineSource::AppArchive, true).is_err());
    }

    /// A refusal lasts for that engine id until LocalSR quits: no second attempt, no loop.
    #[test]
    fn an_engine_refused_from_the_app_archive_takes_the_parts_for_the_session() {
        let root = tempfile::tempdir().unwrap();
        let state = AppState::from_paths(crate::paths::AppPaths::under(root.path())).unwrap();
        let mac = mac_config("https://localsr.com/updates");
        let release = matching_release();
        let mut other_engine = release.engine.clone();
        other_engine.id = "macos-arm64-mps-another".into();
        let planned = engine_source_for(std::env::consts::OS, &mac, "mps", false);
        assert_eq!(engine_source(&state, &mac, "mps", &release.engine), planned);
        refuse_app_archive(&state, ID);
        assert_eq!(
            engine_source(&state, &mac, "mps", &release.engine),
            EngineSource::Parts
        );
        assert_eq!(engine_source(&state, &mac, "mps", &other_engine), planned);
    }

    /// Every file of an update lands in one folder, the app archive among them: a feed that
    /// names the engine's file list (or its manifest) like the app archive would have the
    /// verified list renamed over the archive. The contract is refused for it.
    #[test]
    fn a_feed_cannot_name_an_engine_file_like_the_app_archive_or_another_file() {
        let release = matching_release();
        let contract = |engine: EngineUpdate| ReleaseContract {
            channel: "beta".into(),
            backend: "mps".into(),
            kind: "native".into(),
            protocol: PROTOCOL_VERSION,
            engine_id: ID.into(),
            size: release.application.size,
            unpacked_size: 1024,
            sha256: release.application.sha256.clone(),
            parts: Vec::new(),
            statement_v2: String::new(),
            statement_v2_signature: String::new(),
            engine: Some(engine),
            app_chunks: None,
            app_packs: Vec::new(),
            mlx_component: None,
        };
        let config = mac_config("https://localsr.com/updates");
        validate_contract(
            &config,
            "beta",
            "1.2.3-beta",
            &contract(release.engine.clone()),
        )
        .unwrap();
        let mut renamed = Vec::new();
        for name in [
            APPLICATION.to_owned(),
            APPLICATION.to_uppercase(),
            "DELTA-CACHE".to_owned(),
            "list.tmp".to_owned(),
            release.engine.manifest.name.clone(),
            release.engine.manifest.name.to_uppercase(),
            release.engine.parts[0].name.clone(),
        ] {
            let mut engine = release.engine.clone();
            engine.files.as_mut().unwrap().name = name.clone();
            renamed.push(validate_contract(
                &config,
                "beta",
                "1.2.3-beta",
                &contract(engine),
            ));
        }
        assert!(renamed.iter().all(|result| result.is_err()), "{renamed:?}");
    }

    /// What `install_checked` does when the archive does not hold the signed engine: the staged
    /// update is dropped, the status offers the update again with the size of the parts as
    /// well, and that engine id (and only it) takes the parts for the session.
    #[test]
    fn a_refusal_clears_the_staged_update_and_offers_the_parts_for_that_engine_only() {
        let root = tempfile::tempdir().unwrap();
        let state = AppState::from_paths(crate::paths::AppPaths::under(root.path())).unwrap();
        let mac = mac_config("https://localsr.com/updates");
        let release = matching_release();
        *lock(&state.updates.staged).unwrap() = Some(StagedUpdate {
            directory: root.path().join("downloads"),
            version: "0.7.0".into(),
            target: "test".into(),
            artifact: StagedArtifact::FullArchive,
        });
        let mut status = state.updates.status.lock().unwrap().clone();
        status.stage = "installing".into();
        fall_back_to_engine_package(&state, ID, 1000, Some(&release.engine), &mut status).unwrap();
        assert!(lock(&state.updates.staged).unwrap().is_none());
        assert_eq!(status.stage, "available");
        let parts: u64 = release.engine.downloads().map(|file| file.size).sum();
        assert_eq!(status.size, 1000 + parts);
        assert_eq!(
            engine_source(&state, &mac, "mps", &release.engine),
            EngineSource::Parts
        );
        let mut other_engine = release.engine.clone();
        other_engine.id = "macos-arm64-mps-another".into();
        let other = engine_source(&state, &mac, "mps", &other_engine);
        assert_eq!(
            other,
            engine_source_for(std::env::consts::OS, &mac, "mps", false)
        );
    }

    /// A folder of the profile with an engine already installed and active, which every
    /// failed attempt must leave as it was.
    fn profile_with_engine() -> (tempfile::TempDir, PathBuf, PathBuf) {
        let root = tempfile::tempdir().unwrap();
        let next_root = root.path().join("next");
        let id = "macos-arm64-mps-installed";
        let worker = next_root
            .join("engines")
            .join(id)
            .join("engine")
            .join(worker_executable_name());
        fs::create_dir_all(worker.parent().unwrap()).unwrap();
        fs::write(&worker, b"installed worker").unwrap();
        write_test_engine_meta(&next_root, id);
        fs::write(next_root.join("active-engine.txt"), id).unwrap();
        let downloads = root.path().join("downloads");
        fs::create_dir_all(&downloads).unwrap();
        (root, next_root, downloads)
    }

    /// What `install_checked` does with the verified app archive `bytes`.
    fn prepare_from_archive(
        release: &Release,
        bytes: &[u8],
        next_root: &Path,
        downloads: &Path,
        handshake: impl FnOnce(&Path) -> AppResult<()>,
    ) -> (AppResult<(PathBuf, Option<EngineSwap>)>, bool) {
        let refused = std::cell::Cell::new(false);
        let prepared = prepare_update_engine_for(
            &mac_config("https://localsr.com/updates"),
            ID,
            "mps",
            Some(&release.engine),
            EngineFrom::AppArchive {
                bytes,
                refused: &refused,
            },
            downloads,
            next_root,
            || panic!("a changed engine never runs the installed one"),
            handshake,
            |files| {
                Some(EngineMeta {
                    id: ID.into(),
                    backend: "mps".into(),
                    os: std::env::consts::OS.into(),
                    arch: std::env::consts::ARCH.into(),
                    protocol_version: PROTOCOL_VERSION,
                    handshake_passed: true,
                    verified_install: true,
                    version: "1.2.3-beta".into(),
                    files: files.to_vec(),
                })
            },
            Some("1.2.3-beta"),
            || Ok(()),
        );
        (prepared, refused.get())
    }

    /// Nothing of the new engine is left, and the installed one is as it was.
    fn assert_untouched(next_root: &Path, why: &str) {
        let engines = next_root.join("engines");
        assert!(!engines.join(ID).exists(), "{why}");
        assert_eq!(
            fs::read(
                engines
                    .join("macos-arm64-mps-installed/engine")
                    .join(worker_executable_name())
            )
            .unwrap(),
            b"installed worker",
            "{why}"
        );
        assert_eq!(
            fs::read_to_string(next_root.join("active-engine.txt")).unwrap(),
            "macos-arm64-mps-installed",
            "{why}"
        );
    }

    #[test]
    fn a_mac_update_installs_the_changed_engine_from_the_app_archive_without_its_parts() {
        let (_root, next_root, downloads) = profile_with_engine();
        let release = matching_release();
        release.write(&downloads);
        // No part was downloaded: the package path could not install this engine.
        assert!(!downloads.join(&release.engine.parts[0].name).exists());
        let mut handshaken = None;
        let (prepared, refused) =
            prepare_from_archive(&release, &release.archive, &next_root, &downloads, |exe| {
                // The handshake runs in the staging folder, on the listed worker.
                assert!(exe
                    .parent()
                    .and_then(Path::parent)
                    .and_then(Path::file_name)
                    .is_some_and(|name| name.to_string_lossy().starts_with(".import-")));
                handshaken = Some(fs::read(exe).unwrap());
                Ok(())
            });
        let (executable, swap) = prepared.unwrap();
        assert!(!refused);
        assert_eq!(handshaken.as_deref(), Some(&b"worker"[..]));
        assert_eq!(fs::read(&executable).unwrap(), b"worker");
        assert!(executable.starts_with(next_root.join("engines").join(ID)));
        assert!(swap.is_some());
        // Recorded as every verified install is: its signed list beside it, and metadata
        // that names exactly the listed files, which every later start checks.
        let root = next_root.join("engines").join(ID);
        let files =
            signed_engine_files(&root, ID, std::env::consts::OS, std::env::consts::ARCH).unwrap();
        assert_eq!(read_engine_meta(&next_root, ID).unwrap().files, files);
        verify_engine_directory(&root.join("engine"), &files, EngineCheck::Full).unwrap();
        // Nothing staged is left behind.
        assert!(fs::read_dir(next_root.join("engines"))
            .unwrap()
            .all(|entry| !entry
                .unwrap()
                .file_name()
                .to_string_lossy()
                .starts_with(".import-")));
    }

    /// Whatever keeps the engine of the app archive from being the listed one, or from being
    /// copied, is found before anything of it runs; the update then downloads the parts.
    #[test]
    fn an_app_archive_engine_that_cannot_be_used_falls_back_before_anything_runs() {
        let differing = release(
            &app_entries(&{
                let mut files = engine_files();
                files[1].1 = b"librarz".to_vec();
                files
            }),
            &engine_files(),
        );
        let matching = matching_release();
        type Setup = Box<dyn Fn()>;
        let cases: Vec<(&str, &Release, Setup, &str)> = vec![
            (
                "a changed file",
                &differing,
                Box::new(|| {}),
                "differs from its signed file list",
            ),
            (
                "a full disk",
                &matching,
                Box::new(|| crate::engine_payload::FREE_SPACE.with(|free| free.set(Some(1024)))),
                "Not enough free disk space",
            ),
        ];
        for (case, release, setup, reason) in cases {
            // A full disk is not the archive's fault: the update says so and does not switch
            // the session to the larger download.
            let mismatch = case != "a full disk";
            let (_root, next_root, downloads) = profile_with_engine();
            release.write(&downloads);
            setup();
            let (prepared, refused) =
                prepare_from_archive(release, &release.archive, &next_root, &downloads, |_| {
                    panic!("{case}: nothing of a refused engine runs")
                });
            crate::engine_payload::FREE_SPACE.with(|free| free.set(None));
            let error = prepared.err().unwrap().to_string();
            assert!(error.contains(reason), "{case}: {error}");
            assert_eq!(refused, mismatch, "{case}");
            assert_untouched(&next_root, case);
            let leftovers: Vec<_> = fs::read_dir(next_root.join("engines"))
                .unwrap()
                .map(|entry| entry.unwrap().file_name())
                .collect();
            assert_eq!(leftovers.len(), 1, "{case}: {leftovers:?}");
        }
    }

    #[test]
    fn a_failed_handshake_of_the_app_archive_engine_stops_the_update_as_before() {
        let (_root, next_root, downloads) = profile_with_engine();
        let release = matching_release();
        release.write(&downloads);
        let (prepared, refused) =
            prepare_from_archive(&release, &release.archive, &next_root, &downloads, |_| {
                Err(invalid("handshake failed"))
            });
        assert!(prepared.is_err());
        // The listed engine failed to start: the engine package holds the same files.
        assert!(!refused);
        assert_untouched(&next_root, "handshake");
    }

    /// A failed write at any step of the copy stops the update without a refusal (the archive
    /// may be fine; the next attempt copies again); a crash there leaves
    /// the installed engines as they were and only a staging folder, which the next start
    /// removes (`remove_abandoned_engine_staging`).
    #[test]
    fn a_failure_or_crash_while_copying_the_engine_from_the_app_archive_leaves_no_partial_engine() {
        let release = matching_release();
        let steps = {
            let (_root, next_root, downloads) = profile_with_engine();
            release.write(&downloads);
            fault::arm(None);
            let (prepared, _) =
                prepare_from_archive(&release, &release.archive, &next_root, &downloads, |_| {
                    Ok(())
                });
            prepared.unwrap();
            fault::seen()
        };
        let copies: Vec<usize> = steps
            .iter()
            .enumerate()
            .filter(|(_, step)| **step == "app-engine-entry")
            .map(|(index, _)| index)
            .collect();
        assert_eq!(copies.len(), engine_files().len(), "{steps:?}");
        for index in copies.clone() {
            let (_root, next_root, downloads) = profile_with_engine();
            release.write(&downloads);
            fault::arm(Some((index, fault::Mode::Fail)));
            let (prepared, refused) =
                prepare_from_archive(&release, &release.archive, &next_root, &downloads, |_| {
                    panic!("a partial engine never runs")
                });
            fault::arm(None);
            let error = prepared.err().unwrap().to_string();
            assert!(error.contains("injected failure"), "{index}: {error}");
            // A failed write is the disk's, not the archive's: no switch for the session.
            assert!(!refused, "{index}");
            assert_untouched(&next_root, &format!("failure at {index}"));
            assert_eq!(fs::read_dir(next_root.join("engines")).unwrap().count(), 1);
        }
        for index in copies {
            let (_root, next_root, downloads) = profile_with_engine();
            release.write(&downloads);
            fault::arm(Some((index, fault::Mode::Crash)));
            let crashed = fault::crashed(|| {
                prepare_from_archive(&release, &release.archive, &next_root, &downloads, |_| {
                    panic!("a partial engine never runs")
                })
            });
            fault::arm(None);
            assert!(crashed.is_err(), "{index}");
            assert_untouched(&next_root, &format!("crash at {index}"));
            crate::engine_manager::remove_abandoned_engine_staging(&next_root);
            let remaining: Vec<String> = fs::read_dir(next_root.join("engines"))
                .unwrap()
                .map(|entry| entry.unwrap().file_name().to_string_lossy().into_owned())
                .collect();
            assert_eq!(
                remaining,
                vec!["macos-arm64-mps-installed".to_owned()],
                "{index}: staging folder was not swept by startup recovery"
            );
        }

        // Previous active-engine journal restores both `Selected` and `Absent` after a crash
        // between switching `active-engine.txt` and completing the app swap.
        let (_root, next_root, _) = profile_with_engine();
        record_previous_active_engine(
            &next_root,
            "1.2.3-beta",
            ID,
            PreviousEngineState::Selected("macos-arm64-mps-installed".into()),
        )
        .unwrap();
        fs::write(next_root.join("active-engine.txt"), ID).unwrap();
        recover_previous_active_engine(&next_root, "0.6.4-beta");
        assert_eq!(
            fs::read_to_string(next_root.join("active-engine.txt")).unwrap(),
            "macos-arm64-mps-installed"
        );
        assert!(!next_root.join(PREVIOUS_ACTIVE_ENGINE_JOURNAL).exists());

        record_previous_active_engine(&next_root, "1.2.3-beta", ID, PreviousEngineState::Absent)
            .unwrap();
        fs::write(next_root.join("active-engine.txt"), ID).unwrap();
        recover_previous_active_engine(&next_root, "0.6.4-beta");
        assert!(!next_root.join("active-engine.txt").exists());
    }

    /// Serve `files` on the loopback interface until dropped, and record every request.
    struct Feed {
        base: String,
        requests: Arc<std::sync::Mutex<Vec<String>>>,
        stop: Arc<AtomicBool>,
        thread: Option<std::thread::JoinHandle<()>>,
    }

    impl Feed {
        fn serve(files: Vec<(String, Vec<u8>)>) -> Self {
            let listener = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
            listener.set_nonblocking(true).unwrap();
            let base = format!("http://{}", listener.local_addr().unwrap());
            let requests = Arc::new(std::sync::Mutex::new(Vec::new()));
            let stop = Arc::new(AtomicBool::new(false));
            let thread = std::thread::spawn({
                let (requests, stop) = (requests.clone(), stop.clone());
                move || {
                    while !stop.load(Ordering::SeqCst) {
                        let mut socket = match listener.accept() {
                            Ok((socket, _)) => socket,
                            Err(error) if error.kind() == io::ErrorKind::WouldBlock => {
                                std::thread::sleep(Duration::from_millis(5));
                                continue;
                            }
                            Err(error) => panic!("{error}"),
                        };
                        socket.set_nonblocking(false).unwrap();
                        let mut request = Vec::new();
                        let mut buffer = [0; 1024];
                        while !request.windows(4).any(|bytes| bytes == b"\r\n\r\n") {
                            let count = socket.read(&mut buffer).unwrap();
                            if count == 0 {
                                break;
                            }
                            request.extend_from_slice(&buffer[..count]);
                        }
                        let line = String::from_utf8_lossy(&request).into_owned();
                        let name = line
                            .split_whitespace()
                            .nth(1)
                            .unwrap_or("")
                            .trim_start_matches('/')
                            .to_owned();
                        requests.lock().unwrap().push(name.clone());
                        match files.iter().find(|(file, _)| *file == name) {
                            Some((_, body)) => {
                                let _ = write!(
                                    socket,
                                    "HTTP/1.1 200 OK\r\nContent-Length: {}\r\nConnection: close\r\n\r\n",
                                    body.len()
                                );
                                let _ = socket.write_all(body);
                            }
                            None => {
                                let _ = write!(
                                    socket,
                                    "HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
                                );
                            }
                        }
                    }
                }
            });
            Self {
                base,
                requests,
                stop,
                thread: Some(thread),
            }
        }

        fn requests(&self) -> Vec<String> {
            self.requests.lock().unwrap().clone()
        }
    }

    impl Drop for Feed {
        fn drop(&mut self) {
            self.stop.store(true, Ordering::SeqCst);
            if let Some(thread) = self.thread.take() {
                let _ = thread.join();
            }
        }
    }

    /// Run `download_engine` for `release` with its app package already downloaded, and
    /// return what it chose, the requests, the bytes counted and the reasons it fell back.
    fn download(
        release: &Release,
        source: EngineSource,
        before_parts: impl Fn() -> AppResult<()>,
    ) -> (
        AppResult<EngineSource>,
        Vec<String>,
        u64,
        Vec<String>,
        PathBuf,
    ) {
        let feed = Feed::serve(release.served());
        let mut engine = release.engine.clone();
        for file in std::iter::once(&mut engine.manifest)
            .chain(&mut engine.parts)
            .chain(engine.files.as_mut())
        {
            file.url = format!("{}/{}", feed.base, file.name);
        }
        let directory = tempfile::tempdir().unwrap().keep();
        fs::write(directory.join(APPLICATION), &release.archive).unwrap();
        let mut counted = 0;
        let mut reasons = Vec::new();
        let chosen = tauri::async_runtime::block_on(download_engine(
            &engine,
            source,
            &release.application,
            &directory,
            &mac_config(&feed.base),
            &[],
            1024,
            &AtomicBool::new(false),
            &mut |bytes| counted += bytes,
            |error| {
                reasons.push(error.to_string());
                before_parts()
            },
        ));
        (chosen, feed.requests(), counted, reasons, directory)
    }

    #[test]
    fn a_mac_update_downloads_only_the_manifest_and_the_list_when_the_app_archive_holds_the_engine()
    {
        let release = matching_release();
        let (chosen, requests, counted, reasons, directory) =
            download(&release, EngineSource::AppArchive, || {
                panic!("the parts are not needed")
            });
        assert_eq!(chosen.unwrap(), EngineSource::AppArchive);
        let list = release.engine.files.clone().unwrap();
        assert_eq!(requests, [release.engine.manifest.name.clone(), list.name]);
        assert_eq!(counted, release.engine.manifest.size + list.size);
        assert!(reasons.is_empty());
        assert!(!directory.join(&release.engine.parts[0].name).exists());
        fs::remove_dir_all(directory).unwrap();
    }

    #[test]
    fn a_mac_update_whose_app_archive_engine_differs_downloads_the_engine_package() {
        let release = release(&app_entries(&engine_files()[1..]), &engine_files());
        let (chosen, requests, counted, reasons, directory) =
            download(&release, EngineSource::AppArchive, || Ok(()));
        assert_eq!(chosen.unwrap(), EngineSource::Parts);
        let list = release.engine.files.clone().unwrap();
        let part = &release.engine.parts[0];
        assert_eq!(
            requests,
            [
                release.engine.manifest.name.clone(),
                list.name.clone(),
                part.name.clone()
            ]
        );
        assert_eq!(
            counted,
            release.engine.manifest.size + list.size + part.size
        );
        assert_eq!(reasons.len(), 1);
        assert!(reasons[0].contains("missing"), "{reasons:?}");
        verify_file(
            &directory.join(&part.name),
            part,
            &test_signing::public_key(),
        )
        .unwrap();
        // The parts then install as every version installs them.
        let next_root = directory.join("next");
        fs::create_dir_all(&next_root).unwrap();
        stage_verified_engine(
            &next_root,
            ID,
            &directory,
            &release.engine,
            &test_signing::public_key(),
            std::env::consts::OS,
            std::env::consts::ARCH,
            |_| Ok(()),
        )
        .unwrap();
        fs::remove_dir_all(directory).unwrap();

        // With no room for the parts, nothing more is downloaded.
        let (chosen, requests, _, _, directory) =
            download(&release, EngineSource::AppArchive, || {
                Err(invalid("Not enough free disk space"))
            });
        assert!(chosen.is_err());
        assert!(!requests.contains(&part.name), "{requests:?}");
        fs::remove_dir_all(directory).unwrap();
    }

    /// Windows, Linux and a refused Mac engine download the engine package exactly as
    /// before: manifest, parts and list, in the feed's order, and never read the app package.
    #[test]
    fn every_other_update_downloads_the_engine_package_as_before() {
        let mut release = matching_release();
        // An app package that is not even an archive: it is never read.
        release.archive = b"not read".to_vec();
        let (chosen, requests, counted, reasons, directory) =
            download(&release, EngineSource::Parts, || {
                panic!("nothing to fall back from")
            });
        assert_eq!(chosen.unwrap(), EngineSource::Parts);
        assert_eq!(
            requests,
            release
                .engine
                .downloads()
                .map(|file| file.name.clone())
                .collect::<Vec<_>>()
        );
        assert_eq!(
            counted,
            release
                .engine
                .downloads()
                .map(|file| file.size)
                .sum::<u64>()
        );
        assert!(reasons.is_empty());
        fs::remove_dir_all(directory).unwrap();
    }

    #[test]
    fn macos_app_delta_accepts_production_semver_beta_versions_and_encodes_safely() {
        let mut seen = HashSet::new();
        for version in [
            "0.7.0",
            "0.7.0-beta.1",
            "0.7.0-beta.1+build.42",
            "0.7.0-beta.A",
            "0.7.0-beta.a",
            "1.2.3-rc.1",
        ] {
            let encoded = safe_version_dir_name(version)
                .unwrap_or_else(|| panic!("expected valid version dir for {version}"));
            assert!(safe_id(&encoded), "encoded dir not safe_id: {encoded}");
            assert!(!encoded.contains('.'), "dots must be encoded: {encoded}");
            assert_eq!(
                encoded,
                encoded.to_ascii_lowercase(),
                "must use single-case alphabet for case-insensitive volumes: {encoded}"
            );
            assert!(
                seen.insert(encoded.to_ascii_lowercase()),
                "case-insensitive encoding collision for {version}"
            );
        }
        for bad in ["", "not-semver", "../0.7.0", "0.7", "0.7.0/evil"] {
            assert!(
                safe_version_dir_name(bad).is_none(),
                "expected rejection for {bad}"
            );
        }

        // Verify updater-level eligibility (`use_macos_app_delta_for_exe`) accepts a real
        // SemVer beta version `0.7.0-beta.1` for a writable macOS `.app` bundle.
        #[cfg(target_os = "macos")]
        {
            let dir = tempfile::tempdir().unwrap();
            let bundle = dir.path().join("LocalSR.app");
            let exe = bundle.join("Contents/MacOS/localsr-next");
            fs::create_dir_all(exe.parent().unwrap()).unwrap();
            fs::write(&exe, b"bin").unwrap();
            let mut contract = ReleaseContract {
                channel: "beta".into(),
                backend: "mps".into(),
                engine_id: "mps_test".into(),
                kind: "native".into(),
                protocol: PROTOCOL_VERSION,
                size: 1024,
                unpacked_size: 2048,
                sha256: "a".repeat(64),
                parts: Vec::new(),
                engine: None,
                statement_v2: String::new(),
                statement_v2_signature: String::new(),
                app_chunks: Some(DownloadFile {
                    name: "LocalSR-v0.7.0-beta.1-macOS-arm64.app-chunks.json.zst".into(),
                    url: "https://github.com/HerRei/local-upscale/releases/download/v0.7.0-beta.1/LocalSR-v0.7.0-beta.1-macOS-arm64.app-chunks.json.zst".into(),
                    size: 128,
                    sha256: "b".repeat(64),
                    signature: "sig".into(),
                }),
                app_packs: vec![crate::engine_chunks::PackUrl {
                    name: "LocalSR-v0.7.0-beta.1-macOS-arm64.app-chunks.pack-0001".into(),
                    url: "https://github.com/HerRei/local-upscale/releases/download/v0.7.0-beta.1/LocalSR-v0.7.0-beta.1-macOS-arm64.app-chunks.pack-0001".into(),
                }],
                mlx_component: None,
            };
            let config = UpdateConfig {
                public_key: "key".into(),
                feed: "https://localsr.com/updates".into(),
                backend: "mps".into(),
                engine_id: "mps_test".into(),
                kind: "native".into(),
            };
            let state = AppState::from_paths(crate::paths::AppPaths::under(dir.path())).unwrap();
            let canonical_bundle = fs::canonicalize(&bundle).unwrap();
            assert_eq!(
                use_macos_app_delta_for_exe(&state, &config, &contract, "0.7.0-beta.1", &exe),
                Some(canonical_bundle)
            );
            refuse_app_delta(&state, "0.7.0-beta.1");
            assert_eq!(
                use_macos_app_delta_for_exe(&state, &config, &contract, "0.7.0-beta.1", &exe),
                None
            );
            contract.app_chunks = None;
            assert_eq!(
                use_macos_app_delta_for_exe(&state, &config, &contract, "0.7.0-beta.2", &exe),
                None
            );
        }
    }
}

/// An install switches `active-engine.txt` to the new engine, recording the previous one,
/// before it replaces the app. Refreshing the engine catalog in that time (or any other engine
/// lookup, for the window or a worker start) must not undo the switch as if a crash had cut the
/// install short: that recovery belongs to the next start, when the version that runs shows
/// whether the install finished.
#[test]
fn an_engine_lookup_during_an_install_keeps_its_engine_switch() {
    let root = tempfile::tempdir().unwrap();
    let paths = crate::paths::AppPaths::under(root.path());
    let state = AppState::from_paths(paths.clone()).unwrap();
    let active = paths.next_root.join("active-engine.txt");
    let journal = paths.next_root.join(PREVIOUS_ACTIVE_ENGINE_JOURNAL);
    fs::write(&active, "engine-old").unwrap();
    // What `install_checked` writes for an update to another version and engine.
    record_previous_active_engine(
        &paths.next_root,
        "99.0.0",
        "engine-new",
        PreviousEngineState::Selected("engine-old".into()),
    )
    .unwrap();
    update_storage::write_atomic(&active, b"engine-new").unwrap();

    // `refresh_engine_catalog_in` ends with this snapshot.
    let _ = crate::engine_manager::snapshot_for(
        &state,
        &configured("KEY", "cpu"),
        crate::types::EngineRecommendation::default(),
    );
    assert_eq!(fs::read_to_string(&active).unwrap(), "engine-new");
    assert!(journal.exists());

    // Had the install not finished, the next start of this version undoes the switch.
    recover_previous_active_engine(&paths.next_root, env!("CARGO_PKG_VERSION"));
    assert_eq!(fs::read_to_string(&active).unwrap(), "engine-old");
    assert!(!journal.exists());
}

/// An engine built from delta chunks is moved into the engine folder when the install takes it
/// (`adopt_built_engine`), and its parts were never downloaded. An install that fails after
/// that (a handshake that times out, a declined administrator prompt, a failed AppImage check)
/// has taken it along: the update must then be offered for download again, which builds the
/// engine anew from `delta-cache`, instead of staying ready to install from parts that are not
/// there, which failed every retry until the update was discarded.
#[test]
fn an_install_that_took_the_delta_build_offers_the_update_for_download_again() {
    let root = tempfile::tempdir().unwrap();
    let state = AppState::from_paths(crate::paths::AppPaths::under(root.path())).unwrap();
    let downloads = root.path().join("downloads");
    let build = delta_build_engine_dir(&downloads, "engine-new");
    let worker = b"worker";
    fs::create_dir_all(&build).unwrap();
    fs::write(build.join(worker_executable_name()), worker).unwrap();
    let list = crate::engine_files::EngineFileList::parse_unsigned(
        serde_json::json!({
            "schema_version": 1,
            "engine_id": "engine-new",
            "version": "0.7.1",
            "os": std::env::consts::OS,
            "arch": std::env::consts::ARCH,
            "backend": "CPU",
            "protocol_version": PROTOCOL_VERSION,
            "parts": [{"filename": "engine.tar.gz.part-001", "size": 1, "sha256": "0".repeat(64)}],
            "files": [{
                "path": worker_executable_name(),
                "size": worker.len(),
                "sha256": crate::engine_chunks::hex_sha256(worker),
            }],
        })
        .to_string()
        .as_bytes(),
    )
    .unwrap();
    let staged = || lock(&state.updates.staged).unwrap().is_some();
    *lock(&state.updates.staged).unwrap() = Some(StagedUpdate {
        directory: downloads.clone(),
        version: "0.7.1".into(),
        target: "test".into(),
        artifact: StagedArtifact::FullArchive,
    });

    // An install that stopped before it took the build leaves the update ready to install.
    unstage_once_delta_build_taken(&state, &build);
    assert!(staged());

    // One that took it and failed: its cleanup removed the engine it had staged.
    let staging = root.path().join("engines/.import-1/engine");
    fs::create_dir_all(staging.parent().unwrap()).unwrap();
    crate::engine_chunks::adopt_built_engine(&build, &staging, &list, None).unwrap();
    fs::remove_dir_all(staging.parent().unwrap()).unwrap();
    unstage_once_delta_build_taken(&state, &build);
    assert!(
        !staged(),
        "the update must be downloaded again, its delta build is gone"
    );

    // What a retry did instead: install from the engine parts, which a delta update never
    // downloads (only the manifest, the file list and the chunk index).
    let (engine, public_key) = engine_fixture(&downloads);
    for part in &engine.parts {
        fs::remove_file(downloads.join(&part.name)).unwrap();
    }
    let retry = install_engine_package_for(
        &downloads,
        &engine,
        &public_key,
        &root.path().join("retry/engine"),
        std::env::consts::OS,
        std::env::consts::ARCH,
    )
    .err();
    assert!(
        matches!(&retry, Some(AppError::Io(error)) if error.kind() == io::ErrorKind::NotFound),
        "{retry:?}"
    );
}

#[test]
fn update_count_is_sent_once_per_utc_day_and_retried_after_a_failure() {
    use std::time::{Duration as Span, SystemTime, UNIX_EPOCH};
    let dir = tempfile::tempdir().unwrap();
    let file = dir.path().join("update-count-day");
    // 2026-12-06 23:59:59 UTC and 2026-12-07 00:00:01 UTC.
    let late = UNIX_EPOCH + Span::from_secs(1_796_601_599);
    let next_day = UNIX_EPOCH + Span::from_secs(1_796_601_601);
    assert_eq!(super::utc_day(late), "2026-12-06");
    assert_eq!(super::utc_day(next_day), "2026-12-07");
    assert_eq!(super::utc_day(SystemTime::UNIX_EPOCH), "1970-01-01");
    let sent = std::cell::Cell::new(0);
    let run = |now: SystemTime, ok: bool| {
        tauri::async_runtime::block_on(super::count_once_a_day(&file, now, || async {
            sent.set(sent.get() + 1);
            ok
        }))
    };
    assert!(!run(late, false), "a failed send is not counted");
    assert_eq!(fs::read_to_string(&file).unwrap_or_default(), "");
    assert!(run(late, true), "retried at the next check");
    assert!(!run(late, true), "same UTC day: no second count");
    assert!(!run(late - Span::from_secs(3_600), true));
    assert_eq!(sent.get(), 2);
    assert!(run(next_day, true), "next UTC day: sent again");
    assert_eq!(fs::read_to_string(&file).unwrap(), "2026-12-07");
}

#[test]
fn missing_edition_in_newer_feed_reports_edition_not_ready_instead_of_unreachable() {
    let body = serde_json::json!({
        "version": "99.0.0-beta",
        "notes": "Release without this Labs edition",
        "platforms": {
            "linux-x86_64-cpu-native": {
                "url": "https://example.invalid/LocalSR-v99.0.0-beta-Linux-CPU-x86_64.AppImage",
                "signature": "dW50cnVzdGVkIGNvbW1lbnQ6IG1pbmlzaWduCg=="
            }
        }
    })
    .to_string();
    let listener = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
    let addr = listener.local_addr().unwrap();
    let server = std::thread::spawn(move || {
        let (mut socket, _) = listener.accept().unwrap();
        let mut request = [0u8; 2048];
        let _ = socket.read(&mut request);
        let response = format!(
            "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{}",
            body.len(),
            body
        );
        socket.write_all(response.as_bytes()).unwrap();
    });

    let (_bytes, _file, mut config) = fixture();
    config.feed = format!("http://{addr}");
    config.backend = "xpu".into();
    config.kind = "native".into();
    let mut ctx = tauri::test::mock_context(tauri::test::noop_assets());
    ctx.config_mut().plugins.0.insert(
        "updater".into(),
        serde_json::json!({
            "pubkey": config.public_key,
            "endpoints": [],
        }),
    );
    let app = tauri::test::mock_builder()
        .plugin(tauri_plugin_updater::Builder::new().build())
        .build(ctx)
        .unwrap();
    let endpoints = config.feed_urls("beta").unwrap();
    let outcome = tauri::async_runtime::block_on(check_feed_endpoints(
        app.handle(),
        &config,
        &endpoints,
        #[cfg(target_os = "windows")]
        None,
        #[cfg(target_os = "windows")]
        "",
    ));
    server.join().unwrap();
    match outcome {
        Ok(FeedCheckOutcome::EditionNotReady) => {}
        Ok(FeedCheckOutcome::Checked(Some(update))) => {
            panic!("expected EditionNotReady, got update {}", update.version);
        }
        Ok(FeedCheckOutcome::Checked(None)) => {
            panic!("expected EditionNotReady, got up-to-date None");
        }
        Err(error) => {
            panic!("expected EditionNotReady, got error: {error}");
        }
    }
}

#[test]
fn unreachable_feed_still_reports_unreachable_error_and_fallback_with_edition_wins() {
    let missing_body = serde_json::json!({
        "version": "99.0.0-beta",
        "notes": "Primary without this edition",
        "platforms": {
            "linux-x86_64-cpu-native": {
                "url": "https://example.invalid/cpu.AppImage",
                "signature": "dW50cnVzdGVkIGNvbW1lbnQ6IG1pbmlzaWduCg=="
            }
        }
    })
    .to_string();
    let current_body = serde_json::json!({
        "version": "0.1.0-beta",
        "notes": "Not newer",
        "platforms": {}
    })
    .to_string();

    let spawn_once = |status: &'static str, body: String| {
        let listener = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
        let addr = listener.local_addr().unwrap();
        let thread = std::thread::spawn(move || {
            let (mut socket, _) = listener.accept().unwrap();
            let mut request = [0u8; 2048];
            let _ = socket.read(&mut request);
            let response = format!(
                "HTTP/1.1 {status}\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{}",
                body.len(),
                body
            );
            socket.write_all(response.as_bytes()).unwrap();
        });
        (addr, thread)
    };

    let (_bytes, _file, base_config) = fixture();
    let build_app = |pubkey: &str| {
        let mut ctx = tauri::test::mock_context(tauri::test::noop_assets());
        ctx.config_mut().plugins.0.insert(
            "updater".into(),
            serde_json::json!({ "pubkey": pubkey, "endpoints": [] }),
        );
        tauri::test::mock_builder()
            .plugin(tauri_plugin_updater::Builder::new().build())
            .build(ctx)
            .unwrap()
    };

    // Case 1: HTTP 503 on every endpoint still produces coded unreachable error.
    let (err_addr, err_server) = spawn_once("503 Service Unavailable", "{}".into());
    let mut cfg1 = base_config.clone();
    cfg1.feed = format!("http://{err_addr}");
    cfg1.backend = "xpu".into();
    cfg1.kind = "native".into();
    let app1 = build_app(&cfg1.public_key);
    let ep1 = cfg1.feed_urls("beta").unwrap();
    let res1 = tauri::async_runtime::block_on(check_feed_endpoints(
        app1.handle(),
        &cfg1,
        &ep1,
        #[cfg(target_os = "windows")]
        None,
        #[cfg(target_os = "windows")]
        "",
    ));
    err_server.join().unwrap();
    match res1 {
        Err(AppError::Coded(payload)) => {
            assert_eq!(payload["code"], "unreachable");
        }
        other => panic!("expected coded unreachable error, got {}", other.is_ok()),
    }

    // Case 2: Primary lacks target (TargetNotFound), fallback answers cleanly -> fallback wins.
    let (addr_primary, t_primary) = spawn_once("200 OK", missing_body);
    let (addr_fallback, t_fallback) = spawn_once("200 OK", current_body);
    let mut cfg2 = base_config;
    cfg2.feed = format!("http://{addr_primary},http://{addr_fallback}");
    cfg2.backend = "xpu".into();
    cfg2.kind = "native".into();
    let app2 = build_app(&cfg2.public_key);
    let ep2 = cfg2.feed_urls("beta").unwrap();
    let res2 = tauri::async_runtime::block_on(check_feed_endpoints(
        app2.handle(),
        &cfg2,
        &ep2,
        #[cfg(target_os = "windows")]
        None,
        #[cfg(target_os = "windows")]
        "",
    ));
    t_primary.join().unwrap();
    t_fallback.join().unwrap();
    assert!(matches!(res2, Ok(FeedCheckOutcome::Checked(None))));
}

#[test]
fn chosen_engine_missing_from_release_is_informational_not_an_error() {
    let root = tempfile::tempdir().unwrap();
    let paths = crate::paths::AppPaths::under(root.path());
    let arch = "x86_64";
    let id = "linux-x86_64-xpu-080";
    engine_from_a_0_6_update(&paths.next_root, id, "xpu", "linux");
    crate::engine_files::test_signing::write_list_on(
        &paths.next_root,
        id,
        &test_engine_files(&paths.next_root, id),
        "linux",
        arch,
    );
    fs::write(paths.next_root.join("active-engine.txt"), id).unwrap();
    let (_bytes, _file, mut config) = fixture();
    config.backend = "cpu".into();
    config.kind = "native".into();
    assert_eq!(chosen_backend_for(&paths, &config, "linux", arch), "xpu");
    let contract = ReleaseContract {
        channel: "beta".into(),
        backend: "cpu".into(),
        kind: "native".into(),
        protocol: PROTOCOL_VERSION,
        engine_id: "linux-cpu-081".into(),
        size: 100,
        unpacked_size: 200,
        sha256: "0".repeat(64),
        parts: vec![],
        statement_v2: String::new(),
        statement_v2_signature: String::new(),
        engine: None,
        app_chunks: None,
        app_packs: vec![],
        mlx_component: None,
    };
    let feed = serde_json::json!({
        "version": "0.8.1-beta",
        "platforms": {
            platform_key("linux", arch, "cpu", "native"): {
                "localsr": serde_json::to_value(&contract).unwrap()
            }
        }
    });
    let resolved = resolve_update_engine_outcome_on(
        &feed,
        &config,
        &contract,
        "beta",
        "0.8.1-beta",
        "0.8.0-beta",
        &paths,
        "linux",
        arch,
    )
    .unwrap();
    assert!(resolved.is_none());

    let mut status = UpdateStatus {
        configured: true,
        channel: "beta".into(),
        target: "linux-x86_64-xpu-native".into(),
        stage: "checking".into(),
        version: "0.8.1-beta".into(),
        ..Default::default()
    };
    show_edition_not_ready(&mut status);
    assert_eq!(status.stage, "unavailable");
    assert!(status.version.is_empty());
    assert_eq!(status.message, EDITION_NOT_READY_MESSAGE);
}

#[test]
fn macos_fallback_install_refuses_when_bundle_parent_is_not_writable() {
    use crate::macos_bundle_installer::BundleSwapEligibility;
    use crate::native_strings::NativeStrings;

    let default_strings = NativeStrings::default();
    assert_eq!(
        macos_fallback_install_decision(
            &BundleSwapEligibility::ParentNotWritable,
            &default_strings,
        ),
        MacosFallbackInstallDecision::RefuseAdminRequired(
            "An administrator must install this update from the download page.".to_owned()
        )
    );

    let de_strings = NativeStrings::from_pairs(&[(
        MACOS_ADMIN_UPDATE_REQUIRED_KEY,
        "Ein Administrator muss dieses Update über die Download-Seite installieren.",
    )]);
    assert_eq!(
        macos_fallback_install_decision(&BundleSwapEligibility::ParentNotWritable, &de_strings),
        MacosFallbackInstallDecision::RefuseAdminRequired(
            "Ein Administrator muss dieses Update über die Download-Seite installieren.".to_owned()
        )
    );

    assert_eq!(
        macos_fallback_install_decision(
            &BundleSwapEligibility::Eligible(PathBuf::from("/Users/me/Applications/LocalSR.app")),
            &default_strings,
        ),
        MacosFallbackInstallDecision::AllowPluginInstall
    );
    assert_eq!(
        macos_fallback_install_decision(
            &BundleSwapEligibility::NotReplaceable("not a bundle".to_owned()),
            &default_strings,
        ),
        MacosFallbackInstallDecision::AllowPluginInstall
    );

    #[cfg(unix)]
    {
        use crate::macos_bundle_installer::check_delta_swap_bundle;
        use std::os::unix::fs::PermissionsExt;
        let dir = tempfile::tempdir().unwrap();
        let ro_parent = dir.path().join("ro-apps");
        let ro_exe = ro_parent.join("LocalSR.app/Contents/MacOS/localsr-next");
        fs::create_dir_all(ro_exe.parent().unwrap()).unwrap();
        fs::write(&ro_exe, b"#!/bin/sh\n").unwrap();
        fs::set_permissions(&ro_parent, fs::Permissions::from_mode(0o555)).unwrap();
        let eligibility = check_delta_swap_bundle(&ro_exe);
        fs::set_permissions(&ro_parent, fs::Permissions::from_mode(0o755)).unwrap();
        if unsafe { libc::geteuid() } != 0 {
            assert_eq!(eligibility, BundleSwapEligibility::ParentNotWritable);
            assert_eq!(
                macos_fallback_install_decision(&eligibility, &default_strings),
                MacosFallbackInstallDecision::RefuseAdminRequired(
                    "An administrator must install this update from the download page.".to_owned()
                )
            );
        }
    }
}

#[cfg(unix)]
#[test]
fn macos_fallback_install_sees_through_a_linked_install_folder() {
    // The running app's path is resolved first, so an install folder reached through a
    // symlink is judged by the real folder: a read-only one is still refused, never handed
    // to the plugin's administrator prompt as "not replaceable".
    use crate::macos_bundle_installer::{check_delta_swap_bundle, BundleSwapEligibility};
    use crate::native_strings::NativeStrings;
    use std::os::unix::fs::PermissionsExt;

    let dir = tempfile::tempdir().unwrap();
    let real = dir.path().join("real-apps");
    let exe = real.join("LocalSR.app/Contents/MacOS/localsr-next");
    fs::create_dir_all(exe.parent().unwrap()).unwrap();
    fs::write(&exe, b"#!/bin/sh\n").unwrap();
    let linked = dir.path().join("linked-apps");
    std::os::unix::fs::symlink(&real, &linked).unwrap();
    let through_link = linked.join("LocalSR.app/Contents/MacOS/localsr-next");

    assert!(matches!(
        check_delta_swap_bundle(&through_link),
        BundleSwapEligibility::Eligible(_)
    ));
    fs::set_permissions(&real, fs::Permissions::from_mode(0o555)).unwrap();
    let eligibility = check_delta_swap_bundle(&through_link);
    fs::set_permissions(&real, fs::Permissions::from_mode(0o755)).unwrap();
    if unsafe { libc::geteuid() } != 0 {
        assert_eq!(eligibility, BundleSwapEligibility::ParentNotWritable);
        assert!(matches!(
            macos_fallback_install_decision(&eligibility, &NativeStrings::default()),
            MacosFallbackInstallDecision::RefuseAdminRequired(_)
        ));
    }
}

#[test]
fn l3_intel_mac_feed_key_isolation_edition_not_ready_and_app_archive_engine_source() {
    assert_eq!(
        platform_key("macos", "x86_64", "cpu", "native"),
        "darwin-x86_64-cpu-native"
    );
    assert_eq!(
        platform_key("macos", "aarch64", "mps", "native"),
        "darwin-aarch64-mps-native"
    );

    let (_bytes, _file, mut config) = fixture();
    config.backend = "cpu".into();
    config.kind = "native".into();
    assert_eq!(
        engine_source_with_delta("macos", &config, "cpu", false, true, false),
        EngineSource::AppArchive
    );

    // A release containing only Apple silicon (darwin-aarch64-mps-native) must report
    // EditionNotReady rather than picking the arm64 entry or reporting unreachable.
    let body = serde_json::json!({
        "version": "99.0.0-beta",
        "notes": "Arm64-only release before Intel Labs is attached",
        "platforms": {
            "darwin-aarch64-mps-native": {
                "url": "https://example.invalid/LocalSR-v99.0.0-beta-macOS-arm64.app.tar.gz",
                "signature": "dW50cnVzdGVkIGNvbW1lbnQ6IG1pbmlzaWduCg=="
            }
        }
    })
    .to_string();
    let listener = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
    let addr = listener.local_addr().unwrap();
    let server = std::thread::spawn(move || {
        let (mut socket, _) = listener.accept().unwrap();
        let mut request = [0u8; 2048];
        let _ = socket.read(&mut request);
        let response = format!(
            "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{}",
            body.len(),
            body
        );
        socket.write_all(response.as_bytes()).unwrap();
    });

    config.feed = format!("http://{addr}");
    let mut ctx = tauri::test::mock_context(tauri::test::noop_assets());
    ctx.config_mut().plugins.0.insert(
        "updater".into(),
        serde_json::json!({
            "pubkey": config.public_key,
            "endpoints": [],
        }),
    );
    let app = tauri::test::mock_builder()
        .plugin(tauri_plugin_updater::Builder::new().build())
        .build(ctx)
        .unwrap();
    let endpoints = config.feed_urls("beta").unwrap();
    let outcome = tauri::async_runtime::block_on(check_feed_endpoints(
        app.handle(),
        &config,
        &endpoints,
        #[cfg(target_os = "windows")]
        None,
        #[cfg(target_os = "windows")]
        "",
    ));
    server.join().unwrap();
    match outcome {
        Ok(FeedCheckOutcome::EditionNotReady) => {}
        Ok(FeedCheckOutcome::Checked(Some(update))) => {
            panic!("expected EditionNotReady, got update {}", update.version);
        }
        Ok(FeedCheckOutcome::Checked(None)) => {
            panic!("expected EditionNotReady, got up-to-date None");
        }
        Err(error) => {
            panic!("expected EditionNotReady, got error: {error}");
        }
    }
}

#[test]
fn a_chosen_channel_is_saved_without_a_check() {
    let root = tempfile::tempdir().unwrap();
    let state = AppState::from_paths(crate::paths::AppPaths::under(root.path())).unwrap();
    assert_eq!(channel(&state), "beta");
    set_update_channel_checked(&state, "stable").unwrap();
    assert_eq!(channel(&state), "stable");
    // A second state over the same folder is the next launch.
    let next_launch = AppState::from_paths(crate::paths::AppPaths::under(root.path())).unwrap();
    assert_eq!(channel(&next_launch), "stable");
    set_update_channel_checked(&state, "beta").unwrap();
    assert_eq!(channel(&state), "beta");

    assert!(set_update_channel_checked(&state, "nightly").is_err());
    assert_eq!(channel(&state), "beta");

    *lock(&state.updates.staged).unwrap() = Some(StagedUpdate {
        directory: root.path().join("downloads"),
        version: "0.9.0".into(),
        target: "test".into(),
        artifact: StagedArtifact::FullArchive,
    });
    let refused = set_update_channel_checked(&state, "stable").unwrap_err();
    assert_eq!(
        refused.to_string(),
        "Discard the downloaded update before changing channels"
    );
    assert_eq!(channel(&state), "beta");
}

#[test]
fn a_newer_bundled_package_supersedes_an_older_same_backend_active_engine_but_keeps_gpu_downloads()
{
    let root = tempfile::tempdir().unwrap();
    let paths = crate::paths::AppPaths::under(root.path());
    let bundled = root.path().join("bundle").join(worker_executable_name());
    fs::create_dir_all(bundled.parent().unwrap()).unwrap();
    fs::write(&bundled, b"bundled-worker").unwrap();

    let install_fixture = |id: &str, backend: &str, version: &str| {
        let dir = paths.next_root.join("engines").join(id).join("engine");
        fs::create_dir_all(&dir).unwrap();
        let exe = dir.join(worker_executable_name());
        fs::write(&exe, b"installed-worker").unwrap();
        write_engine_meta(
            &paths.next_root,
            &EngineMeta {
                id: id.into(),
                backend: backend.into(),
                os: std::env::consts::OS.into(),
                arch: std::env::consts::ARCH.into(),
                protocol_version: PROTOCOL_VERSION,
                handshake_passed: true,
                verified_install: true,
                version: version.into(),
                files: test_engine_files(&paths.next_root, id),
            },
        )
        .unwrap();
        crate::engine_files::test_signing::write_list_for_installed(&paths.next_root, id);
        exe
    };

    let stale_mps = "macos-arm64-mps-old080";
    install_fixture(stale_mps, "mps", "0.8.0-beta");
    fs::write(paths.next_root.join("active-engine.txt"), stale_mps).unwrap();

    let mps_host = HostEngine {
        compiled_id: "macos-arm64-mps-new083",
        backend: "mps",
        os: std::env::consts::OS,
        arch: std::env::consts::ARCH,
        store: false,
        cuda_fallback: None,
    };
    let mut failed = HashSet::new();
    assert_eq!(
        worker_engine_choice_for(&paths, Some(bundled.clone()), &failed, &mps_host),
        Some((bundled.clone(), None))
    );
    assert_eq!(
        verified_worker_engine_start_for(&paths, Some(bundled.clone()), &mut failed, &mps_host)
            .choice,
        Some((bundled.clone(), None))
    );

    // Without a bundled engine beside the app, the installed copy remains usable.
    assert!(worker_engine_choice_for(&paths, None, &failed, &mps_host).is_some());

    // A cross-backend GPU download on a CPU package stays active across manual upgrades.
    let gpu_id = "windows-x64-directml-old080";
    let gpu_exe = install_fixture(gpu_id, "directml", "0.8.0-beta");
    fs::write(paths.next_root.join("active-engine.txt"), gpu_id).unwrap();
    let cpu_host = HostEngine {
        compiled_id: "windows-x64-cpu-new083",
        backend: "cpu",
        os: std::env::consts::OS,
        arch: std::env::consts::ARCH,
        store: false,
        cuda_fallback: None,
    };
    assert_eq!(
        worker_engine_choice_for(&paths, Some(bundled.clone()), &failed, &cpu_host),
        Some((gpu_exe, Some(gpu_id.to_owned())))
    );

    // The superseded inactive same-backend engine can be removed cleanly from Settings.
    fs::write(paths.next_root.join("active-engine.txt"), stale_mps).unwrap();
    let state = Arc::new(AppState::from_paths(paths.clone()).unwrap());
    *state.bundled_engine_path.lock().unwrap() = Some(bundled);
    {
        let mut settings = crate::state::lock(&state.settings).unwrap();
        settings.privacy_choice_made = true;
        settings.check_updates_at_launch = false;
    }
    let config = UpdateConfig {
        public_key: "test-pub".into(),
        feed: "https://localsr.com/updates/beta.json".into(),
        backend: "mps".into(),
        engine_id: "macos-arm64-mps-new083".into(),
        kind: "native".into(),
    };
    // Even without a signed file list, a superseded same-backend engine triggers no waiting
    // startup notice once bundled_engine_path is populated, and its row is unselected.
    let stale_list = paths
        .next_root
        .join("engines")
        .join(stale_mps)
        .join(crate::engine_files::SIGNED_LIST_FILE);
    let _ = fs::remove_file(&stale_list);
    assert_eq!(
        crate::engine_manager::engine_waiting_notice(
            &state,
            &config,
            std::env::consts::OS,
            std::env::consts::ARCH
        ),
        None
    );
    let snap = crate::engine_manager::snapshot_for(
        &state,
        &config,
        crate::types::EngineRecommendation::default(),
    );
    let stale_row = snap
        .installed
        .iter()
        .find(|engine| engine.id == stale_mps)
        .unwrap();
    assert!(!stale_row.active && !stale_row.selected);

    // By contrast, a selected cross-backend GPU engine awaiting its signed file list on a CPU
    // package keeps `selected = true` while the bundled CPU engine runs meanwhile, triggers the
    // waiting notice when automatic checks are off, and refuses removal while active-engine.txt
    // selects it.
    let gpu_list = paths
        .next_root
        .join("engines")
        .join(gpu_id)
        .join(crate::engine_files::SIGNED_LIST_FILE);
    let _ = fs::remove_file(&gpu_list);
    fs::write(paths.next_root.join("active-engine.txt"), gpu_id).unwrap();
    let cpu_config = UpdateConfig {
        public_key: "test-pub".into(),
        feed: "https://localsr.com/updates/beta.json".into(),
        backend: "cpu".into(),
        engine_id: "windows-x64-cpu-new083".into(),
        kind: "native".into(),
    };
    assert!(crate::engine_manager::engine_waiting_notice(
        &state,
        &cpu_config,
        std::env::consts::OS,
        std::env::consts::ARCH
    )
    .is_some());
    let cpu_snap = crate::engine_manager::snapshot_for(
        &state,
        &cpu_config,
        crate::types::EngineRecommendation::default(),
    );
    let gpu_row = cpu_snap
        .installed
        .iter()
        .find(|engine| engine.id == gpu_id)
        .unwrap();
    assert!(!gpu_row.active);
    assert!(gpu_row.awaiting_file_list && gpu_row.selected);
    assert!(crate::engine_manager::remove_engine_in(&state, None, &cpu_config, gpu_id).is_err());

    fs::write(paths.next_root.join("active-engine.txt"), stale_mps).unwrap();
    crate::engine_manager::remove_engine_in(&state, None, &config, stale_mps).unwrap();
    assert!(!paths.next_root.join("active-engine.txt").exists());
    assert!(!paths.next_root.join("engines").join(stale_mps).exists());
}
