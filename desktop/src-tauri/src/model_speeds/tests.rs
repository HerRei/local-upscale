use std::sync::mpsc;

use super::*;
use crate::{paths::AppPaths, types::EngineInfo};

fn edit(model: &str, device: &str, speed: Option<&str>, steps: u64) -> FinishedRun {
    let mut data = json!({"model_id": model, "device": device, "steps": steps,
        "max_dimension": 768, "image_path": "a.png", "output_path": "o.png", "seed": 7,
        "prompt": "colour"});
    if let Some(speed) = speed {
        data["speed"] = json!(speed);
    }
    FinishedRun {
        request_json: json!({"type": "edit_job_request", "data": data}).to_string(),
        width: 4000,
        height: 3000,
        frame_count: 1,
        hdr: String::new(),
        elapsed_seconds: 100.0,
    }
}

fn video(model: &str, device: &str, frames: u64, seconds: f64) -> FinishedRun {
    FinishedRun {
        request_json: json!({"type": "video_job_request", "data": {
            "video_model_id": model, "model_kind": "seedvr2", "device": device,
            "tile_size": 256, "target_resolution": 1080, "output_scale": 4,
        }})
        .to_string(),
        width: 480,
        height: 270,
        frame_count: frames,
        hdr: String::new(),
        elapsed_seconds: seconds,
    }
}

fn rife(device: &str, frames: u64, seconds: f64) -> FinishedRun {
    FinishedRun {
        request_json: json!({"type": "video_job_request", "data": {
            "interpolation_model_id": "rife_4_26", "interpolation": "x2", "model_kind":
            "spandrel_image", "device": device, "tile_size": 256, "output_scale": 1,
            "model_path": "", "stages": [],
        }})
        .to_string(),
        width: 960,
        height: 540,
        frame_count: frames,
        hdr: String::new(),
        elapsed_seconds: seconds,
    }
}

#[test]
fn one_finished_edit_of_a_model_is_not_listed() {
    assert!(model_runs(&[edit("qwen_q4", "mps", None, 40)], "mps").is_empty());
}

#[test]
fn two_finished_edits_of_one_workload_are_listed_with_their_typical_seconds() {
    let runs = model_runs(
        &[
            edit("qwen_q4", "mps", None, 40),
            edit("qwen_q4", "mps", Some("full"), 40),
        ],
        "mps",
    );
    assert_eq!(
        runs,
        vec![ModelRun {
            model_id: "qwen_q4".into(),
            unit: "edit".into(),
            seconds: 100.0,
            detail: json!({"max_dimension": 768, "steps": 40, "speed": "full"}),
        }]
    );
}

#[test]
fn a_lightning_edit_is_its_own_entry_beside_the_full_one() {
    let finished = [
        edit("qwen_q4", "mps", Some("lightning"), 4),
        edit("qwen_q4", "mps", Some("lightning"), 4),
        edit("qwen_q4", "mps", None, 40),
        edit("qwen_q4", "mps", None, 40),
    ];
    let runs = model_runs(&finished, "mps");
    let speeds: Vec<&str> = runs
        .iter()
        .map(|run| run.detail["speed"].as_str().unwrap())
        .collect();
    assert_eq!(speeds, ["lightning", "full"]);
}

#[test]
fn jobs_on_another_device_are_not_listed() {
    let finished = [
        edit("qwen_q4", "cuda:0", None, 40),
        edit("qwen_q4", "cuda:0", None, 40),
        video("seedvr2_3b", "cuda:0", 13, 60.0),
        video("seedvr2_3b", "cuda:0", 13, 60.0),
    ];
    assert!(model_runs(&finished, "mps").is_empty());
    assert_eq!(model_runs(&finished, "cuda:0").len(), 2);
}

#[test]
fn an_edit_model_that_runs_on_the_cpu_is_timed_on_any_gpu() {
    // Mage-Flow runs on the CPU on every computer: edits made while another card was chosen
    // still say what it takes.
    let finished = [
        edit("mage_flow_edit_turbo_q6_k", "cuda:1", None, 4),
        edit("mage_flow_edit_turbo_q6_k", "cuda:0", None, 4),
    ];
    for device in ["mps", "cuda:0", "cuda:2"] {
        let runs = model_runs(&finished, device);
        assert_eq!(runs.len(), 1, "{device}");
        assert_eq!(runs[0].model_id, "mage_flow_edit_turbo_q6_k");
    }
}

