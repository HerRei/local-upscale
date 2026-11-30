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

    /// Whether `claimed` is this token. Every byte is compared, whatever differs first, so
    /// the time taken says nothing about how much of a guess was right.
    pub fn matches(&self, claimed: &str) -> bool {
        let (expected, claimed) = (self.0.as_bytes(), claimed.as_bytes());
        if expected.len() != claimed.len() {
            return false;
        }
        let difference = expected
            .iter()
            .zip(claimed)
            .fold(0u8, |difference, (a, b)| difference | (a ^ b));
        std::hint::black_box(difference) == 0
    }
}

/// The account's profile folder (`AppPaths::next_root` of an installed LocalSR), where the
/// token is kept and the plugins look for it.
pub fn account_folder() -> Option<PathBuf> {
    directories::BaseDirs::new().map(|dirs| dirs.data_local_dir().join("LocalSR").join("next"))
}

/// The token in `next_root`, or `None` when there is none or it is damaged.
pub fn load(next_root: &Path) -> Option<PluginToken> {
    let path = next_root.join(TOKEN_FILE);
    let metadata = fs::symlink_metadata(&path).ok()?;
    if !metadata.file_type().is_file() || metadata.len() > 1024 {
        return None;
    }
    PluginToken::parse(&fs::read_to_string(&path).ok()?)
}

/// The token in `next_root`, made the first time: random, and readable only by the user
/// on macOS and Linux (on Windows the profile folder is the user's own). A damaged file is
/// replaced. When two starts make one at the same moment, both use the file that was kept.
pub fn ensure(next_root: &Path) -> Option<PluginToken> {
    if let Some(token) = load(next_root) {
        return Some(token);
    }
    let path = next_root.join(TOKEN_FILE);
    match fs::symlink_metadata(&path) {
        // Damaged, or not a plain file: removed (a link itself, never what it points to).
        Ok(_) => fs::remove_file(&path).ok()?,
        Err(error) if error.kind() == ErrorKind::NotFound => {}
        Err(_) => return None,
    }
    let token = random_token()?;
    let mut options = fs::OpenOptions::new();
    options.write(true).create_new(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        options.mode(0o600);
    }
    match options.open(&path) {
        Ok(mut file) => {
            file.write_all(token.0.as_bytes())
                .and_then(|()| file.sync_all())
                .ok()?;
        }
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
