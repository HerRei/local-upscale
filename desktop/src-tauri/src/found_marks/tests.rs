use std::sync::mpsc;

use super::*;
use crate::{
    paths::AppPaths,
    repair_mask::{draw_mask_over, RepairStroke, StrokeMode},
    types::EngineInfo,
};

const WIDTH: u32 = 20;
const HEIGHT: u32 = 10;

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
        let photo = directory.path().join("scan.png");
        fs::write(&photo, "pixels").unwrap();
        state.grants.grant_media_file(&photo);
        {
            let database = lock(&state.database).unwrap();
            database
                .insert_media("scan", photo.to_str().unwrap(), "scan.png", "image")
                .unwrap();
            database
                .update_media_probe(
                    photo.to_str().unwrap(),
                    "image",
                    WIDTH,
                    HEIGHT,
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
        Self {
            directory,
            state,
            sent,
        }
    }
}

/// The engine's file for the marks at the given pixels, as core/dust_detect.py writes it.
fn packed(pixels: &[(u32, u32)]) -> Vec<u8> {
    let mut bits = vec![0_u8; ((WIDTH * HEIGHT) as usize).div_ceil(8)];
    for (x, y) in pixels {
        let index = (y * WIDTH + x) as usize;
        bits[index / 8] |= 0x80 >> (index % 8);
    }
    let mut file = b"LSRD".to_vec();
    file.extend_from_slice(&WIDTH.to_le_bytes());
    file.extend_from_slice(&HEIGHT.to_le_bytes());
    file.extend_from_slice(&bits);
    file
}

fn answering_engine(
    harness: &Harness,
    pixels: Vec<(u32, u32)>,
    width: u32,
) -> std::thread::JoinHandle<Value> {
    let state = Arc::clone(&harness.state);
    let (sent, receiver) = mpsc::channel();
    // The harness keeps the receiving end; the thread takes the lines through a second one.
    *lock(&state.worker.sender).unwrap() = Some(sent);
    std::thread::spawn(move || {
        let line = receiver.recv_timeout(Duration::from_secs(5)).unwrap();
        let request: Value = serde_json::from_str(&line).unwrap();
        let output = request["data"]["output_path"].as_str().unwrap().to_owned();
        fs::write(output, packed(&pixels)).unwrap();
        state
            .found_marks
            .deliver(&json!({"request_id": 999, "count": 0}), false)
            .unwrap();
        state
            .found_marks
            .deliver(
                &json!({"request_id": request["data"]["request_id"], "count": 2,
                    "width": width, "height": HEIGHT, "seconds": 1.5,
                    "marks": [[1, 1, 3, 2, "speck", 3], [5, 5, 6, 6, "speck", 1]]}),
                false,
            )
            .unwrap();
        request
    })
}

/// The pixels of an 8-bit grey PNG that repair_mask.rs wrote (one IDAT chunk, filter 0 per row).
fn grey_png_pixels(path: &Path) -> Vec<u8> {
    use std::io::Read;

    let bytes = fs::read(path).unwrap();
    let width = u32::from_be_bytes(bytes[16..20].try_into().unwrap()) as usize;
    let length = u32::from_be_bytes(bytes[33..37].try_into().unwrap()) as usize;
    assert_eq!(&bytes[37..41], b"IDAT");
    let mut raw = Vec::new();
    flate2::read::ZlibDecoder::new(&bytes[41..41 + length])
        .read_to_end(&mut raw)
        .unwrap();
    raw.chunks_exact(width + 1)
        .flat_map(|row| {
            assert_eq!(row[0], 0);
            row[1..].to_vec()
        })
        .collect()
}

fn stroke(mode: StrokeMode, x: f64, y: f64) -> RepairStroke {
    RepairStroke {
        mode,
        size: 1.0,
        points: vec![x, y],
    }
}

#[test]
fn an_engine_without_the_feature_is_not_asked() {
    let harness = Harness::new(&["image"]);
    let error = find_marks_waiting(&harness.state, "scan", None, Duration::from_millis(50))
        .unwrap_err()
        .to_string();
    assert!(error.contains("cannot look for dust"), "{error}");
    assert!(harness.sent.try_recv().is_err());
}

