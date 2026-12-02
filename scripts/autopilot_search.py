#!/usr/bin/env python3
"""The planner's search (docs/design/autopilot.md, 6.3 and 6.4): run complete plans, score them
against the preset, and write the search table `export_autopilot.py --search` turns into the host's
table `desktop/src-tauri/resources/autopilot.json`.

    run    --sources DIR --out DIR [--models-dir DIR | --stand-in] [options]
           Degrade clean photos with recorded recipes, check each degraded picture with the photo
           check (`--diagnoser`), and run, on 256 px squares of it, the preset and every plan of the
           menu to the last step, for each Quality and Size. One line per run goes to
           `OUT/runs.jsonl` (the plan, the baseline it is compared with, the recipe, every judge's
           value); a run already in the log is skipped, so the job resumes after a reset.
    table  --out DIR [--output FILE] [options]
           Scores the log and writes the search table (`OUT/search-table.json`): per Quality, Size,
           plan and the picture's noise and JPEG level, `gain`, `spread`, `chance_helps`, `count`.
           Also fixes Quick's price of time (`lambda.quick`) by the rule of 6.2.

The engine's own step functions run the plans (`PatchRunner`, the code of the preview patch), so a
plan here is what a job does to that square. Pictures: a clean source of at least 2048 px is cut
to the area of a scene, reduced 4x with antialiasing (the scene), and degraded; the reference of a
Size is the same area reduced 4/Size times, so a plan's output meets it pixel for pixel.

The diagnosis the table is binned by is a setting, since the final network is not chosen yet:
`--diagnoser rules` (candidate R), `network` (candidate N) or `hybrid` (N's noise with R's JPEG
reading), with `--diag-model FILE --diag-sha256 HEX --diag-calibration FILE` for N.

Judges (6.4): fidelity is PSNR-Y; the deep-feature family is LPIPS-Alex and DISTS taken as one vote
(the pip packages `lpips` and `DISTS_pytorch`, installed where the search runs). `--judges smoke`
swaps the deep vote for SSIM-Y so a tiny run needs no downloads; its table says so and is never
`measured`. A-FINE and TOPIQ take no part (6.4).

A run with `--stand-in` uses small random networks in place of the catalog's models. Its table
carries the catalog's plan names so it passes through the exporter, says `"stand_in": true` and is
refused when it also says `"measured": true`.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import io
import json
import math
import os
import sys
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageOps

SCRIPTS = Path(__file__).resolve().parent
ROOT = SCRIPTS.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(SCRIPTS))

import autopilot_blind_score as blind_score  # noqa: E402
import diagnosis_eval as evaluation  # noqa: E402
import export_autopilot as exporter  # noqa: E402

from localsr.core import diagnosis  # noqa: E402
from localsr.core.model_catalog import MODEL_CATALOG, CatalogModel, ModelStore  # noqa: E402
from localsr.core.steps import DEFAULT_FIX_ORDER  # noqa: E402

CROP = 256
SCENE_FACTOR = 4
LEVELS = exporter.LEVELS
QUALITIES = exporter.QUALITIES
SIZES = exporter.SIZES
STRENGTHS = exporter.STRENGTHS
FIXES = exporter.FIXES
LOG_NAME = "runs.jsonl"
WHOLE_LOG_NAME = "whole-runs.jsonl"
PICTURES_NAME = "pictures.jsonl"
TABLE_NAME = "search-table.json"
BASELINE = "baseline"
DEFAULT_TWO_FIX_FRACTION = 0.25
DEFAULT_MIN_BACKEND_SPEARMAN = 0.95
DEFAULT_WHOLE_MIN_SPEARMAN = 0.80

# The score (6.4), frozen once decided on tuning data. Each judge: its direction and the size of a
# difference that counts as one full vote; a vote is clipped to -1..1 and the score is the mean of
# the fidelity vote and the perceptual vote.
JUDGES: dict[str, dict[str, Any]] = {
    "psnr_y": {"higher_better": True, "scale": 2.0, "vote": "fidelity"},
    "lpips_alex": {"higher_better": False, "scale": 0.05, "vote": "perceptual"},
    "dists": {"higher_better": False, "scale": 0.05, "vote": "perceptual"},
    "ssim_y": {"higher_better": True, "scale": 0.05, "vote": "perceptual"},
}
JUDGE_SETS = {"deep": ("psnr_y", "lpips_alex", "dists"), "smoke": ("psnr_y", "ssim_y")}
DEFAULT_TIE_MARGIN = 0.02
DEFAULT_TAU = 0.6
# 6.2: Quick's price of time is set on 4x jobs of photos of this size.
LAMBDA_MEGAPIXELS = 12.0


# Recipes -----------------------------------------------------------------------------------


def recipes() -> list[tuple[str, dict[str, Any]]]:
    """The degradations of the search: noise as a camera makes it and as plain Gauss, JPEG damage
    at several qualities, and both together. Each is drawn again for every seed."""
    out: list[tuple[str, dict[str, Any]]] = [("clean", {})]
    for strength in (4, 10, 22):
        out.append(
            (
                f"camera-{strength}",
                {
                    "noise": {"kind": "camera", "strength": strength},
                    "steps": [{"op": "jpeg", "quality": 92}],
                },
            )
        )
    for quality in (80, 50, 25):
        out.append((f"q{quality}", {"steps": [{"op": "jpeg", "quality": quality}]}))
    for sigma, quality in ((6, 60), (14, 40)):
        out.append(
            (
                f"gauss-{sigma}-q{quality}",
                {
                    "noise": {"kind": "gauss", "sigma": sigma},
                    "steps": [{"op": "jpeg", "quality": quality}],
                },
            )
        )
    return out


def stable_seed(*parts: object) -> int:
    digest = hashlib.sha256("|".join(str(part) for part in parts).encode()).digest()
    return int.from_bytes(digest[:4], "little")


@dataclass(frozen=True)
class Picture:
    """One degraded picture: the file the check and the plans read, and what it came from."""

    picture_id: str
    source: str
    recipe_name: str
    recipe: dict[str, Any]
    seed: int
    path: Path
    area: tuple[int, int, int, int]  # x, y, width, height of the scene in source pixels / 4
    clean: Path  # the cut of the source (4x the scene) as a PNG, from which references are made


def pad_to(value: int, multiple: int) -> int:
    return value - value % multiple


def cut_area(width: int, height: int, scene_max: int, seed: int) -> tuple[int, int, int, int]:
    """The scene's area in scene pixels (source / 4): at most scene_max on a side, never below a
    crop, at a seeded place."""
    w = min(scene_max, width // SCENE_FACTOR)
    h = min(scene_max, height // SCENE_FACTOR)
    rng = np.random.default_rng(seed)
    x = int(rng.integers(0, width // SCENE_FACTOR - w + 1))
    y = int(rng.integers(0, height // SCENE_FACTOR - h + 1))
    return x, y, w, h


def reduce(rgb: np.ndarray, factor: float) -> np.ndarray:
    """The picture reduced `factor` times with antialiasing (1 returns it as it is)."""
    if factor == 1:
        return rgb
    image = Image.fromarray(rgb)
    size = (round(image.width / factor), round(image.height / factor))
    return np.asarray(image.resize(size, Image.Resampling.LANCZOS, reducing_gap=3.0))


def render_picture(
    source_path: Path,
    source_id: str,
    recipe_name: str,
    recipe: dict[str, Any],
    seed: int,
    directory: Path,
    scene_max: int,
) -> Picture:
    """Render one degraded picture to `directory`: a JPEG when the recipe ends in a JPEG save
    (so the check reads real tables), else a PNG. Same inputs, same files."""
    picture_id = f"{source_id}.{recipe_name}.s{seed}"
    with Image.open(source_path) as opened:
        source = np.asarray(ImageOps.exif_transpose(opened).convert("RGB"))
    area = cut_area(
        source.shape[1], source.shape[0], scene_max, stable_seed(source_id, "area", seed)
    )
    x, y, w, h = area
    cut = source[
        y * SCENE_FACTOR : (y + h) * SCENE_FACTOR, x * SCENE_FACTOR : (x + w) * SCENE_FACTOR
    ]
    scene = reduce(cut, SCENE_FACTOR)
    rendered = evaluation.render(scene, recipe, stable_seed(picture_id))
    directory.mkdir(parents=True, exist_ok=True)
    if rendered["jpeg_bytes"] is not None:
        path = directory / f"{picture_id}.jpg"
        path.write_bytes(rendered["jpeg_bytes"])
    else:
        path = directory / f"{picture_id}.png"
        Image.fromarray(rendered["pixels"]).save(path)
    clean = directory / f"{picture_id}.clean.png"
    Image.fromarray(cut).save(clean)
    return Picture(picture_id, source_id, recipe_name, recipe, seed, path, area, clean)


def crop_places(width: int, height: int, count: int, crop: int, seed: int) -> list[tuple[int, int]]:
    """Seeded places of `count` squares in a picture, on a 16 px grid, one per cell of a grid so
    two never overlap much."""
    if width < crop or height < crop:
        return []
    rng = np.random.default_rng(seed)
    columns = max(1, width // crop)
    rows = max(1, height // crop)
    cells = [(c, r) for r in range(rows) for c in range(columns)]
    order = rng.permutation(len(cells))[:count]
    places = []
    for index in order:
        c, r = cells[int(index)]
        x0, y0 = c * crop, r * crop
        slack_x, slack_y = width - crop - x0, height - crop - y0
        dx = pad_to(int(rng.integers(0, min(crop, slack_x) + 1)), 16) if slack_x > 0 else 0
        dy = pad_to(int(rng.integers(0, min(crop, slack_y) + 1)), 16) if slack_y > 0 else 0
        places.append((x0 + dx, y0 + dy))
    return places


# Judges ------------------------------------------------------------------------------------


def luma(rgb: np.ndarray) -> np.ndarray:
    """Y of Rec. 601 on 0..255 values."""
    return rgb.astype(np.float64) @ np.array([0.299, 0.587, 0.114])


def psnr_y(reference: np.ndarray, picture: np.ndarray) -> float:
    error = float(np.mean((luma(reference) - luma(picture)) ** 2))
    return 100.0 if error <= 1e-10 else min(100.0, 10.0 * math.log10(255.0**2 / error))


def ssim_y(reference: np.ndarray, picture: np.ndarray) -> float:
    import cv2

    a, b = luma(reference), luma(picture)
    c1, c2 = (0.01 * 255) ** 2, (0.03 * 255) ** 2

    def blur(field: np.ndarray) -> np.ndarray:
        return cv2.GaussianBlur(field, (0, 0), 1.5, borderType=cv2.BORDER_REFLECT)

    ma, mb = blur(a), blur(b)
    va, vb = blur(a * a) - ma * ma, blur(b * b) - mb * mb
    cov = blur(a * b) - ma * mb
    ssim = ((2 * ma * mb + c1) * (2 * cov + c2)) / ((ma * ma + mb * mb + c1) * (va + vb + c2))
    return float(ssim.mean())


class DeepJudges:
    """LPIPS-Alex and DISTS on the chosen torch device, loaded on first use. They need the pip
    packages `lpips` and `DISTS_pytorch`; a missing one is an error that says so."""

    def __init__(self, device: str) -> None:
        self.device = device
        self._lpips: Any = None
        self._dists: Any = None

    def _load(self) -> None:
        if self._lpips is not None:
            return
        try:
            import lpips
            from DISTS_pytorch import DISTS
        except ImportError as error:
            raise SystemExit(
                f"The deep-feature judges need the pip packages lpips and DISTS_pytorch ({error}). "
                "Install them where the search runs, or use --judges smoke for a tiny run."
            ) from error
        self._lpips = lpips.LPIPS(net="alex", verbose=False).to(self.device).eval()
        self._dists = DISTS().to(self.device).eval()

    def _tensor(self, rgb: np.ndarray) -> Any:
        import torch

        return (
            torch.from_numpy(rgb.astype(np.float32) / 255.0).permute(2, 0, 1)[None].to(self.device)
        )

    def __call__(self, reference: np.ndarray, picture: np.ndarray) -> dict[str, float]:
        import torch

        self._load()
        ref, pic = self._tensor(reference), self._tensor(picture)
        with torch.no_grad():
            return {
                "lpips_alex": float(self._lpips(ref * 2 - 1, pic * 2 - 1).mean()),
                "dists": float(self._dists(ref, pic).mean()),
            }


def make_judge(kind: str, device: str) -> Callable[[np.ndarray, np.ndarray], dict[str, float]]:
    if kind not in JUDGE_SETS:
        raise SystemExit(f"--judges is one of {', '.join(JUDGE_SETS)}")
    deep = DeepJudges(device) if kind == "deep" else None

    def judge(reference: np.ndarray, picture: np.ndarray) -> dict[str, float]:
        values = {"psnr_y": psnr_y(reference, picture)}
        if deep is not None:
            values.update(deep(reference, picture))
        else:
            values["ssim_y"] = ssim_y(reference, picture)
        return {name: round(values[name], 6) for name in JUDGE_SETS[kind]}

    return judge


def score_of(plan: dict[str, float], baseline: dict[str, float]) -> float:
    """The score of a plan against the preset (6.4): the mean of the fidelity vote and the
    perceptual vote, each judge's difference in its direction over its scale, clipped to -1..1.
    Several judges of one vote are averaged first."""
    votes: dict[str, list[float]] = {}
    for name, value in plan.items():
        spec = JUDGES[name]
        difference = value - baseline[name]
        if not spec["higher_better"]:
            difference = -difference
        votes.setdefault(spec["vote"], []).append(max(-1.0, min(1.0, difference / spec["scale"])))
    if set(votes) != {"fidelity", "perceptual"}:
        raise ValueError("The score needs a fidelity judge and a perceptual judge.")
    return sum(sum(v) / len(v) for v in votes.values()) / 2


def score_definition(judges: str, tie_margin: float) -> str:
    parts = {"fidelity": [], "perceptual": []}
    for name in JUDGE_SETS[judges]:
        spec = JUDGES[name]
        parts[spec["vote"]].append(f"{name}/{spec['scale']:g}")
    text = (
        "mean of two votes, each judge's difference to the preset over its scale, clipped to "
        f"+-1: fidelity [{', '.join(parts['fidelity'])}], perceptual [{', '.join(parts['perceptual'])}]"
        f"; tie margin {tie_margin:g}"
    )
    return text + ("; smoke judges" if judges == "smoke" else "")


# The diagnosis -----------------------------------------------------------------------------


class Diagnoser:
    """The photo check the cells are binned by: R (rules), N (network) or the hybrid (N's noise
    reading with R's JPEG reading). `levels(path)` is what the host's planner is given."""

    def __init__(
        self,
        kind: str,
        model_path: str | None = None,
        model_sha256: str | None = None,
        calibration_path: str | None = None,
        threads: int = 2,
        max_crops: int = diagnosis.MAX_CROPS,
    ) -> None:
        if kind not in ("rules", "network", "hybrid"):
            raise SystemExit("--diagnoser is rules, network or hybrid")
        if kind != "rules" and not (model_path and model_sha256):
            raise SystemExit("A network needs --diag-model and --diag-sha256.")
        self.kind = kind
        self.model_path = model_path
        self.model_sha256 = (model_sha256 or "").lower()
        self.threads = threads
        self.max_crops = max_crops
        self.calibration_path = calibration_path
        self.calibration = (
            diagnosis.calibration_from(json.loads(Path(calibration_path).read_text("utf-8")))
            if calibration_path
            else diagnosis.load_calibration()
        )

    def describe(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "model_sha256": self.model_sha256 or None,
            "calibration": self.calibration.version,
            "preprocessing": diagnosis.PREPROCESSING,
        }

    def fingerprint(self) -> str:
        sha = self.model_sha256[:8] if self.model_sha256 else "none"
        return f"{self.kind}-{sha}-{self.calibration.version}"

    def check(self, path: Path) -> dict[str, Any]:
        """The `defects` of the diagnosis message for a picture."""
        common = {"max_crops": self.max_crops, "threads": self.threads}
        if self.kind == "rules":
            measured = diagnosis.measure_photo(path, **common)
            return diagnosis.assess(measured, self.calibration)["defects"]
        measured = diagnosis.measure_photo(
            path, model_path=self.model_path, model_sha256=self.model_sha256, **common
        )
        network = diagnosis.assess(measured, self.calibration)["defects"]
        if self.kind == "network":
            return network
        rules = diagnosis.assess(diagnosis.measure_photo(path, **common), self.calibration)[
            "defects"
        ]
        return {"noise": network["noise"], "jpeg": rules["jpeg"]}


# Running plans -----------------------------------------------------------------------------


def stand_in_checkpoint(directory: Path, model: CatalogModel) -> Path:
    """A small random network with the model's scale, deterministic per model id. It changes the
    picture visibly (an untrained one answers near zero) and stands in for the real file only to
    prove the pipeline."""
    import spandrel.architectures.ESRGAN as esrgan
    import torch

    # Never a catalog file name: the adapter would check such a file against the catalog.
    path = directory / f"stand-in-{model.model_id}.pth"
    if path.exists():
        return path
    torch.manual_seed(stable_seed("stand-in", model.model_id))
    scale = max(1, model.native_scale)
    network = esrgan.ESRGAN(in_nc=3, out_nc=3, num_filters=8, num_blocks=1, scale=scale)
    weights = network.state_dict()
    last = max(int(key.split(".")[1]) for key in weights if key.endswith("weight"))
    with torch.no_grad():
        weights[f"model.{last}.weight"].mul_(1.5)
        weights[f"model.{last}.bias"].add_(0.0)
    directory.mkdir(parents=True, exist_ok=True)
    torch.save(weights, path)
    return path


class PlanRunner:
    """Runs a plan on a square of a file through the preview patch's code, which calls the job's
    step functions, and returns the picture of the last step."""

    def __init__(self, *, device: str, precision: str, verify_models: bool) -> None:
        from localsr.core.inference import InferenceEngine
        from localsr.core.model_adapter import ModelAdapter
        from localsr.worker.patch_preview import PatchCache

        self.adapter = ModelAdapter(allow_unverified_checkpoints=not verify_models)
        self.engine = InferenceEngine(self.adapter)
        self.cache = PatchCache()
        self.cancel = threading.Event()
        self.device = device
        self.precision = precision
        self.messages: list[dict[str, Any]] = []
        self.last_skipped: list[str] = []
        self.counter = 0

    def _emit(self, message: Any) -> None:
        self.messages.append(json.loads(message.to_json()))

    def run(
        self,
        image_path: Path,
        x: int,
        y: int,
        size: int,
        stages: list[dict[str, Any]],
        output_scale: int,
    ) -> np.ndarray:
        from localsr.worker.patch_preview import PatchRunner

        self.counter += 1
        self.messages.clear()
        self.last_skipped = []
        data = {
            "patch_id": f"search{self.counter}",
            "slot": "a",
            "image_path": str(image_path),
            "frame_index": -1,
            "region": {"x": x, "y": y, "width": size, "height": size},
            "padding": 32,
            "stages": stages,
            "output_scale": output_scale,
            "device": self.device,
            "precision": self.precision,
            "tile_size": 256,
            "halo": 16,
            "neural_engine": False,
            "safe_memory": True,
        }
        PatchRunner(
            engine=self.engine,
            model_adapter=self.adapter,
            cancel_event=self.cancel,
            emit=self._emit,
            cache=self.cache,
        ).run(data["patch_id"], data)
        done = [
            m["data"]
            for m in self.messages
            if m["type"] == "patch_stage" and m["data"]["state"] == "done"
        ]
        skipped = [
            m["data"]
            for m in self.messages
            if m["type"] == "patch_stage" and m["data"]["state"] == "skipped"
        ]
        if len(done) + len(skipped) != len(stages):
            raise RuntimeError(f"The plan did not run to its last step: {skipped or self.messages}")
        self.last_skipped = [str(m.get("note") or "") for m in skipped]
        if not done:
            if output_scale != 1:
                raise RuntimeError(
                    f"Every step was skipped at scale {output_scale}: {skipped or self.messages}"
                )
            with Image.open(image_path) as image:
                return np.asarray(image.convert("RGB"))[y : y + size, x : x + size]
        with Image.open(io.BytesIO(base64.b64decode(done[-1]["png_base64"]))) as image:
            return np.asarray(image.convert("RGB"))


@dataclass(frozen=True)
class Plan:
    plan_id: str
    fix: str
    model: CatalogModel
    strength: float


@dataclass(frozen=True)
class TwoFixPlan:
    plan_id: str
    steps: tuple[Plan, ...]


class WholeJobRunner:
    """Runs a complete plan on a whole degraded picture through ImageJobRunner (the real job
    pipeline with tiling, halos and whole-picture steps) and returns the saved RGB picture."""

    def __init__(self, *, device: str, precision: str, verify_models: bool, scratch: Path) -> None:
        from localsr.core.inference import InferenceEngine
        from localsr.core.model_adapter import ModelAdapter

        self.adapter = ModelAdapter(allow_unverified_checkpoints=not verify_models)
        self.engine = InferenceEngine(self.adapter)
        self.cancel = threading.Event()
        self.device = device
        self.precision = precision
        self.scratch = scratch
        self.scratch.mkdir(parents=True, exist_ok=True)
        self.counter = 0

    def run(
        self,
        image_path: Path,
        stages: list[dict[str, Any]],
        baseline_path: str,
        output_scale: int,
    ) -> np.ndarray:
        from localsr.core.live_preview import LatestPreviewEncoder
        from localsr.worker.image_job import ImageJobRunner

        self.counter += 1
        job_id = f"whole{self.counter}"
        output_path = self.scratch / f"{job_id}.png"
        messages: list[Any] = []
        data = {
            "job_id": job_id,
            "image_path": str(image_path),
            "model_path": baseline_path if output_scale > 1 else "",
            "output_path": str(output_path),
            "scratch_directory": str(self.scratch / f"work-{job_id}"),
            "output_format": "png",
            "device": self.device,
            "precision": self.precision,
            "tile_size": 256,
            "halo": 16,
            "jpeg_quality": 95,
            "preserve_metadata": False,
            "safe_memory": True,
            "output_scale": output_scale,
            "resample_only": not stages and output_scale == 1,
            "preview_enabled": False,
            "neural_engine": False,
            "stages": stages,
        }
        ImageJobRunner(
            engine=self.engine,
            model_adapter=self.adapter,
            cancel_event=self.cancel,
            emit=messages.append,
            emit_preview=lambda _packet: None,
            preview_factory=LatestPreviewEncoder,
        ).run(job_id, data)
        if not any(type(m).__name__ == "JobCompleted" for m in messages):
            raise RuntimeError(f"Whole-photo job did not finish: {messages}")
        try:
            with Image.open(output_path) as image:
                return np.asarray(image.convert("RGB"))
        finally:
            output_path.unlink(missing_ok=True)


def two_fix_menu(single_plans: list[Plan]) -> list[TwoFixPlan]:
    """Pairs of first-release fixes ordered by DEFAULT_FIX_ORDER (jpeg before noise)."""
    order = [fix for fix in DEFAULT_FIX_ORDER if fix in FIXES]
    by_fix: dict[str, list[Plan]] = {}
    for plan in single_plans:
        by_fix.setdefault(plan.fix, []).append(plan)
    if len(order) < 2 or not all(by_fix.get(fix) for fix in order):
        return []
    first_fix, second_fix = order[0], order[1]
    out = []
    for first in by_fix[first_fix]:
        for second in by_fix[second_fix]:
            out.append(TwoFixPlan(f"{first.plan_id}+{second.plan_id}", (first, second)))
    return out


def should_run_two_fix(crop_index: int, fraction: float) -> bool:
    """Deterministic selection of `fraction` of crops (every 4th crop at 0.25)."""
    if fraction <= 0.0:
        return False
    if fraction >= 1.0:
        return True
    return math.floor((crop_index + 1) * fraction + 1e-12) > math.floor(
        crop_index * fraction + 1e-12
    )


def menu(catalog: tuple[CatalogModel, ...] = MODEL_CATALOG) -> tuple[list[Plan], list[dict]]:
    """Every complete plan of the first release's menu (6.1), and the models left out."""
    plans, left_out = [], []
    for fix in FIXES:
        for model in exporter.menu_models(catalog, fix):
            if model.relative_time <= 0:
                left_out.append({"model_id": model.model_id, "reason": "no relative_time yet"})
                continue
            for strength in STRENGTHS:
                plans.append(
                    Plan(exporter.plan_id(fix, model.model_id, strength), fix, model, strength)
                )
    return plans, left_out


def fix_stage(plan: Plan, path: str) -> dict[str, Any]:
    stage: dict[str, Any] = {
        "kind": "restore",
        "role": "fix",
        "fix": plan.fix,
        "model_id": plan.model.model_id,
        "model_path": path,
    }
    if plan.strength != 1.0:
        stage["params"] = {"strength": plan.strength}
    return stage


def upscale_stage(model: CatalogModel, path: str) -> dict[str, Any]:
    return {"kind": "upscale", "role": "primary", "model_id": model.model_id, "model_path": path}


# The run -----------------------------------------------------------------------------------


def read_log(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            try:
                rows.append(json.loads(line))
            except ValueError:
                continue  # the last line of a run that was cut off
    return rows


def repair_log(path: Path) -> None:
    """Cut a log back to its last whole line: a reset in the middle of a write leaves a part of
    one, and the next line must not join it."""
    if not path.is_file():
        return
    data = path.read_bytes()
    if data and not data.endswith(b"\n"):
        path.write_bytes(data[: data.rfind(b"\n") + 1])


def append(path: Path, row: dict[str, Any]) -> None:
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, sort_keys=True) + "\n")
        handle.flush()
        os.fsync(handle.fileno())


