"""Faces: alignment, paste-back and tracking math, with no detector and no model weights.

The five points are made from the template through a known similarity transform, so the crop,
the way back and the smoothing can be checked against exact answers.
"""

from __future__ import annotations

import math

import numpy as np
import pytest

from localsr.core.faces import align, paste
from localsr.core.faces.landmarks import DetectedFace
from localsr.core.faces.restore import FaceSettings, restore_faces
from localsr.core.faces.track import OneEuro, five_from, transform_of


def _five(centre, scale, angle_deg) -> np.ndarray:
    """The template carried to ``centre`` (the template's mean) at ``scale`` and ``angle``."""
    return five_from(np.array([centre[0], centre[1], math.log(scale), math.radians(angle_deg)]))


def _photo(height=900, width=1200, seed=3) -> np.ndarray:
    """A smooth, textured photo in 0..1."""
    rng = np.random.default_rng(seed)
    yy, xx = np.mgrid[0:height, 0:width].astype(np.float32)
    base = 0.5 + 0.25 * np.sin(xx / 37.0) * np.cos(yy / 53.0)
    pic = np.stack([base, base * 0.9 + 0.05, base * 0.8 + 0.1], axis=2)
    return np.clip(pic + rng.normal(0, 0.03, pic.shape), 0, 1).astype(np.float32)


def _face(five: np.ndarray) -> DetectedFace:
    x, y = five.min(axis=0)
    w, h = five.max(axis=0) - five.min(axis=0)
    return DetectedFace(box=(float(x), float(y), float(w), float(h)), score=0.9, five=five)


def test_the_template_is_the_one_the_model_was_trained_on():
    assert align.SIZE == 512
    np.testing.assert_allclose(
        align.TEMPLATE,
        [[192.98, 239.95], [318.90, 240.19], [256.63, 314.02], [201.26, 371.41], [313.09, 371.15]],
        atol=0.01,
    )
    assert align.BORDER == pytest.approx((135 / 255, 133 / 255, 132 / 255))


@pytest.mark.parametrize("scale", [0.15, 0.4, 0.8, 1.0, 1.4, 2.5])
@pytest.mark.parametrize("angle", [0.0, 12.0, -30.0])
def test_the_alignment_puts_the_five_points_on_the_template(scale, angle):
    five = _five((600.0, 420.0), scale, angle)
    crop = align.align_face(_photo(), five)
    assert crop is not None and crop.crop.shape == (512, 512, 3)
    mapped = five @ crop.matrix[:, :2].T + crop.matrix[:, 2]
    np.testing.assert_allclose(mapped, align.TEMPLATE, atol=0.05)
    assert crop.photo_per_crop == pytest.approx(scale, rel=1e-3)


@pytest.mark.parametrize("scale", [0.15, 0.4, 1.0, 2.5])
@pytest.mark.parametrize("angle", [0.0, 25.0])
@pytest.mark.parametrize("centre", [(600.0, 420.0), (40.0, 30.0), (1180.0, 880.0)])
def test_a_model_that_returns_its_input_returns_the_photo_bit_for_bit(scale, angle, centre):
    """Align -> identity -> paste back, anywhere in the photo, including a face cut by its edge."""
    photo = _photo()
    face = _face(_five(centre, scale, angle))
    out, report = restore_faces(
        photo, [face], lambda crops: crops, FaceSettings(min_eye_distance=1)
    )
    assert report.restored == 1
    assert np.array_equal(out, photo)


def test_only_the_models_change_is_pasted_and_only_inside_the_face():
    photo = _photo()
    face = _face(_five((600.0, 420.0), 1.0, 0.0))
    brighten = 0.08

    def model(crops):
        return crops + brighten

    out, _ = restore_faces(
        photo,
        [face],
        model,
        FaceSettings(paste=paste.PasteOptions(tone=0.0)),
    )
    change = (out - photo)[..., 0]
    # Inside the oval the change is the model's, far outside it is nothing.
    assert change[420, 600] == pytest.approx(brighten, abs=0.003)
    assert np.abs(change[:60]).max() == 0.0
    assert np.abs(change[:, :200]).max() == 0.0
    inside = int((change > 0.5 * brighten).sum())
    assert 0.5 * math.pi * 170 * 215 < inside < 1.3 * math.pi * 170 * 215


