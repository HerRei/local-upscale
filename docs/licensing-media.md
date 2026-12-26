# Media formats and licensing

LocalSR prefers staying clear of patent and copyleft conflicts over supporting
every video format out of the box. This page describes what each download
contains, what users can add themselves, and what a release must publish.

## What LocalSR distributes

Every LocalSR binary contains only media code for **royalty-free or
patent-expired formats**, built from LGPL-2.1-or-later or permissively licensed
sources. The single source of truth is
[`packaging/ffmpeg/codec-policy.json`](../packaging/ffmpeg/codec-policy.json).

| Area | Included | Deliberately not included |
| --- | --- | --- |
| Video decoders | AV1 (dav1d), VP8, VP9, Theora, MPEG-1, MPEG-2, Motion JPEG, FFV1, raw, PNG | H.264, HEVC, VC-1/WMV, MPEG-4 Part 2 (DivX/Xvid), H.263, ProRes, DNxHD, VVC |
| Video encoders | AV1 (SVT-AV1), VP9 (libvpx), FFV1 (lossless) | x264, x265, OpenH264, any H.264/HEVC encoder |
| Audio decoders | Opus, Vorbis, FLAC, ALAC, MP3, MP2, AC-3, PCM, IMA/MS ADPCM | AAC, WMA, AMR, E-AC-3, DTS, TrueHD |
| Audio encoders | Opus, FLAC, PCM | AAC |
| Subtitles | SubRip, ASS/SSA, WebVTT, MP4 timed text | — |
| Containers | MP4/MOV, MKV/WebM, AVI, MPEG-PS/TS, Ogg, WAV, FLAC, MP3, ASF (container only) | — |