def run_key(row: dict[str, Any]) -> tuple:
    return (
        row["picture"],
        row["crop"]["x"],
        row["crop"]["y"],
        row["quality"],
        row["size"],
        row["plan"],
    )


def list_sources(directory: Path, limit: int | None) -> Iterator[Path]:
    names = sorted(
        p for p in directory.iterdir() if p.suffix.lower() in (".jpg", ".jpeg", ".png", ".tif")
    )
    yield from names[:limit]


def _select_plans(only_fix: str | None, max_models: int | None) -> tuple[list[Plan], list[dict]]:
    plans, left_out = menu()
    only = set(only_fix.split(",")) if only_fix else set(FIXES)
    plans = [p for p in plans if p.fix in only]
    if max_models:
        keep: dict[str, list[str]] = {}
        for p in plans:
            keep.setdefault(p.fix, [])
            if p.model.model_id not in keep[p.fix] and len(keep[p.fix]) < max_models:
                keep[p.fix].append(p.model.model_id)
        plans = [p for p in plans if p.model.model_id in keep[p.fix]]
    return plans, left_out


def _path_resolver(
    models_dir: Path | None, stand_in: bool, out: Path
) -> Callable[[CatalogModel], str]:
    store = ModelStore(models_dir) if models_dir else None
    if not stand_in and store is None:
        raise SystemExit("Name --models-dir (verified catalog files) or --stand-in.")
    stand_dir = out / "stand-in-models"

    def path_of(model: CatalogModel) -> str:
        if stand_in:
            return str(stand_in_checkpoint(stand_dir, model))
        assert store is not None
        if not store.is_installed(model):
            raise SystemExit(f"{model.model_id} is not installed in {store.root}.")
        return str(store.path_for(model))

    return path_of