def test_the_strength_scales_the_change_linearly():
    photo = _photo()
    face = _face(_five((600.0, 420.0), 1.0, 0.0))

    def model(crops):
        return crops + 0.1

    options = paste.PasteOptions(tone=0.0)
    full, _ = restore_faces(photo, [face], model, FaceSettings(strength=1.0, paste=options))
    half, _ = restore_faces(photo, [face], model, FaceSettings(strength=0.5, paste=options))
    none, _ = restore_faces(photo, [face], model, FaceSettings(strength=0.0, paste=options))
    np.testing.assert_allclose(half - photo, 0.5 * (full - photo), atol=1e-6)
    assert np.array_equal(none, photo)


def test_the_tone_of_the_photo_is_kept_when_the_model_shifts_brightness():
    """A uniform brightness shift is low-frequency change: with tone matching it is taken back,
    while a fine texture the model adds stays."""
    photo = _photo()
    face = _face(_five((600.0, 420.0), 1.0, 0.0))
    texture = 0.04 * np.sign(np.sin(np.arange(512) * 1.7))[None, :, None]

    def model(crops):
        return crops + 0.1 + texture

    kept, _ = restore_faces(photo, [face], model, FaceSettings(paste=paste.PasteOptions(tone=1.0)))
    loose, _ = restore_faces(photo, [face], model, FaceSettings(paste=paste.PasteOptions(tone=0.0)))
    box = (slice(380, 460), slice(560, 640))
    assert abs(float((kept - photo)[box].mean())) < 0.25 * abs(float((loose - photo)[box].mean()))
    assert float(np.abs((kept - photo)[box]).std()) > 0.01


def test_several_faces_each_get_their_own_change_and_overlaps_are_not_added_twice():
    photo = _photo(900, 1600)
    left = _face(_five((400.0, 420.0), 1.0, 0.0))
    right = _face(_five((1100.0, 420.0), 0.7, 8.0))

    def model(crops):
        return crops + 0.1

    options = paste.PasteOptions(tone=0.0)
    both, report = restore_faces(photo, [left, right], model, FaceSettings(paste=options))
    assert report.restored == 2
    only_left, _ = restore_faces(photo, [left], model, FaceSettings(paste=options))
    only_right, _ = restore_faces(photo, [right], model, FaceSettings(paste=options))
    np.testing.assert_allclose(both - photo, (only_left - photo) + (only_right - photo), atol=1e-6)
    # Two faces that overlap: no pixel gets more than the model's change.
    near = _face(_five((470.0, 430.0), 1.0, 0.0))
    crowded, _ = restore_faces(photo, [left, near], model, FaceSettings(paste=options))
    assert float((crowded - photo).max()) <= 0.1 + 1e-5


def test_faces_below_the_size_limit_or_beyond_the_count_are_left_alone_and_counted():
    photo = _photo()
    big = _face(_five((300.0, 300.0), 1.0, 0.0))
    small = _face(_five((800.0, 300.0), 0.1, 0.0))
    seen = []

    def model(crops):
        seen.append(len(crops))
        return crops + 0.1

    out, report = restore_faces(photo, [small, big], model, FaceSettings(min_eye_distance=20.0))
    assert (report.found, report.restored, report.too_small) == (2, 1, 1)
    assert seen == [1]
    assert np.array_equal(out[:, 700:], photo[:, 700:])
    _, limited = restore_faces(
        photo, [big, _face(_five((900.0, 600.0), 0.5, 0.0))], model, FaceSettings(max_faces=1)
    )
    assert (limited.restored, limited.beyond_limit) == (1, 1)
    assert "1 of 2" in limited.note()


