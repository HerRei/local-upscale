use std::sync::mpsc;

use super::*;
use crate::{paths::AppPaths, types::EngineInfo};

struct Harness {
    directory: tempfile::TempDir,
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
            directory,
            state,
            sent,
        }
    }

    /// A video in the list, its file granted as one the user chose.
    fn video(&self, id: &str, kind: &str) -> String {
        let path = self.directory.path().join(format!("{id}.mpg"));
        std::fs::write(&path, b"not decoded here").unwrap();
        let path = path.to_string_lossy().into_owned();
        lock(&self.state.database)
            .unwrap()
            .insert_media(id, &path, "clip.mpg", kind)
            .unwrap();
        self.state.grants.grant_media_file(Path::new(&path));
        path
    }
}

#[test]
fn an_engine_without_the_feature_is_not_asked() {
    let harness = Harness::new(&["video_deinterlace"]);
    harness.video("clip", "video");
    let answer = scan_check_for(&harness.state, "clip", Duration::from_millis(50)).unwrap();
    assert!(answer.is_none());
    assert!(harness.sent.try_recv().is_err());
}

#[test]
fn the_engine_checks_the_videos_path_and_its_answer_comes_back() {
    let harness = Harness::new(&[FEATURE]);
    let path = harness.video("clip", "video");
    lock(&harness.state.settings).unwrap().external_ffmpeg_path = "/opt/ffmpeg".into();
    let state = Arc::clone(&harness.state);
    let sent = harness.sent;
    let engine = std::thread::spawn(move || {
        let request: Value = serde_json::from_str(&sent.recv().unwrap()).unwrap();
        assert_eq!(request["type"], "scan_check_request");
        let data = &request["data"];
        state
            .scan_checks
            .deliver(
                &json!({"request_id": data["request_id"], "media_path": data["media_path"],
                "scan": "film", "field_order": "tff", "frames": 120, "combed": 118,
                "progressive": 0, "residual": 0.0, "reason": ""}),
            )
            .unwrap();
        (data["media_path"].clone(), data["external_ffmpeg"].clone())
    });
    let answer = scan_check_for(&harness.state, "clip", Duration::from_secs(5))
        .unwrap()
        .unwrap();
    let (asked_path, ffmpeg) = engine.join().unwrap();
    assert_eq!(asked_path, json!(path));
    assert_eq!(ffmpeg, json!("/opt/ffmpeg"));
    assert_eq!(answer["scan"], "film");
    assert_eq!(answer["field_order"], "tff");
}

#[test]
fn no_answer_in_time_is_no_check() {
    let harness = Harness::new(&[FEATURE]);
    harness.video("clip", "video");
    let answer = scan_check_for(&harness.state, "clip", Duration::from_millis(20)).unwrap();
    assert!(answer.is_none());
    // The late answer finds nobody waiting and is dropped.
    harness
        .state
        .scan_checks
        .deliver(&json!({"request_id": 1, "scan": "film"}))
        .unwrap();
}

#[test]
fn a_photo_or_an_unknown_id_is_refused() {
    let harness = Harness::new(&[FEATURE]);
    harness.video("photo", "image");
    assert!(scan_check_for(&harness.state, "photo", Duration::from_millis(20)).is_err());
    assert!(scan_check_for(&harness.state, "missing", Duration::from_millis(20)).is_err());
    assert!(harness.sent.try_recv().is_err());
}

#[test]
fn a_video_whose_file_was_never_granted_is_refused() {
    let harness = Harness::new(&[FEATURE]);
    let path = harness.directory.path().join("other.mpg");
    std::fs::write(&path, b"x").unwrap();
    lock(&harness.state.database)
        .unwrap()
        .insert_media("other", &path.to_string_lossy(), "other.mpg", "video")
        .unwrap();
    assert!(scan_check_for(&harness.state, "other", Duration::from_millis(20)).is_err());
    assert!(harness.sent.try_recv().is_err());
}
