# Kandinsky ImageSR 2.0 — Labs (`kandinsky_imagesr_2_q8`, `kandinsky_imagesr_2_bf16`, `kandinsky_imagesr_2_int8`, `kandinsky_imagesr_2_flash_q8`)

A one-step diffusion model for photos by Kandinsky Lab. Its Hugging Face repository was created
on 24 November 2026 and its code published on 25 November; the weights LocalSR pins (×1 mode and
baked modulation, and the Q8_0 GGUF) were published on 28 November 2026. One
transformer serves three modes: **×1** enhances a photo at its own size, **×2** and **×4**
upscale it. A **Creativity** level from 0 to 8 says how far the model may move from the photo:
0 stays closest, 8 invents the most detail; 4 is the release default. The window offers three
stops, Faithful (0), Balanced (4) and Creative (8); a recipe may hold any whole level. It is Labs: new and slow; measured
on one Mac and one AMD card so far.

## No prompt

The model takes no text. Its upstream pipeline is documented as "prompt-free": the Kandinsky 5
transformer it is built on has a text path (embeddings of 3584 values and a pooled one of 768), but
the super-resolution model was trained and evaluated with four zero tokens in its place, and the
released weights LocalSR pins carry no text path at all: the cross-attention of every block is
replaced by a table of what four zero tokens produce at each of the 26 baked timesteps
(`transformer.py`: `forward(hidden_states, timestep_index)` has no text argument, and
`KandinskyImageSRBakedBlock` holds only the tables). There is nothing to hand a prompt to, so
LocalSR offers none; making one work would take the unbaked checkpoint, a text encoder that makes
such embeddings and a model that was never trained to read them. The evidence (upstream
`pipeline.py` and `model_index.json`, with file and line numbers) is kept with the lane's notes.

## Files

All four variants install into `kandinsky_imagesr_2/` in the model folder and share the VAE file.

| Variant | Transformer | Download | Weights in memory |
| --- | --- | ---: | ---: |
| Q8 (`kandinsky_imagesr_2_q8`) | `Kandinsky-ImageSR-2.0-x1-Q8_0.gguf` (4B GGUF Q8_0) | 4.41 GB | 3.95 GiB + VAE |
| BF16 (`kandinsky_imagesr_2_bf16`) | `kandinsky_imagesr_2_transformer_bf16.safetensors` (4B BF16) | 8.10 GB | 7.39 GiB + VAE |
| INT8, AMD only (`kandinsky_imagesr_2_int8`) | `Kandinsky-ImageSR-2.0-INT8-ConvRot.safetensors` (4B INT8 ConvRot) | 4.17 GB | 3.73 GiB + VAE |
| Flash Q8 (`kandinsky_imagesr_2_flash_q8`, behind Labs switch) | `Kandinsky-ImageSR-2.0-Flash-Q8_0.gguf` (2B whole-photo GGUF Q8_0) | 2.37 GB | ~2.05 GiB + VAE |

The VAE is FLUX.1-schnell's AutoencoderKL (`flux1_schnell_vae.safetensors`, 167.7 MB). Q8, BF16
and Flash offer an optional 9.8 MB fast preview decoder, madebyollin's `TAEF1` (MIT); it is not
available for INT8. It affects the preview patch only; full exports use the original FLUX.1-schnell
VAE.
Revisions, sizes and SHA-256 digests are in [model licenses](../model-licenses.md); LocalSR
checks every file against them before it loads the model. The release's configuration files are
built into LocalSR's engine code (`src/localsr/image_models/kandinsky_sr`), which is adapted from
kandinsky-image-sr 1.1.1 (MIT).

## How LocalSR runs it

- **Upscale** offers it like any upscaler. At 1× it runs the ×1 mode (the result ends in
  `_enhanced`); at 2× the ×2 mode; at 3× and 4× the ×4 mode, and a 3× result is resized down
  when it is saved. Faces, Restore and video jobs do not use it; the fixes before an upscale do.
- The photo is cut into tiles of 1024 output pixels that normally overlap by a quarter (256, 512 or 1024
  input pixels at ×4, ×2 and ×1) and are blended with Hanning windows that stay flat at the edges
  of the photo, as the release pipeline does. The tile size is the model's own: the tile size
  setting does not change it, and a tile that does not fit in memory cannot be made smaller.