def command_run(args: argparse.Namespace) -> int:
    out: Path = args.out
    out.mkdir(parents=True, exist_ok=True)
    sizes = [int(s) for s in args.sizes.split(",")]
    qualities = args.qualities.split(",")
    if not set(sizes) <= set(SIZES) or not set(qualities) <= set(QUALITIES):
        raise SystemExit(f"Sizes are {SIZES}, qualities {QUALITIES}.")
    plans, left_out = _select_plans(args.only_fix, args.max_models)
    two_fix_plans = two_fix_menu(plans)
    path_of = _path_resolver(args.models_dir, args.stand_in, out)
    diagnoser = Diagnoser(
        args.diagnoser,
        args.diag_model,
        args.diag_sha256,
        args.diag_calibration,
        args.threads,
    )
    judge = make_judge(args.judges, args.device)
    runner = PlanRunner(
        device=args.device, precision=args.precision, verify_models=not args.stand_in
    )
    log, pictures_log = out / LOG_NAME, out / PICTURES_NAME
    repair_log(log)
    repair_log(pictures_log)
    done = {run_key(r) for r in read_log(log)}
    known_pictures = {r["picture"]: r for r in read_log(pictures_log)}
    sources = list(list_sources(args.sources, args.max_sources))
    if not sources:
        raise SystemExit(f"No pictures in {args.sources}.")
    licences = {}
    sources_file = args.sources / "sources.json"
    if sources_file.is_file():
        listed = json.loads(sources_file.read_text("utf-8"))
        # {"sources": [{"id", "licence", ...}]} as the sources folder of the diagnosis lane has it
        entries = listed.get("sources", []) if isinstance(listed, dict) else listed
        licences = {entry["id"]: entry for entry in entries}
    header = {
        "run": 1,
        "stand_in": bool(args.stand_in),
        "judges": args.judges,
        "diagnoser": diagnoser.describe(),
        "device": args.device,
        "precision": args.precision,
        "crop": args.crop,
        "seeds": args.seeds,
        "scene_max": args.scene_max,
        "two_fix_fraction": args.two_fix_fraction,
        "started": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }
    append(out / "header.jsonl", header)
    baselines = {(q, s): exporter.baseline(MODEL_CATALOG, q, s) for q in qualities for s in sizes}
    started = time.monotonic()
    runs = 0
    crop_index = 0
    for source in sources:
        for recipe_name, recipe in recipes():
            if args.recipes and recipe_name not in args.recipes.split(","):
                continue
            for seed in range(args.seeds):
                picture = render_picture(
                    source,
                    source.stem,
                    recipe_name,
                    recipe,
                    seed,
                    out / "pictures",
                    args.scene_max,
                )
                with Image.open(picture.path) as image:
                    width, height = image.size
                places = crop_places(
                    width, height, args.crops, args.crop, stable_seed(picture.picture_id, "crops")
                )
                if not places:
                    continue
                if picture.picture_id not in known_pictures:
                    row = {
                        "picture": picture.picture_id,
                        "source": source.stem,
                        "licence": (licences.get(source.stem) or {}).get("licence", ""),
                        "recipe_name": recipe_name,
                        "recipe": recipe,
                        "seed": seed,
                        "area": picture.area,
                        "defects": diagnoser.check(picture.path),
                    }
                    append(pictures_log, row)
                    known_pictures[picture.picture_id] = row
                defects = known_pictures[picture.picture_id]["defects"]
                with Image.open(picture.clean) as image:
                    clean = np.asarray(image.convert("RGB"))
                for x, y in places:
                    active_two_fix = (
                        two_fix_plans
                        if should_run_two_fix(crop_index, args.two_fix_fraction)
                        else []
                    )
                    crop_index += 1
                    for quality in qualities:
                        for size in sizes:
                            runs += run_square(
                                runner=runner,
                                judge=judge,
                                log=log,
                                done=done,
                                picture=picture,
                                defects=defects,
                                clean=clean,
                                place=(x, y),
                                crop=args.crop,
                                quality=quality,
                                size=size,
                                baseline=baselines[(quality, size)],
                                plans=plans,
                                path_of=path_of,
                                two_fix_plans=active_two_fix,
                            )
        print(f"{source.name}: {runs} runs, {time.monotonic() - started:.0f} s", flush=True)
    print(f"{runs} new runs in {log}")
    return 0


