# Testing

LocalSR has three layers of checks: the automated suite that runs on every
change, the checks a release build performs on its own packages, and manual
acceptance on real hardware.

## Automated checks

`./local-ci.sh` runs, in order: Ruff lint and formatting, workflow syntax
validation (actionlint), lock/version/catalog/architecture/readiness checks, the
Pyright boundary, the offline Python suite, Svelte checks, tests and build,
Rust formatting, Clippy (`-D warnings`) and tests, and wheel/sdist verification.
Dead code is caught by Vulture (Python), Knip (frontend) and the Rust
`dead_code` lint. GitHub Actions runs the same suite on Linux, Windows and macOS
for pushes to `main` and pull requests.

CI runs on GitHub-hosted `ubuntu-24.04`, `windows-2022` and Apple Silicon
`macos-latest`, with lint and platform tests in parallel. Each job uses a fresh
Python 3.11 venv under `RUNNER_TEMP`. Linux and Windows install CPU PyTorch from
the PyTorch CPU index before the project extras, and pip caches are disabled to
limit disk use. Linux tests explicitly install Ubuntu's `ffmpeg` so the external
FFmpeg and legacy-video cases keep running; platform/codec skips still apply.
The Linux test and Preview jobs remove unused hosted-image SDKs before work.
See [ADR 0008](adr/0008-hosted-ci.md).

The Python suite covers the worker protocol, tiled inference geometry, image
metadata and colour handling, video timing (constant and variable frame rate,
trims, rotation, audio copying and conversion), HDR conversion and preservation,
cancellation and recovery through the actual worker loop, the model catalog and
download verification, the updater (signature, checksum, interrupted transfers,
disk space, rollback) and the packaging tools. It uses generated fixtures and
does not download models.

Bounded, fixed-seed property tests add generated cases for interpolation grids,
grey scaling and ICC neutrality, tile stitching, Compare slot/region/viewport
invariants, and release-statement validation. Hypothesis, fast-check and proptest
are development-only dependencies; the properties run a bounded number of cases
and are reproducible in CI.

Real-model checks are separate: `python scripts/validate_live_models.py`
downloads every catalog checkpoint, verifies its hash, loads it through
Spandrel and runs a small inference.

## What a release build verifies

Every release job installs the package it just built and starts the bundled
host in headless mode, which must complete the JSON Lines handshake with the
bundled worker. The publisher then checks the Mach-O, PE or ELF architecture of
every native binary, the Developer ID signature and notarization ticket on
macOS, checksums and distinct digests across all files, and that the frozen
worker contains no codec outside the [media policy](licensing-media.md). An
empty-cache run downloads the Quick and Best models and processes an image
with each.

Release builds also exclude all development diagnostics (`devdiag`) and are
checked by `scripts/check_release_has_no_devdiag.py` across the window bundle,
the Rust host binary and the frozen Python worker.

## Dev-diagnostics builds (`devdiag`)

Development diagnostics can be enabled per layer without changing release
binaries:

- **Rust host:** pass `--features devdiag` (for example
  `cargo test --manifest-path desktop/src-tauri/Cargo.toml --lib --features devdiag`
  or `npm --prefix desktop run tauri -- build -- --features devdiag`). Without
  this feature, `devdiag.rs` and the `devdiag_report` command are not compiled
  and `devdiag::record!` expands to a no-op.
- **Window (Svelte/TypeScript):** build or serve with `--mode devdiag` (which
  loads `desktop/.env.devdiag`, setting `VITE_LOCALSR_DEVDIAG=1`). Playwright
  runs (`npm --prefix desktop run e2e`) start Vite in `devdiag` mode. Without
  this mode, `src/lib/devdiag/` is eliminated from the release bundle.
- **Python engine:** set `LOCALSR_DEVDIAG=1` (also forwarded by a `devdiag`
  host build). Release workers built from `packaging/tauri_worker.spec` exclude
  `localsr.devdiag`.

When enabled, each layer keeps a bounded in-memory ring buffer of
`{t_ms, layer, kind, id, fields}` events, and the host and engine also append
JSON Lines (`host-<pid>.jsonl`, `engine-<pid>.jsonl`) to `<app data>/devdiag/`
(under `LocalSR/next/devdiag`, or `LOCALSR_DEVDIAG_DIR` for the engine).
Nothing is ever sent over a network, and events contain only scalar counts,
ids, sizes and timings — never user file paths, file names or media contents.

Use `scripts/check_release_has_no_devdiag.py {window|host|engine} <artifact>`
to verify a release artifact is clean, or pass `--expect-present` as a positive
control against a `devdiag` build.

## Manual acceptance

Before a package is published it goes through these cases on the target
hardware, with the app installed the way a user would install it:

