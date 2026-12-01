use super::test_fixture::{
    app_entries, engine_files, in_engine, matching_release, release, signed, EngineFile, Entry,
    Release, APPLICATION, ID,
};
use super::*;
use crate::engine_files::test_signing;

const HOST: (&str, &str) = (std::env::consts::OS, std::env::consts::ARCH);

fn check_release(release: &Release) -> AppResult<()> {
    let directory = tempfile::tempdir().unwrap();
    release.write(directory.path());
    check(
        directory.path(),
        &release.application,
        &release.engine,
        &test_signing::public_key(),
        HOST,
        &AtomicBool::new(false),
    )
}

/// Unpack `release`'s app archive as the install does, into a new `engine` folder.
fn unpack_release(release: &Release) -> (tempfile::TempDir, AppResult<UnpackedEngine>) {
    let directory = tempfile::tempdir().unwrap();
    release.write(directory.path());
    let staging = directory.path().join("staging");
    fs::create_dir(&staging).unwrap();
    let result = unpack(
        &release.archive,
        directory.path(),
        &release.engine,
        &test_signing::public_key(),
        &staging.join("engine"),
        HOST,
    );
    (directory, result)
}

/// The engine's files with `path` holding `data` instead.
fn with_file(path: &str, data: &[u8]) -> Vec<EngineFile> {
    let mut files = engine_files();
    files.retain(|(name, _, _)| name != path);
    files.push((path.into(), data.to_vec(), 0o644));
    files
}

#[test]
fn an_app_archive_holding_the_listed_engine_passes_and_unpacks_to_exactly_that_engine() {
    let release = matching_release();
    check_release(&release).unwrap();

    let (directory, unpacked) = unpack_release(&release);
    let (files, list) = unpacked.unwrap();
    assert_eq!(files, list.files);
    assert_eq!(list.engine_id, ID);
    let engine = directory.path().join("staging/engine");
    for (path, data, _mode) in engine_files() {
        let unpacked = engine.join(&path);
        assert!(!fs::symlink_metadata(&unpacked)
            .unwrap()
            .file_type()
            .is_symlink());
        assert_eq!(fs::read(&unpacked).unwrap(), data, "{path}");
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            let mode = fs::metadata(&unpacked).unwrap().permissions().mode() & 0o777;
            assert_eq!(mode, _mode, "{path}");
        }
    }
    // Only the engine: nothing of the rest of the app.
    let mut names: Vec<String> = Vec::new();
    let mut folders = vec![engine.clone()];
    while let Some(folder) = folders.pop() {
        for entry in fs::read_dir(folder).unwrap() {
            let path = entry.unwrap().path();
            if path.is_dir() {
                folders.push(path);
            } else {
                names.push(
                    path.strip_prefix(&engine)
                        .unwrap()
                        .to_string_lossy()
                        .replace('\\', "/"),
                );
            }
        }
    }
    names.sort();
    let mut expected: Vec<String> = engine_files()
        .into_iter()
        .map(|(path, _, _)| path)
        .collect();
    expected.sort();
    assert_eq!(names, expected);
}

/// An engine in the archive that differs from the package's in any way is refused, by the
/// check at download and by the unpacking at install, with the reason.
#[test]
fn an_app_archive_engine_that_differs_from_its_list_is_refused() {
    let library = "_internal/libtorch.dylib";
    let cases: Vec<(&str, Vec<Entry>, Vec<EngineFile>, &str)> = vec![
        (
            "one byte changed",
            app_entries(&with_file(library, b"librarz")),
            engine_files(),
            "differs from its signed file list (different: _internal/libtorch.dylib)",
        ),
        (
            "a file missing",
            app_entries(&engine_files()[..3]),
            engine_files(),
            "differs from its signed file list (missing: _internal/data/weights.json)",
        ),
        (
            "an empty file more",
            app_entries(&with_file("_internal/extra.dylib", b"")),
            engine_files(),
            "differs from its signed file list (not on the list: _internal/extra.dylib)",
        ),
        // Reading stops once the engine is larger than its list.
        (
            "a file more",
            app_entries(&with_file("_internal/extra.dylib", b"extra")),
            engine_files(),
            "larger than its file list",
        ),
    ];
    for (case, app, engine, reason) in cases {
        let release = release(&app, &engine);
        let error = check_release(&release).unwrap_err().to_string();
        assert!(error.contains(reason), "{case}: {error}");
        let (_directory, unpacked) = unpack_release(&release);
        let error = unpacked.err().unwrap().to_string();
        assert!(
            error.contains("differs from its") || error.contains("exceeds its manifest"),
            "{case}: {error}"
        );
    }
}

