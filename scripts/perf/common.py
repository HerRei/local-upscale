"""Shared helpers for LocalSR benchmark weights, deterministic media, and metrics."""

from __future__ import annotations

import hashlib
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
CATALOG_REL_PATH = Path("desktop/src-tauri/resources/model-catalog.json")
MAX_MODEL_BYTES = 400 * 1024 * 1024
MAX_TOTAL_BYTES = 1024 * 1024 * 1024

# Canonical alias -> catalog model_id.
SELECTED_MODELS: dict[str, tuple[str, str]] = {
    "compact_x2": (
        "realesrgan_x2plus",
        "Catalog has no SRVGG/Compact architecture entry; uses 'Real-ESRGAN x2 - Compact'.",
    ),
    "compact_x4": (
        "localsr_quick_x4_v1",
        "Catalog has no SRVGG/Compact architecture entry; uses 'Compact x4 photo upscaler (PULSE)'.",
    ),
    "span_x4": ("span_photo_x4", "Catalog SPAN x4 photo upscaler."),
    "realesrgan_x4": ("realesrgan_x4plus", "Catalog RealESRGAN x4plus (RRDB)."),
    "nafnet": (
        "nafnet_reds_deblur",
        "Catalog NAFNet < 400 MB (nafnet_sidd_width64 at 464.15 MB exceeds 400 MB).",
    ),
    "face": ("localsr_faces_x1", "Catalog face recovery NAFNet < 400 MB."),
}

SELECTED_STEP_FILES: dict[str, tuple[str, str]] = {
    "face_landmarker": ("face_landmarker_bundle", "MediaPipe face landmarker for face step."),
}


@dataclass(frozen=True)
class SelectedWeight:
    alias: str
    model_id: str
    name: str
    architecture: str
    native_scale: int
    stage: str
    filename: str
    download_url: str
    sha256: str
    size_bytes: int
    note: str


def default_cache_dir(repo_root: Path = ROOT) -> Path:
    env_cache = os.environ.get("LOCALSR_BENCH_CACHE", "").strip()
    if env_cache:
        return Path(env_cache).expanduser()
    notes_dir = repo_root.parent / "Notes" / "080-work"
    if notes_dir.is_dir():
        return notes_dir / "bench-cache"
    return repo_root.parent / ".localsr-bench-cache"


def validate_cache_dir(cache_dir: Path, repo_root: Path = ROOT) -> Path:
    resolved = cache_dir.expanduser().resolve()
    repo_resolved = repo_root.resolve()
    library_dir = (Path.home() / "Library").resolve()
    if resolved == repo_resolved or repo_resolved in resolved.parents:
        raise ValueError(f"Refusing cache directory inside repository: {resolved}")
    if resolved == library_dir or library_dir in resolved.parents:
        raise ValueError(f"Refusing cache directory inside ~/Library: {resolved}")
    return resolved


def default_gpu_wrapper(repo_root: Path = ROOT) -> Path | None:
    env_wrapper = os.environ.get("LOCALSR_GPU_WRAPPER", "").strip()
    if env_wrapper:
        candidate = Path(env_wrapper).expanduser()
        return candidate if candidate.is_file() else None
    candidate = repo_root.parent / "Notes" / "070-work" / "with-gpu.sh"
    return candidate if candidate.is_file() else None


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _is_public_download(entry: dict[str, Any]) -> tuple[bool, str]:
    url = str(entry.get("download_url") or "")
    if not url.startswith("https://"):
        return False, "download_url is not public https"
    if entry.get("automated_download_allowed") is not True:
        return False, "automated_download_allowed is false"
    if entry.get("terms_acceptance_required") is True:
        return False, "terms_acceptance_required is true"
    if "revision-not-set" in url:
        return False, "unset revision in download_url"
    return True, ""


