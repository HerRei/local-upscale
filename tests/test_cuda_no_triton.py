"""Exercise CUDA worker selection without requiring a CUDA GPU or Triton installation."""

from __future__ import annotations

import logging
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import torch
from torch.utils import _triton

import localsr
from localsr.core import cuda_tuning, triton_runtime
from localsr.image_models.kandinsky_sr.engine import maybe_compile_kandinsky_imagesr
from localsr.video_models.flashvsr.torch_flashvsr import rocm_attention, triton_attention
from localsr.video_models.rife.engine import RifeSynthesizer


@pytest.fixture(params=["missing", "installed", "no_gpu_backend"])
def runtime(request, monkeypatch, tmp_path):
    assert (
        Path(localsr.__file__).resolve().is_relative_to(Path(__file__).resolve().parents[1] / "src")
    )
    state = request.param
    monkeypatch.setattr(torch.version, "hip", None)
    monkeypatch.setattr(torch.cuda, "is_available", lambda: True)
    monkeypatch.setattr(torch.cuda, "current_device", lambda: 0)
    monkeypatch.setattr(torch.cuda, "get_device_name", lambda _device: "Other CUDA GPU")
    monkeypatch.setattr(torch.cuda, "get_device_capability", lambda _device=None: (8, 9))
    monkeypatch.setattr(
        torch.cuda, "get_device_properties", lambda _device: SimpleNamespace(major=8, minor=9)
    )
    monkeypatch.setattr(torch.cuda, "mem_get_info", lambda _device: (20 * 2**30, 24 * 2**30))
    monkeypatch.setattr(triton_runtime, "find_c_compiler", lambda **_kw: "/usr/bin/cc")
    monkeypatch.setattr(_triton, "has_triton", lambda: state == "installed")
    monkeypatch.setattr(_triton, "has_triton_package", lambda: state != "missing")
    monkeypatch.setattr(triton_attention, "_HAS_TRITON", state != "missing")
    if state == "missing":
        monkeypatch.setitem(sys.modules, "triton", None)
        with pytest.raises(ImportError):
            __import__("triton")
    else:
        monkeypatch.setattr(triton_runtime, "installed_triton_version", lambda: "3.7.1")
    monkeypatch.setenv("LOCALSR_TRITON_CACHE_ROOT", str(tmp_path))
    for name in (
        "FLASHVSR_ATTENTION",
        "FLASHVSR_ROCM_PRECISION",
        "LOCALSR_FLASHVSR_CUDA_FLEX",
        "LOCALSR_DISABLE_CUDA_TUNING",
        "LOCALSR_DISABLE_TRITON",
        "LOCALSR_DISABLE_COMPILE",
        "LOCALSR_TRITON_COMPILE",
        "LOCALSR_CUDA_FIXED_TILE_COMPILE",
    ):
        monkeypatch.delenv(name, raising=False)
    rocm_attention.reset_auto_backend_cache()
    yield state
    rocm_attention.reset_auto_backend_cache()


@pytest.mark.parametrize("override", ["", "auto", "flex", "flex_dynamic", "triton"])
def test_flashvsr_cuda_selection(runtime, override, monkeypatch, caplog):
    # Only substitute the GPU execution/trial itself. Exercise the actual selector.
    monkeypatch.setenv("FLASHVSR_ATTENTION", override)
    default_trial = Mock(return_value=True)
    auto_trial = Mock(return_value=True)
    monkeypatch.setattr(rocm_attention, "_run_flex_trial", default_trial)
    monkeypatch.setattr(rocm_attention, "_probe_attention_backend", auto_trial)
    with caplog.at_level("INFO", logger=rocm_attention.__name__):
        chosen, _ = rocm_attention.active_flashvsr_attention_backend(
            torch.device("cuda:0"), log_selection=True
        )
    assert f"FlashVSR CUDA sparse attention: {chosen} (" in caplog.text
    if runtime == "installed":
        assert chosen == ({"": "flex", "auto": "flex"}.get(override, override))
        assert default_trial.call_count == (override in {"", "auto"})
        assert auto_trial.call_count == 0
    else:
        assert (chosen, default_trial.call_count, auto_trial.call_count) == ("gather_bucket", 0, 0)
        reason = (
            "triton_not_installed" if runtime == "missing" else "triton_gpu_backend_unavailable"
        )
        assert reason in caplog.text


def test_flashvsr_turing_preserves_source_policy(runtime, monkeypatch):
    monkeypatch.setattr(torch.cuda, "get_device_capability", lambda _device=None: (7, 5))
    monkeypatch.setattr(
        torch.cuda, "get_device_properties", lambda _device: SimpleNamespace(major=7, minor=5)
    )
    trial = Mock(return_value=True)
    monkeypatch.setattr(rocm_attention, "_probe_attention_backend", trial)
    device = torch.device("cuda:0")
    expected_default = "gather" if runtime == "installed" else "gather_bucket"
    assert (
        rocm_attention.active_flashvsr_attention_backend(device, torch.float16)[0]
        == expected_default
    )
    monkeypatch.setenv("FLASHVSR_ATTENTION", "auto")
    expected_auto = expected_default
    assert (
        rocm_attention.active_flashvsr_attention_backend(device, torch.float16)[0] == expected_auto
    )
    assert trial.call_count == 0


def test_flashvsr_rocm_auto_unchanged(runtime, monkeypatch):
    monkeypatch.setattr(torch.version, "hip", "7.2")
    monkeypatch.setattr(
        torch.cuda,
        "get_device_properties",
        lambda _device: SimpleNamespace(major=9, minor=0, gcnArchName="gfx1200"),
    )
    trial = Mock(return_value=True)
    monkeypatch.setattr(rocm_attention, "_probe_attention_backend", trial)
    chosen, _ = rocm_attention.active_flashvsr_attention_backend(torch.device("cuda:0"))
    assert chosen == ("flex_dynamic" if runtime == "missing" else "triton")
    assert trial.call_count == 1


