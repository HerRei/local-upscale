use serde_json::{json, Value};

/// Compare only immutable job configurations. Current inspector settings do
/// not describe jobs that were already queued with another model or device.
pub fn work_profile(
    request: &str,
    width: u32,
    height: u32,
    frames: u64,
    hdr: &str,
) -> (String, f64) {
    let Ok(message) = serde_json::from_str::<Value>(request) else {
        return (String::new(), 0.0);
    };
    work_profile_of(message, width, height, frames, hdr)
}

/// `work_profile` for a request that is already parsed (the caller needs the parse for more).
pub fn work_profile_of(
    mut message: Value,
    width: u32,
    height: u32,
    frames: u64,
    hdr: &str,
) -> (String, f64) {
    // Editing has denoising steps and bounded output dimensions, not the source
    // image's restoration tiles: its work is one edit of the model, speed, steps, output
    // size and Expert settings on this device, and never borrows a restoration job's tile
    // estimate.
    if message["type"] == "edit_job_request" {
        return edit_profile(&message, width, height);
    }
    let video = message["type"] == "video_job_request";
    let Some(data) = message.get_mut("data").and_then(Value::as_object_mut) else {
        return (String::new(), 0.0);
    };
    if width == 0 || height == 0 {
        return (String::new(), 0.0);
    }
    // A target size has no output scale: the work is that of the mode the engine runs for this
    // photo (no model at all when it is only resized).
    let mut resized_only = false;
    if !video {
        let plan = serde_json::from_value::<crate::target_size::TargetBox>(
            data.get("target_size").cloned().unwrap_or(Value::Null),
        )
        .ok()
        .and_then(|target| target.plan(width, height).ok());
        if let Some(plan) = plan {
            data.remove("target_size");
            data.remove("output_ppi");
            data.insert("output_scale".into(), json!(plan.model_scale));
            resized_only = plan.resample_only;
        }
    }
    let tile = data
        .get("tile_size")
        .and_then(Value::as_u64)
        .unwrap_or(256)
        .max(1) as f64;
    let temporal = video
        && data
            .get("model_kind")
            .and_then(Value::as_str)
            .is_some_and(|kind| kind != "spandrel_image");
    let output_scale_one = data.get("output_scale").and_then(Value::as_u64) == Some(1);
    // Kandinsky ImageSR runs its own 1024 px tiles at x1, x2 or x4, whatever the tile setting.
    // (A photo that is only resized runs no model, not even one with a mode at the same size.)
    let photo_bundle = (!video && !resized_only)
        .then(|| photo_bundle_factor(data, None))
        .flatten();
    // Recover and Steppe count output megapixels rather than Kandinsky's 1024 px tiles.
    let recover = (!video && !resized_only)
        .then(|| recover_factor(data, None).or_else(|| steppe_factor(data, None)))
        .flatten();
    let skipped_upscale_stage = output_scale_one
        && photo_bundle.is_none()
        && recover.is_none()
        && data
            .get("stages")
            .and_then(Value::as_array)
            .is_some_and(|stages| stages.iter().any(|stage| stage["kind"] == "upscale"));
    let skipped_temporal_1x = temporal
        && output_scale_one
        && data.get("target_resolution").and_then(Value::as_u64) == Some(0);
    if skipped_upscale_stage || skipped_temporal_1x {
        data.insert("model_path".into(), json!(""));
        data.remove("face_model_path");
        data.remove("face_fidelity");
        data.remove("video_model_id");
        data.remove("bundle_dir");
        data.insert("model_kind".into(), json!("spandrel_image"));
        if let Some(stages) = data.get_mut("stages").and_then(Value::as_array_mut) {
            stages.retain(|stage| {
                !matches!(stage["kind"].as_str(), Some("upscale" | "face_restore"))
            });
        }
    }
    let temporal = !skipped_temporal_1x && temporal;
    let empty_model_path = data
        .get("model_path")
        .and_then(Value::as_str)
        .is_some_and(str::is_empty);
    let has_stages = data
        .get("stages")
        .and_then(Value::as_array)
        .is_some_and(|stages| !stages.is_empty());
    // A 1× job with no fix or restore models runs no SR tiles; don't borrow tile estimates.
    if !temporal && output_scale_one && empty_model_path && !has_stages {
        return (String::new(), 0.0);
    }
    let start = data
        .get("start_frame")
        .and_then(Value::as_u64)
        .unwrap_or(0)
        .min(frames);
    // The engine's end frame is the last frame of the range, so it counts itself.
    let end = data
        .get("end_frame")
        .and_then(Value::as_u64)
        .map_or(frames, |last| last.saturating_add(1))
        .min(frames);
    let count = if video {
        end.saturating_sub(start) as f64
    } else {
        1.0
    };
    if count <= 0.0 {
        return (String::new(), 0.0);
    }
    let dereflect = !video
        && data
            .get("stages")
            .and_then(Value::as_array)
            .is_some_and(|stages| stages.iter().any(|stage| stage["step"] == "dereflect"));
    let units = if temporal {
        // Temporal memory plans depend on both input and output shape. Do not
        // extrapolate a small clip's speed to an unmeasured 4K configuration.
        data.insert("input_shape".into(), json!([width, height]));
        count
    } else if let Some(factor) = recover {
        data.remove("tile_size");
        data.remove("halo");
        f64::from(width) * f64::from(height) * f64::from(factor).powi(2) / 1e6
    } else if let Some(factor) = photo_bundle {
        // Its own tiles, so the tile and halo settings are no part of the work.
        data.remove("tile_size");
        data.remove("halo");
        photo_bundle_tiles(width, height, factor) as f64
    } else if dereflect {
        // Reflections' tiles take most of such a job, and their number follows the photo's
        // shape, not the upscaler's tile size.
        f64::from(crate::dereflect::dereflect_tiles(width, height))
    } else {
        (f64::from(width) / tile).ceil() * (f64::from(height) / tile).ceil() * count
    };
    // A painted photo's mask is its own file: the same plan on another photo is the same work.
    // Low light's strength is applied after its analysis and costs the same at every value.
    if let Some(stages) = data.get_mut("stages").and_then(Value::as_array_mut) {
        for stage in stages.iter_mut().filter_map(Value::as_object_mut) {
            stage.remove("mask_path");
            // Kandinsky ImageSR's creativity picks the timestep of its one step: the same work.
            let emptied = stage
                .get_mut("params")
                .and_then(Value::as_object_mut)
                .is_some_and(|params| {
                    params.remove(crate::commands::LOWLIGHT_STRENGTH_PARAM);
                    params.remove(crate::commands::CREATIVITY_PARAM);
                    params.is_empty()
                });
            if emptied {
                stage.remove("params");
            }
        }
    }
    for field in [
        "job_id",
        "image_path",
        "video_path",
        "output_path",
        "output_video_path",
        "scratch_directory",
        "temporary_directory",
        "output_temporary_directory",
        "start_frame",
        "end_frame",
        // Which file and folders a job pins (EQ H-4 pins every photo) is no part of the work.
        "expected_source_file_identity",
        "expected_output_dir_identity",
        "expected_scratch_dir_identity",
    ] {
        data.remove(field);
    }
    data.insert("input_hdr".into(), json!(hdr));
    (message.to_string(), units)
}

