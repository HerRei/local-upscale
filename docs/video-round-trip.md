# Video round-trip guide: DaVinci Resolve, Premiere Pro and After Effects

This guide covers moving footage out of an editor into LocalSR and bringing the
upscaled or restored output back cleanly. Every LocalSR export setting named
here is verified on a synthetic clip with `ffprobe` in
`tests/test_video_round_trip.py`. Because no commercial editor is installed in
LocalSR's test environment, the editor import steps below describe each
program's documented behaviour against those probed stream properties rather
than live GUI runs.

For the full codec, timing, audio and HDR specification, see
[Video support](video-support.md) and [Media formats and licensing](licensing-media.md).

## Before leaving the editor

Export source clips from your timeline with these rules in mind:

- **Use constant frame rate (CFR).** LocalSR preserves per-frame timestamps,
  including variable frame rate (VFR), in MP4, MKV and MOV, and records varying
  intervals in `sequence.json`. Editors work on fixed-rate timelines; transcode
  VFR phone or screen recordings to CFR in the editor before sending them out if
  frame-accurate cuts matter.
- **Export at the native clip dimensions.** Let LocalSR perform the 2× or 4×
  upscale (or choose **Restore** for 1× noise, blur or JPEG cleanup without
  resizing). Avoid baking in resize passes before LocalSR.
- **Avoid destructive LUTs when grading later.** Export in your working SDR
  (Rec.709) or HDR (BT.2020 HLG or PQ) space. On HDR sources, LocalSR's
  **Convert to SDR · 8-bit** applies a fixed highlight curve, whereas
  **Preserve HLG/PQ · 10-bit · Labs** keeps BT.2020 HLG or PQ in float
  precision through HAT models.
- **Keep audio attached or export a reference WAV.** LocalSR keeps compatible
  audio tracks trimmed to the selected range, except when **Slow motion**
  (`2× slower` / `4× slower`) or a CLI `--fps` override changes playback speed,
  where sound and subtitles are omitted.
- **Mind the 10-bit and sequence feature locks.** Choosing **10-bit**,
  **Apple ProRes 422 HQ** or **Image sequence** forces FP32 inference and
  requires **De-flicker**, **Frame interpolation** (added frames) and
  **Colour** to be off. **HDR preservation** and **SDR to HDR** require **HEVC**,
  **AV1**, **VP9** or **FFV1** and are unavailable for **ProRes**, **H.264** and
  **Image sequence**.

## Verified LocalSR export profiles

| LocalSR setting (UI / CLI) | Container / Codec (`codec_tag`) | Pixel format | Colour tags (`primaries` / `trc` / `matrix` / `range`) | Audio stream |
| --- | --- | --- | --- | --- |
| MOV + ProRes 422 HQ (`--video-container mov --video-codec prores_hq`) | `mov` / `prores` (`apch`, profile `HQ`) | `yuv422p10le` | `bt709` / `bt709` / `bt709` / `tv` (note 1) | `pcm_s16le` 48 kHz (FFmpeg) or `aac` 48 kHz (macOS helper) |
| MOV + Apple ProRes 422 (`--video-container mov --video-codec prores`, macOS only) | `mov` / `prores` (`apcn`, profile `Standard`) | `yuv422p10le` | unspecified / unspecified / `smpte170m` / `tv` | `pcm_s16le` 48 kHz or copied MOV audio (whole clip); `aac` on trimmed/odd-size master |
| Image sequence + TIFF 16-bit (`--video-container sequence --video-codec tiff16`) | `.frames` folder / `tiff` (`frame_000001.tiff`) | `rgb48le` | `sequence.json`: `bt709` / `bt709` / `rgb` / `full` | `audio.wav` (`pcm_s16le` 48 kHz) |
| Image sequence + PNG 16-bit (`--video-container sequence --video-codec png16`) | `.frames` folder / `png` (`frame_000001.png`) | `rgb48be` | `sequence.json`: `bt709` / `bt709` / `rgb` / `full` | `audio.wav` (`pcm_s16le` 48 kHz) |
| MP4 or MOV + HEVC 10-bit SDR (`--video-codec hevc --video-bit-depth 10`) | `mp4` or `mov` / `hevc` (`hvc1`, `Main 10`) | `yuv420p10le` | `bt709` / `bt709` / `bt709` / `tv` | `aac` 48 kHz (MP4 / macOS MOV) or `pcm_s16le` (FFmpeg MOV) |
| MP4 or MOV + HEVC 10-bit HDR (Preserve HLG/PQ or SDR to HDR) | `mp4` or `mov` / `hevc` (`hvc1`, `Main 10`) | `yuv420p10le` | `bt2020` / `arib-std-b67` or `smpte2084` / `bt2020nc` / `tv` | `aac` 48 kHz (MP4 / macOS MOV) or `pcm_s16le` (FFmpeg MOV) |
| MP4 + AV1 10-bit SDR (`--video-container mp4 --video-codec av1 --video-bit-depth 10`) | `mp4` / `av1` (`av01`, `Main`) | `yuv420p10le` | `bt709` / `bt709` / `bt709` / `tv` | Copied (`aac`, `mp3`, `opus`, `flac`, `alac`, `ac3`) or `opus` 48 kHz |
| MP4 + H.264 8-bit SDR (`--video-container mp4 --video-codec h264 --video-bit-depth 8`) | `mp4` / `h264` (`avc1`) | `yuv420p` | unspecified / unspecified / unspecified / unspecified or `tv` | `aac` 48 kHz (FFmpeg / trimmed macOS), or copied MP4 / `opus` on whole-clip macOS |

