#!/usr/bin/env python3
"""Make, fit and gate the photo check (docs/design/autopilot.md, sections 5 and 7.1, 7.2).

    ladder   --sources DIR --out DIR
             Clean scenes (each source photo reduced 4x, and 6x for a second clean view) and
             the synthetic ladder rendered from them, with its manifest (`manifest.jsonl`).
    measure  --manifest FILE [--cache FILE] [--model FILE --sha256 HEX] [--threads 2]
             The raw readings of every picture in a manifest, kept in a cache (JSON lines)
             that later runs resume from.
    fit      --manifest FILE [--cache FILE] [--out FILE] [--model FILE --sha256 HEX]
             Fits the calibration on the manifest's `fit` split and writes it, with a record
             of the data and the command that made it. One command refits it. With a model,
             fits that network's entry (curves, variance bands) and keeps the rest.
    gate     7.1|7.2 --manifest FILE [--cache FILE] [--calibration FILE] [--split NAME]
             The design's gates as checks with their pass marks; exits 1 when one fails.
    speed    PHOTO... [--repeat N] [--threads 2]
             Cold (a fresh process; import, then the first check) and warm times.

The manifest is shared with the labelling page: JSON lines, an optional first line
``{"manifest": 1, ...}`` describing the set, then one picture per line:

    id        unique within the set
    file      path, relative to the manifest's folder or absolute
    sha256    of the file
    scene     what was photographed; splits are by scene, never by file
    split     fit | held-out (synthetic); tuning | validation | sealed (real)
    set       synthetic | failure-case | ladder | mix | lookalike | resave
    device    camera or phone ("synthetic" for renders)
    route     how the file got here: camera-jpeg, resave-q50, messenger-whatsapp, ...
    lineage   the original capture every export and re-save of it shares

AP-data's `real_manifest.jsonl` (schema localsr-autopilot-real/1) is read as it is: its `path`
is the file, its `everyday` set is the mix, a `ladder` row's scene is the ladder and its `iso`
the step, and a `lookalike` row imitates each defect its labels mark `none`.
    labels    {"noise": level, "jpeg": level}: the owner's levels (real), or the anchor levels
              of the recipe (synthetic); a missing key means not labelled
    label_source  owner | synthetic-anchor
    loo       {"noise": x, "jpeg": y}: leave-one-out distance (synthetic), RMS in 0..255 levels
    recipe    what was done to a synthetic picture, exactly
    ladder    {"id": ..., "iso": ...}: one step of a real ISO ladder
    lookalike noise | jpeg: a picture that looks like that defect and is not it
    tags      free words: texture, night, sky, ...
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import io
import json
import os
import subprocess
import sys
import time
import zlib
from dataclasses import asdict
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageOps

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from localsr.core import diagnosis  # noqa: E402
from localsr.core import diagnosis_measures as measures  # noqa: E402

LEVELS = diagnosis.LEVELS
# Anchor levels of the synthetic ladder (a stand-in for the owner's labels until they exist):
# noise by its leave-one-out RMS in 0..255 levels, JPEG by the lowest quality in the chain.
NOISE_ANCHORS = (2.0, 5.0, 10.0)
JPEG_ANCHORS = (90, 70, 40)
GAUSS_SIGMAS = (1, 2, 3, 5, 8, 12, 18, 25)
CAMERA_STRENGTHS = (2, 4, 8, 14, 22, 32)
SINGLE_QUALITIES = (90, 80, 70, 60, 50, 40, 30, 20, 10)
# Scenes kept out of the fit (held out for gate 7.1); new sources are split by a hash.
HELD_OUT = frozenset(
    {
        "gravel-stones",
        "foliage-tuermchen",
        "bark-oak",
        "fabric-swatches",
        "sky-hagonoy",
        "night-price-building",
        "plaque-jacobins",
        "landscape-dove-lake",
        "squirrel-quebec",
    }
)
TEXTURE = ("gravel", "foliage", "sand", "bark", "grass", "fabric", "textile", "squirrel")
NOT_SCENES = frozenset({"strawberries-iso125-camera", "strawberries-iso12800-camera"})


# Statistics ------------------------------------------------------------------------------


def ranks(values: list[float]) -> np.ndarray:
    """Ranks from 1, ties sharing their mean rank."""
    data = np.asarray(values, dtype=np.float64)
    order = np.argsort(data, kind="stable")
    result = np.empty(len(data), dtype=np.float64)
    sorted_values = data[order]
    start = 0
    while start < len(data):
        end = start
        while end + 1 < len(data) and sorted_values[end + 1] == sorted_values[start]:
            end += 1
        result[order[start : end + 1]] = (start + end) / 2.0 + 1.0
        start = end + 1
    return result


def spearman(a: list[float], b: list[float]) -> float:
    if len(a) < 3:
        return float("nan")
    ra, rb = ranks(a), ranks(b)
    ra, rb = ra - ra.mean(), rb - rb.mean()
    denominator = float(np.sqrt((ra * ra).sum() * (rb * rb).sum()))
    return float((ra * rb).sum() / denominator) if denominator else float("nan")


def auroc(scores: list[float], positive: list[bool]) -> float:
    """Area under the ROC curve (Mann-Whitney), ties counted half."""
    pos = [s for s, p in zip(scores, positive, strict=True) if p]
    neg = [s for s, p in zip(scores, positive, strict=True) if not p]
    if not pos or not neg:
        return float("nan")
    r = ranks(pos + neg)
    return float((r[: len(pos)].sum() - len(pos) * (len(pos) + 1) / 2) / (len(pos) * len(neg)))


def wilson(successes: int, total: int, z: float = 1.96) -> tuple[float, float]:
    if total == 0:
        return float("nan"), float("nan")
    p = successes / total
    centre = (p + z * z / (2 * total)) / (1 + z * z / total)
    half = z * np.sqrt(p * (1 - p) / total + z * z / (4 * total * total)) / (1 + z * z / total)
    return float(centre - half), float(centre + half)


# Manifest and cache ----------------------------------------------------------------------


def read_manifest(path: Path) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    header: dict[str, Any] = {}
    items = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines()):
        if not line.strip():
            continue
        entry = json.loads(line)
        if number == 0 and "manifest" in entry:
            header = entry
            continue
        # AP-data's real_manifest.jsonl names the file `path` and the everyday mix `everyday`.
        if "file" not in entry and "path" in entry:
            entry["file"] = entry["path"]
        for key in ("id", "file", "scene", "split", "set"):
            if key not in entry:
                raise ValueError(f"{path}: item {entry.get('id', number)} has no {key!r}.")
        if entry["set"] == "everyday":
            entry["set"] = "mix"
        if entry["set"] == "ladder" and "ladder" not in entry and entry.get("iso"):
            entry["ladder"] = {"id": entry["scene"], "iso": entry["iso"]}
        file = Path(entry["file"])
        entry["path"] = str(file if file.is_absolute() else path.parent / file)
        items.append(entry)
    ids = [item["id"] for item in items]
    if len(ids) != len(set(ids)):
        raise ValueError(f"{path}: ids repeat.")
    return header, items


def portable(text: str) -> str:
    """A path or command for a file that ships: absolute paths cut to their last three parts,
    so no home folder or user name is recorded."""
    words = []
    for word in str(text).split(" "):
        path = Path(word)
        words.append("/".join(path.parts[-3:]) if path.is_absolute() else word)
    return " ".join(words)


def sha256_of(path: str | Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _signals_record(signals: diagnosis._SceneSignals | None) -> dict[str, Any] | None:
    if signals is None:
        return None
    return {
        "is_video": signals.is_video,
        "width": signals.width,
        "height": signals.height,
        "blur": asdict(signals.blur),
        "halos": asdict(signals.halos),
        "upscale": asdict(signals.upscale),
        "content": asdict(signals.content),
        "face_count": signals.face_count,
        "min_face_px": signals.min_face_px,
        "max_face_px": signals.max_face_px,
        "face_detector_source": signals.face_detector_source,
        "lowlight": asdict(signals.lowlight) if signals.lowlight is not None else None,
        "text": asdict(signals.text) if signals.text is not None else None,
        "scan": signals.scan,
        "flicker": (
            [asdict(signals.flicker[0]), int(signals.flicker[1])]
            if signals.flicker is not None
            else None
        ),
        "shake": signals.shake,
        "marks_found": signals.marks_found,
        "glass": signals.glass,
    }


def _signals_of(raw: dict[str, Any] | None) -> diagnosis._SceneSignals | None:
    if raw is None:
        return None
    flicker_raw = raw.get("flicker")
    flicker = (
        (measures.FlickerReading(**flicker_raw[0]), int(flicker_raw[1]))
        if flicker_raw is not None
        else None
    )
    return diagnosis._SceneSignals(
        is_video=bool(raw["is_video"]),
        width=int(raw["width"]),
        height=int(raw["height"]),
        blur=measures.BlurReading(**raw["blur"]),
        halos=measures.HaloReading(**raw["halos"]),
        upscale=measures.UpscaleReading(**raw["upscale"]),
        content=measures.ContentReading(**raw["content"]),
        face_count=int(raw["face_count"]),
        min_face_px=int(raw["min_face_px"]),
        max_face_px=int(raw["max_face_px"]),
        # Old caches record whether a detector ran, without identifying it.
        face_detector_source=raw.get("face_detector_source")
        or ("unknown" if raw.get("face_detector_ran") else "none"),
        lowlight=measures.LowlightReading(**raw["lowlight"])
        if raw.get("lowlight") is not None
        else None,
        text=measures.TextReading(**raw["text"]) if raw.get("text") is not None else None,
        scan=raw.get("scan"),
        flicker=flicker,
        shake=raw.get("shake"),
        marks_found=raw.get("marks_found"),
        glass=raw.get("glass"),
    )


def measurement_record(item_id: str, m: diagnosis.Measurement) -> dict[str, Any]:
    r = m.reading
    reading: dict[str, Any] = {
        "noise": r.noise,
        "jpeg": r.jpeg,
        "texture": r.texture,
        "variance": r.variance,
    }
    if r.rules_jpeg is not None:
        reading["rules_jpeg"] = r.rules_jpeg
    if r.shadow_noise is not None:
        reading["shadow_noise"] = r.shadow_noise
    if r.ext_severity is not None:
        reading["ext_severity"] = list(r.ext_severity)
    if r.content_probs is not None:
        reading["content_probs"] = list(r.content_probs)
    if r.glass_score is not None:
        reading["glass_score"] = r.glass_score
    record: dict[str, Any] = {
        "id": item_id,
        "model_sha256": m.model_sha256,
        "model_id": m.model_id,
        "identity": m.identity,
        "iso": m.iso,
        "quality": m.quality,
        "places": [[p.x, p.y, p.size] for p in m.places],
        "reading": reading,
    }
    if m.signals is not None:
        record["signals"] = _signals_record(m.signals)
    return record


def measurement_of(record: dict[str, Any], path: str) -> diagnosis.Measurement:
    r = record["reading"]
    ext = r.get("ext_severity")
    probs = r.get("content_probs")
    return diagnosis.Measurement(
        media_path=path,
        identity=record["identity"],
        iso=record["iso"],
        quality=record["quality"],
        places=[measures.Crop(*p) for p in record["places"]],
        reading=diagnosis._Reading(
            noise=r["noise"],
            jpeg=r["jpeg"],
            texture=r["texture"],
            variance=r["variance"],
            rules_jpeg=r.get("rules_jpeg"),
            shadow_noise=r.get("shadow_noise"),
            ext_severity=tuple(ext) if ext is not None else None,
            content_probs=tuple(probs) if probs is not None else None,
            glass_score=r.get("glass_score"),
        ),
        model_sha256=record["model_sha256"],
        model_id=record["model_id"],
        signals=_signals_of(record.get("signals")),
    )


def default_cache(manifest: Path, model_sha256: str | None) -> Path:
    tag = "rules" if not model_sha256 else model_sha256[:12]
    return manifest.with_name(f"{manifest.stem}.measured-{tag}.jsonl")


def measure_all(
    manifest: Path,
    items: list[dict[str, Any]],
    cache: Path,
    *,
    model: str | None = None,
    sha256: str | None = None,
    threads: int = 2,
) -> dict[str, dict[str, Any]]:
    """Readings per item id, measuring only what the cache does not hold yet."""
    done: dict[str, dict[str, Any]] = {}
    if cache.exists():
        for line in cache.read_text(encoding="utf-8").splitlines():
            if line.strip():
                record = json.loads(line)
                done[record["id"]] = record
    todo = [item for item in items if item["id"] not in done]
    started = time.perf_counter()
    with cache.open("a", encoding="utf-8") as stream:
        for count, item in enumerate(todo, 1):
            try:
                m = diagnosis.measure_photo(
                    item["path"], threads=threads, model_path=model, model_sha256=sha256
                )
                record = measurement_record(item["id"], m)
            except diagnosis.DiagnosisUnsupported as error:
                record = {
                    "id": item["id"],
                    "error": {"reason": error.reason, "message": error.message},
                }
            stream.write(json.dumps(record) + "\n")
            stream.flush()
            done[item["id"]] = record
            if count % 50 == 0 or count == len(todo):
                rate = (time.perf_counter() - started) / count
                print(f"  measured {count}/{len(todo)} ({rate:.2f} s each)", flush=True)
    return done


def assessed(
    items: list[dict[str, Any]],
    records: dict[str, dict[str, Any]],
    calibration: diagnosis.Calibration,
) -> list[tuple[dict[str, Any], dict[str, Any] | None]]:
    out = []
    for item in items:
        record = records.get(item["id"])
        if record is None or "error" in record:
            out.append((item, None))
            continue
        out.append((item, diagnosis.assess(measurement_of(record, item["path"]), calibration)))
    return out


# The ladder ------------------------------------------------------------------------------


def srgb_to_linear(values: np.ndarray) -> np.ndarray:
    v = values / 255.0
    return np.where(v <= 0.04045, v / 12.92, ((v + 0.055) / 1.055) ** 2.4)


def linear_to_srgb(values: np.ndarray) -> np.ndarray:
    v = np.clip(values, 0.0, 1.0)
    return 255.0 * np.where(v <= 0.0031308, v * 12.92, 1.055 * v ** (1 / 2.4) - 0.055)


def to_uint8(values: np.ndarray) -> np.ndarray:
    return np.clip(np.rint(values), 0, 255).astype(np.uint8)


def gauss_noise(rgb: np.ndarray, sigma: float, seed: int) -> np.ndarray:
    rng = np.random.default_rng(seed)
    return to_uint8(rgb.astype(np.float32) + rng.normal(0.0, sigma, rgb.shape).astype(np.float32))


def _gauss(field: np.ndarray, sigma: float) -> np.ndarray:
    """Gaussian blur of an (h, w) field, edges mirrored."""
    radius = max(1, int(round(3 * sigma)))
    x = np.arange(-radius, radius + 1)
    kernel = np.exp(-(x * x) / (2 * sigma * sigma))
    kernel /= kernel.sum()
    padded = np.pad(field, radius, mode="reflect")
    rows = sum(k * padded[:, i : i + field.shape[1]] for i, k in enumerate(kernel))
    return sum(k * rows[i : i + field.shape[0], :] for i, k in enumerate(kernel))


def _blur(field: np.ndarray, sigma: float) -> np.ndarray:
    """Gaussian blur of an (h, w) field, renormalised to unit standard deviation."""
    out = _gauss(field, sigma)
    return out / out.std()


def camera_noise(rgb: np.ndarray, strength: float, seed: int) -> np.ndarray:
    """Noise as a camera delivers it: shot and read noise in linear light, its fine part smoothed
    as demosaicing does (0.7 px), with blotchy colour noise (2 px) on top, then sRGB."""
    rng = np.random.default_rng(seed)
    height, width = rgb.shape[:2]
    linear = srgb_to_linear(rgb.astype(np.float64))
    scale = np.sqrt((strength / 255.0) ** 2 * (0.6 * linear + 0.004))
    fine = _blur(rng.normal(0.0, 1.0, (height, width)), 0.7)[..., None]
    colour = np.stack(
        [_blur(rng.normal(0.0, 1.0, (height, width)), 2.0) for _ in range(3)], axis=-1
    )
    return to_uint8(linear_to_srgb(linear + scale * (0.8 * fine + 0.6 * colour)))


def jpeg(rgb: np.ndarray, quality: int, subsampling: int = 2) -> tuple[np.ndarray, bytes]:
    buffer = io.BytesIO()
    Image.fromarray(rgb).save(buffer, format="JPEG", quality=quality, subsampling=subsampling)
    data = buffer.getvalue()
    return np.asarray(Image.open(io.BytesIO(data)).convert("RGB")), data


def resize(rgb: np.ndarray, factor: float) -> np.ndarray:
    image = Image.fromarray(rgb)
    size = (round(image.width * factor), round(image.height * factor))
    return np.asarray(image.resize(size, Image.Resampling.LANCZOS))


def rms(a: np.ndarray, b: np.ndarray) -> float:
    return float(np.sqrt(np.mean((a.astype(np.float64) - b.astype(np.float64)) ** 2)))


def ssim_distance(a: np.ndarray, b: np.ndarray) -> float:
    """sqrt(1 - SSIM) of the brightness (Rec. 601), Gaussian window 1.5 px, as AP-data's
    leave-one-out label is defined."""
    ya, yb = (x.astype(np.float64) @ np.array([0.299, 0.587, 0.114]) for x in (a, b))
    c1, c2 = (0.01 * 255) ** 2, (0.03 * 255) ** 2
    ma, mb = _gauss(ya, 1.5), _gauss(yb, 1.5)
    va = _gauss(ya * ya, 1.5) - ma * ma
    vb = _gauss(yb * yb, 1.5) - mb * mb
    cov = _gauss(ya * yb, 1.5) - ma * mb
    ssim = ((2 * ma * mb + c1) * (2 * cov + c2)) / ((ma * ma + mb * mb + c1) * (va + vb + c2))
    return float(np.sqrt(max(0.0, 1.0 - float(ssim.mean()))))


def level_of(value: float, anchors: tuple[float, ...], *, descending: bool = False) -> str:
    """The anchor level of a value: rising anchors count those reached; falling ones (JPEG
    qualities) count those the value is below."""
    if descending:
        return LEVELS[sum(1 for anchor in anchors if value < anchor)]
    return LEVELS[sum(1 for anchor in anchors if value >= anchor)]


def render(scene: np.ndarray, recipe: dict[str, Any], seed: int) -> dict[str, Any]:
    """The picture for a recipe, and the same chain with noise left out and with JPEG left out
    (same random draws), for the leave-one-out distances."""

    def chain(with_noise: bool, with_jpeg: bool) -> tuple[np.ndarray, bytes | None]:
        picture, data = scene, None
        noise = recipe.get("noise")
        if noise and with_noise:
            if noise["kind"] == "gauss":
                picture = gauss_noise(picture, noise["sigma"], seed)
            else:
                picture = camera_noise(picture, noise["strength"], seed)
        for step in recipe.get("steps", []):
            if step["op"] == "jpeg":
                if with_jpeg:
                    picture, data = jpeg(picture, step["quality"], step.get("subsampling", 2))
            elif step["op"] == "resize":
                picture, data = resize(picture, step["factor"]), None
            elif step["op"] == "shift":
                picture, data = picture[step["y"] :, step["x"] :], None
        return picture, data

    full, data = chain(True, True)
    no_noise, _ = chain(False, True)
    no_jpeg, _ = chain(True, False)
    qualities = [s["quality"] for s in recipe.get("steps", []) if s["op"] == "jpeg"]
    loo_rms = {"noise": rms(full, no_noise), "jpeg": rms(full, no_jpeg)}
    loo = {"noise": ssim_distance(full, no_noise), "jpeg": ssim_distance(full, no_jpeg)}
    labels = {"noise": level_of(loo_rms["noise"], NOISE_ANCHORS)}
    if not any(s["op"] == "resize" for s in recipe.get("steps", [])):
        labels["jpeg"] = (
            level_of(min(qualities), JPEG_ANCHORS, descending=True) if qualities else "none"
        )
    return {"pixels": full, "jpeg_bytes": data, "loo": loo, "loo_rms": loo_rms, "labels": labels}


def recipes() -> list[tuple[str, dict[str, Any], str]]:
    """(name, recipe, set) for every ladder step."""
    out: list[tuple[str, dict[str, Any], str]] = [("clean", {}, "synthetic")]
    out.append(
        ("clean-q95", {"steps": [{"op": "jpeg", "quality": 95, "subsampling": 0}]}, "synthetic")
    )
    for sigma in GAUSS_SIGMAS:
        out.append((f"gauss-{sigma}", {"noise": {"kind": "gauss", "sigma": sigma}}, "synthetic"))
    for strength in CAMERA_STRENGTHS:
        # Saved as the camera saves it: a JPEG at quality 92.
        recipe = {
            "noise": {"kind": "camera", "strength": strength},
            "steps": [{"op": "jpeg", "quality": 92}],
        }
        out.append((f"camera-{strength}", recipe, "synthetic"))
    for quality in SINGLE_QUALITIES:
        out.append((f"q{quality}", {"steps": [{"op": "jpeg", "quality": quality}]}, "synthetic"))
    for quality in (75, 40):
        out.append(
            (
                f"q{quality}-444",
                {"steps": [{"op": "jpeg", "quality": quality, "subsampling": 0}]},
                "synthetic",
            )
        )
    for first, second in ((30, 95), (50, 95), (20, 90)):
        steps = [{"op": "jpeg", "quality": first}, {"op": "jpeg", "quality": second}]
        out.append((f"double-{first}-{second}", {"steps": steps}, "synthetic"))
    shift = [
        {"op": "jpeg", "quality": 30},
        {"op": "shift", "x": 3, "y": 5},
        {"op": "jpeg", "quality": 95},
    ]
    out.append(("shifted-30-95", {"steps": shift}, "synthetic"))
    for sigma, quality in ((5, 50), (5, 80), (12, 50), (12, 80)):
        out.append(
            (
                f"gauss-{sigma}-q{quality}",
                {
                    "noise": {"kind": "gauss", "sigma": sigma},
                    "steps": [{"op": "jpeg", "quality": quality}],
                },
                "synthetic",
            )
        )
    for quality, factor in ((20, 0.75), (40, 0.75), (20, 0.5)):
        steps = [{"op": "jpeg", "quality": quality}, {"op": "resize", "factor": factor}]
        out.append((f"resized-q{quality}-{factor}", {"steps": steps}, "failure-case"))
    return out


def make_scene(source: Path, factor: int) -> np.ndarray:
    with Image.open(source) as image:
        image = ImageOps.exif_transpose(image).convert("RGB")
        size = (image.width // factor, image.height // factor)
        return np.asarray(image.resize(size, Image.Resampling.LANCZOS, reducing_gap=3.0))


def split_of(scene: str) -> str:
    return "held-out" if scene in HELD_OUT else "fit"


def command_ladder(args: argparse.Namespace) -> int:
    sources = Path(args.sources)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    listed = json.loads((sources / "sources.json").read_text(encoding="utf-8"))["sources"]
    manifest = out / "manifest.jsonl"
    # A rerun (more sources) keeps the pictures already made and their entries.
    made: dict[str, dict[str, Any]] = {}
    if manifest.exists():
        _, previous = read_manifest(manifest)
        for entry in previous:
            entry.pop("path", None)
            if (out / entry["file"]).exists():
                made[entry["id"]] = entry
    lines = [
        json.dumps(
            {
                "manifest": 1,
                "name": "diagnosis synthetic ladder",
                "made": dt.date.today().isoformat(),
                "command": "scripts/diagnosis_eval.py ladder " + " ".join(sys.argv[2:]),
                "sources": str(sources / "sources.json"),
                "anchors": {"noise_rms": NOISE_ANCHORS, "jpeg_quality": JPEG_ANCHORS},
                "loo": "sqrt(1 - SSIM) of the brightness, as AP-data's label; loo_rms beside it",
            }
        )
    ]
    for source in listed:
        scene_id = source["id"]
        if scene_id in NOT_SCENES:
            continue
        file = next(sources.glob(f"{scene_id}.*"))
        if sha256_of(file) != source["sha256"]:
            raise SystemExit(f"{file} does not match its recorded SHA-256.")
        tags = [t for t in TEXTURE if t in scene_id]
        tags += ["texture"] if tags else []
        tags += [t for t in ("night", "sky", "landscape", "street") if t in scene_id]
        folder = out / scene_id
        folder.mkdir(exist_ok=True)
        common = {
            "scene": scene_id,
            "split": split_of(scene_id),
            "device": "synthetic",
            "lineage": scene_id,
            "label_source": "synthetic-anchor",
            "tags": tags,
        }
        for factor in (4, 6):
            steps = recipes() if factor == 4 else recipes()[:2]
            names = [name if factor == 4 else f"{name}-x6" for name, _, _ in steps]
            if not args.refresh and all(f"{scene_id}/{name}" in made for name in names):
                lines += [json.dumps(made[f"{scene_id}/{name}"]) for name in names]
                continue
            scene = make_scene(file, factor)
            for name, recipe, kind in steps:
                variant = name if factor == 4 else f"{name}-x6"
                seed = zlib.crc32(f"{scene_id}/{variant}".encode())
                rendered = render(scene, recipe, seed)
                suffix = ".jpg" if rendered["jpeg_bytes"] is not None else ".png"
                target = folder / f"{variant}{suffix}"
                if not target.exists():
                    if rendered["jpeg_bytes"] is not None:
                        target.write_bytes(rendered["jpeg_bytes"])
                    else:
                        Image.fromarray(rendered["pixels"]).save(target, compress_level=1)
                entry = {
                    "id": f"{scene_id}/{variant}",
                    "file": str(target.relative_to(out)),
                    "sha256": sha256_of(target),
                    **common,
                    "set": kind,
                    "route": variant,
                    "recipe": {**recipe, "seed": seed, "reduced": factor},
                    "loo": {k: round(v, 5) for k, v in rendered["loo"].items()},
                    "loo_rms": {k: round(v, 4) for k, v in rendered["loo_rms"].items()},
                    "labels": rendered["labels"],
                }
                if kind == "failure-case":
                    entry["failure_case"] = "resized-jpeg"
                lines.append(json.dumps(entry))
        print(f"  {scene_id}: done", flush=True)
    manifest.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"wrote {manifest} ({len(lines) - 1} pictures)")
    return 0


# Fitting ---------------------------------------------------------------------------------


def best_threshold(values: list[float], positive: list[bool]) -> float:
    """The cut with the lowest balanced error (mean of the two error rates)."""
    data = sorted(set(values))
    cuts = [(a + b) / 2 for a, b in zip(data, data[1:], strict=False)] or data
    pos = np.array(positive)
    vals = np.array(values)
    best, best_error = cuts[0], np.inf
    for cut in cuts:
        predicted = vals >= cut
        fnr = float(np.mean(~predicted[pos])) if pos.any() else 0.0
        fpr = float(np.mean(predicted[~pos])) if (~pos).any() else 0.0
        error = (fnr + fpr) / 2
        if error < best_error:
            best, best_error = cut, error
    return float(best)


def fit_curve(
    raws: list[float], levels: list[str], boundaries: dict[str, float]
) -> tuple[list[list[float]], dict[str, float]]:
    index = [LEVELS.index(level) for level in levels]
    cuts = []
    for k in (1, 2, 3):
        cut = best_threshold(raws, [i >= k for i in index])
        if cuts and cut <= cuts[-1]:
            cut = cuts[-1] * 1.05 + 1e-3
        cuts.append(cut)
    # Severity 0 at a reading of 0, so that readings below the slight boundary still rank.
    low = 0.0 if cuts[0] > 0 else cuts[0] - 1.0
    b1, b2, b3 = boundaries["slight"], boundaries["clear"], boundaries["strong"]
    high = cuts[2] + (cuts[2] - cuts[1]) * (1 - b3) / (b3 - b2)
    knots = [[low, 0.0], [cuts[0], b1], [cuts[1], b2], [cuts[2], b3], [high, 1.0]]
    errors = {}
    for k, cut in zip((1, 2, 3), cuts, strict=True):
        predicted = np.array(raws) >= cut
        truth = np.array(index) >= k
        errors[LEVELS[k]] = round(float(np.mean(predicted != truth)), 4)
    return [[round(a, 4), round(b, 4)] for a, b in knots], errors


def calibration_document(
    base: dict[str, Any], *, noise, jpeg, table, weight, sure
) -> dict[str, Any]:
    document = json.loads(json.dumps(base))
    document["rules"] = {
        "noise": {
            "reading": "noise sigma in 0..255 levels: mean over R, G, B of the larger of the "
            "full-size and doubled half-size readings, flattest tenth of 8x8 blocks",
            "knots": noise,
        },
        "jpeg": {
            "reading": "mean step across the 8 px grid minus the steps beside it, 0..255 levels",
            "knots": jpeg,
        },
        "table": {
            "reading": "100 minus the tables' estimated quality",
            "knots": table,
            "weight": weight,
        },
    }
    document["sure"] = sure
    return document


def sure_counts(
    rows: list[tuple[dict[str, Any], dict[str, Any] | None]], name: str
) -> dict[str, float]:
    clean = [p for item, p in rows if p is not None and set(item["labels"].values()) == {"none"}]
    target = [
        (item, p)
        for item, p in rows
        if p is not None and name in item["labels"] and LEVELS.index(item["labels"][name]) >= 2
    ]
    labelled = [(item, p) for item, p in rows if p is not None and name in item["labels"]]
    clean_false = sum(
        1 for p in clean if p["defects"][name]["sure"] and p["defects"][name]["level"] != "none"
    )
    found = sum(
        1
        for _, p in target
        if p["defects"][name]["sure"] and LEVELS.index(p["defects"][name]["level"]) >= 2
    )
    wrong = sum(
        1
        for item, p in labelled
        if p["defects"][name]["sure"]
        and abs(LEVELS.index(p["defects"][name]["level"]) - LEVELS.index(item["labels"][name])) >= 2
    )
    return {
        "clean_false": clean_false / max(1, len(clean)),
        "found": found / max(1, len(target)),
        "wrong": wrong / max(1, len(labelled)),
    }


def command_fit_network(args: argparse.Namespace) -> int:
    """Calibrates candidate N: its curves and variance bands, as the entry for its SHA-256 in
    the calibration file; the rules' part of the file is kept as it is."""
    manifest = Path(args.manifest)
    header, items = read_manifest(manifest)
    sha256 = args.sha256.lower()
    cache = Path(args.cache) if args.cache else default_cache(manifest, sha256)
    records = measure_all(
        manifest, items, cache, model=args.model, sha256=sha256, threads=args.threads
    )
    fit_items = [
        i
        for i in items
        if i["split"] == args.split
        and "error" not in records.get(i["id"], {"error": 1})
        and i["set"] != "failure-case"
    ]
    out = Path(args.out)
    document = json.loads(
        (out if out.exists() else diagnosis.CALIBRATION_PATH).read_text(encoding="utf-8")
    )
    boundaries = {k: float(v) for k, v in document["levels"].items()}
    entry: dict[str, Any] = {"variance_max": {name: 1e30 for name in diagnosis.DEFECTS}}
    errors = {}
    for name in diagnosis.DEFECTS:
        labelled = [i for i in fit_items if name in i.get("labels", {})]
        raws = [float(np.median(records[i["id"]]["reading"][name])) for i in labelled]
        entry[name], errors[name] = fit_curve(
            raws, [i["labels"][name] for i in labelled], boundaries
        )
        entry[name] = {"knots": entry[name]}

    def calibration(variance_max: dict[str, float]) -> diagnosis.Calibration:
        trial = json.loads(json.dumps(document))
        trial.setdefault("network", {})[sha256] = {**entry, "variance_max": variance_max}
        return diagnosis.calibration_from(trial)

    counts = {}
    for name in diagnosis.DEFECTS:
        variances = sorted(
            float(np.median(records[i["id"]]["reading"]["variance"][name]))
            for i in fit_items
            if records[i["id"]]["reading"].get("variance")
        )
        options = [1e30] + [float(np.quantile(variances, q)) for q in (0.5, 0.75, 0.9, 0.95)]
        best = None
        for option in options if variances else [1e30]:
            bands = {**entry["variance_max"], name: option}
            found = sure_counts(assessed(fit_items, records, calibration(bands)), name)
            met = found["clean_false"] <= 0.02 and found["wrong"] <= 0.02
            found["limits_met"] = met
            key = (met, found["found"] if met else -(found["clean_false"] + found["wrong"]))
            if best is None or key > best[0]:
                best = (key, option, found)
        entry["variance_max"][name] = best[1]
        counts[name] = best[2]
    document.setdefault("network", {})[sha256] = entry
    document.setdefault("network_fitted", {})[sha256] = {
        "date": dt.date.today().isoformat(),
        "command": portable("scripts/diagnosis_eval.py " + " ".join(sys.argv[1:])),
        "model": Path(args.model).name,
        "data": {
            "manifest": portable(str(manifest)),
            "manifest_sha256": sha256_of(manifest),
            "manifest_name": header.get("name"),
            "split": args.split,
            "pictures": len(fit_items),
        },
        "on_fit_data": {"level_error": errors, "sure": counts},
    }
    diagnosis.calibration_from(document)
    out.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {out}")
    print(json.dumps(document["network_fitted"][sha256]["on_fit_data"], indent=2))
    return 0


