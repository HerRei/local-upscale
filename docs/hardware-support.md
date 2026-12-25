# Hardware support

This page lists the processors, graphics cards, NPUs, and hardware video engines LocalSR runs on, which tier each belongs to, and any required workarounds.

## Support tiers

- **Tier A:** Required release target. Built, verified by automated checks, and covered before release.
- **Tier B (Labs / best effort):** Optional edition or workaround-based path. Kept working on a best-effort basis and never blocks a Tier A release.
- **Withheld:** Source and dependency lock exist in the repository, but no package is distributed yet.
- **Unsupported:** Not built or not exposed by LocalSR.

## Operating systems and CPUs

| OS | CPU generation / level | Tier | Backend | Notes and workarounds |
| --- | --- | --- | --- | --- |
| macOS arm64 (macOS 14+) | Apple Silicon M1–M5 | Tier A | MPS, Core ML, MLX, CPU | Native arm64 build (`LocalSR-v*-macOS-arm64.dmg`). M5 runs on the same arm64 stack as M1–M4; cold-start time estimates currently scale M1–M4 explicitly and treat M5 like M1 until benchmarked. |
| macOS Intel (x86-64 legacy, macOS 14+) | Intel x86-64 Mac | Tier B (Labs) | CPU only | Separate Intel Mac Labs edition (`LocalSR-v*-macOS-x86_64-Labs.dmg`, target `macos-x86_64-cpu`), from v0.8.0-beta. Its packaged app has not yet run on an Intel Mac, only under Rosetta on Apple silicon. PyTorch 2.2.2 (the last upstream release with Intel Mac wheels) and ONNX Runtime 1.23.2 on the CPU only: no Apple GPU (MPS), Neural Engine (Core ML) or MLX, and no editing runtime. Unverified `.pth`, `.pt` and `.ckpt` checkpoints are refused; catalog models and `.safetensors` files load. Signed, notarized and self-updating like the arm64 edition. Built and attached separately, so it never blocks a Tier A release and may lag it. |
| Windows x64 (Windows 10 / 11) | x86-64, including pre-AVX2 CPUs | Tier A | CPU, CUDA, DirectML, OpenVINO | CPU inference runs in NCHW so pre-AVX2 CPUs do not crash in FBGEMM `channels_last`. The bundled edit runtime ships pre-AVX2 (`x64` / `sse42`) alongside AVX2/AVX-512 backends. |
| Windows on ARM (Windows 11 arm64) | Qualcomm Snapdragon (Oryon / 8cx) via x64 emulation | Tier B (emulation) | CPU (Windows x64 build under emulation) | Use the Windows x86-64 CPU installer under Windows emulation. Emulation works without the Snapdragon NPU. The native Windows ARM64 QNN build is **withheld** due to third-party licensing terms (Qualcomm QTI AI Stack License and Arm Performance Libraries). |
| Linux x64 (glibc 2.35+; Ubuntu 22.04+ / Debian 12+) | x86-64, including pre-AVX2 CPUs | Tier A | CPU, CUDA, ROCm, OpenVINO; Tier B Intel XPU | Same pre-AVX2 NCHW and `ggml-cpu` baseline coverage as Windows x64. AppImages and `.deb` packages enforce a glibc 2.35 ceiling. |

## Discrete GPUs (dGPUs)