def run_square(
    *,
    runner: PlanRunner,
    judge: Callable[[np.ndarray, np.ndarray], dict[str, float]],
    log: Path,
    done: set,
    picture: Picture,
    defects: dict[str, Any],
    clean: np.ndarray,
    place: tuple[int, int],
    crop: int,
    quality: str,
    size: int,
    baseline: CatalogModel | None,
    plans: list[Plan],
    path_of: Callable[[CatalogModel], str],
    two_fix_plans: list[TwoFixPlan] | tuple[TwoFixPlan, ...] = (),
) -> int:
    """The preset and every plan on one square at one Quality and Size; returns the runs made."""
    x, y = place
    scale_factor = SCENE_FACTOR / size
    # The reference: the clean area reduced 4/Size times, cut where the output lands.
    reference = reduce(clean, scale_factor)[
        y * size : (y + crop) * size, x * size : (x + crop) * size
    ]
    degraded_row = {
        "noise": defects["noise"]["level"],
        "noise_sure": defects["noise"]["sure"],
        "jpeg": defects["jpeg"]["level"],
        "jpeg_sure": defects["jpeg"]["sure"],
    }
    base_stages = [upscale_stage(baseline, path_of(baseline))] if baseline is not None else []
    made = 0
    entries: list[tuple[str, list[dict[str, Any]], Plan | TwoFixPlan | None]] = [
        (BASELINE, base_stages, None)
    ]
    for plan in plans:
        entries.append((plan.plan_id, [fix_stage(plan, path_of(plan.model)), *base_stages], plan))
    for tf_plan in two_fix_plans:
        tf_stages = [fix_stage(step, path_of(step.model)) for step in tf_plan.steps] + base_stages
        entries.append((tf_plan.plan_id, tf_stages, tf_plan))
    for name, stages, plan in entries:
        row = {
            "picture": picture.picture_id,
            "crop": {"x": x, "y": y, "size": crop},
            "quality": quality,
            "size": size,
            "plan": name,
        }
        if run_key(row) in done:
            continue
        started = time.monotonic()
        skipped_notes: list[str] = []
        if stages:
            output = runner.run(picture.path, x, y, crop, stages, size)
            skipped_notes = list(runner.last_skipped)
        else:  # Same size with nothing added: the picture as it is
            with Image.open(picture.path) as image:
                output = np.asarray(image.convert("RGB"))[y : y + crop, x : x + crop]
        if output.shape != reference.shape:
            raise RuntimeError(f"{name}: output {output.shape} against reference {reference.shape}")
        if isinstance(plan, TwoFixPlan):
            meta: dict[str, Any] = {
                "fix": "+".join(step.fix for step in plan.steps),
                "model_id": "+".join(step.model.model_id for step in plan.steps),
                "strength": plan.steps[-1].strength,
                "steps": [
                    {
                        "fix": step.fix,
                        "model_id": step.model.model_id,
                        "strength": step.strength,
                    }
                    for step in plan.steps
                ],
            }
        elif isinstance(plan, Plan):
            meta = {
                "fix": plan.fix,
                "model_id": plan.model.model_id,
                "strength": plan.strength,
            }
        else:
            meta = {
                "fix": "",
                "model_id": baseline.model_id if baseline else "",
                "strength": 1.0,
            }
        row.update(
            {
                **meta,
                "baseline": (baseline.model_id if baseline else ""),
                "recipe": picture.recipe_name,
                "diag": degraded_row,
                "judges": judge(reference, output),
                "seconds": round(time.monotonic() - started, 3),
            }
        )
        if skipped_notes:
            row["skipped"] = True
            row["skip_notes"] = skipped_notes
        append(log, row)
        done.add(run_key(row))
        made += 1
    return made


