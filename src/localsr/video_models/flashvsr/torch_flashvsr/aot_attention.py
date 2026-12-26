"""Load our precompiled FlashVSR sparse kernel with the installed NVIDIA driver.

Only application cubins and their launch metadata are bundled. No Triton,
CUDA compiler, launcher compiler or external Python environment is needed.
"""

from __future__ import annotations

import hashlib
import json
from functools import lru_cache
from pathlib import Path

import torch

ASSET_DIR = Path(__file__).with_name("aot")
WARPS = 8
BLOCK_M = 128
BLOCK_N = 64


def asset_stem(arch: int, dtype: str, head_dim: int, tail: bool) -> str:
    return f"sm{arch}-{dtype}-d{head_dim}-tail{int(tail)}"


@lru_cache(maxsize=32)
def _load_kernel(device_index: int, stem: str):
    from torch.cuda._utils import _cuda_load_module

    binary = (ASSET_DIR / f"{stem}.cubin").read_bytes()
    metadata = json.loads((ASSET_DIR / f"{stem}.json").read_text(encoding="utf-8"))
    if metadata["sha256"] != hashlib.sha256(binary).hexdigest():
        raise RuntimeError("FlashVSR AOT kernel checksum mismatch")
    if metadata["abi"] != 1 or metadata["warps"] != WARPS:
        raise RuntimeError("FlashVSR AOT kernel ABI mismatch")
    with torch.cuda.device(device_index):
        kernel = _cuda_load_module(binary, [metadata["name"]])[metadata["name"]]
        kernel.set_shared_memory_config(metadata["shared"])
    return kernel, metadata["shared"]


def launch(q, k, v, counts, columns, out, *, sk_len: int) -> None:
    """Launch the exact same kernel on the current Torch stream and device."""
    if not q.is_cuda or torch.version.hip:
        raise RuntimeError("FlashVSR AOT attention requires NVIDIA CUDA")
    dtype = {torch.float16: "fp16", torch.bfloat16: "bf16"}[q.dtype]
    major, minor = torch.cuda.get_device_capability(q.device)
    n_q, n_k = q.shape[1], k.shape[1]
    stem = asset_stem(10 * major + minor, dtype, q.shape[-1], sk_len % 128 != 0)
    with torch.cuda.device(q.device):
        kernel, shared = _load_kernel(q.device.index, stem)
        # Triton AOT specifies two trailing scratch pointers. The build rejects
        # kernels needing scratch space, so these zero-size tensors pass NULL.
        null = q.new_empty(0)
        kernel(
            grid=(q.shape[0] * n_q, 1, 1),
            block=(32 * WARPS, 1, 1),
            args=[
                q,
                k,
                v,
                counts,
                columns,
                out,
                q.stride(0),
                k.stride(0),
                v.stride(0),
                out.stride(0),
                n_q,
                sk_len,
                n_q,
                n_k,
                null,
                null,
            ],
            shared_mem=shared,
            stream=torch.cuda.current_stream(q.device),
        )
