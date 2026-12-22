"""Generative Expand (Labs prototype, issue #270): canvas maths, the exact composite, tone match,
seam, tag writing and the edit job around them, all with a stand-in for the native runtime."""

from __future__ import annotations

import hashlib
import io
import json
import subprocess
import sys
import threading
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from localsr.core import image_edit
from localsr.core.edit_memory import GIB, EditMemory
from localsr.core.image_expand import (
    COMPOSITE_SOURCE_TYPE,
    DEFAULT_PROMPT,
    FILL_RGB,
    MAX_PASSES,
    MAX_TOTAL_PIXELS,
    Expand,
    build_reference,
    compose,
    embed_composite_tag,
    parse_expand,
    plan_passes,
    png_with_tag,
    seam_metric,
)
from localsr.protocol.messages import EditJobRequest
from localsr.worker.request_validation import InvalidRequest, validate_edit_job

LORA_NAME = "LyNiaZ53Tudg0J6sT8Xbx_pytorch_lora_weights_comfy_converted.safetensors"


# ---------------------------------------------------------------- canvas maths


def test_parse_expand_takes_up_to_half_of_the_photo_per_side():
    assert parse_expand({"left": 500, "top": 0, "right": 0, "bottom": 300}, 1000, 600) == Expand(
        500, 0, 0, 300
    )
    for side, value in (("left", 501), ("right", 501), ("top", 301), ("bottom", 301)):
        raw = {"left": 0, "top": 0, "right": 0, "bottom": 0, side: value}
        with pytest.raises(ValueError, match="half"):
            parse_expand(raw, 1000, 600)


@pytest.mark.parametrize(
    "raw",
    [
        {"left": 0, "top": 0, "right": 0, "bottom": 0},
        {"left": -1, "top": 0, "right": 10, "bottom": 0},
        {"left": 1.5, "top": 0, "right": 10, "bottom": 0},
        {"left": True, "top": 0, "right": 10, "bottom": 0},
        {"left": 10, "top": 0, "right": 10},
        {"left": 10, "top": 0, "right": 10, "bottom": 0, "extra": 1},
        [10, 0, 10, 0],
        None,
    ],
)
def test_parse_expand_refuses_nonsense(raw):
    with pytest.raises(ValueError):
        parse_expand(raw, 1000, 600)


def test_parse_expand_states_the_total_pixel_ceiling():
    # 6000 x 6000 is 36 million pixels; 8000 x 8000 is over the ceiling, 7000 x 6000 is not.
    with pytest.raises(ValueError, match=f"{MAX_TOTAL_PIXELS // 1_000_000} million"):
        parse_expand({"left": 1000, "top": 1000, "right": 1000, "bottom": 1000}, 6000, 6000)
    parse_expand({"left": 500, "top": 0, "right": 500, "bottom": 0}, 6000, 6000)


def test_a_photo_too_small_to_expand_is_refused():
    with pytest.raises(ValueError, match="too small"):
        parse_expand({"left": 10, "top": 0, "right": 0, "bottom": 0}, 40, 600)


def test_passes_are_capped_at_two_and_add_up():
    assert MAX_PASSES == 2
    quarter = parse_expand({"left": 250, "top": 150, "right": 250, "bottom": 150}, 1000, 600)
    assert plan_passes(quarter, 1000, 600) == [quarter]
    half = parse_expand({"left": 500, "top": 300, "right": 400, "bottom": 10}, 1000, 600)
    passes = plan_passes(half, 1000, 600)
    assert len(passes) == 2
    for side in ("left", "top", "right", "bottom"):
        assert sum(getattr(p, side) for p in passes) == getattr(half, side)
        # A pass adds at most a quarter of the photo's own side.
        limit = (1000 if side in ("left", "right") else 600) // 4
        assert all(getattr(p, side) <= limit for p in passes)
    assert all(p.left + p.top + p.right + p.bottom > 0 for p in passes)