/// Kandinsky ImageSR's output tile (`TILE_SIZE` in the engine) and its overlap of a quarter.
const PHOTO_BUNDLE_TILE: u32 = 1024;

/// The factor a photo job's main photo bundle runs at: x1 at 1×, else the smallest of x2 and
/// x4 that reaches the scale (`factor_for` in the engine). None without such a model.
pub(crate) fn photo_bundle_factor(
    data: &serde_json::Map<String, Value>,
    target_scale: Option<u32>,
) -> Option<u32> {
    let scales = data
        .get("stages")
        .and_then(Value::as_array)?
        .iter()
        .find(|stage| stage["kind"] == "upscale")
        .and_then(|stage| stage["model_id"].as_str())
        .filter(|id| {
            *id != crate::catalog::VOSR_MODEL_ID
                && *id != crate::catalog::RECOVER_MODEL_ID
                && !crate::catalog::is_steppe_id(id)
        })
        .and_then(crate::catalog::photo_bundle_scales)?;
    let scale = target_scale
        .map(u64::from)
        .or_else(|| data.get("output_scale").and_then(Value::as_u64))
        .unwrap_or(4);
    Some(if scale <= 1 && scales.contains(&1) {
        1
    } else if scale <= 2 {
        2
    } else {
        4
    })
}

/// The factor Recover runs a photo job at: x1 at 1×, else x2 or x4 (`factor_for` in
/// `core/seedvr2_photo.py`). None when the job's main model is not Recover.
pub(crate) fn recover_factor(
    data: &serde_json::Map<String, Value>,
    target_scale: Option<u32>,
) -> Option<u32> {
    data.get("stages")
        .and_then(Value::as_array)?
        .iter()
        .find(|stage| stage["kind"] == "upscale")
        .and_then(|stage| stage["model_id"].as_str())
        .filter(|id| *id == crate::catalog::RECOVER_MODEL_ID)?;
    let scale = target_scale
        .map(u64::from)
        .or_else(|| data.get("output_scale").and_then(Value::as_u64))
        .unwrap_or(4);
    Some(match scale {
        0 | 1 => 1,
        2 => 2,
        _ => 4,
    })
}

/// The factor Steppe 2.1 Recursive runs a photo job at: x2 at 2×, x4 at 3× or 4× (`factor_for`
/// in `core/steppe_sr.py`). None at 1× or when the job's main model is not Steppe.
pub(crate) fn steppe_factor(
    data: &serde_json::Map<String, Value>,
    target_scale: Option<u32>,
) -> Option<u32> {
    data.get("stages")
        .and_then(Value::as_array)?
        .iter()
        .find(|stage| stage["kind"] == "upscale")
        .and_then(|stage| stage["model_id"].as_str())
        .filter(|id| crate::catalog::is_steppe_id(id))?;
    let scale = target_scale
        .map(u64::from)
        .or_else(|| data.get("output_scale").and_then(Value::as_u64))
        .unwrap_or(4);
    match scale {
        0 | 1 => None,
        2 => Some(2),
        _ => Some(4),
    }
}

/// Tiles along one side: every `stride`, the last flush with the end (`tile_positions`).
fn tile_count(length: u32, tile: u32, stride: u32) -> u64 {
    if length <= tile {
        return 1;
    }
    let span = length - tile;
    let count = span.div_ceil(stride);
    u64::from(count) + u64::from((count - 1) * stride + tile < length)
}

/// The engine's tiles for a photo of `width` x `height` at `factor` (`plan_tiles`).
pub(crate) fn photo_bundle_tiles(width: u32, height: u32, factor: u32) -> u64 {
    let lq_tile = PHOTO_BUNDLE_TILE / factor.max(1);
    let stride = (lq_tile * 3 / 4).max(1);
    tile_count(width, lq_tile, stride) * tile_count(height, lq_tile, stride)
}

