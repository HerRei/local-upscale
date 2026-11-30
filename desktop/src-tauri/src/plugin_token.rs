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
}

/// The account's profile folder (`AppPaths::next_root` of an installed LocalSR), where the
/// token is kept and the plugins look for it.
pub fn account_folder() -> Option<PathBuf> {
    directories::BaseDirs::new().map(|dirs| dirs.data_local_dir().join("LocalSR").join("next"))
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

/// The token in `next_root`, or `None` when there is none, it is damaged, it is a link, or
/// (macOS, Linux) someone else owns it or may read it. Checked on the open file.
pub fn load(next_root: &Path) -> Option<PluginToken> {
    use std::io::Read;
    let file = open_no_follow(
        fs::OpenOptions::new().read(true),
        &next_root.join(TOKEN_FILE),
    )
    .ok()?;
    let metadata = file.metadata().ok()?;
    if !metadata.is_file() || metadata.len() > 1024 || !private_to_user(&metadata) {
        return None;
    }
    let mut text = String::new();
    file.take(1024).read_to_string(&mut text).ok()?;
    PluginToken::parse(&text)
}

/// The token in `next_root`, made the first time: random, and readable only by the user
/// on macOS and Linux (on Windows the profile folder is the user's own). A damaged, linked or
/// readable-by-others file is replaced. The new token is written to a file of its own and then
/// linked to the token's name, which fails when another start published one meanwhile: that
/// one is kept, and both starts use it.
pub fn ensure(next_root: &Path) -> Option<PluginToken> {
    if let Some(token) = load(next_root) {
        return Some(token);
    }
    let path = next_root.join(TOKEN_FILE);
    match fs::symlink_metadata(&path) {
        // Unusable: removed (a link itself, never what it points to).
        Ok(_) => fs::remove_file(&path).ok()?,
        Err(error) if error.kind() == ErrorKind::NotFound => {}
        Err(_) => return None,
    }
    let token = random_token()?;
    let temporary = next_root.join(format!(
        ".{TOKEN_FILE}.{}.tmp",
        uuid::Uuid::new_v4().simple()
    ));
    let mut options = fs::OpenOptions::new();
    options.write(true).create_new(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        options.mode(0o600);
    }
    let written = open_no_follow(&mut options, &temporary).and_then(|mut file| {
        file.write_all(token.0.as_bytes())?;
        file.sync_all()
    });
    let published = written.and_then(|()| fs::hard_link(&temporary, &path));
    let _ = fs::remove_file(&temporary);
    match published {
        Ok(()) => {}
        Err(error) if error.kind() == ErrorKind::AlreadyExists => {}
        Err(_) => return None,
    }
    load(next_root)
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
        assert_eq!(ensure(folder.path()), Some(made.clone()));
        assert_eq!(load(folder.path()), Some(made.clone()));
        assert_ne!(
            ensure(tempfile::tempdir().unwrap().path()),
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
        assert!(ensure(folder.path()).is_some());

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
        assert_eq!(ensure(folder.path()), Some(first));
        let names: Vec<_> = fs::read_dir(folder.path())
            .unwrap()
            .map(|entry| entry.unwrap().file_name())
            .collect();
        assert_eq!(names, [TOKEN_FILE]);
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
}
