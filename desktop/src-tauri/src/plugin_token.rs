//! The plugin token: a random secret in the account's profile folder, beside
//! `settings.json`, that the Lightroom Classic and Photoshop plugins read and copy into the
//! run files they write (`docs/design/adobe-plugins.md`, "Security"). Only a run file that
//! carries it may start work, choose output folders or ask for a result file; a run file
//! that arrived by download cannot know it.
//!
//! An installed LocalSR makes it in its profile folder, the one the plugins read. A portable
//! copy never makes one (its data folder can be prepared by someone else, and the plugins do
//! not look there); it uses the account's token when an installed LocalSR made one, and
//! otherwise its run files only add their files.

use std::{
    fmt, fs,
    io::{ErrorKind, Write},
    path::{Path, PathBuf},
};

/// The file in the profile folder (`AppPaths::next_root`) that holds the token.
pub const TOKEN_FILE: &str = "plugin-token";

/// Private subfolder in the profile folder where authenticated plugin requests wait to be
/// consumed once by a one-use `request_ref` in a `.localsr-run` stub.
pub const REQUESTS_DIR: &str = "plugin-requests";

/// Stale unconsumed private requests older than this are swept on startup.
const STALE_REQUEST_AGE: std::time::Duration = std::time::Duration::from_secs(10 * 60);

/// The lock file beside it that making the token holds (`ensure`).
const LOCK_FILE: &str = "plugin-token.lock";

/// The token is 32 random bytes, written as 64 lowercase hexadecimal digits.
const TOKEN_LENGTH: usize = 64;

#[derive(Clone, PartialEq, Eq)]
pub struct PluginToken(String);

impl fmt::Debug for PluginToken {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        formatter.write_str("PluginToken(..)")
    }
}

impl PluginToken {
    fn parse(text: &str) -> Option<Self> {
        let text = text.trim();
        (text.len() == TOKEN_LENGTH
            && text
                .bytes()
                .all(|byte| byte.is_ascii_digit() || (b'a'..=b'f').contains(&byte)))
        .then(|| Self(text.to_owned()))
    }

    #[cfg(test)]
    pub fn for_test(text: &str) -> Self {
        Self::parse(text).expect("a test token is 64 lowercase hex digits")
    }

    /// Whether `claimed` is this token, compared in constant time (`subtle`).
    pub fn matches(&self, claimed: &str) -> bool {
        use subtle::ConstantTimeEq;
        let (expected, claimed) = (self.0.as_bytes(), claimed.as_bytes());
        expected.len() == claimed.len() && bool::from(expected.ct_eq(claimed))
    }

    /// Lowercase hex HMAC-SHA256 over `message` keyed by this token's ASCII UTF-8 bytes.
    /// Used to authenticate plugin progress reports so a process that can read and replace a
    /// report file cannot forge a modified report by copying its `session_id`.
    pub fn sign_hmac_sha256_hex(&self, message: &[u8]) -> String {
        use ring::hmac;
        use std::fmt::Write as _;
        let key = hmac::Key::new(hmac::HMAC_SHA256, self.0.as_bytes());
        let tag = hmac::sign(&key, message);
        let mut out = String::with_capacity(64);
        for byte in tag.as_ref() {
            let _ = write!(&mut out, "{byte:02x}");
        }
        out
    }
}

/// The account's profile folder (`AppPaths::next_root` of an installed LocalSR), where the
/// token is kept and the plugins look for it.
pub fn account_folder() -> Option<PathBuf> {
    directories::BaseDirs::new().map(|dirs| dirs.data_local_dir().join("LocalSR").join("next"))
}

/// Private directory inside `next_root` holding one-use authenticated plugin request payloads.
pub fn requests_dir(next_root: &Path) -> PathBuf {
    next_root.join(REQUESTS_DIR)
}

