# // Copyright (c) 2025 Bytedance Ltd. and/or its affiliates
# //
# // Licensed under the Apache License, Version 2.0 (the "License");
# // you may not use this file except in compliance with the License.
# // You may obtain a copy of the License at
# //
# //     http://www.apache.org/licenses/LICENSE-2.0
# //
# // Unless required by applicable law or agreed to in writing, software
# // distributed under the License is distributed on an "AS IS" BASIS,
# // WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# // See the License for the specific language governing permissions and
# // limitations under the License.

from functools import lru_cache
from typing import Tuple
import torch
from einops import rearrange
from rotary_embedding_torch import RotaryEmbedding, apply_rotary_emb
from torch import nn

from ...common.cache import Cache

# Modified for LocalSR: cache fp32 (cos, sin) per window layout and apply RoPE
# directly in [L, H, D] layout without repeated transposes.
FAST_ROPE_CACHE = True


def _apply_cached_rope_lhd(x: torch.Tensor, cos: torch.Tensor, sin: torch.Tensor) -> torch.Tensor:
    orig_dtype = x.dtype
    rot_dim = cos.shape[-1]
    if rot_dim < x.shape[-1]:
        xf = x[..., :rot_dim].float()
        x_pairs = xf.unflatten(-1, (-1, 2))
        x_rot = torch.stack((-x_pairs[..., 1], x_pairs[..., 0]), dim=-1).flatten(-2)
        out = (xf * cos + x_rot * sin).to(orig_dtype)
        return torch.cat((out, x[..., rot_dim:]), dim=-1)
    xf = x.float()
    x_pairs = xf.unflatten(-1, (-1, 2))
    x_rot = torch.stack((-x_pairs[..., 1], x_pairs[..., 0]), dim=-1).flatten(-2)
    return (xf * cos + x_rot * sin).to(orig_dtype)


class RotaryEmbeddingBase(nn.Module):
    def __init__(self, dim: int, rope_dim: int):
        super().__init__()
        self.rope = RotaryEmbedding(
            dim=dim // rope_dim,
            freqs_for="pixel",
            max_freq=256,
        )
        # 1. Set model.requires_grad_(True) after model creation will make
        #    the `requires_grad=False` for rope freqs no longer hold.
        # 2. Even if we don't set requires_grad_(True) explicitly,
        #    FSDP is not memory efficient when handling fsdp_wrap
        #    with mixed requires_grad=True/False.
        # With above consideration, it is easier just remove the freqs
        # out of nn.Parameters when `learned_freq=False`
        freqs = self.rope.freqs
        del self.rope.freqs
        self.rope.register_buffer("freqs", freqs.data)

    @lru_cache(maxsize=128)
    def get_axial_freqs(self, *dims):
        return self.rope.get_axial_freqs(*dims)


class RotaryEmbedding3d(RotaryEmbeddingBase):
    def __init__(self, dim: int):
        super().__init__(dim, rope_dim=3)

    def forward(
        self,
        q: torch.FloatTensor,  # b h l d
        k: torch.FloatTensor,  # b h l d
        size: Tuple[int, int, int],
    ) -> Tuple[
        torch.FloatTensor,
        torch.FloatTensor,
    ]:
        T, H, W = size
        freqs = self.get_axial_freqs(T, H, W)
        q = rearrange(q, "b h (T H W) d -> b h T H W d", T=T, H=H, W=W)
        k = rearrange(k, "b h (T H W) d -> b h T H W d", T=T, H=H, W=W)
        q = apply_rotary_emb(freqs, q)
        k = apply_rotary_emb(freqs, k)
        q = rearrange(q, "b h T H W d -> b h (T H W) d")
        k = rearrange(k, "b h T H W d -> b h (T H W) d")
        return q, k


class NaRotaryEmbedding3d(RotaryEmbedding3d):
    def forward(
        self,
        q: torch.FloatTensor,  # L h d
        k: torch.FloatTensor,  # L h d
        shape: torch.LongTensor,
        cache: Cache,
    ) -> Tuple[
        torch.FloatTensor,
        torch.FloatTensor,
    ]:
        freqs = cache("rope_freqs_3d", lambda: self.get_freqs(shape))
        if FAST_ROPE_CACHE:
            target_device = q.device
            target_dtype = q.dtype

            def _make_cos_sin():
                f_cast = freqs.to(device=target_device, dtype=target_dtype)
                return f_cast.cos().float().unsqueeze(1), f_cast.sin().float().unsqueeze(1)

            cos, sin = cache(f"rope_cs_{target_device}_{target_dtype}", _make_cos_sin)
            return _apply_cached_rope_lhd(q, cos, sin), _apply_cached_rope_lhd(k, cos, sin)
        freqs = freqs.to(device=q.device, dtype=q.dtype)
        q = rearrange(q, "L h d -> h L d")
        k = rearrange(k, "L h d -> h L d")
        q = apply_rotary_emb(freqs, q.float()).to(q.dtype)
        k = apply_rotary_emb(freqs, k.float()).to(k.dtype)
        q = rearrange(q, "h L d -> L h d")
        k = rearrange(k, "h L d -> L h d")
        return q, k

    @torch._dynamo.disable  # Disable compilation: shape.tolist() is data-dependent and causes graph breaks
    def get_freqs(
        self,
        shape: torch.LongTensor,
    ) -> torch.Tensor:
        """
        Generate RoPE frequencies for video and text with adaptive dimensions.
    
        Note: This method uses @torch._dynamo.disable because it requires
        data-dependent control flow (.tolist()) that cannot be symbolically
        traced by torch.compile. The cache() wrapper in the forward pass memoizes
        results to reduce recomputation overhead.
        """
        freq_list = []
        for f, h, w in shape.tolist():
            freqs = self.get_axial_freqs(f, h, w)
            freq_list.append(freqs.view(-1, freqs.size(-1)))
        return torch.cat(freq_list, dim=0)
