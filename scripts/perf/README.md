# LocalSR Engine & Host Benchmark Harness

Reproducible benchmark and A/B comparison harness for the LocalSR Python engine (`src/localsr`) and Rust host (`desktop/src-tauri`). Uses real public model weights from `desktop/src-tauri/resources/model-catalog.json` (SHA-256 verified) and deterministic textured photo/video inputs generated locally outside the repository.

## Layout

- `scripts/perf/common.py` — weight catalog selection, SHA-256-verified fetch, deterministic media generation, pixel comparison (`identical`, `max |diff|`, differing pixel share, PSNR), and percentile summaries (`median`, `p10`, `p90`, `min`, `max`).
- `scripts/perf/bench.py` — single-checkout scenario runner (`fetch`, `list`, `run --scenario <name>`).
- `scripts/perf/ab.py` — interleaved (`ABAB...`) A/B runner across worktrees or git refs, wrapping every run with `with-gpu.sh`, verifying identical device and input fingerprints, and emitting a JSON report + Markdown table.
- `desktop/src-tauri/src/perf_bench.rs` — release-mode `#[ignore]` Rust host baseline timing tests (`host_baseline_timings`), invoked by `host_calls` or directly via `cargo test --release`.

## Cache & Media Setup

By default `--cache` resolves to `../Notes/080-work/bench-cache` when `../Notes/080-work` exists, otherwise `$LOCALSR_BENCH_CACHE` or `../.localsr-bench-cache`. It refuses any cache inside the repository or `~/Library`.

```bash
.venv/bin/python scripts/perf/bench.py fetch
```

### Selected Weights (< 400 MB per file, < 1 GB total)