/// Whether `reference` is a valid unpredictable lowercase hex request reference (32–64 hex chars).
pub fn is_valid_request_ref(reference: &str) -> bool {
    (32..=64).contains(&reference.len())
        && reference
            .bytes()
            .all(|byte| byte.is_ascii_digit() || (b'a'..=b'f').contains(&byte))
}

/// Ensure `<next_root>/plugin-requests` exists as a private user-owned directory (`0o700` on
/// Unix, never a symlink) and remove stale unconsumed request files older than 10 minutes.
pub fn ensure_requests_dir(next_root: &Path) -> Result<PathBuf, String> {
    let dir_path = requests_dir(next_root);
    if let Ok(meta) = fs::symlink_metadata(&dir_path) {
        if meta.file_type().is_symlink() || !meta.file_type().is_dir() {
            fs::remove_file(&dir_path).map_err(|error| error.to_string())?;
        }
    }
    let handle = crate::verified_dir::VerifiedDirHandle::open_or_create_private(&dir_path)
        .map_err(|error| error.to_string())?;
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        if handle.verify_private_owner().is_err() {
            fs::set_permissions(handle.path(), fs::Permissions::from_mode(0o700))
                .map_err(|error| error.to_string())?;
            handle
                .verify_private_owner()
                .map_err(|error| error.to_string())?;
        }
    }
    sweep_stale_requests(&handle);
    Ok(handle.path().to_path_buf())
}

fn sweep_stale_requests(dir: &crate::verified_dir::VerifiedDirHandle) {
    let Ok(entries) = fs::read_dir(dir.path()) else {
        return;
    };
    for entry in entries.flatten() {
        let Some(name) = entry.file_name().to_str().map(str::to_owned) else {
            continue;
        };
        if !name.ends_with(".json") && !name.ends_with(".claimed") {
            continue;
        }
        let Ok(meta) = fs::symlink_metadata(entry.path()) else {
            continue;
        };
        let expired = meta
            .modified()
            .ok()
            .and_then(|modified| modified.elapsed().ok())
            .is_some_and(|age| age > STALE_REQUEST_AGE);
        if expired {
            let _ = dir.unlink_file(&name);
        }
    }
}

/// Atomically claim, consume (unlink), and read a one-use private request payload referenced by
/// `request_ref` from `requests_dir`. Returns `None` if the reference is malformed, missing,
/// already claimed/consumed by another reader, not private/user-owned, group/world-writable, a
/// symlink/hardlink/FIFO, unlink fails, or the payload is larger than `max_bytes`.
pub fn consume_private_request(
    requests_dir: &Path,
    request_ref: &str,
    max_bytes: u64,
) -> Option<Vec<u8>> {
    use std::io::Read;
    if !is_valid_request_ref(request_ref) {
        return None;
    }
    let dir = crate::verified_dir::VerifiedDirHandle::open_existing(requests_dir).ok()?;
    dir.verify_private_owner().ok()?;
    let file_name = format!("{request_ref}.json");
    let claim_name = format!(".{request_ref}.{}.claimed", uuid::Uuid::new_v4().simple());
    let (file, _, meta) = dir
        .claim_and_consume_private_file(&file_name, &claim_name)
        .ok()?;
    if meta.len() > max_bytes {
        return None;
    }
    let mut bytes = Vec::new();
    file.take(max_bytes + 1).read_to_end(&mut bytes).ok()?;
    (bytes.len() as u64 <= max_bytes).then_some(bytes)
}

/// Open without following a link at the name: a link is refused (macOS, Linux) or opened as
/// itself, which is not a plain file (Windows).
fn open_no_follow(options: &mut fs::OpenOptions, path: &Path) -> std::io::Result<fs::File> {
    #[cfg(any(target_os = "macos", target_os = "linux"))]
    {
        use std::os::unix::fs::OpenOptionsExt;
        options.custom_flags(libc::O_NOFOLLOW);
    }
    #[cfg(windows)]
    {
        use std::os::windows::fs::OpenOptionsExt;
        const FILE_FLAG_OPEN_REPARSE_POINT: u32 = 0x0020_0000;
        options.custom_flags(FILE_FLAG_OPEN_REPARSE_POINT);
    }
    options.open(path)
}