def select_weights(catalog_path: Path) -> tuple[list[SelectedWeight], list[dict[str, Any]]]:
    catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    by_id: dict[str, dict[str, Any]] = {
        str(entry["model_id"]): entry for entry in catalog.get("models", [])
    }
    step_by_id: dict[str, dict[str, Any]] = {
        str(entry["model_id"]): entry for entry in catalog.get("step_downloads", [])
    }

    selected: list[SelectedWeight] = []
    skipped: list[dict[str, Any]] = []

    srvgg_matches = [
        m["model_id"]
        for m in catalog.get("models", [])
        if str(m.get("architecture", "")).lower() in {"compact", "srvgg", "srvggnetcompact"}
    ]
    if not srvgg_matches:
        skipped.append(
            {
                "model_id": "srvgg_compact",
                "reason": (
                    "No SRVGG/Compact architecture entry exists in model-catalog.json; "
                    "using compact-designated entries realesrgan_x2plus and localsr_quick_x4_v1."
                ),
            }
        )

    for entry in catalog.get("models", []):
        mid = str(entry.get("model_id", ""))
        size = int(entry.get("size_bytes") or 0)
        ok, reason = _is_public_download(entry)
        if not ok:
            skipped.append({"model_id": mid, "size_bytes": size, "reason": reason})
        elif size > MAX_MODEL_BYTES:
            skipped.append(
                {
                    "model_id": mid,
                    "size_bytes": size,
                    "reason": f"exceeds {MAX_MODEL_BYTES // (1024 * 1024)} MB per-file cap",
                }
            )

    total_bytes = 0
    for alias, (model_id, note) in SELECTED_MODELS.items():
        entry = by_id.get(model_id)
        if entry is None:
            skipped.append({"model_id": model_id, "reason": "not found in catalog"})
            continue
        size = int(entry["size_bytes"])
        ok, reason = _is_public_download(entry)
        if not ok:
            skipped.append({"model_id": model_id, "size_bytes": size, "reason": reason})
            continue
        if size > MAX_MODEL_BYTES:
            skipped.append(
                {
                    "model_id": model_id,
                    "size_bytes": size,
                    "reason": f"exceeds {MAX_MODEL_BYTES // (1024 * 1024)} MB limit",
                }
            )
            continue
        if total_bytes + size > MAX_TOTAL_BYTES:
            skipped.append(
                {
                    "model_id": model_id,
                    "size_bytes": size,
                    "reason": "would exceed 1 GB total weight cache cap",
                }
            )
            continue
        total_bytes += size
        selected.append(
            SelectedWeight(
                alias=alias,
                model_id=model_id,
                name=str(entry["name"]),
                architecture=str(entry["architecture"]),
                native_scale=int(entry["native_scale"]),
                stage=str(entry["stage"]),
                filename=str(entry["filename"]),
                download_url=str(entry["download_url"]),
                sha256=str(entry["sha256"]).lower(),
                size_bytes=size,
                note=note,
            )
        )

    for alias, (model_id, note) in SELECTED_STEP_FILES.items():
        entry = step_by_id.get(model_id)
        if entry is None:
            continue
        size = int(entry["size_bytes"])
        ok, reason = _is_public_download(entry)
        if not ok or size > MAX_MODEL_BYTES or total_bytes + size > MAX_TOTAL_BYTES:
            skipped.append(
                {
                    "model_id": model_id,
                    "size_bytes": size,
                    "reason": reason or "exceeds size budget",
                }
            )
            continue
        total_bytes += size
        selected.append(
            SelectedWeight(
                alias=alias,
                model_id=model_id,
                name=str(entry["name"]),
                architecture=str(entry["architecture"]),
                native_scale=int(entry["native_scale"]),
                stage=str(entry["stage"]),
                filename=str(entry["filename"]),
                download_url=str(entry["download_url"]),
                sha256=str(entry["sha256"]).lower(),
                size_bytes=size,
                note=note,
            )
        )

    return selected, skipped


def _download_verified(url: str, dest: Path, expected_sha256: str) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.is_file():
        actual = sha256_file(dest)
        if actual == expected_sha256:
            return
        raise RuntimeError(
            f"Cached weight {dest} failed SHA-256 check: expected {expected_sha256}, got {actual}"
        )

    fd, tmp_name = tempfile.mkstemp(prefix=f".{dest.name}.", suffix=".part", dir=str(dest.parent))
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "LocalSR-Bench/0.8.0"})
        digest = hashlib.sha256()
        with urllib.request.urlopen(req, timeout=180) as resp, tmp_path.open("wb") as out:
            while True:
                buf = resp.read(1024 * 1024)
                if not buf:
                    break
                digest.update(buf)
                out.write(buf)
        actual = digest.hexdigest()
        if actual != expected_sha256:
            raise RuntimeError(
                f"Downloaded {url} failed SHA-256 check: expected {expected_sha256}, got {actual}"
            )
        tmp_path.replace(dest)
    finally:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)