def test_the_reference_is_a_green_canvas_with_the_photo_in_place():
    photo = Image.fromarray(np.full((60, 100, 3), 77, np.uint8))
    add = Expand(20, 10, 40, 0)
    reference, box = build_reference(photo, add, (320, 224))
    assert reference.size == (320, 224)
    canvas_w, canvas_h = 160, 70
    assert box == (
        round(20 * 320 / canvas_w),
        round(10 * 224 / canvas_h),
        round(120 * 320 / canvas_w),
        round(70 * 224 / canvas_h),
    )
    pixels = np.asarray(reference)
    assert tuple(pixels[0, 0]) == FILL_RGB == (0, 255, 0)
    assert tuple(pixels[-1, -1]) == FILL_RGB or box[3] == 224
    x0, y0, x1, y1 = box
    assert np.all(pixels[y0:y1, x0:x1] == 77)
    assert tuple(pixels[y0 - 1, x0]) == FILL_RGB and tuple(pixels[y0, x1]) == FILL_RGB


# ---------------------------------------------------------------- composite


def scene(width, height):
    """A smooth, coloured picture with a little texture, standing for a real photo."""
    y, x = np.mgrid[0:height, 0:width].astype(np.float32)
    r = 90 + 60 * np.sin(x / 83.0) + 25 * np.cos(y / 61.0)
    g = 110 + 50 * np.cos(x / 97.0 + y / 131.0)
    b = 140 + 40 * np.sin(y / 71.0 - x / 149.0)
    rng = np.random.default_rng(3)
    picture = np.stack([r, g, b], -1) + rng.normal(0, 2.0, (height, width, 3))
    return np.clip(picture, 0, 255).astype(np.uint8)


def fake_model(canvas_scene, reference, box, *, brighten=7, shift=(0, 0, 0)):
    """What the model gives back: the whole scene (the true continuation), redrawn a little
    brighter, as the real one does."""
    out = canvas_scene.astype(np.float32) + brighten + np.array(shift, np.float32)
    return Image.fromarray(np.clip(out, 0, 255).astype(np.uint8))


DEFAULT_ADD = Expand(60, 40, 80, 20)


def setup_case(width=400, height=300, add=DEFAULT_ADD, max_dimension=512):
    from localsr.core.image_edit import edit_dimensions

    canvas_w, canvas_h = width + add.left + add.right, height + add.top + add.bottom
    full = scene(canvas_w, canvas_h)
    photo = full[add.top : add.top + height, add.left : add.left + width].copy()
    dims = edit_dimensions(canvas_w, canvas_h, max_dimension)
    reference, box = build_reference(Image.fromarray(photo), add, dims)
    model_scene = np.asarray(Image.fromarray(full).resize(dims, Image.Resampling.LANCZOS))
    return full, photo, add, dims, reference, box, model_scene


def test_original_pixels_are_byte_exact_and_the_size_is_the_planned_one():
    full, photo, add, dims, reference, box, model_scene = setup_case()
    model = fake_model(model_scene, reference, box)
    result = compose(Image.fromarray(photo), add, model, reference, box)
    assert result.size == (400 + 60 + 80, 300 + 40 + 20)
    out = np.asarray(result)
    assert out.shape[2] == 3
    inside = out[add.top : add.top + 300, add.left : add.left + 400]
    assert inside.tobytes() == photo.tobytes()


def test_exactness_holds_on_a_random_photo_and_keeps_alpha():
    rng = np.random.default_rng(1)
    rgba = rng.integers(0, 256, (120, 160, 4), dtype=np.uint8)
    add = Expand(30, 0, 0, 30)
    dims = (192, 160)
    reference, box = build_reference(Image.fromarray(rgba, "RGBA"), add, dims)
    model = Image.fromarray(rng.integers(0, 256, (160, 192, 3), dtype=np.uint8))
    result = compose(Image.fromarray(rgba, "RGBA"), add, model, reference, box)
    out = np.asarray(result)
    assert result.mode == "RGBA" and out.shape == (150, 190, 4)
    assert out[0:120, 30:190].tobytes() == rgba.tobytes()
    # The new area is opaque.
    assert np.all(out[120:, :, 3] == 255) and np.all(out[:, :30, 3] == 255)


