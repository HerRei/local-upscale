mod speeds;

use std::{
    collections::{HashMap, HashSet},
    path::{Path, PathBuf},
    time::{SystemTime, UNIX_EPOCH},
};

use rusqlite::{params, Connection, OptionalExtension};

use crate::{
    error::{AppError, AppResult},
    output_names::ReservedOutputs,
    results::{summary_from_row, MediaResults},
    types::{JobRecord, MediaItem},
};

/// The paint columns are read from `step_paint` (one row per photo and step), under the names the
/// media item has always had.
const MEDIA_COLUMNS: &str = "id, path, name, kind, width, height, frame_count, fps, duration_seconds, preview_data_url, probe_status, error, selected, hdr_format, audio_warning, has_audio, field_order, \
    COALESCE((SELECT marks FROM step_paint WHERE media_id = media.id AND step = 'repair'), 0), \
    COALESCE((SELECT rev FROM step_paint WHERE media_id = media.id AND step = 'repair'), 0), \
    COALESCE((SELECT marks FROM step_paint WHERE media_id = media.id AND step = 'remove'), 0), \
    COALESCE((SELECT rev FROM step_paint WHERE media_id = media.id AND step = 'remove'), 0), \
    image_sequence, sequence_fps, repair_found, beside_folder, \
    source_format, bits, raw_cfa, fits_json, \
    COALESCE((SELECT largest_share FROM step_paint WHERE media_id = media.id AND step = 'remove'), 0.0), thumbnail_data_url, probe_error_code";

/// A job that is not a video section: only a section sends a frame range
/// (`results::is_section_request`). For queries that pick a photo's newest result.
const NOT_A_SECTION: &str = "NOT (json_valid(request_json) AND COALESCE(\
    json_type(request_json, '$.data.start_frame') IN ('integer', 'real') \
    OR json_type(request_json, '$.data.end_frame') IN ('integer', 'real'), 0))";

/// The paint of one photo for one step (`Database::step_paint`).
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct StepPaint {
    /// The strokes as JSON; empty when the photo has none.
    pub strokes: String,
    /// How many of the strokes paint.
    pub marks: u32,
    /// Counts each change of the paint, so a mask file can be named for its state.
    pub rev: u32,
}

/// Completed video output path and frame trim metadata queried atomically (`Database::media_video_result`).
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct VideoResultSelection {
    pub output_path: String,
    pub start_frame: Option<u64>,
    pub end_frame: Option<u64>,
    pub kept_frames: Option<u64>,
}

/// A job that `admit_jobs` inserts. `ui_json` is host-only metadata.
#[derive(Clone, Debug)]
pub struct NewJob {
    pub chained_from: Option<String>,
    pub id: String,
    pub media_id: String,
    pub request_json: String,
    pub ui_json: String,
}

/// A completed job as the model library reads it: the request, its source's size and
/// frame count, and the seconds it took.
#[derive(Clone, Debug)]
pub struct FinishedRun {
    pub request_json: String,
    pub width: u32,
    pub height: u32,
    pub frame_count: u64,
    pub hdr: String,
    pub elapsed_seconds: f64,
}

#[derive(Clone, Debug)]
pub struct PendingJob {
    pub chained_from: Option<String>,
    pub id: String,
    pub request_json: String,
}

#[derive(Clone, Debug)]
pub struct RetryJobSource {
    pub chained_from: Option<String>,
    pub media_id: String,
    pub status: String,
    pub request_json: String,
    pub ui_json: String,
}

pub(crate) const EDIT_FAILED: &str = "Not started: the edit failed.";

/// A scratch folder an earlier run made for a job and recorded with it, and the
/// output that job was asked to write.
#[derive(Clone, Debug)]
pub struct ScratchRecord {
    pub id: String,
    pub output: PathBuf,
    pub scratch: PathBuf,
    pub scratch_identity: Option<crate::verified_dir::FileIdentity>,
}

/// How one job stands, for a launch's report (`Database::jobs_by_id`).
#[derive(Clone, Debug, PartialEq)]
pub struct RunJob {
    pub status: String,
    pub progress: f64,
    pub output_path: String,
    pub output_sha256: String,
    pub error: String,
    /// The job was stopped and kept its finished part (`partial_json`).
    pub partial: bool,
}

pub struct Database {
    connection: Connection,
    /// The scratch folders of the jobs that were unfinished when the host last stopped.
    interrupted_scratch: Vec<ScratchRecord>,
    /// The queue run in progress or just ended (`queue_summary`).
    queue_run: std::sync::Mutex<crate::queue_timing::QueueRun>,
    /// Whether `synchronous` is NORMAL (a WAL database): then `durable` raises it to FULL.
    relaxed: bool,
    /// How many `durable` calls are open (they nest); FULL goes back to NORMAL at the last.
    durable_depth: std::cell::Cell<usize>,
    /// Tests count which writes ask for a full sync.
    #[cfg(test)]
    durable_calls: std::cell::Cell<usize>,
}

/// The final states of a job.
const ENDED_STATES: [&str; 4] = ["completed", "failed", "cancelled", "interrupted"];

/// How many set-aside copies of damaged queue files are kept; older ones are removed.
const KEPT_DAMAGED_FILES: usize = 3;

/// What a whole result can store in `partial_json`: the video's written length, the actual
/// hardware used after automatic fallback and the fill an automatic Remove objects step used.
const WHOLE_RESULT_KEYS: [&str; 3] = ["output_duration_seconds", "actual_devices", "remove_method"];

/// Whether a job's `partial_json` records a kept part, not only `WHOLE_RESULT_KEYS`.
fn kept_part(raw: &str) -> bool {
    if raw.is_empty() {
        return false;
    }
    match serde_json::from_str::<serde_json::Value>(raw) {
        Ok(serde_json::Value::Object(fields)) => fields
            .keys()
            .any(|key| !WHOLE_RESULT_KEYS.contains(&key.as_str())),
        _ => true,
    }
}

fn backfill_pre_identity_scratch(connection: &Connection) -> AppResult<()> {
    let mut statement = connection.prepare(
        "SELECT id, request_json, scratch_path FROM jobs WHERE scratch_path != ''
         AND status IN ('queued', 'starting', 'running', 'cancelling', 'interrupted')",
    )?;
    let candidates: Vec<(String, String, String)> = statement
        .query_map([], |row| Ok((row.get(0)?, row.get(1)?, row.get(2)?)))?
        .filter_map(Result::ok)
        .collect();
    drop(statement);
    for (id, request_raw, scratch_raw) in candidates {
        let Some(output) = serde_json::from_str::<serde_json::Value>(&request_raw)
            .ok()
            .and_then(|req| request_output(&req).map(PathBuf::from))
        else {
            continue;
        };
        let scratch = PathBuf::from(&scratch_raw);
        if !crate::cancellation::provably_ours_paths(&output, &scratch) {
            continue;
        }
        if let Some(identity_json) = crate::verified_dir::VerifiedDirHandle::open_existing(&scratch)
            .ok()
            .and_then(|handle| serde_json::to_string(&handle.identity()).ok())
        {
            connection.execute(
                "UPDATE jobs SET scratch_identity_json=?2 WHERE id=?1",
                params![id, identity_json],
            )?;
        }
    }
    Ok(())
}

impl Database {
    /// Open the queue. A file SQLite cannot use (not a database, corrupt, a table
    /// that does not fit) is moved aside next to itself and a new queue is made, so
    /// a damaged history never keeps the app from starting. The path of the moved
    /// file comes back with it. Any other failure (a locked file, a read-only
    /// folder) is returned as it is and nothing is moved.
    pub fn open_or_set_aside(path: &Path) -> AppResult<(Self, Option<PathBuf>)> {
        let opened = Self::open(path).and_then(|database| {
            database.check_integrity()?;
            Ok(database)
        });
        match opened {
            Ok(database) => Ok((database, None)),
            Err(error) if is_damage(&error) => {
                let aside = set_aside(path)?;
                Ok((Self::open(path)?, Some(aside)))
            }
            Err(error) => Err(error),
        }
    }

    fn check_integrity(&self) -> AppResult<()> {
        let verdict: String = self
            .connection
            .query_row("PRAGMA quick_check", [], |row| row.get(0))?;
        if verdict == "ok" {
            Ok(())
        } else {
            Err(AppError::Database(rusqlite::Error::SqliteFailure(
                rusqlite::ffi::Error::new(rusqlite::ffi::SQLITE_CORRUPT),
                Some(verdict),
            )))
        }
    }

    pub fn open(path: &Path) -> AppResult<Self> {
        if let Some(parent) = path.parent() {
            std::fs::create_dir_all(parent)?;
        }
        let mut connection = Connection::open(path)?;
        // Relax synchronous before journal_mode=WAL so schema setup on a WAL database
        // does not fsync every statement; rollback-journal filesystems restore FULL right away.
        connection.pragma_update(None, "synchronous", "NORMAL")?;
        let journal: String =
            connection.query_row("PRAGMA journal_mode=WAL", [], |row| row.get(0))?;
        let in_wal = journal.eq_ignore_ascii_case("wal");
        if !in_wal {
            connection.pragma_update(None, "synchronous", "FULL")?;
        }
        connection.pragma_update(None, "foreign_keys", "ON")?;
        {
            let tx = connection.transaction()?;
            tx.execute_batch(
                "
                CREATE TABLE IF NOT EXISTS media (
                    id TEXT PRIMARY KEY,
                    path TEXT NOT NULL UNIQUE,
                    name TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    width INTEGER NOT NULL DEFAULT 0,
                    height INTEGER NOT NULL DEFAULT 0,
                    frame_count INTEGER NOT NULL DEFAULT 0,
                    fps REAL NOT NULL DEFAULT 0,
                    duration_seconds REAL NOT NULL DEFAULT 0,
                    preview_data_url TEXT NOT NULL DEFAULT '',
                    probe_status TEXT NOT NULL DEFAULT 'pending',
                    error TEXT NOT NULL DEFAULT '',
                    selected INTEGER NOT NULL DEFAULT 0,
                    created_at INTEGER NOT NULL,
                    hdr_format TEXT NOT NULL DEFAULT '',
                    audio_warning TEXT NOT NULL DEFAULT '',
                    field_order TEXT NOT NULL DEFAULT '',
                    image_sequence INTEGER NOT NULL DEFAULT 0,
                    sequence_fps REAL,
                    beside_folder TEXT,
                    repair_found INTEGER NOT NULL DEFAULT 0,
                    thumbnail_data_url TEXT NOT NULL DEFAULT '',
                    source_format TEXT,
                    bits INTEGER,
                    raw_cfa TEXT,
                    fits_json TEXT,
                    probe_error_code TEXT,
                    has_audio INTEGER NOT NULL DEFAULT 1
                );
                CREATE INDEX IF NOT EXISTS media_created_idx ON media(created_at);
                CREATE TABLE IF NOT EXISTS jobs (
                    id TEXT PRIMARY KEY,
                    media_id TEXT NOT NULL REFERENCES media(id) ON DELETE CASCADE,
                    status TEXT NOT NULL,
                    request_json TEXT NOT NULL,
                    progress REAL NOT NULL DEFAULT 0,
                    output_path TEXT NOT NULL DEFAULT '',
                    error TEXT NOT NULL DEFAULT '',
                    created_at INTEGER NOT NULL,
                    updated_at INTEGER NOT NULL,
                    elapsed_seconds REAL NOT NULL DEFAULT 0,
                    ui_json TEXT NOT NULL DEFAULT '',
                    queue_position INTEGER NOT NULL DEFAULT 0,
                    chained_from TEXT,
                    hidden INTEGER NOT NULL DEFAULT 0,
                    scratch_path TEXT NOT NULL DEFAULT '',
                    scratch_identity_json TEXT NOT NULL DEFAULT '',
                    output_sha256 TEXT NOT NULL DEFAULT '',
                    partial_json TEXT NOT NULL DEFAULT ''
                );
                CREATE INDEX IF NOT EXISTS jobs_queue_idx ON jobs(status, created_at);
                CREATE TABLE IF NOT EXISTS patch_timings (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    model_id TEXT NOT NULL,
                    device TEXT NOT NULL,
                    elapsed_seconds REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS patch_timings_idx ON patch_timings(model_id, device, id);
                CREATE TABLE IF NOT EXISTS step_paint (
                    media_id TEXT NOT NULL REFERENCES media(id) ON DELETE CASCADE,
                    step TEXT NOT NULL,
                    strokes TEXT NOT NULL DEFAULT '',
                    marks INTEGER NOT NULL DEFAULT 0,
                    rev INTEGER NOT NULL DEFAULT 0,
                    largest_share REAL NOT NULL DEFAULT 0.0,
                    PRIMARY KEY (media_id, step)
                );
                CREATE TABLE IF NOT EXISTS media_settings (
                    media_id TEXT PRIMARY KEY REFERENCES media(id) ON DELETE CASCADE,
                    settings TEXT NOT NULL
                );
                ",
            )?;
            let media_columns = table_columns(&tx, "media")?;
            // Existing queues predate HDR metadata; preserve every media/job row.
            for (column, definition) in [
                ("hdr_format", "TEXT NOT NULL DEFAULT ''"),
                ("audio_warning", "TEXT NOT NULL DEFAULT ''"),
                ("field_order", "TEXT NOT NULL DEFAULT ''"),
                ("image_sequence", "INTEGER NOT NULL DEFAULT 0"),
                ("sequence_fps", "REAL"),
                ("beside_folder", "TEXT"),
                // How many marks the engine found on its own (found_marks.rs); the person's strokes
                // are kept apart, in `step_paint`.
                ("repair_found", "INTEGER NOT NULL DEFAULT 0"),
                // Compact <= 96 px JPEG thumbnail for media list rows (lane TH).
                ("thumbnail_data_url", "TEXT NOT NULL DEFAULT ''"),
                // Probed photo format facts (C4).
                ("source_format", "TEXT"),
                ("bits", "INTEGER"),
                ("raw_cfa", "TEXT"),
                ("fits_json", "TEXT"),
                // Coded probe failure (C20: 'no_video', 'video_as_image', ...).
                ("probe_error_code", "TEXT"),
                ("has_audio", "INTEGER NOT NULL DEFAULT 1"),
            ] {
                if !media_columns.contains(column) {
                    tx.execute(
                        &format!("ALTER TABLE media ADD COLUMN {column} {definition}"),
                        [],
                    )?;
                }
            }
            if !has_column(&tx, "step_paint", "largest_share")? {
                tx.execute(
                    "ALTER TABLE step_paint ADD COLUMN largest_share REAL NOT NULL DEFAULT 0.0",
                    [],
                )?;
            }
            // The copy is a convenience for builds that kept paint in the old columns. If it fails
            // (it rolls back), the queue stays where it is and is used without that paint: a failing
            // statement must never be taken for a damaged file (`is_damage`).
            if let Err(error) = copy_paint_to_step_paint(&tx) {
                eprintln!("LocalSR could not copy the paint of an older build: {error}");
            }
            let job_columns = table_columns(&tx, "jobs")?;
            if !job_columns.contains("elapsed_seconds") {
                tx.execute(
                    "ALTER TABLE jobs ADD COLUMN elapsed_seconds REAL NOT NULL DEFAULT 0",
                    [],
                )?;
            }
            if !job_columns.contains("ui_json") {
                tx.execute(
                    "ALTER TABLE jobs ADD COLUMN ui_json TEXT NOT NULL DEFAULT ''",
                    [],
                )?;
            }
            if !job_columns.contains("queue_position") {
                in_atomic_unit(&tx, "migrate_queue_position", |conn| {
                    conn.execute_batch(
                        "ALTER TABLE jobs ADD COLUMN queue_position INTEGER NOT NULL DEFAULT 0;
                         WITH ranked AS (
                             SELECT rowid AS id, ROW_NUMBER() OVER (ORDER BY created_at, rowid) AS position FROM jobs
                         )
                         UPDATE jobs SET queue_position = ranked.position FROM ranked WHERE jobs.rowid = ranked.id;",
                    )?;
                    Ok(())
                })?;
            }
            if !job_columns.contains("chained_from") {
                tx.execute("ALTER TABLE jobs ADD COLUMN chained_from TEXT", [])?;
            }
            if !job_columns.contains("hidden") {
                tx.execute(
                    "ALTER TABLE jobs ADD COLUMN hidden INTEGER NOT NULL DEFAULT 0",
                    [],
                )?;
            }
            if !job_columns.contains("scratch_path") {
                tx.execute(
                    "ALTER TABLE jobs ADD COLUMN scratch_path TEXT NOT NULL DEFAULT ''",
                    [],
                )?;
            }
            if !job_columns.contains("scratch_identity_json") {
                tx.execute(
                    "ALTER TABLE jobs ADD COLUMN scratch_identity_json TEXT NOT NULL DEFAULT ''",
                    [],
                )?;
                if let Err(error) = backfill_pre_identity_scratch(&tx) {
                    eprintln!("LocalSR could not record earlier scratch identities: {error}");
                }
            }
            if !job_columns.contains("output_sha256") {
                tx.execute(
                    "ALTER TABLE jobs ADD COLUMN output_sha256 TEXT NOT NULL DEFAULT ''",
                    [],
                )?;
            }
            // What a job stopped with its finished part kept left behind (results.rs reads it).
            if !job_columns.contains("partial_json") {
                tx.execute(
                    "ALTER TABLE jobs ADD COLUMN partial_json TEXT NOT NULL DEFAULT ''",
                    [],
                )?;
            }
            // Result history of one media, newest first (see list_media_results),
            // history lists of every media, and saved model run speeds.
            tx.execute_batch(
                "
                CREATE INDEX IF NOT EXISTS jobs_dispatch_idx ON jobs(status, queue_position);
                CREATE INDEX IF NOT EXISTS jobs_position_idx ON jobs(queue_position);
                CREATE INDEX IF NOT EXISTS jobs_chain_idx ON jobs(chained_from) WHERE chained_from IS NOT NULL;
                CREATE INDEX IF NOT EXISTS jobs_media_results_idx ON jobs(media_id, updated_at);
                CREATE INDEX IF NOT EXISTS jobs_history_idx ON jobs(hidden, status, updated_at DESC);
                CREATE TABLE IF NOT EXISTS saved_model_runs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    job_id TEXT UNIQUE,
                    request_json TEXT NOT NULL,
                    width INTEGER NOT NULL DEFAULT 0,
                    height INTEGER NOT NULL DEFAULT 0,
                    frame_count INTEGER NOT NULL DEFAULT 0,
                    hdr_format TEXT NOT NULL DEFAULT '',
                    elapsed_seconds REAL NOT NULL,
                    created_at INTEGER NOT NULL
                );
                CREATE INDEX IF NOT EXISTS saved_model_runs_idx ON saved_model_runs(created_at DESC, id DESC);
                CREATE TABLE IF NOT EXISTS saved_engine_speeds (
                    profile_key TEXT PRIMARY KEY,
                    speeds_json TEXT NOT NULL,
                    updated_at INTEGER NOT NULL
                );
                ",
            )?;
            speeds::create_tables(&tx)?;
            if let Err(error) =
                in_atomic_unit(&tx, "backfill_saved_model_runs", backfill_saved_model_runs)
            {
                eprintln!("LocalSR could not copy earlier job speeds: {error}");
            }
            tx.commit()?;
        }
        let mut database = Self {
            connection,
            interrupted_scratch: Vec::new(),
            queue_run: Default::default(),
            relaxed: in_wal,
            durable_depth: std::cell::Cell::new(0),
            #[cfg(test)]
            durable_calls: std::cell::Cell::new(0),
        };
        database.interrupted_scratch = database.interrupt_stale_jobs()?;
        Ok(database)
    }

