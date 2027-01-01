# Platforms and hardware

Each LocalSR package bundles the app, a frozen Python worker and one PyTorch
build for its engine. You install one download and nothing else; models are
fetched on demand.

| Package | Engine | Status | Runs on (our machines and user reports) |
| --- | --- | --- | --- |
| macOS · Apple Silicon | MPS and Neural Engine | Published | MacBook Pro M1 Pro, 16 GB |
| macOS · Intel x86-64 | CPU (Intel Mac edition, Labs) | Labs (Tier B), from v0.8.0-beta | Packaged app not yet run on an Intel Mac (Rosetta on Apple silicon only) |
| Windows · x86-64 | CPU | Published · not code-signed | Windows 11 virtual machine, 4 cores (v0.2.0-beta); Core i7-8550U |
| Windows · x86-64 | DirectML (AMD, Intel, NVIDIA GPUs, integrated ones included) | Published · not code-signed | Intel UHD 620, driver 24.20.100.6286; GeForce RTX 5070 (user report, #149, #150) |
| Windows · x86-64 | OpenVINO (Intel GPUs and NPUs), in the CPU, CUDA, DirectML and AMD ROCm Labs downloads (ROCm Labs from v0.8.0-beta; CPU, CUDA and DirectML from v0.7.0-beta; DirectML only before; not the Intel XPU Labs edition) | From v0.3.2-beta · not code-signed | Core i7-12700H graphics listed as an OpenVINO device (#230); same engine as the Linux row below |
| Windows · x86-64 | NVIDIA CUDA | Published · not code-signed | GeForce RTX 3050 Laptop 4 GB (#219, #230), RTX 4070 (#160, #194), RTX 5050 (#177), RTX 5070 Ti (driver 621.47, full acceptance suite, #281) |
| Windows · x86-64 | AMD ROCm (Radeon RX 6800 / 6900, RX 7000 and RX 9000, Windows 11; DirectML for other AMD GPUs; Labs) | Labs (Tier B), from v0.8.0-beta · not code-signed | — |
| Linux · x86-64 | CPU | Published | Fedora 44 |
| Linux · x86-64 | AMD ROCm | Published | Radeon RX 9060 XT 16 GB, ROCm 7.2 |
| Linux · x86-64 | NVIDIA CUDA | Published | GeForce RTX 5080 (#185) |
| Linux · x86-64 | OpenVINO (Intel GPUs and NPUs), in every Linux download except Intel XPU (CPU, CUDA, ROCm and CUDA 12 Legacy Labs) | From v0.3.2-beta | Intel Arc Graphics and NPU 3720 (Arrow Lake, Core Ultra 7 270K Plus), Fedora 44, see below |
| Linux · x86-64 | Intel XPU (Intel Arc and Core Ultra GPUs, Labs) | Labs (Tier B, untested) | — |
| Linux · x86-64 | CUDA 12 (Legacy) for NVIDIA Pascal and Volta (GTX 10, P100, V100, Titan V; Labs) | Labs (Tier B) from v0.8.0-beta | — |
| Windows · x86-64 | Intel XPU (Intel Arc and Core Ultra GPUs, Labs), with DirectML as its fallback | Labs (Tier B), from v0.8.0-beta · not code-signed | — |
| Windows · ARM64 | Qualcomm QNN (Snapdragon NPU, Labs) | Withheld | — |

The issue numbers are reports on [GitHub Issues](https://github.com/HerRei/local-upscale/issues)
from people running LocalSR on that hardware. Our own machines ran the recorded checks in
[Testing](testing.md): images, video with audio, cancellation, worker recovery, benchmarks and,
where applicable, an installed upgrade. Neither means that every model and resolution works on
every GPU of that family: memory differs, and so do drivers.

The Windows and Linux packages are built on GitHub-hosted runners
(`.github/workflows/windows-installers.yml` and `linux-appimages.yml`) with the
allowlisted LGPL media runtime, passed the codec policy and an automated smoke test
of the installed app, and ship with their corresponding-source bundles. They update
themselves in the app like the Mac build ([Updates](updates.md)); people update the
Windows CUDA edition in the app (#212 found a wrong install folder, fixed in 0.7.0 and
0.7.1). The CUDA and ROCm downloads exceed GitHub's 2 GB file limit and come in parts.

## Engines in detail, and what is withheld

- **CUDA (Windows and Linux).** Runs on NVIDIA cards with compute capability 7.5 or
  higher (Turing, including the RTX 20 series) and driver 580 or newer; the RTX 50 series
  needs CUDA 13, which the engine uses since v0.5.2-beta (#149). Older cards such as the
  GTX 1070 can use DirectML on Windows (#208), and the Linux CUDA 12 (Legacy) Labs AppImage on
  Linux. The CUDA engine contains only the NVIDIA
  libraries that NVIDIA's CUDA Toolkit EULA and cuDNN supplement identify as
  distributable (`packaging/nvidia/redistributables.json`, checked on every build);
  files the license does not list are left out. The Windows engine ships as verified parts next to
  the installer. On Windows, the CUDA 13.2 engine (`windows-x86_64-cuda`, installed in-app into the
  v0.8.0-beta portable build, commit `54108777c`) passed the [Testing](testing.md) acceptance suite
  on Windows 11 Pro x86-64 with a GeForce RTX 5070 Ti (Blackwell `sm_120`, 16 GB VRAM, driver
  621.47, #281); Linux NVIDIA CUDA still has user reports without a full acceptance run yet.
- **AMD ROCm (Linux).** PyTorch's ROCm wheel bundles libnuma and libelf built on
  AlmaLinux. The package ships Ubuntu 22.04's own builds instead, found by soname under
  every file name they appear as (every library that uses them is link-checked with
  `ldd -r`), and its source bundle carries their Ubuntu sources. AMD's aqlprofile is MIT-licensed in
  [ROCm/rocm-systems](https://github.com/ROCm/rocm-systems).
- **DirectML** executes graphs through ONNX Runtime DirectML 1.24.4. CPU Torch 2.15
  loads checkpoints and exports the graphs. The ONNX Runtime route passed its earlier
  source-level checks on the UHD 620 PC, and a user confirmed it on an RTX 5070 (#150).
  On the UHD 620, NAFNet SIDD photo
  comparisons stayed outside the fixed GPU tolerance; the GPU check below catches such a
  model and stops with a message to use the CPU. A working start does not prove that a
  card runs every model: some operators run on the CPU (for example `aten::roll` on
  DirectML, [Testing](testing.md)), and drivers vary. The RealPLKSR denoiser shares the
  whole photo's brightness statistics between its tiles on the Apple GPU, CUDA, ROCm and
  the CPU; on DirectML and OpenVINO it runs as an ONNX program that cannot, so on a very
  noisy photo a faint step in tone can show on the tile borders there.
- **Reflections (Labs) is not on Windows yet.** It needs the `--cond-file` and `--one-step`
  options of LocalSR's patch to stable-diffusion.cpp, which the editing runtimes built from
  source have (macOS Metal, Linux CPU and Vulkan). The Windows editions ship upstream's prebuilt
  runtime archives, so their engine does not list the step and the row does not show. It also
  runs only on a GPU: the engine lists it when its runtime is a GPU build (Metal or Vulkan) and
  the computer has Apple silicon or a CUDA or ROCm card that is not integrated, so the Linux CPU
  and XPU editions do not offer it either.
- **AMD ROCm on Windows** ships as a Tier B (Labs) edition for Windows 11
  (`windows-x86_64-rocm`, `LocalSR-v*-Windows-ROCm-x86_64.exe` with its
  `.engine.tar.gz.part-*` files in the same folder, or the portable zip), built and attached
  on its own so it never blocks a Tier A release. It runs PyTorch 2.15 from AMD's ROCm 10.2.0
  Windows wheels with the GPU kernels for the Radeon targets AMD lists for Windows: RDNA 4
  (`gfx1200`, `gfx1201`: RX 9060, RX 9070, Radeon AI PRO R9700), RDNA 3 (`gfx1100`-`gfx1102`:
  RX 7900, RX 7800, RX 7700, RX 7600, Radeon PRO W7000) and Navi 21 (`gfx1030`: RX 6800,
  RX 6800 XT, RX 6900 XT, RX 6950 XT, Radeon PRO W6800). AMD tests ROCm 10.2.0 with
  AMD Software: Adrenalin Edition 26.11.2. The engine also carries the DirectML edition's
  ONNX Runtime: other AMD GPUs (such as the RX 6700 XT, RX 6600, RX 5000 and the Radeon
  integrated graphics) run on DirectML, and so does any AMD GPU whose ROCm runtime does not
  start or that crashed under ROCm, which Settings > Performance shows in one line. The engine
  bundles an allowlist of ROCm runtime files (`scripts/collect_win_rocm_runtime.py`), each
  checked against its wheel `RECORD` SHA-256 hash. Image editing uses upstream
  stable-diffusion.cpp's Vulkan build for Windows.
- **CUDA 12 (Legacy) on Linux** is a Tier B (Labs) AppImage (`linux-x86_64-cuda12-legacy`) for
  NVIDIA cards with compute capability 6.0 to 7.0 (Pascal: GTX 10 series, Tesla P100; Volta:
  V100, Titan V), which the CUDA 13.2 engine leaves out. Its engine is PyTorch 2.14.1 and
  TorchVision 0.29.1 for CUDA 12.6, the newest PyTorch with CUDA 12 kernels for `sm_60` and
  `sm_70` (`sm_61` runs the `sm_60` code); it needs NVIDIA driver 525 or newer. GTX 10 cards
  (`sm_61`) run FP16 at 1/64 of their FP32 rate, so models compute in FP32 there; the P100
  (`sm_60`) and Volta use FP16 where a model allows it, and none of them has BF16. On Turing
  and newer cards the Legacy edition recommends the main CUDA engine, and the main CUDA and CPU
  AppImages name the Legacy edition when every NVIDIA card is Pascal or Volta. Its NVSHMEM host
  library is LocalSR's build of NVIDIA's Apache-2.0 NVSHMEM 3.7.2 source with CUDA 12.6
  (`packaging/linux/nvshmem-cu12.json`), and its NVIDIA files are listed in
  [NVIDIA licensing](licensing-nvidia.md#cuda-12-legacy-edition). The optional TensorRT pack
  is CUDA 13 only and is not offered there.
- **Intel XPU on Linux** ships as a Tier B (Labs, untested) AppImage edition for Intel
  Arc and Core Ultra GPUs (`linux-x86_64-xpu`), built and attached independently so Labs
  failures never block Tier A releases or hotfixes (Labs builds may lag Tier A). It
  bundles an explicit runtime allowlist of Intel oneAPI libraries (`scripts/collect_xpu_runtime.py`)
  verified byte-identical against their wheel `RECORD` SHA-256 hashes, and excludes Intel's
  CPU OpenCL runtime (`intel-opencl-rt`). Running on the Intel GPU requires the user's
  Linux Intel graphics compute driver and Level Zero loader (`libze_loader.so.1`); this
  edition does not ship OpenVINO, so without them LocalSR falls back to the CPU. It has not
  been tested on physical Intel GPU hardware yet. LocalSR is not certified, guaranteed or
  endorsed by Intel.
- **Intel XPU on Windows** ships as a Tier B (Labs) installer and portable zip for Intel
  Arc and Core Ultra GPUs (`windows-x86_64-xpu`, `LocalSR-v*-Windows-XPU-x86_64.exe`),
  built and attached on its own by `windows-installers.yml`, so a failure never blocks a
  Tier A release. Like the CUDA engine, its engine is over the installer's 2 GB limit and
  ships as `.engine.tar.gz.part-*` files beside the installer. It runs PyTorch 2.15.0+xpu and bundles the same kind of explicit Intel
  oneAPI allowlist as the Linux edition, as Windows DLLs in `_internal/Library/bin`, each
  checked against its wheel `RECORD` SHA-256 hash; the Intel graphics driver supplies the
  Level Zero loader and `OpenCL.dll`. The edition also carries ONNX Runtime DirectML, so
  one install covers every Intel GPU: at start LocalSR runs a small kernel on each Intel
  GPU through XPU, and a GPU without XPU kernels (such as a Gen9 UHD 620) or a Level Zero
  runtime that does not start moves Automatic to DirectML on the same GPU, with a one-line
  note in Settings and Run settings (`src/localsr/core/gpu_fallback.py`, shared with the
  Windows ROCm edition). A job that fails inside the XPU runtime marks the GPU as crashed and
  restarts the engine; Automatic then skips it for DirectML on the same GPU, and Try again
  returns to XPU. Like the Linux edition it does not ship OpenVINO,
  so the Intel NPU is not used here. Editing runs on the CPU `sd-cli` runtime (upstream's
  Windows Vulkan build exists, but LocalSR's editing GPU routes are CUDA, ROCm and Metal
  only). LocalSR is not certified, guaranteed or endorsed by Intel.
- **Intel Mac** ships as a Tier B (Labs) DMG edition for Intel x86-64 Macs with macOS 14
  or later (`macos-x86_64-cpu`, `LocalSR-v*-macOS-x86_64-Labs.dmg`), built by
  `scripts/release_macos_intel.sh` after the Apple Silicon build and attached on its own, so
  a failure never blocks a Tier A release (`LOCALSR_SKIP_LABS=1` leaves it out of a hotfix).
  It runs on the processor only, with PyTorch 2.2.2, the last upstream release with Intel
  Mac wheels, and ONNX Runtime 1.23.2: it has no MPS, Core ML (Neural Engine) or MLX, and no
  editing runtime, so features that need them do not show ("Not in the Intel Mac
  edition"). It refuses unverified `.pth`, `.pt` and `.ckpt` checkpoints; catalog models and
  `.safetensors` files work. It is signed, notarized
  and updates itself through its own feed entry (`darwin-x86_64-cpu-native`). On an Apple
  Silicon Mac it runs only under Rosetta and says so once; the Apple Silicon edition is much
  faster there.
- **Windows ARM64 (Qualcomm QNN, Labs)** is withheld because Qualcomm's QTI AI Stack
  License (in `onnxruntime-qnn`) can be terminated at will, asks the distributor to
  indemnify Qualcomm and forbids reverse engineering, and PyTorch's `win_arm64` CPU
  wheel bundles Arm Performance Libraries (`armpl_lp64.dll`) without a licence file.
  The source and lock file keep QNN support. On Windows on ARM PCs, use the Windows
  x86-64 build under emulation (without the NPU).
- **Linux GTK advisory.** Tauri's GTK3 stack pulls in `glib` 0.18, which has the
  unsoundness advisory [GHSA-wrw7-89jp-8q8g](https://rustsec.org/advisories/RUSTSEC-2024-0429.html).
  It is fixed only by the upstream move to GTK4, so it stays open in the published
  AppImages until Tauri's Linux backend migrates.

## Engine notes

- **MPS.** Model weights are converted on the CPU before upload so two copies
  never sit in unified memory at once. SeedVR2 3B FP16 runs on MPS; FP8 needs
  CUDA or ROCm. H.264, HEVC and AAC decode and encode through the system codecs
  ([media formats](licensing-media.md)).
- **Neural Engine (Core ML).** On Apple Silicon, SPAN, Real-ESRGAN (RRDBNet),
  FBCNN and PULSE run through Core ML on the Neural Engine, along with the
  `localsr_faces_x1` checkpoint exception. On Apple M1 Pro with at least 16 GiB of memory,
  `RealESRGAN Compact` at 4× also auto-routes to the Neural Engine for sustained video
  (frames at least 1920×1080, clips of at least 60 frames, 256 px tiles with a 32 px halo).
  The RealPLKSR upscalers (Best) also run on the Neural Engine: their 17×17 kernels do not
  run there, so the program is converted from an exact rewrite that splits each kernel into
  9×9 blocks over shifted inputs (`core/plksr_neural_engine.py`), and the GPU program is
  only the fallback unit. The RealPLKSR denoiser keeps MPS, because its tiles share the
  whole photo's group-norm statistics, which a compiled program cannot take. Every other
  model keeps MPS:
  HAT, SwinIR and general NAFNet checkpoints produce broken FP16 output and SCUNet does not
  convert.
  The first job with a model and tile size does not wait for Core ML: the photo runs on
  PyTorch while a child process of the engine converts the checkpoint into an FP16 Core
  ML program (1 to 40 seconds and up to about 4 GB of memory for RealPLKSR on an M1
  Pro), compiles it and caches it in
  `~/Library/Caches/LocalSR/coreml`; the program never leaves the Mac. The next photos
  use it, and its first tile then runs both ways. Core ML is kept only if it matches the PyTorch result (at
  least 45 dB PSNR) and is not more than 1.3× slower than MPS, or not slower at all
  for the GPU program; the verdict is stored per Mac, macOS version and toolchain, and
  anything that fails, times out or errors keeps MPS. PyTorch is timed in FP16 where
  the model allows it: FBCNN by its FP16 gate entry, RealPLKSR while its first tile
  reaches 45 dB against FP32. For a video the comparison also counts that the program
  computes its full size for every edge tile, and an accepted unit is timed again
  after a week. Each model runs at one fixed input size, so edge tiles get a full
  window of neighbouring pixels instead of padding. Tiles larger than 512 px with a 32
  px halo (16 px for Real-ESRGAN, whose conversion needs too much memory beyond that)
  and the benchmark keep MPS.
  This is the *Neural Engine* entry under Hardware, the default on Macs where Core
  ML is available (it is not listed elsewhere); the status bar names the unit the
  selected model will use, or says the model is unsupported on the Neural Engine.
  *Apple GPU (Metal)* keeps every model on MPS, and `LOCALSR_DISABLE_COREML=1` does
  the same for the worker and the command line.
  **Settings → Storage** shows the size of regenerable model caches, can clear them
  while no job is running, and lets you turn automatic startup cleanup on or off
  (**Remove unused caches automatically**). At desktop startup when automatic cleanup
  is on, LocalSR removes entries older than 30 days, then removes the oldest until
  these caches total at most 5 GiB. Dates
  use the latest file access or modification time available from the filesystem;
  filesystems that do not update access times can treat recently used entries as old.
  The cleanup keeps Core ML verdicts and GPU crash records. The next model run may
  take longer while its compiled program is rebuilt.
  Measured on the M1 Pro (2026-10-24, 256 px tiles): per tile, SPAN ran 2.0× as
  fast as MPS FP32, Real-ESRGAN anime 6B 3.4× and FBCNN 2.4×. RealPLKSR moved to the
  Neural Engine in December 2026. Whole images match the MPS output at 52 to 62 dB for
  SPAN, Real-ESRGAN and FBCNN (FP16 rounding). Against
  an untiled reference the Core ML path is the closer one for RealPLKSR and
  Real-ESRGAN, because their receptive field exceeds the halo.
  The **Speed** setting changes this route: *Finest* keeps every model on the GPU in
  PyTorch instead of the Neural Engine, which computes in FP16.
- **Video on the Neural Engine.** Frames of a video share one size, so SPAN runs
  each frame in one Core ML call (a rectangular program converted once per frame
  size) instead of overlapping tiles. Programs run through Core ML's Objective-C
  API (PyObjC), which releases Python's GIL, unlike coremltools; decoding,
  restoring and encoding then overlap on separate threads. The *Automatic* video
  format, the default, streams frames straight into the Mac's hardware HEVC
  encoder (VideoToolbox, MP4, SDR) without the lossless intermediate the H.264/HEVC
  exports otherwise use; MKV, HDR preservation and trimmed clips keep AV1 or the
  intermediate. No Apple chip encodes AV1 in hardware. Measured on the M1 Pro with
  a 15-second 720×1280 iPhone clip upscaled 4× with SPAN (461 frames): 1.58 frames
  per second with tiles and AV1 before, 3.6 now (2 minutes 8 seconds).
- **DirectML.** A new installation selects a DirectML adapter automatically,
  preferring discrete graphics and then the most memory. An existing installation
  keeps its hardware choice. Any DXGI adapter with Direct3D 12 support (feature
  level 11_0 or higher with a WDDM 2.x driver) can be selected. Some graph nodes
  execute on the CPU. SeedVR2 has no
  DirectML implementation.
- **The GPU check (DirectML and OpenVINO, from v0.3.2-beta).** These routes run the
  model as an ONNX graph in FP32. The first time a model runs on a GPU, at each tile
  shape, LocalSR compares the GPU's result with PyTorch on the CPU on a fixed test
  pattern and on the real tile, and uses the GPU only at 50 dB or better. Otherwise it
  tries the next configuration (DirectML without the driver's metacommands, then with
  basic graph optimizations only; OpenVINO in its accuracy mode) and, when none
  matches, stops with a message to use the CPU. The result is stored per model, tile
  shape, device, driver and version, so the check repeats only after an update. A GPU
  the driver resets fails that job, and the engine restarts with a fresh device.
- **OpenVINO (Intel GPUs and NPUs).** OpenVINO is included in the Windows CPU,
  DirectML, CUDA and AMD ROCm editions and the Linux CPU, CUDA, AMD ROCm and CUDA 12
  (Legacy) editions, through ONNX Runtime's OpenVINO plugin (`onnxruntime-ep-openvino`
  1.8.1). Neither Intel XPU edition includes OpenVINO or uses the Intel NPU. Intel GPUs
  appear as `(OpenVINO)` devices and Intel Core Ultra "AI Boost" NPUs appear as `(NPU)`
  devices. Intel GPUs need Intel's graphics compute driver
  (Linux: `intel-opencl-icd`); without it the GPU device does not appear. Intel NPUs
  run `SPAN`, `PULSE`, `ESRGAN`, `FBCNN`, `NAFNet` and `WinkyNet` in FP16 with a 45 dB PSNR check
  against the CPU (`src/localsr/core/onnx_runtime.py`), compile each fixed tile shape
  once in a child process into a 2 GiB program cache (`npu-cache`), and fall back to
  the CPU for other model families or when slower than the CPU. They need the host
  Intel NPU driver and compiler (`NPU_COMPILER_VERSION`; on Linux, ONNX Runtime reads
  `/sys/class/accel`, and a missing compiler shows a setup hint). On the Arrow Lake GPU
  (Linux), whole photos matched the CPU for every model tried, at most 1/255 apart:
  SPAN 91 dB, RealPLKSR 95 dB, HAT-S 93 dB, FBCNN 94 dB, Real-ESRGAN 89 dB, SwinIR
  88 dB. NAFNet SIDD stopped on the same test photo on the CPU too (its instability
  guard). Next to that desktop's 24-core CPU the integrated GPU was faster for SPAN,
  RealPLKSR and HAT-S and slower for Real-ESRGAN, FBCNN and SwinIR; the app says so
  when an accelerator is slower than the CPU.
- **Integrated GPUs and memory.** Windows says how much memory it grants LocalSR on
  each adapter; an integrated GPU counts its shared memory, and an AMD APU with a
  large BIOS carve-out is no longer mistaken for a discrete card. Under ROCm, an
  integrated GPU is budgeted from shared memory instead of its carve-out.
- **Recording a new GPU.** `scripts/gpu_route_report.py` measures a route against the
  CPU for one model and photo and writes a JSON report; attach it when reporting a GPU
  that has no row above.
- **ROCm.** PyTorch addresses the GPU as `cuda:0`; that is normal. On gfx1200 a
  tall `[N,3] @ [3,3]` matrix multiply returned wrong values after row 524,288,
  which corrupted colour conversion; LocalSR uses per-channel arithmetic there
  instead (mean absolute error below 1e-6 against the CPU). RDNA 2 cards (`gfx103x`)
  outside ROCm 7.2's native target list can be run with
  `HSA_OVERRIDE_GFX_VERSION=10.3.0` (parsed by LocalSR's ROCm environment setup).
- **CPU.** Every package can run on the CPU. On the i7-8550U the CPU benchmark
  was faster than the integrated GPU. On Windows, the CPU edition checks for a
  DirectX 12 graphics card and shows a dismissable notice for CUDA or DirectML
  (skipping Intel integrated graphics with less than 2 GiB of dedicated memory, where
  OpenVINO is already built in and DirectML is usually no faster than the CPU).

The Windows installer installs for your account without administrator rights,
lets you choose a folder, add a
desktop shortcut and launch LocalSR when done, and keeps downloaded models and
settings by default on uninstall. SmartScreen warns because the installers are
unsigned. On Linux, the AppImage offers once after setup to add LocalSR to your
applications menu (removable from **Settings → General → Applications menu**).

From 0.6.0-beta, Ubuntu 22.04 or newer and Debian 12 or newer (x86-64) can
install the CPU edition as a .deb: `sudo apt install
./LocalSR-v<version>-Linux-CPU-amd64.deb`, and `sudo apt remove localsr` removes
it. apt installs the system's WebKitGTK 4.1 and GTK 3 with it. The package adds
its own applications menu entry, so it never shows the AppImage's menu offer.
LocalSR reports a new version and opens the download page; install the new .deb
with apt the same way, because the app never replaces files that apt manages. The
CUDA and ROCm engines download inside the app (**Settings › Performance › Engine**), into
`${XDG_DATA_HOME:-~/.local/share}/LocalSR`, which `apt remove` keeps.

## In-app engine switching (Windows and Linux)

Direct builds can also install and switch engines inside the app instead of
downloading a separate edition:

- **Windows (x86-64):** `cpu`, `directml`, `cuda`, `rocm` (Labs) and `xpu` (Labs).
- **Linux (x86-64):** `cpu`, `cuda`, `rocm`, `xpu` (Labs) and `cuda12` (the CUDA 12 Legacy
  engine, Labs).
- **macOS (Apple Silicon):** `mps` only (unchanged).
- **macOS (Intel, Labs):** `cpu` only.

The bundled CPU engine stays installed as a fallback if a downloaded or imported
engine fails to start. After fixing the cause, select Use or reimport the engine
to try it again. Microsoft Store builds receive both app and engine updates
from the Store and do not support in-app engine switching. On direct Windows and
Linux builds, LocalSR offers the detected GPU engine after the first-launch setup
screen and keeps engine switching, download, removal and offline file import in
**Settings → Performance → Engine → Change…**.

When the NVIDIA driver reports that every NVIDIA card is below the CUDA engine's
minimum, LocalSR skips installed and bundled CUDA engines. It recommends DirectML
on Windows when a graphics card supports Direct3D 12 (feature level 11_0 or higher
with a WDDM 2.x driver), or CPU on Linux (ROCm beside an AMD card) and on Windows
when no card supports Direct3D 12 — for example, NVIDIA Fermi (GeForce 400/500)
cards, Kepler (GeForce 600/700) cards without a 470-branch Direct3D 12 driver, or
older AMD and Intel GPUs without Direct3D 12 — and shows why. Windows systems
with only an older AMD or Intel GPU that lacks Direct3D 12 also receive the CPU
recommendation with a reason. LocalSR uses an available compatible
engine. If the copy has no compatible engine installed, download or import one
from the Engine dialog. With a compatible or unknown NVIDIA compute capability,
the usual engine selection applies. The last check that worked is kept in
`gpu-verdict.json` (next to `settings.json`), keyed by the NVIDIA cards Windows or
`lspci` lists, and answers when `nvidia-smi` is too slow or fails at a later start; it
is never used for a different set of cards, and only the verdict about the cards is
kept, not one about the driver. The PyTorch 2.15 CUDA 13.2 engine requires driver branch
580 or newer under CUDA 13.x minor version compatibility. Older drivers get an "update
your NVIDIA driver" message and the same fallback engine. With an AMD card beside only
older NVIDIA cards, Linux recommends ROCm. [NVIDIA CUDA compatibility](https://docs.nvidia.com/deploy/cuda-compatibility/minor-version-compatibility.html)

The Linux ROCm engine uses the ROCm 7.2 wheels. PyTorch 2.15 targets ROCm 7.14, which
puts architecture-specific libraries in separate distributions. The withheld Windows
ARM64 QNN engine (kept in source) uses Torch 2.13 and TorchVision 0.28 because the
TorchVision 0.29.2 CPU index has no native Windows ARM64 wheel. [PyTorch release matrix](https://github.com/pytorch/pytorch/blob/v2.15.0/RELEASE.md) [TorchVision CPU wheel index](https://download.pytorch.org/whl/cpu/torchvision/)

A portable copy (the `-portable.zip` downloads; [Updates](updates.md#portable-copies))
keeps its engines in `LocalSR-Data`. The Windows CUDA, ROCm and XPU portable zips carry no
engine: they download their engines on first use (or offer DirectML / CPU when the detected
card needs a fallback), or accept a complete matching offline engine package. After `LocalSR-Data` moves into a newer zip, the copy offers that version's form of the graphics engine it
had when that engine can run on the detected hardware.

## Memory guidance

| Model | Memory while running (catalog estimate) |
| --- | --- |
| SPAN ×4 NomosUni (Quick) | about 500 MB |
| RealPLKSR ×4 NomosWebPhoto (Best) | about 1.2 GB |
| HAT-S ×4 | about 2 GB |
| NAFNet SIDD (camera noise) | about 4 GB |
| HAT-L ×4 | about 6 GB |
| SeedVR2 3B FP8, five 4K frames, memory saving on | measured 9.9 GiB GPU peak on the RX 9060 XT, plus 10 GiB system RAM |

Tiling keeps large images within budget; the *Safe memory* option lowers the
tile size further. Video adds the decoder, encoder and preview buffers on top.
When a job does not fit, LocalSR reports the allocation failure and recovers the
worker; it does not lift GPU limits or reduce the output size silently.

**Settings → Performance → Keep the computer awake while working** (`keep_awake`, on by default) prevents idle system sleep while jobs are queued or running (`caffeinate -i` on macOS, `SetThreadExecutionState` on Windows, and `systemd-inhibit` on Linux when available) without blocking display sleep or lid-close sleep.
