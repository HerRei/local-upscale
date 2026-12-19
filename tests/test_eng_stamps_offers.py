"""Contracts C3, C8, C13, and C16: step model_id, Suggest offer signals, find_stamps, and sequence proxy."""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import av
import numpy as np
import pytest
from PIL import Image, ImageDraw, ImageFont

import localsr
from localsr.core import diagnosis, repair, text_recovery
from localsr.core.pipeline import resolve_image_pipeline
from localsr.core.steps import STEPS_BY_ID
from localsr.core.text_recovery import TextBox

ROOT = Path(__file__).resolve().parents[1]
SCHEMA_PATH = ROOT / "protocol" / "worker-protocol.schema.json"


# ---------------------------------------------------------------------------
# C3: Optional model_id (and 'standard') + model_task on step stages
# ---------------------------------------------------------------------------


def test_c3_steps_declare_model_task_metadata() -> None:
    expected = {
        "repair": "inpaint",
        "text": "text",
        "deinterlace": "deinterlace",
        "temporal_denoise": "video_denoise",
        "deflicker": "flicker",
    }
    for step_id, task in expected.items():
        step = STEPS_BY_ID[step_id]
        assert not step.needs_model
        assert step.model_task == task, f"{step_id}.model_task should be {task!r}"

    steps_json = json.loads(
        (ROOT / "desktop" / "src-tauri" / "resources" / "steps.json").read_text(encoding="utf-8")
    )
    exported = {entry["id"]: entry for entry in steps_json["steps"]}
    for step_id, task in expected.items():
        assert exported[step_id]["model_task"] == task


def test_c3_step_stage_standard_or_omitted_accepted_and_unknown_or_standin_rejected(
    tmp_path: Path,
) -> None:
    mask = tmp_path / "mask.png"
    Image.fromarray(np.full((32, 32), 255, dtype=np.uint8)).save(mask)

    # Photo steps: repair and text
    for stage_base in (
        {"kind": "repair", "step": "repair", "mask_path": str(mask)},
        {"kind": "text", "step": "text"},
    ):
        for model_id in (None, "", "standard"):
            stage = dict(stage_base)
            if model_id is not None:
                stage["model_id"] = model_id
            pipeline = resolve_image_pipeline(
                raw_stages=[stage],
                model_path="",
                output_scale=1,
                media="image",
            )
            assert len(pipeline.stages) == 1
            assert pipeline.stages[0].model_id == ""
            assert pipeline.stages[0].model_path == ""

    # Video steps: deinterlace, temporal_denoise, deflicker
    for stage_base in (
        {"kind": "deinterlace", "step": "deinterlace"},
        {"kind": "temporal_denoise", "step": "temporal_denoise"},
        {"kind": "deflicker", "step": "deflicker"},
    ):
        for model_id in (None, "", "standard"):
            stage = dict(stage_base)
            if model_id is not None:
                stage["model_id"] = model_id
            pipeline = resolve_image_pipeline(
                raw_stages=[stage],
                model_path="",
                output_scale=1,
                media="video",
            )
            assert len(pipeline.stages) == 1
            assert pipeline.stages[0].model_id == ""
            assert pipeline.stages[0].model_path == ""

    # Stand-in (coming-soon) IDs must be rejected cleanly.
    standin_cases = [
        ("image", {"kind": "repair", "step": "repair", "mask_path": str(mask)}, "localsr_dust_v3"),
        ("image", {"kind": "text", "step": "text"}, "localsr_text_v3"),
        ("video", {"kind": "deinterlace", "step": "deinterlace"}, "localsr_deint_clean"),
        (
            "video",
            {"kind": "temporal_denoise", "step": "temporal_denoise"},
            "localsr_video_denoise",
        ),
        ("video", {"kind": "deflicker", "step": "deflicker"}, "localsr_video_flicker"),
    ]
    for media, stage_base, standin_id in standin_cases:
        with pytest.raises(ValueError, match="coming soon"):
            resolve_image_pipeline(
                raw_stages=[{**stage_base, "model_id": standin_id}],
                model_path="",
                output_scale=1,
                media=media,
            )

    # Unknown or mismatched model IDs must be rejected cleanly (never silently ignored).
    unknown_cases = [
        ("image", {"kind": "repair", "step": "repair", "mask_path": str(mask)}, "no_such_model"),
        ("image", {"kind": "text", "step": "text"}, "no_such_model"),
        ("image", {"kind": "text", "step": "text"}, "migan"),
        ("video", {"kind": "deinterlace", "step": "deinterlace"}, "no_such_model"),
        ("video", {"kind": "temporal_denoise", "step": "temporal_denoise"}, "no_such_model"),
        ("video", {"kind": "deflicker", "step": "deflicker"}, "no_such_model"),
    ]
    for media, stage_base, bad_id in unknown_cases:
        with pytest.raises(ValueError, match=r"does not support|cannot use"):
            resolve_image_pipeline(
                raw_stages=[{**stage_base, "model_id": bad_id}],
                model_path="",
                output_scale=1,
                media=media,
            )

    # repair.stage_model handles 'standard' cleanly and rejects unknown IDs even without model_path.
    assert repair.stage_model("standard", "") is None
    with pytest.raises(ValueError, match="cannot use"):
        repair.stage_model("no_such_model", "")