# The table ---------------------------------------------------------------------------------


def _is_two_fix_row(row: dict[str, Any]) -> bool:
    return "steps" in row or "+" in str(row.get("plan", "")) or row.get("fix") == "jpeg+noise"


def _aggregate_grouped(
    runs: list[dict[str, Any]],
    pictures: dict[str, dict[str, Any]],
    *,
    two_fix: bool,
    exclude_plans: set[str] | None = None,
) -> tuple[dict[tuple, list[float]], dict[str, dict[str, Any]]]:
    baselines: dict[tuple, dict[str, float]] = {}
    for row in runs:
        if row["plan"] == BASELINE:
            baselines[
                (row["picture"], row["crop"]["x"], row["crop"]["y"], row["quality"], row["size"])
            ] = row["judges"]
    per_picture: dict[tuple, list[float]] = {}
    plan_info: dict[str, dict[str, Any]] = {}
    excluded = exclude_plans or set()
    for row in runs:
        if row["plan"] == BASELINE or row["plan"] in excluded:
            continue
        if _is_two_fix_row(row) != two_fix:
            continue
        key = (row["picture"], row["crop"]["x"], row["crop"]["y"], row["quality"], row["size"])
        base = baselines.get(key)
        if base is None:
            continue
        plan_info[row["plan"]] = row
        per_picture.setdefault(
            (row["picture"], row["quality"], row["size"], row["plan"]), []
        ).append(score_of(row["judges"], base))
    grouped: dict[tuple, list[float]] = {}
    for (picture, quality, size, plan), scores in per_picture.items():
        diag = pictures[picture]["defects"]
        key = (quality, size, plan, diag["noise"]["level"], diag["jpeg"]["level"])
        grouped.setdefault(key, []).append(float(np.mean(scores)))
    return grouped, plan_info


def aggregate(
    runs: list[dict[str, Any]],
    pictures: dict[str, dict[str, Any]],
    tie_margin: float,
    *,
    exclude_plans: set[str] | None = None,
) -> list[dict[str, Any]]:
    """Cells of the search table from the log: a picture's gain is the mean score over its
    squares; a cell's gain is the mean over its pictures, `spread` their standard deviation,
    `chance_helps` the share above the tie margin, `count` the pictures."""
    grouped, plan_info = _aggregate_grouped(
        runs, pictures, two_fix=False, exclude_plans=exclude_plans
    )
    cells = []
    for (quality, size, plan, noise, jpeg), gains in sorted(grouped.items()):
        info = plan_info[plan]
        cells.append(
            {
                "quality": quality,
                "content": exporter.CONTENT,
                "size": size,
                "fix": info["fix"],
                "model_id": info["model_id"],
                "strength": info["strength"],
                "noise": noise,
                "jpeg": jpeg,
                "gain": round(float(np.mean(gains)), 4),
                "spread": round(float(np.std(gains)), 4),
                "chance_helps": round(sum(g > tie_margin for g in gains) / len(gains), 4),
                "count": len(gains),
            }
        )
    return cells


def aggregate_two_fix(
    runs: list[dict[str, Any]],
    pictures: dict[str, dict[str, Any]],
    tie_margin: float,
    *,
    catalog_by_id: dict[str, CatalogModel] | None = None,
    exclude_plans: set[str] | None = None,
) -> list[dict[str, Any]]:
    """Two-fix cells reported beside the single-fix table for stage B; never exported to v1."""
    by_id = catalog_by_id or {m.model_id: m for m in MODEL_CATALOG}
    grouped, plan_info = _aggregate_grouped(
        runs, pictures, two_fix=True, exclude_plans=exclude_plans
    )
    cells = []
    for (quality, size, plan, noise, jpeg), gains in sorted(grouped.items()):
        info = plan_info[plan]
        steps = info.get("steps") or []
        cost = round(
            sum(by_id[s["model_id"]].relative_time for s in steps if s["model_id"] in by_id), 4
        )
        cells.append(
            {
                "quality": quality,
                "content": exporter.CONTENT,
                "size": size,
                "plan": plan,
                "steps": steps,
                "noise": noise,
                "jpeg": jpeg,
                "gain": round(float(np.mean(gains)), 4),
                "spread": round(float(np.std(gains)), 4),
                "chance_helps": round(sum(g > tie_margin for g in gains) / len(gains), 4),
                "count": len(gains),
                "cost": cost,
            }
        )
    return cells


def choose_lambda_quick(
    cells: list[dict[str, Any]],
    plans: dict[str, dict[str, Any]],
    upscale_cost: float,
    tau: float,
    megapixels: float = LAMBDA_MEGAPIXELS,
) -> float:
    """6.2: the smallest price of time at which Quick's suggestions on 4x jobs add, on average,
    at most half the upscale's cost. A cell is one kind of picture; each counts as many times as it
    has pictures. Returns 0 when even a free fix stays within the limit."""
    limit = 0.5 * upscale_cost
    by_bin: dict[tuple, list[dict[str, Any]]] = {}
    for cell in cells:
        if cell["quality"] == "quick" and cell["size"] == 4 and cell["count"] >= exporter.MIN_COUNT:
            by_bin.setdefault((cell["noise"], cell["jpeg"], cell["fix"]), []).append(cell)

    def mean_added(lam: float) -> float | None:
        total, weight = 0.0, 0
        for bin_cells in by_bin.values():
            best, best_net = None, 0.0
            for cell in bin_cells:
                cost = plans[cell["plan"]]["cost"] * megapixels
                net = cell["gain"] - lam * cost
                if cell["chance_helps"] >= tau and net > best_net:
                    best, best_net = (cell, cost), net
            if best is not None:
                total += best[1] * best[0]["count"]
                weight += best[0]["count"]
        return None if weight == 0 else total / weight

    steps = [0.0] + [round(1.05**i * 1e-4, 8) for i in range(0, 400)]
    for lam in steps:
        added = mean_added(lam)
        if added is None or added <= limit:
            return lam
    return steps[-1]