| Vendor and generation | OS | Tier | Backend | Workarounds and limits |
| --- | --- | --- | --- | --- |
| NVIDIA Turing (`sm_75`: GTX 16, RTX 20, T4) | Windows x64, Linux x64 | Tier A | CUDA 13.2 (PyTorch 2.15) | Requires NVIDIA driver **580 or newer**. No native hardware BF16 (`sm_80+` only), so BF16 models fall back to FP16 where verified safe or FP32. General `torch.compile`/Triton requires `sm_80+`. |
| NVIDIA Ampere (`sm_80`/`86`: RTX 30), Ada (`sm_89`: RTX 40, L4), Hopper (`sm_90`), Blackwell (`sm_100`/`120`: RTX 50, RTX PRO 6000) | Windows x64, Linux x64 | Tier A | CUDA 13.2 (PyTorch 2.15) | Requires NVIDIA driver **580 or newer**. Native BF16, FlashAttention/memory-efficient SDPA, and Triton/Inductor (with a C compiler or external Triton runtime on frozen builds). |
| NVIDIA Maxwell / Pascal / Volta (`sm_50`–`sm_70`: GTX 900, GTX 10, V100) | Windows x64 | Tier A (DirectML fallback) | DirectML (ONNX Runtime 1.24.4) | Excluded from CUDA 13.2 (`sm_75` floor). LocalSR skips CUDA and recommends DirectML on Windows (when D3D12 is available). FP32 ONNX accuracy check (>= 50 dB PSNR) applies; temporal video models (SeedVR2, FlashVSR, Kandinsky VSR) are unavailable on DirectML. |
| NVIDIA Maxwell / Pascal / Volta (`sm_50`–`sm_70`) | Linux x64 | Unsupported for GPU | CPU fallback (or ROCm if an AMD card is also present) | Excluded from CUDA 13.2; no DirectML on Linux. |
| NVIDIA Fermi / Kepler without D3D12 driver (GeForce 400–700) | Windows x64, Linux x64 | Unsupported for GPU | CPU fallback | Lacks Direct3D 12 feature level 11_0; LocalSR recommends CPU. |
| AMD RDNA 4 (`gfx1200`/`1201`: RX 9060 / 9070) | Linux x64 | Tier A | ROCm 7.2 (PyTorch 2.13) | Native BF16, AOTriton SDPA, `MIOPEN_FIND_MODE=FAST` by default. The packaged ROCm AppImage has no Triton (`packaging/tauri_worker.spec` leaves it out of every package), so Kandinsky's INT8 kernels and FlashVSR's Triton attention run only from a source install; the package uses their PyTorch fallbacks. |
| AMD RDNA 3 (`gfx110x`: RX 7000) | Linux x64 | Tier A | ROCm 7.2 (PyTorch 2.13) | Native BF16, AOTriton SDPA, `MIOPEN_FIND_MODE=FAST`. No Triton in the packaged AppImage (as for RDNA 4). |
| AMD RDNA 2 (`gfx103x`: RX 6000) | Linux x64 | Tier B (workaround) | ROCm 7.2 (PyTorch 2.13) | ROCm 7.2 has code for `gfx1030` (RX 6800 / 6900) only. Other RDNA 2 cards (such as `gfx1031` RX 6700 XT / `gfx1032` RX 6600) run only with `HSA_OVERRIDE_GFX_VERSION=10.3.0` set before LocalSR starts (`rocm_env.py` honours it); without it the ROCm engine leaves the card out and runs on the CPU, and the CPU edition does not suggest the ROCm download for it. No native BF16 and no AOTriton flash attention; falls back to FP16/FP32 and math SDPA. |
| AMD Vega 20 (`gfx906`: Radeon VII, Instinct MI50/MI60) | Linux x64 | Tier B (workaround) | ROCm 7.2 (PyTorch 2.13) | The PyTorch wheel's rocBLAS has no GEMM kernels for `gfx906`, so the ROCm engine ships rocBLAS's `gfx906` Tensile library from Fedora 44 (rocBLAS 7.1.1) and points `ROCBLAS_TENSILE_LIBPATH` at it when every visible GPU is a `gfx906`. With another AMD card visible as well, the Radeon VII is left out (rocBLAS reads one library per process, and without it the first matrix product aborts the engine); set `ROCR_VISIBLE_DEVICES` to the Radeon VII's index to use it alone. LocalSR sets `MIOPEN_DEBUG_CONV_GEMM=0` automatically except for allowlisted models (`flashvsr`, `seedvr2`, `birefnet`) to avoid MIOpen segfaults. No native BF16, no AOTriton, and no Triton/Inductor. |
| AMD RDNA 1 (`gfx1010`/`1012`: RX 5000), Polaris (`gfx803`: RX 400 / 500), Vega 10 (`gfx900`: Vega 56 / 64) | Linux x64 | Unsupported for GPU | CPU fallback | ROCm 7.2's PyTorch has no code for RDNA 1 and Polaris, and its rocBLAS has no GEMM library for Vega 10. The ROCm engine leaves these cards out and says why on the CPU line, and the CPU edition does not suggest the ROCm download for them. On Windows they use DirectML. |
| AMD RDNA 2 / RDNA 3 / RDNA 4 / RDNA 1 / Vega (D3D12) | Windows x64 | Tier A (DirectML) | DirectML (ONNX Runtime 1.24.4) | Standard Windows AMD path. Experimental Windows ROCm (`LOCALSR_EXPERIMENTAL_WIN_ROCM=1`) exists in source for RDNA 2–4 but is disabled by default and no Windows ROCm package ships. |
| Intel Arc discrete (Alchemist / Battlemage) | Linux x64 | Tier B (Labs) | Intel XPU (`linux-x86_64-xpu`, PyTorch 2.15+xpu) or OpenVINO | The XPU AppImage is Tier B (Labs): it is built and checked in CI but has not yet run on an Intel GPU, discrete or integrated. It needs the host Intel graphics compute driver plus `libze_loader.so.1`; without them it falls back to CPU. SeedVR2, FlashVSR, Kandinsky VSR, Kandinsky ImageSR and GPU image editing do not run on XPU; the XPU edition has no OpenVINO, so no Intel NPU either. Standard Linux x64 builds also expose Intel Arc through OpenVINO when `intel-opencl-icd` is installed. |
| Intel Arc discrete (Alchemist / Battlemage) | Windows x64 | Tier A (DirectML / OpenVINO) | DirectML and OpenVINO (`onnxruntime-ep-openvino` 1.8.1) | Both routes are available in Windows x64 builds (OpenVINO in all x64 builds, DirectML in the DirectML engine). No Windows XPU edition ships. |

