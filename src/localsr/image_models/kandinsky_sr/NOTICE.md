# Kandinsky ImageSR 2.0 vendored code — attribution

`transformer.py` and `tiling.py` are adapted from kandinsky-image-sr 1.1.1 by Kandinsky Lab
(https://github.com/kandinskylab/kandinsky-image-sr, commit
`968896e3842cfba27ec459ece48091fb9d698d5c`; the same files ship in
`python/kandinsky_image_sr-1.1.1-py3-none-any.whl` of
https://huggingface.co/kandinskylab/Kandinsky-ImageSR-2.0-GGUF at revision
`c81ed13a3095b61319473e1c32ae620e0a68db9d`). `engine.py` follows the upstream
`pipeline.py` (tile plan, VAE encode and decode, one Euler step, creativity table) and
`quantization.py` (the GGUF architecture check).

- License: MIT, copyright (c) 2026 kandinskylab and (c) 2026 gen-ai-team. The license text
  ships in `LICENSE` next to this file. The Kandinsky 5 building blocks (attention, feed-forward,
  RoPE, embeddings, output layer) are imported from Diffusers (Apache-2.0); they are not copied.
- Modifications by LocalSR:
  - The baked transformer is a plain `torch.nn.Module` built from the pinned release's
    configuration (no Diffusers `ModelMixin`, `from_pretrained` or Hub access); the unbaked
    visual modulation path and the CUDA-only `bake_visual_modulation` are removed.
  - The upstream forward refuses anything but BF16 CUDA autocast. LocalSR runs it on CUDA,
    ROCm, Apple GPUs and the CPU, under that device's autocast in BF16 or FP16, or in FP32.
  - The Q8_0 GGUF transformer is read with the `gguf` package: linear weights stay in Q8_0
    blocks and are expanded per call (`Q8Linear`); Diffusers' GGUF loader and its optional
    remote CUDA kernels are not used.
  - Tiles are blended on the CPU row by row: rows no later tile reaches are handed over at
    once, so a large output never sits in memory whole. Each tile reports its progress and a
    stop is honoured between tiles. The tile weight is built from the two 1-D windows of the
    upstream `boundary_aware_window`.
  - The input is the decoded picture LocalSR already holds (sRGB, 0..1); the upstream image
    loading, ICC conversion and PNG writer are not vendored.
  - `int8_convrot.py` (written for LocalSR, not adapted from upstream code) reads the official
    INT8 ConvRot Safetensors (ComfyUI `int8_tensorwise` layout with `convrot` tags) and runs its
    layers on AMD ROCm with LocalSR's own Triton kernels and PyTorch's `torch._int_mm`; anywhere
    else, or when a kernel fails, it falls back to the same weights dequantized to BF16. It does
    not use or bundle the upstream ConvRot runtime, comfy-kitchen or any other compiled kernel.
- The model weights are not bundled. The catalog downloads the pinned BF16 transformer
  (MIT), its Q8_0 GGUF (MIT) or its INT8 ConvRot Safetensors (MIT), and the FLUX.1-schnell VAE
  (Apache-2.0, Black Forest Labs), with size and SHA-256 verification.

Credits: Kandinsky ImageSR 2.0 (Kandinsky Lab); Kandinsky 5 (Kandinsky Lab, Diffusers
integration by the Kandinsky Team and The HuggingFace Team); FLUX.1-schnell VAE (Black Forest
Labs).

Flash support is adapted from kandinsky-image-sr 1.2.0 (MIT, copyright 2026
kandinskylab and gen-ai-team), the wheel in the Flash repository at
`18fa6a871d88c80bc02c92cfe36e8d8eaf98bff6`. LocalSR implements the per-block
transformer layout, blocked sliding neighbourhood attention in PyTorch and MLX,
shared latent, Hann-weighted VAE patches and wavelet colour correction.
NATTEN is an optional external runtime on NVIDIA and is not packaged.
The Flash Q8 transformer is MIT and the FLUX.1-schnell VAE is Apache-2.0.

Optional TAEF1 weights by Ollin Boer Bohan (MIT) are fetched separately from
https://huggingface.co/madebyollin/taef1/tree/b1b2d00e9e440cfbf3dedb34266864da86016ceb
(model card `license: mit`; MIT text: Copyright (c) 2023 Ollin Boer Bohan,
https://github.com/madebyollin/taesd/blob/main/LICENSE).
They use the Diffusers AutoencoderTiny architecture with FLUX latent scaling.