/// The edit's output size, the same fit and 32 px alignment as the engine's `edit_dimensions`.
fn edit_dimensions(width: u32, height: u32, limit: u32) -> (u32, u32) {
    let ratio = (f64::from(limit) / f64::from(width.max(height).max(1))).min(1.0);
    let align = |value: u32| ((f64::from(value) * ratio / 32.0).floor() as u32 * 32).max(32);
    (align(width), align(height))
}

/// An edit is one unit of work. Two edits share a key when model, speed, steps, device,
/// output size and the Expert settings agree: where the text encoder and the VAE run, the
/// memory limit and Any size. A request leaves out what is automatic (`speed` full,
/// placements `auto`, no limit, Any size off), so absent is the automatic value. The
/// runtime's path names the install, not the work, and the request names no backend.
/// A model that runs on the CPU on every computer (`cpu_only`) takes the same time whichever
/// GPU is chosen and wherever its parts are placed, as the engine ignores both for it: its
/// edits share a key under the `cpu` device with automatic placements, so a changed GPU or
/// Expert setting does not hide what earlier edits took.
fn edit_profile(message: &Value, width: u32, height: u32) -> (String, f64) {
    let data = &message["data"];
    let (Some(model_id), Some(steps), Some(limit)) = (
        data["model_id"].as_str().filter(|id| !id.is_empty()),
        data["steps"].as_u64(),
        data["max_dimension"].as_u64(),
    ) else {
        return (String::new(), 0.0);
    };
    if width == 0 || height == 0 || limit == 0 {
        return (String::new(), 0.0);
    }
    let (out_width, out_height) =
        edit_dimensions(width, height, u32::try_from(limit).unwrap_or(u32::MAX));
    let on_cpu = crate::editing::request_runs_on_cpu(data);
    let placement = |field: &str| {
        if on_cpu {
            "auto"
        } else {
            data[field].as_str().unwrap_or("auto")
        }
    };
    let key = json!({
        "type": "edit_job_request",
        "model_id": model_id,
        "speed": data["speed"].as_str().unwrap_or("full"),
        "steps": steps,
        "device": if on_cpu { "cpu" } else { data["device"].as_str().unwrap_or_default() },
        "width": out_width,
        "height": out_height,
        "edit_text_encoder": placement("edit_text_encoder"),
        "edit_vae": placement("edit_vae"),
        "edit_vram_limit_mb": if on_cpu { 0 } else { data["edit_vram_limit_mb"].as_u64().unwrap_or(0) },
        "edit_allow_any_size": data["edit_allow_any_size"].as_bool().unwrap_or(false),
        "edit_allow_over_minimum": if on_cpu { false } else { data["edit_allow_over_minimum"].as_bool().unwrap_or(false) },
        "references": data["reference_paths"].as_array().map_or(0, Vec::len),
    });
    (key.to_string(), 1.0)
}

/// How many of the newest runs of one workload say what it typically takes.
const RECENT_RUNS: usize = 5;

/// Seconds per work unit that this workload typically takes, from earlier runs of it
/// (newest first, as `(work units, seconds)`), or `None` before two have been measured.
///
/// A single run can be far off: the first one loaded the model, one waited while the Mac
/// slept, a small image is mostly fixed costs. So runs much smaller than the largest are
/// left out and the lower middle value of the rest is taken, not the latest or the average.
pub fn typical_seconds_per_unit(runs: &[(f64, f64)]) -> Option<f64> {
    typical_rate_and_spread(runs).map(|(rate, _)| rate)
}

pub(crate) fn typical_rate_and_spread(runs: &[(f64, f64)]) -> Option<(f64, f64)> {
    let recent: Vec<(f64, f64)> = runs
        .iter()
        .filter_map(|&(units, seconds)| {
            if !units.is_finite() || !seconds.is_finite() || units <= 0.0 || seconds <= 0.0 {
                return None;
            }
            let rate = seconds / units;
            (rate.is_finite() && rate > 0.0).then_some((units, rate))
        })
        .take(RECENT_RUNS)
        .collect();
    if recent.len() < 2 {
        return None;
    }
    let largest = recent.iter().map(|run| run.0).fold(0.0, f64::max);
    let mut rates: Vec<f64> = recent
        .iter()
        .filter(|(units, _)| *units >= largest / 4.0)
        .map(|&(_, rate)| rate)
        .collect();
    rates.sort_by(f64::total_cmp);
    let middle = rates[(rates.len() - 1) / 2];
    for rate in &mut rates {
        *rate = (*rate - middle).abs();
    }
    rates.sort_by(f64::total_cmp);
    let spread = rates[(rates.len() - 1) / 2] / middle;
    spread.is_finite().then_some((middle, spread))
}

/// Fills in each job's typical speed from the completed runs of its own workload in `jobs`
/// (newest first). A workload is the same model, device and settings.
pub fn attach_typical_speeds(jobs: &mut [crate::types::JobRecord]) {
    let mut runs: std::collections::HashMap<String, Vec<(f64, f64)>> = Default::default();
    for job in jobs.iter() {
        if job.status == "completed" && !job.work_key.is_empty() {
            runs.entry(job.work_key.clone())
                .or_default()
                .push((job.work_units, job.elapsed_seconds));
        }
    }
    for job in jobs.iter_mut() {
        job.seconds_per_unit = runs
            .get(&job.work_key)
            .and_then(|runs| typical_seconds_per_unit(runs))
            .unwrap_or(0.0);
    }
}

