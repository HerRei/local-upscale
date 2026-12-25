"""Engine paths that would reach a rocBLAS level-1/2 call on the GPU.

The ROCm torch wheel's librocblas has no gfx906 code for its level-1/2 kernels (gemv, dot): on a
Radeon VII such a call ends the engine with SIGSEGV, also with the gfx906 Tensile library the
Linux ROCm engine ships (that library holds only the level-3 GEMM kernels). torch reaches those
kernels through aten mv, dot, vdot and addmv, and ``matmul`` with a vector as its second operand
becomes one of them (under inference mode the dispatcher shows that ``matmul`` itself). These tests
record the aten ops a GPU path dispatches (on the CPU, which runs the same ops) and fail on any of
them.
"""

import numpy as np
import pytest
import torch
from torch.utils._python_dispatch import TorchDispatchMode

from localsr.core import sdr_to_hdr as s

LEVEL_1_2 = frozenset({"mv", "dot", "vdot", "addmv"})


class _Ops(TorchDispatchMode):
    def __init__(self):
        super().__init__()
        self.names: set[str] = set()

    def __torch_dispatch__(self, func, types, args=(), kwargs=None):
        name = func.overloadpacket.__name__
        if name == "matmul" and getattr(args[1], "ndim", 2) == 1:
            name = "mv"
        self.names.add(name)
        return func(*args, **(kwargs or {}))


def level_1_2_ops(run) -> set[str]:
    with _Ops() as ops:
        run()
    return ops.names & LEVEL_1_2


def frame(dtype):
    rng = np.random.default_rng(0)
    top = 255 if dtype == np.uint8 else 65535
    return rng.integers(0, top + 1, (12, 20, 3)).astype(dtype)


@pytest.mark.parametrize("transfer", ["pq", "hlg"])
@pytest.mark.parametrize("dtype", [np.uint8, np.uint16])
def test_sdr_to_hdr_makes_no_level_1_2_blas_call(transfer, dtype):
    converter = s.SdrToHdr(transfer=transfer, strength=0.5, device="cpu")
    assert level_1_2_ops(lambda: converter(frame(dtype))) == set()


def test_hlg_inverse_eotf_with_its_own_weights_makes_no_level_1_2_blas_call():
    light = torch.rand(4, 5, 3, dtype=torch.float32) * 1000
    assert level_1_2_ops(lambda: s.hlg_inverse_eotf(light)) == set()


@pytest.mark.parametrize("shape", [(3,), (4, 5, 3)])
def test_hlg_luminance_is_the_bt2020_weighted_sum(shape):
    light = torch.rand(*shape, dtype=torch.float64) * 1000
    weights = torch.tensor(s.BT2020_LUMINANCE, dtype=torch.float64)
    expected = (light * weights).sum(-1)
    torch.testing.assert_close(s.bt2020_luminance(light, weights), expected)
    torch.testing.assert_close(s.bt2020_luminance(light), expected)


def test_ddcolor_bakes_its_spectral_norms_on_the_cpu_and_runs_without_level_1_2_blas():
    """spectral_norm runs mv and dot on every forward (also in eval) and when it is removed, so
    DDColor folds it into plain weights at load, on the CPU model the checkpoint is copied into.
    Measured on the VII (lane 514): the colourise job completes; spectral_norm on the GPU dies."""
    from test_ddcolor import _small_ddcolor

    from localsr.image_models.ddcolor import load_ddcolor_descriptor

    descriptor = load_ddcolor_descriptor(_small_ddcolor().state_dict(), input_size=(64, 64))
    assert {p.device.type for p in descriptor.model.parameters()} == {"cpu"}
    x = torch.rand(1, 3, 64, 64)
    with torch.no_grad():
        assert level_1_2_ops(lambda: descriptor(x)) == set()
