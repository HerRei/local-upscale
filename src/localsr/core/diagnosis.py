"""Check a photo for JPEG damage and noise (docs/design/autopilot.md, section 5).

`check_photo` is the one entry point. It decodes the photo, reads the two tags the design allows
(ISO, and the JPEG quantisation tables turned into an estimated quality), takes up to nine
224 px crops at the photo's own pixels (a 3 x 3 grid moved off flat and clipped areas), measures
each crop, takes the median over the crops and turns it into a severity from 0 to 1, a level
(`none`, `slight`, `clear`, `strong`) and a `sure` flag, with the evidence for the window's `?`.

Two ways to measure the crops share everything else:

- **Rules** (candidate R, no model): the brightness step across the 8-pixel JPEG grid against
  the steps beside it, and a robust noise estimate in the crop's flat areas
  (`diagnosis_measures`).
- **Hybrid with a small network** (candidate N for noise, candidate R for JPEG): when a model is
  passed, an ONNX model on the CPU (two intra-op threads and one inter-op thread unless told
  otherwise, one input of all crops) measures noise and its variance, while the rules still
  measure the 8-pixel JPEG grid step. Its SHA-256 is checked against the value the caller gives
  before it is loaded.

    input   `crops`         float32 [n, 3, 224, 224], RGB from 0 to 1 (preprocessing `p1`:
                            sRGB, orientation applied, the photo's own pixels; a crop smaller
                            than 224 px is mirrored out to 224). n is 1 to 9; a model with a
                            fixed batch of 9 gets the crops repeated in order to fill it.
    output  `severity`      float32 [n, 2]: noise, JPEG; the model's raw scale (trained on
                            sqrt(1 - SSIM) of the brightness, leave-one-out). In hybrid mode
                            only the noise column is used; JPEG comes from the rules.
    output  `log_variance`  float32 [n, 2], optional: its uncertainty per crop
    `aux` [n, 13] (the recipe heads of training) and any other output are not read.

The raw readings become severities through the calibration data file
(`diagnosis_calibration.json`, version `calibration`): a monotone piecewise-linear curve per
defect, the level boundaries, and the bands that decide `sure`. A network is calibrated by its
SHA-256 in the same file; one that is not listed there is refused.

JPEG tables raise or lower the JPEG finding but never make one alone: their weight is below the
`slight` boundary. A finding is `sure` when its severity is not within `margin` of a level
boundary, the crops agree (`spread`), the tables agree with the pixels (JPEG), the residual looks
like noise rather than texture (noise, rules), and the network's own variance is low (noise,
network).

Nothing is written to disk and nothing leaves the computer. On macOS a HEIC, HEIF or JPEG XL
photo is decoded by the system (`image_io`), which uses a temporary file of its own.
"""

from __future__ import annotations

import functools
import io
import json
import math
import os
import re
import threading
import time
import warnings
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from localsr.core.image_formats import (
    PILLOW_INPUT_FORMATS,
    is_raw_input,
    is_system_decoded,
    is_video_input,
    oriented_pillow_size,
    require_ordinary_source,
)
from localsr.core.pixel_budget import TOO_LARGE_MESSAGE, require_pixel_budget

if TYPE_CHECKING:
    import numpy as np
    from PIL import Image

    from localsr.core import diagnosis_measures as measures

SCHEMA = 1
PREPROCESSING = "p1"
CROP_SIZE = 224
MAX_CROPS = 9
# Pictures smaller than this on either side are not checked (design 7.6).
MIN_SIDE = 96
CALIBRATION_PATH = Path(__file__).with_name("diagnosis_calibration.json")
DEFECTS = ("noise", "jpeg")
LEVELS = ("none", "slight", "clear", "strong")
PHOTO_DEFECT_KEYS = (
    "noise",
    "jpeg",
    "blur",
    "lowlight",
    "halos",
    "text",
    "faces",
    "upscale",
    "content",
    "monochrome",
    "marks_found",
    "glass",
)
VIDEO_DEFECT_KEYS = (
    "noise",
    "jpeg",
    "blur",
    "halos",
    "faces",
    "upscale",
    "content",
    "scan",
    "flicker",
    "shake",
)
VIEW_MAX_EDGE = 960
VIDEO_CHECK_FRAMES = 90
# Why a check could not be made (`reason` of `diagnosis_failed`).
REASONS = ("unsupported", "unreadable", "missing", "changed", "model")

_ORIENTATION_NAMES = {
    2: "FLIP_LEFT_RIGHT",
    3: "ROTATE_180",
    4: "FLIP_TOP_BOTTOM",
    5: "TRANSPOSE",
    6: "ROTATE_270",
    7: "TRANSVERSE",
    8: "ROTATE_90",
}
# EXIF: the Exif sub-directory, PhotographicSensitivity (ISO) and ISOSpeed.
_EXIF_IFD, _ISO_TAG, _ISO_SPEED_TAG = 0x8769, 0x8827, 0x8833
# The quantisation tables of the JPEG standard (Annex K), natural order, as Pillow gives them.
_BASE_TABLES = (
    (16, 11, 10, 16, 24, 40, 51, 61, 12, 12, 14, 19, 26, 58, 60, 55)
    + (14, 13, 16, 24, 40, 57, 69, 56, 14, 17, 22, 29, 51, 87, 80, 62)
    + (18, 22, 37, 56, 68, 109, 103, 77, 24, 35, 55, 64, 81, 104, 113, 92)
    + (49, 64, 78, 87, 103, 121, 120, 101, 72, 92, 95, 98, 112, 100, 103, 99),
    (17, 18, 24, 47, 99, 99, 99, 99, 18, 21, 26, 66, 99, 99, 99, 99)
    + (24, 26, 56, 99, 99, 99, 99, 99, 47, 66, 99, 99, 99, 99, 99, 99)
    + (99,) * 32,
)
_HDR_PROFILE = re.compile(r"\bPQ\b|HLG|2100", re.IGNORECASE)


class DiagnosisUnsupported(Exception):
    """A photo the check cannot or may not look at; ``message`` is a sentence for the window."""

    def __init__(self, reason: str, message: str) -> None:
        if reason not in REASONS:
            raise ValueError(f"Unknown reason {reason!r}.")
        super().__init__(message)
        self.reason = reason
        self.message = message


# Calibration ------------------------------------------------------------------------------


@dataclass(frozen=True)
class Calibration:
    version: str
    boundaries: dict[str, float]  # slight, clear, strong
    curves: dict[str, list[tuple[float, float]]]  # noise, jpeg, table: raw -> severity
    table_weight: float
    sure: dict[str, float]
    network: dict[str, dict[str, Any]]  # by model SHA-256

    def severity(self, curve: str, raw: float) -> float:
        import numpy as np

        knots = self.curves[curve]
        return float(np.interp(raw, [k[0] for k in knots], [k[1] for k in knots]))

    def level(self, severity: float) -> str:
        level = "none"
        for name in LEVELS[1:]:
            if severity >= self.boundaries[name]:
                level = name
        return level


def calibration_from(document: dict[str, Any]) -> Calibration:
    """A calibration from its JSON document, checked: curves rise, the table never decides."""
    rules = document["rules"]
    boundaries = {name: float(document["levels"][name]) for name in LEVELS[1:]}
    if not 0 < boundaries["slight"] < boundaries["clear"] < boundaries["strong"] < 1:
        raise ValueError("The level boundaries must rise between 0 and 1.")
    curves = {}
    for name in ("noise", "jpeg", "table"):
        knots = [(float(raw), float(sev)) for raw, sev in rules[name]["knots"]]
        if any(b[0] <= a[0] or b[1] < a[1] for a, b in zip(knots, knots[1:], strict=False)):
            raise ValueError(f"The {name} curve must rise.")
        curves[name] = knots
    weight = float(rules["table"]["weight"])
    if not 0 <= weight < boundaries["slight"]:
        raise ValueError("The tables' weight must stay below the slight boundary.")
    network = {}
    for sha256, entry in document.get("network", {}).items():
        network[sha256.lower()] = {
            "curves": {
                name: [(float(raw), float(sev)) for raw, sev in entry[name]["knots"]]
                for name in DEFECTS
            },
            "variance_max": {name: float(entry["variance_max"][name]) for name in DEFECTS},
        }
    return Calibration(
        version=str(document["calibration"]),
        boundaries=boundaries,
        curves=curves,
        table_weight=weight,
        sure={key: float(value) for key, value in document["sure"].items()},
        network=network,
    )


@functools.lru_cache(maxsize=1)
def load_calibration(path: str | None = None) -> Calibration:
    location = Path(path) if path else CALIBRATION_PATH
    return calibration_from(json.loads(location.read_text(encoding="utf-8")))


# File tags --------------------------------------------------------------------------------