    /// Run a write that must survive a power cut: synchronous is FULL for its commit, so the
    /// log is on disk (and everything committed before it) when it returns. Every other write
    /// leaves the commit to the next checkpoint or the next durable write. Nests.
    fn durable<T>(&self, write: impl FnOnce() -> AppResult<T>) -> AppResult<T> {
        #[cfg(test)]
        self.durable_calls.set(self.durable_calls.get() + 1);
        if !self.relaxed {
            return write();
        }
        if self.durable_depth.get() == 0 {
            self.connection.pragma_update(None, "synchronous", "FULL")?;
        }
        self.durable_depth.set(self.durable_depth.get() + 1);
        let result = write();
        self.durable_depth.set(self.durable_depth.get() - 1);
        if self.durable_depth.get() == 0 {
            self.connection
                .pragma_update(None, "synchronous", "NORMAL")?;
        }
        result
    }

    pub fn close_for_update(&mut self) -> AppResult<()> {
        self.connection
            .execute_batch("PRAGMA wal_checkpoint(TRUNCATE)")?;
        let old = std::mem::replace(&mut self.connection, Connection::open_in_memory()?);
        old.close().map_err(|(_, error)| error)?;
        Ok(())
    }

    /// Mark the jobs a stopped host left running as interrupted. The scratch folders
    /// recorded for the jobs that are not finished come back: those the stopped host
    /// made and no engine of this run can be using.
    fn interrupt_stale_jobs(&self) -> AppResult<Vec<ScratchRecord>> {
        let mut statement = self.connection.prepare(
            "SELECT id, request_json, scratch_path, scratch_identity_json FROM jobs WHERE scratch_path != ''
             AND status IN ('queued', 'starting', 'running', 'cancelling', 'interrupted')",
        )?;
        let records = statement
            .query_map([], |row| {
                Ok((
                    row.get::<_, String>(0)?,
                    row.get::<_, String>(1)?,
                    row.get::<_, String>(2)?,
                    row.get::<_, String>(3)?,
                ))
            })?
            .filter_map(Result::ok)
            .filter_map(|(id, request, scratch, identity_json)| {
                let request = serde_json::from_str::<serde_json::Value>(&request).ok()?;
                let scratch_identity = if identity_json.is_empty() {
                    None
                } else {
                    serde_json::from_str::<crate::verified_dir::FileIdentity>(&identity_json).ok()
                };
                Some(ScratchRecord {
                    id,
                    output: PathBuf::from(request_output(&request)?),
                    scratch: PathBuf::from(scratch),
                    scratch_identity,
                })
            })
            .collect();
        drop(statement);
        let now = now_millis();
        self.connection.execute(
            "UPDATE jobs SET status = 'interrupted', error = 'The desktop host stopped before the job finished.', updated_at = ?1 WHERE status IN ('starting', 'running', 'cancelling')",
            [now],
        )?;
        self.connection.execute(
            "UPDATE jobs SET status = 'failed', error = ?1, updated_at = ?2 WHERE status = 'queued' AND chained_from IN (SELECT id FROM jobs WHERE status = 'interrupted')",
            params![EDIT_FAILED, now],
        )?;
        Ok(records)
    }

    /// The scratch folders of the jobs the last stop left unfinished, once.
    pub fn take_interrupted_scratch(&mut self) -> Vec<ScratchRecord> {
        std::mem::take(&mut self.interrupted_scratch)
    }

    /// Remember the scratch folder and its verified directory identity made for a job, so a
    /// later crash-recovery run removes that exact directory and never a replacement.
    pub fn record_scratch_with_identity(
        &self,
        id: &str,
        scratch: &Path,
        identity: Option<crate::verified_dir::FileIdentity>,
    ) -> AppResult<()> {
        self.durable(|| {
            let identity_json = identity
                .as_ref()
                .and_then(|value| serde_json::to_string(value).ok())
                .unwrap_or_default();
            self.connection.execute(
                "UPDATE jobs SET scratch_path=?2, scratch_identity_json=?3 WHERE id=?1",
                params![id, scratch.to_string_lossy(), identity_json],
            )?;
            Ok(())
        })
    }

    /// Remember the scratch folder made for a job, capturing its directory identity when present.
    #[cfg(test)]
    pub fn record_scratch(&self, id: &str, scratch: &Path) -> AppResult<()> {
        let identity = crate::verified_dir::VerifiedDirHandle::open_existing(scratch)
            .ok()
            .map(|handle| handle.identity());
        self.record_scratch_with_identity(id, scratch, identity)
    }

    /// The recorded folder is gone or removed; it needs no more attention.
    pub fn forget_scratch(&self, id: &str) -> AppResult<()> {
        self.durable(|| {
            self.connection.execute(
                "UPDATE jobs SET scratch_path='', scratch_identity_json='' WHERE id=?1",
                [id],
            )?;
            Ok(())
        })
    }

    pub fn list_media(&self) -> AppResult<Vec<MediaItem>> {
        let mut statement = self.connection.prepare(&format!(
            "SELECT {MEDIA_COLUMNS} FROM media ORDER BY created_at, rowid"
        ))?;
        let rows = statement.query_map([], media_from_row)?;
        let mut media = rows.collect::<Result<Vec<_>, _>>()?;
        let mut areas = self.step_areas(None)?;
        let mut own = self.own_settings(None)?;
        for item in &mut media {
            item.step_areas = areas.remove(&item.id).unwrap_or_default();
            item.own_settings = own.remove(&item.id);
            item.scan = media_scan_choice(item);
        }
        Ok(media)
    }

    pub fn get_media(&self, id: &str) -> AppResult<Option<MediaItem>> {
        let item = self
            .connection
            .query_row(
                &format!("SELECT {MEDIA_COLUMNS} FROM media WHERE id = ?1"),
                [id],
                media_from_row,
            )
            .optional()?;
        self.with_step_areas(item)
    }

    pub fn get_media_by_path(&self, path: &str) -> AppResult<Option<MediaItem>> {
        let item = self
            .connection
            .query_row(
                &format!("SELECT {MEDIA_COLUMNS} FROM media WHERE path = ?1"),
                [path],
                media_from_row,
            )
            .optional()?;
        self.with_step_areas(item)
    }

    fn with_step_areas(&self, item: Option<MediaItem>) -> AppResult<Option<MediaItem>> {
        let Some(mut item) = item else {
            return Ok(None);
        };
        item.step_areas = self
            .step_areas(Some(&item.id))?
            .remove(&item.id)
            .unwrap_or_default();
        item.own_settings = self.own_settings(Some(&item.id))?.remove(&item.id);
        item.scan = media_scan_choice(&item);
        Ok(Some(item))
    }

    /// The own Enhance settings of every file that has them, or of the one `only` names. A row
    /// that no longer reads (written by another build) is left out: the file then uses the
    /// shared settings.
    fn own_settings(
        &self,
        only: Option<&str>,
    ) -> AppResult<HashMap<String, crate::types::EnhanceSettings>> {
        let mut statement = self.connection.prepare(
            "SELECT media_id, settings FROM media_settings WHERE (?1 IS NULL OR media_id = ?1)",
        )?;
        let rows = statement.query_map([only], |row| {
            Ok((row.get::<_, String>(0)?, row.get::<_, String>(1)?))
        })?;
        let mut all = HashMap::new();
        for row in rows {
            let (media, json) = row?;
            if let Ok(settings) = serde_json::from_str(&json) {
                all.insert(media, settings);
            }
        }
        Ok(all)
    }

    /// Keeps `settings` as the file's own Enhance settings, or drops them (`None`). Returns
    /// false for an unknown id.
    pub fn set_own_settings(
        &self,
        id: &str,
        settings: Option<&crate::types::EnhanceSettings>,
    ) -> AppResult<bool> {
        let known: bool = self.connection.query_row(
            "SELECT EXISTS(SELECT 1 FROM media WHERE id=?1)",
            [id],
            |row| row.get(0),
        )?;
        if !known {
            return Ok(false);
        }
        // A photo's own settings are the user's choice: they must survive a power cut.
        self.durable(|| {
            match settings {
                Some(settings) => {
                    self.connection.execute(
                        "INSERT INTO media_settings (media_id, settings) VALUES (?1, ?2)
                         ON CONFLICT(media_id) DO UPDATE SET settings = ?2",
                        params![id, serde_json::to_string(settings)?],
                    )?;
                }
                None => {
                    self.connection
                        .execute("DELETE FROM media_settings WHERE media_id=?1", [id])?;
                }
            }
            Ok(true)
        })
    }

    pub fn pending_probe_paths(&self) -> AppResult<Vec<String>> {
        let mut statement = self
            .connection
            .prepare("SELECT path FROM media WHERE probe_status='pending' ORDER BY created_at")?;
        let rows = statement.query_map([], |row| row.get(0))?;
        Ok(rows.collect::<Result<Vec<_>, _>>()?)
    }

    pub fn has_inflight_jobs(&self) -> AppResult<bool> {
        Ok(self.connection.query_row(
            "SELECT EXISTS(SELECT 1 FROM jobs WHERE status IN ('queued','starting','running','cancelling'))",
            [],
            |row| row.get::<_, i64>(0),
        )? != 0)
    }

    pub fn get_media_preview_by_path(&self, path: &str) -> AppResult<Option<String>> {
        Ok(self
            .connection
            .query_row(
                "SELECT preview_data_url FROM media WHERE path=?1",
                [path],
                |row| row.get(0),
            )
            .optional()?)
    }

    pub fn list_media_previews(&self) -> AppResult<Vec<(String, String)>> {
        let mut statement = self
            .connection
            .prepare("SELECT id, preview_data_url FROM media WHERE preview_data_url != ''")?;
        let rows = statement.query_map([], |row| Ok((row.get(0)?, row.get(1)?)))?;
        Ok(rows.collect::<Result<Vec<_>, _>>()?)
    }

    pub fn clear_media_preview(&self, id: &str) -> AppResult<()> {
        self.connection
            .execute("UPDATE media SET preview_data_url='' WHERE id=?1", [id])?;
        Ok(())
    }

    pub fn get_media_thumbnail_by_path(&self, path: &str) -> AppResult<Option<String>> {
        Ok(self
            .connection
            .query_row(
                "SELECT thumbnail_data_url FROM media WHERE path=?1",
                [path],
                |row| row.get(0),
            )
            .optional()?)
    }

    pub fn set_media_thumbnail(&self, path: &str, thumbnail_data_url: &str) -> AppResult<()> {
        self.connection.execute(
            "UPDATE media SET thumbnail_data_url=?2 WHERE path=?1",
            params![path, thumbnail_data_url],
        )?;
        Ok(())
    }

    pub fn list_media_thumbnails(&self) -> AppResult<Vec<(String, String)>> {
        let mut statement = self
            .connection
            .prepare("SELECT id, thumbnail_data_url FROM media WHERE thumbnail_data_url != ''")?;
        let rows = statement.query_map([], |row| Ok((row.get(0)?, row.get(1)?)))?;
        Ok(rows.collect::<Result<Vec<_>, _>>()?)
    }

    pub fn clear_media_thumbnail(&self, id: &str) -> AppResult<()> {
        self.connection
            .execute("UPDATE media SET thumbnail_data_url='' WHERE id=?1", [id])?;
        Ok(())
    }

    pub fn list_media_paths(&self) -> AppResult<Vec<String>> {
        let mut statement = self.connection.prepare("SELECT path FROM media")?;
        let rows = statement.query_map([], |row| row.get(0))?;
        Ok(rows.collect::<Result<Vec<_>, _>>()?)
    }

    /// The strokes of one step's paint on a photo as JSON (empty when it has none); `None`
    /// for an unknown id.
    pub fn step_strokes(&self, id: &str, step: &str) -> AppResult<Option<String>> {
        Ok(self.step_paint(id, step)?.map(|paint| paint.strokes))
    }

    /// The paint of one step on a photo; `None` for an unknown id, the empty paint for a photo
    /// that has none.
    pub fn step_paint(&self, id: &str, step: &str) -> AppResult<Option<StepPaint>> {
        let known: bool = self.connection.query_row(
            "SELECT EXISTS(SELECT 1 FROM media WHERE id=?1)",
            [id],
            |row| row.get(0),
        )?;
        if !known {
            return Ok(None);
        }
        Ok(Some(
            self.connection
                .query_row(
                    "SELECT strokes, marks, rev FROM step_paint WHERE media_id=?1 AND step=?2",
                    params![id, step],
                    |row| {
                        Ok(StepPaint {
                            strokes: row.get(0)?,
                            marks: u32::try_from(row.get::<_, i64>(1)?).unwrap_or_default(),
                            rev: u32::try_from(row.get::<_, i64>(2)?).unwrap_or_default(),
                        })
                    },
                )
                .optional()?
                .unwrap_or_default(),
        ))
    }

