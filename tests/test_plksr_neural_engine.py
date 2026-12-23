import copy
from types import SimpleNamespace

import pytest
import spandrel
import torch
from spandrel.architectures.PLKSR import RealPLKSR

from localsr.core import coreml_runtime
from localsr.core.coreml_runtime import CORE_ML_GPU, NEURAL_ENGINE
from localsr.core.plksr_neural_engine import (
    NEURAL_ENGINE_MAX_KERNEL,
    RepeatAsConv,
    SplitLargeKernel,
    prepare_for_neural_engine,
)


def _network(**kwargs):
    torch.manual_seed(0)
    options = dict(dim=16, n_blocks=2, upscaling_factor=2, kernel_size=17, split_ratio=0.25)
    options.update(kwargs)
    network = RealPLKSR(**options).eval()
    # trunc_normal_(std=0.02) leaves the large kernel almost silent; make it matter.
    with torch.no_grad():
        for module in network.modules():
            if type(module).__name__ == "PLKConv2d":
                module.conv.weight.normal_(0, 0.05)
    return network


@pytest.mark.parametrize("kernel", [15, 17, 21])
@pytest.mark.parametrize("shape", [(40, 40), (37, 53)])
def test_split_large_kernel_matches_the_original_convolution(kernel, shape):
    torch.manual_seed(1)
    conv = torch.nn.Conv2d(4, 4, kernel, 1, kernel // 2).eval()
    split = SplitLargeKernel(conv, 4).eval()
    x = torch.randn(1, 10, *shape)
    with torch.no_grad():
        expected = torch.cat([conv(x[:, :4]), x[:, 4:]], dim=1)
        assert torch.allclose(split(x), expected, atol=1e-5)
    assert max(split.conv.kernel_size) <= NEURAL_ENGINE_MAX_KERNEL


def test_repeat_as_conv_matches_repeat_interleave():
    x = torch.randn(1, 3, 9, 7)
    assert torch.equal(RepeatAsConv(3, 4)(x), torch.repeat_interleave(x, 4, dim=1))


@pytest.mark.parametrize("dysample", [False, True])
def test_rewritten_realplksr_gives_the_same_image(dysample):
    network = _network(dysample=dysample)
    rewritten = copy.deepcopy(network)
    assert prepare_for_neural_engine(rewritten)
    kernels = [m.kernel_size[0] for m in rewritten.modules() if isinstance(m, torch.nn.Conv2d)]
    assert max(kernels) <= NEURAL_ENGINE_MAX_KERNEL
    x = torch.rand(1, 3, 36, 44)
    with torch.no_grad():
        assert torch.allclose(rewritten(x.clone()), network(x.clone()), atol=1e-5)


def test_kernels_the_neural_engine_takes_are_left_alone():
    network = _network(kernel_size=13)
    assert not prepare_for_neural_engine(network)
    assert all(type(m).__name__ != "SplitLargeKernel" for m in network.modules())


def test_realplksr_tries_the_neural_engine_first():
    assert coreml_runtime.COMPUTE_UNITS["PLKSR"] == (NEURAL_ENGINE, CORE_ML_GPU)


def test_realplksr_programs_from_the_old_recipe_are_not_reused(tmp_path, monkeypatch):
    monkeypatch.setitem(
        __import__("sys").modules, "coremltools", SimpleNamespace(__version__="9.0")
    )
    plksr = coreml_runtime._Program(tmp_path, "PLKSR", "abc", (288, 288))
    span = coreml_runtime._Program(tmp_path, "SPAN", "abc", (288, 288))
    assert plksr.directory.name == "PLKSR-abc-288x288-r2-ct9.0"
    assert span.directory.name == f"SPAN-abc-288x288-r{coreml_runtime.RECIPE_VERSION}-ct9.0"
    # The stale 17x17 program shares the prefix, so _prune removes it on the next conversion.
    stale = tmp_path / "PLKSR-abc-288x288-r1-ct9.0"
    stale.mkdir()
    plksr._prune()
    assert not stale.exists()


def test_conversion_traces_the_rewritten_network(monkeypatch):
    network = _network()
    descriptor = spandrel.ModelLoader().load_from_state_dict(network.state_dict()).eval()
    image = coreml_runtime._CoreMLImage(descriptor, (NEURAL_ENGINE,), "convert-check")
    traced = {}

    class Program:
        shape = (32, 32)

        def ensure_compiled(self, source, channels):
            traced["source"] = source

    image._bounded = lambda unit, work, on_late=None: work()
    image._convert({"program": Program()}, NEURAL_ENGINE)
    source = traced["source"]
    assert any(type(m).__name__ == "SplitLargeKernel" for m in source.modules())
    # The live PyTorch fallback (the gate's reference) keeps the original 17x17 kernels.
    assert all(type(m).__name__ != "SplitLargeKernel" for m in image.fallback.modules())
    x = torch.rand(1, 3, 32, 32)
    with torch.no_grad():
        assert torch.allclose(source(x.clone()), network(x.clone()), atol=1e-5)


def test_background_conversion_traces_the_rewritten_network(tmp_path, monkeypatch):
    network = _network()
    descriptor = spandrel.ModelLoader().load_from_state_dict(network.state_dict()).eval()
    image = coreml_runtime._CoreMLImage(descriptor, (NEURAL_ENGINE,), "bg-convert-check")
    traced = {}

    class Program:
        compiled = tmp_path / "model.mlmodelc"

        def verdict(self, unit):
            return None

        def compile_in_child(self, source, channels):
            traced["source"] = source

        def clear_timeouts(self, units):
            pass

    monkeypatch.setattr(coreml_runtime, "busy_slot", lambda slot: False)
    monkeypatch.setattr(coreml_runtime, "_load_compiled", lambda path, unit: object())
    monkeypatch.setattr(coreml_runtime, "start_in_background", lambda slot, work: (work(), True)[1])
    assert image._compile_aside(Program(), (32, 32), [NEURAL_ENGINE])
    source = traced["source"]
    assert any(type(m).__name__ == "SplitLargeKernel" for m in source.modules())
    # The live PyTorch fallback (the gate's reference) keeps the original 17x17 kernels.
    assert all(type(m).__name__ != "SplitLargeKernel" for m in image.fallback.modules())
    x = torch.rand(1, 3, 32, 32)
    with torch.no_grad():
        assert torch.allclose(source(x.clone()), network(x.clone()), atol=1e-5)
