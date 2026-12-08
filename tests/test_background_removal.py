"""Background removal is a developer-only model step."""

from pathlib import Path

import pytest

from localsr.core.model_catalog import CATALOG_BY_ID, ModelPurpose
from localsr.core.presets import PresetMode, rank_models_for_preset
from localsr.core.steps import STEPS_BY_ID
from localsr.worker.server import _engine_features

REAL_CHECKPOINT = (
    Path(__file__).resolve().parents[1] / ".cache/birefnet/birefnet_general.safetensors"
)


def test_background_model_is_not_a_restoration_preset():
    model = CATALOG_BY_ID["birefnet_general"]
    assert model.purposes == (ModelPurpose.BACKGROUND,)
    assert not model.fixes
    for purpose in ("photo", "denoise", "deblur", "restoration"):
        assert model not in rank_models_for_preset(
            [model], PresetMode.BEST_DENOISE, purpose=purpose
        )


def test_background_step_is_listed_without_the_dev_switch(monkeypatch):
    step = STEPS_BY_ID["remove_background"]
    assert step.model_task == "background" and step.output_alpha and not step.dev_only
    monkeypatch.delenv("LOCALSR_DEV_STEPS", raising=False)
    assert "image_background_removal" in _engine_features([])


@pytest.mark.parametrize("bit_depth", [8, 16])
def test_small_birefnet_step_runs_through_image_job(tmp_path, monkeypatch, bit_depth):
    import hashlib
    from types import SimpleNamespace

    import numpy as np
    import torch
    from PIL import Image
    from safetensors.torch import save_file
    from test_model_steps import _job, _real_server, _source

    from localsr.core.image_io_16bit import read_png_16, write_png_16
    from localsr.core.model_adapter import ModelAdapter
    from localsr.core.model_catalog import CATALOG_BY_FILENAME, CATALOG_BY_ID
    from localsr.image_models.birefnet import BiRefNet
    from localsr.worker import image_job

    monkeypatch.setattr(image_job, "BIREFNET_INPUT_SIZE", 64)
    torch.manual_seed(27)
    network = BiRefNet(embed_dim=8, depths=(1, 1, 1, 1), heads=(1, 2, 4, 8), window_size=4).eval()
    path = tmp_path / "small-birefnet.safetensors"
    save_file(network.state_dict(), str(path))
    entry = SimpleNamespace(
        model_id="small_background",
        name="Small BiRefNet",
        display_name="Small BiRefNet",
        filename=path.name,
        size_bytes=path.stat().st_size,
        sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
        recommended_halo=0,
        time_factor=1.0,
        architecture="BiRefNet",
    )
    monkeypatch.setitem(CATALOG_BY_FILENAME, path.name, entry)
    monkeypatch.setitem(CATALOG_BY_ID, entry.model_id, entry)
    info = ModelAdapter().inspect(str(path))
    assert (info.architecture, info.scale, info.out_channels, info.tiling_supported) == (
        "BiRefNet",
        1,
        1,
        False,
    )
    source_path, rgba = _source(tmp_path)
    peak = 255 if bit_depth == 8 else 65535
    if bit_depth == 16:
        rgba = rgba.astype(np.uint16) * 257
        rgba[..., :3] += 23
        write_png_16(source_path, rgba)
    tensor = torch.from_numpy(rgba[..., :3].copy().astype(np.float32)).permute(2, 0, 1) / peak
    model = image_job.StepModel(str(path), info, network, torch.device("cpu"), torch.float32)
    expected_matte = image_job._run_background_stage(
        SimpleNamespace(_check_cancelled=lambda: None),
        {"tensor": tensor},
        None,
        0,
        {},
        None,
        [],
        model,
    ).numpy()
    data = _job(
        tmp_path,
        [
            {
                "kind": "remove_background",
                "step": "remove_background",
                "model_id": entry.model_id,
                "model_path": str(path),
            }
        ],
        output_scale=1,
        bit_depth=bit_depth,
    )
    server, _engine = _real_server()
    server._run_job("step-job", data)
    if bit_depth == 8:
        with Image.open(data["output_path"]) as output:
            assert output.mode == "RGBA"
            result = np.array(output)
    else:
        result, colour = read_png_16(Path(data["output_path"]))
        assert colour == 6
    np.testing.assert_array_equal(result[..., :3], rgba[..., :3])
    expected = np.rint(expected_matte * rgba[..., 3])
    assert np.max(np.abs(result[..., 3].astype(np.int32) - expected)) <= 1