    /// How many strokes paint, for each step beside Dust & scratches and Remove objects (which
    /// have their own counts on the media item) that has paint on a photo: the area the step
    /// works on. All photos, or the one `only` names.
    fn step_areas(
        &self,
        only: Option<&str>,
    ) -> AppResult<HashMap<String, std::collections::BTreeMap<String, u32>>> {
        let mut statement = self.connection.prepare(
            "SELECT media_id, step, marks FROM step_paint
             WHERE marks > 0 AND step NOT IN ('repair', 'remove') AND (?1 IS NULL OR media_id = ?1)",
        )?;
        let rows = statement.query_map([only], |row| {
            Ok((
                row.get::<_, String>(0)?,
                row.get::<_, String>(1)?,
                u32::try_from(row.get::<_, i64>(2)?).unwrap_or_default(),
            ))
        })?;
        let mut areas: HashMap<String, std::collections::BTreeMap<String, u32>> = HashMap::new();
        for row in rows {
            let (media, step, marks) = row?;
            areas.entry(media).or_default().insert(step, marks);
        }
        Ok(areas)
    }

    /// Stores how many marks the engine found on a photo (zero clears them) and a new revision
    /// of the paint, which names the mask file. Returns the revision, or `None` for an unknown id.
    pub fn set_found_marks(&self, id: &str, found: u32) -> AppResult<Option<u32>> {
        self.durable(|| {
            let transaction = self.connection.unchecked_transaction()?;
            let changed = transaction.execute(
                "UPDATE media SET repair_found=?2 WHERE id=?1",
                params![id, found],
            )?;
            if changed == 0 {
                return Ok(None);
            }
            let revision = transaction.query_row(
                "INSERT INTO step_paint (media_id, step, rev) VALUES (?1, 'repair', 1)
             ON CONFLICT(media_id, step) DO UPDATE SET rev = rev + 1
             RETURNING rev",
                [id],
                |row| row.get(0),
            )?;
            transaction.commit()?;
            Ok(Some(revision))
        })
    }

    /// Stores one step's strokes on a photo, their count of marks, and a new revision of that
    /// paint. Returns the revision, or `None` for an unknown id.
    #[cfg(test)]
    pub fn set_step_strokes(
        &self,
        id: &str,
        step: &str,
        strokes: &str,
        marks: u32,
    ) -> AppResult<Option<u32>> {
        self.set_step_strokes_with_share(id, step, strokes, marks, 0.0)
    }

    pub fn set_step_strokes_with_share(
        &self,
        id: &str,
        step: &str,
        strokes: &str,
        marks: u32,
        largest_share: f64,
    ) -> AppResult<Option<u32>> {
        self.durable(|| {
            let known: bool = self.connection.query_row(
                "SELECT EXISTS(SELECT 1 FROM media WHERE id=?1)",
                [id],
                |row| row.get(0),
            )?;
            if !known {
                return Ok(None);
            }
            Ok(Some(self.connection.query_row(
                "INSERT INTO step_paint (media_id, step, strokes, marks, rev, largest_share) VALUES (?1, ?2, ?3, ?4, 1, ?5)
                 ON CONFLICT(media_id, step) DO UPDATE SET strokes = ?3, marks = ?4, rev = rev + 1, largest_share = ?5
                 RETURNING rev",
                params![id, step, strokes, marks, largest_share],
                |row| row.get(0),
            )?))
        })
    }

    pub fn clear_media(&self) -> AppResult<()> {
        self.durable(|| {
            self.connection.execute("DELETE FROM media", [])?;
            Ok(())
        })
    }

    pub fn insert_media(&self, id: &str, path: &str, name: &str, kind: &str) -> AppResult<bool> {
        self.durable(|| {
        let selected = self.connection.query_row(
            "SELECT CASE WHEN EXISTS(SELECT 1 FROM media) THEN 0 ELSE 1 END",
            [],
            |row| row.get::<_, i64>(0),
        )?;
        let changed = self.connection.execute(
            "INSERT OR IGNORE INTO media (id, path, name, kind, selected, created_at, beside_folder) VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7)",
            params![id, path, name, kind, selected, now_millis(), crate::grants::beside_parent(Path::new(path), false).and_then(Path::to_str)],
        )?;
        Ok(changed == 1)
        })
    }

