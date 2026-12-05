# Model candidates for the next mobile release (2026-11-28)

Measurement only. The app still ships Best (PULSE-48 v1) and Fast (SPAN-28 v1); nothing here changes the
catalog, the UI or the bundled models. Part 1 is measured on a Mac (M1 Pro). Part 2 is the benchmark the
owner runs on a connected iPhone 11 Pro (A13) and iPhone 17 Pro (A19 Pro), and on an Android phone later.
Research background: `Research notes/LocalSR mobile engine/xs-s-m-devices-2026-11-28.md` (its latency table is
an extrapolation; the numbers below replace its M1 Pro anchor).

Candidates:

| Key | Model | Params | Checkpoint |
|---|---|---|---|
| xs | PULSE 48x8 (XS checkpoint) | 0.35 M | `timing/xs/xs_pulse48_lens_dino_gan_s100_flat_x4.safetensors` |
| s | PULSE 64x8 | 0.62 M | `4xLocalSRPhoto_PULSE-64x8.safetensors` |
| m | PULSE 96x12 | 2.03 M | `4xLocalSRPhoto_PULSE-96x12.safetensors` |
| best | PULSE-48 v1 (in the app) | 0.35 M | `localsr_photo_pulse48_v1_x4` |
| fast | SPAN-28 v1 (in the app) | n/a | `localsr_photo_span28_v1_x4` |

All five use the app's I/O contract: Core ML FP16 `image` [1,3,384,384] to FP16 `out` [1,3,1536,1536];
LiteRT float32 NHWC [1,384,384,3] to [1,1536,1536,3] with FP16 weights. No INT8/W8 quantisation anywhere.

## Part 1: Mac measurements (M1 Pro, 16 GB, macOS 27.2, Xcode 27.2)

The M1 Pro Neural Engine is A14 generation (research note), so it is a proxy for an A14, not for an A13 or an
A19 Pro. The Mac was not idle (a desktop build ran in parallel); the 30 timed runs per cell are tight
(min and median within 1 to 3 %), and a second full pass (all cells in one process) reproduced every median within about 1 %.

### Method

- Export: `tools/export_models.py --set candidates` (same pipeline as the shipped models: torch FP32 to Core ML
  ML Program FP16 compiled with `coremlcompiler`; torch to LiteRT FP32 then FP16 weight casting). The checkpoints
  are copied into the git-ignored `Models/candidates-src/` first; the outputs go to the git-ignored
  `Models/ios-candidates/` and `Models/android-candidates/`. `--set candidates --check` verifies them against
  PyTorch FP32 on the probe tile (all pass: Core ML CPU at least 63 dB, ANE at least 70 dB, LiteRT CPU at least 75 dB).
- Sizes: `bench_candidates.py sizes`. "tar.gz" is the `.mlmodelc` folder as a gzip -9 tar (what a download would carry).
- Timing, placement, PSNR, memory: the Swift runner `tools/mac_bench/main.swift` on top of
  `Darwin/BenchTests/CoreMLBenchCore.swift`. It mirrors `CoreMLEngine` (FP16 planar input, output written into a
  caller buffer through `outputBackings`, async `MLModel.load`). Per cell: 5 warm-up predictions, then 30 timed
  predictions; the table shows the median. One process per model and compute unit, so the memory column belongs to
  that one cell. ms per MP = ms per tile / 0.147456 MP (a 384 x 384 input tile).
- Placement: `MLComputePlan` with `.cpuAndNeuralEngine`, counted per operation with a device usage and weighted by
  `estimatedCost` (same method as `AppleBenchmark.placement`).
- PSNR: output of the Core ML model on the unit against the PyTorch FP32 output of the same checkpoint (raw, unclamped,
  signal peak 1.0), on a real photo crop.