#[test]
fn the_search_asks_with_the_photo_and_keeps_what_the_engine_found() {
    let harness = Harness::new(&[FEATURE]);
    let engine = answering_engine(&harness, vec![(1, 1), (2, 1), (5, 5)], WIDTH);
    let summary =
        find_marks_waiting(&harness.state, "scan", Some(0.8), Duration::from_secs(5)).unwrap();
    let request = engine.join().unwrap();
    assert_eq!(request["type"], "dust_find_request");
    assert_eq!(request["data"]["sensitivity"], 0.8);
    assert!(request["data"]["image_path"]
        .as_str()
        .unwrap()
        .ends_with("scan.png"));
    assert_eq!((summary.count, summary.marks.len(), summary.rev), (2, 2, 1));
    let media = lock(&harness.state.database)
        .unwrap()
        .get_media("scan")
        .unwrap()
        .unwrap();
    // The window counts the found marks with the painted ones, and tells them apart.
    assert_eq!(
        (media.repair_marks, media.repair_found, media.repair_rev),
        (2, 2, 1)
    );
    assert_eq!(
        found_marks_checked(&harness.state, "scan").unwrap().len(),
        2
    );
    let base = found_base(&harness.state, "scan", WIDTH, HEIGHT).unwrap();
    assert_eq!(base.iter().filter(|value| **value == 255).count(), 3);
    assert_eq!(base[(WIDTH + 1) as usize], 255);
    assert!(found_mask_png_checked(&harness.state, "scan")
        .unwrap()
        .unwrap()
        .starts_with("data:image/png;base64,"));
}

#[test]
fn a_size_the_host_does_not_know_is_refused_and_nothing_is_kept() {
    let harness = Harness::new(&[FEATURE]);
    let engine = answering_engine(&harness, vec![(1, 1)], WIDTH + 3);
    let error = find_marks_waiting(&harness.state, "scan", None, Duration::from_secs(5))
        .unwrap_err()
        .to_string();
    engine.join().unwrap();
    assert!(error.contains("another size"), "{error}");
    assert!(found_base(&harness.state, "scan", WIDTH, HEIGHT).is_none());
    let media = lock(&harness.state.database)
        .unwrap()
        .get_media("scan")
        .unwrap()
        .unwrap();
    assert_eq!(media.repair_found, 0);
}

#[test]
fn a_failed_search_is_the_engines_message_and_keeps_the_old_marks() {
    let harness = Harness::new(&[FEATURE]);
    let engine = answering_engine(&harness, vec![(1, 1)], WIDTH);
    find_marks_waiting(&harness.state, "scan", None, Duration::from_secs(5)).unwrap();
    engine.join().unwrap();
    let state = Arc::clone(&harness.state);
    let (sent, receiver) = mpsc::channel();
    *lock(&state.worker.sender).unwrap() = Some(sent);
    let failing = std::thread::spawn(move || {
        let line = receiver.recv_timeout(Duration::from_secs(5)).unwrap();
        let request: Value = serde_json::from_str(&line).unwrap();
        state
            .found_marks
            .deliver(
                &json!({"request_id": request["data"]["request_id"],
                    "error_message": "Could not read the photo."}),
                true,
            )
            .unwrap();
    });
    let error = find_marks_waiting(&harness.state, "scan", None, Duration::from_secs(5))
        .unwrap_err()
        .to_string();
    failing.join().unwrap();
    assert_eq!(error, "Could not read the photo.");
    assert!(found_base(&harness.state, "scan", WIDTH, HEIGHT).is_some());
}

#[test]
fn no_answer_in_time_is_an_error() {
    let harness = Harness::new(&[FEATURE]);
    let error = find_marks_waiting(&harness.state, "scan", None, Duration::from_millis(50))
        .unwrap_err()
        .to_string();
    assert!(error.contains("did not answer"), "{error}");
    assert!(harness.sent.try_recv().is_ok());
}

