# SeedVR2 vendored code — attribution

The `vendor/` directory contains the SeedVR2 inference implementation from
https://github.com/numz/ComfyUI-SeedVR2_VideoUpscaler (commit
`4490bd1f482e026674543386bb2a4d176da245b9`, version 2.5.24), which builds on
SeedVR2 by ByteDance (https://github.com/ByteDance-Seed/SeedVR,
https://huggingface.co/ByteDance-Seed/SeedVR2-3B). Portions of the video VAE
derive from the HuggingFace diffusers library.

- License: Apache License 2.0 for the code and the model weights. A copy of
  the license ships in `vendor/LICENSE`. Per-file copyright headers
  (ByteDance Ltd., HuggingFace Team) are retained unmodified.
- Modifications by LocalSR are marked in-file with a
  "Modified for LocalSR" comment (currently: `core/alpha_upscaling.py`,
  where OpenCV is imported lazily so RGB-only installs do not require it, and
  `core/generation_utils.py`, where the fixed text embeddings load from Safetensors,
  `utils/downloads.py`, where model downloads are restricted to HTTPS, and
  `utils/debug.py`, where diagnostics go to stderr to preserve the JSON-lines protocol,
  and `models/video_vae_v3/modules/attn_video_vae.py`, where optional preview callbacks
  report the actual encoding/decoding regions without modifying model tensors, and
  `utils/color_fix.py`, where equivalent channel arithmetic avoids incorrect tall
  colour-matrix GEMM results observed on ROCm 7.2/gfx1200 and O(N) inverse-permutation
  scatter replaces O(N log N) double `argsort` with cached wavelet/RGB-XYZ constants, and
  `core/model_configuration.py`, where a DiT file name containing "1.4b" selects
  `configs_1_4b/main.yaml`, and `models/video_vae_v3/modules/{causal_inflation_lib,attn_video_vae}.py`,
  where MPS 3D convolutions decompose into contiguous 2D convolutions to avoid PyTorch
  MPS's unoptimized `F.conv3d` kernel and Metal buffer leak, and
  `models/dit_7b/nadit.py`, where `NaDiT.forward` enables block caching by default
  (`disable_cache=False`, matching `dit_3b` and `NaDiTUpscaler`), and
  `models/dit_{3b,7b}/{modulation,rope,attention,normalization}.py`,
  `models/dit_3b/nablocks/attention/mmattn.py`, and `optimization/gguf_{dequant,ops}.py`,
  where bit-identical single-clip modulation broadcast, cached RoPE cos/sin tables,
  zero-sync text repeat, batched varlen SDPA, and optional GGUF/RMSNorm toggles reduce
  host/device syncs and peak memory, and `core/generation_phases.py`, where Apple
  Silicon MPS hands the materialized DiT off to `../mlx_dit.py` when free RAM allows).
- SeedVR2 3B Q4 uses MLX VAE tile compute (`../mlx_vae.py`) by default on a
  supported Apple Silicon Mac with at least 16 GB unified memory for clips of up
  to five frames and an output area of up to 1280×720 pixels, paired with the
  PyTorch DiT to stay within the 16 GB memory budget. Set
  `LOCALSR_DISABLE_SEEDVR2_MLX_VAE=1` to fall back to PyTorch MPS VAE tiles;
  unsupported tiles also fall back automatically to PyTorch.
- Upstream's last code commit is the vendored one; its later commit
  (`f7362118d6`, 2026-11-26) only changes documentation. GGUF loading and
  dequantisation (`core/model_loader.py`, `optimization/gguf_*.py`, adapted from
  ComfyUI-GGUF) are part of the vendored revision (with opt-in benchmark toggles
  noted above in `optimization/gguf_{dequant,ops}.py`).
- `configs_1_4b/main.yaml` (LocalSR) is `configs_7b/main.yaml` with `num_layers: 6`,
  for the community SeedVR2-1.4B distillation of the 7B "sharp" model
  (https://huggingface.co/lvladikov/SeedVR2-1.4B, Apache-2.0, a derivative of
  ByteDance-Seed/SeedVR2-7B). It builds exactly that checkpoint's 198 tensors.
- `../int8_convrot.py` (LocalSR) reads the INT8 ConvRot checkpoints of
  https://huggingface.co/Comfy-Org/SeedVR2 (Apache-2.0, converted with
  Comfy-Org/comfy-model-tools `seedvr2_convert.py`): int8 codes of Hadamard-rotated
  weights, FP32 per-row scales and a `comfy_quant` tag per linear.
  `core/model_loader.py` swaps the tagged linears in at load and
  `optimization/compatibility.py` keeps the scales in FP32. NVIDIA GPUs from sm_75 on
  can multiply with `torch._int_mm` after a probe (`LSR_SEEDVR2_INT8_MM=1` opt-in);
  other devices dequantize. An opt-in 3B Q4 bundle can use the original-host old INT8
  checkpoint if it is present and the CUDA memory-fit plan can keep it resident.
  The rotation and quantization math follows the Apache-2.0 `comfy_kitchen` eager backend.
- `../vae_precision.py` (LocalSR) adds a probe-gated direct FP16 VAE opt-in
  (`LSR_SEEDVR2_VAE_FP16=1`) with stage retry in the regular VAE precision.
  Tiled decode can consume the causal temporal slices directly into the weighted
  output accumulator (`LSR_SEEDVR2_VAE_STREAM=1`). Both are experimental switches.
- The ComfyUI interface layer (`src/interfaces/`) of the upstream project is
  not vendored. `pos_emb.safetensors` / `neg_emb.safetensors` are byte-for-byte
  tensor conversions of the precomputed text conditioning embeddings from the
  ByteDance release; their source `.pt` SHA-256 values are retained in Safetensors metadata.

Credits: SeedVR2 (ByteDance Seed team); ComfyUI-SeedVR2_VideoUpscaler
implementation and MPS support (numz and contributors; AInVFX).