def test_the_new_border_is_tone_matched_to_the_original():
    full, photo, add, dims, reference, box, model_scene = setup_case()
    model = fake_model(model_scene, reference, box, brighten=7, shift=(6, -3, 2))
    result = np.asarray(compose(Image.fromarray(photo), add, model, reference, box)).astype(float)
    truth = full.astype(float)
    new_area = np.ones(result.shape[:2], bool)
    new_area[add.top : add.top + 300, add.left : add.left + 400] = False
    raw_error = np.abs(np.asarray(model.resize(result.shape[1::-1])).astype(float) - truth)[
        new_area
    ].mean(0)
    matched_error = np.abs(result - truth)[new_area].mean(0)
    assert raw_error.max() > 6.5  # the model's shift is there to be removed
    assert matched_error.max() < 3.0
    assert abs((result - truth)[new_area].mean(0)).max() < 1.5


def test_seam_metric_passes_with_the_match_and_fails_without():
    full, photo, add, dims, reference, box, model_scene = setup_case()
    model = fake_model(model_scene, reference, box, brighten=7, shift=(10, -6, 4))
    good = compose(Image.fromarray(photo), add, model, reference, box)
    ratio, colour = seam_metric(np.asarray(good), add)
    assert ratio <= 1.3 and colour <= 3.0, (ratio, colour)
    # A negative control: the model's picture pasted as is, with the original on top.
    raw = np.asarray(model.resize(good.size, Image.Resampling.BICUBIC)).copy()
    raw[add.top : add.top + 300, add.left : add.left + 400] = photo
    bad_ratio, bad_colour = seam_metric(raw, add)
    assert bad_colour > 6.0 and bad_ratio > 1.3, (bad_ratio, bad_colour)