# ---------------------------------------------------------------------------
# C8: Diagnosis offer signals (monochrome, marks_found, glass)
# ---------------------------------------------------------------------------


def _smooth_scene(width: int = 720, height: int = 540, *, bw: bool = False) -> np.ndarray:
    y, x = np.mgrid[0:height, 0:width].astype(np.float64)
    base = 115.0 + 45.0 * np.sin(x / 89.0) * np.cos(y / 67.0) + 0.04 * x
    if bw:
        rgb = np.stack([base, base, base], axis=-1)
    else:
        rgb = np.stack([base, base * 0.85 + 18.0, base * 0.65 + 42.0], axis=-1)
    return np.clip(np.rint(rgb), 0, 255).astype(np.uint8)


def _speckled_scan(width: int = 720, height: int = 540) -> np.ndarray:
    """Clean smooth scan with scattered bright and dark dust specks across all 3x3 cells."""
    pic = _smooth_scene(width, height, bw=True)
    rng = np.random.default_rng(42)
    # Place 3 distinct 3x3 specks inside every 3x3 cell so crops reliably see dust marks.
    for row in range(3):
        for col in range(3):
            cx = int((2 * col + 1) * width / 6)
            cy = int((2 * row + 1) * height / 6)
            for idx in range(3):
                ox = int(rng.integers(-60, 60))
                oy = int(rng.integers(-50, 50))
                px = max(8, min(width - 8, cx + ox))
                py = max(8, min(height - 8, cy + oy))
                pic[py - 1 : py + 2, px - 1 : px + 2] = 250 if idx % 2 == 0 else 10
    return pic


def test_c8_diagnosis_emits_monochrome_marks_found_and_glass_signals(tmp_path: Path) -> None:
    colour_path = tmp_path / "colour.png"
    bw_path = tmp_path / "bw.png"
    speckled_path = tmp_path / "speckled.png"
    Image.fromarray(_smooth_scene(bw=False)).save(colour_path)
    Image.fromarray(_smooth_scene(bw=True)).save(bw_path)
    Image.fromarray(_speckled_scan()).save(speckled_path)

    colour_res = diagnosis.check_photo(colour_path)
    bw_res = diagnosis.check_photo(bw_path)
    speckled_res = diagnosis.check_photo(speckled_path)

    for key in ("monochrome", "marks_found", "glass"):
        assert key in diagnosis.PHOTO_DEFECT_KEYS
        assert key in colour_res["defects"]

    # Monochrome offer signal: none on colour photo, strong + sure on B&W photo.
    assert colour_res["defects"]["monochrome"]["level"] == "none"
    assert colour_res["defects"]["monochrome"]["evidence"]["monochrome"] is False
    assert bw_res["defects"]["monochrome"]["level"] == "strong"
    assert bw_res["defects"]["monochrome"]["sure"] is True
    assert bw_res["defects"]["monochrome"]["evidence"]["monochrome"] is True
    assert bw_res["defects"]["content"]["evidence"]["monochrome"] is True

    # Marks offer signal: none on clean colour photo, detected with count on speckled scan.
    assert colour_res["defects"]["marks_found"]["level"] == "none"
    assert colour_res["defects"]["marks_found"]["evidence"]["count"] == 0
    marks_defect = speckled_res["defects"]["marks_found"]
    assert marks_defect["level"] in ("slight", "clear", "strong")
    assert marks_defect["sure"] is True
    assert marks_defect["evidence"]["count"] >= 5

    # Glass reflection signal: present with clean unavailable fallback when no classifier ran.
    glass_defect = colour_res["defects"]["glass"]
    assert glass_defect["level"] == "none"
    assert glass_defect["evidence"]["available"] is False


