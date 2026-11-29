"""Reflections (`dereflect`): WindowSeat's tiles, blend, memory, runtime gate, catalog and job.

The runtime is faked at the edit guard's process (as the edit tests do), so nothing loads a
model; tests/test_dereflect_metal.py runs the real patched runtime when its files are present.
"""

from __future__ import annotations

import importlib.util
import io
import itertools
import json
import re
import subprocess
import threading
from pathlib import Path

import cv2
import numpy as np
import pytest
from PIL import Image, ImageCms

from localsr.core import dereflect, image_edit
from localsr.core import edit_memory as edit_memory_module
from localsr.core.edit_memory import GIB, EditMemory
from localsr.core.edit_memory import read_edit_memory as real_read_edit_memory
from localsr.core.steps import STEPS_BY_ID
from localsr.worker import image_job

ROOT = Path(__file__).resolve().parents[1]
GRID_FIXTURE = ROOT / "tests" / "fixtures" / "dereflect_grid.json"


def _script(name: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _q2() -> dict:
    return dereflect.bundle_entry("windowseat_q2")


# --- the tiles --------------------------------------------------------------------------------


def test_grid_matches_the_fixture():
    """The host's mirror reads the same file; the file is the engine's function."""
    fixture = json.loads(GRID_FIXTURE.read_text(encoding="utf-8"))
    assert fixture == _script("export_dereflect_grid").build_fixture()
    assert fixture["short_edge"] is dereflect.SHORT_EDGE_TILES
    for case in fixture["cases"]:
        side, width, height = case["side"], case["work_width"], case["work_height"]
        xs = sorted({tile[0] for tile in case["tiles"]})
        ys = sorted({tile[1] for tile in case["tiles"]})
        assert side >= dereflect.PROCESSING_RESOLUTION
        assert min(width, height) >= dereflect.PROCESSING_RESOLUTION
        # Every tile inside the picture, the picture covered, neighbours overlap 64 px or more.
        assert all(x1 <= width and y1 <= height for _, _, x1, y1 in case["tiles"])
        assert xs[0] == 0 and xs[-1] + side == width and ys[0] == 0 and ys[-1] + side == height
        for starts in (xs, ys):
            assert all(b - a <= side - dereflect.MIN_OVERLAP for a, b in itertools.pairwise(starts))
        # Four per axis at most, unless the photo is too long for square tiles of its short edge.
        if max(width, height) <= 4 * min(width, height) - 3 * dereflect.MIN_OVERLAP:
            assert len(xs) <= dereflect.MAX_TILES_PER_AXIS
            assert len(ys) <= dereflect.MAX_TILES_PER_AXIS


def test_the_authors_short_edge_tiles():
    """windowseat_inference.py's TilingDataset with use_short_edge_tile (their default)."""
    grid = dereflect.tile_grid(4032, 3024)
    assert (grid.side, grid.tiles) == (3024, ((0, 0, 3024, 3024), (1008, 0, 4032, 3024)))
    small = dereflect.tile_grid(682, 1024)
    assert (small.width, small.height, small.side) == (768, 1153, 768)
    assert small.tiles == ((0, 0, 768, 768), (0, 385, 768, 1153))
    # --more-tiles: 768 px tiles where four per axis are enough.
    assert len(dereflect.tile_grid(4032, 3024, short_edge=False).tiles) == 12
    with pytest.raises(ValueError):
        dereflect.tile_grid(0, 10)


def test_blend_weights_and_a_region_equal_the_whole_picture_there():
    window = dereflect.tile_window(5)
    np.testing.assert_allclose(window[2], [1e-3, 0.5, 1.0, 0.5, 1e-3])
    assert window.min() == pytest.approx(1e-3) and window.max() == 1.0
    grid = dereflect.tile_grid(1500, 900)
    rng = np.random.default_rng(3)
    results = {
        index: rng.random((grid.side, grid.side, 3), dtype=np.float32)
        for index in range(len(grid.tiles))
    }
    whole = dereflect.blend(grid, results)
    region = (700, 100, 900, 300)
    touching = dereflect.tiles_touching(grid, region)
    assert touching == [0, 1]
    part = dereflect.blend(grid, {index: results[index] for index in touching}, region)
    np.testing.assert_allclose(part, whole[100:300, 700:900], atol=1e-6)
    with pytest.raises(ValueError, match="Tile 1"):
        dereflect.blend(grid, {0: results[0]}, region)
    # Equal tiles blend to themselves.
    flat = {index: np.full((grid.side, grid.side, 3), 0.25, np.float32) for index in results}
    np.testing.assert_allclose(dereflect.blend(grid, flat), 0.25, atol=1e-6)


def test_each_tile_is_shown_to_the_model_at_768_px_and_comes_back_at_the_photo_size():
    picture = np.full((900, 1500, 3), 100 / 255, np.float32)
    grid = dereflect.tile_grid(1500, 900)
    work = dereflect.working_picture(picture, grid)
    tiles = [dereflect.tile_input(work, tile) for tile in grid.tiles]
    assert len(tiles) == 2
    assert all(tile.shape == (768, 768, 3) and tile.dtype == np.uint8 for tile in tiles)
    outputs = {index: tile + 8 for index, tile in enumerate(tiles)}
    result = dereflect.compose(grid, outputs, 1500, 900)
    assert result.shape == picture.shape and result.dtype == np.float32
    np.testing.assert_allclose(result, 108 / 255, atol=1 / 255)
    assert dereflect.FEATURE == STEPS_BY_ID["dereflect"].required_feature


# --- memory -----------------------------------------------------------------------------------


def test_a_mac_runs_only_a_measured_size(monkeypatch):
    mac = EditMemory(16 * GIB, 12 * GIB, unified=True, obtainable_ram=12 * GIB)
    with pytest.raises(MemoryError, match="WindowSeat · Q4 has not been measured on a Mac"):
        dereflect.plan_dereflect(dereflect.bundle_entry("windowseat_q4"), mac)
    monkeypatch.setattr(dereflect, "UNIFIED_PEAKS", {"windowseat_q2": int(8.2 * GIB)})
    plan = dereflect.plan_dereflect(_q2(), mac)
    assert (
        plan.max_dimension == 768
        and plan.offload
        and (plan.text_encoder, plan.vae)
        == (
            "cpu",
            "cpu",
        )
    )
    busy = EditMemory(16 * GIB, 8 * GIB, unified=True, obtainable_ram=8 * GIB)
    with pytest.raises(MemoryError, match=r"needs about 8\.6 GB of free memory, and 6\.0 GB"):
        dereflect.plan_dereflect(_q2(), busy)
    assert dereflect.unified_memory_gb("windowseat_q2") == 16


def test_a_graphics_card_needs_the_size_and_4_gb_free():
    q4 = dereflect.bundle_entry("windowseat_q4")
    card = EditMemory(64 * GIB, 40 * GIB, gpu_total=12 * GIB, gpu_free=11 * GIB)
    with pytest.raises(MemoryError, match="needs a graphics card with 16 GB"):
        dereflect.plan_dereflect(q4, card)
    sixteen = EditMemory(64 * GIB, 40 * GIB, gpu_total=16 * GIB, gpu_free=15 * GIB)
    plan = dereflect.plan_dereflect(q4, sixteen)
    # Weights, the tile's buffers and the VAE fit: the VAE runs on the card.
    # The budget keeps 8 % of the card for the driver and the desktop, as an edit's does.
    assert plan.vae == "gpu" and plan.gpu_budget == 15 * GIB - int(16 * GIB * 0.08)
    # Less free memory than the weights: they stream, the VAE runs on the CPU.
    crowded = EditMemory(64 * GIB, 40 * GIB, gpu_total=16 * GIB, gpu_free=9 * GIB)
    assert dereflect.plan_dereflect(q4, crowded).vae == "cpu"
    full = EditMemory(64 * GIB, 40 * GIB, gpu_total=16 * GIB, gpu_free=4 * GIB)
    with pytest.raises(MemoryError, match=r"Reflections needs about 13\.0 GB of free graphics"):
        dereflect.plan_dereflect(q4, full)


def test_the_tile_command_runs_one_step_on_the_conditioning_file(tmp_path):
    plan = dereflect.plan_dereflect(
        _q2(), EditMemory(64 * GIB, 40 * GIB, gpu_total=8 * GIB, gpu_free=7 * GIB)
    )
    files = {role: tmp_path / role for role in ("diffusion", "vae", "conditioning")}
    command = dereflect.build_tile_command(
        tmp_path / "sd-cli", files, tmp_path / "in.png", tmp_path / "out.png", plan, "Vulkan0"
    )
    text = " ".join(command)
    for expected in (
        f"--diffusion-model {files['diffusion']}",
        f"--vae {files['vae']}",
        f"--cond-file {files['conditioning']}",
        "--one-step",
        "--sigmas 0.498046875,0",
        "--strength 1",
        "--cfg-scale 1",
        "-W 768 -H 768",
        "--backend diffusion=Vulkan0,te=cpu,vae=cpu",
        "--offload-to-cpu",
        "--disable-image-metadata",
    ):
        assert expected in text
    assert "--llm" not in command and "-p" not in command


# --- the runtime ------------------------------------------------------------------------------


def _runtime(tmp_path: Path, patched: bool) -> Path:
    runtime = tmp_path / "edit" / dereflect.runtime_name()
    runtime.parent.mkdir(parents=True, exist_ok=True)
    runtime.write_bytes(b"runtime")
    metadata = {"revision": "3f8527a", "backend": "MPS"}
    if patched:
        metadata["patch_sha256"] = "8bf0bb7a"
    (runtime.parent / "runtime.json").write_text(json.dumps(metadata), encoding="utf-8")
    return runtime


@pytest.mark.parametrize(
    ("patched", "flags", "platform", "measured", "listed"),
    [
        (True, True, "linux", False, True),
        (True, False, "linux", False, False),
        (False, True, "linux", False, False),
        (True, True, "darwin", False, False),
        (True, True, "darwin", True, True),
    ],
)
def test_feature_follows_the_runtime(
    monkeypatch, tmp_path, patched, flags, platform, measured, listed
):
    runtime = _runtime(tmp_path, patched)
    monkeypatch.setenv("LOCALSR_EDIT_RUNTIME", str(runtime))
    monkeypatch.setattr(dereflect.sys, "platform", platform)
    monkeypatch.setattr(image_edit, "_CHECKED_RUNTIMES", set())
    monkeypatch.setattr(image_edit, "_ONE_STEP_RUNTIMES", set())
    monkeypatch.setattr(dereflect, "UNIFIED_PEAKS", {"windowseat_q2": 8 * GIB} if measured else {})
    helped = []
    listed_flags = list(image_edit.REQUIRED_FLAGS) + (
        ["--cond-file", "--one-step"] if flags else []
    )

    def probe(path, option):
        helped.append(path)
        return subprocess.CompletedProcess([str(path), option], 0, " ".join(listed_flags), "")

    monkeypatch.setattr(image_edit, "probe_runtime", probe)
    assert dereflect.feature_available() is listed
    # A runtime without LocalSR's patch (the prebuilt Windows archives) is not even started.
    assert bool(helped) == (patched and (platform == "linux" or measured))
    from localsr.worker.server import _engine_features

    assert ("image_dereflect" in _engine_features([])) is listed


def test_a_runtime_without_the_options_is_refused(monkeypatch, tmp_path):
    monkeypatch.setenv("LOCALSR_EDIT_RUNTIME", str(_runtime(tmp_path, True)))
    monkeypatch.setattr(image_edit, "_CHECKED_RUNTIMES", set())
    monkeypatch.setattr(image_edit, "_ONE_STEP_RUNTIMES", set())
    monkeypatch.setattr(
        image_edit,
        "probe_runtime",
        lambda path, option: subprocess.CompletedProcess(
            [path], 0, " ".join(image_edit.REQUIRED_FLAGS), ""
        ),
    )
    with pytest.raises(ValueError, match="This engine cannot remove reflections. Update LocalSR."):
        dereflect.require_runtime()
    monkeypatch.setenv("LOCALSR_EDIT_RUNTIME", str(tmp_path / "missing" / "sd-cli"))
    with pytest.raises(ValueError, match="no editing runtime"):
        dereflect.require_runtime()


# --- the catalog ------------------------------------------------------------------------------


def test_catalog_entries_are_no_edit_models():
    sizes = image_edit.step_models("dereflect")
    assert [model["model_id"] for model in sizes] == [
        "windowseat_q4",
        "windowseat_q3",
        "windowseat_q2",
    ]
    assert not {model["model_id"] for model in sizes} & {
        model["model_id"] for model in image_edit.edit_catalog()
    }
    assert image_edit.speed_addon("windowseat-reflection", "lightning") is None
    with pytest.raises(ValueError, match="Unknown editing model"):
        image_edit.validate_request({"model_id": "windowseat_q4", "prompt": "Remove it."})
    qwen_vae = next(
        entry
        for entry in image_edit.edit_catalog()[0]["files"]
        if entry["filename"] == "qwen_image_vae.safetensors"
    )
    expected = {
        "windowseat_q4": ("windowseat-2509-Q4_K_M-mix.gguf", 13_217_361_824, "3f46d256", 16),
        "windowseat_q3": ("windowseat-2509-Q3_K-mix-imat.gguf", 9_947_672_032, "f5e6f026", 12),
        "windowseat_q2": ("windowseat-2509-Q2_K-mix-imat.gguf", 7_682_452_576, "6d039a75", 8),
    }
    for model in sizes:
        name, size, digest, vram = expected[model["model_id"]]
        files = {entry["role"]: entry for entry in model["files"]}
        assert list(files) == ["diffusion", "vae", "conditioning"]
        assert (files["diffusion"]["filename"], files["diffusion"]["size_bytes"]) == (name, size)
        assert files["diffusion"]["sha256"].startswith(digest)
        assert files["vae"] == {**qwen_vae, "role": "vae"}
        assert (files["conditioning"]["size_bytes"], files["conditioning"]["sha256"][:8]) == (
            4_845_592,
            "0f6d8ac1",
        )
        assert model["family"] == "windowseat-reflection" and model["kind"] == "step_model"
        assert model["min_vram_gb"] == vram
        # A Mac size only where a Mac was measured: Q2 on 16 GB, Q3 on 24 GB, Q4 nowhere yet.
        assert model.get("min_unified_memory_gb") == {
            "windowseat_q2": 16,
            "windowseat_q3": 24,
        }.get(model["model_id"])
        assert (model["license_name"], model["commercial_use_allowed"]) == ("Apache-2.0", True)
        assert model["attribution_required"] and model["automated_download_allowed"]
        for entry in (files["diffusion"], files["conditioning"]):
            assert re.fullmatch(
                r"https://huggingface\.co/HerRei/localsr-models/resolve/[^/]+/windowseat/"
                + re.escape(entry["filename"]),
                entry["download_url"],
            )


def test_the_catalog_has_the_generators_windowseat_entries():
    """The single revision constant decides every hosted URL (scripts/refresh_edit_catalog.py)."""
    refresh = _script("refresh_edit_catalog")
    raw = json.loads((ROOT / "src/localsr/core/edit_catalog.json").read_text(encoding="utf-8"))
    vae = next(f for f in raw[0]["files"] if f["role"] == "vae")
    assert [entry for entry in raw if entry.get("kind") == "step_model"] == (
        refresh.windowseat_entries(vae)
    )


def test_the_hosted_windowseat_files_are_pinned_to_their_upload():
    """Fails until LOCALSR_MODELS_REVISION names the commit of the upload: no release without it."""
    refresh = _script("refresh_edit_catalog")
    assert re.fullmatch(r"[0-9a-f]{40}", refresh.LOCALSR_MODELS_REVISION), (
        "Set LOCALSR_MODELS_REVISION in scripts/refresh_edit_catalog.py to the commit of "
        "HerRei/localsr-models that holds windowseat/, then run the script."
    )


def test_dereflect_is_a_photo_cleanup_step_between_repair_and_low_light():
    step = STEPS_BY_ID["dereflect"]
    assert (step.phase, step.media, step.needs_model, step.native_bundle) == (
        "cleanup",
        ("image",),
        True,
        True,
    )
    assert (step.model_task, step.required_feature, step.parameters) == (
        "dereflect",
        "image_dereflect",
        (),
    )
    assert not step.in_recipe_stages and not step.dev_only and not step.output_alpha
    orders = [STEPS_BY_ID[name].order for name in ("repair", "dereflect", "lowlight")]
    assert orders == sorted(orders) and len(set(orders)) == 3
    assert STEPS_BY_ID["remove_background"].order > STEPS_BY_ID["lowlight"].order
    # Its model runs in the editing runtime, never in the engine.
    from localsr.core.pipeline import PipelineStage

    stage = PipelineStage(
        kind="dereflect",
        step_id="dereflect",
        model_id="windowseat_q2",
        model_path="/models/windowseat-reflection",
    )
    assert not image_job._engine_model(stage)


# --- the job ----------------------------------------------------------------------------------


class _Tiles:
    """The edit guard's process, faked: it runs the native command by writing its output tile."""

    def __init__(self, change=lambda tile: tile, hang_from: int | None = None) -> None:
        self.change = change
        self.hang_from = hang_from
        self.commands: list[list[str]] = []

    def __call__(self, command, **_kwargs):
        spec = json.loads(Path(command[-1]).read_text())
        native = spec["command"]
        self.commands.append(native)
        owner = self

        class Process:
            def __init__(self) -> None:
                self.stdin = io.BytesIO()
                self.stdout = io.BytesIO(b"[INFO ] one-step sampling at sigma 0.498047\n")
                self.hangs = owner.hang_from is not None and len(owner.commands) > owner.hang_from
                self.returncode = None if self.hangs else 0
                if not self.hangs:
                    with Image.open(native[native.index("-i") + 1]) as tile:
                        pixels = np.asarray(tile.convert("RGB"))
                    Image.fromarray(owner.change(pixels)).save(native[native.index("-o") + 1])

            def poll(self):
                return self.returncode

            def wait(self, timeout=None):
                self.returncode = 130
                return self.returncode

        return Process()


def install_stub_runtime(monkeypatch, tmp_path: Path) -> list[Path]:
    """A Mac with a measured Q2, the bundle's files taken as checked, the runtime as patched.
    Returns the folders the bundle was checked in."""
    runtime = _runtime(tmp_path, True)
    monkeypatch.setattr(dereflect, "UNIFIED_PEAKS", {"windowseat_q2": int(8.2 * GIB)})
    monkeypatch.setattr(dereflect, "require_runtime", lambda: runtime)
    checked = []

    def verify(model, directory, cancel, progress=None):
        checked.append(directory)
        return {entry["role"]: directory / entry["filename"] for entry in model["files"]}

    monkeypatch.setattr(image_edit, "verify_bundle", verify)
    monkeypatch.setattr(
        edit_memory_module,
        "read_edit_memory",
        lambda device: EditMemory(32 * GIB, 24 * GIB, unified=True, obtainable_ram=24 * GIB),
    )
    return checked


@pytest.fixture
def stub_runtime(monkeypatch, tmp_path):
    return install_stub_runtime(monkeypatch, tmp_path)


def _job(tmp_path: Path, source: Path, stages: list[dict], *, depth: int = 8) -> dict:
    return {
        "job_id": "glass",
        "image_path": str(source),
        "model_path": "",
        "output_path": str(tmp_path / "glass.png"),
        "scratch_directory": str(tmp_path / "scratch"),
        "output_format": "png",
        "device": "mps",
        "precision": "fp32",
        "tile_size": 64,
        "halo": 8,
        "jpeg_quality": 98,
        "preserve_metadata": True,
        "safe_memory": True,
        "output_scale": 1,
        "preview_enabled": False,
        "stages": stages,
        **({"output_bit_depth": 16} if depth == 16 else {}),
    }


DEREFLECT_STAGE = {
    "kind": "dereflect",
    "step": "dereflect",
    "model_id": "windowseat_q2",
    "model_path": "/models/windowseat-reflection",
}


def test_size_depth_profile_and_alpha_are_kept(monkeypatch, tmp_path, stub_runtime):
    from localsr.worker.server import WorkerServer

    tiles = _Tiles(lambda tile: np.clip(tile.astype(np.int16) + 8, 0, 255).astype(np.uint8))
    monkeypatch.setattr(image_edit.subprocess, "Popen", tiles)
    height, width = 600, 900
    rgb = np.full((height, width, 3), 30000, np.uint16)
    rgb[..., 1] = 20000
    alpha = np.linspace(10000, 60000, width, dtype=np.uint16)[None, :].repeat(height, axis=0)
    source = tmp_path / "input.png"
    cv2.imwrite(str(source), np.dstack([rgb[..., ::-1], alpha]))
    (tmp_path / "scratch").mkdir()
    data = _job(tmp_path, source, [DEREFLECT_STAGE], depth=16)
    server = WorkerServer()
    server._run_job("glass", data)

    decoded = cv2.imread(data["output_path"], cv2.IMREAD_UNCHANGED)
    assert decoded.dtype == np.uint16 and decoded.shape == (height, width, 4)
    np.testing.assert_array_equal(decoded[..., 3], alpha)
    out = decoded[..., 2::-1].astype(np.int32)
    # Eight levels brighter, at the photo's size and depth (the tile is 8-bit for the model).
    assert np.abs(out[..., 0] - (30000 + 8 * 257)).max() <= 300
    assert np.abs(out[..., 1] - (20000 + 8 * 257)).max() <= 300
    # The 600 px short edge is enlarged to 768: tiles of 768 px over 1152 x 768, two.
    assert len(tiles.commands) == len(dereflect.tile_grid(width, height).tiles) == 2
    assert stub_runtime == [Path("/models/windowseat-reflection")]
    assert not list((tmp_path / "scratch").iterdir())


def test_a_colour_profile_survives(monkeypatch, tmp_path, stub_runtime):
    from localsr.worker.server import WorkerServer

    monkeypatch.setattr(image_edit.subprocess, "Popen", _Tiles())
    profile = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
    source = tmp_path / "input.png"
    Image.new("RGB", (800, 800), (90, 120, 150)).save(source, icc_profile=profile)
    (tmp_path / "scratch").mkdir()
    data = _job(tmp_path, source, [DEREFLECT_STAGE])
    WorkerServer()._run_job("glass", data)
    with Image.open(data["output_path"]) as image:
        assert image.size == (800, 800) and image.info.get("icc_profile")
        assert np.abs(np.asarray(image.convert("RGB")).astype(int) - (90, 120, 150)).max() <= 1


def test_progress_follows_the_tiles_and_a_cancel_keeps_nothing(monkeypatch, tmp_path, stub_runtime):
    picture = np.full((900, 1500, 3), 0.4, np.float32)
    monkeypatch.setattr(image_edit.subprocess, "Popen", _Tiles(hang_from=1))
    cancel = threading.Event()
    seen = []

    def on_tile(done, total):
        seen.append((done, total))
        if done == 1:
            cancel.set()

    scratch = tmp_path / "scratch"
    scratch.mkdir()
    with pytest.raises(InterruptedError, match="Removing reflections cancelled"):
        dereflect.run_stage(
            picture, "windowseat_q2", tmp_path, "mps", cancel, scratch=str(scratch), on_tile=on_tile
        )
    assert seen == [(0, 2), (1, 2)]
    assert not list(scratch.iterdir())


def test_the_handler_reports_tiles_to_the_job(monkeypatch, tmp_path, stub_runtime):
    import torch

    monkeypatch.setattr(image_edit.subprocess, "Popen", _Tiles())
    updates = []

    class Progress:
        def update(self, completed, total, active_tile_size, *, detail=""):
            updates.append((completed, total, active_tile_size))

    released = []

    class Engine:
        def release_models_except(self, keep):
            released.append(set(keep))

    class Runner:
        cancel_event = threading.Event()
        engine = Engine()

        def _log(self, message):
            updates.append(message)

    image = {"tensor": torch.full((3, 700, 1200), 0.5), "grayscale": True}
    stage = image_job.PipelineStage(
        **{
            "kind": "dereflect",
            "step_id": "dereflect",
            "model_id": "windowseat_q2",
            "model_path": str(tmp_path),
        }
    )
    result = image_job._run_dereflect_stage(
        Runner(), image, stage, 0, {"device": "mps"}, Progress(), []
    )
    assert result["tensor"].shape == (3, 700, 1200) and result["grayscale"] is True
    assert updates[:3] == [(0, 2, 768), (1, 2, 768), (2, 2, 768)]
    assert "WindowSeat · Q2, 2 tiles of 768 px" in updates[3]
    # Nothing the engine loaded stays beside the runtime.
    assert released == [set()]


def test_too_little_free_memory_is_refused_before_loading(monkeypatch, tmp_path, stub_runtime):
    monkeypatch.setattr(
        edit_memory_module,
        "read_edit_memory",
        lambda device: EditMemory(16 * GIB, 6 * GIB, unified=True, obtainable_ram=6 * GIB),
    )
    monkeypatch.setattr(
        image_edit.subprocess, "Popen", lambda *a, **k: pytest.fail("no runtime may start")
    )
    with pytest.raises(MemoryError, match="Reflections needs about 8.6 GB of free memory"):
        dereflect.run_stage(
            np.zeros((800, 800, 3), np.float32),
            "windowseat_q2",
            tmp_path,
            "mps",
            threading.Event(),
            scratch=None,
            on_tile=lambda *_: None,
        )
    assert stub_runtime == []


def test_a_device_the_runtime_does_not_use_is_refused(monkeypatch, tmp_path, stub_runtime):
    monkeypatch.setattr(edit_memory_module, "read_edit_memory", real_read_edit_memory)
    with pytest.raises(ValueError, match="needs Apple silicon or a CUDA or ROCm"):
        dereflect.run_stage(
            np.zeros((800, 800, 3), np.float32),
            "windowseat_q2",
            tmp_path,
            "cpu",
            threading.Event(),
            scratch=None,
            on_tile=lambda *_: None,
        )
    with pytest.raises(ValueError, match="not in the catalog"):
        dereflect.bundle_entry("cidnet_lowlight")


def test_it_gets_the_picture_dust_and_scratches_made(monkeypatch, tmp_path, stub_runtime):
    """Stages run in the order the host sends (registry order): the tiles never see the speck."""
    from localsr.worker.server import WorkerServer

    darkest = []

    def record(tile):
        darkest.append(int(tile.min()))
        return tile

    monkeypatch.setattr(image_edit.subprocess, "Popen", _Tiles(record))
    picture = np.full((800, 800, 3), 140, np.uint8)
    picture[400:405, 400:405] = 0
    source, mask = tmp_path / "speck.png", tmp_path / "mask.png"
    Image.fromarray(picture).save(source)
    paint = np.zeros((800, 800), np.uint8)
    paint[398:407, 398:407] = 255
    Image.fromarray(paint).save(mask)
    (tmp_path / "scratch").mkdir()
    repair = {"kind": "repair", "step": "repair", "mask_path": str(mask)}
    data = _job(tmp_path, source, [repair, DEREFLECT_STAGE])
    WorkerServer()._run_job("glass", data)
    assert darkest and min(darkest) > 100
    assert Path(data["output_path"]).is_file()
