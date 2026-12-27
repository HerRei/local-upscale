# LocalSR benchmark

## Benchmark v4 (`localsr-benchmark-v4`, the leaderboard's benchmark)

**Benchmark v4 is frozen.** The score's definition (the two synthetic-weight workloads, their
shape manifests, the weight generator, its initialisation and calibration constants, the
clean-up step, the scenes, tile and halo, FP32 precision with TF32 off, the warm-up and
measurement rules, the accuracy thresholds, the part weights, the references and the rounding)
is fixed by `localsr-benchmark-v4` and checked by `tests/test_benchmark_v4_frozen.py` and its
golden values. A change to any of these makes a different benchmark: it needs a new version id,
its own board section and the owner's decision. Architecture timing for estimates
(`benchmark_profiles.json.gz`, `sweep_revision`) is not part of the score and may change in any
release. Runtime upgrades (PyTorch, drivers, the OS) are not version changes; their effect on
the reference Mac is listed in the drift log below.

### What runs

**Run benchmark** in Settings > Benchmark needs no download. LocalSR writes three fixed
workloads into its cache and times them on every device it finds:

| Part     | Workload                                                             | Runs on       | Weight | Reference (s per input MP) |
| -------- | -------------------------------------------------------------------- | ------------- | ------ | -------------------------- |
| Quick    | `bench_v4_pulse_64x8`: the shapes of LocalSR Quick ×4 (PULSE 64×8)   | CPU, GPU, NPU | 0.42   | 0.3591                     |
| Best     | `bench_v4_realplksr_64x28`: the shapes of RealPLKSR NomosWebPhoto ×4 | CPU, GPU      | 0.43   | 7.706                      |
| Clean-up | `bench_v4_cleanup`: a frozen copy of the dehalo and sharpen steps    | CPU           | 0.15   | 0.047743                   |

- The weights are generated, not downloaded: SplitMix64 numbers, LeCun-scaled, and the output
  layer calibrated so the picture keeps its brightness (`synthetic_weights.py`,
  `benchmark_v4_workloads.json`). On an M1 Pro they take the real models' time on the GPU,
  the Neural Engine and the CPU to within about 2 %; their output is not a useful picture.
- Scenes: `s1` 256×256 and `s2` 512×384, both in 256 px tiles with a 16 px halo, all FP32;
  the clean-up step runs on a 1024×768 scene for at least 3 s and four passes.
- Devices: the CPU first, then each GPU (Metal, CUDA, ROCm, Intel XPU, DirectML, OpenVINO GPU),
  then each NPU (Apple Neural Engine through Core ML, OpenVINO NPU, Snapdragon). A row counts only
  if it ran where it says (a Core ML row on the Neural Engine, an ONNX row on its own provider,
  a PyTorch row on its device in FP32) and its 8-bit output on `s1` and `s2` is within 50 dB
  (GPU) or 45 dB (NPU) PSNR of the CPU's. Each accelerator row keeps that PSNR (200 dB stands
  for a bit-identical output). A Core ML row proves that Core ML ran with the Neural Engine
  allowed, not that every operation ran there: Core ML may still put some of them on the CPU.
  That can only make the row slower, so a Neural Engine score is a lower bound.
- Quick and Best start with at least two warm-up passes. Warm-up ends after 8 s or when
  three consecutive rolling windows of four passes each have a robust CV below 5%.
  Each scene then runs for at least four timed passes and 5 s, or two passes once 14 s
  have gone by. The CPU parts use the thread count a short probe found fastest (physical
  or logical cores), in PyTorch and in
  OpenCV (the clean-up step), whatever else is running. A part that runs out of memory at the
  frozen tile size fails as `memory`; it is never timed with smaller tiles.
- Integrity: the workload files must hold the frozen tensors, and the CPU output must match the
  frozen 8×8 block means within 0.25. Otherwise the result says `workload_check: failed` and
  cannot be uploaded.

### Stability

For each scene, including clean-up, the engine computes the robust coefficient of variation
(CV) from the timed passes as `0.7413 × (Q3 − Q1) / median`. The quartiles come from
`statistics.quantiles(seconds, n=4, method="inclusive")`. The interquartile range (IQR)
limits the effect of an isolated stall in a long run while still detecting a slowdown that
affects 40% of passes.