- Each creativity level is one of the timesteps the release baked: ×1 0.005–0.118, ×2 0.07–0.30,
  ×4 0.17–0.38 (level 4: 0.05, 0.15, 0.244). Every level runs the same single step, so it costs
  the same time.
- The VAE's attention over a whole tile (16384 positions) is taken a quarter of the queries at a
  time, which gives the same picture with less memory. On an M1 Pro one ×1 tile in BF16 reached
  13.3 GB of GPU memory as the release runs it, 11.5 GB with that change and with the
  allocator's cached memory handed back between the encoder, the transformer and the decoder
  (the transformer itself needs about 5.5 GB including the 4.1 GB of Q8 weights). Should a
  whole tile still not fit, the VAE goes on in its own 512 px parts, blended over a quarter
  (6.4 GB; 39.4 dB from the whole-tile picture on that tile), and the result says so.
- Rows of the result that no later tile reaches are written to the output at once; a stop that
  keeps the finished part saves those rows and fills the rest with a resize of the photo.
- The model stays loaded between photos and in the preview patch, and is released like the
  other models (another model's job, an edit, ten idle minutes). The preview patch runs the
  model on the square with its own tiles, so at a tile edge it can differ slightly from the
  saved photo. Under Automatic the patch waits for `Update preview` until this computer has
  timed the model; its times are kept per mode (×1, ×2, ×4), and a square the engine answers
  from its cache is not counted as a time. Another creativity runs the model again.
- Precision: BF16 (the release's) on Apple GPUs, NVIDIA GPUs with native BF16 (`sm_80+`), and
  AMD GPUs with native BF16; FP16 compute with an FP32 VAE encoder and FP16 decoder on AMD GPUs
  without native BF16 (`gfx103x`, `gfx906`, measured 1.39–1.41× over FP32 at 60 dB+ PSNR); FP16
  with automatic FP32 overflow retry on NVIDIA Turing (`sm_75`), and FP32 on Pascal (`sm_61`); on
  the CPU the Q8 weights expand to FP32 per layer and the BF16 ones stay BF16.

## Flash 2B whole-photo variant (Labs)

Turning on **Fast generative upscaling (Flash)** in **Settings → Labs** adds **Kandinsky ImageSR
2.0 Flash** (`kandinsky_imagesr_2_flash_q8`, 2B parameters, MIT transformer + shared Apache-2.0
FLUX.1-schnell VAE). Unlike the tiled 4B variants, Flash processes the whole photo in one step.
It can add detail that was absent from the original and change faces or lettering. The first
download is about 2.4 GB including the shared VAE. It needs an Apple silicon Mac with at least
24 GB of memory or a supported GPU with at least 8 GB of graphics memory. Larger results need
more free memory.

## MLX on Apple Silicon

LocalSR selects MLX for Q8 BF16 jobs on Apple Silicon when MLX Metal is available and the GPU
working set has at least 8 GiB available. LocalSR converts the installed GGUF into rotated
8-bit matrix weights on first use and reports conversion progress.
The versioned Safetensors cache lives beside the GGUF and takes about 4.49 GB of additional disk
space. LocalSR checks disk space before converting and rebuilds the cache when the source file
or conversion format changes.

At ×2 and ×4, MLX uses 12.5% overlap along an axis when the wider stride removes a tile from that
axis. The DiT uses FP16 for scaled dot-product attention, with BF16 activations before and after
the attention kernel.

PyTorch MPS handles jobs when the MLX route is unavailable or fails to prepare or run. Set
`LOCALSR_KANDINSKY_MLX=0` in the worker's environment to select PyTorch MPS. Both backends
share the Torch VAE and tile blending. Removing the Q8 model also removes its converted cache.

On a 16 GB M1 Pro, warm 1024-pixel tiles took about 20–21 s with MLX and 29–31 s with the
whole-VAE streaming MPS plan at ×1, ×2, and ×4. Across six matched crops, the lowest PSNR was
40.87 dB and the highest LPIPS was 0.00245.

## INT8 on AMD graphics cards

The INT8 variant is the release's own INT8 ConvRot transformer (MIT): every attention and
feed-forward weight of the 50 blocks is stored as int8 codes of the weight times a 256-wide
Hadamard rotation, with one scale per output row. On AMD ROCm LocalSR rotates and quantizes each
layer's input to int8 per row in one Triton kernel, multiplies with PyTorch's `torch._int_mm`
(int8 in, int32 out) and rescales in a second kernel
(`src/localsr/image_models/kandinsky_sr/int8_convrot.py`). Before the first tile it checks the
kernels once against an FP32 product on the card. If that check or a later kernel call fails,
or `LOCALSR_KANDINSKY_INT8_KERNELS=0` is set, the same weights run dequantized to BF16 behind
the same rotation, which still measured a little faster than Q8. The Linux ROCm package leaves
Triton out (`packaging/tauri_worker.spec`), so it always runs this fallback, 2.5 to 4.4 % faster
than Q8 in the table below; the kernels run from a source install. The INT8 transformer always stays
on the card: there is no block streaming for it, so it needs a 16 GB card. Apple GPUs and NVIDIA
cards are refused with a pointer to Q8: Apple GPUs have no int8 matrix multiply in PyTorch (the
Mac already runs Q8 through its own 8-bit MLX path), and on NVIDIA the upstream release measured
its INT8 path slower than Q8 on an H100, and LocalSR has not measured it there.

AMD Radeon RX 9060 XT with 16 GB (Linux, ROCm 7.2, PyTorch 2.13.0, the shipped ROCm worker's
version), BF16 compute, one 1024 × 1024 tile at Creativity 4, median of 5 runs after a warm-up,
22 December 2026 (lane 400):

| Variant | ×1 | ×2 | ×4 | Weights on the card | Peak allocated |
| --- | ---: | ---: | ---: | ---: | ---: |
| INT8 (LocalSR kernels) | 2.31 s | 2.32 s | 2.32 s | 3.98 GiB | 10.94 GiB |
| INT8, dequantized fallback | 2.53 s | 2.59 s | 2.59 s | 3.98 GiB | 10.94 GiB |
| Q8 | 2.64 s | 2.65 s | 2.66 s | 4.21 GiB | 11.16 GiB |

Against BF16 on the same tile (PSNR), INT8 scored 44.4, 41.2 and 39.6 dB at ×1, ×2 and ×4,
and Q8 44.5, 41.4 and 40.0 dB; LPIPS stayed at or below 0.003 for both. INT8 and Q8 differ from
each other by 52, 48 and 44 dB. ComfyUI's comfy-kitchen HIP INT8 kernels on the same card (earlier K-bench run, same
tile) took 2.10 s at 43.9, 40.9 and 39.3 dB; they were not adopted because they ship as a
200 MB compiled library and do not run on `gfx906` cards.

## Where it runs

The engine admits a job before it loads the model:

| Device | Q8 | BF16 | INT8 |
| --- | --- | --- | --- |
| Apple GPU | a Mac with 16 GB of memory | a Mac with 24 GB | not offered |
| NVIDIA CUDA | Cards with 4 GB or more (6 GB on cards without native BF16, which run FP32), using block streaming when needed | Cards with 16 GB or more | not offered |
| AMD ROCm | Cards with 4 GB or more, using block streaming when needed | Cards with 16 GB or more | Cards with 16 GB, resident only |
| CPU | not offered: too slow (see Measurements) | the same | the same |

DirectML, Intel XPU and OpenVINO devices cannot run it. The engine uses the memory currently
available and logs its plan. When the resident plan fits, it keeps the release pipeline.
Otherwise the transformer can stream its blocks from system memory and process attention in
chunks. If the whole-tile VAE still needs too much memory, its encoder and decoder can run in
horizontal bands. For Q8 on native BF16 the resident cutoff is 8.8 GiB and the streamed
whole-tile estimate is 3.31 GiB (smallest banded plan 1.85 GiB). With MIOpen GEMM active on
ROCm the 1024 px VAE decode can need a 4.50 GiB workspace. The Q8 cutoffs there are 13.5 GiB
resident, 8.6 GiB streamed with the whole VAE, then 3.0 and 2.5 GiB with 128- and 64-row bands.
The resident-only INT8 variant uses the same 13.5 GiB floor there.

Flash Q8 keeps one latent for the whole photo. With MIOpen GEMM active it encodes and decodes
overlapping patches up to 512 px, which can change the result slightly where they meet. The
estimated BF16 minimum is 9.75 GiB free and the need grows with the result. With
`MIOPEN_DEBUG_CONV_GEMM=0` Flash uses its usual 1024 px patches and 6.79 GiB minimum in BF16.

On NVIDIA GPUs without native
BF16 (FP32 default, calibrated on Kaggle T4 `sm_75`), the Q8 plan estimates include measured
VAE-decode allocator headroom: 11.67 GiB resident, 6.90 GiB streamed whole-tile, 4.80 GiB with
128-row VAE bands, and 4.40 GiB with 64-row VAE bands, so 4 GB FP32 cards are refused up front
and 6 GB cards run the banded streaming plans. The 4 GB native-BF16 card tier has been tested
with simulated budgets.

On the M1 Pro, real Q8 runs established Metal budgets of 9.51 GiB for resident, 6.0 GiB for
mapped streaming with the whole-tile VAE and 4.5 GiB for mapped streaming with bands. The
first two produced byte-identical output on a 4× crop. The banded encoder changed the latent
and the transformer amplified that difference to 38.57 dB PSNR against the resident tile.
Below the smallest Metal budget, the engine tries that plan and can fall back to the VAE's
512-pixel tiles.

## Measurements

Measured by LocalSR on 29 November 2026 on an M1 Pro Mac with 16 GB (Apple GPU, macOS
27.2), Q8 weights, BF16 compute, two CC0 photos made about 1 MP (1220 × 820 and 1160 × 864) and
saved as JPEG at quality 80. The Mac was shared with other work, so times are the median tile at
a low system load; runs during heavy load took up to three times as long.

| Mode | Tiles of a 1 MP photo | Time per tile | Time for the photo |
| --- | ---: | ---: | ---: |
| ×1 | 2 | 26–27 s | about 1 minute |
| ×2 | 6 | 28–30 s | about 3 minutes |
| ×4 (and 3×) | 28–30 | 28 s | about 13–14 minutes |

- Every creativity level took the same time per tile.
- Memory: the process footprint peaked at 8 to 11.4 GB (12.1 GB over a whole session), the GPU
  driver's share at 11.5 GB. Before the VAE's attention was chunked and the caches handed back
  between phases it was 15.6 GB, and the Mac swapped hard.
- FP16 instead of BF16 gave the same picture (48–49 dB between the two) and no speed-up.
- CPU (Q8, FP32): one tile took 126 s with a footprint of 16.4 GB, so a 1 MP photo would take
  about 13 minutes at 2× and an hour at 4×. LocalSR does not offer it on the CPU.
- The BF16 variant was not measured on the Mac (a 16 GB Mac has no room for it next to the
  rest), and Q8 was not compared with BF16 on these photos. The release reports 50.1–53.9 dB
  between Q8_0 and BF16 for an earlier ×2/×4 bundle.

AMD Radeon RX 9060 XT with 16 GB (Linux, ROCm 7.2, PyTorch 2.14.1), Q8 weights, BF16 compute,
one CC0 photo of 1224 × 918 at ×2 and Creativity 4, 9 tiles, measured on 29 November 2026:

- About 10 s per tile once warm, so about 1.5 minutes for the photo.
- The first tile took 492 s: on a first run at a new size ROCm compiles GPU kernels for several
  minutes. Later runs at that size start at once.
- Graphics memory: 11.2 GiB allocated at the peak (14.9 GiB with PyTorch's cache). With PyTorch
  held to 8 GiB the photo finished at the same speed, at 7.4 GiB allocated; the picture then
  differed slightly, at about the level of the VAE's tiled fallback.

What the results looked like (comparison sheets of the run; LocalSR Photo S and NomosWebPhoto,
the photo presets' models, on the same inputs):

- At every level it is sharper and cleaner than LocalSR's photo models: JPEG blocks and grain
  are gone, edges are clean, fabric, brick, grass and metal mesh get fine texture. No tile seams
  were visible, in flat sky either.
- Creativity 0 stays close to the photo; 4 adds clear, plausible detail; 8 adds contrast and
  much more invented detail.
- Text: clear lettering ("LITHUANIA", "PACIFIC") stayed exact at every level. Lettering too
  small to read turned into letter-like marks at 4 and 8, and at 8 a damaged number board,
  "903-A", became "9035A" at 2×.
- Faces: at 2× and 8 small faces in a crowd got features of their own. At 4× every level, 0
  included, drew whole faces (eyes, mouth, hair) from a few blurred pixels: they look real, but
  they are not the people in the photo; at 8 they got deeper lines and a harsher look.
