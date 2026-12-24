"""Local, atomic conversion of the installed ImageSR Q8 GGUF for MLX."""

from __future__ import annotations

import errno
import fcntl
import json
import math
import os
import tempfile
import threading
from collections.abc import Callable
from pathlib import Path

import gguf
import mlx.core as mx
import numpy as np
from safetensors import safe_open

from localsr.core.disk_space import require_room

from .mlx_dit import GROUP_SIZE, quantize_linear
from .transformer import TransformerConfig, keeps_fp32

GGUF_ARCHITECTURE = "kandinsky-imagesr"
# Increase when packing, tensor types, or the rotation change.
CACHE_VERSION = 1
CONVERSION_CACHE_LIMIT = 512 * 2**20
_Q8_BLOCK = 32
_Q8_BLOCK_BYTES = 2 + _Q8_BLOCK
_EVAL_BATCH = 8


def _fast_q8_convert_enabled() -> bool:
    return os.environ.get("LOCALSR_MLX_FAST_Q8_CONVERT", "1").strip() != "0"


def _expected_layout(config: TransformerConfig) -> tuple[dict[str, tuple[int, ...]], set[str]]:
    """Analytical tensor shapes & linear weight names matching KandinskyImageSRBakedTransformer,
    without importing Diffusers or instantiating PyTorch modules."""
    from .flash import FlashConfig

    if isinstance(config, FlashConfig):
        return _expected_flash_layout(config)
    patch_elems = math.prod(config.patch_size)
    n_t = len(config.baked_timesteps)
    dim = config.model_dim
    ff = config.ff_dim
    head = config.head_dim
    shapes: dict[str, tuple[int, ...]] = {
        "time_embed_table": (n_t, config.time_dim),
        "visual_embeddings.in_layer.weight": (dim, config.in_visual_dim * patch_elems),
        "visual_embeddings.in_layer.bias": (dim,),
        "out_layer.modulation.out_layer.weight": (2 * dim, config.time_dim),
        "out_layer.modulation.out_layer.bias": (2 * dim,),
        "out_layer.out_layer.weight": (config.out_visual_dim * patch_elems, dim),
        "out_layer.out_layer.bias": (config.out_visual_dim * patch_elems,),
    }
    linears: set[str] = {
        "visual_embeddings.in_layer.weight",
        "out_layer.modulation.out_layer.weight",
        "out_layer.out_layer.weight",
    }
    for idx in range(config.num_visual_blocks):
        p = f"visual_transformer_blocks.{idx}"
        shapes[f"{p}.visual_modulation_table"] = (n_t, 6 * dim)
        shapes[f"{p}.xattn_bias_table"] = (n_t, dim)
        for proj in ("to_query", "to_key", "to_value", "out_layer"):
            w = f"{p}.self_attention.{proj}.weight"
            shapes[w] = (dim, dim)
            shapes[f"{p}.self_attention.{proj}.bias"] = (dim,)
            linears.add(w)
        shapes[f"{p}.self_attention.query_norm.weight"] = (head,)
        shapes[f"{p}.self_attention.key_norm.weight"] = (head,)
        w_in = f"{p}.feed_forward.in_layer.weight"
        w_out = f"{p}.feed_forward.out_layer.weight"
        shapes[w_in] = (ff, dim)
        shapes[w_out] = (dim, ff)
        linears.add(w_in)
        linears.add(w_out)
    return shapes, linears