/// The jobs of one queue run that share a status: how many, when the first was queued and
/// when the last one changed (milliseconds since the epoch).
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct OutcomeRow {
    pub status: String,
    pub count: u32,
    pub first_created: i64,
    pub last_updated: i64,
}

/// What a queue of two or more jobs came to once none of them waits or runs (C19). `None`
/// while a job is unfinished, and for fewer than two jobs. `skipped` is the files Start left
/// out of this queue; they are not jobs and do not make a queue.
pub fn summarize(rows: &[OutcomeRow], skipped: u32) -> Option<crate::types::QueueSummary> {
    let mut summary = crate::types::QueueSummary {
        skipped,
        ..Default::default()
    };
    let mut jobs = 0_u32;
    let mut first = i64::MAX;
    let mut last = i64::MIN;
    for row in rows {
        match row.status.as_str() {
            "completed" => summary.done += row.count,
            "failed" | "interrupted" => summary.failed += row.count,
            "cancelled" => summary.cancelled += row.count,
            _ => return None,
        }
        jobs += row.count;
        first = first.min(row.first_created);
        last = last.max(row.last_updated);
    }
    if jobs < 2 {
        return None;
    }
    summary.seconds = (last.saturating_sub(first).max(0) as f64) / 1000.0;
    Some(summary)
}

/// Where the current queue run began: the last job row before its first job, and how many
/// files Start left out of it. Kept by the database, which sees every job being queued.
#[derive(Clone, Debug, Default)]
pub struct QueueRun {
    pub after_rowid: Option<i64>,
    pub skipped: u32,
    pub ask_output_directory: Option<std::path::PathBuf>,
    pub output_fallbacks: Vec<crate::types::OutputFallbackNote>,
}

#[cfg(test)]
mod tests {
    use super::*;

    fn edit(speed: Option<&str>, steps: u64, limit: u64) -> String {
        let mut data = json!({"model_id":"qwen_edit_2511_q2_k","device":"mps","steps":steps,
            "max_dimension":limit,"image_path":"a.png","output_path":"o.png","seed":7,
            "prompt":"warmer"});
        if let Some(speed) = speed {
            data["speed"] = json!(speed);
        }
        json!({"type":"edit_job_request","data":data}).to_string()
    }

    #[test]
    fn an_edit_has_its_own_work_profile() {
        let (key, units) = work_profile(&edit(Some("lightning"), 4, 512), 4000, 3000, 0, "");
        assert!(!key.is_empty());
        assert_eq!(units, 1.0);
        // The prompt, seed and paths do not make another workload.
        let mut other: Value = serde_json::from_str(&edit(Some("lightning"), 4, 512)).unwrap();
        other["data"]["prompt"] = json!("something else");
        other["data"]["seed"] = json!(99);
        other["data"]["image_path"] = json!("b.png");
        assert_eq!(key, work_profile(&other.to_string(), 4000, 3000, 0, "").0);
        // Speed, steps, output size, device and model do.
        let keys = [
            work_profile(&edit(None, 4, 512), 4000, 3000, 0, "").0,
            work_profile(&edit(Some("full"), 4, 512), 4000, 3000, 0, "").0,
            work_profile(&edit(Some("lightning"), 8, 512), 4000, 3000, 0, "").0,
            work_profile(&edit(Some("lightning"), 4, 768), 4000, 3000, 0, "").0,
            work_profile(&edit(Some("lightning"), 4, 512), 1600, 1600, 0, "").0,
        ];
        for (index, other) in keys.iter().enumerate() {
            assert_ne!(&key, other, "case {index}");
        }
        other["data"]["device"] = json!("cuda:0");
        assert_ne!(key, work_profile(&other.to_string(), 4000, 3000, 0, "").0);
        other["data"]["device"] = json!("mps");
        other["data"]["model_id"] = json!("qwen_edit_2511_q3_k_s");
        assert_ne!(key, work_profile(&other.to_string(), 4000, 3000, 0, "").0);
    }

    #[test]
    fn an_edit_with_other_expert_settings_is_other_work() {
        let key = |changes: &[(&str, Value)]| {
            let mut request: Value =
                serde_json::from_str(&edit(Some("lightning"), 4, 512)).unwrap();
            for (field, value) in changes {
                request["data"][*field] = value.clone();
            }
            work_profile(&request.to_string(), 4000, 3000, 0, "").0
        };
        let automatic = key(&[]);
        // The host leaves the automatic settings out of the request; written out they are the
        // same work, and so is the same edit through the runtime of another install.
        assert_eq!(
            automatic,
            key(&[
                ("edit_text_encoder", json!("auto")),
                ("edit_vae", json!("auto")),
                ("edit_vram_limit_mb", json!(0)),
                ("edit_allow_any_size", json!(false)),
                ("edit_allow_over_minimum", json!(false)),
                ("runtime_path", json!("/elsewhere/sd-cli")),
            ])
        );
        let others = [
            key(&[("edit_text_encoder", json!("cpu"))]),
            key(&[("edit_text_encoder", json!("gpu"))]),
            key(&[("edit_vae", json!("cpu"))]),
            key(&[("edit_vae", json!("gpu"))]),
            key(&[("edit_vram_limit_mb", json!(8192))]),
            key(&[("edit_vram_limit_mb", json!(12288))]),
            key(&[("edit_allow_any_size", json!(true))]),
            key(&[("edit_allow_over_minimum", json!(true))]),
        ];
        let distinct: std::collections::HashSet<&String> =
            std::iter::once(&automatic).chain(&others).collect();
        assert_eq!(distinct.len(), others.len() + 1, "{others:#?}");
        // The same placements share a key.
        assert_eq!(
            key(&[
                ("edit_vae", json!("cpu")),
                ("edit_vram_limit_mb", json!(8192))
            ]),
            key(&[
                ("edit_vram_limit_mb", json!(8192)),
                ("edit_vae", json!("cpu")),
                ("seed", json!(99)),
            ])
        );
    }

