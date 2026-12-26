# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Hermes Reisner. Part of the MLX port of FlashVSR (https://github.com/OpenImagingLab/FlashVSR).

import gc
import os
from pathlib import Path
from typing import Callable, List, Optional, Tuple, Union

import mlx.core as mx

from .colorfix import ColorCorrectorWavelet
from .convert import (
    load_checkpoint_state_dict,
    load_torch_state_dict,
    resolve_dtype,
    torch_to_mlx,
)
from .dit import WAN_1_3B_CONFIG
from .lq_proj import Causal_LQ4x_Proj
from .model import WanModel
from .rope import build_freqs_3d, sinusoidal_embedding_1d
from .tcdecoder import TAEHV, build_tcdecoder, decoder_dtype

# Modified for LocalSR: load posi_prompt.safetensors via mx.load instead of posi_prompt.pth.
_DEFAULT_PROMPT_PATH = Path(__file__).resolve().parents[1] / "posi_prompt.safetensors"


class FlowMatchScheduler:
    """Minimal FlowMatch scheduler matching diffsynth.schedulers.flow_match."""

    def __init__(
        self,
        num_inference_steps: int = 100,
        num_train_timesteps: int = 1000,
        shift: float = 3.0,
        sigma_max: float = 1.0,
        sigma_min: float = 0.003 / 1.002,
        inverse_timesteps: bool = False,
        extra_one_step: bool = False,
        reverse_sigmas: bool = False,
    ):
        self.num_train_timesteps = num_train_timesteps
        self.shift = shift
        self.sigma_max = sigma_max
        self.sigma_min = sigma_min
        self.inverse_timesteps = inverse_timesteps
        self.extra_one_step = extra_one_step
        self.reverse_sigmas = reverse_sigmas
        self.set_timesteps(num_inference_steps)

    def set_timesteps(
        self,
        num_inference_steps: int = 100,
        denoising_strength: float = 1.0,
        shift: Optional[float] = None,
    ):
        if shift is not None:
            self.shift = shift
        sigma_start = self.sigma_min + (self.sigma_max - self.sigma_min) * denoising_strength
        if self.extra_one_step:
            self.sigmas = mx.linspace(sigma_start, self.sigma_min, num_inference_steps + 1)[:-1]
        else:
            self.sigmas = mx.linspace(sigma_start, self.sigma_min, num_inference_steps)
        if self.inverse_timesteps:
            self.sigmas = self.sigmas[::-1]
        self.sigmas = self.shift * self.sigmas / (1.0 + (self.shift - 1.0) * self.sigmas)
        if self.reverse_sigmas:
            self.sigmas = 1.0 - self.sigmas
        self.timesteps = self.sigmas * self.num_train_timesteps