- `compact_x2` -> `realesrgan_x2plus` (`RealESRGAN`, 2x, 67.06 MB; catalog's `"Real-ESRGAN ×2 — Compact"` entry — `model-catalog.json` has no `SRVGG`/`Compact` architecture entries)
- `compact_x4` -> `localsr_quick_x4_v1` (`PULSE`, 4x, 2.48 MB; catalog's `"Compact ×4 photo upscaler"`)
- `span_x4` -> `span_photo_x4` (`SPAN`, 4x, 4.55 MB)
- `realesrgan_x4` -> `realesrgan_x4plus` (`RealESRGAN`, 4x, 67.04 MB)
- `nafnet` -> `nafnet_reds_deblur` (`NAFNet`, 1x, 271.76 MB; `nafnet_sidd_width64` at 464.15 MB is skipped for exceeding 400 MB)
- `face` -> `localsr_faces_x1` (`NAFNet`, 1x `face_recovery`, 68.51 MB)
- `face_landmarker` -> `face_landmarker_bundle` (3.76 MB)

Skipped entries (> 400 MB per-file cap): `nafnet_sidd_width64` (464.15 MB), `birefnet_general` (444.47 MB), `ddcolor_modelscope` (911.91 MB), plus multi-GB diffusion/video entries (`kandinsky_*`, `seedvr2_*`, `flashvsr_v11`).

### Deterministic Inputs (`<cache>/media/`)

Requires local `ffmpeg` (with `libx264`) for the two video clips:

- `photo_24mp.png`: 6000×4000 RGB PNG (multi-scale procedural noise, edges, concentric geometry, crisp text)
- `photo_12mp.png`: 4000×3000 RGB PNG
- `clip_1080p_10s.mp4`: 1920×1080, 24 fps, 240 frames (10 s) H.264 clip with moving textured patch and frame counter
- `clip_720p_10s.mp4`: 1280×720, 24 fps, 240 frames (10 s) H.264 clip

## Scenarios

List all scenario names and descriptions:

```bash
.venv/bin/python scripts/perf/bench.py list
```

### Scenario Groups

1. **Photo inference & save** (`load_ms`, `model_load_ms`, `infer_ms`, `save_ms`, `safe_gc_ms`, `safe_empty_cache_ms`, `tile_median_ms`, `peak_rss_mb`):
   - `photo_x2_compact_x2_{safe,unsafe}` (12 MP, native 2x)
   - `photo_x{2,4}_compact_x4_{safe,unsafe}` (12 MP)
   - `photo_x{2,4}_span_{safe,unsafe}` (12 MP; `photo_x4_span` aliases `photo_x4_span_safe`)
   - `photo_24mp_x4_span_{safe,unsafe}` (24 MP)
   - `photo_x{2,4}_realesrgan_x4_{safe,unsafe}` (12 MP)
   - `photo_x1_{nafnet,face}_{safe,unsafe}` (12 MP, native 1x)
2. **Exports & completion preview**:
   - `export_tiff16` — 12 MP 16-bit TIFF export (`bit_depth=16`, verifies `uint16` TIFF output)
   - `export_png_24mp_x4` — 24 MP x4 (384 MP) PNG export (`compact_x4`)
   - `completion_preview_large` — `render_result_preview` (`max_dimension=2048`) on a cached 384 MP PNG (`24000×16000`), capturing both self and child worker peak RSS
3. **Video x2 frame-by-frame** (`fps`, `infer_fps`, `setup_ms`, `model_load_ms`, `decode_ms`, `infer_ms`, `encode_ms`, `safe_gc_ms`, `safe_empty_cache_ms`, `peak_rss_mb`):
   - `video_x2_{compact_x2,compact_x4,span,realesrgan_x4}_{720p,1080p}[_{safe,unsafe}]`
   - `video_x2_compact_720p` / `video_x2_compact_1080p` (alias `compact_x4` with `safe_memory=True`; `video_x2_compact_x2_{720p,1080p}` runs `realesrgan_x2plus`)
   - Optional `--max-frames N` limits processed frames for quick smoke runs; default is all 240 frames (10 s).
4. **Startup & memory telemetry**:
   - `startup_source` — cold Python source worker spawn to `worker_ready`, `engine_info`, and `capabilities_info`
   - `startup_frozen` — same handshake for a frozen binary passed via `--engine <path>`
   - `memory_snapshot` — `get_memory_snapshot(device)` median/p10/p90 latency over 20 calls
5. **Rust host baseline**:
   - `host_calls` — runs `cargo test --release --lib perf_bench::host_baseline_timings -- --ignored --nocapture`

## Running Scenarios & A/B Comparisons

Run a single scenario (wrap heavy engine/cargo runs with `with-gpu.sh`):

```bash
../Notes/070-work/with-gpu.sh .venv/bin/python scripts/perf/bench.py run --scenario photo_x4_span
```

Run frozen worker startup:

```bash
.venv/bin/python scripts/perf/bench.py run --scenario startup_frozen --engine /path/to/localsr-worker
```

Run an interleaved (`ABAB...`) A/B comparison across two worktrees or git refs:

```bash
.venv/bin/python scripts/perf/ab.py \
  --a v0.7.4-beta \
  --b . \
  --scenario photo_x4_span \
  --runs 5
```

`ab.py` automatically wraps each individual A/B subprocess run in `with-gpu.sh` (override with `--gpu-wrapper` or disable with `--no-gpu-wrapper`), refuses to compare runs with mismatched devices or input fingerprints, compares output pixels (`identical`, `max |diff|`, differing pixel share, PSNR), and writes JSON and Markdown summaries under `<cache>/ab-results/`.

## Desktop window responsiveness

The opt-in browser benchmark imports the desktop Playwright configuration and uses
the e2e fake Tauri host and fixtures. It runs 12 interactions five times each, in one
headless Chromium worker at 1440 × 900. It needs the installed desktop npm dependencies
and Playwright Chromium. It launches neither the app nor an engine and needs no weights.

From the checkout root, with at least 20% free memory on the shared Mac:

```bash
memory_pressure | tail -1
(cd desktop && LOCALSR_WINDOW_PERF_OUT=/absolute/path/to/window-before \
  ../../Notes/070-work/with-gpu.sh node_modules/.bin/playwright test \
  --config perf/window/playwright.config.ts)
.venv/bin/python scripts/perf/window.py /absolute/path/to/window-before
```

Rerun into a different output directory after a change. Pass both directories to
`window.py` to check that the machine, Chromium version, viewport and fixture fingerprint
match and print the before/after and PNG SHA-256 table. Use `--grep` with Playwright to
re-measure an individual interaction. These timings are for local comparisons.

Each run writes a gzip-compressed Chromium trace, a screenshot after the interaction,
and `measurement.json`. The summary ranks interactions by the median of the five run
medians. Its p95 interpolates across the five run medians. With a drag or a scroll each run
uses the median of its measured input events. It reports the first renderer paint or
compositor draw after each input timestamp in that rendering opportunity. When there
is no such trace event, it uses the task immediately after the next animation frame as a
rendering-opportunity estimate and reports how many inputs had a trace paint. This
measures the browser frame, independently of display scanout.

A long task spends over 50 ms on the renderer main thread within the measured window.
Heap values are used JS heap near
the start and end with normal garbage collection. V8 CPU profile samples are attributed
to leaf frames and mapped through Vite's source maps. Job idle reports renderer main
thread busy time as a percentage of the observation window, with 50 progress events
spaced by the host's 100 ms throttle. It also reports renderer process CPU when
Chromium exposes it. Fake-host code runs in the same renderer thread as the app.
The engine and Rust timings have their own scenarios earlier in this guide.