    /// Insert or look up many media files in one transaction so large batches avoid thousands of
    /// individual autocommit syncs.
    pub fn insert_media_batch(
        &self,
        items: &[(String, String, String, &'static str)],
    ) -> AppResult<(Vec<String>, Vec<String>)> {
        self.durable(|| {
        if items.is_empty() {
            return Ok((Vec::new(), Vec::new()));
        }
        let transaction = self.connection.unchecked_transaction()?;
        let mut any_existing: bool =
            transaction.query_row("SELECT EXISTS(SELECT 1 FROM media)", [], |row| row.get(0))?;
        let mut insert_stmt = transaction.prepare(
            "INSERT OR IGNORE INTO media (id, path, name, kind, selected, created_at, beside_folder) VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7)",
        )?;
        let mut lookup_stmt = transaction.prepare("SELECT id FROM media WHERE path = ?1")?;
        let now = now_millis();
        let mut to_probe = Vec::new();
        let mut ids = Vec::with_capacity(items.len());
        for (id, path, name, kind) in items {
            let selected = i64::from(!any_existing);
            let folder = crate::grants::beside_parent(Path::new(path), false).and_then(Path::to_str);
            let changed = insert_stmt.execute(params![id, path, name, kind, selected, now, folder])?;
            if changed == 1 {
                any_existing = true;
                to_probe.push(path.clone());
                ids.push(id.clone());
            } else if let Some(existing_id) = lookup_stmt
                .query_row([path], |row| row.get::<_, String>(0))
                .optional()?
            {
                ids.push(existing_id);
            }
        }
        drop(insert_stmt);
        drop(lookup_stmt);
        transaction.commit()?;
        Ok((to_probe, ids))
        })
    }

    pub fn insert_image_sequence(
        &self,
        id: &str,
        path: &str,
        name: &str,
        fps: Option<f64>,
        beside_folder: Option<&str>,
    ) -> AppResult<()> {
        self.durable(|| {
        let inserted = self.connection.execute(
            "INSERT OR IGNORE INTO media (id, path, name, kind, selected, created_at, image_sequence, sequence_fps, has_audio, beside_folder)
             VALUES (?1, ?2, ?3, 'video', NOT EXISTS(SELECT 1 FROM media), ?4, 1, ?5, 0, ?6)",
            params![id, path, name, now_millis(), fps, beside_folder],
        )?;
        if inserted == 0 {
            return Err(AppError::Validation(
                "This source is already in the media queue.".into(),
            ));
        }
        Ok(())
        })
    }

    /// Fill destinations for old queue records once, after restoring their media grants.
    pub fn backfill_beside_folders(&self, folders: &[(String, String)]) -> AppResult<()> {
        if folders.is_empty() {
            return Ok(());
        }
        self.durable(|| {
            let transaction = self.connection.unchecked_transaction()?;
            for (id, folder) in folders {
                transaction.execute(
                    "UPDATE media SET beside_folder=?2 WHERE id=?1 AND beside_folder IS NULL",
                    params![id, folder],
                )?;
            }
            transaction.commit()?;
            Ok(())
        })
    }

    pub fn set_image_sequence_fps(&self, id: &str, fps: Option<f64>) -> AppResult<MediaItem> {
        self.durable(|| {
            let media = self
                .get_media(id)?
                .filter(|item| item.image_sequence)
                .ok_or_else(|| {
                    AppError::Validation("Choose an image sequence from the media queue.".into())
                })?;
            if media.probe_status == "pending" {
                return Err(AppError::Validation(
                    "Wait for the image sequence to finish opening.".into(),
                ));
            }
            self.connection.execute(
                "UPDATE media SET sequence_fps=?2, probe_status='pending', error='' WHERE id=?1",
                params![id, fps],
            )?;
            Ok(media)
        })
    }

    pub fn select_media(&self, id: &str) -> AppResult<()> {
        let transaction = self.connection.unchecked_transaction()?;
        transaction.execute("UPDATE media SET selected = 0", [])?;
        let changed = transaction.execute("UPDATE media SET selected = 1 WHERE id = ?1", [id])?;
        if changed == 0 {
            return Err(rusqlite::Error::QueryReturnedNoRows.into());
        }
        transaction.commit()?;
        Ok(())
    }

    /// Remove a picture while a queue may run. A picture with a waiting or active job
    /// stays in the list. If a removed picture was selected, the picture being worked on
    /// becomes the selection. The results on disk stay.
    pub fn remove_media_guarded(&self, id: &str, engine_job_ids: &[String]) -> AppResult<()> {
        self.durable(|| {
        let transaction = self.connection.unchecked_transaction()?;
        let mut statement = transaction.prepare("SELECT id, status FROM jobs WHERE media_id=?1")?;
        let jobs = statement
            .query_map([id], |row| {
                Ok((row.get::<_, String>(0)?, row.get::<_, String>(1)?))
            })?
            .collect::<Result<Vec<_>, _>>()?;
        drop(statement);
        let working = jobs.iter().any(|(job, status)| {
            matches!(status.as_str(), "queued" | "starting" | "running" | "cancelling")
                || engine_job_ids.contains(job)
        });
        if working {
            return Err(AppError::Validation(CANNOT_REMOVE_RUNNING.into()));
        }
        let removed = transaction
            .query_row(
                "SELECT selected, kind, created_at, rowid FROM media WHERE id=?1",
                [id],
                |row| {
                    Ok((
                        row.get::<_, bool>(0)?,
                        row.get::<_, String>(1)?,
                        row.get::<_, i64>(2)?,
                        row.get::<_, i64>(3)?,
                    ))
                },
            )
            .optional()?;
        transaction.execute("DELETE FROM media WHERE id = ?1", [id])?;
        if let Some((true, kind, created_at, row_id)) = removed {
            transaction.execute(
                "UPDATE media SET selected = 1 WHERE id = COALESCE(
                   (SELECT media_id FROM jobs WHERE status IN ('starting','running','cancelling') ORDER BY rowid LIMIT 1),
                   (SELECT id FROM media WHERE kind = ?1 AND (created_at > ?2 OR (created_at = ?2 AND rowid > ?3)) ORDER BY created_at ASC, rowid ASC LIMIT 1),
                   (SELECT id FROM media WHERE kind = ?1 ORDER BY created_at DESC, rowid DESC LIMIT 1),
                   (SELECT id FROM media WHERE created_at > ?2 OR (created_at = ?2 AND rowid > ?3) ORDER BY created_at ASC, rowid ASC LIMIT 1),
                   (SELECT id FROM media ORDER BY created_at DESC, rowid DESC LIMIT 1))",
                params![kind, created_at, row_id],
            )?;
        }
        transaction.commit()?;
        Ok(())
        })
    }

    #[allow(clippy::too_many_arguments)]
    pub fn update_media_probe(
        &self,
        path: &str,
        kind: &str,
        width: u32,
        height: u32,
        frame_count: u64,
        fps: f64,
        duration_seconds: f64,
        preview_data_url: &str,
        hdr_format: &str,
        audio_warning: &str,
        has_audio: bool,
        field_order: &str,
    ) -> AppResult<()> {
        let transaction = self.connection.unchecked_transaction()?;
        // A photo whose size changed (replaced on disk, probed again) must not reuse a mask drawn
        // for the old size: every paint's revision moves on, which names a new mask file.
        transaction.execute(
            "UPDATE step_paint SET rev = rev + 1
             WHERE media_id = (SELECT id FROM media WHERE path=?1 AND (width != ?2 OR height != ?3))",
            params![path, width, height],
        )?;
        transaction.execute(
            "UPDATE media SET kind=?2, width=?3, height=?4, frame_count=?5, fps=?6, duration_seconds=?7, preview_data_url=?8, hdr_format=?9, audio_warning=?10, has_audio=?11, field_order=?12, probe_status='ready', error='', probe_error_code=NULL WHERE path=?1",
            params![
                path,
                kind,
                width,
                height,
                i64::try_from(frame_count).unwrap_or(i64::MAX),
                fps,
                duration_seconds,
                preview_data_url,
                hdr_format,
                audio_warning,
                i64::from(has_audio),
                field_order
            ],
        )?;
        transaction.commit()?;
        Ok(())
    }

    pub fn update_media_probe_details(
        &self,
        path: &str,
        source_format: Option<&str>,
        bits: Option<u8>,
        raw_cfa: Option<&str>,
        fits: Option<&crate::types::FitsInfo>,
    ) -> AppResult<()> {
        let fits_json = fits.and_then(|info| serde_json::to_string(info).ok());
        self.connection.execute(
            "UPDATE media SET source_format=?2, bits=?3, raw_cfa=?4, fits_json=?5 WHERE path=?1",
            params![path, source_format, bits.map(i64::from), raw_cfa, fits_json],
        )?;
        Ok(())
    }

    pub fn job_ui(&self, id: &str) -> AppResult<Option<crate::results::ResultUi>> {
        let raw: Option<String> = self
            .connection
            .query_row(
                "SELECT COALESCE(ui_json, '') FROM jobs WHERE id=?1",
                [id],
                |row| row.get(0),
            )
            .optional()?;
        Ok(raw
            .filter(|s| !s.is_empty())
            .and_then(|s| serde_json::from_str(&s).ok()))
    }

    pub fn record_job_skipped(
        &self,
        id: &str,
        skipped: &[crate::results::SkippedStep],
    ) -> AppResult<()> {
        if skipped.is_empty() {
            return Ok(());
        }
        self.durable(|| {
            let mut ui = self.job_ui(id)?.unwrap_or_default();
            ui.skipped = skipped.to_vec();
            let serialized = serde_json::to_string(&ui)?;
            self.connection.execute(
                "UPDATE jobs SET ui_json=?2 WHERE id=?1",
                params![id, serialized],
            )?;
            Ok(())
        })
    }

    pub fn start_media_probe(&self, path: &str) -> AppResult<()> {
        self.connection.execute(
            "UPDATE media SET probe_status='pending', error='', probe_error_code=NULL WHERE path=?1",
            [path],
        )?;
        Ok(())
    }

    pub fn fail_media_probe(&self, path: &str, error: &str) -> AppResult<()> {
        self.fail_media_probe_with_code(path, error, None)
    }

    pub fn fail_media_probe_with_code(
        &self,
        path: &str,
        error: &str,
        code: Option<&str>,
    ) -> AppResult<()> {
        self.connection.execute(
            "UPDATE media SET probe_status='failed', error=?2, probe_error_code=?3 WHERE path=?1",
            params![path, error, code],
        )?;
        Ok(())
    }

    /// Queues one job as it is, without the checks of a start: a test's way to fill the queue.
    /// Every start queues through `admit_jobs`.
    #[cfg(test)]
    pub fn insert_job(&self, id: &str, media_id: &str, request_json: &str) -> AppResult<()> {
        self.durable(|| {
        let now = now_millis();
        self.connection.execute(
            "INSERT INTO jobs (id, media_id, status, request_json, created_at, updated_at, queue_position)
             VALUES (?1, ?2, 'queued', ?3, ?4, ?4, (SELECT COALESCE(MAX(queue_position), 0) + 1 FROM jobs))",
            params![id, media_id, request_json, now],
        )?;
        Ok(())
        })
    }

    pub fn list_jobs(&self) -> AppResult<Vec<JobRecord>> {
        let mut statement = self.connection.prepare(&format!(
            "SELECT jobs.id, jobs.media_id, media.name, media.kind, jobs.status, jobs.progress, jobs.output_path, jobs.error, jobs.created_at, jobs.request_json, media.width, media.height, media.frame_count, media.hdr_format, jobs.elapsed_seconds, COALESCE(jobs.ui_json, ''), jobs.chained_from, jobs.queue_position FROM jobs JOIN media ON media.id = jobs.media_id
             WHERE jobs.status IN ('queued','starting','running','cancelling')
                OR jobs.rowid IN (SELECT rowid FROM jobs ORDER BY created_at DESC, rowid DESC LIMIT 200)
                OR jobs.rowid IN (SELECT MAX(rowid) FROM jobs WHERE status='completed' AND {NOT_A_SECTION} GROUP BY media_id)
             ORDER BY jobs.created_at DESC, jobs.rowid DESC",
        ))?;
        let rows = statement.query_map([], |row| {
            // One parse of the request serves both the model and the work profile.
            let request = serde_json::from_str::<serde_json::Value>(&row.get::<_, String>(9)?).ok();
            let (model_id, model_label) = request
                .as_ref()
                .map_or_else(Default::default, crate::results::request_model);
            let (kind, label) = request.as_ref().map_or_else(Default::default, |request| {
                let kind = crate::results::request_kind(request);
                let trial = serde_json::from_str::<crate::results::ResultUi>(
                    &row.get::<_, String>(15).unwrap_or_default(),
                )
                .is_ok_and(|ui| ui.trial);
                let label = crate::results::job_label(request, kind);
                (if trial { "trial" } else { kind }.to_owned(), label)
            });
            // Enhance: a photo job that runs a photo bundle at the same size (C33).
            let enhance = request
                .as_ref()
                .filter(|request| request["type"] == "job_request")
                .map(|request| {
                    request["data"]["output_scale"].as_u64() == Some(1)
                        && crate::catalog::photo_bundle_scales(&model_id).is_some()
                });
            let section = request
                .as_ref()
                .is_some_and(crate::results::is_section_request);
            let status: String = row.get(4)?;
            let planned_output_path = matches!(
                status.as_str(),
                "queued" | "starting" | "running" | "cancelling"
            )
            .then(|| request.as_ref().and_then(request_output).map(str::to_owned))
            .flatten();
            let error: String = row.get(7)?;
            let error_code = (status == "failed")
                .then(|| crate::commands::queued_refusal_code(&error))
                .flatten()
                .map(str::to_owned);
            let (work_key, work_units) = match request {
                Some(request) => crate::queue_timing::work_profile_of(
                    request,
                    row.get(10)?,
                    row.get(11)?,
                    u64::try_from(row.get::<_, i64>(12)?).unwrap_or_default(),
                    &row.get::<_, String>(13)?,
                ),
                None => (String::new(), 0.0),
            };
            let queue_position = row.get::<_, i64>(17)?;
            let queued_position = (status == "queued").then_some(queue_position);
            Ok((
                queue_position,
                JobRecord {
                    chained_from: row.get(16)?,
                    model_id,
                    model_label,
                    id: row.get(0)?,
                    media_id: row.get(1)?,
                    media_name: row.get(2)?,
                    media_kind: row.get(3)?,
                    status,
                    progress: row.get(5)?,
                    output_path: row.get(6)?,
                    planned_output_path,
                    error,
                    created_at: row.get(8)?,
                    queue_position: queued_position,
                    work_key,
                    work_units,
                    elapsed_seconds: row.get(14)?,
                    seconds_per_unit: 0.0,
                    estimate: None,
                    kind,
                    label,
                    model_name: None,
                    enhance,
                    error_code,
                    section,
                },
            ))
        })?;
        let mut rows = rows.collect::<Result<Vec<_>, _>>()?;
        let waiting = rows.iter().filter(|(_, job)| job.status == "queued");
        // The snapshot is newest first. Reverse the dispatch order in the waiting slots,
        // leaving the active and finished rows in their original positions.
        if !waiting.clone().is_sorted_by(|a, b| a.0 >= b.0) {
            let mut ordered: Vec<_> = waiting.cloned().collect();
            ordered.sort_by_key(|(position, _)| *position);
            for row in rows.iter_mut().filter(|(_, job)| job.status == "queued") {
                *row = ordered.pop().expect("one row per waiting slot");
            }
        }
        let mut jobs: Vec<_> = rows.into_iter().map(|(_, job)| job).collect();
        crate::queue_timing::attach_typical_speeds(&mut jobs);
        Ok(jobs)
    }

    /// The jobs with `ids`, by id (a launch's report, `run_report::RunJobs`).
    pub fn jobs_by_id(&self, ids: &[String]) -> AppResult<HashMap<String, RunJob>> {
        let mut statement = self.connection.prepare(
            "SELECT status, progress, output_path, output_sha256, error, partial_json FROM jobs WHERE id = ?1",
        )?;
        let mut jobs = HashMap::new();
        for id in ids {
            let job = statement.query_row([id], |row| {
                Ok(RunJob {
                    status: row.get(0)?,
                    progress: row.get(1)?,
                    output_path: row.get(2)?,
                    output_sha256: row.get(3)?,
                    error: row.get(4)?,
                    partial: kept_part(&row.get::<_, String>(5)?),
                })
            });
            match job {
                Ok(job) => {
                    jobs.insert(id.clone(), job);
                }
                Err(rusqlite::Error::QueryReturnedNoRows) => {}
                Err(error) => return Err(error.into()),
            }
        }
        Ok(jobs)
    }

    /// Queue jobs in one transaction, with the output-name reservation and the check that
    /// none of them is a job that already waits or runs inside it. `build` receives the listed
    /// sources and every output path that unfinished jobs reserve, then returns the jobs to insert.
    /// Nothing is
    /// written if it fails or if one job is already in the queue (EQ H-2: a file can have
    /// several jobs in the queue, but not the same one twice). Returns the jobs it queued.
    pub fn admit_jobs<F>(&self, build: F) -> AppResult<Vec<NewJob>>
    where
        F: FnOnce(&mut ReservedOutputs) -> AppResult<Vec<NewJob>>,
    {
        self.durable(|| {
        let transaction = self.connection.unchecked_transaction()?;
        let mut reserved: ReservedOutputs = self.unfinished_output_paths()?.into_iter().collect();
        // A result name may never be an input name, even on a volume that allows
        // distinct case spellings. Include listed sources from earlier presses too.
        {
            let mut paths = transaction.prepare_cached("SELECT path, image_sequence FROM media")?;
            for source in paths.query_map([], |row| Ok((row.get::<_, String>(0)?, row.get::<_, bool>(1)?)))? {
                let (path, sequence) = source?;
                let path = Path::new(&path);
                reserved.insert(path);
                if sequence {
                    if let Some(parent) = path.parent() {
                        reserved.insert(parent);
                    }
                }
            }
        }
        let jobs = build(&mut reserved)?;
        // The jobs of each file that wait or run, and those admitted with them, by what they do.
        let mut queued: HashMap<&str, HashSet<String>> = HashMap::new();
        for job in &jobs {
            let media = job.media_id.as_str();
            if !queued.contains_key(media) {
                let mut statement = transaction.prepare_cached(
                    "SELECT request_json FROM jobs WHERE media_id=?1 AND status IN ('queued','starting','running')",
                )?;
                let keys = statement
                    .query_map([media], |row| row.get::<_, String>(0))?
                    .map(|request| request.map(|request| same_job_key(&request)))
                    .collect::<rusqlite::Result<HashSet<_>>>()?;
                queued.insert(media, keys);
            }
            let fresh = queued
                .get_mut(media)
                .is_some_and(|keys| keys.insert(same_job_key(&job.request_json)));
            if !fresh {
                return Err(AppError::Validation(
                    already_queued_text(&job.request_json).into(),
                ));
            }
        }
        let now = now_millis();
        // A queue that is empty starts a new run; jobs added while one runs join it.
        let before_run = if !jobs.is_empty() && !self.has_inflight_jobs()? {
            Some(transaction.query_row("SELECT COALESCE(MAX(rowid), 0) FROM jobs", [], |row| {
                row.get(0)
            })?)
        } else {
            None
        };
        for job in &jobs {
            transaction.execute(
                "INSERT INTO jobs (id, media_id, status, request_json, ui_json, created_at, updated_at, chained_from, queue_position)
                 VALUES (?1, ?2, 'queued', ?3, ?4, ?5, ?5, ?6, (SELECT COALESCE(MAX(queue_position), 0) + 1 FROM jobs))",
                params![job.id, job.media_id, job.request_json, job.ui_json, now, job.chained_from],
            )?;
        }
        transaction.commit()?;
        if let (Some(last), Ok(mut run)) = (before_run, self.queue_run.lock()) {
            *run = crate::queue_timing::QueueRun {
                after_rowid: Some(last),
                ..Default::default()
            };
        }
        Ok(jobs)
        })
    }

    pub(crate) fn active_run_destination(&self) -> AppResult<(bool, Option<PathBuf>)> {
        let busy = self.has_inflight_jobs()?;
        let folder = if busy {
            self.queue_run
                .lock()
                .ok()
                .and_then(|run| run.ask_output_directory.clone())
        } else {
            None
        };
        Ok((busy, folder))
    }

    pub(crate) fn note_output_destinations(
        &self,
        ask_directory: Option<PathBuf>,
        fallbacks: Vec<crate::types::OutputFallbackNote>,
    ) {
        if let Ok(mut run) = self.queue_run.lock() {
            if let Some(directory) = ask_directory {
                run.ask_output_directory = Some(directory);
            }
            run.output_fallbacks = fallbacks;
        }
    }

    pub(crate) fn output_fallback_notes(&self) -> Vec<crate::types::OutputFallbackNote> {
        self.queue_run
            .lock()
            .map(|run| run.output_fallbacks.clone())
            .unwrap_or_default()
    }

    /// Notes files that Start left out of the queue run it just began.
    pub fn note_skipped(&self, count: u32) {
        if let Ok(mut run) = self.queue_run.lock() {
            run.skipped = run.skipped.saturating_add(count);
        }
    }

    /// How the current queue run ended, once none of its jobs waits or runs and it had two
    /// or more (C19). Video sections are not part of a queue.
    pub fn queue_summary(&self) -> AppResult<Option<crate::types::QueueSummary>> {
        let (after, skipped) = self
            .queue_run
            .lock()
            .map(|run| (run.after_rowid, run.skipped))
            .unwrap_or_default();
        let Some(after) = after else {
            return Ok(None);
        };
        if self.has_inflight_jobs()? {
            return Ok(None);
        }
        let mut statement = self.connection.prepare(&format!(
            "SELECT status, COUNT(*), MIN(created_at), MAX(updated_at) FROM jobs
             WHERE rowid > ?1 AND {NOT_A_SECTION} GROUP BY status"
        ))?;
        let rows = statement
            .query_map([after], |row| {
                Ok(crate::queue_timing::OutcomeRow {
                    status: row.get(0)?,
                    count: u32::try_from(row.get::<_, i64>(1)?).unwrap_or_default(),
                    first_created: row.get(2)?,
                    last_updated: row.get(3)?,
                })
            })?
            .collect::<Result<Vec<_>, _>>()?;
        Ok(crate::queue_timing::summarize(&rows, skipped))
    }

    /// The finished attempts of one media, newest first, independently of the
    /// bounded job snapshot. Ties in completion time break by insertion order.
    pub fn list_media_results(
        &self,
        media_id: &str,
        limit: u32,
        before: Option<&str>,
    ) -> AppResult<MediaResults> {
        let limit = limit.clamp(1, 50);
        let total_count: i64 = self
            .connection
            .query_row(MEDIA_COUNT_SQL, [media_id], |row| row.get(0))?;
        let mut statement = self.connection.prepare(&media_page_sql())?;
        let mut results = statement
            .query_map(params![media_id, before, limit + 1], summary_from_row)?
            .collect::<Result<Vec<_>, _>>()?;
        let next_before = if results.len() > limit as usize {
            results.pop();
            results.last().map(|result| result.job_id.clone())
        } else {
            None
        };
        // Whether a file exists is checked now, over the whole history, so the
        // chooser and the default do not depend on which page was loaded.
        // The clips of video sections are previews, not results of the video: they are not counted
        // and never the default.
        let mut completed = self.connection.prepare(MEDIA_COMPLETED_SQL)?;
        let completed = completed
            .query_map([media_id], |row| {
                Ok((
                    row.get::<_, String>(0)?,
                    row.get::<_, String>(1)?,
                    row.get::<_, String>(2)?,
                ))
            })?
            .collect::<Result<Vec<_>, _>>()?
            .into_iter()
            .filter(|(_, _, request)| !crate::results::is_section_json(request))
            .map(|(id, path, _)| (id, path))
            .collect::<Vec<_>>();
        let available: Vec<&String> = completed
            .iter()
            .filter(|(_, path)| !path.is_empty() && Path::new(path).is_file())
            .map(|(id, _)| id)
            .collect();
        Ok(MediaResults {
            media_id: media_id.to_owned(),
            results,
            total_count: u64::try_from(total_count).unwrap_or_default(),
            completed_count: completed.len() as u64,
            available_count: available.len() as u64,
            default_result_id: available.first().map(|id| (*id).clone()),
            next_before,
        })
    }

    /// All media histories in media order, without the per-media page limit.
    pub fn list_all_media_results(&self) -> AppResult<Vec<MediaResults>> {
        let mut media = self
            .connection
            .prepare("SELECT id FROM media ORDER BY created_at, rowid")?;
        let ids = media
            .query_map([], |row| row.get::<_, String>(0))?
            .collect::<Result<Vec<_>, _>>()?;
        let indices: HashMap<String, usize> = ids
            .iter()
            .enumerate()
            .map(|(index, id)| (id.clone(), index))
            .collect();
        let mut groups: Vec<MediaResults> = ids
            .into_iter()
            .map(|media_id| MediaResults {
                media_id,
                results: Vec::new(),
                total_count: 0,
                completed_count: 0,
                available_count: 0,
                default_result_id: None,
                next_before: None,
            })
            .collect();
        let mut statement = self.connection.prepare(&all_results_sql())?;
        let rows = statement.query_map([], |row| {
            Ok((
                row.get::<_, String>(crate::results::SUMMARY_COLUMN_COUNT)?,
                summary_from_row(row)?,
            ))
        })?;
        for row in rows {
            let (id, result) = row?;
            if let Some(index) = indices.get(&id) {
                let group = &mut groups[*index];
                group.total_count += 1;
                if result.status == "completed" && !result.section {
                    group.completed_count += 1;
                }
                if result.available && !result.section {
                    group.available_count += 1;
                    if group.default_result_id.is_none() {
                        group.default_result_id = Some(result.job_id.clone());
                    }
                }
                group.results.push(result);
            }
        }
        Ok(groups)
    }

    /// Take every result out of the Outputs list for good. The job rows stay (the speed
    /// history reads them) and no file is touched. Refused while any picture is being
    /// worked on, like removing it from the list.
    pub fn hide_all_results(&self, engine_job_ids: &[String]) -> AppResult<()> {
        self.durable(|| {
        let transaction = self.connection.unchecked_transaction()?;
        let mut statement = transaction.prepare("SELECT id, status FROM jobs")?;
        let working = statement
            .query_map([], |row| {
                Ok((row.get::<_, String>(0)?, row.get::<_, String>(1)?))
            })?
            .collect::<Result<Vec<_>, _>>()?
            .iter()
            .any(|(job, status)| {
                matches!(status.as_str(), "starting" | "running" | "cancelling")
                    || engine_job_ids.contains(job)
            });
        drop(statement);
        if working {
            return Err(AppError::Validation(CANNOT_REMOVE_RUNNING.into()));
        }
        transaction.execute(
            "UPDATE jobs SET hidden=1 WHERE hidden=0 AND status IN ('completed','failed','cancelled','interrupted')",
            [],
        )?;
        transaction.commit()?;
        Ok(())
        })
    }

    /// Whether any job is currently starting, running, cancelling, or still held by the engine.
    pub fn has_active_jobs(&self, engine_job_ids: &[String]) -> AppResult<bool> {
        let mut statement = self.connection.prepare("SELECT id, status FROM jobs")?;
        let working = statement
            .query_map([], |row| {
                Ok((row.get::<_, String>(0)?, row.get::<_, String>(1)?))
            })?
            .collect::<Result<Vec<_>, _>>()?
            .iter()
            .any(|(job, status)| {
                matches!(status.as_str(), "starting" | "running" | "cancelling")
                    || engine_job_ids.contains(job)
            });
        Ok(working)
    }

    /// Hide a single finished result row from Outputs without touching any file on disk (C26).
    /// Returns the row's recorded `output_path` when found.
    pub fn hide_result(
        &self,
        job_id: &str,
        engine_job_ids: &[String],
    ) -> AppResult<Option<String>> {
        self.durable(|| {
            let transaction = self.connection.unchecked_transaction()?;
            let found: Option<(String, String, i64)> = transaction
                .query_row(
                    "SELECT status, output_path, hidden FROM jobs WHERE id=?1",
                    [job_id],
                    |row| Ok((row.get(0)?, row.get(1)?, row.get(2)?)),
                )
                .optional()?;
            let Some((status, output_path, hidden)) = found else {
                return Err(AppError::Validation("result was not found".into()));
            };
            if matches!(status.as_str(), "starting" | "running" | "cancelling")
                || engine_job_ids.iter().any(|id| id == job_id)
            {
                return Err(AppError::Validation(CANNOT_REMOVE_RUNNING.into()));
            }
            if !matches!(
                status.as_str(),
                "completed" | "failed" | "cancelled" | "interrupted"
            ) {
                return Err(AppError::Validation(
                    "Cannot hide a job that has not finished.".into(),
                ));
            }
            if hidden == 0 {
                transaction.execute("UPDATE jobs SET hidden=1 WHERE id=?1", [job_id])?;
            }
            transaction.commit()?;
            Ok(Some(output_path))
        })
    }

    /// Recorded output path of a single visible completed job, looked up strictly by `job_id` (C26).
    pub fn completed_job_output(&self, job_id: &str) -> AppResult<Option<String>> {
        Ok(self
            .connection
            .query_row(
                "SELECT output_path FROM jobs WHERE id=?1 AND hidden=0 AND status='completed' AND output_path != ''",
                [job_id],
                |row| row.get(0),
            )
            .optional()?)
    }

    /// All visible completed job ids and recorded output paths, newest first (C26).
    /// Video section preview clips are excluded because they are cache clips, not listed outputs.
    pub fn list_visible_completed_outputs(&self) -> AppResult<Vec<(String, String)>> {
        let mut statement = self.connection.prepare(
            "SELECT id, output_path, request_json FROM jobs WHERE hidden=0 AND status='completed' AND output_path != '' ORDER BY updated_at DESC, rowid DESC",
        )?;
        let rows = statement
            .query_map([], |row| {
                Ok((
                    row.get::<_, String>(0)?,
                    row.get::<_, String>(1)?,
                    row.get::<_, String>(2)?,
                ))
            })?
            .collect::<Result<Vec<_>, _>>()?
            .into_iter()
            .filter(|(_, _, request)| !crate::results::is_section_json(request))
            .map(|(id, path, _)| (id, path))
            .collect();
        Ok(rows)
    }

    /// The saved file of one completed result of this media, for a preview.
    pub fn media_result_output(&self, media_id: &str, job_id: &str) -> AppResult<String> {
        let path: Option<String> = self
            .connection
            .query_row(
                "SELECT output_path FROM jobs WHERE id=?1 AND media_id=?2 AND hidden=0 AND status='completed' AND output_path != ''",
                params![job_id, media_id],
                |row| row.get(0),
            )
            .optional()?;
        let path = path.ok_or_else(|| {
            AppError::Validation("choose a completed result of this image".into())
        })?;
        // A result that was replaced by a link would put its target on screen.
        let replaced = std::fs::symlink_metadata(&path).is_err()
            || crate::results::ensure_not_linked(Path::new(&path)).is_err();
        if replaced || !Path::new(&path).is_file() {
            return Err(AppError::Validation(
                "this result's file is no longer available".into(),
            ));
        }
        Ok(path)
    }

    pub fn media_result_kept_frames(&self, media_id: &str, job_id: &str) -> AppResult<Option<u64>> {
        let raw: Option<String> = self
            .connection
            .query_row(
                "SELECT partial_json FROM jobs WHERE id=?1 AND media_id=?2 AND hidden=0 AND status='completed'",
                params![job_id, media_id],
                |row| row.get(0),
            )
            .optional()?;
        let Some(raw) = raw.filter(|s| !s.is_empty()) else {
            return Ok(None);
        };
        let Ok(value) = serde_json::from_str::<serde_json::Value>(&raw) else {
            return Ok(None);
        };
        Ok(value["kept_frames"].as_u64().filter(|&n| n > 0))
    }

    /// Output path and frame trim (`start_frame`, `end_frame`, inclusive as sent to the
    /// worker) plus `kept_frames` for one completed video job, queried atomically with
    /// `hidden = 0` so Preview's output path and timing metadata always describe the same job.
    pub fn media_video_result(
        &self,
        media_id: &str,
        job_id: Option<&str>,
    ) -> AppResult<Option<VideoResultSelection>> {
        let row: Option<(String, String, String)> = match job_id {
            Some("") => return Ok(None),
            Some(id) => {
                let found: Option<(String, String, String)> = self
                    .connection
                    .query_row(
                        "SELECT output_path, request_json, partial_json FROM jobs WHERE id=?1 AND media_id=?2 AND hidden=0 AND status='completed' AND output_path != ''",
                        params![id, media_id],
                        |row| Ok((row.get(0)?, row.get(1)?, row.get(2)?)),
                    )
                    .optional()?;
                let Some((path, request_raw, partial_raw)) = found else {
                    return Err(AppError::Validation(
                        "choose a completed result of this video".into(),
                    ));
                };
                let replaced = std::fs::symlink_metadata(&path).is_err()
                    || crate::results::ensure_not_linked(Path::new(&path)).is_err();
                if !replaced && crate::results::is_sequence_result(Path::new(&path)) {
                    return Err(AppError::Validation(
                        "Image sequence results are saved as frame folders and cannot be played as a video comparison."
                            .into(),
                    ));
                }
                if replaced || !Path::new(&path).is_file() {
                    return Err(AppError::Validation(
                        "this result's file is no longer available".into(),
                    ));
                }
                Some((path, request_raw, partial_raw))
            }
            None => self
                .connection
                .query_row(
                    &format!("SELECT output_path, request_json, partial_json FROM jobs WHERE media_id=?1 AND hidden=0 AND status='completed' AND output_path != '' AND {NOT_A_SECTION} ORDER BY updated_at DESC, rowid DESC LIMIT 1"),
                    [media_id],
                    |row| Ok((row.get(0)?, row.get(1)?, row.get(2)?)),
                )
                .optional()?,
        };
        let Some((output_path, request_raw, partial_raw)) = row else {
            return Ok(None);
        };
        let req = serde_json::from_str::<serde_json::Value>(&request_raw).ok();
        let start_frame = req.as_ref().and_then(|v| v["data"]["start_frame"].as_u64());
        let end_frame = req.as_ref().and_then(|v| v["data"]["end_frame"].as_u64());
        let kept_frames = (!partial_raw.is_empty())
            .then(|| serde_json::from_str::<serde_json::Value>(&partial_raw).ok())
            .flatten()
            .and_then(|v| v["kept_frames"].as_u64())
            .filter(|&n| n > 0);
        Ok(Some(VideoResultSelection {
            output_path,
            start_frame,
            end_frame,
            kept_frames,
        }))
    }

    /// Cancel the queued jobs of one media and mark its active job as
    /// cancelling. Returns that active job, which the caller signals.
    pub fn cancel_jobs_for_media(
        &self,
        media_id: &str,
        saving: &[String],
    ) -> AppResult<Option<String>> {
        self.durable(|| {
        let transaction = self.connection.unchecked_transaction()?;
        let now = now_millis();
        transaction.execute(
            "UPDATE jobs SET status='cancelled', error=?3, updated_at=?2 WHERE media_id=?1 AND status='queued'",
            params![media_id, now, crate::cancellation::SkipReason::User.sentence()],
        )?;
        let mut statement = transaction.prepare(
            "SELECT id FROM jobs WHERE media_id=?1 AND status IN ('starting','running','cancelling') ORDER BY rowid"
        )?;
        let ids = statement.query_map([media_id], |row| row.get::<_, String>(0))?
            .collect::<Result<Vec<_>, _>>()?;
        drop(statement);
        let mut active = None;
        for id in ids {
            if !saving.contains(&id) {
                transaction.execute(
                    "UPDATE jobs SET status='cancelling', updated_at=?2 WHERE id=?1 AND status IN ('starting','running')",
                    params![id, now],
                )?;
                active.get_or_insert(id);
            }
        }
        transaction.commit()?;
        Ok(active)
        })
    }

    /// A run time for a request that is not queued yet: the typical speed of recent
    /// completed jobs with the same work profile, scaled to this media. None until two
    /// such jobs were measured.
    #[cfg(test)]
    pub fn estimate_request_seconds(
        &self,
        request: &str,
        media: &MediaItem,
    ) -> AppResult<Option<f64>> {
        let runs = self.completed_runs()?;
        Ok(estimate_from_runs(&runs, request, media))
    }

    /// `estimate_request_seconds` for each request of one media, in order. The measured
    /// runs are read once for all of them, not once per request.
    pub fn estimate_each_seconds(
        &self,
        requests: &[String],
        media: &MediaItem,
    ) -> AppResult<Vec<Option<f64>>> {
        if requests.is_empty() {
            return Ok(Vec::new());
        }
        let runs = self.completed_runs()?;
        Ok(requests
            .iter()
            .map(|request| estimate_from_runs(&runs, request, media))
            .collect())
    }

    /// The time of everything one Start would queue: the sum of each item's estimate, or
    /// None when any item has none (a total with a hole in it would be too small). The
    /// measured runs are read once for the whole batch.
    pub fn estimate_requests_seconds(
        &self,
        items: &[(String, &MediaItem)],
    ) -> AppResult<Option<f64>> {
        if items.is_empty() {
            return Ok(None);
        }
        let runs = self.completed_runs()?;
        let mut total = 0.0;
        for (request, media) in items {
            match estimate_from_runs(&runs, request, media) {
                Some(seconds) => total += seconds,
                None => return Ok(None),
            }
        }
        Ok(Some(total))
    }

    /// The newest completed, measured jobs with what the model library reads of them, newest
    /// first: the request, the source's size and frame count, and the seconds it took.
    pub fn finished_runs(&self, limit: u32) -> AppResult<Vec<FinishedRun>> {
        let mut statement = self.connection.prepare(
            "SELECT jobs.request_json, media.width, media.height, media.frame_count, media.hdr_format, jobs.elapsed_seconds
               FROM jobs JOIN media ON media.id = jobs.media_id
              WHERE jobs.status='completed' AND jobs.elapsed_seconds > 0
              ORDER BY jobs.updated_at DESC, jobs.rowid DESC LIMIT ?1",
        )?;
        let rows = statement.query_map([limit], |row| {
            Ok(FinishedRun {
                request_json: row.get(0)?,
                width: row.get(1)?,
                height: row.get(2)?,
                frame_count: u64::try_from(row.get::<_, i64>(3)?).unwrap_or_default(),
                hdr: row.get(4)?,
                elapsed_seconds: row.get(5)?,
            })
        })?;
        Ok(rows.collect::<Result<Vec<_>, _>>()?)
    }

    /// Saved completed runs across all sessions, newest first, unaffected by clearing inputs.
    pub fn saved_finished_runs(&self, limit: u32) -> AppResult<Vec<FinishedRun>> {
        let mut statement = self.connection.prepare(
            "SELECT request_json, width, height, frame_count, hdr_format, elapsed_seconds
               FROM saved_model_runs
              WHERE elapsed_seconds > 0
              ORDER BY created_at DESC, id DESC LIMIT ?1",
        )?;
        let rows = statement.query_map([limit], |row| {
            Ok(FinishedRun {
                request_json: row.get(0)?,
                width: row.get(1)?,
                height: row.get(2)?,
                frame_count: u64::try_from(row.get::<_, i64>(3)?).unwrap_or_default(),
                hdr: row.get(4)?,
                elapsed_seconds: row.get(5)?,
            })
        })?;
        Ok(rows.collect::<Result<Vec<_>, _>>()?)
    }

    pub fn save_engine_speeds(
        &self,
        profile_key: &str,
        speeds: &[serde_json::Value],
    ) -> AppResult<()> {
        if profile_key.is_empty() || speeds.is_empty() {
            return Ok(());
        }
        let raw = serde_json::to_string(speeds)
            .map_err(|err| AppError::Config(format!("could not encode speeds: {err}")))?;
        self.connection.execute(
            "INSERT INTO saved_engine_speeds (profile_key, speeds_json, updated_at)
             VALUES (?1, ?2, ?3)
             ON CONFLICT(profile_key) DO UPDATE SET speeds_json = ?2, updated_at = ?3",
            params![profile_key, raw, now_millis()],
        )?;
        Ok(())
    }

    pub fn load_engine_speeds(&self, profile_key: &str) -> AppResult<Vec<serde_json::Value>> {
        let raw: Option<String> = self
            .connection
            .query_row(
                "SELECT speeds_json FROM saved_engine_speeds WHERE profile_key = ?1",
                [profile_key],
                |row| row.get(0),
            )
            .optional()?;
        Ok(raw
            .and_then(|text| serde_json::from_str::<Vec<serde_json::Value>>(&text).ok())
            .unwrap_or_default())
    }

    /// Every completed, measured job as (work profile, units, seconds), newest first.
    pub(crate) fn completed_runs(&self) -> AppResult<Vec<crate::estimate::WorkRun>> {
        let mut statement = self.connection.prepare(
            "SELECT jobs.request_json, media.width, media.height, media.frame_count, media.hdr_format, jobs.elapsed_seconds, jobs.updated_at
               FROM jobs JOIN media ON media.id = jobs.media_id
              WHERE jobs.status='completed' AND jobs.elapsed_seconds > 0
              ORDER BY jobs.updated_at DESC, jobs.rowid DESC",
        )?;
        let mut rows = statement.query([])?;
        let mut runs = Vec::new();
        while let Some(row) = rows.next()? {
            let (key, units) = crate::queue_timing::work_profile(
                &row.get::<_, String>(0)?,
                row.get(1)?,
                row.get(2)?,
                u64::try_from(row.get::<_, i64>(3)?).unwrap_or_default(),
                &row.get::<_, String>(4)?,
            );
            if !key.is_empty() && units > 0.0 {
                let seconds: f64 = row.get(5)?;
                if seconds.is_finite() {
                    runs.push(crate::estimate::WorkRun {
                        key,
                        units,
                        seconds,
                        measured_at: (row.get::<_, i64>(6)?.max(0) / 1000) as u64,
                    });
                }
            }
        }
        Ok(runs)
    }

    /// A step of a preview patch that ran (was not answered from the cache). A patch is a
    /// cold load and a small crop, so these never feed `estimate_request_seconds`.
    pub fn record_patch_seconds(
        &self,
        model_id: &str,
        device: &str,
        elapsed_seconds: f64,
    ) -> AppResult<()> {
        if model_id.is_empty() || !elapsed_seconds.is_finite() || elapsed_seconds <= 0.0 {
            return Ok(());
        }
        self.connection.execute(
            "INSERT INTO patch_timings(model_id, device, elapsed_seconds) VALUES (?1, ?2, ?3)",
            rusqlite::params![model_id, device, elapsed_seconds],
        )?;
        self.connection.execute(
            "DELETE FROM patch_timings WHERE model_id=?1 AND device=?2 AND id NOT IN
               (SELECT id FROM patch_timings WHERE model_id=?1 AND device=?2 ORDER BY id DESC LIMIT 20)",
            rusqlite::params![model_id, device],
        )?;
        Ok(())
    }

    /// The mean of the last three measured seconds of a model on a device, or None when
    /// it was never measured there.
    pub fn patch_seconds(&self, model_id: &str, device: &str) -> AppResult<Option<f64>> {
        Ok(self.connection.query_row(
            "SELECT AVG(elapsed_seconds) FROM
               (SELECT elapsed_seconds FROM patch_timings WHERE model_id=?1 AND device=?2
                 ORDER BY id DESC LIMIT 3)",
            rusqlite::params![model_id, device],
            |row| row.get::<_, Option<f64>>(0),
        )?)
    }

    pub fn latest_completed_output_for_media(&self, media_id: &str) -> AppResult<Option<String>> {
        Ok(self
            .connection
            .query_row(
                &format!("SELECT output_path FROM jobs WHERE media_id=?1 AND status='completed' AND output_path != '' AND {NOT_A_SECTION} ORDER BY updated_at DESC, rowid DESC LIMIT 1"),
                [media_id],
                |row| row.get(0),
            )
            .optional()?)
    }

    pub(crate) fn completed_output_paths(&self) -> AppResult<HashSet<String>> {
        let mut statement = self.connection.prepare(
            "SELECT output_path FROM jobs WHERE status='completed' AND output_path != ''",
        )?;
        let paths = statement.query_map([], |row| row.get(0))?;
        Ok(paths.collect::<rusqlite::Result<_>>()?)
    }

    pub fn is_completed_output(&self, path: &str) -> AppResult<bool> {
        Ok(self
            .connection
            .query_row(
                "SELECT 1 FROM jobs WHERE status='completed' AND output_path != '' AND output_path=?1 LIMIT 1",
                [path],
                |_| Ok(()),
            )
            .optional()?
            .is_some())
    }

    pub fn unfinished_requests(&self) -> AppResult<Vec<serde_json::Value>> {
        Ok(self
            .unfinished_jobs(false)?
            .into_iter()
            .filter_map(|job| serde_json::from_str(&job.request_json).ok())
            .collect())
    }

    pub fn unfinished_jobs(&self, queued_only: bool) -> AppResult<Vec<PendingJob>> {
        let mut statement = self.connection.prepare(
            "SELECT id, request_json, chained_from FROM jobs WHERE status='queued'
             OR (NOT ?1 AND status IN ('starting','running','cancelling'))",
        )?;
        let rows = statement.query_map([queued_only], |row| {
            Ok(PendingJob {
                id: row.get(0)?,
                request_json: row.get(1)?,
                chained_from: row.get(2)?,
            })
        })?;
        Ok(rows.collect::<rusqlite::Result<_>>()?)
    }

    pub fn visible_failed_jobs(&self) -> AppResult<Vec<PendingJob>> {
        let mut statement = self.connection.prepare(
            "SELECT id, request_json, chained_from FROM jobs WHERE status='failed' AND hidden=0",
        )?;
        let rows = statement.query_map([], |row| {
            Ok(PendingJob {
                id: row.get(0)?,
                request_json: row.get(1)?,
                chained_from: row.get(2)?,
            })
        })?;
        Ok(rows.collect::<rusqlite::Result<_>>()?)
    }

    /// Every model id that running and waiting jobs name, in any field (`model_id`,
    /// `video_model_id`, a stage's, ...), sorted and once each (C32).
    pub fn queued_model_ids(&self) -> AppResult<Vec<String>> {
        fn collect(value: &serde_json::Value, ids: &mut std::collections::BTreeSet<String>) {
            match value {
                serde_json::Value::Object(map) => {
                    for (key, value) in map {
                        if key == "model_id" || key.ends_with("_model_id") {
                            if let Some(id) = value.as_str().filter(|id| !id.is_empty()) {
                                ids.insert(id.to_owned());
                            }
                        }
                        collect(value, ids);
                    }
                }
                serde_json::Value::Array(list) => list.iter().for_each(|value| collect(value, ids)),
                _ => {}
            }
        }
        let mut ids = std::collections::BTreeSet::new();
        for request in self.unfinished_requests()? {
            collect(&request["data"], &mut ids);
        }
        Ok(ids.into_iter().collect())
    }

    pub fn unfinished_output_paths(&self) -> AppResult<Vec<std::path::PathBuf>> {
        Ok(self
            .unfinished_requests()?
            .iter()
            .filter_map(request_output)
            .map(std::path::PathBuf::from)
            .collect())
    }

    /// The output file the saved request of a job names, which is the only file the
    /// engine may report as that job's result. None for a job that was never queued.
    pub fn requested_output(&self, id: &str) -> AppResult<Option<String>> {
        Ok(self
            .job_request(id)?
            .and_then(|request| request_output(&request).map(str::to_owned)))
    }

    pub fn job_request(&self, id: &str) -> AppResult<Option<serde_json::Value>> {
        let request: Option<String> = self
            .connection
            .query_row("SELECT request_json FROM jobs WHERE id=?1", [id], |row| {
                row.get(0)
            })
            .optional()?;
        Ok(request.and_then(|request| serde_json::from_str(&request).ok()))
    }

    pub fn unfinished_job_needs_model(&self, path: &Path) -> AppResult<bool> {
        let path = path.to_string_lossy();
        Ok(self.unfinished_requests()?.iter().any(|request| {
            let data = &request["data"];
            data["model_path"].as_str() == Some(path.as_ref())
                || data["face_model_path"].as_str() == Some(path.as_ref())
                || data["stages"].as_array().is_some_and(|stages| {
                    stages
                        .iter()
                        .any(|stage| stage["model_path"].as_str() == Some(path.as_ref()))
                })
        }))
    }

    pub fn unfinished_job_needs_bundle(
        &self,
        model_id: &str,
        bundle_dir: &Path,
        unshared_files: &[std::path::PathBuf],
    ) -> AppResult<bool> {
        let bundle_str = bundle_dir.to_string_lossy();
        let unshared_strs: Vec<String> = unshared_files
            .iter()
            .map(|p| p.to_string_lossy().into_owned())
            .collect();
        Ok(self.unfinished_requests()?.iter().any(|request| {
            let jobs: Vec<&serde_json::Value> = if request["type"] == "image_batch_request" {
                request["data"]["jobs"]
                    .as_array()
                    .map(|items| items.iter().collect())
                    .unwrap_or_default()
            } else {
                vec![&request["data"]]
            };
            jobs.into_iter().any(|data| {
                let id_matches = data["model_id"].as_str() == Some(model_id)
                    || data["video_model_id"].as_str() == Some(model_id)
                    || data["interpolation_model_id"].as_str() == Some(model_id)
                    || data["audio_model_id"].as_str() == Some(model_id)
                    || data["stages"].as_array().is_some_and(|stages| {
                        stages
                            .iter()
                            .any(|stage| stage["model_id"].as_str() == Some(model_id))
                    });
                if id_matches {
                    return true;
                }
                let file_matches = unshared_strs.iter().any(|file_path| {
                    data["model_path"].as_str() == Some(file_path.as_str())
                        || data["face_model_path"].as_str() == Some(file_path.as_str())
                        || data["lightning_lora_path"].as_str() == Some(file_path.as_str())
                        || data["user_loras"].as_array().is_some_and(|loras| {
                            loras
                                .iter()
                                .any(|lora| lora["path"].as_str() == Some(file_path.as_str()))
                        })
                        || data["stages"].as_array().is_some_and(|stages| {
                            stages.iter().any(|stage| {
                                stage["model_path"].as_str() == Some(file_path.as_str())
                            })
                        })
                });
                if file_matches {
                    return true;
                }
                if unshared_strs.is_empty() {
                    return false;
                }
                let interp_matches = data["interpolation_bundle_dir"].as_str()
                    == Some(bundle_str.as_ref())
                    && data["interpolation_model_id"]
                        .as_str()
                        .filter(|s| !s.is_empty())
                        .is_none_or(|id| id == model_id);
                let audio_matches = data["audio_denoise_bundle_dir"].as_str()
                    == Some(bundle_str.as_ref())
                    && data["audio_model_id"]
                        .as_str()
                        .filter(|s| !s.is_empty())
                        .is_none_or(|id| id == model_id);
                let unnamed_bundle_matches = data["bundle_dir"].as_str()
                    == Some(bundle_str.as_ref())
                    && data["model_id"]
                        .as_str()
                        .filter(|s| !s.is_empty())
                        .is_none()
                    && data["video_model_id"]
                        .as_str()
                        .filter(|s| !s.is_empty())
                        .is_none();
                interp_matches || audio_matches || unnamed_bundle_matches
            })
        }))
    }

    pub fn unfinished_job_needs_step_download(&self, download_id: &str) -> AppResult<bool> {
        let steps = crate::steps::registry();
        Ok(self.unfinished_requests()?.iter().any(|request| {
            request["data"]["stages"].as_array().is_some_and(|stages| {
                stages.iter().any(|stage| {
                    stage["step"]
                        .as_str()
                        .and_then(|id| steps.step(id))
                        .is_some_and(|step| step.downloads.iter().any(|dl| dl.id == download_id))
                })
            })
        }))
    }

    pub fn next_queued_job(&self) -> AppResult<Option<PendingJob>> {
        Ok(self.queued_job_window(1)?.pop())
    }

    pub fn queued_job_count(&self) -> AppResult<usize> {
        let count: i64 = self.connection.query_row(
            "SELECT COUNT(*) FROM jobs WHERE status='queued'",
            [],
            |row| row.get(0),
        )?;
        Ok(usize::try_from(count.max(0)).unwrap_or(0))
    }

    pub fn has_unfinished_jobs(&self) -> AppResult<bool> {
        let active: bool = self.connection.query_row(
            "SELECT EXISTS(SELECT 1 FROM jobs WHERE status IN ('queued','starting','running','cancelling'))",
            [],
            |row| row.get(0),
        )?;
        Ok(active)
    }

    pub fn job_media_id(&self, id: &str) -> AppResult<Option<String>> {
        Ok(self
            .connection
            .query_row("SELECT media_id FROM jobs WHERE id=?1", [id], |row| {
                row.get(0)
            })
            .optional()?)
    }

    pub fn job_media_name(&self, id: &str) -> AppResult<Option<String>> {
        Ok(self
            .connection
            .query_row(
                "SELECT media.name FROM jobs JOIN media ON media.id = jobs.media_id WHERE jobs.id=?1",
                [id],
                |row| row.get(0),
            )
            .optional()?)
    }

    pub fn active_job_tray_info(&self, id: &str) -> AppResult<Option<(String, String)>> {
        Ok(self
            .connection
            .query_row(
                "SELECT media.name, jobs.request_json FROM jobs JOIN media ON media.id = jobs.media_id WHERE jobs.id=?1",
                [id],
                |row| Ok((row.get(0)?, row.get(1)?)),
            )
            .optional()?)
    }

    /// The first queued jobs in queue order, for a photo batch.
    pub fn queued_job_window(&self, limit: usize) -> AppResult<Vec<PendingJob>> {
        let mut statement = self.connection.prepare(
            "SELECT id, request_json, chained_from FROM jobs WHERE status='queued' ORDER BY queue_position, rowid LIMIT ?1",
        )?;
        let rows = statement.query_map([i64::try_from(limit).unwrap_or(i64::MAX)], |row| {
            Ok(PendingJob {
                id: row.get(0)?,
                request_json: row.get(1)?,
                chained_from: row.get(2)?,
            })
        })?;
        Ok(rows.collect::<Result<Vec<_>, _>>()?)
    }

    pub(crate) fn reorder_waiting_jobs(
        &self,
        ids: &[String],
        dispatched: &[String],
    ) -> AppResult<Vec<String>> {
        self.durable(|| {
            let transaction = self.connection.unchecked_transaction()?;
            let slots = {
                let mut query = transaction.prepare(
                    "SELECT id, queue_position, chained_from FROM jobs WHERE status='queued' ORDER BY queue_position, rowid",
                )?;
                let rows = query.query_map([], |row| {
                    Ok((row.get::<_, String>(0)?, row.get::<_, i64>(1)?, row.get::<_, Option<String>>(2)?))
                })?;
                rows.collect::<rusqlite::Result<Vec<_>>>()?
            };
            let movable: Vec<_> = slots.iter().filter(|(id, ..)| !dispatched.contains(id)).collect();
            let positions: HashMap<_, _> = movable.iter().map(|(id, position, _)| (id, *position)).collect();
            let ids: Vec<_> = ids.iter().filter(|id| !dispatched.contains(id)).collect();
            let proposed: HashMap<_, _> = ids.iter().copied().zip(movable.iter().map(|slot| slot.1)).collect();
            if ids.len() != positions.len() || proposed.len() != ids.len()
                || !ids.iter().all(|id| positions.contains_key(id))
            {
                return Err(AppError::Validation("The waiting jobs changed. Refresh the queue and try again.".into()));
            }
            let position = |id: &String, original| proposed.get(id).copied().unwrap_or(original);
            let ordered: HashMap<_, _> = slots.iter().map(|(id, original, _)| (id, position(id, *original))).collect();
            if slots.iter().any(|(id, _, parent)| {
                parent.as_ref().and_then(|parent| ordered.get(parent)).is_some_and(|parent| *parent >= ordered[id])
            }) {
                return Err(AppError::Validation("An upscale must follow its edit.".into()));
            }
            {
                let mut update = transaction.prepare("UPDATE jobs SET queue_position=?2 WHERE id=?1 AND status='queued'")?;
                for id in &ids {
                    if positions[id] != proposed[id] {
                        update.execute(params![id, proposed[id]])?;
                    }
                }
            }
            transaction.commit()?;
            Ok(ids.into_iter().cloned().collect())
        })
    }

    pub(crate) fn remove_waiting_job(&self, id: &str) -> AppResult<bool> {
        self.durable(|| {
            let transaction = self.connection.unchecked_transaction()?;
            let removed =
                transaction.execute("DELETE FROM jobs WHERE id=?1 AND status='queued'", [id])? != 0;
            if removed {
                fail_waiting_children(&transaction, id)?;
            }
            transaction.commit()?;
            Ok(removed)
        })
    }

    pub(crate) fn completed_edit_for_upscale(
        &self,
        child_id: &str,
    ) -> AppResult<Option<(String, String)>> {
        Ok(self
            .connection
            .query_row(
                "SELECT edit.output_path, edit.request_json FROM jobs AS child
             JOIN jobs AS edit ON edit.id=child.chained_from AND edit.media_id=child.media_id
             WHERE child.id=?1 AND edit.status='completed'",
                [child_id],
                |row| Ok((row.get(0)?, row.get(1)?)),
            )
            .optional()?)
    }

    /// Queue a started batch photo again, marked to run on its own (`run_alone`);
    /// a photo that never started or already ended is left as it is.
    pub fn requeue_alone(&self, id: &str) -> AppResult<()> {
        self.durable(|| {
        let Some(request) = self
            .connection
            .query_row("SELECT request_json FROM jobs WHERE id=?1", [id], |row| {
                row.get::<_, String>(0)
            })
            .optional()?
        else {
            return Ok(());
        };
        let mut request: serde_json::Value = serde_json::from_str(&request)?;
        request["data"]["run_alone"] = true.into();
        self.connection.execute(
            "UPDATE jobs SET status='queued', progress=0, error='', request_json=?2, updated_at=?3 WHERE id=?1 AND status IN ('starting','running')",
            params![id, request.to_string(), now_millis()],
        )?;
        Ok(())
        })
    }

    /// A job that started is now stopping; one that never started stays as it is.
    #[cfg(test)]
    pub fn mark_cancelling(&self, id: &str) -> AppResult<()> {
        self.durable(|| {
        self.connection.execute(
            "UPDATE jobs SET status='cancelling', updated_at=?2 WHERE id=?1 AND status IN ('starting','running')",
            params![id, now_millis()],
        )?;
        Ok(())
        })
    }

    /// A job already dispatched to the engine (including a batch member) is now stopping.
    pub fn mark_batch_cancelling(
        &self,
        id: &str,
        skipped: crate::cancellation::SkipReason,
    ) -> AppResult<()> {
        self.durable(|| {
        self.connection.execute(
            "UPDATE jobs SET status='cancelling', updated_at=?2, error=CASE WHEN status='queued' THEN ?3 ELSE error END
             WHERE id=?1 AND status IN ('queued','starting','running')",
            params![id, now_millis(), skipped.sentence()],
        )?;
        Ok(())
        })
    }

    /// Whether the engine has not started the job yet. A batch photo that started before
    /// the one on screen is saving its result, which a stop lets finish.
    pub fn job_is_queued(&self, id: &str) -> AppResult<bool> {
        let status: Option<String> = self
            .connection
            .query_row("SELECT status FROM jobs WHERE id=?1", [id], |row| {
                row.get(0)
            })
            .optional()?;
        Ok(status.as_deref() == Some("queued"))
    }

    /// Whether the job has reached a final state, after which nothing may change it.
    pub fn job_has_ended(&self, id: &str) -> AppResult<bool> {
        let status: Option<String> = self
            .connection
            .query_row("SELECT status FROM jobs WHERE id=?1", [id], |row| {
                row.get(0)
            })
            .optional()?;
        Ok(status.is_some_and(|status| ENDED_STATES.contains(&status.as_str())))
    }

    /// A job that ended stays as it ended, and one that is being cancelled stays so
    /// when a late start message arrives.
    /// Replaces the request of a job that still waits: the tile picked at its turn (EQ H-6).
    pub fn set_queued_request(&self, id: &str, request_json: &str) -> AppResult<()> {
        self.connection.execute(
            "UPDATE jobs SET request_json=?2, updated_at=?3 WHERE id=?1 AND status='queued'",
            params![id, request_json, now_millis()],
        )?;
        Ok(())
    }

    pub fn set_job_status(&self, id: &str, status: &str) -> AppResult<()> {
        self.connection.execute(
            "UPDATE jobs SET status=?2, updated_at=?3 WHERE id=?1
             AND status NOT IN ('completed','failed','cancelled','interrupted')
             AND NOT (status='cancelling' AND ?2 IN ('starting','running'))",
            params![id, status, now_millis()],
        )?;
        Ok(())
    }

    pub fn job_for_cpu_retry(&self, id: &str) -> AppResult<Option<RetryJobSource>> {
        Ok(self
            .connection
            .query_row(
                "SELECT media_id, status, request_json, COALESCE(ui_json, ''), chained_from FROM jobs WHERE id=?1",
                [id],
                |row| {
                    Ok(RetryJobSource {
                        chained_from: row.get(4)?,
                        media_id: row.get(0)?,
                        status: row.get(1)?,
                        request_json: row.get(2)?,
                        ui_json: row.get(3)?,
                    })
                },
            )
            .optional()?)
    }

    /// Chained children of `parent_id` that failed solely because `parent_id` failed,
    /// unless a child of `parent_id` is still waiting or running.
    pub fn failed_chained_children(&self, parent_id: &str) -> AppResult<Vec<RetryJobSource>> {
        let has_waiting: bool = self.connection.query_row(
            "SELECT EXISTS(SELECT 1 FROM jobs WHERE chained_from=?1 AND status IN ('queued','starting','running'))",
            [parent_id],
            |row| row.get(0),
        )?;
        if has_waiting {
            return Ok(Vec::new());
        }
        let mut statement = self.connection.prepare(
            "SELECT media_id, status, request_json, COALESCE(ui_json, ''), chained_from
             FROM jobs
             WHERE chained_from=?1 AND status='failed' AND error=?2
             ORDER BY queue_position, rowid",
        )?;
        let children = statement
            .query_map(params![parent_id, EDIT_FAILED], |row| {
                Ok(RetryJobSource {
                    chained_from: row.get(4)?,
                    media_id: row.get(0)?,
                    status: row.get(1)?,
                    request_json: row.get(2)?,
                    ui_json: row.get(3)?,
                })
            })?
            .collect::<rusqlite::Result<Vec<_>>>()?;
        Ok(children)
    }

    /// The stored requests of a photo's jobs that still need the files they name: the failed
    /// ones (each can be retried on CPU) and the unfinished ones (queued, starting, running,
    /// cancelling, interrupted).
    pub fn retained_job_requests(&self, media_id: &str) -> AppResult<Vec<String>> {
        let mut statement = self.connection.prepare(
            "SELECT request_json FROM jobs WHERE media_id=?1
             AND status IN ('failed','queued','starting','running','cancelling','interrupted')",
        )?;
        let requests = statement
            .query_map([media_id], |row| row.get(0))?
            .collect::<Result<Vec<String>, _>>()?;
        Ok(requests)
    }

    pub fn update_job_progress(&self, id: &str, progress: f64) -> AppResult<()> {
        self.connection.execute(
            "UPDATE jobs SET status=CASE WHEN status='cancelling' THEN status ELSE 'running' END,
             progress=?2, updated_at=?3 WHERE id=?1
             AND status NOT IN ('completed','failed','cancelled','interrupted')",
            params![id, progress.clamp(0.0, 100.0), now_millis()],
        )?;
        Ok(())
    }

    pub fn finish_job(&self, id: &str, status: &str, output: &str, error: &str) -> AppResult<()> {
        self.finish_job_with_sha256(id, status, output, error, "")
    }

    pub fn finish_job_with_sha256(
        &self,
        id: &str,
        status: &str,
        output: &str,
        error: &str,
        sha256: &str,
    ) -> AppResult<()> {
        self.durable(|| {
        let progress = if status == "completed" { 100.0 } else { 0.0 };
        let valid_sha = if status == "completed"
            && sha256.len() == 64
            && sha256
                .bytes()
                .all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))
        {
            sha256
        } else {
            ""
        };
        in_atomic_unit(&self.connection, "finish_job", |conn| {
            let ended = conn.execute(
                "UPDATE jobs SET status=?2, progress=?3, output_path=?4,
                    error=CASE WHEN ?2='cancelled' AND status='cancelling' AND error IN (?8, ?9) THEN error ELSE ?5 END,
                    output_sha256=?6, updated_at=?7 WHERE id=?1
                 AND status NOT IN ('completed','failed','cancelled','interrupted')",
                params![id, status, progress, output, error, valid_sha, now_millis(),
                    crate::cancellation::SkipReason::User.sentence(),
                    crate::cancellation::SkipReason::Disk.sentence()],
            )?;
            if ended != 0 && matches!(status, "failed" | "cancelled" | "interrupted") {
                fail_waiting_children(conn, id)?;
            }
            Ok(())
        })
        })
    }

    /// The kept part of a stopped job: frames and seconds of a video, tiles of a photo.
    pub fn record_partial(&self, id: &str, partial: &serde_json::Value) -> AppResult<()> {
        self.durable(|| {
            self.connection.execute(
                "UPDATE jobs SET partial_json=?2 WHERE id=?1 AND status='completed'",
                params![id, partial.to_string()],
            )?;
            Ok(())
        })
    }

    pub fn record_job_duration(&self, id: &str, seconds: f64) -> AppResult<()> {
        self.durable(|| {
            if seconds.is_finite() && seconds > 0.0 {
                let changed = self.connection.execute(
                    "UPDATE jobs SET elapsed_seconds=?2 WHERE id=?1 AND status='completed'",
                    params![id, seconds],
                )?;
                if changed > 0 {
                    self.save_completed_job_speed(id, seconds)?;
                }
            }
            Ok(())
        })
    }

    fn save_completed_job_speed(&self, id: &str, seconds: f64) -> AppResult<()> {
        let found: Option<(String, u32, u32, i64, String, i64)> = self
            .connection
            .query_row(
                "SELECT jobs.request_json, media.width, media.height, media.frame_count, media.hdr_format, jobs.updated_at
                   FROM jobs JOIN media ON media.id = jobs.media_id
                  WHERE jobs.id = ?1 AND jobs.status = 'completed'",
                [id],
                |row| {
                    Ok((
                        row.get(0)?,
                        row.get(1)?,
                        row.get(2)?,
                        row.get(3)?,
                        row.get(4)?,
                        row.get(5)?,
                    ))
                },
            )
            .optional()?;
        let Some((request_json, width, height, frame_count, hdr_format, updated_at)) = found else {
            return Ok(());
        };
        let Some(scrubbed) = scrub_request_for_speed(&request_json) else {
            return Ok(());
        };
        self.connection.execute(
            "INSERT INTO saved_model_runs (job_id, request_json, width, height, frame_count, hdr_format, elapsed_seconds, created_at)
             VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8)
             ON CONFLICT(job_id) DO UPDATE SET elapsed_seconds = ?7",
            params![
                id,
                scrubbed,
                width,
                height,
                frame_count,
                hdr_format,
                seconds,
                updated_at
            ],
        )?;
        self.connection.execute(
            "DELETE FROM saved_model_runs WHERE id NOT IN
               (SELECT id FROM saved_model_runs ORDER BY created_at DESC, id DESC LIMIT 600)",
            [],
        )?;
        Ok(())
    }

    #[cfg(test)]
    pub fn cancel_queued_jobs(&self) -> AppResult<()> {
        self.stop_queued_jobs(crate::cancellation::SkipReason::User.sentence())
    }

    pub fn cancel_queued_jobs_except(&self, exclude: &[String]) -> AppResult<()> {
        self.stop_queued_jobs_except(crate::cancellation::SkipReason::User.sentence(), exclude)
    }

    /// End every queued job as cancelled with `reason`; finished ones are not touched.
    pub fn stop_queued_jobs(&self, reason: &str) -> AppResult<()> {
        self.durable(|| {
            self.connection.execute(
                "UPDATE jobs SET status='cancelled', error=?2, updated_at=?1 WHERE status='queued'",
                params![now_millis(), reason],
            )?;
            Ok(())
        })
    }

    /// End every queued job as cancelled with `reason`, leaving jobs in `exclude` open
    /// so the engine's terminal replies settle them cleanly.
    pub fn stop_queued_jobs_except(&self, reason: &str, exclude: &[String]) -> AppResult<()> {
        self.durable(|| {
        if exclude.is_empty() {
            return self.stop_queued_jobs(reason);
        }
        let now = now_millis();
        let transaction = self.connection.unchecked_transaction()?;
        let mut statement = transaction.prepare("SELECT id FROM jobs WHERE status='queued'")?;
        let queued: Vec<String> = statement
            .query_map([], |row| row.get(0))?
            .collect::<Result<Vec<_>, _>>()?;
        drop(statement);
        for id in queued {
            if !exclude.iter().any(|member| member == &id) {
                transaction.execute(
                    "UPDATE jobs SET status='cancelled', error=?2, updated_at=?1 WHERE id=?3 AND status='queued'",
                    params![now, reason, id],
                )?;
            }
        }
        transaction.commit()?;
        Ok(())
        })
    }

    pub fn interrupt_active_job(&self, id: &str, reason: &str) -> AppResult<()> {
        self.durable(|| {
            in_atomic_unit(&self.connection, "interrupt_active_job", |conn| {
                let interrupted = conn.execute(
                    "UPDATE jobs SET status='interrupted', error=?2, updated_at=?3 WHERE id=?1 AND status IN ('starting','running','cancelling')",
                    params![id, reason, now_millis()],
                )?;
                if interrupted != 0 {
                    fail_waiting_children(conn, id)?;
                }
                Ok(())
            })
        })
    }
}