/// On macOS and Linux: the file belongs to this user and nobody else may read or write it.
/// On Windows the profile folder is the user's own.
#[cfg(any(target_os = "macos", target_os = "linux"))]
fn private_to_user(metadata: &fs::Metadata) -> bool {
    use std::os::unix::fs::MetadataExt;
    // SAFETY: geteuid has no preconditions and cannot fail.
    let user = unsafe { libc::geteuid() };
    metadata.mode() & 0o077 == 0 && metadata.uid() == user
}

#[cfg(not(any(target_os = "macos", target_os = "linux")))]
fn private_to_user(_metadata: &fs::Metadata) -> bool {
    true
}

/// The token in `next_root`, or `None` when there is none, it is damaged or half written, it
/// is a link or not a regular file (`regular_file::open`: a FIFO there cannot hold up LocalSR),
/// or (macOS, Linux) someone else owns it or may read it. Checked on the open file.
pub fn load(next_root: &Path) -> Option<PluginToken> {
    use std::io::Read;
    let file = crate::regular_file::open(&next_root.join(TOKEN_FILE)).ok()?;
    let metadata = file.metadata().ok()?;
    if metadata.len() > 1024 || !private_to_user(&metadata) {
        return None;
    }
    let mut text = String::new();
    file.take(1024).read_to_string(&mut text).ok()?;
    PluginToken::parse(&text)
}

/// The token in `next_root`, made the first time: random, and readable only by the user on
/// macOS and Linux (on Windows the profile folder is the user's own). It is made under an
/// exclusive lock on `plugin-token.lock` beside it, so two starts never replace each other's:
/// inside the lock a token file that cannot be used (damaged, a link, readable by others) is
/// removed, and a new one is created (only if nothing is there), written and synced. Nothing
/// else removes it. The error says why there is none.
pub fn ensure(next_root: &Path) -> Result<PluginToken, String> {
    let _ = ensure_requests_dir(next_root);
    if let Some(token) = load(next_root) {
        return Ok(token);
    }
    let lock = fs::OpenOptions::new()
        .create(true)
        .truncate(false)
        .write(true)
        .open(next_root.join(LOCK_FILE))
        .map_err(|error| error.to_string())?;
    fs2::FileExt::lock_exclusive(&lock).map_err(|error| error.to_string())?;
    let made = make_under_lock(next_root);
    let _ = fs2::FileExt::unlock(&lock);
    made
}

fn make_under_lock(next_root: &Path) -> Result<PluginToken, String> {
    // Another start may have made it while this one waited for the lock.
    if let Some(token) = load(next_root) {
        return Ok(token);
    }
    let path = next_root.join(TOKEN_FILE);
    match fs::symlink_metadata(&path) {
        // Unusable: removed (a link itself, never what it points to).
        Ok(_) => fs::remove_file(&path).map_err(|error| error.to_string())?,
        Err(error) if error.kind() == ErrorKind::NotFound => {}
        Err(error) => return Err(error.to_string()),
    }
    let token = random_token().ok_or("no random numbers are available")?;
    let mut options = fs::OpenOptions::new();
    options.write(true).create_new(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        options.mode(0o600);
    }
    let mut file = open_no_follow(&mut options, &path).map_err(|error| error.to_string())?;
    file.write_all(token.0.as_bytes())
        .and_then(|()| file.sync_all())
        .map_err(|error| error.to_string())?;
    drop(file);
    load(next_root).ok_or_else(|| "the new token could not be read back".to_owned())
}