def command_fit(args: argparse.Namespace) -> int:
    if args.model:
        if not args.sha256:
            raise SystemExit("--model needs --sha256.")
        return command_fit_network(args)
    manifest = Path(args.manifest)
    header, items = read_manifest(manifest)
    cache = Path(args.cache) if args.cache else default_cache(manifest, None)
    records = measure_all(manifest, items, cache, threads=args.threads)
    fit_items = [
        i
        for i in items
        if i["split"] == args.split and "error" not in records.get(i["id"], {"error": 1})
    ]
    out = Path(args.out)
    base = json.loads(diagnosis.CALIBRATION_PATH.read_text(encoding="utf-8"))
    boundaries = {k: float(v) for k, v in base["levels"].items()}

    noise_items = [i for i in fit_items if "noise" in i["labels"]]
    noise_raws = [float(np.median(records[i["id"]]["reading"]["noise"])) for i in noise_items]
    rho = spearman(noise_raws, [i["loo"]["noise"] for i in noise_items])
    print(f"  noise: Spearman against the leave-one-out label {rho:.4f}")
    noise_knots, noise_errors = fit_curve(
        noise_raws, [i["labels"]["noise"] for i in noise_items], boundaries
    )

    jpeg_items = [i for i in fit_items if "jpeg" in i["labels"] and i["set"] != "failure-case"]
    jpeg_raws = [float(np.median(records[i["id"]]["reading"]["jpeg"])) for i in jpeg_items]
    jpeg_knots, jpeg_errors = fit_curve(
        jpeg_raws, [i["labels"]["jpeg"] for i in jpeg_items], boundaries
    )

    single = [
        i
        for i in jpeg_items
        if records[i["id"]]["quality"] is not None
        and len([s for s in i["recipe"].get("steps", []) if s["op"] == "jpeg"]) == 1
    ]
    table_raws = [100.0 - records[i["id"]]["quality"] for i in single]
    table_knots, table_errors = fit_curve(
        table_raws, [i["labels"]["jpeg"] for i in single], boundaries
    )

    def calibration(weight: float, sure: dict[str, float]) -> diagnosis.Calibration:
        document = calibration_document(
            base,
            noise=noise_knots,
            jpeg=jpeg_knots,
            table=table_knots,
            weight=weight,
            sure=sure,
        )
        return diagnosis.calibration_from(document)

    open_sure = {
        "margin": 0.0,
        "noise_spread": 9.0,
        "jpeg_spread": 9.0,
        "table_below": 9.0,
        "table_above": 9.0,
        "texture_ratio": 99.0,
    }
    weights = []
    for weight in np.arange(0.0, boundaries["slight"] - 0.005, 0.01):
        rows = assessed(jpeg_items, records, calibration(round(float(weight), 2), open_sure))
        rho_w = spearman(
            [p["defects"]["jpeg"]["severity"] for _, p in rows], [i["loo"]["jpeg"] for i, _ in rows]
        )
        weights.append((rho_w, -float(weight)))
    rho_jpeg, negative_weight = max(weights)
    weight = round(-negative_weight, 2)
    print(f"  table weight {weight}: JPEG Spearman {rho_jpeg:.4f}")

    # Sure: per defect, the bands that find the most clear and strong cases while a clean
    # picture gets a sure finding at most 2 % of the time and a sure level two off at most 2 %.
    labelled_rows_items = [i for i in fit_items if i["set"] != "failure-case"]
    report: dict[str, Any] = {}
    for margin in (0.02, 0.03, 0.05):
        candidate = {"margin": margin}
        total = 0.0
        for name, grid in (
            (
                "noise",
                {
                    "spread": (0.05, 0.1, 0.15, 0.2, 0.3, 9.0),
                    "texture_ratio": (0.55, 0.6, 0.7, 0.8, 0.9, 1.0, 1.2, 99.0),
                },
            ),
            (
                "jpeg",
                {
                    "spread": (0.1, 0.15, 0.2, 0.3, 9.0),
                    "table_below": (0.1, 0.2, 0.35, 0.5, 0.75, 9.0),
                    "table_above": (0.1, 0.2, 0.35, 0.5, 0.75, 9.0),
                },
            ),
        ):
            keys = list(grid)
            best = None
            for values in np.array(np.meshgrid(*[grid[k] for k in keys])).T.reshape(-1, len(keys)):
                trial = {
                    **open_sure,
                    "margin": margin,
                    **dict(zip(keys, map(float, values), strict=True)),
                }
                if name == "noise":
                    trial["noise_spread"] = trial.pop("spread")
                else:
                    trial["jpeg_spread"] = trial.pop("spread")
                trial.setdefault("noise_spread", 9.0)
                trial.setdefault("jpeg_spread", 9.0)
                counts = sure_counts(
                    assessed(labelled_rows_items, records, calibration(weight, trial)), name
                )
                # Within the limits, the most found; when no bands keep them, the fewest
                # false and wrong findings (recorded as not met).
                met = counts["clean_false"] <= 0.02 and counts["wrong"] <= 0.02
                counts["limits_met"] = met
                score = counts["found"] if met else -(counts["clean_false"] + counts["wrong"])
                key = (met, score, -counts["clean_false"])
                if best is None or key > best[0]:
                    best = (key, {k: trial[k] for k in trial if k not in ("margin",)}, counts)
            total += best[2]["found"]
            for k, v in best[1].items():
                if (name == "noise" and k in ("noise_spread", "texture_ratio")) or (
                    name == "jpeg" and k in ("jpeg_spread", "table_below", "table_above")
                ):
                    candidate[k] = v
            candidate[f"{name}_counts"] = best[2]
        if not report or total > report["total"]:
            report = {"total": total, "candidate": candidate}
    chosen = report["candidate"]
    sure = {
        k: chosen[k]
        for k in (
            "margin",
            "noise_spread",
            "jpeg_spread",
            "table_below",
            "table_above",
            "texture_ratio",
        )
    }
    document = calibration_document(
        base,
        noise=noise_knots,
        jpeg=jpeg_knots,
        table=table_knots,
        weight=weight,
        sure=sure,
    )
    document["calibration"] = args.version
    document["fitted"] = {
        "date": dt.date.today().isoformat(),
        "command": portable("scripts/diagnosis_eval.py " + " ".join(sys.argv[1:])),
        "data": {
            "manifest": portable(str(manifest)),
            "manifest_sha256": sha256_of(manifest),
            "manifest_name": header.get("name"),
            "split": args.split,
            "pictures": len(fit_items),
            "scenes": sorted({i["scene"] for i in fit_items}),
            "label_source": sorted({i.get("label_source", "?") for i in fit_items}),
        },
        "anchors": header.get("anchors"),
        "on_fit_data": {
            "noise_spearman_loo": round(rho, 4),
            "jpeg_spearman_loo": round(rho_jpeg, 4),
            "level_error": {"noise": noise_errors, "jpeg": jpeg_errors, "table": table_errors},
            "sure": {k: chosen[f"{k}_counts"] for k in ("noise", "jpeg")},
        },
    }
    diagnosis.calibration_from(document)
    out.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {out}")
    print(json.dumps(document["fitted"]["on_fit_data"], indent=2))
    return 0