@pytest.mark.skipif(not REAL_CHECKPOINT.is_file(), reason="BiRefNet checkpoint not cached locally")
def test_real_birefnet_matte_if_cached():
    from types import SimpleNamespace

    import torch
    from safetensors.torch import load_file

    from localsr.image_models.birefnet import load_birefnet_descriptor
    from localsr.worker.image_job import StepModel, _run_background_stage

    path = REAL_CHECKPOINT
    device = torch.device("mps" if torch.backends.mps.is_available() else "cpu")
    model = load_birefnet_descriptor(load_file(str(path))).eval().to(device)
    source = torch.ones((3, 1024, 1024))
    yy, xx = torch.meshgrid(torch.arange(1024), torch.arange(1024), indexing="ij")
    circle = (xx - 512).square() + (yy - 512).square() <= 262**2
    source[1:, circle] = 0
    matte = _run_background_stage(
        SimpleNamespace(_check_cancelled=lambda: None),
        {"tensor": source},
        None,
        0,
        {},
        None,
        [],
        StepModel(str(path), None, model, device, torch.float32),
    ).cpu()
    foreground = matte[400:624, 400:624].mean().item()
    background = matte[:150, :150].mean().item()
    print(f"BiRefNet object={foreground:.6f} background={background:.6f}")
    assert foreground > 0.9 and background < 0.1


@pytest.mark.parametrize("device_name", ["directml:0", "openvino:gpu", "openvino:npu"])
def test_onnx_devices_run_birefnet_in_pytorch_on_cpu(monkeypatch, device_name):
    from types import SimpleNamespace

    import torch

    from localsr.core import inference
    from localsr.core.inference import InferenceEngine

    calls = []

    class Adapter:
        def load(self, path, device, precision, **kwargs):
            calls.append((device.type, precision, kwargs))
            return SimpleNamespace(), None

    route = SimpleNamespace(kind="NPU" if device_name.endswith("npu") else "GPU", label=device_name)
    monkeypatch.setattr(inference, "_onnx_route", lambda _device: route)
    engine = InferenceEngine(Adapter())
    device, precision = engine.load_model(
        "background.safetensors",
        device_name,
        "fp16",
        SimpleNamespace(architecture="BiRefNet", half_supported=False),
    )
    assert device.type == "cpu" and precision == torch.float32
    assert calls == [("cpu", torch.float32, {})]


def test_streamed_deformable_projection_matches_upstream_concatenation():
    import torch
    import torch.nn.functional as F

    from localsr.image_models.birefnet.components import ASPPDeformable

    torch.manual_seed(7)
    module = ASPPDeformable(4).eval()
    image = torch.randn(1, 4, 8, 8)
    with torch.inference_mode():
        actual = module(image)
        branches = [module.aspp1(image), *(branch(image) for branch in module.aspp_deforms)]
        pooled = F.interpolate(
            module.global_avg_pool(image),
            size=image.shape[-2:],
            mode="bilinear",
            align_corners=True,
        )
        expected = module.dropout(
            module.relu(module.bn1(module.conv1(torch.cat((*branches, pooled), 1))))
        )
    torch.testing.assert_close(actual, expected, atol=1e-6, rtol=1e-5)


