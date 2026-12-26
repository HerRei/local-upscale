//! The host's awake time for the window's queue timing.
//!
//! The window times a queue run between finished jobs, and a sleep must not count as time the
//! jobs took. Its own clock cannot tell a sleep from a hidden window: Windows and Linux WebViews
//! may stop the page's timers while it is hidden, so it would drop awake time too. The host
//! reads a clock that stops while the computer sleeps and sends the reading in every snapshot
//! (`RuntimeStatus::awake_seconds`). These are the clocks the engine's sleep check uses
//! (`core/sleep_recovery.py`):
//!
//! - macOS: `CLOCK_UPTIME_RAW`, which "does not increment while the system is asleep"
//!   (`clock_gettime(3)`);
//! - Linux: `CLOCK_MONOTONIC`, which does not count the time the system is suspended
//!   (`clock_gettime(2)`; `CLOCK_BOOTTIME` is the one that does);
//! - Windows: `QueryUnbiasedInterruptTime`, which leaves out time in sleep or hibernation.

/// Seconds since an arbitrary start, without the time the computer slept; None where the
/// clock cannot be read.
pub fn awake_seconds() -> Option<f64> {
    os::awake_seconds()
}

#[cfg(target_os = "macos")]
mod os {
    pub fn awake_seconds() -> Option<f64> {
        let mut time = libc::timespec {
            tv_sec: 0,
            tv_nsec: 0,
        };
        // SAFETY: plain syscall that writes only into the local timespec.
        let status = unsafe { libc::clock_gettime(libc::CLOCK_UPTIME_RAW, &mut time) };
        (status == 0).then_some(time.tv_sec as f64 + time.tv_nsec as f64 / 1e9)
    }
}

#[cfg(target_os = "linux")]
mod os {
    pub fn awake_seconds() -> Option<f64> {
        let mut time = libc::timespec {
            tv_sec: 0,
            tv_nsec: 0,
        };
        // SAFETY: plain syscall that writes only into the local timespec.
        let status = unsafe { libc::clock_gettime(libc::CLOCK_MONOTONIC, &mut time) };
        (status == 0).then_some(time.tv_sec as f64 + time.tv_nsec as f64 / 1e9)
    }
}

#[cfg(target_os = "windows")]
mod os {
    #[link(name = "kernel32")]
    extern "system" {
        fn QueryUnbiasedInterruptTime(unbiased_time: *mut u64) -> i32;
    }

    pub fn awake_seconds() -> Option<f64> {
        let mut ticks = 0u64;
        // SAFETY: writes one u64 into the local variable; returns zero on failure.
        let ok = unsafe { QueryUnbiasedInterruptTime(&mut ticks) };
        // 100-nanosecond units.
        (ok != 0).then_some(ticks as f64 / 1e7)
    }
}

#[cfg(not(any(target_os = "macos", target_os = "linux", target_os = "windows")))]
mod os {
    pub fn awake_seconds() -> Option<f64> {
        None
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_awake_clock_runs_forward_with_the_wall_clock_while_awake() {
        let start = awake_seconds().expect("this computer's awake clock");
        let wall = std::time::Instant::now();
        std::thread::sleep(std::time::Duration::from_millis(200));
        let gone = awake_seconds().unwrap() - start;
        let wall_gone = wall.elapsed().as_secs_f64();
        assert!(start > 0.0);
        assert!(
            (gone - wall_gone).abs() < 0.05,
            "awake {gone:.3} s against {wall_gone:.3} s"
        );
    }
}
