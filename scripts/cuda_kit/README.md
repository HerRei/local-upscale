# LocalSR CUDA benchmark kit

Run from the root of a LocalSR source tarball. The kit loads the Python engines directly.
The notebook needs a working NVIDIA driver, a PyTorch CUDA wheel that includes its GPU,
and the existing LocalSR Python dependencies. Git, the desktop app and Tauri are optional.
Use a notebook CPU RAM limit large enough for the selected memory plans and a disk with
space for the weights listed by `--dry-run`. In Kaggle, put results in the saved output
directory and the cache on scratch storage with enough free space. The I2I case needs
about 29.4 GB of cached weights by itself. Use `--only case-name ...` to divide a manifest
across sessions or place the I2I case on a larger scratch volume.
[Kaggle notebook storage](https://www.kaggle.com/docs/notebooks)

| Notebook GPU | Manifest | PyTorch wheel selection |
|---|---|---|
| Kaggle P100 | `p100.yaml` | CUDA 12.6 wheel with sm_60. CUDA 13 wheels exclude Pascal. |
| Kaggle or Colab T4 | `t4.yaml` | CUDA 12.6 or 13.x with sm_75. |
| Colab L4 | `l4.yaml` | CUDA 12.6 or 13.x with Ada-compatible sm_86+ binaries. |
| RTX PRO 6000 | `rtxpro6000.yaml` | PyTorch 2.13 CUDA 13.0 or a newer compatible build with sm_120. |

Use the notebook's working GPU build or install the project's PyTorch / TorchVision versions
from the appropriate PyTorch wheel index before installing the remaining dependencies.
For example, the RC2 pins are PyTorch 2.13.0 and TorchVision 0.28.0. P100 and T4 require
different wheel choices when starting from the CUDA 13 release lock.
[PyTorch CUDA support matrix](https://github.com/pytorch/pytorch/blob/main/RELEASE.md#pytorch-cuda-support-matrix)

In the notebook's shell cell, select the manifest for that session.

```bash
cd /path/to/extracted/LocalSR
export PYTHONPATH="$PWD/src"
python -m pip install '.[video,face]'
python -m scripts.cuda_kit.run --manifest scripts/cuda_kit/manifests/t4.yaml --dry-run
python -m scripts.cuda_kit.run --manifest scripts/cuda_kit/manifests/t4.yaml \
  --budget-min 360 --cache /path/to/kit-cache --out /path/to/results/t4-round1
```

The existing Python `onnx` export package and an installed ONNX Runtime build that exposes
`CUDAExecutionProvider` enable the ORT trials (SPAN and PULSE 256×256 tile). For the ORT /
TensorRT notebook pass, install `scripts/cuda_kit/requirements-ort.txt`:

- Pin `onnx==1.18.0` (avoids `onnx>=1.19`'s `ml-dtypes>=0.5` / `float4_e2m1fn` requirement, which needs `numpy>=2.1` on Python 3.13 and conflicts with the lock's `numpy==1.26.4`).
- Pin `tensorrt-cu13==10.16.1.11` with `--extra-index-url https://pypi.nvidia.com` for `onnxruntime-gpu==1.32.*` (ORT 1.32 loads `libnvinfer.so.10`, whereas `tensorrt-cu13==11.x` ships `libnvinfer.so.11`).

TensorRT trials
additionally require `TensorrtExecutionProvider`, matching local NVIDIA libraries and a
compatible GPU. Optional third-party runtimes (`sageattention`, `sageattn3` on Blackwell,
`torchao`, `torchcodec`, `PyNvVideoCodec`, `lpips`) are never required; if absent, those trials record
`status: "unavailable"` cleanly without aborting the run. On startup, `environment()` executes
a live `torch.compile(lambda x: x.silu() * x)` smoke test on the GPU and gates every
Triton/Inductor/FlexAttention variant on it (notably on Turing `sm_75`, which Triton 3.3+/3.7
dropped). When optional packages are available, use one ONNX Runtime distribution per
environment. Torch CUDA remains the reference. The FFmpeg trials use the binary on PATH with
the software H.264 encoder and probe for NVIDIA codec support when requested. A notebook can
expose GPU inference without exposing the NVIDIA video libraries. Optional runtime limitations
appear as `unavailable` trial rows with the provider or codec error.

Pass `--gt-image /path/to/photo.png` or `--gt-video /path/to/clip.mp4` to score real-media
runs against an external high-resolution ground truth; by default the kit uses the real natural
photos bundled under `tests/fixtures/faces/` and downscales/degrades them per engine.
`comparisons.jsonl` reports both vs-baseline and vs-ground-truth (PSNR, SSIM, optional LPIPS)
columns, applying the reference gate to bit-near-identical options and the ground-truth gate to
batching, tiling, window, compile, precision, and codec changes. Every variant also checks that
its requested change took effect (`applied` field in `trials.jsonl`); a silent no-op is recorded
as an `error` row rather than a timing measurement.
[ORT CUDA requirements](https://onnxruntime.ai/docs/execution-providers/CUDA-ExecutionProvider.html)
[ORT TensorRT requirements](https://onnxruntime.ai/docs/execution-providers/TensorRT-ExecutionProvider.html)
[NVIDIA FFmpeg guide](https://docs.nvidia.com/video-technologies/video-codec-sdk/13.1/ffmpeg-with-nvidia-gpu/)

## GPU rounds

- Use P100, T4 and L4 for independent sweeps of attention, batch, chunk, tile, compilation,
  memory limits, layout, allocator, transfer streams and codec overlap. A named variant can
  combine settings after the independent sweeps establish their contribution.
- Use Blackwell for native FP8 and NVFP4 GEMM, sm_120 SDPA/compile behavior, real SeedVR2 FP8
  storage and the Kandinsky VSR 4× resident plan. The round-one quantized GEMMs use exactly
  representable synthetic operands. The SeedVR2 checkpoint exercises the shipped load and
  cast path for FP8 weights.
- Once a cheap round produces `confirmable.jsonl`, pass it to the Blackwell run with
  `--confirm-from /path/to/confirmable.jsonl`. The dry run shows up to two confirmed cheap-card
  candidates. The selection fits within the lower of the round budget and 90 minutes.
- Keep each round's output in a fresh directory. Reuse the cache across rounds to reuse
  verified model bytes and compatible compiled artifacts. Each sweep entry runs in its
  own process for clean memory and compiler settings. At the budget boundary the runner
  defers the next entry and records which trials ran. A worker that exceeds its time limit
  is reaped with its subprocesses on Linux. The next planned entry may proceed if time remains.

## Result files

- `environment.json` records GPU, compute capability, wheel target coverage, CUDA, cuDNN, driver,
  Triton, optional runtime versions and the source tree used.
- `samples.jsonl` records synchronized wall time, CUDA device timeline, host stage boundaries,
  PyTorch peak allocation and reservation, output SHA-256, PSNR and maximum normalized error.
  Profiling counts attached to a sample come from a separate replay under the same configuration.
- `trials.jsonl` records setup and warm-up times, effective settings, stage launch and synchronization
  counts, estimated operation counts and unavailable, failed or deferred entries.
- `comparisons.jsonl` contains log-time Welch 95% intervals versus the baseline blocks before
  and after the sweep, and records the baseline drift and peak memory difference. A candidate win
  requires the quality gate, an estimated reduction of at least 0.1%, and an interval above zero
  against both baseline blocks. These are per-comparison intervals for a screening round.
  Reproduce provisional wins in a fresh round with the same weights, settings and clocks.
- `profiles/` holds the baseline and fastest quality-passing candidates' top-50 operator tables.
  The timed repeats run outside the profiler. A CUPTI replay counts CUDA API launches, GPU kernels,
  explicit synchronizations, synchronous copies and allocator frees. Stage attribution follows
  correlated launches. PyTorch estimates FLOPs for supported operators. The GEMM, SDPA and
  transfer probes also report rates from their known work and CUDA events.
- `confirmable.jsonl` contains candidates that passed both baseline comparisons, output checks
  and the baseline reserved-memory limit.

The v1 manifest format is JSON syntax within YAML 1.2. Image and video shapes use
`[width, height, frame_count]`. GEMM and GGUF use `[M, N, K]` and SDPA uses
`[tokens, head_dimension, heads]`. Each case names an engine, a catalog model where needed,
a baseline, optional one-factor `sweep` values and optional named `variants`.
One estimate covers setup, warm-up and repeats, and the profile estimate covers the separate replay.
Pin real-media fixtures and set release acceptance tolerances in a confirmation round.

The disclosed VRAM peaks are PyTorch allocator peaks. ORT/TensorRT and FFmpeg use their own
allocators. CUPTI copy bytes represent recorded transfers. To measure physical DRAM traffic and
SM utilization for a shortlisted kernel, select the relevant stage in Nsight Compute and collect
`dram__bytes_read.sum`, `dram__bytes_write.sum` and `gpu__time_duration.sum` where the driver exposes
hardware counters. Compare the result to the board's bandwidth under its observed clock and power
settings. Kernel-duration sums can exceed wall time when streams overlap.
[Nsight Compute profiling guide](https://docs.nvidia.com/nsight-compute/ProfilingGuide/)