def model_fn_wan_video(
    dit: WanModel,
    x: mx.array,
    timestep: mx.array,
    context: Optional[mx.array] = None,
    LQ_latents: Optional[List[mx.array]] = None,
    is_full_block: bool = False,
    is_stream: bool = False,
    pre_cache_k: Optional[List[Optional[mx.array]]] = None,
    pre_cache_v: Optional[List[Optional[mx.array]]] = None,
    topk_ratio: float = 2.0,
    kv_ratio: float = 3.0,
    cur_process_idx: int = 0,
    t_mod: Optional[mx.array] = None,
    t: Optional[mx.array] = None,
    local_range: int = 9,
    eval_blocks: bool = False,
):
    """Streaming forward step for WanModel matching diffsynth.pipelines.flashvsr_tiny."""
    x, (f, h, w) = dit.patchify(x)

    win = (2, 8, 8)
    seqlen = f // win[0]
    local_num = seqlen
    window_size = win[0] * h * w // 128
    square_num = window_size * window_size
    topk = int(square_num * topk_ratio) - 1
    kv_len = int(kv_ratio)

    f_start = 0 if cur_process_idx == 0 else 4 + cur_process_idx * 2
    freqs = build_freqs_3d(dit.freqs, f, h, w, f_start=f_start)

    if t is None or t_mod is None:
        t = dit.time_embedding(sinusoidal_embedding_1d(dit.freq_dim, timestep))
        t_mod = dit.time_projection(t).reshape(t.shape[0], 6, dit.dim)

    for block_id, block in enumerate(dit.blocks):
        if LQ_latents is not None and block_id < len(LQ_latents):
            x = x + LQ_latents[block_id]
        if is_stream:
            x, last_pre_cache_k, last_pre_cache_v = block(
                x,
                context,
                t_mod,
                freqs,
                f,
                h,
                w,
                local_num,
                topk,
                block_id=block_id,
                kv_len=kv_len,
                is_full_block=is_full_block,
                is_stream=True,
                pre_cache_k=pre_cache_k[block_id] if pre_cache_k is not None else None,
                pre_cache_v=pre_cache_v[block_id] if pre_cache_v is not None else None,
                local_range=local_range,
            )
            if eval_blocks:
                mx.eval(x, last_pre_cache_k, last_pre_cache_v)
            if pre_cache_k is not None:
                pre_cache_k[block_id] = last_pre_cache_k
            if pre_cache_v is not None:
                pre_cache_v[block_id] = last_pre_cache_v
        else:
            x = block(
                x,
                context,
                t_mod,
                freqs,
                f,
                h,
                w,
                local_num,
                topk,
                block_id=block_id,
                kv_len=kv_len,
                is_full_block=is_full_block,
                is_stream=False,
                local_range=local_range,
            )

    x = dit.head(x, t)
    x = dit.unpatchify(x, (f, h, w))
    return x, pre_cache_k, pre_cache_v