# ---------------------------------------------------------------------------
# C13: find_stamps (date vs text classification, kinds filter, cancellation, feature)
# ---------------------------------------------------------------------------


def _draw_stamp_fixture(path: Path) -> tuple[list[TextBox], tuple[int, int]]:
    """Create a 640x480 photo with a corner '98 07 14' date stamp and a central caption."""
    width, height = 640, 480
    image = Image.new("RGB", (width, height), color=(28, 36, 48))
    draw = ImageDraw.Draw(image)
    font = ImageFont.load_default(size=24)

    date_text = "98 07 14"
    date_pos = (480, 430)
    date_bbox = draw.textbbox(date_pos, date_text, font=font)
    draw.text(date_pos, date_text, fill=(255, 130, 30), font=font)

    caption_text = "Summer trip in Basel"
    caption_pos = (160, 210)
    caption_bbox = draw.textbbox(caption_pos, caption_text, font=font)
    draw.text(caption_pos, caption_text, fill=(240, 240, 240), font=font)

    image.save(path)

    def _box(bbox: tuple[int, int, int, int], pad: int = 3) -> TextBox:
        x0, y0, x1, y1 = bbox
        x0, y0 = max(0, x0 - pad), max(0, y0 - pad)
        x1, y1 = min(width - 1, x1 + pad), min(height - 1, y1 + pad)
        return TextBox(
            corners=(
                (float(x0), float(y0)),
                (float(x1), float(y0)),
                (float(x1), float(y1)),
                (float(x0), float(y1)),
            ),
            score=0.95,
        )

    return [_box(date_bbox), _box(caption_bbox)], (width, height)