def test_background_handler_checks_cancellation_before_and_after_inference(monkeypatch):
    from types import SimpleNamespace

    import torch

    from localsr.worker import image_job

    monkeypatch.setattr(image_job, "BIREFNET_INPUT_SIZE", 32)
    checks = []
    runner = SimpleNamespace(_check_cancelled=lambda: checks.append("check"))
    model = image_job.StepModel("", None, lambda x: x[:, :1], torch.device("cpu"), torch.float32)
    result = image_job._run_background_stage(
        runner, {"tensor": torch.ones((3, 5, 7))}, None, 0, {}, None, [], model
    )
    assert checks == ["check", "check"]
    assert result.shape == (5, 7)
    assert bool(torch.all((result >= 0) & (result <= 1)))


MPS_OUT_OF_MEMORY = (
    "MPS backend out of memory (MPS allocated: 2.56 GiB, other allocations: 114.66 MiB, "
    "max allowed: 3.31 GiB). Tried to allocate 784.00 MiB on shared pool."
)


class _StepRunner:
    """The two methods that run a model step, on an engine that records its loads."""

    def __init__(self, handler_log):
        from localsr.worker.image_job import ImageJobRunner

        self.loads = []
        self.handler_log = handler_log
        self.logged = []
        self.engine = self
        self.model_adapter = self
        self.active_model = object()
        self._load_and_run_step_on = lambda *a: ImageJobRunner._load_and_run_step_on(self, *a)
        self.run = lambda *a: ImageJobRunner._load_and_run_model_step(self, *a)

    def _log(self, message):
        self.logged.append(message)

    def _check_cancelled(self):
        pass

    def inspect(self, _path):
        return None

    def release(self):
        pass

    def release_model(self, _path):
        pass

    def load_model(self, path, device, precision, info, safe_memory=False):
        import torch

        self.loads.append((device, precision))
        return torch.device(device.partition(":")[0]), (
            torch.float16 if precision == "fp16" else torch.float32
        )


def _run_step(monkeypatch, step_id, device, precision, handler):
    from localsr.core.pipeline import PipelineStage
    from localsr.worker import image_job

    flushed = []
    monkeypatch.setattr(image_job, "free_device_memory_now", flushed.append)
    runner = _StepRunner(handler)
    monkeypatch.setitem(image_job.IMAGE_MODEL_STEP_HANDLERS, step_id, handler)
    stage = PipelineStage(kind=step_id, step_id=step_id, model_id="m", model_path="m.safetensors")
    notes: list[str] = []
    data = {"device": device, "precision": precision, "safe_memory": True}
    try:
        result = runner.run({}, stage, 0, data, None, notes)
    except RuntimeError as error:
        result = error
    return runner, result, notes, flushed


def test_remove_background_on_a_small_mac_retries_on_the_cpu(monkeypatch):
    """An 8 GB Mac gives the GPU about 3.3 GiB, which the 1024 px pass can overrun even in FP16
    (3.3 GiB measured): the matte is then made on the CPU instead of failing the photo."""
    seen = []

    def handler(_runner, image, _stage, _index, _data, _progress, _notes, model):
        seen.append((model.device.type, model.precision))
        if model.device.type == "mps":
            raise RuntimeError(MPS_OUT_OF_MEMORY)
        return "matte"

    runner, result, notes, flushed = _run_step(
        monkeypatch, "remove_background", "mps", "auto", handler
    )
    import torch

    assert result == "matte"
    assert runner.loads == [("mps", "fp16"), ("cpu", "fp32")]
    assert seen == [("mps", torch.float16), ("cpu", torch.float32)]
    assert flushed == ["mps"]
    assert notes == ["Remove background ran on the CPU: the graphics memory was not enough for it."]


def test_the_cpu_retry_gives_up_when_the_cpu_runs_out_too(monkeypatch):
    def handler(*_args):
        raise RuntimeError(MPS_OUT_OF_MEMORY)

    runner, result, _notes, _flushed = _run_step(
        monkeypatch, "remove_background", "mps", "auto", handler
    )
    assert isinstance(result, RuntimeError) and "out of memory" in str(result)
    assert runner.loads == [("mps", "fp16"), ("cpu", "fp32")]