# Gates -----------------------------------------------------------------------------------


def _level(p: dict[str, Any], name: str) -> int:
    return LEVELS.index(p["defects"][name]["level"])


def _sure_finding(p: dict[str, Any], name: str) -> bool:
    return bool(p["defects"][name]["sure"]) and p["defects"][name]["level"] != "none"


def sure_bar(
    main: list[tuple[dict[str, Any], dict[str, Any]]], clean: list[dict[str, Any]], name: str
) -> dict[str, Any]:
    """The second bar, reported beside 7.1 and never deciding it: how often a sure finding
    (above none) is right (the picture has the defect), how many clear or strong pictures get a
    sure clear or strong finding, and how many clean pictures get a sure finding."""
    labelled = [(i, p) for i, p in main if name in i.get("labels", {})]
    findings = [(i, p) for i, p in labelled if _sure_finding(p, name)]
    right = sum(1 for i, _ in findings if i["labels"][name] != "none")
    target = [(i, p) for i, p in labelled if LEVELS.index(i["labels"][name]) >= 2]
    found = sum(1 for _, p in target if _sure_finding(p, name) and _level(p, name) >= 2)
    clean_false = sum(1 for p in clean if _sure_finding(p, name))
    return {
        "findings": len(findings),
        "right": right,
        "precision": round(right / len(findings), 4) if findings else None,
        "found": f"{found}/{len(target)}",
        "found_share": round(found / max(1, len(target)), 4),
        "clean_false": f"{clean_false}/{len(clean)}",
    }


