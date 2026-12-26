# Kandinsky VSR 2.0 in LocalSR

This package runs Kandinsky 6.0 VSR 2.0, the two-step distilled video super-resolution model
of Kandinsky Lab, as a Labs video upscaler.

## Sources and licences

- Weights: [kandinskylab/Kandinsky-6.0-VSR-2.0-distilled2steps-GGUF](https://huggingface.co/kandinskylab/Kandinsky-6.0-VSR-2.0-distilled2steps-GGUF)
  at commit `5932d05392420b67c1dac144d74212c442f0079e`, MIT. Its model card: "The GGUF
  transformer, the KVAE and the latent upscalers are released under the MIT license, like the
  base model." LocalSR downloads them on demand, checks their size and SHA-256, and does not
  ship them.
- Reference loader and runtime: [kandinskylab/kandinsky-6-sr](https://github.com/kandinskylab/kandinsky-6-sr)
  (commit `45594943c2929538392ca3bf6272621b6dc7740c`), MIT, "Copyright (c) 2026 kandinskylab".
  LocalSR does not include or install it.
- Model and pipeline code: Diffusers 0.42.1 (`Kandinsky6SRTransformer3DModel`,
  `Kandinsky6SRVAE`, `Kandinsky6SRLatentUpscalerBank`, `PiflowScheduler`,
  `Kandinsky6SRPipeline`), Apache-2.0, "Copyright 2025 The Kandinsky Team and The HuggingFace
  Team", a dependency LocalSR already has. `pipeline.py` follows `Kandinsky6SRPipeline.__call__`
  and `Kandinsky6SRVAE.encode`/`decode`, and `nabla_dense_mask` follows `nabla_block_mask`.

## What LocalSR changes

- The Q8_0 GGUF transformer (`kandinsky-vsr` architecture) is read with LocalSR's Q8 layers
  from Kandinsky ImageSR (`image_models/kandinsky_sr`), not with the `kandinsky-6-sr` loader.
  The configuration files of the release are built in; only the weights are downloaded.
- Only the latent upscaler of the job's scale is read from the bank: for 2x the x2 tail
  (`mid_input_proj`, `x2_branch`), for 4x the x4 backbone without its zero-weight
  `mid_output_head`.
- The transformer's NABLA attention runs on PyTorch's scaled-dot-product attention with the
  same block mask expanded to tokens, in query chunks, instead of compiled flex attention.
- The stages run over all tiles in turn; the KVAE's causal segments have a set length; frames
  are padded to the tile grid and cropped back instead of resized; decoded tiles are blended on
  the host row by row.
- Long clips run in overlapping temporal windows of 1 + 4k frames, blended linearly.
- The number of steps is fixed at the two the checkpoint is distilled for.