def command_table(args: argparse.Namespace) -> int:
    out: Path = args.out
    runs = read_log(out / LOG_NAME)
    if not runs:
        raise SystemExit(f"{out / LOG_NAME} holds no runs.")
    pictures = {r["picture"]: r for r in read_log(out / PICTURES_NAME)}
    headers = read_log(out / "header.jsonl")
    header = headers[-1]
    excluded: set[str] = set()
    if args.exclude_plans:
        excluded.update(p.strip() for p in args.exclude_plans.split(",") if p.strip())
    if args.whole_report:
        report_data = json.loads(args.whole_report.read_text(encoding="utf-8"))
        excluded.update(report_data.get("excluded_plans", []))
    cells = aggregate(runs, pictures, args.tie_margin, exclude_plans=excluded)
    two_fix_cells = aggregate_two_fix(runs, pictures, args.tie_margin, exclude_plans=excluded)
    catalog_plans, left_out = menu()
    plan_costs = {p.plan_id: {"cost": p.model.relative_time} for p in catalog_plans}
    upscaler = exporter.baseline(MODEL_CATALOG, "quick", 4)
    assert upscaler is not None
    upscale_cost = upscaler.relative_time * LAMBDA_MEGAPIXELS * 16
    plan_cells = [
        {**c, "plan": exporter.plan_id(c["fix"], c["model_id"], c["strength"])} for c in cells
    ]
    lam = (
        args.lambda_quick
        if args.lambda_quick is not None
        else choose_lambda_quick(plan_cells, plan_costs, upscale_cost, args.tau)
    )
    by_id = {m.model_id: m for m in MODEL_CATALOG}
    searched = {c["model_id"] for c in cells}
    for fix in FIXES:
        for model in exporter.menu_models(MODEL_CATALOG, fix):
            if model.model_id not in searched and model.relative_time > 0:
                left_out.append({"model_id": model.model_id, "reason": "not in this search"})
    baselines = []
    for quality in QUALITIES:
        for size in SIZES:
            model = exporter.baseline(MODEL_CATALOG, quality, size)
            baselines.append(
                {
                    "quality": quality,
                    "content": exporter.CONTENT,
                    "size": size,
                    "model_id": model.model_id if model else "",
                    "sha256": model.sha256 if model else "",
                }
            )
    for cell in cells:
        cell["sha256"] = by_id[cell["model_id"]].sha256
    stand_in = bool(header["stand_in"])
    diag = header["diagnoser"]
    measured = args.measured and not stand_in and header["judges"] == "deep"
    if args.measured and not measured:
        raise SystemExit(
            "A run with stand-in models or smoke judges cannot be written as measured."
        )
    fingerprint = f"{diag['kind']}-{(diag['model_sha256'] or 'none')[:8]}-{diag['calibration']}"
    table = {
        "format": exporter.SEARCH_FORMAT,
        "measured": measured,
        "stand_in": stand_in,
        "data_version": args.data_version or f"search-{time.strftime('%Y-%m-%d')}-{fingerprint}",
        "localsr_tag": args.localsr_tag,
        "localsr_train_commit": args.train_commit,
        "source": args.source
        or (
            f"search of {len({r['picture'] for r in runs})} degraded pictures, "
            f"{len(runs)} plan runs, diagnosis {fingerprint}"
            + ("; stand-in models, a pipeline proof" if stand_in else "")
        ),
        "score": {
            "definition": score_definition(header["judges"], args.tie_margin),
            "tie_margin": args.tie_margin,
        },
        "tau": args.tau,
        "lambda": {"quick": lam, "best": 0.0},
        "baselines": baselines,
        "cells": cells,
        "two_fix_cells": two_fix_cells,
        "left_out": sorted(left_out, key=lambda e: e["model_id"]),
    }
    destination = args.output or out / TABLE_NAME
    destination.write_text(json.dumps(table, indent=1) + "\n", encoding="utf-8")
    print(
        f"Wrote {len(cells)} cells ({len(two_fix_cells)} two-fix) to {destination}; lambda.quick {lam}"
    )
    return 0


# Whole-photo subset check (6.4) -----------------------------------------------------------


def whole_run_key(row: dict[str, Any]) -> tuple:
    return (row["picture"], row["quality"], int(row["size"]), row["plan"])


def _picture_files(out: Path, picture_id: str) -> tuple[Path, Path]:
    clean = out / "pictures" / f"{picture_id}.clean.png"
    for ext in (".jpg", ".png"):
        candidate = out / "pictures" / f"{picture_id}{ext}"
        if candidate.is_file():
            return candidate, clean
    raise SystemExit(f"Picture files for {picture_id} not found under {out / 'pictures'}.")


def _sample_pictures(rows: list[dict[str, Any]], limit: int | None) -> list[dict[str, Any]]:
    ordered = sorted(
        rows,
        key=lambda r: (
            r.get("recipe_name", ""),
            stable_seed(r["picture"], "whole-subset"),
            r["picture"],
        ),
    )
    if limit is None or limit >= len(ordered):
        return ordered
    # Spread across recipes evenly.
    step = len(ordered) / limit
    return [ordered[int(i * step)] for i in range(limit)]


def _sample_plans(plans: list[Plan], plan_filter: str | None, limit: int | None) -> list[Plan]:
    if plan_filter:
        wanted = {p.strip() for p in plan_filter.split(",") if p.strip()}
        return [p for p in plans if p.plan_id in wanted]
    if limit is None or limit >= len(plans):
        return plans
    by_fix: dict[str, list[Plan]] = {}
    for plan in plans:
        by_fix.setdefault(plan.fix, []).append(plan)
    picked: list[Plan] = []
    fix_lists = [by_fix[f] for f in sorted(by_fix)]
    idx = 0
    while len(picked) < limit and any(idx < len(lst) for lst in fix_lists):
        for lst in fix_lists:
            if idx < len(lst) and len(picked) < limit:
                picked.append(lst[idx])
        idx += 1
    return picked


