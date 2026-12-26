//! Development-only diagnostics ring buffer and local JSONL sink.
//!
//! Compiled only when the `devdiag` Cargo feature is enabled. Records only small
//! scalar telemetry (ids, counts, sizes, timings) and never user file paths, file
//! names, or media contents.

use std::{
    collections::{BTreeMap, VecDeque},
    fs::{self, File, OpenOptions},
    io::Write,
    path::{Path, PathBuf},
    sync::{Mutex, OnceLock},
    time::{SystemTime, UNIX_EPOCH},
};

use serde::{Deserialize, Serialize};

pub const MARKER: &str = "__LOCALSR_DEVDIAG__";
pub const DEFAULT_CAPACITY: usize = 2048;
const MAX_FIELD_STRING_CHARS: usize = 256;

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(untagged)]
pub enum Scalar {
    Bool(bool),
    Int(i64),
    UInt(u64),
    Float(f64),
    Str(String),
}

fn clip_str(value: &str) -> String {
    if value.chars().count() <= MAX_FIELD_STRING_CHARS {
        value.to_owned()
    } else {
        value.chars().take(MAX_FIELD_STRING_CHARS).collect()
    }
}

impl From<bool> for Scalar {
    fn from(value: bool) -> Self {
        Self::Bool(value)
    }
}

impl From<i32> for Scalar {
    fn from(value: i32) -> Self {
        Self::Int(i64::from(value))
    }
}

impl From<i64> for Scalar {
    fn from(value: i64) -> Self {
        Self::Int(value)
    }
}

impl From<u32> for Scalar {
    fn from(value: u32) -> Self {
        Self::UInt(u64::from(value))
    }
}

impl From<u64> for Scalar {
    fn from(value: u64) -> Self {
        Self::UInt(value)
    }
}

impl From<usize> for Scalar {
    fn from(value: usize) -> Self {
        Self::UInt(value as u64)
    }
}

impl From<f64> for Scalar {
    fn from(value: f64) -> Self {
        if value.is_finite() {
            Self::Float(value)
        } else if value.is_nan() {
            Self::Str("NaN".into())
        } else if value.is_sign_positive() {
            Self::Str("inf".into())
        } else {
            Self::Str("-inf".into())
        }
    }
}

impl From<&str> for Scalar {
    fn from(value: &str) -> Self {
        Self::Str(clip_str(value))
    }
}

impl From<String> for Scalar {
    fn from(value: String) -> Self {
        Self::Str(clip_str(&value))
    }
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct DevDiagEvent {
    pub t_ms: u64,
    pub layer: &'static str,
    pub kind: String,
    pub id: String,
    pub fields: BTreeMap<String, Scalar>,
}

#[derive(Clone, Debug, PartialEq, Serialize)]
pub struct DevDiagReport {
    pub marker: &'static str,
    pub layer: &'static str,
    pub capacity: usize,
    pub recorded: u64,
    pub dropped: u64,
    pub events: Vec<DevDiagEvent>,
}

struct RingInner {
    events: VecDeque<DevDiagEvent>,
    recorded: u64,
    dropped: u64,
    sink: Option<File>,
}

pub struct RingBuffer {
    capacity: usize,
    inner: Mutex<RingInner>,
}

impl RingBuffer {
    pub fn new(capacity: usize) -> Self {
        let capacity = capacity.max(1);
        Self {
            capacity,
            inner: Mutex::new(RingInner {
                events: VecDeque::with_capacity(capacity.min(256)),
                recorded: 0,
                dropped: 0,
                sink: None,
            }),
        }
    }

    pub fn set_sink_dir(&self, dir: &Path) -> std::io::Result<PathBuf> {
        fs::create_dir_all(dir)?;
        let path = dir.join(format!("host-{}.jsonl", std::process::id()));
        let mut file = OpenOptions::new().create(true).append(true).open(&path)?;
        let mut inner = self
            .inner
            .lock()
            .unwrap_or_else(|poisoned| poisoned.into_inner());
        for event in &inner.events {
            if let Ok(line) = serde_json::to_string(event) {
                let _ = writeln!(file, "{line}");
            }
        }
        inner.sink = Some(file);
        Ok(path)
    }

    pub fn record(
        &self,
        kind: impl Into<String>,
        id: impl Into<String>,
        fields: BTreeMap<String, Scalar>,
    ) {
        let event = DevDiagEvent {
            t_ms: now_ms(),
            layer: "host",
            kind: kind.into(),
            id: id.into(),
            fields,
        };
        let mut inner = self
            .inner
            .lock()
            .unwrap_or_else(|poisoned| poisoned.into_inner());
        if inner.events.len() == self.capacity {
            inner.events.pop_front();
            inner.dropped += 1;
        }
        inner.recorded += 1;
        if let Some(sink) = inner.sink.as_mut() {
            if let Ok(line) = serde_json::to_string(&event) {
                let _ = writeln!(sink, "{line}");
            }
        }
        inner.events.push_back(event);
    }

