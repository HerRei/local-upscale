"""One-step VOSR inference with global noise and Gaussian latent blending.

Adapted from the Apache-2.0 VOSR reference inference by cswry/VOSR.
"""

from __future__ import annotations

import gc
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

from localsr.image_models.kandinsky_sr.lowmem import StreamedBlocks

if os.environ.get("LOCALSR_VOSR_LIGHT_IMPORTS", "1").strip() == "0":
    from localsr.image_models.kandinsky_sr.engine import _release_cached
else:
    from localsr.image_models.kandinsky_sr.safetensors_pread import (
        release_device_cache as _release_cached,
    )

from .attention import query_chunked_attention
from .dino import Attention as DinoAttention
from .dino import DinoVisionTransformer
from .dit import Attention as DiTAttention
from .dit import CrossAttention, LightningDiT, rotary_angles, rotate
from .tiling import AE_FACTOR, DIT_TILE, Grid, gaussian, latent_tiles, tiled_map
from .vae import QwenVAE
from .weights import (
    SafetensorsBlockStreamer,
    load_encoder,
    load_safetensors,
    load_safetensors_subset,
    validate_safetensors,
)

DEFAULT_SEED = 42
MATH_QUERY_ROWS = 256
DISK_TILE_CHUNK = 32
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
        dit: nn.Module | None,
        encoder: nn.Module | None,
        vae: nn.Module | None,
        device: torch.device,
        dtype: torch.dtype,
        *,
        vae_tile: int,
        offload: bool = False,
        stream_blocks: bool = False,
        stage_from_disk: bool = False,
        weight_paths: dict[str, Path] | None = None,
        use_mmap: bool = False,
        dit_factory: Callable[[], nn.Module] = LightningDiT,
        encoder_factory: Callable[[], nn.Module] = DinoVisionTransformer,
        vae_factory: Callable[[], nn.Module] = QwenVAE,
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
        self.stage_from_disk = stage_from_disk
        self.offload = offload or stream_blocks or stage_from_disk
        self.stream_blocks = stream_blocks or stage_from_disk
        self.host_block_bytes = 0
        self.math_sdpa = math_sdpa
        self.vision_size = vision_size
        self.mean = mean
        self.std = std
        self._mlx = mlx_backend
        self.mlx_bytes = int(mlx_backend.nbytes) if mlx_backend is not None else 0
        self._weight_paths = dict(weight_paths) if weight_paths is not None else None
        self._use_mmap = use_mmap
        self._dit_factory = dit_factory
        self._encoder_factory = encoder_factory
        self._vae_factory = vae_factory
        if stage_from_disk:
            if self._weight_paths is None:
                raise ValueError("Disk-staged VOSR requires weight_paths.")
        elif stream_blocks and self._mlx is None:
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

    def _vision_features_with(self, encoder: nn.Module, x: torch.Tensor) -> torch.Tensor:
        return encoder(self._vision_input(x, self.device))

    def _vision_features(self, x: torch.Tensor) -> torch.Tensor:
        assert self.encoder is not None
        return self._vision_features_with(self.encoder, x)

    def _apply_math_chunking(self, module: nn.Module) -> None:
        if not self.math_sdpa:
            return
        attention = partial(query_chunked_attention, rows=MATH_QUERY_ROWS)
        for child in module.modules():
            if isinstance(child, (DinoAttention, DiTAttention, CrossAttention)):
                child.attend = attention

    @contextmanager
    def _compute_context(self, *, math: bool, mixed: bool) -> Iterator[None]:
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
                cache_enabled=False,
            ),
        ):
            yield

    def _run_staged_from_disk(
        self,
        image: torch.Tensor,
        factor: int,
        *,
        seed: int,
        cancel_event: Event | None,
        on_step: Step | None,
        profile: StageProfile | None,
    ) -> tuple[torch.Tensor, Grid]:
        assert self._weight_paths is not None
        paths = self._weight_paths
        height, width = (edge * factor for edge in image.shape[-2:])
        source = F.interpolate(image, (height, width), mode="bicubic", antialias=True).clamp_(0, 1)
        ph, pw = output_shape(*image.shape[-2:], factor)
        lq = _pad(source, ph, pw).mul(2).sub_(1)

        lh, lw = ph // AE_FACTOR, pw // AE_FACTOR
        vae_grid = latent_tiles(lh, lw, self.vae_tile, dit=False) if self.vae_tile else None
        grid = latent_tiles(lh, lw)

        # Stage 1: load VAE -> encode tiles -> release VAE.
        if on_step:
            on_step("Encoding the photo", 0, vae_grid.count if vae_grid else 1)
        with (
            profile("vae_encode") if profile else nullcontext(),
            self._compute_context(math=True, mixed=False),
        ):
            with torch.device("meta"):
                vae = self._vae_factory()
            load_safetensors(vae, paths["vae"], self.device, torch.float32, cancel_event)
            vae.requires_grad_(False).eval()
            mean_dev = _rgb_stats(self.mean, self.device)
            inv_std_dev = _rgb_stats(self.std, self.device).reciprocal()
            try:
                if vae_grid is not None and vae_grid.count > 1:

                    def encode(
                        top: int,
                        left: int,
                        *,
                        _lq=lq,
                        _vae=vae,
                        _mean=mean_dev,
                        _inv_std=inv_std_dev,
                    ) -> torch.Tensor:
                        check_cancel(cancel_event)
                        edge = vae_grid.edge * AE_FACTOR
                        crop = _lq[
                            :,
                            :,
                            top * AE_FACTOR : top * AE_FACTOR + edge,
                            left * AE_FACTOR : left * AE_FACTOR + edge,
                        ]
                        return ((_vae.encode(crop.to(self.device)) - _mean) * _inv_std).cpu()

                    latent = tiled_map(
                        vae_grid, 1, (1, len(self.mean), lh, lw), torch.device("cpu"), encode
                    )
                else:
                    latent = ((vae.encode(lq.to(self.device)) - mean_dev) * inv_std_dev).cpu()
            finally:
                vae = None
                mean_dev = None
                inv_std_dev = None
                gc.collect()
                _release_cached(self.device)

        noise_device = self.device if self.device.type == "cuda" else torch.device("cpu")
        random = torch.Generator(device=noise_device).manual_seed(seed)
        noise = torch.randn(
            latent.shape, generator=random, device=noise_device, dtype=torch.float32
        ).cpu()

        # Stage 2: load DINOv2 encoder -> extract tile features -> release encoder and lq.
        features: dict[tuple[int, int], torch.Tensor] = {}
        if on_step:
            on_step("Reading visual features", 0, grid.count)
        with (
            profile("dino") if profile else nullcontext(),
            self._compute_context(math=self.math_sdpa, mixed=True),
        ):
            with torch.device("meta"):
                encoder = self._encoder_factory()
            load_encoder(encoder, paths["encoder"], self.device, self.dtype, cancel_event)
            encoder.requires_grad_(False).eval()
            self._apply_math_chunking(encoder)
            try:
                edge = grid.edge * AE_FACTOR
                for top in grid.tops:
                    for left in grid.lefts:
                        check_cancel(cancel_event)
                        y, x = top * AE_FACTOR, left * AE_FACTOR
                        crop = lq[:, :, y : y + edge, x : x + edge].to(self.device)
                        features[top, left] = self._vision_features_with(encoder, crop).cpu()
            finally:
                del encoder
                gc.collect()
                _release_cached(self.device)
        del lq

        # Stage 3: load non-block DiT + 1 block slot, stream blocks from disk block-outer/tile-inner.
        coords = [(top, left) for top in grid.tops for left in grid.lefts]
        with (
            profile("dit") if profile else nullcontext(),
            self._compute_context(math=self.math_sdpa, mixed=True),
        ):
            with torch.device("meta"):
                dit = self._dit_factory()
            num_blocks = len(dit.blocks)
            non_block_names = {name for name in dit.state_dict() if not name.startswith("blocks.")}
            block_slot = dit.blocks[0].to_empty(device=self.device).to(dtype=self.dtype)
            block_slot.requires_grad_(False).eval()
            dit.blocks = nn.ModuleList()
            load_safetensors_subset(
                dit, paths["transformer"], non_block_names, self.device, self.dtype, cancel_event
            )
            dit.requires_grad_(False).eval()
            self._apply_math_chunking(block_slot)
            slot_tensors = dict(block_slot.named_parameters())
            slot_tensors.update(dict(block_slot.named_buffers()))

            side = grid.edge // 2
            if grid.edge % 2:
                raise ValueError("VOSR DiT tiles must be square with even latent dimensions.")
            c = dit.t_embedder(torch.ones(1, device=self.device))
            cond = dit.t_block(c)
            rope = dit.feat_rope
            if side != dit.train_side:
                cos, sin = rotary_angles(side, dit.half_head, dit.train_side, self.device)
                rope = partial(rotate, cos=cos.to(self.dtype), sin=sin.to(self.dtype))

            if grid.count > 1:
                target_vel = torch.zeros(latent.shape, dtype=torch.float32)
                weight_cpu = gaussian(grid.edge, torch.device("cpu"))
                count_vel = torch.zeros_like(target_vel[:, :1])
            else:
                target_vel = None
                weight_cpu = None
                count_vel = None

            completed = 0
            velocity: torch.Tensor | None = None
            try:
                for start in range(0, len(coords), DISK_TILE_CHUNK):
                    chunk = coords[start : start + DISK_TILE_CHUNK]
                    xs: list[torch.Tensor] = []
                    zs: list[torch.Tensor] = []
                    for top, left in chunk:
                        check_cancel(cancel_event)
                        crop = (..., slice(top, top + grid.edge), slice(left, left + grid.edge))
                        inp = torch.cat((latent[crop], noise[crop]), dim=1).to(self.device)
                        xs.append(dit.x_embedder(inp).cpu())
                        cond_in = features.pop((top, left)).to(self.device)
                        zs.append(dit.mlp_ca(dit.layer_norm(cond_in)).cpu())
                        del inp, cond_in

                    with SafetensorsBlockStreamer(
                        paths["transformer"], use_mmap=self._use_mmap
                    ) as streamer:
                        for block_idx in range(num_blocks):
                            check_cancel(cancel_event)
                            streamer.load_block(block_idx, slot_tensors, self.dtype, cancel_event)
                            for idx in range(len(xs)):
                                check_cancel(cancel_event)
                                x_dev = xs[idx].to(self.device)
                                z_dev = zs[idx].to(self.device)
                                xs[idx] = block_slot(x_dev, cond, z_dev, rope).cpu()
                                del x_dev, z_dev

                    for (top, left), x_cpu in zip(chunk, xs, strict=True):
                        check_cancel(cancel_event)
                        out = dit.final_layer(x_cpu.to(self.device), c).reshape(
                            1, side, side, 2, 2, dit.channels
                        )
                        val = (
                            out.permute(0, 5, 1, 3, 2, 4)
                            .reshape(1, dit.channels, grid.edge, grid.edge)
                            .float()
                            .cpu()
                        )
                        if grid.count == 1:
                            velocity = val
                        else:
                            assert (
                                target_vel is not None
                                and count_vel is not None
                                and weight_cpu is not None
                            )
                            target_vel[:, :, top : top + grid.edge, left : left + grid.edge] += (
                                val * weight_cpu
                            )
                            count_vel[:, :, top : top + grid.edge, left : left + grid.edge] += (
                                weight_cpu
                            )
                        completed += 1
                        if on_step:
                            on_step("Upscaling with VOSR", completed, grid.count)
                    del xs, zs
                    _release_cached(self.device)
                if grid.count > 1:
                    assert target_vel is not None and count_vel is not None
                    velocity = target_vel.div_(count_vel)
            finally:
                del dit, block_slot, slot_tensors, c, cond, rope, features, target_vel, count_vel
                gc.collect()
                _release_cached(self.device)

        assert velocity is not None
        noise.sub_(velocity)
        del velocity, latent
        check_cancel(cancel_event)

        # Stage 4: load VAE -> decode tiles -> release VAE -> color align.
        if on_step:
            on_step("Decoding the photo", 0, vae_grid.count if vae_grid else 1)
        mean_cpu = _rgb_stats(self.mean, torch.device("cpu"))
        inv_std_cpu = _rgb_stats(self.std, torch.device("cpu")).reciprocal()
        noise.div_(inv_std_cpu).add_(mean_cpu)
        del mean_cpu, inv_std_cpu

        with (
            profile("vae_decode") if profile else nullcontext(),
            self._compute_context(math=True, mixed=False),
        ):
            with torch.device("meta"):
                vae = self._vae_factory()
            load_safetensors(vae, paths["vae"], self.device, torch.float32, cancel_event)
            vae.requires_grad_(False).eval()
            try:
                if vae_grid is not None and vae_grid.count > 1:

                    def decode(top: int, left: int, *, _noise=noise, _vae=vae) -> torch.Tensor:
                        check_cancel(cancel_event)
                        tile = _noise[
                            :, :, top : top + vae_grid.edge, left : left + vae_grid.edge
                        ].to(self.device)
                        return _vae.decode(tile).cpu()

                    decoded = tiled_map(vae_grid, AE_FACTOR, (1, 3, ph, pw), source.device, decode)
                else:
                    decoded = vae.decode(noise.to(self.device)).cpu()
            finally:
                vae = None
                noise = None
                gc.collect()
                _release_cached(self.device)

        check_cancel(cancel_event)
        pixels = decoded[:, :, :height, :width].mul_(0.5).add_(0.5)
        return _color_align(pixels, source)[0], grid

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
        if self.stage_from_disk:
            return self._run_staged_from_disk(
                image,
                factor,
                seed=seed,
                cancel_event=cancel_event,
                on_step=on_step,
                profile=profile,
            )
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
    stage_from_disk: bool = False,
    use_mmap: bool = False,
    cancel_event: Event | None = None,
) -> Vosr:
    with torch.device("meta"):
        dit = LightningDiT()
        encoder = DinoVisionTransformer()
        vae = QwenVAE()

    if stage_from_disk:
        validate_safetensors(vae, paths["vae"])
        validate_safetensors(dit, paths["transformer"])
        if not paths["encoder"].is_file():
            raise FileNotFoundError(f"Missing VOSR visual encoder file: {paths['encoder']}")
        del dit, encoder, vae
        return (
            Vosr(
                None,
                None,
                None,
                device,
                dtype,
                vae_tile=vae_tile,
                offload=True,
                stream_blocks=True,
                stage_from_disk=True,
                weight_paths=paths,
                use_mmap=use_mmap,
                math_sdpa=math_sdpa,
            )
            .requires_grad_(False)
            .eval()
        )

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