fn random_token() -> Option<PluginToken> {
    use ring::rand::SecureRandom;
    let mut bytes = [0u8; 32];
    ring::rand::SystemRandom::new().fill(&mut bytes).ok()?;
    PluginToken::parse(
        &bytes
            .iter()
            .map(|byte| format!("{byte:02x}"))
            .collect::<String>(),
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_token_is_made_once_and_then_read_back() {
        let folder = tempfile::tempdir().unwrap();
        assert_eq!(load(folder.path()), None);
        let made = ensure(folder.path()).unwrap();
        assert_eq!(made.0.len(), 64);
        assert_eq!(ensure(folder.path()).ok(), Some(made.clone()));
        assert_eq!(load(folder.path()), Some(made.clone()));
        assert_ne!(
            ensure(tempfile::tempdir().unwrap().path()).ok(),
            Some(made),
            "every profile gets its own"
        );
    }

    #[cfg(unix)]
    #[test]
    fn only_the_user_can_read_the_token_file() {
        use std::os::unix::fs::PermissionsExt;
        let folder = tempfile::tempdir().unwrap();
        ensure(folder.path()).unwrap();
        let mode = fs::metadata(folder.path().join(TOKEN_FILE))
            .unwrap()
            .permissions()
            .mode();
        assert_eq!(mode & 0o777, 0o600);
    }

    #[test]
    fn a_damaged_token_file_is_replaced_and_a_link_is_never_followed() {
        let folder = tempfile::tempdir().unwrap();
        fs::write(folder.path().join(TOKEN_FILE), "not a token").unwrap();
        assert_eq!(load(folder.path()), None);
        assert!(ensure(folder.path()).is_ok());

        #[cfg(unix)]
        {
            let folder = tempfile::tempdir().unwrap();
            let elsewhere = folder.path().join("elsewhere");
            fs::write(&elsewhere, "a".repeat(64)).unwrap();
            std::os::unix::fs::symlink(&elsewhere, folder.path().join(TOKEN_FILE)).unwrap();
            assert_eq!(
                load(folder.path()),
                None,
                "a token behind a link is not read"
            );
            let made = ensure(folder.path()).unwrap();
            assert_ne!(made, PluginToken::for_test(&"a".repeat(64)));
            assert_eq!(fs::read_to_string(&elsewhere).unwrap(), "a".repeat(64));
        }
    }

    #[cfg(unix)]
    #[test]
    fn a_token_others_can_read_is_not_used_and_is_replaced() {
        use std::os::unix::fs::PermissionsExt;
        let folder = tempfile::tempdir().unwrap();
        let path = folder.path().join(TOKEN_FILE);
        fs::write(&path, "a".repeat(64)).unwrap();
        for mode in [0o644, 0o640, 0o604, 0o660] {
            fs::set_permissions(&path, fs::Permissions::from_mode(mode)).unwrap();
            assert_eq!(load(folder.path()), None, "{mode:o}");
        }
        let made = ensure(folder.path()).unwrap();
        assert_ne!(made, PluginToken::for_test(&"a".repeat(64)));
        assert_eq!(
            fs::metadata(&path).unwrap().permissions().mode() & 0o777,
            0o600
        );
    }

    #[test]
    fn making_the_token_keeps_one_that_exists_and_leaves_no_temporary_file() {
        let folder = tempfile::tempdir().unwrap();
        let first = ensure(folder.path()).unwrap();
        // A later start keeps the token that is there.
        assert_eq!(ensure(folder.path()).ok(), Some(first));
        let mut names: Vec<_> = fs::read_dir(folder.path())
            .unwrap()
            .map(|entry| entry.unwrap().file_name())
            .collect();
        names.sort();
        assert!(
            names == [REQUESTS_DIR, TOKEN_FILE] || names == [REQUESTS_DIR, TOKEN_FILE, LOCK_FILE],
            "{names:?}"
        );
    }

    #[test]
    fn starts_that_make_the_token_at_the_same_time_all_get_the_one_that_was_kept() {
        let folder = tempfile::tempdir().unwrap();
        let root = folder.path().to_path_buf();
        let threads: Vec<_> = (0..8)
            .map(|_| {
                let root = root.clone();
                std::thread::spawn(move || ensure(&root).unwrap())
            })
            .collect();
        let tokens: Vec<_> = threads
            .into_iter()
            .map(|thread| thread.join().unwrap())
            .collect();
        assert!(tokens.iter().all(|token| *token == tokens[0]));
        assert_eq!(load(&root), Some(tokens[0].clone()));
    }

    #[test]
    fn a_token_that_cannot_be_made_says_why() {
        let folder = tempfile::tempdir().unwrap();
        let not_a_folder = folder.path().join("file");
        fs::write(&not_a_folder, b"x").unwrap();
        assert!(ensure(&not_a_folder).is_err());
    }

    #[cfg(unix)]
    #[test]
    fn a_fifo_in_place_of_the_token_is_refused_without_waiting() {
        let folder = tempfile::tempdir().unwrap();
        let fifo = folder.path().join(TOKEN_FILE);
        let name = std::ffi::CString::new(fifo.to_str().unwrap()).unwrap();
        // SAFETY: a valid C string and mode; mkfifo has no other preconditions.
        assert_eq!(unsafe { libc::mkfifo(name.as_ptr(), 0o600) }, 0);
        let root = folder.path().to_path_buf();
        let (send, receive) = std::sync::mpsc::channel();
        std::thread::spawn(move || {
            let _ = send.send(load(&root));
        });
        assert_eq!(
            receive.recv_timeout(std::time::Duration::from_secs(5)),
            Ok(None)
        );
    }

    #[test]
    fn only_the_exact_token_matches() {
        let token = PluginToken::for_test(&"0123456789abcdef".repeat(4));
        assert!(token.matches(&"0123456789abcdef".repeat(4)));
        for wrong in [
            String::new(),
            "0123456789abcdef".repeat(3),
            "0123456789abcdef".repeat(4) + "0",
            "0123456789ABCDEF".repeat(4),
            format!("{}0", &"0123456789abcdef".repeat(4)[..63]),
        ] {
            assert!(!token.matches(&wrong), "{wrong}");
        }
        assert_eq!(format!("{token:?}"), "PluginToken(..)");
    }

    #[cfg(unix)]
    #[test]
    fn private_request_with_group_or_world_permissions_is_refused() {
        use std::os::unix::fs::PermissionsExt;
        let folder = tempfile::tempdir().unwrap();
        let req_dir = ensure_requests_dir(folder.path()).unwrap();
        let req_id = "0123456789abcdef0123456789abcdef";
        let path = req_dir.join(format!("{req_id}.json"));
        fs::write(&path, r#"{"version":1}"#).unwrap();
        fs::set_permissions(&path, fs::Permissions::from_mode(0o644)).unwrap();
        assert_eq!(consume_private_request(&req_dir, req_id, 1024), None);
        assert!(!path.exists());
    }

    #[test]
    fn private_request_is_consumed_atomically_by_at_most_one_reader() {
        let folder = tempfile::tempdir().unwrap();
        let req_dir = ensure_requests_dir(folder.path()).unwrap();
        let req_id = "fedcba9876543210fedcba9876543210";
        let path = req_dir.join(format!("{req_id}.json"));
        fs::write(&path, r#"{"version":1,"ok":true}"#).unwrap();
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            fs::set_permissions(&path, fs::Permissions::from_mode(0o600)).unwrap();
        }
        let barrier = std::sync::Arc::new(std::sync::Barrier::new(8));
        let threads: Vec<_> = (0..8)
            .map(|_| {
                let req_dir = req_dir.clone();
                let barrier = barrier.clone();
                std::thread::spawn(move || {
                    barrier.wait();
                    consume_private_request(&req_dir, req_id, 1024)
                })
            })
            .collect();
        let results: Vec<_> = threads
            .into_iter()
            .map(|handle| handle.join().unwrap())
            .collect();
        let successes: Vec<_> = results.into_iter().flatten().collect();
        assert_eq!(successes.len(), 1);
        assert_eq!(successes[0], br#"{"version":1,"ok":true}"#);
        assert!(!path.exists());
    }
}
