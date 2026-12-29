"""Offline Steppe 2.1 Recursive pipeline with bounded AyVAE tiling, offload, and latent tiling."""

from __future__ import annotations

import math
from collections.abc import Callable, Iterator
from contextlib import contextmanager, nullcontext
from pathlib import Path
from threading import Event

import torch
from torch import nn
from torch.nn import functional as F
from torch.nn.attention import SDPBackend, sdpa_kernel

from localsr.image_models.kandinsky_sr.safetensors_pread import (
    release_device_cache as _release_cached,
)

from .ay_transformer import SteppeAyTransformer
from .ayvae import COMPRESSION, RGB_CHANNELS, AyVAE, load_ayvae
from .flux_transformer import WINDOW_SIZE
from .model import SteppeUpscaler, load_upscaler_file
from .sampling import UpscaleSettings

DEFAULT_SEED = 200
DEFAULT_HFF = -1.0
DEFAULT_GUIDANCE = 1.0
DEFAULT_MAX_TARGET_CELLS = 512

StepCallback = Callable[[str, int, int], None]
DecodedTileObserver = Callable[[torch.Tensor, int, int, int, int], None]


def check_cancel(cancel_event: Event | None) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise InterruptedError("Cancelled during Steppe inference.")


def _tile_grid(max_target_cells: int) -> tuple[int, int]:
    """Return (src_core, src_halo) so 4-cell-aligned source tiles stay <= max_target_cells // 2."""
    max_src = max(8, (max_target_cells // 2 // 4) * 4)
    if max_src <= 8:
        return 6, 1
    if max_src < 24:
        halo = 2
        return max(4, ((max_src - 2 * halo) // 4) * 4), halo
    halo = min(16, max(4, ((max_src // 8) // 4) * 4))
    core = max(8, ((max_src - 2 * halo) // 8) * 8)
    return core, halo


def _source_tile_spans(length: int, core: int, halo: int) -> list[tuple[int, int]]:
    """Return 4-cell-aligned source spans (8-cell-aligned in 2x target latents) covering [0, length)."""
    tile = min(length, ((core + 2 * halo + 3) // 4) * 4)
    if length <= tile:
        return [(0, length)]
    stride = max(4, ((tile - 2 * halo) // 4) * 4)
    spans: list[tuple[int, int]] = []
    start = 0
    while start + tile < length:
        spans.append((start, start + tile))
        start += stride
    last_start = max(0, ((length - tile + 3) // 4) * 4)
    if spans and last_start <= spans[-1][0]:
        spans[-1] = (spans[-1][0], length)
    else:
        spans.append((last_start, length))
    return spans


def _raised_cosine_axis(
    target_start: int,
    target_end: int,
    full_target_len: int,
    prev_target_end: int | None,
    next_target_start: int | None,
) -> torch.Tensor:
    """1-D partition-of-unity raised-cosine weights over exact adjacent tile overlaps."""
    length = target_end - target_start
    weight = torch.ones(length, dtype=torch.float32)
    if target_start > 0 and prev_target_end is not None and prev_target_end > target_start:
        ramp = min(length, prev_target_end - target_start)
        t = (torch.arange(ramp, dtype=torch.float32) + 0.5) / float(ramp)
        weight[:ramp] = 0.5 - 0.5 * torch.cos(math.pi * t)
    if (
        target_end < full_target_len
        and next_target_start is not None
        and next_target_start < target_end
    ):
        ramp = min(length, target_end - next_target_start)
        t = (torch.arange(ramp, dtype=torch.float32) + 0.5) / float(ramp)
        weight[length - ramp :] *= 0.5 + 0.5 * torch.cos(math.pi * t)
    return weight


class SteppePipeline(nn.Module):
    """Wrap AyVAE-2D and a Steppe Recursive 1-step transformer for 2x and 4x photo upscaling."""

    def __init__(
        self,
        vae: AyVAE,
        upscaler: SteppeUpscaler,
        device: torch.device,
        dtype: torch.dtype,
        *,
        vae_tile: int,
        vae_budget_bytes: int,
        offload: bool = False,
        math_sdpa: bool = False,
    ) -> None:
        super().__init__()
        if vae_tile < COMPRESSION:
            raise ValueError(
                f"Steppe AyVAE tile_size must be an explicit pixel size >= 8, got {vae_tile}"
            )
        self.vae = vae
        self.vae.memory_budget = float(vae_budget_bytes)
        self.add_module("_vae_modules", nn.ModuleDict(vae.components))
        self.transformer = upscaler.model
        self.upscaler = upscaler
        self.device = device
        self.dtype = dtype
        self.vae_tile = int(vae_tile)
        self.vae_budget_bytes = int(vae_budget_bytes)
        self.offload = bool(offload)
        self.math_sdpa = bool(math_sdpa)

    @contextmanager
    def _stage(self, target_kind: str) -> Iterator[None]:
        if self.offload:
            if target_kind == "vae":
                self.vae.to(self.device)
            else:
                self.transformer.to(self.device)
        kernel = (
            sdpa_kernel(SDPBackend.MATH)
            if self.math_sdpa and self.device.type in ("cuda", "mps")
            else nullcontext()
        )
        try:
            with kernel:
                yield
        finally:
            if self.offload:
                if target_kind == "vae":
                    self.vae.to("cpu")
                else:
                    self.transformer.to("cpu")
                _release_cached(self.device)

    def _prewarm_opaque_canvases(
        self,
        lh: int,
        lw: int,
        passes: int,
        max_target_cells: int,
    ) -> None:
        """Warm the tiny opaque reference canvases on GPU while AyVAE is resident on the device."""
        cur_h, cur_w = lh, lw
        sizes: set[tuple[int, int]] = set()
        for _ in range(passes):
            th, tw = cur_h * 2, cur_w * 2
            pad_th = th + (-th % WINDOW_SIZE)
            pad_tw = tw + (-tw % WINDOW_SIZE)
            sizes.add((cur_h, cur_w))
            sizes.add((pad_th // 2, pad_tw // 2))
            sizes.add((th, tw))
            sizes.add((pad_th, pad_tw))
            if max(th, tw) > max_target_cells:
                src_core, src_halo = _tile_grid(max_target_cells)
                for y0, y1 in _source_tile_spans(cur_h, src_core, src_halo):
                    for x0, x1 in _source_tile_spans(cur_w, src_core, src_halo):
                        sub_h, sub_w = y1 - y0, x1 - x0
                        sub_th = sub_h * 2
                        sub_tw = sub_w * 2
                        sub_pad_th = sub_th + (-sub_th % WINDOW_SIZE)
                        sub_pad_tw = sub_tw + (-sub_tw % WINDOW_SIZE)
                        sizes.add((sub_h, sub_w))
                        sizes.add((sub_pad_th // 2, sub_pad_tw // 2))
                        sizes.add((sub_th, sub_tw))
                        sizes.add((sub_pad_th, sub_pad_tw))
            cur_h, cur_w = th, tw
        for h_cells, w_cells in sizes:
            if self.vae.needs_opaque_reference(h_cells, w_cells):
                self.vae.opaque_region(h_cells, w_cells, 0, 1, 0, 1, self.device)

    def _upscale_once(
        self,
        codes: torch.Tensor,
        settings: UpscaleSettings,
        *,
        max_target_cells: int,
        cancel_event: Event | None,
        on_step: StepCallback | None,
        pass_label: str,
    ) -> torch.Tensor:
        check_cancel(cancel_event)
        sh, sw = codes.shape[-2:]
        th, tw = sh * 2, sw * 2
        resolved = self.upscaler.resolve_settings(settings)
        if max(th, tw) <= max_target_cells or not isinstance(
            self.upscaler.model, SteppeAyTransformer
        ):
            if on_step:
                on_step(pass_label, 0, 1)
            result = self.upscaler.upscale(
                codes,
                resolved,
                device=self.device,
                on_pass=lambda: check_cancel(cancel_event),
            )
            if on_step:
                on_step(pass_label, 1, 1)
            return result

        src_core, src_halo = _tile_grid(max_target_cells)
        row_spans = _source_tile_spans(sh, src_core, src_halo)
        col_spans = _source_tile_spans(sw, src_core, src_halo)
        total_tiles = len(row_spans) * len(col_spans)
        if on_step:
            on_step(pass_label, 0, total_tiles)

        pad_th = th + (-th % WINDOW_SIZE) + WINDOW_SIZE
        pad_tw = tw + (-tw % WINDOW_SIZE) + WINDOW_SIZE
        generator = torch.Generator().manual_seed(resolved.seed)
        global_noise = torch.randn((1, codes.shape[1], pad_th, pad_tw), generator=generator)

        opaque_whole = not bool(codes[:, RGB_CHANNELS:].any())
        accum = torch.zeros((1, codes.shape[1], th, tw), dtype=torch.float32)
        weights = torch.zeros((1, 1, th, tw), dtype=torch.float32)
        done = 0
        for r_idx, (y0, y1) in enumerate(row_spans):
            ty0, ty1 = y0 * 2, y1 * 2
            prev_ty1 = row_spans[r_idx - 1][1] * 2 if r_idx > 0 else None
            next_ty0 = row_spans[r_idx + 1][0] * 2 if r_idx + 1 < len(row_spans) else None
            wy = _raised_cosine_axis(ty0, ty1, th, prev_ty1, next_ty0)
            for c_idx, (x0, x1) in enumerate(col_spans):
                check_cancel(cancel_event)
                tx0, tx1 = x0 * 2, x1 * 2
                prev_tx1 = col_spans[c_idx - 1][1] * 2 if c_idx > 0 else None
                next_tx0 = col_spans[c_idx + 1][0] * 2 if c_idx + 1 < len(col_spans) else None
                wx = _raised_cosine_axis(tx0, tx1, tw, prev_tx1, next_tx0)

                sub_codes = codes[:, :, y0:y1, x0:x1]
                sub_th, sub_tw = ty1 - ty0, tx1 - tx0
                sub_pad_th = sub_th + (-sub_th % WINDOW_SIZE)
                sub_pad_tw = sub_tw + (-sub_tw % WINDOW_SIZE)
                sub_noise = global_noise[:, :, ty0 : ty0 + sub_pad_th, tx0 : tx0 + sub_pad_tw]

                tile_out = self.upscaler.model.run_single_with_noise(
                    sub_codes,
                    sub_noise,
                    resolved,
                    self.device,
                    lambda: check_cancel(cancel_event),
                    force_opaque=opaque_whole,
                )
                w2d = wy[None, None, :, None] * wx[None, None, None, :]
                accum[:, :, ty0:ty1, tx0:tx1].add_(tile_out * w2d)
                weights[:, :, ty0:ty1, tx0:tx1].add_(w2d)
                done += 1
                if on_step:
                    on_step(pass_label, done, total_tiles)

        del global_noise
        return accum.div_(weights)

    @torch.inference_mode()
    def run(
        self,
        image: torch.Tensor,
        factor: int,
        *,
        alpha: torch.Tensor | None = None,
        seed: int = DEFAULT_SEED,
        hff: float = DEFAULT_HFF,
        guidance: float = DEFAULT_GUIDANCE,
        max_target_cells: int = DEFAULT_MAX_TARGET_CELLS,
        assemble: bool = True,
        cancel_event: Event | None = None,
        on_step: StepCallback | None = None,
        on_decode_tile_started: Callable[[int, int], None] | None = None,
        on_decode_tile_done: DecodedTileObserver | None = None,
    ) -> tuple[torch.Tensor | None, int]:
        """Encode RGB(+A), upscale latents 1x (2x) or 2x (4x), and decode with TeacherDecoder.

        When ``assemble=True``, returns ``(decoded_hwc_cropped_cpu, decode_tile_count)`` where
        ``decoded_hwc_cropped_cpu`` has shape ``[H*factor, W*factor, 3 or 4]`` in ``[0, 1]``.
        When ``assemble=False``, passes each decoded tile directly to ``on_decode_tile_done``
        without allocating a full-image float32 tensor and returns ``(None, decode_tile_count)``.
        """
        if factor not in (2, 4):
            raise ValueError("Steppe 2.1 enlarges photos at 2x or 4x.")
        check_cancel(cancel_event)

        rgb = image[:3].expand(3, -1, -1).unsqueeze(0).float().clamp(0.0, 1.0).cpu()
        height, width = (int(edge) for edge in rgb.shape[-2:])
        pad_h = -height % COMPRESSION
        pad_w = -width % COMPRESSION
        if pad_h or pad_w:
            rgb = F.pad(rgb, (0, pad_w, 0, pad_h), mode="replicate")

        has_alpha = alpha is not None
        alpha_padded: torch.Tensor | None = None
        if alpha is not None:
            a = alpha
            if a.ndim == 2:
                a = a[None, None]
            elif a.ndim == 3:
                a = a[:1][None]
            a = a.float().clamp(0.0, 1.0).cpu()
            if a.shape[-2:] != (height, width):
                raise ValueError(
                    f"Alpha dimensions {tuple(a.shape[-2:])} do not match RGB {(height, width)}."
                )
            alpha_padded = (
                F.pad(a, (0, pad_w, 0, pad_h), mode="replicate") if (pad_h or pad_w) else a
            )

        lh = (height + pad_h) // COMPRESSION
        lw = (width + pad_w) // COMPRESSION
        passes = 1 if factor == 2 else 2

        with self._stage("vae"):
            enc_device = self.vae.device("encoder")
            enc_tiles = self.vae.tile_count("encoder", enc_device, self.vae_tile, lh, lw)
            if has_alpha:
                enc_tiles *= 2
            if on_step:
                on_step("Encoding the photo", 0, enc_tiles)
            self.vae.tile_callback = lambda: check_cancel(cancel_event)
            try:
                codes = self.vae.encode(
                    rgb, alpha_padded, tile_size=self.vae_tile, output_device="cpu"
                )
                self._prewarm_opaque_canvases(lh, lw, passes, max_target_cells)
            finally:
                self.vae.tile_callback = None
        del rgb, alpha_padded
        if not self.offload:
            _release_cached(self.device)

        settings = UpscaleSettings(
            hff=None if hff < 0 else float(hff),
            guidance=float(guidance),
            seed=int(seed),
        )
        with self._stage("transformer"):
            for pass_index in range(passes):
                label = (
                    "Upscaling with Steppe"
                    if passes == 1
                    else f"Upscaling with Steppe (pass {pass_index + 1} of {passes})"
                )
                codes = self._upscale_once(
                    codes,
                    settings,
                    max_target_cells=max_target_cells,
                    cancel_event=cancel_event,
                    on_step=on_step,
                    pass_label=label,
                )
        if not self.offload:
            _release_cached(self.device)

        final_lh, final_lw = codes.shape[-2:]
        has_nontrivial_alpha = has_alpha and bool(codes[:, RGB_CHANNELS:].any())
        dec_kind = "teacher_alpha" if has_nontrivial_alpha else "teacher"

        with self._stage("vae"):
            dec_device = self.vae.device("teacher")
            dec_total = self.vae.tile_count(dec_kind, dec_device, self.vae_tile, final_lh, final_lw)
            if on_step:
                on_step("Decoding the photo", 0, dec_total)

            started_tiles = 0
            finished_tiles = 0

            def _on_vae_tile() -> None:
                nonlocal started_tiles
                check_cancel(cancel_event)
                started_tiles += 1
                if on_decode_tile_started is not None:
                    on_decode_tile_started(started_tiles, dec_total)

            def _observer(_batch_idx: int, tile: torch.Tensor, top: int, left: int) -> None:
                nonlocal finished_tiles
                finished_tiles += 1
                if on_decode_tile_done is not None:
                    on_decode_tile_done(tile, top, left, finished_tiles, dec_total)
                if on_step:
                    on_step("Decoding the photo", finished_tiles, dec_total)

            self.vae.tile_callback = _on_vae_tile
            try:
                decoded = self.vae.decode_image(
                    codes,
                    effort="high",
                    decode_alpha=has_alpha,
                    tile_size=self.vae_tile,
                    output_device="cpu",
                    observer=_observer,
                    assemble=assemble,
                )
            finally:
                self.vae.tile_callback = None

        del codes
        check_cancel(cancel_event)
        if decoded is None:
            return None, dec_total
        out_h, out_w = height * factor, width * factor
        return decoded[0, :out_h, :out_w], dec_total


def load_bundle(
    paths: dict[str, Path],
    device: torch.device,
    dtype: torch.dtype,
    *,
    vae_tile: int,
    vae_budget_bytes: int,
    offload: bool,
    math_sdpa: bool,
    cancel_event: Event | None = None,
) -> SteppePipeline:
    check_cancel(cancel_event)
    store_on = torch.device("cpu") if offload else device
    vae = load_ayvae(str(paths["vae"]), device=store_on, dtype=dtype)
    check_cancel(cancel_event)
    upscaler = load_upscaler_file(str(paths["transformer"]), dtype=dtype, codec=vae)
    if not offload:
        upscaler.model.to(device=device)
    check_cancel(cancel_event)
    return (
        SteppePipeline(
            vae,
            upscaler,
            device,
            dtype,
            vae_tile=vae_tile,
            vae_budget_bytes=vae_budget_bytes,
            offload=offload,
            math_sdpa=math_sdpa,
        )
        .requires_grad_(False)
        .eval()
    )
