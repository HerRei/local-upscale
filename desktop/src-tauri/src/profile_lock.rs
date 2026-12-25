//! One LocalSR per profile. The single-instance plugin folds a second start into the
//! running one, but on macOS it is skipped when another account owns its `/tmp` socket.
//! A second host on the same profile would then mark the first one's running jobs
//! interrupted and sweep their scratch at start. So every start takes an advisory lock on
//! a file in the profile folder before it opens the queue, and holds it until it exits.
//! The lock belongs to the open file, so a crash or kill releases it, and the engine and
//! other children never hold it (Rust opens files close-on-exec).

use std::{
    fs, io,
    path::Path,
    sync::OnceLock,
    time::{Duration, Instant},
};

use fs2::FileExt;

pub(crate) const LOCK_FILE: &str = "profile.lock";

/// How long a start waits for the lock: an instance that is quitting (or restarting for an
/// update) waits up to 10 s for its engine before it exits.
pub(crate) const START_WAIT: Duration = Duration::from_secs(15);
const POLL: Duration = Duration::from_millis(100);

static HELD: OnceLock<fs::File> = OnceLock::new();

#[derive(Debug)]
pub(crate) enum ProfileLock {
    /// This process holds the profile.
    Held(fs::File),
    /// Another running LocalSR holds it.
    Busy,
}

/// Take the profile lock once, without waiting.
pub(crate) fn try_lock(folder: &Path) -> io::Result<ProfileLock> {
    fs::create_dir_all(folder)?;
    let file = fs::OpenOptions::new()
        .read(true)
        .write(true)
        .create(true)
        .truncate(false)
        .open(folder.join(LOCK_FILE))?;
    match file.try_lock_exclusive() {
        Ok(()) => Ok(ProfileLock::Held(file)),
        Err(error)
            if error.kind() == io::ErrorKind::WouldBlock
                || error.raw_os_error() == fs2::lock_contended_error().raw_os_error() =>
        {
            Ok(ProfileLock::Busy)
        }
        Err(error) => Err(error),
    }
}

/// Take the lock, trying again until `wait` has passed while another instance holds it.
pub(crate) fn lock_within(folder: &Path, wait: Duration) -> io::Result<ProfileLock> {
    let deadline = Instant::now() + wait;
    loop {
        match try_lock(folder)? {
            ProfileLock::Busy if Instant::now() < deadline => std::thread::sleep(POLL),
            outcome => return Ok(outcome),
        }
    }
}

/// At start, before the queue is opened: true when this process may use the profile. The
/// lock is then kept for the life of the process. A file system without advisory locks
/// keeps today's behaviour (the start goes on, with a log line).
pub(crate) fn hold_at_start(folder: &Path) -> bool {
    match lock_within(folder, START_WAIT) {
        Ok(ProfileLock::Held(file)) => {
            let _ = HELD.set(file);
            true
        }
        Ok(ProfileLock::Busy) => false,
        Err(error) => {
            eprintln!(
                "LocalSR could not lock its profile in {}: {error}; starting without the lock",
                folder.display()
            );
            true
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_second_start_finds_the_profile_busy_until_the_first_one_ends() {
        let folder = tempfile::tempdir().unwrap();
        let first = try_lock(folder.path()).unwrap();
        assert!(matches!(first, ProfileLock::Held(_)));
        assert!(matches!(
            try_lock(folder.path()).unwrap(),
            ProfileLock::Busy
        ));
        assert!(matches!(
            lock_within(folder.path(), Duration::from_millis(250)).unwrap(),
            ProfileLock::Busy
        ));
        drop(first);
        assert!(matches!(
            try_lock(folder.path()).unwrap(),
            ProfileLock::Held(_)
        ));
    }

    #[test]
    fn a_start_waits_for_an_instance_that_is_quitting() {
        let folder = tempfile::tempdir().unwrap();
        let ProfileLock::Held(first) = try_lock(folder.path()).unwrap() else {
            panic!("the first lock must be held");
        };
        let quitting = std::thread::spawn(move || {
            std::thread::sleep(Duration::from_millis(300));
            drop(first);
        });
        let started = Instant::now();
        let second = lock_within(folder.path(), Duration::from_secs(10)).unwrap();
        quitting.join().unwrap();
        assert!(matches!(second, ProfileLock::Held(_)));
        assert!(started.elapsed() >= Duration::from_millis(250));
    }

    #[test]
    fn the_lock_file_is_made_in_a_missing_profile_folder() {
        let root = tempfile::tempdir().unwrap();
        let folder = root.path().join("next");
        assert!(matches!(try_lock(&folder).unwrap(), ProfileLock::Held(_)));
        assert!(folder.join(LOCK_FILE).is_file());
    }
}