#[test]
fn the_sensitivity_and_the_photo_are_checked_before_the_engine_is_asked() {
    let harness = Harness::new(&[FEATURE]);
    for bad in [-0.1, 1.1, f64::NAN] {
        assert!(
            find_marks_waiting(&harness.state, "scan", Some(bad), Duration::from_millis(5))
                .is_err()
        );
    }
    assert!(find_marks_waiting(&harness.state, "missing", None, Duration::from_millis(5)).is_err());
    lock(&harness.state.database)
        .unwrap()
        .insert_media("clip", "/clip.mp4", "clip.mp4", "video")
        .unwrap();
    assert!(find_marks_waiting(&harness.state, "clip", None, Duration::from_millis(5)).is_err());
    assert!(harness.sent.try_recv().is_err());
}

#[test]
fn a_search_is_refused_while_a_job_waits() {
    let harness = Harness::new(&[FEATURE]);
    lock(&harness.state.database)
        .unwrap()
        .insert_job("job", "scan", "{}")
        .unwrap();
    let error = find_marks_waiting(&harness.state, "scan", None, Duration::from_millis(5))
        .unwrap_err()
        .to_string();
    assert!(error.contains("when the queue is done"), "{error}");
}

#[test]
fn clearing_takes_the_found_marks_and_leaves_the_strokes() {
    let harness = Harness::new(&[FEATURE]);
    let engine = answering_engine(&harness, vec![(1, 1)], WIDTH);
    find_marks_waiting(&harness.state, "scan", None, Duration::from_secs(5)).unwrap();
    engine.join().unwrap();
    crate::commands::set_repair_strokes_checked(
        &harness.state,
        "scan",
        &[stroke(StrokeMode::Paint, 9.5, 5.5)],
    )
    .unwrap();
    clear_found_checked(&harness.state, "scan").unwrap();
    let media = lock(&harness.state.database)
        .unwrap()
        .get_media("scan")
        .unwrap()
        .unwrap();
    assert_eq!((media.repair_marks, media.repair_found), (1, 0));
    assert!(found_marks_checked(&harness.state, "scan")
        .unwrap()
        .is_empty());
    assert!(found_base(&harness.state, "scan", WIDTH, HEIGHT).is_none());
    assert!(found_mask_png_checked(&harness.state, "scan")
        .unwrap()
        .is_none());
    assert!(clear_found_checked(&harness.state, "missing").is_err());
}

#[test]
fn the_mask_is_found_plus_painted_minus_erased() {
    let harness = Harness::new(&[FEATURE]);
    let engine = answering_engine(&harness, vec![(1, 1), (2, 1), (3, 1), (5, 5)], WIDTH);
    find_marks_waiting(&harness.state, "scan", None, Duration::from_secs(5)).unwrap();
    engine.join().unwrap();
    crate::commands::set_repair_strokes_checked(
        &harness.state,
        "scan",
        &[
            stroke(StrokeMode::Paint, 15.5, 8.5),
            stroke(StrokeMode::Erase, 2.5, 1.5),
        ],
    )
    .unwrap();
    let path = crate::commands::step_mask_path(&harness.state, "scan", "repair", true)
        .unwrap()
        .unwrap();
    assert!(path.is_file());
    let at = |mask: &[u8], x: u32, y: u32| mask[(y * WIDTH + x) as usize];
    // The file the engine's job reads: found marks, the paint added, the erased pixel gone.
    let mask = grey_png_pixels(&path);
    assert_eq!(mask.len(), (WIDTH * HEIGHT) as usize);
    // Found, kept; found and erased, gone; painted, there; neither, empty.
    assert_eq!(
        [
            at(&mask, 1, 1),
            at(&mask, 2, 1),
            at(&mask, 3, 1),
            at(&mask, 15, 8),
            at(&mask, 9, 9)
        ],
        [255, 0, 255, 255, 0]
    );
    // The same drawing, without the file, over the same found marks.
    let base = found_base(&harness.state, "scan", WIDTH, HEIGHT);
    let strokes = vec![
        stroke(StrokeMode::Paint, 15.5, 8.5),
        stroke(StrokeMode::Erase, 2.5, 1.5),
    ];
    assert_eq!(draw_mask_over(base, &strokes, WIDTH, HEIGHT), mask);
    // A photo with found marks and no strokes still gets a mask.
    crate::commands::set_repair_strokes_checked(&harness.state, "scan", &[]).unwrap();
    assert!(
        crate::commands::step_mask_path(&harness.state, "scan", "repair", true)
            .unwrap()
            .is_some()
    );
}