def test_only_a_full_graphics_allocator_is_retried_on_the_cpu(monkeypatch):
    def broken(*_args):
        raise RuntimeError("the matte has the wrong shape")

    runner, result, notes, _ = _run_step(monkeypatch, "remove_background", "mps", "auto", broken)
    assert str(result) == "the matte has the wrong shape" and len(runner.loads) == 1 and not notes

    def full(*_args):
        raise RuntimeError(MPS_OUT_OF_MEMORY)

    # Low light has its own memory handling; a CPU device has nothing to retry on.
    runner, result, _, _ = _run_step(monkeypatch, "lowlight", "mps", "auto", full)
    assert isinstance(result, RuntimeError) and len(runner.loads) == 1
    runner, result, _, _ = _run_step(monkeypatch, "remove_background", "cpu", "auto", full)
    assert isinstance(result, RuntimeError) and runner.loads == [("cpu", "auto")]


@pytest.mark.parametrize(
    ("device", "precision", "expected"),
    [
        ("mps", "auto", "fp16"),
        ("mps", "fp32", "fp32"),
        ("mps", "fp16", "fp16"),
        ("cuda:0", "auto", "auto"),
        ("cpu", "auto", "auto"),
        ("directml:0", "auto", "auto"),
    ],
)
def test_remove_background_runs_in_fp16_on_the_apple_gpu_when_precision_is_auto(
    device, precision, expected
):
    from localsr.worker.image_job import step_precision

    data = {"device": device, "precision": precision}
    assert step_precision("remove_background", data) == expected
    assert step_precision("lowlight", data) == precision


def test_background_handler_feeds_the_model_in_its_own_precision():
    from types import SimpleNamespace

    import torch

    from localsr.worker import image_job

    seen = []

    def module(x):
        seen.append(x.dtype)
        return x[:, :1]

    model = image_job.StepModel("", None, module, torch.device("cpu"), torch.float16)
    matte = image_job._run_background_stage(
        SimpleNamespace(_check_cancelled=lambda: None),
        {"tensor": torch.ones((3, 5, 7))},
        None,
        0,
        {},
        None,
        [],
        model,
    )
    assert seen == [torch.float16] and matte.dtype == torch.float32


@pytest.mark.skipif(not REAL_CHECKPOINT.is_file(), reason="BiRefNet checkpoint not cached locally")
@pytest.mark.skipif(not __import__("torch").backends.mps.is_available(), reason="needs Apple GPU")
def test_real_birefnet_fp16_matte_matches_fp32_on_the_apple_gpu():
    from types import SimpleNamespace

    import torch
    from safetensors.torch import load_file

    from localsr.image_models.birefnet import load_birefnet_descriptor
    from localsr.worker.image_job import StepModel, _run_background_stage

    state = load_file(str(REAL_CHECKPOINT))
    source = torch.rand((3, 1024, 1024), generator=torch.Generator().manual_seed(3)) * 0.2 + 0.7
    yy, xx = torch.meshgrid(torch.arange(1024), torch.arange(1024), indexing="ij")
    source[:, (xx - 480).square() + (yy - 540).square() <= 250**2] = 0.15
    mattes = {}
    for dtype in (torch.float32, torch.float16):
        model = load_birefnet_descriptor(state).eval().to("mps", dtype)
        mattes[dtype] = _run_background_stage(
            SimpleNamespace(_check_cancelled=lambda: None),
            {"tensor": source},
            None,
            0,
            {},
            None,
            [],
            StepModel("", None, model, torch.device("mps"), dtype),
        )
    wide, half = mattes[torch.float32], mattes[torch.float16]
    inside = ((wide > 0.5) & (half > 0.5)).sum() / ((wide > 0.5) | (half > 0.5)).sum()
    assert inside > 0.995 and (wide - half).abs().mean() < 0.005