Note 1: `prores_ks` via external FFmpeg and `localsr-media` on macOS both write `bt709` tags with limited range (`tv`); some `ffprobe` builds omit `color_range` on ProRes instead of printing `tv`, though never `pc` (full range).

---

## DaVinci Resolve

### Which LocalSR export to pick

- **Best all-round SDR intermediate (macOS, Windows, Linux):** **MOV + Apple ProRes 422 HQ** (`--video-container mov --video-codec prores_hq`). Intra-frame 10-bit 4:2:2 (`apch`) scrubs cleanly and works on every platform: through `localsr-media` on macOS, or through a user-installed FFmpeg (`prores_ks`, selected under **Settings → Storage**) on Windows and Linux.
- **Lossless 16-bit SDR without external FFmpeg:** **Image sequence + TIFF 16-bit** (`tiff16`) or **PNG 16-bit** (`png16`). TIFF decodes faster on the timeline than PNG at the cost of larger files.
- **Smaller 10-bit SDR (Studio, or Resolve 18+ with AV1):** **MP4 + AV1 (10-bit)** works out of the box with no external FFmpeg; **MP4 or MOV + HEVC (10-bit)** (`hvc1`) works with macOS system codecs or an installed FFmpeg (`libx265`). Note that the free edition of Resolve on Windows and Linux restricts 10-bit H.264/HEVC decoding, and Resolve Free on Linux does not decode AAC audio.
- **HDR (HLG or PQ):** **MP4 or MOV + HEVC** with **Colour output** set to **Preserve HLG/PQ** (HAT only) or **HDR10 (PQ) / HLG** (SDR to HDR). Resolve 18+ can also read **MP4 + AV1 (10-bit)** with the same BT.2020 HLG/PQ tags when no external FFmpeg is installed.
- **8-bit SDR when De-flicker, Frame interpolation or Colour is enabled:** **MOV + Apple ProRes 422** (`prores`, macOS only) or **MP4 + H.264**.

### Bringing it back into Resolve

