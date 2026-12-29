"""Generative Expand (Labs prototype, issue #270): canvas maths, the exact composite, the colour,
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
    side_limit,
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


def test_the_cap_is_two_passes_for_every_photo_size_even_odd_ones():
    # The side cap (half) must always fit in two passes, and no pass may add more than the
    # other pass's limit (a quarter, rounded up by at most one pixel on odd sizes).
    for width in (64, 99, 101, 103, 1003):
        limit = side_limit(width)
        assert limit == width // 2
        add = parse_expand({"left": limit, "top": 0, "right": limit, "bottom": 0}, width, 200)
        passes = plan_passes(add, width, 200)
        assert len(passes) <= MAX_PASSES
        assert sum(p.left for p in passes) == limit
        assert max(p.left for p in passes) <= (limit + 1) // 2
        with pytest.raises(ValueError, match="half"):
            parse_expand({"left": limit + 1, "top": 0, "right": 0, "bottom": 0}, width, 200)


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


# What the real model does (measured on 20 of the owner's photos, 22 Dec 2026, ddp): its redraw
# of the photo area is green where it is far from the green border (+20 levels G in the middle)
# and only a little off next to it (+1/+3.5/+7 R/G/B), and its new area carries that small edge
# cast, not the green one. A stand-in brightened evenly everywhere (the round-1 test) hides what a
# global match does to such a picture, so these stand-ins have the green cast and local variation.
EDGE_CAST = np.array([1.0, 3.5, 7.0], np.float32)
CENTRE_CAST = np.array([0.0, 20.0, 5.0], np.float32)


def green_border(reference):
    return (reference[..., 0] == 0) & (reference[..., 1] == 255) & (reference[..., 2] == 0)


def cast_model(reference, truth):
    """The model's answer for ``reference``: ``truth`` (the true scene at the model size) in the
    green area with the small edge cast, and the redraw of the rest green-tinted the further it
    is from the green border, as the real model's is."""
    import cv2

    green = green_border(reference)
    redraw = reference.astype(np.float32)
    distance = cv2.distanceTransform((~green).astype(np.uint8), cv2.DIST_L2, 5)
    reach = 0.25 * min(reference.shape[:2])
    share = np.clip(distance / reach, 0.0, 1.0)[..., None]
    # Its middle also has more contrast than the photo (the round-1 match measured a gain of
    # about 0.88 on real redraws); next to the green border it follows the photo.
    centre = redraw[~green].mean(0)
    redraw = redraw + share * 0.15 * (redraw - centre)
    redraw = redraw + EDGE_CAST + (CENTRE_CAST - EDGE_CAST) * share
    fill = truth.astype(np.float32) + EDGE_CAST
    out = np.where(green[..., None], fill, redraw)
    # Local variation: the top-left third of the picture sits lighter, redraw and fill alike.
    height, width = green.shape
    out[: height // 3, : width // 3] += 9.0
    return Image.fromarray(np.clip(out, 0, 255).astype(np.uint8))


def new_area_mask(shape, add, width, height):
    mask = np.ones(shape[:2], bool)
    mask[add.top : add.top + height, add.left : add.left + width] = False
    return mask


def far_from_photo(shape, add, width, height, distance):
    """The new area more than ``distance`` px from the photo."""
    mask = np.ones(shape[:2], bool)
    mask[
        max(0, add.top - distance) : add.top + height + distance,
        max(0, add.left - distance) : add.left + width + distance,
    ] = False
    return mask


def magenta_shift(error):
    """How far the green channel fell below red and blue, in levels (positive: magenta)."""
    return float(0.5 * (error[..., 0] + error[..., 2]).mean() - error[..., 1].mean())


def test_a_green_tinted_redraw_does_not_turn_the_new_area_magenta():
    full, photo, add, dims, reference, box, model_scene = setup_case()
    model = cast_model(np.asarray(reference), model_scene)
    result = np.asarray(compose(Image.fromarray(photo), add, model, reference, box)).astype(float)
    far = far_from_photo(result.shape, add, 400, 300, 30)
    error = (result - full.astype(float))[far]
    # The round-1 global match subtracted the redraw's green from the new area: about -13
    # levels of green against red and blue. Now only the small edge cast is left, and it is
    # taken out too (the seam correction is carried over the whole new area).
    assert magenta_shift(error) < 1.5, magenta_shift(error)
    assert np.abs(error.mean(0)).max() < 2.5, error.mean(0)
    ratio, colour = seam_metric(result.astype(np.uint8), add)
    assert colour <= 3.0, colour


def test_the_new_area_keeps_the_models_content_and_only_its_colour_offset_is_taken_out():
    full, photo, add, dims, reference, box, model_scene = setup_case()
    # A model whose new area has its own content: a light patch the photo knows nothing of.
    patched = model_scene.astype(np.float32).copy()
    x0, y0, x1, y1 = box
    patched[: max(4, y0 // 2), :] += 25.0
    model = cast_model(np.asarray(reference), np.clip(patched, 0, 255))
    result = np.asarray(compose(Image.fromarray(photo), add, model, reference, box)).astype(float)
    top_rows = result[: max(1, add.top // 2 - 4), add.left + 40 : add.left + 360]
    below = result[add.top - 12 : add.top - 6, add.left + 40 : add.left + 360]
    truth_top = full[: max(1, add.top // 2 - 4), add.left + 40 : add.left + 360].astype(float)
    truth_below = full[add.top - 12 : add.top - 6, add.left + 40 : add.left + 360].astype(float)
    # The patch survives (about +25 against the true scene), the rows next to the photo do not.
    assert (top_rows - truth_top).mean() > 15.0
    assert abs((below - truth_below).mean()) < 4.0


def test_a_black_and_white_photo_gets_a_neutral_new_area():
    full, photo, add, dims, reference, box, model_scene = setup_case()
    grey = np.asarray(Image.fromarray(photo).convert("L").convert("RGB"))
    reference, box = build_reference(Image.fromarray(grey), add, dims)
    # The model colours its fill (it does on real black-and-white photos), plus its green cast.
    model = cast_model(np.asarray(reference), model_scene)
    result = np.asarray(compose(Image.fromarray(grey), add, model, reference, box))
    new = new_area_mask(result.shape, add, 400, 300)
    chroma = result.max(-1).astype(int) - result.min(-1).astype(int)
    assert np.percentile(chroma[new], 99) <= 2, np.percentile(chroma[new], 99)
    assert result[add.top : add.top + 300, add.left : add.left + 400].tobytes() == grey.tobytes()
    # The fill still has the model's light and dark, not a flat grey.
    assert result[new].std() > 10.0


def test_a_muted_colour_photo_keeps_its_colour_fill():
    full, photo, add, dims, reference, box, model_scene = setup_case()
    # Fog: a low-saturation photo is still a colour photo.
    muted = 0.8 * np.asarray(
        Image.fromarray(photo).convert("L").convert("RGB"), np.float32
    ) + 0.2 * photo.astype(np.float32)
    muted = np.clip(muted, 0, 255).astype(np.uint8)
    assert np.percentile(muted.max(-1).astype(int) - muted.min(-1).astype(int), 99) > 12
    reference, box = build_reference(Image.fromarray(muted), add, dims)
    model = cast_model(np.asarray(reference), model_scene)
    result = np.asarray(compose(Image.fromarray(muted), add, model, reference, box))
    new = far_from_photo(result.shape, add, 400, 300, 30)
    chroma = result.max(-1).astype(int) - result.min(-1).astype(int)
    assert np.percentile(chroma[new], 50) > 20


def test_two_passes_leave_no_band_where_the_second_pass_starts(tmp_path):
    """45 % on the right: two passes (25 % + 20 %). The second pass works on the first one's
    result; the band where it starts must not show."""
    from localsr.core.image_edit import edit_dimensions
    from localsr.core.image_expand import run_passes

    width, height, extra = 400, 300, 180
    full = scene(width + extra, height)
    photo = full[:, :width].copy()
    runs = []

    def run_native(reference_path, result_path, dimensions, index, count):
        reference = np.asarray(Image.open(reference_path).convert("RGB"))
        canvas_w = width + (100 if index == 0 else extra)
        truth = np.asarray(
            Image.fromarray(full[:, :canvas_w]).resize(dimensions, Image.Resampling.LANCZOS)
        )
        cast_model(reference, truth).save(result_path)
        runs.append(dimensions)

    out = run_passes(
        Image.fromarray(photo),
        {"left": 0, "top": 0, "right": extra, "bottom": 0},
        max_dimension=384,
        run_native=run_native,
        work=tmp_path,
        cancel=threading.Event(),
    )
    assert len(runs) == 2 and edit_dimensions(width + extra, height, 384) == runs[1]
    result = np.asarray(out).astype(float)
    assert result[:, :width].astype(np.uint8).tobytes() == photo.tobytes()
    error = result - full.astype(float)
    boundary = width + 100
    first = error[:, boundary - 20 : boundary].mean((0, 1))
    second = error[:, boundary + 12 : boundary + 40].mean((0, 1))
    assert np.abs(second - first).max() < 2.5, (first, second)
    assert magenta_shift(error[:, width + 10 :]) < 3.0  # round 1: about 17


def test_seam_metric_passes_with_the_seam_correction_and_fails_without():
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


def test_subpixel_box_rounding_leaves_no_step_on_a_sharp_crossing_stripe():
    """283 * 512 / 2000 = 72.448 and 201 * 320 / 1250 = 51.456: both model coordinates round by
    about 0.45 model px (~1.8 canvas px). A sharp stripe crossing the border must not step."""
    width, height = 1717, 1049
    add = Expand(283, 201, 0, 0)
    canvas_w, canvas_h = add.canvas(width, height)
    model_w, model_h = 512, 320
    assert abs((add.left * model_w / canvas_w) - round(add.left * model_w / canvas_w)) > 0.44
    assert abs((add.top * model_h / canvas_h) - round(add.top * model_h / canvas_h)) > 0.45

    y = np.arange(canvas_h, dtype=np.float32)[:, None] + 0.5
    x = np.arange(canvas_w, dtype=np.float32)[None, :] + 0.5
    stripe = 128.0 + 70.0 * np.tanh(np.sin((y + 0.8 * x) / 11.0) * 6.0)
    full = np.clip(np.stack([stripe + 18.0, stripe, stripe - 22.0], axis=-1), 0.0, 255.0).astype(
        np.uint8
    )
    photo = full[add.top :, add.left :].copy()
    reference, box = build_reference(Image.fromarray(photo), add, (model_w, model_h))

    # The model sees the photo starting at (box[0], box[1]) and continues the stripe from there.
    full_im = Image.fromarray(full)
    model_im = Image.new("RGB", (model_w, model_h))
    x0, y0, x1, y1 = box
    model_im.paste(
        full_im.resize((x0, y0), Image.Resampling.LANCZOS, box=(0, 0, add.left, add.top)), (0, 0)
    )
    model_im.paste(
        full_im.resize(
            (x1 - x0, y0), Image.Resampling.LANCZOS, box=(add.left, 0, canvas_w, add.top)
        ),
        (x0, 0),
    )
    model_im.paste(
        full_im.resize(
            (x0, y1 - y0), Image.Resampling.LANCZOS, box=(0, add.top, add.left, canvas_h)
        ),
        (0, y0),
    )
    model_im.paste(
        full_im.resize(
            (x1 - x0, y1 - y0),
            Image.Resampling.LANCZOS,
            box=(add.left, add.top, canvas_w, canvas_h),
        ),
        (x0, y0),
    )
    model = Image.fromarray(
        np.clip(np.asarray(model_im, np.float32) + 6.0, 0.0, 255.0).astype(np.uint8)
    )

    out = np.asarray(compose(Image.fromarray(photo), add, model, reference, box))
    assert out[add.top :, add.left :].tobytes() == photo.tobytes()
    ratio, colour = seam_metric(out, add)
    assert ratio <= 1.25 and colour <= 2.0, (ratio, colour)
    geometric_error = np.abs(
        out[add.top :, add.left - 25].astype(float) - full[add.top :, add.left - 25].astype(float)
    ).mean()
    assert geometric_error < 5.0, geometric_error


def test_sharp_features_crossing_an_aligned_border_leave_no_one_pixel_step():
    """Even when box coordinates need no rounding (200 * 250 / 1000 == 50), the model runs at
    1/4 resolution, so sharp edges crossing the border come back softer than the photo's border
    row or column and must meet it smoothly without a 1 px cliff."""
    width, height = 800, 600
    add = Expand(200, 0, 0, 0)
    canvas_w = width + add.left
    dims = (250, 150)
    y, x = np.mgrid[0:height, 0:canvas_w].astype(np.float32)
    bands = 125.0 + 60.0 * np.tanh(np.sin(y / 12.0) * 10.0) + 15.0 * np.sin(x / 90.0)
    full = np.clip(np.stack([bands + 18.0, bands, bands - 22.0], axis=-1), 0.0, 255.0).astype(
        np.uint8
    )
    photo = full[:, add.left :].copy()
    reference, box = build_reference(Image.fromarray(photo), add, dims)
    assert box == (50, 0, 250, 150)
    model_scene = (
        np.asarray(Image.fromarray(full).resize(dims, Image.Resampling.LANCZOS), dtype=np.float32)
        + 6.0
    )
    model = Image.fromarray(np.clip(model_scene, 0.0, 255.0).astype(np.uint8))

    out = np.asarray(compose(Image.fromarray(photo), add, model, reference, box))
    assert out[:, add.left :].tobytes() == photo.tobytes()
    ratio, colour = seam_metric(out, add)
    assert ratio <= 1.25 and colour <= 2.0, (ratio, colour)


def test_two_pass_max_expand_leaves_no_vertical_line_at_the_pass_midpoint(tmp_path):
    """50 % on the right runs two +25 % passes. Pass 2 squeezes a wider canvas into the same
    model limit and has softer resolution plus its own redraw shift; the Pass-1 / Pass-2 join
    in the middle of the new area must have no hard vertical spike, and the photo stays exact."""
    import cv2

    from localsr.core.image_expand import run_passes

    width, height, extra = 800, 600, 400
    pass1_right = 200
    y, x = np.mgrid[0:height, 0 : width + extra].astype(np.float32)
    rng = np.random.default_rng(7)
    base = (
        115.0
        + 55.0 * np.tanh(np.sin((y - 0.25 * x) / 11.0) * 4.0)
        + 25.0 * np.cos(x / 47.0 + y / 53.0)
    )
    full = np.clip(
        np.stack([base + 15.0, base, base - 18.0], axis=-1)
        + rng.normal(0.0, 2.2, (height, width + extra, 3)),
        0.0,
        255.0,
    ).astype(np.uint8)
    photo = full[:, :width].copy()

    def run_native(reference_path, result_path, dimensions, index, count):
        reference = np.asarray(Image.open(reference_path).convert("RGB"))
        canvas_w = width + (pass1_right if index == 0 else extra)
        truth = np.asarray(
            Image.fromarray(full[:, :canvas_w]).resize(dimensions, Image.Resampling.LANCZOS),
            dtype=np.float32,
        )
        green = green_border(reference)
        combined = np.where(green[..., None], truth, reference.astype(np.float32))
        soft = cv2.GaussianBlur(combined, (0, 0), 1.2 if index == 1 else 0.4)
        shift = np.array([2.5, -1.5, 3.0] if index == 1 else [4.0, 2.0, -2.0], np.float32)
        Image.fromarray(np.clip(soft + shift, 0.0, 255.0).astype(np.uint8)).save(result_path)

    result = np.asarray(
        run_passes(
            Image.fromarray(photo),
            {"left": 0, "top": 0, "right": extra, "bottom": 0},
            max_dimension=384,
            run_native=run_native,
            work=tmp_path,
            cancel=threading.Event(),
        )
    )
    assert result[:, :width].tobytes() == photo.tobytes()
    photo_ratio, photo_colour = seam_metric(result, Expand(0, 0, extra, 0))
    assert photo_ratio <= 1.35 and photo_colour <= 3.0, (photo_ratio, photo_colour)
    mid_ratio, mid_colour = seam_metric(result, Expand(0, 0, extra - pass1_right, 0))
    assert mid_ratio <= 1.35 and mid_colour <= 3.0, (mid_ratio, mid_colour)


def test_upscaled_fill_matches_fine_luma_detail_deterministically_without_noising_smooth_art():
    """An upscaled fill next to a textured photo carries matching fine luma texture (pure and
    repeatable); a smooth synthetic gradient below the detail floor gets none."""
    import cv2

    from localsr.core.image_expand import LUMA

    width, height = 640, 480
    add = Expand(0, 0, 160, 0)
    canvas_w = width + add.right
    dims = (200, 120)
    y, x = np.mgrid[0:height, 0:canvas_w].astype(np.float32)
    smooth_base = np.stack(
        [
            110.0 + 40.0 * np.sin(x / 95.0),
            120.0 + 35.0 * np.cos(y / 85.0),
            135.0 + 30.0 * np.sin((x + y) / 120.0),
        ],
        axis=-1,
    )

    def high_pass_mad(rgb_patch: np.ndarray) -> float:
        luma = rgb_patch.astype(np.float32) @ LUMA
        hp = luma - cv2.GaussianBlur(luma, (0, 0), 1.2, borderType=cv2.BORDER_REFLECT)
        return 1.4826 * float(np.median(np.abs(hp)))

    # Smooth synthetic scene: no artificial detail injected.
    clean_full = np.clip(smooth_base, 0.0, 255.0).astype(np.uint8)
    clean_photo = clean_full[:, :width].copy()
    clean_ref, clean_box = build_reference(Image.fromarray(clean_photo), add, dims)
    clean_model = Image.fromarray(clean_full).resize(dims, Image.Resampling.LANCZOS)
    clean_out = np.asarray(
        compose(Image.fromarray(clean_photo), add, clean_model, clean_ref, clean_box)
    )
    assert high_pass_mad(clean_out[:, width + 8 :]) < 0.25

    # Textured photo: upscaled 4x fill regains fine luma texture and is byte-identical on repeat.
    rng = np.random.default_rng(11)
    textured_full = np.clip(
        smooth_base + rng.normal(0.0, 3.2, (height, canvas_w, 3)), 0.0, 255.0
    ).astype(np.uint8)
    textured_photo = textured_full[:, :width].copy()
    tex_ref, tex_box = build_reference(Image.fromarray(textured_photo), add, dims)
    tex_model = Image.fromarray(textured_full).resize(dims, Image.Resampling.LANCZOS)
    first = np.asarray(compose(Image.fromarray(textured_photo), add, tex_model, tex_ref, tex_box))
    second = np.asarray(compose(Image.fromarray(textured_photo), add, tex_model, tex_ref, tex_box))
    assert first.tobytes() == second.tobytes()
    assert first[:, :width].tobytes() == textured_photo.tobytes()
    assert high_pass_mad(first[:, width + 8 :]) > 0.75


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


def _tag_file(path, fmt):
    """Tag a file the way the save tags its staged temporary: through an open handle."""
    with open(path, "r+b") as handle:
        return embed_composite_tag(handle, fmt)


@pytest.mark.parametrize("fmt,suffix", [("png", ".png"), ("jpg", ".jpg"), ("tif", ".tif")])
def test_embed_composite_tag_adds_it_to_finished_files_and_keeps_the_picture(tmp_path, fmt, suffix):
    path = tmp_path / f"out{suffix}"
    pixels = scene(64, 48)
    Image.fromarray(pixels).save(path, quality=95) if fmt == "jpg" else Image.fromarray(
        pixels
    ).save(path)
    before = Image.open(path).convert("RGB").tobytes()
    assert _tag_file(path, fmt) is None
    assert XMP_MARK in path.read_bytes()
    with Image.open(path) as image:
        assert image.convert("RGB").tobytes() == before


def test_embed_composite_tag_webp_holds_it_too(tmp_path):
    path = tmp_path / "out.webp"
    Image.fromarray(scene(64, 48)).save(path, lossless=True)
    before = Image.open(path).convert("RGB").tobytes()
    assert _tag_file(path, "webp") is None
    assert XMP_MARK in path.read_bytes()
    assert Image.open(path).convert("RGB").tobytes() == before


@pytest.mark.parametrize("fmt", ["heic", "dng", "fits"])
def test_formats_that_cannot_hold_the_tag_say_so_and_leave_the_file_alone(tmp_path, fmt):
    path = tmp_path / f"out.{fmt}"
    path.write_bytes(b"not touched")
    note = _tag_file(path, fmt)
    assert note and "cannot" in note and fmt.upper() in note.upper()
    assert path.read_bytes() == b"not touched"


def test_a_tag_twice_is_added_once(tmp_path):
    path = tmp_path / "out.png"
    Image.new("RGB", (8, 8)).save(path)
    _tag_file(path, "png")
    _tag_file(path, "png")
    assert path.read_bytes().count(XMP_MARK) == 1


def test_a_huge_webp_takes_the_tag_without_being_decoded(tmp_path):
    """A 182 MP WebP is past Pillow's decompression-bomb limit: the tag reads its header only."""
    import struct

    width, height = 15200, 12000
    bits = (width - 1) | (height - 1) << 14
    body = b"\x2f" + bits.to_bytes(4, "little") + b"\0" * 11
    data = b"RIFF" + struct.pack("<I", 4 + 8 + len(body)) + b"WEBP"
    data += b"VP8L" + struct.pack("<I", len(body)) + body
    path = tmp_path / "huge.webp"
    path.write_bytes(data)
    assert _tag_file(path, "webp") is None
    tagged = path.read_bytes()
    assert XMP_MARK in tagged
    assert tagged[12:16] == b"VP8X"
    assert int.from_bytes(tagged[24:27], "little") + 1 == width
    assert int.from_bytes(tagged[27:30], "little") + 1 == height


def test_a_bigtiff_is_left_alone_after_reading_only_its_header(tmp_path):
    path = tmp_path / "big.tif"
    path.write_bytes(b"II+\x00\x08\x00\x00\x00" + b"\0" * 64)
    note = _tag_file(path, "tif")
    assert note and "without it" in note
    assert path.read_bytes() == b"II+\x00\x08\x00\x00\x00" + b"\0" * 64


def test_a_classic_tiff_near_4_gib_is_saved_without_the_tag(tmp_path):
    """The new directory would not fit 32-bit offsets: nothing is written, the save goes on."""
    import struct

    path = tmp_path / "near4g.tif"
    with open(path, "wb") as handle:
        handle.write(b"II*\x00" + struct.pack("<I", 8) + struct.pack("<H", 1))
        handle.write(struct.pack("<HHII", 256, 4, 1, 8) + struct.pack("<I", 0))
        handle.truncate(0xFFFF_FF00)  # sparse: no disk space is used
    try:
        note = _tag_file(path, "tif")
        assert note and "without it" in note
        assert path.stat().st_size == 0xFFFF_FF00
    finally:
        path.unlink()


def test_a_classic_tiff_takes_the_tag_in_place_and_keeps_the_picture(tmp_path):
    path = tmp_path / "out.tif"
    Image.fromarray(scene(64, 48)).save(path, compression="tiff_deflate")
    before = Image.open(path).convert("RGB").tobytes()
    assert _tag_file(path, "tif") is None
    assert _tag_file(path, "tif") is None
    with Image.open(path) as image:
        assert image.convert("RGB").tobytes() == before
        assert XMP_MARK in image.tag_v2[700]


def test_an_oversize_export_is_published_without_the_tag_and_says_so(tmp_path, monkeypatch):
    """Past the size limit the marker is skipped with a note; the job still succeeds."""
    from localsr.core import image_expand

    monkeypatch.setattr(image_expand, "COMPOSITE_TAG_MAX_BYTES", 64)
    path, notes, _manager = _save_job(tmp_path, "png", composite_tag=True)
    assert len(notes) == 1 and "too large" in notes[0]
    assert path.is_file() and XMP_MARK not in path.read_bytes()
    with Image.open(path) as image:
        assert image.size == (32, 24)


def _save_job(tmp_path, fmt, **extra):
    from localsr.core.image_io import ImageManager
    from localsr.worker.image_job import save_output

    out = tmp_path / "out"
    out.mkdir(parents=True, exist_ok=True)
    data = {
        "output_path": str(out / f"up.{fmt}"),
        "output_format": fmt,
        "jpeg_quality": 90,
        "preserve_metadata": False,
        "output_scale": 1,
        **extra,
    }
    info = type("Info", (), {"scale": 1})()
    manager = ImageManager()
    notes = save_output(
        manager,
        np.ascontiguousarray(scene(32, 24).transpose(2, 0, 1)),
        {},
        info,
        data,
        threading.Event(),
    )
    return Path(data["output_path"]), notes, manager


@pytest.mark.parametrize("fmt", ["png", "jpg", "tif", "webp"])
def test_the_app_export_path_writes_the_tag_before_it_publishes(tmp_path, monkeypatch, fmt):
    """After: Upscale and every export write the marker into the staged file: the published
    result is exactly the file that was published, never rewritten or replaced after."""
    from localsr.core import image_io

    published = {}
    real_publish = image_io.publish_output

    def watched(temporary, destination, *args, **kwargs):
        published["staged"] = Path(temporary).read_bytes()
        digest = real_publish(temporary, destination, *args, **kwargs)
        stat = Path(destination).stat()
        published["identity"] = (stat.st_dev, stat.st_ino, stat.st_mtime_ns, stat.st_size)
        return digest

    monkeypatch.setattr(image_io, "publish_output", watched)
    path, notes, _manager = _save_job(tmp_path, fmt, composite_tag=True)
    assert notes == []
    assert XMP_MARK in published["staged"]
    stat = path.stat()
    assert (stat.st_dev, stat.st_ino, stat.st_mtime_ns, stat.st_size) == published["identity"]
    assert path.read_bytes() == published["staged"]
    # Nothing beside the result: no marker temporary left in the output folder.
    assert sorted(p.name for p in path.parent.iterdir()) == [path.name]


def test_the_app_export_path_never_follows_a_link_planted_at_the_old_marker_name(tmp_path):
    """The old marker step wrote `.<name>.tag` beside the result, following a planted link."""
    out = tmp_path / "out"
    out.mkdir()
    victim = tmp_path / "victim.txt"
    victim.write_bytes(b"keep me")
    (out / ".up.png.tag").symlink_to(victim)
    path, notes, _manager = _save_job(tmp_path, "png", composite_tag=True)
    assert notes == []
    assert victim.read_bytes() == b"keep me"
    assert not path.is_symlink() and XMP_MARK in path.read_bytes()


def test_the_anchored_export_path_tags_the_staged_file_and_reports_its_hash(tmp_path):
    """Plugin outputs write through a verified handle; the hash is of the tagged bytes."""
    import os

    out = tmp_path / "out"
    out.mkdir()
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    if os.name != "posix":
        pytest.skip("directory identities are built from stat here")
    ident = lambda folder: {"dev": folder.stat().st_dev, "ino": folder.stat().st_ino}  # noqa: E731
    path, notes, manager = _save_job(
        tmp_path,
        "jpg",
        composite_tag=True,
        output_temporary_directory=str(scratch),
        expected_output_dir_identity=ident(out),
        expected_scratch_dir_identity=ident(scratch),
    )
    assert notes == []
    data = path.read_bytes()
    assert XMP_MARK in data
    assert manager.last_published_sha256 == hashlib.sha256(data).hexdigest()


def test_the_app_export_path_notes_a_format_that_cannot_hold_the_tag(tmp_path, monkeypatch):
    from localsr.core import image_io

    def fake_encode(image, destination, quality, **kwargs):
        Path(destination).write_bytes(b"heic")

    monkeypatch.setattr(image_io, "_encode_with_macos", fake_encode)
    path, notes, _manager = _save_job(tmp_path, "heic", composite_tag=True)
    assert len(notes) == 1 and "HEIC" in notes[0]
    assert path.read_bytes() == b"heic"
    plain, notes, _manager = _save_job(tmp_path / "plain", "jpg")
    assert notes == [] and XMP_MARK not in plain.read_bytes()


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


# ---------------------------------------------------------------- the new area through the photo model


def tiny_photo_model(directory: Path) -> Path:
    """A real (random) ×4 PULSE network, as the app's LocalSR Photo S is one."""
    import torch
    from safetensors.torch import save_file

    from localsr.image_models.pulse.arch import PULSE

    torch.manual_seed(0)
    path = directory / "tiny_photo_x4.safetensors"
    save_file(PULSE(dim=16, scale=4, n_blocks=2).state_dict(), str(path))
    return path


def test_the_photo_model_enlarges_tile_by_tile_as_in_one_piece(monkeypatch, tmp_path):
    from localsr.core import image_expand

    path = tiny_photo_model(tmp_path)
    picture = Image.fromarray(scene(150, 100))
    whole = np.asarray(image_expand.model_upscaler(str(path), "cpu")(picture, (600, 400)))
    monkeypatch.setattr(image_expand, "SR_TILE", 48)
    tiled = np.asarray(image_expand.model_upscaler(str(path), "cpu")(picture, (600, 400)))
    assert whole.shape == tiled.shape == (400, 600, 3)
    assert np.abs(whole.astype(int) - tiled.astype(int)).max() <= 2
    # Another size than the model's ×4: enlarged by it, then brought to the size asked for.
    assert image_expand.model_upscaler(str(path), "cpu")(picture, (700, 466)).size == (700, 466)


def test_an_unverified_pickle_checkpoint_is_refused_as_the_photo_model(tmp_path):
    from localsr.core import image_expand
    from localsr.core.model_adapter import CheckpointSecurityError

    unknown = tmp_path / "someone_elses.pth"
    unknown.write_bytes(b"not loaded")
    with pytest.raises(CheckpointSecurityError):
        image_expand.model_upscaler(str(unknown), "cpu")


def test_with_the_photo_model_the_new_area_goes_through_it(monkeypatch, tmp_path):
    from localsr.core import image_expand

    # Big enough that the model's picture is enlarged more than SR_MIN_FACTOR.
    photo, _ = prepare(monkeypatch, tmp_path, size=(1200, 900))
    model = tiny_photo_model(tmp_path / "models")
    run_job(monkeypatch, tmp_path, edit_request(tmp_path))
    with Image.open(tmp_path / "output.png") as plain:
        bicubic = np.asarray(plain.convert("RGB"))
    (tmp_path / "output.png").unlink()
    calls = []
    real = image_expand.model_upscaler

    def spy(path, device, **kwargs):
        calls.append((path, device))
        upscale = real(path, "cpu", **kwargs)

        def marked(image, size):
            # The real network's answer, made recognisable: 40 levels lighter.
            calls.append(size)
            enlarged = np.asarray(upscale(image, size)).astype(np.int16) + 40
            return Image.fromarray(np.clip(enlarged, 0, 255).astype(np.uint8))

        return marked

    monkeypatch.setattr(image_expand, "model_upscaler", spy)
    data = edit_request(tmp_path, expand_upscale_model_path=str(model))
    run_job(monkeypatch, tmp_path, data)
    with Image.open(tmp_path / "output.png") as done:
        out = np.asarray(done.convert("RGB"))
    assert calls == [(str(model), "mps"), (1400, 900)]
    assert out[:, 100:1300].tobytes() == photo.tobytes()
    # Far from the photo the new area is what the photo model gave (the seam correction there is
    # the slow part only, the same in both runs).
    assert 30.0 < (out[:, :40].astype(int) - bicubic[:, :40].astype(int)).mean() < 50.0


def test_a_photo_model_that_cannot_load_costs_the_edit_nothing(monkeypatch, tmp_path):
    photo, _ = prepare(monkeypatch, tmp_path)
    run_job(monkeypatch, tmp_path, edit_request(tmp_path))
    plain = (tmp_path / "output.png").read_bytes()
    (tmp_path / "output.png").unlink()
    broken = tmp_path / "models" / "broken.safetensors"
    broken.write_bytes(b"\x08\x00\x00\x00\x00\x00\x00\x00{}      ")
    data = edit_request(tmp_path, expand_upscale_model_path=str(broken))
    _, messages = run_job(monkeypatch, tmp_path, data)
    assert (tmp_path / "output.png").read_bytes() == plain
    warnings = [m.message for m in messages if type(m).__name__ == "LogMessage"]
    assert any("photo model" in message for message in warnings), warnings


def test_the_photo_model_path_comes_only_with_expand():
    base = {
        "job_id": "j",
        "image_path": "/tmp/in.png",
        "output_path": "/tmp/out.png",
        "model_id": "flux2_klein_4b_q4_0",
        "bundle_dir": "/tmp/b",
        "runtime_path": "/tmp/sd-cli",
        "prompt": "a",
        "device": "mps",
        "expand_upscale_model_path": "/tmp/photo.safetensors",
    }
    with pytest.raises(InvalidRequest, match="expand_upscale_model_path"):
        validate_edit_job(base)
    validate_edit_job(
        {
            **base,
            "expand": {"left": 10, "top": 0, "right": 0, "bottom": 0},
            "expand_lora_path": "/tmp/lora.safetensors",
        }
    )
    assert EditJobRequest(**{**base, "expand": None}).expand_upscale_model_path


def fake_rocm_torch(*arches: str):
    """A ROCm torch that reports these GPUs (``gcnArchName``), as the engine's checks read it."""
    from types import SimpleNamespace

    return SimpleNamespace(
        version=SimpleNamespace(hip="7.2"),
        cuda=SimpleNamespace(
            is_available=lambda: bool(arches),
            device_count=lambda: len(arches),
            current_device=lambda: 0,
            get_device_properties=lambda index: SimpleNamespace(gcnArchName=arches[index]),
        ),
    )


def test_photo_s_never_runs_on_a_radeon_vii():
    # The app's ROCm torch has no rocBLAS kernels for gfx906 and aborts the whole process there
    # (ddp, 22 Dec 2026), which the bicubic fallback cannot catch: the CPU enlarges instead.
    from localsr.core.image_expand import photo_model_device

    vii = fake_rocm_torch("gfx906:sramecc+:xnack-")
    assert photo_model_device("cuda", torch_module=vii) == "cpu"
    assert photo_model_device("cuda:0", torch_module=vii) == "cpu"
    both = fake_rocm_torch("gfx1200", "gfx906:sramecc+:xnack-")
    assert photo_model_device("cuda:0", torch_module=both) == "cuda:0"
    assert photo_model_device("cuda:1", torch_module=both) == "cpu"
    assert photo_model_device("cuda", torch_module=fake_rocm_torch("gfx1200")) == "cuda"
    assert photo_model_device("mps", torch_module=vii) == "mps"


def test_on_a_radeon_vii_photo_s_is_loaded_on_the_cpu(monkeypatch, tmp_path):
    import torch

    from localsr.core import image_expand, rocm_env
    from localsr.core.model_adapter import ModelAdapter

    monkeypatch.setattr(rocm_env, "target_device_is_gfx906", lambda device, **_: True)
    loads, notes = [], []
    real = ModelAdapter.load

    def load(self, path, device, dtype):
        loads.append((torch.device(device).type, dtype))
        return real(self, path, torch.device("cpu"), dtype)

    monkeypatch.setattr(ModelAdapter, "load", load)
    path = tiny_photo_model(tmp_path)
    upscale = image_expand.model_upscaler(str(path), "cuda:0", log=notes.append)
    assert loads == [("cpu", torch.float32)]
    assert upscale(Image.fromarray(scene(60, 40)), (240, 160)).size == (240, 160)
    assert any("CPU" in note for note in notes), notes


def test_expand_job_checks_the_room_for_its_expanded_canvas(monkeypatch, tmp_path):
    """The room check counted only the max_dimension pictures an ordinary edit writes; Expand
    publishes the whole canvas (here 3000 x 1500 px), so a disk too small for it is refused
    before the model runs."""
    from localsr.core import disk_space
    from localsr.core.disk_space import edit_bytes, encoded_bound

    prepare(monkeypatch, tmp_path, size=(2000, 1500))
    data = edit_request(tmp_path, expand={"left": 500, "top": 0, "right": 500, "bottom": 0})
    claims = []

    def require_room(wanted):
        claims.extend(nbytes for _folder, nbytes in wanted)
        if max(claims) > edit_bytes(512):
            raise disk_space.DiskFullError("Not enough free disk space for the expanded photo.")

    monkeypatch.setattr(image_edit, "require_room", require_room)
    monkeypatch.setattr(
        image_edit.subprocess, "Popen", lambda *a, **k: pytest.fail("the editor must not start")
    )
    with pytest.raises(disk_space.DiskFullError, match="expanded photo"):
        image_edit.run_edit_job(data, threading.Event(), lambda _: None, sampler=lambda _: MEMORY)
    assert encoded_bound("png", 3000, 1500) in claims
    assert not (tmp_path / "output.png").exists()


@pytest.mark.parametrize("fmt", ["png", "tif"])
def test_the_tag_fits_a_result_name_at_the_file_name_limit(tmp_path, fmt):
    """The host fits result names to 255 bytes. The marker once staged the published file as
    `.<name>.tag`, 5 bytes longer, and failed the job after publishing it; it now goes into
    the save's own short temporary name, so the name's length does not matter."""
    out = tmp_path / "out"
    out.mkdir()
    name = "x" * (255 - len(f".{fmt}")) + f".{fmt}"
    path, notes, _manager = _save_job(
        tmp_path, fmt, composite_tag=True, output_path=str(out / name)
    )
    assert notes == []
    assert path.name == name and XMP_MARK in path.read_bytes()
    assert sorted(entry.name for entry in out.iterdir()) == [name]