A run is marked stable when every scene in every verified row has an unrounded robust CV of at
most 5%. Each row reports its worst scene and the run reports its worst verified row in
`cv_percent`, rounded to two decimal places. The public leaderboard accepts runs with a rounded
worst CV of at most 10% so short millisecond GPU passes with OS scheduling jitter can still be
shared. A slow scene may time only two or three passes;
for those the CV is the population CV (`pstdev / mean`), so a slow machine can still have a
stable run. With fewer than two passes, or a nonpositive median or mean, the CV is infinite
and reported as `null`.

### Score

Each part scores `max(1, round(1000 × reference ÷ seconds per input MP))`, from the seconds as
reported (4 significant digits; halves round up). A bucket score (CPU, GPU, NPU) is the weighted
geometric mean of one device's own parts (CPU: all three; GPU: Quick and Best; NPU: Quick), and
the bucket shows its best device. Two devices are never mixed into one bucket score. The overall
score takes the fastest verified row of each part and needs all three. 1000 is a fixed scale
point (an M1 Pro's GPU and Neural Engine), not a target.

### Estimates for every model (unscored)

Every run then times a stand-in of each kind of model LocalSR ships (one profile per distinct
set of layer shapes, generated like the score's workloads) on the device and route an Auto job
would use, plus the Neural Engine where Core ML takes that kind of model. Each model in the
library then gets a time from this computer, downloaded or not; the table marks such times
**Estimate**, and a model's own measured times replace them. The phase stays within min(240 s,
600 s − time already used). It first releases the score's models. Each profile carries its
memory peak, measured on 256 px and 128 px tiles; it is timed on the larger tile whose peak plus
a quarter stays within a quarter of the computer's memory and leaves 1.5 GB free, or not at all
(the model keeps a rough estimate). It runs after the score and gets copies of its rows, so it
cannot change a score.

### Upload (schema 3)

The leaderboard accepts only `localsr-benchmark-v4` results in upload schema 3, carrying the
spec digest (a hash of every frozen constant and both workloads; the server refuses any other
value, so a build that changed one cannot join the board), the hardware names (the processor by
its brand as Windows, Linux or macOS reports it, without trademark marks or clock speed; on
Linux on ARM, its cores), the scores, one row per scored part and device (`device_slot` tells
two GPUs of one type apart), the integrity fields and, when the estimate phase ran, the
model-type times (`arch_speeds`, at most 64 rows of profile id, device type, precision, unit,
seconds and spread). The server recomputes every score from the rows and refuses anything else.
"Show the exact data" shows the text that is sent.

The frozen v4 `spec_digest` is
`2b39c967d1904314b1d7cdf8112e58a5d679b47e029e3643df807c2bae4aee13`.

### Drift log (reference Mac: M1 Pro, 16 GB)

| Date       | Runtime                  | Overall | CPU | GPU | NPU  | Note                                                  |
| ---------- | ------------------------ | ------- | --- | --- | ---- | ----------------------------------------------------- |
| 2026-12-18 | PyTorch 2.13, macOS 27.2 | 1003    | 153 | 779 | 1003 | Reference timings of v3.1 (quiet Mac) on the v4 scale |

## Workload v1 (command line)

`localsr-benchmark-v1` is a deterministic, local workload for comparing one LocalSR installation
over time. It is not a universal hardware ranking and results are comparable only when the workload
version is identical.

The workload creates a code-generated 128×128 RGB pattern, uses the checksum-verified
`span_photo_x4` Quick checkpoint at native 4× scale, FP32, 128-pixel tiles, and a 16-pixel halo. It
runs one unmeasured warm-up and five measured frames through the same `InferenceEngine.process_frame`
path used for production frame-by-frame video. No user media or benchmark result leaves the device.

The result records the backend/device, model and scale, dimensions, warm-up/measured counts, median
and p95 inference time, end-to-end frames per second, processed input megapixels per second, total
elapsed time, best-effort peak process RSS, and workload version. The transparent score is:

```text
score = end-to-end processed input megapixels per second × 1000
```

Higher is better only for `localsr-benchmark-v1`. The GUI can cancel the run, copy its JSON, export
it atomically, and keeps only the latest result in LocalSR's application state. The CLI equivalent
is:

```bash
localsr benchmark --device auto --json
```

The benchmark and production jobs share one worker queue and never execute concurrently.