def table_quality(quantization: dict[int, Any] | None) -> int | None:
    """The IJG quality (1..100) whose standard tables are nearest the file's, in log scale.

    Cameras and phones use tables of their own; for them this is an estimate. None without
    tables (not a JPEG)."""
    if not quantization:
        return None
    import numpy as np

    tables = [np.asarray(quantization[k], dtype=np.float64) for k in sorted(quantization)[:2]]
    if any(t.size != 64 or (t <= 0).any() for t in tables):
        return None
    best, best_error = None, math.inf
    for quality in range(1, 101):
        scale = 5000.0 / quality if quality < 50 else 200.0 - 2.0 * quality
        error = 0.0
        for table, base in zip(tables, _BASE_TABLES, strict=False):
            base = np.asarray(base, dtype=np.float64)
            scaled = np.clip(np.floor((base * scale + 50.0) / 100.0), 1, 255)
            error += float(np.mean(np.abs(np.log(table) - np.log(scaled))))
        if error < best_error:
            best, best_error = quality, error
    return best


def _iso(exif: Image.Exif) -> int | None:
    try:
        sub = exif.get_ifd(_EXIF_IFD)
    except (KeyError, TypeError, ValueError, OSError, SyntaxError):
        return None
    value = sub.get(_ISO_TAG)
    if isinstance(value, (tuple, list)):
        value = value[0] if value else None
    # 65535 means "higher than this field holds"; ISOSpeed then has it.
    if value == 65535 and isinstance(sub.get(_ISO_SPEED_TAG), int):
        value = sub.get(_ISO_SPEED_TAG)
    try:
        iso = int(value) if value is not None else None
    except (TypeError, ValueError):
        return None
    return iso if iso and iso > 0 else None


def _png_wide_or_hdr(stream: io.BufferedReader) -> str | None:
    """A 16-bit PNG, or one whose cICP chunk names an HDR transfer (PQ 16, HLG 18)."""
    stream.seek(8)
    try:
        while True:
            header = stream.read(8)
            if len(header) < 8:
                return None
            length, kind = int.from_bytes(header[:4], "big"), header[4:]
            if kind == b"IHDR" and length >= 13:
                data = stream.read(13)
                if data[8] > 8:
                    return "wide"
                stream.seek(length - 13 + 4, os.SEEK_CUR)
                continue
            if kind == b"cICP" and length >= 4:
                data = stream.read(4)
                if data[1] in (16, 18):
                    return "hdr"
                stream.seek(length - 4 + 4, os.SEEK_CUR)
                continue
            if kind in (b"IDAT", b"IEND"):
                return None
            stream.seek(length + 4, os.SEEK_CUR)
    finally:
        stream.seek(0)


def _box_wide_or_hdr(stream: io.BufferedReader) -> str | None:
    """HEIF/AVIF: a `pixi` box with more than 8 bits, or an `nclx` colour box naming PQ or HLG.
    The boxes sit in the file's `meta` box near its start."""
    head = stream.read(1 << 20)
    stream.seek(0)
    at = head.find(b"colrnclx")
    if at >= 0 and len(head) >= at + 12:
        transfer = int.from_bytes(head[at + 10 : at + 12], "big")
        if transfer in (16, 18):
            return "hdr"
    at = head.find(b"pixi")
    if at >= 0 and len(head) > at + 9:
        channels = head[at + 8]
        bits = head[at + 9 : at + 9 + channels]
        if any(b > 8 for b in bits):
            return "wide"
    return None


def _profile_is_hdr(profile: bytes | None) -> bool:
    if not profile:
        return False
    from PIL import ImageCms

    try:
        description = ImageCms.getProfileDescription(ImageCms.ImageCmsProfile(io.BytesIO(profile)))
    except (ImageCms.PyCMSError, OSError, ValueError):
        return False
    return bool(_HDR_PROFILE.search(description or ""))


def _wide_samples(image: Image.Image) -> bool:
    if image.mode in ("I;16", "I;16L", "I;16B", "I;16N", "I", "F"):
        return True
    bits = getattr(image, "tag_v2", {}).get(258) if hasattr(image, "tag_v2") else None
    if isinstance(bits, tuple):
        return any(isinstance(b, int) and b > 8 for b in bits)
    return isinstance(bits, int) and bits > 8


# Decoding ---------------------------------------------------------------------------------


@dataclass
class _Photo:
    image: Image.Image  # stored orientation, decoded
    orientation: int
    width: int  # as shown
    height: int
    identity: dict[str, int]
    iso: int | None
    quality: int | None
    profile: bytes | None


def _identity(stat: os.stat_result) -> dict[str, int]:
    return {
        "size": int(stat.st_size),
        "modified": int(stat.st_mtime_ns),
        "inode": int(stat.st_ino),
        "device": int(stat.st_dev),
    }


def _same_file(a: os.stat_result, b: os.stat_result) -> bool:
    return (a.st_size, a.st_mtime_ns, a.st_ino, a.st_dev) == (
        b.st_size,
        b.st_mtime_ns,
        b.st_ino,
        b.st_dev,
    )


def _unreadable_message(path: str) -> str:
    return f"{Path(path).name} is damaged or is not a picture format LocalSR can read."


def _orientation_method(orientation: int):
    """Pillow's transpose for an EXIF orientation, None for 1 (as shown already)."""
    from PIL import Image

    name = _ORIENTATION_NAMES.get(orientation)
    return getattr(Image.Transpose, name) if name else None


def _open(path: str, stop: Callable[[], None]) -> _Photo:
    from PIL import Image, UnidentifiedImageError

    from localsr.core import diagnosis_measures as measures

    if is_video_input(path):
        raise DiagnosisUnsupported("unsupported", "Videos are not checked yet.")
    if is_raw_input(path):
        raise DiagnosisUnsupported(
            "unsupported", "Camera RAW files are not checked before they are developed."
        )
    try:
        require_ordinary_source(path)
    except ValueError as error:
        raise DiagnosisUnsupported("unreadable", str(error)) from error
    try:
        stream = open(path, "rb")  # noqa: SIM115 - kept open while Pillow decodes from it
    except FileNotFoundError as error:
        raise DiagnosisUnsupported("missing", f"{Path(path).name} is no longer there.") from error
    except OSError as error:
        raise DiagnosisUnsupported("unreadable", f"{Path(path).name}: {error.strerror}") from error
    with stream:
        opened = os.fstat(stream.fileno())
        identity = _identity(opened)
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", Image.DecompressionBombWarning)
                if is_system_decoded(path):
                    from localsr.core.image_io import open_image

                    image = open_image(path)
                    if not _same_file(opened, os.stat(path)):
                        raise DiagnosisUnsupported(
                            "changed", "The photo changed while it was checked."
                        )
                else:
                    image = Image.open(stream, formats=PILLOW_INPUT_FORMATS)
        except DiagnosisUnsupported:
            raise
        except Image.DecompressionBombError as error:
            raise DiagnosisUnsupported("unsupported", TOO_LARGE_MESSAGE) from error
        except (UnidentifiedImageError, OSError, SyntaxError, ValueError, EOFError) as error:
            raise DiagnosisUnsupported("unreadable", _unreadable_message(path)) from error
        stop()
        width, height = image.size
        try:
            require_pixel_budget(width, height)
        except ValueError as error:
            raise DiagnosisUnsupported("unsupported", TOO_LARGE_MESSAGE) from error
        if image.mode == "CMYK":
            raise DiagnosisUnsupported("unsupported", "CMYK pictures are not checked yet.")
        wide = _wide_samples(image)
        if image.format == "PNG" and not wide:
            wide = _png_wide_or_hdr(stream) == "wide"
        hdr = image.format == "PNG" and _png_wide_or_hdr(stream) == "hdr"
        if image.format == "AVIF":
            found = _box_wide_or_hdr(stream)
            wide, hdr = wide or found == "wide", hdr or found == "hdr"
        elif is_system_decoded(path) and Path(path).suffix.lower() != ".jxl":
            with open(path, "rb") as box_stream:
                found = _box_wide_or_hdr(box_stream)
            wide, hdr = wide or found == "wide", hdr or found == "hdr"
        profile = image.info.get("icc_profile")
        if hdr or _profile_is_hdr(profile):
            raise DiagnosisUnsupported("unsupported", "HDR pictures are not checked yet.")
        if wide:
            raise DiagnosisUnsupported(
                "unsupported", "Pictures with more than 8 bits per channel are not checked yet."
            )
        try:
            exif = image.getexif()
            orientation = int(exif.get(274, 1) or 1)
            iso = _iso(exif)
        except (OSError, SyntaxError, TypeError, ValueError):
            orientation, iso = 1, None
        if orientation not in range(1, 9):
            orientation = 1
        shown_w, shown_h = oriented_pillow_size(image, orientation)
        if min(shown_w, shown_h) < MIN_SIDE:
            raise DiagnosisUnsupported(
                "unsupported", f"Pictures smaller than {MIN_SIDE} pixels are not checked."
            )
        quality = table_quality(getattr(image, "quantization", None))
        try:
            image.load()
        except Image.DecompressionBombError as error:
            raise DiagnosisUnsupported("unsupported", TOO_LARGE_MESSAGE) from error
        except (OSError, SyntaxError, ValueError, EOFError) as error:
            raise DiagnosisUnsupported("unreadable", _unreadable_message(path)) from error
        # Pillow's TIFF decoder applies tag 274 in place during load() and clears it from EXIF;
        # re-read orientation so _maps, _view_rgb and _cut never apply it a second time.
        try:
            orientation = int(image.getexif().get(274, 1) or 1)
        except (OSError, SyntaxError, TypeError, ValueError):
            orientation = 1
        if orientation not in range(1, 9):
            orientation = 1
        shown_w, shown_h = measures.oriented_size(*image.size, orientation)
    stop()
    return _Photo(image, orientation, shown_w, shown_h, identity, iso, quality, profile)