FFmpeg 8.1.2's `proresenc_kostya.c` and `dnxhdenc.c` are LGPL-2.1-or-later
and neither appears in FFmpeg's GPL list. The bundle also requires a
royalty-free or patent-expired format. Apple identifies FFmpeg ProRes as an
unauthorized implementation, and Avid states that its VC-3 patent licensing
applies to FFmpeg. The bundled allowlist excludes both codecs. The ProRes
422 HQ export uses macOS AVFoundation or the user's own FFmpeg process.
[FFmpeg 8.1.2 source](https://ffmpeg.org/releases/ffmpeg-8.1.2.tar.xz),
[Apple ProRes Authorized Products](https://support.apple.com/en-us/118584),
[Avid DNx FAQ](https://developer.avid.com/dnx/faq.html)

Audio that the output container accepts is **copied unchanged** (for example
Opus, FLAC, MP3 or AC-3 into MP4). Other decodable audio is converted to Opus, or
to 16-bit PCM in MOV, which holds neither Opus nor FLAC. A track LocalSR cannot
decode, such as AAC, is copied from its codec parameters without a decoder, as is
the H.264, HEVC or ProRes video of a macOS export when its sound is added; where
the container refuses such a track, it is omitted with a warning unless the system
codecs or a user-installed FFmpeg convert it. A stopped export cuts such a track
at the packet in which the kept video ends, so up to one packet of sound (about
21 ms of AAC) can follow the last frame.

The FFmpeg libraries are built by
[`packaging/ffmpeg/build_lgpl_media.py`](../packaging/ffmpeg/build_lgpl_media.py)
with `--disable-everything --disable-autodetect` and an explicit allowlist,
without `--enable-gpl`, `--enable-nonfree` or `--enable-version3`, as replaceable
shared libraries. OpenCV is built without FFmpeg and with only PNG enabled in
`imgcodecs` (using OpenCV's bundled `libpng` and `zlib`). Linux AppImages keep only the
GStreamer plugins in `LINUX_GSTREAMER_PLUGIN_ALLOWLIST`.

## System codecs on macOS

macOS ships H.264, HEVC and AAC codecs under Apple's licences, behind
AVFoundation. LocalSR uses them through `localsr-media`, a small helper built
from [`packaging/macos/media-helper/main.swift`](../packaging/macos/media-helper/main.swift)
that links only Apple frameworks (AVFoundation, CoreMedia, CoreVideo,
VideoToolbox). A video job reads the frames it decodes as they arrive, with
only the soundtrack and the first frame kept in a lossless FFV1/FLAC file;
playback copies use the same lossless FFV1/FLAC intermediate as the FFmpeg
route. It encodes exports with VideoToolbox, exchanging raw frames with the
worker over pipes. LocalSR's binaries still contain no code for these
formats, and the helper adds no third-party code to the package. It writes
H.264/HEVC into MP4 or MOV and Apple ProRes 422 into MOV; MKV output and formats macOS cannot read (WMV,
DivX, FLV, H.263) still go through a user-installed FFmpeg. Windows has
equivalent codecs in Media Foundation, reached by the Windows helper below.

HEIC and HEIF photos carry HEVC too. On macOS the worker hands them, and JPEG
XL, to ImageIO through `/usr/bin/sips`, which writes a temporary TIFF that
Pillow reads; LocalSR ships no HEIF or HEVC decoder (no libheif, libde265 or
x265), so these formats are offered on macOS only. HEIC output works the same way
in reverse: LocalSR writes a lossless TIFF and `/usr/bin/sips` encodes it with the system
HEIC encoder, so LocalSR ships no HEVC encoder for photos either. The other still formats
need no patent licence and use decoders already in the package: AVIF (AV1,
royalty-free under the Alliance for Open Media patent licence) and JPEG 2000
(Part 1, royalty-free) through the libavif and OpenJPEG libraries inside Pillow,
GIF (its LZW patents expired in 2004) and BMP through Pillow itself, and camera
RAW files from Canon, Nikon, Sony, Fujifilm, Olympus, Panasonic, Pentax and
others through LibRaw, whose source ships with every release.

## System codecs on Windows

The Windows engine includes `localsr-media.exe`, built from
[`packaging/windows/media-helper/src/main.cpp`](../packaging/windows/media-helper/src/main.cpp).
It uses the operating system's Media Foundation source reader and sink writer,
Direct3D 11/DXGI and COM. H.264 and AAC come from the installed system, and HEVC
requires an available HEVC Media Foundation transform, normally supplied by the
HEVC Video Extensions or the PC's OEM/graphics driver. The helper tests actual
encode and decode before LocalSR discovers it. Windows N users can install the
Media Feature Pack. Media Foundation chooses a suitable hardware transform
when available, with software transforms as a fallback. Windows exports MP4
and probes HEVC Main 10 and HDR metadata preservation before offering that
route. No FFmpeg code, GPU driver codec or HEVC extension is distributed in the
helper. A missing or failing helper leaves the existing media routes available.

## Royalty-free hardware acceleration in the bundled media runtime

Release builds of the LGPL runtime can include the explicitly allowlisted
AV1 encoders (`av1_nvenc`, `av1_qsv`, `av1_amf`, `av1_vaapi`) and
AV1/VP9 hardware decode implementations. The build installs only pinned
MIT-licensed NVIDIA and AMD SDK headers, the Intel VPL dispatcher and Linux
libva/libdrm dispatchers where applicable. The actual vendor hardware drivers
remain supplied by the host. The corresponding-source bundle contains the
exact verified sources and licence notices, including the AMF headers and
licence without the upstream archive's precompiled sample programs. Windows
builds use libvpl 2.16.0 with Intel's upstream MinGW compatibility patch, which
restricts the secure wide-string function fallbacks to older MSVC versions.
The corresponding-source bundle includes the pinned patch and its provenance.
macOS can build the royalty-free VideoToolbox decode accelerators using Apple
system frameworks. The configuration still excludes patent-licensed codecs,
GPL and nonfree components. The allowlist explicitly names the optional
royalty-free codecs. The new bundled hardware encode and decode paths are
opt-in under Settings → Labs and use the normal CPU path when a probe fails.

## What users can add themselves

Most phone and camera videos use H.264 or HEVC. On macOS and supported Windows PCs
they open through the system codecs. For other formats or when the system codecs
are unavailable, a user can install
FFmpeg (for example `brew install ffmpeg`, `winget install Gyan.FFmpeg` or their
Linux package manager). LocalSR runs an FFmpeg only after the user selects it under
**Settings → Storage → External FFmpeg** or confirms it in the notice that appears when
a file needs it. On Linux that notice offers an FFmpeg found on the PATH or in the usual
locations with one click (**Use system FFmpeg**): it shows the program's path, runs it once
to check that it writes H.264 or HEVC, and keeps it in Settings. The notice also
shows the install command for the actual distribution and can run it in a terminal.
On Windows, PATH search uses absolute drive or network share folders and ignores the current folder.

- LocalSR never downloads, bundles or links that program. It runs the selected
  executable as a separate process.
- Sources LocalSR cannot decode are first converted by that program into a
  temporary lossless FFV1/FLAC file. This needs extra disk space.
- H.264, HEVC and ProRes 422 HQ exports stream frames directly into that program
  (via NUT), falling back to a temporary lossless FFV1 master only when the
  selected FFmpeg lacks the NUT muxer or live PQ light measurement needs two passes.
- Without a selected FFmpeg, such videos show an actionable message instead of a
  preview, and H.264/HEVC export cannot be started. In both cases the desktop app
  opens a notice with the platform's install command and a link to ffmpeg.org;
  finding or choosing the program from that notice re-inspects the videos.

## Usability consequences

- H.264/HEVC videos need a user-installed FFmpeg on Linux. macOS uses its own
  codecs, and Windows its Media Foundation codecs through `localsr-media.exe`
  (HEVC needs an installed HEVC transform); a format neither covers needs a
  user-installed FFmpeg there too.
- The desktop defaults to Automatic: HEVC through the system encoder for SDR MP4
  exports where macOS or Windows Media Foundation passed the encode probe, AV1
  otherwise. The Python API defaults to AV1 in MP4. AV1 encodes more slowly than
  x264 and some older players and editors cannot open it; VP9 and lossless FFV1
  (MKV) are alternatives.
- Playback copies are MP4 through the system codecs on a Mac (H.264, HEVC above
  2304 px) and VP9/Opus WebM on Windows and Linux.
- HDR preservation exports 10-bit AV1, VP9 or FFV1, or HEVC Main 10 through
  VideoToolbox on macOS, probed Media Foundation on Windows, or the user's FFmpeg
  (`libx265` or a working hardware encoder).
- Linux AppImages cannot play H.264 in the comparison player without conversion.

## Release gates

Release builds run the following checks:

1. an allowlist check that fails closed when the Python environment being frozen
   has a codec outside the policy (`scripts/verify_codec_allowlist.py --python-env`),
   for example PyPI's PyAV wheels with x264/x265;
2. a tree scan that fails when the frozen worker or an AppImage AppDir contains
   known forbidden codec files or a GPL/nonfree FFmpeg build
   (`verify_codec_allowlist.py --tree`);
3. an NVIDIA library check (`scripts/verify_nvidia_redistributables.py --output`,
   policy in `packaging/nvidia/redistributables.json`, reviewed on 18 September 2026
   and re-checked on 18 December 2026 against NVIDIA's CUDA Toolkit EULA, cuDNN
   supplement, and NVSHMEM's Apache-2.0 release) that fails when a package contains
   a forbidden NVIDIA tool/library, an unlisted native file under `nvidia/`, a file
   matching `nvidia_name_pattern` (including `nvfatbin`, `cudla`, `nvptxcompiler`,
   `libdevice`, `cuobjclient`, `cusolverMg`, and `*.alt.dll`), or a Windows PE
   binary whose `VERSIONINFO` `CompanyName` identifies NVIDIA outside the allowlist.
   NVSHMEM passes only as LocalSR's own build of NVIDIA's Apache-2.0 source
   (`scripts/build_nvshmem.py`, pins in `packaging/linux/nvshmem.json` for CUDA 13.2 and
   `packaging/linux/nvshmem-cu12.json` for CUDA 12.6): the wheel's
   binary, under the CUDA Toolkit EULA, carries NVIDIA's build path and fails.
   Multi-GPU cuSOLVER, optional profiling libraries and NVRTC's alternate build are
   not listed as distributable and are left out;
4. a per-platform fail-closed allowlist for every shipped native binary
   (`scripts/verify_shipped_binaries.py --output`, manifest in
   `packaging/third-party/binaries.json`), wired into
   `.github/workflows/windows-installers.yml`,
   `.github/workflows/linux-appimages.yml`, `scripts/release_macos_beta.sh`, and
   non-private-preview macOS builds in `scripts/build_tauri_preview.py`. The
   gate finds native files by ELF/PE/Mach-O magic bytes and native extensions
   (`.dll`, `.so*`, `.dylib`, `.pyd`, `.exe`, `.node`, `.a`, `.lib`, `.bc`,
   `.ptx`, `.cubin`, `.fatbin`, `.metallib`), requires every native file to
   match exactly one entry for its platform, checks Windows PE `CompanyName` and
   dist/path/filename provenance for tracked vendors (NVIDIA, Intel, Microsoft,
   Qualcomm, AMD, Arm) so a broad glob cannot hide a vendor runtime, verifies
   declared notice paths/headings (`--check-notices`), and can diff new native
   files against the previous release's list (`--previous-files`). On Linux,
   AppImage host libraries under `usr/lib/` only pass when `--verify-dpkg`
   confirms ownership by an allowed Ubuntu package. Entries marked `UNKNOWN`
   fail in every mode; non-redistributable Windows OS system DLLs (such as
   `WINTRUST.dll`, `CRYPT32.dll`, `ucrtbase.dll`, `api-ms-win-*`, and
   `ext-ms-win-*`) are excluded in `packaging/tauri_worker.spec` and fail the
   gate in every mode; entries marked `PENDING-OWNER`
   fail in release builds and warn in `--preview` non-release CI runs. Both gates write their JSON
   reports directly via `--output` rather than through shell pipes so a non-zero
   exit status cannot be hidden. This gate checks the shipped file inventory,
   vendor provenance, and declared notice presence; it does not inspect
   statically linked symbols inside binaries and does not replace legal review
   of vendor licence terms.

`packaging/ffmpeg/install_media_runtime.py` builds and installs the compliant
PyAV and OpenCV wheels in one step; the Linux and macOS release jobs run it
before freezing the worker.

On Windows the same recipe builds the codec libraries and FFmpeg with MSYS2's
MinGW-w64 UCRT64 toolchain and PyAV with MSVC (`.github/workflows/windows-installers.yml`).
`--private-preview-media` remains only for private, never-distributed previews.

## Withheld packages

- **Windows ARM64 (Qualcomm QNN, Labs)** — Qualcomm's QTI AI Stack License (in
  `onnxruntime-qnn`) can be terminated at will, asks the distributor to indemnify
  Qualcomm and forbids reverse engineering, and PyTorch's `win_arm64` CPU wheel
  bundles Arm Performance Libraries (`armpl_lp64.dll`) without a licence file;
  neither is covered by `LICENSE-EXCEPTIONS`. QNN support and its lock file stay
  in the source; `ci/tauri-targets.json` lists `windows-arm64-qnn` under
  `withheld_targets`.

Published packages: macOS (Apple Silicon); Windows CPU, DirectML and NVIDIA CUDA
installers (plus portable zips); Linux CPU (AppImage, `.deb` and portable zip),
NVIDIA CUDA and AMD ROCm AppImages (Tier A), plus five Tier B (Labs) packages:
Windows AMD ROCm installer and portable zip (Windows 11), Windows Intel XPU
installer and portable zip for Intel Arc and Core Ultra GPUs (Windows 11;
licence acceptance recorded in item 10 of the legal assessment below), Linux
CUDA 12 (Legacy) AppImage for NVIDIA Pascal and Volta cards, Linux Intel XPU
AppImage for Intel Arc and Core Ultra GPUs, and Intel Mac (macOS x86_64, CPU)
DMG (labelled `"not yet run on an Intel Mac"` until verified on physical Intel
Mac hardware; see
[Platforms](platforms.md#engines-in-detail-and-what-is-withheld)).

- **Intel XPU (Linux, Labs, Tier B)** — the Linux edition for Intel Arc and Core
  Ultra GPUs (Labs) bundles only the explicit runtime allowlist of Intel oneAPI
  libraries required by `libtorch_xpu.so` and `libtorch_cpu.so`
  (`scripts/collect_xpu_runtime.py`: SYCL/Unified Runtime, compiler math runtime,
  oneMKL/oneMKL-SYCL, `libccl.so.2`, PTI, UMF and `libhwloc.so.15`), dropping
  compiler tools (`icx-lto.so`), sanitizers, Intel OpenMP, Intel MPI and the
  ~600 MB CPU OpenCL runtime (`intel-opencl-rt`; Ubuntu's BSD-2-Clause `ocl-icd`
  `libOpenCL.so.1` serves the OpenCL UR adapter). The Intel GPU driver and Level
  Zero loader (`libze_loader.so.1`) come from the user's system and are not
  distributed. Every bundled Intel file's SHA-256 is verified byte-identical to
  its wheel `RECORD` hash (`scripts/verify_shipped_binaries.py` and
  `src/localsr/core/xpu_runtime.py`).

- **NVIDIA CUDA** — every build runs `scripts/verify_nvidia_redistributables.py`
  against `packaging/nvidia/redistributables.json`, rejecting explicit `forbidden`
  entries and any file matching `nvidia_name_pattern` that is not in the `allowed`
  list (libraries that NVIDIA's CUDA Toolkit EULA Attachment A or cuDNN supplement
  identify as distributable, including cuFile and nvJPEG, plus NVSHMEM built by CI from
  NVIDIA's Apache-2.0 source in place of the wheel's EULA binary).
  Multi-GPU cuSOLVER, optional profiling libraries and NVRTC's alternate build are
  removed, and no driver library is bundled. The optional user-installed
  [NVIDIA TensorRT pack](licensing-nvidia.md) is obtained directly from NVIDIA
  under separate terms, outside the released package.
- **AMD ROCm** — PyTorch's ROCm wheel carries libnuma (LGPL-2.1) and libelf
  (elfutils, LGPL-3.0-or-later or GPL-2.0-or-later) built on AlmaLinux, some of them
  twice under different file names. The build finds every copy by the soname inside
  the file, replaces it with the build host's Ubuntu 22.04 build and link-checks every
  library that uses them, and `build_source_bundle.py` refuses a package with any copy
  whose GNU build ID is not Ubuntu's, so the Ubuntu source packages in the bundle
  correspond exactly.
  aqlprofile is MIT-licensed in [ROCm/rocm-systems](https://github.com/ROCm/rocm-systems);
  its notice is in `THIRD_PARTY_NOTICES.md`.

## What each download must publish

`scripts/build_source_bundle.py` assembles, from the binary's actual file
inventory: LocalSR's source at the built commit (with its build scripts and
lock files; the Mac bundle also records the Python environment the worker was
frozen from), LocalSR's `LICENSE` and `LICENSE-EXCEPTIONS`, the media runtime's
exact source archives, configure line and relinking instructions, the OpenCV source
and recipe, the LibRaw and GCC runtime sources that wheels bundle
(`packaging/extra-sources.json`), Ubuntu source packages for every library an
AppImage bundles from the build host (`--apt-sources`), bundled license texts,
`THIRD_PARTY_NOTICES.md`, the codec policy and a SHA-256 manifest. Host it on the
same server as the binary.

The About window and the Update dialog state: “This software uses libraries from
the FFmpeg project under the LGPLv2.1.” Both also say that LocalSR is free
software under the GNU AGPL v3 with the additional terms in `LICENSE-EXCEPTIONS`,
and comes with no warranty.

## Legal assessment

No lawyer was consulted. Patent status varies by jurisdiction and use; for this
free, non-commercial project (17 September 2026), this document records the
maintainer's technical and risk assessment rather than legal advice or
universal worldwide patent clearance. Where a question stays open, the affected
packages are withheld rather than shipped on a guess. Updated on 18 September 2026 for the GPU packages, on 20 December 2026 for
Intel OpenMP on Windows, on 21 December 2026 for Intel XPU on Linux, and on
24–25 December 2026 for the Microsoft Visual C++ runtime exception, source-built
NVSHMEM, Windows AMD ROCm and Linux CUDA 12 (Legacy).

1. **Reading MP4/Matroska without decoding H.264/HEVC/AAC.** Codec patents claim
   encoding and decoding methods, not parsing the container around the streams.
   Negligible risk; the demuxers stay.
2. **Running an FFmpeg the user installed.** LocalSR does not distribute those
   codecs and calls a general-purpose tool the user chose, as Audacity has done
   for years to stay clear of codec patents. Very low risk.
3. **MPEG-2 video and AC-3 audio.** Foundational MPEG-2 and AC-3 patents expired
   in the United States in 2017 and 2018 and in major jurisdictions shortly
   after, and Fedora, whose legal review is conservative, has shipped both
   since. Treated here as low risk for this project, subject to the
   jurisdiction and use caveat above.
4. **Proprietary GPU runtimes next to AGPL LocalSR and LGPL FFmpeg.** Since 0.7.0
   LocalSR's own code is under the GNU AGPL v3. The NVIDIA CUDA and cuDNN
   libraries, Intel's OpenMP runtime and MKL (which PyTorch bundles or links
   into its x86 CPU builds), DirectML, the Microsoft Visual C++ runtime
   libraries the Windows builds ship (vcruntime140, msvcp140, vcomp140,
   concrt140) and parts of ROCm are not System Libraries in the AGPL's sense
   when a package carries them, so the AGPL alone would not allow conveying them
   with LocalSR. The section 7 additional permission in `LICENSE-EXCEPTIONS`
   allows it for the GPU and accelerator runtimes of NVIDIA, Intel, Microsoft
   and AMD, and keeps their source out of LocalSR's Corresponding Source; they
   stay under their vendors' terms. Since 24 December 2026 its Microsoft entry
   reads, in the owner's approved wording: "DirectML, and the Microsoft Visual
   C++ runtime libraries (vcruntime140, msvcp140, vcomp140, concrt140) as
   distributed by Microsoft". Only the copyright holder can grant that permission, so code
   under the GPL or AGPL from others must not be linked into the worker (it
   already leaves out GNU readline for this reason). Up to 0.6.4 LocalSR was MIT
   and needed no permission.
   The LGPL limits the terms on the work that uses FFmpeg, which is LocalSR and
   PyAV (BSD); NVIDIA's and Intel's reverse-engineering terms bind only their
   separately licensed libraries, and the permission changes nothing about what
   the LGPL asks for FFmpeg. Assessed as low risk and applied consistently across
   the published CUDA, DirectML, ROCm and XPU packages.
5. **cuDNN 9 Windows DLLs.** The license text inside the pinned wheels named only
   `cudnn64_7.dll`, but NVIDIA's current cuDNN supplement (updated 2 September 2026)
   makes "the runtime files .so and .dll" distributable without naming files.
   Settled: the cuDNN 9 DLLs ship in the Windows CUDA package. From 0.8.0 the
   torch 2.15.0+cu132 wheel brings cuDNN 9.26.0.51 with two more runtime DLLs,
   `cudnn_engines_tensor_ir64_9.dll` (the Tensor IR sub-library, new in cuDNN
   9.21) and `cudnn_ext64_9.dll` (the extensions library). Both are runtime .dll
   files under the same supplement section 2 and were reviewed on 23 December
   2026 (`reviewed_new_files` of `nvidia-cudnn-windows`).
   The Linux CUDA AppImage ships the same two as `libcudnn_engines_tensor_ir.so.9`
   and `libcudnn_ext.so.9` (`nvidia-cudnn-linux`), and eight CUDA 13.2 runtime
   files new since 0.7.x (`nvidia-cuda-attachment-a-linux`), each listed in the
   CUDA Toolkit EULA Attachment A and byte-identical to NVIDIA's wheels (section
   2.3: Linux files only "provided that the object code files are not modified").
   The auditwheel copies in `torchvision.libs` are renamed, not modified:
   `libcudart.3eda8113.so.13` has the bytes of nvidia-cuda-runtime 13.2.86's
   `libcudart.so.13`, `libnvjpeg.4a0b5c81.so.13` those of nvidia-nvjpeg
   13.1.0.59's `libnvjpeg.so.13`. Reviewed on 23 December 2026.
6. **Operating system codecs.** Apple and Microsoft provide H.264, HEVC and AAC
   for use through their public system APIs, which video applications on those
   systems rely on. The same holds for HEIC/HEIF photos decoded and written by
   macOS ImageIO, and for ProRes written by AVFoundation. Relying on OS
   frameworks avoids shipping codec implementations in LocalSR, though OS
   availability does not by itself establish every downstream commercial patent
   right across all jurisdictions and uses.
7. **Intel OpenMP runtime on Windows (`libiomp5md.dll`, `libiompstubs5md.dll`).**
   Recorded on 20 December 2026 by Hermes Reisner (project owner) for 0.8.0
   licence-review finding L-1. PyTorch's Windows wheels (CPU, DirectML and CUDA
   editions) bundle `_internal/torch/lib/libiomp5md.dll` and
   `_internal/torch/lib/libiompstubs5md.dll` under the
   [Intel End User License Agreement for Developer Tools](https://www.intel.com/content/www/us/en/developer/articles/license/end-user-license-agreement.html)
   (Version August 2024; PyPI package [`intel-openmp`](https://pypi.org/project/intel-openmp/)).
   Section 2.1.D permits redistributing Intel's Redistributables subject to:
   - §2.1.D(1)–(2): *"Any distribution of the Redistributables must only be as
     part of Your Product"* and *"Any Redistributables provided to You by Intel
     in Executable Code can only be distributed (i) in Executable Code, and (ii)
     subject to a license agreement that prohibits reverse engineering,
     decompiling or disassembly of those Redistributables"*;
   - §2.1.D(4)(i)–(v): sole responsibility for product support and updates, no
     claim of Intel certification or performance guarantee, no use of Intel's
     names or trademarks to market the product, compliance with Section 3
     restrictions, and agreeing that you *"will indemnify, hold harmless, and
     defend Intel and its suppliers from and against any claims or lawsuits,
     costs, damages, and expenses, including attorney fees, that arise or result
     from (a) Your modifications or Derivative Works of the Materials or (b)
     Your distribution of Your Product"*.

   Decision: Hermes Reisner accepts Intel's §2.1.D redistribution terms on
   record so LocalSR keeps shipping PyTorch's Windows editions with these two
   DLLs in 0.8.0, covered for AGPL combination by `LICENSE-EXCEPTIONS` section 7
   and with the required end-user terms passed on in `THIRD_PARTY_NOTICES.md`.
   Replacing Intel OpenMP with an open-source OpenMP runtime is to be checked
   for 0.8.1. Settled for 0.8.0.
8. **Intel GPU (XPU) oneAPI runtime on Linux (`linux-x86_64-xpu`, Labs, Tier B).**
   Recorded on 21 December 2026 by Hermes Reisner (project owner). Extends the
   20 December 2026 Intel acceptance to the Linux Intel XPU runtime for the
   Tier B (Labs) AppImage edition for Intel Arc and Core Ultra GPUs:
   - **Intel End User License Agreement for Developer Tools** (Version August
     2024; SHA-256 `febfb69a5b058f55892dc7f341108a9ca29d50e9fe85723a57eebbb826436958`,
     byte-identical across `intel-sycl-rt`, `intel-cmplr-lib-ur`,
     `intel-cmplr-lib-rt`, `dpcpp-cpp-rt`, and `intel-openmp`;
     [official text](https://www.intel.com/content/www/us/en/developer/articles/license/end-user-license-agreement.html)),
     covering `libsycl.so.9`, `libur_loader.so.0`,
     `libur_adapter_level_zero.so.0`, `libur_adapter_level_zero_v2.so.0`,
     `libur_adapter_opencl.so.0`, `libimf.so`, `libintlc.so.5`, `libirng.so`
     and `libsvml.so`. Acceptance covers §2.1.D(1)–(2) (executable-only
     redistribution inside LocalSR with reverse-engineering restriction),
     §2.1.D(4)(i)–(v) (including the distributor indemnity, descriptive wording
     only without Intel logos or certification claims), §3.1(iv) (no
     modification), and §7.3 (binding limitation of liability pass-through in
     `THIRD_PARTY_NOTICES.md`).
   - **Intel Simplified Software License** (Version October 2022; SHA-256
     `7721633d0ddff43f...`, reproduced verbatim in `THIRD_PARTY_NOTICES.md`),
     covering the runtime oneMKL and oneMKL-SYCL libraries (`mkl`,
     `onemkl-sycl-blas`, `onemkl-sycl-dft`, `onemkl-sycl-lapack`) and
     `libccl.so.2` (`oneccl`), with no distributor indemnity and redistribution
     without modification.
   - Permissive supporting libraries from the wheel dependency graph:
     `libumf.so.1` (`umf`, Apache-2.0 with LLVM exceptions), `libpti_view.so.1`
     (`intel-pti`, MIT), `pyzes` (MIT), and `libhwloc.so.15` (bundled via
     `tcmlib`, BSD-3-Clause).

   Packaging and compliance conditions enforced on every build:
   - `scripts/collect_xpu_runtime.py` collects only the explicit ELF `DT_NEEDED`
     and `dlopen`-verified runtime allowlist (dropping `icx-lto.so`,
     `libarcher.so`, `*san*`, `libsycl-jit.so*`, `libsycl-preview.so*`,
     `intel-openmp`, `impi-rt`, `tbb`, `libccl.so.1`, `onemkl-sycl-rng`,
     `onemkl-sycl-sparse`, duplicate SONAME copies, and the ~600 MB CPU OpenCL
     runtime `intel-opencl-rt`).
   - `scripts/verify_shipped_binaries.py` and `src/localsr/core/xpu_runtime.py`
     verify that every bundled Intel file's SHA-256 equals its wheel `RECORD`
     hash (no modification by PyInstaller, `strip`, or `linuxdeploy`/`patchelf`),
     and that all bundled Intel files match reviewed `review_on_new: true`
     entries in `packaging/third-party/binaries.json`.
   - Covered for AGPL combination by `LICENSE-EXCEPTIONS` section 7; required
     end-user terms (including §2.1.D(2), §6.1, §7.1–§7.3 and §11) and full ISSL
     text are carried in `THIRD_PARTY_NOTICES.md` and `licenses/intel/`.
   - The Intel GPU driver and Level Zero loader (`libze_loader.so.1`) come from
     the user's Linux system and are not distributed by LocalSR. Settled for
     Tier B (Labs).
   - Which Intel files are Redistributables: the EULA (section 1.I) means "the
     files (if any) listed in the redist.txt, redist-rt.txt or similarly-named
     text files". Intel's `credist.txt` for the oneAPI DPC++/C++ Compiler
     2026.1.1 (`share/doc/compiler/credist.txt` in Intel's apt package
     `intel-oneapi-dpcpp-cpp-2026.1`) lists all nine EULA files LocalSR ships.
     On 23 December 2026 all 30 bundled Intel files and the two ONNX Runtime
     files were checked byte-identical to their locked wheels' RECORD hashes
     and recorded in `reviewed_new_files`.
9. **Intel OpenMP (`libiomp5.dylib`, 2022 build) and statically linked MKL in
   PyTorch 2.2.2 on Intel Mac (`macos-x86_64-cpu`, Labs, Tier B).**
   Recorded on 21 December 2026 by Hermes Reisner (project owner). Extends the
   20 December 2026 Intel OpenMP/MKL acceptance to the macOS x86_64 PyTorch
   2.2.2 wheel (`torch-2.2.2-cp311-none-macosx_10_9_x86_64.whl`), which bundles
   `_internal/torch/lib/libiomp5.dylib` and
   `_internal/functorch/.dylibs/libiomp5.dylib` (Intel(R) OMP 5.0.20220623,
   Copyright (C) 1997-2022, Intel Corporation; `intel-openmp` 2022.1.0, under
   the Intel End User License Agreement for Developer Tools) and statically
   links Intel Math Kernel Library (MKL / oneMKL, `BLAS_INFO=mkl`) into
   `libtorch_cpu.dylib` under the Intel Simplified Software License (Version
   October 2022). Covered for AGPL combination by `LICENSE-EXCEPTIONS` section
   7, with the required end-user terms (including §2.1.D(2), §6.1, §7.3
   binding limitation of liability, and verbatim ISSL text) carried in
   `THIRD_PARTY_NOTICES.md` and enforced by `verify_shipped_binaries.py`,
   `build_source_bundle.py`, and `verify_prepared_release.py`. Settled for
   Tier B (Labs).
10. **Intel GPU (XPU) oneAPI runtime on Windows (`windows-x86_64-xpu`, Labs,
    Tier B).** Added on 24 December 2026 (lane 505). The Windows edition for
    Intel Arc and Core Ultra GPUs ships the Windows builds of the same Intel
    wheels as the Linux edition (item 8), under the same licences:
    - **Intel End User License Agreement for Developer Tools** (Version August
      2024; the `LICENSE.txt` of `intel-sycl-rt`, `intel-cmplr-lib-ur` and
      `intel-cmplr-lib-rt` 2026.1.2 `win_amd64` is byte-identical to the Linux
      text, SHA-256 `febfb69a5b058f55...`), covering `sycl9.dll`,
      `ur_win_proxy_loader.dll`, `ur_loader.dll`, `ur_adapter_level_zero.dll`,
      `ur_adapter_level_zero_v2.dll`, `ur_adapter_opencl.dll` and `libmmd.dll`.
    - **Intel Simplified Software License** (Version October 2022; SHA-256
      `7721633d0ddff43f...` in `mkl`, `onemkl-sycl-blas`, `onemkl-sycl-dft`,
      `onemkl-sycl-lapack` 2026.1.0 and `tbb` 2023.1.0), covering
      `mkl_core.3.dll`, `mkl_tbb_thread.3.dll`, the ISA dispatch libraries,
      `mkl_sycl_{blas,dft,lapack}.6.dll` and `tbb12.dll`.
    - Permissive: `umf.dll` (Apache-2.0 with LLVM exceptions),
      `pti_view-1.dll` (MIT) and `libhwloc-15.dll` (via `tcmlib`,
      BSD-3-Clause).

    The allowlist is the measured PE import closure of `torch_xpu.dll`,
    `torch_cpu.dll` and `c10_xpu.dll` plus the DLLs the SYCL runtime and
    oneMKL load by name (`scripts/collect_xpu_runtime.py`); the same SHA-256
    checks as on Linux apply (`src/localsr/core/xpu_runtime.py`,
    `scripts/verify_shipped_binaries.py`), the DLLs go to
    `_internal/Library/bin/`, and every other DLL from the Intel wheels is left
    out of the package, including the ones PyInstaller's torch hook collects
    from `mkl`, `intel-openmp` and `tbb`. The Intel GPU driver, the Level Zero loader
    (`ze_loader.dll`) and `OpenCL.dll` come from Windows; `intel-opencl-rt`
    and `intel-openmp` are not shipped. The edition also carries ONNX Runtime
    DirectML and `DirectML.dll`, as the DirectML edition does, as its fallback,
    and no OpenVINO.
    Covered for AGPL combination by `LICENSE-EXCEPTIONS` section 7; the
    end-user terms are in `THIRD_PARTY_NOTICES.md`. Recorded on 25 December
    2026 by Hermes Reisner (project owner): extends the Intel acceptance of
    item 8, including the EULA's §2.1.D terms, to these Windows builds. The 27
    native files are listed in `reviewed_new_files` of the
    `intel-xpu-*-windows` entries in `packaging/third-party/binaries.json`, so
    the release gate (`verify_shipped_binaries.py` without `--preview`)
    accepts them.