def check_whole_photo_agreement(
    crop_runs: list[dict[str, Any]],
    whole_runs: list[dict[str, Any]],
    *,
    tie_margin: float = DEFAULT_TIE_MARGIN,
    min_spearman: float = DEFAULT_WHOLE_MIN_SPEARMAN,
) -> dict[str, Any]:
    """Compare crop-based vs whole-photo plan rankings on the shared subset (6.4)."""
    crop_bases: dict[tuple, dict[str, float]] = {}
    for row in crop_runs:
        if row["plan"] == BASELINE:
            crop_bases[
                (
                    row["picture"],
                    row["crop"]["x"],
                    row["crop"]["y"],
                    row["quality"],
                    int(row["size"]),
                )
            ] = row["judges"]
    whole_bases: dict[tuple, dict[str, float]] = {}
    for row in whole_runs:
        if row["plan"] == BASELINE:
            whole_bases[(row["picture"], row["quality"], int(row["size"]))] = row["judges"]

    whole_scores: dict[tuple[str, str, int, str], float] = {}
    for row in whole_runs:
        if row["plan"] == BASELINE:
            continue
        base = whole_bases.get((row["picture"], row["quality"], int(row["size"])))
        if base is not None:
            whole_scores[(row["picture"], row["quality"], int(row["size"]), row["plan"])] = (
                score_of(row["judges"], base)
            )

    crop_per_pic: dict[tuple[str, str, int, str], list[float]] = {}
    for row in crop_runs:
        if row["plan"] == BASELINE:
            continue
        base = crop_bases.get(
            (row["picture"], row["crop"]["x"], row["crop"]["y"], row["quality"], int(row["size"]))
        )
        if base is None:
            continue
        key = (row["picture"], row["quality"], int(row["size"]), row["plan"])
        if key in whole_scores:
            crop_per_pic.setdefault(key, []).append(score_of(row["judges"], base))

    shared_keys = sorted(set(whole_scores) & set(crop_per_pic))
    by_qs_plan: dict[tuple[str, int, str], list[tuple[float, float]]] = {}
    for key in shared_keys:
        _, quality, size, plan = key
        by_qs_plan.setdefault((quality, size, plan), []).append(
            (float(np.mean(crop_per_pic[key])), whole_scores[key])
        )

    by_qs: dict[tuple[str, int], dict[str, tuple[float, float]]] = {}
    for (quality, size, plan), pairs in by_qs_plan.items():
        crop_gain = float(np.mean([c for c, _ in pairs]))
        whole_gain = float(np.mean([w for _, w in pairs]))
        by_qs.setdefault((quality, size), {})[plan] = (crop_gain, whole_gain)

    flips: list[dict[str, Any]] = []
    excluded: set[str] = set()
    by_group: list[dict[str, Any]] = []
    pooled_crop: list[float] = []
    pooled_whole: list[float] = []

    for (quality, size), plan_map in sorted(by_qs.items()):
        plan_names = sorted(plan_map)
        c_vals = [plan_map[p][0] for p in plan_names]
        w_vals = [plan_map[p][1] for p in plan_names]
        pooled_crop.extend(c_vals)
        pooled_whole.extend(w_vals)
        rho = evaluation.spearman(c_vals, w_vals) if len(plan_names) >= 3 else None
        group_flips = []
        for i, pa in enumerate(plan_names):
            ca, wa = plan_map[pa]
            for pb in plan_names[i + 1 :]:
                cb, wb = plan_map[pb]
                if (ca - cb > tie_margin and wb - wa > tie_margin) or (
                    cb - ca > tie_margin and wa - wb > tie_margin
                ):
                    flip = {
                        "quality": quality,
                        "size": size,
                        "a": pa,
                        "b": pb,
                        "crop_diff": round(ca - cb, 4),
                        "whole_diff": round(wa - wb, 4),
                    }
                    flips.append(flip)
                    group_flips.append(flip)
        # Identify plans causing ranking flips beyond tie_margin: iteratively drop the plan
        # participating in the most flips (tie-breaking by largest |whole - crop| shift; if
        # completely tied on degree and shift, drop all tied plans).
        remaining_flips = list(group_flips)
        while remaining_flips:
            counts: dict[str, int] = {}
            for f in remaining_flips:
                counts[f["a"]] = counts.get(f["a"], 0) + 1
                counts[f["b"]] = counts.get(f["b"], 0) + 1
            max_deg = max(counts.values())
            candidates = [p for p, deg in counts.items() if deg == max_deg]
            shifts = {p: abs(plan_map[p][1] - plan_map[p][0]) for p in candidates}
            max_shift = max(shifts.values())
            worst = [p for p in candidates if abs(shifts[p] - max_shift) <= 1e-9]
            excluded.update(worst)
            worst_set = set(worst)
            remaining_flips = [
                f for f in remaining_flips if f["a"] not in worst_set and f["b"] not in worst_set
            ]
        by_group.append(
            {
                "quality": quality,
                "size": size,
                "plans": len(plan_names),
                "spearman": None if (rho is None or math.isnan(rho)) else round(rho, 4),
                "flips": group_flips,
                "entries": [
                    {
                        "plan": p,
                        "crop_gain": round(plan_map[p][0], 4),
                        "whole_gain": round(plan_map[p][1], 4),
                    }
                    for p in plan_names
                ],
            }
        )

    overall_rho = evaluation.spearman(pooled_crop, pooled_whole) if len(pooled_crop) >= 3 else None
    overall_ok = overall_rho is None or math.isnan(overall_rho) or overall_rho >= min_spearman
    groups_ok = all(g["spearman"] is None or g["spearman"] >= min_spearman for g in by_group)
    passed = bool(shared_keys) and not flips and overall_ok and groups_ok
    return {
        "pass": passed,
        "compared_pictures": len({k[0] for k in shared_keys}),
        "compared_entries": len(shared_keys),
        "tie_margin": tie_margin,
        "min_spearman": min_spearman,
        "spearman": None
        if (overall_rho is None or math.isnan(overall_rho))
        else round(overall_rho, 4),
        "flips": flips,
        "excluded_plans": sorted(excluded),
        "by_group": by_group,
    }


def command_whole(args: argparse.Namespace) -> int:
    out: Path = args.out
    crop_runs = read_log(out / LOG_NAME)
    if not crop_runs:
        raise SystemExit(f"{out / LOG_NAME} holds no crop runs.")
    pictures_rows = read_log(out / PICTURES_NAME)
    if not pictures_rows:
        raise SystemExit(f"{out / PICTURES_NAME} holds no pictures.")
    whole_log = out / WHOLE_LOG_NAME
    repair_log(whole_log)
    whole_runs = read_log(whole_log)

    if not args.check_only:
        sizes = [int(s) for s in args.sizes.split(",")]
        qualities = args.qualities.split(",")
        if not set(sizes) <= set(SIZES) or not set(qualities) <= set(QUALITIES):
            raise SystemExit(f"Sizes are {SIZES}, qualities {QUALITIES}.")
        plans, _ = _select_plans(args.only_fix, args.max_models)
        plans = _sample_plans(plans, args.plans, args.max_plans)
        if not plans:
            raise SystemExit("No plans selected for whole-photo subset check.")
        selected_pics = _sample_pictures(pictures_rows, args.max_pictures)
        path_of = _path_resolver(args.models_dir, args.stand_in, out)
        judge = make_judge(args.judges, args.device)
        runner = WholeJobRunner(
            device=args.device,
            precision=args.precision,
            verify_models=not args.stand_in,
            scratch=out / "whole-scratch",
        )
        done = {whole_run_key(r) for r in whole_runs}
        baselines = {
            (q, s): exporter.baseline(MODEL_CATALOG, q, s) for q in qualities for s in sizes
        }
        for pic_row in selected_pics:
            picture_id = pic_row["picture"]
            pic_path, clean_path = _picture_files(out, picture_id)
            with Image.open(clean_path) as image:
                clean = np.asarray(image.convert("RGB"))
            for quality in qualities:
                for size in sizes:
                    baseline = baselines[(quality, size)]
                    scale_factor = SCENE_FACTOR / size
                    reference = reduce(clean, scale_factor)
                    base_path = path_of(baseline) if baseline is not None else ""
                    base_stages = (
                        [upscale_stage(baseline, base_path)] if baseline is not None else []
                    )
                    entries: list[tuple[str, list[dict[str, Any]], Plan | None]] = [
                        (BASELINE, base_stages, None)
                    ]
                    for plan in plans:
                        entries.append(
                            (
                                plan.plan_id,
                                [fix_stage(plan, path_of(plan.model)), *base_stages],
                                plan,
                            )
                        )
                    for name, stages, plan in entries:
                        row = {
                            "picture": picture_id,
                            "quality": quality,
                            "size": size,
                            "plan": name,
                        }
                        if whole_run_key(row) in done:
                            continue
                        started = time.monotonic()
                        output = runner.run(pic_path, stages, base_path, size)
                        if output.shape != reference.shape:
                            raise RuntimeError(
                                f"{name}: whole output {output.shape} against reference {reference.shape}"
                            )
                        row.update(
                            {
                                "fix": plan.fix if plan else "",
                                "model_id": plan.model.model_id
                                if plan
                                else (baseline.model_id if baseline else ""),
                                "strength": plan.strength if plan else 1.0,
                                "baseline": (baseline.model_id if baseline else ""),
                                "recipe": pic_row.get("recipe_name", ""),
                                "judges": judge(reference, output),
                                "seconds": round(time.monotonic() - started, 3),
                            }
                        )
                        append(whole_log, row)
                        done.add(whole_run_key(row))
        whole_runs = read_log(whole_log)

    result = check_whole_photo_agreement(
        crop_runs,
        whole_runs,
        tie_margin=args.tolerance,
        min_spearman=args.min_spearman,
    )
    text = json.dumps(result, indent=1) + "\n"
    print(text, end="")
    if args.report:
        args.report.write_text(text, encoding="utf-8")
    return 0 if result["pass"] else 1


# ROCm / CUDA ranking-agreement gate (6.4) -------------------------------------------------


def _table_cell_map(table: dict[str, Any], *, include_two_fix: bool) -> dict[tuple, dict[str, Any]]:
    mapped: dict[tuple, dict[str, Any]] = {}
    for cell in table.get("cells", []):
        plan = exporter.plan_id(cell["fix"], cell["model_id"], cell["strength"])
        key = (
            "single",
            cell["quality"],
            int(cell["size"]),
            plan,
            cell["noise"],
            cell["jpeg"],
        )
        mapped[key] = cell
    if include_two_fix:
        for cell in table.get("two_fix_cells", []):
            key = (
                "two_fix",
                cell["quality"],
                int(cell["size"]),
                cell["plan"],
                cell["noise"],
                cell["jpeg"],
            )
            mapped[key] = cell
    return mapped


