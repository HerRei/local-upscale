"""DNG output: a Linear DNG in the camera colours of a RAW photo, so a RAW editor keeps editing."""

from __future__ import annotations

import base64
import io
import json
import math
import shutil
import subprocess
import threading
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
import tifffile
from PIL import Image

pytest.importorskip("rawpy")
import rawpy  # noqa: E402

from localsr.core import dng_writer  # noqa: E402
from localsr.core.dng_output import dng_metadata, write_raw_dng  # noqa: E402
from localsr.core.dng_writer import DngMetadata, write_linear_dng  # noqa: E402
from localsr.core.image_io import (  # noqa: E402
    ImageManager,
    require_output_bit_depth,
    require_output_format,
)
from localsr.core.output_writer import OutputWriter  # noqa: E402
from localsr.core.raw_colour import (  # noqa: E402
    RawColourError,
    measure_raw_colour,
)
from localsr.core.raw_metadata import RawMetadata, exif_date, read_raw_metadata  # noqa: E402
from localsr.worker.request_validation import InvalidRequest, validate_image_job  # noqa: E402

# DNG tags, by number.
TAG_DNG_VERSION, TAG_BACKWARD, TAG_MODEL = 50706, 50707, 50708
TAG_COLOUR_MATRIX, TAG_NEUTRAL, TAG_BASELINE_EXPOSURE, TAG_ILLUMINANT = 50721, 50728, 50730, 50778
TAG_WHITE_LEVEL, TAG_BLACK_LEVEL, TAG_CROP_SIZE = 50717, 50714, 50720
LINEAR_RAW = 34892


def encode_gamma(linear):
    """LibRaw's default curve (gamma 2.222, toe slope 4.5, i.e. BT.709), written out here."""
    linear = np.clip(linear, 0.0, 1.0)
    return np.where(linear <= 0.018, 4.5 * linear, 1.099 * linear**0.45 - 0.099)


def _rational(values):
    return tuple(v for x in values for v in (int(round(x * 10000)), 10000))


def make_bayer_dng(
    path: Path, *, width=512, height=384, with_tags=True, orientation: int | None = None
) -> Path:
    """A small RGGB camera RAW in DNG form: a colourful scene with a gradient and some noise."""
    rng = np.random.default_rng(7)
    yy, xx = np.mgrid[0:height, 0:width].astype(np.float64)
    red = 0.25 + 0.5 * xx / width
    green = 0.35 + 0.4 * yy / height
    blue = 0.55 - 0.3 * xx / width + 0.1 * np.sin(yy / 20.0)
    scene = np.stack([red, green, blue], -1)
    mosaic = np.empty((height, width))
    mosaic[0::2, 0::2] = scene[0::2, 0::2, 0]
    mosaic[0::2, 1::2] = scene[0::2, 1::2, 1]
    mosaic[1::2, 0::2] = scene[1::2, 0::2, 1]
    mosaic[1::2, 1::2] = scene[1::2, 1::2, 2]
    # Dark-ish exposure, so LibRaw's automatic brightness has something to do.
    values = 64 + mosaic * 0.2 * (4095 - 64) + rng.normal(0, 3, mosaic.shape)
    mosaic = np.clip(values, 64, 4095).astype(np.uint16)
    extra = [
        (271, "s", 0, "Testcam", True),
        (272, "s", 0, "Testcam One", True),
        (306, "s", 0, "2024:05:06 07:08:09", True),
        (315, "s", 0, "A. Photographer", True),
        (33432, "s", 0, "(c) A. Photographer", True),
        (50706, "B", 4, (1, 4, 0, 0), True),
        (50707, "B", 4, (1, 1, 0, 0), True),
        (50708, "s", 0, "Testcam One", True),
        (33421, "H", 2, (2, 2), True),
        (33422, "B", 4, (0, 1, 1, 2), True),
        (50710, "B", 3, (0, 1, 2), True),
        (50711, "H", 1, 1, True),
        (50714, "H", 1, 64, True),
        (50717, "H", 1, 4095, True),
        (
            50721,
            10,
            9,
            _rational([0.8, -0.2, -0.05, -0.3, 1.1, 0.15, -0.05, 0.1, 0.65]),
            True,
        ),
        (50728, 5, 3, _rational([0.5, 1.0, 0.6]), True),
        (50778, "H", 1, 21, True),
    ]
    if orientation is not None:
        extra.append((274, "H", 1, orientation, True))
    tifffile.imwrite(
        path, mosaic, photometric=32803, extratags=extra if with_tags else None, compression=None
    )
    return path


@pytest.fixture(scope="module")
def raw_photo(tmp_path_factory) -> Path:
    return make_bayer_dng(tmp_path_factory.mktemp("raw") / "photo.dng")


@pytest.fixture(scope="module")
def developed(raw_photo):
    """What LocalSR makes of the RAW photo: the 16-bit picture (as the pipeline holds it)."""
    manager = ImageManager()
    loaded = manager.load(str(raw_photo), bit_depth=16)
    tensor = loaded["tensor"].clamp(0, 1)
    pixels = np.rint(tensor.numpy() * 65535).astype(np.uint16)  # (3, H, W)
    return loaded, pixels


def _tag(page, code):
    return page.tags[code].value


def test_the_photo_is_a_linear_dng_in_a_subifd_with_a_small_preview_in_ifd0(
    raw_photo, developed, tmp_path
):
    _loaded, pixels = developed
    picture = np.ascontiguousarray(pixels.transpose(1, 2, 0))
    out = tmp_path / "out.dng"
    write_linear_dng(
        out, picture, measure_raw_colour(raw_photo), DngMetadata(make="Testcam", model="One")
    )
    with tifffile.TiffFile(out) as tf:
        ifd0 = tf.pages[0]
        assert ifd0.dtype == np.uint8 and ifd0.shape[2] == 3 and max(ifd0.shape) == 256
        assert len(ifd0.subifds) == 1
        photo = ifd0.pages[0]
        assert photo.photometric == LINEAR_RAW
        assert photo.dtype == np.uint16 and photo.samplesperpixel == 3
        assert photo.shape == picture.shape
        # Every pixel is there, in the camera's values (not the picture's).
        values = photo.asarray()
        assert values.shape == picture.shape and 0 < values.max() <= 65535