    #[test]
    fn an_edit_that_runs_on_the_cpu_is_the_same_work_on_any_gpu_and_placement() {
        let mage = |device: &str, changes: &[(&str, Value)]| {
            let mut request: Value = serde_json::from_str(&edit(None, 4, 512)).unwrap();
            request["data"]["model_id"] = json!("mage_flow_edit_turbo_q6_k");
            request["data"]["device"] = json!(device);
            for (field, value) in changes {
                request["data"][*field] = value.clone();
            }
            work_profile(&request.to_string(), 4000, 3000, 0, "")
        };
        let key = mage("mps", &[]);
        assert!(!key.0.is_empty());
        assert_eq!(key, mage("cuda:0", &[]));
        assert_eq!(key, mage("cuda:1", &[]));
        assert_eq!(
            key,
            mage(
                "cuda:0",
                &[
                    ("edit_text_encoder", json!("gpu")),
                    ("edit_vae", json!("gpu")),
                    ("edit_vram_limit_mb", json!(8192)),
                    ("edit_allow_over_minimum", json!(true)),
                ]
            )
        );
        // The size, steps and Any size still change the work.
        assert_ne!(key.0, mage("mps", &[("steps", json!(8))]).0);
        assert_ne!(key.0, mage("mps", &[("max_dimension", json!(768))]).0);
        assert_ne!(
            key.0,
            mage("mps", &[("edit_allow_any_size", json!(true))]).0
        );
        // A model that uses the GPU is still timed per card.
        let mut qwen: Value = serde_json::from_str(&edit(None, 4, 512)).unwrap();
        let on_mac = work_profile(&qwen.to_string(), 4000, 3000, 0, "").0;
        qwen["data"]["device"] = json!("cuda:0");
        assert_ne!(on_mac, work_profile(&qwen.to_string(), 4000, 3000, 0, "").0);
        // Your own Mage files run on the CPU too, by their family.
        let own = |device: &str| {
            let mut request: Value = serde_json::from_str(&edit(None, 4, 512)).unwrap();
            request["data"]["model_id"] = json!(crate::editing::CUSTOM_EDIT_MODEL_ID);
            request["data"]["family"] = json!("mage-flow-edit-turbo");
            request["data"]["device"] = json!(device);
            work_profile(&request.to_string(), 4000, 3000, 0, "").0
        };
        assert_eq!(own("mps"), own("cuda:0"));
    }

    #[test]
    fn an_edit_of_the_same_output_size_shares_a_key_whatever_the_source() {
        // 4000 x 3000 and 2000 x 1500 both come out at 512 x 384.
        assert_eq!(
            work_profile(&edit(Some("lightning"), 4, 512), 4000, 3000, 0, "").0,
            work_profile(&edit(Some("lightning"), 4, 512), 2000, 1500, 0, "").0
        );
    }

    #[test]
    fn no_restoration_job_shares_an_edit_key() {
        let tile = json!({"type":"job_request","data":{"model_path":"hat.pth","device":"mps","tile_size":256}});
        let (tile_key, _) = work_profile(&tile.to_string(), 4000, 3000, 0, "");
        assert_ne!(
            tile_key,
            work_profile(&edit(None, 40, 512), 4000, 3000, 0, "").0
        );
    }

    #[test]
    fn an_edit_without_a_size_or_steps_has_no_profile() {
        let request = json!({"type":"edit_job_request","data":{"model_id":"m"}}).to_string();
        assert_eq!(
            work_profile(&request, 4000, 3000, 0, ""),
            (String::new(), 0.0)
        );
        assert_eq!(
            work_profile(&edit(None, 4, 512), 0, 0, 0, ""),
            (String::new(), 0.0)
        );
    }

    fn kandinsky(scale: u32, creativity: Option<u32>, tile: u32) -> String {
        let mut stage = json!({"kind":"upscale","role":"primary","model_id":"kandinsky_imagesr_2_q8","model_path":"/m/kandinsky_imagesr_2"});
        if let Some(value) = creativity {
            stage["params"] = json!({"creativity": value});
        }
        json!({"type":"job_request","data":{"model_path":"/m/kandinsky_imagesr_2","device":"mps","tile_size":tile,"halo":16,"output_scale":scale,"image_path":"a.png","stages":[stage]}}).to_string()
    }

    #[test]
    fn kandinsky_counts_its_own_tiles_and_its_creativity_costs_nothing() {
        // The engine's tiles of a 1220 x 820 photo: 2 at x1, 6 at x2, 28 at x4 (3× runs x4).
        for (scale, tiles) in [(1, 2.0), (2, 6.0), (3, 28.0), (4, 28.0)] {
            assert_eq!(
                work_profile(&kandinsky(scale, None, 256), 1220, 820, 0, "").1,
                tiles
            );
        }
        // 1× is Kandinsky's own x1, not a skipped upscale.
        let (key, _) = work_profile(&kandinsky(1, None, 256), 1220, 820, 0, "");
        assert!(key.contains("kandinsky_imagesr_2_q8"), "{key}");
        let key =
            |creativity, tile| work_profile(&kandinsky(2, creativity, tile), 1220, 820, 0, "").0;
        assert_eq!(key(None, 256), key(Some(0), 256));
        assert_eq!(key(Some(8), 256), key(Some(0), 512));
        assert_ne!(
            key(None, 256),
            work_profile(&kandinsky(4, None, 256), 1220, 820, 0, "").0
        );
    }