def test_the_faces_go_through_the_model_in_blocks():
    photo = _photo(900, 2400)
    faces = [_face(_five((250.0 + 300 * i, 420.0), 0.6, 0.0)) for i in range(7)]
    sizes = []

    def model(crops):
        sizes.append(len(crops))
        return crops

    restore_faces(photo, faces, model, FaceSettings(batch=3))
    assert sizes == [3, 3, 1]


def test_a_wrongly_shaped_model_answer_is_refused():
    photo = _photo()
    face = _face(_five((600.0, 420.0), 1.0, 0.0))
    with pytest.raises(ValueError, match="returned"):
        restore_faces(photo, [face], lambda crops: crops[:, :256], FaceSettings())


def test_the_transform_of_five_points_round_trips():
    five = _five((333.0, 222.0), 1.7, -21.0)
    np.testing.assert_allclose(five_from(transform_of(five)), five, atol=1e-3)


def test_the_one_euro_filter_steadies_a_still_signal_and_follows_a_moving_one():
    rng = np.random.default_rng(1)
    still = OneEuro(min_cutoff=0.8, beta=1.0)
    noisy = 1.0 + rng.normal(0, 0.05, 200)
    smooth = np.array([float(still(np.array([v]), 0.04)[0]) for v in noisy])
    assert smooth[50:].std() < 0.4 * noisy[50:].std()
    moving = OneEuro(min_cutoff=0.8, beta=1.0)
    ramp = np.linspace(0, 10, 200)
    followed = np.array([float(moving(np.array([v]), 0.04)[0]) for v in ramp])
    assert abs(followed[-1] - ramp[-1]) < 0.35


def test_a_grey_photograph_stays_grey_when_the_model_adds_a_colour_cast():
    rng = np.random.default_rng(3)
    yy, xx = np.mgrid[0:900, 0:1200].astype(np.float32)
    grey = np.clip(
        0.5 + 0.2 * np.sin(xx / 37.0) * np.cos(yy / 53.0) + rng.normal(0, 0.02, xx.shape), 0, 1
    )
    photo = np.repeat(grey[..., None], 3, axis=2).astype(np.float32)
    face = _face(_five((600.0, 420.0), 1.0, 0.0))
    cast = np.array([0.05, 0.0, -0.05], np.float32)
    texture = 0.04 * np.sign(np.sin(np.arange(512) * 1.7))[None, :, None]
    out, _ = restore_faces(photo, [face], lambda crops: crops + cast + texture, FaceSettings())
    chroma = np.abs(out[..., 0] - out[..., 1]) + np.abs(out[..., 1] - out[..., 2])
    assert chroma.max() < 1e-6
    assert np.abs(out - photo).max() > 0.01
    # A colour photograph gets the cast.
    colour = _photo()
    coloured, _ = restore_faces(
        colour, [face], lambda crops: crops + cast, FaceSettings(paste=paste.PasteOptions(tone=0.0))
    )
    assert float((coloured - colour)[420, 600, 0] - (coloured - colour)[420, 600, 2]) > 0.05


def test_the_alignment_fit_is_the_one_opencvs_lmeds_estimator_gives():
    """The fit is written in numpy (the OpenCV of macOS 12 builds has no calib3d). Against
    OpenCV's own on noisy five-point sets it agrees to 0.05 px of the 512 px crop nearly always;
    the rare other answers come from sets with an outlier point, where the choice is ambiguous."""
    cv2 = pytest.importorskip("cv2")
    if not hasattr(cv2, "estimateAffinePartial2D"):
        pytest.skip("this OpenCV has no calib3d")
    rng = np.random.default_rng(1)
    differing = 0
    cases = 600
    for _ in range(cases):
        theta, scale = rng.uniform(-0.6, 0.6), rng.uniform(0.2, 3.0)
        rotation = scale * np.array(
            [[math.cos(theta), -math.sin(theta)], [math.sin(theta), math.cos(theta)]]
        )
        points = (align.TEMPLATE - align.TEMPLATE.mean(axis=0)) @ rotation.T + rng.uniform(
            -300, 900, 2
        )
        points = points + rng.normal(0, 0.02 * np.linalg.norm(points[1] - points[0]), points.shape)
        theirs, _ = cv2.estimateAffinePartial2D(
            points.astype(np.float32), align.TEMPLATE, method=cv2.LMEDS
        )
        ours = align.estimate_matrix(points.astype(np.float32))
        theirs_at = points @ theirs[:, :2].T + theirs[:, 2]
        ours_at = points @ ours[:, :2].T + ours[:, 2]
        if np.abs(theirs_at - ours_at).max() > 0.05:
            differing += 1
    assert differing <= 0.04 * cases


