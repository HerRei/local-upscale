#!/usr/bin/env python3
"""Write deterministic random native edit bundles using pinned public checkpoint headers.

Only metadata ranges are requested. The tensor data in the output is generated locally.
Use a new output directory for each model. No files in the application store are used.
"""

from __future__ import annotations

import argparse
import json
import math
import re
import shutil
import struct
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from urllib.request import Request, urlopen

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
DISK_RESERVE = 12 * 1024**3
MAX_HEADER = 32 * 1024**2
CHUNK_BYTES = 256 * 1024
_SIZES = {0: 1, 1: 1, 2: 2, 3: 2, 4: 4, 5: 4, 6: 4, 7: 1, 10: 8, 11: 8, 12: 8}
_FLOATS = {"F16": "<f2", "F32": "<f4", "F64": "<f8", "BF16": "<u2"}
_INTEGERS = {"BOOL": "?", "I8": "i1", "U8": "u1", "I16": "<i2", "I32": "<i4", "I64": "<i8"}
# GGUF (elements per block, bytes per block, half-scale byte offsets).
_QUANTS = {
    2: (32, 18, (0,)),
    3: (32, 20, (0, 2)),
    6: (32, 22, (0,)),
    7: (32, 24, (0, 2)),
    8: (32, 34, (0,)),
    10: (256, 84, (80, 82)),
    11: (256, 110, (108,)),
    12: (256, 144, (0, 2)),
    13: (256, 176, (0, 2)),
    14: (256, 210, (208,)),
    16: (256, 66, (0,)),
    17: (256, 74, (0,)),
    18: (256, 98, (0,)),
    20: (32, 18, (0,)),
    21: (256, 110, (0,)),
    22: (256, 82, (0,)),
    23: (256, 136, (0,)),
}
_GGUF_DENSE = {0: "F32", 1: "F16", 24: "I8", 25: "I16", 26: "I32", 27: "I64", 28: "F64", 30: "BF16"}


@dataclass(frozen=True)
class Tensor:
    name: str
    shape: tuple[int, ...]
    offset: int
    dtype: str | int

    @property
    def elements(self):
        return math.prod(self.shape)

    @property
    def size(self):
        if isinstance(self.dtype, str):
            return (
                self.elements * np.dtype(_FLOATS.get(self.dtype) or _INTEGERS[self.dtype]).itemsize
            )
        elements, size, _ = _QUANTS[self.dtype]
        return self.elements // elements * size


class Header:
    """Read only proven metadata bytes, including conservative bounds for variable-size arrays."""

    def __init__(self, fetch: Callable[[int, int], bytes]):
        self.fetch = fetch
        self.data = bytearray()
        self.pos = 0

    def take(self, size, trailing_minimum=0):
        end = self.pos + size
        if end > len(self.data):
            bound = end + trailing_minimum
            if bound > MAX_HEADER:
                raise ValueError("Checkpoint header exceeds benchmark limit")
            data = self.fetch(len(self.data), bound)
            if len(data) != bound - len(self.data):
                raise ValueError("Truncated checkpoint metadata")
            self.data.extend(data)
        value = self.data[self.pos : end]
        self.pos = end
        return value

    def unpack(self, fmt, trailing_minimum=0):
        return struct.unpack(fmt, self.take(struct.calcsize(fmt), trailing_minimum))

    def string(self, trailing_minimum=0):
        (length,) = self.unpack("<Q", trailing_minimum)
        return self.take(length, trailing_minimum).decode("utf-8")

    def skip_value(self, kind, trailing_minimum):
        if kind in _SIZES:
            self.take(_SIZES[kind], trailing_minimum)
        elif kind == 8:
            self.string(trailing_minimum)
        elif kind == 9:
            item, count = self.unpack("<IQ", trailing_minimum)
            if item == 8:
                for index in range(count):
                    self.string((count - index - 1) * 8 + trailing_minimum)
            elif item in _SIZES:
                self.take(count * _SIZES[item], trailing_minimum)
            else:
                raise ValueError(f"Unsupported GGUF array item type {item}")
        else:
            raise ValueError(f"Unsupported GGUF metadata type {kind}")


