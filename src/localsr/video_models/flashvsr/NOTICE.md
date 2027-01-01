# FlashVSR v1.1 Tiny (MLX and PyTorch/ROCm ports) and FlashVSR+ — attribution

`mlx_flashvsr/` is vendored from `flashvsr-mlx` (branch `mlx`, commit
`752cb90`, by Hermes Reisner), an MLX port of FlashVSR
(https://github.com/OpenImagingLab/FlashVSR).

`torch_flashvsr/` is vendored from `flashvsr-mlx` (branch `main`, commit
`12b3b1a`, by Hermes Reisner), which combines upstream OpenImagingLab/FlashVSR
with upstream PR #114 (`8a95fd3`, "ROCm LCSA inference with PyTorch
FlexAttention" by flowerinheart) and 16 GB ROCm memory fixes.

## Licenses per part

- **FlashVSR code & MLX/PyTorch ports (`mlx_flashvsr/`, `torch_flashvsr/`)**:
  Apache License 2.0. A copy of the license ships in `LICENSE`, and per-file
  `SPDX-License-Identifier` and copyright headers are retained unmodified.
- **TCDecoder (`mlx_flashvsr/tcdecoder.py`, `torch_flashvsr/tcdecoder.py`)**:
  adapted from `TAEHV` by Ollin Boer Bohan under the MIT License
  (`LICENSES/TAEHV-MIT.txt`).
- **Block-sparse Metal attention kernel (`mlx_flashvsr/block_sparse_attn.py`)**:
  MMA fragment/tile helpers and online-softmax structure adapted from MLX's
  steel attention kernels (Copyright (c) 2024-2026 Apple Inc., MIT License,
  `LICENSES/MLX-MIT.txt`).
- **Its counterpart for the M5's matrix units (`mlx_flashvsr/block_sparse_nax.py`)**:
  fragment helpers and loop adapted from MLX's `nax.h` and `steel_attention_nax.h`
  (Copyright (c) 2025 Apple Inc., MIT License, `LICENSES/MLX-MIT.txt`).
- **Model weights (not bundled)**: downloaded from
  `https://huggingface.co/JunhaoZhuang/FlashVSR-v1.1` at revision
  `2aa7e1f3ab50e743537d1eca243fb0bff442b336` under the Apache License 2.0
  (`diffusion_pytorch_model_streaming_dmd.safetensors`, `LQ_proj_in.ckpt`,
  `TCDecoder.ckpt`).
- **FlashVSR+ weights (not bundled)**: downloaded from
  `https://huggingface.co/ruchangyao/FlashVSR_plus` at revision
  `46b79520946ac67dec94d1566490690953c7debc` under the Apache License 2.0
  (`turbo/` and `base/` `dit.safetensors` and `lq_proj_in.safetensors`, and
  `TCDecoder.ckpt`, which is byte-identical to v1.1's).

## Modifications for LocalSR

- `mlx_flashvsr/pipeline.py`: `_DEFAULT_PROMPT_PATH` points to
  `posi_prompt.safetensors` alongside `mlx_flashvsr/`, and `init_cross_kv` loads
  the Safetensors file via `mx.load` so no pickle prompt file is loaded at
  runtime.
- `mlx_flashvsr/`: formatted with `ruff` to match the repository's lint and
  formatting checks (marked where changed; logic unchanged).
- `torch_flashvsr/`: vendored minimal Tiny-only PyTorch pipeline from
  `flashvsr-mlx` commit `12b3b1a`:
  - `rocm_attention.py`: from `diffsynth/models/rocm_attention.py` (PR #114
    `8a95fd3`), extended with pure-PyTorch chunked `gather_attention`,
    count-bucketed mask-free `gather_attention_bucketed`, optional
    `sage_rdna4`, prepare-time auto probe (`FLASHVSR_ATTENTION=auto`),
    `triton`, `flex_dynamic`, `flex`, and `reference`, formatted for `ruff`.
  - `triton_attention.py`: direct Triton block-sparse attention kernel and
    zero-sync `block_mask_to_packed` helper derived from
    `OpenImagingLab/FlashVSR_Plus` (`operators/flashvsr_attn`, commit
    `b515ffc6dba57fdc9ad84c66cadd87d05f27590a`, Apache-2.0), extended with
    in-kernel empty-row zeroing and tail-token masking.
  - `wan_video_dit.py`: from `diffsynth/models/wan_video_dit.py`; pruned CUDA
    `block_sparse_attn`, `flash_attn`, `sageattention`, training `forward`,
    unused I2V `MLP`, and `WanModelStateDictConverter`; routes sparse attention
    on CUDA, ROCm, and CPU through `sparse_attention`.
  - `flow_match.py`: from `diffsynth/schedulers/flow_match.py`; pruned unused
    training/step methods.
  - `lq_proj.py`: from `examples/WanVSR/utils/utils.py`; kept `Causal_LQ4x_Proj`
    and its layers, pruned `Buffer_LQ4x_Proj`.
  - `tcdecoder.py`: from `examples/WanVSR/utils/TCDecoder.py`; kept `TAEHV`
    (with `set_rocm_cache_release`) and `build_tcdecoder`, pruned unused
    Diffusers wrapper and stdout print.
  - `pipeline.py`: from `diffsynth/pipelines/flashvsr_tiny.py` and
    `examples/WanVSR/infer_flashvsr_v1.1_tiny.py`; self-contained without
    `diffsynth`, `ModelManager`, `WanVideoVAE`, `TeaCache`, or USP; loads DiT
    weights via `safetensors`, `LQ_proj_in.ckpt` / `TCDecoder.ckpt` via
    `torch.load(..., weights_only=True)`, and `posi_prompt.safetensors` via
    `safetensors.torch.load_file`; retains pre-decode KV-cache/LQ release and
    enables `TCDecoder.set_rocm_cache_release(True)` on ROCm; reports progress
    via `progress_callback` instead of `tqdm` or banner prints.
- `torch_flashvsr/` FlashVSR+ layout, ported from OpenImagingLab/FlashVSR_Plus
  (https://github.com/OpenImagingLab/FlashVSR_Plus, commit
  `b515ffc6dba57fdc9ad84c66cadd87d05f27590a`, Apache License 2.0) into the v1.1 code above rather
  than vendored:
  - `pipeline.py`: the stream schedule of `inference/runners/stream.py` (4-latent
    chunks after a one-frame LQ warm-up, noise drawn per chunk, RoPE offset of 4
    latents per chunk, top-k ratio 2.5) and loading of the FlashVSR+ checkpoint
    names (`head.proj`, LQ `norm*.weight`, `lq_proj_in.safetensors`).
  - `wan_video_dit.py`: joint top-k over both temporal windows of a chunk and a
    KV cache of whole temporal windows (`models/attention_backends/sparse.py`),
    and Turbo's sliding local layers (3×3 block range, one cached temporal
    window) outside layers 0, 6, 12, 18 and 24 (`inference/config.py`).
  - FlashVSR+'s BSA kernels, temporal compression and segment decoding are not
    ported. Attention runs through `rocm_attention.py` (including
    `triton_attention.py` where enabled).
- `posi_prompt.safetensors`: byte-for-byte `bfloat16` `(1, 512, 4096)` tensor
  conversion of `examples/WanVSR/prompt_tensor/posi_prompt.pth` (FlashVSR+'s
  `prompt_tensor/posi_prompt.pth` is the same file) (loaded once
  with `torch.load(..., weights_only=True)`).
  - Source `posi_prompt.pth` SHA-256:
    `4601107a11e4e11a936a6b79df579e54dbc99872132bf542151f0ffd65b4b1ef`
  - `posi_prompt.safetensors` SHA-256:
    `2996eb2cc096d783675abe496464a3fffe50ce9612154a79a5a412b10b952f8d`
