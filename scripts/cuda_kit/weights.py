"""Build a manifest's weight list from the shipped catalogs."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlparse

from localsr.core import model_catalog as catalog

ROOT = Path(__file__).resolve().parents[2]
MAC_RESERVE = 12 * 1024**3


def edit_entry(model_id: str) -> dict:
    path = ROOT / "src" / "localsr" / "core" / "edit_catalog.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    return next(entry for entry in data["models"] if entry["model_id"] == model_id)


def files_for(engine: str, model_id: str | None) -> tuple[catalog.ModelFile, ...]:
    if model_id is None:
        return ()
    if engine == "i2i":
        files = tuple(
            catalog.ModelFile(
                item["role"],
                item["filename"],
                item["size_bytes"],
                item["sha256"],
                item["download_url"],
            )
            for item in edit_entry(model_id)["files"]
        )
    else:
        model = (
            catalog.PHOTO_CATALOG_BY_ID.get(model_id)
            or catalog.VIDEO_CATALOG_BY_ID.get(model_id)
            or catalog.INTERPOLATION_CATALOG_BY_ID.get(model_id)
            or next(
                (item for item in catalog.all_catalog_models() if item.model_id == model_id), None
            )
        )
        if model is None or model.availability != catalog.ModelAvailability.AVAILABLE:
            raise ValueError(f"No downloadable catalog model for {model_id}")
        files = (
            model.files
            if isinstance(model, catalog.CatalogVideoModel)
            else (
                catalog.ModelFile(
                    "checkpoint",
                    model.filename,
                    model.size_bytes,
                    model.sha256,
                    model.download_url,
                ),
            )
        )
    for item in files:
        path = Path(item.filename)
        if (
            path.is_absolute()
            or ".." in path.parts
            or len(item.sha256) != 64
            or item.size_bytes <= 0
            or urlparse(item.download_url).scheme != "https"
        ):
            raise ValueError(f"Invalid catalog artifact for {model_id}: {item.filename}")
    return files


def bundle_dir(cache: Path, engine: str, model_id: str | None) -> Path:
    files = files_for(engine, model_id)
    # Keep catalog filenames intact for the worker's trust checks. Separate
    # variants with differently named files and share identical bytes by digest.
    return (
        cache / "bundles" / (model_id or "no-weights") / (files[0].sha256[:16] if files else "none")
    )


def install(cache: Path, engine: str, model_id: str | None, timeout: float) -> Path:
    import time

    bundle = bundle_dir(cache, engine, model_id)
    deadline = time.monotonic() + timeout
    for item in files_for(engine, model_id):
        blob = cache / "sha256" / item.sha256
        target = bundle / item.filename
        if target.is_file() and target.stat().st_size == item.size_bytes:
            if catalog.cached_file_sha256(target) == item.sha256:
                continue
        blob.parent.mkdir(parents=True, exist_ok=True)
        if not (
            blob.is_file()
            and blob.stat().st_size == item.size_bytes
            and catalog.cached_file_sha256(blob) == item.sha256
        ):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("Weight download budget exhausted")
            partial = blob.with_name(blob.name + ".part")
            kept = min(item.size_bytes, partial.stat().st_size) if partial.is_file() else 0
            if sys.platform == "darwin":
                disk = subprocess.run(
                    ["df", "-Pk", str(blob.parent)], capture_output=True, text=True, check=True
                )
                if shutil.disk_usage(blob.parent).free - (item.size_bytes - kept) < MAC_RESERVE:
                    raise OSError(f"Download would leave under 12 GiB free.\n{disk.stdout}")
            catalog.download_model(item, blob, max_seconds=remaining)
        target.parent.mkdir(parents=True, exist_ok=True)
        # Atomic sibling link; the verified content-addressed blob remains in the cache.
        staging = target.with_name(target.name + ".link")
        staging.unlink(missing_ok=True)
        staging.hardlink_to(blob)
        staging.replace(target)
    return bundle
