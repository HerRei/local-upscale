# Third-party notices

LocalSR's own source is licensed under the GNU AGPL v3 only (`LICENSE`), with the section 7 terms in
`LICENSE-EXCEPTIONS`; `mobile/` and `integrations/` are MIT, and so are versions up to 0.6.4.
Dependencies and optional model downloads retain their own terms; this file is a distribution
notice, not a replacement for their license texts.

- **Mobile app** — the iPhone and Android app in `mobile/` keeps its own notices: `mobile/Models/NOTICE.txt`
  for its two bundled models and `mobile/tools/NOTICE-third-party.txt` for its dependencies.
- **Desktop host** — Tauri 2 (`@tauri-apps/api` `2.13.0`, Apache-2.0 OR MIT) and Svelte
  (`svelte` `5.60.0`, MIT, with its locked JavaScript runtime dependencies in
  `desktop/package-lock.json`; verbatim notices reproduced in "Desktop frontend runtime notices"
  below). Every external Rust crate locked in `desktop/src-tauri/Cargo.lock` (560 crates) is
  listed with its version, declared license, copyright attribution, upstream `NOTICE` files, and
  deduplicated verbatim license texts in `packaging/third-party/RUST_CRATES_NOTICES.md` (included
  in the frozen worker and corresponding-source bundle). The MPL-2.0 crates used unmodified by the
  host are `cssparser` 0.38.0 (<https://crates.io/crates/cssparser/0.38.0>), `cssparser-macros`
  0.7.1 (<https://crates.io/crates/cssparser-macros/0.7.1>), `dtoa-short` 0.3.5
  (<https://crates.io/crates/dtoa-short/0.3.5>), `option-ext` 0.2.0
  (<https://crates.io/crates/option-ext/0.2.0>), and `selectors` 0.41.0
  (<https://crates.io/crates/selectors/0.41.0>). Engine
  chunk delta updates use `fastcdc` (MIT), `reflink-copy` (MIT/Apache-2.0), and `zstd`
  (Meta Platforms, Inc., BSD-3-Clause, reproduced below). macOS uses WKWebView and Windows uses
  Microsoft Edge WebView2 via **WebView2Loader** (`Microsoft.Web.WebView2` SDK `1.0.3800.47`,
  bundled through `webview2-com-sys` 0.39.1; Copyright (C) Microsoft Corporation, BSD-3-Clause,
  reproduced below; the Edge WebView2 Runtime itself is provided by Windows and not bundled). The
  Linux AppImages bundle GTK/GStreamer libraries from Ubuntu 22.04 and WebKitGTK built from the
  upstream release pinned in `packaging/linux/webkitgtk.json` (see "Linux AppImage WebKitGTK
  notice" below); these include LGPL and other licenses and require the matching notices and
  applicable source/relinking materials. The `.deb` uses the system's WebKitGTK.
- **Python runtime and bundled native libraries** — the frozen worker embeds **CPython 3.11**
  (`python311.dll` on Windows, `libpython3.11` on macOS and Linux, and `python3.11/lib-dynload`
  standard-library extensions) under the Python Software
  Foundation License Version 2 (`PSF-2.0`, reproduced below;
  <https://docs.python.org/3.11/license.html>), **OpenSSL 3** (`libcrypto-3` and `libssl-3` on
  Windows and Linux, and statically linked into `libpython3.11.dylib` on macOS,
  Apache-2.0, <https://www.openssl.org/source/license-openssl-ssleay.txt>,
  <https://www.apache.org/licenses/LICENSE-2.0>), and **libffi** (`libffi-8` / `libffi`, MIT,
  reproduced below; <https://github.com/libffi/libffi/blob/v3.4.6/LICENSE>). On macOS,
  `python-build-standalone` also statically links **bzip2** (`_bz2`, bzip2-1.0.6), **Expat**
  (`_elementtree` and `pyexpat`, MIT), **mpdecimal** (`_decimal`, BSD-2-Clause), **util-linux
  libuuid** (`_uuid`, BSD-3-Clause), **XZ Utils liblzma** (`_lzma`, 0BSD), and **SQLite**
  (`_sqlite3`, public domain) into `libpython3.11.dylib` (builds up to `20261201`) or into those
  `lib-dynload` modules (`20261215` and newer); their notices are reproduced below.
- **IBM Plex Sans** — Copyright © 2017 IBM Corp., with Reserved Font Name "Plex", under the
  SIL Open Font License 1.1. The interface bundles the unmodified variable font from IBM's
  `@ibm/plex-sans-variable` 0.2.0 package; the license text is in
  `desktop/src/assets/fonts/OFL.txt`.
- **Atkinson Hyperlegible Next** — Copyright 2020-2024 The Atkinson Hyperlegible Next Project
  Authors (Braille Institute of America, Inc.,
  <https://github.com/googlefonts/atkinson-hyperlegible-next>), under the SIL Open Font License
  1.1. The interface bundles the unmodified variable font
  `desktop/src/assets/fonts/AtkinsonHyperlegibleNext[wght].woff2` (48,188 bytes, SHA-256
  `abde1ad5cf78b9ac575ef90d991f2e9101eb0b3b6668bde9a00e2e1e27d99afd`) from commit
  `7925f50f649b3813257faf2f4c0b381011f434f1` (version 2.001); the license text is in
  `desktop/src/assets/fonts/AtkinsonHyperlegibleNext-OFL.txt` (4,431 bytes, SHA-256
  `aca6a428580965d2297d1b718042dd427c2a9443ece3b0d02d758e161e0c4030`).
- **Lexend** — Copyright 2018-2019 The Lexend Project Authors
  (<https://github.com/googlefonts/lexend>), with Reserved Font Name “RevReading Lexend”, under
  the SIL Open Font License 1.1. The interface bundles the Latin and Latin-Extended variable
  WOFF2 subsets from `@fontsource-variable/lexend` 5.3.1 (Google Fonts v26):
  `desktop/src/assets/fonts/Lexend-latin[wght].woff2` (39,680 bytes, SHA-256
  `b7e7538f59bff1812841d7627f8e49e70fe86438f9f7b397a028c0d05301c874`) and
  `desktop/src/assets/fonts/Lexend-latin-ext[wght].woff2` (34,476 bytes, SHA-256
  `b5d815d42066da25e5894bdfe47a415e1f79ef436486e3f843b475806d2e613c`); the upstream license text
  from `google/fonts` (`ofl/lexend/OFL.txt`) is in
  `desktop/src/assets/fonts/Lexend-OFL.txt` (4,436 bytes, SHA-256
  `5da8505887d0fa7fe963445fd58852707fda34adfeb65af25c99d152bab285bd`).
- **PyTorch / TorchVision** — PyTorch 2.15.0 (BSD-3-Clause, PyTorch contributors) and
  TorchVision 0.29.2 (BSD-3-Clause, Soumith Chintala) on macOS arm64, Windows CPU/DirectML/CUDA and
  Linux CPU/CUDA/XPU; the Windows AMD ROCm Labs edition ships PyTorch 2.15.0+rocm10.2.0 and
  TorchVision 0.29.2+rocm10.2.0; Linux ROCm ships PyTorch 2.13.0+rocm7.2 and TorchVision 0.28.0; the
  Linux CUDA 12 (Legacy) Labs edition ships PyTorch 2.14.1+cu126 and TorchVision 0.29.1+cu126; the
  Intel Mac (macOS x86-64 Labs) edition ships PyTorch 2.2.2 and TorchVision 0.17.2. Their wheels also carry
  file-level third-party notices (flattened under `torch-*.dist-info/licenses/third-party/` in
  the frozen worker and copied into the corresponding-source bundle).
  [PyTorch 2.15.0](https://github.com/pytorch/pytorch/blob/v2.15.0/LICENSE)
  [TorchVision 0.29.2](https://github.com/pytorch/vision/blob/v0.29.2/LICENSE)
  [PyTorch 2.14.1](https://github.com/pytorch/pytorch/blob/v2.14.1/LICENSE)
  [TorchVision 0.29.1](https://github.com/pytorch/vision/blob/v0.29.1/LICENSE)
  [PyTorch 2.2.2](https://github.com/pytorch/pytorch/blob/v2.2.2/LICENSE)
  [TorchVision 0.17.2](https://github.com/pytorch/vision/blob/v0.17.2/LICENSE)
- **Core ML conversion (macOS)** — coremltools is BSD-3-Clause (Apple Inc.). The macOS worker
  uses it to convert supported checkpoints into Core ML programs on the user's Mac; Core ML
  itself is part of macOS and not distributed by LocalSR. Its Python dependencies in the
  worker are protobuf (BSD-3-Clause), attrs and cattrs (MIT) and pyaml (WTFPL), and their
  license files are included in the frozen worker. The converted programs run through
  PyObjC (pyobjc-core, pyobjc-framework-Cocoa and pyobjc-framework-CoreML, MIT).
- **NVIDIA CUDA packages** — contain the NVIDIA libraries PyTorch's CUDA 13.2 build uses (CUDA
  Runtime, cuBLAS, cuFFT, cuRAND, cuSOLVER, cuSPARSE, cuSPARSELt, NVRTC, nvJitLink, CUPTI, NVTX,
  cuFile, nvJPEG and cuDNN). They are NVIDIA's software, included as the portions its
  [CUDA Toolkit EULA](https://docs.nvidia.com/cuda/eula/index.html) and
  [cuDNN license](https://docs.nvidia.com/deeplearning/cudnn/latest/reference/eula.html) identify
  as distributable, and remain under those terms: they are for use by LocalSR only, stay in
  object form and may not be separated for other use or reverse engineered. cuSPARSELt is under
  its own [cuSPARSELt license](https://docs.nvidia.com/cuda/cusparselt/license.html), whose
  supplement allows its runtime files as part of an application on the same terms. The Windows
  CUDA image-editing runtime also contains NVIDIA's CUDA 12.8 Runtime (`cudart64_12.dll`, file
  version 6.14.11.12080) and cuBLAS/cuBLASLt (`cublas64_12.dll`, `cublasLt64_12.dll`), taken
  unchanged from stable-diffusion.cpp's `cudart-sd-bin-win-cu12-x64.zip` (SHA-256 pinned in
  `scripts/build_edit_runtime.py`), under the same CUDA Toolkit EULA terms.
  NCCL is Apache-2.0 ("Most of this project is licensed under the Apache-2 license", with parts
  retaining their original BSD license;
  [NVIDIA/nccl](https://github.com/NVIDIA/nccl/blob/v2.30.7-1/LICENSE.txt)), and NVIDIA's
  `nvidia-nccl-cu13` 2.30.7 wheel that LocalSR ships it from states that BSD-3-Clause licence
  (Copyright (c) 2015-2020, NVIDIA CORPORATION) in its `License.txt`; that text is the NVIDIA
  part of the RCCL notice in "AMD ROCm package: NCSA, BSD and ncurses notices" below. NVSHMEM's host
  library (`libnvshmem_host.so.3`, Linux CUDA package only) is not NVIDIA's binary from the
  `nvidia-nvshmem-cu13` wheel, which is under the CUDA Toolkit EULA: LocalSR's CI builds it,
  unmodified, from NVIDIA's NVSHMEM 3.7.2 source, which NVIDIA publishes under the Apache License
  2.0 ([NVIDIA/nvshmem](https://github.com/NVIDIA/nvshmem/blob/v3.7.2-0/LICENSE), tag v3.7.2-0,
  Copyright 2016-2026 NVIDIA Corporation & Affiliates), with NVIDIA's CUDA 13.2 compiler on
  Ubuntu 22.04 and every multi-node transport off (`scripts/build_nvshmem.py`,
  `packaging/linux/nvshmem.json`). It statically links the CUDA Runtime (`libcudart_static.a`,
  `libcudadevrt.a`), which Attachment A lists. NVSHMEM's `LICENSE`, `NOTICE` and `License.txt`
  (with the notices of the third-party code in NVSHMEM's source tree) ship beside it in
  `nvidia/nvshmem/`, and the source tarball with the build
  recipe is in the package's source bundle (`extra-sources/nvshmem/`). No
  NVIDIA driver is included.
  The Linux CUDA 12 (Legacy) Labs edition ships the same kinds of NVIDIA libraries from PyTorch
  2.14.1's CUDA 12.6 wheels (CUDA Runtime 12.6.77, cuBLAS 12.6.4.1, cuFFT 11.3.0.4, cuRAND
  10.3.7.77, cuSOLVER 11.7.1.2, cuSPARSE 12.5.4.2, NVRTC and nvJitLink 12.6.85, CUPTI 12.6.80,
  NVTX 12.6.77, cuFile 1.11.1.6, TorchVision 0.29.1's nvJPEG 12.3.3.54, cuDNN 9.10.2.21,
  cuSPARSELt 0.7.1, NCCL 2.29.3, the last BSD-3-Clause as above) under the same terms; its NVSHMEM host library is LocalSR's build of the
  same Apache-2.0 NVSHMEM 3.7.2 source with NVIDIA's CUDA 12.6 compiler
  (`packaging/linux/nvshmem-cu12.json`), in place of the `nvidia-nvshmem-cu12` wheel's binary. The
  files and their basis are listed in `docs/licensing-nvidia.md` ("CUDA 12 (Legacy) edition").
  `packaging/nvidia/redistributables.json` records the basis for each library.
  The Linux CUDA dependency resolver also installs NVIDIA CUDA CCCL 13.3.5.0.6
  (NVIDIA Corporation, CUDA Toolkit EULA, Linux x86-64 wheel, 4,113,651 bytes,
  SHA-256 `d5230098fa2df5021e1a00c0c4eee41797671a91119d31e892463e5ccf3ee326`).
  The wheel supplies build headers. [PyPI wheel and license metadata](https://pypi.org/project/nvidia-cuda-cccl/13.3.5.0.6/#files)
- **AMD ROCm package** — contains the ROCm runtime and math libraries PyTorch's ROCm 7.2 build
  uses (HIP, the HSA runtime, rocBLAS, hipBLAS/hipBLASLt, MIOpen, rocFFT, rocRAND, rocSOLVER,
  rocSPARSE, RCCL, AOTriton, aqlprofile and the ROCm profiling and SMI libraries), published by
  AMD under MIT, BSD, University of Illinois/NCSA and Apache-2.0-with-LLVM-exception terms in
  [ROCm's repositories](https://github.com/ROCm/rocm-systems); the MIT notice they share is
  reproduced below. Its libnuma (LGPL-2.1) and libelf (elfutils, LGPL-3.0-or-later or
  GPL-2.0-or-later) are Ubuntu 22.04's own builds, and the ROCm source bundle carries their
  Ubuntu source packages. libdrm is MIT. The HSA runtime (ROCR) is under the University of
  Illinois/NCSA licence, RCCL under BSD-3-Clause, the MAGMA library PyTorch's ROCm build links
  (`libmagma.so`) under BSD-3-Clause and the bundled `libtinfo.so.6` (ncurses) under the ncurses
  MIT-style licence; their texts are in "AMD ROCm package: NCSA, BSD and ncurses notices" below.
  The Linux ROCm package also ships rocBLAS's Tensile GEMM library for gfx906 (Radeon VII,
  Instinct MI50/MI60) in `rocblas-gfx906/library`, because the PyTorch wheel's rocBLAS has none for
  that chip. These 211 files (47,019,271 bytes) are the gfx906 files and architecture-independent
  fallback indexes of `/usr/lib64/rocblas/library` from Fedora 44's build of AMD's rocBLAS 7.1.1
  sources, `rocblas-7.1.1-7.fc44.x86_64.rpm`
  ([Fedora Koji](https://kojipkgs.fedoraproject.org/packages/rocblas/7.1.1/7.fc44/x86_64/rocblas-7.1.1-7.fc44.x86_64.rpm),
  288,786,821 bytes, SHA-256 `6b16886d51af298be5bf0de6983ce2bd099ef5149fae9ae32b7f7a735a87832a`;
  [source RPM](https://kojipkgs.fedoraproject.org/packages/rocblas/7.1.1/7.fc44/src/rocblas-7.1.1-7.fc44.src.rpm);
  upstream [ROCm/rocm-libraries](https://github.com/ROCm/rocm-libraries)), unmodified. The package
  states MIT AND BSD-3-Clause, Copyright (C) Advanced Micro Devices, Inc.; its `LICENSE.md`, which
  ships beside the files, is word for word the rocBLAS licence in "ROCm 7.2 device code notices"
  below. CI checks the RPM and every file against `packaging/linux/rocblas-gfx906.json`
  (`scripts/fetch_rocblas_gfx906.py`).
- **Windows DirectML engine** — ONNX and `ml_dtypes` are Apache-2.0. ONNX Runtime is MIT and
  ships its own third-party notices. The DirectML build uses ONNX 1.22.0, ONNX Runtime DirectML
  1.24.4 and Torch 2.15.0 CPU for loading and conversion. The provider DLLs
  keep their shipped terms, and the license and notice files are included in the frozen worker.
- **Windows AMD ROCm engine** (Windows ROCm Labs edition, `windows-x86_64-rocm`) — AMD's
  PyTorch 2.15.0 and torchvision 0.29.2 builds for ROCm 10.2.0 (PyTorch BSD-3-Clause) and AMD's
  ROCm 10.2.0 runtime from the `rocm-sdk-core`, `rocm-sdk-libraries` and `rocm-sdk-device-gfx*`
  wheels of <https://stable.repo.amd.com/rocm/whl-next/>, built by TheRock
  `9a27442c51d1857d642a0990bdd5de19a55226aa`: the HIP runtime and HIPRTC (CLR, MIT), rocm-kpack
  (MIT, with Zstandard linked in, see "Zstandard BSD notice"), Comgr (Apache-2.0 WITH
  LLVM-exception and the legacy University of Illinois/NCSA licence), the ROCm Device Libraries
  bitcode (NCSA), rocBLAS, hipBLAS, hipBLASLt, MIOpen with Composable Kernel, hipDNN, rocFFT,
  hipFFT, rocRAND, hipRAND, rocSPARSE, hipSPARSE, hipSOLVER and origami (MIT; MIOpen's licence adds
  Apache-2.0 and BSD-2-Clause files, rocFFT's and hipFFT's add CLI11's BSD-3-Clause, hipBLAS's adds
  LAPACK's BSD-3-Clause), rocSOLVER (BSD-2-Clause, with LAPACK and MAGMA BSD-3-Clause terms),
  OpenBLAS with its reference LAPACK (BSD-3-Clause), the compiled GPU kernels of these libraries
  for `gfx1030`, `gfx1100`, `gfx1101`, `gfx1102`, `gfx1200` and `gfx1201`, and AOTriton 0.14.2b
  (MIT). The wheels carry no licence files apart from Comgr's and hipcc's, so the engine ships
  each project's licence file at the commit AMD built from in `_internal/licenses/windows-rocm/`
  (sources and commits in its `README.md`). The engine leaves out what nothing in it loads: the
  LLVM compiler toolchain, rocDecode with its VA-API layer and Mesa's VA-on-D3D12 driver, the
  OpenCL runtime, the 64-bit-integer OpenBLAS, AMD's test plugins, headers and import libraries.
  AMD's `torch_cpu.dll` imports Microsoft's LLVM OpenMP runtime `libomp140.x86_64.dll`, which
  Microsoft does not allow to be redistributed (Visual Studio lists it under `debug_nonredist`),
  so the engine ships LLVM's own OpenMP runtime 23.1.7 under that file name instead
  (conda-forge `llvm-openmp-23.1.7-ha52be66_0`, SHA-256
  `1061b2e62b871b6b4849ec434ebd0f51381a399bf74ee83af57cefd4acd947a5`, Apache-2.0 WITH
  LLVM-exception, licence in `_internal/llvm-openmp/LICENSE.TXT`). PyTorch's own `liblzma.dll`
  (XZ Utils 5.8.1, 0BSD) and `uv.dll` (libuv, MIT) ship as in the wheel. The edition also
  carries the Windows DirectML engine's ONNX Runtime DirectML 1.24.4 and DirectML for the AMD GPUs
  ROCm does not serve; their terms are under "Windows DirectML engine". No AMD driver is included.
- **Windows ARM64 Snapdragon (QNN) Labs engine (not shipped in 0.8.0; withheld)** — Kept in
  source and `requirements/locks/windows-arm64-qnn.txt` only; no Windows ARM64 package is
  distributed in 0.8.0 (see `ci/tauri-targets.json` `withheld_targets` and
  `docs/licensing-media.md`). The lock pins ONNX 1.23.2 (Apache-2.0), ONNX Runtime 1.31.1
  (MIT), Torch 2.13.0 CPU (whose `win_arm64` wheel also carries Arm Performance Libraries,
  `armpl_lp64.dll`, without a license file in the wheel), and `onnxruntime-qnn` 2.9.0
  (<https://github.com/onnxruntime/onnxruntime-qnn/releases/tag/v2.9.0>), where the plugin
  wrapper is MIT (`LICENSE`) while the bundled Hexagon HTP and QNN runtime libraries are under
  Qualcomm's proprietary QTI AI Stack License (`Qualcomm_LICENSE.pdf`: terminable at will,
  distributor indemnity, no reverse engineering). Neither proprietary runtime is covered by
  `LICENSE-EXCEPTIONS`.
- **Intel GPUs and NPUs through OpenVINO** (every x86-64 Windows and Linux edition except Linux
  Intel XPU) —
  `onnxruntime-ep-openvino` 1.8.1 is MIT and carries its own OpenVINO runtime (Apache-2.0),
  oneTBB (Apache-2.0) and hwloc 2.9.3 (BSD-3-Clause, reproduced below). Its
  `third-party-programs.txt`, listing ONNX Runtime and nlohmann/json (MIT) and OpenVINO, ONNX,
  flatbuffers, opencv_contrib and a TensorFlow allocator (Apache-2.0), is included in the frozen
  worker. The Linux CPU, CUDA, CUDA 12 (Legacy) and ROCm editions and Windows CPU and CUDA
  editions also ship ONNX 1.23.2 (Apache-2.0) and ONNX Runtime 1.31.1 (MIT) for model conversion
  (Windows DirectML and Windows ROCm ship ONNX 1.22.0 and ONNX Runtime DirectML 1.24.4). The Linux CPU edition
  bundles Ubuntu 22.04's OpenCL ICD loader
  `libOpenCL.so.1` (ocl-icd 2.2.14, BSD-2-Clause, reproduced below), which finds the system's
  GPU driver; the driver itself comes from the system and is not distributed.
  CUDA provider candidate builds can use ONNX Runtime GPU 1.32.0 (Microsoft, MIT), with its
  embedded LICENSE and ThirdPartyNotices.txt. The CUDA provider uses the CUDA 13 and cuDNN 9
  libraries already supplied by PyTorch. The TensorRT provider and TensorRT runtime are excluded.
  The standard release locks retain ONNX Runtime CPU until the CUDA quality and speed gates pass.
  The Intel Mac (macOS x86-64 Labs) edition ships ONNX Runtime 1.23.2 (Microsoft, MIT,
  [LICENSE](https://github.com/microsoft/onnxruntime/blob/v1.23.2/LICENSE)) with its bundled
  `ThirdPartyNotices.txt` and `LICENSE`, and without the OpenVINO or DirectML plugins.
- **Intel OpenMP and oneMKL (PyTorch x86-64 builds)** — PyTorch's Windows editions (CPU,
  DirectML, CUDA and Intel XPU) bundle the Intel(R) OpenMP* Runtime Library
  (`_internal/torch/lib/libiomp5md.dll` and `_internal/torch/lib/libiompstubs5md.dll`,
  Copyright (C) 1997-2025, Intel Corporation) under the
  [Intel End User License Agreement for Developer Tools](https://www.intel.com/content/www/us/en/developer/articles/license/end-user-license-agreement.html)
  (Version August 2024; [`intel-openmp`](https://pypi.org/project/intel-openmp/)). Under
  Section 2.1.D(2) of that agreement (*"Any Redistributables provided to You by Intel in
  Executable Code can only be distributed (i) in Executable Code, and (ii) subject to a
  license agreement that prohibits reverse engineering, decompiling or disassembly of those
  Redistributables"*), those two files remain under Intel's terms (covered for AGPL
  combination by `LICENSE-EXCEPTIONS`): title stays with Intel or its suppliers; they are
  distributed in executable/object form only and solely as incorporated in LocalSR, may not
  be separated for stand-alone use, may not be modified or altered (including during
  execution) or reverse engineered, decompiled or disassembled, and Intel's copyright and
  proprietary notices must not be removed or altered; LocalSR is not certified, guaranteed or
  endorsed by Intel. Under Section 6.1, Intel disclaims all warranties of any kind (express,
  implied or statutory, including merchantability, fitness for any particular purpose and
  non-infringement) and assumes no liability. As required by Section 7.3, Intel's limitations
  of liability in Section 7 are conveyed to and binding upon every end user who acquires
  these files: Intel will not be liable for any loss of revenue, loss of actual or
  anticipated profits, loss of the use of money, loss of anticipated savings, loss of
  business, loss of opportunity, loss of goodwill, loss of use of the software, loss of
  reputation, loss of, damage to, or corruption of data, or any indirect, incidental, special
  or consequential loss or damage however caused (whether foreseen, foreseeable, known or
  otherwise); and Intel's total cumulative liability, including for direct damages for claims
  relating to these files (whether for breach of contract, negligence or any other reason),
  will not exceed $100. Under Section 11, these files are Commercial Items / commercial
  computer software provided to U.S. Government end users with only the same rights granted
  to all other end users under these terms. PyTorch's x86-64 CPU library (`torch_cpu`) also
  statically links Intel oneAPI Math Kernel Library (oneMKL, Copyright (C) Intel Corporation)
  under the Intel Simplified Software License (Version October 2022), reproduced below.
  On the Intel Mac (macOS x86-64 Labs) edition, `torch-2.2.2-cp311-none-macosx_10_9_x86_64.whl`
  bundles Intel's OpenMP* Runtime Library (`_internal/torch/lib/libiomp5.dylib` and
  `_internal/functorch/.dylibs/libiomp5.dylib`, Intel(R) OMP version 5.0.20220623, Intel(R) C++
  Compiler Classic 2021.4 build, Copyright (C) 1997-2022, Intel Corporation;
  [`intel-openmp` 2022.1.0](https://pypi.org/project/intel-openmp/2022.1.0/)) under the Intel
  End User License Agreement for Developer Tools (Version October 2021, the text that wheel
  ships; its clauses match the Version August 2024 named above) on the same end-user terms stated above
  (Section 2.1.D(2) executable-only distribution as part of LocalSR with no modification,
  reverse engineering, decompiling or disassembly; Section 6.1 warranty disclaimer; Section 7.3
  binding limitation of liability including the $100 cumulative cap and exclusion of indirect,
  incidental, special, consequential and data-loss damages; Section 11 U.S. Government
  commercial software rights; covered for AGPL combination by `LICENSE-EXCEPTIONS`), and
  statically links Intel Math Kernel Library (MKL / oneMKL, `BLAS_INFO=mkl`, `LAPACK_INFO=mkl`,
  Copyright (C) Intel Corporation) into `libtorch_cpu.dylib` under the Intel Simplified Software
  License (Version October 2022, reproduced below); PyTorch's wheel `LICENSE` does not cover
  either Intel component.
- **Intel XPU oneAPI runtime (Linux Intel XPU Labs edition)** — The Linux Tier B edition for
  Intel Arc and Core Ultra GPUs (Labs) bundles a minimal, explicitly allowlisted set of Intel
  oneAPI runtime libraries required by PyTorch XPU, unmodified and verified byte-identical to
  their upstream wheel `RECORD` SHA-256 hashes (all covered for AGPL combination by
  `LICENSE-EXCEPTIONS`):
  - *Intel End User License Agreement for Developer Tools (Version August 2024)*
    ([official text](https://www.intel.com/content/www/us/en/developer/articles/license/end-user-license-agreement.html);
    bundled under `licenses/intel/`): `libsycl.so.9` (`intel-sycl-rt`), `libur_loader.so.0`,
    `libur_adapter_level_zero.so.0`, `libur_adapter_level_zero_v2.so.0`, and
    `libur_adapter_opencl.so.0` (`intel-cmplr-lib-ur`), and `libimf.so`, `libintlc.so.5`,
    `libirng.so`, and `libsvml.so` (`intel-cmplr-lib-rt`). Under Section 2.1.D(2) of that
    agreement (*"Any Redistributables provided to You by Intel in Executable Code can only be
    distributed (i) in Executable Code, and (ii) subject to a license agreement that prohibits
    reverse engineering, decompiling or disassembly of those Redistributables"*), these files
    remain under Intel's terms: title stays with Intel or its suppliers (Section 5); they are
    distributed in executable/object form only and solely as incorporated in LocalSR
    (Section 2.1.D(1)), may not be separated for stand-alone use, may not be modified or altered
    (including during execution, Section 3.1(iv)) or reverse engineered, decompiled or
    disassembled (Section 3.1(v)), and Intel's copyright and proprietary notices must not be
    removed or altered (Section 3.1(viii), Section 5); LocalSR is not certified, guaranteed or
    endorsed by Intel (Section 2.1.D(4)(ii)–(iii)). Under Section 6.1, Intel disclaims all
    warranties of any kind (express, implied or statutory, including merchantability, fitness
    for any particular purpose and non-infringement) and assumes no liability. As required by
    Section 7.3, Intel's limitations of liability in Section 7 are conveyed to and binding upon
    every end user who acquires these files: Intel will not be liable for any loss of revenue,
    loss of actual or anticipated profits, loss of the use of money, loss of anticipated
    savings, loss of business, loss of opportunity, loss of goodwill, loss of use of the
    software, loss of reputation, loss of, damage to, or corruption of data, or any indirect,
    incidental, special or consequential loss or damage however caused (whether foreseen,
    foreseeable, known or otherwise); and Intel's total cumulative liability, including for
    direct damages for claims relating to these files (whether for breach of contract,
    negligence or any other reason), will not exceed $100. Under Section 11, these files are
    Commercial Items / commercial computer software provided to U.S. Government end users with
    only the same rights granted to all other end users under these terms.
  - *Intel Simplified Software License (Version October 2022)* (reproduced verbatim below and
    bundled under `licenses/intel/`): `libmkl_core.so.3`, `libmkl_intel_lp64.so.3`,
    `libmkl_gnu_thread.so.3`, CPU ISA dispatch libraries (`libmkl_def.so.3`, `libmkl_mc3.so.3`,
    `libmkl_avx2.so.3`, `libmkl_avx512.so.3`, `libmkl_avx10.so.3`, `libmkl_vml_def.so.3`,
    `libmkl_vml_mc3.so.3`, `libmkl_vml_avx2.so.3`, `libmkl_vml_avx512.so.3`,
    `libmkl_vml_avx10.so.3`, `libmkl_vml_cmpt.so.3`), `libmkl_sycl_blas.so.6`,
    `libmkl_sycl_dft.so.6`, and `libmkl_sycl_lapack.so.6` (`mkl`, `onemkl-sycl-blas`,
    `onemkl-sycl-dft`, `onemkl-sycl-lapack`, Copyright (C) Intel Corporation), and
    `libccl.so.2` (`oneccl`, Intel(R) oneAPI Collective Communications Library: Copyright (C)
    2016 Intel Corporation). Redistributed in binary form without modification; no reverse
    engineering, decompilation, disassembly, or alteration (including during execution) is
    permitted.
  - *Unified Memory Framework (`umf`, `libumf.so.1`)* — Apache-2.0 with LLVM exceptions
    (bundled under `licenses/intel/umf/`).
  - *Intel Profiling Tools Interface (`intel-pti`, `libpti_view.so.1`) and `pyzes`* — MIT
    License (Copyright (c) Intel Corporation; Copyright (C) 2026 Intel Corporation; bundled
    under `licenses/intel/intel-pti/` and `pyzes-*.dist-info/licenses/`).
  - *Portable Hardware Locality (`hwloc`, `libhwloc.so.15`, bundled via `tcmlib`)* —
    BSD-3-Clause (reproduced below and bundled under `licenses/intel/tcmlib/`).
  - *System driver and OpenCL loader:* The Linux Intel GPU driver and Level Zero loader
    (`libze_loader.so.1`) come from the user's operating system and are not distributed by
    LocalSR; without them, LocalSR falls back to CPU/OpenVINO. Intel's CPU OpenCL runtime
    (`intel-opencl-rt`) is excluded; Ubuntu 22.04's `ocl-icd` OpenCL ICD loader
    (`libOpenCL.so.1`, BSD-2-Clause, reproduced below) is used instead.
- **Intel XPU oneAPI runtime (Windows Intel XPU Labs edition)** — The Windows Tier B edition
  for Intel Arc and Core Ultra GPUs (Labs, `windows-x86_64-xpu`, PyTorch 2.15.0+xpu) bundles a
  minimal, explicitly allowlisted set of Intel oneAPI runtime DLLs required by PyTorch XPU in
  `_internal/Library/bin/`, unmodified and verified byte-identical to their upstream
  `win_amd64` wheel `RECORD` SHA-256 hashes (all covered for AGPL combination by
  `LICENSE-EXCEPTIONS`):
  - *Intel End User License Agreement for Developer Tools (Version August 2024)*
    ([official text](https://www.intel.com/content/www/us/en/developer/articles/license/end-user-license-agreement.html);
    shipped as `LICENSE.txt` in each wheel's `*.dist-info/` folder in the engine): `sycl9.dll` (`intel-sycl-rt` 2026.1.2),
    `ur_win_proxy_loader.dll`, `ur_loader.dll`, `ur_adapter_level_zero.dll` and
    `ur_adapter_opencl.dll` (`intel-cmplr-lib-ur` 2026.1.2), and `ur_adapter_level_zero_v2.dll`
    and `libmmd.dll` (`intel-cmplr-lib-rt` 2026.1.2). These files carry the same end-user terms
    as the Linux Intel XPU runtime above: title stays with Intel or its suppliers; they are
    distributed in executable/object form only and solely as incorporated in LocalSR, may not
    be separated for stand-alone use, may not be modified or altered (including during
    execution) or reverse engineered, decompiled or disassembled, and Intel's copyright and
    proprietary notices must not be removed or altered; LocalSR is not certified, guaranteed or
    endorsed by Intel. Under Section 6.1, Intel disclaims all warranties of any kind (express,
    implied or statutory, including merchantability, fitness for any particular purpose and
    non-infringement) and assumes no liability. As required by Section 7.3, Intel's limitations
    of liability in Section 7 are conveyed to and binding upon every end user who acquires these
    files: Intel will not be liable for any loss of revenue, loss of actual or anticipated
    profits, loss of the use of money, loss of anticipated savings, loss of business, loss of
    opportunity, loss of goodwill, loss of use of the software, loss of reputation, loss of,
    damage to, or corruption of data, or any indirect, incidental, special or consequential loss
    or damage however caused (whether foreseen, foreseeable, known or otherwise); and Intel's
    total cumulative liability, including for direct damages for claims relating to these files
    (whether for breach of contract, negligence or any other reason), will not exceed $100.
    Under Section 11, these files are Commercial Items / commercial computer software provided
    to U.S. Government end users with only the same rights granted to all other end users under
    these terms.
  - *Intel Simplified Software License (Version October 2022)* (reproduced verbatim below and
    shipped as `LICENSE.txt` in each wheel's `*.dist-info/` folder): `mkl_core.3.dll`, `mkl_tbb_thread.3.dll`, the CPU ISA
    dispatch libraries (`mkl_def.3.dll`, `mkl_mc3.3.dll`, `mkl_avx2.3.dll`, `mkl_avx512.3.dll`,
    `mkl_avx10.3.dll`, `mkl_vml_def.3.dll`, `mkl_vml_mc3.3.dll`, `mkl_vml_avx2.3.dll`,
    `mkl_vml_avx512.3.dll`, `mkl_vml_avx10.3.dll`, `mkl_vml_cmpt.3.dll`), `mkl_sycl_blas.6.dll`,
    `mkl_sycl_dft.6.dll` and `mkl_sycl_lapack.6.dll` (`mkl`, `onemkl-sycl-blas`,
    `onemkl-sycl-dft`, `onemkl-sycl-lapack` 2026.1.0, Copyright (C) Intel Corporation), and
    `tbb12.dll` (`tbb` 2023.1.0, oneAPI Threading Building Blocks, © 2005-2025 Intel
    Corporation, © 2026 UXL Foundation Contributors), which oneMKL's SYCL libraries thread with.
    Redistributed in binary form without modification; no reverse engineering, decompilation,
    disassembly, or alteration (including during execution) is permitted.
  - *Unified Memory Framework (`umf` 1.1.0, `umf.dll`)* — Apache-2.0 with LLVM exceptions
    (bundled under `licenses/intel/umf/` and in `umf-1.1.0.dist-info/`).
  - *Intel Profiling Tools Interface (`intel-pti` 1.1.0, `pti_view-1.dll`)* — MIT License
    (Copyright (C) Intel Corporation; bundled under `licenses/intel/intel-pti/`).
  - *Portable Hardware Locality (`hwloc`, `libhwloc-15.dll`, bundled via `tcmlib` 1.5.0)* —
    BSD-3-Clause (reproduced below and bundled under `licenses/intel/tcmlib/`).
  - *DirectML fallback:* the edition also carries ONNX Runtime DirectML 1.24.4 (MIT) with
    Microsoft DirectML (`DirectML.dll`, Microsoft's redistributable licence), as in the Windows
    DirectML engine above, so GPUs that the XPU route cannot run on use DirectML. It does not
    carry the OpenVINO plugin.
  - *System driver and OpenCL loader:* the Intel GPU driver, its Level Zero loader
    (`ze_loader.dll`) and the OpenCL ICD loader (`OpenCL.dll`) come from the user's Windows
    installation and are not distributed by LocalSR. Intel's CPU OpenCL runtime
    (`intel-opencl-rt`) and the `intel-openmp` wheel are excluded; PyTorch's own
    `libiomp5md.dll` is used (see "Intel OpenMP and oneMKL" above).
- **macOS system codecs** — `localsr-media` links Apple's AVFoundation, CoreMedia, CoreVideo and
  VideoToolbox frameworks, which are part of macOS and not distributed by LocalSR. It adds no
  third-party code to the package.
- **Windows system codecs** — `localsr-media.exe` uses Windows Media Foundation, Direct3D 11,
  DXGI and COM from the host operating system. Windows and the installed graphics drivers
  provide the codec transforms. LocalSR distributes its own helper and no Windows codec
  implementation or HEVC extension.
- **Media hardware dispatchers** — NVIDIA nv-codec-headers n13.0.19.0, AMD AMF 1.4.36
  (SDK headers), Intel libvpl 2.16.0, libva 2.23.0 and libdrm 2.4.130 are MIT-licensed.
  The pinned archive digests and URLs are in `packaging/ffmpeg/sources.json`.
  Windows builds apply Intel's upstream [MinGW compatibility patch](https://github.com/intel/libvpl/commit/412c5cffe3022d5ebb8a955c3b30afe7bd2e3929)
  to libvpl 2.16.0. Its digest, source URL and patch are recorded in the corresponding-source bundle.
  The LGPL PyAV/FFmpeg runtime includes header-derived dispatch code and the applicable
  dispatch libraries. The corresponding-source bundle and wheel licence directory carry
  the upstream notices. GPU drivers and their codec implementations are supplied by the
  user's system. Apple's VideoToolbox and Windows D3D11VA are operating-system interfaces.
- **Spandrel** — MIT license.
- **Media runtime policy** — LocalSR bundles only royalty-free or patent-expired media formats
  and LGPL-2.1-or-later or permissively licensed media code. The exact allowlist is
  `packaging/ffmpeg/codec-policy.json`; release builds fail if a bundled component is outside it.
  H.264, HEVC, AAC, VC-1/WMV, MPEG-4 Part 2 and similar patent-licensed formats are not
  implemented by any LocalSR binary. Users may select an FFmpeg they installed themselves; that
  separate program is not distributed, bundled, downloaded or linked by LocalSR.
- **PyAV / FFmpeg** — PyAV is BSD-3-Clause. This software uses libraries from the FFmpeg project
  under the LGPLv2.1; LocalSR does not own FFmpeg. The bundled FFmpeg 8.1.2 is built by
  `packaging/ffmpeg/build_lgpl_media.py` without `--enable-gpl`, `--enable-nonfree` or
  `--enable-version3`, as shared libraries that can be replaced. It includes dav1d 1.5.3
  (BSD-2-Clause), SVT-AV1 4.1.0 (BSD-3-Clause-Clear with the AOMedia Patent License 1.0),
  libvpx 1.16.0 (BSD-3-Clause with the WebM additional IP rights grant) and Opus 1.6.1
  (BSD-3-Clause with its royalty-free patent licenses); on Windows, the media runtime also
  bundles MSYS2's `libwinpthread-1.dll` (mingw-w64 winpthreads, MIT and BSD-3-Clause) and zlib
  (zlib License). The codec and winpthreads notices are reproduced below and bundled in
  `av-*.dist-info/licenses/`. The exact source archives, configure line, applicable patches and
  rebuild/relinking instructions are published with every download as corresponding source.
- **OpenCV runtime** — OpenCV 4.10.0 (`opencv-python-headless` 4.10.0.84) is Apache-2.0 and is
  used for CPU face detection, SeedVR2's drawing helpers, image filtering/resampling, optical flow
  and stabilisation, Telea inpainting (`photo`), and 16-bit PNG I/O (`imgcodecs`). It is built from
  the pinned `opencv-python-headless` source archive by `scripts/build_macos_face_runtime.py` with
  FFmpeg, GStreamer, camera and window-system backends disabled, and with every image codec except
  PNG (JPEG, TIFF, WebP, OpenJPEG, JasPer, OpenEXR, AVIF, HDR, Sun raster, PxM, PFM, GDAL, GDCM)
  disabled, so it contains no video codecs. Its PNG support statically bundles OpenCV's third-party
  **libpng** (`1.6.43`, PNG Reference Library License version 2) and **zlib** (`1.3.1`, zlib
  License), alongside its bundled protobuf (BSD-3-Clause), flatbuffers (Apache-2.0) and ittnotify.
  Their upstream license texts ship in `cv2/LICENSE-3RD-PARTY.txt` (and
  `opencv_python_headless-*.dist-info/licenses/LICENSE-3RD-PARTY.txt`), and their source lives inside
  the pinned OpenCV source archive in the corresponding-source bundle (`opencv/`). Windows packages
  never include OpenCV's FFmpeg plugin.
- **PNG export (zlib-ng)** — every edition ships `zlib-ng` 1.1.0 (python-zlib-ng,
  <https://pypi.org/project/zlib-ng/1.1.0/>), whose extension module statically links
  **zlib-ng** 2.3.3. LocalSR uses it unmodified to deflate large PNG results on Linux and
  Windows (macOS uses the zlib-ng library inside Pillow). The binding is under the Python
  Software Foundation License Version 2 (`PSF-2.0`, reproduced below for CPython; the
  binding's copy, which differs only in its copyright years, ships in
  `zlib_ng-1.1.0.dist-info/licenses/LICENSE`;
  <https://github.com/pycompression/python-zlib-ng/blob/v1.1.0/LICENSE>), and zlib-ng is under
  the zlib License (reproduced below and shipped as `zlib_ng/zlib-ng/LICENSE.md`;
  <https://github.com/zlib-ng/zlib-ng/blob/2.3.3/LICENSE.md>).
- **Linux AppImage media playback** — WebKitGTK plays media through GStreamer. Only the plugins
  listed in `scripts/build_tauri_preview.py` (`LINUX_GSTREAMER_PLUGIN_ALLOWLIST`) are distributed;
  the GStreamer libav, x264, openh264 and AAC plugins and their host FFmpeg libraries are removed.
- **Linux AppImage runtime** — every Linux AppImage uses the pinned `AppImage/type2-runtime`
  release `20251108` (commit `dd6cebedcbddde9c82f89b011e8e1d40b6e43868`, MIT, Copyright (c)
  2004-23 probonopd; pinned by SHA-256 in `packaging/linux/appimage-runtime.json`). That runtime
  executable statically links **libfuse** 3.15.0 (LGPL-2.1, patched with
  `patches/libfuse/mount.c.diff` from `type2-runtime` `20251108`, upstream source at
  <https://github.com/libfuse/libfuse/releases/download/fuse-3.15.0/fuse-3.15.0.tar.xz>),
  **squashfuse** 0.5.2 (BSD-2-Clause, reproduced below, upstream source at
  <https://github.com/vasi/squashfuse/archive/0.5.2.tar.gz>), **musl libc** (MIT), **libzstd**
  (BSD-3-Clause, reproduced below), and **zlib** (zlib License). The exact source archives for
  `type2-runtime` `20251108` (including `patches/libfuse/mount.c.diff`), `libfuse` 3.15.0 and
  `squashfuse` 0.5.2 are registered in `packaging/extra-sources.json` and included in every Linux
  AppImage corresponding-source bundle under `extra-sources/appimage-runtime/`,
  `extra-sources/libfuse/` and `extra-sources/squashfuse/`. The `type2-runtime` MIT notice is
  reproduced below.
- **TIFF compression** — the `deflate` wheel (MIT) with libdeflate (MIT, reproduced below) is bundled on
  every desktop platform.
- **RAW images** — rawpy is MIT; the bundled LibRaw (0.22.2 via rawpy 0.28.0 on macOS arm64,
  and in the withheld Windows ARM64 lock; 0.22.1 via rawpy 0.27.1 on Linux x86_64 and Windows
  x86_64; 0.21.4 via rawpy 0.25.1 on macOS x86_64 Labs) is provided under LGPL-2.1 or CDDL-1.0
  (LGPL-2.1 chosen). The macOS runtime also uses
  libjpeg-turbo, JasPer and
  LittleCMS under their retained upstream terms. The optional LibRaw GPL
  demosaic packs are disabled. Matching rawpy/LibRaw source accompanies each
  platform's source bundle (upstream `LibRaw-0.21.4.tar.gz` on macOS x86_64 Labs because
  rawpy 0.25.1 published no PyPI sdist), together with the upstream macOS build recipe on macOS.
- **DNG output** — LocalSR writes Linear DNG files with its own code, from Adobe's published
  Digital Negative specification; it uses no part of the Adobe DNG SDK. This product includes DNG
  technology under license by Adobe. Adobe's patent licence for the specification is royalty-free
  for software that reads or writes DNG files and asks for this notice in the source and the
  documentation (`src/localsr/core/dng_writer.py`, `docs/metadata.md`).
- **Corresponding source** — `scripts/build_source_bundle.py` assembles the source, build
  instructions and license texts for each binary from that binary's file inventory, and the
  bundle is published next to the download. Alpha packages before 0.1.0 used a different media
  runtime, described in their release notes. See `docs/licensing-media.md`.
- **Face Landmarker bundle** (Faces): Apache-2.0, Google (MediaPipe). The BlazeFace short-range
  detector and the 478-point face mesh in `face_landmarker.task`; downloaded on demand from
  Google's pinned model storage with an exact size and SHA-256 rather than bundled in the
  application, and read with OpenCV (no MediaPipe code is included). Model cards:
  https://ai.google.dev/edge/mediapipe/solutions/vision/face_landmarker.
- **LocalSR Faces** (`localsr_faces_x1`, Faces · Labs) — NAFNet width 32 weights trained by
  LocalSR on public-domain photographs of long-dead sitters and Z-Image-Turbo (Apache-2.0)
  synthetic faces (no FFHQ or face-recognition model), under the PolyForm Shield License 1.0.0
  (see `HerRei/localsr-app-models` NOTICE.md; NAFNet architecture MIT). Optional
  checksum-pinned download from `HerRei/localsr-app-models` release `v1`, not included in
  installers. See `docs/model-licenses.md`.
- **LocalSR Live ×2** (`localsr_live_x2_v1`, Video · Labs) — PULSE ×2 weights trained by
  LocalSR under the PolyForm Shield License 1.0.0, an optional checksum-pinned download from
  `HerRei/localsr-app-models` `v2`, not included in installers. Trained on frames from REDS by
  Seungjun Nah et al. ("NTIRE 2019 Challenge on Video Deblurring and Super-Resolution: Dataset
  and Study", CVPR Workshops 2019), licensed under CC BY 4.0
  (https://creativecommons.org/licenses/by/4.0/), and on public-domain NTIA/ITS HDTV test
  sequences and NASA video. See `docs/model-licenses.md`.
- **MI-GAN inpainting model** (Dust & scratches): MIT, copyright 2024 Picsart AI Research
  (PAIR); an optional download pinned by size and SHA-256 from the first author's ONNX
  conversion, not included in installers. Source: https://github.com/Picsart-AI-Research/MI-GAN.
- **HVI-CIDNet low-light model** (Low light, Labs): MIT, copyright 2024 Fediory Feng; an
  optional download pinned by size and SHA-256 from Fediory/HVI-CIDNet-Generalization on Hugging
  Face, not included in installers, and run through Spandrel's HVI-CIDNet architecture. Source:
  https://github.com/Fediory/HVI-CIDNet.
- **TreeNet RAW denoise (Labs).**

  Copyright 2025 rymuelle (RawForge).

  | Sensor | RawForge release asset | Bytes | SHA-256 |
  | --- | --- | ---: | --- |
  | Bayer | `ShadowWeightedL1.onnx` | 10,073,980 | `76a07047a33dba3fa27330cec483b43bb57ecb1c1f10db8d979355ce110e34c9` |
  | X-Trans | `xtrans_fixed_exposure_no_conditioning_400.onnx` | 9,996,092 | `51c47cfcda0170ebb8d83ee76b92748016cb81a85ab811ab92af1cd0e1a20f55` |

  Ryan Mueller (rymuelle, the repository owner) confirmed on 2026-11-08 that the MIT licence covers exactly
  these two files, answering the RedLnx developer's question in
  [RawForge issue #15](https://github.com/rymuelle/RawForge/issues/15#issuecomment-6728062172)
  ([archived copy](https://web.archive.org/web/20261213165254/https://api.github.com/repos/rymuelle/RawForge/issues/comments/6728062172)):
  “Yes, they are covered by the MIT license. Please make use of them!”

  Licence: [MIT](https://github.com/rymuelle/RawForge/blob/main/LICENSE), “Copyright (c) 2025 rymuelle”.

  LocalSR downloads both files directly from the author's
  [`onnx_v1.0.0` release](https://github.com/rymuelle/RawForge/releases/tag/onnx_v1.0.0) and
  checks their size and SHA-256. LocalSR does not redistribute them. Mirroring would need the
  training-data question settled first.

  TreeNet by Ryan Mueller (RawForge), MIT; trained on RawNIND (CC BY-SA 4.0)

  The [RawForge README](https://github.com/rymuelle/RawForge#acknowledgments) thanks Benoit Brummer and
  Christophe De Vleeschouwer for the [Raw Natural Image Noise Dataset](https://doi.org/10.14428/DVN/DEQCIM)
  (RawNIND, Open Data @ UCLouvain, V1) and the authors of [NAFNet](https://doi.org/10.48550/arXiv.2208.04677).
  The author's training code downloads RawNIND
  ([`download_rawnind.sh`](https://github.com/rymuelle/Restorer/blob/feature/mps/download_rawnind.sh)).
  RawNIND's Dataverse record licenses it under [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/).
  Its attribution and share-alike conditions apply when the dataset, or material adapted from it, is shared.
  LocalSR shares neither RawNIND nor these files, and names RawNIND as a courtesy. Whether weights trained
  on CC BY-SA data are adapted material is legally unsettled, so LocalSR does not mirror them.

- **Kandinsky ImageSR 2.0** (Labs photo model): pipeline and baked transformer code adapted
  from kandinsky-image-sr 1.1.1, MIT, copyright 2026 kandinskylab and 2026 gen-ai-team, vendored
  in `src/localsr/image_models/kandinsky_sr` with its `LICENSE` and `NOTICE.md`; it builds on the
  Kandinsky 5 blocks of Diffusers (Apache-2.0). The transformer weights (MIT, Kandinsky Lab) and
  the FLUX.1-schnell VAE (Apache-2.0, Black Forest Labs) are optional downloads pinned by size
  and SHA-256, not included in installers. Source: https://github.com/kandinskylab/kandinsky-image-sr.
  The Apple Silicon MLX backend derives its rotated 8-bit cache from the existing 4,243,504,000-byte
  GGUF at revision `c81ed13a3095b61319473e1c32ae620e0a68db9d`, SHA-256
  `4e56a9da4e37f0114283d2a62bdcf240a7047a3e2252d9fd73568b8f4aff5ac7`. The cache inherits the
  transformer's MIT license. The MLX implementation uses the published ConvRot method and the
  existing Apple MLX runtime. The INT8 variant (AMD ROCm only) downloads the official MIT INT8
  ConvRot transformer (4,002,479,920 bytes, SHA-256
  `0235bdb16fa3c6c1169975b247f70f52127ceecae76b58399955a2172ddaf084`) and runs it with LocalSR's
  own Triton kernels and PyTorch's `torch._int_mm`; no third-party kernel is bundled.
  Model provenance and reference releases are listed in
  [model licenses](docs/model-licenses.md#kandinsky-imagesr-20-kandinsky_imagesr_2_q8-kandinsky_imagesr_2_bf16-kandinsky_imagesr_2_int8--labs).
- **Kandinsky ImageSR 2.0 Flash** (Labs photo model): adapted from kandinsky-image-sr
  1.2.0 (MIT, copyright 2026 kandinskylab and gen-ai-team). The reference wheel,
  `python/kandinsky_image_sr-1.2.0-py3-none-any.whl` (29,172 bytes, SHA-256
  `f72576fed4d05af863aa91ae14290848c02b753da9ec3f200910512863455cea`), ships in the
  [Flash release](https://huggingface.co/kandinskylab/Kandinsky-ImageSR-2.0-Flash/tree/18fa6a871d88c80bc02c92cfe36e8d8eaf98bff6).
  The optional model downloads are:
  - Q8 transformer (MIT, Kandinsky Lab), `Kandinsky-ImageSR-2.0-Flash-Q8_0.gguf`
    from the [pinned GGUF release](https://huggingface.co/kandinskylab/Kandinsky-ImageSR-2.0-Flash-GGUF/tree/4c1adf1eac12d9a48734c28583c834aa9fb77a6d),
    2,198,999,776 bytes, SHA-256 `44cc74a132d8f06a570b2ec6954d8542772bf0b54e9314bf576a871991af80b9`.
  - Shared FLUX.1-schnell VAE (Apache-2.0, Black Forest Labs),
    `vae/diffusion_pytorch_model.safetensors` from the
    [pinned ImageSR release](https://huggingface.co/kandinskylab/Kandinsky-ImageSR-2.0/tree/7b97cf49816622f60b1b5282dab0e1d24b553171),
    167,666,902 bytes, SHA-256 `f5b59a26851551b67ae1fe58d32e76486e1e812def4696a4bea97f16604d40a3`.
  - TAEF1 (MIT, Ollin Boer Bohan), `diffusion_pytorch_model.safetensors` from the
    [pinned TAEF1 release](https://huggingface.co/madebyollin/taef1/tree/b1b2d00e9e440cfbf3dedb34266864da86016ceb),
    9,848,636 bytes, SHA-256 `47a6c2bff850da04b267cab70fe3553fef57255eb9a8e76852baa0a87850e54d`.
    Its model card declares `license: mit`; the MIT text is TAESD's,
    [Copyright (c) 2023 Ollin Boer Bohan](https://github.com/madebyollin/taesd/blob/main/LICENSE).
  Model provenance is listed in
  [model licenses](docs/model-licenses.md#kandinsky-imagesr-20-flash-kandinsky_imagesr_2_flash_q8--labs).
  See `src/localsr/image_models/kandinsky_sr/NOTICE.md`.
- **SeedVR2 video integration** — vendored adapter code is covered by the included
  `src/localsr/video_models/seedvr2/NOTICE.md` and `vendor/LICENSE`; model bundles remain external. The SeedVR2 weights (Apache-2.0, ByteDance Seed; the 3B FP16 and FP8
  from numz/SeedVR2_comfyUI, the 3B, 7B and 7B Sharp Q4 GGUF quantisations by cmeka via
  AInVFX/SeedVR2_comfyUI) are optional, checksum-pinned downloads and are not included in
  installers.
- **FlashVSR video integration (Labs)**: MLX and PyTorch ports of the FlashVSR v1.1 Tiny pipeline
  (Apache-2.0, OpenImagingLab/FlashVSR, built on DiffSynth-Studio and Wan2.1, both Apache-2.0),
  with the TCDecoder from TAEHV (MIT, copyright 2025 Ollin Boer Bohan), Metal attention code
  adapted from MLX (MIT, copyright 2023 Apple Inc.), and Triton block-sparse attention derived
  from OpenImagingLab/FlashVSR_Plus (`operators/flashvsr_attn`, commit
  `b515ffc6dba57fdc9ad84c66cadd87d05f27590a`, Apache-2.0). The license texts and the list of
  changes are in `src/localsr/video_models/flashvsr/NOTICE.md`, which also covers the FlashVSR+
  stream and attention layout (Apache-2.0, OpenImagingLab/FlashVSR_Plus) ported into the PyTorch
  pipeline. The FlashVSR v1.1 (`JunhaoZhuang/FlashVSR-v1.1`, revision
  `2aa7e1f3ab50e743537d1eca243fb0bff442b336`) and FlashVSR+ Turbo and Base weights
  (`ruchangyao/FlashVSR_plus`, revision `46b79520946ac67dec94d1566490690953c7debc`, Apache-2.0)
  are optional, checksum-pinned downloads and are not included in installers.
- **VOSR 2.0** (`vosr_2`, Labs) — native generative photo upscaling.

  The three weight files come from [CSWRY/VOSR on Hugging Face](https://huggingface.co/CSWRY/VOSR/tree/f24b3061b7f350b81e1907bdcfc27f71fb4ff3f3)
  at revision `f24b3061b7f350b81e1907bdcfc27f71fb4ff3f3`. Sizes and SHA-256 digests are from that revision's Hugging Face LFS metadata.

  | Component and source | Licence and holder | File and size | SHA-256 |
  | --- | --- | --- | --- |
  | [VOSR 2.0 1.4B](https://github.com/cswry/VOSR/tree/516f292b99cf23c76fdc33351e86dc4f97711fe8) | Apache-2.0, Rongyuan Wu and the VOSR authors | `VOSR2/checkpoints/ema_model.safetensors`, 5,576,385,424 bytes | `bdcaa81e4c675b6074de643e27daafe73eb8125d4d0264d1bf30a004e9644b71` |
  | [Qwen-Image 2D VAE](https://github.com/cswry/VOSR/blob/516f292b99cf23c76fdc33351e86dc4f97711fe8/models/qwenimage_vae2d.py) | Apache-2.0, Qwen-Image Team, Wan Team and The HuggingFace Team | `Qwen-Image-vae-2d/diffusion_pytorch_model.safetensors`, 178,418,892 bytes | `1dd2c67f3f29734d48709513ed181d4f351966d76ba95f77a5cff8e1daf547fa` |
  | [DINOv2 ViT-L/14](https://github.com/facebookresearch/dinov2) | Apache-2.0, Meta Platforms, Inc. and affiliates | `torch_cache/checkpoints/dinov2_vitl14_pretrain.pth`, 1,217,586,395 bytes | `d5383ea8f4877b2472eb973e0fd72d557c7da5d3611bd527ceeb1d7162cbf428` |

  LocalSR adapts the VOSR inference code and its Qwen-Image 2D VAE from the VOSR code revision linked above.
  The DINOv2 inference layers also draw on [ComfyUI-VOSR2](https://github.com/ylchen333/ComfyUI-VOSR2/tree/6a21810b3f4f1a0ffc477c55330db0ac03c671f0)
  by the ComfyUI-VOSR2 contributors (Apache-2.0). LocalSR builds all three components locally with PyTorch and keeps the first 18 DINOv2 blocks. The Apache-2.0 licence text is in `src/localsr/image_models/vosr/LICENSE`.

- **Steppe 2.1 Recursive and AyVAE-2D** (`steppe_2_1_recursive_20m`, `steppe_2_1_recursive_100m`, `steppe_2_1_recursive_500m`, Labs) — one-step latent upscaling for RGB and RGBA images.

  The three recursive transformer checkpoints come from [TensorForger/Steppe-AyVAE-2D on Hugging Face](https://huggingface.co/TensorForger/Steppe-AyVAE-2D/tree/e6ff1f3b1e3082cc58ebe798a9974a465b137fc0) at revision `e6ff1f3b1e3082cc58ebe798a9974a465b137fc0`, and the shared AyVAE-2D autoencoder comes from [TensorForger/AyVAE-2D on Hugging Face](https://huggingface.co/TensorForger/AyVAE-2D/tree/7e98b5c01cb1a531032fcfabab90b5a4e44740fd) at revision `7e98b5c01cb1a531032fcfabab90b5a4e44740fd`. Sizes and SHA-256 digests are from those revisions' Hugging Face LFS metadata; none of the weight files are included in installers.

  | Component and source | Licence and holder | File and size | SHA-256 |
  | --- | --- | --- | --- |
  | [Steppe-AyVAE-2D Recursive 20M](https://huggingface.co/TensorForger/Steppe-AyVAE-2D/tree/e6ff1f3b1e3082cc58ebe798a9974a465b137fc0) | MIT, Copyright (c) 2026 TensorForger | `steppe_ayvae_recursive_20M_1step.safetensors`, 40,582,800 bytes | `8794280ca6dfe788d76ada9c1fdaf0386199199b22b7be95d83eeeeb35aad47e` |
  | [Steppe-AyVAE-2D Recursive 100M](https://huggingface.co/TensorForger/Steppe-AyVAE-2D/tree/e6ff1f3b1e3082cc58ebe798a9974a465b137fc0) | MIT, Copyright (c) 2026 TensorForger | `steppe_ayvae_recursive_100M_1step.safetensors`, 205,144,008 bytes | `4e29c6b974b3ad121a3ff4a9dfaeeeff27cfae0cbd25218654f080b620374e03` |
  | [Steppe-AyVAE-2D Recursive 500M](https://huggingface.co/TensorForger/Steppe-AyVAE-2D/tree/e6ff1f3b1e3082cc58ebe798a9974a465b137fc0) | MIT, Copyright (c) 2026 TensorForger | `steppe_ayvae_recursive_500M_1step.safetensors`, 1,005,438,248 bytes | `ff903012c9ff37b2bd5df817e070aa377e56099628e26e0887a22ff8806bf84c` |
  | [AyVAE-2D](https://huggingface.co/TensorForger/AyVAE-2D/tree/7e98b5c01cb1a531032fcfabab90b5a4e44740fd) | MIT, Copyright (c) 2026 TensorForger; adapted from [KVAE-2D-3.0](https://github.com/kandinskylab/kvae) (MIT, Copyright (c) 2025 Kandinsky Lab) | `ayvae_2d.safetensors`, 363,890,612 bytes | `a11885cc512098dccb8320ca52ae1e77c26775cf0dfed03bc5d0c9a6de08c927` |

  LocalSR vendors an offline adaptation of the Steppe AyVAE-2D inference modules in `src/localsr/image_models/steppe/` together with the MIT `LICENSE` and `NOTICE` (retaining both TensorForger's and Kandinsky Lab's KVAE-2D-3.0 MIT notices).

- **Kandinsky VSR 2.0 video integration (Labs)**: runs Kandinsky 6.0 VSR 2.0 through Diffusers'
  Kandinsky 6 SR classes (Apache-2.0, copyright 2025 The Kandinsky Team and The HuggingFace Team);
  `src/localsr/video_models/kandinsky_vsr/pipeline.py` follows `Kandinsky6SRPipeline` and its
  `NOTICE.md` lists the changes. The weights (MIT, Kandinsky Lab: the Q8_0 GGUF transformer, the
  KVAE and the latent upscalers of kandinskylab/Kandinsky-6.0-VSR-2.0-distilled2steps-GGUF at
  revision `5932d05392420b67c1dac144d74212c442f0079e`) are optional downloads. The pinned weights and
  their SHA-256 digests are:
  - `Kandinsky-6.0-VSR-2.0-distilled2steps-Q8_0.gguf`, 1,517,321,824 bytes,
    `c89c35dfcf858cd72c494adad7561a456b1641681b628f7c85ebf1e9f180ea75`.
  - `vae/diffusion_pytorch_model.safetensors`, 3,477,800,286 bytes,
    `76460024619d6be1618bea3d676b0164f597106f0a518cae306f71b66433266e`.
  - `latent_upscaler/diffusion_pytorch_model.safetensors`, 7,308,101,968 bytes,
    `ee43faf02cda418cf368a9c391e27f90045b440d16088ad0c3d1a04b763dcd91`.

  [Pinned model release](https://huggingface.co/kandinskylab/Kandinsky-6.0-VSR-2.0-distilled2steps-GGUF/tree/5932d05392420b67c1dac144d74212c442f0079e)
  · [Kandinsky Lab reference code](https://github.com/kandinskylab/kandinsky-6-sr/tree/45594943c2929538392ca3bf6272621b6dc7740c)
  · [Diffusers 0.42.1 source](https://github.com/huggingface/diffusers/tree/v0.42.1/src/diffusers/pipelines/kandinsky6).
- **MLX** (Apple silicon packages, or downloaded on demand as a signed macOS arm64 runtime
  component): the `mlx` and `mlx-metal` wheels, MIT, copyright 2023 Apple Inc. They run FlashVSR
  and the Kandinsky ImageSR Q8 MLX backend on the GPU; when MLX is not installed, Kandinsky
  ImageSR falls back to PyTorch MPS.
- **RIFE frame interpolation** — the IFNet network code from Practical-RIFE (MIT, copyright
  2021 hzwer), with the license text in `src/localsr/video_models/rife/NOTICE.md`. The RIFE 4.26
  checkpoint (MIT, per the Practical-RIFE README) is an optional, checksum-pinned download and is
  not included in installers.
- **DDColor photo colorization**: the DDColor inference network from piddnad/DDColor (Apache-2.0,
  with ConvNeXt under Meta Platforms, Inc. copyright and DETR positional encoding under Facebook,
  Inc. copyright), with the license text and modifications listed in
  `src/localsr/image_models/ddcolor/NOTICE.md`. The DDColor checkpoint (`ddcolor_modelscope`, Apache-2.0) is an optional, checksum-pinned download and is not included
  in installers. Source: https://github.com/piddnad/DDColor.
- **NERVE architecture**: the NERVE network by Philip Hofmann (`Phhofm/traiNNer-redux` at
  `9ecb9adf` and `huggingface.co/Phips/NERVE`, Apache-2.0) and its Spandrel loader from
  `chaiNNer-org/spandrel#333` (`Phhofm/spandrel`, MIT, Copyright (c) 2024 The ChaiNNer
  Organization) at commit `3429b70e`. Both licence texts and LocalSR's modifications are in
  `src/localsr/image_models/nerve/NOTICE.md`. No NERVE weights are included; users load their
  own checkpoints.
- **HEART architecture**: the HEART network by Philip Hofmann (`Phhofm/traiNNer-redux` at
  `cb3f6f25` and `huggingface.co/Phips/HEART`, Apache-2.0, incorporating `XPixelGroup/HAT` under
  Apache-2.0, `2minkyulee/i-LN` under Apache-2.0, `Rift73/DRFT` under MIT, and `dslisleedh/SST`
  under MIT) and its Spandrel loader from `chaiNNer-org/spandrel#334` (`Phhofm/spandrel`, MIT,
  Copyright (c) 2024 The ChaiNNer Organization) at commit `2778b9f8`. All licence texts and
  LocalSR's modifications are in `src/localsr/image_models/heart/NOTICE.md`. No HEART weights
  are included; users load their own checkpoints.
- **PULSE architecture and LocalSR ×4 models**: `pulse_arch.py` and the optional
  `4xLocalSRPhoto_PULSE-64x8` / `4xLocalSRPhoto_PULSE-96x12` weights (`HerRei/localsr-models` release `v1`, CC BY 4.0; attribution: "LocalSR models by Hermes Reisner (https://github.com/HerRei/localsr-models), CC BY 4.0")
  follow Philip Hofmann's PULSE layout specification (`huggingface.co/Phips/PULSE`, MIT) as an
  independent reimplementation trained on `Phips/lucid-cc0-v2-hc` (CC0 photos from pxhere).
  Attribution and MIT text are in `src/localsr/image_models/pulse/NOTICE.md`; weights are optional
  checksum-pinned downloads and are not included in installers.
- **WinkyNet architecture and WinkyUpscaler 2 ×4 models**: `src/localsr/image_models/winkynet.py`
  adapts the reference `WinkyNet` implementation (`winkynet.py`) from **WinkyUpscaler 2 by Luca
  Castelli / getwinky.me** (Copyright 2026 Luca Castelli, `zyromay` / Winky,
  https://getwinky.me, https://github.com/zyromay/Winky), licensed under the Apache License,
  Version 2.0 (reproduced below; LocalSR's modifications for direct fused loading, dtype-aligned
  bilinear residual convolution and Spandrel descriptor registration are listed at the top of
  `src/localsr/image_models/winkynet.py`). The optional `WinkyUpscaler2-Fast_x4.safetensors`
  (`winky_v2_fast_x4`, 1.62M parameters) and `WinkyUpscaler2-Detailed_x4.safetensors`
  (`winky_v2_detailed_x4`, 10.21M parameters) checkpoints (Copyright 2026 Luca Castelli,
  Apache-2.0; trained on PD12M CC0 / Public Domain Mark photographs and SIL OFL 1.1 rendered text)
  are optional checksum-pinned downloads from `HerRei/localsr-models` release `winky-v2.0` and are
  not included in installers. See `docs/model-licenses.md`.
- **Curated checkpoints** — each catalog entry shows its author, source, and license before
  download. CC-BY checkpoints require attribution. The official Real-ESRGAN ×2 project/asset is
  recorded as BSD-3-Clause and the official FBCNN project/model-zoo asset as Apache-2.0. The face-tuned
  HAT-S Face and HAT-L Face checkpoints, whose weight/training-data rights could not be verified,
  were removed from the catalog in 0.7.0. Details are in `docs/model-licenses.md`.
- **RealPLKSR 4x NomosWebPhoto / HFA2k** — models by **Philip Hofmann (Phips / Phhofm)**,
  declared by the author under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/).
  Sources: [NomosWebPhoto](https://huggingface.co/Phips/4xNomosWebPhoto_RealPLKSR) and
  [HFA2k](https://huggingface.co/Phips/4xHFA2k_ludvae_realplksr_dysample).
  LocalSR downloads the author's checkpoint files unchanged from their catalog-pinned
  publisher assets; no model weights are included in installers. Sharing and commercial
  use are permitted under the license, with attribution and retained notices. This does
  not imply the author's endorsement of LocalSR. See `docs/model-licenses.md` for the
  exact checkpoint provenance.

Review upstream license files and current terms before redistributing LocalSR or using outputs in a
commercial workflow.

- **Native image-editing runtime** — stable-diffusion.cpp and GGML (MIT), pinned to
  `f036d778c08c8dc7173adda072848cd89f22e47f`. Its retained licenses, third-party
  notices and source revision are bundled under `engine/_internal/edit/`.
  Source: https://github.com/leejet/stable-diffusion.cpp. The macOS and Linux runtimes are
  built with LocalSR's change `packaging/patches/stable-diffusion-cpp-cond-file-one-step.patch`
  (the `--cond-file` and `--one-step` options), named with its SHA-256 in the bundled
  `SOURCE-NOTICES.txt`; the Windows runtimes are upstream's prebuilt archives, unchanged, and
  also bundle **libwebp** (`webmproject/libwebp` `0c9546f7efc61eac7f79ae115c3f99c91c21c443`,
  `libwebp*`) and **libwebm** (`webmproject/libwebm` `5bf12267eea773a32fcf4949de52b0add158a8d5`,
  `webm.dll`) under Google's BSD-3-Clause license and Additional IP Rights Grant (Patents),
  reproduced below and copied into `engine/_internal/edit/`. Their `sd-cli.exe` statically
  links **BoringSSL** (tag `0.20261105.0`, Apache-2.0) and **cpp-httplib** (0.28.0, MIT), which
  upstream's Windows build adds for downloads over HTTPS; the CUDA edition's
  `stable-diffusion.dll` also contains kernels built from NVIDIA **CUTLASS** (v3.9.2,
  `ad7b2f5e84fcfa124cb02b91d5bd26d238c0459e`, BSD-3-Clause). The Windows ROCm edition uses
  upstream's Vulkan archive (`sd-master-f036d77-bin-win-vulkan-x64.zip`), which adds
  `ggml-vulkan.dll` and loads the Vulkan loader of the user's graphics driver. The archives' own
  license files (`boringssl.txt`, `cutlass.txt`, `ggml.txt`, `stable-diffusion.cpp.txt`,
  `libwebp.txt`, `libwebm.txt`) are kept in `engine/_internal/edit/`, and their texts are
  reproduced below.
- **WindowSeat reflection removal** (Reflections, Labs) — by Daniyar Zakarin, Thiemo Wandel,
  Anton Obukhov and Dengxin Dai (HUAWEI Bayer Lab), Apache-2.0, merged by LocalSR into
  Qwen-Image-Edit-2509 (Qwen, Apache-2.0) and quantised; optional downloads from LocalSR's
  Hugging Face repository, pinned by size and SHA-256, with the Apache-2.0 license text and a NOTICE,
  not included in installers. Sources:
  https://huggingface.co/huawei-bayerlab/windowseat-reflection-removal-v1-0 and
  https://huggingface.co/Qwen/Qwen-Image-Edit-2509. See `docs/model-licenses.md`.
- **Qwen Image Edit 2511** — Qwen (Apache-2.0), with GGUF diffusion quantizations
  by Unsloth, matching Qwen2.5-VL text/vision encoders and the Qwen Image VAE.
  Source: https://huggingface.co/Qwen/Qwen-Image-Edit-2511. Its optional 4-step
  Lightning LoRA is by LightX2V (Apache-2.0).
  Source: https://huggingface.co/lightx2v/Qwen-Image-Edit-2511-Lightning.
- **Qwen Image Edit 2511 Small** (`qwen_edit_2511_small`, Labs) — Qwen (Apache-2.0,
  https://huggingface.co/Qwen/Qwen-Image-Edit-2511), re-quantised by LocalSR from Unsloth's Q8_0
  GGUF (https://huggingface.co/unsloth/Qwen-Image-Edit-2511-GGUF at revision
  `52838251db242ddd8e8d0118de36c71006d7c397`, Apache-2.0) into a Q2_K mix with an importance
  matrix. File `qwen16-M-imat.gguf`, 6,861,712,576 bytes, SHA-256
  `137c641553f851362b23871680a339540df287fe44f86321c275056058273fba`, an optional download from
  the `qwen-image-edit-2511/` folder of LocalSR's Hugging Face repository `HerRei/localsr-models`
  at revision `ca81970eeeff526414a127e1c9be4668ee9c9237`, with the Apache-2.0 license text and a
  NOTICE, not included in installers. Modified by Hermes Reisner for LocalSR (2026). See
  `docs/model-licenses.md`.
- **FLUX.2 klein 4B** — Black Forest Labs (Apache-2.0), with GGUF diffusion
  quantizations by leejet, the Qwen3-4B text encoder (Qwen, Apache-2.0, GGUF by
  Unsloth) and the FLUX.2 autoencoder as published by Comfy-Org (Apache-2.0).
  Qwen Image 2.1 is not offered: its Qwen Research License permits research and
  evaluation only.
  Source: https://huggingface.co/black-forest-labs/FLUX.2-klein-4B.
- **FLUX.2 klein 4B outpaint LoRA** (`flux2_klein_4b_expand`, Expand · Labs) — published by fal
  (https://huggingface.co/fal/flux-2-klein-4B-outpaint-lora; the card credits ilkerzgi, trained
  with fal.ai), Apache-2.0 (the model card's `license: apache-2.0`; the repository has no
  separate LICENSE file), a LoRA for FLUX.2 klein 4B. File
  `LyNiaZ53Tudg0J6sT8Xbx_pytorch_lora_weights_comfy_converted.safetensors`, 76,038,936 bytes,
  SHA-256 `b8a5142b40f2e24aa1f5cfd0710323188836f49ea70b15b5f85b1e364316bc5b`, at revision
  `b11770ac6a3cf9325dcf81742c12b1c4e257880f`; an optional download on demand, not included in
  installers.
- **FLUX.3 Image Klein** — Black Forest Labs (FLUX Kommunity License v1.0,
  https://huggingface.co/unsloth/flux-3-image-klein-GGUF/blob/12ef13ce920d53f45fe805093910c899668b9e76/LICENSE.md).
  The model-library Colour example uses the Q4_K_M diffusion GGUF by Unsloth,
  https://huggingface.co/unsloth/flux-3-image-klein-GGUF at revision
  `12ef13ce920d53f45fe805093910c899668b9e76` (`flux-3-image-klein-Q4_K_M.gguf`,
  3,666,908,064 bytes, SHA-256 `a0fe17e27da7660832a3ae3fe35b9c5cd0d81566a4ea5ec7bb4a26421d4f8542`),
  the Qwen3-VL-4B-Instruct encoder (Qwen, Apache-2.0,
  https://huggingface.co/Qwen/Qwen3-VL-4B-Instruct-GGUF at revision
  `1cd86afb9a95c410a6038ab3b40d8b578c892266`, `Qwen3VL-4B-Instruct-Q4_K_M.gguf`,
  2,497,281,664 bytes, SHA-256 `66358cb18bb6b3b1b6675aa412c7a88ef01d228f481184d13668e5201c730a0a`),
  and the FLUX.2 autoencoder (Black Forest Labs, Apache-2.0, published by Comfy-Org,
  https://huggingface.co/Comfy-Org/vae-text-encorder-for-flux-klein-4b at revision
  `5f526678002e43af5551dadb73ce2e8c91b43afe`, `split_files/vae/flux2-vae.safetensors`,
  336,211,292 bytes, SHA-256 `868fe7b343cc8f3a19dbcfcafbc3d5f888802be3f89bd81b65b3621a066ce8f3`).
  Required Section 3(b) notice:
  > This FLUX Model is licensed by Black Forest Labs Inc. under the FLUX Kommunity License. Copyright Black Forest Labs Inc. IN NO EVENT SHALL BLACK FOREST LABS INC. BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH USE OF THIS MODEL.
- **Mage-Flow-Edit-Turbo** - Microsoft (MIT, via `https://github.com/microsoft/Mage/blob/main/LICENSE`),
  using the public Comfy-Org repack (`https://huggingface.co/Comfy-Org/Mage-Flow`, MIT)
  and johnsor Q6_K GGUF (`https://huggingface.co/johnsor/Mage-Flow-Edit-Turbo-GGUF`, MIT),
  with Qwen3-VL-4B-Instruct text and vision encoders (Qwen, Apache-2.0,
  `https://huggingface.co/Qwen/Qwen3-VL-4B-Instruct-GGUF`). The original Microsoft
  Hugging Face repositories are no longer publicly accessible (archived `microsoft/Mage-Flow-Edit-Turbo`
  model card: <https://web.archive.org/web/20260728070321/https://huggingface.co/microsoft/Mage-Flow-Edit-Turbo>,
  `License: mit`).
- **Kandinsky 5.0 I2I Lite** (Labs) — Kandinsky Lab (MIT,
  https://huggingface.co/kandinskylab/Kandinsky-5.0-I2I-Lite-sft-Diffusers), quantised
  in-process to INT8 blocks, paired with Qwen2.5-VL-7B-Instruct text/vision encoder shards 1–4
  and tokenizer (Qwen, Apache-2.0, https://huggingface.co/Qwen/Qwen2.5-VL-7B-Instruct),
  CLIP ViT-L/14 text tower and tokenizer (OpenAI, MIT,
  https://huggingface.co/openai/clip-vit-large-patch14 and https://github.com/openai/CLIP),
  and the FLUX.1-schnell AutoencoderKL (Black Forest Labs, Apache-2.0,
  https://huggingface.co/black-forest-labs/FLUX.1-schnell; identical to the VAE shipped for
  Kandinsky ImageSR 2.0). Exact revisions, sizes, and SHA-256 digests are in
  `src/localsr/core/edit_catalog.json` and `docs/model-licenses.md`.
  Editing weights are separate, optional, checksum-pinned downloads and are never
  included in installers. Exact revisions and component digests are in
  `src/localsr/core/edit_catalog.json`.

## Example pictures in the Model library

The before and after pictures in the Model library (`desktop/src/assets/examples/`) are made by
LocalSR itself, from the public-domain and CC0 pictures below. Every source is pinned by file
URL and SHA-256 in `scripts/model_examples/sources.json`; the library shows each picture's
source, author and licence under About this picture. Each picture is reduced, cropped or
degraded by us as its own notes say. CC0 pictures need no credit; they are listed anyway.

- **Clothes line in use, Nowa Huta** — Mateusz Konieczny, CC0-1.0. <https://commons.wikimedia.org/wiki/File:Clothes_line_in_use,_Nowa_Huta.jpg>
- **Cartoon elephant (Lemmling-Cartoon-elephant.svg)** — lemmling (Openclipart), CC0-1.0. <https://commons.wikimedia.org/wiki/File:Lemmling-Cartoon-elephant.svg>
- **Strawberries ISO denoise test, ISO 12800 photo untouched JPEG from camera** — Alexis Jazz, CC0-1.0. <https://commons.wikimedia.org/wiki/File:Strawberries_ISO_denoise_test,_ISO_12800_photo_untouched_JPEG_from_camera.jpg>
- **Plaque place des Jacobins, Nantes** — Kalepom, CC0-1.0. <https://commons.wikimedia.org/wiki/File:Plaque_place_des_Jacobins,_Nantes.jpg>
- **Plaque rue la Bourdonnais, Nantes** — Kalepom, CC0-1.0. <https://commons.wikimedia.org/wiki/File:Plaque_rue_la_Bourdonnais,_Nantes.jpg>
- **Chicago's Michigan Avenue by John Vachon, 1940** — John Vachon (Farm Security Administration), Public domain (PD-USGov-FSA). <https://commons.wikimedia.org/wiki/File:Chicago's_Michigan_Avenue_by_John_Vachon,_1940.jpg>
- **Abraham Lincoln O-77 matte collodion print** — Alexander Gardner, Public domain. <https://commons.wikimedia.org/wiki/File:Abraham_Lincoln_O-77_matte_collodion_print.jpg>
- **Squirrel in Jardin botanique Roger-Van den Hende, Quebec city, Canada** — Wilfredor, CC0-1.0. <https://commons.wikimedia.org/wiki/File:Squirrel_in_Jardin_botanique_Roger-Van_den_Hende,_Quebec_city,_Canada.jpg>
- **Fairfax Street York Jun26** — Malcolmxl5, CC0-1.0. <https://commons.wikimedia.org/wiki/File:Fairfax_Street_York_Jun26.jpg>
- **Reading mail at night (Unsplash)** — Jay Wennington, CC0-1.0. <https://commons.wikimedia.org/wiki/File:Reading_mail_at_night_(Unsplash).jpg>
- **View of Braga Street in Bandung 2, 13 June 2024** — Jeromi Mikhael, CC0-1.0. <https://commons.wikimedia.org/wiki/File:View_of_Braga_Street_in_Bandung_2,_13_June_2024.webm>
- **Designer apparel in retail store window with reflection of photographer** — Tomwsulcer, CC0-1.0. <https://commons.wikimedia.org/wiki/File:Designer_apparel_in_retail_store_window_with_reflection_of_photographer.jpg>

## Documentation images

`docs/assets/` holds the images of the README and this documentation. All of them are by Hermes
Reisner except this one, which keeps its author's licence:

- **Unité d’Habitation, Marseille** (`marseille-detail-input.png`, `marseille-detail-output.webp`) —
  Tim Ziegelbaum, [Unsplash License](https://unsplash.com/license).
  <https://unsplash.com/photos/modern-apartment-building-with-colorful-balconies-against-blue-sky-n4bofMDUS_Y>

The letters of the LocalSR wordmark (`localsr-wordmark-*.svg`) and the labels in `cliffs-split.webp`
are set in **Host Grotesk**, Copyright 2023 The Host Grotesk Project Authors
(<https://github.com/Element-Type/HostGrotesk>), under the SIL Open Font License 1.1. The images hold
the letter shapes as outlines, and no font file is included.

## AMD ROCm MIT notice

Copyright (C) Advanced Micro Devices, Inc.

Permission is hereby granted, free of charge, to any person obtaining a copy of this software and
associated documentation files (the "Software"), to deal in the Software without restriction,
including without limitation the rights to use, copy, modify, merge, publish, distribute,
sublicense, and/or sell copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all copies or
substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT
NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND
NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES
OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN
CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.

## AMD ROCm package: NCSA, BSD and ncurses notices

ROCR, the HSA runtime (`libhsa-runtime64.so`), from
<https://github.com/ROCm/rocm-systems/blob/rocm-7.2.0/projects/rocr-runtime/LICENSE.txt>:

    The University of Illinois/NCSA
    Open Source License (NCSA)

    Copyright (c) 2014-2025, Advanced Micro Devices, Inc. All rights reserved.

    Developed by:

                    AMD Research and AMD HSA Software Development

                    Advanced Micro Devices, Inc.

                    www.amd.com

    Permission is hereby granted, free of charge, to any person obtaining a copy
    of this software and associated documentation files (the "Software"), to
    deal with the Software without restriction, including without limitation
    the rights to use, copy, modify, merge, publish, distribute, sublicense,
    and/or sell copies of the Software, and to permit persons to whom the
    Software is furnished to do so, subject to the following conditions:

     - Redistributions of source code must retain the above copyright notice,
       this list of conditions and the following disclaimers.
     - Redistributions in binary form must reproduce the above copyright
       notice, this list of conditions and the following disclaimers in
       the documentation and/or other materials provided with the distribution.
     - Neither the names of Advanced Micro Devices, Inc,
       nor the names of its contributors may be used to endorse or promote
       products derived from this Software without specific prior written
       permission.

    THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
    IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
    FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL
    THE CONTRIBUTORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR
    OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE,
    ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER
    DEALINGS WITH THE SOFTWARE.

RCCL (`librccl.so`), from <https://github.com/ROCm/rccl/blob/rocm-7.2.0/LICENSE.txt>:


    Attributions

    Contains contributions from NVIDIA.

    Copyright (c) 2015-2020, NVIDIA CORPORATION. All rights reserved.
    Modifications Copyright (c) 2019-2025 Advanced Micro Devices, Inc. All rights reserved.
    Modifications Copyright (c) Microsoft Corporation. Licensed under the MIT License.

    Redistribution and use in source and binary forms, with or without
    modification, are permitted provided that the following conditions
    are met:

    *  Redistributions of source code must retain the above copyright
       notice, this list of conditions and the following disclaimer.
    *  Redistributions in binary form must reproduce the above copyright
       notice, this list of conditions and the following disclaimer in the
       documentation and/or other materials provided with the distribution.
    *  Neither the name of NVIDIA CORPORATION, Lawrence Berkeley National
       Laboratory, the U.S. Department of Energy, nor the names of their
       contributors may be used to endorse or promote products derived
       from this software without specific prior written permission.

    THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS ''AS IS'' AND ANY
    EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE
    IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR
    PURPOSE ARE DISCLAIMED.  IN NO EVENT SHALL THE COPYRIGHT OWNER OR
    CONTRIBUTORS BE LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL,
    EXEMPLARY, OR CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT LIMITED TO,
    PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES; LOSS OF USE, DATA, OR
    PROFITS; OR BUSINESS INTERRUPTION) HOWEVER CAUSED AND ON ANY THEORY
    OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY, OR TORT
    (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE
    OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.

    The U.S. Department of Energy funded the development of this software
    under subcontract 7078610 with Lawrence Berkeley National Laboratory.


    This code also includes files from the NVIDIA Tools Extension SDK project.

    See:

    https://github.com/NVIDIA/NVTX

    for more information and license details.

MAGMA (`libmagma.so`), from <https://github.com/icl-utk-edu/magma/blob/master/COPYRIGHT>:

    Copyright (c) 2009-2023, The University of Tennessee
    All rights reserved.

      Redistribution and use in source and binary forms, with or without
      modification, are permitted provided that the following conditions
      are met:

      * Redistributions of source code must retain the above copyright
        notice, this list of conditions and the following disclaimer.
      * Redistributions in binary form must reproduce the above copyright
        notice, this list of conditions and the following disclaimer in the
        documentation and/or other materials provided with the distribution.
      * Neither the name of the University of Tennessee, Knoxville nor the
        names of its contributors may be used to endorse or promote products
        derived from this software without specific prior written permission.

      This software is provided by the copyright holders and contributors
      ``as is'' and any express or implied warranties, including, but not
      limited to, the implied warranties of merchantability and fitness for
      a particular purpose are disclaimed. In no event shall the copyright
      holders or contributors be liable for any direct, indirect, incidental,
      special, exemplary, or consequential damages (including, but not
      limited to, procurement of substitute goods or services; loss of use,
      data, or profits; or business interruption) however caused and on any
      theory of liability, whether in contract, strict liability, or tort
      (including negligence or otherwise) arising in any way out of the use
      of this software, even if advised of the possibility of such damage.

ncurses (`libtinfo.so.6`), from
<https://github.com/ThomasDickey/ncurses-snapshots/blob/v6_1/COPYING>:

    Copyright (c) 1998-2017,2018 Free Software Foundation, Inc.

    Permission is hereby granted, free of charge, to any person obtaining a
    copy of this software and associated documentation files (the
    "Software"), to deal in the Software without restriction, including
    without limitation the rights to use, copy, modify, merge, publish,
    distribute, distribute with modifications, sublicense, and/or sell
    copies of the Software, and to permit persons to whom the Software is
    furnished to do so, subject to the following conditions:

    The above copyright notice and this permission notice shall be included
    in all copies or substantial portions of the Software.

    THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS
    OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF
    MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT.
    IN NO EVENT SHALL THE ABOVE COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM,
    DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR
    OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR
    THE USE OR OTHER DEALINGS IN THE SOFTWARE.

    Except as contained in this notice, the name(s) of the above copyright
    holders shall not be used in advertising or otherwise to promote the
    sale, use or other dealings in this Software without prior written
    authorization.

## hwloc BSD notice

Copyright © 2004-2006 The Trustees of Indiana University and Indiana University Research and Technology Corporation.  All rights reserved.
Copyright © 2004-2005 The University of Tennessee and The University of Tennessee Research Foundation.  All rights reserved.
Copyright © 2004-2005 High Performance Computing Center Stuttgart, University of Stuttgart.  All rights reserved.
Copyright © 2004-2005 The Regents of the University of California. All rights reserved.
Copyright © 2009      CNRS
Copyright © 2009-2016 Inria.  All rights reserved.
Copyright © 2009-2015 Université Bordeaux
Copyright © 2009-2015 Cisco Systems, Inc.  All rights reserved.
Copyright © 2009-2012 Oracle and/or its affiliates.  All rights reserved.
Copyright © 2010      IBM
Copyright © 2010      Jirka Hladky
Copyright © 2012      Aleksej Saushev, The NetBSD Foundation
Copyright © 2012      Blue Brain Project, EPFL. All rights reserved.
Copyright © 2013-2014 University of Wisconsin-La Crosse. All rights reserved.
Copyright © 2015      Research Organization for Information Science and Technology (RIST). All rights reserved.
Copyright © 2015-2016 Intel, Inc.  All rights reserved.
See COPYING in top-level directory.

Redistribution and use in source and binary forms, with or without
modification, are permitted provided that the following conditions
are met:
1. Redistributions of source code must retain the above copyright
   notice, this list of conditions and the following disclaimer.
2. Redistributions in binary form must reproduce the above copyright
   notice, this list of conditions and the following disclaimer in the
   documentation and/or other materials provided with the distribution.
3. The name of the author may not be used to endorse or promote products
   derived from this software without specific prior written permission.

THIS SOFTWARE IS PROVIDED BY THE AUTHOR ``AS IS'' AND ANY EXPRESS OR
IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE IMPLIED WARRANTIES
OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE DISCLAIMED.
IN NO EVENT SHALL THE AUTHOR BE LIABLE FOR ANY DIRECT, INDIRECT,
INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES (INCLUDING, BUT
NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES; LOSS OF USE,
DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER CAUSED AND ON ANY
THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY, OR TORT
(INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE OF
THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.

## ocl-icd BSD notice

From `ocl_icd_loader.c` of ocl-icd 2.2.14:

Copyright (c) 2012-2020, Brice Videau <bvideau@anl.gov>
Copyright (c) 2012-2020, Vincent Danjean <Vincent.Danjean@ens-lyon.org>
All rights reserved.

Redistribution and use in source and binary forms, with or without
modification, are permitted provided that the following conditions are met:

1. Redistributions of source code must retain the above copyright notice, this
   list of conditions and the following disclaimer.
2. Redistributions in binary form must reproduce the above copyright notice,
   this list of conditions and the following disclaimer in the documentation
   and/or other materials provided with the distribution.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS" AND
ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE IMPLIED
WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE
DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT OWNER OR CONTRIBUTORS BE LIABLE FOR
ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES
(INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES;
LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER CAUSED AND
ON ANY THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY, OR TORT
(INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE OF THIS
SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.

## Zstandard BSD notice

Copyright (c) Meta Platforms, Inc. and affiliates. All rights reserved.

Redistribution and use in source and binary forms, with or without modification,
are permitted provided that the following conditions are met:

 * Redistributions of source code must retain the above copyright notice, this
   list of conditions and the following disclaimer.

 * Redistributions in binary form must reproduce the above copyright notice,
   this list of conditions and the following disclaimer in the documentation
   and/or other materials provided with the distribution.

 * Neither the name Facebook, nor Meta, nor the names of its contributors may
   be used to endorse or promote products derived from this software without
   specific prior written permission.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS" AND
ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE IMPLIED
WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE
DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT HOLDER OR CONTRIBUTORS BE LIABLE FOR
ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES
(INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES;
LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER CAUSED AND ON
ANY THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY, OR TORT
(INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE OF THIS
SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.

## dav1d BSD-2-Clause notice

From `COPYING` of dav1d 1.5.3:

Copyright © 2018-2025, VideoLAN and dav1d authors
All rights reserved.

Redistribution and use in source and binary forms, with or without
modification, are permitted provided that the following conditions are met:

1. Redistributions of source code must retain the above copyright notice, this
   list of conditions and the following disclaimer.

2. Redistributions in binary form must reproduce the above copyright notice,
   this list of conditions and the following disclaimer in the documentation
   and/or other materials provided with the distribution.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS" AND
ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE IMPLIED
WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE
DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT OWNER OR CONTRIBUTORS BE LIABLE FOR
ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES
(INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES;
LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER CAUSED AND
ON ANY THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY, OR TORT
(INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE OF THIS
SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.

## SVT-AV1 BSD-3-Clause-Clear and AOMedia Patent License 1.0 notices

From `LICENSE.md` of SVT-AV1 v4.1.0:

BSD 3-Clause Clear License
The Clear BSD License

Copyright (c) 2021, Alliance for Open Media

All rights reserved.

Redistribution and use in source and binary forms, with or without
modification, are permitted (subject to the limitations in the disclaimer below)
provided that the following conditions are met:

1. Redistributions of source code must retain the above copyright
   notice, this list of conditions and the following disclaimer.

2. Redistributions in binary form must reproduce the above copyright
   notice, this list of conditions and the following disclaimer in
   the documentation and/or other materials provided with the distribution.

3. Neither the name of the Alliance for Open Media nor the names of its
   contributors may be used to endorse or promote products derived from
   this software without specific prior written permission.

NO EXPRESS OR IMPLIED LICENSES TO ANY PARTY'S PATENT RIGHTS ARE GRANTED BY THIS LICENSE.
THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS" AND ANY
EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE IMPLIED WARRANTIES
OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE DISCLAIMED. IN NO EVENT SHALL
THE COPYRIGHT HOLDER OR CONTRIBUTORS BE LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL,
SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT
OF SUBSTITUTE GOODS OR SERVICES; LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION)
HOWEVER CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY,
OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE OF THIS
SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.

From `PATENTS.md` of SVT-AV1 v4.1.0 (also included as `doc/PATENTS` in dav1d 1.5.3):

**Alliance for Open Media Patent License 1.0**

 1. **License Terms.**

    **Patent License.** Subject to the terms and conditions of this License, each
     Licensor, on behalf of itself and successors in interest and assigns,
     grants Licensee a non-sublicensable, perpetual, worldwide, non-exclusive,
     no-charge, royalty-free, irrevocable (except as expressly stated in this
     License) patent license to its Necessary Claims to make, use, sell, offer
     for sale, import or distribute any Implementation.

     **Conditions.**

    *Availability.* As a condition to the grant of rights to Licensee to make,
       sell, offer for sale, import or distribute an Implementation under
       Section 1.1, Licensee must make its Necessary Claims available under
       this License, and must reproduce this License with any Implementation
       as follows:

          a. For distribution in source code, by including this License in the
          root directory of the source code with its Implementation.

          b. For distribution in any other form (including binary, object form,
          and/or hardware description code (e.g., HDL, RTL, Gate Level Netlist,
          GDSII, etc.)), by including this License in the documentation, legal
          notices, and/or other written materials provided with the
          Implementation.

    *Additional Conditions.* This license is directly from Licensor to
       Licensee.  Licensee acknowledges as a condition of benefiting from it
       that no rights from Licensor are received from suppliers, distributors,
       or otherwise in connection with this License.

    **Defensive Termination**. If any Licensee, its Affiliates, or its agents
     initiates patent litigation or files, maintains, or voluntarily
     participates in a lawsuit against another entity or any person asserting
     that any Implementation infringes Necessary Claims, any patent licenses
     granted under this License directly to the Licensee are immediately
     terminated as of the date of the initiation of action unless 1) that suit
     was in response to a corresponding suit regarding an Implementation first
     brought against an initiating entity, or 2) that suit was brought to
     enforce the terms of this License (including intervention in a third-party
     action by a Licensee).

    **Disclaimers.** The Reference Implementation and Specification are provided
     "AS IS" and without warranty. The entire risk as to implementing or
     otherwise using the Reference Implementation or Specification is assumed
     by the implementer and user. Licensor expressly disclaims any warranties
     (express, implied, or otherwise), including implied warranties of
     merchantability, non-infringement, fitness for a particular purpose, or
     title, related to the material. IN NO EVENT WILL LICENSOR BE LIABLE TO
     ANY OTHER PARTY FOR LOST PROFITS OR ANY FORM OF INDIRECT, SPECIAL,
     INCIDENTAL, OR CONSEQUENTIAL DAMAGES OF ANY CHARACTER FROM ANY CAUSES OF
     ACTION OF ANY KIND WITH RESPECT TO THIS LICENSE, WHETHER BASED ON BREACH
     OF CONTRACT, TORT (INCLUDING NEGLIGENCE), OR OTHERWISE, AND WHETHER OR
     NOT THE OTHER PARTRY HAS BEEN ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.

2. **Definitions.**

     **Affiliate.**  "Affiliate" means an entity that directly or indirectly
     Controls, is Controlled by, or is under common Control of that party.

    **Control.** "Control" means direct or indirect control of more than 50% of
     the voting power to elect directors of that corporation, or for any other
     entity, the power to direct management of such entity.

    **Decoder.**  "Decoder" means any decoder that conforms fully with all
     non-optional portions of the Specification.

    **Encoder.**  "Encoder" means any encoder that produces a bitstream that can
     be decoded by a Decoder only to the extent it produces such a bitstream.

    **Final Deliverable.**  "Final Deliverable" means the final version of a
     deliverable approved by the Alliance for Open Media as a Final
     Deliverable.

    **Implementation.**  "Implementation" means any implementation, including the
     Reference Implementation, that is an Encoder and/or a Decoder. An
     Implementation also includes components of an Implementation only to the
     extent they are used as part of an Implementation.

    **License.** "License" means this license.

    **Licensee.** "Licensee" means any person or entity who exercises patent
     rights granted under this License.

    **Licensor.**  "Licensor" means (i) any Licensee that makes, sells, offers
     for sale, imports or distributes any Implementation, or (ii) a person
     or entity that has a licensing obligation to the Implementation as a
     result of its membership and/or participation in the Alliance for Open
     Media working group that developed the Specification.

    **Necessary Claims.**  "Necessary Claims" means all claims of patents or
      patent applications, (a) that currently or at any time in the future,
      are owned or controlled by the Licensor, and (b) (i) would be an
      Essential Claim as defined by the W3C Policy as of February 5, 2004
      (https://www.w3.org/Consortium/Patent-Policy-20040205/#def-essential)
      as if the Specification was a W3C Recommendation; or (ii) are infringed
      by the Reference Implementation.

     **Reference Implementation.** "Reference Implementation" means an Encoder
      and/or Decoder released by the Alliance for Open Media as a Final
      Deliverable.

     **Specification.** "Specification" means the specification designated by
      the Alliance for Open Media as a Final Deliverable for which this
      License was issued.

## libvpx BSD-3-Clause and Additional IP Rights Grant notices

From `LICENSE` of libvpx v1.16.0:

Copyright (c) 2010, The WebM Project authors. All rights reserved.

Redistribution and use in source and binary forms, with or without
modification, are permitted provided that the following conditions are
met:

  * Redistributions of source code must retain the above copyright
    notice, this list of conditions and the following disclaimer.

  * Redistributions in binary form must reproduce the above copyright
    notice, this list of conditions and the following disclaimer in
    the documentation and/or other materials provided with the
    distribution.

  * Neither the name of Google, nor the WebM Project, nor the names
    of its contributors may be used to endorse or promote products
    derived from this software without specific prior written
    permission.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS
"AS IS" AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT
LIMITED TO, THE IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR
A PARTICULAR PURPOSE ARE DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT
HOLDER OR CONTRIBUTORS BE LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL,
SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT
LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES; LOSS OF USE,
DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER CAUSED AND ON ANY
THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY, OR TORT
(INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE
OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.

From `PATENTS` of libvpx v1.16.0:

Additional IP Rights Grant (Patents)
------------------------------------

"These implementations" means the copyrightable works that implement the WebM
codecs distributed by Google as part of the WebM Project.

Google hereby grants to you a perpetual, worldwide, non-exclusive, no-charge,
royalty-free, irrevocable (except as stated in this section) patent license to
make, have made, use, offer to sell, sell, import, transfer, and otherwise
run, modify and propagate the contents of these implementations of WebM, where
such license applies only to those patent claims, both currently owned by
Google and acquired in the future, licensable by Google that are necessarily
infringed by these implementations of WebM. This grant does not include claims
that would be infringed only as a consequence of further modification of these
implementations. If you or your agent or exclusive licensee institute or order
or agree to the institution of patent litigation or any other patent
enforcement activity against any entity (including a cross-claim or
counterclaim in a lawsuit) alleging that any of these implementations of WebM
or any code incorporated within any of these implementations of WebM
constitute direct or contributory patent infringement, or inducement of
patent infringement, then any patent rights granted to you under this License
for these implementations of WebM shall terminate as of the date such
litigation is filed.

## Opus BSD-3-Clause notice

From `COPYING` of Opus 1.6.1:

Copyright 2001-2023 Xiph.Org, Skype Limited, Octasic,
                    Jean-Marc Valin, Timothy B. Terriberry,
                    CSIRO, Gregory Maxwell, Mark Borgerding,
                    Erik de Castro Lopo, Mozilla, Amazon

Redistribution and use in source and binary forms, with or without
modification, are permitted provided that the following conditions
are met:

- Redistributions of source code must retain the above copyright
notice, this list of conditions and the following disclaimer.

- Redistributions in binary form must reproduce the above copyright
notice, this list of conditions and the following disclaimer in the
documentation and/or other materials provided with the distribution.

- Neither the name of Internet Society, IETF or IETF Trust, nor the
names of specific contributors, may be used to endorse or promote
products derived from this software without specific prior written
permission.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS
``AS IS'' AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT
LIMITED TO, THE IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR
A PARTICULAR PURPOSE ARE DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT OWNER
OR CONTRIBUTORS BE LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL,
EXEMPLARY, OR CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT LIMITED TO,
PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES; LOSS OF USE, DATA, OR
PROFITS; OR BUSINESS INTERRUPTION) HOWEVER CAUSED AND ON ANY THEORY OF
LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY, OR TORT (INCLUDING
NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE OF THIS
SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.

Opus is subject to the royalty-free patent licenses which are
specified at:

Xiph.Org Foundation:
https://datatracker.ietf.org/ipr/1524/

Microsoft Corporation:
https://datatracker.ietf.org/ipr/1914/

Broadcom Corporation:
https://datatracker.ietf.org/ipr/1526/

## mingw-w64 winpthreads MIT and BSD-3-Clause notice

From `mingw-w64-libraries/winpthreads/COPYING` (shipped on Windows as `libwinpthread-1.dll`):

```text
Copyright (c) 2011 mingw-w64 project

Permission is hereby granted, free of charge, to any person obtaining a
copy of this software and associated documentation files (the "Software"),
to deal in the Software without restriction, including without limitation
the rights to use, copy, modify, merge, publish, distribute, sublicense,
and/or sell copies of the Software, and to permit persons to whom the
Software is furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in
all copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING
FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER
DEALINGS IN THE SOFTWARE.


/*
 * Parts of this library are derived by:
 *
 * Posix Threads library for Microsoft Windows
 *
 * Use at own risk, there is no implied warranty to this code.
 * It uses undocumented features of Microsoft Windows that can change
 * at any time in the future.
 *
 * (C) 2010 Lockless Inc.
 * All rights reserved.
 *
 * Redistribution and use in source and binary forms, with or without modification,
 * are permitted provided that the following conditions are met:
 *
 *
 *  * Redistributions of source code must retain the above copyright notice,
 *    this list of conditions and the following disclaimer.
 *  * Redistributions in binary form must reproduce the above copyright notice,
 *    this list of conditions and the following disclaimer in the documentation
 *    and/or other materials provided with the distribution.
 *  * Neither the name of Lockless Inc. nor the names of its contributors may be
 *    used to endorse or promote products derived from this software without
 *    specific prior written permission.
 *
 * THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS" AN
 * ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE IMPLIED
 * WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE DISCLAIMED.
 * IN NO EVENT SHALL THE COPYRIGHT HOLDER OR CONTRIBUTORS BE LIABLE FOR ANY DIRECT,
 * INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES (INCLUDING,
 * BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES; LOSS OF USE,
 * DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER CAUSED AND ON ANY THEORY OF
 * LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY, OR TORT (INCLUDING NEGLIGENCE
 * OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE OF THIS SOFTWARE, EVEN IF ADVISED
 * OF THE POSSIBILITY OF SUCH DAMAGE.
 */
```

## Intel Simplified Software License (oneMKL)

From `LICENSE.txt` of Intel's `onemkl-license` 2026.2.0 package (covering Intel oneMKL
statically linked into PyTorch's `torch_cpu`):

```text
Copyright (C) Intel Corporation. All rights reserved.

Intel Simplified Software License (Version October 2022)

Use and Redistribution.  You may use and redistribute the software, which is provided in binary form only, (the “Software”), without modification, provided the following conditions are met:

* Redistributions must reproduce the above copyright notice and these terms of use in the Software and in the documentation and/or other materials provided with the distribution.
* Neither the name of Intel nor the names of its suppliers may be used to endorse or promote products derived from this Software without specific prior written permission.
* No reverse engineering, decompilation, or disassembly of the Software is permitted, nor any modification or alteration of the Software or its operation at any time, including during execution.

No other licenses.  Except as provided in the preceding section, Intel grants no licenses or other rights by implication, estoppel or otherwise to, patent, copyright, trademark, trade name, service mark or other intellectual property licenses or rights of Intel.

Third party software.  “Third Party Software” means the files (if any) listed in the “third-party-software.txt” or other similarly-named text file that may be included with the Software. Third Party Software, even if included with the distribution of the Software, may be governed by separate license terms, including without limitation, third party license terms, open source software notices and terms, and/or other Intel software license terms. These separate license terms solely govern Your use of the Third Party Software.

DISCLAIMER.  THIS SOFTWARE IS PROVIDED "AS IS" AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE IMPLIED WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE, AND NON-INFRINGEMENT ARE DISCLAIMED. THIS SOFTWARE IS NOT INTENDED FOR USE IN SYSTEMS OR APPLICATIONS WHERE FAILURE OF THE SOFTWARE MAY CAUSE PERSONAL INJURY OR DEATH AND YOU AGREE THAT YOU ARE FULLY RESPONSIBLE FOR ANY CLAIMS, COSTS, DAMAGES, EXPENSES, AND ATTORNEYS’ FEES ARISING OUT OF ANY SUCH USE, EVEN IF ANY CLAIM ALLEGES THAT INTEL WAS NEGLIGENT REGARDING THE DESIGN OR MANUFACTURE OF THE SOFTWARE.

LIMITATION OF LIABILITY. IN NO EVENT WILL INTEL BE LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES; LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY, OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.

No support.  Intel may make changes to the Software, at any time without notice, and is not obligated to support, update or provide training for the Software.

Termination. Your right to use the Software is terminated in the event of your breach of this license.

Feedback.  Should you provide Intel with comments, modifications, corrections, enhancements or other input (“Feedback”) related to the Software, Intel will be free to use, disclose, reproduce, license or otherwise distribute or exploit the Feedback in its sole discretion without any obligations or restrictions of any kind, including without limitation, intellectual property rights or licensing obligations.

Compliance with laws.  You agree to comply with all relevant laws and regulations governing your use, transfer, import or export (or prohibition thereof) of the Software.

Governing law.  All disputes will be governed by the laws of the United States of America and the State of Delaware without reference to conflict of law principles and subject to the exclusive jurisdiction of the state or federal courts sitting in the State of Delaware, and each party agrees that it submits to the personal jurisdiction and venue of those courts and waives any objections. THE UNITED NATIONS CONVENTION ON CONTRACTS FOR THE INTERNATIONAL SALE OF GOODS (1980) IS SPECIFICALLY EXCLUDED AND WILL NOT APPLY TO THE SOFTWARE.
```

## AppImage type2-runtime MIT notice and statically linked libraries

From `LICENSE` of `AppImage/type2-runtime` release `20251108` (`dd6cebedcbddde9c82f89b011e8e1d40b6e43868`):

```text
MIT License

Copyright (c) 2004-23 probonopd

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

`type2-runtime` statically links **libfuse** 3.15.0 under the GNU Lesser General Public License
version 2.1 (`LGPL-2.1`, <https://github.com/libfuse/libfuse/blob/master/LGPL2.txt>). Its exact
source archive (`fuse-3.15.0.tar.xz`) and the `type2-runtime` `20251108` archive containing
`patches/libfuse/mount.c.diff` and build scripts ship in every Linux AppImage corresponding-source
bundle (`extra-sources/libfuse/` and `extra-sources/appimage-runtime/`).

## squashfuse BSD-2-Clause notice

From `LICENSE` of squashfuse 0.5.2 (statically linked into `AppImage/type2-runtime` `20251108`):

```text
Copyright (c) 2012 Dave Vasilevsky <dave@vasilevsky.ca>
                   Phillip Lougher <phillip@squashfs.org.uk>
All rights reserved.

Redistribution and use in source and binary forms, with or without
modification, are permitted provided that the following conditions are met:
1. Redistributions of source code must retain the above copyright
   notice, this list of conditions and the following disclaimer.
2. Redistributions in binary form must reproduce the above copyright
   notice, this list of conditions and the following disclaimer in the
   documentation and/or other materials provided with the distribution.

THIS SOFTWARE IS PROVIDED BY THE AUTHOR(S) ``AS IS'' AND ANY EXPRESS OR
IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE IMPLIED WARRANTIES
OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE DISCLAIMED.
IN NO EVENT SHALL THE AUTHOR(S) BE LIABLE FOR ANY DIRECT, INDIRECT,
INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES (INCLUDING, BUT
NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES; LOSS OF USE,
DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER CAUSED AND ON ANY
THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY, OR TORT
(INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE OF
THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.
```

## Python Software Foundation License Version 2 (CPython)

From `LICENSE` of CPython 3.11 (<https://raw.githubusercontent.com/python/cpython/3.11/LICENSE>):

```text
PYTHON SOFTWARE FOUNDATION LICENSE VERSION 2
--------------------------------------------

1. This LICENSE AGREEMENT is between the Python Software Foundation
("PSF"), and the Individual or Organization ("Licensee") accessing and
otherwise using this software ("Python") in source or binary form and
its associated documentation.

2. Subject to the terms and conditions of this License Agreement, PSF hereby
grants Licensee a nonexclusive, royalty-free, world-wide license to reproduce,
analyze, test, perform and/or display publicly, prepare derivative works,
distribute, and otherwise use Python alone or in any derivative version,
provided, however, that PSF's License Agreement and PSF's notice of copyright,
i.e., "Copyright (c) 2001, 2002, 2003, 2004, 2005, 2006, 2007, 2008, 2009, 2010,
2011, 2012, 2013, 2014, 2015, 2016, 2017, 2018, 2019, 2020, 2021, 2022, 2023 Python Software Foundation;
All Rights Reserved" are retained in Python alone or in any derivative version
prepared by Licensee.

3. In the event Licensee prepares a derivative work that is based on
or incorporates Python or any part thereof, and wants to make
the derivative work available to others as provided herein, then
Licensee hereby agrees to include in any such work a brief summary of
the changes made to Python.

4. PSF is making Python available to Licensee on an "AS IS"
basis.  PSF MAKES NO REPRESENTATIONS OR WARRANTIES, EXPRESS OR
IMPLIED.  BY WAY OF EXAMPLE, BUT NOT LIMITATION, PSF MAKES NO AND
DISCLAIMS ANY REPRESENTATION OR WARRANTY OF MERCHANTABILITY OR FITNESS
FOR ANY PARTICULAR PURPOSE OR THAT THE USE OF PYTHON WILL NOT
INFRINGE ANY THIRD PARTY RIGHTS.

5. PSF SHALL NOT BE LIABLE TO LICENSEE OR ANY OTHER USERS OF PYTHON
FOR ANY INCIDENTAL, SPECIAL, OR CONSEQUENTIAL DAMAGES OR LOSS AS
A RESULT OF MODIFYING, DISTRIBUTING, OR OTHERWISE USING PYTHON,
OR ANY DERIVATIVE THEREOF, EVEN IF ADVISED OF THE POSSIBILITY THEREOF.

6. This License Agreement will automatically terminate upon a material
breach of its terms and conditions.

7. Nothing in this License Agreement shall be deemed to create any
relationship of agency, partnership, or joint venture between PSF and
Licensee.  This License Agreement does not grant permission to use PSF
trademarks or trade name in a trademark sense to endorse or promote
products or services of Licensee, or any third party.

8. By copying, installing or otherwise using Python, Licensee
agrees to be bound by the terms and conditions of this License
Agreement.
```

## libffi MIT notice

From `LICENSE` of libffi v3.4.6 (<https://raw.githubusercontent.com/libffi/libffi/v3.4.6/LICENSE>):

```text
libffi - Copyright (c) 1996-2024  Anthony Green, Red Hat, Inc and others.
See source files for details.

Permission is hereby granted, free of charge, to any person obtaining
a copy of this software and associated documentation files (the
``Software''), to deal in the Software without restriction, including
without limitation the rights to use, copy, modify, merge, publish,
distribute, sublicense, and/or sell copies of the Software, and to
permit persons to whom the Software is furnished to do so, subject to
the following conditions:

The above copyright notice and this permission notice shall be
included in all copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED ``AS IS'', WITHOUT WARRANTY OF ANY KIND,
EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF
MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT.
IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY
CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT,
TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE
SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.
```

## CPython standard-library third-party notices (bzip2, Expat, mpdecimal, libuuid)

From `LICENSE.bzip2.txt`, `LICENSE.expat.txt`, `LICENSE.mpdecimal.txt`, and `LICENSE.libuuid.txt`
of `astral-sh/python-build-standalone` (`20261215`,
<https://github.com/astral-sh/python-build-standalone/tree/20261215>), covering the libraries
statically linked into CPython 3.11 on macOS (`libpython3.11.dylib` in builds up to `20261201`,
and `_bz2`, `_elementtree`, `pyexpat`, `_decimal`, and `_uuid` under `python3.11/lib-dynload/` in
`20261215` and newer; `_lzma` statically links XZ Utils `liblzma` under 0BSD and `_sqlite3`
statically links public-domain SQLite):

```text
This program, "bzip2", the associated library "libbzip2", and all
documentation, are copyright (C) 1996-2010 Julian R Seward.  All
rights reserved.

Redistribution and use in source and binary forms, with or without
modification, are permitted provided that the following conditions
are met:

1. Redistributions of source code must retain the above copyright
   notice, this list of conditions and the following disclaimer.

2. The origin of this software must not be misrepresented; you must
   not claim that you wrote the original software.  If you use this
   software in a product, an acknowledgment in the product
   documentation would be appreciated but is not required.

3. Altered source versions must be plainly marked as such, and must
   not be misrepresented as being the original software.

4. The name of the author may not be used to endorse or promote
   products derived from this software without specific prior written
   permission.

THIS SOFTWARE IS PROVIDED BY THE AUTHOR ``AS IS'' AND ANY EXPRESS
OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE IMPLIED
WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE
ARE DISCLAIMED.  IN NO EVENT SHALL THE AUTHOR BE LIABLE FOR ANY
DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL
DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE
GOODS OR SERVICES; LOSS OF USE, DATA, OR PROFITS; OR BUSINESS
INTERRUPTION) HOWEVER CAUSED AND ON ANY THEORY OF LIABILITY,
WHETHER IN CONTRACT, STRICT LIABILITY, OR TORT (INCLUDING
NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE OF THIS
SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.

Julian Seward, jseward@bzip.org
bzip2/libbzip2 version 1.0.6 of 6 September 2010
```

```text
Copyright (c) 1998-2000 Thai Open Source Software Center Ltd and Clark Cooper
Copyright (c) 2001-2022 Expat maintainers

Permission is hereby granted, free of charge, to any person obtaining
a copy of this software and associated documentation files (the
"Software"), to deal in the Software without restriction, including
without limitation the rights to use, copy, modify, merge, publish,
distribute, sublicense, and/or sell copies of the Software, and to
permit persons to whom the Software is furnished to do so, subject to
the following conditions:

The above copyright notice and this permission notice shall be included
in all copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND,
EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF
MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT.
IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY
CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT,
TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE
SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.
```

```text
Copyright (c) 2008-2020 Stefan Krah. All rights reserved.

Redistribution and use in source and binary forms, with or without
modification, are permitted provided that the following conditions
are met:

1. Redistributions of source code must retain the above copyright
   notice, this list of conditions and the following disclaimer.

2. Redistributions in binary form must reproduce the above copyright
   notice, this list of conditions and the following disclaimer in the
   documentation and/or other materials provided with the distribution.

THIS SOFTWARE IS PROVIDED BY THE AUTHOR AND CONTRIBUTORS "AS IS" AND
ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE
IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE
ARE DISCLAIMED.  IN NO EVENT SHALL THE AUTHOR OR CONTRIBUTORS BE LIABLE
FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL
DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS
OR SERVICES; LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION)
HOWEVER CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT
LIABILITY, OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY
OUT OF THE USE OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF
SUCH DAMAGE.
```

```text
Copyright (C) 1996, 1997 Theodore Ts'o.

Redistribution and use in source and binary forms, with or without
modification, are permitted provided that the following conditions
are met:
1. Redistributions of source code must retain the above copyright
   notice, and the entire permission notice in its entirety,
   including the disclaimer of warranties.
2. Redistributions in binary form must reproduce the above copyright
   notice, this list of conditions and the following disclaimer in the
   documentation and/or other materials provided with the distribution.
3. The name of the author may not be used to endorse or promote
   products derived from this software without specific prior
   written permission.

THIS SOFTWARE IS PROVIDED ``AS IS'' AND ANY EXPRESS OR IMPLIED
WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE IMPLIED WARRANTIES
OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE, ALL OF
WHICH ARE HEREBY DISCLAIMED.  IN NO EVENT SHALL THE AUTHOR BE
LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR
CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT
OF SUBSTITUTE GOODS OR SERVICES; LOSS OF USE, DATA, OR PROFITS; OR
BUSINESS INTERRUPTION) HOWEVER CAUSED AND ON ANY THEORY OF
LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY, OR TORT
(INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE
USE OF THIS SOFTWARE, EVEN IF NOT ADVISED OF THE POSSIBILITY OF SUCH
DAMAGE.
```

## Microsoft WebView2 SDK (WebView2Loader) BSD-3-Clause notice

From `LICENSE.txt` of `Microsoft.Web.WebView2` `1.0.3800.47` (bundled via `webview2-com-sys` 0.39.1):

```text
Copyright (C) Microsoft Corporation. All rights reserved.

Redistribution and use in source and binary forms, with or without
modification, are permitted provided that the following conditions are
met:

   * Redistributions of source code must retain the above copyright
notice, this list of conditions and the following disclaimer.
   * Redistributions in binary form must reproduce the above
copyright notice, this list of conditions and the following disclaimer
in the documentation and/or other materials provided with the
distribution.
   * The name of Microsoft Corporation, or the names of its contributors
may not be used to endorse or promote products derived from this
software without specific prior written permission.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS
"AS IS" AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT
LIMITED TO, THE IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR
A PARTICULAR PURPOSE ARE DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT
OWNER OR CONTRIBUTORS BE LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL,
SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT
LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES; LOSS OF USE,
DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER CAUSED AND ON ANY
THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY, OR TORT
(INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE
OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.
```

## libwebp and libwebm BSD-3-Clause and Additional IP Rights Grant notices

From `COPYING` and `PATENTS` of `webmproject/libwebp` (`0c9546f7efc61eac7f79ae115c3f99c91c21c443`,
`libwebp 1.6.0`) and `LICENSE.TXT` and `PATENTS.TXT` of `webmproject/libwebm`
(`5bf12267eea773a32fcf4949de52b0add158a8d5`), bundled in the prebuilt Windows `edit/` runtimes;
the same BSD-3-Clause licence and patent grant also cover `libwebp 1.6.0` (including
`libsharpyuv`) bundled in the Pillow 13.0.0 and TorchVision 0.28.0–0.29.2 wheels across macOS,
Windows and Linux:

```text
Copyright (c) 2010, Google Inc. All rights reserved.

Redistribution and use in source and binary forms, with or without
modification, are permitted provided that the following conditions are
met:

  * Redistributions of source code must retain the above copyright
    notice, this list of conditions and the following disclaimer.

  * Redistributions in binary form must reproduce the above copyright
    notice, this list of conditions and the following disclaimer in
    the documentation and/or other materials provided with the
    distribution.

  * Neither the name of Google nor the names of its contributors may
    be used to endorse or promote products derived from this software
    without specific prior written permission.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS
"AS IS" AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT
LIMITED TO, THE IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR
A PARTICULAR PURPOSE ARE DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT
HOLDER OR CONTRIBUTORS BE LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL,
SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT
LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES; LOSS OF USE,
DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER CAUSED AND ON ANY
THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY, OR TORT
(INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE
OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.

Additional IP Rights Grant (Patents)
------------------------------------

"These implementations" means the copyrightable works that implement the WebM
codecs distributed by Google as part of the WebM Project.

Google hereby grants to you a perpetual, worldwide, non-exclusive, no-charge,
royalty-free, irrevocable (except as stated in this section) patent license to
make, have made, use, offer to sell, sell, import, transfer, and otherwise
run, modify and propagate the contents of these implementations of WebM, where
such license applies only to those patent claims, both currently owned by
Google and acquired in the future, licensable by Google that are necessarily
infringed by these implementations of WebM. This grant does not include claims
that would be infringed only as a consequence of further modification of these
implementations. If you or your agent or exclusive licensee institute or order
or agree to the institution of patent litigation or any other patent
enforcement activity against any entity (including a cross-claim or
counterclaim in a lawsuit) alleging that any of these implementations of WebM
or any code incorporated within any of these implementations of WebM
constitute direct or contributory patent infringement, or inducement of
patent infringement, then any patent rights granted to you under this License
for these implementations of WebM shall terminate as of the date such
litigation is filed.
```


## BoringSSL Apache-2.0 notice

From `boringssl.txt` in stable-diffusion.cpp's prebuilt Windows archives at `f036d77` (CPU, CUDA
and Vulkan, the last used by the Windows ROCm edition), which is the `LICENSE` of `boringssl.googlesource.com/boringssl` at tag
`0.20261105.0` byte for byte (apart from line endings; SHA-256 of the LF text
`827c8d8fc207c2392794eef9e00fe246f9f61fdcc132556c275be3dd8c3cd97f`). BoringSSL is linked
statically into `sd-cli.exe` in the Windows `edit/` runtimes; the file is copied there as
`boringssl.txt`. BoringSSL publishes no NOTICE file at that tag.

```text

                                 Apache License
                           Version 2.0, January 2004
                        http://www.apache.org/licenses/

   TERMS AND CONDITIONS FOR USE, REPRODUCTION, AND DISTRIBUTION

   1. Definitions.

      "License" shall mean the terms and conditions for use, reproduction,
      and distribution as defined by Sections 1 through 9 of this document.

      "Licensor" shall mean the copyright owner or entity authorized by
      the copyright owner that is granting the License.

      "Legal Entity" shall mean the union of the acting entity and all
      other entities that control, are controlled by, or are under common
      control with that entity. For the purposes of this definition,
      "control" means (i) the power, direct or indirect, to cause the
      direction or management of such entity, whether by contract or
      otherwise, or (ii) ownership of fifty percent (50%) or more of the
      outstanding shares, or (iii) beneficial ownership of such entity.

      "You" (or "Your") shall mean an individual or Legal Entity
      exercising permissions granted by this License.

      "Source" form shall mean the preferred form for making modifications,
      including but not limited to software source code, documentation
      source, and configuration files.

      "Object" form shall mean any form resulting from mechanical
      transformation or translation of a Source form, including but
      not limited to compiled object code, generated documentation,
      and conversions to other media types.

      "Work" shall mean the work of authorship, whether in Source or
      Object form, made available under the License, as indicated by a
      copyright notice that is included in or attached to the work
      (an example is provided in the Appendix below).

      "Derivative Works" shall mean any work, whether in Source or Object
      form, that is based on (or derived from) the Work and for which the
      editorial revisions, annotations, elaborations, or other modifications
      represent, as a whole, an original work of authorship. For the purposes
      of this License, Derivative Works shall not include works that remain
      separable from, or merely link (or bind by name) to the interfaces of,
      the Work and Derivative Works thereof.

      "Contribution" shall mean any work of authorship, including
      the original version of the Work and any modifications or additions
      to that Work or Derivative Works thereof, that is intentionally
      submitted to Licensor for inclusion in the Work by the copyright owner
      or by an individual or Legal Entity authorized to submit on behalf of
      the copyright owner. For the purposes of this definition, "submitted"
      means any form of electronic, verbal, or written communication sent
      to the Licensor or its representatives, including but not limited to
      communication on electronic mailing lists, source code control systems,
      and issue tracking systems that are managed by, or on behalf of, the
      Licensor for the purpose of discussing and improving the Work, but
      excluding communication that is conspicuously marked or otherwise
      designated in writing by the copyright owner as "Not a Contribution."

      "Contributor" shall mean Licensor and any individual or Legal Entity
      on behalf of whom a Contribution has been received by Licensor and
      subsequently incorporated within the Work.

   2. Grant of Copyright License. Subject to the terms and conditions of
      this License, each Contributor hereby grants to You a perpetual,
      worldwide, non-exclusive, no-charge, royalty-free, irrevocable
      copyright license to reproduce, prepare Derivative Works of,
      publicly display, publicly perform, sublicense, and distribute the
      Work and such Derivative Works in Source or Object form.

   3. Grant of Patent License. Subject to the terms and conditions of
      this License, each Contributor hereby grants to You a perpetual,
      worldwide, non-exclusive, no-charge, royalty-free, irrevocable
      (except as stated in this section) patent license to make, have made,
      use, offer to sell, sell, import, and otherwise transfer the Work,
      where such license applies only to those patent claims licensable
      by such Contributor that are necessarily infringed by their
      Contribution(s) alone or by combination of their Contribution(s)
      with the Work to which such Contribution(s) was submitted. If You
      institute patent litigation against any entity (including a
      cross-claim or counterclaim in a lawsuit) alleging that the Work
      or a Contribution incorporated within the Work constitutes direct
      or contributory patent infringement, then any patent licenses
      granted to You under this License for that Work shall terminate
      as of the date such litigation is filed.

   4. Redistribution. You may reproduce and distribute copies of the
      Work or Derivative Works thereof in any medium, with or without
      modifications, and in Source or Object form, provided that You
      meet the following conditions:

      (a) You must give any other recipients of the Work or
          Derivative Works a copy of this License; and

      (b) You must cause any modified files to carry prominent notices
          stating that You changed the files; and

      (c) You must retain, in the Source form of any Derivative Works
          that You distribute, all copyright, patent, trademark, and
          attribution notices from the Source form of the Work,
          excluding those notices that do not pertain to any part of
          the Derivative Works; and

      (d) If the Work includes a "NOTICE" text file as part of its
          distribution, then any Derivative Works that You distribute must
          include a readable copy of the attribution notices contained
          within such NOTICE file, excluding those notices that do not
          pertain to any part of the Derivative Works, in at least one
          of the following places: within a NOTICE text file distributed
          as part of the Derivative Works; within the Source form or
          documentation, if provided along with the Derivative Works; or,
          within a display generated by the Derivative Works, if and
          wherever such third-party notices normally appear. The contents
          of the NOTICE file are for informational purposes only and
          do not modify the License. You may add Your own attribution
          notices within Derivative Works that You distribute, alongside
          or as an addendum to the NOTICE text from the Work, provided
          that such additional attribution notices cannot be construed
          as modifying the License.

      You may add Your own copyright statement to Your modifications and
      may provide additional or different license terms and conditions
      for use, reproduction, or distribution of Your modifications, or
      for any such Derivative Works as a whole, provided Your use,
      reproduction, and distribution of the Work otherwise complies with
      the conditions stated in this License.

   5. Submission of Contributions. Unless You explicitly state otherwise,
      any Contribution intentionally submitted for inclusion in the Work
      by You to the Licensor shall be under the terms and conditions of
      this License, without any additional terms or conditions.
      Notwithstanding the above, nothing herein shall supersede or modify
      the terms of any separate license agreement you may have executed
      with Licensor regarding such Contributions.

   6. Trademarks. This License does not grant permission to use the trade
      names, trademarks, service marks, or product names of the Licensor,
      except as required for reasonable and customary use in describing the
      origin of the Work and reproducing the content of the NOTICE file.

   7. Disclaimer of Warranty. Unless required by applicable law or
      agreed to in writing, Licensor provides the Work (and each
      Contributor provides its Contributions) on an "AS IS" BASIS,
      WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or
      implied, including, without limitation, any warranties or conditions
      of TITLE, NON-INFRINGEMENT, MERCHANTABILITY, or FITNESS FOR A
      PARTICULAR PURPOSE. You are solely responsible for determining the
      appropriateness of using or redistributing the Work and assume any
      risks associated with Your exercise of permissions under this License.

   8. Limitation of Liability. In no event and under no legal theory,
      whether in tort (including negligence), contract, or otherwise,
      unless required by applicable law (such as deliberate and grossly
      negligent acts) or agreed to in writing, shall any Contributor be
      liable to You for damages, including any direct, indirect, special,
      incidental, or consequential damages of any character arising as a
      result of this License or out of the use or inability to use the
      Work (including but not limited to damages for loss of goodwill,
      work stoppage, computer failure or malfunction, or any and all
      other commercial damages or losses), even if such Contributor
      has been advised of the possibility of such damages.

   9. Accepting Warranty or Additional Liability. While redistributing
      the Work or Derivative Works thereof, You may choose to offer,
      and charge a fee for, acceptance of support, warranty, indemnity,
      or other liability obligations and/or rights consistent with this
      License. However, in accepting such obligations, You may act only
      on Your own behalf and on Your sole responsibility, not on behalf
      of any other Contributor, and only if You agree to indemnify,
      defend, and hold each Contributor harmless for any liability
      incurred by, or claims asserted against, such Contributor by reason
      of your accepting any such warranty or additional liability.

   END OF TERMS AND CONDITIONS

   APPENDIX: How to apply the Apache License to your work.

      To apply the Apache License to your work, attach the following
      boilerplate notice, with the fields enclosed by brackets "[]"
      replaced with your own identifying information. (Don't include
      the brackets!)  The text should be enclosed in the appropriate
      comment syntax for the file format. We also recommend that a
      file or class name and description of purpose be included on the
      same "printed page" as the copyright notice for easier
      identification within third-party archives.

   Copyright [yyyy] [name of copyright owner]

   Licensed under the Apache License, Version 2.0 (the "License");
   you may not use this file except in compliance with the License.
   You may obtain a copy of the License at

       http://www.apache.org/licenses/LICENSE-2.0

   Unless required by applicable law or agreed to in writing, software
   distributed under the License is distributed on an "AS IS" BASIS,
   WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
   See the License for the specific language governing permissions and
   limitations under the License.


Licenses for support code
-------------------------

Parts of the TLS test suite are under the Go license. This code is not included
in BoringSSL (i.e. libcrypto and libssl) when compiled, however, so
distributing code linked against BoringSSL does not trigger this license:

Copyright (c) 2009 The Go Authors. All rights reserved.

Redistribution and use in source and binary forms, with or without
modification, are permitted provided that the following conditions are
met:

   * Redistributions of source code must retain the above copyright
notice, this list of conditions and the following disclaimer.
   * Redistributions in binary form must reproduce the above
copyright notice, this list of conditions and the following disclaimer
in the documentation and/or other materials provided with the
distribution.
   * Neither the name of Google Inc. nor the names of its
contributors may be used to endorse or promote products derived from
this software without specific prior written permission.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS
"AS IS" AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT
LIMITED TO, THE IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR
A PARTICULAR PURPOSE ARE DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT
OWNER OR CONTRIBUTORS BE LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL,
SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT
LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES; LOSS OF USE,
DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER CAUSED AND ON ANY
THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY, OR TORT
(INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE
OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.
```

## CUTLASS BSD-3-Clause notice

From `cutlass.txt` in stable-diffusion.cpp's prebuilt Windows CUDA archive at `f036d77`, which is
`LICENSE.txt` of `NVIDIA/cutlass` v3.9.2 (`ad7b2f5e84fcfa124cb02b91d5bd26d238c0459e`). It covers
the CUTLASS and CuTe kernels in the Windows CUDA editing runtime's `stable-diffusion.dll`; the
file is copied to `engine/_internal/edit/cutlass.txt`.

```text
Copyright (c) 2017 - 2025 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
SPDX-License-Identifier: BSD-3-Clause

Redistribution and use in source and binary forms, with or without
modification, are permitted provided that the following conditions are met:

1. Redistributions of source code must retain the above copyright notice, this
list of conditions and the following disclaimer.

2. Redistributions in binary form must reproduce the above copyright notice,
this list of conditions and the following disclaimer in the documentation
and/or other materials provided with the distribution.

3. Neither the name of the copyright holder nor the names of its
contributors may be used to endorse or promote products derived from
this software without specific prior written permission.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS"
AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE
IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE
DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT HOLDER OR CONTRIBUTORS BE LIABLE
FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL
DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR
SERVICES; LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER
CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY,
OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE
OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.
```

## cpp-httplib MIT notice

From `LICENSE` of `yhirose/cpp-httplib`, tag `v0.28.0`
(<https://raw.githubusercontent.com/yhirose/cpp-httplib/v0.28.0/LICENSE>), the version vendored at
`thirdparty/httplib.h` in stable-diffusion.cpp `f036d77` (whose header reads "Copyright (c) 2025
Yuji Hirose. All rights reserved. MIT License"). It is compiled into `sd-cli.exe` in the Windows
`edit/` runtimes.

```text
The MIT License (MIT)

Copyright (c) 2017 yhirose

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

## Linux AppImage WebKitGTK notice

The Linux AppImages bundle WebKitGTK (`libwebkit2gtk-4.1`, `libjavascriptcoregtk-4.1`,
`WebKitWebProcess`, `WebKitNetworkProcess` and the injected bundle) built by LocalSR's CI,
unmodified except for two patches: the ANGLE build fix in
`packaging/linux/webkitgtk-gcc12-angle.patch` and the Skia fix in
`packaging/linux/webkitgtk-skia-colrv1-freetype-abi.patch`, which reads COLRv1 colour fonts
safely when the host's FreeType is 2.13 or newer (it changes Skia code and is under Skia's
BSD-3-Clause licence, `Source/ThirdParty/skia/LICENSE`, which the AppImage carries). The build
uses the upstream release tarball pinned by version and SHA-256 in `packaging/linux/webkitgtk.json`
(<https://webkitgtk.org/releases/>), with `scripts/build_webkitgtk.sh` on Ubuntu 22.04. Each
AppImage's corresponding-source bundle holds that tarball, the patches, the build script and its
CMake options, and WebKit's licence texts under `extra-sources/webkitgtk/`. Tauri's AppImage
bundler then rewrites the path prefix `/usr` to `././` inside the bundled `libwebkit*` files, so
they find their helper processes inside the AppImage (Tauri CLI 2.13.0,
`linuxdeploy-plugin-gtk.sh`: `find "$APPDIR"/usr/lib* -name 'libwebkit*' -exec sed -i -e
"s|/usr|././|g" '{}' \;`). LocalSR loads WebKitGTK as a shared library, so you can use a modified
WebKitGTK with it:

1. Unpack the AppImage: `./LocalSR-*.AppImage --appimage-extract` (writes `squashfs-root/`).
2. On Ubuntu 22.04, change the source and run `scripts/build_webkitgtk.sh build OUT` with the pin
   from the source bundle (or your own CMake options), then unpack `OUT/webkitgtk-jammy.tar`.
3. Copy its `usr/lib/x86_64-linux-gnu/libwebkit2gtk-4.1.so.0` and
   `libjavascriptcoregtk-4.1.so.0` over the ones in `squashfs-root/usr/lib/`, and its
   `usr/lib/x86_64-linux-gnu/webkit2gtk-4.1/` over `squashfs-root/usr/lib/x86_64-linux-gnu/webkit2gtk-4.1/`.
4. Apply the same rewrite: `find squashfs-root/usr/lib* -name 'libwebkit*' -exec sed -i -e
   's|/usr|././|g' '{}' \;`.
5. Run `squashfs-root/AppRun`, or pack the folder again with `appimagetool`.

The full texts of the
GNU Library General Public License version 2 and the GNU Lesser General Public License version
2.1 are in `engine/_internal/ubuntu-notices/` (`LGPL-2`, `LGPL-2.1`) and in the source bundle
(`licences/Source_WebCore_LICENSE-LGPL-2`, `licences/Source_WebCore_LICENSE-LGPL-2.1`).

WebCore and WebKit are free software under the GNU Library/Lesser General Public License; their
files carry this notice (here from `Source/WebKit/UIProcess/API/glib/WebKitWebContext.cpp`):

    This library is free software; you can redistribute it and/or
    modify it under the terms of the GNU Library General Public
    License as published by the Free Software Foundation; either
    version 2 of the License, or (at your option) any later version.

    This library is distributed in the hope that it will be useful,
    but WITHOUT ANY WARRANTY; without even the implied warranty of
    MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the GNU
    Library General Public License for more details.

    You should have received a copy of the GNU Library General Public License
    along with this library; see the file COPYING.LIB.  If not, write to
    the Free Software Foundation, Inc., 51 Franklin Street, Fifth Floor,
    Boston, MA 02110-1301, USA.

Much of JavaScriptCore, WTF and WebCore is under the following BSD license
(`Source/WebCore/LICENSE-APPLE`, verbatim):

    Copyright (C) 2005, 2006, 2007, 2008, 2009 Apple Inc. All rights reserved.

    Redistribution and use in source and binary forms, with or without
    modification, are permitted provided that the following conditions
    are met:
    1.  Redistributions of source code must retain the above copyright
        notice, this list of conditions and the following disclaimer.
    2.  Redistributions in binary form must reproduce the above copyright
        notice, this list of conditions and the following disclaimer in the
        documentation and/or other materials provided with the distribution.

    THIS SOFTWARE IS PROVIDED BY APPLE INC. AND ITS CONTRIBUTORS ``AS IS'' AND ANY
    EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE IMPLIED
    WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE
    DISCLAIMED. IN NO EVENT SHALL APPLE INC. OR ITS CONTRIBUTORS BE LIABLE FOR ANY
    DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES
    (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES;
    LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER CAUSED AND ON
    ANY THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY, OR TORT
    (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE OF THIS
    SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.

Third-party code compiled into this WebKitGTK build keeps its own licence. With the GTK port's
default options that is ANGLE (BSD-3-Clause, with xxHash, BSD-2-Clause), Skia (BSD-3-Clause,
with skcms, BSD-3-Clause), pdf.js (Apache-2.0; built in with its CMaps, Adobe BSD-3-Clause, its
standard fonts, Foxit/PDFium BSD-3-Clause and Liberation SIL Open Font License 1.1, its ICC
profile, CC0-1.0, and its JBIG2 and OpenJPEG decoders: PDFium's JBIG2 code, BSD-3-Clause, and
OpenJPEG, BSD-2-Clause, as built by Mozilla under Apache-2.0 and BSD-2-Clause), libsysprof-capture
(BSD-2-Clause-Patent) and xdgmime (LGPL-2.0-or-later or AFL-2.0). Outside `Source/ThirdParty`,
WTF compiles in double-conversion (`wtf/dtoa`, BSD-3-Clause, the V8 project authors), fast_float
(Apache-2.0 or MIT or BSL-1.0), dragonbox (Apache-2.0 WITH LLVM-exception or BSL-1.0), simdutf
(MIT or Apache-2.0), SIMDe (MIT), code from libc++ (NCSA or MIT) and LLVM (Apache-2.0 WITH
LLVM-exception), and ICU's headers (Unicode licence); JavaScriptCore compiles in Zydis and Zycore
(MIT, the x86_64 JIT disassembler) and Temporal code from temporal_rs (MIT) and ICU4X (Unicode
License v3); and the Web Inspector, which WebKitGTK builds in as resources, carries CodeMirror
(MIT), Esprima (BSD-2-Clause), three.js (MIT) and Microsoft's CSS documentation data (MIT).
pdf.js's interface translations (`web/locale/*/viewer.ftl`) and four of its icons
(`altText_spinner.svg`, `annotation-paperclip.svg`, `annotation-pushpin.svg`,
`toolbarButton-editorStamp.svg`) come from Firefox and are under the Mozilla Public License 2.0
(<https://mozilla.org/MPL/2.0/>), as is the libsoup directory listing script WebKit's network
process uses (`Source/WebKit/NetworkProcess/soup/Resources/directory.js`, "based on Firefox
directory listing"). They are built in unchanged, and their source form is in the pinned tarball
in each AppImage's corresponding-source bundle, at the same paths under `Source/`. A few WebKit
files are under other terms that allow this use: `Source/WTF/wtf/text/Base64.cpp` is LGPL-2.0
(version 2 only); WebCore's GIF, PNG and JPEG decoders and `JSDateMath.cpp` come from Mozilla
and may be used under the LGPL, the MPL 1.1 or the GPL, and LocalSR uses them under the LGPL; `Source/WebCore/xml/XPathGrammar.cpp`
and ANGLE's generated parsers are Bison output under the Bison exception;
`CryptographicallyRandomNumber.cpp` is ISC; `Brigand.h` and ANGLE's `SynchronizedValue.h` are
BSL-1.0. No file in what this build compiles is under the GPL alone, a non-commercial licence or
an advertising clause (checked header by header in the pinned tarball for 0.8.0).

Their licence files, copied unchanged from the pinned tarball together with WebKit's own, are in
every AppImage under `usr/share/doc/webkitgtk-localsr/` (file names are the tarball paths with
`/` replaced by `_`, for example `Source_ThirdParty_ANGLE_LICENSE`). Because the copyright
holders differ from file to file, the same folder also has `WebKitGTK-file-notices.txt`: every
copyright line from the header of each source file in the directories the build compiles from,
grouped under the licence text those files carry (`scripts/webkitgtk_file_notices.py` writes it
from the pinned tarball). ANGLE's zlib helper
(`third_party/zlib/google/compression_utils_portable.cc`, Copyright 2019 The Chromium Authors)
is under Chromium's BSD licence, which the tarball does not include
(<https://chromium.googlesource.com/chromium/src/+/main/LICENSE>, verbatim):

    Copyright 2015 The Chromium Authors

    Redistribution and use in source and binary forms, with or without
    modification, are permitted provided that the following conditions are
    met:

       * Redistributions of source code must retain the above copyright
    notice, this list of conditions and the following disclaimer.
       * Redistributions in binary form must reproduce the above
    copyright notice, this list of conditions and the following disclaimer
    in the documentation and/or other materials provided with the
    distribution.
       * Neither the name of Google LLC nor the names of its
    contributors may be used to endorse or promote products derived from
    this software without specific prior written permission.

    THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS
    "AS IS" AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT
    LIMITED TO, THE IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR
    A PARTICULAR PURPOSE ARE DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT
    OWNER OR CONTRIBUTORS BE LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL,
    SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT
    LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES; LOSS OF USE,
    DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER CAUSED AND ON ANY
    THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY, OR TORT
    (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE
    OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.

pdf.js also ships `quickjs-eval.js`, its scripting sandbox: QuickJS compiled to WebAssembly by
Mozilla's pdf.js.quickjs. pdf.js states that both are under the MIT licence, so `quickjs-eval.js`
is too (<https://github.com/mozilla/pdf.js/blob/master/external/quickjs/README.md>). The tarball
has no licence file for it; the two licences, verbatim from
<https://github.com/bellard/quickjs/blob/master/LICENSE> and
<https://github.com/mozilla/pdf.js.quickjs/blob/main/LICENSE>:

    QuickJS Javascript Engine

    Copyright (c) 2017-2021 Fabrice Bellard
    Copyright (c) 2017-2021 Charlie Gordon

    Permission is hereby granted, free of charge, to any person obtaining a copy
    of this software and associated documentation files (the "Software"), to deal
    in the Software without restriction, including without limitation the rights
    to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
    copies of the Software, and to permit persons to whom the Software is
    furnished to do so, subject to the following conditions:

    The above copyright notice and this permission notice shall be included in
    all copies or substantial portions of the Software.

    THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
    IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
    FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL
    THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
    LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
    OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN
    THE SOFTWARE.

    MIT License

    Copyright (c) 2026 Mozilla Foundation

    Permission is hereby granted, free of charge, to any person obtaining a copy
    of this software and associated documentation files (the "Software"), to deal
    in the Software without restriction, including without limitation the rights
    to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
    copies of the Software, and to permit persons to whom the Software is
    furnished to do so, subject to the following conditions:

    The above copyright notice and this permission notice shall be included in
    all copies or substantial portions of the Software.

    THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
    IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
    FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL
    THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
    LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
    OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN
    THE SOFTWARE.

## libdeflate MIT notice

The `deflate` Python wheel (python-deflate 0.9.0, MIT, Copyright (c) 2020 Dan Watson) links
libdeflate statically. It compresses the strips of TIFF exports on macOS (Apple silicon and
Intel), Windows x64 and Linux x64. Without it the same strips are compressed by zlib.
libdeflate is MIT; the licence text below is copied verbatim from
https://github.com/ebiggers/libdeflate/blob/master/COPYING.

```
Copyright 2016 Eric Biggers
Copyright 2024 Google LLC

Permission is hereby granted, free of charge, to any person
obtaining a copy of this software and associated documentation files
(the "Software"), to deal in the Software without restriction,
including without limitation the rights to use, copy, modify, merge,
publish, distribute, sublicense, and/or sell copies of the Software,
and to permit persons to whom the Software is furnished to do so,
subject to the following conditions:

The above copyright notice and this permission notice shall be
included in all copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND,
EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF
MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND
NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS
BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN
ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN
CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```


## AppImageKit AppRun MIT notice

Tauri downloads the AppImageKit launcher from its `apprun-old` binary release;
linuxdeploy retains it as `AppRun.wrapped` when adding the launch hooks.

MIT License

If not stated otherwise within the individual file or subdirectory, the
original source code in this repository is licensed as below. This does not
necessarily apply for all dependencies. For the sake of clarity, this license
does NOT apply to the contents of AppImages that anyone may create.
Software contained inside an AppImage may be licensed under any license at the
discretion of the respecive rights holder(s).

Copyright (c) 2004-20 Simon Peter

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.

## Linux wheel image codec notices

The Linux Pillow 13.0.0 wheel ships its upstream image codec notices in
`pillow-13.0.0.dist-info/licenses/LICENSE`. TorchVision 0.29.2, 0.29.1 and 0.28.0
carry libjpeg-turbo 3.1.3, libpng 1.6.56, libwebp 1.6.0 (including libsharpyuv),
and zlib 1.3.2 in their `torchvision.libs` directories. linuxdeploy may also
copy these libraries into the AppImage's `usr/lib`. The libwebp BSD notice
and additional IP rights grant appear in the libwebp and libwebm notice above.

The same libraries come with the macOS and Windows engines, at these versions
(read from the pinned wheels): TorchVision 0.29.2 (macOS arm64, Windows
CPU/DirectML/CUDA, Linux CPU/CUDA/XPU), 0.29.1+cu126 (Linux CUDA 12 Legacy) and
0.28.0+rocm7.2 (Linux ROCm) bundle libpng 1.6.56 and libwebp 1.6.0/libsharpyuv
(`libwebp.7.2.0`); the Windows ROCm Labs edition's TorchVision `0.29.2+rocm10.2.0`
bundles neither libpng nor libwebp; the Intel Mac Labs edition's TorchVision
0.17.2 bundles libpng 1.6.39 and zlib 1.2.13, with no libwebp; and Pillow
13.0.0 bundles libpng 1.6.58 and libwebp 1.6.0/libsharpyuv on macOS (arm64 and
Intel) and Linux (its Windows wheel has no libpng and links libwebp 1.6.0 into
its extension modules). The libpng licence below (PNG Reference Library License
version 2, for libpng 1.6.36 and later: the same text in 1.6.56 and 1.6.58, and
differing in 1.6.39 only in the 2022 copyright end year) covers every one of
these libpng copies, and the libwebp notice above covers every libwebp copy.

This software is based in part on the work of the Independent JPEG Group.

### libjpeg-turbo 3.1.3

From `README.ijg` and `LICENSE.md` of libjpeg-turbo 3.1.3.

LEGAL ISSUES
============

In plain English:

1. We don't promise that this software works.  (But if you find any bugs,
   please let us know!)
2. You can use this software for whatever you want.  You don't have to pay us.
3. You may not pretend that you wrote this software.  If you use it in a
   program, you must acknowledge somewhere in your documentation that
   you've used the IJG code.

In legalese:

The authors make NO WARRANTY or representation, either express or implied,
with respect to this software, its quality, accuracy, merchantability, or
fitness for a particular purpose.  This software is provided "AS IS", and you,
its user, assume the entire risk as to its quality and accuracy.

This software is copyright (C) 1991-2020, Thomas G. Lane, Guido Vollbeding.
All Rights Reserved except as specified below.

Permission is hereby granted to use, copy, modify, and distribute this
software (or portions thereof) for any purpose, without fee, subject to these
conditions:
(1) If any part of the source code for this software is distributed, then this
README file must be included, with this copyright and no-warranty notice
unaltered; and any additions, deletions, or changes to the original files
must be clearly indicated in accompanying documentation.
(2) If only executable code is distributed, then the accompanying
documentation must state that "this software is based in part on the work of
the Independent JPEG Group".
(3) Permission for use of this software is granted only if the user accepts
full responsibility for any undesirable consequences; the authors accept
NO LIABILITY for damages of any kind.

These conditions apply to any software derived from or based on the IJG code,
not just to the unmodified library.  If you use our work, you ought to
acknowledge us.

Permission is NOT granted for the use of any IJG author's name or company name
in advertising or publicity relating to this software or products derived from
it.  This software may be referred to only as "the Independent JPEG Group's
software".

We specifically permit and encourage the use of this software as the basis of
commercial products, provided that all warranty or liability claims are
assumed by the product vendor.

libjpeg-turbo Licenses
======================

libjpeg-turbo is covered by two compatible BSD-style open source licenses:

- The IJG (Independent JPEG Group) License, which is listed in
  [README.ijg](README.ijg)

  This license applies to the libjpeg API library and associated programs,
  including any code inherited from libjpeg and any modifications to that
  code.  Note that the libjpeg-turbo SIMD source code bears the
  [zlib License](https://opensource.org/licenses/Zlib), but in the context of
  the overall libjpeg API library, the terms of the zlib License are subsumed
  by the terms of the IJG License.

- The Modified (3-clause) BSD License, which is listed below

  This license applies to the TurboJPEG API library and associated programs, as
  well as the build system.  Note that the TurboJPEG API library wraps the
  libjpeg API library, so in the context of the overall TurboJPEG API library,
  both the terms of the IJG License and the terms of the Modified (3-clause)
  BSD License apply.


Complying with the libjpeg-turbo Licenses
=========================================

This section provides a roll-up of the libjpeg-turbo licensing terms, to the
best of our understanding.  This is not a license in and of itself.  It is
intended solely for clarification.

1.  If you are distributing a modified version of the libjpeg-turbo source,
    then:

    1.  You cannot alter or remove any existing copyright or license notices
        from the source.

        **Origin**
        - Clause 1 of the IJG License
        - Clause 1 of the Modified BSD License
        - Clauses 1 and 3 of the zlib License

    2.  You must add your own copyright notice to the header of each source
        file you modified, so others can tell that you modified that file.  (If
        there is not an existing copyright header in that file, then you can
        simply add a notice stating that you modified the file.)

        **Origin**
        - Clause 1 of the IJG License
        - Clause 2 of the zlib License

    3.  You must include the IJG README file, and you must not alter any of the
        copyright or license text in that file.

        **Origin**
        - Clause 1 of the IJG License

2.  If you are distributing only libjpeg-turbo binaries without the source, or
    if you are distributing an application that statically links with
    libjpeg-turbo, then:

    1.  Your product documentation must include a message stating:

        This software is based in part on the work of the Independent JPEG
        Group.

        **Origin**
        - Clause 2 of the IJG license

    2.  If your binary distribution includes or uses the TurboJPEG API, then
        your product documentation must include the text of the Modified BSD
        License (see below.)

        **Origin**
        - Clause 2 of the Modified BSD License

3.  You cannot use the name of the IJG or The libjpeg-turbo Project or the
    contributors thereof in advertising, publicity, etc.

    **Origin**
    - IJG License
    - Clause 3 of the Modified BSD License

4.  The IJG and The libjpeg-turbo Project do not warrant libjpeg-turbo to be
    free of defects, nor do we accept any liability for undesirable
    consequences resulting from your use of the software.

    **Origin**
    - IJG License
    - Modified BSD License
    - zlib License


The Modified (3-clause) BSD License
===================================

Copyright (C)2009-2025 D. R. Commander.  All Rights Reserved.<br>
Copyright (C)2015 Viktor Szathmáry.  All Rights Reserved.

Redistribution and use in source and binary forms, with or without
modification, are permitted provided that the following conditions are met:

- Redistributions of source code must retain the above copyright notice,
  this list of conditions and the following disclaimer.
- Redistributions in binary form must reproduce the above copyright notice,
  this list of conditions and the following disclaimer in the documentation
  and/or other materials provided with the distribution.
- Neither the name of the libjpeg-turbo Project nor the names of its
  contributors may be used to endorse or promote products derived from this
  software without specific prior written permission.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS",
AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE
IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE
ARE DISCLAIMED.  IN NO EVENT SHALL THE COPYRIGHT HOLDERS OR CONTRIBUTORS BE
LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR
CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF
SUBSTITUTE GOODS OR SERVICES; LOSS OF USE, DATA, OR PROFITS; OR BUSINESS
INTERRUPTION) HOWEVER CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN
CONTRACT, STRICT LIABILITY, OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE)
ARISING IN ANY WAY OUT OF THE USE OF THIS SOFTWARE, EVEN IF ADVISED OF THE
POSSIBILITY OF SUCH DAMAGE.


Why Two Licenses?
=================

The zlib License could have been used instead of the Modified (3-clause) BSD
License, and since the IJG License effectively subsumes the distribution
conditions of the zlib License, this would have effectively placed
libjpeg-turbo binary distributions under the IJG License.  However, the IJG
License specifically refers to the Independent JPEG Group and does not extend
attribution and endorsement protections to other entities.  Thus, it was
desirable to choose a license that granted us the same protections for new code
that were granted to the IJG for code derived from their software.

### libpng 1.6.56

COPYRIGHT NOTICE, DISCLAIMER, and LICENSE
=========================================

PNG Reference Library License version 2
---------------------------------------

 * Copyright (c) 1995-2026 The PNG Reference Library Authors.
 * Copyright (c) 2018-2026 Cosmin Truta.
 * Copyright (c) 2000-2002, 2004, 2006-2018 Glenn Randers-Pehrson.
 * Copyright (c) 1996-1997 Andreas Dilger.
 * Copyright (c) 1995-1996 Guy Eric Schalnat, Group 42, Inc.

The software is supplied "as is", without warranty of any kind,
express or implied, including, without limitation, the warranties
of merchantability, fitness for a particular purpose, title, and
non-infringement.  In no event shall the Copyright owners, or
anyone distributing the software, be liable for any damages or
other liability, whether in contract, tort or otherwise, arising
from, out of, or in connection with the software, or the use or
other dealings in the software, even if advised of the possibility
of such damage.

Permission is hereby granted to use, copy, modify, and distribute
this software, or portions hereof, for any purpose, without fee,
subject to the following restrictions:

 1. The origin of this software must not be misrepresented; you
    must not claim that you wrote the original software.  If you
    use this software in a product, an acknowledgment in the product
    documentation would be appreciated, but is not required.

 2. Altered source versions must be plainly marked as such, and must
    not be misrepresented as being the original software.

 3. This Copyright notice may not be removed or altered from any
    source or altered source distribution.


PNG Reference Library License version 1 (for libpng 0.5 through 1.6.35)
-----------------------------------------------------------------------

libpng versions 1.0.7, July 1, 2000, through 1.6.35, July 15, 2018 are
Copyright (c) 2000-2002, 2004, 2006-2018 Glenn Randers-Pehrson, are
derived from libpng-1.0.6, and are distributed according to the same
disclaimer and license as libpng-1.0.6 with the following individuals
added to the list of Contributing Authors:

    Simon-Pierre Cadieux
    Eric S. Raymond
    Mans Rullgard
    Cosmin Truta
    Gilles Vollant
    James Yu
    Mandar Sahastrabuddhe
    Google Inc.
    Vadim Barkov

and with the following additions to the disclaimer:

    There is no warranty against interference with your enjoyment of
    the library or against infringement.  There is no warranty that our
    efforts or the library will fulfill any of your particular purposes
    or needs.  This library is provided with all faults, and the entire
    risk of satisfactory quality, performance, accuracy, and effort is
    with the user.

Some files in the "contrib" directory and some configure-generated
files that are distributed with libpng have other copyright owners, and
are released under other open source licenses.

libpng versions 0.97, January 1998, through 1.0.6, March 20, 2000, are
Copyright (c) 1998-2000 Glenn Randers-Pehrson, are derived from
libpng-0.96, and are distributed according to the same disclaimer and
license as libpng-0.96, with the following individuals added to the
list of Contributing Authors:

    Tom Lane
    Glenn Randers-Pehrson
    Willem van Schaik

libpng versions 0.89, June 1996, through 0.96, May 1997, are
Copyright (c) 1996-1997 Andreas Dilger, are derived from libpng-0.88,
and are distributed according to the same disclaimer and license as
libpng-0.88, with the following individuals added to the list of
Contributing Authors:

    John Bowler
    Kevin Bracey
    Sam Bushell
    Magnus Holmgren
    Greg Roelofs
    Tom Tanner

Some files in the "scripts" directory have other copyright owners,
but are released under this license.

libpng versions 0.5, May 1995, through 0.88, January 1996, are
Copyright (c) 1995-1996 Guy Eric Schalnat, Group 42, Inc.

For the purposes of this copyright and license, "Contributing Authors"
is defined as the following set of individuals:

    Andreas Dilger
    Dave Martindale
    Guy Eric Schalnat
    Paul Schmidt
    Tim Wegner

The PNG Reference Library is supplied "AS IS".  The Contributing
Authors and Group 42, Inc. disclaim all warranties, expressed or
implied, including, without limitation, the warranties of
merchantability and of fitness for any purpose.  The Contributing
Authors and Group 42, Inc. assume no liability for direct, indirect,
incidental, special, exemplary, or consequential damages, which may
result from the use of the PNG Reference Library, even if advised of
the possibility of such damage.

Permission is hereby granted to use, copy, modify, and distribute this
source code, or portions hereof, for any purpose, without fee, subject
to the following restrictions:

 1. The origin of this source code must not be misrepresented.

 2. Altered versions must be plainly marked as such and must not
    be misrepresented as being the original source.

 3. This Copyright notice may not be removed or altered from any
    source or altered source distribution.

The Contributing Authors and Group 42, Inc. specifically permit,
without fee, and encourage the use of this source code as a component
to supporting the PNG file format in commercial products.  If you use
this source code in a product, acknowledgment is not required but would
be appreciated.

### zlib 1.3.2

Copyright notice:

 (C) 1995-2026 Jean-loup Gailly and Mark Adler

  This software is provided 'as-is', without any express or implied
  warranty.  In no event will the authors be held liable for any damages
  arising from the use of this software.

  Permission is granted to anyone to use this software for any purpose,
  including commercial applications, and to alter it and redistribute it
  freely, subject to the following restrictions:

  1. The origin of this software must not be misrepresented; you must not
     claim that you wrote the original software. If you use this software
     in a product, an acknowledgment in the product documentation would be
     appreciated but is not required.
  2. Altered source versions must be plainly marked as such, and must not be
     misrepresented as being the original software.
  3. This notice may not be removed or altered from any source distribution.

  Jean-loup Gailly        Mark Adler
  jloup@gzip.org          madler@alumni.caltech.edu

## zlib-ng zlib License notice

From `LICENSE.md` of zlib-ng 2.3.3 (<https://raw.githubusercontent.com/zlib-ng/zlib-ng/2.3.3/LICENSE.md>),
as shipped in the `zlib-ng` 1.1.0 wheel (`zlib_ng/zlib-ng/LICENSE.md`):

```text
(C) 1995-2024 Jean-loup Gailly and Mark Adler

This software is provided 'as-is', without any express or implied
warranty. In no event will the authors be held liable for any damages
arising from the use of this software.

Permission is granted to anyone to use this software for any purpose,
including commercial applications, and to alter it and redistribute it
freely, subject to the following restrictions:

1. The origin of this software must not be misrepresented; you must not
   claim that you wrote the original software. If you use this software
   in a product, an acknowledgment in the product documentation would be
   appreciated but is not required.

2. Altered source versions must be plainly marked as such, and must not be
   misrepresented as being the original software.

3. This notice may not be removed or altered from any source distribution.
```

## Ubuntu native library notices

The frozen Linux engine includes the build host's package copyright files in
`engine/_internal/ubuntu-notices/<package>/copyright` for libgtk-3-0,
libgdk-pixbuf-2.0-0, librsvg2-common, libpulse0, libdeflate0, libquadmath0,
libibverbs1, ibverbs-providers, libgstreamer1.0-0, libnl-3-200,
libnl-route-3-200, librdmacm1, libbz2-1.0 (bzip2) and libuuid1 (util-linux
libuuid) when those packages are installed. The Apache-2.0, BSD, GPL-2, GPL-3,
LGPL-2, LGPL-2.1 and LGPL-3 texts from `/usr/share/common-licenses` are included
in the same notice directory.

Each Linux AppImage also carries the Debian copyright file of every Ubuntu
package it bundles a library from, at `usr/share/doc/<package>/copyright`, and
the common licence texts those files refer to, at `usr/share/common-licenses/`.
The list of packages is the one the corresponding-source bundle uses, so every
Ubuntu package whose source ships with an AppImage has its notice inside it.
These packages keep their own licences (mostly LGPL-2.0, LGPL-2.1 or
LGPL-3.0-or-later, plus MIT/X11, BSD, ICU, Apache-2.0 and, for libdb5.3, the
Sleepycat licence); GPL-only packages are not bundled. The GDK Pixbuf TIFF
loader is left out, and with it libtiff and JBIG-KIT's GPL-2.0-or-later libjbig.
Corresponding Ubuntu source packages accompany the AppImage, including the
GTK input modules, print modules and image loaders. For the Ubuntu
libquadmath copy, the GCC source package is included alongside the separate
GCC source archive corresponding to NumPy's vendored libquadmath. The GCC
Runtime Library Exception 3.1 applies to libgfortran and the other GCC
exception-covered runtimes; libquadmath uses the LGPL.

## ROCm 7.2 device code notices

PyTorch 2.13.0+rocm7.2 distributes compiled device code for hipBLASLt, rocBLAS
and hipSPARSELt, including Tensile-generated kernels. These projects use the
MIT licence. The hipBLASLt, hipSPARSELt and Tensile 7.2.0 license files carry
the AMD MIT notice above. The complete rocBLAS 7.2.0 license file, including
its third-party notices, follows; the rocBLAS 7.1.1 license file of the gfx906
Tensile library in the Linux ROCm package (Fedora 44's `rocblas-7.1.1-7.fc44`)
is the same text.

MIT License

Copyright (C) Advanced Micro Devices, Inc.

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.

---

This product includes software from copyright holders as shown below, and distributed under their license terms as specified.


-- Innovative Computing Laboratory
  -- Electrical Engineering and Computer Science Department
  -- University of Tennessee
  -- (C) Copyright 2009-2020

Redistribution and use in source and binary forms, with or without modification, are permitted provided that the following conditions are met:

*  Redistributions of source code must retain the above copyright notice, this list of conditions and the following disclaimer.
*  Redistributions in binary form must reproduce the above copyright notice, this list of conditions and the following disclaimer in the documentation and/or other materials provided with the distribution.
*  Neither the name of the University of Tennessee, Knoxville nor the names of its contributors may be used to endorse or promote products derived from this software without specific prior written permission.

This software is provided by the copyright holders and contributors "as is" and any express or implied warranties, including, but not limited to, the implied warranties of merchantability and fitness for a particular purpose are disclaimed. In no event shall the copyright holders or contributors be liable for any direct, indirect, incidental, special, exemplary, or consequential damages (including, but not limited to, procurement of substitute goods or services; loss of use, data, or profits; or business interruption) however caused and on any theory of liability, whether in contract, strict liability, or tort (including negligence or otherwise) arising in any way out of the use of this software, even if advised of the possibility of such damage.

---

-- Copyright (c) 2014-6, The Science and Technology Facilities Council (STFC)
  -- All rights reserved.

Redistribution and use in source and binary forms, with or without
modification, are permitted provided that the following conditions are met:

*  Redistributions of source code must retain the above copyright
   notice, this list of conditions and the following disclaimer.
*  Redistributions in binary form must reproduce the above copyright
   notice, this list of conditions and the following disclaimer in the
   documentation and/or other materials provided with the distribution.
*  Neither the name of the STFC nor the names of its contributors may be
   used to endorse or promote products derived from this software without
   specific prior written permission.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS" AND
ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE IMPLIED
WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE
DISCLAIMED. IN NO EVENT SHALL STFC BE LIABLE FOR ANY DIRECT, INDIRECT,
INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT
LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES; LOSS OF USE, DATA, OR
PROFITS; OR BUSINESS INTERRUPTION) HOWEVER CAUSED AND ON ANY THEORY OF
LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY, OR TORT (INCLUDING NEGLIGENCE
OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE OF THIS SOFTWARE, EVEN IF
ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.


Copyright (c) 1992-2022 The University of Tennessee and The University
                        of Tennessee Research Foundation.  All rights
                        reserved.
Copyright (c) 2000-2022 The University of California Berkeley. All
                        rights reserved.
Copyright (c) 2006-2022 The University of Colorado Denver.  All rights
                        reserved.

$COPYRIGHT$

Additional copyrights may follow

$HEADER$

Redistribution and use in source and binary forms, with or without
modification, are permitted provided that the following conditions are
met:

- Redistributions of source code must retain the above copyright
  notice, this list of conditions and the following disclaimer.

- Redistributions in binary form must reproduce the above copyright
  notice, this list of conditions and the following disclaimer listed
  in this license in the documentation and/or other materials
  provided with the distribution.

- Neither the name of the copyright holders nor the names of its
  contributors may be used to endorse or promote products derived from
  this software without specific prior written permission.

The copyright holders provide no reassurances that the source code
provided does not infringe any patent, copyright, or any other
intellectual property rights of third parties.  The copyright holders
disclaim any liability to any recipient for claims brought against
recipient by any third party for infringement of that parties
intellectual property rights.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS
"AS IS" AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT
LIMITED TO, THE IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR
A PARTICULAR PURPOSE ARE DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT
OWNER OR CONTRIBUTORS BE LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL,
SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT
LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES; LOSS OF USE,
DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER CAUSED AND ON ANY
THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY, OR TORT
(INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE
OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.

---

Copyright (c) 2012-, King Abdullah University of Science and Technology
All rights reserved.

Redistribution and use in source and binary forms, with or without
modification, are permitted provided that the following conditions are met:

* Redistributions of source code must retain the above copyright notice, this
  list of conditions and the following disclaimer.

* Redistributions in binary form must reproduce the above copyright notice,
  this list of conditions and the following disclaimer in the documentation
  and/or other materials provided with the distribution.

* Neither the name of the copyright holder nor the names of its
  contributors may be used to endorse or promote products derived from
  this software without specific prior written permission.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS"
AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE
IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE
DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT HOLDER OR CONTRIBUTORS BE LIABLE
FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL
DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR
SERVICES; LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER
CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY,
OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE
OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.

---

Copyright (c) 2009-2014 Eric Fiselier (LLVM).

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in
all copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN
THE SOFTWARE.

## AOTriton 0.12b MIT notice

PyTorch 2.13.0 pins AOTriton commit `269036897bcee4292f4e928767df1e3dd0e3c8bd`.
The wheel includes its compiled `.aks2` device kernel images.

Copyright (C) 2024-2025 Advanced Micro Devices, Inc.

Permission is hereby granted, free of charge, to any person obtaining
a copy of this software and associated documentation files
(the "Software"), to deal in the Software without restriction,
including without limitation the rights to use, copy, modify, merge,
publish, distribute, sublicense, and/or sell copies of the Software,
and to permit persons to whom the Software is furnished to do so,
subject to the following conditions:

The above copyright notice and this permission notice shall be
included in all copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND,
EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF
MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT.
IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY
CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT,
TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE
SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.

## OpenSSL 3 Apache-2.0 notice

From `LICENSE.txt` of `openssl/openssl`, tag `openssl-3.0.2`
(<https://raw.githubusercontent.com/openssl/openssl/openssl-3.0.2/LICENSE.txt>). The file is
byte-identical at tags `openssl-3.0.19` and `openssl-3.5.4`. It covers `libcrypto-3` and
`libssl-3` in the Windows and Linux engines and the OpenSSL 3 build statically linked into
`libpython3.11.dylib` on macOS.

```text

                                 Apache License
                           Version 2.0, January 2004
                        https://www.apache.org/licenses/

   TERMS AND CONDITIONS FOR USE, REPRODUCTION, AND DISTRIBUTION

   1. Definitions.

      "License" shall mean the terms and conditions for use, reproduction,
      and distribution as defined by Sections 1 through 9 of this document.

      "Licensor" shall mean the copyright owner or entity authorized by
      the copyright owner that is granting the License.

      "Legal Entity" shall mean the union of the acting entity and all
      other entities that control, are controlled by, or are under common
      control with that entity. For the purposes of this definition,
      "control" means (i) the power, direct or indirect, to cause the
      direction or management of such entity, whether by contract or
      otherwise, or (ii) ownership of fifty percent (50%) or more of the
      outstanding shares, or (iii) beneficial ownership of such entity.

      "You" (or "Your") shall mean an individual or Legal Entity
      exercising permissions granted by this License.

      "Source" form shall mean the preferred form for making modifications,
      including but not limited to software source code, documentation
      source, and configuration files.

      "Object" form shall mean any form resulting from mechanical
      transformation or translation of a Source form, including but
      not limited to compiled object code, generated documentation,
      and conversions to other media types.

      "Work" shall mean the work of authorship, whether in Source or
      Object form, made available under the License, as indicated by a
      copyright notice that is included in or attached to the work
      (an example is provided in the Appendix below).

      "Derivative Works" shall mean any work, whether in Source or Object
      form, that is based on (or derived from) the Work and for which the
      editorial revisions, annotations, elaborations, or other modifications
      represent, as a whole, an original work of authorship. For the purposes
      of this License, Derivative Works shall not include works that remain
      separable from, or merely link (or bind by name) to the interfaces of,
      the Work and Derivative Works thereof.

      "Contribution" shall mean any work of authorship, including
      the original version of the Work and any modifications or additions
      to that Work or Derivative Works thereof, that is intentionally
      submitted to Licensor for inclusion in the Work by the copyright owner
      or by an individual or Legal Entity authorized to submit on behalf of
      the copyright owner. For the purposes of this definition, "submitted"
      means any form of electronic, verbal, or written communication sent
      to the Licensor or its representatives, including but not limited to
      communication on electronic mailing lists, source code control systems,
      and issue tracking systems that are managed by, or on behalf of, the
      Licensor for the purpose of discussing and improving the Work, but
      excluding communication that is conspicuously marked or otherwise
      designated in writing by the copyright owner as "Not a Contribution."

      "Contributor" shall mean Licensor and any individual or Legal Entity
      on behalf of whom a Contribution has been received by Licensor and
      subsequently incorporated within the Work.

   2. Grant of Copyright License. Subject to the terms and conditions of
      this License, each Contributor hereby grants to You a perpetual,
      worldwide, non-exclusive, no-charge, royalty-free, irrevocable
      copyright license to reproduce, prepare Derivative Works of,
      publicly display, publicly perform, sublicense, and distribute the
      Work and such Derivative Works in Source or Object form.

   3. Grant of Patent License. Subject to the terms and conditions of
      this License, each Contributor hereby grants to You a perpetual,
      worldwide, non-exclusive, no-charge, royalty-free, irrevocable
      (except as stated in this section) patent license to make, have made,
      use, offer to sell, sell, import, and otherwise transfer the Work,
      where such license applies only to those patent claims licensable
      by such Contributor that are necessarily infringed by their
      Contribution(s) alone or by combination of their Contribution(s)
      with the Work to which such Contribution(s) was submitted. If You
      institute patent litigation against any entity (including a
      cross-claim or counterclaim in a lawsuit) alleging that the Work
      or a Contribution incorporated within the Work constitutes direct
      or contributory patent infringement, then any patent licenses
      granted to You under this License for that Work shall terminate
      as of the date such litigation is filed.

   4. Redistribution. You may reproduce and distribute copies of the
      Work or Derivative Works thereof in any medium, with or without
      modifications, and in Source or Object form, provided that You
      meet the following conditions:

      (a) You must give any other recipients of the Work or
          Derivative Works a copy of this License; and

      (b) You must cause any modified files to carry prominent notices
          stating that You changed the files; and

      (c) You must retain, in the Source form of any Derivative Works
          that You distribute, all copyright, patent, trademark, and
          attribution notices from the Source form of the Work,
          excluding those notices that do not pertain to any part of
          the Derivative Works; and

      (d) If the Work includes a "NOTICE" text file as part of its
          distribution, then any Derivative Works that You distribute must
          include a readable copy of the attribution notices contained
          within such NOTICE file, excluding those notices that do not
          pertain to any part of the Derivative Works, in at least one
          of the following places: within a NOTICE text file distributed
          as part of the Derivative Works; within the Source form or
          documentation, if provided along with the Derivative Works; or,
          within a display generated by the Derivative Works, if and
          wherever such third-party notices normally appear. The contents
          of the NOTICE file are for informational purposes only and
          do not modify the License. You may add Your own attribution
          notices within Derivative Works that You distribute, alongside
          or as an addendum to the NOTICE text from the Work, provided
          that such additional attribution notices cannot be construed
          as modifying the License.

      You may add Your own copyright statement to Your modifications and
      may provide additional or different license terms and conditions
      for use, reproduction, or distribution of Your modifications, or
      for any such Derivative Works as a whole, provided Your use,
      reproduction, and distribution of the Work otherwise complies with
      the conditions stated in this License.

   5. Submission of Contributions. Unless You explicitly state otherwise,
      any Contribution intentionally submitted for inclusion in the Work
      by You to the Licensor shall be under the terms and conditions of
      this License, without any additional terms or conditions.
      Notwithstanding the above, nothing herein shall supersede or modify
      the terms of any separate license agreement you may have executed
      with Licensor regarding such Contributions.

   6. Trademarks. This License does not grant permission to use the trade
      names, trademarks, service marks, or product names of the Licensor,
      except as required for reasonable and customary use in describing the
      origin of the Work and reproducing the content of the NOTICE file.

   7. Disclaimer of Warranty. Unless required by applicable law or
      agreed to in writing, Licensor provides the Work (and each
      Contributor provides its Contributions) on an "AS IS" BASIS,
      WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or
      implied, including, without limitation, any warranties or conditions
      of TITLE, NON-INFRINGEMENT, MERCHANTABILITY, or FITNESS FOR A
      PARTICULAR PURPOSE. You are solely responsible for determining the
      appropriateness of using or redistributing the Work and assume any
      risks associated with Your exercise of permissions under this License.

   8. Limitation of Liability. In no event and under no legal theory,
      whether in tort (including negligence), contract, or otherwise,
      unless required by applicable law (such as deliberate and grossly
      negligent acts) or agreed to in writing, shall any Contributor be
      liable to You for damages, including any direct, indirect, special,
      incidental, or consequential damages of any character arising as a
      result of this License or out of the use or inability to use the
      Work (including but not limited to damages for loss of goodwill,
      work stoppage, computer failure or malfunction, or any and all
      other commercial damages or losses), even if such Contributor
      has been advised of the possibility of such damages.

   9. Accepting Warranty or Additional Liability. While redistributing
      the Work or Derivative Works thereof, You may choose to offer,
      and charge a fee for, acceptance of support, warranty, indemnity,
      or other liability obligations and/or rights consistent with this
      License. However, in accepting such obligations, You may act only
      on Your own behalf and on Your sole responsibility, not on behalf
      of any other Contributor, and only if You agree to indemnify,
      defend, and hold each Contributor harmless for any liability
      incurred by, or claims asserted against, such Contributor by reason
      of your accepting any such warranty or additional liability.

   END OF TERMS AND CONDITIONS
```

## Khronos Vulkan Loader Apache-2.0 notice

From `LICENSE.txt` of `KhronosGroup/Vulkan-Loader`, tag `v1.3.204`, the version in Ubuntu 22.04
(<https://raw.githubusercontent.com/KhronosGroup/Vulkan-Loader/v1.3.204/LICENSE.txt>). The file is
byte-identical at tag `v1.3.275`. It covers `libvulkan.so.1` in the Linux engine.

```text
The majority of files in this project use the Apache 2.0 License.
There are a few exceptions and their license can be found in the source.
Any license deviations from Apache 2.0 are "more permissive" licenses.

===========================================================================================

                                 Apache License
                           Version 2.0, January 2004
                        http://www.apache.org/licenses/

   TERMS AND CONDITIONS FOR USE, REPRODUCTION, AND DISTRIBUTION

   1. Definitions.

      "License" shall mean the terms and conditions for use, reproduction,
      and distribution as defined by Sections 1 through 9 of this document.

      "Licensor" shall mean the copyright owner or entity authorized by
      the copyright owner that is granting the License.

      "Legal Entity" shall mean the union of the acting entity and all
      other entities that control, are controlled by, or are under common
      control with that entity. For the purposes of this definition,
      "control" means (i) the power, direct or indirect, to cause the
      direction or management of such entity, whether by contract or
      otherwise, or (ii) ownership of fifty percent (50%) or more of the
      outstanding shares, or (iii) beneficial ownership of such entity.

      "You" (or "Your") shall mean an individual or Legal Entity
      exercising permissions granted by this License.

      "Source" form shall mean the preferred form for making modifications,
      including but not limited to software source code, documentation
      source, and configuration files.

      "Object" form shall mean any form resulting from mechanical
      transformation or translation of a Source form, including but
      not limited to compiled object code, generated documentation,
      and conversions to other media types.

      "Work" shall mean the work of authorship, whether in Source or
      Object form, made available under the License, as indicated by a
      copyright notice that is included in or attached to the work
      (an example is provided in the Appendix below).

      "Derivative Works" shall mean any work, whether in Source or Object
      form, that is based on (or derived from) the Work and for which the
      editorial revisions, annotations, elaborations, or other modifications
      represent, as a whole, an original work of authorship. For the purposes
      of this License, Derivative Works shall not include works that remain
      separable from, or merely link (or bind by name) to the interfaces of,
      the Work and Derivative Works thereof.

      "Contribution" shall mean any work of authorship, including
      the original version of the Work and any modifications or additions
      to that Work or Derivative Works thereof, that is intentionally
      submitted to Licensor for inclusion in the Work by the copyright owner
      or by an individual or Legal Entity authorized to submit on behalf of
      the copyright owner. For the purposes of this definition, "submitted"
      means any form of electronic, verbal, or written communication sent
      to the Licensor or its representatives, including but not limited to
      communication on electronic mailing lists, source code control systems,
      and issue tracking systems that are managed by, or on behalf of, the
      Licensor for the purpose of discussing and improving the Work, but
      excluding communication that is conspicuously marked or otherwise
      designated in writing by the copyright owner as "Not a Contribution."

      "Contributor" shall mean Licensor and any individual or Legal Entity
      on behalf of whom a Contribution has been received by Licensor and
      subsequently incorporated within the Work.

   2. Grant of Copyright License. Subject to the terms and conditions of
      this License, each Contributor hereby grants to You a perpetual,
      worldwide, non-exclusive, no-charge, royalty-free, irrevocable
      copyright license to reproduce, prepare Derivative Works of,
      publicly display, publicly perform, sublicense, and distribute the
      Work and such Derivative Works in Source or Object form.

   3. Grant of Patent License. Subject to the terms and conditions of
      this License, each Contributor hereby grants to You a perpetual,
      worldwide, non-exclusive, no-charge, royalty-free, irrevocable
      (except as stated in this section) patent license to make, have made,
      use, offer to sell, sell, import, and otherwise transfer the Work,
      where such license applies only to those patent claims licensable
      by such Contributor that are necessarily infringed by their
      Contribution(s) alone or by combination of their Contribution(s)
      with the Work to which such Contribution(s) was submitted. If You
      institute patent litigation against any entity (including a
      cross-claim or counterclaim in a lawsuit) alleging that the Work
      or a Contribution incorporated within the Work constitutes direct
      or contributory patent infringement, then any patent licenses
      granted to You under this License for that Work shall terminate
      as of the date such litigation is filed.

   4. Redistribution. You may reproduce and distribute copies of the
      Work or Derivative Works thereof in any medium, with or without
      modifications, and in Source or Object form, provided that You
      meet the following conditions:

      (a) You must give any other recipients of the Work or
          Derivative Works a copy of this License; and

      (b) You must cause any modified files to carry prominent notices
          stating that You changed the files; and

      (c) You must retain, in the Source form of any Derivative Works
          that You distribute, all copyright, patent, trademark, and
          attribution notices from the Source form of the Work,
          excluding those notices that do not pertain to any part of
          the Derivative Works; and

      (d) If the Work includes a "NOTICE" text file as part of its
          distribution, then any Derivative Works that You distribute must
          include a readable copy of the attribution notices contained
          within such NOTICE file, excluding those notices that do not
          pertain to any part of the Derivative Works, in at least one
          of the following places: within a NOTICE text file distributed
          as part of the Derivative Works; within the Source form or
          documentation, if provided along with the Derivative Works; or,
          within a display generated by the Derivative Works, if and
          wherever such third-party notices normally appear. The contents
          of the NOTICE file are for informational purposes only and
          do not modify the License. You may add Your own attribution
          notices within Derivative Works that You distribute, alongside
          or as an addendum to the NOTICE text from the Work, provided
          that such additional attribution notices cannot be construed
          as modifying the License.

      You may add Your own copyright statement to Your modifications and
      may provide additional or different license terms and conditions
      for use, reproduction, or distribution of Your modifications, or
      for any such Derivative Works as a whole, provided Your use,
      reproduction, and distribution of the Work otherwise complies with
      the conditions stated in this License.

   5. Submission of Contributions. Unless You explicitly state otherwise,
      any Contribution intentionally submitted for inclusion in the Work
      by You to the Licensor shall be under the terms and conditions of
      this License, without any additional terms or conditions.
      Notwithstanding the above, nothing herein shall supersede or modify
      the terms of any separate license agreement you may have executed
      with Licensor regarding such Contributions.

   6. Trademarks. This License does not grant permission to use the trade
      names, trademarks, service marks, or product names of the Licensor,
      except as required for reasonable and customary use in describing the
      origin of the Work and reproducing the content of the NOTICE file.

   7. Disclaimer of Warranty. Unless required by applicable law or
      agreed to in writing, Licensor provides the Work (and each
      Contributor provides its Contributions) on an "AS IS" BASIS,
      WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or
      implied, including, without limitation, any warranties or conditions
      of TITLE, NON-INFRINGEMENT, MERCHANTABILITY, or FITNESS FOR A
      PARTICULAR PURPOSE. You are solely responsible for determining the
      appropriateness of using or redistributing the Work and assume any
      risks associated with Your exercise of permissions under this License.

   8. Limitation of Liability. In no event and under no legal theory,
      whether in tort (including negligence), contract, or otherwise,
      unless required by applicable law (such as deliberate and grossly
      negligent acts) or agreed to in writing, shall any Contributor be
      liable to You for damages, including any direct, indirect, special,
      incidental, or consequential damages of any character arising as a
      result of this License or out of the use or inability to use the
      Work (including but not limited to damages for loss of goodwill,
      work stoppage, computer failure or malfunction, or any and all
      other commercial damages or losses), even if such Contributor
      has been advised of the possibility of such damages.

   9. Accepting Warranty or Additional Liability. While redistributing
      the Work or Derivative Works thereof, You may choose to offer,
      and charge a fee for, acceptance of support, warranty, indemnity,
      or other liability obligations and/or rights consistent with this
      License. However, in accepting such obligations, You may act only
      on Your own behalf and on Your sole responsibility, not on behalf
      of any other Contributor, and only if You agree to indemnify,
      defend, and hold each Contributor harmless for any liability
      incurred by, or claims asserted against, such Contributor by reason
      of your accepting any such warranty or additional liability.

   END OF TERMS AND CONDITIONS

   APPENDIX: How to apply the Apache License to your work.

      To apply the Apache License to your work, attach the following
      boilerplate notice, with the fields enclosed by brackets "[]"
      replaced with your own identifying information. (Don't include
      the brackets!)  The text should be enclosed in the appropriate
      comment syntax for the file format. We also recommend that a
      file or class name and description of purpose be included on the
      same "printed page" as the copyright notice for easier
      identification within third-party archives.

   Copyright [yyyy] [name of copyright owner]

   Licensed under the Apache License, Version 2.0 (the "License");
   you may not use this file except in compliance with the License.
   You may obtain a copy of the License at

       http://www.apache.org/licenses/LICENSE-2.0

   Unless required by applicable law or agreed to in writing, software
   distributed under the License is distributed on an "AS IS" BASIS,
   WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
   See the License for the specific language governing permissions and
   limitations under the License.
```

## GCC Runtime Library Exception 3.1 notice

From `COPYING.RUNTIME` of the GCC source tree, tag `releases/gcc-12.3.0`
(<https://raw.githubusercontent.com/gcc-mirror/gcc/releases/gcc-12.3.0/COPYING.RUNTIME>). The file is
byte-identical at `releases/gcc-11.4.0` and `releases/gcc-13.2.0`. It covers the GCC runtime
libraries in the Linux and macOS engines (`libgcc_s`, `libstdc++`, `libgomp`, `libgfortran`,
`libatomic`). The GNU General Public License version 3 it refers to is at
<https://www.gnu.org/licenses/gpl-3.0.txt>.

```text
GCC RUNTIME LIBRARY EXCEPTION

Version 3.1, 31 March 2009

Copyright (C) 2009 Free Software Foundation, Inc. <http://fsf.org/>

Everyone is permitted to copy and distribute verbatim copies of this
license document, but changing it is not allowed.

This GCC Runtime Library Exception ("Exception") is an additional
permission under section 7 of the GNU General Public License, version
3 ("GPLv3"). It applies to a given file (the "Runtime Library") that
bears a notice placed by the copyright holder of the file stating that
the file is governed by GPLv3 along with this Exception.

When you use GCC to compile a program, GCC may combine portions of
certain GCC header files and runtime libraries with the compiled
program. The purpose of this Exception is to allow compilation of
non-GPL (including proprietary) programs to use, in this way, the
header files and runtime libraries covered by this Exception.

0. Definitions.

A file is an "Independent Module" if it either requires the Runtime
Library for execution after a Compilation Process, or makes use of an
interface provided by the Runtime Library, but is not otherwise based
on the Runtime Library.

"GCC" means a version of the GNU Compiler Collection, with or without
modifications, governed by version 3 (or a specified later version) of
the GNU General Public License (GPL) with the option of using any
subsequent versions published by the FSF.

"GPL-compatible Software" is software whose conditions of propagation,
modification and use would permit combination with GCC in accord with
the license of GCC.

"Target Code" refers to output from any compiler for a real or virtual
target processor architecture, in executable form or suitable for
input to an assembler, loader, linker and/or execution
phase. Notwithstanding that, Target Code does not include data in any
format that is used as a compiler intermediate representation, or used
for producing a compiler intermediate representation.

The "Compilation Process" transforms code entirely represented in
non-intermediate languages designed for human-written code, and/or in
Java Virtual Machine byte code, into Target Code. Thus, for example,
use of source code generators and preprocessors need not be considered
part of the Compilation Process, since the Compilation Process can be
understood as starting with the output of the generators or
preprocessors.

A Compilation Process is "Eligible" if it is done using GCC, alone or
with other GPL-compatible software, or if it is done without using any
work based on GCC. For example, using non-GPL-compatible Software to
optimize any GCC intermediate representations would not qualify as an
Eligible Compilation Process.

1. Grant of Additional Permission.

You have permission to propagate a work of Target Code formed by
combining the Runtime Library with Independent Modules, even if such
propagation would otherwise violate the terms of GPLv3, provided that
all Target Code was generated by Eligible Compilation Processes. You
may then convey such a combination under terms of your choice,
consistent with the licensing of the Independent Modules.

2. No Weakening of GCC Copyleft.

The availability of this Exception does not imply any general
presumption that third-party software is unaffected by the copyleft
requirements of the license of GCC.
```

## Microsoft Visual C++ runtime redistribution notice

The Windows engine ships unmodified Microsoft Visual C++ runtime DLLs (`vcruntime140*.dll`,
`msvcp140*.dll`, `vcomp140.dll`, `concrt140.dll`), Copyright (c) Microsoft Corporation. Microsoft
grants the right to redistribute them in the "Distributable List" (`REDIST.txt`) of Visual Studio
2022, published at <https://learn.microsoft.com/en-us/visualstudio/releases/2022/redistribution>.
Two sentences of that list, quoted verbatim:

```text
If you have a validly licensed copy of such software, you may copy and distribute with your program the unmodified form of the files listed below, subject to the License Terms for the software.
```

```text
Subject to the License Terms for the software, you may copy and distribute with your program any of the files within the following folder and its subfolders except as noted below. You may not modify these files.
```

The Microsoft Software License Terms for Visual Studio are published by Microsoft at
<https://visualstudio.microsoft.com/license-terms/> and are not reproduced here. Section 4
("Distributable Code") of the Visual Studio 2022 terms
(<https://visualstudio.microsoft.com/license-terms/vs2022-ga-community/>) requires, quoted
verbatim:

```text
Distribution Requirements. For any Distributable Code you distribute, you must: add significant primary functionality to it in your applications; and require distributors and external end users to agree to terms that protect the Distributable Code at least as much as this agreement.
```

LocalSR's section 7 additional permission (`LICENSE-EXCEPTIONS`) names these libraries: "the
Microsoft Visual C++ runtime libraries (vcruntime140, msvcp140, vcomp140, concrt140) as
distributed by Microsoft". So they may be conveyed with LocalSR's AGPL code, are not part of its
Corresponding Source, and stay under Microsoft's terms.

**Terms for the Visual C++ runtime files.** By installing or using LocalSR, and as a condition
of redistributing it, you agree to the following terms for these Microsoft files, and for the
parts of Microsoft's Visual C++ runtime libraries that Microsoft's compiler links into the
Windows programs and libraries LocalSR includes, which protect them as Microsoft's terms do.
They apply only to those Microsoft files and parts, not to LocalSR's own code, which stays
under the GNU AGPL. The Windows installers show these terms as their licence page
(`LICENSE-WINDOWS.txt`, installed beside `LocalSR.exe` and included in the Windows portable zips):

- The files are licensed, not sold, and Microsoft and its suppliers keep all rights not
  expressly granted. You may use them only as part of LocalSR.
- You may not reverse engineer, decompile or disassemble them, or otherwise attempt to derive
  their source code, except where applicable law permits it despite this limitation.
- You may not modify them, remove or change Microsoft's notices in them, or share, publish,
  rent, lease or distribute them separately or as a stand-alone offering. Anyone who
  redistributes LocalSR must pass these terms on.
- You may not use Microsoft's names or trademarks in a way that suggests LocalSR comes from or
  is endorsed by Microsoft.
- The files are provided "as is". Microsoft gives no express warranties, guarantees or
  conditions, and provides no support for them. To the extent permitted under your local laws,
  Microsoft excludes the implied warranties of merchantability, fitness for a particular
  purpose and non-infringement, and you can recover from Microsoft and its suppliers only
  direct damages up to U.S. $5.00.

## Desktop frontend runtime notices

The desktop UI bundle (`desktop/dist`, built from `desktop/package.json` `dependencies` and the
non-dev packages in `desktop/package-lock.json`) uses `@tauri-apps/api` `2.13.0` (`Apache-2.0 OR MIT`)
and `svelte` `5.60.0` (`MIT`), together with Svelte's locked non-dev JavaScript packages (`clsx` `2.1.1`,
`esm-env` `1.2.2`, `@jridgewell/gen-mapping` `0.3.13`, `@jridgewell/remapping` `2.3.5`,
`@jridgewell/resolve-uri` `3.1.2`, `@jridgewell/sourcemap-codec` `1.6.0`,
`@jridgewell/trace-mapping` `0.3.31`, `@sveltejs/acorn-typescript` `1.0.13`, `@types/estree` `1.0.9`,
`acorn` `8.18.0`, `aria-query` `5.3.1`, `axobject-query` `4.1.0`, `devalue` `6.0.4`, `esrap` `2.4.2`,
`is-reference` `3.0.3`, `locate-character` `3.0.0`, `magic-string` `0.30.21`, and
`zimmerframe` `1.1.4`). Their upstream copyright and permission notices are reproduced
below (for packages whose npm tarballs omit a standalone `LICENSE` file, the notice comes
from the locked upstream release commit or `package.json` metadata; for the Apache-2.0
option on `@tauri-apps/api` `2.13.0` and for `aria-query` `5.3.1` and `axobject-query` `4.1.0`,
Copyright (c) 2021 A11yance, `Apache-2.0`, see the verbatim Apache License, Version 2.0 text
reproduced in "BoringSSL Apache-2.0 notice" above).

### `svelte` `5.60.0` (MIT)

```text
Copyright (c) 2016-2026 [Svelte Contributors](https://github.com/sveltejs/svelte/graphs/contributors)

Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated documentation files (the "Software"), to deal in the Software without restriction, including without limitation the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and to permit persons to whom the Software is furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.
```

### `@tauri-apps/api` `2.13.0` (Apache-2.0 OR MIT)

```text
MIT License

Copyright (c) 2017 - Present Tauri Apps Contributors

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

### `clsx` `2.1.1` (MIT)

Upstream `license` file at commit `925494cf31bcd97d3337aacd34e659e80cae7fe2`
(<https://github.com/lukeed/clsx/blob/925494cf31bcd97d3337aacd34e659e80cae7fe2/license>; omitted
from the published npm tarball via `package.json` `"files"`):

```text
MIT License

Copyright (c) Luke Edwards <luke.edwards05@gmail.com> (lukeed.com)

Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated documentation files (the "Software"), to deal in the Software without restriction, including without limitation the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and to permit persons to whom the Software is furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.
```

### `esm-env` `1.2.2` (MIT)

```text
Copyright 2022 Benjamin McCann

Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated documentation files (the “Software”), to deal in the Software without restriction, including without limitation the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and to permit persons to whom the Software is furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED “AS IS”, WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.
```

### `@jridgewell/gen-mapping` `0.3.13`, `@jridgewell/remapping` `2.3.5`, `@jridgewell/sourcemap-codec` `1.6.0`, and `@jridgewell/trace-mapping` `0.3.31` (MIT)

```text
Copyright 2024 Justin Ridgewell <justin@ridgewell.name>

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in
all copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

### `@jridgewell/resolve-uri` `3.1.2` (MIT)

```text
Copyright 2019 Justin Ridgewell <jridgewell@google.com>

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in
all copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

### `@sveltejs/acorn-typescript` `1.0.13` (MIT)

```text
MIT License

Copyright (c) 2022 Tyreal Hu
Copyright (c) 2025 The Svelte Team

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

### `@types/estree` `1.0.9` (MIT)

```text
MIT License

    Copyright (c) Microsoft Corporation.

    Permission is hereby granted, free of charge, to any person obtaining a copy
    of this software and associated documentation files (the "Software"), to deal
    in the Software without restriction, including without limitation the rights
    to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
    copies of the Software, and to permit persons to whom the Software is
    furnished to do so, subject to the following conditions:

    The above copyright notice and this permission notice shall be included in all
    copies or substantial portions of the Software.

    THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
    IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
    FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
    AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
    LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
    OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
    SOFTWARE
```

### `acorn` `8.18.0` (MIT)

```text
MIT License

Copyright (C) 2012-2022 by various contributors (see AUTHORS)

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in
all copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN
THE SOFTWARE.
```

### `devalue` `6.0.4` (MIT)

```text
Copyright (c) 2018-19 [these people](https://github.com/rich-harris/devalue/graphs/contributors)

Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated documentation files (the "Software"), to deal in the Software without restriction, including without limitation the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and to permit persons to whom the Software is furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.
```

### `esrap` `2.4.2` (MIT)

```text
Copyright (c) 2023-2025 [these people](https://github.com/sveltejs/esrap/graphs/contributors)

Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated documentation files (the "Software"), to deal in the Software without restriction, including without limitation the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and to permit persons to whom the Software is furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.
```

### `magic-string` `0.30.21` (MIT)

```text
Copyright 2018 Rich Harris

Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated documentation files (the "Software"), to deal in the Software without restriction, including without limitation the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and to permit persons to whom the Software is furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.
```

### `zimmerframe` `1.1.4` (MIT)

```text
MIT License

Copyright (c) 2023 [these people](https://github.com/Rich-Harris/zimmerframe/graphs/contributors)

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

### `is-reference` `3.0.3` (MIT)

Upstream commit `8bb053129bfabe2f6a7d7ed050159d67ebe82829`
(<https://github.com/Rich-Harris/is-reference/tree/8bb053129bfabe2f6a7d7ed050159d67ebe82829>;
`package.json` declares `"author": "Rich Harris"` and `"license": "MIT"`, `README.md` declares
`## License: MIT`, and no separate `LICENSE` file is present in the upstream repository):

```text
MIT License

Copyright (c) 2016-2024 Rich Harris

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

### `locate-character` `3.0.0` (MIT)

Upstream commit `4f08a59ec248121f7002abd02ee7b94e8eda06bc`
(<https://github.com/Rich-Harris/locate-character/tree/4f08a59ec248121f7002abd02ee7b94e8eda06bc>,
`package.json` repository `git+https://gitlab.com/Rich-Harris/locate-character.git`; declares
`"author": "Rich Harris"` and `"license": "MIT"`, `README.md` declares `## License: MIT`, and no
separate `LICENSE` file is present in the upstream repository):

```text
MIT License

Copyright (c) 2016-2023 Rich Harris

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

### `aria-query` `5.3.1` and `axobject-query` `4.1.0` (Apache-2.0)

Copyright (c) 2021 A11yance (<https://github.com/A11yance/aria-query>,
<https://github.com/A11yance/axobject-query>), licensed under the Apache License, Version 2.0
(verbatim Apache-2.0 license text reproduced in "BoringSSL Apache-2.0 notice" above).