- **Timeline:** Set the timeline resolution to LocalSR's upscaled output size (or keep the edit timeline resolution and check **Timeline Settings → Output / Mismatched Resolution** — *Scale entire image to fit* preserves framing without cropping).
- **Frame rate:**
  - For **Image sequence**, leave the Media Pool's *Show Individual Frames* unchecked so `frame_000001.tiff` (or `.png`) imports as one clip. Open **Clip Attributes → Video → Frame Rate** and match the rational rate recorded in `sequence.json` (for example `23.976` for `"24000/1001"`).
  - For **macOS `localsr-media` exports** (`prores_hq`, `hevc`, `prores`, `h264`) at fractional NTSC rates (`23.976`, `29.97`, `59.94`), the intermediate MKV master rounds frame timestamps to milliseconds, which can make `avg_frame_rate` read slightly off (for example `14400/599` ≈ `24.04 fps` on a short 23.976 fps clip while `r_frame_rate` stays `24000/1001`). If Resolve reads a non-standard rate, set **Clip Attributes → Video Frame Rate** to the original timeline rate (`23.976`), or use **Image sequence** or external FFmpeg.
- **Colour space:**
  - **10-bit SDR** (`prores_hq`, 10-bit `hevc`, 10-bit `av1`): tagged `bt709` limited range (`tv`). In DaVinci YRGB Color Managed or ACES, Resolve auto-detects Rec.709.
  - **8-bit SDR** (`h264`, 8-bit `hevc`, `av1`, `prores` 422): colour primaries and transfer are left untagged (`prores` 422 carries `smpte170m` matrix from AVFoundation). Set **Clip Attributes → Color Space / Gamma** (or Input Color Space) explicitly to **Rec.709** if Resolve treats the clip as Rec.601.
  - **16-bit PNG/TIFF sequence:** full-range RGB (`0–65535`) with `bt709` intent in `sequence.json` and no embedded ICC profile. Confirm **Clip Attributes → Data Levels** is **Auto** or **Full** and assign **Rec.709 / sRGB** as the Input Color Space.
  - **HDR (`hevc` / `av1`):** tagged `bt2020`, `bt2020nc`, limited range (`tv`), and `arib-std-b67` (HLG) or `smpte2084` (PQ). Confirm Input Color Space matches **Rec.2020 HLG** or **Rec.2020 ST2084**.
- **Audio sync:**
  - **MOV / MP4:** audio travels inside the file. Watch out for MP4 exports made with LocalSR's bundled codecs (AV1/VP9) from a **PCM** source: LocalSR converts PCM to **Opus** in MP4, which Resolve may fail to decode depending on version/OS. Prefer MOV (`prores_hq` / `hevc` via FFmpeg writes `pcm_s16le`) or an **Image sequence** (`audio.wav`) for PCM sources.
  - **Image sequence:** import `audio.wav` from the `.frames` folder (48 kHz 16-bit PCM, silence-padded from frame 1), align it with frame 1 on the timeline, and link the clips.

### Known limits in Resolve

- **FFV1 in MKV** (`--video-container mkv --video-codec ffv1`) is not reliably supported by Resolve and should stay an archival or FFmpeg-only format.
- **Resolve Free on Linux** cannot decode AAC audio (from macOS `localsr-media` MOV/MP4 exports) or 10-bit H.264/HEVC; on Linux Free, use **Image sequence** (`tiff16` + `audio.wav`), **MOV + ProRes 422 HQ** via external FFmpeg (`pcm_s16le` audio), or **MP4 + AV1 (10-bit)** with a PCM/FLAC-free audio workflow.
- **HDR preservation** writes no dynamic Dolby Vision metadata and no Mastering Display / MaxCLL SEI on HLG or preserved HDR clips.

---

## Adobe Premiere Pro

### Which LocalSR export to pick

- **Best all-round SDR intermediate (macOS and Windows):** **MOV + Apple ProRes 422 HQ** (`--video-container mov --video-codec prores_hq`). Premiere Pro decodes ProRes 422 HQ (`apch`) natively on both macOS and Windows with fast intra-frame scrubbing. On Windows, configure an installed FFmpeg under **Settings → Storage** (or ensure `ffmpeg` is on `PATH`).
- **Lossless 16-bit SDR without external FFmpeg:** **Image sequence + TIFF 16-bit** (`tiff16`) or **PNG 16-bit** (`png16`). Prefer TIFF for faster timeline playback.
- **Smaller 10-bit SDR or HDR delivery:** **MP4 or MOV + HEVC (10-bit)** (`hvc1`, `Main 10`, `yuv420p10le`) for SDR or HDR (HLG/PQ).
- **8-bit SDR when De-flicker, Frame interpolation or Colour is enabled:** **MOV + Apple ProRes 422** (`prores`, macOS only) or **MP4 + H.264**.