def gguf_schema(reader):
    magic, version, n_tensors, n_keys = reader.unpack("<4sIQQ")
    if magic != b"GGUF" or version != 3:
        raise ValueError("Expected little-endian GGUF v3")
    alignment = 32
    for index in range(n_keys):
        # Keys require an eight-byte length and four-byte type. Every tensor has a
        # name length, rank, type and offset even before counting dimensions.
        rest = (n_keys - index - 1) * 12 + n_tensors * 24
        name = reader.string(rest + 4)
        (kind,) = reader.unpack("<I", rest)
        if name == "general.alignment" and kind == 4:
            (alignment,) = reader.unpack("<I", rest)
        else:
            reader.skip_value(kind, rest)
    if alignment <= 0 or alignment > 4096 or alignment & (alignment - 1):
        raise ValueError("Invalid GGUF alignment")
    tensors = []
    for index in range(n_tensors):
        rest = (n_tensors - index - 1) * 24
        name = reader.string(rest + 16)
        (rank,) = reader.unpack("<I", rest + 12)
        if rank < 1 or rank > 4:
            raise ValueError(f"Unsupported tensor rank {rank}")
        shape = reader.unpack(f"<{rank}Q", rest + 12)
        dtype, offset = reader.unpack("<IQ", rest)
        if dtype in _QUANTS and shape[0] % _QUANTS[dtype][0]:
            raise ValueError(f"Invalid GGUF block width for {name}")
        resolved = _GGUF_DENSE.get(dtype, dtype)
        if isinstance(resolved, int) and resolved not in _QUANTS:
            raise ValueError(f"Unsupported GGUF tensor type {dtype} for {name}")
        tensors.append(Tensor(name, shape[::-1], offset, resolved))
    reader.take(-reader.pos % alignment)
    return tensors


def safetensors_schema(reader):
    (size,) = reader.unpack("<Q")
    metadata = json.loads(reader.take(size))
    tensors = []
    for name, info in metadata.items():
        if name == "__metadata__":
            continue
        start, end = info["data_offsets"]
        tensor = Tensor(name, tuple(info["shape"]), start, info["dtype"])
        if tensor.size != end - start:
            raise ValueError(f"Invalid Safetensors data offsets for {name}")
        tensors.append(tensor)
    return tensors


def fetch_range(url, start, end, total):
    request = Request(
        url, headers={"Range": f"bytes={start}-{end - 1}", "Accept-Encoding": "identity"}
    )
    with urlopen(request, timeout=30) as response:
        if (
            response.status != 206
            or response.headers.get("Content-Range") != f"bytes {start}-{end - 1}/{total}"
        ):
            raise ValueError("The server did not return the exact requested metadata range")
        return response.read(end - start)


def bf16(values):
    bits = values.view(np.uint32)
    return ((bits + np.uint32(0x7FFF) + ((bits >> 16) & 1)) >> 16).astype("<u2")


def fill_tensor(out, tensor, rng):
    # Use independent finite random values. Norm parameters stay near identity and
    # weight magnitudes scale with the input width to avoid random-model overflow.
    std = 0.25 / math.sqrt(math.prod(tensor.shape[1:])) if len(tensor.shape) > 1 else 0.015
    if isinstance(tensor.dtype, str):
        dtype = tensor.dtype
        positive = tensor.name.endswith("running_var") or (
            len(tensor.shape) == 1 and tensor.name.endswith("weight") and "norm" in tensor.name
        )
        chunk = CHUNK_BYTES // np.dtype(_FLOATS.get(dtype) or _INTEGERS[dtype]).itemsize
        for start in range(0, tensor.elements, chunk):
            count = min(chunk, tensor.elements - start)
            if dtype in _INTEGERS:
                vals = np.zeros(count, dtype=_INTEGERS[dtype])
            else:
                vals = rng.standard_normal(count, dtype=np.float32) * std
                if positive:
                    vals += 1
                vals = bf16(vals) if dtype == "BF16" else vals.astype(_FLOATS[dtype])
            out.write(vals.tobytes())
        return
    block, width, scales = _QUANTS[tensor.dtype]
    blocks = tensor.elements // block
    # Draw valid, independent quantized codes, then set finite scales. Bounded
    # block metadata helps stabilize random-network output at many denoise steps.
    chunk = CHUNK_BYTES // width
    for start in range(0, blocks, chunk):
        count = min(chunk, blocks - start)
        vals = rng.integers(0, 256, (count, width), dtype=np.uint8)
        if tensor.dtype == 10:
            # Each sub-block has packed scale and minimum nibbles.
            vals[:, :16] = rng.integers(0x87, 0x9A, (count, 16), dtype=np.uint8)
        elif tensor.dtype in (12, 13):
            vals[:, 4:16] = rng.integers(0, 8, (count, 12), dtype=np.uint8)
        elif tensor.dtype == 14:
            vals[:, 192:208] = rng.integers(1, 17, (count, 16), dtype=np.uint8)
        magnitude = {8: 127, 10: 32, 11: 128, 12: 128, 13: 256, 14: 512}.get(tensor.dtype, 128)
        for offset in scales:
            d = rng.uniform(std / (2 * magnitude), std / magnitude, count).astype("<f2")
            vals[:, offset : offset + 2] = d.view(np.uint8).reshape(count, 2)
        out.write(vals.tobytes())