def _maps(photo: _Photo) -> tuple[np.ndarray, np.ndarray]:
    """Brightness and clipped share, reduced by `MAP_FACTOR`, as shown."""
    import numpy as np

    from localsr.core import diagnosis_measures as measures

    luma = photo.image.convert("L")
    clipped = luma.point(
        [255 if v <= measures.CLIP_LOW or v >= measures.CLIP_HIGH else 0 for v in range(256)]
    )
    small = luma.reduce(measures.MAP_FACTOR)
    small_clipped = clipped.reduce(measures.MAP_FACTOR)
    del luma, clipped
    method = _orientation_method(photo.orientation)
    if method is not None:
        small, small_clipped = small.transpose(method), small_clipped.transpose(method)
    return (
        np.asarray(small, dtype=np.float32),
        np.asarray(small_clipped, dtype=np.float32) / 255.0,
    )


class _ToSrgb:
    """Converts crops through the photo's embedded profile to sRGB, building the transform once."""

    def __init__(self, profile: bytes | None) -> None:
        from PIL import ImageCms

        self.source = None
        self.transform = None
        if not profile:
            return
        try:
            self.source = ImageCms.ImageCmsProfile(io.BytesIO(profile))
            description = ImageCms.getProfileDescription(self.source) or ""
            if "srgb" in description.lower():
                self.source = None
        except (ImageCms.PyCMSError, OSError, ValueError):
            self.source = None

    def __call__(self, crop: Image.Image) -> Image.Image:
        from PIL import ImageCms

        if self.source is not None:
            try:
                if crop.mode == "RGB":
                    if self.transform is None:
                        self.transform = ImageCms.buildTransform(
                            self.source, ImageCms.createProfile("sRGB"), "RGB", "RGB"
                        )
                    return ImageCms.applyTransform(crop, self.transform)
                from localsr.core.image_io import _to_srgb

                crop = _to_srgb(crop, self.source, ImageCms.createProfile("sRGB"))
            except (ImageCms.PyCMSError, OSError, ValueError):
                pass
        return crop if crop.mode == "RGB" else crop.convert("RGB")


