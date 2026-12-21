"""Explicitly opt in to direct FP16 VAE on a capable GPU."""

import os
from functools import lru_cache

import torch
from torch.nn import functional as F

FP16_VAE_ENV = "LSR_SEEDVR2_VAE_FP16"


@lru_cache(maxsize=16)
def _probe_fp16(device: torch.device) -> bool:
    try:
        with torch.inference_mode():
            sample = torch.ones((1, 8, 5, 8, 8), device=device, dtype=torch.float16)
            kernel = torch.ones((8, 8, 3, 3, 3), device=device, dtype=torch.float16)
            result = F.group_norm(F.conv3d(sample, kernel, padding=1), 4)
            q = sample.reshape(1, 1, -1, 8)
            attention = F.scaled_dot_product_attention(q, q, q)
            return (
                result.dtype == attention.dtype == torch.float16
                and bool(torch.isfinite(result).all())
                and bool(torch.isfinite(attention).all())
            )
    except (RuntimeError, NotImplementedError):
        return False


def use_fp16_vae(device: torch.device) -> bool:
    return os.getenv(FP16_VAE_ENV) == "1" and device.type in ("cuda", "mps") and _probe_fp16(device)
