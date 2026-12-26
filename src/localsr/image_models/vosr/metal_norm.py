"""Metal inference kernels for VOSR VAE normalization (delegates to shared metal_kernels)."""

from __future__ import annotations

from localsr.core.metal_kernels import metal_rms_silu

__all__ = ["metal_rms_silu"]
