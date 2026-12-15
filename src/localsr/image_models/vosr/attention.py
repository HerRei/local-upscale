"""VOSR attention with a bounded math SDPA score allocation."""

import torch
from torch.nn import functional as F


def query_chunked_attention(
    q: torch.Tensor, k: torch.Tensor, v: torch.Tensor, *, rows: int
) -> torch.Tensor:
    """Keep all keys and values for each group of queries."""
    if q.size(-2) <= rows:
        return F.scaled_dot_product_attention(q, k, v)
    output = q.new_empty((*q.shape[:-1], v.size(-1)))
    for start in range(0, q.size(-2), rows):
        stop = start + rows
        output[..., start:stop, :] = F.scaled_dot_product_attention(q[..., start:stop, :], k, v)
    return output
