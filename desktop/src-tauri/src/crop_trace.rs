//! What happened to the preview's full-resolution crops, for a problem report.
//!
//! A zoomed preview that stays soft leaves no other trace: on Windows the app has no
//! console, and a crop the host drops or cannot store was silent (#230). The trace counts
//! every step of a crop and keeps the last few unusual events, plus the end of the
//! engine's error output, in memory only. It holds no paths or file names.

use std::collections::{BTreeMap, VecDeque};
use std::sync::Mutex;
use std::time::Instant;

use serde_json::{json, Value};

/// Unusual events kept; the report travels in a URL, so it stays short.
const RECENT_EVENTS: usize = 10;
const EVENT_CHARS: usize = 160;
const ENGINE_LINES: usize = 6;
const ENGINE_LINE_CHARS: usize = 200;

pub struct CropTrace {
    started: Instant,
    inner: Mutex<Inner>,
}

#[derive(Default)]
struct Inner {
    counts: BTreeMap<&'static str, u64>,
    recent: VecDeque<String>,
    engine_errors: VecDeque<String>,
}

impl Default for CropTrace {
    fn default() -> Self {
        Self {
            started: Instant::now(),
            inner: Mutex::new(Inner::default()),
        }
    }
}

fn clipped(text: &str, chars: usize) -> String {
    let flat = text.split_whitespace().collect::<Vec<_>>().join(" ");
    if flat.chars().count() <= chars {
        flat
    } else {
        let mut cut: String = flat.chars().take(chars.saturating_sub(1)).collect();
        cut.push('…');
        cut
    }
}

impl CropTrace {
    /// A routine step: counted only.
    pub fn count(&self, what: &'static str) {
        self.count_by(what, 1);
    }

    pub fn count_by(&self, what: &'static str, by: u64) {
        if by == 0 {
            return;
        }
        if let Ok(mut inner) = self.inner.lock() {
            *inner.counts.entry(what).or_insert(0) += by;
        }
    }

    /// An unusual step: counted, and kept with its detail and the time since start.
    pub fn note(&self, what: &'static str, detail: &str) {
        let seconds = self.started.elapsed().as_secs_f64();
        let line = if detail.trim().is_empty() {
            format!("{seconds:.1}s {what}")
        } else {
            format!("{seconds:.1}s {what}: {}", clipped(detail, EVENT_CHARS))
        };
        if let Ok(mut inner) = self.inner.lock() {
            *inner.counts.entry(what).or_insert(0) += 1;
            inner.recent.push_back(line);
            while inner.recent.len() > RECENT_EVENTS {
                inner.recent.pop_front();
            }
        }
    }

    /// A line of the engine's error output. Only the last few are kept: a crop thread that
    /// stopped leaves its error there.
    pub fn engine_error_line(&self, line: &str) {
        if line.trim().is_empty() {
            return;
        }
        if let Ok(mut inner) = self.inner.lock() {
            inner
                .engine_errors
                .push_back(clipped(line, ENGINE_LINE_CHARS));
            while inner.engine_errors.len() > ENGINE_LINES {
                inner.engine_errors.pop_front();
            }
        }
    }

    pub fn summary(&self) -> Value {
        let Ok(inner) = self.inner.lock() else {
            return Value::Null;
        };
        json!({
            "counts": inner.counts,
            "recent": inner.recent,
            "engine_errors": inner.engine_errors,
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn counts_every_step_and_keeps_only_the_last_unusual_ones() {
        let trace = CropTrace::default();
        trace.count("requested");
        trace.count_by("requested", 2);
        trace.count_by("applied", 0);
        for n in 0..(RECENT_EVENTS + 3) {
            trace.note("store_failed", &format!("error {n}"));
        }
        let summary = trace.summary();
        assert_eq!(summary["counts"]["requested"], 3);
        assert!(summary["counts"].get("applied").is_none());
        assert_eq!(
            summary["counts"]["store_failed"],
            (RECENT_EVENTS + 3) as u64
        );
        let recent = summary["recent"].as_array().unwrap();
        assert_eq!(recent.len(), RECENT_EVENTS);
        assert!(recent[0]
            .as_str()
            .unwrap()
            .ends_with("store_failed: error 3"));
    }

    #[test]
    fn keeps_lines_short_and_on_one_line() {
        let trace = CropTrace::default();
        trace.note(
            "engine_failed",
            &format!("first\nsecond {}", "x".repeat(400)),
        );
        let summary = trace.summary();
        let line = summary["recent"][0].as_str().unwrap();
        assert!(!line.contains('\n'));
        assert!(line.contains("engine_failed: first second x"));
        assert!(line.chars().count() < EVENT_CHARS + 30);
        assert!(line.ends_with('…'));
    }

    #[test]
    fn keeps_the_end_of_the_engine_error_output() {
        let trace = CropTrace::default();
        trace.engine_error_line("   ");
        for n in 0..(ENGINE_LINES + 2) {
            trace.engine_error_line(&format!("line {n}"));
        }
        let lines = trace.summary()["engine_errors"].clone();
        assert_eq!(lines.as_array().unwrap().len(), ENGINE_LINES);
        assert_eq!(lines[0], "line 2");
        assert_eq!(
            lines[ENGINE_LINES - 1],
            format!("line {}", ENGINE_LINES + 1)
        );
    }
}