def _expected_flash_layout(config) -> tuple[dict[str, tuple[int, ...]], set[str]]:
    """The same for flash.KandinskyImageSRFlashTransformer: per-block widths and the bridge."""
    patch_elems = math.prod(config.patch_size)
    n_t = len(config.baked_timesteps)
    dim = config.model_dim
    head = config.head_dim
    shapes: dict[str, tuple[int, ...]] = {
        "time_embed_table": (n_t, config.time_dim),
        "visual_embeddings.in_layer.weight": (dim, config.in_visual_dim * patch_elems),
        "visual_embeddings.in_layer.bias": (dim,),
        "bridge.weight": (dim, dim),
        "bridge_bias": (dim,),
        "out_layer.modulation.out_layer.weight": (2 * dim, config.time_dim),
        "out_layer.modulation.out_layer.bias": (2 * dim,),
        "out_layer.out_layer.weight": (config.out_visual_dim * patch_elems, dim),
        "out_layer.out_layer.bias": (config.out_visual_dim * patch_elems,),
    }
    linears: set[str] = {
        "visual_embeddings.in_layer.weight",
        "bridge.weight",
        "out_layer.modulation.out_layer.weight",
        "out_layer.out_layer.weight",
    }
    for idx, (heads, width) in enumerate(config.layout):
        p = f"visual_transformer_blocks.{idx}"
        inner = heads * head
        shapes[f"{p}.visual_modulation_table"] = (n_t, 6 * dim)
        shapes[f"{p}.xattn_bias_table"] = (n_t, dim)
        for proj, shape in (("qkv", (3 * inner, dim)), ("out_layer", (dim, inner))):
            shapes[f"{p}.self_attention.{proj}.weight"] = shape
            shapes[f"{p}.self_attention.{proj}.bias"] = (shape[0],)
            linears.add(f"{p}.self_attention.{proj}.weight")
        shapes[f"{p}.self_attention.query_norm.weight"] = (head,)
        shapes[f"{p}.self_attention.key_norm.weight"] = (head,)
        shapes[f"{p}.feed_forward.in_layer.weight"] = (width, dim)
        shapes[f"{p}.feed_forward.out_layer.weight"] = (dim, width)
        linears.add(f"{p}.feed_forward.in_layer.weight")
        linears.add(f"{p}.feed_forward.out_layer.weight")
    return shapes, linears


def _dequantize_q8_mlx(raw_data, shape: tuple[int, ...]) -> mx.array:
    """Dequantize GGUF Q8_0 blocks directly on Apple Silicon GPU in float32 (exact gguf parity)."""
    raw = np.asarray(raw_data, dtype=np.uint8).reshape(-1, _Q8_BLOCK_BYTES)
    scales = mx.array(np.ascontiguousarray(raw[:, :2]).view(np.float16)).astype(mx.float32)
    quants = mx.array(np.ascontiguousarray(raw[:, 2:]).view(np.int8)).astype(mx.float32)
    return (quants * scales).reshape(shape)


def _fingerprint(source: Path) -> str:
    info = source.stat()
    return json.dumps(
        [CACHE_VERSION, info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns]
    )


def _matches(cache: Path, fingerprint: str) -> bool:
    from safetensors import SafetensorError

    try:
        with safe_open(cache, framework="np") as handle:
            saved = json.loads((handle.metadata() or {}).get("source", "null"))
        current = json.loads(fingerprint)
        # A reboot can renumber the mounted volume. The inode, size, and file
        # times still identify the source, and the version identifies the format.
        return isinstance(saved, list) and saved[:1] == current[:1] and saved[2:] == current[2:]
    except (OSError, SafetensorError, ValueError):
        return False


def _cancelled(cancel_event: threading.Event | None) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise InterruptedError("Cancelled while converting Kandinsky ImageSR weights.")


