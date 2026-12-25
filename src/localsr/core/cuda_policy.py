"""NVIDIA capability limits and candidates for measured CUDA dispatch.

These are hardware candidates. A product Auto choice still needs a per-model
quality and speed verdict. In particular FP8 storage and FP8 GEMM are separate,
and upstream Triton 3.3+ (PyTorch 2.15 / CUDA 13.2 pins Triton 3.9) requires sm_80+.
"""

from dataclasses import dataclass

Capability = tuple[int, int]

TRITON_MIN_CUDA_CAPABILITY: Capability = (8, 0)


@dataclass(frozen=True)
class CudaPolicy:
    precision: tuple[str, ...]
    attention: tuple[str, ...]
    compile_modes: tuple[str, ...] = ()
    quantized_matmul: tuple[str, ...] = ("eager-dequant",)
    fp16_arithmetic: str = "ordinary"
    cuda_graphs: bool = True
    triton_supported: bool = False
    wheel_cuda_min: str = "cu126"
    convolution_layouts: tuple[str, ...] = ("contiguous", "channels_last")
    allocator_candidates: tuple[str, ...] = ("default", "expandable_segments", "uncached")
    tile_buckets: tuple[int, ...] = (128, 192, 256, 384, 512)
    transfer_stream_counts: tuple[int, ...] = (1, 2, 3)

    def compilation(self, *, triton: bool) -> tuple[str, ...]:
        if triton and self.triton_supported and self.compile_modes:
            return ("eager", *self.compile_modes)
        return ("eager",)


_FALLBACK = CudaPolicy(
    ("fp32",),
    ("auto", "math"),
    cuda_graphs=False,
    triton_supported=False,
    convolution_layouts=("contiguous",),
    allocator_candidates=("default",),
    tile_buckets=(128,),
    transfer_stream_counts=(1,),
)
_EFFICIENT = ("auto", "efficient", "math")
_FUSED = ("auto", "flash", "efficient", "cudnn", "math")
_COMPILE = ("default", "regional", "reduce-overhead", "max-autotune-no-cudagraphs")
_MODERN = ("fp32", "tf32", "fp16", "bf16")
_BASE_QUANT = ("eager-dequant", "compiled-dequant")
_FP8 = (*_BASE_QUANT, "fp8-weight", "fp8-scaled-mm")
_BLACKWELL = CudaPolicy(
    (*_MODERN, "fp8", "nvfp4"),
    _FUSED,
    _COMPILE,
    (*_FP8, "nvfp4-scaled-mm"),
    fp16_arithmetic="tensor",
    triton_supported=True,
    wheel_cuda_min="cu130",
)
CUDA_POLICIES = {
    (6, 0): CudaPolicy(("fp32", "fp16"), _EFFICIENT, fp16_arithmetic="packed"),
    (6, 1): CudaPolicy(("fp32", "fp16"), _EFFICIENT, fp16_arithmetic="limited"),
    (7, 0): CudaPolicy(("fp32", "fp16"), _EFFICIENT, fp16_arithmetic="tensor"),
    (7, 5): CudaPolicy(("fp32", "fp16"), _EFFICIENT, fp16_arithmetic="sku-dependent"),
    (8, 0): CudaPolicy(_MODERN, _FUSED, _COMPILE, _BASE_QUANT, "tensor", triton_supported=True),
    (8, 6): CudaPolicy(_MODERN, _FUSED, _COMPILE, _BASE_QUANT, "tensor", triton_supported=True),
    (8, 9): CudaPolicy((*_MODERN, "fp8"), _FUSED, _COMPILE, _FP8, "tensor", triton_supported=True),
    (9, 0): CudaPolicy((*_MODERN, "fp8"), _FUSED, _COMPILE, _FP8, "tensor", triton_supported=True),
    (10, 0): _BLACKWELL,
    (12, 0): _BLACKWELL,
}


def cuda_policy(capability: Capability) -> CudaPolicy:
    return CUDA_POLICIES.get(capability, _FALLBACK)


def fp16_is_fast(capability: Capability) -> bool:
    """Whether FP16 arithmetic on this NVIDIA card is at least as fast as FP32.

    Pascal GP10x (sm_61: GeForce GTX 10xx, Titan X/Xp, Quadro P, Tesla P4/P40) runs FP16 at
    1/64 of its FP32 rate, and Maxwell before sm_53 has no FP16 arithmetic; those cards run
    FP32. GP100 (sm_60, Tesla P100) runs FP16 at twice its FP32 rate and Volta (sm_70) on
    tensor cores. NVIDIA CUDA C++ Programming Guide, "Arithmetic Instructions" throughput table.
    """
    return tuple(capability) >= (5, 3) and tuple(capability) != (6, 1)
