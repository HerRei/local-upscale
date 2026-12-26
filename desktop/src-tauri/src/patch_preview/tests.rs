use crate::test_sparse::SparseLen;
use std::sync::mpsc;

use base64::Engine;

use super::*;
use crate::{
    database::NewJob,
    paths::AppPaths,
    types::{EngineInfo, FixStageSelection, StepStageSelection, WorkerEnvelope},
};

const NOISE: &str = "scunet_color_real_psnr";
const JPEG: &str = "fbcnn_color";
const UPSCALER: &str = "hat_s_x4";
const KANDINSKY: &str = "kandinsky_imagesr_2_q8";

struct Harness {
    _directory: tempfile::TempDir,
    state: Arc<AppState>,
    sent: mpsc::Receiver<String>,
}

impl Harness {
    fn new() -> Self {
        let directory = tempfile::tempdir().unwrap();
        let state = Arc::new(AppState::from_paths(AppPaths::under(directory.path())).unwrap());
        let image = directory.path().join("photo.png");
        std::fs::write(&image, "source").unwrap();
        state.grants.grant_media_file(&image);
        {
            let database = lock(&state.database).unwrap();
            database
                .insert_media("media", image.to_str().unwrap(), "photo.png", "image")
                .unwrap();
            database
                .update_media_probe(
                    image.to_str().unwrap(),
                    "image",
                    2000,
                    1500,
                    1,
                    0.0,
                    0.0,
                    "preview",
                    "",
                    "",
                    true,
                    "",
                )
                .unwrap();
        }
        {
            let mut catalog = lock(&state.catalog).unwrap();
            for model in &mut catalog.models {
                if [NOISE, JPEG, UPSCALER].contains(&model.model_id.as_str()) {
                    model.installed = true;
                    model.installed_path = Some(image.to_string_lossy().into_owned());
                }
            }
        }
        lock(&state.capabilities).unwrap().system_ram_total = 8 << 30;
        *lock(&state.engine).unwrap() = Some(EngineInfo {
            protocol_version: 1,
            minimum_protocol_version: 1,
            engine_id: "test".into(),
            engine_version: "0".into(),
            features: vec![
                "patch_preview".into(),
                "image_multi_fix".into(),
                "stage_params_and_masks".into(),
                "fix_strength".into(),
            ],
            model_formats: Vec::new(),
            video_engines: Vec::new(),
        });
        let (sender, sent) = mpsc::channel();
        *lock(&state.worker.sender).unwrap() = Some(sender);
        Self {
            _directory: directory,
            state,
            sent,
        }
    }

    fn mode(&self, mode: &str) {
        lock(&self.state.settings).unwrap().preview_patch = mode.into();
    }

    fn messages(&self) -> Vec<Value> {
        self.sent
            .try_iter()
            .map(|line| serde_json::from_str(&line).unwrap())
            .collect()
    }

    fn ask(&self, slot: &str, input: StartBatchInput) -> PatchAsk {
        PatchAsk {
            media_id: "media".into(),
            slot: slot.into(),
            region: PatchRegion {
                x: 160,
                y: 96,
                width: 384,
                height: 384,
            },
            frame_index: None,
            input,
            replace: None,
            alternative: None,
            alternative_offers: None,
            stage_limit: None,
            force: false,
        }
    }

    fn patch(&self, slot: &str) -> PatchState {
        let runtime = lock(&self.state.runtime).unwrap();
        let patches = runtime.patches.clone().unwrap_or_default();
        if slot == "a" {
            patches.a
        } else {
            patches.b
        }
    }

    /// The engine answers a stage of the slot's current run.
    fn stage_done(&self, slot: &str, index: usize, cached: bool, seconds: f64) {
        let patch_id = lock(&self.state.patch).unwrap().slot(slot).patch_id.clone();
        let envelope = WorkerEnvelope {
            message_type: "patch_stage".into(),
            data: json!({
                "patch_id": patch_id, "stage_index": index, "stage_count": 3, "state": "done",
                "png_base64": base64::engine::general_purpose::STANDARD
                    .encode(format!("\u{89}PNG{index}{seconds}")),
                "width": 384, "height": 384, "elapsed_seconds": seconds, "cached": cached,
            }),
        };
        apply_message(&self.state, &envelope).unwrap();
    }
}

fn input() -> StartBatchInput {
    let mut input: StartBatchInput = serde_json::from_value(json!({
        "media_ids": ["media"], "batch_mode": false, "task": "upscale",
        "model_id": UPSCALER, "video_model_id": "frame_by_frame",
        "fix_stages": [], "custom_model_path": "", "output_directory": "",
        "output_format": "png", "output_scale": 4, "preserve_metadata": true,
        "jpeg_quality": 98, "device": "cpu", "tile_size": 256, "halo": 32,
        "precision": "fp32", "safe_memory": false, "deflicker": false,
        "deflicker_window": 3, "video_container": "mp4", "video_crf": 18,
        "enable_face_model": false, "face_fidelity": 70, "enable_live_preview": true,
        "allow_unsafe_pickle_model": false,
    }))
    .unwrap();
    input.fix_stages = vec![FixStageSelection {
        fix: "noise".into(),
        model_id: NOISE.into(),
        ..Default::default()
    }];
    input
}

fn two_fixes() -> StartBatchInput {
    let mut input = input();
    input.fix_stages.insert(
        0,
        FixStageSelection {
            fix: "jpeg".into(),
            model_id: JPEG.into(),
            ..Default::default()
        },
    );
    input
}

#[test]
fn a_patch_is_refused_while_a_job_runs_or_waits_and_nothing_is_sent() {
    let harness = Harness::new();
    lock(&harness.state.runtime).unwrap().active_job_id = "job".into();
    request_checked(&harness.state, harness.ask("a", input())).unwrap();
    assert_eq!(harness.patch("a").state, "busy");
    assert!(harness.messages().is_empty());

    lock(&harness.state.runtime).unwrap().active_job_id.clear();
    lock(&harness.state.database)
        .unwrap()
        .admit_jobs(|_| {
            Ok(vec![NewJob {
                chained_from: None,
                id: "queued".into(),
                media_id: "media".into(),
                request_json: "{}".into(),
                ui_json: String::new(),
            }])
        })
        .unwrap();
    request_checked(&harness.state, harness.ask("b", input())).unwrap();
    assert_eq!(harness.patch("b").state, "busy");
    assert!(harness.messages().is_empty());
}

#[test]
fn a_valid_request_sends_the_stages_the_job_would() {
    let harness = Harness::new();
    request_checked(&harness.state, harness.ask("a", two_fixes())).unwrap();
    let sent = harness.messages();
    assert_eq!(sent.len(), 1);
    assert_eq!(sent[0]["type"], "patch_request");
    let data = &sent[0]["data"];
    assert_eq!(data["slot"], "a");
    assert_eq!(data["frame_index"], -1);
    assert_eq!(data["padding"], 32);
    assert_eq!(data["output_scale"], 4);
    assert_eq!(data["region"]["width"], 384);
    assert_eq!(harness.patch("a").state, "running");
    assert_eq!(harness.patch("a").steps.len(), 3);

    // The same input as a job: the stages of the queued request are the patch's.
    let state = &harness.state;
    lock(&state.runtime).unwrap().active_job_id.clear();
    crate::commands::start_jobs_checked(state, two_fixes()).unwrap();
    let queued = lock(&state.database)
        .unwrap()
        .next_queued_job()
        .unwrap()
        .unwrap();
    let job: Value = serde_json::from_str(&queued.request_json).unwrap();
    assert_eq!(job["data"]["stages"], data["stages"]);
}

#[test]
fn a_sixteen_bit_photo_patch_requests_the_jobs_working_depth() {
    let harness = Harness::new();
    lock(&harness.state.engine)
        .unwrap()
        .as_mut()
        .unwrap()
        .features
        .push("image_16bit".into());
    let mut photo = input();
    photo.output_bit_depth = 16;
    request_checked(&harness.state, harness.ask("a", photo)).unwrap();
    let sent = harness.messages();
    assert_eq!(sent[0]["type"], "patch_request");
    assert_eq!(sent[0]["data"]["output_bit_depth"], 16);
}

fn add_video(harness: &Harness) {
    let clip = harness._directory.path().join("clip.mp4");
    std::fs::write(&clip, "source").unwrap();
    harness.state.grants.grant_media_file(&clip);
    let database = lock(&harness.state.database).unwrap();
    database
        .insert_media("clip", clip.to_str().unwrap(), "clip.mp4", "video")
        .unwrap();
    database
        .update_media_probe(
            clip.to_str().unwrap(),
            "video",
            1280,
            720,
            240,
            24.0,
            10.0,
            "preview",
            "",
            "",
            true,
            "",
        )
        .unwrap();
}

fn video_ask(harness: &Harness, input: StartBatchInput) -> PatchAsk {
    let mut ask = harness.ask("a", input);
    ask.media_id = "clip".into();
    ask
}

