#!/usr/bin/env python3
"""Make the Model library's before/after example pictures with LocalSR's own engine.

Every model and variant of the catalogs (the image, step, video, interpolation and audio models
of ``model_catalog.py`` and the editing bundles, speed add-ons and step bundles of
``edit_catalog.json``) gets an example made from a fixed CC0 or public-domain source:

- ``scripts/model_examples/sources.json`` pins each source: its page, file URL, SHA-256,
  author and licence.
- ``scripts/model_examples/recipes.json`` says, per kind of model, which source it uses, how the
  model's input is made from it (reduced, a JPEG saved, blur or marks added: every change is
  named in the picture's ``made.settings``), the job the engine runs, and where the pictures
  are cut. The first recipe whose ``match`` fits a model is its recipe, so a model that lands
  later finds its recipe by its kind, and one that fits none is reported.
- The model runs in a LocalSR worker (``python -m localsr.worker.server``) that gets the same
  ``job_request``, ``video_job_request`` or ``edit_job_request`` the desktop host sends, so the
  picture is the app's own result.
- The pictures are WebP files in ``desktop/src/assets/examples/``, listed in its
  ``examples.json``: a detail at 1:1 of the result (the before enlarged with bicubic for an
  upscaler), and for some kinds the whole picture reduced as well.

Usage:

    python scripts/make_model_examples.py --list
    python scripts/make_model_examples.py --check
    python scripts/make_model_examples.py --only 'hat_*,span_photo_x4' --models-dir DIR --download
    python scripts/make_model_examples.py --only seedvr2_3b --models-dir DIR --device cuda:0
    python scripts/make_model_examples.py --only qwen_edit_2511_q4_k_m --models-dir DIR \
        --edit-runtime /path/to/sd-cli --device cuda:0

``--check`` needs no model and no network: it holds the manifest to its files (WebP, sizes, the
byte budget), to the provenance it must carry, and to the catalog (every model has an example
or a recipe that says why it is made elsewhere).
"""

from __future__ import annotations

import argparse
import dataclasses
import fnmatch
import hashlib
import json
import math
import os
import platform
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

DATA_DIR = ROOT / "scripts" / "model_examples"
SOURCES_PATH = DATA_DIR / "sources.json"
RECIPES_PATH = DATA_DIR / "recipes.json"
EXAMPLES_DIR = ROOT / "desktop" / "src" / "assets" / "examples"
MANIFEST_NAME = "examples.json"

# A recipe's status: made on any machine that holds the model; made on a large GPU with this
# same script (the list prints the command); made where the checkpoint is, because it has no
# public download; not made, the library shows a family member's example; no example by
# decision (weights LocalSR does not distribute); or not a picture at all.
RUN, HEAVY, NO_DOWNLOAD = "run", "heavy", "no-download"
BORROWS, NO_EXAMPLE, NO_PICTURE = "borrows", "no-example", "no-picture"
STATUSES = (RUN, HEAVY, NO_DOWNLOAD, BORROWS, NO_EXAMPLE, NO_PICTURE)
# Statuses whose models never have an example of their own.
WITHOUT_EXAMPLE = (BORROWS, NO_EXAMPLE, NO_PICTURE)
KINDS = ("upscale", "fix", "face", "step", "video", "interpolate", "edit")
VIEWS = ("detail", "whole")
USER_AGENT = "LocalSR-model-examples/1.0 (+https://github.com/HerRei/local-upscale)"
TERMINAL_EVENTS = {
    "job_completed": True,
    "video_job_completed": True,
    "job_failed": False,
    "job_cancelled": False,
    "protocol_error": False,
}


class ExampleError(RuntimeError):
    pass


# ---------------------------------------------------------------------------------------------
# The catalogs


@dataclass(frozen=True)
class Listed:
    """One model or variant of a catalog, with the fields recipes match on."""

    model_id: str
    catalog: str
    name: str
    fields: dict[str, Any]
    files: tuple[dict[str, Any], ...]
    model: Any = None


def _catalog_attribute_name(attribute: str) -> str:
    # MODEL_CATALOG -> models, VIDEO_MODEL_CATALOG -> video_models.
    return attribute.removesuffix("_CATALOG").lower() + "s"


def edit_catalog_path() -> Path:
    from localsr.core import model_catalog

    return Path(model_catalog.__file__).with_name("edit_catalog.json")


def list_catalog() -> list[Listed]:
    """Every catalog model in the library's order: each ``*_CATALOG`` tuple of the model
    catalog (a catalog added later is found by its name), then the editing catalog."""
    from localsr.core import model_catalog

    preferred = ["MODEL_CATALOG", "VIDEO_MODEL_CATALOG", "INTERPOLATION_MODEL_CATALOG"]
    found = sorted(
        name
        for name in dir(model_catalog)
        if name.endswith("_CATALOG") and isinstance(getattr(model_catalog, name), tuple)
    )
    ordered = [name for name in preferred if name in found] + [
        name for name in found if name not in preferred
    ]
    listed: list[Listed] = []
    for attribute in ordered:
        catalog = _catalog_attribute_name(attribute)
        for model in getattr(model_catalog, attribute):
            if isinstance(model, model_catalog.CatalogModel):
                fields = {
                    "stage": model.stage_kind,
                    "content": list(model.content),
                    "fixes": list(model.fixes),
                    "purposes": [purpose.value for purpose in model.purposes],
                    "native_scale": model.native_scale,
                    "pair_with": model.pair_with,
                    "architecture": model.architecture,
                    "family": getattr(model, "family", ""),
                }
                files = (
                    {
                        "role": "model",
                        "filename": model.filename,
                        "size_bytes": model.size_bytes,
                        "sha256": model.sha256,
                        "download_url": model.download_url,
                    },
                )
                name = model.display_name
            else:
                fields = {"family": model.family, "engine_kind": model.engine_kind}
                files = tuple(
                    {
                        "role": file.role,
                        "filename": file.filename,
                        "size_bytes": file.size_bytes,
                        "sha256": file.sha256,
                        "download_url": file.download_url,
                    }
                    for file in model.files
                )
                name = model.name.split(" — ", 1)[0]
            listed.append(Listed(model.model_id, catalog, name, fields, files, model))
    raw_edit = json.loads(edit_catalog_path().read_text(encoding="utf-8"))
    for entry in raw_edit["models"] if isinstance(raw_edit, dict) else raw_edit:
        fields = {
            "family": entry.get("family", ""),
            "kind": entry.get("kind", "edit_model"),
            "task": entry.get("task", ""),
            "speed": entry.get("speed", ""),
            "quantization": entry.get("quantization", ""),
        }
        listed.append(
            Listed(
                entry["model_id"],
                "edit",
                entry["name"],
                fields,
                tuple(entry.get("files", ())),
                entry,
            )
        )
    return listed


# ---------------------------------------------------------------------------------------------
# Sources and recipes


def load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def load_sources() -> dict[str, dict[str, Any]]:
    return {source["id"]: source for source in load_json(SOURCES_PATH)["sources"]}


def load_recipes() -> dict[str, Any]:
    return load_json(RECIPES_PATH)


def _field_matches(expected: Any, actual: Any) -> bool:
    if isinstance(actual, list):
        wanted = expected if isinstance(expected, list) else [expected]
        return all(item in actual for item in wanted)
    if isinstance(expected, list):
        return actual in expected
    return actual == expected


def recipe_matches(match: dict[str, Any], listed: Listed) -> bool:
    for key, expected in match.items():
        if key == "model_id":
            wanted = expected if isinstance(expected, list) else [expected]
            if listed.model_id not in wanted:
                return False
        elif key == "model_id_prefix":
            if not listed.model_id.startswith(expected):
                return False
        elif key == "catalog":
            if listed.catalog != expected:
                return False
        elif not _field_matches(expected, listed.fields.get(key)):
            return False
    return True


def recipe_for(listed: Listed, recipes: dict[str, Any]) -> dict[str, Any] | None:
    return next(
        (recipe for recipe in recipes["recipes"] if recipe_matches(recipe["match"], listed)),
        None,
    )


def selected(listed: list[Listed], recipes: dict[str, Any], only: str) -> list[Listed]:
    """The models ``--only`` names by model id or recipe id (shell patterns allowed)."""
    patterns = [part.strip() for part in only.split(",") if part.strip()]
    if not patterns:
        return listed
    chosen = []
    for item in listed:
        recipe = recipe_for(item, recipes)
        names = [item.model_id] + ([recipe["id"]] if recipe else [])
        if any(fnmatch.fnmatchcase(name, pattern) for name in names for pattern in patterns):
            chosen.append(item)
    return chosen


# ---------------------------------------------------------------------------------------------
# WebP files


