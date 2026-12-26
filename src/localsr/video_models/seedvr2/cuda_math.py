"""Reduced-precision NVIDIA linear GEMMs for SeedVR2's FP32 DiT."""

from contextlib import contextmanager

import torch


def _fp16_gemm_fp32(
    input: torch.Tensor, weight: torch.Tensor, bias: torch.Tensor | None
) -> torch.Tensor:
    matrix = input.reshape(-1, input.shape[-1])
    # Bound each activation row before casting. Residuals, norms, modulation,
    # and the result of the GEMM remain FP32.
    scale = (
        torch.maximum(matrix.amax(dim=1, keepdim=True), -matrix.amin(dim=1, keepdim=True))
        .div_(32752)
        .clamp_min_(1)
    )
    lhs = (matrix / scale).to(torch.float16)
    rhs = weight.to(torch.float16).t()
    result = torch.mm(lhs, rhs, out_dtype=torch.float32).mul_(scale)
    if bias is not None:
        result.add_(bias)
    return result.reshape(*input.shape[:-1], weight.shape[0])


def configure_fp16_linear_gemm(model: torch.nn.Module) -> None:
    from .vendor.optimization.gguf_ops import GGUFQuantizedLinear

    for layer in model.modules():
        if isinstance(layer, (torch.nn.Linear, GGUFQuantizedLinear)):

            def forward(value, linear=layer):
                weight = (
                    linear.dequantize_weight(value.device, torch.float16)
                    if isinstance(linear, GGUFQuantizedLinear)
                    else linear.weight
                )
                return _fp16_gemm_fp32(value, weight, linear.bias)

            layer.forward = forward


@contextmanager
def fp32_gemm_accumulation():
    matmul = torch.backends.cuda.matmul
    reduced_precision = matmul.allow_fp16_reduced_precision_reduction
    split_k = getattr(matmul, "allow_fp16_reduced_precision_reduction_split_k", None)
    previous_reduction = reduced_precision if split_k is None else (reduced_precision, split_k)
    accumulation = getattr(matmul, "allow_fp16_accumulation", None)
    try:
        matmul.allow_fp16_reduced_precision_reduction = (
            False if split_k is None else (False, split_k)
        )
        if accumulation is not None:
            matmul.allow_fp16_accumulation = False
        yield
    finally:
        if accumulation is not None:
            matmul.allow_fp16_accumulation = accumulation
        matmul.allow_fp16_reduced_precision_reduction = previous_reduction