def ensure_weights(
    cache_dir: Path,
    catalog_path: Path,
    *,
    download: bool = True,
) -> dict[str, Any]:
    weights_dir = cache_dir / "weights"
    weights_dir.mkdir(parents=True, exist_ok=True)
    selected, skipped = select_weights(catalog_path)
    resolved: dict[str, dict[str, Any]] = {}
    for item in selected:
        dest = weights_dir / item.filename
        if download:
            _download_verified(item.download_url, dest, item.sha256)
        elif not dest.is_file():
            raise FileNotFoundError(
                f"Weight {dest} missing in cache; run fetch first without --no-download"
            )
        else:
            actual = sha256_file(dest)
            if actual != item.sha256:
                raise RuntimeError(
                    f"Cached weight {dest} failed SHA-256: expected {item.sha256}, got {actual}"
                )
        resolved[item.alias] = {
            "alias": item.alias,
            "model_id": item.model_id,
            "name": item.name,
            "architecture": item.architecture,
            "native_scale": item.native_scale,
            "stage": item.stage,
            "path": str(dest),
            "sha256": item.sha256,
            "size_bytes": dest.stat().st_size,
            "download_url": item.download_url,
            "note": item.note,
        }

    manifest = {
        "catalog_path": str(catalog_path),
        "total_bytes": sum(int(v["size_bytes"]) for v in resolved.values()),
        "weights": resolved,
        "skipped": skipped,
    }
    (cache_dir / "weights_manifest.json").write_text(
        json.dumps(manifest, indent=2), encoding="utf-8"
    )
    return manifest