#[test]
fn a_video_model_is_timed_per_frame_with_the_workload_it_was_measured_on() {
    let runs = model_runs(
        &[
            video("seedvr2_3b", "mps", 10, 50.0),
            video("seedvr2_3b", "mps", 10, 50.0),
        ],
        "mps",
    );
    assert_eq!(runs.len(), 1);
    assert_eq!((runs[0].unit.as_str(), runs[0].seconds), ("frame", 5.0));
    assert_eq!(
        runs[0].detail,
        json!({"width": 480, "height": 270, "target_resolution": 1080})
    );
}

#[test]
fn the_newest_workload_with_two_runs_decides() {
    // The newest 20-frame clip has only one finished run; the 10-frame clip has two.
    let finished = [
        video("seedvr2_3b", "mps", 20, 40.0),
        video("seedvr2_3b", "mps", 10, 50.0),
        video("seedvr2_3b", "mps", 10, 50.0),
    ];
    let runs = model_runs(&finished, "mps");
    assert_eq!(runs.len(), 1);
    assert_eq!(runs[0].seconds, 5.0);
}

#[test]
fn interpolation_alone_is_timed_per_frame_made() {
    // 11 frames at 2x: ten frames made.
    let runs = model_runs(&[rife("mps", 11, 20.0), rife("mps", 11, 20.0)], "mps");
    assert_eq!(runs.len(), 1);
    assert_eq!(runs[0].model_id, "rife_4_26");
    assert_eq!(runs[0].seconds, 2.0);
    assert_eq!(runs[0].detail, json!({"width": 960, "height": 540}));
}

struct Harness {
    _directory: tempfile::TempDir,
    state: Arc<AppState>,
    sent: mpsc::Receiver<String>,
}

