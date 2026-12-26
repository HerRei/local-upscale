"""Low light (Labs): HVI-CIDNet run once on a reduced copy of the whole photo.

Most cases use stand-in models: a pure gain in linear light (its strength behaviour is known)
and a global brightening (any tiling would show). The job cases load a tiny HVI-CIDNet through
Spandrel and the engine as a shipped model is loaded. The one real-model case runs only where the
verified weights are on disk.
"""

from __future__ import annotations

import hashlib
import os
import threading
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
import torch
from PIL import Image

from localsr.core import lowlight
from localsr.core.pipeline import PipelineStage
from localsr.worker.server import _engine_features

ROOT = Path(__file__).resolve().parents[1]
# The verified weights of the catalog's `cidnet_lowlight`, for the optional real-model case.
REAL_CHECKPOINT = Path(
    os.environ.get("LOCALSR_LOWLIGHT_CHECKPOINT")
    or ROOT / ".cache/lowlight/cidnet_lowlight.safetensors"
)
CPU = torch.device("cpu")


class GainNet(torch.nn.Module):
    """Stands in for HVI-CIDNet: four times the light in linear light. Below 0.53 in sRGB no
    pixel clips, so the result is a pure gain."""

    def __init__(self, gain: float = 4.0) -> None:
        super().__init__()
        self.gain = torch.nn.Parameter(torch.tensor(gain), requires_grad=False)
        self.inputs: list[tuple[int, ...]] = []

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        self.inputs.append(tuple(x.shape))
        return lowlight.linear_to_srgb(lowlight.srgb_to_linear(x) * self.gain)


class MeanNet(torch.nn.Module):
    """A global brightening: the gain that brings the picture's mean light to 0.18. A tile of the
    picture would get another gain than its neighbour, so any tiling shows as a seam."""

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        light = lowlight.srgb_to_linear(x)
        return lowlight.linear_to_srgb(light * (0.18 / light.mean()))