def check_backend_agreement(
    table_a: dict[str, Any],
    table_b: dict[str, Any],
    *,
    min_spearman: float = DEFAULT_MIN_BACKEND_SPEARMAN,
    tie_margin: float | None = None,
    include_two_fix: bool = False,
) -> dict[str, Any]:
    """Gate mixing ROCm/CUDA search logs by rank correlation and pairwise agreement (6.4)."""
    margin = (
        tie_margin
        if tie_margin is not None
        else float(
            max(
                table_a.get("score", {}).get("tie_margin", DEFAULT_TIE_MARGIN),
                table_b.get("score", {}).get("tie_margin", DEFAULT_TIE_MARGIN),
            )
        )
    )
    cells_a = _table_cell_map(table_a, include_two_fix=include_two_fix)
    cells_b = _table_cell_map(table_b, include_two_fix=include_two_fix)
    matched_keys = sorted(set(cells_a) & set(cells_b))

    gains_a = [float(cells_a[k]["gain"]) for k in matched_keys]
    gains_b = [float(cells_b[k]["gain"]) for k in matched_keys]
    rho = evaluation.spearman(gains_a, gains_b) if len(matched_keys) >= 3 else float("nan")
    max_diff = (
        max(abs(a - b) for a, b in zip(gains_a, gains_b, strict=True)) if matched_keys else None
    )

    by_bin: dict[tuple, list[tuple[str, float, float]]] = {}
    by_qs: dict[tuple[str, int], list[tuple[float, float]]] = {}
    for key, ga, gb in zip(matched_keys, gains_a, gains_b, strict=True):
        kind, quality, size, plan, noise, jpeg = key
        by_bin.setdefault((kind, quality, size, noise, jpeg), []).append((plan, ga, gb))
        by_qs.setdefault((quality, size), []).append((ga, gb))

    flips: list[dict[str, Any]] = []
    for (kind, quality, size, noise, jpeg), entries in sorted(by_bin.items()):
        for i, (pa, ga1, gb1) in enumerate(entries):
            for pb, ga2, gb2 in entries[i + 1 :]:
                if (ga1 - ga2 > margin and gb2 - gb1 > margin) or (
                    ga2 - ga1 > margin and gb1 - gb2 > margin
                ):
                    flips.append(
                        {
                            "kind": kind,
                            "quality": quality,
                            "size": size,
                            "noise": noise,
                            "jpeg": jpeg,
                            "a": pa,
                            "b": pb,
                            "diff_a": round(ga1 - ga2, 4),
                            "diff_b": round(gb1 - gb2, 4),
                        }
                    )

    by_group = []
    for (quality, size), pairs in sorted(by_qs.items()):
        qs_rho = (
            evaluation.spearman([a for a, _ in pairs], [b for _, b in pairs])
            if len(pairs) >= 3
            else float("nan")
        )
        by_group.append(
            {
                "quality": quality,
                "size": size,
                "matched_cells": len(pairs),
                "spearman": None if math.isnan(qs_rho) else round(qs_rho, 4),
            }
        )

    passed = len(matched_keys) >= 3 and not math.isnan(rho) and rho >= min_spearman and not flips
    return {
        "pass": bool(passed),
        "matched_cells": len(matched_keys),
        "only_in_a": len(cells_a) - len(matched_keys),
        "only_in_b": len(cells_b) - len(matched_keys),
        "min_spearman": min_spearman,
        "tie_margin": margin,
        "spearman": None if math.isnan(rho) else round(rho, 4),
        "max_abs_gain_diff": None if max_diff is None else round(max_diff, 4),
        "flips": flips,
        "by_group": by_group,
    }


def command_backend_gate(args: argparse.Namespace) -> int:
    table_a = json.loads(args.table_a.read_text(encoding="utf-8"))
    table_b = json.loads(args.table_b.read_text(encoding="utf-8"))
    result = check_backend_agreement(
        table_a,
        table_b,
        min_spearman=args.min_spearman,
        tie_margin=args.tie_margin,
        include_two_fix=args.include_two_fix,
    )
    text = json.dumps(result, indent=1) + "\n"
    print(text, end="")
    if args.report:
        args.report.write_text(text, encoding="utf-8")
    return 0 if result["pass"] else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="run the plans and log every run")
    run.add_argument("--sources", type=Path, required=True)
    run.add_argument("--out", type=Path, required=True)
    run.add_argument("--models-dir", type=Path, help="the folder of the catalog's model files")
    run.add_argument(
        "--stand-in", action="store_true", help="tiny random networks, a pipeline proof"
    )
    run.add_argument("--qualities", default="quick,best")
    run.add_argument("--sizes", default="1,2,4")
    run.add_argument("--only-fix", help="jpeg, noise (default both)")
    run.add_argument("--max-models", type=int, help="the first N models of each fix (a small run)")
    run.add_argument("--max-sources", type=int)
    run.add_argument("--recipes", help="only these recipe names, comma separated")
    run.add_argument("--seeds", type=int, default=1, help="draws of each recipe per source")
    run.add_argument("--crops", type=int, default=1, help="squares per degraded picture")
    run.add_argument("--crop", type=int, default=CROP)
    run.add_argument("--scene-max", type=int, default=1024)
    run.add_argument(
        "--two-fix-fraction",
        type=float,
        default=DEFAULT_TWO_FIX_FRACTION,
        help="share of crops on which two-fix plans also run (6.1: default 0.25)",
    )
    run.add_argument("--device", default="cpu")
    run.add_argument("--precision", default="fp32")
    run.add_argument("--threads", type=int, default=2)
    run.add_argument("--judges", default="deep", choices=sorted(JUDGE_SETS))
    run.add_argument("--diagnoser", default="rules", choices=("rules", "network", "hybrid"))
    run.add_argument("--diag-model")
    run.add_argument("--diag-sha256")
    run.add_argument("--diag-calibration")
    run.set_defaults(handler=command_run)

    table = sub.add_parser("table", help="score the log and write the search table")
    table.add_argument("--out", type=Path, required=True)
    table.add_argument("--output", type=Path)
    table.add_argument("--tie-margin", type=float, default=DEFAULT_TIE_MARGIN)
    table.add_argument("--tau", type=float, default=DEFAULT_TAU)
    table.add_argument("--lambda-quick", type=float, help="instead of the rule of 6.2")
    table.add_argument("--measured", action="store_true", help="write the table as measured")
    table.add_argument("--data-version")
    table.add_argument("--localsr-tag", default="")
    table.add_argument("--train-commit", default="")
    table.add_argument("--source")
    table.add_argument("--exclude-plans", help="comma-separated plan ids to omit from cells")
    table.add_argument("--whole-report", type=Path, help="omit excluded_plans from whole check")
    table.set_defaults(handler=command_table)

    whole = sub.add_parser("whole", help="rerun a sample of plans on whole photos and gate (6.4)")
    whole.add_argument("--out", type=Path, required=True)
    whole.add_argument("--models-dir", type=Path)
    whole.add_argument("--stand-in", action="store_true")
    whole.add_argument("--qualities", default="quick,best")
    whole.add_argument("--sizes", default="1,2,4")
    whole.add_argument("--only-fix")
    whole.add_argument("--max-models", type=int)
    whole.add_argument("--plans", help="comma-separated plan ids to rerun")
    whole.add_argument("--max-plans", type=int, help="sample at most N plans")
    whole.add_argument("--max-pictures", type=int, help="sample at most N pictures")
    whole.add_argument("--device", default="cpu")
    whole.add_argument("--precision", default="fp32")
    whole.add_argument("--judges", default="deep", choices=sorted(JUDGE_SETS))
    whole.add_argument("--tolerance", type=float, default=DEFAULT_TIE_MARGIN)
    whole.add_argument("--min-spearman", type=float, default=DEFAULT_WHOLE_MIN_SPEARMAN)
    whole.add_argument(
        "--check-only", action="store_true", help="only score existing whole-runs.jsonl"
    )
    whole.add_argument("--report", type=Path)
    whole.set_defaults(handler=command_whole)

    blind = sub.add_parser("blind-check", help="check the score against owner 2AFC picks (6.4)")
    blind_score.add_arguments(blind)
    blind.set_defaults(handler=blind_score.run_from_args)

    gate = sub.add_parser(
        "backend-gate", help="compare two runs' search tables (ROCm vs CUDA, 6.4)"
    )
    gate.add_argument("table_a", type=Path)
    gate.add_argument("table_b", type=Path)
    gate.add_argument("--min-spearman", type=float, default=DEFAULT_MIN_BACKEND_SPEARMAN)
    gate.add_argument("--tie-margin", type=float)
    gate.add_argument("--include-two-fix", action="store_true")
    gate.add_argument("--report", type=Path)
    gate.set_defaults(handler=command_backend_gate)

    args = parser.parse_args(argv)
    return args.handler(args)


if __name__ == "__main__":
    raise SystemExit(main())
