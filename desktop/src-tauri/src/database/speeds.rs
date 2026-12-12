use super::*;
use crate::{
    speeds::{
        backend_for_device, model_digest, MeasuredSource, Sample, SampleWindow, SpeedKey,
        SpeedPoint,
    },
    types::{BenchmarkResult, CatalogManifest},
};

pub(super) fn create_tables(connection: &Connection) -> AppResult<()> {
    connection.execute_batch(
        "CREATE TABLE IF NOT EXISTS speeds (
            model_id TEXT NOT NULL, model_sha256 TEXT NOT NULL,
            device TEXT NOT NULL, backend TEXT NOT NULL, precision TEXT NOT NULL,
            tile INTEGER NOT NULL, halo INTEGER NOT NULL, unit TEXT NOT NULL, source TEXT NOT NULL,
            seconds REAL NOT NULL, samples INTEGER NOT NULL, spread REAL NOT NULL,
            measured_at INTEGER NOT NULL, context TEXT NOT NULL, load_seconds REAL,
            window_json TEXT NOT NULL,
            PRIMARY KEY (model_id, model_sha256, device, backend, precision, tile, halo, unit, source)
        );
        CREATE TABLE IF NOT EXISTS speed_migrations (name TEXT PRIMARY KEY);",
    )?;
    Ok(())
}

impl Database {
    pub fn record_speed(&self, sample: &Sample) -> AppResult<()> {
        let transaction = self.connection.unchecked_transaction()?;
        record(&transaction, sample, false)?;
        transaction.commit()?;
        Ok(())
    }

    pub fn record_speeds(&self, samples: impl IntoIterator<Item = Sample>) -> AppResult<()> {
        let transaction = self.connection.unchecked_transaction()?;
        for sample in samples {
            record(&transaction, &sample, false)?;
        }
        transaction.commit()?;
        Ok(())
    }

    pub fn speed_rows(&self) -> AppResult<Vec<crate::speeds::SpeedRow>> {
        let mut statement = self.connection.prepare(
            "SELECT model_id, model_sha256, device, backend, precision, tile, halo, unit,
                    source, seconds, samples, spread, measured_at, context, load_seconds
               FROM speeds ORDER BY measured_at DESC, model_id, device, backend, precision, tile, halo, unit, source",
        )?;
        let rows = statement.query_map([], |row| {
            let context: String = row.get(13)?;
            let source: String = row.get(8)?;
            Ok(crate::speeds::SpeedRow {
                key: SpeedKey {
                    model_id: row.get(0)?,
                    model_sha256: row.get(1)?,
                    device: row.get(2)?,
                    backend: row.get(3)?,
                    precision: row.get(4)?,
                    tile: row.get(5)?,
                    halo: row.get(6)?,
                    unit: row.get(7)?,
                },
                source: match source.as_str() {
                    "job" => MeasuredSource::Job,
                    "probe" => MeasuredSource::Probe,
                    "benchmark" => MeasuredSource::Benchmark,
                    _ => return Err(rusqlite::Error::InvalidQuery),
                },
                seconds: row.get(9)?,
                samples: row.get::<_, u32>(10)? as usize,
                spread: row.get(11)?,
                measured_at: row.get::<_, i64>(12)?.max(0) as u64,
                context: serde_json::from_str(&context).unwrap_or_default(),
                load_seconds: row.get(14)?,
            })
        })?;
        Ok(rows.collect::<Result<Vec<_>, _>>()?)
    }

