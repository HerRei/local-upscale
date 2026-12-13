"""Local, atomic conversion of the installed ImageSR Q8 GGUF for MLX."""

from __future__ import annotations

import errno
import fcntl
import json
import os
import tempfile
import threading
from collections.abc import Callable
from pathlib import Path

import gguf
import mlx.core as mx
import torch
from safetensors import safe_open

from localsr.core.disk_space import require_room

from .engine import GGUF_ARCHITECTURE, _empty_transformer, _expected_shapes
from .mlx_dit import GROUP_SIZE, quantize_linear
from .transformer import TransformerConfig, keeps_fp32

# Increase when packing, tensor types, or the rotation change.
CACHE_VERSION = 1
CONVERSION_CACHE_LIMIT = 512 * 2**20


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

    model = _empty_transformer(config)
    expected = _expected_shapes(model)
    if {entry.name for entry in reader.tensors} != expected.keys():
        raise ValueError("The GGUF tensor names do not match the ImageSR transformer.")

    q8 = gguf.GGMLQuantizationType.Q8_0
    quantized_count = 0
    weights: dict[str, mx.array] = {}
    for index, entry in enumerate(reader.tensors):
        _cancelled(cancel_event)
        if status is not None and index % 25 == 0:
            status(f"Converting Kandinsky ImageSR weights for MLX ({index}/{len(expected)})")
        name = entry.name
        if tuple(reversed(entry.shape)) != expected[name]:
            raise ValueError(f"The GGUF tensor {name!r} has the wrong shape.")
        if entry.tensor_type == q8:
            owner, _, param = name.rpartition(".")
            if param != "weight" or not isinstance(model.get_submodule(owner), torch.nn.Linear):
                raise ValueError(f"The GGUF tensor {name!r} is not a linear layer's weight.")
            converted = quantize_linear(owner, mx.array(gguf.dequantize(entry.data, q8)))
            mx.eval(*converted.values())
            weights.update(converted)
            quantized_count += 1
        elif entry.tensor_type in (gguf.GGMLQuantizationType.F16, gguf.GGMLQuantizationType.F32):
            dtype = mx.float32 if keeps_fp32(name) else mx.bfloat16
            if name.endswith(".visual_modulation_table"):
                dtype = mx.bfloat16
            plain = mx.array(entry.data).astype(dtype)
            mx.eval(plain)
            weights[name] = plain
        else:
            raise ValueError(f"The GGUF tensor {name!r} uses an unsupported type.")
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
