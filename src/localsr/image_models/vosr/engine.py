"""One-step VOSR inference with global noise and Gaussian latent blending.

Adapted from the Apache-2.0 VOSR reference inference by cswry/VOSR.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager, nullcontext, suppress
from functools import partial
from pathlib import Path
from threading import Event
from typing import Any

import torch
from torch import nn
from torch.nn import functional as F
from torch.nn.attention import SDPBackend, sdpa_kernel

from localsr.image_models.kandinsky_sr.engine import _release_cached
from localsr.image_models.kandinsky_sr.lowmem import StreamedBlocks

from .attention import query_chunked_attention
from .dino import Attention as DinoAttention
from .dino import DinoVisionTransformer
from .dit import Attention as DiTAttention
from .dit import CrossAttention, LightningDiT
from .tiling import AE_FACTOR, DIT_TILE, Grid, latent_tiles, tiled_map
from .vae import QwenVAE
from .weights import load_encoder, load_safetensors

DEFAULT_SEED = 42
MATH_QUERY_ROWS = 256
logger = logging.getLogger(__name__)
LATENT_MEAN = (
    -0.7571,
    -0.7089,
    -0.9113,
    0.1075,
    -0.1745,
    0.9653,
    -0.1517,
    1.5508,
    0.4134,
    -0.0715,
    0.5517,
    -0.3632,
    -0.1922,
    -0.9497,
    0.2503,
    -0.2921,
)
LATENT_STD = (
    2.8184,
    1.4541,
    2.3275,
    2.6558,
    1.2196,
    1.7708,
    2.6052,
    2.0743,
    3.2687,
    2.1526,
    2.8652,
    1.5579,
    1.6382,
    1.1253,
    2.8251,
    1.916,
)

Step = Callable[[str, int, int], None]
StageProfile = Callable[[str], AbstractContextManager[None]]


def check_cancel(cancel_event: Event | None) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise InterruptedError("Cancelled during VOSR inference.")


def output_shape(height: int, width: int, factor: int) -> tuple[int, int]:
    return max(16, -(-height * factor // 16) * 16), max(16, -(-width * factor // 16) * 16)


def _pad(pixels: torch.Tensor, height: int, width: int) -> torch.Tensor:
    h, w = pixels.shape[-2:]
    mode = "reflect" if height - h < h and width - w < w else "replicate"
    return F.pad(pixels, (0, width - w, 0, height - h), mode=mode)


def _rgb_stats(values: tuple[float, ...], device: torch.device) -> torch.Tensor:
    return torch.tensor(values, dtype=torch.float32, device=device)[None, :, None, None]


def _color_align(decoded: torch.Tensor, source: torch.Tensor) -> torch.Tensor:
    # The reference's wavelet correction replaces only the low frequencies (sigma 5).
    # Reflect the samples at the image edges as in the reference's OpenCV Gaussian.
    import cv2

    difference = (source - decoded)[0].cpu().permute(1, 2, 0).contiguous().numpy()
    low = cv2.GaussianBlur(difference, (0, 0), 5)
    return (decoded.cpu() + torch.from_numpy(low).permute(2, 0, 1)[None]).clamp_(0, 1)


class Vosr(nn.Module):
    tile_size = DIT_TILE

    def __init__(
        self,
        dit: nn.Module,
        encoder: nn.Module,
        vae: nn.Module,
        device: torch.device,
        dtype: torch.dtype,
        *,
        vae_tile: int,
        offload: bool = False,
        stream_blocks: bool = False,
        math_sdpa: bool = False,
        vision_size: int = 448,
        mean: tuple[float, ...] = LATENT_MEAN,
        std: tuple[float, ...] = LATENT_STD,
        mlx_backend: Any = None,
    ):
        super().__init__()
        self.dit = dit
        self.encoder = encoder
        self.vae = vae
        self.device = device
        self.dtype = dtype
        self.vae_tile = vae_tile
        self.offload = offload or stream_blocks
        self.stream_blocks = stream_blocks
        self.host_block_bytes = 0
        self.math_sdpa = math_sdpa
        self.vision_size = vision_size
        self.mean = mean
        self.std = std
        self._mlx = mlx_backend
        self.mlx_bytes = int(mlx_backend.nbytes) if mlx_backend is not None else 0
        if stream_blocks and self._mlx is None:
            self._stream_dit_blocks()

    def _stream_dit_blocks(self) -> None:
        blocks = self.dit.blocks
        self.host_block_bytes = sum(
            tensor.numel() * tensor.element_size() for tensor in blocks.state_dict().values()
        )
        if self.math_sdpa:
            attention = partial(query_chunked_attention, rows=MATH_QUERY_ROWS)
            for model in (self.dit, self.encoder):
                for module in model.modules():
                    if isinstance(module, (DinoAttention, DiTAttention, CrossAttention)):
                        module.attend = attention
        for child in self.dit.children():
            if child is not blocks:
                child.to(device=self.device)
        self.dit.blocks = StreamedBlocks(blocks, self.device)

    @contextmanager
    def _stage(self, module: nn.Module, *, math: bool, mixed: bool) -> Iterator[None]:
        streamed = self.stream_blocks and module is self.dit
        visiting = self.offload and not streamed
        try:
            if visiting:
                module.to(device=self.device)
            kernel = (
                sdpa_kernel(SDPBackend.MATH)
                if math and self.device.type in ("cuda", "mps")
                else nullcontext()
            )
            with (
                kernel,
                torch.autocast(
                    device_type=self.device.type,
                    dtype=self.dtype,
                    enabled=mixed and self.dtype != torch.float32,
                    cache_enabled=not streamed,
                ),
            ):
                yield
        except BaseException:
            if streamed and self.device.type == "cuda":
                # A failing block can leave the next copy queued on the side
                # stream. Drain it before the worker can evict the pipeline.
                with suppress(RuntimeError):
                    torch.cuda.synchronize(self.device)
            raise
        finally:
            if visiting:
                module.to(device="cpu")
                _release_cached(self.device)

    def _vision_input(self, x: torch.Tensor, target: torch.device) -> torch.Tensor:
        rgb = (x * 0.5 + 0.5) * 255.0 / 255.0
        rgb = F.interpolate(rgb, (self.vision_size, self.vision_size), mode="bicubic").clamp_(0, 1)
        mean = _rgb_stats((0.485, 0.456, 0.406), target)
        std = _rgb_stats((0.229, 0.224, 0.225), target)
        return (rgb - mean) / std

    def _vision_features(self, x: torch.Tensor) -> torch.Tensor:
        return self.encoder(self._vision_input(x, self.device))

    def _run_mlx(
        self,
        source: torch.Tensor,
        height: int,
        width: int,
        ph: int,
        pw: int,
        seed: int,
        cancel_event: Event | None,
        on_step: Step | None,
        profile: StageProfile | None,
    ) -> tuple[torch.Tensor, Grid]:
        mlx = self._mlx
        assert mlx is not None
        cpu = torch.device("cpu")
        lq = _pad(source, ph, pw).mul(2).sub_(1)
        lh, lw = ph // AE_FACTOR, pw // AE_FACTOR
        mean = _rgb_stats(self.mean, cpu)
        inverse_std = _rgb_stats(self.std, cpu).reciprocal()
        vae_grid = latent_tiles(lh, lw, self.vae_tile, dit=False) if self.vae_tile else None
        grid = latent_tiles(lh, lw)
        if on_step:
            on_step("Encoding the photo", 0, vae_grid.count if vae_grid else 1)

        def encode_mlx(top: int, left: int) -> torch.Tensor:
            check_cancel(cancel_event)
            edge = vae_grid.edge * AE_FACTOR
            crop = lq[
                :,
                :,
                top * AE_FACTOR : top * AE_FACTOR + edge,
                left * AE_FACTOR : left * AE_FACTOR + edge,
            ]
            return (mlx.encode_vae(crop) - mean) * inverse_std

        def encode_torch(top: int, left: int) -> torch.Tensor:
            check_cancel(cancel_event)
            edge = vae_grid.edge * AE_FACTOR
            crop = lq[
                :,
                :,
                top * AE_FACTOR : top * AE_FACTOR + edge,
                left * AE_FACTOR : left * AE_FACTOR + edge,
            ]
            return (self.vae.encode(crop.to(self.device)).cpu() - mean) * inverse_std

        if mlx.vae is not None:
            with profile("vae_encode") if profile else nullcontext():
                if vae_grid is not None and vae_grid.count > 1:
                    latent = tiled_map(vae_grid, 1, (1, len(self.mean), lh, lw), cpu, encode_mlx)
                else:
                    latent = (mlx.encode_vae(lq) - mean) * inverse_std
            mlx.clear_cache()
        else:
            with (
                profile("vae_encode") if profile else nullcontext(),
                self._stage(self.vae, math=True, mixed=False),
            ):
                if vae_grid is not None and vae_grid.count > 1:
                    latent = tiled_map(vae_grid, 1, (1, len(self.mean), lh, lw), cpu, encode_torch)
                else:
                    latent = (self.vae.encode(lq.to(self.device)).cpu() - mean) * inverse_std
            _release_cached(self.device)

        random = torch.Generator(device=cpu).manual_seed(seed)
        noise = torch.randn(latent.shape, generator=random, device=cpu, dtype=torch.float32)

        def crop_at(top: int, left: int):
            return (..., slice(top, top + grid.edge), slice(left, left + grid.edge))

        completed = 0

        def predict(top: int, left: int) -> torch.Tensor:
            nonlocal completed
            check_cancel(cancel_event)
            edge = grid.edge * AE_FACTOR
            y, x = top * AE_FACTOR, left * AE_FACTOR
            norm_rgb = self._vision_input(lq[:, :, y : y + edge, x : x + edge], cpu)
            crop = crop_at(top, left)
            x_cat = torch.cat((latent[crop], noise[crop]), dim=1)
            if profile is not None:
                with profile("dino"):
                    cond = mlx.encode_vision(norm_rgb)
                with profile("dit"):
                    values = mlx.run_dit(x_cat, cond)
            else:
                values = mlx.run_vision_and_dit(norm_rgb, x_cat)
            completed += 1
            if on_step:
                on_step("Upscaling with VOSR", completed, grid.count)
            return values

        velocity = tiled_map(grid, 1, latent.shape, cpu, predict)
        lq = None
        noise.sub_(velocity)
        del velocity
        latent = None
        check_cancel(cancel_event)
        mlx.clear_cache()

        if on_step:
            on_step("Decoding the photo", 0, vae_grid.count if vae_grid else 1)
        noise.div_(inverse_std).add_(mean)

        def decode_mlx(top: int, left: int) -> torch.Tensor:
            check_cancel(cancel_event)
            return mlx.decode_vae(
                noise[:, :, top : top + vae_grid.edge, left : left + vae_grid.edge]
            )

        def decode_torch(top: int, left: int) -> torch.Tensor:
            check_cancel(cancel_event)
            return self.vae.decode(
                noise[:, :, top : top + vae_grid.edge, left : left + vae_grid.edge].to(self.device)
            ).cpu()

        if mlx.vae is not None:
            with profile("vae_decode") if profile else nullcontext():
                if vae_grid is not None and vae_grid.count > 1:
                    decoded = tiled_map(vae_grid, AE_FACTOR, (1, 3, ph, pw), cpu, decode_mlx)
                else:
                    decoded = mlx.decode_vae(noise)
            mlx.clear_cache()
        else:
            with (
                profile("vae_decode") if profile else nullcontext(),
                self._stage(self.vae, math=True, mixed=False),
            ):
                if vae_grid is not None and vae_grid.count > 1:
                    decoded = tiled_map(vae_grid, AE_FACTOR, (1, 3, ph, pw), cpu, decode_torch)
                else:
                    decoded = self.vae.decode(noise.to(self.device)).cpu()
            _release_cached(self.device)
        check_cancel(cancel_event)
        pixels = decoded[:, :, :height, :width].mul_(0.5).add_(0.5)
        return _color_align(pixels, source)[0], grid

    @torch.inference_mode()
    def run(
        self,
        image: torch.Tensor,
        factor: int,
        *,
        seed: int = DEFAULT_SEED,
        cancel_event: Event | None = None,
        on_step: Step | None = None,
        profile: StageProfile | None = None,
    ) -> tuple[torch.Tensor, Grid]:
        if factor not in (2, 4):
            raise ValueError("VOSR 2.0 enlarges photos at 2× or 4×.")
        check_cancel(cancel_event)
        image = image[:3].expand(3, -1, -1).unsqueeze(0).float().cpu()
        height, width = (edge * factor for edge in image.shape[-2:])
        source = F.interpolate(image, (height, width), mode="bicubic", antialias=True).clamp_(0, 1)
        ph, pw = output_shape(*image.shape[-2:], factor)
        if self._mlx is not None and (
            os.environ.get("LOCALSR_VOSR_MLX", "1") != "0"
            or next(self.dit.parameters()).device.type == "meta"
        ):
            return self._run_mlx(
                source, height, width, ph, pw, seed, cancel_event, on_step, profile
            )
        input_device = source.device if self.offload else self.device
        lq = _pad(source, ph, pw).to(device=input_device).mul(2).sub_(1)

        lh, lw = ph // AE_FACTOR, pw // AE_FACTOR
        mean = _rgb_stats(self.mean, self.device)
        inverse_std = _rgb_stats(self.std, self.device).reciprocal()
        vae_grid = latent_tiles(lh, lw, self.vae_tile, dit=False) if self.vae_tile else None
        grid = latent_tiles(lh, lw)
        if on_step:
            on_step("Encoding the photo", 0, vae_grid.count if vae_grid else 1)

        def encode(top: int, left: int) -> torch.Tensor:
            check_cancel(cancel_event)
            edge = vae_grid.edge * AE_FACTOR
            crop = lq[
                :,
                :,
                top * AE_FACTOR : top * AE_FACTOR + edge,
                left * AE_FACTOR : left * AE_FACTOR + edge,
            ]
            return (self.vae.encode(crop.to(self.device)) - mean) * inverse_std

        with (
            profile("vae_encode") if profile else nullcontext(),
            self._stage(self.vae, math=True, mixed=False),
        ):
            if vae_grid is not None and vae_grid.count > 1:
                latent = tiled_map(vae_grid, 1, (1, len(self.mean), lh, lw), self.device, encode)
            else:
                latent = (self.vae.encode(lq.to(self.device)) - mean) * inverse_std
        _release_cached(self.device)

        noise_device = self.device if self.device.type == "cuda" else torch.device("cpu")
        random = torch.Generator(device=noise_device).manual_seed(seed)
        noise = torch.randn(
            latent.shape, generator=random, device=noise_device, dtype=torch.float32
        ).to(self.device)

        def crop_at(top: int, left: int):
            return (..., slice(top, top + grid.edge), slice(left, left + grid.edge))

        # The staged plans keep the padded RGB photo and DINO features on the
        # host. Resident inference uses one feature tile at a time.
        features: dict[tuple[int, int], torch.Tensor] = {}

        def vision(top: int, left: int) -> torch.Tensor:
            edge = grid.edge * AE_FACTOR
            y, x = top * AE_FACTOR, left * AE_FACTOR
            return self._vision_features(lq[:, :, y : y + edge, x : x + edge].to(self.device))

        if self.offload:
            if on_step:
                on_step("Reading visual features", 0, grid.count)
            with (
                profile("dino") if profile else nullcontext(),
                self._stage(self.encoder, math=self.math_sdpa, mixed=True),
            ):
                for top in grid.tops:
                    for left in grid.lefts:
                        check_cancel(cancel_event)
                        features[top, left] = vision(top, left).cpu()
            del lq

        completed = 0

        def predict(top: int, left: int) -> torch.Tensor:
            nonlocal completed
            check_cancel(cancel_event)
            if self.offload:
                condition = features.pop((top, left)).to(device=self.device)
            else:
                with profile("dino") if profile else nullcontext():
                    condition = vision(top, left)
            crop = crop_at(top, left)
            with profile("dit") if profile and not self.offload else nullcontext():
                values = self.dit(torch.cat((latent[crop], noise[crop]), dim=1), condition).float()
            completed += 1
            if on_step:
                on_step("Upscaling with VOSR", completed, grid.count)
            return values

        with (
            profile("dit") if profile and self.offload else nullcontext(),
            self._stage(self.dit, math=self.math_sdpa, mixed=True),
        ):
            # The one-step flow moves from t=1 to t=0.
            velocity = tiled_map(grid, 1, latent.shape, self.device, predict)
        if not self.offload:
            del lq
        noise.sub_(velocity)
        del velocity
        latent = None
        check_cancel(cancel_event)
        _release_cached(self.device)

        if on_step:
            on_step("Decoding the photo", 0, vae_grid.count if vae_grid else 1)
        noise.div_(inverse_std).add_(mean)

        def decode(top: int, left: int) -> torch.Tensor:
            check_cancel(cancel_event)
            return self.vae.decode(
                noise[:, :, top : top + vae_grid.edge, left : left + vae_grid.edge]
            ).cpu()

        with (
            profile("vae_decode") if profile else nullcontext(),
            self._stage(self.vae, math=True, mixed=False),
        ):
            if vae_grid is not None and vae_grid.count > 1:
                decoded = tiled_map(vae_grid, AE_FACTOR, (1, 3, ph, pw), source.device, decode)
            else:
                decoded = self.vae.decode(noise).cpu()
        check_cancel(cancel_event)
        pixels = decoded[:, :, :height, :width].mul_(0.5).add_(0.5)
        return _color_align(pixels, source)[0], grid


def _try_load_mlx(
    paths: dict[str, Path],
    device: torch.device,
    dtype: torch.dtype,
    *,
    stream_blocks: bool,
    cancel_event: Event | None,
) -> Any:
    if device.type != "mps" or stream_blocks or os.environ.get("LOCALSR_VOSR_MLX", "1") == "0":
        return None
    try:
        import mlx.core as mx

        from .mlx_models import (
            MLXVosrBackend,
            mlx_vosr_dtype,
            mlx_vosr_enabled,
            mlx_vosr_vae_dtype,
            mlx_vosr_vae_enabled,
        )

        if not mlx_vosr_enabled() or not mx.is_available(mx.gpu):
            return None
        return MLXVosrBackend.from_bundle_paths(
            paths,
            dtype=mlx_vosr_dtype(dtype),
            vae_dtype=mlx_vosr_vae_dtype(),
            load_vae=mlx_vosr_vae_enabled(),
            cancel_event=cancel_event,
        )
    except InterruptedError:
        raise
    except Exception as exc:
        logger.warning("VOSR MLX load fell back to PyTorch MPS: %s", exc)
        return None


def load_bundle(
    paths: dict[str, Path],
    device: torch.device,
    dtype: torch.dtype,
    *,
    vae_tile: int,
    offload: bool,
    math_sdpa: bool,
    stream_blocks: bool = False,
    cancel_event: Event | None = None,
) -> Vosr:
    with torch.device("meta"):
        dit = LightningDiT()
        encoder = DinoVisionTransformer()
        vae = QwenVAE()

    mlx_backend = _try_load_mlx(
        paths, device, dtype, stream_blocks=stream_blocks, cancel_event=cancel_event
    )
    if mlx_backend is not None:
        if mlx_backend.vae is None:
            store_on = torch.device("cpu") if offload or stream_blocks else device
            load_safetensors(vae, paths["vae"], store_on, torch.float32, cancel_event)
        return (
            Vosr(
                dit,
                encoder,
                vae,
                device,
                dtype,
                vae_tile=vae_tile,
                offload=offload,
                stream_blocks=stream_blocks,
                math_sdpa=math_sdpa,
                mlx_backend=mlx_backend,
            )
            .requires_grad_(False)
            .eval()
        )

    store_on = torch.device("cpu") if offload or stream_blocks else device
    load_safetensors(vae, paths["vae"], store_on, torch.float32, cancel_event)
    load_encoder(encoder, paths["encoder"], store_on, dtype, cancel_event)
    load_safetensors(dit, paths["transformer"], store_on, dtype, cancel_event)
    return (
        Vosr(
            dit,
            encoder,
            vae,
            device,
            dtype,
            vae_tile=vae_tile,
            offload=offload,
            stream_blocks=stream_blocks,
            math_sdpa=math_sdpa,
        )
        .requires_grad_(False)
        .eval()
    )