1. A corrupt video fails with a clear error, and the next job succeeds.
2. An odd-sized RGBA image with a non-ASCII filename exports correctly.
3. A trimmed video keeps its audio and timestamps.
4. Live tiles and the estimate appear during processing.
5. Cancelling a job removes its temporary files.
6. A job after a cancellation or failure runs normally.
7. Completed comparisons can be switched while another job runs; video
   comparisons play and seek.
8. The CPU and GPU benchmarks complete with [stable v4 timings](benchmark.md#stability)
   (at least four timed passes and robust CV at most 5% for every verified scene).
9. An upgrade over the previous version keeps settings, recipes, models and the
   queue.

For each run, record the machine, operating system and driver versions, the
package hash, the model and the input dimensions. Attach the diagnostics from
*Copy diagnostics*, which contain hardware and version details but no file names
or media.

### Recorded results

- **macOS, M1 Pro 16 GB.** All cases with v0.1.1-beta, plus the in-app update
  from 0.1.0-beta.
- **Edit, v0.1.6-beta guard (macOS 26.6.1, M1 Pro 16 GB, other apps open).**
  FLUX.2 klein 4B Q4_0, "make it a sunrise" on a 2048 × 1494 photo at 512 px:
  admitted at 5.4 GiB psutil / 11.0 GiB macOS free, about 130 s, 2.6 GiB peak
  footprint, pressure normal throughout, no swap growth, result written.
- **macOS disk image, v0.1.5-beta (macOS 26.6.1, M1 Pro).** The signed, notarized
  DMG opens in Finder as the drag window: LocalSR left, Applications right, the
  arrow between them on the icon row, LocalSR as the volume icon. The builder's
  read-only check passed (contents, Applications link, app signature).
- **Windows 11, i7-8550U, Intel UHD 620.** All cases with the CPU and DirectML
  test builds: HAT-S and SPAN images and short video, separate CPU and iGPU
  benchmarks, and upgrades through six package versions. The DirectML run
  executed on `privateuseone:0` with `aten::roll` falling back to the CPU.
- **Windows 11 Pro x86-64, Ryzen 9 9950X (62 GB RAM), GeForce RTX 5070 Ti (16 GB,
  Blackwell `sm_120`, driver 621.47; #281).** Full acceptance suite with
  `LocalSR-v0.8.0-beta-Windows-CPU-x86_64-portable.zip` (commit `54108777c`) and
  the in-app CUDA 13.2 engine (`windows-x86_64-cuda`): portable isolation
  (`--headless-smoke-test`), corrupt video rejection and GPU recovery, odd-sized
  32bpp RGBA PNG (`333×217`) with Polish non-ASCII paths, real-model CUDA runs
  (`esrgan_hfa2k_x4` 0.527 s/MP, `realplksr_nomoswebphoto_x4` 0.057 s/MP,
  `fbcnn_color` + `realplksr`, `fbcnn_color` + `kandinsky_imagesr_2_q8` BF16
  6.47 s/MP) and Benchmark v4 (`GPU: 3082`, Quick 0.15 s/MP at 97.67 dB, Best
  1.88 s/MP at 92.92 dB, all 16 stand-in architectures `ok` on `cuda:0`).
- **Fedora 44, RX 9060 XT.** All cases with the CPU and ROCm workers, a
  five-minute 480×854 clip at 2× (9,000 frames in 99.5 minutes, audio intact),
  a six-frame 4K→8K export, recovery from a forced output-size failure, and
  short SeedVR2 3B FP8 exports (five 4K frames in 278 s at a 9.9 GiB peak).
- **Video formats.** Real fixtures for MPEG-4 Part 2/PCM AVI, MJPEG/ADPCM AVI,
  DivX/MP3, WMV2/WMA, MPEG-2/MP2, VOB MPEG-2/AC-3, H.264/AAC transport stream,
  FLV/MP3 and H.263/AAC 3GP decode with correct timestamps and soundtrack
  duration; a 352×288 interlaced anamorphic MPEG becomes 384×288 and matches
  an FFmpeg BWDIF reference. With the royalty-free runtime, the
  patent-encumbered codecs among these go through the user's FFmpeg. OGV is
  accepted by extension and has no real-file result yet.
- **Restoration guards.** Of eleven scanned documents that made NAFNet
  unstable, two are still rejected after bounded retries; no output is written
  for them.

## Reporting hardware results

Volunteer results on other GPUs are welcome. Open a
[bug report](https://github.com/HerRei/local-upscale/issues/new/choose) with the
device, driver, package hash, model, input size and the outcome, whether it
passed or failed. Please say which device the app reported as the processing
device, so a CPU fallback is not mistaken for a GPU result.