def _night(height: int, width: int, seed: int = 3, peak: float = 0.45) -> torch.Tensor:
    """A dark synthetic photo, 3xHxW: a gradient, lit squares, fine texture and some noise."""
    rng = np.random.default_rng(seed)
    y = np.linspace(0.02, 0.12, height, dtype=np.float32)[:, None]
    x = np.linspace(0.0, 0.06, width, dtype=np.float32)[None, :]
    base = y + x + 0.02 * np.sin(np.arange(width, dtype=np.float32)[None, :] / 3.0)
    picture = np.stack([base, base * 0.9, base * 1.1])
    for top, left in ((height // 5, width // 6), (height // 2, width // 2)):
        picture[:, top : top + height // 8, left : left + width // 8] = peak
    picture = picture + rng.normal(0, 0.01, picture.shape).astype(np.float32)
    return torch.from_numpy(np.clip(picture, 0, 1).astype(np.float32))


def _mean_level(picture: torch.Tensor) -> float:
    return float(picture.mean())


def test_feature_is_listed(monkeypatch):
    monkeypatch.delenv("LOCALSR_DEV_STEPS", raising=False)
    assert "image_lowlight" in _engine_features([])


def test_strength_runs_from_the_input_to_the_whole_result():
    picture = _night(240, 320)
    analysis = lowlight.analyse(picture, GainNet(), CPU, lowlight.ANALYSIS_PIXELS)
    # A photo smaller than the analysis size is analysed as it is.
    assert analysis.colour.shape[-2:] == (240, 320) and analysis.gain is None

    unchanged, _ = lowlight.render(picture, analysis, CPU, strength=0.0)
    assert torch.equal(unchanged, picture)
    levels = []
    for strength in (0.25, 0.5, 1.0):
        result, analysis = lowlight.render(picture, analysis, CPU, strength=strength)
        levels.append(_mean_level(result))
    assert _mean_level(picture) < levels[0] < levels[1] < levels[2]
    assert analysis.gain is not None

    # 1 is the whole result: for a pure gain, the gain applied to the photo the maps apply to,
    # the photo smoothed a little against its noise.
    whole, _ = lowlight.render(picture, analysis, CPU, strength=1.0)
    eps = lowlight._guide_eps(analysis.sigma)
    smoothed = lowlight._self_guided(picture[None], lowlight.GUIDE_RADIUS, eps)
    expected = GainNet()(smoothed)[0]
    assert float((whole - expected).abs().mean()) < 5e-3
    nearly_whole, _ = lowlight.render(picture, analysis, CPU, strength=0.999)
    assert float((whole - nearly_whole).abs().max()) < 2e-3
    # Towards 0 the gain is taken back out: about the photo's own brightness and colour (the
    # darkest parts stay a little brighter: the gain map's log floor keeps their gain lower).
    nearly_none, _ = lowlight.render(picture, analysis, CPU, strength=0.01)
    assert float((nearly_none - smoothed[0]).abs().mean()) < 0.01
    assert abs(_mean_level(nearly_none) - _mean_level(picture)) < 0.01
    assert levels[0] - _mean_level(picture) > 3 * (_mean_level(nearly_none) - _mean_level(picture))


def test_strength_zero_leaves_the_photo_and_runs_no_model():
    from localsr.worker.image_job import _run_lowlight_stage

    network = GainNet()
    image = {"tensor": _night(40, 60), "grayscale": False}
    stage = PipelineStage(kind="lowlight", step_id="lowlight", params={"lowlight_strength": 0.0})
    model = SimpleNamespace(module=network, device=CPU)
    assert _run_lowlight_stage(None, image, stage, 0, {}, None, [], model) is image
    assert network.inputs == []


def test_the_model_sees_the_whole_photo_once_at_the_analysis_size():
    network = GainNet()
    picture = _night(900, 1203)
    analysis = lowlight.analyse(picture, network, CPU, 400 * 299)
    # 299 x 400 padded by mirroring to a multiple of 8.
    assert network.inputs == [(1, 3, 304, 400)]
    assert analysis.colour.shape == (1, 12, 299, 400)
    assert (analysis.height, analysis.width, analysis.pixels) == (900, 1203, 400 * 299)


def test_a_12_mp_photo_has_no_seams(monkeypatch):
    picture = _night(3000, 4000, seed=8)
    network = MeanNet()
    analysis = lowlight.analyse(picture, network, CPU, lowlight.ANALYSIS_PIXELS)
    assert analysis.colour.shape[-2:] == (1200, 1600)
    whole, _ = lowlight.render(picture, analysis, CPU, strength=1.0)
    half, with_gain = lowlight.render(picture, analysis, CPU, strength=0.5)

    # Against the model run on the full-size photo (smoothed against its noise, as the maps are
    # applied to it), which no device could do at 12 MP for the real model: the guided filter
    # carries the result there.
    eps = lowlight._guide_eps(analysis.sigma)
    reference = network(lowlight._self_guided(picture[None], lowlight.GUIDE_RADIUS, eps))[0]
    error = float(((whole - reference) ** 2).mean())
    assert 10 * np.log10(1 / error) > 40

    # The strips are exact: one strip of the whole height gives the same pixels.
    monkeypatch.setattr(lowlight, "STRIP_ROWS", 4096)
    one = lowlight.analyse(picture, network, CPU, lowlight.ANALYSIS_PIXELS)
    assert one.sigma == pytest.approx(analysis.sigma, rel=1e-6)
    assert float((one.colour - analysis.colour).abs().max()) < 1e-5
    half_in_one, one = lowlight.render(picture, one, CPU, strength=0.5)
    assert with_gain.gain is not None and one.gain is not None
    assert float((one.gain - with_gain.gain).abs().max()) < 1e-4
    assert float((half_in_one - half).abs().max()) < 1e-4

    # And no step at the strip borders: rows 512, 1024, ... change no more than their neighbours.
    luma = 0.2126 * half[0] + 0.7152 * half[1] + 0.0722 * half[2]
    steps = (luma[1:] - luma[:-1]).abs().mean(1)
    borders = steps[[row - 1 for row in range(512, 3000, 512)]]
    controls = steps[[row - 1 for row in range(256, 3000, 512)]]
    assert float(borders.mean()) <= float(controls.mean()) * 1.05


def test_16_bit_values_stay_between_the_8_bit_levels():
    levels = torch.arange(0, 2400, dtype=torch.float32).reshape(40, 60) / 65535.0
    picture = torch.stack([levels, levels * 0.95, levels * 1.05]).clamp(0, 1)
    analysis = lowlight.analyse(picture, GainNet(), CPU, lowlight.ANALYSIS_PIXELS)
    result, _ = lowlight.render(picture, analysis, CPU, strength=0.5)
    assert result.dtype == torch.float32
    eighths = (result * 255 - (result * 255).round()).abs()
    assert float((eighths > 0.05).float().mean()) > 0.5


def test_a_part_of_the_photo_renders_as_the_whole_photo_does():
    picture = _night(700, 640, seed=4)
    analysis = lowlight.analyse(picture, GainNet(), CPU, 300 * 274)
    whole, analysis = lowlight.render(picture, analysis, CPU, strength=0.4)
    top, left, height, width = 230, 150, 300, 260
    window = picture[:, top : top + height, left : left + width]
    part = lowlight.render_window(window, analysis, top=top, left=left, strength=0.4)
    inner = (slice(None), slice(8, -8), slice(8, -8))
    assert (
        float((part[inner] - whole[:, top : top + height, left : left + width][inner]).abs().max())
        < 1e-4
    )
    with pytest.raises(ValueError, match="gain map"):
        lowlight.render_window(
            window,
            lowlight.analyse(picture, GainNet(), CPU, 300 * 274),
            top=top,
            left=left,
            strength=0.4,
        )
    assert lowlight.with_gain(picture, analysis, CPU) is analysis


def test_cancelling_stops_between_strips():
    picture = _night(1300, 64)
    analysis = lowlight.analyse(picture, GainNet(), CPU, lowlight.ANALYSIS_PIXELS)
    calls = []

    def step():
        calls.append(1)
        if len(calls) == 2:
            raise InterruptedError("Cancelled.")

    with pytest.raises(InterruptedError):
        lowlight.render(picture, analysis, CPU, strength=1.0, step=step)
    # Three strips: the first two were made, the third was never started.
    assert len(calls) == 2


def test_a_cancelled_job_stops_after_the_part_it_is_in():
    from localsr.worker.image_job import _run_lowlight_stage

    network = GainNet()
    cancel = threading.Event()
    reported = []

    def check():
        if cancel.is_set():
            raise InterruptedError("Cancelled.")

    def pieces(done, total, *, seconds_each, detail):
        reported.append((done, total, detail))
        if done == 3:
            cancel.set()

    runner = SimpleNamespace(_check_cancelled=check, _log=lambda _message: None)
    progress = SimpleNamespace(pieces=pieces)
    stage = PipelineStage(kind="lowlight", step_id="lowlight", params={"lowlight_strength": 0.5})
    image = {"tensor": _night(1300, 80)}
    with pytest.raises(InterruptedError):
        _run_lowlight_stage(
            runner,
            image,
            stage,
            0,
            {"safe_memory": True},
            progress,
            [],
            SimpleNamespace(module=network, device=CPU),
        )
    # The noise estimate's three strips were reported; the job stopped after the smoothing's
    # first strip, before the model ran.
    assert [done for done, _total, _detail in reported] == [1, 2, 3]
    assert reported[0][1] == lowlight.piece_count(1300, 0.5) == 3 + 3 + 2 + 3 + 1 + 3
    assert reported[0][2] == f"Brightening: 1 of {reported[0][1]}"
    assert network.inputs == []


def test_the_analysis_size_follows_the_device_budget(monkeypatch):
    import psutil

    assert lowlight.pixels_for(7 * 10**9) == lowlight.ANALYSIS_PIXELS == 1600 * 1200
    assert lowlight.pixels_for(7 * 10**9 - 1) == lowlight.SMALL_ANALYSIS_PIXELS == 1333 * 1000
    # The pixel count is the budget, the long side follows the photo's aspect.
    assert lowlight.analysis_size(3000, 4000, lowlight.ANALYSIS_PIXELS) == (1200, 1600)
    assert lowlight.analysis_size(4000, 3000, lowlight.SMALL_ANALYSIS_PIXELS) == (1333, 1000)
    assert lowlight.analysis_size(2400, 2400, lowlight.ANALYSIS_PIXELS) == (1386, 1386)
    assert lowlight.analysis_size(2400, 2400, lowlight.SMALL_ANALYSIS_PIXELS) == (1155, 1155)
    assert lowlight.analysis_size(3000, 2400, lowlight.ANALYSIS_PIXELS) == (1549, 1239)
    assert lowlight.analysis_size(3000, 2400, lowlight.SMALL_ANALYSIS_PIXELS) == (1291, 1033)
    assert lowlight.analysis_size(900, 1200, lowlight.ANALYSIS_PIXELS) == (900, 1200)

    # The Apple GPU: the allocator cap of the engine, a share of the recommended working set.
    # An Apple silicon engine: the Intel Mac edition never reports MPS (CI smoke on Intel).
    monkeypatch.setattr("localsr.core.hardware.is_intel_mac_edition", lambda **_: False)
    monkeypatch.setattr(torch.backends.mps, "is_built", lambda: True)
    monkeypatch.setattr(torch.backends.mps, "is_available", lambda: True)
    monkeypatch.setattr(torch.mps, "recommended_max_memory", lambda: 12_713_115_648, raising=False)
    mps = torch.device("mps")
    full, small = lowlight.ANALYSIS_PIXELS, lowlight.SMALL_ANALYSIS_PIXELS
    assert lowlight.analysis_pixels(mps, safe_memory=False) == full  # 7.9 GB
    assert lowlight.analysis_pixels(mps, safe_memory=True) == small  # 6.6 GB
    monkeypatch.setattr(torch.mps, "recommended_max_memory", lambda: 22_906_503_168, raising=False)
    assert lowlight.analysis_pixels(mps, safe_memory=True) == full

    # A CUDA or ROCm GPU: the engine's headroom of its total memory.
    monkeypatch.setattr(
        torch.cuda, "get_device_properties", lambda _device: SimpleNamespace(total_memory=8e9)
    )
    cuda = torch.device("cuda:0")
    assert lowlight.analysis_pixels(cuda, safe_memory=False) == full  # 7.2 GB
    assert lowlight.analysis_pixels(cuda, safe_memory=True) == small  # 6.4 GB

    # The CPU, where DirectML and OpenVINO devices run the model: half the system memory.
    monkeypatch.setattr(psutil, "virtual_memory", lambda: SimpleNamespace(total=16 * 10**9))
    assert lowlight.analysis_pixels(CPU, safe_memory=True) == full
    monkeypatch.setattr(psutil, "virtual_memory", lambda: SimpleNamespace(total=8 * 10**9))
    assert lowlight.analysis_pixels(CPU, safe_memory=False) == small
    for device in ("directml:0", "openvino:GPU", "qnn:0"):
        assert lowlight.model_device(device) == CPU
    assert lowlight.model_device("mps") == mps


def _run_job_stage(network, picture, logs=None, strength=0.5):
    from localsr.worker import image_job

    runner = SimpleNamespace(
        _check_cancelled=lambda: None, _log=(logs if logs is not None else []).append
    )
    progress = SimpleNamespace(pieces=lambda *args, **kwargs: None)
    stage = PipelineStage(
        kind="lowlight", step_id="lowlight", params={"lowlight_strength": strength}
    )
    return image_job._run_lowlight_stage(
        runner,
        {"tensor": picture},
        stage,
        0,
        {"safe_memory": False},
        progress,
        [],
        SimpleNamespace(module=network, device=CPU),
    )


@pytest.mark.parametrize(
    ("height", "width", "seen"),
    [
        # 1386 x 1386, padded to a multiple of 8; by the long side it was 1600 x 1600 (2.56 MP).
        (2400, 2400, (1392, 1392)),
        # 4:5: 1239 x 1549; by the long side it was 1280 x 1600 (2.05 MP).
        (3000, 2400, (1552, 1240)),
        # 4:3 keeps its 1600 x 1200.
        (1500, 2000, (1200, 1600)),
    ],
)
def test_the_job_analyses_about_the_same_pixel_count_whatever_the_aspect(
    monkeypatch, height, width, seen
):
    monkeypatch.setattr(lowlight, "analysis_budget", lambda _device, _safe: 8 * 10**9)
    network = GainNet()
    result = _run_job_stage(network, _night(height, width), strength=1.0)
    assert network.inputs == [(1, 3, *seen)]
    assert result["tensor"].shape == (3, height, width)


class Tight(GainNet):
    """Raises ``error`` for an input of more than ``limit`` pixels (the lighter analysis's pixel
    count, padded, by default)."""

    def __init__(self, error: Exception, limit: float = 1.01 * lowlight.SMALL_ANALYSIS_PIXELS):
        super().__init__()
        self.error = error
        self.limit = limit
        self.tries: list[tuple[int, ...]] = []

    def forward(self, x):
        self.tries.append(tuple(x.shape))
        if x.shape[-2] * x.shape[-1] > self.limit:
            raise self.error
        return super().forward(x)


@pytest.mark.parametrize(
    "error",
    [
        RuntimeError("MPS backend out of memory (MPS allocated: 7.1 GB)"),
        RuntimeError(
            "[enforce fail at alloc_cpu.cpp:135] err == 0. DefaultCPUAllocator: can't allocate "
            "memory: you tried to allocate 4733894656 bytes. Error code 12 (Cannot allocate "
            "memory)"
        ),
        MemoryError(),
    ],
    ids=["device", "cpu-allocator", "memory-error"],
)
def test_running_out_of_memory_tries_the_lighter_analysis(monkeypatch, error):
    monkeypatch.setattr(lowlight, "analysis_budget", lambda _device, _safe: 8 * 10**9)
    order = []
    real_free = lowlight.free_device_memory
    monkeypatch.setattr(
        lowlight, "free_device_memory", lambda device: (order.append("free"), real_free(device))
    )
    network = Tight(error)
    logs = []
    result = _run_job_stage(network, _night(1500, 2000), logs)
    # 1600 x 1200 first, then 1333 x 1000 (padded to 1336), after the memory was freed.
    assert network.tries == [(1, 3, 1200, 1600), (1, 3, 1000, 1336)]
    assert network.inputs == [(1, 3, 1000, 1336)]
    assert order == ["free"]
    assert result["tensor"].shape == (3, 1500, 2000)
    assert any("lighter analysis" in line for line in logs)
    assert any("at 1333 x 1000 px" in line for line in logs)


def test_another_error_or_one_at_the_lighter_size_ends_the_job(monkeypatch):
    out_of_memory = RuntimeError("MPS backend out of memory")
    monkeypatch.setattr(lowlight, "analysis_budget", lambda _device, _safe: 6 * 10**9)
    broken = Tight(out_of_memory, limit=0)
    with pytest.raises(RuntimeError, match="out of memory"):
        _run_job_stage(broken, _night(1500, 2000))
    assert broken.tries == [(1, 3, 1000, 1336)]
    # A photo the lighter size would not reduce further is not tried twice.
    small = Tight(out_of_memory, limit=0)
    with pytest.raises(RuntimeError, match="out of memory"):
        lowlight.analyse_fitting(_night(1000, 1300), small, CPU, lowlight.ANALYSIS_PIXELS)
    assert len(small.tries) == 1
    # Not an out-of-memory error: no second try.
    wrong = Tight(ValueError("bad weights"))
    with pytest.raises(ValueError, match="bad weights"):
        lowlight.analyse_fitting(_night(1500, 2000), wrong, CPU, lowlight.ANALYSIS_PIXELS)
    assert len(wrong.tries) == 1


# ---------------------------------------------------------------- jobs with a tiny HVI-CIDNet


def tiny_cidnet(path: Path, seed: int = 11) -> str:
    """A tiny HVI-CIDNet that Spandrel detects as the real architecture."""
    from safetensors.torch import save_file
    from spandrel.architectures.HVICIDNet import HVICIDNet

    torch.manual_seed(seed)
    network = HVICIDNet(channels=[4, 4, 8, 16], heads=[1, 1, 2, 4]).eval()
    save_file(network.state_dict(), str(path))
    return str(path)


def lowlight_stage(model_path: str, strength: float | None = 0.5) -> dict:
    stage = {
        "kind": "lowlight",
        "step": "lowlight",
        "model_id": "cidnet_lowlight",
        "model_path": model_path,
    }
    if strength is not None:
        stage["params"] = {"lowlight_strength": strength}
    return stage


def test_tiny_cidnet_loads_as_the_shipped_architecture(tmp_path):
    from localsr.core.model_adapter import ModelAdapter

    info = ModelAdapter().inspect(tiny_cidnet(tmp_path / "tiny.safetensors"))
    assert (info.architecture, info.scale, info.tiling_supported, info.half_supported) == (
        "HVI-CIDNet",
        1,
        False,
        False,
    )


@pytest.mark.parametrize("bit_depth", [8, 16])
def test_size_depth_and_alpha_are_kept(tmp_path, bit_depth):
    from test_model_steps import _job, _real_server, _source

    from localsr.core.image_io_16bit import read_png_16, write_png_16

    source_path, rgba = _source(tmp_path, width=40, height=56)
    if bit_depth == 16:
        rgba = rgba.astype(np.uint16) * 257
        rgba[..., :3] += 23
        write_png_16(source_path, rgba)
    model = tiny_cidnet(tmp_path / "tiny-lowlight.safetensors")
    data = _job(tmp_path, [lowlight_stage(model)], output_scale=1, bit_depth=bit_depth)
    server, _engine = _real_server()
    server._run_job("step-job", data)
    if bit_depth == 8:
        with Image.open(data["output_path"]) as output:
            assert output.mode == "RGBA"
            result = np.array(output)
    else:
        result, colour = read_png_16(Path(data["output_path"]))
        assert colour == 6 and result.dtype == np.uint16
    assert result.shape == rgba.shape
    np.testing.assert_array_equal(result[..., 3], rgba[..., 3])
    assert np.any(result[..., :3] != rgba[..., :3])


def test_a_grey_photo_stays_grey(tmp_path):
    from test_model_steps import _job, _real_server

    grey = np.tile(np.linspace(10, 90, 48, dtype=np.uint8), (32, 1))
    Image.fromarray(grey, mode="L").save(tmp_path / "input.png")
    model = tiny_cidnet(tmp_path / "tiny-lowlight.safetensors")
    data = _job(tmp_path, [lowlight_stage(model, 1.0)], output_scale=1)
    server, _engine = _real_server()
    server._run_job("step-job", data)
    with Image.open(data["output_path"]) as output:
        result = np.asarray(output.convert("RGB"))
    assert result.shape == (32, 48, 3)
    np.testing.assert_array_equal(result[..., 0], result[..., 1])
    np.testing.assert_array_equal(result[..., 1], result[..., 2])


def test_it_runs_after_repair_and_before_the_fixes(monkeypatch, tmp_path):
    from test_patch_preview import Harness, _fix

    from localsr.worker import image_job

    # The harness approves an unverified .pth checkpoint, which the Intel Mac edition refuses
    # by design (tests/test_checkpoint_security.py); this test is about the step order.
    monkeypatch.setattr("localsr.core.hardware.is_intel_mac_edition", lambda **_: False)
    harness = Harness(monkeypatch, tmp_path)
    with Image.open(harness.image) as opened:
        photo = np.asarray(opened.convert("RGB")).copy()
    photo[100:106, 60:200] = 255  # a bright scratch
    Image.fromarray(photo).save(harness.image)
    mask = np.zeros(photo.shape[:2], dtype=np.uint8)
    mask[98:108, 58:202] = 255
    Image.fromarray(mask).save(tmp_path / "mask.png")
    seen: dict[str, torch.Tensor] = {}

    def recording(name, handler):
        def run(*args):
            result = handler(*args)
            seen[name] = (result if isinstance(result, dict) else args[1])["tensor"].clone()
            seen[f"{name} input"] = args[1]["tensor"].clone()
            return result

        return run

    monkeypatch.setitem(
        image_job.IMAGE_STEP_HANDLERS,
        "repair",
        recording("repair", image_job.IMAGE_STEP_HANDLERS["repair"]),
    )
    monkeypatch.setitem(
        image_job.IMAGE_STEP_HANDLERS,
        "noise",
        recording("noise", image_job.IMAGE_STEP_HANDLERS["noise"]),
    )
    monkeypatch.setitem(
        image_job.IMAGE_MODEL_STEP_HANDLERS,
        "lowlight",
        recording("lowlight", image_job.IMAGE_MODEL_STEP_HANDLERS["lowlight"]),
    )
    model_inputs = []
    original_network = image_job.lowlight_network

    def network(model):
        inner = original_network(model)

        def call(x):
            model_inputs.append(x.clone())
            return inner(x)

        return call

    monkeypatch.setattr(image_job, "lowlight_network", network)
    stages = [
        {"kind": "repair", "step": "repair", "mask_path": str(tmp_path / "mask.png")},
        lowlight_stage(tiny_cidnet(tmp_path / "tiny-lowlight.safetensors")),
        _fix(harness.noise),
    ]
    output = harness.tmp / "ordered.png"
    harness.server._run_job(
        "ordered",
        {
            "job_id": "ordered",
            "image_path": harness.image,
            "model_path": "",
            "output_path": str(output),
            "scratch_directory": str(tmp_path / "scratch"),
            "output_format": "png",
            "device": "cpu",
            "precision": "fp32",
            "tile_size": 256,
            "halo": 16,
            "jpeg_quality": 95,
            "preserve_metadata": False,
            "safe_memory": True,
            "output_scale": 1,
            "preview_enabled": False,
            "neural_engine": False,
            "stages": stages,
        },
    )
    assert output.is_file()
    # The model saw the repaired photo (smaller than the analysis size, so as it is) ...
    assert len(model_inputs) == 1
    repaired = seen["repair"]
    assert float(repaired[:, 100:106, 70:190].mean()) < 0.9
    torch.testing.assert_close(model_inputs[0][0, :, :260, :300], repaired.clamp(0, 1))
    # ... and the noise fix the brightened one.
    torch.testing.assert_close(seen["lowlight input"], repaired)
    torch.testing.assert_close(seen["noise input"], seen["lowlight"])


@pytest.mark.skipif(
    not REAL_CHECKPOINT.is_file(),
    reason="optional: the verified HVI-CIDNet weights are not on this machine",
)
def test_the_real_model_brightens_a_dark_photo():
    """Optional, real weights: set LOCALSR_LOWLIGHT_CHECKPOINT or put the catalog file in
    .cache/lowlight/. Runs on the CPU at a small size."""
    from safetensors.torch import load_file
    from spandrel import ModelLoader

    from localsr.core.model_catalog import CATALOG_BY_ID

    entry = CATALOG_BY_ID["cidnet_lowlight"]
    content = REAL_CHECKPOINT.read_bytes()
    assert len(content) == entry.size_bytes
    assert hashlib.sha256(content).hexdigest() == entry.sha256
    descriptor = ModelLoader().load_from_state_dict(load_file(str(REAL_CHECKPOINT)))
    assert descriptor.architecture.id == "HVICIDNet"
    network = descriptor.model.eval()
    picture = _night(600, 800, seed=9, peak=0.35)
    analysis = lowlight.analyse(picture, network, CPU, 400 * 300)
    levels = [_mean_level(picture)]
    for strength in (0.5, 1.0):
        result, analysis = lowlight.render(picture, analysis, CPU, strength=strength)
        assert torch.isfinite(result).all()
        levels.append(_mean_level(result))
    print(
        f"HVI-CIDNet mean level: input {levels[0]:.3f}, 50 % {levels[1]:.3f}, 100 % {levels[2]:.3f}"
    )
    assert levels[0] < levels[1] < levels[2]
    assert levels[2] > 2 * levels[0]


# ----- the squares the viewer shows ----------------------------------------------------------


def _strips_shown(picture, analysis, strength):
    seen = []

    def region(phase, box, pixels, done, total):
        seen.append((phase, box, None if pixels is None else pixels().clone(), done, total))

    plain, _ = lowlight.render(picture, analysis, CPU, strength=strength)
    shown, _ = lowlight.render(picture, analysis, CPU, strength=strength, on_region=region)
    return plain, shown, seen


def test_each_strip_is_a_square_as_it_is_rendered_and_the_picture_is_unchanged():
    picture = _night(1300, 64)
    analysis = lowlight.analyse(picture, GainNet(), CPU, lowlight.ANALYSIS_PIXELS)
    plain, shown, seen = _strips_shown(picture, analysis, 1.0)
    assert torch.equal(plain, shown)
    parts = lowlight.strips(1300)
    assert len(parts) == 3
    assert [(phase, box, done, total) for phase, box, _pixels, done, total in seen] == [
        item
        for index, (top, bottom) in enumerate(parts)
        for item in (
            ("started", (0, top, 64, bottom), index, 3),
            ("completed", (0, top, 64, bottom), index + 1, 3),
        )
    ]
    for phase, (_left, top, _right, bottom), pixels, _done, _total in seen:
        if phase == "completed":
            assert torch.equal(pixels, shown[:, top:bottom])  # the strip's finished rows


def test_a_blended_strength_paints_a_strip_only_once_it_is_final():
    picture = _night(1300, 64)
    analysis = lowlight.analyse(picture, GainNet(), CPU, lowlight.ANALYSIS_PIXELS)
    plain, shown, seen = _strips_shown(picture, analysis, 0.5)
    assert torch.equal(plain, shown)
    phases = [phase for phase, *_rest in seen]
    # The first pass (the model's colour) only outlines the strips; the second finishes each.
    assert phases == ["started"] * 3 + ["started", "completed"] * 3
    for phase, (_left, top, _right, bottom), pixels, _done, _total in seen:
        if phase == "completed":
            assert torch.equal(pixels, shown[:, top:bottom])


def test_the_handler_shows_only_the_render_strips_and_leaves_the_picture_as_it_was():
    from localsr.worker.image_job import _run_lowlight_stage

    def run(with_regions):
        regions, reported = [], []

        def pieces(done, total, *, seconds_each, detail):
            reported.append((done, total))

        def region(phase, box, pixels, done, total, width, height):
            regions.append(
                (phase, box, None if pixels is None else pixels(), done, total, width, height)
            )

        runner = SimpleNamespace(_check_cancelled=lambda: None, _log=lambda _message: None)
        progress = SimpleNamespace(pieces=pieces, **({"region": region} if with_regions else {}))
        stage = PipelineStage(
            kind="lowlight", step_id="lowlight", params={"lowlight_strength": 1.0}
        )
        result = _run_lowlight_stage(
            runner,
            {"tensor": _night(1300, 80)},
            stage,
            0,
            {"safe_memory": True},
            progress,
            [],
            SimpleNamespace(module=GainNet(), device=CPU),
        )
        return result["tensor"], regions, reported

    plain, none, reported = run(False)
    shown, regions, reported_again = run(True)
    assert none == [] and torch.equal(plain, shown)
    assert reported == reported_again  # the plain progress of the analysis and the render stands
    parts = lowlight.strips(1300)
    # Only the render works on regions of the output; the analysis (a smaller copy) shows none.
    assert [(phase, box, done, total) for phase, box, _p, done, total, _w, _h in regions] == [
        item
        for index, (top, bottom) in enumerate(parts)
        for item in (
            ("started", (0, top, 80, bottom - top), index, 3),
            ("completed", (0, top, 80, bottom - top), index + 1, 3),
        )
    ]
    assert all((w, h) == (80, 1300) for *_rest, w, h in regions)
    for phase, (_x, _top, _w, rows), pixels, *_rest in regions:
        if phase == "completed":
            assert pixels.dtype == np.uint8 and pixels.shape == (3, rows, 80)


def test_plan_lowlight_backend_thresholds_boundaries_and_busy_hosts():
    gib = 1024**3
    exact_cuda_floor = 5 * gib  # 4.5 GiB / 0.90 = 5.0 GiB

    # 6 GB CUDA / ROCm: admitted at lighter analysis (budget 5.4 GiB < 7 GB full threshold).
    for kind in ("cuda", "rocm"):
        plan = lowlight.plan_lowlight(kind, 6 * gib, free_bytes=int(5.4 * gib))
        assert plan.admitted is True
        assert plan.lighter is True
        assert plan.pixels == lowlight.SMALL_ANALYSIS_PIXELS
        assert plan.execution_device == kind

    # Exact boundary and one byte below on CUDA.
    at_floor = lowlight.plan_lowlight("cuda", exact_cuda_floor, free_bytes=exact_cuda_floor)
    assert at_floor.admitted is True and at_floor.lighter is True
    below_floor = lowlight.plan_lowlight(
        "cuda", exact_cuda_floor - 1, free_bytes=exact_cuda_floor - 1
    )
    assert below_floor.admitted is False and below_floor.reason == "installed_gpu_too_small"

    # 8 GB CUDA: admitted at full analysis (7.2 GiB = 7.73 GB >= 7 GB).
    cuda8 = lowlight.plan_lowlight("cuda", 8 * gib, free_bytes=int(7.2 * gib))
    assert cuda8.admitted is True and cuda8.lighter is False
    assert cuda8.pixels == lowlight.ANALYSIS_PIXELS

    # Busy 6 GB CUDA card: blocked with alternative, never promises CPU fallback on CUDA.
    busy_cuda = lowlight.plan_lowlight("cuda", 6 * gib, free_bytes=3 * gib)
    assert busy_cuda.admitted is False and busy_cuda.reason == "busy_gpu"

    # 8 GB Mac (~5.33 GiB Metal working set): 5.33 * 0.62 = 3.30 GiB < 4.5 GiB -> blocked.
    mac8 = lowlight.plan_lowlight("mps", int(5.33 * gib), free_bytes=int(5.33 * gib))
    assert mac8.admitted is False and mac8.reason == "installed_mac_too_small"

    # 16 GB Mac (~11.84 GiB Metal working set): admitted at full analysis; busy Mac blocked.
    mac16 = lowlight.plan_lowlight("mps", int(11.84 * gib), free_bytes=int(11.2 * gib))
    assert mac16.admitted is True and mac16.lighter is False
    busy_mac16 = lowlight.plan_lowlight("mps", int(11.84 * gib), free_bytes=3 * gib)
    assert busy_mac16.admitted is False and busy_mac16.reason == "busy_mac"

    # Intel XPU stays on its own tested GPU rule (7450 MiB).
    assert lowlight.plan_lowlight("xpu", 6 * gib, free_bytes=6 * gib).admitted is False
    assert lowlight.plan_lowlight("xpu", 8 * gib, free_bytes=8 * gib).admitted is True

    # CPU (and DirectML / OpenVINO / QNN routed to CPU): 8 GB lighter,
    # 12 GB lighter, 16 GB full, busy 16 GB host blocked.
    cpu8 = lowlight.plan_lowlight("cpu", 8 * gib, free_bytes=int(5.6 * gib))
    assert cpu8.admitted is True and cpu8.lighter is True
    cpu12 = lowlight.plan_lowlight("cpu", 12 * gib, free_bytes=int(8.4 * gib))
    assert cpu12.admitted is True and cpu12.lighter is True
    cpu16 = lowlight.plan_lowlight("cpu", 16 * gib, free_bytes=int(11.2 * gib))
    assert cpu16.admitted is True and cpu16.lighter is False
    busy_cpu = lowlight.plan_lowlight("cpu", 16 * gib, free_bytes=3 * gib)
    assert busy_cpu.admitted is False and busy_cpu.reason == "host_shortage"
    directml16 = lowlight.plan_lowlight(
        "directml:0", 6 * gib, host_total_bytes=16 * gib, host_free_bytes=int(11.2 * gib)
    )
    assert directml16.admitted is True and directml16.execution_device == "cpu"