def test_imagesr_cuda_compile_selection(runtime, monkeypatch, tmp_path):
    module = torch.nn.Linear(4, 4)
    pipeline = SimpleNamespace(
        device=torch.device("cuda:0"), low_memory=None, transformer=module, _compiled_mode=None
    )
    compile_trial = Mock(
        return_value=triton_runtime.CompileOutcome(module, True, "compiled", "ok", False, 0.1)
    )
    monkeypatch.setattr(triton_runtime, "safe_compile_module", compile_trial)
    outcome = maybe_compile_kandinsky_imagesr(pipeline, tile_count=32, env={}, cache_root=tmp_path)
    if runtime == "installed":
        assert outcome.compiled and pipeline._compiled_mode == "regional"
        assert compile_trial.call_count == 1
    else:
        assert (outcome, pipeline._compiled_mode, compile_trial.call_count) == (None, None, 0)


@pytest.mark.parametrize("force", [False, True])
def test_rife_cuda_compile_selection(runtime, force, monkeypatch, tmp_path):
    module = torch.nn.Linear(4, 4)
    synth = RifeSynthesizer.__new__(RifeSynthesizer)
    synth.device = torch.device("cuda:0")
    synth.model = module
    synth.half = False
    synth._compile_disabled = synth._compile_attempted = False
    synth._compiled_model = None
    synth._expected_frames = 100_000
    synth._compile_env = {"LOCALSR_RIFE_COMPILE": "default"} if force else {}
    synth._compile_cache_root = tmp_path
    compile_trial = Mock(
        return_value=triton_runtime.CompileOutcome(module, True, "compiled", "ok", False, 0.1)
    )
    monkeypatch.setattr(triton_runtime, "safe_compile_module", compile_trial)
    outcome = synth.maybe_compile_for_shape((64, 64), False, 1.0)
    if runtime == "installed" and force:
        assert outcome.compiled and synth._compiled_model is module
        assert compile_trial.call_count == 1
    else:
        assert (outcome, synth._compiled_model, compile_trial.call_count) == (None, None, 0)


def test_fixed_tile_cuda_compile_selection(runtime, monkeypatch):
    device = torch.device("cuda:0")
    module = torch.nn.Linear(4, 4)
    compiled = Mock(return_value=module)
    monkeypatch.setattr(torch, "compile", compiled)
    # Released default is eager for all runtime states.
    kwargs = dict(device=device, fixed_shape=True, expected_calls=32)
    assert cuda_tuning.select_cuda_compile_mode("ESRGAN", **kwargs) is None
    monkeypatch.setenv(cuda_tuning.FIXED_TILE_COMPILE_SWITCH, "default")
    mode = cuda_tuning.select_cuda_compile_mode("ESRGAN", **kwargs)
    _, used = cuda_tuning.safe_compile_fixed_tile(module, mode="default", **kwargs)
    if runtime == "installed":
        assert (mode, used, compiled.call_count) == ("default", True, 1)
    else:
        assert (mode, used, compiled.call_count) == (None, False, 0)


def test_cuda_path_diagnostic_reaches_worker_stderr(capsys):
    # The frozen worker has no configured INFO handler. It must still emit the path.
    logger = logging.Logger("test.cuda.path", level=logging.WARNING)
    triton_runtime.log_cuda_path(logger, "CUDA compile: %s (%s)", "eager", "triton_not_installed")
    assert capsys.readouterr().err == "CUDA compile: eager (triton_not_installed)\n"


def test_flashvsr_l4_unset_uses_same_direct_probe_as_auto(runtime, monkeypatch):
    monkeypatch.setattr(rocm_attention.sys, "platform", "linux")
    monkeypatch.setattr(torch.cuda, "get_device_name", lambda _device: "NVIDIA L4")
    monkeypatch.setattr(rocm_attention, "_run_flex_trial", Mock(return_value=True))
    trial = Mock(return_value=True)
    monkeypatch.setattr(rocm_attention, "_probe_attention_backend", trial)
    device = torch.device("cuda:0")
    default = rocm_attention.active_flashvsr_attention_backend(device)[0]
    monkeypatch.setenv("FLASHVSR_ATTENTION", "auto")
    explicit = rocm_attention.active_flashvsr_attention_backend(device)[0]
    assert default == explicit == ("triton" if runtime == "installed" else "gather_bucket")


def test_flashvsr_packaged_aot_is_trial_gated_independently_of_triton(runtime, monkeypatch):
    monkeypatch.setenv("FLASHVSR_ATTENTION", "aot")
    trial = Mock(return_value=True)
    monkeypatch.setattr(rocm_attention, "_probe_attention_backend", trial)
    device = torch.device("cuda:0")
    assert rocm_attention.active_flashvsr_attention_backend(device)[0] == "aot"
    trial.assert_called_once_with("aot", device, torch.bfloat16)


def test_flashvsr_packaged_aot_failed_probe_falls_back(runtime, monkeypatch):
    monkeypatch.setenv("FLASHVSR_ATTENTION", "aot")
    trial = Mock(side_effect=RuntimeError("missing cubin"))
    monkeypatch.setattr(rocm_attention, "_probe_attention_backend", trial)
    device = torch.device("cuda:0")
    assert rocm_attention.active_flashvsr_attention_backend(device)[0] == "gather_bucket"
    assert rocm_attention.active_flashvsr_attention_backend(device)[0] == "gather_bucket"
    trial.assert_called_once()