#[test]
fn found_marks_belong_to_dust_and_scratches_only() {
    let harness = Harness::new(&[FEATURE]);
    let engine = answering_engine(&harness, vec![(1, 1), (2, 1), (3, 1), (5, 5)], WIDTH);
    find_marks_waiting(&harness.state, "scan", None, Duration::from_secs(5)).unwrap();
    engine.join().unwrap();
    // Remove objects has no strokes yet: the found marks are not its paint.
    assert!(
        crate::commands::step_mask_path(&harness.state, "scan", "remove", true)
            .unwrap()
            .is_none()
    );
    // With its own stroke its mask is that stroke alone, never the found marks.
    crate::commands::set_step_strokes_checked(
        &harness.state,
        "scan",
        "remove",
        &[stroke(StrokeMode::Paint, 15.5, 8.5)],
    )
    .unwrap();
    let path = crate::commands::step_mask_path(&harness.state, "scan", "remove", true)
        .unwrap()
        .unwrap();
    let mask = grey_png_pixels(&path);
    let at = |x: u32, y: u32| mask[(y * WIDTH + x) as usize];
    assert_eq!([at(1, 1), at(2, 1), at(5, 5), at(15, 8)], [0, 0, 0, 255]);
}

#[test]
fn a_cut_or_foreign_file_is_not_read() {
    let directory = tempfile::tempdir().unwrap();
    let path = directory.path().join("found.bin");
    fs::write(&path, b"nope").unwrap();
    assert!(read_found_mask(&path).is_err());
    let mut cut = packed(&[(1, 1)]);
    cut.truncate(15);
    fs::write(&path, cut).unwrap();
    assert!(read_found_mask(&path).is_err());
    fs::write(&path, packed(&[(0, 0), (19, 9)])).unwrap();
    let (width, height, mask) = read_found_mask(&path).unwrap();
    assert_eq!((width, height, mask.len()), (WIDTH, HEIGHT, 200));
    assert_eq!((mask[0], mask[199], mask[1]), (255, 255, 0));
}

#[test]
fn removing_a_photo_or_clearing_the_queue_removes_the_found_marks() {
    let harness = Harness::new(&[FEATURE]);
    let engine = answering_engine(&harness, vec![(1, 1)], WIDTH);
    find_marks_waiting(&harness.state, "scan", None, Duration::from_secs(5)).unwrap();
    engine.join().unwrap();
    let root = found_root(&harness.state.paths.next_root);
    assert_eq!(fs::read_dir(&root).unwrap().count(), 2);
    crate::commands::remove_media_checked(&harness.state, "scan").unwrap();
    assert_eq!(fs::read_dir(&root).unwrap().count(), 0);
    let _ = &harness.directory;
}

#[test]
fn an_engine_that_stops_ends_the_waiting_searches_at_once() {
    let harness = Harness::new(&[FEATURE]);
    let state = Arc::clone(&harness.state);
    let waiting = std::thread::spawn(move || {
        let started = std::time::Instant::now();
        let error = find_marks_waiting(&state, "scan", None, Duration::from_secs(60))
            .unwrap_err()
            .to_string();
        (error, started.elapsed())
    });
    // The request has gone out; the engine dies before it answers (worker.rs calls `fail_all`
    // when the engine's process has ended).
    harness.sent.recv_timeout(Duration::from_secs(5)).unwrap();
    harness
        .state
        .found_marks
        .fail_all("The engine stopped before it answered.");
    let (error, waited) = waiting.join().unwrap();
    assert_eq!(error, "The engine stopped before it answered.");
    assert!(waited < Duration::from_secs(10), "{waited:?}");
    // Nothing is left waiting, and a later answer finds nobody.
    assert!(harness.state.found_marks.waiting_ids().is_empty());
}