    pub fn snapshot(&self) -> DevDiagReport {
        let inner = self
            .inner
            .lock()
            .unwrap_or_else(|poisoned| poisoned.into_inner());
        DevDiagReport {
            marker: MARKER,
            layer: "host",
            capacity: self.capacity,
            recorded: inner.recorded,
            dropped: inner.dropped,
            events: inner.events.iter().cloned().collect(),
        }
    }
}

fn now_ms() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| u64::try_from(d.as_millis()).unwrap_or(u64::MAX))
        .unwrap_or(0)
}

static GLOBAL: OnceLock<RingBuffer> = OnceLock::new();

fn global() -> &'static RingBuffer {
    GLOBAL.get_or_init(|| RingBuffer::new(DEFAULT_CAPACITY))
}

pub fn init_sink(dir: &Path) -> std::io::Result<PathBuf> {
    global().set_sink_dir(dir)
}

pub fn record(kind: impl Into<String>, id: impl Into<String>, fields: BTreeMap<String, Scalar>) {
    global().record(kind, id, fields);
}

pub fn snapshot() -> DevDiagReport {
    global().snapshot()
}

#[tauri::command]
pub fn devdiag_report() -> DevDiagReport {
    snapshot()
}

#[macro_export]
#[doc(hidden)]
macro_rules! devdiag_record {
    ($kind:expr, $id:expr $(,)?) => {
        $crate::devdiag::record($kind, $id, ::std::collections::BTreeMap::new())
    };
    ($kind:expr, $id:expr, $($key:expr => $val:expr),+ $(,)?) => {{
        let mut fields = ::std::collections::BTreeMap::new();
        $(
            fields.insert(
                ::std::string::String::from($key),
                $crate::devdiag::Scalar::from($val),
            );
        )+
        $crate::devdiag::record($kind, $id, fields);
    }};
}

pub(crate) use devdiag_record as record;

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn ring_buffer_is_bounded_and_preserves_order() {
        let buffer = RingBuffer::new(4);
        for index in 0..7 {
            let mut fields = BTreeMap::new();
            fields.insert("seq".into(), Scalar::from(index));
            buffer.record("tick", format!("id-{index}"), fields);
        }

        let snap = buffer.snapshot();
        assert_eq!(snap.marker, MARKER);
        assert_eq!(snap.layer, "host");
        assert_eq!(snap.capacity, 4);
        assert_eq!(snap.recorded, 7);
        assert_eq!(snap.dropped, 3);
        let ids: Vec<&str> = snap.events.iter().map(|e| e.id.as_str()).collect();
        assert_eq!(ids, vec!["id-3", "id-4", "id-5", "id-6"]);
        let seqs: Vec<&Scalar> = snap.events.iter().map(|e| &e.fields["seq"]).collect();
        assert_eq!(
            seqs,
            vec![
                &Scalar::Int(3),
                &Scalar::Int(4),
                &Scalar::Int(5),
                &Scalar::Int(6),
            ]
        );

        // Snapshot is non-destructive.
        assert_eq!(buffer.snapshot().events.len(), 4);
    }

    #[test]
    fn jsonl_sink_writes_valid_events_including_buffered_startup_events() {
        let temp = tempfile::tempdir().unwrap();
        let buffer = RingBuffer::new(8);
        let mut pre_fields = BTreeMap::new();
        pre_fields.insert("ok".into(), Scalar::from(true));
        buffer.record("startup", "pre", pre_fields);

        let sink_path = buffer.set_sink_dir(temp.path()).unwrap();
        assert!(sink_path.starts_with(temp.path()));

        let mut post_fields = BTreeMap::new();
        post_fields.insert("count".into(), Scalar::from(42_u64));
        post_fields.insert("ratio".into(), Scalar::from(1.5_f64));
        buffer.record("job", "j-1", post_fields);

        let contents = fs::read_to_string(&sink_path).unwrap();
        let lines: Vec<serde_json::Value> = contents
            .lines()
            .map(|line| serde_json::from_str(line).unwrap())
            .collect();
        assert_eq!(lines.len(), 2);
        assert_eq!(lines[0]["layer"], "host");
        assert_eq!(lines[0]["kind"], "startup");
        assert_eq!(lines[0]["id"], "pre");
        assert_eq!(lines[0]["fields"]["ok"], true);
        assert_eq!(lines[1]["kind"], "job");
        assert_eq!(lines[1]["id"], "j-1");
        assert_eq!(lines[1]["fields"]["count"], 42);
        assert_eq!(lines[1]["fields"]["ratio"], 1.5);
    }

    #[test]
    fn ring_buffer_handles_concurrent_recorders() {
        let buffer = std::sync::Arc::new(RingBuffer::new(16));
        std::thread::scope(|scope| {
            for worker in 0..4 {
                let buf = std::sync::Arc::clone(&buffer);
                scope.spawn(move || {
                    for step in 0..25 {
                        let mut fields = BTreeMap::new();
                        fields.insert("worker".into(), Scalar::from(worker));
                        fields.insert("step".into(), Scalar::from(step));
                        buf.record("concurrent", format!("{worker}-{step}"), fields);
                    }
                });
            }
        });
        let snap = buffer.snapshot();
        assert_eq!(snap.recorded, 100);
        assert_eq!(snap.dropped, 84);
        assert_eq!(snap.events.len(), 16);
    }
}