def test_c13_find_stamps_classifies_date_vs_text_filters_kinds_and_cancels(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from localsr.worker import server, stamps_find

    photo = tmp_path / "holiday.png"
    boxes, (width, height) = _draw_stamp_fixture(photo)

    monkeypatch.setattr(text_recovery, "has_onnxruntime", lambda: True)
    monkeypatch.setattr(text_recovery, "detector_file", lambda **_kw: Path("detector.onnx"))
    monkeypatch.setattr(text_recovery, "open_detector", lambda _path: object())
    monkeypatch.setattr(text_recovery, "detect_text", lambda _sess, _px, **_kw: list(boxes))

    # Worker advertises remove_find when onnxruntime is available.
    assert "remove_find" in server._engine_features([])

    # Both kinds requested: corner '98 07 14' -> 'date', central caption -> 'text'.
    both = stamps_find.find_stamps(
        {"request_id": 11, "image_path": str(photo), "kinds": ["date", "text"]}
    )
    assert (both.request_id, both.width, both.height) == (11, width, height)
    assert len(both.regions) == 2
    by_kind = {region["kind"]: region for region in both.regions}
    assert set(by_kind) == {"date", "text"}
    assert len(by_kind["date"]["corners"]) == 8
    assert len(by_kind["text"]["corners"]) == 8
    # Corner date stamp sits near bottom-right; central caption sits near middle.
    assert min(by_kind["date"]["corners"][1::2]) > 350
    assert 150 < min(by_kind["text"]["corners"][1::2]) < 300

    # kinds filter: date only and text only.
    date_only = stamps_find.find_stamps(
        {"request_id": 12, "image_path": str(photo), "kinds": ["date"]}
    )
    assert [r["kind"] for r in date_only.regions] == ["date"]
    text_only = stamps_find.find_stamps(
        {"request_id": 13, "image_path": str(photo), "kinds": ["text"]}
    )
    assert [r["kind"] for r in text_only.regions] == ["text"]

    # Cancellation stops a running stamps search cleanly via StampSearches.
    started = threading.Event()
    sent: list[object] = []

    def slow_find(data, *, cancel_event, check_cancelled):
        started.set()
        while not cancel_event.is_set():
            check_cancelled()
            time.sleep(0.01)
        raise InterruptedError("cancelled")

    monkeypatch.setattr(stamps_find, "find_stamps", slow_find)
    searches = stamps_find.StampSearches(sent.append)
    worker_thread = searches.start(
        {"request_id": 21, "image_path": str(photo), "kinds": ["date", "text"]}
    )
    assert started.wait(2)
    assert searches.cancel("stamps:21")
    worker_thread.join(5)
    assert len(sent) == 1
    payload = json.loads(sent[0].to_json())
    assert payload["type"] == "find_stamps_failed"
    assert payload["data"]["request_id"] == 21
    assert payload["data"]["error_message"] == "Stopped."


# ---------------------------------------------------------------------------
# C16: Sequence playback proxy (6-frame PNG -> playable MP4, progress, cancel cleanup)
# ---------------------------------------------------------------------------


def _write_png_sequence(folder: Path, count: int = 6, size: tuple[int, int] = (160, 120)) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    w, h = size
    for i in range(1, count + 1):
        frame = np.zeros((h, w, 3), dtype=np.uint8)
        frame[..., 0] = (i * 35) % 256
        frame[..., 1] = 80
        frame[..., 2] = 200 - i * 20
        Image.fromarray(frame).save(folder / f"shot_{i:04d}.png")
    return folder / "shot_0001.png"


def test_c16_make_sequence_proxy_creates_playable_mp4_emits_progress_and_cleans_on_cancel(
    tmp_path: Path,
) -> None:
    from localsr.core.sequence_proxy import make_sequence_proxy

    seq_dir = tmp_path / "seq"
    first_frame = _write_png_sequence(seq_dir, count=6, size=(160, 120))
    cache_dir = tmp_path / "cache"
    proxy_path = cache_dir / "seq_proxy.mp4"

    events: list[tuple[int, int, float]] = []
    result = make_sequence_proxy(
        first_frame,
        proxy_path,
        fps=12.0,
        max_dimension=128,
        progress=lambda done, total, pct: events.append((done, total, pct)),
    )

    assert proxy_path.is_file()
    assert result.output_path == str(proxy_path)
    assert result.frame_count == 6
    assert result.width <= 128 and result.height <= 128
    assert result.width % 2 == 0 and result.height % 2 == 0
    assert events, "expected at least one progress event"
    assert events[-1][2] == pytest.approx(1.0)
    # Cache directory holds only the finished MP4, no leftover temp files.
    assert sorted(p.name for p in cache_dir.iterdir()) == ["seq_proxy.mp4"]

    # Verify the MP4 is actually playable and decodes 6 frames.
    with av.open(str(proxy_path)) as container:
        assert container.streams.video
        decoded = list(container.decode(video=0))
        assert len(decoded) == 6
        assert (decoded[0].width, decoded[0].height) == (result.width, result.height)

    # Cancel cleans up temp files and leaves no partial MP4 in cache.
    cancel_cache = tmp_path / "cache_cancel"
    cancelled_out = cancel_cache / "cancelled.mp4"
    cancel_event = threading.Event()
    cancel_event.set()
    with pytest.raises(InterruptedError):
        make_sequence_proxy(
            first_frame,
            cancelled_out,
            fps=12.0,
            cancel_event=cancel_event,
        )
    assert not cancelled_out.exists()
    if cancel_cache.exists():
        assert list(cancel_cache.iterdir()) == []


# ---------------------------------------------------------------------------
# Protocol schema & validation for new C13 and C16 message types
# ---------------------------------------------------------------------------


def test_c13_c16_protocol_schema_and_validation(tmp_path: Path) -> None:
    from localsr.protocol.messages import (
        FindStampsFailed,
        FindStampsRequest,
        SequenceProxyFailed,
        SequenceProxyProgress,
        SequenceProxyReady,
        SequenceProxyRequest,
        StampsFound,
    )
    from localsr.worker.request_validation import (
        InvalidRequest,
        validate_find_stamps_request,
        validate_sequence_proxy_request,
    )

    # Confirm we imported localsr from this worktree.
    assert Path(localsr.__file__).resolve().is_relative_to(ROOT / "src")

    # Both schema copies match and declare every new message type.
    root_schema = SCHEMA_PATH.read_text(encoding="utf-8")
    pkg_schema = (ROOT / "src" / "localsr" / "protocol" / "worker-protocol.schema.json").read_text(
        encoding="utf-8"
    )
    assert root_schema == pkg_schema
    schema = json.loads(root_schema)
    schema_text = json.dumps(schema)
    for msg_type in (
        "find_stamps_request",
        "stamps_found",
        "find_stamps_failed",
        "sequence_proxy_request",
        "sequence_proxy_progress",
        "sequence_proxy_ready",
        "sequence_proxy_failed",
    ):
        assert msg_type in schema_text

    # Message serialization round-trips.
    req = json.loads(
        FindStampsRequest(
            request_id=1, image_path=str(tmp_path / "a.png"), kinds=["date"]
        ).to_json()
    )
    assert req["type"] == "find_stamps_request"
    assert (
        json.loads(StampsFound(1, 640, 480, [{"kind": "date", "corners": [0.0] * 8}]).to_json())[
            "type"
        ]
        == "stamps_found"
    )
    assert json.loads(FindStampsFailed(1, "Stopped.").to_json())["type"] == "find_stamps_failed"

    seq_req = json.loads(
        SequenceProxyRequest(
            request_id=2,
            media_path=str(tmp_path / "seq"),
            output_path=str(tmp_path / "cache" / "proxy.mp4"),
        ).to_json()
    )
    assert seq_req["type"] == "sequence_proxy_request"
    assert (
        json.loads(SequenceProxyProgress(2, "/seq", 3, 6, 0.5).to_json())["type"]
        == "sequence_proxy_progress"
    )
    assert (
        json.loads(
            SequenceProxyReady(2, "/seq", "/cache/proxy.mp4", 128, 96, 6, 12.0, 0.5).to_json()
        )["type"]
        == "sequence_proxy_ready"
    )
    assert (
        json.loads(SequenceProxyFailed(2, "/seq", "Stopped.", cancelled=True).to_json())["type"]
        == "sequence_proxy_failed"
    )

    # Validation checks.
    validate_find_stamps_request(
        {"request_id": 1, "image_path": str(tmp_path / "a.png"), "kinds": ["date", "text"]}
    )
    for bad in (
        {"request_id": 1, "image_path": str(tmp_path / "a.png"), "kinds": []},
        {"request_id": 1, "image_path": str(tmp_path / "a.png"), "kinds": ["logo"]},
        {"request_id": 0, "image_path": str(tmp_path / "a.png"), "kinds": ["date"]},
    ):
        with pytest.raises(InvalidRequest):
            validate_find_stamps_request(bad)

    validate_sequence_proxy_request(
        {
            "request_id": 2,
            "media_path": str(tmp_path / "seq"),
            "output_path": str(tmp_path / "cache" / "proxy.mp4"),
        }
    )
    for bad in (
        {"request_id": 0, "media_path": "/seq", "output_path": "/cache/proxy.mp4"},
        {"request_id": 2, "media_path": "", "output_path": "/cache/proxy.mp4"},
        {"request_id": 2, "media_path": "/seq", "output_path": ""},
    ):
        with pytest.raises(InvalidRequest):
            validate_sequence_proxy_request(bad)


def test_c8_glass_signal_when_reflection_score_is_available() -> None:
    present = diagnosis._measure_glass_signal(0.82)
    assert present["level"] == "strong"
    assert present["sure"] is True
    assert present["evidence"] == {"score": 0.82, "available": True}
    absent = diagnosis._measure_glass_signal(None)
    assert absent["level"] == "none"
    assert absent["sure"] is False
    assert absent["evidence"] == {"score": 0.0, "available": False}


def test_c13_remove_find_feature_and_server_dispatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from localsr.worker import server, stamps_find

    monkeypatch.setattr(repair, "has_onnxruntime", lambda: False)
    assert "remove_find" not in server._engine_features([])
    monkeypatch.setattr(repair, "has_onnxruntime", lambda: True)
    assert "remove_find" in server._engine_features([])

    sent: list[object] = []
    monkeypatch.setattr(server, "send_message", sent.append)
    worker = server.WorkerServer.__new__(server.WorkerServer)
    worker.stamp_searches = stamps_find.StampSearches(sent.append)
    worker._answer_find_stamps(
        {"request_id": 9, "image_path": str(tmp_path / "a.png"), "kinds": []}
    )
    assert len(sent) == 1
    assert json.loads(sent[0].to_json())["type"] == "find_stamps_failed"
    assert json.loads(sent[0].to_json())["data"]["request_id"] == 9


def test_c16_sequence_proxy_service_emits_progress_ready_and_handles_short_sequence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from localsr.worker import sequence_proxy as proxy_worker
    from localsr.worker import server

    assert "sequence_proxy" in server._engine_features([])

    seq_dir = tmp_path / "seq_srv"
    first_frame = _write_png_sequence(seq_dir, count=6, size=(128, 96))
    out_mp4 = tmp_path / "cache" / "srv.mp4"

    sent: list[object] = []
    service = proxy_worker.SequenceProxyService(sent.append)
    thread = service.start(
        {
            "request_id": 31,
            "media_path": str(first_frame),
            "output_path": str(out_mp4),
            "sequence_fps": 12.0,
            "max_dimension": 96,
        }
    )
    thread.join(30)
    assert not thread.is_alive()
    types = [json.loads(msg.to_json())["type"] for msg in sent]
    assert "sequence_proxy_progress" in types
    assert types[-1] == "sequence_proxy_ready"
    ready = json.loads(sent[-1].to_json())["data"]
    assert ready["request_id"] == 31
    assert ready["frame_count"] == 6
    assert Path(ready["output_path"]).is_file()

    # Single-frame sequence fails cleanly with sequence_proxy_failed.
    one_dir = tmp_path / "one"
    one_frame = _write_png_sequence(one_dir, count=1, size=(64, 64))
    sent.clear()
    service.start(
        {
            "request_id": 32,
            "media_path": str(one_frame),
            "output_path": str(tmp_path / "cache" / "one.mp4"),
        }
    ).join(10)
    assert len(sent) == 1
    failed = json.loads(sent[0].to_json())
    assert failed["type"] == "sequence_proxy_failed"
    assert failed["data"]["cancelled"] is False
    assert "at least 2 frames" in failed["data"]["error_message"]

    # Bad request is answered cleanly by WorkerServer._answer_sequence_proxy.
    sent.clear()
    monkeypatch.setattr(server, "send_message", sent.append)
    worker = server.WorkerServer.__new__(server.WorkerServer)
    worker.sequence_proxies = service
    worker._answer_sequence_proxy({"request_id": 33, "media_path": "", "output_path": ""})
    assert json.loads(sent[0].to_json())["type"] == "sequence_proxy_failed"
    assert json.loads(sent[0].to_json())["data"]["request_id"] == 33


@pytest.mark.parametrize("bits", [8, 16])
@pytest.mark.parametrize("orientation", [3, 6, 8])
def test_c16_tiff_sequence_and_proxy_apply_orientation_once(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    bits: int,
    orientation: int,
) -> None:
    import tifffile

    from localsr.core import image_sequence, sequence_proxy
    from localsr.core.image_io_16bit import apply_exif_orientation

    # Asymmetric 32x16 stored TIFF with unique coordinates and distinct coloured quadrants.
    stored_h, stored_w = 16, 32
    stored8 = np.zeros((stored_h, stored_w, 3), dtype=np.uint8)
    for r in range(stored_h):
        for c in range(stored_w):
            if r < stored_h // 2 and c < stored_w // 2:
                stored8[r, c] = (220 + r, c, 10)  # top-left: red
            elif r < stored_h // 2:
                stored8[r, c] = (r, 220 + (c - stored_w // 2), 10)  # top-right: green
            elif c < stored_w // 2:
                stored8[r, c] = (r, c, 220 + (r - stored_h // 2))  # bottom-left: blue
            else:
                stored8[r, c] = (
                    220 + (r - stored_h // 2),
                    220 + (c - stored_w // 2),
                    10,
                )  # bottom-right: yellow

    if bits == 16:
        stored = stored8.astype(np.uint16) * 257 + np.uint16(3)
        stored = np.clip(stored, 0, 65535).astype(np.uint16)
    else:
        stored = stored8

    expected = apply_exif_orientation(stored, orientation)
    expected_h, expected_w = expected.shape[:2]
    expected8 = image_sequence.rgb8(expected)

    seq_dir = tmp_path / f"tiff_{bits}_ori_{orientation}"
    seq_dir.mkdir(parents=True, exist_ok=True)
    for idx in (1, 2):
        tifffile.imwrite(
            seq_dir / f"frame_{idx:04d}.tif",
            stored,
            photometric="rgb",
            extratags=[(274, "H", 1, orientation, False)],
        )
    first = seq_dir / "frame_0001.tif"

    # Sequence frame decoder must apply EXIF orientation exactly once at 8 and 16 bits.
    decoded_frame = image_sequence.read_frame(first)
    assert decoded_frame.dtype == stored.dtype
    assert np.array_equal(decoded_frame, expected)

    # Proxy target dimensions must match the oriented frame without double-swapping.
    assert sequence_proxy._target_dimensions(first, 960) == (expected_w, expected_h)

    # Verify both the default proxy encoder (FFmpeg if present) and the PyAV fallback.
    proxy_default = tmp_path / f"proxy_default_{bits}_{orientation}.mp4"
    result_default = sequence_proxy.make_sequence_proxy(
        first, proxy_default, fps=12.0, max_dimension=960
    )
    assert (result_default.width, result_default.height) == (expected_w, expected_h)
    with av.open(str(proxy_default)) as container:
        frame0 = next(container.decode(video=0)).to_ndarray(format="rgb24")
        assert frame0.shape == (expected_h, expected_w, 3)
        # Check each quadrant's mean RGB against the oriented reference.
        mid_y, mid_x = expected_h // 2, expected_w // 2
        for ys in (slice(0, mid_y), slice(mid_y, expected_h)):
            for xs in (slice(0, mid_x), slice(mid_x, expected_w)):
                diff = np.abs(
                    frame0[ys, xs].astype(np.float32).mean(axis=(0, 1))
                    - expected8[ys, xs].astype(np.float32).mean(axis=(0, 1))
                )
                assert float(diff.max()) < 30.0

    monkeypatch.setattr(sequence_proxy, "_resolve_h264_ffmpeg", lambda _ext: None)
    proxy_pyav = tmp_path / f"proxy_pyav_{bits}_{orientation}.mp4"
    result_pyav = sequence_proxy.make_sequence_proxy(first, proxy_pyav, fps=12.0, max_dimension=960)
    assert (result_pyav.width, result_pyav.height) == (expected_w, expected_h)
    with av.open(str(proxy_pyav)) as container:
        frame0 = next(container.decode(video=0)).to_ndarray(format="rgb24")
        assert frame0.shape == (expected_h, expected_w, 3)
        mid_y, mid_x = expected_h // 2, expected_w // 2
        for ys in (slice(0, mid_y), slice(mid_y, expected_h)):
            for xs in (slice(0, mid_x), slice(mid_x, expected_w)):
                diff = np.abs(
                    frame0[ys, xs].astype(np.float32).mean(axis=(0, 1))
                    - expected8[ys, xs].astype(np.float32).mean(axis=(0, 1))
                )
                assert float(diff.max()) < 30.0
