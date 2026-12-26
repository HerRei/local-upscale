"""The photo check (docs/design/autopilot.md, section 5): decoding and file tags, where the
crops go, the rules' readings, combining and calibrating them, the network's inference path,
what is refused, cancelling, threads, and that a check is deterministic, opens no socket and
writes no file. Every picture is made here; the network is a tiny ONNX model written here."""

from __future__ import annotations

import builtins
import hashlib
import io
import json
import os
import socket
import struct
import threading
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from PIL import Image, ImageOps

from localsr.core import diagnosis
from localsr.core import diagnosis_measures as measures

PAYLOAD_KEYS = {
    "media_path",
    "file_identity",
    "schema",
    "preprocessing",
    "model_id",
    "calibration",
    "defects",
    "regions",
    "elapsed_seconds",
}


def scene(width: int = 900, height: int = 675, seed: int = 1) -> np.ndarray:
    """A clean 8-bit picture with smooth areas, ramps and some edges."""
    rng = np.random.default_rng(seed)
    y, x = np.mgrid[0:height, 0:width].astype(np.float64)
    base = 110 + 50 * np.sin(x / 97.0) * np.cos(y / 71.0) + 0.05 * x
    picture = np.stack([base, base * 0.9 + 12, base * 0.7 + 30], axis=-1)
    for _ in range(12):
        cx, cy, r = rng.integers(0, width), rng.integers(0, height), rng.integers(20, 90)
        picture[(x - cx) ** 2 + (y - cy) ** 2 < r * r] += rng.integers(-40, 40)
    return np.clip(np.rint(picture), 0, 255).astype(np.uint8)


def noisy(picture: np.ndarray, sigma: float, seed: int = 7) -> np.ndarray:
    rng = np.random.default_rng(seed)
    return np.clip(np.rint(picture + rng.normal(0, sigma, picture.shape)), 0, 255).astype(np.uint8)


def save(path: Path, picture: np.ndarray, **options) -> Path:
    Image.fromarray(picture).save(path, **options)
    return path


@pytest.fixture
def clean_png(tmp_path):
    return save(tmp_path / "clean.png", scene())


# Crops ------------------------------------------------------------------------------------


def test_crops_sit_at_the_cell_centres_of_a_varied_photo():
    luma = np.random.default_rng(0).uniform(40, 200, (90, 120)).astype(np.float32)
    places = measures.place_crops(luma, np.zeros_like(luma), 960, 720)
    assert len(places) == 9
    for cell, place in enumerate(places):
        row, column = divmod(cell, 3)
        assert place.size == 224
        centre = (place.x + 112, place.y + 112)
        cell_centre = ((2 * column + 1) * 960 / 6, (2 * row + 1) * 720 / 6)
        assert abs(centre[0] - cell_centre[0]) <= 56 and abs(centre[1] - cell_centre[1]) <= 56


@pytest.mark.parametrize("kind", ["clipped", "flat"])
def test_a_crop_moves_off_a_clipped_or_flat_centre_within_its_cell(kind):
    rng = np.random.default_rng(0)
    luma = rng.uniform(40, 200, (150, 200)).astype(np.float32)  # a 1600 x 1200 photo
    clipped = np.zeros_like(luma)
    # The middle of the centre cell (x 533..1066, y 400..800), 400 px wide, is white or flat.
    area = (slice(75 - 25, 75 + 25), slice(100 - 25, 100 + 25))
    if kind == "clipped":
        luma[area], clipped[area] = 255, 1.0
    else:
        luma[area] = 128
    places = measures.place_crops(luma, clipped, 1600, 1200)
    centre = places[4]
    assert 533 <= centre.x and centre.x + 224 <= 1067 and 400 <= centre.y and centre.y + 224 <= 800
    # The centred crop (688..912, 488..712) lies inside the area (600..1000, 400..800).
    inside = (
        600 <= centre.x and centre.x + 224 <= 1000 and 400 <= centre.y and centre.y + 224 <= 800
    )
    assert not inside
    if kind == "clipped":
        # At most a quarter of it clipped: it no longer covers the area's middle.
        assert not (centre.x <= 800 <= centre.x + 224 and centre.y <= 600 <= centre.y + 224)


def test_fewer_crops_take_the_centre_first_and_a_small_photo_gives_each_place_once():
    luma = np.random.default_rng(0).uniform(40, 200, (90, 120)).astype(np.float32)
    one = measures.place_crops(luma, np.zeros_like(luma), 960, 720, count=1)
    assert len(one) == 1 and one[0] == measures.place_crops(luma, np.zeros_like(luma), 960, 720)[4]
    small = np.full((13, 13), 100.0, dtype=np.float32)
    places = measures.place_crops(small, np.zeros_like(small), 100, 100)
    assert places == [measures.Crop(0, 0, 100)]


@pytest.mark.parametrize("orientation", range(1, 9))
def test_stored_box_shows_the_same_pixels_as_the_oriented_photo(orientation):
    stored = Image.fromarray(
        np.random.default_rng(orientation).integers(0, 255, (50, 70, 3), dtype=np.uint8)
    )
    method = diagnosis._orientation_method(orientation)
    shown = stored.transpose(method) if method is not None else stored
    box = (7, 11, 7 + 23, 11 + 23)
    expected = np.asarray(shown.crop(box))
    cut = stored.crop(measures.stored_box(box, 70, 50, orientation))
    cut = cut.transpose(method) if method is not None else cut
    assert np.array_equal(np.asarray(cut), expected)


# Rules: the grid ----------------------------------------------------------------------------