impl Harness {
    fn new(features: &[&str]) -> Self {
        let directory = tempfile::tempdir().unwrap();
        let state = Arc::new(AppState::from_paths(AppPaths::under(directory.path())).unwrap());
        *lock(&state.engine).unwrap() = Some(EngineInfo {
            protocol_version: 1,
            minimum_protocol_version: 1,
            engine_id: "test".into(),
            engine_version: "0".into(),
            features: features.iter().map(|f| (*f).to_owned()).collect(),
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

    fn finished_job(&self, id: &str, request: &FinishedRun, seconds: f64) {
        let database = lock(&self.state.database).unwrap();
        let _ = database.insert_media("media", "/photos/a.png", "a.png", "image");
        database
            .update_media_probe(
                "/photos/a.png",
                "image",
                request.width,
                request.height,
                request.frame_count,
                0.0,
                0.0,
                "",
                "",
                "",
                true,
                "",
            )
            .unwrap();
        database
            .insert_job(id, "media", &request.request_json)
            .unwrap();
        database.finish_job(id, "completed", "", "").unwrap();
        database.record_job_duration(id, seconds).unwrap();
    }
}

#[test]
fn an_engine_without_the_feature_answers_no_speeds_and_the_runs_still_come() {
    let harness = Harness::new(&["image"]);
    for id in ["one", "two"] {
        harness.finished_job(id, &edit("qwen_q4", "mps", None, 40), 90.0);
    }
    let answer = model_speeds_waiting(&harness.state, "mps", Duration::from_millis(50)).unwrap();
    assert!(answer.speeds.is_empty());
    assert_eq!(answer.runs.len(), 1);
    assert_eq!(answer.runs[0].seconds, 90.0);
    // The engine was not asked.
    assert!(harness.sent.try_recv().is_err());
}

#[test]
fn the_engine_is_asked_with_the_device_and_the_settings_and_its_speeds_come_back() {
    let harness = Harness::new(&["model_speeds"]);
    {
        let mut settings = lock(&harness.state.settings).unwrap();
        settings.precision = "fp16".into();
        settings.neural_engine = false;
    }
    let state = Arc::clone(&harness.state);
    let sent = harness.sent;
    let engine = std::thread::spawn(move || {
        let line = sent.recv_timeout(Duration::from_secs(5)).unwrap();
        let request: Value = serde_json::from_str(&line).unwrap();
        // An answer to some other request is not this one's.
        state
            .model_speeds
            .deliver(&json!({"request_id": 999, "speeds": []}))
            .unwrap();
        state
            .model_speeds
            .deliver(
                &json!({"request_id": request["data"]["request_id"], "speeds": [
                {"model_id": "hat_s_x4", "unit": "megapixel", "seconds": 3.0,
                 "backend": "mps", "updated": 1.0}]}),
            )
            .unwrap();
        request
    });
    let answer = model_speeds_waiting(&harness.state, "mps", Duration::from_secs(5)).unwrap();
    let request = engine.join().unwrap();
    // What the host sends is what the worker's schema accepts.
    let schema: Value = serde_json::from_str(include_str!(
        "../../../../protocol/worker-protocol.schema.json"
    ))
    .unwrap();
    assert!(
        jsonschema::validator_for(&schema)
            .unwrap()
            .is_valid(&request),
        "{request}"
    );
    assert_eq!(request["type"], "model_speeds_request");
    assert_eq!(request["data"]["device"], "mps");
    assert_eq!(request["data"]["precision"], "fp16");
    assert_eq!(request["data"]["neural_engine"], false);
    assert_eq!(answer.speeds.len(), 1);
    assert_eq!(answer.speeds[0]["model_id"], "hat_s_x4");
}

#[test]
fn an_engine_that_does_not_answer_leaves_no_speeds_and_no_waiting_request() {
    let harness = Harness::new(&["model_speeds"]);
    let answer = model_speeds_waiting(&harness.state, "mps", Duration::from_millis(30)).unwrap();
    assert!(answer.speeds.is_empty());
    assert!(lock(&harness.state.model_speeds.waiting)
        .unwrap()
        .is_empty());
}

#[test]
fn one_finished_job_is_saved_forever_even_after_inputs_are_cleared() {
    let harness = Harness::new(&["image"]);
    harness.finished_job("only-once", &video("seedvr2_3b", "mps", 10, 55.0), 55.0);
    lock(&harness.state.database)
        .unwrap()
        .clear_media()
        .unwrap();
    let answer = model_speeds_waiting(&harness.state, "mps", Duration::from_millis(30)).unwrap();
    assert_eq!(answer.runs.len(), 1);
    assert_eq!(answer.runs[0].model_id, "seedvr2_3b");
    assert_eq!(answer.runs[0].unit, "frame");
    assert_eq!(answer.runs[0].seconds, 5.5);
}

#[test]
fn kandinsky_and_windowseat_single_runs_are_saved_and_normalized() {
    let harness = Harness::new(&["image"]);
    let kandinsky = FinishedRun {
        request_json: json!({"type": "job_request", "data": {
            "device": "mps",
            "output_scale": 4,
            "model_path": "/models/kandinsky",
            "stages": [{"kind": "upscale", "model_id": "kandinsky_imagesr_2_q8", "model_path": "/models/kandinsky"}]
        }})
        .to_string(),
        width: 1000,
        height: 1000,
        frame_count: 1,
        hdr: String::new(),
        elapsed_seconds: 42.0,
    };
    let windowseat = FinishedRun {
        request_json: json!({"type": "job_request", "data": {
            "device": "mps",
            "output_scale": 1,
            "model_path": "",
            "stages": [{"kind": "denoise", "step": "dereflect", "model_id": "windowseat_q2", "model_path": "/models/ws"}]
        }})
        .to_string(),
        width: 4032,
        height: 3024,
        frame_count: 1,
        hdr: String::new(),
        elapsed_seconds: 50.0,
    };
    harness.finished_job("k1", &kandinsky, 42.0);
    harness.finished_job("w1", &windowseat, 50.0);
    lock(&harness.state.database)
        .unwrap()
        .clear_media()
        .unwrap();
    let answer = model_speeds_waiting(&harness.state, "mps", Duration::from_millis(30)).unwrap();
    assert_eq!(answer.runs.len(), 2);
    let k_run = answer
        .runs
        .iter()
        .find(|r| r.model_id == "kandinsky_imagesr_2_q8")
        .unwrap();
    assert_eq!((k_run.unit.as_str(), k_run.seconds), ("photo", 42.0));
    let w_run = answer
        .runs
        .iter()
        .find(|r| r.model_id == "windowseat_q2")
        .unwrap();
    assert_eq!((w_run.unit.as_str(), w_run.seconds), ("photo", 50.0));
}
