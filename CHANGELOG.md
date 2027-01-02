# Changelog

## [0.8.6-beta] - Unreleased

### Fixed

- **macOS 14 Sonoma Apple Silicon fallback (#350, #359):** Disables Apple GPU, Metal, Core ML, and MLX acceleration on macOS 14 Sonoma (where the current PyTorch runtime crashes on launch), falls back cleanly to CPU, and shows a note in **Hardware** explaining that Apple GPU acceleration requires macOS 15 Sequoia or newer.
- **SeedVR2 memory check on Macs (#356, #359):** Evaluates the Apple Silicon SeedVR2 UI memory check against installed unified memory instead of instantaneous reclaimable RAM so `SeedVR2-3B Q4` is no longer locked out on 16 GB+ Macs when macOS holds file caches, and passes cropped preview dimensions into SeedVR2 live patch previews.
- **Windows External FFmpeg picker and validation (#360):** Filters the Windows program picker to `*.exe` and `*.com`, validates chosen and detected FFmpeg programs before saving in **Settings › Storage** and the FFmpeg notice (including requested export codecs and stale-selection guards), rejects failed `-encoders` probes, turns `WinError 193` into an actionable message naming the chosen file and suggesting `ffmpeg.exe` or **Find installed**, and removes redundant `\\?\` verbatim prefixes from auto-detected short Windows paths when canonical identity matches.
- **CPU benchmark confirmation and discrete Intel Arc OpenVINO detection (#345):** Asks before running a benchmark on CPU while a dedicated graphics card is present, and excludes discrete Intel Arc GPUs from integrated-GPU OpenVINO filtering (@RickiNano).
- **Pillow 13.1 RGBA palette transparency (#355):** Preserves transparency cleanly on palette-indexed RGBA images under Pillow 13.1.

## [0.8.5-beta] - 2027-01-02

### Fixed

- **Windows Defender false positive on installer download (#348):** Moved Windows file-association registration, crash recovery, and legacy `0.8.3` registry cleanup out of NSIS `System.dll` FFI macros into compiled Rust inside `localsr-next.exe`, upgraded pre-`0.8.4` NSIS installations in place without running their legacy `APP_UNASSOCIATE` uninstaller, and added a Microsoft Defender (`MpCmdRun.exe`) Mark-of-the-Web scan check to the Windows installer CI pipeline.
- **SeedVR2 tile grid on Mac (#346):** Increased the Apple Silicon (`mps`) SeedVR2 VAE tile size from `128 px` (`16 px` overlap) to `256 px` with `64 px` overlap, accumulated overlap blends in `float32`, and restarted the VAE frame pass in PyTorch if an MLX `float16` tile overflows so low-contrast and dark video scenes no longer show a visible tile grid.
- **Video patch preview with External FFmpeg (#347):** Routed single-frame and temporal video decoding in the live preview patch through the media bridge (`SystemCodecs` and user-selected External FFmpeg) over a bounded time window instead of only the bundled decoder, and re-probed failed videos automatically when External FFmpeg is selected in **Settings › Storage**.

## [0.8.4-beta] - 2027-01-01

### Fixed

- **Windows file associations & Explorer "Type" column (#338, #342):** Fixed the Windows NSIS installer overwriting `Software\Classes\.<ext>` for the 43 image, RAW, and video formats and replacing their "Type" descriptions in Windows Explorer and Directory Opus with `Image that can be enhanced by LocalSR` or `Video that can be enhanced by LocalSR Labs`. Media extensions now register only as **Open with** candidates under `Software\Classes\Applications\localsr-next.exe\SupportedTypes`, while `.localsr-run` remains associated cleanly without clobbering backups across updates. Upgrading removes legacy LocalSR media associations in the upgraded installation scope (CurrentUser or AllUsers; if installed in both scopes, upgrade both), restores previous handlers where a usable backup exists, and notifies Windows Shell to refresh associations; users who manually picked LocalSR as the default app for a media type may need to re-select their preferred default app.
- **Kandinsky VSR 2.0 on 24 GB+ Apple Silicon Macs (#339):** Scaled the Apple GPU memory budget proportionally with installed unified memory above 16 GB (`10.5 GB` on 24 GB Macs, keeping the `7 GB` budget on 16 GB Macs) so `1080p → 4K` (`2×`) is no longer refused against the 16 GB cap, stopped the Metal watermark calculation from subtracting baseline worker process memory below the admitted plan's stage need during `720p → 1440p` (`2×`), freed transient MLX DiT tensors before copying outputs back to PyTorch MPS, and kept out-of-memory diagnostics aligned with the active frame-window size after plan step-downs.
- **Bounded older-release `upgrade_check` runtime (#333, #340):** Bounded default `scripts/upgrade_check.py` runs, probe cache keys, and macOS release scripts to `O(epochs)` representative updater/chunk boundary releases plus the two newest published releases on CPU/Apple Silicon (`(oldest, newest)` on multi-GB GPU editions and Intel Mac, with `--all-older-releases` / `LOCALSR_ALL_OLDER_RELEASES=1` for full sweeps) and pruned unselected tag binaries from `--probe-cache` so Windows CUDA and Intel Mac release verification no longer time out as `OLDER_RELEASES` grows (@RickiNano).

## [0.8.3-beta] - 2026-12-30

### New

- **Russian interface (`ru`, #321):** Settings › General › Language adds a Russian translation (`Русский`) covering all 4,381 interface, Model library, Benchmark and error strings (@gsergm), with Slavic four-form plural support in the system tray, automatic system language detection on first launch, and full support in the offline translation editor (`translate/LocalSR-translate.html`).

### Fixed & polished

- **MI-GAN download link & release URL verification:** Fixed the pinned Hugging Face revision for `MI-GAN` (`migan_pipeline_v2.onnx`, used by **Dust & scratches** and **Remove objects**) so automatic downloads succeed instead of returning HTTP 404, and added offline and live release-preflight URL verification across all 145 model and editing catalog entries.
- **Windows 11 `Everyone on this computer` `Program Files` check (#320):** Fixed the NSIS directory security validator on Windows 11 systems where the system volume root (`C:\`) carries a non-default owner under High or System Mandatory Integrity (`NO_WRITE_UP`) or effective `Modify` permissions blocked by `C:\Program Files`'s protected DACL, resolved local `Administrator` and joined domain admin SIDs via LSA policy, unified installer and uninstaller token-elevation detection, re-checked `$INSTDIR` immediately after creation, and surfaced concrete rejection codes when a folder fails validation.
- **First-run engine summary (#323):** The first-run hardware notice now names the currently active engine and the download size of the recommended GPU engine (@vinzify).
- **Model library, Plan sheet & macOS window controls (#324, #326):** Styled **Use for this job** as the primary accent button for installed models in the Model library, placed stage notes such as **Labs** directly below the model name in **Plan** (#326), widened wide-macOS top notices to `96 px` clear of the window controls, and returned keyboard focus to the pressed Start button after a refused edit (#324, @RickiNano).
- **Manual package upgrades over prior in-app updates:** Installing a newer `.dmg` or package over a profile that previously ran an in-app update now starts the new bundle's compatible engine instead of an older same-backend `active-engine.txt`, while preserving cross-backend GPU engine downloads (`CUDA`, `ROCm`, `DirectML`, `XPU` on a `CPU` package).
- **Video preview & `Live ×2` cleanup (#316, #322):** Cleared cached `source_video` live preview JPEGs when jobs end or media is cleared, preserved converted single-source video preview clips across in-app engine switches, and fixed `live_video.stream()` so stage errors propagate instead of reporting as cancellations.

## [0.8.2-beta] - 2026-12-29

### New

- **Steppe 2.1 Recursive photo and cut-out upscalers (`20M`, `100M`, `500M`) in Labs (#295).** The
  Model library adds TensorForger's MIT-licensed `Steppe-AyVAE-2D` recursive 1-step latent upscaler
  family (`20M`, `100M` and `500M`) paired with the shared `364 MB` `AyVAE-2D` encoder and teacher
  decoder. Encodes RGB photos and transparent RGBA cut-outs once, doubles the latent grid in one
  step (`2×`) or chains two recursive passes (`4×`), and decodes color and straight opacity edges
  together on Apple Silicon (`8 GB+` for `20M`/`100M`, `16 GB+` for `500M`), NVIDIA CUDA and AMD
  ROCm (`4 GB+`; offloading when graphics memory is tight also needs `4 GB+` of free RAM).

### Fixed

- **Windows engine startup past 260-character paths (#315).** Added `longPathAware` application
  manifests to both `localsr-next.exe` and `localsr-worker.exe`, shortened the inner folder of
  Windows portable zips to `LocalSR` (unpack a new portable zip into its own folder before moving
  `LocalSR-Data` over), resolved deep Windows engine paths through short 8.3 names
  when needed, and filtered oversized `PATH` entries so `_psutil_windows.pyd` and GPU runtime DLLs
  load cleanly inside deep `Downloads` or `OneDrive` folders.
- **Windows installer custom folder validation and elevation (#303).** The NSIS directory page now
  checks folder write access before copying files, offers to restart with administrator rights when
  a `Just me` install targets `Program Files`, explains when an `Everyone on this computer` install
  needs an administrator-protected folder, and verifies `localsr-next.exe` immediately after
  extraction.
- **Windows 11 `Everyone on this computer` fresh install ACL check (#320).** Updated the NSIS
  directory security validator to ignore read-only conditional callback ACEs
  (`ACCESS_ALLOWED_CALLBACK_ACE_TYPE`) on Windows 11 `C:\Program Files`, set the elevated installer
  token owner to `BUILTIN\Administrators`, and trust `NT SERVICE\TrustedInstaller`, domain/enterprise
  administrators and built-in `Administrator` so fresh all-users installs into `C:\Program Files\LocalSR`
  succeed while still rejecting user-writable folders.
- **Video comparison playback after switching engines in-app (#322).** Reopened the video
  comparison session controller when clearing an engine-switch shutdown (`clear_switch_shutdown`
  and worker restart) while keeping it closed during application exit, fixing `invalid playback
  request` after installing or switching to the NVIDIA CUDA engine on Windows.
- **Windows 10 OpenVINO GPU plugin startup popup (#305).** Enabled `SEM_FAILCRITICALERRORS` and
  `SEM_NOOPENFILEERRORBOX` on both the Windows desktop host and frozen Python worker before loading
  optional execution-provider DLLs, preventing Windows 10 systems with older OpenCL 1.2/2.x drivers
  from showing a modal `clCreateBufferWithProperties` error box when probing
  `openvino_intel_gpu_plugin.dll`.
- **Generative `Expand` border transitions and two-pass blending (#300).** Aligned the enlarged
  diffusion canvas piecewise-exact to the original photo rectangle, matched tangential boundary
  continuity and subtle high-frequency luminance grain outside the untouched original pixels, and
  feathered two-pass `50%` expansions across an overlap band so neither the photo border nor the
  midpoint between passes shows a hard vertical line.
- **macOS `WKWebView` memory resets during fast `frame_by_frame` video jobs (#316).** Stripped raw
  `jpeg_base64` payloads from `video` and `source_video` `live_preview_frame` IPC messages once
  cached to `preview_url` and throttled live video preview frames to `400 ms`, keeping WebKit
  decoded-image memory stable on long Neural Engine runs.
- **Face restoration false positives on foliage and background clutter (#304).** Added upright
  crop-frame landmark topology, 5-point template similarity residual, detector-box agreement and
  two-pass refinement stability checks to `FaceLandmarker` so non-face background textures at
  `Same` size are left untouched while keeping real portrait recall intact.

## [0.8.1-beta] - 2026-12-27

### New

- **Japanese interface (`ja`).** Settings › General › Language adds a Japanese translation
  (`日本語（機械翻訳）`) covering all 4,374 interface, Model library, Benchmark and error strings,
  with native Japanese CJK font stacks on macOS, Windows and Linux, automatic system language
  detection on first launch, and full support in the offline translation editor
  (`translate/LocalSR-translate.html`).
- **`WinkyUpscaler V2 Fast` and `WinkyUpscaler V2 Detailed` ×4 photo models.** The Model library
  adds `WinkyUpscaler V2 Fast` (`1.62M` parameters) and `WinkyUpscaler V2 Detailed` (`10.21M`
  parameters), two `WinkyNet` ×4 photo upscalers by Luca Castelli (`getwinky.me`, Apache-2.0;
  trained on PD12M CC0 and public-domain photographs and SIL OFL 1.1 rendered lettering), across
  PyTorch and ONNX Runtime with side-by-side `Small` and `Large` preview examples.
- **Benchmark live tile progress, status-bar sharing and 10% CV leaderboard threshold (#285).**
  Benchmark reports live tile-level progress during slower CPU passes without rounding to `100%`
  before completion, adds **Share score…**, **View benchmark** and **Dismiss** controls in the
  bottom status bar when a run finishes, and accepts public leaderboard submissions up to `10%`
  robust CV while keeping the frozen Benchmark v4 spec and `5%` steady target unchanged.
- **Multiple user LoRAs and custom `MOSS-Image` support in Edit (#279).** The Edit panel adds a
  **LoRAs** row (**Add…**) that loads up to six local `.safetensors` adapters at once with
  per-adapter strength (`0.00` to `2.00`) and live unified-memory and VRAM budgeting across
  `FLUX.2 klein`, `Qwen Image Edit`, `MOSS-Image` and custom GGUF edit models. **Use your own edit
  model** adds the `moss-image` family (`Qwen3.5-9B` external `tokenizer.json`, vision projector,
  `--flow-shift 5` and optional edit adapter).
- **Subtitle preservation, `5.1`/`7.1` surround audio and 10-bit HEVC lossless audio passthrough.**
  Video exports remux text and bitmap subtitle streams across MP4, MOV, MKV and WebM (converting
  text subtitles to WebVTT for WebM, trimming subtitles on clip ranges, and noting when a target
  container omits bitmap subtitles). Multichannel `5.1` and `7.1` audio is preserved across macOS
  and Windows Media Foundation (`pcm_s16le` for `7.1` in MOV and bitrate negotiation for `5.1`
  AAC), and 10-bit HEVC `_MasterSoundtrack` exports copy untouched compressed AAC, FLAC, Opus and
  ALAC packets without re-encoding.
- **Batch caching for `Recover` and optional Intel NPU INT8 PULSE.** `Recover` (SeedVR2-3B) keeps
  its weights loaded across consecutive photos in a batch (saving about 26 s per photo after the
  first) and releases them before any other model stage loads. Added an opt-in INT8 OpenVINO path
  (`LOCALSR_NPU_INT8=1`) for `PULSE` upscalers on Intel Core Ultra NPUs.
- **`WinkyUpscaler V2` on the Intel NPU.** `WinkyUpscaler V2 Fast` and `Detailed` can use the
  existing OpenVINO NPU route in FP16, with the same first-tile check against the CPU as the
  other NPU models.

### Fixed and changed

- **Settings › Labs** now enables **Expand**, **Recover damaged photos**, **Fast generative
  upscaling (Flash)**, **Live ×2 for videos** and **Suggestions** by default on supporting engines
  (including once when upgrading from `0.8.0-beta` or earlier), while **Run Suggest automatically
  on open**, **Hardware video decoding** and **Hardware AV1 encoding** stay opt-in.
- Unified macOS obtainable-memory reading and a RAM-scaled swap ceiling (`3/8` of physical memory,
  clamped to `2–24 GiB`) across photo, video and edit admission.
- `NAFNet` and `SPAN` tiles that remain unstable after GPU context and orientation retries now fall
  back to CPU FP32 for that region (recovering automatically from GPU or FP16 kernel glitches) and
  name `NAFNet GoPro Deblur` when `NAFNet REDS Deblur` still refuses a sharp-edged image.
- Windows DirectML speed verdicts and crash reports record persistent adapter identity (`LUID` /
  PCI device IDs) so driver updates or multi-GPU reordering do not reuse stale verdicts.
- CLI `--halo` enforces each model's recommended minimum tile overlap instead of allowing zero-halo
  seams on large receptive-field models.
- `UiSettings` preserves unknown keys and future custom-theme fields on save so downgrading from a
  newer release does not erase newer settings.
- Windows CPU installs clear the `"download the CUDA edition"` notice once an in-app GPU engine is
  active (#282), and delta engine installs track actual chunk download bytes and report
  `"installing"` while unpacking and staging instead of stalling near `71%` (#283).
- Stopping a job on Windows removes `.localsr-job-*` scratch directories with POSIX delete
  semantics (`FileDispositionInfoEx`), read-only attribute clearing and bounded retry backoff so
  closing child handles do not fail cleanup with `Access denied (os error 5)` (#284).
- Release workflows publish GitHub artifact provenance attestations, pull requests run
  `dependency-review-action` (#280), and Windows 11 with NVIDIA GeForce RTX 5070 Ti (`sm_120`,
  CUDA 13.2) is recorded in the verified hardware matrix (#281).
- Archived internal design notes and scratch assets out of the public source tree, and updated
  Tauri (`2.13.1`), `rusqlite` (`0.43.0`), `jsonschema` (`0.65.0`), `tokio` (`1.54.2`), `vite`
  (`8.4.4`), `vitest` (`5.1.2`), `svelte-check` (`4.8.1`), `pyobjc-framework-coreml` (`13.0`) and
  `actions/setup-node` (`7.2.0`) with refreshed third-party crate notices.

## [0.8.0-beta] - 2026-12-26

### Highlights

- **Keep working while jobs run, with per-file settings and queue controls (#247).** The Enhance
  panel stays open during a run so you can adjust settings, paint marks, reorder waiting jobs, or
  queue more work, including several jobs or edits for the same file and chained upscales after
  an edit. Each file can keep its own settings and Save to destination (#247), and the queue ends
  with a summary of finished and skipped items.
- **Benchmark v4, frozen, with a live public leaderboard.** Benchmark v4 downloads no models: it
  times generated stand-ins with the exact layer shapes of LocalSR Quick x4 (PULSE 64x8) and
  RealPLKSR NomosWebPhoto x4, plus a frozen clean-up step, across CPU, GPU and Neural Engine. The
  score rules are fixed from this version on (`docs/benchmark.md`), every run then times each
  image model type on your computer without downloading it, and the new public leaderboard
  accepts v4 submissions that pass its consistency checks.
- **New Labs models for RAW noise, photo upscaling, video upscaling and prompt editing.** Adds
  TreeNet RAW denoise (RawForge, MIT; trained on RawNIND, CC BY-SA 4.0), VOSR 2.0, Kandinsky
  ImageSR 2.0 Flash and Recover for photos, Live ×2 (Neural Engine), Kandinsky VSR 2.0 and
  FlashVSR+ for video, and Expand and Kandinsky 5.0 I2I Lite (INT8) for prompt-based editing, all
  marked Labs.
- **Best preset, Stabilise, Text and Video leave Labs.** The Best upscaling model
  (`RealPLKSR NomosWebPhoto`), the Stabilise and Text fixes, and Video processing are now
  standard supported features instead of Labs.
- **Measured job time estimates across the app.** LocalSR records local stage timings, probes
  installed models while the queue is idle, and uses Benchmark v4 model-type timings to show
  per-model and whole-job time estimates, including for models you have not downloaded yet.
- **German and Simplified Chinese interface, and new accessibility options.** Settings adds a
  Language picker with a German translation (`de-DE`) and a Simplified Chinese translation
  (`zh-CN`), both machine translated and labelled that way in the picker, an Atkinson
  Hyperlegible font option, a Black theme, 150% interface text scaling, and keyboard navigation
  improvements (`F6` pane cycling, arrow-key lists, and a Skip to Start link).
- **A Speed setting, a faster first photo on a Mac, and Best on the Neural Engine.** Choose
  Faster, Balanced or Finest for each run. On a Mac, the first photo with a new model no longer
  waits for Core ML to be prepared, and the Best preset (RealPLKSR) now runs on the Neural Engine.
- **Faster startup, exports and hardware acceleration.** Startup skips loading heavy libraries
  until needed, image exports and video pipelines run faster across Apple Silicon, NVIDIA CUDA,
  AMD ROCm, Intel NPU and Linux CPUs, while new low-memory plans bring FlashVSR v1.1 and FLUX.2
  klein 4B Q4_0 to 8 GB Macs and let Kandinsky ImageSR Q8 and VOSR 2.0 run with less free memory
  on 16 GB+ Macs.

### New

- **Multi-job queue, mid-run controls and chained upscales (#247).** Queue additional upscale,
  restore, edit or video jobs while a run is active (including through the File menu's Add to
  Queue item), queue several different jobs or edit instructions for the same file, reorder
  waiting jobs, retry failed jobs, and chain **Upscale the result** from an edit. Settings,
  painting, reference images and Save to destinations (#247) can change while a queue runs
  without altering jobs already waiting, and duplicate-job refusals appear in the status bar.
- **Per-file Enhance settings and queue end summary.** The **Applies to** scope switch lets each
  photo or video keep its own Enhance settings, with scope-aware Undo and Redo. A file whose own
  settings cannot run holds back only itself, and finished runs show an end summary with skip
  reasons.
- **TreeNet RAW denoise (Labs).** Clean camera RAW mosaic data before development with TreeNet
  (RawForge, MIT; trained on RawNIND, CC BY-SA 4.0), LibRaw-matched development, and Core ML
  acceleration on macOS.
- **VOSR 2.0 photo upscaling (Labs).** Adds the VOSR 2.0 photo upscaling backend with automatic
  low-free-memory plans, a tiled VAE default, and support for 16 GB+ Apple Silicon Macs.
- **Kandinsky VSR 2.0 video upscaling (Labs).** Adds Kandinsky VSR 2.0 video upscaling with
  automatic low-memory plans, streamed execution, out-of-memory step-down, and a staged weight
  cache.
- **Live ×2 video upscaling on the Neural Engine (Labs, Apple silicon).** Turn on Live ×2 in
  Settings › Labs to list `localsr_live_x2_v1`, a 78,060-parameter PULSE model distilled from
  LocalSR Photo M, among the video models. It doubles videos up to 1280×720 in one streamed pass
  (decoding, the Neural Engine and the hardware encoder run side by side, with bounded queues,
  Stop and the source audio kept) at about 20 frames a second on an M1 Pro with HEVC or H.264
  hardware export. The weights are a checksum-pinned download from `HerRei/localsr-app-models`
  `v2` under the PolyForm Shield License 1.0.0; trained on frames from REDS (Nah et al., CC BY
  4.0) and public-domain NTIA and NASA video. Photo S's measured whole-frame Neural Engine rule is now a table of checkpoint and
  frame shape (`coreml_runtime.MEASURED_PULSE_WHOLE_FRAMES`).
- **Recover damaged photos (Labs).** Turn on Recover in Settings › Labs to list it among the
  photo models. It restores scratched, faded and blurred single photos in one step with
  SeedVR2-3B Q4 (Apache-2.0) and draws fine detail of its own, so faces and lettering can change.
  It needs a Mac with 16 GB of memory or a Windows or Linux graphics card with 6 GB. It is slow
  on a Mac: about 50 s per megapixel on a 16 GB M1 Pro (a 4 MP photo takes about 3 minutes), and a
  run stops itself once swap use passes about 6 GB.
- **Expand (Labs).** Turn on Expand in Settings › Labs to add **Expand** to the Edit task's Mode.
  It makes a photo larger and fills the new area with FLUX.2 klein 4B and an outpaint LoRA (76 MB
  download). The original pixels stay byte-exact; the new area is tone-matched and, when Photo S
  is installed, enlarged with it (otherwise it is bicubic and soft). Expand works on one photo at
  a time, up to half the photo per side, with no painted mask and no reference images, and the
  file is marked as an AI composite.
- **FlashVSR+ Turbo and Base (Labs).** Adds the FlashVSR+ video models (Apache-2.0, 7.0 GB) for
  NVIDIA CUDA and AMD ROCm graphics cards. They are not available on a Mac.
- **Kandinsky ImageSR 2.0 INT8 on AMD (Labs).** Adds an INT8 variant of Kandinsky ImageSR 2.0,
  offered on AMD graphics cards only. The packaged Linux ROCm AppImage omits Triton, so INT8 runs
  there through the dequantised fallback rather than LocalSR's INT8 Triton kernels: in an RX 9060
  XT local test the dequantised path was 2.5 to 4.4 % faster per tile than Q8 and kept 0.2 GiB
  less on the card. The dedicated INT8 kernels require a source installation with Triton (12.5 %
  faster than Q8 in that test, within 0.4 dB).
- **Kandinsky ImageSR 2.0 Flash and TAEF1 fast preview decoder (Labs).** Turn on **Fast generative
  upscaling (Flash)** in Settings › Labs to list Kandinsky ImageSR 2.0 Flash, a smaller 2B
  one-step whole-photo diffusion upscaler (MIT transformer, about 2.4 GB first download including
  the shared Apache-2.0 FLUX.1-schnell VAE). Unlike the tiled 4B model, Flash processes the whole
  photo in one step and needs an Apple silicon Mac with at least 24 GB of memory, 8 GB on NVIDIA
  CUDA or about 10 GB of free graphics memory on AMD ROCm, with larger results needing more free
  memory.
  Q8, BF16 and Flash offer madebyollin's TAEF1 (9.8 MB, MIT) as an optional fast preview decoder
  (preview patch only; full exports use the original FLUX.1-schnell VAE), and non-BF16 AMD cards
  (`gfx103x`, `gfx906`) now compute Kandinsky ImageSR 2.0 in FP16 with an FP32 encoder and FP16
  decoder (1.39–1.41× over FP32 at 60 dB+ PSNR).
- **Speed setting: Faster, Balanced or Finest.** Balanced is the default and behaves as before.
  Faster lets Automatic use FP16 for a few more models on Apple graphics, NVIDIA Turing cards
  (GTX 16, RTX 20, T4) and the AMD RX 9060 series and Radeon VII, and some pixels may change
  slightly. Finest keeps FP32 on every graphics card, skips the TensorRT pack for PULSE and, on a
  Mac, skips the Neural Engine, which computes in FP16. On devices where neither Faster nor Finest
  changes anything (CPU, DirectML, OpenVINO, NPU, Intel XPU, AMD cards without FP16 gate entries,
  and NVIDIA past Turing without the TensorRT pack), the row is fixed at Balanced and says so;
  where only one mode changes anything, the other is disabled.
- **Optional NVIDIA TensorRT pack.** Settings › Performance can install TensorRT FP16 acceleration
  for PULSE models on Windows and Linux PCs with an NVIDIA Turing or newer graphics card. LocalSR
  downloads it from NVIDIA only after you accept NVIDIA's licence agreements, and it works offline
  afterwards. Not yet measured on NVIDIA hardware.
- **Hardware video codecs.** Windows ships its own media helper (Media Foundation) for H.264, HEVC
  and AAC, so exports no longer need a separate FFmpeg. Two Labs switches in Settings › Labs add
  hardware AV1 encoding (Windows and Linux) and hardware video decoding, which probe the device
  first and fall back to the CPU codec. They take effect after a restart.
- **Kandinsky 5.0 I2I Lite INT8 prompt editing (Labs).** Adds Kandinsky 5.0 I2I Lite (INT8) for
  prompt-based photo editing, with live GPU memory planning and 32-row VAE decode bands.
- **Look control with Strict and More detail modes.** A **Look** switch on Photo Check
  suggestions in the Enhance panel chooses **Strict**, which adds no texture, or **Natural**. The
  **More detail** choice is built in, but its suggestions are not shown yet.
- **FITS image support and auto-stretch.** Open and save FITS astronomy images with automatic
  stretch, bit-depth probing, FITS/Astro panel controls, FITS metadata privacy filtering, and
  removal of stale WCS headers when resizing.
- **Photo bit depth control for PNG and TIFF.** Choose the output bit depth when exporting PNG
  and TIFF photos.
- **Image sequence playback and numbered-frames folder dialog.** Open numbered image sequences
  through a dedicated folder dialog and play sequences of two or more frames in the viewer using
  background playback copies with progress, Stop, and a frame `i of n` readout.
- **Remove objects Find popover and dust mark detection.** Detect corner date stamps and text
  from the Remove objects **Find** popover (built on PP-OCRv4 text detection with cancellation),
  alongside updated Dust & scratches mark finding and glass reflection signals.
- **Move to Trash for outputs.** Move a single result or all listed outputs to the system Trash
  from the Outputs list and finished status bar. On Windows, LocalSR asks before deleting a file
  that cannot be moved to the Recycle Bin.
- **Benchmark v4 and model-type speeds.** Benchmark v4 times deterministic generated
  stand-ins of LocalSR Quick x4 (PULSE 64x8), RealPLKSR NomosWebPhoto x4, and the clean-up step
  with fixed score rules (`docs/benchmark.md`). Every run then times each image model type that
  fits in memory so every catalogue model gets a local time estimate without downloading it.
- **Public Benchmark leaderboard and transparent sharing.** Choose to submit Benchmark v4 runs to
  the new public leaderboard server. The share dialog lists every field that will be sent, asks
  once per run, and the board ranks submitted results by server-recomputed scores with ties.
- **Coming soon stand-ins in the Model library.** Unreleased planned models appear under a
  **Coming soon** heading at the end of each group with a Soon pill, expected size and planned
  licence pill (PolyForm Shield 1.0.0 for LocalSR's own upcoming models), and cannot be
  downloaded or selected for jobs.
- **German and Simplified Chinese translations, Language setting and offline translation page.**
  Adds a Language setting with a German (`de-DE`, informal `du`) and a Simplified Chinese
  (`zh-CN`) translation. Both are machine translated and the picker shows them as
  "Deutsch (maschinell übersetzt)" and "简体中文（机器翻译）". A standalone offline translation
  page lets you submit translations.
- **Atkinson Hyperlegible font, Black theme and 150% text scale.** Settings adds an Atkinson
  Hyperlegible font choice, a Black theme, and a 150% interface text scale.
- **About dialog on Windows and Linux.** Adds an About dialog on Windows and Linux and unifies
  privacy copy across Setup and Settings.
- **Compare folds, focus-the-photo mode and Space preview toggle.** Fold or hide compare slots,
  use focus-the-photo mode in the viewer, and press `Space` to toggle the preview square between
  original and result (outside painting, text fields and menus).
- **Keyboard pane cycling and list navigation.** Press `F6` or `Shift+F6` to cycle workspace
  panes (Media, Viewer, Enhance, Actions), use the focus-visible **Skip to Start** link after the
  Media list, and navigate the Media queue, Outputs list and Model library with `ArrowUp`,
  `ArrowDown`, `Home` and `End`.

### Improved

- **Best preset, Stabilise, Text and Video graduate out of Labs.** `RealPLKSR NomosWebPhoto`
  (Best preset), Stabilise, Text and Video are now standard supported features.
- **Safer restoration defaults and fix order.** Best noise now defaults to SCUNet on every device
  (avoiding NAFNet SIDD failures outside smartphone noise), JPEG and Noise fixes now run before
  Blur so deblurring models receive denoised input, and the default Blur model switches from
  NAFNet REDS to NAFNet GoPro.
- **More accurate Photo Check and suggestions.** Suggestions explain their reasoning and offer a
  quicker plan when helpful; suggest Natural sharpen for soft blur and NAFNet GoPro for strong
  motion blur; limit Colour suggestions to neutral black-and-white photos rather than faded
  colour scans; inspect old monochrome portraits inside their scan borders so faces are found;
  cap automatic Noise and JPEG strength at 0.7 and Low light at 0.5; gate Text suggestions on
  upscaler detail at 0.5 strength; and avoid suggesting Film grain after denoising.
- **Faster startup and more responsive window.** The engine defers heavy library imports off
  startup, answers handshakes without loading PyTorch or image libraries, probes newly added
  photos while a job is running, and skips panel model preloads while another job is waiting.
  The window uses revisioned state deltas, lazy-loaded dialog chunks, faster job history queries,
  and a windowed queue list.
- **First photo with a new model on a Mac.** On Apple silicon, the first photo with a new model
  can run through PyTorch while a helper process prepares the Core ML program for later photos,
  instead of waiting for it.
- **Best runs on the Neural Engine.** On Apple silicon, RealPLKSR upscalers such as the Best
  preset use the Neural Engine through an exact rewrite of their 17×17 kernels instead of the GPU.
  The RealPLKSR denoiser stays on the GPU.
- **Faster image export and resizing.** Building 8-bit images from planes without a numpy
  transpose writes identical bytes while reducing save time (measured on M1 Pro: 192 MP JPEG
  save -35 %, 192 MP TIFF -16 %, PNG -8 %). PNG, TIFF, HEIC and WebP
  exports are further accelerated, and macOS uses Accelerate vImage for 8-bit photo and video
  Lanczos resizing.
- **Faster image export on Windows and Linux.** Large PNG files use zlib-ng compression (the
  `zlib-ng` package). TIFF exports can use libdeflate for strip compression. Decoded pixels are
  unchanged; macOS is unchanged. Set `LOCALSR_PNG_FAST=0` to restore the previous PNG compression
  level.
- **FP16 on NVIDIA Turing cards (GTX 16, RTX 20, T4).** Automatic precision now uses FP16 on
  Turing for Real-ESRGAN Compact and SPAN (up to 1.9× per tile on a T4), and for Real-ESRGAN
  models where the FP16 accuracy gate passed on that GPU family (T4: largest pixel difference 11,
  1.87× faster; other NVIDIA, AMD, Intel and DirectML GPUs keep FP32 for them as before). Other
  NVIDIA architectures stay on FP32.
- **Faster tiling, restoration kernels and GPU memory release.** Tiling keeps cropping and
  rounding on the GPU and clears memory only when needed instead of after every tile. CNN and
  transformer upscalers and restoration steps gain faster kernels (Metal kernels, FFT
  convolution, SDPA, baked DDColor spectral norms), and releasing a model frees its GPU adapter
  copy and reads DDColor and BiRefNet checkpoints once instead of twice.
- **Faster, lower-memory video processing.** 4K video jobs use less host RAM across decode,
  SDR-to-HDR, denoise and RIFE; frame resizing overlaps with upscaling the next frame; video
  streams reuse one swscale context per stream; temporal denoising and unchanged video tiles run
  faster; 4K SDR-to-HDR runs with in-place math; and RIFE 4.26 uses vectorized IFNet and Apple
  Silicon Metal kernels.
- **Apple Silicon MLX and Core ML speedups.** Kandinsky ImageSR Q8 and SeedVR2's VAE run on MLX
  by default on Apple Silicon, alongside speedups for FlashVSR, SeedVR2, Kandinsky ImageSR,
  Kandinsky I2I, Kandinsky VSR 2.0, VOSR 2.0 and native `sd-cli` edits. Core ML traces
  Real-ESRGAN at a small side before converting, which makes preparing it faster and lighter,
  and supports running the faces checkpoint on the Neural Engine.
- **8 GB Mac tiers, low-free-memory Mac plans, FLUX.2 klein 4B on the CPU and larger compact
  FlashVSR outputs.** Adds an 8 GB Mac tier for FLUX.2 klein 4B Q4_0, 8 GB Mac catalogue support
  for FlashVSR v1.1, and low-free-memory plans for Kandinsky ImageSR Q8 and VOSR 2.0 on 16 GB+
  Macs, while compact FlashVSR supports verified outputs up to 2160p from 720p. Windows and Linux x86-64 PCs without an editing GPU now offer
  FLUX.2 klein 4B at 512 px on the CPU once enough system RAM is free (about 16 GB+ PCs for Q4_0
  and 32 GB+ for Q8_0), while Mage-Flow-Edit-Turbo moves to Labs with Microsoft's research-only
  disclosure and MIT attribution and is never chosen automatically.
- **NVIDIA CUDA, AMD ROCm, Intel NPU and Linux CPU acceleration.** Automatic FP16 decisions are
  now per GPU backend (`mps-apple`, `rocm-gfxNNNN`, `cuda-smNN`). NVIDIA GPUs gain per-model CUDA
  tuning, FlashVSR flex attention, Kandinsky ImageSR regional compile, guarded SeedVR2 speedups,
  and OOM step-down on GPUs without native BF16. AMD ROCm gains AOTriton flash attention for
  Kandinsky ImageSR and I2I plus tuned `gfx906` decode plans. Intel AI Boost NPU now also runs
  LocalSR Photo S and Photo M (PULSE-64x8 and PULSE-96x12, alongside SPAN, ESRGAN, FBCNN and
  NAFNet) and compiles each model shape once. Linux keeps engine memory allocated between tensors
  and loads PyTorch faster at worker startup. On Windows, macOS and Linux the engine runs one CPU
  thread fewer for each core that other work takes from it, and on a Mac in low priority one
  thread per efficiency core.
- **Automatic hardware selection.** Hardware now defaults to **Automatic** on supported systems,
  including upgrades whose saved choice matches the engine's default. Windows DirectML and other
  supported ONNX routes use the CPU if the accelerator is measured slower than the CPU, fails
  the initial accuracy check, or crashed or stopped responding in an earlier test run, and show
  the device actually used. The Linux Intel XPU edition (Labs) times an integrated Intel GPU
  against the CPU on a test tile the first time it runs a model, and uses the CPU for that model
  when the GPU is slower. On Windows, Intel integrated graphics with less than 2 GiB of dedicated
  memory no longer trigger a DirectML download banner, and Reflections is offered only when an
  Apple GPU or discrete CUDA or ROCm GPU is present.
- **Faster FlashVSR on NVIDIA without Triton.** Packaged NVIDIA engines use a faster
  compilation-free FlashVSR attention path and skip model compilation when Triton is unavailable.
- **Video export through your own FFmpeg, MOV/ProRes and Windows soundtrack muxing.** Whole SDR
  clips, and now 10-bit, HDR (PQ and HLG with metadata, including late PQ content-light metadata),
  trimmed and retimed videos, are streamed straight to the encoder instead of through a lossless
  master file, and LocalSR prefers working NVENC, QSV, AMF, Media Foundation and VideoToolbox
  encoders (#267). Builds without the NUT muxer keep the master file. Windows and Linux now offer
  MOV and Apple ProRes 422 HQ once a user FFmpeg is selected in Settings › Storage, and Windows
  Media Foundation MP4 exports stream the picture and mux the AAC soundtrack afterwards on trimmed
  and HDR jobs.
- **Lossless embedded-audio passthrough.** When exporting video through an external FFmpeg or
  8-bit system codecs with audio clean-up off, embedded audio tracks supported by native players
  in the target container (such as AAC, MP3, ALAC, AC-3 and E-AC-3 in MP4 or MOV, PCM in MOV, or
  supported tracks in MKV, including trimmed clips) are stream-copied unchanged (`-c:a copy` /
  per-track packet copy) instead of re-encoded. On multi-track sources with mixed formats,
  compatible tracks stay copied in their original order while tracks incompatible with MP4 native
  playback, such as FLAC or Opus, are transcoded.
- **Video previews play from a 10 s window.** Finished-video and source previews that the viewer
  cannot open directly now convert a 10-second window instead of copying the whole clip (#269).
- **Repeat edits are faster.** Editing the same photo again with the same prompt skips the text
  conditioning step on Apple silicon and Linux, so only the first run pays for it. The Windows
  editions run upstream's editing runtime, which cannot reuse it yet.
- **Less free disk space needed on Windows and secondary drives.** Small photo jobs can run with
  less free system disk space because LocalSR now reserves 3 GB plus the estimated job size, down
  from an 8 GB reserve, and non-system drives scale their reserve between 16 MB and 1 GB.
- **Shared model files downloaded once.** When two model families share a file (such as the
  Qwen-Image VAE, FLUX.2 VAE, Qwen3-VL 4B encoder, or SeedVR2 VAE), LocalSR hard-links the
  existing copy instead of downloading it a second time.
- **Live memory checks and model requirements in the Library.** The Model library shows
  catalog-derived graphics card and Mac memory requirements, keeps models needed by running or
  waiting jobs with an explanation, disables blocked edit downloads, and picks queued photo tile
  sizes from live free memory when each job starts.
- **Simpler Model library and Edit model picker.** Each model family takes one row in the Model
  library (with a sizes tag and all sizes in the details panel), Edit models appear once per
  family with a separate Size row, Content opens as the app's own popover menu, and the video
  method previously called Video AI is now named **Redraw** with only upscalers in its model
  menu.
- **Clearer Benchmark and time estimate displays.** The Benchmark window names every Windows and
  Linux CPU by its brand, separates CPU and GPU rows with a backend suffix, judges stability by
  robust CV (`0.7413 x IQR / median`) so isolated stalls do not spoil a run, keeps the score if
  the model sweep is cancelled or fails, and isolates single-device errors to that row. Job
  estimates sit in their own steady **Time** row and the speeds table labels its last column
  **Source**.
- **Plain-sentence errors and Details dialog.** File, settings, model, job, download, benchmark
  and opener failures appear as plain sentences in inline alerts with a structured Details dialog
  and **Copy details** or **Copy path/link**, replacing raw error modals. Engine and update
  network failures name unreachable hosts and offer a portable download option.
- **Unified viewer, progress line, queue rows and panel layout.** Replaces mixed progress bars
  with one 2 px progress line across the app, adds 96 px media list thumbnails, unifies viewer
  controls, HUD, split handle and corner labels, displays waiting order and up to four job lines
  per file in the queue, scrolls opened Finish trays clear of the panel foot, moves suggestion
  **Dismiss** into the button row, and wraps all six Examples tabs.
- **Clearer labels, tooltips and Known limitations.** Video views say "Try others on this frame"
  and name videos accurately in the library's pin button and time card; disabled Edit explains
  "Edit is for photos."; unpainted Dust & scratches reads `Paint…`; Clear uses singular wording
  for a single item; disabled buttons on the engine card, zoom bar and report dialog explain why
  they are off; and `KNOWN_LIMITATIONS.md` is shortened to a single user-facing page.
- **De-flicker steadies pans and camera shake (Labs).** The shimmer blend now follows the original's
  optical flow, so a slow pan or a shaky shot is blended with the previous frame where the picture
  is now, not where it was (which softened pans). With LocalSR Quick on test clips: 36 % less
  shimmer on a slow pan (was 20 %), 31 % under camera shake with grain (was 13 %), still shots
  unchanged, no ghosting on moving objects. It costs about 15 ms more per frame.
- **Product wording.** Photo S reads "Everyday photos, also without a GPU"; Recover, KVSR and VOSR
  descriptions are clearer; a failed job's notification follows "notify on finish"; Simplified
  Chinese is listed as a shipped language.
- **GUI fixes.** The zoom HUD tip is relative to Fit, a model not yet downloaded offers
  "Download ..., then upscale this one", Cancel all, localised time units, Best is remembered in
  Redraw, video section flag in History.

### Fixed

- **Linux: system FFmpeg starts on newer distributions (#264).** LocalSR previously passed its
  own or the AppImage's library folders on `LD_LIBRARY_PATH` to a user-selected FFmpeg, causing
  FFmpeg on newer systems such as Fedora 45 (FFmpeg 9.0.2) to fail with "does not identify as
  FFmpeg". System FFmpeg now starts with the system's libraries in every Linux package.
- **Saving next to originals on FAT32 and exFAT cards.** On macOS, empty staged files on FAT32
  and exFAT volumes change file number once data is written, which caused verified saves next to
  originals to fail.
- **Save As, shared model links and quit/cancel safety.** Uses atomic no-replace renames in Save
  As when an extension is appended, refuses to copy over a leftover hard link that could truncate
  another model family's shared file, protects in-progress photo saves across quit and
  cancellation, keeps finished edits on a late Cancel, stops edit placement notes from showing as
  skipped fixes, and matches saved result previews by job id rather than file path.
- **Native file and folder drag-and-drop.** Restored native file and folder drops into the app.
- **Queued file integrity, paint persistence and sequence proxies.** Fails a queued job cleanly if
  its source photo was replaced or removed before its turn, requires paint edits to persist
  before starting jobs or edits, keeps private per-start reference copy folders with strict path
  checks, and fixes Windows sequence proxy playback URLs and PyAV sequence fallback.
- **Video job recovery after system sleep.** Recovers video jobs once after system sleep and
  notes lid sleep in Settings.
- **System-codec video exports keep subtitles and surround sound.** Trimmed, 10-bit, HDR,
  H.264/HEVC and ProRes exports through the Mac's or Windows' own codecs used to leave subtitles
  out and mix 5.1/7.1 down to stereo. Text subtitles now become MP4 timed text in MP4 and MOV
  (MKV keeps every subtitle, bitmap ones included) with their language and title; only bitmap
  subtitles in MP4/MOV are still left out, with a note. AAC and AC-3 surround is copied, other
  surround is written as 5.1 AAC (7.1 becomes 5.1, with a note), mono no longer fails where the
  encoder only takes stereo, and AAC tracks the helpers write keep their language.
- **Video audio cleanup, subtitles and Opus surround layouts.** Fixed cleaned-audio and subtitle
  remuxing across external and system-stream routes, preserved audio timestamps across gaps and
  overlaps during cleanup, normalized surround layouts and downmixed unsupported ones for Opus,
  and fixed DPDFNet onset warming and video scan detection.
- **Surround channel order and audio cleanup.** 5.0 and 6.1 surround audio keeps its correct
  channel order when exported as Opus. Audio cleanup handles changes of sample rate, format or
  channel layout during decoding.
- **Image sequence playback copies.** Playback copies can use the bundled VP9 encoder, including
  sequences with variable frame timing. Changing the frame rate rebuilds the playback copy, and
  later frames with different orientation metadata are displayed correctly.
- **Paint saves and Start refusals.** Overlapping paint saves keep the latest strokes. Start no
  longer refuses a job when its settings are returned in a different but equivalent form.
- **Video deflicker, HEVC, Faces and temporal window tails.** Fixed deflicker window, flash and
  gain clamping, tiny and 10-bit HEVC fallbacks, independent Faces model loading in the video
  pipeline, clip-wide NAFNet fallback instead of per-frame skipping, backfilling short final
  temporal windows with full overlap tails, and blocking Download, then start when a video format
  is not allowed (such as 16-bit PNG sequences with frame interpolation).
- **TIFF, BigTIFF, HEIC and JPEG XL handling.** Fixed TIFF planar layout, uint32 scaling, float
  `MINISWHITE` and signed sample rejection; stopped double-orienting TIFFs in sequences, proxies
  and diagnosis; selected BigTIFF when compressed TIFF exports approach the classic offset limit;
  and preserved automatic HEIC and JPEG XL bit depth on macOS system TIFF decodes.
- **FITS metadata privacy and coordinates.** FITS exports remove free-text comments from retained
  header cards while preserving their values. WCS coordinates that depend on distortion lookup
  tables are omitted with an explanation.
- **Model seams, tiling, Core ML and GPU safety.** Aligned edge tiles across image backends;
  fixed SeedVR2 VAE tiling seams and MLX/precision edge cases; fixed Core ML RealESRGAN x2
  fallback under NumPy 2.4 and whole-frame memory recovery; fixed the RealPLKSR x86 oneDNN guard,
  masked edit alpha, `face_restore` stage export and RAW Linear stand-in; fixed NAFNet
  chroma-guard false positives; avoided emulated CUDA/ROCm BF16 and guarded non-finite or
  constant outputs; and guarded MPS memory queries and cache clears on Macs without a usable
  Metal device.
- **AMD ROCm, OpenVINO iGPU and Intel NPU fixes.** Hardened OpenVINO iGPU, Intel NPU compiler
  error handling, and ROCm naming and fallbacks; fixed `gfx906` MIOpen issues in Kandinsky VSR
  VAE decode and isolated `gfx906` worker completion and cleanup; and kept SeedVR2 on BF16 across
  ROCm including `gfx906`.
- **Benchmark v4 scoring and integrity fixes.** Kept the Linux CPU thread governor out of the
  scored run, pinned OpenCV's thread count for the clean-up step, failed a row if out-of-memory
  forced a smaller tile, aligned part-score rounding across app, engine and server, replaced
  non-JSON `Infinity` deltas, reported PSNR on every accelerator row, and counted only eligible
  Neural Engine routes.
- **Benchmark v4 output size validation.** Results with incorrectly sized reference or clean-up
  images now fail the accuracy check.
- **Portable copy caches and Windows temp cleanup.** Kept media probe and Benchmark v4 caches
  inside the portable data folder rather than the account's cache folder, and deleted leftover
  temporary cache files on Windows when a concurrent replace is refused.
- **UI focus, scaling, Undo/Redo and WebKit fixes.** Fixed text and icon size tokens so interface
  scaling (such as 125%) applies cleanly, restored Tab navigation through dialog disclosures,
  kept Tab-focused controls clear of panel fades, kept the focused media row drawn while focus
  moves, restored focus to Start after a failed run, restored task and video task identity with
  Undo and Redo, kept the smaller size when browsing Edit families, prevented MLX component
  installation from stopping an active worker, and fixed WebKit video compare sync.
- **Time estimate edge cases.** Kept recording model speeds after a clock rollback, kept
  Kandinsky timings specific to their scale, rejected invalid rates in whole-job estimates,
  subtracted shared stages on cancel, used observed precision for automatic estimates, and fixed
  edit estimate clearing order.
- **Time estimate wording and Benchmark table.** Rough ranges beginning below one second now
  read, for example, "up to 3 s". The Benchmark speeds table keeps time ranges on one line and
  gives the graph labels more room.
- **Memory caps, queue rows, skipped files, 10-bit AVIF and video handling.** Refuse oversized
  saves under a container memory cap, "Out of memory" badge on queue rows, Details for skipped
  files, frames-done note, 10-bit AVIF read as 10-bit, damaged-video detection, clearer
  stop-dialog wording.
- **German status, progress and error messages.** Hardware hints, Benchmark phases and results,
  job and download progress, common errors, update notices, tray labels and notifications now
  use the German translation, including localized numbers where applicable.
- **Linux Window menu.** Minimize, Maximize and Close Window now work from the Window menu.
- **Offline model downloads.** "Waiting for the connection…" stays visible between connection
  retries until data starts arriving or the retry ends.
- **Edit when no model fits.** Edit stops repeating the memory check and offers Fix when no
  model size fits the available hardware or memory. The model count matches the
  number of families in the Model library.
- **Stop dialog when a job ends.** The stop question closes with a status message if its job
  ends while the dialog is open, preventing an answer from stopping the next job.
- **Stable Enhance panel and disclosure icons.** The panel foot keeps its height when
  **Improve estimate** appears or disappears. Disclosure arrows in **Why this plan** and the
  Benchmark share dialog now display correctly with the bundled fonts.
- **Trash scope, settings durability and crash report scope.** Limited **Move all results to
  Trash** to the counted outputs shown in the confirmation prompt, fsynced settings saves, bound
  crash diagnostics to the reviewed crash, and excluded external opener errors from stored crash
  reports.
- **Automatic hardware and early Start.** Automatic follows engine switches, adapter changes
  and later hardware detection. Start waits for detected hardware before submitting a job.
- **Downgrading with Automatic Edit size.** Saving Automatic preserves settings compatibility
  with 0.7.4 and 0.6.x, so settings can still be changed after a downgrade.
- **16-bit TIFF extra samples.** Unspecified extra channels no longer become false transparency.
- **macOS system video exports.** Preserved SD colour tags, resampled high-rate audio to 48 kHz
  for AAC, and checked AAC settings before processing video frames.
- **TIFF LZW decoding and grayscale orientation.** Opened 16-bit LZW TIFFs at full precision
  (including planar and tiled files), reported any required reduced-precision fallback, and
  fixed rotated and mirrored uncompressed grayscale TIFFs.
- **Per-file Enhance settings.** Switching from a video to a photo keeps its own Enhance
  plan separate from shared settings and preserves both when starting a batch.
- **Benchmark sharing and Performance.** Avoided the share prompt in builds without a board,
  cleared the previous run's share status and rank when a new run completes, and corrected
  Benchmark v4 scores, workload groups and copy in View > Performance.
- **Localized errors and macOS editing shortcuts.** Translated Automatic CPU-fallback reasons
  and recognized them in Performance, formatted preview and comparison errors, localized the
  running-job removal refusal, and restored the native Edit menu and standard text shortcuts.
- **Job retries and chained upscales.** Retrying a failed edit restores its failed chained
  upscale, reduced-scale retries get matching output filenames, and chained job disk estimates
  use the edit output dimensions.
- **Interrupted downloads and model preparation.** Connection failures show interrupted-download
  details, remaining bundle sizes account for completed and partial files correctly, and
  background model preparation shows its own progress without blocking unrelated jobs or offering
  an inapplicable Cancel download action.
- **Integer FITS output.** Exporting integer FITS sources restores the original physical value
  range, including BZERO and BSCALE, in the float FITS result.
- **Kandinsky VSR 2.0 memory plans on Mac.** Step down to a smaller fitting plan and report
  the fixed Apple GPU memory budget when even the smallest plan will not fit.
- **Automatic ONNX preparation fallback.** Busy or timed-out DirectML, OpenVINO and NPU model
  preparation falls back to CPU in Automatic. Later jobs can retry once a busy slot clears.
- **Scan check crash on Windows.** The interlace check before a video job no longer ends the
  engine with an access violation on Windows, and gives the same verdict every time it checks
  the same video. FFmpeg 8.1's interlace detector read neighbouring frames with the wrong row
  stride; LocalSR now hands it frames of one stride.
- **Automatic video format on Windows.** Automatic writes HEVC only when Windows can also decode
  HEVC (the HEVC Video Extensions), and otherwise H.264, so LocalSR can preview, compare and
  reopen its own export. Crash reports name the Windows version, and each video job logs which
  decoder and encoder it used.
- **Video memory errors and readings.** Out-of-memory messages name the video model that ran,
  and SeedVR2 on CUDA and ROCm reports its actual tile size, clip length and offload state
  with applicable recovery advice.
- **Safer CUDA installation, cache cleanup and startup.** Manual CUDA installs keep unrecognised
  engine folders, cache cleanup protects configured output and model folders and unrelated entries,
  and LocalSR starts even when the optional sequence proxy cache is unavailable.
- **Web-view and GPU crash recovery, AppImage tool environment and brush shortcuts.** Reloads a
  crashed web view automatically on Linux, macOS and Windows WebView2 with a 60-second loop guard
  and a Reload button after a second crash; classifies CUDA, DirectML, XPU and rocBLAS worker
  crashes cleanly; stamps the build edition and real macOS product version into crash reports;
  clears AppImage library variables before opening folders or system tools; and fixes `[` / `]`
  brush size shortcuts on keyboard layouts that use Option or AltGr.
- **Matroska AAC remuxing, stream language tags, full-disk fallback and Linux sequence previews.**
  Matroska exports keep copied AAC soundtracks instead of dropping them, video remuxing preserves
  audio and subtitle language and title tags, an out-of-disk failure during final audio/subtitle
  remuxing saves the finished video with a note instead of losing the encode, single MP4 and MOV
  sources probe playability with a zero-picture fallback, and Linux image-sequence playback copies
  always use VP9 WebM so AppImages without H.264 plugins can play them.
- **Batch photo estimates, output pixel cap, whole-photo Remove objects guard and small windows.**
  Queue time estimates scale across photo batches, single photo exports enforce a 1-gigapixel cap
  before allocation, Remove objects refuses a mask painted across virtually the whole photo with
  guidance, single-job failures name the failed file under the summary, the status bar fits at
  150% text scale in an `880×640` window, and the Intel Mac edition keeps its CPU engine feed and
  offline import checks restricted to Intel Mac CPU engines.

### Platforms and packaging

- **PyTorch 2.15 desktop engines.** Desktop engines move to PyTorch 2.15, using CUDA 13.2 for the
  NVIDIA edition. Linux ROCm uses PyTorch 2.13 with ROCm 7.2. Windows ROCm Labs uses PyTorch 2.15
  with ROCm 10.2.0.
- **Intel Mac and Linux Intel XPU Labs editions.** Two Tier B (Labs) packages join the release and
  never block it: an Intel Mac DMG (`macOS-x86_64-Labs.dmg`, macOS 14 or later) that runs on the
  processor with PyTorch 2.2.2, without the Neural Engine, the Apple GPU, MLX or the editing
  runtime, refuses unverified `.pth`, `.pt` and `.ckpt` checkpoints and updates itself; and the
  Linux Intel XPU AppImage for Intel Arc and Core Ultra GPUs, withheld in 0.7.x.
- **Windows AMD ROCm Labs edition.** A Tier B (Labs) Windows 11 package
  (`Windows-ROCm-x86_64.exe` with its engine parts, and a portable zip) runs PyTorch 2.15 on
  AMD's ROCm 10.2.0 for the Radeon RX 9000 (`gfx1200`, `gfx1201`), RX 7000 (`gfx1100`-`gfx1102`)
  and RX 6800 / 6900 (`gfx1030`) cards and their Radeon PRO counterparts. Other AMD GPUs, a ROCm
  runtime that does not start and a GPU that crashed under ROCm use DirectML on the same GPU,
  which Settings > Performance says. Image editing uses stable-diffusion.cpp's Vulkan build.
- **Windows Intel XPU Labs edition.** A Tier B (Labs) Windows 11 package
  (`Windows-XPU-x86_64.exe` with its engine parts, and a portable zip) runs PyTorch 2.15 on
  Intel XPU for Intel Arc and Core Ultra GPUs. It shares the ROCm edition's DirectML fallback:
  if XPU does not support the GPU or Level Zero fails to start, Automatic can use DirectML on the
  same GPU or fall back to the CPU. After an XPU crash, Automatic skips that route on subsequent
  runs. Image editing runs on the CPU, and OpenVINO is not included.
- **Linux CUDA 12 (Legacy) Labs edition for Pascal and Volta.** The CUDA 12 (Legacy) AppImage
  (`Linux-CUDA12-Legacy-x86_64.AppImage`) runs on NVIDIA GTX 10 series, Tesla P100, V100 and
  Titan V cards (`sm_60`–`sm_70`), which CUDA 13.2 no longer covers, with PyTorch 2.14.1 and
  TorchVision 0.29.1 for CUDA 12.6 and NVIDIA driver 525 or newer. The main CUDA and CPU AppImages
  now name it when they find such a card, and the Legacy edition points Turing and newer cards
  to the main CUDA engine. GTX 10 cards other than the P100 run FP16 at 1/64 of their FP32 rate,
  so LocalSR computes in FP32 on them; no Pascal or Volta card has BF16. Its NVSHMEM host library
  is built from the same Apache-2.0 source with CUDA 12.6.
- **Groundwork for a separate macOS MLX runtime.** The macOS app still bundles MLX. The build can
  also package MLX as a separate signed component, and the app and engine can install and load it
  and fall back to MPS without it; releases do not use this yet.
- **Linux AppImage metadata and zsync delta updates (#223).** Adds AppImage desktop metadata,
  enables CPU-only `gh-releases-zsync` delta updates (#223), fixes AppImage squashfs offset
  detection for release verification, and hardens `.deb` packaging.
- **Linux dynamic ggml CPU variants and pre-AVX2 guard.** Enables dynamic ggml CPU variants on
  Linux and guards edit packaging on pre-AVX2 CPUs.
- **Windows NSIS installer and engine upgrades.** Hardens the Windows NSIS installer, reduces
  CUDA upgrade disk usage, and restores Windows engine history for 0.7.2 to 0.7.4.
- **Windows uninstall after upgrading.** Uninstalling after an upgrade now removes the obsolete
  engine-chunks executable left by 0.7.x.
- **Kandinsky VSR 2.0 on Windows and Linux.** The Windows CUDA and Linux CUDA and ROCm engines
  now include the Diffusers version required to run Kandinsky VSR 2.0.
- **Radeon VII on the Linux ROCm engine.** PyTorch's ROCm 7.2 build has no rocBLAS GEMM kernels
  for `gfx906` (Radeon VII, Instinct MI50/MI60), so the first transformer or attention layer
  ended the engine there. The engine now ships rocBLAS's `gfx906` library from Fedora 44 (rocBLAS
  7.1.1, MIT) and uses it when every visible GPU is a `gfx906`. Beside another AMD card the
  Radeon VII is left out of the GPU list; pin LocalSR to it with `ROCR_VISIBLE_DEVICES`.
- **SDR to HDR (HLG) and Remove background on the Radeon VII.** Fixed two Radeon VII crashes.
  HLG export now calculates luminance as a weighted sum instead of a matrix-vector product that
  rocBLAS cannot run on `gfx906`. Remove background (BiRefNet) disables MIOpen GEMM convolutions
  on this GPU.
- **AMD cards ROCm cannot run on Linux.** The ROCm engine leaves out cards its PyTorch has no code
  for, or whose rocBLAS has no GEMM library (RDNA 1 RX 5000, Polaris RX 400/500, Vega 10,
  `gfx1031`/`1032` without `HSA_OVERRIDE_GFX_VERSION`, the Radeon 780M), and runs on the CPU with a
  line that names the chip. LocalSR no longer recommends the ROCm engine or download for them.
- **Tile queue on more AMD cards.** The tiled GPU queue, which overlaps the next tile's upload
  with the current tile's work and gives the same pixels, now also runs on RDNA 3, RDNA 3.5 and
  the RX 9070 (`gfx1201`), not only the RX 9060 XT and Radeon VII.
- **Signed macOS update verification and bundle safety.** Verifies signed macOS app update
  identity, preflight checks and DMG architecture; binds deferred updates to the requested Update
  Now attempt; requires complete engine delta stores in strict release verification; and verifies
  model bundles before install and background preparation.
- **Security and dependency updates.** Updates PyAV (`av`) to 18.1.1 (replacing yanked 18.1.0,
  which had an audio decoding double free) and updates `filelock` to 4.6.1 across all backend
  locks (fixing 30 Dependabot advisories addressed in 4.3.0).
- **Third-party licences and redistributable notices.** Adds the Microsoft Visual C++ runtime
  libraries (`vcruntime140`, `msvcp140`, `vcomp140`, `concrt140`) to `LICENSE-EXCEPTIONS` section
  7 and `LICENSE-WINDOWS.txt`, builds NVSHMEM 3.7.2 from NVIDIA's Apache-2.0 source on both Linux
  CUDA editions instead of shipping the wheel's EULA binary, ships LLVM's Apache-2.0 OpenMP
  23.1.7 runtime in the Windows ROCm engine in place of Visual Studio's non-redistributable
  `libomp140.x86_64.dll`, matches LibRaw and wheel image-codec versions per platform, bundles
  FFmpeg dependency notices, pins Qwen Image Edit 2511 Small to a revision containing LICENSE and
  NOTICE, documents the FlashVSR Triton kernel licence, clarifies NCCL and CLIP notices, and
  blocks NVIDIA compiler executables and the Triton NVIDIA backend from redistributables. The
  Windows image-editing runtime carries the notices of the code upstream's prebuilt archives link
  in (BoringSSL and cpp-httplib in `sd-cli.exe`, NVIDIA CUTLASS in the CUDA
  `stable-diffusion.dll`), and the build stops if a future archive's licence files change. Intel
  Mac builds now run a packaged-DMG smoke check in CI and carry a `"not yet run on an Intel Mac"`
  download note until run on physical Intel Mac hardware.

### Known limits

- **Labs features remain experimental.** TreeNet RAW denoise, VOSR 2.0, Kandinsky ImageSR 2.0
  (including Flash and INT8), Kandinsky VSR 2.0, Kandinsky 5.0 I2I Lite (INT8), Mage-Flow-Edit-Turbo,
  Recover, Expand, Live ×2, FlashVSR+, de-flicker, hardware AV1 encoding and hardware video
  decoding, the anime upscaler `RealPLKSR HFA2k` (known softening and colour shifts, #97, #122),
  and the five Tier B Labs editions (Intel Mac, Windows AMD ROCm, Windows Intel XPU, Linux Intel
  XPU and Linux CUDA 12 Legacy) stay marked Labs.
- **Recover and Expand are limited.** Recover is slow on a Mac and may refuse or stop on low
  memory. Expand handles one photo at a time and is capped at half the photo per side; peak memory
  on a 16 GB Mac has not been measured.
- **Coming-soon models and Astro mode are stand-ins.** Catalogue entries marked Coming soon and the
  Astro content option are placeholders and cannot be downloaded or run yet.
- **Hardware and size gates on generative models.** SeedVR2 is gated by device, memory minimums
  and Apple GPU FP8 support, and Generative fill enforces a size limit.
- **16-bit PNG sequences cannot use frame interpolation.** Frame interpolation remains blocked for
  16-bit PNG image sequences.
- **Video estimates with unmeasured audio cleanup.** Whole-video time estimates are withheld when
  audio cleanup has no timing data.
- **Leaderboard verification scope.** Public leaderboard submissions are checked for consistency,
  not proven; made-up entries that pass consistency checks are handled by hiding or deletion.

## [0.7.4-beta] - 2026-12-11

- **Free disk space on macOS matches Finder (#235).** LocalSR counted only the space that is
  free right now and left out what macOS frees on demand, such as local Time Machine snapshots
  and caches. Finder counts both, so LocalSR could refuse a job while Finder showed enough
  room. Jobs, model and engine downloads and updates now use the same figure as Finder.
- **Videos ask for the space they really need (#235).** For H.264 and HEVC, LocalSR reserved
  room for a full-size lossless copy of the video. When the Mac's hardware encoder takes the
  video directly (a whole SDR clip at 8 bits), that copy is never written, so it is no longer
  counted. A 3½-minute 1080p clip upscaled 4× needed about 216 GB before and about 22 GB now.

## [0.7.3-beta] - 2026-12-11

- **Zoomed previews stay sharp more often (#230).** LocalSR shows a sharp crop of the photo when
  you zoom in. Several ways for that crop to go missing are fixed: the engine stopped
  drawing crops after one could not be sent, a crop file Windows still held marked the engine
  unavailable, a crop of the original was dropped when the result had just changed, and a crop
  that did not load stayed soft. A crop that does not load is now asked for once more.
- **Problem reports say what happened to zoomed previews (#230).** **Help → Report a problem…**
  now includes how many crops were asked for, shown or dropped, the last unusual events and the
  engine's last error lines. Nothing leaves your computer unless you send the report, and paths
  are removed as before.
- **Paused video comparison on Linux.** After moving to another frame, the comparison could keep
  showing the frame from before; it now draws the new frame.

## [0.7.2-beta] - 2026-12-10

- **Edit with a mask and reference images (#227).** The Edit prompt sits in one box with its
  tools. **Paint mask…** limits an edit to a painted area: LocalSR edits a window around the mask
  at the edit size and blends the result into the full-size photo through the soft mask, so
  everything outside the mask stays as it was, pixel for pixel. **+ Reference**, or dropping
  images on the box, adds reference images numbered from 2 after the photo, which the prompt can
  name as "image 2", "image 3": up to two with Qwen Image Edit 2511 and up to three with
  FLUX.2 klein 4B. A mask much larger than the edit size gets a note that the edited part will
  come out softer than the rest.
- **Name results by a pattern (#227).** The Output sheet and Edit's **Advanced** section take a
  name pattern of parts (`{name}`, `{task}`, `{scale}`, `{model}`, `{date}`, `{seed}`) and your own
  text, with a live example. **Automatic** keeps the names LocalSR has always used.
- **Save as (#227).** **Save as…** in the status bar, or **File → Save Result As…**
  (`Cmd+Shift+S` / `Ctrl+Shift+S`), saves a copy of the result on screen under another name or in
  another folder; the result in the **Save to** folder stays where it is, and a line with **Show**
  confirms the copy. On Linux the save panel starts in the folder of the last copy, otherwise in
  the result's folder.
- **Compare on small windows.** In **Boxes**, the eye on the original's slot hides it so the
  results get its room, and holding `M` shows it inside each box at the same zoom and position.
  Two results stack when that makes them larger.
- **Expert settings for Edit as one card.** **Expert** is a card under **Run at low priority**.
  Closed, it lists what is changed; open, **Text encoder** and **VAE** are joined
  **Automatic · GPU · CPU** choices, and the tick reads **Allow models larger than the GPU**.
- **Memory notes said once, in the right place.** The model line says **Larger than this GPU**
  when that tick lets a model through, each **Edit size** keeps one short ending that does not
  change with free memory, and one note above Start says what is short right now, in whole GB.
  The model library and **Use your own edit model** use the same words.
- **FlashVSR on Macs no longer makes macOS restart the graphics card (#216).** On Macs with a
  lot of memory, FlashVSR ran a 960p video as one large tile, and single GPU launches then took
  several seconds. When the display or the Photos analysis needed the GPU, macOS either restarted
  it ("CDM Kill timeout") or cancelled LocalSR's work ("Impacting Interactivity"). The long
  launches now run as pieces of a few dozen milliseconds; the output is bit-identical, and the
  pieces are also faster.
- **Zoomed previews keep their full-resolution detail on Windows (#230).** When you zoom in,
  LocalSR draws a full-resolution crop of the visible area over the preview, which is at most
  2048 px. On Windows a crop could fail without a word while an earlier crop file was still open
  (in the viewer or an antivirus scan), and the zoom then showed the soft preview. Removing old
  crops no longer stops the new one, a crop whose file name is still taken is saved under a fresh
  name, and a refused crop is asked for once more.
- **Painted Dust & scratches, Remove objects and 16-bit PNG files work again on every system.**
  The OpenCV build shipped with LocalSR 0.7.0 and 0.7.1 on macOS, Windows and Linux left out the
  inpainting and image-codec modules (`photo` and `imgcodecs`), so repairing marks painted in
  **Dust & scratches**, **Remove objects** (both fills) and opening or saving 16-bit PNG photos
  and sequences failed at runtime. Both modules are now built into the shipped OpenCV
  (with PNG-only image codec support using bundled `libpng` and `zlib`, and no video codecs), and
  every release build now checks that all OpenCV functions LocalSR calls exist in the packaged
  environment.
- **Edit sizes count system memory (#219).** Edit models that run on the CPU, like
  Mage-Flow-Edit-Turbo, and edits whose text encoder or VAE moves to the CPU on 4 and 6 GB
  graphics cards now check each edit size against the computer's memory. A size that needs more
  than the computer has says so, for example "1024 px needs about 14 GB of system memory; this
  computer has 12 GB", and the suggested size fits. When less memory is free right now, the
  note above Start says so.
- **Your own edit model gets a memory estimate before it starts (#219).** **Use your own edit
  model** estimates the graphics and system memory your files need as soon as you choose them,
  so a model too large for the card or the computer is flagged before the first run.
- **Expert: a text encoder or VAE you put on the graphics card stays there (#194).** LocalSR
  refused when all the parts together did not fit the card, but the editor loads each part for its
  own step, so a part now only has to fit beside its working memory. On a 12 GB card FLUX.2 klein
  4B Q8_0 at 1024 px no longer drops to 512 px with the text encoder on the card. Automatic
  placement is unchanged.

## [0.7.1-beta] - 2026-12-08

- **Smaller updates, for the first time.** 0.7.1 is the first release that an updater with chunk
  support (0.7.0) updates to, so engines and the Mac app now download only changed chunks; the
  Windows and Linux app packages stay whole.
  `scripts/upgrade_check.py` proves it before a release: v0.7.0-beta joins `OLDER_RELEASES`, and a
  delta probe seeds the older release's own installed engine (and Mac app), runs its updater over
  a local HTTP range server, counts the bytes and fails if the full archive is fetched again or the
  result does not verify against the signed file list.
- **Windows uninstall after an update from 0.6.x (#212).** In-app updates overwrite the engine but
  leave files that the new release no longer ships, which made the per-user uninstall exit 2. The
  uninstaller now removes, through a pinned handle of the install folder and never through a
  junction, only paths that a published Windows release placed in `engine\` and this build does
  not ship (`packaging/windows/previous-engine-files.txt`, kept by
  `scripts/previous_engine_files.py`); a folder holding user files stays and no longer fails the
  uninstall. CI now uninstalls CPU and DirectML copies updated 0.6.4 → new and 0.6.4 → 0.7.0 → new.
- **FlashVSR memory on large Macs (#216).** On large tiles the MLX TCDecoder built its 27-layer
  graph before evaluating it, the DiT key/value and LQ caches lived through decoding, and MLX's
  buffer cache could grow to about 95 % of RAM. The decoder now evaluates layer by layer and clears
  the cache per frame, the caches are released before decoding, and the MLX cache is capped at
  2 GiB per tile. Output is bit-identical.
- **Image editing on 4 and 6 GB cards (#219).** The GPU sizes start at 4 GB: FLUX.2 klein 4B Q4_0,
  FLUX.3 Image Klein Q4_K_M and Mage-Flow-Edit-Turbo Q6_K need 4 GB, FLUX.2 klein 4B Q8_0 needs 6 GB. Below 8 GB the text
  encoder and VAE run on the CPU with offload. The new setting `edit_allow_over_minimum` (Advanced
  settings, off by default) plans a model above the card's minimum with everything possible on the
  CPU and the smallest edit size.
- **Usage counter.** The repository now holds the hash-free collector that has run on the server
  since the 0.7.0 release (`packaging/hosting/stats`).

## [0.7.0-beta] - 2026-12-07

- **Licence: GNU AGPL v3 for the desktop app.** From 0.7.0 on, LocalSR's own code is under the
  GNU Affero General Public License, version 3 only (`LICENSE`), with the section 7 terms in
  `LICENSE-EXCEPTIONS`: permission to ship the NVIDIA, Intel, Microsoft and AMD GPU runtimes under
  their own terms, changed versions marked as changed, and no rights to the LocalSR name or logo.
  Versions up to 0.6.4 and copies of the 0.7.0 release candidate published before the change stay
  under the MIT licence, and so do the phone app (`mobile/`) and the Adobe plugins
  (`integrations/`). The About window and Software Update name the licence, every package and
  source bundle carries `LICENSE-EXCEPTIONS`, and contributions need the contributor licence
  agreement (`docs/legal/CLA.md`).
- **New LocalSR models in the library.** The model library now downloads `LocalSR Anime S` and
  `LocalSR Illustration S` (`HerRei/localsr-models` `v2`, CC BY 4.0) alongside `LocalSR Faces`
  (`localsr_faces_x1`) and `LocalSR Photo Check v2` (`localsr_diagnosis_v2`)
  (`HerRei/localsr-app-models` `v1`, PolyForm Shield 1.0.0; commercial rights in your own processed
  photos and videos stay unrestricted).
- **Adobe Photoshop & Lightroom Classic plugins.** Two MIT-licensed plugins under `integrations/`
  send photos to LocalSR and bring the finished results back on macOS and Windows. In Lightroom
  Classic (**Edit in LocalSR…**), selected originals or 16-bit TIFF copies with edits are sent
  with your chosen preset or saved recipe, saved beside each original, and imported and stacked
  with it as each photo finishes. In Photoshop (**Window > Plug-ins > LocalSR**), the UXP panel
  sends the active document and brings the result back as a new document or a placed smart-object
  layer. Requests travel as local `.localsr-run` files authenticated with a per-user plugin token
  from LocalSR's settings folder (unsigned files never auto-start or choose an output folder),
  and outputs are checked against their recorded SHA-256 before completion is reported.
- **Smaller in-app updates.** From 0.7.0 on, updates no longer re-download unchanged engine files
  every release: each build publishes a signed FastCDC/zstd chunk index and pack files beside the
  full archives, so Windows and Linux engine updates fetch only the chunks not already on disk
  before checking every rebuilt file against the signed engine file list. On macOS, app updates
  use the same signed chunk store to rebuild `LocalSR.app` from the installed bundle and swap it
  atomically with rollback and crash recovery, falling back to the full `.app.tar.gz` archive (and
  taking a changed engine straight from that archive instead of a second download) if needed.
- **Windows custom-folder updates and clean uninstall (#212).** In-app Windows updates now target
  the running executable's validated installation folder rather than falling back to
  `%LOCALAPPDATA%\LocalSR`, relaunch from that folder, and defer engine activation until the new
  version confirms completion. Uninstalling a CurrentUser copy now removes LocalSR's managed
  engine payloads, staged updates, and caches from `%LOCALAPPDATA%\LocalSR` while keeping
  settings, the queue, downloaded models, and output folders unless "Remove downloaded models and
  settings" is ticked (and leaves shared user data untouched when an All Users copy is still
  installed).
- **A smaller size of Qwen Image Edit 2511.** The model library lists **Small** beside Compact
  (Q2_K): our own quantisation of the same model, with the same picture quality in our blind
  comparison and about 0.5 GB less memory while it edits. Compact stays the starting 2-bit Qwen
  size (never Small). Small shares the text encoder, vision file and VAE with it, so it adds a
  single 6.9 GB download, and Quick works with it. If an edit with Compact cannot start because too
  little memory is free but Small would fit, the message says so and points to **Change…**.
- **Paint the area of a step.** Noise, Blur, JPEG, Low light,
  Dehalo, Natural sharpen and Film grain can take a painted area: the step works there, with a soft
  edge, and the rest of the photo stays as it was before the step. The paint bar adds **Invert** and
  the step's popover offers **Whole photo**. Each photo keeps its own paint per step, and a photo
  without paint for a step runs it on the whole photo. The preview on the photo shows the step
  inside its area too. Measured on tiny test models and edge photos: inside the area the result
  equals the step's unmasked result, outside it is the input, and in the soft edge it is the
  linear mix, all within one 8-bit level. The paint of Dust & scratches and Remove objects is
  copied into one table when the queue file is opened, unchanged.
- **Preview a part of a video.** In the viewer for a video, **Preview section** lets you mark a
  1 to 60 s range with the timeline handles or the `I` and `O` keys, run it (`start_jobs` with a
  frame range), and compare the looped result beside the original (**Original**, **Split**,
  **Result**). The clip goes to LocalSR's cache (with its own cache budget so it does not evict
  compiled Core ML models), not the output folder, and is cleared with the cache.
- **A smaller Mac download.** The Mac engine held PyTorch's and NumPy's largest libraries twice
  (once where the package keeps them and once at the top of the engine folder), so every
  installed copy took about 500 MB more disk and every download about 150 MB more. Each
  library is now one file. Nothing else about the engine changes.
- **Intel NPUs in every Windows and Linux download.** The NVIDIA (CUDA), AMD (ROCm) and Windows
  CPU downloads now carry the OpenVINO plugin as well, so a computer with a graphics card and a
  Core Ultra processor can pick its NPU under **Advanced > Hardware** too. The graphics card stays
  the default. These downloads now use ONNX Runtime 1.31.1 (before: 1.32.0), the version the Linux
  CPU download already ships with the plugin. Linux still needs Intel's NPU compiler beside the
  driver.
- **DirectML fallback for older NVIDIA cards.** When LocalSR detects only older NVIDIA
  cards, such as the GTX 10 series, it skips the CUDA engine and recommends DirectML
  on Windows, ROCm beside an AMD card on Linux, or the CPU on Linux. The answer is kept,
  so a slow `nvidia-smi` at a later start (a cold boot, a laptop waking its graphics
  card) gives the same one; the check runs in the background and never holds up the
  window. An NVIDIA driver older than 580 gets an "update your NVIDIA driver" message
  instead of a CUDA engine that cannot start, and an older card is no longer offered as
  `cuda:0` beside a newer one.
- **CPU fallback when Direct3D 12 is missing.** Windows GPUs and drivers without Direct3D 12 (such as Fermi, Kepler without a D3D12 driver, or older AMD/Intel graphics) now recommend the CPU engine with a reason instead of offering DirectML.
- **Face models with unclear rights are gone.** The two face-tuned HAT checkpoints (HAT-S Face and
  HAT-L Face) are no longer in the model library, are never downloaded and no longer pair with a
  stock HAT model, because we could not verify the rights to their weights. A copy you downloaded
  earlier stays where it is, untouched, and is ignored. A face model with clear rights will return
  later.
- **Text keeps lettering as it was.** Under **Finish**, **Text** (Labs) finds the lines of text
  in a photo (a small PP-OCRv4 detector that downloads on first use before the main model starts,
  4.7 MB, and runs on the CPU; photos larger than 2500 px are also scanned in 1920 px tiles so
  small lettering is not missed) and, after the main model, puts the photo's own lettering back
  into the result, enlarged by plain resampling, so a model that redraws the picture (Kandinsky
  ImageSR at Creative) cannot turn "903-A" into "9035A". It stays off at Same size and for a
  resize-only target, keeps Colour's hue when Colour runs as the main step, blends in bands with
  per-box feathering, and leaves everything outside the mask unchanged. The mask can be edited
  (text added or taken out) in the engine, and a strength mixes the lettering back toward the main
  model's result. In our measurement every upscaler of the model library read back worse than
  plain resampling on lettering enlarged four times from a small size, which is why the step uses
  resampling and no model.
- **Save a camera RAW photo as a DNG.** Under Output, DNG saves a RAW photo (CR2, CR3, NEF,
  ARW, RAF, ORF, RW2 and the other RAW files LocalSR opens) as a Linear DNG, 16-bit, in the
  camera's own colours with its white balance, designed so RAW editors (Lightroom, Capture One or
  darktable) keep editing the enhanced photo as a RAW file: exposure, white balance and tone stay
  free. The file carries valid dates, camera, lens, exposure, author and copyright (never GPS or
  serial numbers; non-ASCII author, copyright and lens text stay UTF-8 in XMP beside ASCII-safe
  TIFF tags), is uncompressed (about 6 bytes per pixel, 145 MB for 24 megapixels) and holds at
  most 4 GB. A photo that is not a camera RAW is saved as a 16-bit TIFF instead, and a result
  with a transparent background is saved as a 16-bit PNG. Compare shows DNG results up to 179 MP
  at full size and says so above that. What the DNG keeps is the picture LocalSR
  worked on, so the highlights LibRaw clipped when it brightened the photo (about 1 % of the
  pixels) and colours outside sRGB are not in it. `localsr process --format dng` does the same
  from the command line.
- **RAW photos keep their date and author.** A CR3, ARW, RAF, ORF or RW2 photo now keeps its
  date, author and copyright in every output format, as a DNG always did; they were lost before.
- **Trained LocalSR Faces model (`localsr_faces_x1`).** Replaces the pilot face stand-in with
  the trained 17.1 M NAFNet width-32 checkpoint (68.5 MB, PolyForm Shield 1.0.0 on
  `HerRei/localsr-app-models` `v1`, trained on public-domain portraits of long-dead sitters and
  Z-Image-Turbo Apache-2.0 synthetic faces, measured at 3.33 GB driver memory in batches of four
  512 px crops on an Apple M1 Pro GPU), keeping the 70 % default strength after a sweep across
  0.5–1.0 and adding its library example picture.
- **A clearly licensed face detector and a new Faces step.** The face detector earlier builds
  downloaded on first use (YuNet) was trained on a dataset with non-commercial terms. It is
  replaced by Google's BlazeFace detector and 478-point face mesh (Apache-2.0, trained on consented
  smartphone images, 3.8 MB), read with the OpenCV that LocalSR already ships. It finds faces
  down to about 40 px across, follows them from frame to frame in a video, and gives the five
  points a face is aligned by. The old face companion of an upscaler (a switch and a fidelity
  stored in the settings and in recipes) is gone: settings and recipes saved with it load and run
  without it. In its place, **Faces** is now a row of the **Finish** list (after Text, with a
  strength slider, a Labs tag and the face model named in its popover; 3.8 MB face detector
  downloaded on first use, not for HDR video) and runs with LocalSR's own face model
  (`localsr_faces_x1`).
- **Preview on your photo.** Under the viewer's header (or with `P` and `Esc`), **Preview on photo**
  shows what the ticked fixes and the upscale will do on a square of the open photo, before you
  start. A bar at the top of the viewer holds chips for **Original** and each step, **Show square**,
  **Zoom to N%** (one result pixel per screen pixel), **Inside the square** when zoomed past the
  frame, and **Back to …** on narrow screens. Click anywhere on the photo to place the square
  (drag to pan), or move it with the arrow keys while **Show square** is focused. The preview
  follows your ticks, models and size, runs by itself when it is quick (about 5 seconds or less),
  and otherwise waits for **Update preview** (with the time it expects). In **Settings > General**,
  **Preview on photo** can be **Automatic** or **When I click**. A fix's or upscaler's popover has
  **See it on this photo**. It downloads a model only when you click **Download … and preview**,
  and pauses while a job runs or waits. In the Model library, **Try on this photo** puts a second
  model on the same square: the bar shows **A** and **B**, `X` flips between them, and **Use B**
  takes the second one over. For a video with a frame-by-frame engine, the same preview works on
  the first frame (**This frame**), without de-flicker, added frames or audio.
- **Remove a photo's background.** Under Result, the new Backgr. row has Keep and
  Remove. Remove makes everything behind the main subject transparent, using BiRefNet,
  which downloads (444 MB) the first time you start. The subject is found after Dust &
  scratches, Reflections and Low light, before the other fixes and the upscale, and its
  outline is enlarged with the picture. The result is a PNG (TIFF and WebP keep transparency too);
  a JPEG, HEIC or DNG choice is saved as PNG (16-bit for DNG), and the Output line says so. With
  Same size and nothing ticked, the cut-out is the whole job and the file ends in `_cutout`. In the
  preview patch the Background chip is struck through, because the patch cannot show transparency.
- **Quick or Best for Qwen edits.** Edit has a Quality row under the model, Quick and
  Best. Quick runs Qwen Image Edit 2511 in 4 steps with the Lightning add-on (850 MB,
  downloaded with the first Quick edit or from the Model library) and takes about a
  ninth of the time: 24 s instead of 161 s on a 16 GB graphics card, 2.3 minutes instead
  of 20.6 on a 16 GB Mac. Best runs the model's own 40 steps. The Steps field reads 4 in
  Quick, and a result says Quick or Best first on its Outputs line. Qwen Compact (Q2_K)
  now runs on 16 GB Macs. The cost line shows a time once two edits of the same kind
  have finished.
- **Mage-Flow runs on the CPU on NVIDIA and AMD graphics too.** Mage-Flow-Edit-Turbo now
  runs on the CPU on every computer, as it already did on a Mac, because its GPU output was
  wrong on an AMD card (a collage of noise instead of the edited photo). It uses system
  memory instead of graphics memory, and an edit takes longer.
- **Edit recipes and Edit batches.** Recipes › Save current as recipe… now saves an
  Edit: the instruction, the exact model, Quality, Steps, edit size and seed (never
  Expert settings, Save to or hardware). Applying one switches to Edit and replaces the
  instruction; ⌘Z brings the old text back. With several photos, Edit offers Only this
  one and Edit all 12: one edit per photo in list order, the same instruction and seed
  for each, run one after another, with the queue, rows, times and Cancel queue of a
  photo batch. The cost line says "about 28 min for 12 edits" once each photo size has
  been measured twice. After a stop or a failed photo, Edit the other 3 edits only the
  photos that have no result yet (#199).
- **Remove objects.** A photo gets a **Remove objects** row in the Fix list (`Paint…` or the area
  count), which opens a paint bar with a **Fill** selector (**Automatic**, **Classic**, **GAN**)
  and fills the painted places with what could be behind them before Dust & scratches, the other
  fixes and the upscale. Each object is filled in a window about twice its size around it and
  faded into the photo, which keeps its full resolution everywhere else. Methods: Classic (no model:
  patches copied from the photo at full resolution, for thin objects such as cables and posts), GAN
  (MI-GAN, the 28 MB Dust & scratches model, at 512 px) and Automatic (Classic up to about 48 px
  thick, the learned fill above). The engine also carries code for a generative fill with up to
  three variations, but no fill model is in the catalog for 0.7.0. Each photo keeps its Remove
  objects paint apart from its Dust & scratches paint. With nothing else ticked at Same size the
  file ends in `_removed`, and the preview patch chip is struck through.
- **Dust & scratches on photos.** A photo gets a Dust & scratches row, first in the Fix
  list. Its value, `Paint…` or the number of marks, opens a paint bar in the viewer:
  paint over each speck, scratch or spot (Paint and Erase, a brush size, Undo, Clear,
  Done), and LocalSR fills the painted places from the picture around them before the
  other fixes and the upscale: hairlines and specks with OpenCV inpainting, wider marks
  with MI-GAN (28 MB, downloaded with the first start that has marks). Each photo keeps
  its own marks; the host keeps the strokes, draws the mask and gives it only to that
  photo's job, and a photo without marks is left as it is. With nothing else ticked at
  Same size, only painted photos are started and the file ends in `_repaired`. The
  preview patch shows the repair on its region, and Start shows how long it will take.
  A mark across a face, lettering or other fine detail can still come out wrong. Marks
  are not saved in recipes.
- **Dust & scratches can find the marks itself.** The **Find marks** control in the Dust &
  scratches paint bar looks for dust, hairs, fibres and scratches on a photo (`find_marks`),
  cancellable with **Stop** and running off the engine's main loop, and keeps what it finds apart
  from your own strokes in a two-tone outline. `N` and `Shift+N` step through the found marks at
  full size, and **Remove found marks** clears them while keeping your strokes. Searching again
  replaces the found marks and keeps your strokes; the step fills the found marks with your
  strokes drawn over them, so you can paint what was missed and erase what should stay. There is no
  model to download: the search is classical image processing that takes seconds on a 24 megapixel
  scan. Its sensitivity stops are **Careful** (0.15), **Default** (0.35) and **Thorough** (0.6). On
  ten photos with composited marks the default found 0.54 of the marks that change the picture by
  25 grey levels or more on smooth photos with about 16 false marks per megapixel, and 0.10 on fine
  texture, where it stays quiet on purpose; a star looks like dust to it, and **Many marks. Check
  them first.** warns above 50 marks per megapixel (from 20 marks on).
- **Remove reflections (Labs).** A photo gets a Reflections row in the Fix list, after
  Dust & scratches. Tick it for a photo taken through glass (a shop window, a car window,
  a museum case, a picture frame): what the glass reflects is removed before Low light,
  the other fixes and the upscale, with WindowSeat. It needs no prompt. The model comes in
  three sizes, Small, Medium and Large (7.9, 10.2 and 13.5 GB), chosen in the row;
  LocalSR picks the largest one you already have that fits, else Medium where it fits,
  else Small, and downloads it with the first start that uses it. It needs a graphics card
  with 8, 12 or 16 GB of memory, or a Mac with 16 GB (Small and Medium); Large is
  not offered on a Mac. The model works on tiles of the photo at 768 px (most photos take
  two), so LocalSR keeps the photo's own pixels wherever the model changed little: on
  five test photos 77 to 101 % of the original's fine detail stays there, against 24 to
  91 % from the model alone. Where a reflection was removed the picture is softer (21 to
  70 %). A tile takes 11 to 15 seconds on a 16 GB RX 9060 XT and about 2 minutes 40
  seconds on a 16 GB M1 Pro. The brightness changes a little, by up to about 15 levels
  darker (mostly under 6), Small can leave part of a strong reflection, and a photo of a
  reflection itself, in a mirror or on water, is left mostly as it is. The preview patch
  has a Reflections chip that updates when you click Update preview. Mac and Linux only
  for now. Photos only, and not saved in recipes.
- **Brighten dark photos (Labs).** A photo gets a Low light row in the Fix list, after
  Dust & scratches. Tick it for a photo taken in too little light: it is brightened
  before the background, the other fixes and the upscale, with HVI-CIDNet (8 MB,
  downloaded with the first start that uses it), which looks at the whole photo once and
  carries brightness and colour to every pixel without tiles. The row's value is the
  strength, 50 % at first; click it for a slider from 10 to 100 %. At 50 % a night photo
  stays a night photo, at 100 % it looks lit by day, and a photo that is already bright
  changes little. The preview patch has a Low light chip and follows the slider without
  running the model again. Brightening brings out some grain: tick Noise if it shows. It
  needs about 7.8 GB of graphics memory (a Mac with 16 GB), or about 10 GB of RAM where
  it runs on the CPU (also for DirectML and OpenVINO devices), and is not offered on a
  device with less; on the CPU a 12 MP photo takes about 7 s. Not for video, and not
  saved in recipes.
- **Kandinsky ImageSR 2.0 (Labs).** A new kind of upscale model for photos, under
  Generative · Labs in the Model library (Models…). It redraws the photo in one step and
  adds fine detail of its own (hairs, skin, fabric) at 2× or 4× (3× is made at 4× and
  resized), or at Same size, where the file ends in `_enhanced`. The detail is made up to fit
  the photo, so the result is less true to the original than the other upscalers' are. Under
  the model's name, Creativity has three stops: Faithful, Balanced (the start) and Creative.
  At 4× the model redraws faces at every stop, so they are not the real people, and at
  Creative they look older. Clear lettering stays exact; at Creative, damaged lettering can
  turn into other letters (in one test "903-A" became "9035A"). Two variants: Q8 (4.4 GB; a
  Mac with 16 GB of memory or a graphics card with 10 GB) and BF16 (8.1 GB; a Mac with 24 GB
  or a card with 16 GB). It works in tiles of 1024 pixels of the result and is much slower
  than the other upscalers: on an M1 Pro with 16 GB (Q8) about 1 minute for a 1 MP photo at
  Same size, 3 minutes at 2× and 13 minutes at 4×. Not on the CPU, DirectML, Intel or OpenVINO
  devices, and not for video. Quick and Best never choose it. Recipes save the model and its
  creativity, the preview waits for Update preview until your computer has timed the model,
  and a Mac that cannot hold a variant says what it needs.
- **An exact output size for a photo.** Besides Same size, 2×, 3× and 4×, a photo can be asked
  for a size in pixels: its long edge, its width or its height, or a print size (width and
  height in cm or inches) at a PPI. The photo keeps its shape and is never cropped, so it ends
  exactly on the side that reaches the size first, and each photo of a batch gets its own size
  from its own pixels: a long edge of 3000 px gives a portrait and a landscape photo 3000 px
  on their long side, while a width of 3000 px makes a portrait photo taller than that. A print
  size turns to follow the photo, so 30 × 20 cm is 3543 × 2362 px at 300 PPI for a landscape
  photo and 2362 × 3543 px for a portrait one. The PPI is written into the file whether or not
  its metadata is kept: JPEG, PNG, TIFF (8 and 16 bit), WebP and HEIC. A size that is not
  larger than the photo, or under 5 % above it, only resizes it, with no model (and no model to
  download); a larger one
  runs the model at its own scale (a model with an x2 and an x4 mode, like Kandinsky ImageSR,
  takes the smallest that reaches the size) and resizes the result to the exact pixels with
  Lanczos, down from a larger result or up from a smaller one. The Upscale row names what a
  photo gets, for example `Upscale ×3.2 to 3200 × 2400 px`, or `Resize to 3000 × 2250 px`
  when no model is needed, and the finished job says the scale it used. The most a photo is
  enlarged is 16 times. A size the output format cannot store (WebP above 16383 pixels on a
  side, JPEG above 65500) or a save that would not fit in the computer's memory (about 70 % of
  it; 16-bit saves need five times the memory of 8-bit ones) is refused before the model runs,
  with a sentence, for a size in pixels and for ×2, ×3 and ×4 alike; a photo past the pixel
  limit says so instead of showing Pillow's error. The file's name ends in the size (`_3000px`, `_w3000px`, `_h2000px`,
  `_30x20cm`). It is for photos only; a video is sized by its model's factor or its target
  resolution. A model that enlarges less than the size asks for (a ×2 model for 3×) gives a
  softer result than a ×4 model, which keeps more detail when the picture is reduced.
- **Fix strength and a second Blur model.** A ticked Blur, JPEG artifacts (Compression on a video)
  or Noise row now shows how strongly its fix is applied: Full, Medium or Light. Click the value to
  choose. Light and Medium mix the fixed picture with the picture before the fix, so
  more of its grain and texture stays. Full, the default, is the whole fix and changes
  nothing for existing recipes and workflows. The plan line names it (`Noise (light)`),
  recipes keep it, and the preview patch mixes again without running the model. The
  model you use is in the same popover, under the three choices; Blur adds **NAFNet REDS Deblur**
  (271.8 MB, MIT) beside NAFNet GoPro Deblur.
- **Dehalo and Natural sharpen.** Under **Finish** for photos and frame-by-frame video (after Text
  and Faces, at the final output size; SDR only, refused on preserved HDR video). **Dehalo**
  (`Light`, `Medium`, `Full`) removes bright and dark edge rims; **Natural sharpen** (`Light`,
  `Medium`, `Full`, default `Medium`) crisps edges without adding halos while leaving noise alone.
- **Deinterlace and inverse telecine (Film) for video.** A video whose file says it is
  interlaced, or does not say, gets a Scan row between Content and Fix. Automatic keeps
  the frame rate; Double rate makes a frame from every half-picture, so 25 fps becomes
  50 and motion is as smooth as on a TV (twice the frames to process). For 29.97 and 30 fps
  video, **Film** undoes 3:2 pulldown to 23.976 fps and **Find out when it starts** checks the
  first 120 frames to choose Film, deinterlacing or pass-through. When stripes remain, or motion
  jumps back and forth, set the field order by hand. Scan is not saved in recipes and is left out
  of the preview patch.
- **Stabilise shaky video (Labs).** A video on the frame-by-frame engine gets a
  Stabilise row, first in the Fix list. It follows how the camera moves from frame to
  frame, evens that path out over 0.5 s (Light), 1 s (Medium) or 2 s (Strong), and
  enlarges the picture by the amount that keeps the edges that move in and out hidden:
  3, 5 or 8 % is cut off each edge. The video keeps its size, length, frame times and
  sound. While the row's choice is open, the viewer dims the band the crop removes.
  Stabilise runs after Scan and before the other fixes, so they work on the steadied
  picture. It is not available while HDR is kept, is not saved in recipes, and is left
  out of the preview patch. Wobble from a rolling shutter and blur that the shake left
  in single frames stay.
- **Temporal denoise for video.** A video on the frame-by-frame engine can have the noise
  taken out over time: each frame is averaged with the frames around it, lined up by the
  motion between them, so the noise drops without softening the picture inside a frame and
  without the flicker a per-frame denoiser leaves (the Noise fix cleans each frame on its
  own, so what it removes changes from frame to frame). It measures the noise from the
  footage, runs on the decoded frames before the fixes and the upscale, and keeps pixels
  that moved or were uncovered as they are. The strength (0 to 100, 75 at first) sets how
  many frames count on each side, from 1 up to 4. It holds back a few frames while it looks
  ahead, never averages across a cut (and measures noise per shot, past duplicated frames,
  choosing neighbours by time under a variable frame rate), is not available while HDR is kept,
  and is left out of the preview patch, which shows one picture.
- **Film grain for photos and video.** Under **Finish**, **Film grain** runs after the main model
  (and after De-flicker and added frames on video) at the final output size. Amount (5 to 100 %),
  size (1 to 8 px) and mono or colour grain are set per job; photos preview changes live while
  dragging, videos get a fresh grain pattern with the same strength on every frame, and preserved
  HDR video refuses it.
- **10-bit SDR export, ProRes 422 HQ and image sequences.** Video Output adds a **Bit depth** row
  (8-bit or 10-bit SDR for HEVC, AV1, VP9 and FFV1 on the frame-by-frame engine; 10-bit locks
  De-flicker, added frames and Colour), **Apple ProRes 422 HQ** (10-bit in MOV via macOS or a
  user-installed FFmpeg), and **PNG / TIFF 16-bit image sequences** (`.frames` folder with
  `sequence.json` and 48 kHz PCM WAV audio). **File > Open image sequence…** (and
  `localsr process --image-sequence`) opens a numbered PNG or TIFF sequence as a video with a
  **Source rate** row.
- **SDR to HDR conversion for video.** Under Video Output, **Colour output** offers **HDR10 (PQ)**
  and **HLG** for SDR video on the frame-by-frame engine (Report ITU-R BT.2446-1 Method C, in
  10-bit HEVC, AV1, VP9 or FFV1), with an **HDR strength** slider from 0 to 100 (default 50,
  about 330 to 1000 nits).
- **Slow motion for video.** Under Result, the Frames select has a new group, Slow
  motion (no sound), with 2× slower and 4× slower and the length your clip then has. It
  adds the same frames as 2× and 4× after upscaling, but plays them at the clip's own
  rate, so the video becomes two or four times as long. It is saved without sound and
  subtitles: the Output line says no sound, Clean up audio is off while it is chosen,
  and the file name ends in `_slow`. A slow-motion result opens in Enhanced only,
  because it cannot play on one clock with the original.
- **SeedVR2 Light and 7B sizes (Labs).** SeedVR2-3B has a third size, Light, the Q4_K_M GGUF of
  the model: a 2.0 GB download, against the FP8 size's 3.4 GB, that needs 8 GB of graphics
  memory or a Mac with 16 GB, the least of the three, and shares the other sizes' VAE, so
  that file is downloaded once. SeedVR2-7B Q4 and 7B Sharp Q4 (4.8 GB each, listed for 24 GB Macs
  or 8 GB graphics cards) join as the larger SeedVR2 family. All run on NVIDIA, AMD and Apple GPUs;
  3B Light gave the same result as Full detail in our tests. On a 5-frame 1080p clip 3B Light
  peaked at 6.6 GiB on a 16 GB M1 Pro, at about 59 seconds per frame, and took about 22 seconds per
  new frame on a 16 GB RX 9060 XT with 5.6 GiB of graphics memory and 6.6 GiB of system memory
  (Full detail 15.4 GiB, FP8 9.1 GiB of system memory there; 7B Q4 took 5.8 GiB VRAM and 11.3 GiB
  system memory at 22.4 s per new frame on a 29-frame 1080p clip, and ran out of memory at 1080p
  on the 16 GB M1 Pro). Those are single measurements of one clip length and output size. Video
  jobs can still take hours, and on AMD the first run at a new size compiles GPU kernels for
  several minutes. SDR output only.
- **Videos start right away on a Mac.** H.264, HEVC and ProRes videos that macOS decodes
  are read as they are decoded instead of being copied to a lossless file first, so the
  first frame is enhanced within seconds (a 1-minute 1080p clip used to wait about 2
  minutes) and no disk space is needed for the copy (about 1.4 GB per minute of 1080p).
  The result is the same, frame for frame.
- **Every step is visible while a job runs and after it.** A job with several steps no
  longer drops to a small, soft picture between steps. The viewer keeps the sharp photo
  until the next step's picture is ready, labels it Step 2 of 4 · Colour, and the status
  bar and the plan line name the running step. Hold M to see the original during a job.
  After a single-photo job, chips above the viewer show the picture after each step. The
  picture of each step is kept until the next job starts, you remove the photo or you
  quit.
- **Recipes library and four recommended workflows.** Recipes now shows at most six
  entries: your pinned recipes, then the ones you used last. Browse recipes… (⇧⌘R on a
  Mac, also in the Presets menu) opens a library with search, My recipes, Recommended,
  Photo and Video lists, and a detail view with Apply, Pin, Duplicate, Rename and
  Delete. A pinned recipe gets a shortcut in the Presets menu, ⌘3 to ⌘9 in pin order.
  When you change an applied recipe, Recipes offers Update "name" so you do not save
  near-duplicates. Each recipe shows its plan line, for example JPEG, Noise, Upscale 4×.
  Recommended holds four read-only workflows: Old scan, Low-light phone photo, Drawing
  or anime and Web image (JPEG). Use workflow sets the panel the way you would by hand,
  with the models your Quality choice picks, and starts nothing. Pin one to keep it in
  the menu, or Duplicate it to My recipes. The empty start screen links to them with "or
  start from a workflow…".
- **Example pictures in the Model library.** Every photo, fix, video (3B and FlashVSR), frame
  interpolation, editing and Reflections model shows a before and after picture, made with the
  model itself from a CC0 or public-domain source. Before and After switch between them (hold the
  picture for Before). A model that comes in several sizes, such as HAT-S and HAT-L or LocalSR
  Photo S and M, gets a third button that flips to the other size on the same picture. Colour, Low
  light and Remove background also show the whole photo, with Whole and Detail; a cut-out lies
  on the checkered background. About this picture names the source, author and licence, the
  settings, and what we did to the picture; Source opens its page. Larger Qwen and Kandinsky sizes
  and NAFNet REDS Deblur borrow a matching size's or fix's picture; SeedVR2 7B, the pilot Faces
  model and the audio models have no picture yet. The recommended workflows show theirs on their
  card. The sources are credited in THIRD_PARTY_NOTICES.md.
- **Ratings that say what a model takes on your computer.** The Model library no longer shows
  Quality and Speed dots. A row says what the model is for, how long one job takes here, and
  whether it fits: a time such as `≈ 25 s`, with `measured here` when it comes from your own
  jobs or the Benchmark, and `estimate` when LocalSR scaled it from another model's speed on
  the same device. The list head names the job (a 1 MP photo enlarged by the model's own
  scale, a 12 MP photo for a fix, or the open photo when you came from a job). Video and Edit
  rows show the typical time of your own finished jobs per frame or per edit, after two. A
  model nothing was measured for has an empty cell, and its details say how a time appears.
  The details open on Time here with the memory need against what your computer has, a line
  saying where the time comes from, and, for a model that comes in several sizes (HAT, LocalSR
  Photo, SeedVR2-3B, the Qwen and FLUX edit sizes), Sizes of this model: name, download, time
  and fit side by side, one click to switch.
- **Prompt examples for Edit.** With FLUX.2 klein 4B and Qwen Image Edit 2511, Examples
  beside What to change offers the prompts that passed our tests on them; today that is
  Colour. Choosing one replaces your text, and ⌘Z brings it back.
- **A clearer Enhance panel.** **Quality** sits second under **Task** (for photos, video and in
  Edit, greyed with a reason when an edit model has one step count), pick fixes in a list (ticked
  rows name their model and strength, with a model picker inside the popover), see the
  **Upscaler** row's model and short picker (**All … models…**), reset session model overrides with
  **N changed by you · Reset**, configure post-upscale steps under **Finish**, and see the plan and
  output at a glance. Once the same kind of job has run twice, the panel shows about how long
  Start will take. The new blue accent follows your Mac’s accent colour, and the colour-blind
  palette is easier to distinguish.
- **Suggestions (Labs).** Turn on **Suggestions** under **Settings > Labs** (or click **Suggest**
  in the Enhance panel) to inspect a single photo or frame-by-frame video with LocalSR Photo Check
  v2 (`localsr_diagnosis_v2`, hybrid with analytical measures) and suggest a complete recipe —
  Content, Size/Upscaler, fixes (Blur, JPEG/Compression, Noise with models and strengths), Finish
  steps (Faces, Low light, Dehalo, Text), and video Scan, Stabilise and De-flicker — with
  **Preview**, **Apply recipe** / **Use**, **Undo** and optional **Run Suggest automatically on
  open** _(corrected from an earlier draft line that described the stage-A single-fix **Check this
  photo** pilot)_.
- **Downloads show in one place, with size and time left.** Model downloads live in the
  status bar (and the library’s tray) with how much has arrived and how long is left,
  without repeating percentages across the panel. Interrupted downloads stay in the
  status bar with what was kept, and Start retries with only the rest to fetch, also
  after Cancel.
- **Edit uses more graphics memory and adds Expert controls.** On graphics cards with
  their own memory, Edit now fits the largest size and places the text encoder and VAE
  on the GPU when they fit; a new Expert section under Advanced lets you override
  placement, set a GPU memory limit, or allow larger edit sizes.
- **Stopping a batch of photos keeps what is done.** Stop now saves the photos that were
  only waiting to be written, lets a photo that is saving finish, and keeps the finished
  part of every photo of the batch, not only the first.
- **Time left follows each step's real work.** For photos, each step's share of the bar
  follows how long it takes on your computer, which LocalSR learns as it works. The time
  left counts the steps still to come, and the save says what it writes.
- **Zooming shows real pixels.** Zoomed in past the preview's size, the viewer fetches
  the visible area of the original and of each result at full resolution, so a large
  photo's result looks as sharp as it is.
- **The computer stays awake while jobs run.** Settings has "Keep the computer awake
  while working", on by default. It stops idle sleep until the queue finishes; the
  display can still sleep.
- **Faster photos and starts.** The engine is ready about 0.1 s after launch instead of
  1.7 s, restarts skip checks of files it has already verified, and a second job with
  the same model starts warm. In a batch of photos, one photo is saved while the next is
  processed, on every device. Previews of photos decode only what they need, so a 24 MP
  JPEG opens about four times as fast and large RAW files open faster, and HEIC export
  takes 0.3 s instead of 1.6 s for a 24 MP photo. With Precision on Auto, Apple GPUs use
  half precision for the ESRGAN, PULSE and SPAN models, after a measured check passed
  for them. The release builds are smaller.
- **Engines are checked against a signed file list.** A downloaded engine is checked
  against a file list signed with the release key when it is installed and at every
  start; an engine whose files differ shows Needs reinstall. An engine installed by an
  earlier version gets its list the next time LocalSR checks for updates. Approvals of
  your own model files are sealed with a key kept in the system's key store.
- **Portable version (#200).** Each Windows edition, the Linux AppImage and the Mac app
  also come as a zip that runs from its own folder, also from a USB stick. The file
  `LocalSR-portable.txt` beside the app makes LocalSR keep its settings, recipes, queue,
  models, engines, logs and caches in the folder `LocalSR-Data` beside it. Settings >
  Storage shows that folder first, with Reveal and the free space on its drive. A portable
  copy does not update itself: the update notice and Check for Updates… say how to move
  `LocalSR-Data` into the new zip and open the download page. A model folder or Save to
  folder inside the portable folder moves with it; a Save to folder that is not on this
  computer gives way to the Desktop until LocalSR quits. After the move, a graphics engine
  downloaded by the earlier version is offered again in this version's form. The Windows
  CUDA zip carries no engine and offers to download or import it on its first start. A
  copy that cannot write to its folder, or a `LocalSR.exe` started from inside the zip,
  says so before any window opens.
- **Fixes.** Comparing videos keeps both sides on the same frame (#176). A result shown
  without its result list is no longer labelled Original. The hardware line shows no
  memory meter when there is no reading. Models can be chosen while Start waits for a
  download; only the model folder stays locked. Start right after a step's model has
  downloaded (Dust & scratches, Backgr.) starts the job. Saved results get the usual
  permissions of a new file instead of being readable only by your account. On Windows,
  the engine no longer waits on a blocked input pipe when it loads a library for the
  first time. On the command line, `localsr process` with the DDColor model keeps its
  colour on a black-and-white picture. On Linux and Windows, Edit no longer stops with
  "the system swapped 0.5 GiB" while plenty of memory is free; it stops when memory
  really runs short or the system stalls on it, and a stopped edit says why instead of
  "Not enough memory for this size". RealPLKSR Denoise now shares its group-norm statistics
  across photo tiles so noisy photos no longer show a tone step at tile borders, and the engine
  clears its device memory cache before step models and after jobs so Remove background fits
  after Low light on a 16 GB Mac.
- **NAFNet and SPAN retry a failing region mirrored.** NAFNet can produce wrong values on
  a few pixels of a region, depending on how the picture is cut and turned. When a wider
  crop does not help, LocalSR now runs the region mirrored left-right, then turned 180
  degrees, and puts the result back in place; SPAN gets the same retries. A noisy
  5-megapixel photo that the NAFNet SIDD Width64 noise fix refused now finishes on the
  Apple GPU and on the CPU. A region that fails every time is still refused, and nothing
  damaged is saved.

## [0.6.4-beta] - 2026-11-30

A hotfix for 0.6.3.

- **Mac exports with sound no longer fail at the end (#202).** Saving a whole clip as
  HEVC or H.264 MP4 with its sound failed at the very end with "template stream of type
  video has no codec context". The video and sound are now copied without needing a
  decoder; QuickTime (MOV) files get uncompressed sound where it cannot hold the
  original, a stopped export keeps its part with sound, and HEVC files keep the tag
  Apple players need.
- **The Linux AppImage starts again on systems where it crashed (#203).** The AppImage
  no longer carries its own copies of the ncurses and terminfo libraries, which clashed
  with the system's. If the LocalSR that was already open quits while a new launch
  hands its files over to it, the new launch now starts again by itself instead of
  crashing. If the open one keeps refusing the files, the new launch says so and quits
  rather than opening a second copy on the same queue.

## [0.6.3-beta] - 2026-11-27

A hotfix for 0.6.2.

- **Stopping a batch of photos no longer blocks the queue (Mac).** When you stopped a
  batch while a photo was being processed, the photos that had not started stayed
  waiting, and the next job never began until you restarted the engine or the app.
  Those photos are now marked as stopped, and the next job starts right away.

## [0.6.2-beta] - 2026-11-26

A small speed and responsiveness update. Nothing changes in the results.

- **Editing is much faster on NVIDIA and other GPUs (#194).** LocalSR started the
  editing engine with only 2 CPU threads, a setting meant for Macs with little memory.
  It now uses all of them, which a user measured at about twice as fast on a CUDA PC.
  Where the text encoder and the decoder run (GPU or CPU) will be chosen by the
  graphics memory in 0.7.0.
- **Edits start sooner.** Every edit checked the whole 8 to 21 GB editing model again
  before it began. LocalSR now checks it once per session and again only when a file
  has changed.
- **Large photos finish faster.** The result was written to disk after every tile;
  it is now written once at the end.
- **A calmer app while downloading and adding files.** A model download refreshed the
  whole app state about 12 times a second, and every engine event copied all photo
  previews. Downloads now only update their progress bar, and events copy only what
  they change, so adding a large folder no longer freezes the window.
- **Less work while idle.** The animation on the empty start screen stops while the
  window is hidden, an invisible animation no longer runs, and progress bars no longer
  animate their width on every update.
- **Faster start when offline.** The update check at launch no longer delays drag and
  drop or "Open with LocalSR".
- **Faster engine restarts** after you stop a job or switch the engine (no 1 s pause).

## [0.6.1-beta] - 2026-11-25

A hotfix for 0.6.0.

- **Hotfix: the Mac engine starts again on macOS 14 and 15.** 0.6.0 contained a part of
  MLX (the library behind FlashVSR) that only macOS 26 can load, so on older macOS the
  engine stopped right at start with "The inference engine ended unexpectedly" (#183).
  0.6.1 ships the macOS 14 build of MLX, and a release check now refuses any file that
  needs a newer macOS than LocalSR supports. If MLX ever fails to start, only FlashVSR
  is turned off; the rest of LocalSR keeps working.
- **Videos with repeated timestamps.** Some videos have frames with the same or an
  earlier timestamp than the frame before (cuts without re-encoding, screen recordings,
  some phone videos). LocalSR stopped with "Video presentation timestamps must
  increase"; it now processes them (#177).
- **Stuck on the CPU after the GPU went missing once.** When the engine started once
  without the GPU (for example while the disk was full), LocalSR saved the CPU as the
  device and kept every later run on the CPU, even after the GPU was back. It now keeps
  your device and only runs on the CPU while the GPU is missing. Work that runs on the
  CPU now always uses full precision there: half precision on the CPU took many minutes
  for a single tile. If LocalSR has run on the CPU since 0.6.0 although your computer
  has a GPU, choose the GPU again under Settings.
- **Linux: videos froze the app (#185).** The AppImage contained GStreamer, which
  plays video in the app window, but none of its plugins. On distributions that keep
  their plugins elsewhere (Arch, CachyOS, Fedora) or ship a newer GStreamer, adding a
  video froze LocalSR. The AppImage now brings its own royalty-free plugins and uses
  only those, and every Linux build plays a test video with them before it is released.
- **Editing on AMD laptops with Vulkan (#131).** Edits stopped with "The Vulkan runtime
  cannot uniquely identify the selected GPU" when PyTorch and the graphics driver named
  the same GPU differently, for example "AMD Radeon Graphics" and "AMD Radeon 780M".
  LocalSR now uses the only GPU of the same make in that case, and follows
  GGML_VK_VISIBLE_DEVICES as the message advises. It still refuses a different card.
- **Release tooling.** The media runtime builds in a uv venv and behind mirrors whose
  certificate Python cannot check (#181), and signing takes the Windows and Linux
  packages from the draft release instead of 45 GB of CI artifacts (#180).

## [0.6.0-beta] - 2026-11-24

- **LocalSR's own models.** Two x4 photo upscalers by Hermes Reisner, LocalSR Photo S and
  Photo M (4xLocalSRPhoto_PULSE-64x8 and 4xLocalSRPhoto_PULSE-96x12, weights CC BY 4.0),
  trained only on public-domain (CC0) photos and running fully on the Neural Engine. On a
  sealed test set of 99 photos Photo S beats the SPAN model on every measure at the same
  speed, so it is now the Quick preset for photos. Photo M shows no clear difference in
  detail from NomosWebPhoto, with 2.6 dB more fidelity, and runs about four times as fast
  (27 s instead of 99 s for a 12 MP photo on an M1 Pro); Best stays NomosWebPhoto, and
  Photo M is in the model library as the faster choice. Both models, their numbers and the
  technical report are at github.com/HerRei/localsr-models.
- **First launch.** A two-page setup: first privacy (update checks, the anonymous count and
  crash reports, each with a plain explanation and a link to what LocalSR sends and why),
  then the look of the app, the menu bar or tray icon and a sound when a file finishes.
  Nothing is sent before Done, and everything can be changed later in Settings.
- **Settings.** One Settings window (⌘, on a Mac; File > Settings… elsewhere) holds every
  app-wide choice: appearance, default hardware, low priority, notifications and sound,
  the menu bar icon, the model folder, caches, External FFmpeg, updates and crash
  reports. Settings holds the defaults: Advanced chooses the hardware and low priority
  for this session only, and low priority covers the running job and the whole queue.
  After a GPU failure, Retry on CPU runs that job on the CPU without changing the
  default.
- **High contrast.** Settings > Appearance > High contrast gives the dark and the light
  theme stronger text, borders and focus outlines. It also turns on when the computer
  asks for more contrast.
- **Viewer background.** The picture can sit on a checkerboard, black, neutral grey or
  white: Settings > Appearance, or the swatch beside the zoom controls. Preview, Compare
  and video use it.
- **Upscale & restore.** Restore is no longer a separate task: the Size row (Same size,
  2×, 3×, 4×) decides whether the picture gets bigger, and the Fix chips (Noise, Blur,
  JPEG artifacts, Colour) work at any size. Quick and Best choose the fix models as well,
  a fast one or the most careful one. Saved recipes and settings keep working.
- **Video models in the model list.** SeedVR2 and FlashVSR are chosen like any other model,
  from the model row and the library, with quality and speed ratings. A "?" explains frame
  by frame against several frames at once, and models that cannot run on this computer
  say why.
- **Colour for video.** Black-and-white videos can be coloured with the Colour fix, at
  any size. Colours are carried from frame to frame, so they stay steady. A video
  that already has colour skips the step, and a Colour choice made for photos is not
  carried over to videos (#164).
- **Updates from 0.4.0 and 0.5.0.** They refused the update to 0.5.2 ("unknown field
  `arch`"). The update files are again in a form they read, an engine they install is
  taken over, and every release is now checked against the updaters of older
  releases before it ships.
- **Stopping a job.** Cancel asks whether to keep the finished part or discard it;
  Settings can make it always keep or always discard. A video keeps its finished
  frames (frame-by-frame and SeedVR), a photo its finished tiles with the rest left
  as in the original, also in a queue. Kept parts are marked Unfinished: a photo shows
  its finished tiles on hover, and comparing an unfinished video steps through its
  frames against the same frames of the original.
- **De-flicker.** A new engine for every frame-by-frame model: it evens out brightness
  flicker in the original video and the shimmer that upscaling adds in still areas,
  decided from the original so motion, cuts and real light changes pass through. It
  removes more shimmer than before at a fraction of the cost. Still off by default.
- **FlashVSR v1.1 · Labs.** A one-step diffusion video upscaler for Apple silicon Macs
  with 16 GB or more (MLX), AMD ROCm on Linux and NVIDIA CUDA on Linux and Windows with
  12 GB or more VRAM. It works on 37 frames at a time with 8 frames of run-up, splits
  large frames into tiles sized to the available memory, and follows the output resolution
  you choose (up to 4× directly, larger sizes are resized). The weights (6.4 GB,
  Apache-2.0) download on first use. CUDA has not been run on NVIDIA hardware yet.
- **Compare.** Choose which side's audio plays, step frame by frame, and the details of
  each side stay within a fixed height however long the model chain is.
- **Menu bar.** An icon in the menu bar or system tray shows what is running, how many
  files wait and the progress, with Pause and Resume, and a notification for each
  finished file. First-launch setup starts with privacy, then asks about the icon and finish sound; on a Mac the icon
  can be monochrome or in colour (#112).
- **Compare results.** Each side of a comparison lists how it was made: models and
  fixes in order, scale, size, time, device and date (#145).
- **Your own models.** Own checkpoints get a name you can change and their own group
  in the model picker. A .pth, .pt or .ckpt file is confirmed once per file, not per
  job. NERVE and HEART checkpoints load too (#146, #154).
- **Illustration Best.** Best for illustrations now uses ESRGAN ×4 HFA2k, which keeps
  flat colours, white backgrounds, QR codes and fine lines. RealPLKSR HFA2k stays in
  the model library (#122).
- **Heavy video jobs.** Frame interpolation after upscaling needs about half the
  graphics memory. When a frame pair still does not fit, the other models wait in
  system memory meanwhile, so very large videos stay on the GPU; only as a last
  resort does it run on the CPU, and the result says so. Running out of graphics
  memory reads as a plain sentence with what to change.
- **Progress.** The status line names the step that runs (for example Adding colour
  or De-flickering, with a count), downloads share one progress bar, and Saving the result appears only
  when the file is being written. Interpolation can be moved before or after
  upscaling from the plan list.
- **Cache.** Settings show the size of the compiled model caches with Clear cache,
  which asks first;
  unused entries are removed automatically unless you turn that off (#126).
- **Settings from a newer version.** LocalSR keeps the file untouched, runs with
  defaults and says so, and an update to that newer version is no longer blocked
  (#123).
- **GPU engines.** Program files are checked at every start, a reinstall keeps the
  working copy until the new one has started, and linked engine folders are refused
  (#159).
- **Windows installer.** Offers Just me (default, no administrator rights) or Everyone
  on this computer.
- **Debian package.** The CPU edition for Ubuntu 22.04+ and Debian 12+ as a .deb that
  `apt` installs into the applications menu and removes with `apt remove`. It reports new
  versions instead of updating itself, and downloads the CUDA or ROCm engine inside the
  app. The AppImage stays (#165).
- **Fixes.** Comparing videos no longer stutters, stops where an unfinished part ends and
  keeps its position and audio choice when you switch between Slider and Boxes; while
  playing in the Mac app the two sides can still be a few frames apart, and paused or
  stepped frames always match. The live preview of Colour plus upscaling stays in colour. Stopping a large
  photo with "keep the finished part" gives it the time to save instead of restarting the
  engine after a few seconds, and kept parts always appear in Outputs. LocalSR's own
  OpenCV now includes optical flow, which de-flicker and video colour need.
- **Fixes.** The video encoder is always flushed before it closes (#115). Release
  files can be attached to a draft release, and signing needs less disk space (#114).

## [0.5.2-beta] - 2026-11-23

- **Engine manager.** One main download per OS starts LocalSR. After setup, the app
  can recommend and download a GPU engine. Change, remove or import an engine from
  a file in Advanced settings; the bundled engine remains available (#148, #150, #157).
- **Colour.** Colour black-and-white photos with DDColor before upscaling, or with
  Restore (#153).
- **Your own edit models.** Choose GGUF files for a supported edit model family.
  LocalSR checks the model before saving it and leaves your files in place (#152).
- **Model folder.** Choose where downloaded models live and move them safely.
  If the folder is missing, choose it again or return to the default (#151).
- **Stopped videos.** Keep the finished part as a playable video, with audio and
  subtitles cut to match. FFV1-master conversions still discard unfinished files (#147).
- **RTX 50 and CUDA 13.** CUDA now supports RTX 50 cards and needs NVIDIA driver
  580 or newer. GTX 10 and older use DirectML on Windows or CPU on Linux (#149).
- **Windows graphics.** LocalSR recommends a GPU engine for supported graphics cards;
  new DirectML installs select the best available adapter (#150).
- **Downloads and installers.** The download table shows the main file for each OS.
  Offline GPU packages remain available, and the CUDA installer names missing or
  invalid engine parts (#155, #156, #157).
- **Unsupported models.** A checkpoint that cannot be loaded now shows its likely
  architecture and links to the issue for newer architectures (#154).
- **Restore first.** Fix first is now called Restore first and uses the same problems,
  in the same order, as Restore. Upscale starts at 2x; to keep the size, use Restore.
  Settings saved at 1x open as Restore. Video Restore with nothing picked runs only
  De-flicker, Frame rate and Clean up audio.
- **Faces removed.** The Faces option is gone from the problem list; saved settings
  drop it.
- **Mage-Flow edit model.** A fast edit model (MIT licence, 4 steps). On Macs it runs
  on the CPU, about 1.5 minutes at 512 px; on NVIDIA and AMD graphics it uses the GPU.
- **Windows installer.** Installs for your account without administrator rights.
  You can choose the folder, get a Start menu entry and an optional desktop
  shortcut, and start LocalSR from the last page. Uninstalling keeps your downloaded
  models and settings unless you tick the box to remove them.
- **Linux menu entry.** After the first-launch setup, the AppImage offers once to add
  LocalSR to your applications menu. The Help menu removes it again.
- **GPU engines are checked more strictly.** LocalSR only lists and starts engines from
  a verified install, and checks their files at each start. Engine Manager has a
  Verify button for a full check. An engine that fails is marked for reinstall, and
  LocalSR falls back to the built-in engine. Older or interrupted installs need one
  reinstall (#159).
- **Offline engine packages** are now signed with their version, system and
  architecture, and LocalSR refuses older ones or ones for another system (#159).
- Updated Rust and Python dependencies with security fixes.

### Fixes

- **Edit on Windows.** Every edit failed after 10 seconds. The check of the editing
  program got stuck because it inherited the connection between the app and its engine,
  which Windows blocks while the engine waits on it. Programs LocalSR starts, such as
  the editing program and an external FFmpeg, no longer inherit it (#160).
- **Engine exit.** Fixed a deadlock that could freeze the app when the engine exited.
  This also affected 0.5.0.
- **Model folder moves.** Safer handling of links, existing files and interrupted
  moves, including custom edit model paths.
- **Engine fallback.** Failed engines fall back to the bundled engine without endless
  restarts. Interrupted imports can be recovered.

GPU engine downloads on Windows and Linux, and Mage-Flow on NVIDIA and AMD graphics,
have not been tested on real hardware.

## [0.5.0-beta] - 2026-11-21

- **Light theme and colour-blind friendly colours.** Dark, Light or Match System, and
  an Okabe-Ito palette for every colour that carries meaning. Both are in the View menu
  and apply at once, also during a job (#129).
- **First-launch setup.** New installs choose the appearance, automatic update checks,
  the anonymous count and crash reports on one screen. Nothing goes over the network
  before Continue. Existing installs keep their settings and never see it.
- **Update notice.** When a newer version is out, a small notice offers Update, Skip
  This Version and What's New. Installing still waits until jobs have finished (#113).
- **Report a problem.** In the Help menu and in Performance & Diagnostics. It opens a
  prefilled GitHub issue in the browser with redacted diagnostics that you see first;
  the app itself sends nothing.
- **Crash reports.** If LocalSR or its engine quits unexpectedly, a short redacted
  report is kept on your computer, and at the next start LocalSR asks whether to open it
  as a GitHub issue. Nothing is sent automatically. Turn it off in the Help menu.
- **Video: Restore and Fix first.** Videos can be restored at their own size and run
  the fixes before upscaling, like photos (#127). Upscale at 1× now runs no upscaling
  model: the size stays and only the fixes, video options and audio cleanup apply.
- **Video: audio cleanup.** Removes background noise from speech, with DeepFilterNet3 or
  the stronger DPDFNet. The chosen model downloads the first time you use it (#137).
- **Low priority.** Advanced → "Run at low priority" keeps other apps responsive. Jobs
  take longer, on a Mac about twice as long (#128).
- **Downloads.** Up to three models download at once; the rest wait in a queue (#121).
- **File access.** The app reads and writes only the files and folders you chose
  yourself (#117).
- **Smaller things.** Confirm before deleting a recipe, saved recipes look like the
  Quick and Best cards (#124), an optional sound when a job finishes (#125), the
  interpolation unit is named (#118), a link to the custom-model tutorial, and a more
  visible delete border in Dark.
- Dependency updates.

## [0.4.0-beta] - 2026-11-11

0.4.0-beta is the first public release since 0.3.0-beta. It includes the changes
listed under 0.3.1 to 0.3.8 below, which were never published on their own.

### Added

- Compare videos in the same slider or linked boxes as photos, with one synchronised
  transport, a shared timeline and audio from the first slot.

- Finished videos appear in Outputs with their catalog model name, duration, frame rate
  and size; they can be played, revealed, opened and used as input.
- An Interpolate help tip explains the video setting.
- Two start buttons in the status bar: "Only this one" runs the selected picture and a
  second button ("Upscale all N") runs all of them. A button that would start 0 items
  is hidden.
- "Use as input" adds the result on screen to Inputs and selects it.
- Click a result in Outputs to see it in the centre, alone or against its original.
  Picking for Compare moves to a box at the end of the row; Compare opens only from
  "Compare these N", shows its tabs only while it is open and closes below two picks.
- Clear in the Outputs list asks first and hides finished jobs without touching any file.
  Unpick all keeps its old action. Every Outputs group starts open, and the empty tab
  says how to fill it.
- An Edit result's list row shows its file size next to its time and its instruction as
  a tooltip.
- Help tips ("?") on the Advanced controls that had none.
- The model library shows which hardware each model will run on, in its details and on
  every row.
- Before a job starts, LocalSR checks that its files fit on the output's volume and
  keeps 8 GB free on the system volume (1 GB on other volumes). A job that does not
  fit is refused, a write that runs out of space is reported in words, and the queue
  stops once instead of failing every job.
- Try again is offered when the inference engine has stopped too often to restart itself.
- Every dialog takes keyboard focus when it opens, keeps Tab inside, closes with Escape
  and returns focus to the control that opened it.

### Changed

- Other inputs and results can be viewed while a video job runs.
- The External FFmpeg row is restyled, and Faces and HDR choices are kept when switching
  the video engine to SeedVR2 and back.
- The remaining-time estimate is rewritten. An image job's time comes from its steady
  pixel rate and a video's from its steady frame rate, both without model loading or
  the first tile or frame, and none is shown until a rate is measured. The shown time
  counts down by itself, follows a new speed only when it has lasted, and rounds to
  steps that do not flicker. A photo batch has one speed over all lanes, and queued jobs
  are predicted from the typical speed of recent comparable runs.
- The Illustration choice now picks illustration models: Real-ESRGAN Anime 6B for Quick
  and RealPLKSR HFA2k for Best. This replaces the 0.3.7 choice of the photo models, and
  the note about the missing illustration model is gone from the Enhance pane.
- The Single and Batch switch is gone; see the start buttons above.
- The Media pane has Inputs and Outputs tabs with their counts in its header row. The
  centre pane's tabs, file name and view options share one header row, Preview and
  Compare form a segmented switch, and the narrow window's middle page is called Viewer.
- The running picture has its own progress line, a lighter row and a "Running" percentage.
  "Saving…" replaces a full percentage while the result is written, and "Stopping…"
  shows from Cancel until the engine is idle. A single job says Cancel; Cancel queue
  appears only when more than one job is running or waiting.
- While a job runs, the Enhance pane is dimmed with one quiet "Settings locked" line,
  pictures that are not running can be removed, and Refresh keeps working.
- In the library each model sits on one line with Change and arrow buttons and its notes
  on a second line; model names get the full line width.
- FFmpeg and the editing runtime are chosen only through the app's own file dialogs, and
  only programs the app found itself or the user picked there are run.
- On a Mac, editing no longer stops for 2 GiB of swap; it stops only when the edit is
  large for the Mac or the system disk is nearly full.
- Text and layout: library labels that were too faint have more contrast, help tips and
  model links have 24 px targets, long text stays inside its space, the update notice
  sits at the bottom right of the preview, and a cut file name keeps its end in view with
  the full name on hover.

### Fixed

- H.264 and HEVC export no longer fails with "Cannot Encode Media" for low-sample-rate
  audio: the AAC bit rate is one the system encoder accepts.
- With Video format Automatic, an early system HEVC encoder refusal can continue as AV1
  with a note, using at most 256 MiB of temporary space.
- Preparation notices disappear when preparation ends, and the status line shows each
  fact once.
- Clear in Outputs hides only finished jobs; an unrecorded result path is refused before
  any disk access.
- The free-space estimate handles very large videos, temporal models’ target resolution
  and the reserve override.
- On Windows, an update-journal location beneath a file is reported as an error.
- A result is never written over an existing file. The finished file is renamed into its
  final name without replacing anything, a file that appeared at that name during the job
  makes the job fail for that item, and names that differ only by letter case or Unicode
  normalisation count as one. A long source name is shortened so the result name fits
  the file system, and a path Windows cannot open is refused before the job runs.
- Core ML preparation can no longer hang a job. Preparation has one cancellable 120 s
  budget per job; a program that does not finish compiling is remembered and tried again
  after a week or after an app or macOS update, and the job continues on the standard
  path with a note. Model checks, downloads and the GPU preflight are bounded too.
- Intel NPU models are compiled in a separate process, so a compiler that never returns
  cannot freeze the engine.
- Engine processes and their helpers (FFmpeg, the system codec helper, the playback
  converter) are stopped as a whole group when the engine ends or a job fails.
- A damaged queue database is moved aside, the app starts, and the user is told once.
  Settings and recipes are put back when writing them fails.
- A job whose output folder cannot be used fails by itself instead of stopping the queue
  behind it. A relative output folder is refused, and a watch output folder that is the
  watched folder or holds it is refused.
- The engine ignores messages about jobs that have ended or were never dispatched, and a
  job that reports a result the app did not ask for fails and restarts the engine.
- A model download stops when the server goes silent or exceeds its pinned size, and a
  resumed download checks the disk space it still needs.
- Source images: those up to the decompression limit open without a warning and larger
  ones are refused in one sentence before decoding; a PNG that ends early is refused
  instead of filled with black; pipes, devices and sockets are refused; floating-point
  grey TIFFs are accepted and the range used is noted, and floating-point colour TIFFs
  are refused with an explanation. A source tag too long for a JPEG's EXIF block is left
  out and the job says so.
- A tile's output is rounded to the nearest level instead of truncated, and video frames
  without a face run on the general model.
- Compare crops are cut from results above Pillow's pixel limit, such as a 4x upscale of
  a phone photo, and an engine too old for Compare says so instead of leaving every box on
  Loading.
- The command line writes H.264 and HEVC with an FFmpeg found on the computer, as its help
  says. A device the computer does not report is refused, and a saved device that is no
  longer listed runs on the CPU.
- After an interrupted job, only the scratch folder recorded for it is removed, and the
  scratch folders a stopped app left beside outputs are cleaned up.
- Internal: the front end's state module is split, unused scripts and styles are removed,
  and the host's tests moved into their own files.

## [0.3.8-beta] - Unreleased

### Added

- The model plan shows how many compatible models remain in the library and opens
  the library filtered to the current task. Model details identify each author
  beside its source link and link the catalog license name.
- Add fixed-seed property tests for video timing, image colour handling, tiling,
  Compare geometry and signed update validation.
- End-to-end tests of the desktop interface with Playwright in Chromium and WebKit:
  the Inputs, Outputs and Compare tabs, the plan card, Advanced settings, keyboard
  navigation at 1024×700 and 1440×900, and screenshot baselines of nine key screens. A
  new CI job runs the behaviour tests on Linux.
- On the Mac, HEIC image output and MOV video output
  ([#94](https://github.com/HerRei/local-upscale/issues/94)). HEIC joins PNG,
  JPEG, TIFF and WebP under Advanced > Format with the same quality slider as JPEG;
  it keeps the sRGB profile, the safe metadata and transparency. MOV joins MP4 and
  MKV as a container and holds HEVC or Apple ProRes 422, and the video format menu
  lists only the codecs the chosen container holds. macOS writes both with its own
  encoders, so Windows and Linux do not offer them.

### Changed

- Dependency updates.
- The signed release statement of an update now also covers the package size and the
  name, size and digest of every package part and engine part (format 2,
  `statement_v2`). The app checks them before it downloads anything, so a tampered feed
  can no longer make it fetch oversized or extra files. Older apps keep reading the
  unchanged format 1 statement from the same feed.
- Hardened cross-platform CI and test isolation.

### Fixed

- The engine uses UTF-8 for text files on Windows regardless of the system code page.

- Apple ProRes is offered only on Macs that can encode it. Virtual machines and some
  other Macs cannot, and the export used to fail there.
- The Core ML route no longer stores a rejection for a model and size after a
  resource failure (out of memory on the GPU, a full disk, a killed or timed-out
  compile); the next run tries the faster program again, and rejections already
  stored for such a reason are ignored. Real accuracy failures stay stored.
- The in-app updater cleans up after a crash at any step: a killed AppImage swap no
  longer leaves a staged or backup file (or a stale journal temporary), a killed
  engine package install restores the previous engine and removes its half-unpacked
  folder, and the Windows install marker leaves no temporary file.
- Updater crash safety, second round: a crash while the swap journal was rewritten no
  longer leaves a temporary file; removed backups and staged files are made durable
  before the journal that names them goes; a backup that is a link is never renamed
  over the application; clean-up removes only the files an installation itself
  creates. A new engine's files are synced before the old engine is deleted, a
  half-removed old engine is never restored, and an engine moved aside by a killed
  installation is put back at the next start.
- Video export no longer leaves the system encoder's hidden `.sb-` copy beside the
  output; frame interpolation by x2 or x4 keeps every source frame's slot, so the
  last frame is held and the output is exactly as long as the source; HDR with ProRes
  names the real rule (ProRes is SDR) instead of a container error; a whole-frame
  Core ML program for a large video is only compiled with enough free disk space,
  otherwise the frame runs in tiles.

## [0.3.7-beta] - Unreleased

### Added

- Optional frame interpolation for frame-by-frame video jobs
  ([#98](https://github.com/HerRei/local-upscale/issues/98)). Under Advanced > Video,
  choose 2×, 4×, 60 fps or 120 fps; Original remains the default. RIFE 4.26
  downloads on first use (about 25 MB). Interpolation after upscaling avoids
  upscaling the extra frames; before upscaling works at the smaller source size
  but upscales more frames. The clip keeps its duration and compatible audio.
  Scene cuts (SSIM below 0.2) hold the previous frame instead of blending, and
  repeated runs of up to two frames are bridged so animation on twos moves
  evenly. This Labs feature does not yet support SeedVR2 or HDR preservation;
  DirectML and OpenVINO devices interpolate on the CPU; NVIDIA CUDA uses FP16.
- Compare saved image results in a separate Compare tab: the left pane gets
  Inputs and Outputs tabs; pick up to four originals or outputs from the Outputs list, use a slider for two versions of
  the same image or linked boxes for several images, and zoom into full-resolution
  details.
- **Try others…** under **Change…** in the library: queues 2 to 4 installed
  models that keep the shown scale, fix, and Faces settings for the same image,
  giving each output the model name slug and showing estimated run times when
  models have been measured.
- **Cancel runs for this image** in the queue footer next to Cancel Queue,
  cancelling queued runs for the active image and signalling its current run
  without cancelling the rest of the queue.
- Run up to three fixes in one pass
  ([#90](https://github.com/HerRei/local-upscale/issues/90)): Noise, JPEG and
  Blur chips under **Fix first** toggle independently and run in order before the
  upscaler or Restore model. Each fix row in the Model plan has its own
  **Change…** to choose its model and **Move earlier** / **Move later** to adjust
  order.
- Photo batch processing on Apple Silicon Macs: queued photos sharing the same
  recipe (SPAN, Real-ESRGAN or FBCNN on the Neural Engine route without fixes or
  Faces, up to 64 photos) run through shared batch lanes with two Neural Engine
  runners and, on AC power, two Core ML GPU runners with parallel saving,
  about 1.9–2.8× faster than one photo at a time on an M1 Pro.
- In-app updates on Windows and Linux: the update switches (check automatically,
  turn updates off) now work there too, as on macOS.
  Updates download engine packages only when the engine changes; Linux AppImages
  swap atomically with journalled rollback and split parts for downloads over
  2 GB, and Windows keeps the installed engine when it is
  unchanged. Upgrading from 0.3.3–0.3.6 requires a one-time manual install.

### Changed

- Dependency updates.
- Illustration presets: Quick uses SPAN NomosUni and Best uses RealPLKSR
  NomosWebPhoto; HFA2k is moved to Labs only because it softens fine tones,
  darkens paper, and washes out color on manga and comic scans
  ([#97](https://github.com/HerRei/local-upscale/issues/97)).
- Status dot and memory meter: the idle status dot is now a calm grey instead of
  pulsing green, turning terracotta without a pulse while a job runs; the memory
  meter under Advanced is grey.
- The first-launch welcome notice is shorter, stating that files stay on this
  computer and models download once without touring the window.
- The Hardware menu groups GPU routes: a graphics card available through
  multiple backends (such as DirectML and OpenVINO) appears once with its routes
  listed beneath it, removing trademark marks and iGPU/dGPU tags, and uses full
  row width for long names. Routes are grouped only when the card pairing is
  certain.
- Hardware route notes from the engine (such as running on the CPU or slower GPU
  fallbacks) persist on their own line in the status bar for the entire job, and
  the bar expands to hold them.
- When running CPU-only on a computer with an available GPU or NPU, the idle
  status line displays hints with links or system package names (`intel-opencl-icd`,
  NPU compiler) instead of showing them under Advanced.

### Fixed

- Grey manga and photo scans upscaled with a color tint: grey sources
  (grayscale, 1-bit, 16-bit grey, or neutral RGB) now retain only their luma
  across all three channels, eliminating warm and chroma casts introduced by
  upscaling models ([#97](https://github.com/HerRei/local-upscale/issues/97)).
- 16-bit grey PNG and TIFF scans (modes I;16 and I) were clipped to 8-bit values
  at 255, turning all light greys white; they are now properly scaled across the
  full 8-bit range.
- Embedded grey color profiles (Dot Gain, Gray Gamma) and CMYK profiles were
  ignored and left untagged because profile conversion failed; they now convert
  to sRGB and retain the sRGB profile.
- Core ML FP16 stability: RealPLKSR gate tiles with low detail (< 4/255 standard
  deviation, such as blank margins) are marked inconclusive and run on PyTorch
  rather than accepting an untested FP16 program that fails on manga and comic
  detail.
- An unstable optional fix before an upscaler no longer halts the job: the fix is
  skipped with a note naming the problem and model, and processing continues
  with the previous image.
- The failure notice panel now stays visible next to Hardware in Advanced after
  an engine restart, and includes a "Use the CPU" button when caused by GPU or
  NPU driver errors.
- Clicking "Use the CPU" moves keyboard focus to the Hardware menu instead of
  dropping focus to the page body.
- Reordering fixes in the Model plan no longer resets custom model selections,
  scale, or halo overlap.
- Settings migration: switching back from Edit preserves the Restore task and
  models previously configured.
- In batch processing, batch failures and on-screen progress stay pinned to the
  photo being displayed; off-screen photos update their own queue rows without
  interfering with the active view.

## [0.3.6-beta] - Unreleased

### Added

- Intel NPUs ("Intel AI Boost" in Core Ultra processors) as a device under Advanced >
  Hardware, on Linux and Windows. The NPU runs SPAN (Quick), the Real-ESRGAN models, FBCNN
  (the JPEG fix) and NAFNet (the noise and blur fixes), 2-9 times as fast as the CPU and
  about twice as fast as the same processor's graphics on a Core Ultra 200; with the NPU
  selected, other models run on the CPU, and the app says so. The first time a model runs on the NPU at a tile size, LocalSR compiles it, which can
  take a minute, and keeps the result (up to 2 GB). The NPU computes in FP16, so LocalSR
  checks once that its result stays close to the CPU's.
  - Linux needs Intel's NPU driver with its compiler (the `intel-driver-compiler-npu`
    package from Intel's NPU driver releases; Fedora's driver package has no compiler).
    Where the compiler is missing, Advanced says so instead of offering the NPU.
  - Windows: Intel's NPU driver brings the compiler. Not yet tested on a Windows computer
    with an NPU.
  - AMD NPUs (Ryzen AI) are not supported yet.
- The model library names the accelerator a model can use on this computer: the Neural
  Engine on a Mac, or an Intel NPU.

### Changed

- The Linux CPU download uses ONNX Runtime 1.31.1, the first line that finds NPUs on Linux.

### Fixed

- A graphics or NPU driver that crashed LocalSR while it listed OpenVINO devices crashed it
  again on every start. The next start now goes on without OpenVINO devices.

## [0.3.5-beta] - Unreleased

### Added

- You can choose the model for **Fix first**
  ([#90](https://github.com/HerRei/local-upscale/issues/90)). Every step in the Model plan
  has its own **Change…**: on the fix step it opens the library with only the models for
  that problem, and **Use for Noise · Best** (or Quick) keeps that choice for the problem
  and preset, in Upscale and in Restore. **Back to the default** in the library forgets
  it. Steps now say **Fix noise**, **Fix JPEG** or **Fix blur**, and a chosen model is
  marked **Your pick**. The blur fix says before the job that it can add artifacts to
  sharp pictures and line art. Several fixes in one pass are not in this release.

### Fixed

- On a Mac, Command-W and the window's close button quit LocalSR, even with a queue of
  images. They now only close the window, as in other Mac apps: the queue keeps running,
  and the Dock icon, **Window > LocalSR** or opening a file brings it back. Quit ends the
  app.
- Turning **Safe memory mode** off did not give image jobs more GPU memory; only video
  jobs used the setting for the memory limit. Now both do.
- A fix before upscaling ran with the overlap between tiles that the upscaler needs, which
  can be smaller than the fix model's own (NAFNet needs 32 pixels). It now uses at least
  its own.
- Memory: LocalSR kept every upscaler used since it started in memory, and a fix model
  loaded on top of them. Now only the models of the current job stay, and a fix runs
  alone.
- Choosing an upscaler in the library turned **Faces** off while the chip stayed on. It
  now stays on when the new model has a face companion.
- In Restore, choosing another problem kept a model picked by hand even when it does not
  fix that problem.
- A recipe saved before the Fix first chips existed now lights up the chip for its fix.
- A fix before upscaling that its model cannot process no longer stops the whole job
  ([#95](https://github.com/HerRei/local-upscale/issues/95)). NAFNet's deblur, which
  **Blur** under Fix first uses, runs away on line art, screentone, QR codes and already
  sharp pictures. LocalSR never keeps that damaged result, and it used to end the job with
  "Could not finish". Now the image is upscaled without that fix, and the finished job
  says that the fix was skipped.
- Two images with the same file name from different folders, started one after the other
  into the same output folder, got the same output name, and the second result replaced
  the first. Output names now also avoid those of jobs still waiting or running.
- The Finder action "Enhance with LocalSR": Cancel no longer starts processing, and the
  Quick and Best choices now take effect (they were ignored).
- Quitting LocalSR during a job no longer leaves a hidden `.localsr-job-...` folder with
  partial files in the output folder.
- A model that a waiting job still needs can no longer be removed.
- A model download that was cut off just before its check no longer fails the next
  attempt: a complete file is checked first, and a damaged one is downloaded again.
- A late error inside the window no longer replaces the whole interface with the
  "LocalSR could not open" screen.
- In the video comparison, pausing the enhanced video from outside (for example with the
  keyboard's media keys) or a stall while buffering now pauses the original too.
- `localsr watch` tries a file that failed again only after the file changes, instead of
  on every poll.

## [0.3.4-beta] - Unreleased

### Added

- Two DAT2 models in the model library, both by Philip Hofmann under CC BY 4.0:
  **DAT2 ×4 BHI Real** for lettering and buildings, and **DAT2 ×4 RealWebPhoto v4** for
  noisy photos. On an M1 Pro they take about ten times as long as Best (around 73 seconds
  per input megapixel); on a CPU the gap is smaller. No preset picks them on its own;
  choose one in the library, or pin it to Best. For them, keep the tile size at 256 where
  memory allows: with smaller tiles their tile borders differ more from a whole-image run. Their licences and training
  data are listed in [docs/model-licenses.md](docs/model-licenses.md).

### Fixed

- A model chosen in the library now uses the overlap between tiles it needs, as the
  presets already did. Before, it kept the previous model's overlap.

## [0.3.3-beta] - Unreleased

### Added

- Two switches next to Check for Updates… in the LocalSR menu: **Check for Updates at
  Launch** and **Send Anonymous Update Count**. The first
  stops the check LocalSR makes when it starts; Check for Updates… still works when you
  ask. The second stops the anonymous count (app version, platform and channel) sent after
  a check. Both are on by default, as before, are also in the Software Update dialog, and
  can change while LocalSR is working. They appear in builds that check for updates
  themselves, which for now is the Mac download.

### Fixed

- A settings change that arrives late can no longer turn the anonymous count back on after
  you turned it off: the two switches are saved on their own, one write at a time.

## [0.3.2-beta] - Unreleased

### Added

- Integrated graphics. On Windows, the DirectML download can use built-in graphics too
  (Intel UHD, Iris Xe and Arc, AMD Radeon). That has not run on real hardware yet, which
  is why every GPU first has to pass the check below. Intel graphics also appear as
  "(OpenVINO)" devices in the Windows DirectML and the Linux CPU downloads, through
  Intel's own runtime; on an Intel Arrow Lake GPU under Linux, six models matched the
  CPU within 1/255 per pixel value (88 to 95 dB).
- A check before LocalSR trusts a GPU. The first time a model runs on a DirectML or
  OpenVINO device, LocalSR compares the GPU's result with the CPU's on a detailed test
  image and on the real picture, and uses the GPU only when they match. If they do not,
  it tries safer settings, and when none matches it says so and asks you to use the
  CPU. The result is remembered per model, tile size, device and driver; a new tile size
  or a driver update brings the check back, and where LocalSR cannot identify the driver
  it checks again whenever it loads the model.
- When a download cannot use this computer's GPU, the hardware settings name the one
  that can (or, on Linux, the Intel driver that is missing).

### Changed

- DirectML and OpenVINO always run in full precision (FP32); the precision setting shows
  that and cannot be changed there.
- LocalSR reads how much memory Windows grants to each graphics adapter and treats
  built-in graphics as such, including AMD chips with a large reserved memory.
- If the graphics driver resets the GPU during a job, that job stops with an
  explanation, and the engine restarts with a fresh device before the next one.
- Before a GPU's first use, LocalSR runs a tiny model on it in a separate process, so a
  graphics driver that crashes cannot take the engine down with it. If that process
  crashes in the driver, as Intel's OpenVINO did with a 2020 driver on a UHD 620, or the
  engine later crashes inside a GPU call, LocalSR does not use that GPU and says so. It
  tries again after the next LocalSR update, or after a driver update where it can tell
  the driver apart.
- On Linux the engine uses the computer's C++ runtime when it is newer than the one it
  brings along, so drivers built for newer systems, such as Intel's, load inside the
  AppImage.
- The status line shows long messages on two lines, with the full text on hover.

### Fixed

- Built-in AMD graphics under ROCm on Linux were limited to their small reserved memory.
- The Interface text menu in the advanced settings showed no value.
- Symbols that minimal Linux systems drew as empty boxes (the plus to add media, zoom in,
  the Advanced arrow).

## [0.3.1-beta] - Unreleased

### Changed

- The Linux AppImages are now built on Ubuntu 22.04, so they run on Ubuntu 22.04
  and on other distributions with glibc 2.35 or newer; v0.3.0-beta needed glibc
  2.39 (Ubuntu 24.04). Before release, every AppImage is checked the way the
  AppImage catalog checks it: no file in it may need a newer glibc than 2.35, and
  it must open its window without a network connection.
- The ROCm and CUDA AppImages are about a third smaller: they no longer carry a
  second copy of the engine's libraries. On a Radeon RX 9060 XT, the engine
  inside the ROCm AppImage passed the checks for images, video with audio, and
  cancelling and recovering.
- On a Mac, Homebrew installs LocalSR: `brew install --cask herrei/tap/localsr`.
- The advanced settings explain Tile, Halo and Precision, and the Photo and
  Illustration buttons say which kind of model they pick, right where you set them.
- Dependency updates, among them Tauri 2.12.

### Fixed

- Building the app from source works again: after a dependency update the Rust
  half of the file dialog plugin was one version behind its JavaScript half, and
  Tauri refuses to build with mismatched halves.
- The Windows installers build again: MSYS2 renamed its zlib DLL to
  `libz-1.dll`, which the check of the media runtime's DLLs did not accept yet.

## [0.3.0-beta] - 2026-10-24

The Neural Engine, and videos twice as fast.

### Added

- On Apple Silicon, Quick photo (SPAN), Real-ESRGAN and JPEG cleanup (FBCNN) run on
  the Neural Engine, and Best photo (RealPLKSR) runs on the GPU through Core ML,
  for images and videos alike. On a MacBook Pro M1 Pro that is two to three times
  as fast per tile with a fraction of the energy. The first job with each model
  and tile size prepares it once; the app then checks the first tile against the
  usual result and keeps the GPU path whenever Core ML does not match or is
  slower. Hardware lists the Neural Engine as its own entry, the default on Macs
  that support it; Apple GPU (Metal) keeps everything on the GPU. Before a job, the
  status bar names the unit the selected model will use.
- Videos upscale about twice as fast on the Neural Engine: Quick runs each frame in
  one call instead of tiles, and decoding, upscaling and encoding overlap.
- A new _Automatic_ video format, now the default, hands frames straight to the
  Mac's hardware HEVC encoder while the next ones are upscaled, and uses AV1
  elsewhere. A 15-second iPhone clip at 4× took 2 minutes instead of 5 on an
  M1 Pro.
- Videos play in the preview before they are upscaled, with the same controls as a
  finished comparison.

### Fixed

- The zoom controls beside the video playback bar no longer disappear and leave a
  gap when the pointer leaves the video.

## [0.2.2-beta] - 2026-10-23

Videos compared the way photos are.

### Changed

- A finished video is compared like a photo: it sits on the same canvas, the
  divider stops at the edges of the frame, and the zoom controls (now with
  1:1) appear while the pointer is over it. Fit to Window and Actual Pixels in
  the View menu work for videos too. Playback controls sit below the frame in
  the same style: play and pause, a thin scrubber, and the speed, which cycles
  through 0.5×, 1×, 1.5× and 2×. Space plays and pauses.

### Fixed

- Videos whose track carries a rotation (display matrix) no longer stop the
  engine when it runs with PyAV 19 or later.

## [0.2.1-beta] - 2026-10-22

Comparison controls that stay out of the way.

### Changed

- The comparison divider stays where it is on screen while you zoom and pan,
  with the same line and handle at every zoom; both images move under it, so a
  deep zoom still shows before and after side by side. Fit keeps the divider
  where you put it.
- The Original and Enhanced labels above the preview are now a quiet switch:
  **Original · Split · Enhanced** shows the whole original, the divider, or the
  whole result, and stays on your choice until the next result, which starts in
  Split. The same three views are in the View menu. Hold M to peek at the
  original from any view. Works for images and videos.
- The zoom controls moved to the bottom right of the image and appear while
  the pointer is over it, so nothing covers the picture otherwise.

## [0.2.0-beta] - 2026-10-22

A redesigned window for people opening LocalSR for the first time.

### Changed

- One way to download. The button that starts work also fetches the model it
  needs and says so ("Download 4 MB, then upscale"); while it downloads it
  cancels. The per-model download buttons, the first-run download notice and
  the separate license box with its own download button are gone; a model's
  license is a one-line credit with source and terms links.
- Plain choices. Quick and Best are described by their result instead of by
  model name, and each card names the download that preset still needs (fix
  stage included). Upscale, Restore and Edit form one switch with a single
  caption. Upscale handles videos too; the separate Upscale Video task is gone.
  Ready models carry no label.
- No top bar. On wide windows the pane headings form the title row and the
  window buttons sit beside Media; narrow windows keep a slim bar to switch
  panes. Models opens from View › Models… (⇧⌘M) and the Change… link,
  Performance and Diagnostics from the View menu, and Check for Updates… from
  the LocalSR menu (Help on Windows and Linux).
- A quieter look. IBM Plex Sans ships with the app, so every platform shows the
  same typeface. Corners are square (2 px for controls, 4 px for panels),
  panels are neutral grey, native controls ignore the system accent colour, and
  colour appears only on the button that starts work and its progress, in the
  terracotta of the logo. Section labels are title case, and nothing is smaller
  than 10 px. The Software Update and Performance dialogs follow the same type
  sizes.
- Comparisons put the original on the left and the result on the right, for
  images and video, matching their labels.
- The media list adds files with a + button, shows Single/Batch only when there
  are two or more items, and reveals remove buttons on hover. A one-line
  summary of the next job (size, scale, hardware) sits beside Start. With one
  item, or in Edit, the button names the task instead of counting items.

### Fixed

- New installations start on the GPU (Apple silicon, CUDA or ROCm). The default
  was the CPU, so a first upscale on a Mac ran several times slower than it
  needed to until Hardware was changed under Advanced.
- Choosing Best no longer shows two download buttons for the same file with two
  different sizes (one counted 1,000,000 bytes per MB, the other 1,048,576).
- The first window fits the screen's work area. On a 1366 × 768 laptop or a
  1280 × 800 display the bottom bar with the start button sat under the taskbar.
- Edit no longer offers a download when the edit cannot run on this computer.
- Linux CUDA and ROCm AppImages build again: the source collector mistook files
  Chrome keeps under /opt on the build runner for bundled libraries.
- Three tests that failed only on Windows (executable bit, FFmpeg stand-in,
  tiny-frame AV1 encode) now pass there, and the packaged-worker acceptance run
  builds its video from royalty-free codecs.

## [0.1.7-beta] - 2026-10-21

### Fixed

- Large upscales appear in the comparison view after saving. A 12 MP photo
  enlarged 4× produces a 195 MP image, which Pillow used to reject as too large
  when reopening it for a preview. Completed exports now use a separate decoder
  when needed and return a preview of at most 2048 pixels on the longest side.
  The saved image keeps its full resolution.
- Duplicate requests for the same result reuse its preview. Replacing the file
  refreshes the preview automatically.

### Changed

- Rewrote the README in plain language, with a real before-and-after example
  and a new screenshot of the model library.

## [0.1.6-beta] - 2026-10-08

### Added

- More photo formats: HEIC/HEIF (including Fujifilm and Canon .hif) and JPEG XL
  on macOS, decoded by the system; AVIF, JPEG 2000 and GIF everywhere; and camera
  RAW beyond DNG (Canon CR2/CR3, Nikon NEF, Sony ARW, Fujifilm RAF, Olympus ORF,
  Panasonic RW2, Pentax PEF and more) through LibRaw. No new codec is shipped:
  HEVC stays with Apple's licensed decoder, and the rest use decoders already in
  the app.

### Fixed

- Edit runs on 16 GB Macs. The memory guard read only free plus inactive pages
  and kept a 4 GiB reserve, so it refused FLUX.2 klein 4B on a 16 GB M1 Pro that
  macOS reported as 71% free, and its supervisor would have stopped the edit
  as soon as that figure dipped. It now uses macOS's own free level, a 2 GiB
  reserve on Macs, and the editor's physical footprint. Measured: about two
  minutes per 512 px edit, 2.6 GiB footprint, no swap.
- Editing error messages no longer call FLUX.2 klein bundles "Qwen".
- The live memory guard no longer stops an edit at the first "warning"
  pressure sample: macOS raises it routinely while a model loads (measured at
  34% free with no swap). On Macs it now stops on critical pressure, more than
  2 GiB of new swap, or warning pressure lasting 30 s while swapping, and the
  error says which.
- A newer app installed from the disk image over one that had updated itself
  kept running the engine that update had installed, so 0.1.6 ran the 0.1.5
  engine. The host now uses an installed engine only when it was built for it.

### Changed

- Edit shows its phase (reading the photo, reading your instruction, step k of
  n, finishing the image) with a moving progress bar on the canvas and the
  status bar, instead of "0 of 4 steps" for most of the edit.
- A Mac starts Edit with the best bundle that stays within 35% of its memory:
  FLUX.2 klein Q4_0 on 16 GB, Q8_0 on 24–32 GB, Qwen from 36 GB.

## [0.1.5-beta] - 2026-10-08

### Changed

- The macOS disk image opens as a drag-to-Applications window: LocalSR on the
  left, the Applications shortcut on the right and an arrow between them, with
  the LocalSR icon as the volume icon. Built with dmgbuild
  (`scripts/make_macos_dmg.py`).

### Fixed

- The terracotta pixel in the app icon and the in-app tile logo is centred
  between its crop marks; it sat right of and below the middle.

## [0.1.4-beta] - 2026-10-04

### Added

- **Edit**, a third task beside Upscale and Restore: describe a change and a
  local diffusion editor writes it as a new PNG next to the original. It runs
  a pinned stable-diffusion.cpp build on Metal in a separate process that a
  memory supervisor stops before the Mac starts to swap. Experimental: no real
  edit has been validated on the 16 GB development Mac yet.
- An "Edit with a prompt" group in the model library with Qwen Image Edit 2511
  (six sizes, 24 GB Macs and up) and FLUX.2 klein 4B (two sizes, for 16 GB
  Macs), all Apache-2.0. Each bundle shows what it needs and whether it fits;
  every file is pinned to an upstream revision and SHA-256.

## [0.1.3-beta] - 2026-09-17

### Added

- A user guide on the website, opened from Help → LocalSR User Guide and the app
  menu.
- A one-time welcome on first launch that links the guide, discloses the
  anonymous update-check count and says where to turn it off.

### Changed

- The app is called LocalSR instead of LocalSR Next Preview. The bundle
  identifier, data folders and update channel are unchanged; the Finder Quick
  Action and Nautilus script are renamed to "Enhance with LocalSR" and the old
  ones are removed when integrations are installed or uninstalled.
- The macOS bundle declares macOS 14 as its minimum, matching its PyTorch
  libraries (it said macOS 12).

### Fixed

- Open and Reveal acted on the last result written instead of the selected
  item's result.
- The comparison handle followed the image's centre and zoom; it now stays in
  the middle of the preview frame at a constant size.

## [0.1.2-beta] - 2026-09-16

### Added

- macOS opens and exports H.264, HEVC and AAC through the codecs that ship with
  the system. A small helper (`localsr-media`, built on AVFoundation) decodes phone
  and camera videos into LocalSR's lossless intermediate and writes H.264/HEVC
  exports, including 10-bit HLG/PQ HEVC, so no FFmpeg is needed for them.
  LocalSR's own media runtime is unchanged and still contains no patent-licensed
  code.
- An FFmpeg found on this computer (Homebrew, winget or the distribution package)
  is used automatically; selecting one is only needed to pick a different build.
- The FFmpeg notice shows the install command for the actual distribution (apt,
  dnf with the RPM Fusion note, pacman, zypper, apk, Homebrew, winget) and can run
  it in a terminal window.

### Fixed

- macOS: opening a file with LocalSR while the app was not running crashed at
  launch, because the open-file event arrived before the app state existed.

## [0.1.1-beta] - 2026-09-15

The first public beta, for Apple Silicon Macs. Everything below is relative to
0.0.12-alpha.

### Added

- A model library in place of the model dropdowns. Quick and Best stay selected,
  Content (Photo or Illustration) and Fix-first chips (Noise, JPEG artifacts, Blur,
  Faces) resolve the plan, and a plan card names every stage with its license, size
  and hardware fit. The library sheet groups verified models by purpose, shows
  provenance, pins a model to a preset and manages installed files (ADR 0007).
- Four more verified models: Real-ESRGAN ×4 and ×4 Anime 6B, SwinIR-M ×4 and
  SCUNet. NomosWebPhoto and HFA2k download under Philip Hofmann's CC BY 4.0
  terms with attribution and source links.
- Legacy video import: AVI/DivX, MPEG/VOB, transport streams, WMV/ASF, FLV, 3GP and
  OGV. Tagged interlacing is deinterlaced, non-square pixels are normalised, legacy
  soundtracks are converted for MP4, and comparison copies are prepared with
  progress and cancellation.
- An FFmpeg notice when a video needs a codec LocalSR does not ship (H.264, HEVC
  and similar), with the platform's install command and a picker for the
  installed program.
- Signed, notarized macOS builds with in-app updates: minisign-verified downloads,
  separate engine payloads, profile backups before installation and recovery of
  unreadable settings.
- Separate CPU and GPU benchmarks (workload v2.1) that render the model's real
  tiles.
- Folder jobs save together in `LocalSR Results`; current-job, next-job and
  whole-queue estimates distinguish measured from unmeasured work.
- The crop-mark logo, app icon and a drop-well empty state; an update notice at
  launch.

### Changed

- Every binary ships only royalty-free or patent-expired media formats from an
  allowlisted LGPL FFmpeg build (AV1, VP9, FFV1, Opus, FLAC and more). AV1 is the
  default export, playback copies are VP9 WebM and converted audio is Opus.
  H.264/HEVC import and export use an FFmpeg the user installs and selects;
  LocalSR never bundles or downloads it.
- Release builds fail on GPL, nonfree or patent-licensed codecs, on unlisted
  GStreamer plugins in AppImages and on NVIDIA libraries without a redistribution
  basis. The corresponding-source bundle is generated from each binary's inventory.
- Catalog schema 2 separates checkpoint rights from Labs status; Quick and Best
  never choose a checkpoint with unresolved rights. The Denoise task is now
  called Restore.
- Live tiles follow the model's tile geometry, including partial edges, stage
  changes and switching to an already-running image; benchmarks use the same
  geometry.
- Completed comparisons stay responsive while another job runs, and video
  comparisons keep their result when switching between items.
- The Windows DirectML engine moves from `torch-directml` (Torch 2.4.1) to ONNX
  Runtime DirectML 1.24.4 on Torch 2.13 (source only; no package yet).
- The `localsr` command without a subcommand launches the installed desktop app.

### Fixed

- Cancellation recovers a stalled worker, and unstable NAFNet or SPAN output is
  rejected before an export is committed.
- The benchmark no longer emits non-finite JSON when only one repetition fits the
  time budget.
- macOS update archives are written without AppleDouble entries; the 0.1.0
  archive could not be unpacked by the updater.
- Video decoders flush before early exit, which removed a native shutdown deadlock.

### Removed

- The Slint front end and its installer, the Qt Widgets client, the alpha
  cross-build machinery and the one-off diagnostic workflows.

## [0.1.0-beta] - 2026-09-15

The first macOS beta build, given to a few testers. Superseded the same day by
0.1.1-beta, which adds the FFmpeg notice and the macOS release script.

## [0.0.13-alpha] - 2026-09-14

- Intel XPU runtime bundling and device selection updates for Linux/Windows.
- Streamlined noninteractive automation CLI with deferred heavy module imports and sub-second `--help` response.
- Windows CI test reliability hardening for subprocess execution timeouts.
- Robust Linux AppImage packaging using system gzip repacking and unsquashfs payload extraction for smoke tests on AMD ROCm.
- Prioritized Windows-first release matrix ordering across CUDA, CPU, and DirectML targets.
- Retain all 8 cross-platform backend variants across macOS (Apple Silicon MPS), Windows (CUDA, CPU, DirectML), and Linux (AMD-ROCm, CPU, CUDA, Intel-XPU).

## [0.0.12-alpha] - 2026-09-06

- Separate image-job execution and progress reporting; release previews and temporary outputs on failures.
- Split desktop queue, preview, and advanced settings components and fix late listener cleanup on close.
- Add gradual Python type checking and a complete local validation command.
- Correct video timing/orientation, standard-video readiness labels, and visual benchmark rendering.
- Flush video decoders before early exit to prevent native shutdown deadlocks on Intel macOS.
- Preserve all eight Tauri backend variants with a generated release matrix and per-backend validation.
- Deliver Windows CUDA through the installer plus verified external engine payloads.
- Reuse locked dependency wheelhouses and persist platform build caches.
- Include dynamically loaded Intel SYCL/UR adapters and device libraries in XPU packages, and verify their installed inventory before publication.
- This remains a testing alpha: Windows is unsigned and the Mac ARM cross-build has static validation only.

## [0.0.11-alpha] - 2026-09-03

### Added

- Added reproducible local benchmarking, synchronized video comparison playback, bounded live
  processed-frame previews, staged restoration recipes, face fidelity control, native 2× model
  support, and noninteractive CLI/watch-folder automation to the Tauri/Python architecture.
- Added early cross-platform release preflights, serialized Mac-mini builds, validated
  cross-attempt matrix selection, and safe partial-draft release resumption.

### Changed

- Migrated the active testing-only cross alpha and every active version surface to
  `v0.0.11-alpha`; the former `v0.0.10-alpha` release and notes remain immutable history.
- Failed release builds retain bounded non-secret evidence for approximately 48 hours, while
  successful verified staging and all certificate material are removed immediately.

### Security

- Restricted artifact upload calls to the canonical `linux`, `windows`, and `macos` wire values,
  added workflow-wide semantic validation and pinned `actionlint`, and isolated the one-release
  Torch/torchvision cross-build pair from Dependabot updates.

## [0.0.10-alpha] - 2026-09-02

### Added

- Completed the additive Tauri/Svelte/Rust desktop parity pass while retaining the isolated Python
  inference worker and the independently buildable legacy Slint host.
- Added one durable mixed image/video FIFO queue with per-item task, model, recipe, output, and
  hardware settings; video remains clearly Labs / Experimental.
- Added user recipes, live performance diagnostics, native menus and shortcuts, file launch
  arguments, notifications, and explicit Finder/Explorer/Nautilus/KDE integrations.
- Added a compact signed-release pipeline for one DMG, one NSIS installer, and one AppImage. It
  requires real installed-package worker smoke tests and embeds signing/native-architecture evidence
  in one release index, leaving only five user-facing assets.
- Made the existing real empty-cache Quick/Best download and inference acceptance test a mandatory
  gate for the signed Tauri release, with its evidence embedded in the compact release index.
- Added a one-release Mac-mini Intel→ARM64 cross-build exception for v0.0.10-alpha. Its ad-hoc
  macOS seal, unsigned Windows installer, static-only ARM package check, and PyTorch 2.2.2 security
  debt are explicit in release metadata and cannot be reused by a later version or beta.

### Fixed

- Restored fit-to-window behavior for both small and large images, centered 1:1 zoom, dynamic zoom
  bounds, pointer-centered panning, and a stable keyboard-accessible comparison divider.
- Restored progressive completed-tile previews and ETA while bounding/coalescing updates across the
  Python worker, Rust event bridge, and Svelte renderer so inference cannot flood the UI.
- Removed the macOS beachball at job start: the native UI no longer synchronously hashes roughly
  7 GB of installed models. Full checkpoint integrity validation still happens in the isolated
  worker before risky model deserialization and is cached safely after verification.
- Made mode/task transitions non-destructive, disabled photo tasks for video (and vice versa), made
  Advanced settings scrollable, enlarged hard-to-read text, and replaced the meaningless empty-state
  glyph with a recognizable media illustration.

### Security

- Temporal video requests now bind the selected catalog model ID to its exact expected bundle path
  and verify every SeedVR2 file before the worker initializes the engine.
- The normal Tauri release jobs fail closed without Developer ID/notarization and timestamped
  Authenticode credentials and require native ARM64 PyTorch 2.13. The exact v0.0.10-alpha tag is
  excluded and handled by the separately bounded, explicitly unsigned cross-alpha workflow.
- Required `pip check`, PyTorch 2.13, and Diffusers 0.38 runtime assertions on every signed Tauri
  release platform so legacy vulnerable dependency resolutions cannot enter 0.0.10 artifacts.

## [0.0.9-alpha] - 2026-08-29

### Security

- Blocked unverified pickle and TorchScript checkpoints by default. Curated `.pth` models must
  match their catalog SHA-256 before Spandrel sees them; custom `.pth`, `.pt`, and `.ckpt` files
  require an explicit trusted-code override, while `.safetensors` remains available normally.
- Converted SeedVR2's two bundled text-conditioning tensors from pickle `.pt` files to validated
  Safetensors, removing a remaining `torch.load` path from normal Labs video execution.
- Replaced size-only installed-model checks with cached SHA-256 verification for image and SeedVR2
  model files, including same-size tamper detection.
- Replaced the plaintext LAN bearer token used for release-artifact transfer with timestamped,
  nonce-bound HMAC authentication and replay rejection; rotated the upload secret.
- Pinned `actions/checkout` to its verified full commit, disabled credential persistence, and
  limited release write permission to the publishing job. Future Apple signing/notarization
  credentials are exposed only to the dedicated signing step, not dependency installation or the
  rest of the macOS build.
- Made the Windows portable installer require and verify the archive's release checksum before it
  removes or installs anything; removed shell execution from the Python source installer.
- Updated maintained Linux and Windows CPU/CUDA/XPU/ROCm builds to PyTorch 2.13.0 and modern
  platforms' Labs dependency to Diffusers 0.38.x.

### Changed

- Synchronized app, bundle, installer, documentation, tag, and release metadata at 0.0.9-alpha.
- Consolidated the release from 46 assets to 18 without removing a backend: two verified
  auto-selecting installers, standard `SHA256SUMS`, one schema-v2 release index, and the minimum
  required archive/part files. Provenance, architecture reports, and beta readiness are embedded in
  the index instead of repeated as separate downloads.
- Expanded the beta gate register to state the legacy Windows DirectML runtime and unavailable
  repository security controls explicitly, without deciding their product-policy outcomes.

## [0.0.8-alpha] - 2026-08-29

### Added

- A version-synchronized, CI-validated beta-readiness register that keeps credential, licensing,
  platform, physical-test, public-access, and Labs gates explicitly open until they are resolved.
- A reusable acceptance-record template for artifact digest, hardware, OS/driver, diagnostics, real
  media, resource-pressure, and thermal results.
- The beta-readiness snapshot as a release asset and a reference in the release index.

### Changed

- Bounded Windows CI scratch removal and moved it to a short-path `rd` subprocess so multi-gigabyte
  CUDA cleanup cannot occupy the only Windows runner indefinitely.
- Kept clean-shutdown acceptance bounded while allowing Windows time to unload PyTorch DLLs on the
  memory-constrained test VM.
- Synchronized app, bundle, installer, documentation, tag, and release metadata at 0.0.8-alpha.

## [0.0.7-alpha] - 2026-08-28

### Added

- A release-time empty-cache acceptance test downloads and runs the real Quick and Best models.
- Privacy-filtered Copy Diagnostics support and the official Slint attribution widget.
- Conditional Developer ID signing, notarization, stapling, and Gatekeeper validation for macOS
  builds when production credentials are configured.
- Explicit release limitations, third-party notices, and automated/manual acceptance checklists.

### Changed

- Replaced four dead catalog downloads with verified SPAN NomosUni, RealPLKSR NomosWebPhoto,
  RealPLKSR HFA2k anime, and pinned NAFNet GoPro checkpoints.
- Labeled all video/SeedVR2 features Labs / Experimental and fixed sequential multi-video batches.
- Included SeedVR2 YAML, embeddings, NOTICE, and vendor license in wheels and source distributions.
- Synchronized app, bundle, installer, documentation, tag, and release metadata at 0.0.7-alpha.
- macOS archives now contain the actual `LocalSR.app`; Homebrew is no longer advertised.

### Fixed

- Prerelease tags now pass `--prerelease` to GitHub release creation.
- Full release verification now rejects duplicate archive digests in addition to validating the
  expected PE, ELF, and Mach-O content.

## [0.0.4 to 0.0.6-alpha] - 2026-08-22

These builds were tagged without their own changelog sections.

### Added

- SeedVR2-3B temporal video upscaling (experimental): the Upscale Video task now offers
  "SeedVR2-3B — Temporal" and its FP8 variant — one-step diffusion video restoration with
  true temporal consistency inside each clip window, running fully locally on Apple Silicon
  (MPS) and NVIDIA GPUs. Model bundles (3.9–7.3 GB) download on demand with revision-pinned
  URLs and SHA-256 verification, so the application package stays small. The engine streams
  clips with context-frame conditioning, supports cancellation between pipeline batches, and
  the vendored Apache-2.0 implementation (ByteDance SeedVR2 via the numz ComfyUI project,
  pinned commit, NOTICE and license included) is kept byte-faithful to upstream.
  Frame-by-frame remains the default and the fast path on Macs.
- Video outputs now keep their audio: the source's audio stream is remuxed untranscoded
  into the upscaled MP4 (best-effort — incompatible or absent audio yields a silent video,
  and trimmed jobs skip audio to avoid desync).
- Video upscaling (beta): MP4, MOV, M4V, MKV, WebM, and AVI clips can be added to the queue
  alongside images. The Upscale Video task runs the selected restoration model frame by
  frame with optional temporal-median de-flicker, encodes to MP4 with atomic writes, and
  reports per-frame progress with a live ETA. Clips show their first frame on the canvas
  and duration/frame-count in the queue; batch mode processes the files matching the active
  task. Face-aware companion pairing applies to video too. Temporal (clip-based) models were
  the next phase.

### Changed

- Face-aware restoration no longer has a manual Detect Faces button — it never influenced
  jobs. It is now automatic: when the selected model has an installed face-specialized
  companion (`pair_with` in the catalog), jobs carry it and the worker detects faces and
  composites the face model over face regions on its own.
- Removed the abandoned Qt Quick/QML interface (`ui/qml_app.py`, `ui/controller.py`, the
  `ui/qml/` tree) — dead outside one offscreen test. The preset and preview tests it hosted
  moved to `tests/test_presets_preview.py`. The Qt Widgets `--legacy` window remains for now
  because several protocol/integration test suites still drive core behavior through it.

## [0.0.3-alpha] - 2026-08-21

### Added

- Custom recipes: "Save Current Settings as Recipe" snapshots the task, model, scale,
  format, quality, and hardware configuration under a chosen name. Saved recipes appear in
  the Recipes section, apply with one click (settings are re-clamped through the same
  validation as a normal restore), delete via a hover disc, and persist in settings.json
  across sessions.
- Info popovers: an ⓘ next to "Restoration model" lists every compatible model and what it
  is for, and an ⓘ next to "Safe memory mode" explains what the mode trades for safety.
- GPU-detection test coverage now spans the full vendor matrix: NVIDIA CUDA (multi-GPU,
  fp16 gated by compute capability), AMD ROCm, Intel XPU (integrated and discrete), and
  Apple Metal, with the CPU fallback always enumerated last.
- Added `HAT-S ×4 Face — Restoration` model (`hat_s_x4_face`) to the curated catalog,
  fine-tuned and blended ($\alpha=0.10$) for enhanced portrait restoration and clean
  fidelity retention, with face-model pairing between `hat_s_x4` and `hat_s_x4_face`
  for face-aware pipelines (ADR 0004).

### Changed

- Rebalanced the entire palette on an engineered OKLCH ramp: one hue (266°), chroma
  proportional to lightness, and a uniform lightness staircase. Chrome bars gained a full
  step over panels, recessed fields now genuinely sink below the base plane, the accent
  family was re-derived from a single anchor with computed white-text contrast on every
  gradient stop, loudness was re-ranked (quieter catch-lights and selection borders,
  legible disabled text), and the memory gauge's healthy state became green so blue stays
  the exclusive color of interaction.
- Safe memory mode is no longer the default. It still switches itself on automatically
  when free memory is very low.

- Redesigned the entire interface as "Machined Graphite", a bespoke dark design language for
  the Slint workspace: four tonal planes (chrome, panels, stage, canvas well) joined by
  shadow-and-catch-light seams, a shared token system (`Theme` global) for color, type,
  radius, spacing, and motion, and accent controls built from one anodized gradient material.
- The preview canvas is now a carved well with a rim reveal and edge vignette; its zoom,
  fit, and compare controls moved into a floating glass HUD that fades while the image is
  being dragged, and the Original/Preview labels became floating chips in the top corners —
  reclaiming the old 50px bottom control bar for the image.
- The toolbar became a 46px command strip with a centered, recessed page switcher in the
  medium and compact layouts; the inspector gained uppercase micro-cap section headers, a
  uniform 4px label-to-control rhythm, a recessed "receipt card" for the run summary, and
  content-sized captions and warning callouts that grow with their text.
- Media queue rows were rebuilt: 44px thumbnails, an animated selection spine, and a
  hover-revealed remove disc in place of the "Remove" text label; segmented controls,
  combo boxes, checkboxes, and buttons were all restyled with full hover/pressed/disabled/
  focus states and 120–180ms motion. All existing callbacks, shortcuts, accessibility
  labels, and the responsive three-mode layout are preserved unchanged.
- Cleaned up the toolbar to a single macOS-style command strip: the redundant Advanced and Compare
  toolbar buttons are gone. Advanced settings stay in the Enhance inspector's disclosure row and
  Compare stays with the preview's own control bar.
- Detect Faces now toggles: once faces are found the same button becomes "Clear Faces (n)" so
  face-aware restoration can be deselected again.
- The Output scale control only appears after a task is chosen instead of rendering an empty box.

### Fixed

- Removing (or replacing) the image that produced the last finished result now retires the
  Open Result and Show in Folder buttons instead of leaving them pointing at an output
  whose source is gone.
- Fixed overlapping text in the empty preview state (the plus icon rendered on top of the caption)
  and several controls that were centered instead of anchored: the queue selection bar, section
  titles, value-line labels, and the top separators of the preview, action, and status bars.
- The "Advanced settings" disclosure summary no longer truncates to "Model, output, har…".

## [0.0.2-alpha] - 2026-08-18

### Added

- A cross-platform interactive installer that selects a CPU, CUDA, ROCm, or Intel XPU PyTorch
  backend before installing LocalSR.

### Changed

- Redesigned the Slint workspace around a clear Media, Preview, and Enhance workflow, with the
  Upscale/Denoise choice and Quick/Best actions visible before expert settings.
- Added wide, medium, and compact layouts so the preview remains usable across desktop window sizes
  while side panes become focused in-window views on smaller screens.
- Restored operating-system-native logical-pixel scaling instead of forcing a global scale factor.
- Reduced the curated catalog to four clearly differentiated models: HAT-S and HAT-L for upscaling,
  and RealPLKSR and NAFNet for denoising. Compatible custom Spandrel checkpoints remain supported.

### Fixed

- Declared the source package layout explicitly for reliable editable installs and release builds.
- Preserved the existing wheel-safe selectors, accessibility semantics, progressive preview,
  synchronized pan/zoom, cancellation, and sequential one-accelerator batch behavior in the new UI.

## [0.0.1-alpha] - 2026-08-10

### Added

- A compact Slint desktop interface with flat platform-neutral panels, reusable controls, a large
  before/after canvas, Single and Batch queues, task-specific model choices, hardware telemetry,
  collapsible advanced settings, and a persistent status/action strip.
- A pinned, optional NAFNet SIDD Width64 checkpoint for maximum-fidelity real camera denoising,
  alongside SCUNet for general blind noise and RealPLKSR for quick denoising.
- A standard-library subprocess bridge for the Slint host so Torch and Spandrel remain isolated,
  plus a bounded Pillow compositor for live tile previews.
- Sequential batch processing for Upscale, Denoise, and Upscale + Denoise tasks.
- Modern Qt Quick/QML interface with a Qt Design Studio project and design-time mock data.
- Quick and Best Quality presets with transparent model/device/precision/tile decisions.
- Lightweight SPAN ×4 and photo-oriented RealPLKSR ×4 catalog entries with pinned hashes.
- Active-tile overlay and bounded progressive output preview over the worker protocol.
- Live macOS memory-pressure, compression, swap, and MPS allocator telemetry.
- Native macOS DMG, Windows Inno Setup, and Linux AppImage release automation.
- Separate packaged worker executable so stdout remains valid JSON in windowed Windows builds.
- On-demand HAT-S, HAT, and HAT-L model catalog with pinned SHA-256 verification.
- Bring-your-own Spandrel checkpoint support.
- Worker-side MPS, CUDA, CPU, RAM, and VRAM detection.
- AMD ROCm and Intel XPU/iGPU discovery when exposed by the installed PyTorch build.
- Hard per-job allocator ceilings for MPS, CUDA/ROCm, and Intel XPU devices.
- DNG camera RAW selection and isolated LibRaw development with camera white balance and sRGB.
- Selectable final output scales up to the model's native factor.
- Hardware-constrained tile, halo, precision, and Safe Memory settings.
- Time ranges, locally calibrated throughput, projected memory/disk headroom, and live memory.
- Windows, macOS, and Linux GitHub Actions test matrix.

### Fixed

- Before/after preview zoom and pan preserve image aspect ratio and stay synchronized on both
  sides; the comparison divider is hidden while a render is incomplete.
- The primary processing action is centered within the inspector pane at desktop widths.
- The macOS bundle is a foreground application even though it contains a console worker, so the
  visible LocalSR window can reliably become active and receive pointer/keyboard input.
- Immediate cancellation is retained while a just-submitted job is still waiting to become active,
  instead of being lost in the worker startup race.
- The macOS image picker now uses valid AppleScript multiple-selection syntax, and stale missing
  custom-model settings fall back to a compatible catalog model instead of exposing a false 1×
  upscale choice.
- macOS file and folder panels are hosted by foreground Finder instead of a background-only
  `osascript` process, preventing the visible picker from becoming click-through above LocalSR.
- Packaged macOS builds use a small bundled AppKit picker helper, avoiding Automation permission
  prompts while keeping file, folder, model, DNG, and multi-select dialogs foreground-interactive.
- Download progress fills are anchored to the left edge, and cancelling an automatic-recipe
  download now clears the pending recipe/status as well as its partial checkpoint.
- The left workflow pane remains stationary before task selection, and custom Slint controls expose
  button, checkbox, selection, and combo semantics to desktop accessibility and GUI automation.
- Trackpad scrolling over a closed settings selector now scrolls the workflow pane instead of
  silently cycling the selector's value; open selector popups retain their own scrolling.
- Removed the redundant in-app branding/hardware bar, moved every job-changing control—including
  Advanced—to the left workflow pane, and made the right pane a read-only job/resource inspector.
- Quick and Best now appear only after task selection and start processing automatically after
  resolving settings and, when needed, downloading and verifying the selected model.
- Slint and Qt/Winit event loops no longer coexist in one macOS process; native dialogs and legacy
  tests run out of process.
- Slint model, format, device, tile, halo, and precision selectors use two-way state bindings.
- Idle hardware and memory pressure refresh automatically every five seconds.
- Model download progress now disappears when the background download thread finishes.
- Live ETA is based on completed tiles and smoothed tile duration instead of model-loading time.
- Packaged QML dependencies exclude unused WebEngine and 3D modules.
- Process-lifecycle tests no longer depend on Unix-only `ps`, `pgrep`, or signal-zero behavior.
- Apple unified-memory pressure is advisory and no longer prevents a job from starting.
- Hardware details, progress state, and the disabled Cancel control remain readable in dark mode.