def _view_rgb(photo: _Photo, max_edge: int = VIEW_MAX_EDGE) -> np.ndarray:
    """Whole-frame sRGB copy, oriented as shown and reduced to at most ``max_edge`` px."""
    import numpy as np
    from PIL import Image

    stored_w, stored_h = photo.image.size
    long_side = max(stored_w, stored_h)
    factor = max(1, long_side // (max_edge * 2))
    reduced = photo.image.reduce(factor) if factor > 1 else photo.image
    rw, rh = reduced.size
    if max(rw, rh) > max_edge:
        scale = max_edge / float(max(rw, rh))
        target = (max(1, round(rw * scale)), max(1, round(rh * scale)))
        reduced = reduced.resize(target, Image.Resampling.BILINEAR)
    method = _orientation_method(photo.orientation)
    if method is not None:
        reduced = reduced.transpose(method)
    return np.asarray(_ToSrgb(photo.profile)(reduced), dtype=np.uint8)


def _cut(photo: _Photo, places: list[measures.Crop]) -> list[np.ndarray]:
    import numpy as np

    from localsr.core import diagnosis_measures as measures

    stored_w, stored_h = photo.image.size
    method = _orientation_method(photo.orientation)
    to_srgb = _ToSrgb(photo.profile)
    crops = []
    for place in places:
        box = (place.x, place.y, place.x + place.size, place.y + place.size)
        crop = photo.image.crop(measures.stored_box(box, stored_w, stored_h, photo.orientation))
        if method is not None:
            crop = crop.transpose(method)
        crops.append(np.asarray(to_srgb(crop), dtype=np.uint8))
    return crops


# Measuring --------------------------------------------------------------------------------


@dataclass(frozen=True)
class _Reading:
    """Raw per-crop readings, before calibration."""

    noise: list[float]
    jpeg: list[float]
    texture: list[float] | None = None  # rules only
    variance: dict[str, list[float]] | None = None  # network only
    rules_jpeg: list[float] | None = None  # grid step for hybrid (network noise + rules JPEG)
    shadow_noise: list[float] | None = None  # gamma-amplified dark-block pixel noise (photos)
    ext_severity: tuple[float, float, float, float] | None = (
        None  # v3: blur, lowlight, halos, prior_upscale
    )
    content_probs: tuple[float, float, float, float] | None = (
        None  # v3: photo, illustration, film, old_video
    )
    glass_score: float | None = None  # optional reflection classifier score (0..1)


def _grid_steps(
    crops: list[np.ndarray], places: list[measures.Crop]
) -> tuple[tuple[int, int], list[float]]:
    from localsr.core import diagnosis_measures as measures

    lumas = [measures.luma_of(crop) for crop in crops]
    profiles = [
        measures.grid_profile(luma, place.x, place.y)
        for luma, place in zip(lumas, places, strict=True)
    ]
    phase = measures.grid_phase(profiles)
    return phase, [measures.grid_step(p, phase) for p in profiles]


def _rules(crops: list[np.ndarray], places: list[measures.Crop], threads: int) -> _Reading:
    from localsr.core import diagnosis_measures as measures

    phase, jpeg = _grid_steps(crops, places)

    def offset(place: measures.Crop) -> tuple[int, int]:
        # Boundary of phase p lies before photo column c with c % 8 == p.
        return ((phase[0] - place.x) % 8, (phase[1] - place.y) % 8)

    offsets = [offset(place) for place in places]

    def noise(index: int) -> measures.NoiseReading:
        return measures.noise_sigma(crops[index], offsets[index])

    if threads > 1 and len(crops) > 1:
        with ThreadPoolExecutor(max_workers=threads, thread_name_prefix="diagnosis") as pool:
            readings = list(pool.map(noise, range(len(crops))))
    else:
        readings = [noise(i) for i in range(len(crops))]
    shadow_noise = measures.shadow_noise_reading(crops, offsets)
    return _Reading(
        noise=[r.mean_sigma for r in readings],
        jpeg=jpeg,
        texture=[r.texture_ratio for r in readings],
        shadow_noise=shadow_noise,
    )


_SESSION_LOCK = threading.Lock()
_SESSION: dict[str, Any] = {}
_STORE_LOCK = threading.Lock()
_MODEL_STORE: Any = None
_TEXT_LOCK = threading.Lock()
_TEXT_SESSION: dict[str, Any] = {}
_HAAR_LOCAL = threading.local()


class _NetworkRuntimeUnavailable(DiagnosisUnsupported):
    """ONNX Runtime is missing or failed on this CPU; `measure_photo` falls back to `_rules`."""


def _session(model_path: str, sha256: str, threads: int):
    try:
        import onnxruntime as ort
    except (ImportError, OSError, RuntimeError) as error:
        raise _NetworkRuntimeUnavailable(
            "model", "This engine cannot run the check's model: ONNX Runtime is unavailable."
        ) from error
    from localsr.core.model_catalog import verify_file_checksum

    if not verify_file_checksum(model_path, sha256):
        raise DiagnosisUnsupported(
            "model", "The check's model failed its integrity check. Download it again."
        )
    stat = os.stat(model_path)
    key = (os.path.realpath(model_path), stat.st_size, stat.st_mtime_ns, sha256, threads)
    with _SESSION_LOCK:
        if _SESSION.get("key") == key:
            return _SESSION["session"]
        try:
            ort.disable_telemetry_events()
            options = ort.SessionOptions()
            options.intra_op_num_threads = threads
            options.inter_op_num_threads = 1
            options.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
            options.log_severity_level = 3
            session = ort.InferenceSession(
                os.fspath(model_path), sess_options=options, providers=["CPUExecutionProvider"]
            )
        except Exception as error:  # noqa: BLE001 - ONNX Runtime raises its own types
            raise _NetworkRuntimeUnavailable(
                "model", "The check's model could not be loaded."
            ) from error
        _SESSION.clear()
        _SESSION.update(key=key, session=session)
        return session


def _network_input(crops: list[np.ndarray], batch: Any) -> np.ndarray:
    import numpy as np

    planes = []
    for crop in crops:
        size = crop.shape[0]
        if size < CROP_SIZE:
            pad = CROP_SIZE - size
            crop = np.pad(crop, ((0, pad), (0, pad), (0, 0)), mode="symmetric")
        planes.append(np.transpose(crop.astype(np.float32) / 255.0, (2, 0, 1)))
    if isinstance(batch, int) and batch > 0:
        if batch < len(planes):
            raise DiagnosisUnsupported("model", "The check's model takes too few crops.")
        planes = [planes[i % len(planes)] for i in range(batch)]
    return np.ascontiguousarray(np.stack(planes))


def _network(crops: list[np.ndarray], model_path: str, sha256: str, threads: int) -> _Reading:
    import numpy as np

    session = _session(model_path, sha256, threads)
    inputs = session.get_inputs()
    if len(inputs) != 1 or inputs[0].name != "crops":
        raise DiagnosisUnsupported("model", "The check's model has an unexpected input.")
    names = [output.name for output in session.get_outputs()]
    if "severity" not in names:
        raise DiagnosisUnsupported("model", "The check's model has no severity output.")
    wanted = ["severity"]
    for optional in (
        "log_variance",
        "extended_severity",
        "content_logits",
        "reflection_score",
        "glass_score",
    ):
        if optional in names:
            wanted.append(optional)
    feed = _network_input(crops, inputs[0].shape[0])
    try:
        results = session.run(wanted, {"crops": feed})
    except Exception as error:  # noqa: BLE001 - ONNX Runtime raises its own types
        raise _NetworkRuntimeUnavailable(
            "model", "The check's model failed on this photo."
        ) from error
    by_name = dict(zip(wanted, results, strict=True))
    n = len(crops)
    severity = np.asarray(by_name["severity"], dtype=np.float64)
    if severity.ndim != 2 or severity.shape[1] != 2 or severity.shape[0] < n:
        raise DiagnosisUnsupported("model", "The check's model gave an unexpected answer.")
    if not np.isfinite(severity[:n]).all():
        raise DiagnosisUnsupported("model", "The check's model gave an unexpected answer.")
    variance = None
    if "log_variance" in by_name:
        log_variance = np.asarray(by_name["log_variance"], dtype=np.float64)[:n]
        variance = {
            name: [float(v) for v in np.exp(np.clip(log_variance[:, i], -30, 30))]
            for i, name in enumerate(DEFECTS)
        }
    ext_sev = None
    if "extended_severity" in by_name:
        raw_ext = np.asarray(by_name["extended_severity"], dtype=np.float64)
        if raw_ext.ndim == 2 and raw_ext.shape[-1] == 4 and np.isfinite(raw_ext).all():
            vec = np.median(raw_ext[:n], axis=0) if raw_ext.shape[0] > 1 else raw_ext[0]
            ext_sev = tuple(float(np.clip(v, 0.0, 1.0)) for v in vec)
    content_probs = None
    if "content_logits" in by_name:
        raw_cnt = np.asarray(by_name["content_logits"], dtype=np.float64)
        if raw_cnt.ndim == 2 and raw_cnt.shape[-1] == 4 and np.isfinite(raw_cnt).all():
            logits = np.mean(raw_cnt[:n], axis=0) if raw_cnt.shape[0] > 1 else raw_cnt[0]
            shifted = np.exp(np.clip(logits - np.max(logits), -40.0, 0.0))
            probs = shifted / max(float(shifted.sum()), 1e-12)
            content_probs = tuple(float(v) for v in probs)
    glass_score = None
    for glass_key in ("reflection_score", "glass_score"):
        if glass_key in by_name:
            raw_glass = np.asarray(by_name[glass_key], dtype=np.float64).reshape(-1)
            if raw_glass.size > 0 and np.isfinite(raw_glass[:n]).all():
                glass_score = float(np.clip(np.median(raw_glass[:n]), 0.0, 1.0))
                break
    return _Reading(
        noise=[float(v) for v in severity[:n, 0]],
        jpeg=[float(v) for v in severity[:n, 1]],
        variance=variance,
        ext_severity=ext_sev,
        content_probs=content_probs,
        glass_score=glass_score,
    )


# Combining --------------------------------------------------------------------------------


def _spread(values: list[float]) -> float:
    import numpy as np

    if len(values) < 2:
        return 0.0
    q75, q25 = np.percentile(values, [75, 25])
    return float(q75 - q25)


def _near_boundary(calibration: Calibration, severity: float) -> bool:
    margin = calibration.sure["margin"]
    return any(abs(severity - b) < margin for b in calibration.boundaries.values())


def _defects(
    reading: _Reading,
    calibration: Calibration,
    curves: dict[str, list[tuple[float, float]]],
    quality: int | None,
    iso: int | None,
    variance_max: dict[str, float] | None,
) -> tuple[dict[str, Any], dict[str, list[float]]]:
    import numpy as np

    def curve(name: str, raw: float) -> float:
        knots = curves[name]
        return float(np.interp(raw, [k[0] for k in knots], [k[1] for k in knots]))

    boundary = calibration.boundaries["slight"]
    table = calibration.severity("table", 100 - quality) if quality is not None else None
    weight = calibration.table_weight

    def with_table(pixels: float) -> float:
        return pixels if table is None else pixels + weight * (table - pixels)

    per_crop: dict[str, list[float]] = {}
    defects: dict[str, Any] = {}
    for name in DEFECTS:
        raws = list(
            reading.rules_jpeg
            if name == "jpeg" and reading.rules_jpeg is not None
            else getattr(reading, name)
        )
        pixels = [curve(name, raw) for raw in raws]
        combined_pixels = curve(name, float(np.median(raws)))
        if name == "jpeg":
            severity = with_table(combined_pixels)
            per_crop[name] = [with_table(p) for p in pixels]
        else:
            severity = combined_pixels
            per_crop[name] = pixels
        level = calibration.level(severity)
        sure = not _near_boundary(calibration, severity)
        sure = sure and _spread(per_crop[name]) <= calibration.sure[f"{name}_spread"]
        if name == "jpeg" and table is not None:
            difference = table - combined_pixels
            sure = sure and (
                -calibration.sure["table_below"] <= difference <= calibration.sure["table_above"]
            )
        if name == "noise" and reading.texture is not None and level != "none":
            sure = sure and float(np.median(reading.texture)) <= calibration.sure["texture_ratio"]
        if reading.variance is not None and variance_max is not None and name in variance_max:
            sure = sure and float(np.median(reading.variance[name])) <= variance_max[name]
        if name == "noise" and reading.shadow_noise is not None:
            shadow_active_raw = [raw for raw in reading.shadow_noise if raw > 0.0]
            # Past the last knot of the noise curve the reading is outside the calibrated range of
            # sensor noise: on the ladder it comes only from pixel-scale weave (fabric-madras, about
            # 20 levels), while the shadow noise this path is for reads 6 to 8. Heavy real noise is
            # still read by the pixels or the network themselves.
            ceiling = calibration.curves["noise"][-1][0]
            if shadow_active_raw and float(np.median(shadow_active_raw)) > ceiling:
                shadow_active_raw = []
            if shadow_active_raw:
                shadow_pixels = [
                    calibration.severity("noise", raw) if raw > 0.0 else 0.0
                    for raw in reading.shadow_noise
                ]
                shadow_active_sev = [
                    p
                    for raw, p in zip(reading.shadow_noise, shadow_pixels, strict=True)
                    if raw > 0.0
                ]
                shadow_sev = calibration.severity("noise", float(np.median(shadow_active_raw)))
                shadow_sure = (
                    not _near_boundary(calibration, shadow_sev)
                    and _spread(shadow_active_sev) <= calibration.sure["noise_spread"]
                )
                if shadow_sev > severity or (shadow_sev >= boundary and not sure and shadow_sure):
                    pixels = [max(p, sp) for p, sp in zip(pixels, shadow_pixels, strict=True)]
                    per_crop[name] = pixels
                    if shadow_sev >= severity:
                        severity = shadow_sev
                        level = calibration.level(severity)
                        sure = bool(shadow_sure)
                    else:
                        sure = bool(sure or shadow_sure)
        over = sum(1 for p in pixels if p >= boundary)
        evidence = (
            {"iso": iso, "crops_over": over}
            if name == "noise"
            else {"table_quality": quality, "grid_crops": over}
        )
        defects[name] = {
            "severity": round(float(severity), 3),
            "level": level,
            "sure": bool(sure),
            "evidence": evidence,
        }
    return defects, per_crop


# The check --------------------------------------------------------------------------------


@dataclass(frozen=True)
class _SceneSignals:
    is_video: bool
    width: int
    height: int
    blur: Any
    halos: Any
    upscale: Any
    content: Any
    face_count: int
    min_face_px: int
    max_face_px: int
    face_detector_source: str
    lowlight: Any = None
    text: Any = None
    scan: dict[str, Any] | None = None
    flicker: Any = None
    shake: dict[str, Any] | None = None
    marks_found: dict[str, Any] | None = None
    glass: dict[str, Any] | None = None


@dataclass(frozen=True)
class Measurement:
    """What a check read from a photo or video before calibration: enough to calibrate it again."""

    media_path: str
    identity: dict[str, int]
    iso: int | None
    quality: int | None
    places: list[measures.Crop]
    reading: _Reading
    model_sha256: str | None = None
    model_id: str | None = None
    signals: _SceneSignals | None = None


def _model_store():
    global _MODEL_STORE
    with _STORE_LOCK:
        if _MODEL_STORE is None:
            from localsr.core.model_catalog import ModelStore

            _MODEL_STORE = ModelStore()
        return _MODEL_STORE


def _haar_cascade(filename: str = "haarcascade_frontalface_alt2.xml"):
    import cv2

    cache = getattr(_HAAR_LOCAL, "cascades", None)
    if cache is None:
        cache = {}
        _HAAR_LOCAL.cascades = cache
    if filename in cache:
        return cache[filename]
    for candidate in (filename, "haarcascade_frontalface_default.xml"):
        xml = os.path.join(cv2.data.haarcascades, candidate)
        if not os.path.isfile(xml):
            continue
        loaded = cv2.CascadeClassifier(xml)
        if not loaded.empty():
            cache[filename] = loaded
            return loaded
    cache[filename] = None
    return None


def _haar_face_sizes(cascade: Any, gray: np.ndarray, scale_back: float, min_px: int) -> list[int]:
    rects = cascade.detectMultiScale(
        gray,
        scaleFactor=1.10,
        minNeighbors=6,
        minSize=(min_px, min_px),
    )
    sizes: list[int] = []
    for rx, ry, rw, rh in rects:
        patch = gray[ry : ry + rh, rx : rx + rw]
        if patch.size > 0 and float(patch.std()) >= 16.0:
            sizes.append(max(1, int(round(max(rw, rh) * scale_back))))
    return sizes


def _detect_faces_readonly(
    views: list[np.ndarray], full_width: int, full_height: int
) -> tuple[int, int, int, str]:
    """Read-only CPU face count and pixel sizes across 1..3 representative views; opens no socket."""
    try:
        import cv2
        import numpy as np
    except ImportError:
        return 0, 0, 0, "none"

    from localsr.core.model_catalog import FACE_DETECTOR_MODEL

    store = _model_store()
    use_landmarker = store.is_installed(FACE_DETECTOR_MODEL)
    best_sizes: list[int] = []
    sources: set[str] = set()

    for view in views:
        vh, vw = view.shape[:2]
        if min(vh, vw) < 32:
            continue
        scale_x = float(full_width) / float(vw)
        scale_y = float(full_height) / float(vh)
        scale_back = 0.5 * (scale_x + scale_y)
        sizes: list[int] = []

        if use_landmarker:
            try:
                from localsr.core.face_detection import landmarker_for

                detector = landmarker_for(store.path_for(FACE_DETECTOR_MODEL))
                faces = detector.detect(
                    np.ascontiguousarray(view[:, :, :3], dtype=np.uint8),
                    min_face=max(24.0, 0.035 * max(vh, vw)),
                    refine=False,
                )
                sources.add("landmarker")
                sizes = [max(1, int(round(max(f.box[2], f.box[3]) * scale_back))) for f in faces]
            except (ImportError, OSError, RuntimeError, ValueError, cv2.error):
                use_landmarker = False

        if not use_landmarker:
            cascade = _haar_cascade()
            if cascade is not None:
                sources.add("haar")
                gray = cv2.cvtColor(
                    np.ascontiguousarray(view[:, :, :3], dtype=np.uint8), cv2.COLOR_RGB2GRAY
                )
                min_px = max(24, int(round(0.04 * min(vh, vw))))
                sizes = _haar_face_sizes(cascade, gray, scale_back, min_px)
                if not sizes:
                    clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
                    sizes = _haar_face_sizes(cascade, clahe.apply(gray), scale_back, min_px)

        if len(sizes) > len(best_sizes):
            best_sizes = sizes

    source = "mixed" if len(sources) > 1 else next(iter(sources), "none")
    if not best_sizes:
        return 0, 0, 0, source
    return len(best_sizes), min(best_sizes), max(best_sizes), source


def _detect_text_readonly(view_rgb: np.ndarray) -> Any:
    """Detect lettering with the installed DBNet model (single-thread CPU) or the stroke fallback."""
    from localsr.core import diagnosis_measures as measures
    from localsr.core.model_catalog import TEXT_DETECTOR_MODEL

    store = _model_store()
    if store.is_installed(TEXT_DETECTOR_MODEL):
        try:
            import onnxruntime as ort

            from localsr.core.text_recovery import boxes_from_probability, probability_map

            model_path = store.path_for(TEXT_DETECTOR_MODEL)
            stat = model_path.stat()
            key = (str(model_path.resolve()), stat.st_size, stat.st_mtime_ns)
            with _TEXT_LOCK:
                if _TEXT_SESSION.get("key") != key:
                    ort.disable_telemetry_events()
                    opts = ort.SessionOptions()
                    opts.intra_op_num_threads = 1
                    opts.inter_op_num_threads = 1
                    opts.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
                    opts.log_severity_level = 3
                    sess = ort.InferenceSession(
                        os.fspath(model_path),
                        sess_options=opts,
                        providers=["CPUExecutionProvider"],
                    )
                    _TEXT_SESSION.clear()
                    _TEXT_SESSION.update(key=key, session=sess)
                session = _TEXT_SESSION["session"]
            prob = probability_map(session, view_rgb, long_side=640, min_short_side=320)
            boxes = [b for b in boxes_from_probability(prob, box_threshold=0.60) if b.score >= 0.65]
            if len(boxes) >= 2 or (len(boxes) == 1 and boxes[0].score >= 0.78):
                sev = measures._interp_clamped(
                    float(len(boxes)), [(1.0, 0.48), (3.0, 0.72), (7.0, 0.92)]
                )
                return measures.TextReading(sev, measures.level_for(sev), True, len(boxes), "dbnet")
            return measures.TextReading(0.0, "none", True, 0, "dbnet")
        except (ImportError, OSError, RuntimeError, ValueError):
            return measures.text_stroke_reading(view_rgb)
    return measures.text_stroke_reading(view_rgb)


def _measure_marks_on_crops(crops: list[np.ndarray], stop: Callable[[], None]) -> dict[str, Any]:
    """Lightweight dust/scratch check on the checked crops for Suggest's `marks_found` offer."""
    try:
        from localsr.core import dust_detect
    except ImportError:
        return {
            "severity": 0.0,
            "level": "none",
            "sure": False,
            "evidence": {
                "count": 0,
                "crops_with_marks": 0,
                "marks_per_megapixel": 0.0,
                "many": False,
            },
        }

    total_marks = 0
    crops_with_marks = 0
    checked_pixels = 0
    for crop in crops:
        stop()
        if min(crop.shape[:2]) < dust_detect.MEDIAN:
            continue
        checked_pixels += int(crop.shape[0]) * int(crop.shape[1])
        detection = dust_detect.detect_marks(
            crop, dust_detect.DEFAULT_SENSITIVITY, check_cancelled=stop
        )
        if detection.count > 0:
            total_marks += int(detection.count)
            crops_with_marks += 1

    checked_mp = checked_pixels / 1_000_000.0
    marks_per_mp = total_marks / max(checked_mp, 1e-6) if checked_pixels > 0 else 0.0
    many = total_marks >= 40 and marks_per_mp > 200.0
    if total_marks < 3:
        severity, level, sure = 0.0, "none", True
    elif total_marks < 6:
        severity, level, sure = 0.30, "slight", not many
    elif total_marks < 12:
        severity, level, sure = 0.55, "clear", not many
    else:
        severity, level, sure = 0.80, "strong", not many
    return {
        "severity": severity,
        "level": level,
        "sure": bool(sure),
        "evidence": {
            "count": int(total_marks),
            "crops_with_marks": int(crops_with_marks),
            "marks_per_megapixel": round(float(marks_per_mp), 1),
            "many": bool(many),
        },
    }


def _measure_glass_signal(glass_score: float | None) -> dict[str, Any]:
    """Reflection indicator from a diagnosis classifier head when available."""
    from localsr.core import diagnosis_measures as measures

    if glass_score is None:
        return {
            "severity": 0.0,
            "level": "none",
            "sure": False,
            "evidence": {"score": 0.0, "available": False},
        }
    score = float(min(max(glass_score, 0.0), 1.0))
    level = measures.level_for(score)
    return {
        "severity": round(score, 3),
        "level": level,
        "sure": bool(measures._away_from_boundary(score)),
        "evidence": {"score": round(score, 4), "available": True},
    }


def _stopper(cancel: Any) -> Callable[[], None]:
    if cancel is None:
        return lambda: None
    is_set = cancel.is_set if hasattr(cancel, "is_set") else cancel

    def stop() -> None:
        if is_set():
            raise InterruptedError("The check was cancelled.")

    return stop


class _CancelAdapter:
    def __init__(self, stop: Callable[[], None]) -> None:
        self._stop = stop

    def is_set(self) -> bool:
        try:
            self._stop()
        except InterruptedError:
            return True
        return False


def _measure_video_shake(
    greys: list[np.ndarray], full_size: tuple[int, int], fps: float
) -> dict[str, Any]:
    """Measure handheld camera jitter on up to 24 consecutive frames using `stabilise.py`."""
    import numpy as np

    from localsr.core import diagnosis_measures as measures
    from localsr.core.stabilise import measure_motion, smoothed_point

    if len(greys) < 6:
        return {
            "severity": 0.0,
            "level": "none",
            "sure": False,
            "evidence": {"jitter_ratio": 0.0, "smoothing": "medium"},
        }

    path = [np.zeros(3, dtype=np.float64)]
    tracked = 0
    for prev, curr in zip(greys[:24], greys[1:25], strict=False):
        if prev.shape != curr.shape:
            break
        if float(np.abs(prev.astype(np.float32) - curr.astype(np.float32)).mean()) > 32.0:
            break
        motion = measure_motion(prev, curr, full_size)
        if motion is None:
            path.append(path[-1].copy())
        else:
            tracked += 1
            cos_t, sin_t = math.cos(float(motion[0])), math.sin(float(motion[0]))
            rot = np.array([[cos_t, -sin_t], [sin_t, cos_t]])
            shift = rot @ path[-1][1:] + motion[1:]
            path.append(np.array([path[-1][0] + motion[0], shift[0], shift[1]], dtype=np.float64))

    if tracked < 4 or len(path) < 6:
        return {
            "severity": 0.0,
            "level": "none",
            "sure": True,
            "evidence": {"jitter_ratio": 0.0, "smoothing": "medium"},
        }

    arr = np.stack(path, axis=0)
    radius = max(2, min(12, round(0.5 * (fps if fps > 0 else 25.0))))
    short_side = float(max(1, min(full_size)))
    jitters = []
    for idx in range(len(arr)):
        smooth = smoothed_point(arr, idx, radius)
        delta = arr[idx] - smooth
        jitters.append(float(math.hypot(float(delta[1]), float(delta[2]))) / short_side)

    rms_jitter = float(np.sqrt(np.mean(np.square(jitters))))
    severity = measures._interp_clamped(
        rms_jitter,
        [(0.0, 0.0), (0.0022, 0.20), (0.0045, 0.45), (0.0085, 0.70), (0.015, 1.0)],
    )
    level = measures.level_for(severity)
    smoothing = "strong" if level == "strong" else "medium"
    return {
        "severity": severity,
        "level": level,
        "sure": measures._away_from_boundary(severity),
        "evidence": {"jitter_ratio": round(rms_jitter, 5), "smoothing": smoothing},
    }


def _unreadable_video_message(path: str) -> str:
    return f"{Path(path).name} is damaged or is not a video format LocalSR can read."


def _measure_video(
    path: str,
    *,
    max_crops: int,
    threads: int,
    model_path: str | os.PathLike | None,
    model_sha256: str | None,
    stop: Callable[[], None],
) -> Measurement:
    import av
    import numpy as np
    from PIL import Image

    from localsr.core import diagnosis_measures as measures
    from localsr.core.stabilise import tracking_grey
    from localsr.core.video_normalization import (
        Deinterlace,
        ScanCheck,
        check_scan,
        display_frames,
        flagged_field_order,
        inverse_telecine_available,
        square_pixel_width,
        stream_field_order,
    )

    try:
        require_ordinary_source(path)
    except ValueError as error:
        raise DiagnosisUnsupported("unreadable", str(error)) from error
    try:
        with open(path, "rb") as raw_stream:
            opened = os.fstat(raw_stream.fileno())
            identity = _identity(opened)
    except FileNotFoundError as error:
        raise DiagnosisUnsupported("missing", f"{Path(path).name} is no longer there.") from error
    except OSError as error:
        raise DiagnosisUnsupported("unreadable", f"{Path(path).name}: {error.strerror}") from error

    stop()
    try:
        container = av.open(path, options={"protocol_whitelist": "file"})
    except (av.FFmpegError, OSError, ValueError, EOFError) as error:
        raise DiagnosisUnsupported("unreadable", _unreadable_video_message(path)) from error

    with container:
        if not container.streams.video:
            raise DiagnosisUnsupported("unsupported", "This file has no video track.")
        stream = container.streams.video[0]
        ctx = stream.codec_context
        raw_w = int(getattr(ctx, "width", 0) or getattr(stream, "width", 0) or 0)
        raw_h = int(getattr(ctx, "height", 0) or getattr(stream, "height", 0) or 0)
        if raw_w <= 0 or raw_h <= 0:
            raise DiagnosisUnsupported("unreadable", _unreadable_video_message(path))
        try:
            shown_w = int(square_pixel_width(stream, raw_w))
        except ValueError as error:
            raise DiagnosisUnsupported("unsupported", str(error)) from error
        shown_h = raw_h
        try:
            require_pixel_budget(shown_w, shown_h)
        except ValueError as error:
            raise DiagnosisUnsupported("unsupported", TOO_LARGE_MESSAGE) from error
        if min(shown_w, shown_h) < MIN_SIDE:
            raise DiagnosisUnsupported(
                "unsupported", f"Videos smaller than {MIN_SIDE} pixels are not checked."
            )

        trc = getattr(ctx, "color_trc", None)
        trc_name = str(trc or "").lower()
        if trc in (16, 18) or any(
            tag in trc_name for tag in ("smpte2084", "2084", "arib-std-b67", "hlg")
        ):
            raise DiagnosisUnsupported("unsupported", "HDR videos are not checked yet.")

        fmt = getattr(ctx, "format", None)
        bit_depth = 8
        if fmt is not None and getattr(fmt, "components", None):
            try:
                bit_depth = int(fmt.components[0].bits)
            except (AttributeError, IndexError, TypeError, ValueError):
                bit_depth = 8

        rate = stream.average_rate or stream.guessed_rate
        fps = float(rate) if rate else 0.0

        raw_frames: list[av.VideoFrame] = []
        try:
            for frame in container.decode(stream):
                stop()
                raw_frames.append(frame)
                if len(raw_frames) >= VIDEO_CHECK_FRAMES:
                    break
        except InterruptedError:
            raise
        except (av.FFmpegError, OSError, ValueError, EOFError) as error:
            if not raw_frames:
                raise DiagnosisUnsupported("unreadable", _unreadable_video_message(path)) from error

        if not raw_frames:
            raise DiagnosisUnsupported("unreadable", _unreadable_video_message(path))
        stop()

        cancel_view = _CancelAdapter(stop)
        if inverse_telecine_available() and len(raw_frames) >= 6:
            scan_info = check_scan(raw_frames, cancel_event=cancel_view)
        else:
            order = flagged_field_order(raw_frames[0])
            if not order:
                hdr_order = stream_field_order(stream)
                order = hdr_order if hdr_order in ("tff", "bff") else ""
            scan_info = ScanCheck(
                "interlaced" if order else "progressive",
                order,
                len(raw_frames),
                len(raw_frames) if order else 0,
                0 if order else len(raw_frames),
                1.0 if order else 0.0,
            )
        stop()

        deint: Deinterlace | None = None
        if scan_info.kind == "film" and inverse_telecine_available():
            deint = Deinterlace(mode="film", parity=scan_info.field_order or "auto")
        elif scan_info.kind == "interlaced" or raw_frames[0].interlaced_frame:
            deint = Deinterlace(mode="frame", parity=scan_info.field_order or "auto")

        prog_frames = list(
            display_frames(
                container,
                stream,
                cancel_event=cancel_view,
                deinterlace=deint,
                decoded=raw_frames,
            )
        )
        if not prog_frames:
            prog_frames = raw_frames

        sample_indices = sorted({0, len(prog_frames) // 2, len(prog_frames) - 1})
        sampled_rgbs: list[np.ndarray] = []
        sampled_views: list[np.ndarray] = []
        small_lumas: list[np.ndarray] = []
        track_greys: list[np.ndarray] = []

        for idx, pframe in enumerate(prog_frames):
            if idx % 8 == 0:
                stop()
            need_full = idx in sample_indices
            need_temporal = idx < 32
            if not (need_full or need_temporal):
                continue
            rgb = pframe.to_ndarray(format="rgb24")
            if (rgb.shape[1], rgb.shape[0]) != (shown_w, shown_h):
                rgb = np.asarray(
                    Image.fromarray(rgb).resize((shown_w, shown_h), Image.Resampling.BILINEAR),
                    dtype=np.uint8,
                )
            if need_temporal:
                scale = min(1.0, 240.0 / float(max(shown_w, shown_h)))
                if scale < 1.0:
                    tw = max(16, round(shown_w * scale))
                    th = max(16, round(shown_h * scale))
                    small_rgb = np.asarray(
                        Image.fromarray(rgb).resize((tw, th), Image.Resampling.BILINEAR),
                        dtype=np.uint8,
                    )
                else:
                    small_rgb = rgb
                small_lumas.append(measures.luma_of(small_rgb))
                if idx < 25:
                    track_greys.append(tracking_grey(rgb))
            if need_full:
                sampled_rgbs.append(rgb)
                if max(shown_w, shown_h) > VIEW_MAX_EDGE:
                    vscale = VIEW_MAX_EDGE / float(max(shown_w, shown_h))
                    vw = max(1, round(shown_w * vscale))
                    vh = max(1, round(shown_h * vscale))
                    sampled_views.append(
                        np.asarray(
                            Image.fromarray(rgb).resize((vw, vh), Image.Resampling.BILINEAR),
                            dtype=np.uint8,
                        )
                    )
                else:
                    sampled_views.append(rgb)

    if not _same_file(opened, os.stat(path)):
        raise DiagnosisUnsupported("changed", "The video changed while it was checked.")

    rep_rgb = sampled_rgbs[len(sampled_rgbs) // 2]
    rep_view = sampled_views[len(sampled_views) // 2]
    rep_pil = Image.fromarray(rep_rgb)
    rep_photo = _Photo(rep_pil, 1, shown_w, shown_h, identity, None, None, None)
    try:
        luma_map, clipped_map = _maps(rep_photo)
        places = measures.place_crops(
            luma_map, clipped_map, shown_w, shown_h, crop=CROP_SIZE, count=max_crops
        )
        crops = _cut(rep_photo, places)
    finally:
        rep_pil.close()
    stop()

    rules_reading = _rules(crops, places, threads)
    if model_path is None:
        reading = replace(rules_reading, shadow_noise=None)
        sha256 = model_id = None
    else:
        sha256 = str(model_sha256).lower()
        try:
            net = _network(crops, os.fspath(model_path), sha256, threads)
        except _NetworkRuntimeUnavailable:
            reading = replace(rules_reading, shadow_noise=None)
            sha256 = model_id = None
        else:
            reading = _Reading(
                noise=net.noise,
                jpeg=net.jpeg,
                variance=net.variance,
                rules_jpeg=rules_reading.jpeg,
                ext_severity=net.ext_severity,
                content_probs=net.content_probs,
                glass_score=net.glass_score,
            )
            model_id = Path(model_path).stem
    stop()

    noise_readings = [
        measures.NoiseReading((s, s, s), t)
        for s, t in zip(
            rules_reading.noise,
            rules_reading.texture or [0.5] * len(rules_reading.noise),
            strict=False,
        )
    ]
    blur = measures.blur_reading(crops, rules_reading.noise)
    halos = measures.halo_reading(crops, rules_reading.noise)
    upscale = measures.upscale_reading(
        crops, shown_w, shown_h, is_video=True, noise_sigmas=rules_reading.noise
    )
    content = measures.content_reading(
        rep_view,
        crops,
        is_video=True,
        iso=None,
        jpeg_steps=rules_reading.jpeg,
        noise_readings=noise_readings,
        scan_kind=scan_info.kind,
        fps=fps,
        width=shown_w,
        height=shown_h,
    )
    blur, _, halos, upscale, content = _fuse_network_signals(
        reading,
        is_video=True,
        width=shown_w,
        height=shown_h,
        blur=blur,
        lowlight=None,
        halos=halos,
        upscale=upscale,
        content=content,
        scan_kind=scan_info.kind,
    )
    face_count, min_face_px, max_face_px, face_source = _detect_faces_readonly(
        sampled_views, shown_w, shown_h
    )
    flicker = measures.flicker_reading(small_lumas)
    shake = _measure_video_shake(track_greys, (shown_w, shown_h), fps)

    if scan_info.kind in ("film", "interlaced"):
        scan_sev, scan_lvl, scan_sure = 0.82, "strong", True
    elif scan_info.kind == "progressive":
        scan_sev, scan_lvl, scan_sure = 0.0, "none", True
    else:
        scan_sev, scan_lvl, scan_sure = 0.0, "none", False
    scan_defect = {
        "severity": scan_sev,
        "level": scan_lvl,
        "sure": scan_sure,
        "evidence": {
            "scan": scan_info.kind,
            "field_order": scan_info.field_order,
            "duplicates": bool(scan_info.duplicates),
            "fps": round(fps, 3),
        },
    }

    signals = _SceneSignals(
        is_video=True,
        width=shown_w,
        height=shown_h,
        blur=blur,
        halos=halos,
        upscale=upscale,
        content=content,
        face_count=face_count,
        min_face_px=min_face_px,
        max_face_px=max_face_px,
        face_detector_source=face_source,
        scan=scan_defect,
        flicker=(flicker, bit_depth),
        shake=shake,
    )
    return Measurement(path, identity, None, None, places, reading, sha256, model_id, signals)


def measure_photo(
    path: str | os.PathLike,
    *,
    max_crops: int = MAX_CROPS,
    threads: int = 2,
    model_path: str | os.PathLike | None = None,
    model_sha256: str | None = None,
    cancel: Any = None,
) -> Measurement:
    """Decode, place the crops and read them, by the rules or with the network."""
    if not isinstance(max_crops, int) or not 1 <= max_crops <= MAX_CROPS:
        raise ValueError(f"max_crops must be between 1 and {MAX_CROPS}.")
    if not isinstance(threads, int) or threads < 1:
        raise ValueError("threads must be at least 1.")
    if model_path is not None and not model_sha256:
        raise ValueError("A model needs its SHA-256.")
    from localsr.core import diagnosis_measures as measures

    stop = _stopper(cancel)
    stop()
    path = os.fspath(path)
    if is_video_input(path):
        return _measure_video(
            path,
            max_crops=max_crops,
            threads=threads,
            model_path=model_path,
            model_sha256=model_sha256,
            stop=stop,
        )
    photo = _open(path, stop)
    try:
        luma_map, clipped_map = _maps(photo)
        places = measures.place_crops(
            luma_map, clipped_map, photo.width, photo.height, crop=CROP_SIZE, count=max_crops
        )
        stop()
        crops = _cut(photo, places)
        view_rgb = _view_rgb(photo)
    finally:
        photo.image.close()
    stop()
    rules_reading = _rules(crops, places, threads)
    if model_path is None:
        reading = rules_reading
        sha256 = model_id = None
    else:
        sha256 = str(model_sha256).lower()
        try:
            net = _network(crops, os.fspath(model_path), sha256, threads)
        except _NetworkRuntimeUnavailable:
            reading = rules_reading
            sha256 = model_id = None
        else:
            reading = _Reading(
                noise=net.noise,
                jpeg=net.jpeg,
                variance=net.variance,
                rules_jpeg=rules_reading.jpeg,
                ext_severity=net.ext_severity,
                content_probs=net.content_probs,
                glass_score=net.glass_score,
            )
            model_id = Path(model_path).stem
    stop()

    noise_readings = [
        measures.NoiseReading((s, s, s), t)
        for s, t in zip(
            rules_reading.noise,
            rules_reading.texture or [0.5] * len(rules_reading.noise),
            strict=False,
        )
    ]
    lowlight = measures.lowlight_reading(luma_map)
    halos = measures.halo_reading(crops, rules_reading.noise)
    upscale = measures.upscale_reading(
        crops, photo.width, photo.height, is_video=False, noise_sigmas=rules_reading.noise
    )
    content = measures.content_reading(
        view_rgb,
        crops,
        is_video=False,
        iso=photo.iso,
        jpeg_steps=rules_reading.jpeg,
        noise_readings=noise_readings,
        width=photo.width,
        height=photo.height,
    )
    shadow_noise = rules_reading.shadow_noise if content.kind == "photo" else None
    reading = replace(reading, shadow_noise=shadow_noise)
    textures = rules_reading.texture or [1.0] * len(crops)
    quad_noise = [shadow_noise is not None or t <= 0.80 for t in textures]
    blur = measures.blur_reading(crops, rules_reading.noise, quadrature_noise=quad_noise)
    blur, lowlight, halos, upscale, content = _fuse_network_signals(
        reading,
        is_video=False,
        width=photo.width,
        height=photo.height,
        blur=blur,
        lowlight=lowlight,
        halos=halos,
        upscale=upscale,
        content=content,
    )
    text = _detect_text_readonly(view_rgb)
    face_count, min_face_px, max_face_px, face_source = _detect_faces_readonly(
        [view_rgb], photo.width, photo.height
    )
    marks_found = _measure_marks_on_crops(crops, stop)
    glass = _measure_glass_signal(reading.glass_score)
    signals = _SceneSignals(
        is_video=False,
        width=photo.width,
        height=photo.height,
        blur=blur,
        halos=halos,
        upscale=upscale,
        content=content,
        face_count=face_count,
        min_face_px=min_face_px,
        max_face_px=max_face_px,
        face_detector_source=face_source,
        lowlight=lowlight,
        text=text,
        marks_found=marks_found,
        glass=glass,
    )
    return Measurement(
        path,
        photo.identity,
        photo.iso,
        photo.quality,
        places,
        reading,
        sha256,
        model_id,
        signals,
    )


def _fuse_network_signals(
    reading: _Reading,
    *,
    is_video: bool,
    width: int,
    height: int,
    blur: Any,
    lowlight: Any,
    halos: Any,
    upscale: Any,
    content: Any,
    scan_kind: str = "",
) -> tuple[Any, Any, Any, Any, Any]:
    """Blend optional v3 ONNX heads (`extended_severity`, `content_probs`) with analytical guards."""
    from localsr.core import diagnosis_measures as measures

    if reading.ext_severity is not None:
        n_blur, n_low, n_halo, n_prior_up = reading.ext_severity
        # Protect selective-focus bokeh: only fuse network blur when not guarded by sharp crops.
        if not (blur.sharp_crops >= 2 or (blur.level == "none" and blur.sharp_crops >= 1)):
            b_sev = round(0.55 * n_blur + 0.45 * blur.severity, 3)
            b_lvl = measures.level_for(b_sev)
            blur = measures.BlurReading(
                b_sev,
                b_lvl,
                measures._away_from_boundary(b_sev),
                "defocus" if b_lvl != "none" and blur.kind == "none" else blur.kind,
                blur.sharp_crops,
                blur.blurred_crops,
            )
        if lowlight is not None and lowlight.sure:
            l_sev = round(0.55 * n_low + 0.45 * lowlight.severity, 3)
            lowlight = measures.LowlightReading(
                l_sev,
                measures.level_for(l_sev),
                measures._away_from_boundary(l_sev),
                lowlight.median_luma,
                lowlight.dark_share,
            )
        h_sev = round(0.60 * n_halo + 0.40 * halos.severity, 3)
        halos = measures.HaloReading(
            h_sev,
            measures.level_for(h_sev),
            measures._away_from_boundary(h_sev),
            halos.overshoot,
            halos.rim_crops,
        )
        if n_prior_up >= 0.52 and not upscale.already_upscaled:
            mp = upscale.megapixels
            short_side = min(width, height)
            if (is_video and short_side >= 720) or (not is_video and mp >= 2.0):
                upscale = measures.UpscaleReading(
                    0.0, "none", True, 1, "already_upscaled", True, mp, upscale.hf_ratio
                )
            elif upscale.recommended_scale == 4:
                upscale = measures.UpscaleReading(
                    0.55,
                    "clear",
                    True,
                    2,
                    "already_upscaled_small",
                    True,
                    mp,
                    upscale.hf_ratio,
                )

    if reading.content_probs is not None and scan_kind not in ("interlaced", "film"):
        classes = ("photo", "illustration", "film", "old_video")
        best_idx = int(max(range(4), key=lambda i: reading.content_probs[i]))
        best_prob = float(reading.content_probs[best_idx])
        pred_kind = classes[best_idx]
        if not is_video and pred_kind == "old_video":
            pred_kind = "photo"
        if best_prob >= 0.58:
            c_sev = 0.0 if pred_kind == "photo" else round(min(0.96, best_prob), 3)
            content = measures.ContentReading(
                c_sev,
                measures.level_for(c_sev),
                True,
                pred_kind,
                content.subkind,
                content.monochrome,
                content.tone,
                pred_kind == "film" or content.film_grain,
            )
    return blur, lowlight, halos, upscale, content


def _attach_scene_signals(
    defects: dict[str, Any], signals: _SceneSignals, calibration: Calibration
) -> None:
    defects["blur"] = {
        "severity": signals.blur.severity,
        "level": signals.blur.level,
        "sure": signals.blur.sure,
        "evidence": {
            "kind": signals.blur.kind,
            "sharp_crops": signals.blur.sharp_crops,
            "blurred_crops": signals.blur.blurred_crops,
        },
    }
    defects["halos"] = {
        "severity": signals.halos.severity,
        "level": signals.halos.level,
        "sure": signals.halos.sure,
        "evidence": {
            "overshoot": signals.halos.overshoot,
            "rim_crops": signals.halos.rim_crops,
        },
    }
    defects["upscale"] = {
        "severity": signals.upscale.severity,
        "level": signals.upscale.level,
        "sure": signals.upscale.sure,
        "evidence": {
            "recommended_scale": signals.upscale.recommended_scale,
            "reason": signals.upscale.reason,
            "already_upscaled": signals.upscale.already_upscaled,
            "width": signals.width,
            "height": signals.height,
            "long_side": max(signals.width, signals.height),
            "megapixels": signals.upscale.megapixels,
            "hf_ratio": signals.upscale.hf_ratio,
        },
    }
    defects["content"] = {
        "severity": signals.content.severity,
        "level": signals.content.level,
        "sure": signals.content.sure,
        "evidence": {
            "kind": signals.content.kind,
            "subkind": signals.content.subkind,
            "monochrome": signals.content.monochrome,
            "tone": signals.content.tone,
            "film_grain": signals.content.film_grain,
            "media": "video" if signals.is_video else "image",
        },
    }

    if signals.face_count <= 0:
        defects["faces"] = {
            "severity": 0.0,
            "level": "none",
            "sure": signals.face_detector_source != "none",
            "evidence": {
                "count": 0,
                "min_face_px": 0,
                "max_face_px": 0,
                "needs_restore": False,
                "source": signals.face_detector_source,
            },
        }
    else:
        degraded = (
            defects["noise"]["severity"] >= calibration.boundaries["slight"]
            or defects["jpeg"]["severity"] >= calibration.boundaries["slight"]
            or signals.blur.severity >= calibration.boundaries["slight"]
        )
        enlarging = signals.upscale.recommended_scale >= 2
        needs_restore = (
            signals.min_face_px < 220 or degraded or (enlarging and signals.min_face_px < 380)
        )
        if needs_restore:
            face_sev = 0.80 if (signals.min_face_px < 120 or degraded) else 0.58
            face_lvl = calibration.level(face_sev)
        else:
            face_sev = 0.28
            face_lvl = "slight"
        defects["faces"] = {
            "severity": round(face_sev, 3),
            "level": face_lvl,
            "sure": True,
            "evidence": {
                "count": signals.face_count,
                "min_face_px": signals.min_face_px,
                "max_face_px": signals.max_face_px,
                "needs_restore": bool(needs_restore),
                "source": signals.face_detector_source,
            },
        }

    if signals.is_video:
        if signals.scan is not None:
            defects["scan"] = signals.scan
        if signals.flicker is not None:
            flicker_reading, bit_depth = signals.flicker
            defects["flicker"] = {
                "severity": flicker_reading.severity,
                "level": flicker_reading.level,
                "sure": flicker_reading.sure,
                "evidence": {
                    "step_log": flicker_reading.step_log,
                    "bit_depth": int(bit_depth),
                },
            }
        if signals.shake is not None:
            defects["shake"] = signals.shake
    else:
        if signals.lowlight is not None:
            defects["lowlight"] = {
                "severity": signals.lowlight.severity,
                "level": signals.lowlight.level,
                "sure": signals.lowlight.sure,
                "evidence": {
                    "median_luma": signals.lowlight.median_luma,
                    "dark_share": signals.lowlight.dark_share,
                },
            }
        if signals.text is not None:
            defects["text"] = {
                "severity": signals.text.severity,
                "level": signals.text.level,
                "sure": signals.text.sure,
                "evidence": {
                    "line_count": signals.text.line_count,
                    "source": signals.text.source,
                },
            }
        is_mono = bool(signals.content.monochrome)
        defects["monochrome"] = {
            "severity": (0.9 if signals.content.tone == "bw" else 0.75) if is_mono else 0.0,
            "level": "strong" if is_mono else "none",
            "sure": True,
            "evidence": {
                "monochrome": is_mono,
                "tone": signals.content.tone,
            },
        }
        if signals.marks_found is not None:
            defects["marks_found"] = signals.marks_found
        if signals.glass is not None:
            defects["glass"] = signals.glass


def assess(measurement: Measurement, calibration: Calibration) -> dict[str, Any]:
    """The `diagnosis` payload of a measurement, without `elapsed_seconds`."""
    if measurement.model_sha256 is None:
        curves, variance_max = calibration.curves, None
    else:
        entry = calibration.network.get(measurement.model_sha256)
        if entry is None:
            raise DiagnosisUnsupported(
                "model", "This version of LocalSR has no calibration for the check's model."
            )
        # Hybrid mode: the network reads noise, the rules read JPEG. Cached network-only
        # measurements (diagnosis_eval) lack `rules_jpeg` and keep the network's curves.
        if measurement.reading.rules_jpeg is not None:
            curves = {"noise": entry["curves"]["noise"], "jpeg": calibration.curves["jpeg"]}
            variance_max = {"noise": entry["variance_max"]["noise"]}
        else:
            curves, variance_max = entry["curves"], entry["variance_max"]
    defects, per_crop = _defects(
        measurement.reading,
        calibration,
        curves,
        measurement.quality,
        measurement.iso,
        variance_max,
    )
    if measurement.signals is not None:
        _attach_scene_signals(defects, measurement.signals, calibration)
    regions = [
        {
            "x": place.x,
            "y": place.y,
            "size": place.size,
            "noise": round(per_crop["noise"][i], 3),
            "jpeg": round(per_crop["jpeg"][i], 3),
        }
        for i, place in enumerate(measurement.places)
    ]
    return {
        "media_path": measurement.media_path,
        "file_identity": measurement.identity,
        "schema": SCHEMA,
        "preprocessing": PREPROCESSING,
        "model_id": measurement.model_id,
        "calibration": calibration.version,
        "defects": defects,
        "regions": regions,
    }


def check_photo(
    path: str | os.PathLike,
    *,
    max_crops: int = MAX_CROPS,
    threads: int = 2,
    model_path: str | os.PathLike | None = None,
    model_sha256: str | None = None,
    cancel: Any = None,
) -> dict[str, Any]:
    """Check one photo; returns the `data` of the `diagnosis` message (design 8.2) without
    `request_id` and `generation`.

    Raises `DiagnosisUnsupported` for a photo the check does not look at, and InterruptedError
    when ``cancel`` (an Event, or a function returning True) is set between its stages.
    """
    started = time.perf_counter()
    calibration = load_calibration()
    if model_path is not None and not model_sha256:
        raise ValueError("A model needs its SHA-256.")
    if model_path is not None and str(model_sha256).lower() not in calibration.network:
        raise DiagnosisUnsupported(
            "model", "This version of LocalSR has no calibration for the check's model."
        )
    measurement = measure_photo(
        path,
        max_crops=max_crops,
        threads=threads,
        model_path=model_path,
        model_sha256=model_sha256,
        cancel=cancel,
    )
    payload = assess(measurement, calibration)
    payload["elapsed_seconds"] = round(time.perf_counter() - started, 3)
    return payload