def webp_size(data: bytes) -> tuple[int, int]:
    """Width and height of a WebP file (lossy, lossless or extended)."""
    if len(data) < 30 or data[:4] != b"RIFF" or data[8:12] != b"WEBP":
        raise ValueError("not a WebP file")
    chunk = data[12:16]
    if chunk == b"VP8 ":
        return (
            int.from_bytes(data[26:28], "little") & 0x3FFF,
            int.from_bytes(data[28:30], "little") & 0x3FFF,
        )
    if chunk == b"VP8L":
        bits = int.from_bytes(data[21:25], "little")
        return (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1
    if chunk == b"VP8X":
        return (
            int.from_bytes(data[24:27], "little") + 1,
            int.from_bytes(data[27:30], "little") + 1,
        )
    raise ValueError(f"unknown WebP chunk {chunk!r}")


def picture_files(entry: dict[str, Any]) -> list[tuple[str, int, int]]:
    """The (file, width, height) of every picture an entry names."""
    files = [
        (entry["before"], entry["width"], entry["height"]),
        (entry["after"], entry["width"], entry["height"]),
    ]
    whole = entry.get("whole")
    if whole:
        files += [
            (whole["before"], whole["width"], whole["height"]),
            (whole["after"], whole["width"], whole["height"]),
        ]
    for variant in entry.get("variants") or ():
        if isinstance(variant, dict) and variant.get("after"):
            files.append((str(variant["after"]), entry["width"], entry["height"]))
    return files


def entry_names(entry: dict[str, Any]) -> set[str]:
    """The files an entry names, whatever else it lacks."""
    pairs = [entry, entry.get("whole") or {}]
    names = {str(pair[key]) for pair in pairs for key in ("before", "after") if key in pair}
    for variant in entry.get("variants") or ():
        if isinstance(variant, dict) and variant.get("after"):
            names.add(str(variant["after"]))
    return names


# ---------------------------------------------------------------------------------------------
# --check


def check(examples_dir: Path = EXAMPLES_DIR) -> list[str]:
    """Problems of the manifest, its files and its coverage of the catalogs; empty when fine."""
    problems: list[str] = []
    recipes = load_recipes()
    sources = load_sources()
    output = recipes["output"]
    listed = list_catalog()
    by_id = {item.model_id: item for item in listed}
    manifest_path = examples_dir / MANIFEST_NAME
    try:
        manifest = load_json(manifest_path)
    except (OSError, ValueError) as error:
        return [f"{manifest_path}: cannot be read: {error}"]
    if not isinstance(manifest, list):
        return [f"{manifest_path}: must be a list of examples"]

    for recipe in recipes["recipes"]:
        if recipe.get("status", RUN) not in STATUSES:
            problems.append(f"recipe {recipe['id']}: unknown status {recipe.get('status')!r}")
        if recipe.get("status", RUN) == NO_PICTURE:
            continue
        if recipe.get("kind") not in KINDS:
            problems.append(f"recipe {recipe['id']}: unknown kind {recipe.get('kind')!r}")
        if recipe.get("source") not in sources:
            problems.append(f"recipe {recipe['id']}: unknown source {recipe.get('source')!r}")

    seen_ids: set[str] = set()
    named: set[str] = set()
    for index, entry in enumerate(manifest):
        label = f"example {entry.get('id', index)!r}"
        named |= entry_names(entry)
        missing = [
            key
            for key in ("id", "kind", "model_id", "before", "after", "alt", "source", "made")
            if not entry.get(key)
        ]
        missing += [key for key in ("width", "height") if not isinstance(entry.get(key), int)]
        if missing:
            problems.append(f"{label}: missing {', '.join(missing)}")
            continue
        if entry["id"] in seen_ids:
            problems.append(f"{label}: the id is used twice")
        seen_ids.add(entry["id"])
        if entry["id"] != entry["model_id"]:
            problems.append(f"{label}: the id must be the model id {entry['model_id']}")
        if entry["kind"] not in KINDS:
            problems.append(f"{label}: unknown kind {entry['kind']!r}")
        if entry.get("view", "detail") not in VIEWS:
            problems.append(f"{label}: unknown view {entry.get('view')!r}")
        if entry["model_id"] not in by_id:
            problems.append(f"{label}: {entry['model_id']} is in no catalog; remove the example")
        if entry["kind"] == "fix" and not entry.get("fix"):
            problems.append(f"{label}: a fix example names its fix")
        if entry["kind"] == "step" and not entry.get("step"):
            problems.append(f"{label}: a step example names its step")
        source = entry["source"]
        if source.get("id") not in sources:
            problems.append(f"{label}: the source id {source.get('id')!r} is not in sources.json")
        for key in ("title", "author", "url", "licence"):
            if not str(source.get(key, "")).strip():
                problems.append(f"{label}: the source has no {key}")
        if not str(source.get("url", "")).startswith("https://"):
            problems.append(f"{label}: the source URL is not https")
        made = entry["made"]
        for key in ("app", "settings"):
            if not str(made.get(key, "")).strip():
                problems.append(f"{label}: made.{key} is empty")
        if "(" in str(made.get("settings", "")):
            problems.append(f"{label}: made.settings holds a bracket; notes go in made.notes")
        if not isinstance(made.get("notes"), list):
            problems.append(f"{label}: made.notes must be a list")
        variants = entry.get("variants")
        if variants is not None:
            if not isinstance(variants, list) or not variants:
                problems.append(f"{label}: variants must be a non-empty list")
            else:
                for variant in variants:
                    if not isinstance(variant, dict) or not (
                        str(variant.get("label", "")).strip()
                        and str(variant.get("after", "")).strip()
                    ):
                        problems.append(f"{label}: each variant needs label and after")
                    elif "(" in str(variant.get("settings", "")):
                        problems.append(
                            f"{label}: variant settings holds a bracket; notes go in made.notes"
                        )
        if entry["kind"] == "edit":
            for key in ("prompt_title", "prompt", "base_model_id"):
                if not str(made.get(key, "")).strip():
                    problems.append(f"{label}: an edit example needs made.{key}")
        item = by_id.get(entry["model_id"])
        if item is not None and needs_ai_edited_label(item):
            if not str(entry["alt"]).startswith("AI-edited example:"):
                problems.append(f"{label}: alt must start with AI-edited example:")
            if not str(made.get("settings", "")).endswith(" · AI-edited"):
                problems.append(f"{label}: made.settings must end with · AI-edited")
        if "placeholder" in json.dumps(entry).lower():
            problems.append(f"{label}: still a placeholder")
        crop = entry.get("crop")
        if not (
            isinstance(crop, dict)
            and all(isinstance(crop.get(key), int) for key in ("x", "y", "width", "height"))
        ):
            problems.append(f"{label}: crop must give x, y, width and height in source pixels")
        for name, width, height in picture_files(entry):
            path = examples_dir / name
            if not path.is_file():
                problems.append(f"{label}: {name} is missing")
                continue
            data = path.read_bytes()
            try:
                size = webp_size(data)
            except ValueError as error:
                problems.append(f"{label}: {name}: {error}")
                continue
            if size != (width, height):
                problems.append(f"{label}: {name} is {size[0]} x {size[1]}, not {width} x {height}")
            if len(data) > output["max_file_bytes"]:
                problems.append(
                    f"{label}: {name} has {len(data)} bytes, more than {output['max_file_bytes']}"
                )

    present = {path.name for path in examples_dir.glob("*.webp")}
    for name in sorted(present - named):
        problems.append(f"{name} is in the examples folder but in no example")
    total = sum((examples_dir / name).stat().st_size for name in present)
    if total > output["budget_bytes"]:
        problems.append(
            f"the examples add up to {total} bytes, more than the budget of "
            f"{output['budget_bytes']}"
        )

    examples_of = {entry.get("model_id"): entry for entry in manifest}
    for item in listed:
        recipe = recipe_for(item, recipes)
        status = (recipe or {}).get("status", RUN)
        if recipe is None:
            problems.append(
                f"{item.model_id} ({item.catalog}) fits no recipe: add one to {RECIPES_PATH.name}"
            )
        elif item.model_id not in examples_of and status == RUN:
            problems.append(
                f"{item.model_id} has no example: run scripts/make_model_examples.py "
                f"--only {item.model_id} --models-dir DIR --download"
            )
        elif item.model_id in examples_of and status in WITHOUT_EXAMPLE:
            problems.append(f"{item.model_id} has an example, but its recipe is {status}")
    return problems + family_problems(listed, examples_of)


def family_problems(listed: list[Listed], examples_of: dict[str, dict[str, Any]]) -> list[str]:
    """Members of a family, and an add-on and the model it ran with, must show the same
    before picture at the same size and view, so that flipping between them compares models."""

    def shown(entry: dict[str, Any]) -> tuple[Any, ...]:
        return tuple(entry.get(key) for key in ("before", "width", "height", "view"))

    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for item in listed:
        family = item.fields.get("family", "")
        if family and item.model_id in examples_of:
            groups.setdefault((item.catalog, family), []).append(examples_of[item.model_id])
    problems = []
    for (_catalog, family), entries in sorted(groups.items()):
        if len({shown(entry) for entry in entries}) > 1:
            pictures = ", ".join(f"{entry['id']}: {entry.get('before')}" for entry in entries)
            problems.append(f"the family {family} shows different before pictures ({pictures})")
    for entry in examples_of.values():
        base = examples_of.get(str((entry.get("made") or {}).get("base_model_id", "")))
        if base is not None and base is not entry and shown(base) != shown(entry):
            problems.append(
                f"example {entry['id']!r} ran with {base['id']} but shows another before "
                f"picture ({entry.get('before')}, {base.get('before')})"
            )
    return problems


# ---------------------------------------------------------------------------------------------
# Models on disk


def _file_present(path: Path, size: int) -> bool:
    try:
        return path.is_file() and path.stat().st_size == size
    except OSError:
        return False


def bundle_folder(listed: Listed, model_dirs: list[Path]) -> Path | None:
    """A folder that holds every file of a several-file model, as the app installs it. The
    worker takes a video or interpolation bundle only from ``<models folder>/<family>``."""
    names = [listed.fields.get("family", "")]
    if listed.catalog == "edit":
        names += [listed.model_id, ""]
    for directory in model_dirs:
        for name in names:
            folder = directory / name if name else directory
            if all(_file_present(folder / f["filename"], f["size_bytes"]) for f in listed.files):
                return folder
    return None


def model_file(listed: Listed, model_dirs: list[Path]) -> Path | None:
    entry = listed.files[0]
    for directory in model_dirs:
        if _file_present(directory / entry["filename"], entry["size_bytes"]):
            return directory / entry["filename"]
    return None


def download(listed: Listed, model_dirs: list[Path]) -> None:
    """Fetch a missing model into the first models folder, checked against its pinned SHA-256."""
    from types import SimpleNamespace

    from localsr.core.model_catalog import download_model

    target = model_dirs[0]
    folder = target if listed.catalog == "models" else target / listed.fields.get("family", "")
    for entry in listed.files:
        destination = folder / entry["filename"]
        if _file_present(destination, entry["size_bytes"]):
            continue
        print(f"  downloading {entry['filename']} ({entry['size_bytes'] / 1e6:.0f} MB)", flush=True)
        download_model(SimpleNamespace(**entry), destination)


def located(listed: Listed, model_dirs: list[Path]) -> Path | None:
    if listed.catalog == "models":
        return model_file(listed, model_dirs)
    return bundle_folder(listed, model_dirs)


def model_root(item: Listed, recipe: dict[str, Any], model_dirs: list[Path]) -> Path:
    """The models folder a worker for this example needs: the one holding its video or
    interpolation bundle, else the first."""
    if recipe.get("kind") in ("video", "interpolate"):
        folder = bundle_folder(item, model_dirs)
        if folder is not None:
            return folder.parent
    return model_dirs[0]


# ---------------------------------------------------------------------------------------------
# Sources on disk


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(4 * 1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def source_path(source: dict[str, Any], cache: Path) -> Path:
    """The pinned source file, fetched once into the cache and checked by its SHA-256."""
    path = cache / "sources" / f"{source['id']}{Path(source['file']).suffix.lower()}"
    if not path.is_file():
        path.parent.mkdir(parents=True, exist_ok=True)
        partial = path.with_name(path.name + ".part")
        request = urllib.request.Request(source["file"], headers={"User-Agent": USER_AGENT})
        print(f"  fetching {source['file']}", flush=True)
        with urllib.request.urlopen(request, timeout=120) as response, partial.open("wb") as out:
            shutil.copyfileobj(response, out)
        partial.replace(path)
    digest = sha256_of(path)
    if digest != source["sha256"]:
        raise ExampleError(f"{path} has SHA-256 {digest}, not the pinned {source['sha256']}")
    return path


# ---------------------------------------------------------------------------------------------
# Pictures


@dataclass
class Picture:
    """The model's input and how its pixels map back to the source."""

    image: Any  # PIL image, RGB
    scale_x: float = 1.0
    scale_y: float = 1.0
    offset_x: float = 0.0
    offset_y: float = 0.0
    mask: Any = None  # PIL "L" image for steps that take painted marks
    notes: list[str] = field(default_factory=list)

    def to_source(self, x: float, y: float, width: float, height: float) -> dict[str, int]:
        return {
            "x": round(self.offset_x + x * self.scale_x),
            "y": round(self.offset_y + y * self.scale_y),
            "width": round(width * self.scale_x),
            "height": round(height * self.scale_y),
        }


def _resample(name: str) -> Any:
    from PIL import Image

    return {
        "lanczos": Image.Resampling.LANCZOS,
        "bicubic": Image.Resampling.BICUBIC,
        "box": Image.Resampling.BOX,
    }[name]


def _motion_blur(image: Any, length: int, angle: float) -> Any:
    import cv2
    import numpy as np

    kernel = np.zeros((length, length), np.float32)
    kernel[length // 2, :] = 1.0
    rotation = cv2.getRotationMatrix2D((length / 2 - 0.5, length / 2 - 0.5), angle, 1.0)
    kernel = cv2.warpAffine(kernel, rotation, (length, length))
    kernel /= kernel.sum()
    pixels = np.asarray(image).astype(np.float32)
    blurred = cv2.filter2D(pixels, -1, kernel, borderType=cv2.BORDER_REFLECT)
    from PIL import Image

    return Image.fromarray(np.clip(blurred + 0.5, 0, 255).astype(np.uint8))


def _draw_marks(image: Any, op: dict[str, Any]) -> tuple[Any, Any]:
    """Wide light marks, as dust and scratches on a print, and the mask that paints them."""
    import numpy as np
    from PIL import Image, ImageDraw, ImageFilter

    rng = np.random.default_rng(int(op["seed"]))
    width, height = image.size
    mask = Image.new("L", image.size, 0)
    draw = ImageDraw.Draw(mask)
    left, top, right, bottom = op.get("area", [0.0, 0.0, 1.0, 1.0])
    for _ in range(int(op["scratches"])):
        x = rng.uniform(left, right) * width
        y = rng.uniform(top, bottom) * height
        points = [(x, y)]
        heading = rng.uniform(0, math.pi)
        for _step in range(4):
            heading += rng.uniform(-0.35, 0.35)
            length = rng.uniform(0.04, 0.09) * width
            x += math.cos(heading) * length
            y += math.sin(heading) * length
            points.append((x, y))
        draw.line(points, fill=255, width=int(rng.integers(*op["scratch_width"])), joint="curve")
    for _ in range(int(op["blots"])):
        x = rng.uniform(left, right) * width
        y = rng.uniform(top, bottom) * height
        radius = rng.uniform(*op["blot_radius"])
        draw.ellipse((x - radius, y - radius * 0.8, x + radius, y + radius * 0.8), fill=255)
    pixels = np.asarray(image).astype(np.float32)
    tone = np.asarray(op.get("colour", [236, 232, 222]), np.float32)
    painted = (np.asarray(mask) > 127)[..., None]
    marked = np.where(painted, tone, pixels)
    # The paint covers each mark with a little to spare, as a brush does.
    grow = int(op.get("grow", 0))
    if grow:
        mask = mask.filter(ImageFilter.MaxFilter(2 * grow + 1))
    return Image.fromarray(marked.astype(np.uint8)), mask


def make_input(recipe: dict[str, Any], source_file: Path) -> Picture:
    """The model's input: the source with the recipe's ``prepare`` steps applied in order."""
    import io

    import numpy as np
    from PIL import Image, ImageOps

    with Image.open(source_file) as opened:
        image = ImageOps.exif_transpose(opened)
        image.load()
    picture = Picture(image)
    for op in recipe.get("prepare", []):
        kind = op["op"]
        current = picture.image
        if kind == "flatten":
            rgba = current.convert("RGBA")
            background = Image.new("RGBA", rgba.size, tuple(op.get("colour", [255, 255, 255])))
            picture.image = Image.alpha_composite(background, rgba).convert("RGB")
        elif kind == "crop":
            x, y, width, height = op["box"]
            picture.image = current.crop((x, y, x + width, y + height))
            picture.offset_x += x * picture.scale_x
            picture.offset_y += y * picture.scale_y
        elif kind == "resize":
            width = int(op["width"])
            height = int(op.get("height") or round(current.height * width / current.width))
            picture.image = current.convert("RGB").resize(
                (width, height), _resample(op.get("filter", "lanczos"))
            )
            picture.scale_x *= current.width / width
            picture.scale_y *= current.height / height
            picture.notes.append(f"reduced to {width} × {height} px by us")
        elif kind == "grey":
            picture.image = current.convert("L").convert("RGB")
        elif kind == "jpeg":
            buffer = io.BytesIO()
            current.convert("RGB").save(buffer, "JPEG", quality=int(op["quality"]))
            buffer.seek(0)
            picture.image = Image.open(buffer).convert("RGB")
            picture.notes.append(f"saved at JPEG quality {op['quality']} by us")
        elif kind == "noise":
            rng = np.random.default_rng(int(op["seed"]))
            pixels = np.asarray(current.convert("RGB")).astype(np.float32)
            pixels += rng.normal(0.0, float(op["sigma"]), pixels.shape)
            picture.image = Image.fromarray(np.clip(pixels + 0.5, 0, 255).astype(np.uint8))
            picture.notes.append(f"noise added by us (sigma {op['sigma']})")
        elif kind == "motion_blur":
            picture.image = _motion_blur(current.convert("RGB"), int(op["length"]), op["angle"])
            picture.notes.append(f"motion blur of {op['length']} px added by us")
        elif kind == "marks":
            picture.image, picture.mask = _draw_marks(current.convert("RGB"), op)
            picture.notes.append("marks drawn and painted over by us")
        else:
            raise ExampleError(f"recipe {recipe['id']}: unknown prepare step {kind!r}")
    picture.image = picture.image.convert("RGB")
    return picture


def detail_box(
    picture_size: tuple[int, int], focus: list[float], display: tuple[int, int], scale: int
) -> tuple[int, int, int, int]:
    """The input pixels whose result fills the display at 1:1, centred on ``focus``."""
    width = math.ceil(display[0] / scale)
    height = math.ceil(display[1] / scale)
    if width > picture_size[0] or height > picture_size[1]:
        raise ExampleError(
            f"the input of {picture_size[0]} x {picture_size[1]} px is smaller than the "
            f"{width} x {height} px a 1:1 detail needs"
        )
    left = round(focus[0] * picture_size[0] - width / 2)
    top = round(focus[1] * picture_size[1] - height / 2)
    left = min(max(left, 0), picture_size[0] - width)
    top = min(max(top, 0), picture_size[1] - height)
    return left, top, width, height


def context_box(
    picture_size: tuple[int, int], box: tuple[int, int, int, int], margin: int
) -> tuple[int, int, int, int]:
    left = max(box[0] - margin, 0)
    top = max(box[1] - margin, 0)
    right = min(box[0] + box[2] + margin, picture_size[0])
    bottom = min(box[1] + box[3] + margin, picture_size[1])
    return left, top, right - left, bottom - top


def fit(size: tuple[int, int], box: tuple[int, int]) -> tuple[int, int]:
    ratio = min(box[0] / size[0], box[1] / size[1], 1.0)
    return max(1, round(size[0] * ratio)), max(1, round(size[1] * ratio))


def save_webp(image: Any, path: Path, quality: int, lossless: bool = False) -> None:
    """One example file, without metadata; ``lossless`` for line art that lossy WebP fringes."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    image.save(temporary, "WEBP", quality=quality, method=6, lossless=lossless)
    temporary.replace(path)


# ---------------------------------------------------------------------------------------------
# The worker


class Worker:
    """A LocalSR worker process, sent the requests the desktop host sends."""

    def __init__(self, work: Path, model_root: Path, speed_table: Path | None = None) -> None:
        # The worker's models folder: where it fetches the face detector, and the only place
        # it takes a video or interpolation bundle from.
        self.model_root = model_root
        caches = work / "caches"
        for name in ("work", "coreml", "gpu-checks", "tmp"):
            (caches / name).mkdir(parents=True, exist_ok=True)
        environment = dict(
            os.environ,
            PYTHONPATH=str(SRC),
            PYTHONUTF8="1",
            LOCALSR_MODEL_DIR=str(model_root),
            LOCALSR_WORK_DIR=str(caches / "work"),
            LOCALSR_COREML_CACHE=str(caches / "coreml"),
            LOCALSR_ONNX_GATE_CACHE=str(caches / "gpu-checks"),
            LOCALSR_SPEED_TABLE=str(speed_table or caches / "speeds.json"),
            TMPDIR=str(caches / "tmp"),
        )
        self.log = (work / "worker.log").open("a", encoding="utf-8")
        self.process = subprocess.Popen(
            [sys.executable, "-m", "localsr.worker.server"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=self.log,
            text=True,
            encoding="utf-8",
            env=environment,
            cwd=str(work),
        )
        self.events: queue.Queue[dict[str, Any]] = queue.Queue()
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()
        self.wait_for("worker_ready", timeout=600)

    def _read(self) -> None:
        assert self.process.stdout is not None
        for line in self.process.stdout:
            try:
                self.events.put(json.loads(line))
            except ValueError:
                continue
        self.events.put({"type": "process_exit", "data": {}})

    def wait_for(self, kind: str, timeout: float) -> dict[str, Any]:
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ExampleError(f"the worker sent no {kind} in {timeout:.0f} s")
            try:
                event = self.events.get(timeout=remaining)
            except queue.Empty:
                continue
            if event.get("type") == "process_exit":
                raise ExampleError("the worker exited; see worker.log in the work folder")
            if event.get("type") == kind:
                return event.get("data") or {}

    def run(self, message_type: str, data: dict[str, Any], timeout: float) -> dict[str, Any]:
        assert self.process.stdin is not None
        self.process.stdin.write(json.dumps({"type": message_type, "data": data}) + "\n")
        self.process.stdin.flush()
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ExampleError(f"the job took longer than {timeout:.0f} s")
            try:
                event = self.events.get(timeout=remaining)
            except queue.Empty:
                continue
            kind = event.get("type")
            payload = event.get("data") or {}
            if kind == "process_exit":
                raise ExampleError("the worker exited; see worker.log in the work folder")
            if kind == "warning" or payload.get("level") in ("warning", "error"):
                print(f"    worker: {payload.get('message')}", flush=True)
            if payload.get("job_id") != data["job_id"] and kind != "protocol_error":
                continue
            if kind in TERMINAL_EVENTS:
                if not TERMINAL_EVENTS[kind]:
                    reason = payload.get("error_message") or payload.get("message") or payload
                    raise ExampleError(f"the {message_type} failed: {reason}")
                return payload

    def close(self) -> None:
        if self.process.poll() is None:
            try:
                assert self.process.stdin is not None
                self.process.stdin.write(json.dumps({"type": "shutdown_request", "data": {}}))
                self.process.stdin.write("\n")
                self.process.stdin.flush()
                self.process.wait(timeout=60)
            except (BrokenPipeError, OSError, subprocess.TimeoutExpired):
                self.process.kill()
                self.process.wait(timeout=30)
        self.log.close()


# ---------------------------------------------------------------------------------------------
# Jobs, as the host builds them (desktop/src-tauri/src/commands.rs::build_job_request)


@dataclass
class Run:
    """What one example needs: its model, the folders, the device and the open worker."""

    listed: Listed
    recipe: dict[str, Any]
    catalog: dict[str, Listed]
    model_dirs: list[Path]
    work: Path
    device: str
    timeout: float
    edit_runtime: str
    worker: Worker | None = None
    accept_terms: bool = False


def image_job(
    run: Run,
    job_id: str,
    input_path: Path,
    output_path: Path,
    model_path: str,
    stages: list[dict[str, Any]],
    output_scale: int,
    face: tuple[str, float] | None = None,
) -> dict[str, Any]:
    return {
        "job_id": job_id,
        "image_path": str(input_path),
        "model_path": model_path,
        "output_path": str(output_path),
        "scratch_directory": str(run.work / "caches" / "work"),
        "output_format": "png",
        "output_bit_depth": 8,
        "device": run.device,
        "tile_size": 256,
        "halo": 32,
        "precision": "auto",
        "jpeg_quality": 98,
        "preserve_metadata": False,
        "safe_memory": False,
        "neural_engine": NEURAL_ENGINE,
        "preview_enabled": False,
        "preview_max_fps": 2.0,
        "preview_max_dimension": 320,
        "output_scale": output_scale,
        "face_model_path": face[0] if face else None,
        "face_fidelity": face[1] if face else 0.7,
        "stages": stages,
        "allow_unverified_checkpoint": False,
        "approved_checkpoint_sha256": None,
    }


def require_model(run: Run, model_id: str) -> tuple[Listed, Path]:
    listed = run.catalog[model_id]
    path = located(listed, run.model_dirs)
    if path is None:
        raise ExampleError(f"{model_id} is not in the models folders; add --download")
    return listed, path


def run_image(run: Run, input_path: Path, output_path: Path, mask_path: Path | None) -> int:
    """Run the recipe's photo job; returns the output's scale."""
    job = run.recipe["job"]
    listed = run.listed
    path = str(require_model(run, listed.model_id)[1])
    job_type = job["type"]
    face = None
    if job_type == "upscale":
        scale = example_scale(run)
        stages = [
            {"kind": "upscale", "role": "primary", "model_id": listed.model_id, "model_path": path}
        ]
        model_path = path
    elif job_type == "face":
        primary_id = job.get("carrier_model") or listed.fields["pair_with"]
        primary = str(require_model(run, primary_id)[1])
        scale = int(run.catalog[primary_id].fields["native_scale"])
        strength = float(job.get("strength", 0.7))
        stages = [
            {"kind": "upscale", "role": "primary", "model_id": primary_id, "model_path": primary},
            {
                "kind": "faces",
                "step": "faces",
                "model_id": listed.model_id,
                "model_path": path,
                "params": {"strength": strength},
            },
        ]
        model_path = primary
    elif job_type == "restore":
        scale = 1
        stages = [
            {
                "kind": "restore",
                "role": "primary",
                "fix": job["fix"],
                "model_id": listed.model_id,
                "model_path": path,
            }
        ]
        model_path = path
    elif job_type == "step":
        scale = 1
        stage: dict[str, Any] = {
            "kind": step_kind(job["step"]),
            "step": job["step"],
            "model_id": listed.model_id,
            "model_path": path,
        }
        if job.get("params"):
            stage["params"] = job["params"]
        if mask_path is not None:
            stage["mask_path"] = str(mask_path)
        stages = [stage]
        model_path = ""
    else:
        raise ExampleError(f"recipe {run.recipe['id']}: unknown photo job {job_type!r}")
    request = image_job(
        run, f"example-{listed.model_id}", input_path, output_path, model_path, stages, scale, face
    )
    assert run.worker is not None
    run.worker.run("job_request", request, run.timeout)
    return scale


def step_kind(step_id: str) -> str:
    from localsr.core.steps import STEPS_BY_ID

    step = STEPS_BY_ID.get(step_id)
    return (step.stage_kind or step.id) if step is not None else step_id


def write_clip(frames: list[Any], path: Path, fps: float) -> None:
    """Frames as a lossless FFV1 clip, the input of a video job."""
    from fractions import Fraction

    import av
    import numpy as np

    with av.open(str(path), "w") as container:
        stream = container.add_stream("ffv1", rate=Fraction(fps).limit_denominator(1000))
        stream.width, stream.height = frames[0].size
        stream.pix_fmt = "yuv444p"
        for frame in frames:
            packet_frame = av.VideoFrame.from_ndarray(np.asarray(frame), format="rgb24")
            for packet in stream.encode(packet_frame):
                container.mux(packet)
        for packet in stream.encode():
            container.mux(packet)


def read_clip(path: Path) -> list[Any]:
    import av
    from PIL import Image

    with av.open(str(path)) as container:
        return [
            Image.fromarray(frame.to_ndarray(format="rgb24")) for frame in container.decode(video=0)
        ]


def clip_frames(recipe: dict[str, Any], source_file: Path) -> tuple[list[Any], float, Picture]:
    """The recipe's frames of a source video (every ``step``-th from ``first_frame``), resized
    as its ``prepare`` says; the picture maps them back to the source."""
    import av

    clip = recipe["clip"]
    first, count, step = int(clip["first_frame"]), int(clip["frames"]), int(clip.get("step", 1))
    last = first + (count - 1) * step
    frames = []
    with av.open(str(source_file)) as container:
        fps = float(container.streams.video[0].average_rate) / step
        for index, frame in enumerate(container.decode(video=0)):
            if index > last:
                break
            if index >= first and (index - first) % step == 0:
                frames.append(frame.to_image().convert("RGB"))
    if len(frames) < count:
        raise ExampleError(f"{source_file} has fewer than {last + 1} frames")
    picture = Picture(frames[0])
    for op in recipe.get("prepare", []):
        if op["op"] != "resize":
            raise ExampleError(f"recipe {recipe['id']}: a clip can only be resized")
        size = (int(op["width"]), int(op["height"]))
        picture.scale_x *= frames[0].width / size[0]
        picture.scale_y *= frames[0].height / size[1]
        picture.notes.append(f"reduced to {size[0]} × {size[1]} px by us")
        frames = [frame.resize(size, _resample(op.get("filter", "lanczos"))) for frame in frames]
    return frames, fps, picture


def video_job(run: Run, clip: Path, output: Path) -> dict[str, Any]:
    """A video job as the host sends it: a temporal model, or frame interpolation only."""
    job = run.recipe["job"]
    listed = run.listed
    data: dict[str, Any] = {
        "job_id": f"example-{listed.model_id}",
        "video_path": str(clip),
        "hdr_mode": "tone_map",
        "output_video_path": str(output),
        "container": "mkv",
        "video_codec": "ffv1",
        "external_ffmpeg": "",
        "crf": 18,
        "fps": None,
        "device": run.device,
        "tile_size": 256,
        "halo": 32,
        "precision": "auto",
        "safe_memory": False,
        "neural_engine": True,
        "keyframe_interval": None,
        "start_frame": None,
        "end_frame": None,
        "face_model_path": None,
        "face_fidelity": 0.7,
        "deflicker": False,
        "deflicker_window": 3,
        "allow_unverified_checkpoint": False,
        "preview_enabled": False,
        "preview_max_fps": 2.0,
        "preview_max_dimension": 320,
        "audio_denoise": False,
        "audio_denoise_model_id": None,
        "audio_denoise_bundle_dir": None,
        "temporary_directory": str(run.work / "caches" / "work"),
    }
    if job["type"] == "video":
        bundle = require_model(run, listed.model_id)[1]
        model = listed.model
        data.update(
            model_path="",
            model_kind=listed.fields["engine_kind"],
            video_model_id=listed.model_id,
            bundle_dir=str(bundle),
            temporal_window=model.temporal_window,
            temporal_overlap=model.temporal_overlap,
            target_resolution=int(job.get("target_resolution", 0)),
            video_low_memory=True,
            output_scale=int(job.get("output_scale", 4)),
            interpolation="off",
        )
    elif job["type"] == "interpolate":
        carrier = str(require_model(run, job["carrier_model"])[1])
        bundle = require_model(run, listed.model_id)[1]
        # Same size with frames added: the host sends no stages and the job's model, which
        # the engine skips at 1x (video_pipeline.skip_primary_sr).
        data.update(
            model_path=carrier,
            model_kind="spandrel_image",
            bundle_dir=None,
            temporal_window=0,
            temporal_overlap=0,
            target_resolution=0,
            output_scale=1,
            stages=[],
            interpolation=job["interpolation"],
            interpolation_order="after_upscale",
            slow_motion=False,
            interpolation_model_id=listed.model_id,
            interpolation_bundle_dir=str(bundle),
        )
    else:
        raise ExampleError(f"recipe {run.recipe['id']}: unknown video job {job['type']!r}")
    return data


def edit_job(run: Run, input_path: Path, output_path: Path) -> dict[str, Any]:
    job = run.recipe["job"]
    listed = run.listed
    if not run.edit_runtime:
        raise ExampleError("an edit example needs --edit-runtime (the sd-cli the app uses)")
    model = listed
    lora_path = None
    if is_addon(listed):
        addon = require_model(run, listed.model_id)[1]
        lora_path = str(addon / listed.files[0]["filename"])
        model = edit_base(run)
    bundle = require_model(run, model.model_id)[1]
    data: dict[str, Any] = {
        "job_id": f"example-{listed.model_id}",
        "image_path": str(input_path),
        "output_path": str(output_path),
        "model_id": model.model_id,
        "bundle_dir": str(bundle),
        "runtime_path": run.edit_runtime,
        "prompt": job["prompt"],
        "device": run.device,
        "max_dimension": int(job.get("max_dimension", 512)),
        "steps": int(model.model.get("default_steps", 40)),
        "seed": int(job.get("seed", 42)),
        "accepted_terms": run.accept_terms,
        "scratch_directory": str(run.work / "caches" / "work"),
    }
    if lora_path is not None:
        data.update(speed=listed.fields["speed"], lightning_lora_path=lora_path)
    return data


# ---------------------------------------------------------------------------------------------
# One example


def needs_ai_edited_label(listed: Listed) -> bool:
    return listed.fields.get("family") == "flux-3-image-klein"


def display_settings(run: Run, scale: int) -> str:
    """The job in the plan line's words; what we did to the source goes in ``made.notes``."""
    job = run.recipe["job"]
    name = run.listed.name
    if job["type"] == "upscale":
        text = f"{scale}× · {name}"
    elif job["type"] == "face":
        primary_id = job.get("carrier_model") or run.listed.fields["pair_with"]
        primary = run.catalog[primary_id].name
        strength = round(float(job.get("strength", 0.7)) * 100)
        text = f"{scale}× · {primary} · Faces · {name} · strength {strength} %"
    elif job["type"] == "restore":
        from localsr.core.steps import STEPS_BY_ID

        text = f"Same size · {STEPS_BY_ID[job['fix']].label} · {name}"
    elif job["type"] == "step":
        from localsr.core.steps import STEPS_BY_ID

        step = STEPS_BY_ID.get(job["step"])
        label = step.label if step is not None else job["step"]
        params = "".join(
            f" · {param_words(key, value)}" for key, value in sorted(job.get("params", {}).items())
        )
        text = f"Same size · {label} · {name}{params}"
    elif job["type"] == "video":
        text = f"Video {job.get('output_scale', 4)}× · {name}"
    elif job["type"] == "interpolate":
        text = f"Same size · {INTERPOLATION_WORDS[job['interpolation']]} · {name}"
    else:
        base = edit_base(run)
        with_base = f" with {base.name}" if base is not run.listed else ""
        steps = run.listed.model.get("default_steps", 40)
        text = (
            f"Edit · {name}{with_base} · “{job['prompt_title']}” prompt · "
            f"{job.get('max_dimension', 512)} px · {steps} steps · seed {job.get('seed', 42)}"
        )
    if needs_ai_edited_label(run.listed):
        text += " · AI-edited"
    return text


# The plan line's words for the frame interpolation choices (planLine.ts, worker.rs).
INTERPOLATION_WORDS = {"x2": "2× frames", "x4": "4× frames", "fps60": "60 fps", "fps120": "120 fps"}


def param_words(key: str, value: Any) -> str:
    """A step parameter as the window words it: a strength of 0 to 1 as a percentage."""
    if key.endswith("strength") and isinstance(value, float) and 0 <= value <= 1:
        return f"strength {round(value * 100)} %"
    return f"{key.replace('_', ' ')} {value}"


def edit_base(run: Run) -> Listed:
    """The editing model an edit example ran with: the model itself, or an add-on's model."""
    return run.catalog[run.recipe["job"]["base_model"]] if is_addon(run.listed) else run.listed


def is_addon(listed: Listed) -> bool:
    return listed.fields.get("kind") == "speed_addon"


@dataclass
class Result:
    """A model's input and output, and where the shown detail lies in them."""

    picture: Picture
    model_input: Any
    model_output: Any
    scale: int
    # The shown detail, in input pixels of ``model_input`` (x, y, width, height).
    box: tuple[int, int, int, int]
    # Where ``model_input`` lies in the picture the recipe made (x, y, width, height).
    context: tuple[int, int, int, int]
    notes: list[str]


def example_scale(run: Run) -> int:
    """The scale the example runs at: the recipe's own ``scale`` (for a model whose catalog
    entry names none), else the model's or, for a face model, its upscaler's."""
    kind = run.recipe["kind"]
    if "scale" in run.recipe:
        return int(run.recipe["scale"])
    if kind == "upscale":
        return int(run.listed.fields.get("native_scale", 1))
    if kind == "face":
        primary_id = run.recipe["job"].get("carrier_model") or run.listed.fields["pair_with"]
        return int(run.catalog[primary_id].fields["native_scale"])
    return 1


def run_clip(run: Run, source_file: Path, folder: Path, display: tuple[int, int]) -> Result:
    """A video model or frame interpolation on the recipe's clip."""
    from PIL import Image

    recipe = run.recipe
    frames, fps, picture = clip_frames(recipe, source_file)
    clip = folder / "input.mkv"
    write_clip(frames, clip, fps)
    result = folder / "output.mkv"
    result.unlink(missing_ok=True)
    assert run.worker is not None
    run.worker.run("video_job_request", video_job(run, clip, result), run.timeout)
    out_frames = read_clip(result)
    notes = list(picture.notes)
    first, step = int(recipe["clip"]["first_frame"]), int(recipe["clip"].get("step", 1))
    if recipe["kind"] == "video":
        middle = len(frames) // 2
        before, after = frames[middle], out_frames[middle]
        scale = after.width // before.width
        notes.append(f"frame {first + middle * step}, the middle of the {len(frames)} frames run")
    else:
        pair = int(recipe["clip"]["pair"])
        factor = (len(out_frames) - 1) // (len(frames) - 1)
        before = Image.blend(frames[pair], frames[pair + 1], 0.5)
        after = out_frames[pair * factor + factor // 2]
        scale = 1
        one, two = first + pair * step, first + (pair + 1) * step
        notes.append(
            f"before: frames {one} and {two} laid over each other; after: the frame the model "
            "made between them"
        )
    box = detail_box(before.size, recipe["focus"], display, scale)
    return Result(picture, before, after, scale, box, (0, 0, *before.size), notes)


def run_picture(run: Run, source_file: Path, folder: Path, display: tuple[int, int]) -> Result:
    """A photo or edit job on the recipe's picture, or on the part of it around the detail."""
    from PIL import Image

    recipe = run.recipe
    kind = recipe["kind"]
    picture = make_input(recipe, source_file)
    width, height = picture.image.size
    scale = example_scale(run)
    if kind == "edit":
        box = context = (0, 0, width, height)
    else:
        box = detail_box(picture.image.size, recipe["focus"], display, scale)
        context = (
            (0, 0, width, height)
            if recipe.get("context") == "whole"
            else context_box(picture.image.size, box, int(recipe.get("margin", 48)))
        )
    edges = (context[0], context[1], context[0] + context[2], context[1] + context[3])
    model_input = picture.image.crop(edges)
    input_path = folder / "input.png"
    model_input.save(input_path)
    mask_path = None
    if picture.mask is not None:
        mask_path = folder / "mask.png"
        picture.mask.crop(edges).save(mask_path)
    output_path = folder / "output.png"
    output_path.unlink(missing_ok=True)
    assert run.worker is not None
    if kind == "edit":
        run.worker.run("edit_job_request", edit_job(run, input_path, output_path), run.timeout)
    elif run_image(run, input_path, output_path, mask_path) != scale:
        raise ExampleError(f"the job did not run at the recipe's {scale}x")
    with Image.open(output_path) as opened:
        model_output = opened.copy()
    expected = (model_input.width * scale, model_input.height * scale)
    if kind != "edit" and model_output.size != expected:
        raise ExampleError(f"the result is {model_output.size}, not {expected}")
    box = (box[0] - context[0], box[1] - context[1], box[2], box[3])
    return Result(picture, model_input, model_output, scale, box, context, list(picture.notes))


def make_example(run: Run, sources: dict[str, Any], cache: Path, output: dict[str, Any]) -> dict:
    """Run one model and write its pictures; returns its manifest entry."""
    from PIL import Image

    import localsr

    recipe = run.recipe
    source = sources[recipe["source"]]
    source_file = source_path(source, cache)
    folder = run.work / "jobs" / run.listed.model_id
    folder.mkdir(parents=True, exist_ok=True)
    display = (int(output["width"]), int(output["height"]))
    quality = {view: int(value) for view, value in output["quality"].items()}
    lossless = bool(recipe.get("lossless", False))
    views = recipe.get("views", ["detail"])
    after_slug = run.listed.model_id.replace("_", "-")
    before_slug = recipe.get("before_name", recipe["id"])
    started = time.monotonic()
    clip = recipe["kind"] in ("video", "interpolate")
    result = (run_clip if clip else run_picture)(run, source_file, folder, display)
    scale, picture, context, notes = result.scale, result.picture, result.context, result.notes

    if views[0] == "detail":
        x, y, width, height = result.box
        offset_x = (width * scale - display[0]) // 2
        offset_y = (height * scale - display[1]) // 2
        region = result.model_input.crop((x, y, x + width, y + height))
        if scale > 1:
            region = region.resize((width * scale, height * scale), Image.Resampling.BICUBIC)
            notes.append(f"before enlarged {scale}× with bicubic for display")
        before = region.crop((offset_x, offset_y, offset_x + display[0], offset_y + display[1]))
        left, top = x * scale + offset_x, y * scale + offset_y
        after = result.model_output.crop((left, top, left + display[0], top + display[1]))
        size = display
        crop = picture.to_source(
            context[0] + x + offset_x / scale,
            context[1] + y + offset_y / scale,
            display[0] / scale,
            display[1] / scale,
        )
        before_name = f"{before_slug}-x{scale}-before.webp" if scale > 1 else ""
    else:
        size = fit(result.model_input.size, display)
        before = result.model_input.resize(size, Image.Resampling.LANCZOS)
        after = result.model_output.resize(size, Image.Resampling.LANCZOS)
        crop = picture.to_source(*context)
        before_name = ""
    before_name = before_name or f"{before_slug}-before.webp"
    after_name = f"{after_slug}-after.webp"
    save_webp(before.convert("RGB"), EXAMPLES_DIR / before_name, quality[views[0]], lossless)
    save_webp(after, EXAMPLES_DIR / after_name, quality[views[0]], lossless)

    entry: dict[str, Any] = {"id": run.listed.model_id, "kind": recipe["kind"]}
    job = recipe["job"]
    if recipe["kind"] == "fix":
        entry["fix"] = job["fix"]
    if recipe["kind"] == "step":
        entry["step"] = job["step"]
    entry.update(
        model_id=run.listed.model_id,
        view=views[0],
        before=before_name,
        after=after_name,
        width=size[0],
        height=size[1],
        crop=crop,
    )
    if "whole" in views[1:]:
        whole_size = fit(result.model_input.size, display)
        entry["whole"] = {
            "before": f"{before_slug}-whole-before.webp",
            "after": f"{after_slug}-whole-after.webp",
            "width": whole_size[0],
            "height": whole_size[1],
        }
        for picture_of, name in (
            (result.model_input.convert("RGB"), entry["whole"]["before"]),
            (result.model_output, entry["whole"]["after"]),
        ):
            save_webp(
                picture_of.resize(whole_size, Image.Resampling.LANCZOS),
                EXAMPLES_DIR / name,
                quality["whole"],
                lossless,
            )
    alt = recipe["alt"].format(name=run.listed.name, scale=scale)
    if needs_ai_edited_label(run.listed):
        alt = f"AI-edited example: {alt.removeprefix('Example: ')}"
    entry.update(
        alt=alt,
        source={
            "id": source["id"],
            "title": source["title"],
            "author": source["author"],
            "url": source["page"],
            "licence": source["licence"],
        },
        made={
            "app": localsr.__version__.split("-", 1)[0],
            "settings": display_settings(run, scale),
            "notes": notes + list(recipe.get("notes", [])),
        },
    )
    if recipe["kind"] == "edit":
        entry["made"].update(
            prompt_title=job["prompt_title"],
            prompt=job["prompt"],
            base_model_id=edit_base(run).model_id,
        )
    entry["made"].update(
        device=device_name(run.device), seconds=round(time.monotonic() - started, 1)
    )
    return entry


def device_name(device: str) -> str:
    if sys.platform == "darwin":
        try:
            chip = subprocess.run(
                ["sysctl", "-n", "machdep.cpu.brand_string"],
                capture_output=True,
                text=True,
                timeout=10,
                check=True,
            ).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            chip = platform.machine()
        return f"{chip} ({device})"
    if device.startswith("cuda"):
        import torch

        return f"{torch.cuda.get_device_name(int(device.partition(':')[2] or 0))} ({device})"
    return f"{platform.processor() or platform.machine()} ({device})"


def default_device() -> str:
    import torch

    if torch.cuda.is_available():
        return "cuda:0"
    if torch.backends.mps.is_available():
        return "mps"
    return "cpu"


# ---------------------------------------------------------------------------------------------
# The manifest


def write_manifest(entries: dict[str, dict[str, Any]], order: list[str]) -> None:
    """The examples in catalog order, then any file the folder holds that no example names
    removed."""
    ranked = sorted(
        entries.values(),
        key=lambda entry: order.index(entry["model_id"]) if entry["model_id"] in order else 9999,
    )
    path = EXAMPLES_DIR / MANIFEST_NAME
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(ranked, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)
    named = {name for entry in ranked for name in entry_names(entry)}
    for stale in EXAMPLES_DIR.glob("*.webp"):
        if stale.name not in named:
            stale.unlink()


def contact_sheet(entries: list[dict[str, Any]], path: Path) -> None:
    """Every pair side by side, for looking at them all at once."""
    from PIL import Image, ImageDraw

    rows = []
    for entry in entries:
        for before, after in [(entry["before"], entry["after"])] + (
            [(entry["whole"]["before"], entry["whole"]["after"])] if entry.get("whole") else []
        ):
            rows.append((entry["id"], before, after))
    width, height = 624, 390
    sheet = Image.new("RGB", (width * 2, (height + 24) * max(1, len(rows))), (40, 40, 40))
    draw = ImageDraw.Draw(sheet)
    for index, (name, before, after) in enumerate(rows):
        top = index * (height + 24)
        draw.text((6, top + 6), name, fill=(240, 240, 240))
        for column, file in enumerate((before, after)):
            with Image.open(EXAMPLES_DIR / file) as picture:
                tile = picture.convert("RGBA")
                checker = Image.new("RGBA", tile.size, (200, 200, 200, 255))
                checker.alpha_composite(tile)
                sheet.paste(checker.convert("RGB"), (column * width, top + 24))
    path.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(path)


# ---------------------------------------------------------------------------------------------
# --list


def heavy_command(item: Listed, recipe: dict[str, Any]) -> str:
    parts = ["python scripts/make_model_examples.py", f"--only {item.model_id}"]
    if recipe.get("status") == NO_DOWNLOAD:
        parts.append("--models-dir FOLDER_WITH_THE_CHECKPOINT --download --include-heavy")
    else:
        parts.append("--models-dir MODELS --download --include-heavy --device cuda:0")
    parts.append("--work-dir WORK")
    if recipe["kind"] == "edit":
        parts.append("--edit-runtime SD_CLI")
    return " ".join(parts)


def print_list(listed: list[Listed], model_dirs: list[Path]) -> None:
    recipes = load_recipes()
    manifest_path = EXAMPLES_DIR / MANIFEST_NAME
    made = (
        {entry["model_id"] for entry in load_json(manifest_path)}
        if manifest_path.is_file()
        else set()
    )
    for item in listed:
        recipe = recipe_for(item, recipes)
        status = recipe.get("status", RUN) if recipe else "NO RECIPE"
        on_disk = ""
        if model_dirs:
            on_disk = " on disk" if located(item, model_dirs) else " not on disk"
        size = sum(int(f.get("size_bytes", 0)) for f in item.files) / 1e9
        print(
            f"{item.model_id:34} {item.catalog:21} {(recipe or {}).get('id', '-'):20} "
            f"{status:10} {'made' if item.model_id in made else '-':5} {size:6.2f} GB{on_disk}"
        )
        if recipe and status in (HEAVY, NO_DOWNLOAD):
            print(f"    {recipe.get('reason', '')}")
            print(f"    {heavy_command(item, recipe)}")
        elif recipe and status in WITHOUT_EXAMPLE:
            print(f"    {recipe.get('reason', '')}")


# ---------------------------------------------------------------------------------------------
# --measure


MEASURE_REFERENCE = "realesrgan_x4plus"
# --neural-engine off sends neural_engine false, so a Core ML model runs through PyTorch.
NEURAL_ENGINE = True
LOAD_LIMIT = 4.0


def cpu_idle() -> float:
    """The share of CPU time the machine spent idle over the last second (top's second
    sample); 0 when it cannot be read."""
    try:
        text = subprocess.run(
            ["/usr/bin/top", "-l", "2", "-n", "0", "-s", "1"], capture_output=True, text=True
        ).stdout
        line = [row for row in text.splitlines() if row.startswith("CPU usage")][-1]
        return float(line.split(",")[-1].split("%")[0])
    except (OSError, IndexError, ValueError):
        return 0.0


def other_measuring_process(ps_lines: list[str], own_pid: int) -> bool:
    """Whether a ``ps -Ao pid,command`` listing has another python process running this script
    with --measure. A shell or a wrapper whose command line only mentions the script (a
    ``bash -c "python make_model_examples.py --measure"``, an ssh, a log tail) is not one, and
    neither is this process (``own_pid``)."""
    for line in ps_lines:
        pid, _, command = line.strip().partition(" ")
        if not pid.isdigit() or int(pid) == own_pid:
            continue
        words = command.split()
        if not words or not Path(words[0]).name.lower().startswith("python"):
            continue
        script = next((word for word in words[1:] if not word.startswith("-")), "")
        if Path(script).name == "make_model_examples.py" and "--measure" in words:
            return True
    return False


def quiet_load() -> float:
    """Wait until the 1-minute load average is below LOAD_LIMIT twice in a row (30 s apart)
    and no other make_model_examples.py --measure runs; returns the load that let it go."""
    clear = 0
    while True:
        load = os.getloadavg()[0]
        others = subprocess.run(
            ["/bin/ps", "-Ao", "pid,command"], capture_output=True, text=True
        ).stdout.splitlines()
        busy = other_measuring_process(others, os.getpid())
        # On a Mac the load average also counts idle daemon threads: 4 to 6 with 70 % of
        # the CPU idle is a quiet machine, so a load under 6 with 65 % idle passes as well.
        quiet = load < LOAD_LIMIT or (load < 6.0 and cpu_idle() >= 65.0)
        clear = clear + 1 if quiet and not busy else 0
        if clear >= 2:
            return load
        print(
            f"    waiting: load {load:.1f}{' and another measuring process' if busy else ''}",
            flush=True,
        )
        time.sleep(30)


def measured_entry(table: Path, model_id: str) -> dict[str, Any] | None:
    """The newest speed-table entry of one model (its backend, request and seconds)."""
    try:
        entries = load_json(table).get("entries", {}).values()
    except (OSError, ValueError, AttributeError):
        return None
    found = [entry for entry in entries if entry.get("subject") == model_id]
    return max(found, key=lambda entry: entry["updated"]) if found else None


def measure(
    chosen: list[Listed],
    base: Run,
    sources: dict[str, Any],
    repeat: int = 1,
    gate: bool = False,
    json_out: Path | None = None,
    fetch: bool = False,
) -> int:
    """Run each tiled model on its recipe's whole prepared picture ``repeat`` times and print
    the seconds per megapixel the worker's speed table learned, the backend it ran on and the
    ratio to Real-ESRGAN ×4 (the median of its runs). A fresh table per run, so every value is
    one measurement. With ``gate`` each run waits for a quiet machine (``quiet_load``). Writes
    no file but its work folder, and ``json_out`` (one JSON line per run) if given.
    ``base`` is the reference model's run; each model's run is made from it. With ``fetch``
    (--download) the models that are not in the models folders are downloaded first."""
    import statistics

    recipes = load_recipes()
    tiled = [
        item
        for item in chosen
        if item.catalog == "models"
        and item.fields.get("stage") in ("upscale", "restore", "deblock")
        and item.fields.get("architecture") != "DDColor"
        and (recipe_for(item, recipes) or {}).get("kind") in ("upscale", "fix")
    ]
    reference = base.catalog[MEASURE_REFERENCE]
    tiled = [reference] + [item for item in tiled if item is not reference]
    if fetch:
        for item in tiled:
            if located(item, base.model_dirs) is None:
                download(item, base.model_dirs)
    table = base.work / "caches" / "speeds-measure.json"
    worker = Worker(base.work, base.model_dirs[0], speed_table=table)
    medians: dict[str, float] = {}
    try:
        print(
            f"{'model':30} {'backend':12} {'run':>3} {'MP out':>7} {'s/MP':>8} "
            f"{'load':>11} {'ratio':>6}",
            flush=True,
        )
        for item in tiled:
            recipe = recipe_for(item, recipes)
            assert recipe is not None
            run = dataclasses.replace(base, listed=item, recipe=recipe, worker=worker)
            folder = base.work / "measure" / item.model_id
            folder.mkdir(parents=True, exist_ok=True)
            picture = make_input(recipe, source_path(sources[recipe["source"]], base.work))
            picture.image.save(folder / "input.png")
            speeds: list[float] = []
            backend = ""
            for number in range(1, repeat + 1):
                entry = None
                failed = False
                # A run that learned no speed (the engine restarted it at a smaller tile
                # size, say) is made again, up to three times.
                for _attempt in range(3):
                    before = quiet_load() if gate else os.getloadavg()[0]
                    table.unlink(missing_ok=True)
                    (folder / "output.png").unlink(missing_ok=True)
                    try:
                        scale = run_image(run, folder / "input.png", folder / "output.png", None)
                    except ExampleError as error:
                        print(f"{item.model_id:30} failed: {error}", flush=True)
                        failed = True
                        break
                    after = os.getloadavg()[0]
                    megapixels = picture.image.width * picture.image.height * scale * scale / 1e6
                    entry = measured_entry(table, item.model_id)
                    if entry is not None:
                        break
                    print(f"{item.model_id:30} {megapixels:7.1f} no speed learned", flush=True)
                if failed or entry is None:
                    break
                backend = entry["backend"]
                speeds.append(float(entry["seconds"]))
                print(
                    f"{item.model_id:30} {backend:12} {number:3} {megapixels:7.1f} "
                    f"{entry['seconds']:8.3f} {before:5.1f}>{after:5.1f}",
                    flush=True,
                )
                if json_out is not None:
                    with json_out.open("a", encoding="utf-8") as handle:
                        handle.write(
                            json.dumps(
                                {
                                    "model_id": item.model_id,
                                    "backend": backend,
                                    "neural_engine": NEURAL_ENGINE,
                                    "run": number,
                                    "megapixels": megapixels,
                                    "seconds_per_mp": entry["seconds"],
                                    "load_before": before,
                                    "load_after": after,
                                }
                            )
                            + "\n"
                        )
            if not speeds:
                continue
            median = statistics.median(speeds)
            medians[item.model_id] = median
            reference_median = medians.get(MEASURE_REFERENCE)
            ratio = f"{median / reference_median:6.2f}" if reference_median else "     -"
            print(
                f"{item.model_id:30} {backend:12} median {median:8.3f} "
                f"(min {min(speeds):.3f}, max {max(speeds):.3f}) ratio {ratio}",
                flush=True,
            )
    finally:
        worker.close()
    return 0 if medians else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__.split("\n\n", 1)[0],
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--check", action="store_true", help="check the manifest and files")
    parser.add_argument("--list", action="store_true", help="list every model and its recipe")
    parser.add_argument(
        "--measure",
        action="store_true",
        help="print seconds per megapixel of each tiled model (for relative_time)",
    )
    parser.add_argument("--repeat", type=int, default=1, help="--measure: runs per model")
    parser.add_argument(
        "--wait-quiet",
        action="store_true",
        help="--measure: before each run wait for a 1-minute load below 4 twice in a row",
    )
    parser.add_argument(
        "--neural-engine",
        choices=("on", "off"),
        default="on",
        help="--measure: off sends neural_engine false, so Core ML models run on PyTorch",
    )
    parser.add_argument("--json-out", type=Path, help="--measure: one JSON line per run")
    parser.add_argument("--only", default="", help="model or recipe ids, comma separated")
    parser.add_argument(
        "--models-dir",
        action="append",
        type=Path,
        default=[],
        help="a folder of models (repeatable); downloads go to the first",
    )
    parser.add_argument("--download", action="store_true", help="fetch missing models")
    parser.add_argument("--work-dir", type=Path, help="jobs, worker caches and fetched sources")
    parser.add_argument("--device", default="", help="mps, cuda:0 or cpu (default: the best)")
    parser.add_argument("--edit-runtime", default="", help="the sd-cli of the editing models")
    parser.add_argument("--timeout", type=float, default=3 * 3600, help="seconds per job")
    parser.add_argument(
        "--include-heavy", action="store_true", help="run heavy and no-download recipes too"
    )
    parser.add_argument(
        "--accept-terms",
        action="store_true",
        help="confirm acceptance of model terms for models with terms_acceptance_required",
    )
    parser.add_argument("--sheet", type=Path, help="also write a contact sheet PNG")
    args = parser.parse_args(argv)

    if args.check:
        problems = check()
        for problem in problems:
            print(problem, file=sys.stderr)
        if not problems:
            print(f"examples: {len(load_json(EXAMPLES_DIR / MANIFEST_NAME))} entries are fine")
        return 1 if problems else 0

    listed = list_catalog()
    if args.list:
        print_list(listed, args.models_dir)
        return 0

    if not args.models_dir:
        parser.error("--models-dir is needed to make examples")
    recipes = load_recipes()
    sources = load_sources()
    chosen = selected(listed, recipes, args.only)
    work = args.work_dir or Path(tempfile.gettempdir()) / "localsr-model-examples"
    work.mkdir(parents=True, exist_ok=True)
    manifest_path = EXAMPLES_DIR / MANIFEST_NAME
    entries = {entry["id"]: entry for entry in load_json(manifest_path)}
    catalog = {item.model_id: item for item in listed}
    device = args.device or default_device()
    if args.measure:
        reference = catalog[MEASURE_REFERENCE]
        base = Run(
            reference,
            recipe_for(reference, recipes) or {},
            catalog,
            args.models_dir,
            work,
            device,
            args.timeout,
            "",
        )
        global NEURAL_ENGINE
        NEURAL_ENGINE = args.neural_engine == "on"
        return measure(
            chosen, base, sources, args.repeat, args.wait_quiet, args.json_out, args.download
        )
    worker: Worker | None = None
    failed: list[str] = []
    try:
        for item in chosen:
            recipe = recipe_for(item, recipes)
            if recipe is None:
                print(f"{item.model_id}: no recipe", flush=True)
                failed.append(item.model_id)
                continue
            status = recipe.get("status", RUN)
            if status in WITHOUT_EXAMPLE or (status != RUN and not args.include_heavy):
                print(f"{item.model_id}: skipped ({status})", flush=True)
                continue
            print(f"{item.model_id}: {recipe['id']}", flush=True)
            run = Run(
                item,
                recipe,
                catalog,
                args.models_dir,
                work,
                device,
                args.timeout,
                args.edit_runtime,
                accept_terms=args.accept_terms,
            )
            try:
                needed = [item.model_id] + [
                    model_id
                    for model_id in (
                        (recipe["job"].get("carrier_model") or item.fields.get("pair_with", ""))
                        if recipe["kind"] == "face"
                        else "",
                        recipe["job"].get("carrier_model", ""),
                        recipe["job"].get("base_model", ""),
                    )
                    if model_id
                ]
                for model_id in needed:
                    if located(catalog[model_id], args.models_dir) is None:
                        if not args.download:
                            raise ExampleError(f"{model_id} is not in the models folders")
                        download(catalog[model_id], args.models_dir)
                root = model_root(item, recipe, args.models_dir)
                if worker is not None and worker.model_root != root:
                    worker.close()
                    worker = None
                if worker is None:
                    worker = Worker(work, root)
                run.worker = worker
                entry = make_example(run, sources, work, recipes["output"])
            except ExampleError as error:
                print(f"  failed: {error}", flush=True)
                failed.append(item.model_id)
                if worker is not None and worker.process.poll() is not None:
                    worker.close()
                    worker = None
                continue
            # The example replaces any earlier one of the same model, whatever its id.
            entries = {
                key: value for key, value in entries.items() if value["model_id"] != item.model_id
            }
            entries[entry["id"]] = entry
            write_manifest(entries, [model.model_id for model in listed])
            print(
                f"  {entry['before']} / {entry['after']} in {entry['made']['seconds']} s",
                flush=True,
            )
    finally:
        if worker is not None:
            worker.close()
    if args.sheet:
        contact_sheet(
            [entries[item.model_id] for item in chosen if item.model_id in entries], args.sheet
        )
    if failed:
        print(f"failed: {', '.join(failed)}", file=sys.stderr)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