fn fail_waiting_children(connection: &Connection, parent: &str) -> AppResult<()> {
    connection.execute(
        "UPDATE jobs SET status='failed', error=?2, updated_at=?3 WHERE chained_from=?1 AND status='queued'",
        params![parent, EDIT_FAILED, now_millis()],
    )?;
    Ok(())
}

fn estimate_from_runs(
    runs: &[crate::estimate::WorkRun],
    request: &str,
    media: &MediaItem,
) -> Option<f64> {
    let (key, units) = crate::queue_timing::work_profile(
        request,
        media.width,
        media.height,
        media.frame_count,
        &media.hdr_format,
    );
    if key.is_empty() || units <= 0.0 {
        return None;
    }
    let same: Vec<(f64, f64)> = runs
        .iter()
        .filter(|run| run.key == key)
        .map(|run| (run.units, run.seconds))
        .collect();
    crate::queue_timing::typical_seconds_per_unit(&same).map(|speed| speed * units)
}

/// What makes two requests the same job (EQ H-2): the request without its id, its output
/// names and the tile size, which depends on the memory free when it was queued or sent, and
/// with only the names of its reference copies.
/// Anything else (another instruction, seed, mask, model, scale or format) is another job.
fn same_job_key(request_json: &str) -> String {
    let Ok(mut request) = serde_json::from_str::<serde_json::Value>(request_json) else {
        return request_json.to_owned();
    };
    if let Some(data) = request
        .get_mut("data")
        .and_then(serde_json::Value::as_object_mut)
    {
        for key in [
            "job_id",
            "output_path",
            "output_video_path",
            "expected_output_dir_identity",
            "tile_size",
        ] {
            data.remove(key);
        }
        // Each Start copies its references into a folder of its own; the copy's name says
        // which image it is (`reference_copies::snapshot`).
        if let Some(references) = data
            .get_mut("reference_paths")
            .and_then(serde_json::Value::as_array_mut)
        {
            for reference in references.iter_mut() {
                let name = reference
                    .as_str()
                    .and_then(|path| std::path::Path::new(path).file_name())
                    .map(|name| name.to_string_lossy().into_owned());
                if let Some(name) = name {
                    *reference = serde_json::Value::String(name);
                }
            }
        }
    }
    request.to_string()
}