def test_tag_set(raw_photo, developed, tmp_path):
    """The tags a RAW editor needs, with the values the file's own colour measurement gives."""
    _loaded, pixels = developed
    picture = np.ascontiguousarray(pixels.transpose(1, 2, 0))
    colour = measure_raw_colour(raw_photo)
    out = tmp_path / "out.dng"
    write_linear_dng(out, picture, colour, DngMetadata(make="Testcam", model="Testcam One"))
    height, width = picture.shape[:2]
    exiftool = shutil.which("exiftool")
    if exiftool:
        check = subprocess.run(
            [exiftool, "-validate", "-warning", "-json", str(out)],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        assert json.loads(check)[0]["Validate"] == "OK"
        assert "Warning" not in json.loads(check)[0]
        data = json.loads(
            subprocess.run(
                [exiftool, "-a", "-G1", "-json", str(out)],
                capture_output=True,
                text=True,
                check=True,
            ).stdout
        )[0]
        assert data["IFD0:DNGVersion"] == "1.4.0.0"
        assert data["IFD0:DNGBackwardVersion"] == "1.1.0.0"
        assert data["IFD0:UniqueCameraModel"] == "Testcam One (LocalSR)"
        assert data["IFD0:CalibrationIlluminant1"] == "D65"
        assert data["SubIFD:PhotometricInterpretation"] == "Linear Raw"
        assert data["SubIFD:BitsPerSample"] == "16 16 16"
        assert data["SubIFD:Compression"] == "Uncompressed"
        assert data["SubIFD:ImageWidth"] == width and data["SubIFD:ImageHeight"] == height
        assert data["SubIFD:WhiteLevel"] == "65535 65535 65535"
        assert data["SubIFD:BlackLevel"] == "0 0 0"
        assert data["SubIFD:DefaultCropSize"] == f"{width} {height}"
        assert data["IFD0:Orientation"] == "Horizontal (normal)"
        assert math.isclose(
            data["IFD0:BaselineExposure"], math.log2(colour.exposure_scale), abs_tol=1e-4
        )
        matrix = [float(v) for v in str(data["IFD0:ColorMatrix1"]).split()]
        assert np.allclose(matrix, colour.color_matrix.reshape(-1), atol=1e-4)
        neutral = [float(v) for v in str(data["IFD0:AsShotNeutral"]).split()]
        assert np.allclose(neutral, colour.as_shot_neutral, atol=1e-4)
    # The same, read by tifffile, which does not share exiftool's code.
    with tifffile.TiffFile(out) as tf:
        ifd0 = tf.pages[0]
        assert tuple(_tag(ifd0, TAG_DNG_VERSION)) == (1, 4, 0, 0)
        assert tuple(_tag(ifd0, TAG_BACKWARD)) == (1, 1, 0, 0)
        assert _tag(ifd0, TAG_MODEL).startswith("Testcam One")
        assert len(_tag(ifd0, TAG_COLOUR_MATRIX)) == 9 * 2  # numerator and denominator
        assert len(_tag(ifd0, TAG_NEUTRAL)) == 3 * 2
        assert _tag(ifd0, TAG_ILLUMINANT) == 21
        assert _tag(ifd0, 50730) is not None


def test_a_libraw_development_of_the_dng_matches_the_picture(raw_photo, developed, tmp_path):
    """Round trip: the picture, as a DNG, developed again by LibRaw (as LocalSR develops a
    RAW photo), is the picture, to well below what the eye sees; and an editor that applies the
    baseline exposure to the unbrightened linear data gets the same brightness."""
    _loaded, pixels = developed
    picture = np.ascontiguousarray(pixels.transpose(1, 2, 0))
    colour = measure_raw_colour(raw_photo)
    out = tmp_path / "out.dng"
    write_linear_dng(out, picture, colour, DngMetadata(make="Testcam", model="Testcam One"))
    with rawpy.imread(str(out)) as raw:
        assert raw.sizes.width == picture.shape[1] and raw.sizes.height == picture.shape[0]
        assert raw.num_colors == 3
        linear = raw.postprocess(
            use_camera_wb=True, output_bps=16, gamma=(1, 1), no_auto_bright=True
        )
        default = raw.postprocess(use_camera_wb=True, output_bps=16)
    # Honouring BaselineExposure: linear data times 2**baseline, then the picture's curve.
    brightened = encode_gamma(np.clip(linear / 65535.0 * colour.exposure_scale, 0, 1))
    wanted = picture.astype(np.float64) / 65535.0
    assert np.abs(brightened - wanted).mean() < 0.002
    # LibRaw's own automatic brightness lands on the same picture.
    assert np.abs(default.astype(np.float64) / 65535.0 - wanted).mean() < 0.003


def test_camera_colours_and_white_balance_survive(raw_photo, developed, tmp_path):
    """The camera's matrix and white balance are the DNG's: a neutral under the as-shot
    white balance comes back neutral, and a different white balance moves the colours."""
    _loaded, pixels = developed
    picture = np.ascontiguousarray(pixels.transpose(1, 2, 0))
    colour = measure_raw_colour(raw_photo)
    out = tmp_path / "out.dng"
    write_linear_dng(out, picture, colour, DngMetadata(make="Testcam", model="Testcam One"))
    with rawpy.imread(str(out)) as raw:
        balance = np.asarray(raw.camera_whitebalance[:3])
        # AsShotNeutral is 1 / the white balance multipliers (green = 1).
        assert np.allclose(
            balance / balance[1], 1.0 / np.asarray(colour.as_shot_neutral), atol=2e-3
        )
        as_shot = raw.postprocess(use_camera_wb=True, output_bps=16, no_auto_bright=True)
        daylight = raw.postprocess(
            use_camera_wb=False, user_wb=[1.0, 1.0, 1.0, 1.0], output_bps=16, no_auto_bright=True
        )
    assert np.abs(as_shot.astype(float) - daylight.astype(float)).mean() > 500


def test_measured_colour_matches_a_hand_calculation(raw_photo):
    colour = measure_raw_colour(raw_photo)
    # The fit is a matrix with the white balance in it: the camera's response to a white scene
    # (the as-shot neutral) comes out as white.
    assert np.allclose(colour.to_srgb @ np.asarray(colour.as_shot_neutral), 1.0, atol=0.02)
    # The synthetic camera has no matrix LibRaw knows; its colours are the picture's own.
    assert colour.exposure_scale > 1.0
    assert abs(float(np.linalg.det(colour.to_srgb))) > 0.1


def test_the_metadata_follows_the_preserve_setting():
    source = RawMetadata(
        make="Testcam",
        model="One",
        lens_model="L",
        date_time="2024:05:06 07:08:09",
        artist="Someone",
        copyright="(c)",
        iso=200,
        exposure_time=0.01,
        f_number=2.8,
        focal_length=35.0,
    )
    kept = dng_metadata(source, {306: "2024:01:02 03:04:05", 315: "Other"}, preserve_metadata=True)
    assert (kept.date_time, kept.artist, kept.copyright) == ("2024:01:02 03:04:05", "Other", "(c)")
    assert (kept.iso, kept.lens_model, kept.make, kept.model) == (200, "L", "Testcam", "One")
    bare = dng_metadata(source, {306: "x"}, preserve_metadata=False)
    # The camera model stays (it names the colour profile); nothing personal does.
    assert (bare.make, bare.model) == ("Testcam", "One")
    assert not (bare.date_time or bare.artist or bare.copyright or bare.lens_model or bare.iso)


def test_metadata_reaches_the_file(raw_photo, developed, tmp_path):
    loaded, pixels = developed
    manager = ImageManager()
    writer = OutputWriter(pixels.shape, dtype=np.uint16, temporary_directory=tmp_path)
    try:
        writer.mmap[:] = pixels
        out = tmp_path / "saved.dng"
        manager.save(
            writer,
            str(out),
            format="dng",
            preserve_metadata=True,
            icc_profile=loaded["icc_profile"],
            safe_exif=loaded["safe_exif"],
            scale=1,
            output_bit_depth=16,
            raw_source=str(raw_photo),
        )
    finally:
        writer.cleanup()
    with tifffile.TiffFile(out) as tf:
        ifd0 = tf.pages[0]
        assert _tag(ifd0, 271) == "Testcam"
        assert _tag(ifd0, 272) == "Testcam One"
        assert _tag(ifd0, 315) == "A. Photographer"
        assert _tag(ifd0, 33432) == "(c) A. Photographer"
        assert _tag(ifd0, 306) == "2024:05:06 07:08:09"
    exiftool = shutil.which("exiftool")
    if exiftool:
        data = json.loads(
            subprocess.run(
                [exiftool, "-json", "-G1", "-a", str(out)],
                capture_output=True,
                text=True,
                check=True,
            ).stdout
        )[0]
        assert data["ExifIFD:DateTimeOriginal"] == "2024:05:06 07:08:09"


def _exiftool_json(path, *args):
    return json.loads(
        subprocess.run(
            [shutil.which("exiftool"), "-json", "-charset", "utf8", *args, str(path)],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
    )[0]


def test_text_that_is_not_ascii_stays_valid_in_the_tiff_tags_and_whole_in_xmp(
    raw_photo, developed, tmp_path
):
    """Exif ASCII tags hold 7-bit characters: they get a plain form (a copyright sign as "(c)",
    no accents), and the whole text is in the XMP packet, where readers look first."""
    _loaded, pixels = developed
    picture = np.ascontiguousarray(pixels.transpose(1, 2, 0))
    out = tmp_path / "out.dng"
    meta = DngMetadata(
        make="Testcam",
        model="Testcam One",
        artist="Jürgen Müller & Zoë <Ørsted>",
        copyright="© 2026 Jürgen Müller",
        lens_model="Objektiv für 35 mm – Æ",
    )
    write_linear_dng(out, picture, measure_raw_colour(raw_photo), meta)
    with tifffile.TiffFile(out) as tf:
        ifd0 = tf.pages[0]
        assert _tag(ifd0, 315) == "Jurgen Muller & Zoe <Orsted>"
        assert _tag(ifd0, 33432) == "(c) 2026 Jurgen Muller"
        xmp = bytes(ifd0.tags[700].value).decode("utf-8")
        assert "Jürgen Müller &amp; Zoë &lt;Ørsted&gt;" in xmp and "©" in xmp
    if shutil.which("exiftool"):
        data = _exiftool_json(out, "-a", "-G1")
        assert data["IFD0:Artist"] == "Jurgen Muller & Zoe <Orsted>"
        assert data["IFD0:Copyright"] == "(c) 2026 Jurgen Muller"
        assert data["XMP-dc:Creator"] == "Jürgen Müller & Zoë <Ørsted>"
        assert data["XMP-dc:Rights"] == "© 2026 Jürgen Müller"
        assert data["XMP-aux:Lens"] == "Objektiv für 35 mm – Æ"
        assert data["ExifIFD:LensModel"] == "Objektiv fur 35 mm - AE"
        check = _exiftool_json(out, "-validate", "-warning")
        assert check["Validate"] == "OK" and "Warning" not in check


def test_plain_ascii_text_needs_no_xmp(raw_photo, developed, tmp_path):
    _loaded, pixels = developed
    picture = np.ascontiguousarray(pixels.transpose(1, 2, 0))
    out = tmp_path / "out.dng"
    write_linear_dng(
        out, picture, measure_raw_colour(raw_photo), DngMetadata(artist="A. B.", copyright="(c) A")
    )
    with tifffile.TiffFile(out) as tf:
        assert 700 not in tf.pages[0].tags


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("2026:05:01 07:08:09", "2026:05:01 07:08:09"),
        ("2026-05-01 07:08:09", "2026:05:01 07:08:09"),
        ("2026-05-01T07:08:09", "2026:05:01 07:08:09"),
        ("2026:05:01 07:08:09\x00", "2026:05:01 07:08:09"),
        (b"2026:05:01 07:08:09\x00", "2026:05:01 07:08:09"),
        ("2026-05-01", ""),
        ("garbage", ""),
        ("", ""),
        (None, ""),
        ("2026:13:45 07:08:09", ""),
        ("2026:02:30 07:08:09", ""),
        ("2026:05:01 25:00:00", ""),
        ("0000:00:00 00:00:00", ""),
        ("    :  :     :  :  ", ""),
    ],
)
def test_a_date_is_an_exif_date_or_nothing(value, expected):
    assert exif_date(value) == expected