    #[test]
    fn kandinsky_tiles_follow_the_engine_grid() {
        assert_eq!(photo_bundle_tiles(1024, 1024, 1), 1);
        assert_eq!(photo_bundle_tiles(1025, 100, 1), 2);
        assert_eq!(photo_bundle_tiles(1160, 864, 4), 30);
        assert_eq!(photo_bundle_tiles(2000, 3001, 2), 5 * 8);
    }

    #[test]
    fn steppe_counts_output_megapixels_and_skips_1x() {
        let steppe = |scale: u32| {
            let stage = json!({"kind":"upscale","role":"primary","model_id":"steppe_2_1_recursive_100m","model_path":"/m/steppe_2_1"});
            json!({"type":"job_request","data":{"model_path":"/m/steppe_2_1","device":"mps","tile_size":256,"halo":16,"output_scale":scale,"image_path":"a.png","stages":[stage]}}).to_string()
        };
        assert_eq!(work_profile(&steppe(2), 1000, 1000, 0, "").1, 4.0);
        assert_eq!(work_profile(&steppe(3), 1000, 1000, 0, "").1, 16.0);
        assert_eq!(work_profile(&steppe(4), 1000, 1000, 0, "").1, 16.0);
        assert_eq!(
            work_profile(&steppe(1), 1000, 1000, 0, ""),
            (String::new(), 0.0)
        );
    }

    #[test]
    fn only_matching_models_and_devices_share_measured_work() {
        let first = json!({"type":"job_request","data":{"model_path":"nafnet.pth","device":"cuda:0","tile_size":256,"image_path":"a.png","output_path":"a-out.png"}});
        let (key, units) = work_profile(&first.to_string(), 1982, 1361, 1, "");
        assert_eq!(units, 48.0);
        let mut second = first.clone();
        second["data"]["image_path"] = json!("b.png");
        assert_eq!(key, work_profile(&second.to_string(), 1024, 1024, 1, "").0);
        second["data"]["device"] = json!("cpu");
        assert_ne!(key, work_profile(&second.to_string(), 1024, 1024, 1, "").0);
        second["data"]["model_path"] = json!("hat.pth");
        assert_ne!(key, work_profile(&second.to_string(), 1024, 1024, 1, "").0);
    }

    #[test]
    fn interpolated_video_does_not_borrow_plain_video_timing() {
        let plain = json!({"type":"video_job_request","data":{"model_kind":"spandrel_image","tile_size":256,"interpolation":"off"}});
        let mut doubled = plain.clone();
        doubled["data"]["interpolation"] = json!("x2");
        assert_ne!(
            work_profile(&plain.to_string(), 640, 360, 48, "").0,
            work_profile(&doubled.to_string(), 640, 360, 48, "").0
        );
    }

    #[test]
    fn a_stage_mask_is_not_part_of_the_work() {
        let painted = |mask: &str| {
            json!({"type": "image_job_request", "data": {
                "model_path": "/m/up.pth", "tile_size": 256,
                "stages": [
                    {"kind": "repair", "step": "repair", "mask_path": mask},
                    {"kind": "upscale", "role": "primary", "model_path": "/m/up.pth"}
                ]
            }})
            .to_string()
        };
        let first = work_profile(&painted("/next/masks/a-1.png"), 640, 480, 0, "");
        let second = work_profile(&painted("/next/masks/b-3.png"), 640, 480, 0, "");
        assert!(!first.0.is_empty());
        assert_eq!(first, second);
        assert!(!first.0.contains("mask_path"));
    }

    #[test]
    fn lowlight_strength_is_not_part_of_the_work_key() {
        let brightened = |strength: Option<f64>| {
            let mut lowlight = json!({"kind": "lowlight", "step": "lowlight",
                "model_id": "cidnet_lowlight", "model_path": "/m/cidnet_lowlight.safetensors"});
            if let Some(strength) = strength {
                lowlight["params"] = json!({"lowlight_strength": strength});
            }
            json!({"type": "image_job_request", "data": {
                "model_path": "/m/up.pth", "tile_size": 256, "device": "mps",
                "stages": [
                    lowlight,
                    {"kind": "upscale", "role": "primary", "model_path": "/m/up.pth"}
                ]
            }})
            .to_string()
        };
        let half = work_profile(&brightened(Some(0.5)), 4000, 3000, 0, "");
        let more = work_profile(&brightened(Some(0.8)), 4000, 3000, 0, "");
        assert!(!half.0.is_empty());
        assert_eq!(half, more);
        assert_eq!(half, work_profile(&brightened(None), 4000, 3000, 0, ""));
        assert!(!half.0.contains("lowlight_strength"));
        // The step itself is work: a plan without it has its own times.
        let plain = json!({"type": "image_job_request", "data": {
            "model_path": "/m/up.pth", "tile_size": 256, "device": "mps",
            "stages": [{"kind": "upscale", "role": "primary", "model_path": "/m/up.pth"}]
        }});
        assert_ne!(
            half.0,
            work_profile(&plain.to_string(), 4000, 3000, 0, "").0
        );
        // Two finished runs at 50 % give a start at 80 % a time.
        let mut runs: std::collections::HashMap<String, Vec<(f64, f64)>> = Default::default();
        for seconds in [41.0, 43.0] {
            runs.entry(half.0.clone())
                .or_default()
                .push((half.1, seconds));
        }
        assert!(runs
            .get(&more.0)
            .and_then(|runs| typical_seconds_per_unit(runs))
            .is_some());
    }