/// The refusal when a job is already in the queue, for an edit or for any other job.
fn already_queued_text(request_json: &str) -> &'static str {
    let edit = serde_json::from_str::<serde_json::Value>(request_json)
        .is_ok_and(|request| request["type"] == "edit_job_request");
    if edit {
        "This edit is already in the queue."
    } else {
        "This file is already in the queue with these settings."
    }
}

/// Where a saved job request writes its result: an image or edit output, or a video.
fn request_output(request: &serde_json::Value) -> Option<&str> {
    request["data"]["output_path"]
        .as_str()
        .or_else(|| request["data"]["output_video_path"].as_str())
        .filter(|path| !path.is_empty())
}

/// A stored image side as a `u32`; a value outside its range (a damaged row) is
/// clamped, so one row cannot make the whole media list fail.
/// The per-media history queries name the media index: with `jobs_history_idx` beside it,
/// SQLite (without statistics) may walk every job of every media for one media's page.
const MEDIA_COUNT_SQL: &str = "SELECT COUNT(*) FROM jobs INDEXED BY jobs_media_results_idx WHERE media_id=?1 AND hidden=0 AND status IN ('completed','failed','cancelled','interrupted')";
const MEDIA_COMPLETED_SQL: &str = "SELECT id, output_path, request_json FROM jobs INDEXED BY jobs_media_results_idx WHERE media_id=?1 AND hidden=0 AND status='completed' ORDER BY updated_at DESC, rowid DESC";