def test_a_face_larger_than_the_crop_keeps_the_detail_the_crop_cannot_hold():
    """At 2.5 times the template a 1 px pattern is far finer than the 512 px crop can show. A
    model that smooths its crop must not smooth that detail away: only its change is pasted."""
    import cv2

    photo = _photo(1600, 2000)
    checker = ((np.indices((1600, 2000)).sum(axis=0) % 2) * 0.1).astype(np.float32)[..., None]
    photo = np.clip(photo + checker - 0.05, 0, 1)
    face = _face(_five((1000.0, 800.0), 2.5, 0.0))

    def smooth(crops):
        return np.stack([cv2.GaussianBlur(c, (0, 0), 1.5) for c in crops])

    out, _ = restore_faces(photo, [face], smooth, FaceSettings(paste=paste.PasteOptions(tone=0.0)))

    def fine_energy(image):
        high = image - cv2.GaussianBlur(image, (0, 0), 1.0)
        return float(np.abs(high[760:840, 960:1040]).mean())

    assert fine_energy(out) > 0.9 * fine_energy(photo)


# ----- the squares the viewer shows ----------------------------------------------------------


def test_each_face_is_a_square_painted_once_it_is_pasted_back():
    photo = _photo()
    faces = [
        _face(_five((300.0, 300.0), 1.0, 0.0)),
        _face(_five((900.0, 500.0), 0.8, 15.0)),
        _face(_five((1190.0, 890.0), 1.0, 0.0)),  # cut by the photo's corner
    ]

    def model(crops):
        return crops + 0.05

    settings = FaceSettings(min_eye_distance=1, batch=2)
    plain, _ = restore_faces(photo, faces, model, settings)
    seen = []

    def region(phase, box, pixels, done, total):
        seen.append((phase, box, None if pixels is None else pixels().copy(), done, total))

    shown, report = restore_faces(photo, faces, model, settings, on_region=region)
    np.testing.assert_array_equal(shown, plain)
    assert report.restored == 3
    # A block of two faces starts with its first face; every face is painted when pasted.
    assert [(phase, done, total) for phase, _box, _pixels, done, total in seen] == [
        ("started", 0, 3),
        ("completed", 1, 3),
        ("completed", 2, 3),
        ("started", 2, 3),
        ("completed", 3, 3),
    ]
    height, width = photo.shape[:2]
    for phase, (left, top, right, bottom), pixels, _done, _total in seen:
        assert 0 <= left < right <= width and 0 <= top < bottom <= height
        if phase == "completed":
            assert pixels.shape == (bottom - top, right - left, 3)
    # The face at the corner has a box cut by the photo's edge; the pixels given for it are the
    # picture as it ends up there (a later face's footprint may touch it, but gives way).
    (corner,) = [item for item in seen if item[0] == "completed" and item[1][2:] == (width, height)]
    _phase, (left, top, right, bottom), pixels, _done, _total = corner
    np.testing.assert_allclose(pixels, shown[top:bottom, left:right], atol=1e-5)


# ----- <48 px source-eye-distance routing and original-pixel crop seam -----------------------