def gate_71(
    rows: list[tuple[dict[str, Any], dict[str, Any] | None]],
) -> tuple[bool, dict[str, Any]]:
    main = [(i, p) for i, p in rows if p is not None and i["set"] == "synthetic"]
    result: dict[str, Any] = {
        "pictures": len(main),
        "failed_to_check": sum(1 for _, p in rows if p is None),
    }
    passed = True
    for name in diagnosis.DEFECTS:
        usable = [(i, p) for i, p in main if name in i.get("loo", {})]
        rho = spearman(
            [p["defects"][name]["severity"] for _, p in usable], [i["loo"][name] for i, _ in usable]
        )
        ok = rho >= 0.9
        passed &= ok
        result[f"{name}_spearman_loo"] = {"value": round(rho, 4), "pass_mark": 0.9, "pass": ok}
        # Reported beside the gate: look-alike scenes (texture) and the rest apart, and the
        # ranking against the recipe (noise sigma or strength, JPEG quality) where it has one.
        for group, keep in (("texture", True), ("other", False)):
            part = [(i, p) for i, p in usable if ("texture" in i.get("tags", [])) == keep]
            if len(part) >= 3:
                value = spearman(
                    [p["defects"][name]["severity"] for _, p in part],
                    [i["loo"][name] for i, _ in part],
                )
                result[f"{name}_spearman_loo_{group}_scenes"] = round(value, 4)
    jpeg_rows = [(i, p) for i, p in main if "jpeg" in i.get("labels", {}) and "recipe" in i]
    if len(jpeg_rows) >= 3:
        lowest = [
            min([s["quality"] for s in i["recipe"].get("steps", []) if s["op"] == "jpeg"] or [100])
            for i, _ in jpeg_rows
        ]
        result["jpeg_spearman_quality"] = round(
            spearman(
                [p["defects"]["jpeg"]["severity"] for _, p in jpeg_rows], [-q for q in lowest]
            ),
            4,
        )
    for name in diagnosis.DEFECTS:
        labelled = [(i, p) for i, p in main if name in i.get("labels", {})]
        confusion = np.zeros((4, 4), dtype=int)
        for i, p in labelled:
            confusion[LEVELS.index(i["labels"][name]), _level(p, name)] += 1
        result[f"{name}_levels_rows_label_columns_found"] = confusion.tolist()
    clean = [p for i, p in main if set(i.get("labels", {}).values()) == {"none"}]
    for name in diagnosis.DEFECTS:
        result[f"{name}_sure"] = sure_bar(main, clean, name)
    clean_ok = sum(1 for p in clean if not any(_sure_finding(p, n) for n in diagnosis.DEFECTS))
    share = clean_ok / max(1, len(clean))
    low, high = wilson(clean_ok, len(clean))
    ok = share >= 0.98
    passed &= ok
    result["clean_without_sure_finding"] = {
        "value": round(share, 4),
        "count": f"{clean_ok}/{len(clean)}",
        "interval95": [round(low, 3), round(high, 3)],
        "pass_mark": 0.98,
        "pass": ok,
    }
    return passed, result


