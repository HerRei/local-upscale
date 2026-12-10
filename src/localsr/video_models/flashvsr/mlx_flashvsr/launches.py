# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Hermes Reisner. Part of the MLX port of FlashVSR (https://github.com/OpenImagingLab/FlashVSR).
"""Keep every Metal launch of the MLX FlashVSR path short (GitHub #216).

macOS shares the GPU by context-switching compute work, and a context switch
has to wait for the running work. When one launch runs for seconds, the switch
times out, the GPU firmware tries to kill the work, and if that kill also times
out ("CDM Kill timeout" in the GPU restart report) the whole GPU is restarted.
The heavy FlashVSR kernels grow with the tile area, and the tile area grows
with RAM: a 64 GB Mac plans one 1280x1024 tile for a 960p output, where one LQ
projection convolution takes 6-7 s as a single launch on an M1 Pro (about half
that on an M1 Max). The heavy steps therefore split their work into launches of
at most MAX_LAUNCH_FLOPS and hand each launch to the GPU as its own command buffer.
"""

from __future__ import annotations

import mlx.core as mx

# 2**37 FLOP ~ 137 GFLOP. Measured on an M1 Pro (16-core GPU): bf16 GEMM 3.9 TFLOPS, the
# block-sparse attention kernel 2.8 TFLOPS, conv3d on 128 output channels ~2.5 TFLOPS, so
# ~35-50 ms per launch; about twice that on an 8-core M1 and half on an M1 Max. Before the
# split a 1280x1024 tile ran launches of 2.3 TFLOP (conv) and 2.9 TFLOP (attention).
MAX_LAUNCH_FLOPS = 1 << 37


def chunk_ranges(
    total: int,
    cost_per_item: float,
    *,
    multiple: int = 1,
    max_cost: float | None = None,
) -> list[tuple[int, int]]:
    """Split range(total) into consecutive [start, stop) ranges of at most max_cost each.

    Every range but the last holds a multiple of `multiple` items; a range never holds
    fewer than `multiple` items, even when one such group alone costs more than max_cost.
    """
    if total <= 0:
        return []
    budget = MAX_LAUNCH_FLOPS if max_cost is None else max_cost
    multiple = max(1, int(multiple))
    per = int(budget // cost_per_item) if cost_per_item > 0 else total
    per = max(multiple, per // multiple * multiple)
    return [(start, min(total, start + per)) for start in range(0, total, per)]


def submit_launch(*arrays: mx.array) -> None:
    """Start computing `arrays` now, which closes the command buffer they were encoded in."""
    mx.async_eval(*arrays)