def test_source_landmarks_follow_pixel_centres_and_measure_source_eye_distance():
    five_src = _five((120.0, 95.0), 30.0 / align.TEMPLATE_EYE_DISTANCE, 14.0)
    # 4x upscale: pixel centre q in source sits at (q + 0.5) * 4 - 0.5 in the upscaled photo.
    five_up = (five_src + 0.5) * 4.0 - 0.5
    recovered = align.source_landmarks(five_up, (800, 1200), (200, 300))
    np.testing.assert_allclose(recovered, five_src, atol=1e-4)
    assert align.source_eye_distance(five_up, (800, 1200), (200, 300)) == pytest.approx(
        30.0, rel=1e-5
    )


def test_centred_shrink_aligns_upscaled_and_source_crops_across_shrink_above():
    """At 47.5 px source eye distance upscaled 4x (190 px > 1.5 * 125.92 = 188.88 px), the
    upscaled crop crosses SHRINK_ABOVE while the source crop does not; centred_shrink keeps the
    two aligned to within a twentieth of a crop pixel."""
    import cv2

    rng = np.random.default_rng(7)
    raw = cv2.GaussianBlur(rng.standard_normal((260, 260, 3)).astype(np.float32), (0, 0), 4.0)
    source = np.clip(0.5 + 0.15 * raw / raw.std(), 0.0, 1.0).astype(np.float32)
    upscaled = cv2.resize(source, (1040, 1040), interpolation=cv2.INTER_CUBIC).clip(0.0, 1.0)
    five_src = _five((130.0, 130.0), 47.5 / align.TEMPLATE_EYE_DISTANCE, -8.0)
    five_up = (five_src + 0.5) * 4.0 - 0.5

    crop_a = align.align_face(source, five_src, centred_shrink=True)
    crop_b = align.align_face(upscaled, five_up, centred_shrink=True)
    assert crop_a is not None and crop_b is not None
    # Least-squares sub-pixel shift estimate on the inner crop gradients.
    luma = np.array([0.299, 0.587, 0.114], dtype=np.float64)
    a = cv2.GaussianBlur(crop_a.crop.astype(np.float64) @ luma, (0, 0), 3.0)
    b = cv2.GaussianBlur(crop_b.crop.astype(np.float64) @ luma, (0, 0), 3.0)
    gy, gx = np.gradient(0.5 * (a + b))
    inner = (slice(80, -80), slice(80, -80))
    design = np.stack([gx[inner].ravel(), gy[inner].ravel(), np.ones(gx[inner].size)], axis=1)
    dx, dy = -np.linalg.lstsq(design, (a[inner] - b[inner]).ravel(), rcond=None)[0][:2]
    assert max(abs(float(dx)), abs(float(dy))) < 0.05