def ladder_report(rows: list[tuple[dict[str, Any], dict[str, Any] | None]]) -> dict[str, Any]:
    """Monotonicity along each synthetic ladder, texture read as noise, and the JPEG routes."""
    by_scene: dict[str, dict[str, dict[str, Any]]] = {}
    for item, p in rows:
        if p is not None:
            by_scene.setdefault(item["scene"], {})[item["route"]] = {"item": item, "p": p}
    steps = {"gauss": 0, "gauss_up": 0, "camera": 0, "camera_up": 0, "jpeg": 0, "jpeg_up": 0}
    for routes in by_scene.values():
        for kind, names, defect in (
            ("gauss", ["clean"] + [f"gauss-{s}" for s in GAUSS_SIGMAS], "noise"),
            ("camera", ["clean"] + [f"camera-{s}" for s in CAMERA_STRENGTHS], "noise"),
            ("jpeg", ["clean"] + [f"q{q}" for q in SINGLE_QUALITIES], "jpeg"),
        ):
            values = [routes[n]["p"]["defects"][defect]["severity"] for n in names if n in routes]
            for a, b in zip(values, values[1:], strict=False):
                steps[kind] += 1
                steps[f"{kind}_up"] += int(b >= a)
    texture_scenes = [
        s
        for s, r in by_scene.items()
        if "texture" in r.get("clean", {}).get("item", {}).get("tags", [])
    ]
    texture = {
        scene: {
            route: {
                "noise": by_scene[scene][route]["p"]["defects"]["noise"]["level"],
                "sure": by_scene[scene][route]["p"]["defects"]["noise"]["sure"],
            }
            for route in ("clean", "clean-x6", "gauss-2", "gauss-5")
            if route in by_scene[scene]
        }
        for scene in sorted(texture_scenes)
    }
    special = {}
    for route in (
        ("double-30-95", "double-50-95", "double-20-90", "shifted-30-95")
        + tuple(f"resized-q{q}-{f}" for q, f in ((20, 0.75), (40, 0.75), (20, 0.5)))
        + ("gauss-12-q50", "gauss-5-q80")
    ):
        levels = {}
        for scene, routes in by_scene.items():
            if route in routes:
                d = routes[route]["p"]["defects"]
                levels[scene] = (d["jpeg"]["level"], d["jpeg"]["sure"], d["noise"]["level"])
        counts: dict[str, int] = {}
        for jpeg_level, sure, _ in levels.values():
            key = f"{jpeg_level}{'' if sure else ' (not sure)'}"
            counts[key] = counts.get(key, 0) + 1
        special[route] = counts
    return {
        "monotone_steps": {
            k: f"{steps[k + '_up']}/{steps[k]}" for k in ("gauss", "camera", "jpeg")
        },
        "texture_clean_noise": texture,
        "jpeg_routes": special,
    }


