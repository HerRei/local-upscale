# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2025-2026 OpenImagingLab FlashVSR authors.
# Modified for LocalSR: pruned Buffer_LQ4x_Proj (unused in v1.1 Tiny), formatted for ruff, and
# conv3d_as_conv2d added.

import torch
import torch.nn as nn
import torch.nn.functional as F
from einops import rearrange

CACHE_T = 2


class RMS_norm(nn.Module):
    def __init__(self, dim, channel_first=True, images=True, bias=False):
        super().__init__()
        broadcastable_dims = (1, 1, 1) if not images else (1, 1)
        shape = (dim, *broadcastable_dims) if channel_first else (dim,)

        self.channel_first = channel_first
        self.scale = dim**0.5
        self.gamma = nn.Parameter(torch.ones(shape))
        self.bias = nn.Parameter(torch.zeros(shape)) if bias else 0.0

    def forward(self, x):
        return F.normalize(x, dim=(1 if self.channel_first else -1)) * self.scale * self.gamma + (
            self.bias
        )


def conv3d_as_conv2d(x, weight, bias, stride):
    """An unpadded conv3d as one conv2d: the kernel's time steps become input channels.

    For the LQ projection's shapes in BF16, cuDNN 9.26 falls back to its generic
    ``implicit_convolveNd_sgemm`` kernel on an H200, more than 20 times as slow as this.
    """
    batch, channels, frames, height, width = x.shape
    out_channels, _, kt, kh, kw = weight.shape
    starts = range(0, frames - kt + 1, stride[0])
    stacked = torch.stack([x[:, :, start : start + kt] for start in starts], dim=1)
    stacked = stacked.reshape(batch * len(starts), channels * kt, height, width)
    out = F.conv2d(stacked, weight.reshape(out_channels, -1, kh, kw), bias, stride=stride[1:])
    return out.reshape(batch, len(starts), *out.shape[1:]).transpose(1, 2)


class CausalConv3d(nn.Conv3d):
    """Causal 3d convolution."""

    as_conv2d = False

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._padding = (
            self.padding[2],
            self.padding[2],
            self.padding[1],
            self.padding[1],
            2 * self.padding[0],
            0,
        )
        self.padding = (0, 0, 0)

    def forward(self, x, cache_x=None):
        padding = list(self._padding)
        if cache_x is not None and self._padding[4] > 0:
            cache_x = cache_x.to(x.device)
            x = torch.cat([cache_x, x], dim=2)
            padding[4] -= cache_x.shape[2]
        x = F.pad(x, padding, mode="replicate")
        if self.as_conv2d:
            return conv3d_as_conv2d(x, self.weight, self.bias, self.stride)
        if self.weight.is_contiguous(memory_format=torch.channels_last_3d) and not x.is_contiguous(
            memory_format=torch.channels_last_3d
        ):
            x = x.contiguous(memory_format=torch.channels_last_3d)
        return super().forward(x)


class PixelShuffle3d(nn.Module):
    def __init__(self, ff, hh, ww):
        super().__init__()
        self.ff = ff
        self.hh = hh
        self.ww = ww

    def forward(self, x):
        # x: (B, C, F, H, W)
        return rearrange(
            x,
            "b c (f ff) (h hh) (w ww) -> b (c ff hh ww) f h w",
            ff=self.ff,
            hh=self.hh,
            ww=self.ww,
        )