- Test image: `docs/assets/marseille-detail-output.webp`, centre 320 x 320 crop resized to 384 x 384 with Lanczos
  (`Darwin/BenchTests/bench_tile.png`). It is the only real photograph in the repo. Deviation from the brief: it is
  Tim Ziegelbaum's photo under the Unsplash licence, not public domain (see `docs/assets/README.md`), and it is a
  detail that LocalSR already upscaled 4x, so it is smoother than a camera original. PSNR against the FP32 reference of
  the same model is still meaningful for the FP16/ANE/GPU error, but a hard synthetic tile (the app's `probe.png`)
  is listed as well because it stresses the arithmetic more.
- Peak memory: `phys_footprint` of the runner process (`ledger_phys_footprint_peak`). The baseline before loading is
  about 63 MB (Swift runtime, Core ML, the tile); the 28 MB that every cell adds is our own output buffer plus
  input. Neural Engine working memory lives outside this process and is not visible here. On iOS the device
  benchmark also records `os_proc_available_memory()`.

### Sizes

| Model | .mlmodelc KB | .mlmodelc tar.gz KB | .tflite KB |
|---|---|---|---|
| Best (PULSE-48 v1) | 726 | 648 | 725 |
| Fast (SPAN-28 v1) | 342 | 281 | 343 |
| XS (PULSE 48x8) | 726 | 648 | 725 |
| S (PULSE 64x8) | 1244 | 1133 | 1244 |
| M (PULSE 96x12) | 4021 | 3698 | 4019 |

XS has the same architecture as Best (the same ops and the same size); only the weights differ.

### Core ML on this Mac, photo tile

| Model | Units | ms/tile (median) | min | p90 | ms per input MP | PSNR vs FP32 (dB) | Peak footprint MB |
|---|---|---|---|---|---|---|---|
| Best | CPU_AND_NE | 18.68 | 18.53 | 18.85 | 126.7 | 71.08 | 92 |
| Best | CPU_AND_GPU | 28.16 | 27.87 | 29.27 | 190.9 | 72.58 | 154 |
| Fast | CPU_AND_NE | 11.32 | 11.23 | 11.43 | 76.8 | 62.56 | 92 |
| Fast | CPU_AND_GPU | 14.99 | 14.80 | 15.22 | 101.7 | 73.62 | 156 |
| XS | CPU_AND_NE | 18.59 | 18.37 | 19.33 | 126.1 | 69.10 | 91 |
| XS | CPU_AND_GPU | 28.13 | 27.96 | 29.06 | 190.8 | 70.26 | 154 |
| S | CPU_AND_NE | 24.08 | 23.90 | 24.70 | 163.3 | 69.99 | 92 |
| S | CPU_AND_GPU | 35.93 | 35.58 | 36.99 | 243.7 | 71.92 | 172 |
| M | CPU_AND_NE | 68.00 | 67.29 | 71.44 | 461.1 | 67.85 | 92 |
| M | CPU_AND_GPU | 106.95 | 106.09 | 108.23 | 725.3 | 69.93 | 211 |

On the hard synthetic probe tile the same cells give 61.2 to 71.8 dB on the ANE and 71.9 to 73.1 dB on the GPU
(raw numbers in `model-candidates-2026-11-mac.json`). Every ANE output is above the app's 45 dB device-check bar by
a wide margin, so these three models do not show the INT8-style corruption. Fast on the ANE is the weakest (62.6 and
61.2 dB), as in the earlier check (`tools/README.md`).

What it means, against the research note: S costs 1.3 x XS (the note assumed 1.8 x) and M costs 3.7 x XS (the note
assumed 6 x) on the A14-class ANE, so M is less expensive than projected. XS and Best are identical in time. The
research note's 151 ms/MP for XS includes Python overhead; the native number is 126 ms/MP.

The GPU is slower than the ANE for all five models (1.3 to 1.6 x) and needs 60 to 120 MB more process memory.

### Compute placement (CPU_AND_NE)

| Model | Ops with a device | on ANE | on GPU | on CPU | ANE share of estimated cost | pixel_shuffle placed on |
|---|---|---|---|---|---|---|
| Best | 40 | 40 | 0 | 0 | 100 % | ANE, ANE |
| Fast | 62 | 62 | 0 | 0 | 100 % | ANE |
| XS | 40 | 40 | 0 | 0 | 100 % | ANE, ANE |
| S | 40 | 40 | 0 | 0 | 100 % | ANE, ANE |
| M | 56 | 56 | 0 | 0 | 100 % | ANE, ANE |

This is placement on the M1 Pro (A14 generation). The A13 and A19 Pro can differ; the iPhone benchmark records
the same table per device.

### Pixel shuffle and the op lists

Core ML (`model.mil`, counted by `bench_candidates.py mil`): the upscaling stays a native `pixel_shuffle` op, none
is decomposed into reshape/transpose. The PULSE models (Best, XS, S, M) have two `pixel_shuffle` ops, SPAN-28 has one.

Core ML op counts without constants: Best, XS, S: conv 19, relu 8, add 10, pad 1, pixel_shuffle 2. M: conv 27,
relu 12, add 14, pad 1, pixel_shuffle 2. Fast: conv 22, silu 12, sigmoid 6, sub 7, mul 7, add 6, concat 1, pixel_shuffle 1.

LiteRT (`bench_candidates.py tflite`, the `ai_edge_litert` interpreter's op list):

| Model | Ops |
|---|---|
| Best, XS, S | DEQUANTIZE 19, CONV_2D 18, ADD 10, TRANSPOSE 8, RESHAPE 5, GATHER_ND 2, DEPTHWISE_CONV_2D 1 |
| M | DEQUANTIZE 27, CONV_2D 26, ADD 14, TRANSPOSE 8, RESHAPE 5, GATHER_ND 2, DEPTHWISE_CONV_2D 1 |
| Fast | DEQUANTIZE 22, CONV_2D 22, LOGISTIC 18, MUL 18, SUB 7, ADD 6, TRANSPOSE 4, RESHAPE 3, CONCATENATION 1 |

Findings (none of them changes what ships; they are the risks for an Android GPU/NPU path):

1. Depth-to-space does not survive as one op in the `.tflite` files. No model contains `DEPTH_TO_SPACE`, today's
   Best and Fast included. `litert_torch` lowers the pixel shuffle into RESHAPE/TRANSPOSE chains. The last stage of the PULSE
   models (ops 51 to 62 of XS) uses intermediate shapes such as [3,4,147456,4] and [3,4,384,1536]; SPAN-28 has one
   RESHAPE/TRANSPOSE/RESHAPE with a 147456-wide dimension. All tensors are rank 4 or lower.
2. The PULSE models contain 2 `GATHER_ND` ops (ops 44 and 46 of XS), which implement the 2-pixel border padding of the
   input (Core ML's single `pad` op) in front of the 5 x 5 depthwise convolution of the input stem.
   TensorFlow 2.20's static check, `tf.lite.experimental.Analyzer.analyze(model_path=..., gpu_compatibility=True)`,
   reports all five files (Best, Fast, XS, S, M) as "compatible with GPU delegate", GATHER_ND and the 147456-wide
   reshapes included (checked 2026-11-28). So no op is rejected by the GPU delegate's rules; what is left is the
   runtime risk the analyzer itself names (texture limits, speed of these ops on a given GPU). Only a phone shows
   that: the `ModelBenchInstrumentedTest` below (GPU_ONLY compile fails, or GPU_WITH_CPU_FALLBACK is much slower than
   GPU_ONLY).
3. `bench_candidates.py tflite` flags ops that touch a dimension above 16384 (a typical GPU texture limit; a
   heuristic, not a documented rule). It flags the reshape/transpose chain of the pixel shuffle in every model.
4. DEQUANTIZE ops are the FP16 weight constants (weight-only FLOAT_CASTING); the GPU and NPU delegates fold them.

The possible fix (an explicit `DEPTH_TO_SPACE` and a padding that lowers to PAD/MIRROR_PAD instead of `GATHER_ND`) is a change
to the export, not a measurement, so it is not done here.

## Part 2: runbook

### What was built

- `Darwin/BenchTests/ModelBenchTests.swift` and `CoreMLBenchCore.swift`: XCTest target `LocalSRBench` (a
  UI-testing bundle, scheme `LocalSR Bench`). It holds the candidate models (`Models/ios-candidates`, a folder
  reference), copies of Best and Fast, and `bench_tile.png`. The app target and its Resources phase are unchanged:
  the candidates are not in the shipping app. A hosted unit-test bundle was tried first; Xcode refuses to build it for a
  generic iOS device ("Could not find test host"), so it is a UI-testing bundle, which runs in its own runner app.
- The test skips on the simulator (`XCTSkip`, verified: "1 test skipped, 0 failures"). It also fails with a clear
  message if the candidates were not exported before the build.
- `mobile/Android/app/src/androidTest/kotlin/local/sr/ModelBenchInstrumentedTest.kt` plus the Gradle task
  `stageLocalsrBenchAssets` (models are assets of the test APK only). It is skipped unless `-e bench 1` is passed.

### iPhone (iPhone 11 Pro and iPhone 17 Pro, one after the other)

Once on the Mac, in `mobile/`:

```sh
python=../.venv/bin/python
$python tools/export_models.py --set candidates     # about 90 s; builds Models/ios-candidates and android-candidates
```

On the phone: Settings > Privacy & Security > Developer Mode on (the phone restarts), unlock it, trust the Mac,
Settings > Display & Brightness > Auto-Lock > Never for the run, Low Power Mode off, plugged in, leave it for
a minute to cool between devices. The project already has the owner's signing team; the run installs the LocalSR
app and the `LocalSRBench-Runner` app on the phone, as the UI tests do.

```sh
xcrun devicectl list devices                         # note the Identifier (UDID) of the phone
cd mobile
xcodebuild test -workspace Project.xcworkspace -scheme "LocalSR Bench" \
  -destination 'platform=iOS,id=<udid>' -derivedDataPath DerivedData \
  -resultBundlePath ~/Desktop/bench-<device>.xcresult \
  SKIP_ACTION=none -skipPackagePluginValidation -skipMacroValidation -allowProvisioningUpdates
# optional: more timed tiles per cell (default 30), e.g. a thermal check
TEST_RUNNER_BENCH_RUNS=200 xcodebuild test ...same arguments...
```

A run is 5 models x 2 compute units plus one CPU_ONLY pass per model: a few minutes, longer on an A13 (the first run
also compiles each model for the Neural Engine: `loadMs` of the first cell can be several seconds). Collect the JSON:

```sh
xcrun xcresulttool export attachments --path ~/Desktop/bench-<device>.xcresult --output-path ~/Desktop/bench-<device>-out
ls ~/Desktop/bench-<device>-out      # localsr-model-bench-<iPhoneNN,N>.json plus manifest.json
```

The JSON is also printed as one line starting with `LOCALSR_BENCH_JSON` (visible in the Xcode console and in
`xcresulttool get log`, but `xcodebuild` itself may not forward a device test's stdout) and is written to the runner's
`Documents` folder. The attachment in the `.xcresult` is the reliable copy. Not verified here: no device was connected.

JSON fields: `deviceIdentifier` (for example `iPhone12,3`), `operatingSystem`, `physicalMemoryMB`, `lowPowerMode`,
`thermalStateAtStart`, and per model and unit (`CPU_AND_NE`, `CPU_AND_GPU`): `tileMsMedian/Min/P90/Max`,
`msPerMegapixel`, `psnrVsCPU` (against that model's `CPU_ONLY` output, FP16 against FP16), `loadMs`,
`availableBeforeLoad / AfterLoad / AfterPredict` (`os_proc_available_memory`, bytes), `footprint*MB`,
`thermalBefore/After`, and `placement` (the `CPU_AND_NE` rows: op counts and cost shares per device, operators that
do not prefer the Neural Engine, and where `pixel_shuffle` runs). A model that fails to load or run keeps an `error`
string and fails the test.

What to look at: A13 `placement` (does every op stay on the ANE, in particular `pixel_shuffle`), `psnrVsCPU` of
`CPU_AND_NE` (below 45 dB means the app's device check would reject the NPU), ms per MP of XS/S/M, and
`availableAfterPredict` of M.

### Android (when a phone is connected)

```sh
. ~/"Resources/Research notes/LocalSR mobile engine/android_env.sh"
adb devices                                          # USB debugging on; the phone must be listed as "device"
cd mobile
gradle -p Android :app:connectedDebugAndroidTest \
  -Pandroid.testInstrumentationRunnerArguments.class=local.sr.ModelBenchInstrumentedTest \
  -Pandroid.testInstrumentationRunnerArguments.bench=1
# optional: -Pandroid.testInstrumentationRunnerArguments.runs=100
adb logcat -d -s LocalSRBench | grep LOCALSR_BENCH_JSON      # one-line JSON
adb pull /sdcard/Android/data/com.hermesreisner.localsr/files/ ~/Desktop/bench-android   # localsr-model-bench-<model>.json
```

The application id is `PRODUCT_BUNDLE_IDENTIFIER` from `Skip.env` (`com.hermesreisner.localsr`; the test APK is `.test`, checked in the built APK). Without Gradle: install both APKs
(`.build/Android/app/outputs/apk/{debug,androidTest/debug}/`) and run
`adb shell am instrument -w -e class local.sr.ModelBenchInstrumentedTest -e bench 1 com.hermesreisner.localsr.test/androidx.test.runner.AndroidJUnitRunner`;
the result also appears as `INSTRUMENTATION_STATUS: localsr_bench_json=`. Without `-e bench 1` the test is skipped, so the
regular `connectedDebugAndroidTest` (emulator) is unaffected.

Cells per model: `CPU` (XNNPACK), `GPU_ONLY` (`CompiledModel.Options(GPU)`, a compile error means some op is not
supported on the GPU and the message names it), `GPU_WITH_CPU_FALLBACK` (`Options(GPU, CPU)`), and `NPU` when the
vendor runtime is present. `tileMsMedian` and `msPerMegapixel` as on iOS, `psnrVsCpu`, `compileMs`, `pssBefore/AfterKb`.
The `CompiledModel` API does not report delegate partition counts, so the CPU fallback of `GATHER_ND` and of the
depth-to-space chain is read from (a) whether `GPU_ONLY` compiles, (b) `GPU_WITH_CPU_FALLBACK` against `GPU_ONLY` and `CPU`
timing, and (c) `delegateLog`, the compile-time logcat lines that mention partitions, delegates, nodes or fallbacks.
This was compiled but never run on a phone.

### Reproduce the Mac numbers

```sh
cd mobile
W=/tmp/localsr-bench
../.venv/bin/python tools/bench_candidates.py prepare $W      # photo tile + FP32 references (about 3 min)
swiftc -O -o $W/macbench Darwin/BenchTests/CoreMLBenchCore.swift tools/mac_bench/main.swift
for k in best fast xs s m; do                                  # one process per cell: clean memory numbers
  case $k in best|fast) d=Models/ios;; *) d=Models/ios-candidates;; esac
  for u in ane gpu; do
    $W/macbench --input $W/photo/input.png --out $W/cell_${k}_$u.json --runs 30 --warmup 5 --units $u --no-cpu-ref \
      --model "$k=$d/localsr_$k.mlmodelc=$W/photo/ref_$k.f32"
  done
done
../.venv/bin/python tools/bench_candidates.py sizes $W; ../.venv/bin/python tools/bench_candidates.py mil $W
../.venv/bin/python tools/bench_candidates.py tflite $W
```

The first two runs of a model include the ANE compile (`loadMs`); the table uses the warmed numbers.
`tools/bench_candidates.py report $W` prints the tables from the merged `result_photo.json`.
