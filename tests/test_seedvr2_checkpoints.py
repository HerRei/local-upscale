"""SeedVR2 checkpoint variants: quantised GGUF DiTs and the 6-block 1.4B distillation.

No real checkpoint is needed: GGUF files are written with gguf-py, and model
structures are built on the meta device.
"""

import os
from types import SimpleNamespace

import numpy as np
import pytest
import torch

gguf = pytest.importorskip("gguf")

from localsr.video_models.seedvr2 import engine as adapter  # noqa: E402

DEVICES = [
    "cpu",
    pytest.param(
        "mps",
        marks=pytest.mark.skipif(not torch.backends.mps.is_available(), reason="needs Metal"),
    ),
]
Q8_0 = gguf.GGMLQuantizationType.Q8_0
Q4_K = gguf.GGMLQuantizationType.Q4_K


def _vendor():
    os.environ.setdefault("SEEDVR2_OPTIMIZATIONS_LOGGED", "1")
    from localsr.video_models.seedvr2.vendor.core import model_loader
    from localsr.video_models.seedvr2.vendor.utils.debug import Debug

    return model_loader, Debug(enabled=False)


def _random_q4_k(rng, rows: int, cols: int) -> np.ndarray:
    """Valid Q4_K bytes: any nibbles and 6-bit scales, with weight-sized fp16 d/dmin."""
    block, size = gguf.GGML_QUANT_SIZES[Q4_K]
    blocks = rng.integers(0, 256, size=(rows, cols // block, size), dtype=np.uint8)
    d_dmin = rng.uniform(1e-4, 4e-4, size=(rows, cols // block, 2)).astype(np.float16)
    blocks[:, :, :4] = d_dmin.view(np.uint8)
    return blocks.reshape(rows, -1)


def _write_gguf(path, tensors):
    writer = gguf.GGUFWriter(str(path), "seedvr")
    for name, (data, qtype) in tensors.items():
        writer.add_tensor(name, data, raw_dtype=qtype)
    writer.write_header_to_file()
    writer.write_kv_data_to_file()
    writer.write_tensors_to_file()
    writer.close()


@pytest.mark.parametrize("device", DEVICES)
def test_gguf_linear_layers_run_with_dequantised_weights(tmp_path, device):
    model_loader, debug = _vendor()
    rng = np.random.default_rng(7)
    q8_reference = rng.standard_normal((64, 256)).astype(np.float32) * 0.05
    q8 = gguf.quants.quantize(q8_reference, Q8_0)
    q4 = _random_q4_k(rng, 32, 256)
    bias = rng.standard_normal(32).astype(np.float16)
    path = tmp_path / "tiny.gguf"
    _write_gguf(
        path,
        {
            "first.weight": (q8, Q8_0),
            "second.weight": (q4, Q4_K),
            "second.bias": (bias, None),
        },
    )
    model = torch.nn.Sequential()
    model.add_module("first", torch.nn.Linear(256, 64, bias=False))
    model.add_module("second", torch.nn.Linear(256, 32))
    model.to(device)

    state = model_loader._load_gguf_state(str(path), torch.device(device), debug)
    model_loader._load_gguf_weights(model, state, False, "dit", debug)

    assert type(model.first).__name__ == type(model.second).__name__ == "GGUFQuantizedLinear"
    x = torch.from_numpy(rng.standard_normal((3, 256)).astype(np.float32)).to(device)
    first_weight = torch.from_numpy(gguf.quants.dequantize(q8, Q8_0))
    second_weight = torch.from_numpy(gguf.quants.dequantize(q4, Q4_K))
    # The layers dequantise in fp16 and compute in the input's dtype; a decoding
    # error would be of the order of the weights themselves.
    expected_first = x.cpu() @ first_weight.T
    expected_second = x.cpu() @ second_weight.T + torch.from_numpy(bias).float()
    torch.testing.assert_close(model.first(x).cpu(), expected_first, rtol=1e-2, atol=1e-2)
    torch.testing.assert_close(model.second(x).cpu(), expected_second, rtol=1e-2, atol=1e-2)
    # The quantised bytes stay resident instead of a dequantised copy.
    assert model.second.quantized_weight.numel() == q4.size


def _meta_dit(config_folder: str):
    from localsr.video_models.seedvr2.vendor.common.config import create_object, load_config
    from localsr.video_models.seedvr2.vendor.utils import model_registry  # noqa: F401

    config = load_config(os.path.join(adapter.PACKAGE_DIR, config_folder, "main.yaml"))
    with torch.device("meta"):
        return create_object(config.dit.model)


def test_1_4b_config_is_the_7b_architecture_at_six_blocks():
    _vendor()
    small, teacher = _meta_dit("configs_1_4b"), _meta_dit("configs_7b")
    small_state, teacher_state = small.state_dict(), teacher.state_dict()
    assert len(small.blocks) == 6
    # Every 1.4B tensor exists in the 7B teacher with the same shape, block for block.
    assert all(teacher_state[name].shape == tensor.shape for name, tensor in small_state.items())
    assert {name for name in teacher_state if not name.startswith("blocks.")} <= set(small_state)
    # lvladikov/SeedVR2-1.4B publishes 198 tensors and 1,442,608,252 parameters.
    assert len(small_state) == 198
    assert sum(tensor.numel() for tensor in small_state.values()) == 1_442_608_252
    windows = [block.attn.window_method for block in small.blocks]
    assert windows == [teacher.blocks[i].attn.window_method for i in (0, 3, 6, 29, 32, 35)]


@pytest.mark.parametrize(
    ("dit_model", "folder"),
    [
        ("seedvr2_ema_3b_fp16.safetensors", "configs_3b"),
        ("seedvr2_ema_3b-Q4_K_M.gguf", "configs_3b"),
        ("seedvr2_ema_7b-Q4_K_M.gguf", "configs_7b"),
        ("seedvr2_ema_7b_sharp-Q4_K_M.gguf", "configs_7b"),
        ("seedvr2_distill_6L_1.4B_sharp_fp16.safetensors", "configs_1_4b"),
    ],
)
def test_runner_config_follows_the_checkpoint_family(monkeypatch, dit_model, folder):
    _model_loader, debug = _vendor()
    from localsr.video_models.seedvr2.vendor.core import model_configuration

    loaded = []
    monkeypatch.setattr(
        model_configuration, "load_config", lambda path: loaded.append(path) or object()
    )
    monkeypatch.setattr(
        model_configuration,
        "VideoDiffusionInfer",
        lambda config, _debug: SimpleNamespace(config=config),
    )
    monkeypatch.setattr(model_configuration.OmegaConf, "set_readonly", lambda *args: None)
    model_configuration._create_new_runner(dit_model, "ema_vae_fp16.safetensors", "", debug)
    assert os.path.normpath(loaded[0]).split(os.sep)[-2] == folder


@pytest.mark.parametrize(
    "filename",
    ["seedvr2_ema_3b-Q8_0.gguf", "seedvr2_distill_6L_1.4B_sharp_fp16.safetensors"],
)
def test_bundle_without_model_id_finds_gguf_and_distilled_checkpoints(tmp_path, filename):
    (tmp_path / "ema_vae_fp16.safetensors").write_bytes(b"vae")
    (tmp_path / filename).write_bytes(b"dit")
    assert adapter._select_dit(tmp_path) == filename


def test_every_seedvr2_catalog_checkpoint_selects_the_config_of_its_size(monkeypatch):
    """The 7B GGUFs of the catalog build the 36-block 7B model, the 3B files the 3B one."""
    from localsr.core.model_catalog import VIDEO_MODEL_CATALOG

    _model_loader, debug = _vendor()
    from localsr.video_models.seedvr2.vendor.core import model_configuration

    loaded = []
    monkeypatch.setattr(
        model_configuration, "load_config", lambda path: loaded.append(path) or object()
    )
    monkeypatch.setattr(
        model_configuration,
        "VideoDiffusionInfer",
        lambda config, _debug: SimpleNamespace(config=config),
    )
    monkeypatch.setattr(model_configuration.OmegaConf, "set_readonly", lambda *args: None)
    chosen = {}
    for model in VIDEO_MODEL_CATALOG:
        if model.engine_kind != "seedvr2":
            continue
        dit = next(file.filename for file in model.files if file.role == "dit")
        model_configuration._create_new_runner(dit, "ema_vae_fp16.safetensors", "", debug)
        chosen[model.model_id] = os.path.normpath(loaded[-1]).split(os.sep)[-2]
    assert chosen == {
        "seedvr2_3b": "configs_3b",
        "seedvr2_3b_fp8": "configs_3b",
        "seedvr2_3b_q4": "configs_3b",
        "seedvr2_7b_q4": "configs_7b",
        "seedvr2_7b_sharp_q4": "configs_7b",
    }


def test_7b_config_builds_the_36_block_model_the_gguf_files_hold():
    _vendor()
    teacher = _meta_dit("configs_7b")
    assert len(teacher.blocks) == 36


def test_bundle_with_both_7b_gguf_files_does_not_guess_between_them(tmp_path):
    """The engine is given the catalog's file name; only an unnamed bundle falls back."""
    (tmp_path / "ema_vae_fp16.safetensors").write_bytes(b"vae")
    for filename in ("seedvr2_ema_7b-Q4_K_M.gguf", "seedvr2_ema_7b_sharp-Q4_K_M.gguf"):
        (tmp_path / filename).write_bytes(b"dit")
    assert adapter._select_dit(tmp_path) == "seedvr2_ema_7b-Q4_K_M.gguf"