#[test]
fn a_search_that_gets_no_answer_is_cancelled_in_the_engine() {
    let harness = Harness::new(&[FEATURE]);
    find_marks_waiting(&harness.state, "scan", None, Duration::from_millis(50)).unwrap_err();
    let request: Value = serde_json::from_str(&harness.sent.try_recv().unwrap()).unwrap();
    let cancel: Value = serde_json::from_str(&harness.sent.try_recv().unwrap()).unwrap();
    assert_eq!(cancel["type"], "cancel_request");
    assert_eq!(
        cancel["data"]["job_id"],
        format!("dust:{}", request["data"]["request_id"])
    );
}

#[test]
fn the_answer_says_how_many_marks_there_are_per_megapixel() {
    let harness = Harness::new(&[FEATURE]);
    let state = Arc::clone(&harness.state);
    let (sent, receiver) = mpsc::channel();
    *lock(&state.worker.sender).unwrap() = Some(sent);
    let engine = std::thread::spawn(move || {
        let line = receiver.recv_timeout(Duration::from_secs(5)).unwrap();
        let request: Value = serde_json::from_str(&line).unwrap();
        let output = request["data"]["output_path"].as_str().unwrap().to_owned();
        fs::write(output, packed(&[(1, 1)])).unwrap();
        state
            .found_marks
            .deliver(
                &json!({"request_id": request["data"]["request_id"], "count": 1,
                    "width": WIDTH, "height": HEIGHT, "seconds": 0.5, "marks": [],
                    "marks_per_megapixel": 61.5, "many": true}),
                false,
            )
            .unwrap();
    });
    let summary = find_marks_waiting(&harness.state, "scan", None, Duration::from_secs(5)).unwrap();
    engine.join().unwrap();
    assert_eq!((summary.marks_per_megapixel, summary.many), (61.5, true));
    // An engine that does not say (an older one) reads as "not many".
    let engine = answering_engine(&harness, vec![(1, 1)], WIDTH);
    let summary = find_marks_waiting(&harness.state, "scan", None, Duration::from_secs(5)).unwrap();
    engine.join().unwrap();
    assert_eq!((summary.marks_per_megapixel, summary.many), (0.0, false));
}

#[test]
fn marks_whose_file_is_gone_are_an_error_not_a_step_that_fills_nothing() {
    let harness = Harness::new(&[FEATURE]);
    let engine = answering_engine(&harness, vec![(1, 1), (5, 5)], WIDTH);
    find_marks_waiting(&harness.state, "scan", None, Duration::from_secs(5)).unwrap();
    engine.join().unwrap();
    // The folder is cleaned, or the photo is another one by the same id.
    let root = found_root(&harness.state.paths.next_root);
    fs::remove_file(mask_file(&root, "scan")).unwrap();
    for with_strokes in [false, true] {
        if with_strokes {
            crate::commands::set_repair_strokes_checked(
                &harness.state,
                "scan",
                &[stroke(StrokeMode::Paint, 15.5, 8.5)],
            )
            .unwrap();
        }
        let error = crate::commands::step_mask_path(&harness.state, "scan", "repair", true)
            .unwrap_err()
            .to_string();
        assert!(error.contains("no longer saved"), "{with_strokes}: {error}");
        let error = found_mask_png_checked(&harness.state, "scan")
            .unwrap_err()
            .to_string();
        assert!(error.contains("no longer saved"), "{with_strokes}: {error}");
    }
    // Clearing takes the marks off and the strokes alone make the mask again.
    clear_found_checked(&harness.state, "scan").unwrap();
    assert!(
        crate::commands::step_mask_path(&harness.state, "scan", "repair", true)
            .unwrap()
            .is_some()
    );
    assert_eq!(
        found_mask_png_checked(&harness.state, "scan").unwrap(),
        None
    );
}
