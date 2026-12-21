"""Local, atomic, versioned MLX safetensors cache for FlashVSR v1.1 Tiny.

FlashVSR's published bundle ships PyTorch checkpoints (``diffusion_pytorch_model_streaming_dmd.safetensors``,
``LQ_proj_in.ckpt``, ``TCDecoder.ckpt``) in PyTorch OIHW/OITWH tensor layouts. Converting them to
MLX OHWI/OTHWI + bfloat16 (float16 for the decoder) on every cold start costs several seconds of CPU/GPU work.

This module converts the bundle once (right after download or on first use), stores it beside the
bundle with a version + source-file fingerprint, and lets subsequent cold starts load directly
with ``mx.load`` without re-converting.
"""

from __future__ import annotations

import errno
import json
import os
import tempfile
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from localsr.core.disk_space import require_room

# Increase when layout conversion, target dtype, or key naming change.
CACHE_VERSION = 2
CACHE_FILENAME = ".flashvsr-v1_1-mlx-bf16.safetensors"
CACHE_LOCK_FILENAME = ".flashvsr-v1_1-mlx-bf16.lock"
CONVERSION_CACHE_LIMIT = 512 * 2**20

_SOURCE_FILES = (
    "diffusion_pytorch_model_streaming_dmd.safetensors",
    "LQ_proj_in.ckpt",
    "TCDecoder.ckpt",
)


def cache_enabled() -> bool:
    return os.environ.get("LOCALSR_FLASHVSR_MLX_CACHE", "1").strip() != "0"


def cache_path_for(bundle_dir: str | os.PathLike) -> Path:
    return Path(bundle_dir) / CACHE_FILENAME


def _fingerprint(bundle_dir: Path) -> str:
    entries: list[list[int | str]] = []
    for name in _SOURCE_FILES:
        info = (bundle_dir / name).stat()
        entries.append([name, info.st_size, info.st_mtime_ns])
    return json.dumps([CACHE_VERSION, entries])


def is_cache_valid(bundle_dir: str | os.PathLike) -> bool:
    """True when a versioned, fingerprint-matching MLX cache exists for ``bundle_dir``."""
    root = Path(bundle_dir)
    cache = cache_path_for(root)
    if not cache.is_file():
        return False
    try:
        expected = _fingerprint(root)
    except OSError:
        return False
    try:
        from safetensors import SafetensorError, safe_open

        with safe_open(cache, framework="np") as handle:
            saved = (handle.metadata() or {}).get("source", "")
        return saved == expected
    except (ImportError, OSError, SafetensorError, ValueError):
        return False


def _cancelled(cancel_event: threading.Event | None) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise InterruptedError("Cancelled while preparing FlashVSR weights for MLX.")