def test_the_seam_follows_the_original_even_when_the_model_redraws_unevenly():
    full, photo, add, dims, reference, box, model_scene = setup_case()
    lopsided = model_scene.astype(np.float32)
    x0, y0, x1, y1 = box
    lopsided[:, : x0 + (x1 - x0) // 2] += 12  # the left half of the redraw sits lighter
    model = Image.fromarray(np.clip(lopsided, 0, 255).astype(np.uint8))
    out = np.asarray(compose(Image.fromarray(photo), add, model, reference, box))
    ratio, colour = seam_metric(out, add)
    assert colour <= 4.0, colour


# ---------------------------------------------------------------- the tag


XMP_MARK = COMPOSITE_SOURCE_TYPE.encode()


def test_the_source_type_is_the_iptc_composite_with_trained_media_term():
    assert COMPOSITE_SOURCE_TYPE == (
        "http://cv.iptc.org/newscodes/digitalsourcetype/compositeWithTrainedAlgorithmicMedia"
    )


def test_png_with_tag_holds_the_xmp_and_reads_back():
    data = png_with_tag(Image.new("RGB", (8, 8), "red"))
    assert XMP_MARK in data
    with Image.open(io.BytesIO(data)) as image:
        assert image.format == "PNG"
        assert "DigitalSourceType" in image.info["XML:com.adobe.xmp"]
        assert image.getpixel((0, 0)) == (255, 0, 0)


@pytest.mark.parametrize("fmt,suffix", [("png", ".png"), ("jpg", ".jpg"), ("tif", ".tif")])
def test_embed_composite_tag_adds_it_to_finished_files_and_keeps_the_picture(tmp_path, fmt, suffix):
    path = tmp_path / f"out{suffix}"
    pixels = scene(64, 48)
    Image.fromarray(pixels).save(path, quality=95) if fmt == "jpg" else Image.fromarray(
        pixels
    ).save(path)
    before = Image.open(path).convert("RGB").tobytes()
    assert embed_composite_tag(path, fmt) is None
    assert XMP_MARK in path.read_bytes()
    with Image.open(path) as image:
        assert image.convert("RGB").tobytes() == before


def test_embed_composite_tag_webp_holds_it_too(tmp_path):
    path = tmp_path / "out.webp"
    Image.fromarray(scene(64, 48)).save(path, lossless=True)
    before = Image.open(path).convert("RGB").tobytes()
    assert embed_composite_tag(path, "webp") is None
    assert XMP_MARK in path.read_bytes()
    assert Image.open(path).convert("RGB").tobytes() == before


@pytest.mark.parametrize("fmt", ["heic", "dng", "fits"])
def test_formats_that_cannot_hold_the_tag_say_so_and_leave_the_file_alone(tmp_path, fmt):
    path = tmp_path / f"out.{fmt}"
    path.write_bytes(b"not touched")
    note = embed_composite_tag(path, fmt)
    assert note and "cannot" in note and fmt.upper() in note.upper()
    assert path.read_bytes() == b"not touched"


def test_a_tag_twice_is_added_once(tmp_path):
    path = tmp_path / "out.png"
    Image.new("RGB", (8, 8)).save(path)
    embed_composite_tag(path, "png")
    embed_composite_tag(path, "png")
    assert path.read_bytes().count(XMP_MARK) == 1


def test_the_app_export_path_writes_the_tag_when_the_job_asks_for_it(tmp_path):
    """The image job's save (After: Upscale and every export) tags the file it published."""
    from localsr.worker.image_job import tag_saved_output

    class Manager:
        last_published_sha256 = "old"
        notes: list = []

    path = tmp_path / "up.jpg"
    Image.fromarray(scene(32, 32)).save(path, quality=90)
    manager = Manager()
    notes = tag_saved_output(
        manager, {"output_path": str(path), "output_format": "jpg", "composite_tag": True}
    )
    assert notes == [] and XMP_MARK in path.read_bytes()
    assert manager.last_published_sha256 == hashlib.sha256(path.read_bytes()).hexdigest()
    heic = tmp_path / "up.heic"
    heic.write_bytes(b"heic")
    notes = tag_saved_output(
        Manager(), {"output_path": str(heic), "output_format": "heic", "composite_tag": True}
    )
    assert len(notes) == 1 and "HEIC" in notes[0]
    plain = tmp_path / "plain.jpg"
    Image.fromarray(scene(32, 32)).save(plain)
    assert tag_saved_output(Manager(), {"output_path": str(plain), "output_format": "jpg"}) == []
    assert XMP_MARK not in plain.read_bytes()


# ---------------------------------------------------------------- the edit job


class Recorder:
    """A stand-in for sd-cli: each run writes the scene it was asked for, redrawn brighter."""

    def __init__(self, full_scene_for):
        self.commands: list[list[str]] = []
        self.references: list[np.ndarray] = []
        self.full_scene_for = full_scene_for

    def process(self, cancel_after: int | None = None, cancel: threading.Event | None = None):
        recorder = self

        class Process:
            def __init__(self, guard_command, **_kwargs):
                spec = json.loads(Path(guard_command[-1]).read_text())
                native = spec["command"]
                recorder.commands.append(native)
                width, height = (
                    int(native[native.index("-W") + 1]),
                    int(native[native.index("-H") + 1]),
                )
                reference = np.asarray(Image.open(native[native.index("-r") + 1]).convert("RGB"))
                recorder.references.append(reference.copy())
                out = recorder.full_scene_for(reference, width, height)
                Image.fromarray(out).save(native[native.index("-o") + 1])
                if cancel is not None and cancel_after == len(recorder.commands):
                    cancel.set()
                self.stdin = io.BytesIO()
                self.stdout = io.BytesIO(b"fixture log\n")
                self.returncode = 0

            def poll(self):
                return self.returncode

        return Process


def fill_green_with_gradient(reference, width, height):
    """The model's answer: the reference with the green parts continued from their neighbours,
    and everything a little brighter."""
    out = reference.astype(np.float32).copy()
    green = (reference[..., 0] == 0) & (reference[..., 1] == 255) & (reference[..., 2] == 0)
    for y in range(height):
        row = green[y]
        if row.any() and (~row).any():
            ok = np.nonzero(~row)[0]
            out[y, row] = out[y, ok[np.abs(ok[:, None] - np.nonzero(row)[0][None]).argmin(0)]]
    for x in range(width):
        col = green[:, x]
        if col.any() and (~col).any():
            ok = np.nonzero(~col)[0]
            out[col, x] = out[ok[np.abs(ok[:, None] - np.nonzero(col)[0][None]).argmin(0)], x]
    return np.clip(out + 7, 0, 255).astype(np.uint8)


def edit_request(tmp_path, **changes):
    data = {
        "job_id": "job",
        "image_path": str(tmp_path / "source.png"),
        "output_path": str(tmp_path / "output.png"),
        "model_id": "flux2_klein_4b_q4_0",
        "bundle_dir": str(tmp_path / "models"),
        "runtime_path": str(tmp_path / "sd-cli"),
        "prompt": "",
        "device": "mps",
        "max_dimension": 512,
        "steps": 4,
        "seed": 42,
        "scratch_directory": str(tmp_path / "scratch"),
        "expand": {"left": 100, "top": 0, "right": 100, "bottom": 0},
        "expand_lora_path": str(tmp_path / "models" / LORA_NAME),
    }
    data.update(changes)
    return data


def prepare(monkeypatch, tmp_path, size=(400, 300)):
    (tmp_path / "scratch").mkdir(exist_ok=True)
    (tmp_path / "models").mkdir(exist_ok=True)
    photo = scene(*size)
    Image.fromarray(photo).save(tmp_path / "source.png")
    content = b"expand lora"
    (tmp_path / "models" / LORA_NAME).write_bytes(content)
    addon = {
        **image_edit.expand_addon("flux2-klein-4b"),
        "files": [
            {
                **image_edit.expand_addon("flux2-klein-4b")["files"][0],
                "size_bytes": len(content),
                "sha256": hashlib.sha256(content).hexdigest(),
            }
        ],
    }
    monkeypatch.setattr(image_edit, "expand_addon", lambda family: addon)
    monkeypatch.setattr(image_edit, "check_runtime", lambda _: tmp_path / "sd-cli")
    lora_checks = []
    monkeypatch.setattr(
        image_edit,
        "require_lora_support",
        lambda runtime, what="Quick": lora_checks.append(runtime),
    )
    monkeypatch.setattr(
        image_edit,
        "verify_bundle",
        lambda bundle, directory, *_: {
            entry["role"]: Path(directory) / entry["filename"] for entry in bundle["files"]
        },
    )
    return photo, lora_checks


MEMORY = EditMemory(16 * GIB, int(16 * 0.70 * GIB), unified=True)


def run_job(monkeypatch, tmp_path, data, *, cancel=None, cancel_after=None):
    recorder = Recorder(fill_green_with_gradient)
    monkeypatch.setattr(image_edit.subprocess, "Popen", recorder.process(cancel_after, cancel))
    messages = []
    image_edit.run_edit_job(
        data, cancel or threading.Event(), messages.append, sampler=lambda _: MEMORY
    )
    return recorder, messages


def test_expand_job_runs_one_pass_with_the_green_canvas_and_the_lora(monkeypatch, tmp_path):
    photo, lora_checks = prepare(monkeypatch, tmp_path)
    data = edit_request(tmp_path)
    recorder, messages = run_job(monkeypatch, tmp_path, data)
    assert len(recorder.commands) == 1
    native = recorder.commands[0]
    prompt = native[native.index("-p") + 1]
    assert prompt == f"{DEFAULT_PROMPT} <lora:{LORA_NAME}:1>"
    assert native[native.index("--lora-model-dir") + 1] == str(tmp_path / "models")
    assert native[native.index("--steps") + 1] == "4"
    assert lora_checks == [tmp_path / "sd-cli"]
    reference = recorder.references[0]
    assert tuple(reference[0, 0]) == (0, 255, 0)
    with Image.open(tmp_path / "output.png") as result:
        assert result.size == (600, 300)
        out = np.asarray(result.convert("RGB"))
    assert out[:, 100:500].tobytes() == photo.tobytes()
    done = [m for m in messages if type(m).__name__ == "JobCompleted"]
    assert len(done) == 1
    assert "AI generated" in done[0].notes and "composite" in done[0].notes


def test_a_user_prompt_replaces_the_default_instruction(monkeypatch, tmp_path):
    prepare(monkeypatch, tmp_path)
    recorder, _ = run_job(monkeypatch, tmp_path, edit_request(tmp_path, prompt="more sky"))
    native = recorder.commands[0]
    prompt = native[native.index("-p") + 1]
    assert prompt.startswith(f"{DEFAULT_PROMPT}. more sky <lora:")


def test_the_output_png_carries_the_composite_tag(monkeypatch, tmp_path):
    prepare(monkeypatch, tmp_path)
    run_job(monkeypatch, tmp_path, edit_request(tmp_path))
    data = (tmp_path / "output.png").read_bytes()
    assert XMP_MARK in data


def test_a_big_expand_takes_two_passes_and_no_more(monkeypatch, tmp_path):
    photo, _ = prepare(monkeypatch, tmp_path)
    data = edit_request(
        tmp_path, expand={"left": 200, "top": 150, "right": 200, "bottom": 150}, max_dimension=512
    )
    recorder, messages = run_job(monkeypatch, tmp_path, data)
    assert len(recorder.commands) == MAX_PASSES == 2
    with Image.open(tmp_path / "output.png") as result:
        assert result.size == (800, 600)
        out = np.asarray(result.convert("RGB"))
    assert out[150:450, 200:600].tobytes() == photo.tobytes()
    # The second pass starts from the first one's result: a green frame round a full picture.
    second = recorder.references[1]
    green = (second[..., 0] == 0) & (second[..., 1] == 255) & (second[..., 2] == 0)
    height, width = green.shape
    assert green[0, 0] and not green[height // 4 : -height // 4, width // 4 : -width // 4].any()
    steps = [m for m in messages if type(m).__name__ == "ProgressUpdate"]
    assert steps and max(m.total_tiles for m in steps) >= 4


def test_same_seed_gives_the_same_bytes_and_the_next_seed_a_different_command(
    monkeypatch, tmp_path
):
    prepare(monkeypatch, tmp_path)
    run_job(monkeypatch, tmp_path, edit_request(tmp_path, output_path=str(tmp_path / "a.png")))
    first = run_job(
        monkeypatch, tmp_path, edit_request(tmp_path, output_path=str(tmp_path / "b.png"))
    )
    third, _ = run_job(
        monkeypatch, tmp_path, edit_request(tmp_path, output_path=str(tmp_path / "c.png"), seed=43)
    )
    assert (tmp_path / "a.png").read_bytes() == (tmp_path / "b.png").read_bytes()
    seed = lambda native: native[native.index("--seed") + 1]  # noqa: E731
    assert seed(first[0].commands[0]) == "42" and seed(third.commands[0]) == "43"


def test_cancel_before_the_first_pass_writes_nothing(monkeypatch, tmp_path):
    prepare(monkeypatch, tmp_path)
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(InterruptedError):
        run_job(monkeypatch, tmp_path, edit_request(tmp_path), cancel=cancel)
    assert not (tmp_path / "output.png").exists()


def test_cancel_between_the_passes_writes_nothing_and_skips_the_second_run(monkeypatch, tmp_path):
    prepare(monkeypatch, tmp_path)
    cancel = threading.Event()
    data = edit_request(tmp_path, expand={"left": 200, "top": 150, "right": 200, "bottom": 150})
    recorder = Recorder(fill_green_with_gradient)
    monkeypatch.setattr(image_edit.subprocess, "Popen", recorder.process(1, cancel))
    with pytest.raises(InterruptedError):
        image_edit.run_edit_job(data, cancel, lambda _: None, sampler=lambda _: MEMORY)
    assert len(recorder.commands) == 1
    assert not (tmp_path / "output.png").exists()
    assert list((tmp_path / "scratch").iterdir()) == []


def test_expand_and_a_mask_exclude_each_other(monkeypatch, tmp_path):
    prepare(monkeypatch, tmp_path)
    with pytest.raises(ValueError, match="mask"):
        image_edit.validate_request(edit_request(tmp_path, mask_path=str(tmp_path / "m.png")))


def test_expand_takes_no_references_and_needs_klein_and_its_lora(monkeypatch, tmp_path):
    prepare(monkeypatch, tmp_path)
    with pytest.raises(ValueError, match="reference"):
        image_edit.validate_request(
            edit_request(tmp_path, reference_paths=[str(tmp_path / "r.png")])
        )
    with pytest.raises(ValueError, match="FLUX.2 klein 4B"):
        image_edit.validate_request(edit_request(tmp_path, model_id="qwen_edit_2511_q2_k"))
    with pytest.raises(ValueError, match="Expand add-on"):
        image_edit.validate_request(edit_request(tmp_path, expand_lora_path=None))


def test_without_expand_an_empty_prompt_is_still_refused():
    with pytest.raises(ValueError, match="Describe the edit"):
        image_edit.validate_request(
            {"model_id": "flux2_klein_4b_q4_0", "prompt": "  ", "device": "mps"}
        )


def test_the_job_request_carries_expand_and_validates():
    request = EditJobRequest(*["x"] * 8)
    assert "expand" not in json.loads(request.to_json())["data"]
    base = {
        "job_id": "j",
        "image_path": "/in/photo.png",
        "output_path": "/out/photo_expanded.png",
        "model_id": "flux2_klein_4b_q4_0",
        "bundle_dir": "/models/klein",
        "runtime_path": "/bin/sd-cli",
        "prompt": "",
        "device": "mps",
        "max_dimension": 512,
        "steps": 4,
        "seed": 1,
        "accepted_terms": False,
    }
    validate_edit_job(
        {
            **base,
            "expand": {"left": 1, "top": 0, "right": 0, "bottom": 0},
            "expand_lora_path": "/models/" + LORA_NAME,
        }
    )
    with pytest.raises(InvalidRequest, match="expand"):
        validate_edit_job({**base, "expand": {"left": -1, "top": 0, "right": 0, "bottom": 0}})
    with pytest.raises(InvalidRequest, match="expand_lora_path"):
        validate_edit_job({**base, "expand": {"left": 1, "top": 0, "right": 0, "bottom": 0}})


def test_catalogue_lists_the_pinned_addon_and_never_as_an_edit_model():
    addon = image_edit.expand_addon("flux2-klein-4b")
    assert addon["kind"] == "task_addon" and addon["task"] == "expand"
    assert addon["model_id"] == "flux2_klein_4b_expand"
    (lora,) = addon["files"]
    assert lora["filename"] == LORA_NAME
    assert lora["size_bytes"] == 76_038_936
    assert lora["sha256"] == "b8a5142b40f2e24aa1f5cfd0710323188836f49ea70b15b5f85b1e364316bc5b"
    assert "b11770ac6a3cf9325dcf81742c12b1c4e257880f" in lora["download_url"]
    assert addon["license_name"] == "Apache-2.0" and addon["commercial_use_allowed"]
    assert addon["model_id"] not in {m["model_id"] for m in image_edit.edit_catalog()}
    assert image_edit.expand_addon("qwen-image-edit-2511") is None


# ---------------------------------------------------------------- Labs off


def test_labs_off_costs_nothing_the_expand_module_is_not_even_loaded(monkeypatch, tmp_path):
    """An ordinary edit never imports image_expand and gets the exact command it always did."""
    code = (
        "import sys\n"
        "from localsr.core import image_edit\n"
        "assert 'localsr.core.image_expand' not in sys.modules\n"
        "image_edit.validate_request({'model_id': 'flux2_klein_4b_q4_0', 'prompt': 'Brighten',"
        " 'device': 'mps'})\n"
        "assert 'localsr.core.image_expand' not in sys.modules\n"
        "print('ok')\n"
    )
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120)
    assert done.returncode == 0 and done.stdout.strip() == "ok", done.stderr


def test_an_ordinary_edit_is_unchanged_by_the_expand_code(monkeypatch, tmp_path):
    prepare(monkeypatch, tmp_path)
    data = edit_request(tmp_path, prompt="Brighten the sky")
    data.pop("expand")
    data.pop("expand_lora_path")
    recorder, _ = run_job(monkeypatch, tmp_path, data)
    native = recorder.commands[0]
    assert native[native.index("-p") + 1] == "Brighten the sky"
    assert "--lora-model-dir" not in native
    assert XMP_MARK not in (tmp_path / "output.png").read_bytes()
    with Image.open(tmp_path / "output.png") as result:
        assert result.size == (384, 288)


# ---------------------------------------------------------------- parity with the window


def test_the_window_and_the_engine_agree_on_the_shared_cases():
    """tests/fixtures/expand-cases.json is also asserted by desktop/src/lib/expand.test.ts."""
    cases = json.loads(
        (Path(__file__).parent / "fixtures" / "expand-cases.json").read_text(encoding="utf-8")
    )["cases"]
    for case in cases:
        width, height = case["photo"]
        left, top, right, bottom = case["sides"]
        raw = {"left": left, "top": top, "right": right, "bottom": bottom}
        if not case["valid"]:
            with pytest.raises(ValueError):
                parse_expand(raw, width, height)
            continue
        add = parse_expand(raw, width, height)
        got = [[p.left, p.top, p.right, p.bottom] for p in plan_passes(add, width, height)]
        assert got == case["passes"], case