def write_file(item, destination, rng):
    expected = item["size_bytes"]
    if destination.suffix == ".sdcond":
        # This source's published size fixes the number of 3584-wide FP32 tokens.
        dim = 3584
        tokens, remainder = divmod(expected - 24, dim * 4)
        if tokens < 1 or remainder:
            raise ValueError("Unexpected WindowSeat conditioning shape")
        with destination.open("xb") as out:
            out.write(struct.pack("<8sqq", b"SDCOND1\0", dim, tokens))
            fill_tensor(out, Tensor("conditioning", (tokens, dim), 0, "F32"), rng)
        return
    reader = Header(lambda start, end: fetch_range(item["download_url"], start, end, expected))
    tensors = gguf_schema(reader) if destination.suffix == ".gguf" else safetensors_schema(reader)
    data_start = reader.pos
    with destination.open("xb") as out:
        out.write(reader.data[:data_start])
        for tensor in sorted(tensors, key=lambda t: t.offset):
            if (
                data_start + tensor.offset < out.tell()
                or data_start + tensor.offset + tensor.size > expected
            ):
                raise ValueError(f"Invalid offset for {tensor.name}")
            out.seek(data_start + tensor.offset)
            fill_tensor(out, tensor, rng)
        out.truncate(expected)


def disk_reserve():
    if sys.platform != "darwin":
        return DISK_RESERVE
    # Match the lane's guard on the Mac data volume, where free disk also has
    # to cover the swap growth that the guard still permits.
    swap = subprocess.check_output(["sysctl", "-n", "vm.swapusage"], text=True)
    used = re.search(r"used = ([\d.]+)M", swap)
    if used is None:
        raise RuntimeError("Could not determine the macOS swap reserve")
    return 15 * 1024**3 + max(0, 6 * 1024**3 - float(used[1]) * 1024**2)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--lightning", action="store_true")
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()
    catalog = json.loads((ROOT / "src/localsr/core/edit_catalog.json").read_text())
    models = {m["model_id"]: m for m in catalog["models"]}
    model = models.get(args.model)
    if model is None or model["family"] == "kandinsky-5-i2i-lite":
        parser.error("Choose a native edit model or WindowSeat catalog ID")
    files = list(model["files"])
    if args.lightning:
        if model["family"] != "qwen-image-edit-2511":
            parser.error("--lightning requires a Qwen Image Edit 2511 base")
        files.extend(models["qwen_edit_2511_lightning_4step"]["files"])
    # Stage in an empty directory so incomplete fixtures cannot be used accidentally.
    remaining = sum(f["size_bytes"] for f in files)
    if shutil.disk_usage(args.output.parent).free - remaining < disk_reserve():
        parser.error("The fixture would cross the free disk or swap reserve")
    args.output.mkdir()
    rng = np.random.default_rng(args.seed)
    for item in files:
        print(f"Generating {item['filename']} ({item['size_bytes']} bytes)", flush=True)
        if shutil.disk_usage(args.output).free - remaining < disk_reserve():
            parser.error("Free disk fell below the fixture and swap reserve during generation")
        write_file(item, args.output / item["filename"], rng)
        remaining -= item["size_bytes"]
    (args.output / "random-edit-weights.json").write_text(
        json.dumps({"model": args.model, "seed": args.seed, "lightning": args.lightning}) + "\n"
    )


if __name__ == "__main__":
    main()