def gate_72(
    rows: list[tuple[dict[str, Any], dict[str, Any] | None]], tuning_seen: dict[str, set[str]]
) -> tuple[bool, dict[str, Any]]:
    result: dict[str, Any] = {}
    passed = True
    checked = [(i, p) for i, p in rows if p is not None]
    # Ladders: severity rises with ISO between neighbouring steps.
    ladders: dict[str, list[tuple[int, float]]] = {}
    for item, p in checked:
        if item.get("ladder"):
            ladders.setdefault(item["ladder"]["id"], []).append(
                (item["ladder"]["iso"], p["defects"]["noise"]["severity"])
            )
    rises = total = strict = 0
    for steps in ladders.values():
        steps.sort()
        for (_, a), (_, b) in zip(steps, steps[1:], strict=False):
            total += 1
            rises += int(b >= a)
            strict += int(b > a)
    if total:
        share = rises / total
        ok = share >= 0.95
        passed &= ok
        result["ladders_rise"] = {
            "value": round(share, 4),
            "count": f"{rises}/{total}",
            "strictly": f"{strict}/{total}",
            "pass_mark": 0.95,
            "pass": ok,
        }
    # Everyday mix: AUROC for clear or strong, per defect, overall and per device and route.
    for name in diagnosis.DEFECTS:
        mix = [(i, p) for i, p in checked if i["set"] == "mix" and name in i.get("labels", {})]
        if not mix:
            continue

        def area(group, name=name):
            return auroc(
                [p["defects"][name]["severity"] for _, p in group],
                [LEVELS.index(i["labels"][name]) >= 2 for i, _ in group],
            )

        value = area(mix)
        if np.isnan(value):
            # No picture labelled clear or strong, or none labelled below: nothing to rank.
            result[f"mix_auroc_{name}"] = {
                "value": None,
                "pictures": len(mix),
                "note": "not measurable",
            }
            continue
        ok = value >= 0.9
        passed &= ok
        entry: dict[str, Any] = {
            "value": round(value, 4),
            "pictures": len(mix),
            "pass_mark": 0.9,
            "pass": ok,
        }
        for field in ("device", "route"):
            groups: dict[str, list] = {}
            for i, p in mix:
                groups.setdefault(i.get(field, "?"), []).append((i, p))
            entry[f"by_{field}"] = {
                k: (None if np.isnan(area(g)) else round(area(g), 4))
                for k, g in sorted(groups.items())
            }
            # A device or route of the sealed part the tuning never saw must not fall below 0.85.
            for key, group in groups.items():
                sealed = [(i, p) for i, p in group if i["split"] == "sealed"]
                if sealed and key not in tuning_seen[field]:
                    unseen = area(sealed)
                    if np.isnan(unseen):
                        entry.setdefault("unseen_sealed", {})[f"{field}:{key}"] = {
                            "value": None,
                            "note": "not measurable",
                        }
                        continue
                    unseen_ok = unseen >= 0.85
                    passed &= unseen_ok
                    entry.setdefault("unseen_sealed", {})[f"{field}:{key}"] = {
                        "value": round(unseen, 4),
                        "pass_mark": 0.85,
                        "pass": unseen_ok,
                    }
        result[f"mix_auroc_{name}"] = entry

    # Look-alikes: at most 5 % get a sure finding of the defect they imitate. A look-alike
    # without `lookalike` imitates every defect its labels say it does not have.
    def imitates(item: dict[str, Any], name: str) -> bool:
        if item.get("lookalike"):
            return item["lookalike"] == name
        return item["set"] == "lookalike" and item.get("labels", {}).get(name) == "none"

    for name in diagnosis.DEFECTS:
        alike = [p for i, p in checked if imitates(i, name)]
        if not alike:
            continue
        hits = sum(1 for p in alike if _sure_finding(p, name))
        share = hits / len(alike)
        ok = share <= 0.05
        passed &= ok
        result[f"lookalike_{name}"] = {
            "value": round(share, 4),
            "count": f"{hits}/{len(alike)}",
            "interval95": [round(x, 3) for x in wilson(hits, len(alike))],
            "pass_mark": 0.05,
            "pass": ok,
        }
    result["pictures"] = len(rows)
    result["failed_to_check"] = sum(1 for _, p in rows if p is None)
    if not ladders and not any(k.startswith(("mix_", "lookalike_")) for k in result):
        passed = False
        result["note"] = "No ladder, mix or look-alike pictures in this manifest."
    return passed, result