/// The page query of `list_media_results`.
fn media_page_sql() -> String {
    format!(
        "SELECT {} FROM jobs INDEXED BY jobs_media_results_idx LEFT JOIN media ON media.id = jobs.media_id WHERE jobs.media_id=?1 AND jobs.hidden=0 AND jobs.status IN ('completed','failed','cancelled','interrupted')
           AND (?2 IS NULL OR (jobs.updated_at, jobs.rowid) < (SELECT updated_at, rowid FROM jobs WHERE id=?2 AND media_id=?1))
         ORDER BY jobs.updated_at DESC, jobs.rowid DESC LIMIT ?3",
        crate::results::SUMMARY_COLUMNS
    )
}

/// The query behind `list_all_media_results` (a function so a test can ask SQLite for its plan).
fn all_results_sql() -> String {
    format!(
        "SELECT {}, jobs.media_id FROM {} WHERE jobs.hidden=0 AND jobs.status IN ('completed','failed','cancelled','interrupted') ORDER BY jobs.updated_at DESC, jobs.rowid DESC",
        crate::results::SUMMARY_COLUMNS,
        crate::results::SUMMARY_FROM
    )
}

fn side(stored: i64) -> u32 {
    u32::try_from(stored.max(0)).unwrap_or(u32::MAX)
}

fn media_scan_choice(media: &MediaItem) -> Option<String> {
    if media.kind != "video" {
        return None;
    }
    let scan = media
        .own_settings
        .as_ref()?
        .step_stages
        .iter()
        .find(|stage| stage.step == "deinterlace")?;
    let param = |key| scan.params.as_ref()?.get(key)?.as_str();
    let mode = param("mode")
        .filter(|mode| matches!(*mode, "field" | "film" | "detect"))
        .unwrap_or("frame");
    let parity = param("parity")
        .filter(|parity| matches!(*parity, "tff" | "bff"))
        .unwrap_or("auto");
    if matches!(mode, "film" | "detect") && parity != "auto" {
        return None;
    }
    Some(format!("{mode}:{parity}"))
}