#[test]
fn the_patch_plan_leaves_video_only_steps_out() {
    let harness = Harness::new();
    add_video(&harness);
    let mut video = input();
    video.task = "video".into();
    video.video_model_id = "frame_by_frame".into();
    video.step_stages = vec![
        StepStageSelection {
            step: "deinterlace".into(),
            params: serde_json::from_str(r#"{"mode": "field", "parity": "auto"}"#).ok(),
            mask_path: None,
            model_id: None,
        },
        StepStageSelection {
            step: "stabilise".into(),
            params: serde_json::from_str(r#"{"smoothing": "medium"}"#).ok(),
            mask_path: None,
            model_id: None,
        },
        // Neighbouring frames are what it works on: one decoded picture shows nothing of it.
        StepStageSelection {
            step: "temporal_denoise".into(),
            params: serde_json::from_str(r#"{"strength": 60}"#).ok(),
            mask_path: None,
            model_id: None,
        },
    ];
    request_checked(&harness.state, video_ask(&harness, video)).unwrap();
    let sent = harness.messages();
    let stages = sent[0]["data"]["stages"].as_array().unwrap();
    assert!(stages.iter().all(|stage| !matches!(
        stage["kind"].as_str(),
        Some("deinterlace" | "stabilise" | "temporal_denoise")
    )));
}

#[test]
fn a_video_patch_uses_its_first_frame_and_leaves_out_deflicker_frames_and_audio() {
    let harness = Harness::new();
    add_video(&harness);
    let mut video = input();
    video.task = "video".into();
    video.video_model_id = "frame_by_frame".into();
    video.deflicker = true;
    video.video_interpolation = "2x".into();
    video.video_clean_audio = true;
    request_checked(&harness.state, video_ask(&harness, video)).unwrap();
    let sent = harness.messages();
    assert_eq!(sent.len(), 1);
    let data = &sent[0]["data"];
    assert_eq!(data["frame_index"], 0);
    assert!(data["image_path"].as_str().unwrap().ends_with("clip.mp4"));
    // The fix and the primary upscale: the same steps a photo gets.
    let stages = data["stages"].as_array().unwrap();
    assert_eq!(stages.len(), 2);
    assert!(stages
        .iter()
        .all(|stage| !["deflicker", "interpolate", "audio_denoise"]
            .contains(&stage["kind"].as_str().unwrap_or_default())));
    assert_eq!(data["output_scale"], 4);
}

#[test]
fn a_temporal_video_engine_builds_a_video_ai_patch_on_requested_frame() {
    let harness = Harness::new();
    add_video(&harness);
    {
        let mut catalog = lock(&harness.state.catalog).unwrap();
        if let Some(model) = catalog
            .video_models
            .iter_mut()
            .find(|m| m.model_id == "seedvr2_3b")
        {
            model.installed = true;
            model.installed_path = Some("/tmp/seedvr2_3b".into());
        }
    }
    let mut video = input();
    video.task = "video".into();
    video.video_model_id = "seedvr2_3b".into();
    let mut ask = video_ask(&harness, video);
    ask.frame_index = Some(42);
    ask.force = true;
    request_checked(&harness.state, ask).unwrap();
    let sent = harness.messages();
    assert_eq!(sent.len(), 1);
    let data = &sent[0]["data"];
    assert_eq!(data["frame_index"], 42);
    let stages = data["stages"].as_array().unwrap();
    assert_eq!(stages.len(), 1);
    assert_eq!(stages[0]["kind"], "video_ai");
    assert_eq!(stages[0]["model_id"], "seedvr2_3b");
    assert_eq!(harness.patch("a").frame_index, 42);
}

#[test]
fn a_stage_limit_sends_that_many_and_a_missing_model_stops_the_run() {
    let harness = Harness::new();
    let mut ask = harness.ask("a", two_fixes());
    ask.stage_limit = Some(1);
    request_checked(&harness.state, ask).unwrap();
    let sent = harness.messages();
    assert_eq!(sent[0]["data"]["stages"].as_array().unwrap().len(), 1);
    let states: Vec<String> = harness
        .patch("a")
        .steps
        .iter()
        .map(|s| s.state.clone())
        .collect();
    assert_eq!(states, ["waiting", "waiting", "waiting"]);

    // Noise is not installed: the steps before it run, it is named, the rest wait.
    {
        let mut catalog = lock(&harness.state.catalog).unwrap();
        for model in &mut catalog.models {
            if model.model_id == NOISE {
                model.installed = false;
            }
        }
    }
    request_checked(&harness.state, harness.ask("a", two_fixes())).unwrap();
    let sent = harness.messages();
    let request = sent.iter().find(|m| m["type"] == "patch_request").unwrap();
    assert_eq!(request["data"]["stages"].as_array().unwrap().len(), 1);
    let steps = harness.patch("a").steps;
    assert_eq!(steps[1].state, "missing");
    assert_eq!(steps[1].model_id, NOISE);
    assert_eq!(steps[2].state, "waiting");
}

#[test]
fn a_second_request_for_the_slot_cancels_the_first() {
    let harness = Harness::new();
    request_checked(&harness.state, harness.ask("a", input())).unwrap();
    let first = harness.messages()[0]["data"]["patch_id"].clone();
    request_checked(&harness.state, harness.ask("a", two_fixes())).unwrap();
    let sent = harness.messages();
    assert_eq!(sent[0]["type"], "cancel_request");
    assert_eq!(sent[0]["data"]["job_id"], first);
    assert_eq!(sent[1]["type"], "patch_request");
    assert_ne!(sent[1]["data"]["patch_id"], first);
    // The cancelled run's answers no longer count.
    let late = WorkerEnvelope {
        message_type: "patch_failed".into(),
        data: json!({"patch_id": first, "error_message": "x"}),
    };
    apply_message(&harness.state, &late).unwrap();
    assert_eq!(harness.patch("a").state, "running");
}

#[test]
fn a_job_being_dispatched_stops_the_patches_and_marks_both_slots_busy() {
    let harness = Harness::new();
    request_checked(&harness.state, harness.ask("a", input())).unwrap();
    let id = harness.messages()[0]["data"]["patch_id"].clone();
    job_dispatched(&harness.state);
    let sent = harness.messages();
    assert_eq!(sent.len(), 1);
    assert_eq!(sent[0]["type"], "cancel_request");
    assert_eq!(sent[0]["data"]["job_id"], id);
    assert_eq!(harness.patch("a").state, "busy");
    assert_eq!(harness.patch("b").state, "busy");
}

#[test]
fn a_finished_step_is_a_png_in_the_preview_folder() {
    let harness = Harness::new();
    request_checked(&harness.state, harness.ask("a", two_fixes())).unwrap();
    harness.stage_done("a", 0, false, 1.5);
    let step = harness.patch("a").steps[0].clone();
    assert_eq!(step.state, "done");
    assert_eq!((step.width, step.height), (384, 384));
    assert!(step.url.ends_with(".png"));
    let path =
        crate::preview_cache::confined_preview_path(&harness.state.paths.preview_root, &step.url)
            .unwrap();
    assert!(path.is_file());
    // The picture is referenced, so a sweep keeps it.
    let database = lock(&harness.state.database).unwrap();
    let runtime = lock(&harness.state.runtime).unwrap();
    crate::preview_cache::sweep_unreferenced(
        &harness.state.paths.preview_root,
        &database,
        Some(&runtime),
    )
    .unwrap();
    assert!(path.is_file());
    drop((database, runtime));

    let ended = WorkerEnvelope {
        message_type: "patch_completed".into(),
        data: json!({"patch_id": lock(&harness.state.patch).unwrap().slot("a").patch_id.clone(), "elapsed_seconds": 2.0}),
    };
    apply_message(&harness.state, &ended).unwrap();
    assert_eq!(harness.patch("a").state, "ready");
}

#[test]
fn media_without_a_grant_is_refused() {
    let harness = Harness::new();
    let other = harness._directory.path().join("other.png");
    std::fs::write(&other, "x").unwrap();
    {
        let database = lock(&harness.state.database).unwrap();
        database
            .insert_media("loose", other.to_str().unwrap(), "other.png", "image")
            .unwrap();
        database
            .update_media_probe(
                other.to_str().unwrap(),
                "image",
                2000,
                1500,
                1,
                0.0,
                0.0,
                "preview",
                "",
                "",
                true,
                "",
            )
            .unwrap();
    }
    let mut ask = harness.ask("a", input());
    ask.media_id = "loose".into();
    assert!(request_checked(&harness.state, ask).is_err());
    assert!(harness.messages().is_empty());
}

#[test]
fn the_setting_decides_whether_a_request_is_refused_waits_or_runs() {
    let harness = Harness::new();
    harness.mode("off");
    assert!(request_checked(&harness.state, harness.ask("a", input())).is_err());
    assert!(harness.messages().is_empty());

    harness.mode("manual");
    request_checked(&harness.state, harness.ask("a", input())).unwrap();
    assert_eq!(harness.patch("a").state, "stale");
    assert!(harness.messages().is_empty());

    harness.mode("live");
    request_checked(&harness.state, harness.ask("a", input())).unwrap();
    assert_eq!(harness.patch("a").state, "running");
    assert_eq!(harness.messages().len(), 1);
}

fn measured(harness: &Harness, noise: f64, upscale: f64) {
    let device = lock(&harness.state.settings).unwrap().device_id.clone();
    let database = lock(&harness.state.database).unwrap();
    database
        .record_patch_seconds(NOISE, &device, noise)
        .unwrap();
    database
        .record_patch_seconds(UPSCALER, &device, upscale)
        .unwrap();
}

#[test]
fn auto_runs_what_is_predicted_at_five_seconds_or_less() {
    // No timings: sent.
    let harness = Harness::new();
    request_checked(&harness.state, harness.ask("a", input())).unwrap();
    assert_eq!(harness.patch("a").state, "running");

    // 2 s and 2 s: sent.
    let harness = Harness::new();
    measured(&harness, 2.0, 2.0);
    request_checked(&harness.state, harness.ask("a", input())).unwrap();
    assert_eq!(harness.patch("a").state, "running");

    // 4 s and 3 s: waits, with the estimate.
    let harness = Harness::new();
    measured(&harness, 4.0, 3.0);
    request_checked(&harness.state, harness.ask("a", input())).unwrap();
    let patch = harness.patch("a");
    assert_eq!(patch.state, "stale");
    assert_eq!(patch.estimate_seconds, 7.0);
    assert!(harness.messages().is_empty());

    // force: sent in every mode but off.
    let mut ask = harness.ask("a", input());
    ask.force = true;
    request_checked(&harness.state, ask).unwrap();
    assert_eq!(harness.patch("a").state, "running");
    assert_eq!(harness.patch("a").estimate_seconds, 0.0);
    harness.mode("manual");
    let mut ask = harness.ask("a", input());
    ask.force = true;
    request_checked(&harness.state, ask).unwrap();
    assert_eq!(harness.patch("a").state, "running");
    harness.mode("off");
    let mut ask = harness.ask("a", input());
    ask.force = true;
    assert!(request_checked(&harness.state, ask).is_err());
}

#[test]
fn the_steps_already_shown_cost_nothing_again() {
    let harness = Harness::new();
    request_checked(&harness.state, harness.ask("a", input())).unwrap();
    harness.stage_done("a", 0, true, 0.0);
    // The first step would take 9 s, the second 4 s: only the second is still to run.
    measured(&harness, 9.0, 4.0);
    request_checked(&harness.state, harness.ask("a", input())).unwrap();
    assert_eq!(harness.patch("a").state, "running");
    // Another position shows nothing: both steps run, 13 s.
    let mut ask = harness.ask("a", input());
    ask.region.x = 320;
    request_checked(&harness.state, ask).unwrap();
    let patch = harness.patch("a");
    assert_eq!(patch.state, "stale");
    assert_eq!(patch.estimate_seconds, 13.0);
}

fn with_strength(mut input: StartBatchInput, strength: f64) -> StartBatchInput {
    input.fix_stages[0].params = Some(serde_json::Map::from_iter([(
        "strength".into(),
        json!(strength),
    )]));
    input
}

#[test]
fn a_strength_change_costs_nothing_by_itself() {
    let harness = Harness::new();
    request_checked(&harness.state, harness.ask("a", input())).unwrap();
    harness.stage_done("a", 0, false, 9.0);
    harness.stage_done("a", 1, false, 9.0);
    // The model would take 9 s and the upscaler 9 s; only the mix is new, and the upscaler
    // after it must run again because its input changed.
    measured(&harness, 9.0, 1.0);
    harness.messages();
    request_checked(
        &harness.state,
        harness.ask("a", with_strength(input(), 0.4)),
    )
    .unwrap();
    let patch = harness.patch("a");
    assert_eq!(patch.state, "running");
    assert_eq!(patch.estimate_seconds, 0.0);
    assert_eq!(
        harness.messages().last().unwrap()["data"]["stages"]
            .as_array()
            .unwrap()
            .len(),
        2
    );

    // A slow step after the mix: the request is cut after the mix and the rest waits.
    let harness = Harness::new();
    request_checked(&harness.state, harness.ask("a", input())).unwrap();
    harness.stage_done("a", 0, false, 9.0);
    harness.stage_done("a", 1, false, 9.0);
    measured(&harness, 9.0, 9.0);
    harness.messages();
    request_checked(
        &harness.state,
        harness.ask("a", with_strength(input(), 0.4)),
    )
    .unwrap();
    let patch = harness.patch("a");
    assert_eq!(patch.state, "running");
    assert_eq!(patch.estimate_seconds, 9.0);
    assert_eq!(
        harness.messages().last().unwrap()["data"]["stages"]
            .as_array()
            .unwrap()
            .len(),
        1
    );
    let patch_id = lock(&harness.state.patch)
        .unwrap()
        .slot("a")
        .patch_id
        .clone();
    apply_message(
        &harness.state,
        &WorkerEnvelope {
            message_type: "patch_completed".into(),
            data: json!({"patch_id": patch_id, "elapsed_seconds": 0.1}),
        },
    )
    .unwrap();
    assert_eq!(harness.patch("a").state, "stale");

    // Under Manual nothing is sent, as before.
    let harness = Harness::new();
    request_checked(&harness.state, harness.ask("a", input())).unwrap();
    harness.stage_done("a", 0, false, 9.0);
    harness.stage_done("a", 1, false, 9.0);
    measured(&harness, 9.0, 9.0);
    harness.mode("manual");
    harness.messages();
    request_checked(
        &harness.state,
        harness.ask("a", with_strength(input(), 0.4)),
    )
    .unwrap();
    assert_eq!(harness.patch("a").state, "stale");
    // The old run is cancelled; no new request goes out.
    assert!(harness
        .messages()
        .iter()
        .all(|message| message["type"] != "patch_request"));
}

/// The patch's plan with Low light at `strength` ahead of the noise fix and the upscale.
fn with_lowlight(mut input: StartBatchInput, strength: f64) -> StartBatchInput {
    input.step_stages = vec![StepStageSelection {
        step: "lowlight".into(),
        model_id: Some("cidnet_lowlight".into()),
        params: Some(serde_json::Map::from_iter([(
            crate::commands::LOWLIGHT_STRENGTH_PARAM.into(),
            json!(strength),
        )])),
        mask_path: None,
    }];
    input
}

/// An engine that lists Low light, with HVI-CIDNet installed.
fn lowlight_harness() -> Harness {
    let harness = Harness::new();
    {
        let mut engine = lock(&harness.state.engine).unwrap();
        engine
            .as_mut()
            .unwrap()
            .features
            .push("image_lowlight".into());
        let mut catalog = lock(&harness.state.catalog).unwrap();
        let model = catalog
            .models
            .iter_mut()
            .find(|model| model.model_id == "cidnet_lowlight")
            .unwrap();
        model.installed = true;
        model.installed_path = Some("/models/cidnet_lowlight.safetensors".into());
    }
    harness
}

fn picture_path(harness: &Harness, url: &str) -> std::path::PathBuf {
    crate::preview_cache::confined_preview_path(&harness.state.paths.preview_root, url).unwrap()
}

#[test]
fn a_picture_is_not_retained_for_a_different_model() {
    let harness = Harness::new();
    request_checked(&harness.state, harness.ask("a", input())).unwrap();
    harness.stage_done("a", 0, false, 1.0);
    assert!(!harness.patch("a").steps[0].url.is_empty());
    let mut changed = input();
    changed.fix_stages[0].model_id = "nafnet_sidd_width64".into();
    {
        let mut catalog = lock(&harness.state.catalog).unwrap();
        let model = catalog
            .models
            .iter_mut()
            .find(|m| m.model_id == "nafnet_sidd_width64")
            .unwrap();
        model.installed = true;
        model.installed_path = Some(
            harness
                ._directory
                .path()
                .join("photo.png")
                .to_string_lossy()
                .into_owned(),
        );
    }
    request_checked(&harness.state, harness.ask("a", changed)).unwrap();
    let step = harness.patch("a").steps[0].clone();
    assert_eq!(step.model_id, "nafnet_sidd_width64");
    assert!(step.url.is_empty(), "old picture retained: {}", step.url);
}

#[test]
fn later_steps_keep_their_last_picture_until_the_new_one_lands() {
    let harness = Harness::new();
    request_checked(&harness.state, harness.ask("a", two_fixes())).unwrap();
    for index in 0..3 {
        harness.stage_done("a", index, false, 1.0 + index as f64);
    }
    let before = harness.patch("a").steps.clone();
    assert!(before
        .iter()
        .all(|step| step.state == "done" && !step.url.is_empty()));
    // The size changes: nothing is shown any more, and the new run starts from the first step.
    let mut input = two_fixes();
    input.output_scale = 2;
    // Forced, so the run starts whatever its predicted time (the size is not measured yet).
    let mut ask = harness.ask("a", input);
    ask.force = true;
    request_checked(&harness.state, ask).unwrap();
    let patch = harness.patch("a");
    assert_eq!(patch.state, "running");
    for (index, step) in patch.steps.iter().enumerate() {
        // Waiting for its new picture, with the last one still there.
        assert_eq!(step.state, "waiting", "step {index}");
        assert_eq!(step.url, before[index].url, "step {index}");
        assert_eq!((step.width, step.height), (384, 384));
        assert!(picture_path(&harness, &step.url).is_file());
    }
    // A new picture replaces the kept one, whose file goes; the others stay.
    harness.stage_done("a", 0, false, 9.0);
    let patch = harness.patch("a");
    assert_eq!(patch.steps[0].state, "done");
    assert_ne!(patch.steps[0].url, before[0].url);
    assert!(!picture_path(&harness, &before[0].url).exists());
    assert_eq!(patch.steps[1].url, before[1].url);
    assert!(picture_path(&harness, &before[1].url).is_file());
    assert!(picture_path(&harness, &before[2].url).is_file());
}

#[test]
fn a_kept_picture_is_only_for_the_same_photo_place_and_step() {
    let harness = Harness::new();
    request_checked(&harness.state, harness.ask("a", two_fixes())).unwrap();
    for index in 0..3 {
        harness.stage_done("a", index, false, 1.0 + index as f64);
    }
    let before = harness.patch("a").steps.clone();

    // Another place: pictures of the old square are of no use, and their files go.
    let mut ask = harness.ask("a", two_fixes());
    ask.region.x = 320;
    request_checked(&harness.state, ask).unwrap();
    let moved = harness.patch("a");
    assert!(moved.steps.iter().all(|step| step.url.is_empty()));
    for step in &before {
        assert!(!picture_path(&harness, &step.url).exists());
    }
}

#[test]
fn a_picture_does_not_cross_to_another_step_when_a_fix_is_taken_away() {
    let harness = Harness::new();
    request_checked(&harness.state, harness.ask("a", two_fixes())).unwrap();
    for index in 0..3 {
        harness.stage_done("a", index, false, 1.0 + index as f64);
    }
    let before = harness.patch("a").steps.clone();
    // JPEG is unticked: Noise is the first step now, and the upscale the second.
    request_checked(&harness.state, harness.ask("a", input())).unwrap();
    let patch = harness.patch("a");
    assert_eq!(patch.steps.len(), 2);
    assert!(
        patch.steps.iter().all(|step| step.url.is_empty()),
        "{patch:?}"
    );
    for step in &before {
        assert!(!picture_path(&harness, &step.url).exists());
    }
}

#[test]
fn a_slider_request_keeps_no_later_picture() {
    let harness = lowlight_harness();
    request_checked(
        &harness.state,
        harness.ask("a", with_lowlight(input(), 0.5)),
    )
    .unwrap();
    for index in 0..3 {
        harness.stage_done("a", index, false, 1.0);
    }
    let mut ask = harness.ask("a", with_lowlight(input(), 0.6));
    ask.stage_limit = Some(1);
    request_checked(&harness.state, ask).unwrap();
    let patch = harness.patch("a");
    // Low light is mixed again from its picture; the steps after it show nothing old, so the
    // window follows the slider's step.
    assert!(!patch.steps[0].url.is_empty());
    assert!(patch.steps[1].url.is_empty());
    assert!(patch.steps[2].url.is_empty());
}

#[test]
fn a_new_lowlight_strength_is_a_mix() {
    let harness = lowlight_harness();
    request_checked(
        &harness.state,
        harness.ask("a", with_lowlight(input(), 0.5)),
    )
    .unwrap();
    let sent = harness.messages();
    let stages = sent.last().unwrap()["data"]["stages"].as_array().unwrap();
    assert_eq!(stages[0]["kind"], "lowlight");
    assert_eq!(stages[0]["params"]["lowlight_strength"], json!(0.5));
    for index in 0..3 {
        harness.stage_done("a", index, false, 1.0);
    }
    // The analysis takes 5 s on average now; a new strength applies it again and costs
    // nothing, so only the noise fix and the upscale after it count (2 s), and Automatic runs
    // it. Counted as a new analysis it would be 7 s and wait.
    measured(&harness, 1.0, 1.0);
    lock(&harness.state.database)
        .unwrap()
        .record_patch_seconds("cidnet_lowlight", "cpu", 9.0)
        .unwrap();
    request_checked(
        &harness.state,
        harness.ask("a", with_lowlight(input(), 0.8)),
    )
    .unwrap();
    let patch = harness.patch("a");
    assert_eq!(patch.state, "running");
    assert_eq!(patch.estimate_seconds, 0.0);
    let sent = harness.messages();
    let stages = sent.last().unwrap()["data"]["stages"].as_array().unwrap();
    assert_eq!(stages.len(), 3);
    assert_eq!(stages[0]["params"]["lowlight_strength"], json!(0.8));
}

#[test]
fn a_lowlight_step_mixed_again_keeps_its_picture_until_the_new_one_lands() {
    let harness = lowlight_harness();
    request_checked(
        &harness.state,
        harness.ask("a", with_lowlight(input(), 0.5)),
    )
    .unwrap();
    for index in 0..3 {
        harness.stage_done("a", index, false, 1.0);
    }
    let first = harness.patch("a").steps[0].clone();
    assert_eq!(first.state, "done");
    // The slider moves: the window asks for Low light alone, twice before an answer.
    for strength in [0.6, 0.65] {
        let mut ask = harness.ask("a", with_lowlight(input(), strength));
        ask.stage_limit = Some(1);
        request_checked(&harness.state, ask).unwrap();
        let patch = harness.patch("a");
        assert_eq!(patch.state, "running");
        assert_eq!(patch.estimate_seconds, 0.0);
        let step = &patch.steps[0];
        assert_eq!(step.state, "running");
        assert_eq!(step.url, first.url);
        assert_eq!((step.width, step.height), (384, 384));
        assert!(picture_path(&harness, &first.url).is_file());
        // The steps after it changed with it.
        assert_eq!(patch.steps[1].state, "waiting");
        assert!(patch.steps[1].url.is_empty());
    }
    // The new picture replaces the old one, whose file goes.
    harness.stage_done("a", 0, true, 0.2);
    let step = harness.patch("a").steps[0].clone();
    assert_eq!(step.state, "done");
    assert_ne!(step.url, first.url);
    assert!(picture_path(&harness, &step.url).is_file());
    assert!(!picture_path(&harness, &first.url).exists());
    // Let go at the same value: the whole plan, and Low light is mixed again from its picture.
    request_checked(
        &harness.state,
        harness.ask("a", with_lowlight(input(), 0.65)),
    )
    .unwrap();
    let patch = harness.patch("a");
    assert_eq!(patch.state, "running");
    assert_eq!(patch.steps[0].url, step.url);
}

#[test]
fn moving_the_square_after_the_analysis_is_estimated_as_a_new_mix_until_it_is_released() {
    let harness = lowlight_harness();
    measured(&harness, 1.0, 1.0);
    lock(&harness.state.database)
        .unwrap()
        .record_patch_seconds("cidnet_lowlight", "cpu", 9.0)
        .unwrap();
    let moved = |x: u32| {
        let mut ask = harness.ask("a", with_lowlight(input(), 0.5));
        ask.region.x = x;
        request_checked(&harness.state, ask).unwrap();
        harness.patch("a")
    };
    // No analysis yet: 9 s for it, 1 s for the noise fix and 1 s for the upscale.
    let patch = moved(160);
    assert_eq!(
        (patch.state.as_str(), patch.estimate_seconds),
        ("stale", 11.0)
    );
    let mut ask = harness.ask("a", with_lowlight(input(), 0.5));
    ask.force = true;
    request_checked(&harness.state, ask).unwrap();
    harness.stage_done("a", 0, false, 9.0);
    // The engine keeps the analysis: the square elsewhere costs the mix (not measured yet,
    // so nothing) and the two steps after it.
    let patch = moved(320);
    assert_eq!(patch.state, "running");
    harness.stage_done("a", 0, true, 0.4);
    let patch = moved(0);
    assert_eq!(patch.state, "running");
    // The analysis is still 9 s when it has to be made again: the mix did not count there.
    assert_eq!(
        lock(&harness.state.database)
            .unwrap()
            .patch_seconds("cidnet_lowlight", "cpu")
            .unwrap(),
        Some(9.0)
    );
    harness.mode("manual");
    let patch = moved(64);
    assert_eq!(
        (patch.state.as_str(), patch.estimate_seconds),
        ("stale", 2.4)
    );
    harness.mode("auto");

    // Switching the patch off drops the analysis in the engine: the full analysis again.
    switched_off(&harness.state);
    let patch = moved(96);
    assert_eq!(
        (patch.state.as_str(), patch.estimate_seconds),
        ("stale", 11.0)
    );

    // So does a job.
    let mut ask = harness.ask("a", with_lowlight(input(), 0.5));
    ask.force = true;
    request_checked(&harness.state, ask).unwrap();
    harness.stage_done("a", 0, false, 9.0);
    assert_eq!(moved(128).state, "running");
    job_dispatched(&harness.state);
    let patch = moved(160);
    assert_eq!(
        (patch.state.as_str(), patch.estimate_seconds),
        ("stale", 11.0)
    );
}

fn with_kandinsky(harness: &Harness, installed: bool) -> StartBatchInput {
    let path = harness._directory.path().join("kandinsky_imagesr_2");
    std::fs::create_dir_all(&path).unwrap();
    for model in &mut lock(&harness.state.catalog).unwrap().photo_models {
        if model.model_id == KANDINSKY {
            model.installed = installed;
            model.installed_path = installed.then(|| path.to_string_lossy().into_owned());
        }
    }
    lock(&harness.state.engine)
        .unwrap()
        .as_mut()
        .unwrap()
        .features
        .push("image_kandinsky_sr".into());
    let mut input = input();
    input.model_id = KANDINSKY.into();
    input.output_scale = 2;
    input.primary_params = Some(serde_json::Map::from_iter([(
        "creativity".into(),
        json!(6),
    )]));
    input
}

#[test]
fn an_untimed_photo_bundle_waits_for_a_click() {
    let harness = Harness::new();
    let input = with_kandinsky(&harness, true);
    // Untimed: waits for `Update preview`, with no time on the button, though the fix is quick.
    harness
        .state
        .database
        .lock()
        .unwrap()
        .record_patch_seconds(NOISE, "cpu", 1.0)
        .unwrap();
    request_checked(&harness.state, harness.ask("a", input.clone())).unwrap();
    let patch = harness.patch("a");
    assert_eq!(patch.state, "stale");
    assert_eq!(patch.estimate_seconds, 0.0);
    assert!(harness.messages().is_empty());
    // The button runs it; the stage carries the creativity and the bundle directory.
    let mut ask = harness.ask("a", input.clone());
    ask.force = true;
    request_checked(&harness.state, ask).unwrap();
    let sent = harness.messages();
    let stages = sent[0]["data"]["stages"].as_array().unwrap();
    let primary = stages
        .iter()
        .find(|stage| stage["role"] == "primary")
        .unwrap();
    assert_eq!(primary["model_id"], KANDINSKY);
    assert_eq!(primary["params"], json!({"creativity": 6}));
    // `Always update by itself` runs it untimed.
    harness.mode("live");
    request_checked(&harness.state, harness.ask("a", input.clone())).unwrap();
    assert_eq!(harness.patch("a").state, "running");
    // Timed at 3 s: the 5 s rule decides, as for every step; at 30 s it waits with its time.
    let harness_b = Harness::new();
    let input_b = with_kandinsky(&harness_b, true);
    {
        let database = lock(&harness_b.state.database).unwrap();
        database.record_patch_seconds(NOISE, "cpu", 1.0).unwrap();
        database
            .record_patch_seconds(&timing_key(KANDINSKY, 2, 384), "cpu", 3.0)
            .unwrap();
    }
    request_checked(&harness_b.state, harness_b.ask("a", input_b.clone())).unwrap();
    assert_eq!(harness_b.patch("a").state, "running");
    let harness_c = Harness::new();
    let input_c = with_kandinsky(&harness_c, true);
    {
        let database = lock(&harness_c.state.database).unwrap();
        database.record_patch_seconds(NOISE, "cpu", 1.0).unwrap();
        database
            .record_patch_seconds(&timing_key(KANDINSKY, 2, 384), "cpu", 30.0)
            .unwrap();
    }
    request_checked(&harness_c.state, harness_c.ask("a", input_c)).unwrap();
    assert_eq!(harness_c.patch("a").state, "stale");
    assert_eq!(harness_c.patch("a").estimate_seconds, 31.0);
}

#[test]
fn a_photo_bundle_is_timed_per_mode_and_a_new_creativity_runs_it_again() {
    assert_eq!(timing_key(KANDINSKY, 1, 384), format!("{KANDINSKY}@x1"));
    assert_eq!(timing_key(KANDINSKY, 3, 384), format!("{KANDINSKY}@x4"));
    assert_eq!(
        timing_key(KANDINSKY, 4, 512),
        format!("{KANDINSKY}@x4@512px")
    );
    assert_eq!(timing_key(UPSCALER, 2, 384), UPSCALER);
    let harness = Harness::new();
    let mut input = with_kandinsky(&harness, true);
    {
        let database = lock(&harness.state.database).unwrap();
        database.record_patch_seconds(NOISE, "cpu", 0.5).unwrap();
        // 2 s for its one tile at x2, 8 s for its four at x4.
        database
            .record_patch_seconds(&timing_key(KANDINSKY, 2, 384), "cpu", 2.0)
            .unwrap();
        database
            .record_patch_seconds(&timing_key(KANDINSKY, 4, 384), "cpu", 8.0)
            .unwrap();
    }
    request_checked(&harness.state, harness.ask("a", input.clone())).unwrap();
    assert_eq!(harness.patch("a").state, "running");
    // Its answer is kept under its mode, and the engine's cached answers are not times.
    harness.stage_done("a", 0, true, 0.1);
    harness.stage_done("a", 1, false, 4.0);
    assert_eq!(
        lock(&harness.state.database)
            .unwrap()
            .patch_seconds(&timing_key(KANDINSKY, 2, 384), "cpu")
            .unwrap(),
        Some(3.0)
    );
    // Another creativity is another picture: estimated again, not as a free mix.
    input.primary_params = Some(serde_json::Map::from_iter([(
        "creativity".into(),
        json!(2),
    )]));
    input.output_scale = 4;
    request_checked(&harness.state, harness.ask("a", input)).unwrap();
    let patch = harness.patch("a");
    assert_eq!(patch.state, "stale");
    assert_eq!(patch.estimate_seconds, 8.5);
}

#[test]
fn a_missing_kandinsky_stops_the_patch_before_it() {
    let harness = Harness::new();
    harness.mode("live");
    let input = with_kandinsky(&harness, false);
    request_checked(&harness.state, harness.ask("a", input)).unwrap();
    let patch = harness.patch("a");
    assert_eq!(patch.steps.last().unwrap().state, "missing");
    let sent = harness.messages();
    assert_eq!(sent[0]["data"]["stages"].as_array().unwrap().len(), 1);
}

#[test]
fn timings_are_the_mean_of_the_last_three_real_runs() {
    let harness = Harness::new();
    {
        let database = lock(&harness.state.database).unwrap();
        for seconds in [2.0, 4.0, 6.0] {
            database
                .record_patch_seconds(NOISE, "cpu", seconds)
                .unwrap();
        }
        assert_eq!(database.patch_seconds(NOISE, "cpu").unwrap(), Some(4.0));
        assert_eq!(database.patch_seconds(NOISE, "mps").unwrap(), None);
        assert_eq!(
            database
                .estimate_request_seconds("{}", &sample_media())
                .unwrap(),
            None
        );
    }
    request_checked(&harness.state, harness.ask("a", input())).unwrap();
    // An answer from the cache changes nothing.
    harness.stage_done("a", 0, true, 30.0);
    // A real run does.
    harness.stage_done("a", 0, false, 8.0);
    let database = lock(&harness.state.database).unwrap();
    assert_eq!(database.patch_seconds(NOISE, "cpu").unwrap(), Some(6.0));
    // Four runs: the oldest drops out.
    database.record_patch_seconds(NOISE, "cpu", 10.0).unwrap();
    assert_eq!(database.patch_seconds(NOISE, "cpu").unwrap(), Some(8.0));
}

fn sample_media() -> crate::types::MediaItem {
    crate::types::MediaItem {
        id: "m".into(),
        path: "p".into(),
        name: "n".into(),
        kind: "image".into(),
        width: 100,
        height: 100,
        frame_count: 1,
        fps: 0.0,
        image_sequence: false,
        beside_folder: None,
        sequence_fps: None,
        duration_seconds: 0.0,
        preview_data_url: String::new(),
        thumbnail_data_url: String::new(),
        probe_status: "ready".into(),
        hdr_format: String::new(),
        audio_warning: String::new(),
        has_audio: true,
        field_order: String::new(),
        repair_marks: 0,
        repair_rev: 0,
        remove_marks: 0,
        remove_rev: 0,
        step_areas: Default::default(),
        own_settings: None,
        scan: None,
        skip_reason: None,
        source_format: None,
        bits: None,
        raw_cfa: None,
        fits: None,
        remove_generative: None,
        proxy: None,
        probe_error_code: None,
        repair_found: 0,
        error: String::new(),
        selected: false,
    }
}

#[test]
fn variant_b_swaps_one_model_and_leaves_a_alone() {
    let harness = Harness::new();
    let mut ask = harness.ask("b", input());
    ask.replace = Some(PatchReplace {
        slot: "b".into(),
        fix: "noise".into(),
        model_id: JPEG.into(),
    });
    // JPEG is not a noise model, so the swap is refused the way Start refuses it.
    assert!(request_checked(&harness.state, ask).is_err());
    let mut ask = harness.ask("a", input());
    ask.replace = Some(PatchReplace {
        slot: "b".into(),
        fix: "upscale".into(),
        model_id: "hat_l_x4_imagenet".into(),
    });
    request_checked(&harness.state, ask).unwrap();
    assert_eq!(harness.patch("a").steps[1].model_id, UPSCALER);
    // B's own request carries the other model; it is not installed, so the run stops there.
    let mut ask = harness.ask("b", input());
    ask.replace = Some(PatchReplace {
        slot: "b".into(),
        fix: "upscale".into(),
        model_id: "hat_l_x4_imagenet".into(),
    });
    request_checked(&harness.state, ask).unwrap();
    let steps = harness.patch("b").steps;
    assert_eq!(steps[1].model_id, "hat_l_x4_imagenet");
    assert_eq!(steps[1].state, "missing");
}

#[test]
fn cancelling_a_slot_stops_its_run() {
    let harness = Harness::new();
    request_checked(&harness.state, harness.ask("a", input())).unwrap();
    let id = harness.messages()[0]["data"]["patch_id"].clone();
    cancel_checked(&harness.state, "a").unwrap();
    let sent = harness.messages();
    assert_eq!(sent[0]["data"]["job_id"], id);
    assert_eq!(harness.patch("a").state, "idle");
    assert!(cancel_checked(&harness.state, "c").is_err());
}

#[test]
fn a_late_message_of_a_cancelled_run_changes_nothing() {
    let harness = Harness::new();
    request_checked(&harness.state, harness.ask("a", input())).unwrap();
    let patch_id = lock(&harness.state.patch)
        .unwrap()
        .slot("a")
        .patch_id
        .clone();
    cancel_checked(&harness.state, "a").unwrap();
    assert_eq!(harness.patch("a").state, "idle");
    for (kind, data) in [
        ("patch_started", json!({"patch_id": patch_id})),
        (
            "patch_stage",
            json!({"patch_id": patch_id, "stage_index": 0, "stage_count": 2, "state": "running"}),
        ),
    ] {
        let envelope = WorkerEnvelope {
            message_type: kind.into(),
            data,
        };
        apply_message(&harness.state, &envelope).unwrap();
    }
    let patch = harness.patch("a");
    assert_eq!(patch.state, "idle", "a cancelled run started again");
    assert!(patch.steps.iter().all(|step| step.state != "running"));
}

mod repair {
    use super::*;
    use crate::repair_mask::{RepairStroke, StrokeMode};

    fn dot(x: f64) -> RepairStroke {
        RepairStroke {
            mode: StrokeMode::Paint,
            size: 12.0,
            points: vec![x, 300.0],
        }
    }

    fn painted(harness: &Harness, strokes: &[RepairStroke]) {
        crate::commands::set_repair_strokes_checked(&harness.state, "media", strokes).unwrap();
    }

    fn with_repair(mut input: StartBatchInput) -> StartBatchInput {
        input.step_stages = vec![StepStageSelection {
            step: "repair".into(),
            ..StepStageSelection::default()
        }];
        input
    }

    fn harness() -> Harness {
        let harness = Harness::new();
        lock(&harness.state.engine)
            .unwrap()
            .as_mut()
            .unwrap()
            .features
            .push("image_repair".into());
        harness
    }

    fn sent_stages(harness: &Harness) -> Vec<Value> {
        let sent = harness.messages();
        sent.last().unwrap()["data"]["stages"]
            .as_array()
            .unwrap()
            .clone()
    }

    #[test]
    fn a_photo_without_paint_leaves_the_step_out_of_its_patch() {
        let harness = harness();
        request_checked(&harness.state, harness.ask("a", with_repair(input()))).unwrap();
        let stages = sent_stages(&harness);
        assert!(stages.iter().all(|stage| stage["kind"] != "repair"));
        assert_eq!(harness.patch("a").steps.len(), 2);
    }

    #[test]
    fn the_patch_runs_the_repair_with_the_photos_mask() {
        let harness = harness();
        painted(&harness, &[dot(400.0)]);
        request_checked(&harness.state, harness.ask("a", with_repair(input()))).unwrap();
        let stages = sent_stages(&harness);
        assert_eq!(stages[0]["kind"], "repair");
        assert_eq!(stages[0]["step"], "repair");
        let mask = std::path::PathBuf::from(stages[0]["mask_path"].as_str().unwrap());
        assert_eq!(
            mask,
            crate::repair_mask::masks_root(&harness.state.paths.next_root)
                .join("paint-media-repair-1.png")
        );
        assert!(mask.is_file());
        assert_eq!(stages[1]["fix"], "noise");
        assert_eq!(harness.patch("a").steps[0].kind, "repair");
    }

    #[test]
    fn more_paint_runs_the_repair_and_the_steps_after_it_again() {
        let harness = harness();
        painted(&harness, &[dot(400.0)]);
        request_checked(&harness.state, harness.ask("a", with_repair(input()))).unwrap();
        for index in 0..3 {
            harness.stage_done("a", index, false, 1.0);
        }
        harness.messages();
        // A fix changed after the repair: the repair is still shown and only the rest waits.
        request_checked(&harness.state, harness.ask("a", with_repair(two_fixes()))).unwrap();
        let steps = harness.patch("a").steps;
        assert_eq!(steps[0].state, "done");
        assert!(steps[1..].iter().all(|step| step.state == "waiting"));
        for index in 0..4 {
            harness.stage_done("a", index, false, 1.0);
        }
        harness.messages();

        // More paint is a new mask: the repair and every step after it run again.
        painted(&harness, &[dot(400.0), dot(900.0)]);
        request_checked(&harness.state, harness.ask("a", with_repair(two_fixes()))).unwrap();
        let stages = sent_stages(&harness);
        assert!(stages[0]["mask_path"]
            .as_str()
            .unwrap()
            .ends_with("paint-media-repair-2.png"));
        let steps = harness.patch("a").steps;
        assert!(steps.iter().all(|step| step.state == "waiting"));
        assert_eq!(harness.patch("a").state, "running");
    }
}

fn with_dereflect(mut input: StartBatchInput) -> StartBatchInput {
    input.device = "mps".into();
    input.step_stages = vec![StepStageSelection {
        step: "dereflect".into(),
        model_id: Some("windowseat_q2".into()),
        params: None,
        mask_path: None,
    }];
    input
}

/// An engine that lists Reflections, with WindowSeat Q2's files in the model folder (sparse
/// files of the catalog's sizes: the host checks sizes, the engine checks contents).
fn dereflect_harness() -> Harness {
    let harness = Harness::new();
    lock(&harness.state.settings).unwrap().device_id = "mps".into();
    lock(&harness.state.capabilities)
        .unwrap()
        .devices
        .push(crate::types::DeviceInfo {
            id: "mps".into(),
            device_type: "mps".into(),
            total_memory: 16 << 30,
            free_memory: 12 << 30,
            is_integrated: true,
            ..Default::default()
        });
    lock(&harness.state.engine)
        .unwrap()
        .as_mut()
        .unwrap()
        .features
        .push("image_dereflect".into());
    let model_root = harness.state.model_root();
    let models = crate::editing::step_models_in(&model_root).unwrap();
    let q2 = models
        .iter()
        .find(|model| model.model_id == "windowseat_q2")
        .unwrap();
    let folder = model_root.join(&q2.family);
    std::fs::create_dir_all(&folder).unwrap();
    for file in &q2.files {
        std::fs::File::create(folder.join(&file.filename))
            .unwrap()
            .set_sparse_len(file.size_bytes)
            .unwrap();
    }
    harness
}

#[test]
fn reflections_wait_for_a_click_and_a_kept_tile_costs_nothing() {
    let harness = dereflect_harness();
    measured(&harness, 1.0, 1.0);
    // The 2000 x 1500 photo has two tiles of 1500 px, at x 0 and 500.
    let at = |x: u32, y: u32, force: bool| {
        let mut ask = harness.ask("a", with_dereflect(input()));
        ask.region = PatchRegion {
            x,
            y,
            width: 384,
            height: 384,
        };
        ask.force = force;
        request_checked(&harness.state, ask).unwrap();
        harness.patch("a")
    };
    // Not measured: it waits under Automatic, with no time.
    let patch = at(0, 0, false);
    assert_eq!(
        (patch.state.as_str(), patch.estimate_seconds),
        ("stale", 0.0)
    );
    assert_eq!(patch.steps[0].kind, "dereflect");
    assert_eq!(patch.steps[0].model_id, "windowseat_q2");
    // `Update preview` runs it, with the bundle's folder as the stage's model.
    assert_eq!(at(0, 0, true).state, "running");
    let sent = harness.messages();
    let stage = &sent.last().unwrap()["data"]["stages"][0];
    assert_eq!(stage["step"], "dereflect");
    assert!(stage["model_path"]
        .as_str()
        .unwrap()
        .ends_with("windowseat-reflection"));
    harness.stage_done("a", 0, false, 12.0);
    // Inside the tile it ran: nothing to run, and the two fast steps after it go by themselves.
    let patch = at(0, 400, false);
    assert_eq!(
        (patch.state.as_str(), patch.estimate_seconds),
        ("running", 0.0)
    );
    harness.stage_done("a", 0, true, 0.1);
    // In the other tile: 12 s for it and 1 s each for the noise fix and the upscale.
    let patch = at(1600, 0, false);
    assert_eq!(
        (patch.state.as_str(), patch.estimate_seconds),
        ("stale", 14.0)
    );
    // `Always update by itself` runs it.
    harness.mode("live");
    assert_eq!(at(1600, 0, false).state, "running");
    harness.mode("auto");
    // A job lets the engine drop the tiles: the first square waits again.
    job_dispatched(&harness.state);
    assert_eq!(at(0, 400, false).state, "stale");
}

fn reflections_request(harness: &Harness, force: bool, x: u32, y: u32) -> Value {
    let mut ask = harness.ask("a", with_dereflect(input()));
    ask.region = PatchRegion {
        x,
        y,
        width: 384,
        height: 384,
    };
    ask.force = force;
    request_checked(&harness.state, ask).unwrap();
    harness.messages().pop().unwrap()
}

#[test]
fn a_request_allows_reflections_tiles_only_when_the_setting_or_a_click_does() {
    let harness = dereflect_harness();
    measured(&harness, 1.0, 1.0);
    // Update preview (forced) under Automatic: allowed.
    let forced = reflections_request(&harness, true, 0, 0);
    assert_eq!(forced["data"]["may_run_tiles"], true);
    harness.stage_done("a", 0, false, 12.0);
    // The host believes the tile held, so Automatic runs the square by itself: not allowed to
    // run a tile if the engine no longer has it.
    let by_itself = reflections_request(&harness, false, 0, 400);
    assert_eq!(by_itself["data"]["may_run_tiles"], false);
    // Always update by itself: the person chose it.
    harness.mode("live");
    assert_eq!(
        reflections_request(&harness, false, 0, 400)["data"]["may_run_tiles"],
        true
    );
    harness.mode("manual");
    assert_eq!(
        reflections_request(&harness, true, 0, 400)["data"]["may_run_tiles"],
        true
    );
}

#[test]
fn a_stale_answer_makes_the_host_forget_the_tiles_and_wait_for_the_click() {
    let harness = dereflect_harness();
    measured(&harness, 1.0, 1.0);
    let at = |x: u32, y: u32, force: bool| {
        let mut ask = harness.ask("a", with_dereflect(input()));
        ask.region = PatchRegion {
            x,
            y,
            width: 384,
            height: 384,
        };
        ask.force = force;
        request_checked(&harness.state, ask).unwrap();
        harness.patch("a")
    };
    assert_eq!(at(0, 0, true).state, "running");
    harness.stage_done("a", 0, false, 12.0);
    // The idle release dropped the tiles; the host does not know, and runs the square.
    assert_eq!(at(0, 400, false).state, "running");
    assert!(!lock(&harness.state.patch).unwrap().tiles.is_empty());
    let patch_id = lock(&harness.state.patch).unwrap().a.patch_id.clone();
    let step_running = WorkerEnvelope {
        message_type: "patch_stage".into(),
        data: json!({"patch_id": patch_id, "stage_index": 0, "stage_count": 3, "state": "running"}),
    };
    apply_message(&harness.state, &step_running).unwrap();
    // The engine answers stale: it ran nothing.
    let stale = WorkerEnvelope {
        message_type: "patch_completed".into(),
        data: json!({"patch_id": patch_id, "elapsed_seconds": 0.1, "stale": true}),
    };
    apply_message(&harness.state, &stale).unwrap();
    let patch = harness.patch("a");
    assert_eq!(patch.state, "stale");
    assert!(patch.steps.iter().all(|step| step.state != "running"));
    assert!(lock(&harness.state.patch).unwrap().tiles.is_empty());
    assert!(!lock(&harness.state.patch).unwrap().a.running);
    // The next square waits for the click again, like any square whose tile is not held.
    assert_eq!(at(0, 400, false).state, "stale");
    // A completed run that is not stale still ends ready.
    assert_eq!(at(0, 400, true).state, "running");
    let patch_id = lock(&harness.state.patch).unwrap().a.patch_id.clone();
    let done = WorkerEnvelope {
        message_type: "patch_completed".into(),
        data: json!({"patch_id": patch_id, "elapsed_seconds": 0.1, "stale": false}),
    };
    apply_message(&harness.state, &done).unwrap();
    assert_eq!(harness.patch("a").state, "ready");
}

mod remove {
    use super::*;
    use crate::repair_mask::{RepairStroke, StrokeMode};

    fn dot(x: f64, y: f64) -> RepairStroke {
        RepairStroke {
            mode: StrokeMode::Paint,
            size: 60.0,
            points: vec![x, y],
        }
    }

    fn painted(harness: &Harness, strokes: &[RepairStroke]) {
        crate::commands::set_step_strokes_checked(&harness.state, "media", "remove", strokes)
            .unwrap();
    }

    fn with_remove(mut input: StartBatchInput, method: &str) -> StartBatchInput {
        input.step_stages = vec![StepStageSelection {
            step: "remove".into(),
            model_id: None,
            params: Some(serde_json::from_value(json!({ "remove_method": method })).unwrap()),
            mask_path: None,
        }];
        input
    }

    fn remove_harness(with_migan: bool) -> Harness {
        let harness = Harness::new();
        lock(&harness.state.engine)
            .unwrap()
            .as_mut()
            .unwrap()
            .features
            .extend([
                "image_remove_objects".into(),
                "image_remove_objects_model".into(),
                "patch_remove".into(),
            ]);
        if with_migan {
            let model = harness._directory.path().join("migan.onnx");
            std::fs::write(&model, "migan").unwrap();
            for item in &mut lock(&harness.state.catalog).unwrap().models {
                if item.model_id == "migan" {
                    item.installed = true;
                    item.installed_path = Some(model.to_string_lossy().into_owned());
                }
            }
        }
        harness
    }

    #[test]
    fn remove_uses_the_rev_mask_and_waits_for_first_click_then_separates_methods() {
        let harness = remove_harness(true);
        measured(&harness, 1.0, 1.0);
        painted(&harness, &[dot(200.0, 200.0), dot(1500.0, 200.0)]);
        let ask_at = |x: u32, y: u32, method: &str, force: bool| {
            let mut ask = harness.ask("a", with_remove(input(), method));
            ask.region = PatchRegion {
                x,
                y,
                width: 384,
                height: 384,
            };
            ask.force = force;
            request_checked(&harness.state, ask).unwrap();
            harness.patch("a")
        };

        // Untimed classic waits for its first click with 0 estimate.
        let untimed = ask_at(100, 100, "classic", false);
        assert_eq!(
            (untimed.state.as_str(), untimed.estimate_seconds),
            ("stale", 0.0)
        );
        // Update preview runs it with remove_rev mask file and may_run_remove=true.
        assert_eq!(ask_at(100, 100, "classic", true).state, "running");
        let req = harness.messages().pop().unwrap();
        assert_eq!(req["data"]["may_run_remove"], true);
        assert!(req["data"]["stages"][0]["mask_path"]
            .as_str()
            .unwrap()
            .ends_with("paint-media-remove-1.png"));

        // Progress done/total updates on running and resets on done.
        let patch_id = lock(&harness.state.patch).unwrap().a.patch_id.clone();
        apply_message(
            &harness.state,
            &WorkerEnvelope {
                message_type: "patch_stage".into(),
                data: json!({
                    "patch_id": patch_id, "stage_index": 0, "stage_count": 3,
                    "state": "running", "done": 2, "total": 5,
                }),
            },
        )
        .unwrap();
        let running_step = &harness.patch("a").steps[0];
        assert_eq!(
            (
                running_step.state.as_str(),
                running_step.done,
                running_step.total
            ),
            ("running", 2, 5)
        );

        // Slow classic (8s) is recorded under remove:classic.
        harness.stage_done("a", 0, false, 8.0);
        assert_eq!(
            lock(&harness.state.database)
                .unwrap()
                .patch_seconds("remove:classic", "cpu")
                .unwrap(),
            Some(8.0)
        );
        assert_eq!(
            (
                harness.patch("a").steps[0].done,
                harness.patch("a").steps[0].total
            ),
            (0, 0)
        );

        // Moving inside the already-filled object runs by itself with may_run_remove=false.
        let inside = ask_at(120, 120, "classic", false);
        assert_eq!(inside.state, "running");
        assert_eq!(
            harness.messages().pop().unwrap()["data"]["may_run_remove"],
            false
        );
        harness.stage_done("a", 0, true, 0.02);

        // Moving to the second, unfilled object waits with estimate 8 + 1 + 1 = 10 s.
        let second = ask_at(1400, 100, "classic", false);
        assert_eq!(
            (second.state.as_str(), second.estimate_seconds),
            ("stale", 10.0)
        );

        // Switching to GAN is kept apart (remove:gan is untimed), so it waits with 0.0.
        let gan = ask_at(100, 100, "gan", false);
        assert_eq!((gan.state.as_str(), gan.estimate_seconds), ("stale", 0.0));
        assert_eq!(ask_at(100, 100, "gan", true).state, "running");
        harness.stage_done("a", 0, false, 2.0);
        assert_eq!(
            lock(&harness.state.database)
                .unwrap()
                .patch_seconds("remove:gan", "cpu")
                .unwrap(),
            Some(2.0)
        );
        // Fast GAN (2 + 1 + 1 = 4 <= 5s) runs by itself on the second object.
        let gan_fast = ask_at(1400, 100, "gan", false);
        assert_eq!(gan_fast.state, "running");
        assert_eq!(
            harness.messages().pop().unwrap()["data"]["may_run_remove"],
            true
        );

        // New paint (remove_rev=2) invalidates the step and sends paint-media-remove-2.png.
        painted(
            &harness,
            &[dot(200.0, 200.0), dot(1500.0, 200.0), dot(900.0, 200.0)],
        );
        assert_eq!(ask_at(100, 100, "gan", false).state, "running");
        let req2 = harness.messages().pop().unwrap();
        assert!(req2["data"]["stages"][0]["mask_path"]
            .as_str()
            .unwrap()
            .ends_with("paint-media-remove-2.png"));
    }

    #[test]
    fn remove_missing_migan_marks_step_missing_and_note_does_not_poison_timing() {
        let harness = remove_harness(false);
        measured(&harness, 1.0, 1.0);
        painted(&harness, &[dot(200.0, 200.0)]);
        request_checked(
            &harness.state,
            harness.ask("a", with_remove(input(), "auto")),
        )
        .unwrap();
        let step = &harness.patch("a").steps[0];
        assert_eq!(
            (step.state.as_str(), step.model_id.as_str()),
            ("missing", "migan")
        );

        // Classic on a square with no paint runs immediately and note does not record 0s timing.
        let mut far = harness.ask("a", with_remove(input(), "classic"));
        far.region = PatchRegion {
            x: 1500,
            y: 1000,
            width: 384,
            height: 384,
        };
        request_checked(&harness.state, far).unwrap();
        assert_eq!(harness.patch("a").state, "running");
        let patch_id = lock(&harness.state.patch).unwrap().a.patch_id.clone();
        apply_message(
            &harness.state,
            &WorkerEnvelope {
                message_type: "patch_stage".into(),
                data: json!({
                    "patch_id": patch_id, "stage_index": 0, "stage_count": 3,
                    "state": "done",
                    "png_base64": base64::engine::general_purpose::STANDARD.encode("\u{89}PNG0"),
                    "width": 1, "height": 1,
                    "elapsed_seconds": 0.001, "cached": false,
                    "note": "No paint in this square.",
                }),
            },
        )
        .unwrap();
        assert_eq!(harness.patch("a").steps[0].note, "No paint in this square.");
        assert_eq!(
            lock(&harness.state.database)
                .unwrap()
                .patch_seconds("remove:classic", "cpu")
                .unwrap(),
            None
        );
    }
}

#[test]
fn uninstalled_text_and_cutout_steps_do_not_block_downstream_patch_stages() {
    let harness = Harness::new();
    lock(&harness.state.engine)
        .unwrap()
        .as_mut()
        .unwrap()
        .features
        .extend([
            "image_text".into(),
            "image_sharpen".into(),
            "image_background_removal".into(),
        ]);
    measured(&harness, 1.0, 1.0);
    let mut ask_input = input();
    ask_input.step_stages = vec![
        StepStageSelection {
            step: "text".into(),
            model_id: None,
            params: None,
            mask_path: None,
        },
        StepStageSelection {
            step: "sharpen".into(),
            model_id: None,
            params: None,
            mask_path: None,
        },
        StepStageSelection {
            step: "remove_background".into(),
            model_id: Some("birefnet_general".into()),
            params: None,
            mask_path: None,
        },
    ];
    let mut ask = harness.ask("a", ask_input);
    ask.force = true;
    request_checked(&harness.state, ask).unwrap();
    let patch = harness.patch("a");
    assert_eq!(patch.state, "running");
    assert!(patch.steps.iter().all(|step| step.state != "missing"));
    let sent = harness.messages().pop().unwrap();
    let stages = sent["data"]["stages"].as_array().unwrap();
    assert!(stages.iter().any(|stage| stage["step"] == "sharpen"));
}

#[test]
fn hipc_engine_started_resets_running_steps_back_to_waiting() {
    let harness = Harness::new();
    measured(&harness, 1.0, 1.0);
    let mut ask = harness.ask("a", input());
    ask.force = true;
    request_checked(&harness.state, ask).unwrap();
    let patch_id = lock(&harness.state.patch).unwrap().a.patch_id.clone();
    apply_message(
        &harness.state,
        &crate::types::WorkerEnvelope {
            message_type: "patch_stage".into(),
            data: json!({
                "patch_id": patch_id,
                "stage_index": 0,
                "state": "running",
                "done": 1,
                "total": 4
            }),
        },
    )
    .unwrap();
    assert!(harness
        .patch("a")
        .steps
        .iter()
        .any(|s| s.state == "running"));

    engine_started(&harness.state);
    let patch = harness.patch("a");
    assert_eq!(patch.state, "idle");
    assert!(
        patch
            .steps
            .iter()
            .all(|s| s.state != "running" && s.done == 0 && s.total == 0),
        "running steps must be reset on engine restart: {:?}",
        patch.steps
    );
}

#[test]
fn truncated_prefix_without_primary_sends_output_scale_one() {
    let harness = Harness::new();
    let mut ask_input = input();
    ask_input.output_scale = 2;
    ask_input.fix_stages.push(FixStageSelection {
        fix: "colour".into(),
        model_id: "ddcolor_modelscope".into(),
        ..Default::default()
    });
    request_checked(&harness.state, harness.ask("a", ask_input)).unwrap();
    let sent = harness.messages();
    let request = sent.iter().find(|m| m["type"] == "patch_request").unwrap();
    let stages = request["data"]["stages"].as_array().unwrap();
    assert_eq!(stages.len(), 1);
    assert_eq!(stages[0]["fix"], "noise");
    assert_eq!(request["data"]["output_scale"], 1);
    let steps = harness.patch("a").steps;
    assert_eq!(steps[1].state, "missing");
    assert_eq!(steps[1].model_id, "ddcolor_modelscope");
}

#[test]
fn configurable_patch_sizes_up_to_768_are_accepted_and_stepped_down_region_updates_snapshot() {
    let harness = Harness::new();
    let mut ask = harness.ask("a", input());
    ask.region = PatchRegion {
        x: 64,
        y: 64,
        width: 768,
        height: 768,
    };
    ask.force = true;
    request_checked(&harness.state, ask).unwrap();
    let sent = harness.messages().pop().unwrap();
    assert_eq!(sent["data"]["region"]["width"], 768);
    assert_eq!(sent["data"]["region"]["height"], 768);

    let patch_id = lock(&harness.state.patch).unwrap().a.patch_id.clone();
    apply_message(
        &harness.state,
        &WorkerEnvelope {
            message_type: "patch_completed".into(),
            data: json!({
                "patch_id": patch_id,
                "elapsed_seconds": 1.2,
                "stale": false,
                "region": { "x": 256, "y": 256, "width": 384, "height": 384 }
            }),
        },
    )
    .unwrap();
    let patch = harness.patch("a");
    assert_eq!(patch.state, "ready");
    assert_eq!(
        patch.region,
        Some(PatchRegion {
            x: 256,
            y: 256,
            width: 384,
            height: 384,
        })
    );

    let mut oversized = harness.ask("a", input());
    oversized.region.width = 800;
    oversized.region.height = 800;
    assert!(request_checked(&harness.state, oversized).is_err());
}

#[test]
fn fast_preview_decoder_marks_taef1_missing_when_kandinsky_is_installed_without_taef1() {
    let harness = Harness::new();
    {
        let mut engine = lock(&harness.state.engine).unwrap();
        engine
            .as_mut()
            .unwrap()
            .features
            .push("image_kandinsky_sr".into());
        let mut catalog = lock(&harness.state.catalog).unwrap();
        let bundle = catalog
            .photo_models
            .iter_mut()
            .find(|m| m.model_id == KANDINSKY)
            .unwrap();
        bundle.installed = true;
        bundle.installed_path = Some(harness._directory.path().to_string_lossy().into_owned());
        if let Some(taef1) = catalog
            .step_downloads
            .iter_mut()
            .find(|m| m.model_id == "taef1")
        {
            taef1.installed = false;
        }
    }
    let mut ask_input = input();
    ask_input.model_id = KANDINSKY.into();
    let mut params = serde_json::Map::new();
    params.insert("fast_preview_decoder".into(), json!(true));
    ask_input.primary_params = Some(params);

    let mut ask = harness.ask("a", ask_input.clone());
    ask.force = true;
    request_checked(&harness.state, ask).unwrap();
    let steps = harness.patch("a").steps;
    assert_eq!(steps[0].state, "waiting");
    assert_eq!(steps[1].state, "missing");
    assert_eq!(steps[1].model_id, "taef1");
    let sent = harness.messages().pop().unwrap();
    assert_eq!(sent["data"]["stages"].as_array().unwrap().len(), 1);

    // Once taef1 is installed, the primary Kandinsky stage runs too.
    {
        let mut catalog = lock(&harness.state.catalog).unwrap();
        let taef1 = catalog
            .step_downloads
            .iter_mut()
            .find(|m| m.model_id == "taef1")
            .unwrap();
        taef1.installed = true;
    }
    let mut ready_ask = harness.ask("a", ask_input);
    ready_ask.force = true;
    request_checked(&harness.state, ready_ask).unwrap();
    assert!(harness
        .patch("a")
        .steps
        .iter()
        .all(|s| s.state != "missing"));
    let sent = harness.messages().pop().unwrap();
    assert_eq!(sent["data"]["stages"].as_array().unwrap().len(), 2);
}