def test_size_routing_feeds_source_pixels_below_48px_and_upscaled_pixels_from_48px_up():
    """On a 4x upscaled photo with a 30 px background face and a 64 px foreground face:
    - dormant (small_restore=None) sends both to ``restore`` on the upscaled photo, bit-identical;
    - active routing sends the 30 px face's original-pixel crop A to ``small_restore`` (pasted
      against B onto the upscaled photo) and the 64 px face's upscaled crop B to ``restore``."""
    import cv2

    from localsr.core.faces.restore import SMALL_EYE_DISTANCE

    assert SMALL_EYE_DISTANCE == 48.0
    source = _photo(225, 400, seed=11)
    # Stamp distinct high-frequency markers into source vs upscaled so we can tell A from B.
    upscaled = cv2.resize(source, (1600, 900), interpolation=cv2.INTER_CUBIC).clip(0.0, 1.0)
    # Put an upscaler-only stripe across the small face's eyes in `upscaled` (not in `source`).
    five_small_src = _five((110.0, 110.0), 30.0 / align.TEMPLATE_EYE_DISTANCE, 0.0)
    five_large_src = _five((290.0, 110.0), 64.0 / align.TEMPLATE_EYE_DISTANCE, 0.0)
    five_small_up = (five_small_src + 0.5) * 4.0 - 0.5
    five_large_up = (five_large_src + 0.5) * 4.0 - 0.5
    upscaled_corrupted = upscaled.copy()
    ex, ey = int(round(float(five_small_up[0, 0]))), int(round(float(five_small_up[0, 1])))
    upscaled_corrupted[ey - 6 : ey + 6, ex - 16 : ex + 16] = 0.05

    faces = [_face(five_small_up), _face(five_large_up)]
    large_seen: list[np.ndarray] = []
    small_seen: list[np.ndarray] = []
    texture = (0.06 * np.sign(np.sin(np.arange(512) * 1.5))[None, :, None]).astype(np.float32)

    def large_model(crops: np.ndarray) -> np.ndarray:
        large_seen.append(crops.copy())
        return crops + texture

    def small_model(crops: np.ndarray) -> np.ndarray:
        small_seen.append(crops.copy())
        return crops

    # Dormant: passing source_photo without small_restore is bit-for-bit identical to today.
    baseline, base_rep = restore_faces(upscaled_corrupted, faces, large_model, FaceSettings())
    large_seen.clear()
    dormant, dorm_rep = restore_faces(
        upscaled_corrupted, faces, large_model, FaceSettings(), source_photo=source
    )
    assert np.array_equal(dormant, baseline)
    assert dorm_rep.small_restored == 0 and base_rep.restored == 2

    # Active: 64 px face goes to large_model on B; 30 px face goes to small_model on A.
    large_seen.clear()
    routed, report = restore_faces(
        upscaled_corrupted,
        faces,
        large_model,
        FaceSettings(min_source_eye_distance=16.0),
        source_photo=source,
        small_restore=small_model,
    )
    assert (report.restored, report.small_restored) == (2, 1)
    assert len(large_seen) == 1 and large_seen[0].shape == (1, 512, 512, 3)
    assert len(small_seen) == 1 and small_seen[0].shape == (1, 512, 512, 3)
    expected_a = align.align_face(source, five_small_src, centred_shrink=True)
    assert expected_a is not None
    np.testing.assert_allclose(small_seen[0][0], expected_a.crop, atol=1e-6)
    # Because small_model returned clean A (without the dark upscaler stripe in B), pasting
    # A - B removes the upscaler's dark eye stripe toward the clean source!
    err_before = float(
        np.abs(
            upscaled_corrupted[ey - 6 : ey + 6, ex - 16 : ex + 16]
            - upscaled[ey - 6 : ey + 6, ex - 16 : ex + 16]
        ).mean()
    )
    err_after = float(
        np.abs(
            routed[ey - 6 : ey + 6, ex - 16 : ex + 16]
            - upscaled[ey - 6 : ey + 6, ex - 16 : ex + 16]
        ).mean()
    )
    assert err_after < 0.35 * err_before
    # Meanwhile the >=48 px foreground face matches the standard upscaled-pixel S1 route bit for bit.
    np.testing.assert_array_equal(routed[:, 800:], baseline[:, 800:])


def test_min_source_eye_distance_skips_tiny_source_specks_enlarged_by_upscaler():
    """An 8 px source face becomes 32 px after 4x upscaling (>= 20 px output floor), so
    min_source_eye_distance=16.0 leaves it to the upscaler alone instead of hallucinating."""
    source = _photo(200, 300, seed=5)
    upscaled = _photo(800, 1200, seed=6)
    tiny_src = _five((150.0, 100.0), 8.0 / align.TEMPLATE_EYE_DISTANCE, 0.0)
    tiny_up = (tiny_src + 0.5) * 4.0 - 0.5
    face = _face(tiny_up)
    assert face.eye_distance == pytest.approx(32.0, abs=0.1)

    called = 0

    def fail_if_called(crops: np.ndarray) -> np.ndarray:
        nonlocal called
        called += 1
        return crops + 0.2

    out, report = restore_faces(
        upscaled,
        [face],
        fail_if_called,
        FaceSettings(min_source_eye_distance=16.0),
        source_photo=source,
        small_restore=fail_if_called,
    )
    assert called == 0
    assert (report.found, report.restored, report.too_small) == (1, 0, 1)
    assert np.array_equal(out, upscaled)
