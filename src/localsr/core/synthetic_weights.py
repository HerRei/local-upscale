"""Deterministic stand-in weights for timing a network without its checkpoint.

The benchmark times fixed networks (and, unscored, every architecture LocalSR ships) with
weights made here instead of downloaded ones: the compute of a convolution or attention layer
does not depend on the values in it. The values are a pure function of the tensor name, its
size and two numbers per tensor (``scale`` and ``offset``), so every computer makes the same
bytes:

- SplitMix64 (a counter-based generator; no NumPy or PyTorch random stream) gives 64 bits per
  element; its top 24 bits become an integer ``k`` in [-2**23, 2**23), and ``u = k * 2**-23``
  is exact in float64 and float32.
- ``value = float32(offset + scale * u)``: one float64 multiply, one float64 add and one cast,
  each rounded to nearest by IEEE 754, so x86, ARM, NumPy and PyTorch builds agree bit for bit.

``content_digest`` hashes names, shapes and raw little-endian float32 bytes, so it does not
depend on how a file was written.
"""

from __future__ import annotations

import hashlib
import os
import tempfile
from collections.abc import Iterable, Mapping
from pathlib import Path

import numpy as np

MASK64 = (1 << 64) - 1
BASE_SEED = 20261221
_GOLDEN = 0x9E3779B97F4A7C15
_MIX1 = 0xBF58476D1CE4E5B9
_MIX2 = 0x94D049BB133111EB
_FNV_OFFSET = 0xCBF29CE484222325
_FNV_PRIME = 0x100000001B3
# Elements generated per NumPy call: bounds the temporary uint64 arrays to a few MB.
_CHUNK = 1 << 20


def splitmix64(value: int) -> int:
    """One SplitMix64 output for a 64-bit state (Steele, Lea and Flood 2014)."""
    z = (value + _GOLDEN) & MASK64
    z = ((z ^ (z >> 30)) * _MIX1) & MASK64
    z = ((z ^ (z >> 27)) * _MIX2) & MASK64
    return z ^ (z >> 31)


def _splitmix64_array(states: np.ndarray) -> np.ndarray:
    with np.errstate(over="ignore"):
        z = states + np.uint64(_GOLDEN)
        z = (z ^ (z >> np.uint64(30))) * np.uint64(_MIX1)
        z = (z ^ (z >> np.uint64(27))) * np.uint64(_MIX2)
        return z ^ (z >> np.uint64(31))


def fnv1a64(data: bytes) -> int:
    value = _FNV_OFFSET
    for byte in data:
        value = ((value ^ byte) * _FNV_PRIME) & MASK64
    return value


def tensor_seed(name: str, base_seed: int = BASE_SEED) -> int:
    return splitmix64((base_seed ^ fnv1a64(name.encode("utf-8"))) & MASK64)


def uniform(seed: int, count: int, start: int = 0) -> np.ndarray:
    """``count`` exact values in [-1, 1) on a 2**-23 grid, for counters start..start+count-1."""
    out = np.empty(count, dtype=np.float64)
    for begin in range(0, count, _CHUNK):
        end = min(count, begin + _CHUNK)
        with np.errstate(over="ignore"):
            states = np.arange(start + begin, start + end, dtype=np.uint64) + np.uint64(seed)
        top = (_splitmix64_array(states) >> np.uint64(40)).astype(np.int64) - (1 << 23)
        out[begin:end] = top.astype(np.float64) * (2.0**-23)
    return out


def tensor_values(
    name: str,
    shape: Iterable[int],
    scale: float,
    offset: float,
    base_seed: int = BASE_SEED,
) -> np.ndarray:
    """The float32 tensor for one manifest entry."""
    dims = tuple(int(d) for d in shape)
    count = int(np.prod(dims, dtype=np.int64)) if dims else 1
    u = uniform(tensor_seed(name, base_seed), count)
    scaled = np.multiply(u, np.float64(scale))
    shifted = np.add(scaled, np.float64(offset))
    return shifted.astype("<f4").reshape(dims)


def lecun_scale(shape: Iterable[int]) -> float:
    """sqrt(3 / fan_in): a uniform [-s, s) weight with variance 1 / fan_in."""
    dims = tuple(int(d) for d in shape)
    fan_in = int(np.prod(dims[1:], dtype=np.int64)) if len(dims) > 1 else 1
    return float(np.sqrt(3.0 / max(1, fan_in)))


def build_state(
    entries: Iterable[Mapping[str, object]], base_seed: int = BASE_SEED
) -> dict[str, np.ndarray]:
    """Arrays for manifest entries ``{"name", "shape", "scale", "offset"}`` (float32). An entry
    with ``values`` (a small buffer the architecture reads its layout from, such as DAT's
    position biases) holds them; one with only a ``dtype`` (an integer buffer such as a window's
    position index) is zeros of it."""
    state: dict[str, np.ndarray] = {}
    for entry in entries:
        name = str(entry["name"])
        if "values" in entry:
            dtype = np.dtype(str(entry.get("dtype") or "float32"))
            values = np.asarray(entry["values"], dtype=dtype)
            state[name] = values.reshape(entry["shape"])  # type: ignore[call-overload]
            continue
        if entry.get("dtype"):
            state[name] = np.zeros(entry["shape"], dtype=np.dtype(str(entry["dtype"])))  # type: ignore[call-overload]
            continue
        state[name] = tensor_values(
            name,
            entry["shape"],  # type: ignore[arg-type]
            float(entry["scale"]),  # type: ignore[arg-type]
            float(entry["offset"]),  # type: ignore[arg-type]
            base_seed,
        )
    return state


def content_digest(state: Mapping[str, np.ndarray]) -> str:
    """sha256 over each tensor in name order: name, shape, dtype and little-endian bytes."""
    digest = hashlib.sha256()
    for name in sorted(state):
        array = np.ascontiguousarray(state[name])
        little = array.astype(array.dtype.newbyteorder("<"), copy=False)
        header = f"{name}\0{','.join(str(d) for d in array.shape)}\0{little.dtype.str}\0"
        digest.update(header.encode("utf-8"))
        digest.update(little.tobytes())
    return digest.hexdigest()


def write_safetensors(state: Mapping[str, np.ndarray], path: Path) -> None:
    """Write atomically: a temporary file in the same folder, then a rename."""
    from safetensors.numpy import save_file

    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    os.close(handle)
    try:
        save_file({name: np.ascontiguousarray(state[name]) for name in sorted(state)}, temporary)
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def read_digest(path: Path) -> str | None:
    """The content digest of a safetensors file, or None if it cannot be read."""
    try:
        from safetensors.numpy import load_file

        return content_digest(load_file(str(path)))
    except Exception:  # noqa: BLE001 - a damaged or partial file simply does not match
        return None


def ensure_file(
    state: Mapping[str, np.ndarray], path: Path, expected_digest: str | None = None
) -> str:
    """Make ``path`` hold exactly ``state`` and return its digest.

    An existing file is kept when its content matches (so conversion caches keyed by the
    file stay valid); a missing, partial or different file is rewritten once."""
    digest = content_digest(state)
    if expected_digest is not None and digest != expected_digest:
        return digest
    if path.exists() and read_digest(path) == digest:
        return digest
    write_safetensors(state, path)
    return digest