class FlashVSRTinyPipeline:
    """MLX FlashVSR v1.1 Tiny streaming pipeline (LQ video -> denoised video frames or latents)."""

    def __init__(
        self,
        dit: Optional[WanModel] = None,
        tcdecoder: Optional[TAEHV] = None,
        dtype: Union[str, mx.Dtype] = mx.bfloat16,
        load_projector: Optional[Callable[[], Causal_LQ4x_Proj]] = None,
        load_decoder: Optional[Callable[[], TAEHV]] = None,
    ):
        self.dtype = resolve_dtype(dtype)
        self.scheduler = FlowMatchScheduler(shift=5, sigma_min=0.0, extra_one_step=True)
        self.dit = dit
        self.TCDecoder = tcdecoder
        self._load_projector = load_projector
        self._load_decoder = load_decoder
        self.ColorCorrector = ColorCorrectorWavelet(levels=5)
        self.height_division_factor = 16
        self.width_division_factor = 16
        self.prompt_emb_posi = None
        self.timestep = None
        self.t = None
        self.t_mod = None
        self.last_lq_cur_idx = 0

    @classmethod
    def from_pretrained(
        cls,
        model_dir: Union[str, os.PathLike],
        dtype: Union[str, mx.Dtype] = "bfloat16",
        init_cross_kv: bool = True,
        prompt_path: Optional[Union[str, os.PathLike]] = None,
        quantization_bits: Optional[int] = None,
        stage_weights: bool = False,
    ) -> "FlashVSRTinyPipeline":
        """Load WanModel, Causal_LQ4x_Proj, and TCDecoder from a FlashVSR-v1.1 directory."""
        root = Path(model_dir)
        target = resolve_dtype(dtype)

        dit_path = root / "diffusion_pytorch_model_streaming_dmd.safetensors"
        lq_path = root / "LQ_proj_in.ckpt"
        tcd_path = root / "TCDecoder.ckpt"
        for p in (dit_path, lq_path, tcd_path):
            if not p.is_file():
                raise FileNotFoundError(f"Missing model file: {p}")

        dit = WanModel(**WAN_1_3B_CONFIG)
        tcd_dtype = decoder_dtype(target)

        if quantization_bits is None and not stage_weights:
            lq_proj = Causal_LQ4x_Proj(in_dim=3, out_dim=WAN_1_3B_CONFIG["dim"], layer_num=1)
            tcdecoder = build_tcdecoder(
                new_channels=(512, 256, 128, 128),
                dtype=tcd_dtype,
                new_latent_channels=16 + 768,
            )

            from .. import mlx_cache

            loaded_from_cache = False
            if mlx_cache.cache_enabled() and target == mx.bfloat16:
                loaded_from_cache = mlx_cache.load_cached_into_modules(
                    root, dit, lq_proj, tcdecoder
                )
            if not loaded_from_cache:
                load_torch_state_dict(dit, dit_path, dtype=target, strict=True)
                load_torch_state_dict(lq_proj, lq_path, dtype=target, strict=True)
                tcd_sd = load_checkpoint_state_dict(tcd_path)
                tcd_sd = tcdecoder.patch_tgrow_layers(tcd_sd)
                load_torch_state_dict(tcdecoder, tcd_sd, dtype=tcd_dtype, strict=False)
                del tcd_sd
                gc.collect()
                mx.clear_cache()

            dit.fuse_qkv_projections()
            dit.LQ_proj_in = lq_proj

            pipe = cls(dit=dit, tcdecoder=tcdecoder, dtype=target)
        else:
            load_torch_state_dict(
                dit, dit_path, dtype=target, strict=True, quantization_bits=quantization_bits
            )
            dit.fuse_qkv_projections()

            def load_projector():
                projector = Causal_LQ4x_Proj(in_dim=3, out_dim=WAN_1_3B_CONFIG["dim"], layer_num=1)
                load_torch_state_dict(
                    projector, lq_path, dtype=target, strict=True, mmap=stage_weights
                )
                return projector

            def load_decoder():
                decoder = build_tcdecoder(
                    new_channels=(512, 256, 128, 128),
                    dtype=tcd_dtype,
                    new_latent_channels=16 + 768,
                )
                state = decoder.patch_tgrow_layers(
                    load_checkpoint_state_dict(tcd_path, mmap=stage_weights)
                )
                load_torch_state_dict(decoder, state, dtype=tcd_dtype, strict=False)
                mx.eval(decoder.parameters())
                return decoder

            if stage_weights:
                pipe = cls(
                    dit=dit, dtype=target, load_projector=load_projector, load_decoder=load_decoder
                )
            else:
                dit.LQ_proj_in = load_projector()
                pipe = cls(dit=dit, tcdecoder=load_decoder(), dtype=target)
            gc.collect()
            mx.clear_cache()
        if init_cross_kv:
            pipe.init_cross_kv(prompt_path=prompt_path)
        return pipe

    def check_resize_height_width(self, height: int, width: int) -> Tuple[int, int]:
        if height % self.height_division_factor != 0:
            height = (
                (height + self.height_division_factor - 1)
                // self.height_division_factor
                * self.height_division_factor
            )
        if width % self.width_division_factor != 0:
            width = (
                (width + self.width_division_factor - 1)
                // self.width_division_factor
                * self.width_division_factor
            )
        return height, width

    def init_cross_kv(
        self,
        context_tensor: Optional[mx.array] = None,
        prompt_path: Optional[Union[str, os.PathLike]] = None,
    ):
        if self.dit is None:
            raise RuntimeError("self.dit must be initialized before calling init_cross_kv()")

        if context_tensor is None:
            path = Path(prompt_path) if prompt_path is not None else _DEFAULT_PROMPT_PATH
            if path.suffix != ".safetensors":
                raise ValueError(
                    f"Prompt tensor must be a .safetensors file to avoid pickle loading, got {path}"
                )
            loaded = mx.load(str(path))
            if isinstance(loaded, dict):
                raw_ctx = (
                    loaded["embedding"] if "embedding" in loaded else next(iter(loaded.values()))
                )
            else:
                raw_ctx = loaded
            ctx = raw_ctx if raw_ctx.dtype == self.dtype else raw_ctx.astype(self.dtype)
        else:
            ctx = torch_to_mlx(context_tensor, dtype=self.dtype)

        if self.prompt_emb_posi is None:
            self.prompt_emb_posi = {}
        self.prompt_emb_posi["context"] = ctx

        self.dit.reinit_cross_kv(ctx)
        self.timestep = mx.array([1000.0], dtype=self.dtype)
        self.t = self.dit.time_embedding(sinusoidal_embedding_1d(self.dit.freq_dim, self.timestep))
        self.t_mod = self.dit.time_projection(self.t).reshape(self.t.shape[0], 6, self.dit.dim)
        self.scheduler.set_timesteps(1, denoising_strength=1.0, shift=5.0)
        mx.eval(
            self.t,
            self.t_mod,
            *[blk.cross_attn.cache_k for blk in self.dit.blocks],
            *[blk.cross_attn.cache_v for blk in self.dit.blocks],
        )

    def generate_noise(
        self,
        shape: Tuple[int, ...],
        seed: Optional[int] = None,
        dtype: Optional[mx.Dtype] = None,
    ) -> mx.array:
        target = self.dtype if dtype is None else resolve_dtype(dtype)
        key = mx.random.key(seed) if seed is not None else None
        return mx.random.normal(shape, dtype=target, key=key)

    @staticmethod
    def _project_step(
        projector: Optional[Causal_LQ4x_Proj], video: Optional[mx.array], step: int
    ) -> Optional[List[mx.array]]:
        if projector is None or video is None:
            return None
        starts = (0, 1, 5, 9, 13, 17, 21) if step == 0 else (step * 8 + 17, step * 8 + 21)
        projected = []
        for start in starts:
            stop = 1 if start == 0 else start + 4
            current = projector.stream_forward(video[:, :, start:stop, :, :])
            mx.eval(
                *(current if current is not None else ()),
                *[c for c in projector.cache.values() if c is not None],
            )
            if current is not None:
                projected.append(current)
        if not projected:
            return None
        return [
            mx.concatenate(parts, axis=1) if len(parts) > 1 else parts[0]
            for parts in zip(*projected, strict=True)
        ]

    def _project_window(self, video: mx.array, steps: int) -> List[Optional[List[mx.array]]]:
        # Materialize projections before dropping weights and causal convolution state.
        projector = self._load_projector()
        try:
            projected = [self._project_step(projector, video, step) for step in range(steps)]
            mx.eval(projected)
            return projected
        finally:
            projector.clear_cache()
            del projector
            mx.clear_cache()

    def __call__(
        self,
        height: int = 480,
        width: int = 832,
        num_frames: int = 81,
        cfg_scale: float = 1.0,
        seed: Optional[int] = None,
        LQ_video: Optional[mx.array] = None,
        is_full_block: bool = False,
        if_buffer: bool = False,
        topk_ratio: float = 2.0,
        kv_ratio: float = 3.0,
        local_range: int = 9,
        noise: Optional[mx.array] = None,
        color_fix: bool = True,
        color_fix_method: str = "adain",
        return_latents: bool = False,
        progress_callback: Optional[Callable[[int, int], None]] = None,
        output_frames: Optional[int] = None,
    ) -> mx.array:
        assert cfg_scale == 1.0, "cfg_scale must be 1.0"
        if self.prompt_emb_posi is None or "context" not in self.prompt_emb_posi:
            raise RuntimeError("Cross-Attn KV is not initialized. Call init_cross_kv() first.")

        height, width = self.check_resize_height_width(height, width)
        if num_frames % 4 != 1:
            num_frames = (num_frames + 2) // 4 * 4 + 1

        if noise is None:
            latent_frames = (num_frames - 1) // 4 if if_buffer else (num_frames - 1) // 4 + 1
            latents = self.generate_noise(
                (1, 16, latent_frames, height // 8, width // 8),
                seed=seed,
                dtype=self.dtype,
            )
        else:
            latents = noise.astype(self.dtype) if noise.dtype != self.dtype else noise

        if LQ_video is not None and LQ_video.dtype != self.dtype:
            LQ_video = LQ_video.astype(self.dtype)

        process_total_num = (num_frames - 1) // 8 - 2
        if process_total_num <= 0:
            raise ValueError(
                f"num_frames={num_frames} yields process_total_num={process_total_num} <= 0; need >= 25."
            )

        lq_proj = getattr(self.dit, "LQ_proj_in", None)
        if lq_proj is not None:
            lq_proj.clear_cache()

        if self.TCDecoder is not None:
            self.TCDecoder.clean_mem()

        staged_lq = (
            self._project_window(LQ_video, process_total_num)
            if self._load_projector is not None and LQ_video is not None
            else None
        )
        latents_total: List[mx.array] = []
        lq_cur_idx = 0
        pre_cache_k: List[Optional[mx.array]] = [None] * len(self.dit.blocks)
        pre_cache_v: List[Optional[mx.array]] = [None] * len(self.dit.blocks)
        lq_latents = None
        cur_latents = None
        noise_pred_posi = None

        try:
            for cur_process_idx in range(process_total_num):
                lq_latents = (
                    staged_lq[cur_process_idx]
                    if staged_lq is not None
                    else self._project_step(lq_proj, LQ_video, cur_process_idx)
                )
                if staged_lq is not None:
                    staged_lq[cur_process_idx] = None
                if cur_process_idx == 0:
                    lq_cur_idx = 21
                    cur_latents = latents[:, :, :6, :, :]
                else:
                    lq_cur_idx = cur_process_idx * 8 + 21
                    start = 4 + cur_process_idx * 2
                    cur_latents = latents[:, :, start : start + 2, :, :]

                noise_pred_posi, pre_cache_k, pre_cache_v = model_fn_wan_video(
                    self.dit,
                    x=cur_latents,
                    timestep=self.timestep,
                    context=None,
                    LQ_latents=lq_latents,
                    is_full_block=is_full_block,
                    is_stream=True,
                    pre_cache_k=pre_cache_k,
                    pre_cache_v=pre_cache_v,
                    topk_ratio=topk_ratio,
                    kv_ratio=kv_ratio,
                    cur_process_idx=cur_process_idx,
                    t_mod=self.t_mod,
                    t=self.t,
                    local_range=local_range,
                    eval_blocks=self._load_projector is not None,
                )

                cur_latents = cur_latents - noise_pred_posi
                mx.eval(
                    cur_latents,
                    *[c for c in pre_cache_k if c is not None],
                    *[c for c in pre_cache_v if c is not None],
                )
                latents_total.append(cur_latents)
                if cur_process_idx == 0:
                    # Step 0 processes f=6; release its larger temporary buffers before f=2 steps.
                    mx.clear_cache()
                if progress_callback is not None:
                    progress_callback(cur_process_idx + 1, process_total_num)

            self.last_lq_cur_idx = lq_cur_idx
            latents = mx.concatenate(latents_total, axis=2)
            mx.eval(latents)
        finally:
            latents_total = []
            staged_lq = None
            pre_cache_k = []
            pre_cache_v = []
            lq_latents = None
            cur_latents = None
            noise_pred_posi = None
            if lq_proj is not None:
                lq_proj.clear_cache()
            gc.collect()
            mx.clear_cache()

        if return_latents:
            return latents
        decoder = self._load_decoder() if self._load_decoder is not None else self.TCDecoder
        if decoder is None:
            return latents

        try:
            cond = LQ_video[:, :, :lq_cur_idx, :, :] if LQ_video is not None else None
            if output_frames is not None:
                # The decoder is causal and each latent grows to four frames, with
                # the initial three frames trimmed. Keep all DiT inputs unchanged:
                # the first six latents attend to one another.
                latent_count = (output_frames + 6) // 4
                if output_frames < 1 or latent_count > latents.shape[2]:
                    raise ValueError("Requested output exceeds the decoded frame range.")
                latents = latents[:, :, :latent_count]
                if cond is not None:
                    cond = cond[:, :, : 4 * latent_count - 3]
            frames = decoder.decode_video(
                latents.transpose(0, 2, 1, 3, 4),
                parallel=False,
                show_progress_bar=False,
                cond=cond,
            )
            frames = frames.transpose(0, 2, 1, 3, 4) * 2.0 - 1.0
            if output_frames is not None:
                frames = frames[:, :, :output_frames]
            mx.eval(frames)
        finally:
            latents = None  # type: ignore[assignment]
            cond = None
            decoder.clean_mem()
            del decoder
            mx.clear_cache()

        if color_fix and LQ_video is not None:
            frames = self.ColorCorrector(
                frames,
                LQ_video[:, :, : frames.shape[2], :, :],
                clip_range=(-1.0, 1.0),
                chunk_size=8,
                method=color_fix_method,
            )
            mx.eval(frames)
            mx.clear_cache()

        return frames[0]