    #[test]
    fn a_job_with_reflections_is_counted_in_its_tiles() {
        let job = |tile_size: u32, with_step: bool| {
            let mut stages = vec![json!({"kind": "restore", "role": "fix", "fix": "noise",
                "model_id": "denoise_realplksr_1x", "model_path": "/m/denoise.pth"})];
            if with_step {
                stages.insert(
                    0,
                    json!({"kind": "dereflect", "step": "dereflect",
                    "model_id": "windowseat_q4", "model_path": "/m/windowseat-reflection"}),
                );
            }
            stages.push(json!({"kind": "upscale", "role": "primary", "model_path": "/m/up.pth"}));
            json!({"type": "job_request", "data": {
                "model_path": "/m/up.pth", "tile_size": tile_size, "device": "cuda:0",
                "stages": stages
            }})
            .to_string()
        };
        // The engine's tiles, whatever the upscaler's tile size.
        let twelve_mp = work_profile(&job(256, true), 4032, 3024, 0, "");
        assert_eq!(
            twelve_mp.1,
            f64::from(crate::dereflect::dereflect_tiles(4032, 3024))
        );
        assert_eq!(
            work_profile(&job(512, true), 4032, 3024, 0, "").1,
            twelve_mp.1
        );
        assert_eq!(work_profile(&job(256, true), 1024, 768, 0, "").1, 2.0);
        // The same plan without the step has its own key and the upscaler's tiles.
        let plain = work_profile(&job(256, false), 4032, 3024, 0, "");
        assert_ne!(plain.0, twelve_mp.0);
        assert_eq!(plain.1, 16.0 * 12.0);
        // Two finished runs of 12 MP photos give a third one a time.
        let runs = [(twelve_mp.1, 30.0), (twelve_mp.1, 28.0)];
        assert!(typical_seconds_per_unit(&runs).is_some());
    }

    #[test]
    fn video_audio_denoise_uses_a_separate_work_profile() {
        let off = json!({"type":"video_job_request","data":{"model_kind":"spandrel_image","tile_size":256,"audio_denoise":false}});
        let mut on = off.clone();
        on["data"]["audio_denoise"] = json!(true);
        on["data"]["audio_denoise_model_id"] = json!("deepfilternet3");
        let (key_off, units_off) = work_profile(&off.to_string(), 640, 360, 48, "");
        let (key_on, units_on) = work_profile(&on.to_string(), 640, 360, 48, "");
        assert_ne!(key_off, key_on);
        assert_eq!(units_off, units_on);
    }

    #[test]
    fn video_work_obeys_trim_and_temporal_resolution() {
        let request = json!({"type":"video_job_request","data":{"model_kind":"seedvr2","start_frame":5,"end_frame":20}}).to_string();
        let small = work_profile(&request, 640, 480, 30, "HLG");
        // Frames 5 to 20, both counted.
        assert_eq!(small.1, 16.0);
        assert_ne!(small.0, work_profile(&request, 3840, 2160, 30, "HLG").0);
        assert_eq!(work_profile(&request, 640, 480, 0, "").1, 0.0);
    }

    #[test]
    fn a_one_frame_section_has_one_frame_of_work() {
        let one = json!({"type":"video_job_request","data":{"model_kind":"seedvr2","start_frame":7,"end_frame":7}}).to_string();
        assert_eq!(work_profile(&one, 640, 480, 30, "").1, 1.0);
        // The last frame of the video is a section too, and an end past the video is cut.
        let last = json!({"type":"video_job_request","data":{"model_kind":"seedvr2","start_frame":29,"end_frame":29}}).to_string();
        assert_eq!(work_profile(&last, 640, 480, 30, "").1, 1.0);
        let past = json!({"type":"video_job_request","data":{"model_kind":"seedvr2","start_frame":20,"end_frame":99}}).to_string();
        assert_eq!(work_profile(&past, 640, 480, 30, "").1, 10.0);
    }

    #[test]
    fn one_measured_run_is_not_enough_to_predict_another() {
        assert_eq!(typical_seconds_per_unit(&[]), None);
        assert_eq!(typical_seconds_per_unit(&[(4.0, 30.0)]), None);
    }

    #[test]
    fn a_cold_first_run_does_not_set_the_speed_for_later_ones() {
        // Newest first: two warm runs of 1 s per tile and the first run, which loaded the model.
        let typical = typical_seconds_per_unit(&[(48.0, 49.0), (48.0, 50.0), (48.0, 340.0)]);
        assert!((typical.unwrap() - 49.0 / 48.0).abs() < 0.1);
        // With only two runs the faster one stands in.
        let two = typical_seconds_per_unit(&[(48.0, 340.0), (48.0, 50.0)]);
        assert!((two.unwrap() - 50.0 / 48.0).abs() < 1e-9);
    }

    #[test]
    fn a_run_that_waited_for_the_mac_to_wake_is_ignored() {
        let typical = typical_seconds_per_unit(&[(48.0, 4000.0), (48.0, 50.0), (48.0, 48.0)]);
        assert!(typical.unwrap() < 1.1);
    }

    #[test]
    fn small_runs_whose_fixed_costs_dominate_do_not_scale_up_to_big_images() {
        // A 4-tile thumbnail takes 8 s of loading, decoding and saving; a 96-tile photo 50 s.
        let typical = typical_seconds_per_unit(&[(4.0, 8.0), (96.0, 50.0), (100.0, 52.0)]);
        assert!((typical.unwrap() - 0.52).abs() < 0.05);
    }

