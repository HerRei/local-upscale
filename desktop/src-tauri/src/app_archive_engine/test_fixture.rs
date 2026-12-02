//! A Mac release in miniature, signed with the release tooling's test key: the app archive
//! with its engine in `LocalSR.app/Contents/Resources/engine`, and the engine package built
//! from the engine's files as `prepare_engine_payload.py` builds it (links archived as the
//! files they name), with its update manifest and its signed file list as the feed names
//! them.
use std::{io::Write, path::Path};

use flate2::{write::GzEncoder, Compression};
use sha2::{Digest, Sha256};

use crate::{
    engine_files::test_signing,
    updates::{worker_executable_name, DownloadFile, EngineUpdate},
};

pub(crate) const ENGINE: &str = "LocalSR.app/Contents/Resources/engine";
pub(crate) const ID: &str = "macos-arm64-mps-0123456789ab";
/// The name the updater gives the downloaded app package.
pub(crate) const APPLICATION: &str = "application.update";
const PART: &str = "LocalSR-v1.2.3-beta-macOS-arm64.engine.tar.gz.part-0001";
const MANIFEST: &str = "LocalSR-v1.2.3-beta-macOS-arm64.engine-update.json";
const LIST: &str = "LocalSR-v1.2.3-beta-macOS-arm64.engine-files.json";

/// An entry of a tar archive, by its path in the archive.
#[derive(Clone)]
pub(crate) enum Entry {
    Folder(String),
    File(String, Vec<u8>, u32),
    Symlink(String, String),
    HardLink(String, String),
    Fifo(String),
    /// A file whose stored name is exactly these bytes, unchecked (`../x`).
    RawName(Vec<u8>, Vec<u8>),
    /// An entry of another type (contiguous, GNU sparse), with data.
    Typed(String, tar::EntryType, Vec<u8>),
    /// A file whose name is given in a PAX header, as bsdtar does for a name over 100
    /// characters (the header itself holds a placeholder).
    PaxFile(String, Vec<u8>, u32),
    /// A sparse file as bsdtar writes it by default: a regular entry under a made-up name
    /// whose PAX header carries the real name and the sparse map (GNU sparse 1.0).
    PaxSparse {
        made_up: String,
        real: String,
        data: Vec<u8>,
    },
}

/// A file of the engine: its path in the engine, its bytes and its mode.
pub(crate) type EngineFile = (String, Vec<u8>, u32);

/// The engine's files: the worker, a library, a helper and data in folders.
pub(crate) fn engine_files() -> Vec<EngineFile> {
    vec![
        (worker_executable_name().into(), b"worker".to_vec(), 0o755),
        (
            "_internal/libtorch.dylib".into(),
            b"library".to_vec(),
            0o644,
        ),
        ("_internal/edit/sd-cli".into(), b"helper".to_vec(), 0o755),
        ("_internal/data/weights.json".into(), b"{}".to_vec(), 0o644),
    ]
}

/// `path` in the archive's engine folder.
pub(crate) fn in_engine(path: &str) -> String {
    format!("{ENGINE}/{path}")
}

/// The app archive's entries as bsdtar writes them: each folder before what it holds, the
/// host, a resource, and the engine `files`.
pub(crate) fn app_entries(files: &[EngineFile]) -> Vec<Entry> {
    let mut entries = vec![
        Entry::Folder("LocalSR.app".into()),
        Entry::Folder("LocalSR.app/Contents".into()),
        Entry::Folder("LocalSR.app/Contents/MacOS".into()),
        Entry::File(
            "LocalSR.app/Contents/MacOS/LocalSR".into(),
            b"host".to_vec(),
            0o755,
        ),
        Entry::Folder("LocalSR.app/Contents/Resources".into()),
        Entry::File(
            "LocalSR.app/Contents/Resources/LocalSR.icns".into(),
            b"icon".to_vec(),
            0o644,
        ),
        Entry::Folder(ENGINE.into()),
    ];
    let mut folders = std::collections::BTreeSet::new();
    for (path, _, _) in files {
        let mut folder = Path::new(path).parent();
        while let Some(path) = folder.filter(|path| !path.as_os_str().is_empty()) {
            folders.insert(path.to_string_lossy().into_owned());
            folder = path.parent();
        }
    }
    entries.extend(
        folders
            .into_iter()
            .map(|folder| Entry::Folder(in_engine(&folder))),
    );
    entries.extend(
        files
            .iter()
            .map(|(path, data, mode)| Entry::File(in_engine(path), data.clone(), *mode)),
    );
    entries
}

