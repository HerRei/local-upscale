#!/usr/bin/env python3
"""Compile LocalSR's direct FlashVSR sparse kernel for a CUDA release build.

Run in the matching torch/Triton build environment, with NVIDIA's compiler
installed there. The output contains application cubins and metadata only.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
from pathlib import Path

from localsr.video_models.flashvsr.torch_flashvsr import aot_attention


def build(output: Path, arch: int) -> None:
    import triton
    from triton.backends.compiler import GPUTarget
    from triton.compiler import ASTSource

    from localsr.video_models.flashvsr.torch_flashvsr.triton_attention import _block_sparse_fwd

    output.mkdir(parents=True, exist_ok=True)
    kernel = _block_sparse_fwd
    for dtype in ("fp16", "bf16"):
        if dtype == "bf16" and arch < 80:
            continue
        for dim in (64, 128):
            for tail in (False, True):
                stem = aot_attention.asset_stem(arch, dtype, dim, tail)
                constants = {
                    "HEAD_DIM": dim,
                    "BLOCK_M": aot_attention.BLOCK_M,
                    "BLOCK_N": aot_attention.BLOCK_N,
                    "HAS_TAIL_K": tail,
                    "softmax_scale": 1 / math.sqrt(dim),
                }
                for name in ("q", "k", "v", "o"):
                    constants.update(
                        {
                            f"stride_{name}_block": 128 * dim,
                            f"stride_{name}_token": dim,
                            f"stride_{name}_dim": 1,
                        }
                    )
                signature = {}
                for name in kernel.arg_names:
                    if name in constants:
                        signature[name] = "constexpr"
                    elif name in ("row_counts_ptr", "col_idx_ptr"):
                        signature[name] = "*i32"
                    elif name.endswith("_ptr"):
                        signature[name] = f"*{dtype}"
                    else:
                        signature[name] = "i32"
                attrs = {
                    (i,): [["tt.divisibility", 16]]
                    for i, name in enumerate(kernel.arg_names)
                    if name.endswith("_ptr") or name.endswith("_bh")
                }
                compiled = triton.compile(
                    ASTSource(kernel, signature=signature, constexprs=constants, attrs=attrs),
                    target=GPUTarget("cuda", arch, 32),
                    options={"num_warps": aot_attention.WARPS, "num_stages": 2},
                )
                meta = compiled.metadata
                if getattr(meta, "global_scratch_size", 0) or getattr(
                    meta, "profile_scratch_size", 0
                ):
                    raise RuntimeError("FlashVSR AOT kernel unexpectedly requires global scratch")
                # Verify the actual compiler ABI, including the scratch arguments,
                # before publishing a binary that the worker would call.
                entry = re.search(r"\.entry\s+(\w+)\s*\((.*?)\)", compiled.asm["ptx"], re.S)
                if entry is None:
                    raise RuntimeError("No CUDA entry point in compiled kernel")
                param_widths = re.findall(r"\.param\s+\.[bus](32|64)\b", entry[2])
                if param_widths != ["64"] * 6 + ["32"] * 8 + ["64"] * 2:
                    raise RuntimeError(f"Unexpected FlashVSR kernel ABI: {param_widths}")
                binary = compiled.asm["cubin"]
                (output / f"{stem}.cubin").write_bytes(binary)
                (output / f"{stem}.json").write_text(
                    json.dumps(
                        {
                            "abi": 1,
                            "name": entry[1],
                            "warps": aot_attention.WARPS,
                            "shared": meta.shared,
                            "sha256": hashlib.sha256(binary).hexdigest(),
                        },
                        indent=2,
                    )
                    + "\n",
                    encoding="utf-8",
                )
                print(stem, len(binary), "bytes", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--arch", type=int, required=True, choices=(75, 80, 86, 89, 90, 120))
    args = parser.parse_args()
    build(args.out, args.arch)


if __name__ == "__main__":
    main()