def _build_textured_canvas(width: int, height: int, seed: int) -> Any:
    import numpy as np
    from PIL import Image, ImageDraw, ImageFont

    rng = np.random.default_rng(seed)
    # Multi-scale procedural value noise upsampled smoothly + fine grain so compression and
    # super-resolution models see realistic high-frequency edges and tonal transitions.
    coarse_h = max(8, height // 16)
    coarse_w = max(8, width // 16)
    coarse = rng.integers(0, 256, size=(coarse_h, coarse_w, 3), dtype=np.uint8)
    coarse_img = Image.fromarray(coarse, mode="RGB").resize(
        (width, height), Image.Resampling.BICUBIC
    )
    base = np.asarray(coarse_img, dtype=np.int16)

    fine = rng.integers(-22, 23, size=(height, width, 3), dtype=np.int16)
    x_grad = np.linspace(0, 80, width, dtype=np.int16)[None, :, None]
    y_grad = np.linspace(0, 60, height, dtype=np.int16)[:, None, None]
    canvas = np.clip((base * 3) // 4 + x_grad // 2 + y_grad // 2 + fine, 0, 255).astype(np.uint8)

    img = Image.fromarray(canvas, mode="RGB")
    draw = ImageDraw.Draw(img)

    # Sharp diagonal lines, rectangles, and concentric circles for edge evaluation.
    step_x = max(120, width // 12)
    step_y = max(120, height // 10)
    for idx in range(1, 10):
        x0 = (idx * step_x) % width
        y0 = (idx * step_y) % height
        draw.line(
            [(0, y0), (width - 1, (y0 + height // 3) % height)], fill=(235, 225, 200), width=3
        )
        draw.rectangle(
            [x0, y0, min(width - 1, x0 + step_x // 2), min(height - 1, y0 + step_y // 2)],
            outline=(25, 45, 70),
            width=4,
        )
    cx, cy = width // 2, height // 2
    for radius in range(60, min(width, height) // 3, max(40, min(width, height) // 18)):
        draw.ellipse(
            [cx - radius, cy - radius, cx + radius, cy + radius], outline=(245, 240, 230), width=2
        )

    font = ImageFont.load_default()
    labels = [
        f"LocalSR Deterministic Benchmark {width}x{height}",
        "Fine typography 0123456789 ABCDEFGHIJKLMNOPQRSTUVWXYZ",
        "Sharp edges & mixed frequency texture (seed=20261211)",
    ]
    for row, text in enumerate(labels):
        draw.text((48, 48 + row * 28), text, fill=(250, 250, 245), font=font)
        draw.text((49, 49 + row * 28), text, fill=(15, 20, 25), font=font)

    return np.asarray(img, dtype=np.uint8)


def _generate_photo(path: Path, width: int, height: int, seed: int) -> None:
    from PIL import Image

    if path.is_file():
        with Image.open(path) as existing:
            if existing.size == (width, height):
                return
    arr = _build_textured_canvas(width, height, seed=seed)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".png", dir=str(path.parent))
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        Image.fromarray(arr, mode="RGB").save(tmp_path, format="PNG", compress_level=1)
        tmp_path.replace(path)
    finally:
        tmp_path.unlink(missing_ok=True)


def _generate_video(
    path: Path,
    width: int,
    height: int,
    *,
    fps: int = 24,
    seconds: int = 10,
    seed: int = 20261212,
) -> None:
    import numpy as np
    from PIL import Image, ImageDraw, ImageFont

    total_frames = fps * seconds
    if path.is_file():
        import av

        try:
            with av.open(str(path), mode="r") as container:
                stream = container.streams.video[0]
                if (
                    stream.width == width
                    and stream.height == height
                    and int(stream.frames or 0) == total_frames
                ):
                    return
        except Exception:
            pass

    ffmpeg_bin = shutil.which("ffmpeg")
    if ffmpeg_bin is None:
        raise RuntimeError("ffmpeg is required locally to generate deterministic benchmark clips")

    base = _build_textured_canvas(width, height, seed=seed)
    font = ImageFont.load_default()
    # Pre-build a crisp textured sliding block so motion is realistic across frames.
    patch_w, patch_h = max(128, width // 8), max(96, height // 8)
    patch = _build_textured_canvas(patch_w, patch_h, seed=seed + 99)

    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".mp4", dir=str(path.parent))
    os.close(fd)
    tmp_path = Path(tmp_name)
    cmd = [
        ffmpeg_bin,
        "-y",
        "-loglevel",
        "error",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "rgb24",
        "-s",
        f"{width}x{height}",
        "-r",
        str(fps),
        "-i",
        "pipe:0",
        "-c:v",
        "libx264",
        "-preset",
        "fast",
        "-crf",
        "16",
        "-pix_fmt",
        "yuv420p",
        "-movflags",
        "+faststart",
        str(tmp_path),
    ]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
    assert proc.stdin is not None
    try:
        for idx in range(total_frames):
            frame = base.copy()
            x0 = (idx * 7) % max(1, width - patch_w)
            y0 = ((idx * 3) % max(1, height - patch_h - 64)) + 48
            frame[y0 : y0 + patch_h, x0 : x0 + patch_w] = patch
            tile_img = Image.fromarray(frame[0:64, 0:260], mode="RGB")
            draw = ImageDraw.Draw(tile_img)
            draw.rectangle([4, 4, 250, 40], fill=(16, 20, 26))
            draw.text(
                (12, 14), f"Frame {idx + 1:03d}/{total_frames}", fill=(240, 244, 248), font=font
            )
            frame[0:64, 0:260] = np.asarray(tile_img, dtype=np.uint8)
            proc.stdin.write(frame.tobytes())
        proc.stdin.close()
        stderr = proc.stderr.read().decode("utf-8", errors="replace") if proc.stderr else ""
        rc = proc.wait(timeout=180)
        if rc != 0:
            raise RuntimeError(f"ffmpeg clip generation failed (rc={rc}): {stderr}")
        tmp_path.replace(path)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)
        tmp_path.unlink(missing_ok=True)


def ensure_media(cache_dir: Path) -> dict[str, Any]:
    media_dir = cache_dir / "media"
    media_dir.mkdir(parents=True, exist_ok=True)
    specs = {
        "photo_24mp": ("photo_24mp.png", 6000, 4000, "image", 20261211),
        "photo_12mp": ("photo_12mp.png", 4000, 3000, "image", 20261212),
        "clip_1080p": ("clip_1080p_10s.mp4", 1920, 1080, "video", 20261213),
        "clip_720p": ("clip_720p_10s.mp4", 1280, 720, "video", 20261214),
    }
    result: dict[str, Any] = {}
    for key, (filename, width, height, kind, seed) in specs.items():
        path = media_dir / filename
        if kind == "image":
            _generate_photo(path, width, height, seed)
        else:
            _generate_video(path, width, height, fps=24, seconds=10, seed=seed)
        result[key] = {
            "path": str(path),
            "width": width,
            "height": height,
            "kind": kind,
            "size_bytes": path.stat().st_size,
            "sha256": sha256_file(path),
        }
    (cache_dir / "media_manifest.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    return result


def peak_rss_mb() -> float:
    try:
        import resource  # POSIX only; the perf scripts also have to import on Windows
    except ImportError:
        return 0.0
    usage = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    divisor = (1024.0 * 1024.0) if sys.platform == "darwin" else 1024.0
    return round(usage / divisor, 2)


def _load_image_array(path: Path) -> Any:
    import numpy as np
    import tifffile
    from PIL import Image

    if path.suffix.lower() in {".tif", ".tiff"}:
        arr = tifffile.imread(str(path))
        return np.asarray(arr)
    Image.MAX_IMAGE_PIXELS = None
    with Image.open(path) as img:
        return np.asarray(img)


def compare_outputs(path_a: Path, path_b: Path, kind: str) -> dict[str, Any]:
    import numpy as np

    if kind == "image":
        arr_a = _load_image_array(path_a)
        arr_b = _load_image_array(path_b)
        if arr_a.shape != arr_b.shape or arr_a.dtype != arr_b.dtype:
            return {
                "applicable": True,
                "shape_a": list(arr_a.shape),
                "shape_b": list(arr_b.shape),
                "dtype_a": str(arr_a.dtype),
                "dtype_b": str(arr_b.dtype),
                "identical": False,
                "error": "output shape or dtype mismatch",
            }
        diff = np.abs(arr_a.astype(np.int64) - arr_b.astype(np.int64))
        max_abs = int(diff.max()) if diff.size else 0
        if arr_a.ndim >= 3:
            differing_share = float(np.mean(np.any(diff != 0, axis=-1)))
        else:
            differing_share = float(np.mean(diff != 0))
        mse = float(np.mean((arr_a.astype(np.float64) - arr_b.astype(np.float64)) ** 2))
        peak = 65535.0 if arr_a.dtype == np.uint16 else 255.0
        psnr = None if mse == 0.0 else round(10.0 * math.log10((peak * peak) / mse), 4)
        return {
            "applicable": True,
            "shape": list(arr_a.shape),
            "dtype": str(arr_a.dtype),
            "identical": max_abs == 0,
            "max_abs_diff": max_abs,
            "differing_pixel_share": round(differing_share, 8),
            "psnr_db": psnr,
        }

    if kind == "video":
        import av

        total_sq = 0.0
        total_elems = 0
        total_pixels = 0
        diff_pixels = 0
        max_abs = 0
        frames_checked = 0
        shape_str = ""
        with av.open(str(path_a), mode="r") as ca, av.open(str(path_b), mode="r") as cb:
            iter_a = ca.decode(video=0)
            iter_b = cb.decode(video=0)
            for fa, fb in zip(iter_a, iter_b, strict=False):
                aa = fa.to_ndarray(format="rgb24")
                bb = fb.to_ndarray(format="rgb24")
                if aa.shape != bb.shape:
                    return {
                        "applicable": True,
                        "identical": False,
                        "error": f"video frame shape mismatch: {aa.shape} vs {bb.shape}",
                    }
                shape_str = "x".join(str(x) for x in aa.shape)
                diff = np.abs(aa.astype(np.int32) - bb.astype(np.int32))
                frame_max = int(diff.max()) if diff.size else 0
                if frame_max > max_abs:
                    max_abs = frame_max
                diff_pixels += int(np.count_nonzero(np.any(diff != 0, axis=-1)))
                total_pixels += aa.shape[0] * aa.shape[1]
                total_sq += float(np.sum((aa.astype(np.float64) - bb.astype(np.float64)) ** 2))
                total_elems += aa.size
                frames_checked += 1
            remaining_a = sum(1 for _ in iter_a)
            remaining_b = sum(1 for _ in iter_b)
        if remaining_a or remaining_b:
            return {
                "applicable": True,
                "identical": False,
                "error": f"frame count mismatch (extra a={remaining_a}, b={remaining_b})",
            }
        mse = total_sq / max(1, total_elems)
        psnr = None if mse == 0.0 else round(10.0 * math.log10((255.0 * 255.0) / mse), 4)
        return {
            "applicable": True,
            "frames": frames_checked,
            "frame_shape": shape_str,
            "identical": max_abs == 0,
            "max_abs_diff": max_abs,
            "differing_pixel_share": round(diff_pixels / max(1, total_pixels), 8),
            "psnr_db": psnr,
        }

    return {"applicable": False, "reason": f"non-pixel scenario ({kind})"}


def summarize_series(values: list[float]) -> dict[str, Any]:
    import numpy as np

    if not values:
        return {"count": 0}
    arr = np.asarray(values, dtype=np.float64)
    med = float(np.median(arr))
    p10 = float(np.percentile(arr, 10))
    p90 = float(np.percentile(arr, 90))
    vmin = float(np.min(arr))
    vmax = float(np.max(arr))
    denom = med if abs(med) > 1e-12 else 1.0
    return {
        "count": len(values),
        "median": round(med, 3),
        "p10": round(p10, 3),
        "p90": round(p90, 3),
        "min": round(vmin, 3),
        "max": round(vmax, 3),
        "spread_p10_p90_pct": round(((p90 - p10) / denom) * 100.0, 2),
        "spread_minmax_pct": round(((vmax - vmin) / denom) * 100.0, 2),
    }