/// A gzip tar of `entries`, in order.
pub(crate) fn tar_gz(entries: &[Entry]) -> Vec<u8> {
    let mut archive = tar::Builder::new(Vec::new());
    for entry in entries {
        let mut header = tar::Header::new_gnu();
        header.set_mtime(0);
        match entry {
            Entry::Folder(path) => {
                header.set_entry_type(tar::EntryType::Directory);
                header.set_mode(0o755);
                header.set_size(0);
                archive
                    .append_data(&mut header, path, std::io::empty())
                    .unwrap();
            }
            Entry::File(path, data, mode) => {
                header.set_mode(*mode);
                header.set_size(data.len() as u64);
                archive
                    .append_data(&mut header, path, data.as_slice())
                    .unwrap();
            }
            Entry::Symlink(path, target) | Entry::HardLink(path, target) => {
                header.set_entry_type(if matches!(entry, Entry::Symlink(..)) {
                    tar::EntryType::Symlink
                } else {
                    tar::EntryType::Link
                });
                header.set_mode(0o755);
                header.set_size(0);
                archive.append_link(&mut header, path, target).unwrap();
            }
            Entry::Fifo(path) => {
                header.set_entry_type(tar::EntryType::Fifo);
                header.set_mode(0o644);
                header.set_size(0);
                archive
                    .append_data(&mut header, path, std::io::empty())
                    .unwrap();
            }
            Entry::Typed(path, kind, data) => {
                header.set_entry_type(*kind);
                if *kind == tar::EntryType::GNUSparse {
                    header
                        .as_gnu_mut()
                        .unwrap()
                        .set_real_size(data.len() as u64);
                }
                header.set_mode(0o644);
                header.set_size(data.len() as u64);
                archive
                    .append_data(&mut header, path, data.as_slice())
                    .unwrap();
            }
            Entry::PaxFile(path, data, mode) => {
                archive
                    .append_pax_extensions([("path", path.as_bytes())])
                    .unwrap();
                header.set_mode(*mode);
                header.set_size(data.len() as u64);
                archive
                    .append_data(&mut header, "pax-placeholder", data.as_slice())
                    .unwrap();
            }
            Entry::PaxSparse {
                made_up,
                real,
                data,
            } => {
                let mut body = format!("1\n0\n{}\n", data.len()).into_bytes();
                body.resize(512, 0);
                body.extend_from_slice(data);
                let size = data.len().to_string();
                archive
                    .append_pax_extensions([
                        ("GNU.sparse.major", b"1".as_slice()),
                        ("GNU.sparse.minor", b"0"),
                        ("GNU.sparse.name", real.as_bytes()),
                        ("GNU.sparse.realsize", size.as_bytes()),
                    ])
                    .unwrap();
                header.set_mode(0o644);
                header.set_size(body.len() as u64);
                archive
                    .append_data(&mut header, made_up, body.as_slice())
                    .unwrap();
            }
            Entry::RawName(name, data) => {
                header.set_mode(0o644);
                header.set_size(data.len() as u64);
                header.as_mut_bytes()[..100].fill(0);
                header.as_mut_bytes()[..name.len()].copy_from_slice(name);
                header.set_cksum();
                archive.append(&header, data.as_slice()).unwrap();
            }
        }
    }
    let mut gzip = GzEncoder::new(Vec::new(), Compression::fast());
    gzip.write_all(&archive.into_inner().unwrap()).unwrap();
    gzip.finish().unwrap()
}

fn hex(bytes: &[u8]) -> String {
    bytes.iter().map(|byte| format!("{byte:02x}")).collect()
}

/// `data` as the feed describes a file, signed with the test key.
pub(crate) fn signed(name: &str, data: &[u8]) -> DownloadFile {
    DownloadFile {
        name: name.into(),
        url: format!("https://example.test/{name}"),
        size: data.len() as u64,
        sha256: hex(&Sha256::digest(data)),
        signature: test_signing::sign(data),
    }
}

/// A release whose app archive holds `app` and whose engine package holds `engine`.
pub(crate) struct Release {
    /// The app package as the update downloads it.
    pub application: DownloadFile,
    pub archive: Vec<u8>,
    /// The engine entry of the feed: manifest, parts and list.
    pub engine: EngineUpdate,
    pub manifest: Vec<u8>,
    pub list: Vec<u8>,
    /// The engine package's part, which the app archive spares.
    pub part: Vec<u8>,
}

impl Release {
    /// Put what the update downloads before it reads the app archive into `directory`: the
    /// app package, the engine manifest and the file list. No part.
    pub(crate) fn write(&self, directory: &Path) {
        std::fs::write(directory.join(APPLICATION), &self.archive).unwrap();
        std::fs::write(directory.join(&self.engine.manifest.name), &self.manifest).unwrap();
        std::fs::write(directory.join(LIST), &self.list).unwrap();
    }

    /// What the feed serves: every file of the release by its name.
    pub(crate) fn served(&self) -> Vec<(String, Vec<u8>)> {
        vec![
            (APPLICATION.into(), self.archive.clone()),
            (MANIFEST.into(), self.manifest.clone()),
            (PART.into(), self.part.clone()),
            (LIST.into(), self.list.clone()),
        ]
    }
}

/// The release of `engine` for this host, with `app` as its app archive.
pub(crate) fn release(app: &[Entry], engine: &[EngineFile]) -> Release {
    let entries: Vec<Entry> = engine
        .iter()
        .map(|(path, data, mode)| Entry::File(path.clone(), data.clone(), *mode))
        .collect();
    let part = tar_gz(&entries);
    let manifest = serde_json::to_vec(&serde_json::json!({
        "schema_version": 1,
        "format": "tar.gz.parts",
        "backend": "MPS",
        "file_count": engine.len(),
        "unpacked_bytes": engine.iter().map(|(_, data, _)| data.len()).sum::<usize>(),
        "parts": [{"filename": PART, "size": part.len(), "sha256": hex(&Sha256::digest(&part))}],
    }))
    .unwrap();
    let (list, files) = test_signing::package_list_from(
        &manifest,
        &[(PART.into(), part.clone())],
        ID,
        (std::env::consts::OS, std::env::consts::ARCH),
        "https://example.test",
        LIST,
    );
    let archive = tar_gz(app);
    Release {
        application: signed(APPLICATION, &archive),
        archive,
        engine: EngineUpdate {
            id: ID.into(),
            manifest: signed(MANIFEST, &manifest),
            parts: vec![signed(PART, &part)],
            files: Some(files),
            chunks: None,
            packs: Vec::new(),
        },
        manifest,
        list,
        part,
    }
}

/// The release whose app archive holds exactly the engine of its package.
pub(crate) fn matching_release() -> Release {
    release(&app_entries(&engine_files()), &engine_files())
}