## Integrated GPUs (iGPUs)

When both a discrete GPU and an integrated GPU are present, LocalSR's **Automatic** hardware selection prefers the discrete GPU. If an iGPU is measured slower than the CPU in the per-model accuracy/speed check, Automatic falls back to the CPU (or another faster GPU route) and explains why. With a GPU picked by hand, a model whose result on that GPU differs from the CPU's runs on the CPU during a job, with a status line that names the GPU; the job's other models stay on the GPU.

| iGPU family | OS | Tier | Backend | Workarounds and limits |
| --- | --- | --- | --- | --- |
| Apple Silicon GPU (M1–M5 unified memory) | macOS arm64 | Tier A | Metal (MPS), Core ML GPU (fallback unit), MLX (`FlashVSR`, `Kandinsky`) | Uses Apple unified memory (`recommended_max_memory`). SeedVR2 FP8 is disabled on MPS (use Q4 or full FP16 on 48 GB+ Macs). |
| Intel UHD / Iris Xe / Arc iGPU | Windows x64 | Tier A | DirectML and OpenVINO | DirectML reads DXGI local + shared memory budgets (D3D12 UMA). OpenVINO requires Intel's graphics driver and runs FP32 with a >= 50 dB PSNR check against CPU. |
| Intel Iris Xe / Arc iGPU (Core Ultra / Arrow Lake) | Linux x64 | Tier A (OpenVINO) / Tier B (XPU Labs) | OpenVINO (standard builds) or Intel XPU (`linux-x86_64-xpu`) | OpenVINO requires the host Intel compute runtime (`intel-opencl-icd`) and uses a 60–300 s per-tile watchdog. Intel XPU requires the host Intel compute driver + `libze_loader.so.1`; the XPU edition has not yet run on an Intel iGPU. |
| AMD APUs (Radeon 780M / 890M / RDNA 2–3.5 integrated) | Windows x64 | Tier A | DirectML | D3D12 UMA detection and combined local + shared memory budgets prevent a large BIOS VRAM carve-out from being misread as a small discrete GPU. |
| AMD APUs (Radeon 780M / 890M / RDNA 2–3.5 integrated) | Linux x64 | Tier B (best effort) | ROCm 7.2 | Budgeted from shared system RAM (`available_ram // 2`) with no allocator cap against the BIOS carve-out. RDNA 3.5 APUs (`gfx1150`/`1151`) run directly. RDNA 2 APUs (`gfx1035`/`1036`) need `HSA_OVERRIDE_GFX_VERSION=10.3.0`; without it the ROCm engine leaves the APU out and runs on the CPU. ROCm 7.2's rocBLAS has no GEMM library for the Radeon 780M (`gfx1103`), so the engine leaves it out too unless an override names a supported architecture. GPU image editing does not run on an integrated GPU (the window and `edit_memory.py` refuse it), so an APU offers only the editing models that run on the CPU. |

## NPUs

| NPU | OS | Tier | Backend | Status and limits |
| --- | --- | --- | --- | --- |
| Apple Neural Engine (ANE, M1–M5) | macOS arm64 | Tier A | Core ML (`CPU_AND_NE`) | Runs `SPAN`, `ESRGAN`/`RealESRGAN`, `RealPLKSR` (the ×4 upscalers, not the 1× denoiser), `FBCNN`, `PULSE`, `localsr_faces_x1`, and scoped sustained-video `RealESRGAN Compact` (M1 Pro 16 GB+). FP16 accuracy gate >= 45 dB PSNR; other models stay on MPS. |
| Intel NPU (Core Ultra "AI Boost") | Windows x64, Linux x64 (not the XPU edition, which has no OpenVINO) | Tier B (best effort) | OpenVINO (`onnxruntime-ep-openvino` 1.8.1) | Runs `SPAN`, `PULSE`, `ESRGAN`, `FBCNN`, `NAFNet` in FP16 (>= 45 dB PSNR gate); other models fall back to CPU. Requires the host NPU compiler (on Linux, ONNX Runtime >= 1.28 reads `/sys/class/accel`; missing compiler shows a setup hint). |
| Qualcomm Hexagon NPU (Snapdragon X) | Windows ARM64 | **Withheld** | QNN (`onnxruntime-qnn` 2.9.0) | Source and lockfile exist for `SPAN`, `PULSE`, `ESRGAN`, `FBCNN`, `NAFNet`, but packages are withheld for licensing reasons. Not accessible under x64 emulation. |
| AMD XDNA / Ryzen AI NPU | Windows x64, Linux x64 | **Unsupported** | None | Not implemented; no XDNA/VitisAI execution provider is included. |