def blocks(size: int = 224, phase: tuple[int, int] = (0, 0), seed: int = 3) -> np.ndarray:
    """A picture of flat 8 x 8 blocks whose first boundary is at column/row ``phase``."""
    rng = np.random.default_rng(seed)
    values = rng.uniform(60, 190, (size // 8 + 2, size // 8 + 2))
    big = np.kron(values, np.ones((8, 8)))
    dx, dy = (8 - phase[0]) % 8, (8 - phase[1]) % 8
    return big[dy : dy + size, dx : dx + size].astype(np.float32)


def test_the_grid_phase_is_found_wherever_the_crop_starts():
    luma = blocks(phase=(3, 5))
    profile = measures.grid_profile(luma, 0, 0)
    assert measures.grid_phase([profile]) == (3, 5)
    # The same pixels cut out at another place of the photo: the phase follows the place.
    shifted = measures.grid_profile(luma, 2, 1)
    assert measures.grid_phase([shifted]) == (5, 6)
    assert measures.grid_step(profile, (3, 5)) > 10


def test_a_smooth_picture_has_no_grid_step():
    y, x = np.mgrid[0:224, 0:224].astype(np.float32)
    luma = 100 + 0.3 * x + 0.2 * y + 10 * np.sin(x / 13)
    profile = measures.grid_profile(luma, 0, 0)
    assert abs(measures.grid_step(profile, measures.grid_phase([profile]))) < 0.05


# Rules: noise -------------------------------------------------------------------------------


@pytest.mark.parametrize("sigma", [2.0, 5.0, 12.0])
def test_noise_is_read_on_flat_grey_and_on_a_ramp(sigma):
    rng = np.random.default_rng(int(sigma))
    y, x = np.mgrid[0:224, 0:224].astype(np.float64)
    for base in (np.full((224, 224), 120.0), 60 + 0.5 * x + 0.3 * y):
        picture = np.repeat(base[..., None], 3, axis=2) + rng.normal(0, sigma, (224, 224, 3))
        reading = measures.noise_sigma(np.clip(np.rint(picture), 0, 255).astype(np.uint8))
        assert reading.mean_sigma == pytest.approx(sigma, rel=0.12)
        assert 0.4 <= reading.texture_ratio <= 0.65


def test_texture_keeps_its_ratio_when_halved_and_noise_does_not():
    rng = np.random.default_rng(5)
    field = rng.normal(0, 1, (240, 240))
    # Detail a few pixels wide, as gravel or foliage has.
    kernel = np.outer(np.hanning(9), np.hanning(9))
    smooth = np.real(np.fft.ifft2(np.fft.fft2(field) * np.fft.fft2(kernel, field.shape)))[
        :224, :224
    ]
    texture = 120 + 25 * smooth / smooth.std()
    picture = np.clip(np.rint(np.repeat(texture[..., None], 3, axis=2)), 0, 255).astype(np.uint8)
    assert measures.noise_sigma(picture).texture_ratio > 0.9


def test_clipped_areas_are_not_read_as_clean():
    rng = np.random.default_rng(9)
    picture = np.clip(120 + rng.normal(0, 6, (224, 224, 3)), 0, 255)
    picture[:, :150] = 255  # most of the crop blown out
    reading = measures.noise_sigma(np.rint(picture).astype(np.uint8))
    assert reading.mean_sigma == pytest.approx(6.0, rel=0.15)


# File tags --------------------------------------------------------------------------------


@pytest.mark.parametrize("quality", [5, 20, 50, 75, 90, 95, 100])
def test_table_quality_is_the_quality_the_file_was_saved_at(quality):
    buffer = io.BytesIO()
    Image.fromarray(scene(128, 128)).save(buffer, format="JPEG", quality=quality)
    with Image.open(io.BytesIO(buffer.getvalue())) as image:
        assert diagnosis.table_quality(image.quantization) == quality


def test_table_quality_is_none_without_tables():
    assert diagnosis.table_quality(None) is None
    assert diagnosis.table_quality({}) is None


def exif_with_iso(iso: int, speed: int | None = None) -> Image.Exif:
    exif = Image.Exif()
    sub = exif.get_ifd(0x8769)
    sub[0x8827] = iso
    if speed is not None:
        sub[0x8833] = speed
    return exif


def test_iso_comes_from_the_file(tmp_path):
    path = save(tmp_path / "iso.jpg", scene(), quality=92, exif=exif_with_iso(6400))
    result = diagnosis.check_photo(path)
    assert result["defects"]["noise"]["evidence"]["iso"] == 6400
    assert result["defects"]["jpeg"]["evidence"]["table_quality"] == 92


def test_iso_above_65535_comes_from_iso_speed(tmp_path):
    path = save(tmp_path / "iso.jpg", scene(), quality=92, exif=exif_with_iso(65535, 102400))
    assert diagnosis.check_photo(path)["defects"]["noise"]["evidence"]["iso"] == 102400


def test_no_iso_and_no_tables_in_a_png(clean_png):
    result = diagnosis.check_photo(clean_png)
    assert result["defects"]["noise"]["evidence"]["iso"] is None
    assert result["defects"]["jpeg"]["evidence"]["table_quality"] is None


# The payload ------------------------------------------------------------------------------


def test_the_payload_is_the_diagnosis_message_of_the_design(clean_png):
    result = diagnosis.check_photo(clean_png)
    assert set(result) == PAYLOAD_KEYS
    assert result["schema"] == 1 and result["preprocessing"] == "p1"
    assert result["model_id"] is None
    assert result["calibration"] == diagnosis.load_calibration().version == "c1"
    assert set(result["defects"]) == set(diagnosis.PHOTO_DEFECT_KEYS)
    for defect in result["defects"].values():
        assert set(defect) == {"severity", "level", "sure", "evidence"}
        assert 0.0 <= defect["severity"] <= 1.0 and defect["level"] in diagnosis.LEVELS
        assert isinstance(defect["sure"], bool) and isinstance(defect["evidence"], dict)
    for name, evidence in (
        ("noise", {"iso", "crops_over"}),
        ("jpeg", {"table_quality", "grid_crops"}),
    ):
        defect = result["defects"][name]
        assert set(defect["evidence"]) == evidence
    assert len(result["regions"]) == 9
    for region in result["regions"]:
        assert set(region) == {"x", "y", "size", "noise", "jpeg"} and region["size"] == 224
    stat = os.stat(clean_png)
    assert result["file_identity"] == {
        "size": stat.st_size,
        "modified": stat.st_mtime_ns,
        "inode": stat.st_ino,
        "device": stat.st_dev,
    }
    assert result["media_path"] == str(clean_png)
    json.dumps(result)


def test_clean_noisy_and_blocky_pictures_get_their_levels(tmp_path):
    clean = diagnosis.check_photo(save(tmp_path / "clean.png", scene()))
    strong_noise = diagnosis.check_photo(save(tmp_path / "noise.png", noisy(scene(), 20)))
    blocky = diagnosis.check_photo(save(tmp_path / "blocky.jpg", scene(), quality=8))
    assert clean["defects"]["noise"]["level"] == "none"
    assert clean["defects"]["jpeg"]["level"] == "none"
    assert strong_noise["defects"]["noise"]["level"] == "strong"
    assert strong_noise["defects"]["noise"]["evidence"]["crops_over"] == 9
    assert strong_noise["defects"]["jpeg"]["level"] == "none"
    assert blocky["defects"]["jpeg"]["level"] in ("clear", "strong")
    assert blocky["defects"]["jpeg"]["evidence"]["grid_crops"] >= 7


def test_severity_rises_with_noise_and_with_compression(tmp_path):
    noise = [
        diagnosis.check_photo(save(tmp_path / f"n{s}.png", noisy(scene(), s)))["defects"]["noise"][
            "severity"
        ]
        for s in (0.01, 3, 6, 12, 24)
    ]
    jpeg = [
        diagnosis.check_photo(save(tmp_path / f"q{q}.jpg", scene(), quality=q))["defects"]["jpeg"][
            "severity"
        ]
        for q in (95, 70, 40, 20, 8)
    ]
    assert noise == sorted(noise) and noise[0] < noise[-1]
    assert jpeg == sorted(jpeg) and jpeg[0] < jpeg[-1]


def test_a_forwarded_jpeg_is_found_by_its_pixels_although_its_tables_say_high_quality(tmp_path):
    first = io.BytesIO()
    Image.fromarray(scene()).save(first, format="JPEG", quality=12)
    blocky = np.asarray(Image.open(io.BytesIO(first.getvalue())).convert("RGB"))
    result = diagnosis.check_photo(save(tmp_path / "forwarded.jpg", blocky, quality=95))
    assert result["defects"]["jpeg"]["evidence"]["table_quality"] == 95
    assert result["defects"]["jpeg"]["level"] in ("clear", "strong")


def test_tables_alone_never_make_a_jpeg_finding():
    calibration = diagnosis.load_calibration()
    reading = diagnosis._Reading(noise=[0.0] * 9, jpeg=[0.0] * 9, texture=[0.5] * 9)
    defects, _ = diagnosis._defects(reading, calibration, calibration.curves, 1, None, None)
    assert defects["jpeg"]["level"] == "none"
    raised, _ = diagnosis._defects(
        diagnosis._Reading(noise=[0.0] * 9, jpeg=[1.0] * 9, texture=[0.5] * 9),
        calibration,
        calibration.curves,
        1,
        None,
        None,
    )
    plain, _ = diagnosis._defects(
        diagnosis._Reading(noise=[0.0] * 9, jpeg=[1.0] * 9, texture=[0.5] * 9),
        calibration,
        calibration.curves,
        None,
        None,
        None,
    )
    assert raised["jpeg"]["severity"] > plain["jpeg"]["severity"]


def test_sure_needs_distance_from_a_boundary():
    calibration = diagnosis.load_calibration()
    knots = calibration.curves["noise"]
    boundary_raw = knots[2][0]  # the raw reading at the clear boundary
    reading = diagnosis._Reading(noise=[boundary_raw] * 9, jpeg=[0.0] * 9, texture=[0.5] * 9)
    defects, _ = diagnosis._defects(reading, calibration, calibration.curves, None, None, None)
    assert defects["noise"]["severity"] == pytest.approx(calibration.boundaries["clear"], abs=1e-6)
    assert defects["noise"]["sure"] is False


def test_noise_that_reads_like_texture_is_not_sure():
    calibration = diagnosis.load_calibration()
    raw = calibration.curves["noise"][3][0] * 1.3  # well inside strong
    as_noise = diagnosis._Reading(noise=[raw] * 9, jpeg=[0.0] * 9, texture=[0.5] * 9)
    as_texture = diagnosis._Reading(noise=[raw] * 9, jpeg=[0.0] * 9, texture=[1.4] * 9)
    noise_defects, _ = diagnosis._defects(
        as_noise, calibration, calibration.curves, None, None, None
    )
    texture_defects, _ = diagnosis._defects(
        as_texture, calibration, calibration.curves, None, None, None
    )
    assert noise_defects["noise"]["sure"] is True
    assert texture_defects["noise"]["sure"] is False


def test_regions_are_in_the_photo_as_shown(tmp_path):
    """EXIF orientation 6 (turned a quarter): regions use the turned size and the noisy side
    of the photo as shown is the noisy side in the regions."""
    shown = scene(900, 675)
    shown = np.concatenate([noisy(shown[:, :300], 25), shown[:, 300:]], axis=1)
    stored = np.asarray(Image.fromarray(shown).transpose(Image.Transpose.ROTATE_90))
    exif = Image.Exif()
    exif[274] = 6
    path = save(tmp_path / "turned.png", stored, exif=exif)
    with Image.open(path) as check:
        assert np.array_equal(np.asarray(ImageOps.exif_transpose(check)), shown)
    result = diagnosis.check_photo(path)
    for region in result["regions"]:
        assert region["x"] + region["size"] <= 900 and region["y"] + region["size"] <= 675
        if region["x"] + region["size"] <= 300:
            assert region["noise"] >= 0.7
        if region["x"] >= 300:
            assert region["noise"] < 0.45


@pytest.mark.parametrize("orientation", [3, 6, 8])
def test_tiff_orientation_matches_shown_image(tmp_path, orientation):
    """8-bit TIFF with EXIF orientation 3, 6 or 8 must not be double-rotated by diagnosis."""
    import tifffile

    from localsr.core.image_io_16bit import apply_exif_orientation

    shown = scene(600, 400)
    shown = np.concatenate([noisy(shown[:, :200], 25), shown[:, 200:]], axis=1)
    inverse = {
        3: Image.Transpose.ROTATE_180,
        6: Image.Transpose.ROTATE_90,
        8: Image.Transpose.ROTATE_270,
    }[orientation]
    stored = np.asarray(Image.fromarray(shown).transpose(inverse))
    assert np.array_equal(apply_exif_orientation(stored, orientation), shown)

    tiff_path = tmp_path / f"oriented_{orientation}.tif"
    tifffile.imwrite(
        tiff_path,
        stored,
        photometric="rgb",
        extratags=[(274, "H", 1, orientation, False)],
    )
    png_path = save(tmp_path / f"upright_{orientation}.png", shown)

    photo = diagnosis._open(str(tiff_path), lambda: None)
    assert (photo.width, photo.height) == (600, 400)
    assert np.array_equal(diagnosis._view_rgb(photo), shown)
    crop = diagnosis._cut(photo, [measures.Crop(12, 24, 64)])[0]
    assert np.array_equal(crop, shown[24:88, 12:76])

    tiff_result = diagnosis.check_photo(tiff_path)
    png_result = diagnosis.check_photo(png_path)
    assert tiff_result["regions"] == png_result["regions"]
    assert tiff_result["defects"]["noise"] == png_result["defects"]["noise"]
    for region in tiff_result["regions"]:
        assert region["x"] + region["size"] <= 600 and region["y"] + region["size"] <= 400
        if region["x"] + region["size"] <= 200:
            assert region["noise"] >= 0.7
        if region["x"] >= 200:
            assert region["noise"] < 0.45


def test_an_embedded_profile_is_applied_to_the_crops(tmp_path, monkeypatch):
    from PIL import ImageCms

    profile = ImageCms.ImageCmsProfile(ImageCms.createProfile("LAB")).tobytes()
    seen = []
    original = diagnosis._ToSrgb.__call__

    def spy(self, crop):
        seen.append(self.source is not None)
        return original(self, crop)

    monkeypatch.setattr(diagnosis._ToSrgb, "__call__", spy)
    diagnosis.check_photo(save(tmp_path / "profiled.png", scene(), icc_profile=profile))
    assert seen and all(seen)


# Refused ----------------------------------------------------------------------------------


def refused(path, reason: str) -> str:
    with pytest.raises(diagnosis.DiagnosisUnsupported) as caught:
        diagnosis.check_photo(path)
    assert caught.value.reason == reason
    return caught.value.message


def test_raw_files_are_refused_and_broken_videos_are_unreadable(tmp_path):
    for name in ("photo.dng", "photo.cr3"):
        (tmp_path / name).write_bytes(b"\0" * 64)
        refused(tmp_path / name, "unsupported")
    broken_video = tmp_path / "clip.mp4"
    broken_video.write_bytes(b"\0" * 64)
    refused(broken_video, "unreadable")


def test_cmyk_is_not_checked(tmp_path):
    path = tmp_path / "cmyk.jpg"
    Image.fromarray(scene()).convert("CMYK").save(path, quality=90)
    assert "CMYK" in refused(path, "unsupported")


def test_16_bit_pictures_are_not_checked(tmp_path):
    wide = (scene(300, 200).astype(np.uint16) * 257)[..., 0]
    path = tmp_path / "grey16.png"
    Image.fromarray(wide).save(path)
    assert "8 bits" in refused(path, "unsupported")
    import tifffile

    rgb16 = scene(300, 200).astype(np.uint16) * 257
    tifffile.imwrite(tmp_path / "rgb16.tif", rgb16)
    refused(tmp_path / "rgb16.tif", "unsupported")
    # A 16-bit RGB PNG, which Pillow opens as 8-bit RGB.
    png16 = tmp_path / "rgb16.png"
    from localsr.core.image_io_16bit import write_png_16

    write_png_16(png16, rgb16)
    with Image.open(png16) as opened:
        assert opened.mode == "RGB"
    refused(png16, "unsupported")


def png_with_chunk(picture: np.ndarray, kind: bytes, data: bytes) -> bytes:
    buffer = io.BytesIO()
    Image.fromarray(picture).save(buffer, format="PNG")
    raw = buffer.getvalue()
    chunk = struct.pack(">I", len(data)) + kind + data
    import zlib

    chunk += struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    end_of_header = 8 + 8 + 13 + 4
    return raw[:end_of_header] + chunk + raw[end_of_header:]


def test_hdr_pictures_are_not_checked(tmp_path):
    path = tmp_path / "pq.png"
    path.write_bytes(png_with_chunk(scene(300, 200), b"cICP", bytes([9, 16, 0, 1])))
    assert refused(path, "unsupported") == "HDR pictures are not checked yet."
    sdr = tmp_path / "sdr.png"
    sdr.write_bytes(png_with_chunk(scene(300, 200), b"cICP", bytes([1, 13, 0, 1])))
    diagnosis.check_photo(sdr)


def test_hdr_and_wide_heif_boxes_are_recognised():
    colr = b"\0\0\0\x13colrnclx" + struct.pack(">HHHB", 9, 16, 9, 1)
    assert diagnosis._box_wide_or_hdr(io.BufferedReader(io.BytesIO(b"\0" * 40 + colr))) == "hdr"
    srgb = b"\0\0\0\x13colrnclx" + struct.pack(">HHHB", 1, 13, 1, 1)
    assert diagnosis._box_wide_or_hdr(io.BufferedReader(io.BytesIO(srgb))) is None
    pixi = b"\0\0\0\x10pixi\0\0\0\0\x03\x0a\x0a\x0a"
    assert diagnosis._box_wide_or_hdr(io.BufferedReader(io.BytesIO(pixi))) == "wide"
    pixi8 = b"\0\0\0\x10pixi\0\0\0\0\x03\x08\x08\x08"
    assert diagnosis._box_wide_or_hdr(io.BufferedReader(io.BytesIO(pixi8))) is None


def test_an_hdr_colour_profile_is_recognised(monkeypatch):
    from PIL import ImageCms

    monkeypatch.setattr(ImageCms, "ImageCmsProfile", lambda stream: object())
    for description, hdr in (
        ("Rec. 2100 PQ", True),
        ("ITU-R BT.2100 HLG", True),
        ("Display P3", False),
    ):
        monkeypatch.setattr(ImageCms, "getProfileDescription", lambda profile, d=description: d)
        assert diagnosis._profile_is_hdr(b"profile") is hdr


def test_small_and_too_large_pictures_are_not_checked(tmp_path, monkeypatch):
    refused(save(tmp_path / "small.png", scene(200, 95)), "unsupported")
    diagnosis.check_photo(save(tmp_path / "just.png", scene(200, 96)))

    def too_large(width, height):
        raise ValueError("too large")

    monkeypatch.setattr(diagnosis, "require_pixel_budget", too_large)
    refused(save(tmp_path / "large.png", scene(300, 200)), "unsupported")


def test_damaged_missing_and_special_files(tmp_path):
    damaged = tmp_path / "damaged.jpg"
    damaged.write_bytes(b"\xff\xd8\xff\xe0 not really a jpeg")
    assert "damaged" in refused(damaged, "unreadable")
    truncated = tmp_path / "truncated.png"
    truncated.write_bytes(save(tmp_path / "whole.png", noisy(scene(), 10)).read_bytes()[:5000])
    refused(truncated, "unreadable")
    refused(tmp_path / "gone.jpg", "missing")
    if hasattr(os, "mkfifo"):
        os.mkfifo(tmp_path / "pipe.png")
        refused(tmp_path / "pipe.png", "unreadable")


def test_a_photo_that_changes_while_the_system_decodes_it_is_refused(tmp_path, monkeypatch):
    path = save(tmp_path / "photo.png", scene())
    monkeypatch.setattr(diagnosis, "is_system_decoded", lambda p: True)

    def decode_and_change(p, **kwargs):
        image = Image.open(p)
        image.load()
        os.utime(p, ns=(1, 1))
        return image

    monkeypatch.setattr("localsr.core.image_io.open_image", decode_and_change)
    refused(path, "changed")


def test_bad_arguments(clean_png):
    for kwargs in ({"max_crops": 0}, {"max_crops": 10}, {"threads": 0}):
        with pytest.raises(ValueError):
            diagnosis.check_photo(clean_png, **kwargs)
    with pytest.raises(ValueError):
        diagnosis.check_photo(clean_png, model_path=clean_png)


# Cancel, threads, determinism, privacy ------------------------------------------------------


def test_cancel_before_and_during_a_check(clean_png):
    event = threading.Event()
    event.set()
    with pytest.raises(InterruptedError):
        diagnosis.check_photo(clean_png, cancel=event)
    asked = []

    def later():
        asked.append(1)
        return len(asked) >= 3

    with pytest.raises(InterruptedError):
        diagnosis.check_photo(clean_png, cancel=later)
    assert len(asked) == 3
    assert diagnosis.check_photo(clean_png, cancel=threading.Event())["regions"]


def test_the_threads_setting_bounds_the_rules_workers(clean_png, monkeypatch):
    made = []
    real = diagnosis.ThreadPoolExecutor

    def recording(max_workers, **kwargs):
        made.append(max_workers)
        return real(max_workers=max_workers, **kwargs)

    monkeypatch.setattr(diagnosis, "ThreadPoolExecutor", recording)
    one = diagnosis.check_photo(clean_png, threads=1)
    assert made == []
    three = diagnosis.check_photo(clean_png, threads=3)
    assert made == [3]
    one.pop("elapsed_seconds"), three.pop("elapsed_seconds")
    assert one == three


def test_the_same_file_gives_the_same_result(tmp_path):
    path = save(tmp_path / "photo.jpg", noisy(scene(), 6), quality=60)
    first = diagnosis.check_photo(path)
    second = diagnosis.check_photo(path)
    first.pop("elapsed_seconds"), second.pop("elapsed_seconds")
    assert first == second
    copy = tmp_path / "copy.jpg"
    copy.write_bytes(path.read_bytes())
    third = diagnosis.check_photo(copy)
    for result in (first, third):
        result.pop("elapsed_seconds", None), result.pop("media_path"), result.pop("file_identity")
    assert first == third


def test_a_check_opens_no_socket(clean_png, monkeypatch, tiny_model):
    def refuse(*args, **kwargs):
        raise AssertionError("the check opened a socket")

    monkeypatch.setattr(socket, "socket", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    diagnosis.check_photo(clean_png)
    path, sha256 = tiny_model
    with calibrated(sha256):
        diagnosis.check_photo(clean_png, model_path=path, model_sha256=sha256)


WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_TRUNC


def test_a_check_writes_no_file(tmp_path, monkeypatch, tiny_model):
    photos = [
        save(tmp_path / "photo.png", scene()),
        save(tmp_path / "photo.jpg", noisy(scene(), 8), quality=50, exif=exif_with_iso(800)),
    ]
    path, sha256 = tiny_model
    before = sorted(p.name for p in tmp_path.iterdir())
    real_open, real_os_open = builtins.open, os.open
    opened = []

    def guarded_open(file, mode="r", *args, **kwargs):
        opened.append(str(file))
        if any(flag in mode for flag in "wax+"):
            raise AssertionError(f"the check opened {file} with mode {mode}")
        return real_open(file, mode, *args, **kwargs)

    def guarded_os_open(file, flags, *args, **kwargs):
        if flags & WRITE_FLAGS:
            raise AssertionError(f"the check opened {file} for writing")
        return real_os_open(file, flags, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", guarded_open)
    monkeypatch.setattr(os, "open", guarded_os_open)
    with calibrated(sha256):
        for photo in photos:
            diagnosis.check_photo(photo)
            diagnosis.check_photo(photo, model_path=path, model_sha256=sha256)
    monkeypatch.undo()
    assert sorted(p.name for p in tmp_path.iterdir()) == before
    assert any(name.endswith("photo.jpg") for name in opened)


# The network ------------------------------------------------------------------------------


def _varint(value: int) -> bytes:
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        out.append(byte | (0x80 if value else 0))
        if not value:
            return bytes(out)


def _field(number: int, value) -> bytes:
    if isinstance(value, int):
        return _varint(number << 3) + _varint(value)
    data = value.encode() if isinstance(value, str) else value
    return _varint(number << 3 | 2) + _varint(len(data)) + data


def _value_info(name: str, dims: list) -> bytes:
    shape = b"".join(_field(1, _field(1, d) if isinstance(d, int) else _field(2, d)) for d in dims)
    tensor_type = _field(1, 1) + _field(2, shape)
    return _field(1, name) + _field(2, _field(1, tensor_type))


def _node(op: str, inputs: list[str], outputs: list[str], attributes: bytes = b"") -> bytes:
    return (
        b"".join(_field(1, i) for i in inputs)
        + b"".join(_field(2, o) for o in outputs)
        + _field(4, op)
        + attributes
    )


def _tensor(name: str, values: np.ndarray) -> bytes:
    data = np.ascontiguousarray(values, dtype=np.float32)
    return (
        b"".join(_field(1, d) for d in data.shape)
        + _field(2, 1)
        + _field(8, name)
        + _field(9, data.tobytes())
    )


def tiny_onnx(
    severity_weights: np.ndarray, *, batch="n", log_variance: float | None = 0.0
) -> bytes:
    """crops [batch, 3, 224, 224] -> mean per channel [batch, 3] -> x W -> severity [batch, 2]
    (and log_variance, a constant per crop)."""
    axes = _field(5, _field(1, "axes") + _field(20, 7) + b"".join(_field(8, a) for a in (2, 3)))
    keep = _field(5, _field(1, "keepdims") + _field(20, 2) + _field(3, 0))
    nodes = [
        _node("ReduceMean", ["crops"], ["means"], axes + keep),
        _node("MatMul", ["means", "W"], ["severity"]),
    ]
    initializers = [_tensor("W", severity_weights)]
    outputs = [_value_info("severity", [batch, 2])]
    if log_variance is not None:
        nodes.append(_node("MatMul", ["means", "V"], ["log_variance_raw"]))
        nodes.append(_node("Add", ["log_variance_raw", "B"], ["log_variance"]))
        initializers += [_tensor("V", np.zeros((3, 2))), _tensor("B", np.full((2,), log_variance))]
        outputs.append(_value_info("log_variance", [batch, 2]))
    # The auxiliary recipe heads of AP-data's contract: [n, 13], never read by the check.
    nodes.append(_node("MatMul", ["means", "A"], ["aux"]))
    initializers.append(_tensor("A", np.ones((3, 13))))
    outputs.append(_value_info("aux", [batch, 13]))
    graph = (
        b"".join(_field(1, n) for n in nodes)
        + _field(2, "tiny")
        + b"".join(_field(5, t) for t in initializers)
        + _field(11, _value_info("crops", [batch, 3, 224, 224]))
        + b"".join(_field(12, o) for o in outputs)
    )
    return (
        _field(1, 8)
        + _field(2, "test")
        + _field(7, graph)
        + _field(8, _field(1, "") + _field(2, 17))
    )


# Noise reads the mean red, JPEG the mean blue of each crop.
WEIGHTS = np.array([[1.0, 0.0], [0.0, 0.0], [0.0, 1.0]])


def write_model(path: Path, data: bytes) -> tuple[str, str]:
    path.write_bytes(data)
    return str(path), hashlib.sha256(data).hexdigest()


@pytest.fixture
def tiny_model(tmp_path_factory):
    folder = tmp_path_factory.mktemp("model")
    return write_model(folder / "localsr_diagnosis_test.onnx", tiny_onnx(WEIGHTS))


class calibrated:
    """The shipped calibration with an entry for a test model: raw 0..1 maps to severity 0..1."""

    def __init__(self, sha256: str, variance_max: float = 2.0):
        self.sha256, self.variance_max = sha256, variance_max

    def __enter__(self):
        document = json.loads(diagnosis.CALIBRATION_PATH.read_text(encoding="utf-8"))
        document["network"] = {
            self.sha256: {
                "noise": {"knots": [[0.0, 0.0], [1.0, 1.0]]},
                "jpeg": {"knots": [[0.0, 0.0], [1.0, 1.0]]},
                "variance_max": {"noise": self.variance_max, "jpeg": self.variance_max},
            }
        }
        self.saved = diagnosis.load_calibration
        calibration = diagnosis.calibration_from(document)
        diagnosis.load_calibration = lambda path=None: calibration
        return calibration

    def __exit__(self, *exc):
        diagnosis.load_calibration = self.saved


def coloured(red: int, blue: int, size=(900, 675)) -> np.ndarray:
    picture = scene(*size).astype(np.float64)
    picture[..., 0] = red + (picture[..., 0] - picture[..., 0].mean()) * 0.05
    picture[..., 2] = blue + (picture[..., 2] - picture[..., 2].mean()) * 0.05
    return np.clip(np.rint(picture), 0, 255).astype(np.uint8)


def test_the_network_reads_all_crops_in_one_run(tmp_path, tiny_model, monkeypatch):
    import onnxruntime as ort

    path, sha256 = tiny_model
    photo = save(tmp_path / "red.png", coloured(204, 26))
    runs = []
    real = ort.InferenceSession

    class Recording(real):
        def __init__(self, model, sess_options=None, providers=None, **kwargs):
            runs.append({"options": sess_options, "providers": providers})
            super().__init__(model, sess_options=sess_options, providers=providers, **kwargs)

        def run(self, names, feeds, *args):
            runs.append(
                {"feed": feeds["crops"].shape, "dtype": feeds["crops"].dtype, "names": names}
            )
            return super().run(names, feeds, *args)

    monkeypatch.setattr(ort, "InferenceSession", Recording)
    diagnosis._SESSION.clear()
    with calibrated(sha256):
        result = diagnosis.check_photo(photo, model_path=path, model_sha256=sha256, threads=2)
    options = runs[0]["options"]
    assert runs[0]["providers"] == ["CPUExecutionProvider"]
    assert options.intra_op_num_threads == 2 and options.inter_op_num_threads == 1
    assert runs[1]["feed"] == (9, 3, 224, 224) and runs[1]["dtype"] == np.float32
    # Only the two heads the check uses are asked for; `aux` is left alone.
    assert runs[1]["names"] == ["severity", "log_variance"]
    assert result["model_id"] == "localsr_diagnosis_test"
    assert result["defects"]["noise"]["severity"] == pytest.approx(0.8, abs=0.01)
    assert result["defects"]["noise"]["level"] == "strong"
    assert result["defects"]["jpeg"]["level"] == "none"
    assert all(r["noise"] == pytest.approx(0.8, abs=0.01) for r in result["regions"])
    # A second check reuses the loaded session.
    with calibrated(sha256):
        diagnosis.check_photo(photo, model_path=path, model_sha256=sha256, threads=2)
    assert sum(1 for r in runs if "options" in r) == 1


def test_the_model_is_checked_against_its_sha256_before_loading(tmp_path, tiny_model, monkeypatch):
    import onnxruntime as ort

    path, sha256 = tiny_model
    photo = save(tmp_path / "photo.png", scene())
    loaded = []
    monkeypatch.setattr(ort, "InferenceSession", lambda *a, **k: loaded.append(a))
    wrong = "0" * 64
    with calibrated(wrong):
        with pytest.raises(diagnosis.DiagnosisUnsupported) as caught:
            diagnosis.check_photo(photo, model_path=path, model_sha256=wrong)
    assert caught.value.reason == "model" and "integrity" in caught.value.message
    assert loaded == []


def test_a_broken_onnx_runtime_falls_back_to_the_rules(tmp_path, tiny_model, monkeypatch):
    import onnxruntime as ort

    path, sha256 = tiny_model
    photo = save(tmp_path / "photo.png", noisy(scene(), sigma=25.0))
    diagnosis._SESSION.clear()
    monkeypatch.setattr(
        ort, "InferenceSession", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("no AVX"))
    )
    with calibrated(sha256):
        result = diagnosis.check_photo(photo, model_path=path, model_sha256=sha256)
    assert len(result["regions"]) == 9
    assert result["defects"]["noise"]["level"] in ("clear", "strong")


def test_an_uncalibrated_model_is_refused(tmp_path, tiny_model):
    path, sha256 = tiny_model
    with pytest.raises(diagnosis.DiagnosisUnsupported) as caught:
        diagnosis.check_photo(
            save(tmp_path / "p.png", scene()), model_path=path, model_sha256=sha256
        )
    assert caught.value.reason == "model"


def test_a_model_with_a_fixed_batch_of_nine_gets_the_crops_repeated(tmp_path):
    path, sha256 = write_model(tmp_path / "fixed.onnx", tiny_onnx(WEIGHTS, batch=9))
    photo = save(tmp_path / "photo.png", coloured(153, 26))
    with calibrated(sha256):
        result = diagnosis.check_photo(photo, model_path=path, model_sha256=sha256, max_crops=4)
    assert len(result["regions"]) == 4
    assert result["defects"]["noise"]["severity"] == pytest.approx(0.6, abs=0.01)


def test_the_network_is_not_sure_when_its_variance_is_high(tmp_path):
    path, sha256 = write_model(tmp_path / "unsure.onnx", tiny_onnx(WEIGHTS, log_variance=3.0))
    photo = save(tmp_path / "photo.png", coloured(230, 26))
    with calibrated(sha256, variance_max=np.exp(3.0) * 1.01):
        assert diagnosis.check_photo(photo, model_path=path, model_sha256=sha256)["defects"][
            "noise"
        ]["sure"]
    with calibrated(sha256, variance_max=np.exp(3.0) * 0.99):
        assert not diagnosis.check_photo(photo, model_path=path, model_sha256=sha256)["defects"][
            "noise"
        ]["sure"]


def test_small_crops_are_mirrored_out_to_the_network_size():
    crop = np.random.default_rng(0).integers(0, 255, (100, 100, 3), dtype=np.uint8)
    feed = diagnosis._network_input([crop], "n")
    assert feed.shape == (1, 3, 224, 224) and feed.dtype == np.float32
    assert np.array_equal(
        feed[0, :, :100, :100], np.transpose(crop / 255.0, (2, 0, 1)).astype(np.float32)
    )


def test_a_model_with_other_outputs_is_refused(tmp_path):
    data = tiny_onnx(WEIGHTS).replace(b"severity", b"severitx")
    path, sha256 = write_model(tmp_path / "other.onnx", data)
    with calibrated(sha256):
        with pytest.raises(diagnosis.DiagnosisUnsupported) as caught:
            diagnosis.check_photo(
                save(tmp_path / "p.png", scene()), model_path=path, model_sha256=sha256
            )
    assert caught.value.reason == "model"


def test_the_network_check_is_hybrid_network_noise_and_rules_jpeg(tmp_path):
    """When a network is passed, noise comes from the network and JPEG comes from the rules."""
    path, sha256 = write_model(tmp_path / "hybrid.onnx", tiny_onnx(WEIGHTS, log_variance=0.0))
    # Clean very-blue PNG: tiny_model reads blue as high JPEG (~0.9), while rules read JPEG ~0.
    blue_png = save(tmp_path / "blue.png", coloured(26, 230))
    # Blocky high-red low-blue JPEG: tiny_model reads low JPEG (~0.04) and high noise (~0.8),
    # while rules read JPEG as strong and sure.
    red_blocky = noisy(scene(), 10).copy()
    red_blocky[..., 0] = np.clip(red_blocky[..., 0].astype(int) + 95, 0, 255).astype(np.uint8)
    red_blocky[..., 2] = 10
    blocky_jpg = save(tmp_path / "blocky.jpg", red_blocky, quality=25)

    document = json.loads(diagnosis.CALIBRATION_PATH.read_text(encoding="utf-8"))
    document["network"] = {
        sha256: {
            "noise": {"knots": [[0.0, 0.0], [1.0, 1.0]]},
            "jpeg": {"knots": [[0.0, 0.0], [1.0, 1.0]]},
            # Force low JPEG variance_max to prove rules JPEG ignores network JPEG variance.
            "variance_max": {"noise": 2.0, "jpeg": 0.0001},
        }
    }
    calibration = diagnosis.calibration_from(document)
    saved = diagnosis.load_calibration
    diagnosis.load_calibration = lambda _path=None: calibration
    try:
        for photo, expected_noise_level in ((blue_png, "none"), (blocky_jpg, "strong")):
            rules = diagnosis.check_photo(photo)
            hybrid = diagnosis.check_photo(photo, model_path=path, model_sha256=sha256)
            assert hybrid["defects"]["noise"]["level"] == expected_noise_level
            assert hybrid["defects"]["jpeg"] == rules["defects"]["jpeg"]
            assert [r["jpeg"] for r in hybrid["regions"]] == [r["jpeg"] for r in rules["regions"]]
        # Verify the blocky JPEG was clear/strong and sure under rules despite tiny variance_max.
        blocky_hybrid = diagnosis.check_photo(blocky_jpg, model_path=path, model_sha256=sha256)
        assert blocky_hybrid["defects"]["jpeg"]["level"] in ("clear", "strong")
        assert blocky_hybrid["defects"]["jpeg"]["sure"] is True
    finally:
        diagnosis.load_calibration = saved


def test_v7_model_tests_skip_when_the_model_file_is_missing(tmp_path, monkeypatch):
    from localsr.core import model_catalog

    monkeypatch.setenv("LOCALSR_DIAGNOSIS_MODEL_PATH", str(tmp_path / "missing.onnx"))
    monkeypatch.setattr(model_catalog, "default_model_directory", lambda: tmp_path)
    orig_is_file = Path.is_file
    monkeypatch.setattr(
        Path,
        "is_file",
        lambda self: False if self.name == "localsr_diagnosis_v1.onnx" else orig_is_file(self),
    )
    with pytest.raises(pytest.skip.Exception, match="hosted on release day"):
        _local_v7_files()


def _local_v7_files() -> tuple[Path, Path | None]:
    from localsr.core.model_catalog import PENDING_DIAGNOSIS_MODEL, default_model_directory

    override = os.environ.get("LOCALSR_DIAGNOSIS_MODEL_PATH", "").strip()
    candidates = [Path(override)] if override else []
    candidates += [
        default_model_directory() / PENDING_DIAGNOSIS_MODEL.filename,
        Path(__file__).resolve().parents[2]
        / "Notes"
        / "autopilot"
        / "ap-diag"
        / "n-v7"
        / PENDING_DIAGNOSIS_MODEL.filename,
    ]
    for model_path in candidates:
        if model_path.is_file():
            parity_path = model_path.with_name("localsr_diagnosis_v1.parity.npz")
            return model_path, parity_path if parity_path.is_file() else None
    pytest.skip(
        "local localsr_diagnosis_v1.onnx is not present (hosted on release day); "
        "set LOCALSR_DIAGNOSIS_MODEL_PATH to run model tests"
    )


def test_v7_model_matches_parity_crops():
    from localsr.core.model_catalog import PENDING_DIAGNOSIS_MODEL

    model_path, parity_path = _local_v7_files()
    if parity_path is None:
        pytest.skip("local localsr_diagnosis_v1.parity.npz is not present")
    parity = np.load(parity_path)
    session = diagnosis._session(str(model_path), PENDING_DIAGNOSIS_MODEL.sha256, 2)
    for case in ("random9", "random1", "photo9"):
        severity, log_variance = session.run(
            ["severity", "log_variance"], {"crops": parity[f"{case}/crops"]}
        )
        assert np.abs(severity - parity[f"{case}/severity"]).max() <= 1e-4
        assert np.abs(log_variance - parity[f"{case}/log_variance"]).max() <= 1e-4


def test_v7_hybrid_reading_on_fixed_crops_and_photos(tmp_path):
    from localsr.core.model_catalog import PENDING_DIAGNOSIS_MODEL

    model_path, parity_path = _local_v7_files()
    sha256 = PENDING_DIAGNOSIS_MODEL.sha256
    calibration = diagnosis.load_calibration()

    clean = save(tmp_path / "clean.png", scene())
    noisy_photo = save(tmp_path / "noisy.png", noisy(scene(), 18))
    blocky = save(tmp_path / "blocky.jpg", scene(), quality=12)

    for photo in (clean, noisy_photo, blocky):
        rules = diagnosis.check_photo(photo)
        hybrid = diagnosis.check_photo(photo, model_path=model_path, model_sha256=sha256)
        assert hybrid["defects"]["jpeg"] == rules["defects"]["jpeg"]
        assert [r["jpeg"] for r in hybrid["regions"]] == [r["jpeg"] for r in rules["regions"]]
        assert hybrid["model_id"] == PENDING_DIAGNOSIS_MODEL.model_id

    clean_hybrid = diagnosis.check_photo(clean, model_path=model_path, model_sha256=sha256)
    noisy_hybrid = diagnosis.check_photo(noisy_photo, model_path=model_path, model_sha256=sha256)
    blocky_hybrid = diagnosis.check_photo(blocky, model_path=model_path, model_sha256=sha256)
    assert clean_hybrid["defects"]["noise"]["sure"] is False or (
        clean_hybrid["defects"]["noise"]["level"] == "none"
    )
    assert (
        noisy_hybrid["defects"]["noise"]["severity"] > clean_hybrid["defects"]["noise"]["severity"]
    )
    assert blocky_hybrid["defects"]["jpeg"]["level"] in ("clear", "strong")

    if parity_path is not None:
        parity = np.load(parity_path)
        crops_f32 = parity["photo9/crops"]
        crops_u8 = [
            np.clip(np.rint(np.transpose(crop, (1, 2, 0)) * 255.0), 0, 255).astype(np.uint8)
            for crop in crops_f32
        ]
        places = [measures.Crop(0, 0, diagnosis.CROP_SIZE) for _ in crops_u8]
        net = diagnosis._network(crops_u8, str(model_path), sha256, 2)
        _, rules_jpeg = diagnosis._grid_steps(crops_u8, places)
        hybrid_reading = diagnosis._Reading(
            noise=net.noise, jpeg=net.jpeg, variance=net.variance, rules_jpeg=rules_jpeg
        )
        measurement = diagnosis.Measurement(
            media_path="parity:photo9",
            identity={"size": 0, "modified": 0, "inode": 0, "device": 0},
            iso=None,
            quality=None,
            places=places,
            reading=hybrid_reading,
            model_sha256=sha256,
            model_id="localsr_diagnosis_v1",
        )
        hybrid_payload = diagnosis.assess(measurement, calibration)
        rules_measurement = diagnosis.Measurement(
            media_path="parity:photo9",
            identity={"size": 0, "modified": 0, "inode": 0, "device": 0},
            iso=None,
            quality=None,
            places=places,
            reading=diagnosis._Reading(noise=[0.0] * len(crops_u8), jpeg=rules_jpeg),
        )
        rules_payload = diagnosis.assess(rules_measurement, calibration)
        assert hybrid_payload["defects"]["jpeg"] == rules_payload["defects"]["jpeg"]
        assert [r["jpeg"] for r in hybrid_payload["regions"]] == [
            r["jpeg"] for r in rules_payload["regions"]
        ]
        assert np.abs(np.array(net.noise) - parity["photo9/severity"][:, 0]).max() < 2e-3


# The calibration file -----------------------------------------------------------------------


def test_the_shipped_calibration_is_c1_and_records_what_fitted_it():
    document = json.loads(diagnosis.CALIBRATION_PATH.read_text(encoding="utf-8"))
    calibration = diagnosis.calibration_from(document)
    assert calibration.version == "c1"
    fitted = document["fitted"]
    assert fitted["command"].startswith("scripts/diagnosis_eval.py fit")
    assert fitted["data"]["manifest_sha256"] and fitted["data"]["pictures"] > 0
    # Nothing that ships names a home folder.
    assert "/Users/" not in json.dumps(document) and "/home/" not in json.dumps(document)
    assert calibration.table_weight < calibration.boundaries["slight"]
    for name in ("noise", "jpeg", "table"):
        knots = calibration.curves[name]
        assert [k[1] for k in knots] == sorted(k[1] for k in knots)


def test_the_shipped_calibration_includes_v7_and_v2_and_gives_the_measured_boundaries():
    from localsr.core.model_catalog import PENDING_DIAGNOSIS_MODEL

    calibration = diagnosis.load_calibration()
    v7_sha256 = "bb12a54f75a5f38cae825986e0d310f1b082be8dc47cf77decd10e96f5a8f2d8"
    v2_sha256 = PENDING_DIAGNOSIS_MODEL.sha256
    assert v7_sha256 in calibration.network
    assert v2_sha256 in calibration.network
    assert calibration.boundaries == {"slight": 0.2, "clear": 0.45, "strong": 0.7}

    v7_noise_knots = calibration.network[v7_sha256]["curves"]["noise"]
    assert v7_noise_knots == [
        (0.0, 0.0),
        (0.0717, 0.2),
        (0.1841, 0.45),
        (0.2701, 0.7),
        (0.3733, 1.0),
    ]
    assert calibration.network[v7_sha256]["variance_max"]["noise"] == 1e30

    v2_noise_knots = calibration.network[v2_sha256]["curves"]["noise"]
    v2_jpeg_knots = calibration.network[v2_sha256]["curves"]["jpeg"]
    assert [k[1] for k in v2_noise_knots] == [0.0, 0.2, 0.45, 0.7, 1.0]
    assert [k[1] for k in v2_jpeg_knots] == [0.0, 0.2, 0.45, 0.7, 1.0]
    assert [k[0] for k in v2_noise_knots] == sorted(k[0] for k in v2_noise_knots)
    assert [k[0] for k in v2_jpeg_knots] == sorted(k[0] for k in v2_jpeg_knots)
    for raw, expected_sev, expected_level in (
        (0.0, 0.0, "none"),
        (0.0717, 0.2, "slight"),
        (0.1841, 0.45, "clear"),
        (0.2701, 0.7, "strong"),
        (0.3733, 1.0, "strong"),
    ):
        sev = float(np.interp(raw, [k[0] for k in v7_noise_knots], [k[1] for k in v7_noise_knots]))
        assert sev == pytest.approx(expected_sev, abs=1e-9)
        assert calibration.level(sev) == expected_level
    for raw, expected_sev, expected_level in (
        (0.0, 0.0, "none"),
        (0.4947, 0.2, "slight"),
        (1.3959, 0.45, "clear"),
        (2.563, 0.7, "strong"),
        (3.9636, 1.0, "strong"),
    ):
        sev = calibration.severity("jpeg", raw)
        assert sev == pytest.approx(expected_sev, abs=1e-9)
        assert calibration.level(sev) == expected_level


@pytest.mark.parametrize(
    "change",
    [
        lambda d: d["rules"]["noise"].update(knots=[[0, 0], [5, 0.5], [4, 1.0]]),
        lambda d: d["rules"]["table"].update(weight=0.25),
        lambda d: d["levels"].update(clear=0.1),
        lambda d: d["levels"].update(strong=1.0),
    ],
)
def test_a_broken_calibration_is_refused(change):
    document = json.loads(diagnosis.CALIBRATION_PATH.read_text(encoding="utf-8"))
    change(document)
    with pytest.raises(ValueError):
        diagnosis.calibration_from(document)


@pytest.mark.parametrize(
    "mode, suffix",
    [
        ("L", ".jpg"),
        ("L", ".png"),
        ("LA", ".png"),
        ("P", ".png"),
        ("P", ".gif"),
        ("RGBA", ".png"),
        ("RGBA", ".webp"),
        ("1", ".png"),
        ("RGB", ".tif"),
        ("RGB", ".bmp"),
    ],
)
def test_ordinary_modes_and_formats_are_checked(tmp_path, mode, suffix):
    picture = Image.fromarray(noisy(scene(400, 300), 15))
    if mode == "P":
        picture = picture.quantize(256)
    elif mode != "RGB":
        picture = picture.convert(mode)
    path = tmp_path / f"picture{suffix}"
    picture.save(path)
    result = diagnosis.check_photo(path)
    assert len(result["regions"]) == 9
    if mode in ("L", "LA", "RGBA") and suffix == ".png":
        assert result["defects"]["noise"]["level"] in ("clear", "strong")
    if suffix == ".jpg":
        assert result["defects"]["jpeg"]["evidence"]["table_quality"] == 75


def test_every_refusal_names_one_of_the_known_reasons():
    assert diagnosis.REASONS == ("unsupported", "unreadable", "missing", "changed", "model")
    with pytest.raises(ValueError):
        diagnosis.DiagnosisUnsupported("broken", "A sentence.")


# Imported when the engine lists its features: nothing heavy may load with the module.
HEAVY_AT_IMPORT = (
    "numpy",
    "PIL",
    "onnxruntime",
    "torch",
    "cv2",
    "localsr.core.image_io",
    "localsr.core.model_catalog",
    "localsr.core.diagnosis_measures",
)


def test_importing_the_check_loads_nothing_heavy():
    import subprocess
    import sys

    code = (
        "import json, sys\n"
        "import localsr.core.diagnosis\n"
        f"targets = {HEAVY_AT_IMPORT!r}\n"
        "print(json.dumps([m for m in targets if m in sys.modules]))\n"
    )
    root = Path(__file__).resolve().parents[1]
    completed = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        env=dict(os.environ, PYTHONPATH=str(root / "src")),
        timeout=60,
        check=True,
    )
    assert json.loads(completed.stdout.strip()) == []


# Extended 0.7.0 signals: upscale, faces, content, blur, lowlight, halos, video --------------


def _anime_picture(width: int = 800, height: int = 600) -> np.ndarray:
    """Flat cel-shaded colour regions separated by dark ink outlines."""
    canvas = np.full((height, width, 3), (232, 240, 252), dtype=np.uint8)
    y, x = np.ogrid[:height, :width]
    # Sky band, hills, character blocks and crisp dark outlines.
    canvas[height // 2 :, :] = (122, 198, 134)
    for cx, cy, r, fill in (
        (220, 250, 110, (245, 196, 172)),
        (220, 420, 145, (58, 92, 184)),
        (540, 290, 95, (238, 92, 108)),
        (540, 440, 120, (250, 214, 92)),
    ):
        dist2 = (x - cx) ** 2 + (y - cy) ** 2
        canvas[dist2 <= (r + 3) ** 2] = (24, 22, 28)
        canvas[dist2 <= r**2] = fill
    canvas[height // 2 - 2 : height // 2 + 2, :] = (24, 22, 28)
    return canvas


def _film_picture(width: int = 900, height: int = 675, seed: int = 19) -> np.ndarray:
    """Photographic tones with spatially correlated luminance grain peaking in midtones."""
    from localsr.core.luma_ops import gaussian

    rng = np.random.default_rng(seed)
    base = scene(width, height, seed=seed).astype(np.float32)
    # Lift deep blacks and compress highlights slightly like a film scan, with dark border areas
    # and midtone zones so midtone-peaked halide grain is observable.
    base[:140, :] *= 0.25
    luma = base @ measures.LUMA
    raw_grain = gaussian(rng.normal(0.0, 1.0, (height, width)).astype(np.float32), 0.85)
    raw_grain /= max(float(raw_grain.std()), 1e-6)
    mid_weight = np.clip(1.0 - np.abs(luma - 125.0) / 115.0, 0.22, 1.0)
    grain = raw_grain * (5.8 * mid_weight)
    # Monochrome/dye-coupled grain moves RGB together with tiny channel jitter.
    rgb_grain = grain[..., None] + rng.normal(0.0, 0.45, base.shape).astype(np.float32)
    return np.clip(np.rint(base + rgb_grain), 0, 255).astype(np.uint8)


def _write_mp4(
    path: Path, frames: list[np.ndarray], *, fps: int = 24, interlaced: bool = False
) -> Path:
    import av

    height, width = frames[0].shape[:2]
    with av.open(str(path), mode="w") as container:
        codec = "mpeg2video" if interlaced else "libx264"
        stream = container.add_stream(codec, rate=fps)
        stream.width = width
        stream.height = height
        stream.pix_fmt = "yuv420p"
        if interlaced:
            stream.options = {"flags": "+ilme+ildct", "qscale:v": "3"}
        else:
            stream.options = {"crf": "16", "preset": "ultrafast"}
        for idx, rgb in enumerate(frames):
            vframe = av.VideoFrame.from_ndarray(rgb, format="rgb24")
            vframe = vframe.reformat(format="yuv420p")
            vframe.pts = idx
            for packet in stream.encode(vframe):
                container.mux(packet)
        for packet in stream.encode():
            container.mux(packet)
    return path


def test_upscale_chooses_4x_2x_and_same_and_catches_already_upscaled_photos(tmp_path):
    small = diagnosis.check_photo(save(tmp_path / "small.png", scene(800, 600)))
    medium = diagnosis.check_photo(save(tmp_path / "medium.png", scene(2000, 1500)))
    large = diagnosis.check_photo(save(tmp_path / "large.png", scene(3800, 2600)))

    assert small["defects"]["upscale"]["evidence"]["recommended_scale"] == 4
    assert small["defects"]["upscale"]["sure"] is True
    assert medium["defects"]["upscale"]["evidence"]["recommended_scale"] == 2
    assert large["defects"]["upscale"]["evidence"]["recommended_scale"] == 1

    # Enlarge a 600 x 450 picture 4x with smooth bilinear interpolation -> 2400 x 1800 (4.3 MP)
    # without genuine 1 px detail: Autopilot must not upscale it again.
    tiny = Image.fromarray(scene(600, 450))
    blown_up = np.asarray(tiny.resize((2400, 1800), Image.Resampling.BILINEAR))
    prior = diagnosis.check_photo(save(tmp_path / "already_up.png", blown_up))
    assert prior["defects"]["upscale"]["evidence"]["already_upscaled"] is True
    assert prior["defects"]["upscale"]["evidence"]["recommended_scale"] == 1


def test_upscale_evidence_carries_the_detail_ratio_and_the_long_side(tmp_path):
    """The guide's rule reads how much fine detail a picture has and how big it is."""
    wide = diagnosis.check_photo(save(tmp_path / "wide.png", scene(1000, 640)))
    tall = diagnosis.check_photo(save(tmp_path / "tall.png", scene(640, 1000)))
    for result in (wide, tall):
        evidence = result["defects"]["upscale"]["evidence"]
        assert evidence["long_side"] == 1000
        assert isinstance(evidence["hf_ratio"], float) and evidence["hf_ratio"] >= 0.0
    assert wide["defects"]["upscale"]["evidence"]["width"] == 1000
    # The ratio is the one the already-upscaled decision used: a smooth blow-up has little.
    tiny = Image.fromarray(scene(600, 450))
    blown_up = np.asarray(tiny.resize((2400, 1800), Image.Resampling.BILINEAR))
    prior = diagnosis.check_photo(save(tmp_path / "up.png", blown_up))
    detailed = diagnosis.check_photo(save(tmp_path / "detail.png", scene(2400, 1800)))
    assert (
        prior["defects"]["upscale"]["evidence"]["hf_ratio"]
        < detailed["defects"]["upscale"]["evidence"]["hf_ratio"]
    )


def test_faces_reports_no_faces_and_distinguishes_degraded_from_sharp_portraits(
    tmp_path, monkeypatch
):
    plain = diagnosis.check_photo(save(tmp_path / "plain.png", scene(900, 675)))
    assert plain["defects"]["faces"]["evidence"]["count"] == 0
    assert plain["defects"]["faces"]["level"] == "none"
    assert plain["defects"]["faces"]["sure"] is True

    # Small face on an 800 x 600 photo -> needs_restore True, clear/strong.
    monkeypatch.setattr(
        diagnosis, "_detect_faces_readonly", lambda views, w, h: (2, 95, 110, "landmarker")
    )
    small_faces = diagnosis.check_photo(save(tmp_path / "group.png", scene(800, 600)))
    assert small_faces["defects"]["faces"]["evidence"] == {
        "count": 2,
        "min_face_px": 95,
        "max_face_px": 110,
        "needs_restore": True,
        "source": "landmarker",
    }
    assert small_faces["defects"]["faces"]["level"] == "strong"
    assert small_faces["defects"]["faces"]["sure"] is True

    # Large clean face on a 10 MP studio photo (recommended_scale == 1, no noise/blur/jpeg) ->
    # reported in Found (`slight`, count=1) with needs_restore False so it is not over-smoothed.
    monkeypatch.setattr(
        diagnosis, "_detect_faces_readonly", lambda views, w, h: (1, 720, 720, "landmarker")
    )
    studio = diagnosis.check_photo(save(tmp_path / "studio.png", scene(3800, 2700)))
    assert studio["defects"]["faces"]["evidence"]["count"] == 1
    assert studio["defects"]["faces"]["evidence"]["needs_restore"] is False
    assert studio["defects"]["faces"]["level"] == "slight"


@pytest.mark.parametrize(
    ("installed", "break_landmarker", "source"),
    [(True, False, "landmarker"), (True, True, "haar"), (False, False, "haar")],
)
def test_face_diagnosis_records_detector_source(
    clean_png, monkeypatch, installed, break_landmarker, source
):
    from localsr.core import face_detection

    def landmarker_for(_path):
        if break_landmarker:
            raise RuntimeError("landmarker could not load")
        return SimpleNamespace(detect=lambda *_args, **_kwargs: [])

    store = SimpleNamespace(
        is_installed=lambda _model: installed, path_for=lambda _model: clean_png
    )
    monkeypatch.setattr(diagnosis, "_model_store", lambda: store)
    # Keep the text detector out of the fixture.
    monkeypatch.setattr(diagnosis, "_detect_text_readonly", lambda view: None)
    monkeypatch.setattr(face_detection, "landmarker_for", landmarker_for)
    faces = diagnosis.check_photo(clean_png)["defects"]["faces"]
    assert faces["sure"] is True
    assert faces["evidence"]["count"] == 0
    assert faces["evidence"]["source"] == source


def test_content_distinguishes_photo_illustration_film_and_monochrome(tmp_path):
    photo_res = diagnosis.check_photo(save(tmp_path / "photo.png", scene()))
    assert photo_res["defects"]["content"]["evidence"]["kind"] == "photo"
    assert photo_res["defects"]["content"]["evidence"]["monochrome"] is False

    # Digital sensor white noise stays `photo`, not `film`.
    digital_noisy = diagnosis.check_photo(save(tmp_path / "digital.png", noisy(scene(), 16)))
    assert digital_noisy["defects"]["content"]["evidence"]["kind"] == "photo"
    assert digital_noisy["defects"]["content"]["evidence"]["film_grain"] is False

    anime_res = diagnosis.check_photo(save(tmp_path / "anime.png", _anime_picture()))
    assert anime_res["defects"]["content"]["evidence"]["kind"] == "illustration"
    assert anime_res["defects"]["content"]["sure"] is True

    film_res = diagnosis.check_photo(save(tmp_path / "film.png", _film_picture()))
    assert film_res["defects"]["content"]["evidence"]["kind"] == "film"
    assert film_res["defects"]["content"]["evidence"]["film_grain"] is True
    assert film_res["defects"]["content"]["sure"] is True

    grey = Image.fromarray(scene()).convert("L").convert("RGB")
    bw_res = diagnosis.check_photo(save(tmp_path / "bw.png", np.asarray(grey)))
    assert bw_res["defects"]["content"]["evidence"]["monochrome"] is True
    assert bw_res["defects"]["content"]["evidence"]["tone"] == "bw"


def test_faded_colour_photo_is_not_classified_as_bw(tmp_path):
    """Faded colour photos and sepia-tinted scans must never read as neutral B/W for DDColor."""
    base = scene().astype(np.float32)
    luma = (0.299 * base[..., 0] + 0.587 * base[..., 1] + 0.114 * base[..., 2])[..., None]
    # Desaturate 70% toward grey and add a slight warm cast, like a faded colour print.
    faded = np.clip(0.30 * base + 0.70 * luma + np.array([6.0, 2.0, -5.0]), 0, 255).astype(np.uint8)
    faded_res = diagnosis.check_photo(save(tmp_path / "faded_colour.png", faded))
    assert faded_res["defects"]["content"]["evidence"]["monochrome"] is False
    assert faded_res["defects"]["content"]["evidence"]["tone"] == "colour"

    # Uniform warm sepia tint over greyscale stays "tinted", never "bw".
    sepia = np.clip(np.concatenate([luma + 10.0, luma + 3.0, luma - 8.0], axis=2), 0, 255).astype(
        np.uint8
    )
    sepia_res = diagnosis.check_photo(save(tmp_path / "sepia_scan.png", sepia))
    assert sepia_res["defects"]["content"]["evidence"]["tone"] == "tinted"


def test_blur_lowlight_and_halos_are_found_while_bokeh_is_protected(tmp_path):
    from PIL import ImageFilter

    sharp_pic = scene(900, 675)
    blurred_pic = np.asarray(Image.fromarray(sharp_pic).filter(ImageFilter.GaussianBlur(3.2)))
    blur_res = diagnosis.check_photo(save(tmp_path / "blur.png", blurred_pic))
    assert blur_res["defects"]["blur"]["level"] in ("clear", "strong")
    assert blur_res["defects"]["blur"]["sure"] is True

    # Portrait bokeh: sharp centre/lower-centre subject over a blurred background must not
    # recommend full-frame deblurring.
    bokeh = blurred_pic.copy()
    bokeh[160:640, 260:640] = sharp_pic[160:640, 260:640]
    bokeh_res = diagnosis.check_photo(save(tmp_path / "bokeh.png", bokeh))
    assert bokeh_res["defects"]["blur"]["level"] == "none"

    dark_pic = np.clip(np.rint(sharp_pic.astype(np.float32) * 0.22), 0, 255).astype(np.uint8)
    dark_res = diagnosis.check_photo(save(tmp_path / "dark.png", dark_pic))
    assert dark_res["defects"]["lowlight"]["level"] in ("clear", "strong")
    assert dark_res["defects"]["lowlight"]["sure"] is True

    smooth = np.asarray(Image.fromarray(sharp_pic).filter(ImageFilter.GaussianBlur(1.6))).astype(
        np.float32
    )
    halo_pic = np.clip(np.rint(sharp_pic.astype(np.float32) + 1.45 * (sharp_pic - smooth)), 0, 255)
    halo_res = diagnosis.check_photo(save(tmp_path / "halo.png", halo_pic.astype(np.uint8)))
    assert halo_res["defects"]["halos"]["level"] in ("clear", "strong")


def test_video_clips_are_checked_for_scale_scan_content_and_flicker(tmp_path):
    base = scene(480, 360)
    flicker_frames = []
    for idx in range(20):
        gain = 1.08 if idx % 2 == 0 else 0.92
        shifted = np.roll(base, idx * 2, axis=1)
        flicker_frames.append(
            np.clip(np.rint(shifted.astype(np.float32) * gain), 0, 255).astype(np.uint8)
        )
    clip = _write_mp4(tmp_path / "sd_flicker.mp4", flicker_frames, fps=24)
    res = diagnosis.check_photo(clip)
    assert set(res["defects"]) == set(diagnosis.VIDEO_DEFECT_KEYS)
    assert res["defects"]["upscale"]["evidence"]["recommended_scale"] == 4
    assert res["defects"]["scan"]["evidence"]["scan"] == "progressive"
    assert res["defects"]["flicker"]["level"] in ("clear", "strong")
    assert res["defects"]["faces"]["evidence"]["count"] == 0

    # Weave moving top and bottom fields into interlaced frames -> detected as interlaced old_video.
    interlaced_frames = []
    for idx in range(24):
        top = np.roll(base, idx * 8, axis=1)
        bot = np.roll(base, idx * 8 + 4, axis=1)
        woven = top.copy()
        woven[1::2] = bot[1::2]
        interlaced_frames.append(woven)
    interlaced_clip = _write_mp4(
        tmp_path / "interlaced.mpg", interlaced_frames, fps=30, interlaced=True
    )
    inter_res = diagnosis.check_photo(interlaced_clip)
    assert inter_res["defects"]["scan"]["evidence"]["scan"] == "interlaced"
    assert inter_res["defects"]["content"]["evidence"]["kind"] == "old_video"


def test_bw_content_fixture_sources_are_recorded():
    fixtures_dir = Path(__file__).parent / "fixtures" / "content_bw"
    sources = json.loads((fixtures_dir / "sources.json").read_text(encoding="utf-8"))
    assert {item["file"] for item in sources} == {p.name for p in fixtures_dir.glob("*.jpg")}
    for item in sources:
        assert item["licence"] in {"Public domain", "CC0"}
        assert item["commons_page"].startswith("https://commons.wikimedia.org/wiki/")
        assert item["image_url"].startswith("https://upload.wikimedia.org/")
        assert item["original_sha256"] and item["title"]


def test_antique_bw_portraits_read_as_photo_and_find_faces_while_bw_illustrations_stay_illustration(
    tmp_path, monkeypatch
):
    from localsr.core.model_catalog import ModelStore

    faces_dir = Path(__file__).parent / "fixtures" / "faces"
    bw_dir = Path(__file__).parent / "fixtures" / "content_bw"
    sources = json.loads((bw_dir / "sources.json").read_text(encoding="utf-8"))
    portraits = [faces_dir / "two_faces.jpg", faces_dir / "single_portrait.jpg"] + [
        bw_dir / item["file"] for item in sources if item["kind"] == "portrait"
    ]
    illustrations = [bw_dir / item["file"] for item in sources if item["kind"] == "illustration"]
    assert len(portraits) >= 6 and len(illustrations) >= 3

    # Verify with the Haar fallback (fresh install without face_landmarker.task downloaded).
    empty_store = ModelStore(tmp_path / "empty_models")
    monkeypatch.setattr(diagnosis, "_model_store", lambda: empty_store)
    for portrait in portraits:
        res = diagnosis.check_photo(portrait)
        content = res["defects"]["content"]
        faces = res["defects"]["faces"]
        assert content["evidence"]["kind"] == "photo", (portrait.name, content)
        assert content["sure"] is True, (portrait.name, content)
        assert faces["sure"] is True, (portrait.name, faces)
        expected_min = 2 if portrait.name == "two_faces.jpg" else 1
        assert faces["evidence"]["count"] >= expected_min, (portrait.name, faces)

    for illus in illustrations:
        res = diagnosis.check_photo(illus)
        content = res["defects"]["content"]
        assert content["evidence"]["kind"] == "illustration", (illus.name, content)
        assert content["sure"] is True, (illus.name, content)

    # Grayscale cel/line illustration also stays classified as illustration.
    anime_bw = np.asarray(Image.fromarray(_anime_picture()).convert("L").convert("RGB"))
    anime_bw_res = diagnosis.check_photo(save(tmp_path / "anime_bw.png", anime_bw))
    assert anime_bw_res["defects"]["content"]["evidence"]["kind"] == "illustration"
    assert anime_bw_res["defects"]["content"]["sure"] is True


def _halftone_screen_photo(
    base_rgb: np.ndarray, *, period: float, angle_deg: float, hex_grid: bool = False
) -> np.ndarray:
    """Apply a realistic 2-D print halftone dot screen to an RGB photo."""
    from PIL import ImageFilter

    luma = measures.luma_of(base_rgb).astype(np.float64)
    h, w = luma.shape
    y, x = np.mgrid[0:h, 0:w].astype(np.float64)
    th = np.deg2rad(angle_deg)
    if hex_grid:
        waves = sum(
            np.cos(
                2.0
                * np.pi
                * (x * np.cos(th + k * np.pi / 3.0) + y * np.sin(th + k * np.pi / 3.0))
                / period
            )
            for k in range(3)
        )
        screen = 128.0 + 80.0 * (waves / 3.0)
    else:
        u = x * np.cos(th) + y * np.sin(th)
        v = -x * np.sin(th) + y * np.cos(th)
        screen = 128.0 + 115.0 * 0.5 * (
            np.cos(2.0 * np.pi * u / period) + np.cos(2.0 * np.pi * v / period)
        )
    halftoned = (luma > screen).astype(np.uint8) * 255
    scanned = np.asarray(Image.fromarray(halftoned).filter(ImageFilter.GaussianBlur(0.65)))
    rng = np.random.default_rng(17)
    noisy_scan = np.clip(
        scanned.astype(np.float64) + rng.normal(0.0, 4.0, scanned.shape), 0, 255
    ).astype(np.uint8)
    return np.repeat(noisy_scan[..., None], 3, axis=2)


def test_blurred_clean_guide_photos_never_trigger_old_scan_while_real_halftone_prints_do(
    tmp_path,
):
    from PIL import ImageFilter

    fixtures_dir = Path(__file__).parent / "fixtures" / "photo_check"
    clean_files = [
        fixtures_dir / "face_kim_clean.jpg",
        fixtures_dir / "arch_speyer_clean.jpg",
        fixtures_dir / "fol_oak_clean.jpg",
    ]
    for src in clean_files:
        im = Image.open(src).convert("RGB")
        variants = {
            "clean": np.asarray(im),
            "blur_1.0": np.asarray(im.filter(ImageFilter.GaussianBlur(1.0))),
            "blur_2.0": np.asarray(im.filter(ImageFilter.GaussianBlur(2.0))),
            "bicubic_4x": np.asarray(
                im.resize((im.size[0] * 4, im.size[1] * 4), Image.Resampling.BICUBIC)
            ),
        }
        for label, arr in variants.items():
            res = diagnosis.check_photo(save(tmp_path / f"{src.stem}_{label}.png", arr))
            subkind = res["defects"]["content"]["evidence"]["subkind"]
            assert subkind != "old_scan", (src.name, label, res["defects"]["content"])

    # 1-D periodic stripes (tilted blinds / fluted columns) are not a 2-D halftone dot screen.
    y, x = np.mgrid[0:256, 0:256].astype(np.float64)
    u = x * np.cos(np.deg2rad(12.0)) + y * np.sin(np.deg2rad(12.0))
    stripes = np.clip(128.0 + 45.0 * np.cos(2.0 * np.pi * u / 5.0), 0, 255).astype(np.uint8)
    stripe_res = diagnosis.check_photo(
        save(tmp_path / "stripes.png", np.repeat(stripes[..., None], 3, axis=2))
    )
    assert stripe_res["defects"]["content"]["evidence"]["subkind"] != "old_scan"

    # Real 2-D halftone print screens (square 45 deg, 30 deg + JPEG, hexagonal) fire old_scan.
    base = np.asarray(
        Image.open(fixtures_dir / "face_kim_clean.jpg")
        .convert("RGB")
        .resize((384, 384), Image.Resampling.BICUBIC)
    )
    for tag, arr, save_opts in (
        ("square_45", _halftone_screen_photo(base, period=4.5, angle_deg=45.0), {}),
        (
            "square_30_jpg",
            _halftone_screen_photo(base, period=4.5, angle_deg=30.0),
            {"quality": 75},
        ),
        ("hex_15", _halftone_screen_photo(base, period=4.5, angle_deg=15.0, hex_grid=True), {}),
    ):
        ext = ".jpg" if "quality" in save_opts else ".png"
        ht_res = diagnosis.check_photo(save(tmp_path / f"ht_{tag}{ext}", arr, **save_opts))
        assert ht_res["defects"]["content"]["evidence"]["kind"] == "photo", (
            tag,
            ht_res["defects"]["content"],
        )
        assert ht_res["defects"]["content"]["evidence"]["subkind"] == "old_scan", (
            tag,
            ht_res["defects"]["content"],
        )


def test_site_noise_cat_and_shop_report_sensor_noise_and_not_blur(tmp_path):
    from PIL import ImageFilter

    fixtures_dir = Path(__file__).parent / "fixtures" / "photo_check"
    cat_path = fixtures_dir / "site_noise_cat.png"
    shop_path = fixtures_dir / "site_noise_shop.png"

    # Tiny zero-noise ONNX model simulating a network that misses gamma-amplified shadow noise.
    zero_weights = np.zeros((3, 2))
    model_path, sha256 = write_model(
        tmp_path / "zero_noise.onnx", tiny_onnx(zero_weights, log_variance=-5.0)
    )

    for label, path in (("cat", cat_path), ("shop", shop_path)):
        rules_res = diagnosis.check_photo(path)
        assert rules_res["defects"]["noise"]["level"] in ("slight", "clear", "strong"), (
            label,
            "rules",
            rules_res["defects"]["noise"],
        )
        assert rules_res["defects"]["noise"]["sure"] is True, (
            label,
            "rules",
            rules_res["defects"]["noise"],
        )
        assert rules_res["defects"]["blur"]["level"] == "none", (
            label,
            "rules",
            rules_res["defects"]["blur"],
        )
        assert rules_res["defects"]["content"]["evidence"]["subkind"] != "old_scan"

        with calibrated(sha256):
            hybrid_res = diagnosis.check_photo(path, model_path=model_path, model_sha256=sha256)
        assert hybrid_res["model_id"] == "zero_noise"
        assert hybrid_res["defects"]["noise"]["level"] in ("slight", "clear", "strong"), (
            label,
            "hybrid",
            hybrid_res["defects"]["noise"],
        )
        assert hybrid_res["defects"]["noise"]["sure"] is True, (
            label,
            "hybrid",
            hybrid_res["defects"]["noise"],
        )
        assert hybrid_res["defects"]["blur"]["level"] == "none", (
            label,
            "hybrid",
            hybrid_res["defects"]["blur"],
        )

    # Sharp photo with strong digital noise must not be misread as blur, while genuinely blurred
    # noisy photos still report blur.
    sharp_noisy = diagnosis.check_photo(save(tmp_path / "sharp_noisy.png", noisy(scene(), 12)))
    assert sharp_noisy["defects"]["noise"]["level"] in ("clear", "strong")
    assert sharp_noisy["defects"]["noise"]["sure"] is True
    assert sharp_noisy["defects"]["blur"]["level"] == "none"

    blurred_noisy_arr = noisy(
        np.asarray(Image.fromarray(scene()).filter(ImageFilter.GaussianBlur(3.2))), 8
    )
    blurred_noisy = diagnosis.check_photo(save(tmp_path / "blurred_noisy.png", blurred_noisy_arr))
    assert blurred_noisy["defects"]["blur"]["level"] in ("clear", "strong")


def test_pixel_scale_fabric_in_shadows_is_not_a_sure_noise_finding(tmp_path):
    """A clean madras fabric (ladder fabric-madras, fit split) has a weave at pixel scale in its
    dark checks. The shadow-noise path read it as about 20 levels of sensor noise, past the end of
    the calibrated noise curve, and turned it into a sure strong noise finding; real shadow noise
    (site_noise cat and shop, 6 to 8 levels) must still be found. The check is the one with a
    network: the rules alone also read this crop as noise (texture ratio 0.21), a known limit of
    candidate R, which is only the fallback."""
    path = Path(__file__).parent / "fixtures" / "photo_check" / "fabric_madras_clean.png"
    # A network that reads no noise, as v7 does on this fabric: only the shadow path can add one.
    model_path, sha256 = write_model(
        tmp_path / "zero_noise.onnx", tiny_onnx(np.zeros((3, 2)), log_variance=-5.0)
    )
    with calibrated(sha256):
        hybrid = diagnosis.check_photo(path, model_path=model_path, model_sha256=sha256)
    assert hybrid["model_id"] == "zero_noise"
    hybrid_noise = hybrid["defects"]["noise"]
    assert not (hybrid_noise["sure"] and hybrid_noise["level"] != "none"), hybrid_noise