class Causal_LQ4x_Proj(nn.Module):
    def __init__(self, in_dim, out_dim, layer_num=30):
        super().__init__()
        self.ff = 1
        self.hh = 16
        self.ww = 16
        self.hidden_dim1 = 2048
        self.hidden_dim2 = 3072
        self.layer_num = layer_num

        self.pixel_shuffle = PixelShuffle3d(self.ff, self.hh, self.ww)

        self.conv1 = CausalConv3d(
            in_dim * self.ff * self.hh * self.ww,
            self.hidden_dim1,
            (4, 3, 3),
            stride=(2, 1, 1),
            padding=(1, 1, 1),
        )
        self.norm1 = RMS_norm(self.hidden_dim1, images=False)
        self.act1 = nn.SiLU()

        self.conv2 = CausalConv3d(
            self.hidden_dim1,
            self.hidden_dim2,
            (4, 3, 3),
            stride=(2, 1, 1),
            padding=(1, 1, 1),
        )
        self.norm2 = RMS_norm(self.hidden_dim2, images=False)
        self.act2 = nn.SiLU()

        self.linear_layers = nn.ModuleList(
            [nn.Linear(self.hidden_dim2, out_dim) for _ in range(layer_num)]
        )

        self.clip_idx = 0
        self.cache: dict[str, torch.Tensor | None] = {"conv1": None, "conv2": None}

    def forward(self, video):
        self.clear_cache()
        t = video.shape[2]
        iter_ = 1 + (t - 1) // 4
        first_frame = video[:, :, :1, :, :].repeat(1, 1, 3, 1, 1)
        video = torch.cat([first_frame, video], dim=2)

        out_x = []
        for i in range(iter_):
            x = self.pixel_shuffle(video[:, :, i * 4 : (i + 1) * 4, :, :])
            cache1_x = x[:, :, -CACHE_T:, :, :].clone()
            x = self.conv1(x, self.cache["conv1"])
            self.cache["conv1"] = cache1_x
            x = self.norm1(x)
            x = self.act1(x)
            cache2_x = x[:, :, -CACHE_T:, :, :].clone()
            if i == 0:
                self.cache["conv2"] = cache2_x
                continue
            x = self.conv2(x, self.cache["conv2"])
            self.cache["conv2"] = cache2_x
            x = self.norm2(x)
            x = self.act2(x)
            out_x.append(x)
        out_x = torch.cat(out_x, dim=2)
        out_x = rearrange(out_x, "b c f h w -> b (f h w) c")
        outputs = []
        for i in range(self.layer_num):
            outputs.append(self.linear_layers[i](out_x))
        return outputs

    def set_conv2d(self, enabled=True):
        """Run both convolutions as conv2d, with the same weights and the same sums."""
        self.conv1.as_conv2d = enabled
        self.conv2.as_conv2d = enabled

    def clear_cache(self):
        self.cache = {}
        self.cache["conv1"] = None
        self.cache["conv2"] = None
        self.clip_idx = 0

    def stream_forward(self, video_clip):
        if self.clip_idx == 0:
            first_frame = video_clip[:, :, :1, :, :].repeat(1, 1, 3, 1, 1)
            video_clip = torch.cat([first_frame, video_clip], dim=2)
            x = self.pixel_shuffle(video_clip)
            cache1_x = x[:, :, -CACHE_T:, :, :].clone()
            x = self.conv1(x, self.cache["conv1"])
            self.cache["conv1"] = cache1_x
            x = self.norm1(x)
            x = self.act1(x)
            cache2_x = x[:, :, -CACHE_T:, :, :].clone()
            self.cache["conv2"] = cache2_x
            self.clip_idx += 1
            return None
        x = self.pixel_shuffle(video_clip)
        cache1_x = x[:, :, -CACHE_T:, :, :].clone()
        x = self.conv1(x, self.cache["conv1"])
        self.cache["conv1"] = cache1_x
        x = self.norm1(x)
        x = self.act1(x)
        cache2_x = x[:, :, -CACHE_T:, :, :].clone()
        x = self.conv2(x, self.cache["conv2"])
        self.cache["conv2"] = cache2_x
        x = self.norm2(x)
        x = self.act2(x)
        out_x = rearrange(x, "b c f h w -> b (f h w) c")
        outputs = []
        for i in range(self.layer_num):
            outputs.append(self.linear_layers[i](out_x))
        self.clip_idx += 1
        return outputs

    def stream_forward_batched(self, video_clips: torch.Tensor):
        """Process one or more consecutive 4-frame clips in a single causal conv pass.

        When ``clip_idx == 0``, expects ``video_clips`` to hold ``1 + 4 * K`` frames (frame 0
        plus ``K`` 4-frame clips, e.g. 25 frames for chunk 0). Subsequent calls expect ``4 * K``
        frames (e.g. 8 frames for chunk 1+). Mathematically identical to calling
        ``stream_forward`` clip-by-clip and concatenating outputs along dim 1.
        """
        if self.clip_idx == 0:
            first_clip = video_clips[:, :, :1, :, :]
            first_frame = first_clip.repeat(1, 1, 3, 1, 1)
            clip0 = torch.cat([first_frame, first_clip], dim=2)
            x0 = self.pixel_shuffle(clip0)
            cache1_x = x0[:, :, -CACHE_T:, :, :].clone()
            x0 = self.conv1(x0, self.cache["conv1"])
            self.cache["conv1"] = cache1_x
            x0 = self.norm1(x0)
            x0 = self.act1(x0)
            self.cache["conv2"] = x0[:, :, -CACHE_T:, :, :].clone()
            self.clip_idx += 1
            rest = video_clips[:, :, 1:, :, :]
            if rest.shape[2] == 0:
                return None
        else:
            rest = video_clips

        n_clips = rest.shape[2] // 4
        x = self.pixel_shuffle(rest)
        cache1_x = x[:, :, -CACHE_T:, :, :].clone()
        x = self.conv1(x, self.cache["conv1"])
        self.cache["conv1"] = cache1_x
        x = self.norm1(x)
        x = self.act1(x)
        cache2_x = x[:, :, -CACHE_T:, :, :].clone()
        x = self.conv2(x, self.cache["conv2"])
        self.cache["conv2"] = cache2_x
        x = self.norm2(x)
        x = self.act2(x)
        out_x = rearrange(x, "b c f h w -> b (f h w) c")
        outputs = [layer(out_x) for layer in self.linear_layers]
        self.clip_idx += n_clips
        return outputs
