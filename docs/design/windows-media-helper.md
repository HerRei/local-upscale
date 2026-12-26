# Windows System Codecs Helper (`localsr-media.exe`)

## Purpose

LocalSR distributes only royalty-free or patent-expired media formats inside its
own LGPL-2.1-or-later FFmpeg build (`packaging/ffmpeg/codec-policy.json`). On
macOS, `packaging/macos/media-helper/main.swift` bridges H.264, HEVC, ProRes and
AAC to Apple's AVFoundation and VideoToolbox frameworks over raw-frame pipes.

This design specifies the matching Windows helper
(`packaging/windows/media-helper/src/main.cpp`), built as `localsr-media.exe`
with only standard Windows SDK libraries (Media Foundation and Direct3D 11). It
gives Windows users H.264 and HEVC import and hardware-accelerated export
without installing an external FFmpeg binary, while keeping patent-licensed
codec code out of LocalSR's own binaries.

## Licensing & Separation

- `localsr-media.exe` uses Windows Media Foundation, D3D11, DXGI and COM.
  Media Foundation DLLs are loaded from System32 at runtime, so the helper
  can fail its self-test cleanly on a machine without Media Foundation.
- No third-party codec libraries, GPL code, or non-redistributable SDKs are
  linked or distributed.
- Actual H.264, HEVC, and AAC codecs come from Windows itself (the OS Inbox
  H.264/AAC MFTs, Microsoft's HEVC Video Extensions when installed on the host,
  and the GPU vendor's registered hardware Media Foundation Transforms).
- Hardware MFTs exposed automatically by Media Foundation when
  `MF_READWRITE_ENABLE_HARDWARE_TRANSFORMS` and `IMFDXGIDeviceManager` are set:
  - **Intel Quick Sync** (integrated UHD/Iris/Arc graphics, including on PCs
    whose compute GPU is NVIDIA or AMD)
  - **NVIDIA NVENC / NVDEC** (GeForce / RTX / Quadro hardware MFTs)
  - **AMD VCN / AMF** (Radeon RX discrete GPUs and Ryzen APU integrated graphics)
  - **Qualcomm Snapdragon** (Windows ARM64 hardware MFTs)

## Protocol (`localsr-media/1`)

`localsr-media.exe` speaks the exact `localsr-media/1` protocol already parsed
by `src/localsr/core/system_codecs.py`:

| Command | Behaviour |
|---|---|
| `version` | Prints `{"helper":"localsr-media","platform":"Windows","stream":"localsr-media/1","version":2}`. |
| `probe <file>` | Opens via `IMFSourceReader` + `IMFDXGIDeviceManager`, inspects native video/audio types, dimensions, SAR, colour tags (`MF_MT_VIDEO_PRIMARIES`, `MF_MT_TRANSFER_FUNCTION`, `MF_MT_YUV_MATRIX`, `MF_MT_VIDEO_NOMINAL_RANGE`), rotation, fps, duration. |
| `selftest` | Encodes and decodes a short H.264 clip, checks frame count and luma, and reports registered decoders, encoders and the selected adapter. |
| `canencode` | Commits a four-frame encode at the requested size and format; reports `h264`, `hevc`, hardware availability flags, and `"prores": false`. For HDR10, opens the output and checks the HDR tags and static metadata. An audio probe encodes and decodes a short AAC sample at the requested rate/channel count. |
| `decode <file>` | Sets `_O_BINARY` on stdout, decodes optional audio to 16-bit PCM WAV (`MFAudioFormat_PCM`), then decodes video to `nv12` (8-bit) or `p010le` (10-bit / HDR) via D3D11VA hardware MFT with automatic MF software fallback. Emits JSON stream header + 16-byte little-endian `(int64 pts, int32 duration, uint32 length)` + tightly packed plane payload. |
| `encode` | Sets `_O_BINARY` on stdin, reads JSON stream header + raw `nv12`/`p010le` frames, writes MP4 via `IMFSinkWriter` with `MF_READWRITE_ENABLE_HARDWARE_TRANSFORMS`, `IMFDXGIDeviceManager`, and `ICodecAPI` (`eAVEncCommonRateControlMode_Quality`, `AVEncCommonQuality` 1..100, and B-frame control for `--no-reordering`). |

## Worker Integration (`src/localsr/core/system_codecs.py`)

- `helper_candidates()` resolves `localsr-media.exe` on `win32` beside the
  frozen worker or in `build/media-helper/localsr-media.exe`.
- `detect_system_codecs()` reads the identity and runs the Windows round-trip
  self-test before creating `SystemCodecs(path, version, label="Windows")`. A missing
  binary or failing self-test leaves the existing routes available.
- `SystemCodecs.encoder_for()` maps `h264 -> h264_mf` and `hevc -> hevc_mf`,
  and refuses `prores` / `prores_hq` cleanly (Apple ProRes remains macOS /
  external FFmpeg).
- Streaming decode (`SystemCodecs.decoded_frames`) and streaming encode
  (`SystemCodecs.encode_frames`) reuse the existing macOS Python transport with
  zero protocol divergence, eliminating the lossless FFV1 intermediate on Windows
  for whole-clip H.264/HEVC jobs.

## Build and verification

`python scripts/build_windows_media_helper.py` builds with MSVC on Windows;
`python scripts/build_windows_media_helper.py --toolchain mingw` cross-builds
the x64 binary on other hosts. Installer builds place the binary beside the
worker and Windows CI executes `tests/test_windows_media_helper_protocol.py`.
The tests exercise actual H.264 and AAC round trips, multiple soundtracks,
HEVC capability/refusal, HDR10 capability/refusal, visible frame geometry,
timestamps, chroma, adapter selection and Python transport.

Use `--adapter intel|amd|nvidia|igpu|dgpu|N|LUID` or the environment variable
`LOCALSR_MEDIA_ADAPTER` to select a DXGI adapter. `--software` disables the GPU
device manager. The helper tries hardware transforms first and falls back to
software if the device cannot initialise the codec.