## Hardware video encode and decode engines

LocalSR's bundled FFmpeg ships only royalty-free codecs (`libdav1d` AV1 decode, `libsvtav1` AV1 encode, VP8/VP9, FFV1, Opus, FLAC). System codecs (`localsr-media`) handle H.264, HEVC, and AAC on macOS and Windows. Royalty-free hardware AV1 encode and hardware decode in bundled FFmpeg are opt-in (`LOCALSR_HW_AV1_ENCODE` and `LOCALSR_HW_DECODE`, default `off`) and fall back automatically to software when a probe fails.

| Video engine | OS | Tier | Codecs handled | Notes and limits |
| --- | --- | --- | --- | --- |
| Apple VideoToolbox (`localsr-media`) | macOS arm64; Intel x86-64 (Labs edition) | Tier A | H.264, HEVC (8-bit and 10-bit HDR), ProRes, AAC decode/encode; opt-in royalty-free AV1/VP9/MPEG-2 decode | Default Automatic MP4 export uses HEVC on SDR; LocalSR asks macOS which encoders work before it offers a format. Macs have no hardware AV1 encoder. |
| Windows Media Foundation (`localsr-media.exe`) | Windows x64 | Tier A | H.264, HEVC (when Windows HEVC transform is installed), AAC decode/encode | Loads `mfplat.dll`/`mfreadwrite.dll` at runtime (Windows 10+ required). Delegates to installed GPU hardware MFTs (Intel Quick Sync, NVIDIA NVENC/NVDEC, AMD VCN). No ProRes. |
| Intel Quick Sync / oneVPL (`libvpl`) | Windows x64, Linux x64 | Tier B (opt-in) | Opt-in royalty-free `av1_qsv` encode; `av1_qsv`/`vp9_qsv` decode only with `LOCALSR_HW_DECODE=qsv` (the Labs switch's `auto` uses D3D11VA or VA-API); H.264/HEVC via Media Foundation on Windows | Tried first for AV1 encode when upscaling on an AMD GPU alongside an Intel iGPU so encode does not compete with AMD compute. Falls back to VA-API (Linux) or `libsvtav1`. |
| NVIDIA NVENC / NVDEC | Windows x64, Linux x64 | Tier B (opt-in) | Opt-in royalty-free `av1_nvenc` encode; `cuda` decode only with `LOCALSR_HW_DECODE=cuda`; H.264/HEVC via Media Foundation (Windows) or user FFmpeg | Hardware AV1 encode needs an RTX 40 / Ada or newer card. Hardware decode stays off by default pending colour/chroma verification; the Labs switch sets `auto`, which uses D3D11VA on Windows and VA-API on Linux, never NVDEC. |
| AMD AMF / VCN | Windows x64, Linux x64 | Tier B (opt-in) | Opt-in royalty-free `av1_amf` encode (Windows/Linux) and `av1_vaapi` (Linux); H.264/HEVC via Media Foundation (Windows) or user FFmpeg | Hardware AV1 encode needs RDNA 3 or newer VCN. |
| VA-API | Linux x64 | Tier B (opt-in) | Opt-in royalty-free `av1_vaapi` encode and AV1/VP9/VP8/MPEG-2/MJPEG decode via `/dev/dri/renderD*` | Uses `ICQ` rate control on Intel render nodes and `CQP` on AMD render nodes. |
| D3D11VA | Windows x64 | Tier B (opt-in) | Opt-in royalty-free AV1/VP9/MPEG-2 decode | Selected automatically when `LOCALSR_HW_DECODE=auto` on Windows; falls back to software if the first-frame pixel/timing check differs. |

For per-target release artifacts, build workflows, and exact source citations, see [docs/dev/hardware-test-matrix.md](dev/hardware-test-matrix.md).