def command_gate(args: argparse.Namespace) -> int:
    manifest = Path(args.manifest)
    _, items = read_manifest(manifest)
    cache = Path(args.cache) if args.cache else default_cache(manifest, args.sha256)
    records = measure_all(
        manifest, items, cache, model=args.model, sha256=args.sha256, threads=args.threads
    )
    calibration = diagnosis.load_calibration(args.calibration)
    chosen = [i for i in items if not args.split or i["split"] == args.split]
    rows = assessed(chosen, records, calibration)
    if args.which == "7.1":
        passed, result = gate_71(rows)
        result["ladders"] = ladder_report(rows)
    else:
        tuning = [i for i in items if i["split"] == "tuning"]
        seen = {
            "device": {i.get("device", "?") for i in tuning},
            "route": {i.get("route", "?") for i in tuning},
        }
        passed, result = gate_72(rows, seen)
    result["gate"] = args.which
    result["calibration"] = calibration.version
    result["split"] = args.split or "all"
    result["candidate"] = "N " + args.sha256[:12] if args.sha256 else "R (rules)"
    result["pass"] = passed
    print(json.dumps(result, indent=1))
    if args.report:
        Path(args.report).write_text(json.dumps(result, indent=1) + "\n", encoding="utf-8")
    return 0 if passed else 1