def _acquire_lock(lock_fh) -> None:
    try:
        import fcntl
    except ImportError:
        return
    try:
        fcntl.flock(lock_fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError as error:
        raise OSError(errno.EBUSY, "Another job is preparing FlashVSR weights for MLX.") from error


def prepare_bundle(
    bundle_dir: str | os.PathLike,
    *,
    dtype: str = "bfloat16",
    status: Callable[[str], None] | None = None,
    cancel_event: threading.Event | None = None,
    dit_config: dict[str, Any] | None = None,
) -> Path:
    """Reuse or build the versioned MLX safetensors cache inside ``bundle_dir``."""
    import mlx.core as mx
    from mlx.utils import tree_flatten

    from .mlx_flashvsr.convert import (
        load_checkpoint_state_dict,
        load_torch_state_dict,
        resolve_dtype,
    )
    from .mlx_flashvsr.dit import WAN_1_3B_CONFIG
    from .mlx_flashvsr.lq_proj import Causal_LQ4x_Proj
    from .mlx_flashvsr.model import WanModel
    from .mlx_flashvsr.tcdecoder import build_tcdecoder, decoder_dtype

    _cancelled(cancel_event)
    root = Path(bundle_dir)
    cache = cache_path_for(root)
    if is_cache_valid(root):
        return cache

    for name in _SOURCE_FILES:
        if not (root / name).is_file():
            raise FileNotFoundError(f"Missing FlashVSR bundle file: {root / name}")

    with (root / CACHE_LOCK_FILENAME).open("ab") as lock:
        _acquire_lock(lock)
        if is_cache_valid(root):
            return cache
        fingerprint = _fingerprint(root)
        # Converted BF16 MLX weights are ~0.5x FP32 inputs; reserve ~0.7x total source bytes + margin.
        src_bytes = sum((root / name).stat().st_size for name in _SOURCE_FILES)
        require_room([(root, int(src_bytes * 0.75) + 64 * 2**20)])

        target = resolve_dtype(dtype)
        cfg = dict(WAN_1_3B_CONFIG if dit_config is None else dit_config)
        previous_limit = mx.set_cache_limit(CONVERSION_CACHE_LIMIT)
        if previous_limit < CONVERSION_CACHE_LIMIT:
            mx.set_cache_limit(previous_limit)
        weights: dict[str, mx.array] = {}
        try:
            if status is not None:
                status("Preparing for this Mac (once) · 10%")
            _cancelled(cancel_event)
            dit = WanModel(**cfg)
            load_torch_state_dict(
                dit, root / _SOURCE_FILES[0], dtype=target, strict=dit_config is None
            )
            for k, v in tree_flatten(dit.parameters()):
                weights[f"dit.{k}"] = v
            del dit
            mx.clear_cache()

            if status is not None:
                status("Preparing for this Mac (once) · 65%")
            _cancelled(cancel_event)
            lq_proj = Causal_LQ4x_Proj(in_dim=3, out_dim=cfg["dim"], layer_num=1)
            load_torch_state_dict(lq_proj, root / _SOURCE_FILES[1], dtype=target, strict=True)
            for k, v in tree_flatten(lq_proj.parameters()):
                weights[f"lq.{k}"] = v
            del lq_proj
            mx.clear_cache()

            if status is not None:
                status("Preparing for this Mac (once) · 85%")
            _cancelled(cancel_event)
            tcd_dtype = decoder_dtype(target)
            tcdecoder = build_tcdecoder(
                new_channels=(512, 256, 128, 128),
                dtype=tcd_dtype,
                new_latent_channels=16 + 768,
            )
            tcd_sd = load_checkpoint_state_dict(root / _SOURCE_FILES[2])
            tcd_sd = tcdecoder.patch_tgrow_layers(tcd_sd)
            load_torch_state_dict(tcdecoder, tcd_sd, dtype=tcd_dtype, strict=False)
            del tcd_sd
            for k, v in tree_flatten(tcdecoder.parameters()):
                weights[f"tcd.{k}"] = v
            del tcdecoder
            mx.clear_cache()

            _cancelled(cancel_event)
            if status is not None:
                status("Preparing for this Mac (once) · 95%")
            with tempfile.TemporaryDirectory(dir=root, prefix=".flashvsr-mlx-") as temporary:
                tmp_path = Path(temporary) / cache.name
                mx.save_safetensors(str(tmp_path), weights, {"source": fingerprint})
                _cancelled(cancel_event)
                if _fingerprint(root) != fingerprint:
                    raise ValueError("FlashVSR bundle files changed during MLX preparation.")
                os.replace(tmp_path, cache)
        finally:
            weights.clear()
            mx.clear_cache()
            mx.set_cache_limit(previous_limit)
    return cache


def load_cached_into_modules(
    bundle_dir: str | os.PathLike,
    dit: Any,
    lq_proj: Any,
    tcdecoder: Any,
) -> bool:
    """Populate ``dit``, ``lq_proj``, and ``tcdecoder`` from the cached MLX safetensors file.

    Returns True when loaded from cache, False if the cache is absent or stale.
    """
    if not cache_enabled() or not is_cache_valid(bundle_dir):
        return False
    import mlx.core as mx
    from mlx.utils import tree_unflatten

    loaded = mx.load(str(cache_path_for(bundle_dir)))
    if not isinstance(loaded, dict):
        return False
    dit_items = [(k[4:], v) for k, v in loaded.items() if k.startswith("dit.")]
    lq_items = [(k[3:], v) for k, v in loaded.items() if k.startswith("lq.")]
    tcd_items = [(k[4:], v) for k, v in loaded.items() if k.startswith("tcd.")]
    if not dit_items or not lq_items or not tcd_items:
        return False
    dit.update(tree_unflatten(dit_items))
    lq_proj.update(tree_unflatten(lq_items))
    tcdecoder.update(tree_unflatten(tcd_items))
    return True