def test_a_malformed_date_is_dropped_from_the_dng_and_the_exif_is_still_valid(
    raw_photo, developed, tmp_path
):
    source = RawMetadata(make="Testcam", model="One", date_time="")
    for bad in ("2026-05-01", "garbage", "2026:13:45 07:08:09"):
        assert dng_metadata(source, {306: bad}, preserve_metadata=True).date_time == ""
    assert (
        dng_metadata(source, {306: "2026-05-01T07:08:09"}, preserve_metadata=True).date_time
        == "2026:05:01 07:08:09"
    )
    # A bad date in the photo's EXIF falls back to the date LibRaw read.
    good = RawMetadata(date_time="2024:05:06 07:08:09")
    assert (
        dng_metadata(good, {306: "garbage"}, preserve_metadata=True).date_time
        == "2024:05:06 07:08:09"
    )
    loaded, pixels = developed
    manager = ImageManager()
    writer = OutputWriter(pixels.shape, dtype=np.uint16, temporary_directory=tmp_path)
    try:
        writer.mmap[:] = pixels
        out = tmp_path / "saved.dng"
        manager.save(
            writer,
            str(out),
            format="dng",
            preserve_metadata=True,
            icc_profile=loaded["icc_profile"],
            safe_exif={306: "2026-05-01"},
            scale=1,
            output_bit_depth=16,
            raw_source=str(raw_photo),
        )
    finally:
        writer.cleanup()
    if shutil.which("exiftool"):
        check = _exiftool_json(out, "-validate", "-warning")
        assert check["Validate"] == "OK" and "Warning" not in check
        # The photo's own LibRaw date (the synthetic file's tag) is what the file carries.
        assert _exiftool_json(out, "-a", "-G1")["ExifIFD:DateTimeOriginal"] == "2024:05:06 07:08:09"