def command_measure(args: argparse.Namespace) -> int:
    manifest = Path(args.manifest)
    _, items = read_manifest(manifest)
    cache = Path(args.cache) if args.cache else default_cache(manifest, args.sha256)
    records = measure_all(
        manifest, items, cache, model=args.model, sha256=args.sha256, threads=args.threads
    )
    failed = sum(1 for r in records.values() if "error" in r)
    print(f"{len(records)} measured, {failed} could not be checked; cache {cache}")
    return 0


# Speed -----------------------------------------------------------------------------------

_COLD = """
import time, json, sys
t0 = time.perf_counter()
from localsr.core.diagnosis import check_photo
import localsr.core.image_io  # what the engine has loaded already
t1 = time.perf_counter()
result = check_photo(sys.argv[1], threads=int(sys.argv[2]))
t2 = time.perf_counter()
print(json.dumps({"import": t1 - t0, "first_check": t2 - t1, "reported": result["elapsed_seconds"]}))
"""


def command_speed(args: argparse.Namespace) -> int:
    env = {**os.environ, "PYTHONPATH": str(ROOT / "src")}
    for photo in args.photos:
        from localsr.core.image_io import open_image

        with open_image(photo) as image:
            megapixels = image.width * image.height / 1e6
        cold = []
        for _ in range(args.cold):
            output = subprocess.run(
                [sys.executable, "-c", _COLD, photo, str(args.threads)],
                capture_output=True,
                text=True,
                env=env,
                check=True,
            ).stdout
            cold.append(json.loads(output.strip().splitlines()[-1]))
        warm = []
        diagnosis.check_photo(photo, threads=args.threads)
        for _ in range(args.repeat):
            started = time.perf_counter()
            diagnosis.check_photo(photo, threads=args.threads)
            warm.append(time.perf_counter() - started)
        decode = []
        for _ in range(min(5, args.repeat)):
            started = time.perf_counter()
            photo_obj = diagnosis._open(photo, lambda: None)
            decode.append(time.perf_counter() - started)
            photo_obj.image.close()
        print(
            json.dumps(
                {
                    "photo": Path(photo).name,
                    "megapixels": round(megapixels, 1),
                    "threads": args.threads,
                    "cold_first_check_s": [round(c["first_check"], 3) for c in cold],
                    "cold_import_s": [round(c["import"], 3) for c in cold],
                    "warm_median_s": round(float(np.median(warm)), 3),
                    "warm_range_s": [round(min(warm), 3), round(max(warm), 3)],
                    "decode_median_s": round(float(np.median(decode)), 3),
                }
            )
        )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = parser.add_subparsers(dest="command", required=True)
    ladder = sub.add_parser("ladder")
    ladder.add_argument("--sources", required=True)
    ladder.add_argument("--out", required=True)
    ladder.add_argument("--refresh", action="store_true", help="recompute the entries")
    for name in ("measure", "fit", "gate"):
        p = sub.add_parser(name)
        if name == "gate":
            p.add_argument("which", choices=("7.1", "7.2"))
            p.add_argument("--calibration")
            p.add_argument("--split", default=None)
            p.add_argument("--report")
        p.add_argument("--manifest", required=True)
        p.add_argument("--cache")
        p.add_argument("--threads", type=int, default=2)
        p.add_argument("--model")
        p.add_argument("--sha256")
        if name == "fit":
            p.add_argument("--out", default=str(diagnosis.CALIBRATION_PATH))
            p.add_argument("--split", default="fit")
            p.add_argument("--version", default="c1")
    speed = sub.add_parser("speed")
    speed.add_argument("photos", nargs="+")
    speed.add_argument("--repeat", type=int, default=7)
    speed.add_argument("--cold", type=int, default=3)
    speed.add_argument("--threads", type=int, default=2)
    args = parser.parse_args(argv)
    if args.command == "gate" and args.split is None and args.which == "7.1":
        args.split = "held-out"
    return {
        "ladder": command_ladder,
        "measure": command_measure,
        "fit": command_fit,
        "gate": command_gate,
        "speed": command_speed,
    }[args.command](args)


if __name__ == "__main__":
    sys.exit(main())