/// A link in the engine folder is refused, wherever it points: the one that leaves the
/// folder would otherwise bring the bytes of any file of the app (or of the computer) into
/// the engine under a listed name.
#[test]
fn a_link_in_the_app_archive_engine_is_refused_wherever_it_points() {
    let library = "_internal/libtorch.dylib";
    // The package (and so the list) holds what the link would read: the host's bytes.
    let engine = with_file(library, b"host");
    let others: Vec<_> = engine
        .iter()
        .filter(|(path, _, _)| path != library)
        .cloned()
        .collect();
    let links = [
        Entry::Symlink(in_engine(library), "../../../MacOS/LocalSR".into()),
        Entry::Symlink(
            in_engine(library),
            "/Applications/LocalSR.app/Contents/MacOS/LocalSR".into(),
        ),
        Entry::HardLink(
            in_engine(library),
            "LocalSR.app/Contents/MacOS/LocalSR".into(),
        ),
        // Inside the engine as well: an installed engine holds no links.
        Entry::Symlink(in_engine(library), "../localsr-worker".into()),
    ];
    for link in links {
        let mut app = app_entries(&others);
        app.push(link);
        let release = release(&app, &engine);
        let error = check_release(&release).unwrap_err().to_string();
        assert!(error.contains("link or a special file"), "{error}");
        let (_directory, unpacked) = unpack_release(&release);
        let error = unpacked.err().unwrap().to_string();
        assert!(error.contains("link or a special file"), "{error}");
    }
}

#[test]
fn an_app_archive_with_a_strange_layout_is_refused() {
    let mut special = app_entries(&engine_files());
    special.push(Entry::Fifo(in_engine("_internal/pipe")));
    let mut twice = app_entries(&engine_files());
    twice.push(Entry::File(
        in_engine("_INTERNAL/libtorch.dylib"),
        b"library".to_vec(),
        0o644,
    ));
    let mut climbing = app_entries(&engine_files());
    climbing.push(Entry::RawName(
        b"LocalSR.app/Contents/Resources/engine/../engine/x".to_vec(),
        b"x".to_vec(),
    ));
    let mut second_bundle = app_entries(&engine_files());
    second_bundle.push(Entry::File(
        "Other.app/Contents/Resources/engine/extra".into(),
        b"x".to_vec(),
        0o644,
    ));
    let mut linked_folder = vec![
        Entry::Folder("LocalSR.app".into()),
        Entry::Folder("LocalSR.app/Contents".into()),
        Entry::Symlink("LocalSR.app/Contents/Resources".into(), "/tmp".into()),
    ];
    linked_folder.extend(
        app_entries(&engine_files())
            .into_iter()
            .filter(|entry| matches!(entry, Entry::File(path, ..) if path.contains("/engine/"))),
    );
    for (app, reason) in [
        (special, "link or a special file"),
        (twice, "twice"),
        (climbing, "unsafe path"),
        (second_bundle, "more than one bundle"),
        (linked_folder, "not a plain folder"),
    ] {
        let error = check_release(&release(&app, &engine_files()))
            .unwrap_err()
            .to_string();
        assert!(error.contains(reason), "{reason}: {error}");
    }
}