def test_a_raw_with_a_bad_date_tag_has_no_date(tmp_path, monkeypatch):
    path = tmp_path / "x.ARW"
    path.write_bytes(b"x")
    fake = FakeRaw(stamp=datetime(1970, 1, 1), thumbnail=_preview_jpeg(**{"306": "garbage"}))
    monkeypatch.setattr(rawpy, "imread", lambda _path: fake)
    assert read_raw_metadata(path).date_time == ""


def test_a_photo_the_camera_turned_to_portrait_is_saved_upright(tmp_path):
    """A landscape sensor with EXIF Orientation "turn 90 degrees" is developed upright by
    LibRaw; its DNG holds the upright picture (taller than wide), says "normal" orientation,
    and develops back to the same picture."""
    source = make_bayer_dng(tmp_path / "turned.dng", width=512, height=384, orientation=6)
    manager = ImageManager()
    loaded = manager.load(str(source), bit_depth=16)
    tensor = loaded["tensor"].clamp(0, 1)
    assert tensor.shape[1] > tensor.shape[2]  # (3, H, W): upright is portrait
    pixels = np.rint(tensor.numpy() * 65535).astype(np.uint16)
    writer = OutputWriter(pixels.shape, dtype=np.uint16, temporary_directory=tmp_path)
    try:
        writer.mmap[:] = pixels
        out = tmp_path / "saved.dng"
        manager.save(
            writer,
            str(out),
            format="dng",
            preserve_metadata=True,
            icc_profile=loaded["icc_profile"],
            safe_exif=loaded["safe_exif"],
            scale=1,
            output_bit_depth=16,
            raw_source=str(source),
        )
    finally:
        writer.cleanup()
    height, width = pixels.shape[1:]
    with tifffile.TiffFile(out) as tf:
        ifd0 = tf.pages[0]
        assert _tag(ifd0, 274) == 1
        photo = ifd0.pages[0]
        assert photo.shape == (height, width, 3) and height > width
        assert tuple(photo.tags[50720].value) == (width, height)  # whole picture, no crop
    with rawpy.imread(str(out)) as raw:
        assert (raw.sizes.width, raw.sizes.height) == (width, height) and raw.sizes.flip == 0
        again = raw.postprocess(use_camera_wb=True, output_bps=16)
    wanted = pixels.transpose(1, 2, 0).astype(np.float64) / 65535.0
    assert np.abs(again.astype(np.float64) / 65535.0 - wanted).mean() < 0.003
    if shutil.which("exiftool"):
        check = _exiftool_json(out, "-validate", "-warning")
        assert check["Validate"] == "OK" and "Warning" not in check


def test_without_preserved_metadata_the_file_has_no_author_or_date(raw_photo, developed, tmp_path):
    loaded, pixels = developed
    manager = ImageManager()
    writer = OutputWriter(pixels.shape, dtype=np.uint16, temporary_directory=tmp_path)
    try:
        writer.mmap[:] = pixels
        out = tmp_path / "saved.dng"
        manager.save(
            writer,
            str(out),
            format="dng",
            preserve_metadata=False,
            safe_exif=loaded["safe_exif"],
            scale=1,
            output_bit_depth=16,
            raw_source=str(raw_photo),
        )
    finally:
        writer.cleanup()
    with tifffile.TiffFile(out) as tf:
        tags = tf.pages[0].tags
        assert 315 not in tags and 33432 not in tags and 306 not in tags
        assert _tag(tf.pages[0], 272) == "Testcam One"


