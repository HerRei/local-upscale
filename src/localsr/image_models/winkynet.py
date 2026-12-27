"""WinkyNet super-resolution architecture and Spandrel loader (Apache-2.0).

Adapted from WinkyUpscaler 2 reference winkynet.py:
Copyright 2026 Luca Castelli (zyromay / Winky - https://getwinky.me)
Licensed under the Apache License, Version 2.0 (http://www.apache.org/licenses/LICENSE-2.0).

Modifications for LocalSR:
- Direct fused construction (fused=True, gain=1.0) so pre-fused .safetensors checkpoints
  load without allocating training branches or re-applying head gain.
- Keep output dtype aligned with input dtype (FP16 / BF16 / FP32) via the fixed 3x3
  bilinear convolution + PixelShuffle residual path.
- Spandrel Architecture / ImageModelDescriptor integration with SizeRequirements(2, 2).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TypedDict

import torch
from spandrel import Architecture, ArchSupport, ImageModelDescriptor, SizeRequirements, StateDict
from spandrel.util import KeyCondition, get_scale_and_output_channels, get_seq_len
from torch import Tensor, nn
from torch.nn import functional as F

WINKYNET_DETECTION_KEYS = (
    "head.weight",
    "head.bias",
    "to_half.weight",
    "to_half.bias",
    "trunk.0.dw.weight",
    "trunk.0.value.weight",
    "trunk.0.gate.weight",
    "trunk.0.down.weight",
    "trunk.0.mix.weight",
    "to_full.0.weight",
    "to_full.0.bias",
    "tail.weight",
    "tail.bias",
)


class RepConv3(nn.Module):
    """Multi-branch 3x3 training block that fuses into a single 3x3 Conv2d for inference."""

    def __init__(self, ci: int, co: int, expand: float = 1.5, *, fused: bool = True) -> None:
        super().__init__()
        if fused:
            self.fused: nn.Conv2d | None = nn.Conv2d(ci, co, 3, padding=1)
        else:
            mid = int(co * expand)
            self.c3 = nn.Conv2d(ci, co, 3, padding=1)
            self.a1 = nn.Conv2d(ci, mid, 1, bias=False)
            self.a3 = nn.Conv2d(mid, co, 3, padding=1, bias=False)
            self.c1 = nn.Conv2d(ci, co, 1, bias=False)
            self.fused = None

    def forward(self, x: Tensor) -> Tensor:
        if self.fused is not None:
            return self.fused(x)
        with torch.autocast(x.device.type, enabled=False):
            w = self.weight()
        return F.conv2d(x, w, self.c3.bias, padding=1)

    def weight(self) -> Tensor:
        a = self.a3.weight
        expanded = (
            (a.permute(0, 2, 3, 1).reshape(-1, a.shape[1]) @ self.a1.weight.flatten(1))
            .view(a.shape[0], 3, 3, -1)
            .permute(0, 3, 1, 2)
        )
        return self.c3.weight + expanded + F.pad(self.c1.weight, (1, 1, 1, 1))

    @torch.no_grad()
    def fuse(self) -> None:
        if self.fused is not None:
            return
        w = self.weight()
        conv = nn.Conv2d(w.shape[1], w.shape[0], 3, padding=1).to(w)
        conv.weight.copy_(w)
        if self.c3.bias is not None and conv.bias is not None:
            conv.bias.copy_(self.c3.bias)
        self.fused = conv
        del self.c3, self.a1, self.a3, self.c1


class Block(nn.Module):
    """Half-resolution trunk block: 7x7 depthwise gated unit + fused 3x3 local mixer."""

    def __init__(self, channels: int, *, fused: bool = True) -> None:
        super().__init__()
        self.dw = nn.Conv2d(channels, channels, 7, padding=3, groups=channels)
        self.value = nn.Conv2d(channels, channels, 1)
        self.gate = nn.Conv2d(channels, channels, 1)
        self.down = nn.Conv2d(channels, channels, 1)
        self.local = RepConv3(channels, channels, fused=fused)
        self.act = nn.ReLU()
        self.mix = nn.Conv2d(channels, channels, 1)

    def forward(self, x: Tensor) -> Tensor:
        d = self.dw(x)
        x = x + self.down(self.value(d) * torch.sigmoid(self.gate(d)))
        return x + self.mix(self.act(self.local(x)))


class Detail(nn.Module):
    """Full-resolution residual block of two 3x3 convolutions around ReLU."""

    def __init__(self, channels: int, *, fused: bool = True) -> None:
        super().__init__()
        self.a = RepConv3(channels, channels, fused=fused)
        self.b = RepConv3(channels, channels, fused=fused)
        self.act = nn.ReLU()

    def forward(self, x: Tensor) -> Tensor:
        return x + self.b(self.act(self.a(x)))


def bilinear_kernel(scale: int) -> Tensor:
    """Fixed 3x3 conv weights equivalent to replicate-padded bilinear upscaling when shuffled."""
    eye = torch.eye(9, dtype=torch.float32).view(9, 1, 3, 3)
    interp = F.interpolate(eye, scale_factor=float(scale), mode="bilinear", align_corners=False)[
        ..., scale : 2 * scale, scale : 2 * scale
    ]
    single = interp.reshape(9, scale * scale).T.reshape(scale * scale, 3, 3)
    weights = torch.zeros(3 * scale * scale, 3, 3, 3, dtype=torch.float32)
    for channel in range(3):
        weights[channel * scale * scale : (channel + 1) * scale * scale, channel] = single
    return weights


def normalize_winkynet_state_dict(state_dict: Mapping[str, Tensor]) -> dict[str, Tensor]:
    """Strip an optional EarlyCrop `net.` wrapper prefix and ignore non-model helper tensors."""
    has_net_prefix = "net.head.weight" in state_dict and "head.weight" not in state_dict
    cleaned: dict[str, Tensor] = {}
    for key, value in state_dict.items():
        if key.startswith("t_"):
            continue
        name = key[4:] if (has_net_prefix and key.startswith("net.")) else key
        if name.endswith("_fp16"):
            name = name[:-5]
        cleaned[name] = value
    return cleaned


class _WinkyNetConfig(TypedDict):
    dim: int
    blocks: int
    detail: int
    pre: int
    post: int
    scale: int
    fine: tuple[int, ...]
    full: int
    fused: bool


def _infer_winkynet_config(state: Mapping[str, Tensor]) -> _WinkyNetConfig:
    in_ch = int(state["head.weight"].shape[1])
    if in_ch != 3:
        raise ValueError(f"WinkyNet only supports 3 input channels, got {in_ch}")
    detail = int(state["head.weight"].shape[0])
    dim = int(state["to_half.weight"].shape[0])
    pre = get_seq_len(state, "pre")
    blocks = get_seq_len(state, "trunk")
    post = get_seq_len(state, "post")
    full = get_seq_len(state, "wide")
    is_fused = "trunk.0.local.fused.weight" in state

    if "up.0.weight" in state and "up.3.weight" in state:
        fine_a = int(state["up.0.weight"].shape[0]) // 4
        fine_b = int(state["up.3.weight"].shape[0]) // 4
        fine: tuple[int, ...] = (fine_a, fine_b)
        out_ch = int(state["tail.weight"].shape[0])
        scale = 4
    else:
        fine = ()
        scale, out_ch = get_scale_and_output_channels(int(state["tail.weight"].shape[0]), in_ch)

    if out_ch != 3:
        raise ValueError(f"WinkyNet only supports 3 output channels, got {out_ch}")

    return {
        "dim": dim,
        "blocks": blocks,
        "detail": detail,
        "pre": pre,
        "post": post,
        "scale": scale,
        "fine": fine,
        "full": full,
        "fused": is_fused,
    }


class WinkyNet(nn.Module):
    def __init__(
        self,
        dim: int = 128,
        blocks: int = 16,
        detail: int = 48,
        pre: int = 1,
        post: int = 2,
        scale: int = 4,
        fine: tuple[int, ...] = (),
        full: int = 0,
        *,
        fused: bool = True,
    ) -> None:
        super().__init__()
        if scale not in (2, 3, 4) or dim < 1 or blocks < 1 or detail < 1:
            raise ValueError("WinkyNet requires scale 2/3/4 and positive channel/block counts")
        if fine and (scale != 4 or len(fine) != 2):
            raise ValueError("WinkyNet fine tail requires scale=4 and a (fine_a, fine_b) pair")

        self.scale = scale
        self.gain = 1.0 if fused else 4.0
        self.head = nn.Conv2d(3, detail, 3, padding=1)
        self.pre = nn.Sequential(*(Detail(detail, fused=fused) for _ in range(pre)))
        self.to_half = nn.Conv2d(detail, dim, 2, stride=2)
        self.trunk = nn.Sequential(*(Block(dim, fused=fused) for _ in range(blocks)))
        self.to_full = nn.Sequential(nn.Conv2d(dim, detail * 4, 1), nn.PixelShuffle(2))
        self.post = nn.Sequential(*(Detail(detail, fused=fused) for _ in range(post)))
        self.wide = (
            nn.Sequential(*(Block(detail, fused=fused) for _ in range(full))) if full else None
        )
        self.shuffle = nn.PixelShuffle(scale)
        if fine:
            fine_a, fine_b = fine
            self.up: nn.Sequential | None = nn.Sequential(
                nn.Conv2d(detail, fine_a * 4, 3, padding=1),
                nn.PixelShuffle(2),
                nn.ReLU(),
                nn.Conv2d(fine_a, fine_b * 4, 3, padding=1),
                nn.PixelShuffle(2),
                nn.ReLU(),
            )
            self.tail = nn.Conv2d(fine_b, 3, 3, padding=1)
        else:
            self.up = None
            self.tail = nn.Conv2d(detail, 3 * scale * scale, 3, padding=1)
        self.register_buffer("base", bilinear_kernel(scale), persistent=False)

    def forward(self, x: Tensor) -> Tensor:
        h, w = x.shape[-2:]
        odd = not torch.onnx.is_in_onnx_export() and bool((h % 2) or (w % 2))
        if odd:
            mode = "reflect" if (h > 1 and w > 1) else "replicate"
            x = F.pad(x, (0, w % 2, 0, h % 2), mode=mode)
        centered = x - 0.45
        feat = self.pre(self.head(centered * self.gain if self.gain != 1.0 else centered))
        half = self.to_half(feat)
        feat = feat + self.to_full(self.trunk(half) + half)
        res = self.post(feat)
        if self.wide is not None:
            res = self.wide(res)
        res = self.shuffle(self.tail(res)) if self.up is None else self.tail(self.up(res))
        base_weight = (
            self.base
            if (self.base.dtype == x.dtype and self.base.device == x.device)
            else self.base.to(dtype=x.dtype, device=x.device)
        )
        out = res + self.shuffle(F.conv2d(F.pad(x, (1, 1, 1, 1), mode="replicate"), base_weight))
        return out[..., : h * self.scale, : w * self.scale] if odd else out

    @torch.no_grad()
    def fuse(self) -> WinkyNet:
        for module in list(self.modules()):
            if isinstance(module, RepConv3) and module.fused is None:
                module.fuse()
        if getattr(self, "gain", 1.0) != 1.0:
            self.head.weight.data.mul_(self.gain)
            self.gain = 1.0
        return self

    @classmethod
    def from_state_dict(cls, state_dict: Mapping[str, Tensor]) -> WinkyNet:
        state = normalize_winkynet_state_dict(state_dict)
        config = _infer_winkynet_config(state)
        model = cls(**config)
        dtypes = {t.dtype for t in state.values() if torch.is_floating_point(t)}
        if len(dtypes) == 1:
            target_dtype = next(iter(dtypes))
            if target_dtype in (torch.float16, torch.bfloat16):
                model = model.to(dtype=target_dtype)
        model.load_state_dict(state, strict=True)
        if not config["fused"]:
            model.fuse()
        return model.eval()


class WinkyNetArch(Architecture[WinkyNet]):
    def __init__(self) -> None:
        super().__init__(
            id="WinkyNet",
            name="WinkyNet",
            detect=KeyCondition.has_all(
                KeyCondition.has_all(*WINKYNET_DETECTION_KEYS),
                KeyCondition.has_any("trunk.0.local.fused.weight", "trunk.0.local.c3.weight"),
            ),
        )

    def load(self, state_dict: StateDict) -> ImageModelDescriptor[WinkyNet]:
        state = normalize_winkynet_state_dict(state_dict)
        config = _infer_winkynet_config(state)
        if config["fused"]:
            model = WinkyNet(**config)
        else:
            model = WinkyNet.from_state_dict(state)
            state = dict(model.state_dict())

        tags = [f"{config['dim']}dim", f"{config['blocks']}nb", f"{config['detail']}det"]

        return ImageModelDescriptor(
            model,
            state,
            architecture=self,
            purpose="SR",
            tags=tags,
            supports_half=True,
            supports_bfloat16=True,
            scale=config["scale"],
            input_channels=3,
            output_channels=3,
            size_requirements=SizeRequirements(minimum=2, multiple_of=2),
        )


def winkynet_support() -> ArchSupport:
    """WinkyNet for a Spandrel registry; checked after Spandrel's built-in architectures."""
    return ArchSupport.from_architecture(WinkyNetArch())


__all__ = [
    "WINKYNET_DETECTION_KEYS",
    "WinkyNet",
    "WinkyNetArch",
    "bilinear_kernel",
    "normalize_winkynet_state_dict",
    "winkynet_support",
]