    pub fn seed_speeds(
        &self,
        catalog: &CatalogManifest,
        benchmark: Option<&BenchmarkResult>,
    ) -> AppResult<()> {
        let transaction = self.connection.unchecked_transaction()?;
        if transaction.execute(
            "INSERT OR IGNORE INTO speed_migrations VALUES ('0.8.0')",
            [],
        )? == 0
        {
            return Ok(());
        }
        {
            let mut statement = transaction.prepare(
                "SELECT profile_key, speeds_json FROM saved_engine_speeds ORDER BY updated_at DESC, profile_key",
            )?;
            let profiles = statement.query_map([], |row| {
                Ok((row.get::<_, String>(0)?, row.get::<_, String>(1)?))
            })?;
            for profile in profiles {
                let (profile, raw) = profile?;
                let Some((device, settings)) = profile.split_once('|') else {
                    continue;
                };
                let Some((precision, _)) = settings.split_once('|') else {
                    continue;
                };
                let Ok(entries) = serde_json::from_str::<Vec<serde_json::Value>>(&raw) else {
                    continue;
                };
                for entry in entries {
                    let (Some(id), Some(backend), Some(seconds), Some(updated)) = (
                        entry["model_id"].as_str(),
                        entry["backend"].as_str(),
                        entry["seconds"].as_f64(),
                        entry["updated"].as_f64(),
                    ) else {
                        continue;
                    };
                    let Some(model_sha256) = model_digest(catalog, id) else {
                        continue;
                    };
                    // The legacy bundle cache has no tile count, and BiRefNet was mislabeled per MP.
                    let unit = match entry["unit"].as_str() {
                        Some("run") => "run",
                        Some("megapixel") if id == "birefnet_general" => "run",
                        Some("megapixel") if !id.starts_with("kandinsky") => "out_mp",
                        _ => continue,
                    };
                    record(
                        &transaction,
                        &Sample {
                            key: SpeedKey {
                                model_id: id.into(),
                                model_sha256,
                                device: device.into(),
                                backend: backend.into(),
                                precision: precision.into(),
                                tile: 0,
                                halo: 0,
                                unit: unit.into(),
                            },
                            point: SpeedPoint {
                                seconds,
                                measured_at: updated as u64,
                                ..Default::default()
                            },
                            source: MeasuredSource::Job,
                        },
                        true,
                    )?;
                }
            }
        }
        if let Some(benchmark) = benchmark.filter(|row| row.is_v3()) {
            for row in &benchmark.device_results {
                let (Some(id), Some(seconds)) = (row.model_id.as_deref(), row.seconds_per_input_mp)
                else {
                    continue;
                };
                if row.status.as_deref().is_some_and(|status| status != "ok")
                    || row.matched_cpu == Some(false)
                {
                    continue;
                }
                let Some(model) = catalog
                    .models
                    .iter()
                    .find(|model| model.model_id == id && !model.sha256.is_empty())
                else {
                    continue;
                };
                let at = if row.completed_at_unix > 0 {
                    row.completed_at_unix
                } else {
                    benchmark.completed_at_unix
                };
                record(
                    &transaction,
                    &Sample {
                        key: SpeedKey {
                            model_id: id.into(),
                            model_sha256: model.sha256.clone(),
                            device: row.device.clone(),
                            backend: backend_for_device(&row.device).into(),
                            precision: "fp32".into(),
                            tile: 256,
                            halo: 0,
                            unit: "out_mp".into(),
                        },
                        point: SpeedPoint {
                            seconds: seconds / f64::from(model.native_scale.max(1)).powi(2),
                            measured_at: at,
                            spread: row
                                .cv_percent
                                .filter(|cv| cv.is_finite() && *cv >= 0.0)
                                .unwrap_or_default()
                                / 100.0,
                            ..Default::default()
                        },
                        source: MeasuredSource::Benchmark,
                    },
                    true,
                )?;
            }
        }
        transaction.commit()?;
        Ok(())
    }

    pub fn forget_speeds(&self) -> AppResult<()> {
        self.connection.execute("DELETE FROM speeds", [])?;
        Ok(())
    }
}

fn record(connection: &Connection, sample: &Sample, seed: bool) -> AppResult<()> {
    let Sample { key, point, source } = sample;
    if !point.seconds.is_finite()
        || point.seconds <= 0.0
        || key.model_id.is_empty()
        || key.model_sha256.is_empty()
        || key.device.is_empty()
        || key.backend.is_empty()
        || !matches!(
            key.unit.as_str(),
            "out_mp" | "run" | "tile1024_x1" | "tile1024_x2" | "tile1024_x4" | "frame" | "edit"
        )
    {
        return Ok(());
    }
    let id = params![
        key.model_id,
        key.model_sha256,
        key.device,
        key.backend,
        key.precision,
        key.tile,
        key.halo,
        key.unit,
        source.as_str()
    ];
    let previous: Option<String> = connection
        .query_row(
            "SELECT window_json FROM speeds WHERE model_id=?1 AND model_sha256=?2 AND device=?3
            AND backend=?4 AND precision=?5 AND tile=?6 AND halo=?7 AND unit=?8 AND source=?9",
            id,
            |row| row.get(0),
        )
        .optional()?;
    let mut window: SampleWindow = previous
        .as_deref()
        .map(serde_json::from_str)
        .transpose()?
        .unwrap_or_default();
    if seed && previous.is_some() {
        let row = window.row(key.clone(), *source);
        if row.measured_at >= point.measured_at {
            return Ok(());
        }
        window = SampleWindow::default();
    }
    window.add(point.clone());
    let row = window.row(key.clone(), *source);
    connection.execute(
        "INSERT INTO speeds VALUES (?1,?2,?3,?4,?5,?6,?7,?8,?9,?10,?11,?12,?13,?14,?15,?16)
         ON CONFLICT DO UPDATE SET seconds=excluded.seconds, samples=excluded.samples, spread=excluded.spread,
            measured_at=excluded.measured_at, context=excluded.context, load_seconds=excluded.load_seconds,
            window_json=excluded.window_json",
        params![key.model_id, key.model_sha256, key.device, key.backend, key.precision, key.tile, key.halo, key.unit,
            row.source.as_str(), row.seconds, row.samples as i64, row.spread, row.measured_at.min(i64::MAX as u64) as i64,
            serde_json::to_string(&row.context)?, row.load_seconds, serde_json::to_string(&window)?],
    )?;
    Ok(())
}