    #[test]
    fn unusable_runs_are_left_out() {
        assert_eq!(
            typical_seconds_per_unit(&[(f64::NAN, 5.0), (10.0, -1.0), (0.0, 3.0), (10.0, 10.0)]),
            None
        );
    }

    #[test]
    fn skipped_upscale_at_1x_does_not_count_sr_timing() {
        let no_models = json!({
            "type": "video_job_request",
            "data": {
                "model_kind": "spandrel_image",
                "model_path": "",
                "output_scale": 1,
                "tile_size": 256,
                "deflicker": true,
                "stages": []
            }
        });
        assert_eq!(
            work_profile(&no_models.to_string(), 1920, 1080, 48, ""),
            (String::new(), 0.0)
        );

        let with_fix_a = json!({
            "type": "video_job_request",
            "data": {
                "model_kind": "spandrel_image",
                "model_path": "/models/span_x4.pth",
                "output_scale": 1,
                "tile_size": 256,
                "stages": [
                    {"kind": "deblock", "model_id": "fbcnn_color", "model_path": "/models/fbcnn.pth"},
                    {"kind": "upscale", "model_id": "span_photo_x4", "model_path": "/models/span_x4.pth"}
                ]
            }
        });
        let with_fix_b = json!({
            "type": "video_job_request",
            "data": {
                "model_kind": "spandrel_image",
                "model_path": "",
                "output_scale": 1,
                "tile_size": 256,
                "stages": [
                    {"kind": "deblock", "model_id": "fbcnn_color", "model_path": "/models/fbcnn.pth"}
                ]
            }
        });
        assert_eq!(
            work_profile(&with_fix_a.to_string(), 640, 360, 10, ""),
            work_profile(&with_fix_b.to_string(), 640, 360, 10, "")
        );
    }

    #[test]
    fn a_target_size_is_timed_as_the_mode_the_engine_runs_for_the_photo() {
        let job = |output_scale: serde_json::Value, target: serde_json::Value| {
            // As the host writes it: a field that is not set is not there.
            let mut data = json!({
                "model_path": "/models/kandinsky_imagesr_2",
                "device": "mps",
                "tile_size": 256,
                "halo": 16,
                "image_path": "a.png",
                "stages": [{
                    "kind": "upscale", "role": "primary",
                    "model_id": "kandinsky_imagesr_2_q8",
                    "model_path": "/models/kandinsky_imagesr_2"
                }]
            });
            if !output_scale.is_null() {
                data["output_scale"] = output_scale;
            }
            if !target.is_null() {
                data["target_size"] = target;
            }
            json!({"type": "job_request", "data": data}).to_string()
        };
        // 1000 x 750 asked for 3000 px: x3, so the x4 mode: the work of a 4x job.
        let long_edge = json!({"max_width": 3000, "max_height": 3000});
        let at_four = work_profile(&job(json!(4), json!(null)), 1000, 750, 1, "");
        let targeted = work_profile(&job(json!(null), long_edge.clone()), 1000, 750, 1, "");
        assert_eq!(at_four, targeted);
        assert!(at_four.1 > 0.0);
        // 1800 px is under x2: the x2 mode.
        let near = json!({"max_width": 1800, "max_height": 1800});
        assert_eq!(
            work_profile(&job(json!(2), json!(null)), 1000, 750, 1, ""),
            work_profile(&job(json!(null), near), 1000, 750, 1, "")
        );
        // A target below the photo's size runs no model: nothing to time.
        let smaller = json!({"max_width": 500, "max_height": 500});
        assert_eq!(
            work_profile(&job(json!(null), smaller), 1000, 750, 1, ""),
            (String::new(), 0.0)
        );
        // At the same size the bundle's own x1 mode would still run; a resize never runs it.
        assert!(work_profile(&job(json!(1), json!(null)), 1000, 750, 1, "").1 > 0.0);
    }
}

#[cfg(test)]
mod summary_tests {
    use super::*;

    fn rows(counts: &[(&str, u32)], first: i64, last: i64) -> Vec<OutcomeRow> {
        counts
            .iter()
            .map(|(status, count)| OutcomeRow {
                status: (*status).into(),
                count: *count,
                first_created: first,
                last_updated: last,
            })
            .collect()
    }

    #[test]
    fn counts_each_outcome_and_the_time_from_first_queued_to_last_finished() {
        let summary = summarize(
            &rows(&[("completed", 14), ("cancelled", 2)], 1_000, 541_000),
            0,
        )
        .unwrap();
        assert_eq!(
            summary,
            crate::types::QueueSummary {
                done: 14,
                failed: 0,
                cancelled: 2,
                skipped: 0,
                seconds: 540.0,
            }
        );
    }

    #[test]
    fn an_interrupted_job_counts_as_failed() {
        let summary =
            summarize(&rows(&[("completed", 1), ("interrupted", 1)], 0, 2_000), 0).unwrap();
        assert_eq!((summary.done, summary.failed), (1, 1));
    }

    #[test]
    fn a_single_job_is_no_queue_and_a_running_job_means_not_ended() {
        assert_eq!(summarize(&rows(&[("completed", 1)], 0, 1_000), 3), None);
        assert_eq!(summarize(&[], 0), None);
        assert_eq!(
            summarize(&rows(&[("completed", 3), ("running", 1)], 0, 1_000), 0),
            None
        );
    }

    #[test]
    fn a_clock_that_ran_backwards_gives_zero_seconds() {
        let summary = summarize(&rows(&[("completed", 2)], 5_000, 1_000), 0).unwrap();
        assert_eq!(summary.seconds, 0.0);
    }
}