fn media_from_row(row: &rusqlite::Row<'_>) -> rusqlite::Result<MediaItem> {
    Ok(MediaItem {
        id: row.get(0)?,
        path: row.get(1)?,
        name: row.get(2)?,
        kind: row.get(3)?,
        width: side(row.get(4)?),
        height: side(row.get(5)?),
        frame_count: u64::try_from(row.get::<_, i64>(6)?).unwrap_or_default(),
        fps: row.get(7)?,
        duration_seconds: row.get(8)?,
        preview_data_url: row.get(9)?,
        thumbnail_data_url: row.get(30)?,
        probe_status: row.get(10)?,
        error: row.get(11)?,
        selected: row.get::<_, i64>(12)? != 0,
        hdr_format: row.get(13)?,
        audio_warning: row.get(14)?,
        has_audio: row.get::<_, i64>(15)? != 0,
        field_order: row.get(16)?,
        // The window counts every mark Dust & scratches will fill, the engine's finds and the
        // person's strokes alike; `repair_found` is the part the engine found.
        repair_found: u32::try_from(row.get::<_, i64>(23)?).unwrap_or_default(),
        repair_marks: u32::try_from(row.get::<_, i64>(17)?)
            .unwrap_or_default()
            .saturating_add(u32::try_from(row.get::<_, i64>(23)?).unwrap_or_default()),
        repair_rev: u32::try_from(row.get::<_, i64>(18)?).unwrap_or_default(),
        remove_marks: u32::try_from(row.get::<_, i64>(19)?).unwrap_or_default(),
        remove_rev: u32::try_from(row.get::<_, i64>(20)?).unwrap_or_default(),
        image_sequence: row.get(21)?,
        sequence_fps: row.get(22)?,
        beside_folder: row.get(24)?,
        source_format: row.get(25)?,
        bits: row
            .get::<_, Option<i64>>(26)?
            .and_then(|value| u8::try_from(value).ok()),
        raw_cfa: row.get(27)?,
        fits: row
            .get::<_, Option<String>>(28)?
            .and_then(|raw| serde_json::from_str(&raw).ok()),
        remove_generative: {
            let share: f64 = row.get(29)?;
            (share > crate::repair_mask::REMOVE_GENERATIVE_LIMIT).then_some(
                crate::types::RemoveGenerativeLimit {
                    share,
                    limit: crate::repair_mask::REMOVE_GENERATIVE_LIMIT,
                },
            )
        },
        step_areas: Default::default(),
        own_settings: None,
        skip_reason: None,
        scan: None,
        proxy: None,
        probe_error_code: row.get(31)?,
    })
}

/// Whether `table` has a column of that name.
fn has_column(connection: &Connection, table: &str, column: &str) -> AppResult<bool> {
    Ok(connection.query_row(
        "SELECT EXISTS(SELECT 1 FROM pragma_table_info(?1) WHERE name=?2)",
        [table, column],
        |row| row.get(0),
    )?)
}

fn table_columns(
    connection: &Connection,
    table: &str,
) -> AppResult<std::collections::HashSet<String>> {
    let mut statement =
        connection.prepare(&format!("SELECT name FROM pragma_table_info('{table}')"))?;
    let rows = statement
        .query_map([], |row| row.get::<_, String>(0))?
        .collect::<Result<std::collections::HashSet<_>, _>>()?;
    Ok(rows)
}

fn in_atomic_unit<T>(
    connection: &Connection,
    savepoint: &str,
    body: impl FnOnce(&Connection) -> AppResult<T>,
) -> AppResult<T> {
    if connection.is_autocommit() {
        let transaction = connection.unchecked_transaction()?;
        let value = body(&transaction)?;
        transaction.commit()?;
        Ok(value)
    } else {
        connection.execute_batch(&format!("SAVEPOINT {savepoint}"))?;
        match body(connection) {
            Ok(value) => {
                connection.execute_batch(&format!("RELEASE SAVEPOINT {savepoint}"))?;
                Ok(value)
            }
            Err(error) => {
                let _ = connection.execute_batch(&format!(
                    "ROLLBACK TO SAVEPOINT {savepoint}; RELEASE SAVEPOINT {savepoint}"
                ));
                Err(error)
            }
        }
    }
}

/// Older (test) builds kept the paint of Dust & scratches and of Remove objects in three columns
/// each on the media table. Copies every photo's paint to `step_paint` with strokes, mark count
/// and revision as they were (the revision names the mask file), and leaves the old columns where
/// they are, so a build that still reads them keeps working. A photo that already has a row keeps
/// it: paint made in an older build after this copy is not carried over, and the copy never
/// overwrites newer paint. All or nothing; a database without the columns is left alone.
fn copy_paint_to_step_paint(connection: &Connection) -> AppResult<()> {
    let steps: Vec<&str> = ["repair", "remove"]
        .into_iter()
        .filter(|step| {
            ["strokes", "marks", "rev"].iter().any(|part| {
                has_column(connection, "media", &format!("{step}_{part}")).unwrap_or(false)
            })
        })
        .collect();
    if steps.is_empty() {
        return Ok(());
    }
    in_atomic_unit(connection, "copy_paint_to_step_paint", |conn| {
        for step in steps {
            let column = |part: &str, empty: &str| -> AppResult<String> {
                let name = format!("{step}_{part}");
                Ok(if has_column(conn, "media", &name)? {
                    format!("COALESCE({name}, {empty})")
                } else {
                    empty.to_owned()
                })
            };
            let (strokes, marks, rev) = (
                column("strokes", "''")?,
                column("marks", "0")?,
                column("rev", "0")?,
            );
            conn.execute(
                &format!(
                    "INSERT INTO step_paint (media_id, step, strokes, marks, rev)
                     SELECT id, '{step}', {strokes}, {marks}, {rev} FROM media
                     WHERE {strokes} != '' OR {marks} > 0 OR {rev} > 0
                     ON CONFLICT(media_id, step) DO NOTHING"
                ),
                [],
            )?;
        }
        Ok(())
    })
}

/// A failure that says the file's content is unusable, as opposed to the file being
/// busy, read-only or out of reach.
fn is_damage(error: &AppError) -> bool {
    let AppError::Database(
        rusqlite::Error::SqliteFailure(failure, _)
        | rusqlite::Error::SqlInputError { error: failure, .. },
    ) = error
    else {
        return false;
    };
    matches!(
        failure.code,
        rusqlite::ErrorCode::NotADatabase
            | rusqlite::ErrorCode::DatabaseCorrupt
            | rusqlite::ErrorCode::Unknown
    )
}

/// Rename the queue and its journal files to `<name>.damaged-<time>.<extension>`
/// beside it, and drop the oldest such copies beyond `KEPT_DAMAGED_FILES`.
fn set_aside(path: &Path) -> AppResult<PathBuf> {
    let name = path
        .file_name()
        .map(|name| name.to_string_lossy().into_owned())
        .ok_or_else(|| AppError::Config("the queue file has no name".into()))?;
    let (stem, extension) = match name.rsplit_once('.') {
        Some((stem, extension)) => (stem.to_owned(), format!(".{extension}")),
        None => (name.clone(), String::new()),
    };
    let moved_name = |millis: i64| format!("{stem}.damaged-{millis}{extension}");
    let directory = path.parent().unwrap_or(Path::new("."));
    let mut millis = now_millis();
    while directory.join(moved_name(millis)).exists() {
        millis += 1;
    }
    let moved = directory.join(moved_name(millis));
    std::fs::rename(path, &moved)?;
    for suffix in ["-wal", "-shm"] {
        let journal = directory.join(format!("{name}{suffix}"));
        if journal.exists() {
            std::fs::rename(
                journal,
                directory.join(format!("{}{suffix}", moved_name(millis))),
            )?;
        }
    }
    let mut copies: Vec<(i64, PathBuf)> = std::fs::read_dir(directory)?
        .filter_map(|entry| {
            let file = entry.ok()?.file_name().to_string_lossy().into_owned();
            let time = file
                .strip_prefix(&format!("{stem}.damaged-"))?
                .strip_suffix(extension.as_str())?
                .parse::<i64>()
                .ok()?;
            Some((time, directory.join(file)))
        })
        .collect();
    copies.sort();
    let surplus = copies.len().saturating_sub(KEPT_DAMAGED_FILES);
    for (_, old) in copies.into_iter().take(surplus) {
        let _ = std::fs::remove_file(&old);
        for suffix in ["-wal", "-shm"] {
            let _ = std::fs::remove_file(format!("{}{suffix}", old.display()));
        }
    }
    Ok(moved)
}

/// What the host and the window say when a running picture is asked to be removed.
pub const CANNOT_REMOVE_RUNNING: &str =
    "Cannot remove while it is running. Cancel the run instead.";

pub(crate) fn now_millis() -> i64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_millis()
        .try_into()
        .unwrap_or(i64::MAX)
}

fn scrub_request_for_speed(request_json: &str) -> Option<String> {
    let mut request: serde_json::Value = serde_json::from_str(request_json).ok()?;
    let data = request.get_mut("data")?.as_object_mut()?;
    for private_key in [
        "job_id",
        "image_path",
        "video_path",
        "output_path",
        "output_video_path",
        "scratch_directory",
        "temporary_directory",
        "output_temporary_directory",
        "expected_output_dir_identity",
        "expected_scratch_dir_identity",
        "expected_source_file_identity",
        "prompt",
        "negative_prompt",
        "bundle_dir",
    ] {
        data.remove(private_key);
    }
    for path_key in ["model_path", "face_model_path"] {
        if data
            .get(path_key)
            .and_then(serde_json::Value::as_str)
            .is_some_and(|text| !text.is_empty())
        {
            data.insert(path_key.into(), serde_json::Value::String("_".into()));
        }
    }
    if let Some(stages) = data
        .get_mut("stages")
        .and_then(serde_json::Value::as_array_mut)
    {
        for stage in stages
            .iter_mut()
            .filter_map(serde_json::Value::as_object_mut)
        {
            stage.remove("mask_path");
            if stage
                .get("model_path")
                .and_then(serde_json::Value::as_str)
                .is_some_and(|text| !text.is_empty())
            {
                stage.insert("model_path".into(), serde_json::Value::String("_".into()));
            }
        }
    }
    serde_json::to_string(&request).ok()
}

fn backfill_saved_model_runs(connection: &Connection) -> AppResult<()> {
    let mut statement = connection.prepare(
        "SELECT jobs.id, jobs.request_json, media.width, media.height, media.frame_count, media.hdr_format, jobs.elapsed_seconds, jobs.updated_at
           FROM jobs JOIN media ON media.id = jobs.media_id
          WHERE jobs.status = 'completed' AND jobs.elapsed_seconds > 0
            AND NOT EXISTS(SELECT 1 FROM saved_model_runs WHERE job_id = jobs.id)
          ORDER BY jobs.updated_at ASC, jobs.rowid ASC LIMIT 600",
    )?;
    let rows = statement
        .query_map([], |row| {
            Ok((
                row.get::<_, String>(0)?,
                row.get::<_, String>(1)?,
                row.get::<_, u32>(2)?,
                row.get::<_, u32>(3)?,
                row.get::<_, i64>(4)?,
                row.get::<_, String>(5)?,
                row.get::<_, f64>(6)?,
                row.get::<_, i64>(7)?,
            ))
        })?
        .collect::<Result<Vec<_>, _>>()?;
    drop(statement);
    for (id, request_json, width, height, frame_count, hdr_format, seconds, updated_at) in rows {
        if let Some(scrubbed) = scrub_request_for_speed(&request_json) {
            connection.execute(
                "INSERT OR IGNORE INTO saved_model_runs (job_id, request_json, width, height, frame_count, hdr_format, elapsed_seconds, created_at)
                 VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8)",
                params![id, scrubbed, width, height, frame_count, hdr_format, seconds, updated_at],
            )?;
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests;

#[cfg(test)]
mod interrupt_chain_tests {
    use super::*;

    fn status_and_error(db: &Database, id: &str) -> (String, String) {
        db.connection
            .query_row(
                "SELECT status, error FROM jobs WHERE id = ?1",
                [id],
                |row| Ok((row.get(0)?, row.get(1)?)),
            )
            .unwrap()
    }

    #[test]
    fn interrupt_active_job_and_interrupt_stale_jobs_fail_waiting_chained_children() {
        let dir = tempfile::tempdir().unwrap();
        let db_path = dir.path().join("queue.db");
        {
            let db = Database::open(&db_path).unwrap();
            db.insert_media("m1", "/tmp/m1.png", "m1.png", "image")
                .unwrap();

            db.admit_jobs(|_| {
                Ok(vec![
                    NewJob {
                        id: "edit-1".into(),
                        media_id: "m1".into(),
                        request_json: r#"{"type":"edit_job_request","data":{"job_id":"edit-1","seed":1,"output_path":"/out/e1.png"}}"#.into(),
                        ui_json: String::new(),
                        chained_from: None,
                    },
                    NewJob {
                        id: "up-1".into(),
                        media_id: "m1".into(),
                        request_json: r#"{"type":"job_request","data":{"job_id":"up-1","output_scale":2,"image_path":"/out/e1.png","output_path":"/out/u1.png"}}"#.into(),
                        ui_json: String::new(),
                        chained_from: Some("edit-1".into()),
                    },
                    NewJob {
                        id: "edit-2".into(),
                        media_id: "m1".into(),
                        request_json: r#"{"type":"edit_job_request","data":{"job_id":"edit-2","seed":2,"output_path":"/out/e2.png"}}"#.into(),
                        ui_json: String::new(),
                        chained_from: None,
                    },
                    NewJob {
                        id: "up-2".into(),
                        media_id: "m1".into(),
                        request_json: r#"{"type":"job_request","data":{"job_id":"up-2","output_scale":3,"image_path":"/out/e2.png","output_path":"/out/u2.png"}}"#.into(),
                        ui_json: String::new(),
                        chained_from: Some("edit-2".into()),
                    },
                    NewJob {
                        id: "edit-3".into(),
                        media_id: "m1".into(),
                        request_json: r#"{"type":"edit_job_request","data":{"job_id":"edit-3","seed":3,"output_path":"/out/e3.png"}}"#.into(),
                        ui_json: String::new(),
                        chained_from: None,
                    },
                    NewJob {
                        id: "up-3".into(),
                        media_id: "m1".into(),
                        request_json: r#"{"type":"job_request","data":{"job_id":"up-3","output_scale":4,"image_path":"/out/e3.png","output_path":"/out/u3.png"}}"#.into(),
                        ui_json: String::new(),
                        chained_from: Some("edit-3".into()),
                    },
                ])
            })
            .unwrap();

            // 1. Live worker crash -> interrupt_active_job must fail up-1 immediately.
            db.set_job_status("edit-1", "running").unwrap();
            db.interrupt_active_job("edit-1", "Worker process exited")
                .unwrap();
            assert_eq!(
                status_and_error(&db, "edit-1"),
                ("interrupted".into(), "Worker process exited".into())
            );
            assert_eq!(
                status_and_error(&db, "up-1"),
                ("failed".into(), EDIT_FAILED.into())
            );

            // 2. Host crash leaves edit-2 'running' and edit-3 already 'interrupted' with
            // waiting chained children up-2 and up-3.
            db.set_job_status("edit-2", "running").unwrap();
            db.connection
                .execute("UPDATE jobs SET status='interrupted' WHERE id='edit-3'", [])
                .unwrap();
        }

        let reopened = Database::open(&db_path).unwrap();
        assert_eq!(status_and_error(&reopened, "edit-2").0, "interrupted");
        assert_eq!(
            status_and_error(&reopened, "up-2"),
            ("failed".into(), EDIT_FAILED.into())
        );
        assert_eq!(
            status_and_error(&reopened, "up-3"),
            ("failed".into(), EDIT_FAILED.into())
        );
    }
}