### Bringing it back into Premiere Pro

- **Timeline:** Create a matching sequence from the upscaled clip, or drop it onto your edit sequence and choose **Right-click → Set to Frame Size** (not *Scale to Frame Size*) so Premiere keeps the full upscaled resolution available for reframing.
- **Frame rate:**
  - For **Image sequence**, open **File → Import**, select `frame_000001.tiff` (or `.png`), tick **Image Sequence** (on macOS, click **Options** first), then right-click the imported clip → **Modify → Interpret Footage → Frame Rate → Assume this frame rate** and enter `sequence.json`'s `frame_rate` (such as `23.976` instead of Premiere's default Indeterminate Media Timebase).
  - For **macOS `localsr-media` fractional NTSC exports** (`23.976`, `29.97`, `59.94`), if Premiere reports a slightly shifted rate such as `24.04 fps` (`avg_frame_rate` `14400/599`), set **Modify → Interpret Footage → Assume this frame rate** to the source rate (`23.976`).
- **Colour space:**
  - **10-bit SDR** (`prores_hq`, 10-bit `hevc`): tagged `bt709` limited range (`tv`); Premiere interprets Rec.709 automatically.
  - **8-bit SDR** (`h264`, 8-bit `hevc`, `prores` 422): primaries and transfer are untagged (`prores` 422 has `smpte170m` matrix). If Premiere misreads levels or primaries, use **Modify → Interpret Footage → Color → Color Space Override → Rec.709**.
  - **16-bit PNG/TIFF sequence:** full-range RGB (`0–65535`), untagged by ICC profile. Premiere maps RGB image sequences to Rec.709 SDR; check Lumetri scopes if working in a Wide Gamut timeline.
  - **HDR (`hevc` HLG/PQ):** tagged `bt2020`, `arib-std-b67` or `smpte2084`, `bt2020nc`, `tv`. Enable **Auto Detect Log Video Color Space** (or override per clip) and set your sequence Working Color Space to **Rec.2100 HLG** or **Rec.2100 PQ**.
- **Audio sync:**
  - **MOV / MP4:** `prores_hq` (via FFmpeg `pcm_s16le` or macOS `aac`), `hevc` and `h264` keep audio inside the clip.
  - **Image sequence:** import `audio.wav` from the `.frames` folder, place both at the same timeline start frame, and press `Cmd+L` / `Ctrl+L` (**Link**) or use **Merge Clips**.

### Known limits in Premiere Pro

- **Do not use MKV or FFV1** for Premiere Pro: Premiere does not import `.mkv` containers natively.
- **Avoid AV1 / VP9 MP4 and Opus audio:** Premiere lacks broad native AV1/VP9 import across builds, and LocalSR converts PCM audio (common in Premiere MOV exports) to **Opus** inside MP4 when using AV1/VP9 — and also on whole-clip macOS 8-bit H.264 exports with partial-keep enabled, where LocalSR remuxes audio through PyAV rather than encoding AAC. Premiere refuses Opus in MP4 or imports without sound. Use **ProRes 422 HQ (MOV)**, **ProRes 422 (MOV)**, **HEVC 10-bit (`hvc1`)** or **Image sequence** (`tiff16`/`png16` + `audio.wav`) for PCM sources.

---

## Adobe After Effects

### Which LocalSR export to pick