def _convert(
    source: Path,
    config: TransformerConfig,
    status: Callable[[str], None] | None,
    cancel_event: threading.Event | None,
) -> dict[str, mx.array]:
    reader = gguf.GGUFReader(str(source))
    architecture = reader.get_field("general.architecture")
    if architecture is None or architecture.contents() != GGUF_ARCHITECTURE:
        raise ValueError(f"{source.name} is not a Kandinsky ImageSR GGUF file.")

    expected, linear_weights = _expected_layout(config)
    if {entry.name for entry in reader.tensors} != expected.keys():
        raise ValueError("The GGUF tensor names do not match the ImageSR transformer.")

    q8 = gguf.GGMLQuantizationType.Q8_0
    fast_q8 = _fast_q8_convert_enabled()
    quantized_count = 0
    weights: dict[str, mx.array] = {}
    pending_eval: list[mx.array] = []
    for index, entry in enumerate(reader.tensors):
        _cancelled(cancel_event)
        if status is not None and index % 25 == 0:
            pct = int(100 * index / max(1, len(expected)))
            status(f"Preparing for this Mac (once) · {pct}%")
        name = entry.name
        shape = expected[name]
        if tuple(reversed(entry.shape)) != shape:
            raise ValueError(f"The GGUF tensor {name!r} has the wrong shape.")
        if entry.tensor_type == q8:
            if name not in linear_weights:
                raise ValueError(f"The GGUF tensor {name!r} is not a linear layer's weight.")
            owner = name.removesuffix(".weight")
            dequant = (
                _dequantize_q8_mlx(entry.data, shape)
                if fast_q8
                else mx.array(gguf.dequantize(entry.data, q8))
            )
            converted = quantize_linear(owner, dequant)
            weights.update(converted)
            quantized_count += 1
            if fast_q8:
                pending_eval.extend(converted.values())
                if quantized_count % _EVAL_BATCH == 0:
                    mx.eval(*pending_eval)
                    pending_eval.clear()
            else:
                mx.eval(*converted.values())
        elif entry.tensor_type in (gguf.GGMLQuantizationType.F16, gguf.GGMLQuantizationType.F32):
            dtype = mx.float32 if keeps_fp32(name) or name == "bridge_bias" else mx.bfloat16
            if name.endswith(".visual_modulation_table"):
                dtype = mx.bfloat16
            plain = mx.array(entry.data).astype(dtype)
            weights[name] = plain
            if fast_q8:
                pending_eval.append(plain)
            else:
                mx.eval(plain)
        else:
            raise ValueError(f"The GGUF tensor {name!r} uses an unsupported type.")
    if pending_eval:
        mx.eval(*pending_eval)
        pending_eval.clear()
    if not quantized_count:
        raise ValueError("The GGUF file has no Q8_0 weights to convert.")
    return weights


def prepare(
    source: Path,
    *,
    config: TransformerConfig,
    status: Callable[[str], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> Path:
    """Reuse or build the versioned cache beside the verified GGUF."""
    _cancelled(cancel_event)
    cache = source.with_suffix(".mlx-convrot-q8.safetensors")
    fingerprint = _fingerprint(source)
    if _matches(cache, fingerprint):
        return cache

    with cache.with_suffix(".lock").open("ab") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise OSError(
                errno.EBUSY, "Another job is converting Kandinsky ImageSR weights."
            ) from error
        fingerprint = _fingerprint(source)
        if _matches(cache, fingerprint):
            return cache
        # Q8_0 uses two scale bytes per group. MLX affine Q8 adds a second pair.
        require_room(
            [
                (
                    source.parent,
                    (source.stat().st_size * (GROUP_SIZE + 4)) // (GROUP_SIZE + 2) + 2**20,
                )
            ]
        )
        weights: dict[str, mx.array] = {}
        previous_limit = mx.set_cache_limit(CONVERSION_CACHE_LIMIT)
        if previous_limit < CONVERSION_CACHE_LIMIT:
            mx.set_cache_limit(previous_limit)
        try:
            weights = _convert(source, config, status, cancel_event)
            _cancelled(cancel_event)
            with tempfile.TemporaryDirectory(
                dir=source.parent, prefix=".kandinsky-mlx-"
            ) as temporary:
                path = Path(temporary) / cache.name
                mx.save_safetensors(str(path), weights, {"source": fingerprint})
                _cancelled(cancel_event)
                if _fingerprint(source) != fingerprint:
                    raise ValueError("The GGUF file changed during Kandinsky ImageSR conversion.")
                os.replace(path, cache)
        finally:
            weights.clear()
            mx.clear_cache()
            mx.set_cache_limit(previous_limit)
    return cache