def test_the_pipeline_scale_is_applied_before_the_dng_is_made(raw_photo, developed, tmp_path):
    loaded, pixels = developed
    manager = ImageManager()
    writer = OutputWriter(pixels.shape, dtype=np.uint16, temporary_directory=tmp_path)
    try:
        writer.mmap[:] = pixels
        out = tmp_path / "half.dng"
        manager.save(
            writer,
            str(out),
            format="dng",
            safe_exif=loaded["safe_exif"],
            scale=2,
            output_scale=1,
            output_bit_depth=16,
            raw_source=str(raw_photo),
        )
    finally:
        writer.cleanup()
    with rawpy.imread(str(out)) as raw:
        assert (raw.sizes.width, raw.sizes.height) == (pixels.shape[2] // 2, pixels.shape[1] // 2)


def test_a_target_size_is_the_size_of_the_dng(raw_photo, developed, tmp_path):
    loaded, pixels = developed
    height, width = pixels.shape[1:]
    target = (width // 2, height // 2 + 1)
    manager = ImageManager()
    writer = OutputWriter(pixels.shape, dtype=np.uint16, temporary_directory=tmp_path)
    try:
        writer.mmap[:] = pixels
        out = tmp_path / "target.dng"
        manager.save(
            writer,
            str(out),
            format="dng",
            safe_exif=loaded["safe_exif"],
            scale=2,
            output_scale=2,
            output_bit_depth=16,
            raw_source=str(raw_photo),
            target_pixels=target,
        )
    finally:
        writer.cleanup()
    with rawpy.imread(str(out)) as raw:
        assert (raw.sizes.width, raw.sizes.height) == target


def _plenty_of_memory(monkeypatch):
    """The save-memory guard (core/disk_space.py) is its own test; here only the DNG limit."""
    import types

    import psutil

    monkeypatch.setattr(
        psutil, "virtual_memory", lambda: types.SimpleNamespace(total=1024 * 1024**3)
    )


def test_a_dng_beyond_its_limit_at_the_target_size_is_refused_before_inference(
    tmp_path, monkeypatch
):
    from localsr.core.disk_space import require_image_room

    _plenty_of_memory(monkeypatch)
    data = {
        "output_format": "dng",
        "output_bit_depth": 16,
        "output_scale": 4,
        "output_path": str(tmp_path / "a.dng"),
    }
    # The target size is the size saved: 4000 x 3000 fits, 30000 x 25000 (750 MP) does not.
    require_image_room({**data, "target_pixels": [4000, 3000]}, 9000, 6000, 4)
    with pytest.raises(ValueError, match="too large for a DNG"):
        require_image_room({**data, "target_pixels": [30000, 25000]}, 9000, 6000, 4)


# -- refusals --------------------------------------------------------------------------------


def test_dng_output_is_always_16_bit():
    with pytest.raises(ValueError, match="always 16-bit"):
        require_output_bit_depth("dng", 8)
    require_output_bit_depth("dng", 16)
    require_output_format("dng", 16)
    with pytest.raises(ValueError, match="only supported for PNG and TIFF"):
        require_output_bit_depth("jpg", 16)


def test_a_photo_that_is_not_a_camera_raw_cannot_be_saved_as_dng(tmp_path):
    manager = ImageManager()
    writer = OutputWriter((3, 8, 8), dtype=np.uint16, temporary_directory=tmp_path)
    try:
        for source in (tmp_path / "photo.jpg", None):
            with pytest.raises(ValueError, match="camera RAW"):
                manager.save(
                    writer,
                    str(tmp_path / "x.dng"),
                    format="dng",
                    scale=1,
                    output_bit_depth=16,
                    raw_source=None if source is None else str(source),
                )
    finally:
        writer.cleanup()
    assert not (tmp_path / "x.dng").exists()


def test_a_cut_out_cannot_be_saved_as_dng(raw_photo, tmp_path):
    manager = ImageManager()
    manager.alpha_channel = Image.new("L", (8, 8), 255)
    writer = OutputWriter((3, 8, 8), dtype=np.uint16, temporary_directory=tmp_path)
    try:
        with pytest.raises(ValueError, match="cannot hold transparency"):
            manager.save(
                writer,
                str(tmp_path / "x.dng"),
                format="dng",
                scale=1,
                output_bit_depth=16,
                raw_source=str(raw_photo),
            )
    finally:
        writer.cleanup()


def _job(**changes):
    job = {
        "job_id": "j",
        "image_path": "/photos/a.nef",
        "model_path": "/m.pth",
        "output_path": "/out/a.dng",
        "output_format": "dng",
        "device": "cpu",
        "tile_size": 256,
        "halo": 16,
        "precision": "fp32",
        "jpeg_quality": 90,
        "preserve_metadata": True,
        "safe_memory": True,
        "output_bit_depth": 16,
    }
    job.update(changes)
    return job


def test_the_worker_refuses_a_dng_for_a_photo_that_is_not_a_camera_raw():
    validate_image_job(_job())
    validate_image_job(_job(image_path="/photos/a.DNG"))
    with pytest.raises(InvalidRequest, match="camera RAW"):
        validate_image_job(_job(image_path="/photos/a.jpg"))
    with pytest.raises(InvalidRequest, match="always 16-bit"):
        validate_image_job(_job(output_bit_depth=8))
    with pytest.raises(InvalidRequest, match="always 16-bit"):
        job = _job()
        del job["output_bit_depth"]
        validate_image_job(job)


def _flat_raw(path: Path) -> Path:
    """A camera RAW with one value everywhere: nothing to measure the colours from."""
    mosaic = np.full((48, 64), 64, dtype=np.uint16)
    extra = [
        (50706, "B", 4, (1, 4, 0, 0), True),
        (33421, "H", 2, (2, 2), True),
        (33422, "B", 4, (0, 1, 1, 2), True),
        (50710, "B", 3, (0, 1, 2), True),
        (50711, "H", 1, 1, True),
        (50714, "H", 1, 64, True),
        (50717, "H", 1, 4095, True),
        (50721, 10, 9, _rational([0.8, -0.2, -0.05, -0.3, 1.1, 0.15, -0.05, 0.1, 0.65]), True),
        (50728, 5, 3, _rational([0.5, 1.0, 0.6]), True),
    ]
    tifffile.imwrite(path, mosaic, photometric=32803, extratags=extra, compression=None)
    return path


def test_a_photo_with_too_few_midtones_is_refused_with_a_sentence(tmp_path):
    flat = _flat_raw(tmp_path / "flat.dng")
    with pytest.raises(RawColourError, match="too few"):
        measure_raw_colour(flat)
    with pytest.raises(ValueError, match="too few"):
        write_raw_dng(
            tmp_path / "x.dng",
            np.zeros((48, 64, 3), np.uint16),
            flat,
            safe_exif=None,
            preserve_metadata=True,
        )


# -- the container ----------------------------------------------------------------------------


def test_cancel_stops_the_write(raw_photo, developed, tmp_path):
    _loaded, pixels = developed
    picture = np.ascontiguousarray(pixels.transpose(1, 2, 0))
    colour = measure_raw_colour(raw_photo)
    stop = threading.Event()
    stop.set()
    with pytest.raises(InterruptedError):
        write_linear_dng(tmp_path / "x.dng", picture, colour, DngMetadata(), cancel_event=stop)


def test_a_photo_beyond_what_a_dng_holds_is_refused_before_any_inference(
    raw_photo, developed, tmp_path, monkeypatch
):
    from localsr.core.disk_space import require_image_room

    _plenty_of_memory(monkeypatch)
    # 24 megapixels at 4x is 384 megapixels: fine. 54 megapixels at 4x (864) would not fit.
    data = {"output_format": "dng", "output_bit_depth": 16, "output_scale": 4}
    require_image_room({**data, "output_path": str(tmp_path / "a.dng")}, 6000, 4000, 4)
    with pytest.raises(ValueError, match="too large for a DNG"):
        require_image_room({**data, "output_path": str(tmp_path / "a.dng")}, 9000, 6000, 4)
    # The photo is only the size it is saved at.
    require_image_room(
        {**data, "output_scale": 1, "output_path": str(tmp_path / "a.dng")}, 9000, 6000, 4
    )
    # And the writer itself refuses one, with the same sentence.
    _loaded, pixels = developed
    picture = np.ascontiguousarray(pixels.transpose(1, 2, 0))
    monkeypatch.setattr(dng_writer, "MAX_PIXELS", 100)
    with pytest.raises(dng_writer.DngWriteError, match="too large for a DNG"):
        write_linear_dng(tmp_path / "x.dng", picture, measure_raw_colour(raw_photo), DngMetadata())


def test_the_exposure_and_lens_are_written_to_the_exif_ifd(raw_photo, developed, tmp_path):
    _loaded, pixels = developed
    picture = np.ascontiguousarray(pixels.transpose(1, 2, 0))
    out = tmp_path / "out.dng"
    metadata = DngMetadata(
        make="Canon",
        model="EOS R50",
        lens_model="EF-S18-55mm",
        date_time="2023:06:22 09:21:46",
        iso=32000,
        exposure_time=1 / 8000,
        f_number=22.0,
        focal_length=18.0,
    )
    write_linear_dng(out, picture, measure_raw_colour(raw_photo), metadata)
    exiftool = shutil.which("exiftool")
    if not exiftool:
        pytest.skip("exiftool is not installed")
    data = json.loads(
        subprocess.run(
            [exiftool, "-json", "-G1", "-a", "-n", str(out)],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
    )[0]
    assert data["ExifIFD:ISO"] == 32000 and data["ExifIFD:FNumber"] == 22.0
    assert data["ExifIFD:ExposureTime"] == pytest.approx(1 / 8000)
    assert data["ExifIFD:FocalLength"] == 18.0 and data["ExifIFD:LensModel"] == "EF-S18-55mm"
    assert data["IFD0:UniqueCameraModel"].startswith(
        "Canon EOS R50"
    )  # the fit has no camera matrix here
    assert data["IFD0:Make"] == "Canon"


def test_the_preview_is_a_small_picture_of_the_photo(raw_photo, developed, tmp_path):
    _loaded, pixels = developed
    picture = np.ascontiguousarray(pixels.transpose(1, 2, 0))
    colour = measure_raw_colour(raw_photo)
    out = tmp_path / "out.dng"
    write_linear_dng(out, picture, colour, DngMetadata())
    with tifffile.TiffFile(out) as tf:
        preview = tf.pages[0].asarray()
    assert preview.shape[:2] == (192, 256) and preview.dtype == np.uint8
    small = (picture[::2, ::2].astype(float) / 257.0).mean(axis=(0, 1))
    assert np.allclose(preview.mean(axis=(0, 1)), small, atol=6)


# -- metadata of RAW files other than DNG -----------------------------------------------------


class FakeRaw:
    """The part of rawpy's RawPy that metadata and a development read."""

    def __init__(self, *, artist="", stamp=datetime(2023, 6, 22, 9, 21, 46), thumbnail=None):
        self.sizes = SimpleNamespace(width=6, height=4, raw_width=6, raw_height=4, flip=0)
        self.other = SimpleNamespace(
            artist=artist,
            timestamp=stamp,
            iso_speed=400.0,
            shutter_speed=0.004,
            aperture=4.0,
            focal_length=50.0,
        )
        self.lens = SimpleNamespace(model="")
        self._thumbnail = thumbnail

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def extract_thumb(self):
        if self._thumbnail is None:
            raise rawpy.LibRawNoThumbnailError()
        return SimpleNamespace(format=rawpy.ThumbFormat.JPEG, data=self._thumbnail)

    def postprocess(self, **_):
        return np.full((4, 6, 3), 90, dtype=np.uint8)


def _preview_jpeg(**tags) -> bytes:
    picture = Image.new("RGB", (8, 8), (10, 20, 30))
    exif = Image.Exif()
    for tag, value in tags.items():
        exif[int(tag)] = value
    encoded = io.BytesIO()
    picture.save(encoded, format="JPEG", exif=exif)
    return encoded.getvalue()


def test_libraw_gives_the_date_and_author_of_a_raw_that_pillow_cannot_read(tmp_path, monkeypatch):
    """A CR3, ARW or RAF is not TIFF: Pillow reads nothing from it, so its date and author were
    lost. LibRaw has both, and the preview JPEG inside the file the camera and copyright."""
    path = tmp_path / "IMG_0001.CR3"
    path.write_bytes(b"not TIFF, as most RAW containers are not")
    preview = _preview_jpeg(**{"271": "Canon", "272": "EOS R50", "33432": "(c) 2023 Someone"})
    fake = FakeRaw(artist="Someone\x00\x00", thumbnail=preview)
    monkeypatch.setattr(rawpy, "imread", lambda _path: fake)
    meta = read_raw_metadata(path)
    assert meta.make == "Canon" and meta.model == "EOS R50"
    assert meta.date_time == "2023:06:22 09:21:46"
    assert meta.artist == "Someone"  # no NUL padding
    assert meta.copyright == "(c) 2023 Someone"
    assert meta.iso == 400 and meta.f_number == 4.0 and meta.focal_length == 50.0
    assert meta.exposure_time == pytest.approx(0.004)

    manager = ImageManager()
    loaded = manager.load(str(path))
    assert loaded["safe_exif"] == {
        306: "2023:06:22 09:21:46",
        315: "Someone",
        33432: "(c) 2023 Someone",
    }


def test_a_raw_without_a_date_has_none_instead_of_the_epoch(tmp_path, monkeypatch):
    path = tmp_path / "x.ARW"
    path.write_bytes(b"x")
    fake = FakeRaw(stamp=datetime(1970, 1, 1))
    monkeypatch.setattr(rawpy, "imread", lambda _path: fake)
    assert read_raw_metadata(path).date_time == ""
    assert ImageManager().load(str(path))["safe_exif"] == {}


def test_a_dng_keeps_its_own_tiff_metadata_for_the_picture_and_the_date(raw_photo):
    meta = read_raw_metadata(raw_photo)
    assert (meta.make, meta.model, meta.artist) == ("Testcam", "Testcam One", "A. Photographer")
    assert meta.copyright == "(c) A. Photographer"


# -- the result of a DNG shows in the window --------------------------------------------------


def test_compare_refuses_a_dng_result_above_its_pixel_limit_with_a_clear_sentence(
    raw_photo, developed, tmp_path, monkeypatch
):
    """A 24 MP photo at 4x (384 MP) is a valid DNG, but a full development of it would not fit:
    Compare says so, before reading its pixels, instead of "more than LocalSR opens"."""
    from localsr.core import image_io
    from localsr.worker.compare_regions import RegionCache

    _loaded, pixels = developed
    picture = np.ascontiguousarray(pixels.transpose(1, 2, 0))
    out = tmp_path / "big.dng"
    write_linear_dng(out, picture, measure_raw_colour(raw_photo), DngMetadata())
    request = {
        "image_path": str(out),
        "slot": "slot1",
        "x": 0,
        "y": 0,
        "width": 16,
        "height": 16,
        "target_width": 16,
        "target_height": 16,
    }
    assert RegionCache().render(request).png_base64  # within the limit it works
    monkeypatch.setattr(image_io, "MAX_INPUT_PIXELS", picture.shape[0] * picture.shape[1] - 1)

    def never(*_args, **_kwargs):
        raise AssertionError("the pixels were read")

    monkeypatch.setattr(image_io, "_develop_raw", never)
    failed = RegionCache().render(request)
    assert "megapixels" in failed.error_message and "Compare" in failed.error_message
    assert "more than LocalSR opens" not in failed.error_message


def test_a_saved_dng_previews_at_its_real_size_not_as_its_256_pixel_thumbnail(
    raw_photo, developed, tmp_path
):
    from localsr.worker.result_preview import render_result_preview

    _loaded, pixels = developed
    picture = np.ascontiguousarray(pixels.transpose(1, 2, 0))
    out = tmp_path / "out.dng"
    write_linear_dng(out, picture, measure_raw_colour(raw_photo), DngMetadata())
    message = render_result_preview({"image_path": str(out), "max_dimension": 300})
    assert (message.width, message.height) == (512, 384)
    assert max(message.preview_width, message.preview_height) <= 300
    jpeg = Image.open(io.BytesIO(base64.b64decode(message.jpeg_base64)))
    assert jpeg.size == (message.preview_width, message.preview_height)
    assert jpeg.size[0] > 256 or jpeg.size[1] > 192


# -- the command line -------------------------------------------------------------------------


def test_the_command_line_offers_dng():
    from localsr.automation import build_automation_parser

    args = build_automation_parser().parse_args(
        ["process", "a.nef", "--output", "o", "--format", "dng"]
    )
    assert args.format == "dng"


# -- the whole job ----------------------------------------------------------------------------


def test_an_image_job_with_an_identity_model_saves_a_dng_equal_to_the_raw_development(
    raw_photo, tmp_path
):
    """The job as the host starts it: a RAW photo, output_format dng, 16-bit. LibRaw reading the
    result with its defaults gives the picture LocalSR developed from the RAW photo."""
    from test_16bit_pipeline import _run_identity_job

    out = tmp_path / "result.dng"
    emitted = _run_identity_job(tmp_path, raw_photo, out, "dng", 16)
    assert out.exists() and any(type(message).__name__ == "JobCompleted" for message in emitted)
    with rawpy.imread(str(raw_photo)) as raw:
        developed = raw.postprocess(use_camera_wb=True, output_bps=16)
    with rawpy.imread(str(out)) as raw:
        assert (raw.sizes.width, raw.sizes.height) == (512, 384)
        saved = raw.postprocess(use_camera_wb=True, output_bps=16)
    difference = np.abs(saved.astype(np.float64) - developed.astype(np.float64)) / 65535.0
    assert difference.mean() < 0.003
    with tifffile.TiffFile(out) as tf:
        ifd0 = tf.pages[0]
        assert _tag(ifd0, 272) == "Testcam One" and _tag(ifd0, 315) == "A. Photographer"


def test_a_job_for_a_photo_that_is_not_a_raw_is_refused_before_it_starts(tmp_path):
    from test_16bit_pipeline import _run_identity_job

    source = tmp_path / "photo.png"
    Image.new("RGB", (16, 16), (90, 40, 20)).save(source)
    with pytest.raises(InvalidRequest, match="camera RAW"):
        _run_identity_job(tmp_path, source, tmp_path / "x.dng", "dng", 16)
    assert not (tmp_path / "x.dng").exists()


def test_a_photo_whose_colours_cannot_be_measured_is_refused_before_its_inference(tmp_path):
    from test_16bit_pipeline import _run_identity_job

    flat = _flat_raw(tmp_path / "flat.dng")
    out = tmp_path / "x.dng"
    with pytest.raises(ValueError, match="too few"):
        _run_identity_job(tmp_path, flat, out, "dng", 16)
    assert not out.exists()
    # No model was ever asked for a tile: the work folder holds no output memmap.
    assert not list((tmp_path / "scratch").glob("localsr-output-*"))


def test_the_colours_of_a_photo_are_measured_once_for_the_check_and_the_save(
    raw_photo, tmp_path, monkeypatch
):
    from localsr.core import dng_output

    calls = []
    real = dng_output.measure_raw_colour
    monkeypatch.setattr(
        dng_output, "measure_raw_colour", lambda source: calls.append(source) or real(source)
    )
    dng_output._MEASURED.clear()
    dng_output.prepare_dng_source(raw_photo)
    dng_output.prepare_dng_source(raw_photo)
    picture = np.zeros((384, 512, 3), np.uint16) + 20000
    write_raw_dng(tmp_path / "a.dng", picture, raw_photo, safe_exif=None, preserve_metadata=True)
    assert len(calls) == 1
    # A changed file is measured again.
    raw_photo.touch()
    dng_output.prepare_dng_source(raw_photo)
    assert len(calls) == 2
    dng_output._MEASURED.clear()


def test_the_measurement_develops_the_photo_as_localsr_does(raw_photo):
    """`measure_raw_colour` fits the picture LibRaw develops; it must be the same picture
    `_develop_raw` makes for the pipeline, or the fit would describe another development."""
    from localsr.core.image_io import _develop_raw
    from localsr.core.raw_colour import _develop

    with rawpy.imread(str(raw_photo)) as raw:
        measured_picture = _develop(raw, use_camera_wb=True)
    assert np.array_equal(measured_picture, _develop_raw(str(raw_photo), output_bps=16))


# -- the command line, end to end ---------------------------------------------------------------


class _Reporter:
    def emit(self, *_args, **_kwargs):
        pass


def _cli_runner(tmp_path, monkeypatch, seen):
    from localsr import automation

    monkeypatch.setattr(
        automation,
        "_trusted_model",
        lambda _model_id: (SimpleNamespace(name="Identity"), tmp_path / "identity.pth"),
    )
    runner = automation.AutomationRunner(_Reporter())
    monkeypatch.setattr(
        runner.adapter, "inspect", lambda _path: SimpleNamespace(scale=1, architecture="Identity")
    )

    def identity(**kwargs):
        seen.update(kwargs)
        tensor = kwargs["img_data"]["tensor"]
        dtype = np.uint16 if kwargs.get("output_bit_depth") == 16 else np.uint8
        peak = 65535 if dtype == np.uint16 else 255
        writer = OutputWriter(tuple(tensor.shape), dtype=dtype, temporary_directory=str(tmp_path))
        writer.mmap[:] = np.rint(tensor.clamp(0, 1).numpy() * peak).astype(dtype)
        writer.mmap.flush()
        return writer

    monkeypatch.setattr(runner.engine, "process_image", identity)
    return runner


def _process(runner, source, tmp_path, output_format):
    return runner.process(
        source,
        tmp_path / "out",
        model_id="identity",
        device="cpu",
        output_scale=1,
        output_format=output_format,
        video_container="mp4",
        tile_size=0,
        halo=0,
        precision="fp32",
        preserve_metadata=True,
        jpeg_quality=95,
        crf=20,
    )


def test_the_command_line_saves_a_raw_photo_as_a_dng(raw_photo, tmp_path, monkeypatch):
    seen: dict = {}
    result = _process(_cli_runner(tmp_path, monkeypatch, seen), raw_photo, tmp_path, "dng")
    assert seen["output_bit_depth"] == 16
    assert result["output_path"].endswith("_localsr_1x.dng")
    with rawpy.imread(result["output_path"]) as raw:
        assert (raw.sizes.width, raw.sizes.height) == (512, 384)
    with tifffile.TiffFile(result["output_path"]) as tf:
        assert _tag(tf.pages[0], 272) == "Testcam One"


def test_the_command_line_refuses_a_dng_for_a_photo_that_is_not_a_camera_raw(tmp_path, monkeypatch):
    source = tmp_path / "photo.png"
    Image.new("RGB", (16, 12), (90, 40, 20)).save(source)
    runner = _cli_runner(tmp_path, monkeypatch, {})
    with pytest.raises(ValueError, match="camera RAW"):
        _process(runner, source, tmp_path, "dng")
    assert not list((tmp_path / "out").glob("*.dng"))


# -- the maker's default crop -------------------------------------------------------------------


def _colour_with_crop(crop, developed):
    from localsr.core.raw_colour import RawColour

    return RawColour(
        to_srgb=np.eye(3),
        exposure_scale=2.0,
        color_matrix=np.eye(3),
        as_shot_neutral=(0.5, 1.0, 0.6),
        camera_matrix=True,
        default_crop=crop,
        developed_size=developed,
    )


def test_the_makers_crop_scales_with_the_saved_size():
    colour = _colour_with_crop((12, 8, 4240, 2832), (4256, 2848))
    assert dng_writer.default_crop(colour, 4256, 2848) == (12, 8, 4240, 2832)
    # Saved at 2x: the crop is twice as far in and twice as large.
    assert dng_writer.default_crop(colour, 8512, 5696) == (24, 16, 8480, 5664)
    # Saved at half size it never leaves the picture.
    left, top, width, height = dng_writer.default_crop(colour, 2128, 1424)
    assert left + width <= 2128 and top + height <= 1424
    # No crop known: the whole picture.
    assert dng_writer.default_crop(_colour_with_crop(None, (0, 0)), 100, 80) == (0, 0, 100, 80)


def test_libraws_crop_is_the_makers_crop_inside_the_developed_photo():
    from localsr.core.raw_colour import _default_crop

    def sizes(**changes):
        base = {
            "width": 4934,
            "height": 3296,
            "left_margin": 6,
            "top_margin": 0,
            "crop_left_margin": 24,
            "crop_top_margin": 18,
            "crop_width": 4896,
            "crop_height": 3262,
            "flip": 0,
        }
        base.update(changes)
        return SimpleNamespace(sizes=SimpleNamespace(**base))

    # The sensor margin the developed photo already left out comes off the crop's origin.
    assert _default_crop(sizes(), "x.RAF") == (18, 18, 4896, 3262)
    # No crop, the whole photo, a turned photo, a crop outside the photo, a DNG source: none.
    assert _default_crop(sizes(crop_width=0), "x.RAF") is None
    assert (
        _default_crop(
            sizes(crop_left_margin=6, crop_width=4934, crop_top_margin=0, crop_height=3296), "x.RAF"
        )
        is None
    )
    assert _default_crop(sizes(flip=6), "x.RAF") is None
    assert _default_crop(sizes(crop_width=5000), "x.RAF") is None
    assert _default_crop(sizes(), "x.DNG") is None
    assert _default_crop(sizes(), "x.jpg") is None


def test_the_disk_estimate_for_a_dng_is_never_below_the_file(raw_photo, developed, tmp_path):
    from localsr.core.disk_space import encoded_bound

    _loaded, pixels = developed
    picture = np.ascontiguousarray(pixels.transpose(1, 2, 0))
    out = tmp_path / "out.dng"
    write_linear_dng(out, picture, measure_raw_colour(raw_photo), DngMetadata(make="a", model="b"))
    height, width = picture.shape[:2]
    assert out.stat().st_size <= encoded_bound("dng", width, height, False, 16)


@pytest.mark.parametrize("preserve_metadata", [True, False])
def test_dng_output_writes_requested_ppi(raw_photo, developed, tmp_path, preserve_metadata):
    """DNG output records requested output_ppi in XResolution/YResolution/ResolutionUnit tags."""
    loaded, pixels = developed
    out = tmp_path / f"print_300ppi_{preserve_metadata}.dng"
    manager = ImageManager()
    with OutputWriter(pixels.shape, dtype=np.uint16, temporary_directory=tmp_path) as writer:
        writer.get_array()[:] = pixels
        manager.save(
            writer,
            str(out),
            format="dng",
            preserve_metadata=preserve_metadata,
            safe_exif=loaded["safe_exif"],
            output_bit_depth=16,
            raw_source=str(raw_photo),
            ppi=300,
        )
    with Image.open(out) as opened:
        assert opened.tag_v2.get(282) == 300
        assert opened.tag_v2.get(283) == 300
        assert opened.tag_v2.get(296) == 2
        assert opened.info.get("dpi") == (300.0, 300.0)
    with tifffile.TiffFile(out) as tf:
        ifd0 = tf.pages[0]
        assert ifd0.tags[282].value == (300, 1)
        assert ifd0.tags[283].value == (300, 1)
        assert ifd0.tags[296].value == 2
        sub = ifd0.pages[0]
        assert sub.tags[282].value == (300, 1)
        assert sub.tags[283].value == (300, 1)
        assert sub.tags[296].value == 2
    with rawpy.imread(str(out)) as reread:
        assert (reread.sizes.width, reread.sizes.height) == (512, 384)


def test_read_raw_metadata_tolerates_rawpy_without_other_or_lens(raw_photo, monkeypatch):
    from contextlib import nullcontext

    from localsr.core.raw_metadata import read_raw_metadata

    class LegacyRawPy:
        def extract_thumb(self):
            raise rawpy.LibRawNoThumbnailError()

    monkeypatch.setattr(rawpy, "imread", lambda _path: nullcontext(LegacyRawPy()))
    metadata = read_raw_metadata(raw_photo)
    assert metadata.make == "Testcam"
    assert metadata.model == "Testcam One"
    assert metadata.date_time == "2024:05:06 07:08:09"
    assert metadata.artist == "A. Photographer"
    assert metadata.copyright == "(c) A. Photographer"
    assert metadata.iso is None
    assert metadata.lens_model == ""


def test_measure_raw_colour_rejects_non_three_colour_raw_cleanly(tmp_path):
    import struct

    mono = tmp_path / "mono.dng"
    tifffile.imwrite(
        mono,
        np.linspace(100, 3000, 64 * 64, dtype=np.uint16).reshape(64, 64),
        photometric="minisblack",
        extratags=[
            (271, "s", 0, "Leica", True),
            (272, "s", 0, "M11 Monochrom", True),
            (50706, "B", 4, (1, 4, 0, 0), True),
            (50717, "H", 1, 4095, True),
        ],
        compression=None,
        metadata=None,
    )
    raw_bytes = bytearray(mono.read_bytes())
    tag = struct.pack("<HHII", 262, 3, 1, 1)
    idx = raw_bytes.find(tag)
    assert idx != -1
    raw_bytes[idx : idx + 12] = struct.pack("<HHII", 262, 3, 1, 34892)
    mono.write_bytes(raw_bytes)

    with pytest.raises(RawColourError, match="three-colour RGB"):
        measure_raw_colour(mono)

    rgbe = tmp_path / "rgbe.dng"
    cm4 = [0.8, -0.2, -0.05, -0.3, 1.1, 0.15, -0.05, 0.1, 0.65, -0.1, 0.8, 0.2]
    rats = tuple(v for x in cm4 for v in (int(round(x * 10000)), 10000))
    tifffile.imwrite(
        rgbe,
        np.linspace(200, 3200, 64 * 64, dtype=np.uint16).reshape(64, 64),
        photometric=32803,
        extratags=[
            (271, "s", 0, "Sony", True),
            (272, "s", 0, "DSC-F828", True),
            (50706, "B", 4, (1, 4, 0, 0), True),
            (33421, "H", 2, (2, 2), True),
            (33422, "B", 4, (0, 1, 3, 2), True),
            (50710, "B", 4, (0, 1, 2, 6), True),
            (50711, "H", 1, 1, True),
            (50714, "H", 1, 64, True),
            (50717, "H", 1, 4095, True),
            (50721, 10, 12, rats, True),
        ],
        compression=None,
        metadata=None,
    )
    with pytest.raises(RawColourError, match="three-colour RGB"):
        measure_raw_colour(rgbe)