- **Best VFX and compositing round-trip (macOS and Windows):** **Image sequence + TIFF 16-bit** (`tiff16`) or **PNG 16-bit** (`png16`). Sequences keep **full-range 16-bit RGB** (`rgb48le` / `rgb48be`) with zero chroma subsampling (no 4:2:2 or 4:2:0 loss), and After Effects can export 16-bit PNG/TIFF sequences back into LocalSR via **Import Image Sequence** or `localsr process --image-sequence`.
- **Best single-file video intermediate:** **MOV + Apple ProRes 422 HQ** (`--video-container mov --video-codec prores_hq`). Every frame is an independent keyframe (`apch`, 10-bit 4:2:2), avoiding the decode stalls and frame-cache issues of long-GOP H.264/HEVC in After Effects.
- **HDR or smaller 10-bit SDR when required:** **MOV or MP4 + HEVC (10-bit)** (`hvc1`, `Main 10`), though scrubbing and RAM preview are slower than ProRes 422 HQ or TIFF/PNG sequences.
- **8-bit SDR when De-flicker, Frame interpolation or Colour is enabled:** **MOV + Apple ProRes 422** (`prores`, macOS only) or **MP4 + H.264** (note: `sequence` rejects De-flicker, Frame interpolation and Colour in LocalSR's 16-bit pipeline, so use `prores` on macOS or `h264` if those 8-bit filters are needed).

### Bringing it back into After Effects

- **Composition and frame rate:**
  - For **Image sequence**, choose **File → Import → File**, select `frame_000001.tiff` (or `.png`), tick **TIFF Sequence** / **PNG Sequence**, then open **File → Interpret Footage → Main** (`Cmd+Opt+G` / `Ctrl+Alt+G`) and set **Assume this frame rate** to `sequence.json`'s `frame_rate` (After Effects defaults imported sequences to 30 fps).
  - Drag the interpreted footage onto the New Composition icon so composition width, height, frame rate and duration match the upscaled frames 1:1.
  - For **macOS `localsr-media` fractional NTSC exports** (`23.976`, `29.97`, `59.94`), verify the interpreted rate in **Interpret Footage → Main** and override to the exact source rate if `avg_frame_rate` shifted slightly (`14400/599`).
- **Colour space:**
  - **16-bit PNG/TIFF sequence:** full-range 16-bit RGB (`0–65535`), `bt709` in `sequence.json`, no embedded ICC profile. Set Project Settings **Depth** to **16 bits per channel** (or **32 bpc**). If After Effects Color Management is enabled (for example Working Space **Rec.709 Gamma 2.4** or **sRGB IEC61966-2.1**), assign the matching input profile in **Interpret Footage → Color** and keep **Preserve RGB** off so levels map accurately.
  - **ProRes 422 HQ / 10-bit HEVC SDR:** tagged `bt709` limited range (`tv`); After Effects expands limited range to working RGB when colour management is configured for Rec.709.
  - **ProRes 422 (8-bit macOS) / H.264 8-bit:** untagged primaries/transfer (`prores` 422 carries `smpte170m` matrix). Assign **Rec.709** in **Interpret Footage → Color** under colour management.
  - **HDR (`hevc` HLG/PQ):** set Project **Depth** to **32 bpc** (floating point) with a wide working space (such as ACEScg or Rec.2020) and interpret the clip as **Rec.2100 HLG** or **Rec.2100 PQ**.
- **Audio sync:**
  - **Image sequence:** After Effects does not attach `audio.wav` to an image sequence automatically. Import `audio.wav` from the `.frames` folder separately and place it at `00:00:00:00` in the composition.
  - **MOV / MP4:** `prores_hq`, `prores` and `hevc` carry the soundtrack inside the file.

### Known limits in After Effects

- **No MKV, FFV1, AV1 or Opus-in-MP4:** After Effects does not import `.mkv`, FFV1, AV1 or Opus audio tracks natively. Stick to **TIFF/PNG 16-bit sequences**, **MOV + ProRes 422 HQ** (or **ProRes 422** on macOS), or **HEVC (`hvc1`)** / **H.264**.
- **No VFR support:** After Effects expects constant-frame-rate footage. If the source was VFR (`sequence.json` includes `frame_durations`), convert to CFR before editing or re-time explicitly inside the composition.
- **Sequences are 16-bit RGB integer SDR:** OpenEXR sequence import/export is not in LocalSR's bundled runtime, and image sequences cannot hold HDR HLG/PQ. Use **HEVC 10-bit** for HDR round-trips.