/// The archive counts only as the signed bytes: changed on disk, cut short, or signed by
/// another key, it is refused, even when its engine is the listed one.
#[test]
fn the_check_reads_only_the_signed_app_archive() {
    let release = matching_release();
    let directory = tempfile::tempdir().unwrap();
    release.write(directory.path());
    let run = |application: &crate::updates::DownloadFile| {
        check(
            directory.path(),
            application,
            &release.engine,
            &test_signing::public_key(),
            HOST,
            &AtomicBool::new(false),
        )
    };
    run(&release.application).unwrap();

    let mut another_key = release.application.clone();
    another_key.signature = test_signing::sign_with_another_key(&release.archive);
    assert!(run(&another_key).is_err());

    // The same engine in an archive with other bytes (another compression).
    let rebuilt = {
        let mut gzip = flate2::write::GzEncoder::new(Vec::new(), flate2::Compression::best());
        std::io::Write::write_all(&mut gzip, &{
            let mut plain = Vec::new();
            GzDecoder::new(release.archive.as_slice())
                .read_to_end(&mut plain)
                .unwrap();
            plain
        })
        .unwrap();
        gzip.finish().unwrap()
    };
    assert_ne!(rebuilt, release.archive);
    fs::write(directory.path().join(APPLICATION), &rebuilt).unwrap();
    let error = run(&release.application).unwrap_err().to_string();
    assert!(error.contains("verification failed"), "{error}");

    fs::write(
        directory.path().join(APPLICATION),
        &release.archive[..release.archive.len() - 1],
    )
    .unwrap();
    assert!(run(&release.application).is_err());

    let mut longer = release.archive.clone();
    longer.push(0);
    fs::write(directory.path().join(APPLICATION), &longer).unwrap();
    assert!(run(&release.application).is_err());
}

/// The list must be this release's own, signed with the release key, for this engine and
/// host, and its manifest's parts must be the parts the release statement names.
#[test]
fn the_app_archive_engine_is_held_only_against_this_releases_signed_list() {
    let release = matching_release();
    type Mutation = Box<dyn Fn(&mut Release)>;
    let mutations: Vec<(&str, Mutation)> = vec![
        (
            "list signed by another key",
            Box::new(|release: &mut Release| {
                let files = release.engine.files.as_mut().unwrap();
                files.signature = test_signing::sign_with_another_key(&release.list);
            }),
        ),
        (
            "list of another engine",
            Box::new(|release: &mut Release| {
                let mut document: serde_json::Value =
                    serde_json::from_slice(&release.list).unwrap();
                document["engine_id"] = serde_json::json!("macos-arm64-mps-another");
                release.list = serde_json::to_vec(&document).unwrap();
                release.engine.files = Some(signed(
                    &release.engine.files.as_ref().unwrap().name,
                    &release.list,
                ));
            }),
        ),
        (
            "list of another build of this engine (other parts)",
            Box::new(|release: &mut Release| {
                let mut document: serde_json::Value =
                    serde_json::from_slice(&release.list).unwrap();
                document["parts"][0]["sha256"] = serde_json::json!("0".repeat(64));
                release.list = serde_json::to_vec(&document).unwrap();
                release.engine.files = Some(signed(
                    &release.engine.files.as_ref().unwrap().name,
                    &release.list,
                ));
            }),
        ),
        (
            "manifest naming parts the statement does not",
            Box::new(|release: &mut Release| {
                release.engine.parts[0].sha256 = "0".repeat(64);
            }),
        ),
        (
            "no list",
            Box::new(|release: &mut Release| {
                release.engine.files = None;
            }),
        ),
    ];
    for (case, mutate) in mutations {
        let mut changed = matching_release();
        mutate(&mut changed);
        assert!(check_release(&changed).is_err(), "{case}");
        let (_directory, unpacked) = unpack_release(&changed);
        assert!(unpacked.is_err(), "{case}");
    }
    check_release(&release).unwrap();
}

/// The copy needs room for the whole engine first; with less, nothing is written.
#[test]
fn too_little_room_for_the_engine_refuses_before_anything_is_written() {
    let release = matching_release();
    let size: u64 = engine_files()
        .iter()
        .map(|(_, data, _)| data.len() as u64)
        .sum();
    for (free, refused) in [
        (0, true),
        (size + SPACE_MARGIN - 1, true),
        (size + SPACE_MARGIN, false),
    ] {
        engine_payload::FREE_SPACE.with(|bytes| bytes.set(Some(free)));
        let (directory, unpacked) = unpack_release(&release);
        engine_payload::FREE_SPACE.with(|bytes| bytes.set(None));
        assert_eq!(unpacked.is_err(), refused, "{free}");
        if refused {
            let error = unpacked.err().unwrap().to_string();
            assert!(error.contains("Not enough free disk space"), "{error}");
            assert!(!directory.path().join("staging/engine").exists());
        }
    }
}

