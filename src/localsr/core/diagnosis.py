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
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from localsr.core.image_formats import (
    PILLOW_INPUT_FORMATS,
    is_raw_input,
    is_system_decoded,
    is_video_input,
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
        shown_w, shown_h = measures.oriented_size(width, height, orientation)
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

    def noise(index: int) -> measures.NoiseReading:
        return measures.noise_sigma(crops[index], offset(places[index]))

    if threads > 1 and len(crops) > 1:
        with ThreadPoolExecutor(max_workers=threads, thread_name_prefix="diagnosis") as pool:
            readings = list(pool.map(noise, range(len(crops))))
    else:
        readings = [noise(i) for i in range(len(crops))]
    return _Reading(
        noise=[r.mean_sigma for r in readings],
        jpeg=jpeg,
        texture=[r.texture_ratio for r in readings],
    )


_SESSION_LOCK = threading.Lock()
_SESSION: dict[str, Any] = {}


def _session(model_path: str, sha256: str, threads: int):
    try:
        import onnxruntime as ort
    except ImportError as error:
        raise DiagnosisUnsupported(
            "model", "This engine cannot run the check's model: ONNX Runtime is missing."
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
        ort.disable_telemetry_events()
        options = ort.SessionOptions()
        options.intra_op_num_threads = threads
        options.inter_op_num_threads = 1
        options.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
        options.log_severity_level = 3
        try:
            session = ort.InferenceSession(
                os.fspath(model_path), sess_options=options, providers=["CPUExecutionProvider"]
            )
        except Exception as error:  # noqa: BLE001 - ONNX Runtime raises its own types
            raise DiagnosisUnsupported("model", "The check's model could not be loaded.") from error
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
    wanted = ["severity"] + (["log_variance"] if "log_variance" in names else [])
    feed = _network_input(crops, inputs[0].shape[0])
    try:
        results = session.run(wanted, {"crops": feed})
    except Exception as error:  # noqa: BLE001 - ONNX Runtime raises its own types
        raise DiagnosisUnsupported("model", "The check's model failed on this photo.") from error
    n = len(crops)
    severity = np.asarray(results[0], dtype=np.float64)
    if severity.ndim != 2 or severity.shape[1] != 2 or severity.shape[0] < n:
        raise DiagnosisUnsupported("model", "The check's model gave an unexpected answer.")
    if not np.isfinite(severity[:n]).all():
        raise DiagnosisUnsupported("model", "The check's model gave an unexpected answer.")
    variance = None
    if len(results) > 1:
        log_variance = np.asarray(results[1], dtype=np.float64)[:n]
        variance = {
            name: [float(v) for v in np.exp(np.clip(log_variance[:, i], -30, 30))]
            for i, name in enumerate(DEFECTS)
        }
    return _Reading(
        noise=[float(v) for v in severity[:n, 0]],
        jpeg=[float(v) for v in severity[:n, 1]],
        variance=variance,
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
class Measurement:
    """What a check read from a photo before calibration: enough to calibrate it again."""

    media_path: str
    identity: dict[str, int]
    iso: int | None
    quality: int | None
    places: list[measures.Crop]
    reading: _Reading
    model_sha256: str | None = None
    model_id: str | None = None


def _stopper(cancel: Any) -> Callable[[], None]:
    if cancel is None:
        return lambda: None
    is_set = cancel.is_set if hasattr(cancel, "is_set") else cancel

    def stop() -> None:
        if is_set():
            raise InterruptedError("The check was cancelled.")

    return stop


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
    photo = _open(path, stop)
    try:
        luma_map, clipped_map = _maps(photo)
        places = measures.place_crops(
            luma_map, clipped_map, photo.width, photo.height, crop=CROP_SIZE, count=max_crops
        )
        stop()
        crops = _cut(photo, places)
    finally:
        photo.image.close()
    stop()
    if model_path is None:
        reading = _rules(crops, places, threads)
        sha256 = model_id = None
    else:
        sha256 = str(model_sha256).lower()
        net = _network(crops, os.fspath(model_path), sha256, threads)
        _, rules_jpeg = _grid_steps(crops, places)
        reading = _Reading(
            noise=net.noise,
            jpeg=net.jpeg,
            variance=net.variance,
            rules_jpeg=rules_jpeg,
        )
        model_id = Path(model_path).stem
    stop()
    return Measurement(
        path, photo.identity, photo.iso, photo.quality, places, reading, sha256, model_id
    )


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
