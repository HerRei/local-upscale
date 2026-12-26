"""Kandinsky 5.0 Image Lite SFT (I2I) prompt-editing engine.

Runs in a disposable child process under ``localsr.worker.edit_guard`` using two phases
(text encoders -> free -> INT8 DiT + FLUX.1-schnell VAE) and a host-RAM-safe pread
streaming safetensors loader, with no ``transformers`` or ``accelerate`` dependency.
"""

from __future__ import annotations

from .engine import (
    resolve_i2i_flash_attention,
    rocm_arch_supports_aotriton,
    run_two_phase_edit,
    should_tile_vae_after_release,
)
from .pread_loader import (
    PreadSafetensorsReader,
    Q8Linear,
    quantize_linear_q8,
    should_quantize_dit_linear,
)

__all__ = [
    "PreadSafetensorsReader",
    "Q8Linear",
    "quantize_linear_q8",
    "resolve_i2i_flash_attention",
    "rocm_arch_supports_aotriton",
    "run_two_phase_edit",
    "should_quantize_dit_linear",
    "should_tile_vae_after_release",
]