#[test]
fn a_cancelled_check_stops() {
    let release = matching_release();
    let directory = tempfile::tempdir().unwrap();
    release.write(directory.path());
    let error = check(
        directory.path(),
        &release.application,
        &release.engine,
        &test_signing::public_key(),
        HOST,
        &AtomicBool::new(true),
    )
    .unwrap_err();
    assert!(error.to_string().contains("cancelled"), "{error}");
}

/// Checked against the published 0.6.4 Mac release: its app archive and its engine package,
/// with the list `prepare_engine_payload.py` would write for that package (0.6.4 published
/// none), all signed with the test key. Prints the sizes and the times.
#[test]
#[ignore = "requires LOCALSR_REAL_MAC_RELEASE: a folder with a published Mac app archive, engine manifest and engine part"]
fn a_published_mac_app_archive_holds_its_engine_package() {
    let folder = std::path::PathBuf::from(std::env::var_os("LOCALSR_REAL_MAC_RELEASE").unwrap());
    let find = |suffix: &str| {
        fs::read_dir(&folder)
            .unwrap()
            .map(|entry| entry.unwrap().path())
            .find(|path| path.to_string_lossy().ends_with(suffix))
            .unwrap_or_else(|| panic!("no *{suffix} in {}", folder.display()))
    };
    let archive = fs::read(find(".app.tar.gz")).unwrap();
    let manifest = fs::read(find(".engine-payload.json")).unwrap();
    let part_path = find(".engine.tar.gz.part-0001");
    let part_name = part_path
        .file_name()
        .unwrap()
        .to_string_lossy()
        .into_owned();
    let part = fs::read(&part_path).unwrap();
    let parsed = engine_payload::parse_manifest(&manifest).unwrap();
    let id = parsed.engine_id.clone().unwrap();
    let started = std::time::Instant::now();
    let (list, list_file) = test_signing::package_list_from(
        &manifest,
        &[(part_name.clone(), part.clone())],
        &id,
        ("macos", "aarch64"),
        "https://example.test",
        "engine-files.json",
    );
    eprintln!("list from the engine package: {:?}", started.elapsed());
    let directory = tempfile::tempdir().unwrap();
    fs::write(directory.path().join(APPLICATION), &archive).unwrap();
    fs::write(directory.path().join("engine-payload.json"), &manifest).unwrap();
    fs::write(directory.path().join("engine-files.json"), &list).unwrap();
    let engine = crate::updates::EngineUpdate {
        id,
        manifest: signed("engine-payload.json", &manifest),
        parts: vec![signed(&part_name, &part)],
        files: Some(list_file),
    };
    drop(part);
    let application = signed(APPLICATION, &archive);
    let started = std::time::Instant::now();
    check(
        directory.path(),
        &application,
        &engine,
        &test_signing::public_key(),
        ("macos", "aarch64"),
        &AtomicBool::new(false),
    )
    .unwrap();
    eprintln!("download check: {:?}", started.elapsed());
    let staging = directory.path().join("staging");
    fs::create_dir(&staging).unwrap();
    let started = std::time::Instant::now();
    let (files, _) = unpack(
        &archive,
        directory.path(),
        &engine,
        &test_signing::public_key(),
        &staging.join("engine"),
        ("macos", "aarch64"),
    )
    .unwrap();
    eprintln!("unpack and hash: {:?}", started.elapsed());
    let unpacked: u64 = files.iter().map(|file| file.size).sum();
    let today = application.size + engine.manifest.size + engine.parts[0].size + list.len() as u64;
    let now = application.size + engine.manifest.size + list.len() as u64;
    eprintln!(
        "{} files, {unpacked} bytes unpacked; download today {today} bytes, from the app archive {now} bytes ({:.1} % less)",
        files.len(),
        100.0 * (today - now) as f64 / today as f64
    );
}
